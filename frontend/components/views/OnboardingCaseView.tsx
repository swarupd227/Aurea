"use client";
import { useState, useRef } from "react";
import { FileText, ShieldCheck, ShieldAlert, Play, Check, X, Plus, ArrowRight, CheckCircle2, Users, AlertTriangle, Activity, ClipboardList, Fingerprint, Building2, ArrowDownUp, ChevronRight, Wallet } from "lucide-react";
import { Card, Spinner, Segment, ConfidenceBar, SeverityBadge, ErrorState } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { api, getUser } from "@/lib/api";
import { titleCase, money, firmLocale, firmMarket } from "@/lib/format";
import { withRef } from "@/lib/refs";
import { ViewLink, useViewNav } from "./ViewNav";
import { ViewHeader, chip } from "./ViewHeader";
import { CaseIdentityChecks } from "./IdentityChecksSection";
import { RegistryChip, RegistryParty, TimelineChips } from "@/app/workspace/components/artifacts/IndiaKycRegistryCard";
import { CustodianAccountRow } from "@/app/workspace/components/artifacts/NzCustodyCard";

const REGISTRATION_LABELS: Record<string, string> = {
  individual: "Individual", joint_jtwros: "Joint JTWROS", joint_tic: "Joint TIC",
  traditional_ira: "Traditional IRA", roth_ira: "Roth IRA",
  employer_rollover: "Employer Rollover", trust: "Trust",
  entity_llc: "LLC", entity_corp: "Corp", entity_partnership: "Partnership",
  custodial_utma: "Custodial UTMA", custodial_ugma: "Custodial UGMA",
  estate_inherited: "Estate/Inherited", huf: "HUF",
  nri_nre: "NRI (NRE)", nri_nro: "NRI (NRO)", minor_guardian: "Minor",
  joint_all: "Joint (all sign)", joint_anyone: "Joint (anyone or survivor)", entity_llp: "LLP",
};

/** A removal keeps the record, marked with who and why, so it asks why first (B-603). */
function RemoveWithReason({ label, testId, trigger = "×", onRemove }:
  { label: string; testId: string; trigger?: string; onRemove: (reason: string) => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const opener = useRef<HTMLButtonElement>(null);
  // Cancelling hands focus back to the button that opened the form.
  const close = () => { setOpen(false); setReason(""); setErr(null); setTimeout(() => opener.current?.focus(), 0); };

  if (!open) {
    return (
      <button type="button" ref={opener} className="text-ink-faint hover:text-crit text-xs shrink-0" aria-label={label} data-testid={testId}
              onClick={() => setOpen(true)}>{trigger}</button>
    );
  }
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!reason.trim()) return;
    setBusy(true); setErr(null);
    try { await onRemove(reason.trim()); close(); }
    catch (x: any) { setErr(x.message); }
    finally { setBusy(false); }
  }
  return (
    <form className="flex basis-full flex-wrap items-center justify-end gap-1.5" onSubmit={submit}
          onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); close(); } }}>
      <input className="input text-xs min-w-0 flex-1" aria-label={`Reason: ${label}`} placeholder="Reason for removing" autoFocus maxLength={500}
             value={reason} data-testid={`${testId}-reason`} onChange={(e) => setReason(e.target.value)} />
      <button type="submit" className="btn-outline text-[10px] py-1 px-2" disabled={busy || !reason.trim()}
              data-testid={`${testId}-confirm`}>Remove</button>
      <button type="button" className="text-[10px] text-ink-faint" onClick={close}>Cancel</button>
      {err && <div className="w-full text-[11px] text-crit text-right" role="alert">{err}</div>}
    </form>
  );
}

/** The firm's market, for the words a case page uses (the same reading as the New prospect form). */
const inIndia = () => (getUser()?.firm?.jurisdiction || "").toUpperCase() === "IN";
const registrationLabel = (type: string) =>
  (inIndia() ? ({ entity_corp: "Company", entity_partnership: "Partnership" } as Record<string, string>)[type] : undefined)
  ?? REGISTRATION_LABELS[type] ?? titleCase(type);

const NIGO_LABELS: Record<string, string> = {
  missing_signature: "Missing signature", title_mismatch: "Title mismatch",
  stale_form: "Stale form", wrong_tenancy: "Wrong tenancy",
  missing_beneficiary: "Missing beneficiary", missing_id: "Missing ID",
  beneficial_owner_incomplete: "BO incomplete",
};

const AML_TIER_STYLE: Record<string, string> = {
  low: "bg-ok-bg text-ok border-ok-soft",
  medium: "bg-warn-bg text-warn border-warn-soft",
  high: "bg-crit-bg text-crit border-crit-soft",
};

const EDD_LABELS: Record<string, { label: string; cls: string }> = {
  none: { label: "No CDD/EDD required", cls: "text-ink-muted" },
  cdd: { label: "CDD — standard", cls: "text-ok" },
  edd_pending: { label: "EDD — pending review", cls: "text-warn" },
  edd_complete: { label: "EDD — complete", cls: "text-ok" },
};

// The conversation's run_agent names an agent by its key; the case page's endpoint by its slug.
const AGENT_KEY: Record<string, { key: string; name: string }> = {
  onboarding: { key: "onboarding_kyc_aml", name: "onboarding (KYC/AML)" },
  nigo_prevention: { key: "nigo_prevention", name: "NIGO prevention" },
  adverse_media_pep: { key: "adverse_media_pep", name: "adverse media and PEP screening" },
  edd_sow_narrator: { key: "edd_sow_narrator", name: "EDD source-of-wealth" },
  rollover_pte_documenter: { key: "rollover_pte_documenter", name: "rollover PTE documenter" },
  cip_identity_verifier: { key: "cip_identity_verifier", name: "CIP identity verification" },
  custodian_account_opener: { key: "custodian_account_opener", name: "custodian account opening" },
};

/** One onboarding case: its four tracks, documents, screening, agreements and the gates before
 * activation. In the work pane each agent run is said to the conversation (run_agent with the
 * case), behind its Confirm card; the case's own forms and the sign-off stay here. */
