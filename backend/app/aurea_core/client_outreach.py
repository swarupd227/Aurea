"""The words an agent's approval sends to a client (B-498), and the older sends that carried staff text.

Client Care drafts two different things: its rationale, which is for staff and is never sent, and a `message`, written
for the client and kept on the proposal's payload. Only the message goes, only as the person approving it saw it, and
only from a person who may write to a client: the household's recorded adviser, or a paraplanner
(`decision_rights.OUTREACH_AGENTS`), in their own name. With no model there is no message, and nothing stands in for
one: a person writes the words (the decision is then a change, and its card shows them) or dismisses the proposal.
`prepare` is the one check, read by the Confirm card, by `runtime.decide` before the approval is spent and by the
agent's `act`, and it passes the gate every message passes (`messages.compose`, `messages.promotion`). A rollback
withdraws the message and keeps it.

`old_text` reads what went out, or waits to, from before this: messages carrying staff text and reports carrying a
house view nobody recorded. It writes nothing. `expire_old` closes only the proposals nobody has decided yet. Nothing
sent is rewritten or deleted: a person withdraws it, or writes to the client.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import advisers, messages, reports
from app.core import decision_rights
from app.core.db import utcnow
from app.models.client_experience import Message
from app.models.engagement import ClientReport
from app.models.enums import AgentKey, HumanAction, RecommendationStatus, UserRole
from app.models.governance import Recommendation
from app.models.graph import Household
from app.models.identity import User
from app.models.tenant import Firm

AGENT = AgentKey.CLIENT_CARE.value
CARD_LABEL = "Message to client"
NO_MODEL = "No model is available to write a message to the client, and nothing stands in for one."
NOT_DRAFTED = ("No message is drafted, so nothing can be sent. Write the words (change the proposal, giving the message), "
               "or dismiss it.")
NOBODY = ("Nothing is sent without a person: the household's adviser or a paraplanner approves the exact words, "
          "whatever the agent's tier.")
OLD_PROPOSAL = ("Drafted before a client's message was written apart from the staff note, so nothing in it can be sent. "
                "A later run drafts it again.")
OLD_REPORT = "Its draft carries a house view nobody recorded. Redraft the report."


class OutreachError(Exception):
    """Words that may not go, with the reason."""


class Unassigned(OutreachError):
    """The household has no adviser on record, so nothing goes out for it."""


def sends_words(agent_key) -> bool:
    return str(getattr(agent_key, "value", agent_key)) in decision_rights.OUTREACH_AGENTS


def words(payload: dict | None) -> str | None:
    """The client-facing message a payload carries, or None. A rationale or a summary is never one."""
    text = (payload or {}).get("message")
    return text.strip() or None if isinstance(text, str) else None


async def prepare(session: AsyncSession, firm: Firm, rec, *, user_id, changed: dict | None = None,
                  seen: str | None = None) -> dict:
    """Everything sending checks, writing nothing: the person, the household, the exact words and what stands behind
    them. `changed` is a modified payload; `seen` the words the person was shown, which must still be the words."""
    user = await session.get(User, user_id) if user_id else None
    if user is None or user.firm_id != firm.id:
        raise OutreachError(NOBODY)
    try:
        decision_rights.check(user.role, rec.agent_key, HumanAction.APPROVE.value)
    except decision_rights.DecisionForbidden as exc:
        raise OutreachError(str(exc))
    household = await session.get(Household, rec.subject_id) if rec.subject_id else None
    if household is None or household.firm_id != firm.id:
        raise OutreachError("This proposal names no household here, so there is nobody to write to.")
    adviser = await advisers.adviser_of(session, firm.id, household.id)
    if adviser is None or adviser.firm_id != firm.id:
        raise Unassigned(f"Not sent: {household.name} has no adviser on record (unassigned). Assign one with "
                         "assign_adviser, then approve it.")
    if UserRole(user.role) == UserRole.ADVISER and user.id != adviser.id:
        raise OutreachError(f"{household.name}'s recorded adviser is {adviser.full_name}, so only they or a paraplanner "
                            "may approve a message to this client.")
    payload = changed if changed is not None else (rec.modified_payload or rec.payload or {})
    drafted = words(payload)
    if drafted is None:
        raise OutreachError(NOT_DRAFTED)
    try:
        text = await messages.compose(session, firm, household.id, drafted)
        if text != drafted:
            raise OutreachError("These words name a product, so they carry its document. Change the message to exactly:\n"
                                + text)
        promotion = await messages.promotion(session, firm, text, promotional=payload.get("promotional"),
                                             approval_id=payload.get("ad_approval_id"))
    except messages.MessageError as exc:
        raise OutreachError(str(exc))
    if seen is not None and seen.strip().replace("\r\n", "\n") != text.replace("\r\n", "\n"):
        raise OutreachError("The words are not the ones you were shown (a later run may have drafted them again). "
                            "Nothing was sent: look again and approve what it says now.")
    return {"user": user, "household": household, "adviser": adviser, "body": text, "promotion": promotion}


async def refusal(session: AsyncSession, firm: Firm, rec, *, user_id, changed: dict | None = None,
                  seen: str | None = None) -> str | None:
    """Why an approval may not be taken, asked before it is spent. None for a proposal that sends nothing."""
    if not sends_words(rec.agent_key):
        return None
    try:
        await prepare(session, firm, rec, user_id=user_id, changed=changed, seen=seen)
    except OutreachError as exc:
        return str(exc)
    return None


async def changed_payload(session: AsyncSession, firm: Firm, rec, *, action: str, message: str | None = None,
                          promotional=None, ad_approval_id=None) -> dict | None:
    """The payload a conversation's decision would send: None to send the draft as it is (approve), or the draft with
    the person's own words, as composed, and the approval they cite (modify)."""
    given = [v for v in (message, promotional, ad_approval_id) if v not in (None, "")]
    if action != HumanAction.MODIFY.value:
        if given and action == HumanAction.APPROVE.value:
            raise OutreachError("To change the words or cite an advertisement approval, use action modify.")
        return None
    if not given:
        raise OutreachError("A change needs the words to send (message), or the approval they cite (ad_approval_id).")
    out = {k: v for k, v in (rec.payload or {}).items() if k not in ("execution_result", "rollback_result")}
    if str(message or "").strip():
        if rec.subject_id is None:
            raise OutreachError("This proposal names no household here, so there is nobody to write to.")
        try:
            out["message"] = await messages.compose(session, firm, rec.subject_id, str(message))
        except messages.MessageError as exc:
            raise OutreachError(str(exc))
        out.pop("message_note", None)
        # What was cited stood behind the draft's words, not these.
        out.pop("ad_approval_id", None)
    if promotional not in (None, ""):
        out["promotional"] = promotional
    if ad_approval_id not in (None, ""):
        out["ad_approval_id"] = str(ad_approval_id)
    return out


