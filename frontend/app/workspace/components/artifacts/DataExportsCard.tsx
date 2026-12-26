/** Exports of the firm's own records (B-615, B-653): the three CSV files and the JSON file of contract records with their
 * row counts, what no file carries, how the JSON file masks its nested details, and the exports on the audit log. Figures, tables and chips only; a file downloads from the Data exports page. */
import type { ReactNode } from "react";
import { reviewDay } from "./ReviewsCard";
import { units } from "@/lib/format";

/** A date as the firm reads it; an instant keeps its day. */
const day = (v: any) => (v ? reviewDay(String(v).slice(0, 10)) : "—");
const WRAP = "max-w-full whitespace-normal text-left";

const th = "px-3 py-1.5 font-medium";
const td = "px-3 py-1.5 align-top";
const head = "text-left text-[10px] uppercase tracking-wide text-ink-muted";
const title = "border-b border-border-soft px-3 py-1.5 text-xs font-medium text-ink";

export function DataExportChips({ result }: { result: any }) {
  return (
    <>
      <span className="chip text-ink-muted" data-testid="data-exports-format">{result.format}</span>
      <span className="chip text-warn" data-testid="data-exports-pan">PAN masked</span>
      <span className="chip text-ink-muted" data-testid="data-exports-who">{String(result.made_by).toLowerCase()}</span>
      <span className="chip tabular-nums text-ink-muted" data-testid="data-exports-count">{result.exports_shown} on the audit log</span>
    </>
  );
}

/** The files. `action` is the page's download button for a file; the conversation's card has none. */
export function DataExportFiles({ result, action }: { result: any; action?: (key: string, label: string) => ReactNode }) {
  return (
    <div data-testid="data-export-files">
      <div className={title}>Files</div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead><tr className={head}><th className={th}>File</th><th className={`${th} text-right`}>Rows</th><th className={`${th} text-right`}>Columns</th>{action && <th className={th} />}</tr></thead>
          <tbody className="divide-y divide-border-soft">
            {result.datasets.map((d: any) => (
              <tr key={d.key} data-testid="data-export-file">
                <td className={`${td} text-ink`}>{d.label}{d.format && <span className="chip ml-1.5 text-ink-muted" data-testid="data-export-file-format">{d.format}</span>}</td>
                <td className={`${td} text-right tabular-nums text-ink`}>{units(d.rows)}</td>
                <td className={`${td} text-right tabular-nums text-ink-muted`}>{d.columns ?? "—"}</td>
                {action && <td className={`${td} text-right`}>{action(d.key, d.label)}</td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="flex flex-wrap items-center gap-1 border-t border-border-soft px-3 py-2" data-testid="data-export-left-out">
        <span className="mr-1 text-[10px] uppercase tracking-wide text-ink-muted">Not in any file</span>
        {result.left_out.map((x: string) => <span key={x} className="chip text-ink-muted">{x}</span>)}
      </div>
      {result.json_only?.length > 0 && (
        <div className="flex flex-wrap items-center gap-1 border-t border-border-soft px-3 py-2" data-testid="data-export-json-only">
          <span className="mr-1 text-[10px] uppercase tracking-wide text-ink-muted">JSON file only</span>
          {result.json_only.map((x: string) => <span key={x} className="chip text-ink-muted">{x}</span>)}
        </div>
      )}
      {result.masking && (
        <div className="flex flex-wrap items-center gap-1 border-t border-border-soft px-3 py-2" data-testid="data-export-masking">
          <span className="mr-1 text-[10px] uppercase tracking-wide text-ink-muted">Inside the JSON file</span>
          {result.masking.masked.map((x: string) => <span key={x} className="chip text-warn">{x}</span>)}
          {result.masking.left_whole.map((x: string) => <span key={x} className="chip text-ink-muted">{x} · as on record</span>)}
          {result.masking.withheld.map((x: string) => <span key={x} className="chip text-ink-muted">{x} · withheld</span>)}
          <span className="chip text-warn" data-testid="data-export-masking-rule">By field name · free text not read</span>
          <span className="chip tabular-nums text-info" data-testid="data-export-owner-decides">{result.masking.owner_decides.length} for the owner to decide</span>
        </div>
      )}
    </div>
  );
}

export function DataExportsMade({ exports }: { exports: any[] }) {
  return (
    <div data-testid="data-exports-made">
      <div className={title}>Exports made</div>
      {exports.length === 0 ? <div className="px-3 py-2"><span className="chip text-ink-muted">None on the audit log</span></div> : (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead><tr className={head}><th className={th}>Day</th><th className={th}>By</th><th className={th}>File</th><th className={`${th} text-right`}>Rows</th><th className={th}>Scope</th></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {exports.map((e: any, i: number) => (
                <tr key={i} data-testid="data-export-made-row">
                  <td className={`${td} whitespace-nowrap tabular-nums text-ink-muted`}>{day(e.at)}</td>
                  <td className={td}>
                    <span className="text-ink">{e.by}</span>
                    {e.role && <span className="chip ml-1 text-ink-muted">{String(e.role).replace(/_/g, " ")}</span>}
                  </td>
                  <td className={`${td} text-ink`}>{e.label}</td>
                  <td className={`${td} text-right tabular-nums text-ink`}>{units(e.rows)}</td>
                  <td className={td}><div className="flex flex-wrap gap-1">
                    <span className="chip text-ink-muted">{e.scope === "household" ? (e.household ?? "one household") : "whole firm"}</span>
                    {e.request && <span className="chip font-mono text-ink-soft">{e.request}</span>}
                    {e.format && <span className="chip text-ink-muted">{e.format}</span>}
                    {e.pan && <span className="chip text-ink-muted">PAN {e.pan}</span>}
                    {e.masked_fields != null && (
                      <span className="chip tabular-nums text-ink-muted" data-testid="data-export-made-fields">
                        {e.masked_fields} fields masked · {e.whole_fields} whole · {e.withheld_fields} withheld
                      </span>
                    )}
                  </div></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function DataExportsCard({ result }: { result: any }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="data-exports-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">Data exports</span>
        <DataExportChips result={result} />
      </div>
      <DataExportFiles result={result} />
      <DataExportsMade exports={(result.exports ?? []).slice(0, 5)} />
    </div>
  );
}
