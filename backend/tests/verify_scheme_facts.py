"""Prove mutual fund schemes and their facts (B-426): a scheme is added from AMFI's line for its code and from nothing
else, adding writes no price, a fact is what a person recorded from a document and a later document stands over an
earlier one, "document states none" is not "not recorded", a recorded suspension stops purchases (a direct order, the
rebalancer and a SIP) and never a sale, only research and the portfolio team write, and the demonstration seed invents
nothing about a real scheme.

Runs against a throwaway SQLite database, with an invented AMFI file served in-process and no network.

    python -m tests.verify_scheme_facts
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, timedelta

import httpx
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents.drift_rebalancing import DriftRebalancingAgent
from app.api import shelf as shelf_api
from app.atlas.base import AgentContext, Subject
from app.aurea_core import firm_time, scheme_facts as sf, shelf, sip as sip_core, tax_india
from app.conduit import marketdata
from app.core.db import Base, utcnow
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import AutonomyTier, UserRole as R
from app.models.governance import AgentRun, LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, TargetAllocation, TaxLot
from app.models.scheme_facts import SchemeFact
from app.models.tenant import Firm

PASS, FAIL = [], []

# An invented NAV file in AMFI's two layouts. No code, ISIN or name here belongs to a real scheme.
HEADER = "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date"
FILE = f"""{HEADER}

Open Ended Schemes(Equity Scheme - Invented Mid Cap Fund)

Invented Mutual Fund

999001;INF000TEST01;-;Invented Mid Cap Fund;Direct Plan;Growth;25.1000;02-Nov-2026
999002;INF000TEST02;-;Invented Mid Cap Fund;Regular Plan;Growth;23.9000;02-Nov-2026

Open Ended Schemes(Debt Scheme - Invented Liquid Fund)

999003;-;-;Invented Liquid Fund;;Growth;N.A.;02-Nov-2026

Another Invented Mutual Fund

