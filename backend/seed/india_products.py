"""The L200-6 products shelf on the demonstration firm (B-553, gap-analysis item 20): invented facts through the features
B-534 to B-551, so the demonstration shows what each one reads, and what it leaves "not assessed".

Nothing here is a real fund house's, insurer's, bank's or rating agency's paper. Every record's document or source field says
it is a demonstration record, invented for the demonstration firm, and each `BY` label starts `seed:`. Each part goes
through the module a person's entry (and the Confirm card) goes through, in its own savepoint: a refusal skips that part alone,
is returned in `report` and logged. A part is written only where nothing is on file for its subject, whoever recorded it, so
nothing a person recorded is added to or replaced; a second run adds nothing.

It writes no holding, cash balance, lot, order, price or NAV. Held-away lines (a PPF, gold, a bond) are the household's own
statement lines and sit beside the managed book. Nothing is worked out here: a figure typed below is an invented figure from an
invented document, and no figure the feature would work out is supplied.

What is put on file, and what is left out on purpose:

  - tiers: HDFC-CORPBOND-DIRECT is Tier 3 and signed off by compliance (a different person from research), PPFAS-FLEXI-DIRECT is Tier 3 and
    awaits sign-off, and UTI-NIFTY50-DIRECT is left "not tiered". A tier sits on a shelf decision, so only a scheme the shelf already
    holds a decision on is tiered.
  - an approval memo on HDFC-CORPBOND-DIRECT: economics, tax and the counterparty review; the other six parts read "not assessed".
  - a SIF's terms (an invented product, an interval structure), and a new version of the Mehtas' program selection whose SIF line
    carries the structured items: shorting understood, interval liquidity NOT understood (the work still to do).
  - a wrapper comparison for the Mehtas on a return the adviser states (the return is "stated by the adviser, not a forecast").
  - insurance: a unit-linked policy's charge lines (a new statement of the Sharmas' seeded policy, same figures), an annuity quote,
    a health schedule's restoration and no-claim bonus (a renewed schedule of the Mehtas' own seeded floater, which it replaces),
    two claim-settlement ratios, and an unbundling comparison of Anjali Mehta's endowment. No portability fact is seeded.
  - savings and income: a PPF line and one deposit, a Sukanya check recorded as considered and ineligible for a daughter past ten, a
    digital gold line, a listed bond with no rating on file, and a REIT distribution split into its parts.
  - a loan against securities for the Iyers, against the pledge the demonstration already holds; nothing drawn.
  - scheme facts: a cap segment as the name states it, an invented debt scheme reading (no maturity), an ETF screen, an index fund,
    a PMS realised year, and a GIFT City fund with its terms.
  - Left out: an overseas fund's headroom, because it needs a scheme added by its AMFI code (AMFI's file), which a seed does
    not fetch. No NAV, price, index or rating figure from any real source is seeded.

Run from `seed.india_demo_backfill`, after the Mehtas, their policy statements, accounts and program selection.

    python -m seed.india_products
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import date, timedelta

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import (bonds, debt_facts, etf_facts, firm_time, health_cover, india_savings, insurance_facts, international_routes,
                            manager_diligence, markets, pms, pms_tax_drag, policy_values, product_approval, product_tiers,
                            program_selection, retirement_stack, savings_checks, scheme_facts, securities_loans, unbundling,
                            wrapper_comparison)
from app.core.db import SessionLocal
from app.core.logging import configure_logging
from app.models.bonds import ReitDistribution
from app.models.enums import AssetClass, MarketType, UserRole
from app.models.graph import Household, Person
from app.models.health_cover import HealthPolicy
from app.models.international_routes import OverseasFundHeadroom
from app.models.portfolio import Instrument
from app.models.protection import ProtectionPolicy
from app.models.savings_checks import SavingsContribution
from app.models.securities_loan import SecuritiesLoan
from app.models.shelf import ProductDecision
from app.models.tenant import Firm

log = structlog.get_logger(__name__)

SOURCE = "Demonstration record, invented for the demonstration firm"
NOT_REAL = "invented, not any real institution's paper"
BY = "seed: india products shelf (demonstration)"
BY_SIGNER = "seed: india products shelf, compliance sign-off (demonstration)"
MEHTA, SHARMA, IYER = "The Mehta Family", "The Sharma Family", "The Iyer Family"
HDFC, FLEXI, NIFTY = "HDFC-CORPBOND-DIRECT", "PPFAS-FLEXI-DIRECT", "UTI-NIFTY50-DIRECT"
NIFTY_ETF = "NIFTYBEES.NS"
GOLD_ETF = "GOLDBEES.NS"
GIFT_SYMBOL = "DEMO-GIFT-FUND"
SIF_MANAGER, SIF_PRODUCT = "A demonstration SIF manager (invented)", "Demonstration Hybrid Long-Short SIF (invented)"
BANK = "A demonstration bank (invented)"
INSURER_LIFE, INSURER_HEALTH = "Life insurer, endowment (demonstration)", "Health insurer (demonstration)"
STATED_RETURN = 11.0
# Errors a module refuses with. A part that raises one is skipped alone.
REFUSALS = (product_tiers.TierError, product_approval.ApprovalError, manager_diligence.DiligenceError, program_selection.ProgramError,
            wrapper_comparison.WrapperError, unbundling.UnbundlingError, insurance_facts.InsuranceFactsError, retirement_stack.StackError,
            policy_values.PolicyValueError, health_cover.HealthCoverError, savings_checks.CheckError, india_savings.SavingsError,
            bonds.BondError, securities_loans.LoanError, scheme_facts.SchemeError, debt_facts.DebtError, etf_facts.EtfError,
            pms_tax_drag.DragError, international_routes.RouteError)


def _doc(what: str) -> str:
    return f"{what} ({SOURCE})"


class _Run:
    """One run's state: the session, the firm, its day, and what was added."""

    def __init__(self, s: AsyncSession, firm: Firm, report: list[str] | None):
        self.s, self.firm, self.report = s, firm, report
        self.today = firm_time.today(firm)
        self.added = 0

    async def part(self, label: str, write) -> bool:
        try:
            async with self.s.begin_nested():
                await write()
        except REFUSALS as exc:
            if self.report is not None:
                self.report.append(f"{label}: skipped, {exc}")
            log.warning("india_products_skipped", part=label, why=str(exc)[:500])
            return False
        self.added += 1
        return True

    async def household(self, name: str) -> Household | None:
        home = (await self.s.execute(select(Household).where(Household.firm_id == self.firm.id, Household.name == name))).scalars().first()
        return home if home is not None and home.left_on is None else None

    async def person(self, home: Household, name: str) -> Person | None:
        return (await self.s.execute(select(Person).where(Person.firm_id == self.firm.id, Person.household_id == home.id,
                                                          Person.full_name == name, Person.deceased_on.is_(None)))).scalars().first()

    async def instrument(self, symbol: str) -> Instrument | None:
        return (await self.s.execute(select(Instrument).where(Instrument.firm_id == self.firm.id, Instrument.symbol == symbol))).scalars().first()

    def last_tax_year(self) -> str:
        market = markets.MARKETS["IN"]
        began = markets.tax_year(market, self.today)["start"]
        return markets.tax_year(market, began - timedelta(days=1))["label"]


