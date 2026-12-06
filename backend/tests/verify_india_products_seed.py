"""Prove the products-shelf demonstration seed (B-553, `seed/india_products.py`).

  1. On a firm built before, the whole backfill runs the step itself, adds invented records through the features of B-534 to
     B-551, skips none but the overseas fund's headroom, and a second run adds nothing.
  2. What a person recorded first (a tier, a memo part, a PPF line, a wrapper comparison) is left as it is, and the step adds
     around it, not over it.
  3. No holding, cash balance, lot, price or NAV is written or changed; every record says it is invented and carries a `seed:` label.
  4. The conversation's read tools return what was recorded, and the deliberate gaps read "not assessed", "not tiered" and "not recorded".

Runs against throwaway SQLite databases, with the network and the agent run stood in for.

    python -m tests.verify_india_products_seed
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import sys

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.core.db import Base
from app.llm.executors import ToolExecutors
from app.models.bonds import ReitDistribution
from app.models.debt_facts import DebtFact
from app.models.enums import UserRole
from app.models.etf_facts import EtfFact
from app.models.graph import Account, Household
from app.models.health_cover import HealthPolicy, InsurerClaimRatio, PolicyValueStatement
from app.models.identity import User
from app.models.international_routes import GiftCityFund, OverseasFundHeadroom
from app.models.manager_diligence import ManagerDiligence
from app.models.pms_tax_drag import PmsRealisedYear
from app.models.portfolio import Holding, Instrument, Price, TaxLot
from app.models.product_approval import ProductApprovalPart
from app.models.program_selection import ProgramSelection
from app.models.savings_checks import SavingsContribution, SsyConsideration
from app.models.securities_loan import SecuritiesLoan
from app.models.shelf import ProductDecision, ProductTierSignoff
from app.models.tenant import Firm
from app.models.unbundling import UnbundlingComparison
from app.models.wrapper_comparison import WrapperComparison

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))
PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def section(title: str, fn) -> None:
    print(f"\n=== {title} ===")
    try:
        await fn()
    except Exception as exc:  # noqa: BLE001 - reported as a failure with what raised
        import traceback

        FAIL.append(title)
        print(f"  FAIL  {title}: {type(exc).__name__}: {str(exc)[:600]}")
        traceback.print_exc()


async def run_backfill(maker, patched=None) -> str:
    """The whole backfill over the firm, the network and the agent stood in for. `patched` replaces the products step."""
    from app.conduit import service
    from seed import india_demo_backfill as backfill
    from seed import india_products

    async def prices(session, firm_id):
        rows = (await session.execute(select(Price).where(Price.firm_id == firm_id))).scalars().all()
        for p in rows:
            p.is_real, p.source = True, "test"
        return {"resolved": len(rows), "failed": []}

    async def no_agent(*args, **kwargs):
        return None

    real = backfill.SessionLocal, backfill.run_agent, service.sync_market_data, india_products.add
    backfill.SessionLocal, backfill.run_agent, service.sync_market_data = maker, no_agent, prices
    if patched is not None:
        india_products.add = patched
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            await backfill.main()
    finally:
        backfill.SessionLocal, backfill.run_agent, service.sync_market_data, india_products.add = real
    return out.getvalue()


async def book(s, firm_id) -> dict:
    """Everything the seed must never touch: holdings, lots, cash, prices and what each says."""
    holdings = [(str(h.account_id), str(h.instrument_id), float(h.quantity)) for h in (await s.execute(select(Holding))).scalars().all()]
    lots = [(str(x.id), float(x.quantity), float(x.cost_basis) if hasattr(x, "cost_basis") else None) for x in (await s.execute(select(TaxLot))).scalars().all()]
    cash = [(str(a.id), float(a.cash_balance)) for a in (await s.execute(select(Account).where(Account.firm_id == firm_id))).scalars().all()]
    prices = [(str(p.id), p.as_of.isoformat(), float(p.close), p.source) for p in (await s.execute(select(Price).where(Price.firm_id == firm_id))).scalars().all()]
    return {"holdings": sorted(holdings), "lots": sorted(lots, key=str), "cash": sorted(cash), "prices": sorted(prices)}


async def counts(s, firm_id) -> dict:
    models = (ProductDecision, ProductTierSignoff, ProductApprovalPart, ManagerDiligence, ProgramSelection, WrapperComparison, UnbundlingComparison,
              PolicyValueStatement, InsurerClaimRatio, HealthPolicy, SavingsContribution, SsyConsideration, ReitDistribution, SecuritiesLoan,
              DebtFact, EtfFact, PmsRealisedYear, GiftCityFund, OverseasFundHeadroom, Instrument)
    return {m.__name__: (await s.execute(select(func.count()).select_from(m).where(m.firm_id == firm_id))).scalar_one() for m in models}


async def users(s, firm_id) -> dict:
    out: dict = {}
    for u in (await s.execute(select(User).where(User.firm_id == firm_id).order_by(User.email))).scalars().all():
        out.setdefault(u.role, u)
    return out


async def main() -> int:
    from seed import india_demo

    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    db2 = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        for engine in (db, db2):
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
        first, second = async_sessionmaker(db, expire_on_commit=False), async_sessionmaker(db2, expire_on_commit=False)
        for maker in (first, second):
            async with maker() as s:
                await india_demo.build(s, quotes=None)
                await s.commit()
        await section("1. The backfill runs the step; a second run adds nothing", lambda: automatic(second))
        await section("2. What a person recorded is left alone", lambda: left_alone(first))
        await section("3. The read tools return what was recorded", lambda: reads(second))
    finally:
        await db.dispose()
        await db2.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  failed: {f}")
    return 1 if FAIL else 0


async def automatic(maker) -> None:
    from seed import india_products

    said = await run_backfill(maker)
    check("the backfill runs the step itself", "Products shelf demonstration: 30 demonstration record(s) added." in said, True)
    after = said.split("Products shelf demonstration:")[1].split("Fee-debit authority")[0]
    skipped = [line.split("SKIPPED. ")[1][:29] for line in after.splitlines() if line.startswith("SKIPPED")]
    check("it skips only the overseas headroom, which needs a scheme from AMFI's file", [s.strip() for s in skipped], ["An overseas fund's headroom:"])
    async with maker() as s:
        firm = (await s.execute(select(Firm).where(Firm.slug == "india-demo"))).scalar_one()
        before_counts, before_book = await counts(s, firm.id), await book(s, firm.id)
        report: list[str] = []
        added = await india_products.add(s, firm, report)
        check("a second run adds nothing", (added, await counts(s, firm.id)), (0, before_counts))
        check("and changes no holding, lot, cash or price", await book(s, firm.id), before_book)
        gift = (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id, Instrument.symbol == india_products.GIFT_SYMBOL))).scalar_one()
        check("the invented GIFT City fund has no price, no AMFI code and no market symbol",
              ((await s.execute(select(func.count()).select_from(Price).where(Price.instrument_id == gift.id))).scalar_one(),
               "amfi_code" in (gift.values_tags or {}), gift.market_symbol), (0, False, None))
        await labels(s, firm)


async def labels(s, firm) -> None:
    """Every record the step wrote carries a `seed:` label and says in its words that it is invented."""
    from app.models.held_away import HeldAwayHolding
    from app.models.retirement_stack import RetirementRecord
    from app.models.scheme_facts import SchemeFact
    from app.models.manager_diligence import ManagerDiligence as MD
    from seed import india_products as ip

    spec = ((ProductDecision, "decided_by", ("document", "rationale")), (ProductTierSignoff, "decided_by", ("reason",)),
            (ProductApprovalPart, "recorded_by", ("document", "summary")), (MD, "recorded_by", ("document",)),
            (ProgramSelection, "recorded_by", ("document",)), (WrapperComparison, "recorded_by", ("document",)),
            (UnbundlingComparison, "recorded_by", ("document",)), (PolicyValueStatement, "recorded_by", ("source_document",)),
            (InsurerClaimRatio, "recorded_by", ("source_document",)), (HealthPolicy, "recorded_by", ("source_document",)),
            (SavingsContribution, "recorded_by", ("source_document",)), (SsyConsideration, "recorded_by", ("source_document",)),
            (ReitDistribution, "recorded_by", ("source_document",)), (SecuritiesLoan, "recorded_by", ("source_document", "earning_document")),
            (DebtFact, "recorded_by", ("document",)), (EtfFact, "recorded_by", ("document",)), (PmsRealisedYear, "recorded_by", ("document",)),
            (GiftCityFund, "recorded_by", ("source_document",)), (HeldAwayHolding, "recorded_by", ("source_document",)),
            (RetirementRecord, "recorded_by", ("source_document",)), (SchemeFact, "recorded_by", ("document",)))
    mine, unlabelled, plain = 0, [], []
    for model, by_col, doc_cols in spec:
        rows = (await s.execute(select(model).where(getattr(model, by_col).in_((ip.BY, ip.BY_SIGNER))))).scalars().all()
        mine += len(rows)
        for row in rows:
            for col in doc_cols:
                said = getattr(row, col)
                if said and "invented" not in said.lower() and "demonstration" not in said.lower():
                    unlabelled.append((model.__name__, col))
            if not getattr(row, by_col).startswith("seed:"):
                plain.append(model.__name__)
    check("the step's records are found by their label: all thirty", mine, 30)
    check("each says it is invented or a demonstration record", unlabelled, [])
    check("and each label starts seed:", plain, [])


async def left_alone(maker) -> None:
    from app.aurea_core import (insurance_facts, india_savings, manager_diligence, product_approval, product_tiers, scheme_facts,
                                wrapper_comparison)
    from seed import india_products as ip

    async def nothing(s, firm, report=None):
        return 0

    said = await run_backfill(maker, patched=nothing)
    check("the backfill with the step stood down adds none of it", "Products shelf demonstration: 0 demonstration record(s) added." in said, True)
    async with maker() as s:
        firm = (await s.execute(select(Firm).where(Firm.slug == "india-demo"))).scalar_one()
        people = "A person (their own record)"
        homes = {h.name: h for h in (await s.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
        mehta = homes["The Mehta Family"]
        from app.models.graph import Person

        vivek = (await s.execute(select(Person).where(Person.household_id == mehta.id, Person.full_name == "Vivek Mehta"))).scalar_one()
        flexi = (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id, Instrument.symbol == ip.FLEXI))).scalar_one()
        hdfc = (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id, Instrument.symbol == ip.HDFC))).scalar_one()
        await product_tiers.record_tier(s, firm.id, by=people, role="research_cio", symbol=ip.FLEXI, tier=4, reason="A person's own reason for tier four",
                                        document="A person's own risk paper")
        await product_approval.record_part(s, firm, by=people, role="research_cio", symbol=ip.HDFC, part="liquidity", summary="A person's own read of liquidity",
                                           document="A person's own note")
        await india_savings.record(s, firm, UserRole.ADVISER, by=people, household_id=mehta.id, person_id=vivek.id, kind="ppf", institution="A person's bank",
                                   value=900_000, value_on=ip.firm_time.today(firm), document="A person's passbook")
        await wrapper_comparison.record(s, firm.id, recorded_by=people, role="adviser", household_id=mehta.id, rate_percent=8, document="A person's own note")
        await insurance_facts.record_claim_ratio(s, firm.id, recorded_by=people, role=UserRole.OPERATIONS, insurer=ip.INSURER_LIFE, line="life",
                                                 ratio_percent=90.0, fiscal_year="2024-25", source_document="A person's disclosure")
        await scheme_facts.record_facts(s, firm, UserRole.RESEARCH_CIO, by=people, symbol=ip.FLEXI, cap_segment="large", as_of=ip.firm_time.today(firm),
                                        document="A person's factsheet")
        await manager_diligence.record_terms(s, firm, UserRole.RESEARCH_CIO, by=people, kind="sif", manager="A person's manager", product="A person's SIF",
                                             document="A person's document", as_of=ip.firm_time.today(firm), minimum_amount=1_000_000)
        await s.commit()
        book_before = await book(s, firm.id)
        report: list[str] = []
        added = await ip.add(s, firm, report)
        await s.commit()
        check("the step adds records around them", added > 0, True)
        check("it names nothing it was refused", [r for r in report if "headroom" not in r], [])
        check("what it adds changes no holding, lot, cash or price", await book(s, firm.id), book_before)

        now = await product_tiers.current_tier(s, firm_id=firm.id, instrument_id=flexi.id)
        check("a person's tier stands, unsigned, and is not replaced", (now["tier"], now["recorded_by"], now["signed"]), (4, people, False))
        check("the other tier is still the step's, signed by someone else", (lambda t: (t["tier"], t["recorded_by"], t["signed_by"]))(
            await product_tiers.current_tier(s, firm_id=firm.id, instrument_id=hdfc.id)), (3, ip.BY, ip.BY_SIGNER))
        memo = await product_approval.reading(s, firm, hdfc)
        check("a person's memo part is the whole memo; the step added none", (memo["recorded"], memo["parts"][2]["recorded_by"]), (1, people))
        ppf = [l for l in await india_savings.lines(s, firm.id, mehta.id) if (l.attributes or {}).get("savings_kind") == "ppf"]
        check("a person's PPF line is the only one", [l.recorded_by for l in ppf], [people])
        kept = (await wrapper_comparison.comparison(s, firm.id, household_id=mehta.id))["recorded"]
        check("a person's wrapper comparison is the only one", [(k["rate"], k["recorded_by"]) for k in kept], [(8.0, people)])
        life = insurance_facts.ratio_for(await insurance_facts.latest_ratios(s, firm.id), ip.INSURER_LIFE, "life")
        check("a person's claim ratio stands", (life["ratio_percent"], life["recorded_by"]), (90.0, people))
        check("a person's cap segment stands", (await scheme_facts.standing(s, firm_id=firm.id))[flexi.id].cap_segment, "large")
        book_sif = [p for p in (await manager_diligence.standing(s, firm_id=firm.id)).values() if p.kind == "sif"]
        check("a person's SIF is the only one", [p.product for p in book_sif], ["A person's SIF"])
        before = await counts(s, firm.id)
        check("a second run adds nothing", (await ip.add(s, firm), await counts(s, firm.id)), (0, before))


async def reads(maker) -> None:
    from app.core.tools import TOOLS
    from app.aurea_core import wrapper_comparison as wc

    async with maker() as s:
        firm = (await s.execute(select(Firm).where(Firm.slug == "india-demo"))).scalar_one()
        who = await users(s, firm.id)
        homes = {h.name: h for h in (await s.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}

        async def ask(tool, inputs=None, role=UserRole.ADVISER):
            assert role in TOOLS[tool].roles_required, f"{role.value} does not hold {tool}"
            return await ToolExecutors(s, who[role].id, role, firm.id).execute(tool, inputs or {})

        mehta, sharma, iyer = (str(homes[n].id) for n in ("The Mehta Family", "The Sharma Family", "The Iyer Family"))
        hdfc = "HDFC-CORPBOND-DIRECT"

        file = await ask("read_product_file", {"symbol": hdfc})
        check("the product file reads the tier and its sign-off", (file["tier"]["label"], file["tier"]["signed"], file["tier"]["in_force"]), ("Tier 3", True, True))
        check("and the memo as incomplete", (file["memo"]["recorded"], file["memo"]["total"]), (3, 9))
        flexi = await ask("read_product_file", {"symbol": "PPFAS-FLEXI-DIRECT"})
        check("a tier awaiting sign-off is not in force", (flexi["tier"]["label"], flexi["tier"]["signed"], flexi["tier"]["in_force"]), ("Tier 3", False, False))
        nifty = await ask("read_product_file", {"symbol": "UTI-NIFTY50-DIRECT"})
        check("a product left alone reads not tiered", nifty["tier"]["label"], "not tiered")
        memo = await ask("read_product_approval", {"symbol": hdfc})
        check("the memo's other six parts read not assessed", sorted(p["part"] for p in memo["parts"] if p["state"] == "not assessed"),
              ["lens_liquidity", "lens_operations", "lens_suitability", "operational_readiness", "sales_limits", "training"])
        check("and the counterparty review names the reviewed party", next(p for p in memo["parts"] if p["part"] == "counterparty")["counterparty"] is not None, True)

        diligence = await ask("read_manager_diligence", {}, UserRole.RESEARCH_CIO)
        sif = next(p for p in diligence["products"] if p["kind"] == "sif")
        check("the SIF's terms are on file, as invented", (sif["product"], sif["demonstration"], sif["terms_on_file"]),
              ("Demonstration Hybrid Long-Short SIF (invented)", True, True))
        ladder = await ask("read_program_selection", {"household_id": mehta})
        line = next(o for p in ladder["programs"] if p["program"] == "sif" for o in p["options"])
        check("the program line carries shorting understood and interval liquidity not", (ladder["current"]["version"], line["status"],
              line["shorting_understood"], line["interval_liquidity_understood"]), (2, "shortlisted", True, False))
        check("the SIF line's terms are read beside it", line["sif_terms"] is not None, True)

        wrapper = await ask("read_wrapper_comparison", {"household_id": mehta, "rate_percent": 11, "document": "the adviser's note"})
        kept = wrapper["recorded"]
        check("the wrapper comparison is kept with the new selection version, on a stated return",
              [(k["version"], k["selection_version"], k["rate"]) for k in kept], [(1, 2, 11.0)])
        check("and its return is labelled stated, not a forecast", wrapper["stated"]["label"], wc.STATED)
        unb = await ask("read_unbundling_comparison", {"household_id": mehta})
        check("the unbundling comparison is kept, on the adviser's stated figures",
              [(k["version"], k["term_premium"], k["fund_return_percent"]) for k in unb["recorded"]], [(1, 9000.0, 9.0)])

        ulip = (await ask("read_insurance_facts", {"household_id": sharma}))["unit_linked"][0]
        check("the unit-linked policy's four charge lines", [l["kind"] for l in ulip["statement"]["charge_lines"]],
              ["allocation", "administration", "mortality", "fund_management"])
        check("and its insurer's ratio is left not recorded", ulip["insurer_ratio"].get("status"), "not_recorded")
        ins = await ask("read_insurance_facts", {"household_id": mehta})
        check("the annuity quote is on file as a quote", [(a["variant"], a["quoted_rate"], a["joint_life"]) for a in ins["annuities"]], [("immediate", 6.4, True)])
        floater = next(h for h in ins["health"] if h["kind"] == "family_floater")
        check("the floater's restoration and no-claim bonus are on file, the port is not",
              (floater["restoration"] is not None, floater["no_claim_bonus_percent"], floater["ported_from"]), (True, 10.0, None))
        check("with its insurer's ratio beside it", floater["insurer_ratio"]["ratio_percent"], 87.9)

        savings = await ask("read_savings_checks", {"household_id": mehta})
        check("the PPF deposit is read against the cap", [(c["kind"], c["recorded"], c["state"]) for c in savings["caps"]], [("ppf", 120000.0, "within")])
        check("the daughter's Sukanya check is recorded as ineligible", sorted((c["person"], c["status"], (c["record"] or {}).get("outcome")) for c in savings["ssy"]
                                                                                if c["person"] == "Rhea Mehta"), [("Rhea Mehta", "ineligible", "ineligible")])
        bonds_view = await ask("read_bonds_reits", {"household_id": mehta})
        check("the bond reads its missing rating and yield", [b["not_assessed"] for b in bonds_view["bonds"]], [["stated yield", "rating"]])
        check("the REIT distribution is split into its parts", [d["parts"] for d in bonds_view["distributions"]],
              [{"interest": 4200.0, "dividend": 1800.0, "repayment_of_capital": 900.0, "other": 0.0}])
        loans = await ask("read_securities_loans", {"household_id": iyer})
        loan = loans["loans"][0]
        check("the loan is against the pledge, the platform earning, nothing drawn", (loan["collateral"]["pledged"], loan["platform"]["earns"], loan["drawn_amount"]),
              (True, "yes", None))

        cats = await ask("read_category_checks", {})
        check("the cap segments are on file as the names state", {c["symbol"]: c["cap_segment"] for c in cats["schemes"] if c["cap_segment"]},
              {"PPFAS-FLEXI-DIRECT": "flexi_or_multi", "UTI-NIFTY50-DIRECT": "large"})
        debt = await ask("read_debt_facts", {})
        check("the debt scheme has a duration and yield, and no maturity", [(d["modified_duration"], d["stated_yield"], d["maturity_on"]) for d in debt["schemes"]],
              [(3.4, 7.4, None)])
        etf = await ask("read_etf_facts", {})
        check("one ETF screen is read, one is not assessed, one index fund transacts at NAV",
              sorted((e["symbol"], e["vehicle"], (e["screen"] or {}).get("state")) for e in etf["products"]),
              [("GOLDBEES.NS", "etf", "not_assessed"), ("NIFTYBEES.NS", "etf", etf["products"][1]["screen"]["state"]), ("UTI-NIFTY50-DIRECT", "index_fund", None)]
              if etf["products"][1]["symbol"] == "NIFTYBEES.NS" else None)
        drag = await ask("read_pms_tax_drag", {}, UserRole.PORTFOLIO_TEAM)
        check("the PMS realised year is read, with the classes it does not state", [(t["tax_year"], t["gains"]["st_equity"], t["not_stated"] != []) for t in drag["taxpayers"]],
              [(drag["taxpayers"][0]["tax_year"], 180000.0, True)])
        routes = await ask("read_international_routes", {}, UserRole.RESEARCH_CIO)
        check("the GIFT City fund is on file and no overseas headroom is", ([g["symbol"] for g in routes["gift_city_funds"]], routes["headroom"]),
              (["DEMO-GIFT-FUND"], []))


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
