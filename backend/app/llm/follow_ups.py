"""The suggestions that end an Astra reply: the next sentence this person would type.

They used to be three fixed strings ("Continue", "Show details", "Confirm action") that nothing could
answer. Each one here is a complete request that an existing tool answers, so it is only offered if
the caller's role holds that tool, and it follows from what this turn actually found: a household
the turn looked up, proposals it listed, a failed run it surfaced. Names and counts are taken from
the tool results of this turn, never from memory (CLAUDE.md rule 2).
"""
from __future__ import annotations

import re
from typing import Any, Callable

from app.aurea_core import wash_sale
from app.core.tools import tools_for_role
from app.models.enums import UserRole

MAX_SUGGESTIONS = 4

# (tool that answers it, the sentence)
Candidate = tuple[str, str]

WAITING: Candidate = ("read_recommendations", "What proposals are waiting for my decision?")
AGENTS: Candidate = ("read_agents", "Which agents can I run?")
RUNS: Candidate = ("read_agent_history", "Show me the most recent agent runs and whether any failed.")
COMPOSITES: Candidate = ("read_composites", "How are the composites performing?")
GOVERNANCE: Candidate = ("read_ai_governance_summary", "Summarise AI governance: what is overdue for review?")
BENEFICIARIES: Candidate = ("read_beneficiary_audit", "Which accounts are missing beneficiaries?")
SCAN: Candidate = ("run_agent", "Have the next-best-action agent scan the book for opportunities.")
MY_WEALTH: Candidate = ("read_my_wealth", "Am I on track?")
MY_RETIREMENT: Candidate = ("read_my_retirement", "Will I be okay in retirement?")
MY_GOALS: Candidate = ("read_my_goals", "How do my goals look side by side?")
MY_WORTH: Candidate = ("read_my_net_worth", "What do I own and owe?")
MY_IPS: Candidate = ("read_my_ips", "What does my investment policy say?")
MY_FEES: Candidate = ("read_my_fees", "What am I paying in fees?")


def _the(name: str) -> str:
    return f"the{name[3:]}" if name.lower().startswith("the ") else f"the {name}"


def _household(name: str) -> list[Candidate]:
    return [
        ("read_performance", f"How has {_the(name)} portfolio performed against its benchmark?"),
        ("check_household_wash_sale", f"Check {_the(name)} household for wash-sale conflicts."),
        ("explain_invoice", f"Why was {_the(name)} billed what it was?"),
    ]


def _wash_sale_name(text: str) -> str:
    return text.removeprefix("Check ").removesuffix(" household for wash-sale conflicts.")


def _for_india(candidate: Candidate) -> Candidate:
    """India has no wash-sale rule, so the sentence that follows a household there is its tax."""
    tool, text = candidate
    if tool != "check_household_wash_sale":
        return candidate
    return "read_tax_position", f"What is {_wash_sale_name(text)}'s tax position this tax year, taxpayer by taxpayer?"


def _taxed_in(result: dict[str, Any]) -> str | None:
    """Where this turn's household says it is taxed, if it says. Else the firm's market decides."""
    brain = result.get("brain") or {}
    household = brain.get("household") if isinstance(brain.get("household"), dict) else {}
    first = ((result.get("results") or [{}])[0] or {})
    return first.get("jurisdiction") or (household.get("values") or {}).get("jurisdiction")


def _not_taxed_in_us(candidate: Candidate) -> Candidate:
    """The wash-sale rule binds a household taxed in the US and nobody else, so nobody else is offered it."""
    tool, text = candidate
    if tool != "check_household_wash_sale":
        return candidate
    return "read_balance_sheet", f"What is {_wash_sale_name(text)}'s net worth, and what is it made of?"


def _name_of(result: dict[str, Any]) -> str | None:
    brain = result.get("brain") or {}
    household = brain.get("household") if isinstance(brain.get("household"), dict) else {}
    return (result.get("household_name") or household.get("name") or brain.get("name")
            or ((result.get("results") or [{}])[0] or {}).get("name") or None)


