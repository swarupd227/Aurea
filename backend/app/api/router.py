"""Aggregates all API routers."""
from fastapi import APIRouter

from app.api import (
    account_features, account_registration, admin, advisers, autonomy, briefs, introductions, rulebook, aml, aml_monitoring, consents, document_matrix, money_in, onboarding_scoreboard, repapering, transfer_files, agents, ai_governance, analytics, atlas, auth, balance_sheet, billing, canvas, cash_movement, client_file, equity_comp, exits, financial_plan, shelf, trades, valuations,
    compliance_program, composites, conduit, core, corporate_actions, crm, engage, ips, licences, onboarding,
    portfolios, preferences, prices, protection, provenance, reconciliation, reviews, risk_profile, skills, sleeves, studio,
    superadmin, threads, vault,
)
from app.api import india_tax_planning

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(core.router)
api_router.include_router(agents.router)
api_router.include_router(studio.router)
api_router.include_router(analytics.router)
api_router.include_router(atlas.router)
api_router.include_router(provenance.router)
api_router.include_router(conduit.router)
api_router.include_router(admin.router)
api_router.include_router(compliance_program.router)
api_router.include_router(crm.router)
api_router.include_router(corporate_actions.router)
api_router.include_router(sleeves.router)
api_router.include_router(account_registration.router)
api_router.include_router(account_registration.registration_audit_router)
api_router.include_router(ai_governance.router)
api_router.include_router(composites.router)
api_router.include_router(billing.router)
api_router.include_router(valuations.router)
api_router.include_router(prices.router)
api_router.include_router(reconciliation.router)
api_router.include_router(protection.router)
api_router.include_router(licences.router)
# India's tax planning (B-396).
api_router.include_router(india_tax_planning.router)
api_router.include_router(risk_profile.router)
api_router.include_router(reviews.router)
api_router.include_router(ips.router)
api_router.include_router(balance_sheet.router)
api_router.include_router(exits.router)
api_router.include_router(trades.router)
api_router.include_router(aml.router)
api_router.include_router(consents.router)
api_router.include_router(document_matrix.router)
api_router.include_router(transfer_files.router)
api_router.include_router(aml_monitoring.router)
api_router.include_router(money_in.router)
api_router.include_router(account_features.router)
api_router.include_router(onboarding_scoreboard.router)
api_router.include_router(repapering.router)
api_router.include_router(advisers.router)
api_router.include_router(briefs.router)
api_router.include_router(preferences.router)
api_router.include_router(introductions.router)
api_router.include_router(autonomy.router)
api_router.include_router(rulebook.router)
api_router.include_router(cash_movement.router)
api_router.include_router(client_file.router)
api_router.include_router(financial_plan.router)
api_router.include_router(equity_comp.router)
api_router.include_router(shelf.router)
api_router.include_router(canvas.router)
api_router.include_router(onboarding.router)
api_router.include_router(engage.router)
api_router.include_router(skills.router)
api_router.include_router(superadmin.router)
api_router.include_router(portfolios.router)
api_router.include_router(threads.router)
api_router.include_router(vault.router)
# Held away, line by line, and how it is doing (B-198).
from app.api import held_away as held_away_api  # noqa: E402

api_router.include_router(held_away_api.router)
# Outside agents call Astra's tools through MCP, with a person's key (B-166).
from app.api import outside_agents as outside_agents_api  # noqa: E402

api_router.include_router(outside_agents_api.router)
# An adviser's own recommendations to a client, and what became of each (B-175).
from app.api import advice_file as advice_file_api  # noqa: E402

api_router.include_router(advice_file_api.router)
# The plan of record: baselines, reviews and deliveries, and the firm's plan metrics (B-181).
from app.api import plan_record as plan_record_api  # noqa: E402

api_router.include_router(plan_record_api.router)
# The consolidation workbench, India (B-389).
from app.api import consolidation as consolidation_api  # noqa: E402

api_router.include_router(consolidation_api.router)

# Health cover and a savings policy's values, India (B-397).
from app.api import health_cover as health_cover_api  # noqa: E402

api_router.include_router(health_cover_api.router)
# Insurance product facts, India (B-538).
from app.api import insurance_facts as insurance_facts_api  # noqa: E402

api_router.include_router(insurance_facts_api.router)
# The unbundling comparison, India (B-539).
from app.api import unbundling as unbundling_api  # noqa: E402

api_router.include_router(unbundling_api.router)
# India: the KYC registry status (B-386).
from app.api import kyc_registry as kyc_registry_api  # noqa: E402

api_router.include_router(kyc_registry_api.router)

# India's asset register, will checks and NRI planning (B-398).
from app.api import estate_nri as estate_nri_api  # noqa: E402
from app.api import india_agreements as india_agreements_api  # noqa: E402

api_router.include_router(estate_nri_api.router)
api_router.include_router(india_agreements_api.router)
# The program-selection file: every program considered for a household, with what was rejected (B-440).
from app.api import program_selection as program_selection_api  # noqa: E402

