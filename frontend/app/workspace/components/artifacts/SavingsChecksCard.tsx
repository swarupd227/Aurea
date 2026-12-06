"use client";

import { money } from "@/lib/format";
import { CounselChip } from "./GovernanceCard";

// Small-savings caps, Sukanya eligibility and the deposit insurer's limit (B-540). Figures and chips only: the agent's message carries
// the sentences, and every source, basis and caveat is a chip's title. The limits are assumed figures counsel has not reviewed.

const inr = (v: number) => money(v, "INR");
const SSY_TONE: Record<string, string> = { eligible: "text-ok", ineligible: "text-crit", age_met_girl_not_assessed: "text-warn", not_assessed: "text-warn" };
const SSY_LABEL: Record<string, string> = { eligible: "Eligible on the facts stated", ineligible: "Ineligible", age_met_girl_not_assessed: "Age met, girl child not on file", not_assessed: "Not assessed" };

/** Each total read against its cap, and what is not assessed. */
export function CapRows({ checks }: { checks: any }) {
  return (
    <div className="divide-y divide-border-soft" data-testid="savings-caps">
      {(checks.caps ?? []).map((c: any, i: number) => (
        <div key={i} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5" data-testid="savings-cap" title={c.basis}>
          <span className="mr-auto text-sm text-ink">{c.label} · {c.who}{c.child ? ` · ${c.child}` : ""}{c.account ? ` · ${c.account}` : ""}</span>
          <span className="chip text-ink-muted">{c.scope}</span>
          <span className="chip tabular-nums text-ink-muted" title="Recorded from passbooks">{inr(c.recorded)} of {inr(c.cap)}</span>
          <span className={`chip tabular-nums ${c.state === "over" ? "text-crit" : "text-ok"}`} data-testid="savings-cap-state">
            {c.state === "over" ? `Over by ${inr(c.over_by)}` : `${inr(c.headroom)} left`}
          </span>
        </div>
      ))}
      {(checks.not_assessed ?? []).map((n: any, i: number) => (
        <div key={`n${i}`} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5" data-testid="savings-not-assessed" title={n.said ?? n.balance_note}>
          <span className="mr-auto text-sm text-ink">{n.label}{n.owner ? ` · ${n.owner}` : ""}</span>
          <span className="chip text-ink-muted">{n.institution}</span>
          <span className="chip tabular-nums text-ink-muted" title={`As at ${n.balance_on}`}>{inr(n.balance)}</span>
          <span className="chip text-warn">{n.state === "prompt" ? "Balance over the limit" : "Not assessed"}</span>
        </div>
      ))}
      {(checks.cap_figures ?? []).map((f: any) => (
        <div key={f.key} className="flex flex-wrap items-center gap-1.5 px-3 py-1" data-testid="savings-cap-figure">
          <span className="mr-auto min-w-0 flex-1 text-xs text-ink-soft" title={f.source}>{f.label}</span>
          <span className="chip tabular-nums text-ink-muted">{inr(f.value)}</span>
          <CounselChip counsel={f.counsel} />
        </div>
      ))}
    </div>
  );
}

/** Each child's Sukanya check and the latest record of what was considered. */
export function SsyRows({ rows }: { rows: any[] }) {
  return (
    <div className="divide-y divide-border-soft" data-testid="ssy-checks">
      {rows.map((r) => (
        <div key={r.person_id} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5" data-testid="ssy-check" title={r.said}>
          <span className="mr-auto text-sm text-ink">{r.person}</span>
          {r.date_of_birth && <span className="chip tabular-nums text-ink-muted" title="Date of birth on file">{r.date_of_birth}</span>}
          {r.last_day_to_open && <span className="chip tabular-nums text-ink-muted" title="The last day an account may be opened">Open by {r.last_day_to_open}</span>}
          <span className={`chip ${SSY_TONE[r.status] ?? "text-warn"}`} data-testid="ssy-status">{SSY_LABEL[r.status] ?? "Not assessed"}</span>
          {r.record && <span className="chip text-ink-muted" title={r.record.reason ?? r.record.document} data-testid="ssy-record">{r.record.label}</span>}
        </div>
      ))}
    </div>
  );
}

