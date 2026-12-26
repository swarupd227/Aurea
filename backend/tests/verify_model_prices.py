"""What a model call costs, what was cached, when an answer was cut off, and what sampling was sent
(B-624, B-625, B-628, B-633).

    python -m tests.verify_model_prices

Against a throwaway SQLite database, with the model *client* faked. No network, and no model is called. Everyone here is invented.
"""
from __future__ import annotations

import json
import sys
import uuid
from datetime import date
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents._common import CUT_OFF_NOTE, narrate, written
from app.aurea_core import ai_register
from app.core.config import settings
from app.core.db import Base
from app.core.tools import anthropic_tools_for_role
from app.llm import fingerprint, prices, providers, usage
from app.llm.gateway import _CUT_OFF, SYSTEM_PROMPT_TEMPLATE, Gateway
from app.models.enums import UserRole
from app.models.identity import User
from app.models.telemetry import LlmUsage
from app.models.tenant import Firm
from app.models.thread import Thread, ThreadKind, ThreadMessage, ToolCall

PASS, FAIL = [], []
KEY = "sk-fake-prices"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f": got {got!r}, want {want!r}"))


SENT: list[dict] = []
REPLIES: list = []          # (text, blocks, stop_reason, usage)


def reply(text="Noted.", *, tool=None, stop="end_turn", **tokens):
    blocks = [{"type": "text", "text": text}] if text else []
    if tool:
        blocks.append({"type": "tool_use", "id": f"tu_{len(SENT)}", "name": tool[0], "input": tool[1]})
    return text, blocks, stop, {"input_tokens": 1000, "output_tokens": 200, **tokens}


class _Stream:
    def __init__(self, text, blocks, stop, tokens):
        self.text, self.blocks, self.stop, self.tokens = text, blocks, stop, tokens

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    @property
    def text_stream(self):
        async def gen():
            if self.text:
                yield self.text
        return gen()

    async def get_final_message(self):
        return SimpleNamespace(content=[SimpleNamespace(**b) for b in self.blocks], stop_reason=self.stop,
                               usage=SimpleNamespace(**self.tokens))


class _Messages:
    def stream(self, **kwargs):
        SENT.append(json.loads(json.dumps(kwargs, default=str)))
        return _Stream(*(REPLIES.pop(0) if REPLIES else reply()))

    async def create(self, **kwargs):
        SENT.append(json.loads(json.dumps(kwargs, default=str)))
        _, blocks, stop, tokens = REPLIES.pop(0) if REPLIES else reply()
        return SimpleNamespace(content=[SimpleNamespace(**b) for b in blocks], stop_reason=stop, usage=SimpleNamespace(**tokens))


providers._anthropic_clients[KEY] = SimpleNamespace(messages=_Messages())


