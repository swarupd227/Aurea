"""A household's advice team, as a person recorded it (B-586, the 2035 outlook).

The lead is the household's adviser, the one `advisers.of_households` reads, and changes only through `assign_adviser`:
nothing that reads the adviser moves. Beside the lead, a team holds colleagues in a role (a co-adviser, a paraplanner,
a service associate, a specialist with what they specialise in), each from a date, as a "team" edge from the user to
the household. A person adds a member or ends one with a reason, on the audit log; an ended member stays on file with
when and why, so the team's history is kept. Nothing here works a team out from activity, and no team on file means
none recorded, not that nobody helps.

A task can go to a role on a household's team: the lead for "adviser", otherwise the one current member in that role.
Two in one role are named, never chosen between; none is refused, saying so. An adviser's cockpit lists the households
they serve on a team beside their own book, and counts nothing new in it.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import advisers, firm_time, tasks
from app.models.enums import UserRole
from app.models.graph import Household, RelationshipEdge
from app.models.identity import AuditEvent, User

KIND = "team"
ROLES = ("co_adviser", "paraplanner", "service_associate", "specialist")
TASK_ROLES = ("adviser", *ROLES)
# Who may change a household's team: its own lead adviser, and the people who assign advisers.
CHANGERS = frozenset({UserRole.ADVISER, UserRole.BRANCH_LEADER, UserRole.OPERATIONS, UserRole.ADMIN})


class TeamError(Exception):
    """A team change that cannot be made, in words a person can act on."""


def _role(value: str | None) -> str:
    r = (value or "").strip().lower().replace(" ", "_").replace("-", "_")
    return {"coadviser": "co_adviser", "associate": "service_associate", "lead": "adviser", "lead_adviser": "adviser"}.get(r, r)


async def _edges(session: AsyncSession, firm_id: uuid.UUID, *, household_id: uuid.UUID | None = None,
                 user_id: uuid.UUID | None = None) -> list[RelationshipEdge]:
    q = select(RelationshipEdge).where(RelationshipEdge.firm_id == firm_id, RelationshipEdge.kind == KIND,
                                       RelationshipEdge.from_type == "user", RelationshipEdge.to_type == "household")
    if household_id:
        q = q.where(RelationshipEdge.to_id == household_id)
    if user_id:
        q = q.where(RelationshipEdge.from_id == user_id)
    return list((await session.execute(q.order_by(RelationshipEdge.created_at))).scalars().all())


def _current(e: RelationshipEdge) -> bool:
    return not (e.attributes or {}).get("ended_on")


async def of_household(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID) -> dict:
    """The lead and the team, current and ended, for one household of this firm."""
    household = await session.get(Household, household_id)
    if household is None or household.firm_id != firm_id:
        raise TeamError(f"No household at this firm with id {household_id}.")
    lead = await advisers.adviser_of(session, firm_id, household_id)
    edges = await _edges(session, firm_id, household_id=household_id)
    users = {u.id: u for u in (await session.execute(select(User).where(User.id.in_([e.from_id for e in edges])))).scalars().all()} if edges else {}

    def row(e: RelationshipEdge) -> dict:
        a, u = e.attributes or {}, users.get(e.from_id)
        return {"id": str(e.id), "user_id": str(e.from_id), "name": u.full_name if u else "someone no longer here",
                "active_user": bool(u and u.is_active), "role": a.get("role"), "specialty": a.get("specialty"),
                "since": a.get("since"), "reason": a.get("reason"), "recorded_by": a.get("by"),
                "ended_on": a.get("ended_on"), "end_reason": a.get("end_reason")}

    rows = [row(e) for e in edges]
    return {"household_id": str(household.id), "household": household.name,
            "lead": {"user_id": str(lead.id), "name": lead.full_name} if lead else None,
            "members": [r for r in rows if not r["ended_on"]], "ended": [r for r in rows if r["ended_on"]],
            "roles": list(ROLES), "decides": "nothing: who serves a household is what a person recorded"}


async def served_by(session: AsyncSession, firm_id: uuid.UUID, user_id: uuid.UUID) -> list[dict]:
    """The households this person serves on a team (not as lead), current only, households that have left the firm left out."""
    edges = [e for e in await _edges(session, firm_id, user_id=user_id) if _current(e)]
    if not edges:
        return []
    homes = {h.id: h for h in (await session.execute(select(Household).where(
        Household.firm_id == firm_id, Household.id.in_([e.to_id for e in edges]), Household.left_on.is_(None)))).scalars().all()}
    return sorted(({"household_id": str(e.to_id), "household": homes[e.to_id].name, "role": (e.attributes or {}).get("role"),
                    "specialty": (e.attributes or {}).get("specialty")} for e in edges if e.to_id in homes),
                  key=lambda r: r["household"])


async def holder(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID, role: str) -> User:
    """Who holds a role on a household's team, for a task: the lead for 'adviser', else the one current member."""
    role = _role(role)
    if role not in TASK_ROLES:
        raise TeamError(f"{role!r} is not a team role. Use one of: {', '.join(TASK_ROLES)}.")
    household = await session.get(Household, household_id)
    if household is None or household.firm_id != firm_id:
        raise TeamError(f"No household at this firm with id {household_id}.")
    if role == "adviser":
        lead = await advisers.adviser_of(session, firm_id, household_id)
        if lead is None or not lead.is_active:
            raise TeamError(f"{household.name} has no adviser on record.")
        return lead
    current = [e for e in await _edges(session, firm_id, household_id=household_id) if _current(e) and (e.attributes or {}).get("role") == role]
    people = [u for e in current if (u := await session.get(User, e.from_id)) and u.is_active]
    label = role.replace("_", " ")
    if not people:
        raise TeamError(f"{household.name} has no {label} on its team on record. Name a colleague instead, or record one on the team.")
    if len(people) > 1:
        raise TeamError(f"{household.name} has {len(people)} {label}s on its team: {', '.join(u.full_name for u in people)}. Name one.")
    return people[0]


