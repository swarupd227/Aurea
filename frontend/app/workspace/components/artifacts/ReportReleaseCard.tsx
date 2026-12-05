import { who } from "@/lib/format";
/** Release checks, return outliers, restatements and delivery evidence for client reports (backend
 * `aurea_core/report_release.py`, B-513). Figures, tables and chips. */

interface Check {
  key: string;
  label: string;
  state: "passed" | "held" | "accepted" | "shown" | "not_assessed";
  summary: string;
  holds: boolean;
  accepted?: { reason: string; recorded_by: string } | null;
  mandates?: { mandate_id: string; accounts: string; strategy: string | null; band: { low: number; high: number } | null; months: number; why: string | null; notes: string[] }[];
  outliers?: {
    mandate_id: string; accounts: string; month_end: string; return: number; low: number; high: number;
    net_flow: number; flow_share: number | null; disposition: string | null; disposition_label: string | null; note: string | null;
  }[];
}

export interface ReportReleasePayload {
  scope: "report" | "household" | "firm";
  title?: string;
  household_name?: string;
  checks?: Check[];
  restatement?: { tier: number; cause: string; recorded_by: string; recorded_on: string | null; replaced_by: { title: string; period: string | null } | null } | null;
  deliveries?: { channel_label: string; status: string; status_label: string; on: string; recipient: string; evidence: string; recorded_by: string }[];
  delivery?: { state: string; days_since_failure: number | null } | null;
  bands?: { strategy_id: string | null; strategy: string | null; low: number; high: number; reason: string; recorded_by: string }[];
  measures?: { label: string; part: number; whole: number; share: number | null }[];
  restatements?: { report_id: string; household_name: string; tier: number; cause: string; recorded_on: string | null }[];
  to_work?: { report_id: string; title: string; household_name: string; state: string; days_since_failure: number | null }[];
}

const pct = (v: number) => `${v >= 0 ? "+" : ""}${(v * 100).toFixed(2)}%`;
const TONE: Record<Check["state"], string> = { passed: "text-ok", held: "text-crit", accepted: "text-warn", shown: "text-warn", not_assessed: "text-ink-muted" };
const STATE: Record<Check["state"], string> = { passed: "Passed", held: "Held", accepted: "Accepted", shown: "Open", not_assessed: "Not assessed" };
const DELIVERY: Record<string, string> = { proven: "Delivery proven", failed: "Failed, not proven since", sent_not_proven: "Sent, not proven", none_recorded: "No delivery on file" };

function Table({ head, children, testid }: { head: string[]; children: React.ReactNode; testid: string }) {
  return (
    <div className="overflow-x-auto border-t border-border-soft" data-testid={testid}>
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            {head.map((h) => <th key={h} className="px-3 py-1.5 font-medium">{h}</th>)}
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft text-ink">{children}</tbody>
      </table>
    </div>
  );
}

const Td = ({ children, mono }: { children: React.ReactNode; mono?: boolean }) => (
  <td className={`px-3 py-1.5 ${mono ? "font-mono text-xs tabular-nums" : ""}`}>{children}</td>
);

