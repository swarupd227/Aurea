"""Atlas runtime — orchestrates an agent run end-to-end with governance enforced.

sense → think → (HITL gate) → act, with a decision-ledger entry at every step, conduct
surveillance over every recommendation, autonomy-tier enforcement, and kill-switch checks."""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.catalogue import CATALOGUE
from app.atlas import activity, proposals
from app.atlas.base import AgentContext, Subject
from app.atlas.registry import get_agent
from app.aurea_core import consent, fee_gates, pre_advice
from app.core.db import utcnow
from app.core.logging import get_logger
from app.llm import usage as llm_usage
from app.models.enums import (
    ActivityKind,
    AgentKey,
    AgentRunStatus,
    AutonomyTier,
    HumanAction,
    MandateType,
    RecommendationStatus,
)


def agent_label(agent_key) -> str:
    meta = CATALOGUE.get(agent_key) or CATALOGUE.get(str(agent_key))
    return meta["name"] if meta else str(agent_key).replace("_", " ").title()
from app.models.governance import AgentRun, Recommendation
from app.models.tenant import AgentConfig, Firm
from app.provenance import ledger, policy, surveillance

log = get_logger("aurea.atlas")


class AgentPausedError(Exception):
    pass


class AlreadyDecidedError(Exception):
    """The recommendation left PROPOSED before this decision could take it."""

    def __init__(self, status: str):
        super().__init__(f"Already {status}")
        self.status = status


