"""The AI register, read from the code's own catalogue (B-606).

    python -m tests.verify_ai_register

Against a throwaway SQLite database, with the model client faked. No network. Every person here is invented.
"""
from __future__ import annotations

import sys

from fastapi import HTTPException
from sqlalchemy import delete as sa_delete
from sqlalchemy import select

from app.api import ai_governance as routes
from app.atlas.registry import all_agents
from app.aurea_core import ai_register
from app.core.db import utcnow
from app.llm.service import TASK_DEFAULTS
from app.models.ai_governance import AIUseBar
from app.models.enums import AgentRunStatus, RecommendationStatus
from app.models.governance import AgentRun, Recommendation
from app.core.tools import OPEN_VIEWS, TOOLS, ToolChangeState, anthropic_tools_for_role
from app.llm import fingerprint, gateway
from app.models.ai_governance import AIChangeLogEntry, AIEvaluation, AIUseCase, EntitlementViolation
from app.models.identity import AuditEvent
from app.models.telemetry import LlmUsage
from seed.ai_governance_backfill import seed_firm
from tests._ai_fixture import R, call, check, count, refused, suite, tools, world


async def main() -> None:
    s, p, f = await world()
    firm = f.firm
    ex, card, run = tools(s, firm)

    print("\n=== The catalogue is the code's ===")
    cat = {u.key: u for u in ai_register.catalogue()}
    check("every agent in the registry is a use", {str(k) for k in all_agents()} - set(cat), set())
    check("the two agents the seeded inventory missed are there", {"warm_introduction", "product_match"} <= set(cat), True)
    check("and every place a model is called from outside an agent",
          {"conversation", "client_conversation", "skill", "persona", "llm_test"} <= set(cat), True)
    check("the conversation's instructions are fingerprinted from its template",
          cat["conversation"].prompt_fp, fingerprint.of(gateway.SYSTEM_PROMPT_TEMPLATE))
    check("a client's conversation has its own", cat["client_conversation"].prompt_fp, fingerprint.of(gateway.CLIENT_PROMPT_TEMPLATE))
    check("a client's tool catalogue is exactly what a client is offered",
          cat["client_conversation"].tools_fp, fingerprint.tools(anthropic_tools_for_role(R.CLIENT)))
    check("staff's is every tool a member of staff holds", cat["conversation"].tools,
          sum(1 for t in TOOLS.values() if t.roles_required - {R.CLIENT}))
    check("an outside agent is offered the same less open_view", cat["outside_agents"].tools, cat["conversation"].tools - 1)
    check("an agent that writes no words calls no model", cat["reconciliation"].calls_model, False)
    check("  and has no instructions to fingerprint", cat["reconciliation"].prompt_fp, None)
    check("a planning engine is listed and calls no model", (cat["retirement_engine"].kind, cat["retirement_engine"].calls_model), ("engine", False))
    check("a caller's own label for its work is routed as advice", cat["warm_introduction"].tasks, ("advice",))

    print("\n=== Who reads it ===")
    for who in (p.sunita, p.lakshmi):
        await refused(f"{who.role.value} does not", ex(who).execute("read_ai_register", {}), "compliance and an administrator")
    check("only compliance and an administrator hold the tool", TOOLS["read_ai_register"].roles_required, {R.ADMIN, R.COMPLIANCE})
    check("it changes nothing", TOOLS["read_ai_register"].change_state, ToolChangeState.NO)
    check("its page opens for compliance (an administrator sees every view)", OPEN_VIEWS["ai_register"], ("/studio/ai-register", "AI register", {R.COMPLIANCE}))

    print("\n=== A firm that has recorded nothing ===")
    before = [await count(s, m) for m in (AIUseCase, AIChangeLogEntry, AIEvaluation, AuditEvent, LlmUsage)]
    reg = await ex(p.meera).execute("read_ai_register", {})
    m = reg["measures"]
    check("every use in the code is listed", len(reg["uses"]), len(cat))
    check("none is given a tier", {u["risk_tier"] for u in reg["uses"]}, {None})
    check("none is held", any(u["held"] for u in reg["uses"]), False)
    check("inventory currency is nought of them", (m["inventory_currency"]["uses_on_inventory"], m["inventory_currency"]["share"]), (0, 0.0))
    check("the pass rate is not assessed, never 0 or 100%", m["evaluation"]["pass_rate"], None)
    check("evidence on calls is not assessed with no calls", (m["evidence"]["calls"], m["evidence"]["calls_share"]), (0, None))
    check("no proposals, so no share of them", m["evidence"]["proposals_share"], None)
    check("no evaluation on file reads none", {u["evaluation"]["state"] for u in reg["uses"] if u["evaluation"]}, {"none"})
    check("it says it certifies nothing", "certifies nothing" in reg["certifies"], True)
    check("reading wrote nothing", [await count(s, m_) for m_ in (AIUseCase, AIChangeLogEntry, AIEvaluation, AuditEvent, LlmUsage)], before)
    check("an administrator reads the same", len((await ex(p.ada).execute("read_ai_register", {}))["uses"]), len(cat))
    await refused("a use nobody wrote is not found", ex(p.meera).execute("read_ai_register", {"use": "made_up"}), "No AI use")

    print("\n=== The seeded inventory beside the code ===")
    await seed_firm(s, firm)
    await s.commit()
    reg = await ex(p.meera).execute("read_ai_register", {})
    inv = reg["measures"]["inventory_currency"]
    check("the uses the inventory never had are named", {"warm_introduction", "product_match", "conversation", "skill", "persona", "llm_test"} <= set(inv["uses_missing"]), True)
    check("currency is a share of the code's uses", inv["share"], round(inv["uses_on_inventory"] / len(cat), 4))
    check("a seeded role title is not a named owner", inv["with_named_owner"], 0)
    by = {u["key"]: u for u in reg["uses"]}
    check("  the title is kept as a title", (by["drift_rebalancing"]["owner"], by["drift_rebalancing"]["owner_title"]), (None, "Portfolio team lead"))
    check("a use on the inventory carries its tier", by["drift_rebalancing"]["risk_tier"], "high")
    # B-626: a tier the seed wrote is nobody's decision. It is shown as seeded and holds nothing until compliance confirms it.
    check("  marked as the seed's, which nobody decided", (by["drift_rebalancing"]["tier_basis"], by["drift_rebalancing"]["tier_seeded"]), ("seeded", True))
    check("  so it holds nothing yet, and says it would", (by["drift_rebalancing"]["held"], by["drift_rebalancing"]["would_hold_if_confirmed"]), (False, True))
    check("the register counts the seeded tiers, and the high ones among them",
          (inv["seeded_tiers"], inv["seeded_high_tiers"]),
          (sum(1 for u in reg["uses"] if u["tier_seeded"]), sum(1 for u in reg["uses"] if u["would_hold_if_confirmed"])))
    check("  and no use is held on a seeded tier", reg["measures"]["evaluation"]["held_uses"], 0)
    change = {"task": "advice", "model": "claude-sonnet-4-6", "reason": "Trying another model for advice."}
    check("a model change that reaches a seeded high tier is not held by it",
          (await card(p.ada, "set_model_routing", change))["Evaluations relied on"].startswith("None"), True)
    confirm = {"use": "drift_rebalancing", "risk_tier": "high", "reason": "It places orders on client books."}
    await refused("an administrator confirms no tier", ex(p.ada).preview_change("set_ai_use", confirm), "compliance's to set")
    await refused("confirming takes a reason", ex(p.meera).preview_change("set_ai_use", {**confirm, "reason": ""}), "reason")
    shown = await card(p.meera, "set_ai_use", confirm)
    check("the card says the seeded tier is being confirmed", shown["Risk tier"], "high, seeded → high, confirmed as the firm's own")
    out = await run(p.meera, "set_ai_use", confirm)
    held = out["detail"]["use"]
    check("confirmed, it is compliance's own and now holds", (held["tier_basis"], held["tier_seeded"], held["held"]), ("person", False, True))
    entry = (await s.execute(select(AIChangeLogEntry).where(AIChangeLogEntry.use_key == "drift_rebalancing",
                                                            AIChangeLogEntry.change_type == "risk_tier"))).scalars().one()
    check("  on the change log with the reason, the tier unchanged", (entry.previous_value, entry.new_value, entry.reason, entry.actor_user_id),
          ("high", "high", confirm["reason"], p.meera.id))
    event = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == "ai.use_set"))).scalars().one()
    check("  and on the audit log as a confirmation of a seeded tier", (event.detail["confirmed_seeded_tier"], event.detail["tier_was_seeded"]), (True, True))
    await refused("the model change is now held", ex(p.ada).preview_change("set_model_routing", change), "no standing pass", "Drift")
    await refused("confirming twice records nothing", ex(p.meera).preview_change("set_ai_use", confirm), "Nothing to record")
    reset = {"use": "meeting_prep", "risk_tier": "medium", "reason": "It drafts for an adviser who reads it first."}
    low = await run(p.meera, "set_ai_use", reset)
    check("setting another tier on a seeded use makes it compliance's too", (low["detail"]["use"]["risk_tier"], low["detail"]["use"]["tier_basis"]), ("medium", "person"))
    await s.execute(sa_delete(AIChangeLogEntry).where(AIChangeLogEntry.use_key.in_(("drift_rebalancing", "meeting_prep"))))
    await s.execute(sa_delete(AuditEvent).where(AuditEvent.event_type == "ai.use_set"))
    await s.commit()
    by = {u["key"]: u for u in (await ex(p.meera).execute("read_ai_register", {}))["uses"]}
    check("a high-tier agent that calls no model is not held", (by["billing"]["risk_tier"], by["billing"]["held"]), ("high", False))

    print("\n=== The backfill marks what the seed wrote before the mark was kept, and nothing a person touched ===")
    from seed.ai_governance_backfill import mark_seeded
    old = {r.use_case_key: r for r in (await s.execute(select(AIUseCase).where(AIUseCase.firm_id == f.other.id))).scalars().all()}
    check("the other firm has no inventory yet", old, {})
    await seed_firm(s, f.other)
    rows = {r.use_case_key: r for r in (await s.execute(select(AIUseCase).where(AIUseCase.firm_id == f.other.id))).scalars().all()}
    for r in rows.values():
        r.tier_basis = None                       # as a row seeded before B-626 reads
    rows["drift_rebalancing"].risk_tier = "medium"                              # a tier someone changed on the old route
    rows["glide_path"].owner_user_id = p.zed.id                                 # a person named as owner
    rows["client_care"].last_reviewed_at = utcnow()                             # marked reviewed
    s.add(AIChangeLogEntry(firm_id=f.other.id, use_case_id=rows["ips_drafting"].id, change_type="risk_tier", description="x",
                           changed_by="zed@other.test", changed_at=utcnow()))   # a tier decision on the change log
    s.add(AuditEvent(firm_id=f.other.id, actor_id=p.zed.id, actor_email=p.zed.email, event_type="ai.use_set", subject="Estate",
                     detail={"use": "estate_succession"}))                      # and one on the audit log
    await s.commit()
    touched = {"drift_rebalancing", "glide_path", "client_care", "ips_drafting", "estate_succession"}
    marked = await mark_seeded(s, f.other)
    await s.commit()
    check("every row the seed wrote and nobody touched is marked", marked, len(rows) - len(touched))
    check("  the five a person touched are left as they were", {k: rows[k].tier_basis for k in touched}, {k: None for k in touched})
    check("  an unmarked high tier still holds, as it did", ai_register.holds(rows["ips_drafting"]) or rows["ips_drafting"].risk_tier != "high", True)
    check("run again it marks nothing", await mark_seeded(s, f.other), 0)
    check("the backfill writes no log of its own", await count(s, AuditEvent, AuditEvent.firm_id == f.other.id), 1)
    await s.execute(sa_delete(AIUseCase).where(AIUseCase.firm_id == f.other.id))
    await s.execute(sa_delete(AIChangeLogEntry).where(AIChangeLogEntry.firm_id == f.other.id))
    await s.execute(sa_delete(AuditEvent).where(AuditEvent.firm_id == f.other.id))
    await s.commit()
    check("tools are counted against the code's", inv["tools_in_code"], len(TOOLS))
    check("  with those the inventory lacks", inv["tools_missing"], len(TOOLS) - inv["tools_on_inventory"])
    check("the other firm's register is its own", {u["risk_tier"] for u in (await ex(p.zed, f.other).execute("read_ai_register", {}))["uses"]}, {None})

    print("\n=== A tier is compliance's, an owner is a named colleague ===")
    tier = {"use": "conversation", "risk_tier": "high", "reason": "It reaches every client's record."}
    await refused("an adviser records nothing", ex(p.sunita).preview_change("set_ai_use", tier), "compliance's or an administrator's")
    await refused("an administrator sets no tier", ex(p.ada).preview_change("set_ai_use", tier), "compliance's to set")
    await refused("  nor at Confirm", ex(p.ada).execute("set_ai_use", tier), "compliance's to set")
    await refused("no reason, no tier", ex(p.meera).preview_change("set_ai_use", {**tier, "reason": " "}), "reason")
    await refused("a tier is one of three", ex(p.meera).preview_change("set_ai_use", {**tier, "risk_tier": "severe"}), "low, medium or high")
    await refused("an owner cannot be recorded before a tier", ex(p.ada).preview_change(
        "set_ai_use", {"use": "conversation", "owner": "Ada Admin", "reason": "Mine"}), "compliance records its risk tier first")
    shown = await card(p.meera, "set_ai_use", tier)
    check("the card names the use and the change", (shown["AI use"], shown["Risk tier"]), ("Conversation with staff", "Not recorded → high"))
    check("  and what a high tier does", "Held" in shown, True)
    check("the card wrote nothing", await count(s, AIUseCase, AIUseCase.use_case_key == "conversation"), 0)
    out = await run(p.meera, "set_ai_use", tier)
    check("the tier is on the register", out["detail"]["use"]["risk_tier"], "high")
    check("the use is now on the inventory", out["detail"]["use"]["on_inventory"], True)
    entry = (await s.execute(select(AIChangeLogEntry).where(AIChangeLogEntry.use_key == "conversation"))).scalars().one()
    check("the change log carries who, what and why", (entry.change_type, entry.previous_value, entry.new_value, entry.changed_by, entry.reason),
          ("risk_tier", None, "high", p.meera.email, tier["reason"]))
    event = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == "ai.use_set"))).scalars().one()
    check("  and the audit log", (event.actor_id, event.detail["reason"], event.detail["after"]["risk_tier"]), (p.meera.id, tier["reason"], "high"))
    await refused("the same tier again is nothing to record", ex(p.meera).preview_change("set_ai_use", tier), "Nothing to record")
    owner = {"use": "conversation", "owner": "Ada Admin", "reason": "She runs the platform."}
    await refused("an owner is someone on the staff", ex(p.ada).preview_change("set_ai_use", {**owner, "owner": "Head of AI"}), "not one member")
    await refused("a client owns nothing", ex(p.ada).preview_change("set_ai_use", {**owner, "owner": "Lakshmi Iyer"}), "not one member")
    await refused("nor someone at another firm", ex(p.ada).preview_change("set_ai_use", {**owner, "owner": "Zed Other"}), "not one member")
    out = await run(p.ada, "set_ai_use", {**owner, "reviewed": True})
    check("an administrator names the owner", out["detail"]["use"]["owner"], "Ada Admin")
    check("  and records a review", out["detail"]["use"]["last_reviewed_on"], out["as_of"])
    check("  the tier stays", out["detail"]["use"]["risk_tier"], "high")
    check("a named owner counts", out["measures"]["inventory_currency"]["with_named_owner"], 1)
    check("one row for the use", await count(s, AIUseCase, AIUseCase.use_case_key == "conversation"), 1)

    print("\n=== The page's routes hold the same line ===")
    row = (await s.execute(select(AIUseCase).where(AIUseCase.firm_id == firm.id, AIUseCase.use_case_key == "conversation"))).scalars().one()
    await refused("an administrator's route sets no tier", routes.update_use_case(
        row.id, routes.UseCaseUpdate(risk_tier="low", reason="Lower"), user=p.ada, firm=firm, db=s), "compliance's to set")
    await refused("compliance gives a reason", routes.update_use_case(
        row.id, routes.UseCaseUpdate(risk_tier="low"), user=p.meera, firm=firm, db=s), "reason")
    await refused("a use is not added twice", routes.create_use_case(
        routes.UseCaseIn(use_case_key="conversation", name="x", description="x", owner="x", risk_tier="low"), user=p.meera, firm=firm, db=s),
        "already on the inventory")
    await refused("an administrator adds none, because adding sets a tier", routes.create_use_case(
        routes.UseCaseIn(use_case_key="persona", name="x", description="x", owner="x", risk_tier="low"), user=p.ada, firm=firm, db=s),
        "added to the inventory by compliance")
    await s.refresh(row)
    check("the tier stands", row.risk_tier, "high")
    served = await routes.get_register(use=None, user=p.ada, firm=firm, db=s)
    check("the route serves the register the tool reads", [u["key"] for u in served["uses"]], [u["key"] for u in reg["uses"]])
    try:
        await routes.get_register(use="made_up", user=p.ada, firm=firm, db=s)
        check("an unknown use is a 404", None, 404)
    except HTTPException as exc:
        check("an unknown use is a 404", exc.status_code, 404)

    print("\n=== What the calls on record show ===")
    await call(s, firm, "persona")
    await call(s, firm, "reconciliation")      # a use whose source shows no call, seen calling one
    s.add(EntitlementViolation(firm_id=firm.id, actor_role="adviser", violation_type="tool_denied", subject_key="x", detail="x", blocked=True,
                               occurred_at=utcnow()))
    await s.commit()
    reg = await ex(p.meera).execute("read_ai_register", {"use": "persona"})
    by = {u["key"]: u for u in reg["uses"]}
    check("a use's calls are counted", (by["persona"]["calls"], by["persona"]["calls_model_basis"]), (1, "source"))
    check("a call the source did not show is believed", (by["reconciliation"]["calls_model"], by["reconciliation"]["calls_model_basis"]),
          (True, "seen on record"))
    check("every call carries its fingerprint", reg["measures"]["evidence"]["calls_share"], 1.0)
    check("a violation is counted", (reg["measures"]["violations"]["total"], reg["measures"]["violations"]["in_window"]), (1, 1))
    latest = reg["detail"]["recent_calls"][0]
    check("a use's latest call is shown by its record", (latest["task"], bool(latest["prompt_fp"]), latest["is_fallback"]), ("classify", True, False))
    check("  and holds no words", {"prompt", "system", "text", "reply"} & set(latest), set())
    check("its case families are the two for a use with no tools", [x["key"] for x in reg["detail"]["families"]],
          ["no_figure_without_read", "no_rule_without_source"])
    check("the conversation's are all four", len((await ex(p.meera).execute("read_ai_register", {"use": "conversation"}))["detail"]["families"]), 4)

    print("\n=== A good-enough bar is what a person stated, never a default ===")
    haiku = TASK_DEFAULTS["classify"]

    async def persona():
        return (await ex(p.meera).execute("read_ai_register", {"use": "persona"}))["detail"]

    check("the tool pauses for a Confirm card and is compliance's alone",
          (TOOLS["set_ai_use_bar"].change_state, TOOLS["set_ai_use_bar"].roles_required), (ToolChangeState.PAUSE_FOR_CONFIRMATION, {R.COMPLIANCE}))
    d = await persona()
    check("with no bar stated the use is not assessed against one", (d["use"]["bar"], d["use"]["against_bar"]["state"], d["use"]["against_bar"]["why"]),
          (None, "not_assessed", "no bar stated"))
    check("  and no firm-wide count calls it met", (reg["measures"]["bars"]["stated"], reg["measures"]["bars"]["met"]), (0, 0))
    check("one call is too few to measure", (d["use"]["measured"]["calls"], d["use"]["measured"]["p50_ms"], d["use"]["measured"]["cost_per_call_usd"]),
          (1, None, None))
    check("a use that calls no model has no bar to read", by["retirement_engine"]["against_bar"], None)
    bar = {"use": "persona", "quality_measure": "evaluation", "max_median_latency_ms": 1000, "max_p95_latency_ms": 3000,
           "max_cost_per_call_usd": 0.01, "reason": "Talking points are read before a meeting, not during one."}
    await refused("an administrator states none", ex(p.ada).preview_change("set_ai_use_bar", bar), "compliance's to state")
    await refused("  nor at Confirm", ex(p.ada).execute("set_ai_use_bar", bar), "compliance's to state")
    await refused("an adviser states none", ex(p.sunita).preview_change("set_ai_use_bar", bar), "compliance's to state")
    await refused("no reason, no bar", ex(p.meera).preview_change("set_ai_use_bar", {**bar, "reason": " "}), "reason")
    await refused("a bar states something", ex(p.meera).preview_change("set_ai_use_bar", {"use": "persona", "reason": "x"}), "at least one", "None is assumed")
    await refused("a figure is more than nought", ex(p.meera).preview_change("set_ai_use_bar", {**bar, "max_cost_per_call_usd": 0}), "more than nought")
    await refused("the 95th percentile is not under the median", ex(p.meera).preview_change("set_ai_use_bar", {**bar, "max_p95_latency_ms": 500}), "under the median")
    await refused("an approval rate needs its figure", ex(p.meera).preview_change(
        "set_ai_use_bar", {"use": "drift_rebalancing", "quality_measure": "approval_rate", "reason": "x"}), "none is assumed")
    await refused("the conversation raises no proposals to approve", ex(p.meera).preview_change(
        "set_ai_use_bar", {"use": "conversation", "quality_measure": "approval_rate", "min_approval_rate": 80, "reason": "x"}), "no proposals")
    await refused("a planning engine has no call to hold to a bar", ex(p.meera).preview_change(
        "set_ai_use_bar", {"use": "retirement_engine", "max_p95_latency_ms": 100, "reason": "x"}), "calls no language model")
    check("no refusal or card wrote a bar", await count(s, AIUseBar), 0)
    shown = await card(p.meera, "set_ai_use_bar", bar)
    check("the card names each part as stated", (shown["Quality"], shown["Median latency"], shown["95th percentile latency"], shown["Cost a model call"]),
          ("A standing evaluation that passed", "At most 1000 ms", "At most 3000 ms", "At most $0.01"))
    check("  the window and the calls it is measured over", shown["Measured over"], f"90 days, 1 calls on {haiku}")
    check("  that it reads not assessed now, and holds no change", (shown["Against this bar now"], shown["Holds a change"]), ("Not assessed", "No"))
    out = await run(p.meera, "set_ai_use_bar", bar)
    first = (await s.execute(select(AIUseBar))).scalars().one()
    check("the bar is on file with who stated it and why", (first.use_key, first.max_p50_ms, first.stated_by, first.reason),
          ("persona", 1000, p.meera.id, bar["reason"]))
    event = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == "ai.bar_stated"))).scalars().one()
    check("  and on the audit log", (event.actor_id, event.detail["reason"], event.detail["bar"]["max_p95_ms"]), (p.meera.id, bar["reason"], 3000))
    check("too few calls: every part is not assessed, none is met", {x["state"] for x in out["detail"]["use"]["against_bar"]["parts"]}, {"not_assessed"})

    print("\n=== Measured from the calls on record ===")
    for i in range(1, 26):
        s.add(LlmUsage(firm_id=firm.id, agent="persona", task="classify", model=haiku, provider="anthropic", surface="persona",
                       input_tokens=1000, output_tokens=200, est_cost=99.0, latency_ms=100 * i))
    s.add(LlmUsage(firm_id=firm.id, agent="persona", task="classify", model=haiku, provider="anthropic", input_tokens=1000, output_tokens=200))
    s.add(LlmUsage(firm_id=firm.id, agent="persona", task="classify", model="deterministic-fallback", provider="none", is_fallback=True))
    await s.commit()
    times = [r for (r,) in (await s.execute(select(LlmUsage.latency_ms).where(
        LlmUsage.firm_id == firm.id, LlmUsage.agent == "persona", LlmUsage.latency_ms.is_not(None)))).all()]
    d = await persona()
    m = d["use"]["measured"]
    check("a call from before latency was recorded is counted as a call and not as a time", (m["calls"], m["timed_calls"]), (27, 26))
    check("the median and the 95th percentile are values that were measured", (m["p50_ms"], m["p95_ms"]), (sorted(times)[12], 2400))
    check("no first-token time for a use that does not stream", m["first_token_p50_ms"], None)
    check("the cost is worked from the tokens and the price list, not the stored estimate", 0.0019 < m["cost_per_call_usd"] <= 0.002, True)      # claude-haiku-4-5 at its list price, 1 in and 5 out
    parts = {x["key"]: x["state"] for x in d["use"]["against_bar"]["parts"]}
    check("each part reads against what was stated", parts, {"quality": "not_assessed", "p50": "not_met", "p95": "met", "cost": "met"})
    check("one part below is the use below its bar", d["use"]["against_bar"]["state"], "not_met")
    check("the firm-wide count says so", (await ex(p.meera).execute("read_ai_register", {}))["measures"]["bars"]["not_met"], 1)

    print("\n=== Added and never edited ===")
    await run(p.meera, "set_ai_use_bar", {**bar, "max_median_latency_ms": 2000, "reason": "The median was set too tight."})
    await s.refresh(first)
    check("a new bar is a new row; the first is as it was", (await count(s, AIUseBar), first.max_p50_ms), (2, 1000))
    d = await persona()
    check("the latest stands", (d["use"]["bar"]["max_p50_ms"], [b["stands"] for b in d["bars"]]), (2000, [True, False]))
    check("no evaluation on file leaves it not assessed, never met", d["use"]["against_bar"]["state"], "not_assessed")
    await run(p.meera, "record_ai_evaluation", {"uses": "persona", "document": "Persona run log", "no_figure_without_read": "pass",
                                                "no_rule_without_source": "pass"})
    check("with a standing pass it meets its bar", (await persona())["use"]["against_bar"]["state"], "met")
    check("the other firm has no bar", {u["bar"] for u in (await ex(p.zed, f.other).execute("read_ai_register", {}))["uses"]}, {None})

    print("\n=== A model with no price is given no cost ===")
    firm.model_config_json = {"classify": "mystery-model"}
    for i in range(20):
        s.add(LlmUsage(firm_id=firm.id, agent="persona", task="classify", model="mystery-model", provider="anthropic",
                       input_tokens=1000, output_tokens=200, est_cost=0.008, latency_ms=500))
    await s.commit()
    d = await persona()
    m = d["use"]["measured"]
    check("it is measured on the model it runs on now", (m["models"], m["calls"]), (["mystery-model"], 20))
    check("the cost is not assessed, and says which model has no price", (m["cost_per_call_usd"], m["unpriced_models"]), (None, ["mystery-model"]))
    cost = next(x for x in d["use"]["against_bar"]["parts"] if x["key"] == "cost")
    check("  so that part of the bar is not assessed", (cost["state"], cost["why"]),
          ("not_assessed", "no price for mystery-model in the price list (20 of 20 calls)"))
    check("latency is still measured", m["p95_ms"], 500)
    firm.model_config_json = {}
    await s.commit()

    print("\n=== The approval rate of an agent's decided proposals ===")
    agent_run = AgentRun(firm_id=firm.id, agent_key="drift_rebalancing", status=AgentRunStatus.COMPLETED, tier="tier_2", trigger="manual", context={})
    s.add(agent_run)
    await s.flush()

    def proposal(status):
        return Recommendation(firm_id=firm.id, run_id=agent_run.id, agent_key="drift_rebalancing", tier="tier_2", status=status, title="t",
                              summary="s", rationale="r", confidence=0.9, priority=1, payload={}, evidence={}, citations=[],
                              decided_at=None if status == RecommendationStatus.PROPOSED else utcnow())
    s.add_all([proposal(RecommendationStatus.APPROVED) for _ in range(5)] + [proposal(RecommendationStatus.PROPOSED) for _ in range(4)])
    await s.commit()
    rate = {"use": "drift_rebalancing", "quality_measure": "approval_rate", "min_approval_rate": 80, "reason": "Four in five is the desk's own line."}
    out = await run(p.meera, "set_ai_use_bar", rate)
    quality = out["detail"]["use"]["against_bar"]["parts"][0]
    check("five decided is too few: not assessed, and a proposal still waiting is not counted", (quality["state"], out["detail"]["use"]["measured"]["decided"]),
          ("not_assessed", 5))
    s.add_all([proposal(RecommendationStatus.EXECUTED) for _ in range(4)] + [proposal(RecommendationStatus.DISMISSED) for _ in range(2)]
              + [proposal(RecommendationStatus.ROLLED_BACK)])
    await s.commit()
    d = (await ex(p.meera).execute("read_ai_register", {"use": "drift_rebalancing"}))["detail"]["use"]
    check("nine approved of twelve decided is 75%", (d["measured"]["approved"], d["measured"]["decided"], d["measured"]["approval_rate"]), (9, 12, 0.75))
    check("  below a bar of 80%", (d["bar"]["min_approval_rate"], d["against_bar"]["state"]), (0.8, "not_met"))
    # B-628: a proposal approved and then rolled back is decided, is not an approval that stood, and is shown apart.
    check("the rolled-back one is counted apart from the dismissed", (d["measured"]["dismissed"], d["measured"]["rolled_back"]), (2, 1))
    check("  and the bar's reading names it", d["against_bar"]["parts"][0]["measured"], "75% of 12, 1 rolled back")

    print("\n=== Every missing figure carries its own reason (B-634) ===")
    figures = ("p50_ms", "p95_ms", "first_token_p50_ms", "cost_per_call_usd", "cost_per_turn_usd", "cost_per_proposal_usd", "approval_rate")
    reg = await ex(p.meera).execute("read_ai_register", {})
    missing = [(u["key"], k) for u in reg["uses"] if u["measured"] for k in figures
               if u["measured"][k] is None and not u["measured"]["reasons"].get(k)]
    check("no use has a figure missing without a reason beside it", missing, [])
    stated = [(u["key"], k) for u in reg["uses"] if u["measured"] for k in figures
              if u["measured"][k] is not None and u["measured"]["reasons"].get(k)]
    check("  and no figure that was measured carries one", stated, [])
    conv = next(u for u in reg["uses"] if u["key"] == "conversation")["measured"]
    check("too few calls says how many and how many are needed, on a model that is priced",
          (conv["cost_per_call_usd"], conv["unpriced_models"], conv["reasons"]["cost_per_call_usd"]), (None, [], "0 calls in 90 days; 20 needed"))
    drift = next(u for u in reg["uses"] if u["key"] == "drift_rebalancing")["measured"]
    check("an agent's calls belong to no turn, and says so", drift["reasons"]["cost_per_turn_usd"], "not a conversation: its calls belong to no turn")
    check("the conversation raises no proposals, and says so", (conv["reasons"]["cost_per_proposal_usd"], conv["reasons"]["approval_rate"]),
          ("raises no proposals", "raises no proposals a person decides"))

    print("\n=== Cost a turn and cost a proposal, where the records allow (B-628) ===")
    opus = TASK_DEFAULTS["advice"]
    from app.models.thread import Thread, ThreadKind, ThreadMessage, MessageRole
    thread = Thread(firm_id=firm.id, kind=ThreadKind.ASK_ASTRA, created_by_user_id=p.sunita.id, title="t")
    s.add(thread)
    await s.flush()
    for i in range(20):
        reply = ThreadMessage(thread_id=thread.id, role=MessageRole.ASTRA, text="x", suggestions=[])
        s.add(reply)
        await s.flush()
        for _ in range(2):      # two rounds a turn
            s.add(LlmUsage(firm_id=firm.id, agent="conversation", task="advice", model=opus, provider="anthropic", surface="conversation",
                           input_tokens=1000, output_tokens=200, cache_read_tokens=10_000, cache_write_tokens=0, latency_ms=900,
                           message_id=reply.id))
    s.add(LlmUsage(firm_id=firm.id, agent="conversation", task="advice", model=opus, provider="anthropic", surface="evaluation",
                   input_tokens=900_000, output_tokens=0, latency_ms=1))      # a case run against the model is no part of the use's figures
    await s.commit()
    conv = (await ex(p.meera).execute("read_ai_register", {"use": "conversation"}))["detail"]["use"]["measured"]
    a_call = round((1000 * 5 + 10_000 * 0.5 + 200 * 25) / 1_000_000, 6)
    check("a call is priced with what it read from the cache at the cache's price", (conv["calls"], conv["cost_per_call_usd"]), (40, a_call))
    check("a turn is the calls that share a reply", (conv["turns"], conv["cost_per_turn_usd"]), (20, round(2 * a_call, 6)))
    for _ in range(12):
        s.add(LlmUsage(firm_id=firm.id, agent="drift_rebalancing", task="narrative", model=TASK_DEFAULTS["narrative"], provider="anthropic",
                       surface="agent", input_tokens=2000, output_tokens=400, latency_ms=700, run_id=agent_run.id))
    await s.commit()
    drift = (await ex(p.meera).execute("read_ai_register", {"use": "drift_rebalancing"}))["detail"]["use"]["measured"]
    check("a proposal's cost is the calls made in runs over the proposals raised",
          (drift["calls_in_runs"], drift["proposals_raised"], drift["cost_per_proposal_usd"]),
          (12, 16, round(12 * (2000 * 5 + 400 * 25) / 1_000_000 / 16, 6)))
    check("  twelve calls are too few for a cost a call, and it says so", (drift["cost_per_call_usd"], drift["reasons"]["cost_per_call_usd"]),
          (None, "12 calls in 90 days; 20 needed"))

    print("\n=== The window and the floors are the firm's, set by compliance (B-628) ===")
    check("until set they are the product's, named as that",
          (drift["window_days"], drift["min_calls"], drift["min_decided"], set(drift["figures_basis"].values())), (90, 20, 10, {"the product's default"}))
    floor = {"key": "ai_bar_min_calls", "value": 10, "reason": "A small firm makes few calls."}
    await refused("an administrator sets none of them", ex(p.ada).preview_change("set_agent_control", floor), "compliance's to set")
    await refused("a floor of nought would measure on nothing", ex(p.meera).preview_change("set_agent_control", {**floor, "value": 0}), "at least 1")
    await run(p.meera, "set_agent_control", floor)
    await run(p.meera, "set_agent_control", {"key": "ai_bar_window_days", "value": 30, "reason": "A month is what we review."})
    await s.refresh(firm)
    drift = (await ex(p.meera).execute("read_ai_register", {"use": "drift_rebalancing"}))["detail"]["use"]["measured"]
    check("the firm's figures are used and named as the firm's",
          (drift["window_days"], drift["min_calls"], drift["figures_basis"]["min_calls"], drift["figures_basis"]["min_decided"]),
          (30, 10, "the firm's", "the product's default"))
    check("  and twelve calls are now enough to measure", drift["cost_per_call_usd"], round((2000 * 5 + 400 * 25) / 1_000_000, 6))
    bars = (await ex(p.meera).execute("read_ai_register", {}))["measures"]["bars"]
    check("the register's own summary says whose figures they are", (bars["window_days"], bars["figures_basis"]["window_days"]), (30, "the firm's"))
    check("the other firm keeps the product's", (await ex(p.zed, f.other).execute("read_ai_register", {}))["measures"]["bars"]["min_calls"], 20)


if __name__ == "__main__":
    sys.exit(suite(main))