# ── Product tiers, the memo and the SIF ──────────────────────────────────────────────────────────────────────

async def _tiers(r: _Run) -> None:
    for symbol, signed in ((HDFC, True), (FLEXI, False)):
        inst = await r.instrument(symbol)
        if inst is None:
            continue
        now = await product_tiers.current_tier(r.s, firm_id=r.firm.id, instrument_id=inst.id)
        if now["tier"] is None:
            decided = (await r.s.execute(select(func.count()).select_from(ProductDecision).where(ProductDecision.instrument_id == inst.id))).scalar_one()
            if not decided:
                if r.report is not None:
                    r.report.append(f"The tier of {symbol}: skipped, the shelf holds no decision on it, and a tier sits on one.")
                continue
            await r.part(f"The tier of {symbol}", lambda symbol=symbol: product_tiers.record_tier(
                r.s, r.firm.id, by=BY, role=UserRole.RESEARCH_CIO.value, symbol=symbol, tier=3,
                reason=f"Demonstration record: an invented tier that shows how the label is filed. Not research's view of the scheme. {SOURCE}.",
                document=_doc("Demonstration product risk paper, invented; no document of the scheme was read")))
            now = await product_tiers.current_tier(r.s, firm_id=r.firm.id, instrument_id=inst.id)
        # Sign off only a tier this seed recorded and nobody has signed: the person who recorded it may not.
        if signed and now["tier"] == 3 and now["recorded_by"] == BY and not now["signed"]:
            await r.part(f"The sign-off of {symbol}'s tier", lambda symbol=symbol: product_tiers.record_signoff(
                r.s, r.firm.id, by=BY_SIGNER, role=UserRole.COMPLIANCE.value, symbol=symbol,
                reason="Demonstration sign-off by compliance, a different person from research: invented, shows who signs a tier 3."))


