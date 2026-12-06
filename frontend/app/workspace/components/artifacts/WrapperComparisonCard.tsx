import { money, num } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

/** B-534: a hedged or alternative strategy held as a SIF, a Category III AIF or an advisory-implemented hedge, on one yearly return
 * the adviser states, after the tax each wrapper's own rule gives. Every figure carries its rule; a wrapper with a fact missing reads
 * "not assessed" and says what is needed. Wrappers stand in a fixed order and nothing here ranks or recommends one. The adviser's
 * file only: a client reads none of it. */

const percent = (v: number | null | undefined, digits = 2) => (v === null || v === undefined ? "—" : `${num(v, digits)}%`);

function Figure({ w, field }: { w: any; field: string }) {
  if (w.state !== "assessed") {
    return <span className="chip text-warn" title={w.needs} data-testid="wrapper-missing">not assessed</span>;
  }
  const v = w[field];
  if (v === null || v === undefined) return <span className="chip text-ink-muted">not assessed</span>;
  return <span className="font-mono tabular-nums text-ink">{field.endsWith("return") ? percent(v) : money(v, "INR")}</span>;
}

const ROWS: { field: string; label: string }[] = [
  { field: "after_tax_value", label: "Value after tax" },
  { field: "tax_takes", label: "Tax takes" },
  { field: "after_tax_return", label: "Return a year after tax" },
  { field: "real_return", label: "After inflation" },
];

function Taxpayer({ t, wrappers }: { t: any; wrappers: any[] }) {
  if (t.state !== "assessed") {
    return (
      <div className="flex flex-wrap gap-1.5" data-testid="wrapper-taxpayer">
        <span className="chip text-ink">{t.name}</span>
        <span className="chip text-warn" title={t.needs}>not assessed</span>
      </div>
    );
  }
  return (
    <div className="space-y-1" data-testid="wrapper-taxpayer">
      <div className="flex flex-wrap gap-1.5">
        <span className="chip text-ink">{t.name}</span>
        <span className="chip text-ink-muted">slab {num(t.slab_rate * 100, 0)}%</span>
        <span className="chip text-ink-muted">surcharge {num(t.surcharge_rate * 100, 0)}%{t.surcharge_assessed ? "" : " · left off"}</span>
        <span className="chip text-ink-muted">{t.regime}{t.regime_assumed ? " · assumed" : ""}</span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr>
              <th className="py-1 pr-3" />
              {wrappers.map((w) => <th key={w.key} className="px-2 py-1 text-right font-medium text-ink">{w.label}</th>)}
            </tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {ROWS.map((r) => (
              <tr key={r.field}>
                <td className="py-1 pr-3 text-ink-muted">{r.label}</td>
                {wrappers.map((w) => (
                  <td key={w.key} className="px-2 py-1 text-right"><Figure w={t.wrappers[w.key]} field={r.field} /></td>
                ))}
              </tr>
            ))}
            <tr>
              <td className="py-1 pr-3 text-ink-muted">Taxed as</td>
              {wrappers.map((w) => {
                const x = t.wrappers[w.key];
                return (
                  <td key={w.key} className="px-2 py-1 text-right">
                    {x.state === "assessed" ? <span className="chip text-ink-muted" title={x.investor_level_said}>{x.basis}</span>
                      : <span className="chip text-ink-muted">{x.short}</span>}
                    {x.investor_level === "not_assessed" && <span className="ml-1 chip text-warn" title={x.investor_level_said}>investor level not assessed</span>}
                  </td>
                );
              })}
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Costs({ view }: { view: any }) {
  const costs: any[] = view.costs ?? [];
  if (costs.length === 0) return null;
  return (
    <div className="flex flex-wrap gap-1.5" data-testid="wrapper-costs">
      {costs.map((c, i) => (
        <span key={i} className={`chip ${c.state === "on_file" ? "text-ink" : "text-warn"}`} title={c.said ?? c.title}>
          {view.wrappers.find((w: any) => w.key === c.wrapper)?.label}: {c.state === "on_file" ? `${money(c.total, "INR")} a year${c.before_performance_fee ? " before performance fee" : ""}` : "cost not assessed"}
        </span>
      ))}
      <span className="chip text-ink-muted">costs beside, not taken off</span>
    </div>
  );
}

/** The comparison for one household, live or as kept. */
export function WrapperComparisonTable({ view }: { view: any }) {
  const wrappers: any[] = view.wrappers ?? [];
  const reviewed = (key: string) => (view.figures ?? []).find((f: any) => f.key === key)?.counsel?.state;
  return (
    <div className="space-y-2" data-testid="wrapper-table">
      <div className="flex flex-wrap gap-1.5">
        {view.stated ? (
          <>
            <span className="chip tabular-nums text-ink" title={view.stated.document ?? undefined} data-testid="wrapper-stated">
              {percent(view.stated.rate)} a year before tax · {view.stated.label}
            </span>
            <span className="chip text-warn" data-testid="wrapper-not-forecast">stated by the adviser · not a forecast</span>
          </>
        ) : <span className="chip text-warn" data-testid="wrapper-stated">no return stated</span>}
        <span className="chip text-ink">{money(view.amount, "INR")} · {view.months} months{view.amount_assumed || view.months_assumed ? " · assumed" : ""}</span>
        <span className="chip text-ink-muted">as of {reviewDay(view.as_of)}</span>
        <span className="chip text-ink-muted" title={view.note}>estimates · not a recommendation</span>
      </div>
      {view.stated && (
        <>
          <div className="flex flex-wrap gap-1.5" data-testid="wrapper-rules">
            {wrappers.map((w) => (
              <span key={w.key} className="chip text-ink-muted" title={`${w.rule.label}. ${w.rule.source} · as of ${w.rule.as_of}`} data-testid="wrapper-rule">
                {w.label}: {w.rule.key}{reviewed(w.rule.key) === "confirmed" ? "" : " · assumed, unreviewed"}
              </span>
            ))}
          </div>
          {(view.taxpayers ?? []).map((t: any) => <Taxpayer key={t.id} t={t} wrappers={wrappers} />)}
          <Costs view={view} />
          <div className="flex flex-wrap gap-1.5">
            <span className="chip text-ink-muted" title={(view.not_modelled ?? []).join(" · ")}>not modelled: {(view.not_modelled ?? []).length} items</span>
            {view.selection && <span className="chip text-ink-muted">selection version {view.selection.version}</span>}
          </div>
        </>
      )}
    </div>
  );
}

export function WrapperComparisonCard({ result }: { result: any }) {
  if (!result?.applies) return null;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="wrapper-comparison-card">
      <div className="flex items-center justify-between border-b border-border-soft px-3 py-2 text-sm font-medium text-ink">
        <span>Wrapper comparison · {result.household}</span>
        {result.kept && <span className="chip text-ok">kept as version {result.kept.version}</span>}
      </div>
      <div className="px-3 py-2">
        <WrapperComparisonTable view={result} />
        {!result.stated && (result.recorded ?? []).length > 0 && (
          <div className="mt-2 flex flex-wrap gap-1.5" data-testid="wrapper-card-kept">
            {result.recorded.map((r: any) => (
              <span key={r.id} className="chip text-ink-muted">v{r.version} · {percent(r.rate)} stated · {reviewDay(r.recorded_on)}</span>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
