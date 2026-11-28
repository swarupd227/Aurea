/** The workings behind the planning returns (aurea_core/cma_build_up.py, B-428): each return's components with their
 * dates and sources, cross-checks shown beside the figures in use, and the equity return at stated exit multiples.
 * Tables and chips. */
import { firmLocale } from "@/lib/format";

interface Component { component: string; label: string; unit: "rate" | "multiple"; in_sum: boolean; sign: number; value: number | null; source: string | null; as_of: string | null }
export interface BuildUp { class: string; label: string; arithmetic: string; recorded: boolean; complete: boolean; missing: string[]; uses: "components" | "existing figure"; in_use: number; whose: string; components: Component[] }
export interface CrossCheck { figure: string; label: string; unit: string; value: number; in_use: number | null; difference: number | null; source: string; as_of: string }

const pct = (v: number) => `${(v * 100).toFixed(2).replace(/\.?0+$/, "")}%`;
const signed = (v: number) => `${v > 0 ? "+" : ""}${pct(v)}`;
const shown = (unit: string, v: number | null) => (v == null ? "not set" : unit === "rate" ? pct(v) : unit === "multiple" ? `${v}x` : String(v));
export const calendarDay = (iso: string | null | undefined) => (iso ? new Date(`${iso.slice(0, 10)}T00:00:00`).toLocaleDateString(firmLocale(), { day: "numeric", month: "short", year: "numeric" }) : "—");

function Head({ children }: { children: React.ReactNode }) {
  return <th className="px-3 py-1.5 text-left font-mono text-[11px] font-normal uppercase tracking-wider text-ink-muted">{children}</th>;
}

