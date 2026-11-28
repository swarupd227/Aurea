"""The measured historical tracking difference between a restricted mix and the unrestricted model (B-443).

    python -m tests.verify_tracking

Against a throwaway SQLite database: the figures against a series worked by hand; only real history (a synthetic price
fills nothing, a supplied file counts and says so); a short window, an unshared month, an unfilled line, cash, a line in
another currency each not assessed with what is missing; identical mixes give zero; the tool's roles, the firm scope and
the chips on the overlay and IPS results.
"""
from __future__ import annotations

import asyncio
import calendar
import sys
import uuid
from datetime import date, timedelta
from math import sqrt

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  — registers every table on Base.metadata
from app.aurea_core import firm_time, ips, price_history, tracking
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm import follow_ups
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import MarketType, UserRole as R
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import AuditEvent, User
from app.models.portfolio import Instrument, ModelPortfolio, Price, TargetAllocation
from app.models.tenant import Firm

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except ExecutorError as exc:
        check(label, contains in str(exc), True)
    else:
        check(label, "allowed", "refused")


def month_end(today: date, back: int) -> date:
    """The last day of the month `back` months before today's."""
    key = today.year * 12 + today.month - 1 - back
    year, month = key // 12, key % 12 + 1
    return date(year, month, calendar.monthrange(year, month)[1])


def walk(moves: list[float], start: float = 100.0) -> list[float]:
    values = [start]
    for move in moves:
        values.append(values[-1] * (1 + move))
    return values


# Twelve months, worked by hand. The model is 60% BROAD and 40% GILT, the restricted mix 60% SHAR and 40% GILT.
BROAD_MOVES, GILT_MOVES, SHAR_MOVES = [0.02] * 12, [0.01] * 12, [0.04, 0.0] * 6
MODEL_YEAR = 1.016 ** 12 - 1                       # 0.6*2% + 0.4*1% = 1.6% every month
RESTRICTED_YEAR = (1.028 * 1.004) ** 6 - 1         # 2.8% and 0.4% turn about
DISPERSION = 0.012 * sqrt(12 / 11) * sqrt(12)      # differences of +1.2% and -1.2%: mean nil, sample deviation


def pure() -> None:
    print("\n=== By hand ===")
    ends = lambda moves: {1000 + n: (date(2000, 1, 1), v) for n, v in enumerate(walk(moves))}  # noqa: E731
    held = {"B": ends(BROAD_MOVES), "G": ends(GILT_MOVES), "S": ends(SHAR_MOVES)}
    model, restricted = {"B": 0.6, "G": 0.4}, {"S": 0.6, "G": 0.4}
    got = tracking.compare(model, restricted, held)
    check("twelve monthly returns from thirteen month-ends", (got["status"], got["window"]["months"], got["shared_month_ends"]),
          ("measured", 12, 13))
    check("the model's year", abs(got["model_return_annual"] - MODEL_YEAR) < 1e-6, True)
    check("the restricted mix's year", abs(got["restricted_return_annual"] - RESTRICTED_YEAR) < 1e-6, True)
    check("the difference is restricted less model", abs(got["difference_annual"] - (RESTRICTED_YEAR - MODEL_YEAR)) < 1e-6, True)
    check("the dispersion", (abs(got["dispersion_annual"] - DISPERSION) < 1e-6, round(got["dispersion_annual"], 6)), (True, 0.043418))
    check("month by month", [(m["model"], m["restricted"], m["difference"]) for m in got["months"][:2]],
          [(0.016, 0.028, 0.012), (0.016, 0.004, -0.012)])
    check("the extremes", (got["worst_month"], got["best_month"], got["months_behind"], got["difference_month_mean"]),
          (-0.012, 0.012, 6, 0.0))
    same = tracking.compare(model, model, held)
    check("identical weights give nil", (same["difference_annual"], same["dispersion_annual"], same["difference_total"]), (0.0, 0.0, 0.0))
    short = tracking.compare(model, restricted, {**held, "S": {k: v for k, v in held["S"].items() if k > 1000}})
    check("eleven returns are not enough", (short["status"], short["shared_month_ends"], "13 are needed" in short["reason"]),
          ("not_assessed", 12, True))
    long = {i: {2000 + n: (date(2000, 1, 1), v) for n, v in enumerate(walk(m * 3))} for i, m in
            (("B", BROAD_MOVES), ("G", GILT_MOVES), ("S", SHAR_MOVES))}
    gap = {**long, "G": {k: v for k, v in long["G"].items() if k != 2020}}
    got = tracking.compare(model, restricted, gap)
    check("a gap is not stepped over: the latest long enough run", (got["window"]["months"], got["window"]["left_out"]), (15, 20))
    recent = {**long, "G": {k: v for k, v in long["G"].items() if k != 2030}}
    got = tracking.compare(model, restricted, recent)
    check("a short run after a gap falls back to the earlier one", (got["window"]["months"], got["window"]["left_out"]), (29, 6))


