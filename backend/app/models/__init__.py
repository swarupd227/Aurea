"""SQLAlchemy models. Importing this package registers every table on Base.metadata."""
from app.models import (  # noqa: F401
    agent_preference,
    ai_governance,
    aml_review,
    aml_risk,
    aml_monitoring,
    balance_sheet,
    billing,
    brief_profile,
    cash_movement,
    sip,
    stp,
    client_file,
    client_experience,
    compliance,
    compliance_program,
    composites,
    connectors,
    consent,
    consent_registry,
    transfer_file,
    money_in,
    account_features,
    onboarding_feedback,
    repapering,
    corporate_actions,
    crm,
    engagement,
    financial_plan,
    equity_comp,
    exits,
    governance,
    graph,
    identity,
    knowledge,
    onboarding,
    portfolio,
    protection,
    reconciliation,
    risk_assessment,
    shelf,
    tax_documents,
    skill,
    sleeves,
    telemetry,
    tenant,
    valuations,
    thread,
    trading,
    vault,
)
# The Foundation layer (B-161 to B-163): external ids, breaks and outbound commands.
from app.models import foundation  # noqa: F401,E402
# Holdings held elsewhere, line by line (B-198).
from app.models import held_away  # noqa: F401,E402
# Keys a person gives an outside agent to call Astra's tools through MCP (B-166).
from app.models import outside_agent  # noqa: F401,E402
# Who a product is for, its distribution sign-off, and who it was offered to (B-226 to B-231).
from app.models import product_distribution  # noqa: F401,E402
from app.models import product_approval  # noqa: F401,E402
# The firm's planning assumptions, one versioned record (B-174).
from app.models import assumptions  # noqa: F401,E402
# An adviser's own recommendations to a client, and what became of each (B-175).
from app.models import advice_file  # noqa: F401,E402
# Plan scenarios a person saved on a household (B-179).
from app.models import scenarios  # noqa: F401,E402
# A regulatory filing a person says was made, for the compliance calendar (India row 6).
from app.models import compliance_calendar  # noqa: F401,E402
# A filed tax return's facts, recorded from the document (B-183).
from app.models import tax_return  # noqa: F401,E402
# The plan of record: baselines, reviews and deliveries of a household's plan (B-181).
from app.models import plan_record  # noqa: F401,E402
# How much of a plan a trigger asks for, set by a person (B-188).
from app.models import plan_tier  # noqa: F401,E402
# A retirement match or a deferred compensation election, from the plan document (B-193).
from app.models import employer_benefit  # noqa: F401,E402
# A client's residence, FATCA and CRS declarations and a minor's guardian (India row 7).
from app.models import residency  # noqa: F401,E402
# India money in and bank rules: a mandate's first debit, payer exceptions, Indian credits and inward remittances (B-388).
from app.models import india_money  # noqa: F401,E402
# A Portfolio Manager's agreement with a client (India row 8).
from app.models import pms  # noqa: F401,E402
# Account Aggregator consents and e-CAS statements (India row 9), and the complaints register (India row 10).
from app.models import aggregator  # noqa: F401,E402
from app.models import complaints  # noqa: F401,E402
# Capital losses carried forward and an equity's 31 Jan 2018 value, as a person recorded them (India row 11).
from app.models import india_tax  # noqa: F401,E402
# A client's KYC as a person recorded it from the document (India row 12).
from app.models import kyc  # noqa: F401,E402
# What the KYC registry answered and what was done about it (B-386).
from app.models import kyc_registry  # noqa: F401,E402
# Identity and bank check attempts and their outcomes (B-387).
from app.models import identity_checks  # noqa: F401,E402
# SEBI family of client, nominations, a will's state, an HUF and gratuity (India row 13), and the governance register and counsel review (India row 14).
from app.models import india_family  # noqa: F401,E402
from app.models import india_governance  # noqa: F401,E402
from app.models import india_polish  # noqa: F401,E402
from app.models import india_gates  # noqa: F401,E402
from app.models import india_batch_b  # noqa: F401,E402
from app.models import india_batch_a  # noqa: F401,E402
from app.models import india_batch_c  # noqa: F401,E402
from app.models import india_rem_e  # noqa: F401,E402
# A manager's own staff, a PMS client's unit values, a verifier's letter and a PMS fee debit (B-303, B-283).
from app.models import india_rem_d  # noqa: F401,E402
# The consolidation workbench: classification, facts, tracked work and its steps (B-389).
from app.models import consolidation  # noqa: F401,E402
# Health policies and a savings policy's value statements (B-397).
from app.models import health_cover  # noqa: F401,E402
# Screening list changes, senior approvals of politically exposed persons and reports to FIU-IND (B-390).
from app.models import pmla  # noqa: F401,E402
# India: monthly contributions, an annuity rate and a pension scheme membership, beside the retirement holdings (B-395).
from app.models import retirement_stack  # noqa: F401,E402
# The sample audit of advice files (B-399).
from app.models import advice_audit  # noqa: F401,E402
# Wishes, will checks, treaty certificates and moves in and out of India (B-398).
from app.models import estate_nri  # noqa: F401,E402
# Stated returns for the after-tax comparison, and tax reviews held (B-396).
from app.models import india_tax_planning  # noqa: F401,E402
# A household's emergency fund as a person recorded it (B-400).
from app.models import emergency_fund  # noqa: F401,E402
# India's agreements, disclosures and the NRI checklist: fund-house acceptance, mutual fund and PMS, AIF, broking and e-stamp papers (B-391).
from app.models import india_agreements  # noqa: F401,E402
# The program-selection file and its refresh on a crossed gate (B-440).
from app.models import program_selection  # noqa: F401,E402
# Mutual fund scheme facts from their documents (B-426).
from app.models import scheme_facts  # noqa: F401,E402
# Price history from a file a person supplies, kept apart from `price` so it values and fills nothing (B-444).
from app.models import price_history  # noqa: F401,E402
# A taxpayer's gain budget for a tax year (B-433).
from app.models import gain_budget  # noqa: F401,E402
# What a person recorded about the asset class of an instrument or a holding held elsewhere (B-427).
from app.models import asset_mix  # noqa: F401,E402
# The construction scoreboard's band sightings and regular-plan exceptions (B-448).
from app.models import construction_scoreboard  # noqa: F401,E402
# A scheme's disclosed portfolio and what the scheme screen reads it against (B-445).
from app.models import scheme_screen  # noqa: F401,E402
# A model portfolio's versions, minutes, reviews and retirement (B-431).
from app.models import model_governance  # noqa: F401,E402
from app.models import model_campaign  # noqa: F401,E402
# A household's allocation policy with a portfolio per goal and a liquidity base (B-430).
from app.models import household_policy  # noqa: F401,E402
# The transition glidepath a person adopted, with its figures frozen (B-436).
from app.models import transition  # noqa: F401,E402
# The research file: segment choices, theses, watch items and their dispositions (B-446).
from app.models import research_file  # noqa: F401,E402
# A program's recorded cost document, for the side-by-side yearly cost (B-441).
from app.models import program_quote  # noqa: F401,E402
# What a person recorded from a named document for a values overlay: screens and sector splits (B-442).
from app.models import values_overlay  # noqa: F401,E402
# PMS and AIF manager diligence from documents, and each household's illiquidity budget and fund tax statements (B-447).
from app.models import manager_diligence  # noqa: F401,E402
from app.models import illiquidity  # noqa: F401,E402
# The error register and error account (B-476).
from app.models import error_register  # noqa: F401,E402
# The transaction register: submissions and their steps (B-466).
from app.models import txn_register  # noqa: F401,E402
# Indian statement files, which account a folio or demat is, and the day an order is expected in a file (B-470).
from app.models import statement_files  # noqa: F401,E402
# Incidents and their steps, drills and change-freeze windows (B-477).
from app.models import incidents  # noqa: F401,E402
# Privacy notices, and requests a person makes about their own data (B-609, B-610).
from app.models import data_protection  # noqa: F401,E402
# Who opened which household (B-604).
from app.models import access_log  # noqa: F401,E402
from app.models import regulatory_changes  # noqa: F401,E402
from app.models import associations  # noqa: F401,E402
from app.models import surveillance_cases  # noqa: F401,E402
from app.models import communications  # noqa: F401,E402
# The weekly review of the break queue and the reconciliation certificate (B-472).
from app.models import recon_queue  # noqa: F401,E402
# A year's exchange, settlement and fund holiday lists, recorded from the circular (B-468).
from app.models import market_holiday  # noqa: F401,E402
# Whether a benchmark instrument's closes are price only or total return, as a person recorded it (B-503).
from app.models import benchmarks  # noqa: F401,E402
# Fee terms changed or ended from the signed document, and what is refunded (B-510).
from app.models import fee_terms  # noqa: F401,E402
# The firm's return policy: when a return is too young or too small to show (B-507).
from app.models import return_policy  # noqa: F401,E402
# The fee file and the yearly recalculation: snapshots, conventions, reviews and reimbursements (B-511).
from app.models import fee_review  # noqa: F401,E402
# Release checks on client reports, restatements and delivery evidence (B-513).
from app.models import report_release  # noqa: F401,E402
from app.models import quarter_close  # noqa: F401,E402
# The quarterly client pack's template versions and approved disclosure blocks (B-512).
from app.models import report_pack  # noqa: F401,E402
# Small-savings contributions and what was considered about a Sukanya account (B-540).
from app.models import savings_checks  # noqa: F401,E402
from app.models import wrapper_comparison  # noqa: F401,E402
# A REIT or InvIT distribution split into its components (B-541).
from app.models import bonds  # noqa: F401,E402
# A ULIP or endowment against a term policy plus a fund, on the adviser's stated figures (B-539).
from app.models import unbundling  # noqa: F401,E402
# A loan against securities, from its sanction letter (B-547).
from app.models import securities_loan  # noqa: F401,E402
# A debt scheme's maturity, modified duration and stated yield (B-545).
from app.models import debt_facts  # noqa: F401,E402
# PMS tax drag: realised gains by tax year and the manager's turnover, from a statement (B-546).
from app.models import pms_tax_drag  # noqa: F401,E402
# Overseas fund headroom, GIFT City funds and a direct foreign holding's particulars, as recorded (B-548).
from app.models import international_routes  # noqa: F401,E402
# An ETF's or index fund's recorded vehicle, spread, premium or discount and traded value (B-542).
from app.models import etf_facts  # noqa: F401,E402
# Audits, inspections, findings and a regulator's actions (B-561).
from app.models import audit_findings  # noqa: F401,E402
# Which capacity each mandate is in, from the signed agreement (B-557).
from app.models import capacity_register  # noqa: F401,E402
from app.models import ad_library  # noqa: F401,E402
# AML training, escalation rehearsals and the planned independent test (B-573).
from app.models import pmla_supervision  # noqa: F401,E402
# What the segregation control found, month by month (B-558).
from app.models import segregation_control  # noqa: F401,E402
# A frozen audit binder (B-562).
from app.models import audit_binder  # noqa: F401,E402
# A distributor's ARN and each person's EUIN (B-569).
from app.models import distributor_numbers  # noqa: F401,E402
# Commitments to private funds, their calls, distributions and NAV (B-590).
from app.models import private_markets  # noqa: F401,E402
# Which role opened a client's file, and on which day (B-591).
from app.models import file_access  # noqa: F401,E402
# A family council's charter and its meetings (B-592).
from app.models import family_office  # noqa: F401,E402
# New Zealand: the DIMS investment authority, custodian, limit breaks and their reports (B-727 to B-729).
from app.models import nz_dims  # noqa: F401,E402
# New Zealand: financial advisers and nominated representatives, as recorded (B-730).
from app.models import adviser_register  # noqa: F401,E402
# New Zealand: the account a custodian opened for an onboarding case, as a person recorded it (B-751).
from app.models import nz_custody  # noqa: F401,E402
# New Zealand: the outsourcing record (B-737).
from app.models import nz_registers  # noqa: F401,E402
