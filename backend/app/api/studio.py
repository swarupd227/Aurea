"""Aurea Studio API — the adviser cockpit surfaces (spec §8, Table 13)."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.atlas import history as history_svc
from app.atlas.base import Subject
from app.atlas.runtime import AgentPausedError, run_agent
from app.core.db import get_db
from app.core.security import STAFF_ROLES, get_current_user, staff_user, require_roles
from app.llm.service import firm_llm_creds, llm_service
from app.models.enums import AgentKey, AgentRunStatus, HumanAction, MandateType, RecommendationStatus, UserRole
from app.models.governance import AgentRun, Recommendation
from app.models.graph import Mandate
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/studio", tags=["studio"], dependencies=[Depends(staff_user)])


class DecisionIn(BaseModel):
    action: HumanAction
    note: str | None = None
    modified_payload: dict | None = None
    # For a proposal that sends a message to a client: the words the person was shown (B-498).
    seen_words: str | None = None


DECISIONS = ("approve", "modify", "dismiss", "revise", "rollback")


def _rights(role, agent_key) -> dict[str, bool]:
    """What this role may do to this agent's proposal, so a page shows only the buttons that work."""
    from app.core import decision_rights
    from app.models.enums import UserRole

    role = UserRole(role)
    return {d: role in decision_rights.roles_for(agent_key, d) for d in DECISIONS}


def _rec_dict(r: Recommendation, role=None) -> dict:
    out = {
        "id": str(r.id), "run_id": str(r.run_id), "agent_key": r.agent_key, "tier": r.tier,
        "status": r.status, "title": r.title, "summary": r.summary, "rationale": r.rationale,
        "confidence": r.confidence, "priority": r.priority, "subject_label": r.subject_label,
        "subject_type": r.subject_type, "subject_id": str(r.subject_id) if r.subject_id else None,
        "payload": r.modified_payload or r.payload, "evidence": r.evidence, "citations": r.citations,
        "decision_note": r.decision_note,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "decided_at": r.decided_at.isoformat() if r.decided_at else None,
    }
    if role is not None:
        out["rights"] = _rights(role, r.agent_key)
    return out


@router.get("/feed")
async def nba_feed(
    status: str = "open", user: User = Depends(get_current_user),
    firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db),
):
    """The next-best-action feed: prioritised open recommendations across the book.

    An adviser's feed leads with their own households (B-126), as the figures above it count only those
    (`advisers.day`): each item says whether it is `mine`, theirs come first in priority order, and the rest of the
    firm's follow, because a household nobody holds still needs someone to see it. Other roles read the firm's."""
    from app.aurea_core import advisers
    from app.core.decision_rights import unseen_agents

    stmt = select(Recommendation).where(Recommendation.firm_id == firm.id, Recommendation.agent_key.notin_(unseen_agents(user.role)))
    if status == "open":
        stmt = stmt.where(Recommendation.status == RecommendationStatus.PROPOSED)
    adviser = UserRole(user.role) == UserRole.ADVISER
    recs = (
        await db.execute(stmt.order_by(Recommendation.priority.asc(), Recommendation.created_at.desc()).limit(1000 if adviser else 200))
    ).scalars().all()
    if not adviser:
        return [_rec_dict(r, user.role) for r in recs]
    held = await advisers.of_households(db, firm.id)
    homes = await advisers.subject_households(db, firm.id, list(recs))
    mine = {r.id: held.get(homes.get(r.id)) == user.id or advisers.named_for(r, user.id) for r in recs}
    ordered = sorted(recs, key=lambda r: not mine[r.id])[:200]  # stable: priority order kept within each part
    return [{**_rec_dict(r, user.role), "mine": mine[r.id]} for r in ordered]


