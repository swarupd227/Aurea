"""Prove values overlays (B-442): a screen result and a sector split are what research or the portfolio team recorded
from a named document and nothing else; each provider's latest stands and two that disagree are both shown; a mandate
whose IPS requires a screen buys only what is recorded compliant (a direct order and the rebalancer), keeps and never
sells what is not screened or disputed, and treats only what is recorded non-compliant as restricted; the IPS's
substitute is bought where the mandate may not buy; an exclusion screen writes and removes only its own flag; the sector
tilt is worked from recorded splits, adds up, and says unclassified; every write is behind a card that writes nothing;
and a client reads the terms they accepted and no research.

Runs against a throwaway SQLite database. Every instrument, provider and document here is invented.

    python -m tests.verify_values_overlay
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents.drift_rebalancing import DriftRebalancingAgent
from app.agents.ips_monitoring import _words
from app.atlas.base import AgentContext, Subject
from app.aurea_core import firm_time, ips, order_guard, product_fit, scheme_lines, shelf, values_overlay as vo
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState, tools_for_role, validate_tool_call
from app.llm import follow_ups
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import AutonomyTier, MarketType, UserRole as R
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.model_governance import ModelVersion, ModelVersionEvent
from app.models.portfolio import Holding, Instrument, InvestmentPolicy, ModelPortfolio, Price, TargetAllocation, TaxLot
from app.models.tenant import Firm
from app.models.values_overlay import InstrumentScreen, InstrumentSectorSplit

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, vo.OverlayError, ips.IpsError) as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:160]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def pure() -> None:
    print("\n=== Standing and parsing (pure) ===")
    day = firm_time.today(Firm(jurisdiction="NZ"))

    def r(provider, result):
        return vo.ScreenResult("shariah", provider, result, day, "Doc", "x")

    check("no result is not screened", vo.stand([]), "not_screened")
    check("one provider's result stands", vo.stand([r("A", "compliant")]), "compliant")
    check("two that disagree are disputed", vo.stand([r("A", "compliant"), r("B", "non_compliant")]), "disputed")
    check("the provider the IPS names alone counts", vo.stand([r("A", "compliant"), r("B", "non_compliant")], "a"), "compliant")
    check("a provider with nothing leaves it not screened", vo.stand([r("A", "compliant")], "C"), "not_screened")
    check("'not covered' states nothing", vo.stand([r("A", "not_covered")]), "not_screened")
    check("sector shares are read as given", vo.parse_sectors(["Financial services 32%", "IT: 14.5"]),
          {"Financial services": 0.32, "IT": 0.145})
    check("nothing given is nothing", vo.parse_sectors(None), None)
    mix = vo.sector_mix([{"instrument_id": None, "asset_class": "equity", "weight": 0.25},
                         {"instrument_id": str(uuid.UUID(int=1)), "asset_class": "equity", "weight": 0.25},
                         {"instrument_id": str(uuid.UUID(int=2)), "asset_class": "equity", "weight": 0.5},
                         {"instrument_id": None, "asset_class": "fixed_income", "weight": 3.0}],
                        {uuid.UUID(int=2): vo.SectorSplit({"IT": 0.6}, day, "Doc", "x")})
    check("a mix's shares are of equity and add up", (round(mix["sectors"]["it"][1], 3), round(mix["unclassified"], 3), mix["not_filled"],
                                                     round(sum(v for _, v in mix["sectors"].values()) + mix["unclassified"] + mix["not_filled"], 6)),
          (0.3, 0.45, 0.25, 1.0))
    over = vo.sector_mix([{"instrument_id": str(uuid.UUID(int=2)), "asset_class": "equity", "weight": 1.0}],
                         {uuid.UUID(int=2): vo.SectorSplit({"IT": 0.604, "Energy": 0.4}, day, "Doc", "x")})
    check("a document that rounds past 100% is read as the whole",
          round(sum(v for _, v in over["sectors"].values()) + over["unclassified"], 6), 1.0)
    check("no equity, no mix", vo.sector_mix([{"instrument_id": None, "asset_class": "cash", "weight": 1.0}], {}), None)
    none = vo.tilt(vo.sector_mix([{"instrument_id": str(uuid.UUID(int=9)), "asset_class": "equity", "weight": 1.0}], {}),
                   vo.sector_mix([{"instrument_id": str(uuid.UUID(int=9)), "asset_class": "equity", "weight": 1.0}], {}), None)
    check("with no split recorded the tilt is not assessed", (none["status"], "No sector split" in none["reason"], none["unclassified"]["model"]),
          ("not_assessed", True, 1.0))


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
            day = lambda n: (today - timedelta(days=n)).isoformat()  # noqa: E731

            users = {}
            for role in (R.ADVISER, R.PARAPLANNER, R.RESEARCH_CIO, R.PORTFOLIO_TEAM, R.COMPLIANCE, R.CLIENT):
                users[role] = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{role.value}@t", full_name=role.value, role=role,
                                   hashed_password="x")
                s.add(users[role])
            await s.flush()
            ex = lambda role, f=firm: ToolExecutors(s, users[role].id, role, f.id)  # noqa: E731
            adviser, research, team = ex(R.ADVISER), ex(R.RESEARCH_CIO), ex(R.PORTFOLIO_TEAM)

            def inst(sym, cls, **tags):
                i = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=sym, name=f"{sym} invented fund", asset_class=cls,
                               market_type=MarketType.PUBLIC, currency="INR", values_tags=tags)
                s.add(i)
                s.add(Price(firm_id=firm.id, instrument_id=i.id, as_of=today, close=100.0, currency="INR", source="yahoo", is_real=True))
                return i

            broad, shar, legacy = inst("BROAD", "equity"), inst("SHAR", "equity"), inst("LEGACY", "equity")
            disp, gilt, sukuk = inst("DISP", "equity"), inst("GILT", "fixed_income"), inst("SUKUK", "fixed_income")
            itc, sinco = inst("TOBCO", "equity"), inst("SINCO", "equity", flags=["tobacco"])
            await s.flush()

            model = ModelPortfolio(id=uuid.uuid4(), firm_id=firm.id, name="Core 60/40", drift_band=0.05)
            s.add(model)
            await s.flush()
            s.add_all([TargetAllocation(firm_id=firm.id, model_id=model.id, asset_class=c, target_weight=w, instrument_id=i.id)
                       for c, w, i in (("equity", 0.6, broad), ("fixed_income", 0.4, gilt))])

            async def client_of(name, holdings, cash=20000, suitability=None, record=True):
                h = Household(id=uuid.uuid4(), firm_id=firm.id, name=name)
                s.add(h)
                await s.flush()
                p = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name=name)
                s.add(p)
                await s.flush()
                m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=p.id, name=f"{name} mandate", mandate_type="discretionary",
                            suitability=suitability or {"risk_profile": "balanced", "capacity_for_loss": "high"}, constraints={},
                            model_portfolio_id=model.id)
                s.add(m)
                await s.flush()
                a = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m.id, name=f"{name} A/C", currency="INR", cash_balance=cash)
                s.add(a)
                await s.flush()
                for i, value in holdings:
                    row = Holding(id=uuid.uuid4(), firm_id=firm.id, account_id=a.id, instrument_id=i.id, quantity=value / 100.0,
                                  market_value=value, cost_basis=value)
                    s.add(row)
                    await s.flush()
                    s.add(TaxLot(firm_id=firm.id, holding_id=row.id, quantity=value / 100.0, cost_per_unit=100.0,
                                 acquired_on=today - timedelta(days=400)))
                if record:
                    await ips.record(s, m.id, firm_id=firm.id, accepted_on=today - timedelta(days=30), document="Signed IPS, test",
                                     by="adviser@t", role="adviser")
                await s.flush()
                return h, m, a

            held = [(broad, 30000), (legacy, 20000), (disp, 10000), (gilt, 20000)]
            amina, amina_m, amina_a = await client_of("Amina", held)
            bina, bina_m, bina_a = await client_of("Bina", held)
            cara, cara_m, cara_a = await client_of("Cara", held)
            dev, dev_m, dev_a = await client_of("Dev", [(itc, 20000), (gilt, 40000)], suitability={
                "risk_profile": "balanced", "capacity_for_loss": "high", "values_exclusions": ["tobacco"]}, record=False)
            _, eve_m, _ = await client_of("Eve", [(broad, 10000)], record=False)
            await s.commit()

            async def count(table):
                return (await s.execute(select(func.count()).select_from(table))).scalar()

            async def card(executor, tool, args):
                return {r["label"]: r["value"] for r in (await executor.preview_change(tool, args))["rows"]}

            async def review(m, a, orders):
                rows = [{"symbol": i.symbol, "side": side, "instrument_id": str(i.id), "quantity": value / 100.0, "est_value": float(value)}
                        for i, side, value in orders]
                return await order_guard.review(s, firm=firm, mandate=m, account=a, orders=rows,
                                                instruments={i.symbol: i for i, _, _ in orders}, unpriced=[])

            print("\n=== The tools ===")
            check("reading changes nothing and both writes pause",
                  [TOOLS[k].change_state for k in ("read_overlay", "record_instrument_screen", "record_overlay_terms")],
                  [ToolChangeState.NO, ToolChangeState.PAUSE_FOR_CONFIRMATION, ToolChangeState.PAUSE_FOR_CONFIRMATION])
            check("research and the portfolio team record screens", TOOLS["record_instrument_screen"].roles_required,
                  {R.RESEARCH_CIO, R.PORTFOLIO_TEAM})
            check("only an adviser records a client's terms", TOOLS["record_overlay_terms"].roles_required, {R.ADVISER})
            check("a client holds none of them", [k for k in vo_tools() if k in tools_for_role(R.CLIENT)], [])
            args = {"symbols": ["SHAR"], "screen": "shariah", "result": "compliant", "provider": "Alpha Screens",
                    "document": "Alpha compliant list, test", "as_of": day(20)}
            check("an adviser's screen call is refused", validate_tool_call(R.ADVISER, "record_instrument_screen", args)[0], False)
            check("research's is valid", validate_tool_call(R.RESEARCH_CIO, "record_instrument_screen", args)[0], True)

            print("\n=== Recording a screen ===")
            await refused("an adviser, at the executor too", adviser.preview_change("record_instrument_screen", args), "research team")
            for label, change, said in (
                    ("no document", {"document": ""}, "document"), ("no date", {"as_of": ""}, "document's date"),
                    ("a date ahead", {"as_of": (today + timedelta(days=1)).isoformat()}, "cannot be ahead"),
                    ("no provider", {"provider": ""}, "provider"), ("no result", {"result": ""}, "result"),
                    ("an unknown screen", {"screen": "halal-ish"}, "screen is one of"),
                    ("an unknown instrument", {"symbols": ["NOPE"]}, "no instrument here"),
                    ("a sector split for two", {"symbols": ["SHAR", "BROAD"], "sectors": ["IT 50"]}, "one at a time"),
                    ("shares past 100%", {"sectors": ["IT 70", "Energy 50"]}, "add up"),
                    ("a sector twice", {"sectors": ["IT 10", "it 20"]}, "once"),
                    ("a share with no figure", {"sectors": ["IT"]}, "with its share"),
                    ("nothing to record", {"screen": "", "result": "", "provider": ""}, "screen result, a sector split")):
                await refused(label, research.preview_change("record_instrument_screen", {**args, **change}), said)
            await refused("another firm's research sees no instrument", ex(R.RESEARCH_CIO, other).preview_change(
                "record_instrument_screen", args), "no instrument here")
            shown = await card(research, "record_instrument_screen", {**args, "sectors": ["IT 60", "Energy 25"]})
            check("the card names the result", (shown["Screen"], shown["Result"], shown["Provider"], shown["SHAR standing"]),
                  ("Shariah", "Compliant", "Alpha Screens", "Not screened becomes Compliant"))
            check("and the split with what it leaves unclassified", (shown["Sectors"], shown["Unclassified"]), ("IT 60.0%, Energy 25.0%", "15.0%"))
            check("a card writes nothing", (await count(InstrumentScreen), await count(InstrumentSectorSplit)), (0, 0))
            done = await research.execute("record_instrument_screen", {**args, "sectors": ["IT 60", "Energy 25"]})
            check("recorded", (done["view"], done["screens"][0]["status"], done["sector_split"]["unclassified"]), ("product", "compliant", 0.15))
            check("and on the ledger", (await s.execute(select(func.count()).select_from(LedgerEntry).where(
                LedgerEntry.event_type == "instrument_screen_recorded"))).scalar(), 1)
            await refused("the same result from the same document twice", research.record_instrument_screen(args), "already has this result")
            await team.record_instrument_screen({"symbols": ["BROAD"], "screen": "shariah", "result": "non_compliant", "provider": "Alpha Screens",
                                                 "document": "Alpha screening report, test", "as_of": day(20),
                                                 "sectors": ["Financial services 40", "IT 30", "Energy 30"]})
            many = await research.record_instrument_screen({**args, "symbols": ["SUKUK", "DISP"]})
            check("one list records many", ({i["symbol"] for i in many["instruments"]} >= {"SUKUK", "DISP", "SHAR", "BROAD"}), True)
            dispute = {"symbols": ["DISP"], "screen": "shariah", "result": "non_compliant", "provider": "Beta Ratings",
                       "document": "Beta report, test", "as_of": day(10)}
            shown = await card(research, "record_instrument_screen", dispute)
            check("a disagreement is named on the card", ("Providers disagree" in shown["DISP standing"], "Alpha Screens compliant" in shown["DISP standing"]),
                  (True, True))
            said = await research.record_instrument_screen(dispute)
            check("both providers are shown", ([p["provider"] for p in said["screens"][0]["providers"]], said["screens"][0]["disagreement"],
                                              "Providers disagree on DISP" in said["message"]), (["Alpha Screens", "Beta Ratings"], True, True))
            old = await research.record_instrument_screen({**dispute, "result": "compliant", "as_of": day(300), "document": "Beta earlier report, test"})
            check("an older document does not stand over a later one", (old["screens"][0]["status"], "A later document" in old["message"]),
                  ("disputed", True))
            check("another firm reads none of it", await vo.standing(s, firm_id=other.id), {})

            print("\n=== Before any client requires it ===")
            check("nothing is barred by a screen", await vo.bars(s, firm, amina_m), {})
            check("an unscreened buy goes ahead", (await review(cara_m, cara_a, [(legacy, "buy", 1000)]))["refused"], [])

            print("\n=== Recording the client's terms ===")
            terms = {"mandate_id": str(amina_m.id), "accepted_on": day(2), "document": "IPS addendum, test", "reason": "Shariah only",
                     "required_screens": ["shariah"], "substitutions": ["BROAD -> SHAR", "SUKUK for GILT"]}
            await refused("with no IPS there is nothing to add to", adviser.preview_change(
                "record_overlay_terms", {**terms, "mandate_id": str(eve_m.id)}), "no IPS in force")
            await refused("a paraplanner may not", ex(R.PARAPLANNER).record_overlay_terms(terms), "only an adviser")
            await refused("another firm's mandate", ex(R.ADVISER, other).preview_change("record_overlay_terms", terms), "no IPS in force")
            for label, change, said in (
                    ("neither term", {"required_screens": [], "substitutions": []}, "give what the document states"),
                    ("no reason", {"reason": ""}, "reason"), ("no document", {"document": ""}, "document"),
                    ("an unknown screen", {"required_screens": ["pure"]}, "screen is one of"),
                    ("a screen twice", {"required_screens": ["shariah", "shariah by Alpha Screens"]}, "once"),
                    ("itself", {"substitutions": ["SHAR -> SHAR"]}, "itself"),
                    ("another class", {"substitutions": ["BROAD -> SUKUK"]}, "same asset class"),
                    ("a substitute that is not compliant", {"substitutions": ["BROAD -> LEGACY"]}, "cannot stand in"),
                    ("a chain", {"substitutions": ["BROAD -> SHAR", "SHAR -> DISP"], "required_screens": ["none"]}, "both stood in for"),
                    ("two for one", {"substitutions": ["BROAD -> SHAR", "BROAD -> LEGACY"], "required_screens": ["none"]}, "one substitute"),
                    ("not a pair", {"substitutions": ["BROAD SHAR"]}, "like 'ABC -> XYZ'")):
                await refused(label, adviser.preview_change("record_overlay_terms", {**terms, **change}), said)
            shown = await card(adviser, "record_overlay_terms", terms)
            check("the card names the screen and the substitutes", (shown["Buys only recorded compliant"], shown["Substitutes"], shown["Version"]),
                  ("Shariah by any provider", "SHAR for BROAD, SUKUK for GILT", "1 to 2"))
            check("what is sold, what is kept", (shown["Held and non-compliant"], shown["Held and not screened"], shown["Held, providers disagree"]),
                  ("BROAD: restricted: a rebalance proposes selling", "GILT, LEGACY: kept, not added to", "DISP: kept, not added to"))
            check("a card writes nothing", (await ips.in_force(s, amina_m.id)).version, 1)
            done = await adviser.execute("record_overlay_terms", terms)
            v2 = await ips.in_force(s, amina_m.id)
            check("a new version carries every other term", (v2.version, v2.targets, float(v2.drift_band), v2.required_screens),
                  (2, {"equity": 0.6, "fixed_income": 0.4}, 0.05, [{"screen": "shariah", "provider": None}]))
            check("the result is the mandate's overlay", (done["view"], done["household_id"], done["ips_version"]), ("mandate", str(amina.id), 2))
            await ips.record(s, bina_m.id, firm_id=firm.id, accepted_on=today, document="IPS addendum, test", reason="Shariah only",
                             by="adviser@t", role="adviser", required_screens=["shariah"])
            await refused("the same terms are not a new version", adviser.preview_change(
                "record_overlay_terms", {**terms, "accepted_on": today.isoformat()}), "terms of version 2")
            await s.commit()

            print("\n=== What is bought and what is restricted ===")
            barred = await shelf.barred(s, firm, amina_m)
            check("the shelf bars what is not recorded compliant", sorted(i.symbol for i in (broad, shar, legacy, disp, gilt, sukuk) if i.id in barred),
                  ["BROAD", "DISP", "GILT", "LEGACY"])
            check("an unscreened one in those words", ("not screened under the Shariah screen" in barred[legacy.id],
                                                       "Not screened is not non-compliant" in barred[legacy.id]), (True, True))
            check("only the non-compliant is treated as restricted", await vo.screened_out(s, firm.id, v2), {"BROAD": "Shariah"})
            check("a mandate requiring nothing is not barred", [i for i in await shelf.barred(s, firm, cara_m)], [])
            row = await ips.for_mandate(s, amina_m.id, firm_id=firm.id)
            check("the monitor finds only the non-compliant one", [(f["term"], f.get("screen")) for f in row["findings"] if f["kind"] == "restricted"],
                  [("restricted:BROAD", "Shariah")])
            check("what is not settled is not assessed", [x["unrecorded"] for x in row["unassessed"] if x["term"] == "screen:shariah"],
                  [["DISP", "GILT", "LEGACY"]])
            check("in the monitor's words", "non-compliant under the Shariah screen" in _words(
                next(f for f in row["findings"] if f["kind"] == "restricted")), True)

            got = (await review(amina_m, amina_a, [(legacy, "buy", 1000)]))["refused"]
            check("an unscreened buy is refused with that wording", (len(got), got[0].startswith("LEGACY is not screened"),
                                                                    "Not screened is not non-compliant" in got[0]), (1, True, True))
            # A sale answers to the IPS bands as every order does, so this one stays inside them: no screen stops it.
            check("and selling it goes ahead", (await review(amina_m, amina_a, [(legacy, "sell", 4000)]))["refused"], [])
            got = (await review(amina_m, amina_a, [(legacy, "sell", 20000)]))["refused"]
            check("a larger sale is stopped only by the band, never by the screen", [x for x in got if "screen" in x.lower()], [])
            got = (await review(amina_m, amina_a, [(broad, "buy", 1000)]))["refused"]
            check("a non-compliant buy is refused once, by the screen", (len(got), "recorded non-compliant under the Shariah screen" in got[0],
                                                                        "names SHAR in its place" in got[0]), (1, True, True))
            check("swapping out of it goes ahead", (await review(amina_m, amina_a, [(broad, "sell", 30000), (shar, "buy", 29000)]))["refused"], [])
            got = (await review(amina_m, amina_a, [(disp, "buy", 1000)]))["refused"]
            check("a disputed one is refused naming both", ("Alpha Screens records compliant" in got[0], "Beta Ratings records non-compliant" in got[0]),
                  (True, True))
            check("a compliant one is bought", (await review(amina_m, amina_a, [(shar, "buy", 1000)]))["refused"], [])

            print("\n=== The provider the IPS names ===")
            await ips.record(s, bina_m.id, firm_id=firm.id, accepted_on=today, document="IPS addendum 2, test", reason="Alpha named",
                             by="adviser@t", role="adviser", required_screens=["shariah by Alpha Screens"])
            check("Alpha's result alone counts", disp.id in await shelf.barred(s, firm, bina_m), False)
            await ips.record(s, bina_m.id, firm_id=firm.id, accepted_on=today, document="IPS addendum 3, test", reason="Any provider",
                             by="adviser@t", role="adviser", required_screens=["shariah"])
            check("any provider again", disp.id in await shelf.barred(s, firm, bina_m), True)

            print("\n=== The rebalancer ===")
            agent = DriftRebalancingAgent()

            def context(m):
                return AgentContext(session=s, firm=firm, run=None, tier=AutonomyTier.TIER_2, guardrails={}, config={},
                                    subject=Subject("mandate", m.id, m.name))

            async def proposal(m):
                ctx = context(m)
                drafts = await agent.think(ctx, await agent.sense(ctx))
                return ctx, drafts[0]

            ctx, draft = await proposal(amina_m)
            orders = draft.payload["order_set"]
            check("the non-compliant holding is sold", [(o["symbol"], o["est_value"], o["reason"]) for o in orders if o["side"] == "sell"],
                  [("BROAD", 30000.0, "Sell a holding the IPS restricts")])
            bought = {o["symbol"]: o for o in orders if o["side"] == "buy"}
            check("the named substitutes are bought", {k: o["reason"] for k, o in bought.items()},
                  {"SHAR": "Substitute for BROAD", "SUKUK": "Substitute for GILT"})
            check("for what each class is short of, less fees", (round(bought["SUKUK"]["est_value"]), 29800 < bought["SHAR"]["est_value"] <= 30000),
                  (20000, True))
            check("nothing unscreened or disputed is sold", [o["symbol"] for o in orders if o["symbol"] in ("LEGACY", "DISP", "GILT")], [])
            check("and the run says they are kept", any("DISP, GILT, LEGACY" in x and "Not screened is not non-compliant" in x
                                                        for x in draft.evidence["limitations"]), True)
            check("the summary names the substitutes", "Substitute bought" in draft.summary and "SHAR for BROAD" in draft.summary, True)
            _, bina_draft = await proposal(bina_m)
            check("with no substitute, nothing unscreened is bought", ([o["symbol"] for o in bina_draft.payload["order_set"] if o["side"] == "buy"],
                                                                      [o["symbol"] for o in bina_draft.payload["order_set"] if o["side"] == "sell"]),
                  ([], ["BROAD"]))
            check("and it is the adviser's to place", any("barred by the product shelf" in x for x in bina_draft.evidence["limitations"]), True)
            _, cara_draft = await proposal(cara_m)
            check("a mandate with no screen buys the model's gilt as before", [o["symbol"] for o in cara_draft.payload["order_set"] if o["side"] == "buy"],
                  ["GILT"])
            await research.record_instrument_screen({"symbols": ["SHAR"], "screen": "shariah", "result": "non_compliant", "provider": "Alpha Screens",
                                                     "document": "Alpha revision, test", "as_of": today.isoformat()})
            rec = SimpleNamespace(id=uuid.uuid4(), payload=draft.payload, modified_payload=None, agent_key="drift_rebalancing")
            out = await agent.act(ctx, rec)
            check("a result recorded since stops the whole approval", (out["executed"], "SHAR is recorded non-compliant" in out["note"]), (False, True))
            await research.record_instrument_screen({"symbols": ["SHAR"], "screen": "shariah", "result": "compliant", "provider": "Alpha Screens",
                                                     "document": "Alpha correction, test", "as_of": today.isoformat()})
            check("the correction of the same day stands", vo.stand((await vo.standing(s, firm_id=firm.id))[shar.id]["shariah"]), "compliant")

            print("\n=== A governed model's line ===")
            line = SimpleNamespace(asset_class="equity", target_weight=0.6, instrument_id=broad.id, substitute_id=None, symbol="BROAD",
                                   name=broad.name, substitute_symbol=None, role=None)
            resolved = [SimpleNamespace(line=line, instrument_id=broad.id, symbol="BROAD", substitute_id=None, substitute_symbol=None, note=None)]

            async def lines(m, stand_ins):
                return await scheme_lines.read(s, firm_id=firm.id, resolved=resolved, exclusions=set(), restricted=[],
                                               barred=await shelf.barred(s, firm, m), prices={}, unit_dp=lambda i: None, stand_ins=stand_ins)

            swaps = vo.substitute_ids(await ips.in_force(s, amina_m.id))
            row = (await lines(amina_m, swaps))[0]
            check("the IPS substitute stands behind a barred line", (row["line"]["bar"][0], row["substitute"]["symbol"], row["substitute"]["bar"],
                                                                    str(shar.id) in row["stand_ins"]), ("shelf", "SHAR", None, True))
            check("none named, none used", (await lines(bina_m, {}))[0]["substitute"], None)
            check("a line that may be bought is not replaced", (await lines(cara_m, swaps))[0]["substitute"], None)

            governed = ModelPortfolio(id=uuid.uuid4(), firm_id=firm.id, name="Governed 60/40", drift_band=0.05, governed=True)
            s.add(governed)
            await s.flush()
            version = ModelVersion(
                id=uuid.uuid4(), firm_id=firm.id, model_id=governed.id, version=1, label="v1", change_class="schemes", changes={},
                lines=[{"asset_class": "equity", "target_weight": 0.6, "instrument_id": str(broad.id), "symbol": "BROAD"},
                       {"asset_class": "fixed_income", "target_weight": 0.4, "instrument_id": str(gilt.id), "symbol": "GILT",
                        "substitute_id": str(sukuk.id), "substitute_symbol": "SUKUK"}],
                previous_lines=[], drift_band=0.05, previous_drift_band=0.05, pack="Test pack", pack_document="Pack, test",
                proposed_on=today, proposed_by_name="Rae", proposed_by_role="research_cio")
            s.add(version)
            await s.flush()
            s.add_all([TargetAllocation(firm_id=firm.id, model_id=governed.id, asset_class=c, target_weight=w, instrument_id=i.id)
                       for c, w, i in (("equity", 0.6, broad), ("fixed_income", 0.4, gilt))])    # as approving writes them through
            s.add(ModelVersionEvent(firm_id=firm.id, model_id=governed.id, version_id=version.id, seq=1, kind="approved", happened_on=today,
                                    by_name="Committee", by_role="research_cio", document="Minutes, test"))
            _, fay_m, _ = await client_of("Fay", held)
            fay_m.model_portfolio_id = governed.id
            await ips.record(s, fay_m.id, firm_id=firm.id, accepted_on=today, document="IPS addendum, test", reason="Shariah only",
                             by="adviser@t", role="adviser", required_screens=["shariah"], substitutions=["BROAD -> SHAR"])
            ctx = AgentContext(session=s, firm=firm, run=None, tier=AutonomyTier.TIER_2, guardrails={}, config={},
                               subject=Subject("mandate", fay_m.id, fay_m.name))
            agent = DriftRebalancingAgent()
            drafts = await agent.think(ctx, await agent.sense(ctx))
            made = drafts[0].payload["order_set"]
            check("a governed run buys the IPS's substitute, and the version's where the IPS names none",
                  {o["symbol"]: (o.get("scheme"), o.get("model_role")) for o in made if o["side"] == "buy"},
                  {"SHAR": ("BROAD", "substitute"), "SUKUK": ("GILT", "substitute")})
            check("and sells only the non-compliant", [o["symbol"] for o in made if o["side"] == "sell"], ["BROAD"])
            governed_mix = await vo.restricted_mix(s, fay_m.id, firm_id=firm.id)
            check("the governed mix names which substitute filled each line",
                  ([(x["symbol"], x["source"]) for x in governed_mix["restricted"]], governed_mix["model"]["version"]),
                  ([("SHAR", "substitute"), ("SUKUK", "model_substitute")], "v1"))

            print("\n=== The mix and the sector tilt ===")
            mix = await vo.restricted_mix(s, amina_m.id, firm_id=firm.id)
            check("the unrestricted model", [(x["symbol"], x["weight"], x["source"]) for x in mix["unrestricted"]],
                  [("BROAD", 0.6, "model"), ("GILT", 0.4, "model")])
            check("what the restrictions leave of it", [(x["symbol"], x["weight"], x["source"], x["in_place_of"]) for x in mix["restricted"]],
                  [("SHAR", 0.6, "substitute", "BROAD"), ("SUKUK", 0.4, "substitute", "GILT")])
            check("they differ", (mix["differs"], mix["restrictions"], mix["targets_from"]), (True, True, "ips"))
            plain = await vo.restricted_mix(s, cara_m.id, firm_id=firm.id)
            check("no restriction, identical mixes", (plain["differs"], plain["restrictions"],
                                                      [x["instrument_id"] for x in plain["unrestricted"]] == [x["instrument_id"] for x in plain["restricted"]]),
                  (False, False, True))
            bare = await vo.restricted_mix(s, bina_m.id, firm_id=firm.id)
            check("with nothing to stand in, a line is not filled", [(x["symbol"], x["weight"], x["source"]) for x in bare["restricted"]],
                  [(None, 0.6, "unfilled"), (None, 0.4, "unfilled")])
            check("another firm's mandate is none", await vo.restricted_mix(s, amina_m.id, firm_id=other.id), None)

            view = await adviser.read_overlay({"mandate_id": str(amina_m.id)})
            rows = {r["sector"]: (r["model"], r["restricted"], r["tilt"], r["held"]) for r in view["sectors"]["rows"]}
            check("the tilt by hand", (rows["Financial services"], rows["IT"], rows["Energy"]),
                  ((0.4, 0.0, -0.4, 0.2), (0.3, 0.6, 0.3, 0.15), (0.3, 0.25, -0.05, 0.15)))
            sec = view["sectors"]
            check("unclassified is said", (sec["unclassified"]["model"], sec["unclassified"]["restricted"], sec["unclassified"]["held"]), (0.0, 0.15, 0.5))
            check("every column adds up", [round(sum(r[side] for r in sec["rows"]) + sec["unclassified"][side] + sec["not_filled"][side], 4)
                                           for side in ("model", "restricted", "held")], [1.0, 1.0, 1.0])
            check("the message says the tilt", "Financial services -40.0" in view["message"], True)
            unfilled = await adviser.read_overlay({"mandate_id": str(bina_m.id)})
            check("with nothing left to read it is not assessed", (unfilled["sectors"]["status"], unfilled["sectors"]["not_filled"]["restricted"]),
                  ("not_assessed", 1.0))
            states = {h["symbol"]: h["state"] for h in view["holdings"]}
            check("each holding's state", states, {"BROAD": "restricted", "LEGACY": "not_screened", "DISP": "disputed", "GILT": "not_screened"})
            check("two providers on the disputed one", [p["provider"] for h in view["holdings"] if h["symbol"] == "DISP"
                                                        for p in h["screens"][0]["providers"]], ["Alpha Screens", "Beta Ratings"])
            check("the substitutes are in use", [(x["buy_symbol"], x["applies"], x["buyable"]) for x in view["substitutions"]],
                  [("SHAR", True, True), ("SUKUK", True, True)])

            print("\n=== Tilts are the IPS's sleeve limits ===")
            await ips.record(s, amina_m.id, firm_id=firm.id, accepted_on=today, document="IPS addendum 4, test", reason="Gold sleeve",
                             by="adviser@t", role="adviser", sleeve_limits=["gold max 10"])
            carried = await ips.in_force(s, amina_m.id)
            check("a later version carries the screens and substitutes", (carried.version, len(carried.required_screens), len(carried.substitutions)),
                  (3, 1, 2))
            check("and shows the tilt", [(t["label"], t["max"]) for t in (await adviser.read_overlay({"mandate_id": str(amina_m.id)}))["tilts"]],
                  [("Gold", 0.1)])
            shown = await card(adviser, "record_ips", {"mandate_id": str(amina_m.id), "accepted_on": today.isoformat(), "document": "IPS, test",
                                                       "reason": "Band", "drift_band": 4})
            check("the IPS card says what it carries", (shown["Screens required"], shown["Substitutes"]), ("shariah", "SHAR for BROAD, SUKUK for GILT"))

            print("\n=== Exclusion screens and flags ===")
            tob = {"symbols": ["TOBCO"], "screen": "tobacco", "result": "non_compliant", "provider": "Alpha Screens",
                   "document": "Alpha tobacco list, test", "as_of": day(40)}
            shown = await card(research, "record_instrument_screen", tob)
            check("the card names the mandates that exclude it", "held in 1 mandate(s) that exclude it" in shown["TOBCO standing"], True)
            await research.record_instrument_screen(tob)
            check("a non-compliance flags the instrument", (itc.values_tags["flags"], itc.values_tags["screen_flags"]), (["tobacco"], ["tobacco"]))
            got = (await review(dev_m, dev_a, [(itc, "buy", 1000)]))["refused"]
            check("so a mandate that excludes it does not buy it", got, ["TOBCO is excluded by this mandate."])
            await research.record_instrument_screen({**tob, "result": "compliant", "provider": "Beta Ratings", "document": "Beta list, test"})
            check("a disagreement takes our flag off", (itc.values_tags["flags"], itc.values_tags["screen_flags"]), ([], []))
            check("and bars the purchase, naming both", "Beta Ratings records compliant" in (await shelf.barred(s, firm, dev_m)).get(itc.id, ""), True)
            check("not for a mandate that excludes nothing", itc.id in await shelf.barred(s, firm, cara_m), False)
            await research.record_instrument_screen({**tob, "result": "compliant", "as_of": day(5), "document": "Alpha later list, test"})
            check("agreed compliant, nothing bars it", itc.id in await shelf.barred(s, firm, dev_m), False)
            await research.record_instrument_screen({**tob, "symbols": ["SINCO"], "result": "compliant"})
            check("a flag recorded by another route stays", sinco.values_tags["flags"], ["tobacco"])
            product = await research.read_overlay({"symbol": "SINCO"})
            check("and is shown as having no screen record behind it", (product["flags"], product["flags_from_screens"]), (["tobacco"], []))
            await research.record_instrument_screen({**tob, "result": "not_covered", "as_of": today.isoformat(), "document": "Alpha notice, test"})
            check("'not covered' withdraws a provider's result", [p["result"] for p in (await research.read_overlay({"symbol": "TOBCO"}))["screens"][0]["providers"]],
                  ["not_covered", "compliant"])

            print("\n=== Product match ===")
            tm = SimpleNamespace(mandate_types=[], distribution="open", markets=[], risk_profiles=["balanced"], min_capacity=None,
                                 min_horizon_years=None, lock_years=None, negative_market=[], min_investment=None)

            async def fit(i, m, h):
                found = await product_fit._mandate(s, firm, i, tm, m, h, {"persons": {}, "held": {}, "today": today})
                return found["verdict"], {l["criterion"]: l["result"] for l in found["lines"] if l["criterion"] in ("shelf", "values_screen", "ips")}

            check("not screened is a fact still needed, not a no", await fit(legacy, bina_m, bina), ("needs_fact", {"values_screen": "missing"}))
            check("recorded non-compliant is a no", await fit(broad, bina_m, bina), ("not_for", {"values_screen": "gate"}))
            check("compliant passes", (await fit(shar, bina_m, bina))[0], "fits")

            print("\n=== Who reads ===")
            await refused("research reads no client's overlay", research.read_overlay({"mandate_id": str(amina_m.id)}), "by product")
            await refused("nor a household's", research.read_overlay({"household_id": str(amina.id)}), "by product")
            firm_wide = await research.read_overlay({})
            check("research sees no mandate on the firm view", (firm_wide["view"], firm_wide["mandates"], firm_wide["disagreements"] >= 1),
                  ("firm", [], True))
            check("an adviser does", sorted(m["mandate"] for m in (await adviser.read_overlay({}))["mandates"]),
                  ["Amina mandate", "Bina mandate", "Fay mandate"])
            house = await ex(R.COMPLIANCE).read_overlay({"household_id": str(amina.id)})
            check("a household's", (house["view"], [m["mandate"] for m in house["mandates"]], house["household_id"]),
                  ("household", ["Amina mandate"], str(amina.id)))
            await refused("another firm's mandate", ex(R.ADVISER, other).read_overlay({"mandate_id": str(amina_m.id)}), "not found")
            await refused("another firm's household", ex(R.ADVISER, other).read_overlay({"household_id": str(amina.id)}), "not found")
            await refused("a client", ex(R.CLIENT).read_overlay({}), "read_my_ips")
            theirs = ips.client_terms(ips.terms_view(await ips.in_force(s, amina_m.id)))
            check("a client reads the screens and substitutes they accepted", ([r["label"] for r in theirs["required_screens"]],
                                                                             [x["buy_symbol"] for x in theirs["substitutions"]]),
                  (["Shariah"], ["SHAR", "SUKUK"]))
            check("and nothing found against them", [k for k in theirs if k in ("findings", "unassessed", "status", "recorded_by")], [])
            check("terms with neither carry neither key", [k for k in ips.client_terms(ips.terms_view(await ips.in_force(s, cara_m.id)))
                                                           if k in ("required_screens", "substitutions")], [])
            next_ = follow_ups.derive(R.ADVISER, [{"tool_key": "read_overlay", "inputs": {}, "result": view}])
            check("a next step is offered", "How does Amina mandate read against its IPS?" in next_, True)

            print("\n=== Removing ===")
            await adviser.record_overlay_terms({"mandate_id": str(amina_m.id), "accepted_on": today.isoformat(), "document": "IPS addendum 5, test",
                                                "reason": "Client withdrew both", "required_screens": ["none"], "substitutions": ["none"]})
            last = await ips.in_force(s, amina_m.id)
            check("'none' removes both, in a new version", (last.version, last.required_screens, last.substitutions), (4, None, None))
            check("and nothing is barred", await vo.bars(s, firm, amina_m), {})
            check("earlier versions stand as recorded", (await s.execute(select(func.count()).select_from(InvestmentPolicy).where(
                InvestmentPolicy.mandate_id == amina_m.id))).scalar(), 4)
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


def vo_tools() -> tuple:
    return "read_overlay", "record_instrument_screen", "record_overlay_terms"


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
