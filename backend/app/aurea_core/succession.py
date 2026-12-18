"""Succession for an adviser's book (B-587, the 2035 outlook).

When an adviser retires or leaves, their households are laid out one by one with who could take each: the colleagues
already recorded on that household's team (teams.py), a co-adviser first, then any other adviser on it. Nobody is worked
out from activity, and a household with no adviser on its team says so, so a person names someone. Beside each candidate
stands the size of the book they already lead, as a figure; nothing ranks them.

A person decides each hand-over with a reason through `assign_adviser`, on the audit log; nothing here assigns anyone and
no agent does. Once a household has gone to its new adviser, the letter introducing them is drafted for that adviser to
send in their own name through `send_client_message`, behind its Confirm card with the exact words: it goes nowhere until
they send it, and they may change every word.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import advisers, firm_time, teams
from app.models.enums import UserRole
from app.models.graph import Household
from app.models.identity import AuditEvent, User

READERS = frozenset({UserRole.ADVISER, UserRole.OPERATIONS, UserRole.BRANCH_LEADER, UserRole.COMPLIANCE, UserRole.ADMIN})
DECIDES = "nothing: each hand-over is a person's decision through assign_adviser, with a reason"


class SuccessionError(Exception):
    """A succession read that cannot be made, in words a person can act on."""


async def _adviser(session: AsyncSession, firm_id: uuid.UUID, ref: str | None) -> User:
    ref = (ref or "").strip()
    if not ref:
        raise SuccessionError("Name the adviser whose book is being handed over.")
    people = list((await session.execute(select(User).where(User.firm_id == firm_id, User.role == UserRole.ADVISER))).scalars().all())
    try:
        wanted = uuid.UUID(ref)
        hit = [u for u in people if u.id == wanted]
    except ValueError:
        low = ref.lower()
        hit = [u for u in people if u.full_name.lower() == low] or [u for u in people if low in u.full_name.lower()]
    if len(hit) == 1:
        return hit[0]
    if not hit:
        raise SuccessionError(f"No adviser at this firm matches {ref!r}.")
    raise SuccessionError(f"{ref!r} matches {', '.join(u.full_name for u in hit)}. Name one.")


def _aware(at):
    from datetime import timezone

    return at if at is None or at.tzinfo else at.replace(tzinfo=timezone.utc)


def letter(household: str, outgoing: str, incoming: str, on: date) -> str:
    """The introduction a new adviser may send in their own name. A draft: they change what they like before it goes."""
    return (f"Dear {household},\n\n"
            f"I am writing to introduce myself as your adviser from {on.strftime('%d %B %Y').lstrip('0')}, taking over from {outgoing}. "
            "Everything on file about your plans, accounts and the work in hand stays as it is, and nothing changes in how your "
            "money is invested because of this.\n\n"
            "I would like to meet to hear what matters to you and answer any questions. Reply here and we can find a time.\n\n"
            f"{incoming}")


async def for_adviser(session: AsyncSession, firm_id: uuid.UUID, adviser: str | None) -> dict:
    from app.models.tenant import Firm

    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    outgoing = await _adviser(session, firm_id, adviser)
    held = await advisers.of_households(session, firm_id)
    active = {h.id: h for h in (await session.execute(select(Household).where(
        Household.firm_id == firm_id, Household.left_on.is_(None)).order_by(Household.name))).scalars().all()}
    book_size: dict[uuid.UUID, int] = {}
    for hid, uid in held.items():
        if hid in active:
            book_size[uid] = book_size.get(uid, 0) + 1
    users = {u.id: u for u in (await session.execute(select(User).where(User.firm_id == firm_id))).scalars().all()}
    from app.aurea_core import adviser_capacity

    cap = adviser_capacity.stated(firm)       # B-588: headroom beside each candidate, only against the firm's own number

    rows = []
    for hid, h in active.items():
        if held.get(hid) != outgoing.id:
            continue
        team = await teams.of_household(session, firm_id, hid)
        candidates = []
        for m in team["members"]:
            u = users.get(uuid.UUID(m["user_id"]))
            if not u or not u.is_active or u.id == outgoing.id or UserRole(u.role) != UserRole.ADVISER:
                continue
            candidates.append({"user_id": str(u.id), "name": u.full_name, "role_on_team": m["role"], "since": m["since"],
                               "leads": book_size.get(u.id, 0),
                               "headroom": cap["households"] - book_size.get(u.id, 0) if cap else None})
        candidates.sort(key=lambda c: (c["role_on_team"] != "co_adviser", c["name"]))
        rows.append({"household_id": str(hid), "household": h.name, "candidates": candidates,
                     "status": "candidates_on_team" if candidates else "no_adviser_on_team",
                     "team": [{"name": m["name"], "role": m["role"]} for m in team["members"]]})

    # Households already handed over from this adviser, read from the audit log; each gets its letter to send.
    events = (await session.execute(select(AuditEvent).where(AuditEvent.firm_id == firm_id, AuditEvent.event_type == "client.adviser_assigned")
                                    .order_by(AuditEvent.created_at))).scalars().all()
    by_name = {h.name: hid for hid, h in active.items()}
    handed: dict[uuid.UUID, dict] = {}
    for e in events:
        d = e.detail or {}
        hid = d.get("household_id")
        hid = uuid.UUID(hid) if hid else by_name.get(e.subject)
        if hid is None or hid not in active:
            continue
        if d.get("from") == outgoing.full_name and d.get("to"):
            handed[hid] = {"to": d["to"], "reason": d.get("reason"), "on": firm_time.today(firm, e.created_at), "at": e.created_at}
        elif hid in handed and d.get("from") == handed[hid]["to"]:
            handed.pop(hid)           # moved on again since: no longer this hand-over's to introduce
    # Whether the new adviser has written to the client since the hand-over, from the message log: any message in their
    # name, not withdrawn. Not whether that message was this letter, which nothing here can know.
    from app.models.client_experience import Message

    wrote = {}
    if handed:
        for m in (await session.execute(select(Message).where(Message.firm_id == firm_id, Message.household_id.in_(list(handed)),
                                                               Message.withdrawn_at.is_(None)).order_by(Message.created_at))).scalars().all():
            x = handed.get(m.household_id)
            if x and m.author_name == x["to"] and _aware(m.created_at) >= _aware(x["at"]) and m.household_id not in wrote:
                wrote[m.household_id] = firm_time.today(firm, m.created_at).isoformat()
    done = []
    for hid, x in handed.items():
        lead = users.get(held.get(hid)) if held.get(hid) else None
        if lead is None or lead.full_name != x["to"]:
            continue
        done.append({"household_id": str(hid), "household": active[hid].name, "to": lead.full_name, "to_user_id": str(lead.id),
                     "on": x["on"].isoformat(), "reason": x["reason"], "wrote_since": wrote.get(hid),
                     "draft_letter": letter(active[hid].name, outgoing.full_name, lead.full_name, x["on"]),
                     "send_with": "send_client_message, by the new adviser, in their own name"})
    done.sort(key=lambda r: r["household"])
    return {"as_of": today.isoformat(), "adviser": {"user_id": str(outgoing.id), "name": outgoing.full_name, "active": outgoing.is_active},
            "households": rows, "handed_over": done,
            "summary": {"to_hand_over": len(rows), "with_candidates": sum(1 for r in rows if r["candidates"]),
                        "no_adviser_on_team": sum(1 for r in rows if not r["candidates"]), "handed_over": len(done)},
            "decides": DECIDES, "assign_with": "assign_adviser, with a reason, one household or several"}


def for_reader(plan: dict, reader: User) -> dict:
    """What a reader sees: the adviser whose book it is, and the other roles, everything; another adviser only the households
    where they are a candidate and the hand-overs made to them, so their own letters reach them."""
    if UserRole(reader.role) not in READERS:
        raise SuccessionError("Succession is read by advisers, operations, compliance, a branch leader or an administrator.")
    if UserRole(reader.role) != UserRole.ADVISER or plan["adviser"]["user_id"] == str(reader.id):
        return plan
    me = str(reader.id)
    rows = [r for r in plan["households"] if any(c["user_id"] == me for c in r["candidates"])]
    done = [r for r in plan["handed_over"] if r["to_user_id"] == me]
    return {**plan, "households": rows, "handed_over": done, "scoped_to_you": True,
            "summary": {"to_hand_over": len(rows), "with_candidates": len(rows), "no_adviser_on_team": 0, "handed_over": len(done)}}