def _from_recommendations(inputs: dict, result: dict) -> list[Candidate]:
    recs = result.get("recommendations") or []
    out: list[Candidate] = []
    top = next((r for r in recs if r.get("can_decide") and r.get("status") == "proposed"), None)
    if top and len(recs) == 1:
        out.append(("decide_recommendation", f"Approve the proposal \"{top['title']}\"."))
    elif top:       # One press should not reach approving something picked off the top of a list.
        out.append(("read_recommendations", f"What does the proposal \"{top['title']}\" do, and why was it raised?"))
    if any(r.get("agent_key") == "drift_rebalancing" for r in recs):
        out.append(("read_recommendations", "Which of the open proposals move money on a client's book?"))
    return out + [RUNS]


def _from_agents(inputs: dict, result: dict) -> list[Candidate]:
    startable = {a["agent_key"] for a in result.get("agents") or [] if a.get("can_run")}
    return ([SCAN] if "next_best_action" in startable else []) + [RUNS, WAITING]


def _from_history(inputs: dict, result: dict) -> list[Candidate]:
    failed = (result.get("by_status") or {}).get("failed", 0)
    return ([("read_agent_history", "Show me the agent runs that failed.")] if failed and inputs.get("status") != "failed" else []) + [
        ("read_capacity", "How much capacity have the agents reclaimed, and what is still open?"), WAITING]


def _from_provenance(inputs: dict, result: dict) -> list[Candidate]:
    flags = (result.get("surveillance") or {}).get("open", 0)
    return ([RUNS] if flags else []) + [GOVERNANCE, ("read_compliance_program", "Show me the compliance program and any open conflicts.")]


def _from_onboarding(inputs: dict, result: dict) -> list[Candidate]:
    return [BENEFICIARIES, WAITING]


def _client_picture(tool_key: str) -> Callable[[dict, dict], list[Candidate]]:
    """One family's picture, a piece at a time: each piece leads to the pieces it is not."""
    def follow(inputs: dict, result: dict) -> list[Candidate]:
        name = result.get("household")
        if not name:
            return []
        pieces = [("read_protection", f"What happens to {_the(name)} if an earner dies or can't work?"),
                  ("read_client_reviews", f"When was {_the(name)} last reviewed, and when is the next review due?"),
                  ("read_financial_plan", f"How is {_the(name)} tracking for retirement?"),
                  ("read_recommendations", f"What proposals are open for {_the(name)}?"),
                  ("read_balance_sheet", f"What is {_the(name)}'s net worth, and what is it made of?")]
        return [p for p in pieces if p[0] != tool_key]
    return follow


def _plain(sentence: str) -> str:
    """A question as typed and as offered compare equal: case, markers and end punctuation aside."""
    return re.sub(r"\[[^\]]*\]", "", sentence).strip().rstrip("?.!").strip().lower()


def _from_search(inputs: dict, result: dict) -> list[Candidate]:
    near = result.get("did_you_mean") or []
    if near:
        return [("search_households", f"I meant {h['name']}.") for h in near]
    return _household(_name_of(result)) if _name_of(result) else []