export function OnboardingCaseView({ id }: { id: string }) {
  const nav = useViewNav();
  const { data: c, loading, error, refetch } = useApi<any>(`/api/onboarding/cases/${id}`, [id]);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [pending, setPending] = useState<{ id: string; title: string }[]>([]);

  if (loading) return <Spinner />;
  if (error || !c) return <div className="card p-8"><ErrorState what="this onboarding case" message={error ?? "Not found"} onRetry={refetch} /></div>;

  /**
   * Run an onboarding-stage agent against this case.
   *
   * These agents are Tier 1/2, so they stop at a human checkpoint — `act()` does not run
   * and the case is unchanged on return. Previously the caller refetched immediately and
   * re-rendered identical state, so the button looked broken. We now surface the pending
   * recommendation the run produced so there is something to approve.
   */
  async function runCaseAgent(slug: string) {
    if (nav.say && AGENT_KEY[slug]) {
      const a = inIndia() && slug === "cip_identity_verifier" ? { ...AGENT_KEY[slug], name: "identity verification" } : AGENT_KEY[slug];
      nav.say(withRef(`Run the ${a.name} agent (${a.key}) on ${c.prospect_name}'s onboarding case.`, "onboarding_case", id));
      return;
    }
    setBusy(slug); setErr(null);
    try {
      const res = await api<any>(`/api/onboarding/cases/${id}/run-agent/${slug}`, { body: {} });
      const awaiting: { id: string; title: string }[] = res?.awaiting_approval || [];
      if (awaiting.length) {
        setPending((prev) => [...awaiting.filter((a) => !prev.some((p) => p.id === a.id)), ...prev]);
      }
      await refetch();
    } catch (e: any) { setErr(e.message); } finally { setBusy(null); }
  }

  async function approvePending(recId: string) {
    setBusy(recId); setErr(null);
    try {
      await api(`/api/studio/recommendations/${recId}/decide`, { body: { action: "approve" } });
      setPending((prev) => prev.filter((p) => p.id !== recId));
      await refetch();
      nav.changed();
    } catch (e: any) { setErr(e.message); } finally { setBusy(null); }
  }

  const runCip = () => runCaseAgent("cip_identity_verifier");
  const pushToCustodian = () => runCaseAgent("custodian_account_opener");
  async function addDoc(doc_type: string) {
    setBusy("doc");
    try { await api(`/api/onboarding/cases/${id}/documents`, { body: { doc_type } }); await refetch(); }
    finally { setBusy(null); }
  }
  async function run() {
    if (nav.say) return runCaseAgent("onboarding");
    setBusy("run"); setErr(null);
    try { await api(`/api/onboarding/cases/${id}/run`, { body: {} }); await refetch(); }
    catch (e: any) { setErr(e.message); } finally { setBusy(null); }
  }
  async function decide(action: string, note?: string) {
    setBusy(action); setErr(null);
    try { await api(`/api/studio/recommendations/${c.recommendation_id}/decide`, { body: { action, note: note || null } }); await refetch(); nav.changed(); }
    catch (e: any) { setErr(e.message); } finally { setBusy(null); }
  }

  const screening = c.screening || {};
  const proposal = c.proposal || {};
  const allHits = (screening.parties || []).flatMap((p: any) => p.hits.map((h: any) => ({ ...h, party: p.subject })));
  const canDecide = c.recommendation_id && c.status === "review";

  return (
    <div className="view-container">
      <ViewHeader
        title={c.prospect_name}
        meta={
          <>
            <span className={chip}>{titleCase(c.segment)}</span>
            <span className={chip}>{c.registration_type ? registrationLabel(c.registration_type) : (c.is_entity ? titleCase(c.entity_type || "entity") : "Individual")}</span>
            {c.intake?.household_id && <span className={chip} data-testid="onboarding-case-household">Joins {c.intake.household}</span>}
            <span className={`chip ${c.status === "approved" ? "bg-ok-bg text-ok" : c.status === "rejected" ? "bg-crit-bg text-crit" : "bg-border-soft text-ink-soft"}`} data-testid="onboarding-case-status">{titleCase(c.status)}</span>
          </>
        }
        actions={
          c.status !== "approved" ? (
            <button className="btn-primary" data-testid="onboarding-run-agent" disabled={busy === "run"} onClick={run}>
              <Play size={16} /> {busy === "run" ? "Running…" : "Run onboarding agent"}
            </button>
          ) : (
            c.materialized?.household_id && (
              <ViewLink href={`/studio/clients/${c.materialized.household_id}`} className="btn-primary">
                View client <ArrowRight size={15} />
              </ViewLink>
            )
          )
        }
      />

      {err && <div className="card p-3 mb-4 text-sm text-crit border-crit-soft" role="alert">{err}</div>}

      {/* Tier 1/2 agents stop at a checkpoint. Without this the run looks like it did nothing. */}
      {pending.length > 0 && (
        <div className="card p-4 mb-4 border-warn-soft">
          <div className="flex items-center gap-2 mb-3">
            <ClipboardList size={16} className="text-warn" />
            <span className="text-sm font-semibold text-ink">
              {pending.length} agent {pending.length === 1 ? "result" : "results"} awaiting your approval
            </span>
          </div>
          <div className="space-y-2">
            {pending.map((p) => (
              <div key={p.id} className="flex items-center gap-3 rounded-lg border border-border-soft bg-surface px-3 py-2">
                <span className="text-sm text-ink-soft flex-1 min-w-0 truncate">{p.title}</span>
                <button
                  className="btn-primary text-xs shrink-0"
                  disabled={busy === p.id}
                  onClick={() => approvePending(p.id)}
                >
                  <Check size={13} /> {busy === p.id ? "Applying…" : "Approve"}
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      {c.status === "approved" && (
        <div className="card p-4 mb-5 border-ok-soft flex flex-wrap items-center gap-2">
          <CheckCircle2 className="text-ok" aria-hidden />
          <span className="font-semibold text-ink text-sm">Activated</span>
          {["Person / entity", "Mandate", "Account", "KYC verified"].map((x) => (
            <span key={x} className="chip bg-ok-bg text-ok">{x}</span>
          ))}
        </div>
      )}

      {/* India: the registry's status, a second axis beside the firm's own, before any timeline. */}
      {c.registry && c.status !== "approved" && (
        <div className="card mb-4 overflow-hidden p-0" data-testid="onboarding-case-registry">
          <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
            <span className="mr-auto text-sm font-semibold text-ink">KYC registry</span>
            <RegistryChip registry={c.registry} prefix="Status:" />
            <TimelineChips registry={c.registry} />
            {nav.say ? (
              <button type="button" className="btn-outline text-xs" data-testid="onboarding-case-registry-record"
                onClick={() => nav.say?.(withRef(`Check the KYC registry status for ${c.prospect_name}'s onboarding case: look it up if a lookup is connected, else ask me what the registry answered and where it is filed.`, "onboarding_case", id))}>
                Check registry
              </button>
            ) : <ViewLink href="/studio/kyc-registry" className="btn-outline text-xs" data-testid="onboarding-case-registry-open">KYC registry</ViewLink>}
          </div>
          <div className="divide-y divide-border-soft">
            {c.registry.parties.map((p: any) => <RegistryParty key={p.name} p={p.name} registry={p} steps={p.steps ?? []} contacts={p.contacts} />)}
          </div>
        </div>
      )}

      {/* India: PAN, bank and video checks, each with what happens when it fails. */}
      {c.identity_checks?.applies && c.status !== "approved" && <CaseIdentityChecks data={c.identity_checks} caseId={id} name={c.prospect_name} />}

      {/* The four tracks — what is actually happening, in parallel. */}
      {c.tracks?.tracks && <TrackStrip t={c.tracks} />}

      {/* Readiness / NIGO banner */}
      {(c.nigo_flag || c.readiness_score != null) && (
        <div className={`card p-3 mb-4 flex items-center gap-3 ${c.nigo_flag ? "border-warn-soft" : "border-ok-soft"}`}>
          {c.nigo_flag ? <AlertTriangle className="text-warn flex-shrink-0" size={18} /> : <CheckCircle2 className="text-ok flex-shrink-0" size={18} />}
          <div className="flex-1 min-w-0">
            <div className="text-sm font-semibold text-ink">
              Pre-submission readiness: {c.readiness_score ?? "—"}/100
              {c.nigo_flag && <span className="ml-2 chip bg-warn-bg text-warn">NIGO</span>}
              {c.nigo_root_cause && <span className="ml-1 chip bg-border-soft text-ink-muted">{NIGO_LABELS[c.nigo_root_cause] || titleCase(c.nigo_root_cause)}</span>}
            </div>
            {c.nigo_reason && <div className="text-xs text-ink-muted mt-0.5 truncate">{c.nigo_reason}</div>}
          </div>
        </div>
      )}

      <div className="grid cq-lg:grid-cols-3 gap-5">
        <div className="cq-lg:col-span-2 space-y-5">
          {/* Documents */}
          <Card>
            <div className="flex items-center justify-between mb-3">
              <div className="font-semibold text-ink flex items-center gap-2"><FileText size={17} /> Documents · intelligence-extracted</div>
              <DocAdder onAdd={addDoc} busy={busy === "doc"} />
            </div>
            {c.documents?.length ? (
              <div className="space-y-3">
                {c.documents.map((d: any) => (
                  <div key={d.id} className="rounded-xl border border-border-soft p-3">
                    <div className="flex items-center justify-between">
                      <div className="text-sm font-medium text-ink">{titleCase(d.doc_type)}</div>
                      <div className="flex items-center gap-2">
                        {d.verified ? <span className="chip bg-ok-bg text-ok">Verified</span> : <span className="chip bg-warn-bg text-warn">Needs check</span>}
                        <ConfidenceBar value={d.confidence} />
                      </div>
                    </div>
                    {Object.keys(d.extracted || {}).length > 0 && (
                      <div className="grid grid-cols-2 gap-x-4 gap-y-1 mt-2 text-xs">
                        {Object.entries(d.extracted).map(([k, v]: any) => (
                          <div key={k} className="flex justify-between gap-2">
                            <span className="text-ink-muted">{titleCase(k)}</span>
                            <span className="text-ink-soft text-right">{Array.isArray(v) ? v.join(", ") : String(v)}
                              <span className="text-ink-muted ml-1">({Math.round((d.field_confidence?.[k] || 0) * 100)}%)</span>
                            </span>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            ) : (
              <div className="text-sm text-ink-muted">No documents yet — add identity/trust documents, then run the agent.</div>
            )}
          </Card>

          {/* IPS Proposal */}
          {proposal.mandate && (
            <Card>
              <div className="font-semibold text-ink mb-1">Investment Policy Statement (IPS) — setup proposal</div>
              <div className="text-[11px] text-ink-muted mb-4">
                Return · Risk · Time horizon · Tax · Liquidity · Legal · Unique preferences
              </div>
              <div className="grid cq-sm:grid-cols-2 gap-4 text-sm">
                <div>
                  <div className="tile-label mb-1">R · R · T — Return, Risk & Time horizon</div>
                  <Row k="Risk tolerance (psychological)" v={titleCase(proposal.suitability?.risk_profile || "—")} />
                  <Row k="Risk capacity (financial)" v={titleCase(proposal.suitability?.capacity_for_loss || "—")} />
                  <Row k="Time horizon" v={proposal.suitability?.time_horizon_years ? `${proposal.suitability.time_horizon_years}y` : "—"} />
                </div>
                <div>
                  <div className="tile-label mb-1">Mandate (operational constraints)</div>
                  <Row k="Mandate type" v={titleCase(proposal.mandate?.mandate_type || "—")} />
                  <Row k="Model portfolio" v={proposal.mandate?.model_portfolio || "—"} />
                  <Row k="CGT budget" v={proposal.mandate?.constraints?.cgt_budget != null ? money(proposal.mandate.constraints.cgt_budget) : "No budget on file"} />
                </div>
              </div>
            </Card>
          )}

          {/* PTE 2020-02 memo (rollover accounts) */}
          {proposal.pte_2020_02_memo && (
            <Card>
              <div className="font-semibold text-ink mb-2 flex items-center gap-2">
                <ClipboardList size={16} className="text-ink-muted" />
                DOL PTE 2020-02 — Rollover rationale memo
                <span className="chip bg-ok-bg text-ok ml-auto">Generated</span>
              </div>
              {proposal.pte_fee_comparison && (
                <div className="flex gap-6 text-xs mb-3">
                  <div><div className="text-ink-muted">Leaving plan (bps)</div><div className="font-semibold text-ink">{proposal.pte_fee_comparison.plan_expense_ratio_bps ?? "—"}</div></div>
                  <div><div className="text-ink-muted">Proposed IRA advisory (bps)</div><div className="font-semibold text-ink">{proposal.pte_fee_comparison.advisory_fee_bps ?? "—"}</div></div>
                  <div><div className="text-ink-muted">Net change</div><div className={`font-semibold ${(proposal.pte_fee_comparison.net_difference_bps ?? 0) <= 0 ? "text-ok" : "text-warn"}`}>{(proposal.pte_fee_comparison.net_difference_bps ?? 0) > 0 ? "+" : ""}{proposal.pte_fee_comparison.net_difference_bps ?? "—"} bps</div></div>
                </div>
              )}
              <p className="text-xs text-ink-muted line-clamp-4">{proposal.pte_2020_02_memo}</p>
            </Card>
          )}

          {/* EDD memo */}
          {proposal.edd_memo && (
            <Card>
              <div className="font-semibold text-ink mb-2 flex items-center gap-2">
                <Activity size={16} className="text-warn" />
                EDD Source-of-Wealth memorandum
                <span className="chip bg-warn-bg text-warn ml-auto">{titleCase(c.edd_status || "edd_pending").replace("_", " ")}</span>
              </div>
              {proposal.edd_gaps?.length > 0 && (
                <div className="mb-2">
                  <div className="text-xs font-medium text-ink mb-1">Corroboration gaps ({proposal.edd_gaps.length})</div>
                  <ul className="space-y-0.5">
                    {proposal.edd_gaps.map((g: string, i: number) => (
                      <li key={i} className="text-xs text-warn flex gap-1.5"><span>•</span>{g}</li>
                    ))}
                  </ul>
                </div>
              )}
              <p className="text-xs text-ink-muted line-clamp-4">{proposal.edd_memo}</p>
            </Card>
          )}

          {/* Track A — engagement, agreement, IPS acceptance */}
          <TrackAPanel c={c} caseId={id} onChanged={refetch} />

          {/* Fee schedule — maker/checker */}
          <FeeSchedulePanel caseId={id} status={c.status} />

          {/* Off-platform assets */}
          <HeldAwayPanel caseId={id} status={c.status} />

          {/* Onboarding-stage agents */}
          <CaseAgents
            c={c}
            busy={busy}
            onRun={runCaseAgent}
          />

          {/* Parties & completeness gate */}
          <Parties caseId={id} status={c.status} />

          {/* Transfer tracking */}
          <TransfersPanel caseId={id} />
        </div>

        {/* Right column */}
        <div className="space-y-5">
          {/* CIP identity verification */}
          <CipCard cip={c} onRun={runCip} busy={busy === "cip"} />

          {/* Custodian single-keying */}
          <CustodianCard c={c} onPush={pushToCustodian} busy={busy === "custodian"} />

          {/* AML risk tier */}
          {c.aml_risk_tier && (
            <Card className={`border ${AML_TIER_STYLE[c.aml_risk_tier] || ""}`}>
              <div className="font-semibold text-ink mb-2 flex items-center gap-2">
                <Activity size={16} /> AML customer risk rating
              </div>
              <div className="flex items-center gap-3">
                <span className={`text-lg font-bold uppercase tracking-wide ${c.aml_risk_tier === "high" ? "text-crit" : c.aml_risk_tier === "medium" ? "text-warn" : "text-ok"}`}>
                  {c.aml_risk_tier}
                </span>
                {c.aml_risk_score != null && <span className="text-xs text-ink-muted">Score: {c.aml_risk_score}/100</span>}
              </div>
              {c.edd_status && (
                <div className={`mt-2 text-xs font-medium ${EDD_LABELS[c.edd_status]?.cls || "text-ink-muted"}`}>
                  {EDD_LABELS[c.edd_status]?.label || titleCase(c.edd_status)}
                </div>
              )}
            </Card>
          )}

          {/* AML / CFT screening — disposition log */}
          <Card>
            <div className="font-semibold text-ink mb-3 flex items-center gap-2">
              {screening.status === "clear" ? <ShieldCheck size={17} className="text-ok" /> : <ShieldAlert size={17} className="text-warn" />}
              AML / CFT screening
            </div>
            {screening.status && (
              <>
                <div className="text-sm mb-2">
                  Status: <span className={screening.status === "clear" ? "text-ok font-medium" : screening.status === "blocked" ? "text-crit font-medium" : "text-warn font-medium"}>{titleCase(screening.status)}</span>
                  <span className="text-ink-muted"> · {screening.provider}</span>
                </div>
                {allHits.length ? (
                  <div className="space-y-2">
                    {allHits.map((h: any, i: number) => (
                      <div key={i} className="rounded-lg border border-border-soft p-2.5">
                        <div className="flex items-center justify-between">
                          <span className="text-sm font-medium text-ink">{h.matched_name}</span>
                          <SeverityBadge severity={h.severity} />
                        </div>
                        <div className="text-xs text-ink-muted mt-0.5">{titleCase(h.category)} · {h.country} · match {Math.round(h.score * 100)}%</div>
                        <div className="text-xs text-ink-soft mt-1">{h.note}</div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="text-sm text-ok">No watchlist hits.</div>
                )}
              </>
            )}

            {/* Per-party log from the PEP screener. Rendered independently of the
                case-level `screening` blob, which only the main onboarding agent writes —
                nesting it there hid the log whenever the screener ran on its own. */}
            {c.screening_log?.length > 0 && (
              <div className={screening.status ? "mt-3 pt-3 border-t border-border-soft" : ""}>
                <div className="text-xs font-semibold text-ink-muted mb-2 uppercase tracking-wide">
                  Per-party disposition log
                </div>
                <div className="space-y-2">
                  {c.screening_log.map((entry: any, i: number) => (
                    <div key={i} className="rounded-lg bg-paper p-2 text-xs">
                      <div className="flex items-center justify-between">
                        <span className="font-medium text-ink">{entry.party}</span>
                        <span className={entry.status === "clear" ? "text-ok" : entry.status === "blocked" ? "text-crit" : "text-warn"}>{titleCase(entry.status)}</span>
                      </div>
                      {entry.hits?.length > 0 && (
                        <div className="text-warn mt-0.5">
                          {entry.hits.length} {entry.hits.length === 1 ? "hit" : "hits"} · {entry.hits.map((h: any) => titleCase(h.category)).join(", ")}
                        </div>
                      )}
                      {entry.disposition_note && <div className="text-ink-muted mt-0.5">{entry.disposition_note}</div>}
                      {entry.screened_at && <div className="text-ink-faint mt-0.5">{new Date(entry.screened_at).toLocaleDateString(firmLocale())}</div>}
                    </div>
                  ))}
                </div>
              </div>
            )}

            {!screening.status && !c.screening_log?.length && (
              <div className="text-sm text-ink-muted">Run the agent to screen the applicant and associated parties.</div>
            )}
          </Card>

          {/* Exceptions */}
          {c.exceptions?.length > 0 && (
            <Card className="border-warn-soft">
              <div className="font-semibold text-ink mb-2">Exceptions for compliance</div>
              <ul className="space-y-1.5">
                {c.exceptions.map((e: string, i: number) => (
                  <li key={i} className="text-sm text-ink-soft flex gap-2"><span className="text-warn">⚠</span> {e}</li>
                ))}
              </ul>
            </Card>
          )}

          {/* Disclosure delivery */}
          <DisclosureTracker caseId={id} status={c.status} />

          {/* Activation gates + decision */}
          <ActivationGates
            caseId={id}
            activated={c.status === "approved"}
            canDecide={!!canDecide}
            busy={busy}
            onApprove={() => decide("approve")}
            onDismiss={() => decide("dismiss", "Escalated / not proceeding")}
          />
        </div>
      </div>
    </div>
  );
}

/**
 * Track A steps 1, 3 and 5 — engagement definition, advisory agreement, IPS acceptance.
 *
 * The engagement type decides which "hat" the account sits under, which drives every
 * downstream disclosure. The agreement models an e-signature envelope lifecycle without a
 * provider, so swapping in DocuSign later means populating the envelope id rather than
 * reshaping anything. IPS acceptance is deliberately separate from the agent's proposal:
 * drafting is automated, accepting is a human act with a name on it.
 */
function TrackAPanel({ c, caseId, onChanged }: { c: any; caseId: string; onChanged: () => void }) {
  const { data: types } = useApi<any[]>("/api/onboarding/engagement-types");
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [eng, setEng] = useState(c.engagement_type || "");
  const isClosed = c.status === "approved" || c.status === "rejected";

  async function call(label: string, path: string, body: any, method?: string) {
    setBusy(label); setErr(null);
    try { await api(path, { method, body }); await onChanged(); }
    catch (e: any) { setErr(e.message); } finally { setBusy(null); }
  }

  const step = (done: boolean, label: string, detail: string, action?: React.ReactNode) => (
    <div className="flex items-start gap-2 py-2 border-b border-border-soft last:border-0">
      {done
        ? <CheckCircle2 size={14} className="text-ok mt-0.5 shrink-0" aria-hidden="true" />
        : <AlertTriangle size={14} className="text-warn mt-0.5 shrink-0" aria-hidden="true" />}
      <div className="min-w-0 flex-1">
        <div className="text-xs text-ink">{label}</div>
        <div className="text-[11px] text-ink-muted leading-snug">{detail}</div>
      </div>
      {!isClosed && action}
    </div>
  );

  return (
    <Card>
      <div className="font-semibold text-ink mb-1 flex items-center gap-2">
        <ClipboardList size={16} className="text-ink-muted" /> Agreements
        <span className="text-[10px] text-ink-muted font-normal">Track A</span>
      </div>
      {err && <div className="text-xs text-crit bg-crit-bg rounded-lg px-2.5 py-1.5 mb-2" role="alert">{err}</div>}

      {step(
        !!c.engagement_type,
        "Engagement type",
        c.engagement_type
          ? `${titleCase(c.engagement_type.replace(/_/g, " "))}${c.discretion_granted ? " · discretion granted" : ""}`
          : "Drives which disclosures are required.",
        !c.engagement_type ? (
          <div className="flex gap-1.5 shrink-0">
            <select className="input text-[11px] py-1 w-40" value={eng} aria-label="Engagement type"
                    onChange={(e) => setEng(e.target.value)}>
              <option value="">Select…</option>
              {(types || []).map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
            </select>
            <button className="btn-outline text-[10px] py-1 px-2" disabled={!eng || busy === "eng"}
                    onClick={() => call("eng", `/api/onboarding/cases/${caseId}/engagement`,
                                        { engagement_type: eng, discretion_granted: eng === "discretionary_advisory" }, "PUT")}>
              Set
            </button>
          </div>
        ) : undefined,
      )}

      {step(
        c.agreement_status === "signed",
        "Advisory agreement",
        c.agreement_status === "signed"
          ? `Signed${c.agreement_signed_at ? ` ${new Date(c.agreement_signed_at).toLocaleDateString(firmLocale())}` : ""}${c.agreement_envelope_id ? ` · ${c.agreement_envelope_id}` : ""}`
          : `Status: ${c.agreement_status || "not started"}.`,
        c.agreement_status !== "signed" ? (
          <button className="btn-outline text-[10px] py-1 px-2 shrink-0" disabled={!!busy}
                  onClick={() => call("agr", `/api/onboarding/cases/${caseId}/agreement`,
                                      { action: c.agreement_status === "sent" ? "sign" : "send" })}>
            {busy === "agr" ? "…" : c.agreement_status === "sent" ? "Mark signed" : "Send"}
          </button>
        ) : undefined,
      )}

      {step(
        !!c.ips_accepted_at,
        "IPS accepted",
        c.ips_accepted_at
          ? `Accepted by ${c.ips_accepted_by} on ${new Date(c.ips_accepted_at).toLocaleDateString(firmLocale())}`
          : c.proposal?.mandate ? "Proposal drafted — awaiting acceptance." : "No proposal yet — run the onboarding agent.",
        !c.ips_accepted_at && c.proposal?.mandate ? (
          <button className="btn-outline text-[10px] py-1 px-2 shrink-0" disabled={!!busy}
                  onClick={() => call("ips", `/api/onboarding/cases/${caseId}/ips/accept`, {})}>
            {busy === "ips" ? "…" : "Accept"}
          </button>
        ) : undefined,
      )}
    </Card>
  );
}

/**
 * Off-platform assets (L200 §5).
 *
 * Tri-state on purpose: never asked is not the same as asked and none. Advice given
 * without knowing what a client holds elsewhere is advice on a partial balance sheet, so
 * only an explicit declaration satisfies the control.
 */
function HeldAwayPanel({ caseId, status }: { caseId: string; status: string }) {
  const { data, loading, error, refetch } = useApi<any>(`/api/onboarding/cases/${caseId}/held-away`, [caseId]);
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState({ institution: "", account_type: "brokerage", approx_value: "", will_transfer: false });
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const isClosed = status === "approved" || status === "rejected";
  const captured = (data?.assets?.length ?? 0) > 0 || data?.none_declared;

  async function add() {
    if (!form.institution.trim()) return;
    setBusy("add"); setErr(null);
    try {
      await api(`/api/onboarding/cases/${caseId}/held-away`, {
        body: { ...form, approx_value: form.approx_value ? parseFloat(form.approx_value) : null },
      });
      setForm({ institution: "", account_type: "brokerage", approx_value: "", will_transfer: false });
      setAdding(false);
      await refetch();
    } catch (e: any) { setErr(e.message); } finally { setBusy(null); }
  }

  return (
    <Card className={!captured ? "border-warn-soft" : undefined}>
      <div className="font-semibold text-ink mb-1 flex items-center gap-2 flex-wrap">
        <Building2 size={16} className="text-ink-muted" /> Off-platform assets
        {data && (
          <span className={`chip ml-auto ${captured ? "bg-ok-bg text-ok" : "bg-warn-bg text-warn"}`}>
            {data.assets.length ? `${data.assets.length} held away` : data.none_declared ? "None declared" : "Not asked"}
          </span>
        )}
      </div>
      {err && <div className="text-xs text-crit bg-crit-bg rounded-lg px-2.5 py-1.5 mb-2" role="alert">{err}</div>}

      {loading ? <Spinner label="Loading…" />
        : error ? <ErrorState what="held-away assets" message={error} onRetry={refetch} />
        : (
          <>
            {data.assets.length > 0 && (
              <div className="space-y-1.5 mb-2">
                {data.assets.map((a: any) => (
                  <div key={a.id} className="rounded-lg border border-border-soft p-2 flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0 flex-1">
                      <div className="text-sm text-ink">{a.institution}</div>
                      <div className="text-[11px] text-ink-muted">
                        {titleCase(a.account_type || "—")}
                        {a.approx_value != null && ` · ${money(a.approx_value, a.currency)}`}
                        {a.will_transfer && " · to transfer"}
                      </div>
                    </div>
                    {!isClosed && (
                      <RemoveWithReason label={`Remove ${a.institution}`} testId="remove-held-away"
                        onRemove={async (reason) => { await api(`/api/onboarding/cases/${caseId}/held-away/${a.id}`, { method: "DELETE", body: { reason } }); await refetch(); }} />
                    )}
                  </div>
                ))}
                <div className="text-[11px] text-ink-muted text-right tabular-nums">
                  Total {money(data.total_value)}
                </div>
              </div>
            )}

            {!isClosed && (adding ? (
              <div className="rounded-xl border border-border-soft p-3 space-y-2 bg-paper">
                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label className="label text-[10px]" htmlFor="ha-inst">Institution</label>
                    <input id="ha-inst" className="input text-xs" value={form.institution}
                           onChange={(e) => setForm({ ...form, institution: e.target.value })} />
                  </div>
                  <div>
                    <label className="label text-[10px]" htmlFor="ha-type">Type</label>
                    <select id="ha-type" className="input text-xs" value={form.account_type}
                            onChange={(e) => setForm({ ...form, account_type: e.target.value })}>
                      {["brokerage", "pension", "property", "private_equity", "cash", "other"].map((t) =>
                        <option key={t} value={t}>{titleCase(t)}</option>)}
                    </select>
                  </div>
                </div>
                <div className="flex items-end gap-2">
                  <div className="flex-1">
                    <label className="label text-[10px]" htmlFor="ha-val">Approx value</label>
                    <input id="ha-val" className="input text-xs" value={form.approx_value}
                           onChange={(e) => setForm({ ...form, approx_value: e.target.value })} />
                  </div>
                  <label className="flex items-center gap-1.5 pb-2 text-[10px] text-ink-muted whitespace-nowrap">
                    <input type="checkbox" className="h-3 w-3" checked={form.will_transfer}
                           onChange={(e) => setForm({ ...form, will_transfer: e.target.checked })} />
                    Will transfer
                  </label>
                  <div className="flex gap-2">
                    <button className="btn-ghost text-xs" onClick={() => setAdding(false)}>Cancel</button>
                    <button className="btn-primary text-xs" disabled={busy === "add"} onClick={add}>Add</button>
                  </div>
                </div>
              </div>
            ) : (
              <div className="flex gap-2">
                <button className="btn-outline text-xs" onClick={() => setAdding(true)}>
                  <Plus size={12} /> Add holding
                </button>
                {!data.assets.length && !data.none_declared && (
                  <button className="btn-outline text-xs" disabled={busy === "none"}
                          onClick={async () => {
                            setBusy("none");
                            try { await api(`/api/onboarding/cases/${caseId}/held-away/declare-none`, { body: {} }); await refetch(); }
                            catch (e: any) { setErr(e.message); } finally { setBusy(null); }
                          }}>
                    Client holds none
                  </button>
                )}
              </div>
            ))}
          </>
        )}
    </Card>
  );
}

/**
 * Fee schedule under maker/checker (L200 Track A step 2).
 *
 * The schedule is chosen from the firm's library rather than typed, the fee it implies is
 * computed and shown before anyone signs off, and confirmation is a separate act by a
 * different person. L200's failure mode here is "fee schedule mis-set at onboarding ->
 * overbilling -> client reimbursements, enforcement".
 */
function FeeSchedulePanel({ caseId, status }: { caseId: string; status: string }) {
  const { data, loading, error, refetch } = useApi<any>(`/api/onboarding/cases/${caseId}/fee`, [caseId]);
  const { data: library } = useApi<any[]>("/api/onboarding/fee-schedules");
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState({ fee_schedule_id: "", billing_method: "arrears", billing_frequency: "quarterly", householding: false, billable_aum: "" });
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const isClosed = status === "approved" || status === "rejected";

  async function assign() {
    if (!form.fee_schedule_id) return;
    setBusy("assign"); setErr(null);
    try {
      await api(`/api/onboarding/cases/${caseId}/fee`, {
        method: "PUT",
        body: {
          fee_schedule_id: form.fee_schedule_id,
          billing_method: form.billing_method,
          billing_frequency: form.billing_frequency,
          householding: form.householding,
          billable_aum: form.billable_aum ? parseFloat(form.billable_aum) : null,
        },
      });
      setEditing(false);
      await refetch();
    } catch (e: any) { setErr(e.message); } finally { setBusy(null); }
  }

  async function confirm() {
    setBusy("confirm"); setErr(null);
    try {
      await api(`/api/onboarding/cases/${caseId}/fee/confirm`, { body: {} });
      await refetch();
    } catch (e: any) { setErr(e.message); } finally { setBusy(null); }
  }

  const calc = data?.calculation;
  return (
    <Card className={data && !data.confirmed ? "border-warn-soft" : undefined}>
      <div className="font-semibold text-ink mb-1 flex items-center gap-2 flex-wrap">
        <Wallet size={16} className="text-ink-muted" /> Fee schedule
        <span className="text-[10px] text-ink-muted font-normal">maker / checker</span>
        {data && (
          <span className={`chip ml-auto ${data.confirmed ? "bg-ok-bg text-ok" : "bg-warn-bg text-warn"}`}>
            {data.confirmed ? "Confirmed" : data.assigned ? "Awaiting check" : "Not set"}
          </span>
        )}
      </div>

      {err && <div className="text-xs text-crit bg-crit-bg rounded-lg px-2.5 py-1.5 mb-2" role="alert">{err}</div>}

      {loading ? (
        <Spinner label="Loading fee schedule…" />
      ) : error ? (
        <ErrorState what="the fee schedule" message={error} onRetry={refetch} />
      ) : (
        <>
          {data.assigned ? (
            <>
              <div className="text-sm text-ink">{data.schedule.name}</div>
              <div className="text-[11px] text-ink-muted">
                {titleCase(data.billing_method || "—")} · {titleCase(data.billing_frequency || "—")}
                {data.householding ? " · householded" : ""}
              </div>

              {calc?.annual_fee != null && (
                <div className="rounded-lg bg-paper border border-border-soft p-2.5 mt-2">
                  <div className="flex items-baseline justify-between">
                    <span className="text-lg font-semibold text-ink tabular-nums">
                      {money(calc.annual_fee, calc.currency)}
                      <span className="text-xs font-normal text-ink-muted">/yr</span>
                    </span>
                    <span className="text-xs text-ink-muted tabular-nums">{calc.effective_bps} bps effective</span>
                  </div>
                  <div className="mt-1.5 space-y-0.5">
                    {calc.breakdown.map((b: any, i: number) => (
                      <div key={i} className="flex justify-between text-[11px] text-ink-muted">
                        <span>{b.band}</span>
                        <span className="tabular-nums">{money(b.amount, calc.currency)}</span>
                      </div>
                    ))}
                  </div>
                  <div className="text-[10px] text-ink-faint mt-1.5">
                    On {money(data.billable_aum, calc.currency)} billable AUM
                  </div>
                </div>
              )}

              {data.problems?.length > 0 && (
                <div className="mt-2 space-y-1">
                  {data.problems.map((p: string, i: number) => (
                    <div key={i} className="text-[11px] text-warn flex gap-1.5">
                      <AlertTriangle size={11} className="mt-0.5 shrink-0" />{p}
                    </div>
                  ))}
                </div>
              )}

              <div className="text-[10px] text-ink-faint mt-2 leading-relaxed">
                Set by {data.set_by} {data.set_at && `on ${new Date(data.set_at).toLocaleDateString(firmLocale())}`}
                {data.confirmed && (
                  <><br />Confirmed by {data.confirmed_by} on {new Date(data.confirmed_at).toLocaleDateString(firmLocale())}</>
                )}
              </div>

              {!isClosed && !data.confirmed && (
                <button className="btn-primary text-xs w-full mt-2" disabled={busy === "confirm"} onClick={confirm}>
                  <Check size={12} /> {busy === "confirm" ? "Confirming…" : "Confirm fee schedule"}
                </button>
              )}
              {!isClosed && (
                <button className="btn-outline text-xs w-full mt-1.5" onClick={() => setEditing(!editing)}>
                  {data.confirmed ? "Reassign (clears confirmation)" : "Change"}
                </button>
              )}
            </>
          ) : (
            <div className="text-sm text-ink-muted mb-2">
              No fee schedule assigned. Errors set here surface later as billing exceptions.
            </div>
          )}

          {(editing || !data.assigned) && !isClosed && (
            <div className="rounded-xl border border-border-soft p-3 mt-2 space-y-2 bg-paper">
              <div>
                <label className="label text-[10px]" htmlFor="fee-sched">Schedule</label>
                <select id="fee-sched" className="input text-xs" value={form.fee_schedule_id}
                        onChange={(e) => setForm({ ...form, fee_schedule_id: e.target.value })}>
                  <option value="">Select…</option>
                  {(library || []).map((f) => <option key={f.id} value={f.id}>{f.code} — {f.name}</option>)}
                </select>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="label text-[10px]" htmlFor="fee-method">Billing</label>
                  <select id="fee-method" className="input text-xs" value={form.billing_method}
                          onChange={(e) => setForm({ ...form, billing_method: e.target.value })}>
                    <option value="arrears">In arrears</option>
                    <option value="advance">In advance</option>
                  </select>
                </div>
                <div>
                  <label className="label text-[10px]" htmlFor="fee-freq">Frequency</label>
                  <select id="fee-freq" className="input text-xs" value={form.billing_frequency}
                          onChange={(e) => setForm({ ...form, billing_frequency: e.target.value })}>
                    <option value="quarterly">Quarterly</option>
                    <option value="monthly">Monthly</option>
                    <option value="annually">Annually</option>
                  </select>
                </div>
              </div>
              <div className="flex items-end gap-2">
                <div className="flex-1">
                  <label className="label text-[10px]" htmlFor="fee-aum">Billable AUM</label>
                  <input id="fee-aum" className="input text-xs" value={form.billable_aum}
                         onChange={(e) => setForm({ ...form, billable_aum: e.target.value })} placeholder="1850000" />
                </div>
                <label className="flex items-center gap-1.5 pb-2 text-[10px] text-ink-muted whitespace-nowrap">
                  <input type="checkbox" className="h-3 w-3" checked={form.householding}
                         onChange={(e) => setForm({ ...form, householding: e.target.checked })} />
                  Household
                </label>
              </div>
              <div className="flex justify-end gap-2">
                <button className="btn-ghost text-xs" onClick={() => setEditing(false)}>Cancel</button>
                <button className="btn-primary text-xs" disabled={busy === "assign" || !form.fee_schedule_id} onClick={assign}>
                  {busy === "assign" ? "Saving…" : "Set fee schedule"}
                </button>
              </div>
            </div>
          )}
        </>
      )}
    </Card>
  );
}

const GATE_MARK: Record<string, { icon: any; cls: string }> = {
  pass: { icon: CheckCircle2, cls: "text-ok" },
  fail: { icon: AlertTriangle, cls: "text-crit" },
  warn: { icon: AlertTriangle, cls: "text-warn" },
  "n/a": { icon: CheckCircle2, cls: "text-ink-faint" },
};

/**
 * What must be true before the account can be activated.
 *
 * The gate list is both the control and its own explanation: the same evaluation runs
 * server-side in the agent's act(), so a disabled button here can never disagree with what
 * the server will do. Previously "Approve & materialise" could be pressed on a case with
 * no disclosures delivered, unscreened parties and no identity verification — because
 * nothing checked.
 */
function ActivationGates({
  caseId, activated, canDecide, busy, onApprove, onDismiss,
}: {
  caseId: string;
  activated: boolean;
  canDecide: boolean;
  busy: string | null;
  onApprove: () => void;
  onDismiss: () => void;
}) {
  const { data, loading, error, refetch } = useApi<any>(`/api/onboarding/cases/${caseId}/gates`, [caseId]);
  // An activated account blocks nothing: a gate that does not pass now is a record that is not on file.
  const blocked = !activated && data?.blocks_activation;
  const missing = activated ? (data?.blocking?.length ?? 0) : 0;

  return (
    <Card className={blocked ? "border-crit-soft" : missing ? "" : "border-ok-soft"}>
      <div className="font-semibold text-ink mb-1 flex items-center gap-2 flex-wrap">
        <ShieldCheck size={16} className={blocked ? "text-crit" : missing ? "text-ink-muted" : "text-ok"} />
        {activated ? "Activation records" : "Activation gates"}
        {data && (
          <span className={`chip ml-auto ${blocked ? "bg-crit-bg text-crit" : missing ? "bg-border-soft text-ink-muted" : "bg-ok-bg text-ok"}`}>
            {data.passed}/{data.total}
          </span>
        )}
      </div>
      <p className="text-xs text-ink-muted mb-3">
        {missing ? `Activated · ${missing} record(s) not on file` : data?.summary || "Checking…"}
      </p>

      {loading ? (
        <Spinner label="Evaluating gates…" />
      ) : error ? (
        <ErrorState what="activation gates" message={error} onRetry={refetch} />
      ) : (
        <>
          <ul className="space-y-1.5 mb-3">
            {(data.gates || []).map((g: any) => {
              const m = activated && g.state === "fail" ? { ...GATE_MARK.fail, cls: "text-ink-muted" } : GATE_MARK[g.state] || GATE_MARK["n/a"];
              const Icon = m.icon;
              return (
                <li key={g.key} className="flex items-start gap-2">
                  <Icon size={13} className={`${m.cls} mt-0.5 shrink-0`} aria-hidden="true" />
                  <div className="min-w-0">
                    <div className={`text-xs ${g.state === "n/a" ? "text-ink-faint" : "text-ink"}`}>
                      {g.label}
                      {g.blocks && (activated
                        ? <span className="chip bg-border-soft text-ink-muted ml-1.5 text-[9px]">Not on file</span>
                        : <span className="chip bg-crit-bg text-crit ml-1.5 text-[9px]">Blocks</span>)}
                    </div>
                    <div className="text-[11px] text-ink-muted leading-snug">{g.detail}</div>
                  </div>
                </li>
              );
            })}
          </ul>

          {canDecide ? (
            <div className="pt-3 border-t border-border-soft flex flex-col gap-2">
              <button
                className="btn-primary"
                disabled={!!busy || blocked}
                title={blocked ? data.summary : undefined}
                onClick={onApprove}
              >
                <Check size={15} /> Approve &amp; materialise
              </button>
              {blocked && (
                <p className="text-[11px] text-crit text-center">
                  Clear the blocking gates first.
                </p>
              )}
              <button className="btn-outline" disabled={!!busy} onClick={onDismiss}>
                <X size={15} /> Dismiss
              </button>
            </div>
          ) : (
            <div className="pt-3 border-t border-border-soft text-[11px] text-ink-muted">
              Run the onboarding agent to produce a recommendation for sign-off.
            </div>
          )}
        </>
      )}
    </Card>
  );
}

const TRACK_STATE_STYLE: Record<string, { bar: string; chip: string; label: string }> = {
  complete:         { bar: "bg-ok", chip: "bg-ok-bg text-ok", label: "Complete" },
  in_progress:      { bar: "bg-info", chip: "bg-border-soft text-ink", label: "In progress" },
  blocked:          { bar: "bg-crit", chip: "bg-crit-bg text-crit", label: "Blocked" },
  waiting_external: { bar: "bg-warn", chip: "bg-warn-bg text-warn", label: "Waiting" },
  not_started:      { bar: "bg-border", chip: "bg-border-soft text-ink-muted", label: "Not started" },
  not_on_file:      { bar: "bg-border", chip: "bg-border-soft text-ink-muted", label: "Not on file" },
};

/**
 * The four tracks, side by side.
 *
 * Replaces reading a single status as if onboarding were linear. A case is normally
 * agreement-in-progress, documents-incomplete, EDD-pending and unfunded all at once —
 * this shows that, and names who owns the thing that is actually holding it up.
 */
function TrackStrip({ t }: { t: any }) {
  return (
    <Card className={`mb-5 ${t.blocked_tracks?.length ? "border-crit-soft" : ""}`}>
      <div className="flex items-center gap-2 mb-3 flex-wrap">
        <span className="text-sm font-semibold text-ink">{t.position}</span>
        {t.owner && <span className="chip bg-border-soft text-ink-muted">Owner: {titleCase(t.owner)}</span>}
        {t.ready_to_activate && (
          <span className="chip bg-ok-bg text-ok flex items-center gap-1">
            <CheckCircle2 size={11} /> Ready to activate
          </span>
        )}
        {t.next_action && (
          <span className="text-xs text-ink-soft ml-auto">Next: {t.next_action}</span>
        )}
      </div>
      <div className="grid cq-sm:grid-cols-2 cq-lg:grid-cols-4 gap-3">
        {t.tracks.map((tr: any) => {
          const st = TRACK_STATE_STYLE[tr.state] || TRACK_STATE_STYLE.not_started;
          return (
            <div key={tr.code}>
              <div className={`h-1.5 rounded-full ${st.bar} mb-2`} />
              <div className="flex items-center gap-1.5 flex-wrap">
                <span className="font-mono text-[10px] text-ink-faint">{tr.code}</span>
                <span className="text-xs font-medium text-ink">{tr.label}</span>
              </div>
              <div className="mt-1">
                <span className={`chip text-[10px] ${st.chip}`}>{st.label}</span>
              </div>
              <div className="text-[11px] text-ink-muted mt-1.5 leading-snug">{tr.detail}</div>
              <div className="text-[10px] text-ink-faint mt-1">{tr.owner_label}</div>
            </div>
          );
        })}
      </div>
    </Card>
  );
}

function Row({ k, v }: { k: string; v: any }) {
  return <div className="flex justify-between gap-2 py-0.5"><span className="text-ink-muted">{k}</span><span className="text-ink-soft font-medium">{v}</span></div>;
}

const ROLLOVER_TYPES = new Set(["employer_rollover", "traditional_ira", "roth_ira"]);

/**
 * The onboarding-stage agents, runnable per case.
 *
 * These exist in the agent registry but had no endpoint and no trigger, so the fields they
 * populate — readiness_score, screening_log, aml_risk_tier, edd_status, pte_status — were
 * null on every case and the panels that render them never appeared.
 */
function CaseAgents({
  c, busy, onRun,
}: {
  c: any;
  busy: string | null;
  onRun: (slug: string) => void;
}) {
  const isClosed = c.status === "approved" || c.status === "rejected";

  const agents = [
    {
      slug: "nigo_prevention",
      name: "NIGO Prevention",
      blurb: "Pre-submission check — scores readiness and itemises what would cause a reject.",
      done: c.readiness_score != null,
      doneLabel: c.readiness_score != null ? `Readiness ${c.readiness_score}/100` : null,
    },
    {
      slug: "adverse_media_pep",
      name: "Adverse Media & PEP Screener",
      blurb: "Screens every party — applicant, trustees, beneficial owners — with a disposition log.",
      done: (c.screening_log?.length ?? 0) > 0,
      doneLabel: c.screening_log?.length ? `${c.screening_log.length} parties screened` : null,
    },
    {
      slug: "edd_sow_narrator",
      name: "EDD Source-of-Wealth Narrator",
      blurb: "Drafts the source-of-wealth memo required for medium and high-risk customers.",
      done: !!c.proposal?.edd_memo,
      doneLabel: c.proposal?.edd_memo ? "Memo drafted" : null,
      // The agent itself bails unless the tier is medium/high.
      note: !c.aml_risk_tier ? "Needs an AML risk tier first" : null,
    },
    {
      slug: "rollover_pte_documenter",
      name: "Rollover PTE 2020-02 Documenter",
      blurb: "Generates the DOL best-interest rationale memo for rollover registrations.",
      done: !!c.proposal?.pte_2020_02_memo,
      doneLabel: c.pte_status ? titleCase(c.pte_status) : null,
      hidden: !ROLLOVER_TYPES.has(c.registration_type),
    },
  ].filter((a) => !a.hidden);

  return (
    <Card>
      <div className="font-semibold text-ink mb-1 flex items-center gap-2">
        <Activity size={16} className="text-ink-muted" /> Onboarding agents
      </div>
      <div className="space-y-2 mt-3">
        {agents.map((a) => (
          <div key={a.slug} className="rounded-xl border border-border-soft p-3">
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <div className="text-sm font-medium text-ink flex items-center gap-2 flex-wrap" title={a.blurb}>
                  {a.name}
                  {a.done && a.doneLabel && (
                    <span className="chip bg-ok-bg text-ok">{a.doneLabel}</span>
                  )}
                </div>
                {a.note && (
                  <div className="text-xs text-warn mt-1 flex items-center gap-1">
                    <AlertTriangle size={10} /> {a.note}
                  </div>
                )}
              </div>
              <button
                className="btn-outline text-xs shrink-0"
                disabled={busy === a.slug || isClosed}
                aria-label={`Run ${a.name}`}
                onClick={() => onRun(a.slug)}
              >
                <Play size={12} />
                {busy === a.slug ? "Running…" : a.done ? "Re-run" : "Run"}
              </button>
            </div>
          </div>
        ))}
      </div>
    </Card>
  );
}

const SCREEN_STYLE: Record<string, string> = {
  clear: "bg-ok-bg text-ok",
  review: "bg-warn-bg text-warn",
  blocked: "bg-crit-bg text-crit",
  not_screened: "bg-border-soft text-ink-muted",
};

/**
 * Every party on the account, and the completeness gate over them.
 *
 * Replaces the beneficial-owners-only panel. L200's control for the sanctions-breach
 * failure mode is "every role on the account must have a screened identity record" — which
 * requires every role to be modelled, not just 25%+ owners. Beneficial ownership is now a
 * role here rather than a separate concept.
 */
function Parties({ caseId, status }: { caseId: string; status: string }) {
  const { data, loading, error, refetch } = useApi<any>(`/api/onboarding/cases/${caseId}/parties`, [caseId]);
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState({ role: "owner", legal_name: "", father_name: "", ownership_pct: "", is_control_person: false });
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const isClosed = status === "approved" || status === "rejected";
  const gate = data?.completeness;

  async function add() {
    if (!form.legal_name.trim()) return;
    setBusy("add"); setErr(null);
    try {
      await api(`/api/onboarding/cases/${caseId}/parties`, {
        body: {
          role: form.role, legal_name: form.legal_name.trim(),
          ownership_pct: form.ownership_pct ? parseFloat(form.ownership_pct) : null,
          is_control_person: form.is_control_person, father_name: form.father_name.trim() || null,
        },
      });
      setForm({ role: "owner", legal_name: "", father_name: "", ownership_pct: "", is_control_person: false });
      setAdding(false);
      await refetch();
    } catch (e: any) { setErr(e.message); } finally { setBusy(null); }
  }

  async function remove(partyId: string, reason: string) {
    setErr(null);
    await api(`/api/onboarding/cases/${caseId}/parties/${partyId}`, { method: "DELETE", body: { reason } });
    await refetch();
  }

  return (
    <Card className={gate?.blocks_activation ? "border-warn-soft" : undefined}>
      <div className="font-semibold text-ink mb-1 flex items-center gap-2 flex-wrap">
        <Users size={16} className="text-ink-muted" /> Parties
        <span className="text-[10px] text-ink-muted font-normal">every role must be screened</span>
        {gate && (
          <span className={`chip ml-auto ${gate.blocks_activation ? "bg-warn-bg text-warn" : "bg-ok-bg text-ok"}`}>
            {gate.screened_count}/{data.parties.length} screened
          </span>
        )}
      </div>

      {err && <div className="text-xs text-crit bg-crit-bg rounded-lg px-2.5 py-1.5 mb-2" role="alert">{err}</div>}

      {loading ? (
        <Spinner label="Loading parties…" />
      ) : error ? (
        <ErrorState what="parties" message={error} onRetry={refetch} />
      ) : (
        <>
          <div className="space-y-2 mb-3">
            {(data.parties || []).map((p: any) => (
              <div key={p.id} className="rounded-lg border border-border-soft p-2.5 flex flex-wrap items-start justify-between gap-2">
                <div className="min-w-0 flex-1">
                  <div className="text-sm font-medium text-ink flex items-center gap-1.5 flex-wrap">
                    {p.legal_name}
                    <span className="chip bg-border-soft text-ink-muted text-[10px]">{p.role_label}</span>
                    {p.is_control_person && <span className="chip bg-border-soft text-ink-muted text-[10px]">Control</span>}
                  </div>
                  <div className="flex items-center gap-1.5 mt-1 flex-wrap">
                    <span className={`chip text-[10px] ${SCREEN_STYLE[p.screening_status] || SCREEN_STYLE.not_screened}`}>
                      {p.screening_status === "not_screened" ? "Not screened" : titleCase(p.screening_status)}
                      {p.screening_hits?.length > 0 && ` · ${p.screening_hits.length} hit`}
                    </span>
                    {p.ownership_pct != null && (
                      <span className="text-[10px] text-ink-muted">{p.ownership_pct}% ownership</span>
                    )}
                    {p.father_name && <span className="text-[10px] text-ink-muted">father {p.father_name}</span>}
                    {p.screened_at && (
                      <span className="text-[10px] text-ink-faint">{new Date(p.screened_at).toLocaleDateString(firmLocale())}</span>
                    )}
                  </div>
                </div>
                {!isClosed && (
                  <RemoveWithReason label={`Remove ${p.legal_name} from this case`} testId="remove-party"
                    onRemove={(reason) => remove(p.id, reason)} />
                )}
              </div>
            ))}
            {!data.parties?.length && <div className="text-xs text-ink-muted">No parties recorded yet.</div>}
          </div>

          {/* The gate — what still stands between this case and activation. */}
          {gate?.blocks_activation && (
            <div className="rounded-lg bg-warn-bg border border-warn-soft p-2.5 space-y-1.5 mb-3">
              {gate.role_gaps.map((g: any) => (
                <div key={g.role} className="text-xs text-warn flex gap-1.5">
                  <AlertTriangle size={11} className="mt-0.5 shrink-0" />
                  <span><strong>{g.label}</strong> required ({g.have}/{g.need}) — {g.why}</span>
                </div>
              ))}
              {gate.ownership_issues.map((o: any, i: number) => (
                <div key={i} className="text-xs text-warn flex gap-1.5">
                  <AlertTriangle size={11} className="mt-0.5 shrink-0" /><span>{o.detail}</span>
                </div>
              ))}
              {gate.unscreened.length > 0 && (
                <div className="text-xs text-warn flex gap-1.5">
                  <AlertTriangle size={11} className="mt-0.5 shrink-0" />
                  <span>
                    {gate.unscreened.length} party(ies) not screened — run the Adverse Media &amp; PEP Screener.
                  </span>
                </div>
              )}
            </div>
          )}

          {!isClosed && (
            adding ? (
              <div className="rounded-xl border border-border-soft p-3 space-y-2 bg-paper">
                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label className="label text-[10px]" htmlFor="p-role">Role</label>
                    <select id="p-role" className="input text-xs" value={form.role}
                            onChange={(e) => setForm({ ...form, role: e.target.value })}>
                      {(data.roles || []).map((r: any) => <option key={r.value} value={r.value}>{r.label}</option>)}
                    </select>
                  </div>
                  <div>
                    <label className="label text-[10px]" htmlFor="p-name">Full legal name</label>
                    <input id="p-name" className="input text-xs" value={form.legal_name}
                           onChange={(e) => setForm({ ...form, legal_name: e.target.value })} />
                  </div>
                </div>
                {inIndia() && (
                  <div>
                    <label className="label text-[10px]" htmlFor="p-father">Father&apos;s name</label>
                    <input id="p-father" className="input text-xs" value={form.father_name}
                           onChange={(e) => setForm({ ...form, father_name: e.target.value })} />
                  </div>
                )}
                <div className="flex items-end gap-2">
                  <div className="w-24">
                    <label className="label text-[10px]" htmlFor="p-pct">Ownership %</label>
                    <input id="p-pct" className="input text-xs" value={form.ownership_pct}
                           onChange={(e) => setForm({ ...form, ownership_pct: e.target.value })} placeholder={inIndia() ? "10" : "25"} />
                  </div>
                  <label className="flex items-center gap-1.5 pb-2 text-[10px] text-ink-muted">
                    <input type="checkbox" className="h-3 w-3" checked={form.is_control_person}
                           onChange={(e) => setForm({ ...form, is_control_person: e.target.checked })} />
                    Control person
                  </label>
                  <div className="ml-auto flex gap-2">
                    <button className="btn-ghost text-xs" onClick={() => setAdding(false)}>Cancel</button>
                    <button className="btn-primary text-xs" disabled={busy === "add"} onClick={add}>
                      {busy === "add" ? "Adding…" : "Add party"}
                    </button>
                  </div>
                </div>
              </div>
            ) : (
              <button className="btn-outline text-xs" onClick={() => setAdding(true)}>
                <Plus size={12} /> Add party
              </button>
            )
          )}
        </>
      )}
    </Card>
  );
}

const BO_ENTITY_TYPES = new Set(["trust", "entity_llc", "entity_corp", "entity_partnership"]);

function BeneficialOwners({ caseId, registrationType, status }: { caseId: string; registrationType?: string; status: string }) {
  const isEntity = registrationType && BO_ENTITY_TYPES.has(registrationType);
  const { data: bos, refetch } = useApi<any[]>(`/api/onboarding/cases/${caseId}/beneficial-owners`, [caseId]);
  const [form, setForm] = useState({ legal_name: "", ownership_pct: "", is_control_person: false });
  const [busy, setBusy] = useState(false);
  const isClosed = status === "approved" || status === "rejected";

  if (!isEntity) return null;

  const totalPct = (bos || []).reduce((s: number, b: any) => s + (b.ownership_pct || 0), 0);
  const hasControl = (bos || []).some((b: any) => b.is_control_person);

  async function addBO() {
    if (!form.legal_name) return;
    setBusy(true);
    try {
      await api(`/api/onboarding/cases/${caseId}/beneficial-owners`, {
        body: { legal_name: form.legal_name, ownership_pct: parseFloat(form.ownership_pct) || null, is_control_person: form.is_control_person },
      });
      setForm({ legal_name: "", ownership_pct: "", is_control_person: false });
      refetch();
    } finally { setBusy(false); }
  }

  async function removeBO(boId: string, reason: string) {
    await api(`/api/onboarding/cases/${caseId}/beneficial-owners/${boId}`, { method: "DELETE", body: { reason } });
    await refetch();
  }

  return (
    <Card>
      <div className="font-semibold text-ink mb-2 flex items-center gap-2">
        <Users size={16} className="text-ink-muted" /> Beneficial owners
        <span className="text-[10px] text-ink-muted font-normal ml-1">CDD Rule — 25%+ owners + control person</span>
        {totalPct > 0 && (
          <span className={`chip ml-auto ${Math.abs(totalPct - 100) < 1 ? "bg-ok-bg text-ok" : "bg-warn-bg text-warn"}`}>
            {totalPct.toFixed(0)}% total
          </span>
        )}
      </div>
      {!hasControl && (bos?.length ?? 0) > 0 && (
        <div className="text-xs text-warn mb-2 flex items-center gap-1"><AlertTriangle size={11} /> No control person designated yet.</div>
      )}
      <div className="space-y-2 mb-3">
        {(bos || []).map((b: any) => (
          <div key={b.id} className="rounded-lg border border-border-soft p-2.5 flex flex-wrap items-start justify-between gap-2">
            <div className="min-w-0 flex-1">
              <div className="text-sm font-medium text-ink">{b.legal_name}</div>
              <div className="text-xs text-ink-muted mt-0.5">
                {b.ownership_pct != null ? `${b.ownership_pct}% ownership` : "Ownership % not set"}
                {b.is_control_person && <span className="ml-2 chip bg-border-soft text-ink-muted">Control person</span>}
              </div>
            </div>
            {!isClosed && (
              <RemoveWithReason label={`Remove ${b.legal_name}`} testId="remove-beneficial-owner"
                onRemove={(reason) => removeBO(b.id, reason)} />
            )}
          </div>
        ))}
        {(bos?.length === 0) && <div className="text-xs text-ink-muted">No beneficial owners added yet.</div>}
      </div>
      {!isClosed && (
        <div className="flex gap-2 items-end">
          <div className="flex-1"><label className="label text-[10px]">Name</label>
            <input className="input text-xs" value={form.legal_name} onChange={(e) => setForm({ ...form, legal_name: e.target.value })} placeholder="Full legal name" />
          </div>
          <div className="w-20"><label className="label text-[10px]">Own%</label>
            <input className="input text-xs" value={form.ownership_pct} onChange={(e) => setForm({ ...form, ownership_pct: e.target.value })} placeholder="25" />
          </div>
          <div className="flex items-center gap-1 pb-1">
            <input type="checkbox" id="ctrl" className="h-3 w-3" checked={form.is_control_person} onChange={(e) => setForm({ ...form, is_control_person: e.target.checked })} />
            <label htmlFor="ctrl" className="text-[10px] text-ink-muted whitespace-nowrap">Control</label>
          </div>
          <button className="btn-outline text-xs h-8" disabled={busy} onClick={addBO}><Plus size={12} /></button>
        </div>
      )}
    </Card>
  );
}

const DELIVERY_METHODS = [
  { value: "email", label: "Email" },
  { value: "portal", label: "Client portal" },
  { value: "in_person", label: "In person" },
  { value: "post", label: "Post" },
];

/**
 * Disclosure delivery — the evidence, not a tick.
 *
 * This previously held its state in `useState` and never called an API, so the ticks were
 * lost on navigation. L200 §5 names this as the control for its first failure mode
 * ("disclosure not delivered/evidenced -> exam deficiency; rescission risk"), so what a
 * regulator needs is *when*, *how* and *by whom* — recorded per document.
 */
function DisclosureTracker({ caseId, status }: { caseId: string; status: string }) {
  const { data, loading, error, refetch } = useApi<any>(`/api/onboarding/cases/${caseId}/disclosures`, [caseId]);
  const [openFor, setOpenFor] = useState<string | null>(null);
  const [form, setForm] = useState({ method: "email", evidence_ref: "" });
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const isClosed = status === "approved" || status === "rejected";

  async function record(docType: string) {
    setBusy(docType); setErr(null);
    try {
      await api(`/api/onboarding/cases/${caseId}/disclosures`, {
        body: { doc_type: docType, method: form.method, evidence_ref: form.evidence_ref || null },
      });
      setOpenFor(null);
      setForm({ method: "email", evidence_ref: "" });
      await refetch();
    } catch (e: any) { setErr(e.message); } finally { setBusy(null); }
  }

  async function undo(deliveryId: string, reason: string) {
    setErr(null);
    await api(`/api/onboarding/cases/${caseId}/disclosures/${deliveryId}`, { method: "DELETE", body: { reason } });
    await refetch();
  }

  return (
    <Card className={data?.blocks_activation ? "border-warn-soft" : undefined}>
      <div className="font-semibold text-ink mb-1 flex items-center gap-2">
        <FileText size={16} className="text-ink-muted" /> Disclosure delivery
        {data && (
          <span className={`chip ml-auto ${data.blocks_activation ? "bg-warn-bg text-warn" : "bg-ok-bg text-ok"}`}>
            {data.delivered_count}/{data.required_count}
          </span>
        )}
      </div>
      {data?.jurisdiction && <div className="mb-3"><span className={chip}>{data.jurisdiction}</span></div>}

      {err && <div className="text-xs text-crit bg-crit-bg rounded-lg px-2.5 py-1.5 mb-2" role="alert">{err}</div>}

      {loading ? (
        <Spinner label="Loading disclosures…" />
      ) : error ? (
        <ErrorState what="disclosures" message={error} onRetry={refetch} />
      ) : (
        <div className="space-y-1.5">
          {(data?.items || []).map((d: any) => (
            <div key={d.doc_type} className="rounded-lg border border-border-soft p-2.5">
              <div className="flex flex-wrap items-start gap-2">
                {d.delivered
                  ? <CheckCircle2 size={14} className="text-ok mt-0.5 shrink-0" aria-hidden="true" />
                  : <AlertTriangle size={14} className="text-warn mt-0.5 shrink-0" aria-hidden="true" />}
                <div className="min-w-0 flex-1">
                  <div className="text-sm text-ink leading-snug">
                    {d.label}
                    {!d.required && <span className="chip bg-border-soft text-ink-muted ml-1.5 text-[10px]">extra</span>}
                  </div>
                  <div className="text-[10px] text-ink-faint mt-0.5">{d.regime}</div>
                  {d.delivered ? (
                    <div className="text-[11px] text-ink-muted mt-1">
                      {new Date(d.delivered_at).toLocaleDateString(firmLocale())} ·{" "}
                      {DELIVERY_METHODS.find((m) => m.value === d.method)?.label || d.method}
                      {d.delivered_by ? ` · ${d.delivered_by}` : ""}
                      {d.evidence_ref && <div className="font-mono text-ink-faint truncate">Ref: {d.evidence_ref}</div>}
                    </div>
                  ) : (
                    <div className="text-[11px] text-warn mt-0.5">Not yet delivered</div>
                  )}
                </div>
                {!isClosed && (
                  d.delivered ? (
                    <RemoveWithReason label={`Remove delivery record for ${d.label}`} testId="remove-disclosure" trigger="Undo"
                      onRemove={(reason) => undo(d.delivery_id, reason)} />
                  ) : (
                    <button
                      className="btn-outline text-[10px] py-1 px-2 shrink-0"
                      aria-label={`Record delivery of ${d.label}`}
                      onClick={() => setOpenFor(openFor === d.doc_type ? null : d.doc_type)}
                    >
                      Record
                    </button>
                  )
                )}
              </div>

              {openFor === d.doc_type && (
                <div className="mt-2 pt-2 border-t border-border-soft space-y-2">
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <label className="label text-[10px]" htmlFor={`m-${d.doc_type}`}>Method</label>
                      <select
                        id={`m-${d.doc_type}`}
                        className="input text-xs"
                        value={form.method}
                        onChange={(e) => setForm({ ...form, method: e.target.value })}
                      >
                        {DELIVERY_METHODS.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
                      </select>
                    </div>
                    <div>
                      <label className="label text-[10px]" htmlFor={`r-${d.doc_type}`}>Evidence ref</label>
                      <input
                        id={`r-${d.doc_type}`}
                        className="input text-xs"
                        placeholder="envelope / message id"
                        value={form.evidence_ref}
                        onChange={(e) => setForm({ ...form, evidence_ref: e.target.value })}
                      />
                    </div>
                  </div>
                  <div className="flex justify-end gap-2">
                    <button className="btn-ghost text-xs" onClick={() => setOpenFor(null)}>Cancel</button>
                    <button className="btn-primary text-xs" disabled={busy === d.doc_type} onClick={() => record(d.doc_type)}>
                      {busy === d.doc_type ? "Recording…" : "Record delivery"}
                    </button>
                  </div>
                </div>
              )}
            </div>
          ))}
          {data?.blocks_activation && (status === "approved" ? (
            <div className="text-[11px] text-ink-muted pt-1">{data.outstanding.length} not on file.</div>
          ) : (
            <div className="text-[11px] text-warn flex items-start gap-1.5 pt-1">
              <AlertTriangle size={11} className="mt-0.5 shrink-0" />
              {data.outstanding.length} outstanding — blocks account activation.
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}

const CIP_STATUS_STYLE: Record<string, string> = {
  verified: "bg-ok-bg text-ok border-ok-soft",
  review:   "bg-warn-bg text-warn border-warn-soft",
  failed:   "bg-crit-bg text-crit border-crit-soft",
};

function CipCard({ cip, onRun, busy }: { cip: any; onRun: () => void; busy: boolean }) {
  const status = cip.cip_status;
  return (
    <Card className={status ? `border ${CIP_STATUS_STYLE[status] || ""}` : ""}>
      <div className="font-semibold text-ink mb-2 flex items-center gap-2">
        <Fingerprint size={16} /> {inIndia() ? "Identity verification" : "CIP identity verification"}
        {/* The identity provider is simulated, and says so. */}
        <span className="text-[10px] text-ink-faint font-normal ml-auto">Simulated check</span>
      </div>
      {status ? (
        <>
          <div className="flex items-center gap-2 mb-2">
            <span className={`chip font-semibold uppercase tracking-wide ${CIP_STATUS_STYLE[status] || ""}`}>
              {status}
            </span>
            {cip.cip_score != null && (
              <span className="text-xs text-ink-muted">Score {Math.round(cip.cip_score * 100)}%</span>
            )}
          </div>
          {cip.cip_flags?.length > 0 && (
            <div className="flex flex-wrap gap-1 mb-2">
              {cip.cip_flags.map((f: string) => (
                <span key={f} className="chip bg-border-soft text-ink-muted text-[10px]">{f.replace(/_/g, " ")}</span>
              ))}
            </div>
          )}
          {cip.cip_reference_id && (
            <div className="text-[10px] text-ink-faint font-mono">Ref: {cip.cip_reference_id}</div>
          )}
          {status !== "verified" && (
            <button className="btn-outline text-xs mt-2 w-full" disabled={busy} onClick={onRun}>
              <Fingerprint size={12} /> {busy ? "Verifying…" : inIndia() ? "Re-run identity check" : "Re-run CIP check"}
            </button>
          )}
        </>
      ) : (
        <>
          <div className="text-sm text-ink-muted mb-3">Not yet verified</div>
          <button className="btn-outline text-xs w-full" disabled={busy} onClick={onRun}>
            <Fingerprint size={12} /> {busy ? "Verifying…" : inIndia() ? "Run identity check" : "Run CIP check"}
          </button>
        </>
      )}
    </Card>
  );
}

function CustodianCard({ c, onPush, busy }: { c: any; onPush: () => void; busy: boolean }) {
  const hasCustodian = !!c.custodian_account_id;
  const canPush = c.status === "approved" && !hasCustodian;
  if (!hasCustodian && c.status !== "approved") return null;
  // New Zealand (B-751): no custodian is connected, so nothing is pushed. The account is what a person recorded from
  // the custodian's confirmation, through the conversation, or it is not on file.
  if (firmMarket() === "NZ") {
    if (!c.custodian_account) return null;
    return (
      <Card className="!p-0 overflow-hidden" data-testid="case-custodian-account">
        <div className="flex items-center gap-2 border-b border-border-soft px-3 py-2 font-semibold text-ink">
          <Building2 size={16} /> Custodian account
          <span className="chip ml-auto text-ink-muted">Recorded by a person</span>
        </div>
        <CustodianAccountRow a={c.custodian_account} />
      </Card>
    );
  }
  return (
    <Card className={hasCustodian ? "border-ok-soft" : ""}>
      <div className="font-semibold text-ink mb-2 flex items-center gap-2">
        <Building2 size={16} /> {inIndia() ? "Depository account" : "Custodian account"}
        <span className="text-[10px] text-ink-faint font-normal ml-auto">{inIndia() ? "Simulated depository" : "Simulated custodian"}</span>
      </div>
      {hasCustodian ? (
        <>
          <div className="flex items-center gap-2 mb-1">
            <span className="chip bg-ok-bg text-ok">{c.custodian_push_status || "active"}</span>
            <span className="text-xs text-ink-muted capitalize">{c.custodian_name?.replace(/_/g, " ")}</span>
          </div>
          <div className="font-mono text-sm text-ink font-semibold">{c.custodian_account_id}</div>
          {c.custodian_push_at && (
            <div className="text-[10px] text-ink-faint mt-1">Pushed {new Date(c.custodian_push_at).toLocaleDateString(firmLocale())}</div>
          )}
        </>
      ) : (
        <>
          <div className="text-sm text-ink-muted mb-3">
            {inIndia() ? "No depository participant connected" : "Account approved — single-key to custodian to open the account and receive an account number."}
            {c.cip_status !== "verified" && (
              <span className="text-warn"> {inIndia() ? "Identity must be verified first." : "CIP must be verified first."}</span>
            )}
          </div>
          <button className="btn-primary text-xs w-full" disabled={busy || c.cip_status !== "verified"} onClick={onPush}>
            <Building2 size={12} /> {busy ? "Pushing…" : inIndia() ? "Get a simulated reference" : "Push to custodian"}
          </button>
        </>
      )}
    </Card>
  );
}

const TRANSFER_STATUS_STYLE: Record<string, string> = {
  initiated:      "bg-border-soft text-ink-muted",
  pending_review: "bg-warn-bg text-warn",
  in_transit:     "bg-warn-bg text-warn",
  settled:        "bg-ok-bg text-ok",
  failed:         "bg-crit-bg text-crit",
};
const TRANSFER_STATUS_ORDER = ["initiated", "pending_review", "in_transit", "settled"];

function TransfersPanel({ caseId }: { caseId: string }) {
  const { data: transfers, refetch } = useApi<any[]>(`/api/onboarding/cases/${caseId}/transfers`, [caseId]);
  const [showForm, setShowForm] = useState(false);
  const india = inIndia();
  const { data: options } = useApi<any>("/api/onboarding/case-options");
  const types: { value: string; label: string }[] = options?.transfer_types || [];
  // A New Zealand firm is offered the wire alone: ACAT, ACH, rollover and 1035 are US systems (B-811).
  const nz = firmMarket() === "NZ";
  const first = india ? "demat" : nz ? "wire" : "acat";
  const inKind = (t: string) => t === "acat" || t === "demat";
  const typeLabel = (t: string) => types.find((x) => x.value === t)?.label || t.toUpperCase();
  const [form, setForm] = useState({
    transfer_type: first, direction: "in", amount: "", asset_description: "", custodian: "",
    delivering_firm: "", delivering_account_title: "", is_third_party: false,
  });
  const [busy, setBusy] = useState<string | null>(null);

  async function submit() {
    setBusy("add");
    try {
      await api(`/api/onboarding/cases/${caseId}/transfers`, {
        body: { ...form, amount: form.amount ? parseFloat(form.amount) : null },
      });
      setShowForm(false);
      setForm({ transfer_type: first, direction: "in", amount: "", asset_description: "", custodian: "",
                delivering_firm: "", delivering_account_title: "", is_third_party: false });
      refetch();
    } finally { setBusy(null); }
  }

  async function advance(transferId: string) {
    setBusy(transferId);
    try { await api(`/api/onboarding/cases/${caseId}/transfers/${transferId}/advance`, { method: "PUT", body: {} }); refetch(); }
    finally { setBusy(null); }
  }

  return (
    <Card>
      <div className="font-semibold text-ink mb-3 flex items-center gap-2">
        <ArrowDownUp size={16} className="text-ink-muted" /> Transfer tracking
        <span className="text-[10px] text-ink-faint font-normal">{india ? "(demat / RTGS, NEFT / UPI / cheque)" : nz ? "(wire)" : "(ACAT / wire / ACH)"}</span>
        {options?.not_offered && <span className="chip text-ink-muted" title={options.not_offered} data-testid="transfer-types-not-offered">US transfer types not available</span>}
        <button className="btn-outline text-xs ml-auto" onClick={() => setShowForm(!showForm)}>
          <Plus size={12} /> Add
        </button>
      </div>

      {showForm && (
        <div className="rounded-xl border border-border-soft p-3 mb-3 space-y-2 bg-paper">
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="label text-[10px]">Type</label>
              <select className="input text-xs" value={form.transfer_type} onChange={(e) => setForm({ ...form, transfer_type: e.target.value })}>
                {types.filter((t) => !["rollover", "exchange_1035"].includes(t.value)).map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
              </select>
            </div>
            <div>
              <label className="label text-[10px]">Direction</label>
              <select className="input text-xs" value={form.direction} onChange={(e) => setForm({ ...form, direction: e.target.value })}>
                <option value="in">In (incoming)</option>
                <option value="out">Out (outgoing)</option>
              </select>
            </div>
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="label text-[10px]">Amount</label>
              <input className="input text-xs" value={form.amount} onChange={(e) => setForm({ ...form, amount: e.target.value })} placeholder="500000" />
            </div>
            <div>
              <label className="label text-[10px]">{india ? "Depository or bank" : "Custodian"}</label>
              <input className="input text-xs" value={form.custodian} onChange={(e) => setForm({ ...form, custodian: e.target.value })} placeholder={india ? "CDSL" : nz ? "as the custodian is named" : "schwab"} />
            </div>
          </div>
          <div>
            <label className="label text-[10px]">Asset / description</label>
            <input className="input text-xs" value={form.asset_description} onChange={(e) => setForm({ ...form, asset_description: e.target.value })} placeholder={india ? "e.g. listed shares and ETF units" : "e.g. AAPL shares, mixed mutual fund portfolio"} />
          </div>

          {/* Pre-submission controls — captured here so the checks run before submitting. */}
          {inKind(form.transfer_type) && form.direction === "in" && (
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label className="label text-[10px]" htmlFor="t-firm">Delivering firm</label>
                <input id="t-firm" className="input text-xs" value={form.delivering_firm}
                       onChange={(e) => setForm({ ...form, delivering_firm: e.target.value })}
                       placeholder={india ? "current broker or participant" : nz ? "current provider" : "e.g. Fidelity"} />
              </div>
              <div>
                <label className="label text-[10px]" htmlFor="t-title">Account title on statement</label>
                <input id="t-title" className="input text-xs" value={form.delivering_account_title}
                       onChange={(e) => setForm({ ...form, delivering_account_title: e.target.value })}
                       placeholder="exactly as it reads" />
              </div>
            </div>
          )}
          <label className="flex items-center gap-2 text-[11px] text-ink-soft">
            <input type="checkbox" className="h-3 w-3" checked={form.is_third_party}
                   onChange={(e) => setForm({ ...form, is_third_party: e.target.checked })} />
            Third-party transfer (requires callback verification)
          </label>
          <div className="flex gap-2 justify-end">
            <button className="btn-ghost text-xs" onClick={() => setShowForm(false)}>Cancel</button>
            <button className="btn-primary text-xs" disabled={busy === "add"} onClick={submit}>{busy === "add" ? "Submitting…" : "Submit transfer"}</button>
          </div>
        </div>
      )}

      {(transfers?.length ?? 0) === 0 && !showForm ? (
        <div className="text-sm text-ink-muted">No transfers yet</div>
      ) : (
        <div className="space-y-3">
          {(transfers || []).map((t: any) => {
            const idx = TRANSFER_STATUS_ORDER.indexOf(t.status);
            return (
              <div key={t.id} className="rounded-xl border border-border-soft p-3">
                <div className="flex items-center justify-between mb-2">
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-medium text-ink uppercase tracking-wide">{typeLabel(t.transfer_type)}</span>
                    <span className="text-xs text-ink-muted">{t.direction === "in" ? "↓ in" : "↑ out"}</span>
                    {t.amount != null && <span className="text-xs text-ink-soft">{money(t.amount)}</span>}
                  </div>
                  <span className={`chip text-[10px] ${TRANSFER_STATUS_STYLE[t.status] || "bg-border-soft text-ink-muted"}`}>{t.status.replace(/_/g, " ")}</span>
                </div>
                {t.asset_description && <div className="text-xs text-ink-muted mb-2">{t.asset_description}</div>}

                {/* L200 §5 pre-submission controls: the title on an in-kind transfer, third-party callback. */}
                {(inKind(t.transfer_type) && t.direction === "in") && (
                  <div className={`text-[11px] rounded-lg px-2 py-1.5 mb-2 ${
                    t.title_match_status === "match" ? "bg-ok-bg text-ok"
                    : t.title_match_status === "mismatch" ? "bg-crit-bg text-crit"
                    : "bg-warn-bg text-warn"}`}>
                    <span className="font-medium">
                      Title {t.title_match_status === "match" ? "verified"
                        : t.title_match_status === "mismatch" ? "MISMATCH"
                        : t.title_match_status === "review" ? "needs review" : "not checked"}
                    </span>
                    {t.title_match_note && <div className="mt-0.5 leading-snug">{t.title_match_note}</div>}
                    {t.delivering_firm && <div className="text-ink-faint mt-0.5">Delivering: {t.delivering_firm}</div>}
                  </div>
                )}
                {t.is_third_party && (
                  <div className={`text-[11px] rounded-lg px-2 py-1.5 mb-2 flex items-center gap-2 ${
                    t.callback_verified_at ? "bg-ok-bg text-ok" : "bg-crit-bg text-crit"}`}>
                    <span className="flex-1">
                      {t.callback_verified_at
                        ? `Third party · callback verified ${t.callback_number ? `on ${t.callback_number} ` : ""}by ${t.callback_verified_by}`
                        : "Third party — callback verification required before submission"}
                    </span>
                    {!t.callback_verified_at && (
                      <button className="btn-outline text-[10px] py-0.5 px-2 shrink-0"
                              onClick={async () => {
                                const num = window.prompt("Number of record called (recorded line):");
                                if (!num) return;
                                await api(`/api/onboarding/cases/${caseId}/transfers/${t.id}/callback`,
                                          { body: { callback_number: num } });
                                refetch();
                              }}>Record callback</button>
                    )}
                  </div>
                )}
                {/* Status timeline */}
                <div className="flex items-center gap-1 mb-2">
                  {TRANSFER_STATUS_ORDER.map((s, i) => (
                    <div key={s} className="flex items-center gap-1">
                      <div className={`h-1.5 w-6 rounded-full ${i <= idx ? "bg-info" : "bg-border"}`} />
                      {i < TRANSFER_STATUS_ORDER.length - 1 && <div className="h-px w-2 bg-border" />}
                    </div>
                  ))}
                </div>
                <div className="flex items-center justify-between">
                  <div className="text-[10px] text-ink-faint font-mono">{t.provider_ref}</div>
                  {t.status !== "settled" && t.status !== "failed" && (
                    <button className="text-[10px] text-ink-muted hover:text-ink flex items-center gap-0.5" disabled={busy === t.id} onClick={() => advance(t.id)}>
                      {busy === t.id ? "…" : <><ChevronRight size={11} /> Advance status</>}
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </Card>
  );
}

function DocAdder({ onAdd, busy }: { onAdd: (t: string) => void; busy: boolean }) {
  const { data } = useApi<any[]>("/api/onboarding/document-templates");
  const [open, setOpen] = useState(false);
  return (
    <div className="relative">
      <button className="btn-outline text-xs" onClick={() => setOpen(!open)} disabled={busy}>
        <Plus size={13} /> {busy ? "Adding…" : "Add document"}
      </button>
      {open && (
        <div className="absolute right-0 mt-1 card p-1.5 z-10 w-52">
          {data?.map((t) => (
            <button key={t.doc_type} className="w-full text-left text-sm px-2.5 py-1.5 rounded-lg hover:bg-border-soft" onClick={() => { setOpen(false); onAdd(t.doc_type); }}>
              {t.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
