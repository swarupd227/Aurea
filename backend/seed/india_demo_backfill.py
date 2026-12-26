"""Bring the deployed Indian demonstration firm up to what `seed/india_demo.py` now writes.

The firm's goals were sized without contributions, so a family on a high income showed none of its
goals on track, and its tax memos were written before their prompt named the household properly.
This resets the goals from the seed and reruns the tax agent, which refreshes its open proposals
rather than raising more. It touches no other firm. Safe to run twice.

Row 7 (a non-resident household and a minor), row 8 (a Portfolio Manager client's agreement and fee), row 9 (a consolidated
statement) row 10 (a complaints register), row 13 (a family and its estate records) and row 14 (a governance register and counsel's review) and the L100 items (accredited investors, an adviser's fee terms, the deposit, a wait for the Budget) and batch A (remittances, a SIP mandate, the shelf's other classes, a pledge, gifts and dividends) and India money in (B-388: mandate states, first debits, credits by Indian rails, registered banks, a cooling-off, an inward remittance) and batch C (mutual fund order rails, the firm's group and its trail, expense ratios, an adviser's certificates, advertisement approvals) are added once. The simulated Account Aggregator, WhatsApp channel and DigiLocker and eSign provider are not written here: they are
opt-in (`python -m app.simulations seed aa_feed whatsapp_channel india_stack kyc_registry identity_checks`, with AUREA_SIMULATIONS on). Languages, WhatsApp opt-ins and templates (B-301) are added once.
The polish row (B-247 and others: Tara Menon as a minor now an adult, Kabir's case, a PMS fee line, segment minimums in rupees, the reminders as tasks) is added once.
Row 11 (capital losses carried forward, a 2018 value, a regime comparison's inputs) and row 12 (KYC in every state) likewise.
A tier on each seeded goal and each household's essential spending (B-393) are added where missing; a tier on file stays.
The consolidation workbench's folios, classifications and requests (B-389, `seed/india_consolidation.py`) are added once.
Health policies, an endowment and a unit-linked statement, a waiver rider and a stated health cover figure (B-397,
`seed/india_protection.py`) are added once; a renewal date of theirs that is near or past is moved ahead.
Three more goals and a step-up SIP (B-394, seed/india_goals.py) are added where missing. A seeded goal a person has changed
from the conversation is not reset.
The KYC registry's answers, the on-hold client's steps and contact attempts, and a new prospect nobody has looked up (B-386,
`seed/india_b386.py`) are added once.
The identity and bank checks a person did by hand, one passed and one failed in the queue (B-387, `seed/india_b387.py`), are added once.
The PMLA programme's cases, invented screening list entries, monitoring scenarios and recorded FIU-IND reports (B-390,
`seed/india_pmla.py`) are added once.
The retirement stack (B-395, seed/india_retirement.py): statement lines, monthly contributions and a quoted annuity rate, added
where missing; a pension total those lines stand for is ended, so net worth counts it once.
Advice files and one sample audit with a finding (B-399, `seed/india_advice.py`) are added once.
Will witnesses and a will check, a wish, a tax residency certificate and a planned return with its tasks (B-398,
`seed/india_estate_nri.py`) are added once. Run after `seed.india_demo_backfill`'s earlier rows, which record the wills.
The accounts opened through onboarding and a minor near eighteen that the onboarding measures read (B-392, `seed/india_b392.py`) are
added once, and their own dates are moved forward on a later run. Screening and reports are B-390's.
Basic salary and business income, stated returns for the after-tax comparison and two tax reviews (B-396,
`seed/india_tax_planning.py`) are added where missing.
The demonstration figures (B-400, seed/india_figures.py): a seeded essential-spending figure still as first recorded is
replaced, a retired client's pension and two emergency funds are added where none is on file. The Mehta family and the
brother in Dubai (B-400, seed/india_mehta.py) are added once. A case of theirs that does not activate, or a part that is
refused, is skipped alone and printed as SKIPPED; everything else is still written.

Agreements and disclosures (B-391, `seed/india_agreements.py`): invented fund houses on the acceptance list, a US-resident NRI
household, PMS, AIF, demat, e-stamp and scheme-document records and two onboarding cases, added once; an unpaid demonstration
drawdown's date is moved ahead. Called from this backfill only, not from `seed.india_demo`, so a freshly built firm has it
after one run of this.

A gain budget of 10,000 on a mandate, which onboarding used to write when none was given, is removed only where the
onboarding that created the mandate records none and nothing shows a person setting it; every other one is named with why
it is left (B-425, B-459, `seed/india_b425.py`).

A demonstration mutual fund purchase recorded with no realisation day gains one as a correction (B-464,
`india_batch_c.realisation_days`), only where the standing record is the seed's own; the one meant to read "not assessed" stays.

Every run also moves the dated demonstration scenarios back to their distance from today (`seed/india_redate.py`) and rewrites the
description of an open reminder task still in the older wording.

The Mehtas' program selection (B-440, `seed/india_programs.py`) is added once, only where the household has none on file.
Before it, demonstration cost documents for the program comparison (B-441, `seed/india_program_costs.py`) are added only to a
firm with no cost document on file.
One scheme fact for each demonstration fund with none on file, its option as AMFI's name states it (B-426,
`seed/india_schemes.py`); no other fact about a real scheme is seeded.
A demonstration reference for each equity fund with none on file (B-445, `seed/india_scheme_screen.py`), labelled as one;
no disclosure, limit or ratio is seeded.
A demonstration research file (B-446, `seed/india_research_file.py`): one segment choice and two scheme theses, each
saying no report has been read, added only where none is on file; no watch item is seeded. The scheme watch's schedule
comes from `seed.schedule_backfill`, and its inventory entry from `seed.ai_governance_backfill`.
Demonstration manager diligence and an illiquidity budget (B-447, `seed/india_diligence.py`): the terms of the family
bank's invented proposal and of the invented fund one client committed to, the day dispersion was asked of the bank, and
one invented budget, each added only where nothing is on file; no return, dispersion figure or tax statement is seeded.
A first named vintage of the planning assumptions with its demonstration build-up (B-428, `seed/india_cma.py`) is added
once, only where the firm has recorded no assumption of its own.
Four more of the Mehtas' invented folios classified to exit, with the exit load their invented documents state (B-436,
`seed/india_transition.py`), added once to the consolidation story, replacing none of it, and only where a folio's last
classification is still the demonstration's; a planned day of theirs that has come due is moved ahead.
Physical gold for the Mehtas, the class of the gold ETF as its name states it and the classes of the Mehtas' invented
holdings (B-427, `seed/india_asset_mix.py`) are added where nothing is on file.
The two demonstration models as committee-approved versions, v2026.4 (B-431, `seed/india_models.py`), added once, only
where a model has no version and still holds what the seed wrote; open rebalancing proposals worked out before then are
reported, because approving one is refused.
The Mehtas' household allocation policy with its goal portfolios (B-430, `seed/india_household_policy.py`) is added once,
only where the household has none on file; where it would break a ceiling or an IPS on file it is printed as SKIPPED.
What the L200-3 construction case still lacked (B-449, `seed/india_construction.py`): a third demonstration model, Core
Debt, as an approved version with no follower, added only while the firm's models are the two the demonstration writes; a
thesis for the corporate bond scheme; and a demonstration shelf approval for the three core schemes, each only where none
is on file.

Two bounced SIP debits for the failure queue (B-465, `seed/india_sip_failures.py`), one re-presented and one open with what
was done, are added once, through the module's own record functions; no SIP run record is written.
Invented transaction register submissions with their answers (B-466, `seed/india_txn_register.py`) are added once.
An invented dividend and rights issue (B-469, `seed/india_corporate_actions.py`) are added once, where no such event is on file.

A consolidated statement file with timing breaks (B-470, `seed/india_statement_files.py`), with the invented fund purchases it is
compared with, is added once, only where the account has no statement and holds none of those funds.
The operations story (B-483, `seed/india_operations.py`): Core Balanced v2026.5 and its campaign, three approvals that wait for
consent (one request sent with a last day and left unanswered, two simulated answers), owners, a review and a certificate on the
statement file's breaks, and one wrong-plan error. It writes no holding, cash, lot or order, is added once, and leaves out any part
a person's own record stands in the way of.

A demonstration authority to debit fees (B-501, `seed/fee_authority_backfill.py`) is added for a household whose fee terms the
seed wrote and that has no fee-debit record of any kind; each record says no client gave it.

Invented NAV history an earlier seed wrote for a fund (B-505, `seed/fund_nav_backfill.py`) is listed here and left as it
is: removing it is `python -m seed.fund_nav_backfill --remove`.

What the quarter close needs (B-516, `seed/india_reporting.py`) is added once: synthetic month-end prices only where a month has
none, depository statements and certificates for the last finished quarter, a return band, disclosure blocks, a fee terms
change left waiting for a second person, and the close opened and planned. It bills, releases and delivers nothing.

The products shelf (B-553, `seed/india_products.py`): tiers, an approval memo, a SIF's terms, a wrapper comparison, insurance, savings, bond,
loan and scheme facts for the L200-6 features, every one an invented demonstration record, added only where nothing is on file.
It writes no holding, cash, lot, price or NAV.

The mock audit (B-576, `seed/india_compliance.py`): a risk profile past its refresh date, a recommendation with an uncited
product, a second page with the old disclosure block, a day-19 SCORES response, an internal review with its findings and
frozen binder, each invented and labelled, added once.

Run: python -m seed.india_demo_backfill
"""
from __future__ import annotations

