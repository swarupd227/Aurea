"""Client reports: what the Reports page and the conversation both read.

Research & Reporting drafts a report and proposes it. A report reaches a client one way, a person
approving that proposal, and leaves one way, that proposal being rolled back. So nothing here
publishes anything: a report is read together with its newest proposal, which says what can happen
to it next. Everything is firm-scoped: a report from another firm reads as not found. `release_refusal` is why a
draft may not reach its client: a house view nobody recorded, nothing saying what it rests on (report_basis.py), a
promise of return, a promotional text with no approval, or a price nobody accepted (report_release.py, B-513). `approver_refusal` is who may publish it: the household's
recorded adviser (B-499). Both are asked before an approval is spent and again as the report is published.
"""
from __future__ import annotations

import re
import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import advisers, report_basis
from app.core import decision_rights
from app.models.engagement import ClientReport
from app.models.enums import AgentKey, RecommendationStatus, ReportStatus
from app.models.governance import Recommendation
from app.models.graph import Household
from app.models.identity import User

STATUSES = ("all", "draft", "client_ready")
LIST_LIMIT = 200
_AGENT = AgentKey.RESEARCH_REPORTING.value
# The agents that draft a client report and propose it: the portfolio review, and the plan summary (B-196), which is
# drafted from the plan of record alone (plan_summary.py). Each keeps its own draft per household.
REPORT_AGENTS: tuple[str, ...] = (_AGENT, AgentKey.PLAN_SUMMARY.value, AgentKey.QUARTERLY_PACK.value)
_PUBLISHED = (RecommendationStatus.APPROVED.value, RecommendationStatus.MODIFIED.value,
              RecommendationStatus.EXECUTED.value)


# A draft whose figures are older than this is flagged on the card that would put it in front of the client (B-55).
# Thirty days is one monthly valuation cycle: past it the figures have missed at least one month-end valuation and a
# month of markets, and a firm reports monthly at the most often, so a client would be reading last period's numbers.
# A redraft (run research_reporting) refreshes the same draft and its date.
STALE_AFTER_DAYS = 30
_AS_AT = re.compile(r"As at (\d{4}-\d{2}-\d{2})")


def figures_as_of(report: ClientReport) -> date | None:
    """The day a draft's figures were taken: recorded on the draft by Research & Reporting, else read from the period
    it was drafted with ("As at YYYY-MM-DD"). None when neither says, and then no age is given, not a guess."""
    raw = (report.data or {}).get("as_of")
    if not raw:
        m = _AS_AT.search(report.period or "")
        raw = m.group(1) if m else None
    try:
        return date.fromisoformat(str(raw)) if raw else None
    except ValueError:
        return None


def age(report: ClientReport, today: date) -> dict:
    """How old a draft's figures are on `today`, and whether that is past STALE_AFTER_DAYS."""
    taken = figures_as_of(report)
    days = (today - taken).days if taken else None
    return {"as_of": taken.isoformat() if taken else None, "days": days,
            "stale": days is not None and days > STALE_AFTER_DAYS, "stale_after_days": STALE_AFTER_DAYS}


class ReportError(Exception):
    """A report that cannot be reached or changed, in words a person can act on."""


def client_text(report: ClientReport, *, disclosure: bool = True) -> str:
    """The words of a report as a client reads them: its title, then each section's heading and body. This is the text an advertisement approval is
    submitted for and cited against (B-332), so it is built one way only. With `disclosure` off, the firm's own recorded disclosure words are left out:
    what compliance wrote does not make a report promotional."""
    parts = [report.title or ""]
    data = report.data or {}
    words: set[str] = set()
    if not disclosure:     # the firm's words, and a quarterly pack's approved blocks (B-512)
        words = {w for w in [(data.get("disclosure") or {}).get("words"),
                             *(b["words"] for b in (data.get("pack") or {}).get("block_words", []))] if w}
    for sec in report.sections or []:
        if isinstance(sec, dict) and sec.get("body") not in words:
            parts.append(f"{sec.get('heading') or ''}\n{sec.get('body') or ''}".strip())
    return "\n\n".join(p for p in parts if p).strip()


# The words Research & Reporting once wrote for every report with no model: a house view nobody recorded (B-498).
_INVENTED_VIEW = re.compile(r"remains positioned in line with .{0,200}?house view\s+\W\s+a neutral\s+stance with a quality tilt\.", re.S)


