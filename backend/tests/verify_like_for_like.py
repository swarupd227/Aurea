"""Prove B-502 "A composite states its period" and B-503 "Compare like with like" (L200-5 defects E5 and E6).

E5: a composite's "gross return" was its latest month, weighted by today's values, beside a benchmark measured over the
whole window. E6: a price series was set against a return that counts income and called alpha, in any currency, from a
close of any age, with accounts that had no benchmark in the return and out of the blend.

Every figure below is worked by hand. Runs against a throwaway SQLite database.

    python -m tests.verify_like_for_like
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import core as core_api
from app.aurea_core import benchmarks, composites, firm_time, performance
from app.core.db import Base, utcnow
from app.core.tools import TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.benchmarks import BenchmarkBasis
from app.models.composites import Composite
from app.models.enums import UserRole
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, Transaction
from app.models.tenant import Firm

PASS, FAIL = [], []


def check(label: str, got, want, tol: float = 0.0001) -> None:
    number = isinstance(want, float) and isinstance(got, (int, float))
    ok = abs(got - want) < tol if number else got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except (ExecutorError, benchmarks.BenchmarkError) as e:
        check(f"{label} is refused", contains.lower() in str(e).lower(), True)
    else:
        check(f"{label} is refused", "not refused", "refused")


def month_ends(today: date, n: int) -> list[date]:
    """The last days of the n months before today's, oldest first."""
    out, first = [], today.replace(day=1)
    for _ in range(n):
        last = first - timedelta(days=1)
        out.insert(0, last)
        first = last.replace(day=1)
    return out


