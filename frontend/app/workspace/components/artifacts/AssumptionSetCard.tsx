/** The firm's planning assumptions, one versioned record (aurea_core/assumptions.py, B-174): each figure with whose it
 * is and its source, the version standing, recent versions, and the households a new version moved. The vintage, the
 * return build-ups and the cross-checks are B-428's (CmaWorkings). Tables and chips. */
import { money, firmLocale } from "@/lib/format";
import { CmaBuildUp, CmaCrossChecks, calendarDay } from "./CmaWorkings";

interface Figure { key: string; label: string; unit: "rate" | "age" | "months" | "days" | "money"; value: number | null; whose: "firm" | "market" | "platform" | "none"; source: string; not_local?: string; carries?: string }
interface Moved { household: string; biggest_change: number; on_track_changed: boolean; adviser: string | null }
interface Refresh { run?: boolean; line?: number; line_assumed?: boolean; measured?: number; not_measured?: number; moved?: Moved[]; tasks?: number }
interface Version { version: number; made: string | null; by: string; reason: string; changed: string[]; refresh: Refresh; vintage?: string | null; vintage_on?: string | null }

const pct = (v: number) => `${(v * 100).toFixed(2).replace(/\.?0+$/, "")}%`;
const shown = (f: Figure, ccy?: string) => (f.value == null ? "not set" : f.unit === "rate" ? pct(f.value) : f.unit === "age" ? String(f.value)
  : f.unit === "money" ? money(f.value, ccy || "USD") : `${f.value} ${f.unit}`);
const day = (iso: string | null) => (iso ? new Date(iso).toLocaleDateString(firmLocale(), { day: "numeric", month: "short", year: "numeric" }) : "—");
const tone = { firm: "text-ok", market: "text-info", platform: "text-ink-muted", none: "text-warn" } as const;

function Head({ children }: { children: React.ReactNode }) {
  return <th className="px-3 py-1.5 text-left font-mono text-[11px] font-normal uppercase tracking-wider text-ink-muted">{children}</th>;
}

export function AssumptionSetCard({ result }: { result: any }) {
  const figures: Figure[] = Array.isArray(result.figures) ? result.figures : [];
  const history: Version[] = Array.isArray(result.history) ? result.history : [];
  const recorded: Version | null = result.recorded ?? null;
  const changed = new Set<string>(recorded?.changed ?? []);
  const moved = recorded?.refresh?.moved ?? [];
  const vintage = result.vintage ?? null;
  const named = history.some((v) => v.vintage);
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="assumption-set-card">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Planning assumptions</div>
        <span className="chip tabular-nums text-ink">{result.version ? `v${result.version}` : "no version recorded"}</span>
        {result.by && <span className="chip text-ink-muted">{result.by} · {day(result.made)}</span>}
        <span className="chip text-ink-muted tabular-nums">{figures.filter((f) => f.whose === "firm").length}/{figures.length} firm</span>
        {vintage?.vintage && <span className="chip tabular-nums text-ink" data-testid="cma-vintage">vintage {vintage.vintage} · {calendarDay(vintage.vintage_on)}</span>}
        {vintage && !vintage.vintage && vintage.latest_named && (
          <span className="chip tabular-nums text-warn" data-testid="cma-vintage">changed since vintage {vintage.latest_named.vintage}</span>
        )}
        {result.methodology && <span className="chip tabular-nums text-ink-muted" title={result.methodology.text} data-testid="cma-methodology">methodology · v{result.methodology.stated_in}</span>}
      </div>

      {recorded?.refresh?.run && (
        <div className="border-b border-border-soft" data-testid="assumption-refresh">
          <div className="flex flex-wrap gap-2 px-3 py-2">
            <span className="chip tabular-nums text-ink">{recorded.refresh.measured ?? 0} measured</span>
            <span className={`chip tabular-nums ${moved.length ? "text-warn" : "text-ok"}`}>{moved.length} past the line</span>
            <span className="chip tabular-nums text-ink-muted">
              line {pct(recorded.refresh.line ?? 0)}{recorded.refresh.line_assumed ? " · platform default" : ""}
            </span>
            {!!recorded.refresh.not_measured && <span className="chip tabular-nums text-ink-muted">{recorded.refresh.not_measured} with no goals</span>}
            {(recorded.refresh as any).retirement_not_measured && <span className="chip text-warn">healthcare moves retirement plans · not measured here</span>}
          </div>
          {moved.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead><tr><Head>Household</Head><Head>Largest move</Head><Head>On track</Head><Head>Task for</Head></tr></thead>
                <tbody className="divide-y divide-border-soft">
                  {moved.map((m) => (
                    <tr key={m.household}>
                      <td className="px-3 py-1.5 text-ink">{m.household}</td>
                      <td className="px-3 py-1.5 tabular-nums">{pct(m.biggest_change)}</td>
                      <td className="px-3 py-1.5">{m.on_track_changed ? <span className="chip text-warn">changed</span> : <span className="text-ink-muted">—</span>}</td>
                      <td className="px-3 py-1.5 text-ink-muted">{m.adviser ?? "unassigned"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {figures.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr><Head>Figure</Head><Head>Value</Head><Head>Whose</Head><Head>Source</Head></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {figures.map((f) => (
                <tr key={f.key} data-testid="assumption-figure">
                  <td className="px-3 py-1.5 text-ink">
                    {f.label}
                    {changed.has(f.key) && <span className="chip ml-2 text-ink">changed</span>}
                  </td>
                  <td className="px-3 py-1.5 whitespace-nowrap tabular-nums text-ink">{shown(f, result.currency)}</td>
                  <td className="px-3 py-1.5">
                    <span className={`chip ${f.not_local ? "text-warn" : tone[f.whose]}`}>{f.not_local ?? f.whose}</span>
                    {f.carries && <span className="chip ml-1 text-ink-muted">carries {f.carries}</span>}
                  </td>
                  <td className="px-3 py-1.5 text-xs text-ink-muted">{f.source}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <CmaBuildUp rows={Array.isArray(result.build_up) ? result.build_up : []} />
      <CmaCrossChecks rows={Array.isArray(result.cross_checks) ? result.cross_checks : []} />

      {history.length > 1 && (
        <div className="overflow-x-auto border-t border-border-soft">
          <table className="w-full text-sm">
            <thead><tr><Head>Version</Head><Head>Recorded</Head><Head>By</Head><Head>Figures</Head><Head>Moved</Head>{named && <Head>Vintage</Head>}</tr></thead>
            <tbody className="divide-y divide-border-soft">
              {history.map((v) => (
                <tr key={v.version}>
                  <td className="px-3 py-1.5 tabular-nums text-ink">v{v.version}</td>
                  <td className="px-3 py-1.5 whitespace-nowrap text-xs text-ink-muted">{day(v.made)}</td>
                  <td className="px-3 py-1.5 text-ink-muted" title={v.reason}>{v.by}</td>
                  <td className="px-3 py-1.5 tabular-nums">{v.changed.length}</td>
                  <td className="px-3 py-1.5 tabular-nums">{v.refresh?.run ? v.refresh.tasks ?? 0 : "—"}</td>
                  {named && <td className="px-3 py-1.5 whitespace-nowrap tabular-nums text-ink-muted">{v.vintage ?? "—"}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