@router.get("/recommendations/{rec_id}")
async def recommendation_detail(
    rec_id: uuid.UUID, user: User = Depends(get_current_user),
    firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db),
):
    rec = await db.get(Recommendation, rec_id)
    if not rec or rec.firm_id != firm.id:
        raise HTTPException(status_code=404, detail="Recommendation not found")
    out = _rec_dict(rec, user.role)
    # A WARNING, never a block (B-298): the household's recorded adviser, who would approve a book-moving proposal, holds an expired NISM
    # certificate or none on file. Decision rights and the pre-advice gate are separate controls.
    from app.aurea_core import adviser_certification, advisers
    from app.core import decision_rights
    from app.models.enums import AgentKey

    if str(rec.status) == str(RecommendationStatus.PROPOSED) and adviser_certification.applies(firm) and decision_rights.moves_the_book(AgentKey(str(rec.agent_key))):
        home = (await advisers.subject_households(db, firm.id, [rec])).get(rec.id)
        found = await adviser_certification.warning_for_household(db, firm, home)
        if found:
            out["warnings"] = [{"kind": "adviser_certification", **found}]
    return out


@router.get("/recommendations/{rec_id}/compliance")
async def recommendation_compliance(
    rec_id: uuid.UUID, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)
):
    """The cited regulatory assessment for a recommendation (latest), for the Compliance panel."""
    from app.models.compliance import ComplianceCheck
    row = (await db.execute(
        select(ComplianceCheck).where(ComplianceCheck.recommendation_id == rec_id,
                                      ComplianceCheck.firm_id == firm.id)
        .order_by(ComplianceCheck.created_at.desc()).limit(1)
    )).scalar_one_or_none()
    if not row:
        return {"available": False}
    return {"available": True, "regime": row.regime, "version": row.framework_version,
            "status": row.status, "results": row.results}


@router.post("/recommendations/{rec_id}/decide")
async def decide_recommendation(
    rec_id: uuid.UUID, body: DecisionIn,
    user: User = Depends(require_roles(*STAFF_ROLES)),
    firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db),
):
    """The approve / modify / dismiss surface — the HITL gate (spec Table 13)."""
    from app.atlas.runtime import AlreadyDecidedError, decide  # local import to avoid cycle
    from app.aurea_core import pre_advice

    rec = await db.get(Recommendation, rec_id)
    if not rec or rec.firm_id != firm.id:
        raise HTTPException(status_code=404, detail="Recommendation not found")
    _require_right(user, rec, body.action.value)
    if rec.status != RecommendationStatus.PROPOSED:
        raise HTTPException(status_code=409, detail=f"Already {rec.status}")

    # A message goes only as it was seen (B-498): an approval sends back the words it showed, a change the new words.
    from app.aurea_core import client_outreach

    changed, seen = body.modified_payload, body.seen_words
    if client_outreach.sends_words(rec.agent_key) and body.action != HumanAction.DISMISS:
        if body.action == HumanAction.MODIFY:
            m = changed or {}
            try:
                if client_outreach.words(m) is None:
                    raise client_outreach.OutreachError("A change gives the words to send.")
                changed = {**(rec.payload or {}), **{k: m[k] for k in ("message", "promotional", "ad_approval_id") if k in m}}
                changed.pop("message_note", None)
                seen = client_outreach.words(changed)
            except client_outreach.OutreachError as exc:
                raise HTTPException(status_code=409, detail=str(exc))
        elif client_outreach.words(rec.payload) and seen is None:
            raise HTTPException(status_code=409, detail="Approving sends a message: give the words you were shown (seen_words).")

    try:
        rec = await decide(
            db, firm=firm, recommendation=rec, action=body.action,
            actor_id=user.id, actor_label=f"{user.full_name} ({user.role})",
            note=body.note, modified_payload=changed, seen_words=seen,
        )
    except AlreadyDecidedError as exc:
        # Lost a race with a concurrent decision — it took the proposal first.
        raise HTTPException(status_code=409, detail=str(exc))
    except pre_advice.PreAdviceError as exc:
        # An Indian adviser's client whose paperwork is not complete: nothing was decided.
        raise HTTPException(status_code=409, detail=str(exc))
    return _rec_dict(rec, user.role)


def _require_right(user: User, rec: Recommendation, decision: str) -> None:
    """403 unless this role may take this decision on this agent's proposal.

    Checked before the status so the answer to "may I" does not depend on whether someone
    else has already acted.
    """
    from app.core import decision_rights

    try:
        decision_rights.check(user.role, rec.agent_key, decision)
        decision_rights.named_decider(user.role, user.id, rec.agent_key, rec.payload, decision)
    except decision_rights.DecisionForbidden as exc:
        raise HTTPException(status_code=403, detail=str(exc))


