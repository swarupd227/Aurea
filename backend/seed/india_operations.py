"""The operations story on the demonstration firm (B-483, India L200-4 section 10).

Everything here is invented for the demonstration firm and says so. Each record goes through the function a person's own entry goes
through, so it answers to the same checks; every figure shown afterwards is worked by the product, and nothing is typed to match the
document's numbers. The parts the other items already add (the statement file with its timing breaks, B-470; the rights issue with its
election deadline, B-469; the transaction register, B-466; the failed SIP debits, B-465) are read, not written again.

  the model      Core Balanced v2026.5: research puts forward a move of five points from the equity line to the gilt line, a different
                 person of the portfolio team approves it. The weights are invented and recommend nothing
  the campaign   the portfolio team opens it for that version, with a window and one chase day. Opening runs the rebalancer for each
                 follower and every run stops at a proposal
  three answers  an adviser approves three proposals that need the client's consent, so the approval places nothing. One consent request
                 is sent in the secure thread with a last day to answer, and left unanswered: the worker chases it and then expires it.
                 One client declines and one asks for changes, both recorded as simulated answers
  the breaks     operations gives each timing break an owner and a note, records the review, and certifies the consolidated statement
                 for its period (partial where holdings could not be compared)
  one error      a wrong-plan error with its cause, left for compliance to review. No order is linked and no cost is recorded

**No holding, cash, lot, trade or order is written.** A consent recorded as given would place orders, so none is. No offsetting order is
placed for the error. No payout is recorded (payout promises, B-473, are not built). The campaign is not closed: its window is open, and
closing is a person's.

Run from `seed.india_demo_backfill`, after the statement file. Each part is added once and left out where a person has recorded
something it would stand on or change: another version of the model, a campaign of it not closed, a consent waiting on a follower, a
note on a break, a review or certificate, a statement of theirs on the same source.
"""
from __future__ import annotations

import re
import uuid
from datetime import date, timedelta

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.atlas import runtime
from app.aurea_core import (ad_approval, advisers, consent, consent_requests, error_register, firm_time, licences, markets, messages,
                            model_campaign, model_governance, pre_advice, recon_queue, reconciliation, statement_files, whatsapp)
from app.core.db import utcnow
from app.models.consent import TradeConsent
from app.models.corporate_actions import CorporateAction
from app.models.enums import HumanAction, UserRole
from app.models.error_register import ErrorRecord
from app.models.governance import Recommendation
from app.models.graph import Mandate
from app.models.identity import User
from app.models.model_campaign import ModelCampaign
from app.models.portfolio import ModelPortfolio, Price
from app.models.recon_queue import ReconCertificate, ReconReview
from app.models.reconciliation import CustodyStatement, ReconBreak
from app.models.statement_files import StatementFile
from app.models.tenant import Firm
from app.models.trading import Order
from seed import india_statement_files

log = structlog.get_logger(__name__)

SOURCE = "Demonstration record, invented for the demonstration firm"
BY = "seed: India operations (demonstration)"

MODEL = "Core Balanced"
WAS, LABEL = "v2026.4", "v2026.5"
FROM, TO, SHIFT = "NIFTYBEES.NS", "GILT5YBEES.NS", 0.05
PACK = (f"{SOURCE}: moves five points from the equity line to the gilt line, to show a new version put to its followers. The weights "
        "are invented. It is not research and recommends nothing.")
PACK_DOCUMENT = "Demonstration proposal pack for v2026.5, invented"
MINUTES = "Demonstration committee minutes for v2026.5, invented"

WINDOW_DAYS = 14          # the campaign's window, from the day it is opened
CHASE_DAY = 1             # days after the request is sent
ANSWER_DAYS = 1           # the sent request's last day, from the day it is sent
REASON = f"{SOURCE}: Core Balanced v2026.5 put to its followers for their consent."
APPROVED = f"{SOURCE}: approved so that the client's consent can be asked."
ASKED = f"{SOURCE}: the new model version moves part of the equity line to the gilt line."
# Which proposal gets which answer, by the holder named first on the mandate; the first of each that has an open proposal.
SENT_AND_UNANSWERED = ("Sameer Mehta", "Anjali Mehta")
ANSWERS = (
    (("Rajesh Sharma HUF", "Subir Banerjee"), False, f"{SOURCE}: the client declined these trades."),
    (("Meera Sharma",), True, f"{SOURCE}: the client asks for the sales to be spread over two tax years."),
)