async def run_agent(
    session: AsyncSession,
    *,
    firm: Firm,
    agent_key: AgentKey,
    subject: Subject | None = None,
    trigger: str = "manual",
    mandate_type: MandateType | None = None,
    overrides: dict | None = None,
    require_human: bool = False,
) -> AgentRun:
    """`require_human` holds every draft as a proposal, even at Tier 3 — set for runs a person
    started by hand of an agent that moves a client's book or cash (agent_runs.forced_to_proposal)."""
    agent = get_agent(agent_key)
    if agent is None:
        raise ValueError(f"Unknown agent {agent_key}")

    paused, reason = await policy.agent_paused(session, firm.id, agent_key)
    if paused:
        raise AgentPausedError(reason or "Agent paused.")

    tier, guardrails = await policy.resolve_tier(session, firm.id, agent_key, mandate_type)
    subject = subject or Subject()

    cfg = (
        await session.execute(
            select(AgentConfig).where(
                AgentConfig.firm_id == firm.id, AgentConfig.agent_key == agent_key
            )
        )
    ).scalar_one_or_none()

    run = AgentRun(
        firm_id=firm.id,
        agent_key=agent_key,
        status=AgentRunStatus.SENSING,
        tier=tier,
        trigger=trigger,
        subject_type=subject.type,
        subject_id=subject.id,
        subject_label=subject.label,
        started_at=utcnow(),
        context={},
    )
    session.add(run)
    await session.flush()

    ctx = AgentContext(
        session=session, firm=firm, run=run, tier=tier, guardrails=guardrails,
        config={**(cfg.config if cfg else {}), "overrides": overrides or {}}, subject=subject,
    )

    try:
        run.status = AgentRunStatus.SENSING
        sensed = await agent.sense(ctx)
        run.context = {**(run.context or {}), "sensed": sensed}
        await activity.emit(
            session, firm_id=firm.id, agent_key=agent_key, kind=ActivityKind.SENSING,
            summary=f"{agent_label(agent_key)} sensed the brain for {subject.label or 'the book'}",
            subject_label=subject.label,
        )

        run.status = AgentRunStatus.THINKING
        drafts = await agent.think(ctx, sensed)
        # What people decided before: a hold a person made keeps a finding back (and says so), and the last decision
        # and any notes go on the rest (aurea_core/decision_memory.py, B-204).
        from app.aurea_core import decision_memory
        drafts, held = await decision_memory.apply(session, firm, agent_key, drafts, subject)
        held_idents = {proposals.identity(agent_key, h["subject_type"], uuid.UUID(h["subject_id"]), h["subject"], h["title"])
                       for h in held}
        if held:
            run.context = {**(run.context or {}), "held_by_preference": held}

        from app.core import foundation
        require_all = bool((await foundation.for_agent(session, firm, agent_key)).get("require_approval_everywhere"))
        pending = False

        # A scheduled agent that finds what it found last time updates the open proposal
        # rather than raising another (atlas/proposals.py).
        pools: dict | None = None
        refreshed: list[str] = []
        # Not on a revision (B-457): it raises its own proposal, and api/studio.revise closes the one it revises. Refreshing
        # would rewrite that original in place, raise nothing new, and the revise would then dismiss it, leaving none.
        if trigger != "revise" and ((agent.scheduled and agent.refreshes_open_proposals and drafts) or agent.expires_unraised):
            pools = {}
            for ident, recs in (await proposals.open_from_earlier_runs(
                    session, firm_id=firm.id, agent_key=agent_key, run_id=run.id)).items():
                latest, older = proposals.newest_run_only(recs)
                pools[ident] = latest
                for rec in older:
                    await proposals.expire(session, rec, run_id=run.id,
                                           reason=f"Superseded by a newer proposal for the same subject ({latest[0].id}).")

        for d in drafts:
            if pools is not None:
                ident = proposals.identity(
                    agent_key, d.subject.type or subject.type, d.subject.id or subject.id,
                    d.subject.label or subject.label, d.title)
                if pools.get(ident):
                    open_rec = pools[ident].pop(0)
                    await proposals.refresh(session, open_rec, d, run_id=run.id, trigger=trigger)
                    refreshed.append(str(open_rec.id))
                    continue
            rec = Recommendation(
                firm_id=firm.id,
                run_id=run.id,
                agent_key=agent_key,
                tier=tier,
                status=RecommendationStatus.PROPOSED,
                title=d.title,
                summary=d.summary,
                rationale=d.rationale,
                confidence=d.confidence,
                priority=d.priority,
                subject_type=d.subject.type or subject.type,
                subject_id=d.subject.id or subject.id,
                subject_label=d.subject.label or subject.label,
                payload=d.payload,
                evidence=d.evidence,
                citations=d.citations,
            )
            session.add(rec)
            await session.flush()
            # Which model calls this run had made when it raised this (B-602). None made means no model wrote it.
            rec.model_stamp = await llm_usage.stamp_for_run(session, run.id)

            await ledger.append_entry(
                session, firm_id=firm.id, event_type="recommendation",
                agent_key=agent_key, run_id=run.id, recommendation_id=rec.id, actor="agent",
                content=_ledger_content(rec, tier, trigger),
            )
            await surveillance.review_recommendation(session, rec)
            # A run a person started replaces its own earlier open proposal. A revision already
            # closes the one it revises, with its own note (api/studio.revise).
            if pools is None and agent.refreshes_open_proposals and trigger != "revise":
                await proposals.supersede_earlier(session, rec, run_id=run.id)

            if (policy.requires_human_checkpoint(tier) or require_all or require_human or agent.always_proposes
                    or policy.held_by_guardrails(guardrails, rec.payload)):
                pending = True
                await activity.emit(
                    session, firm_id=firm.id, agent_key=agent_key, kind=ActivityKind.PROPOSED,
                    summary=f"{agent_label(agent_key)}: {rec.title}", subject_label=rec.subject_label,
                    meta={"recommendation_id": str(rec.id), "tier": tier},
                )
            else:
                # Tier 3 — bounded autonomy: act immediately, post-hoc review.
                await _execute(session, agent, ctx, rec, actor="agent", action=HumanAction.APPROVE)
                await activity.emit(
                    session, firm_id=firm.id, agent_key=agent_key, kind=ActivityKind.ACTED,
                    summary=f"{agent_label(agent_key)} acted autonomously: {rec.title}",
                    subject_label=rec.subject_label, autonomous=True,
                    meta={"recommendation_id": str(rec.id), "tier": tier},
                )

        closed = 0
        if pools is not None and agent.expires_unraised and (subject.id is None or subject.type == "firm"):
            # A scan of the whole book that no longer finds a condition has resolved it. The
            # scheduler names the firm as a firm-wide run's subject, which is the same scan.
            for ident, left in pools.items():
                if ident in held_idents:
                    continue    # held by a person's preference, not resolved: an open one stays for them
                for rec in left:
                    await proposals.expire(session, rec, run_id=run.id,
                                           reason="No longer found when the book was last checked.")
                    closed += 1
        if refreshed or closed:
            run.context = {**(run.context or {}), "refreshed": refreshed, "closed": closed}

        if not drafts or (refreshed and not pending):
            note = (f"{len(refreshed)} open proposal(s) brought up to date"
                    + (f", {closed} closed as resolved" if closed else "")) if (refreshed or closed) \
                else "nothing to surface"
            await activity.emit(
                session, firm_id=firm.id, agent_key=agent_key, kind=ActivityKind.WATCHING,
                summary=f"{agent_label(agent_key)} checked {subject.label or 'the book'} — {note}",
                subject_label=subject.label,
            )

        run.status = AgentRunStatus.AWAITING_APPROVAL if pending else AgentRunStatus.COMPLETED
        run.finished_at = None if pending else utcnow()
    except Exception as exc:  # pragma: no cover
        run.status = AgentRunStatus.FAILED
        run.error = str(exc)
        run.finished_at = utcnow()
        log.exception("agent_run_failed", agent=agent_key, error=str(exc))
        raise
    await session.flush()
    log.info("agent_run", agent=agent_key, status=run.status, recs=len(drafts) if 'drafts' in dir() else 0)
    return run


