"""Prove the workings behind the planning returns (B-428, L200-3 India sections 2 and 10).

  - a class's return is the stated arithmetic only while every component is on file; with one missing the return in
    use stands and a read says which; while built it is not typed over, by research or the administrator;
  - every component, multiple and cross-check carries a source and a date, and nothing is supplied;
  - the valuation sensitivity runs only the exit multiples a person states, matches a hand calculation, and writes
    nothing; a household's goal likelihoods are read by those who read its plan;
  - a vintage is dated, needs a methodology note, is unique in the firm, and is read frozen;
  - a cross-check is shown and changes no projection;
  - in India a platform figure says it is not Indian; a firm elsewhere reads exactly as before;
  - the demonstration firm records one labelled vintage that moves no figure, never over a person's.

Runs against throwaway SQLite databases; no network and no model.

    python -m tests.verify_cma_build_up
"""
from __future__ import annotations

import asyncio
import copy
import logging
import sys
import uuid
from datetime import timedelta
from pathlib import Path

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import assumptions, cma_build_up as cma, firm_time, goal_tradeoff, planning, platform_admin
from app.aurea_core.graph import household_brain
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState, anthropic_tool_schema, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.assumptions import AssumptionSetVersion
from app.models.engagement import Task
from app.models.enums import UserRole as R
from app.models.graph import Goal, Household, Person
from app.models.identity import AuditEvent, User
from app.models.tenant import Firm

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
SRC = "Test source, a research note"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f": got {got!r}, want {want!r}"))


async def refused(label: str, coro, said: str = "", exc=(assumptions.AssumptionError, ExecutorError)) -> None:
    try:
        await coro
        check(label, "allowed", "refused")
    except exc as e:
        check(label, said.lower() in str(e).lower(), True)
        if said.lower() not in str(e).lower():
            print(f"         said: {e}")


def fig(out: dict, key: str) -> dict:
    return next(f for f in out["figures"] if f["key"] == key)


def build_of(out: dict, cls: str) -> dict:
    return next(b for b in out["build_up"] if b["class"] == cls)


async def person(s, firm, role: R, name: str) -> User:
    u = User(firm_id=firm.id, email=f"{name.lower().replace(' ', '.')}@cma.test", full_name=name, role=role,
             is_active=True, hashed_password="x")
    s.add(u)
    await s.flush()
    return u


async def make_firm(s, jurisdiction: str, slug: str) -> Firm:
    firm = Firm(slug=slug, name=slug, jurisdiction=jurisdiction, regulator="SEBI" if jurisdiction == "IN" else "SEC",
                base_currency="INR" if jurisdiction == "IN" else "USD", settings={}, model_config_json={}, branding={})
    s.add(firm)
    await s.flush()
    return firm


async def household(s, firm, today) -> Household:
    """One household with money in equity and debt and two goals, so a return moves a likelihood."""
    from app.models.graph import Account, Mandate
    from app.models.portfolio import Holding, Instrument
    from app.models.enums import AssetClass, MandateType

    home = Household(firm_id=firm.id, name="The Test Household", values={})
    s.add(home)
    await s.flush()
    who = Person(firm_id=firm.id, household_id=home.id, full_name="Asha Test", profile={})
    s.add(who)
    await s.flush()
    mandate = Mandate(firm_id=firm.id, person_id=who.id, name="Asha", mandate_type=MandateType.ADVISORY, suitability={}, constraints={})
    s.add(mandate)
    await s.flush()
    account = Account(firm_id=firm.id, mandate_id=mandate.id, name="Asha account", currency=firm.base_currency, cash_balance=0)
    s.add(account)
    await s.flush()
    for symbol, cls, value in (("EQ", AssetClass.EQUITY, 7_000_000), ("DEBT", AssetClass.FIXED_INCOME, 3_000_000)):
        inst = Instrument(firm_id=firm.id, symbol=symbol, name=symbol, asset_class=cls, currency=firm.base_currency, values_tags={})
        s.add(inst)
        await s.flush()
        s.add(Holding(firm_id=firm.id, account_id=account.id, instrument_id=inst.id, quantity=1, market_value=value,
                      cost_basis=value, lineage={}, confidence=1.0))
    for name, target, years in (("Home", 14_000_000, 7), ("Retirement", 30_000_000, 15)):
        s.add(Goal(firm_id=firm.id, household_id=home.id, person_id=who.id, name=name, kind="other", target_amount=target,
                   target_date=today + timedelta(days=int(365.25 * years)), assumptions={}))
    await s.flush()
    return home


