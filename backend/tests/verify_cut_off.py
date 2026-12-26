"""A reply cut off at the length limit says so (B-625).

    python -m tests.verify_cut_off

With scripted model replies, no live model called:
  - a stop at the length limit (Anthropic max_tokens or the context window, OpenAI length) reads cut off; any other does not;
  - a structured call returns its schema's fields unmasked, and none when it was cut off;
  - an agent's narration that was cut off gives its deterministic text, or says it was cut off when it has none; words for
    a client cut off give none;
  - the meeting companion asks for tool-shaped notes and gives none when cut off, or when no structure came back;
  - the conversation marks a cut-off reply in what it shows and what it stores, and never runs a tool call that was cut
    off; a reply that finished is untouched;
  - the AI register counts cut-off calls per use.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.llm import gateway as gw_mod, redaction, service as svc_mod
from app.llm.base import CUT_OFF_NOTE, LLMResult, is_cut_off
from app.llm.gateway import Gateway
from app.core.db import Base
from app.models.enums import UserRole
from app.models.identity import User
from app.models.telemetry import LlmUsage
from app.models.tenant import Firm
from app.models.thread import MessageRole, Thread, ThreadKind, ThreadMessage, ToolCall

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


def pure() -> None:
    print("\n=== What reads cut off ===")
    check("the length limits read cut off", [is_cut_off(r) for r in ("max_tokens", "length", "model_context_window_exceeded")], [True, True, True])
    check("a finished reply, a tool call, a fallback or nothing does not", [is_cut_off(r) for r in ("end_turn", "tool_use", "fallback", "stop", None)],
          [False] * 5)
    check("the result says so", (LLMResult(text="a", model="m", provider="p", stop_reason="max_tokens").cut_off,
                                 LLMResult(text="a", model="m", provider="p", stop_reason="end_turn").cut_off), (True, False))


class FakeProvider:
    def __init__(self, stop, data, text="x"):
        self.stop, self.data, self.text = stop, data, text

    async def complete(self, **kw):
        self.kw = kw
        return LLMResult(text=self.text, model=kw["model"], provider="anthropic", stop_reason=self.stop, data=self.data)


async def structured() -> None:
    print("\n=== A structured call ===")
    schema = {"name": "s", "input_schema": {"type": "object"}}
    real = svc_mod.get_provider
    mask = redaction.Masker()
    try:
        masked = mask.mask("Ann Lee")
        fake = FakeProvider("tool_use", {"who": masked})
        svc_mod.get_provider = lambda name: fake
        res = await svc_mod.llm_service.generate(task="advice", system="s", prompt="p", mask=mask, creds={"anthropic_api_key": "k"}, schema=schema)
        check("the schema goes to the provider", fake.kw.get("schema"), schema)
        check("the fields come back unmasked", res.data, {"who": mask.restore(masked)})
        fake2 = FakeProvider("max_tokens", {"who": "half"})
        svc_mod.get_provider = lambda name: fake2
        res = await svc_mod.llm_service.generate(task="advice", system="s", prompt="p", mask=redaction.Masker(), creds={"anthropic_api_key": "k"}, schema=schema)
        check("cut off, no data, and it says cut off", (res.data, res.cut_off), (None, True))
    finally:
        svc_mod.get_provider = real


async def agents() -> None:
    print("\n=== Agents ===")
    from app.agents import _common, meeting_companion
    from app.llm import usage as usage_mod

    real = usage_mod.generate
    ctx = type("Ctx", (), {"session": None, "firm": None, "run": None})()

    def returning(stop, text="Half a sentence", data=None):
        async def gen(*a, **kw):
            gen.kw = kw
            return LLMResult(text=text, model="m", provider="anthropic", stop_reason=stop, data=data)
        return gen
    try:
        usage_mod.generate = returning("max_tokens")
        check("narration cut off gives its deterministic text", await _common.narrate(ctx, task="t", system="s", prompt="p", fallback="Plain facts."), "Plain facts.")
        check("with none, it says it was cut off", (await _common.narrate(ctx, task="t", system="s", prompt="p", fallback="")).endswith(CUT_OFF_NOTE), True)
        check("words for a client cut off give none", await _common.written(ctx, task="t", system="s", prompt="p"), None)
        usage_mod.generate = returning("end_turn", "Whole answer.")
        check("a finished narration is the model's", await _common.narrate(ctx, task="t", system="s", prompt="p", fallback="Plain facts."), "Whole answer.")

        agent = meeting_companion.MeetingCompanionAgent() if hasattr(meeting_companion, "MeetingCompanionAgent") else next(
            v for v in vars(meeting_companion).values() if isinstance(v, type) and hasattr(v, "_llm_extract"))()
        enabled = meeting_companion.llm_service.enabled
        meeting_companion.llm_service.enabled = lambda creds: True
        meeting_companion.firm_llm_creds = lambda firm: {}
        meeting_companion.firm_voice = lambda c: ""
        notes = {"summary": ["Talked"], "sentiment": "positive", "action_items": ["Send the form"], "proposed_goals": []}
        gen = returning("tool_use", "", notes)
        usage_mod.generate = gen
        out = await agent._llm_extract(ctx, "transcript")
        check("the companion asks for tool-shaped notes", gen.kw.get("schema", {}).get("name"), "record_meeting_notes")
        check("and reads the schema's fields", (out or {}).get("action_items"), ["Send the form"])
        usage_mod.generate = returning("max_tokens", "", notes)
        check("cut off, no notes", await agent._llm_extract(ctx, "transcript"), None)
        usage_mod.generate = returning("end_turn", '{"action_items": ["from free text"]}', None)
        check("JSON in free text is not read", await agent._llm_extract(ctx, "transcript"), None)
        meeting_companion.llm_service.enabled = enabled
    finally:
        usage_mod.generate = real


def script(*rounds):
    it = iter(rounds)

    async def stream(**_kw):
        for ev in next(it):
            yield ev
    return stream


async def conversation() -> None:
    print("\n=== The conversation ===")
    tmp = tempfile.mkdtemp()
    engine = create_async_engine(f"sqlite+aiosqlite:///{os.path.join(tmp, 'c.db')}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    real = gw_mod.llm_service.stream
    try:
        async with Session() as s:
            firm = Firm(id=uuid.uuid4(), name="Mine", slug="mine")
            s.add(firm)
            await s.flush()
            u = User(id=uuid.uuid4(), firm_id=firm.id, email="a@x", full_name="A", hashed_password="x", role=UserRole.ADVISER)
            s.add(u)
            await s.commit()

            async def turn(rounds, text):
                th = Thread(firm_id=firm.id, kind=ThreadKind.ASK_ASTRA, created_by_user_id=u.id, title="t")
                s.add(th)
                await s.commit()
                gw_mod.llm_service.stream = script(*rounds)
                evs = [e async for e in Gateway(s, u.id, u.role, firm.id).send_message(th.id, text)]
                shown = "".join(e["text"] for e in evs if e["type"] == "token")
                stored = (await s.execute(select(ThreadMessage).where(ThreadMessage.thread_id == th.id, ThreadMessage.role == MessageRole.ASTRA))).scalars().all()
                return evs, shown, [m.text for m in stored], th

            cut = [{"type": "text", "text": "The first half of a long"}, {"type": "done", "tool_uses": [], "content_blocks": [], "stop_reason": "max_tokens"}]
            evs, shown, stored, _ = await turn([cut], "explain how fees work")
            check("a cut-off reply says so as shown", shown.endswith(CUT_OFF_NOTE), True)
            check("and as stored", bool(stored) and stored[-1].endswith(CUT_OFF_NOTE), True)
            check("the turn still ends", evs[-1]["type"], "done")

            use = {"id": "t1", "name": "read_tasks", "input": {"status": "op"}}
            tool_cut = [{"type": "done", "tool_uses": [use], "content_blocks": [{"type": "tool_use", **use}], "stop_reason": "max_tokens"}]
            evs, shown, stored, th = await turn([tool_cut], "show my tasks")
            calls = (await s.execute(select(ToolCall))).scalars().all()
            check("a tool call cut off mid-way is never run", len(calls), 0)
            check("and the reply says it was cut off", shown.endswith(CUT_OFF_NOTE), True)

            whole = [{"type": "text", "text": "All done."}, {"type": "done", "tool_uses": [], "content_blocks": [], "stop_reason": "end_turn"}]
            evs, shown, stored, _ = await turn([whole], "say hello")
            check("a finished reply is untouched", (shown, CUT_OFF_NOTE in (stored[-1] if stored else "")), ("All done.", False))

            print("\n=== The register counts cut-offs ===")
            from app.aurea_core import ai_register

            s.add_all([LlmUsage(firm_id=firm.id, agent="meeting_companion", task="advice", model="m", provider="anthropic", stop_reason="max_tokens",
                                input_tokens=1, output_tokens=1, est_cost=0.0),
                       LlmUsage(firm_id=firm.id, agent="meeting_companion", task="advice", model="m", provider="anthropic", stop_reason="end_turn",
                                input_tokens=1, output_tokens=1, est_cost=0.0)])
            await s.flush()
            by_use, _ = await ai_register._call_figures(s, firm.id)
            check("cut-off calls per use", (by_use["meeting_companion"]["calls"], by_use["meeting_companion"]["cut_off_calls"]), (2, 1))
    finally:
        gw_mod.llm_service.stream = real
        await engine.dispose()


async def main() -> int:
    pure()
    await structured()
    await agents()
    await conversation()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