def _ledger_content(rec: Recommendation, tier: AutonomyTier, trigger: str) -> dict:
    return {
        "trigger": trigger,
        "agent": rec.agent_key,
        "tier": tier,
        "subject": rec.subject_label,
        "recommendation": rec.title,
        "summary": rec.summary,
        "rationale": rec.rationale,
        "confidence": rec.confidence,
        "data_used": rec.evidence,
        "research_cited": rec.citations,
        "payload": rec.payload,
        "human_action": None,
        # Models and fingerprints of the calls behind it, never their words (B-602).
        "model_calls": rec.model_stamp,
    }


async def _execute(
    session: AsyncSession,
    agent,
    ctx: AgentContext,
    rec: Recommendation,
    *,
    actor: str,
    action: HumanAction,
) -> None:
    result = await agent.act(ctx, rec)
    rec.payload = {**(rec.payload or {}), "execution_result": result}
    if result.get("executed"):
        rec.status = RecommendationStatus.EXECUTED


async def _record_execution(session: AsyncSession, firm: Firm, rec: Recommendation, *, actor: str) -> None:
    """What acting on a book-moving proposal did, on the ledger: the orders as they were placed, or why none was.

    Written after the entry that released it (the decision, or the client's consent), so the chain reads in the order it
    happened. Until this a proposal's ledger stopped at the consent and said nothing of the orders (found live, B-598).
    """
    from app.core import decision_rights
    from app.models.portfolio import Instrument
    from app.models.trading import Order

    if not decision_rights.moves_the_book(rec.agent_key):
        return
    result = (rec.payload or {}).get("execution_result") or {}
    rows = (await session.execute(
        select(Order, Instrument.symbol).join(Instrument, Instrument.id == Order.instrument_id)
        .where(Order.firm_id == firm.id, Order.recommendation_id == rec.id).order_by(Order.created_at.asc()))).all()
    await ledger.append_entry(
        session, firm_id=firm.id, event_type="execution", agent_key=rec.agent_key, run_id=rec.run_id,
        recommendation_id=rec.id, actor=actor,
        content={"recommendation": rec.title, "executed": bool(result.get("executed")), "note": result.get("note"),
                 "resulting_status": rec.status,
                 "orders": [{"symbol": sym, "side": str(o.side), "quantity": float(o.quantity), "status": str(o.status),
                             "filled_quantity": float(o.filled_quantity or 0), "venue": o.venue} for o, sym in rows]},
    )


