import { who } from "@/lib/format";
/** The quarter-end close and its measures (backend `aurea_core/quarter_close.py`, B-514). Figures, tables and chips:
 * each step's state is read from evidence, and every measure opens to the records behind its passes and misses. */

interface Row { record: string; result: string; detail: string }
interface Step {
  key: string; label: string; state: string; state_label: string; part: number; whole: number; rows: Row[]; notes: string[];
  held: string[]; owner: string | null; due_on: string | null; due_day: number | null; done_day: number | null; overdue: boolean;
  funnel?: { due: number; drafted: number; released: number; delivered: number };
}
interface Measure {
  key: string; label: string; state: "assessed" | "not_assessed" | "not_built"; days: number | null;
  figures: { label: string; part: number; whole: number; share: number | null }[]; rows: Row[]; notes: string[];
}
export interface QuarterClosePayload {
  quarter: { label: string; from: string; to: string; finished: boolean };
  opened: { by: string; on: string; households: number } | null;
  households: number;
  calendar: string;
  tax_season: boolean;
  steps: Step[];
  measures: Measure[];
}

const TONE: Record<string, string> = { done: "text-ok", part: "text-warn", open: "text-warn", not_assessed: "text-ink-muted", not_due: "text-ink-muted" };
const RESULT: Record<string, [string, string]> = { pass: ["Pass", "text-ok"], miss: ["Miss", "text-warn"], not_assessed: ["Not assessed", "text-ink-muted"] };

function Records({ rows, testid }: { rows: Row[]; testid: string }) {
  if (!rows.length) return null;
  return (
    <details className="text-xs" data-testid={testid}>
      <summary className="cursor-pointer text-ink-muted">{rows.length} record(s)</summary>
      <table className="mt-1 w-full">
        <tbody className="divide-y divide-border-soft text-ink">
          {rows.map((r, n) => (
            <tr key={n}>
              <td className="py-1 pr-3">{r.record}</td>
              <td className="py-1 pr-3"><span className={`chip ${RESULT[r.result]?.[1] ?? ""}`}>{RESULT[r.result]?.[0] ?? r.result}</span></td>
              <td className="py-1">{r.detail}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </details>
  );
}

export function QuarterCloseCard({ result }: { result: QuarterClosePayload }) {
  const q = result.quarter;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="quarter-close-card">
      <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
        <div className="text-sm font-medium text-ink">
          Close · {q.label} <span className="font-mono text-xs tabular-nums text-ink-muted">{q.from} to {q.to}</span>
        </div>
        <div className="flex flex-wrap gap-1.5">
          <span className="chip text-ink-muted" data-testid="quarter-close-opened">
            {result.opened ? `Opened ${result.opened.on} · ${who(result.opened.by)}` : "Not opened"}
          </span>
          <span className="chip text-ink-muted">{result.households} household(s)</span>
          <span className="chip text-ink-muted">{result.calendar}</span>
          {result.tax_season && <span className="chip text-warn" data-testid="quarter-close-tax-season">Tax season</span>}
        </div>
      </div>

      <div className="overflow-x-auto border-t border-border-soft" data-testid="quarter-close-steps">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
              {["Step", "State", "Count", "Owner", "Planned", "Done", "Held"].map((h) => <th key={h} className="px-3 py-1.5 font-medium">{h}</th>)}
            </tr>
          </thead>
          <tbody className="divide-y divide-border-soft align-top text-ink">
            {result.steps.map((s) => (
              <tr key={s.key} data-testid={`quarter-close-step-${s.key}`}>
                <td className="px-3 py-1.5">
                  {s.label}
                  <div className="flex flex-wrap gap-1">{s.notes.map((n) => <span key={n} className="chip text-ink-muted">{n}</span>)}</div>
                  <Records rows={s.rows} testid={`quarter-close-records-${s.key}`} />
                </td>
                <td className="px-3 py-1.5"><span className={`chip ${TONE[s.state] ?? ""}`}>{s.state_label}</span></td>
                <td className="px-3 py-1.5 font-mono text-xs tabular-nums">
                  {s.whole ? `${s.part} / ${s.whole}` : "-"}
                  {s.funnel && <div className="text-ink-muted">drafted {s.funnel.drafted} · delivered {s.funnel.delivered}</div>}
                </td>
                <td className="px-3 py-1.5">{s.owner ?? <span className="chip text-ink-muted">No owner</span>}</td>
                <td className="px-3 py-1.5 font-mono text-xs tabular-nums">
                  {s.due_on ? `T+${s.due_day} · ${s.due_on}` : "-"}
                  {s.overdue && <div><span className="chip text-crit">Overdue</span></div>}
                </td>
                <td className="px-3 py-1.5 font-mono text-xs tabular-nums">{s.done_day != null ? `T+${s.done_day}` : "-"}</td>
                <td className="px-3 py-1.5 text-xs">{s.held.length ? s.held.slice(0, 4).join(", ") + (s.held.length > 4 ? ` +${s.held.length - 4}` : "") : "-"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="grid grid-cols-1 gap-2 border-t border-border-soft p-3 sm:grid-cols-2" data-testid="quarter-close-measures">
        {result.measures.map((m) => (
          <div key={m.key} className="rounded border border-border-soft px-2 py-1.5" data-testid={`quarter-close-measure-${m.key}`}>
            <div className="text-[10px] uppercase tracking-wide text-ink-muted">{m.label}</div>
            {m.days != null ? (
              <div className="font-mono text-sm tabular-nums text-ink">{m.days} business day(s)</div>
            ) : m.state === "assessed" ? (
              m.figures.map((f) => (
                <div key={f.label} className="flex justify-between gap-2 text-sm text-ink">
                  <span className="text-xs text-ink-muted">{f.label}</span>
                  <span className="font-mono tabular-nums">{f.whole ? `${f.part} / ${f.whole}` : "Not assessed"}</span>
                </div>
              ))
            ) : (
              <div className="text-sm text-ink-muted">{m.state === "not_built" ? "Not built" : "Not assessed"}</div>
            )}
            <div className="flex flex-wrap gap-1">{m.notes.filter((n) => n !== "Not built").map((n) => <span key={n} className="chip text-ink-muted">{n}</span>)}</div>
            <Records rows={m.rows} testid={`quarter-close-measure-records-${m.key}`} />
          </div>
        ))}
      </div>
    </div>
  );
}
