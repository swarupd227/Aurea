/** Adviser capacity (aurea_core/adviser_capacity.py, B-588): each adviser's households led and on teams, reviews owed
 * this year, open tasks and triggers, against the households per adviser the firm states. With none stated, capacity
 * reads not assessed. Figures, a table and chips; it assigns nobody. */
import { reviewDay } from "./ReviewsCard";

export function AdviserCapacityCard({ result }: { result: any }) {
  const rows: any[] = result.advisers ?? [];
  const cap = result.capacity;
  const s = result.summary ?? {};
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="adviser-capacity-card">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Adviser capacity</div>
        {cap
          ? <span className="chip tabular-nums text-ink">{cap.households} households per adviser</span>
          : <span className="chip text-warn">capacity not assessed · none stated</span>}
        {cap && s.over > 0 && <span className="chip tabular-nums text-warn">{s.over} over</span>}
        {result.unassigned_households > 0 && <span className="chip tabular-nums text-warn">{result.unassigned_households} without an adviser</span>}
        <span className="chip tabular-nums text-ink-muted">to {reviewDay(result.year_ends)}</span>
        {result.scoped_to_you && <span className="chip text-ink-muted">yours only</span>}
      </div>
      {cap && (cap.set_by || cap.reason) && (
        <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-1.5" data-testid="adviser-capacity-stated">
          <span className="chip text-ink-muted">stated by {cap.set_by ?? "someone"}{cap.set_on ? ` · ${reviewDay(cap.set_on)}` : ""}</span>
          {cap.reason && <span className="min-w-0 text-xs text-ink-muted">{cap.reason}</span>}
        </div>
      )}
      <div className="overflow-x-auto">
        <table className="w-full text-sm" data-testid="adviser-capacity-table">
          <thead>
            <tr className="text-left text-xs text-ink-muted">
              <th className="px-3 py-1.5 font-normal">Adviser</th>
              <th className="px-3 py-1.5 text-right font-normal">Leads</th>
              <th className="px-3 py-1.5 text-right font-normal">On teams</th>
              <th className="px-3 py-1.5 text-right font-normal">Reviews owed</th>
              <th className="px-3 py-1.5 text-right font-normal">Open tasks</th>
              <th className="px-3 py-1.5 text-right font-normal">Open triggers</th>
              <th className="px-3 py-1.5 font-normal">Against capacity</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {rows.map((r) => (
              <tr key={r.user_id}>
                <td className="px-3 py-1.5 text-ink">{r.name}</td>
                <td className="px-3 py-1.5 text-right font-mono text-xs tabular-nums text-ink">{r.leads}</td>
                <td className="px-3 py-1.5 text-right font-mono text-xs tabular-nums text-ink-soft">{r.on_teams}</td>
                <td className="px-3 py-1.5 text-right font-mono text-xs tabular-nums text-ink-soft">
                  {r.reviews_owed_this_year}{r.no_review_on_record > 0 && <span className="ml-1 text-warn">+{r.no_review_on_record} no review on record</span>}
                </td>
                <td className="px-3 py-1.5 text-right font-mono text-xs tabular-nums text-ink-soft">
                  {r.open_tasks}{r.overdue_tasks > 0 && <span className="ml-1 text-crit">{r.overdue_tasks} overdue</span>}
                </td>
                <td className="px-3 py-1.5 text-right font-mono text-xs tabular-nums text-ink-soft">{r.open_triggers}</td>
                <td className="whitespace-nowrap px-3 py-1.5">
                  {r.status === "not_assessed"
                    ? <span className="chip text-ink-muted">not assessed</span>
                    : <span className={`chip tabular-nums ${r.status === "over" ? "text-warn" : "text-ink"}`}>
                        {Math.round(r.load * 100)}% · {r.headroom >= 0 ? `${r.headroom} headroom` : `${-r.headroom} over`}
                      </span>}
                </td>
              </tr>
            ))}
            {rows.length === 0 && (
              <tr><td className="px-3 py-2" colSpan={7}><span className="chip text-ink-muted">no advisers on file</span></td></tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
