import { money, num } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";
import { ProgramStatusChip } from "./ProgramSelectionCard";

/** B-441: what each program costs a year, side by side for one household. Every figure comes from a record named on it;
 * a line with nothing on file reads "not assessed" and its column has no total. Columns stand in the ladder's order and
 * nothing here ranks or recommends one. */

const LINES: { key: string; label: string }[] = [
  { key: "product", label: "Ratios or management fee" },
  { key: "custody", label: "Custody" },
  { key: "other", label: "Other charges" },
  { key: "advice_fee", label: "Advice fee" },
];

const percent = (v: number | null | undefined) => (v === null || v === undefined ? null : `${num(v, 3)}%`);

/** Where a column stands on the selection: the strongest of its programs, as the ladder reads it. */
const strongest = (standing: Record<string, string> | undefined) =>
  ["chosen", "shortlisted", "deferred", "declined"].find((s) => Object.values(standing ?? {}).includes(s));

function SourceChip({ source }: { source: any }) {
  if (!source) return null;
  return (
    <span className="chip text-ink-muted" title={`${source.document}${source.recorded_by ? ` · ${source.recorded_by}` : ""}`}>
      {reviewDay(source.as_of)}
    </span>
  );
}

function Cell({ line, currency }: { line: any; currency: string }) {
  if (!line) return null;
  if (line.state === "not_assessed") return <span className="chip text-warn" title={line.said} data-testid="program-cost-missing">not assessed</span>;
  if (line.state === "not_charged") return <span className="chip text-ink-muted" title={line.said}>not charged</span>;
  return (
    <div className="flex flex-col items-end gap-0.5" title={line.said}>
      <span className="font-mono tabular-nums text-ink">{money(line.amount, currency)}</span>
      {percent(line.pct) && <span className="font-mono tabular-nums text-ink-muted">{percent(line.pct)}</span>}
      {line.state === "none_stated" && <span className="chip text-ink-muted">states none</span>}
      <SourceChip source={line.source} />
    </div>
  );
}

function Performance({ p }: { p: any }) {
  if (!p) return <span className="text-ink-muted">—</span>;
  if (p.state === "not_recorded") return <span className="chip text-warn" title={p.said}>not recorded</span>;
  if (p.state === "none") return <span className="chip text-ink-muted" title={p.said}>states none</span>;
  return (
    <div className="flex flex-col items-end gap-0.5" title={p.said} data-testid="program-cost-performance">
      <span className="chip text-warn">{p.pct !== null && p.pct !== undefined ? `${num(p.pct, 2)}%` : "terms"}</span>
      {p.hurdle_pct !== null && p.hurdle_pct !== undefined && <span className="chip text-ink-muted">hurdle {num(p.hurdle_pct, 2)}%</span>}
      {p.high_water_mark !== null && p.high_water_mark !== undefined && (
        <span className="chip text-ink-muted">{p.high_water_mark ? "high-water mark" : "no high-water mark"}</span>
      )}
    </div>
  );
}

