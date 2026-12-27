// The views that open in the workspace's work pane, beside the conversation, instead of as a
// page of their own. The pane's state is the `?view=<route>` query on /workspace and
// /workspace/[id], so an open view is linkable and survives a reload. Only a route that matches
// an entry here opens in the pane; anything else navigates to its classic page as it always has.
// The classic URLs keep working on their own, unchanged.
//
// Adding a view: refactor its page into a view component both the route and the pane import
// (components/views), add it here, and render it in app/workspace/components/WorkPane.tsx.
import { viewsForRole } from "./nav";

export type PaneViewKey =
  | "cockpit" | "recommendations" | "clients" | "client" | "billing" | "valuations" | "onboarding" | "onboarding_case"
  | "meetings" | "meeting" | "tasks" | "reports" | "report" | "messages" | "message_thread" | "ips"
  | "reviews" | "protection" | "risk_profiles" | "reconciliation" | "net_worth" | "exits" | "products" | "equity_comp" | "plan" | "client_file" | "advice_file" | "plans" | "cash" | "trades" | "tax_documents" | "aml" | "consents" | "document_matrix" | "transfers" | "monitoring" | "money_in" | "account_features" | "onboarding_scoreboard" | "repapering" | "onboarding_queues" | "kyc_registry"
  | "consolidation" | "construction" | "anchor_map"
  | "analytics" | "capacity" | "agent_history" | "provenance" | "composites" | "prices" | "beneficiary_audit" | "licences" | "nz_licence"
  | "models" | "errors" | "incidents" | "audits" | "audit_binder" | "pmla_supervision" | "regulatory_changes" | "associations" | "surveillance" | "communications" | "operations" | "compliance_scoreboard" | "quarter_close"
  | "corporate_actions" | "pipeline" | "tax" | "estate" | "family" | "behavioural" | "regulatory_countdown" | "workforce"
  | "skills" | "ai_register" | "access_log" | "data_exports" | "book_integration" | "book_batch" | "rulebook"
  | "canvas" | "canvas_retirement" | "canvas_goals" | "canvas_next_gen" | "canvas_questionnaire"
  | "admin" | "connectors";

interface PaneViewDef {
  key: PaneViewKey;
  /** Matches the route's path (no query). */
  pattern: RegExp;
  /** The lib/nav.ts view whose roles decide who may open it. */
  base: string;
  /** What the pane header calls it until the view names itself (a client's name, say). */
  label: string;
}