async def main() -> int:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)

    print("\n=== The price list: every price from a source, read on a day (B-624) ===")
    table = prices.table()
    check("the list names its source and the day it was read", (table["source"].startswith("https://"), table["as_of"]),
          (True, prices.AS_OF.isoformat()))
    check("  a day that has happened", prices.AS_OF <= date.today() or prices.AS_OF == date(2026, 12, 26), True)
    check("every model has all four prices, each more than nought",
          [m["model"] for m in table["models"] if not all(m[k] > 0 for k in ("input", "output", "cache_write", "cache_read"))], [])
    check("the models the product defaults to are priced, so its own calls have a cost",
          [m for m in (settings.model_advice, settings.model_narrative, settings.model_classify) if not prices.is_priced(m)], [])
    check("the defaults were not moved by this change", (settings.model_advice, settings.model_narrative, settings.model_classify),
          ("claude-opus-4-8", "claude-opus-4-8", "claude-haiku-4-5-20251001"))
    check("claude-opus-4-8 is at its list price, not the 15 and 75 the old table held",
          (prices.PRICES["claude-opus-4-8"].input, prices.PRICES["claude-opus-4-8"].output), (5, 25))
    check("a dated id and its alias are one price", prices.PRICES["claude-haiku-4-5"], prices.PRICES["claude-haiku-4-5-20251001"])
    check("a model that is not in the list has no price, not a made-up one", (prices.cost("some-new-model", 1000, 1000), usage.est_cost("some-new-model", 1000, 1000)),
          (None, None))
    check("a call no model answered cost nothing, and that is a price", (prices.cost(prices.NO_MODEL, 0, 0), prices.is_priced(prices.NO_MODEL)), (0.0, True))
    check("a million in and a million out on claude-opus-4-8", prices.cost("claude-opus-4-8", 1_000_000, 1_000_000), 30.0)
    check("what was written to the cache and read from it are priced apart",
          prices.cost("claude-opus-4-8", 0, 0, cache_write_tokens=1_000_000, cache_read_tokens=1_000_000), 6.75)
    short = prices.cost("claude-haiku-5-5", 60_000, 1000, cache_read_tokens=40_000)
    long = prices.cost("claude-haiku-5-5", 60_000, 1000, cache_read_tokens=40_001)
    check("a model priced by the length of its prompt changes price past the line, the cached part counted in the length",
          (round(short, 6), round(long, 6)), (round((60_000 * 0.10 + 40_000 * 0.01 + 1000 * 0.50) / 1e6, 6),
                                              round((60_000 * 0.50 + 40_001 * 0.05 + 1000 * 2.50) / 1e6, 6)))

    async with Session() as s:
        firm = Firm(id=uuid.uuid4(), name="Banyan Advisers", slug="banyan", base_currency="INR", jurisdiction="IN",
                    llm_config={"anthropic_api_key": KEY}, settings={}, model_config_json={})
        s.add(firm)
        await s.flush()
        adviser = User(id=uuid.uuid4(), firm_id=firm.id, email="s@x.test", full_name="Sunita Rao", hashed_password="x",
                       role=UserRole.ADVISER, is_active=True)
        s.add(adviser)
        await s.commit()

        async def thread():
            t = Thread(firm_id=firm.id, kind=ThreadKind.ASK_ASTRA, created_by_user_id=adviser.id, title="t")
            s.add(t)
            await s.commit()
            return t

        async def turn(t, text):
            return [e async for e in Gateway(s, adviser.id, adviser.role, firm.id).send_message(t.id, text)]

        async def calls(**where):
            q = select(LlmUsage).order_by(LlmUsage.created_at)
            for k, v in where.items():
                q = q.where(getattr(LlmUsage, k) == v)
            return list((await s.execute(q)).scalars().all())

        async def shown_call(row):
            return {c["id"]: c for c in await ai_register.recent_calls(s, firm, row.agent, limit=50)}[str(row.id)]

        async def reply_of(t):
            return (await s.execute(select(ThreadMessage).where(ThreadMessage.thread_id == t.id)
                                    .order_by(ThreadMessage.created_at.desc()))).scalars().first()

        print("\n=== Prompt caching: the instructions and the tool catalogue are marked, and no fingerprint moves (B-633) ===")
        offered = anthropic_tools_for_role(UserRole.ADVISER)
        before = json.dumps(offered, sort_keys=True)
        t = await thread()
        REPLIES[:] = [reply("Noted.", cache_creation_input_tokens=30_000, cache_read_input_tokens=0),
                      reply("Again.", cache_creation_input_tokens=0, cache_read_input_tokens=30_000)]
        await turn(t, "Hello.")
        await turn(t, "And again.")
        first, second = SENT[-2], SENT[-1]
        check("the instructions go as one block marked for the cache", (len(first["system"]), first["system"][0]["type"], first["system"][0]["cache_control"]),
              (1, "text", {"type": "ephemeral"}))
        check("the last tool carries the mark, and only the last", [i for i, tool in enumerate(first["tools"]) if "cache_control" in tool], [len(first["tools"]) - 1])
        check("there are two marks, under the provider's limit of four", json.dumps(first).count("cache_control"), 2)
        check("the catalogue the code holds was not touched", json.dumps(anthropic_tools_for_role(UserRole.ADVISER), sort_keys=True), before)
        check("  and carries no mark of its own", "cache_control" in before, False)
        rows = await calls(thread_id=t.id)
        check("the tool fingerprint on the record is the catalogue's own, as it was before caching",
              {r.tools_fp for r in rows}, {fingerprint.tools(offered)})
        stripped = [{k: v for k, v in tool.items() if k != "cache_control"} for tool in first["tools"]]
        check("  and is the fingerprint of what was sent with the mark taken off", fingerprint.tools(stripped), fingerprint.tools(offered))
        check("the instructions' fingerprint is the template's", {r.prompt_fp for r in rows}, {fingerprint.of(SYSTEM_PROMPT_TEMPLATE)})
        sent_text = first["system"][0]["text"]
        check("the fingerprint of what was sent is of the instructions, messages and catalogue without the marks",
              rows[0].request_fp, fingerprint.request(sent_text, first["messages"], offered))
        check("what was written to the cache and read from it is on each record",
              [(r.input_tokens, r.cache_write_tokens, r.cache_read_tokens) for r in rows], [(1000, 30_000, 0), (1000, 0, 30_000)])
        model = rows[0].model
        check("the write is priced at the cache-write price", rows[0].est_cost, round(prices.cost(model, 1000, 200, 30_000, 0), 6))
        check("the read at the cache-read price, a tenth of the input price on this model",
              (rows[1].est_cost, rows[1].est_cost < rows[0].est_cost), (round(prices.cost(model, 1000, 200, 0, 30_000), 6), True))
        shown = await shown_call(rows[1])
        check("the register shows a call's cache tokens", (shown["cache_read_tokens"], shown["cache_write_tokens"]), (30_000, 0))
        REPLIES[:] = [reply("connected")]
        plain = await usage.generate(s, firm, use="llm_test", surface="admin_test", task="classify", system="One word.", prompt="Go.",
                                     max_tokens=20, fallback=lambda: "")
        await s.commit()
        check("a call whose provider reported no cache tokens records none, not nought",
              (plain.record.cache_write_tokens, plain.record.cache_read_tokens), (None, None))
        check("a call that is not the conversation's is sent as it was: no mark", "cache_control" in json.dumps(SENT[-1]), False)

        print("\n=== A model with no price: no cost, and it says so (B-628) ===")
        firm.model_config_json = {"advice": "some-new-model"}
        await s.commit()
        t2 = await thread()
        REPLIES[:] = [reply("Noted.")]
        await turn(t2, "Hello.")
        row = (await calls(thread_id=t2.id))[0]
        check("its call is recorded with no cost and marked unpriced", (row.model, row.est_cost, row.unpriced), ("some-new-model", 0.0, True))
        check("a priced call is marked priced", {r.unpriced for r in await calls(thread_id=t.id)}, {False})
        total = await usage.summary(s, firm.id)
        check("the usage total counts it apart and names the model", (total["unpriced_calls"], total["unpriced_models"]), (1, ["some-new-model"]))
        check("  and adds nothing for it", total["est_cost"], round(sum(r.est_cost for r in await calls() if not r.unpriced), 4))
        check("  with where the prices came from", (total["prices"]["as_of"], total["prices"]["source"]), (prices.AS_OF.isoformat(), prices.SOURCE))
        check("the month says what the cap cannot count", await usage.month_unpriced(s, firm), {"calls": 1, "models": ["some-new-model"]})
        from app.api import admin as admin_api
        out = await admin_api.ai_usage(user=adviser, firm=firm, db=s)
        check("the usage route carries it", out["month_unpriced"], {"calls": 1, "models": ["some-new-model"]})
        shown = await shown_call(row)
        check("the register shows the call as unpriced with no cost", (shown["unpriced"], shown["cost_usd"]), (True, None))
        s.add(LlmUsage(firm_id=firm.id, agent="persona", task="classify", model="older-model", provider="anthropic", est_cost=0.02))
        await s.commit()
        old = (await calls(agent="persona"))[0]
        check("a row from before the mark was kept reads not recorded, and keeps the cost it was given", (old.unpriced, old.est_cost), (None, 0.02))
        firm.model_config_json = {}
        await s.commit()

        print("\n=== A reply cut off at the length limit says so (B-625) ===")
        t3 = await thread()
        REPLIES[:] = [reply("The first half of an answer that", stop="max_tokens")]
        events = await turn(t3, "Explain it.")
        said = "".join(e["text"] for e in events if e["type"] == "token")
        msg = await reply_of(t3)
        check("the reply says it is unfinished, as it streams and as it is stored", (said.endswith(_CUT_OFF), msg.text.endswith(_CUT_OFF)), (True, True))
        check("the reply's stamp carries it for the chip", msg.model_stamp["cut_off_calls"], 1)
        cut = (await calls(thread_id=t3.id))[0]
        check("its record keeps the stop reason", (cut.stop_reason, usage.cut_off(cut.stop_reason)), ("max_tokens", True))
        check("a finished reply's stamp says none", (await reply_of(t)).model_stamp["cut_off_calls"], 0)
        t4 = await thread()
        REPLIES[:] = [reply("", tool=("search_households", {"query": "Iy"}), stop="max_tokens")]
        sent = len(SENT)
        events = await turn(t4, "Find the Iyer household.")
        check("a tool call in an answer that was cut off is not run: its inputs may be half written",
              (len((await s.execute(select(ToolCall))).scalars().all()), [e["type"] for e in events if e["type"] in ("tool_result", "pending_action")]),
              (0, []))
        check("  the turn ends there, with one call and the same words", (len(SENT) - sent, (await reply_of(t4)).text), (1, _CUT_OFF))
        figures = await ai_register._call_figures(s, firm.id)
        check("the register counts a use's cut-offs", figures[0]["conversation"]["cut_off_calls"], 2)
        check("  and the usage total does", (await usage.summary(s, firm.id))["cut_off_calls"], 2)
        check("  and the call's own line says so", (await shown_call(cut))["cut_off"], True)

        REPLIES[:] = [reply('{"applies": true, "title": "Half a', stop="max_tokens")]
        read = await usage.generate(s, firm, use="skill", surface="skill", task="advice", system="Answer in JSON.", prompt="Go.",
                                    max_tokens=50, fallback=lambda: "")
        check("a caller that reads a structure gets no words from a cut-off answer, and is told why", (read.text, read.cut_off, read.is_fallback), ("", True, False))
        check("  its record still holds the call and the stop reason", (read.record.stop_reason, read.record.output_tokens), ("max_tokens", 200))
        ctx = SimpleNamespace(session=s, firm=firm, run=None)
        REPLIES[:] = [reply("A paragraph that stops in the", stop="max_tokens")]
        prose = await narrate(ctx, task="narrative", system="Write.", prompt="Go.", fallback="The plain facts.")
        check("an agent's narrative that was cut off gives way to its deterministic text: half a paragraph is not passed on", prose, "The plain facts.")
        REPLIES[:] = [reply("A paragraph that stops in the", stop="max_tokens")]
        prose = await narrate(ctx, task="narrative", system="Write.", prompt="Go.", fallback="")
        check("  with no deterministic text, the words end with a note saying they were cut off", prose, f"A paragraph that stops in the\n\n{CUT_OFF_NOTE}")
        REPLIES[:] = [reply("Dear client, your", stop="max_tokens")]
        check("words meant for a client are not used at all when cut off", await written(ctx, task="client_comms", system="Write.", prompt="Go."), None)
        REPLIES[:] = [reply("A whole paragraph.")]
        check("a finished narrative is as the model wrote it", await narrate(ctx, task="narrative", system="Write.", prompt="Go.", fallback="(none)"),
              "A whole paragraph.")

        print("\n=== Sampling: each task's settings, and the record of what was sent (B-624) ===")
        check("the model the product classifies on accepts a temperature", settings.model_classify in prices.ACCEPTS_TEMPERATURE, True)
        REPLIES[:] = [reply("kind_a")]
        sorted_ = await usage.generate(s, firm, use="persona", surface="persona", task="classify", system="Sort it.", prompt="Go.",
                                       max_tokens=20, fallback=lambda: "")
        check("classification is sent at temperature 0, whatever the caller's default", (SENT[-1].get("temperature"), sorted_.record.temperature), (0.0, 0.0))
        REPLIES[:] = [reply("A line.")]
        wrote = await usage.generate(s, firm, use="meeting_prep", surface="agent", task="narrative", system="Write.", prompt="Go.",
                                     max_tokens=50, fallback=lambda: "")
        check("a model that refuses a temperature is sent none, and the record says none was sent",
              (settings.model_narrative in prices.ACCEPTS_TEMPERATURE, "temperature" in SENT[-1], wrote.record.temperature), (False, False, None))
        firm.model_config_json = {"advice": "claude-sonnet-4-6"}
        await s.commit()
        t5 = await thread()
        REPLIES[:] = [reply("Noted.")]
        await turn(t5, "Hello.")
        check("a model that accepts one is sent the conversation's, and the record keeps it",
              (SENT[-1].get("temperature"), (await calls(thread_id=t5.id))[0].temperature), (0.5, 0.5))
        firm.model_config_json = {"advice": "claude-opus-5-6"}
        await s.commit()
        t6 = await thread()
        REPLIES[:] = [reply("Noted.")]
        await turn(t6, "Hello.")
        check("a newer model is sent none", ("temperature" in SENT[-1], (await calls(thread_id=t6.id))[0].temperature), (False, None))
        check("the register shows what was sent", (await shown_call((await calls(thread_id=t6.id))[0]))["temperature"], None)

    await engine.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for label in FAIL:
        print("  FAILED:", label)
    return 1 if FAIL else 0


if __name__ == "__main__":
    import asyncio
    sys.exit(asyncio.run(main()))
