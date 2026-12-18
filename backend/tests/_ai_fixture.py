"""What the three AI governance suites share (verify_ai_register, verify_ai_evaluation, verify_ai_change_control): a
throwaway SQLite database, two invented firms, a faked model client, and a way to change what the code's catalogue
says a use runs on. No network; nobody here is real.
"""
from __future__ import annotations

import dataclasses
import uuid
from types import SimpleNamespace

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import ai_changes, ai_register
from app.core.db import Base
from app.llm import providers, usage
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import UserRole
from app.models.identity import User
from app.models.tenant import Firm

KEY = "sk-fake-ai-governance"
PASS, FAIL = [], []
R = UserRole


class _Stream:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    @property
    def text_stream(self):
        async def gen():
            yield "Noted."
        return gen()

    async def get_final_message(self):
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="Noted.")], stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=40, output_tokens=10))


class _Messages:
    def stream(self, **kwargs):
        return _Stream()

    async def create(self, **kwargs):
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="Noted.")], stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=40, output_tokens=10))


providers._anthropic_clients[KEY] = SimpleNamespace(messages=_Messages())


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f": got {got!r}, want {want!r}"))


async def refused(label: str, coro, *needles: str) -> None:
    """The call is refused, in words that name each needle."""
    try:
        await coro
    except Exception as exc:  # noqa: BLE001 - any refusal, read by its words
        said = str(getattr(exc, "detail", None) or exc)
        ok = all(n.lower() in said.lower() for n in needles)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f": said {said!r}, wanted {needles!r}"))
        return
    FAIL.append(label)
    print(f"  FAIL  {label}: it was allowed")


_OPEN: list = []


def suite(body) -> int:
    """Run a suite's body; an exception is a failure, and the database is closed either way so the process ends."""
    import asyncio
    import traceback

    async def go():
        try:
            await body()
        except Exception:  # noqa: BLE001 - reported as the failure it is
            traceback.print_exc()
            FAIL.append("the suite ran to its end")
        finally:
            rewrite()
            for session, engine in _OPEN:
                await session.close()
                await engine.dispose()
    asyncio.run(go())
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed", flush=True)
    for label in FAIL:
        print(f"  FAILED: {label}")
    return 1 if FAIL else 0


_REAL = ai_register.catalogue


def rewrite(**changes: dict) -> None:
    """Make the code's catalogue say something else about a use, as a deployment would: rewrite(persona={"prompt_fp": "x"}).
    With nothing given, the catalogue is the code's again."""
    ai_changes._IN_STEP.clear()
    if not changes:
        ai_register.catalogue = _REAL
        return
    uses = tuple(dataclasses.replace(u, **changes[u.key]) if u.key in changes else u for u in _REAL())
    ai_register.catalogue = lambda: uses


async def world():
    """(session, people, firms): a firm with a model key and one without anything recorded, and another firm."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    s = async_sessionmaker(engine, expire_on_commit=False)()
    _OPEN.append((s, engine))
    firm = Firm(id=uuid.uuid4(), name="Banyan Advisers", slug="banyan", base_currency="INR", jurisdiction="IN",
                llm_config={"anthropic_api_key": KEY}, settings={}, model_config_json={})
    other = Firm(id=uuid.uuid4(), name="Other", slug="other", base_currency="INR", jurisdiction="IN",
                 llm_config={"anthropic_api_key": KEY}, settings={}, model_config_json={})
    s.add_all([firm, other])
    await s.flush()

    def user(name, role, f=firm):
        u = User(id=uuid.uuid4(), firm_id=f.id, email=f"{name.split()[0].lower()}@{f.slug}.test", full_name=name,
                 hashed_password="x", role=role, is_active=True)
        s.add(u)
        return u
    people = SimpleNamespace(
        meera=user("Meera Nair", R.COMPLIANCE), neha=user("Neha Rao", R.COMPLIANCE), ada=user("Ada Admin", R.ADMIN),
        sunita=user("Sunita Rao", R.ADVISER), lakshmi=user("Lakshmi Iyer", R.CLIENT), zed=user("Zed Other", R.COMPLIANCE, other))
    await s.commit()
    return s, people, SimpleNamespace(firm=firm, other=other)


def tools(s, firm):
    def ex(u, f=firm):
        return ToolExecutors(s, u.id, u.role, f.id)

    async def card(u, tool, inputs, f=firm) -> dict:
        return {r["label"]: r["value"] for r in (await ex(u, f).preview_change(tool, inputs))["rows"]}

    async def run(u, tool, inputs, f=firm) -> dict:
        """As the Confirm card does it: every check on the card, then the write, then a commit."""
        if (await ex(u, f).preview_change(tool, inputs)) is None:
            raise AssertionError(f"{tool} has no Confirm card")
        out = await ex(u, f).execute(tool, inputs)
        await s.commit()
        return out
    return ex, card, run


async def count(s, model, *where) -> int:
    return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


async def call(s, firm, use: str, task: str = "classify"):
    """One model call through the gateway every caller uses, against the faked client."""
    result = await usage.generate(s, firm, use=use, surface="agent", task=task, system="You write one line.",
                                  prompt="Write it.", max_tokens=50, fallback=lambda: "(none)")
    await s.commit()
    return result