export const PANE_VIEWS: PaneViewDef[] = [
  { key: "cockpit", pattern: /^\/studio\/?$/, base: "/studio", label: "Cockpit" },
  { key: "recommendations", pattern: /^\/studio\/review\/?$/, base: "/studio/review", label: "Recommendations" },
  { key: "clients", pattern: /^\/studio\/clients\/?$/, base: "/studio/clients", label: "Clients" },
  { key: "client", pattern: /^\/studio\/clients\/([0-9a-fA-F-]{8,})\/?$/, base: "/studio/clients", label: "Client" },
  { key: "billing", pattern: /^\/studio\/billing\/?$/, base: "/studio/billing", label: "Billing" },
  { key: "valuations", pattern: /^\/studio\/valuations\/?$/, base: "/studio/valuations", label: "Valuations" },
  { key: "onboarding", pattern: /^\/studio\/onboarding\/?$/, base: "/studio/onboarding", label: "Onboarding" },
  { key: "onboarding_case", pattern: /^\/studio\/onboarding\/([0-9a-fA-F-]{8,})\/?$/, base: "/studio/onboarding", label: "Onboarding case" },
  { key: "meetings", pattern: /^\/studio\/meetings\/?$/, base: "/studio/meetings", label: "Meetings" },
  { key: "meeting", pattern: /^\/studio\/meetings\/([0-9a-fA-F-]{8,})\/?$/, base: "/studio/meetings", label: "Meeting" },
  { key: "tasks", pattern: /^\/studio\/tasks\/?$/, base: "/studio/tasks", label: "Tasks" },
  { key: "reports", pattern: /^\/studio\/reports\/?$/, base: "/studio/reports", label: "Reports" },
  { key: "report", pattern: /^\/studio\/reports\/([0-9a-fA-F-]{8,})\/?$/, base: "/studio/reports", label: "Report" },
  { key: "messages", pattern: /^\/studio\/messages\/?$/, base: "/studio/messages", label: "Messages" },
  { key: "message_thread", pattern: /^\/studio\/messages\/([0-9a-fA-F-]{8,})\/?$/, base: "/studio/messages", label: "Messages" },
  { key: "ips", pattern: /^\/studio\/ips\/?$/, base: "/studio/ips", label: "IPS monitoring" },
  { key: "reviews", pattern: /^\/studio\/reviews\/?$/, base: "/studio/reviews", label: "Client reviews" },
  { key: "protection", pattern: /^\/studio\/protection\/?$/, base: "/studio/protection", label: "Protection" },
  { key: "risk_profiles", pattern: /^\/studio\/risk-profiles\/?$/, base: "/studio/risk-profiles", label: "Risk profiles" },
  { key: "reconciliation", pattern: /^\/studio\/reconciliation\/?$/, base: "/studio/reconciliation", label: "Reconciliation" },
  { key: "errors", pattern: /^\/studio\/errors\/?$/, base: "/studio/errors", label: "Error register" },
  { key: "regulatory_changes", pattern: /^\/studio\/regulatory-changes\/?$/, base: "/studio/regulatory-changes", label: "Regulatory changes" },
  { key: "associations", pattern: /^\/studio\/associations\/?$/, base: "/studio/associations", label: "Associations and referrals" },
  { key: "surveillance", pattern: /^\/studio\/surveillance\/?$/, base: "/studio/surveillance", label: "Surveillance cases" },
  { key: "communications", pattern: /^\/studio\/communications\/?$/, base: "/studio/communications", label: "Communications record" },
  { key: "incidents", pattern: /^\/studio\/incidents\/?$/, base: "/studio/incidents", label: "Incidents" },
  { key: "audits", pattern: /^\/studio\/audits\/?$/, base: "/studio/audits", label: "Audits and findings" },
  { key: "audit_binder", pattern: /^\/studio\/audit-binder\/?$/, base: "/studio/audit-binder", label: "Audit binder" },
  { key: "pmla_supervision", pattern: /^\/studio\/pmla-supervision\/?$/, base: "/studio/pmla-supervision", label: "AML supervision" },
  { key: "net_worth", pattern: /^\/studio\/net-worth\/?$/, base: "/studio/net-worth", label: "Net worth" },
  { key: "exits", pattern: /^\/studio\/exits\/?$/, base: "/studio/exits", label: "Departures and estates" },
  { key: "products", pattern: /^\/studio\/products\/?$/, base: "/studio/products", label: "Product shelf" },
  { key: "equity_comp", pattern: /^\/studio\/equity-comp\/?$/, base: "/studio/equity-comp", label: "Equity compensation" },
  { key: "plan", pattern: /^\/studio\/plan\/?$/, base: "/studio/plan", label: "Financial plan" },
  { key: "client_file", pattern: /^\/studio\/client-file\/?$/, base: "/studio/client-file", label: "Client file" },
  { key: "advice_file", pattern: /^\/studio\/advice-file\/?$/, base: "/studio/advice-file", label: "Advice file" },
  { key: "plans", pattern: /^\/studio\/plans\/?$/, base: "/studio/plans", label: "Plans of record" },
  { key: "cash", pattern: /^\/studio\/cash\/?$/, base: "/studio/cash", label: "Cash movements" },
  { key: "trades", pattern: /^\/studio\/trades\/?$/, base: "/studio/trades", label: "Trades" },
  { key: "tax_documents", pattern: /^\/studio\/tax-documents\/?$/, base: "/studio/tax-documents", label: "Tax documents" },
  { key: "aml", pattern: /^\/studio\/aml\/?$/, base: "/studio/aml", label: "AML reviews" },
  { key: "consents", pattern: /^\/studio\/consents\/?$/, base: "/studio/consents", label: "Consents" },
  { key: "document_matrix", pattern: /^\/studio\/document-matrix\/?$/, base: "/studio/document-matrix", label: "Document matrix" },
  { key: "transfers", pattern: /^\/studio\/transfers\/?$/, base: "/studio/transfers", label: "Transfers in" },
  { key: "monitoring", pattern: /^\/studio\/monitoring\/?$/, base: "/studio/monitoring", label: "Transaction monitoring" },
  { key: "money_in", pattern: /^\/studio\/money-in\/?$/, base: "/studio/money-in", label: "Money in" },
  { key: "account_features", pattern: /^\/studio\/account-features\/?$/, base: "/studio/account-features", label: "Account features and holds" },
  { key: "onboarding_scoreboard", pattern: /^\/studio\/onboarding-scoreboard\/?$/, base: "/studio/onboarding-scoreboard", label: "Onboarding scoreboard" },
  { key: "repapering", pattern: /^\/studio\/repapering\/?$/, base: "/studio/repapering", label: "Repapering" },
  { key: "onboarding_queues", pattern: /^\/studio\/onboarding-queues\/?$/, base: "/studio/onboarding-queues", label: "Onboarding queues" },
  { key: "analytics", pattern: /^\/studio\/analytics\/?$/, base: "/studio/analytics", label: "Analytics" },
  { key: "construction", pattern: /^\/studio\/construction\/?$/, base: "/studio/construction", label: "Construction scoreboard" },
  { key: "quarter_close", pattern: /^\/studio\/quarter-close\/?$/, base: "/studio/quarter-close", label: "Quarter close" },
  { key: "operations", pattern: /^\/studio\/operations\/?$/, base: "/studio/operations", label: "Operations scoreboard" },
  { key: "compliance_scoreboard", pattern: /^\/studio\/compliance-scoreboard\/?$/, base: "/studio/compliance-scoreboard", label: "Compliance scoreboard" },
  { key: "anchor_map", pattern: /^\/studio\/anchor-map\/?$/, base: "/studio/anchor-map", label: "Anchor map" },
  { key: "models", pattern: /^\/studio\/models\/?$/, base: "/studio/models", label: "Models" },
  { key: "capacity", pattern: /^\/studio\/capacity\/?$/, base: "/studio/capacity", label: "Capacity & outcomes" },
  { key: "agent_history", pattern: /^\/studio\/agent-history\/?$/, base: "/studio/agent-history", label: "Agent history" },
  { key: "provenance", pattern: /^\/provenance\/?$/, base: "/provenance", label: "Provenance" },
  { key: "composites", pattern: /^\/studio\/composites\/?$/, base: "/studio/composites", label: "Composites" },
  { key: "prices", pattern: /^\/studio\/prices\/?$/, base: "/studio/prices", label: "Prices" },
  { key: "beneficiary_audit", pattern: /^\/studio\/beneficiary-audit\/?$/, base: "/studio/beneficiary-audit", label: "Beneficiary audit" },
  { key: "licences", pattern: /^\/studio\/licences\/?$/, base: "/studio/licences", label: "Licences" },
  { key: "nz_licence", pattern: /^\/studio\/nz-licence\/?$/, base: "/studio/nz-licence", label: "Licences & FMA" },
  { key: "consolidation", pattern: /^\/studio\/consolidation\/?$/, base: "/studio/consolidation", label: "Consolidation" },
  { key: "kyc_registry", pattern: /^\/studio\/kyc-registry\/?$/, base: "/studio/kyc-registry", label: "KYC registry" },
  { key: "corporate_actions", pattern: /^\/studio\/corporate-actions\/?$/, base: "/studio/corporate-actions", label: "Corporate actions" },
  { key: "pipeline", pattern: /^\/studio\/pipeline\/?$/, base: "/studio/pipeline", label: "Growth pipeline" },
  { key: "tax", pattern: /^\/studio\/tax\/?$/, base: "/studio/tax", label: "Tax intelligence" },
  { key: "estate", pattern: /^\/studio\/estate\/?$/, base: "/studio/estate", label: "Estate & succession" },
  { key: "family", pattern: /^\/studio\/family\/?$/, base: "/studio/family", label: "Family aggregate" },
  { key: "behavioural", pattern: /^\/studio\/behavioural\/?$/, base: "/studio/behavioural", label: "Behavioural finance" },
  { key: "regulatory_countdown", pattern: /^\/studio\/regulatory-countdown\/?$/, base: "/studio/regulatory-countdown", label: "Regulatory countdown" },
  { key: "workforce", pattern: /^\/studio\/workforce\/?$/, base: "/studio/workforce", label: "Workforce" },
  { key: "skills", pattern: /^\/studio\/skills\/?$/, base: "/studio/skills", label: "Skills" },
  { key: "ai_register", pattern: /^\/studio\/ai-register\/?$/, base: "/studio/ai-register", label: "AI register" },
  { key: "access_log", pattern: /^\/studio\/access-log\/?$/, base: "/studio/access-log", label: "Security and access log" },
  { key: "data_exports", pattern: /^\/studio\/data-exports\/?$/, base: "/studio/data-exports", label: "Data exports" },
  { key: "rulebook", pattern: /^\/admin\/regulatory\/?$/, base: "/admin/regulatory", label: "Rulebook" },
  // The platform's settings: the Admin page, one tab at a time through `?tab=`, and the connectors catalogue (B-96).
  { key: "admin", pattern: /^\/admin\/?$/, base: "/admin", label: "Firm & agents" },
  { key: "connectors", pattern: /^\/admin\/connectors\/?$/, base: "/admin/connectors", label: "Connectors" },
  { key: "book_integration", pattern: /^\/studio\/book-integration\/?$/, base: "/studio/book-integration", label: "Book integration" },
  { key: "book_batch", pattern: /^\/studio\/book-integration\/([0-9a-fA-F-]{8,})\/?$/, base: "/studio/book-integration", label: "Acquired book" },
  // What a client sees, as they see it: their pages, which staff open beside the conversation.
  { key: "canvas", pattern: /^\/canvas\/?$/, base: "/canvas", label: "Client portal" },
  { key: "canvas_retirement", pattern: /^\/canvas\/retirement\/?$/, base: "/canvas/retirement", label: "Client view — Retirement" },
  { key: "canvas_goals", pattern: /^\/canvas\/goals\/?$/, base: "/canvas/goals", label: "Client view — Goals" },
  { key: "canvas_next_gen", pattern: /^\/canvas\/next-gen\/?$/, base: "/canvas/next-gen", label: "Client view — Next-gen" },
  { key: "canvas_questionnaire", pattern: /^\/canvas\/questionnaire\/?$/, base: "/canvas/questionnaire", label: "Client view — Questionnaire" },
];