# What each tool's result leads to. A tool not listed here leads to the role's general next steps.
FOLLOWS: dict[str, Callable[[dict, dict], list[Candidate]]] = {
    "read_household": lambda i, r: _household(_name_of(r)) if _name_of(r) else [],
    "search_households": _from_search,
    # A suggestion names the household as people do; with no name in the result it is not offered
    # rather than offered with an id nobody can read.
    "read_performance": lambda i, r: ([_household(_name_of(r))[1]] if _name_of(r) else []) + [COMPOSITES],
    "check_household_wash_sale": lambda i, r: [_household(_name_of(r))[0]] if _name_of(r) else [],
    "explain_invoice": lambda i, r: _household(_name_of(r))[:2] if _name_of(r) else [],
    "read_billing": lambda i, r: [("read_billing", "Which bills are held, and why?")] if not i.get("household_id") else [],
    "run_billing": lambda i, r: [("read_billing", "Which bills are held, and why?")],
    "read_fee_terms": lambda i, r: [("run_billing", "Prepare a billing run for the current period.")] if r.get("final_parts") else [],
    "change_fee_terms": lambda i, r: [("read_fee_terms", "Which fee term changes are waiting for a second person?")],
    "end_fee_terms": lambda i, r: [("read_fee_terms", "Which fee term changes are waiting for a second person?")],
    "decide_fee_terms": lambda i, r: [("read_fee_terms", "Which fees are to be billed again or repaid?")],
    "rebill_ended_fee": lambda i, r: [("read_fee_terms", "Which fee refunds are outstanding?")],
    "read_fee_review": lambda i, r: [] if r.get("review") else [("recalculate_fees", "Recalculate this year's fees.")],
    "recalculate_fees": lambda i, r: [("read_fee_review", "Which fee variances are still open?")],
    "decide_fee_variance": lambda i, r: [("read_fee_review", "Which fee variances are still open?")],
    "record_fee_reimbursement": lambda i, r: [("read_fee_review", "What is still to be reimbursed?")],
    "record_fee_convention": lambda i, r: [("recalculate_fees", "Recalculate this year's fees.")],
    "link_second_opinion_fee": lambda i, r: [("recalculate_fees", "Recalculate this year's fees.")],
    "record_audit_finding": lambda i, r: [("read_audit_findings", "Which findings are open?")],
    "record_finding_step": lambda i, r: [("read_audit_findings", "Which findings are open?")],
    "record_audit": lambda i, r: [("read_audit_findings", "What is on the audit register?")],
    "read_audit_binder": lambda i, r: [("freeze_audit_binder", "Freeze this binder."), ("read_audit_findings", "Which findings are open?")],
    "read_ai_register": lambda i, r: [("read_ai_governance_summary", "Show the AI governance summary.")],
    "record_data_notice": lambda i, r: [("read_consents", "Which households have a privacy notice on file?")],
    "read_data_requests": lambda i, r: [("read_consents", "Which households have a privacy notice on file?")],
    "record_data_request": lambda i, r: [("read_data_requests", "Show the data request register.")],
    "read_data_exports": lambda i, r: [("read_data_requests", "Which data requests are open?")],
    "read_access_log": lambda i, r: [("read_compliance_rules", "Show the agent controls, with the sign-in lockout line."),
                                     ("read_ai_register", "Show the AI register.")],
    "read_ledger_seal": lambda i, r: [("read_audit_binder", "Show the audit binder for this year.")],
    "read_advice_proof": lambda i, r: [("read_audit_binder", "Show the audit binder for this year."), ("read_licences", "What is waiting for client consent?")],
    "freeze_audit_binder": lambda i, r: [("read_audit_findings", "Which findings are open?")],
    "record_ad_placement": lambda i, r: [("read_ad_approvals", "Which live material needs action?")],
    "record_ad_approval_step": lambda i, r: [("read_ad_approvals", "Which approvals still stand?")],
    "record_compliance_training": lambda i, r: [("read_pmla_supervision", "Who has no AML training on file?")],
    "record_escalation_rehearsal": lambda i, r: [("read_pmla_supervision", "Where does AML supervision stand?")],
    "record_aml_test_plan": lambda i, r: [("read_pmla_supervision", "Where does AML supervision stand?")],
    "read_balance_sheet": _client_picture("read_balance_sheet"),
    "read_protection": _client_picture("read_protection"),
    "read_client_reviews": _client_picture("read_client_reviews"),
    "read_financial_plan": _client_picture("read_financial_plan"),
    "read_recommendations": _from_recommendations,
    "read_agents": _from_agents,
    "read_agent_history": _from_history,
    "read_capacity": lambda i, r: [RUNS, WAITING],
    "read_analytics": lambda i, r: [COMPOSITES, ("read_firm_definition_check", "Does the firm definition check come back clean?"), WAITING],
    "read_onboarding_cases": _from_onboarding,
    "read_provenance": _from_provenance,
    "read_composites": lambda i, r: [("read_firm_definition_check", "Does the firm definition check come back clean?")],
    "read_compliance_program": lambda i, r: [GOVERNANCE, WAITING],
    "read_ai_governance_summary": lambda i, r: [("read_compliance_program", "Show me the compliance program and any open conflicts."), RUNS],
    "read_beneficiary_audit": lambda i, r: [WAITING],
    "read_transaction_register": lambda i, r: [("read_trades", "Show me the trades and any settlement breaks."), ("read_sip_failures", "Which SIP instalments or debits have failed?")],
    "read_statement_files": lambda i, r: [("read_reconciliation", "What reconciliation breaks are open?"), ("read_trades", "Show me the trades and any settlement breaks.")],
    "read_market_holidays": lambda i, r: [("read_trades", "Show me the trades and when they settle."), ("read_mf_orders", "Which day's NAV would a fund order get if sent now?")],
    "read_regulatory_changes": lambda i, r: [("read_governance", "Show counsel's review of each law figure."),
                                             ("read_compliance_program", "Show me the compliance program and any open conflicts.")],
    "read_communications": lambda i, r: [("read_advice_file", "Show me the advice file."),
                                         ("read_compliance_program", "Show me the compliance program and any open conflicts.")],
    "read_distributor_numbers": lambda i, r: [("read_distribution_separation", "Is advice kept apart from distribution?"),
                                              ("read_adviser_certifications", "Which adviser certificates are due?")],
    "read_associations": lambda i, r: [("read_compliance_program", "Show me the conflicts inventory."),
                                       ("read_ad_approvals", "Which advertisements are waiting for approval?")],
    "read_surveillance_cases": lambda i, r: [("read_surveillance_scenarios", "What values do the surveillance scenarios run on?"),
                                             ("read_provenance", "Show me the open conduct-surveillance flags.")],
    "read_surveillance_scenarios": lambda i, r: [("read_surveillance_cases", "Show me the surveillance cases and how many were substantiated.")],
    "read_incidents": lambda i, r: [("read_errors", "What errors are on the register?"), ("read_governance", "Which governance policies are due for review?")],
    "read_errors": lambda i, r: [("read_reconciliation", "What reconciliation breaks are open?"), ("read_trades", "Show me the trades and any settlement breaks.")],
    "read_break_queue": lambda i, r: [("read_recon_certificate", "Show me the latest reconciliation certificate."), ("read_errors", "What errors are on the register?")],
    "read_recon_certificate": lambda i, r: [("read_break_queue", "Which breaks need a documented status, and who owns them?"), ("read_billing", "Which bills are held, and why?")],
    "read_tax_position": lambda i, r: [("read_licences", "Which proposals are waiting for a client's consent?"), WAITING],
    "read_licences": lambda i, r: [("read_capacity_register", "Which mandates have no capacity on record?"), WAITING],
    "read_capacity_register": lambda i, r: [("read_licences", "Which proposals are waiting for a client's consent?"), WAITING],
    # A client's own questions, one leading to the next.
    "read_my_wealth": lambda i, r: [MY_RETIREMENT, MY_WORTH, MY_IPS],
    "read_my_retirement": lambda i, r: [MY_GOALS, MY_WEALTH],
    "read_my_goals": lambda i, r: [MY_RETIREMENT, MY_WEALTH],
    "read_my_net_worth": lambda i, r: [MY_IPS, MY_FEES],
    "read_my_ips": lambda i, r: [MY_WORTH, MY_FEES],
    "read_my_fees": lambda i, r: [MY_WEALTH],
    "read_my_report": lambda i, r: [MY_WEALTH, MY_GOALS],
    "read_my_kyc_status": lambda i, r: [MY_WEALTH],
    "read_my_onboarding_status": lambda i, r: [MY_WEALTH],
    "read_scheme": lambda i, r: [("read_product_shelf", "Show me the product shelf.")],
    "read_scheme_screen": lambda i, r: ([("read_scheme", f"What do the documents of {r['symbol']} state?")] if r.get("symbol")
                                        else [("read_product_shelf", "Show me the product shelf.")]),
    "read_pms_tax_drag": lambda i, r: [("read_pms_ledger", "Show the PMS unit-value ledger."), ("read_pms_report", "Show the PMS quarter report.")],
    "read_category_checks": lambda i, r: [("read_scheme_screen", "Show the scheme screen for a scheme."), ("read_anchor_map", "Show the construction anchor map.")],
    "read_research_file": lambda i, r: ([("read_scheme_screen", f"Show the scheme screen for {r['symbol']}."),
                                          ("read_exit_protocol", f"Who holds {r['symbol']}?")] if r.get("symbol")
                                         else [("read_exit_protocol", "Which products are being exited, and who holds them?")]),
    "read_exit_protocol": lambda i, r: ([("read_research_file", f"What does the research file say about {r['symbol']}?")] if r.get("symbol")
                                         else [("read_research_file", "Which watch triggers are waiting?")]),
    # India's PMS and AIF diligence and the AIF illiquidity budget (B-447).
    "read_manager_diligence": lambda i, r: [("read_liquidity_budget", "Which households are over their AIF illiquidity budget?"),
                                            ("read_product_shelf", "Show me the product shelf.")],
    "read_liquidity_budget": lambda i, r: ([("read_program_selection", f"Show the program selection on file for {_the(r['household'])}."),
                                            ("read_manager_diligence", "What is on file about the funds' memorandum terms?")]
                                           if r.get("household") else
                                           [("read_manager_diligence", "Show the PMS and AIF manager diligence on file.")]),
    "read_asset_mix": _client_picture("read_asset_mix"),
    "read_household_policy": _client_picture("read_household_policy"),
    "read_construction_scoreboard": lambda i, r: [("read_gain_budget", "Who is over or nearest their gain budget?"),
                                                 ("read_program_selection", "Which households need a program-selection refresh?")],
    "record_plan_exception": lambda i, r: [("read_construction_scoreboard", "How is our book doing on portfolio construction?")],
    # India's operations scoreboard (B-481).
    "read_quarter_close": lambda i, r: [("read_report_release", "Show me the release checks and deliveries not proven."),
                                        ("read_fee_review", "Show me the yearly fee recalculation.")],
    "read_operations_scoreboard": lambda i, r: [("read_transaction_register", "Show me the transaction register and its rejects."),
                                                ("read_sip_failures", "Which SIP instalments or debits have failed?"),
                                                ("read_break_queue", "Which breaks need a documented status, and who owns them?")],
    "read_compliance_scoreboard": lambda i, r: [("read_audit_findings", "Which findings are open?"),
                                                ("read_regulatory_changes", "Which regulatory changes are unread?"),
                                                ("read_ad_approvals", "Which live material needs action?")],
    # India's construction anchor map (B-450).
    "read_anchor_map": lambda i, r: [("read_governance", "Show counsel's review of each law figure."),
                                     ("read_rate_card", "Which figures are on the February rate card?")],
    # India's cost comparison by program (B-441).
    "compare_program_costs": lambda i, r: ([("read_program_selection", f"Show the program selection on file for {_the(r['household'])}.")]
                                           if r.get("household") else []),
    "record_program_quote": lambda i, r: [("read_program_selection", "Which households need a program-selection refresh?")],
    # India's wrapper comparison (B-534).
    "read_wrapper_comparison": lambda i, r: ([("compare_program_costs", f"Compare the yearly cost of each program for {_the(r['household'])}.")]
                                              if r.get("household") else []),
    "record_wrapper_comparison": lambda i, r: [("read_program_selection", f"Show the program selection on file for {_the(r['household'])}.")]
                                               if r.get("household") else [],
    # India's unbundling comparison (B-539).
    "read_unbundling_comparison": lambda i, r: ([("read_sips", f"Show the SIPs running for {_the(r['household'])}.")] if r.get("household") else []),
    "record_unbundling_comparison": lambda i, r: ([("read_policy_values", f"Show the policy values on file for {_the(r['household'])}.")]
                                                  if r.get("household") else []),
    "read_model": lambda i, r: [("read_assumption_set", "Show me the planning assumptions and their vintage.")],
    # Model-change campaigns (B-437).
    "read_model_campaign": lambda i, r: ([("read_construction_scoreboard", "Show the consent-to-execution measure.")]
                                         if r.get("campaigns") else
                                         [("read_model", f"Show the {r['model']} model and its versions.")] if r.get("model") else []),
    "open_model_campaign": lambda i, r: ([("read_model_campaign", f"Who has not finished the {r['model']} campaign?")]
                                         if r.get("model") else []),
    # A campaign's impact and its close (B-480).
    "preview_campaign_impact": lambda i, r: ([("read_gain_budget", "Who is over or nearest their gain budget?"),
                                              ("read_model", f"Show the {r['model']} model and its versions.")]
                                             if r.get("model") else []),
    "close_model_campaign": lambda i, r: [("read_construction_scoreboard", "Show the consent-to-execution measure.")],
    "move_mandate_model": lambda i, r: ([("read_model", f"Who follows the {r['name']} model now?")] if r.get("name") else []),
    # Consent requests (B-479).
    "read_consent_requests": lambda i, r: [("read_tasks", "What follow-ups are open?")],
    "send_consent_request": lambda i, r: [("read_consent_requests", "Which consent requests are still unanswered?")],
    # India's transition glidepath (B-436).
    "draft_transition_plan": lambda i, r: ([("read_gain_budget", f"How does each of {r['household']}'s taxpayers stand against the gain budget?"),
                                            ("read_consolidation", f"Which of {r['household']}'s holdings held elsewhere are still to classify?")]
                                           if r.get("household") else []),
    "read_transition_plan": lambda i, r: ([("draft_transition_plan", f"Draft {r['household']}'s transition plan as it stands today.")]
                                          if r.get("household") else []),
    # India's trading frictions (B-434).
    "read_sale_frictions": lambda i, r: [("read_gain_budget", "Who is over or nearest their gain budget?"), WAITING],
    "set_load_hold": lambda i, r: ([("read_sale_frictions", f"What would selling the {r['mandate_name']} holdings cost today, besides tax?")]
                                   if r.get("mandate_name") else []),
    # India's new money first (B-435).
    "read_new_money": lambda i, r: ([("read_sale_frictions", f"What would selling the {r['mandate_name']} holdings cost today, besides tax?")]
                                    if r.get("mandate_name") else []),
    "set_new_money_months": lambda i, r: ([("read_new_money", f"What would new money close of the drift on {r['mandate_name']}?")]
                                          if r.get("mandate_name") else []),
    # Systematic transfers from a liquid fund (B-439).
    "read_stps": lambda i, r: [("read_sips", "Which SIPs are running, and was any instalment missed?"),
                               ("read_gain_budget", "Who is over or nearest their gain budget?")],
    "record_stp": lambda i, r: [("read_stps", "Which STPs are running, and was any transfer missed?")],
    "end_stp": lambda i, r: [("read_stps", "Which STPs are running, and was any transfer missed?")],
    # Values overlays (B-442).
    "read_overlay": lambda i, r: ([("read_ips_monitoring", f"How does {r['mandate']} read against its IPS?")] if r.get("view") == "mandate"
                                  else [("read_product_shelf", "Show me the product shelf.")] if r.get("view") == "product" else []),
    "record_instrument_screen": lambda i, r: [("read_overlay", "Which mandates require a screen, and where do providers disagree?")],
    # The measured tracking difference of a restriction (B-443).
    "read_restriction_cost": lambda i, r: ([("read_overlay", f"Show the values overlay for {r['mandates'][0]['mandate']}.")]
                                           if r.get("mandates") else []),
    "record_overlay_terms": lambda i, r: ([("read_ips_monitoring", f"How does {r['mandate']} read against its IPS now?")]
                                          if r.get("mandate") else []),
}


