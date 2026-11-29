"use client";

import { money } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

// No SIP dies silently (B-465): each missed instalment and bounced debit with its cause, age, owner, task, what a person did and
// how long recovery took. Figures and chips only: the agent's message carries the sentences, and every reason is a chip's title.

const rupees = (v: number) => money(v, "INR");
const STATE_TONE: Record<string, string> = { open: "text-crit", recovered: "text-ok", closed: "text-ink-muted", ended: "text-ink-muted" };

const monthSaid = (month: string) =>
  new Date(`${month}-01T00:00:00Z`).toLocaleDateString("en-GB", { month: "short", year: "numeric", timeZone: "UTC" });

export function SipFailureSummary({ summary }: { summary: any }) {
  return (
    <>
      <span className={`chip tabular-nums ${summary.open ? "text-crit" : "text-ink-muted"}`} data-testid="sip-failure-open">{summary.open} open</span>
      <span className="chip tabular-nums text-ink-muted">{summary.recovered} recovered</span>
      {summary.closed > 0 && <span className="chip tabular-nums text-ink-muted">{summary.closed} closed by a person</span>}
      <span className="chip tabular-nums text-ink-muted" data-testid="sip-failure-recovery" title="Median days from a failure to its recovery">
        {summary.median_days_to_recover != null ? `median ${summary.median_days_to_recover} d to recover` : "Recovery time not assessed"}
      </span>
    </>
  );
}

export function SipFailureRows({ failures }: { failures: any[] }) {
  return (
    <div className="divide-y divide-border-soft" data-testid="sip-failures">
      {failures.map((f) => (
        <div key={f.key} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5" data-testid="sip-failure" title={f.title}>
          <span className="mr-auto min-w-0 text-sm text-ink">
            {f.household ?? f.account}
            <span className="ml-1.5 text-xs text-ink-muted">{f.fund ? `${f.fund} · ` : ""}{f.account}</span>
          </span>
          <span className="chip text-ink-muted">{f.month ? monthSaid(f.month) : "First debit"}</span>
          <span className="chip tabular-nums text-ink-muted">{rupees(f.amount)}</span>
          <span className="chip text-ink">{f.label}</span>
          <span className="chip text-warn" title={f.reason ?? undefined} data-testid="sip-failure-cause">{f.cause_label}</span>
          {f.booked && <span className="chip text-warn" title="Units were bought on the book for this month although the debit failed">Bought on the book</span>}
          <span className={`chip ${STATE_TONE[f.state]}`} data-testid="sip-failure-state" title={f.recovered_on ? `${f.recovered_by} ${f.recovered_on}` : `Since ${f.failed_on}`}>{f.state_label}</span>
          <span className="chip tabular-nums text-ink-muted">{f.state === "recovered" ? `${f.days_to_recover} d to recover` : `${f.age_days} d`}</span>
          {f.state === "open" && <span className={`chip ${f.owner ? "text-ink-muted" : "text-warn"}`}>{f.owner ?? "No owner"}</span>}
          {f.state === "open" && <span className={`chip ${f.task === "open" ? "text-ink" : "text-ink-muted"}`}>{f.task ? `Task ${f.task}` : "No task yet"}</span>}
          {f.follow_up ? (
            <span className="chip text-ink-muted" data-testid="sip-failure-follow-up"
              title={f.follow_ups.map((n: any) => `${n.on} ${n.by}: ${n.done}`).join(" | ")}>
              Followed up {reviewDay(f.follow_up.on)}{f.follow_ups.length > 1 ? ` · ${f.follow_ups.length}` : ""}
            </span>
          ) : f.state === "open" ? <span className="chip text-warn" data-testid="sip-failure-follow-up">No follow-up</span> : null}
        </div>
      ))}
    </div>
  );
}

const SHOWN = 12;

/** A tool result for the conversation: the failure queue, open ones first. */
export function SipFailureCard({ result }: { result: any }) {
  const view = result.sip_failures;
  if (view.applies === false) {
    return <div className="rounded-lg border border-border bg-surface px-3 py-2"><span className="chip text-ink-muted">Not an Indian firm</span></div>;
  }
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="sip-failure-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <div className="mr-auto text-sm font-medium text-ink">SIP failures</div>
        <SipFailureSummary summary={view.summary} />
      </div>
      <SipFailureRows failures={view.failures.slice(0, SHOWN)} />
      {view.failures.length > SHOWN && <div className="border-t border-border-soft px-3 py-1.5 text-xs text-ink-muted">+{view.failures.length - SHOWN} more</div>}
    </div>
  );
}