/** A client has no sidebar of staff views; their own pages are these, named as their sidebar names them,
 * and a card about them opens one. */
const CLIENT_PAGES: Record<string, string> = {
  "/canvas": "My wealth", "/canvas/retirement": "My retirement", "/canvas/goals": "My goals",
  "/canvas/next-gen": "My journey", "/canvas/questionnaire": "My questionnaire",
};

/** The list a single-item view sits under, so one opened straight from the conversation still has
 * its list behind it in the pane's breadcrumbs. */
export const PANE_PARENT: Partial<Record<PaneViewKey, string>> = {
  client: "/studio/clients",
  onboarding_case: "/studio/onboarding",
  meeting: "/studio/meetings",
  report: "/studio/reports",
  message_thread: "/studio/messages",
  book_batch: "/studio/book-integration",
};

export interface PaneMatch {
  key: PaneViewKey;
  /** The route as given, path and query - what `?view=` carries and "Open as page" links to. */
  route: string;
  base: string;
  label: string;
  /** The entity the view is about, if any: a household or onboarding case id. */
  id?: string;
  /** Query parameters the view reads (Recommendations: `rec`, the proposal to bring to the top;
   * Billing: `invoice`, the bill to open; a view of every client: `household`, the one to show). */
  query: Record<string, string>;
}

/** The pane view `route` opens, or null when it is not a pane view - or, given a role, when that
 * role's sidebar does not show the page it stands for. */
export function matchPaneView(route: string | null | undefined, role?: string | null): PaneMatch | null {
  if (!route || !route.startsWith("/")) return null;
  const [path, search = ""] = route.split("?", 2);
  for (const def of PANE_VIEWS) {
    const m = def.pattern.exec(path);
    if (!m) continue;
    if (role && !(role === "client" ? def.base in CLIENT_PAGES : viewsForRole(role).some((v) => v.href === def.base))) return null;
    const query: Record<string, string> = {};
    new URLSearchParams(search).forEach((v, k) => {
      query[k] = v;
    });
    const label = (role === "client" && CLIENT_PAGES[def.base]) || def.label;
    return { key: def.key, route, base: def.base, label, id: m[1], query };
  }
  return null;
}

/** `?view=` for a route, kept readable: slashes stay slashes, the rest is encoded. */
export function viewQuery(route: string): string {
  return `view=${encodeURIComponent(route).replace(/%2F/gi, "/")}`;
}

/** A workspace path with the pane showing `route` (or closed, for null). */
export function withView(pathname: string, route: string | null): string {
  return route ? `${pathname}?${viewQuery(route)}` : pathname;
}

/** The Admin page's tab for each section an admin tool reads or changes. */
const ADMIN_TAB: Record<string, string> = {
  firm: "firm", branding: "branding", users: "users", agents: "agents", schedules: "schedules", segments: "segments",
  mandate_types: "mandates", mandates: "mandates", notifications: "notifications", research: "research",
  model_portfolios: "model-portfolios", connectors: "connectors", cmas: "models", model_routing: "models",
  assignments: "assignments", audit: "audit", usage: "usage",
};

// New Zealand runs these registers' own tools on its own clocks (B-735 to B-737, B-795); its results carry market "NZ".
const NZ_REGISTER_TOOLS = new Set([
  "read_complaints", "record_complaint", "record_complaint_step", "read_compliance_calendar", "record_compliance_filing",
  "read_incidents", "record_incident", "record_incident_step", "read_data_requests", "record_data_request",
  "read_outsourcing", "record_outsourcing", "record_nz_registration",
]);

/** The pane view a tool result can be opened in, if any - for the "Open" affordance on a card.
 * Ids come from the result itself, never from the model's prose. */