class ReviseIn(BaseModel):
    note: str
    cgt_budget: float | None = None
    drift_band: float | None = None
    protect: list[str] | None = None  # holdings the adviser asked not to sell


@router.post("/recommendations/{rec_id}/revise")
async def revise_recommendation(
    rec_id: uuid.UUID, body: ReviseIn,
    user: User = Depends(require_roles(*STAFF_ROLES)),
    firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db),
):
    """Re-run the agent incorporating the adviser's comment, superseding the original proposal."""
    rec = await db.get(Recommendation, rec_id)
    if not rec or rec.firm_id != firm.id:
        raise HTTPException(status_code=404, detail="Recommendation not found")
    _require_right(user, rec, "revise")
    if rec.status != RecommendationStatus.PROPOSED:
        raise HTTPException(status_code=409, detail=f"Already {rec.status}")
    if rec.agent_key != AgentKey.DRIFT_REBALANCING.value or rec.subject_type != "mandate":
        raise HTTPException(status_code=400, detail="Revise is available for rebalancing proposals.")

    overrides = {"note": body.note}
    if body.cgt_budget is not None:
        overrides["cgt_budget"] = body.cgt_budget
    if body.drift_band is not None:
        overrides["drift_band"] = body.drift_band
    if body.protect:
        overrides["protect"] = body.protect

    mandate = await db.get(Mandate, rec.subject_id)
    mandate_type = MandateType(mandate.mandate_type) if mandate else None
    subject = Subject("mandate", rec.subject_id, rec.subject_label)

    try:
        run = await run_agent(db, firm=firm, agent_key=AgentKey.DRIFT_REBALANCING, subject=subject,
                              trigger="revise", mandate_type=mandate_type, overrides=overrides,
                              require_human=True)  # a revision comes back for a decision
    except AgentPausedError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    # Supersede the original proposal (full lineage kept).
    rec.status = RecommendationStatus.DISMISSED
    rec.decided_by = user.id
    rec.decided_at = func.now()
    rec.decision_note = f"Superseded by revision: {body.note}"

    new_recs = (
        await db.execute(select(Recommendation).where(Recommendation.run_id == run.id))
    ).scalars().all()
    for nr in new_recs:
        nr.payload = {**(nr.payload or {}), "revised_from": str(rec.id), "revision_note": body.note}

    from app.provenance import ledger
    await ledger.append_entry(db, firm_id=firm.id, event_type="revision", agent_key=rec.agent_key,
                              run_id=run.id, recommendation_id=rec.id, actor=f"{user.full_name} ({user.role})",
                              content={"superseded": str(rec.id), "note": body.note, "overrides": overrides,
                                       "new_recommendations": [str(r.id) for r in new_recs]})
    await db.flush()

    if not new_recs:
        return {"revised": True, "new_recommendation": None,
                "message": "After your changes there is nothing to rebalance — within tolerance."}
    return {"revised": True, "new_recommendation": _rec_dict(new_recs[0], user.role)}


@router.post("/scan")
async def book_scan(
    agent: str = "next_best_action",
    user: User = Depends(staff_user),
    firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db),
):
    """Run any agent that works across the whole book (firm subject) and surface new items (B-15). It used to
    know three agents and quietly ran next-best-action for any other name. An agent that needs a client, a
    mandate, a meeting or a case is named as such; who may start one is agent_runs' rule, the conversation's;
    and an agent that moves a book stops at a proposal, as a run a person starts there does."""
    from app.core import agent_runs

    try:
        key = AgentKey(agent)
    except ValueError:
        raise HTTPException(status_code=422, detail=f"There is no agent called '{agent}'.")
    if key in agent_runs.SUBJECT_REQUIRED:
        raise HTTPException(status_code=422, detail=f"{key.value} works on one {agent_runs.SUBJECT_REQUIRED[key].replace('_', ' ')}, "
                                                    "not the whole book.")
    if not agent_runs.may_run(user.role, key):
        raise HTTPException(status_code=403, detail=agent_runs.NOT_FROM_CONVERSATION.get(key)
                            or f"Your role does not start {key.value}.")
    try:
        run = await run_agent(db, firm=firm, agent_key=key, subject=Subject("firm", firm.id, firm.name), trigger="book_scan",
                              require_human=agent_runs.forced_to_proposal(key))
    except AgentPausedError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    n = (
        await db.execute(
            select(func.count(Recommendation.id)).where(Recommendation.run_id == run.id)
        )
    ).scalar_one()
    return {"run_id": str(run.id), "agent": key.value, "items_surfaced": n}