async def decision_card(session: AsyncSession, firm: Firm, rec, *, user_id, action: str, message: str | None = None,
                        promotional=None, ad_approval_id=None) -> tuple[list[tuple[str, str]], str]:
    """The Confirm card of a decision that sends, and the words on it: exactly what Confirm sends."""
    from app.aurea_core import ad_approval

    changed = await changed_payload(session, firm, rec, action=action, message=message, promotional=promotional,
                                    ad_approval_id=ad_approval_id)
    p = await prepare(session, firm, rec, user_id=user_id, changed=changed)
    rows = [("Decision", "Approve: the message below is sent now, in your name" if changed is None
             else "Send the changed message below now, in your name"),
            ("Proposal", rec.title), ("To", p["household"].name), ("From", p["user"].full_name),
            ("Channel", "Secure message (portal)"), (CARD_LABEL, p["body"]), *ad_approval.card_rows(p["promotion"])]
    return rows, p["body"]


async def deliver(session: AsyncSession, firm: Firm, rec) -> dict:
    """Send an approved outreach into the household's thread in the approver's name. Every check runs again."""
    if not rec.decided_by:
        return {"executed": False, "note": NOBODY}
    try:
        p = await prepare(session, firm, rec, user_id=rec.decided_by)
    except OutreachError as exc:
        return {"executed": False, "note": str(exc), **({"unassigned": True} if isinstance(exc, Unassigned) else {})}
    msg = messages.from_firm(firm.id, p["household"].id, p["body"], author=p["user"].full_name)
    msg.source_recommendation_id = rec.id
    session.add(msg)
    await session.flush()
    if p["promotion"]["required"]:
        from app.aurea_core import ad_approval

        await ad_approval.cite(session, firm, kind="message", item_id=msg.id, household_id=p["household"].id,
                               approval_id=p["promotion"]["approval"]["approval_id"], text=msg.body, by=p["user"].email)
    return {"executed": True, "message_id": str(msg.id),
            "note": f"Sent to {p['household'].name}'s secure thread as {p['user'].full_name}."}


async def withdraw(session: AsyncSession, firm_id: uuid.UUID, message_id, *, by: str) -> dict:
    """Take a sent message out of the client's thread and keep it. What was read cannot be unread."""
    try:
        msg = await session.get(Message, uuid.UUID(str(message_id))) if message_id else None
    except ValueError:
        msg = None
    if msg is None or msg.firm_id != firm_id:
        return {"reversed": False, "note": "No delivered message to withdraw."}
    if msg.withdrawn_at:
        return {"reversed": False, "note": f"The message was already withdrawn by {msg.withdrawn_by}."}
    msg.withdrawn_at, msg.withdrawn_by = utcnow(), (by or "unknown")[:160]
    await session.flush()
    return {"reversed": True, "message_id": str(msg.id), "had_been_read": bool(msg.read_by_client),
            "note": "Message withdrawn from the client's thread and kept on file."
                    + (" The client had already read it: write to them if it needs correcting." if msg.read_by_client else "")}