export function paneRouteForArtifact(toolKey: string, result: Record<string, any> | null | undefined): string | null {
  const r = result || {};
  // A result about one client opens the view on that client, not on everyone.
  const onClient = (route: string) => (typeof r.household_id === "string" ? `${route}?household=${r.household_id}` : route);
  // New Zealand's registers (B-735 to B-737, B-795) sit on the Licences & FMA page; the result says which market read it.
  if (r.market === "NZ" && NZ_REGISTER_TOOLS.has(toolKey)) return "/studio/nz-licence";
  switch (toolKey) {
    case "open_view":
      return typeof r.view === "string" ? r.view : null;
    case "read_recommendations": {
      const recs = Array.isArray(r.recommendations) ? r.recommendations : [];
      return recs.length === 1 && recs[0]?.id ? `/studio/review?rec=${recs[0].id}` : "/studio/review";
    }
    case "read_agents":
      return "/studio/workforce";
    case "read_tax_book":
      return "/studio/tax";
    // Model portfolios as products (B-431): the Models page, on the one model where the result is one.
    // Model-change campaigns (B-437): the Campaigns tab of the Models page, on the one campaign where the result is one.
    case "read_model_campaign":
    case "open_model_campaign":
    case "close_model_campaign":
      return typeof r.campaign_id === "string" ? `/studio/models?tab=campaigns&campaign=${encodeURIComponent(r.campaign_id)}` : "/studio/models?tab=campaigns";
    // What a campaign would do before it opens (B-480): the same tab, on that model's preview.
    case "preview_campaign_impact":
      return typeof r.model_id === "string"
        ? `/studio/models?tab=campaigns&preview=${encodeURIComponent(r.model_id)}${r.minimum_trade ? `&minimum=${encodeURIComponent(String(r.minimum_trade))}` : ""}`
        : "/studio/models?tab=campaigns";
    case "move_mandate_model":
    case "read_model":
    case "propose_model_version":
    case "decide_model_version":
    case "record_model_review":
    case "retire_model":
      return typeof r.model_id === "string" ? `/studio/models?model=${encodeURIComponent(r.model_id)}` : "/studio/models";
    case "read_tax_returns":
    case "record_tax_return":
    case "record_nz_tax_inputs":
    case "read_roth_window":
    case "read_after_tax":
    case "read_giving":
    case "read_plan_triggers":
    case "read_employer_benefits":
    case "run_guardrail_spending":
    case "read_survivor_readiness":
    case "record_employer_benefit":
    case "end_employer_benefit":
    case "set_plan_tier":
    // The annual gain budget per taxpayer (B-433): a section of the Tax page.
    case "read_gain_budget":
    case "record_gain_budget":
    case "read_tax_position":
    case "read_india_tax_records":
    case "record_tax_loss":
    case "record_tax_inputs":
    case "record_grandfather_value":
    // India's tax planning (B-396): sections of the Tax page.
    case "read_after_tax_comparison":
    case "record_stated_return":
    case "read_tax_reviews":
    case "record_tax_review":
    case "raise_harvest_tasks":
    case "check_household_wash_sale":
      return onClient("/studio/tax");
    case "read_estate":
      return onClient("/studio/estate");
    case "read_family":
      return onClient("/studio/family");
    case "read_behavioural":
      return onClient("/studio/behavioural");
    case "read_regulatory_countdown":
      return onClient("/studio/regulatory-countdown");
    case "read_skills":
    case "create_skill":
    case "update_skill":
    case "delete_skill":
    case "clone_skill":
      return "/studio/skills";
    case "run_skill":
      return "/studio/review";
    case "read_client_canvas":
      return onClient("/canvas");
    case "record_questionnaire":
      return onClient("/studio/risk-profiles");
    // A client's own results open their own pages, which read their household whatever the link says.
    case "read_my_wealth":
    case "read_my_net_worth":
    case "read_my_decisions":
    case "read_my_file_access":
    case "read_my_privacy":
    case "read_my_ips":
    case "read_my_securities_loans":
    case "read_my_fees":
    case "read_my_report":
    case "read_my_kyc_status":
    case "read_my_onboarding_status":
      return "/canvas";
    case "read_my_retirement":
      return "/canvas/retirement";
    case "read_my_goals":
      return "/canvas/goals";
    case "read_admin_settings":
      return typeof r.section === "string" ? `/admin?tab=${ADMIN_TAB[r.section] ?? "firm"}` : "/admin";
    case "update_firm_profile":
    case "set_agent_switches":
    case "invite_user":
    case "change_user":
    case "save_segment":
    case "save_mandate_type":
    case "set_mandate_suitability":
    case "set_notification":
    case "add_research":
    case "research_action":
    case "save_model_portfolio":
    case "set_model_targets":
    case "delete_model_portfolio":
    case "add_connector":
    case "set_connector":
    case "sync_connector":
    case "set_cmas":
    case "set_model_routing":
    case "read_kyc_review_period":
    case "set_kyc_review":
      return typeof r.section === "string" ? `/admin?tab=${ADMIN_TAB[r.section] ?? "firm"}` : "/admin";
    // The Foundation layer (B-161 to B-163): its section is on the Connectors page.
    case "read_foundation_sources":
    case "set_foundation_owner":
    case "sync_foundation_source":
      return "/admin/connectors";
    case "read_book_batches":
    case "start_book_batch":
      return r.batch && typeof r.batch.id === "string" ? `/studio/book-integration/${r.batch.id}` : "/studio/book-integration";
    case "read_billing":
      return r.scope === "household" && typeof r.household_id === "string" ? `/studio/clients/${r.household_id}` : "/studio/billing";
    case "run_billing":
    case "change_fee_terms":
    case "end_fee_terms":
    case "decide_fee_terms":
    case "rebill_ended_fee":
    case "record_fee_repayment":
    case "record_gst_registration":
      return "/studio/billing";
    case "read_fee_terms":
      return r.scope === "household" && typeof r.household_id === "string" ? `/studio/clients/${r.household_id}` : "/studio/billing";
    case "read_private_valuations":
    case "record_valuation":
      return "/studio/valuations";
    case "read_onboarding_cases":
    case "start_onboarding": {
      const cases = Array.isArray(r.cases) ? r.cases : [];
      return cases.length === 1 && cases[0]?.id ? `/studio/onboarding/${cases[0].id}` : "/studio/onboarding";
    }
    case "read_meetings": {
      const ms = Array.isArray(r.meetings) ? r.meetings : [];
      return ms.length === 1 && ms[0]?.id ? `/studio/meetings/${ms[0].id}` : "/studio/meetings";
    }
    case "read_tasks":
    case "complete_task":
    case "assign_task":
    case "create_task":
    case "refer_proposal":
      return "/studio/tasks";
    case "read_report_release":
    case "accept_report_prices":
    case "disposition_return_outlier":
    case "restate_report":
    case "record_report_delivery":
    case "record_return_band":
      return r.report_id ? `/studio/reports/${r.report_id}` : "/studio/reports";
    case "read_reports":
    case "withdraw_report": {
      const rs = Array.isArray(r.reports) ? r.reports : [];
      return rs.length === 1 && rs[0]?.id ? `/studio/reports/${rs[0].id}` : "/studio/reports";
    }
    case "read_messages":
    case "send_client_message":
      return r.scope === "household" && typeof r.household_id === "string" ? `/studio/messages/${r.household_id}` : "/studio/messages";
    case "read_ips_monitoring":
    case "record_ips":
    case "record_overlay_terms":
    case "read_restriction_cost": // The measured tracking difference of a restriction (B-443).
      return onClient("/studio/ips");
    // Values overlays (B-442): one client's opens the IPS view on them, an instrument's the product shelf.
    case "read_overlay":
      return typeof r.household_id === "string" ? onClient("/studio/ips") : r.view === "mandate" ? "/studio/ips" : "/studio/products";
    case "record_instrument_screen":
      return "/studio/products";
    case "read_client_reviews":
    case "record_client_review":
    case "set_review_cadence":
    case "book_client_review":
      return onClient("/studio/reviews");
    case "read_protection":
    case "record_protection_policy":
    case "end_protection_policy":
    case "record_income":
    case "record_care_funding":
    case "read_health_cover":
    case "record_health_policy":
    case "end_health_policy":
    case "set_health_cover_figure":
    case "read_policy_values":
    case "record_policy_values":
    case "read_insurance_facts":
    case "record_claim_ratio":
    case "record_commercial_annuity":
    case "read_unbundling_comparison":
    case "record_unbundling_comparison":
      return onClient("/studio/protection");
    case "read_risk_profiles":
    case "decide_risk_profile":
    case "set_risk_profile_refresh":
      return onClient("/studio/risk-profiles");
    case "read_reconciliation":
    case "import_custody_statement":
    case "resolve_recon_break":
    case "read_statement_files":
    case "import_statement_file":
    case "record_statement_reference":
    case "record_feed_expected":
    case "set_recon_tolerances":
    case "read_break_queue":
    case "read_recon_certificate":
    case "record_break_follow_up":
    case "record_recon_review":
    case "issue_recon_certificate":
    case "set_recon_age_bands":
      return "/studio/reconciliation";
    case "read_regulatory_changes":
    case "record_regulatory_change":
    case "record_regulatory_change_step":
      return "/studio/regulatory-changes";
    case "read_communications":
    case "record_off_channel_advice":
    case "attest_communications":
    case "set_aside_communication":
    case "set_communication_attestation_cycle":
      return onClient("/studio/communications");
    case "read_associations":
    case "record_association":
    case "record_association_step":
      return "/studio/associations";
    case "read_surveillance_cases":
    case "record_case_outcome":
    case "record_case_check":
    case "read_surveillance_scenarios":
    case "propose_scenario_values":
    case "decide_scenario_values":
      return "/studio/surveillance";
    case "read_incidents":
    case "record_incident":
    case "record_incident_step":
    case "record_playbook":
    case "record_drill":
    case "record_notification_tree":
    case "record_change_freeze":
      return "/studio/incidents";
    case "read_audit_findings":
    case "record_audit":
    case "record_audit_step":
    case "record_audit_finding":
    case "record_finding_step":
    case "record_regulator_action":
      return "/studio/audits";
    case "read_audit_binder":
    case "freeze_audit_binder":
      return "/studio/audit-binder";
    case "read_pmla_supervision":
    case "record_compliance_training":
    case "record_escalation_rehearsal":
    case "record_aml_test_plan":
      return "/studio/pmla-supervision";
    case "read_errors":
    case "record_error":
    case "record_error_step":
    case "review_error":
      return "/studio/errors";
    case "read_balance_sheet":
    case "record_balance_item":
    // A household's own currency (B-713): the net worth page is what reads it.
    case "record_household_currency":
    case "end_balance_item":
    // The asset mix sits on the client's net worth page (B-427); a class recorded for an instrument names no client.
    case "read_asset_mix":
      return onClient("/studio/net-worth");
    case "record_asset_class":
      return typeof r.household_id === "string" ? onClient("/studio/net-worth") : null;
    // Held away, line by line (B-198): one household's lines sit on its net worth page.
    case "read_held_away":
    case "record_held_away_holding":
    case "end_held_away_holding":
      return onClient("/studio/net-worth");
    // The KYC registry status, India (B-386): one case's answer opens its case, a client's opens on that household.
    case "read_kyc_registry":
    case "record_kyc_lookup":
    case "lookup_kyc_registry":
    case "record_kyc_step":
    case "record_kyc_contact":
    case "read_identity_checks":
    case "run_identity_check":
    case "record_verification_result":
      return r.case_id ? `/studio/onboarding/${r.case_id}` : onClient("/studio/kyc-registry");
    // The consolidation workbench, India (B-389): a client's opens on that client, the list on everyone.
    case "read_consolidation":
    case "record_holding_facts":
    case "classify_holding":
    case "open_consolidation_request":
    case "record_consolidation_step":
    // The transition glidepath (B-436) is a section of the Consolidation page, on its client.
    case "draft_transition_plan":
    case "adopt_transition_plan":
    case "read_transition_plan":
      return onClient("/studio/consolidation");
    case "read_repapering":
    case "start_repapering":
    case "record_repapering":
      return "/studio/repapering";
    case "read_my_day":
      return "/studio";
    case "read_autonomy_policies":
    case "set_autonomy_policy":
    // What each agent is worth (B-593): the Workforce page, beside each agent's tier.
    case "read_agent_value":
      return "/studio/workforce";
    case "read_compliance_rules":
    case "set_compliance_rule":
    case "set_agent_control":
    // The obligations grid and conflicts inventory (B-559) are on the same page.
    case "read_compliance_program":
    case "mark_conflict_reviewed":
    case "log_wsp_evidence":
    case "record_conflict":
    case "record_obligation":
      return "/admin/regulatory";
    case "read_advisers":
    case "assign_adviser":
    // An adviser's book laid out for succession (B-587): the Clients page, where advisers are assigned.
    case "read_succession":
    // Adviser capacity (B-588): the Clients page, where advisers are assigned.
    // Private fund commitments (B-590): the Clients page, beside the household's balance sheet.
    case "read_private_commitments":
    case "record_private_commitment":
    case "record_private_fund_event":
    // Life event signals (B-589): the Clients page, where the client file and its events are.
    case "read_life_signals":
    case "dismiss_life_signal":
    case "read_adviser_capacity":
    case "set_adviser_capacity":
      return "/studio/clients";
    // Family governance and coverage (B-592): the client's page.
    case "read_family_office":
    case "record_family_charter":
    case "record_family_meeting":
    // A household's advice team (B-586): the client's page, whose header shows it.
    case "read_household_team":
    case "change_household_team":
      return typeof r.household_id === "string" ? `/studio/clients/${r.household_id}` : "/studio/clients";
    case "read_onboarding_scoreboard":
    case "record_onboarding_feedback":
      return "/studio/onboarding-scoreboard";
    case "read_account_features":
    case "request_account_feature":
    case "decide_account_feature":
    case "record_senior_hold":
      return "/studio/account-features";
    case "read_money_in":
    case "record_bank_link":
    case "record_deposit":
    case "revalidate_standing_instruction":
    case "check_payer":
    case "record_payer_exception":
    case "record_india_credit":
    case "record_inward_remittance":
    case "set_bank_cooling_off":
    case "read_sip_failures":
    case "record_sip_debit":
    case "record_sip_follow_up":
      return "/studio/money-in";
    case "read_transaction_monitoring":
    case "decide_monitoring_alert":
    case "record_investigation_step":
    case "record_fiu_report":
      return "/studio/monitoring";
    case "read_transfer_files":
    case "record_transfer_event":
    case "record_private_transfer_item":
    case "record_rollover_facts":
      return "/studio/transfers";
    case "read_document_matrix":
    case "record_registration_detail":
    case "set_custodian_documents":
      return "/studio/document-matrix";
    case "read_consents":
    case "record_consent":
      return onClient("/studio/consents");
    // Requests for a client's consent to trades (B-479): a tab of the Consents page.
    case "read_consent_requests":
    case "send_consent_request":
      return typeof r.household_id === "string" ? `/studio/consents?tab=requests&household=${r.household_id}` : "/studio/consents?tab=requests";
    case "read_onboarding_queues":
      return "/studio/onboarding-queues";
    // New Zealand (B-751): one account opens its case, the firm's list opens the board.
    case "read_custodian_account":
    case "record_custodian_account": {
      const accounts = Array.isArray(r.accounts) ? r.accounts : [];
      return accounts.length === 1 && typeof accounts[0]?.case_id === "string" ? `/studio/onboarding/${accounts[0].case_id}` : "/studio/onboarding-queues";
    }
    case "read_aml_reviews":
    case "record_screening_decision":
    case "sign_off_edd":
    case "record_pep_approval":
    case "record_screening_list_update":
    case "run_delta_rescreen":
    case "record_party_father_name":
      return "/studio/aml";
    case "read_trades":
    // The transaction register (B-466): a section of the Trades page.
    case "read_transaction_register":
    case "record_transaction_step":
      return onClient("/studio/trades");
    case "read_tax_documents":
    case "record_tax_document":
      return onClient("/studio/tax-documents");
    case "read_cash_movements":
      return onClient("/studio/cash");
    case "read_client_file":
    case "record_trusted_contact":
    case "record_estate_document":
    case "record_life_event":
    case "raise_estate_review":
      return onClient("/studio/client-file");
    // India's asset register, will checks and NRI planning sit on the client file (B-398).
    case "read_estate_register":
    case "record_estate_wish":
    case "record_will_check":
    case "read_nri_planning":
    case "record_treaty_certificate":
    case "record_residence_move":
      return onClient("/studio/client-file");
    // India's agreement files sit on the client file, the acceptance list on the product shelf (B-391).
    case "read_agreement_file":
    case "record_order_euin":
    case "record_scheme_document":
    case "record_distribution_disclosure":
    case "record_agreement_item":
    case "record_aif_commitment":
    case "record_aif_drawdown":
    case "record_aif_payment":
    case "record_estamp":
      return onClient("/studio/client-file");
    case "record_trust_owners":
      return typeof r.case_id === "string" ? `/studio/onboarding/${r.case_id}` : "/studio/onboarding";
    case "read_fund_acceptance":
    case "record_fund_acceptance":
      return "/studio/products";
    // The advice file (B-175): one recommendation or one client's opens on that client.
    case "read_advice_file":
    case "record_recommendation":
    case "record_advice_outcome":
      return onClient("/studio/advice-file");
    // Manager diligence is a section of the product shelf; commitments against the budget a tab of the advice file (B-447).
    case "read_manager_diligence":
    case "record_manager_diligence":
    case "record_manager_returns":
    case "verify_manager_returns":
      return "/studio/products";
    case "read_liquidity_budget":
    case "record_liquidity_budget":
    case "record_fund_tax_statement":
      return typeof r.household_id === "string" ? `/studio/advice-file?tab=illiquid&household=${r.household_id}` : "/studio/advice-file?tab=illiquid";
    // The program-selection file is a tab of the advice file (B-440).
    case "read_program_selection":
    case "record_program_selection":
    // So is the cost comparison by program, and a cost document recorded for it (B-441).
    case "compare_program_costs":
    case "record_program_quote":
    // The wrapper comparison for a hedged strategy sits in it too (B-534).
    case "read_wrapper_comparison":
    case "record_wrapper_comparison":
      return typeof r.household_id === "string" ? `/studio/advice-file?tab=programs&household=${r.household_id}` : "/studio/advice-file?tab=programs";
    // The operating model and the sample audit are the firm's (B-399).
    case "read_advice_audit":
    case "draw_advice_audit":
    case "record_advice_audit":
      return "/studio/advice-file";
    // The plan of record (B-181): one household's opens on its Plan tab, the firm's on the plans of record.
    case "read_plan_record":
    case "record_plan_baseline":
    case "record_plan_review":
    case "record_plan_delivery":
      return typeof r.household_id === "string" ? onClient("/studio/plan") : "/studio/plans";
    case "read_financial_plan":
    case "read_healthcare_costs":
    case "read_social_security":
    case "run_plan_scenario":
    case "save_plan_scenario":
    case "read_plan_scenarios":
    case "record_income_stream":
    case "end_income_stream":
    case "record_education_goal":
    // Goals recorded, changed and sized open the client's plan, where each goal is laid out (B-394).
    case "read_goal_sizing":
    case "read_target_maturity_ladder":
    case "add_goal":
    case "update_goal":
    // India's planning measures (B-400) sit on the client's plan, and the book's on the plan's list of clients.
    case "read_planning_measures":
    case "record_emergency_fund":
    // India's retirement stack (B-395) is a section of the client's plan.
    case "read_retirement_stack":
    case "record_retirement_contribution":
    case "record_annuity_rate":
    case "record_ups_membership":
    case "end_retirement_record":
      return onClient("/studio/plan");
    case "link_sip_goal":
      return "/studio/plan";
    // The allocation policy is a tab on the client's plan (B-430).
    case "read_household_policy":
    case "record_household_policy":
      return typeof r.household_id === "string" ? `/studio/plan?household=${r.household_id}&tab=allocation` : null;
    case "read_equity_comp":
    case "record_equity_grant":
    case "end_equity_grant":
    case "record_concentration_plan":
      return onClient("/studio/equity-comp");
    case "read_product_shelf":
    case "record_product_decision":
    case "record_product_tier":
    case "sign_off_product_tier":
    case "set_approved_products_only":
      return "/studio/products";
    // A product's target market and who it fits open the shelf on that product, and so does a scheme (B-426).
    case "read_scheme":
    case "add_scheme":
    case "record_scheme_facts":
    case "read_debt_facts":
    case "record_debt_facts":
    case "read_etf_facts":
    case "record_etf_facts":
    case "read_scheme_screen":
    case "read_category_checks":
    case "record_scheme_portfolio":
    case "record_scheme_basis":
    // The research file, its watch and the exit protocol (B-446).
    case "read_research_file":
    case "record_segment_choice":
    case "record_research_thesis":
    case "disposition_watch":
    case "read_exit_protocol":
    case "add_product":
    case "record_target_market":
    case "approve_distribution":
    case "read_target_market":
    case "read_product_approval":
    case "read_product_file":
    case "record_product_approval_part":
    case "read_product_fit":
    case "read_distribution":
      return typeof r.symbol === "string" ? `/studio/products?symbol=${encodeURIComponent(r.symbol)}` : "/studio/products";
    case "record_pitch_outcome":
      return onClient("/studio/tasks");
    case "read_client_exits":
    case "start_client_departure":
    case "record_client_death":
    case "record_executor":
    case "record_account_transfer":
    case "close_client_exit":
    case "withdraw_client_exit":
      return onClient("/studio/exits");
    case "read_analytics":
      return "/studio/analytics";
    // India's construction scoreboard (B-448).
    case "read_construction_scoreboard":
    case "record_plan_exception":
      return "/studio/construction";
    // The quarter-end close (B-514).
    case "read_quarter_close":
    case "open_quarter_close":
    case "plan_close_step":
    case "draft_quarter_packs":
      return "/studio/quarter-close";
    // India's operations scoreboard (B-481).
    case "read_operations_scoreboard":
      return "/studio/operations";
    // India's compliance scoreboard (B-574).
    case "read_compliance_scoreboard":
      return "/studio/compliance-scoreboard";
    // India's construction anchor map (B-450).
    case "read_anchor_map":
      return "/studio/anchor-map";
    case "read_capacity":
      return "/studio/capacity";
    case "read_agent_history":
      return "/studio/agent-history";
    // The firm's privacy notice versions (B-609): a tab of the Consents page.
    case "record_data_notice":
      return "/studio/consents?tab=notices";
    // The data request register (B-610): a tab of the Consents page.
    case "read_data_requests":
    case "record_data_request":
      return typeof r.household_id === "string" ? `/studio/consents?tab=data_requests&household=${r.household_id}` : "/studio/consents?tab=data_requests";
    // The export files and the exports made (B-615).
    case "read_data_exports":
      return "/studio/data-exports";
    // The security and access log (B-604).
    case "read_access_log":
      return "/studio/access-log";
    // The AI register, its evaluations and change control (B-606 to B-608).
    case "read_ai_register":
    case "set_ai_use":
    case "set_ai_use_bar":
    case "record_ai_evaluation":
    case "run_ai_evaluation":
    case "withdraw_ai_evaluation":
    case "accept_ai_change":
      return "/studio/ai-register";
    case "read_provenance":
    case "resolve_surveillance_flag":
    case "escalate_surveillance_flag":
    case "evaluate_agents":
      return "/provenance";
    case "read_composites":
    case "read_composite_report":
    case "read_firm_definition_check":
    case "read_benchmarks":
    case "record_benchmark_basis":
    case "read_pack_setup":
    case "record_pack_template":
    case "record_pack_disclosure":
      return "/studio/reports";
    case "read_return_policy":
    case "record_return_policy":
      return "/studio/composites";
    case "read_price_freshness":
    case "refresh_prices":
    case "read_price_history":
    case "load_price_history":
    case "withdraw_price_history":
    case "read_market_holidays":
    case "record_market_holidays":
      return "/studio/prices";
    case "read_beneficiary_audit":
      return "/studio/beneficiary-audit";
    case "read_nz_licence":
    case "record_nz_licences":
    case "read_dims_file":
    case "record_dims_custodian":
    case "record_investment_authority":
    case "read_limit_breaks":
    case "record_limit_report":
    case "read_adviser_register":
    case "record_adviser_registration":
      return "/studio/nz-licence";
    case "read_licences":
    case "read_pre_advice":
    case "read_residency":
    case "record_residency":
    case "record_guardian":
    case "read_india_reminders":
    case "raise_india_reminders":
    case "confirm_pms_fee_line":
    case "read_case_facts":
    case "record_case_facts":
    case "record_majority_conversion":
    case "read_pms":
    case "read_pms_report":
    case "record_pms_agreement":
    case "read_aggregator":
    case "record_aggregator_consent":
    case "revoke_aggregator_consent":
    case "pull_aggregator":
    case "record_ecas":
    case "read_complaints":
    case "record_complaint":
    case "record_complaint_step":
    case "set_complaint_targets":
    case "read_kyc":
    case "record_kyc":
    case "read_sebi_family":
    case "record_sebi_family":
    case "read_india_estate":
    case "record_asset_nomination":
    case "record_will_status":
    case "record_huf":
    case "record_gratuity":
    case "read_governance":
    case "record_governance_policy":
    case "record_counsel_review":
    case "read_lrs":
    case "record_lrs_remittance":
    case "read_sip_mandates":
    case "record_sip_mandate":
    case "record_first_debit":
    case "read_india_savings":
    case "record_savings_holding":
    case "read_savings_checks":
    case "record_savings_contribution":
    case "record_ssy_consideration":
    case "read_bonds_reits":
    case "record_bond_facts":
    case "record_reit_distribution":
    case "read_securities_loans":
    case "compare_borrow_or_sell":
    case "record_securities_loan":
    case "close_securities_loan":
    case "read_international_routes":
    case "check_foreign_asset_items":
    case "compare_international_routes":
    case "record_overseas_fund_headroom":
    case "record_gift_city_fund":
    case "record_foreign_holding":
    case "read_pledges":
    case "record_pledge":
    case "read_tax_habits":
    case "record_tax_gift":
    case "read_mf_orders":
    case "record_mf_order":
    case "read_distribution_separation":
    case "record_group_entity":
    case "record_group_trail":
    case "record_scheme_ter":
    case "read_adviser_certifications":
    case "record_adviser_certification":
    case "read_ad_approvals":
    case "submit_ad_copy":
    case "decide_ad_copy":
    case "record_ad_approval_step":
    case "set_ad_approval_period":
    case "record_ad_placement":
    case "record_ad_disclosure_block":
    case "read_mf_figures":
    case "record_mf_figure":
    case "read_agreement_contents":
    case "record_agreement_contents":
    case "record_family_determination":
    case "cite_report_ad_approval":
    case "read_manager_staff":
    case "record_manager_affiliation":
    case "read_pms_ledger":
    case "read_pms_tax_drag":
    case "record_pms_realised":
    case "record_pms_unit_value":
    case "record_pms_verification":
    case "debit_pms_fee_line":
    case "read_guardian_papers":
    case "read_real_estate_choice":
    case "read_ticket_gates":
    case "read_accredited_investors":
    case "record_accredited_investor":
    case "read_adviser_fee_terms":
    case "record_adviser_fee_term":
    case "read_rate_card":
    case "record_figure_watch":
    case "read_client_channels":
    case "record_client_language":
    case "record_whatsapp_template":
    case "read_india_stack":
    case "pull_digilocker":
    case "send_for_esign":
    case "record_digilocker_kyc":
    case "record_esigned_agreement":
    case "read_compliance_calendar":
    case "record_compliance_filing":
    case "record_sebi_registration":
    case "read_capacity_register":
    case "record_capacity":
    case "read_distributor_numbers":
    case "record_distributor_number":
      return "/studio/licences";
    case "read_corporate_actions":
    case "compute_corporate_action_entitlements":
    case "post_corporate_action_entitlement":
    case "record_corporate_action":
    case "record_election":
    case "verify_entitlement":
      return "/studio/corporate-actions";
    case "read_crm_pipeline":
    case "prepare_prospect_meeting":
    case "create_crm_contact":
    case "create_crm_opportunity":
    case "log_crm_activity":
    case "update_crm_opportunity_stage":
    case "find_introductions":
    case "record_relationship":
      return "/studio/pipeline";
    // A persona, the network map and an RM's LinkedIn export (B-202, B-201): beside the Ways in.
    case "read_persona":
    case "read_network_map":
    case "import_linkedin_connections":
      return "/studio/pipeline";
    case "read_brief_profile":
    case "set_brief_profile":
      return "/studio/meetings";
    case "read_agent_preferences":
    case "remember_preference":
    case "end_preference":
      return "/studio/workforce";
    // Outside agents (B-166): a person's keys live in their own account panel, which has no page of its own.
    case "read_outside_agents":
    case "revoke_outside_agent":
      return null;
    // The planning assumptions (B-174) are a card in the conversation; the administrator's capital market table is
    // one way to the same record, on a page only the administrator opens.
    case "read_assumption_set":
    case "record_assumption_set":
    case "read_valuation_sensitivity":
      return null;
    case "explain_invoice":
    case "credit_invoice":
      return typeof r.id === "string" ? `/studio/billing?invoice=${r.id}` : "/studio/billing";
    case "read_fee_review":
    case "recalculate_fees":
    case "decide_fee_variance":
    case "record_fee_reimbursement":
    case "record_fee_convention":
    case "link_second_opinion_fee":
      return "/studio/billing?tab=review";
    case "read_fee_file":
      return typeof r.invoice_id === "string" ? `/studio/billing?tab=review&file=${r.invoice_id}` : "/studio/billing?tab=review";
    case "screen_book": {
      const hs = Array.isArray(r.households) ? r.households : [];
      return hs.length === 1 && hs[0]?.household_id ? `/studio/clients/${hs[0].household_id}` : "/studio/clients";
    }
    case "search_households": {
      const hits = Array.isArray(r.results) ? r.results : [];
      if (hits.length === 1 && hits[0]?.household_id) return `/studio/clients/${hits[0].household_id}`;
      if (hits.length) return "/studio/clients";
      // Not a client yet: their deal on the pipeline, else their onboarding case (B-160).
      if (Array.isArray(r.prospects) && r.prospects.length) return "/studio/pipeline";
      const cs = Array.isArray(r.onboarding_cases) ? r.onboarding_cases : [];
      return cs.length === 1 && cs[0]?.case_id ? `/studio/onboarding/${cs[0].case_id}` : cs.length ? "/studio/onboarding" : null;
    }
    default:
      return typeof r.household_id === "string" ? `/studio/clients/${r.household_id}` : null;
  }
}
