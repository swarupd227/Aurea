"""Adviser capacity (B-588, the 2035 outlook).

Per adviser, from what is on file: the households they lead (the adviser `advisers.py` reads) and serve on a team
(teams.py); the reviews their households' cadences owe from today to the end of the firm's year (reviews.py), with a
household that has no review on record counted apart, because it has no date and that does not mean no review; their open
tasks and the overdue among them; and the plan triggers still open on the households they lead (plan_triggers.py).

Against a capacity the firm states: how many households one adviser leads, set by the administrator with a reason, on the
audit log. With none stated, capacity reads not assessed: no default is supplied. The figures feed succession and the
routing of a new client as figures; nothing here assigns anyone, ranks advisers or says one is over capacity beyond the
arithmetic against the firm's own number.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import advisers, firm_time, plan_triggers, reviews, tasks, teams
from app.models.enums import UserRole
from app.models.identity import AuditEvent, User
from app.models.tenant import Firm

KEY = "adviser_capacity"
RANGE = (1, 2000)
READERS = frozenset({UserRole.ADVISER, UserRole.OPERATIONS, UserRole.BRANCH_LEADER, UserRole.COMPLIANCE, UserRole.ADMIN})
DECIDES = "nothing: who takes a household is a person's decision through assign_adviser"


class CapacityError(Exception):
    """A capacity read or setting that cannot be made, in words a person can act on."""


def stated(firm: Firm) -> dict | None:
    """The firm's stated capacity, or None: never a default."""
    c = (firm.settings or {}).get(KEY) or {}
    return c if c.get("households") else None


def owed_this_year(next_due: str | None, cadence_months: int | None, today: date) -> int:
    """Reviews a household's cadence owes from today to 31 December: the one due (or overdue) and each after it this year."""
    if not next_due or not cadence_months:
        return 0
    due, end, n = date.fromisoformat(next_due), date(today.year, 12, 31), 0
    while due <= end:
        n += 1
        due = reviews.add_months(due, cadence_months)
    return n


async def for_firm(session: AsyncSession, firm_id: uuid.UUID) -> dict:
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    cap = stated(firm)
    people = await advisers.advisers(session, firm_id)
    held = await advisers.of_households(session, firm_id)
    review_rows = {r["household_id"]: r for r in (await reviews.for_firm(session, firm_id))["households"]}
    trigger_rows = {r["household_id"]: r for r in (await plan_triggers.for_firm(session, firm_id))["households"]}
    open_tasks = await tasks.for_firm(session, firm_id, status="open")
    from app.models.graph import Household

    live = set((await session.execute(select(Household.id).where(Household.firm_id == firm_id, Household.left_on.is_(None)))).scalars().all())

    rows = []
    for u in people:
        led = [hid for hid, uid in held.items() if uid == u.id and hid in live]
        team = await teams.served_by(session, firm_id, u.id)
        owed = no_record = 0
        for hid in led:
            r = review_rows.get(str(hid))
            if r is None:
                continue
            if r["status"] == "no_record":
                no_record += 1
            owed += owed_this_year(r["next_due"], r["cadence_months"], today)
        mine = [t for t in open_tasks if t.assigned_to == u.id]
        triggers_open = sum((trigger_rows.get(str(hid)) or {}).get("open", 0) for hid in led)
        row = {"user_id": str(u.id), "name": u.full_name, "leads": len(led), "on_teams": len(team),
               "reviews_owed_this_year": owed, "no_review_on_record": no_record,
               "open_tasks": len(mine), "overdue_tasks": sum(1 for t in mine if tasks.overdue(t, today)),
               "open_triggers": triggers_open}
        if cap:
            row |= {"capacity": cap["households"], "headroom": cap["households"] - len(led),
                    "load": round(len(led) / cap["households"], 3), "status": "over" if len(led) > cap["households"] else "within"}
        else:
            row |= {"capacity": None, "headroom": None, "load": None, "status": "not_assessed"}
        rows.append(row)
    rows.sort(key=lambda r: r["name"])
    unassigned = sum(1 for hid in live if hid not in held)
    return {"as_of": today.isoformat(), "year_ends": date(today.year, 12, 31).isoformat(),
            "capacity": {"households": cap["households"], "reason": cap.get("reason"), "set_by": cap.get("set_by"), "set_on": cap.get("set_on")}
            if cap else None,
            "capacity_basis": "the firm's stated households per adviser" if cap else "not assessed: the firm has stated no capacity",
            "advisers": rows, "unassigned_households": unassigned,
            "summary": {"advisers": len(rows), "over": sum(1 for r in rows if r["status"] == "over"),
                        "leads": sum(r["leads"] for r in rows), "reviews_owed_this_year": sum(r["reviews_owed_this_year"] for r in rows)},
            "decides": DECIDES}


def for_reader(view: dict, reader: User) -> dict:
    """An adviser reads their own row; the other readers, every adviser's."""
    if UserRole(reader.role) not in READERS:
        raise CapacityError("Adviser capacity is read by advisers, operations, compliance, a branch leader or an administrator.")
    if UserRole(reader.role) != UserRole.ADVISER:
        return view
    mine = [r for r in view["advisers"] if r["user_id"] == str(reader.id)]
    return {**view, "advisers": mine, "scoped_to_you": True,
            "summary": {**view["summary"], "advisers": len(mine), "over": sum(1 for r in mine if r["status"] == "over")}}


def prepare_set(firm: Firm, actor: User, *, households, reason: str | None) -> dict:
    """What stating the capacity would change. Writes nothing."""
    if UserRole(actor.role) != UserRole.ADMIN:
        raise CapacityError("The firm's settings are the administrator's: only they state adviser capacity.")
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise CapacityError("Give the reason for the capacity; it goes on the audit log.")
    if households in (None, "", "none", "clear"):
        if not stated(firm):
            raise CapacityError("No capacity is stated, so there is none to clear.")
        return {"households": None, "before": stated(firm)["households"], "reason": reason}
    try:
        n = int(str(households).strip())
    except (TypeError, ValueError):
        raise CapacityError("Give the households one adviser leads as a whole number, for example 120.")
    low, high = RANGE
    if not low <= n <= high:
        raise CapacityError(f"A capacity is between {low} and {high} households.")
    before = (stated(firm) or {}).get("households")
    if before == n:
        raise CapacityError(f"Already so: {n} households per adviser.")
    return {"households": n, "before": before, "reason": reason}


async def set_capacity(session: AsyncSession, firm: Firm, actor: User, *, households, reason: str | None) -> dict:
    p = prepare_set(firm, actor, households=households, reason=reason)
    today = firm_time.today(firm)
    settings = dict(firm.settings or {})
    if p["households"] is None:
        settings.pop(KEY, None)
    else:
        settings[KEY] = {"households": p["households"], "reason": p["reason"], "set_by": actor.full_name, "set_on": today.isoformat()}
    firm.settings = settings
    session.add(AuditEvent(firm_id=firm.id, actor_id=actor.id, actor_email=actor.email, event_type="firm.adviser_capacity_set",
                           subject="Adviser capacity", detail={"before": p["before"], "after": p["households"], "reason": p["reason"]}))
    await session.flush()
    return await for_firm(session, firm.id)
