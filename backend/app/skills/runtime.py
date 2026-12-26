"""Run an advisor-defined skill as a governed Atlas agent.

The skill's plain-English instruction is the `think` step — Claude reasons over each client's brain
(PII-masked, cost-capped, metered via the model gateway) and proposes a recommendation. Output is
ALWAYS a proposal: skills are capped at Tier 2 and never execute on the world. Every proposal runs
through the same persistence, compliance/surveillance check and ledger as the built-in workforce.

One open proposal per skill and household (B-135). Running a skill again over the book used to raise every
proposal beside the ones still waiting from the last run. A skill raises at most one proposal per household, so
its identity is the skill and the household, not the title the model wrote this time: a rerun brings the open
one up to date (`atlas/proposals.refresh`, on the ledger) and closes any extras an earlier rerun left. A
proposal someone has decided is never touched, and a household the rerun no longer matches keeps its open
proposal for a person to dismiss: the model's "no" on one run is not a fact that the condition cleared."""
from __future__ import annotations

import json
import re
import uuid

from sqlalchemy import select

from app.atlas import activity, proposals as proposals_mod
from app.atlas.base import RecommendationDraft, Subject
from app.atlas.runtime import _ledger_content
from app.aurea_core import markets
from app.aurea_core.graph import household_brain, list_households
from app.core.db import utcnow
from app.core.logging import get_logger
from app.llm import fingerprint, usage as usage_mod
from app.models.enums import ActivityKind, AgentRunStatus, AutonomyTier, RecommendationStatus
from app.models.governance import AgentRun, Recommendation
from app.provenance import ledger, surveillance

log = get_logger("aurea.skills")

SKILL_AGENT_KEY = "skill"  # non-enum key — universal compliance rules apply, no executable action

_SYSTEM = (
    "You are running an adviser-defined skill inside {firm}, a wealth firm regulated by {reg}. "
    "Decide whether THIS client matches the adviser's instruction and, if so, draft a concise, "
    "governed recommendation in the firm's measured voice. Never guarantee outcomes; the named human "
    "adviser always decides. Respond with STRICT JSON only: "
    '{{"applies": true|false, "title": "...", "summary": "...", "rationale": "...", '
    '"priority": 1-3, "confidence": 0.0-1.0}}.'
)


def _snapshot(brain: dict) -> str:
    totals = brain["totals"]
    total = totals.get("total_value") or 1.0
    mix = totals.get("by_asset_class") or {}
    lines = [f"Total portfolio: {markets.money(total, brain.get('currency'))}", f"Segment: {brain['household'].get('segment')}"]
    for cls, v in mix.items():
        lines.append(f"  {cls}: {v / total:.0%}")
    positions = [p for acc in brain.get("accounts", []) for p in acc.get("positions", [])]
    if positions:
        top = max(positions, key=lambda p: p.get("market_value", 0))
        lines.append(f"Largest holding: {top.get('instrument')} at {top.get('market_value', 0) / total:.0%}")
        losers = [p for p in positions if (p.get("unrealised_gain") or 0) < 0]
        if losers:
            lines.append(f"Positions in a loss: {len(losers)}")
    if brain.get("goals"):
        lines.append(f"Goals on file: {len(brain['goals'])}")
    if any(p.get("is_next_gen") for p in brain.get("persons", [])):
        lines.append("Has a next-generation family member")
    return "\n".join(lines)


async def _facts(session, firm, brain) -> list[str]:
    """What a skill for marketing or finance needs beside the portfolio (B-205): each person's age and life stage as
    recorded, money held elsewhere, the mandates' types, and the household's last fees as billed, with the value and
    rate each was worked on. Only what is on file; nothing is estimated, and a gap is said."""
    from datetime import date, timedelta

    from app.aurea_core import firm_time
    from app.models.billing import Invoice

    today = firm_time.today(firm)
    say = lambda v: markets.money(v, brain.get("currency"))  # noqa: E731
    lines = []
    for p in brain.get("persons", []):
        if p.get("deceased_on"):
            continue
        dob = date.fromisoformat(p["date_of_birth"]) if p.get("date_of_birth") else None
        age = (today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))) if dob else None
        stage = (p.get("profile") or {}).get("life_stage")
        lines.append(f"Person: age {age if age is not None else 'not on file'}"
                     + (f", life stage {stage.replace('-', ' ')}" if stage else "") + (", next generation" if p.get("is_next_gen") else ""))
    held = (brain.get("totals") or {}).get("held_away")
    lines.append(f"Held elsewhere: {say(held)}" if held else "Held elsewhere: none on file")
    kinds = sorted({str(m.get("mandate_type")) for m in brain.get("mandates", []) if m.get("mandate_type")})
    if kinds:
        lines.append(f"Mandates: {', '.join(kinds)}")
    invoices = (await session.execute(select(Invoice).where(
        Invoice.firm_id == firm.id, Invoice.household_id == uuid.UUID(brain["household"]["id"]),
        Invoice.status.in_(("issued", "debited", "credited")), Invoice.period_end >= today - timedelta(days=400))
        .order_by(Invoice.period_end.desc()))).scalars().all()
    bills = [i for i in invoices if i.kind == "invoice"]
    credits = [i for i in invoices if i.kind == "credit_note"]
    if not bills:
        lines.append("Fees billed in the last year: none on file")
    for i in bills[:2]:
        c = i.calculation or {}
        lines.append(f"Fee billed for {i.period_start.isoformat()} to {i.period_end.isoformat()}: {say(float(i.amount))}"
                     + (f" on a billable value of {say(c['billable_value'])}" if c.get("billable_value") is not None else "")
                     + (f" at {c['effective_bps']:.0f} bps" if c.get("effective_bps") is not None else ""))
    if credits:
        lines.append(f"Credit notes in the last year: {len(credits)}, {say(sum(float(i.amount) for i in credits))}")
    return lines