import asyncio

from sqlalchemy import select

import app.models  # noqa: F401
from app.atlas.base import Subject
from app.atlas.runtime import run_agent
from app.core.db import SessionLocal
from app.core.logging import configure_logging
from app.models.enums import AgentKey
from app.models.graph import Goal, Household
from app.models.tenant import Firm
from seed.india_demo import HOUSEHOLDS, INSTRUMENTS, SLUG, _closes_or_fallback, add_instrument


async def reset_goals(s, firm: Firm) -> int:
    """Set each seeded goal's target and assumptions, by household and goal name. A goal a person has changed from the
    conversation (B-394) is theirs now and stays as they left it."""
    from app.models.governance import LedgerEntry

    changed = 0
    changed_by_a_person = {str((e.content or {}).get("goal_id")) for e in (await s.execute(select(LedgerEntry).where(
        LedgerEntry.firm_id == firm.id, LedgerEntry.event_type.in_(("goal_updated", "goal_recorded"))))).scalars().all()
        if not (e.actor or "").startswith("seed:")}
    for spec in HOUSEHOLDS:
        household = (await s.execute(select(Household).where(
            Household.firm_id == firm.id, Household.name == spec["name"]))).scalar_one_or_none()
        if household is None:
            continue
        for name, _kind, target, years, assumptions in spec["goals"]:
            goal = (await s.execute(select(Goal).where(
                Goal.firm_id == firm.id, Goal.household_id == household.id, Goal.name == name))).scalar_one_or_none()
            if goal is None or str(goal.id) in changed_by_a_person:
                continue
            goal.target_amount = target
            # A tier is what a person said (B-393), so one on file is not reset with the rest.
            said = {k: v for k, v in (goal.assumptions or {}).items() if k == "tier"}
            goal.assumptions = {"years": years, **assumptions, **said}
            changed += 1
    return changed


