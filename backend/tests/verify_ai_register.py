"""The AI register, read from the code's own catalogue (B-606).

    python -m tests.verify_ai_register

Against a throwaway SQLite database, with the model client faked. No network. Every person here is invented.
"""
from __future__ import annotations

import sys

from fastapi import HTTPException
from sqlalchemy import select

from app.api import ai_governance as routes
from app.atlas.registry import all_agents
from app.aurea_core import ai_register
from app.core.db import utcnow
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
    check("  and is held, because it calls a model", by["drift_rebalancing"]["held"], True)
    check("a high-tier agent that calls no model is not held", (by["billing"]["risk_tier"], by["billing"]["held"]), ("high", False))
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


if __name__ == "__main__":
    sys.exit(suite(main))