async def _ask(session, firm, skill, brain) -> dict:
    snapshot = _snapshot(brain) + "\n" + "\n".join(await _facts(session, firm, brain))
    system = _SYSTEM.format(firm=firm.name, reg=markets.regulator_of(firm) or "the local regulator")
    prompt = (f"Adviser's skill instruction:\n\"{skill.instruction}\"\n\n"
              f"Client household: {brain['household']['name']}\nSnapshot:\n{snapshot}")
    result = await usage_mod.generate(
        session, firm, use=SKILL_AGENT_KEY, surface="skill", task="advice", system=system, prompt=prompt, max_tokens=500,
        fallback=lambda: '{"applies": false}', agent_key=SKILL_AGENT_KEY,
        prompt_fp=fingerprint.of(_SYSTEM))      # the instructions as written, before the firm's name is filled in
    if result.cut_off:      # half an answer is not read as one (B-625): the skill finds nothing here, and the call's record says why
        return {"applies": False, "not_read": "the model's answer was cut off at the length limit"}
    m = re.search(r"\{.*\}", result.text or "", re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            pass
    return {"applies": False}


def _build_item(res: dict, hh: dict, skill) -> dict:
    return {"title": (res.get("title") or skill.name)[:200], "summary": res.get("summary", ""),
            "rationale": res.get("rationale", ""), "confidence": float(res.get("confidence", 0.7) or 0.7),
            "priority": int(res.get("priority", 3) or 3), "household": hh["name"], "household_id": hh["id"]}


def _rec_dict(r) -> dict:
    return {"id": str(r.id), "run_id": str(r.run_id), "agent_key": r.agent_key, "tier": r.tier,
            "status": r.status, "title": r.title, "summary": r.summary, "rationale": r.rationale,
            "confidence": r.confidence, "priority": r.priority, "subject_label": r.subject_label,
            "subject_type": r.subject_type, "subject_id": str(r.subject_id) if r.subject_id else None,
            "payload": r.payload, "evidence": r.evidence, "citations": r.citations,
            "created_at": r.created_at.isoformat() if r.created_at else None}


async def _persist_rec(session, firm, skill, run, tier, item, calls: list | None = None) -> Recommendation:
    rec = Recommendation(
        firm_id=firm.id, run_id=run.id, agent_key=SKILL_AGENT_KEY, tier=tier,
        status=RecommendationStatus.PROPOSED, title=item["title"], summary=item["summary"],
        rationale=item["rationale"], confidence=item["confidence"], priority=item["priority"],
        subject_type="household", subject_id=uuid.UUID(str(item["household_id"])), subject_label=item["household"],
        payload={"skill_id": str(skill.id), "output_kind": skill.output_kind},
        evidence={"source": f"Skill: {skill.name}", "scope": skill.scope, "authored_by": "adviser"},
        citations=[])
    session.add(rec)
    await session.flush()
    rec.model_stamp = usage_mod.stamp(calls or [])      # the call that read this household (B-602)
    await ledger.append_entry(session, firm_id=firm.id, event_type="recommendation",
                              agent_key=SKILL_AGENT_KEY, run_id=run.id, recommendation_id=rec.id,
                              actor="skill", content=_ledger_content(rec, tier, "skill"))
    await surveillance.review_recommendation(session, rec)  # compliance + flags + auto-pause
    await activity.emit(session, firm_id=firm.id, agent_key=SKILL_AGENT_KEY, kind=ActivityKind.PROPOSED,
                        summary=f"Skill '{skill.name}': {item['title']}", subject_label=item["household"],
                        meta={"recommendation_id": str(rec.id)})
    return rec


async def _open_by_household(session, firm, skill, run) -> dict[str, list[Recommendation]]:
    """This skill's open proposals from earlier runs, by household, newest first, locked for update. Extras an
    earlier rerun left beside the newest are closed here, saying which one stands."""
    rows = (await session.execute(
        select(Recommendation)
        .where(Recommendation.firm_id == firm.id, Recommendation.agent_key == SKILL_AGENT_KEY,
               Recommendation.status == RecommendationStatus.PROPOSED, Recommendation.run_id != run.id)
        .order_by(Recommendation.created_at.desc())
        .with_for_update())).scalars().all()
    out: dict[str, list[Recommendation]] = {}
    for rec in rows:
        if str((rec.payload or {}).get("skill_id")) == str(skill.id) and rec.subject_id:
            out.setdefault(str(rec.subject_id), []).append(rec)
    for recs in out.values():
        for extra in recs[1:]:
            await proposals_mod.expire(session, extra, run_id=run.id,
                                       reason=f"Superseded by a newer open proposal for the same skill and household ({recs[0].id}).")
        del recs[1:]
    return out


async def _refresh_rec(session, skill, run, rec: Recommendation, item) -> None:
    draft = RecommendationDraft(
        title=item["title"], summary=item["summary"], rationale=item["rationale"], confidence=item["confidence"],
        priority=item["priority"], subject=Subject("household", rec.subject_id, item["household"]),
        payload={"skill_id": str(skill.id), "output_kind": skill.output_kind},
        evidence={"source": f"Skill: {skill.name}", "scope": skill.scope, "authored_by": "adviser"}, citations=[])
    await proposals_mod.refresh(session, rec, draft, run_id=run.id, trigger="skill")


async def stream_skill(session, firm, skill, *, subject_type: str | None = None, subject_id=None,
                       persist: bool = True):
    """Run a skill, yielding live progress events (one per household) so the UI can show a log."""
    if not skill.enabled and persist:
        yield {"phase": "error", "message": "Skill is disabled."}
        return
    tier = AutonomyTier.TIER_2 if skill.default_tier == AutonomyTier.TIER_3 else skill.default_tier

    if subject_type == "household" and subject_id:
        ids = [str(subject_id)]
    else:
        ids = [h["id"] for h in await list_households(session, firm.id)]
    brains = []
    for hid in ids:
        b = await household_brain(session, uuid.UUID(str(hid)), firm_id=firm.id)
        if b:
            brains.append(b)

    yield {"phase": "start", "skill": skill.name, "scanned": len(brains), "test": not persist}

    run = None
    if persist:
        run = AgentRun(firm_id=firm.id, agent_key=SKILL_AGENT_KEY, status=AgentRunStatus.THINKING,
                       tier=tier, trigger="skill", subject_type="firm", subject_label=skill.name,
                       started_at=utcnow(), context={"skill_id": str(skill.id), "skill_name": skill.name})
        session.add(run)
        await session.flush()
        await activity.emit(session, firm_id=firm.id, agent_key=SKILL_AGENT_KEY, kind=ActivityKind.SENSING,
                            summary=f"Skill '{skill.name}' swept {len(brains)} household(s)")
    open_now = await _open_by_household(session, firm, skill, run) if persist else {}

    proposals, rec_ids, recs, refreshed = [], [], [], []
    for i, brain in enumerate(brains):
        hh = brain["household"]
        yield {"phase": "scan", "index": i + 1, "total": len(brains), "household": hh["name"]}
        at = usage_mod.mark(session)
        res = await _ask(session, firm, skill, brain)
        calls = usage_mod.since(session, at)      # the call that read this household, tied to the run (B-602)
        for call in calls:
            call.run_id = run.id if run else None
        applies = bool(res.get("applies"))
        item = _build_item(res, hh, skill) if applies else None
        yield {"phase": "result", "index": i + 1, "total": len(brains), "household": hh["name"],
               "applies": applies, "title": (item["title"] if item else None)}
        if item:
            proposals.append(item)
            if persist:
                earlier = open_now.get(str(hh["id"]))
                if earlier:
                    rec = earlier[0]
                    await _refresh_rec(session, skill, run, rec, item)
                    refreshed.append(str(rec.id))
                else:
                    rec = await _persist_rec(session, firm, skill, run, tier, item, calls)
                rec_ids.append(str(rec.id))
                recs.append(_rec_dict(rec))

    if persist:
        new = len(rec_ids) - len(refreshed)
        run.status = AgentRunStatus.AWAITING_APPROVAL if new else AgentRunStatus.COMPLETED
        run.finished_at = None if new else utcnow()
        if refreshed:
            run.context = {**(run.context or {}), "refreshed": refreshed}
        await session.commit()  # durable before the client is told it's done

    yield {"phase": "done", "scanned": len(brains), "surfaced": len(proposals), "run_id": str(run.id) if run else None,
           "recommendation_ids": rec_ids, "refreshed_ids": refreshed, "proposals": proposals, "recommendations": recs}


async def run_skill(session, firm, skill, *, subject_type: str | None = None, subject_id=None,
                    persist: bool = True) -> dict:
    """Blocking wrapper over stream_skill — returns the final result (used by the non-stream endpoints)."""
    out = {"run_id": None, "scanned": 0, "surfaced": 0, "recommendation_ids": [], "refreshed_ids": [], "proposals": [],
           "recommendations": []}
    async for ev in stream_skill(session, firm, skill, subject_type=subject_type, subject_id=subject_id, persist=persist):
        if ev["phase"] == "done":
            out = {k: ev.get(k, out.get(k)) for k in out}
        elif ev["phase"] == "error":
            raise ValueError(ev["message"])
    return out