async def _memo(r: _Run) -> None:
    inst = await r.instrument(HDFC)
    if inst is None:
        return
    memo = await product_approval.reading(r.s, r.firm, inst)
    if memo["recorded"]:
        return
    parts = (
        ("lens_economics", "Demonstration read of the scheme's costs and the expense ratio on file; no factsheet was read.", None),
        ("lens_tax", "Demonstration read of how the Act treats the unit, as the shelf's tax class states it; no tax opinion was read.", None),
        ("counterparty", "Demonstration review of the fund house: a placeholder showing where the review is filed; nothing about it was read.",
         "The scheme's fund house, as the shelf names it (demonstration review, invented)"))
    for part, summary, counterparty in parts:
        await r.part(f"The approval memo's {part}", lambda part=part, summary=summary, counterparty=counterparty: product_approval.record_part(
            r.s, r.firm, by=BY, role=UserRole.RESEARCH_CIO.value, symbol=HDFC, part=part, summary=summary,
            document=_doc("Demonstration approval memo, invented"), counterparty=counterparty))


async def _sif(r: _Run) -> None:
    book = await manager_diligence.standing(r.s, firm_id=r.firm.id)
    if any(p.kind == "sif" for p in book.values()):
        return
    await r.part("The demonstration SIF's terms", lambda: manager_diligence.record_terms(
        r.s, r.firm, UserRole.RESEARCH_CIO, by=BY, kind="sif", manager=SIF_MANAGER, product=SIF_PRODUCT,
        document=_doc("Demonstration strategy information document, invented"), as_of=r.today - timedelta(days=30),
        strategy_category="Hybrid long-short (as the invented document names it)", structure="interval", minimum_amount=1_000_000,
        subscription_terms="Demonstration record: monthly window, as the invented document states it",
        redemption_terms="Demonstration record: redeems only in a quarterly window on 15 days' notice, as the invented document states it",
        short_exposure_pct=25, sif_exit_load_terms="Demonstration record: 1% within 90 days, as the invented document states it"))


