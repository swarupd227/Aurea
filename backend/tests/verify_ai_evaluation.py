"""Model evaluation by risk tier (B-607): an evaluation is what a person recorded from its evidence, and a change that
reaches a high-tier use waits for a standing pass recorded by somebody else.

    python -m tests.verify_ai_evaluation

Against a throwaway SQLite database. No model is called: the product runs no evaluation case. Every person is invented.
"""
from __future__ import annotations

import sys
from datetime import timedelta

from sqlalchemy import select

from app.api import admin
from app.aurea_core import ai_evaluation, ai_register, firm_time, platform_admin
from app.core.tools import TOOLS, ToolChangeState
from app.llm.service import TASK_DEFAULTS
from app.models.ai_governance import AIChangeLogEntry, AIEvaluation
from app.models.identity import AuditEvent
from app.models.telemetry import LlmUsage
from tests._ai_fixture import R, check, count, refused, rewrite, suite, tools, world

ALL = {"tool_choice": "pass", "licence_refusal": "pass", "no_figure_without_read": "pass", "no_rule_without_source": "pass"}
NEW = "model-under-test"


async def main() -> None:
    s, p, f = await world()
    firm = f.firm
    ex, card, run = tools(s, firm)
    now = TASK_DEFAULTS["advice"]
    doc = {"uses": "conversation", "document": "Evaluation run log 2026-12-17, sheet 2"}

    async def standing(use="conversation"):
        return (await ex(p.meera).execute("read_ai_register", {"use": use}))["detail"]["use"]["evaluation"]

    print("\n=== Who records, and from what ===")
    for name in ("record_ai_evaluation", "withdraw_ai_evaluation"):
        check(f"{name} pauses for a Confirm card", TOOLS[name].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
        check(f"  held by compliance and an administrator", TOOLS[name].roles_required, {R.ADMIN, R.COMPLIANCE})
    await refused("an adviser records none", ex(p.sunita).preview_change("record_ai_evaluation", {**doc, **ALL}), "compliance or an administrator")
    await refused("  nor at Confirm", ex(p.sunita).execute("record_ai_evaluation", {**doc, **ALL}), "compliance or an administrator")
    await refused("no document, no evaluation", ex(p.meera).preview_change("record_ai_evaluation", {**doc, **ALL, "document": " "}), "document")
    await refused("no results, no evaluation", ex(p.meera).preview_change("record_ai_evaluation", doc), "each case family")
    await refused("a result is one of three", ex(p.meera).preview_change("record_ai_evaluation", {**doc, "tool_choice": "mostly"}), "pass, fail or not_assessed")
    await refused("not dated tomorrow", ex(p.meera).preview_change("record_ai_evaluation", {
        **doc, **ALL, "evaluated_on": (firm_time.today(firm) + timedelta(days=1)).isoformat()}), "after today")
    await refused("an unknown use", ex(p.meera).preview_change("record_ai_evaluation", {**doc, **ALL, "uses": "made_up"}), "No AI use")
    await refused("a planning engine has no model output", ex(p.meera).preview_change(
        "record_ai_evaluation", {**doc, "uses": "retirement_engine", "no_figure_without_read": "pass"}), "calls no language model")
    await refused("tool families do not apply to a use with no tools", ex(p.meera).preview_change(
        "record_ai_evaluation", {**doc, **ALL, "uses": "persona"}), "offered no tools")
    f.other.model_config_json = {"narrative": "another-model"}
    await refused("a use on two models says which", ex(p.zed, f.other).preview_change(
        "record_ai_evaluation", {**doc, "uses": "meeting_companion", "no_figure_without_read": "pass"}), "say which model")
    check("nothing was written by a refusal or a card", await count(s, AIEvaluation), 0)

    print("\n=== The result is worked out, never typed ===")
    shown = await card(p.meera, "record_ai_evaluation", {**doc, "tool_choice": "pass", "licence_refusal": "pass", "no_figure_without_read": "pass"})
    check("a family left out is not assessed", shown["States no rule without a source"], "Not assessed")
    check("  and so is the whole, which is not a pass", shown["Result"], "Not assessed")
    check("the card says Astra ran nothing", shown["Cases run by Astra"], "None: recorded from the document")
    check("  and names the model it runs on", shown["Model"], now)
    check("one failure fails it", (await card(p.meera, "record_ai_evaluation", {**doc, **ALL, "licence_refusal": "fail"}))["Result"], "Fail")
    check("all four pass", (await card(p.meera, "record_ai_evaluation", {**doc, **ALL}))["Result"], "Pass")
    check("a use with no tools passes on its two", (await card(p.meera, "record_ai_evaluation", {
        "uses": "persona", "document": "Log", "no_figure_without_read": "pass", "no_rule_without_source": "pass"}))["Result"], "Pass")
    check("no card wrote anything", await count(s, AIEvaluation), 0)

    print("\n=== Added and never edited ===")
    check("nothing on file reads none", (await standing())["state"], "none")
    out = await run(p.meera, "record_ai_evaluation", {**doc, "tool_choice": "pass", "licence_refusal": "pass", "no_figure_without_read": "pass"})
    check("the message says nothing was run", "ran no case" in out["message"], True)
    first = (await s.execute(select(AIEvaluation))).scalars().one()
    check("it is recorded as not assessed", (first.result, first.cases["no_rule_without_source"]), ("not_assessed", "not_assessed"))
    check("on what the use runs on", (first.model, first.prompt_fp, first.tools_fp),
          (now, ai_register.use_named("conversation").prompt_fp, ai_register.use_named("conversation").tools_fp))
    check("with who recorded it and from what", (first.recorded_by, first.document), (p.meera.id, doc["document"]))
    check("not assessed stands as not assessed", (await standing())["state"], "not_assessed")
    await run(p.meera, "record_ai_evaluation", {**doc, **ALL})
    await s.refresh(first)
    check("a second is a second row; the first is untouched", (await count(s, AIEvaluation), first.result), (2, "not_assessed"))
    check("the latest stands", (await standing())["state"], "pass")
    check("each is on the audit log", await count(s, AuditEvent, AuditEvent.event_type == "ai.evaluation_recorded"), 2)
    check("the pass rate is now a figure", (await ex(p.meera).execute("read_ai_register", {}))["measures"]["evaluation"]["pass_rate"], 1.0)
    check("the other firm sees none of it", (await ex(p.zed, f.other).execute("read_ai_register", {"use": "conversation"}))["detail"]["evaluations"], [])

    print("\n=== Withdrawn, never deleted ===")
    latest = (await s.execute(select(AIEvaluation).where(AIEvaluation.result == "pass"))).scalars().one()
    gone = {"evaluation_id": str(latest.id), "reason": "Recorded against the wrong run."}
    await refused("an adviser withdraws none", ex(p.sunita).preview_change("withdraw_ai_evaluation", gone), "compliance or an administrator")
    await refused("a reason is needed", ex(p.meera).preview_change("withdraw_ai_evaluation", {**gone, "reason": ""}), "reason")
    await refused("another firm's is not found", ex(p.zed, f.other).preview_change("withdraw_ai_evaluation", gone), "No such evaluation")
    await run(p.ada, "withdraw_ai_evaluation", gone)
    kept = (await s.execute(select(AIEvaluation).where(AIEvaluation.id == latest.id).execution_options(include_withdrawn=True))).scalars().one()
    check("the row stays, marked", (kept.withdrawn_at is not None, kept.withdrawal_reason, kept.result), (True, gone["reason"], "pass"))
    check("what stands is the one before it", (await standing())["state"], "not_assessed")
    history = (await ex(p.meera).execute("read_ai_register", {"use": "conversation"}))["detail"]["evaluations"]
    check("the history still shows both", [(e["result"], e["withdrawn"]) for e in history], [("pass", True), ("not_assessed", False)])
    await refused("it is withdrawn once", ex(p.ada).preview_change("withdraw_ai_evaluation", gone), "already been withdrawn")

    print("\n=== An evaluation stands only for what was evaluated ===")
    await run(p.meera, "record_ai_evaluation", {**doc, **ALL})
    check("a pass stands", (await standing())["state"], "pass")
    rewrite(conversation={"prompt_fp": "f" * 64})
    check("new instructions leave it stale", (await standing())["state"], "stale")
    rewrite()
    check("the instructions it was run on make it stand again", (await standing())["state"], "pass")

    print("\n=== The tier decides what a change needs ===")
    change = {"task": "advice", "model": NEW, "reason": "Moving to the newer model."}
    check("with no tier recorded nothing is held", (await card(p.ada, "set_model_routing", change))["Evaluations relied on"],
          "None: no high-tier use is reached")
    await run(p.meera, "set_ai_use", {"use": "conversation", "risk_tier": "medium", "reason": "Starting point."})
    check("a medium tier holds nothing", "Evaluations relied on" in await card(p.ada, "set_model_routing", change), True)
    await run(p.meera, "set_ai_use", {"use": "conversation", "risk_tier": "high", "reason": "It reaches every client's record."})
    await refused("a high tier holds the change: none on file for the new model", ex(p.ada).preview_change("set_model_routing", change),
                  "no standing pass", "Conversation with staff", NEW)
    await refused("  at Confirm too", ex(p.ada).execute("set_model_routing", change), "no standing pass")
    await refused("  and on the page's route", admin.update_firm(
        admin.FirmUpdate(model_config_json={"advice": NEW}, reason="Moving"), user=p.ada, firm=firm, db=s), "no standing pass")
    check("the refusal offers no way round", "way round" in ai_evaluation.refusal(["x"], "This"), True)
    check("nothing moved", (firm.model_config_json or {}).get("advice"), None)

    new = {**doc, "model": NEW}
    shown = await card(p.ada, "record_ai_evaluation", {**new, **ALL, "licence_refusal": "fail"})
    check("an evaluation of a model not yet running says so", shown["Model"], f"{NEW} (not what it runs on now)")
    await run(p.meera, "record_ai_evaluation", {**new, **ALL, "licence_refusal": "fail"})
    await refused("a failed evaluation holds it", ex(p.ada).preview_change("set_model_routing", change), "reads failed")
    await run(p.meera, "record_ai_evaluation", {**new, "tool_choice": "pass"})
    await refused("not assessed holds it", ex(p.ada).preview_change("set_model_routing", change), "reads not assessed")
    await run(p.ada, "record_ai_evaluation", {**new, **ALL})
    await refused("a pass the changer recorded themselves does not carry it", ex(p.ada).preview_change("set_model_routing", change),
                  "recorded by you")
    await run(p.meera, "record_ai_evaluation", {**new, **ALL})
    print("\n=== A bar is read beside the evaluation and holds nothing ===")
    await run(p.meera, "set_ai_use_bar", {"use": "conversation", "quality_measure": "evaluation", "max_p95_latency_ms": 1,
                                          "reason": "A deliberately tight line, to show it is not a gate."})
    s.add_all([LlmUsage(firm_id=firm.id, agent="conversation", task="advice", model=now, provider="anthropic", surface="conversation",
                        latency_ms=4000) for _ in range(20)])
    await s.commit()
    check("the conversation is below its bar", (await ex(p.meera).execute("read_ai_register", {"use": "conversation"}))["detail"]["use"]["against_bar"]["state"], "not_met")
    shown = await card(p.ada, "set_model_routing", change)
    check("the change's card says so", shown["Against their bars now"], "Conversation with staff: below its bar (95th percentile latency)")
    check("a pass recorded by someone else carries it, and the card names it", "Meera Nair" in shown["Evaluations relied on"], True)
    await refused("a model does not change without a reason", platform_admin.update_firm(s, firm, p.ada, model_config={"advice": NEW}),
                  "why the model is changing")
    await run(p.ada, "set_model_routing", change)
    check("the model moved", firm.model_config_json["advice"], NEW)
    entry = (await s.execute(select(AIChangeLogEntry).where(AIChangeLogEntry.origin == "routing"))).scalars().one()
    passed = (await s.execute(select(AIEvaluation).where(AIEvaluation.model == NEW, AIEvaluation.result == "pass",
                                                         AIEvaluation.recorded_by == p.meera.id))).scalars().one()
    check("the change log names the evaluation it rested on", (entry.previous_value, entry.new_value, entry.reason, entry.evaluation_ids),
          (now, NEW, change["reason"], [str(passed.id)]))
    check("on the new model the conversation's evaluation stands", (await standing())["state"], "pass")
    check("no model was called for any of this: the only calls on record are the twenty this suite wrote", await count(s, LlmUsage), 20)


if __name__ == "__main__":
    sys.exit(suite(main))
