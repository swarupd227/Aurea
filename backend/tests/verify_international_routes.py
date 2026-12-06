"""Prove the international routes (B-548, L200-6 section 7, row R33).

The three ways to hold an overseas exposure are read from what a person recorded: an overseas fund's headroom is what the fund house's notice states
(the industry figures held beside it are assumed and unreviewed), a GIFT City fund is a kind recorded from its document, and a direct holding's
foreign-asset items are laid out as items to confirm, never as what the law requires. The three routes sit side by side on cost, tax and liquidity, each
cell a recorded fact, a named estimate or "not assessed", ranked by nothing. Every write is a tool behind a Confirm card, held by the roles that keep it.

Builds a small Indian firm on a throwaway SQLite database (no network).

    python -m tests.verify_international_routes
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import anchor_map, firm_time, international_routes as ir, law_figures, lrs, scheme_facts
from app.api import licences as licences_api
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import MarketType, UserRole
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.india_batch_a import LrsRemittance
from app.models.india_batch_c import SchemeTer
from app.models.international_routes import GiftCityFund, OverseasFundHeadroom
from app.models.portfolio import Holding, Instrument, Price, TaxLot
from app.models.tenant import Firm

PASS, FAIL = [], []
R = UserRole
ROOT = Path(__file__).resolve().parents[2]
TOOL_KEYS = ("read_international_routes", "check_foreign_asset_items", "compare_international_routes", "record_overseas_fund_headroom",
             "record_gift_city_fund", "record_foreign_holding")


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, contains: str | None = None) -> None:
    try:
        await coro
    except (ir.RouteError, ExecutorError, ValueError) as e:
        ok = contains is None or contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:130]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            zero = {"fee_bps": 0, "fee_minimum": 0}
            india = Firm(id=uuid.uuid4(), name="Ganga", slug="ganga", jurisdiction="IN", regulator="SEBI", base_currency="INR",
                         settings={"timezone": "Asia/Kolkata", "demonstration": True, "execution": zero})
            nz = Firm(id=uuid.uuid4(), name="Tui", slug="tui", jurisdiction="NZ", regulator="FMA", base_currency="NZD", settings={"execution": zero})
            s.add_all([india, nz])
            await s.flush()
            today = firm_time.today(india)
            hh = Household(id=uuid.uuid4(), firm_id=india.id, name="The Rao Family", values={})
            s.add(hh)
            await s.flush()
            mia = Person(id=uuid.uuid4(), firm_id=india.id, household_id=hh.id, full_name="Mia Rao", profile={})
            ravi = Person(id=uuid.uuid4(), firm_id=india.id, household_id=hh.id, full_name="Ravi Rao", profile={})
            s.add_all([mia, ravi])
            await s.flush()
            users = {}
            for key, role, f, person in (("ann", R.ADVISER, india, None), ("para", R.PARAPLANNER, india, None), ("cora", R.COMPLIANCE, india, None), ("ops", R.OPERATIONS, india, None),
                                         ("res", R.RESEARCH_CIO, india, None), ("pt", R.PORTFOLIO_TEAM, india, None), ("cli", R.CLIENT, india, mia), ("nann", R.ADVISER, nz, None)):
                users[key] = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t.test", full_name=key.title(), hashed_password="x", role=role, is_active=True,
                                  person_id=person.id if person else None)
                s.add(users[key])
            await s.flush()

            def ex(key):
                u = users[key]
                return ToolExecutors(s, u.id, u.role, u.firm_id)

            def scheme(sym, name, plan="direct"):
                return Instrument(id=uuid.uuid4(), firm_id=india.id, symbol=sym, name=name, asset_class="equity", market_type=MarketType.PUBLIC, currency="INR",
                                  values_tags={"amfi_code": sym[-5:], "scheme": name, "fund_plan": plan, "tax_class": "specified_fund"})
            feeder = scheme("FEED10001", "Demo Global Feeder Fund")
            quiet = scheme("QUIE10002", "Demo Quiet International Fund")
            us_etf = Instrument(id=uuid.uuid4(), firm_id=india.id, symbol="VTIX", name="A US index ETF (demonstration)", asset_class="equity", market_type=MarketType.PUBLIC,
                                currency="USD", values_tags={"tax_class": "foreign_shares"})
            gift = Instrument(id=uuid.uuid4(), firm_id=india.id, symbol="GIFTA", name="A GIFT City global fund (demonstration)", asset_class="equity", market_type=MarketType.PUBLIC,
                              currency="USD", values_tags={})
            plain = Instrument(id=uuid.uuid4(), firm_id=india.id, symbol="NIFTYX", name="A rupee index fund (demonstration)", asset_class="equity", market_type=MarketType.PUBLIC,
                               currency="INR", values_tags={})
            s.add_all([feeder, quiet, us_etf, gift, plain])
            await s.flush()
            s.add(Price(firm_id=india.id, instrument_id=us_etf.id, as_of=today - timedelta(days=2), close=250, currency="USD", source="yahoo", is_real=True))
            s.add(Price(firm_id=india.id, instrument_id=gift.id, as_of=today, close=10, currency="USD", source="synthetic", is_real=False))
            mandate = Mandate(id=uuid.uuid4(), firm_id=india.id, person_id=mia.id, name="Mia advisory", mandate_type="advisory", suitability={}, constraints={})
            s.add(mandate)
            await s.flush()
            acct = Account(id=uuid.uuid4(), firm_id=india.id, mandate_id=mandate.id, name="Mia overseas", currency="INR", custodian="Broker", cash_balance=0)
            s.add(acct)
            await s.flush()
            hold = Holding(id=uuid.uuid4(), firm_id=india.id, account_id=acct.id, instrument_id=us_etf.id, quantity=40, market_value=800_000, cost_basis=700_000)
            s.add(hold)
            await s.flush()
            s.add(TaxLot(firm_id=india.id, holding_id=hold.id, quantity=40, cost_per_unit=17_500, acquired_on=today - timedelta(days=500)))
            s.add(SchemeTer(firm_id=india.id, scheme="Demo Global Feeder Fund", plan="direct", ter_pct=0.85, as_of=today - timedelta(days=40), source_document="Scheme document, filed", recorded_by="r"))
            await s.flush()
            doc_day = (today - timedelta(days=40)).isoformat()
            await scheme_facts.record_facts(s, india, R.RESEARCH_CIO, by="res@t.test", symbol="FEED10001", document="Scheme information document, filed", as_of=doc_day,
                                            cap_segment="international", exit_load="1% within 365 days")
            await scheme_facts.record_facts(s, india, R.RESEARCH_CIO, by="res@t.test", symbol="QUIE10002", document="Scheme information document, filed", as_of=doc_day,
                                            cap_segment="international")
            await s.commit()
            notice = today - timedelta(days=3)
            head_terms = dict(symbol="FEED10001", limit_kind="securities", headroom_usd=50_000_000, notice_on=notice.isoformat(), document="Fund house notice, filed", subscriptions="limited")

            print("\n=== The tools and who holds them ===")
            for key in ("record_overseas_fund_headroom", "record_gift_city_fund"):
                check(f"{key} stops for a Confirm", TOOLS[key].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
                check(f"{key} is research's and the portfolio team's", {r.value for r in TOOLS[key].roles_required}, {"research_cio", "portfolio_team"})
            check("record_foreign_holding stops for a Confirm", TOOLS["record_foreign_holding"].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
            check("record_foreign_holding is the adviser's, paraplanner's and operations'", {r.value for r in TOOLS["record_foreign_holding"].roles_required}, {"adviser", "paraplanner", "operations"})
            for key in ("read_international_routes", "check_foreign_asset_items", "compare_international_routes"):
                check(f"{key} changes nothing", TOOLS[key].change_state, ToolChangeState.NO)
            check("a client holds none of them", [k for k in TOOL_KEYS if k in CLIENT_TOOLS or R.CLIENT in TOOLS[k].roles_required], [])
            check("a client's tool list carries none", [t for t in tools_for_role(R.CLIENT) if t in TOOL_KEYS], [])

            print("\n=== Overseas fund headroom: only what a notice states ===")
            before = await ir.overview(s, india, R.ADVISER)
            check("nothing on file reads as no headroom, and the unrecorded international schemes are named", (before["headroom"], before["schemes_without_notice"]),
                  ([], ["FEED10001", "QUIE10002"]))
            card = await ex("res").preview_change("record_overseas_fund_headroom", head_terms)
            labels = [r["label"] for r in card["rows"]]
            check("the card names the scheme, the headroom, the notice's day, the figure held and the evidence",
                  all(x in labels for x in ("Scheme", "Headroom the notice states", "Notice dated", "Industry figure held (assumed, not reviewed)", "Evidence")), True)
            check("a card writes nothing", (await s.execute(select(func.count()).select_from(OverseasFundHeadroom))).scalar(), 0)
            await refused("compliance may not record a headroom", ex("cora").preview_change("record_overseas_fund_headroom", head_terms), "research team")
            await refused("an adviser may not either", ex("ann").execute("record_overseas_fund_headroom", head_terms), "research team")
            await refused("a rupee instrument with no AMFI code is not a scheme here", ex("res").preview_change("record_overseas_fund_headroom", {**head_terms, "symbol": "VTIX"}), "AMFI")
            await refused("a limit that is neither securities nor ETF is refused", ex("res").preview_change("record_overseas_fund_headroom", {**head_terms, "limit_kind": "bonds"}), "securities")
            await refused("a notice dated ahead is refused", ex("res").preview_change("record_overseas_fund_headroom", {**head_terms, "notice_on": (today + timedelta(days=1)).isoformat()}), "ahead")
            await refused("no document is refused", ex("res").preview_change("record_overseas_fund_headroom", {**head_terms, "document": ""}), "document")
            await refused("no headroom figure is refused, never read as zero", ex("res").preview_change("record_overseas_fund_headroom", {k: v for k, v in head_terms.items() if k != "headroom_usd"}), "headroom")
            await refused("a subscription state the notice would not use is refused", ex("res").preview_change("record_overseas_fund_headroom", {**head_terms, "subscriptions": "full"}), "one of")
            out = await ex("pt").execute("record_overseas_fund_headroom", head_terms)
            await s.commit()
            row = out["headroom"][0]
            check("recorded: the headroom, the notice's day and the document", (row["symbol"], row["headroom_usd"], row["notice_on"], row["document"]),
                  ("FEED10001", 50_000_000.0, notice.isoformat(), "Fund house notice, filed"))
            check("the industry figure is shown beside it as held, and the headroom is below it", (row["industry_figure_usd"], row["above_industry_figure"]),
                  (law_figures.value("in_mf_overseas_securities_cap_usd"), False))
            check("the scheme with no notice stays not assessed", (await ir.overview(s, india, R.ADVISER))["schemes_without_notice"], ["QUIE10002"])
            await ex("pt").execute("record_overseas_fund_headroom", {**head_terms, "headroom_usd": 0, "notice_on": (today - timedelta(days=1)).isoformat(), "subscriptions": "suspended"})
            await s.commit()
            now = (await ir.overview(s, india, R.ADVISER))["headroom"]
            check("a later notice stands and the earlier one stays on file", (len(now), now[0]["headroom_usd"], now[0]["no_headroom"], now[0]["subscriptions"],
                                                                             (await s.execute(select(func.count()).select_from(OverseasFundHeadroom))).scalar()), (1, 0.0, True, "suspended", 2))
            await ex("pt").execute("record_overseas_fund_headroom", {**head_terms, "headroom_usd": 50_000_000, "notice_on": (today - timedelta(days=30)).isoformat(), "subscriptions": "open"})
            await s.commit()
            check("an older notice recorded late does not displace the newer", (await ir.overview(s, india, R.ADVISER))["headroom"][0]["headroom_usd"], 0.0)
            over = await ex("res").preview_change("record_overseas_fund_headroom", {**head_terms, "limit_kind": "etf", "headroom_usd": 2_000_000_000})
            check("a headroom above the industry figure is flagged on the card, not refused", any("above it" in r["value"] for r in over["rows"]), True)
            check("no bar reads a headroom: it blocks nothing", "overseas_fund_headroom" in (ROOT / "backend" / "app" / "aurea_core" / "shelf.py").read_text(encoding="utf-8"), False)
            check("the ledger holds the records", (await s.execute(select(func.count()).select_from(LedgerEntry).where(LedgerEntry.event_type == "overseas_fund_headroom_recorded"))).scalar(), 3)

            print("\n=== A GIFT City fund is a kind recorded from its document ===")
            gterms = dict(symbol="GIFTA", structure="IFSC fund scheme (the document's words)", fund_house="Demo Global AMC", notice_on=(today - timedelta(days=20)).isoformat(),
                          document="Fund document, filed", minimum_usd=5000, expense_ratio_pct=1.1, redemption_terms="Monthly, 30 days' notice", lock_in_months=12, lrs_applies="yes",
                          tax_note="As the document words it")
            gcard = await ex("res").preview_change("record_gift_city_fund", gterms)
            glabels = [r["label"] for r in gcard["rows"]]
            check("the card shows the structure in the document's words and the evidence", ("Structure (the document's words)" in glabels, "Evidence" in glabels), (True, True))
            await refused("a structure is required", ex("res").preview_change("record_gift_city_fund", {k: v for k, v in gterms.items() if k != "structure"}), "structure")
            await refused("whether a remittance counts is yes or no only", ex("res").preview_change("record_gift_city_fund", {**gterms, "lrs_applies": "maybe"}), "yes or no")
            await refused("an expense ratio out of range is refused", ex("res").preview_change("record_gift_city_fund", {**gterms, "expense_ratio_pct": 55}), "range")
            await refused("an instrument not on the shelf is refused", ex("res").preview_change("record_gift_city_fund", {**gterms, "symbol": "NOSUCH"}), "shelf")
            await refused("an adviser may not record one", ex("ann").execute("record_gift_city_fund", gterms), "research team")
            await ex("res").execute("record_gift_city_fund", gterms)
            await s.commit()
            gf = (await ir.overview(s, india, R.ADVISER))["gift_city_funds"]
            check("recorded as a GIFT City fund with its terms", (len(gf), gf[0]["kind"], gf[0]["fund_house"], gf[0]["minimum_usd"], gf[0]["lock_in_months"], gf[0]["lrs_applies"]),
                  (1, "gift_city_fund", "Demo Global AMC", 5000.0, 12, "yes"))
            await ex("res").execute("record_gift_city_fund", {"symbol": "NIFTYX", "structure": "Document's words", "fund_house": "Another AMC", "notice_on": today.isoformat(), "document": "A document, filed"})
            await s.commit()
            bare = next(g for g in (await ir.overview(s, india, R.ADVISER))["gift_city_funds"] if g["symbol"] == "NIFTYX")
            check("a term the document does not state reads not recorded, never a default", (bare["minimum_usd"], bare["expense_ratio_pct"], bare["lock_in_months"], bare["lrs_applies"], bare["tax_note"]),
                  (None, None, None, None, None))
            await s.execute(GiftCityFund.__table__.delete().where(GiftCityFund.instrument_id == plain.id))
            await s.commit()

            print("\n=== The foreign-asset checklist: items to confirm, never what the law requires ===")
            blank = await ex("ann").execute("check_foreign_asset_items", {"person_id": str(mia.id)})
            items = {i["key"]: i for i in blank["holdings"][0]["items"]}
            check("the overseas holding is found, the rupee scheme is not, and a person with none reads none on file",
                  ([h["symbol"] for h in blank["holdings"]], (await ex("ann").execute("check_foreign_asset_items", {"person_id": str(ravi.id)}))["state"]), (["VTIX"], "none_on_file"))
            check("the broker and country are not on file until a statement is recorded", (items["broker"]["state"], items["country"]["state"]), ("not_on_file", "not_on_file"))
            check("the cost and first day come from the book's lots", (items["cost"]["state"], items["first_acquired"]["state"], items["first_acquired"]["source"]), ("on_file", "on_file", "the book's lots"))
            check("the value is at the latest real price and says when it was priced", ("USD 10,000.00" in items["value"]["value"], (today - timedelta(days=2)).isoformat() in items["value"]["value"]), (True, True))
            check("income is never filled in and the two legal items are 'to confirm'", (items["income"]["state"], items["period"]["state"], items["whether"]["state"]), ("not_on_file", "to_confirm", "to_confirm"))
            check("remittances read not on file, which is not none made", items["remittances"]["state"], "not_on_file")
            check("the disclaimer says not legal advice and the wording is not reviewed", ("not legal advice" in blank["disclaimer"], "not reviewed by counsel" in blank["disclaimer"]), (True, True))
            check("the rule's counsel state is 'not reviewed' and the figure is assumed", (blank["figure"]["counsel"]["state"], blank["figure"]["source"].startswith("ASSUMED")), ("not_reviewed", True))
            hterms = dict(person_id=str(mia.id), symbol="VTIX", broker="Demo Overseas Broker", country="United States", statement_on=(today - timedelta(days=5)).isoformat(), document="Broker statement, filed")
            await refused("a rupee instrument is not a direct overseas holding", ex("ann").preview_change("record_foreign_holding", {**hterms, "symbol": "NIFTYX"}), "overseas")
            await refused("compliance may not record it", ex("cora").preview_change("record_foreign_holding", hterms), "adviser")
            await refused("an adviser of another firm cannot", ex("nann").preview_change("record_foreign_holding", hterms), "Indian firm")
            await refused("no broker is refused", ex("ann").preview_change("record_foreign_holding", {**hterms, "broker": ""}), "broker")
            hcard = await ex("ann").preview_change("record_foreign_holding", hterms)
            check("the card names the person, broker, country and evidence", all(x in [r["label"] for r in hcard["rows"]] for x in ("Person", "Overseas broker or custodian", "Country", "Evidence")), True)
            rec = await ex("para").execute("record_foreign_holding", hterms)
            await s.commit()
            items = {i["key"]: i for i in rec["holdings"][0]["items"]}
            check("recorded: the broker and country now stand", (items["broker"]["value"], items["country"]["value"]), ("Demo Overseas Broker", "United States"))
            s.add(LrsRemittance(firm_id=india.id, person_id=mia.id, remitted_on=today - timedelta(days=60), amount_usd=20_000, amount_inr=1_700_000, purpose="investment", bank="Demo Bank",
                                tcs=0, source_document="Bank advice, filed", recorded_by="r"))
            await s.commit()
            again = {i["key"]: i for i in (await ex("ann").execute("check_foreign_asset_items", {"person_id": str(mia.id)}))["holdings"][0]["items"]}
            check("a recorded remittance fills its item", (again["remittances"]["state"], "USD 20,000.00" in again["remittances"]["value"]), ("on_file", True))
            check("the foreign holding record is not a holding change", float((await s.execute(select(Holding.quantity).where(Holding.id == hold.id))).scalar()), 40.0)
            await refused("a client cannot read it", ex("cli").execute("check_foreign_asset_items", {"person_id": str(mia.id)}), None)

            print("\n=== The three routes side by side ===")
            cmp_ = await ex("ann").execute("compare_international_routes", {"feeder": "FEED10001", "direct": "VTIX", "gift": "GIFTA", "person_id": str(mia.id), "amount": 3_000_000})
            rows = {r["key"]: r for r in cmp_["rows"]}
            check("three lenses and every row has the three route columns", ({r["lens"] for r in cmp_["rows"]}, all(k in r for r in cmp_["rows"] for k in ("feeder", "direct", "gift"))),
                  ({"cost", "tax", "liquidity"}, True))
            check("the feeder's expense ratio is the recorded one with its document", (rows["cost_ratio"]["feeder"]["text"], rows["cost_ratio"]["feeder"]["source"]), ("0.85% a year, direct plan", "Scheme document, filed"))
            check("the feeder carries no tax at source: bought in rupees", rows["cost_tcs"]["feeder"]["text"].startswith("None"), True)
            check("the direct holding's expense ratio is not assessed", (rows["cost_ratio"]["direct"]["state"], rows["cost_ratio"]["direct"]["text"]), ("not_assessed", "Not assessed"))
            threshold = law_figures.value("in_lrs_tcs_threshold")
            above = max(1_700_000 + 3_000_000 - max(threshold, 1_700_000), 0)
            expect_tax = round(above * law_figures.value("in_lrs_tcs_rate_other"))
            direct_tcs = rows["cost_tcs"]["direct"]
            check("the direct tax at source is the lrs module's estimate, named as one", (direct_tcs["state"], str(expect_tax) in "".join(c for c in direct_tcs["text"] if c.isdigit())), ("estimate", True))
            check("the GIFT fund's cost and minimum are its document's", (rows["cost_ratio"]["gift"]["text"], "5,000" in rows["cost_minimum"]["gift"]["text"]), ("1.1% a year", True))
            check("the GIFT fund's tax at source is read only because its document says a remittance counts", rows["cost_tcs"]["gift"]["state"], "estimate")
            check("tax: the feeder's class is the recorded one, the direct's the instrument's, the GIFT's the document's words",
                  (rows["tax_class"]["feeder"]["text"], rows["tax_class"]["direct"]["text"], rows["tax_class"]["gift"]["text"]), ("Specified (debt) fund", "Foreign share", "As the document words it"))
            check("tax: the direct route reads the checklist's counts", "on file" in rows["tax_disclosure"]["direct"]["text"] and "to confirm" in rows["tax_disclosure"]["direct"]["text"], True)
            check("liquidity: the feeder's room is the latest notice (none left, suspended)", "USD 0 left" in rows["liq_access"]["feeder"]["text"] and "suspended" in rows["liq_access"]["feeder"]["text"], True)
            check("liquidity: the feeder's exit load is the recorded slab", rows["liq_exit"]["feeder"]["text"], "1% within 365 days")
            check("liquidity: the direct room is the year's remittance headroom from the bank's advices", "USD 230,000 left of USD 250,000" in rows["liq_access"]["direct"]["text"], True)
            check("liquidity: the GIFT exit is its recorded redemption and lock-in", rows["liq_exit"]["gift"]["text"], "Monthly, 30 days' notice; lock-in 12 months")
            check("no route is ranked and the note says so", ("No route is ranked" in cmp_["note"], "best" in str(cmp_["rows"]).lower()), (True, False))
            check("comparing writes no remittance", (await s.execute(select(func.count()).select_from(LrsRemittance))).scalar(), 1)
            nop = await ex("ann").execute("compare_international_routes", {"feeder": "FEED10001", "direct": "VTIX", "amount": 3_000_000})
            nrows = {r["key"]: r for r in nop["rows"]}
            check("with no person the tax at source and the remittance room are not assessed", (nrows["cost_tcs"]["direct"]["state"], nrows["liq_access"]["direct"]["state"]), ("not_assessed", "not_assessed"))
            check("an unchosen route is empty, not guessed", ([r["gift"] for r in nop["rows"]], nop["routes"]["gift"]), ([None] * len(nop["rows"]), None))
            qrows = {r["key"]: r for r in (await ex("ann").execute("compare_international_routes", {"feeder": "QUIE10002"}))["rows"]}
            check("a feeder with no notice, no ratio and no exit load reads not assessed throughout", (qrows["liq_access"]["feeder"]["state"], qrows["cost_ratio"]["feeder"]["state"], qrows["liq_exit"]["feeder"]["state"]),
                  ("not_assessed", "not_assessed", "not_assessed"))
            await refused("a GIFT route needs a recorded GIFT City fund", ex("ann").execute("compare_international_routes", {"gift": "VTIX"}), "not recorded as a GIFT")
            await refused("the direct route needs an overseas instrument", ex("ann").execute("compare_international_routes", {"direct": "NIFTYX"}), "not a direct")
            await refused("at least one route is named", ex("ann").execute("compare_international_routes", {}), "at least one")
            await refused("a client cannot compare", ex("cli").execute("compare_international_routes", {"feeder": "FEED10001"}), None)

            print("\n=== The firm's scope, the market, the page and the map ===")
            nzo = await ex("nann").execute("read_international_routes", {})
            check("a firm outside India reads 'not an Indian firm'", nzo["applies"], False)
            await refused("a New Zealand firm records nothing", ex("nann").preview_change("record_overseas_fund_headroom", head_terms), None)
            pack = await licences_api.international_routes_view(users["ann"], india, s)
            check("the page route carries the headroom, the GIFT funds and what each role may record", (len(pack["headroom"]), len(pack["gift_city_funds"]), pack["can_record_funds"], pack["can_record_holdings"]), (1, 1, False, True))
            by = {r.key: r for a in anchor_map.ANCHORS for r in a.rules}
            check("the overseas caps and the two new rules are on the anchor map, applied in international routes",
                  [by[k].applied_in for k in ("in_mf_overseas_securities_cap_usd", "in_mf_overseas_etf_cap_usd", "in_foreign_asset_disclosure_rule", "in_gift_city_fund_rule")], [("International routes",)] * 4)
            check("the new rules are assumed and valueless", [(law_figures.get(k).value, law_figures.get(k).source.startswith("ASSUMED")) for k in ("in_foreign_asset_disclosure_rule", "in_gift_city_fund_rule")], [(None, True), (None, True)])
            check("lrs still names GIFT City and overseas funds as not modelled", ("GIFT City" in " ".join(lrs.NOT_MODELLED), "mutual fund" in " ".join(lrs.NOT_MODELLED)), (True, True))
            src = (ROOT / "backend" / "app" / "aurea_core" / "international_routes.py").read_text(encoding="utf-8")
            check("the module writes no holding, cash, remittance or order", any(w in src for w in ("Holding(", "LrsRemittance(", "cash_balance =", "orders.place")), False)
            card_src = (ROOT / "frontend" / "app" / "workspace" / "components" / "artifacts" / "InternationalRoutesCard.tsx").read_text(encoding="utf-8")
            check("the card carries test ids for the three results", all(t in card_src for t in ("international-routes-card", "route-table", "foreign-asset-items", "gift-city-fund", "overseas-headroom")), True)
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
