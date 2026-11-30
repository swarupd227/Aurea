import { money as firmMoney } from "@/lib/format";
interface StdDev {
  value: number | null;
  annualised?: boolean;
  months_used: number;
  months_required_for_gips: number;
  meets_gips_minimum: boolean;
}

interface Benchmark {
  symbol: string;
  return: number;
}

interface BenchmarkChange {
  date: string | null;
  from_label: string;
  to_label: string;
  reason: string | null;
}

/** What the benchmark is and every change to it - a GIPS disclosure, shown measured or not. */
export interface BenchmarkDisclosure {
  label: string | null;
  basis: string | null;
  measured: boolean;
  changes: BenchmarkChange[];
  /** Price only or total return, the money and the days of the closes (B-503); older results carry none. */
  series_basis?: string | null;
  series_basis_label?: string | null;
  currency?: string | null;
  start_on?: string | null;
  end_on?: string | null;
  reasons?: string[];
  synthetic_symbols?: string[];
}

/** The benchmark disclosure block: how a blend is computed, and every change with its date and reason. */
export function BenchmarkDisclosureView({ disclosure: d }: { disclosure: BenchmarkDisclosure }) {
  if (!d.basis && d.changes.length === 0) return null;
  return (
    <div className="space-y-1.5 border-t border-border-soft px-3 py-2" data-testid="benchmark-disclosure">
      <div className="font-mono text-[10px] uppercase tracking-wider text-ink-muted">Benchmark disclosure</div>
      {d.basis && <span className="inline-block rounded border border-border px-1.5 py-0.5 text-[11px] text-ink-soft">{d.basis}</span>}
      {d.changes.length > 0 && (
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-ink-muted">
              <th className="py-0.5 pr-2 font-normal">Changed</th>
              <th className="py-0.5 pr-2 font-normal">From</th>
              <th className="py-0.5 pr-2 font-normal">To</th>
              <th className="py-0.5 font-normal">Reason</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {d.changes.map((c, i) => (
              <tr key={i} className="align-top">
                <td className="py-1 pr-2 font-mono tabular-nums text-ink-soft">{c.date ?? "—"}</td>
                <td className="py-1 pr-2 text-ink-soft">{c.from_label}</td>
                <td className="py-1 pr-2 text-ink">{c.to_label}</td>
                <td className="py-1 text-ink-soft">{c.reason ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

/** The one period every composite figure is over (B-502); older results carry none. */
export interface CompositePeriod {
  window?: { start: string; end: string; months: number; under_a_year: boolean; latest_month_ends_differ_from: string | null } | null;
  latest_month?: { month: string; return: number; part_month: boolean } | null;
  gross_return_annualised?: number | null;
  dispersion_accounts?: number;
  months_before_a_gap?: number;
  accounts_not_in_every_month?: string[];
  currencies?: string[];
  synthetic_price_symbols?: string[];
  flat_price_symbols?: string[];
  left_out_symbols?: string[];
  benchmark_disclosure?: BenchmarkDisclosure;
}

/** The composite's period, its benchmark's basis, and whatever limits either. */
export function CompositeChips({ report: r }: { report: CompositePeriod }) {
  const w = r.window;
  const b = r.benchmark_disclosure;
  const chips: { text: string; warn?: boolean }[] = [];
  if (w) {
    chips.push({ text: `${w.start} → ${w.end} · ${w.months} mo` });
    if (w.under_a_year) chips.push({ text: "Under a year, not annualised" });
    if (w.latest_month_ends_differ_from) chips.push({ text: `Some accounts end ${w.latest_month_ends_differ_from}`, warn: true });
    chips.push({ text: "Gross of fees" }, { text: "Securities only" }, { text: "Weighted by value at each month's start" });
  }
  if (b?.label && b.series_basis_label) chips.push({ text: `Benchmark ${b.series_basis_label}`, warn: b.series_basis !== "total_return" });
  if (b?.label && b.currency) chips.push({ text: `Benchmark ${b.currency}` });
  if (b?.start_on && b.end_on) chips.push({ text: `Benchmark closes ${b.start_on} → ${b.end_on}` });
  if (b && !b.measured) (b.reasons ?? []).forEach((x) => chips.push({ text: `Not measured: ${x}`, warn: true }));
  if (b?.synthetic_symbols?.length) chips.push({ text: `Synthetic benchmark price: ${b.synthetic_symbols.join(", ")}`, warn: true });
  if (r.months_before_a_gap) chips.push({ text: `${r.months_before_a_gap} earlier month(s) before a gap left out`, warn: true });
  if (r.accounts_not_in_every_month?.length) chips.push({ text: `Not in every month: ${r.accounts_not_in_every_month.join(", ")}` });
  if ((r.currencies?.length ?? 0) > 1) chips.push({ text: `${r.currencies!.join(" + ")} not converted`, warn: true });
  if (r.synthetic_price_symbols?.length) chips.push({ text: `Synthetic price: ${r.synthetic_price_symbols.join(", ")}`, warn: true });
  if (r.flat_price_symbols?.length) chips.push({ text: `Held flat: ${r.flat_price_symbols.join(", ")}`, warn: true });
  if (r.left_out_symbols?.length) chips.push({ text: `Left out of a month: ${r.left_out_symbols.join(", ")}`, warn: true });
  if (!chips.length) return null;
  return (
    <div className="flex flex-wrap gap-1.5" data-testid="composite-period">
      {chips.map((c) => (
        <span key={c.text} className={`chip ${c.warn ? "text-warn" : "text-ink-muted"}`}>{c.text}</span>
      ))}
    </div>
  );
}

interface CompositeReportPayload extends CompositePeriod {
  name: string;
  strategy: string | null;
  accounts_included: number;
  composite_assets: number;
  gross_return: number | null;
  internal_dispersion: number | null;
  ex_post_std_dev: StdDev;
  benchmark: Benchmark | null;
}

function pct(n: number | null) {
  return n === null ? "—" : `${(n * 100).toFixed(2)}%`;
}
function money(n: number) {
  return firmMoney(n);
}

export function CompositeReportCard({ result }: { result: CompositeReportPayload }) {
  const std = result.ex_post_std_dev;
  const bd = result.benchmark_disclosure;
  const label = bd?.label ?? result.benchmark?.symbol;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface">
      <div className="flex items-center justify-between border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">{result.name}</div>
        <div className="font-mono text-xs tabular-nums text-ink-muted">{result.accounts_included} account(s)</div>
      </div>
      <table className="w-full text-sm">
        <tbody className="divide-y divide-border-soft">
          <tr>
            <td className="px-3 py-1.5 text-ink-muted">Composite assets</td>
            <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink">{money(result.composite_assets)}</td>
          </tr>
          <tr>
            <td className="px-3 py-1.5 text-ink-muted">Gross return</td>
            <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink">{pct(result.gross_return)}</td>
          </tr>
          {result.gross_return_annualised != null && (
            <tr>
              <td className="px-3 py-1.5 text-ink-muted">Gross return, a year</td>
              <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink">{pct(result.gross_return_annualised)}</td>
            </tr>
          )}
          {result.latest_month && (
            <tr>
              <td className="px-3 py-1.5 text-ink-muted">Latest month · {result.latest_month.month}{result.latest_month.part_month ? " (part)" : ""}</td>
              <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink">{pct(result.latest_month.return)}</td>
            </tr>
          )}
          <tr>
            <td className="px-3 py-1.5 text-ink-muted">Internal dispersion{result.dispersion_accounts != null ? ` · ${result.dispersion_accounts} account(s)` : ""}</td>
            <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink">{pct(result.internal_dispersion)}</td>
          </tr>
          <tr>
            <td className="px-3 py-1.5 text-ink-muted">Ex-post std dev{std.annualised === false ? " · monthly" : ""}</td>
            <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink">
              {pct(std.value)}
              <span className={`ml-1.5 text-[11px] ${std.meets_gips_minimum ? "text-ok" : "text-warn"}`}>
                ({std.months_used}/{std.months_required_for_gips}mo)
              </span>
            </td>
          </tr>
          {label && (
            <tr>
              <td className="px-3 py-1.5 text-ink-muted">Benchmark ({label})</td>
              <td className={`px-3 py-1.5 text-right font-mono tabular-nums ${result.benchmark ? "text-ink-muted" : "text-warn"}`}>
                {result.benchmark ? pct(result.benchmark.return) : "not measurable"}
              </td>
            </tr>
          )}
        </tbody>
      </table>
      <div className="border-t border-border-soft px-3 py-2 empty:hidden"><CompositeChips report={result} /></div>
      {bd && <BenchmarkDisclosureView disclosure={bd} />}
    </div>
  );
}