async def _selection(r: _Run, home: Household) -> None:
    """A new version of the Mehtas' selection whose SIF line carries the structured items, only where the seed's own
    version is the latest and its SIF line has none."""
    from seed import india_program_costs

    now = await program_selection.current(r.s, home.id, firm_id=r.firm.id)
    if now is None or not str(now["recorded_by"]).startswith("seed:"):
        return
    sif = next((o for o in now["options"] if o["program"] == "sif"), None)
    if sif is None or sif["status"] != "shortlisted" or any(sif.get(k) is not None for k in program_selection.SUITABILITY_ITEMS):
        return
    lines = []
    for o in now["options"]:
        line = {"program": o["program"], "status": o["status"], "reason": o["reason"], "product": o["product"], "symbol": o["symbol"],
                "derivative_statement": o["derivative_statement"], "quote_reference": o["quote_reference"]}
        if o["program"] == "sif":
            line.update(product=SIF_PRODUCT, symbol=None, shorting_understood=True, interval_liquidity_understood=False,
                        reason=f"Looked at again once the strategy's terms were on file: the client has understood that it goes short, and has "
                               f"not yet understood that it redeems only in its windows, so it stays shortlisted. {SOURCE}.")
        lines.append(line)
    mix = await india_program_costs.mix_on_file(r.s, r.firm)
    await r.part("The Mehtas' program selection, SIF items", lambda: program_selection.record(
        r.s, r.firm.id, recorded_by=BY, role="adviser", household_id=home.id, programs=lines, cost_lines=mix,
        document=_doc("Program selection review note, invented")))


async def _wrapper(r: _Run, home: Household) -> None:
    if (await wrapper_comparison.comparison(r.s, r.firm.id, household_id=home.id))["recorded"]:
        return
    await r.part("The Mehtas' wrapper comparison", lambda: wrapper_comparison.record(
        r.s, r.firm.id, recorded_by=BY, role="adviser", household_id=home.id, rate_percent=STATED_RETURN,
        document=_doc("Adviser's meeting note stating the return to compare on, which is a stated figure and not a forecast"),
        amount=2_500_000, months=60, hedge_derivative_share_percent=30))


# ── Insurance ────────────────────────────────────────────────────────────────────────────────────────────────

async def _ulip_charges(r: _Run, home: Household) -> None:
    policy = (await r.s.execute(select(ProtectionPolicy).join(Person, Person.id == ProtectionPolicy.person_id).where(
        ProtectionPolicy.firm_id == r.firm.id, Person.household_id == home.id, ProtectionPolicy.policy_number == "DEMO-ULIP-2290"))).scalars().first()
    if policy is None:
        return
    rows = (await policy_values.standing(r.s, r.firm.id, home.id)).get(policy.id) or []
    if not rows or rows[-1].product != "unit_linked" or rows[-1].charge_lines:
        return
    last = rows[-1]
    keep = {k: getattr(last, k) for k in ("premiums_paid", "annual_premium", "premium_years_left", "surrender_value", "paid_up_value", "fund_value",
                                         "maturity_on", "maturity_value", "maturity_basis", "commenced_on", "charges_stated")}
    keep = {k: (float(v) if hasattr(v, "quantize") else v) for k, v in keep.items()}
    await r.part("The unit-linked policy's charge lines", lambda: policy_values.record_statement(
        r.s, r.firm.id, recorded_by=BY, role=UserRole.OPERATIONS, policy_id=policy.id, product="unit_linked", statement_date=last.statement_date,
        source_document=_doc("Demonstration charge schedule for DEMO-ULIP-2290, invented"),
        charge_lines="allocation: 5% of premium; administration: 600 a year; mortality: 1,200 a year; fund management: 1.35% of fund", **keep))


async def _annuity(r: _Run, home: Household) -> None:
    if await retirement_stack.commercial_annuities(r.s, r.firm.id, home.id):
        return
    vivek, anjali = await r.person(home, "Vivek Mehta"), await r.person(home, "Anjali Mehta")
    if vivek is None:
        return
    await r.part("An annuity quote", lambda: retirement_stack.record_commercial_annuity(
        r.s, r.firm, UserRole.ADVISER, by=BY, person_id=vivek.id, insurer="A demonstration annuity insurer (invented)", variant="immediate",
        rate=6.4, return_of_purchase_price=True, joint_life=anjali is not None, joint_with=anjali.full_name if anjali else None,
        purchase_price=5_000_000, quote_date=r.today - timedelta(days=10), document=_doc("Demonstration annuity quote, invented")))


