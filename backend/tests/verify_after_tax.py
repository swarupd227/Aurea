"""After-tax results and what an asset location move is worth in tax (B-585).

    python -m tests.verify_after_tax

The law's netting by hand first, then the demo firm from seed/run.py in a throwaway SQLite file (the Morrisons):
  - the long-term rate is the band the return's taxable income falls in, the 3.8% tax applies above its line, and the
    2026 and 2027 bands are the revenue procedures';
  - gains net as the law nets them, a net loss is worth at most the yearly limit, and dividends give a range;
  - a sale's lots split by how long each was held; a sheltered account's sales and income are not taxed; a sale with no lots
    is left out and counted;
  - with no return on file it is not assessed; outside the US it is not assessed;
  - an asset location move out of a taxable account is worth the income it paid at the ordinary rate; nothing changes.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import uuid
from datetime import date, timedelta

_DB = os.path.join(tempfile.mkdtemp(prefix="aurea_at_"), "at.db")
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
from app.aurea_core import after_tax, firm_time, law_figures, tax_returns  # noqa: E402
from app.core.db import Base, SessionLocal, engine  # noqa: E402
from app.core.tools import TOOLS, ToolChangeState  # noqa: E402
from app.llm.executors import ToolExecutors  # noqa: E402
from app.models.enums import UserRole  # noqa: E402
from app.models.graph import Account, Household, Mandate, Person  # noqa: E402
from app.models.identity import User  # noqa: E402
from app.models.portfolio import Holding, Instrument, TaxLot, Transaction  # noqa: E402
from app.models.tenant import Firm  # noqa: E402

PASS, FAIL = [], []
TODAY = date(2026, 12, 12)


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


def by_hand() -> None:
    print("\n=== The law's bands ===")
    check("2026 long-term bands, joint (Rev. Proc. 2025-32 §4.03)", law_figures.bands("us_ltcg_mfj", TODAY)[:2], [(98_900.0, 0.0), (613_700.0, 0.15)])
    check("2027, single (Rev. Proc. 2026-35 §3.03)", law_figures.bands("us_ltcg_single", date(2027, 7, 1))[:2], [(51_050.0, 0.0), (563_200.0, 0.15)])
    ret = {"tax_year": 2025, "filing_status": "married_filing_jointly", "marginal_rate": 0.35, "taxable_income": 700_000, "agi": 800_000, "document": "1040"}
    r = after_tax.rates_from(ret, TODAY)
    check("700,000 taxable joint: 20% long-term, 3.8% above the line", (r["ordinary"], r["long_term"], r["niit"]), (0.35, 0.20, 0.038))
    low = after_tax.rates_from({**ret, "marginal_rate": 0.12, "taxable_income": 80_000, "agi": 100_000}, TODAY)
    check("80,000 taxable joint: 0% long-term and no investment income tax", (low["long_term"], low["niit"]), (0.0, 0.0))
    check("no return, no rates", after_tax.rates_from(None, TODAY), None)
    check("a return with no marginal rate, no rates", after_tax.rates_from({**ret, "marginal_rate": None}, TODAY), None)

    print("\n=== Netting ===")
    t = after_tax.tax_on(10_000, 50_000, 0, r)
    check("both gains: each at its rate plus 3.8%", t["gains_tax"], round(10_000 * 0.388 + 50_000 * 0.238, 2))
    t = after_tax.tax_on(-20_000, 50_000, 0, r)
    check("a short-term loss nets the long-term gain first", t["gains_tax"], round(30_000 * 0.238, 2))
    t = after_tax.tax_on(-60_000, 10_000, 0, r)
    check("a net loss is worth at most 3,000 at the ordinary rate, and the rest carries", (t["gains_tax"], t["loss_carried_forward"]), (-3_000 * 0.35, 47_000.0))
    t = after_tax.tax_on(0, 0, 10_000, r)
    check("dividends are a range: all qualified to all ordinary", (t["tax_low"], t["tax_high"]), (2_380.0, 3_880.0))


async def seeded() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    from seed import run as seed_run
    await seed_run.seed()
    async with SessionLocal() as s:
        firm = (await s.execute(select(Firm).order_by(Firm.created_at))).scalars().first()
        adviser = (await s.execute(select(User).where(User.firm_id == firm.id, User.role == UserRole.ADVISER))).scalars().first()
        today = firm_time.today(firm)
        us = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name.like("%Morrison%")))).scalars().first()
        nz = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name.like("%Chen%")))).scalars().first()
        people = (await s.execute(select(Person).where(Person.household_id == us.id, Person.is_next_gen.is_(False)))).scalars().all()
        owners = [p.id for p in people]
        accounts = (await s.execute(select(Account).join(Mandate, Mandate.id == Account.mandate_id).where(Mandate.person_id.in_(owners)))).scalars().all()
        taxable = accounts[0]
        taxable.registration_type = "individual"
        ira = accounts[1] if len(accounts) > 1 else None
        if ira is not None:
            ira.registration_type = "traditional_ira"
        inst = (await s.execute(select(Instrument).join(Holding, Holding.instrument_id == Instrument.id).where(Holding.account_id == taxable.id))).scalars().first()
        await s.flush()

        print("\n=== Not assessed ===")
        check("outside the US", (await after_tax.for_household(s, nz.id, firm_id=firm.id))["status"], "not_assessed")
        out = await after_tax.for_household(s, us.id, firm_id=firm.id)
        check("no return on file: not assessed, saying why", (out["status"], "return" in out["reason"]), ("not_assessed", True))

        print("\n=== The book ===")
        sold_on = today - timedelta(days=30)
        lots = [{"acquired_on": (sold_on - timedelta(days=800)).isoformat(), "quantity": 100.0, "cost": 5_000.0},
                {"acquired_on": (sold_on - timedelta(days=100)).isoformat(), "quantity": 50.0, "cost": 4_000.0}]
        s.add(Transaction(firm_id=firm.id, account_id=taxable.id, instrument_id=inst.id, txn_type="sell", quantity=150, price=100, amount=15_000,
                          trade_date=sold_on, lineage={"fees": 0.0, "lots": lots}))
        s.add(Transaction(firm_id=firm.id, account_id=taxable.id, instrument_id=inst.id, txn_type="dividend", quantity=0, price=0, amount=2_000, trade_date=today - timedelta(days=60)))
        s.add(Transaction(firm_id=firm.id, account_id=taxable.id, instrument_id=inst.id, txn_type="sell", quantity=10, price=100, amount=1_000,
                          trade_date=today - timedelta(days=20), lineage={}))
        s.add(Transaction(firm_id=firm.id, account_id=taxable.id, instrument_id=inst.id, txn_type="dividend", quantity=0, price=0, amount=9_999, trade_date=today - timedelta(days=400)))
        if ira is not None:
            s.add(Transaction(firm_id=firm.id, account_id=ira.id, instrument_id=inst.id, txn_type="sell", quantity=10, price=100, amount=1_000, trade_date=sold_on,
                              lineage={"lots": [{"acquired_on": "2020-01-01", "quantity": 10, "cost": 100}]}))
            s.add(Transaction(firm_id=firm.id, account_id=ira.id, instrument_id=inst.id, txn_type="dividend", quantity=0, price=0, amount=5_000, trade_date=sold_on))
        await tax_returns.record(s, firm, us.id, by="Test", person_ids=[str(p.id) for p in people][:2], tax_year=2025, filing_status="married_filing_jointly",
                                 agi=800_000, taxable_income=700_000, marginal_rate=0.35, source_document="Form 1040 for 2025, test")
        await s.commit()
        lots_before = (await s.execute(select(func.count(TaxLot.id)))).scalar()
        out = await after_tax.for_household(s, us.id, firm_id=firm.id)
        b = out["book"]
        check("assessed at the return's rates", (out["status"], out["rates"]["return_year"], out["rates"]["long_term"]), ("assessed", 2025, 0.20))
        check("the lot held 800 days is long-term: 100 x 100 less 5,000", b["long_term"], 5_000.0)
        check("the lot held 100 days is short-term: 50 x 100 less 4,000", b["short_term"], 1_000.0)
        check("dividends inside the window only, from the taxable account", b["dividends"], 2_000.0)
        check("a sale with no lots is left out and counted", (b["sales"], b["unlotted"]), (1, 1))
        if ira is not None:
            check("the IRA's sale and dividend are not taxed here", out["accounts"]["sheltered"] >= 1, True)
        t = out["tax"]
        check("the tax: gains at their rates plus 3.8%, dividends as a range",
              (t["tax_low"], t["tax_high"]), (round(1_000 * 0.388 + 5_000 * 0.238 + 2_000 * 0.238, 2), round(1_000 * 0.388 + 5_000 * 0.238 + 2_000 * 0.388, 2)))
        if out["before_tax"] is not None and out["after_tax"]["low"] is not None:
            check("after tax is no more than before", out["after_tax"]["high"] <= out["before_tax"], True)
            check("and the range runs the right way", out["after_tax"]["low"] <= out["after_tax"]["high"], True)
        check("what is not counted is named", "tax_due_when_money_leaves_a_sheltered_account" in out["not_modelled"], True)
        check("nothing in the book changed", (await s.execute(select(func.count(TaxLot.id)))).scalar(), lots_before)

        print("\n=== An asset location move is worth its income at the ordinary rate ===")
        from app.aurea_core.graph import household_brain

        brain = await household_brain(s, us.id, firm_id=firm.id)
        acct = next(a for a in brain["accounts"] if a["id"] == str(taxable.id))
        finding = {"instrument": inst.symbol, "account": acct["name"], "issue": "tax_inefficient_in_taxable", "market_value": 50_000}
        other = {"instrument": inst.symbol, "account": acct["name"], "issue": "growth_in_tax_deferred", "market_value": 60_000}
        rows = await after_tax.location_savings(s, us.id, firm_id=firm.id, findings=[finding, other], accounts=brain["accounts"])
        check("2,000 of income at 35% plus 3.8%", (rows[0]["tax_saving_a_year"], rows[0]["income_last_year"]), (round(2_000 * 0.388, 2), 2_000.0))
        check("a move whose saving comes at withdrawal is not assessed, saying why", (rows[1]["tax_saving_a_year"], "withdrawal" in rows[1]["saving_basis"] or "leaves" in rows[1]["saving_basis"]),
              (None, True))

        print("\n=== The conversation and the tax page ===")
        check("it is a read, and no client holds it", (TOOLS["read_after_tax"].change_state, UserRole.CLIENT in TOOLS["read_after_tax"].roles_required), (ToolChangeState.NO, False))
        read = await ToolExecutors(s, adviser.id, adviser.role, firm.id).read_after_tax({"household_id": str(us.id)})
        check("Astra says the range and why", ("qualified" in read["message"], "estimate" in read["message"]), (True, True))
        from app.aurea_core import tax_intelligence

        page = await tax_intelligence.for_household(s, us.id, firm.jurisdiction, firm_id=firm.id, window=True)
        check("the tax page carries it", page["after_tax"]["status"], "assessed")


async def main() -> int:
    by_hand()
    await seeded()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