/** Bank deposits per bank and depositor against the insurer's limit. */
export function DepositRows({ ins }: { ins: any }) {
  return (
    <div className="divide-y divide-border-soft" data-testid="deposit-insurance">
      {(ins.readings ?? []).map((r: any, i: number) => (
        <div key={i} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5" data-testid="deposit-reading" title={r.said ?? ins.note}>
          <span className="mr-auto text-sm text-ink">{r.bank} · {r.depositor ?? "Joint"}</span>
          <span className="chip tabular-nums text-ink-muted" title={`${r.accounts.length} account(s)`}>{inr(r.total)}</span>
          <span className={`chip tabular-nums ${r.state === "over" ? "text-crit" : r.state === "not_assessed" ? "text-warn" : "text-ok"}`} data-testid="deposit-state">
            {r.state === "over" ? `Over the limit by ${inr(r.over_by)}` : r.state === "not_assessed" ? "Joint: not assessed" : `${inr(r.headroom)} under the limit`}
          </span>
        </div>
      ))}
      {(ins.banks ?? []).map((b: any, i: number) => (
        <div key={`b${i}`} className="flex flex-wrap items-center gap-1.5 px-3 py-1" data-testid="deposit-bank">
          <span className="mr-auto text-xs text-ink-soft">{b.bank}</span>
          <span className="chip tabular-nums text-ink-muted">{inr(b.total)}</span>
          {b.share != null && <span className="chip tabular-nums text-ink-muted" title="Share of the household's recorded bank deposits">{Math.round(b.share * 100)}%</span>}
        </div>
      ))}
      {(ins.law ?? []).map((f: any) => (
        <div key={f.key} className="flex flex-wrap items-center gap-1.5 px-3 py-1" data-testid="deposit-limit">
          <span className="mr-auto min-w-0 flex-1 text-xs text-ink-soft" title={f.source}>{f.label}</span>
          <span className="chip tabular-nums text-ink-muted">{inr(f.value)}</span>
          <CounselChip counsel={f.counsel} />
        </div>
      ))}
    </div>
  );
}

function Group({ label }: { label: string }) {
  return <div className="tile-label border-t border-border-soft px-3 pb-0.5 pt-2 first:border-t-0">{label}</div>;
}

/** The whole reading, as one card in the pane or the conversation. Each kind of check has its own heading, so a total, a
 * child's eligibility and a bank's deposits are not read as one list. */
export function SavingsChecks({ checks }: { checks: any }) {
  const has = (checks.caps ?? []).length || (checks.not_assessed ?? []).length;
  return (
    <div data-testid="savings-checks">
      {has ? <><Group label="Yearly and total caps" /><CapRows checks={checks} /></> : null}
      {(checks.ssy ?? []).length > 0 && <><Group label="Sukanya Samriddhi" /><SsyRows rows={checks.ssy} /></>}
      {checks.deposit_insurance && ((checks.deposit_insurance.readings ?? []).length > 0) && <><Group label="Bank deposits against the insurer's limit" /><DepositRows ins={checks.deposit_insurance} /></>}
      {!has && !(checks.ssy ?? []).length && !(checks.deposit_insurance?.readings ?? []).length && (
        <div className="px-3 py-2"><span className="chip text-warn" title={checks.not_on_file}>Nothing recorded to read</span></div>
      )}
    </div>
  );
}

/** A tool result for the conversation: the reading, a deposit just recorded, or a Sukanya record. */
export function SavingsChecksCard({ result }: { result: any }) {
  if (result.applies === false) {
    return <div className="rounded-lg border border-border bg-surface px-3 py-2"><span className="chip text-ink-muted">Not an Indian firm</span></div>;
  }
  const title = result.after ? "Deposit against its limit" : result.check ? "Sukanya Samriddhi consideration" : "Small-savings and deposit checks";
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="savings-checks-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">{title}</div>
        <span className="chip text-ink-muted" title="The limits are assumed figures that counsel has not reviewed">Limits unreviewed</span>
      </div>
      {result.after && <CapRows checks={{ caps: [result.after] }} />}
      {result.check && <SsyRows rows={[{ ...result.check, record: { label: result.label, reason: null, document: "" } }]} />}
      {!result.after && !result.check && <SavingsChecks checks={result} />}
    </div>
  );
}