def invented_view(report: ClientReport) -> bool:
    return bool(_INVENTED_VIEW.search(client_text(report)))


async def promotion_refusal(session: AsyncSession, firm, report: ClientReport) -> str | None:
    """Why a report may not reach a client yet: in an Indian firm a report that promises a return or safety never does, and a promotional one (marked
    so on it, or read so by the advertising check) cites an advertisement approval whose approved wording is its text. None for a plain report, for a
    firm outside India, and when the approval stands."""
    from app.aurea_core import ad_approval, advertising

    promise = advertising.refusal(firm, client_text(report), what="report")
    if promise:
        return promise
    data = report.data or {}
    if not ad_approval.classify(firm, client_text(report, disclosure=False), promotional=data.get("promotional"))["promotional"]:
        return None
    result = await ad_approval.gate(session, firm, client_text(report), promotional=data.get("promotional"), approval_id=data.get("ad_approval_id"), strict=False)
    return result["refusal"]


async def release_refusal(session: AsyncSession, firm, report: ClientReport) -> str | None:
    """Why this draft may not be published to its client, or None."""
    if invented_view(report):
        return ("This draft carries a house view nobody recorded (text written when no model was available). Redraft the report.")
    from app.aurea_core import quarterly_pack, report_release

    return (report_basis.release_refusal(firm, report.data) or await quarterly_pack.release_refusal(session, firm, report.data)
            or await promotion_refusal(session, firm, report)
            or await report_release.refusal(session, firm, report))     # B-513: a synthetic, stale or missing price


async def approver_refusal(session: AsyncSession, firm, report: ClientReport, *, agent_key, user_id) -> str | None:
    """Why this person may not publish this report to its client, or None (B-499): only the household's recorded adviser
    approves one. A plan summary for a household with no adviser on record keeps its own rule, any adviser (B-196)."""
    key = str(getattr(agent_key, "value", agent_key))
    user = await session.get(User, user_id) if user_id else None
    if user is None or user.firm_id != firm.id:
        return "A report is published only when the client's adviser approves it."
    try:
        decision_rights.check(user.role, key, "approve")
    except decision_rights.DecisionForbidden as exc:
        return str(exc)
    household = await session.get(Household, report.household_id)
    name = household.name if household else "This household"
    adviser = await advisers.adviser_of(session, firm.id, report.household_id)
    if adviser is None and key in decision_rights.PLAN_SUMMARY_AGENTS:
        return None
    if adviser is None or adviser.firm_id != firm.id or not adviser.is_active:
        return (f"Not published: {name} has no active adviser on record (unassigned). Assign one with assign_adviser, "
                "then they approve it.")
    if adviser.id != user.id:
        return f"{name} is {adviser.full_name}'s client, so only they may approve a report to them."
    return None


async def proposal_refusal(session: AsyncSession, firm, rec, *, user_id, changed: dict | None = None) -> str | None:
    """`approver_refusal` and `release_refusal` for a proposal that would publish a report, asked before the approval is
    spent. `changed` is a modified payload. None for any other proposal, and for one whose report is gone (approving it
    publishes nothing)."""
    if str(rec.agent_key) not in REPORT_AGENTS:
        return None
    report = await of_proposal(session, firm.id, changed or rec.modified_payload or rec.payload)
    if report is None:
        return None
    if rec.subject_type == "household" and rec.subject_id and report.household_id != rec.subject_id:
        return "That report is another household's, so this proposal does not publish it."
    return (await approver_refusal(session, firm, report, agent_key=rec.agent_key, user_id=user_id)
            or await release_refusal(session, firm, report))


def asked_of(rec: Recommendation, held: dict, user_id) -> bool:
    """Whether a report's proposal waits for this adviser: the household is theirs (`held` is advisers.of_households),
    or it is a plan summary for a household nobody holds."""
    home = held.get(rec.subject_id)
    return home == user_id or (home is None and str(rec.agent_key) in decision_rights.PLAN_SUMMARY_AGENTS)


async def for_firm(session: AsyncSession, firm_id: uuid.UUID, *, status: str = "all",
                   household_id: uuid.UUID | None = None) -> list[ClientReport]:
    """Newest first."""
    stmt = select(ClientReport).where(ClientReport.firm_id == firm_id)
    if status != "all":
        stmt = stmt.where(ClientReport.status == status)
    if household_id:
        stmt = stmt.where(ClientReport.household_id == household_id)
    return list((await session.execute(
        stmt.order_by(ClientReport.created_at.desc()).limit(LIST_LIMIT))).scalars().all())