export function ReportReleaseCard({ result }: { result: ReportReleasePayload }) {
  const scan = result.checks?.find((c) => c.key === "outliers");
  const firm = result.scope === "firm";
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="report-release-card">
      <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
        <div className="text-sm font-medium text-ink">{firm ? "Report release" : result.title ?? result.household_name}</div>
        <div className="flex flex-wrap gap-1.5">
          {result.restatement && <span className="chip text-warn" data-testid="report-restated">Restated · tier {result.restatement.tier}</span>}
          {result.delivery && (
            <span className={`chip ${result.delivery.state === "proven" ? "text-ok" : "text-warn"}`} data-testid="report-delivery-state">
              {DELIVERY[result.delivery.state]}
              {result.delivery.days_since_failure != null && ` · ${result.delivery.days_since_failure} d`}
            </span>
          )}
        </div>
      </div>

      {!!result.checks?.length && (
        <Table head={["Check", "State", "Finding"]} testid="report-release-checks">
          {result.checks.map((c) => (
            <tr key={c.key}>
              <Td>{c.label}</Td>
              <Td><span className={`chip ${TONE[c.state]}`}>{STATE[c.state]}</span></Td>
              <Td>{c.summary}{c.accepted && ` · ${who(c.accepted.recorded_by)}: ${c.accepted.reason}`}</Td>
            </tr>
          ))}
        </Table>
      )}

      {!!scan?.outliers?.length && (
        <Table head={["Accounts", "Month to", "Return", "Band", "Money moved", "Finding"]} testid="report-outliers">
          {scan.outliers.map((o) => (
            <tr key={`${o.mandate_id}-${o.month_end}`}>
              <Td>{o.accounts}</Td>
              <Td mono>{o.month_end}</Td>
              <Td mono>{pct(o.return)}</Td>
              <Td mono>{pct(o.low)} to {pct(o.high)}</Td>
              <Td mono>{o.flow_share == null ? o.net_flow.toLocaleString() : pct(o.flow_share)}</Td>
              <Td>{o.disposition_label ? `${o.disposition_label} · ${o.note}` : <span className="chip text-warn">Open</span>}</Td>
            </tr>
          ))}
        </Table>
      )}

      {!!result.deliveries?.length && (
        <Table head={["On", "Channel", "Status", "To", "Evidence", "By"]} testid="report-deliveries">
          {result.deliveries.map((d, i) => (
            <tr key={i}>
              <Td mono>{d.on}</Td><Td>{d.channel_label}</Td><Td>{d.status_label}</Td><Td>{d.recipient}</Td><Td>{d.evidence}</Td><Td>{who(d.recorded_by)}</Td>
            </tr>
          ))}
        </Table>
      )}

      {result.restatement && (
        <Table head={["Recorded", "Cause", "By", "Replaced by"]} testid="report-restatement">
          <tr>
            <Td mono>{result.restatement.recorded_on}</Td><Td>{result.restatement.cause}</Td><Td>{who(result.restatement.recorded_by)}</Td>
            <Td>{result.restatement.replaced_by ? result.restatement.replaced_by.period ?? result.restatement.replaced_by.title : "Not yet"}</Td>
          </tr>
        </Table>
      )}

      {!!result.measures?.length && (
        <div className="grid grid-cols-1 gap-2 border-t border-border-soft p-3 sm:grid-cols-3" data-testid="report-release-measures">
          {result.measures.map((m) => (
            <div key={m.label} className="rounded border border-border-soft px-2 py-1.5">
              <div className="text-[10px] uppercase tracking-wide text-ink-muted">{m.label}</div>
              <div className="font-mono text-sm tabular-nums text-ink">{m.share == null ? "Not assessed" : `${m.part} / ${m.whole}`}</div>
            </div>
          ))}
        </div>
      )}

      {firm && (
        <Table head={["Strategy", "Low", "High", "By", "Reason"]} testid="report-return-bands">
          {result.bands?.length ? result.bands.map((b) => (
            <tr key={b.strategy_id ?? "all"}>
              <Td>{b.strategy}</Td><Td mono>{pct(b.low)}</Td><Td mono>{pct(b.high)}</Td><Td>{who(b.recorded_by)}</Td><Td>{b.reason}</Td>
            </tr>
          )) : <tr><td className="px-3 py-1.5" colSpan={5}><span className="chip text-warn">No band recorded · outliers not assessed</span></td></tr>}
        </Table>
      )}

      {!!result.restatements?.length && (
        <Table head={["Restated", "Client", "Tier", "Cause"]} testid="report-restatements">
          {result.restatements.map((r) => (
            <tr key={r.report_id}><Td mono>{r.recorded_on}</Td><Td>{r.household_name}</Td><Td mono>{r.tier}</Td><Td>{r.cause}</Td></tr>
          ))}
        </Table>
      )}

      {!!result.to_work?.length && (
        <Table head={["Client", "Report", "Delivery"]} testid="report-delivery-to-work">
          {result.to_work.map((r) => (
            <tr key={r.report_id}>
              <Td>{r.household_name}</Td><Td>{r.title}</Td>
              <Td>{DELIVERY[r.state]}{r.days_since_failure != null && ` · ${r.days_since_failure} d`}</Td>
            </tr>
          ))}
        </Table>
      )}
    </div>
  );
}