async def decide(
    session: AsyncSession,
    *,
    firm: Firm,
    recommendation: Recommendation,
    action: HumanAction,
    actor_id: uuid.UUID | None,
    actor_label: str,
    note: str | None = None,
    modified_payload: dict | None = None,
    seen_words: str | None = None,
) -> Recommendation:
    # `seen_words`: the message to a client the person was shown, where the proposal sends one (B-498).
    """Record a human decision at the HITL gate, act if approved, write to the ledger.

    Exactly once. Approving a rebalancing proposal creates and settles orders, so two
    approvals arriving together must not both execute. The row is locked and its status
    re-read under the lock: the first decision takes it, and any concurrent one finds it no
    longer PROPOSED and is refused. The check lives here rather than in the route so that
    every caller — the page, and later the conversation gateway — gets it.
    """
    rec = (await session.execute(
        select(Recommendation)
        .where(Recommendation.id == recommendation.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one()
    if rec.status != RecommendationStatus.PROPOSED:
        raise AlreadyDecidedError(rec.status)
    acted = False
    if action != HumanAction.DISMISS:
        # A billing run that accepts a stale, synthetic or missing price says why, before anything is decided (B-501).
        why = fee_gates.approval_refusal(rec, note=note, changed=modified_payload if action == HumanAction.MODIFY else None)
        if why:
            raise pre_advice.PreAdviceError(why)
        # In India an adviser advises nobody before the client's paperwork is on file; dismissing stays open.
        why = await pre_advice.refusal(session, firm, rec)
        if why:
            raise pre_advice.PreAdviceError(why)
        # A Portfolio Manager's client whose recorded agreement breaks a stated rule waits for the record to be put right.
        from app.aurea_core import pms

        why = await pms.refusal(session, firm, rec)
        if why:
            raise pre_advice.PreAdviceError(why)
        # An overdue or blocked KYC holds the household's book until a person records the refreshed one (B-273).
        from app.aurea_core import kyc_india

        why = await kyc_india.refusal(session, firm, rec)
        if why:
            raise pre_advice.PreAdviceError(why)
        # New Zealand: a DIMS mandate's five documents are on file before anything is approved on it (B-727), and a
        # nominated representative approves only inside the scope recorded for their nomination (B-730).
        from app.aurea_core import adviser_register, dims_gate

        why = (await dims_gate.refusal(session, firm, rec)
               or await adviser_register.refusal(session, firm, rec, user_id=actor_id,
                                                 changed=modified_payload if action == HumanAction.MODIFY else None))
        if why:
            raise pre_advice.PreAdviceError(why)
        # An approval that would take a taxpayer over their gain budget holds no headroom and places nothing (B-433).
        from app.aurea_core import gain_budget

        changed = modified_payload.get("order_set") if action == HumanAction.MODIFY and modified_payload is not None else None
        why = await gain_budget.refusal(session, firm, rec, orders=changed)
        if why:
            raise pre_advice.PreAdviceError(why)
        # A rebalance worked to a model version that has since moved is not approved: a fresh run re-works it (B-431).
        from app.aurea_core import model_governance

        why = await model_governance.refusal(session, firm, rec)
        if why:
            raise pre_advice.PreAdviceError(why)
        # Past the last day a campaign stated for its consent requests, no consent could be recorded for this (B-479).
        from app.aurea_core import consent_requests

        why = await consent_requests.approval_refusal(session, firm, rec)
        if why:
            raise pre_advice.PreAdviceError(why)
        # A watch trigger is approved with its reason, and only for a disposition that can still be recorded (B-446).
        from app.aurea_core import research_file

        why = await research_file.refusal(session, firm, rec, note=note,
                                          changed=modified_payload if action == HumanAction.MODIFY else None)
        if why:
            raise pre_advice.PreAdviceError(why)
        # Words an approval would put in front of a client are checked before it is spent (B-498): a message to send,
        # by this person and as they saw it, and a report to publish, by the household's adviser (B-499).
        from app.aurea_core import client_outreach, reports

        why = (await client_outreach.refusal(session, firm, rec, user_id=actor_id, seen=seen_words,
                                             changed=modified_payload if action == HumanAction.MODIFY else None)
               or await reports.proposal_refusal(session, firm, rec, user_id=actor_id,
                                                 changed=modified_payload if action == HumanAction.MODIFY else None))
        if why:
            raise pre_advice.PreAdviceError(why)
    rec.decided_by = actor_id
    rec.decided_at = utcnow()
    rec.decision_note = note

    if action == HumanAction.DISMISS:
        rec.status = RecommendationStatus.DISMISSED
    else:
        if action == HumanAction.MODIFY and modified_payload is not None:
            rec.modified_payload = modified_payload
            rec.status = RecommendationStatus.MODIFIED
        else:
            rec.status = RecommendationStatus.APPROVED

        # Advisor-defined skills use a non-enum agent key and have no executable action.
        try:
            ak = AgentKey(rec.agent_key)
            agent = get_agent(ak)
            tier, guardrails = await policy.resolve_tier(session, firm.id, ak, None)
        except ValueError:
            agent, tier, guardrails = None, rec.tier, {}
        run = await session.get(AgentRun, rec.run_id)
        ctx = AgentContext(
            session=session, firm=firm, run=run, tier=tier, guardrails=guardrails,
            config={}, subject=Subject(rec.subject_type, rec.subject_id, rec.subject_label),
        )
        # An adviser's approval is not a client's consent. Where the licence asks for one, the
        # proposal stays approved and places nothing until client_response has the answer.
        if agent:
            await agent.approved(ctx, rec)     # what the decision leaves behind, whether or not an order waits (B-435)
        if agent and await consent.hold(session, firm=firm, rec=rec, requested_by=actor_label) is None:
            await _execute(session, agent, ctx, rec, actor=actor_label, action=action)
            acted = True

    await ledger.append_entry(
        session, firm_id=firm.id, event_type="decision",
        agent_key=rec.agent_key, run_id=rec.run_id, recommendation_id=rec.id, actor=actor_label,
        content={
            "recommendation": rec.title,
            "human_action": action.value,
            "actor": actor_label,
            "note": note,
            "resulting_status": rec.status,
            "modified": modified_payload is not None,
        },
    )
    if acted:
        await _record_execution(session, firm, rec, actor=actor_label)

    await activity.emit(
        session, firm_id=firm.id, agent_key=rec.agent_key, kind=ActivityKind.DECIDED,
        summary=f"{actor_label} {action.value}d: {rec.title}", subject_label=rec.subject_label,
        meta={"recommendation_id": str(rec.id), "action": action.value},
    )

    # Close the run if every recommendation has been decided.
    run = await session.get(AgentRun, rec.run_id)
    if run:
        siblings = (
            await session.execute(
                select(Recommendation).where(Recommendation.run_id == run.id)
            )
        ).scalars().all()
        if all(s.status != RecommendationStatus.PROPOSED for s in siblings):
            run.status = AgentRunStatus.COMPLETED
            run.finished_at = utcnow()

    await session.flush()
    log.info("decision", agent=rec.agent_key, action=action.value, status=rec.status)
    return rec


async def client_response(
    session: AsyncSession,
    *,
    firm: Firm,
    recommendation: Recommendation,
    given: bool,
    channel: str,
    evidence_ref: str | None,
    note: str | None,
    actor_label: str,
    wants_changes: bool = False,
    by_client: bool = False,
) -> Recommendation:
    """Record a client's answer to an approved proposal, and place the orders if it is yes.

    Exactly once, for the reason decide() is: a consent places orders. The row is locked, its status
    re-read, and consent.record refuses a second answer. Staff record it from the evidence, or the client gives it on their own
    page (by_client, aurea_core/client_consent.py); neither is a decision, because the approval was.
    """
    rec = (await session.execute(
        select(Recommendation)
        .where(Recommendation.id == recommendation.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one()
    if rec.status not in (RecommendationStatus.APPROVED, RecommendationStatus.MODIFIED):
        raise AlreadyDecidedError(rec.status)

    row = await consent.record(session, firm=firm, rec=rec, given=given, channel=channel,
                               evidence_ref=evidence_ref, recorded_by=actor_label, note=note, wants_changes=wants_changes,
                               by_client=by_client)
    await ledger.append_entry(
        session, firm_id=firm.id, event_type="client_consent", agent_key=rec.agent_key, run_id=rec.run_id,
        recommendation_id=rec.id, actor=actor_label,
        content={"recommendation": rec.title, "answer": row.status, "channel": row.channel,
                 "evidence_ref": row.evidence_ref, "simulated": row.simulated, "orders": row.orders,
                 "order_digest": row.order_digest, "licence": row.licence,
                 **({"wants_changes": True, "note": note} if row.wants_changes else {})},
    )
    await activity.emit(
        session, firm_id=firm.id, agent_key=rec.agent_key, kind=ActivityKind.DECIDED,
        summary=f"Client {row.status} consent: {rec.title}", subject_label=rec.subject_label,
        meta={"recommendation_id": str(rec.id), "simulated": row.simulated},
    )

    if not given:
        rec.status = RecommendationStatus.DISMISSED
        rec.decision_note = f"The client wants changes: {note}" if row.wants_changes else note or "The client declined."
    else:
        agent = get_agent(AgentKey(rec.agent_key))
        tier, guardrails = await policy.resolve_tier(session, firm.id, AgentKey(rec.agent_key), None)
        run = await session.get(AgentRun, rec.run_id)
        ctx = AgentContext(
            session=session, firm=firm, run=run, tier=tier, guardrails=guardrails, config={},
            subject=Subject(rec.subject_type, rec.subject_id, rec.subject_label),
        )
        await _execute(session, agent, ctx, rec, actor=actor_label, action=HumanAction.APPROVE)
        await _record_execution(session, firm, rec, actor=actor_label)
    await session.flush()
    log.info("client_consent", answer=row.status, status=rec.status, simulated=row.simulated)
    return rec


async def rollback(
    session: AsyncSession,
    *,
    firm: Firm,
    recommendation: Recommendation,
    actor_id: uuid.UUID | None,
    actor_label: str,
    note: str | None = None,
) -> Recommendation:
    """Reverse an approved/modified/executed recommendation and write a ledger entry."""
    # Locked for the same reason as decide(): two rollbacks must not both cancel orders.
    rec = (await session.execute(
        select(Recommendation)
        .where(Recommendation.id == recommendation.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one()
    if rec.status not in (
        RecommendationStatus.APPROVED, RecommendationStatus.MODIFIED, RecommendationStatus.EXECUTED
    ):
        raise ValueError(f"Cannot roll back a {rec.status} recommendation.")

    try:
        agent = get_agent(AgentKey(rec.agent_key))
    except ValueError:
        agent = None
    run = await session.get(AgentRun, rec.run_id)
    ctx = AgentContext(
        session=session, firm=firm, run=run, tier=rec.tier, guardrails={}, config={"actor": actor_label},
        subject=Subject(rec.subject_type, rec.subject_id, rec.subject_label),
    )
    result = {"reversed": False, "note": "No agent."}
    if agent:
        result = await agent.rollback(ctx, rec)

    # A consent request still waiting on the client is withdrawn with it, so the mandate is not held (B-488).
    from app.aurea_core import consent as consent_mod

    withdrawn = await consent_mod.withdraw(session, rec=rec, by=actor_label, note=note)
    rec.status = RecommendationStatus.ROLLED_BACK
    rec.payload = {**(rec.payload or {}), "rollback_result": {**result, **({"consent_withdrawn": True} if withdrawn else {})}}
    rec.decision_note = (note or rec.decision_note)
    await activity.emit(
        session, firm_id=firm.id, agent_key=rec.agent_key, kind=ActivityKind.ROLLED_BACK,
        summary=f"{actor_label} rolled back: {rec.title}", subject_label=rec.subject_label,
    )
    await ledger.append_entry(
        session, firm_id=firm.id, event_type="rollback", agent_key=rec.agent_key,
        run_id=rec.run_id, recommendation_id=rec.id, actor=actor_label,
        content={"recommendation": rec.title, "actor": actor_label, "note": note, "result": result},
    )
    await session.flush()
    log.info("rollback", agent=rec.agent_key, reversed=result.get("reversed"))
    return rec