@router.post("/recommendations/{rec_id}/rollback")
async def rollback_recommendation(
    rec_id: uuid.UUID, body: dict | None = None,
    user: User = Depends(require_roles(*STAFF_ROLES)),
    firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db),
):
    """Reverse an approved/modified/executed recommendation (spec §10.2 — rollback first-class)."""
    from app.atlas.runtime import rollback as do_rollback

    rec = await db.get(Recommendation, rec_id)
    if not rec or rec.firm_id != firm.id:
        raise HTTPException(status_code=404, detail="Recommendation not found")
    _require_right(user, rec, "rollback")
    try:
        rec = await do_rollback(db, firm=firm, recommendation=rec, actor_id=user.id,
                                actor_label=f"{user.full_name} ({user.role})",
                                note=(body or {}).get("note"))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return _rec_dict(rec, user.role)


class DraftCommIn(BaseModel):
    tone: str = "formal"  # formal / warm
    output_type: str = "email"  # email / letter / sms_summary


@router.post("/recommendations/{rec_id}/draft-communication")
async def draft_communication(
    rec_id: uuid.UUID, body: DraftCommIn,
    user: User = Depends(require_roles(*STAFF_ROLES)),
    firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db),
):
    """Draft a client-facing communication from an approved recommendation (G5)."""
    from app.provenance import ledger as _ledger

    rec = await db.get(Recommendation, rec_id)
    if not rec or rec.firm_id != firm.id:
        raise HTTPException(status_code=404, detail="Recommendation not found")

    client_name = rec.subject_label or "Valued client"
    tone_desc = "warm and approachable" if body.tone == "warm" else "formal and professional"
    type_desc = {
        "email": "a concise client email (subject line + 3–4 paragraphs)",
        "letter": "a formal client letter (greeting, body paragraphs, sign-off)",
        "sms_summary": "a short SMS-ready summary (under 160 characters)",
    }.get(body.output_type, "a client email")

    prompt = (
        f"You are a wealth adviser drafting {type_desc} to inform a client about "
        f"a portfolio recommendation that has been reviewed and approved.\n\n"
        f"Client name: {client_name}\n"
        f"Recommendation title: {rec.title}\n"
        f"Summary: {rec.summary}\n"
        f"Rationale: {rec.rationale}\n\n"
        f"Tone: {tone_desc}. Do not include specific amounts of money or order details. "
        f"Use plain language the client will understand. "
        f"If writing an email or letter, begin with a subject line prefixed 'Subject: '."
    )

    try:
        creds = await firm_llm_creds(db, firm)
        svc = llm_service(creds)
        resp = await svc.complete([{"role": "user", "content": prompt}], max_tokens=600)
        text_out = resp.content if hasattr(resp, "content") else str(resp)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"LLM unavailable: {exc}")

    # Split subject from body if present
    subject = None
    body_text = text_out
    lines = text_out.strip().splitlines()
    if lines and lines[0].lower().startswith("subject:"):
        subject = lines[0][len("subject:"):].strip()
        body_text = "\n".join(lines[1:]).strip()

    await _ledger.append_entry(
        db, firm_id=firm.id, event_type="communication_drafted",
        agent_key=rec.agent_key, recommendation_id=rec.id,
        actor=f"{user.full_name} ({user.role})",
        content={"tone": body.tone, "output_type": body.output_type,
                 "subject": subject, "client_name": client_name},
    )

    return {"subject": subject, "body": body_text, "tone": body.tone, "output_type": body.output_type}