async def get(session: AsyncSession, firm_id: uuid.UUID, report_id: uuid.UUID) -> ClientReport:
    r = await session.get(ClientReport, report_id)
    if r is None or r.firm_id != firm_id:
        raise ReportError(f"Report {report_id} not found or access denied")
    return r


async def of_proposal(session: AsyncSession, firm_id: uuid.UUID, payload: dict | None) -> ClientReport | None:
    """The report a proposal is about, if it is one and it is still there."""
    try:
        return await get(session, firm_id, uuid.UUID(str((payload or {}).get("report_id"))))
    except (ValueError, ReportError):
        return None


async def proposals(session: AsyncSession, firm_id: uuid.UUID) -> dict[str, Recommendation]:
    """The newest proposal about each report, by report id. A seeded report has none."""
    rows = (await session.execute(
        select(Recommendation).where(Recommendation.firm_id == firm_id, Recommendation.agent_key.in_(REPORT_AGENTS))
        .order_by(Recommendation.created_at.desc()))).scalars().all()
    out: dict[str, Recommendation] = {}
    for rec in rows:
        report_id = (rec.payload or {}).get("report_id")
        if not report_id:
            continue
        held = out.get(str(report_id))
        # Two raised in one transaction share its timestamp: the one a redraft superseded is not the newest.
        if held is None or (held.created_at == rec.created_at and str(held.status) == RecommendationStatus.EXPIRED.value
                            and str(rec.status) != RecommendationStatus.EXPIRED.value):
            out[str(report_id)] = rec
    return out


async def waiting_draft(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID, *,
                        agent: str = _AGENT) -> ClientReport | None:
    """The household's draft from `agent` still waiting for a decision, if it has one. A portfolio review and a plan
    summary each keep their own, so redrafting one never rewrites the other."""
    rows = (await session.execute(
        select(Recommendation).where(Recommendation.firm_id == firm_id, Recommendation.agent_key == agent,
                                     Recommendation.subject_id == household_id,
                                     Recommendation.status == RecommendationStatus.PROPOSED)
        .order_by(Recommendation.created_at.desc()))).scalars().all()
    for rec in rows:
        report = await of_proposal(session, firm_id, rec.payload)
        if report and str(report.status) == ReportStatus.DRAFT.value:
            return report
    return None


def withdrawable(report: ClientReport, rec: Recommendation | None) -> bool:
    """With the client, through a proposal that can be rolled back. A seeded report has no proposal."""
    return str(report.status) == ReportStatus.CLIENT_READY.value and rec is not None and str(rec.status) in _PUBLISHED


def _view(r: ClientReport, household: str | None, rec: Recommendation | None, *, full: bool) -> dict:
    out = {
        "id": str(r.id), "title": r.title, "period": r.period, "status": str(r.status),
        "kind": (r.data or {}).get("kind") or "portfolio_review",
        "household_id": str(r.household_id), "household_name": household, "n_sections": len(r.sections or []),
        "published_at": r.published_at.isoformat() if r.published_at else None,
        "recommendation_id": str(rec.id) if rec else None,
        "proposal_status": str(rec.status) if rec else None,
        "awaiting_decision": rec is not None and str(rec.status) == RecommendationStatus.PROPOSED.value,
        "can_withdraw": withdrawable(r, rec),
        **report_basis.summary(r.data),
    }
    return {**out, "sections": r.sections or [], "data": r.data or {}} if full else out


async def views(session: AsyncSession, firm_id: uuid.UUID, rows: list[ClientReport], *, full: bool = False) -> list[dict]:
    names = {h.id: h.name for h in (await session.execute(
        select(Household).where(Household.firm_id == firm_id))).scalars().all()}
    latest = await proposals(session, firm_id)
    out = [_view(r, names.get(r.household_id), latest.get(str(r.id)), full=full) for r in rows]
    # Where each household's reconciliation stands, for staff beside its report; it holds none back (B-472).
    from app.aurea_core import recon_queue

    standing = await recon_queue.beside(session, firm_id, [r.household_id for r in rows])
    if standing is not None:
        for view in out:
            view["reconciliation"] = standing["households"].get(view["household_id"])
    return out