NOTES = {
    "nav_date_difference": f"{SOURCE}: timing. The NAV day on the order's record is after the statement's date; a later statement "
                           "should show the units.",
    "not_yet_in_feed": f"{SOURCE}: timing. The units are expected in the registrar's file on the day recorded; a later statement "
                       "should show them.",
}
OTHER_NOTE = f"{SOURCE}: under review against the registrar's next file."
REVIEW = f"{SOURCE}: the standing breaks were gone through; each has an owner and a note."
CERTIFIED = f"{SOURCE}: certifies what the demonstration statement compared, and names what it could not."

ERROR = (f"{SOURCE}: a purchase instruction named the regular plan where the direct plan was meant. No order on the blotter is linked, "
         "because the demonstration books none for it.")
CAUSE = f"{SOURCE}: the plan was taken down wrongly from the instruction."
DONE = (f"{SOURCE}: left for compliance to review. No offsetting order is placed and no cost is recorded, because no document states "
        "one.")


class _LeftOut(Exception):
    """A part of the story that is not added, with the reason; its savepoint is undone."""


async def _person(s: AsyncSession, firm: Firm, role: UserRole) -> User:
    user = (await s.execute(select(User).where(User.firm_id == firm.id, User.role == role, User.is_active.is_(True))
                            .order_by(User.email).limit(1))).scalars().first()
    if user is None:
        raise _LeftOut(f"nobody active here holds the {role.value.replace('_', ' ')} role.")
    return user


def _weekday_before(day: date) -> date:
    day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _holder(mandate_name: str) -> str:
    return re.split(r" [-—] ", mandate_name)[0]


# -- The model and its campaign ------------------------------------------------------------------------------------------

async def _campaign(s: AsyncSession, firm: Firm, skipped: list[str]) -> int:
    model = (await s.execute(select(ModelPortfolio).where(ModelPortfolio.firm_id == firm.id, ModelPortfolio.name == MODEL)
                             .order_by(ModelPortfolio.created_at).limit(1))).scalars().first()
    if model is None:
        raise _LeftOut(f"the firm has no {MODEL} model.")
    campaigns = (await s.execute(select(ModelCampaign).where(ModelCampaign.firm_id == firm.id,
                                                             ModelCampaign.model_id == model.id))).scalars().all()
    if any(c.reason == REASON for c in campaigns):
        return 0
    stands = await model_governance.in_force(s, firm_id=firm.id, model_id=model.id)
    if stands is None or stands.label != WAS or not stands.demonstration:
        raise _LeftOut(f"the version of {MODEL} in force is not the demonstration's {WAS}, so no version is added over it.")
    for c in campaigns:
        if await model_campaign.closed(s, c) is None:
            raise _LeftOut(f"a campaign of {MODEL} {c.version_label} is on record and not closed, and a new version would supersede it.")
    for mandate in await model_governance.followers(s, firm_id=firm.id, model_id=model.id):
        if await consent.waiting_on_mandate(s, mandate.id):
            raise _LeftOut(f"{mandate.name} has an approved proposal waiting for the client's consent, which a new version would stop.")
    held = {l.symbol: l for l in stands.lines}
    if FROM not in held or TO not in held or held[FROM].target_weight <= SHIFT:
        raise _LeftOut(f"{MODEL} {WAS} does not hold the two lines the demonstration moves between.")
    for line in stands.lines:
        if line.instrument_id and not (await s.execute(select(Price.id).where(
                Price.instrument_id == line.instrument_id, Price.is_real.is_(True)).limit(1))).first():
            raise _LeftOut(f"{line.symbol} has no real price on file yet; run the backfill again after prices sync.")
    research = await _person(s, firm, UserRole.RESEARCH_CIO)
    manager = await _person(s, firm, UserRole.PORTFOLIO_TEAM)
    moved = {FROM: -SHIFT, TO: SHIFT}
    lines = [{"symbol": l.symbol, "asset_class": l.asset_class,
              "target_weight": round(l.target_weight + moved.get(l.symbol, 0.0), 5)} for l in stands.lines]
    await model_governance.propose(s, firm, research, model=MODEL, lines=lines, pack=PACK, pack_document=PACK_DOCUMENT, label=LABEL,
                                   demonstration=True)
    await model_governance.decide(s, firm, manager, model=MODEL, decision="approve", minutes_document=MINUTES)
    opened = await model_campaign.open_campaign(
        s, firm, manager, demonstration=True, model=MODEL, reason=REASON, chase_days=[CHASE_DAY],
        window_ends=firm_time.today(firm) + timedelta(days=WINDOW_DAYS))
    return 2 + await _answers(s, firm, opened["campaign"], skipped)