999004;INF000TEST04;-;Invented Savings Fund;;Growth;10.0000;02-Nov-2026
"""
OLD_FILE = """999005;INF000TEST05;-;Invented Regular Savings Fund - Direct Plan - Growth;41.0000;02-Nov-2026
999006;INF000TEST06;-;Invented Index Fund - Regular Plan - Growth;N.A.;02-Nov-2026
999007;INF000TEST07;-;x;y;Invented Odd Line;41.0000;02-Nov-2026"""


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, sf.SchemeError, sip_core.SipError) as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:150]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def main() -> int:
    print("=== AMFI's file ===")
    got = marketdata.parse_amfi_schemes(FILE, {"999001", "999003", "999004", "111111"})
    one = got["999001"]
    check("a line is read by the file's header",
          (one.name, one.isin, one.plan, one.option), ("Invented Mid Cap Fund", "INF000TEST01", "Direct Plan", "Growth"))
    check("with AMFI's heading and the fund house above it",
          (one.category, one.amc), ("Open Ended Schemes(Equity Scheme - Invented Mid Cap Fund)", "Invented Mutual Fund"))
    check("a new heading does not keep the last fund house, and what is not given is not filled",
          (got["999003"].amc, got["999003"].isin, got["999003"].plan), (None, None, None))
    check("the next fund house is read", got["999004"].amc, "Another Invented Mutual Fund")
    check("a code the file does not list is absent", "111111" in got, False)
    old = marketdata.parse_amfi_schemes(OLD_FILE, {"999005", "999006", "999007"})
    check("without a header only the six-column layout is read", sorted(old), ["999005", "999006"])
    check("and no heading or fund house is made up", (old["999005"].category, old["999005"].amc, old["999005"].isin),
          (None, None, "INF000TEST05"))
    check("the NAV reader is unchanged", marketdata.parse_amfi_navs(FILE, {"999001"}), {"999001": (date(2026, 11, 2), 25.1)})

    served = {"text": FILE, "status": 200, "calls": 0}
    real_fetch = marketdata.fetch_amfi_schemes

    def _serve(request):
        served["calls"] += 1
        return httpx.Response(served["status"], text=served["text"])

    async def _fetch(codes, *, transport=None):
        return await real_fetch(codes, transport=httpx.MockTransport(_serve))

    marketdata.fetch_amfi_schemes = _fetch
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            firm = Firm(id=uuid.uuid4(), name="I", slug="i", base_currency="INR", jurisdiction="IN",
                        settings={"demonstration": True, "timezone": "Asia/Kolkata"})
            other = Firm(id=uuid.uuid4(), name="J", slug="j", base_currency="INR", jurisdiction="IN", settings={})
            kiwi = Firm(id=uuid.uuid4(), name="K", slug="k", base_currency="NZD", jurisdiction="NZ", settings={})
            s.add_all([firm, other, kiwi])
            await s.flush()
            today = firm_time.today(firm)
            users = {}
            for role in (R.RESEARCH_CIO, R.PORTFOLIO_TEAM, R.ADVISER, R.COMPLIANCE, R.CLIENT, R.ADMIN):
                users[role] = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{role.value}@i", full_name=role.value, role=role, hashed_password="x")
            s.add_all(users.values())
            home = Household(id=uuid.uuid4(), firm_id=firm.id, name="Invented household")
            s.add(home)
            await s.flush()
            person = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name="Invented Person")
            s.add(person)
            model = ModelPortfolio(id=uuid.uuid4(), firm_id=firm.id, name="Growth", drift_band=0.05)
            s.add(model)
            await s.flush()
            mandate = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=person.id, name="Invented mandate", mandate_type="advisory",
                              suitability={"risk_profile": "growth", "capacity_for_loss": "high"}, constraints={}, model_portfolio_id=model.id)
            s.add(mandate)
            await s.flush()
            account = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandate.id, name="Invented folio", currency="INR", cash_balance=100000)
            s.add(account)
            await s.flush()

            def ex(role, firm_id=None):
                return ToolExecutors(s, users[role].id, role, firm_id or firm.id)

            research, team, adviser = ex(R.RESEARCH_CIO), ex(R.PORTFOLIO_TEAM), ex(R.ADVISER)

            async def card(executor, tool, inputs):
                return {r["label"]: r["value"] for r in (await executor.preview_change(tool, inputs))["rows"]}

            async def count(model_):
                return (await s.execute(select(func.count()).select_from(model_))).scalar_one()

            print("\n=== Who may ===")
            for key in ("add_scheme", "record_scheme_facts"):
                check(f"{key} waits for a Confirm", TOOLS[key].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
                check("  research and the portfolio team hold it", TOOLS[key].roles_required, {R.RESEARCH_CIO, R.PORTFOLIO_TEAM})
                check("  no client or adviser", [key in tools_for_role(x) for x in (R.CLIENT, R.ADVISER)], [False, False])
            check("a client reads no scheme", "read_scheme" in tools_for_role(R.CLIENT), False)
            check("an adviser reads one", "read_scheme" in tools_for_role(R.ADVISER), True)
            add = {"amfi_code": "999001", "asset_class": "equity", "tax_class": "equity_fund", "document": "Scheme information document, filed",
                   "symbol": "INV-MID-D"}
            for role in (R.ADVISER, R.CLIENT, R.COMPLIANCE, R.ADMIN):
                await refused(f"the module refuses {role.value} too", ex(role).add_scheme(add), "research team or the portfolio team")
            await refused("and a card for an adviser", adviser.preview_change("add_scheme", add), "research team")
            await refused("a firm outside India", ex(R.RESEARCH_CIO, kiwi.id).preview_change("add_scheme", add), "Indian firm")
            for role in (R.CLIENT,):
                try:
                    await shelf_api.ReaderDep.dependency(user=users[role])
                    check("the route refuses a client", "read", "refused")
                except HTTPException as exc:
                    check("the route refuses a client", exc.status_code, 403)
            check("nothing was written by any of that", (await count(Instrument), await count(SchemeFact)), (0, 0))

            print("\n=== Adding by AMFI code ===")
            await refused("an unknown code", research.preview_change("add_scheme", {**add, "amfi_code": "123456"}), "no scheme with the code 123456")
            await refused("a code that is not digits", research.preview_change("add_scheme", {**add, "amfi_code": "ABC"}), "digits")
            served["status"] = 503
            await refused("AMFI not answering adds nothing", research.add_scheme(add), "AMFI answered 503", "Nothing is added")
            served["status"] = 200
            await refused("no tax class", research.preview_change("add_scheme", {**add, "tax_class": ""}), "never read from the category")
            await refused("no asset class", research.preview_change("add_scheme", {**add, "asset_class": ""}), "asset class")
            await refused("no document", research.preview_change("add_scheme", {**add, "document": ""}), "document")
            await refused("a plan that contradicts AMFI", research.preview_change("add_scheme", {**add, "plan": "regular"}), "is the direct plan")
            await refused("a fund house that contradicts AMFI", research.preview_change("add_scheme", {**add, "amc": "Someone Else"}), "AMFI lists 999001 under")
            await refused("a plan neither says", research.preview_change("add_scheme", {**add, "amfi_code": "999004", "symbol": "INV-SAV", "asset_class": "fixed_income"}),
                          "does not say whether")
            shown = await card(research, "add_scheme", add)
            check("the card shows what AMFI says and what the person said",
                  (shown["Scheme"], shown["ISIN"], shown["Fund house"], shown["Tax class"], shown["Plan"]),
                  ("Invented Mid Cap Fund - Direct Plan - Growth", "INF000TEST01", "Invented Mutual Fund", "Equity-oriented fund or ETF", "Direct, from AMFI's line"))
            check("showing it writes nothing", await count(Instrument), 0)
            added = await research.execute("add_scheme", add)
            inst = (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id, Instrument.symbol == "INV-MID-D"))).scalar_one()
            tags = inst.values_tags
            check("the tags carry the code, plan, tax class and fund house",
                  (tags["amfi_code"], tags["fund_plan"], tags["tax_class"], tags["amc"], tags["scheme"], tags["isin"]),
                  ("999001", "direct", "equity_fund", "Invented Mutual Fund", "Invented Mid Cap Fund", "INF000TEST01"))
            check("AMFI's category heading is kept as written", added["category"], "Open Ended Schemes(Equity Scheme - Invented Mid Cap Fund)")
            check("the tax engine reads the class the person gave", tax_india.tax_class_of(inst), "equity_fund")
            check("no price is created by adding", (await count(Price), added["nav"]), (0, None))
            check("and every fact reads not recorded", (added["recorded"], {f["value"] for f in added["facts"]}), (0, {None}))
            check("an equity scheme asks for no debt facts", [f["key"] for f in added["facts"] if f["key"] in ("debt_kind", "credit_profile")], [])
            await refused("the same code twice", research.preview_change("add_scheme", {**add, "symbol": "X2"}), "already INV-MID-D")
            reg = {**add, "amfi_code": "999002", "symbol": "INV-MID-R"}
            await team.add_scheme(reg)
            other_plan = (await s.execute(select(Instrument).where(Instrument.symbol == "INV-MID-R"))).scalar_one()
            check("the portfolio team adds the other plan", other_plan.values_tags["fund_plan"], "regular")
            served["text"] = OLD_FILE
            await team.add_scheme({"amfi_code": "999005", "asset_class": "multi_asset", "tax_class": "other_listed", "document": "Factsheet, filed"})
            sav = (await s.execute(select(Instrument).where(Instrument.symbol == "AMFI-999005"))).scalar_one()
            check("a fund called Regular Savings is read by its plan's own words; no category is on file",
                  (sav.values_tags["fund_plan"], sav.values_tags["scheme"], sav.values_tags.get("amfi_category"), sav.values_tags.get("amc")),
                  ("direct", "Invented Regular Savings Fund", None, None))
            served["text"] = FILE

            print("\n=== Facts from documents ===")
            early, late = (today - timedelta(days=60)).isoformat(), (today - timedelta(days=10)).isoformat()
            base = {"symbol": "INV-MID-D", "document": "Factsheet of the earlier month", "as_of": early}
            await refused("an adviser records nothing", adviser.preview_change("record_scheme_facts", {**base, "option": "growth"}), "research team")
            await refused("nothing to record", research.preview_change("record_scheme_facts", base), "at least one fact")
            await refused("no document date", research.preview_change("record_scheme_facts", {**base, "as_of": "", "option": "growth"}), "document's date")
            await refused("a future document", research.preview_change("record_scheme_facts", {**base, "as_of": (today + timedelta(days=1)).isoformat(), "option": "growth"}), "cannot be ahead")
            await refused("a load with no period", research.preview_change("record_scheme_facts", {**base, "exit_load": "1%"}), "in days")
            await refused("a load over 10%", research.preview_change("record_scheme_facts", {**base, "exit_load": "12% within 30 days"}), "not above 10%")
            await refused("assets with no date", research.preview_change("record_scheme_facts", {**base, "aum_crore": 100}), "give both")
            await refused("a debt kind on an equity scheme", research.preview_change("record_scheme_facts", {**base, "debt_kind": "liquid"}), "no debt kind")
            await refused("credit above 100%", research.preview_change("record_scheme_facts", {"symbol": "AMFI-999005", "document": "Factsheet, filed", "as_of": early,
                                                                                              "credit_profile": "AAA 80%; AA 30%"}), "more than 100%")
            await refused("a plan that is not this one", research.preview_change("record_scheme_facts", {**base, "plan": "regular"}), "belongs to its AMFI code")
            await refused("another firm's scheme", ex(R.RESEARCH_CIO, other.id).preview_change("record_scheme_facts", {**base, "option": "growth"}), "No scheme here")

            facts = {**base, "cap_segment": "mid", "exit_load": "1% within 365 days; 0.5% within 730 days", "aum_crore": 1250, "aum_on": early,
                     "manager_name": "An invented manager", "manager_since": "2020-04-01", "benchmark_name": "An invented index", "inflow_status": "open"}
            shown = await card(research, "record_scheme_facts", facts)
            check("the card names each fact and the plan it does not cover",
                  (shown["Cap segment"], shown["Exit load"], shown["Not covered"].startswith("INV-MID-R")),
                  ("Mid cap", "1% within 365 days; 0.5% within 730 days", True))
            check("showing it writes nothing", await count(SchemeFact), 0)
            await research.record_scheme_facts(facts)
            f = await sf.facts_of(s, firm_id=firm.id, instrument_id=inst.id)
            check("recorded as the document states them",
                  (f.cap_segment, f.exit_load, f.aum, f.manager_name, f.sources["exit_load"].document),
                  ("mid", [{"rate": 0.01, "within_days": 365}, {"rate": 0.005, "within_days": 730}], 12_500_000_000.0,
                   "An invented manager", "Factsheet of the earlier month"))
            check("a fact nobody recorded is None", (f.option, f.debt_kind), (None, None))
            plain = await sf.facts_of(s, firm_id=firm.id, instrument_id=other_plan.id)
            check("the other plan has nothing on file", (plain.exit_load, plain.sources), (None, {}))

            await team.record_scheme_facts({"symbol": "INV-MID-R", "document": "Scheme document, filed", "as_of": early, "exit_load": "none"})
            plain = await sf.facts_of(s, firm_id=firm.id, instrument_id=other_plan.id)
            check("a document that states no load is an empty list, not None", plain.exit_load, [])
            read = {x["key"]: x["value"] for x in (await adviser.read_scheme({"symbol": "INV-MID-R"}))["facts"]}
            check("and reads differently from not recorded", (read["exit_load"], read["benchmark_name"]), ("Document states none", None))

            await research.record_scheme_facts({"symbol": "999001", "document": "Factsheet of the later month", "as_of": late,
                                                "manager_name": "A second invented manager", "exit_load": "none"})
            f = await sf.facts_of(s, firm_id=firm.id, instrument_id=inst.id)
            check("a later document stands over an earlier one, fact by fact",
                  (f.manager_name, f.manager_since, f.exit_load, f.cap_segment, f.aum),
                  ("A second invented manager", None, [], "mid", 12_500_000_000.0))
            old_doc = {**base, "document": "An older notice, found later", "as_of": (today - timedelta(days=90)).isoformat(), "exit_load": "2% within 30 days"}
            shown = await card(research, "record_scheme_facts", old_doc)
            check("the card says an older document will not stand", "stands" in shown["Exit load"], True)
            result = await research.record_scheme_facts(old_doc)
            f = await sf.facts_of(s, firm_id=firm.id, instrument_id=inst.id)
            check("it is kept and does not stand", (f.exit_load, result["history"][-1]["document"]), ([], "An older notice, found later"))
            check("nothing is edited: every record stays", await count(SchemeFact), 4)
            check("each write is on the ledger", (await s.execute(select(func.count()).select_from(LedgerEntry).where(
                LedgerEntry.firm_id == firm.id, LedgerEntry.event_type.in_(("scheme_added", "scheme_facts_recorded"))))).scalar_one(), 7)

            await research.record_scheme_facts({"symbol": "AMFI-999005", "document": "Factsheet, filed", "as_of": late,
                                                "credit_profile": "sovereign 20%; AAA 70%; cash 2%", "debt_kind": "short_duration", "tax_class": "specified_fund"})
            f = await sf.facts_of(s, firm_id=firm.id, instrument_id=sav.id)
            check("credit shares are kept as fractions", f.credit_profile, {"sovereign": 0.2, "aaa": 0.7, "cash": 0.02})
            shown_credit = next(x["value"] for x in (await adviser.read_scheme({"symbol": "AMFI-999005"}))["facts"] if x["key"] == "credit_profile")
            check("and what the document leaves out is said", "not stated 8%" in shown_credit, True)
            check("the tax class changes only from a document", tax_india.tax_class_of(sav), "specified_fund")
            await refused("an older document does not change it", research.record_scheme_facts(
                {"symbol": "AMFI-999005", "document": "Older factsheet, filed", "as_of": early, "tax_class": "equity_fund"}), "later document stands")

            print("\n=== Reading ===")
            listed = await adviser.read_scheme({})
            check("every scheme is listed with how much is recorded",
                  sorted((r["symbol"], r["recorded"] > 0) for r in listed["schemes"]),
                  [("AMFI-999005", True), ("INV-MID-D", True), ("INV-MID-R", True)])
            check("another firm sees none", (await ex(R.ADVISER, other.id).read_scheme({}))["schemes"], [])
            check("a firm outside India is told it does not apply", (await ex(R.ADVISER, kiwi.id).read_scheme({}))["applies"], False)
            routed = await shelf_api.read_scheme("INV-MID-D", user=users[R.ADVISER], firm=firm, session=s)
            check("the page reads the same view", (routed["scheme"], routed["view"]["facts"]), (True, (await adviser.read_scheme({"symbol": "INV-MID-D"}))["facts"]))
            check("and nothing for a product that is no scheme",
                  await shelf_api.read_scheme("NOPE", user=users[R.ADVISER], firm=firm, session=s), {"scheme": False})

            print("\n=== A suspension of inflows ===")
            for i, px in ((inst, 25.1), (other_plan, 23.9)):
                s.add(Price(firm_id=firm.id, instrument_id=i.id, as_of=today, close=px, currency="INR", source="amfi", is_real=True))
            held = Holding(id=uuid.uuid4(), firm_id=firm.id, account_id=account.id, instrument_id=inst.id, quantity=100, market_value=2510, cost_basis=2000)
            s.add(held)
            await s.flush()
            s.add(TaxLot(firm_id=firm.id, holding_id=held.id, quantity=100, cost_per_unit=20, acquired_on=today - timedelta(days=500)))
            s.add(TargetAllocation(firm_id=firm.id, model_id=model.id, asset_class="equity", target_weight=1.0, instrument_id=inst.id))
            await s.flush()

            def order(side, symbol="INV-MID-D"):
                return {"mandate_id": str(mandate.id), "reason": "The client asked", "orders": [{"symbol": symbol, "side": side, "quantity": 1}]}

            check("before it, a buy goes ahead", "Order 1" in await card(adviser, "execute_orders", order("buy")), True)
            sip_terms = {"instrument": "INV-MID-D", "amount": 1000, "day_of_month": 5, "starts_on": date(2030, 1, 1), "ends_on": None,
                         "evidence_ref": None, "simulated": True}
            sip = await sip_core.record(s, firm, account.id, by="adviser@i", **sip_terms)

            async def picks():
                run = AgentRun(firm_id=firm.id, agent_key="drift_rebalancing", status="sensing", tier="tier_2", trigger="manual", started_at=utcnow())
                s.add(run)
                await s.flush()
                ctx = AgentContext(session=s, firm=firm, run=run, tier=AutonomyTier.TIER_2, guardrails={}, config={},
                                   subject=Subject("mandate", mandate.id, mandate.name))
                sensed = await DriftRebalancingAgent().sense(ctx)
                return [p["symbol"] for p in sensed.get("model_picks", [])], str(inst.id) in sensed["off_shelf"], \
                    next(p["excluded"] for p in sensed["positions"] if p["symbol"] == "INV-MID-D")

            stop = {"symbol": "INV-MID-D", "document": "Notice-cum-addendum, filed", "as_of": today.isoformat(), "inflow_status": "suspended",
                    "inflow_note": "All new purchases suspended"}
            shown = await card(research, "record_scheme_facts", stop)
            check("the card says what a suspension does", ("Sales go ahead" in shown["Effect"], shown["Inflows"].startswith("Open becomes Suspended")), (True, True))
            check("showing it bars nothing", await sf.bars(s, firm_id=firm.id), {})
            await research.record_scheme_facts(stop)
            bars = await shelf.barred(s, firm, mandate)
            check("the shelf bars that plan and no other", (inst.id in bars, other_plan.id in bars), (True, False))
            check("saying why and from what", ("suspended" in bars[inst.id], "Notice-cum-addendum" in bars[inst.id]), (True, True))
            await refused("a direct order cannot buy it", adviser.preview_change("execute_orders", order("buy")), "inflows are suspended")
            await refused("nor at Confirm", adviser.execute("execute_orders", order("buy")), "inflows are suspended")
            check("a sale goes ahead", "Sell 1 INV-MID-D" in (await card(adviser, "execute_orders", order("sell")))["Order 1"], True)
            check("the other plan may still be bought", "Order 1" in await card(adviser, "execute_orders", order("buy", "INV-MID-R")), True)
            check("the rebalancer does not pick it, and does not divest it", await picks(), ([], True, False))
            await refused("a new SIP is refused", sip_core.record(s, firm, account.id, by="adviser@i", **{**sip_terms, "amount": 2000}), "inflows are suspended")
            before_units = float(held.quantity)
            check("a SIP instalment is missed", await sip_core.run_due(s, firm, today=date(2030, 1, 7)), {"bought": 0, "missed": 1})
            check("with the reason, and nothing bought", ("inflows are suspended" in sip.history[-1]["reason"], float(held.quantity)), (True, before_units))
            check("another firm is not bound", await sf.bars(s, firm_id=other.id), {})
            for_firm = await shelf.for_firm(s, firm.id)
            check("the shelf marks it", [(p["symbol"], p["inflows_suspended"]) for p in for_firm["products"] if p["inflows_suspended"]], [("INV-MID-D", True)])
            await research.record_scheme_facts({"symbol": "INV-MID-D", "document": "Factsheet, no word on inflows", "as_of": today.isoformat(), "benchmark_name": "An invented index two"})
            check("a later document silent on inflows leaves the suspension", inst.id in await sf.bars(s, firm_id=firm.id), True)
            await research.record_scheme_facts({"symbol": "INV-MID-D", "document": "Addendum reopening, filed", "as_of": today.isoformat(), "inflow_status": "limited",
                                                "inflow_note": "A cap for each investor"})
            f = await sf.facts_of(s, firm_id=firm.id, instrument_id=inst.id)
            check("a later document stands: limited is recorded and bars nothing", (f.inflow_status, await sf.bars(s, firm_id=firm.id)), ("limited", {}))
            check("and the rebalancer picks it again", (await picks())[0], ["INV-MID-D"])
            s.add(Price(firm_id=firm.id, instrument_id=inst.id, as_of=date(2030, 2, 4), close=80, currency="INR", source="test", is_real=True))
            await s.flush()
            check("the next instalment is bought", await sip_core.run_due(s, firm, today=date(2030, 2, 5)), {"bought": 1, "missed": 0})

            print("\n=== The demonstration seed invents nothing ===")
            from app.aurea_core import firm_time as _ft
            from seed import india_demo, india_schemes

            demo = await india_demo.build(s)
            await s.flush()
            demo_research = (await s.execute(select(User).where(User.firm_id == demo.id, User.role == R.RESEARCH_CIO))).scalar_one()
            await sf.record_facts(s, demo, R.RESEARCH_CIO, by=demo_research.email, symbol="UTI-NIFTY50-DIRECT", document="A person's own document, filed",
                                  as_of=_ft.today(demo), option="idcw")
            check("a record for each scheme that has none", await india_schemes.add(s, demo), 5)
            check("run again, nothing more", await india_schemes.add(s, demo), 0)
            theirs = (await s.execute(select(Instrument).where(Instrument.firm_id == demo.id, Instrument.symbol == "UTI-NIFTY50-DIRECT"))).scalar_one()
            check("what a person recorded is untouched",
                  (await sf.facts_of(s, firm_id=demo.id, instrument_id=theirs.id)).option, "idcw")
            rows = [r for r in await sf.history(s, firm_id=demo.id) if r.recorded_by == india_schemes.BY]
            check("each seeded record says it is a demonstration record", all(r.document.startswith("Demonstration record") for r in rows), True)
            invented = [c for r in rows for c in sf.GROUPS if c != "option" and getattr(r, c) is not None]
            check("and states only the option its AMFI name states", (invented, {r.option for r in rows}), ([], {"growth"}))
            check("so nothing is suspended in the demonstration", await sf.bars(s, firm_id=demo.id), {})
            check("a firm that is not a demonstration gets none", await india_schemes.add(s, other), 0)
            check("the seeded six are the schemes on file", len(await sf.schemes(s, firm_id=demo.id)), 6)
    finally:
        marketdata.fetch_amfi_schemes = real_fetch
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
