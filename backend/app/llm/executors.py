"""Tool executors — wire gateway tools to real domain logic.

Each tool in the catalogue has a corresponding executor that calls the actual
business logic (household_brain, runtime.decide, execute_order_set, etc.) and
returns a result. Executors run after the gateway validates role access and
(if needed) user confirmation — but decide_recommendation and execute_orders
still re-check the domain-level rules (decision_rights, exactly-once locking)
because those are stricter than the tool catalogue's coarse role list and are
the actual source of truth per CLAUDE.md.
"""
from __future__ import annotations

import re
import uuid
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core.graph import household_brain
from app.llm.admin_executors import AdminToolExecutors
from app.llm.consolidation_executors import ConsolidationExecutors
from app.llm.gst_executors import GstExecutors
from app.llm.health_cover_executors import HealthCoverExecutors
from app.llm.insurance_facts_executors import InsuranceFactsExecutors
from app.llm.pmla_executors import PmlaExecutors
from app.llm.retirement_stack_executors import RetirementStackExecutors
from app.llm.planning_measures_executors import PlanningMeasureExecutors
from app.llm.advice_file_executors import AdviceFileExecutors
from app.llm.program_selection_executors import ProgramSelectionExecutors
from app.llm.program_cost_executors import ProgramCostExecutors
from app.llm.construction_executors import ConstructionExecutors
from app.llm.operations_executors import OperationsExecutors
from app.llm.compliance_scoreboard_executors import ComplianceScoreboardExecutors
from app.llm.price_history_executors import PriceHistoryExecutors
from app.llm.benchmark_executors import BenchmarkExecutors
from app.llm.return_executors import ReturnPolicyExecutors
from app.llm.quarter_close_executors import QuarterCloseExecutors
from app.llm.report_release_executors import ReportReleaseExecutors
from app.llm.report_pack_executors import ReportPackExecutors
from app.llm.gain_budget_executors import GainBudgetExecutors
from app.llm.frictions_executors import FrictionExecutors
from app.llm.stp_executors import StpExecutors
from app.llm.new_money_executors import NewMoneyExecutors
from app.llm.values_overlay_executors import ValuesOverlayExecutors
from app.llm.tracking_executors import TrackingExecutors
from app.llm.model_executors import ModelExecutors
from app.llm.model_campaign_executors import ModelCampaignExecutors
from app.llm.consent_request_executors import ConsentRequestExecutors
from app.llm.transition_executors import TransitionExecutors
from app.llm.cma_executors import CmaExecutors, cma_rows, cma_terms
from app.llm.advice_practice_executors import AdvicePracticeExecutors
from app.llm.india_agreements_executors import IndiaAgreementsExecutors
from app.llm.estate_nri_executors import EstateNriExecutors
from app.llm.india_executors import IndiaExecutors
from app.llm.estate_care_executors import EstateCareExecutors
from app.llm.goal_executors import GoalExecutors
from app.llm.india_data_executors import IndiaDataExecutors
from app.llm.india_family_executors import IndiaFamilyExecutors
from app.llm.india_polish_executors import IndiaPolishExecutors
from app.llm.fee_terms_executors import FeeTermsExecutors
from app.llm.fee_review_executors import FeeReviewExecutors
from app.llm.ad_library_executors import AdLibraryExecutors
from app.llm.audit_findings_executors import AuditFindingExecutors
from app.llm.audit_binder_executors import AuditBinderExecutors
from app.llm.advice_proof_executors import AdviceProofExecutors
from app.llm.ledger_seal_executors import LedgerSealExecutors
from app.llm.ai_register_executors import AiRegisterExecutors
from app.llm.access_log_executors import AccessLogExecutors
from app.llm.data_protection_executors import DataProtectionExecutors
from app.llm.pmla_supervision_executors import PmlaSupervisionExecutors
from app.llm.india_gates_executors import IndiaGatesExecutors
from app.llm.india_batch_b_executors import IndiaBatchBExecutors
from app.llm.india_batch_a_executors import IndiaBatchAExecutors
from app.llm.savings_checks_executors import SavingsChecksExecutors
from app.llm.bonds_executors import BondsExecutors
from app.llm.category_check_executors import CategoryCheckExecutors
from app.llm.pms_tax_drag_executors import PmsTaxDragExecutors
from app.llm.securities_loan_executors import SecuritiesLoanExecutors
from app.llm.debt_facts_executors import DebtFactsExecutors
from app.llm.etf_facts_executors import EtfFactsExecutors
from app.llm.international_routes_executors import InternationalRoutesExecutors
from app.llm.product_approval_executors import ProductApprovalExecutors
from app.llm.product_file_executors import ProductFileExecutors
from app.llm.wrapper_comparison_executors import WrapperComparisonExecutors
from app.llm.unbundling_executors import UnbundlingExecutors
from app.llm.india_tax_planning_executors import IndiaTaxPlanningExecutors
from app.llm.india_money_executors import IndiaMoneyExecutors
from app.llm.sip_failure_executors import SipFailureExecutors
from app.llm.identity_check_executors import IdentityCheckExecutors
from app.llm.kyc_registry_executors import KycRegistryExecutors
from app.llm.client_onboarding_executors import ClientOnboardingExecutors
from app.llm.india_batch_c_executors import IndiaBatchCExecutors
from app.llm.error_register_executors import ErrorRegisterExecutors
from app.llm.txn_register_executors import TxnRegisterExecutors
from app.llm.statement_file_executors import StatementFileExecutors
from app.llm.incident_executors import IncidentExecutors
from app.llm.compliance_program_executors import ComplianceProgramExecutors
from app.llm.regulatory_change_executors import RegulatoryChangeExecutors
from app.llm.capacity_register_executors import CapacityRegisterExecutors
from app.llm.association_executors import AssociationExecutors
from app.llm.distributor_number_executors import DistributorNumberExecutors
from app.llm.nz_licence_executors import NzLicenceExecutors
from app.llm.nz_registers_executors import NzRegistersExecutors
from app.llm.surveillance_case_executors import SurveillanceCaseExecutors
from app.llm.communications_executors import CommunicationsExecutors
from app.llm.recon_queue_executors import ReconQueueExecutors
from app.llm.market_holiday_executors import MarketHolidayExecutors
from app.llm.holder_action_executors import POST_FIGURES, HolderActionExecutors
from app.llm.india_rem_e_executors import IndiaRemEExecutors
from app.llm.india_rem_d_executors import IndiaRemDExecutors
from app.llm.india_governance_executors import IndiaGovernanceExecutors
from app.llm.plan_record_executors import PlanRecordExecutors
from app.llm.planning_fix_executors import PlanningFixExecutors
from app.llm.scheme_executors import SchemeExecutors
from app.llm.scheme_screen_executors import SchemeScreenExecutors
from app.llm.research_file_executors import ResearchFileExecutors
from app.llm.diligence_executors import DiligenceExecutors
from app.llm.asset_mix_executors import AssetMixExecutors
from app.llm.household_policy_executors import HouseholdPolicyExecutors
from app.llm.anchor_executors import AnchorExecutors
from app.models.enums import UserRole
from app.models.graph import Account, Goal, Household, LegalEntity, Mandate, Person
from app.models.portfolio import Holding, Instrument, Price


class ExecutorError(Exception):
    """Error during tool execution."""
    pass


def _registry_said(rows: list) -> str:
    """What the board says about the KYC registry before any timeline (India, B-386)."""
    known = [r for r in rows if r.get("registry")]
    if not known:
        return ""
    missing = [r["prospect_name"] for r in known if r["registry"]["status"] == "not_looked_up"]
    held = [r["prospect_name"] for r in known if r["registry"]["status"] in ("on_hold", "rejected")]
    out = ""
    if missing:
        out += (f" KYC registry status not looked up for {', '.join(missing[:6])}{' and more' if len(missing) > 6 else ''}: "
                "promise no timeline for them until it is.")
    if held:
        out += f" On hold or rejected at the registry: {', '.join(held[:6])}."
    return out


def residency_recorders():
    from app.aurea_core import residency

    return residency.RECORDERS


def markets_money(amount):
    from app.aurea_core import markets

    return None if amount is None else markets.money(amount, "INR")


def _parse_uuid(value: Any, field: str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        raise ExecutorError(f"Invalid {field}: {value}")


# Words a person says about a proposal that no proposal's title carries.
_PROPOSAL_NOISE = {"the", "a", "an", "of", "for", "and", "on", "proposal", "proposals", "recommendation", "recommendations"}


class ToolExecutors(AdminToolExecutors, AiRegisterExecutors, AccessLogExecutors, DataProtectionExecutors, EstateCareExecutors, AdviceFileExecutors, PlanRecordExecutors, IndiaDataExecutors, IndiaExecutors,
                    IndiaFamilyExecutors, IndiaGovernanceExecutors, IndiaPolishExecutors, IndiaGatesExecutors, IndiaBatchBExecutors, IndiaBatchAExecutors, IndiaBatchCExecutors,
                    IndiaRemEExecutors, IndiaRemDExecutors, PlanningFixExecutors, ConsolidationExecutors,
                    IndiaMoneyExecutors, HealthCoverExecutors, GoalExecutors, KycRegistryExecutors, IdentityCheckExecutors,
                    PmlaExecutors, RetirementStackExecutors, IndiaTaxPlanningExecutors,
                    AdvicePracticeExecutors, EstateNriExecutors, ClientOnboardingExecutors, PlanningMeasureExecutors,
                    IndiaAgreementsExecutors, ProgramSelectionExecutors, SchemeExecutors, PriceHistoryExecutors, GainBudgetExecutors, CmaExecutors, AssetMixExecutors, ConstructionExecutors, SchemeScreenExecutors, ModelExecutors, HouseholdPolicyExecutors, TransitionExecutors, ResearchFileExecutors, ProgramCostExecutors, FrictionExecutors, NewMoneyExecutors, AnchorExecutors, StpExecutors, ValuesOverlayExecutors, DiligenceExecutors, ModelCampaignExecutors, TrackingExecutors, ConsentRequestExecutors, SipFailureExecutors, ErrorRegisterExecutors, TxnRegisterExecutors, StatementFileExecutors, IncidentExecutors, ReconQueueExecutors, MarketHolidayExecutors, HolderActionExecutors, OperationsExecutors, BenchmarkExecutors, FeeTermsExecutors, ReturnPolicyExecutors, GstExecutors, FeeReviewExecutors, ReportReleaseExecutors, QuarterCloseExecutors, ReportPackExecutors, SavingsChecksExecutors, ProductApprovalExecutors, UnbundlingExecutors, WrapperComparisonExecutors, InsuranceFactsExecutors, BondsExecutors, CategoryCheckExecutors, SecuritiesLoanExecutors, DebtFactsExecutors, PmsTaxDragExecutors, InternationalRoutesExecutors, EtfFactsExecutors, ProductFileExecutors, ComplianceProgramExecutors, AuditFindingExecutors, AuditBinderExecutors, AdviceProofExecutors, LedgerSealExecutors, PmlaSupervisionExecutors, RegulatoryChangeExecutors, CapacityRegisterExecutors, AssociationExecutors, AdLibraryExecutors, SurveillanceCaseExecutors, CommunicationsExecutors, ComplianceScoreboardExecutors, DistributorNumberExecutors, NzLicenceExecutors, NzRegistersExecutors):
    """Factory for tool executors. Each tool_key maps to an executor function. The Admin and Connectors pages'
    tools are AdminToolExecutors' (app/llm/admin_executors.py)."""

    def __init__(self, session: AsyncSession, user_id: uuid.UUID, role: UserRole, firm_id: uuid.UUID,
                 on_card=None):
        self.session = session
        self.user_id = user_id
        self.role = role
        self.firm_id = firm_id
        # Called with the run's card each time its beats move, so the gateway can publish them.
        self.on_card = on_card
        # The card the person confirmed, set by the gateway: a decision that sends words sends those (B-498).
        self.shown: dict | None = None

    async def execute(self, tool_key: str, inputs: dict[str, Any]) -> dict[str, Any]:
        """Execute a tool by key and return the result."""
        from app.core.tools import coerce_inputs

        inputs = coerce_inputs(tool_key, inputs)     # a yes-or-no reaches every executor as True or False (B-487)

        executor_map = {
            "read_household": self.read_household,
            "search_households": self.search_households,
            "check_household_wash_sale": self.check_household_wash_sale,
            "read_performance": self.read_performance,
            "read_billing": self.read_billing,
            "read_private_valuations": self.read_private_valuations,
            "record_valuation": self.record_valuation,
            "read_price_freshness": self.read_price_freshness,
            "refresh_prices": self.refresh_prices,
            "read_tax_position": self.read_tax_position,
            "read_licences": self.read_licences,
            "record_client_consent": self.record_client_consent,
            "read_pre_advice": self.read_pre_advice,
            "read_compliance_calendar": self.read_compliance_calendar,
            "record_compliance_filing": self.record_compliance_filing,
            "read_residency": self.read_residency,
            "record_residency": self.record_residency,
            "record_guardian": self.record_guardian,
            "read_pms": self.read_pms,
            "read_pms_report": self.read_pms_report,
            "record_pms_agreement": self.record_pms_agreement,
            "record_sebi_registration": self.record_sebi_registration,
            "read_protection": self.read_protection,
            "record_protection_policy": self.record_protection_policy,
            "end_protection_policy": self.end_protection_policy,
            "set_care_assumptions": self.set_care_assumptions,
            "record_income": self.record_income,
            "read_risk_profiles": self.read_risk_profiles,
            "decide_risk_profile": self.decide_risk_profile,
            "set_risk_profile_refresh": self.set_risk_profile_refresh,
            "read_client_reviews": self.read_client_reviews,
            "record_client_review": self.record_client_review,
            "set_review_cadence": self.set_review_cadence,
            "book_client_review": self.book_client_review,
            "read_ips_monitoring": self.read_ips_monitoring,
            "read_client_exits": self.read_client_exits,
            "read_aml_reviews": self.read_aml_reviews,
            "rate_aml_risk": self.rate_aml_risk,
            "read_repapering": self.read_repapering,
            "start_repapering": self.start_repapering,
            "record_repapering": self.record_repapering,
            "read_my_day": self.read_my_day,
            "read_autonomy_policies": self.read_autonomy_policies,
            "read_compliance_rules": self.read_compliance_rules,
            "start_onboarding": self.start_onboarding,
            "set_compliance_rule": self.set_compliance_rule,
            "set_agent_control": self.set_agent_control,
            "set_autonomy_policy": self.set_autonomy_policy,
            "read_advisers": self.read_advisers,
            "assign_adviser": self.assign_adviser,
            "record_private_transfer_item": self.record_private_transfer_item,
            "read_onboarding_scoreboard": self.read_onboarding_scoreboard,
            "record_onboarding_feedback": self.record_onboarding_feedback,
            "read_account_features": self.read_account_features,
            "request_account_feature": self.request_account_feature,
            "decide_account_feature": self.decide_account_feature,
            "record_senior_hold": self.record_senior_hold,
            "read_money_in": self.read_money_in,
            "record_bank_link": self.record_bank_link,
            "record_deposit": self.record_deposit,
            "revalidate_standing_instruction": self.revalidate_standing_instruction,
            "read_transaction_monitoring": self.read_transaction_monitoring,
            "decide_monitoring_alert": self.decide_monitoring_alert,
            "record_investigation_step": self.record_investigation_step,
            "read_transfer_files": self.read_transfer_files,
            "record_transfer_event": self.record_transfer_event,
            "record_rollover_facts": self.record_rollover_facts,
            "read_document_matrix": self.read_document_matrix,
            "record_registration_detail": self.record_registration_detail,
            "set_custodian_documents": self.set_custodian_documents,
            "read_consents": self.read_consents,
            "record_consent": self.record_consent,
            "read_onboarding_queues": self.read_onboarding_queues,
            "record_screening_decision": self.record_screening_decision,
            "sign_off_edd": self.sign_off_edd,
            "read_trades": self.read_trades,
            "read_tax_documents": self.read_tax_documents,
            "record_tax_document": self.record_tax_document,
            "read_cash_movements": self.read_cash_movements,
            "request_cash_movement": self.request_cash_movement,
            "record_cash_paid": self.record_cash_paid,
            "cancel_cash_request": self.cancel_cash_request,
            "record_standing_instruction": self.record_standing_instruction,
            "end_standing_instruction": self.end_standing_instruction,
            "read_sips": self.read_sips,
            "record_pan": self.record_pan,
            "record_native_name": self.record_native_name,
            "record_sip": self.record_sip,
            "end_sip": self.end_sip,
            "start_phase_in": self.start_phase_in,
            "end_phase_in": self.end_phase_in,
            "read_client_file": self.read_client_file,
            "record_trusted_contact": self.record_trusted_contact,
            "record_estate_document": self.record_estate_document,
            "record_life_event": self.record_life_event,
            "record_discovery_note": self.record_discovery_note,
            "read_financial_plan": self.read_financial_plan,
            "record_income_stream": self.record_income_stream,
            "end_income_stream": self.end_income_stream,
            "record_education_goal": self.record_education_goal,
            "read_equity_comp": self.read_equity_comp,
            "record_equity_grant": self.record_equity_grant,
            "end_equity_grant": self.end_equity_grant,
            "record_concentration_plan": self.record_concentration_plan,
            "read_product_shelf": self.read_product_shelf,
            "record_product_decision": self.record_product_decision,
            "add_product": self.add_product,
            "record_target_market": self.record_target_market,
            "approve_distribution": self.approve_distribution,
            "record_product_tier": self.record_product_tier,
            "sign_off_product_tier": self.sign_off_product_tier,
            "read_target_market": self.read_target_market,
            "read_product_fit": self.read_product_fit,
            "read_distribution": self.read_distribution,
            "record_pitch_outcome": self.record_pitch_outcome,
            "record_investor_status": self.record_investor_status,
            "set_approved_products_only": self.set_approved_products_only,
            "start_client_departure": self.start_client_departure,
            "record_client_death": self.record_client_death,
            "record_executor": self.record_executor,
            "record_account_transfer": self.record_account_transfer,
            "close_client_exit": self.close_client_exit,
            "withdraw_client_exit": self.withdraw_client_exit,
            "record_ips": self.record_ips,
            "read_balance_sheet": self.read_balance_sheet,
            "record_balance_item": self.record_balance_item,
            "end_balance_item": self.end_balance_item,
            # Held away, line by line, and how it is doing (B-198).
            "read_held_away": self.read_held_away,
            "record_held_away_holding": self.record_held_away_holding,
            "end_held_away_holding": self.end_held_away_holding,
            "read_reconciliation": self.read_reconciliation,
            "import_custody_statement": self.import_custody_statement,
            "resolve_recon_break": self.resolve_recon_break,
            "explain_invoice": self.explain_invoice,
            "run_billing": self.run_billing,
            "credit_invoice": self.credit_invoice,
            # Fee terms changed, ended and refunded (B-510): app/llm/fee_terms_executors.py.
            **self._fee_terms_map(),
            "record_gst_registration": self.record_gst_registration,
            # The fee file and the yearly recalculation (B-511): app/llm/fee_review_executors.py.
            **self._fee_review_map(),
            # Audits, inspections and findings (B-561): app/llm/audit_findings_executors.py.
            **self._audit_findings_map(),
            **self._audit_binder_map(),  # B-562: app/llm/audit_binder_executors.py
            **self._advice_proof_map(),  # app/llm/advice_proof_executors.py
            **self._ledger_seal_map(),  # app/llm/ledger_seal_executors.py
            # The advertisement library (B-565): app/llm/ad_library_executors.py.
            **self._ad_library_map(),
            # AML supervision records (B-573): app/llm/pmla_supervision_executors.py.
            **self._pmla_supervision_map(),
            "read_composites": self.read_composites,
            "read_composite_report": self.read_composite_report,
            "read_firm_definition_check": self.read_firm_definition_check,
            "read_ai_governance_summary": self.read_ai_governance_summary,
            **self._ai_register_map(),  # B-606, B-607, B-608: app/llm/ai_register_executors.py
            **self._access_log_map(),   # B-604: app/llm/access_log_executors.py
            **self._data_protection_map(),   # B-609, B-610, B-615: app/llm/data_protection_executors.py
            "read_account_registration": self.read_account_registration,
            "set_account_registration": self.set_account_registration,
            "add_account_beneficiary": self.add_account_beneficiary,
            "read_beneficiary_audit": self.read_beneficiary_audit,
            "read_portfolio": self.read_portfolio,
            "search_holdings": self.search_holdings,
            "screen_book": self.screen_book,
            "read_tax_book": self.read_tax_book,
            "read_estate": self.read_estate,
            "read_family": self.read_family,
            "read_behavioural": self.read_behavioural,
            "read_regulatory_countdown": self.read_regulatory_countdown,
            "read_skills": self.read_skills,
            "create_skill": self.create_skill,
            "update_skill": self.update_skill,
            "delete_skill": self.delete_skill,
            "clone_skill": self.clone_skill,
            "run_skill": self.run_skill,
            "read_book_batches": self.read_book_batches,
            "start_book_batch": self.start_book_batch,
            "read_client_canvas": self.read_client_canvas,
            "record_questionnaire": self.record_questionnaire,
            "read_my_wealth": self.read_my_wealth,
            "read_my_net_worth": self.read_my_net_worth,
            "read_my_decisions": self.read_my_decisions,
            "read_my_file_access": self.read_my_file_access,
            "read_my_privacy": self.read_my_privacy,   # B-650, B-651: aurea_core/client_view.privacy
            "read_my_ips": self.read_my_ips,
            "read_my_retirement": self.read_my_retirement,
            "read_my_goals": self.read_my_goals,
            "read_my_fees": self.read_my_fees,
            "read_my_report": self.read_my_report,
            "read_recommendations": self.read_recommendations,
            "read_agents": self.read_agents,
            "open_view": self.open_view,  # outside the gateway's turn no id is grounded, so only id-free views open
            "run_agent": self.run_agent,
            "read_agent_history": self.read_agent_history,
            "read_capacity": self.read_capacity,
            "read_analytics": self.read_analytics,
            "read_onboarding_cases": self.read_onboarding_cases,
            "read_meetings": self.read_meetings,
            "read_tasks": self.read_tasks,
            "complete_task": self.complete_task,
            "assign_task": self.assign_task,
            "create_task": self.create_task,
            "read_household_team": self.read_household_team,
            "read_succession": self.read_succession,
            "read_adviser_capacity": self.read_adviser_capacity,
            "read_life_signals": self.read_life_signals,
            "read_private_commitments": self.read_private_commitments,
            "read_family_office": self.read_family_office,
            "read_agent_value": self.read_agent_value,
            "record_family_charter": self.record_family_charter,
            "record_family_meeting": self.record_family_meeting,
            "record_private_commitment": self.record_private_commitment,
            "record_private_fund_event": self.record_private_fund_event,
            "dismiss_life_signal": self.dismiss_life_signal,
            "set_adviser_capacity": self.set_adviser_capacity,
            "change_household_team": self.change_household_team,
            "refer_proposal": self.refer_proposal,
            "read_reports": self.read_reports,
            "withdraw_report": self.withdraw_report,
            "read_messages": self.read_messages,
            "send_client_message": self.send_client_message,
            "read_provenance": self.read_provenance,
            "resolve_surveillance_flag": self.resolve_surveillance_flag,
            "escalate_surveillance_flag": self.escalate_surveillance_flag,
            "evaluate_agents": self.evaluate_agents,
            "decide_recommendation": self.decide_recommendation,
            "execute_orders": self.execute_orders,
            "update_goal": self.update_goal,
            **self._program_map(),   # B-559: app/llm/compliance_program_executors.py
            **self._regulatory_change_map(),   # B-560: app/llm/regulatory_change_executors.py
            **self._capacity_map(),  # B-557: app/llm/capacity_register_executors.py
            **self._association_map(),   # B-566: app/llm/association_executors.py
            **self._distributor_number_map(),   # B-569: app/llm/distributor_number_executors.py
            **self._nz_licence_map(),   # B-725 to B-730: app/llm/nz_licence_executors.py
            **self._nz_registers_map(),   # B-735 to B-737: app/llm/nz_registers_executors.py
            **self._surveillance_case_map(),   # B-568: app/llm/surveillance_case_executors.py
            **self._communications_map(),   # B-572: app/llm/communications_executors.py
            "read_crm_pipeline": self.read_crm_pipeline,
            "prepare_prospect_meeting": self.prepare_prospect_meeting,
            "find_introductions": self.find_introductions,
            # A persona from public sources, the network map and an RM's own LinkedIn export (B-202, B-201).
            "read_persona": self.read_persona,
            "read_network_map": self.read_network_map,
            "import_linkedin_connections": self.import_linkedin_connections,
            "record_relationship": self.record_relationship,
            "read_brief_profile": self.read_brief_profile,
            "set_brief_profile": self.set_brief_profile,
            "read_agent_preferences": self.read_agent_preferences,
            "remember_preference": self.remember_preference,
            "end_preference": self.end_preference,
            "read_outside_agents": self.read_outside_agents,
            "revoke_outside_agent": self.revoke_outside_agent,
            "read_assumption_set": self.read_assumption_set,
            "read_giving": self.read_giving,
            "read_healthcare_costs": self.read_healthcare_costs,
            "read_after_tax": self.read_after_tax,
            "read_survivor_readiness": self.read_survivor_readiness,
            "run_guardrail_spending": self.run_guardrail_spending,
            "record_guardrail_terms": self.record_guardrail_terms,
            "read_employer_benefits": self.read_employer_benefits,
            "record_employer_benefit": self.record_employer_benefit,
            "end_employer_benefit": self.end_employer_benefit,
            "read_plan_triggers": self.read_plan_triggers,
            "set_plan_tier": self.set_plan_tier,
            "read_roth_window": self.read_roth_window,
            "read_social_security": self.read_social_security,
            "read_tax_returns": self.read_tax_returns,
            "record_tax_return": self.record_tax_return,
            "record_nz_tax_inputs": self.record_nz_tax_inputs,
            "record_household_currency": self.record_household_currency,
            "run_plan_scenario": self.run_plan_scenario,
            "save_plan_scenario": self.save_plan_scenario,
            "read_plan_scenarios": self.read_plan_scenarios,
            "record_assumption_set": self.record_assumption_set,
            "create_crm_contact": self.create_crm_contact,
            "create_crm_opportunity": self.create_crm_opportunity,
            "log_crm_activity": self.log_crm_activity,
            "update_crm_opportunity_stage": self.update_crm_opportunity_stage,
            "read_corporate_actions": self.read_corporate_actions,
            "compute_corporate_action_entitlements": self.compute_corporate_action_entitlements,
            "post_corporate_action_entitlement": self.post_corporate_action_entitlement,
            "read_sleeves": self.read_sleeves,
            "net_sleeve_intents": self.net_sleeve_intents,
            # The Admin and Connectors pages (B-96), one implementation with their routes (aurea_core/platform_admin.py).
            "read_admin_settings": self.read_admin_settings,
            "update_firm_profile": self.update_firm_profile,
            "set_agent_switches": self.set_agent_switches,
            "invite_user": self.invite_user,
            "change_user": self.change_user,
            "save_segment": self.save_segment,
            "save_mandate_type": self.save_mandate_type,
            "set_mandate_suitability": self.set_mandate_suitability,
            "set_notification": self.set_notification,
            "add_research": self.add_research,
            "research_action": self.research_action,
            "save_model_portfolio": self.save_model_portfolio,
            "set_model_targets": self.set_model_targets,
            "delete_model_portfolio": self.delete_model_portfolio,
            "add_connector": self.add_connector,
            "set_connector": self.set_connector,
            "sync_connector": self.sync_connector,
            "set_cmas": self.set_cmas,
            "set_model_routing": self.set_model_routing,
            # The Foundation layer (B-161 to B-163): which system owns each domain, and its syncs.
            "read_foundation_sources": self.read_foundation_sources,
            "set_foundation_owner": self.set_foundation_owner,
            "sync_foundation_source": self.sync_foundation_source,
            # The estate gaps (B-185) and how care will be paid (B-186): app/llm/estate_care_executors.py.
            **self._estate_care_map(),
            # The advice file (B-175): app/llm/advice_file_executors.py.
            **self._advice_file_map(),
            # India's program-selection file (B-440): app/llm/program_selection_executors.py.
            **self._program_selection_map(),
            # What each program costs a year (B-441): app/llm/program_cost_executors.py.
            **self._program_cost_map(),
            # India's construction scoreboard (B-448): app/llm/construction_executors.py.
            **self._construction_map(),
            # India's operations scoreboard (B-481): app/llm/operations_executors.py.
            **self._operations_map(),
            # India's compliance scoreboard (B-574): app/llm/compliance_scoreboard_executors.py.
            **self._compliance_scoreboard_map(),
            # Price history from a file a person supplies (B-444): app/llm/price_history_executors.py.
            **self._price_history_map(),
            # What a benchmark series is, price only or total return (B-503): app/llm/benchmark_executors.py.
            **self._benchmark_map(),
            # The firm's return policy (B-507): app/llm/return_executors.py.
            **self._return_policy_map(),
            # Report release checks, outliers, restatements and delivery (B-513): app/llm/report_release_executors.py.
            **self._report_release_map(),
            # The quarter-end close (B-514): app/llm/quarter_close_executors.py.
            **self._quarter_close_map(),
            # The quarterly pack's template and disclosure blocks (B-512): app/llm/report_pack_executors.py.
            **self._report_pack_map(),
            # The annual gain budget per taxpayer (B-433): app/llm/gain_budget_executors.py.
            **self._gain_budget_map(),
            # Exit loads, STT and the 12-month boundary (B-434): app/llm/frictions_executors.py.
            **self._friction_map(),
            **self._new_money_map(),
            # A systematic transfer from a liquid fund (B-439): app/llm/stp_executors.py.
            **self._stp_map(),
            # India's construction anchor map (B-450): app/llm/anchor_executors.py.
            **self._anchor_map_tools(),
            # Values overlays (B-442): app/llm/values_overlay_executors.py.
            **self._overlay_map(),
            # The measured tracking difference of a restriction (B-443): app/llm/tracking_executors.py.
            **self._tracking_map(),
            # Model portfolios as versioned, committee-approved products (B-431): app/llm/model_executors.py.
            **self._model_map(),
            # A model version put to its followers as a consented campaign (B-437): app/llm/model_campaign_executors.py.
            **self._campaign_map(),
            # A consent request's words, last day and chase (B-479): app/llm/consent_request_executors.py.
            **self._consent_request_map(),
            # India's transition glidepath (B-436): app/llm/transition_executors.py.
            **self._transition_map(),
            # The workings behind the planning returns (B-428): app/llm/cma_executors.py.
            **self._cma_map(),
            # India's adviser operating model and the sample audit of advice files (B-399): app/llm/advice_practice_executors.py.
            **self._advice_practice_map(),
            # India's agreements, disclosures and the NRI checklist (B-391): app/llm/india_agreements_executors.py.
            **self._agreements_map(),
            # India's asset register, will checks, treaty certificates and moves (B-398): app/llm/estate_nri_executors.py.
            **self._estate_nri_map(),
            # India's tax records and KYC (rows 11 and 12): app/llm/india_executors.py.
            **self._india_map(),
            # The plan of record (B-181): app/llm/plan_record_executors.py.
            **self._plan_record_map(),
            # India rows 9 and 10: app/llm/india_data_executors.py.
            **self._india_data_map(),
            # The error register and error account (B-476): app/llm/error_register_executors.py.
            **self._error_register_map(),
            # The transaction register (B-466): app/llm/txn_register_executors.py.
            **self._txn_register_map(),
            # Indian statement files (B-470): app/llm/statement_file_executors.py.
            **self._statement_file_map(),
            # Incidents, playbooks, drills and freeze windows (B-477): app/llm/incident_executors.py.
            **self._incident_map(),
            # The break queue and the reconciliation certificate (B-472): app/llm/recon_queue_executors.py.
            **self._recon_queue_map(),
            # Holiday lists from the circular (B-468): app/llm/market_holiday_executors.py.
            **self._market_holiday_map(),
            # A direct holder's corporate actions (B-469): app/llm/holder_action_executors.py.
            **self._holder_action_map(),
            # India row 13: app/llm/india_family_executors.py.
            **self._india_family_map(),
            # India row 14: app/llm/india_governance_executors.py.
            **self._india_governance_map(),
            **self._india_polish_map(),
            # India, the L100 items (B-290 to B-292, B-300): app/llm/india_gates_executors.py.
            **self._india_gates_map(),
            # India, languages, WhatsApp and the India Stack seams (B-301, B-302): app/llm/india_batch_b_executors.py.
            **self._india_batch_b_map(),
            # India, batch A (B-293, B-295, B-296, B-299): app/llm/india_batch_a_executors.py.
            **self._india_batch_a_map(),
            # India money in and bank rules (B-388): app/llm/india_money_executors.py.
            **self._india_money_map(),
            # No SIP dies silently (B-465): app/llm/sip_failure_executors.py.
            **self._sip_failure_map(),
            # India, the KYC registry status (B-386): app/llm/kyc_registry_executors.py.
            **self._kyc_registry_map(),
            # India onboarding, a client's own reading (B-392): app/llm/client_onboarding_executors.py.
            **self._client_onboarding_map(),
            # India, identity and bank checks (B-387): app/llm/identity_check_executors.py.
            **self._identity_check_map(),
            # India, batch C (B-294, B-297, B-298): app/llm/india_batch_c_executors.py.
            **self._india_batch_c_map(),
            # India, batch E (B-324, B-330, B-331, B-332): app/llm/india_rem_e_executors.py.
            **self._india_rem_e_map(),
            # India, the remainders (B-303, B-283, B-274): app/llm/india_rem_d_executors.py, and the KYC review period (admin_executors.py).
            **self._india_rem_d_map(),
            # B-393: what the Indian regime comparison reads about a person: app/llm/planning_fix_executors.py.
            "record_tax_inputs": self.record_tax_inputs,
            # India, the consolidation workbench (B-389): app/llm/consolidation_executors.py.
            **self._consolidation_map(),
            # India, small-savings caps, Sukanya eligibility and the deposit insurer's limit (B-540): app/llm/savings_checks_executors.py.
            **self._savings_checks_map(),
            # India, a listed bond's facts and a REIT or InvIT distribution's parts (B-541): app/llm/bonds_executors.py.
            **self._bonds_map(),
            # India, category checks and the expense ratio slab (B-544): app/llm/category_check_executors.py.
            **self._category_check_map(),
            # India, a PMS manager's tax drag (B-546): app/llm/pms_tax_drag_executors.py.
            **self._pms_tax_drag_map(),
            # India, a loan against securities (B-547): app/llm/securities_loan_executors.py.
            **self._securities_loan_map(),
            # India, a debt scheme's maturity, duration and yield, and the target-maturity ladder (B-545): app/llm/debt_facts_executors.py.
            **self._debt_facts_map(),
            # India, a passive product's recorded vehicle and screen (B-542): app/llm/etf_facts_executors.py.
            **self._etf_facts_map(),
            # India, the three international routes (B-548): app/llm/international_routes_executors.py.
            **self._international_routes_map(),
            # A product's approval memo (B-536): app/llm/product_approval_executors.py.
            **self._product_approval_map(),
            # A product's file (B-551): app/llm/product_file_executors.py.
            **self._product_file_map(),
            # The wrapper comparison for hedged and alternative strategies (B-534): app/llm/wrapper_comparison_executors.py.
            **self._wrapper_comparison_map(),
            # The unbundling comparison, a policy against a term policy plus a fund (B-539): app/llm/unbundling_executors.py.
            **self._unbundling_map(),
            # India, health cover and a savings policy's values (B-397): app/llm/health_cover_executors.py.
            **self._health_map(),
            # Insurance product facts (B-538): app/llm/insurance_facts_executors.py.
            **self._insurance_facts_map(),
            # B-394: goals recorded and sized, and a SIP's goal: app/llm/goal_executors.py.
            **self._goal_tools_map(),
            # The PMLA programme (B-390): app/llm/pmla_executors.py.
            **self._pmla_map(),
            # India's retirement stack (B-395): app/llm/retirement_stack_executors.py.
            **self._retirement_stack_map(),
            # B-396: India's tax planning: app/llm/india_tax_planning_executors.py.
            **self._india_tax_planning_map(),
            # India's planning measures (B-400): app/llm/planning_measures_executors.py.
            **self._planning_measures_map(),
            "read_kyc_review_period": self.read_kyc_review_period,
            "set_kyc_review": self.set_kyc_review,
            # India, mutual fund schemes and their facts (B-426): app/llm/scheme_executors.py.
            **self._scheme_map(),
            # The asset mix across the whole balance sheet (B-427): app/llm/asset_mix_executors.py.
            **self._asset_mix_map(),
            # India, the scheme screen's measures (B-445): app/llm/scheme_screen_executors.py.
            **self._scheme_screen_map(),
            # The household's allocation policy with goal portfolios (B-430): app/llm/household_policy_executors.py.
            **self._household_policy_map(),
            # India, the research file, its watch and the exit protocol (B-446): app/llm/research_file_executors.py.
            **self._research_file_map(),
            # India, PMS and AIF diligence, the AIF illiquidity budget and fund tax statements (B-447): app/llm/diligence_executors.py.
            **self._diligence_map(),
        }

        executor = executor_map.get(tool_key)
        if not executor:
            raise ExecutorError(f"No executor for tool '{tool_key}'")
        # New Zealand reads its own clocks on the registers India's tools keep (B-735 to B-737, B-795); None for any other firm.
        executor = await self._nz_register_executor(tool_key) or executor

        try:
            result = await executor(inputs)
            if isinstance(result, dict):
                # An Indian law figure in a result carries what counsel said about it, "not reviewed" by default (India row 14).
                from app.aurea_core import counsel_review

                await counsel_review.annotate(self.session, await self._firm(), result)
            await self._note_household(tool_key, inputs, refused=False)
            return result
        except ExecutorError:
            await self._note_household(tool_key, inputs, refused=True)
            raise
        except Exception as e:
            raise ExecutorError(f"Tool '{tool_key}' failed: {e}")

    async def _note_household(self, tool_key: str, inputs: dict[str, Any], *, refused: bool) -> None:
        """Who opened which household (B-604, aurea_core/access_log.py): a tool given a household's id that answered is a read
        by this person; one refused for a household of another firm is an entitlement event. The same write is the client's
        "who opened my file" row (B-591, B-638). A tool given a record's id instead (an account, mandate, case, meeting, order,
        proposal, task, report) is a read of that record's one household, and a list tool the log names is one list read
        (B-635). The log's own tool is not a read of the household. Never raises, so the log cannot fail the tool."""
        household_id = inputs.get("household_id") if isinstance(inputs, dict) else None
        if tool_key == "read_access_log" or not isinstance(inputs, dict):
            return
        try:
            from app.aurea_core import access_log

            if not household_id:
                if refused:
                    return
                if tool_key in access_log.LIST_READS["tool"]:
                    await access_log.note_list(self.session, firm_id=self.firm_id, user_id=self.user_id, role=self.role,
                                               surface="tool", what=tool_key)
                elif records := access_log.records_named(inputs):
                    await access_log.note_record_read(self.session, firm_id=self.firm_id, user_id=self.user_id, role=self.role,
                                                      records=records, surface="tool", what=tool_key)
                return
            if not refused:
                await access_log.note_read(self.session, firm_id=self.firm_id, user_id=self.user_id, role=self.role,
                                           household_id=household_id, surface="tool", what=tool_key)
            elif await access_log.outside_firm(self.session, self.firm_id, household_id):
                await access_log.note_refusal(self.session, firm_id=self.firm_id, user_id=self.user_id, role=self.role,
                                              kind=access_log.FIRM_SCOPE, subject=tool_key, own_commit=False)
        except Exception:
            pass

    # ─────────────────────────────────────────────────────────────────────
    # Read-only tools
    # ─────────────────────────────────────────────────────────────────────

    async def read_household(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Fetch a household's complete brain."""
        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")

        brain = await household_brain(self.session, household_id, firm_id=self.firm_id)
        if not brain:
            raise ExecutorError(f"Household {household_id} not found or access denied")

        return {
            "household_id": str(household_id),
            "brain": brain,
            "message": f"Fetched household brain with {len(brain.get('accounts', []))} accounts",
        }

    async def search_households(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Search households by name, with each match's accounts inline — resolves a
        phrase like 'the Chen Family's Trust Custody account' to an account_id without a
        second read_household round trip."""
        query = inputs.get("query")
        if not query:
            raise ExecutorError("query is required")
        limit = int(inputs.get("limit") or 10)

        # A client is searched for by their own name as often as by the household's.
        named = f"%{query}%"
        households = (
            await self.session.execute(
                select(Household)
                .where(Household.firm_id == self.firm_id, or_(
                    Household.name.ilike(named),
                    Household.id.in_(select(Person.household_id).where(Person.firm_id == self.firm_id, Person.full_name.ilike(named))),
                    Household.id.in_(select(LegalEntity.household_id).where(LegalEntity.firm_id == self.firm_id, LegalEntity.name.ilike(named)))))
                .limit(limit)
            )
        ).scalars().all()

        results = []
        for h in households:
            persons = (
                await self.session.execute(select(Person).where(Person.household_id == h.id))
            ).scalars().all()
            entities = (
                await self.session.execute(select(LegalEntity).where(LegalEntity.household_id == h.id))
            ).scalars().all()
            person_ids = [p.id for p in persons]
            entity_ids = [e.id for e in entities]

            conds = []
            if person_ids:
                conds.append(Mandate.person_id.in_(person_ids))
            if entity_ids:
                conds.append(Mandate.entity_id.in_(entity_ids))
            mandates = (
                await self.session.execute(select(Mandate).where(or_(*conds)))
            ).scalars().all() if conds else []

            mandate_ids = [m.id for m in mandates]
            accounts = (
                await self.session.execute(select(Account).where(Account.mandate_id.in_(mandate_ids)))
            ).scalars().all() if mandate_ids else []

            results.append({
                "household_id": str(h.id), "name": h.name, "segment": str(h.segment),
                "jurisdiction": (h.values or {}).get("jurisdiction"),
                "accounts": [{
                    "account_id": str(a.id), "name": a.name, "custodian": a.custodian,
                } for a in accounts],
            })

        if not results:
            # Someone not yet a client is named as often as one who is: a pipeline contact or an onboarding case
            # comes before a household whose name only sounds alike (B-160).
            prospects, cases = await self._not_yet_clients(str(query))
            if prospects or cases:
                said = [f"{p['name']}, a pipeline {p['contact_type']}"
                        + (f" at {p['stage']}" if p.get("stage") else "")
                        + (f", owned by {p['owner']}" if p.get("owner") else ", with no owner recorded") for p in prospects]
                said += [f"{c['prospect_name']}'s onboarding case ({c['status']})" for c in cases
                         if not any(p.get("onboarding_case_id") == c["case_id"] for p in prospects)]
                return {
                    "results": [], "prospects": prospects, "onboarding_cases": cases,
                    "message": (f"No household matches '{query}': not a client yet. On file: " + "; ".join(said) + ". "
                                "Read the deal with read_crm_pipeline or prepare_prospect_meeting (contact_id), and the case with "
                                "read_onboarding_cases; offer no household in their place."),
                }
            near = await self._near_households(str(query))
            names = ", ".join(n["name"] for n in near)
            return {
                "results": [], "did_you_mean": near,
                "message": (f"No household matches '{query}'. Closest on file: {names}. None of them has been looked up: "
                            "ask which was meant before using one." if near
                            else f"No household matches '{query}', and no name on file is close to it."),
            }
        return {
            "results": results,
            "message": f"Found {len(results)} household(s) matching '{query}'",
        }

    async def _not_yet_clients(self, query: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Pipeline contacts and onboarding cases with this name, each only for a role that may read them: the
        pipeline as read_crm_pipeline reads it (an adviser their own contacts), cases as read_onboarding_cases does.
        A name contained in theirs, or failing that one close to it, as a household's would be."""
        from app.aurea_core import client_names
        from app.core.tools import tools_for_role
        from app.models.crm import CrmContact, CrmOpportunity
        from app.models.identity import User
        from app.models.onboarding import OnboardingCase

        held = tools_for_role(UserRole(self.role))
        want = query.strip().lower()

        def named(rows, name_of):
            hits = [r for r in rows if want and want in (name_of(r) or "").lower()]
            if hits:
                return hits
            return [r for r, _ in client_names.closest(query, [(r, name_of(r) or "") for r in rows], limit=3)]

        prospects: list[dict[str, Any]] = []
        if "read_crm_pipeline" in held:
            q = select(CrmContact).where(CrmContact.firm_id == self.firm_id, CrmContact.is_active.is_(True),
                                         CrmContact.household_id.is_(None))
            if UserRole(self.role) == UserRole.ADVISER:
                q = q.where(CrmContact.owner_user_id == self.user_id)
            for c in named((await self.session.execute(q)).scalars().all(), lambda c: c.full_name)[:5]:
                deal = (await self.session.execute(
                    select(CrmOpportunity).where(CrmOpportunity.firm_id == self.firm_id, CrmOpportunity.contact_id == c.id)
                    .order_by(CrmOpportunity.opened_at.desc().nulls_last(), CrmOpportunity.created_at.desc()).limit(1))).scalars().first()
                owner = await self.session.get(User, c.owner_user_id) if c.owner_user_id else None
                prospects.append({
                    "contact_id": str(c.id), "name": c.full_name, "contact_type": c.contact_type,
                    "owner": owner.full_name if owner else None,
                    "opportunity_id": str(deal.id) if deal else None, "stage": deal.stage if deal else None,
                    "onboarding_case_id": str(deal.onboarding_case_id) if deal and deal.onboarding_case_id else None,
                })
        cases: list[dict[str, Any]] = []
        if "read_onboarding_cases" in held:
            rows = (await self.session.execute(select(OnboardingCase).where(
                OnboardingCase.firm_id == self.firm_id, OnboardingCase.status.notin_(("approved", "rejected"))))).scalars().all()
            cases = [{"case_id": str(c.id), "prospect_name": c.prospect_name, "status": str(c.status)}
                     for c in named(rows, lambda c: c.prospect_name)[:5]]
        return prospects, cases

    async def _near_households(self, query: str) -> list[dict[str, Any]]:
        """This firm's households nearest a name that matched nothing, by their own name, their people's
        or their entities'."""
        from app.aurea_core import client_names

        names = {h: n for h, n in (await self.session.execute(
            select(Household.id, Household.name).where(Household.firm_id == self.firm_id))).all()}
        people = (await self.session.execute(
            select(Person.household_id, Person.full_name).where(Person.firm_id == self.firm_id))).all()
        entities = (await self.session.execute(
            select(LegalEntity.household_id, LegalEntity.name).where(LegalEntity.firm_id == self.firm_id))).all()
        found = client_names.closest(query, [*names.items(), *[(h, n) for h, n in [*people, *entities] if h in names]])
        return [{"household_id": str(h), "name": names[h], **({"matched": said} if said != names[h] else {})} for h, said in found]

    async def check_household_wash_sale(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import tax_intelligence

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        result = await tax_intelligence.household_wash_sale_calendar(
            self.session, household_id, firm_id=self.firm_id)
        if result is None:
            raise ExecutorError(f"Household {household_id} not found or access denied")

        from app.aurea_core import harvest_guard
        from app.models.tenant import Firm
        household = await self.session.get(Household, household_id)
        if harvest_guard.applies(await self.session.get(Firm, self.firm_id), household.values if household else None):
            return {**result, "violations": [], "total_disallowed_loss": 0,
                    "message": "India has no wash-sale rule, so there is no calendar to check. What applies is "
                               "the harvest guard on each proposal; read_tax_position has the tax position."}

        if not result.get("applies", True):
            return {**result, "message": f"The wash-sale rule binds households taxed in the US; {result['household_name']} "
                                         f"is taxed in {result['jurisdiction']}, so there is no wash-sale calendar."}

        n = len(result["violations"])
        result["message"] = (
            f"No wash-sale conflicts right now — {result['lots_checked']} lot(s) checked."
            if n == 0 else
            f"{n} lot(s) would trigger a wash sale if harvested now, disallowing "
            f"{result['total_disallowed_loss']:,.0f} of loss."
        )
        return result

    async def read_performance(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import performance, return_measures
        from app.models.tenant import Firm

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        # The household's XIRR and TWRR, labelled, with each goal's and each held scheme's (B-507).
        from app.aurea_core import gain_budget, net_returns

        try:
            result = await return_measures.household_view(
                self.session, household_id, firm_id=self.firm_id, tax_year=inputs.get("tax_year"),
                with_tax=self.role in gain_budget.READERS)
        except gain_budget.GainBudgetError as exc:
            raise ExecutorError(str(exc))
        if result is None:
            raise ExecutorError(f"Household {household_id} not found or access denied")

        d = result["disclosures"]
        firm = await self.session.get(Firm, self.firm_id)
        measured = return_measures.message(result, firm)
        costs = net_returns.message(result["after_costs"], firm)
        if result["twr"] is None and not result["suppressed"]:
            result["message"] = " ".join([
                "Performance could not be measured - there is not enough price history on file "
                "for this household's holdings.", *(f"{n[0].upper()}{n[1:]}." for n in performance.window_notes(d)),
                *measured[1:], *costs])
            return result

        notes = ["securities only", "gross of fees unless it says net", "no deposits or withdrawals recorded"]
        if d["synthetic_price_symbols"]:
            notes.append("synthetic prices: " + ", ".join(d["synthetic_price_symbols"]))
        if d["unpriced_flat_symbols"]:
            notes.append(
                "no price history, so counted in the total at its current value with zero return "
                "(not excluded): " + ", ".join(d["unpriced_flat_symbols"])
            )
        if d["stale_days"] and d["stale_days"] > 45:
            notes.append(f"latest price is {d['stale_days']} days old")
        notes += performance.window_notes(d)
        beside = []
        if result["suppressed"]:
            beside.append("No alpha or period figure is shown for a suppressed return.")
        else:
            if result["returns"]["annualised"] and result["benchmark_return"] is not None:
                beside.append(f"The benchmark and alpha are for the whole window, not a year's rate; the whole-window "
                              f"time-weighted return is {result['twr']:+.1%}.")
            beside.append(performance.benchmark_note(result))
        result["message"] = " ".join([*measured, "(" + "; ".join(notes) + ").", *beside, *costs])
        return result

    async def read_private_valuations(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import valuations

        rows = await valuations.private_valuations(self.session, self.firm_id)
        overdue = [r for r in rows if r["overdue"]]
        return {
            "instruments": rows,
            "message": (f"{len(rows)} private holding(s); {len(overdue)} without a current stated valuation."
                        if rows else "There are no private holdings."),
        }

    async def _valuation_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from datetime import date as _date

        symbol = (inputs.get("symbol") or "").strip()
        inst = (await self.session.execute(
            select(Instrument).where(Instrument.firm_id == self.firm_id, Instrument.symbol == symbol)
        )).scalar_one_or_none()
        if inst is None:
            raise ExecutorError(f"No instrument with symbol '{symbol}'.")
        try:
            as_of = _date.fromisoformat(str(inputs.get("as_of") or ""))
        except ValueError:
            raise ExecutorError("as_of must be a date, YYYY-MM-DD.")
        try:
            unit_value = float(inputs.get("unit_value"))
        except (TypeError, ValueError):
            raise ExecutorError("unit_value must be a number.")
        return {"instrument_id": inst.id, "as_of": as_of, "unit_value": unit_value,
                "source_document": inputs.get("source_document") or "", "notes": inputs.get("notes")}

    async def _valuation_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, markets, valuations

        args = await self._valuation_args(inputs)
        say = markets.money_for(await self._firm())
        try:
            r = await valuations.prepare_valuation(self.session, self.firm_id, **args)
        except valuations.ValuationError as exc:
            raise ExecutorError(str(exc))
        inst = r["inst"]
        return [("Fund", f"{inst.symbol} · {inst.name}"), ("Unit value", f"{r['unit_value']:,.4f} {inst.currency}"),
                ("Was", f"{r['prior_value']:,.4f} on {r['prior_date']}" if r["prior_value"] else "Nothing on file"),
                ("Change", f"{r['change']:+.1%}" if r["change"] is not None else None),
                ("As at", firm_time.spoken(args["as_of"])), ("Holdings revalued", str(len(r["held"]))),
                ("Value held", f"{say(r['value_before'])} becomes {say(r['value_after'])}"),
                ("Document", args["source_document"].strip()), ("Note", (args["notes"] or "").strip() or None)]

    async def record_valuation(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import valuations
        from app.models.identity import User
        from app.models.portfolio import Instrument as _Instrument

        # The gateway checks the catalogue's roles; this re-checks, as for the other tools that move money.
        if self.role not in (UserRole.OPERATIONS, UserRole.PORTFOLIO_TEAM):
            raise ExecutorError("Recording a valuation changes client balances and fees, so only "
                                "operations or the portfolio team may do it.")
        args = await self._valuation_args(inputs)
        inst = await self.session.get(_Instrument, args["instrument_id"])
        user = await self.session.get(User, self.user_id)
        try:
            result = await valuations.record_valuation(
                self.session, self.firm_id, recorded_by=user.email if user else "unknown", **args)
        except valuations.ValuationError as exc:
            raise ExecutorError(str(exc))
        move = f" ({result['change_pct']:+.1%} against {result['previous']['value']:,.4f})" if result["change_pct"] is not None else ""
        result["message"] = (
            f"Recorded {inst.symbol} at {result['unit_value']:,.4f} as at {result['as_of']}{move}, from "
            f"{result['source_document']}. {result['holdings_revalued']} holding(s) revalued, "
            f"{result['value_before']:,.2f} to {result['value_after']:,.2f}.")
        return result

    async def read_price_freshness(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import price_freshness

        result = await price_freshness.price_freshness(self.session, self.firm_id)
        s = result["summary"]
        bad = s["missing"] + s["synthetic"] + s["stale"]
        feed = result["feed"]
        parts = [f"{s['total']} held instrument(s): {s['current']} current, {s['ageing']} ageing, {bad} not trustworthy"]
        if s["share_not_current"]:
            parts.append(f"{s['share_not_current']:.0%} of the book's value rests on those")
        if not feed["live"]:
            parts.append("the live feed is switched off")
        elif feed["last_run"] and feed["last_run"]["failed"]:
            parts.append(f"the last run failed for {len(feed['last_run']['failed'])} symbol(s)")
        result["message"] = "; ".join(parts) + "."
        return result

    async def _refresh_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, price_freshness

        try:
            conn = await price_freshness.prepare_refresh(self.session, self.firm_id)
        except price_freshness.RefreshRefused as exc:
            raise ExecutorError(str(exc))
        s = (await price_freshness.price_freshness(self.session, self.firm_id))["summary"]
        last = conn.last_synced_at
        return [("Held instruments", str(s["total"])), ("Not current", str(s["total"] - s["current"])),
                ("Last fetched", firm_time.spoken(firm_time.today(await self._firm(), last)) if last else "Never"),
                ("Effect", "Holdings revalue at the new prices, which changes balances and fees")]

    async def refresh_prices(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import price_freshness

        # The gateway checks the catalogue's roles; this re-checks, as for the other tools that
        # revalue holdings.
        if self.role not in (UserRole.OPERATIONS, UserRole.PORTFOLIO_TEAM, UserRole.ADMIN):
            raise ExecutorError("Fetching prices revalues holdings, which changes client balances and fees, "
                                "so only operations, the portfolio team or an administrator may do it.")
        try:
            result = await price_freshness.refresh_prices(self.session, self.firm_id)
        except price_freshness.RefreshRefused as exc:
            raise ExecutorError(str(exc))
        if result["status"] == "error":
            result["message"] = f"The fetch failed: {result.get('error') or 'no prices could be fetched'}."
        else:
            fail = f"; {len(result['failed'])} symbol(s) failed" if result["failed"] else ""
            rv = (f"; {result['revalued']['holdings']} holding(s) revalued" if result["revalued"]
                  else "; nothing needed revaluing")
            result["message"] = (f"Fetched {result['resolved']} of {result['instruments']} instrument(s): "
                                 f"{result['inserted']} new price(s), {result['updated']} updated{fail}{rv}.")
        return result

    async def read_tax_position(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import markets, tax_intelligence
        from app.models.tenant import Firm

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        firm = await self.session.get(Firm, self.firm_id)
        result = await tax_intelligence.for_household(self.session, household_id, firm.jurisdiction, firm_id=self.firm_id, window=True)
        if result is None:
            raise ExecutorError(f"Household {household_id} not found or access denied")
        if result.get("supported") is False:
            result["message"] = f"This platform has no tax rules for {result['jurisdiction']}, so there is no report."
            return result
        s, say = result["summary"], markets.money_for(firm)
        if result["jurisdiction"] == "IN":
            result["message"] = (
                f"Tax Year {result['tax_year']}: {s['taxpayers']} taxpayer(s), estimated tax {say(s['estimated_tax'])}, "
                f"{say(s['exemption_unused'])} of exemption unused, {say(s['harvestable_loss'])} of harvestable "
                f"loss. Estimates for a qualified person to check.")
        else:
            result["message"] = f"{s['total_flags']} tax flag(s) for {result['household_name']}."
        return result

    async def read_licences(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import licences
        from app.models.tenant import Firm

        result = await licences.overview(self.session, await self.session.get(Firm, self.firm_id))
        from app.aurea_core import governance

        if self.role not in governance.READERS:
            result.pop("governance", None)      # the register and the licence map are compliance's, a branch leader's, operations' and the admin's
            result.pop("separation", None)      # the group and its flags are read by the same people
        if not result["applies"]:
            result["message"] = "This firm has no licences on file, so nothing here limits its agents by licence."
            return result
        names = ", ".join(l["name"] for l in result["licences"])
        open_gates = sum(1 for g in result.get("pre_advice", []) if not g["met"])
        result["message"] = (f"Licensed as {names}. {len(result['mandates'])} mandate(s); "
                             f"{len(result['awaiting_consent'])} proposal(s) waiting for a client's consent; "
                             f"{open_gates} adviser client(s) with paperwork missing before advice.")
        return result

    async def read_pre_advice(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import pre_advice
        from app.models.tenant import Firm

        firm = await self.session.get(Firm, self.firm_id)
        if inputs.get("household_id"):
            try:
                result = await pre_advice.status(self.session, firm, _parse_uuid(inputs["household_id"], "household_id"))
            except ValueError as exc:
                raise ExecutorError(str(exc))
            result["message"] = (f"{result['household']} is not on the adviser's track, so the gate does not apply."
                                 if not result["applies"] else f"{result['household']}: nothing missing before advice." if result["met"]
                                 else f"{result['household']}: missing {', '.join(result['missing'])}.")
            return result
        households = await pre_advice.for_firm(self.session, firm)
        missing = [h for h in households if not h["met"]]
        return {"households": households, "citation": pre_advice.CITATION, "stands_in": pre_advice.STANDS_IN,
                "message": (f"{len(households)} household(s) on the adviser's track; {len(missing)} with paperwork missing before advice."
                            if households else "No household is on an Investment Adviser's track here.")}

    async def read_compliance_calendar(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import compliance_calendar
        from app.models.tenant import Firm

        result = await compliance_calendar.overview(self.session, await self.session.get(Firm, self.firm_id))
        if not result["applies"]:
            result["message"] = "This firm holds no Indian licence, so it has no SEBI calendar here."
            return result
        c = result["counts"]
        result["message"] = (f"{c['overdue']} overdue, {c['due_soon']} due within {compliance_calendar.DUE_SOON_DAYS} days, "
                             f"{c['upcoming']} upcoming, {c['filed']} filed; {len(result['officers_missing'])} registration detail(s) not recorded.")
        return result

    async def _filing_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"obligation": inputs.get("obligation"), "period": inputs.get("period"),
                "filed_on": self._exit_day(inputs.get("filed_on"), "filed_on") if inputs.get("filed_on") else None,
                "reference": inputs.get("reference")}

    async def _filing_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import compliance_calendar, firm_time

        if self.role != UserRole.COMPLIANCE:
            raise ExecutorError("A filing is recorded by compliance.")
        firm = await self._firm()
        try:
            p = await compliance_calendar.prepare_filing(self.session, firm, **await self._filing_args(inputs))
        except compliance_calendar.CalendarError as exc:
            raise ExecutorError(str(exc))
        late = (p["filed_on"] - p["due_on"]).days
        return [("Obligation", p["obligation"].label), ("Period", p["period"]), ("Due", firm_time.spoken(p["due_on"])),
                ("Filed", firm_time.spoken(p["filed_on"]) + (f", {late} day(s) after it was due" if late > 0 else "")),
                ("Reference", p["reference"]), ("Rests on", p["obligation"].citation)]

    async def record_compliance_filing(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import compliance_calendar

        if self.role != UserRole.COMPLIANCE:
            raise ExecutorError("A filing is recorded by compliance.")
        try:
            result = await compliance_calendar.record_filing(self.session, await self._firm(), by=await self._shelf_user(),
                                                             note=inputs.get("note"), **await self._filing_args(inputs))
        except compliance_calendar.CalendarError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded."
        return result

    async def read_residency(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import guardianship, residency

        firm = await self._firm()
        if not residency.applies(firm):
            return {"applies": False, "message": "Residence is read for an Indian firm; this firm's market is not India."}
        if inputs.get("household_id"):
            try:
                view = await residency.household_view(self.session, firm, _parse_uuid(inputs["household_id"], "household_id"))
            except ValueError as exc:
                raise ExecutorError(str(exc))
            recorded = [p for p in view["people"] if p["recorded"]]
            view["message"] = (f"{view['household']}: {len(recorded)} of {len(view['people'])} people have a residence on file; "
                               f"the rest are not assessed, which does not mean resident.")
            view["applies"] = True
            return view
        result = await residency.overview(self.session, firm)
        result["guardians"] = await guardianship.overview(self.session, firm)
        c = result["counts"]
        result["message"] = (f"{len(result['households'])} household(s) with a residence on file, {c['non_resident']} non-resident "
                             f"or overseas citizen; {c['not_on_file']} people have none on file and are not assessed.")
        return result

    async def _residency_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import residency

        keys = (*residency.YEAR_FIELDS, *residency.PERSON_FIELDS)
        return {"person_id": inputs.get("person_id"), "document": inputs.get("document"), "tax_year": inputs.get("tax_year"),
                **{k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}}

    async def _residency_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import residency

        if self.role not in residency.RECORDERS:
            raise ExecutorError("A residence is recorded by an adviser, a paraplanner or operations.")
        try:
            p = await residency.prepare(self.session, await self._firm(), **await self._residency_args(inputs))
        except residency.ResidencyError as exc:
            raise ExecutorError(str(exc))
        status = p["status"]
        from app.aurea_core import kyc_registry

        firm = await self._firm()
        moved = kyc_registry.residency_change(p["previous"], p["facts"], await self._today())
        rekyc = await kyc_registry.residency_effect(self.session, firm, p["person"], moved)
        return [("Client", p["person"].full_name), ("Tax year", p["tax_year"]),
                *((c["label"], f"{c['before'] if c['before'] is not None else 'not on file'} -> {c['after']}") for c in p["changes"]),
                ("Residence test then", status["label"] + (f"; still needed: {', '.join(status['needs'])}" if status["needs"] else "")),
                ("Evidence", p["document"]),
                ("Re-KYC", (("Marks the KYC on file for refresh" if rekyc["kyc_on_file"] else "No KYC on file to mark") + "; a task for "
                            + (rekyc["owner"].full_name if rekyc["owner"] else "nobody: the household has no adviser on record")) if rekyc else None),
                ("Note", "Worked from what is recorded; a qualified person checks it")]

    async def record_residency(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import residency

        if self.role not in residency.RECORDERS:
            raise ExecutorError("A residence is recorded by an adviser, a paraplanner or operations.")
        try:
            result = await residency.record(self.session, await self._firm(), by=await self._shelf_user(), **await self._residency_args(inputs))
        except residency.ResidencyError as exc:
            raise ExecutorError(str(exc))
        raised = result.get("re_kyc")
        return {"households": [{"household_id": result["household_id"], "people": [result]}], "applies": True,
                "message": "Recorded." + (f" The change of residential status raises a re-KYC: a task is open for "
                                          f"{raised['owner'] or 'nobody (no adviser on record)'}"
                                          + (", and the KYC on file is marked for refresh." if raised["kyc_marked"] else
                                             ". No KYC record is on file to mark.") if raised else "")}

    def _guardian_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"minor_person_id": inputs.get("minor_person_id"), "guardian_name": inputs.get("guardian_name"),
                "relationship": inputs.get("relationship"), "document": inputs.get("document"),
                "guardian_person_id": inputs.get("guardian_person_id") or None}

    async def _guardian_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import guardianship

        if self.role not in residency_recorders():
            raise ExecutorError("A guardian is recorded by an adviser, a paraplanner or operations.")
        try:
            p = await guardianship.prepare(self.session, await self._firm(), **self._guardian_args(inputs))
        except guardianship.GuardianError as exc:
            raise ExecutorError(str(exc))
        s = p["status"]
        return [("Minor", p["minor"].full_name), ("Guardian", p["guardian_name"]),
                ("Relationship", guardianship.RELATIONSHIPS[p["relationship"]]),
                ("Replaces", p["before"]), ("Becomes an adult on", s.get("majority_on")), ("Evidence", p["document"]),
                ("Note", "The guardian operates the account; the minor never trades")]

    async def record_guardian(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import guardianship

        if self.role not in residency_recorders():
            raise ExecutorError("A guardian is recorded by an adviser, a paraplanner or operations.")
        try:
            result = await guardianship.record(self.session, await self._firm(), by=await self._shelf_user(), **self._guardian_args(inputs))
        except guardianship.GuardianError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded."
        return result

    async def read_pms(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import pms
        from app.models.graph import Mandate

        firm = await self._firm()
        if not pms.applies(firm):
            return {"applies": False, "clients": [], "message": "This firm holds no Portfolio Manager licence, so it has no PMS clients here."}
        if inputs.get("mandate_id"):
            mandate = await self.session.get(Mandate, _parse_uuid(inputs["mandate_id"], "mandate_id"))
            if mandate is None or mandate.firm_id != self.firm_id or mandate not in await pms.pms_mandates(self.session, firm):
                raise ExecutorError("That is not a PMS client of this firm. read_pms without an id lists them.")
            s = await pms.status(self.session, firm, mandate)
            return {"applies": True, "clients": [s], "held": 1 if s["held"] else 0, "without_agreement": 0 if s["agreement"] else 1,
                    "message": f"{s['client'] or s['mandate']}: " + (f"held, {'; '.join(s['held']).lower()}." if s["held"] else
                                                                      "nothing breaks a stated rule." if s["agreement"] else "no agreement recorded, not assessed.")}
        result = await pms.overview(self.session, firm)
        result["message"] = (f"{len(result['clients'])} PMS client(s); {result['held']} held for a recorded breach; "
                             f"{result['without_agreement']} with no agreement recorded, not assessed.")
        return result

    async def read_pms_report(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import pms

        try:
            result = await pms.client_report(self.session, await self._firm(), _parse_uuid(inputs.get("mandate_id"), "mandate_id"))
        except pms.PmsError as exc:
            raise ExecutorError(str(exc))
        if result["return"] is None:
            said = f"return not assessed. {result['not_assessed'][0]}"
        else:
            unit = result["return_basis"] == "unit_values"
            said = (f"{result['return'] * 100:.2f}% for the quarter, "
                    + ("time-weighted from value per unit" if unit else "on the book, securities only, gross")
                    + ("; a verifier's letter covers it, so it may be stated." if result["publishable"] else "; a draft for the manager, not publishable."))
            if not unit and result["prices"]["synthetic"]:
                said += f" It rests on a synthetic price ({', '.join(result['prices']['synthetic'])})."
        result["message"] = f"{result['client']}, {result['quarter']}: {said}"
        return result

    def _pms_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        keys = ("mandate_id", "strategy", "kind", "signed_on", "document", "initial_corpus", "segregated", "benchmarks", "fee_type",
                "fixed_rate", "performance_rate", "hurdle_rate", "high_water_mark", "operating_expense_rate", "exit_load")
        return {k: inputs.get(k) for k in keys}

    async def _pms_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, pms

        if self.role not in pms.RECORDERS:
            raise ExecutorError("A PMS agreement is recorded by the portfolio team, operations or an adviser.")
        firm = await self._firm()
        try:
            p = await pms.prepare(self.session, firm, **self._pms_args(inputs))
        except pms.PmsError as exc:
            raise ExecutorError(str(exc))
        f, today = p["fields"], firm_time.today(firm)
        agreement = type("A", (), {**f, "mandate_id": p["mandate"].id})()
        cs = pms.checks(firm, p["mandate"], agreement, await pms._accounts(self.session, p["mandate"].id), 0.0, today)
        pct = lambda v: None if v is None else f"{v * 100:.2f}%"   # noqa: E731
        return [("Mandate", p["mandate"].name), ("Strategy", f["strategy"]), ("Kind", pms.KINDS[f["kind"]]),
                ("Signed", firm_time.spoken(f["signed_on"])), ("Opening corpus", markets_money(f["initial_corpus"])),
                ("Own demat", None if f["segregated"] is None else ("Yes" if f["segregated"] else "No, pooled")),
                ("Benchmarks", ", ".join(f["benchmarks"]) or None), ("Fee", pms.FEE_TYPES.get(f["fee_type"] or "")),
                ("Fixed", pct(f["fixed_rate"])), ("Performance", pct(f["performance_rate"])), ("Hurdle", pct(f["hurdle_rate"])),
                ("High-water mark", None if f["high_water_mark"] is None else ("On the client's own" if f["high_water_mark"] else "None")),
                ("Operating expenses", pct(f["operating_expense_rate"])),
                ("Against the rules", "; ".join(f"{c['label']}: {c['state'].replace('_', ' ')}" for c in cs)),
                ("Replaces", p["before"].strategy if p["before"] else None), ("Evidence", f["document"])]

    async def record_pms_agreement(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import pms

        if self.role not in pms.RECORDERS:
            raise ExecutorError("A PMS agreement is recorded by the portfolio team, operations or an adviser.")
        try:
            s = await pms.record(self.session, await self._firm(), by=await self._shelf_user(), **self._pms_args(inputs))
        except pms.PmsError as exc:
            raise ExecutorError(str(exc))
        return {"applies": True, "clients": [s], "held": 1 if s["held"] else 0, "without_agreement": 0, "message": "Recorded."}

    async def _registration_details(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import compliance_calendar

        return {k: inputs.get(k) for k in compliance_calendar.OFFICER_KEYS if inputs.get(k)}

    async def _sebi_registration_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import compliance_calendar

        if self.role != UserRole.ADMIN:
            raise ExecutorError("The firm's registration and officers are its administrator's to record.")
        try:
            p = compliance_calendar.prepare_officers(await self._firm(), await self._registration_details(inputs), inputs.get("reason"))
        except compliance_calendar.CalendarError as exc:
            raise ExecutorError(str(exc))
        labels = dict(compliance_calendar.OFFICERS)
        return [*((labels[c["field"]], f"{c['before'] or 'not recorded'} → {c['after']}") for c in p["changes"]), ("Reason", p["reason"])]

    async def record_sebi_registration(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import compliance_calendar
        from app.models.identity import User

        if self.role != UserRole.ADMIN:
            raise ExecutorError("The firm's registration and officers are its administrator's to record.")
        try:
            result = await compliance_calendar.record_officers(self.session, await self._firm(), await self.session.get(User, self.user_id),
                                                               details=await self._registration_details(inputs), reason=inputs.get("reason"))
        except compliance_calendar.CalendarError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded."
        return result

    async def _consent_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import consent, markets
        from app.models.governance import Recommendation

        rec_id = _parse_uuid(inputs.get("recommendation_id"), "recommendation_id")
        rec = (await self.session.execute(select(Recommendation).where(
            Recommendation.id == rec_id, Recommendation.firm_id == self.firm_id))).scalar_one_or_none()
        if rec is None:
            raise ExecutorError(f"Proposal {rec_id} not found or access denied")
        firm = await self._firm()
        channel = str(inputs.get("channel") or "")
        given, wants_changes = self._consent_answer(inputs)
        try:
            r = await consent.prepare_answer(self.session, firm=firm, rec=rec, channel=channel, evidence_ref=inputs.get("evidence_ref"),
                                             given=given, wants_changes=wants_changes, note=inputs.get("note"))
        except consent.ConsentError as exc:
            raise ExecutorError(str(exc))
        say = markets.money_for(firm)
        lines = [f"{str(o['side']).title()} {float(o['quantity'] or 0):.12g} {o['symbol']} ({say(float(o['est_value'] or 0))})"
                 for o in r["consent"].orders or []]
        from app.aurea_core import fund_switches

        switched = await fund_switches.card_rows(self.session, firm, r["consent"].orders or []) if given else []   # B-438
        from app.aurea_core import nav_day

        switched += await nav_day.card_rows(self.session, firm, r["consent"].orders or []) if given else []   # B-464: placed on this answer
        return [("Proposal", rec.title), ("Mandate", rec.subject_label),
                *r.get("about", []),        # the request as it was sent, and its last day (B-479)
                ("Answer", "Yes: the orders are placed now" if given else
                 "No, the client wants changes: nothing is placed, and changed orders need a fresh consent" if wants_changes else
                 "No: nothing is placed"),
                ("How", channel.replace("_", " ")), ("Evidence", (inputs.get("evidence_ref") or "").strip() or None),
                ("Orders", "; ".join(lines)), *switched, ("Simulated", "Yes, for demonstration only" if r["simulated"] else None),
                ("Note", (inputs.get("note") or "").strip() or None)]

    @staticmethod
    def _consent_answer(inputs: dict[str, Any]) -> tuple[bool, bool]:
        """The answer and whether it asks for changes, read strictly: the word "false" is a no."""
        from app.llm.admin_executors import _flag

        given = _flag(inputs.get("given"), "given")
        if given is None:
            raise ExecutorError("Say whether the client consented: given is true or false.")
        return given, bool(_flag(inputs.get("wants_changes"), "wants_changes"))

    async def record_client_consent(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.atlas import runtime
        from app.aurea_core import consent
        from app.models.governance import Recommendation
        from app.models.identity import User
        from app.models.tenant import Firm

        if self.role not in (UserRole.ADVISER, UserRole.PARAPLANNER):
            raise ExecutorError("Recording a client's answer is for advisers and paraplanners.")
        rec_id = _parse_uuid(inputs.get("recommendation_id"), "recommendation_id")
        rec = (await self.session.execute(select(Recommendation).where(
            Recommendation.id == rec_id, Recommendation.firm_id == self.firm_id))).scalar_one_or_none()
        if rec is None:
            raise ExecutorError(f"Proposal {rec_id} not found or access denied")
        user = await self.session.get(User, self.user_id)
        given, wants_changes = self._consent_answer(inputs)
        try:
            rec = await runtime.client_response(
                self.session, firm=await self.session.get(Firm, self.firm_id), recommendation=rec,
                given=given, wants_changes=wants_changes, channel=str(inputs.get("channel") or ""),
                evidence_ref=inputs.get("evidence_ref"), note=inputs.get("note"),
                actor_label=user.email if user else "unknown")
        except (consent.ConsentError, runtime.AlreadyDecidedError) as exc:
            raise ExecutorError(str(exc))
        outcome = (rec.payload or {}).get("execution_result") or {}
        state = (rec.payload or {}).get("client_consent") or {}
        return {"recommendation_id": str(rec.id), "status": rec.status, "client_consent": state,
                "execution_result": outcome,
                "message": outcome.get("note") or f"The client's answer is on record: {state.get('status')}."}

    async def read_protection(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import protection

        if inputs.get("household_id"):
            household_id = _parse_uuid(inputs["household_id"], "household_id")
            result = await protection.for_household(self.session, household_id, firm_id=self.firm_id)
            if result is None:
                raise ExecutorError(f"Household {household_id} not found or access denied")
            s = result["summary"]
            result["message"] = (f"{result['household']}: {s['people']} earner(s), {s['gaps']} gap(s), "
                                 f"{s['not_assessed']} not assessed, {s['policies_counted']} polic(ies) counted."
                                 + (f" {s['employer_policies']} employer group polic(ies) are shown apart and not counted, because that "
                                    "cover ends with the job: each gap is without it, and gap_with_group_cover is what it would be with it."
                                    if s["employer_policies"] else ""))
            return result
        result = await protection.for_firm(self.session, self.firm_id)
        s = result["summary"]
        result["message"] = (f"{s['households']} household(s): {s['with_gap']} with a gap, {s['clear']} clear, "
                             f"{s['not_assessed']} not assessed, {s['no_people']} with no one to assess.")
        return result

    async def _protection_write(self, action) -> dict[str, Any]:
        from app.aurea_core import protection
        from app.models.identity import User

        # The gateway checks the catalogue's roles; this re-checks, as for the other record-keeping tools.
        if self.role not in (UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.OPERATIONS):
            raise ExecutorError("Recording protection details is for advisers, paraplanners and operations.")
        user = await self.session.get(User, self.user_id)
        try:
            return await action(protection, user.email if user else "unknown")
        except protection.ProtectionError as exc:
            raise ExecutorError(str(exc))

    def _policy_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from datetime import date as _date

        expires = None
        if inputs.get("expires_on"):
            try:
                expires = _date.fromisoformat(str(inputs["expires_on"]))
            except ValueError:
                raise ExecutorError("expires_on must be a date, YYYY-MM-DD.")
        return {"person_id": _parse_uuid(inputs.get("person_id"), "person_id"),
                "kind": str(inputs.get("kind") or "").strip().lower(), "provider": inputs.get("provider") or "",
                "source_document": inputs.get("source_document") or "", "sum_insured": inputs.get("sum_insured"),
                "annual_benefit": inputs.get("annual_benefit"), "benefit_to_age": inputs.get("benefit_to_age"),
                "benefit_years": inputs.get("benefit_years"), "expires_on": expires,
                "cover_basis": inputs.get("cover_basis"),
                "rider_of": _parse_uuid(inputs["rider_of"], "rider_of") if inputs.get("rider_of") else None,
                "group_cover": str(inputs.get("group_cover")).lower() == "true", "nominee": inputs.get("nominee"),
                "nominee_relationship": inputs.get("nominee_relationship"), "mwp": str(inputs.get("mwp")).lower() == "true",
                "terms_stated": inputs.get("terms_stated")}

    async def record_protection_policy(self, inputs: dict[str, Any]) -> dict[str, Any]:
        args = self._policy_args(inputs)
        result = await self._protection_write(lambda p, by: p.record_policy(
            self.session, self.firm_id, recorded_by=by, **args))
        result["message"] = f"Recorded {result['kind']} cover with {result['provider']} for {result['person']}."
        return result

    async def _protection_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What a protection Confirm card names, refused for the reasons doing it would be refused."""
        from app.aurea_core import markets, protection

        firm = await self._firm()
        say = markets.money_for(firm)
        kinds = {"life": "Life", "tpd": "Total and permanent disablement", "income_protection": "Income protection",
                 "long_term_care": "Long-term care", "critical_illness": "Critical illness", "personal_accident": "Personal accident",
                 "umbrella": "Umbrella (liability)", "property": "Property", "waiver_of_premium": "Waiver of premium"}
        try:
            if tool_key == "set_care_assumptions":
                r = await protection.prepare_care(self.session, self.firm_id, annual_cost=inputs.get("annual_cost"),
                                                  years=inputs.get("years"), source_document=inputs.get("source_document") or "")
                was = r["previous"]
                return [("Cost of care", f"{say(r['annual_cost'])} a year"), ("Planned for", f"{r['years']} years"),
                        ("Each person's need", say(r["annual_cost"] * r["years"])),
                        ("Replaces", f"{say(was['annual_cost'])} a year for {was['years']} years" if was else "Nothing set"),
                        ("Document", r["source"])]
            if tool_key == "record_protection_policy":
                r = await protection.prepare_policy(self.session, self.firm_id, **self._policy_args(inputs))
                return [("Insured", r["person"].full_name), ("Cover", kinds.get(r["kind"], r["kind"])), ("Provider", r["provider"]),
                        ("Sum insured", say(r["sum_insured"]) if r["sum_insured"] else None),
                        ("Annual benefit", say(r["annual_benefit"]) if r["annual_benefit"] else None),
                        ("Benefit to age", r["benefit_to_age"]),
                        ("Paid for", f"{r['benefit_years']} years" if r["benefit_years"] else
                         ("As long as care lasts" if r["kind"] == "long_term_care" else None)),
                        ("Ends on", r["expires_on"]),
                        ("Pays on", "An accident only" if r["cover_basis"] == "accident_only" else None),
                        ("Rider of", f"{kinds.get(r['rider_of'].kind, r['rider_of'].kind)} with {r['rider_of'].provider}" if r["rider_of"] else None),
                        ("Group cover", "Employer group cover" if r["group_cover"] else None),
                        ("Nominee", f"{r['nominee']} ({r['nominee_relationship']})" if r["nominee"] and r["nominee_relationship"] else r["nominee"]),
                        ("Written under", "Married Women's Property Act: outside the estate" if r["mwp"] else None),
                        ("Terms stated", r["terms_stated"]),
                        ("Counted", "No, " + why if (why := protection.not_counted_for(r["kind"], r["cover_basis"])
                                                     or (protection.GROUP_NOT_COUNTED if r["group_cover"] else None)) else None),
                        ("Document", r["source"])]
            if tool_key == "end_protection_policy":
                r = await protection.prepare_end(self.session, self.firm_id, _parse_uuid(inputs.get("policy_id"), "policy_id"),
                                                 reason=inputs.get("reason") or "")
                p = r["policy"]
                amount = p.sum_insured if p.sum_insured is not None else p.annual_benefit
                return [("Insured", r["person"].full_name if r["person"] else None), ("Cover", kinds.get(p.kind, p.kind)),
                        ("Provider", p.provider), ("Amount", say(float(amount)) if amount is not None else None),
                        ("Reason", r["reason"])]
            r = await protection.prepare_income(self.session, self.firm_id, person_id=_parse_uuid(inputs.get("person_id"), "person_id"),
                                                annual_income=inputs.get("annual_income"), source_document=inputs.get("source_document") or "")
            return [("Person", r["person"].full_name), ("Income", say(r["amount"])),
                    ("Replaces", say(r["previous"]) if r["previous"] is not None else "Nothing on file"), ("Document", r["source"])]
        except protection.ProtectionError as exc:
            raise ExecutorError(str(exc))

    async def set_care_assumptions(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """The firm's cost of care. A firm-wide figure, so it is a firm leader's to state, not an adviser's."""
        from app.aurea_core import markets, protection
        from app.models.identity import User

        if self.role not in (UserRole.BRANCH_LEADER, UserRole.ADMIN):
            raise ExecutorError("The firm's cost of care is set by a branch leader or an administrator.")
        user = await self.session.get(User, self.user_id)
        try:
            result = await protection.set_care(
                self.session, self.firm_id, annual_cost=inputs.get("annual_cost"), years=inputs.get("years"),
                source_document=inputs.get("source_document") or "", set_by=user.email if user else "unknown")
        except protection.ProtectionError as exc:
            raise ExecutorError(str(exc))
        say = markets.money_for(await self._firm())
        result["message"] = f"Care is now planned at {say(result['annual_cost'])} a year for {result['years']} years."
        return result

    async def end_protection_policy(self, inputs: dict[str, Any]) -> dict[str, Any]:
        policy_id = _parse_uuid(inputs.get("policy_id"), "policy_id")
        result = await self._protection_write(lambda p, by: p.end_policy(
            self.session, self.firm_id, policy_id, reason=inputs.get("reason") or "", by=by))
        result["message"] = f"The {result['kind']} policy with {result['provider']} has ended and no longer counts."
        return result

    async def record_income(self, inputs: dict[str, Any]) -> dict[str, Any]:
        person_id = _parse_uuid(inputs.get("person_id"), "person_id")
        result = await self._protection_write(lambda p, by: p.record_income(
            self.session, self.firm_id, person_id=person_id, annual_income=inputs.get("annual_income"),
            source_document=inputs.get("source_document") or "", recorded_by=by))
        result["message"] = f"Recorded an income of {result['annual_income']:,.0f} for {result['person']}."
        return result

    async def read_risk_profiles(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import profile_refresh, risk_profile

        if inputs.get("household_id"):
            household_id = _parse_uuid(inputs["household_id"], "household_id")
            result = await risk_profile.with_need(self.session, household_id, firm_id=self.firm_id)
            if result is None:
                raise ExecutorError(f"Household {household_id} not found or access denied")
            done = result["assessment"]
            wealth = result["wealth"]
            said = (f" What could be drawn on, less debts, covers {wealth['years_covered']} years of recorded spending." if wealth and wealth["status"] == "assessed"
                    else " Wealth against needs is not assessed: no spending is on file.")
            need, pair = result["return_need"], result["people_compared"]
            said += (f" The goals' needs ask for a compound return of {need['required_return']:.1%} a year"
                     + (f", against {need['expected']['compound']:.1%} expected from the current allocation" if need.get("expected") else "")
                     + "; that sits beside the questionnaire and changes nothing." if need["status"] == "assessed" and need.get("required_return") is not None
                     else " The goals are already covered by what is held and recorded contributions, at any return considered." if need["status"] == "assessed" and need["already_covered"]
                     else " The goals' needs are beyond a 40% return a year." if need["status"] == "assessed"
                     else f" The return the needs ask for is not assessed: {need['reason']}")
            if pair["gap"]:
                said += (f" {pair['gap']['between'][0]} and {pair['gap']['between'][1]} answered for themselves, {pair['gap']['indicated']} step(s) apart on the profile"
                         + (f", {pair['gap']['takes_less_risk']} taking less risk" if pair["gap"]["takes_less_risk"] else "") + ".")
            result["message"] = (f"{result['household']}: {result['status']}, indicated {done['indicated']}." if done and done["indicated"]
                                 else f"{result['household']}: no questionnaire is recorded here. That is all this shows. The firm may hold one elsewhere, so whether the profile on file is supported is not known: do not say it is unsupported."
                                 if result["status"] == "not_taken" else f"{result['household']}: {result['status']}.") + said
            result["refresh"] = await profile_refresh.view(self.session, await self._firm(), household_id)
            result["message"] += profile_refresh.summary(result["refresh"])
            return result
        result = await risk_profile.for_firm(self.session, self.firm_id)
        s = result["summary"]
        result["message"] = (f"{s['households']} household(s): {s['more_risk']} taking more risk than their answers "
                             f"support, {s['less_risk']} less, {s['aligned']} aligned, {s['not_taken']} not taken.")
        result["refresh"] = await profile_refresh.view(self.session, await self._firm())
        result["message"] += profile_refresh.summary(result["refresh"])
        return result

    async def set_risk_profile_refresh(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import profile_refresh, risk_profile
        from app.models.identity import User

        user = await self.session.get(User, self.user_id)
        try:
            refresh = await profile_refresh.set_cycle(self.session, await self._firm(), actor=user, months=inputs.get("months"),
                                                      source=inputs.get("source"), reason=inputs.get("reason"))
        except profile_refresh.RefreshError as exc:
            raise ExecutorError(str(exc))
        result = {**await risk_profile.for_firm(self.session, self.firm_id), "refresh": refresh}
        result["message"] = "Recorded." + profile_refresh.summary(refresh)
        return result

    async def _risk_refresh_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import profile_refresh

        firm = await self._firm()
        try:
            p = profile_refresh.prepare_cycle(firm, self.role, months=inputs.get("months"), source=inputs.get("source"),
                                              reason=inputs.get("reason"))
        except profile_refresh.RefreshError as exc:
            raise ExecutorError(str(exc))
        every = lambda n: f"Every {n} months" if n else "None recorded"  # noqa: E731
        return [("Refresh cycle", f"{every((p['was'] or {}).get('months'))} to {every(p['months'])}"),
                ("Stated in", p["source"]), ("Reason", p["reason"]), ("Effect", profile_refresh.BLOCKS_NOTHING)]

    async def decide_risk_profile(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import risk_profile
        from app.models.identity import User

        # The gateway checks the catalogue's roles; this re-checks, as for the other record-keeping tools.
        if self.role != UserRole.ADVISER:
            raise ExecutorError("Only an adviser decides a client's risk profile.")
        mandate_id = _parse_uuid(inputs.get("mandate_id"), "mandate_id")
        user = await self.session.get(User, self.user_id)
        try:
            result = await risk_profile.decide(
                self.session, self.firm_id, mandate_id, decision=str(inputs.get("decision") or "").strip().lower(),
                reason=inputs.get("reason"), by=user.email if user else "unknown")
        except risk_profile.RiskProfileError as exc:
            raise ExecutorError(str(exc))
        result["message"] = (f"{result['mandate']} is now {result['risk_profile']} with {result['capacity_for_loss']} capacity."
                             if result["decision"] == "adopt" else f"{result['mandate']} keeps its {result['risk_profile']} profile.")
        return result

    async def _risk_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What the risk decision's Confirm card names, refused for the reasons deciding would be refused."""
        from app.aurea_core import risk_profile

        decision = str(inputs.get("decision") or "").strip().lower()
        try:
            r = await risk_profile.prepare_decision(self.session, self.firm_id, _parse_uuid(inputs.get("mandate_id"), "mandate_id"),
                                                    decision=decision, reason=inputs.get("reason"))
        except risk_profile.RiskProfileError as exc:
            raise ExecutorError(str(exc))
        a = r["assessment"]
        on_file = f"{r['profile'] or 'None'} · {r['capacity'] or 'no capacity'}"
        return [("Mandate", r["mandate"].name), ("Decision", "Adopt the questionnaire" if decision == "adopt" else "Keep what is on file"),
                ("On file", on_file), ("Questionnaire", f"{a.indicated} · {a.capacity}"),
                ("Becomes", f"{a.indicated} · {a.capacity}" if decision == "adopt" else on_file), ("Reason", r["reason"]),
                ("Model", f"{r['model']} takes more risk than this profile, and stays until a person moves it" if r["model_fit"] == "above_profile" else None)]

    async def read_client_reviews(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import reviews

        if inputs.get("household_id"):
            household_id = _parse_uuid(inputs["household_id"], "household_id")
            result = await reviews.for_household(self.session, household_id, firm_id=self.firm_id)
            if result is None:
                raise ExecutorError(f"Household {household_id} not found or access denied")
            result["message"] = (f"{result['household']}: {result['status']}, next review due {result['next_due']}."
                                 if result["next_due"] else f"{result['household']}: no review on record.")
            return result
        result = await reviews.for_firm(self.session, self.firm_id)
        s = result["summary"]
        result["message"] = (f"{s['households']} household(s): {s['overdue']} overdue, {s['due_soon']} due within "
                             f"{result['due_soon_days']} days, {s['on_track']} on track, {s['no_record']} with no review on record.")
        return result

    @staticmethod
    def _review_day(value: Any, name: str):
        from datetime import date as _date

        if not value:
            return None
        try:
            return _date.fromisoformat(str(value)[:10])
        except ValueError:
            raise ExecutorError(f"{name} must be a date, YYYY-MM-DD.")

    def _review_record_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"held_on": self._review_day(inputs.get("held_on"), "held_on"), "covered": inputs.get("covered"),
                "notes": inputs.get("notes"),
                "meeting_id": _parse_uuid(inputs["meeting_id"], "meeting_id") if inputs.get("meeting_id") else None}

    async def _review_write(self, write, roles: set) -> dict[str, Any]:
        """A write to the review record: the role re-checked as for the other record-keeping tools, and
        a refusal handed back as the tool's error."""
        from app.aurea_core import reviews
        from app.models.identity import User

        if self.role not in roles:
            raise ExecutorError("Your role cannot change a client's review record.")
        user = await self.session.get(User, self.user_id)
        try:
            return await write(reviews, user.email if user else "unknown")
        except reviews.ReviewError as exc:
            raise ExecutorError(str(exc))

    async def record_client_review(self, inputs: dict[str, Any]) -> dict[str, Any]:
        household_id = _parse_uuid(inputs.get("household_id"), "household_id")
        args = self._review_record_args(inputs)
        result = await self._review_write(lambda r, by: r.record(
            self.session, household_id, firm_id=self.firm_id, by=by, role=str(self.role), **args),
            {UserRole.ADVISER, UserRole.PARAPLANNER})
        result["message"] = f"Recorded the review for {result['household']}. The next is due {result['next_due']}."
        return result

    async def set_review_cadence(self, inputs: dict[str, Any]) -> dict[str, Any]:
        household_id = _parse_uuid(inputs.get("household_id"), "household_id")
        result = await self._review_write(lambda r, by: r.set_cadence(
            self.session, household_id, firm_id=self.firm_id, months=inputs.get("months"), reason=inputs.get("reason"),
            by=by), {UserRole.ADVISER})
        result["message"] = f"{result['household']} is now reviewed every {result['cadence_months']} months."
        return result

    async def book_client_review(self, inputs: dict[str, Any]) -> dict[str, Any]:
        household_id = _parse_uuid(inputs.get("household_id"), "household_id")
        on = self._review_day(inputs.get("date"), "date")
        result = await self._review_write(lambda r, by: r.book(
            self.session, household_id, firm_id=self.firm_id, on=on, at=inputs.get("time"), by=by),
            {UserRole.ADVISER, UserRole.PARAPLANNER})
        result["message"] = f"Booked '{result['booked']['title']}' for {result['booked']['on']}."
        return result

    async def _review_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What a review Confirm card names, refused for the reasons doing it would be refused."""
        from app.aurea_core import firm_time, reviews

        household_id = _parse_uuid(inputs.get("household_id"), "household_id")
        try:
            if tool_key == "record_client_review":
                r = await reviews.prepare_record(self.session, household_id, firm_id=self.firm_id,
                                                 **self._review_record_args(inputs))
                return [("Client", r["household"].name), ("Held on", firm_time.spoken(r["held_on"])),
                        ("Covered", ", ".join(t.replace("_", " ") for t in r["covered"])),
                        ("Meeting", r["meeting"].title if r["meeting"] else None), ("Notes", r["notes"])]
            if tool_key == "set_review_cadence":
                r = await reviews.prepare_cadence(self.session, household_id, firm_id=self.firm_id,
                                                  months=inputs.get("months"), reason=inputs.get("reason"))
                return [("Client", r["household"].name), ("From", f"Every {r['was']} months"),
                        ("To", f"Every {r['months']} months"), ("Reason", r["reason"])]
            r = await reviews.prepare_booking(self.session, household_id, firm_id=self.firm_id,
                                              on=self._review_day(inputs.get("date"), "date"), at=inputs.get("time"))
            return [("Client", r["household"].name), ("Meeting", r["title"]),
                    ("When", f"{firm_time.spoken(r['when'].date())}, {r['when']:%H:%M}")]
        except reviews.ReviewError as exc:
            raise ExecutorError(str(exc))

    async def read_balance_sheet(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import balance_sheet, markets

        say = markets.money_for(await self._firm())
        if inputs.get("household_id"):
            household_id = _parse_uuid(inputs["household_id"], "household_id")
            result = await balance_sheet.for_household(self.session, household_id, firm_id=self.firm_id)
            if result is None:
                raise ExecutorError(f"Household {household_id} not found or access denied")
            flow = result["cash_flow"]
            result["message"] = (f"{result['household']}: net worth {say(result['net_worth'])}"
                                 + (" before any debts, because none are recorded here. It is neither a floor nor a ceiling: a debt "
                                    "or an asset held elsewhere and not recorded would move it either way." if result["basis"] == "assets_only" else ".")
                                 + (f" Income before tax less spending and debt payments leaves {say(flow['surplus'])} a year before tax."
                                    if flow["surplus"] is not None else ""))
            return result
        result = await balance_sheet.for_firm(self.session, self.firm_id)
        s = result["summary"]
        result["message"] = (f"{s['households']} household(s): {s['with_liabilities']} with debts recorded, {s['assets_only']} assets only "
                             f"with no debts recorded here, {s['cash_flow_assessed']} with cash flow assessed.")
        return result

    def _balance_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        rate = inputs.get("interest_rate")
        try:
            rate = float(rate) / 100 if rate not in (None, "") else None
        except (TypeError, ValueError):
            raise ExecutorError("interest_rate must be a number.")
        return {"kind": str(inputs.get("kind") or "").strip().lower(), "name": inputs.get("name") or "", "amount": inputs.get("amount"),
                "as_of": self._review_day(inputs.get("as_of"), "as_of"), "source_document": inputs.get("source_document") or "",
                "person_id": _parse_uuid(inputs["person_id"], "person_id") if inputs.get("person_id") else None,
                "annual_payment": inputs.get("annual_payment"), "interest_rate": rate,
                "ends_on": self._review_day(inputs.get("ends_on"), "ends_on"), "currency": inputs.get("currency"),
                "replaces_id": _parse_uuid(inputs["replaces_id"], "replaces_id") if inputs.get("replaces_id") else None}

    async def _balance_write(self, write) -> dict[str, Any]:
        from app.aurea_core import balance_sheet
        from app.models.identity import User

        if self.role not in (UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.OPERATIONS):
            raise ExecutorError("Your role cannot change a client's balance sheet.")
        user = await self.session.get(User, self.user_id)
        try:
            return await write(balance_sheet, user.email if user else "unknown")
        except balance_sheet.BalanceSheetError as exc:
            raise ExecutorError(str(exc))

    async def record_balance_item(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import markets

        household_id = _parse_uuid(inputs.get("household_id"), "household_id")
        args = self._balance_args(inputs)
        result = await self._balance_write(lambda b, by: b.record_item(
            self.session, household_id, firm_id=self.firm_id, by=by, **args))
        result["message"] = f"Recorded {result['recorded']}. {result['household']} now reads {markets.money_for(await self._firm())(result['net_worth'])}."
        return result

    async def end_balance_item(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import markets

        item_id = _parse_uuid(inputs.get("item_id"), "item_id")
        result = await self._balance_write(lambda b, by: b.end_item(
            self.session, item_id, firm_id=self.firm_id, reason=inputs.get("reason"), by=by))
        result["message"] = f"{result['ended_item']} has ended. {result['household']} now reads {markets.money_for(await self._firm())(result['net_worth'])}."
        return result

    async def _balance_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What a balance sheet Confirm card names, refused for the reasons doing it would be refused."""
        from app.aurea_core import balance_sheet, firm_time, markets

        say = markets.money_for(await self._firm())
        text = lambda k: k.replace("_", " ").capitalize()  # noqa: E731
        try:
            if tool_key == "end_balance_item":
                r = await balance_sheet.prepare_end(self.session, _parse_uuid(inputs.get("item_id"), "item_id"), firm_id=self.firm_id,
                                                    reason=inputs.get("reason"))
                i = r["item"]
                return [("Client", r["household"].name if r["household"] else None), ("Item", i.name), ("Type", text(i.kind)),
                        ("Amount", say(float(i.amount))), ("Reason", r["reason"])]
            household_id = _parse_uuid(inputs.get("household_id"), "household_id")
            r = await balance_sheet.prepare_item(self.session, household_id, firm_id=self.firm_id, **self._balance_args(inputs))
            now = await balance_sheet.for_household(self.session, household_id, firm_id=self.firm_id)
            old = float(r["replacing"].amount) if r["replacing"] else 0.0
            change = 0.0 if r["not_converted"] or r["side"] == "expense" else (r["amount"] - old) * (-1 if r["side"] == "liability" else 1)
            return [("Client", r["household"].name), ("Type", text(r["kind"])), ("Name", r["name"]),
                    ("Whose", r["person"].full_name if r["person"] else "Joint"),
                    ("Amount", f"{r['currency']} {r['amount']:,.2f}" if r["not_converted"] else say(r["amount"])),
                    ("Replaces", say(old) if r["replacing"] else None), ("As at", firm_time.spoken(r["as_of"])),
                    ("Paid a year", say(r["annual_payment"]) if r["annual_payment"] else None),
                    ("Interest rate", f"{r['interest_rate']:.2%}" if r["interest_rate"] is not None else None),
                    ("Ends on", firm_time.spoken(r["ends_on"]) if r["ends_on"] else None), ("Document", r["source"]),
                    ("Counted", "Not added: not converted" if r["not_converted"] else None),
                    ("Net worth", None if r["side"] == "expense" or r["not_converted"]
                     else f"{say(now['net_worth'])} becomes {say(now['net_worth'] + change)}")]
        except balance_sheet.BalanceSheetError as exc:
            raise ExecutorError(str(exc))

    # ── Held away, line by line (B-198) ─────────────────────────────────────────────────
    async def read_held_away(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import held_away

        if inputs.get("household_id"):
            household_id = _parse_uuid(inputs["household_id"], "household_id")
            result = await held_away.for_household(self.session, household_id, firm_id=self.firm_id)
            if result is None:
                raise ExecutorError(f"Household {household_id} not found or access denied")
            s = result["summary"]
            result["message"] = (f"{result['household']}: {s['holdings']} holding(s) listed elsewhere, {s['measured']} measured on real prices, "
                                 f"{s['underperforming']} underperforming its reference, {s['overlaps']} also in the managed book. "
                                 "Estimates on price return only, for the adviser."
                                 + (f" {s['simulated']} come from a simulated feed." if s["simulated"] else ""))
            return result
        result = await held_away.for_firm(self.session, self.firm_id)
        s = result["summary"]
        result["message"] = (f"{s['households']} household(s) with holdings listed elsewhere: {s['underperforming']} underperforming "
                             f"their reference, {s['overlaps']} also in the managed book. Estimates, for the adviser."
                             + (f" {s['simulated']} holding(s) come from a simulated feed." if s["simulated"] else ""))
        return result

    def _held_away_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        uid = lambda k: _parse_uuid(inputs[k], k) if inputs.get(k) else None  # noqa: E731
        return {"institution": inputs.get("institution"), "instrument_name": inputs.get("instrument_name"), "value": inputs.get("value"),
                "value_on": self._review_day(inputs.get("value_on"), "value_on"), "source_document": inputs.get("source_document"),
                "currency": inputs.get("currency"), "person_id": uid("person_id"), "entity_id": uid("entity_id"),
                "account_label": inputs.get("account_label"), "symbol": inputs.get("symbol"), "isin": inputs.get("isin"),
                "asset_class": inputs.get("asset_class"), "quantity": inputs.get("quantity"), "replaces_id": uid("replaces_id")}

    async def _held_away_write(self, write) -> dict[str, Any]:
        from app.aurea_core import held_away
        from app.models.identity import User

        if self.role not in (UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.OPERATIONS):
            raise ExecutorError("Your role cannot change what a client holds elsewhere.")
        user = await self.session.get(User, self.user_id)
        try:
            return await write(held_away, user.email if user else "unknown")
        except held_away.HeldAwayError as exc:
            raise ExecutorError(str(exc))

    async def record_held_away_holding(self, inputs: dict[str, Any]) -> dict[str, Any]:
        household_id = _parse_uuid(inputs.get("household_id"), "household_id")
        args = self._held_away_args(inputs)
        result = await self._held_away_write(lambda h, by: h.record_holding(self.session, household_id, firm_id=self.firm_id, by=by, **args))
        result["message"] = f"Recorded {result['recorded']} for {result['household']}."
        return result

    async def end_held_away_holding(self, inputs: dict[str, Any]) -> dict[str, Any]:
        holding_id = _parse_uuid(inputs.get("holding_id"), "holding_id")
        result = await self._held_away_write(lambda h, by: h.end_holding(self.session, holding_id, firm_id=self.firm_id,
                                                                         reason=inputs.get("reason"), by=by))
        result["message"] = f"{result['ended_holding']} has ended for {result['household']}."
        return result

    async def _held_away_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What a held-away Confirm card names, refused for the reasons doing it would be refused."""
        from app.aurea_core import balance_sheet, firm_time, held_away, markets

        say = markets.money_for(await self._firm())
        try:
            if tool_key == "end_held_away_holding":
                r = await held_away.prepare_end(self.session, _parse_uuid(inputs.get("holding_id"), "holding_id"), firm_id=self.firm_id,
                                                reason=inputs.get("reason"))
                h = r["holding"]
                return [("Client", r["household"].name if r["household"] else None), ("Holding", h.instrument_name),
                        ("Institution", h.institution), ("Value", f"{h.currency} {float(h.value):,.2f}"), ("Reason", r["reason"])]
            household_id = _parse_uuid(inputs.get("household_id"), "household_id")
            r = await held_away.prepare_holding(self.session, household_id, firm_id=self.firm_id, **self._held_away_args(inputs))
            whose = r["person"].full_name if r["person"] else r["entity"].name if r["entity"] else "Joint"
            now = await balance_sheet.for_household(self.session, household_id, firm_id=self.firm_id)
            return [("Client", r["household"].name), ("Institution", r["institution"]), ("Account", r["account_label"]),
                    ("Holding", r["instrument_name"]), ("Symbol", r["symbol"]), ("ISIN", r["isin"]),
                    ("Quantity", f"{r['quantity']:,.4f}".rstrip("0").rstrip(".") if r["quantity"] is not None else None),
                    ("Value", f"{r['currency']} {r['value']:,.2f}" if r["not_converted"] else say(r["value"])),
                    ("Replaces", f"{r['replacing'].currency} {float(r['replacing'].value):,.2f}" if r["replacing"] else None),
                    ("As at", firm_time.spoken(r["value_on"])), ("Whose", whose), ("Asset class", r["asset_class"]),
                    ("Priced here", r["instrument"].symbol if r["instrument"] else "No: listed at its stated value"),
                    ("Document", r["source"]), ("Counted", "Not added: not converted" if r["not_converted"] else None),
                    ("Held away now", None if r["not_converted"] else say(now["assets"]["held_away"]) if now else None)]
        except held_away.HeldAwayError as exc:
            raise ExecutorError(str(exc))

    async def read_product_shelf(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import shelf

        result = await shelf.for_firm(self.session, self.firm_id)
        s = result["summary"]
        result["message"] = (f"{s['approved']} approved, {s['watch']} under watch, {s['closed']} closed and {s['not_reviewed']} with no decision here. "
                             f"Approved products only is {'on' if result['approved_products_only'] else 'off'}.")
        return result

    def _decision_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        expense = inputs.get("expense_ratio_pct")
        try:
            expense = float(expense) / 100 if expense not in (None, "") else None
        except (TypeError, ValueError):
            raise ExecutorError("expense_ratio_pct must be a number.")
        return {"symbol": inputs.get("symbol"), "status": inputs.get("status"), "rationale": inputs.get("rationale"), "document": inputs.get("document"),
                "next_review_on": self._exit_day(inputs.get("next_review_on"), "next_review_on"), "minimum_class": inputs.get("minimum_class") or None,
                "family": inputs.get("family"), "share_class": inputs.get("share_class"), "expense_ratio": expense, "is_diversified": inputs.get("diversified"),
                "category": inputs.get("category") or None}

    def _investor_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"investor_class": inputs.get("investor_class"), "as_of": self._exit_day(inputs.get("as_of"), "as_of"), "document": inputs.get("document"),
                "expires_on": self._exit_day(inputs.get("expires_on"), "expires_on")}

    @staticmethod
    def _switch(inputs: dict[str, Any]) -> bool:
        return str(inputs.get("on")).strip().lower() in ("true", "1", "yes", "on")

    async def _shelf_user(self) -> str:
        from app.models.identity import User

        user = await self.session.get(User, self.user_id)
        return user.email if user else "unknown"

    async def record_product_decision(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import shelf

        try:
            row = await shelf.record_decision(self.session, self.firm_id, by=await self._shelf_user(), role=str(self.role), **self._decision_args(inputs))
            result = await shelf.for_firm(self.session, self.firm_id)
        except shelf.ShelfError as exc:
            raise ExecutorError(str(exc))
        result["message"] = f"Recorded {inputs.get('symbol')} as {row.status}."
        return result

    async def record_product_tier(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import product_tiers, shelf

        try:
            row = await product_tiers.record_tier(self.session, self.firm_id, by=await self._shelf_user(), role=str(self.role), **self._tier_args(inputs))
            result = await shelf.for_firm(self.session, self.firm_id)
        except product_tiers.TierError as exc:
            raise ExecutorError(str(exc))
        result["message"] = f"Recorded {inputs.get('symbol')} as {product_tiers.label(row.tier)}." + (
            " It is not offered until compliance signs the tier off." if product_tiers.needs_signoff(row.tier) else "")
        return result

    async def sign_off_product_tier(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import product_tiers, shelf

        try:
            row = await product_tiers.record_signoff(self.session, self.firm_id, by=await self._shelf_user(), role=str(self.role),
                                                     symbol=inputs.get("symbol"), reason=inputs.get("reason"))
            result = await shelf.for_firm(self.session, self.firm_id)
        except product_tiers.TierError as exc:
            raise ExecutorError(str(exc))
        result["message"] = f"Signed off {inputs.get('symbol')} as {product_tiers.label(row.tier)}."
        return result

    @staticmethod
    def _tier_args(inputs: dict[str, Any]) -> dict[str, Any]:
        return {"symbol": inputs.get("symbol"), "tier": inputs.get("tier"), "reason": inputs.get("reason"), "document": inputs.get("document")}

    async def record_investor_status(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import shelf

        person_id = _parse_uuid(inputs.get("person_id") or "", "person_id")
        try:
            row = await shelf.record_certification(self.session, person_id, firm_id=self.firm_id, by=await self._shelf_user(), **self._investor_args(inputs))
        except shelf.ShelfError as exc:
            raise ExecutorError(str(exc))
        return {"person_id": str(person_id), "investor_class": row.investor_class, "as_of": row.as_of.isoformat(),
                "expires_on": row.expires_on.isoformat() if row.expires_on else None, "message": f"Recorded as {row.investor_class.replace('_', ' ')}."}

    async def set_approved_products_only(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import shelf

        try:
            result = await shelf.set_enforcement(self.session, self.firm_id, on=self._switch(inputs), by=await self._shelf_user())
        except shelf.ShelfError as exc:
            raise ExecutorError(str(exc))
        result["message"] = f"Approved products only is {'on' if result['approved_products_only'] else 'off'}."
        return result

    # ── A new product, who it is for, and who it was offered to (B-226 to B-231) ──────────────────

    def _target_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"symbol": inputs.get("symbol"), "document": inputs.get("document"), "objectives": inputs.get("objectives"),
                "risk_profiles": inputs.get("risk_profiles"), "min_capacity": inputs.get("min_capacity"),
                "min_horizon_years": inputs.get("min_horizon_years"), "min_investment": inputs.get("min_investment"),
                "complexity": inputs.get("complexity"), "liquidity": inputs.get("liquidity"), "lock_years": inputs.get("lock_years"),
                "markets_for": inputs.get("markets"), "mandate_types": inputs.get("mandate_types"),
                "negative_market": inputs.get("negative_market"), "distribution": inputs.get("distribution"),
                "conflict": inputs.get("conflict"), "disclosure": inputs.get("disclosure"),
                "as_of": self._exit_day(inputs.get("as_of"), "as_of")}

    def _product_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {k: inputs.get(k) for k in ("symbol", "name", "asset_class", "currency", "market_symbol")}

    async def _target_view(self, inst) -> dict[str, Any]:
        from app.aurea_core import product_distribution as pd

        state = await pd.offerable(self.session, await self._firm(), inst)
        signed = state["signoff"]
        return {"symbol": inst.symbol, "product": inst.name, "asset_class": str(inst.asset_class),
                "target_market": pd.tm_view(state["target_market"]), "offerable": state["offerable"], "why_not": state["why_not"],
                "shelf_status": state["decision"].status if state["decision"] else None,
                "signoff": {"by": signed.decided_by, "on": signed.decided_on.isoformat(), "reason": signed.reason} if signed else None}

    async def add_product(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import product_distribution as pd

        try:
            inst = await pd.add_product(self.session, self.firm_id, by=await self._shelf_user(), **self._product_args(inputs))
        except pd.DistributionError as exc:
            raise ExecutorError(str(exc))
        view = await self._target_view(inst)
        view["message"] = (f"Added {inst.symbol}. It is offered to nobody until its shelf decision and target market are "
                           "recorded, and nothing values it until it has a real price.")
        return view

    async def record_target_market(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import product_distribution as pd

        try:
            row = await pd.record_target_market(self.session, self.firm_id, by=await self._shelf_user(), role=str(self.role),
                                                **self._target_args(inputs))
        except pd.DistributionError as exc:
            raise ExecutorError(str(exc))
        view = await self._target_view(await self.session.get(Instrument, row.instrument_id))
        view["message"] = (f"Recorded version {row.version} of {view['symbol']}'s target market. "
                           + ("It may be offered now." if view["offerable"] else f"It is not offered yet: {view['why_not']}."))
        return view

    async def approve_distribution(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import product_distribution as pd

        try:
            await pd.record_signoff(self.session, self.firm_id, by=await self._shelf_user(), role=str(self.role),
                                    symbol=inputs.get("symbol"), reason=inputs.get("reason"))
            inst = await pd.instrument(self.session, self.firm_id, inputs.get("symbol"))
        except pd.DistributionError as exc:
            raise ExecutorError(str(exc))
        view = await self._target_view(inst)
        view["message"] = f"Signed off. {inst.symbol} " + ("may be offered now." if view["offerable"] else f"is still not offered: {view['why_not']}.")
        return view

    async def read_target_market(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import product_distribution as pd

        try:
            inst = await pd.instrument(self.session, self.firm_id, inputs.get("symbol"))
        except pd.DistributionError as exc:
            raise ExecutorError(str(exc))
        view = await self._target_view(inst)
        tm = view["target_market"]
        view["message"] = (f"{inst.symbol} has no target market on file." if tm is None else
                           f"{inst.symbol}: target market version {tm['version']}, from {tm['document']}. "
                           + ("It may be offered." if view["offerable"] else f"It is not offered: {view['why_not']}."))
        return view

    async def read_product_fit(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """One product against a book. An adviser reads their own clients; a household_id reads one client."""
        from app.aurea_core import product_distribution as pd, product_fit, tasks

        try:
            inst = await pd.instrument(self.session, self.firm_id, inputs.get("symbol"))
        except pd.DistributionError as exc:
            raise ExecutorError(str(exc))
        firm = await self._firm()
        adviser_id, household_ids, scope = None, None, "the firm"
        if inputs.get("household_id"):
            household = await self._own_household(inputs["household_id"])
            household_ids, scope = {household.id}, household.name
        elif inputs.get("adviser_name"):
            try:
                adviser = await tasks.staff_named(self.session, self.firm_id, str(inputs["adviser_name"]))
            except tasks.TaskError as exc:
                raise ExecutorError(str(exc))
            adviser_id, scope = adviser.id, f"{adviser.full_name}'s clients"
        elif UserRole(self.role) == UserRole.ADVISER:
            adviser_id, scope = self.user_id, "your clients"
        result = await product_fit.for_book(self.session, firm, inst, adviser_id=adviser_id, household_ids=household_ids)
        counts = result["counts"]
        # Monitoring is never told: only compliance learns how many were left off for it.
        if UserRole(self.role) != UserRole.COMPLIANCE:
            result.pop("withheld", None)
            counts.pop("withheld", None)
        shown = {k: len(result[k]) for k in ("fits", "needs_fact", "not_for")}
        for k in ("fits", "needs_fact", "not_for"):
            result[k] = result[k][:25]
        result["scope"] = scope
        if result["target_market"] is None:
            result["message"] = f"{inst.symbol} has no target market on file, so nobody can be read against it."
        else:
            result["message"] = (f"{inst.symbol} against {scope}: {shown['fits']} fit, {shown['needs_fact']} need a fact first, "
                                 f"{shown['not_for']} it is not for. "
                                 + ("" if result["offerable"] else f"It is not offered yet: {result['why_not']}."))
        return result

    async def read_distribution(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import product_distribution as pd

        if inputs.get("household_id"):
            household = await self._own_household(inputs["household_id"])
            rows = list((await pd.latest_pitches(self.session, self.firm_id, household_id=household.id)).values())
            views = await pd.pitch_views(self.session, self.firm_id, rows)
            return {"household": household.name, "household_id": str(household.id), "pitches": views,
                    "message": f"{household.name}: {sum(1 for v in views if v['open'])} product(s) being offered, {len(views)} on record."}
        try:
            inst = await pd.instrument(self.session, self.firm_id, inputs.get("symbol"))
        except pd.DistributionError as exc:
            raise ExecutorError(str(exc))
        result = await pd.report(self.session, await self._firm(), inst, role=self.role)
        result["pitches"] = result["pitches"][:40]
        outside = len(result["bought_outside_target_market"])
        result["message"] = (f"{inst.symbol}: offered to {result['offered']}, bought by {result['bought']}, "
                             f"{outside} of them outside its target market as assessed today.")
        return result

    async def record_pitch_outcome(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import product_distribution as pd

        household = await self._own_household(inputs.get("household_id") or "")
        try:
            row = await pd.record_outcome(self.session, self.firm_id, by=await self._shelf_user(), household_id=household.id,
                                          symbol=inputs.get("symbol"), outcome=inputs.get("outcome"), reason=inputs.get("reason"))
        except pd.DistributionError as exc:
            raise ExecutorError(str(exc))
        result = await self.read_distribution({"household_id": str(household.id)})
        result["message"] = f"Recorded {row.status.replace('_', ' ')} for {household.name}."
        return result

    async def _distribution_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, markets, product_distribution as pd

        say = markets.money_for(await self._firm())

        def listed(values) -> str | None:
            return ", ".join(str(v).replace("_", " ") for v in values) if values else None

        try:
            if tool_key == "add_product":
                r = await pd.prepare_product(self.session, self.firm_id, **self._product_args(inputs))
                return [("Product", f"{r['symbol']} · {r['name']}"), ("Asset class", r["asset_class"].replace("_", " ")),
                        ("Currency", r["currency"]), ("Offered", "To nobody until its shelf decision and target market are recorded")]
            if tool_key == "record_target_market":
                r = await pd.prepare_target_market(self.session, self.firm_id, **self._target_args(inputs))
                inst = r["instrument"]
                kind = "complex" if r["complexity"] == "complex" else None
                return [("Product", f"{inst.symbol} · {inst.name}"),
                        ("Version", f"{r['version']}, replacing {r['was'].version}" if r["was"] else "1"),
                        ("Objectives", listed(r["objectives"])), ("Risk profiles", listed(r["risk_profiles"])),
                        ("Capacity for loss", f"{r['min_capacity']} or more" if r["min_capacity"] else None),
                        ("Horizon", f"{r['min_horizon_years']} years or more" if r["min_horizon_years"] else None),
                        ("Minimum", say(r["min_investment"]) if r["min_investment"] is not None else None),
                        ("Complexity", r["complexity"]),
                        ("Liquidity", f"locked {r['lock_years']} years" if r["liquidity"] == "locked" else r["liquidity"]),
                        ("Markets", listed(r["markets"]) or "Every market the firm serves"),
                        ("Mandate types", listed(r["mandate_types"]) or "Any"),
                        ("Not for", listed(r["negative_market"])), ("Distribution", r["distribution"].replace("_", " ")),
                        ("Conflict", r["conflict"].replace("_", " ")), ("Disclosure", r["disclosure"]), ("Document", r["document"]),
                        ("As at", firm_time.spoken(r["as_of"])),
                        ("Sign-off", "Compliance signs it off before it is offered" if kind or r["conflict"] != "none" else None)]
            if tool_key == "approve_distribution":
                r = await pd.prepare_signoff(self.session, self.firm_id, symbol=inputs.get("symbol"), reason=inputs.get("reason"),
                                             by=await self._shelf_user())
                tm = r["target_market"]
                from app.aurea_core import product_approval

                memo = await product_approval.reading(self.session, await self._firm(), r["instrument"])
                return [("Product", f"{r['instrument'].symbol} · {r['instrument'].name}"), ("Target market", f"Version {tm.version}, {tm.document}"),
                        ("Approval memo", f"{memo['status'].capitalize()}: {memo['recorded']} of {memo['total']} parts recorded, the rest not assessed"),
                        ("Complexity", tm.complexity), ("Conflict", tm.conflict.replace("_", " ")), ("Recorded by", tm.recorded_by),
                        ("Reason", r["reason"]), ("Effect", "Advisers' lists may offer it to clients in its target market")]
            r = await pd.prepare_outcome(self.session, self.firm_id, household_id=(await self._own_household(inputs.get("household_id") or "")).id,
                                         symbol=inputs.get("symbol"), outcome=inputs.get("outcome"), reason=inputs.get("reason"))
            effect = {"declined": f"Not offered again for {pd.DECLINED_QUIET_DAYS} days unless something on file changes",
                      "bought": "Recorded only: the purchase goes through the rebalancer or a direct order",
                      "not_suitable": "The offer closes, with this reason kept"}.get(r["outcome"])
            return [("Client", r["household"].name), ("Product", f"{r['instrument'].symbol} · {r['instrument'].name}"),
                    ("Was", r["was"].status.replace("_", " ")), ("Outcome", r["outcome"].replace("_", " ")), ("Reason", r["reason"]),
                    ("Effect", effect)]
        except pd.DistributionError as exc:
            raise ExecutorError(str(exc))

    async def _shelf_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, markets, shelf

        say = markets.money_for(await self._firm())
        try:
            if tool_key == "record_product_decision":
                r = await shelf.prepare_decision(self.session, self.firm_id, **self._decision_args(inputs))
                inst, was = r["instrument"], r["was"]
                effect = {"closed": "No new purchases, for anyone", "watch": "Purchases go ahead, and are named", "approved": "May be bought"}[r["status"]]
                return [("Product", f"{inst.symbol} · {inst.name}"), ("Status", f"{was.status.capitalize()} becomes {r['status'].capitalize()}" if was else r["status"].capitalize()),
                        ("Effect", effect), ("Held", f"{r['holdings']} holding(s), {say(r['value_held'])}" if r["holdings"] else None),
                        ("Investors", r["minimum"].replace("_", " ").capitalize() + " only" if r["minimum"] else None),
                        ("Share class", " · ".join(x for x in (r["family"], r["share_class"]) if x) or None),
                        ("Expense ratio", f"{r['expense']:.2%}" if r["expense"] is not None else None),
                        ("Position limits", "Not read against this fund" if r["diversified"] else None),
                        ("Ticket-size category", r["category"].replace("_", " ").upper() if r["category"] else None),
                        ("Reason", r["rationale"]), ("Document", r["document"]),
                        ("Next review", firm_time.spoken(r["next"]) if r["next"] else None)]
            if tool_key in ("record_product_tier", "sign_off_product_tier"):
                from app.aurea_core import product_tiers

                try:
                    if tool_key == "record_product_tier":
                        r = await product_tiers.prepare_tier(self.session, self.firm_id, **self._tier_args(inputs))
                        return [("Product", f"{r['instrument'].symbol} · {r['instrument'].name}"),
                                ("Tier", f"{r['was']['label']} becomes {product_tiers.label(r['tier'])}"),
                                ("Effect", "Not offered until compliance signs the tier off" if r["needs_signoff"] else "A label the shelf's controls read; nothing else changes"),
                                ("Reason", r["reason"]), ("Document", r["document"])]
                    r = await product_tiers.prepare_signoff(self.session, self.firm_id, symbol=inputs.get("symbol"), reason=inputs.get("reason"),
                                                            by=await self._shelf_user())
                except product_tiers.TierError as exc:
                    raise ExecutorError(str(exc))
                return [("Product", f"{r['instrument'].symbol} · {r['instrument'].name}"), ("Tier", r["now"]["label"]),
                        ("Recorded by", r["now"]["recorded_by"]), ("Paper", r["now"]["document"]), ("Reason", r["reason"]),
                        ("Effect", "It may be offered to clients in its target market")]
            if tool_key == "record_investor_status":
                r = await shelf.prepare_certification(self.session, _parse_uuid(inputs.get("person_id") or "", "person_id"), firm_id=self.firm_id, **self._investor_args(inputs))
                return [("Person", r["person"].full_name), ("Class", r["investor_class"].replace("_", " ").capitalize()),
                        ("Replaces", r["was"].investor_class.replace("_", " ") if r["was"] else "Nothing on file"), ("As at", firm_time.spoken(r["day"])),
                        ("Runs out", firm_time.spoken(r["expires"]) if r["expires"] else None), ("Document", r["document"])]
            r = await shelf.prepare_enforcement(self.session, self.firm_id, on=self._switch(inputs))
            return [("Approved products only", "Off becomes on" if r["on"] else "On becomes off"), ("On the shelf", str(r["approved"])),
                    ("Held with no decision", ", ".join(r["unreviewed_held"][:12]) or "None"),
                    ("Their value", say(r["value_unreviewed"]) if r["unreviewed_held"] else None),
                    ("Effect", "Those stay and may be sold, and cannot be added to" if r["on"] else "A product with no decision may be bought")]
        except shelf.ShelfError as exc:
            raise ExecutorError(str(exc))

    async def read_equity_comp(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import equity_comp, markets

        say = markets.money_for(await self._firm())
        if inputs.get("household_id"):
            household_id = _parse_uuid(inputs["household_id"], "household_id")
            result = await equity_comp.for_household(self.session, household_id, firm_id=self.firm_id)
            if result is None:
                raise ExecutorError(f"Household {household_id} not found or access denied")
            result["message"] = (f"{result['household']}: {len(result['grants'])} grant(s), {say(result['value_vested'])} vested and "
                                 f"{say(result['value_unvested'])} unvested, {sum(1 for e in result['exposures'] if e['concentrated'])} concentrated position(s).")
            return result
        result = await equity_comp.for_firm(self.session, self.firm_id)
        s = result["summary"]
        result["message"] = f"{s['with_grants']} household(s) with grants on file, {s['concentrated']} concentrated position(s), {s['no_plan']} with no plan."
        return result

    def _grant_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"kind": inputs.get("kind"), "employer": inputs.get("employer"), "units": inputs.get("units"), "grant_date": self._exit_day(inputs.get("grant_date"), "grant_date"),
                "source_document": inputs.get("source_document"), "symbol": inputs.get("symbol"), "strike": inputs.get("strike"), "vesting": inputs.get("vesting"),
                "expires_on": self._exit_day(inputs.get("expires_on"), "expires_on")}

    def _plan_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        target = inputs.get("target_weight_pct")
        try:
            target = float(target) / 100
        except (TypeError, ValueError):
            raise ExecutorError("target_weight_pct must be a number.")
        return {"symbol": inputs.get("symbol"), "method": inputs.get("method"), "target_weight": target, "target_date": self._exit_day(inputs.get("target_date"), "target_date"),
                "rationale": inputs.get("rationale"), "source_document": inputs.get("source_document")}

    async def _equity_write(self, write) -> dict[str, Any]:
        from app.aurea_core import equity_comp

        try:
            row = await write(equity_comp, await self._shelf_user())
        except equity_comp.EquityCompError as exc:
            raise ExecutorError(str(exc))
        return await equity_comp.for_household(self.session, row.household_id, firm_id=self.firm_id)

    async def record_equity_grant(self, inputs: dict[str, Any]) -> dict[str, Any]:
        person_id = _parse_uuid(inputs.get("person_id") or "", "person_id")
        args = self._grant_args(inputs)
        result = await self._equity_write(lambda e, by: e.record_grant(self.session, person_id, firm_id=self.firm_id, by=by, **args))
        result["message"] = f"Recorded. {result['household']} has {len(result['grants'])} grant(s) on file, and a review task is open."
        return result

    async def end_equity_grant(self, inputs: dict[str, Any]) -> dict[str, Any]:
        grant_id = _parse_uuid(inputs.get("grant_id") or "", "grant_id")
        result = await self._equity_write(lambda e, by: e.end_grant(self.session, grant_id, firm_id=self.firm_id, by=by, reason=inputs.get("reason")))
        result["message"] = f"Ended. {result['household']} has {len(result['grants'])} grant(s) on file."
        return result

    async def record_concentration_plan(self, inputs: dict[str, Any]) -> dict[str, Any]:
        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        args = self._plan_args(inputs)
        result = await self._equity_write(lambda e, by: e.record_plan(self.session, household_id, firm_id=self.firm_id, by=by, **args))
        result["message"] = f"The plan for {args['symbol']} is on file. No order has been placed."
        return result

    async def _equity_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import equity_comp, firm_time, markets

        say = markets.money_for(await self._firm())
        try:
            if tool_key == "record_equity_grant":
                r = await equity_comp.prepare_grant(self.session, _parse_uuid(inputs.get("person_id") or "", "person_id"), firm_id=self.firm_id, **self._grant_args(inputs))
                vests = r["vesting"]
                return [("Person", r["person"].full_name), ("Grant", f"{r['kind'].upper()} · {r['employer']}"), ("Symbol", r["symbol"]), ("Units", f"{r['units']:,.0f}"),
                        ("Strike", say(r["strike"]) if r["strike"] else None), ("Granted", firm_time.spoken(r["grant_date"])),
                        ("Vesting", f"{len(vests)} dates, {vests[0]['on']} to {vests[-1]['on']}" if vests else "No schedule given, so all counts as vested"),
                        ("Expires", firm_time.spoken(r["expires_on"]) if r["expires_on"] else None), ("Document", r["document"])]
            if tool_key == "end_equity_grant":
                r = await equity_comp.prepare_end(self.session, _parse_uuid(inputs.get("grant_id") or "", "grant_id"), firm_id=self.firm_id, reason=inputs.get("reason"))
                g = r["grant"]
                return [("Person", r["person"].full_name if r["person"] else None), ("Grant", f"{g.kind.upper()} · {g.employer}"), ("Units", f"{float(g.units):,.0f}"), ("Reason", r["reason"])]
            r = await equity_comp.prepare_plan(self.session, _parse_uuid(inputs.get("household_id") or "", "household_id"), firm_id=self.firm_id, **self._plan_args(inputs))
            now = r["now"]
            return [("Client", r["household"].name), ("Position", r["symbol"]), ("Now", f"{now['weight']:.1%} of the book" if now else "Not above the line"),
                    ("Method", r["method"].replace("_", " ")), ("Down to", f"{r['target']:.1%}"), ("By", firm_time.spoken(r["day"])), ("Why", r["rationale"]),
                    ("Agreed in", r["document"]), ("Orders", "None placed")]
        except equity_comp.EquityCompError as exc:
            raise ExecutorError(str(exc))

    async def read_financial_plan(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import financial_plan, markets

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        result = await financial_plan.for_household(self.session, household_id, firm_id=self.firm_id)
        if result is None:
            raise ExecutorError(f"Household {household_id} not found or access denied")
        say = markets.money_for(await self._firm())
        r = result["retirement"]
        as_are = "the withdrawal rates and the 4% rule" if r and r.get("rule_of_thumb_rate") is not None else "the withdrawal rates"
        result["message"] = (f"{result['household']}: {r['success_probability']:.0%} probability of success, sustainable income {say(r['sustainable_income'])} a year "
                             f"in today's money, as are {as_are}. {self._plan_to_words(r)} {self._returns_words(result['assumptions_source'])} "
                             "These are estimates from what is on file." if r else f"{result['household']}: no retirement projection.")
        result["message"] += " " + self._inputs_words(result.get("inputs")) + " " + self._funded_words(result, say)
        return result

    @staticmethod
    def _funded_words(result: dict, say) -> str:
        """How well funded the needs are and how bad a failure is, beside the likelihood (B-177)."""
        f, r, said = result.get("funded") or {}, result.get("retirement") or {}, []
        if f.get("ratio") is not None:
            rate = f"{f['discount_rate']:.2%}" + (" (the firm's rate)" if f["discount_whose"] == "firm" else " (the cash return in the assumption set)")
            held = f.get("stack_assets") is not None     # India's retirement stack, a named input (B-395)
            counted = (f"the managed book of {say(f['assets'])} and {say(f['stack_assets'])} in retirement accounts held elsewhere" if held
                       else f"the managed book of {say(f['assets'])}")
            left_out = "contributions, future earnings and other money held elsewhere" if held else "contributions, future earnings and money held elsewhere"
            said.append(f"Funded ratio {f['ratio']:.2f}: {counted} over needs worth {say(f['pv_needs'])} today, "
                        f"discounted at {rate}; {left_out} are not counted"
                        + ("; goal tiers are not on file, so every goal counts." if f["tiers"] == "not_on_file" else "."))
            if held and f.get("ratio_without_stack") is not None:
                said.append(f"On the managed book alone it is {f['ratio_without_stack']:.2f}.")
        if r.get("stack"):
            s = r["stack"]
            said.append(f"The likelihood counts the retirement accounts and pensions on file: without them it is "
                        f"{s['without']['success_probability']:.0%}.")
        if r.get("band") == "above":
            said.append(f"Retirement success is above the firm's band ({r['success_ceiling']:.0%}): possibly over-saving.")
        if r.get("failed_shortfall_today"):
            said.append(f"On the paths that fail, and on those only, the money runs out at a median age of "
                        f"{r['median_depletion_age']}, leaving {say(r['failed_shortfall_today'])} in today's money unpaid.")
        return " ".join(said)

    @staticmethod
    def _inputs_words(inputs: dict | None) -> str:
        """How old the plan's inputs are, and how many facts it reads are not on file (B-182)."""
        if not inputs:
            return ""
        line = f"{inputs['line_days']} days" + (" (the default line; the firm has set none)" if inputs["line_assumed"] else "")
        oldest = inputs.get("oldest")
        said = [f"Oldest input dated {oldest['as_of']}." if oldest else "No dated input on file.",
                f"{inputs['older_than_line']} input(s) older than {line}; {inputs['undated']} undated."]
        c = inputs["completeness"]
        if c["read"]:
            said.append(f"{c['on_file']} of {c['read']} facts the plan reads are on file"
                        + (f"; not on file: {', '.join(m['fact'] + (' (' + (m.get('person') or m.get('goal')) + ')' if m.get('person') or m.get('goal') else '') for m in inputs['missing'])}." if inputs["missing"] else "."))
        return " ".join(said)

    def _stream_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        share = inputs.get("joint_survivor_share_pct")
        try:
            share = float(share) / 100 if share not in (None, "") else None
        except (TypeError, ValueError):
            raise ExecutorError("joint_survivor_share_pct must be a number.")
        return {"kind": inputs.get("kind"), "name": inputs.get("name"), "annual_amount": inputs.get("annual_amount"), "start_age": inputs.get("start_age"),
                "source_document": inputs.get("source_document"), "inflation_linked": self._said_linked(inputs.get("inflation_linked")), "lump_sum": inputs.get("lump_sum"),
                "joint_annual": inputs.get("joint_annual"), "joint_survivor_share": share, "end_age": inputs.get("end_age")}

    @staticmethod
    def _said_linked(value: Any) -> bool | None:
        """Whether the person said the stream rises with inflation; None when they did not, so the kind's default
        applies (B-212)."""
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if isinstance(value, bool):
            return value
        said = str(value).strip().lower()
        if said in ("true", "yes", "y", "1"):
            return True
        if said in ("false", "no", "n", "0"):
            return False
        raise ExecutorError("inflation_linked must be true or false.")

    def _education_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {k: inputs.get(k) for k in ("student", "start_year", "years", "annual_cost", "cost_source")}

    async def _plan_write(self, write) -> dict[str, Any]:
        from app.aurea_core import financial_plan

        try:
            row = await write(financial_plan, await self._shelf_user())
        except financial_plan.PlanError as exc:
            raise ExecutorError(str(exc))
        return await financial_plan.for_household(self.session, row.household_id, firm_id=self.firm_id)

    async def record_income_stream(self, inputs: dict[str, Any]) -> dict[str, Any]:
        person_id = _parse_uuid(inputs.get("person_id") or "", "person_id")
        args = self._stream_args(inputs)
        result = await self._plan_write(lambda e, by: e.record_stream(self.session, person_id, firm_id=self.firm_id, by=by, **args))
        result["message"] = f"Recorded. {result['household']} has {len(result['streams'])} income stream(s) on file."
        return result

    async def end_income_stream(self, inputs: dict[str, Any]) -> dict[str, Any]:
        stream_id = _parse_uuid(inputs.get("stream_id") or "", "stream_id")
        result = await self._plan_write(lambda e, by: e.end_stream(self.session, stream_id, firm_id=self.firm_id, by=by, reason=inputs.get("reason")))
        result["message"] = f"Ended. {result['household']} has {len(result['streams'])} income stream(s) on file."
        return result

    async def record_education_goal(self, inputs: dict[str, Any]) -> dict[str, Any]:
        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        args = self._education_args(inputs)
        result = await self._plan_write(lambda e, by: e.record_education(self.session, household_id, firm_id=self.firm_id, by=by, **args))
        result["message"] = f"Recorded for {args['student']}."
        return result

    async def _plan_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import financial_plan, markets

        say = markets.money_for(await self._firm())
        try:
            if tool_key == "record_income_stream":
                r = await financial_plan.prepare_stream(self.session, _parse_uuid(inputs.get("person_id") or "", "person_id"), firm_id=self.firm_id, **self._stream_args(inputs))
                social = r["kind"] == "social_security"
                return [("Person", r["person"].full_name), ("Income", f"{r['kind'].replace('_', ' ').capitalize()} · {r['name']}"),
                        ("At full retirement age" if social else "A year", say(r["amount"])), ("Claiming at" if social else "From age", str(r["age"])), ("Until age", str(r["end_age"]) if r["end_age"] else None),
                        ("Rises with inflation", ("Yes" if r["inflation_linked"] else "No")
                         + (f" · the default for {r['kind'].replace('_', ' ')}" if r["inflation_linked_basis"] == "default_for_kind" else "")),
                        ("Lump sum", say(r["lump_sum"]) if r["lump_sum"] else None),
                        ("Joint-life", say(r["joint_annual"]) if r["joint_annual"] else None), ("Survivor keeps", f"{r['survivor_share']:.0%}" if r["survivor_share"] else None),
                        ("Document", r["document"])]
            if tool_key == "end_income_stream":
                r = await financial_plan.prepare_end(self.session, _parse_uuid(inputs.get("stream_id") or "", "stream_id"), firm_id=self.firm_id, reason=inputs.get("reason"))
                g = r["stream"]
                return [("Person", r["person"].full_name if r["person"] else None), ("Income", g.name), ("A year", say(float(g.annual_amount))), ("Reason", r["reason"])]
            r = await financial_plan.prepare_education(self.session, _parse_uuid(inputs.get("household_id") or "", "household_id"), firm_id=self.firm_id, **self._education_args(inputs))
            return [("Client", r["household"].name), ("For", r["student"]), ("Starts", str(r["start_year"])), ("Years", str(r["years"])), ("A year, today", say(r["annual_cost"])), ("Source", r["source"])]
        except financial_plan.PlanError as exc:
            raise ExecutorError(str(exc))

    async def read_client_file(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import client_file

        if inputs.get("household_id"):
            household_id = _parse_uuid(inputs["household_id"], "household_id")
            result = await client_file.for_household(self.session, household_id, firm_id=self.firm_id)
            if result is None:
                raise ExecutorError(f"Household {household_id} not found or access denied")
            g = result["estate_gaps"]
            result["message"] = (f"{result['household']}: {len(result['events'])} life event(s), {len(result['designation_issues'])} designation issue(s), "
                                 f"{g['may_be_unfunded']} trust(s) that may be unfunded, {len(g['titling_fixes'])} titling fix(es)"
                                 f"{', and a minor with no will on file' if g['guardianship'] and g['guardianship']['no_will_on_file'] else ''}. Not on file does not mean none exists.")
            return result
        result = await client_file.for_firm(self.session, self.firm_id)
        s = result["summary"]
        result["message"] = f"{s['with_no_trusted_contact']} of {s['households']} household(s) have someone with no trusted contact on file, and {s['documents_out_of_date']} estate document(s) are out of date."
        return result

    def _contact_file_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {k: inputs.get(k) for k in ("name", "relationship", "source_document", "phone", "email")}

    def _estate_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"kind": inputs.get("kind"), "signed_on": self._exit_day(inputs.get("signed_on"), "signed_on"), "source_document": inputs.get("source_document"), "held_by": inputs.get("held_by"),
                "named_heirs": inputs.get("named_heirs")}

    def _event_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"kind": inputs.get("kind"), "happened_on": self._exit_day(inputs.get("happened_on"), "happened_on"), "source_document": inputs.get("source_document"),
                "person_id": _parse_uuid(inputs["person_id"], "person_id") if inputs.get("person_id") else None, "other_party": inputs.get("other_party"), "note": inputs.get("note")}

    async def _file_write(self, write, household_of) -> dict[str, Any]:
        from app.aurea_core import client_file

        try:
            row = await write(client_file, await self._shelf_user())
        except client_file.ClientFileError as exc:
            raise ExecutorError(str(exc))
        return await client_file.for_household(self.session, await household_of(row), firm_id=self.firm_id)

    async def _home_of(self, row) -> uuid.UUID:
        from app.models.graph import Person

        return (await self.session.get(Person, row.person_id)).household_id

    async def record_trusted_contact(self, inputs: dict[str, Any]) -> dict[str, Any]:
        person_id = _parse_uuid(inputs.get("person_id") or "", "person_id")
        args = self._contact_file_args(inputs)
        result = await self._file_write(lambda e, by: e.record_contact(self.session, person_id, firm_id=self.firm_id, by=by, **args), self._home_of)
        result["message"] = f"Recorded {args['name']} as a trusted contact. They hold no authority to act."
        return result

    async def record_estate_document(self, inputs: dict[str, Any]) -> dict[str, Any]:
        person_id = _parse_uuid(inputs.get("person_id") or "", "person_id")
        args = self._estate_args(inputs)
        result = await self._file_write(lambda e, by: e.record_estate_document(self.session, person_id, firm_id=self.firm_id, by=by, **args), self._home_of)
        result["message"] = f"Recorded that a {str(args['kind']).replace('_', ' ')} exists."
        return result

    async def record_life_event(self, inputs: dict[str, Any]) -> dict[str, Any]:
        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        args = self._event_args(inputs)

        async def same(_row):
            return household_id

        result = await self._file_write(lambda e, by: e.record_event(self.session, household_id, firm_id=self.firm_id, by=by, by_user=self.user_id, **args), same)
        result["message"] = f"Recorded, and a review task is open. It touches: {', '.join(result['events'][0]['touches'])}."
        return result

    def _discovery_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        engaged = inputs.get("engaged")
        if engaged in (None, ""):
            engaged = None
        elif str(engaged).strip().lower() in ("true", "false"):
            engaged = str(engaged).strip().lower() == "true"
        else:
            raise ExecutorError("engaged must be true or false.")
        return {"kind": inputs.get("kind"), "met_on": self._exit_day(inputs.get("met_on"), "met_on"), "source_document": inputs.get("source_document"),
                "body": inputs.get("body"), "person_id": _parse_uuid(inputs["person_id"], "person_id") if inputs.get("person_id") else None, "engaged": engaged}

    async def record_discovery_note(self, inputs: dict[str, Any]) -> dict[str, Any]:
        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        args = self._discovery_args(inputs)

        async def same(_row):
            return household_id

        result = await self._file_write(lambda e, by: e.record_discovery(self.session, household_id, firm_id=self.firm_id, by=by, **args), same)
        d = result["discovery"]
        result["message"] = (f"Recorded a {args['kind'].replace('_', ' ')} note. It changes no figure."
                             + (f" Not engaged: {', '.join(d['not_engaged'])}." if d["not_engaged"] else ""))
        return result

    async def _file_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import client_file, firm_time

        try:
            if tool_key == "record_discovery_note":
                r = await client_file.prepare_discovery(self.session, _parse_uuid(inputs.get("household_id") or "", "household_id"), firm_id=self.firm_id,
                                                        **self._discovery_args(inputs))
                eng = None if r["engaged"] is None else "Engaged" if r["engaged"] else "Not engaged"
                return [("Client", r["household"].name), ("Note", r["kind"].replace("_", " ").capitalize()), ("About", r["person"].full_name if r["person"] else None),
                        ("Engagement", eng), ("Replaces", ("Engaged" if r["was"].engaged else "Not engaged") + " on " + firm_time.spoken(r["was"].met_on) if r["was"] else None),
                        ("Met", firm_time.spoken(r["day"])), ("Said", r["text"]), ("Then", "Added to the file; it changes no figure"), ("From", r["document"])]
            if tool_key == "record_trusted_contact":
                r = await client_file.prepare_contact(self.session, _parse_uuid(inputs.get("person_id") or "", "person_id"), firm_id=self.firm_id, **self._contact_file_args(inputs))
                return [("Client", r["person"].full_name), ("Contact", r["name"]), ("Relationship", r["relationship"]), ("Phone", r["phone"]), ("Email", r["email"]),
                        ("Replaces", r["was"].name if r["was"] else None), ("Authority", "None: they may be called, not instructed"), ("Document", r["document"])]
            if tool_key == "record_estate_document":
                r = await client_file.prepare_estate_document(self.session, _parse_uuid(inputs.get("person_id") or "", "person_id"), firm_id=self.firm_id, **self._estate_args(inputs))
                return [("Client", r["person"].full_name), ("Document", r["kind"].replace("_", " ").capitalize()), ("Signed", firm_time.spoken(r["signed_on"])), ("Held by", r["held_by"]),
                        ("Names as heirs", ", ".join(r["named"]) if r["named"] else None), ("Known from", r["document"])]
            r = await client_file.prepare_event(self.session, _parse_uuid(inputs.get("household_id") or "", "household_id"), firm_id=self.firm_id, **self._event_args(inputs))
            return [("Client", r["household"].name), ("Event", r["kind"].replace("_", " ").capitalize()), ("Who", r["person"].full_name if r["person"] else None), ("On", firm_time.spoken(r["day"])),
                    ("Other party", r["other"]), ("Note", r["note"]), ("Touches", ", ".join(t.replace("_", " ") for t in r["touches"])), ("Then", "A review task opens"), ("Document", r["document"])]
        except client_file.ClientFileError as exc:
            raise ExecutorError(str(exc))

    async def read_cash_movements(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import cash_movement, markets

        household_id = _parse_uuid(inputs["household_id"], "household_id") if inputs.get("household_id") else None
        result = await cash_movement.for_firm(self.session, self.firm_id, household_id=household_id)
        s = result["summary"]
        say = markets.money_for(await self._firm())
        result["message"] = f"{s['open']} open request(s) for {say(s['value_open'])}, {s['short']} short of cash, {s['standing']} standing instruction(s), {say(s['rmd_left'])} of RMDs left this year."
        return result

    async def _cash_write(self, write, message: str) -> dict[str, Any]:
        from app.aurea_core import cash_movement

        try:
            await write(cash_movement, await self._shelf_user())
        except cash_movement.CashMovementError as exc:
            raise ExecutorError(str(exc))
        result = await cash_movement.for_firm(self.session, self.firm_id)
        result["message"] = message
        return result

    def _request_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"kind": inputs.get("kind"), "amount": inputs.get("amount"), "payee": inputs.get("payee"), "reason": inputs.get("reason"), "third_party": str(inputs.get("third_party")).lower() == "true",
                "bank_link_id": _parse_uuid(inputs["bank_link_id"], "bank_link_id") if inputs.get("bank_link_id") else None}

    def _paid_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"paid_on": self._exit_day(inputs.get("paid_on"), "paid_on"), "source_document": inputs.get("source_document"), "callback_number": inputs.get("callback_number")}

    def _standing_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"payee": inputs.get("payee"), "amount": inputs.get("amount"), "frequency": inputs.get("frequency"), "first_due": self._exit_day(inputs.get("first_due"), "first_due"),
                "source_document": inputs.get("source_document"), "third_party": str(inputs.get("third_party")).lower() == "true",
                "bank_link_id": _parse_uuid(inputs["bank_link_id"], "bank_link_id") if inputs.get("bank_link_id") else None}

    def _phase_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"amount": inputs.get("amount"), "tranches": inputs.get("tranches"), "every_months": inputs.get("every_months"), "reason": inputs.get("reason"), "start_on": self._exit_day(inputs.get("start_on"), "start_on")}

    async def request_cash_movement(self, inputs: dict[str, Any]) -> dict[str, Any]:
        account_id = _parse_uuid(inputs.get("account_id") or "", "account_id")
        args = self._request_args(inputs)
        return await self._cash_write(lambda e, by: e.request(self.session, account_id, firm_id=self.firm_id, by=by, **args), "Requested. The cash is held back, and nothing has been paid.")

    async def record_cash_paid(self, inputs: dict[str, Any]) -> dict[str, Any]:
        request_id = _parse_uuid(inputs.get("request_id") or "", "request_id")
        args = self._paid_args(inputs)
        return await self._cash_write(lambda e, by: e.record_paid(self.session, request_id, firm_id=self.firm_id, by=by, **args), "Recorded as paid. The cash has come off the book.")

    async def cancel_cash_request(self, inputs: dict[str, Any]) -> dict[str, Any]:
        request_id = _parse_uuid(inputs.get("request_id") or "", "request_id")
        return await self._cash_write(lambda e, by: e.cancel(self.session, request_id, firm_id=self.firm_id, by=by, reason=inputs.get("reason")), "Cancelled. The cash is released.")

    async def record_standing_instruction(self, inputs: dict[str, Any]) -> dict[str, Any]:
        account_id = _parse_uuid(inputs.get("account_id") or "", "account_id")
        args = self._standing_args(inputs)
        return await self._cash_write(lambda e, by: e.record_standing(self.session, account_id, firm_id=self.firm_id, by=by, **args), "Recorded.")

    async def end_standing_instruction(self, inputs: dict[str, Any]) -> dict[str, Any]:
        standing_id = _parse_uuid(inputs.get("standing_id") or "", "standing_id")
        return await self._cash_write(lambda e, by: e.end_standing(self.session, standing_id, firm_id=self.firm_id, by=by), "Ended.")

    async def start_phase_in(self, inputs: dict[str, Any]) -> dict[str, Any]:
        mandate_id = _parse_uuid(inputs.get("mandate_id") or "", "mandate_id")
        args = self._phase_args(inputs)
        return await self._cash_write(lambda e, by: e.start_phase_in(self.session, mandate_id, firm_id=self.firm_id, by=by, **args), "Started. The stages not yet due are held back from purchases.")

    async def end_phase_in(self, inputs: dict[str, Any]) -> dict[str, Any]:
        plan_id = _parse_uuid(inputs.get("plan_id") or "", "plan_id")
        return await self._cash_write(lambda e, by: e.end_phase_in(self.session, plan_id, firm_id=self.firm_id, by=by), "Ended. What was held back is released.")

    def _pan_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"person_id": _parse_uuid(inputs["person_id"], "person_id") if inputs.get("person_id") else None,
                "entity_id": _parse_uuid(inputs["entity_id"], "entity_id") if inputs.get("entity_id") else None,
                "pan": inputs.get("pan"), "source_document": inputs.get("source_document")}

    async def record_pan(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import pan

        try:
            done = await pan.record(self.session, await self._firm(), by=await self._shelf_user(), **self._pan_args(inputs))
        except pan.PanError as exc:
            raise ExecutorError(str(exc))
        return {**done, "message": f"Recorded {done['name']}'s PAN, {done['pan']}."}

    async def _pan_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import pan

        try:
            r = await pan.prepare(self.session, await self._firm(), **self._pan_args(inputs))
        except pan.PanError as exc:
            raise ExecutorError(str(exc))
        return [("Holder", r["name"]), ("Kind", r["kind"].upper() if r["kind"] == "huf" else r["kind"].capitalize()),
                ("PAN", pan.mask(r["pan"])), ("Replaces", r["replaces"]), ("Document", r["document"])]

    def _native_name_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"person_id": _parse_uuid(inputs.get("person_id") or "", "person_id"), "native_name": inputs.get("native_name"),
                "source": inputs.get("source")}

    async def record_native_name(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import native_name
        from app.models.identity import User

        if self.role not in (UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.OPERATIONS):
            raise ExecutorError("A name in its own script is recorded by an adviser, a paraplanner or operations.")
        try:
            done = await native_name.record(self.session, await self._firm(), actor=await self.session.get(User, self.user_id),
                                            **self._native_name_args(inputs))
        except native_name.NativeNameError as exc:
            raise ExecutorError(str(exc))
        return {**done, "message": f"Recorded how {done['name']}'s name is written. It is hidden from the model when typed that way."}

    async def _native_name_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import native_name

        if self.role not in (UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.OPERATIONS):
            raise ExecutorError("A name in its own script is recorded by an adviser, a paraplanner or operations.")
        try:
            r = await native_name.prepare(self.session, await self._firm(), **self._native_name_args(inputs))
        except native_name.NativeNameError as exc:
            raise ExecutorError(str(exc))
        if r["unchanged"]:
            raise ExecutorError("That spelling is already on file for them.")
        return [("Person", r["name"]), ("In its own script", r["native_name"]), ("Replaces", r["replaces"]), ("Source", r["source"]),
                ("Used for", "Hiding the name from the model"),
                ("One placeholder with the name on file", "Yes" if r["words_match"] else "No: the word counts differ")]

    async def read_sips(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import markets, sip

        firm = await self._firm()
        household_id = _parse_uuid(inputs["household_id"], "household_id") if inputs.get("household_id") else None
        result = await sip.for_firm(self.session, firm, household_id=household_id)
        result["message"] = f"{result['active']} active SIP(s), {markets.money_for(firm)(result['monthly'])} a month."
        return result

    def _sip_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"instrument": inputs.get("instrument"), "amount": inputs.get("amount"), "day_of_month": inputs.get("day_of_month"),
                "starts_on": self._exit_day(inputs.get("starts_on"), "starts_on"),
                "ends_on": self._exit_day(inputs.get("ends_on"), "ends_on") if inputs.get("ends_on") else None,
                "evidence_ref": inputs.get("evidence_ref"), "simulated": str(inputs.get("simulated")).lower() == "true",
                # The step-up the registration states, and the goal it saves towards (B-394).
                **{k: inputs.get(k) for k in ("step_up_percent", "step_up_every_months", "step_up_cap", "goal_id") if inputs.get(k) not in (None, "")}}

    async def _sip_write(self, write, message: str) -> dict[str, Any]:
        from app.aurea_core import sip

        firm = await self._firm()
        try:
            await write(sip, firm, await self._shelf_user())
        except sip.SipError as exc:
            raise ExecutorError(str(exc))
        result = await sip.for_firm(self.session, firm)
        result["message"] = message
        return result

    async def record_sip(self, inputs: dict[str, Any]) -> dict[str, Any]:
        account_id = _parse_uuid(inputs.get("account_id") or "", "account_id")
        args = self._sip_args(inputs)
        return await self._sip_write(lambda e, firm, by: e.record(self.session, firm, account_id, by=by, **args),
                                     "Recorded. Each instalment is tried once at the latest published NAV if the cash is there; "
                                     "a miss joins the failure queue.")

    async def end_sip(self, inputs: dict[str, Any]) -> dict[str, Any]:
        sip_id = _parse_uuid(inputs.get("sip_id") or "", "sip_id")
        return await self._sip_write(lambda e, firm, by: e.end(self.session, firm, sip_id, by=by, reason=inputs.get("reason")),
                                     "Ended. Nothing more is bought under it.")

    async def _sip_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        import datetime as dt

        from app.aurea_core import firm_time, markets, sip as e

        firm = await self._firm()
        say = markets.money_for(firm)
        try:
            if tool_key == "record_sip":
                r = await e.prepare(self.session, firm, _parse_uuid(inputs.get("account_id") or "", "account_id"), **self._sip_args(inputs))
                tags = r["instrument"].values_tags or {}
                return [("Account", r["account"].name), ("Fund", r["instrument"].name), ("Plan", (tags.get("fund_plan") or "").capitalize() or None),
                        ("Each month", f"{say(r['amount'])} on day {r['day']}"), ("First instalment", firm_time.spoken(r["first"])),
                        ("First one runs", f"{firm_time.spoken(r['first_runs'])}; {r['calendar']}" if r["first_runs"] != r["first"] else None),
                        ("Step-up", r["step_label"] or "None on the registration"),
                        ("First step-up", f"{say(r['next_step']['amount'])} from {firm_time.spoken(dt.date.fromisoformat(r['next_step']['on']))}"
                         if r["next_step"] else None),
                        ("Debit mandate", r["debit_mandate"]),
                        ("Saves towards", r["goal"].name if r["goal"] else "No goal recorded"),
                        ("Ends", firm_time.spoken(r["ends_on"]) if r["ends_on"] else "Not set"),
                        ("Licence", r["licence"].name if r["licence"] else None),
                        ("Registration", "Simulated, demonstration firm" if r["simulated"] else r["evidence"]),
                        ("Then", "Each instalment tried once at the latest NAV if the cash is there; a weekend or a recorded fund holiday "
                                 "waits for the next business day")]
            r = await e.prepare_end(self.session, firm, _parse_uuid(inputs.get("sip_id") or "", "sip_id"), reason=inputs.get("reason"))
            return [("Account", r["account"].name if r["account"] else None), ("Fund", r["instrument"].name if r["instrument"] else None),
                    ("Each month", say(float(r["sip"].amount))), ("Reason", r["reason"]), ("Then", "Nothing more is bought; what it bought stays")]
        except e.SipError as exc:
            raise ExecutorError(str(exc))

    def _payout_bank_said(self, ready: dict[str, Any]) -> str | None:
        """India (B-388): the registered bank a payment goes to, with where the firm's cooling-off stands."""
        if not ready.get("bank"):
            return None
        from app.aurea_core import india_money

        return f"Registered bank of the investor. {india_money.cooling_label(ready['bank'])}"

    async def _cash_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import cash_movement as e, firm_time, markets

        say = markets.money_for(await self._firm())
        try:
            if tool_key == "request_cash_movement":
                r = await e.prepare_request(self.session, _parse_uuid(inputs.get("account_id") or "", "account_id"), firm_id=self.firm_id, **self._request_args(inputs))
                from app.aurea_core import india_onboarding

                signers = await india_onboarding.holder_note(self.session, await self._firm(), r["account"])
                return [("Holders", signers), ("Account", r["account"].name), ("Kind", r["kind"].upper() if r["kind"] == "rmd" else r["kind"].capitalize()), ("Amount", say(r["amount"])), ("To", r["payee"]), ("Third party", "Yes, a callback is needed" if r["third_party"] else None),
                        ("For", r["reason"]), ("Bank", self._payout_bank_said(r)), ("Cash there", say(r["cash"])), ("Already asked for", say(r["already_open"]) if r["already_open"] else None), ("Short by", say(r["short_by"]) if r["short_by"] else None), ("Then", "Held back from purchases, nothing paid")]
            if tool_key == "record_cash_paid":
                who = await self._shelf_user()
                r = await e.prepare_paid(self.session, _parse_uuid(inputs.get("request_id") or "", "request_id"), firm_id=self.firm_id, by=who, **self._paid_args(inputs))
                q = r["request"]
                from app.aurea_core import india_onboarding

                signers = await india_onboarding.holder_note(self.session, await self._firm(), r["account"])
                return [("Holders", signers), ("Account", r["account"].name), ("Amount", say(float(q.amount))), ("To", q.payee), ("Paid", firm_time.spoken(r["day"])), ("Registered bank", r["bank"]), ("Callback", r["callback"]), ("Cash then", say(float(r["account"].cash_balance or 0) - float(q.amount))), ("Document", r["document"])]
            if tool_key == "cancel_cash_request":
                r = await e.prepare_cancel(self.session, _parse_uuid(inputs.get("request_id") or "", "request_id"), firm_id=self.firm_id, reason=inputs.get("reason"))
                return [("Account", r["account"].name), ("Amount", say(float(r["request"].amount))), ("To", r["request"].payee), ("Reason", r["reason"]), ("Then", "The cash is released")]
            if tool_key == "record_standing_instruction":
                r = await e.prepare_standing(self.session, _parse_uuid(inputs.get("account_id") or "", "account_id"), firm_id=self.firm_id, **self._standing_args(inputs))
                return [("Account", r["account"].name), ("To", r["payee"]), ("Amount", f"{say(r['amount'])} {r['frequency']}"), ("First due", firm_time.spoken(r["first_due"])), ("Third party", "Yes" if r["third_party"] else None), ("Bank", self._payout_bank_said(r)), ("Document", r["document"])]
            if tool_key == "end_standing_instruction":
                r = await e.prepare_end_standing(self.session, _parse_uuid(inputs.get("standing_id") or "", "standing_id"), firm_id=self.firm_id)
                return [("Account", r["account"].name if r["account"] else None), ("To", r["standing"].payee), ("Amount", f"{say(float(r['standing'].amount))} {r['standing'].frequency}")]
            if tool_key == "start_phase_in":
                r = await e.prepare_phase_in(self.session, _parse_uuid(inputs.get("mandate_id") or "", "mandate_id"), firm_id=self.firm_id, **self._phase_args(inputs))
                return [("Mandate", r["mandate"].name), ("Amount", say(r["amount"])), ("Stages", f"{r['tranches']} of {say(r['each'])}, every {r['every']} month(s)"), ("First", firm_time.spoken(r["day"])), ("Last", firm_time.spoken(r["last_on"])), ("Why", r["reason"]), ("Orders", "None placed")]
            r = await e.prepare_end_phase_in(self.session, _parse_uuid(inputs.get("plan_id") or "", "plan_id"), firm_id=self.firm_id)
            return [("Mandate", r["mandate"].name if r["mandate"] else None), ("Released", say(r["released"]))]
        except e.CashMovementError as exc:
            raise ExecutorError(str(exc))

    async def read_trades(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import blotter

        household_id = _parse_uuid(inputs["household_id"], "household_id") if inputs.get("household_id") else None
        result = await blotter.for_firm(self.session, self.firm_id, household_id=household_id, days=self._limit(inputs.get("days"), blotter.DEFAULT_DAYS, 365))
        s = result["summary"]
        result["message"] = (f"{s['filled']} filled in the last {result['days']} days, {s['unsettled']} unsettled, {s['direct']} from direct orders, {s['rejected']} rejected."
                             + (f" {s['settlement_breaks']} settlement break(s), listed whatever their age: filled at the venue, refused by the "
                                "book, not settled and not executed." if s["settlement_breaks"] else "")
                             + (f" {s['not_booked']} filled with no book entry on record, so not settled." if s["not_booked"] else "")
                             + (" Paper venue: no market was reached." if result["paper_venue"] else ""))
        return result

    async def read_tax_documents(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import tax_documents

        try:
            year = int(inputs["tax_year"]) if inputs.get("tax_year") else None
        except (TypeError, ValueError):
            raise ExecutorError("tax_year must be a year.")
        if inputs.get("household_id"):
            household_id = _parse_uuid(inputs["household_id"], "household_id")
            from app.aurea_core import gain_budget

            result = await tax_documents.for_household(self.session, household_id, firm_id=self.firm_id, tax_year=year,
                                                       by_taxpayer=self.role in gain_budget.READERS)
            if result is None:
                raise ExecutorError(f"Household {household_id} not found or access denied")
            result["message"] = f"{result['household']}, {result['tax_year_label']}: {result['received']} received, {result['awaited']} awaited, {result['overdue']} overdue. This is a summary from the book, not the official form."
            if result.get("by_taxpayer"):
                result["message"] += tax_documents.taxpayer_message(result, await self.session.get(Firm, self.firm_id))
            return result
        result = await tax_documents.for_firm(self.session, self.firm_id, tax_year=year)
        s = result["summary"]
        result["message"] = f"{result['tax_year_label']}: {s['expected']} expected, {s['received']} received, {s['awaited']} awaited, {s['overdue']} overdue."
        return result

    def _tax_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {k: inputs.get(k) for k in ("kind", "tax_year", "issuer", "source_document")}

    async def record_tax_document(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import tax_documents

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        try:
            row = await tax_documents.record_received(self.session, household_id, firm_id=self.firm_id, by=await self._shelf_user(), **self._tax_args(inputs))
        except tax_documents.TaxDocumentError as exc:
            raise ExecutorError(str(exc))
        result = await tax_documents.for_household(self.session, household_id, firm_id=self.firm_id, tax_year=row.tax_year)
        result["message"] = f"Recorded as received. {result['awaited']} awaited, {result['overdue']} overdue."
        return result

    async def _tax_document_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import tax_documents

        try:
            r = await tax_documents.prepare_received(self.session, _parse_uuid(inputs.get("household_id") or "", "household_id"), firm_id=self.firm_id, **self._tax_args(inputs))
        except tax_documents.TaxDocumentError as exc:
            raise ExecutorError(str(exc))
        return [("Client", r["household"].name), ("Document", r["label"]), ("Year", r["year_label"]), ("For", r["issuer"]), ("Filed at", r["document"]), ("Was expected", "No, the book did not call for it" if not r["expected"] else None)]

    async def read_onboarding_queues(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.api.onboarding import states_overview

        result = await states_overview(self.session, await self._firm())
        s, c = result["summary"], result["clocks"]
        stuck = ", ".join(f"{q['label'].lower()} {len(q['items'])}" for q in result["queues"].values() if q["items"]) or "none"
        result["message"] = (f"{s['accounts']} account(s) in onboarding, {s['overdue']} past their SLA. Exceptions: {stuck}. "
                             f"Median clocks: paperwork {c['paperwork']['p50']}, money {c['money']['p50']}, invested {c['invested']['p50']} day(s)."
                             + (f" {s['registry_not_looked_up']} account(s) not yet activated have no KYC registry status looked up: promise no "
                                "timeline for them until it is." if s.get("registry_not_looked_up") else "")
                             + (f" {len(c['out_of_order'])} account(s) have dates out of order (one step recorded before the step it follows),"
                                " left out of the clocks for a person to correct." if c.get("out_of_order") else ""))
        return result

    def _risk_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        facts = {k: inputs.get(k) for k in ("residence_country", "citizenship", "source_of_funds_country", "wealth_source", "channel",
                                             "wires_per_year", "expected_annual_inflow", "third_party_payments", "layered") if inputs.get(k) not in (None, "")}
        return {"facts": facts, "band": inputs.get("band"), "reason": inputs.get("reason")}

    def _consent_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"case_id": _parse_uuid(inputs["case_id"], "case_id") if inputs.get("case_id") else None,
                "household_id": _parse_uuid(inputs["household_id"], "household_id") if inputs.get("household_id") else None,
                "kind": inputs.get("kind"), "status": inputs.get("status"), "given_by": inputs.get("given_by"), "method": inputs.get("method"),
                "evidence": inputs.get("evidence"), "given_on": self._exit_day(inputs.get("given_on"), "given_on"),
                "notice_version": inputs.get("notice_version"), "purposes": inputs.get("purposes"), "data_categories": inputs.get("data_categories")}

    async def read_consents(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import consents

        try:
            result = await consents.registry(self.session, self.firm_id,
                                             household_id=_parse_uuid(inputs["household_id"], "household_id") if inputs.get("household_id") else None,
                                             case_id=_parse_uuid(inputs["case_id"], "case_id") if inputs.get("case_id") else None)
        except consents.ConsentError as exc:
            raise ExecutorError(str(exc))
        stands = result["standing"] or {}
        result["message"] = ((f"{sum(1 for v in stands.values() if v['status'] == 'granted')} consent(s) stand; " if result["standing"] is not None else
                              f"{len(result['records'])} consent record(s) on file; ") + f"{len(result['redeliveries_due'])} disclosure(s) due again.")
        return result

    async def record_consent(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import consents

        try:
            result = await consents.record(self.session, self.firm_id, by=await self._shelf_user(), **self._consent_args(inputs))
        except consents.ConsentError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded."
        return result

    async def _consent_registry_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import consents, firm_time

        try:
            r = await consents.prepare(self.session, self.firm_id, **self._consent_args(inputs))
        except consents.ConsentError as exc:
            raise ExecutorError(str(exc))
        before_advice = "One of the five things on file before an adviser advises or bills this client"
        effect = {"e_delivery": "Disclosures may be delivered by email or portal", "fee_debit": "Fees may be debited from the account",
                  "advisory_agreement": before_advice + "; fees may be charged once it stands",
                  "ai_use_disclosure": before_advice, "investor_charter": before_advice,
                  "risk_profile": before_advice + "; it covers the answers on file on this day",
                  "non_sebi_declaration": before_advice + ", where the plan covers a product SEBI does not regulate"}.get(r["kind"])
        return [("Client", r["whose"]), ("Consent", consents.LABELS[r["kind"]]), ("Status", r["status"].capitalize()), ("Given by", r["given_by"]),
                ("Given on", firm_time.spoken(r["given_on"])), ("How", r["method"].replace("_", " ")), ("Evidence", r["evidence"]),
                ("Effect", (effect if r["status"] == "granted" else "No longer stands") if effect else None),
                *self._consent_purpose_rows(r)]

    @staticmethod
    def _consent_purpose_rows(r: dict) -> list[tuple[str, Any]]:
        """The notice a consent names and what it covers (B-609). A withdrawal says what it stops here, and no more."""
        from app.aurea_core import data_protection

        if r.get("notice") is None:
            return []
        out = [("Notice version", r["notice"].version), ("Purposes", ", ".join(r["purposes"]) if r.get("purposes") else None),
               ("Kinds of data", ", ".join(r["data_categories"]) if r.get("data_categories") else None)]
        if r["kind"] == "personal_data" and r["status"] == "withdrawn":
            covered = {p["label"].lower(): p.get("processing") for p in r["notice"].purposes or []}
            stops = sorted({data_protection.PROCESSING[covered[p.lower()]] for p in r["purposes"] or [] if covered.get(p.lower())})
            out.append(("Stops", ", ".join(stops) if stops else "No read here: none is tied to these purposes"))
        return out

    def _case_registration_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"case_id": _parse_uuid(inputs.get("case_id") or "", "case_id"),
                "fields": {f: inputs.get(f) for f in ("state", "married", "tod", "funding", "contribution_tax_year", "plan_tax_year", "decedent_date_of_death", "year_of_death_rmd", "trust_date", "tax_id_type", "tax_id", "termination_age", "successor", "signed_by", "signed_on", "repatriation_intent",
                                                                  # New Zealand (B-751): document_matrix.NZ_FIELDS
                                                                  "legal_form", "control_structure", "binding_powers", "nominees", "settlors_protectors", "beneficiaries_recorded")},
                "documents": [d for d in (inputs.get("documents") or "").split(",") if d.strip()], "evidence": inputs.get("evidence")}

    async def read_document_matrix(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import document_matrix
        from app.models.onboarding import OnboardingCase
        from app.models.tenant import Firm

        firm = await self.session.get(Firm, self.firm_id)
        result = document_matrix.matrix(firm)
        if inputs.get("case_id"):
            case = await self.session.get(OnboardingCase, _parse_uuid(inputs["case_id"], "case_id"))
            if case is None or case.firm_id != self.firm_id:
                raise ExecutorError("Case not found.")
            result["check"] = {**await document_matrix.check_case(self.session, case, firm), "case_id": str(case.id), "case": case.prospect_name}
            c = result["check"]
            result["message"] = "In good order." if c["in_good_order"] else f"{len(c['issues'])} issue(s) before submission."
        else:
            result["message"] = f"{len(result['registrations'])} registrations; {len(result['custodians'])} custodian(s) with their own forms."
        return result

    async def record_registration_detail(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import document_matrix
        from app.models.tenant import Firm

        firm = await self.session.get(Firm, self.firm_id)
        try:
            check = await document_matrix.record_detail(self.session, firm, by=await self._shelf_user(), **self._case_registration_args(inputs))
        except document_matrix.MatrixError as exc:
            raise ExecutorError(str(exc))
        result = {**document_matrix.matrix(firm), "check": {**check, "case_id": inputs.get("case_id")}}
        result["message"] = "Recorded. " + ("In good order." if check["in_good_order"] else f"{len(check['issues'])} issue(s) remain.")
        return result

    async def _case_registration_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        import types
        from datetime import date

        from app.aurea_core import document_matrix, firm_time
        from app.models.onboarding import OnboardingDocument, OnboardingParty
        from app.models.tenant import Firm

        try:
            r = await document_matrix.prepare_detail(self.session, self.firm_id, **self._case_registration_args(inputs))
        except document_matrix.MatrixError as exc:
            raise ExecutorError(str(exc))
        case, firm = r["case"], await self.session.get(Firm, self.firm_id)
        reg = {**((case.intake or {}).get("registration") or {}), **r["fields"]}
        reg["documents"] = {**(reg.get("documents") or {}), **{k: {} for k in r["documents"]}}
        after = types.SimpleNamespace(registration_type=case.registration_type, custodian_name=case.custodian_name, intake={**(case.intake or {}), "registration": reg})
        parties = (await self.session.execute(select(OnboardingParty).where(OnboardingParty.case_id == case.id))).scalars().all()
        docs = (await self.session.execute(select(OnboardingDocument).where(OnboardingDocument.case_id == case.id))).scalars().all()
        from app.aurea_core import india_onboarding

        held = await india_onboarding.registry_holds(self.session, firm, case, list(parties))
        check = document_matrix.check(after, list(parties), list(docs), firm=firm, today=firm_time.today(firm), held=held)
        def show(f, v):
            if isinstance(v, list):
                return ", ".join(v)
            if isinstance(v, bool):
                return "Yes" if v else "No"
            return firm_time.spoken(date.fromisoformat(v)) if f in ("trust_date", "decedent_date_of_death", "signed_on") else v

        shown = [(document_matrix.FIELD_LABELS[f], show(f, v)) for f, v in r["fields"].items()]
        return [("Case", case.prospect_name), ("Registration", (case.registration_type or "individual").replace("_", " ")), *shown,
                ("Documents received", ", ".join(document_matrix.DOCUMENTS[k] for k in r["documents"]) or None), ("Evidence", r["evidence"]),
                ("After this", "In good order" if check["in_good_order"] else f"{sum(1 for i in check['issues'] if i['severity'] in ('critical', 'high'))} issue(s) still block submission")]

    async def set_custodian_documents(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import document_matrix

        try:
            result = await document_matrix.record_custodian(self.session, self.firm_id, by=await self._shelf_user(), custodian=inputs.get("custodian"),
                                                            documents=[d for d in (inputs.get("documents") or "").split(",") if d.strip()], source=inputs.get("source"))
        except document_matrix.MatrixError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Set."
        return result

    async def _custodian_documents_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import document_matrix

        try:
            r = await document_matrix.prepare_custodian(self.session, self.firm_id, custodian=inputs.get("custodian"),
                                                        documents=[d for d in (inputs.get("documents") or "").split(",") if d.strip()], source=inputs.get("source"))
        except document_matrix.MatrixError as exc:
            raise ExecutorError(str(exc))
        label = lambda ks: ", ".join(document_matrix.DOCUMENTS.get(k, k) for k in ks) or "None"  # noqa: E731
        return [("Custodian", r["custodian"]), ("Forms required", label(r["documents"])), ("Was", label(r["was"])), ("Source", r["source"]),
                ("Effect", "Every open case at this custodian needs these before submission")]

    def _transfer_event_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"transfer_id": _parse_uuid(inputs.get("transfer_id") or "", "transfer_id"), "kind": inputs.get("kind"),
                "on": self._exit_day(inputs.get("on"), "on"), "evidence": inputs.get("evidence"), "code": inputs.get("code"),
                "amount": inputs.get("amount"), "lines": inputs.get("lines"), "carrier": inputs.get("carrier"), "contract": inputs.get("contract"),
                "note": inputs.get("note")}

    def _rollover_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"case_id": _parse_uuid(inputs.get("case_id") or "", "case_id"), "source": inputs.get("source"),
                "facts": {k: inputs.get(k) for k in ("plan_name", "plan_type", "balance", "plan_cost_bps", "ira_cost_bps", "employer_stock", "employer_stock_value", "employer_stock_basis", "loan_balance", "separation_year", "adviser_reason")}}

    async def read_transfer_files(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import transfer_file

        try:
            result = await transfer_file.for_case(self.session, self.firm_id,
                                                  case_id=_parse_uuid(inputs["case_id"], "case_id") if inputs.get("case_id") else None)
        except transfer_file.TransferFileError as exc:
            raise ExecutorError(str(exc))
        open_n = sum(1 for t in result["transfers"] if t["stage"] != "complete")
        result["message"] = f"{len(result['transfers'])} transfer(s) in, {open_n} open, {result['late']} late."
        return result

    async def record_transfer_event(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import transfer_file

        try:
            result = await transfer_file.record_entry(self.session, self.firm_id, by=await self._shelf_user(), **self._transfer_event_args(inputs))
        except transfer_file.TransferFileError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded."
        return result

    async def _transfer_event_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, transfer_file

        try:
            r = await transfer_file.prepare_entry(self.session, self.firm_id, **self._transfer_event_args(inputs))
        except transfer_file.TransferFileError as exc:
            raise ExecutorError(str(exc))
        d = r["detail"]
        t = r["transfer"]
        return [("Client", r["client"]), ("Transfer", f"{t.transfer_type.upper()} from {t.delivering_firm or 'the delivering firm'}"),
                ("What happened", transfer_file.KINDS[r["kind"]]), ("On", firm_time.spoken(r["on"])),
                ("Reason", transfer_file.REJECT_CODES.get(d.get("code")) if d.get("code") else None),
                ("Amount", d.get("amount")),
                ("Memo", "; ".join(f"{m['description']}{' ' + format(m['quantity'], 'g') if m['quantity'] is not None else ''}: {m['how'].replace('_', ' ')}" for m in d.get("lines", [])) or None),
                ("Contract", f"{d['carrier']} {d['contract']}" if d.get("carrier") else None),
                ("Evidence", r["evidence"]), ("Stands now", r["before"]["stage"].replace("_", " "))]

    async def record_rollover_facts(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import transfer_file

        try:
            result = await transfer_file.record_rollover(self.session, self.firm_id, by=await self._shelf_user(), **self._rollover_args(inputs))
        except transfer_file.TransferFileError as exc:
            raise ExecutorError(str(exc))
        missing = (result.get("rollover") or {}).get("missing", [])
        result["message"] = "Recorded. " + (f"Not yet assessed: {', '.join(missing)}." if missing else "Every point is assessed.")
        return result

    async def _rollover_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import transfer_file

        try:
            r = await transfer_file.prepare_rollover(self.session, self.firm_id, **self._rollover_args(inputs))
        except transfer_file.TransferFileError as exc:
            raise ExecutorError(str(exc))
        from app.aurea_core import markets
        from app.models.tenant import Firm

        firm = await self.session.get(Firm, self.firm_id)

        def show(k, v):
            if isinstance(v, bool):
                return "Yes" if v else "No"
            if k.endswith("_bps"):
                return f"{v:g} bps"
            if k in ("balance", "employer_stock_value", "employer_stock_basis", "loan_balance"):
                return markets.money_for(firm)(v)
            return v

        shown = [(transfer_file.ROLLOVER_FACTS[k], show(k, v)) for k, v in r["facts"].items()]
        return [("Case", r["case"].prospect_name), *shown, ("Source", r["source"]),
                ("Still not assessed", ", ".join(r["after"]["missing"]) or "None")]

    def _alert_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        known = inputs.get("subject_known")
        if isinstance(known, str):
            known = known.strip().lower() not in ("false", "no", "0", "n")
        return {"alert_key": inputs.get("alert_key"), "decision": inputs.get("decision"), "reason": inputs.get("reason"), "subject_known": known,
                "outcome": inputs.get("outcome")}

    def _step_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"investigation_id": _parse_uuid(inputs.get("investigation_id") or "", "investigation_id"), "step": inputs.get("step"),
                "on": self._exit_day(inputs.get("on"), "on"), "note": inputs.get("note"), "reference": inputs.get("reference"),
                "attendees": [a for a in (inputs.get("attendees") or "").split(",") if a.strip()], "outcome": inputs.get("outcome"),
                "minutes": inputs.get("minutes"), "chronology": inputs.get("chronology")}

    async def read_transaction_monitoring(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import txn_monitoring

        result = await txn_monitoring.for_firm(self.session, self.firm_id,
                                               household_id=_parse_uuid(inputs["household_id"], "household_id") if inputs.get("household_id") else None)
        s = result["summary"]
        result["message"] = f"{s['open_alerts']} open alert(s); {s['open_investigations']} open investigation(s); {s['reports_due_7_days']} report(s) due within 7 days."
        return result

    async def decide_monitoring_alert(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import txn_monitoring

        try:
            result = await txn_monitoring.decide_alert(self.session, self.firm_id, by=await self._shelf_user(), **self._alert_args(inputs))
        except txn_monitoring.MonitoringError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Decided."
        return result

    async def _alert_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, txn_monitoring

        try:
            r = await txn_monitoring.prepare_alert(self.session, self.firm_id, **self._alert_args(inputs))
        except txn_monitoring.MonitoringError as exc:
            raise ExecutorError(str(exc))
        from app.aurea_core import markets
        from app.models.tenant import Firm

        money = markets.money_for(await self.session.get(Firm, self.firm_id))
        a = r["alert"]
        figures = "; ".join(f"{k.replace('_', ' ')} {money(v) if k in ('in', 'out', 'total', 'amount', 'threshold') else v}"
                            for k, v in a["figures"].items() if v is not None)
        effect = ("Closes the alert" if r["decision"] == "closed" else
                  f"Joins the open investigation from {firm_time.spoken(r['joins'].detected_on)}" if r["joins"] else
                  "Opens an investigation; the report clock starts" + ("" if r["subject_known"] else ", subject not identified"))
        return [("Household", a["household"]), ("Alert", a["label"]), ("Figures", figures),
                ("Movements", f"{len(a['moves'])}, {a['first_on']} to {a['last_on']}"), ("Decision", r["decision"].capitalize()),
                ("Reason", r["reason"]), ("Effect", effect),
                ("Outcome", (r["outcome"] or "not recorded").replace("_", " ").capitalize() if r["decision"] == "closed" else None)]

    async def record_investigation_step(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import txn_monitoring

        try:
            result = await txn_monitoring.record_step(self.session, self.firm_id, by=await self._shelf_user(), **self._step_args(inputs))
        except txn_monitoring.MonitoringError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded."
        return result

    async def _step_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, txn_monitoring
        from app.models.graph import Household

        try:
            r = await txn_monitoring.prepare_step(self.session, self.firm_id, **self._step_args(inputs))
        except txn_monitoring.MonitoringError as exc:
            raise ExecutorError(str(exc))
        inv, e = r["investigation"], r["entry"]
        household = await self.session.get(Household, inv.household_id)
        # India: a report is timed against the line from the day suspicion was recorded (B-390).
        timed = None
        if e.get("principal_officer") and e["step"] == "reported" and inv.suspicion_on:
            from app.aurea_core import fiu_reports

            timed = f"{fiu_reports.working_days(inv.suspicion_on, r['day'])} of {txn_monitoring.REGIMES['IN']['working_days']} (assumed line)"
        return [("Household", household.name if household else None), ("Opened", firm_time.spoken(inv.detected_on)),
                ("Step", e["step"].replace("_", " ").capitalize()), ("On", firm_time.spoken(r["day"])), ("Reference", e.get("reference")),
                ("Principal Officer", e.get("principal_officer")), ("Working days since suspicion", timed),
                ("Forum", ", ".join(e["attendees"]) if e.get("attendees") else None), ("Outcome", e.get("outcome")), ("Minutes", e.get("minutes")),
                ("Facts chronology", "; ".join(f"{f['on']}: {f['fact']} ({f['source']})" for f in e["chronology"]) if e.get("chronology") else None),
                ("Note", e["note"])]

    def _link_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        failed = inputs.get("failed")
        if isinstance(failed, str):
            failed = failed.strip().lower() in ("true", "yes", "1", "y")
        return {"account_id": _parse_uuid(inputs.get("account_id") or "", "account_id"), "bank": inputs.get("bank"), "last4": inputs.get("last4"),
                "owner_name": inputs.get("owner_name"), "method": inputs.get("method"), "evidence": inputs.get("evidence"),
                "verified_on": self._exit_day(inputs.get("verified_on"), "verified_on"), "callback_by": inputs.get("callback_by"), "failed": bool(failed)}

    def _deposit_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        uid = lambda k: _parse_uuid(inputs[k], k) if inputs.get(k) else None  # noqa: E731
        return {"account_id": uid("account_id"), "deposit_id": uid("deposit_id"), "bank_link_id": uid("bank_link_id"), "method": inputs.get("method"),
                "amount": inputs.get("amount"), "on": self._exit_day(inputs.get("on"), "on"), "evidence": inputs.get("evidence"), "return_code": inputs.get("return_code")}

    def _revalidation_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"standing_id": _parse_uuid(inputs.get("standing_id") or "", "standing_id"), "evidence": inputs.get("evidence"),
                "on": self._exit_day(inputs.get("on"), "on"), "callback_by": inputs.get("callback_by")}

    async def read_money_in(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import money_in

        result = await money_in.for_firm(self.session, self.firm_id,
                                         household_id=_parse_uuid(inputs["household_id"], "household_id") if inputs.get("household_id") else None)
        s = result["summary"]
        result["message"] = f"{len(result['deposits'])} deposit(s), {s['returned']} returned; {s['instructions_overdue']} instruction(s) overdue for revalidation."
        india = result.get("india")
        if india:
            result["message"] += (f" {len(india['queue'])} mandate item(s) in the queue; {sum(1 for b in india['banks'] if b['registered'] and not b['payable'])} "
                                  f"bank(s) cooling off. {india['cooling']['label']}. The US ACH rules and deposit hold threshold are not applied.")
        return result

    async def record_bank_link(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import money_in

        try:
            result = await money_in.record_link(self.session, self.firm_id, by=await self._shelf_user(), **self._link_args(inputs))
        except money_in.MoneyInError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded."
        return result

    async def _bank_link_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, money_in

        try:
            r = await money_in.prepare_link(self.session, self.firm_id, **self._link_args(inputs))
        except money_in.MoneyInError as exc:
            raise ExecutorError(str(exc))
        from app.aurea_core import india_money
        from app.models.tenant import Firm

        firm = await self.session.get(Firm, self.firm_id)
        india: list[tuple[str, Any]] = []
        if india_money.applies(firm) and r["status"] == "verified":
            inv = await india_money.investor(self.session, firm, r["account"])
            reading = india_money.match(r["owner"], inv["name"]) if inv else "none"
            days = india_money.cooling_days(firm)
            india = [("Investor", inv["name"] if inv else "None recorded on the account"),
                     ("Owner is the investor", {"full": "Yes", "initials": "By initials only: confirm the full name before it is used", "none": "No: it cannot be paid out to"}[reading]),
                     ("If this changes the bank", f"Not paid until the firm's {days}-day cooling-off has passed" if days else "No cooling-off set by the firm: payable at once")]
        return [*india, ("Account", r["account"].name), ("Bank", f"{r['bank']} ending {r['last4']}"), ("Owner", r["owner"]),
                ("Party", "Third party" if r["third_party"] else "In the household"), ("Callback by", r["callback_by"]),
                ("Verified by", r["method"].replace("_", " ")), ("On", firm_time.spoken(r["on"])), ("Evidence", r["evidence"]),
                ("Status", r["status"].capitalize())]

    async def record_deposit(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import money_in

        try:
            result = await money_in.record_deposit(self.session, self.firm_id, by=await self._shelf_user(), **self._deposit_args(inputs))
        except money_in.MoneyInError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded."
        return result

    async def _deposit_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, markets, money_in
        from app.models.tenant import Firm

        try:
            r = await money_in.prepare_deposit(self.session, self.firm_id, **self._deposit_args(inputs))
        except money_in.MoneyInError as exc:
            raise ExecutorError(str(exc))
        money = markets.money_for(await self.session.get(Firm, self.firm_id))
        if r["kind"] == "return":
            d = r["deposit"]
            return [("Account", r["account"].name), ("Deposit", f"{money(float(d.amount))} by {d.method.upper()} on {firm_time.spoken(d.received_on)}"),
                    ("Returned", f"{r['code']} {money_in.RETURN_CODES[r['code']]}"), ("On", firm_time.spoken(r["on"])), ("Evidence", r["evidence"]),
                    ("Already available", "Yes: it may have been invested" if r["after_available"] else "No: it was still on hold"),
                    ("Bank link", "Revoked" if r["revokes"] else None)]
        return [("Account", r["account"].name), ("Amount", money(r["amount"])), ("By", r["method"].upper()),
                ("From", f"{r['link'].bank} ending {r['link'].last4}" if r["link"] else None), ("Received", firm_time.spoken(r["on"])),
                ("Hold", f"Until {firm_time.spoken(r['hold_until'])}" if r["hold_until"] else "None"), ("Evidence", r["evidence"])]

    async def revalidate_standing_instruction(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import money_in

        try:
            result = await money_in.record_revalidation(self.session, self.firm_id, by=await self._shelf_user(), **self._revalidation_args(inputs))
        except money_in.MoneyInError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded."
        return result

    async def _revalidation_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, markets, money_in
        from app.models.tenant import Firm

        try:
            r = await money_in.prepare_revalidation(self.session, self.firm_id, **self._revalidation_args(inputs))
        except money_in.MoneyInError as exc:
            raise ExecutorError(str(exc))
        s = r["standing"]
        money = markets.money_for(await self.session.get(Firm, self.firm_id))
        return [("Account", r["account"].name), ("Pays", f"{s.payee}, {money(float(s.amount))} {s.frequency}"), ("Third party", "Yes" if s.third_party else "No"),
                ("Callback by", r["callback_by"]), ("Confirmed", firm_time.spoken(r["on"])), ("Evidence", r["evidence"]), ("Next due", firm_time.spoken(r["next"]))]

    def _feature_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"account_id": _parse_uuid(inputs.get("account_id") or "", "account_id"), "feature": inputs.get("feature"), "level": inputs.get("level"),
                "agreement": inputs.get("agreement"), "experience_years": inputs.get("experience_years"), "objective": inputs.get("objective")}

    def _hold_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        uid = lambda k: _parse_uuid(inputs[k], k) if inputs.get(k) else None  # noqa: E731
        return {"action": inputs.get("action"), "account_id": uid("account_id"), "hold_id": uid("hold_id"), "reason": inputs.get("reason"),
                "impairment": inputs.get("impairment"), "notified": inputs.get("notified"), "not_notified_why": inputs.get("not_notified_why"),
                "reference": inputs.get("reference"), "on": self._exit_day(inputs.get("on"), "on")}

    async def read_account_features(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import account_features

        result = await account_features.for_firm(self.session, self.firm_id,
                                                 household_id=_parse_uuid(inputs["household_id"], "household_id") if inputs.get("household_id") else None)
        s = result["summary"]
        result["message"] = f"{s['waiting']} feature request(s) waiting; {s['holds_active']} hold(s) in force, {s['notices_late']} with notice late."
        return result

    async def request_account_feature(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import account_features

        try:
            result = await account_features.request(self.session, self.firm_id, by=await self._shelf_user(), **self._feature_args(inputs))
        except account_features.FeatureError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Asked; a principal decides."
        return result

    async def _feature_request_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import account_features

        try:
            r = await account_features.prepare_request(self.session, self.firm_id, **self._feature_args(inputs))
        except account_features.FeatureError as exc:
            raise ExecutorError(str(exc))
        p = r["profile"]
        return [("Account", r["account"].name), ("Feature", account_features.FEATURES[r["feature"]]),
                ("Level", f"{r['level']}: {account_features.OPTION_LEVELS[r['level']]}" if r["level"] else None),
                ("Experience", f"{p['experience_years']} years" if p else None), ("Objective", p.get("objective") if p else None),
                ("Agreement", r["agreement"]), ("Replaces", f"Level {r['replaces'].level}" if r["replaces"] else None), ("Next", "A principal decides")]

    async def decide_account_feature(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import account_features

        try:
            result = await account_features.decide(self.session, self.firm_id, by=await self._shelf_user(),
                                                   feature_id=_parse_uuid(inputs.get("feature_id") or "", "feature_id"),
                                                   decision=inputs.get("decision"), reason=inputs.get("reason"))
        except account_features.FeatureError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Decided."
        return result

    async def _feature_decision_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import account_features

        try:
            r = await account_features.prepare_decision(self.session, self.firm_id, by=await self._shelf_user(),
                                                         feature_id=_parse_uuid(inputs.get("feature_id") or "", "feature_id"),
                                                         decision=inputs.get("decision"), reason=inputs.get("reason"))
        except account_features.FeatureError as exc:
            raise ExecutorError(str(exc))
        f = r["feature"]
        return [("Account", r["account"].name), ("Feature", account_features.FEATURES[f.feature] + (f" level {f.level}" if f.level else "")),
                ("Asked by", f.requested_by), ("Agreement", f.agreement), ("Decision", r["decision"].capitalize()), ("Reason", r["reason"])]

    async def record_senior_hold(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import account_features

        try:
            result = await account_features.record_hold(self.session, self.firm_id, by=await self._shelf_user(), **self._hold_args(inputs))
        except account_features.FeatureError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded."
        return result

    async def _senior_hold_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import account_features, firm_time

        try:
            r = await account_features.prepare_hold(self.session, self.firm_id, **self._hold_args(inputs))
        except account_features.FeatureError as exc:
            raise ExecutorError(str(exc))
        rows = [("Account", r["account"].name), ("Action", r["action"].capitalize()), ("On", firm_time.spoken(r["on"])), ("Reason", r["reason"])]
        if r["action"] == "place":
            rows += [("Specified adult", f"{r['age']} years old" if r["adult"] == "age_65" else f"Impairment: {r['impairment']}"),
                     ("Ends", firm_time.spoken(r["expires"])), ("Effect", "No new payment out of this account while it stands"),
                     ("Notice due", firm_time.spoken(account_features.business_days_after(r["on"], account_features.NOTIFY_DAYS)))]
        if r["action"] == "notify":
            rows += [("Told", ", ".join(r["notified"]) or None), ("Not told, because", r["not_notified_why"])]
        if r["action"] == "extend":
            rows += [("By", f"{r['days']} business days"), ("Now ends", firm_time.spoken(r["expires"])), ("Report", r["reference"])]
        if r["action"] == "release":
            rows += [("Effect", "Payments out may be requested again")]
        return rows

    def _feedback_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"case_id": _parse_uuid(inputs.get("case_id") or "", "case_id"), "score": inputs.get("score"), "comment": inputs.get("comment"),
                "given_on": self._exit_day(inputs.get("given_on"), "given_on"), "source": inputs.get("source")}

    async def read_onboarding_scoreboard(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.api.onboarding_scoreboard import scoreboard

        result = await scoreboard(self.session, await self._firm(), self.role)
        d, n = result["days_to_invest"], result["nps"]
        result["message"] = ((f"Days to invest: median {d['p50']} across {d['n']} account(s). " if d["n"] else "Days to invest: not measured. ")
                             + f"{result['abandonment']['stalled']} stalled. "
                             + (f"NPS {n['nps']} from {n['responses']} answer(s)." if n["nps"] is not None else "NPS not measured."))
        if result.get("india"):
            from app.aurea_core import india_scoreboard

            result["message"] += " " + india_scoreboard.said(result["india"])
        return result

    async def record_onboarding_feedback(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.api.onboarding_scoreboard import scoreboard
        from app.aurea_core import onboarding_scoreboard

        try:
            await onboarding_scoreboard.record_feedback(self.session, self.firm_id, by=await self._shelf_user(), **self._feedback_args(inputs))
        except onboarding_scoreboard.ScoreboardError as exc:
            raise ExecutorError(str(exc))
        result = await scoreboard(self.session, await self._firm(), self.role)
        result["message"] = "Recorded."
        return result

    async def _feedback_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, onboarding_scoreboard

        try:
            r = await onboarding_scoreboard.prepare_feedback(self.session, self.firm_id, **self._feedback_args(inputs))
        except onboarding_scoreboard.ScoreboardError as exc:
            raise ExecutorError(str(exc))
        band = "Promoter" if r["score"] >= 9 else "Detractor" if r["score"] <= 6 else "Passive"
        return [("Client", r["case"].prospect_name), ("Score", f"{r['score']} of 10"), ("Counts as", band), ("Comment", r["comment"]),
                ("Given", firm_time.spoken(r["on"])), ("Source", r["source"])]

    def _private_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        def yes(k):
            v = inputs.get(k)
            if v is None or v == "":
                return None
            return v if isinstance(v, bool) else str(v).strip().lower() in ("true", "yes", "1", "y")

        return {"transfer_id": _parse_uuid(inputs.get("transfer_id") or "", "transfer_id"), "kind": inputs.get("kind"), "evidence": inputs.get("evidence"),
                "on": self._exit_day(inputs.get("on"), "on"), "fund": inputs.get("fund"), "commitment": inputs.get("commitment"), "unfunded": inputs.get("unfunded"),
                "amount": inputs.get("amount"), "due_on": self._exit_day(inputs.get("due_on"), "due_on") if inputs.get("due_on") else None,
                "funded_by": inputs.get("funded_by"), "security": inputs.get("security"), "shares": inputs.get("shares"),
                "acquired_on": self._exit_day(inputs.get("acquired_on"), "acquired_on") if inputs.get("acquired_on") else None,
                "affiliate": yes("affiliate"), "reporting_issuer": yes("reporting_issuer"), "outcome": inputs.get("outcome"), "opinion": inputs.get("opinion")}

    async def record_private_transfer_item(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import transfer_file

        try:
            result = await transfer_file.record_private(self.session, self.firm_id, by=await self._shelf_user(), **self._private_args(inputs))
        except transfer_file.TransferFileError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded."
        return result

    async def _private_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from datetime import date

        from app.aurea_core import firm_time, markets, transfer_file
        from app.models.tenant import Firm

        try:
            r = await transfer_file.prepare_private(self.session, self.firm_id, **self._private_args(inputs))
        except transfer_file.TransferFileError as exc:
            raise ExecutorError(str(exc))
        money = markets.money_for(await self.session.get(Firm, self.firm_id))
        d = r["detail"]
        rows = [("Client", r["client"]), ("What happened", transfer_file.KINDS[r["kind"]]), ("On", firm_time.spoken(r["on"]))]
        if d.get("fund"):
            rows.append(("Fund", d["fund"]))
        if r["kind"] == "assignment_requested":
            rows += [("Commitment", money(d["commitment"])), ("Unfunded", money(d["unfunded"]))]
        if r["kind"] == "capital_call":
            rows += [("Called", money(d["amount"])), ("Due", firm_time.spoken(date.fromisoformat(d["due_on"]))), ("Funded by", d["funded_by"] or "Not yet said")]
        if r["kind"] == "restricted_stock":
            met, ends = transfer_file.holding_period_met(date.fromisoformat(d["acquired_on"]), r["today"], reporting_issuer=d["reporting_issuer"])
            rows += [("Security", f"{d['security']}, {d['shares']:g} shares"), ("Holding period", ("Met " if met else "Ends ") + firm_time.spoken(ends)),
                     ("Affiliate", "Yes: volume, manner-of-sale and notice conditions apply to every sale" if d["affiliate"] else "No")]
        if r["kind"] == "legend_review":
            rows += [("Security", d["security"]), ("Outcome", "Legend removed" if d["outcome"] == "removed" else "Legend stays"), ("Opinion", d["opinion"])]
        return rows + [("Evidence", r["evidence"])]

    def _household_list(self, value) -> list:
        return [_parse_uuid(x.strip(), "household_ids") for x in (value if isinstance(value, list) else str(value or "").split(",")) if str(x).strip()]

    @staticmethod
    def _on_approval(rec) -> str | None:
        """What approving a proposal with no orders does, where that is known: the task an agent's approval adds
        (its own `on_approval`, or the stalled-onboarding and pipeline wording), or nothing at all for an agent that
        keeps the base act()."""
        from app.atlas.base import BaseAgent
        from app.atlas.registry import get_agent
        from app.models.enums import AgentKey

        try:
            agent = get_agent(AgentKey(str(rec.agent_key)))
        except ValueError:
            return None
        if agent is None:
            return None
        if type(agent).act is BaseAgent.act:
            return "The decision is recorded; this agent takes no other action"
        if callable(getattr(agent, "on_approval", None)):
            return agent.on_approval(rec)
        if str(rec.agent_key) == AgentKey.ABANDONMENT_RECOVERY.value:
            p = rec.modified_payload or rec.payload or {}
            return f"A task for {p.get('owner', 'the owner')}: {p.get('next_step', 'move the account on')}, due today"
        if str(rec.agent_key) == AgentKey.PIPELINE_FOLLOW_UP.value:
            p = rec.modified_payload or rec.payload or {}
            return (f"A follow-up task for {p.get('owner') or 'whoever picks it up'}: {p.get('next_step', 'get back in touch')}, "
                    "due today; no stage moves")
        return None

    async def read_compliance_rules(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import rulebook

        r = await rulebook.for_firm(self.session, await self._firm())
        off = [x["code"] for x in r["rules"] if not x["enabled"]]
        changed = [x["code"] for x in r["rules"] if x["severity"] != x["default_severity"]]
        r["message"] = (f"{r['name']} v{r['version']}: {len(r['rules'])} rule(s), {len(off)} switched off"
                        + (f" ({', '.join(off)})" if off else "") + f", {len(changed)} at a severity the firm set"
                        + (f" ({', '.join(changed)})" if changed else "") + ".")
        return r

    def _rule_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        enabled = inputs.get("enabled")
        if enabled is not None and not isinstance(enabled, bool):
            enabled = str(enabled).strip().lower() in ("true", "1", "yes", "on") if str(enabled).strip() else None
        return {"rule_id": inputs.get("rule_id"), "enabled": enabled, "severity": inputs.get("severity") or None, "reason": inputs.get("reason")}

    async def set_compliance_rule(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import rulebook
        from app.models.identity import User

        try:
            result = await rulebook.set_rule(self.session, await self._firm(), actor=await self.session.get(User, self.user_id), **self._rule_args(inputs))
        except rulebook.RulebookError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Rule changed."
        return result

    async def _rule_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import rulebook

        try:
            p = await rulebook.prepare_rule(self.session, await self._firm(), **self._rule_args(inputs))
        except rulebook.RulebookError as exc:
            raise ExecutorError(str(exc))

        def state(s: dict) -> str:
            return f"{'Checked' if s['enabled'] else 'Not checked'} · {s['severity']}: {rulebook.SEVERITY_EFFECT[s['severity']]}" if s["enabled"] else "Not checked"
        r = p["rule"]
        return [("Rule", f"{r.code} · {r.title}"), ("Law", r.citation), ("Framework", f"{p['framework'].name} v{p['framework'].version}"),
                ("Now", state(p["now"])), ("Becomes", state(p["after"])), ("Applies to", ", ".join(r.applies_to).replace("*", "every agent")),
                ("Failed in the last 90 days", str(p["fired"])), ("Reason", p["reason"])]

    async def set_agent_control(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import rulebook
        from app.models.identity import User

        try:
            result = await rulebook.set_setting(self.session, await self._firm(), actor=await self.session.get(User, self.user_id),
                                                key=inputs.get("key"), value=inputs.get("value"), reason=inputs.get("reason"))
        except rulebook.RulebookError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Control changed."
        return result

    async def _control_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import markets, rulebook

        firm = await self._firm()
        try:
            p = rulebook.prepare_setting(firm, role=self.role, key=inputs.get("key"), value=inputs.get("value"), reason=inputs.get("reason"))
        except rulebook.RulebookError as exc:
            raise ExecutorError(str(exc))
        kind = rulebook.SETTINGS[p["key"]][1]
        say = markets.money_for(firm)

        def shown(v) -> str:
            if kind == "bool":
                return "On" if v else "Off"
            if kind == "share":
                return f"{float(v or 0):.0%}"
            if kind == "money":
                return "None on file" if v is None else say(float(v))
            if kind == "list":
                return ", ".join(v or []) or "Nothing"
            if kind == "text":
                return v or "Not set"
            return f"{v:,}" if isinstance(v, (int, float)) else str(v)
        out = [("Control", p["label"]), ("Now", shown(p["now"])), ("Becomes", shown(p["after"])), ("Reason", p["reason"])]
        if p.get("applies_to"):       # B-815: whom the control reaches, where that is not every client
            out.insert(1, ("Applies to", p["applies_to"]))
        if p["key"] in ("access_log_retention", "access_log_retention_source"):       # B-636: a statement, never a deletion
            out.append(("Effect", "Removes nothing · no record is deleted · enforced by nothing"))
        return out

    async def read_autonomy_policies(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import autonomy

        result = await autonomy.for_firm(self.session, await self._firm())
        result["message"] = ("; ".join(f"{p['agent']} ({p['mandate_type'] or 'all mandates'}): {p['tier']}"
                                       + (f", capped to {p['effective_tier']} by the licence" if p["effective_tier"] != p["tier"] else "")
                                       for p in result["policies"]) or "No policies: every agent runs at its configured tier.")
        return result

    def _autonomy_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        import json

        raw = inputs.get("guardrails")
        if isinstance(raw, str) and raw.strip():
            try:
                raw = json.loads(raw)
            except ValueError:
                raise ExecutorError("guardrails must be a JSON object, e.g. {\"max_trade_value\": 250000}.")
        return {"agent_key": inputs.get("agent_key"), "mandate_type": inputs.get("mandate_type"), "tier": inputs.get("tier"),
                "guardrails": raw if isinstance(raw, dict) else None, "reason": inputs.get("reason")}

    async def set_autonomy_policy(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import autonomy
        from app.models.identity import User

        # The gateway checks the catalogue's roles; this re-checks, as the other tools that change a control do.
        if self.role != UserRole.ADMIN:
            raise ExecutorError("An agent's tier is set by an admin; compliance reads it.")
        try:
            result = await autonomy.set_policy(self.session, await self._firm(), actor=await self.session.get(User, self.user_id),
                                               **self._autonomy_args(inputs))
        except autonomy.AutonomyError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Policy changed."
        return result

    async def _autonomy_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import autonomy, markets
        from app.core import decision_rights

        if self.role != UserRole.ADMIN:
            raise ExecutorError("An agent's tier is set by an admin; compliance reads it.")
        try:
            p = await autonomy.prepare_set(self.session, await self._firm(), **self._autonomy_args(inputs))
        except autonomy.AutonomyError as exc:
            raise ExecutorError(str(exc))
        was = autonomy.TIER_WORDS.get(str(p["existing"].tier)) if p["existing"] else f"No policy: its default, {p['fallback'].replace('_', ' ')}"
        to = (f"No policy: back to its default, {p['fallback'].replace('_', ' ')}" if p["tier"] == "default" else autonomy.TIER_WORDS[p["tier"]])
        say = markets.money_for(await self._firm())
        words = {"max_trade_value": lambda v: f"Orders over {say(v)} wait for a person",
                 "requires_compliance": lambda v: "Every proposal waits for a person"}
        rails = "; ".join(words[k](v) for k, v in p["guardrails"].items() if v and k in words) or "None"
        moves = decision_rights.moves_the_book(p["agent_key"]) or decision_rights.moves_client_cash(p["agent_key"])
        return [("Agent", p["agent"]), ("Mandates", p["mandate_type"] or "All mandate types"), ("Now", was), ("Becomes", to),
                ("Guardrails", rails if p["tier"] != "default" else None),
                ("The policy removed", "Kept on record, marked with this reason" if p["tier"] == "default" else None),
                ("Runs a person starts", "Still stop at a proposal: this agent moves a client's book or cash" if moves and p["tier"] == "tier_3" else None),
                ("Reason", p["reason"])]

    async def read_my_day(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import advisers
        from app.models.identity import User

        user = await self.session.get(User, self.user_id)
        d = await advisers.day(self.session, await self._firm(), user)
        if d["scope"] == "yours" and not d["households"]:
            d["message"] = f"No households are assigned to you; {d['unassigned']} at the firm have no adviser on file."
        else:
            d["message"] = (f"{d['waiting']['count']} waiting on you, {d['due']['count']} due this week ({d['due']['overdue']} overdue), "
                            f"{d['money']['count']} money item(s) waiting, {d['meetings']['count']} meeting(s) with "
                            f"{d['meetings']['briefed']} briefed; across {d['households']} household(s)"
                            + (" assigned to you." if d["scope"] == "yours" else " at the firm.")
                            + (f" Not counted as due: {d['due']['unrecorded_meetings']} meeting(s) held and not recorded as a review or not, "
                               f"and {d['due']['no_review_on_record']} household(s) with no review on record, which does not mean none was held."
                               if d["due"]["unrecorded_meetings"] or d["due"]["no_review_on_record"] else ""))
        return d

    async def read_advisers(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import advisers

        result = await advisers.for_firm(self.session, self.firm_id)
        result["message"] = ("; ".join(f"{a['name']}: {a['households']}" for a in result["advisers"]) or "No advisers.") + f"; {result['unassigned']} unassigned."
        return result

    async def assign_adviser(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import advisers
        from app.models.identity import User

        try:
            result = await advisers.assign(self.session, self.firm_id, actor=await self.session.get(User, self.user_id),
                                           household_ids=self._household_list(inputs.get("household_ids")),
                                           adviser=inputs.get("adviser"), reason=inputs.get("reason"))
        except advisers.AdviserError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Assigned."
        return result

    async def _adviser_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import advisers

        try:
            p = await advisers.prepare_assign(self.session, self.firm_id, household_ids=self._household_list(inputs.get("household_ids")),
                                              adviser=inputs.get("adviser"), reason=inputs.get("reason"))
        except advisers.AdviserError as exc:
            raise ExecutorError(str(exc))
        hs = p["households"]
        was = sorted({v or "Unassigned" for v in p["from"].values()})
        return [("Households", f"{len(hs)}: " + ", ".join(h.name for h in hs[:5]) + ("…" if len(hs) > 5 else "")),
                ("Adviser", p["to"].full_name if p["to"] else "None: unassigned"), ("Currently", ", ".join(was)), ("Reason", p["reason"])]

    async def read_repapering(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import repapering

        result = await repapering.for_firm(self.session, self.firm_id,
                                           campaign_id=_parse_uuid(inputs["campaign_id"], "campaign_id") if inputs.get("campaign_id") else None)
        result["message"] = "; ".join(f"{c['name']}: {c['ready']} of {c['total']} ready" for c in result["campaigns"]) or "No campaigns."
        return result

    async def start_repapering(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import repapering

        try:
            result = await repapering.start(self.session, self.firm_id, by=await self._shelf_user(), name=inputs.get("name"), change_type=inputs.get("change_type"),
                                            document=inputs.get("document"), household_ids=self._household_list(inputs.get("household_ids")))
        except repapering.RepaperingError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Started."
        return result

    async def _repapering_start_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import repapering

        try:
            r = await repapering.prepare_campaign(self.session, self.firm_id, name=inputs.get("name"), change_type=inputs.get("change_type"),
                                                  document=inputs.get("document"), household_ids=self._household_list(inputs.get("household_ids")))
        except repapering.RepaperingError as exc:
            raise ExecutorError(str(exc))
        rule = r["rule"]
        consent = (f"Negative: silence for {rule['notice_days']} days after sending is consent" if rule["consent"] == "negative"
                   else "Affirmative: only a signed answer counts")
        return [("Campaign", r["name"]), ("Change", rule["label"]), ("Consent", consent), ("Table", "The firm's" if rule["set_by_firm"] else "The platform's"),
                ("Households", f"{len(r['households'])}: " + ", ".join(h.name for h in r["households"][:5]) + ("…" if len(r["households"]) > 5 else "")),
                ("Document", r["document"])]

    async def record_repapering(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import repapering

        try:
            result = await repapering.record_step(self.session, self.firm_id, by=await self._shelf_user(),
                                                  campaign_id=_parse_uuid(inputs.get("campaign_id") or "", "campaign_id"), action=inputs.get("action"),
                                                  evidence=inputs.get("evidence"), on=self._exit_day(inputs.get("on"), "on"),
                                                  household_ids=self._household_list(inputs.get("household_ids")))
        except repapering.RepaperingError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded."
        return result

    async def _repapering_step_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from datetime import timedelta

        from app.aurea_core import firm_time, repapering
        from app.models.graph import Household

        try:
            r = await repapering.prepare_step(self.session, self.firm_id, campaign_id=_parse_uuid(inputs.get("campaign_id") or "", "campaign_id"),
                                              action=inputs.get("action"), evidence=inputs.get("evidence"), on=self._exit_day(inputs.get("on"), "on"),
                                              household_ids=self._household_list(inputs.get("household_ids")))
        except repapering.RepaperingError as exc:
            raise ExecutorError(str(exc))
        c = r["campaign"]
        names = [(await self.session.get(Household, a.household_id)).name for a in r["answers"]]
        effect = (f"The notice period runs to {firm_time.spoken(r['on'] + timedelta(days=c.notice_days))}" if r["action"] == "sent" and c.notice_days
                  else "Signatures are now awaited" if r["action"] == "sent"
                  else "Ready to convert" if r["action"] == "consented"
                  else "Kept off the conversion" if r["action"] == "objected" else "Silence is not consent for these: they need another notice or a signature")
        return [("Campaign", c.name), ("Action", r["action"].capitalize()), ("On", firm_time.spoken(r["on"])),
                ("Households", ", ".join(names) or None), ("Evidence", r["evidence"]), ("Effect", effect)]

    async def rate_aml_risk(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import aml_risk

        try:
            result = await aml_risk.record_rating(self.session, _parse_uuid(inputs.get("case_id") or "", "case_id"), firm_id=self.firm_id,
                                                  by=await self._shelf_user(), role=self.role, **self._risk_args(inputs))
        except aml_risk.AmlRiskError as exc:
            raise ExecutorError(str(exc))
        r = result["rating"]
        result["message"] = f"Rated {r['band']} (the model said {r['model_band']}, score {result['score']:.0f}). Next review {r['next_review_on']}."
        return result

    async def _risk_rating_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import aml_risk

        try:
            r = await aml_risk.prepare_rating(self.session, _parse_uuid(inputs.get("case_id") or "", "case_id"), firm_id=self.firm_id,
                                              role=self.role, **self._risk_args(inputs))
        except aml_risk.AmlRiskError as exc:
            raise ExecutorError(str(exc))
        c = aml_risk.CONSEQUENCES[r["band"]]
        return [("Case", r["case"].prospect_name), ("Score", f"{r['score']:.0f} of 100, model {aml_risk.MODEL_VERSION}"),
                ("Factors", "; ".join(f"{f['why']} {f['points']:.0f}" for f in r["factors"] if f["points"]) or "None scored"),
                ("Model says", r["model_band"].capitalize()), ("Rating", r["band"].capitalize() + (" (override)" if r["override"] else "")),
                ("Override reason", r["reason"] if r["override"] else None),
                ("Paths", "; ".join(f"{p['path'].replace('_', ' ')}: {', '.join(p['requires'])}" for p in r["paths"]) or None),
                ("Due diligence", c["due_diligence"]), ("Approver", c["approver"]), ("Review", f"Every {aml_risk.REVIEW_MONTHS[r['band']]} months")]

    async def read_aml_reviews(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import aml_review

        try:
            if inputs.get("case_id"):
                result = await aml_review.for_case(self.session, _parse_uuid(inputs["case_id"], "case_id"), firm_id=self.firm_id)
            else:
                result = await aml_review.for_firm(self.session, self.firm_id)
        except aml_review.AmlReviewError as exc:
            raise ExecutorError(str(exc))
        s = result["summary"]
        result["message"] = (f"{s['open']} hit(s) open, {s['awaiting_confirmation']} true match(es) waiting for a second reviewer, {s['qa_due']} due for QA; "
                             f"{s['edd_pending']} EDD file(s) awaiting sign-off, {s['edd_declined']} declined.")
        return result

    def _screening_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"hit": inputs.get("hit"), "kind": inputs.get("kind"), "decision": inputs.get("decision"), "rationale": inputs.get("rationale")}

    def _edd_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        evidence = {}
        for line in inputs.get("evidence") or []:
            key, _, source = str(line).partition(":")
            if key.strip() and source.strip():
                evidence[key.strip().lower().replace(" ", "_")] = source.strip()
        return {"wealth_type": inputs.get("wealth_type"), "evidence": evidence, "conclusion": inputs.get("conclusion"),
                "decision": inputs.get("decision"), "rationale": inputs.get("rationale")}

    async def record_screening_decision(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import aml_review

        try:
            result = await aml_review.record_decision(self.session, _parse_uuid(inputs.get("party_id") or "", "party_id"), firm_id=self.firm_id,
                                                      by=await self._shelf_user(), role=self.role, **self._screening_args(inputs))
        except aml_review.AmlReviewError as exc:
            raise ExecutorError(str(exc))
        s = result["summary"]
        result["message"] = f"Recorded. On this case: {s['open']} hit(s) open, {s['awaiting_confirmation']} waiting for a second reviewer."
        return result

    async def sign_off_edd(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import aml_review

        try:
            result = await aml_review.record_edd(self.session, _parse_uuid(inputs.get("case_id") or "", "case_id"), firm_id=self.firm_id,
                                                 by=await self._shelf_user(), role=self.role, **self._edd_args(inputs))
        except aml_review.AmlReviewError as exc:
            raise ExecutorError(str(exc))
        edd = result["edd"][0] if result["edd"] else {}
        result["message"] = f"Recorded. EDD on {result.get('case')} is now {str(edd.get('edd_status', '')).replace('_', ' ')}."
        return result

    async def _aml_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import aml_review

        try:
            if tool_key == "record_screening_decision":
                r = await aml_review.prepare_decision(self.session, _parse_uuid(inputs.get("party_id") or "", "party_id"), firm_id=self.firm_id,
                                                      by=await self._shelf_user(), role=self.role, **self._screening_args(inputs))
                h = r["hit"]
                effect = {("disposition", "true_match"): "Waits for a second reviewer in compliance",
                          ("disposition", "false_positive"): "Clears this hit; it may be sampled for QA",
                          ("disposition", "needs_info"): "The hit stays open",
                          ("confirmation", "confirmed"): "Stops the case" if h.get("category") == "sanctions" else "Opens enhanced due diligence",
                          ("confirmation", "rejected"): "Reopens the hit",
                          ("qa", "agree"): "The false positive stands", ("qa", "overturn"): "Reopens the hit"}[(r["kind"], r["decision"])]
                dob = (h.get("discriminators") or {}).get("dob")
                return [("Case", r["case"].prospect_name), ("Party", f"{r['party'].legal_name} · {r['party'].role.replace('_', ' ')}"),
                        ("Hit", f"{str(h.get('category')).replace('_', ' ')} · {h.get('matched_name')} · score {h.get('score')}"),
                        ("Date of birth", dob if dob and dob != "unknown" else None), ("Was", r["was"].replace("_", " ")),
                        ("Decision", f"{r['kind'].capitalize()}: {r['decision'].replace('_', ' ')}"), ("Effect", effect), ("Reason", r["rationale"])]
            r = await aml_review.prepare_edd(self.session, _parse_uuid(inputs.get("case_id") or "", "case_id"), firm_id=self.firm_id, role=self.role,
                                             **self._edd_args(inputs))
            effect = {"approve": "Completes EDD", "decline": "The account does not open", "more_info": "EDD stays pending"}[r["decision"]]
            return [("Case", r["case"].prospect_name), ("Risk", (r["tier"] or "not rated").capitalize()), ("Decision", r["decision"].replace("_", " ").capitalize()),
                    ("Wealth", r["wealth_type"].replace("_", " ") if r["wealth_type"] != "unstated" else None),
                    ("Sources", "; ".join(f"{k.replace('_', ' ')}: {v}" for k, v in r["evidence"].items()) or None),
                    ("Conclusion", r["conclusion"].replace("_", " ")), ("Effect", effect), ("Reason", r["rationale"])]
        except aml_review.AmlReviewError as exc:
            raise ExecutorError(str(exc))

    async def read_client_exits(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import exits, markets

        if inputs.get("household_id"):
            household_id = _parse_uuid(inputs["household_id"], "household_id")
            result = await exits.for_household(self.session, household_id, firm_id=self.firm_id)
            if result is None:
                raise ExecutorError(f"Household {household_id} not found or access denied")
        else:
            result = await exits.for_firm(self.session, self.firm_id)
        s = result["summary"]
        say = markets.money_for(await self._firm())
        result["message"] = (f"{s['departures']} client(s) leaving and {s['estates']} estate(s) open, {say(s['value_open'])} between them. "
                             f"{say(s['stayed_at_firm'])} has stayed at the firm and {say(s['left_firm'])} has left. "
                             "None on file means none has been recorded here.")
        return result

    @staticmethod
    def _exit_day(value: Any, name: str):
        from datetime import date as _date

        if value in (None, ""):
            return None
        try:
            return _date.fromisoformat(str(value)[:10])
        except ValueError:
            raise ExecutorError(f"{name} must be a date, YYYY-MM-DD.")

    def _departure_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"notice_date": self._exit_day(inputs.get("notice_date"), "notice_date"), "reason": inputs.get("reason"),
                "source_document": inputs.get("source_document"), "receiving_institution": inputs.get("receiving_institution"),
                "mandate_id": _parse_uuid(inputs["mandate_id"], "mandate_id") if inputs.get("mandate_id") else None}

    def _death_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"date_of_death": self._exit_day(inputs.get("date_of_death"), "date_of_death"),
                "source_document": inputs.get("source_document"), "executor": inputs.get("executor")}

    def _transfer_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        share = inputs.get("share_pct")
        try:
            share = float(share) / 100 if share not in (None, "") else None
        except (TypeError, ValueError):
            raise ExecutorError("share_pct must be a number.")
        return {"to_party": inputs.get("to_party"), "transfer_date": self._exit_day(inputs.get("transfer_date"), "transfer_date"),
                "source_document": inputs.get("source_document"), "share": share,
                "to_account_id": _parse_uuid(inputs["to_account_id"], "to_account_id") if inputs.get("to_account_id") else None}

    async def _exit_write(self, write) -> dict[str, Any]:
        """Run a write under the person's name, and answer with the record as it now stands."""
        from app.aurea_core import exits
        from app.models.identity import User

        user = await self.session.get(User, self.user_id)
        try:
            row = await write(exits, user.email if user else "unknown")
        except exits.ExitError as exc:
            raise ExecutorError(str(exc))
        return await exits.view_of(self.session, row.exit_id if hasattr(row, "exit_id") else row.id, firm_id=self.firm_id)

    async def start_client_departure(self, inputs: dict[str, Any]) -> dict[str, Any]:
        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        args = self._departure_args(inputs)
        result = await self._exit_write(lambda e, by: e.start_departure(self.session, household_id, firm_id=self.firm_id, by=by, **args))
        result["message"] = f"{result['household']} is recorded as leaving. Their mandates are on hold, and nothing has moved."
        return result

    async def record_client_death(self, inputs: dict[str, Any]) -> dict[str, Any]:
        person_id = _parse_uuid(inputs.get("person_id") or "", "person_id")
        args = self._death_args(inputs)
        result = await self._exit_write(lambda e, by: e.record_death(self.session, person_id, firm_id=self.firm_id, by=by, **args))
        result["message"] = f"An estate is open for {result['person']}, and trading has stopped on their mandates."
        return result

    async def record_executor(self, inputs: dict[str, Any]) -> dict[str, Any]:
        exit_id = _parse_uuid(inputs.get("exit_id") or "", "exit_id")
        result = await self._exit_write(lambda e, by: e.record_executor(
            self.session, exit_id, firm_id=self.firm_id, by=by, executor=inputs.get("executor"), source_document=inputs.get("source_document")))
        result["message"] = f"{result['executor']} is on file for the estate of {result['person']}."
        return result

    async def record_account_transfer(self, inputs: dict[str, Any]) -> dict[str, Any]:
        exit_id = _parse_uuid(inputs.get("exit_id") or "", "exit_id")
        account_id = _parse_uuid(inputs.get("account_id") or "", "account_id")
        args = self._transfer_args(inputs)
        result = await self._exit_write(lambda e, by: e.record_transfer(self.session, exit_id, account_id, firm_id=self.firm_id, by=by, **args))
        c = result["checks"]
        result["message"] = f"Recorded. {c['accounts_open']} of {c['accounts']} account(s) still open."
        return result

    async def close_client_exit(self, inputs: dict[str, Any]) -> dict[str, Any]:
        exit_id = _parse_uuid(inputs.get("exit_id") or "", "exit_id")
        result = await self._exit_write(lambda e, by: e.close(self.session, exit_id, firm_id=self.firm_id, by=by))
        result["message"] = f"Closed. {result['household']}'s accounts and mandates on this have ended."
        return result

    async def withdraw_client_exit(self, inputs: dict[str, Any]) -> dict[str, Any]:
        exit_id = _parse_uuid(inputs.get("exit_id") or "", "exit_id")
        result = await self._exit_write(lambda e, by: e.cancel(self.session, exit_id, firm_id=self.firm_id, by=by, reason=inputs.get("reason")))
        result["message"] = f"Withdrawn. The hold is off {result['household']}'s mandates."
        return result

    async def _exit_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What each exit card names, refused for the reasons doing it would be refused."""
        from app.aurea_core import exits, firm_time, markets

        firm = await self._firm()
        say = markets.money_for(firm)

        def book_rows(book: dict) -> list[tuple[str, Any]]:
            gaps = [p["symbol"] for a in book["accounts"] for p in a["positions"] if p["value"] is None]
            return [("Accounts", ", ".join(a["name"] for a in book["accounts"]) or "None"),
                    ("Value then", say(book["total"])), ("No real price", ", ".join(gaps) or None)]

        try:
            if tool_key == "start_client_departure":
                r = await exits.prepare_departure(self.session, _parse_uuid(inputs.get("household_id") or "", "household_id"),
                                                  firm_id=self.firm_id, **self._departure_args(inputs))
                return [("Client", r["household"].name), ("Scope", "Whole household" if r["whole"] else r["mandates"][0].name),
                        ("Notice", firm_time.spoken(r["day"])), *book_rows(r["book"]), ("Reason", r["reason"]),
                        ("Going to", r["receiving"]), ("Document", r["document"]), ("Hold", "May sell, may not buy. The rebalancer stops")]
            if tool_key == "record_client_death":
                r = await exits.prepare_death(self.session, _parse_uuid(inputs.get("person_id") or "", "person_id"),
                                              firm_id=self.firm_id, **self._death_args(inputs))
                return [("Person", r["person"].full_name), ("Date of death", firm_time.spoken(r["day"])), *book_rows(r["book"]),
                        ("Document", r["document"]), ("Executor", r["executor"] or "None on file"),
                        ("Hold", "May sell, may not buy" if r["executor"] else "No trading until an executor is on file")]
            if tool_key == "record_executor":
                r = await exits.prepare_executor(self.session, _parse_uuid(inputs.get("exit_id") or "", "exit_id"), firm_id=self.firm_id,
                                                 executor=inputs.get("executor"), source_document=inputs.get("source_document"))
                return [("Estate of", r["person"].full_name if r["person"] else None), ("Executor", r["executor"]), ("Document", r["document"]),
                        ("Hold", "May then sell, may not buy")]
            if tool_key == "record_account_transfer":
                r = await exits.prepare_transfer(self.session, _parse_uuid(inputs.get("exit_id") or "", "exit_id"),
                                                 _parse_uuid(inputs.get("account_id") or "", "account_id"), firm_id=self.firm_id,
                                                 **self._transfer_args(inputs))
                lines = [f"{float(m['quantity']):g} {m['instrument'].symbol}" for m in r["moves"]]
                footing = {"designation": "Beneficiary designation", "estate": "Through the estate", "survivor": "Joint survivor", "departure": None}
                return [("Account", r["account"].name), ("To", r["to_party"]), ("Stays at the firm", r["to_account"].name if r["to_account"] else None),
                        ("Footing", footing[r["footing"]]), ("Share", f"{r['share']:.1%}"), ("Date", firm_time.spoken(r["day"])),
                        ("Positions", "; ".join(lines) or None), ("Cash", say(float(r["cash"])) if r["cash"] > 0 else None), ("Value", say(float(r["value"]))),
                        ("No real price", ", ".join(r["unpriced"]) or None),
                        ("Basis", {"stepped_up": "Steps up to the value at death", "carried": "Carried over", "left_firm": None}[r["basis"]]),
                        ("Account then", "Closes" if r["last"] else None), ("Document", r["document"])]
            if tool_key == "close_client_exit":
                r = await exits.prepare_close(self.session, _parse_uuid(inputs.get("exit_id") or "", "exit_id"), firm_id=self.firm_id)
                row = r["exit"]
                return [("Client", r["household"].name if r["household"] else None), ("Kind", "Estate" if row.kind == "death" else "Departure"),
                        ("Accounts closing", ", ".join(a.name for a in r["accounts"]) or "None"), ("Mandates ending", str(len(row.mandates or []))),
                        ("Household", "Leaves the client list" if row.whole_household else None)]
            r = await exits.prepare_cancel(self.session, _parse_uuid(inputs.get("exit_id") or "", "exit_id"), firm_id=self.firm_id, reason=inputs.get("reason"))
            row = r["exit"]
            return [("Client", r["household"].name if r["household"] else None), ("Kind", "Estate" if row.kind == "death" else "Departure"),
                    ("Date of death cleared", r["person"].full_name if r["person"] else None), ("Reason", r["reason"]),
                    ("Hold", "Comes off these mandates")]
        except exits.ExitError as exc:
            raise ExecutorError(str(exc))

    async def read_ips_monitoring(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import ips

        if inputs.get("mandate_id"):
            mandate_id = _parse_uuid(inputs["mandate_id"], "mandate_id")
            result = await ips.for_mandate(self.session, mandate_id, firm_id=self.firm_id)
            if result is None:
                raise ExecutorError(f"Mandate {mandate_id} not found or access denied")
            unread = (f" Not assessed from what is on file: {', '.join(x['label'] for x in result['unassessed'])}."
                      if result["unassessed"] else "")
            result["message"] = (f"{result['mandate']}: {result['status']}, {len(result['findings'])} term(s) outside IPS "
                                 f"version {result['ips']['version']}.{unread}" if result["ips"]
                                 else f"{result['mandate']}: no IPS recorded here, so it is measured against its model.")
            await self._attach_restriction_cost(result, mandate_id)
            return result
        if inputs.get("household_id"):
            household_id = _parse_uuid(inputs["household_id"], "household_id")
            result = await ips.for_household(self.session, household_id, firm_id=self.firm_id)
            if result is None:
                raise ExecutorError(f"Household {household_id} not found or access denied")
        else:
            result = await ips.for_firm(self.session, self.firm_id)
        s = result["summary"]
        result["message"] = (f"{s['mandates']} mandate(s): {s['breach']} in breach of their IPS, {s['excepted']} with an "
                             f"accepted exception, {s['within']} within, {s['not_assessed']} not assessed, and {s['no_ips']} "
                             f"with no IPS recorded here, measured against their model.")
        return result

    @staticmethod
    def _ips_percent(value: Any, name: str) -> float | None:
        if value is None or value == "":
            return None
        try:
            return float(value) / 100
        except (TypeError, ValueError):
            raise ExecutorError(f"{name} must be a number.")

    def _ips_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """The tool's percentages and 'equity 60' pairs as the fractions the record holds."""
        targets = None
        if inputs.get("targets"):
            targets = {}
            for item in inputs["targets"]:
                parts = str(item).replace(":", " ").replace("=", " ").replace("%", " ").split()
                if len(parts) != 2:
                    raise ExecutorError(f"A target is a class and a percentage, like 'equity 60', not '{item}'.")
                targets[parts[0]] = self._ips_percent(parts[1], parts[0])
        return {"accepted_on": self._review_day(inputs.get("accepted_on"), "accepted_on"), "document": inputs.get("document"),
                "targets": targets, "drift_band": self._ips_percent(inputs.get("drift_band"), "drift_band"),
                "max_position": self._ips_percent(inputs.get("max_position"), "max_position"),
                "min_cash": self._ips_percent(inputs.get("min_cash"), "min_cash"),
                "restricted": inputs.get("restricted"), "reason": inputs.get("reason"), "bands": inputs.get("bands"),
                "sleeve_limits": inputs.get("sleeve_limits"), "credit_floor": inputs.get("credit_floor")}

    async def record_ips(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import ips
        from app.models.identity import User

        if self.role != UserRole.ADVISER:
            raise ExecutorError("Only an adviser records an IPS.")
        mandate_id = _parse_uuid(inputs.get("mandate_id"), "mandate_id")
        user = await self.session.get(User, self.user_id)
        try:
            result = await ips.record(self.session, mandate_id, firm_id=self.firm_id, by=user.email if user else "unknown",
                                      role=str(self.role), **self._ips_args(inputs))
        except ips.IpsError as exc:
            raise ExecutorError(str(exc))
        result["message"] = f"Recorded version {result['version']} of the IPS for {result['mandate']}: {result['status']}."
        await self._attach_restriction_cost(result, mandate_id)
        return result

    async def _ips_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What the IPS Confirm card names, refused for the reasons recording would be refused."""
        from app.aurea_core import firm_time, ips, ips_sleeves

        def share(value: float | None) -> str | None:
            return f"{value:.1%}" if value is not None else None

        mandate_id = _parse_uuid(inputs.get("mandate_id"), "mandate_id")
        try:
            r = await ips.prepare_record(self.session, mandate_id, firm_id=self.firm_id, **self._ips_args(inputs))
        except ips.IpsError as exc:
            raise ExecutorError(str(exc))
        return [("Mandate", r["mandate"].name), ("Version", r["version"]), ("Accepted on", firm_time.spoken(r["accepted_on"])),
                ("Document", r["document"]),
                ("Targets", ", ".join(f"{c.replace('_', ' ')} {w:.1%}" for c, w in r["targets"].items())),
                ("Band", f"±{r['drift_band']:.1%}"), ("Largest holding", share(r["max_position"])),
                ("Cash floor", share(r["min_cash"])), ("Restricted", ", ".join(r["restricted"]) or None),
                *ips_sleeves.card_rows(r),
                # Screens and substitutes are carried over: record_overlay_terms changes them (B-442).
                ("Screens required", ", ".join(x["screen"].replace("_", " ") for x in r["required_screens"] or []) or None),
                ("Substitutes", ", ".join(f"{x['buy_symbol']} for {x['for_symbol']}" for x in r["substitutions"] or []) or None),
                ("Reason", r["reason"])]

    async def read_reconciliation(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import reconciliation

        result = await reconciliation.overview(self.session, self.firm_id)
        s = result["summary"]
        parts = [f"{s['accounts']} account(s): {s['reconciled']} reconciled, {s['breaks']} with breaks, "
                 f"{s['stale_statement']} on a statement older than {s['fresh_within_days']} days, "
                 + (f"{s['partial']} only partly compared (statement files speak to some holdings), " if s["partial"] else "")
                 + f"{s['no_statement']} with no custodian statement on file"]
        if s["open_breaks"]:
            parts.append(f"{s['open_breaks']} open break(s)")
        if s["set_aside_breaks"]:
            parts.append(f"{s['set_aside_breaks']} difference(s) set aside by a person, still on the record")
        result["message"] = "; ".join(parts) + "."
        return result

    @staticmethod
    def _statement_day(inputs: dict[str, Any]):
        from datetime import date as _date

        try:
            return _date.fromisoformat(str(inputs.get("as_of") or ""))
        except ValueError:
            raise ExecutorError("as_of must be a date, YYYY-MM-DD.")

    async def _recon_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What a reconciliation Confirm card names, refused for the reasons doing it would be refused."""
        from app.aurea_core import firm_time, markets, reconciliation

        firm = await self._firm()
        say = markets.money_for(firm)
        try:
            if tool_key == "import_custody_statement":
                as_of = self._statement_day(inputs)
                r = await reconciliation.prepare_statement(
                    self.session, self.firm_id, account_id=_parse_uuid(inputs.get("account_id"), "account_id"), as_of=as_of,
                    positions=inputs.get("positions"), cash_balance=inputs.get("cash_balance"),
                    source_document=inputs.get("source_document") or "")
                held = ", ".join(f"{s} {float(q):g}" for s, q in r["cleaned"].items())
                return [("Account", r["account"].name), ("Custodian", r["account"].custodian), ("As at", firm_time.spoken(as_of)),
                        ("Positions", f"{len(r['cleaned'])}: {held}" if r["cleaned"] else "None"),
                        ("Cash", say(float(r["cash"])) if r["cash"] is not None else "Not on the statement"),
                        ("Document", (inputs.get("source_document") or "").strip())]
            action = str(inputs.get("action") or "").strip().lower()
            r = await reconciliation.prepare_resolution(self.session, self.firm_id, _parse_uuid(inputs.get("break_id"), "break_id"),
                                                        action=action, note=inputs.get("note"))
            b = r["break"]
            cash = b.symbol is None
            show = (lambda v: say(float(v))) if cash else (lambda v: f"{float(v):g}")
            return [("Break", b.symbol or "Cash"), ("Account", r["account"].name if r["account"] else None),
                    ("Book", show(b.book_value)), ("Custodian", show(b.custodian_value)), ("Difference", show(b.difference)),
                    ("Decision", {"explained": "Accept as explained", "escalated": "Escalate to the custodian",
                                  "dismissed": "Set aside", "resolved": "Mark as fixed"}[action]),
                    ("Reason", r["note"])]
        except reconciliation.ReconciliationError as exc:
            raise ExecutorError(str(exc))

    async def import_custody_statement(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import reconciliation
        from app.models.identity import User

        if self.role not in (UserRole.OPERATIONS, UserRole.PORTFOLIO_TEAM):
            raise ExecutorError("Importing a custodian statement is for operations and the portfolio team.")
        as_of = self._statement_day(inputs)
        user = await self.session.get(User, self.user_id)
        try:
            result = await reconciliation.import_statement(
                self.session, self.firm_id, account_id=_parse_uuid(inputs.get("account_id"), "account_id"),
                as_of=as_of, positions=inputs.get("positions"), cash_balance=inputs.get("cash_balance"),
                source_document=inputs.get("source_document") or "",
                imported_by=user.email if user else "unknown")
        except reconciliation.ReconciliationError as exc:
            raise ExecutorError(str(exc))
        b = result["breaks"]
        result["message"] = (
            f"Compared {result['positions_compared']} position(s) on "
            f"{result['household'] + ' · ' if result.get('household') else ''}{result['account']} as at {result['as_of']}: "
            f"{result['positions_matched']} matched; cash {result['cash'].replace('_', ' ')}. "
            f"{b['opened']} break(s) opened, {b['refreshed']} refreshed, {b['cleared']} cleared; "
            f"{b['open']} open on this account.")
        return result

    async def resolve_recon_break(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import reconciliation
        from app.models.identity import User

        if self.role not in (UserRole.OPERATIONS, UserRole.PORTFOLIO_TEAM):
            raise ExecutorError("Acting on a reconciliation break is for operations and the portfolio team.")
        user = await self.session.get(User, self.user_id)
        try:
            result = await reconciliation.resolve_break(
                self.session, self.firm_id, _parse_uuid(inputs.get("break_id"), "break_id"),
                action=str(inputs.get("action") or "").strip().lower(), note=inputs.get("note"),
                by=user.email if user else "unknown")
        except reconciliation.ReconciliationError as exc:
            raise ExecutorError(str(exc))
        result["message"] = f"The break is now {result['status']} (it was {result['was']})."
        return result

    async def read_billing(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import billing_views
        from app.models.graph import Household

        if inputs.get("household_id"):
            household_id = _parse_uuid(inputs["household_id"], "household_id")
            household = await self.session.get(Household, household_id)
            if household is None or household.firm_id != self.firm_id:
                raise ExecutorError(f"Household {household_id} not found or access denied")
            result = await billing_views.household_invoices(self.session, self.firm_id, household_id)
            result.update({"scope": "household", "household_name": household.name,
                           "open_run": None, "exceptions": None})
            n = len(result["invoices"])
            result["message"] = (f"{household.name} has no invoices yet." if n == 0 else
                                 f"{n} invoice(s)/credit note(s) for {household.name}.")
            return result

        result = await billing_views.overview(self.session, self.firm_id)
        ex, terms = result["exceptions"], result["fee_terms"]
        result.update({"scope": "firm", "invoices": result["open_run"]["invoices"] if result["open_run"] else []})
        unauthorised = sum(1 for i in ex["unpaid"] if i["debit_status"] == "no_authority")
        result["message"] = (
            ("A billing run is awaiting approval. " if result["open_run"] else "No billing run is waiting. ")
            + f"{len(ex['no_agreement'])} mandate(s) have no fee agreement on file, "
              f"{len(ex['held'])} bill(s) are held by a block, {len(ex['unpaid']) - unauthorised} issued bill(s) are unpaid "
              f"for lack of cash, {unauthorised} with no authority to debit fees on file, and "
              f"{len(ex['taken_without_gate'])} fee(s) already taken fail a check that now applies."
        )
        if any(terms.values()):
            result["message"] += (f" Fee terms: {terms['waiting']} change(s) waiting for a second person, {terms['to_rebill']} bill(s) to "
                                  f"credit and bill again pro rata, {terms['refunds_outstanding']} refund(s) outstanding.")
        return result

    async def explain_invoice(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import billing_views, gst, markets
        from app.models.billing import Invoice

        if inputs.get("invoice_id"):
            invoice_id = _parse_uuid(inputs["invoice_id"], "invoice_id")
        elif inputs.get("household_id"):
            household_id = _parse_uuid(inputs["household_id"], "household_id")
            latest = (await self.session.execute(
                select(Invoice).where(Invoice.firm_id == self.firm_id, Invoice.household_id == household_id,
                                      Invoice.kind == "invoice", Invoice.status != "void")
                .order_by(Invoice.period_end.desc(), Invoice.created_at.desc()))).scalars().first()
            if latest is None:
                raise ExecutorError("That household has no invoices to explain.")
            invoice_id = latest.id
        else:
            raise ExecutorError("Give an invoice_id or a household_id.")

        view = await billing_views.invoice_detail(self.session, self.firm_id, invoice_id)
        if view is None:
            raise ExecutorError(f"Invoice {invoice_id} not found or access denied")
        calc, val = view.get("calculation") or {}, (view.get("calculation") or {}).get("valuation") or {}
        said = lambda v: markets.money(v, view["currency"], dp=2)  # noqa: E731
        tax = (f" plus GST {said(view['tax_amount'])} ({said(view['total'])} in all; {gst.RATE_SAID})" if view["tax_amount"] is not None
               else " with no tax line (no GSTIN on file)" if (view.get("gst") or {}).get("state") == "no_gstin" else "")
        view["message"] = (
            f"{view['number'] or 'Draft'} for {view['household_name'] or view['mandate_name']}: "
            f"{said(view['amount'])}{tax} for {view['covered_from'] or view['period_start']} to "
            f"{view['covered_to'] or view['period_end']}, "
            f"on a balance of {said(calc.get('billable_value') or 0)} valued on {val.get('basis_date')} "
            f"(oldest price {val.get('oldest_price_date') or 'not recorded'}; a single snapshot, not an "
            f"average balance)."
        )
        return view

    async def _billing_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import billing_run, gst, markets

        r = await billing_run.what_would_bill(self.session, self.firm_id)
        if r["waiting"] is not None:
            return [("Awaiting approval", f"The run for {r['waiting'].as_of.isoformat()}"),
                    ("Effect", "No new run is drafted while that one is open")]
        amounts = "; ".join(markets.money(v, c, dp=2) for c, v in r["amounts"].items())
        tax = gst.status(await self._firm())
        said = (f"Added beside each fee at {tax['rate']:.0%} ({gst.RATE_SAID})" if tax["recorded"]
                else "No GSTIN on file: no tax line") if tax["applies"] else None
        return [("Bills", str(r["bills"])), ("To issue", amounts or "Nothing"), ("GST", said), ("Held by a block", str(r["blocked"])),
                ("Already billed", str(r["already_billed"])), ("No fee agreement", str(r["no_agreement"])),
                ("Effect", "Nothing is issued or taken until it is approved")]

    async def run_billing(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.atlas.base import Subject
        from app.atlas.runtime import AgentPausedError, run_agent
        from app.aurea_core import billing_run, billing_views
        from app.models.billing import BillingRun
        from app.models.enums import AgentKey
        from app.models.tenant import Firm

        firm = await self.session.get(Firm, self.firm_id)
        try:
            run = await run_agent(self.session, firm=firm, agent_key=AgentKey.BILLING,
                                  subject=Subject("firm", firm.id, firm.name), trigger="conversation")
        except AgentPausedError as exc:
            raise ExecutorError(str(exc))
        proposed = (await self.session.execute(
            select(BillingRun).where(BillingRun.agent_run_id == run.id))).scalars().first()
        if proposed is None:
            waiting = await billing_run.open_run(self.session, self.firm_id)
            reason = ("A billing run is already awaiting approval." if waiting else "Nothing is due to be billed.")
            view = await billing_views.run_view(self.session, waiting, with_invoices=True) if waiting else None
            return {"proposed": False, "reason": reason, "run": view, "message": reason,
                    "invoices": view["invoices"] if view else [], "fee_caps": (view or {}).get("fee_caps", [])}
        view = await billing_views.run_view(self.session, proposed, with_invoices=True)
        s = view["summary"]
        view_out = {"proposed": True, "run": view, "invoices": view["invoices"], "scope": "firm",
                    "open_run": view, "exceptions": {"no_agreement": s.get("no_agreement", []), "held": [], "unpaid": []},
                    "fee_caps": view.get("fee_caps", []),
                    "message": (f"Prepared a billing run: {s['invoices']} bill(s), {s['blocked']} held by a block, "
                                f"{s['amount_by_currency']}. Nothing is issued until operations or a branch leader "
                                "approves it.")}
        return view_out

    async def _invoice_to_credit(self, inputs: dict[str, Any]):
        from app.aurea_core import billing_run
        from app.core import decision_rights
        from app.models.billing import Invoice
        from app.models.enums import AgentKey

        invoice_id = _parse_uuid(inputs.get("invoice_id") or "", "invoice_id")
        reason = (inputs.get("reason") or "").strip()
        if not reason:
            raise ExecutorError("A reason is required to credit an invoice.")
        try:
            decision_rights.check(self.role, AgentKey.BILLING, "approve")
        except decision_rights.DecisionForbidden:
            raise ExecutorError("Crediting an invoice returns money that has already moved, so only "
                                "operations or a branch leader may do it.")
        inv = await self.session.get(Invoice, invoice_id)
        if inv is None or inv.firm_id != self.firm_id:
            raise ExecutorError(f"Invoice {invoice_id} not found or access denied")
        try:
            return inv, reason, billing_run.check_creditable(inv)
        except billing_run.BillingError as exc:
            raise ExecutorError(str(exc))

    async def _credit_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import billing_run, markets

        inv, reason, r = await self._invoice_to_credit(inputs)
        try:
            await billing_run.check_not_reimbursed(self.session, inv)
        except billing_run.BillingError as exc:
            raise ExecutorError(str(exc))
        said = lambda v: markets.money(float(v), inv.currency, dp=2)  # noqa: E731
        return [("Invoice", inv.invoice_number), ("Client", inv.household_name or inv.mandate_name),
                ("Period", f"{inv.period_start.isoformat()} to {inv.period_end.isoformat()}"), ("Credited", said(inv.amount)),
                ("GST credited", said(inv.tax_amount) if inv.tax_amount is not None else None),
                ("Back to cash", f"{said(r['returned'])} across {r['accounts']} account(s)" if r["returned"]
                 else "Nothing, no fee was taken"), ("Reason", reason)]

    async def credit_invoice(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import billing_run, billing_views
        from app.models.identity import User

        inv, reason, _ = await self._invoice_to_credit(inputs)
        user = await self.session.get(User, self.user_id)
        try:
            note = await billing_run.credit_invoice(self.session, inv, reason=reason, by=user.email if user else "unknown")
        except billing_run.BillingError as exc:
            raise ExecutorError(str(exc))
        view = billing_views.invoice_view(note, detail=True, credit_of_number=inv.invoice_number)
        view["scope"] = "household"
        view["invoices"] = [view]
        view["message"] = (f"Credited {inv.invoice_number} in full with {note.invoice_number}; the invoice is kept "
                           "and any fee already taken from cash was returned as its own entry.")
        return view

    async def read_composites(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.models.composites import Composite
        from app.models.portfolio import ModelPortfolio

        rows = (await self.session.execute(
            select(Composite).where(Composite.firm_id == self.firm_id).order_by(Composite.name)
        )).scalars().all()
        out = []
        for c in rows:
            model = await self.session.get(ModelPortfolio, c.model_portfolio_id)
            out.append({
                "composite_id": str(c.id), "name": c.name, "strategy": model.name if model else None,
                "inclusion_criteria": c.inclusion_criteria, "status": c.status,
            })
        return {"composites": out, "message": f"{len(out)} composite(s)."}

    async def read_composite_report(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import composites as engine
        from app.models.composites import Composite

        composite_id = _parse_uuid(inputs.get("composite_id") or "", "composite_id")
        composite = (await self.session.execute(
            select(Composite).where(Composite.id == composite_id, Composite.firm_id == self.firm_id)
        )).scalar_one_or_none()
        if composite is None:
            raise ExecutorError(f"Composite {composite_id} not found")

        report = await engine.composite_report(self.session, composite)
        report["message"] = engine.summary(report)
        return report

    async def read_firm_definition_check(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import composites as engine

        result = await engine.firm_definition_check(self.session, self.firm_id)
        result["message"] = (
            "Every discretionary account is captured in a composite."
            if result["clean"] else
            f"{result['uncaptured_aum']:,.0f} of discretionary AUM is not captured in any composite — "
            "the firm definition may be narrowed to exclude it."
        )
        return result

    async def read_ai_governance_summary(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import ai_governance as engine

        result = await engine.inventory_summary(self.session, self.firm_id)
        n_overdue = len(result["overdue_review"])
        n_violations = result["entitlement_violations"]["total"]
        result["message"] = (
            f"{result['active']} active use case(s) ({result['by_risk_tier']['high']} high-risk). "
            f"{n_overdue} overdue for review. {n_violations} entitlement violation(s) logged. "
            f"{len(result['models'])} planning engine(s) on the inventory, running on the "
            f"{(result['models'][0]['assumptions']['source'] if result['models'] else 'platform')}'s assumptions."
        )
        return result

    async def read_account_registration(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import registration as engine
        from app.models.graph import Account, AccountBeneficiary

        account_id = _parse_uuid(inputs.get("account_id") or "", "account_id")
        account = (await self.session.execute(
            select(Account).where(Account.id == account_id, Account.firm_id == self.firm_id)
        )).scalar_one_or_none()
        if account is None:
            raise ExecutorError(f"Account {account_id} not found")

        beneficiaries = (await self.session.execute(
            select(AccountBeneficiary).where(AccountBeneficiary.account_id == account.id)
        )).scalars().all()
        rmd = await engine.rmd_for_account(self.session, account)

        return {
            "account_id": str(account.id), "account_name": account.name,
            "registration_type": account.registration_type,
            "rmd": rmd,
            "beneficiaries": [{
                "beneficiary_name": b.beneficiary_name, "designation_class": b.designation_class,
                "percentage": float(b.percentage), "relationship_to_owner": b.relationship_to_owner,
            } for b in beneficiaries],
            "message": (
                f"{account.name}: registered as {account.registration_type or 'unset'}, "
                f"{len(beneficiaries)} beneficiary designation(s)"
                + (f", RMD {rmd['status']}" if rmd else "") + "."
            ),
        }

    async def _account(self, inputs: dict[str, Any]):
        from app.models.graph import Account

        account_id = _parse_uuid(inputs.get("account_id") or "", "account_id")
        account = (await self.session.execute(
            select(Account).where(Account.id == account_id, Account.firm_id == self.firm_id)
        )).scalar_one_or_none()
        if account is None:
            raise ExecutorError(f"Account {account_id} not found")
        return account

    async def _registration_args(self, inputs: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
        """The account and the changes, all checked before any is made."""
        from datetime import date as _date

        from app.models.enums import RegistrationType

        account = await self._account(inputs)
        changes: dict[str, Any] = {}
        reg_type = inputs.get("registration_type")
        if reg_type is not None:
            from app.aurea_core import india_onboarding

            refused = india_onboarding.registration_refusal(await self._firm(), reg_type)
            if refused:
                raise ExecutorError(refused)
            if reg_type not in {t.value for t in RegistrationType}:
                raise ExecutorError(f"Unknown registration_type: {reg_type}")
            changes["registration_type"] = reg_type

        death_date = inputs.get("original_owner_death_date")
        if death_date:
            try:
                changes["original_owner_death_date"] = _date.fromisoformat(str(death_date)[:10])
            except ValueError:
                raise ExecutorError(f"Invalid original_owner_death_date: {death_date}")

        election = inputs.get("rmd_election_method")
        if election is not None:
            if election not in ("10_year_rule", "life_expectancy"):
                raise ExecutorError(f"rmd_election_method must be 10_year_rule or life_expectancy, got {election}")
            changes["rmd_election_method"] = election
        if not changes:
            raise ExecutorError("Say what to change on this account's registration.")
        return account, changes

    async def _registration_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time

        account, changes = await self._registration_args(inputs)
        kind = changes.get("registration_type")
        death = changes.get("original_owner_death_date")
        method = changes.get("rmd_election_method")
        return [("Account", account.name),
                ("Registration", f"{(account.registration_type or 'Unset').replace('_', ' ')} becomes {kind.replace('_', ' ')}") if kind else ("Registration", None),
                ("Original owner died", firm_time.spoken(death) if death else None),
                ("RMD election", method.replace("_", " ") if method else None),
                ("Effect", "Changes how the account's tax treatment is worked out")]

    async def set_account_registration(self, inputs: dict[str, Any]) -> dict[str, Any]:
        account, changes = await self._registration_args(inputs)
        for field, value in changes.items():
            setattr(account, field, value)
        await self.session.flush()
        return {
            "account_id": str(account.id), "registration_type": account.registration_type,
            "message": f"Updated registration for {account.name}.",
        }

    async def _beneficiary_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        name = inputs.get("beneficiary_name")
        percentage = inputs.get("percentage")
        if not name or percentage is None:
            raise ExecutorError("beneficiary_name and percentage are required")
        account = await self._account(inputs)
        from app.aurea_core import nominations

        too_many = await nominations.refusal(self.session, await self._firm(), account)
        if too_many:
            raise ExecutorError(too_many)
        designation_class = inputs.get("designation_class") or "primary"
        if designation_class not in ("primary", "contingent"):
            raise ExecutorError("designation_class must be primary or contingent")
        try:
            share = float(percentage)
        except (TypeError, ValueError):
            raise ExecutorError("percentage must be a number.")
        if not 0 < share <= 100:
            raise ExecutorError("percentage must be above 0 and at most 100.")
        return {"account": account, "name": name, "share": share, "designation_class": designation_class,
                "relationship": inputs.get("relationship_to_owner"),
                "per_stirpes": str(inputs.get("per_stirpes", "")).lower() == "true"}

    async def _beneficiary_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.models.graph import AccountBeneficiary

        a = await self._beneficiary_args(inputs)
        others = (await self.session.execute(select(AccountBeneficiary.percentage).where(
            AccountBeneficiary.account_id == a["account"].id,
            AccountBeneficiary.designation_class == a["designation_class"]))).scalars().all()
        now = sum(float(p) for p in others)
        return [("Account", a["account"].name), ("Beneficiary", a["name"]), ("Share", f"{a['share']:g}%"),
                ("Class", a["designation_class"].title()), ("Relationship", a["relationship"]),
                ("Per stirpes", "Yes" if a["per_stirpes"] else None),
                (f"{a['designation_class'].title()} total", f"{now:g}% becomes {now + a['share']:g}%")]

    async def add_account_beneficiary(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import firm_time
        from app.models.graph import AccountBeneficiary

        a = await self._beneficiary_args(inputs)
        row = AccountBeneficiary(
            firm_id=self.firm_id, account_id=a["account"].id, beneficiary_name=a["name"],
            percentage=a["share"], designation_class=a["designation_class"],
            relationship_to_owner=a["relationship"], per_stirpes=a["per_stirpes"],
            date_designated=firm_time.today(await self._firm()),
        )
        self.session.add(row)
        await self.session.flush()

        return {
            "beneficiary_id": str(row.id), "beneficiary_name": row.beneficiary_name,
            "percentage": float(row.percentage),
            "message": f"Added {row.beneficiary_name} as a {a['designation_class']} beneficiary ({a['share']:g}%) on {a['account'].name}.",
        }

    async def read_beneficiary_audit(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import registration as engine

        household_id = inputs.get("household_id")
        result = await engine.beneficiary_audit(
            self.session, self.firm_id,
            household_id=_parse_uuid(household_id, "household_id") if household_id else None,
        )
        n, checked, left = len(result["gaps"]), result["accounts_checked"], len(result.get("not_checked") or [])
        india = result.get("market") == "IN"
        what = "account(s) held by a person" if india else "account(s) needing beneficiaries"
        if result["state"] == "nothing_checked":
            said = (f"No account was checked ({result.get('accounts_total', 0)} on file), so this says nothing about whether any "
                    f"has a {'nomination' if india else 'beneficiary'}.")
        elif india:
            said = (f"{result['accounts_covered']} of {checked} {what} have a nomination or a signed opt-out; {n} do not or have a "
                    "nomination that does not add up.")
        else:
            said = f"All {checked} {what} are covered." if n == 0 else f"{n} of {checked} {what} have a gap."
        if left:
            said += f" {left} account(s) were not checked, each with its reason."
        result["message"] = said
        return result

    async def read_portfolio(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Fetch a mandate's holdings, cash, and total value."""
        mandate_id = _parse_uuid(inputs.get("mandate_id") or "", "mandate_id")

        mandate = await self.session.get(Mandate, mandate_id)
        if not mandate or mandate.firm_id != self.firm_id:
            raise ExecutorError(f"Mandate {mandate_id} not found or access denied")

        accounts = (
            await self.session.execute(select(Account).where(Account.mandate_id == mandate_id))
        ).scalars().all()
        account_ids = [a.id for a in accounts]

        holdings: list[dict[str, Any]] = []
        total_value = 0.0
        real_priced = synthetic_priced = declared_priced = 0
        if account_ids:
            rows = (
                await self.session.execute(
                    select(Holding, Instrument)
                    .join(Instrument, Holding.instrument_id == Instrument.id)
                    .where(Holding.account_id.in_(account_ids))
                )
            ).all()
            for h, inst in rows:
                mv = float(h.market_value or 0)
                total_value += mv
                # Honesty rule (CLAUDE.md): a valuation resting on a synthetic price
                # says so. The latest Price row for this instrument carries is_real —
                # whether that close came from the real market feed or seed data.
                latest_price = (
                    await self.session.execute(
                        select(Price).where(Price.instrument_id == inst.id).order_by(Price.as_of.desc()).limit(1)
                    )
                ).scalar_one_or_none()
                from app.aurea_core.pricing import price_basis
                basis = price_basis(latest_price.source, bool(latest_price.is_real)) if latest_price else "synthetic"
                if basis == "market":
                    real_priced += 1
                elif basis == "declared":
                    declared_priced += 1     # a stated valuation: not a market price, not invented
                else:
                    synthetic_priced += 1
                holdings.append({
                    "symbol": inst.symbol,
                    "name": inst.name,
                    "asset_class": str(inst.asset_class),
                    "quantity": float(h.quantity),
                    "market_value": mv,
                    "price_source": {"market": "real", "declared": "declared", "synthetic": "synthetic"}[basis],
                })

        cash = sum(float(a.cash_balance or 0) for a in accounts)
        total_value += cash

        return {
            "mandate_id": str(mandate_id),
            "mandate_name": mandate.name,
            "holdings": holdings,
            "cash": cash,
            "total_value": total_value,
            "pricing": {"real": real_priced, "declared": declared_priced, "synthetic": synthetic_priced},
            "message": f"{mandate.name}: {len(holdings)} holding(s), cash {cash:,.2f}, total value {total_value:,.2f}",
        }

    @staticmethod
    def _proposed_trades(rec) -> dict[str, Any]:
        """The exact orders a proposal would place, and what it says they do. For a proposal that places
        none, only what it read of new money, if anything. A person's modified version is the one that would be placed."""
        from app.aurea_core import frictions, scheme_lines

        payload = rec.modified_payload or rec.payload or {}
        orders = payload.get("order_set") or []
        # India: free cash and SIP flow read before any trim, with or without an order (B-435).
        waiting = {"new_money": payload["new_money"]} if payload.get("new_money") else {}
        if not orders:
            # With every sale held back for a systematic transfer there may be no order, and that is said too (B-458).
            return {**waiting, **({"transfer_hold": payload["transfer_hold"]} if payload.get("transfer_hold") else {})}
        return {
            **waiting,
            "orders": [{"side": o.get("side"), "symbol": o.get("symbol"), "quantity": o.get("quantity"),
                        "est_value": o.get("est_value"), "est_realised_gain": o.get("est_realised_gain"),
                        "account_id": o.get("account_id"), "reason": o.get("reason")} for o in orders],
            "estimated_realised_gain": payload.get("estimated_realised_gain"),
            "cgt_budget": payload.get("cgt_budget"),
            # India: the taxpayer's budget as it stood when this was proposed, and what the cap was worked from (B-433).
            **({"gain_budget": payload["gain_budget"]} if payload.get("gain_budget") else {}),
            # The approved model version the orders were worked to (B-431).
            **({"model_version": payload["model_version"]} if payload.get("model_version") else {}),
            # A governed model's drift per scheme, against these orders (B-432).
            **({"scheme_drift": scheme_lines.drift_of(payload)} if payload.get("scheme_drift") else {}),
            # India: exit load, STT and short-term lots as worked when proposed, and what a hold kept back (B-434).
            **({"frictions": frictions.brief(frictions.stored(payload))} if payload.get("frictions") else {}),
            **({"load_hold": payload["load_hold"]} if payload.get("load_hold") else {}),
            # A running systematic transfer: what was held back, and what a required sale leaves it (B-458).
            **({"transfer_hold": payload["transfer_hold"]} if payload.get("transfer_hold") else {}),
        }

    def _why_not(self, agent_key) -> str:
        from app.core import decision_rights

        try:
            decision_rights.check(self.role, agent_key, "approve")
        except decision_rights.DecisionForbidden as exc:
            return str(exc)
        return "Your role may not approve this proposal."

    async def read_recommendations(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """The proposals waiting for a decision, firm-scoped, with whether this role may decide
        each one. The answer comes from decision_rights, the same source decide_recommendation
        re-checks, so the card never offers a decision the server would refuse."""
        from sqlalchemy import case

        from app.aurea_core import client_outreach
        from app.core import decision_rights
        from app.models.enums import RecommendationStatus
        from app.models.governance import Recommendation

        status = str(inputs.get("status") or "open").lower()
        try:
            limit = max(1, min(int(inputs.get("limit") or 20), 50))
        except (TypeError, ValueError):
            limit = 20
        subject = str(inputs.get("subject") or "").strip()
        # A day's decisions are read by when they were decided, on the firm's calendar. Open-first ordering
        # would bury them: live on 20 Nov, "what was decided today?" read fifty open proposals and said none.
        day = self._review_day(inputs.get("decided_on"), "decided_on")
        if day:
            status = "decided"

        from app.core.decision_rights import unseen_agents

        stmt = select(Recommendation).where(Recommendation.firm_id == self.firm_id, Recommendation.agent_key.notin_(unseen_agents(self.role)))
        if status == "decided":
            # A decision is a person's: a proposal that lapsed on its own was decided by nobody.
            stmt = stmt.where(Recommendation.status.notin_([RecommendationStatus.PROPOSED, RecommendationStatus.EXPIRED]),
                              Recommendation.decided_at.is_not(None))
            if day:
                from datetime import datetime as _dt, time as _time, timedelta as _td, timezone as _tz

                from app.aurea_core import firm_time

                start = _dt.combine(day, _time.min, tzinfo=firm_time.zone(await self._firm())).astimezone(_tz.utc)
                stmt = stmt.where(Recommendation.decided_at >= start, Recommendation.decided_at < start + _td(days=1))
        elif status != "all":
            stmt = stmt.where(Recommendation.status == RecommendationStatus.PROPOSED)
        if subject:
            # A person names a proposal by its title as often as by its client, and a firm-wide one's
            # client is the firm, so the words are looked for in the title, the client and the agent.
            # Each word on its own, so "Hartley rebalance" finds "Rebalance The Hartley Family".
            from sqlalchemy import or_

            words = [w for w in re.findall(r"[\w'&.-]+", subject.lower()) if w not in _PROPOSAL_NOISE] or [subject]
            for w in words:
                stmt = stmt.where(or_(Recommendation.subject_label.ilike(f"%{w}%"), Recommendation.title.ilike(f"%{w}%"),
                                      Recommendation.agent_key.ilike(f"%{w}%")))
        total = (await self.session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
        # What can still be decided comes first, so history never buries it; decisions come newest first.
        order = ((Recommendation.decided_at.desc(),) if status == "decided" else
                 (case((Recommendation.status == RecommendationStatus.PROPOSED, 0), else_=1),
                  Recommendation.priority.asc(), Recommendation.created_at.desc()))
        recs = (await self.session.execute(stmt.order_by(*order).limit(limit))).scalars().all()
        from app.models.identity import User

        who = {r.decided_by for r in recs if r.decided_by}
        deciders = {u.id: u.full_name for u in (await self.session.execute(
            select(User).where(User.id.in_(who)))).scalars()} if who else {}

        role = UserRole(self.role)
        rows = [
            {
                "id": str(r.id),
                "title": r.title,
                "agent_key": str(r.agent_key),
                "subject_label": r.subject_label,
                "status": str(r.status),
                "priority": r.priority,
                "confidence": r.confidence,
                "tier": str(r.tier),
                "can_decide": role in decision_rights.roles_for(r.agent_key, "approve"),
                # The server's own reason, in words, so a person is told who may rather than shown a flag.
                **({"who_may_approve": self._why_not(r.agent_key)} if role not in decision_rights.roles_for(r.agent_key, "approve") else {}),
                "created_at": r.created_at.isoformat() if r.created_at else None,
                **({"decided_at": r.decided_at.isoformat(), "decided_by": deciders.get(r.decided_by), "decision_note": r.decision_note}
                   if r.decided_at else {}),
                "summary": r.summary,
                **({"rationale": r.rationale} if len(recs) <= 3 else {}),
                # The words approving it would send, which are not the rationale; none drafted reads as null (B-498).
                **({"message_to_client": client_outreach.words(r.modified_payload or r.payload)}
                   if client_outreach.sends_words(r.agent_key) else {}),
                **self._proposed_trades(r),
                **({"licence": (r.modified_payload or r.payload or {})["licence"]} if (r.modified_payload or r.payload or {}).get("licence") else {}),
            }
            for r in recs
        ]
        from app.aurea_core import firm_time

        waiting = ("on file" if status == "all" else f"decided on {firm_time.spoken(day)}" if day
                   else "decided" if status == "decided" else "waiting for a decision")
        shown = f" (showing {len(rows)})" if total > len(rows) else ""
        return {
            "status": status if status in ("all", "decided") else "open",
            "total": total,
            "recommendations": rows,
            "message": f"{total} proposal(s) {waiting}{shown}.",
        }

    async def read_agents(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """The firm's agents with the caller's rights over each. The same roster the Workforce page
        shows (atlas.roster), plus whether this role may start the agent from a conversation."""
        from app.atlas import roster
        from app.core import agent_runs
        from app.models.enums import AgentKey

        only_runnable = str(inputs.get("runnable_only") or "").lower() == "true"
        rows = []
        for r in await roster.workforce(self.session, self.firm_id):
            key = AgentKey(str(r["agent_key"]))
            role_ok = agent_runs.may_run(self.role, key)
            if only_runnable and not role_ok:
                continue
            if key in agent_runs.NOT_FROM_CONVERSATION:
                why_not = "page-first: " + agent_runs.NOT_FROM_CONVERSATION[key]
            elif not role_ok:
                why_not = "your role does not start this agent"
            elif r["paused"]:
                why_not = "paused" + (f": {r['paused_reason']}" if r.get("paused_reason") else "")
            elif not r["enabled"]:
                why_not = "disabled for this firm"
            else:
                why_not = None
            rows.append({
                "agent_key": key.value, "name": r["name"], "stage": r["stage"],
                "tier": str(r["tier"]), "tier_label": agent_runs.TIER_LABEL.get(str(r["tier"]), str(r["tier"])),
                "status": r["status"], "paused": r["paused"], "enabled": r["enabled"],
                "runs": r["runs"], "proposals": r["contributions"],
                "last_action": r["last_action"], "last_at": r["last_at"],
                "can_run": why_not is None, "why_not": why_not,
            })
        startable = sum(1 for r in rows if r["can_run"])
        paused = sum(1 for r in rows if r["paused"])
        return {
            "agents": rows, "total": len(rows), "startable": startable, "paused": paused,
            "message": f"{len(rows)} agent(s); you may start {startable} from a conversation; {paused} paused.",
        }

    # ── run_agent: starting a run from a sentence ─────────────────────────────────────────────

    async def _resolve_run(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Check that this role may start this agent on this subject, now, and say what it would
        resolve to. Nothing is written. Raises ExecutorError with the reason fit to show a user.

        Every id is read back scoped to the caller's firm: ids come from a language model, so
        another firm's household or mandate reads as not found."""
        from app.agents.catalogue import CATALOGUE
        from app.atlas.base import Subject
        from app.atlas.delegate import managed_mandates
        from app.atlas.registry import all_agents
        from app.core import agent_runs
        from app.models.enums import AgentKey, MandateType
        from app.models.tenant import Firm
        from app.provenance import policy

        raw = str(inputs.get("agent_key") or "").strip()
        try:
            key = AgentKey(raw)
        except ValueError:
            raise ExecutorError(f"There is no agent called '{raw}'. Ask which agents are available.")
        name = CATALOGUE[key]["name"] if key in CATALOGUE else key.value
        if key in agent_runs.NOT_FROM_CONVERSATION:
            raise ExecutorError(f"{name} cannot be started from a conversation: {agent_runs.NOT_FROM_CONVERSATION[key]}.")
        if key not in all_agents():
            raise ExecutorError(f"{name} is not available.")
        if not agent_runs.may_run(self.role, key):
            raise ExecutorError(f"Your role may not start {name}.")

        paused, reason = await policy.agent_paused(self.session, self.firm_id, key)
        if paused:
            raise ExecutorError(f"{name} is paused and will not run: {reason}")

        firm = await self.session.get(Firm, self.firm_id)
        if firm is None:
            raise ExecutorError("Firm not found.")

        need = agent_runs.SUBJECT_REQUIRED.get(key)
        household_in, mandate_in, case_in = inputs.get("household_id"), inputs.get("mandate_id"), inputs.get("case_id")
        household = mandate = None
        meeting_in = inputs.get("meeting_id")
        if need == "meeting" or meeting_in:
            from app.models.engagement import Meeting

            if key not in agent_runs.MEETING_AGENTS:
                raise ExecutorError(f"{name} does not work on a meeting.")
            if not meeting_in:
                raise ExecutorError(f"{name} works on one meeting. Give a meeting_id (read_meetings).")
            mtid = _parse_uuid(meeting_in, "meeting_id")
            meeting = (await self.session.execute(
                select(Meeting).where(Meeting.id == mtid, Meeting.firm_id == self.firm_id)
            )).scalar_one_or_none()
            if meeting is None:
                raise ExecutorError(f"Meeting {mtid} not found or access denied.")
            if key == AgentKey.MEETING_COMPANION and not (meeting.transcript or "").strip():
                raise ExecutorError(f"{meeting.title} has no transcript yet - add one on the meeting first.")
            hh = await self.session.get(Household, meeting.household_id)
            tier, guardrails = await policy.resolve_tier(self.session, self.firm_id, key, None)
            return {"key": key, "name": name, "firm": firm, "mandate_type": None, "tier": str(tier),
                    "guardrails": guardrails,
                    # A title that already names the client is not given the client's name twice.
                    "subject": Subject("meeting", meeting.id, f"{meeting.title} · {hh.name}"
                                       if hh and hh.name not in meeting.title else meeting.title)}
        if need == "onboarding_case" or case_in:
            from app.models.onboarding import OnboardingCase

            if need != "onboarding_case":
                raise ExecutorError(f"{name} does not work on an onboarding case.")
            if not case_in:
                raise ExecutorError(f"{name} works on one onboarding case. Give a case_id (read_onboarding_cases).")
            cid = _parse_uuid(case_in, "case_id")
            case = (await self.session.execute(
                select(OnboardingCase).where(OnboardingCase.id == cid, OnboardingCase.firm_id == self.firm_id)
            )).scalar_one_or_none()
            if case is None:
                raise ExecutorError(f"Onboarding case {cid} not found or access denied.")
            if case.status in ("approved", "rejected"):
                raise ExecutorError(f"{case.prospect_name}'s case is closed ({case.status}).")
            tier, guardrails = await policy.resolve_tier(self.session, self.firm_id, key, None)
            return {"key": key, "name": name, "firm": firm, "mandate_type": None, "tier": str(tier),
                    "guardrails": guardrails, "subject": Subject("onboarding_case", case.id, case.prospect_name)}
        batch_in = inputs.get("batch_id")
        if need == "book_batch" or batch_in:
            from app.aurea_core import book_batches

            if need != "book_batch":
                raise ExecutorError(f"{name} does not work on a book batch.")
            if not batch_in:
                raise ExecutorError(f"{name} works on one acquired book. Give a batch_id (read_book_batches).")
            try:
                batch = await book_batches.get(self.session, self.firm_id, _parse_uuid(batch_in, "batch_id"))
            except book_batches.BatchError:
                raise ExecutorError(f"Book batch {batch_in} not found or access denied.")
            status = getattr(batch.status, "value", batch.status)
            if status != "received":
                raise ExecutorError(f"The {batch.source_firm} book has already been reconciled ({status}).")
            tier, guardrails = await policy.resolve_tier(self.session, self.firm_id, key, None)
            return {"key": key, "name": name, "firm": firm, "mandate_type": None, "tier": str(tier),
                    "guardrails": guardrails, "subject": Subject("book_batch", batch.id, batch.source_firm)}
        if household_in:
            hid = _parse_uuid(household_in, "household_id")
            household = (await self.session.execute(
                select(Household).where(Household.id == hid, Household.firm_id == self.firm_id)
            )).scalar_one_or_none()
            if household is None:
                raise ExecutorError(f"Household {hid} not found or access denied.")
        if mandate_in:
            mid = _parse_uuid(mandate_in, "mandate_id")
            mandate = (await self.session.execute(
                select(Mandate).where(Mandate.id == mid, Mandate.firm_id == self.firm_id)
            )).scalar_one_or_none()
            if mandate is None:
                raise ExecutorError(f"Mandate {mid} not found or access denied.")

        mandate_type = None
        if need == "mandate":
            if mandate is None and household is not None:
                # "Rebalance the Chen Family" means the household's managed mandate - the same choice
                # the Delegate bar makes.
                managed = await managed_mandates(self.session, self.firm_id, household.id)
                if not managed:
                    raise ExecutorError(f"{household.name} has no managed mandate for {name} to work on.")
                mandate = managed[0]
            if mandate is None:
                raise ExecutorError(f"{name} works on one mandate. Give a mandate_id, or a household_id to use its managed mandate.")
            subject = Subject("mandate", mandate.id, mandate.name)
            mandate_type = MandateType(mandate.mandate_type)
        elif need == "household":
            if household is None:
                raise ExecutorError(f"{name} works on one household. Give a household_id.")
            subject = Subject("household", household.id, household.name)
        elif household is not None:
            subject = Subject("household", household.id, household.name)
        elif mandate is not None:
            raise ExecutorError(f"{name} works on a household or across the book, not on a mandate. Give a household_id, or neither.")
        else:
            subject = Subject("firm", firm.id, firm.name)

        tier, guardrails = await policy.resolve_tier(self.session, self.firm_id, key, mandate_type)
        return {"key": key, "name": name, "firm": firm, "subject": subject,
                "mandate_type": mandate_type, "tier": str(tier), "guardrails": guardrails}

    async def preview_run_agent(self, inputs: dict[str, Any], *, record_refusal: bool = False) -> dict[str, Any]:
        """What confirming a run would start - read from live policy, never typed by the model.

        The three controls are kept apart on purpose: `confirms` is what the Confirm button does,
        `autonomy` is what the agent may then do on its own, `decision` is who may approve what it
        proposes. A run can sit at Tier 3 and still stop at a proposal; confirming it never
        approves anything."""
        try:
            r = await self._resolve_run(inputs)
        except ExecutorError as exc:
            if record_refusal and str(exc).startswith("Your role"):
                from app.aurea_core.ai_governance import record_violation
                await record_violation(
                    self.session, self.firm_id, actor_user_id=self.user_id, actor_role=str(self.role),
                    violation_type="run_agent_forbidden", subject_key=str(inputs.get("agent_key")), detail=str(exc))
            raise
        return self._preview_of(r)

    def _preview_of(self, r: dict[str, Any]) -> dict[str, Any]:
        from app.agents.catalogue import CATALOGUE
        from app.core import agent_runs, decision_rights
        from app.models.enums import UserRole

        key, tier = r["key"], r["tier"]
        meta = CATALOGUE.get(key, {})
        approvers = decision_rights.roles_for(key, "approve")
        held = agent_runs.forced_to_proposal(key)
        return {
            "agent_key": key.value, "agent_name": r["name"], "stage": meta.get("stage"),
            "does": meta.get("acts"), "checkpoint": meta.get("checkpoint"),
            "subject_type": r["subject"].type, "subject_label": r["subject"].label,
            "confirms": "start_only",
            "autonomy": {
                "tier": tier, "label": agent_runs.TIER_LABEL.get(tier, tier),
                "acts_on_its_own": agent_runs.acts_on_its_own(key, tier),
                "held_to_proposal": held,
            },
            "decision": {
                "roles": sorted(x.value for x in approvers),
                "any_staff": approvers == decision_rights.STAFF,
                "you_may_decide": UserRole(self.role) in approvers,
            },
        }

    async def run_agent(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Start the run through the same domain path as the Cockpit's Delegate bar: its streaming
        run (atlas.streaming.stream_run), with its kill-switch check, tier resolution, ledger and
        conduct surveillance. The beats are folded into a card as they arrive.

        The run proposes; it never approves. At a tier that would act on its own it still acts
        only where the agent does not move a client's book or cash. Nothing here calls
        runtime.decide."""
        from app.atlas import narration, streaming
        from app.core import agent_runs
        from app.models.enums import RecommendationStatus
        from app.models.governance import Recommendation

        r = await self._resolve_run(inputs)       # re-checked at execution, not just at confirmation
        key = r["key"]
        card = narration.new_card(self._preview_of(r))
        if self.on_card:
            await self.on_card(card)

        rationale: list[str] = []
        rec_ids: list[str] = []
        outcome: dict[str, Any] = {}
        async for ev in streaming.stream_run(
            self.session, firm=r["firm"], agent_key=key, subject=r["subject"],
            mandate_type=r["mandate_type"], require_human=agent_runs.forced_to_proposal(key),
        ):
            phase = ev.get("phase")
            if phase == "error":
                raise ExecutorError(str(ev.get("message") or "The run could not start."))
            if phase == "rationale" and ev.get("chunk"):
                rationale.append(ev["chunk"])
            if phase in ("empty", "done"):
                outcome = ev
                rec_ids = list(ev.get("recommendation_ids") or [])
            if narration.fold(card, ev) and self.on_card:
                await self.on_card(card)

        proposals: list[dict[str, Any]] = []
        if rec_ids:
            rows = (await self.session.execute(
                select(Recommendation).where(
                    Recommendation.firm_id == self.firm_id,
                    Recommendation.id.in_([uuid.UUID(x) for x in rec_ids]))
                .order_by(Recommendation.priority.asc(), Recommendation.created_at.asc())
            )).scalars().all()
            proposals = [narration.proposal_row(p) for p in rows]
        if not proposals:
            status = "nothing"
        elif any(p["status"] == str(RecommendationStatus.PROPOSED) for p in proposals):
            status = "proposed"
        else:
            status = "acted"
        narration.settle(card, status=status, proposals=proposals)
        text = narration.sentence(card, rationale="".join(rationale))
        return {
            "scope": "run", "status": status, "agent_key": key.value,
            "run_id": card["run_id"], "recommendation_ids": rec_ids,
            "autonomous": bool(outcome.get("autonomous")) and status == "acted",
            "card": card, "message": text, "suggestions": narration.follow_ups(card),
        }

    # ── Reads that stand in for pages: each wraps the function the page's route calls ─────────

    @staticmethod
    def _limit(value: Any, default: int, top: int) -> int:
        try:
            return max(1, min(int(value or default), top))
        except (TypeError, ValueError):
            return default

    async def _firm(self):
        from app.models.tenant import Firm

        firm = await self.session.get(Firm, self.firm_id)
        if firm is None:
            raise ExecutorError("Firm not found.")
        return firm

    async def _today(self):
        """Today on the firm's calendar, which is the day a person means (aurea_core.firm_time)."""
        from app.aurea_core import firm_time

        return firm_time.today(await self._firm())

    async def open_view(self, inputs: dict[str, Any], turn: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Name a view for the workspace to open beside the conversation. It reads no figures and
        returns none: the view loads its own data through its page's routes. An id it is given must
        appear in a result of a tool called earlier in the same turn (`turn`, which the gateway
        passes; any other caller passes none, so every id is refused) and must be the caller's
        firm's - an id from the model's memory is not trusted on its own."""
        import json

        from app.core.tools import ADMIN_TABS, CONSENT_TABS, ONE_CLIENT_VIEWS, OPEN_VIEWS
        from app.models.billing import Invoice
        from app.models.engagement import ClientReport, Meeting
        from app.models.governance import Recommendation
        from app.models.onboarding import BookIntegrationBatch, OnboardingCase

        view = str(inputs.get("view") or "").strip().lower()
        spec = OPEN_VIEWS.get(view)
        if spec is None:
            raise ExecutorError(f"There is no view called '{view}'. Views: {', '.join(OPEN_VIEWS)}.")
        route, label, roles = spec
        if self.role != UserRole.ADMIN and self.role not in roles:
            raise ExecutorError(f"The {label} view is not one this role opens.")

        seen = json.dumps([t.get("result") for t in (turn or [])], default=str)

        finder = {Household: "search_households", Recommendation: "read_recommendations", Invoice: "read_billing",
                  OnboardingCase: "read_onboarding_cases", Meeting: "read_meetings", ClientReport: "read_reports",
                  BookIntegrationBatch: "read_book_batches"}

        async def grounded(field: str, model) -> uuid.UUID:
            value = _parse_uuid(inputs.get(field) or "", field)
            if str(value) not in seen:
                raise ExecutorError(
                    f"{field} {value} did not come from a tool called this turn - look it up first ({finder[model]}).")
            owned = (await self.session.execute(
                select(model.id).where(model.id == value, model.firm_id == self.firm_id))).scalar_one_or_none()
            if owned is None:
                raise ExecutorError(f"{field} {value} not found or access denied")
            return value

        if view == "client":
            route = f"{route}/{await grounded('household_id', Household)}"
        elif view == "recommendations" and inputs.get("recommendation_id"):
            route = f"{route}?rec={await grounded('recommendation_id', Recommendation)}"
        elif view == "billing" and inputs.get("invoice_id"):
            route = f"{route}?invoice={await grounded('invoice_id', Invoice)}"
        elif view == "onboarding_case":
            route = f"{route}/{await grounded('case_id', OnboardingCase)}"
        elif view == "meeting":
            route = f"{route}/{await grounded('meeting_id', Meeting)}"
        elif view == "book_batch":
            route = f"{route}/{await grounded('batch_id', BookIntegrationBatch)}"
        elif view == "report":
            route = f"{route}/{await grounded('report_id', ClientReport)}"
        elif view == "message_thread":
            route = f"{route}/{await grounded('household_id', Household)}"
        elif view == "admin" and inputs.get("tab"):
            tab = str(inputs.get("tab")).strip().lower()
            if tab not in ADMIN_TABS:
                raise ExecutorError(f"The admin view has no '{tab}' tab. Tabs: {', '.join(ADMIN_TABS)}.")
            return {"view": f"{route}?tab={tab}", "kind": view, "message": f"The {label} view is open beside the conversation, on its {tab} tab."}
        elif view == "consents" and str(inputs.get("tab") or "").strip().lower() in CONSENT_TABS:
            # The privacy notices (B-609) and the data requests (B-610) are tabs of the Consents page.
            tab = str(inputs.get("tab")).strip().lower()
            if self.role not in CONSENT_TABS[tab][1]:
                raise ExecutorError(f"The {CONSENT_TABS[tab][0]} tab is not one this role opens.")
            household = await self.session.get(Household, await grounded("household_id", Household)) if inputs.get("household_id") else None
            return {"view": f"{route}?tab={tab}" + (f"&household={household.id}" if household else ""), "kind": view,
                    "message": f"The {CONSENT_TABS[tab][0]} are open beside the conversation" + (f", on {household.name} alone." if household else ".")}
        elif view == "advice_file" and str(inputs.get("tab") or "").strip().lower() == "programs":
            # The program-selection file is a tab of the advice file (B-440), on one client or all of them.
            from app.aurea_core import program_selection

            if not program_selection.applies(await self._firm()):
                raise ExecutorError(program_selection.NOT_INDIA)
            household = await self.session.get(Household, await grounded("household_id", Household)) if inputs.get("household_id") else None
            return {"view": f"{route}?tab=programs" + (f"&household={household.id}" if household else ""), "kind": view,
                    "message": "The program-selection file is open beside the conversation" + (f", on {household.name} alone." if household else ".")}
        elif view == "advice_file" and str(inputs.get("tab") or "").strip().lower() == "illiquid":
            # AIF commitments against the illiquidity budget are a tab of the advice file (B-447).
            from app.aurea_core import illiquidity

            if not illiquidity.applies(await self._firm()):
                raise ExecutorError(illiquidity.NOT_INDIA)
            if self.role not in illiquidity.READERS:
                raise ExecutorError(illiquidity.REFUSED_READ)
            household = await self.session.get(Household, await grounded("household_id", Household)) if inputs.get("household_id") else None
            return {"view": f"{route}?tab=illiquid" + (f"&household={household.id}" if household else ""), "kind": view,
                    "message": "AIF commitments against the illiquidity budget are open beside the conversation"
                               + (f", on {household.name} alone." if household else ".")}
        elif view == "consents" and str(inputs.get("tab") or "").strip().lower() == "requests":
            # Consent requests for trades (B-479) are a tab of the Consents page.
            household = await self.session.get(Household, await grounded("household_id", Household)) if inputs.get("household_id") else None
            return {"view": f"{route}?tab=requests" + (f"&household={household.id}" if household else ""), "kind": view,
                    "message": "The consent requests are open beside the conversation"
                               + (f", on {household.name} alone." if household else ".")}
        elif view == "models" and str(inputs.get("tab") or "").strip().lower() == "campaigns":
            # The model-change campaigns are a tab of the Models page (B-437), which research does not read.
            from app.aurea_core import model_campaign

            if str(self.role) not in model_campaign.READERS:
                raise ExecutorError(model_campaign.REFUSED_READ)
            return {"view": f"{route}?tab=campaigns", "kind": view,
                    "message": "The model-change campaigns are open beside the conversation."}
        elif view == "plan" and str(inputs.get("tab") or "").strip().lower() == "allocation":
            # The allocation policy is a tab on one client's plan (B-430).
            if not inputs.get("household_id"):
                raise ExecutorError("The allocation policy is one client's: give household_id.")
            household = await self.session.get(Household, await grounded("household_id", Household))
            return {"view": f"{route}?household={household.id}&tab=allocation", "kind": view,
                    "message": f"{household.name}'s allocation policy is open beside the conversation."}
        elif view in ONE_CLIENT_VIEWS and inputs.get("household_id"):
            household = await self.session.get(Household, await grounded("household_id", Household))
            route = f"{route}?household={household.id}"
            return {"view": route, "kind": view, "message": f"The {label} view is open beside the conversation, on {household.name} alone."}

        return {"view": route, "kind": view, "message": f"The {label} view is open beside the conversation."}

    async def read_agent_history(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Past agent runs, newest first - the Agent history page's read (atlas.history)."""
        from collections import Counter

        from app.agents.catalogue import CATALOGUE
        from app.atlas import history
        from app.models.enums import AgentKey

        agent_key = str(inputs.get("agent_key") or "").strip() or None
        if agent_key:
            try:
                agent_key = AgentKey(agent_key).value
            except ValueError:
                raise ExecutorError(f"There is no agent called '{agent_key}'.")
        status = str(inputs.get("status") or "").strip() or None
        rows = await history.run_history(
            self.session, self.firm_id, agent_key=agent_key, status=status,
            limit=self._limit(inputs.get("limit"), 20, 50))
        for r in rows:
            meta = CATALOGUE.get(r["agent_key"]) or {}
            r["agent_name"] = meta.get("name") or str(r["agent_key"]).replace("_", " ").title()
        by_status = dict(Counter(str(r["status"]) for r in rows))
        scope = f" for {rows[0]['agent_name']}" if agent_key and rows else ""
        return {
            "runs": rows, "shown": len(rows), "by_status": by_status,
            "filters": {"agent_key": agent_key, "status": status},
            "message": f"{len(rows)} most recent run(s){scope}." if rows else "No agent runs match.",
        }

    async def read_capacity(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Capacity & outcomes - the Capacity page's read (atlas.history). The hours figure is an
        estimate and is returned with its basis."""
        from app.atlas import history

        out = await history.capacity_outcomes(self.session, self.firm_id)
        out["estimate"] = {"minutes_per_item": history.MINUTES_PER_ITEM, "measured": False}
        out["message"] = (
            f"{out['total_agent_runs']} agent run(s) and {out['decisions_made']} decision(s); "
            f"{out['open_items']} proposal(s) still open. About {out['estimated_hours_reclaimed']} hours "
            f"reclaimed - an estimate at {history.MINUTES_PER_ITEM} minutes per decided proposal, not a measurement. "
            "Runs on their own count for nothing."
        )
        return out

    async def read_analytics(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """The Analytics page's headline figures (aurea_core.analytics.overview)."""
        from app.aurea_core import markets
        from app.aurea_core.analytics import overview

        firm = await self._firm()
        full = await overview.compute_all(self.session, self.firm_id)
        h, period = full["headline"], full["period"]
        money = lambda v: markets.money(v, firm.base_currency)  # noqa: E731
        bits = []
        if h.get("firm_aum") is not None:
            bits.append(f"AUM {money(h['firm_aum'])}")
        bits.append(f"{h.get('clients', 0)} client household(s)")
        if h.get("data_quality_score") is not None:
            bits.append(f"data quality {h['data_quality_score']}")
        if h.get("drift_breaches"):
            bits.append(f"{h['drift_breaches']} mandate(s) outside tolerance")
        span = f"in the 12 months to {period['to']}"
        bits.append(f"fees billed {span} {money(h['fees_billed'])} (advisory invoices less credit notes)"
                    if h["fees_billed"] is not None else f"no invoice on file {span}, so fees billed are not stated")
        flows = full["practice"]["growth"]["net_new_money"]
        if flows["net"] is None:
            bits.append(f"net new money not assessed ({(flows['not_assessed'] or '').removeprefix('Not assessed: ').rstrip('.')})")
        else:
            bits.append(f"net new money {span} {money(flows['net'])} from recorded money movements, trades not counted"
                        + (f", {len(flows['unvalued'])} movement(s) with no value left out" if flows["unvalued"] else "")
                        + (f", {flows['other_currency']} in another currency left out" if flows["other_currency"] else ""))
        wallet = full["client_intelligence"]["wallet_share"]
        bits.append(f"{money(h['held_away_on_file'])} held away on file for {wallet['households_on_file']} household(s), "
                    f"wallet share not assessed for the other {wallet['households_not_assessed']}"
                    if h["held_away_on_file"] is not None else "nothing held away on file, so wallet share is not assessed")
        # What each figure rests on, so no surface shows a figure bare.
        bases = {"fees_billed": "invoices, 12 months", "net_new_money": "recorded movements, 12 months",
                 "held_away_on_file": "on file", "wallet_share_on_file": "on file",
                 "total_return": "securities, gross"}
        return {"headline": h, "bases": {k: v for k, v in bases.items() if h.get(k) is not None}, "period": period,
                "currency": firm.base_currency,
                "message": "Headline figures: " + "; ".join(bits)
                           + ". Cost to serve, margin, lifetime value and attrition risk are not assessed: nothing is on "
                             "file to work them from."}

    def _start_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {k: inputs.get(k) for k in ("prospect_name", "registration_type", "segment", "risk_preference",
                                           "mandate_preference", "source_of_wealth", "email", "opportunity_id", "household_id")}

    async def start_onboarding(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import onboarding_start
        from app.models.identity import User

        try:
            case = await onboarding_start.start(self.session, await self._firm(), actor=await self.session.get(User, self.user_id),
                                                **self._start_args(inputs))
        except onboarding_start.StartError as exc:
            raise ExecutorError(str(exc))
        board = await self.read_onboarding_cases({"status": "all", "limit": 50})
        board["cases"] = [c for c in board["cases"] if c["id"] == str(case.id)]
        board["shown"] = len(board["cases"])
        board["message"] = f"Opened {case.prospect_name}'s case as a draft; nothing is screened, signed or invested yet." + (
            " The pipeline opportunity it came from is now won." if inputs.get("opportunity_id") else "")
        registry = (board["cases"][0].get("registry") if board["cases"] else None)
        if registry and not registry["timeline_ok"]:
            board["message"] += (f" KYC registry status: {registry['label'].lower()}. {registry['timeline']}: look it up or record the answer "
                                 "before promising any timeline (read_kyc_registry).")
        return board

    async def _start_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import onboarding_start
        from app.models.identity import User

        try:
            p = await onboarding_start.prepare(self.session, await self._firm(), **self._start_args(inputs))
        except onboarding_start.StartError as exc:
            raise ExecutorError(str(exc))
        me = await self.session.get(User, self.user_id)
        deal = p.get("deal")
        return [("Prospect", p["name"]),
                ("From the pipeline", f"{deal.title}: {deal.stage.capitalize()} becomes Won" if deal else None),
                ("Email", p["email"] if deal else None),
                ("Household", f"Joins {p['household'].name}" if p["household"] else "A new household"),
                ("Account type", p["label"]), ("Segment", p["segment"].replace("_", " ").capitalize()),
                ("Stated risk", p["risk"].capitalize() if p["risk"] else "Not stated: the questionnaire will indicate one"),
                ("Mandate", p["mandate"].capitalize() if p["mandate"] else "Not stated"),
                ("Source of wealth", p["source_of_wealth"] or "Not stated: the onboarding agent raises it as an exception"),
                ("Adviser", me.full_name if me and str(me.role) == "adviser" else None),
                ("Opens as", "A draft: nothing is screened, signed or invested until each gate is met")]

    async def read_onboarding_cases(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """The onboarding board - cases with their four derived tracks (api.onboarding.cases_overview). Given a name,
        that client's cases alone, activated ones included, each with what its activation records lack (B-423)."""
        from collections import Counter

        from app.api.onboarding import cases_overview

        firm = await self._firm()
        want = str(inputs.get("status") or "open").lower()
        cases = await cases_overview(self.session, firm)
        rows = []
        for c in cases:
            t = c["tracks"]
            rows.append({
                "id": c["id"], "prospect_name": c["prospect_name"], "status": c["status"],
                "segment": c["segment"], "registration_type": c["registration_type"],
                "sla_status": c["sla_status"], "nigo_flag": bool(c["nigo_flag"]),
                "readiness_score": c["readiness_score"], "aml_risk_tier": c["aml_risk_tier"],
                "edd_status": c["edd_status"], "cip_status": c["cip_status"],
                "position": t["position"], "owner": t["owner"], "ready_to_activate": t["ready_to_activate"],
                "blocked_tracks": t["blocked_tracks"],
                "tracks": [{"code": x["code"], "label": x["label"], "state": x["state"]} for x in t["tracks"]],
                # India: the registry's status beside the account's own (B-386).
                "registry": ({k: c["registry"][k] for k in ("status", "label", "timeline", "timeline_ok", "simulated")}
                             if c.get("registry") else None),
            })
        name = str(inputs.get("name") or "").strip()
        if name:
            rows = await self._cases_named(name, rows, cases)
        total = len(rows)
        is_open = lambda r: r["status"] not in ("approved", "rejected")  # noqa: E731
        shown = rows if name or want == "all" else [r for r in rows if is_open(r)]
        limit = self._limit(inputs.get("limit"), 25, 50)
        summary = {
            "total": total, "open": sum(1 for r in rows if is_open(r)),
            "by_status": dict(Counter(r["status"] for r in rows)),
            "sla_breached": sum(1 for r in rows if is_open(r) and r["sla_status"] == "breached"),
            "blocked": sum(1 for r in rows if is_open(r) and r["blocked_tracks"]),
            "ready_to_activate": sum(1 for r in rows if is_open(r) and r["ready_to_activate"]),
        }
        if name:
            said = [await self._case_said(firm, r) for r in shown[:limit]]
            return {
                "cases": shown[:limit], "shown": min(len(shown), limit), "scope": "client", "client": name,
                "summary": summary,
                "message": (" ".join(said) + _registry_said([r for r in shown if is_open(r)]) if said else
                            f"No onboarding case on file here is under '{name}'. That does not mean there was none: "
                            "nothing is known about their onboarding from this."),
            }
        unread = total - summary["open"]
        return {
            "cases": shown[:limit], "shown": min(len(shown), limit), "scope": "all" if want == "all" else "open",
            "summary": summary,
            "message": (f"{summary['open']} open onboarding case(s) of {total}; {summary['blocked']} blocked, "
                        f"{summary['sla_breached']} past their SLA, {summary['ready_to_activate']} ready to activate."
                        + _registry_said([r for r in rows if is_open(r)])
                        + (f" {unread} closed case(s) are not in this list, and nothing here says what their files hold: "
                           "give a client's name to read theirs." if want != "all" and unread else "")),
        }

    async def _cases_named(self, name: str, rows: list, cases: list) -> list:
        """The cases under a prospect's or client's name, or under a household that name picks out."""
        def bare(text: str) -> str:
            return " ".join(w for w in text.lower().replace("'s", "").split() if w not in ("the", "family", "household"))

        want = bare(name)
        if not want:
            return []
        households = {str(h) for h, n in (await self.session.execute(
            select(Household.id, Household.name).where(Household.firm_id == self.firm_id))).all() if want in bare(n or "")}
        under = {c["id"] for c in cases if str((c.get("materialized") or {}).get("household_id")) in households}
        return [r for r in rows if want in bare(r["prospect_name"] or "") or r["id"] in under]

    async def _case_said(self, firm, row: dict) -> str:
        """One named case in a sentence, with its activation gates read onto the row. An activated account blocks
        nothing, so a gate that does not pass there is a record not on file, as the case page reads it (B-418)."""
        from app.api.onboarding import _gates_for
        from app.aurea_core import firm_time
        from app.models.onboarding import OnboardingCase

        case = await self.session.get(OnboardingCase, uuid.UUID(row["id"]))
        gates = await _gates_for(self.session, firm, case)
        short = [g["label"] for g in gates["gates"] if g["blocks"]]
        who = f"{row['prospect_name']}'s onboarding case"
        if row["status"] == "approved":
            row["not_on_file"] = short
            when = f" on {firm_time.spoken(firm_time.today(firm, case.activated_at))}" if case.activated_at else ""
            if not short:
                return f"{who} was activated{when}; every activation record is on file."
            return (f"{who} was activated{when}. {len(short)} activation record(s) are not on file: {'; '.join(short)}. "
                    "The account is open, so these are records missing from its file, not steps in progress, and not on "
                    "file does not mean never done.")
        if row["status"] == "rejected":
            return f"{who} was rejected."
        row["blocking"] = short
        return (f"{who} is open: {row['position']}."
                + (f" Blocking activation: {'; '.join(short)}." if short else " No activation gate blocks it."))

    async def read_meetings(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """The Meetings page's list, with each meeting's brief, transcript and captured notes
        (api.engage.list_meetings / get_meeting). Only this firm's meetings, and a household is
        read back inside the firm before it filters anything."""
        from app.core.db import utcnow
        from app.models.engagement import Meeting

        stmt = select(Meeting).where(Meeting.firm_id == self.firm_id)
        if inputs.get("household_id"):
            hid = _parse_uuid(inputs["household_id"], "household_id")
            hh = await self.session.get(Household, hid)
            if hh is None or hh.firm_id != self.firm_id:
                raise ExecutorError(f"Household {hid} not found or access denied")
            stmt = stmt.where(Meeting.household_id == hid)
        rows = (await self.session.execute(stmt.order_by(Meeting.created_at.desc()))).scalars().all()
        names = {h.id: h.name for h in (await self.session.execute(
            select(Household).where(Household.firm_id == self.firm_id))).scalars().all()}
        limit = self._limit(inputs.get("limit"), 20, 50)
        now = utcnow()
        meetings = []
        for m in rows[:limit]:
            brief, notes = m.brief or {}, m.notes or {}
            meetings.append({
                "id": str(m.id), "title": m.title, "household_id": str(m.household_id),
                "household_name": names.get(m.household_id), "status": str(m.status),
                "scheduled_at": m.scheduled_at.isoformat() if m.scheduled_at else None,
                # Not held, and its time has gone by - so not upcoming, whatever the status says.
                "date_passed": m.date_passed(now),
                "brief_prepared": bool(brief.get("agenda")), "agenda": brief.get("agenda") or [],
                "watch_items": [w.get("title") for w in brief.get("watch_items") or [] if isinstance(w, dict)],
                "has_transcript": bool((m.transcript or "").strip()),
                "notes_captured": bool(notes.get("summary")), "sentiment": notes.get("sentiment"),
                "action_items": notes.get("action_items") or [],
            })
        by_status: dict[str, int] = {}
        for m in rows:
            by_status[str(m.status)] = by_status.get(str(m.status), 0) + 1
        passed = sum(1 for m in rows if m.date_passed(now))
        upcoming = sum(1 for m in rows if m.scheduled_at is not None and str(m.status) != "completed"
                       and not m.date_passed(now))
        return {
            "meetings": meetings, "shown": len(meetings), "total": len(rows), "by_status": by_status,
            "upcoming": upcoming, "date_passed": passed, "as_of": (await self._today()).isoformat(),
            "message": (f"{len(rows)} meeting(s)" + (f"; showing {len(meetings)}" if len(meetings) < len(rows) else "")
                        + (f" - {', '.join(f'{n} {s}' for s, n in sorted(by_status.items()))}" if rows else "")
                        + f". {upcoming} upcoming"
                        + (f"; {passed} not held although the date has passed" if passed else "") + "."),
        }

    async def read_tasks(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """The Tasks page's list (api.engage.list_tasks). Only this firm's tasks, and a household
        is read back inside the firm before it filters anything."""
        from app.aurea_core import tasks

        status = str(inputs.get("status") or "open").strip().lower()
        if status not in tasks.STATUSES:
            raise ExecutorError(f"There is no task status '{status}'. Use {', '.join(tasks.STATUSES)}.")
        household_id = None
        if inputs.get("household_id"):
            household_id = (await self._own_household(inputs["household_id"])).id
        rows = await tasks.for_firm(self.session, self.firm_id, status=status, household_id=household_id,
                                    assigned_to=self.user_id if inputs.get("assigned_to_me") else None)
        today = await self._today()
        all_views = await tasks.views(self.session, rows, today)
        shown = all_views[:self._limit(inputs.get("limit"), 20, 50)]
        overdue = sum(1 for t in all_views if t["overdue"])
        unassigned = sum(1 for t in all_views if t["status"] == "open" and not t["assigned_to"])
        return {
            "tasks": shown, "shown": len(shown), "total": len(all_views), "status": status,
            "overdue": overdue, "unassigned": unassigned, "as_of": today.isoformat(),
            "message": (f"{len(all_views)} {'' if status == 'all' else status + ' '}task(s)"
                        + (f"; showing {len(shown)}" if len(shown) < len(all_views) else "")
                        + f". {overdue} overdue, {unassigned} unassigned."),
        }

    async def _own_household(self, value: Any) -> Household:
        hid = _parse_uuid(value, "household_id")
        hh = await self.session.get(Household, hid)
        if hh is None or hh.firm_id != self.firm_id:
            raise ExecutorError(f"Household {hid} not found or access denied")
        return hh

    async def _task(self, inputs: dict[str, Any]):
        from app.aurea_core import tasks

        try:
            return await tasks.get(self.session, self.firm_id, _parse_uuid(inputs.get("task_id") or "", "task_id"))
        except tasks.TaskError as exc:
            raise ExecutorError(str(exc))

    async def _task_assignee(self, name: Any):
        """'me', 'nobody' (None) or a colleague's name, inside this firm."""
        from app.aurea_core import tasks

        wanted = str(name or "").strip()
        if not wanted:
            raise ExecutorError("Say who should hold the task: a colleague's name, 'me' or 'nobody'.")
        if wanted.lower() == "nobody":
            return None
        try:
            if wanted.lower() == "me":
                return await tasks.staff_member(self.session, self.firm_id, self.user_id)
            return await tasks.staff_named(self.session, self.firm_id, wanted)
        except tasks.TaskError as exc:
            raise ExecutorError(str(exc))

    async def _task_due(self, value: Any):
        """A due date for a new task. One already gone is refused with today's date in the words,
        because it almost always means a day like 'Friday' was worked out wrongly."""
        from datetime import date

        from app.aurea_core import firm_time

        text = str(value or "").strip()
        if not text:
            return None
        try:
            due = date.fromisoformat(text)
        except ValueError:
            raise ExecutorError(f"'{text}' is not a date. Give it as YYYY-MM-DD.")
        today = await self._today()
        if due < today:
            raise ExecutorError(f"{firm_time.spoken(due)} has already passed: today is {firm_time.spoken(today)}.")
        return due

    async def _task_result(self, task, message: str) -> dict[str, Any]:
        from app.aurea_core import tasks

        await self.session.flush()
        today = await self._today()
        views = await tasks.views(self.session, [task], today)
        return {"tasks": views, "shown": 1, "total": 1, "status": str(task.status), "overdue": sum(v["overdue"] for v in views),
                "unassigned": 0 if task.assigned_to else 1, "as_of": today.isoformat(), "message": message}

    async def complete_task(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import tasks

        task = await self._task(inputs)
        try:
            tasks.complete(task)
        except tasks.TaskError as exc:
            raise ExecutorError(str(exc))
        return await self._task_result(task, f"'{task.title}' is done. The task is closed and nothing else was recorded: no review, filing or approval.")

    async def assign_task(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import tasks

        task = await self._task(inputs)
        to = await self._task_assignee(inputs.get("assignee_name"))
        try:
            tasks.assign(task, to, self.user_id)
        except tasks.TaskError as exc:
            raise ExecutorError(str(exc))
        return await self._task_result(task, f"'{task.title}' is with {to.full_name}." if to else f"'{task.title}' is unassigned.")

    async def _new_task(self, inputs: dict[str, Any]):
        from app.aurea_core import tasks

        household = await self._own_household(inputs["household_id"]) if inputs.get("household_id") else None
        if inputs.get("assignee_role") and not inputs.get("assignee_name"):
            # A role on the client's team (B-586): whoever holds it on record, never a guess between two.
            from app.aurea_core import teams

            if household is None:
                raise ExecutorError("A task for a role needs the client whose team it is.")
            try:
                assignee = await teams.holder(self.session, self.firm_id, household.id, str(inputs["assignee_role"]))
            except teams.TeamError as exc:
                raise ExecutorError(str(exc))
        else:
            assignee = await self._task_assignee(inputs.get("assignee_name") or "me")
        due = await self._task_due(inputs.get("due_date"))
        try:
            return tasks.new(self.firm_id, str(inputs.get("title") or ""), household=household,
                             due_date=due, assignee=assignee, by=self.user_id), assignee
        except tasks.TaskError as exc:
            raise ExecutorError(str(exc))

    # ── A household's advice team (B-586) ─────────────────────────────────────────────────────

    async def read_household_team(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import teams

        try:
            out = await teams.of_household(self.session, self.firm_id, _parse_uuid(inputs.get("household_id") or "", "household_id"))
        except teams.TeamError as exc:
            raise ExecutorError(str(exc))
        lead = out["lead"]["name"] if out["lead"] else "no adviser on record"
        members = "; ".join(f"{m['name']} ({(m['specialty'] + ' ') if m['specialty'] else ''}{m['role'].replace('_', ' ')}, since {m['since']})"
                            for m in out["members"])
        out["message"] = (f"{out['household']}: lead {lead}. " + (f"On the team: {members}." if members else "No team recorded beyond the lead.")
                          + (f" {len(out['ended'])} no longer on it." if out["ended"] else ""))
        return out

    # ── Private market commitments (B-590) ────────────────────────────────────────────────────

    def _private_message(self, out: dict) -> str:
        from app.aurea_core import markets

        m = lambda v: markets.money(v, out["currency"])
        if not out["commitments"]:
            return f"No private fund commitment is on file for {out['household']}. Not on file does not mean none."
        t, y = out["totals"], out["this_year"]
        text = (f"{out['household']}: {len(out['commitments'])} commitment(s), {m(t['committed'])} committed, {m(t['called'])} called, "
                f"{m(t['unfunded'])} unfunded.")
        if t["not_valued"]:
            text += f" {t['not_valued']} not valued: no NAV statement on file."
        text += (f" This year's calls need {m(y['need'])} against {m(y['available'])} available after cash held back"
                 + (f", short by {m(y['short_by'])}; what to sell is a person's decision." if y["short_by"] else "."))
        if out["pacing"]["unscheduled"]:
            text += f" {m(out['pacing']['unscheduled'])} is callable with no schedule stated."
        return text

    async def read_private_commitments(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import private_markets

        try:
            private_markets.check_reader(self.role)
            out = await private_markets.for_household(self.session, uuid.UUID(str(inputs.get("household_id"))), firm_id=self.firm_id)
        except private_markets.PrivateMarketsError as exc:
            raise ExecutorError(str(exc))
        except ValueError:
            raise ExecutorError("Give the household's id.")
        if out is None:
            raise ExecutorError("Household not found.")
        out["message"] = self._private_message(out)
        return out

    def _private_terms(self, inputs: dict[str, Any], keys: tuple) -> dict:
        return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}

    _COMMITMENT_KEYS = ("household_id", "fund", "committed", "signed_on", "source_document", "currency", "manager", "vintage", "person_id", "investment_period_ends")
    _EVENT_KEYS = ("commitment_id", "kind", "on", "source_document", "amount", "due_on", "call_id", "by_year", "note")

    async def _private_plan(self, tool_key: str, inputs: dict[str, Any]) -> dict:
        from app.aurea_core import private_markets

        try:
            if tool_key == "record_private_commitment":
                return await private_markets.prepare_commitment(self.session, await self._firm(), role=self.role, **self._private_terms(inputs, self._COMMITMENT_KEYS))
            return await private_markets.prepare_event(self.session, await self._firm(), role=self.role, **self._private_terms(inputs, self._EVENT_KEYS))
        except private_markets.PrivateMarketsError as exc:
            raise ExecutorError(str(exc))
        except TypeError:
            raise ExecutorError("Some required details are missing; read the tool's inputs.")

    async def record_private_commitment(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import private_markets

        await self._private_plan("record_private_commitment", inputs)
        user = await self._me()
        out = await private_markets.record_commitment(self.session, await self._firm(), role=self.role, recorded_by=user.email if user else "unknown",
                                                      **self._private_terms(inputs, self._COMMITMENT_KEYS))
        out["message"] = "Recorded. " + self._private_message(out)
        return out

    async def record_private_fund_event(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import private_markets

        await self._private_plan("record_private_fund_event", inputs)
        user = await self._me()
        out = await private_markets.record_event(self.session, await self._firm(), role=self.role, recorded_by=user.email if user else "unknown",
                                                 **self._private_terms(inputs, self._EVENT_KEYS))
        out["message"] = "Recorded. No money moved. " + self._private_message(out)
        return out

    # ── What each agent is worth (B-593) ─────────────────────────────────────────────────────────

    async def read_agent_value(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import agent_value

        try:
            agent_value.check_reader(self.role)
            out = await agent_value.for_firm(self.session, await self._firm(), days=inputs.get("days"), agent_key=inputs.get("agent_key") or None)
        except agent_value.AgentValueError as exc:
            raise ExecutorError(str(exc))
        t, p = out["totals"], out["period"]
        text = (f"From {p['from']} to {p['to']}: {t['raised']} proposal(s) raised, {t['decided_by_person']} decided by a person, "
                f"about {t['hours_reclaimed']} hours reclaimed (an assumption: {out['hours_basis'].split(': ', 1)[1].split(';')[0]}).")
        if t["executed_alone"]:
            text += f" {t['executed_alone']} carried out by an agent on its own, not counted as hours."
        busy = [a for a in out["agents"] if a["raised"]]
        if busy:
            text += " " + "; ".join(f"{a['agent']}: {a['raised']} raised, {a['decided_by_person']} decided, tier {a['tier']['effective'] or 'not set'}"
                                    for a in busy[:6]) + "."
        text += " Keeping or narrowing a tier is a person's decision on its own control."
        out["message"] = text
        return out

    # ── Family governance and coverage (B-592) ──────────────────────────────────────────────────

    def _family_message(self, out: dict) -> str:
        on = [c["label"] for c in out["coverage"] if c["status"] == "on_file"]
        off = [c["label"] for c in out["coverage"] if c["status"] == "not_on_file"]
        text = f"{out['household']}: "
        ch = out["charter"]
        text += (f"a charter adopted {ch['adopted_on']} with {len(ch['members'])} member(s), {len(out['meetings'])} meeting(s) on record. "
                 if ch else "no family charter on file, which does not mean the family has none. ")
        nm = out["next_meeting"]
        if nm["due_on"]:
            text += f"The next meeting is due {nm['due_on']}" + (f", {nm['days_over']} days over. " if nm["overdue"] else ". ")
        elif ch:
            text += f"No next meeting date: {nm['basis']}. "
        text += f"On file: {', '.join(on) or 'nothing'}. Not on file: {', '.join(off) or 'nothing'}; someone else may hold it."
        return text

    async def read_family_office(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import family_office

        try:
            family_office.check_reader(self.role)
            out = await family_office.for_household(self.session, uuid.UUID(str(inputs.get("household_id"))), firm_id=self.firm_id)
        except family_office.FamilyOfficeError as exc:
            raise ExecutorError(str(exc))
        except ValueError:
            raise ExecutorError("Give the household's id.")
        if out is None:
            raise ExecutorError("Household not found.")
        out["message"] = self._family_message(out)
        return out

    _CHARTER_KEYS = ("household_id", "members", "adopted_on", "source_document", "decision_rules", "meeting_every_months")
    _MEETING_KEYS = ("household_id", "held_on", "attendees", "source_document", "covered", "decisions")

    async def _family_plan(self, tool_key: str, inputs: dict[str, Any]) -> dict:
        from app.aurea_core import family_office

        try:
            if tool_key == "record_family_charter":
                return await family_office.prepare_charter(self.session, await self._firm(), role=self.role, **self._private_terms(inputs, self._CHARTER_KEYS))
            return await family_office.prepare_meeting(self.session, await self._firm(), role=self.role, **self._private_terms(inputs, self._MEETING_KEYS))
        except family_office.FamilyOfficeError as exc:
            raise ExecutorError(str(exc))
        except TypeError:
            raise ExecutorError("Some required details are missing; read the tool's inputs.")

    async def record_family_charter(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import family_office

        await self._family_plan("record_family_charter", inputs)
        user = await self._me()
        out = await family_office.record_charter(self.session, await self._firm(), role=self.role, recorded_by=user.email if user else "unknown",
                                                 **self._private_terms(inputs, self._CHARTER_KEYS))
        out["message"] = "Recorded. " + self._family_message(out)
        return out

    async def record_family_meeting(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import family_office

        await self._family_plan("record_family_meeting", inputs)
        user = await self._me()
        out = await family_office.record_meeting(self.session, await self._firm(), role=self.role, recorded_by=user.email if user else "unknown",
                                                 **self._private_terms(inputs, self._MEETING_KEYS))
        out["message"] = "Recorded. " + self._family_message(out)
        return out

    # ── Life event signals (B-589) ─────────────────────────────────────────────────────────────

    def _signals_message(self, out: dict) -> str:
        from app.aurea_core import markets

        open_ = [s for s in out["signals"] if s["status"] == "open"]
        where = out.get("household") or ("your households" if out.get("scope") == "yours" else "the firm")
        if not open_:
            text = f"No open signals for {where} since {out['since']}."
        else:
            text = f"{len(open_)} open signal(s) for {where}: " + "; ".join(
                f"{s['label'].lower()} on {s['on']}" + (f" for {s['household']}" if out.get("scope") != "household" and s.get("household") else "")
                + (f", {markets.money(s['amount'], out['currency'])}" if s.get("amount") is not None else "")
                + f", may be {' or '.join(k.replace('_', ' ') for k in s['may_be'])}" for s in open_[:5]) + "."
            text += " Record one with record_life_event, or dismiss it with a reason; nothing is recorded from this."
        return text + " Not watched: " + "; ".join(out["not_watched"]) + "."

    async def read_life_signals(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import life_signals
        from app.models.identity import User

        hid = inputs.get("household_id")
        try:
            out = await life_signals.for_reader(self.session, await self._firm(), await self.session.get(User, self.user_id),
                                                uuid.UUID(str(hid)) if hid else None)
        except (life_signals.LifeSignalError, ValueError) as exc:
            raise ExecutorError(str(exc) if isinstance(exc, life_signals.LifeSignalError) else "Give the household's id.")
        out["message"] = self._signals_message(out)
        return out

    async def _signal_plan(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import life_signals
        from app.models.identity import User

        try:
            return await life_signals.prepare_dismiss(self.session, await self._firm(), await self.session.get(User, self.user_id),
                                                      household_id=inputs.get("household_id"), signal_key=inputs.get("signal_key"), reason=inputs.get("reason"))
        except life_signals.LifeSignalError as exc:
            raise ExecutorError(str(exc))

    async def dismiss_life_signal(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import life_signals
        from app.models.identity import User

        p = await self._signal_plan(inputs)
        out = await life_signals.dismiss(self.session, await self._firm(), await self.session.get(User, self.user_id),
                                         household_id=inputs.get("household_id"), signal_key=inputs.get("signal_key"), reason=inputs.get("reason"))
        out["message"] = f"Dismissed: {p['signal']['label'].lower()} on {p['signal']['on']}, with your reason on file. Nothing else changed."
        return out

    # ── Adviser capacity (B-588) ──────────────────────────────────────────────────────────────

    def _capacity_message(self, out: dict) -> str:
        if out["capacity"] is None:
            return (f"Capacity is not assessed: the firm has stated no households per adviser. On file: "
                    + "; ".join(f"{r['name']} leads {r['leads']}, {r['reviews_owed_this_year']} review(s) owed this year, {r['open_tasks']} open task(s)"
                                for r in out["advisers"]) + ".")
        return (f"Against {out['capacity']['households']} households per adviser: "
                + "; ".join(f"{r['name']} leads {r['leads']} ({r['headroom']} headroom), {r['reviews_owed_this_year']} review(s) owed this year"
                            for r in out["advisers"]) + f". {out['unassigned_households']} household(s) have no adviser. Nobody is assigned from this.")

    async def read_adviser_capacity(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import adviser_capacity
        from app.models.identity import User

        try:
            out = adviser_capacity.for_reader(await adviser_capacity.for_firm(self.session, self.firm_id), await self.session.get(User, self.user_id))
        except adviser_capacity.CapacityError as exc:
            raise ExecutorError(str(exc))
        out["message"] = self._capacity_message(out)
        return out

    async def _capacity_plan(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import adviser_capacity
        from app.models.identity import User

        try:
            return adviser_capacity.prepare_set(await self._firm(), await self.session.get(User, self.user_id),
                                                households=inputs.get("households"), reason=inputs.get("reason"))
        except adviser_capacity.CapacityError as exc:
            raise ExecutorError(str(exc))

    async def set_adviser_capacity(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import adviser_capacity
        from app.models.identity import User

        await self._capacity_plan(inputs)
        out = await adviser_capacity.set_capacity(self.session, await self._firm(), await self.session.get(User, self.user_id),
                                                  households=inputs.get("households"), reason=inputs.get("reason"))
        out["message"] = ("Capacity cleared: it is not assessed until one is stated." if out["capacity"] is None
                          else f"Capacity is {out['capacity']['households']} households per adviser. Nobody was assigned or moved.")
        return out

    async def read_succession(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import succession
        from app.models.identity import User

        try:
            plan = await succession.for_adviser(self.session, self.firm_id, inputs.get("adviser"))
            out = succession.for_reader(plan, await self.session.get(User, self.user_id))
        except succession.SuccessionError as exc:
            raise ExecutorError(str(exc))
        s = out["summary"]
        out["message"] = (f"{out['adviser']['name']}: {s['to_hand_over']} household(s) to hand over, {s['with_candidates']} with an adviser "
                          f"already on the team and {s['no_adviser_on_team']} with none, so a person names someone; {s['handed_over']} "
                          "handed over, each with an introduction drafted for the new adviser to send. Each hand-over is assign_adviser "
                          "with a reason; nothing has been reassigned.")
        # The letters for the person reading, if the hand-over was to them: quote it, and offer to send it in their name with
        # send_client_message, whose Confirm card shows the exact words. Nothing is sent from here.
        mine = [r for r in out["handed_over"] if r["to_user_id"] == str(self.user_id) and not r["wrote_since"]]
        for r in mine[:3]:
            out["message"] += (f"\n\nDraft introduction for {r['household']}, for you to send in your own name if you want "
                               f"(send_client_message with household_id {r['household_id']}; change any words first):\n{r['draft_letter']}")
        return out

    async def _team_change(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import teams
        from app.models.identity import User

        try:
            return await teams.prepare_change(self.session, self.firm_id, actor=await self.session.get(User, self.user_id),
                                              household_id=_parse_uuid(inputs.get("household_id") or "", "household_id"),
                                              action=inputs.get("action"), member=inputs.get("member"), role=inputs.get("role"),
                                              specialty=inputs.get("specialty"), since=inputs.get("since"), reason=inputs.get("reason"),
                                              today=await self._today())
        except teams.TeamError as exc:
            raise ExecutorError(str(exc))

    async def change_household_team(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import teams
        from app.models.identity import User

        p = await self._team_change(inputs)
        out = await teams.apply(self.session, self.firm_id, p, actor=await self.session.get(User, self.user_id))
        role = p["role"].replace("_", " ")
        out["message"] = (f"{p['member'].full_name} is on {p['household'].name}'s team as {role}." if p["action"] == "add"
                          else f"{p['member'].full_name} is no longer on {p['household'].name}'s team as {role}; kept on file.")
        return out

    async def _team_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        p = await self._team_change(inputs)
        role = p["role"].replace("_", " ") + (f" ({p['specialty']})" if p.get("specialty") else "")
        if p["action"] == "add":
            return [("Client", p["household"].name), ("Add", p["member"].full_name), ("Role", role),
                    ("Since", p["since"].isoformat()), ("Reason", p["reason"]), ("Lead adviser", "Unchanged")]
        return [("Client", p["household"].name), ("End", p["member"].full_name), ("Role", role), ("Reason", p["reason"]),
                ("Record", "Kept on file, with when and why")]

    async def create_task(self, inputs: dict[str, Any]) -> dict[str, Any]:
        task, _ = await self._new_task(inputs)
        self.session.add(task)
        return await self._task_result(task, f"Added '{task.title}'.")

    async def _referral(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import tasks
        from app.models.governance import Recommendation
        from app.models.identity import User

        rec = await self.session.get(Recommendation, _parse_uuid(inputs.get("recommendation_id") or "", "recommendation_id"))
        try:
            return await tasks.prepare_referral(self.session, self.firm_id, rec, reason=inputs.get("reason"),
                                                by=await self.session.get(User, self.user_id),
                                                due_date=await self._task_due(inputs.get("due_date")))
        except tasks.TaskError as exc:
            raise ExecutorError(str(exc))

    async def refer_proposal(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import tasks

        p = await self._referral(inputs)
        task = tasks.referral(self.firm_id, p, self.user_id)
        self.session.add(task)
        return await self._task_result(task, f"'{p['proposal'].title}' is with {p['adviser'].full_name} to decide. The proposal is unchanged.")

    async def _report(self, inputs: dict[str, Any]):
        from app.aurea_core import reports

        try:
            return await reports.get(self.session, self.firm_id, _parse_uuid(inputs.get("report_id") or "", "report_id"))
        except reports.ReportError as exc:
            raise ExecutorError(str(exc))

    async def read_reports(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """The Reports page's list and one report (api.engage.list_reports / get_report). Only this
        firm's reports, and a household is read back inside the firm before it filters anything."""
        from app.aurea_core import reports

        if inputs.get("report_id"):
            report = await self._report(inputs)
            view = (await reports.views(self.session, self.firm_id, [report], full=True))[0]
            return {"reports": [view], "shown": 1, "total": 1, "status": view["status"],
                    "drafts": int(view["status"] == "draft"), "client_ready": int(view["status"] == "client_ready"),
                    "awaiting_decision": int(view["awaiting_decision"]),
                    "message": f"'{report.title}' for {view['household_name']}, {view['n_sections']} section(s)."}
        status = str(inputs.get("status") or "all").strip().lower()
        if status not in reports.STATUSES:
            raise ExecutorError(f"There is no report status '{status}'. Use {', '.join(reports.STATUSES)}.")
        household_id = (await self._own_household(inputs["household_id"])).id if inputs.get("household_id") else None
        rows = await reports.for_firm(self.session, self.firm_id, status=status, household_id=household_id)
        all_views = await reports.views(self.session, self.firm_id, rows)
        shown = all_views[:self._limit(inputs.get("limit"), 20, 50)]
        drafts = sum(1 for v in all_views if v["status"] == "draft")
        ready = sum(1 for v in all_views if v["status"] == "client_ready")
        waiting = sum(1 for v in all_views if v["awaiting_decision"])
        return {
            "reports": shown, "shown": len(shown), "total": len(all_views), "status": status,
            "drafts": drafts, "client_ready": ready, "awaiting_decision": waiting,
            "message": (f"{len(all_views)} report(s)" + (f"; showing {len(shown)}" if len(shown) < len(all_views) else "")
                        + f". {drafts} draft, {ready} with clients, {waiting} awaiting a decision."),
        }

    async def _withdrawal(self, inputs: dict[str, Any]):
        """The report and the proposal that put it with the client, or why it cannot be taken back."""
        from app.aurea_core import reports

        report = await self._report(inputs)
        if str(report.status) != "client_ready":
            raise ExecutorError(f"'{report.title}' is not with the client.")
        rec = (await reports.proposals(self.session, self.firm_id)).get(str(report.id))
        if not reports.withdrawable(report, rec):
            raise ExecutorError(f"'{report.title}' has no approved proposal on record, so it cannot be withdrawn here.")
        return report, rec

    async def withdraw_report(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Roll back the proposal that published the report, through the same exactly-once,
        role-checked path the Recommendations page uses (app.atlas.runtime.rollback)."""
        from app.atlas.runtime import rollback
        from app.aurea_core import reports
        from app.core import decision_rights
        from app.models.identity import User

        report, rec = await self._withdrawal(inputs)
        try:
            decision_rights.check(self.role, rec.agent_key, "rollback")
        except decision_rights.DecisionForbidden as exc:
            raise ExecutorError(str(exc))
        user = await self.session.get(User, self.user_id)
        try:
            await rollback(self.session, firm=await self._firm(), recommendation=rec, actor_id=self.user_id,
                           actor_label=f"{user.full_name} ({user.role})", note=inputs.get("note"))
        except ValueError as exc:
            raise ExecutorError(str(exc))
        view = (await reports.views(self.session, self.firm_id, [report]))[0]
        return {"reports": [view], "shown": 1, "total": 1, "status": view["status"], "drafts": 1, "client_ready": 0,
                "awaiting_decision": 0, "message": f"'{report.title}' is withdrawn: {view['household_name']} can no longer read it."}

    async def read_messages(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """The Messages page's inbox and one thread (api.engage.message_inbox / message_thread).
        Only this firm's, and it marks nothing read: that is for a person opening the thread."""
        from app.aurea_core import messages

        limit = self._limit(inputs.get("limit"), 20, 50)
        if inputs.get("household_id"):
            household = await self._own_household(inputs["household_id"])
            rows = await messages.thread(self.session, self.firm_id, household.id, withdrawn=True)    # marked, for staff
            from app.aurea_core import communications

            firm = await self._firm()
            shown = rows[-limit:]
            waiting = messages.unread(rows)
            return {
                "scope": "household", "household_id": str(household.id), "household_name": household.name,
                "messages": [messages.view(m, firm) for m in shown], "shown": len(shown), "total": len(rows), "unread": waiting,
                "needs_reply": messages.reply_owed(rows), "retention": communications.retention(firm),
                "message": (f"{len(rows)} message(s) with {household.name}"
                            + (f"; showing the latest {len(shown)}" if len(shown) < len(rows) else "")
                            + f". {waiting} unread."),
            }
        threads = await messages.inbox(self.session, self.firm_id)
        shown = threads[:limit]
        waiting = sum(t["unread"] for t in threads)
        owed = sum(1 for t in threads if t["needs_reply"])
        return {
            "scope": "firm", "threads": shown, "shown": len(shown), "total": len(threads),
            "unread": waiting, "needs_reply": owed,
            "message": (f"{len(threads)} client thread(s)" + (f"; showing {len(shown)}" if len(shown) < len(threads) else "")
                        + f". {waiting} unread, {owed} waiting for a reply."),
        }

    async def _client_message(self, inputs: dict[str, Any]):
        """The household and the words, checked. Shared by the Confirm card and the send."""
        from app.aurea_core import messages

        household = await self._own_household(inputs.get("household_id") or "")
        if not (inputs.get("body") or "").strip() and (inputs.get("template") or "").strip():
            return household, ""        # a template's own approved wording goes: whatsapp.plan reads and checks it
        # The gate every message passes (messages.compose): refused before its card and again at Confirm.
        try:
            body = await messages.compose(self.session, await self._firm(), household.id, inputs.get("body"))
        except messages.MessageError as exc:
            raise ExecutorError(str(exc))
        return household, body

    async def _message_plan(self, household, inputs: dict[str, Any], body: str) -> dict[str, Any]:
        """The words, language and channel a message would go in, with every rule checked (aurea_core/whatsapp.py)."""
        from app.aurea_core import messages, whatsapp

        if (inputs.get("translation") or "").strip() and body != str(inputs.get("body") or "").strip():
            raise ExecutorError("This message names a product, so its document or disclosure is added in English. Put that wording in the translation too, "
                                "or send the English alone.")
        try:
            return await whatsapp.plan(self.session, await self._firm(), household, body=body, translation=inputs.get("translation"),
                                       channel=inputs.get("channel"), template=inputs.get("template"))
        except (whatsapp.WhatsappError, messages.MessageError) as exc:
            raise ExecutorError(str(exc))

    async def _promotion_gate(self, inputs: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
        """B-332: a promotional message of an Indian firm cites an advertisement approval whose approved wording is the wording that goes. A plain message
        passes unchanged. Shared by the Confirm card and the send, so the card shows what the send will check."""
        from app.aurea_core import messages

        try:
            return await messages.promotion(self.session, await self._firm(), plan["local"], promotional=inputs.get("promotional"),
                                            approval_id=inputs.get("ad_approval_id"))
        except messages.MessageError as exc:
            raise ExecutorError(str(exc))

    async def send_client_message(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import messages
        from app.models.identity import User

        from app.aurea_core import ad_approval, whatsapp

        household, body = await self._client_message(inputs)
        plan = await self._message_plan(household, inputs, body)
        promotion = await self._promotion_gate(inputs, plan)
        user = await self.session.get(User, self.user_id)
        sent = messages.from_firm(self.firm_id, household.id, plan["local"], author=user.full_name)
        self.session.add(sent)
        await self.session.flush()
        if promotion["required"]:
            await ad_approval.cite(self.session, await self._firm(), kind="message", item_id=sent.id, household_id=household.id,
                                   approval_id=promotion["approval"]["approval_id"], text=plan["local"], by=user.email)
        delivery = None
        if plan["channel"] != "portal" or plan["translation_state"] != "english":
            try:
                delivery = await whatsapp.submit(self.session, await self._firm(), household, sent, plan, by=await self._shelf_user())
            except whatsapp.WhatsappError as exc:
                raise ExecutorError(str(exc))
        rows = await messages.thread(self.session, self.firm_id, household.id)
        said = f"Sent to {household.name}."
        if delivery and plan["channel"] == "whatsapp":
            said = (f"Handed to WhatsApp for {household.name}; the channel reports it {delivery['state']}." if delivery["statuses"]
                    else f"Handed to WhatsApp for {household.name}; the channel has reported no status yet, so it is not described as delivered.")
        return {"scope": "household", "household_id": str(household.id), "household_name": household.name,
                "messages": [messages.view(sent)], "shown": 1, "total": len(rows), "unread": messages.unread(rows),
                "needs_reply": False, "delivery": delivery, "language": plan["sent_language"], "translation": plan["translation_state"],
                "message": said}

    @staticmethod
    def _ips_decision_preview(rec, inputs: dict[str, Any]) -> dict[str, Any]:
        """Accepting a breach names what is being set aside, and is refused here with no reason, where
        the adviser can still give one, rather than after the decision is recorded."""
        from datetime import date as _date

        from app.aurea_core import firm_time

        if str(rec.status) != "proposed":
            raise ExecutorError(f"Already {rec.status}")
        action, note = str(inputs.get("action") or ""), str(inputs.get("note") or "").strip()
        if action == "approve" and len(note) < 3:
            raise ExecutorError("Accepting a breach needs the reason. Ask the adviser for it.")
        until = (rec.payload or {}).get("accept_until")
        return {"rows": [{"label": k, "value": str(v)} for k, v in (
            ("Mandate", rec.subject_label), ("Breaches", rec.summary),
            ("Decision", f"Accept until {firm_time.spoken(_date.fromisoformat(until))}" if action == "approve" and until else action.title()),
            ("Reason", note),
        ) if v]}

    async def _proposal_preview(self, rec, action: str, note: str | None) -> list[tuple[str, Any]]:
        """Any proposal: which one, what deciding it does, and for one that trades, each order and what
        it leaves in cash. This is the card a person approves real orders on."""
        from app.aurea_core import licences, markets
        from app.conduit.execution import venue_for_firm
        from app.core import decision_rights

        if action not in ("approve", "modify", "dismiss"):
            raise ExecutorError("Revise re-runs the agent, so it is done on the Recommendations page. Here a proposal can be approved, modified or dismissed."
                                if action == "revise" else f"Invalid action: {action}. Must be approve, modify, or dismiss")
        try:
            decision_rights.check(self.role, rec.agent_key, action)
            decision_rights.named_decider(self.role, self.user_id, rec.agent_key, rec.payload, action)
        except decision_rights.DecisionForbidden as exc:
            raise ExecutorError(str(exc))
        if str(rec.status) != "proposed":
            raise ExecutorError(f"Already {rec.status}")

        firm = await self._firm()
        say = markets.money_for(firm)
        trades = self._proposed_trades(rec)
        orders = trades.get("orders") or []
        mandate = await self.session.get(Mandate, rec.subject_id) if rec.subject_type == "mandate" and rec.subject_id else None
        track = licences.track_for(firm, mandate) if orders and mandate else None
        waits = track is not None and (track.per_trade_consent or not track.may_execute)
        decision = {"dismiss": "Dismiss: nothing is placed and the proposal closes",
                    "modify": "Approve as modified",
                    "approve": ("Approve: the orders wait for the client's consent" if waits
                                else "Approve: the order is placed now" if len(orders) == 1
                                else f"Approve: {len(orders)} orders are placed now" if orders else "Approve")}[action]
        rows: list[tuple[str, Any]] = [("Decision", decision), ("Proposal", rec.title), ("Client", rec.subject_label)]
        from app.aurea_core import new_money, stp_holds

        if not orders:
            return [*rows, ("Agent", str(rec.agent_key).replace("_", " ")),
                    *new_money.card_rows(rec.modified_payload or rec.payload or {}, say, with_approval=False),   # B-435
                    *await stp_holds.card_rows(self.session, firm, rec.modified_payload or rec.payload or {}, []),   # B-458
                    ("On approval", self._on_approval(rec) if action in ("approve", "modify") else None), ("Note", (note or "").strip() or None)]

        for n, o in enumerate(orders, 1):
            units = f"{float(o['quantity'] or 0):,.3f}".rstrip("0").rstrip(".")
            rows.append((f"Order {n}", f"{str(o['side']).title()} {units} {o['symbol']}, {say(float(o['est_value'] or 0))}"))
        accounts = {uuid.UUID(str(o["account_id"])) for o in orders if o.get("account_id")}
        cash = float((await self.session.execute(
            select(func.coalesce(func.sum(Account.cash_balance), 0)).where(
                Account.firm_id == self.firm_id, Account.id.in_(list(accounts))))).scalar_one())
        moved = sum(float(o["est_value"] or 0) * (1 if o["side"] == "sell" else -1) for o in orders)
        gain, budget = trades.get("estimated_realised_gain"), trades.get("cgt_budget")
        venue = venue_for_firm(firm)
        if getattr(venue, "refusal", None) and action in ("approve", "modify"):   # B-165: the book's owner takes no orders
            raise ExecutorError(venue.refusal)
        # An Indian proposal with no budget says so, rather than reading as inside one (B-425).
        unbudgeted = ", no budget on file" if (rec.modified_payload or rec.payload or {}).get("india_tax") else ""
        # Where each selling taxpayer's budget stands today, and an approval that would pass it refused before the card (B-433).
        from app.aurea_core import gain_budget

        budgets = (await gain_budget.review_orders(self.session, firm, orders, exclude_recommendation=rec.id, what="this proposal")
                   if action in ("approve", "modify") else [])
        over = [b["refused"] for b in budgets if b["refused"]]
        if over:
            raise ExecutorError(" ".join(over))
        # What these orders cost besides tax, worked today, and an approval a hold on loaded units would stop (B-434).
        from app.aurea_core import frictions

        costs, drawn_rows = None, []
        if action in ("approve", "modify"):
            placed = (rec.modified_payload or rec.payload or {}).get("order_set") or []     # the orders whole, ids included
            # A systematic transfer (B-458): the rebalancer's own sale of its source is not approved; the rest is shown.
            drawn = await stp_holds.refusals(self.session, firm, rec, placed)
            if drawn:
                raise ExecutorError(f"{' '.join(drawn)} Run the agent again for a fresh set.")
            drawn_rows = await stp_holds.card_rows(self.session, firm, rec.modified_payload or rec.payload or {}, placed)
            if mandate is not None and mandate.firm_id == self.firm_id:
                loaded = await frictions.hold_conflicts(self.session, firm, mandate, placed)
                if loaded:
                    raise ExecutorError(f"This mandate holds loaded units. {' '.join(loaded)} Run the agent again for a fresh set.")
            costs = await frictions.for_orders(self.session, firm=firm, orders=placed)
        of_what = "of gain left in the budget" if any(b["amount"] is not None for b in budgets) else "budget"
        worked = trades.get("model_version")
        from app.aurea_core import fund_switches, scheme_lines

        switched = await fund_switches.card_rows(self.session, firm, orders) if action in ("approve", "modify") else []   # B-438
        from app.aurea_core import nav_day

        nav_rows = await nav_day.card_rows(self.session, firm, orders, waits=waits) if action in ("approve", "modify") else []   # B-464
        if waits and action in ("approve", "modify"):     # a campaign's last day and chase for the request approval raises (B-479)
            from app.aurea_core import consent_requests

            stale = await consent_requests.approval_refusal(self.session, firm, rec)
            if stale:
                raise ExecutorError(stale)
            nav_rows = [*await consent_requests.approval_rows(self.session, firm, rec), *nav_rows]
        return [*rows, *switched, *nav_rows, ("Model version", f"{worked['model']} {worked['label']}" if worked else None),
                *scheme_lines.card_rows(rec.modified_payload or rec.payload or {}),   # what is not bought as the model names it (B-432)
                # Free cash and SIP flow before any trim, and the task approval raises (B-435).
                *(new_money.card_rows(rec.modified_payload or rec.payload or {}, say, with_approval=True)
                  if action in ("approve", "modify") else []),
                ("Cash, before fees", f"{say(cash)} becomes {say(cash + moved)}"),
                ("Realised gain", f"{say(float(gain))} of {'a ' if of_what == 'budget' else ''}{say(float(budget))} {of_what}"
                 if gain is not None and budget is not None else say(float(gain)) + unbudgeted if gain is not None else None),
                *[("Gain budget", gain_budget.said(b, say)) for b in budgets],
                *frictions.card_rows(costs, say),
                *drawn_rows,
                ("Venue", getattr(venue, "label", None) or (venue.key if venue.reaches_market else "Paper: real prices and book entries, no market reached")),
                ("Note", (note or "").strip() or None)]

    async def _billing_decision_rows(self, rec, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """A billing run's Confirm card (B-501): every gate worked as approving would work it now."""
        from app.aurea_core import fee_gates

        action, note = str(inputs.get("action") or ""), inputs.get("note")
        accept = str(inputs.get("accept_price_checks") or "").lower() == "true"
        head = await self._proposal_preview(rec, action, None if accept else note)   # rights and status refused first
        changed = None
        if accept:
            try:
                changed = fee_gates.acceptance(rec, action, note)
            except ValueError as exc:
                raise ExecutorError(str(exc))
        if action not in ("approve", "modify"):
            return head
        why = fee_gates.approval_refusal(rec, note=note, changed=changed)
        if why:
            raise ExecutorError(why)
        payload = changed or rec.payload or {}
        return [*head, *await fee_gates.card_rows(self.session, self.firm_id, rec, acknowledge=payload.get("acknowledge") or [],
                                                  reason=fee_gates.reason_given(payload, note))]

    async def _report_decision_preview(self, inputs: dict[str, Any]) -> dict[str, Any] | None:
        """A decision on a report's proposal names the report, because approving it puts it in front
        of the client. Every other proposal names itself. An id that resolves to none of this firm's
        proposals is refused, so a card never asks someone to approve nothing it can name."""
        from app.aurea_core import reports
        from app.models.enums import AgentKey
        from app.models.governance import Recommendation

        def card(pairs) -> dict[str, Any]:
            return {"rows": [{"label": k, "value": str(v)} for k, v in pairs if v]}

        rec = await self.session.get(Recommendation, _parse_uuid(inputs.get("recommendation_id") or "", "recommendation_id"))
        if rec is None or rec.firm_id != self.firm_id:
            raise ExecutorError("That is not a proposal on file here. Look it up with read_recommendations this turn and use its id.")
        from app.aurea_core import client_outreach

        if str(inputs.get("message") or "").strip() and not client_outreach.sends_words(rec.agent_key):
            raise ExecutorError("A message is given only with a client-care proposal, whose approval sends it. Nothing is sent by this one.")
        if str(inputs.get("action") or "") in ("approve", "modify"):
            from app.aurea_core import pre_advice
            from app.models.tenant import Firm

            why = await pre_advice.refusal(self.session, await self.session.get(Firm, self.firm_id), rec)
            if why:
                raise ExecutorError(why)
            from app.aurea_core import pms

            why = await pms.refusal(self.session, await self.session.get(Firm, self.firm_id), rec)
            if why:
                raise ExecutorError(why)
            from app.aurea_core import model_governance

            why = await model_governance.refusal(self.session, await self.session.get(Firm, self.firm_id), rec)
            if why:
                raise ExecutorError(why)
            if str(rec.status) == "proposed":
                if client_outreach.sends_words(rec.agent_key):
                    return card(await self._outreach_preview(rec, inputs, str(inputs["action"])))
                from app.aurea_core import reports as report_gates

                why = await report_gates.proposal_refusal(self.session, await self._firm(), rec, user_id=self.user_id)     # B-498, B-499
                if why:
                    raise ExecutorError(why)
        if str(rec.agent_key) == AgentKey.BILLING.value:      # B-501: what is issued, what is taken, and why anything is not
            return card(await self._billing_decision_rows(rec, inputs))
        if str(inputs.get("accept_price_checks") or "").lower() == "true":
            raise ExecutorError("Price checks are accepted only on a billing run.")
        if rec is not None and rec.firm_id == self.firm_id and str(rec.agent_key) == AgentKey.IPS_MONITORING.value:
            return self._ips_decision_preview(rec, inputs)
        if str(rec.agent_key) == AgentKey.SCHEME_WATCH.value:
            return await self._watch_decision_preview(rec, inputs)
        if rec is not None and rec.firm_id == self.firm_id and str(rec.agent_key) == AgentKey.PROTECTION_PLANNING.value:
            if str(rec.status) != "proposed":
                raise ExecutorError(f"Already {rec.status}")
            action = str(inputs.get("action") or "")
            return {"rows": [{"label": k, "value": str(v)} for k, v in (
                ("Client", rec.subject_label), ("Gaps", rec.summary),
                ("Decision", "Approve, and add a task to review this cover" if action == "approve" else action.title()),
            ) if v]}
        if rec is None or rec.firm_id != self.firm_id:
            return None
        action, note = str(inputs.get("action") or ""), inputs.get("note")
        if str(rec.agent_key) not in reports.REPORT_AGENTS:
            pairs = await self._proposal_preview(rec, action, note)
            warning = await self._certification_warning(rec) if action in ("approve", "modify") else None
            return card([*pairs, ("Warning", warning)] if warning else pairs)
        report = await reports.of_proposal(self.session, self.firm_id, rec.payload)
        if report is None:
            return card(await self._proposal_preview(rec, action, note))
        if str(rec.status) != "proposed":
            raise ExecutorError(f"Already {rec.status}")
        from app.aurea_core import plan_summary, quarterly_pack, report_basis, report_release
        from app.core import decision_rights

        # Who may take this decision on a report is said before its card, whichever report it is (B-499).
        try:
            decision_rights.check(self.role, rec.agent_key, action)
            decision_rights.named_decider(self.role, self.user_id, rec.agent_key, rec.payload, action)
        except decision_rights.DecisionForbidden as exc:
            raise ExecutorError(str(exc))
        if plan_summary.is_summary(report):
            # It goes out only while its baseline is the plan's current one and still deliverable (B-196).
            if action in ("approve", "modify"):
                why = await plan_summary.still_current(self.session, self.firm_id, report)
                if why:
                    raise ExecutorError(f"Not published: {why}")
            household = await self.session.get(Household, report.household_id)
            d = report.data or {}
            return {"rows": [{"label": k, "value": str(v)} for k, v in (
                ("Plan summary", household.name if household else report.title), ("Plan", f"v{d.get('plan_version')}"),
                ("Figures frozen on", d.get("as_of")), ("Assumptions", (d.get("figures") or {}).get("assumption_version")),
                ("Sections", len(report.sections or [])), *report_basis.card_rows(d),
                ("Decision", "Approve, and the client can read it; no delivery is recorded" if action == "approve" else action.title()),
            ) if v]}
        household = await self.session.get(Household, report.household_id)
        action = str(inputs.get("action") or "")
        # How old its figures are at the moment of approval, and a warning past a month (B-55): approving puts them in
        # front of the client as they were taken. A draft that does not say when has no age given.
        from app.aurea_core import firm_time

        old = reports.age(report, firm_time.today(await self._firm()))
        return {"rows": [{"label": k, "value": str(v)} for k, v in (
            ("Report", report.title), ("Client", household.name if household else None), ("Period", report.period),
            ("Figures as of", f"{old['as_of']} · {old['days']} day(s) old" if old["as_of"] else "Not recorded"),
            ("Stale", f"{old['days']} days old · over {old['stale_after_days']} · redraft first" if old["stale"] else None),
            *report_basis.card_rows(report.data), *quarterly_pack.card_rows(report.data),
            *(await report_release.card_rows(self.session, await self._firm(), report)
              if action in ("approve", "modify") else []),          # B-513
            ("Decision", "Approve, and the client can read it" if action == "approve" else action.title()),
        ) if v]}

    async def preview_change(self, tool_key: str, inputs: dict[str, Any]) -> dict[str, Any] | None:
        """What a Confirm card names, so a person confirms this task and not "a task": the record
        and the change, read now, as label and value rows. Raises what executing would raise, so
        a change that would only fail is refused instead of offered. None for a tool without one."""
        from app.core.tools import coerce_inputs

        inputs = coerce_inputs(tool_key, inputs)
        def rows(*pairs: tuple[str, Any]) -> dict[str, Any]:
            return {"rows": [{"label": k, "value": str(v)} for k, v in pairs if v]}

        from app.aurea_core import firm_time, tasks

        nz_card = await self._nz_register_preview(tool_key, inputs)      # B-735 to B-737, B-795: None for any other firm
        if nz_card is not None:
            return rows(*nz_card)
        if tool_key in ("record_nz_registration", "record_outsourcing"):      # B-735, B-737
            return rows(*await self._nz_registers_gated_preview(tool_key, inputs))
        if tool_key == "decide_recommendation":
            return await self._report_decision_preview(inputs)
        if tool_key in ("resolve_surveillance_flag", "escalate_surveillance_flag", "evaluate_agents"):
            return rows(*await self._supervision_preview(tool_key, inputs))
        if tool_key in ("create_skill", "update_skill", "delete_skill", "clone_skill"):
            return rows(*await self._skill_preview(tool_key, inputs))
        if tool_key == "start_book_batch":
            return rows(*await self._batch_preview(inputs))
        if tool_key == "record_questionnaire":
            return rows(*await self._questionnaire_preview(inputs))
        if tool_key == "run_skill":
            return rows(*await self._run_skill_preview(inputs))
        if tool_key == "withdraw_report":
            report, _ = await self._withdrawal(inputs)
            household = await self.session.get(Household, report.household_id)
            return rows(("Report", report.title), ("Client", household.name if household else None),
                        ("Period", report.period),
                        ("Published", firm_time.spoken(firm_time.today(await self._firm(), report.published_at))
                         if report.published_at else None))
        if tool_key == "send_client_message":
            from app.models.identity import User

            from app.aurea_core import ad_approval, whatsapp

            household, body = await self._client_message(inputs)
            sender = await self.session.get(User, self.user_id)
            plan = await self._message_plan(household, inputs, body)
            promotion = await self._promotion_gate(inputs, plan)
            return rows(("To", household.name), ("From", sender.full_name if sender else None),
                        *whatsapp.card_rows(plan), *ad_approval.card_rows(promotion), *await self._advertising_rows(plan["local"]),
                        *(await self._advertising_rows(plan["english"]) if plan["english"] != plan["local"] else []))
        if tool_key == "send_consent_request":      # B-479: the exact words
            return rows(*await self._consent_send_preview(inputs))
        if tool_key in ("record_client_review", "set_review_cadence", "book_client_review"):
            return rows(*await self._review_preview(tool_key, inputs))
        if tool_key == "record_ips":
            return rows(*await self._ips_preview(inputs))
        if tool_key in ("record_protection_policy", "end_protection_policy", "record_income", "set_care_assumptions"):
            return rows(*await self._protection_preview(tool_key, inputs))
        if tool_key == "record_product_approval_part":
            return rows(*await self._product_approval_preview(tool_key, inputs))
        if tool_key in ("record_savings_contribution", "record_ssy_consideration"):
            return rows(*await self._savings_checks_preview(tool_key, inputs))
        if tool_key in ("record_bond_facts", "record_reit_distribution"):
            return rows(*await self._bonds_preview(tool_key, inputs))
        if tool_key in ("record_securities_loan", "close_securities_loan"):
            return rows(*await self._securities_loan_preview(tool_key, inputs))
        if tool_key == "record_debt_facts":
            return rows(*await self._debt_facts_preview(tool_key, inputs))
        if tool_key == "record_etf_facts":
            return rows(*await self._etf_facts_preview(tool_key, inputs))
        if tool_key in ("record_overseas_fund_headroom", "record_gift_city_fund", "record_foreign_holding"):
            return rows(*await self._international_routes_preview(tool_key, inputs))
        if tool_key in ("record_health_policy", "end_health_policy", "set_health_cover_figure", "record_policy_values"):
            return rows(*await self._health_preview(tool_key, inputs))
        if tool_key in ("record_claim_ratio", "record_commercial_annuity"):
            return rows(*await self._insurance_facts_preview(tool_key, inputs))
        if tool_key in ("record_retirement_contribution", "record_annuity_rate", "record_ups_membership", "end_retirement_record"):
            return rows(*await self._retirement_stack_preview(tool_key, inputs))
        if tool_key == "record_emergency_fund":
            return rows(*await self._planning_measures_preview(inputs))
        if tool_key == "decide_risk_profile":
            return rows(*await self._risk_preview(inputs))
        if tool_key == "set_risk_profile_refresh":
            return rows(*await self._risk_refresh_preview(inputs))
        if tool_key in ("record_balance_item", "end_balance_item"):
            return rows(*await self._balance_preview(tool_key, inputs))
        if tool_key in ("record_held_away_holding", "end_held_away_holding"):
            return rows(*await self._held_away_preview(tool_key, inputs))
        if tool_key in ("request_cash_movement", "record_cash_paid", "cancel_cash_request", "record_standing_instruction", "end_standing_instruction", "start_phase_in", "end_phase_in"):
            return rows(*await self._cash_preview(tool_key, inputs))
        if tool_key in ("record_sip", "end_sip"):
            return rows(*await self._sip_preview(tool_key, inputs))
        if tool_key in ("record_sip_debit", "record_sip_follow_up", "record_sip_pause"):
            return rows(*await self._sip_failure_preview(tool_key, inputs))
        if tool_key in ("record_stp", "end_stp"):
            return rows(*await self._stp_preview(tool_key, inputs))
        if tool_key == "record_pan":
            return rows(*await self._pan_preview(inputs))
        if tool_key == "record_native_name":
            return rows(*await self._native_name_preview(inputs))
        if tool_key == "record_guardrail_terms":
            return rows(*await self._guardrail_preview(inputs))
        if tool_key in ("record_employer_benefit", "end_employer_benefit"):
            return rows(*await self._benefit_preview(tool_key, inputs))
        if tool_key == "set_plan_tier":
            return rows(*await self._plan_tier_preview(inputs))
        if tool_key in ("record_trusted_contact", "record_estate_document", "record_life_event", "record_discovery_note"):
            return rows(*await self._file_preview(tool_key, inputs))
        if tool_key in ("raise_estate_review", "record_care_funding"):
            return rows(*await self._estate_care_preview(tool_key, inputs))
        if tool_key in ("record_recommendation", "record_advice_outcome"):
            return rows(*await self._advice_preview(tool_key, inputs))
        if tool_key in ("load_price_history", "withdraw_price_history"):
            return rows(*await self._price_history_preview(tool_key, inputs))
        if tool_key == "record_benchmark_basis":
            return rows(*await self._benchmark_preview(inputs))
        if tool_key in ("accept_report_prices", "record_return_band", "disposition_return_outlier", "restate_report",
                        "record_report_delivery"):
            return rows(*await self._report_release_preview(tool_key, inputs))
        if tool_key in ("open_quarter_close", "plan_close_step", "draft_quarter_packs"):
            return rows(*await self._quarter_close_preview(tool_key, inputs))
        if tool_key in ("record_pack_template", "record_pack_disclosure"):
            return rows(*await self._report_pack_preview(tool_key, inputs))
        if tool_key == "record_return_policy":
            return rows(*await self._return_policy_preview(inputs))
        if tool_key == "record_program_selection":
            return rows(*await self._program_selection_preview(inputs))
        if tool_key == "record_program_quote":
            return rows(*await self._program_quote_preview(inputs))
        if tool_key == "record_wrapper_comparison":
            return rows(*await self._wrapper_comparison_preview(inputs))
        if tool_key == "record_unbundling_comparison":
            return rows(*await self._unbundling_preview(inputs))
        if tool_key == "record_plan_exception":
            return rows(*await self._plan_exception_preview(inputs))
        if tool_key == "record_gain_budget":
            return rows(*await self._gain_budget_preview(inputs))
        if tool_key == "set_load_hold":
            return rows(*await self._load_hold_preview(inputs))
        if tool_key == "set_new_money_months":
            return rows(*await self._new_money_preview(inputs))
        if tool_key in ("record_instrument_screen", "record_overlay_terms"):
            return rows(*await self._overlay_preview(tool_key, inputs))
        if tool_key == "adopt_transition_plan":
            return rows(*await self._transition_preview(inputs))
        if tool_key in ("propose_model_version", "decide_model_version", "record_model_review", "retire_model", "move_mandate_model"):
            return rows(*await self._model_preview(tool_key, inputs))
        if tool_key == "open_model_campaign":
            return rows(*await self._campaign_preview(inputs))
        if tool_key == "close_model_campaign":      # B-480
            return rows(*await self._campaign_close_preview(inputs))
        if tool_key in ("record_fund_acceptance", "record_order_euin", "record_scheme_document", "record_distribution_disclosure",
                        "record_agreement_item", "record_aif_commitment", "record_aif_drawdown", "record_aif_payment", "record_estamp",
                        "record_trust_owners"):
            return rows(*await self._agreements_preview(tool_key, inputs))
        if tool_key in ("record_estate_wish", "record_will_check", "record_treaty_certificate", "record_residence_move"):
            return rows(*await self._estate_nri_preview(tool_key, inputs))
        if tool_key in ("record_ad_approval_step", "set_ad_approval_period", "record_ad_placement", "record_ad_disclosure_block"):   # B-565
            return rows(*await self._ad_library_preview(tool_key, inputs))
        if tool_key in ("record_audit", "record_audit_step", "record_audit_finding", "record_finding_step", "record_regulator_action"):   # B-561
            return rows(*await self._audit_findings_preview(tool_key, inputs))
        if tool_key in ("set_ai_use", "set_ai_use_bar", "record_ai_evaluation", "run_ai_evaluation", "withdraw_ai_evaluation", "accept_ai_change"):   # B-606 to B-608
            return rows(*await self._ai_register_preview(tool_key, inputs))
        if tool_key in ("record_data_notice", "record_data_request"):   # B-609, B-610
            return rows(*await self._data_protection_preview(tool_key, inputs))
        if tool_key == "freeze_audit_binder":      # B-562
            return rows(*await self._audit_binder_preview(tool_key, inputs))
        if tool_key in ("record_compliance_training", "record_escalation_rehearsal", "record_aml_test_plan"):   # B-573
            return rows(*await self._pmla_supervision_preview(tool_key, inputs))
        if tool_key in ("draw_advice_audit", "record_advice_audit"):
            return rows(*await self._advice_audit_preview(tool_key, inputs))
        if tool_key in ("record_error", "record_error_step", "review_error"):      # B-476
            return rows(*await self._error_register_preview(tool_key, inputs))
        if tool_key == "record_transaction_step":      # B-466
            return rows(*await self._txn_register_preview(inputs))
        if tool_key in ("import_statement_file", "record_statement_reference", "record_feed_expected", "set_recon_tolerances"):      # B-470
            return rows(*await self._statement_file_preview(tool_key, inputs))
        if tool_key in ("record_incident", "record_incident_step", "record_playbook", "record_drill", "record_change_freeze",
                        "record_notification_tree"):   # B-477, B-612
            return rows(*await self._incident_preview(tool_key, inputs))
        if tool_key in ("record_break_follow_up", "record_recon_review", "issue_recon_certificate", "set_recon_age_bands"):      # B-472
            return rows(*await self._recon_queue_preview(tool_key, inputs))
        if tool_key == "record_market_holidays":      # B-468
            return rows(*await self._market_holiday_preview(inputs))
        if tool_key in ("record_corporate_action", "record_election", "verify_entitlement"):      # B-469
            return rows(*await self._holder_action_preview(tool_key, inputs))
        if tool_key == "record_tax_inputs":
            return rows(*await self._tax_inputs_preview(inputs))
        if tool_key in ("record_stated_return", "record_tax_review", "raise_harvest_tasks"):
            return rows(*await self._india_tax_planning_preview(tool_key, inputs))
        if tool_key in ("add_goal", "link_sip_goal"):
            return rows(*await self._goal_tools_preview(tool_key, inputs))
        if tool_key == "record_tax_loss":
            return rows(*await self._tax_loss_preview(inputs))
        if tool_key == "record_grandfather_value":
            return rows(*await self._fmv_preview(inputs))
        if tool_key == "record_kyc":
            return rows(*await self._kyc_preview(inputs))
        if tool_key in ("record_plan_baseline", "record_plan_review", "record_plan_delivery"):
            return rows(*await self._plan_record_preview(tool_key, inputs))
        if tool_key in ("record_holding_facts", "classify_holding", "open_consolidation_request", "record_consolidation_step"):
            return rows(*await self._consolidation_preview(tool_key, inputs))
        if tool_key in ("record_aggregator_consent", "revoke_aggregator_consent", "pull_aggregator", "record_ecas", "record_complaint",
                        "record_complaint_step", "set_complaint_targets"):
            return rows(*await self._india_data_preview(tool_key, inputs))
        if tool_key in ("record_sebi_family", "record_asset_nomination", "record_will_status", "record_huf", "record_gratuity"):
            return rows(*await self._india_family_preview(tool_key, inputs))
        if tool_key in ("raise_india_reminders", "confirm_pms_fee_line", "record_case_facts", "record_majority_conversion"):
            return rows(*await self._india_polish_preview(tool_key, inputs))
        if tool_key in ("record_governance_policy", "record_counsel_review"):
            return rows(*await self._india_governance_preview(tool_key, inputs))
        if tool_key in ("record_accredited_investor", "record_adviser_fee_term", "record_figure_watch"):
            return rows(*await self._india_gates_preview(tool_key, inputs))
        if tool_key in ("record_client_language", "record_whatsapp_template", "pull_digilocker", "send_for_esign", "record_digilocker_kyc",
                        "record_esigned_agreement"):
            return rows(*await self._india_batch_b_preview(tool_key, inputs))
        if tool_key in ("record_lrs_remittance", "record_sip_mandate", "record_savings_holding", "record_pledge", "record_tax_gift"):
            return rows(*await self._india_batch_a_preview(tool_key, inputs))
        if tool_key in ("record_payer_exception", "record_india_credit", "record_inward_remittance", "record_first_debit", "set_bank_cooling_off"):
            return rows(*await self._india_money_preview(tool_key, inputs))
        if tool_key in ("record_kyc_lookup", "lookup_kyc_registry", "record_kyc_step", "record_kyc_contact"):
            return rows(*await self._kyc_registry_preview(tool_key, inputs))
        if tool_key in ("run_identity_check", "record_verification_result"):
            return rows(*await self._identity_check_preview(tool_key, inputs))
        if tool_key in ("record_mf_order", "record_group_entity", "record_group_trail", "record_scheme_ter", "record_adviser_certification", "submit_ad_copy",
                        "decide_ad_copy"):
            return rows(*await self._india_batch_c_preview(tool_key, inputs))
        if tool_key in ("add_scheme", "record_scheme_facts"):
            return rows(*await self._scheme_preview(tool_key, inputs))
        if tool_key in ("record_scheme_portfolio", "record_scheme_basis"):
            return rows(*await self._scheme_screen_preview(tool_key, inputs))
        if tool_key in ("record_segment_choice", "record_research_thesis", "disposition_watch"):
            return rows(*await self._research_file_preview(tool_key, inputs))
        if tool_key in ("record_manager_diligence", "record_manager_returns", "verify_manager_returns", "record_liquidity_budget",
                        "record_fund_tax_statement"):
            return rows(*await self._diligence_preview(tool_key, inputs))
        if tool_key == "record_asset_class":
            return rows(*await self._asset_mix_preview(inputs))
        if tool_key == "record_household_policy":
            return rows(*await self._household_policy_preview(inputs))
        if tool_key in ("record_mf_figure", "record_agreement_contents", "record_family_determination", "cite_report_ad_approval"):
            return rows(*await self._india_rem_e_preview(tool_key, inputs))
        if tool_key in ("record_income_stream", "end_income_stream", "record_education_goal"):
            return rows(*await self._plan_preview(tool_key, inputs))
        if tool_key in ("record_equity_grant", "end_equity_grant", "record_concentration_plan"):
            return rows(*await self._equity_preview(tool_key, inputs))
        if tool_key in ("record_product_decision", "record_investor_status", "set_approved_products_only", "record_product_tier", "sign_off_product_tier"):
            return rows(*await self._shelf_preview(tool_key, inputs))
        if tool_key in ("add_product", "record_target_market", "approve_distribution", "record_pitch_outcome"):
            return rows(*await self._distribution_preview(tool_key, inputs))
        if tool_key in ("start_client_departure", "record_client_death", "record_executor", "record_account_transfer", "close_client_exit", "withdraw_client_exit"):
            return rows(*await self._exit_preview(tool_key, inputs))
        if tool_key in ("create_crm_contact", "create_crm_opportunity", "log_crm_activity", "update_crm_opportunity_stage"):
            return rows(*await self._crm_preview(tool_key, inputs))
        if tool_key == "record_relationship":
            return rows(*await self._relationship_preview(inputs))
        if tool_key in ("remember_preference", "end_preference"):
            return rows(*await self._preference_preview(tool_key, inputs))
        if tool_key == "revoke_outside_agent":
            return rows(*await self._outside_agent_preview(inputs))
        if tool_key == "record_assumption_set":
            return rows(*await self._assumption_preview(inputs))
        if tool_key == "record_tax_return":
            return rows(*await self._return_preview(inputs))
        if tool_key == "record_nz_tax_inputs":
            return rows(*await self._nz_tax_inputs_preview(inputs))
        if tool_key == "record_household_currency":
            return rows(*await self._household_currency_preview(inputs))
        if tool_key == "save_plan_scenario":
            return rows(*await self._scenario_preview(inputs))
        if tool_key == "import_linkedin_connections":
            return rows(*await self._linkedin_preview(inputs))
        if tool_key == "set_brief_profile":
            return rows(*await self._brief_profile_preview(inputs))
        if tool_key in ("compute_corporate_action_entitlements", "post_corporate_action_entitlement"):
            return rows(*await self._corporate_preview(tool_key, inputs))
        if tool_key == "record_consent":
            return rows(*await self._consent_registry_preview(inputs))
        if tool_key == "record_registration_detail":
            return rows(*await self._case_registration_preview(inputs))
        if tool_key == "set_custodian_documents":
            return rows(*await self._custodian_documents_preview(inputs))
        if tool_key == "record_transfer_event":
            return rows(*await self._transfer_event_preview(inputs))
        if tool_key == "record_rollover_facts":
            return rows(*await self._rollover_preview(inputs))
        if tool_key == "decide_monitoring_alert":
            return rows(*await self._alert_preview(inputs))
        if tool_key == "record_investigation_step":
            return rows(*await self._step_preview(inputs))
        if tool_key == "record_bank_link":
            return rows(*await self._bank_link_preview(inputs))
        if tool_key == "record_deposit":
            return rows(*await self._deposit_preview(inputs))
        if tool_key == "revalidate_standing_instruction":
            return rows(*await self._revalidation_preview(inputs))
        if tool_key == "request_account_feature":
            return rows(*await self._feature_request_preview(inputs))
        if tool_key == "decide_account_feature":
            return rows(*await self._feature_decision_preview(inputs))
        if tool_key == "record_senior_hold":
            return rows(*await self._senior_hold_preview(inputs))
        if tool_key == "record_onboarding_feedback":
            return rows(*await self._feedback_preview(inputs))
        if tool_key == "record_private_transfer_item":
            return rows(*await self._private_preview(inputs))
        if tool_key == "start_repapering":
            return rows(*await self._repapering_start_preview(inputs))
        if tool_key == "record_repapering":
            return rows(*await self._repapering_step_preview(inputs))
        if tool_key == "assign_adviser":
            return rows(*await self._adviser_preview(inputs))
        if tool_key == "change_household_team":
            return rows(*await self._team_preview(inputs))
        if tool_key in ("record_private_commitment", "record_private_fund_event"):
            from app.aurea_core import markets

            p = await self._private_plan(tool_key, inputs)
            m = lambda v: markets.money(v, p["currency"]) if v is not None else ""
            if tool_key == "record_private_commitment":
                return rows(("Household", p["household"].name), ("Fund", p["fund"]), ("Committed", m(p["committed"])), ("Signed", p["signed_on"].isoformat()),
                            ("Holder", p["person"].full_name if p["person"] else "the household"), ("Document", p["document"]),
                            ("Effect", "Recorded as the document states it; no money moves"))
            what = {"call": "Call", "call_funded": "Call funded", "distribution": "Distribution", "nav": "NAV statement", "expected_calls": "Expected calls"}[p["kind"]]
            detail = (", ".join(f"{y}: {m(a)}" for y, a in p["detail"]["by_year"].items()) if p["kind"] == "expected_calls"
                      else m(p["amount"]) + (f", due {p['due_on'].isoformat()}" if p["due_on"] else ""))
            return rows(("Fund", p["fund"]), ("Event", what), ("Amount", detail), ("Dated", p["on"].isoformat()), ("Document", p["document"]),
                        ("Effect", "Recorded on the commitment; no money moves"))
        if tool_key == "record_family_charter":
            p = await self._family_plan(tool_key, inputs)
            return rows(("Household", p["household"].name), ("Adopted", p["adopted_on"].isoformat()),
                        ("Members", "; ".join(f"{m['name']} · {m['role']}" for m in p["members"])),
                        ("Decision rules", "; ".join(p["decision_rules"]) or "none stated"),
                        ("Meets every", f"{p['meeting_every_months']} months" if p["meeting_every_months"] else "not stated"),
                        ("Document", p["document"]), ("Effect", "Recorded as the charter states it; the latest adopted stands; no figure changes"))
        if tool_key == "record_family_meeting":
            p = await self._family_plan(tool_key, inputs)
            return rows(("Household", p["household"].name), ("Held", p["held_on"].isoformat()), ("Attended", "; ".join(p["attendees"])),
                        ("Covered", p["covered"] or "not stated"), ("Decided", "; ".join(p["decisions"]) or "not stated"),
                        ("Document", p["document"]), ("Effect", "Recorded as the minutes state it; no figure changes and no task is raised"))
        if tool_key == "dismiss_life_signal":
            p = await self._signal_plan(inputs)
            s = p["signal"]
            return rows(("Household", p["household"] or ""), ("Signal", f"{s['label']} · {s['on']}"), ("Evidence", s["evidence"]),
                        ("May have been", ", ".join(k.replace("_", " ") for k in s["may_be"])), ("Reason", p["reason"]),
                        ("Effect", "Stays on file as dismissed; no event is recorded and nothing else changes"))
        if tool_key == "set_adviser_capacity":
            p = await self._capacity_plan(inputs)
            return rows(("Households per adviser", "none: not assessed" if p["households"] is None else str(p["households"])),
                        ("Currently", str(p["before"]) if p["before"] else "none stated"), ("Reason", p["reason"]),
                        ("Effect", "Capacity is read against it; nobody is assigned or moved"))
        if tool_key == "set_autonomy_policy":
            return rows(*await self._autonomy_preview(inputs))
        if tool_key == "set_compliance_rule":
            return rows(*await self._rule_preview(inputs))
        if tool_key == "start_onboarding":
            return rows(*await self._start_preview(inputs))
        if tool_key == "set_agent_control":
            return rows(*await self._control_preview(inputs))
        if tool_key in ("update_firm_profile", "set_agent_switches", "invite_user", "change_user", "save_segment",
                        "save_mandate_type", "set_mandate_suitability", "set_notification", "add_research", "research_action",
                        "save_model_portfolio", "set_model_targets", "delete_model_portfolio", "add_connector", "set_connector",
                        "sync_connector", "set_cmas", "set_model_routing"):
            return rows(*await self._admin_preview(tool_key, inputs))
        if tool_key in ("set_foundation_owner", "sync_foundation_source", "set_kyc_review"):   # the Foundation (B-161 to B-163); the KYC period (B-283)
            return rows(*await self._admin_preview(tool_key, inputs))
        if tool_key == "record_pms_realised":
            return rows(*await self._pms_tax_drag_preview(tool_key, inputs))
        if tool_key in ("record_manager_affiliation", "record_pms_unit_value", "record_pms_verification", "debit_pms_fee_line"):
            return rows(*await self._india_rem_d_preview(tool_key, inputs))
        if tool_key == "record_gst_registration":
            return rows(*await self._gst_preview(inputs))
        if tool_key in ("record_pep_approval", "record_screening_list_update", "run_delta_rescreen", "record_party_father_name",
                        "record_fiu_report"):
            return rows(*await self._pmla_preview(tool_key, inputs))
        if tool_key == "rate_aml_risk":
            return rows(*await self._risk_rating_preview(inputs))
        if tool_key in ("record_screening_decision", "sign_off_edd"):
            return rows(*await self._aml_preview(tool_key, inputs))
        if tool_key in ("change_fee_terms", "end_fee_terms", "decide_fee_terms", "rebill_ended_fee", "record_fee_repayment"):
            return rows(*await self._fee_terms_preview(tool_key, inputs))
        if tool_key in ("recalculate_fees", "decide_fee_variance", "record_fee_reimbursement", "record_fee_convention", "link_second_opinion_fee"):
            return rows(*await self._fee_review_preview(tool_key, inputs))
        named = {"record_tax_document": self._tax_document_preview, "execute_orders": self._orders_preview, "credit_invoice": self._credit_preview,
                 "record_valuation": self._valuation_preview, "record_client_consent": self._consent_preview,
                 "record_compliance_filing": self._filing_preview, "record_sebi_registration": self._sebi_registration_preview,
                 "record_residency": self._residency_preview, "record_guardian": self._guardian_preview, "record_pms_agreement": self._pms_preview,
                 "refresh_prices": self._refresh_preview, "run_billing": self._billing_preview,
                 "set_account_registration": self._registration_preview, "add_account_beneficiary": self._beneficiary_preview,
                 "update_goal": self._goal_preview}
        if tool_key in ("record_nz_licences", "record_dims_custodian", "record_investment_authority", "record_limit_report",
                        "record_adviser_registration"):   # B-725 to B-730
            return rows(*await self._nz_preview(tool_key, inputs))
        if tool_key == "record_custodian_account":   # B-751
            return rows(*await self._nz_preview(tool_key, inputs))
        if tool_key == "record_capacity":   # B-557
            return rows(*await self._capacity_preview(inputs))
        if tool_key in ("mark_conflict_reviewed", "log_wsp_evidence", "record_conflict", "record_obligation"):   # B-559
            return rows(*await self._program_preview(tool_key, inputs))
        if tool_key in ("record_regulatory_change", "record_regulatory_change_step"):   # B-560
            return rows(*await self._regulatory_change_preview(tool_key, inputs))
        if tool_key in ("record_association", "record_association_step"):   # B-566
            return rows(*await self._association_preview(tool_key, inputs))
        if tool_key == "record_distributor_number":   # B-569
            return rows(*await self._distributor_number_preview(inputs))
        if tool_key in ("record_case_outcome", "record_case_check", "propose_scenario_values", "decide_scenario_values"):   # B-568
            return rows(*await self._surveillance_case_preview(tool_key, inputs))
        if tool_key in ("record_off_channel_advice", "attest_communications", "set_aside_communication",
                        "set_communication_attestation_cycle"):   # B-572
            return rows(*await self._communications_preview(tool_key, inputs))
        if tool_key in named:
            return rows(*await named[tool_key](inputs))
        if tool_key in ("import_custody_statement", "resolve_recon_break"):
            return rows(*await self._recon_preview(tool_key, inputs))
        if tool_key == "refer_proposal":
            p = await self._referral(inputs)
            return rows(("Proposal", p["proposal"].title), ("Client", p["household"].name), ("To", p["adviser"].full_name),
                        ("Reason", p["detail"]), ("Due", firm_time.spoken(p["due_date"]) if p["due_date"] else None),
                        ("Proposal after", "Unchanged: the adviser decides it"))
        if tool_key not in ("complete_task", "assign_task", "create_task"):
            return None

        def due(task) -> str | None:
            return firm_time.spoken(task.due_date) if task.due_date else None

        if tool_key == "create_task":
            task, assignee = await self._new_task(inputs)
            return rows(("Task", task.title), ("Client", task.subject_label), ("Due", due(task)),
                        ("Assign to", assignee.full_name if assignee else "Nobody"))
        task = await self._task(inputs)
        if str(task.status) != "open":
            raise ExecutorError(f"'{task.title}' is already {task.status}.")
        common = (("Task", task.title), ("Client", task.subject_label), ("Due", due(task)))
        if tool_key == "complete_task":
            return rows(*common, ("Records", "Closure only: no review, filing or approval"))
        to = await self._task_assignee(inputs.get("assignee_name"))
        held = (await tasks.views(self.session, [task], await self._today()))[0]["assigned_to_name"]
        return rows(*common, ("Held by", held), ("Assign to", to.full_name if to else "Nobody"))

    async def _supervised_flag(self, inputs: dict[str, Any], roles):
        """The flag, refused for a role supervision is not for, as the route refuses it."""
        from app.provenance import supervision

        if self.role not in roles:
            raise ExecutorError("Supervision is for compliance or a branch leader.")
        try:
            return await supervision.flag(self.session, self.firm_id, _parse_uuid(inputs.get("flag_id") or "", "flag_id"))
        except supervision.SupervisionError as exc:
            raise ExecutorError(str(exc))

    async def _supervision_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What a supervision Confirm card names: the flag and what is said about it, or the agents a
        re-run would narrow. Refused for the reasons doing it would be refused."""
        from app.provenance import supervision

        try:
            if tool_key == "evaluate_agents":
                if self.role not in supervision.EVALUATORS:
                    raise ExecutorError("Re-running the evaluation is for compliance, a branch leader or an administrator.")
                narrowed = await supervision.would_narrow(self.session, self.firm_id)
                return [("Agents scored", str(len(supervision.CATALOGUE))),
                        ("Would narrow", "; ".join(
                            f"{n['agent']}: {'paused' if n['paused'] else n['from'].replace('tier_', 'Tier ') + ' to ' + n['to'].replace('tier_', 'Tier ')}"
                            for n in narrowed) or "None on today's record"),
                        ("Widens", "Never")]
            row = await self._supervised_flag(inputs, supervision.SUPERVISORS)
            common = [("Flag", f"{row.severity} · {row.category}"), ("Agent", supervision.agent_name(row.target_agent_key)),
                      ("Finding", row.finding)]
            if tool_key == "resolve_surveillance_flag":
                note = supervision.check_resolve(row, inputs.get("note"))
                said = supervision.check_outcome(note, inputs.get("outcome"))
                return [*common, ("Reason", note), ("Outcome", (said or "not recorded").replace("_", " ").capitalize()), ("Paused agent", "Stays paused; unpause it in Admin" if row.auto_paused_agent else None)]
            to, note = supervision.check_escalate(row, inputs.get("escalated_to"), inputs.get("note"))
            return [*common, ("To", to), ("Reason", note), ("Already escalated to", row.escalated_to)]
        except supervision.SupervisionError as exc:
            raise ExecutorError(str(exc))

    async def _supervisor(self) -> str:
        from app.models.identity import User

        user = await self.session.get(User, self.user_id)
        return user.email if user else "unknown"

    async def resolve_surveillance_flag(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.provenance import supervision

        row = await self._supervised_flag(inputs, supervision.SUPERVISORS)
        try:
            result = await supervision.resolve(self.session, row, note=inputs.get("note") or "", by=await self._supervisor(),
                                               outcome=inputs.get("outcome"))
        except supervision.SupervisionError as exc:
            raise ExecutorError(str(exc))
        return {**result, "message": "Resolved." + (" The agent it paused stays paused until someone unpauses it in Admin."
                                                    if result["agent_still_paused"] else "")}

    async def escalate_surveillance_flag(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.provenance import supervision

        row = await self._supervised_flag(inputs, supervision.SUPERVISORS)
        try:
            result = await supervision.escalate(self.session, row, to=inputs.get("escalated_to") or "",
                                                note=inputs.get("note") or "", by=await self._supervisor())
        except supervision.SupervisionError as exc:
            raise ExecutorError(str(exc))
        return {**result, "message": f"Escalated to {result['escalated_to']}. The flag stays open."}

    async def evaluate_agents(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.provenance import supervision
        from app.provenance.evaluation import evaluate_firm

        if self.role not in supervision.EVALUATORS:
            raise ExecutorError("Re-running the evaluation is for compliance, a branch leader or an administrator.")
        result = await evaluate_firm(self.session, self.firm_id)
        agents = [{"agent_key": a["agent_key"], "agent_name": supervision.agent_name(str(a["agent_key"])),
                   "quality_score": a["quality_score"], "grade": a["grade"], "sample_size": a["sample_size"]}
                  for a in result["agents"]]
        return {"evaluated": result["evaluated"], "autonomy_changes": result["autonomy_changes"], "evaluations": agents,
                "message": f"{result['evaluated']} agent(s) scored; {result['autonomy_changes']} narrowed."}

    async def read_provenance(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """The Provenance page in brief: ledger integrity, open surveillance flags, agent quality and
        recent autonomy changes (provenance.ledger / evaluation / views)."""
        from app.agents.catalogue import CATALOGUE
        from app.provenance import ledger, views
        from app.provenance.evaluation import latest_evaluations

        def name(key: str) -> str:
            return (CATALOGUE.get(key) or {}).get("name") or str(key).replace("_", " ").title()

        chain = await ledger.verify_chain(self.session, self.firm_id)
        recent = [
            {"seq": e["seq"], "event_type": e["event_type"], "agent_name": name(e["agent_key"]) if e["agent_key"] else None,
             "actor": e["actor"], "created_at": e["created_at"]}
            for e in await views.recent_ledger(self.session, self.firm_id, 8)
        ]
        flags = await views.surveillance_flags(self.session, self.firm_id)
        open_flags = [f for f in flags if not f["resolved"]]
        by_severity: dict[str, int] = {}
        for f in open_flags:
            by_severity[str(f["severity"])] = by_severity.get(str(f["severity"]), 0) + 1
        evaluations = [
            {"agent_key": e["agent_key"], "agent_name": name(e["agent_key"]), "quality_score": e["quality_score"],
             "grade": e["grade"], "sample_size": e["sample_size"]}
            for e in await latest_evaluations(self.session, self.firm_id)
        ]
        changes = [{**c, "agent_name": name(c["agent_key"])} for c in await views.autonomy_changes(self.session, self.firm_id, 5)]
        integrity = ledger.integrity_line(chain)
        return {
            "ledger": {**chain, "recent": recent},
            "surveillance": {
                "open": len(open_flags), "by_severity": by_severity,
                "flags": [{"id": f["id"], "severity": f["severity"], "category": f["category"],
                           "finding": f["finding"], "target_agent_name": name(f["target_agent_key"]) if f["target_agent_key"] else None,
                           "auto_paused_agent": f["auto_paused_agent"], "escalated": f["escalated"], "outcome": f["outcome"],
                           "created_at": f["created_at"]} for f in open_flags[:6]],
            },
            "evaluations": evaluations,
            "autonomy_changes": changes,
            "message": f"{integrity} {len(open_flags)} open surveillance flag(s). {len(evaluations)} agent(s) scored.",
        }

    # ─── The Studio pages that had no tool (B-94): each read returns what its page's route returns.
    async def _owned_household(self, inputs: dict[str, Any]) -> Household:
        hid = _parse_uuid(inputs.get("household_id") or "", "household_id")
        household = (await self.session.execute(
            select(Household).where(Household.id == hid, Household.firm_id == self.firm_id))).scalar_one_or_none()
        if household is None:
            raise ExecutorError(f"Household {hid} not found or access denied")
        return household

    async def read_tax_book(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import tax_intelligence

        firm = await self._firm()
        result = await tax_intelligence.for_firm(self.session, self.firm_id, firm.jurisdiction)
        return {**result, "message": f"The book's tax position across {result.get('total_households_scanned', 0)} household(s). "
                                     "Every figure is an estimate for a qualified person to check."}

    async def read_estate(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import estate

        household = await self._owned_household(inputs)
        result = await estate.for_household(self.session, household.id, firm_id=self.firm_id)
        risk = result["succession_risk"]
        return {**result, "message": f"{household.name}: {risk['gaps_count']} succession gap(s), {risk['level']} risk."}

    async def read_family(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import family

        household = await self._owned_household(inputs)
        result = await family.for_anchor(self.session, self.firm_id, household_id=household.id)
        return {**result, "household_id": str(household.id),
                "message": f"{household.name}'s family spans {result['household_count']} household(s)."}

    async def read_behavioural(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import behavioural

        household = await self._owned_household(inputs)
        result = await behavioural.for_household(self.session, household.id, firm_id=self.firm_id)
        if result is None:
            raise ExecutorError(f"Household {household.id} not found or access denied")
        return {**result, "message": f"{household.name}'s behavioural profile."}

    async def read_regulatory_countdown(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import regulatory_countdown

        firm = await self._firm()
        if inputs.get("household_id"):
            household = await self._owned_household(inputs)
            result = await regulatory_countdown.for_household(self.session, household.id, firm.jurisdiction, firm_id=self.firm_id)
            return {**result, "message": result.get("message") or f"{household.name}: {len(result['analyses'])} countdown(s)."}
        results = await regulatory_countdown.for_firm(self.session, self.firm_id, firm.jurisdiction)
        india = await regulatory_countdown.india_firm(self.session, self.firm_id)
        return {"results": results, "total": len(results), "india_firm": india,
                "message": f"{len(results)} household(s) with a regulatory countdown."
                           + (f" The firm's own India dates: {india['analysis']['summary']}" if india else "")}

    async def _me(self):
        from app.models.identity import User

        user = await self.session.get(User, self.user_id)
        if user is None or user.firm_id != self.firm_id:
            raise ExecutorError("Your user could not be found.")
        return user

    async def _skill_fields(self, inputs: dict[str, Any], user) -> dict[str, Any]:
        from app.skills import library

        fields = {k: inputs.get(k) for k in library.FIELDS if inputs.get(k) not in (None, "")}
        if "enabled" in fields:
            fields["enabled"] = str(fields["enabled"]).strip().lower() in ("true", "yes", "1", "on")
        if "shared_with" in fields:
            given = fields["shared_with"] if isinstance(fields["shared_with"], list) else str(fields["shared_with"]).split(",")
            fields["shared_with"] = await library.resolve_colleagues(self.session, self.firm_id, user, given)
            fields.setdefault("visibility", "shared")
        return fields

    async def read_skills(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.skills import library

        skills = await library.list_for(self.session, self.firm_id, await self._me())
        mine = sum(1 for s in skills if s["mine"])
        return {"skills": skills, "message": f"{len(skills)} skill(s) you can see, {mine} of them yours."}

    async def _skill_change(self, tool_key: str, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.skills import library

        user = await self._me()
        names = await library.owners(self.session, self.firm_id)
        try:
            if tool_key == "create_skill":
                s = await library.create(self.session, self.firm_id, user, await self._skill_fields(inputs, user))
                verb = "Created"
            elif tool_key == "update_skill":
                s = await library.update(self.session, self.firm_id, _parse_uuid(inputs.get("skill_id") or "", "skill_id"),
                                         user, await self._skill_fields(inputs, user))
                verb = "Changed"
            elif tool_key == "clone_skill":
                s = await library.clone(self.session, self.firm_id, _parse_uuid(inputs.get("skill_id") or "", "skill_id"), user)
                verb = "Copied into your skills as"
            else:
                gone = await library.delete(self.session, self.firm_id, _parse_uuid(inputs.get("skill_id") or "", "skill_id"), user)
                return {"deleted": gone, "message": f"Deleted the skill {gone['name']}."}
        except library.SkillError as exc:
            raise ExecutorError(str(exc))
        return {"skill": library.as_dict(s, user, names), "message": f"{verb} the skill {s.name}."}

    async def create_skill(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._skill_change("create_skill", inputs)

    async def update_skill(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._skill_change("update_skill", inputs)

    async def delete_skill(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._skill_change("delete_skill", inputs)

    async def clone_skill(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._skill_change("clone_skill", inputs)

    async def _skill_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """The skill and the change, checked as the change would check it, without writing."""
        from app.skills import library

        user = await self._me()
        try:
            if tool_key == "create_skill":
                f = library.check(await self._skill_fields(inputs, user))
                if "name" not in f or "instruction" not in f:
                    raise library.SkillError("A skill needs a name and an instruction.")
                return [("Skill", f["name"]), ("Instruction", f["instruction"]), ("Description", f.get("description")),
                        ("Scope", f.get("scope", "book")), ("Output", f.get("output_kind", "insight")),
                        ("Tier", library.TIERS.index(f.get("default_tier", "tier_1")) + 1),
                        ("Visible to", await self._skill_audience(f, user))]
            sid = _parse_uuid(inputs.get("skill_id") or "", "skill_id")
            if tool_key == "clone_skill":
                s = await library.get(self.session, self.firm_id, sid)
                if not library.visible(s, user):
                    raise library.SkillForbidden("You don't have access to this skill.")
                return [("Skill", s.name), ("Copy", f"{s.name} (copy)"), ("Visible to", "Only you")]
            s = await library.owned(self.session, self.firm_id, sid, user, "edit" if tool_key == "update_skill" else "delete")
            if tool_key == "delete_skill":
                return [("Skill", s.name), ("Instruction", s.instruction), ("Proposals it raised", "Stay")]
            f = library.check(await self._skill_fields(inputs, user))
            if not f:
                raise library.SkillError("Name what to change.")
            shown = {"name": "Name", "instruction": "Instruction", "description": "Description", "scope": "Scope",
                     "output_kind": "Output", "default_tier": "Tier", "enabled": "Enabled", "visibility": "Visibility"}
            rows: list[tuple[str, Any]] = [("Skill", s.name)]
            for k, label in shown.items():
                if k in f:
                    rows.append((label, f"{getattr(s, k)} → {f[k]}"))
            if "shared_with" in f:
                rows.append(("Visible to", await self._skill_audience({**f, "visibility": f.get("visibility", s.visibility)}, user)))
            return rows
        except library.SkillError as exc:
            raise ExecutorError(str(exc))

    async def _skill_to_run(self, inputs: dict[str, Any]):
        """The skill, visible to the caller and enabled, and the household it is pointed at if any."""
        from app.skills import library

        user = await self._me()
        try:
            s = await library.get(self.session, self.firm_id, _parse_uuid(inputs.get("skill_id") or "", "skill_id"))
        except library.SkillError as exc:
            raise ExecutorError(str(exc))
        if not library.visible(s, user):
            raise ExecutorError("You don't have access to this skill.")
        if not s.enabled:
            raise ExecutorError(f"The skill {s.name} is disabled; enable it first.")
        household = await self._owned_household(inputs) if inputs.get("household_id") else None
        return s, household

    async def run_skill(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.skills import runtime as skill_runtime

        s, household = await self._skill_to_run(inputs)
        result = await skill_runtime.run_skill(self.session, await self._firm(), s,
                                               subject_type="household" if household else None,
                                               subject_id=household.id if household else None, persist=True)
        again = set(result.get("refreshed_ids") or [])
        new = result["surfaced"] - len(again)
        return {"skill": s.name, "run_id": result["run_id"], "scanned": result["scanned"], "surfaced": result["surfaced"],
                "new": new, "brought_up_to_date": len(again),
                "proposals": [{"recommendation_id": rid, "household": p["household"], "household_id": p["household_id"], "title": p["title"],
                               "still_open": rid in again}
                              for rid, p in zip(result["recommendation_ids"], result["proposals"])],
                "message": f"The skill {s.name} looked at {result['scanned']} household(s): {new} new proposal(s)"
                           + (f", and {len(again)} still waiting from an earlier run brought up to date rather than raised again" if again else "")
                           + ", for a person to decide. It acted on nothing."}

    async def _run_skill_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core.graph import list_households

        s, household = await self._skill_to_run(inputs)
        over = household.name if household else f"Every client ({len(await list_households(self.session, self.firm_id))} households)"
        return [("Skill", s.name), ("Instruction", s.instruction), ("Runs over", over),
                ("Tier", "2 · supervised" if s.default_tier in ("tier_2", "tier_3") else "1 · assistive"),
                ("What it does", "Proposes, for a person to decide; it acts on nothing")]

    async def _skill_audience(self, f: dict, user) -> str:
        from app.skills import library

        visibility = f.get("visibility", "private")
        if visibility == "public":
            return "Everyone in the firm"
        if visibility == "shared":
            names = await library.owners(self.session, self.firm_id)
            people = [names.get(uuid.UUID(x), "—") for x in f.get("shared_with") or []]
            return "You and " + ", ".join(people) if people else "Only you"
        return "Only you"

    async def read_book_batches(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import book_batches

        if inputs.get("batch_id"):
            try:
                batch = await book_batches.one(self.session, self.firm_id, _parse_uuid(inputs["batch_id"], "batch_id"))
            except book_batches.BatchError:
                raise ExecutorError(f"Book batch {inputs['batch_id']} not found or access denied")
            sample = " It is the generated sample book, not a real acquisition." if batch["sample"] else ""
            return {"batch": batch, "message": f"The {batch['source_firm']} book is {batch['status']}.{sample}"}
        batches = await book_batches.list_for(self.session, self.firm_id)
        return {"batches": batches, "message": f"{len(batches)} acquired book(s)."}

    async def start_book_batch(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import book_batches

        try:
            b = await book_batches.start(self.session, self.firm_id, str(inputs.get("source_firm") or ""))
        except book_batches.BatchError as exc:
            raise ExecutorError(str(exc))
        return {"batch": {**book_batches.as_dict(b), "recommendation_id": None, "recommendation_status": None},
                "message": f"Loaded the sample book as an acquisition from {b.source_firm}. Run book integration on it to map it."}

    async def _batch_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core.sample_book import sample_feed

        name = str(inputs.get("source_firm") or "").strip()
        if not name:
            raise ExecutorError("Name the firm the book comes from.")
        feed = sample_feed(name)
        return [("From", name), ("Feed", "Sample book - generated, not a real file"),
                ("Clients", len(feed.get("clients") or [])), ("Holdings", len(feed.get("holdings") or [])),
                ("Changes records", "Nothing until its proposal is approved")]

    # ─── The client's Canvas (B-95). Staff read what a client sees; a client's tools read only their own.
    @staticmethod
    def _tiers_said(tiers: dict | None) -> str:
        """The household's success as its tiers read it (B-176): every needs goal met, the tier that falls short, and
        the goals with no tier on file, which count as no tier."""
        if not tiers or not tiers.get("by_tier"):
            return " No goal is tiered as a need, want or wish yet, so there is no household success figure." if tiers else ""
        out = ""
        if tiers.get("success") is not None:
            out += f" Every needs goal is met together in {tiers['success']:.0%} of the paths."
        else:
            out += " No goal is tiered as a need, so there is no household success figure."
        if tiers.get("failed_tier"):
            short = tiers["by_tier"][tiers["failed_tier"]]["short"]
            out += f" The {tiers['failed_tier']} are not on track" + (f": {', '.join(short)}." if short else " together.")
        if tiers.get("not_tiered"):
            out += f" Not tiered: {', '.join(tiers['not_tiered'])}."
        return out

    @staticmethod
    def _goals_basis(assumed: list[str]) -> str:
        """What a goal likelihood rests on, for the model to say: the one engine every screen reads, and
        what it had to assume (B-131)."""
        said = ["a horizon for a goal with no date"] if "years" in assumed else []
        said += [f"{index} inflation at the platform's default rate" for index in ("cpi", "education", "healthcare") if f"{index}_inflation" in assumed]
        return ("The same figures as the goals page: each goal is funded from the share of wealth recorded for it, "
                "and goals with none share the rest in priority order. A target in today's money grows with its own inflation "
                "to its date. Career earnings are not counted as savings."
                + (f" Assumed, not on file: {', '.join(said)}." if said else ""))

    @staticmethod
    def _plan_to_words(plan: dict) -> str:
        """Whose ages a retirement plan counts in and whose plan-to age ends it (B-173)."""
        to = plan.get("plan_to") or {}
        who = f"until {to['person']}, the younger adult, is {to.get('age')}" if to.get("whose") == "younger_adult" else f"to age {plan.get('longevity_age')}"
        ages = f" Ages are {plan['ages_of']}'s." if plan.get("ages_of") and to.get("whose") == "younger_adult" else ""
        return f"The plan runs {who}{' (assumed)' if to.get('assumed') else ''}.{ages}"

    @staticmethod
    def _returns_words(source: str | None) -> str:
        return ("Returns are the firm's capital market assumptions." if source == "firm"
                else "Returns are the market's suggested figures where it has them, else the platform's: the firm has set none." if source == "market"
                else "Returns are the platform's capital market assumptions: the firm has set none.")

    @staticmethod
    def _retirement_basis(plan: dict) -> str:
        to = plan.get("plan_to") or {}
        words = {"current_age": "an age of 54", "retirement_age": f"retiring at {plan.get('retirement_age')}",
                 "longevity_age": f"{to['person'] + ', the younger adult, ' if to.get('whose') == 'younger_adult' else ''}living to {plan.get('longevity_age')}",
                 "stream_start": "a guaranteed income's owner the age of the eldest adult",
                 "funding_share": f"{plan.get('funding_share', 0):.0%} of wealth set aside for it",
                 "annual_income": "an income of 5% a year of what is set aside"}
        said = [words[a] for a in plan.get("assumed", []) if a in words]
        return ("Whether the savings set aside for retirement pay the income wanted until the longevity age: a "
                "different question from whether the retirement goal's target sum is reached, which the goals answer. "
                + ToolExecutors._plan_to_words(plan) + " " + ToolExecutors._returns_words(plan.get("assumptions_source"))
                + (f" Assumed, not on file: {', '.join(said)}." if said else ""))

    async def read_client_canvas(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import client_view

        household = await self._owned_household(inputs)
        view = await client_view.home(self.session, household.id, firm=await self._firm())
        if view is None:
            raise ExecutorError(f"Household {household.id} not found or access denied")
        return {**view, "message": f"What {household.name} see: {len(view['goals'])} goal(s), "
                                   f"{view['goals_on_track']} on track by the planning estimate. "
                                   + self._goals_basis(view["goals_assumed"]) + self._tiers_said(view.get("goals_tiers"))}

    async def _questionnaire(self, inputs: dict[str, Any]) -> tuple[Household, dict[str, str], Any]:
        """The household, the answers matched to the form's own options, and who answers. Raises what
        recording them would: a question left out, an answer the form does not offer, a subject elsewhere."""
        from app.aurea_core import risk_profile

        if self.role not in (UserRole.ADVISER, UserRole.PARAPLANNER):
            raise ExecutorError("Recording a client's questionnaire is for their adviser or a paraplanner.")
        household = await self._owned_household(inputs)
        given = inputs.get("answers") or []
        if isinstance(given, dict):
            given = [{"question": k, "answer": v} for k, v in given.items()]
        form = {q["key"]: q for q in risk_profile.questions()}
        answers: dict[str, str] = {}
        for item in given:
            key, said = str((item or {}).get("question") or "").strip(), str((item or {}).get("answer") or "").strip()
            if key not in form:
                raise ExecutorError(f"There is no question '{key}'. Questions: {', '.join(form)}.")
            exact = [o for o in form[key]["options"] if o.casefold() == said.casefold()]
            word = [o for o in form[key]["options"] if said and o.split()[0].casefold() == said.split()[0].casefold()]
            match = exact or (word if len(word) == 1 else [])
            if not match:
                raise ExecutorError(f"'{said}' is not an answer to {key}. Its answers: {'; '.join(form[key]['options'])}.")
            answers[key] = match[0]
        missing = [k for k in form if k not in answers]
        if missing:
            raise ExecutorError(f"Every question needs an answer. Missing: {', '.join(missing)}.")
        subject = None
        if inputs.get("subject_id"):
            sid = _parse_uuid(inputs["subject_id"], "subject_id")
            subject = await self.session.get(Person, sid) or await self.session.get(LegalEntity, sid)
            if subject is None or subject.household_id != household.id:
                raise ExecutorError("That person or entity is not in this household.")
        return household, answers, subject

    async def _questionnaire_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import risk_profile

        household, answers, subject = await self._questionnaire(inputs)
        asked = {q["key"]: q["question"] for q in risk_profile.questions()}
        who = getattr(subject, "full_name", None) or getattr(subject, "name", None)
        return [("Client", household.name), ("Answering", who or "The household"),
                *[(asked[k], v) for k, v in answers.items()],
                ("Changes", "Nothing on a mandate: the adviser decides on what it indicates")]

    async def record_questionnaire(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import risk_profile

        household, answers, subject = await self._questionnaire(inputs)
        me = await self._me()
        try:
            row = await risk_profile.submit(self.session, household.id, answers, firm_id=self.firm_id, by=me.email,
                                            role=self.role, subject_id=subject.id if subject else None)
        except risk_profile.RiskProfileError as exc:
            raise ExecutorError(str(exc))
        return {"assessment_id": str(row.id), "household_id": str(household.id), "indicated": row.indicated,
                "message": f"Recorded {household.name}'s questionnaire. It indicates {row.indicated}; "
                           "nothing on a mandate changes until the adviser decides."}

    async def _my_household(self) -> uuid.UUID:
        """The signed-in client's own household. A client's tools take no household id, so this is the only
        way one is chosen: the gateway gives the client these tools alone, and this re-checks the role."""
        from app.aurea_core import client_view

        if self.role != UserRole.CLIENT:
            raise ExecutorError("These are a client's own tools.")
        try:
            return await client_view.household_of(self.session, await self._me())
        except client_view.ClientViewError as exc:
            raise ExecutorError(str(exc))

    async def read_my_wealth(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import client_view

        view = await client_view.home(self.session, await self._my_household(), firm=await self._firm())
        if view is None:
            raise ExecutorError("Your household could not be read.")
        view.pop("members", None)
        adviser = (view.get("adviser") or {}).get("name")
        return {**view, "message": f"{view['goals_on_track']} of {len(view['goals'])} goal(s) on track by the planning "
                                   f"estimate.{f' Looked after by {adviser}.' if adviser else ''} "
                                   + self._goals_basis(view["goals_assumed"]) + self._tiers_said(view.get("goals_tiers"))}

    async def read_my_net_worth(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import balance_sheet

        hid = await self._my_household()
        sheet = await balance_sheet.for_household(self.session, hid, firm_id=self.firm_id)
        if sheet is None:
            raise ExecutorError("Your household could not be read.")
        basis = " Assets only: no debt is on file, which does not mean there is none." if sheet["basis"] == "assets_only" else ""
        return {**balance_sheet.for_client(sheet), "household_id": str(hid),
                "message": f"Net worth on file.{basis} A figure that is wrong is corrected by a person, from a document."}

    async def read_my_decisions(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """B-591: the decided changes on the client's own book and what each rested on, as fixed fields."""
        from app.aurea_core import client_basis

        hid = await self._my_household()
        out = await client_basis.decisions(self.session, await self._firm(), hid)
        n = len(out["decisions"])
        out["message"] = ((f"{n} decided change(s) to your portfolio, each with what it rested on. " if n else "No decided change to your portfolio is on file. ")
                          + "The reasoning behind a proposal stays with your adviser, who can talk you through it.")
        return out

    async def read_my_privacy(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """B-650, B-651: the notice given to the client, their purposes as they stand, and their own open asks."""
        from app.aurea_core import client_view

        hid = await self._my_household()
        me = await self._me()
        out = await client_view.privacy(self.session, await self._firm(), hid, who=me.full_name or me.email)
        if not out["applies"]:
            out["message"] = "A privacy notice and consent by purpose are recorded here for a firm in India only."
            return out
        if out.get("market") == "NZ":      # B-795: a New Zealand client's own asks; no notice register is kept here
            open_n = sum(1 for r in out["requests"] if r["open"])
            out["message"] = ((f"{open_n} of your requests are open with the firm. " if open_n else "None of your requests is open with the firm. ")
                              + "To ask to see or correct the information held about you, use the buttons on your page: they send a "
                                "request to the firm's compliance team, and nothing changes until a person records it. No response "
                                "time is stated here.")
            return out
        notice, purposes = out["notice"], out["purposes"]
        granted = sum(1 for p in purposes if p["state"] == "granted")
        open_n = sum(1 for p in purposes if p["ask_open"]) + sum(1 for r in out["requests"] if r["open"])
        out["message"] = (
            (f"Privacy notice version {notice['version']} is on file as given to you on {notice['on']}"
             + ("" if notice["current"] else "; it is not the version now in effect") + ". " if notice["state"] == "given"
             else "No privacy notice is on file as given to you, which does not mean none was. ")
            + (f"{len(purposes)} purpose(s) on file: {granted} consented to, {len(purposes) - granted} withdrawn. " if purposes
               else "No consent by purpose is on file, which does not mean none was given. ")
            + (f"{open_n} of your requests are open with the firm. " if open_n else "")
            + "To withdraw a consent or raise a data request, use the buttons on your page: they send a request to your adviser or to "
              "compliance, and nothing changes until a person records it. No response time is assessed.")
        return out

    async def read_my_file_access(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """B-591: which roles at the firm opened the client's file, and when, once compliance has switched it on."""
        from app.aurea_core import client_basis

        hid = await self._my_household()
        out = await client_basis.access_log(self.session, await self._firm(), hid)
        if not out["on"]:
            out["message"] = "Your firm has not switched this on. Your adviser can tell you who has looked at your file."
        else:
            out["message"] = (f"Roles at the firm that opened your file in the last {out['shown_days']} days. "
                              f"Recorded since {out['since'] or 'today'}; nothing before that was recorded.")
        return out

    async def read_my_ips(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import ips

        hid = await self._my_household()
        view = await ips.for_household(self.session, hid, firm_id=self.firm_id)
        if view is None:
            raise ExecutorError("Your household could not be read.")
        policies = [{"mandate": m["mandate"], **ips.client_terms(t)} for m in view["mandates"] if (t := m["ips"])]
        without = [m["mandate"] for m in view["mandates"] if not m["ips"]]
        return {"household_id": str(hid), "policies": policies, "without": without,
                "message": f"{len(policies)} accepted investment policy statement(s) on file."
                           + (f" None on file here for {len(without)} mandate(s), which does not mean there is none." if without else "")}

    async def read_my_retirement(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import retirement

        hid = await self._my_household()
        overrides = {}
        for key in ("retirement_age", "annual_income"):
            if inputs.get(key) not in (None, ""):
                try:
                    overrides[key] = int(inputs[key]) if key == "retirement_age" else float(inputs[key])
                except (TypeError, ValueError):
                    raise ExecutorError(f"{key} must be a number.")
        plan = await retirement.for_household(self.session, hid, firm_id=self.firm_id, overrides=overrides)
        if not plan:
            raise ExecutorError("No retirement plan is on file for you yet.")
        what_if = " A what-if: nothing on file changed." if overrides else ""
        from app.aurea_core import retirement_stack

        plan = retirement_stack.for_client(plan)
        if plan.get("stack"):
            what_if += (f" It counts the provident, pension and savings accounts on file; without them the likelihood is "
                        f"{plan['stack']['without']['success_probability']:.0%}.")
        return {**plan, "household_id": str(hid), "what_if": overrides or None,
                "message": f"The retirement projection, an estimate.{what_if} " + self._retirement_basis(plan)}

    async def read_my_goals(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import goal_tradeoff

        hid = await self._my_household()
        plan = await goal_tradeoff.for_household(self.session, hid, firm_id=self.firm_id)
        if not plan:
            raise ExecutorError("No goals are on file for you yet.")
        return {**plan, "household_id": str(hid),
                "message": "Your goals side by side. Every likelihood is an estimate. "
                           + self._goals_basis(plan["assumed"]) + self._tiers_said(plan.get("tiers"))}

    async def read_my_fees(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import client_view

        hid = await self._my_household()
        fees = await client_view.fees(self.session, await self._firm(), hid)
        basis = {"confirmed_fee_schedule": "The fee schedule agreed with you.",
                 "segment_estimate": "An estimate from the firm's fee bands: no schedule agreed with you is on file.",
                 "not_on_file": "No fee rate is on file for you."}[fees["source"]]
        return {**fees, "household_id": str(hid), "message": basis}

    async def read_my_report(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import client_view

        hid = await self._my_household()
        report = await client_view.report(self.session, _parse_uuid(inputs.get("report_id") or "", "report_id"), hid,
                                          firm_id=self.firm_id)
        if report is None:
            raise ExecutorError("That report is not one published to you.")
        return {**report, "message": f"{report['title']}, {report['period']}."}

    async def screen_book(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """The whole book, a row per household, filtered (aurea_core/book_screen.py)."""
        from app.aurea_core import book_screen

        only = inputs.get("only") or []
        if isinstance(only, str):
            only = [x for x in only.split(",")]
        limit = inputs.get("limit")
        try:
            return await book_screen.screen(self.session, self.firm_id, only=list(only),
                                            limit=int(limit) if limit else None)
        except book_screen.ScreenError as exc:
            raise ExecutorError(str(exc))

    async def search_holdings(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Search for instruments by symbol or name across the firm."""
        query = inputs.get("query")
        if not query:
            raise ExecutorError("query is required")
        limit = int(inputs.get("limit") or 10)

        stmt = (
            select(Instrument)
            .where(
                Instrument.firm_id == self.firm_id,
                or_(Instrument.symbol.ilike(f"%{query}%"), Instrument.name.ilike(f"%{query}%")),
            )
            .limit(limit)
        )
        rows = (await self.session.execute(stmt)).scalars().all()

        results = [
            {
                "instrument_id": str(i.id),
                "symbol": i.symbol,
                "name": i.name,
                "asset_class": str(i.asset_class),
            }
            for i in rows
        ]
        return {
            "query": query,
            "results": results,
            "message": f"Found {len(results)} holding(s) matching '{query}'",
        }

    # ─────────────────────────────────────────────────────────────────────
    # State-changing tools
    # ─────────────────────────────────────────────────────────────────────

    async def decide_recommendation(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Approve, modify, or dismiss a recommendation via the same exactly-once,
        role-checked path the Studio review page uses (app.atlas.runtime.decide)."""
        from app.atlas.runtime import AlreadyDecidedError, decide
        from app.aurea_core import pre_advice
        from app.core import decision_rights
        from app.models.enums import HumanAction, RecommendationStatus
        from app.models.governance import Recommendation
        from app.models.identity import User
        from app.models.tenant import Firm

        recommendation_id = _parse_uuid(inputs.get("recommendation_id") or "", "recommendation_id")
        action_str = inputs.get("action")

        if action_str == "revise":
            raise ExecutorError(
                "Revise isn't available through conversation yet — it re-runs the agent with "
                "new constraints (CGT budget, drift band, protected holdings). Use the "
                "Recommendations page in Studio for that, or approve/dismiss here."
            )
        if action_str not in ("approve", "modify", "dismiss"):
            raise ExecutorError(f"Invalid action: {action_str}. Must be approve, modify, or dismiss")

        rec = await self.session.get(Recommendation, recommendation_id)
        if not rec or rec.firm_id != self.firm_id:
            raise ExecutorError(f"Recommendation {recommendation_id} not found or access denied")

        try:
            decision_rights.check(self.role, rec.agent_key, action_str)
            decision_rights.named_decider(self.role, self.user_id, rec.agent_key, rec.payload, action_str)
        except decision_rights.DecisionForbidden as exc:
            from app.aurea_core.ai_governance import record_violation
            await record_violation(
                self.session, self.firm_id, actor_user_id=self.user_id, actor_role=str(self.role),
                violation_type="decision_rights_forbidden", subject_key=str(rec.agent_key), detail=str(exc),
            )
            raise ExecutorError(str(exc))

        if str(rec.status) != str(RecommendationStatus.PROPOSED):
            raise ExecutorError(f"Already {rec.status}")

        firm = await self.session.get(Firm, self.firm_id)
        user = await self.session.get(User, self.user_id)
        note = inputs.get("note")
        changed = None
        if str(inputs.get("accept_price_checks") or "").lower() == "true":      # B-501: a billing run's held prices
            from app.aurea_core import fee_gates

            try:
                changed = fee_gates.acceptance(rec, action_str, note)
            except ValueError as exc:
                raise ExecutorError(str(exc))
            action_str = "modify"
            try:
                decision_rights.check(self.role, rec.agent_key, action_str)
            except decision_rights.DecisionForbidden as exc:
                raise ExecutorError(str(exc))

        # A client-care decision sends words: the draft's, or the person's, and only as their card showed them (B-498).
        from app.aurea_core import client_outreach

        sends = client_outreach.sends_words(rec.agent_key) and action_str != "dismiss"
        seen = None      # `changed` stays as the price-check acceptance above left it, on a billing run
        if sends:
            seen = next((r["value"] for r in (self.shown or {}).get("rows", []) if r["label"] == client_outreach.CARD_LABEL), None)
            try:
                changed = await client_outreach.changed_payload(self.session, firm, rec, action=action_str, **self._outreach_args(inputs))
            except client_outreach.OutreachError as exc:
                raise ExecutorError(str(exc))

        try:
            rec = await decide(
                self.session, firm=firm, recommendation=rec, action=HumanAction(action_str),
                actor_id=self.user_id, actor_label=f"{user.full_name} ({user.role})",
                note=note, modified_payload=changed, seen_words=seen,
            )
        except (AlreadyDecidedError, pre_advice.PreAdviceError) as exc:
            raise ExecutorError(str(exc))

        past_tense ={"approve": "Approved", "modify": "Modified", "dismiss": "Dismissed"}[action_str]
        done = (rec.payload or {}).get("execution_result") or {} if sends else {}
        return {
            "recommendation_id": str(rec.id),
            "action": action_str,
            "status": str(rec.status),
            "message": f"{past_tense} '{rec.title}'. Status: {rec.status}." + (f" {done['note']}" if done.get("note") else ""),
        }

    @staticmethod
    def _outreach_args(inputs: dict[str, Any]) -> dict[str, Any]:
        return {k: inputs.get(k) for k in ("message", "promotional", "ad_approval_id")}

    async def _outreach_preview(self, rec, inputs: dict[str, Any], action: str) -> list[tuple[str, Any]]:
        from app.aurea_core import client_outreach
        from app.core import decision_rights

        try:
            decision_rights.check(self.role, rec.agent_key, action)
            if str(rec.status) != "proposed":
                raise ExecutorError(f"Already {rec.status}")
            rows, body = await client_outreach.decision_card(self.session, await self._firm(), rec, user_id=self.user_id,
                                                             action=action, **self._outreach_args(inputs))
        except (decision_rights.DecisionForbidden, client_outreach.OutreachError) as exc:
            raise ExecutorError(str(exc))
        return [*rows, *await self._advertising_rows(body), ("Note", str(inputs.get("note") or "").strip() or None)]

    async def _certification_warning(self, rec) -> str | None:
        """A warning, never a refusal (B-298): the household's recorded adviser, who would approve a book-moving proposal, holds an expired NISM
        certificate or none on file. Decision rights and the pre-advice gate are separate controls and this changes neither."""
        from app.aurea_core import adviser_certification, advisers
        from app.core import decision_rights

        from app.models.enums import AgentKey

        if not decision_rights.moves_the_book(AgentKey(str(rec.agent_key))):
            return None
        firm = await self._firm()
        home = (await advisers.subject_households(self.session, firm.id, [rec])).get(rec.id)
        found = await adviser_certification.warning_for_household(self.session, firm, home)
        return found["warning"] if found else None

    async def _order_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """The mandate, its account and the order set, everything executing would refuse refused. Runs
        for the card and again at Confirm, because the book or the IPS can move between the two."""
        from app.aurea_core import order_guard
        from app.models.tenant import Firm

        mandate_id = _parse_uuid(inputs.get("mandate_id") or "", "mandate_id")
        orders_in = inputs.get("orders") or []
        reason = inputs.get("reason") or ""

        if not orders_in:
            raise ExecutorError("orders is required and must be a non-empty list")
        if len(reason.strip()) < 3:
            raise ExecutorError("Give the reason for this order. It is the record of why it was placed.")

        mandate = await self.session.get(Mandate, mandate_id)
        if not mandate or mandate.firm_id != self.firm_id:
            raise ExecutorError(f"Mandate {mandate_id} not found or access denied")

        # A direct order skips the proposal, so it skips the client's consent. Only a track that
        # needs none may use it.
        from app.aurea_core import licences
        firm = await self.session.get(Firm, self.firm_id)
        track = licences.track_for(firm, mandate)
        if track is not None and (track.per_trade_consent or not track.may_execute):
            raise ExecutorError(f"{track.name}: a trade on this mandate goes through a proposal and the "
                                "client's consent, not a direct order.")

        accounts = (
            await self.session.execute(select(Account).where(Account.mandate_id == mandate_id))
        ).scalars().all()
        if not accounts:
            raise ExecutorError(f"Mandate {mandate_id} has no account to trade in")
        # Simplification: trade against the mandate's first account. Mandates with
        # multiple accounts (rare) need an account_id per order — not yet supported
        # from conversation.
        account = accounts[0]

        order_set, unpriced, instruments = [], [], {}
        for o in orders_in:
            symbol = o.get("symbol")
            side = str(o.get("side", "buy")).strip().lower()
            quantity = o.get("quantity")
            if not symbol or not quantity:
                raise ExecutorError("Each order needs a symbol and quantity")
            if side not in ("buy", "sell"):
                raise ExecutorError(f"An order is a buy or a sell, not '{side}'.")
            try:
                units = float(quantity)
            except (TypeError, ValueError):
                raise ExecutorError(f"{symbol}: the quantity must be a number.")
            if units <= 0:
                raise ExecutorError(f"{symbol}: the quantity must be above zero.")

            inst = (
                await self.session.execute(
                    select(Instrument).where(Instrument.firm_id == self.firm_id, Instrument.symbol == symbol)
                )
            ).scalar_one_or_none()
            if not inst:
                raise ExecutorError(f"Unknown instrument symbol: {symbol}")
            instruments[symbol] = inst

            price_row = (
                await self.session.execute(
                    select(Price).where(Price.instrument_id == inst.id).order_by(Price.as_of.desc()).limit(1)
                )
            ).scalar_one_or_none()
            est_price = float(price_row.close) if price_row else 0.0
            est_value = est_price * units
            # The venue fills only on a real price, so an order on any other would not fill.
            if price_row is None or not price_row.is_real:
                unpriced.append(symbol)

            order_set.append({
                "account_id": str(account.id),
                "instrument_id": str(inst.id),
                "side": side,
                "quantity": quantity,
                "est_price": est_price,
                "est_value": est_value,
                "symbol": symbol,
                "asset_class": str(inst.asset_class),
                "reason": reason,
            })
        if len(unpriced) == len(order_set):
            from app.aurea_core import fund_acceptance

            barred = await fund_acceptance.order_refusals(self.session, firm, mandate, order_set)      # B-391
            if barred:
                raise ExecutorError(f"Nothing can be placed. {' '.join(barred)}")
            raise ExecutorError(f"None of these could fill: there is no real price for {', '.join(unpriced)}.")
        review = await order_guard.review(self.session, firm=firm, mandate=mandate, account=account, orders=order_set,
                                          instruments=instruments, unpriced=unpriced)
        if review["refused"]:
            raise ExecutorError(f"Nothing can be placed. {' '.join(review['refused'])}")
        return {"mandate": mandate, "account": account, "accounts": len(accounts), "order_set": order_set,
                "unpriced": unpriced, "review": review, "reason": reason}

    async def _orders_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """Orders place at once and a fill can only be offset, so the card shows each one, its estimated
        gain, what it does to the cash, and what the guard has to say short of refusing."""
        from app.aurea_core import markets
        from app.conduit.execution import venue_for_firm

        a = await self._order_args(inputs)
        firm = await self._firm()
        say = markets.money_for(firm)
        orders, account = a["order_set"], a["account"]
        where = f"{account.name}{f' · {account.custodian}' if account.custodian else ''}"
        rows: list[tuple[str, Any]] = [
            ("Mandate", a["mandate"].name),
            ("Account", f"{where} (the first of {a['accounts']})" if a["accounts"] > 1 else where)]
        for n, o in enumerate(orders, 1):
            at = (f"at about {markets.money(o['est_price'], firm.base_currency, dp=2)}, {say(o['est_value'])}"
                  if o["symbol"] not in a["unpriced"] else "no real price")
            gain = o.get("est_realised_gain")
            result = f", {'loss' if gain < 0 else 'gain'} about {say(abs(gain))}" if gain is not None else ""
            rows.append((f"Order {n}", f"{o['side'].title()} {float(o['quantity']):.12g} {o['symbol']} {at}{result}"))
        filling = [o for o in orders if o["symbol"] not in a["unpriced"]]
        buys = sum(o["est_value"] for o in filling if o["side"] == "buy")
        sells = sum(o["est_value"] for o in filling if o["side"] == "sell")
        cash = float(account.cash_balance or 0)
        rows.append(("Cash, before fees", f"{say(cash)} becomes {say(cash + sells - buys)}"))
        if a["unpriced"]:
            rows.append(("Will not fill", ", ".join(a["unpriced"])))
        policy = a["review"]["policy"]
        if policy:
            rows.append(("IPS", f"Version {policy.version}: breaches no term and widens no breach"))
        if a["review"]["concentrated"]:
            rows.append(("Concentration", ", ".join(a["review"]["concentrated"]) + " of the book"))
        if a["review"]["watched"]:
            rows.append(("Under watch", ", ".join(a["review"]["watched"])))
        if a["review"].get("outside_target_market"):
            rows.append(("Outside its target market", "; ".join(a["review"]["outside_target_market"])))
        from app.aurea_core import fund_switches

        rows += await fund_switches.card_rows(self.session, firm, filling)      # B-438: a switch is a sale and a purchase
        from app.aurea_core import stp_holds

        # B-458: a sale of a fund a systematic transfer draws from is a person's to make; the card names what it leaves.
        rows += [(stp_holds.LABEL, stp_holds.sale_words(r, say)) for r in await stp_holds.sales(self.session, firm, filling)]
        from app.aurea_core import nav_day

        rows += await nav_day.card_rows(self.session, firm, filling)      # B-464: each fund order's NAV day if sent now
        for note in a["review"].get("notes") or []:
            rows.append(("Note", note))
        if a["review"].get("gain_budget"):       # B-433: what the set does to each selling taxpayer's budget
            from app.aurea_core import gain_budget

            rows += [("Gain budget", gain_budget.said(b, say)) for b in a["review"]["gain_budget"]]
        if a["review"].get("frictions"):         # B-434: exit load, STT, short-term lots and what waiting changes
            from app.aurea_core import frictions

            rows += frictions.card_rows(a["review"]["frictions"], say)
        for etf in a["review"].get("etf_screen") or []:      # B-542: a market order on an ETF with no readable screen; flagged, not refused
            rows.append((f"ETF {etf['symbol']}", etf["say"]))
        for flag in a["review"]["flags"]:
            rows.append((f"Review {flag['symbol']}", f"Sold at a loss in {flag['account']} on {flag['on']}"))
        venue = venue_for_firm(firm)
        if getattr(venue, "refusal", None):   # positions owned by a product that cannot take this order (B-165)
            raise ExecutorError(venue.refusal)
        rows.append(("Venue", getattr(venue, "label", None) or (venue.key if venue.reaches_market else "Paper: real prices and book entries, no market reached")))
        rows.append(("Reason", a["reason"].strip() or None))
        return rows

    async def execute_orders(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Submit buy/sell orders on a mandate's first account, via the same order
        engine (draft -> staged -> placed -> filled -> settled) the drift-rebalancing
        agent uses — real prices, real book entries, honest about a paper venue."""
        from app.conduit.execution import execute_order_set
        from app.models.tenant import Firm
        from app.provenance import ledger

        a = await self._order_args(inputs)
        mandate_id, order_set = a["mandate"].id, a["order_set"]
        firm = await self.session.get(Firm, self.firm_id)
        result = await execute_order_set(
            self.session, firm=firm, order_set=order_set, mandate_id=mandate_id, actor=str(self.role),
        )
        # A direct order has no proposal to carry its record, so the ledger does.
        await ledger.append_entry(self.session, firm_id=self.firm_id, event_type="direct_order_placed", actor=await self._shelf_user(), content={
            "mandate_id": str(mandate_id), "reason": a["reason"], "orders": [{"side": o["side"], "symbol": o["symbol"], "quantity": float(o["quantity"]), "est_value": o["est_value"]} for o in order_set],
            "settled": result["orders_settled"], "failed": result["orders_failed"], "venue": result["venue"], "role": str(self.role),
            **({"settlement_breaks": result["breaks"]} if result["breaks"] else {}),
            **({"waiting": result["orders_waiting"]} if "orders_waiting" in result else {})})

        from app.aurea_core import india_onboarding

        signers = await india_onboarding.holder_note(self.session, firm, a["account"])
        note = result.get("note") or (
            f"{result['orders_settled']} of {result['orders_created']} order(s) filled and "
            f"settled via '{result['venue']}'"
            + ("" if result["reaches_market"] else " (paper venue — real prices and real book "
                                                   "entries, but no market was reached)")
            + (f". {result['orders_failed']} could not be executed." if result["orders_failed"] else ".")
        )
        if result["breaks"]:
            from app.conduit.execution import breaks_said

            note += breaks_said(result["breaks"])

        if signers:
            note = f"{note} {signers}"

        return {
            "mandate_id": str(mandate_id),
            "orders_count": len(order_set),
            "orders_settled": result["orders_settled"],
            "orders_failed": result["orders_failed"],
            "venue": result["venue"],
            "fills": result["settled"],
            "failed": result["failed"],
            "settlement_breaks": result["settlement_breaks"],
            "breaks": result["breaks"],
            "message": note,
            # India: the frictions as worked before the set was placed, since the lots it sold are gone after (B-434).
            **({"frictions": a["review"]["frictions"]} if a["review"].get("frictions") else {}),
            # Sent to the product that owns the book: waiting for its confirmation to sync back (B-165).
            **({"orders_waiting": result["orders_waiting"], "sent_to": result["sent_to"]} if "orders_waiting" in result else {}),
        }

    async def _goal_changes(self, inputs: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
        """The goal and what would change on it, checked before any of it is written."""
        from datetime import date

        goal_id = _parse_uuid(inputs.get("goal_id") or "", "goal_id")
        target = inputs.get("target")
        timeline = inputs.get("timeline")
        priority = inputs.get("priority")
        basis = inputs.get("target_basis")
        index = inputs.get("index")

        goal = await self.session.get(Goal, goal_id)
        if not goal or goal.firm_id != self.firm_id:
            raise ExecutorError(f"Goal {goal_id} not found or access denied")

        changes: dict[str, Any] = {}
        if target is not None:
            try:
                changes["target_amount"] = float(target)
            except (TypeError, ValueError):
                raise ExecutorError("target must be a number.")
        if timeline:
            # Only a bare 4-digit year is unambiguous from conversation; anything
            # else (e.g. "5 years") is left for the goal-planning UI to resolve.
            text = str(timeline).strip()
            if not (text.isdigit() and len(text) == 4):
                raise ExecutorError(f"'{timeline}' is not a specific year, so the target date cannot be set from it.")
            changes["target_date"] = date(int(text), 12, 31)
        if priority:
            mapped = {"high": 1, "medium": 2, "low": 3}.get(str(priority).lower())
            if mapped is None:
                raise ExecutorError("priority must be high, medium or low.")
            changes["priority"] = mapped
        changes.update(self._goal_basis_changes(goal, basis, index))
        from app.aurea_core import goal_record

        try:
            more = await goal_record.more_changes(self.session, await self._firm(), goal, inputs)
        except goal_record.GoalError as exc:
            raise ExecutorError(str(exc))
        changes.update(self._goal_tier_change(goal, inputs.get("tier")))
        if more["rows"]:
            changes["_more"] = more
        if not changes:
            raise ExecutorError("Say what to change on this goal: its target, year or date, priority, target basis, index, tier, "
                                "name, retirement age or spending, monthly contribution or funding share. What is already on file "
                                "is no change.")
        return goal, changes

    @staticmethod
    def _goal_basis_changes(goal: Any, basis: Any, index: Any) -> dict[str, Any]:
        """Whether the goal's target is in today's money or a fixed sum, and the index a today's-money target grows
        with (B-211). Written in the goal's `assumptions`, where `goal_tradeoff.grown_target` reads them. Only what
        differs from the goal as it stands is a change."""
        from app.aurea_core import planning

        a = goal.assumptions or {}
        said_basis = str(basis).strip().lower() if basis not in (None, "") else None
        said_index = str(index).strip().lower() if index not in (None, "") else None
        if said_basis is None and said_index is None:
            return {}
        if said_basis is not None and said_basis not in ("today", "nominal"):
            raise ExecutorError("target_basis must be today (today's money, grown to the goal's date) or nominal (a fixed sum).")
        if said_index is not None and said_index not in planning.INFLATION_INDEXES:
            raise ExecutorError(f"index must be one of {', '.join(planning.INFLATION_INDEXES)}.")
        school = goal.kind == "education" and a.get("annual_cost") and a.get("start_year") and a.get("years")
        if school and said_basis == "nominal":
            raise ExecutorError("This education goal is recorded as a yearly cost in today's money from its source, so its target cannot be a fixed sum.")
        now_basis = "today" if (a.get("target_basis") == "today" or school) else ("nominal" if a.get("target_basis") == "nominal" else None)
        after_basis = said_basis or now_basis
        if said_index is not None and after_basis != "today":
            raise ExecutorError("An index applies only to a target in today's money: say target_basis today.")
        changes: dict[str, Any] = {}
        if said_basis is not None and said_basis != now_basis:
            changes["target_basis"] = said_basis
        if after_basis == "today":
            # Not named: what is on file stands, else the goal kind's own index, shown on the card.
            want = said_index or a.get("index") or ("education" if goal.kind == "education" else "cpi")
            if want != a.get("index"):
                changes["index"] = want
        elif a.get("index") is not None and "target_basis" in changes:
            changes["index"] = None   # a fixed sum grows with nothing
        return changes

    @staticmethod
    def _goal_tier_change(goal: Any, tier: Any) -> dict[str, Any]:
        """The goal's tier as a person states it (B-176): needs, wants or wishes, or none to clear it. Written in the
        goal's `assumptions`, where `goal_tradeoff` reads it. Naming what is already on file is no change."""
        from app.aurea_core.goal_tradeoff import TIERS

        if tier in (None, ""):
            return {}
        said = str(tier).strip().lower()
        said = {"need": "needs", "want": "wants", "wish": "wishes"}.get(said, said)
        if said in ("none", "not tiered", "clear"):
            said = None
        elif said not in TIERS:
            raise ExecutorError("tier must be needs, wants or wishes (or none to clear it).")
        on_file = (goal.assumptions or {}).get("tier")
        if said == on_file:
            raise ExecutorError(f"This goal is already {'not tiered' if said is None else 'tiered as ' + said}.")
        return {"tier": said}

    async def _goal_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, markets

        goal, c = await self._goal_changes(inputs)
        say = markets.money_for(await self._firm())
        household = await self.session.get(Household, goal.household_id)
        rank = {1: "High", 2: "Medium", 3: "Low"}
        return [("Goal", goal.name), ("Client", household.name if household else None),
                ("Target", f"{say(float(goal.target_amount))} becomes {say(c['target_amount'])}" if "target_amount" in c else None),
                ("Date", f"{firm_time.spoken(goal.target_date) if goal.target_date else 'None'} becomes {firm_time.spoken(c['target_date'])}"
                 if "target_date" in c else None),
                ("Priority", f"{rank.get(goal.priority, goal.priority)} becomes {rank[c['priority']]}" if "priority" in c else None),
                *self._goal_basis_rows(goal, c),
                ("Tier", f"{self._tier_word((goal.assumptions or {}).get('tier'))} becomes {self._tier_word(c['tier'])}"
                 if "tier" in c else None),
                *(c.get("_more") or {}).get("rows", [])]

    @staticmethod
    def _tier_word(tier: Any) -> str:
        return {"needs": "Needs", "wants": "Wants", "wishes": "Wishes"}.get(tier, "Not tiered")

    @staticmethod
    def _goal_basis_rows(goal: Any, c: dict[str, Any]) -> list[tuple[str, Any]]:
        a = goal.assumptions or {}
        school = goal.kind == "education" and a.get("annual_cost") and a.get("start_year") and a.get("years")
        word = {"today": "Today's money", "nominal": "A fixed sum", None: "Not recorded (read as stated)"}
        index_word = {"cpi": "CPI", "education": "Education inflation", "healthcare": "Healthcare inflation", None: "Nothing"}
        before = "today" if (a.get("target_basis") == "today" or school) else a.get("target_basis") if a.get("target_basis") == "nominal" else None
        rows: list[tuple[str, Any]] = []
        if "target_basis" in c:
            rows.append(("Target basis", f"{word[before]} becomes {word[c['target_basis']]}"))
        if "index" in c:
            rows.append(("Grows with", f"{index_word.get(a.get('index'), a.get('index'))} becomes {index_word[c['index']]}"))
        return rows

    async def update_goal(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Update a household goal's target, timeline, priority, or whether its target is in today's money and the
        index it grows with (B-211)."""
        goal, changes = await self._goal_changes(inputs)
        more = changes.pop("_more", None) or {"columns": {}, "terms": {}}
        basis = {k: changes.pop(k) for k in ("target_basis", "index", "tier") if k in changes}
        changes.update(more["columns"])
        for field, value in changes.items():
            setattr(goal, field, value)
        basis.update(more["terms"])
        if basis:
            # Nothing else in the goal's assumptions changes (B-211).
            terms = dict(goal.assumptions or {})
            for k, v in basis.items():
                if v is None:
                    terms.pop(k, None)
                else:
                    terms[k] = v
            goal.assumptions = terms
        await self.session.flush()

        updates = {**changes, **basis}
        from app.provenance import ledger

        await ledger.append_entry(self.session, firm_id=self.firm_id, event_type="goal_updated", actor=await self._shelf_user(), content={
            "goal_id": str(goal.id), "name": goal.name,
            "changes": {k: v.isoformat() if hasattr(v, "isoformat") else float(v) if k == "target_amount" else v for k, v in updates.items()}})
        if "target_date" in updates:
            updates["target_date"] = updates["target_date"].isoformat()
        if "priority" in updates:
            updates["priority"] = str(inputs.get("priority")).lower()
        # The goal as the goals page now reads it: one goal, one likelihood (goal_tradeoff.likelihoods).
        from app.aurea_core import goal_tradeoff, markets

        say = markets.money_for(await self._firm())
        plan = await goal_tradeoff.for_household(self.session, goal.household_id, firm_id=self.firm_id) if goal.household_id else None
        row = next((g for g in (plan or {}).get("goals", []) if g.get("id") == str(goal.id)), None)
        keep = ("name", "target_amount", "target_basis", "target_today", "index", "inflation", "tier", "success_probability", "on_track", "years", "assumed")
        held = goal.assumptions or {}
        recorded = {k: held.get(k) for k in ("retirement_age", "monthly_contribution", "funding_share")}
        return {
            "goal_id": str(goal.id),
            "household_id": str(goal.household_id) if goal.household_id else None,
            "updates": updates,
            "goal": {**{k: row.get(k) for k in keep}, **recorded, "contribution_basis": row.get("contribution_basis")} if row else None,
            "assumptions_source": (plan or {}).get("assumptions_source"),
            "tiers": (plan or {}).get("tiers"),
            "message": f"Updated goal '{goal.name}'."
                       + (f" Tiered as {basis['tier']}." if basis.get("tier") else " No longer tiered." if "tier" in basis else "")
                       + (f" It is now {row['success_probability']:.0%} likely, on a target of {say(row['target_amount'])} by its date"
                          + (f" ({say(row['target_today'])} in today's money, grown with {row['index']})" if row.get("target_basis") == "today" else "") + "."
                          if row and row.get("success_probability") is not None else ""),
        }

    # ─────────────────────────────────────────────────────────────────────
    # CRM pipeline
    # ─────────────────────────────────────────────────────────────────────

    async def read_crm_pipeline(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """The funnel from lead to invested (aurea_core/pipeline.py): an adviser's own contacts, else the firm's."""
        from app.aurea_core import markets, pipeline
        from app.models.identity import User

        firm = await self._firm()
        out = await pipeline.overview(self.session, firm, await self.session.get(User, self.user_id))
        say = markets.money_for(firm)
        o, w = out["open"], out["won"]
        bits = [f"{o['count']} open deal(s)" + (f", {say(o['estimated_aum'])} estimated" if o["estimated_aum"] else ""),
                f"{w['count']} won ({w['in_onboarding']} onboarding, {w['invested']} invested)", f"{out['lost']['count']} lost"]
        if o["quiet"]:
            bits.append(f"{o['quiet']} gone quiet")
        out["currency"] = firm.base_currency
        out["message"] = f"{out['scope_label']}: " + "; ".join(bits) + "."
        return out

    async def prepare_prospect_meeting(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """What is on file about a prospect before meeting them (aurea_core/pipeline.prospect_brief)."""
        from app.aurea_core import pipeline

        from app.aurea_core import brief_profile, introductions

        firm = await self._firm()
        try:
            out = await pipeline.prospect_brief(self.session, firm, inputs.get("contact_id") or "")
        except pipeline.PipelineError as exc:
            raise ExecutorError(str(exc))
        # The ways in, so a prospect meeting is prepared with who the firm already knows (B-200).
        ways = await introductions.paths(self.session, firm, contact_id=out["contact"]["id"], limit=3)
        out["introductions"] = {"paths": ways["paths"], "in_touch": ways["in_touch"],
                                "recorded_links_to_target": ways["recorded_links_to_target"]}
        present = ["deals", "activity", "not_on_file"] + (["introductions"] if ways["paths"] or ways["in_touch"] else []) \
            + (["booked"] if out["booked"] else [])
        # Talking points from public sources, only where compliance has switched profiling on (B-202).
        from app.aurea_core import persona

        pers = await persona.build(self.session, firm, contact_id=out["contact"]["id"])
        if pers["allowed"]:
            out["persona"] = {k: pers.get(k) for k in ("points", "left_out", "control", "simulated", "expiry_days",
                                                        "sources", "not_on_file", "articles_read", "as_of")}
            present.append("persona")
        # Laid out for whoever is preparing (B-203).
        out["shaped_for"] = await brief_profile.for_user(self.session, firm.id, self.user_id, "prospect", present)
        out["currency"] = firm.base_currency
        best = ways["paths"][0] if ways["paths"] else None
        out["message"] = (f"{out['contact']['name']}: {len(out['opportunities'])} deal(s), {out['activity_count']} logged touch(es)"
                          + (f", next meeting booked {out['booked'][0]['at'][:10]}" if out["booked"] else ", no meeting booked")
                          + (f"; best way in: {best['introducer']['name']}, asked by "
                             f"{'you' if best['ask']['id'] == str(self.user_id) else best['ask']['name']} (score {best['score']})"
                             if best else "; no way in recorded")
                          + (f"; {len(out['persona']['points'])} talking point(s) from public sources"
                             + (" (simulated source)" if out["persona"]["simulated"] else "") if "persona" in out else "")
                          + (f"; not on file: {', '.join(out['not_on_file'])}" if out["not_on_file"] else "") + ".")
        return out

    # ── Introductions (B-200) ────────────────────────────────────────────────────────────────

    async def find_introductions(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.agents.warm_introduction import path_words
        from app.aurea_core import introductions

        try:
            out = await introductions.paths(self.session, await self._firm(), contact_id=inputs.get("contact_id"),
                                            person_id=inputs.get("person_id"), name=inputs.get("name"))
        except introductions.IntroductionError as exc:
            raise ExecutorError(str(exc))
        me = str(self.user_id)
        name = lambda n: f"you ({n['name']})" if n.get("id") == me else n["name"]  # noqa: E731
        for p in out["paths"]:
            p["ask"]["you"] = p["ask"]["id"] == me
        for t in out["in_touch"]:
            t["user"]["you"] = t["user"]["id"] == me
        who = out["target"]["name"]
        if out["paths"]:
            best = out["paths"][0]
            said = (f"{len(out['paths'])} way(s) in to {who}. Best, {best['score']}/100: {path_words(best)}; "
                    f"{name(best['ask'])} to ask {best['introducer']['name']}.")
        else:
            said = f"No way in to {who} from what is recorded."
        if out["in_touch"]:
            said += " Already in touch: " + ", ".join(f"{name(t['user'])} ({t['label']})" for t in out["in_touch"][:3]) + "."
        if not out["recorded_links_to_target"]:
            said += " Nobody is recorded as knowing them; record_relationship adds what someone was told."
        out["message"] = said
        return out

    async def _relationship_terms(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {k: inputs.get(k) for k in ("from_type", "from_id", "from_name", "to_type", "to_id", "to_name", "kind",
                                           "closeness", "how", "evidence")}

    async def _relationship_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import introductions

        try:
            p = await introductions.prepare_link(self.session, await self._firm(), **await self._relationship_terms(inputs))
        except introductions.IntroductionError as exc:
            raise ExecutorError(str(exc))
        me = await self._me()
        return [("Link", f"{p['from'].name} {introductions.KIND_LABEL[p['kind']]} {p['to'].name}"),
                ("From", f"{p['from'].name} · {p['from'].type}"), ("To", f"{p['to'].name} · {p['to'].type}"),
                ("Closeness", p["closeness"] or "Not said"), ("How", p["how"]), ("Evidence", p["evidence"]),
                ("Recorded by", me.full_name if me else None), ("Introduces", "Nobody; nothing is sent")]

    async def record_relationship(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import introductions

        try:
            out = await introductions.record_link(self.session, await self._firm(), await self._me(),
                                                  **await self._relationship_terms(inputs))
        except introductions.IntroductionError as exc:
            raise ExecutorError(str(exc))
        out["message"] = f"Recorded: {out['from']['name']} {out['label']} {out['to']['name']}, in {out['recorded_by']}'s name."
        return out

    # ── A persona, the network map and an RM's LinkedIn export (B-202, B-201 internal part) ──────────

    def _who(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"contact_id": inputs.get("contact_id"), "person_id": inputs.get("person_id"), "name": inputs.get("name")}

    async def read_persona(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import persona

        if UserRole(self.role) == UserRole.CLIENT:
            raise ExecutorError("A persona is never shown to a client.")
        try:
            out = await persona.read(self.session, await self._firm(), **self._who(inputs))
        except persona.PersonaError as exc:
            raise ExecutorError(str(exc))
        left = out["left_out"]
        gone = [f"{left['special_category']} sentence(s) on a special category" if left["special_category"] else "",
                f"{left['adverse_media']} adverse article(s), which stay with screening" if left["adverse_media"] else "",
                f"{left['unchecked']} point(s) whose quote was not in the article" if left["unchecked"] else "",
                f"{left['expired']} article(s) older than {out['expiry_days']} days" if left["expired"] else ""]
        gone = [g for g in gone if g]
        who = out["subject"]["name"]
        out["message"] = ((f"{len(out['points'])} talking point(s) about {who} from {out['articles_read']} article(s)"
                           if out["points"] else f"No talking point about {who} from {out['articles_read']} article(s)")
                          + (f"; left out: {', '.join(gone)}" if gone else "")
                          + ("; the news source is simulated" if out["simulated"] else "")
                          + (f"; not on file: {', '.join(out['not_on_file'])}" if out["not_on_file"] else "")
                          + f". Basis: {out['control']['basis']}.")
        return out

    async def read_network_map(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import introductions, network_map

        try:
            out = await network_map.build(self.session, await self._firm(), **self._who(inputs))
        except introductions.IntroductionError as exc:
            raise ExecutorError(str(exc))
        me = str(self.user_id)
        for n in out["nodes"]:
            n["you"] = n["type"] == "user" and n["id"] == me
        c = out["counts"]
        out["message"] = (f"Around {out['centre']['name']}, {out['depth']} links out: {c['nodes'] - 1} people and entities, "
                          f"{c['recorded']} link(s) a person recorded ({c['linkedin']} from a LinkedIn export) and "
                          f"{c['facts']} the platform holds as fact" + (f"; {c['truncated']} more not drawn" if c["truncated"] else "") + ".")
        return out

    async def _linkedin_prepared(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import linkedin_import

        try:
            return await linkedin_import.prepare(self.session, await self._firm(), await self._me(), inputs.get("csv_text") or "")
        except linkedin_import.LinkedInImportError as exc:
            raise ExecutorError(str(exc))

    async def _linkedin_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import linkedin_import

        p = await self._linkedin_prepared(inputs)
        s = linkedin_import.summary(p)
        names = ", ".join(x["name"] for x in s["linking"][:8]) + (f" and {len(s['linking']) - 8} more" if len(s["linking"]) > 8 else "")
        example = linkedin_import.evidence(s["rm"], p["to_link"][0]["connected_on"]) if p["to_link"] else None
        return [("Whose export", s["rm"]), ("Rows in the export", str(s["rows"])), ("Will be linked", str(s["to_link"])),
                ("Linking", names or "Nobody"), ("Already linked", str(s["already"])), ("Matched", str(s["matched"])),
                ("Skipped, matching nobody", str(s["unmatched"])), ("Skipped, matching two people", str(s["ambiguous"])),
                ("Evidence", example), ("Contacts created", "None; a row matching nobody is only counted")]

    async def import_linkedin_connections(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import linkedin_import

        try:
            out = await linkedin_import.import_connections(self.session, await self._firm(), await self._me(),
                                                           inputs.get("csv_text") or "")
        except linkedin_import.LinkedInImportError as exc:
            raise ExecutorError(str(exc))
        out["message"] = (f"Linked {out['linked']} of {out['rows']} connection(s) to the firm's contacts and clients; "
                          f"{out['already']} already linked, {out['unmatched']} matching nobody (not added), "
                          f"{out['ambiguous']} matching two people (skipped).")
        return out

    # ── The RM's brief profile (B-203) ───────────────────────────────────────────────────────

    async def read_brief_profile(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import brief_profile

        out = await brief_profile.get(self.session, self.firm_id, self.user_id)
        out["suggestions"] = await brief_profile.suggestions(self.session, self.firm_id, self.user_id, out)
        out["sections"] = {kind: [{"key": k, "label": label} for k, label in s] for kind, s in brief_profile.SECTIONS.items()}
        out["lengths"] = list(brief_profile.LENGTHS)
        lead = ", ".join(out["lead_labels"]) or "the default order"
        out["message"] = (f"{'Your' if out['set'] else 'No'} brief profile{'' if out['set'] else ' yet; briefs use the default order'}"
                          + (f": leads with {lead}, {out['length']}" if out["set"] else "")
                          + (f"; strengths {', '.join(out['strengths'])}" if out["strengths"] else "")
                          + (f". {len(out['suggestions'])} suggestion(s) from what you open: "
                             + "; ".join(f"{s['label']} {s['move']} ({s['days']} days)" for s in out["suggestions"])
                             if out["suggestions"] else "") + ".")
        return out

    def _brief_terms(self, inputs: dict[str, Any]) -> dict[str, Any]:
        def as_list(v):
            if v is None:
                return None
            if isinstance(v, str):
                return [x.strip() for x in v.split(",") if x.strip()]
            return list(v)
        return {"lead": as_list(inputs.get("lead")), "length": inputs.get("length"), "strengths": as_list(inputs.get("strengths"))}

    async def _brief_profile_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import brief_profile

        try:
            p = await brief_profile.prepare(self.session, self.firm_id, self.user_id, **self._brief_terms(inputs))
        except brief_profile.BriefProfileError as exc:
            raise ExecutorError(str(exc))
        b, a = p["before"], p["after"]
        label = lambda keys: ", ".join(brief_profile.LABEL[k] for k in keys) or "Default order"
        return [("Whose", f"{b['user']} · your own"),
                ("Leads with", f"{label(b['lead'])} becomes {label(a['lead'])}" if b["lead"] != a["lead"] else label(a["lead"])),
                ("Opens at first", f"{b['length']} becomes {a['length']}" if b["length"] != a["length"] else a["length"]),
                ("Strengths", ", ".join(a["strengths"]) or "None"),
                ("Changes", "Order and emphasis of your briefs; no fact in them")]

    async def set_brief_profile(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import brief_profile

        me = await self._me()
        try:
            out = await brief_profile.save(self.session, self.firm_id, me, **self._brief_terms(inputs))
        except brief_profile.BriefProfileError as exc:
            raise ExecutorError(str(exc))
        out["suggestions"] = await brief_profile.suggestions(self.session, self.firm_id, me.id, out)
        out["message"] = f"Your briefs now lead with {', '.join(out['lead_labels']) or 'the default order'}, {out['length']}."
        return out

    # ── What the agents were asked to remember (B-204) ───────────────────────────────────────

    async def read_agent_preferences(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import decision_memory

        firm = await self._firm()
        prefs = await decision_memory.listing(self.session, firm, agent_key=inputs.get("agent_key") or None,
                                              subject_id=inputs.get("subject_id") or None)
        holds = [p for p in prefs if p["kind"] == "hold"]
        return {"preferences": prefs, "holds": len(holds), "notes": len(prefs) - len(holds),
                "message": (f"{len(holds)} hold(s) and {len(prefs) - len(holds)} note(s) in force"
                            + (": " + "; ".join(f"{p['agent_key']} for {p['subject']}: {p['kind']} '{p['text']}' by {p['made_by']}"
                                                + (f" until {p['until']}" if p["until"] else "") for p in prefs[:6]) if prefs else "")
                            + ".")}

    async def _preference_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import decision_memory
        from app.models.agent_preference import AgentPreference

        firm, me = await self._firm(), await self._me()
        if tool_key == "end_preference":
            try:
                row = await self.session.get(AgentPreference, uuid.UUID(str(inputs.get("preference_id"))))
            except (TypeError, ValueError):
                row = None
            if row is None or row.firm_id != firm.id or row.ended_at is not None:
                raise ExecutorError("No preference in force with that id; read_agent_preferences lists them.")
            return [("Agent", row.agent_key), ("Subject", row.subject_label), ("Kind", row.kind), ("Text", row.text),
                    ("Made by", row.made_by_name), ("After this", "Its finding is raised again" if row.kind == "hold" else "The note stops showing")]
        try:
            p = await decision_memory.prepare(self.session, firm, me, recommendation_id=inputs.get("recommendation_id"),
                                              kind=inputs.get("kind"), text=inputs.get("text"), until=inputs.get("until"))
        except decision_memory.PreferenceError as exc:
            raise ExecutorError(str(exc))
        rec = p["rec"]
        return [("Agent", p["agent_key"]), ("Subject", rec.subject_label), ("From", rec.title),
                ("Kind", "Hold: not raised again" if p["kind"] == "hold" else "Note on its proposals"),
                ("Until", p["until"].isoformat() if p["until"] else "Until ended"), ("In your words", p["text"]),
                ("Made by", me.full_name), ("Never", "Widens the agent's autonomy or changes a fact")]

    async def remember_preference(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import decision_memory

        try:
            out = await decision_memory.remember(self.session, await self._firm(), await self._me(),
                                                 recommendation_id=inputs.get("recommendation_id"), kind=inputs.get("kind"),
                                                 text=inputs.get("text"), until=inputs.get("until"))
        except decision_memory.PreferenceError as exc:
            raise ExecutorError(str(exc))
        out["message"] = (f"Remembered for {out['subject']}: {out['kind']} '{out['text']}'"
                          + (f" until {out['until']}" if out["until"] else "") + ".")
        return out

    async def end_preference(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import decision_memory

        try:
            out = await decision_memory.end(self.session, await self._firm(), await self._me(), inputs.get("preference_id"))
        except decision_memory.PreferenceError as exc:
            raise ExecutorError(str(exc))
        out["message"] = f"Ended: {out['kind']} '{out['text']}' for {out['subject']}."
        return out

    # ── Outside agents through MCP (B-166) ──────────────────────────────────────────────────

    async def read_outside_agents(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import outside_agents as oa

        firm, me = await self._firm(), await self._me()
        keys = await oa.listing(self.session, firm, me)
        active = [k for k in keys if k["state"] == "active"]
        return {"on": oa.switched_on(firm), "keys": keys, "active": len(active),
                "message": ("Outside agents are " + ("on" if oa.switched_on(firm) else "off") + " for the firm. "
                            + (f"{len(active)} active key(s): " + "; ".join(
                                f"{k['label']} (ends {k['key_ends']}, {k['calls']} calls)" for k in active[:6])
                               if active else "No active key.")
                            + " A key is made, and shown once, on the Outside agents page.")}

    async def _outside_agent_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import outside_agents as oa

        try:
            row, why = await oa.prepare_revoke(self.session, await self._firm(), await self._me(),
                                               access_id=inputs.get("access_id"), reason=inputs.get("reason"))
        except oa.OutsideAgentError as exc:
            raise ExecutorError(str(exc))
        return [("Agent", row.label), ("Key ends", row.token_hint), ("Calls made", str(row.calls or 0)),
                ("Reason", why), ("After this", "It can call nothing; what it waits on is declined")]

    async def revoke_outside_agent(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import outside_agents as oa

        try:
            out = await oa.revoke(self.session, await self._firm(), await self._me(),
                                  access_id=inputs.get("access_id"), reason=inputs.get("reason"))
        except oa.OutsideAgentError as exc:
            raise ExecutorError(str(exc))
        out["message"] = f"Revoked the key for {out['label']} (ending {out['key_ends']})."
        return out

    # ── Giving, laid out (B-192) ──────────────────────────────────────────────────────────────

    async def read_giving(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import giving, markets

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")

        def amount(key: str) -> float | None:
            v = inputs.get(key)
            if v in (None, ""):
                return None
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise ExecutorError(f"{key} must be a number.")
            if v < 0:
                raise ExecutorError(f"{key} cannot be negative.")
            return v

        try:
            out = await giving.for_household(self.session, household_id, firm_id=self.firm_id,
                                             annual_giving=amount("annual_giving"), other_itemized=amount("other_itemized"))
        except ValueError as exc:
            raise ExecutorError(str(exc))
        if out["status"] != "assessed":
            out["message"] = f"{out['household']}: giving not assessed. {out['reason']}"
            return out
        say = markets.money_for(await self._firm())
        q, st, b = out["qcd"], out["stock"], out["bunching"]
        parts = []
        for p in q["people"]:
            parts.append(f"{p['person']} may give from an IRA {'now' if p['eligible_now'] else 'from ' + p['eligible_from']}, up to "
                         f"{say(p['limit'])} in {q['tax_year']}" + (f", which could satisfy {say(p['satisfies_rmd_up_to'])} of this year's RMD"
                                                                    if p["satisfies_rmd_up_to"] else ""))
        if st["lots"]:
            top = st["lots"][0]
            parts.append(f"{st['long_held_with_gain']} lot(s) held over a year carry a gain; the largest is {top['symbol']} "
                         f"with {say(top['gain'])} on {say(top['value'])}")
        if b["status"] == "assessed":
            best = max(b["rows"], key=lambda r: r["extra_deduction"])
            parts.append(f"putting {best['years']} year(s) of giving into a donor-advised fund in one year adds "
                         f"{say(best['extra_deduction'])} of deductions over those years against giving each year")
        else:
            parts.append(f"bunching is not assessed: {b['reason']}")
        out["message"] = (f"{out['household']}: " + "; ".join(parts) + ". This lays the choices out; what to give is the client's, "
                          "and what they decide goes on the advice file.")
        return out

    # ── Healthcare in retirement, year by year (B-191) ───────────────────────────────────────

    async def read_healthcare_costs(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import healthcare

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        try:
            out = await healthcare.for_household(self.session, household_id, firm_id=self.firm_id)
        except ValueError as exc:
            raise ExecutorError(str(exc))
        out.pop("by_t", None)
        if out.get("status") == "not_assessed":
            out["message"] = f"{out['household']}: healthcare not assessed. {out.get('reason', '')}"
            return out
        from app.aurea_core import markets

        say = markets.money_for(await self._firm())
        yrs = out.get("years") or []
        first = yrs[0] if yrs else None
        out["message"] = (
            f"{out['household']}: healthcare the retirement plan funds, {len(yrs)} year(s) from {first['year'] if first else '-'}, "
            f"{say(out.get('first_year_today') or 0)} in the first year and {say(out.get('total_today') or 0)} in all, in today's money, "
            "from the firm's stated costs, Medicare Part B and the IRMAA tier two years on."
            + (" Not assessed: " + "; ".join(out["not_assessed"]) + "." if out.get("not_assessed") else "")
            + (" Assumed: " + "; ".join(out["assumed"]) + "." if out.get("assumed") else "")
            + " What cover to buy is the client's.")
        return out

    # ── After-tax results (B-585) ─────────────────────────────────────────────────────────────

    async def read_after_tax(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import after_tax, markets

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        out = await after_tax.for_household(self.session, household_id, firm_id=self.firm_id)
        if out is None:
            raise ExecutorError(f"Household {household_id} not found or access denied")
        if out["status"] != "assessed":
            out["message"] = f"{out['household']}: after-tax results not assessed. {out['reason']}"
            return out
        say = markets.money_for(await self._firm())
        t, b = out["tax"], out["book"]
        pre, aft = out["before_tax"], out["after_tax"]
        out["message"] = (
            f"{out['household']}, the last {out['window']['days']} days: {say(b['short_term'])} of short-term and {say(b['long_term'])} of long-term gains "
            f"in taxable accounts, and {say(b['dividends'])} of dividends, give an estimated tax of {say(t['tax_low'])} to {say(t['tax_high'])}, "
            f"the range because whether the dividends are qualified is not on file"
            + (f". Before tax the return was {pre:.1%}; after tax {aft['low']:.1%} to {aft['high']:.1%}" if pre is not None and aft["low"] is not None else "")
            + f", at the {out['rates']['return_year']} return's rates. Tax when money leaves the IRAs is not counted. An estimate for a qualified person to check.")
        return out

    # ── Survivor readiness: if either dies first (B-584) ─────────────────────────────────────

    async def read_survivor_readiness(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import markets, survivor

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        out = await survivor.for_household(self.session, household_id, firm_id=self.firm_id)
        if out is None:
            raise ExecutorError(f"Household {household_id} not found or access denied")
        if out["status"] != "assessed":
            out["message"] = f"{out['household']}: survivor readiness not assessed. {out['reason']}"
            return out
        say = markets.money_for(await self._firm())
        parts = []
        for sc in out["scenarios"]:
            p = sc["plan"]
            parts.append(
                f"if {sc['dies']} dies first, {sc['survivor']}'s income on file goes from {say(sc['income_before'])} to {say(sc['income_after'])} a year"
                + (f" ({sc['income_not_assessed']} stream(s) not assessed)" if sc["income_not_assessed"] else "")
                + (f", and the plan's likelihood from {p['before']:.0%} to {p['after']:.0%}" if p["after"] is not None else "")
                + (f", {p['after_with_cover']:.0%} with {say(sc['life_cover_paid'])} of life cover paid in" if p["after_with_cover"] is not None else ", with no life cover on file")
                + (f"; {sum(1 for a in sc['accounts'] if not a['beneficiaries'])} account(s) in their name pass through the estate" if any(not a["beneficiaries"] for a in sc["accounts"]) else ""))
        out["message"] = (f"{out['household']}: " + "; ".join(parts) + ". Spending is held at the household's, and single-filer tax "
                          "after a death is not modelled. This lays it out; it decides nothing.")
        return out

    # ── Guardrail spending, run beside fixed spending (B-180) ─────────────────────────────────

    @staticmethod
    def _guardrail_terms(inputs: dict[str, Any]) -> dict[str, Any]:
        """The terms as fractions from the percentages a person said; nothing is filled in."""
        out: dict[str, Any] = {}
        for key, name in (("start_rate", "start_rate_pct"), ("upper_band", "upper_pct"), ("lower_band", "lower_pct"), ("cut", "cut_pct"), ("raise", "raise_pct")):
            value = inputs.get(name)
            if value in (None, ""):
                continue
            try:
                out[key] = float(value) / 100
            except (TypeError, ValueError):
                raise ExecutorError(f"{name} must be a number.")
        if inputs.get("skip_inflation") not in (None, ""):
            out["skip_inflation"] = inputs.get("skip_inflation")
        return out

    async def run_guardrail_spending(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import guardrails, markets

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        terms = self._guardrail_terms(inputs)
        # Only skip_inflation said, with no number: the IPS's terms are read, and the flag is not a rule on its own.
        said = terms if any(k != "skip_inflation" for k in terms) else {}
        try:
            out = await guardrails.for_household(self.session, household_id, firm_id=self.firm_id, terms=said or None)
        except guardrails.GuardrailError as exc:
            raise ExecutorError(str(exc))
        if out is None:
            raise ExecutorError(f"Household {household_id} not found or access denied")
        if out["status"] != "assessed":
            out["message"] = f"{out['household']}: guardrail spending not assessed. {out['reason']}"
            return out
        say = markets.money_for(await self._firm())
        t = out["terms"]
        out["message"] = (
            f"{out['household']}: with a {t['start_rate']:.1%} start rate{' (the plan\'s own)' if t['start_rate_derived'] else ''}, cutting {t['cut']:.0%} past "
            f"{t['upper_band']:.0%} above it and raising {t['raise']:.0%} past {t['lower_band']:.0%} below, the portfolio's first draw is "
            f"{say(out['start_draw_today'])} a year in today's money against {say(out['fixed_draw_today'])} fixed, and the likelihood it lasts is "
            f"{out['success']:.0%} against {out['fixed_success']:.0%}. Cuts come in {out['paths_with_a_cut']:.0%} of futures, a median of {out['median_cuts']:g} each, "
            f"and income falls as low as {out['lowest_income_worst_tenth']:.0%} of the first year's in the worst tenth. "
            f"Terms are {'the ones said' if out['terms_from'] == 'stated' else 'the IPS\'s, version ' + str(out['ips']['ips_version'])}. "
            "This is a run beside fixed spending; nothing changes spending by itself.")
        return out

    async def record_guardrail_terms(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import ips
        from app.models.identity import User

        if self.role != UserRole.ADVISER:
            raise ExecutorError("Only an adviser records the terms of an IPS.")
        mandate_id = _parse_uuid(inputs.get("mandate_id"), "mandate_id")
        user = await self.session.get(User, self.user_id)
        try:
            result = await ips.record_guardrails(self.session, mandate_id, firm_id=self.firm_id, by=user.email if user else "unknown", role=str(self.role),
                                                 accepted_on=self._exit_day(inputs.get("accepted_on"), "accepted_on"), document=inputs.get("document"),
                                                 terms=self._guardrail_terms(inputs), reason=inputs.get("reason"))
        except ips.IpsError as exc:
            raise ExecutorError(str(exc))
        result["message"] = f"Recorded the guardrail terms as version {result['version']} of the IPS for {result['mandate']}, with every other term carried over. They change no spending."
        return result

    async def _guardrail_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, ips

        try:
            r = await ips.prepare_guardrails(self.session, _parse_uuid(inputs.get("mandate_id"), "mandate_id"), firm_id=self.firm_id,
                                             accepted_on=self._exit_day(inputs.get("accepted_on"), "accepted_on"), document=inputs.get("document"),
                                             terms=self._guardrail_terms(inputs), reason=inputs.get("reason"))
        except ips.IpsError as exc:
            raise ExecutorError(str(exc))
        g, was = r["guardrail_spending"], r["was"]
        return [("Mandate", r["mandate"].name), ("Version", f"{was.version if was else 0} to {r['version']}"), ("Accepted on", firm_time.spoken(r["accepted_on"])),
                ("Start rate", f"{g['start_rate']:.2%}" if g["start_rate"] else "The plan's own"),
                ("Upper guardrail", f"{g['upper_band']:.0%} above the start rate"), ("Lower guardrail", f"{g['lower_band']:.0%} below it"),
                ("Cut", f"{g['cut']:.0%}"), ("Raise", f"{g['raise']:.0%}"), ("Inflation after a down year", "Skipped" if g["skip_inflation"] else "Applied"),
                ("Every other term", "Carried over unchanged"), ("Because", r["reason"]), ("Then", "A new version of the IPS; it changes no spending by itself"),
                ("Document", r["document"])]

    # ── What an employer's plan gives a person (B-193) ───────────────────────────────────────

    def _benefit_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {k: inputs.get(k) for k in ("person_id", "kind", "employer", "source_document", "match_rate", "match_up_to", "vesting", "annual_deferral",
                                           "election_year", "payout_start_age", "payout_form", "payout_years")}

    async def read_employer_benefits(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import employer_benefits, markets

        try:
            employer_benefits.may_read(self.role)
        except employer_benefits.EmployerBenefitError as exc:
            raise ExecutorError(str(exc))
        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        out = await employer_benefits.for_household(self.session, household_id, firm_id=self.firm_id)
        if out is None:
            raise ExecutorError(f"Household {household_id} not found or access denied")
        say, s = markets.money_for(await self._firm()), out["summary"]
        out["message"] = (f"{out['household']}: {s['active']} employer benefit(s) on file, {s['matches']} match(es) and {s['deferrals']} deferral(s)"
                          + (f"; at most {say(s['most_matches_add_a_year'])} a year from the matches with income on file" if s["most_matches_add_a_year"] else "")
                          + (f"; {s['matches_not_assessed']} match(es) not assessed with no income on file" if s["matches_not_assessed"] else "")
                          + (f". Nothing on file for {', '.join(out['adults_with_none'])}, which does not mean there is none" if out["adults_with_none"] else "")
                          + ". None of it moves a plan figure.")
        return out

    async def record_employer_benefit(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import employer_benefits
        from app.models.identity import User

        user = await self.session.get(User, self.user_id)
        try:
            row = await employer_benefits.record_benefit(self.session, self.firm_id, role=self.role, recorded_by=user.email if user else "unknown",
                                                         **self._benefit_args(inputs))
        except employer_benefits.EmployerBenefitError as exc:
            raise ExecutorError(str(exc))
        out = await employer_benefits.for_household(self.session, row.household_id, firm_id=self.firm_id)
        out["message"] = f"Recorded the {row.kind.replace('_', ' ')} with {row.employer}. It moves no plan figure."
        return out

    async def end_employer_benefit(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import employer_benefits
        from app.models.identity import User

        user = await self.session.get(User, self.user_id)
        try:
            row = await employer_benefits.end_benefit(self.session, self.firm_id, role=self.role, recorded_by=user.email if user else "unknown",
                                                      benefit_id=inputs.get("benefit_id"), reason=inputs.get("reason"))
        except employer_benefits.EmployerBenefitError as exc:
            raise ExecutorError(str(exc))
        out = await employer_benefits.for_household(self.session, row.household_id, firm_id=self.firm_id)
        out["message"] = f"Ended the {row.kind.replace('_', ' ')} with {row.employer}; it is kept on file with why."
        return out

    async def _benefit_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import employer_benefits, markets

        say = markets.money_for(await self._firm())
        try:
            if tool_key == "end_employer_benefit":
                r = await employer_benefits.prepare_end(self.session, self.firm_id, role=self.role, benefit_id=inputs.get("benefit_id"), reason=inputs.get("reason"))
                b = r["benefit"]
                return [("Person", r["person"].full_name if r["person"] else None), ("Benefit", b.kind.replace("_", " ").capitalize()), ("Employer", b.employer),
                        ("Ending because", r["reason"]), ("Then", "Kept on file with why")]
            r = await employer_benefits.prepare_benefit(self.session, self.firm_id, role=self.role, **self._benefit_args(inputs))
            match = r["kind"] == "retirement_match"
            return [("Person", r["person"].full_name), ("Benefit", r["kind"].replace("_", " ").capitalize()), ("Employer", r["employer"]),
                    ("Employer adds", f"{r['match_rate']:.0%} of what they put in" if match else None),
                    ("Up to", f"{r['match_up_to']:.1%} of pay" if match else None), ("Vests", r["vesting"]),
                    ("Deferred a year", say(r["annual_deferral"]) if r["annual_deferral"] else None), ("Elected in", str(r["election_year"]) if r["election_year"] else None),
                    ("Paid from age", str(r["payout_start_age"]) if r["payout_start_age"] else None),
                    ("Paid as", (r["payout_form"] or "").replace("_", " ") + (f" over {r['payout_years']} years" if r["payout_years"] else "") if r["payout_form"] else None),
                    ("Then", "Recorded; it moves no plan figure"), ("Plan document", r["document"])]
        except employer_benefits.EmployerBenefitError as exc:
            raise ExecutorError(str(exc))

    # ── What gives a plan a reason to be looked at again, and how fast it was (B-188) ─────────

    async def read_plan_triggers(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import plan_record, plan_triggers

        try:
            plan_record.may_read(self.role)
        except plan_record.PlanRecordError as exc:
            raise ExecutorError(str(exc))
        if inputs.get("household_id"):
            household_id = _parse_uuid(inputs["household_id"], "household_id")
            out = await plan_triggers.for_household(self.session, household_id, firm_id=self.firm_id)
            if out is None:
                raise ExecutorError(f"Household {household_id} not found or access denied")
            s, tier = out["summary"], out["tier"]
            out["message"] = (
                f"{out['household']}: {s['triggers']} trigger(s) on file, {s['answered']} answered and {s['open']} open"
                + (f", the plan touched a median {s['median_days']:g} day(s) after a trigger" if s["median_days"] is not None else "")
                + (f", the oldest open one waiting {s['longest_open_days']} day(s)" if s["longest_open_days"] is not None else "")
                + (f". Tier: {tier['label']}, set by {tier['set_by']}" if tier else ". No tier is set")
                + ". No target is supplied. This decides nothing.")
            return out
        out = await plan_triggers.for_firm(self.session, self.firm_id)
        s = out["summary"]
        out["message"] = (f"{s['households_with_triggers']} household(s) have a trigger on file: {s['answered']} answered, {s['open']} open"
                          + (f", a median {s['median_days']:g} day(s) to touch the plan" if s["median_days"] is not None else "")
                          + (f", the longest open one {s['longest_open_days']} day(s)" if s["longest_open_days"] is not None else "")
                          + f", and {s['tier_not_set']} with no tier set. No target is supplied.")
        return out

    async def set_plan_tier(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import plan_triggers
        from app.models.identity import User

        user = await self.session.get(User, self.user_id)
        try:
            row = await plan_triggers.set_tier(self.session, self.firm_id, role=self.role, recorded_by=user.email if user else "unknown",
                                               household_id=inputs.get("household_id"), tier=inputs.get("tier"), reason=inputs.get("reason"))
        except plan_triggers.PlanTriggerError as exc:
            raise ExecutorError(str(exc))
        out = await plan_triggers.for_household(self.session, row.household_id, firm_id=self.firm_id)
        out["message"] = f"{out['household']}'s plan is now a {out['tier']['label']}. It changes no plan and no task."
        return out

    async def _plan_tier_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import plan_triggers

        try:
            r = await plan_triggers.prepare_tier(self.session, self.firm_id, role=self.role, household_id=inputs.get("household_id"),
                                                 tier=inputs.get("tier"), reason=inputs.get("reason"))
        except plan_triggers.PlanTriggerError as exc:
            raise ExecutorError(str(exc))
        return [("Client", r["household"].name), ("Plan tier", r["label"].capitalize()), ("Replaces", r["was"].tier.replace("_", " ") if r["was"] else "Not set"),
                ("Because", r["reason"]), ("Then", "Recorded on the file; it changes no plan and no task")]

    # ── The Roth window, year by year (B-190) ───────────────────────────────────────────────

    async def read_roth_window(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import roth_window

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        try:
            out = await roth_window.for_household(self.session, household_id, firm_id=self.firm_id)
        except ValueError as exc:
            raise ExecutorError(str(exc))
        if out["status"] != "assessed":
            out["message"] = f"{out['household']}: {out['status'].replace('_', ' ')}. {out['reason']}"
            return out
        from app.aurea_core import markets

        say = markets.money_for(await self._firm())
        w, t, yrs = out["window"], out["totals"], out["years"]
        first = yrs[0]
        room = first["room_in_bracket"]
        crossing = [y["year"] for y in yrs if y["bracket_room_crosses_irmaa"]]
        out["message"] = (
            f"{out['household']}: {t['years']} year(s) from {w['from_year']} to {w['to_year']}, {w['ends']}, in today's money, "
            f"filing {out['filing_label']} ({out['filing_basis']})."
            + (f" In {first['year']} taxable income of {say(first['taxable_income'])} sits in the {first['bracket']:.0%} bracket; "
               f"converting {say(room['room'])} reaches its top and adds {say(room['tax'])} of tax." if room else
               f" In {first['year']} taxable income is in the top bracket.")
            + f" The room to each year's bracket top totals {say(t['room_in_brackets'])} against {say(t['ira_balance'])} in traditional IRAs."
            + (f" In {', '.join(map(str, crossing))} that room crosses a Medicare IRMAA line two years on." if crossing else "")
            + (" " + "; ".join(out["assumed"]) + "." if out["assumed"] else "")
            + " ACA credits and state tax are not modelled. This lays the window out; whether to convert is the client's.")
        return out

    # ── Social Security for a couple, laid out (B-184) ───────────────────────────────────────

    async def read_social_security(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import social_security

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        try:
            out = await social_security.couple(self.session, household_id, firm_id=self.firm_id)
        except ValueError as exc:
            raise ExecutorError(str(exc))
        if out["status"] == "not_assessed":
            out["message"] = f"{out['household']}: not assessed. {out['reason']}"
            return out
        names = {p["id"]: p["name"] for p in out["people"]}
        on_file = next((p for p in out["pairs"] if p["on_file"]), None)
        best = max(out["pairs"], key=lambda p: p.get("retirement_success") or 0)
        said = lambda p: " and ".join(f"{names[i]} at {a}" for i, a in p["claim"].items())  # noqa: E731
        out["message"] = (
            f"{out['household']}: {len(out['pairs'])} pairs of claim ages laid out in today's money, to age {out['plan_to_age']}."
            + (f" As on file ({said(on_file)}): ${on_file['both']:,.0f} a year while both live, ${on_file['lifetime_today']:,.0f} in total."
               if on_file else "")
            + (f" The retirement plan is likeliest with {said(best)} ({best['retirement_success']:.0%})." if best.get("retirement_success") is not None else "")
            + (" Spousal and survivor benefits are not assessed: one statement is on file." if out["status"] == "one_statement" else "")
            + " Tax on benefits and the earnings test are not modelled. This lays the choices out; the claim is the client's.")
        return out

    # ── A filed tax return, recorded from the document (B-183) ───────────────────────────────

    RETURN_FACTS = ("person_ids", "tax_year", "filing_status", "agi", "taxable_income", "marginal_rate", "effective_rate",
                    "qbi_deduction", "carryforwards", "basis_8606", "state", "source_document")

    async def read_tax_returns(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import tax_returns
        from app.models.graph import Household

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        household = await self.session.get(Household, household_id)
        if household is None or household.firm_id != self.firm_id:
            raise ExecutorError("That household is not one of this firm's.")
        rows = await tax_returns.for_household(self.session, household_id, firm_id=self.firm_id)
        standing = {r["id"] for r in tax_returns.standing(rows)}
        for r in rows:
            r["standing"] = r["id"] in standing
        return {"household_id": str(household_id), "household": household.name, "returns": rows,
                "message": (f"{household.name}: {len(rows)} return(s) on file"
                            + (", latest " + ", ".join(f"{r['tax_year']} ({r['filing_label']}, {' & '.join(r['people'])})"
                                                       for r in rows if r["standing"]) if rows else "")
                            + ". No return on file does not mean none was filed.")}

    async def _return_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import tax_returns

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        try:
            r = await tax_returns.prepare(self.session, await self._firm(), household_id,
                                          **{k: inputs.get(k) for k in self.RETURN_FACTS})
        except tax_returns.TaxReturnError as exc:
            raise ExecutorError(str(exc))
        usd = lambda v: f"${v:,.0f}"  # noqa: E731
        out: list[tuple[str, Any]] = [
            ("Client", r["household"].name), ("Return", f"{r['tax_year']} · {tax_returns.FILING_STATUSES[r['filing_status']]}"),
            ("On it", " & ".join(p.full_name for p in r["people"])), ("AGI", usd(r["agi"])), ("Taxable income", usd(r["taxable_income"]))]
        if r["marginal_rate"] is not None:
            out.append(("Marginal rate", f"{r['marginal_rate']:.1%}"))
        if r["effective_rate"] is not None:
            out.append(("Effective rate", f"{r['effective_rate']:.1%}"))
        if r["qbi_deduction"] is not None:
            out.append(("QBI deduction", usd(r["qbi_deduction"])))
        for c in r["carryforwards"]:
            out.append((f"Carryforward, {c['kind'].replace('_', ' ')}", usd(c["amount"])))
        names = {str(p.id): p.full_name for p in r["people"]}
        for pid, amt in r["basis_8606"].items():
            out.append((f"Form 8606 basis, {names[pid]}", usd(amt)))
        if r["state"]:
            out.append(("State", r["state"]))
        out += [("Document", r["document"]), ("After this", "Added, never edited; the Roth room and harvesting read it and name its year")]
        return out

    async def record_tax_return(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import tax_returns

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        me = await self._me()
        try:
            row = await tax_returns.record(self.session, await self._firm(), household_id, by=me.full_name or me.email,
                                           **{k: inputs.get(k) for k in self.RETURN_FACTS})
        except tax_returns.TaxReturnError as exc:
            raise ExecutorError(str(exc))
        rows = await tax_returns.for_household(self.session, household_id, firm_id=self.firm_id)
        r = next(x for x in rows if x["id"] == str(row.id))
        return {**r, "household_id": str(household_id), "standing": True,
                "message": f"Recorded the {r['tax_year']} return ({r['filing_label']}) from {r['document']}."}

    # ── A household's own currency (B-713) ───────────────────────────────────────────────────

    CURRENCY_FACTS = ("household_id", "currency", "source_document")

    async def _household_currency_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import household_currency

        try:
            ready = await household_currency.prepare(self.session, await self._firm(), self.role,
                                                     **{k: inputs.get(k) for k in self.CURRENCY_FACTS})
        except household_currency.CurrencyError as exc:
            raise ExecutorError(str(exc))
        was = f"{ready['was']} · " + ("recorded" if ready["was_source"] == "household" else "the firm's, none recorded")
        return [("Household", ready["household"].name), ("Currency", ready["currency"]), ("Was", was), ("Document", ready["document"]),
                ("After this", "Its balance sheet and cover read in this currency; items in another are listed, not added")]

    async def record_household_currency(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import household_currency

        me = await self._me()
        try:
            out = await household_currency.record(self.session, await self._firm(), self.role, by=me.full_name or me.email, actor=me,
                                                  **{k: inputs.get(k) for k in self.CURRENCY_FACTS})
        except household_currency.CurrencyError as exc:
            raise ExecutorError(str(exc))
        return {**out, "message": f"Recorded {out['household']} in {out['currency']}. Nothing is converted."}

    # ── New Zealand tax inputs, recorded from a document (B-714) ─────────────────────────────

    NZ_TAX_FACTS = ("person_id", "pir", "kiwisaver_rate", "kiwisaver_temporary_reduction", "employer_contribution_rate",
                    "properties", "source_document")

    async def _nz_tax_inputs_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """The Confirm card: who, each figure as it will stand, each property with its dates, and the document."""
        from app.aurea_core import markets, nz_tax_inputs

        try:
            ready = await nz_tax_inputs.prepare(self.session, await self._firm(), self.role,
                                                **{k: inputs.get(k) for k in self.NZ_TAX_FACTS})
        except nz_tax_inputs.NzTaxInputError as exc:
            raise ExecutorError(str(exc))
        c, pct = ready["changes"], nz_tax_inputs._pct
        out: list[tuple[str, Any]] = [("Person", ready["person"].full_name)]
        if "pir" in c:
            out.append(("PIR", pct(c["pir"])))
        if "kiwisaver_rate" in c:
            out.append(("KiwiSaver rate", pct(c["kiwisaver_rate"]) + (" · temporary reduction" if c.get("kiwisaver_temporary_reduction") else "")))
        if "employer_contribution_rate" in c:
            out.append(("Employer rate", pct(c["employer_contribution_rate"])))
        say = markets.money_for(await self._firm())
        for i, p in enumerate(c.get("properties") or [], 1):
            parts = [p["address"]]
            if p.get("title_registered_on"):
                parts.append(f"title registered {p['title_registered_on']}")
            if "main_home" in p:
                parts.append("main home" if p["main_home"] else "not the main home")
            if p.get("value") is not None:
                parts.append(say(p["value"]))
            out.append((f"Property {i}", " · ".join(parts)))
        out += [("Document", ready["document"]), ("After this", "On the person's file with who recorded it; the tax report reads it")]
        return out

    async def record_nz_tax_inputs(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import nz_tax_inputs

        me = await self._me()
        try:
            out = await nz_tax_inputs.record(self.session, await self._firm(), self.role, by=me.full_name or me.email, actor=me,
                                             **{k: inputs.get(k) for k in self.NZ_TAX_FACTS})
        except nz_tax_inputs.NzTaxInputError as exc:
            raise ExecutorError(str(exc))
        return {**out, "message": f"Recorded {out['person']}'s New Zealand tax inputs from {out['document']}."}

    # ── Plan scenarios, saved and ranked (B-179) ─────────────────────────────────────────────

    SCENARIO_LEVERS = ("retire_at", "spending", "claim_age", "goal_id", "goal_years_delta", "goal_target", "extra_contribution",
                       "one_off_amount", "one_off_year")

    def _levers(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {k: inputs.get(k) for k in self.SCENARIO_LEVERS if inputs.get(k) not in (None, "")}

    async def run_plan_scenario(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import markets, scenarios

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        try:
            out = await scenarios.run(self.session, await self._firm(), household_id, self._levers(inputs))
        except scenarios.ScenarioError as exc:
            raise ExecutorError(str(exc))
        say = markets.money_for(await self._firm())
        c, b, a = out["change"], out["before"], out["after"]
        said = []
        if b["retirement_success"] is not None:
            said.append(f"Retirement success {b['retirement_success']:.0%} to {a['retirement_success']:.0%}")
        moved = [g for g in c["goals"] if g["points"]]
        if moved:
            said.append("; ".join(f"{g['goal']} {g['before']:.0%} to {g['after']:.0%}" for g in moved))
        if c["funded_ratio"] is not None:
            said.append(f"funded ratio {b['funded_ratio']:.2f} to {a['funded_ratio']:.2f}")
        given = out["given_up"]
        out["message"] = (f"{out['household']}: " + "; ".join(said) + f". It gives up {say(given['today'])} in today's money ("
                          + "; ".join(p["basis"] for p in given["parts"]) + ")"
                          + (f", {out['points_per_10k']:+.1f} success points per {say(10_000)} given up." if out["points_per_10k"] is not None else ".")
                          + " An estimate on the firm's assumptions; nothing is saved or changed.")
        return out

    async def _scenario_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import markets, scenarios

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        try:
            plan = await scenarios.prepare_save(self.session, await self._firm(), household_id, name=inputs.get("name"),
                                                levers=self._levers(inputs))
        except scenarios.ScenarioError as exc:
            raise ExecutorError(str(exc))
        r, say = plan["result"], markets.money_for(await self._firm())
        out: list[tuple[str, Any]] = [("Scenario", plan["name"]), ("Client", r["household"])]
        if r["before"]["retirement_success"] is not None:
            out.append(("Retirement success", f"{r['before']['retirement_success']:.0%} → {r['after']['retirement_success']:.0%}"))
        for g in r["change"]["goals"]:
            if g["points"]:
                out.append((g["goal"], f"{g['before']:.0%} → {g['after']:.0%}"))
        if r["change"]["funded_ratio"] is not None:
            out.append(("Funded ratio", f"{r['before']['funded_ratio']:.2f} → {r['after']['funded_ratio']:.2f}"))
        out.append(("Given up, today's money", say(r["given_up"]["today"])))
        out.append(("After this", "Kept on the household's scenarios; no record changes"))
        return out

    async def save_plan_scenario(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import scenarios

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        try:
            out = await scenarios.save(self.session, await self._firm(), await self._me(), household_id,
                                       name=inputs.get("name"), levers=self._levers(inputs))
        except scenarios.ScenarioError as exc:
            raise ExecutorError(str(exc))
        out["message"] = f"Saved '{out['name']}' on {out['result']['household']}'s scenarios. No record was changed."
        return out

    async def read_plan_scenarios(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import scenarios

        household_id = _parse_uuid(inputs.get("household_id") or "", "household_id")
        try:
            out = await scenarios.saved(self.session, await self._firm(), household_id)
        except scenarios.ScenarioError as exc:
            raise ExecutorError(str(exc))
        top = out["scenarios"][:3]
        out["message"] = (f"{out['household']}: {len(out['scenarios'])} saved scenario(s)"
                          + (", best first: " + "; ".join(f"{r['rank']}. {r['name']}" for r in top) if top else "") + ".")
        return out

    # ── The firm's planning assumptions, one versioned record (B-174) ─────────────────────────

    @staticmethod
    def _assumption_value(unit: str, value) -> str:
        if value is None:
            return "—"
        if unit == "rate":
            return f"{float(value) * 100:.2f}".rstrip("0").rstrip(".") + "%"
        if unit == "money":
            return f"{float(value):,.0f} a year, in the firm's currency"
        return f"{int(value)} {'years' if unit == 'age' else unit}" if unit != "age" else str(int(value))

    async def read_assumption_set(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import assumptions

        out = await assumptions.read(self.session, await self._firm())
        firm_set = [f for f in out["figures"] if f["whose"] == "firm"]
        head = f"Version {out['version']}, recorded by {out['by']}" if out["version"] else "No version recorded yet"
        out["message"] = (f"{head}. {len(firm_set)} of {len(out['figures'])} figures are the firm's; the rest are "
                          "its market's suggestions or the platform's defaults, each named with its source.")
        return out

    async def _assumption_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import assumptions

        try:
            plan = await assumptions.prepare(self.session, await self._firm(), await self._me(),
                                             changes=inputs.get("changes"), reason=inputs.get("reason"), **cma_terms(inputs))
        except assumptions.AssumptionError as exc:
            raise ExecutorError(str(exc))
        out: list[tuple[str, Any]] = [("Version", str(plan["version"]))]
        for c in plan["changes"]:
            out.append((c["label"], f"{self._assumption_value(c['unit'], c['before'])} → "
                                    f"{self._assumption_value(c['unit'], c['after'])}"))
            out.append(("Source", c["source"]))
        line = self._assumption_value("rate", plan["refresh_line"]) + (" (platform default)" if plan["refresh_line_assumed"] else "")
        out += cma_rows(plan["workings"])
        out += [("Reason", plan["reason"]), ("Refresh line", line),
                ("After this", "Every projection runs on this version; a household that moves past the line gets a review task")]
        return out

    async def record_assumption_set(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import assumptions

        try:
            out = await assumptions.record(self.session, await self._firm(), await self._me(),
                                           changes=inputs.get("changes"), reason=inputs.get("reason"), **cma_terms(inputs))
        except assumptions.AssumptionError as exc:
            raise ExecutorError(str(exc))
        r = out["recorded"]["refresh"]
        named = f" as vintage {out['recorded']['vintage']}" if out["recorded"]["vintage"] else ""
        out["message"] = (f"Recorded version {out['version']}{named}. " + (
            f"Measured {r.get('measured', 0)} households; {r.get('tasks', 0)} moved past the line and have a review task "
            "for their adviser." if r.get("run") else "No planning figure moved, so no household was measured."))
        return out

    @staticmethod
    def _contact_args(inputs: dict[str, Any]) -> tuple[str, str]:
        from app.models.crm import CONTACT_TYPES

        full_name = inputs.get("full_name")
        if not full_name:
            raise ExecutorError("full_name is required")
        contact_type = inputs.get("contact_type") or "prospect"
        if contact_type not in CONTACT_TYPES or contact_type == "client_contact":
            raise ExecutorError("contact_type is prospect, referral_source or centre_of_influence; a contact becomes a client only through onboarding.")
        return full_name, contact_type

    async def _contact(self, inputs: dict[str, Any]):
        from app.models.crm import CrmContact

        contact_id = _parse_uuid(inputs.get("contact_id") or "", "contact_id")
        contact = (await self.session.execute(
            select(CrmContact).where(CrmContact.id == contact_id, CrmContact.firm_id == self.firm_id)
        )).scalar_one_or_none()
        if contact is None:
            raise ExecutorError(f"Contact {contact_id} not found")
        return contact

    async def _opportunity_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        title = inputs.get("title")
        if not title:
            raise ExecutorError("title is required")
        contact = await self._contact(inputs)
        probability = None
        if inputs.get("probability_pct") not in (None, ""):
            try:
                probability = int(inputs["probability_pct"])
            except (TypeError, ValueError):
                raise ExecutorError("probability_pct must be a whole number.")
            if not 0 <= probability <= 100:
                raise ExecutorError("probability_pct is between 0 and 100.")
        return {"contact": contact, "title": title, "estimated_aum": inputs.get("estimated_aum"), "probability": probability}

    async def _activity_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from datetime import datetime as _dt, timezone as _tz

        from app.core.db import utcnow
        from app.models.crm import ACTIVITY_TYPES, CrmOpportunity

        detail = inputs.get("detail")
        if not detail:
            raise ExecutorError("detail is required")
        activity_type = inputs.get("activity_type") or "note"
        if activity_type not in ACTIVITY_TYPES:
            raise ExecutorError(f"activity_type must be one of {ACTIVITY_TYPES}")
        contact = await self._contact(inputs)
        opportunity = None
        if inputs.get("opportunity_id"):
            opportunity_id = _parse_uuid(inputs["opportunity_id"], "opportunity_id")
            opportunity = (await self.session.execute(select(CrmOpportunity).where(
                CrmOpportunity.id == opportunity_id, CrmOpportunity.firm_id == self.firm_id,
                CrmOpportunity.contact_id == contact.id))).scalar_one_or_none()
            if opportunity is None:
                raise ExecutorError(f"Opportunity {opportunity_id} is not this contact's.")
        now = utcnow()
        now = now if now.tzinfo else now.replace(tzinfo=_tz.utc)
        at = now
        if inputs.get("occurred_at"):
            try:
                at = _dt.fromisoformat(str(inputs["occurred_at"]).replace("Z", "+00:00"))
            except ValueError:
                raise ExecutorError("occurred_at is a date and time, such as 2026-11-12T10:00.")
            at = at if at.tzinfo else at.replace(tzinfo=_tz.utc)
            if at > now and activity_type != "meeting":
                raise ExecutorError("Only a meeting can be booked ahead; a call, email or note is logged once it has happened.")
        return {"contact": contact, "detail": detail, "activity_type": activity_type, "opportunity": opportunity, "at": at,
                "booked": at > now}

    async def _stage_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import pipeline
        from app.models.crm import CrmContact, CrmOpportunity

        opportunity_id = _parse_uuid(inputs.get("opportunity_id") or "", "opportunity_id")
        row = (await self.session.execute(
            select(CrmOpportunity).where(CrmOpportunity.id == opportunity_id, CrmOpportunity.firm_id == self.firm_id)
        )).scalar_one_or_none()
        if row is None:
            raise ExecutorError(f"Opportunity {opportunity_id} not found")
        try:
            move = pipeline.check_move(row, inputs.get("stage"), inputs.get("reason") or inputs.get("lost_reason"))
        except pipeline.PipelineError as exc:
            raise ExecutorError(str(exc))
        return {"row": row, "move": move, "contact": await self.session.get(CrmContact, row.contact_id)}

    async def _crm_owned_elsewhere(self, tool_key: str) -> str | None:
        """B-163: when a product owns the firm's CRM, why Astra may not make this write here (the activity goes to the
        product as a command instead); None on a native firm, which keeps today's behaviour exactly."""
        from app.foundation import owners

        firm = await self._firm()
        if owners.is_native(firm, "crm") or tool_key == "log_crm_activity":
            return None
        return owners.write_refusal(firm, "crm", {"create_crm_contact": "add the contact",
                                                  "create_crm_opportunity": "open the deal",
                                                  "update_crm_opportunity_stage": "move the deal"}[tool_key])

    async def _crm_command_rows(self, inputs: dict[str, Any]) -> list[tuple[str, Any]] | None:
        """The Confirm card of an activity that goes to the CRM's owner, or None on a native firm."""
        from app.foundation import commands, owners

        firm = await self._firm()
        if owners.is_native(firm, "crm"):
            return None
        a = await self._activity_args(inputs)
        try:
            ready = await commands.prepare_crm_activity(self.session, firm, contact=a["contact"], opportunity=a["opportunity"])
        except commands.CommandRefused as exc:
            raise ExecutorError(str(exc))
        name = ready["adapter"].name
        return [("Contact", a["contact"].full_name), ("Type", a["activity_type"].capitalize()), ("Detail", a["detail"]),
                ("Booked for" if a["booked"] else "When",
                 a["at"].strftime("%d %b %Y %H:%M") if (a["booked"] or inputs.get("occurred_at")) else "Now"),
                ("Opportunity", a["opportunity"].title if a["opportunity"] else None),
                ("Recorded in", f"{name} · {'mock' if ready['connector'].use_mock else 'live'}"),
                ("Here", "Once the next sync brings it back")]

    async def _crm_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import markets
        from app.aurea_core.pipeline import STAGE_LABEL

        if refusal := await self._crm_owned_elsewhere(tool_key):
            raise ExecutorError(refusal)
        if tool_key == "log_crm_activity" and (sent := await self._crm_command_rows(inputs)) is not None:
            return sent
        say = markets.money_for(await self._firm())
        if tool_key == "create_crm_contact":
            name, kind = self._contact_args(inputs)
            return [("Name", name), ("Type", kind.replace("_", " ").capitalize()), ("Email", inputs.get("email")),
                    ("Source", inputs.get("source")), ("Notes", inputs.get("notes"))]
        if tool_key == "create_crm_opportunity":
            a = await self._opportunity_args(inputs)
            return [("Contact", a["contact"].full_name), ("Opportunity", a["title"]),
                    ("Estimated assets", say(float(a["estimated_aum"])) if a["estimated_aum"] else "Not given"),
                    ("Probability", f"{a['probability']}%" if a["probability"] is not None else "Not given"), ("Stage", "Lead")]
        if tool_key == "log_crm_activity":
            a = await self._activity_args(inputs)
            return [("Contact", a["contact"].full_name), ("Type", a["activity_type"].capitalize()), ("Detail", a["detail"]),
                    ("Booked for" if a["booked"] else "When",
                     a["at"].strftime("%d %b %Y %H:%M") if (a["booked"] or inputs.get("occurred_at")) else "Now"),
                    ("Opportunity", a["opportunity"].title if a["opportunity"] else None)]
        a = await self._stage_args(inputs)
        m = a["move"]
        return [("Opportunity", a["row"].title), ("Contact", a["contact"].full_name if a["contact"] else None),
                ("Stage", f"{STAGE_LABEL[m['from']]} becomes {STAGE_LABEL[m['to']]}"),
                ("Lost because" if m["to"] == "lost" else "Reason", m["reason"] or "None given"),
                ("Recorded", "On the deal's activity, in your name")]

    async def create_crm_contact(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.models.crm import CrmContact

        if refusal := await self._crm_owned_elsewhere("create_crm_contact"):
            raise ExecutorError(refusal)
        full_name, contact_type = self._contact_args(inputs)
        row = CrmContact(
            firm_id=self.firm_id, full_name=full_name, contact_type=contact_type,
            email=inputs.get("email"), source=inputs.get("source"), notes=inputs.get("notes"),
            owner_user_id=self.user_id, is_active=True,
        )
        self.session.add(row)
        await self.session.flush()

        return {
            "contact_id": str(row.id), "full_name": row.full_name, "contact_type": row.contact_type,
            "message": f"Added '{row.full_name}' as a {row.contact_type.replace('_', ' ')}.",
        }

    async def create_crm_opportunity(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.core.db import utcnow
        from app.models.crm import CrmOpportunity

        if refusal := await self._crm_owned_elsewhere("create_crm_opportunity"):
            raise ExecutorError(refusal)
        a = await self._opportunity_args(inputs)
        contact, title = a["contact"], a["title"]
        row = CrmOpportunity(
            firm_id=self.firm_id, contact_id=contact.id, title=title, stage="lead",
            estimated_aum=a["estimated_aum"], probability_pct=a["probability"], opened_at=utcnow(),
        )
        self.session.add(row)
        await self.session.flush()

        return {
            "opportunity_id": str(row.id), "contact_name": contact.full_name, "title": row.title,
            "stage": row.stage,
            "message": f"Opened '{row.title}' against {contact.full_name}, stage lead.",
        }

    async def log_crm_activity(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.foundation import owners
        from app.models.crm import CrmActivity

        if not owners.is_native(await self._firm(), "crm"):
            return await self._send_crm_activity(inputs)
        a = await self._activity_args(inputs)
        contact, activity_type = a["contact"], a["activity_type"]
        row = CrmActivity(
            firm_id=self.firm_id, contact_id=contact.id,
            opportunity_id=a["opportunity"].id if a["opportunity"] else None,
            activity_type=activity_type, occurred_at=a["at"], detail=a["detail"],
            logged_by_user_id=self.user_id,
        )
        self.session.add(row)
        await self.session.flush()

        return {
            "activity_id": str(row.id), "contact_name": contact.full_name, "activity_type": activity_type,
            "booked": a["booked"],
            "message": (f"Booked a meeting with {contact.full_name} for {a['at'].strftime('%d %b %Y %H:%M')}." if a["booked"]
                        else f"Logged a {activity_type} with {contact.full_name}."),
        }

    async def _send_crm_activity(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """B-163: the CRM's owner records the activity. It leaves as a command and appears here when a sync brings it
        back; no crm_activity row is written now."""
        from app.foundation import commands
        from app.models.identity import User

        a = await self._activity_args(inputs)
        firm = await self._firm()
        try:
            cmd = await commands.crm_activity(self.session, firm, await self.session.get(User, self.user_id),
                                              contact=a["contact"], opportunity=a["opportunity"],
                                              activity_type=a["activity_type"], at=a["at"], detail=a["detail"])
        except commands.CommandRefused as exc:
            raise ExecutorError(str(exc))
        if cmd.status == "failed":
            raise ExecutorError(f"Not sent: {cmd.error}")
        from app.foundation.owners import owner, owner_name

        name = owner_name(owner(firm, "crm"))
        return {"command_id": str(cmd.id), "status": cmd.status, "sent_to": name, "contact_name": a["contact"].full_name,
                "activity_type": a["activity_type"], "booked": a["booked"],
                "message": f"Sent the {a['activity_type']} with {a['contact'].full_name} to {name}. It appears on their "
                           f"record here when the next sync brings it back."}

    async def update_crm_opportunity_stage(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import pipeline
        from app.models.identity import User

        if refusal := await self._crm_owned_elsewhere("update_crm_opportunity_stage"):
            raise ExecutorError(refusal)
        a = await self._stage_args(inputs)
        row = a["row"]
        try:
            m = await pipeline.move(self.session, await self._firm(), row, a["move"]["to"], a["move"]["reason"],
                                    actor=await self.session.get(User, self.user_id))
        except pipeline.PipelineError as exc:
            raise ExecutorError(str(exc))
        return {
            "opportunity_id": str(row.id), "title": row.title, "stage": row.stage,
            "message": f"Moved '{row.title}' from {m['from']} to {m['to']}" + (f": {m['reason']}." if m["reason"] else "."),
        }

    # ─────────────────────────────────────────────────────────────────────
    # Corporate actions
    # ─────────────────────────────────────────────────────────────────────

    async def read_corporate_actions(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import corporate_actions as engine, holder_actions

        status, named = inputs.get("status"), inputs.get("corporate_action_id")
        held = await holder_actions.scope(self.session, firm_id=self.firm_id, role=self.role, user_id=self.user_id)
        try:
            out = await engine.read(
                self.session, firm_id=self.firm_id, status=status, client=inputs.get("client"), households=held,
                corporate_action_id=_parse_uuid(named, "corporate_action_id") if named else None)
        except engine.CorporateActionError as exc:
            raise ExecutorError(str(exc))

        more = sum(a["entitlements_not_shown"] for a in out)
        return {
            "actions": out, "own_clients_only": held is not None,
            "timeliness": await holder_actions.timeliness(self.session, await self._firm(), held),
            "message": f"{len(out)} corporate action(s)" + (f" with status '{status}'" if status else "")
                       + (f". {more} more holder(s) are not listed: name one event or one client" if more else "") + ".",
        }

    async def _corporate_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import corporate_actions as engine
        from app.aurea_core import firm_time, markets

        firm = await self._firm()
        try:
            if tool_key == "compute_corporate_action_entitlements":
                r = await engine.prepare_compute(self.session, _parse_uuid(inputs.get("corporate_action_id") or "", "corporate_action_id"),
                                                 firm_id=self.firm_id)
                a = r["action"]
                return [("Event", a.action_type.replace("_", " ").capitalize()), ("Instrument", r["instrument"].symbol if r["instrument"] else None),
                        ("Ex date", firm_time.spoken(a.ex_date) if a.ex_date else None),
                        ("Payable", firm_time.spoken(a.payable_date) if a.payable_date else None),
                        ("Voluntary", "Yes, this opens elections" if a.is_voluntary else None),
                        ("Accounts holding", str(r["holders"])), ("New entitlements", str(r["new"])),
                        ("Already computed", str(r["existing"])), ("Entitled", r["basis"]),
                        ("Not worked out", ", ".join(r["unworked"]) or None)]
            r = await engine.prepare_post(self.session, _parse_uuid(inputs.get("entitlement_id") or "", "entitlement_id"),
                                          firm_id=self.firm_id, **{k: inputs.get(k) for k in POST_FIGURES})
            a, row = r["action"], r["row"]
            shares = float(row.shares_entitled)
            if r["direct"]:
                from app.aurea_core import holder_actions

                return [("Event", holder_actions.WORDS[a.action_type].capitalize()),
                        ("Instrument", r["instrument"].symbol if r["instrument"] else None),
                        ("Client", r["client"]), ("Account", r["account_name"]), ("Shares entitled", f"{shares:g}"),
                        *holder_actions.plan_rows(firm, a, row, r["plan"]), ("Effect", "Posts once and cannot be undone")]
            effect = r["effect"]
            return [("Event", a.action_type.replace("_", " ").capitalize()), ("Instrument", r["instrument"].symbol if r["instrument"] else None),
                    ("Client", r["client"]), ("Account", r["account_name"]), ("Shares entitled", f"{shares:g}"),
                    ("Cash in", f"{markets.money(float(effect['cash']), firm.base_currency, dp=2)} at {float(effect['per_share']):g} a share" if "cash" in effect else None),
                    ("Holding", f"{shares:g} becomes {float(effect['new_quantity']):g} at {float(effect['ratio']):g} for 1" if "new_quantity" in effect else None),
                    ("Tax lots", "Reduced in cost" if a.action_type == "return_of_capital" else "Restated" if "new_quantity" in effect else None),
                    ("Effect", "Posts once and cannot be undone")]
        except engine.CorporateActionError as exc:
            raise ExecutorError(str(exc))

    async def compute_corporate_action_entitlements(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import corporate_actions as engine
        from app.aurea_core.corporate_actions import CorporateActionError

        action_id = _parse_uuid(inputs.get("corporate_action_id") or "", "corporate_action_id")
        try:
            action = (await engine.prepare_compute(self.session, action_id, firm_id=self.firm_id))["action"]
            created = await engine.compute_entitlements(self.session, action_id, firm_id=self.firm_id)
        except CorporateActionError as exc:
            raise ExecutorError(str(exc))

        return {
            "corporate_action_id": str(action_id), "created_count": len(created),
            "message": f"Computed {len(created)} new entitlement(s) for {action.action_type}.",
        }

    async def post_corporate_action_entitlement(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import corporate_actions as engine
        from app.models.identity import User

        entitlement_id = _parse_uuid(inputs.get("entitlement_id") or "", "entitlement_id")
        user = await self.session.get(User, self.user_id)
        try:
            figures = {k: inputs.get(k) for k in POST_FIGURES if inputs.get(k) not in (None, "")}
            ready = await engine.prepare_post(self.session, entitlement_id, firm_id=self.firm_id, **figures)
            posted = await engine.post_entitlement(self.session, entitlement_id, firm_id=self.firm_id,
                                                   actor=user.email if user else str(self.user_id), **figures)
        except engine.CorporateActionError as exc:
            raise ExecutorError(str(exc))

        whose = ((f" for {ready['client']}" if ready["client"] else "")
                 + (f" on {ready['account_name']}" if ready["account_name"] else ""))
        return {
            "entitlement_id": str(posted.id), "status": posted.status, "client": ready["client"],
            "account_name": ready["account_name"],
            "cash_amount": float(posted.cash_amount) if posted.cash_amount is not None else None,
            "share_amount": float(posted.share_amount) if posted.share_amount is not None else None,
            "tax_deducted": float(posted.tax_deducted) if posted.tax_deducted is not None else None,
            "actions": await self._event(posted.corporate_action_id),
            "message": f"Posted the entitlement{whose}.",
        }

    # ─────────────────────────────────────────────────────────────────────
    # UMA sleeves
    # ─────────────────────────────────────────────────────────────────────

    async def read_sleeves(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import sleeves as engine
        from app.models.sleeves import Sleeve

        account_id = _parse_uuid(inputs.get("account_id") or "", "account_id")
        sleeves = (await self.session.execute(
            select(Sleeve).where(Sleeve.account_id == account_id, Sleeve.firm_id == self.firm_id)
        )).scalars().all()
        if not sleeves:
            return {"account_id": str(account_id), "sleeves": [], "reconciliation": None,
                    "message": "This account has no sleeves — it runs a single model."}

        reconciliation = await engine.reconcile(self.session, account_id)

        return {
            "account_id": str(account_id),
            "sleeves": [{
                "id": str(s.id), "name": s.name, "target_weight": float(s.target_weight),
                "status": s.status,
            } for s in sleeves],
            "reconciliation": reconciliation,
            "message": (
                f"{len(sleeves)} sleeve(s). Reconciliation "
                + ("clean." if reconciliation["clean"] else
                   f"found {len(reconciliation['breaks'])} break(s) and "
                   f"{len(reconciliation['orphaned_attributions'])} orphaned attribution(s).")
            ),
        }

    async def net_sleeve_intents(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core.sleeves import SleeveIntent, net_intents

        intents_in = inputs.get("intents") or []
        if not intents_in:
            raise ExecutorError("intents is required and must be a non-empty list")

        try:
            intents = [
                SleeveIntent(
                    sleeve_id=str(i["sleeve_id"]), account_id=str(i["account_id"]),
                    instrument_id=str(i["instrument_id"]), symbol=i["symbol"], side=i["side"],
                    quantity=float(i["quantity"]),
                )
                for i in intents_in
            ]
            orders = net_intents(intents)
        except (KeyError, ValueError) as exc:
            raise ExecutorError(f"Invalid intent: {exc}")

        return {
            "net_orders": [{
                "account_id": o.account_id, "instrument_id": o.instrument_id, "symbol": o.symbol,
                "side": o.side, "quantity": o.quantity, "crossed_quantity": o.crossed_quantity,
                "gross_buy_quantity": o.gross_buy_quantity, "gross_sell_quantity": o.gross_sell_quantity,
                "sleeve_allocations": o.sleeve_allocations,
            } for o in orders],
            "message": (
                f"{len(orders)} net order(s) from {len(intents)} sleeve intent(s); "
                f"{sum(o.crossed_quantity for o in orders):,.0f} share(s) crossed internally."
            ),
        }