async def _for_consent(s: AsyncSession, firm: Firm, rows: list[dict], holders: tuple[str, ...]) -> tuple[Recommendation, User]:
    """The first of these holders' open proposals whose approval would wait for the client's consent, approved by the household's
    recorded adviser. Never one whose approval would place an order."""
    for holder in holders:
        row = next((r for r in rows if _holder(r["mandate"]) == holder and r["state"] == "proposed" and r["needs_consent"]), None)
        if row is None:
            continue
        rows.remove(row)
        rec = await s.get(Recommendation, uuid.UUID(row["recommendation_id"]))
        mandate = await s.get(Mandate, rec.subject_id)
        track = licences.track_for(firm, mandate)
        if not (track and track.may_execute and track.per_trade_consent and (rec.payload or {}).get("order_set")):
            raise _LeftOut(f"approving the proposal for {holder} would not wait for the client's consent.")
        adviser = await advisers.adviser_of(s, firm.id, uuid.UUID(row["household_id"]))
        if adviser is None or adviser.role != UserRole.ADVISER:
            raise _LeftOut(f"{row['client']} has no recorded adviser to approve it.")
        await runtime.decide(s, firm=firm, recommendation=rec, action=HumanAction.APPROVE, actor_id=adviser.id, actor_label=BY,
                             note=APPROVED)
        waiting = (await s.execute(select(TradeConsent).where(TradeConsent.recommendation_id == rec.id))).scalar_one_or_none()
        if waiting is None or waiting.status != "awaiting" or await _orders(s, rec):
            raise _LeftOut(f"approving the proposal for {holder} did not leave it waiting for consent, so it is undone.")
        return rec, adviser
    raise _LeftOut(f"no open proposal needing consent for {' or '.join(holders)}.")


async def _orders(s: AsyncSession, rec: Recommendation) -> int:
    return (await s.execute(select(func.count()).select_from(Order).where(Order.recommendation_id == rec.id))).scalar_one()


async def _answers(s: AsyncSession, firm: Firm, campaign: ModelCampaign, skipped: list[str]) -> int:
    """The three approvals and what became of each request: how many records were added. Each is undone alone where something
    refuses it."""
    rows = await model_campaign.members(s, firm, campaign)
    refusals = (_LeftOut, pre_advice.PreAdviceError, consent.ConsentError, consent_requests.ConsentRequestError,
                whatsapp.WhatsappError, messages.MessageError, ad_approval.AdApprovalError)

    async def unanswered() -> None:
        rec, adviser = await _for_consent(s, firm, rows, SENT_AND_UNANSWERED)
        # The checks a person's send makes (llm/consent_request_executors.py), in the secure thread.
        ready = await consent_requests.prepare_send(
            s, firm, UserRole.ADVISER, recommendation_id=rec.id, expires_on=firm_time.today(firm) + timedelta(days=ANSWER_DAYS),
            reason=ASKED, lock=True)
        plan = await whatsapp.plan(s, firm, ready["household"], body=ready["body"], channel="portal")
        if plan["translation_state"] != "english":
            raise _LeftOut(f"{ready['household'].name} reads another language, and no translation is invented.")
        await ad_approval.gate(s, firm, plan["local"], promotional=None, approval_id=None)
        sent = messages.from_firm(firm.id, ready["household"].id, plan["local"], author=adviser.full_name)
        s.add(sent)
        await s.flush()
        await consent_requests.record_send(s, firm, ready, sent, channel=plan["channel"], english=plan["english"], by=BY)

    async def answered(holders: tuple[str, ...], wants_changes: bool, note: str) -> None:
        rec, _ = await _for_consent(s, firm, rows, holders)
        await runtime.client_response(s, firm=firm, recommendation=rec, given=False, channel="simulated", evidence_ref=None, note=note,
                                      actor_label=BY, wants_changes=wants_changes)

    steps = [("the unanswered consent request", unanswered)]
    steps += [("a simulated answer", lambda a=answer: answered(*a)) for answer in ANSWERS]
    added = 0
    for part, step in steps:
        try:
            async with s.begin_nested():
                await step()
        except refusals as exc:
            skipped.append(f"Operations story: {part} is left out: {exc}")
            continue
        added += 2          # the approval, and the request sent or the answer
    return added


# -- The breaks and the certificate ---------------------------------------------------------------------------------------

