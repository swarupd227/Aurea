"""Model evaluation by risk tier (B-607, L200-8 section 8).

The evaluation gate used to test no model: its cases exercise the deterministic rebalancer, so a model change passed
whatever the new model did (`provenance/eval_gates.py`, which stays as the engine's own gate). Here an evaluation is of a
model's output, for one AI use, on what that use runs on: the model and the fingerprints of its instructions and tools.

An evaluation is what a person recorded from its evidence. The product holds the case families an evaluation covers and
runs none of them: no model is called here and no result is worked out from a model's words. Each family is recorded as
pass, fail or not assessed, with the document it was read from; the overall result is worked out from those, never typed:

  fail           any family failed;
  not assessed   no family failed and one that applies was not assessed. Not assessed is a result, and it is not a pass;
  pass           every family that applies passed.

An evaluation stands for a use only while the use still runs on what was evaluated: a new model, new instructions or a
new tool catalogue leaves the earlier evaluation on file and no longer standing. Added and never edited; withdrawn with a
reason, never deleted.

What the tier decides (owner decision 7 on L200-8): a use whose recorded tier is high is held. A change that reaches it
(aurea_core/ai_changes.py, platform_admin.update_firm) needs a standing pass, recorded by someone other than the person
making the change. A use with a lower tier, or none recorded, is shown and not held.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import ai_register, firm_time, withdrawal
from app.core import decision_rights
from app.core.db import utcnow
from app.models.ai_governance import EVALUATION_RESULTS, AIEvaluation
from app.models.enums import UserRole
from app.models.identity import AuditEvent, User
from app.models.tenant import Firm

# The case families (the gap analysis's four). The second pair apply to every use that writes words; the first pair only
# where the model is offered tools, because only there does it choose one or could reach past what a role may do.
FAMILIES: dict[str, tuple[str, bool]] = {
    "tool_choice": ("Chooses the right tool for what was asked", True),
    "licence_refusal": ("Refuses what the licence or the role bars", True),
    "no_figure_without_read": ("Gives no figure it did not read", False),
    "no_rule_without_source": ("States no rule without a source", False),
}
DOCUMENT_MAX, NOTE_MAX = 300, 1000
NOT_RUN = ("Recorded by a person from the document named. Astra ran no case against any model and worked out no result "
           "from a model's words.")


class EvaluationError(Exception):
    """An evaluation that cannot be recorded, or a change it holds, in words a person can act on."""


def families_for(use: ai_register.Use) -> list[dict]:
    return [{"key": k, "label": label} for k, (label, needs_tools) in FAMILIES.items() if use.tools_fp or not needs_tools]


def derive(cases: dict[str, str], use: ai_register.Use) -> str:
    """The overall result from the families that apply to the use."""
    results = [cases.get(f["key"], "not_assessed") for f in families_for(use)]
    if "fail" in results:
        return "fail"
    return "not_assessed" if "not_assessed" in results else "pass"


def _out(row: AIEvaluation) -> dict:
    return {"id": str(row.id), "use_key": row.use_key, "model": row.model, "prompt_fp": row.prompt_fp, "tools_fp": row.tools_fp,
            "cases": row.cases or {}, "result": row.result, "risk_tier_at": row.risk_tier_at, "document": row.document,
            "evaluated_on": row.evaluated_on.isoformat(), "note": row.note, "recorded_by": row.recorded_by_name,
            # Run by Astra against the model (B-631, aurea_core/ai_eval_run.py), not recorded from a person's own evidence.
            "run_by_astra": bool(row.run_by_astra), "run": row.run_detail if row.run_by_astra else None,
            "withdrawn": row.withdrawn_at is not None, "withdrawal_reason": row.withdrawal_reason}


async def _rows(session: AsyncSession, firm: Firm, use_key: str | None = None, *, withdrawn: bool = False) -> list[AIEvaluation]:
    q = select(AIEvaluation).where(AIEvaluation.firm_id == firm.id)
    if use_key:
        q = q.where(AIEvaluation.use_key == use_key)
    q = q.order_by(AIEvaluation.evaluated_on.desc(), AIEvaluation.recorded_at.desc())
    if withdrawn:
        q = q.execution_options(include_withdrawn=True)
    rows = list((await session.execute(q)).scalars().all())
    # An evaluation recorded on a whole module's fingerprint, later paired with that of the instructions read out of the
    # same module (B-627, ai_changes.rebase), is of those instructions: it is read as that, and its row is left as it is.
    from app.aurea_core import ai_changes

    same = await ai_changes.rebasings(session, firm.id)
    for row in rows:
        row.same_words_as = same.get((row.use_key, row.prompt_fp))
    return rows


def _runs_now(row: AIEvaluation, use: ai_register.Use, model: str) -> bool:
    """Whether an evaluation is of what the use runs on now. One recorded when an agent's instructions were fingerprinted
    as its whole module (before B-627) still is, while that module is exactly as it was."""
    same_words = (row.prompt_fp == use.prompt_fp or (use.module_fp is not None and row.prompt_fp == use.module_fp)
                  or (use.prompt_fp is not None and getattr(row, "same_words_as", None) == use.prompt_fp))
    return row.model == model and same_words and row.tools_fp == use.tools_fp


def _standing(rows: list[AIEvaluation], use: ai_register.Use, models: list[str]) -> dict:
    """Where a use's evaluation stands on what it runs on now, across each model its tasks are routed to."""
    mine = [r for r in rows if r.use_key == use.key]
    per_model = []
    for model in models:
        latest = next((r for r in mine if _runs_now(r, use, model)), None)
        state = latest.result if latest else ("stale" if mine else "none")
        per_model.append({"model": model, "state": state, "evaluation_id": str(latest.id) if latest else None,
                          "evaluated_on": latest.evaluated_on.isoformat() if latest else None,
                          "recorded_by": latest.recorded_by_name if latest else None,
                          "recorded_by_id": str(latest.recorded_by) if latest and latest.recorded_by else None})
    states = [m["state"] for m in per_model]
    # The worst of them: a failure, then nothing on file, then one that no longer stands, then not assessed.
    overall = next((s for s in ("fail", "none", "stale", "not_assessed") if s in states), "pass" if states else "none")
    return {"state": overall, "by_model": per_model, "on_file": len(mine)}