async def _health_terms(r: _Run, home: Household) -> None:
    """The Mehtas' seeded floater, renewed on a schedule that states restoration and a no-claim bonus. Only the seed's own policy,
    still without either, is replaced; the portability fact is left not recorded."""
    old = (await r.s.execute(select(HealthPolicy).where(HealthPolicy.firm_id == r.firm.id, HealthPolicy.household_id == home.id,
                                                        HealthPolicy.status == "in_force", HealthPolicy.kind == "family_floater",
                                                        HealthPolicy.policy_number == "DEMO-MEH-FLT-2"))).scalars().first()
    if old is None or not old.recorded_by.startswith("seed:") or old.restoration or old.no_claim_bonus_percent is not None:
        return
    renewal = old.renewal_on if old.renewal_on and old.renewal_on >= r.today else r.today + timedelta(days=320)
    await r.part("The Mehtas' floater, renewed with its terms", lambda: health_cover.record_policy(
        r.s, r.firm.id, recorded_by=BY, role=UserRole.OPERATIONS, household_id=home.id, kind="family_floater", provider=old.provider,
        sum_insured=float(old.sum_insured), members=old.members, policy_number=old.policy_number, annual_premium=float(old.annual_premium) if old.annual_premium else None,
        waiting_periods="Pre-existing diseases: 36 months", covered_since=old.covered_since, renewal_on=renewal, replaces_id=old.id,
        source_document=_doc("Demonstration renewed schedule DEMO-MEH-FLT-2, invented"),
        restoration="Restores the sum insured once in a year when it is used up, for a different illness (demonstration wording)",
        no_claim_bonus_percent=10, no_claim_bonus_max_percent=50))


async def _claim_ratios(r: _Run) -> None:
    year = r.last_tax_year()
    have = await insurance_facts.latest_ratios(r.s, r.firm.id)
    for insurer, line, ratio in ((INSURER_LIFE, "life", 96.4), (INSURER_HEALTH, "health", 87.9)):
        if insurance_facts.ratio_for(have, insurer, line).get("status") != "not_recorded":
            continue
        await r.part(f"A claim-settlement ratio for {insurer}", lambda insurer=insurer, line=line, ratio=ratio: insurance_facts.record_claim_ratio(
            r.s, r.firm.id, recorded_by=BY, role=UserRole.OPERATIONS, insurer=insurer, line=line, ratio_percent=ratio, fiscal_year=year,
            source_document=_doc("Demonstration insurer disclosure, invented")))


async def _unbundling(r: _Run, home: Household) -> None:
    seen = await unbundling.comparison(r.s, r.firm.id, household_id=home.id)
    if seen["recorded"]:
        return
    mine = next((c for c in seen["candidates"] if c["person"] == "Anjali Mehta"), None)
    if mine is None:
        return
    await r.part("The Mehtas' unbundling comparison", lambda: unbundling.record(
        r.s, r.firm.id, recorded_by=BY, role="adviser", household_id=home.id, policy_id=mine["policy_id"], term_premium=9_000,
        term_cover=4_000_000, fund_return_percent=9.0,
        document=_doc("Demonstration term quote and the adviser's stated fund return, invented; the return is stated, not a forecast")))


# ── Savings, bonds and gold ──────────────────────────────────────────────────────────────────────────────────