@router.get("/agent-value")
async def agent_value_route(days: int | None = None, agent_key: str | None = None, firm: Firm = Depends(current_firm),
                            user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """What each agent is worth, from its proposals, beside its tier (B-593). Compliance, a branch leader or the admin."""
    from app.aurea_core import agent_value

    try:
        agent_value.check_reader(user.role)
        return await agent_value.for_firm(db, firm, days=days, agent_key=agent_key)
    except agent_value.AgentValueError as exc:
        raise HTTPException(403 if "is read by" in str(exc) else 400, str(exc))


@router.get("/capacity")
async def capacity(firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """Capacity & outcomes — how AI-reclaimed time is translating into client outcomes."""
    return await history_svc.capacity_outcomes(db, firm.id)

# ── Notification bell feed ────────────────────────────────────────────────────

@router.get("/notifications")
async def get_notifications(
    user: User = Depends(get_current_user),
    firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)
):
    """Aggregated alert feed for the notification bell (pending recs + critical flags)."""
    from app.models.governance import SurveillanceFlag

    items = []

    # All staff: pending recommendations (highest-priority first, max 5), supervision only to its readers
    from app.core.decision_rights import unseen_agents

    recs = (await db.execute(
        select(Recommendation)
        .where(Recommendation.firm_id == firm.id, Recommendation.status == RecommendationStatus.PROPOSED,
               Recommendation.agent_key.notin_(unseen_agents(user.role)))
        .order_by(Recommendation.priority.asc(), Recommendation.created_at.desc())
        .limit(5)
    )).scalars().all()
    for r in recs:
        items.append({
            "type": "recommendation", "id": str(r.id),
            "title": r.title,
            "summary": (r.summary or "")[:80],
            "priority": r.priority, "agent_key": r.agent_key,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        })

    # Admin/compliance only: unresolved high/medium surveillance flags
    if user.role in ("admin", "compliance"):
        flags = (await db.execute(
            select(SurveillanceFlag)
            .where(
                SurveillanceFlag.firm_id == firm.id,
                SurveillanceFlag.resolved == False,
                SurveillanceFlag.severity.in_(["high", "medium"]),
            )
            .order_by(SurveillanceFlag.created_at.desc())
            .limit(5)
        )).scalars().all()
        for f in flags:
            items.append({
                "type": "surveillance", "id": str(f.id),
                "title": f"Compliance: {f.category}",
                "summary": (f.finding or "")[:80],
                "severity": f.severity,
                "created_at": f.created_at.isoformat() if f.created_at else None,
            })

    # Holding alerts (I8)
    from app.models.governance import SurveillanceFlag
    alerts = (await db.execute(
        select(SurveillanceFlag)
        .where(
            SurveillanceFlag.firm_id == firm.id,
            SurveillanceFlag.resolved == False,
            SurveillanceFlag.kind == "holding_alert",
        )
        .order_by(SurveillanceFlag.created_at.desc())
        .limit(5)
    )).scalars().all()
    for a in alerts:
        items.append({
            "type": "holding_alert", "id": str(a.id),
            "title": f"Holding alert: {a.category}",
            "summary": (a.finding or "")[:80],
            "severity": a.severity,
            "created_at": a.created_at.isoformat() if a.created_at else None,
        })

    return {"count": len(items), "pending_recs": len(recs), "items": items[:10]}


# ── I5: Cross-Household Family Aggregate ─────────────────────────────────────

@router.get("/family")
async def get_family_aggregate(
    household_id: uuid.UUID | None = None,
    person_id: uuid.UUID | None = None,
    firm: Firm = Depends(current_firm),
    db: AsyncSession = Depends(get_db),
):
    """The family around a household's members, or one person (`aurea_core/family.py`)."""
    from app.aurea_core import family

    try:
        return await family.for_anchor(db, firm.id, household_id=household_id, person_id=person_id)
    except family.FamilyError as exc:
        raise HTTPException(status_code=404 if "not found" in str(exc) else 400, detail=str(exc))


# ── I6: Agent Run History ─────────────────────────────────────────────────────

@router.get("/agents/history")
async def get_agent_run_history(
    agent_key: str | None = None,
    status: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 50,
    firm: Firm = Depends(current_firm),
    db: AsyncSession = Depends(get_db),
):
    """List historical AgentRun records with optional filters."""
    return await history_svc.run_history(
        db, firm.id, agent_key=agent_key, status=status, date_from=date_from, date_to=date_to, limit=limit)