async def add_funds(s, firm: Firm) -> int:
    """Row 4: the mutual funds the seed now carries, added where the deployed firm lacks them. They have no
    price until the sync below fetches the real NAV from AMFI."""
    from app.models.portfolio import Instrument

    have = set((await s.execute(select(Instrument.symbol).where(Instrument.firm_id == firm.id))).scalars().all())
    closes = _closes_or_fallback(None)
    added = 0
    for sym, spec in INSTRUMENTS.items():
        if spec[4].get("amfi_code") and sym not in have:
            await add_instrument(s, firm, sym, closes[sym])
            added += 1
    return added


async def main() -> None:
    async with SessionLocal() as s:
        firm = (await s.execute(select(Firm).where(Firm.slug == SLUG))).scalar_one_or_none()
        if firm is None:
            print("\nNo Indian demonstration firm here. Run python -m seed.india_demo first.\n")
            return
        changed = await reset_goals(s, firm)
        funds = await add_funds(s, firm)
        from seed import india_row5

        row5 = await india_row5.add(s, firm)
        from seed import india_row6

        row6 = await india_row6.add(s, firm)
        row6 += await india_row6.correct_names(s, firm)
        from seed import india_row7, india_row8

        row7 = await india_row7.add(s, firm)
        row8 = await india_row8.add(s, firm)
        from seed import india_row9, india_row10

        row9 = await india_row9.add(s, firm)
        row10 = await india_row10.add(s, firm)
        from seed import india_row11, india_row12

        row11 = await india_row11.add(s, firm)
        row12 = await india_row12.add(s, firm)
        from seed import india_row13, india_row14

        row13 = await india_row13.add(s, firm)
        row14 = await india_row14.add(s, firm)
        from seed import india_polish

        polish = await india_polish.add(s, firm)
        from seed import india_l100a

        l100a = await india_l100a.add(s, firm)
        from seed import india_batch_b

        batch_b = await india_batch_b.add(s, firm)
        from seed import india_batch_a

        batch_a = await india_batch_a.add(s, firm)
        from seed import india_batch_c

        batch_c = await india_batch_c.add(s, firm)
        realised = await india_batch_c.realisation_days(s, firm)    # B-464: a record the seed made, never a person's
        from seed import india_rem_e

        rem_e = await india_rem_e.add(s, firm)
        from seed import india_distributor_numbers

        distributor_rows = await india_distributor_numbers.add(s, firm)      # B-569, after the group entities

        from seed import india_rem_d

        rem_d = await india_rem_d.add(s, firm)
        from seed import india_planning_fixes

        planning_records = await india_planning_fixes.add(s, firm)
        from seed import india_consolidation

        consolidation_rows = await india_consolidation.add(s, firm)
        from seed import india_b388

        money = await india_b388.add(s, firm)
        from seed import india_protection

        protection_rows = await india_protection.add(s, firm)
        from seed import india_goals

        goal_rows = await india_goals.add(s, firm)
        from seed import india_b386

        registry_rows = await india_b386.add(s, firm)
        from seed import india_b387

        check_rows = await india_b387.add(s, firm)
        from seed import india_pmla

        pmla_rows = await india_pmla.add(s, firm)
        from seed import india_retirement

        stack_rows = await india_retirement.add(s, firm)
        from seed import india_advice

        advice_rows = await india_advice.add(s, firm)
        from seed import india_estate_nri

        estate_rows = await india_estate_nri.add(s, firm)
        from seed import india_b392

        measure_rows = await india_b392.add(s, firm)
        # B-396, after the retirement stack that records the employer's NPS.
        from seed import india_tax_planning

        tax_planning_rows = await india_tax_planning.add(s, firm)
        # B-428, before the Mehtas' plan of record: a first named vintage, only where no assumption of the firm's is on file.
        from seed import india_cma

        cma_skipped: list[str] = []
        cma_versions = await india_cma.add(s, firm, cma_skipped)
        # B-431, after the vintage it references.
        from seed import india_models

        model_skipped: list[str] = []
        model_versions = await india_models.add(s, firm, model_skipped)
        from seed import india_figures, india_mehta

        figure_rows = await india_figures.add(s, firm)
        mehta_skipped: list[str] = []
        mehta_homes = await india_mehta.add(s, firm, mehta_skipped)
        mehta_confirmed = await india_mehta.confirm_risk_profiles(s, firm)
        slab_put_right = await india_mehta.correct_slab(s, firm)
        from seed import india_row7

        relabelled = await india_row7.correct_evidence(s, firm)
        # B-391, after the Mehtas; each part in its own savepoint, and a part that is refused is printed as SKIPPED.
        from seed import india_agreements

        agreement_skipped: list[str] = []
        agreement_rows = await india_agreements.add(s, firm, agreement_skipped)
        # B-441, before the selection that keeps the comparison: demonstration cost documents, only where none is on file.
        from seed import india_program_costs

        cost_skipped: list[str] = []
        cost_rows = await india_program_costs.add(s, firm, cost_skipped)
        # B-440, after the Mehtas, their paperwork and their accounts: their program selection, once.
        from seed import india_programs

        program_skipped: list[str] = []
        program_rows = await india_programs.add(s, firm, program_skipped)
        # B-447, after the fund commitment and the cost documents: demonstration manager diligence and one illiquidity budget.
        from seed import india_diligence

        diligence_skipped: list[str] = []
        diligence_rows = await india_diligence.add(s, firm, diligence_skipped)
        # B-436, after the Mehtas: more of their folios classified to exit, so their transition runs over two years.
        from seed import india_transition

        transition_skipped: list[str] = []
        transition_rows = await india_transition.add(s, firm, transition_skipped)
        # B-426: what is already on file about each demonstration scheme, as a record. After the funds are added.
        from seed import india_schemes

        scheme_rows = await india_schemes.add(s, firm)
        # B-445: the instrument the demonstration compares its equity funds with, where nothing is named.
        from seed import india_scheme_screen

        screen_rows = await india_scheme_screen.add(s, firm)
        # B-446, after the references: a demonstration research file where a segment or a scheme has none.
        from seed import india_research_file

        research_rows = await india_research_file.add(s, firm)
        # B-427, after the Mehtas: their gold and the classes the asset mix reads, where nothing is on file.
        from seed import india_asset_mix

        mix_skipped: list[str] = []
        mix_rows = await india_asset_mix.add(s, firm, mix_skipped)
        # B-430, after the asset mix: the Mehtas' allocation policy, once.
        from seed import india_household_policy

        policy_skipped: list[str] = []
        policy_rows = await india_household_policy.add(s, firm, policy_skipped)
        # B-449, after the models and the research file: what the construction case still lacked.
        from seed import india_construction

        case_skipped: list[str] = []
        case_rows = await india_construction.add(s, firm, case_skipped)
        # B-465, after batch A's mandate and B-388's first debit: two bounced debits for the failure queue, once.
        from seed import india_sip_failures

        sip_skipped: list[str] = []
        sip_failure_rows = await india_sip_failures.add(s, firm, sip_skipped)
        # B-466: demonstration submissions to rails and registrars, once.
        from seed import india_txn_register

        txn_skipped: list[str] = []
        txn_rows = await india_txn_register.add(s, firm, txn_skipped)
        # B-469: a demonstration dividend and rights issue, with its adviser tasks, once.
        from seed import india_corporate_actions

        action_skipped: list[str] = []
        action_rows = await india_corporate_actions.add(s, firm, action_skipped)
        # Last, so what the steps above added is read too: the dated scenarios back to their distance from today (B-374), and the
        # open reminder tasks raised in the older wording (B-372).
        from app.aurea_core import india_reminders
        from seed import india_redate

        redated = await india_redate.refresh(s, firm)
        reworded = await india_reminders.correct_open_details(s, firm.id)
        from seed import india_b425

        old_budgets = await india_b425.clear(s, firm)    # B-459: clears only what is proven invented, and names the rest
        stale_rebalances = await india_models.unversioned_proposals(s, firm)    # B-431: reports, writes nothing
        # B-501, after the seeded fee terms: their households' demonstration authority to debit, only where none is on file.
        from seed import fee_authority_backfill

        fee_authorities = await fee_authority_backfill.add(s, firm)
        # B-505: lists the invented NAV history an earlier seed wrote for a fund; removes nothing.
        from seed import fund_nav_backfill

        _, fund_navs = await fund_nav_backfill.run(s, firm)
        # B-559: the Indian obligations grid and conflicts, with the US rows marked inactive.
        from seed import india_obligations

        obligation_rows = await india_obligations.add(s, firm)
        # B-563: the demonstration firm's stated risk profile refresh cycle.
        from seed import india_risk_refresh

        refresh_rows = await india_risk_refresh.add(s, firm)
        # B-560: invented, labelled regulatory changes where the register is empty.
        from seed import india_regulatory_changes

        change_rows = await india_regulatory_changes.add(s, firm)
        # B-557, after every step that opens a mandate: each seeded mandate's capacity, from an invented agreement.
        from seed import india_capacity

        capacity_rows = await india_capacity.add(s, firm)
        # B-566: invented, labelled arrangements where the association register is empty.
        from seed import india_associations

        association_rows = await india_associations.add(s, firm)
        # B-565: invented, labelled advertisement library entries where the library is empty.
        from seed import india_ad_library

        ad_rows = await india_ad_library.add(s, firm)
        # B-573, after the PMLA programme: invented, labelled AML supervision records where none is on file.
        from seed import india_pmla_supervision

        supervision_rows = await india_pmla_supervision.add(s, firm)
        # B-558: the segregation control, run once now rather than at the worker's next pass; it records and raises tasks only.
        from app.aurea_core import segregation_control

        control = await segregation_control.run(s, firm)
        # B-572: invented, labelled advice given outside Astra, where none is on record.
        from seed import india_communications

        comms_rows = await india_communications.add(s, firm)
        # B-612: an invented, labelled cyber playbook, its notification tree and one timed drill, each only where none is on file.
        from seed import india_incident_drill

        drill_rows = await india_incident_drill.add(s, firm)
        # B-609, B-610: an invented, labelled privacy notice, consents under it and three data requests, each only where none is on file.
        from seed import india_data_protection_demo

        data_protection_rows = await india_data_protection_demo.add(s, firm)
        await s.commit()
        from app.conduit.service import sync_market_data
        priced = await sync_market_data(s, firm.id)
        await s.commit()
        # B-470, after the price sync, because its fund purchases are booked at the real NAV: a statement file with timing breaks,
        # with the invented purchases it is compared with, once.
        from seed import india_statement_files

        statement_skipped: list[str] = []
        statement_rows = await india_statement_files.add(s, firm, statement_skipped)
        await s.commit()
        # B-483, after the statement file it certifies and on today's prices: the operations story, which writes no holding or cash.
        from seed import india_operations

        story_skipped: list[str] = []
        story_rows = await india_operations.add(s, firm, story_skipped)
        await s.commit()
        # B-516, after the price sync and the statement file: what the quarter close needs, for the last finished quarter.
        from seed import india_reporting

        close_skipped: list[str] = []
        close_rows = await india_reporting.add(s, firm, close_skipped)
        await s.commit()
        # B-553, after the statement file and the operations story: the L200-6 products shelf, invented facts through each feature.
        from seed import india_products

        products_skipped: list[str] = []
        products_rows = await india_products.add(s, firm, products_skipped)
        await s.commit()
        # B-576, after every register above and the price sync: the mock audit, which reads them. It writes no holding, cash or lot.
        from seed import india_compliance

        audit_skipped: list[str] = []
        audit_rows = await india_compliance.add(s, firm, audit_skipped)
        await s.commit()
        # B-448, on today's prices: the first sighting of each mandate outside a band, which the worker then keeps. A second run
        # the same day opens nothing.
        from app.aurea_core import construction_scoreboard

        bands = await construction_scoreboard.observe(s, firm)
        await s.commit()
        await run_agent(s, firm=firm, agent_key=AgentKey.TAX_INTELLIGENCE, trigger="seed_scan",
                        subject=Subject("firm", firm.id, firm.name), require_human=True)
        await s.commit()
    print(f"\nReset {changed} goal(s), added {funds} fund(s), {row5} row 5, {row6} row 6, {row7} row 7, {row8} row 8, {row9} row 9, {row10} row 10, {row11} row 11, {row12} row 12, {row13} row 13, {row14} row 14, {polish} polish, {l100a} L100, {batch_a} batch A, {batch_c} batch C, {rem_e} batch E, {rem_d} remainder(s), {planning_records} goal tier(s) and spending record(s), {money} money-in record(s), {goal_rows} goal(s) and step-up SIP and {batch_b} language and WhatsApp record(s), priced {priced['resolved']} instrument(s) "
          f"({len(priced['failed'])} failed), and refreshed the tax positions.\n"
          f"Re-dated for today: {', '.join(f'{n} {k}' for k, n in redated.items() if n) or 'nothing'}. "
          f"Rewrote {reworded} open reminder task description(s). Consolidation workbench: {consolidation_rows} holding(s) added or re-dated. Health cover and policy values: {protection_rows} added or re-dated. "
          f"KYC registry: {registry_rows} answer(s), step(s) and contact attempt(s) added. Identity and bank checks done by hand: {check_rows} added. "
          f"PMLA programme: {pmla_rows} row(s) added. Retirement stack: {stack_rows} record(s) added. "
          f"Advice files and audit: {advice_rows} added. Estate and NRI records: {estate_rows} added. "
          f"Onboarding measures: {measure_rows} record(s) added or re-dated. "
          f"Tax planning facts, stated returns and reviews: {tax_planning_rows} added. "
          f"Demonstration figures: {figure_rows} record(s). Mehta risk profile confirmation and advice bases: {mehta_confirmed}. Consent labels put right: {relabelled}. Anjali Mehta's slab put right: {slab_put_right}. Mehta family: {mehta_homes} household(s) added. "
          f"Agreements and the NRI checklist: {agreement_rows} record(s) added or re-dated. Program cost documents: {cost_rows} added. Program selections: {program_rows} added. Manager diligence and illiquidity budget: {diligence_rows} demonstration record(s) added. Transition records: {transition_rows} added or re-dated. Scheme facts: {scheme_rows} added. Scheme screen references: {screen_rows} added. Research file: {research_rows} demonstration record(s) added. Planning assumption vintage: {cma_versions} version(s) added. Asset mix: {mix_rows} record(s) added. Model versions: {model_versions} added. Allocation policies: {policy_rows} added. Construction case: {case_rows} record(s) added. SIP failure queue: {sip_failure_rows} demonstration record(s) added.\n"
          + "".join(f"SKIPPED. {line}\n" for line in (*cma_skipped, *model_skipped, *mehta_skipped, *agreement_skipped, *cost_skipped, *program_skipped, *diligence_skipped, *transition_skipped, *mix_skipped, *policy_skipped, *case_skipped, *sip_skipped)))
    print(f"Transaction register: {txn_rows} demonstration submission(s) added." + "".join(f"\nSKIPPED. {line}" for line in txn_skipped))
    print(f"Corporate actions: {action_rows} demonstration event(s) added." + "".join(f"\nSKIPPED. {line}" for line in action_skipped))
    print(f"Mutual fund orders: {realised} demonstration record(s) given the day their funds were realised.")
    print(f"Statement file reconciliation: {statement_rows} demonstration record(s) added.")
    for line in statement_skipped:
        print(f"SKIPPED. {line}")
    print(f"Operations story: {story_rows} demonstration record(s) added.")
    for line in story_skipped:
        print(f"SKIPPED. {line}")
    print(f"Products shelf demonstration: {products_rows} demonstration record(s) added.")
    for line in products_skipped:
        print(f"SKIPPED. {line}")
    print(f"Mock audit demonstration: {audit_rows} invented demonstration record(s) added.")
    for line in audit_skipped:
        print(f"SKIPPED. {line}")
    print(f"Obligations grid and conflicts inventory: {obligation_rows} row(s) added or marked inactive.")
    print(f"Risk profile refresh cycle: {refresh_rows} demonstration record(s) added.")
    print(f"Regulatory change register: {change_rows} invented demonstration entr(ies) added.")
    print(f"Capacity register: {capacity_rows} demonstration record(s) added.")
    print(f"Association register: {association_rows} invented demonstration entr(ies) added.")
    print(f"Distributor numbers: {distributor_rows} invented demonstration record(s) added.")
    print(f"Advertisement library: {ad_rows} invented demonstration record(s) added.")
    print(f"AML supervision: {supervision_rows} invented demonstration record(s) added.")
    print(f"Segregation control: {control.get('exceptions', 0)} exception(s), {control['raised']} task(s) raised.")
    print(f"Communications record: {comms_rows} invented demonstration entr(ies) added.")
    print(f"Incident drill: {drill_rows} invented demonstration record(s) added.")
    print(f"Data protection demonstration: {data_protection_rows} invented demonstration record(s) added.")
    print(f"Fee-debit authority: {fee_authorities} demonstration record(s) added.")
    print("Quarter close demonstration: " + ", ".join(f"{n} {k}" for k, n in close_rows.items()) + " record(s) added.")
    for line in close_skipped:
        print(f"SKIPPED. {line}")
    for line in old_budgets:
        print(f"GAIN BUDGET. {line}")
    for line in fund_navs:
        print(f"INVENTED FUND NAV. {line}")
    print(f"Construction scoreboard: {bands['opened']} band sighting(s) opened, {bands['closed']} closed.")
    if stale_rebalances:
        print(f"REPORT. {stale_rebalances} open rebalancing proposal(s) predate their model version, so approving one is "
              "refused. Run the rebalancer again for those mandates.")


if __name__ == "__main__":
    configure_logging()
    asyncio.run(main())
