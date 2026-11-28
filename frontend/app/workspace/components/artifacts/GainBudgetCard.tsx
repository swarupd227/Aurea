import { money } from "@/lib/format";
import { CounselChip } from "./GovernanceCard";

/** The annual realised-gain budget, per taxpayer (B-433): figures and chips only. A loss never crosses between taxpayers. */

const inr = (v: number) => money(v, "INR");
const BASIS: Record<string, string> = { recorded: "recorded", mandate: "from mandate", firm: "firm default" };
const SHOWN = 8;

/** One taxpayer's year as chips. Takes a position as read (`budget` object) or as a proposal carries it (`amount`). */
export function GainBudgetChips({ row }: { row: any }) {
  if (!row) return null;
  const amount: number | null = row.budget ? row.budget.amount : row.amount ?? null;
  const basis: string | undefined = row.budget?.basis ?? row.basis;
  const source: string | undefined = row.budget?.source ?? row.source;
  const missing: number = typeof row.not_assessed === "number" ? row.not_assessed
    : Object.values((row.not_assessed ?? {}) as Record<string, number>).reduce((t, n) => t + n, 0);
  const exemption = row.exemption;
  return (
    <div className="flex flex-wrap items-center gap-1" data-testid="gain-budget-chips">
      {amount != null
        ? <><span className="chip tabular-nums" title={source}>budget {inr(amount)}</span>{basis && <span className="chip text-ink-muted" title={source}>{BASIS[basis] ?? basis}</span>}</>
        : <span className="chip text-warn" data-testid="gain-budget-none">no gain budget on file</span>}
      <span className="chip tabular-nums" title="Realised this tax year, after the year's losses">used {inr(row.used)}</span>
      <span className={`chip tabular-nums ${row.pending > 0 ? "text-info" : "text-ink-muted"}`} title="Sales approved and awaiting consent or settlement">pending {inr(row.pending)}</span>
      {row.left != null && (row.left < 0
        ? <span className="chip text-crit tabular-nums">over by {inr(-row.left)}</span>
        : <span className="chip text-ok tabular-nums">left {inr(row.left)}</span>)}
      {row.room != null && row.room > Math.max(row.left ?? 0, 0) && <span className="chip text-ink-muted tabular-nums" title="Left, plus short-term losses not yet set off">room {inr(row.room)}</span>}
      {exemption && <span className="chip text-ink-muted tabular-nums" title="Long-term equity exemption: used, and held by pending sales">exemption {inr(exemption.used)} of {inr(exemption.limit)}{exemption.pending > 0 ? ` · ${inr(exemption.pending)} pending` : ""}</span>}
      {row.used_outside !== undefined && row.used_outside !== 0 && <span className="chip text-ink-muted tabular-nums" title="Exits redeemed outside the managed book">outside {inr(row.used_outside)}</span>}
      {missing > 0 && <span className="chip text-warn tabular-nums">{missing} not assessed</span>}
    </div>
  );
}

/** Taxpayers, each alone. */
export function GainBudgetRows({ rows, household, limit }: { rows: any[]; household?: boolean; limit?: number }) {
  if (!rows?.length) return <div className="px-3 py-3 text-center text-xs text-ink-muted">No taxpayer with a mandate or a budget</div>;
  const shown = rows.slice(0, limit ?? rows.length);
  return (
    <div className="divide-y divide-border-soft">
      {shown.map((r) => (
        <div key={r.person_id ?? r.entity_id} className="space-y-1 px-3 py-2" data-testid="gain-budget-row">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <span className="text-sm text-ink">{r.taxpayer}</span>
            {!household && r.household && <span className="text-xs text-ink-muted">{r.household}</span>}
          </div>
          <GainBudgetChips row={r} />
          {r.budget?.document && <div className="flex flex-wrap gap-1">
            <span className="chip text-ink-muted" title={r.budget.reason}>{r.budget.document}</span>
            {(r.records?.length ?? 0) > 1 && <span className="chip text-ink-muted tabular-nums">{r.records.length - 1} earlier</span>}
          </div>}
        </div>
      ))}
      {rows.length > shown.length && <div className="px-3 py-1.5"><span className="chip text-ink-muted">+{rows.length - shown.length} more</span></div>}
    </div>
  );
}

export function GainBudgetLaw({ law }: { law?: any[] }) {
  return <>{(law ?? []).map((f) => <CounselChip key={f.key} counsel={f.counsel} />)}</>;
}

/** What a read or a recorded budget shows beside the answer. */
export function GainBudgetCard({ result }: { result: any }) {
  if (result.applies === false) {
    return <div className="rounded-lg border border-border bg-surface px-3 py-2" data-testid="gain-budget-card"><span className="chip text-ink-muted">Not taxed in India</span></div>;
  }
  const household = typeof result.household_id === "string";
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="gain-budget-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">{household ? `${result.household}, gain budgets` : "Gain budgets"}</div>
        <div className="flex flex-wrap gap-1.5">
          {result.recorded && <span className="chip text-ok">recorded</span>}
          <span className="chip tabular-nums">Tax Year {result.tax_year}</span>
          {result.counts?.over > 0 && <span className="chip text-crit tabular-nums">{result.counts.over} over</span>}
          <span className="chip text-ink-muted">estimate</span>
          <GainBudgetLaw law={result.law} />
        </div>
      </div>
      <GainBudgetRows rows={result.taxpayers} household={household} limit={SHOWN} />
    </div>
  );
}
