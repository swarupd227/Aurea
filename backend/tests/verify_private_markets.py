"""Private market commitments and pacing (B-590).

    python -m tests.verify_private_markets

On the demo firm from seed/run.py in a throwaway SQLite file, on one household:
  - a commitment is recorded from its document by an adviser, a paraplanner or operations, never compliance or a client;
    a preview writes nothing; a future signing date and a missing document are refused;
  - called, unfunded, distributed and the multiple are the notices' arithmetic; no NAV is not assessed, never estimated;
  - a call above the unfunded commitment is refused; a call stays open until a person records it funded;
  - the manager's expected calls give the years, never more than is unfunded; the rest is callable with no schedule;
  - this year's need is open calls due this year or overdue plus this year's expected calls, against liquid assets less
    cash held back; the shortfall is the arithmetic, and nothing moves;
  - a commitment in another currency, or one that has ended, is listed and left out of every sum;
  - every record is on the ledger; the tools: a read, and two records behind Confirm cards.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from datetime import date, timedelta

_DB = os.path.join(tempfile.mkdtemp(prefix="aurea_pm_"), "p.db")
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///" + _DB.replace("\\", "/")

import sqlalchemy.ext.asyncio as sa_async  # noqa: E402

_real_engine = sa_async.create_async_engine


def _engine(url, **kw):
    if str(url).startswith("sqlite"):
        for k in ("pool_size", "max_overflow", "pool_pre_ping"):
            kw.pop(k, None)
    return _real_engine(url, **kw)


sa_async.create_async_engine = _engine

from sqlalchemy import func, select  # noqa: E402

import app.models  # noqa: F401,E402
from app.aurea_core import advisers, firm_time, private_markets  # noqa: E402
from app.core.db import Base, SessionLocal, engine  # noqa: E402
from app.core.tools import TOOLS, ToolChangeState  # noqa: E402
from app.llm.executors import ExecutorError, ToolExecutors  # noqa: E402
from app.models.enums import UserRole  # noqa: E402
from app.models.governance import LedgerEntry  # noqa: E402
from app.models.portfolio import Holding  # noqa: E402
from app.models.identity import User  # noqa: E402
from app.models.private_markets import PrivateCommitment  # noqa: E402
from app.models.tenant import Firm  # noqa: E402

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, words: str) -> None:
    try:
        await coro
        check(label, "allowed", "refused")
    except (private_markets.PrivateMarketsError, ExecutorError) as exc:
        check(label, words in str(exc), True)


async def main() -> int:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    from seed import run as seed_run
    await seed_run.seed()
    async with SessionLocal() as s:
        firm = (await s.execute(select(Firm).order_by(Firm.created_at))).scalars().first()
        today = firm_time.today(firm)
        users = (await s.execute(select(User).where(User.firm_id == firm.id, User.is_active.is_(True)))).scalars().all()
        ops = next(u for u in users if UserRole(u.role) == UserRole.OPERATIONS)
        comp = next(u for u in users if UserRole(u.role) == UserRole.COMPLIANCE)
        held = await advisers.of_households(s, firm.id)
        hid = next(iter(held))
        ccy = firm.base_currency
        ex = ToolExecutors(s, ops.id, ops.role, firm.id)
        holdings_before = (await s.execute(select(func.count(Holding.id)))).scalar()

        print("\n=== Recording a commitment ===")
        base = {"household_id": str(hid), "fund": "Growth Partners IV", "committed": "1000000", "signed_on": (today - timedelta(days=400)).isoformat(),
                "source_document": "Subscription agreement", "vintage": "2025"}
        await refused("compliance does not record", private_markets.prepare_commitment(s, firm, role=comp.role, **base), "adviser, a paraplanner or operations")
        await refused("a client does not record", private_markets.prepare_commitment(s, firm, role=UserRole.CLIENT, **base), "adviser")
        await refused("a future signing is refused", private_markets.prepare_commitment(s, firm, role=ops.role, **{**base, "signed_on": (today + timedelta(days=3)).isoformat()}),
                      "once it has been signed")
        await refused("a document is needed", private_markets.prepare_commitment(s, firm, role=ops.role, **{**base, "source_document": ""}), "Name the document")
        await ex._private_plan("record_private_commitment", base)
        check("a preview writes nothing", (await s.execute(select(func.count(PrivateCommitment.id)))).scalar(), 0)
        out = await ex.record_private_commitment(base)
        c = out["commitments"][0]
        check("recorded as the document states it", (c["fund"], c["committed"], c["currency"], c["vintage"]), ("Growth Partners IV", 1000000.0, ccy, 2025))
        check("nothing called yet: all unfunded, not valued", (c["called"], c["unfunded"], c["nav"], out["totals"]["not_valued"]), (0.0, 1000000.0, None, 1))
        check("value says not assessed", c["value_basis"].startswith("not assessed"), True)
        cid = c["id"]

        print("\n=== Calls, distributions and a NAV ===")
        ev = lambda **k: {"commitment_id": cid, "source_document": "Notice", "on": (today - timedelta(days=10)).isoformat(), **k}
        due = today + timedelta(days=4)
        await refused("a call above the unfunded is refused", private_markets.prepare_event(s, firm, role=ops.role, **ev(kind="call", amount=1200000, due_on=due.isoformat())),
                      "more than the")
        await ex.record_private_fund_event(ev(kind="call", amount=300000, due_on=(today - timedelta(days=60)).isoformat()))
        out = await ex.record_private_fund_event(ev(kind="call", amount=200000, due_on=due.isoformat()))
        c = out["commitments"][0]
        check("called and unfunded are the notices' arithmetic", (c["called"], c["unfunded"], c["called_share"]), (500000.0, 500000.0, 0.5))
        check("two calls open, the first overdue", sorted((x["amount"], x["overdue"]) for x in c["open_calls"]), [(200000.0, False), (300000.0, True)])
        first = next(x["id"] for x in c["open_calls"] if x["overdue"])
        await refused("funding an unknown call is refused", private_markets.prepare_event(s, firm, role=ops.role, **ev(kind="call_funded", call_id="nope")), "open call")
        out = await ex.record_private_fund_event(ev(kind="call_funded", call_id=first, source_document="Custodian confirmation"))
        check("a funded call closes", [x["amount"] for x in out["commitments"][0]["open_calls"]], [200000.0])
        await ex.record_private_fund_event(ev(kind="distribution", amount=50000))
        out = await ex.record_private_fund_event(ev(kind="nav", amount=600000, on=(today - timedelta(days=5)).isoformat(), source_document="Q3 statement"))
        c = out["commitments"][0]
        check("NAV from the statement, with its date", (c["nav"]["amount"], c["nav"]["as_of"]), (600000.0, (today - timedelta(days=5)).isoformat()))
        check("the multiple is distributions and NAV over called", c["multiple"], round((50000 + 600000) / 500000, 2))

        print("\n=== The manager's expected calls ===")
        y1, y2 = today.year + 1, today.year + 2
        await refused("expected calls above the unfunded are refused",
                      private_markets.prepare_event(s, firm, role=ops.role, **ev(kind="expected_calls", by_year={str(y1): 400000, str(y2): 200000})), "more than the")
        await refused("a past year is refused", private_markets.prepare_event(s, firm, role=ops.role, **ev(kind="expected_calls", by_year={str(today.year - 1): 1000})), "this year or later")
        out = await ex.record_private_fund_event(ev(kind="expected_calls", by_year=f'{{"{y1}": 150000, "{y2}": 100000}}', source_document="Manager pacing letter"))
        c = out["commitments"][0]
        check("expected calls arrive as JSON text and give the years", c["expected_calls"]["by_year"], {str(y1): 150000.0, str(y2): 100000.0})
        check("the rest is callable with no schedule", c["unscheduled"], 500000.0 - 250000.0)
        need = 200000.0 if due.year == today.year else 0.0
        years = {p["year"]: p["need"] for p in out["pacing"]["by_year"]}
        check("this year holds the open call due in it", out["this_year"]["need"], need)
        check("later years are the manager's figures", (years.get(y1, 0) - (200000.0 if due.year == y1 else 0), years.get(y2)), (150000.0, 100000.0))
        avail = out["liquidity"]["liquid"] - out["liquidity"]["held_back"]
        check("available is liquid less cash held back", out["liquidity"]["available"], round(avail, 2))
        check("the shortfall is the arithmetic", out["this_year"]["short_by"], round(max(need - avail, 0.0), 2))

        print("\n=== Left out of sums ===")
        await ex.record_private_commitment({**base, "fund": "Euro Buyout II", "currency": "EUR" if ccy != "EUR" else "GBP", "committed": "500000"})
        ended = await ex.record_private_commitment({**base, "fund": "Old Fund I", "committed": "200000"})
        old = next(x for x in ended["commitments"] if x["fund"] == "Old Fund I")
        row = await s.get(PrivateCommitment, __import__("uuid").UUID(old["id"]))
        row.ended_on, row.ended_reason = today - timedelta(days=1), "Fund wound up"
        await s.flush()
        out = await private_markets.for_household(s, hid, firm_id=firm.id)
        flags = {x["fund"]: (x["counted"], (x["why_not_counted"] or "")[:5]) for x in out["commitments"]}
        check("another currency and an ended fund are listed, not counted", (flags["Euro Buyout II"][0], flags["Old Fund I"]), (False, (False, "ended")))
        check("totals count only the first", out["totals"]["committed"], 1000000.0)
        await refused("nothing more is recorded on an ended commitment",
                      private_markets.prepare_event(s, firm, role=ops.role, commitment_id=old["id"], kind="nav", on=today.isoformat(), amount=1, source_document="Stmt"), "has ended")

        print("\n=== Records, reads and the conversation ===")
        check("every record is on the ledger", (await s.execute(select(func.count(LedgerEntry.id)).where(
            LedgerEntry.event_type.in_(["private_commitment_recorded", "private_fund_event_recorded"])))).scalar(), 3 + 6)
        check("no holding changed", (await s.execute(select(func.count(Holding.id)))).scalar(), holdings_before)
        await refused("a client does not read", _client_read(), "staff")
        check("a read and two records behind Confirm cards",
              (TOOLS["read_private_commitments"].change_state, TOOLS["record_private_commitment"].change_state, TOOLS["record_private_fund_event"].change_state),
              (ToolChangeState.NO, ToolChangeState.PAUSE_FOR_CONFIRMATION, ToolChangeState.PAUSE_FOR_CONFIRMATION))
        msg = (await ex.read_private_commitments({"household_id": str(hid)}))["message"]
        check("Astra says what is unfunded and what this year needs", ("unfunded" in msg, "This year's calls need" in msg, "no schedule stated" in msg), (True, True, True))

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


async def _client_read():
    private_markets.check_reader(UserRole.CLIENT)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
