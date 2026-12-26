import type { ReactNode } from "react";
import { reviewDay } from "./ReviewsCard";
import { units } from "@/lib/format";

/** A date as the firm reads it; an instant keeps its day. */
const day = (v: any) => (v ? reviewDay(String(v).slice(0, 10)) : "—");
const WRAP = "max-w-full whitespace-normal text-left";

/** The data request register (B-610): requests people made about their own data, as staff recorded each from its
 * evidence, with its steps, where it stands, its age and who owns it. Figures, tables and chips only. */

const th = "px-3 py-1.5 font-medium";
const td = "px-3 py-1.5 align-top";
const head = "text-left text-[10px] uppercase tracking-wide text-ink-muted";
const title = "border-b border-border-soft px-3 py-1.5 text-xs font-medium text-ink";

const STATE_TONE: Record<string, string> = {
  received: "text-warn", acknowledged: "text-info", accepted: "text-info", part: "text-info", refused: "text-ink-muted", done: "text-ok", withdrawn: "text-ink-muted",
};

/** The counts, and what the register never claims: a response time, a deletion, completeness. */
export function DataRequestCounts({ result }: { result: any }) {
  const c = result.counts;
  return (
    <>
      {c && <span className={`chip tabular-nums ${c.open ? "text-warn" : "text-ink-muted"}`} data-testid="data-requests-open">{c.open} open</span>}
      {c && <span className="chip tabular-nums text-ink-muted" data-testid="data-requests-closed">{c.closed} closed</span>}
      {c && c.oldest_open_days != null && <span className="chip tabular-nums text-ink-muted" data-testid="data-requests-oldest">oldest open · {units(c.oldest_open_days)} days</span>}
      {c && c.with_due_day > 0 && <span className={`chip tabular-nums ${c.overdue ? "text-crit" : "text-ink-muted"}`} data-testid="data-requests-overdue">{c.overdue} past a recorded due day</span>}
      {c && c.restricted_households > 0 && <span className="chip tabular-nums text-warn" data-testid="data-requests-restricted">{c.restricted_households} households restricted</span>}
      <span className="chip text-warn" data-testid="data-requests-clock">response time · not assessed</span>
      <span className="chip text-warn" data-testid="data-requests-erasure">erasure · restricts, deletes nothing</span>
      <span className="chip text-warn" data-testid="data-requests-not-complete">register not complete</span>
    </>
  );
}

/** `action` is the page's link from an access request to its export (B-615), for the roles that export. */
export function DataRequestRows({ requests, onClient = false, action }: { requests: any[]; onClient?: boolean; action?: (r: any) => ReactNode }) {
  if (requests.length === 0) return <div className="px-3 py-2"><span className="chip text-ink-muted">None on the register</span></div>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead><tr className={head}>
          <th className={th}>Request</th>{!onClient && <th className={th}>Client</th>}<th className={th}>Made by</th><th className={th}>Arrived</th>
          <th className={`${th} text-right`}>Age</th><th className={th}>Stands</th><th className={th}>Owner</th><th className={th}>Steps</th>
        </tr></thead>
        <tbody className="divide-y divide-border-soft">
          {requests.map((r: any) => (
            <tr key={r.id} data-testid="data-request-row">
              <td className={`${td} whitespace-nowrap`}>
                <span className="font-mono text-ink">{r.reference}</span>
                <span className="chip ml-1 text-ink-soft">{r.kind_label}</span>
                {r.simulated && <span className="chip ml-1 text-warn">demonstration</span>}
              </td>
              {!onClient && <td className={`${td} text-ink`}>{r.client ?? <span className="chip text-ink-muted">not a client on file</span>}</td>}
              <td className={td}>
                <span className="text-ink">{r.made_by}</span>
                {r.capacity !== "self" && <span className="chip ml-1 text-ink-muted">{String(r.capacity_label).toLowerCase()}</span>}
                {r.nominee_name && <span className="chip ml-1 text-ink-muted">nominee · {r.nominee_name}</span>}
              </td>
              <td className={`${td} whitespace-nowrap tabular-nums text-ink-muted`}>{day(r.received_on)} · {String(r.channel).replace(/_/g, " ")}</td>
              <td className={`${td} whitespace-nowrap text-right tabular-nums text-ink`}>{units(r.age_days)} d</td>
              <td className={td}><div className="flex flex-wrap gap-1">
                <span className={`chip ${STATE_TONE[r.state] ?? "text-ink-muted"}`}>{r.state_label}</span>
                {r.due_on
                  ? <span className={`chip tabular-nums ${r.overdue ? "text-crit" : "text-ink-muted"}`}>due {day(r.due_on)} · recorded</span>
                  : r.open && <span className="chip text-ink-muted">no due day recorded</span>}
                {r.restriction && <span className={`chip text-warn ${WRAP}`}>restricted · persona profiling stopped</span>}
                {r.exports != null && <span className="chip tabular-nums text-ink-muted">{units(r.exports)} exports made</span>}
                {action?.(r)}
              </div></td>
              <td className={`${td} whitespace-nowrap`}><span className={`chip ${r.owner_named ? "text-ink-soft" : "text-ink-muted"}`}>{r.owner}</span></td>
              <td className={td}><div className="flex flex-wrap gap-1">
                {r.steps.length === 0 ? <span className="chip text-ink-muted">none</span> : r.steps.map((s: any, i: number) => (
                  <span key={i} className="chip tabular-nums text-ink-muted">{s.outcome_label ?? s.label} {day(s.on)}{s.owner ? ` · ${s.owner}` : ""}</span>
                ))}
              </div></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function DataRequestsCard({ result }: { result: any }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="data-requests-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">Data requests</span>
        <DataRequestCounts result={result} />
      </div>
      <div className={title}>On the register</div>
      <DataRequestRows requests={result.requests ?? []} onClient={!!result.household_id} />
    </div>
  );
}