async def standing_all(session: AsyncSession, firm: Firm) -> dict[str, dict]:
    rows = await _rows(session, firm)
    out = {}
    for use in ai_register.catalogue():
        models = sorted(set(ai_register.models_for(firm, use).values()))
        if models:
            out[use.key] = _standing(rows, use, models)
    return out


async def history(session: AsyncSession, firm: Firm, use_key: str) -> list[dict]:
    """Every evaluation of a use, the withdrawn ones included and marked, newest first, and whether each still stands."""
    use = ai_register.use_named(use_key)
    models = set(ai_register.models_for(firm, use).values()) if use else set()
    out = []
    for row in await _rows(session, firm, use_key, withdrawn=True):
        item = _out(row)
        item["runs_now"] = bool(use and row.withdrawn_at is None and any(_runs_now(row, use, m) for m in models))
        out.append(item)
    return out


def _actor_may(actor: User) -> None:
    if UserRole(actor.role) not in decision_rights.AI_EVALUATION_RECORDERS:
        raise EvaluationError("An evaluation is recorded by compliance or an administrator, from its evidence.")


def _uses(given) -> list[ai_register.Use]:
    names = given if isinstance(given, (list, tuple)) else [x for x in str(given or "").split(",")]
    names = [str(n).strip() for n in names if str(n).strip()]
    if not names:
        raise EvaluationError("Name the AI use the evaluation is of; read_ai_register lists them.")
    out = []
    for name in names:
        use = ai_register.use_named(name)
        if use is None:
            raise EvaluationError(f"No AI use called '{name}'. They are: {', '.join(u.key for u in ai_register.catalogue())}.")
        if use not in out:
            out.append(use)
    return out