# ── What went out, or waits to, from before ───────────────────────────────────────────────────

async def old_text(session: AsyncSession, firm_id: uuid.UUID) -> dict:
    """Read-only. Client-care messages that carried staff text, client reports (drafts and published) carrying the
    house view nobody recorded, and undecided proposals that carry either."""
    names = dict((await session.execute(select(Household.id, Household.name).where(Household.firm_id == firm_id))).all())
    recs = {r.id: r for r in (await session.execute(select(Recommendation).where(
        Recommendation.firm_id == firm_id, Recommendation.agent_key == AGENT))).scalars().all()}
    sent = []
    for m in (await session.execute(select(Message).where(
            Message.firm_id == firm_id, Message.source_recommendation_id.is_not(None))
            .order_by(Message.created_at.asc()))).scalars().all():
        rec = recs.get(m.source_recommendation_id)
        if rec is None or m.body == words(rec.modified_payload or rec.payload):
            continue
        sent.append({"message_id": str(m.id), "household": names.get(m.household_id), "author": m.author_name,
                     "sent_at": m.created_at.isoformat() if m.created_at else None, "read_by_client": bool(m.read_by_client),
                     "carries": "the staff rationale" if m.body == (rec.rationale or "").strip() else
                                "the staff summary" if m.body == (rec.summary or "").strip() else "text that is not a drafted message",
                     "recommendation_id": str(rec.id), "proposal_status": str(rec.status),
                     "withdrawn": m.withdrawn_at is not None, "words": m.body})
    proposed = await reports.proposals(session, firm_id)
    drafts = []
    for r in (await session.execute(select(ClientReport).where(ClientReport.firm_id == firm_id)
                                    .order_by(ClientReport.created_at.asc()))).scalars().all():
        if not reports.invented_view(r):
            continue
        rec = proposed.get(str(r.id))
        drafts.append({"report_id": str(r.id), "household": names.get(r.household_id), "title": r.title, "period": r.period,
                       "status": str(r.status), "published_at": r.published_at.isoformat() if r.published_at else None,
                       "recommendation_id": str(rec.id) if rec else None, "proposal_status": str(rec.status) if rec else None})
    old_reports = {d["report_id"] for d in drafts}
    open_ = [{"recommendation_id": str(r.id), "title": r.title, "household": r.subject_label, "why": OLD_PROPOSAL}
             for r in recs.values()
             if str(r.status) == RecommendationStatus.PROPOSED.value and "message" not in (r.payload or {})]
    open_ += [{"recommendation_id": str(rec.id), "title": rec.title, "household": rec.subject_label, "why": OLD_REPORT}
              for report_id, rec in proposed.items()
              if report_id in old_reports and str(rec.status) == RecommendationStatus.PROPOSED.value]
    return {"messages": sent, "reports": drafts, "open_proposals": open_}


async def expire_old(session: AsyncSession, firm_id: uuid.UUID) -> list[dict]:
    """Close the undecided proposals `old_text` names, saying why, on the ledger. Idempotent. No message, report or
    decided proposal is touched."""
    from app.atlas import proposals

    closed = []
    for item in (await old_text(session, firm_id))["open_proposals"]:
        rec = (await session.execute(select(Recommendation).where(Recommendation.id == uuid.UUID(item["recommendation_id"]))
                                     .with_for_update().execution_options(populate_existing=True))).scalar_one()
        if str(rec.status) != RecommendationStatus.PROPOSED.value:
            continue
        await proposals.expire(session, rec, run_id=None, reason=item["why"])
        closed.append(item)
    await session.flush()
    return closed


def report_lines(found: dict, closed: list[dict] | None = None) -> list[str]:
    """`old_text`'s answer as lines a person reads in a terminal."""
    out = [f"Messages to clients carrying staff text: {len(found['messages'])}"]
    for m in found["messages"]:
        out.append(f"  {m['sent_at']} {m['household']}: sent as {m['author']}, {m['carries']}, "
                   f"{'read' if m['read_by_client'] else 'unread'}{', withdrawn' if m['withdrawn'] else ''}. "
                   f"Proposal {m['recommendation_id']} ({m['proposal_status']}). Words: {' '.join(m['words'].split())}")
    out.append(f"Reports carrying a house view nobody recorded: {len(found['reports'])}")
    for r in found["reports"]:
        out.append(f"  {r['household']}: {r['title']} ({r['period']}), {r['status']}"
                   + (f", published {r['published_at']}" if r["published_at"] else "")
                   + (f". Proposal {r['recommendation_id']} ({r['proposal_status']})" if r["recommendation_id"] else ". No proposal"))
    if closed is None:
        out.append(f"Undecided proposals carrying either: {len(found['open_proposals'])} (none closed: this run only reads)")
        closed = found["open_proposals"]
    else:
        out.append(f"Undecided proposals closed: {len(closed)}")
    out += [f"  {p['title']} ({p['recommendation_id']})" for p in closed]
    return out
