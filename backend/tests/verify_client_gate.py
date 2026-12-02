"""Nothing reaches a client unread or ungated (B-498).

    python -m tests.verify_client_gate

Against a throwaway SQLite database holding the India demonstration firm, with the model scripted or refused. Checks that:

  - only the household's recorded adviser or a paraplanner approves a Client Care message; operations, an administrator,
    another adviser and compliance do not, and compliance may still stop or withdraw one;
  - the rationale is never sent: a model writes the message apart from it, and with no model there is none, nothing can
    be approved without words and nothing is sent;
  - the Confirm card and the page show the exact words, and those are the words sent, once; words that changed since they
    were shown are not sent;
  - nothing is sent or published without a person at any autonomy tier;
  - a message passes one gate on every route: a promise, a tipping-off, a promotional text with no approval and a named
    product's document, in the page's reply as in the conversation and client care;
  - a withdrawn message is kept, and the client no longer reads it;
  - with no model or no research a report has no house view, and says so; a report carrying the old invented view or a
    promise of return cannot be published;
  - the backfill lists what went out from before and closes only undecided proposals; it rewrites and deletes nothing.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  — registers every table on Base.metadata
from app.api import canvas, engage, studio
from app.atlas import runtime, streaming
from app.atlas.base import AgentContext, Subject
from app.atlas.registry import get_agent
from app.aurea_core import ad_approval, advisers, client_outreach, client_view, messages, report_release, reports
from app.core import agent_runs, decision_rights
from app.core.db import Base, utcnow
from app.core.tools import TOOLS, tools_for_role
from app.llm import gateway as gw_mod
from app.llm import service as llm_mod
from app.llm.base import LLMResult
from app.llm.embeddings import embedding_service
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.gateway import Gateway
from app.models.aml_monitoring import AmlInvestigation
from app.models.client_experience import Message
from app.models.engagement import ClientReport
from app.models.enums import (AgentKey, AgentRunStatus, HumanAction, MessageAuthor, RecommendationStatus, ReportStatus,
                              UserRole)
from app.models.governance import AgentRun, LedgerEntry, Recommendation
from app.models.graph import Household, Person, RelationshipEdge
from app.models.portfolio import Instrument
from app.models.identity import User
from app.models.india_rem_e import AdCitation
from app.models.knowledge import ResearchDocument
from app.models.product_distribution import ProductTargetMarket
from app.models.tenant import AgentConfig, Firm
from app.models.thread import PendingAction, Thread, ThreadKind
from seed import client_text_backfill, india_demo

embedding_service._tried = True     # no model is downloaded: research is matched on its words

PASS, FAIL = [], []
R = UserRole
CARE, REPORTING = AgentKey.CLIENT_CARE, AgentKey.RESEARCH_REPORTING
WORDS = "Markets have moved sharply. Your plan was built for days like this, and I would be glad to talk it through."
VIEW = "The research team's published view is to stay close to the long-term mix."
OLD_VIEW = ("Your portfolio remains positioned in line with Demo's house view — a neutral stance with a quality tilt. We "
            "continue to monitor concentration and tax efficiency, and rebalance back to target when an asset class drifts "
            "beyond its tolerance band. Commentary is grounded in the firm's own research.")


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(f"{label}: got {got!r}, want {want!r}")
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


class Model:
    """The live model: scripted words, or refused as it is when no call is accepted."""
    refused = False
    words = WORDS
    asked: list[str] = []

    async def complete(self, *, system, messages, **_kw):
        if Model.refused:
            raise RuntimeError("the model refused the call")
        prompt = messages[0].content
        Model.asked.append(system + "\n" + prompt)
        text = VIEW if "positioning & house view" in prompt else Model.words
        return LLMResult(text=text, model="scripted", provider="test", is_fallback=False)


llm_mod.get_provider = lambda _name: Model()


def script(*rounds):
    it = iter(rounds)

    async def stream(**_kw):
        for ev in next(it):
            yield ev
    return stream


def tool_round(tool: str, inputs: dict):
    return [{"type": "done", "tool_uses": [{"id": "t1", "name": tool, "input": inputs}],
             "content_blocks": [{"type": "tool_use", "id": "t1", "name": tool, "input": inputs}]}]


def say(text: str):
    return [{"type": "text", "text": text}, {"type": "done", "tool_uses": [], "content_blocks": []}]


def rights() -> None:
    print("\n=== who may decide a message to a client ===")
    care = CARE.value
    for decision, want in (("approve", {R.ADVISER, R.PARAPLANNER}), ("modify", {R.ADVISER, R.PARAPLANNER}),
                           ("dismiss", {R.ADVISER, R.PARAPLANNER, R.COMPLIANCE}),
                           ("rollback", {R.ADVISER, R.PARAPLANNER, R.COMPLIANCE})):
        check(f"may {decision} client care", set(decision_rights.roles_for(care, decision)), want)
    check("the approvers are the people who may write to a client", set(decision_rights.roles_for(care, "approve")), set(messages.WRITERS))
    check("compliance is not chased for a draft", decision_rights.queue_action(R.COMPLIANCE, care), None)
    check("an adviser and a paraplanner are", [decision_rights.queue_action(r, care) for r in (R.ADVISER, R.PARAPLANNER)], ["decide", "decide"])
    check("a run stops at a proposal", agent_runs.forced_to_proposal(care), True)
    check("it never acts on its own at Tier 3", agent_runs.acts_on_its_own(care, "tier_3"), False)
    for key in (CARE, REPORTING, AgentKey.PLAN_SUMMARY):
        check(f"{key.value} is held for a person on a schedule too", get_agent(key).always_proposes, True)
    check("a client holds no decide tool", "decide_recommendation" in tools_for_role(R.CLIENT), False)
    check("the tool takes the person's words", {"message", "ad_approval_id"} <= {i.name for i in TOOLS["decide_recommendation"].inputs}, True)


async def behaviour() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c))
    Session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with Session() as s:
            firm = await india_demo.build(s)
            firm.llm_config = {"anthropic_api_key": "a-key-for-this-test"}
            await s.commit()
            users = {u.role: u for u in (await s.execute(select(User).where(User.firm_id == firm.id))).scalars().all()}
            homes = {h.name: h for h in (await s.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
            sharma = homes["The Sharma Family"]
            adviser = await advisers.adviser_of(s, firm.id, sharma.id)
            compliance, ops = users[R.COMPLIANCE], users[R.OPERATIONS]

            def user(name, role, **kw):
                u = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{uuid.uuid4().hex}@x.test", full_name=name,
                         hashed_password="x", role=role, is_active=True, **kw)
                s.add(u)
                return u
            other, para, admin = user("Other Adviser", R.ADVISER), user("Pat Paraplanner", R.PARAPLANNER), user("Ad Min", R.ADMIN)
            member = (await s.execute(select(Person).where(Person.household_id == sharma.id).order_by(Person.full_name))).scalars().first()
            client = user("A Sharma", R.CLIENT, person_id=member.id)
            for p in (await s.execute(select(Person).where(Person.household_id == sharma.id))).scalars().all():
                p.is_next_gen = p.id == member.id
            member.profile = {**(member.profile or {}), "life_stage": "pre-retirement"}
            await s.commit()

            def ex(who=adviser):
                return ToolExecutors(s, who.id, who.role, firm.id)

            async def messages_of(home=sharma):
                return (await s.execute(select(func.count()).select_from(Message).where(Message.household_id == home.id))).scalar_one()

            async def refused(label, call, says=None):
                try:
                    await call
                    check(label, "allowed", "refused")
                except (ExecutorError, runtime.pre_advice.PreAdviceError) as exc:
                    check(label, "refused", "refused")
                    if says:
                        check(f"  and says so: {says}", says in str(exc), True)

            async def route_refuses(label, call, status, says=None):
                try:
                    await call
                    check(label, "allowed", status)
                except HTTPException as exc:
                    check(label, exc.status_code, status)
                    if says:
                        check(f"  and says so: {says}", says in str(exc.detail), True)

            async def care(home=sharma, trigger="manual"):
                run = await runtime.run_agent(s, firm=firm, agent_key=CARE, subject=Subject("household", home.id, home.name), trigger=trigger)
                await s.commit()
                ids = (run.context or {}).get("refreshed", [])
                rows = (await s.execute(select(Recommendation).where(
                    Recommendation.agent_key == CARE.value, Recommendation.subject_id == home.id,
                    Recommendation.status == RecommendationStatus.PROPOSED))).scalars().all()
                assert ids is not None
                return {r.payload["signal"]: r for r in rows}

            async def decide(rec, who, action=HumanAction.APPROVE, **kw):
                return await runtime.decide(s, firm=firm, recommendation=rec, action=action, actor_id=who.id,
                                            actor_label=f"{who.full_name} ({who.role})", **kw)

            async def status_of(rec):
                await s.refresh(rec)
                return str(rec.status)

            # ── no model ───────────────────────────────────────────────────────────
            print("\n=== with no model there is no message ===")
            Model.refused = True
            drafts = await care()
            check("three signals are drafted", sorted(drafts), ["heir_engagement", "milestone", "volatility"])
            vol, heir = drafts["volatility"], drafts["heir_engagement"]
            check("none carries a message", [client_outreach.words(r.payload) for r in drafts.values()], [None] * len(drafts))
            check("each says why", all(r.payload["message_note"] == client_outreach.NO_MODEL for r in drafts.values()), True)
            check("  in the proposal's own line", all("No message is drafted" in r.summary for r in drafts.values()), True)
            before = await messages_of()
            await refused("the recorded adviser cannot approve a draft with no message", decide(heir, adviser), "No message is drafted")
            await refused("  nor from the conversation's card", ex().preview_change("decide_recommendation", {"recommendation_id": str(heir.id), "action": "approve"}), "No message is drafted")
            await refused("  nor at execution", ex().execute("decide_recommendation", {"recommendation_id": str(heir.id), "action": "approve"}), "No message is drafted")
            await route_refuses("  nor from the page", studio.decide_recommendation(heir.id, studio.DecisionIn(action=HumanAction.APPROVE), user=adviser, firm=firm, db=s), 409, "No message is drafted")
            check("the approval is not spent and nothing is sent", (await status_of(heir), await messages_of()), ("proposed", before))
            listed = await ex().execute("read_recommendations", {"subject": "heir"})
            row = next(r for r in listed["recommendations"] if r["id"] == str(heir.id))
            check("the read says no message is drafted, beside the rationale", (row["message_to_client"], bool(row.get("rationale"))), (None, True))

            # ── the model writes, apart from the rationale ─────────────────────────
            print("\n=== the message is written apart from the rationale ===")
            Model.refused, Model.asked = False, []
            drafts = await care()
            vol, heir, mile = drafts["volatility"], drafts["heir_engagement"], drafts["milestone"]
            check("each carries the model's words", {client_outreach.words(r.payload) for r in drafts.values()}, {WORDS})
            check("  which are not the rationale", any(r.rationale == WORDS for r in drafts.values()), False)
            check("the model was told it is writing to the client", all("reads it exactly as you write it" in a for a in Model.asked), True)
            check("  and was never handed the staff note on keeping an heir", any("leave a parent" in a for a in Model.asked), False)

            print("\n=== who may approve ===")
            for who, label in ((ops, "operations"), (admin, "an administrator"), (compliance, "compliance"), (other, "another adviser")):
                await refused(f"{label} cannot approve", decide(vol, who))
            await refused("  the conversation refuses operations too", ex(ops).preview_change("decide_recommendation", {"recommendation_id": str(vol.id), "action": "approve"}), "adviser or a paraplanner")
            await refused("  and names the recorded adviser to another", ex(other).preview_change("decide_recommendation", {"recommendation_id": str(vol.id), "action": "approve"}), adviser.full_name)
            await route_refuses("the page refuses operations", studio.decide_recommendation(vol.id, studio.DecisionIn(action=HumanAction.APPROVE, seen_words=WORDS), user=ops, firm=firm, db=s), 403)
            await route_refuses("  and another adviser", studio.decide_recommendation(vol.id, studio.DecisionIn(action=HumanAction.APPROVE, seen_words=WORDS), user=other, firm=firm, db=s), 409, adviser.full_name)
            check("nothing was decided or sent", (await status_of(vol), await messages_of()), ("proposed", before))
            nobody = Household(id=uuid.uuid4(), firm_id=firm.id, name="Unassigned Household")
            s.add(nobody)
            await s.commit()
            alone = (await care(nobody))["volatility"]
            await refused("a household with no adviser: nothing goes out, whoever approves", decide(alone, para), "unassigned")

            print("\n=== the card shows the words, and those are sent ===")

            async def ask(inputs, who=adviser):
                t = Thread(firm_id=firm.id, kind=ThreadKind.ASK_ASTRA, created_by_user_id=who.id, title="t")
                s.add(t)
                await s.commit()
                gw_mod.llm_service.stream = script(tool_round("decide_recommendation", inputs), say("Not offered."))
                events = [e async for e in Gateway(s, who.id, who.role, firm.id).send_message(t.id, "please")]
                return t, next((e for e in events if e["type"] == "pending_action"), None)

            async def settle(t, confirm, who=adviser):
                pending = (await s.execute(select(PendingAction).where(PendingAction.thread_id == t.id))).scalars().first()
                gw_mod.llm_service.stream = script(say("Done."))
                return await Gateway(s, who.id, who.role, firm.id).confirm_pending_action(pending.id, confirm)

            def rows(ev):
                return {r["label"]: r["value"] for r in ev["preview"]["rows"]}

            approve = {"recommendation_id": str(vol.id), "action": "approve"}
            t1, ev = await ask(approve)
            shown = rows(ev)
            check("the card names who, from whom and the exact words", (shown["To"], shown["From"], shown[client_outreach.CARD_LABEL]), (sharma.name, adviser.full_name, WORDS))
            check("  and says approving sends it", "sent now" in shown["Decision"], True)
            check("  without the staff note", vol.rationale in " ".join(shown.values()), False)
            await settle(t1, False)
            check("Not now sends nothing", (await messages_of(), await status_of(vol)), (before, "proposed"))

            t2, ev = await ask(approve)
            vol.payload = {**vol.payload, "message": "Different words, drafted again by a later run."}
            await s.commit()
            try:
                await settle(t2, True)
                check("words that changed since the card are not sent", "sent", "refused")
            except Exception as exc:
                check("words that changed since the card are not sent", "not the ones you were shown" in str(exc), True)
            for row in (firm, adviser, compliance, ops, other, para, admin, client, sharma, nobody, member, heir, mile):
                await s.refresh(row)        # the failed change was rolled back, which expires what the session held
            vol = await s.get(Recommendation, uuid.UUID(approve["recommendation_id"]), populate_existing=True)
            check("  and the proposal waits", (str(vol.status), await messages_of()), ("proposed", before))
            vol.payload = {**vol.payload, "message": WORDS}
            await s.commit()

            t3, ev = await ask(approve)
            done = await settle(t3, True)
            sent = (await s.execute(select(Message).where(Message.source_recommendation_id == vol.id))).scalars().all()
            check("confirming sends one", len(sent), 1)
            check("  the words on the card, exactly", sent[0].body, rows(ev)[client_outreach.CARD_LABEL])
            check("  in the approver's name", (sent[0].author_name, str(sent[0].author_role)), (adviser.full_name, "adviser"))
            check("  and says it went", "Sent to" in done["result"]["message"], True)
            check("the proposal is executed", await status_of(vol), "executed")
            try:
                await settle(t3, True)
                check("a second confirm is refused", "sent", "refused")
            except Exception:
                check("a second confirm is refused", "refused", "refused")
            check("the client reads it", [m["body"] for m in await canvas.get_messages(None, user=client, firm=firm, db=s)].count(WORDS), 1)
            await s.commit()

            print("\n=== a person's own words ===")
            mine = "Shall we meet on Thursday to talk about your retirement plans?"
            await refused("approve takes no other words", ex(para).preview_change("decide_recommendation", {"recommendation_id": str(mile.id), "action": "approve", "message": mine}), "use action modify")
            await refused("modify needs words", ex(para).preview_change("decide_recommendation", {"recommendation_id": str(mile.id), "action": "modify"}), "needs the words")
            t4, ev = await ask({"recommendation_id": str(mile.id), "action": "modify", "message": mine}, who=para)
            check("a paraplanner's card shows their words in their name", (rows(ev)["From"], rows(ev)[client_outreach.CARD_LABEL]), (para.full_name, mine))
            await settle(t4, True, who=para)
            m = (await s.execute(select(Message).where(Message.source_recommendation_id == mile.id))).scalars().one()
            check("and those are sent, in their name", (m.body, m.author_name), (mine, para.full_name))
            check("recorded as modified or executed with the words kept", (mile.modified_payload or {}).get("message") if await status_of(mile) else None, mine)

            print("\n=== the page: approve what was seen ===")
            heir = await s.get(Recommendation, heir.id, populate_existing=True)
            at = await messages_of()
            await route_refuses("approving without the words shown", studio.decide_recommendation(heir.id, studio.DecisionIn(action=HumanAction.APPROVE), user=adviser, firm=firm, db=s), 409, "seen_words")
            await route_refuses("  or with other words", studio.decide_recommendation(heir.id, studio.DecisionIn(action=HumanAction.APPROVE, seen_words="Something else"), user=adviser, firm=firm, db=s), 409, "not the ones you were shown")
            check("  sends nothing", await messages_of(), at)
            page_words = "We would love to include the next generation, when it suits you."
            await studio.decide_recommendation(heir.id, studio.DecisionIn(action=HumanAction.MODIFY, modified_payload={"message": page_words, "signal": "x"}), user=adviser, firm=firm, db=s)
            await s.commit()
            hm = (await s.execute(select(Message).where(Message.source_recommendation_id == heir.id))).scalars().one()
            check("an edit on the page sends the edited words", hm.body, page_words)
            check("  and keeps the proposal's own fields", (await s.get(Recommendation, heir.id, populate_existing=True)).modified_payload["signal"], "heir_engagement")

            print("\n=== the one gate, on every route ===")
            Model.words = "These funds give guaranteed returns. Shall we talk?"
            gated = (await care(trigger="manual"))["volatility"]
            at = await messages_of()
            await refused("client care: a promise of return is refused", decide(gated, adviser), "promises a return")
            In = canvas.MessageIn

            async def reply(body, **kw):
                return await canvas.post_message(In(body=body, household_id=sharma.id, **kw), user=adviser, firm=firm, db=s)
            await route_refuses("a page reply: the same", reply(Model.words), 400, "promises a return")
            await refused("the conversation's tool: the same", ex().preview_change("send_client_message", {"household_id": str(sharma.id), "body": Model.words}), "promises a return")
            promo = "We are the best advisers in the city. Act now."
            gated.payload = {**gated.payload, "message": promo}
            await s.commit()
            await refused("client care: a promotional message with no approval is refused", decide(gated, adviser), "No approval is cited")
            await route_refuses("a promotional page reply with no approval is refused", reply(promo), 400, "No approval is cited")
            await route_refuses("  and one the person marks promotional", reply("Join our evening on retirement.", promotional=True), 400, "No approval is cited")
            check("nothing went", await messages_of(), at)
            sub = await ad_approval.submit(s, firm, adviser, title="Invitation", channel="email", text=promo)
            sid = sub["submissions"][0]["id"]
            await ad_approval.decide(s, firm, compliance, submission_id=sid, decision="approved", reason="Checked as worded")
            aid = next(x for x in (await ad_approval.overview(s, firm))["submissions"] if x["id"] == sid)["approval_id"]
            cites = (await s.execute(select(func.count()).select_from(AdCitation))).scalar_one()
            ok = await reply(promo, ad_approval_id=aid)
            check("with the approval of exactly those words a page reply goes", ok["body"], promo)
            t5, ev = await ask({"recommendation_id": str(gated.id), "action": "modify", "ad_approval_id": aid})
            check("a client-care card shows the approval behind the words", ("Advertisement approval" in rows(ev), rows(ev)[client_outreach.CARD_LABEL]), (True, promo))
            await settle(t5, True)
            check("and it goes, with both citations kept", (await s.execute(select(func.count()).select_from(AdCitation))).scalar_one(), cites + 2)
            s.add(AmlInvestigation(firm_id=firm.id, household_id=sharma.id, detected_on=utcnow().date(), status="open", steps=[], opened_by="c"))
            Model.words = "We are monitoring your account closely and would like to talk."
            await s.commit()
            tip = (await care(trigger="manual"))["heir_engagement"]
            await refused("client care never tells a client they are looked at", decide(tip, adviser), "cannot be sent as written")
            await route_refuses("  nor a page reply", reply(Model.words), 400, "cannot be sent as written")
            await s.execute(AmlInvestigation.__table__.delete())
            inst = (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id).order_by(Instrument.symbol))).scalars().first()
            s.add(ProductTargetMarket(firm_id=firm.id, instrument_id=inst.id, version=99, conflict="own_product",
                                      disclosure="This firm earns from this product.", document="Factsheet on file",
                                      as_of=utcnow().date(), recorded_by="r", recorded_by_role="research_cio"))
            await s.commit()
            named = f"Shall we talk about {inst.name}?"
            composed = (await reply(named))["body"]
            check("a page reply naming a product carries its document and disclosure", ("Factsheet on file" in composed, "This firm earns from this product." in composed), (True, True))
            Model.words = named
            prod = (await care(trigger="manual"))["milestone"]
            check("a draft naming one carries them on the proposal, so they are seen", client_outreach.words(prod.payload), composed)
            prod.payload = {**prod.payload, "message": named}
            await s.commit()
            await refused("words that would grow after being seen are not sent", decide(prod, adviser), "Change the message to exactly")
            card = {r["label"]: r["value"] for r in (await ex().preview_change("decide_recommendation", {"recommendation_id": str(prod.id), "action": "modify", "message": named}))["rows"]}
            check("a change composes them onto the card", card[client_outreach.CARD_LABEL], composed)
            nba = Recommendation(id=uuid.uuid4(), firm_id=firm.id, run_id=prod.run_id, agent_key=AgentKey.NEXT_BEST_ACTION.value, tier="tier_1",
                                 status=RecommendationStatus.PROPOSED, title="Idle cash", summary="s", rationale="r", confidence=0.8, priority=3,
                                 subject_type="household", subject_id=sharma.id, subject_label=sharma.name, payload={}, evidence={}, citations=[])
            s.add(nba)
            await s.commit()
            await refused("a message is given only with a proposal that sends", ex().preview_change("decide_recommendation", {
                "recommendation_id": str(nba.id), "action": "approve", "message": "Hello"}), "client-care")

            print("\n=== compliance may stop and withdraw ===")
            stopped = await decide(prod, compliance, HumanAction.DISMISS)
            check("compliance dismisses", str(stopped.status), "dismissed")
            await s.commit()
            kept = await messages_of()
            unread_before = (await client_view.home(s, sharma.id, firm=firm))["unread_messages"]
            await studio.rollback_recommendation(vol.id, None, user=compliance, firm=firm, db=s)
            await s.commit()
            gone = (await s.execute(select(Message).where(Message.source_recommendation_id == vol.id).execution_options(populate_existing=True))).scalars().one()
            check("a rollback keeps the message", (await messages_of(), gone.body), (kept, WORDS))
            check("  marked with who withdrew it", (gone.withdrawn_at is not None, compliance.full_name in gone.withdrawn_by), (True, True))
            check("  the client's thread leaves it out", WORDS in [x["body"] for x in await canvas.get_messages(None, user=client, firm=firm, db=s)], False)
            check("  the adviser's page shows it, marked", [bool(x.get("withdrawn_at")) for x in (await engage.message_thread(sharma.id, user=adviser, firm=firm, db=s))["messages"] if x["body"] == WORDS], [True])
            check("  the conversation's read too", [bool(x.get("withdrawn_at")) for x in (await ex().execute("read_messages", {"household_id": str(sharma.id), "limit": 50}))["messages"] if x["body"] == WORDS], [True])
            check("  and a message the client had read adds no unread", (await client_view.home(s, sharma.id, firm=firm))["unread_messages"] <= unread_before, True)
            ledger = (await s.execute(select(LedgerEntry).where(LedgerEntry.event_type == "rollback", LedgerEntry.recommendation_id == vol.id))).scalars().one()
            check("  the ledger says what happened", ledger.content["result"]["reversed"], True)
            again = await client_outreach.withdraw(s, firm.id, gone.id, by="someone")
            check("withdrawing twice changes nothing", again["reversed"], False)
            await s.commit()

            print("\n=== no tier sends without a person ===")
            for key in (CARE, REPORTING):
                cfg = (await s.execute(select(AgentConfig).where(AgentConfig.firm_id == firm.id, AgentConfig.agent_key == key))).scalar_one_or_none()
                if cfg is None:
                    s.add(AgentConfig(firm_id=firm.id, agent_key=key, enabled=True, default_tier="tier_3"))
                else:
                    cfg.default_tier, cfg.enabled, cfg.paused = "tier_3", True, False
            firm_settings, firm.settings = firm.settings, {k: v for k, v in (firm.settings or {}).items() if k != "licences"}
            Model.words = WORDS
            await s.commit()
            from app.provenance import policy

            check("the tier read is Tier 3 (no licence capping it here)", str((await policy.resolve_tier(s, firm.id, CARE, None))[0]), "tier_3")
            at = await messages_of()
            await care(trigger="scheduled_monitor")
            check("a scheduled run at Tier 3 sends nothing", await messages_of(), at)
            events = [e async for e in streaming.stream_run(s, firm=firm, agent_key=CARE, subject=Subject("household", sharma.id, sharma.name))]
            check("nor does a streamed one", (await messages_of(), events[-1]["pending"]), (at, True))
            open_care = (await s.execute(select(Recommendation).where(Recommendation.agent_key == CARE.value, Recommendation.status == "proposed",
                                                                      Recommendation.subject_id == sharma.id))).scalars().first()
            run = await s.get(AgentRun, open_care.run_id)
            ctx = AgentContext(session=s, firm=firm, run=run, tier="tier_3", guardrails={}, config={}, subject=Subject("household", sharma.id, sharma.name))
            direct = await get_agent(CARE).act(ctx, open_care)
            check("and act with nobody having decided sends nothing", (direct["executed"], await messages_of()), (False, at))
            await runtime.run_agent(s, firm=firm, agent_key=REPORTING, subject=Subject("household", sharma.id, sharma.name), trigger="scheduled_monitor")
            await s.commit()
            statuses = {str(r.status) for r in (await s.execute(select(ClientReport).where(ClientReport.household_id == sharma.id, ClientReport.title.like("Portfolio review%")))).scalars().all()}
            check("a scheduled report at Tier 3 is not published", statuses, {"draft"})
            firm.settings = firm_settings
            await s.commit()

            # ── reports ────────────────────────────────────────────────────────────
            print("\n=== a report states no view nobody recorded ===")
            await s.execute(ResearchDocument.__table__.update().where(ResearchDocument.firm_id == firm.id).values(status="draft"))
            await s.commit()

            async def draft():
                await runtime.run_agent(s, firm=firm, agent_key=REPORTING, subject=Subject("household", sharma.id, sharma.name))
                await s.commit()
                rec = (await s.execute(select(Recommendation).where(Recommendation.agent_key == REPORTING.value, Recommendation.status == "proposed",
                                                                    Recommendation.subject_id == sharma.id))).scalars().one()
                report = await s.get(ClientReport, uuid.UUID(rec.payload["report_id"]), populate_existing=True)
                # Invented prices hold it until the household's adviser accepts them (B-513, verify_report_release).
                if (await report_release.price_check(s, firm, report))["state"] == "held":
                    theirs = await advisers.adviser_of(s, firm.id, sharma.id)
                    await report_release.accept_prices(s, firm, theirs.role, user_id=theirs.id, by=theirs.full_name,
                                                       report_id=report.id, reason="Demonstration prices, said in the report")
                    await s.commit()
                return rec, report

            def house(report):
                return [x for x in report.sections if x["heading"] == "Positioning & house view"]
            rec, report = await draft()
            check("with no published research there is no section, though a model answers", (house(report), report.data["commentary_omitted"], rec.payload["commentary_omitted"]), ([], "no_research", "no_research"))
            doc = (await s.execute(select(ResearchDocument).where(ResearchDocument.firm_id == firm.id))).scalars().first()
            if doc is None:
                doc = ResearchDocument(firm_id=firm.id, title="Market outlook", body="x", doc_type="house_view")
                s.add(doc)
            doc.status, doc.title, doc.body = "published", "Market outlook", "Market commentary and outlook: positioning and performance."
            await s.flush()
            from app.aurea_core import knowledge

            await knowledge.ingest_document(s, doc)
            await s.commit()
            Model.refused = True
            rec, report = await draft()
            text = reports.client_text(report)
            check("with the model refused there is no section", (house(report), report.data["commentary_omitted"]), ([], "no_model"))
            check("  and no house-view sentence anywhere in what the client would read", [w for w in ("house view —", "quality tilt", "grounded in", "tax efficiency") if w in text], [])
            check("  the proposal says it is left out", ("No positioning and house view" in rec.summary, "grounded" in rec.summary), (True, False))
            Model.refused = False
            rec, report = await draft()
            check("with research and a model the section is the model's", ([x["body"] for x in house(report)], "commentary_omitted" in report.data), ([VIEW], False))

            print("\n=== what may not be published ===")
            good = report.sections
            report.sections = [*good, {"heading": "Outlook", "body": "This plan gives guaranteed returns."}]
            await s.commit()
            check("a promise of return is a refusal", "report promises a return" in (await reports.promotion_refusal(s, firm, report) or ""), True)
            approve = {"recommendation_id": str(rec.id), "action": "approve"}
            await refused("a guaranteed-return report cannot publish: the card", ex().preview_change("decide_recommendation", approve), "promises a return")
            await refused("  nor at execution", ex().execute("decide_recommendation", approve), "promises a return")
            await route_refuses("  nor from the page", studio.decide_recommendation(rec.id, studio.DecisionIn(action=HumanAction.APPROVE), user=adviser, firm=firm, db=s), 409, "promises a return")
            await s.refresh(report)
            check("  the approval is not spent and the draft stays a draft", (await status_of(rec), str(report.status)), ("proposed", "draft"))
            report.sections = [{"heading": "Positioning & house view", "body": OLD_VIEW}]
            await s.commit()
            await refused("a draft carrying the old invented view cannot publish", decide(rec, adviser), "nobody recorded")
            report.sections = good
            await s.commit()
            await decide(rec, adviser)
            await s.commit()
            await s.refresh(report)
            check("a clean report publishes on a person's approval", str(report.status), "client_ready")

            # ── what went out before ───────────────────────────────────────────────
            print("\n=== what reached a client before, listed and never rewritten ===")
            home = Household(id=uuid.uuid4(), firm_id=firm.id, name="Old Household")
            s.add(home)
            await s.flush()
            s.add(RelationshipEdge(firm_id=firm.id, kind="adviser", from_type="user", from_id=adviser.id, to_type="household", to_id=home.id, attributes={}))
            run = AgentRun(firm_id=firm.id, agent_key=CARE.value, status=AgentRunStatus.COMPLETED, tier="tier_1", trigger="test", context={}, started_at=utcnow())
            s.add(run)
            await s.flush()

            def old_rec(agent, title, status, payload, rationale="Heirs frequently leave a parent's adviser."):
                r = Recommendation(id=uuid.uuid4(), firm_id=firm.id, run_id=run.id, agent_key=agent, tier="tier_1", status=status,
                                   title=title, summary="staff summary", rationale=rationale, confidence=0.8, priority=3,
                                   subject_type="household", subject_id=home.id, subject_label=home.name, payload=payload, evidence={}, citations=[])
                s.add(r)
                return r
            went = old_rec(CARE.value, "Old sent", RecommendationStatus.EXECUTED, {"signal": "heir_engagement"})
            waiting = old_rec(CARE.value, "Old waiting", RecommendationStatus.PROPOSED, {"signal": "volatility"})
            await s.flush()
            leaked = Message(firm_id=firm.id, household_id=home.id, author_role=MessageAuthor.ADVISER, author_name=adviser.full_name,
                             body=went.rationale, source_recommendation_id=went.id, read_by_client=True,
                             created_at=datetime(2026, 11, 20, tzinfo=timezone.utc))
            s.add(leaked)

            def old_report(title, status):
                r = ClientReport(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, title=title, period="As at 2026-11-20",
                                 status=status, sections=[{"heading": "Positioning & house view", "body": OLD_VIEW}], data={},
                                 published_at=utcnow() if status == ReportStatus.CLIENT_READY else None)
                s.add(r)
                return r
            published = old_report("Old published", ReportStatus.CLIENT_READY)
            drafted = old_report("Old draft", ReportStatus.DRAFT)
            await s.flush()
            report_wait = old_rec(REPORTING.value, "Old report waiting", RecommendationStatus.PROPOSED, {"report_id": str(drafted.id)}, OLD_VIEW)
            await s.commit()
            went.payload = {**went.payload, "execution_result": {"message_id": str(leaked.id)}}
            await s.commit()

            async def snapshot():
                return ((await s.execute(select(func.count()).select_from(Message))).scalar_one(),
                        (await s.execute(select(func.count()).select_from(LedgerEntry))).scalar_one(),
                        sorted((str(r.id), str(r.status)) for r in (await s.execute(select(Recommendation))).scalars().all()),
                        sorted((str(r.id), str(r.status), reports.client_text(r)) for r in (await s.execute(select(ClientReport))).scalars().all()))
            before_list = await snapshot()
            lines = await client_text_backfill.run(s, firm, expire=False)
            found = await client_outreach.old_text(s, firm.id)
            check("the sent staff text is listed", [(x["household"], x["carries"], x["read_by_client"], x["recommendation_id"]) for x in found["messages"]],
                  [(home.name, "the staff rationale", True, str(went.id))])
            check("  and no message sent after the fix is", any(x["words"] == WORDS for x in found["messages"]), False)
            check("the published report and the draft are listed", sorted((x["title"], x["status"]) for x in found["reports"]), [("Old draft", "draft"), ("Old published", "client_ready")])
            check("the undecided ones are named", sorted(x["recommendation_id"] for x in found["open_proposals"]), sorted([str(waiting.id), str(report_wait.id)]))
            check("the printout names them", all(any(t in line for line in lines) for t in ("Old published", "Old draft", "Old waiting", "the staff rationale")), True)
            check("listing writes nothing", await snapshot(), before_list)
            await client_text_backfill.run(s, firm, expire=True)
            await s.commit()
            after = await snapshot()
            check("--expire closes the two undecided proposals", [await status_of(waiting), await status_of(report_wait)], ["expired", "expired"])
            check("  leaves the decided one", await status_of(went), "executed")
            check("  and rewrites or deletes no message or report", (after[0], after[3]), (before_list[0], before_list[3]))
            await client_text_backfill.run(s, firm, expire=True)
            await s.commit()
            check("a second --expire finds nothing to close", await snapshot(), after)
            await studio.rollback_recommendation(went.id, None, user=adviser, firm=firm, db=s)
            await s.commit()
            await s.refresh(leaked)
            check("a person can withdraw what went out before", (leaked.withdrawn_at is not None, leaked.body), (True, went.rationale))
            real_sessions, client_text_backfill.SessionLocal = client_text_backfill.SessionLocal, Session
            try:
                before_script = await snapshot()
                await s.commit()
                await client_text_backfill.main(False)
                await client_text_backfill.main(True)
                check("the script itself runs, read-only and with --expire", await snapshot(), before_script)
            finally:
                client_text_backfill.SessionLocal = real_sessions
    finally:
        await engine.dispose()


def main() -> int:
    rights()
    asyncio.run(behaviour())
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