/** The schemes behind a model column's expense ratios. */
function Schemes({ stack }: { stack: any }) {
  const rows: any[] = stack.lines.find((l: any) => l.line === "product")?.detail ?? [];
  if (rows.length === 0) return null;
  return (
    <details data-testid="program-cost-schemes">
      <summary className="cursor-pointer text-[10px] uppercase tracking-wide text-ink-muted">{stack.title}: schemes</summary>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <tbody className="divide-y divide-border-soft">
            {rows.map((r, i) => (
              <tr key={`${r.symbol ?? r.asset_class}-${i}`}>
                <td className="py-1 pr-3 text-ink">{r.scheme ?? r.symbol ?? r.asset_class}</td>
                <td className="py-1 pr-3 text-right font-mono tabular-nums text-ink-muted">{num(r.weight * 100, 1)}%</td>
                <td className="py-1 pr-3 text-right">
                  {r.ter === null ? <span className="chip text-warn" title={r.needs}>not on file</span>
                    : <span className="font-mono tabular-nums text-ink">{num(r.ter, 3)}%</span>}
                </td>
                <td className="py-1 text-right">{r.as_of && <span className="chip text-ink-muted" title={r.document}>{reviewDay(r.as_of)}</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}

export function ProgramCostTable({ view }: { view: any }) {
  const stacks: any[] = view.stacks ?? [];
  const ccy: string = view.currency;
  const cap = view.fee_cap;
  return (
    <div className="space-y-2" data-testid="program-costs">
      <div className="flex flex-wrap gap-1.5" data-testid="program-cost-basis">
        {view.amount === null || view.amount === undefined
          ? <span className="chip text-warn">no amount on file</span>
          : <span className="chip text-ink" title={view.amount_basis}>on {money(view.amount, ccy)}</span>}
        <span className={`chip ${view.basis?.missing ? "text-warn" : "text-ink-muted"}`} title={view.basis?.missing ?? undefined}>
          mix: {view.basis?.said}
        </span>
        <span className="chip text-ink-muted">as of {reviewDay(view.as_of)}</span>
        <span className="chip text-ink-muted" title={view.no_figure}>recorded figures only</span>
        <span className="chip text-ink-muted" title={view.note}>not a recommendation</span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs" data-testid="program-cost-table">
          <thead>
            <tr className="text-left">
              <th className="py-1.5 pr-3" />
              {stacks.map((s) => (
                <th key={s.key} className="min-w-[9rem] px-2 py-1.5 text-right align-top font-medium" data-testid={`program-cost-column-${s.program}`}>
                  <div className="text-ink">{s.title}</div>
                  <div className="mt-1 flex flex-wrap justify-end gap-1">
                    {s.provider && <span className="chip text-ink-muted" title={s.product ?? s.provider}>{s.provider}</span>}
                    {!s.offered && <span className="chip text-warn" title={s.offered_note} data-testid="program-cost-not-offered">comparison only</span>}
                    {strongest(s.standing) && <ProgramStatusChip status={strongest(s.standing)} />}
                    {s.amount_below_minimum && <span className="chip text-warn" title={s.gate?.said}>under ticket minimum</span>}
                  </div>
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {LINES.map((row) => (
              <tr key={row.key}>
                <td className="py-1.5 pr-3 align-top text-ink-muted">{row.label}</td>
                {stacks.map((s) => (
                  <td key={s.key} className="px-2 py-1.5 text-right align-top">
                    <Cell line={s.lines.find((l: any) => l.line === row.key)} currency={ccy} />
                  </td>
                ))}
              </tr>
            ))}
            <tr data-testid="program-cost-totals">
              <td className="py-1.5 pr-3 align-top font-medium text-ink">Yearly total</td>
              {stacks.map((s) => (
                <td key={s.key} className="px-2 py-1.5 text-right align-top">
                  {s.total === null ? <span className="chip text-warn" title={(s.missing ?? []).join(" · ")}>not assessed</span> : (
                    <div className="flex flex-col items-end gap-0.5">
                      <span className="font-mono text-sm font-medium tabular-nums text-ink">{money(s.total, ccy)}</span>
                      {percent(s.total_pct) && <span className="font-mono tabular-nums text-ink-muted">{percent(s.total_pct)}</span>}
                      {s.total_note && <span className="chip text-warn">before performance fee</span>}
                    </div>
                  )}
                </td>
              ))}
            </tr>
            <tr>
              <td className="py-1.5 pr-3 align-top text-ink-muted">Performance fee</td>
              {stacks.map((s) => <td key={s.key} className="px-2 py-1.5 text-right align-top"><Performance p={s.performance} /></td>)}
            </tr>
            <tr>
              <td className="py-1.5 pr-3 align-top text-ink-muted">Exit terms</td>
              {stacks.map((s) => (
                <td key={s.key} className="px-2 py-1.5 text-right align-top">
                  {(s.exit_terms ?? []).length === 0 ? <span className="chip text-ink-muted">not recorded</span>
                    : <span className="chip text-ink" title={s.exit_terms.join(" · ")} data-testid="program-cost-exit">as recorded</span>}
                </td>
              ))}
            </tr>
          </tbody>
        </table>
      </div>
      <div className="flex flex-wrap gap-1.5" data-testid="program-cost-gap">
        <span className={`chip ${view.gap?.ratios === null ? "text-ink-muted" : "text-ink"}`} title={view.gap?.said}>
          regular less direct, ratios: {view.gap?.ratios === null ? "not assessed" : money(view.gap?.ratios, ccy)}
        </span>
        <span className={`chip ${view.gap?.all_in === null ? "text-ink-muted" : "text-ink"}`} title={view.gap?.said}>
          all in: {view.gap?.all_in === null ? "not assessed" : money(view.gap?.all_in, ccy)}
        </span>
        <span className={`chip ${cap?.over ? "text-crit" : "text-ink-muted"}`} title={cap?.said} data-testid="program-cost-cap">
          fee cap: {cap?.state === "read" ? `${money(cap.cap, ccy)}${cap.over ? " · over" : ""}` : cap?.state === "exempt" ? "not capped" : "not assessed"}
        </span>
        {cap?.excludes_gst && <span className="chip text-ink-muted">cap excludes GST · unreviewed</span>}
        {(cap?.figures ?? []).some((f: any) => f.counsel?.state !== "confirmed") && <span className="chip text-ink-muted">cap figures not reviewed</span>}
      </div>
      {view.compounding && (
        <div className="flex flex-wrap gap-1.5" data-testid="program-cost-compounding" title={view.compounding.said}>
          <span className="chip text-ink">{view.compounding.years} years</span>
          {view.compounding.state === "worked" ? (
            <>
              <span className="chip text-ink-muted">return {num(view.compounding.return * 100, 2)}% before fees</span>
              <span className="chip text-ink">direct {money(view.compounding.direct, ccy)}</span>
              <span className="chip text-ink">regular {money(view.compounding.regular, ccy)}</span>
              <span className="chip text-ink">difference {money(view.compounding.difference, ccy)}</span>
              <span className="chip text-warn">arithmetic, not a forecast</span>
            </>
          ) : <span className="chip text-warn">not assessed</span>}
        </div>
      )}
      {stacks.filter((s) => s.key === "direct" || s.key === "regular").map((s) => <Schemes key={s.key} stack={s} />)}
      <div className="flex flex-wrap gap-1.5" data-testid="program-cost-excluded">
        <span className="chip text-ink-muted" title={(view.not_included ?? []).join(" · ")}>
          not in totals: performance fees, exit charges, tax, GST and trading costs unless recorded
        </span>
      </div>
    </div>
  );
}

/** One cost document as recorded. */
function Quote({ q }: { q: any }) {
  const charge = (label: string, p: number | null, a: number | null) =>
    p === null && a === null ? null : (
      <span className="chip text-ink">{label} {[p === null ? null : `${num(p, 4)}%`, a === null ? null : money(a)].filter(Boolean).join(" + ")}</span>
    );
  return (
    <div className="flex flex-wrap gap-1.5" data-testid="program-quote">
      <span className="chip text-ink">{q.program_label}{q.plan ? ` · ${q.plan}` : ""}</span>
      <span className="chip text-ink-muted" title={q.product ?? q.provider}>{q.provider}</span>
      <span className="chip text-ink-muted">{q.household ?? "any client"}</span>
      {charge("fee", q.fixed_pct, q.fixed_amount)}
      {charge("custody", q.custody_pct, q.custody_amount)}
      {charge(q.other_label ?? "other", q.other_pct, q.other_amount)}
      {q.performance_pct !== null && <span className="chip text-warn" title={q.performance_terms ?? undefined}>performance {num(q.performance_pct, 2)}%</span>}
      {q.exit_terms && <span className="chip text-ink-muted" title={q.exit_terms}>exit terms</span>}
      <span className="chip text-ink-muted" title={q.document}>{reviewDay(q.as_of)}</span>
      {!q.offered && <span className="chip text-warn" title={q.offered_note}>comparison only</span>}
    </div>
  );
}

export function ProgramCostsCard({ result }: { result: any }) {
  if (!result?.applies) return null;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="program-costs-card">
      <div className="border-b border-border-soft px-3 py-2 text-sm font-medium text-ink">
        {result.quote ? "Program cost document" : `Yearly cost by program · ${result.household}`}
      </div>
      <div className="px-3 py-2">{result.quote ? <Quote q={result.quote} /> : <ProgramCostTable view={result} />}</div>
    </div>
  );
}