def derive(role: UserRole | str, used: list[dict[str, Any]], *, india: bool = False, firm_jurisdiction: str | None = None,
           asked: list[str] | None = None) -> list[str]:
    """Up to four sentences, each answerable by a tool `role` holds, shaped by the tools this turn
    used (most recent first) and finished with the role's general next steps. `asked` is what the
    person has already asked in this conversation, which is never offered back to them."""
    held = tools_for_role(UserRole(role))
    if not held:
        return []
    taxed_in = next((j for j in (_taxed_in(c.get("result") or {}) for c in reversed(used)) if j), firm_jurisdiction)
    candidates: list[Candidate] = []
    for call in reversed(used):
        follow = FOLLOWS.get(call["tool_key"])
        if follow is None:
            continue
        try:
            candidates += follow(call.get("inputs") or {}, call.get("result") or {})
        except (KeyError, TypeError, IndexError):
            continue        # a result of an unexpected shape suggests nothing rather than something wrong
    candidates += [WAITING, AGENTS]
    if india:
        candidates = [_for_india(c) for c in candidates]
    elif not wash_sale.applies(taxed_in):
        candidates = [_not_taxed_in_us(c) for c in candidates]

    # Do not offer what the turn has just done.
    seen: set[str] = set()
    if any(c["tool_key"] == "read_agents" for c in used):
        seen.add(AGENTS[1])
    if any(c["tool_key"] == "read_recommendations" for c in used):
        seen.add(WAITING[1])
    said = {_plain(s) for s in asked or []}
    out: list[str] = []
    for tool_key, sentence in candidates:
        if tool_key in held and sentence not in seen and _plain(sentence) not in said:
            seen.add(sentence)
            out.append(sentence)
        if len(out) == MAX_SUGGESTIONS:
            break
    return out
