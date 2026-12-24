"""The model cost cap is monthly (B-629).

    python -m tests.verify_cost_cap_month

In a throwaway SQLite file, on a firm made here:
  - the month starts on the firm's own clock: midnight on the 1st where the firm is, as a UTC instant;
  - spend before this month does not count against the cap, this month's does;
  - a firm cap reads the firm's month, an agent's cap that agent's month;
  - so a firm over its cap last month is under it on the 1st, and over it again once this month's spend reaches it.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

_DB = os.path.join(tempfile.mkdtemp(prefix="aurea_cap_"), "c.db")
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///" + _DB.replace("\\", "/")

import sqlalchemy.ext.asyncio as sa_async  # noqa: E402

_real_engine = sa_async.create_async_engine


def _engine(url, **kw):
    if str(url).startswith("sqlite"):
        for k in ("pool_size", "max_overflow", "pool_pre_ping"):
            kw.pop(k, None)
    return _real_engine(url, **kw)


sa_async.create_async_engine = _engine

import app.models  # noqa: F401,E402
from app.core.db import Base, SessionLocal, engine  # noqa: E402
from app.llm import usage  # noqa: E402
from app.models.telemetry import LlmUsage  # noqa: E402
from app.models.tenant import Firm  # noqa: E402

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def main() -> int:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with SessionLocal() as s:
        firm = Firm(slug="cap-test", name="Cap test", jurisdiction="NZ", base_currency="NZD",
                    settings={"foundation": {"monthly_cost_cap_usd": 10.0}})
        s.add(firm)
        await s.flush()

        print("\n=== The firm's month ===")
        # 1 March 2027 at 00:30 in Auckland is 28 Feb in UTC: the month is the firm's, not the server's.
        now = datetime(2027, 2, 28, 11, 30, tzinfo=timezone.utc)
        start = usage.month_start(firm, now)
        check("the month starts at midnight on the 1st in Auckland", start, datetime(2027, 2, 28, 11, 0, tzinfo=timezone.utc))
        check("a UTC instant", start.utcoffset(), timedelta(0))

        print("\n=== Only this month counts ===")
        real_start = usage.month_start(firm)

        def row(cost, at, agent="assistant"):
            return LlmUsage(firm_id=firm.id, agent=agent, task="advice", model="m", provider="anthropic", est_cost=cost, created_at=at)

        s.add_all([row(25.0, real_start - timedelta(days=3)), row(4.0, real_start + timedelta(minutes=5)),
                   row(3.0, real_start + timedelta(minutes=6), agent="rebalancer")])
        await s.flush()
        check("this month's firm spend leaves out last month", await usage.month_cost(s, firm), 7.0)
        check("an agent's month is its own", await usage.month_cost(s, firm, "rebalancer"), 3.0)
        check("the all-time figure still reports everything", (await usage.summary(s, firm.id))["est_cost"], 32.0)

        params = await usage.gateway_params(s, firm, base_max_tokens=1000)
        check("over the cap last month, under it now: calls go to the model", params["force_fallback"], False)
        s.add(row(3.5, real_start + timedelta(minutes=7)))
        await s.flush()
        params = await usage.gateway_params(s, firm, base_max_tokens=1000)
        check("this month reaches the cap: calls fall back", params["force_fallback"], True)

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