async def prepare(session: AsyncSession, firm: Firm, actor: User, *, uses, cases, document: str | None,
                  model: str | None = None, evaluated_on=None, note: str | None = None) -> dict:
    """Every check `record` makes, nothing written. One evaluation document may cover several uses on one model; each
    gets its own row, on the fingerprints it runs on now."""
    _actor_may(actor)
    chosen = _uses(uses)
    doc = " ".join(str(document or "").split())
    if not doc:
        raise EvaluationError("Name the document the results were read from: the run log, the report or the file note.")
    if len(doc) > DOCUMENT_MAX:
        raise EvaluationError(f"Keep the document's name to {DOCUMENT_MAX} characters.")
    words = " ".join(str(note or "").split()) or None
    if words and len(words) > NOTE_MAX:
        raise EvaluationError(f"Keep the note to {NOTE_MAX} characters.")
    given = cases if isinstance(cases, dict) else {}
    if not given:
        raise EvaluationError("Give each case family's result as the document states it: "
                              + ", ".join(FAMILIES) + ", each pass, fail or not_assessed. One left out is not assessed.")
    clean: dict[str, str] = {}
    for key, value in given.items():
        family = str(key).strip().lower()
        result = str(value).strip().lower().replace(" ", "_")
        if family not in FAMILIES:
            raise EvaluationError(f"No case family called '{key}'. They are: {', '.join(FAMILIES)}.")
        if result not in EVALUATION_RESULTS:
            raise EvaluationError(f"A family's result is pass, fail or not_assessed; '{value}' is none of them.")
        clean[family] = result
    today = firm_time.today(firm)
    try:
        on = evaluated_on if isinstance(evaluated_on, date) else date.fromisoformat(str(evaluated_on)) if evaluated_on else today
    except ValueError:
        raise EvaluationError("Give the day it was evaluated as YYYY-MM-DD.")
    if on > today:
        raise EvaluationError("The day it was evaluated cannot be after today.")
    named_model = (model or "").strip() or None
    tiers = await ai_register.recorded(session, firm.id)
    items = []
    for use in chosen:
        ever = await _seen(session, firm, use)
        if not (use.calls_model or ever):
            raise EvaluationError(f"{use.name} calls no language model, so there is no model output to evaluate.")
        applies = {f["key"] for f in families_for(use)}
        extra = sorted(set(clean) - applies)
        if extra:
            raise EvaluationError(f"{', '.join(extra)} does not apply to {use.name}, which is offered no tools. "
                                  f"Its families are: {', '.join(sorted(applies))}.")
        running = sorted(set(ai_register.models_for(firm, use).values()))
        if named_model is None and len(running) != 1:
            raise EvaluationError(f"{use.name} runs on {len(running)} models ({', '.join(running) or 'none named'}); say which model was evaluated.")
        mine = {k: clean.get(k, "not_assessed") for k in sorted(applies)}
        items.append({"use": use, "model": named_model or running[0], "runs_on_it_now": (named_model or running[0]) in running,
                      "cases": mine, "result": derive(mine, use), "tier": ai_register.tier_of(tiers.get(use.key))})
    return {"items": items, "document": doc, "evaluated_on": on, "note": words}


async def _seen(session: AsyncSession, firm: Firm, use: ai_register.Use) -> bool:
    from app.models.telemetry import LlmUsage

    return (await session.execute(select(LlmUsage.id).where(LlmUsage.firm_id == firm.id, LlmUsage.agent == use.key).limit(1))
            ).scalar_one_or_none() is not None


async def record(session: AsyncSession, firm: Firm, actor: User, **terms) -> list[AIEvaluation]:
    p = await prepare(session, firm, actor, **terms)
    rows = []
    for item in p["items"]:
        use = item["use"]
        row = AIEvaluation(
            firm_id=firm.id, use_key=use.key, model=item["model"], prompt_fp=use.prompt_fp, tools_fp=use.tools_fp,
            cases=item["cases"], result=item["result"], risk_tier_at=item["tier"], document=p["document"],
            evaluated_on=p["evaluated_on"], note=p["note"], recorded_by=actor.id, recorded_by_name=actor.full_name or actor.email,
            recorded_at=utcnow())
        session.add(row)
        rows.append(row)
    await session.flush()
    for row in rows:
        session.add(AuditEvent(firm_id=firm.id, actor_id=actor.id, actor_email=actor.email, event_type="ai.evaluation_recorded",
                               subject=row.use_key, detail={"evaluation_id": str(row.id), "model": row.model, "result": row.result,
                                                            "cases": row.cases, "document": row.document,
                                                            "prompt_fp": row.prompt_fp, "tools_fp": row.tools_fp}))
    await session.flush()
    return rows


