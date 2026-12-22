"""One record per model call (B-602): the model, fingerprints of the instructions and the tool catalogue, on the reply, the
proposal and the ledger; and the conversation held to the firm's model routing, cost cap and token ceiling.

    python -m tests.verify_model_calls

Against a throwaway SQLite database, with the model *client* faked. No network. Every client here is invented.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents._common import narrate
from app.atlas import runtime
from app.atlas.base import BaseAgent, RecommendationDraft, Subject
from app.aurea_core import advice_proof
from app.core.db import Base
from app.core.tools import anthropic_tools_for_role
from app.llm import fingerprint, providers, usage
from app.llm.gateway import CLIENT_PROMPT_TEMPLATE, SYSTEM_PROMPT_TEMPLATE, Gateway
from app.llm.service import COST_CAP_REACHED
from app.models.enums import AgentKey, UserRole
from app.models.governance import LedgerEntry, Recommendation
from app.models.graph import Household, Person
from app.models.identity import User
from app.models.telemetry import LlmUsage
from app.models.tenant import Firm
from app.models.thread import Thread, ThreadKind, ThreadMessage

PASS, FAIL = [], []
APP = Path(__file__).resolve().parents[1] / "app"
KEY = "sk-fake-calls"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f": got {got!r}, want {want!r}"))


# ---- a fake provider client ------------------------------------------------------------------------------------
SENT: list[dict] = []
WAIT = {"first": 0.0, "rest": 0.0}      # how long the faked model takes to its first words, and from there to the end
REPLIES: list = []


class _Stream:
    def __init__(self, text, blocks):
        self.text, self.blocks = text, blocks

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    @property
    def text_stream(self):
        async def gen():
            if self.text:
                await asyncio.sleep(WAIT["first"])
                yield self.text
        return gen()

    async def get_final_message(self):
        await asyncio.sleep(WAIT["rest"])
        return SimpleNamespace(content=[SimpleNamespace(**b) for b in self.blocks], stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=1000, output_tokens=200))


class _Messages:
    def stream(self, **kwargs):
        SENT.append(json.loads(json.dumps(kwargs, default=str)))
        return _Stream(*(REPLIES.pop(0) if REPLIES else say("Noted.")))

    async def create(self, **kwargs):
        SENT.append(json.loads(json.dumps(kwargs, default=str)))
        await asyncio.sleep(WAIT["rest"])
        _, blocks = REPLIES.pop(0) if REPLIES else say("Noted.")
        return SimpleNamespace(content=[SimpleNamespace(**b) for b in blocks], stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=400, output_tokens=100))


providers._anthropic_clients[KEY] = SimpleNamespace(messages=_Messages())


def say(text):
    return text, [{"type": "text", "text": text}]


def call_tool(name, inputs):
    return "", [{"type": "tool_use", "id": f"tu_{len(SENT)}", "name": name, "input": inputs}]


class _Writes(BaseAgent):
    """An agent that asks a model for its words."""
    key, name, lifecycle_stage = AgentKey.MEETING_PREP, "Writes", "serve"

    async def sense(self, ctx):
        return {}

    async def think(self, ctx, sensed):
        words = await narrate(ctx, task="narrative", system="You write one line.", prompt="Write it.", fallback="(none)")
        return [RecommendationDraft(title="A written brief", summary=words, rationale=words, confidence=0.9,
                                    subject=Subject("firm", None, "the book"), payload={}, evidence={"source": "test"})]


class _Counts(_Writes):
    """An agent that calls no model."""
    key = AgentKey.REGULATORY_COUNTDOWN

    async def think(self, ctx, sensed):
        return [RecommendationDraft(title="A counted finding", summary="3 due", rationale="Counted from the register.",
                                    confidence=0.9, subject=Subject("firm", None, "the book"), payload={}, evidence={"source": "test"})]


async def main() -> int:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)

    async with Session() as s:
        firm = Firm(id=uuid.uuid4(), name="Banyan Advisers", slug="banyan", base_currency="INR", jurisdiction="IN",
                    llm_config={"anthropic_api_key": KEY}, settings={}, model_config_json={"advice": "model-routed-for-advice"})
        other = Firm(id=uuid.uuid4(), name="Other", slug="other", base_currency="INR", jurisdiction="IN",
                     llm_config={"anthropic_api_key": KEY}, settings={})
        s.add_all([firm, other])
        await s.flush()

        def user(name, role, f=firm):
            return User(id=uuid.uuid4(), firm_id=f.id, email=f"{uuid.uuid4().hex}@x.test", full_name=name,
                        hashed_password="x", role=role, is_active=True)
        adviser, compliance, client, admin = (user("Sunita Rao", UserRole.ADVISER), user("Meera Nair", UserRole.COMPLIANCE),
                                              user("Lakshmi Iyer", UserRole.CLIENT), user("Ada Admin", UserRole.ADMIN))
        hh = Household(id=uuid.uuid4(), firm_id=firm.id, name="Iyer Family")
        s.add_all([adviser, compliance, client, admin, hh])
        await s.flush()
        s.add(Person(id=uuid.uuid4(), firm_id=firm.id, household_id=hh.id, full_name="Lakshmi Iyer"))
        await s.commit()

        async def thread(u):
            t = Thread(firm_id=u.firm_id, kind=ThreadKind.ASK_ASTRA, created_by_user_id=u.id, title="t")
            s.add(t)
            await s.commit()
            return t

        async def turn(t, text, u):
            return [e async for e in Gateway(s, u.id, u.role, u.firm_id).send_message(t.id, text)]

        async def calls(**where):
            q = select(LlmUsage).order_by(LlmUsage.created_at)
            for k, v in where.items():
                q = q.where(getattr(LlmUsage, k) == v)
            return list((await s.execute(q)).scalars().all())

        async def reply_of(t):
            return (await s.execute(select(ThreadMessage).where(ThreadMessage.thread_id == t.id)
                                    .order_by(ThreadMessage.created_at.desc()))).scalars().first()

        print("\n=== The conversation: one record a round, and the firm's routing ===")
        t = await thread(adviser)
        REPLIES[:] = [call_tool("search_households", {"query": "Iyer"}), say("That household is on file.")]
        asked = "Find the Iyer household, the one with the secret-phrase-zebra."
        await turn(t, asked, adviser)
        rows = await calls(thread_id=t.id)
        check("two rounds, two records", len(rows), 2)
        check("the conversation is routed by the firm's model for advice", {k["model"] for k in SENT}, {"model-routed-for-advice"})
        from app.llm.service import llm_service
        check("a caller's own label for its work is routed as advice, not past the firm's routing",
              llm_service.model_for("client_comms", firm.model_config_json), "model-routed-for-advice")
        check("each record names the use, the surface, the task and the model that answered",
              {(r.agent, r.surface, r.task, r.model, r.provider) for r in rows},
              {("conversation", "conversation", "advice", "model-routed-for-advice", "anthropic")})
        check("the tokens the provider reported", [(r.input_tokens, r.output_tokens) for r in rows], [(1000, 200)] * 2)
        check("who asked", {r.user_id for r in rows}, {adviser.id})
        staff_fp = fingerprint.of(SYSTEM_PROMPT_TEMPLATE)
        check("the instructions' fingerprint is the template's, before the day and the role", {r.prompt_fp for r in rows}, {staff_fp})
        check("the tool catalogue's fingerprint is that role's catalogue as offered",
              {r.tools_fp for r in rows}, {fingerprint.tools(anthropic_tools_for_role(UserRole.ADVISER))})
        check("each round's request has its own fingerprint", len({r.request_fp for r in rows}), 2)
        kept = json.dumps([{c.name: str(getattr(r, c.name)) for c in LlmUsage.__table__.columns} for r in rows])
        check("no word of the question, the reply or a tool result is kept on the record",
              [w for w in ("zebra", "Iyer", "secret", "on file", "search_households") if w.lower() in kept.lower()], [])
        msg = await reply_of(t)
        stamp = msg.model_stamp
        check("the reply carries its calls", (stamp["calls"], stamp["models"], stamp["prompt_fps"], len(stamp["tools_fps"])),
              (2, ["model-routed-for-advice"], [staff_fp], 1))
        check("the reply's id is on each record, and each record's id on the reply",
              ({r.message_id for r in rows}, sorted(stamp["call_ids"])), ({msg.id}, sorted(str(r.id) for r in rows)))
        from app.api.threads import _serialize_message
        fresh = (await s.execute(select(Thread).where(Thread.id == t.id))).scalar_one()
        await s.refresh(msg, ["tool_calls"])
        check("and the thread serves it", _serialize_message(msg, {})["model"]["models"], ["model-routed-for-advice"])
        del fresh

        print("\n=== The same instructions read the same, and a different role's do not ===")
        t2 = await thread(compliance)
        REPLIES[:] = [say("Noted.")]
        await turn(t2, "Hello.", compliance)
        row = (await calls(thread_id=t2.id))[0]
        check("another staff role, the same instructions", row.prompt_fp, staff_fp)
        check("but its own tool catalogue", row.tools_fp == rows[0].tools_fp, False)
        t3 = await thread(client)
        REPLIES[:] = [say("Hello.")]
        await turn(t3, "Hello.", client)
        row = (await calls(thread_id=t3.id))[0]
        check("a client's conversation is its own use with its own instructions",
              (row.agent, row.prompt_fp), ("client_conversation", fingerprint.of(CLIENT_PROMPT_TEMPLATE)))

        print("\n=== The token ceiling and the cost cap ===")
        firm.settings = {"foundation": {"max_tokens_default": 700}}
        await s.commit()
        REPLIES[:] = [say("Noted.")]
        await turn(t2, "Again.", compliance)
        check("the firm's token ceiling is the conversation's too", SENT[-1]["max_tokens"], 700)
        spent = (await usage.summary(s, firm.id))["est_cost"]
        check("the conversation's calls are now in the firm's spend", spent > 0, True)
        firm.settings = {"foundation": {"monthly_cost_cap_usd": spent / 2}}
        await s.commit()
        sent_before = len(SENT)
        t4 = await thread(adviser)
        events = await turn(t4, "What is the Iyer household worth?", adviser)
        check("past the cap no model is called", len(SENT), sent_before)
        check("and the reply says why", "".join(e["text"] for e in events if e["type"] == "token"), COST_CAP_REACHED)
        capped = (await calls(thread_id=t4.id))[0]
        check("the call that was not made is on record as one", (capped.is_fallback, capped.stop_reason, capped.provider),
              (True, "cost_cap", "none"))
        check("its reply names no model", (await reply_of(t4)).model_stamp["models"], [])
        check("another firm is not capped by this one's spend",
              (await usage.gateway_params(s, other, base_max_tokens=100))["force_fallback"], False)
        firm.settings = {}
        await s.commit()

        print("\n=== An agent: the proposal and the ledger say which model wrote for it ===")
        real_get = runtime.get_agent
        try:
            runtime.get_agent = lambda key: _Writes()
            REPLIES[:] = [say("A line a model wrote.")]
            run = await runtime.run_agent(s, firm=firm, agent_key=AgentKey.MEETING_PREP, trigger="manual")
            await s.commit()
            rec = (await s.execute(select(Recommendation).where(Recommendation.run_id == run.id))).scalar_one()
            mine = await calls(run_id=run.id)
            check("the run's call is recorded against the run", [(r.agent, r.surface, r.task) for r in mine],
                  [("meeting_prep", "agent", "narrative")])
            check("the proposal carries it", (rec.model_stamp["calls"], rec.model_stamp["models"], rec.model_stamp["call_ids"]),
                  (1, [mine[0].model], [str(mine[0].id)]))
            entry = (await s.execute(select(LedgerEntry).where(LedgerEntry.recommendation_id == rec.id,
                                                               LedgerEntry.event_type == "recommendation"))).scalar_one()
            check("and so does its ledger entry", entry.content["model_calls"], rec.model_stamp)
            check("the ledger holds fingerprints, not the instructions", "You write one line" in json.dumps(entry.content), False)
            proof = await advice_proof.for_recommendation(s, firm, rec.id)
            check("the advice proof shows it", proof["model_calls"]["models"], [mine[0].model])

            runtime.get_agent = lambda key: _Counts()
            run2 = await runtime.run_agent(s, firm=firm, agent_key=AgentKey.REGULATORY_COUNTDOWN, trigger="manual")
            await s.commit()
            rec2 = (await s.execute(select(Recommendation).where(Recommendation.run_id == run2.id))).scalar_one()
            check("a proposal no model wrote says so: no call", (rec2.model_stamp["calls"], rec2.model_stamp["models"]), (0, []))
        finally:
            runtime.get_agent = real_get
        old = Recommendation(firm_id=firm.id, run_id=run.id, agent_key="meeting_prep", tier="tier_1", status="proposed",
                             title="Before", summary="s")
        s.add(old)
        await s.flush()
        check("one raised before calls were recorded reads not recorded, never no call",
              (await advice_proof.for_recommendation(s, firm, old.id))["model_calls"], None)

        print("\n=== The administrator's connection test ===")
        from app.api import admin as admin_api
        REPLIES[:] = [say("connected")]
        out = await admin_api.test_llm(user=admin, firm=firm, db=s)
        check("it still answers", out["ok"], True)
        check("and is on record as its own use", [(r.surface, r.user_id) for r in await calls(agent="llm_test")],
              [("admin_test", admin.id)])

        print("\n=== How long each call took ===")
        every = await calls()
        check("every call a model answered carries the time to its whole answer",
              [r.agent for r in every if not r.is_fallback and not isinstance(r.latency_ms, int)], [])
        check("a call no model answered has no time, not a nought", (capped.latency_ms, capped.first_token_ms), (None, None))
        check("a call that was not streamed has no first-token time",
              {r.first_token_ms for r in every if r.surface != "conversation"}, {None})
        first_round, second_round = (await calls(thread_id=t.id))[:2]
        check("a streamed round that only asked for a tool streamed no words, so it has none either", first_round.first_token_ms, None)
        check("  but its whole answer is timed", isinstance(first_round.latency_ms, int), True)
        check("a streamed round with words has both", isinstance(second_round.first_token_ms, int), True)
        WAIT.update(first=0.08, rest=0.12)
        t5 = await thread(adviser)
        REPLIES[:] = [say("Here it is.")]
        await turn(t5, "Say something.", adviser)
        timed = (await calls(thread_id=t5.id))[0]
        check("the first token is timed from the request leaving", 60 <= timed.first_token_ms < 2000, True)
        check("the whole answer takes at least as long, and is measured", timed.first_token_ms + 90 <= timed.latency_ms < 4000, True)
        REPLIES[:] = [say("connected")]
        await admin_api.test_llm(user=admin, firm=firm, db=s)
        plain = (await calls(agent="llm_test"))[-1]
        check("a call that is not streamed is timed to its answer alone", (90 <= plain.latency_ms < 4000, plain.first_token_ms), (True, None))
        WAIT.update(first=0.0, rest=0.0)
        old = LlmUsage(firm_id=firm.id, agent="persona", task="classify", model="claude-haiku-4-5", provider="anthropic")
        s.add(old)
        await s.commit()
        SENT.append({})      # the row above stands for a call from before latency was recorded
        check("a call from before reads as not recorded: empty", (old.latency_ms, old.first_token_ms), (None, None))
        from app.aurea_core import ai_register
        shown = {c["id"]: c for c in await ai_register.recent_calls(s, firm, "llm_test")}[str(plain.id)]
        check("the register shows a call's times as its record holds them", (shown["latency_ms"], shown["first_token_ms"]),
              (plain.latency_ms, None))

        print("\n=== No caller can skip the record ===")
        callers = sorted(str(p.relative_to(APP)).replace("\\", "/") for p in APP.rglob("*.py")
                         if re.search(r"llm_service\.(generate|stream)\(", p.read_text(encoding="utf-8")))
        check("only the recorded path and the conversation's gateway call a model", callers, ["llm/gateway.py", "llm/usage.py"])
        n = (await s.execute(select(func.count()).select_from(LlmUsage))).scalar_one()
        check("one record for every request that reached the provider, and one for the call the cap stopped", n, len(SENT) + 1)

    await engine.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