api_router.include_router(program_selection_api.router)
# Price and reference history loaded from a file a person supplies; downloads nothing (B-444).
from app.api import price_history as price_history_api  # noqa: E402

api_router.include_router(price_history_api.router)
# The annual gain budget per taxpayer, read for the Tax page (B-433).
from app.api import gain_budget as gain_budget_api  # noqa: E402

api_router.include_router(gain_budget_api.router)
# India's construction scoreboard: the portfolio construction metric catalogue (B-448).
from app.api import construction_scoreboard as construction_scoreboard_api  # noqa: E402

api_router.include_router(construction_scoreboard_api.router)
# India's operations scoreboard: the ten operating measures (B-481).
from app.api import operations_scoreboard as operations_scoreboard_api  # noqa: E402

api_router.include_router(operations_scoreboard_api.router)
# India's compliance scoreboard: the nine compliance measures (B-574).
from app.api import compliance_scoreboard as compliance_scoreboard_api  # noqa: E402

api_router.include_router(compliance_scoreboard_api.router)

# The quarter-end close (B-514).
from app.api import quarter_close as quarter_close_api  # noqa: E402

api_router.include_router(quarter_close_api.router)
# India's scheme screen, read on the Product shelf (B-445).
from app.api import scheme_screen as scheme_screen_api  # noqa: E402

api_router.include_router(scheme_screen_api.router)
# India's category checks and expense ratio slab, read on the Product shelf (B-544).
from app.api import category_checks as category_checks_api  # noqa: E402

api_router.include_router(category_checks_api.router)
from app.api import debt_facts as debt_facts_api  # noqa: E402
api_router.include_router(debt_facts_api.router)
from app.api import etf_facts as etf_facts_api  # noqa: E402
api_router.include_router(etf_facts_api.router)
# Governed model portfolios, read for the Models page (B-431).
from app.api import model_governance as model_governance_api  # noqa: E402

api_router.include_router(model_governance_api.router)

from app.api import model_campaign as model_campaign_api  # noqa: E402

api_router.include_router(model_campaign_api.router)
# A household's allocation policy against actual, read for the client's Financial plan page (B-430).
from app.api import household_policy as household_policy_api  # noqa: E402

api_router.include_router(household_policy_api.router)
# India's transition glidepath, read for the Consolidation page (B-436).
from app.api import transition as transition_api  # noqa: E402

api_router.include_router(transition_api.router)
# The research file, its watch and the exit protocol, read on the Product shelf (B-446).
from app.api import research_file as research_file_api  # noqa: E402

api_router.include_router(research_file_api.router)
# India's construction anchor map: each rule's source, date and counsel status (B-450).
from app.api import anchor_map as anchor_map_api  # noqa: E402

api_router.include_router(anchor_map_api.router)
from app.api import access_log as access_log_api  # noqa: E402
from app.api import data_requests as data_requests_api  # noqa: E402

api_router.include_router(data_requests_api.router)
from app.api import data_exports as data_exports_api  # noqa: E402

api_router.include_router(data_exports_api.router)

api_router.include_router(access_log_api.router)
# PMS and AIF manager diligence, and AIF commitments against the illiquidity budget (B-447).
from app.api import manager_diligence as manager_diligence_api  # noqa: E402

api_router.include_router(manager_diligence_api.router)
# Requests for a client's consent to trades, read for the Consents page (B-479).
from app.api import consent_requests as consent_requests_api  # noqa: E402

api_router.include_router(consent_requests_api.router)

# The error register (B-476).
from app.api import error_register as error_register_api  # noqa: E402

api_router.include_router(error_register_api.router)

# The incident register, playbooks, drills and freeze windows (B-477).
from app.api import incidents as incidents_api  # noqa: E402

api_router.include_router(incidents_api.router)
from app.api import audit_findings as audit_findings_api  # noqa: E402

api_router.include_router(audit_findings_api.router)
from app.api import audit_binder as audit_binder_api  # noqa: E402

api_router.include_router(audit_binder_api.router)
from app.api import pmla_supervision as pmla_supervision_api  # noqa: E402

api_router.include_router(pmla_supervision_api.router)

# The regulatory change register (B-560).
from app.api import regulatory_changes as regulatory_changes_api  # noqa: E402

api_router.include_router(regulatory_changes_api.router)

# The association and referral register (B-566).
from app.api import associations as associations_api  # noqa: E402

api_router.include_router(associations_api.router)

# Surveillance cases and the scenario book (B-568).
from app.api import surveillance_cases as surveillance_cases_api  # noqa: E402

api_router.include_router(surveillance_cases_api.router)

# Advice given outside Astra and its attestation (B-572).
from app.api import communications as communications_api  # noqa: E402

api_router.include_router(communications_api.router)

# The transaction register (B-466).
from app.api import txn_register as txn_register_api  # noqa: E402

api_router.include_router(txn_register_api.router)