async def prepare_change(session: AsyncSession, firm_id: uuid.UUID, *, actor: User, household_id: uuid.UUID, action: str,
                         member: str | None, role: str | None = None, specialty: str | None = None, since: str | None = None,
                         reason: str | None, today: date) -> dict:
    """What adding or ending a team member would change. Writes nothing."""
    action = (action or "").strip().lower()
    if action not in ("add", "end"):
        raise TeamError("Say add or end.")
    reason = (reason or "").strip()
    if not reason:
        raise TeamError("Give the reason, for example a new paraplanner on the book or a colleague who moved on.")
    if UserRole(actor.role) not in CHANGERS:
        raise TeamError("A household's team is changed by its lead adviser, operations, a branch leader or an administrator.")
    household = await session.get(Household, household_id)
    if household is None or household.firm_id != firm_id:
        raise TeamError(f"No household at this firm with id {household_id}.")
    if household.left_on:
        raise TeamError(f"{household.name} left the firm and keeps the team it had.")
    lead = await advisers.adviser_of(session, firm_id, household_id)
    if UserRole(actor.role) == UserRole.ADVISER and (lead is None or lead.id != actor.id):
        raise TeamError(f"Only {household.name}'s lead adviser{' (' + lead.full_name + ')' if lead else ''} may change its team, "
                        "or operations, a branch leader or an administrator.")
    try:
        who = await tasks.staff_named(session, firm_id, (member or "").strip()) if (member or "").strip() else None
    except tasks.TaskError as exc:
        raise TeamError(str(exc))
    if who is None:
        raise TeamError("Name the colleague.")
    edges = [e for e in await _edges(session, firm_id, household_id=household_id, user_id=who.id) if _current(e)]
    if action == "end":
        role = _role(role) if role else None
        hit = [e for e in edges if role is None or (e.attributes or {}).get("role") == role]
        if not hit:
            raise TeamError(f"{who.full_name} is not on {household.name}'s team" + (f" as {role.replace('_', ' ')}" if role else "") + ".")
        if len(hit) > 1:
            raise TeamError(f"{who.full_name} holds {len(hit)} roles on {household.name}'s team. Say which to end.")
        return {"action": "end", "household": household, "member": who, "edge": hit[0], "role": (hit[0].attributes or {}).get("role"),
                "reason": reason, "on": today}
    role = _role(role)
    if role == "adviser":
        raise TeamError("The lead adviser changes through assign_adviser, so nothing that reads the adviser moves.")
    if role not in ROLES:
        raise TeamError(f"{role!r} is not a team role. Use one of: {', '.join(ROLES)}.")
    if lead and lead.id == who.id:
        raise TeamError(f"{who.full_name} already leads {household.name}.")
    if UserRole(who.role) == UserRole.CLIENT:
        raise TeamError("A client is not on an advice team.")
    if any((e.attributes or {}).get("role") == role for e in edges):
        raise TeamError(f"{who.full_name} is already on {household.name}'s team as {role.replace('_', ' ')}.")
    specialty = (specialty or "").strip() or None
    if role == "specialist" and not specialty:
        raise TeamError("Say what the specialist covers, for example tax, estate, insurance or lending.")
    start = today
    if since:
        try:
            start = date.fromisoformat(since)
        except ValueError:
            raise TeamError("Give the date they joined as YYYY-MM-DD.")
        if start > today:
            raise TeamError(f"A member joins from today or earlier; today is {today.isoformat()}.")
    return {"action": "add", "household": household, "member": who, "role": role, "specialty": specialty if role == "specialist" else None,
            "since": start, "reason": reason}


async def apply(session: AsyncSession, firm_id: uuid.UUID, p: dict, *, actor: User) -> dict:
    h, who = p["household"], p["member"]
    if p["action"] == "add":
        session.add(RelationshipEdge(firm_id=firm_id, kind=KIND, from_type="user", from_id=who.id, to_type="household", to_id=h.id,
                                     attributes={"role": p["role"], "specialty": p["specialty"], "since": p["since"].isoformat(),
                                                 "reason": p["reason"], "by": actor.full_name}))
    else:
        e = p["edge"]
        e.attributes = {**(e.attributes or {}), "ended_on": p["on"].isoformat(), "end_reason": p["reason"], "ended_by": actor.full_name}
    session.add(AuditEvent(firm_id=firm_id, actor_id=actor.id, actor_email=actor.email, event_type="client.team_changed", subject=h.name,
                           detail={"action": p["action"], "member": who.full_name, "role": p["role"], "specialty": p.get("specialty"),
                                   "reason": p["reason"]}))
    await session.flush()
    return await of_household(session, firm_id, h.id)


async def change(session: AsyncSession, firm_id: uuid.UUID, *, actor: User, **terms) -> dict:
    from app.models.tenant import Firm

    firm = await session.get(Firm, firm_id)
    p = await prepare_change(session, firm_id, actor=actor, today=firm_time.today(firm), **terms)
    return await apply(session, firm_id, p, actor=actor)