export function CmaBuildUp({ rows }: { rows: BuildUp[] }) {
  const recorded = rows.filter((r) => r.recorded);
  if (!recorded.length) return null;
  return (
    <>
      {recorded.map((r) => (
        <div key={r.class} className="border-t border-border-soft" data-testid="cma-build-up">
          <div className="flex flex-wrap items-center gap-2 px-3 py-2">
            <span className="text-sm font-medium text-ink">{r.label} return</span>
            <span className="chip tabular-nums text-ink">{pct(r.in_use)}</span>
            <span className={`chip ${r.uses === "components" ? "text-ok" : "text-warn"}`}>{r.uses === "components" ? "from components" : "existing figure"}</span>
            <span className="chip text-ink-muted">{r.arithmetic}</span>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead><tr><Head>Component</Head><Head>Value</Head><Head>As of</Head><Head>Source</Head></tr></thead>
              <tbody className="divide-y divide-border-soft">
                {r.components.map((c) => (
                  <tr key={c.component} data-testid="cma-component">
                    <td className="px-3 py-1.5 text-ink">
                      {c.sign < 0 && <span className="mr-1 text-ink-muted">less</span>}{c.label}
                      {!c.in_sum && <span className="chip ml-2 text-ink-muted">sensitivity only</span>}
                    </td>
                    <td className="px-3 py-1.5 whitespace-nowrap tabular-nums text-ink">
                      {c.value == null ? <span className={`chip ${c.in_sum ? "text-warn" : "text-ink-muted"}`}>not recorded</span> : shown(c.unit, c.value)}
                    </td>
                    <td className="px-3 py-1.5 whitespace-nowrap text-xs text-ink-muted">{calendarDay(c.as_of)}</td>
                    <td className="px-3 py-1.5 text-xs text-ink-muted">{c.source ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ))}
    </>
  );
}

export function CmaCrossChecks({ rows }: { rows: CrossCheck[] }) {
  if (!rows.length) return null;
  return (
    <div className="border-t border-border-soft" data-testid="cma-cross-checks">
      <div className="flex flex-wrap items-center gap-2 px-3 py-2">
        <span className="text-sm font-medium text-ink">Cross-checks</span>
        <span className="chip text-ink-muted">not used in any projection</span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead><tr><Head>Figure</Head><Head>In use</Head><Head>Theirs</Head><Head>Gap</Head><Head>As of</Head><Head>Source</Head></tr></thead>
          <tbody className="divide-y divide-border-soft">
            {rows.map((c) => (
              <tr key={`${c.figure}|${c.source}`} data-testid="cma-cross-check">
                <td className="px-3 py-1.5 text-ink">{c.label}</td>
                <td className="px-3 py-1.5 whitespace-nowrap tabular-nums text-ink">{shown(c.unit, c.in_use)}</td>
                <td className="px-3 py-1.5 whitespace-nowrap tabular-nums">{shown(c.unit, c.value)}</td>
                <td className="px-3 py-1.5 whitespace-nowrap tabular-nums text-ink-muted">{c.difference == null ? "—" : c.unit === "rate" ? signed(c.difference) : c.difference}</td>
                <td className="px-3 py-1.5 whitespace-nowrap text-xs text-ink-muted">{calendarDay(c.as_of)}</td>
                <td className="px-3 py-1.5 text-xs text-ink-muted">{c.source}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function ValuationSensitivityCard({ result }: { result: any }) {
  const rows: any[] = Array.isArray(result.rows) ? result.rows : [];
  const household = result.household ?? null;
  const goals: { id: string; goal: string; in_use: number }[] = household?.goals ?? [];
  const start = result.starting_multiple ?? {};
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="valuation-sensitivity-card">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Equity return by exit multiple</div>
        <span className="chip tabular-nums text-ink">in use {pct(result.in_use?.value ?? 0)}</span>
        {result.vintage ? <span className="chip tabular-nums text-ink-muted">vintage {result.vintage}</span> : result.version && <span className="chip tabular-nums text-ink-muted">v{result.version}</span>}
        <span className="chip text-ink-muted">estimate</span>
        <span className="chip text-ink-muted">not saved</span>
      </div>
      <div className="flex flex-wrap gap-2 px-3 py-2">
        <span className="chip tabular-nums text-ink-muted" title={result.growth?.source}>growth {pct(result.growth?.value ?? 0)} · {calendarDay(result.growth?.as_of)}</span>
        <span className="chip tabular-nums text-ink-muted" title={result.dividend_yield?.source}>dividend yield {pct(result.dividend_yield?.value ?? 0)} · {calendarDay(result.dividend_yield?.as_of)}</span>
        <span className="chip tabular-nums text-ink-muted" title={start.source ?? undefined}>from {start.value}x · {start.basis}{start.as_of ? ` · ${calendarDay(start.as_of)}` : ""}</span>
        <span className="chip tabular-nums text-ink-muted">{result.years} years</span>
        {household && <span className="chip text-ink-muted">{household.name}</span>}
        {household?.equity_share != null && <span className="chip tabular-nums text-ink-muted">equity {pct(household.equity_share)} of the pool</span>}
        {household && <span className="chip text-warn">goals: return applied to {result.applied}</span>}
        {household && !goals.length && <span className="chip text-warn">no goals on file · not assessed</span>}
      </div>
      <div className="overflow-x-auto border-t border-border-soft">
        <table className="w-full text-sm">
          <thead>
            <tr>
              <Head>Exit multiple</Head><Head>Valuation change a year</Head><Head>Equity return</Head><Head>Against in use</Head>
              {goals.map((g) => <Head key={g.id}>{g.goal} · now {pct(g.in_use)}</Head>)}
            </tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {rows.map((r) => (
              <tr key={r.exit_multiple} data-testid="valuation-sensitivity-row">
                <td className="px-3 py-1.5 tabular-nums text-ink">{r.exit_multiple}x</td>
                <td className="px-3 py-1.5 tabular-nums">{signed(r.valuation_change)}</td>
                <td className="px-3 py-1.5 tabular-nums text-ink">{pct(r.return)}</td>
                <td className="px-3 py-1.5 tabular-nums text-ink-muted">{signed(r.difference)}</td>
                {goals.map((g) => {
                  const got = (r.goals ?? []).find((x: any) => x.id === g.id);
                  return (
                    <td key={g.id} className="px-3 py-1.5 whitespace-nowrap tabular-nums text-ink">
                      {got ? pct(got.success_probability) : "—"}
                      {got && !!got.change && <span className="ml-1 text-xs text-ink-muted">{signed(got.change)}</span>}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
