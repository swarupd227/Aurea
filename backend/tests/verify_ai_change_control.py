"""Change control on models, prompts and tools, read from fingerprints (B-608).

    python -m tests.verify_ai_change_control

Against a throwaway SQLite database, with the model client faked. No network. Every person here is invented.
"""
from __future__ import annotations

import sys

from sqlalchemy import select

from app.api import admin
from app.aurea_core import ai_changes, ai_register, platform_admin
from app.core.tools import TOOLS, ToolChangeState
from app.llm.gateway import Gateway
from app.llm.service import TASK_DEFAULTS
from app.models.ai_governance import AIChangeLogEntry
from app.models.identity import AuditEvent
from app.models.thread import Thread, ThreadKind
from tests._ai_fixture import R, call, check, count, refused, rewrite, suite, tools, world

NEW_PROMPT, NEWER_PROMPT = "a" * 64, "b" * 64


async def main() -> None:
    s, p, f = await world()
    firm = f.firm
    ex, card, run = tools(s, firm)
    persona = ai_register.use_named("persona")
    classify = TASK_DEFAULTS["classify"]

    async def entries(**where):
        q = select(AIChangeLogEntry).where(AIChangeLogEntry.firm_id == firm.id).order_by(AIChangeLogEntry.changed_at, AIChangeLogEntry.created_at)
        for k, v in where.items():
            q = q.where(getattr(AIChangeLogEntry, k) == v)
        return list((await s.execute(q)).scalars().all())

    async def awaiting(u=p.meera, fm=firm):
        return (await ex(u, fm).execute("read_ai_register", {}))["awaiting_acceptance"]

    def frozen(rows):
        return [(r.id, r.use_key, r.change_type, r.origin, r.previous_value, r.new_value, r.changed_by, r.reason) for r in rows]

    print("\n=== The first call sets what a use ran on ===")
    check("nothing on the log before any call", await entries(), [])
    check("and nothing awaiting: a use never met has no baseline", await awaiting(), [])
    await call(s, firm, "persona")
    first = await entries()
    check("its instructions and its task's model are first seen",
          {(e.use_key, e.change_type, e.origin, e.new_value) for e in first},
          {("persona", "prompt", "first_seen", persona.prompt_fp), ("task:classify", "model", "first_seen", classify)})
    check("written by the product, with no reason, because nobody decided it", {(e.changed_by, e.reason) for e in first}, {("system", None)})
    check("a first sighting is not a change", await count(s, AuditEvent, AuditEvent.event_type == "ai.change_detected"), 0)
    await call(s, firm, "persona")
    check("a second call adds nothing", len(await entries()), 2)
    check("nothing is awaiting", await awaiting(), [])

    print("\n=== A change is detected from the fingerprint ===")
    rewrite(persona={"prompt_fp": NEW_PROMPT})
    before = len(await entries())
    waiting = await awaiting()
    check("what runs now is awaiting acceptance as soon as it differs", [(w["use_key"], w["kind"], w["now_value"]) for w in waiting],
          [("persona", "prompt", NEW_PROMPT)])
    check("  not yet met by a call", waiting[0]["detected_at"], None)
    check("reading it wrote nothing", len(await entries()), before)
    await call(s, firm, "persona")
    found = (await entries(origin="detected"))[0]
    check("the next call records it", (found.use_key, found.change_type, found.previous_value, found.new_value, found.changed_by),
          ("persona", "prompt", persona.prompt_fp, NEW_PROMPT, "system"))
    event = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == "ai.change_detected"))).scalars().one()
    check("  on the audit log, by nobody", (event.actor_id, event.detail["after"], event.detail["entry_id"]), (None, NEW_PROMPT, str(found.id)))
    await call(s, firm, "persona")
    check("  once", len(await entries(origin="detected")), 1)
    check("it is shown as detected", (await awaiting())[0]["detection_id"], str(found.id))
    check("the other firm's log is its own", (await ex(p.zed, f.other).execute("read_ai_register", {}))["changes"], [])

    print("\n=== Compliance accepts, with a reason ===")
    check("the tool pauses for a Confirm card", TOOLS["accept_ai_change"].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
    check("only compliance holds it", TOOLS["accept_ai_change"].roles_required, {R.COMPLIANCE})
    accept = {"use": "persona", "kind": "prompt", "reason": "Reviewed the new wording against the note of 17 December."}
    await refused("an administrator accepts nothing", ex(p.ada).preview_change("accept_ai_change", accept), "compliance's to accept")
    await refused("  nor at Confirm", ex(p.ada).execute("accept_ai_change", accept), "compliance's to accept")
    await refused("an adviser accepts nothing", ex(p.sunita).preview_change("accept_ai_change", accept), "compliance's to accept")
    await refused("no reason, no acceptance", ex(p.meera).preview_change("accept_ai_change", {**accept, "reason": ""}), "reason")
    await refused("what changed is one of three", ex(p.meera).preview_change("accept_ai_change", {**accept, "kind": "weights"}), "prompt, tools or model")
    await refused("nothing awaiting, nothing to accept", ex(p.meera).preview_change("accept_ai_change", {**accept, "use": "skill"}), "awaiting acceptance")
    await refused("another firm has nothing of this to accept", ex(p.zed, f.other).preview_change("accept_ai_change", accept), "awaiting acceptance")
    shown = await card(p.meera, "accept_ai_change", accept)
    check("the card names the use, what changed and both fingerprints",
          (shown["AI use"], shown["Changed"], shown["Accepted before"], shown["Runs now"]),
          ("Persona talking points", "Instructions", persona.prompt_fp[:12], NEW_PROMPT[:12]))
    check("  and that it changes nothing that runs", shown["Changes what runs"], "No")
    earlier = frozen(await entries())
    check("the card wrote nothing", len(earlier), 3)
    out = await run(p.meera, "accept_ai_change", accept)
    check("nothing is awaiting afterwards", out["awaiting_acceptance"], [])
    done = (await entries(origin="accepted"))[0]
    check("the acceptance is its own entry, answering the detection",
          (done.previous_value, done.new_value, done.changed_by, done.reason, done.answers_id, done.actor_user_id),
          (persona.prompt_fp, NEW_PROMPT, p.meera.email, accept["reason"], found.id, p.meera.id))
    check("every earlier entry is as it was", frozen(await entries())[:3], earlier)
    event = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == "ai.change_accepted"))).scalars().one()
    check("it is on the audit log with its reason", (event.actor_id, event.detail["reason"]), (p.meera.id, accept["reason"]))
    await refused("it is accepted once", ex(p.meera).preview_change("accept_ai_change", accept), "awaiting acceptance")
    await call(s, firm, "persona")
    check("a call after acceptance adds nothing", len(await entries()), 4)

    print("\n=== A high tier holds an acceptance to its evaluation ===")
    await run(p.meera, "set_ai_use", {"use": "persona", "risk_tier": "high", "reason": "It reads the news about named people."})
    rewrite(persona={"prompt_fp": NEWER_PROMPT})
    await call(s, firm, "persona")
    check("the change is running when it is detected: detecting is not stopping", len(await entries(origin="detected")), 2)
    await refused("no evaluation of what now runs, no acceptance", ex(p.meera).preview_change("accept_ai_change", accept),
                  "no standing pass", "Persona talking points")
    passing = {"uses": "persona", "document": "Persona evaluation, 18 December", "no_figure_without_read": "pass", "no_rule_without_source": "pass"}
    await run(p.meera, "record_ai_evaluation", {**passing, "no_rule_without_source": "fail"})
    await refused("a failed one holds it", ex(p.meera).preview_change("accept_ai_change", accept), "reads failed")
    await run(p.meera, "record_ai_evaluation", passing)
    await refused("the person who recorded the pass does not accept on it", ex(p.meera).preview_change("accept_ai_change", accept), "recorded by you")
    shown = await card(p.neha, "accept_ai_change", accept)
    check("a second person in compliance may, and the card names the evaluation", "Meera Nair" in shown["Evaluations relied on"], True)
    await run(p.neha, "accept_ai_change", accept)
    done = (await entries(origin="accepted"))[-1]
    check("the acceptance names the evaluation it rested on", (done.new_value, len(done.evaluation_ids)), (NEWER_PROMPT, 1))
    rewrite(persona={"prompt_fp": NEWER_PROMPT})      # keep what was accepted in place for the rest

    print("\n=== A model is changed by an administrator, with a reason ===")
    await refused("a model does not move without a reason", platform_admin.update_firm(s, firm, p.ada, model_config={"narrative": "narrative-2"}),
                  "why the model is changing")
    await refused("  nor from the page", admin.update_firm(admin.FirmUpdate(model_config_json={"narrative": "narrative-2"}), user=p.ada, firm=firm, db=s),
                  "why the model is changing")
    check("a save that moves no model needs none", (await platform_admin.update_firm(
        s, firm, p.ada, model_config={"narrative": TASK_DEFAULTS["narrative"]})).section, "firm")
    await run(p.ada, "set_model_routing", {"task": "narrative", "model": "narrative-2", "reason": "Cheaper for letters."})
    moved = (await entries(origin="routing"))[0]
    check("the change is on the log with who and why", (moved.use_key, moved.previous_value, moved.new_value, moved.changed_by, moved.reason),
          ("task:narrative", TASK_DEFAULTS["narrative"], "narrative-2", p.ada.email, "Cheaper for letters."))
    check("a model an administrator changed is not awaiting acceptance", await awaiting(), [])

    print("\n=== A model that moved without anyone changing it ===")
    firm.model_config_json = {**firm.model_config_json, "classify": "classify-moved"}      # as a new platform default would
    await s.commit()
    ai_changes._IN_STEP.clear()
    check("it is awaiting acceptance for its task", [(w["use_key"], w["kind"], w["accepted"], w["now"]) for w in await awaiting()],
          [("task:classify", "model", classify, "classify-moved")])
    await call(s, firm, "persona")
    check("the next call records it as detected", [(e.use_key, e.new_value) for e in await entries(origin="detected")][-1], ("task:classify", "classify-moved"))
    await refused("persona is high tier, so its new model needs a pass", ex(p.neha).preview_change(
        "accept_ai_change", {"use": "classify", "kind": "model", "reason": "Noted"}), "no standing pass", "classify-moved")
    await run(p.meera, "record_ai_evaluation", {**passing, "model": "classify-moved"})
    await run(p.neha, "accept_ai_change", {"use": "classify", "kind": "model", "reason": "Evaluated on the new default."})
    check("accepted, nothing awaits", await awaiting(), [])

    print("\n=== The conversation is watched like every other use ===")
    t = Thread(firm_id=firm.id, kind=ThreadKind.ASK_ASTRA, created_by_user_id=p.sunita.id, title="t")
    s.add(t)
    await s.commit()
    [e async for e in Gateway(s, p.sunita.id, p.sunita.role, firm.id).send_message(t.id, "Hello")]
    seen = {(e.use_key, e.change_type) for e in await entries(origin="first_seen")}
    check("its instructions, tools and model are first seen at its first reply",
          {("conversation", "prompt"), ("conversation", "tool_definition"), ("task:advice", "model")} <= seen, True)
    rewrite(conversation={"tools_fp": "c" * 64}, persona={"prompt_fp": NEWER_PROMPT})
    check("a tool catalogue that changed is awaiting acceptance", [(w["use_key"], w["kind"]) for w in await awaiting()],
          [("conversation", "tool_definition")])
    await run(p.meera, "accept_ai_change", {"use": "conversation", "kind": "tools", "reason": "Five register tools added in this release."})
    check("accepted without a call having met it, so it answers no detection", (await entries(origin="accepted"))[-1].answers_id, None)

    print("\n=== Added and never edited ===")
    log = (await ex(p.meera).execute("read_ai_register", {}))["changes"]
    check("the log reads newest first", log[0]["origin"], "accepted")
    check("a fingerprint is shown short", len(log[0]["after"]), 12)
    check("a typed entry from the old route is kept apart from change control",
          (await admin_typed(s, firm, p), [w for w in await awaiting()]), ("typed", []))
    await s.commit()


async def admin_typed(s, firm, p) -> str:
    from app.api import ai_governance as routes

    await routes.create_change(routes.ChangeIn(change_type="prompt", description="Hand note", new_value="x"), user=p.ada, firm=firm, db=s)
    from app.aurea_core import ai_changes as ac

    return (await ac.log(s, firm, limit=1))[0]["origin"]


if __name__ == "__main__":
    sys.exit(suite(main))