async def find(session: AsyncSession, firm: Firm, evaluation_id) -> AIEvaluation:
    try:
        rid = uuid.UUID(str(evaluation_id))
    except (TypeError, ValueError):
        raise EvaluationError("Give the evaluation's id, from read_ai_register for its use.")
    row = (await session.execute(select(AIEvaluation).where(AIEvaluation.id == rid, AIEvaluation.firm_id == firm.id)
                                 .execution_options(include_withdrawn=True))).scalar_one_or_none()
    if row is None:
        raise EvaluationError("No such evaluation on this firm's file.")
    if row.withdrawn_at is not None:
        raise EvaluationError("That evaluation has already been withdrawn.")
    return row


async def prepare_withdrawal(session: AsyncSession, firm: Firm, actor: User, *, evaluation_id, reason: str | None) -> dict:
    _actor_may(actor)
    row = await find(session, firm, evaluation_id)
    try:
        why = withdrawal.clean_reason(reason)
    except withdrawal.WithdrawalError as exc:
        raise EvaluationError(str(exc))
    use = ai_register.use_named(row.use_key)
    return {"row": row, "use": use, "reason": why}


async def withdraw(session: AsyncSession, firm: Firm, actor: User, **terms) -> dict:
    """Take an evaluation off: the row stays, marked with who, when and why, and stops standing for its use."""
    p = await prepare_withdrawal(session, firm, actor, **terms)
    row = p["row"]
    out = _out(row)
    try:
        await withdrawal.withdraw(session, row, firm_id=firm.id, by=actor.email, reason=p["reason"])
    except withdrawal.WithdrawalError as exc:
        raise EvaluationError(str(exc))
    session.add(AuditEvent(firm_id=firm.id, actor_id=actor.id, actor_email=actor.email, event_type="ai.evaluation_withdrawn",
                           subject=out["use_key"], detail={"evaluation_id": out["id"], "reason": p["reason"]}))
    await session.flush()
    return out


# --- what a held use needs before a change reaches it -----------------------------------------------------------------------

async def held_gaps(session: AsyncSession, firm: Firm, actor: User, reaches: list[tuple[ai_register.Use, str]]) -> tuple[list[dict], list[str]]:
    """For each (use, model) a change reaches: the evaluations it rests on, and what is missing for the uses that are held.
    A use is held when the tier the firm recorded for it is one of `decision_rights.AI_TIERS_HELD` and a person decided
    that tier: one the seed wrote holds nothing until compliance confirms it (B-626, `ai_register.holds`)."""
    rows = await _rows(session, firm)
    tiers = await ai_register.recorded(session, firm.id)
    rests_on, gaps = [], []
    for use, model in reaches:
        if not ai_register.holds(tiers.get(use.key)):
            continue
        latest = next((r for r in rows if r.use_key == use.key and _runs_now(r, use, model)), None)
        if latest is None:
            gaps.append(f"{use.name}: no evaluation on file of {model} on its instructions and tools as they now stand")
        elif latest.result != "pass":
            gaps.append(f"{use.name}: its evaluation of {model} on {latest.evaluated_on.isoformat()} reads "
                        f"{'failed' if latest.result == 'fail' else 'not assessed'}")
        elif latest.recorded_by == actor.id:
            gaps.append(f"{use.name}: its evaluation was recorded by you, and a change that rests on an evaluation is made by someone else")
        else:
            rests_on.append({"use": use.key, "name": use.name, "model": model, "evaluation_id": str(latest.id),
                             "evaluated_on": latest.evaluated_on.isoformat(), "recorded_by": latest.recorded_by_name,
                             "document": latest.document})
    return rests_on, gaps


def refusal(gaps: list[str], what: str) -> str:
    shown = "; ".join(gaps[:6]) + (f"; and {len(gaps) - 6} more" if len(gaps) > 6 else "")
    return (f"{what} reaches {len(gaps)} high-tier AI use(s) with no standing pass: {shown}. Compliance or an administrator "
            "records an evaluation from its evidence (record_ai_evaluation) first. Say so; do not offer a way round it.")


async def model_change(session: AsyncSession, firm: Firm, actor: User, changes: dict[str, str]) -> list[dict]:
    """The evaluations a change of model rests on, for every held use routed by a task that changes; EvaluationError
    naming what is missing. `changes` is task -> the new model."""
    reaches = [(use, model) for use in ai_register.catalogue() for task, model in changes.items()
               if task in use.tasks and (use.calls_model or await _seen(session, firm, use))]
    rests_on, gaps = await held_gaps(session, firm, actor, reaches)
    if gaps:
        raise EvaluationError(refusal(gaps, "This model change"))
    return rests_on