async def _certificate(s: AsyncSession, firm: Firm, skipped: list[str]) -> int:
    file = (await s.execute(select(StatementFile).where(StatementFile.firm_id == firm.id,
                                                        StatementFile.imported_by == india_statement_files.BY)
                            .order_by(StatementFile.as_of).limit(1))).scalars().first()
    if file is None:
        raise _LeftOut("the demonstration statement file with timing breaks (B-470) is not on file, so there is no break to document "
                       "and nothing to certify.")
    name = statement_files.SOURCES[file.source_kind][file.source]
    key = f"{file.source_kind}:{name.casefold()}"
    ours = (await s.execute(select(CustodyStatement).where(
        CustodyStatement.firm_id == firm.id, CustodyStatement.source_kind == file.source_kind,
        CustodyStatement.custodian == name))).scalars().all()
    if any(st.file_id != file.id for st in ours):
        # A person has loaded this source since: its breaks, review and certificate are theirs to record.
        if (await s.execute(select(ReconCertificate.id).where(ReconCertificate.firm_id == firm.id,
                                                              ReconCertificate.issued_by == BY).limit(1))).first():
            return 0
        raise _LeftOut(f"a person has loaded a statement from the {name} source, so its breaks and certificate are left to them.")
    operations = await _person(s, firm, UserRole.OPERATIONS)
    statements = {st.id for st in ours}
    standing = (await s.execute(select(ReconBreak).where(
        ReconBreak.firm_id == firm.id, ReconBreak.status.in_(reconciliation.ACTIVE_STATUSES),
        ReconBreak.statement_id.in_(list(statements))).order_by(ReconBreak.symbol))).scalars().all()
    issuers = set((await s.execute(select(ReconCertificate.issued_by).where(
        ReconCertificate.firm_id == firm.id, ReconCertificate.source_key == key))).scalars().all())
    if BY in issuers:
        return 0
    if issuers:
        raise _LeftOut(f"a certificate for the {name} source is already on record, so its breaks are left as they are.")
    added = 0
    for b in standing:
        if b.owner_id or any(h.get("note") for h in b.history or []):
            continue                    # somebody has said where it stands
        await recon_queue.record_follow_up(s, firm, UserRole.OPERATIONS, by=BY, break_ids=[b.id], owner=operations.email,
                                           note=NOTES.get(b.cause, OTHER_NOTE))
        added += 1
    if standing and not (await s.execute(select(ReconReview.id).where(ReconReview.firm_id == firm.id).limit(1))).first():
        await recon_queue.record_review(s, firm, UserRole.OPERATIONS, by=BY, note=REVIEW)
        added += 1
    await recon_queue.issue_certificate(s, firm, UserRole.OPERATIONS, by=BY, source=key,
                                        period_start=file.as_of.replace(day=1), period_end=file.as_of, note=CERTIFIED)
    return added + 1


# -- The error -------------------------------------------------------------------------------------------------------------

async def _error(s: AsyncSession, firm: Firm, skipped: list[str]) -> int:
    if (await s.execute(select(ErrorRecord.id).where(ErrorRecord.firm_id == firm.id, ErrorRecord.recorded_by == BY).limit(1))).first():
        return 0
    today = firm_time.today(firm)
    got = await error_register.record_error(s, firm, UserRole.OPERATIONS, by=BY, error_class="wrong_plan", summary=ERROR,
                                            occurred_on=_weekday_before(today), found_on=today)
    reference = got["recorded"]
    await error_register.record_step(s, firm, UserRole.OPERATIONS, by=BY, error=reference, kind="root_cause",
                                     root_cause="instruction_capture", note=CAUSE)
    await error_register.record_step(s, firm, UserRole.OPERATIONS, by=BY, error=reference, kind="note", note=DONE)
    return 3


# -- The story -------------------------------------------------------------------------------------------------------------

async def add(s: AsyncSession, firm: Firm, skipped: list[str]) -> int:
    """How many demonstration records were added. A part that is refused or left out is named in `skipped` and undone alone."""
    market = markets.for_firm(firm)
    if not (firm.settings or {}).get("demonstration") or not market or market.code != "IN":
        return 0
    added = 0
    refusals = (_LeftOut, model_governance.ModelError, model_campaign.CampaignError, reconciliation.ReconciliationError,
                error_register.ErrorRegisterError)
    for part, step in (("the model-change campaign", _campaign), ("the reconciliation certificate", _certificate),
                       ("the wrong-plan error", _error)):
        left: list[str] = []
        try:
            async with s.begin_nested():
                added += await step(s, firm, left)
        except refusals as exc:
            skipped.append(f"Operations story: {part} is left out: {exc}")
            log.warning("india_operations_skipped", part=part, why=str(exc)[:500])
            continue
        skipped.extend(left)
    # The corporate-action deadline is B-469's rights issue, added once: no event is invented here. Said where this run added the
    # story and none is ahead.
    if added and not (await s.execute(select(CorporateAction.id).where(
            CorporateAction.firm_id == firm.id, CorporateAction.election_deadline >= utcnow()).limit(1))).first():
        skipped.append("Operations story: no corporate-action election deadline is ahead, and no event is added for one.")
    await s.flush()
    return added
