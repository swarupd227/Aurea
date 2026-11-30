"""Prove the GIPS composite engine (L200-5 §2.5): a real per-account return series built
from every monthly price point on file (not just first-vs-last, which is all the existing
book-level number ever computed), seasoning and minimum-size exclusions, asset-weighted
gross return and internal dispersion, an ex-post standard deviation honestly labelled by
how many months it actually used against the GIPS 36-month minimum, and the firm-definition
check catching discretionary AUM that isn't captured in any composite.

Runs against a throwaway SQLite database so it needs no cloud connection.

    python -m tests.verify_composites
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  — registers every table on Base.metadata
from app.aurea_core import composites as engine
from app.core.db import Base, utcnow
from app.models.composites import Composite
from app.models.graph import Account, Mandate
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price
from app.models.tenant import Firm

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = (abs(float(got) - float(want)) < 0.01) if isinstance(want, (int, float)) else got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    wanted = ["firm", "account", "instrument", "price", "holding", "mandate",
              "model_portfolio", "composite", "txn", "tax_lot",   # the return engine reads the ledger
              "ledger_entry",                                     # benchmark changes are read from it
              "benchmark_basis",
              "corporate_action", "corporate_action_entitlement"]  # a split posted before it wrote a ledger line (B-505)
    tables =[Base.metadata.tables[n] for n in wanted]
    async with db.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=tables))
    Session = async_sessionmaker(db, expire_on_commit=False)

    async with Session() as s:
        firm = Firm(id=uuid.uuid4(), name="Test", slug="test")
        model = ModelPortfolio(id=uuid.uuid4(), firm_id=firm.id, name="Growth", benchmark_symbol="BENCH")
        s.add_all([firm, model])
        await s.flush()

        jan, feb, mar = date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31)
        aaa = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="AAA", name="Alpha", asset_class="equity")
        bbb = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="BBB", name="Beta", asset_class="equity")
        bench = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="BENCH", name="Benchmark Index", asset_class="equity")
        s.add_all([aaa, bbb, bench])
        await s.flush()

        # AAA: +10% then +10%. BBB: -10% then -20%. Deliberately different so the latest
        # period's dispersion and the two-period annualised std dev are both non-zero.
        s.add_all([
            Price(firm_id=firm.id, instrument_id=aaa.id, as_of=jan, close=Decimal("100"), source="test", is_real=True),
            Price(firm_id=firm.id, instrument_id=aaa.id, as_of=feb, close=Decimal("110"), source="test", is_real=True),
            Price(firm_id=firm.id, instrument_id=aaa.id, as_of=mar, close=Decimal("121"), source="test", is_real=True),
            Price(firm_id=firm.id, instrument_id=bbb.id, as_of=jan, close=Decimal("100"), source="test", is_real=True),
            Price(firm_id=firm.id, instrument_id=bbb.id, as_of=feb, close=Decimal("90"), source="test", is_real=True),
            Price(firm_id=firm.id, instrument_id=bbb.id, as_of=mar, close=Decimal("72"), source="test", is_real=True),
            Price(firm_id=firm.id, instrument_id=bench.id, as_of=jan, close=Decimal("200"), source="test", is_real=True),
            Price(firm_id=firm.id, instrument_id=bench.id, as_of=mar, close=Decimal("220"), source="test", is_real=True),
        ])
        await s.flush()

        now = utcnow()
        seasoned = now - timedelta(days=200)
        unseasoned = now - timedelta(days=5)

        mandate = Mandate(id=uuid.uuid4(), firm_id=firm.id, name="M1", mandate_type="discretionary",
                          model_portfolio_id=model.id)
        # A discretionary mandate with NO model -> its account should show up as
        # "uncaptured" in the firm-definition check.
        mandate_unmodeled = Mandate(id=uuid.uuid4(), firm_id=firm.id, name="M-unmodeled", mandate_type="discretionary")
        # An ADVISORY mandate on the same model: the client decides, so it is never in the composite.
        mandate_advisory = Mandate(id=uuid.uuid4(), firm_id=firm.id, name="M-advisory", mandate_type="advisory",
                                   model_portfolio_id=model.id)
        s.add_all([mandate, mandate_unmodeled, mandate_advisory])
        await s.flush()

        a1 = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandate.id, name="A1 Seasoned AAA",
                     currency="USD", cash_balance=Decimal("0"), created_at=seasoned)
        a2 = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandate.id, name="A2 Seasoned BBB",
                     currency="USD", cash_balance=Decimal("300"), created_at=seasoned)
        a3 = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandate.id, name="A3 Unseasoned",
                     currency="USD", cash_balance=Decimal("0"), created_at=unseasoned)
        a4 = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandate.id, name="A4 Below Minimum",
                     currency="USD", cash_balance=Decimal("0"), created_at=seasoned)
        a5 = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandate_unmodeled.id, name="A5 Uncaptured",
                     currency="USD", cash_balance=Decimal("5000"), created_at=seasoned)
        a6 = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandate_advisory.id, name="A6 Advisory",
                     currency="USD", cash_balance=Decimal("0"), created_at=seasoned)
        s.add_all([a1, a2, a3, a4, a5, a6])
        await s.flush()

        s.add_all([
            Holding(firm_id=firm.id, account_id=a1.id, instrument_id=aaa.id,
                    quantity=Decimal("100"), market_value=Decimal("12100"), cost_basis=Decimal("10000")),
            Holding(firm_id=firm.id, account_id=a2.id, instrument_id=bbb.id,
                    quantity=Decimal("100"), market_value=Decimal("7200"), cost_basis=Decimal("10000")),
            Holding(firm_id=firm.id, account_id=a3.id, instrument_id=aaa.id,
                    quantity=Decimal("10"), market_value=Decimal("1210"), cost_basis=Decimal("1000")),
            Holding(firm_id=firm.id, account_id=a4.id, instrument_id=aaa.id,
                    quantity=Decimal("1"), market_value=Decimal("121"), cost_basis=Decimal("100")),
            Holding(firm_id=firm.id, account_id=a6.id, instrument_id=bbb.id,
                    quantity=Decimal("500"), market_value=Decimal("36000"), cost_basis=Decimal("50000")),
        ])
        await s.flush()

        print("\n=== account_return_series: real per-account monthly returns, not just first/last ===")
        series_a1 = await engine.account_return_series(s, a1.id)
        check("A1 has two periods (Feb, Mar)", len(series_a1["returns"]), 2)
        check("A1 Feb return = +10%", series_a1["returns"][0], 0.10)
        check("A1 Mar return = +10%", series_a1["returns"][1], 0.10)

        series_a2 = await engine.account_return_series(s, a2.id)
        check("A2 Feb return = -10%", series_a2["returns"][0], -0.10)
        check("A2 Mar return = -20%", series_a2["returns"][1], -0.20)

        print("\n=== composite_months: each month weighted by what each account was worth at its start (B-502) ===")
        combined = engine.composite_months([series_a1, series_a2])
        # Feb: both start at 10000: (+10% and -10%) = 0
        check("Feb weighted composite return", combined[0]["return"], 0.0)
        # Mar: A1 starts at 11000, A2 at 9000: (11000*0.10 + 9000*-0.20) / 20000 = -3.5%
        check("Mar weighted composite return", combined[1]["return"], -0.035)
        check("  weighted by the month's opening values, not today's", combined[1]["assets_at_start"], 20000.0)

        print("\n=== composite_report: seasoning/minimum exclusions, gross return, dispersion, std dev ===")
        composite = Composite(id=uuid.uuid4(), firm_id=firm.id, model_portfolio_id=model.id,
                              name="Growth Composite", inclusion_criteria="All discretionary Growth accounts.",
                              creation_date=date(2020, 1, 1), seasoning_days=90, minimum_account_size=Decimal("1000"),
                              created_at=now - timedelta(days=100))
        # Built today from the same book: every account it found is back-book, so none waits.
        built_today = Composite(id=uuid.uuid4(), firm_id=firm.id, model_portfolio_id=model.id,
                                name="Growth Composite (new)", inclusion_criteria="All discretionary Growth accounts.",
                                creation_date=date(2020, 1, 1), seasoning_days=90, created_at=now + timedelta(seconds=1))
        s.add_all([composite, built_today])
        await s.flush()

        fresh = await engine.composite_report(s, built_today)
        check("a composite built from the existing book includes its accounts at once",
              fresh["accounts_excluded_unseasoned"], [])
        check("  and says when it was built and how long a later account waits",
              (fresh["seasoning_days"], fresh["constructed_on"]), (90, (now + timedelta(seconds=1)).date().isoformat()))

        report = await engine.composite_report(s, composite)
        check("only the two seasoned, above-minimum accounts qualify", report["accounts_included"], 2)
        check("an account opened after the composite was built waits out its seasoning",
              report["accounts_excluded_unseasoned"], ["A3 Unseasoned"])
        check("the below-minimum account is named as excluded", report["accounts_excluded_below_minimum"], ["A4 Below Minimum"])
        check("the advisory account on the same model is not in the composite",
              "A6 Advisory" in [p["account_name"] for p in report["accounts"]], False)
        check("composite assets = A1 + A2 holdings and cash, as the firm check values them",
              report["composite_assets"], 19600.0)
        # The linked months: (1 + 0) * (1 - 0.035) - 1
        check("gross return is the months linked over the window", report["gross_return"], round(-0.035, 4))
        check("the window is stated", (report["window"]["start"], report["window"]["end"], report["window"]["months"]),
              (jan.isoformat(), mar.isoformat(), 2))
        check("under a year it is not annualised", (report["window"]["under_a_year"], report["gross_return_annualised"]),
              (True, None))
        check("the latest month is labelled", (report["latest_month"]["month"], report["latest_month"]["part_month"]),
              ("Mar 2026", False))
        check("net return is honestly absent, not estimated", report["net_return"], None)
        # Over the window: A1 +21%, A2 -28%, equal opening weights: each 24.5 points from the mean
        check("dispersion is over the same window", (report["internal_dispersion"], report["dispersion_accounts"]), (0.245, 2))
        check("ex-post std dev used exactly 2 months", report["ex_post_std_dev"]["months_used"], 2)
        check("2 months does not meet the 36-month GIPS minimum", report["ex_post_std_dev"]["meets_gips_minimum"], False)
        check("std dev of two months is given monthly, not annualised",
              (round(report["ex_post_std_dev"]["value"], 4), report["ex_post_std_dev"]["annualised"]), (0.0175, False))
        check("benchmark resolved from the model's benchmark_symbol", report["benchmark"]["symbol"], "BENCH")
        check("benchmark return computed from real price history", report["benchmark"]["return"], 0.10)
        check("  over the composite's own dates", (report["benchmark"]["start_on"], report["benchmark"]["end_on"]),
              (report["window"]["start"], report["window"]["end"]))
        check("a benchmark never changed discloses no changes", report["benchmark_disclosure"]["changes"], [])
        check("a single index has no blend basis", report["benchmark_disclosure"]["basis"], None)

        print("\n=== a seeded composite states the day it was built, not an earlier one ===")
        from seed.composite_creation_date_backfill import corrected
        from seed.composites_backfill import criteria_for
        seeded = Composite(firm_id=firm.id, model_portfolio_id=model.id, name="Growth Composite",
                           inclusion_criteria=criteria_for("Growth"), creation_date=date(2024, 9, 24),
                           created_at=datetime(2026, 9, 24, 9, tzinfo=timezone.utc))
        check("a seeded composite claiming an earlier date gets the day it was built",
              corrected(seeded, "Growth"), date(2026, 9, 24))
        seeded.creation_date = date(2026, 9, 24)
        check("  and a second run changes nothing", corrected(seeded, "Growth"), None)
        brought_across = Composite(firm_id=firm.id, model_portfolio_id=model.id, name="Legacy",
                                   inclusion_criteria="Our composite since 2019.", creation_date=date(2019, 1, 1),
                                   created_at=datetime(2026, 9, 24, tzinfo=timezone.utc))
        check("a composite a person dated earlier keeps their date", corrected(brought_across, "Growth"), None)

        print("\n=== a benchmark change is disclosed: date, from, to, reason (GIPS) ===")
        from app.models.governance import LedgerEntry
        from app.provenance import ledger
        # One written before the model id was recorded (benchmark_backfill's first run) - matched by name.
        await ledger.append_entry(s, firm_id=firm.id, event_type=engine.BENCHMARK_CHANGED, actor="system",
                                  content={"model": "Growth", "from": None, "to": "BENCH", "reason": "First set."})
        # Another model's change must not appear on this composite.
        await ledger.append_entry(s, firm_id=firm.id, event_type=engine.BENCHMARK_CHANGED, actor="system",
                                  content={"model_id": str(uuid.uuid4()), "model": "Other", "from": "X", "to": "Y",
                                           "reason": "Not this one."})
        changed = await engine.record_benchmark_change(
            s, model, to="BENCH:0.6,AAA:0.4", actor="Admin", reason="Matches the model's targets.")
        check("changing the benchmark reports a change", changed, True)
        check("and sets it", model.benchmark_symbol, "BENCH:0.6,AAA:0.4")
        check("setting it to what it already is changes nothing",
              await engine.record_benchmark_change(s, model, to="BENCH:0.6,AAA:0.4", actor="Admin", reason="again"), False)
        await s.flush()
        report = await engine.composite_report(s, composite)
        d = report["benchmark_disclosure"]
        check("the disclosure names the benchmark as people read it", d["label"], "60% BENCH / 40% AAA")
        check("a blend says how it is computed", (d["basis"] or "").startswith("fixed-weight blend"), True)
        check("both of this model's changes, oldest first, none of the other model's",
              [(c["from_label"], c["to_label"]) for c in d["changes"]],
              [("none", "BENCH"), ("BENCH", "60% BENCH / 40% AAA")])
        check("each carries its reason and who made it",
              [(c["reason"], c["by"]) for c in d["changes"]],
              [("First set.", "system"), ("Matches the model's targets.", "Admin")])
        check("and its date", all(c["date"] for c in d["changes"]), True)
        check("the change is on the hash-chained ledger with the model id",
              any((e.content or {}).get("model_id") == str(model.id) for e in (await s.execute(
                  __import__("sqlalchemy").select(LedgerEntry).where(
                      LedgerEntry.event_type == engine.BENCHMARK_CHANGED))).scalars().all()), True)

        print("\n=== firm_definition_check: catches discretionary AUM not captured in any composite ===")
        fd = await engine.firm_definition_check(s, firm.id)
        check("discretionary AUM includes the 5 discretionary accounts, not the advisory one",
              fd["discretionary_aum"], 12100 + 7200 + 300 + 1210 + 121 + 5000)
        check("composite-eligible AUM excludes the unmodeled mandate's account",
              fd["composite_eligible_aum"], 12100 + 7200 + 300 + 1210 + 121)
        check("uncaptured AUM equals the unmodeled account's value", fd["uncaptured_aum"], 5000.0)
        check("firm definition is not clean", fd["clean"], False)
        check("the composites never hold more than the firm's discretionary assets",
              report["composite_assets"] <= fd["composite_eligible_aum"], True)

        print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
        for f in FAIL:
            print(f"  FAILED: {f}")

    await db.dispose()  # otherwise the process hangs on the open pool at exit
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