async def _savings(r: _Run, home: Household) -> None:
    vivek, anjali, rhea = [await r.person(home, n) for n in ("Vivek Mehta", "Anjali Mehta", "Rhea Mehta")]
    held = {(line.attributes or {}).get("savings_kind") for line in await india_savings.lines(r.s, r.firm.id, home.id)}
    stated = r.today - timedelta(days=12)
    if vivek is not None and "ppf" not in held:
        await r.part("A PPF line", lambda: india_savings.record(
            r.s, r.firm, UserRole.ADVISER, by=BY, household_id=home.id, person_id=vivek.id, kind="ppf", institution=BANK, value=1_400_000,
            value_on=stated, rate=7.1, details={"opened_on": "2012-04-10"}, document=_doc("Demonstration PPF passbook, invented")))
    if vivek is not None and not (await r.s.execute(select(func.count()).select_from(SavingsContribution).where(
            SavingsContribution.household_id == home.id, SavingsContribution.kind == "ppf"))).scalar_one():
        await r.part("A PPF deposit", lambda: savings_checks.record_contribution(
            r.s, r.firm, UserRole.ADVISER, by=BY, household_id=home.id, person_id=vivek.id, kind="ppf", paid_on=stated, amount=120_000,
            account_label="PPF-DEMO-01", document=_doc("Demonstration PPF passbook entry, invented")))
    if rhea is not None and rhea.id not in await savings_checks._considerations(r.s, r.firm.id, home.id):
        await r.part("The Sukanya check, considered and ineligible", lambda: savings_checks.record_consideration(
            r.s, r.firm, UserRole.ADVISER, by=BY, household_id=home.id, person_id=rhea.id, outcome="ineligible", girl_child=True,
            reason="Considered at the planning meeting; Rhea is past ten, so the account could not be opened",
            document=_doc("Demonstration planning meeting note, invented")))
    if anjali is not None and "digital_gold" not in held:
        await r.part("A digital gold line", lambda: india_savings.record(
            r.s, r.firm, UserRole.ADVISER, by=BY, household_id=home.id, person_id=anjali.id, kind="digital_gold",
            institution="A demonstration gold platform (invented)", value=210_000, value_on=stated, details={"grams": 30, "platform": "A demonstration gold platform (invented)"},
            document=_doc("Demonstration gold platform statement, invented")))
    if vivek is not None and "listed_bond" not in held:
        # No rating, no stated yield: the bond reads "not on file" for both.
        await r.part("A listed bond", lambda: bonds.record_bond(
            r.s, r.firm, UserRole.ADVISER, by=BY, household_id=home.id, person_id=vivek.id, institution="A demonstration bond platform (invented)",
            account_label="DEMO-BOND-01", value=510_000, value_on=stated, rate=9.1, maturity_on=r.today + timedelta(days=3 * 365),
            issuer="A demonstration issuer (invented)", face_value=1_000, units=500, coupon_rate=9.1, platform="A demonstration bond platform (invented)",
            bought_on=r.today - timedelta(days=400), document=_doc("Demonstration contract note, invented")))
    if vivek is not None and not (await r.s.execute(select(func.count()).select_from(ReitDistribution).where(
            ReitDistribution.household_id == home.id))).scalar_one():
        await r.part("A REIT distribution", lambda: bonds.record_distribution(
            r.s, r.firm, UserRole.ADVISER, by=BY, household_id=home.id, person_id=vivek.id, trust_kind="reit", unit_name="Demonstration office REIT (invented)",
            paid_on=r.today - timedelta(days=20), interest=4_200, dividend=1_800, repayment_of_capital=900, stated_total=6_900,
            document=_doc("Demonstration distribution statement, invented")))


async def _loan(r: _Run) -> None:
    home = await r.household(IYER)
    if home is None or (await r.s.execute(select(func.count()).select_from(SecuritiesLoan).where(SecuritiesLoan.household_id == home.id))).scalar_one():
        return
    await r.part("The Iyers' loan against securities", lambda: securities_loans.record_loan(
        r.s, r.firm, UserRole.ADVISER, by=BY, household_id=home.id, lender="A demonstration lender (invented)", sanctioned_amount=1_500_000,
        advance_rate=50, interest_rate=10.5, rate_type="floating", margin_call_ltv=65, sanctioned_on=r.today - timedelta(days=60),
        platform_earns="yes", earning_note="A referral fee from the lender, as the invented agreement states it",
        earning_document=_doc("Demonstration platform agreement, invented"), document=_doc("Demonstration sanction letter, invented")))


