"""India's anchor map (B-450, L200-3 India section 11; extended for L200-6, by B-575 for L200-7 section 11 and by B-621 for
L200-8 section 12): each
construction, product and compliance rule the product reads, with its source, as-of date and counsel's review, beside the
anchors nobody has read yet.

The map holds no figure of its own. A rule is a `law_figures` row, so its source and as-of day are the row's and counsel's
state is the tracker's (`counsel_review`): "not reviewed" until compliance records an opinion. A row says only what its
source says was read; most are assumed, from the research notes or a learning document. What has not been read, or is
recorded nowhere, is listed under its anchor as "not yet read" with what stands in for it, never as a rule.

`applied_in` names the parts of the product that work to a rule. Empty means the rule is recorded and nothing applies it.
A module that starts reading an Indian figure of these kinds adds it here (`tests.verify_anchor_map` fails until it does).

The L200-8 anchors are architecture and evidence anchors, and almost nothing under them was read: two assumed figures are rules
(the CERT-In hours and the data protection start day), and every other point is listed as not yet read with what the product
really does beside it, which is often "not built" or "not assessed". What stands in is a description of the code, not a
reading of the law, and none of it was checked against the text it sits under.

Reads only. Nothing here says a rule is right, or that the firm is compliant.

    view(session, firm, role=, anchor=None)   the anchors, their rules and what is not yet read
    said(view)                                the same in a few lines for the conversation
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import counsel_review, firm_time, law_figures, markets
from app.core.security import UserRole
from app.models.tenant import Firm

READERS = frozenset({UserRole.COMPLIANCE, UserRole.BRANCH_LEADER, UserRole.ADMIN})
REFUSED = "The anchor map is read by compliance, a branch leader or an administrator."
NOT_INDIA = "The anchor map is kept for an Indian firm."
NOTE = ("Each rule shows its own source and as-of day, and what counsel has said of it. A rule counsel has not reviewed is not confirmed, "
        "an anchor not yet read holds no rule, and nothing here says the firm is compliant.")


class AnchorError(ValueError):
    """A reading that cannot be made, with the reason."""


@dataclass(frozen=True)
class Rule:
    key: str                                # a law_figures key
    topic: str
    applied_in: tuple[str, ...] = ()        # empty: recorded, and nothing in the product applies it


@dataclass(frozen=True)
class Unread:
    topic: str
    instead: str                            # what the product does without it


@dataclass(frozen=True)
class Anchor:
    key: str
    label: str
    rules: tuple[Rule, ...]
    unread: tuple[Unread, ...]


def _r(key: str, topic: str, *applied_in: str) -> Rule:
    return Rule(key, topic, applied_in)


_GATES, _PMS, _AGREE = "Ticket-size gates", "PMS agreement checks", "Agreement checklists"
_PLAN, _FEE = "Shelf plan rule", "Adviser fee terms"
_DILIGENCE, _FUND_TAX = "Manager diligence", "Fund tax statements"
_TAX, _REBAL, _CONSOL, _GLIDE, _AFTER = "Tax position", "Rebalancer", "Consolidation", "Transition glidepath", "After-tax comparison"
_GUARD, _CARDS, _NAV = "Harvest guard", "Order and proposal cards", "Fund order NAV day"
_COMPLAINTS, _MONITOR, _FIU, _BO = "Complaints register", "Transaction monitoring", "FIU-IND reporting", "Beneficial owners"

# The documents' anchors, in their order: the L200-3 six, the L200-6 insurance, bond and deposit, REIT and LAS anchors, then the
# L200-7 compliance anchors, then the four of L200-8 section 12 (B-621). L200-7's distributor anchor (AMFI, ARN, EUIN, commission
# disclosure) is `platforms`: a rule is listed once.
ANCHORS: tuple[Anchor, ...] = (
    Anchor("investment_adviser", "Investment Adviser Regulations: suitability, risk profile, fees", (
        _r("in_ia_risk_profile_rule", "Risk profile and consent before advice", "Before-advice gate", "Risk profile"),
        _r("in_ia_suitability_rule", "Suitability and documented selection", "Program-selection file", "Product fit"),
        _r("in_ia_trade_consent_rule", "Consent to every trade", "Client consent on proposals"),
        _r("in_ia_direct_plan_rule", "Direct plans only", _PLAN),
        _r("in_ia_fee_fixed_cap", "Fee cap, fixed", "Fee cap on billing", "Program cost comparison"),
        _r("in_ia_fee_aua_cap", "Fee cap, share of assets", "Fee cap on billing", "Program cost comparison"),
        _r("in_family_of_client", "Family of client", "Family of client"),
        _r("in_ia_advance_fee_months", "Fees taken in advance", _FEE),
        _r("in_ia_second_opinion_cap", "Second-opinion fee", _FEE),
        _r("in_ia_deposit_liquid_funds", "Adviser deposit", _FEE),
        _r("in_ia_group_commission_rule", "Advice and distribution kept apart", "Distribution separation"),
    ), (
        Unread("Investment Adviser Regulations and master circular, in their own text", "Rules rest on the research notes' account"),
    )),
    Anchor("mutual_funds", "Mutual fund rules: scheme types, expense ratios, exit loads, overseas limits", (
        _r("in_mf_categorisation_rule", "Scheme categories"),
        _r("in_mf_overseas_securities_cap_usd", "Industry overseas limit, securities", "International routes"),
        _r("in_mf_overseas_etf_cap_usd", "Industry overseas limit, exchange traded funds", "International routes"),
        _r("in_foreign_asset_disclosure_rule", "Foreign-asset disclosure in the return (items to confirm, no form held)", "International routes"),
        _r("in_gift_city_fund_rule", "GIFT City funds (terms recorded from each fund's document)", "International routes"),
        _r("in_mf_large_mid_min_share", "Large and mid cap scheme: minimum in each", "Category checks"),
        _r("in_mf_expense_slab_rule", "Expense ratio cap declines with assets (no figure held)", "Category checks"),
        _r("in_mf_b30_status_rule", "B-30 expense allowance (status unconfirmed, not applied)", "Category checks"),
        _r("in_lrs_limit_usd", "A person's remittance limit", "Overseas remittance"),
        _r("in_lrs_tcs_threshold", "Tax at source on remittance, threshold", "Overseas remittance"),
        _r("in_lrs_tcs_rate_other", "Tax at source on remittance, rate", "Overseas remittance"),
    ), (
        Unread("Expense ratio caps", "No cap figure is held, so a recorded ratio reads 'no cap on file' (left with B-331; B-544 reads it when one is recorded)"),
        Unread("Exit-load norms", "Each scheme's load is read from what a person recorded"),
        Unread("Category minimum holdings, other than large and mid cap", "Only the large and mid cap share is held (B-544); otherwise a limit a person recorded from the scheme document is checked"),
        Unread("Overseas headroom of a scheme", "The industry figures are held; a scheme's headroom is what a person recorded from its fund house's notice, else not assessed (B-548)"),
    )),
    Anchor("portfolio_managers", "Portfolio Managers Regulations", (
        _r("in_pms_min_ticket", "Minimum investment", _GATES, _PMS, _DILIGENCE),
        _r("in_pms_no_upfront_fee", "No upfront fee", _AGREE, _DILIGENCE),
        _r("in_pms_high_water_mark_rule", "Performance fee on the high water mark", _PMS, "PMS fee estimate", _DILIGENCE),
        _r("in_pms_opex_cap", "Operating expense cap", _PMS, _DILIGENCE),
        _r("in_pms_exit_load_y1", "Exit load cap, first year", _PMS, _DILIGENCE),
        _r("in_pms_exit_load_y2", "Exit load cap, second year", _PMS, _DILIGENCE),
        _r("in_pms_exit_load_y3", "Exit load cap, third year", _PMS, _DILIGENCE),
        _r("in_pms_segregation_rule", "Separate holdings for each client", _PMS),
        _r("in_pms_direct_onboarding", "Direct onboarding", _AGREE, _DILIGENCE),
        _r("in_pms_poa_scope", "Scope of the power of attorney", _AGREE),
        _r("in_pms_disclosure_document", "Disclosure document", _AGREE),
        _r("in_pms_direct_plan_rule", "Mutual funds through direct plans", _PLAN),
        _r("in_pms_benchmarks", "Benchmarks", _PMS),
        _r("in_pms_report_rule", "Client reporting", "PMS client report draft"),
        _r("in_pms_twrr_rule", "Performance verified as time-weighted return", _DILIGENCE),
        _r("in_pm_regs_2026_start", "2026 Regulations take over", "Deadlines"),
    ), (
        Unread("Portfolio Managers Regulations 2020, clause by clause", "Checks rest on the research notes' account and the 2026 restatement"),
        Unread("Circulars implementing the 2026 Regulations", "Nothing from them is applied"),
        Unread("Performance reporting format, in its own text", "A person checks a manager's figures against the source they name"),
    )),
    Anchor("aif_sif", "AIF Regulations and the SIF framework", (
        _r("in_sif_min_ticket", "SIF minimum", _GATES),
        _r("in_sif_framework_rule", "SIF categories and structure", _DILIGENCE),
        _r("in_sif_strategy_terms_rule", "SIF terms recorded from the document", _DILIGENCE, "Program-selection file"),
        _r("in_sif_derivative_statement_rule", "SIF derivative statement", "Program-selection file"),
        _r("in_aif_category_rule", "AIF categories", _GATES),
        _r("in_aif_min_ticket", "AIF minimum", _GATES, _AGREE, _DILIGENCE),
        _r("in_aif_min_ticket_employee", "AIF minimum, manager's employees", _GATES),
        _r("in_accredited_criteria", "Accredited investor", "Accredited investor record"),
        _r("in_aif_documents", "AIF documents", _AGREE, _DILIGENCE),
        _r("in_aif_pass_through_rule", "Category I and II tax pass-through", _FUND_TAX),
        _r("in_aif_cat3_tax_rule", "Category III tax at fund level", _FUND_TAX, "Wrapper comparison"),
        _r("in_sif_tax_rule", "SIF taxed as a mutual fund by orientation", "Wrapper comparison"),
        _r("in_derivative_income_rule", "Derivative income as business income", "Wrapper comparison"),
    ), (
        Unread("Placement memorandum: drawdown, gate and valuation terms", "Each fund's terms are what a person recorded from its memorandum; no rule on them is read"),
        Unread("SIF derivative limits and redemption frequency", "Neither is modelled"),
        Unread("AIF category definitions, in the Regulations' own text", "Category labels rest on a secondary page"),
    )),
    Anchor("income_tax", "Income-tax: capital gains, the exemption, wash sales", (
        _r("in_cg_equity_st_rate", "Equity gain, short term", _TAX, _REBAL, _CONSOL, _GLIDE, _AFTER),
        _r("in_cg_equity_lt_rate", "Equity gain, long term", _TAX, _REBAL, _CONSOL, _GLIDE, _AFTER),
        _r("in_cg_equity_lt_exemption", "Long-term exemption", _TAX, _REBAL, "Gain budget", _CONSOL, _GLIDE, _AFTER),
        _r("in_cg_equity_months", "Equity holding period", _TAX, _REBAL, _GLIDE, _AFTER),
        _r("in_cg_other_lt_rate", "Other long-term gain", _TAX, _CONSOL, _GLIDE),
        _r("in_cg_other_months", "Other holding period", _TAX, _REBAL, _GLIDE),
        _r("in_surcharge_special_cap", "Surcharge cap on gains", _TAX, _AFTER),
        _r("in_surcharge_new", "Surcharge, new regime", _TAX, _AFTER),
        _r("in_surcharge_old", "Surcharge, old regime", _TAX, _AFTER),
        _r("in_cess", "Cess", _TAX, _REBAL, _CONSOL, _GLIDE, _AFTER),
        _r("in_loss_carry_years", "Losses carried forward", _TAX, "Gain budget"),
        _r("in_no_wash_sale_rule", "No wash-sale rule", _GUARD),
        _r("in_same_day_netting_rule", "Same-day sale and rebuy", _GUARD),
        _r("in_bonus_stripping_rule", "Bonus stripping", _GUARD),
        _r("in_gaar_threshold", "Anti-avoidance threshold", _TAX),
        _r("in_fifo_rule", "First in, first out", _TAX, _REBAL, _CONSOL, _GLIDE, _CARDS),
        _r("in_switch_rule", "A switch is a sale and a purchase", _AFTER, _CONSOL),
        _r("in_specified_fund_rule", "Debt funds taxed at slab", _AFTER),
        _r("in_arbitrage_equity_rule", "Arbitrage funds taxed as equity", _AFTER),
        _r("in_idcw_rule", "Income distribution taxed at slab", _AFTER),
        _r("in_deposit_interest_rule", "Deposit interest", _AFTER),
        _r("in_stt_equity_delivery_rate", "STT, delivery equity", _CARDS),
        _r("in_stt_equity_fund_purchase_rate", "STT, equity fund purchase", _CARDS),
        _r("in_stt_equity_fund_exchange_sale_rate", "STT, fund sale on exchange", _CARDS),
        _r("in_stt_equity_fund_redemption_rate", "STT, fund redemption", _CARDS),
        _r("in_stamp_duty_securities_transfer", "Stamp duty on a transfer", _CONSOL),
        _r("in_stamp_duty_no_consideration_rule", "Stamp duty without consideration", _CONSOL),
        _r("in_same_owner_transfer_rule", "Transfer between own accounts", _CONSOL),
        _r("in_code_change_rule", "Distributor code change", _CONSOL),
    ), (
        Unread("Finance Act 2026 as enacted", "Capital gains figures rest on the sources each names (B-274)"),
        Unread("STT schedule and exchange circulars", "STT rates rest on a secondary reckoner"),
        Unread("Dividend stripping", "The harvest guard does not check it"),
    )),
    Anchor("platforms", "Exchange platforms and AMFI norms", (
        _r("in_mf_cutoff_standard", "Cut-off, most schemes", _NAV),
        _r("in_mf_cutoff_liquid_purchase", "Cut-off, liquid purchase", _NAV),
        _r("in_mf_cutoff_liquid_redemption", "Cut-off, liquid redemption", _NAV),
        _r("in_mf_realisation_rule", "Funds realised, every purchase", _NAV),
        _r("in_euin_rule", "Distributor and employee numbers", _AGREE),
        _r("in_mf_commission_disclosure", "Commission disclosure", _AGREE),
    ), (
        Unread("BSE StAR MF order mechanics", "Orders are recorded after the fact; only a file layout was seen"),
        Unread("NSE NMF II order mechanics", "Orders are recorded after the fact"),
        Unread("Exchange netting of same-day trades", "A same-day sale and rebuy is blocked as a caution"),
        Unread("AMFI registration and code of conduct", "Numbers are recorded as given"),
        Unread("Fund houses' due-diligence requirements for distributors", "Nothing reads them"),
    )),
    Anchor("insurance", "IRDAI product rules: ULIP charges and surrender values, and the 2021 ULIP tax change", (
        _r("in_ulip_lock_in_years", "Unit-linked policy lock-in", "Savings registry", "Policy values"),
        _r("in_ulip_fmc_cap", "Unit-linked policy, fund management charge cap", "Savings registry", "Policy values"),
        _r("in_ulip_tax_premium_threshold", "Unit-linked policy: the 2021 premium line above which maturity proceeds are taxable", "Policy values"),
    ), (
        Unread("IRDAI charge caps and disclosure for linked products, in their own text", "Only the lock-in and the fund management charge cap are held, as assumed; a policy's other charges are what a person recorded from its illustration"),
        Unread("Surrender-value rules, which the document says were revised and to verify as current", "A surrender value is what a person recorded from the insurer's statement; none is worked out"),
        Unread("Health-insurance standardisation norms", "Nothing reads them"),
        Unread("The Finance Act 2021 text of the ULIP tax change, in its own words", "Only the premium line is held, as assumed; the tax itself is not worked out"),
    )),
    Anchor("bonds_deposits", "SEBI online bond platform provider framework and deposit insurance", (
        _r("in_dicgc_limit", "Deposit insurance: what one depositor is paid in one bank", "Savings registry"),
    ), (
        Unread("Online bond platform provider framework", "No rule is held; a listed bond is recorded as the person holds it and nothing is sold"),
    )),
    Anchor("reit_invit", "REIT and InvIT Regulations: units and distribution reporting", (
        _r("in_reit_invit_rule", "Gain on listed units, and the make-up of a distribution", "Savings registry"),
    ), (
        Unread("REIT and InvIT Regulations, in their own text", "The unit gain rests on the equity gain rule; nothing else is read"),
        Unread("Distribution character: interest, rent, dividend and return of capital", "Not modelled; a distribution is not split by what it is made of"),
    )),
    Anchor("loans_against_securities", "RBI loans against securities: margins and lien", (
        _r("in_pledge_rule", "Lien on units under a loan against securities", "Pledged units"),
    ), (
        Unread("RBI margin and advance-rate rules for loans against securities", "No margin or advance rate is held; a lender's terms are what a person recorded"),
    )),
    Anchor("ia_program", "Investment Adviser compliance program: audit, records, registration", (
        _r("in_ia_record_retention_years", "How long advice records are kept", "Advice records"),
        _r("in_ia_individual_client_limit", "Individual adviser: client count before non-individual registration", "Advice practice"),
        _r("in_ia_individual_fee_limit", "Individual adviser: fees in a year before non-individual registration", "Advice practice"),
        _r("in_nism_validity_years", "NISM certificate validity (shown, not used: an expiry is read from the certificate)", "Adviser certificates"),
    ), (
        Unread("Annual compliance audit and IAASB reporting, in the Regulations' own text", "Each is a filing a person records with its reference, on the day the calendar names from the master circular"),
        Unread("IAASB administration: registration data and the deposit required", "Both are recorded as the firm states them; the deposit required is not worked out"),
        Unread("Corporatisation thresholds, in the Regulations' own text", "Both lines are assumed figures; the fees counted are what was billed here, not what was received"),
        Unread("Which calls, chats and messages are records to be kept", "Messages sent through Astra are kept; calls and personal chats are not captured"),
    )),
    Anchor("advertising", "Advertisement code and association with unregistered content creators", (
        _r("in_ad_preapproval_rule", "Marketing approved before use", "Advertisement approval"),
        _r("in_ad_code_start", "Common Advertisement Code operative", "Advertising check", "Deadlines"),
    ), (
        Unread("Advertisement code for investment advisers, in its own text: prohibited content and standard disclaimers", "Words are checked against patterns, and the disclaimer wording is assumed"),
        Unread("Prior approval through the supervisory body's process", "Only the firm's own compliance approval is required"),
        Unread("Association with unregistered content creators, and the permitted forms", "No rule is held or applied"),
    )),
    Anchor("complaints", "SCORES and online dispute resolution: complaint timelines and disclosure", (
        _r("in_complaint_resolve_days", "Complaint resolved within", _COMPLAINTS),
        _r("in_complaint_ack_days", "Complaint acknowledged within", _COMPLAINTS),
        _r("in_complaint_pending_months", "Long-pending line on the published table", _COMPLAINTS),
    ), (
        Unread("SCORES framework, current timelines and review levels, in the circular's own text", "21 days is read as the limit to resolve; no review-level timeline is held"),
        Unread("Online dispute resolution master circular: conciliation, arbitration, their timelines and fees", "No timeline or fee is held"),
        Unread("Website disclosure of complaint data, in its own text", "The table is worked from the register and publication is recorded as a filing; Astra publishes nothing"),
    )),
    Anchor("pmla", "PMLA and FIU-IND: reporting and supervision", (
        _r("in_pml_str_working_days", "Suspicious transaction report filed within", _MONITOR, _FIU),
        _r("in_pml_cash_threshold", "Cash transaction reporting line", _MONITOR),
        _r("in_pml_ctr_due_day", "Monthly reports due", _FIU),
        _r("in_kyc_bo_company", "Beneficial owner, company or partnership", _BO),
        _r("in_kyc_bo_unincorporated", "Beneficial owner, unincorporated body", _BO),
        _r("in_kyc_bo_trust", "Beneficial owner, trust", _BO),
    ), (
        Unread("PMLA 2002 and the Maintenance of Records Rules, in their own text", "The clock, the cash line and the due day are assumed; working days are weekdays"),
        Unread("FIU-IND reporting entity registration", "No rule is held and nothing is checked with FIU-IND"),
        Unread("Independent testing of the AML programme and training: how often", "No legal period is held"),
    )),
    Anchor("enforcement", "SEBI enforcement and insider trading rules", (), (
        Unread("Adjudication, penalties, suspension, cancellation and debarment", "No rule is held; an order the firm received is kept as a person recorded it"),
        Unread("Settlement proceedings regulations", "No rule is held; an order the firm received is kept as a person recorded it"),
        Unread("Published enforcement orders", "No feed is held and nothing is searched"),
        Unread("Insider trading (PIT) Regulations, where insiders are clients or unpublished price-sensitive information is handled",
               "No rule is applied: there is no restricted list, pre-clearance or staff trading declaration"),
    )),
    Anchor("cyber_resilience", "SEBI cyber resilience framework, CERT-In directions, cloud adoption and system audit", (
        _r("in_cert_in_report_hours", "Cyber incident reported to CERT-In within", "Incident register", "Drill timing"),
    ), (
        Unread("SEBI Cybersecurity and Cyber Resilience Framework (2024) and the cyber circulars before it",
               "No rule is held and no clock is worked under it; the cyber policy, playbooks, notification trees and drills are what compliance recorded"),
        Unread("CERT-In Directions, in their own text: which incidents are reported, and the six hours",
               "The six hours are one assumed figure; a person classifies an incident as cyber, and Astra files nothing"),
        Unread("CERT-In log retention",
               "No period is held: nothing is removed from the audit log, the decision ledger, the model-call records or the access log, and how long each is kept is not assessed"),
        Unread("SEBI framework for adoption of cloud services",
               "No rule is held; where the product is hosted, who holds its keys and its sub-processors are not assessed in the product. "
               "The client master, the transactions and the SIP registry export as CSV with a PAN masked; no exit plan is held"),
        Unread("System audit requirements by registration class",
               "No rule is held; an audit is an engagement a person records with its findings, and none is scheduled from a rule"),
        Unread("Access control and sign-in records, as the frameworks require them",
               "Not read. Failed sign-ins, staff reads of a household and refusals are logged for compliance and the administrator; "
               "the log lists what it does not record, and a lockout applies only where the administrator set its two figures"),
    )),
    Anchor("data_protection", "Digital Personal Data Protection Act and Rules, Aadhaar and UIDAI rules, RBI data localisation", (
        _r("in_dpdp_duties_start", "Data protection rules: main duties start (the day is assumed)", "Deadlines"),
    ), (
        Unread("Digital Personal Data Protection Act 2023 and its Rules, in their own text and current status",
               "Only the assumed start day is held. Personal data is masked on each model call and evidence is withdrawn with a reason, never deleted; "
               "neither was read against the Act"),
        Unread("Notice, consent by purpose and lawful basis",
               "Not read. Compliance records each version of the firm's own notice with its purposes and kinds of data, and a consent "
               "names its notice version and purposes; a withdrawn purpose stops persona profiling only, every other read is not stopped, "
               "and the lawful basis for each purpose is not assessed"),
        Unread("Data-principal rights: access, correction, erasure and grievance",
               "Not read. A request is recorded on a register from its evidence and decided by compliance; the response time is not assessed, "
               "an accepted erasure restricts and deletes nothing, and whether that meets the Act is for counsel. An access request is "
               "answered from an export of the household's records, each export on the audit log"),
        Unread("Personal data breach notice to the Data Protection Board and the people affected",
               "No clock is worked; a report to either is recorded as made, in the incident register"),
        Unread("Aadhaar Act and UIDAI regulations for the identity tier",
               "No rule is held here; a whole Aadhaar number is cut to its last four in text, and identifiers are not encrypted field by field"),
        Unread("RBI storage of payment system data",
               "No rule is held; whether any payments data is handled, and where it is stored, is not assessed"),
    )),
    Anchor("evidence_artefacts", "Operating rulebooks whose artefacts the platform produces: IA, PMLA, AMFI and EUIN, SCORES and ODR, advertisement code", (), (
        Unread("Which artefacts each rulebook requires, in its own text",
               "Not read here: the rules held are under the investment_adviser, ia_program, platforms, complaints, pmla and advertising anchors"),
        Unread("Advice files and fee computations (Investment Adviser Regulations)",
               "The advice file, the fee cap working and each billing run are kept as records; no export in a regulator's format is built"),
        Unread("Screening and suspicious-transaction evidence (PMLA)",
               "Screening decisions, alerts and report references are kept as a person recorded them; nothing is filed with FIU-IND from here"),
        Unread("AMFI and EUIN trails",
               "The EUIN on a fund order and the distributor's numbers are recorded; no registrar or AMFI trail is pulled"),
        Unread("SCORES and online dispute resolution data",
               "The complaints register works its own table; nothing is sent to or read from SCORES or the dispute resolution portal"),
        Unread("Advertisement approval records",
               "Each approval and library entry is kept, added and never edited; nothing is sent to a supervisory body"),
        Unread("AI use: an inventory with owners and tiers, evaluation by tier, monitoring and change control (SEBI's position is still forming)",
               "No rule is held. The AI register is read from the running code and each model call writes one record; an evaluation is a person's record "
               "of a run, and Astra runs none; a changed prompt, model or tool list is recorded when the use is next called"),
    )),
    Anchor("aa_exchange_norms", "Account Aggregator framework and exchange-platform technical norms", (), (
        Unread("ReBIT Account Aggregator specifications",
               "Not read, and not built: there is no Account Aggregator connection, and the feed shown is a labelled stand-in"),
        Unread("Consent artefact standards",
               "A consent artefact is recorded by a person from the artefact as filed; its format is not checked against the standard"),
        Unread("Exchange-platform technical norms for order integration",
               "Not read, and not built: no order is sent to an exchange platform, and the rail, registrar and folio are recorded from the confirmation"),
    )),
)

KEYS: tuple[str, ...] = tuple(r.key for a in ANCHORS for r in a.rules)


def applies(firm: Firm | None) -> bool:
    return firm is not None and markets.code(firm.jurisdiction) == "IN"


def _said_value(fig: law_figures.LawFigure, say) -> str:
    """The figure as a person reads it; a rule or a table has no single number."""
    if fig.unit == "bands":
        return "Rate table"
    if fig.value is None:
        return fig.applies_from.isoformat() if fig.unit == "date" and fig.applies_from else ("Date" if fig.unit == "date" else "Rule")
    if fig.unit == "rate":
        return f"{round(fig.value * 100, 6):g}%"
    if fig.unit == "INR":
        return say(fig.value)
    if fig.unit == "USD":
        return f"USD {fig.value:,.0f}"
    if fig.unit == "minutes":
        return f"{int(fig.value) // 60:02d}:{int(fig.value) % 60:02d}"
    return f"{fig.value:g}" if fig.unit == "count" else f"{fig.value:g} {fig.unit}"


def _counts(rules: list[dict], unread: list[dict]) -> dict:
    return {"rules": len(rules), "confirmed": sum(1 for r in rules if r["counsel"]["state"] == "confirmed"),
            "not_reviewed": sum(1 for r in rules if r["counsel"]["state"] == "not_reviewed"),
            "assumed": sum(1 for r in rules if r["assumed"]), "not_applied": sum(1 for r in rules if not r["applied_in"]),
            "unread": len(unread)}


async def view(session: AsyncSession, firm: Firm, *, role: UserRole | str | None, anchor: str | None = None) -> dict:
    """The map as it stands today on the firm's calendar, or one anchor of it. Reads only."""
    if role is None or str(role) not in READERS:
        raise AnchorError(REFUSED)
    if not applies(firm):
        return {"applies": False, "anchors": [], "message": NOT_INDIA}
    wanted = (anchor or "").strip().lower().replace("-", "_").replace(" ", "_")
    chosen = [a for a in ANCHORS if not wanted or a.key == wanted]
    if not chosen:
        raise AnchorError(f"An anchor is one of {', '.join(a.key for a in ANCHORS)}.")
    today = firm_time.today(firm)
    say = markets.money_for(firm)
    reviews = await counsel_review.standing(session, firm.id)
    watches = await counsel_review.standing_watch(session, firm.id)
    anchors, every, missing = [], [], []
    for a in chosen:
        rules = []
        for r in a.rules:
            fig = law_figures.get(r.key, today)
            rules.append({**fig.view(today), "topic": r.topic, "said": _said_value(fig, say), "assumed": fig.source.startswith("ASSUMED"),
                          "applied_in": list(r.applied_in),
                          "counsel": counsel_review.status_of(r.key, reviews.get(r.key), today, watches.get(r.key))})
        unread = [{"topic": u.topic, "instead": u.instead} for u in a.unread]
        every += rules
        missing += unread
        anchors.append({"key": a.key, "label": a.label, "rules": rules, "unread": unread, "counts": _counts(rules, unread)})
    return {"applies": True, "as_of": today.isoformat(), "anchor": wanted or None, "anchors": anchors,
            "counts": _counts(every, missing), "note": NOTE}


def said(result: dict) -> str:
    """The map in a few lines for the conversation: each anchor's counts and what is not yet read."""
    c = result["counts"]
    parts = [f"Anchor map as of {result['as_of']}: {c['rules']} rule(s); {c['confirmed']} confirmed by counsel, "
             f"{c['not_reviewed']} not reviewed; {c['assumed']} assumed; {c['not_applied']} recorded and applied nowhere; "
             f"{c['unread']} anchor point(s) not yet read."]
    for a in result["anchors"]:
        n = a["counts"]
        parts.append(f"{a['label']}: {n['rules']} rule(s), {n['confirmed']} confirmed. Not yet read: "
                     f"{'; '.join(u['topic'] for u in a['unread']) or 'nothing listed'}.")
    parts.append(result["note"])
    return " ".join(parts)
