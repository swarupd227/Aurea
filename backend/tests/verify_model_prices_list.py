"""Model prices carry their source, an unpriced model is not priced, and each task states its sampling (B-624).

    python -m tests.verify_model_prices_list

The checks main's B-624 shipped as tests.verify_model_prices, kept beside the suite of that name when the two builds of
the price list became one. Only names follow the one implementation: a price is a `prices.Price` (its input and output
read here), `prices.is_priced`, a call's `unpriced` and `cost_usd`, the summary's `unpriced_by_model`, `AS_OF` a date.
One want changed, and is stricter: a model with no price costs None from `usage.est_cost`, not 0.0, so "not priced"
can never be read as "free"; the call's record keeps 0 with `unpriced` set. No live model is called.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import uuid

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.core.db import Base
from app.llm import prices, providers, usage
from app.llm.base import LLMResult
from app.models.tenant import Firm

PASS, FAIL = [], []


def check(label, got, want):
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


def table():
    print("\n=== The price list ===")
    t = prices.table()
    check("it names its source and date", (t["source"].startswith("https://platform.claude.com/"), t["as_of"]), (True, "2026-12-26"))
    def in_out(model):
        p = prices.price_of(model)
        return None if p is None else (p.input, p.output)

    check("Opus 4.8 is the list's 5/25, not 15/75", in_out("claude-opus-4-8"), (5.0, 25.0))
    check("Haiku 4.5 is 1/5, dated id too", (in_out("claude-haiku-4-5"), in_out("claude-haiku-4-5-20251001")), ((1.0, 5.0), (1.0, 5.0)))
    check("current models are listed", all(prices.is_priced(m) for m in ("claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5")), True)
    check("a model not listed is not priced", (prices.cost("gpt-4o", 1000, 1000), usage.est_cost("gpt-4o", 1000, 1000)), (None, None))
    check("a priced call", usage.est_cost("claude-opus-4-8", 1_000_000, 1_000_000), 30.0)
    check("the platform's defaults are still what config says (a move is change control's)",
          __import__("app.core.config", fromlist=["settings"]).settings.model_advice, "claude-opus-4-8")


def sampling():
    print("\n=== Sampling ===")
    check("newer models refuse a temperature", [prices.accepts_temperature(m) for m in ("claude-opus-4-8", "claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5", "claude-fable-5-2")],
          [False] * 5)
    check("older models take one", [prices.accepts_temperature(m) for m in ("claude-haiku-4-5-20251001", "claude-sonnet-4-6", "claude-opus-4-6")], [True] * 3)
    check("a classification is not sampled", prices.temperature_for("classify"), 0.0)
    check("advice and narrative state theirs", (prices.temperature_for("advice"), prices.temperature_for("narrative")), (0.4, 0.5))


class FakeMessages:
    async def create(self, **kw):
        FakeMessages.kw = kw
        u = type("U", (), {"input_tokens": 10, "output_tokens": 5})()
        return type("R", (), {"content": [], "stop_reason": "end_turn", "usage": u})()


async def provider():
    print("\n=== What is sent ===")
    p = providers.AnthropicProvider()
    p._client = lambda key: type("C", (), {"messages": FakeMessages()})()
    r = await p.complete(system="s", messages=[], model="claude-opus-4-8", api_key="k", temperature=0.4)
    check("refused: none sent, and the result says none", ("temperature" in FakeMessages.kw, r.temperature), (False, None))
    r = await p.complete(system="s", messages=[], model="claude-haiku-4-5-20251001", api_key="k", temperature=0.0)
    check("accepted: sent and recorded", (FakeMessages.kw.get("temperature"), r.temperature), (0.0, 0.0))


async def records():
    print("\n=== The record ===")
    tmp = tempfile.mkdtemp()
    engine = create_async_engine(f"sqlite+aiosqlite:///{os.path.join(tmp, 'p.db')}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    S = async_sessionmaker(engine, expire_on_commit=False)
    async with S() as s:
        firm = Firm(id=uuid.uuid4(), name="F", slug="f")
        s.add(firm)
        await s.flush()
        row = await usage.record(s, firm.id, agent="a", task="classify", result=LLMResult(
            text="", model="claude-haiku-4-5-20251001", provider="anthropic", usage={"input_tokens": 1_000_000, "output_tokens": 0}, temperature=0.0))
        check("the call keeps what was sent and its cost", (row.temperature, row.est_cost), (0.0, 1.0))
        await usage.record(s, firm.id, agent="a", task="advice", result=LLMResult(
            text="", model="some-new-model", provider="anthropic", usage={"input_tokens": 5, "output_tokens": 5}))
        await s.flush()
        sm = await usage.summary(s, firm.id)
        check("an unpriced model is counted, not guessed", (sm["unpriced_calls"], sm["unpriced_by_model"], sm["unpriced_models"], sm["est_cost"]),
              (1, {"some-new-model": 1}, ["some-new-model"], 1.0))
        check("the summary names the price list", sm["prices"]["as_of"], prices.AS_OF.isoformat())
        from app.aurea_core import ai_register
        calls = await ai_register.recent_calls(s, firm, "a")
        check("a call reads not priced", sorted((c["model"], not c["unpriced"], c["cost_usd"]) for c in calls),
              [("claude-haiku-4-5-20251001", True, 1.0), ("some-new-model", False, None)])
    await engine.dispose()


async def main():
    table()
    sampling()
    await provider()
    await records()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