# ── Scheme and fund facts ────────────────────────────────────────────────────────────────────────────────────

async def _scheme_facts(r: _Run) -> None:
    """Facts about schemes the firm already holds, each only where none of that kind is on file."""
    here = {i.symbol: i for i in await scheme_facts.schemes(r.s, firm_id=r.firm.id)}
    standing = await scheme_facts.standing(r.s, firm_id=r.firm.id)
    for symbol, segment in ((FLEXI, "flexi_or_multi"), (NIFTY, "large")):
        inst = here.get(symbol)
        if inst is not None and (standing.get(inst.id) is None or standing[inst.id].cap_segment is None):
            await r.part(f"The cap segment of {symbol}", lambda symbol=symbol, segment=segment: scheme_facts.record_facts(
                r.s, r.firm, UserRole.RESEARCH_CIO, by=BY, symbol=symbol, cap_segment=segment, as_of=r.today - timedelta(days=30),
                document=_doc("Demonstration note: the segment as the scheme's name states it; no factsheet was read")))
    inst = here.get(HDFC)
    if inst is not None:
        have = await debt_facts.facts_of(r.s, firm_id=r.firm.id, instrument_id=inst.id)
        if have.modified_duration is None and have.stated_yield is None:
            # Invented figures for a debt scheme, not the fund house's: the document says so. No maturity, so it is off the ladder.
            await r.part(f"Debt facts for {HDFC}", lambda: debt_facts.record_facts(
                r.s, r.firm, UserRole.RESEARCH_CIO, by=BY, symbol=HDFC, as_of=r.today - timedelta(days=30), modified_duration=3.4, stated_yield=7.4,
                yield_basis="annualised portfolio yield (demonstration)",
                document=_doc("Demonstration factsheet figures, invented: they are NOT the fund house's")))
    etf = await r.instrument(NIFTY_ETF)
    if etf is not None and (await etf_facts.facts_of(r.s, firm_id=r.firm.id, instrument_id=etf.id)).vehicle is None:
        await r.part(f"The ETF screen of {NIFTY_ETF}", lambda: etf_facts.record_facts(
            r.s, r.firm, UserRole.RESEARCH_CIO, by=BY, symbol=NIFTY_ETF, as_of=r.today - timedelta(days=2), vehicle="etf", spread_pct=0.08,
            premium_discount_pct=0.04, avg_traded_value=250_000_000, traded_value_days=30,
            document=_doc("Demonstration screen, invented: not a market quote")))
    gold = await r.instrument(GOLD_ETF)
    if gold is not None and (await etf_facts.facts_of(r.s, firm_id=r.firm.id, instrument_id=gold.id)).vehicle is None:
        # The vehicle alone: no spread or traded value, so the screen reads "not assessed".
        await r.part(f"The vehicle of {GOLD_ETF}", lambda: etf_facts.record_facts(
            r.s, r.firm, UserRole.RESEARCH_CIO, by=BY, symbol=GOLD_ETF, as_of=r.today - timedelta(days=2), vehicle="etf",
            document=_doc("Demonstration note naming the vehicle; no screen was read")))
    index = here.get(NIFTY)
    if index is not None and (await etf_facts.facts_of(r.s, firm_id=r.firm.id, instrument_id=index.id)).vehicle is None:
        await r.part(f"The vehicle of {NIFTY}", lambda: etf_facts.record_facts(
            r.s, r.firm, UserRole.RESEARCH_CIO, by=BY, symbol=NIFTY, as_of=r.today - timedelta(days=2), vehicle="index_fund",
            document=_doc("Demonstration note naming the vehicle; it transacts at NAV")))