async def snapshot(s, firm) -> tuple:
    counts = []
    for model in (AssumptionSetVersion, Task, AuditEvent, Goal):
        counts.append((await s.execute(select(func.count()).select_from(model))).scalar_one())
    return (copy.deepcopy(firm.settings), tuple(counts), len(s.new), len(s.dirty), len(s.deleted))


async def main_checks() -> None:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with db.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            firm = await make_firm(s, "IN", "cma-in")
            us = await make_firm(s, "US", "cma-us")
            today = firm_time.today(firm)
            on = today.isoformat()
            research = await person(s, firm, R.RESEARCH_CIO, "Rina Research")
            portfolio = await person(s, firm, R.PORTFOLIO_TEAM, "Pat Portfolio")
            adviser = await person(s, firm, R.ADVISER, "Ada Adviser")
            admin = await person(s, firm, R.ADMIN, "Alex Admin")
            client = await person(s, firm, R.CLIENT, "Cleo Client")
            us_research = await person(s, us, R.RESEARCH_CIO, "Uma Research")
            home = await household(s, firm, today)
            await s.commit()

            def part(component, value, source=SRC, as_of=on):
                return {"component": component, "value": value, "source": source, "as_of": as_of}

            async def rec(who=research, **kw):
                kw.setdefault("changes", None)
                kw.setdefault("reason", "Committee review")
                return await assumptions.record(s, kw.pop("firm", firm), who, **kw)

            async def likelihoods() -> list:
                brain = await household_brain(s, home.id, firm_id=firm.id)
                return [g["success_probability"] for g in goal_tradeoff.likelihoods(brain, today)["goals"]]

            print("\n=== Before anything is recorded ===")
            out = await assumptions.read(s, firm)
            check("two classes can be built, neither is", [(b["class"], b["recorded"], b["complete"], b["uses"]) for b in out["build_up"]],
                  [("equity", False, False, "existing figure"), ("fixed_income", False, False, "existing figure")])
            check("no component carries a value", {c["value"] for b in out["build_up"] for c in b["components"]}, {None})
            check("no vintage, note or cross-check", (out["vintage"]["vintage"], out["vintage"]["latest_named"], out["methodology"], out["cross_checks"]),
                  (None, None, None, []))
            check("India's healthcare inflation says it is not Indian", fig(out, "inflation.healthcare").get("not_local"), "platform, not Indian")
            check("so do gold's return and volatility, in the class that carries it",
                  [(fig(out, k).get("not_local"), fig(out, k).get("carries")) for k in ("return.commodity", "volatility.commodity")],
                  [("platform, not Indian", "gold")] * 2)
            check("a market suggestion is not marked", fig(out, "return.equity").get("not_local"), None)
            check("a policy line is not marked", fig(out, "success_target.goals").get("not_local"), None)
            abroad = await assumptions.read(s, us)
            check("a US firm's figures carry nothing new", sorted({k for f in abroad["figures"] for k in f}),
                  ["key", "label", "source", "unit", "value", "whose"])
            check("and are the platform's, as before", [fig(abroad, k)["value"] for k in ("return.equity", "return.fixed_income", "return.commodity", "inflation.healthcare")],
                  [0.075, 0.035, 0.04, 0.05])

            print("\n=== Who may ===")
            check("recording stays research's and the portfolio team's", TOOLS["record_assumption_set"].roles_required, {R.RESEARCH_CIO, R.PORTFOLIO_TEAM})
            check("and pauses for a Confirm", TOOLS["record_assumption_set"].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
            check("the sensitivity changes nothing", TOOLS["read_valuation_sensitivity"].change_state, ToolChangeState.NO)
            offered = set(tools_for_role(R.CLIENT)) | set(CLIENT_TOOLS)
            check("a client has none of the three", offered & {"read_assumption_set", "record_assumption_set", "read_valuation_sensitivity"}, set())
            schema = anthropic_tool_schema(TOOLS["record_assumption_set"])["input_schema"]
            check("the tool takes the workings", sorted(schema["properties"]),
                  sorted(["changes", "components", "cross_checks", "methodology", "reason", "vintage", "vintage_on"]))
            check("and requires only the reason", schema["required"], ["reason"])
            await refused("an adviser records no component", assumptions.prepare(
                s, firm, adviser, changes=None, reason="r", components=[part("equity.dividend_yield", 0.02)]), "research")
            await refused("nor does the administrator", assumptions.prepare(
                s, firm, admin, changes=None, reason="r", vintage="v1", vintage_on=on, methodology="m"), "research")

            print("\n=== What a component needs ===")
            for label, comp, said in (
                    ("a known component", part("equity.momentum", 0.01), "no return component"),
                    ("a value", {"component": "equity.dividend_yield", "source": SRC, "as_of": on}, "needs a number"),
                    ("a value in bounds", part("equity.dividend_yield", 2), "between"),
                    ("a source", part("equity.dividend_yield", 0.02, source=" "), "source"),
                    ("a date", part("equity.dividend_yield", 0.02, as_of=None), "date"),
                    ("a date not after today", part("equity.dividend_yield", 0.02, as_of=(today + timedelta(days=1)).isoformat()), "after today"),
                    ("something to withdraw", {"component": "equity.dividend_yield", "withdraw": True}, "nothing to withdraw")):
                await refused(label, assumptions.prepare(s, firm, research, changes=None, reason="r", components=[comp]), said)
            await refused("each component once", assumptions.prepare(
                s, firm, research, changes=None, reason="r", components=[part("equity.dividend_yield", 0.02)] * 2), "twice")
            await refused("and something to record", assumptions.prepare(s, firm, research, changes=None, reason="r"), "at least one")
            await refused("a reason still", assumptions.prepare(
                s, firm, research, changes=None, reason=" ", components=[part("equity.dividend_yield", 0.02)]), "reason")

            print("\n=== A missing component leaves the old figure ===")
            before_likelihoods = await likelihoods()
            got = await rec(components=[part("equity.gdp_growth", 0.13), part("equity.dividend_yield", 0.015)])
            await s.commit()
            check("version 1 is recorded", got["version"], 1)
            check("the equity return stands as it was", (fig(got, "return.equity")["value"], fig(got, "return.equity")["whose"]), (0.11, "market"))
            b = build_of(got, "equity")
            check("the read says which, and what is missing", (b["uses"], b["complete"], b["built"], b["missing"]),
                  ("existing figure", False, None, ["Valuation change, a year"]))
            check("nothing was written to the capital market table", (firm.settings or {}).get("cmas"), None)
            check("no household was measured, since no figure moved", got["recorded"]["refresh"], {"run": False})
            check("and no figure is named as changed", got["recorded"]["changed"], [])
            check("each component keeps its source and date",
                  [(c["source"], c["as_of"]) for c in b["components"] if c["value"] is not None], [(SRC, on)] * 2)

            print("\n=== All components: the return is the arithmetic ===")
            card = await ToolExecutors(s, research.id, research.role, firm.id).preview_change(
                "record_assumption_set", {"components": [part("equity.valuation_change", -0.02)], "reason": "Multiple above its history"})
            rows = {r["label"]: r["value"] for r in card["rows"]}
            check("the card shows the component and its date", rows.get("Equity, valuation change, a year"), f"not recorded → -2%, as of {on}")
            check("and the return it builds", rows.get("Expected return, equity"), "11% → 12.5%")
            check("with the arithmetic as the source", "Built from components" in rows.get("Source", ""), True)
            check("the card wrote nothing", (await assumptions.latest(s, firm.id)).version, 1)
            got = await rec(components=[part("equity.valuation_change", -0.02)])
            await s.commit()
            check("growth + yield + valuation change, exactly", fig(got, "return.equity")["value"], round(0.13 + 0.015 - 0.02, 6))
            check("it is the firm's, and says it is built", (fig(got, "return.equity")["whose"], fig(got, "return.equity")["source"]),
                  ("firm", "Built from components: nominal gdp growth captured by listed earnings 13% + dividend yield 1.5% + valuation change, a year -2%"))
            check("the engines read it", planning.assumption_set(firm.settings, "IN")["cma"]["equity"], [0.125, 0.16])
            check("volatility is untouched", fig(got, "volatility.equity")["whose"], "platform")
            check("the read says from components", build_of(got, "equity")["uses"], "components")
            check("the households were measured", got["recorded"]["refresh"]["run"], True)
            check("and the goals run on it", await likelihoods() != before_likelihoods, True)

            got = await rec(who=portfolio, components=[part("fixed_income.yield_to_maturity", 0.081), part("fixed_income.expenses", 0.006),
                                                       part("fixed_income.credit_losses", 0.004)])
            await s.commit()
            check("debt is yield less expenses less credit losses", fig(got, "return.fixed_income")["value"], 0.071)
            check("version 1 still holds its own two components", sorted((await s.execute(select(AssumptionSetVersion).where(
                AssumptionSetVersion.firm_id == firm.id, AssumptionSetVersion.version == 1))).scalar_one().components["equity"]),
                ["dividend_yield", "gdp_growth"])

            print("\n=== A built return is not typed over ===")
            typed = [{"figure": "return.equity", "value": 0.09, "source": SRC}]
            await refused("research is told to change a component", assumptions.prepare(s, firm, research, changes=typed, reason="r"), "built from its components")
            await refused("the administrator's tool too", platform_admin.set_cma(s, firm, admin, asset_class="equity", expected_return=0.09),
                          "built from its components", exc=platform_admin.AdminError)
            try:
                platform_admin.prepare_cma(firm, asset_class="equity", expected_return=0.09)
                check("and gets no card for it", "card", "refused")
            except platform_admin.AdminError:
                check("and gets no card for it", "refused", "refused")
            table = {k: list(v) for k, v in firm.settings["cmas"].items() if k != "equity"}
            await refused("nor by leaving it out of the table", platform_admin.set_cmas(s, firm, admin, table),
                          "built from its components", exc=platform_admin.AdminError)
            check("the settings are untouched by a refusal", firm.settings["cmas"]["equity"], [0.125, 0.16])
            await platform_admin.set_cma(s, firm, admin, asset_class="equity", volatility=0.18, reason="Volatility only")
            await s.commit()
            out = await assumptions.read(s, firm)
            check("the administrator may still set volatility, and the build-up is carried",
                  (fig(out, "volatility.equity")["value"], build_of(out, "equity")["uses"]), (0.18, "components"))
            got = await rec(components=[part("equity.dividend_yield", 0.02, source="Newer research note")])
            await s.commit()
            check("changing a component rebuilds the return", fig(got, "return.equity")["value"], 0.13)
            await refused("the same component again is no change", assumptions.prepare(
                s, firm, research, changes=None, reason="r", components=[part("equity.dividend_yield", 0.02, source="Newer research note")]), "already recorded")

            print("\n=== Vintage and methodology ===")
            await refused("a vintage needs a note", assumptions.prepare(s, firm, research, changes=None, reason="r", vintage="2027.1", vintage_on=on), "methodology")
            await refused("and a date", assumptions.prepare(s, firm, research, changes=None, reason="r", vintage="2027.1", methodology="m"), "date")
            await refused("a date alone names nothing", assumptions.prepare(s, firm, research, changes=None, reason="r", methodology="m", vintage_on=on), "name")
            await refused("a short name", assumptions.prepare(s, firm, research, changes=None, reason="r", methodology="m", vintage="x" * 25, vintage_on=on), "24")
            before_likelihoods = await likelihoods()
            got = await rec(vintage="2027.1", vintage_on=on, methodology="Building blocks, reviewed by the committee.")
            await s.commit()
            named = got["version"]
            check("a vintage is recorded with no figure moving", (got["recorded"]["vintage"], got["recorded"]["refresh"]), ("2027.1", {"run": False}))
            check("it stands, dated", (got["vintage"]["vintage"], got["vintage"]["vintage_on"]), ("2027.1", on))
            check("the note names the version that stated it", got["methodology"]["stated_in"], named)
            check("projections are the same", await likelihoods(), before_likelihoods)
            await refused("a name is used once, whatever its case", assumptions.prepare(
                s, firm, research, changes=None, reason="r", vintage="2027.1", vintage_on=on), "already has a vintage")
            other = await rec(who=us_research, firm=us, vintage="2027.1", vintage_on=firm_time.today(us).isoformat(),
                              methodology="Another firm's note.")
            check("another firm may use the same name", other["recorded"]["vintage"], "2027.1")

            print("\n=== Cross-checks are shown and never used ===")
            await refused("a known figure", assumptions.prepare(s, firm, research, changes=None, reason="r", cross_checks=[
                {"figure": "return.gold", "value": 0.1, "source": SRC, "as_of": on}]), "no planning figure")
            await refused("a source", assumptions.prepare(s, firm, research, changes=None, reason="r", cross_checks=[
                {"figure": "return.equity", "value": 0.1, "as_of": on}]), "source")
            await refused("a date", assumptions.prepare(s, firm, research, changes=None, reason="r", cross_checks=[
                {"figure": "return.equity", "value": 0.1, "source": SRC}]), "date")
            settings_before = {k: v for k, v in firm.settings.items() if k != "assumption_version"}
            got = await rec(cross_checks=[{"figure": "return.equity", "value": 0.02, "source": "Test house, long-term view", "as_of": on}])
            await s.commit()
            c = got["cross_checks"][0]
            check("shown beside the figure in use, with the gap", (c["in_use"], c["value"], c["difference"], c["used"]), (0.13, 0.02, 0.11, False))
            check("the return is still the firm's", fig(got, "return.equity")["value"], 0.13)
            check("no setting an engine reads changed", {k: v for k, v in firm.settings.items() if k != "assumption_version"}, settings_before)
            check("no projection changed", await likelihoods(), before_likelihoods)
            check("the vintage still stands: no figure or component changed", got["vintage"]["vintage"], "2027.1")
            got = await rec(cross_checks=[{"figure": "return.equity", "source": "test house, long-term view", "withdraw": True}])
            await s.commit()
            check("a cross-check can be withdrawn", got["cross_checks"], [])

            print("\n=== The read of a vintage ===")
            got = await rec(components=[part("equity.starting_multiple", 22.0)])
            check("a starting multiple alone moves no return", (got["recorded"]["changed"], fig(got, "return.equity")["value"]), ([], 0.13))
            await s.commit()
            standing = await cma.standing_vintage(s, firm_id=firm.id)
            check("a changed component means the figures are no longer the vintage", (standing["vintage"], standing["latest_named"]["vintage"], standing["latest_named"]["version"]),
                  (None, "2027.1", named))
            await rec(changes=[{"figure": "return.cash", "value": 0.06, "source": SRC}])
            await s.commit()
            frozen = await cma.vintage(s, firm_id=firm.id, label="2027.1")
            check("a vintage reads as it was recorded",
                  (frozen["version"], frozen["figures"]["return.equity"], frozen["figures"]["return.cash"], "starting_multiple" in frozen["components"]["equity"], frozen["current"]),
                  (named, 0.13, 0.055, False, False))
            check("with its note and who recorded it", (frozen["methodology"], frozen["recorded_by"]), ("Building blocks, reviewed by the committee.", "Rina Research"))
            check("one the firm never named is none", await cma.vintage(s, firm_id=firm.id, label="1999.1"), None)
            check("the list is the firm's own", [v["vintage"] for v in await cma.vintages(s, firm_id=firm.id)], ["2027.1"])
            check("the note carries forward, from its first version", (await assumptions.read(s, firm))["methodology"]["stated_in"], named)

            print("\n=== The valuation sensitivity ===")
            run = lambda **kw: cma.sensitivity(s, firm, role=kw.pop("role", R.RESEARCH_CIO), **{"exit_multiples": [15, 22, 30], "years": 10, **kw})
            await refused("no exit multiple is supplied", run(exit_multiples=None), "state the exit multiples")
            await refused("nor an empty list", run(exit_multiples=[]), "state the exit multiples")
            await refused("the years are stated", run(years=None), "number of years")
            await refused("each multiple once", run(exit_multiples=[15, 15]), "twice")
            await refused("a multiple is a number", run(exit_multiples=["high"]), "needs a number")
            await refused("a firm with no growth or yield is not assessed", cma.sensitivity(
                s, us, role=R.RESEARCH_CIO, exit_multiples=[15], years=5, starting_multiple=20), "not assessed")
            await s.commit()
            before = await snapshot(s, firm)
            got = await run(household_id=home.id, role=R.ADVISER)
            check("it runs from the recorded multiple", (got["starting_multiple"]["value"], got["starting_multiple"]["basis"]), (22.0, "recorded"))
            hand = (15 / 22) ** (1 / 10) - 1
            first = got["rows"][0]
            check("the change matches a hand calculation", (first["valuation_change"], first["return"]), (round(hand, 6), round(0.13 + 0.02 + hand, 6)))
            check("leaving the multiple where it is gives growth plus yield", got["rows"][1]["return"], 0.15)
            check("against the return in use", first["difference"], round(first["return"] - 0.13, 6))
            check("a likelihood in use is the one answer's", [g["in_use"] for g in got["household"]["goals"]], await likelihoods())
            probs = [[g["success_probability"] for g in r["goals"]] for r in got["rows"]]
            check("a higher exit multiple never lowers a goal's likelihood", all(a <= b <= c for a, b, c in zip(*probs)), True)
            check("and moves at least one", probs[0] != probs[2], True)
            check("the equity share of the pool is shown", got["household"]["equity_share"], 0.7)
            check("it says it saved nothing", got["saved"], False)
            check("and wrote nothing", await snapshot(s, firm), before)
            stated = await run(starting_multiple=25)
            check("a stated starting multiple is used and named", (stated["starting_multiple"]["value"], stated["starting_multiple"]["basis"], stated["household"]), (25.0, "stated", None))
            await refused("research reads no household's goals", run(household_id=home.id), "advisers", exc=assumptions.NotOwner)
            await refused("another firm's household is not found", cma.sensitivity(
                s, firm, role=R.ADVISER, exit_multiples=[15], years=5, household_id=uuid.uuid4()), "not found")
            said = await ToolExecutors(s, adviser.id, adviser.role, firm.id).read_valuation_sensitivity(
                {"exit_multiples": ["15", "22"], "years": 10, "household_id": str(home.id)})
            check("the tool returns the rows and says so", (len(said["rows"]), "nothing was saved" in said["message"]), (2, True))
            await refused("the tool refuses what the module refuses", ToolExecutors(s, adviser.id, adviser.role, firm.id)
                          .read_valuation_sensitivity({"years": 10}), "exit multiples")

            print("\n=== Withdrawing a component ===")
            got = await rec(components=[{"component": "equity.valuation_change", "withdraw": True}])
            await s.commit()
            check("the figure stands as it was", fig(got, "return.equity")["value"], 0.13)
            check("its source stops claiming a complete build-up", fig(got, "return.equity")["source"].startswith("Last built from components in version"), True)
            check("the read says existing figure", (build_of(got, "equity")["uses"], build_of(got, "equity")["missing"]), ("existing figure", ["Valuation change, a year"]))
            got = await rec(changes=typed)
            await s.commit()
            check("a figure may be typed again", (fig(got, "return.equity")["value"], build_of(got, "equity")["uses"]), (0.09, "existing figure"))
            check("a built debt return is still protected", firm.settings.get(cma.BUILT_SETTING), ["fixed_income"])
            await refused("a build-up outside a return's bounds is refused", assumptions.prepare(
                s, firm, research, changes=None, reason="r", components=[part("equity.valuation_change", 0.3), part("equity.gdp_growth", 0.3)]), "outside")

            print("\n=== The conversation ===")
            ex = ToolExecutors(s, research.id, research.role, firm.id)
            inputs = {"reason": "Quarterly", "vintage": "2027.2", "vintage_on": on, "methodology": "A new note.",
                      "cross_checks": [{"figure": "return.equity", "value": 0.095, "source": "Test house", "as_of": on}]}
            card = await ex.preview_change("record_assumption_set", inputs)
            rows = {r["label"]: r["value"] for r in card["rows"]}
            check("the card names the vintage and its date", rows.get("Vintage"), f"2027.2, dated {on}")
            check("the note in full", rows.get("Methodology note"), "A new note.")
            check("and the cross-check as never used", rows.get("Cross-check, expected return, equity"),
                  f"9.5% as of {on} beside 9% in use; shown, never used")
            done = await ex.record_assumption_set(inputs)
            check("confirmed, it is recorded", (done["recorded"]["vintage"], "as vintage 2027.2" in done["message"], "no household was measured" in done["message"].lower()),
                  ("2027.2", True, True))
            await refused("a change that would only fail is no card", ex.preview_change("record_assumption_set", inputs), "already")
            read = await ToolExecutors(s, adviser.id, adviser.role, firm.id).read_assumption_set({})
            check("an adviser reads the workings", (read["vintage"]["vintage"], len(read["build_up"]), len(read["cross_checks"])), ("2027.2", 2, 1))
            audit = (await s.execute(select(AuditEvent).where(AuditEvent.firm_id == firm.id, AuditEvent.event_type == "assumptions.recorded")
                                     .order_by(AuditEvent.created_at))).scalars().all()
            check("every version is on the audit log", len(audit), (await assumptions.latest(s, firm.id)).version)
            check("with the components it changed", any(a.detail.get("components") == ["equity.starting_multiple"] for a in audit), True)
    finally:
        await db.dispose()


async def seed_checks() -> None:
    print("\n=== The demonstration firm ===")
    from seed import india_cma, india_demo, india_demo_backfill

    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            firm = await india_demo.build(s, quotes=None)
            await s.commit()
            rows = (await s.execute(select(AssumptionSetVersion).where(AssumptionSetVersion.firm_id == firm.id))).scalars().all()
            check("a fresh firm holds one version, vintage 2026.4", [(r.version, r.vintage) for r in rows], [(1, "2026.4")])
            if not rows:
                return
            row = rows[0]
            research = (await s.execute(select(User).where(User.firm_id == firm.id, User.role == R.RESEARCH_CIO))).scalar_one()
            check("recorded by the research persona", (row.made_by, row.made_by_name), (research.id, research.full_name))
            texts = [row.reason, row.methodology] + [p["source"] for parts in row.components.values() for p in parts.values()] \
                + [c["source"] for c in row.cross_checks]
            check("every record says it is a demonstration", [t for t in texts if "demonstration" not in t.lower()], [])
            check("every figure and cross-check says it is invented", [t for t in texts[1:] if "invented" not in t.lower()], [])
            aset = planning.assumption_set(firm.settings, "IN")
            check("equity and debt returns are where they were", (aset["cma"]["equity"], aset["cma"]["fixed_income"]), ([0.11, 0.16], [0.07, 0.06]))
            out = await assumptions.read(s, firm)
            check("both read as built from components", [b["uses"] for b in out["build_up"]], ["components"] * 2)
            check("healthcare inflation and gold stay unrecorded, and say so",
                  [fig(out, k).get("not_local") for k in ("inflation.healthcare", "return.commodity")], ["platform, not Indian"] * 2)
            check("no review task was raised", (await s.execute(select(func.count(Task.id)).where(Task.firm_id == firm.id, Task.source == "assumptions"))).scalar_one(), 0)
            today = firm_time.today(firm)
            moved = []
            for home in (await s.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all():
                brain = await household_brain(s, home.id, firm_id=firm.id)
                if not brain.get("goals"):
                    continue
                without = {**brain, "planning": planning.assumption_set({}, "IN")}
                a = [g["success_probability"] for g in goal_tradeoff.likelihoods(brain, today)["goals"]]
                if a != [g["success_probability"] for g in goal_tradeoff.likelihoods(without, today)["goals"]]:
                    moved.append(home.name)
            check("no household's likelihood moved", moved, [])
            from app.models.plan_record import PlanRecordEvent
            frozen = [str(((e.snapshot or {}).get("figures") or {}).get("assumption_version"))
                      for e in (await s.execute(select(PlanRecordEvent).where(PlanRecordEvent.firm_id == firm.id, PlanRecordEvent.kind == "baseline"))).scalars().all()]
            check("a plan the seed freezes names the version", (bool(frozen), set(frozen)), (True, {"v1"}))
            long = []
            for column in AssumptionSetVersion.__table__.columns:
                size = getattr(column.type, "length", None)
                if size:
                    worst = (await s.execute(select(func.max(func.length(column))))).scalar_one()
                    if worst and worst > size:
                        long.append((column.name, worst, size))
            check("every seeded string fits its column", long, [])
            check("a second run adds nothing", await india_cma.add(s, firm), 0)
            sens = await cma.sensitivity(s, firm, role=R.RESEARCH_CIO, exit_multiples=[15, 25], years=10)
            check("the sensitivity runs on the demonstration record", len(sens["rows"]), 2)

            # A person's own record is left alone.
            row.vintage, row.reason = None, "A person's own version"
            await s.flush()
            check("a firm with a person's version is given nothing", await india_cma.add(s, firm), 0)
            await s.delete(row)
            firm.settings = {**firm.settings, "cmas": {"equity": [0.1, 0.2]}}
            await s.flush()
            check("so is one with its own capital market figure", (await india_cma.add(s, firm), firm.settings["cmas"]["equity"]), (0, [0.1, 0.2]))
            firm.settings = {k: v for k, v in firm.settings.items() if k not in ("cmas", "assumption_version", cma.BUILT_SETTING)}
            await s.flush()
            report: list[str] = []
            check("on a firm built before, the step adds it once", (await india_cma.add(s, firm, report), report, await india_cma.add(s, firm)), (1, [], 0))
            abroad = await make_firm(s, "US", "cma-seed-us")
            check("another market is given nothing", await india_cma.add(s, abroad), 0)
        source = Path(india_demo_backfill.__file__).read_text(encoding="utf-8")
        check("the backfill runs the step", "india_cma.add" in source, True)
        check("before the Mehtas", source.index("india_cma.add") < source.index("india_mehta.add(s, firm"), True)
    finally:
        await db.dispose()


def static_checks() -> None:
    print("\n=== Schema and screen ===")
    boot = (ROOT / "backend" / "app" / "db_bootstrap.py").read_text(encoding="utf-8")
    check("every new column is added to a deployed table",
          [c for c in ("vintage", "vintage_on", "methodology", "components", "cross_checks")
           if f"ALTER TABLE assumption_set_version ADD COLUMN IF NOT EXISTS {c} " not in boot], [])
    check("and a vintage is unique there too", "uq_assumption_set_vintage" in boot, True)
    front = ROOT / "frontend"
    renderer = (front / "app/workspace/components/artifacts/ArtifactRenderer.tsx").read_text(encoding="utf-8")
    check("the sensitivity has its card", 'case "read_valuation_sensitivity":' in renderer, True)
    card = (front / "app/workspace/components/artifacts/CmaWorkings.tsx").read_text(encoding="utf-8")
    check("with its test ids", [t for t in ("cma-build-up", "cma-component", "cma-cross-checks", "valuation-sensitivity-card", "valuation-sensitivity-row")
                                if f'data-testid="{t}"' not in card], [])
    check("it opens no page", 'case "read_valuation_sensitivity":' in (front / "lib/paneViews.ts").read_text(encoding="utf-8"), True)


async def main() -> int:
    await main_checks()
    await seed_checks()
    static_checks()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