async def main() -> int:
    pure()
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)

        async with Session() as s:
            firm = Firm(id=uuid.uuid4(), name="T", slug="t", base_currency="INR", jurisdiction="NZ")
            other = Firm(id=uuid.uuid4(), name="O", slug="o", base_currency="INR", jurisdiction="NZ")
            s.add_all([firm, other])
            await s.flush()
            today = firm_time.today(firm)

            users = {}
            for role in (R.ADVISER, R.OPERATIONS, R.RESEARCH_CIO, R.COMPLIANCE, R.CLIENT):
                users[role] = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{role.value}@t", full_name=role.value, role=role,
                                   hashed_password="x")
                s.add(users[role])
            await s.flush()
            ex = lambda role, f=firm: ToolExecutors(s, users[role].id, role, f.id)  # noqa: E731
            adviser = ex(R.ADVISER)

            async def inst(sym, cls, moves=None, currency="INR", real=True, source="amfi"):
                i = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=sym, name=f"{sym} invented fund", asset_class=cls,
                               market_type=MarketType.PUBLIC, currency=currency, values_tags={})
                s.add(i)
                await s.flush()
                if moves is not None:
                    values = walk(moves)
                    for n, value in enumerate(values):
                        s.add(Price(firm_id=firm.id, instrument_id=i.id, as_of=month_end(today, len(values) - n), close=round(value, 6),
                                    currency=currency, source=source, is_real=real))
                await s.flush()
                return i

            broad = await inst("BROAD", "equity", BROAD_MOVES)
            gilt = await inst("GILT", "fixed_income", GILT_MOVES)
            await inst("SHAR", "equity", SHAR_MOVES)
            await inst("SYNTH", "equity", SHAR_MOVES, real=False, source="synthetic")
            await inst("SHORT", "equity", SHAR_MOVES[:5])
            await inst("USDSUB", "equity", SHAR_MOVES, currency="USD")
            await inst("FILED", "equity")

            async def model_of(name, lines):
                m = ModelPortfolio(id=uuid.uuid4(), firm_id=firm.id, name=name, drift_band=0.05)
                s.add(m)
                await s.flush()
                s.add_all([TargetAllocation(firm_id=firm.id, model_id=m.id, asset_class=c, target_weight=w,
                                            instrument_id=i.id if i else None) for c, w, i in lines])
                await s.flush()
                return m

            core = await model_of("Core 60/40", (("equity", 0.6, broad), ("fixed_income", 0.4, gilt)))
            cashed = await model_of("With cash", (("equity", 0.6, broad), ("fixed_income", 0.3, gilt), ("cash", 0.1, None)))

            async def client_of(name, model, restricted=None, substitute=None):
                h = Household(id=uuid.uuid4(), firm_id=firm.id, name=name)
                s.add(h)
                await s.flush()
                p = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name=name)
                s.add(p)
                await s.flush()
                m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=p.id, name=f"{name} mandate", mandate_type="discretionary",
                            suitability={"risk_profile": "balanced", "capacity_for_loss": "high"}, constraints={},
                            model_portfolio_id=model.id)
                s.add(m)
                await s.flush()
                s.add(Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m.id, name=f"{name} A/C", currency="INR", cash_balance=1000))
                await s.flush()
                if restricted:
                    await ips.record(s, m.id, firm_id=firm.id, accepted_on=today - timedelta(days=30), document="Signed IPS, test",
                                     by="adviser@t", role="adviser", restricted=restricted,
                                     substitutions=[f"{restricted[0]} -> {substitute}"] if substitute else None)
                await s.flush()
                return h, m

            amina, amina_m = await client_of("Amina", core, ["BROAD"], "SHAR")
            _, plain_m = await client_of("Plain", core)
            _, idle_m = await client_of("Idle", core, ["SYNTH"])
            _, bare_m = await client_of("Bare", core, ["BROAD"])
            _, synth_m = await client_of("Synth", core, ["BROAD"], "SYNTH")
            _, short_m = await client_of("Short", core, ["BROAD"], "SHORT")
            _, usd_m = await client_of("Usd", core, ["BROAD"], "USDSUB")
            _, cash_m = await client_of("Cash", cashed, ["BROAD"], "SHAR")
            _, same_cash_m = await client_of("Samecash", cashed)
            _, filed_m = await client_of("Filed", core, ["BROAD"], "FILED")
            await s.commit()

            cost = lambda m, f=firm: tracking.restriction_cost(s, m.id, firm_id=f.id)  # noqa: E731
            count = lambda t: s.execute(select(func.count()).select_from(t))  # noqa: E731
            before = [(await count(t)).scalar() for t in (LedgerEntry, AuditEvent, Price)]

            print("\n=== Measured from what is held ===")
            got = await cost(amina_m)
            check("measured over the twelve months", (got["status"], got["window"]["months"], got["window"]["to_on"], got["history_stale"]),
                  ("measured", 12, month_end(today, 1).isoformat(), False))
            check("matching the hand figures (prices held to six places)",
                  (abs(got["difference_annual"] - (RESTRICTED_YEAR - MODEL_YEAR)) < 1e-5, abs(got["dispersion_annual"] - DISPERSION) < 1e-5),
                  (True, True))
            check("each line with its weights and history", [(x["symbol"], x["model_weight"], x["restricted_weight"], x["month_ends"], x["missing"])
                                                             for x in got["lines"]],
                  [("BROAD", 0.6, 0.0, 13, None), ("GILT", 0.4, 0.4, 13, None), ("SHAR", 0.0, 0.6, 13, None)])
            check("coverage is all of both sides", got["covered"], {"model": 1.0, "restricted": 1.0})
            check("said as the past", ("not a forecast" in tracking.said(got), got["missing"]), (True, []))

            print("\n=== The same mix ===")
            for label, m in (("no restriction", plain_m), ("a restriction that rules nothing out", idle_m),
                             ("the same mix with cash in it", same_cash_m)):
                got = await cost(m)
                check(label, (got["status"], got["difference_annual"], got["dispersion_annual"], got["window"]), ("same_mix", 0.0, 0.0, None))

            print("\n=== Not assessed, with what is missing ===")
            got = await cost(bare_m)
            check("a line nothing fills", (got["status"], got["missing"], got.get("difference_annual")),
                  ("not_assessed", ["Nothing fills the 60.0% of equity in place of BROAD, so it has no return"], None))
            got = await cost(synth_m)
            check("a synthetic price is no history", (got["status"], got["missing"], got["covered"]),
                  ("not_assessed", ["SYNTH: no real price history"], {"model": 1.0, "restricted": 0.4}))
            got = await cost(short_m)
            check("a short window", (got["status"], "SHORT: 6 month-end(s) held" in got["reason"], got.get("difference_annual")),
                  ("not_assessed", True, None))
            got = await cost(usd_m)
            check("another currency", (got["status"], got["missing"]),
                  ("not_assessed", ["USDSUB: priced in USD, not INR, and no exchange rate history is read"]))
            got = await cost(cash_m)
            check("cash has no price history", (got["status"], got["missing"]),
                  ("not_assessed", ["10.0% cash: held as cash, so no price history"]))
            check("reading wrote nothing", [(await count(t)).scalar() for t in (LedgerEntry, AuditEvent, Price)], before)
            check("another firm's mandate is none", await cost(amina_m, other), None)

            print("\n=== History a person loaded from a file ===")
            got = await cost(filed_m)
            check("nothing held yet", got["missing"], ["FILED: no real price history"])
            values = walk(SHAR_MOVES)
            text = "symbol,date,close\n" + "".join(f"FILED,{month_end(today, 13 - n).isoformat()},{v:.6f}\n" for n, v in enumerate(values))
            await price_history.load(s, firm.id, by=users[R.OPERATIONS], role=str(R.OPERATIONS), text=text, source_note="Test file")
            got = await cost(filed_m)
            check("the file's points are read and counted", (got["status"], [x["from_file"] for x in got["lines"] if x["symbol"] == "FILED"]),
                  ("measured", [13]))
            check("with the same figures", abs(got["dispersion_annual"] - DISPERSION) < 1e-5, True)

            print("\n=== The tool ===")
            tool = TOOLS["read_restriction_cost"]
            check("reads only", tool.change_state, ToolChangeState.NO)
            check("neither a client nor research holds it", [r for r in (R.CLIENT, R.RESEARCH_CIO) if "read_restriction_cost" in tools_for_role(r)], [])
            check("an adviser does", "read_restriction_cost" in tools_for_role(R.ADVISER), True)
            for role in (R.CLIENT, R.RESEARCH_CIO):
                await refused(f"the executor refuses {role.value}", ex(role).read_restriction_cost({"mandate_id": str(amina_m.id)}),
                              "advisory team")
            await refused("it needs a mandate or a household", adviser.read_restriction_cost({}), "mandate_id or a household_id")
            await refused("another firm's mandate", ex(R.ADVISER, other).read_restriction_cost({"mandate_id": str(amina_m.id)}), "not found")
            await refused("another firm's household", ex(R.ADVISER, other).read_restriction_cost({"household_id": str(amina.id)}), "not found")
            result = await adviser.read_restriction_cost({"household_id": str(amina.id)})
            check("a household's mandates", (result["view"], [r["status"] for r in result["mandates"]]), ("restriction_cost", ["measured"]))
            check("the message gives the window and the figures", all(x in result["message"] for x in (
                "measured over 12 months", "4.34% annualised dispersion", "not a forecast")), True)
            next_ = follow_ups.derive(R.ADVISER, [{"tool_key": "read_restriction_cost", "inputs": {}, "result": result}])
            check("a next step is offered", "Show the values overlay for Amina mandate." in next_, True)

            print("\n=== On the overlay and IPS results ===")
            view = await adviser.read_overlay({"mandate_id": str(amina_m.id)})
            check("the overlay carries it", (view["restriction_cost"]["status"], "measured over 12 months" in view["message"]), ("measured", True))
            view = await ex(R.COMPLIANCE).read_ips_monitoring({"mandate_id": str(amina_m.id)})
            check("one mandate's IPS reading carries it", view["restriction_cost"]["status"], "measured")
            view = await adviser.read_overlay({"mandate_id": str(plain_m.id)})
            check("an unrestricted mandate shows none on the overlay", view["restriction_cost"], None)
            view = await adviser.read_ips_monitoring({"mandate_id": str(plain_m.id)})
            check("nor on the IPS", "restriction_cost" in view, False)
            view = await adviser.record_ips({"mandate_id": str(plain_m.id), "accepted_on": today.isoformat(), "document": "Signed IPS 2, test",
                                             "targets": ["equity 60", "fixed_income 40"], "drift_band": 5, "restricted": ["BROAD"]})
            check("recording a restriction shows it", (view["restriction_cost"]["status"], view["restriction_cost"]["policy_version"]),
                  ("not_assessed", 1))
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