async def _pms_year(r: _Run) -> None:
    if not pms.applies(r.firm):
        return
    mandates = await pms.pms_mandates(r.s, r.firm)
    if not mandates or await pms_tax_drag.standing(r.s, r.firm.id, mandates[0].id):
        return
    year = r.last_tax_year()
    # One of four gain classes and no opening value: the rest read "not stated" rather than zero.
    await r.part("A PMS client's realised year", lambda: pms_tax_drag.record_realised_year(
        r.s, r.firm, UserRole.PORTFOLIO_TEAM, by=BY, mandate_id=mandates[0].id, tax_year=year, source="statement", st_equity=180_000,
        lt_equity=420_000, turnover_ratio=0.85, reported_return_pct=13.2,
        document=_doc("Demonstration manager statement of realised gains, invented")))


async def _gift_fund(r: _Run) -> None:
    standing = await international_routes.gift_standing(r.s, r.firm.id)
    if standing:
        return
    inst = await r.instrument(GIFT_SYMBOL)
    if inst is None:
        # An invented fund with no price, no AMFI code and no market symbol: nothing is priced or synced for it.
        inst = Instrument(firm_id=r.firm.id, symbol=GIFT_SYMBOL, name="Demonstration GIFT City fund (invented)", asset_class=AssetClass.EQUITY,
                          market_type=MarketType.PUBLIC, currency="USD", market_symbol=None,
                          values_tags={"tax_class": "other_listed", "demonstration": "invented"}, private_attributes={})
        r.s.add(inst)
        await r.s.flush()
    await r.part("A GIFT City fund", lambda: international_routes.record_gift_fund(
        r.s, r.firm, UserRole.RESEARCH_CIO, by=BY, symbol=GIFT_SYMBOL, structure="Demonstration feeder structure, as the invented document names it",
        fund_house="A demonstration GIFT City fund house (invented)", notice_on=r.today - timedelta(days=15), fund_currency="USD", minimum_usd=50_000,
        expense_ratio_pct=1.1, redemption_terms="Demonstration record: monthly redemption on 10 days' notice", lock_in_months=12,
        document=_doc("Demonstration offer document, invented")))


# ── Entry ────────────────────────────────────────────────────────────────────────────────────────────────────

async def add(s: AsyncSession, firm: Firm, report: list[str] | None = None) -> int:
    """How many records were added. A refusal is appended to `report` and undone alone."""
    if not (firm.settings or {}).get("demonstration") or not manager_diligence.applies(firm):
        return 0
    r = _Run(s, firm, report)
    await _tiers(r)
    await _memo(r)
    await _sif(r)
    mehta = await r.household(MEHTA)
    if mehta is not None:
        await _selection(r, mehta)
        await _wrapper(r, mehta)
        await _annuity(r, mehta)
        await _health_terms(r, mehta)
        await _unbundling(r, mehta)
        await _savings(r, mehta)
    sharma = await r.household(SHARMA)
    if sharma is not None:
        await _ulip_charges(r, sharma)
    await _claim_ratios(r)
    await _loan(r)
    await _scheme_facts(r)
    await _pms_year(r)
    await _gift_fund(r)
    if report is not None and not (await s.execute(select(func.count()).select_from(OverseasFundHeadroom).where(OverseasFundHeadroom.firm_id == firm.id))).scalar_one():
        report.append("An overseas fund's headroom: not seeded, because it needs a scheme added by its AMFI code, which only AMFI's file can confirm.")
    await s.flush()
    return r.added


async def main() -> None:
    async with SessionLocal() as s:
        firm = (await s.execute(select(Firm).where(Firm.slug == "india-demo"))).scalar_one_or_none()
        if firm is None:
            print("\nNo Indian demonstration firm here. Run python -m seed.india_demo first.\n")
            return
        skipped: list[str] = []
        added = await add(s, firm, skipped)
        await s.commit()
    print(f"\nProducts shelf demonstration: {added} record(s) added.")
    for line in skipped:
        print(f"SKIPPED. {line}")


if __name__ == "__main__":
    configure_logging()
    asyncio.run(main())
