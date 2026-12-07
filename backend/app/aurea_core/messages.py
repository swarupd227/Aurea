"""Client messages: what the Messages page, Canvas and the conversation all read and write.

One thread per household. A message from the firm reaches the client at once, in the sender's name,
so writing one is for the people who look after the client. Reading a thread as those people clears
its unread count; anyone else reading, a colleague previewing Canvas or the conversation's tool,
leaves it unread for them. Everything is firm-scoped: another firm's household reads as not found.

Every message a person sends passes one gate (`compose`, then `promotion`), whichever way it goes: the page's
reply, the conversation's tool and an approved client-care outreach. A withdrawn message is kept, marked with
who withdrew it and when: the client's reads leave it out, and it answers nobody.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.client_experience import Message
from app.models.enums import MessageAuthor, UserRole
from app.models.graph import Household

WRITERS: frozenset[UserRole] = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER})
BODY_MAX = 4000


class MessageError(Exception):
    """A message that cannot be read or sent, in words a person can act on."""


async def household(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID) -> Household:
    hh = await session.get(Household, household_id)
    if hh is None or hh.firm_id != firm_id:
        raise MessageError(f"Household {household_id} not found or access denied")
    return hh


def clean(body: str | None) -> str:
    text = (body or "").strip()
    if not text:
        raise MessageError("A message needs some words.")
    if len(text) > BODY_MAX:
        raise MessageError(f"A message is at most {BODY_MAX} characters.")
    return text


async def compose(session: AsyncSession, firm, household_id: uuid.UUID, body: str | None) -> str:
    """The words that would reach this client, with every rule a message is held to: a product it names carries its
    document (and a conflicted one its disclosure), it tells nobody they are being looked at, and an Indian firm's
    does not promise a return. Raises MessageError with the reason. Writes nothing."""
    from app.aurea_core import advertising, product_distribution, txn_monitoring

    text = clean(await product_distribution.with_disclosures(session, firm.id, clean(body)))
    try:
        await txn_monitoring.tipping_off(session, firm.id, household_id, text)
    except txn_monitoring.MonitoringError as exc:
        raise MessageError(str(exc))
    why = advertising.refusal(firm, text)
    if why:
        raise MessageError(why)
    return text


async def promotion(session: AsyncSession, firm, text: str, *, promotional=None, approval_id=None) -> dict:
    """B-332: a promotional message of an Indian firm cites an advertisement approval whose approved wording is the
    wording that goes. A plain message passes unchanged. Raises MessageError."""
    from app.aurea_core import ad_approval

    try:
        return await ad_approval.gate(session, firm, text, promotional=promotional, approval_id=approval_id)
    except ad_approval.AdApprovalError as exc:
        raise MessageError(str(exc))


def view(m: Message, firm=None) -> dict:
    """`firm` is given on a staff read only: each message then says how long it is kept (B-572). Nothing is deleted."""
    kept = {}
    if firm is not None and m.created_at:
        from app.aurea_core import communications, firm_time

        until = communications.keep_until(firm, firm_time.today(firm, m.withdrawn_at or m.created_at))
        kept = {"keep_until": until} if until else {}
    return {**kept, "id": str(m.id), "author_role": m.author_role, "author_name": m.author_name,
            "body": m.body, "from_agent": m.source_recommendation_id is not None,
            "created_at": m.created_at.isoformat() if m.created_at else None,
            **({"withdrawn_at": m.withdrawn_at.isoformat(), "withdrawn_by": m.withdrawn_by} if m.withdrawn_at else {})}


def _waiting(m: Message) -> bool:
    return m.author_role == MessageAuthor.CLIENT and not m.read_by_adviser


def reply_owed(rows: list[Message]) -> bool:
    """Whether a client was the last person to write. `rows` oldest first. An automated notice
    answers nobody, so a fee notice after a client's question leaves that question owed; nor does a withdrawn one."""
    for m in reversed(rows):
        if m.author_role != MessageAuthor.AGENT and not m.withdrawn_at:
            return m.author_role == MessageAuthor.CLIENT
    return False


async def inbox(session: AsyncSession, firm_id: uuid.UUID) -> list[dict]:
    """One row per household with a message, newest first. A withdrawn message is not counted."""
    rows = (await session.execute(
        select(Message).where(Message.firm_id == firm_id, Message.withdrawn_at.is_(None))
        .order_by(Message.created_at.desc()))).scalars().all()
    names = {h.id: h.name for h in (await session.execute(
        select(Household).where(Household.firm_id == firm_id))).scalars().all()}
    threads: dict = {}
    newest_first: dict = {}
    for m in rows:
        t = threads.setdefault(m.household_id, {
            "household_id": str(m.household_id), "household_name": names.get(m.household_id),
            "last_body": m.body, "last_at": m.created_at.isoformat() if m.created_at else None,
            "last_from": m.author_name, "needs_reply": False, "unread": 0, "total": 0,
        })
        t["total"] += 1
        t["unread"] += 1 if _waiting(m) else 0
        newest_first.setdefault(m.household_id, []).append(m)
    for household_id, t in threads.items():
        t["needs_reply"] = reply_owed(newest_first[household_id][::-1])
    return list(threads.values())


async def thread(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID, *,
                 withdrawn: bool = False) -> list[Message]:
    """Oldest first, as it reads. Withdrawn messages are for staff alone (`withdrawn=True`)."""
    wanted = [Message.firm_id == firm_id, Message.household_id == household_id]
    if not withdrawn:
        wanted.append(Message.withdrawn_at.is_(None))
    return list((await session.execute(select(Message).where(*wanted).order_by(Message.created_at.asc()))).scalars().all())


def unread(rows: list[Message]) -> int:
    return sum(1 for m in rows if _waiting(m))


def mark_read_by_adviser(rows: list[Message], role: UserRole | str) -> None:
    if UserRole(role) in WRITERS:
        for m in rows:
            if m.author_role == MessageAuthor.CLIENT:
                m.read_by_adviser = True


def from_firm(firm_id: uuid.UUID, household_id: uuid.UUID, body: str, *, author: str) -> Message:
    return Message(firm_id=firm_id, household_id=household_id, author_role=MessageAuthor.ADVISER,
                   author_name=author, body=clean(body), read_by_client=False, read_by_adviser=True)