async def run() -> None:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with db.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(db, expire_on_commit=False)
    try:
        async with Session() as s:
            firm = Firm(id=uuid.uuid4(), name="India Test", slug="in-t", jurisdiction="IN", base_currency="INR")
            other = Firm(id=uuid.uuid4(), name="Other", slug="other", jurisdiction="IN", base_currency="INR")
            s.add_all([firm, other])
            await s.flush()
            users = {}
            for role in (UserRole.RESEARCH_CIO, UserRole.PORTFOLIO_TEAM, UserRole.ADVISER, UserRole.OPERATIONS, UserRole.ADMIN):
                users[role] = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{role.value}@t", full_name=role.value.title(),
                                   role=role, hashed_password="x")
                s.add(users[role])
            await s.flush()
            today = firm_time.today(firm)

            async def instrument(symbol, closes, *, ccy="INR", source="yahoo", real=True, firm_=firm):
                inst = Instrument(id=uuid.uuid4(), firm_id=firm_.id, symbol=symbol, name=f"{symbol} series",
                                  asset_class="equity", currency=ccy)
                s.add(inst)
                await s.flush()
                for d, px in closes:
                    s.add(Price(firm_id=firm_.id, instrument_id=inst.id, as_of=d, close=px, currency=ccy,
                                source=source, is_real=real, created_at=utcnow()))
                await s.flush()
                return inst

            async def model(name, bench=None):
                m = ModelPortfolio(id=uuid.uuid4(), firm_id=firm.id, name=name, benchmark_symbol=bench)
                s.add(m)
                await s.flush()
                return m

            async def household(name):
                h = Household(id=uuid.uuid4(), firm_id=firm.id, name=name)
                s.add(h)
                await s.flush()
                p = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name=f"{name} Person")
                s.add(p)
                await s.flush()
                return h, p

            async def account(name, m, person):
                md = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=person.id, name=name,
                             mandate_type="discretionary", model_portfolio_id=m.id)
                s.add(md)
                await s.flush()
                a = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=md.id, name=name, currency="INR",
                            cash_balance=Decimal(0), created_at=utcnow() - timedelta(days=900))
                s.add(a)
                await s.flush()
                return a

            async def hold(a, inst, qty, value):
                s.add(Holding(firm_id=firm.id, account_id=a.id, instrument_id=inst.id, quantity=Decimal(str(qty)),
                              market_value=Decimal(str(value)), cost_basis=Decimal(str(value))))
                await s.flush()

            def txn(a, inst, kind, qty, price, on, amount=None):
                s.add(Transaction(firm_id=firm.id, account_id=a.id, instrument_id=inst.id, txn_type=kind, quantity=qty,
                                  price=price, amount=amount if amount is not None else qty * price, trade_date=on))

            async def composite(name, m):
                c = Composite(id=uuid.uuid4(), firm_id=firm.id, model_portfolio_id=m.id, name=name, inclusion_criteria="All",
                              creation_date=today, seasoning_days=90, created_at=utcnow())
                s.add(c)
                await s.flush()
                return c

            # ── B-502 ─────────────────────────────────────────────────────────────────────────────
            print("\n=== B-502: the composite's return is the months linked over one stated window ===")
            e0, e1, e2 = month_ends(today, 3)
            days = [e0, e1, e2, today]
            x = await instrument("X", list(zip(days, [100, 110, 121, 121])))
            y = await instrument("Y", list(zip(days, [100, 90, 99, 99])))
            z = await instrument("Z", list(zip(days, [50, 50, 50, 50])))
            await instrument("IDX", list(zip(days, [200, 205, 210, 220])))
            core = await model("Core", "IDX")
            _, p = await household("Composite book")
            a1, a2, a3 = [await account(n, core, p) for n in ("C1", "C2", "C3 joined")]
            await hold(a1, x, 10, 1210)
            await hold(a2, y, 10, 990)
            await hold(a3, z, 10, 500)
            txn(a3, z, "buy", 10, 50, e0 + timedelta(days=10))      # bought inside the first month
            await s.flush()
            comp = await composite("Core Composite", core)
            r = await composites.composite_report(s, comp)
            w = r["window"]
            check("the window opens on the first month-end and closes on the last close", (w["start"], w["end"], w["months"]),
                  (e0.isoformat(), today.isoformat(), 3))
            # Month 1: C1 +10%, C2 -10% on 1000 each; C3 held nothing when it began.  Month 2: (1100*10% + 900*10% + 500*0) / 2500.
            check("month 1 weights by value at its start", (r["months"][0]["return"], r["months"][0]["assets_at_start"],
                                                            r["months"][0]["accounts"]), (0.0, 2000.0, 2))
            check("month 2 likewise: 8% on 2,500", (r["months"][1]["return"], r["months"][1]["assets_at_start"]), (0.08, 2500.0))
            linked = 1.0
            for m in r["months"]:
                linked *= 1 + m["return"]
            check("gross return equals the linked monthly series", r["gross_return"], linked - 1)
            check("  8% over the window, not the latest month's 0%", (r["gross_return"], r["latest_month"]["return"]), (0.08, 0.0))
            check("the latest month is named and marked as part of a month",
                  (r["latest_month"]["month"], r["latest_month"]["part_month"], r["months"][1]["part_month"]),
                  (today.strftime("%b %Y"), True, False))
            check("under a year nothing is annualised", (w["under_a_year"], r["gross_return_annualised"]), (True, None))
            # Over the window C1 +21%, C2 -1%, equal opening values: mean +10%, each 11 points from it.
            check("dispersion is over the same window, on the accounts in every month of it",
                  (r["internal_dispersion"], r["dispersion_accounts"]), (0.11, 2))
            check("  and the account that was not is named", r["accounts_not_in_every_month"], ["C3 joined"])
            check("std dev uses the complete months only, and is monthly under a year",
                  (r["ex_post_std_dev"]["months_used"], r["ex_post_std_dev"]["value"], r["ex_post_std_dev"]["annualised"]),
                  (2, 0.04, False))
            b = r["benchmark"]
            check("the benchmark shares the composite's dates", (b["start_on"], b["end_on"]), (w["start"], w["end"]))
            check("  and its return is over them: 200 to 220", b["return"], 0.10)
            check("  and says it is price only", (b["basis_label"], r["benchmark_disclosure"]["series_basis_label"]),
                  ("price only", "price only"))
            ex = ToolExecutors(s, users[UserRole.RESEARCH_CIO].id, UserRole.RESEARCH_CIO, firm.id)
            said = (await ex.read_composite_report({"composite_id": str(comp.id)}))["message"]
            check("the conversation states the window with the figure",
                  all(t in said for t in (f"from {e0.isoformat()} to {today.isoformat()}", "not annualised", "part month",
                                          "price only")), True)

            print("\n=== B-502: a year or more is annualised, and says so ===")
            ends = month_ends(today, 14)
            u = await instrument("YEAR", [(d, round(100 * 1.01 ** i, 6)) for i, d in enumerate(ends)])
            long_model = await model("Long")
            _, p2 = await household("Long book")
            la = await account("L1", long_model, p2)
            await hold(la, u, 10, 1000)
            r = await composites.composite_report(s, await composite("Long Composite", long_model))
            w = r["window"]
            span = (date.fromisoformat(w["end"]) - date.fromisoformat(w["start"])).days
            check("13 months linked: 1.01 to the 13th", r["gross_return"], 1.01 ** 13 - 1)
            check("annualised over its days", r["gross_return_annualised"], (1.01 ** 13) ** (365 / span) - 1, tol=0.0002)
            check("  and std dev is annualised from twelve months", (w["under_a_year"], r["ex_post_std_dev"]["annualised"]), (False, True))
            check("no benchmark configured gives none and no reason", (r["benchmark"], r["benchmark_disclosure"]["label"]), (None, None))

            print("\n=== B-502: a month with no price breaks the chain; the window is the latest unbroken run ===")
            m = month_ends(today, 6)
            g = await instrument("GAPPY", [(m[0], 100), (m[1], 110), (m[2], 121), (m[4], 150), (m[5], 165)])
            gap_model = await model("Gap")
            _, p3 = await household("Gap book")
            ga = await account("G1", gap_model, p3)
            await hold(ga, g, 10, 1650)
            r = await composites.composite_report(s, await composite("Gap Composite", gap_model))
            check("only the month after the gap is stated", (r["window"]["start"], r["window"]["end"], r["gross_return"]),
                  (m[4].isoformat(), m[5].isoformat(), 0.10))
            check("  and the earlier months left out are counted", r["months_before_a_gap"], 2)

            print("\n=== B-502: stored monthly bars fetched after their month end are that month's end, benchmark included ===")
            bars = [date(2026, 1, 1), date(2026, 2, 1), date(2026, 3, 1)]
            h = await instrument("BARS", list(zip(bars, [100, 110, 121])), source="yahoo_history")
            await instrument("BARIDX", list(zip(bars, [100, 101, 102])), source="yahoo_history")
            bar_model = await model("Bars", "BARIDX")
            _, p4 = await household("Bar book")
            ba = await account("B1", bar_model, p4)
            await hold(ba, h, 10, 1210)
            r = await composites.composite_report(s, await composite("Bar Composite", bar_model))
            check("the window runs month-end to month-end", (r["window"]["start"], r["window"]["end"], r["latest_month"]["month"]),
                  ("2026-01-31", "2026-03-31", "Mar 2026"))
            check("  and the benchmark over the same days", (r["benchmark"]["start_on"], r["benchmark"]["end_on"],
                                                             r["benchmark"]["return"]), ("2026-01-31", "2026-03-31", 0.02))

            last_session = await performance.benchmark_comparison(s, "BARIDX", "2026-01-30", "2026-03-30", firm_id=firm.id)
            check("  a window struck on the last trading day reads the same month-end bars",
                  (last_session["start_on"], last_session["end_on"], last_session["return"]), ("2026-01-31", "2026-03-31", 0.02))

            await instrument("DOLLAR", list(zip(days, [10, 10, 10, 11])), ccy="USD")
            core.benchmark_symbol = "DOLLAR"
            await s.flush()
            r = await composites.composite_report(s, comp)
            check("a USD benchmark beside an INR composite is not measured",
                  (r["benchmark"], r["benchmark_disclosure"]["reasons"]), (None, ["DOLLAR in USD, holdings in INR"]))

            # ── B-503 ─────────────────────────────────────────────────────────────────────────────
            print("\n=== B-503: a price series says price only, and there is no alpha ===")
            inc = await instrument("INC", list(zip(days, [100, 110, 121, 121])))
            await instrument("NIF", list(zip(days, [100, 102, 104, 105])), source="yahoo")
            fam = await model("Family", "NIF")
            hh, person = await household("Mehra")
            main = await account("Main", fam, person)
            await hold(main, inc, 10, 1210)
            txn(main, inc, "dividend", 0, 0, e1 + timedelta(days=5), amount=11)
            await s.flush()

            async def perf():
                return await performance.household_performance(s, hh.id, firm_id=firm.id)

            r = await perf()
            twr = r["twr"]
            b = r["benchmark"]
            check("the benchmark is measured and named price only", (r["benchmark_return"], b["basis_label"], b["parts"][0]["basis_from"]),
                  (0.05, "price only", "feed"))
            check("  in its currency, over its dates", (b["currency"], b["start_on"], b["end_on"]),
                  ("INR", e0.isoformat(), today.isoformat()))
            check("no alpha against a price series", (r["alpha"], any("price only" in x for x in b["alpha_withheld"])), (None, True))
            adviser = ToolExecutors(s, users[UserRole.ADVISER].id, UserRole.ADVISER, firm.id)
            said = (await adviser.read_performance({"household_id": str(hh.id)}))["message"]
            check("the conversation says so", ("price only" in said, "No alpha" in said), (True, True))
            route = await core_api.household_performance(hh.id, user=User(role=UserRole.ADVISER), firm=firm, db=s)
            check("the page's route reads the same", (route["alpha"], route["benchmark"]["basis"]), (None, "price_only"))

            print("\n=== B-503: only a recorded total return carries alpha ===")
            pm = ToolExecutors(s, users[UserRole.PORTFOLIO_TEAM].id, UserRole.PORTFOLIO_TEAM, firm.id)
            ask = {"symbol": "NIF", "basis": "total_return", "document": "Fund factsheet, accumulating plan"}
            for name in ("read_benchmarks", "record_benchmark_basis"):
                check(f"{name} is a tool no client holds", UserRole.CLIENT in TOOLS[name].roles_required, False)
            check("recording stops for a Confirm", TOOLS["record_benchmark_basis"].change_state,
                  ToolChangeState.PAUSE_FOR_CONFIRMATION)
            check("  and only portfolio and research hold it", sorted(str(x.value) for x in TOOLS["record_benchmark_basis"].roles_required),
                  ["portfolio_team", "research_cio"])
            rows = {row["label"]: row["value"] for row in (await pm.preview_change("record_benchmark_basis", ask))["rows"]}
            check("the card names the series, what stands, what it becomes and the document",
                  (rows["Benchmark"], rows["Currency"], rows["Stands"], rows["Becomes"], rows["Document"], rows["Used by"]),
                  ("NIF · NIF series", "INR", "price only", "total return", "Fund factsheet, accumulating plan", "Family"))

            async def records():
                return (await s.execute(select(func.count()).select_from(BenchmarkBasis))).scalar()

            check("showing it writes nothing", await records(), 0)
            for role in (UserRole.ADVISER, UserRole.OPERATIONS, UserRole.ADMIN):
                who = ToolExecutors(s, users[role].id, role, firm.id)
                await refused(f"{role.value} recording", who.record_benchmark_basis(ask), "portfolio team or research")
                await refused(f"{role.value}'s card", who.preview_change("record_benchmark_basis", ask), "portfolio team or research")
            await refused("no document", pm.preview_change("record_benchmark_basis", {**ask, "document": " "}), "name the document")
            await refused("a basis nobody uses", pm.preview_change("record_benchmark_basis", {**ask, "basis": "net"}), "price_only or total_return")
            outsider = ToolExecutors(s, users[UserRole.PORTFOLIO_TEAM].id, UserRole.PORTFOLIO_TEAM, other.id)
            await refused("another firm's series", outsider.preview_change("record_benchmark_basis", ask), "on file")
            check("still nothing written", await records(), 0)
            out = await pm.record_benchmark_basis(ask)
            check("recorded once, on the ledger", (await records(), (await s.execute(select(func.count()).select_from(LedgerEntry).where(
                LedgerEntry.event_type == "benchmark_basis_recorded"))).scalar(), out["basis_label"]), (1, 1, "total return"))
            await refused("the same record again", pm.record_benchmark_basis(ask), "nothing changes")
            r = await perf()
            check("like for like: alpha is the difference", (r["alpha"], r["benchmark"]["alpha_withheld"]), (round(twr - 0.05, 4), []))
            listed = (await adviser.read_benchmarks({}))["benchmarks"]
            nif = next(x for x in listed if x["symbol"] == "NIF")
            check("the benchmarks in use are read with basis, document and models",
                  (nif["basis_label"], nif["document"], nif["used_by"], nif["currency"], nif["last"]),
                  ("total return", "Fund factsheet, accumulating plan", ["Family"], "INR", today.isoformat()))
            check("another firm reads none of it", (await benchmarks.view(s, firm_id=other.id))["benchmarks"], [])
            await asyncio.sleep(0.01)
            await pm.record_benchmark_basis({**ask, "basis": "price_only", "document": "Index methodology"})
            r = await perf()
            check("a later record stands, and the earlier one is kept", (r["benchmark"]["basis"], r["alpha"], await records()),
                  ("price_only", None, 2))
            await asyncio.sleep(0.01)
            await pm.record_benchmark_basis(ask)

            print("\n=== B-503: an account the blend does not cover is named, and there is no alpha ===")
            bare = await model("No benchmark")
            side = await account("Side", bare, person)
            await hold(side, x, 10, 1210)
            r = await perf()
            check("the uncovered account is named", r["benchmark"]["uncovered_accounts"],
                  [{"account": "Side", "why": "no model benchmark"}])
            check("  with the count covered", (r["benchmark"]["accounts_covered"], r["benchmark"]["accounts_in_return"]), (1, 2))
            check("  the benchmark is still shown and alpha is not", (r["benchmark_return"], r["alpha"]), (0.05, None))
            said = (await adviser.read_performance({"household_id": str(hh.id)}))["message"]
            check("  and the conversation names it", "Side (no model benchmark)" in said, True)
            fam.benchmark_symbol = None
            await s.flush()
            r = await perf()
            check("with no benchmark at all every account is named",
                  (r["benchmark"]["label"], [u["account"] for u in r["benchmark"]["uncovered_accounts"]], r["alpha"]),
                  (None, ["Main", "Side"], None))
            check("  said plainly", "No benchmark is recorded" in performance.benchmark_note(r), True)
            bare.benchmark_symbol = fam.benchmark_symbol = "NIF"

            print("\n=== B-503: another currency is not measured ===")
            fam.benchmark_symbol = bare.benchmark_symbol = "DOLLAR"
            await s.flush()
            r = await perf()
            check("USD against INR: no return, no alpha", (r["benchmark_return"], r["alpha"], r["benchmark_unmeasured"]),
                  (None, None, "DOLLAR"))
            check("  and why", r["benchmark"]["reasons"], ["DOLLAR in USD, holdings in INR"])
            fam.benchmark_symbol = bare.benchmark_symbol = "NIF"
            usd = await instrument("USHOLD", list(zip(days, [10, 10, 10, 10])), ccy="USD")
            await hold(side, usd, 10, 100)
            r = await perf()
            check("holdings in two currencies are not compared with one", (r["benchmark_return"], r["benchmark"]["reasons"]),
                  (None, ["NIF in INR, holdings in INR and USD"]))
            await s.delete((await s.execute(select(Holding).where(Holding.instrument_id == usd.id))).scalar_one())
            await s.flush()

            print("\n=== B-503: a stale close measures nothing ===")
            await instrument("STALE", [(e0, 100), (e1, 105)])
            fam.benchmark_symbol = bare.benchmark_symbol = "STALE"
            await s.flush()
            r = await perf()
            check("no close near the window's end: not measured", (r["benchmark_return"], r["alpha"]), (None, None))
            check("  with the last one it has", r["benchmark"]["reasons"],
                  [f"STALE: no close within 5 days of {today.isoformat()}, last before it {e1.isoformat()}"])
            check("  the bare reader refuses it too",
                  await performance.benchmark_return(s, firm.id, "STALE", e0.isoformat(), today.isoformat()), None)
            await instrument("EARLY", [(e0 - timedelta(days=40), 90), (today, 100)])
            check("a start close forty days old is not the start",
                  await performance.benchmark_return(s, firm.id, "EARLY", e0.isoformat(), today.isoformat()), None)
            await instrument("NEAR", [(e0 - timedelta(days=3), 100), (today - timedelta(days=4), 110)])
            near = await performance.benchmark_comparison(s, "NEAR", e0.isoformat(), today.isoformat(), firm_id=firm.id)
            check("closes a few days off are used, and their days are stated",
                  (near["return"], near["start_on"], near["end_on"]),
                  (0.10, (e0 - timedelta(days=3)).isoformat(), (today - timedelta(days=4)).isoformat()))

            print("\n=== B-503: what is not known is not called total return ===")
            await instrument("^LEVEL", list(zip(days, [100, 100, 100, 101])), source="yahoo")
            await instrument("NAV", list(zip(days, [100, 100, 100, 101])), source="amfi")
            await instrument("MADE", list(zip(days, [100, 100, 100, 101])), source="synthetic", real=False)
            for symbol in ("^LEVEL", "NAV"):
                c = await performance.benchmark_comparison(s, symbol, e0.isoformat(), today.isoformat(), firm_id=firm.id)
                check(f"{symbol} with nothing recorded: basis not recorded", c["basis_label"], "basis not recorded")
            await pm.record_benchmark_basis({"symbol": "MADE", "basis": "total_return", "document": "A paper"})
            fam.benchmark_symbol = bare.benchmark_symbol = "MADE"
            await s.flush()
            r = await perf()
            check("a synthetic benchmark is named and carries no alpha",
                  (r["benchmark"]["synthetic_symbols"], r["alpha"]), (["MADE"], None))
            blend = await performance.benchmark_comparison(s, "NIF:0.5,^LEVEL:0.5", e0.isoformat(), today.isoformat(), firm_id=firm.id,
                                                           currencies=["INR"])
            check("a blend with one part not total return is not like for like",
                  (blend["measured"], blend["basis"], blend["not_like_for_like"]),
                  (True, "not_recorded", ["^LEVEL basis not recorded"]))
    finally:
        await db.dispose()


def main() -> int:
    asyncio.run(run())
    print("\n" + "=" * 64)
    print(f"{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
