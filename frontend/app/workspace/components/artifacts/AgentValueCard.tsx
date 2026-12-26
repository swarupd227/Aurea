/** What each agent is worth, on record (aurea_core/agent_value.py, B-593): per agent over the period, proposals raised
 * and where they stand, the shares of what a person decided, raise-to-decision hours, and hours reclaimed at a fixed
 * assumption, beside its tier. Figures and chips; it changes no tier and ranks nothing. */
import { TierBadge } from "@/components/ui";
import { units } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

const pct = (v: number | null | undefined) => (v == null ? "—" : `${Math.round(v * 100)}%`);

export function AgentValueCard({ result }: { result: any }) {
  const rows: any[] = (result.agents ?? []).filter((a: any) => a.raised > 0 || a.tier?.configured);
  const t = result.totals ?? {};
  const p = result.period ?? {};
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="agent-value-card">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">What each agent is worth</div>
        <span className="chip tabular-nums text-ink-soft">{reviewDay(p.from)} → {reviewDay(p.to)}</span>
        <span className="chip tabular-nums text-ink-muted">{units(t.raised)} raised</span>
        <span className="chip tabular-nums text-ink-muted">{units(t.decided_by_person)} decided by a person</span>
        <span className="chip tabular-nums text-ink-soft" title={result.hours_basis}>≈ {t.hours_reclaimed} h reclaimed · assumed, not measured</span>
        {t.executed_alone > 0 && <span className="chip tabular-nums text-ink-muted">{units(t.executed_alone)} acted alone · no hours</span>}
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-sm" data-testid="agent-value-table">
          <thead>
            <tr className="text-left text-xs text-ink-muted">
              <th className="px-3 py-1.5 font-normal">Agent</th>
              <th className="px-3 py-1.5 font-normal">Tier</th>
              <th className="px-3 py-1.5 text-right font-normal">Raised</th>
              <th className="px-3 py-1.5 text-right font-normal">Decided</th>
              <th className="px-3 py-1.5 font-normal">What was decided</th>
              <th className="px-3 py-1.5 text-right font-normal">To decision, median · slowest tenth</th>
              <th className="px-3 py-1.5 text-right font-normal">Hours · assumed</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {rows.map((a) => (
              <tr key={a.agent_key} className={a.raised ? "" : "text-ink-muted"}>
                <td className="px-3 py-1.5">
                  <div className="text-ink">{a.agent}</div>
                  <div className="flex flex-wrap gap-1 pt-0.5">
                    {a.by_status.open > 0 && <span className="chip tabular-nums text-ink-muted">{a.by_status.open} open</span>}
                    {a.by_status.executed_alone > 0 && <span className="chip tabular-nums text-ink-muted">{a.by_status.executed_alone} acted alone</span>}
                    {a.by_status.expired > 0 && <span className="chip tabular-nums text-ink-muted">{a.by_status.expired} expired</span>}
                    {a.tier?.paused && <span className="chip text-crit">paused</span>}
                  </div>
                </td>
                <td className="whitespace-nowrap px-3 py-1.5">
                  {a.tier?.effective ? <TierBadge tier={a.tier.effective} /> : <span className="chip text-ink-muted">not set</span>}
                  {a.tier?.effective && a.tier.configured !== a.tier.effective && <span className="chip ml-1 text-warn">capped from {a.tier.configured}</span>}
                  {(a.tier?.by_mandate ?? []).length > 0 && <span className="chip ml-1 tabular-nums text-ink-muted">{a.tier.by_mandate.length} by mandate</span>}
                </td>
                <td className="px-3 py-1.5 text-right font-mono text-xs tabular-nums">{units(a.raised)}</td>
                <td className="px-3 py-1.5 text-right font-mono text-xs tabular-nums">{units(a.decided_by_person)}</td>
                <td className="min-w-[11rem] px-3 py-1.5">
                  {a.decided_by_person > 0 ? (
                    <div className="flex flex-wrap gap-1" data-testid="agent-value-shares">
                      <span className="chip tabular-nums text-ink-soft">approved {pct(a.shares.approved)}</span>
                      <span className="chip tabular-nums text-ink-soft">modified {pct(a.shares.modified)}</span>
                      <span className="chip tabular-nums text-ink-soft">refused {pct(a.shares.refused)}</span>
                      <span className={`chip tabular-nums ${a.shares.rolled_back ? "text-warn" : "text-ink-muted"}`}>rolled back {pct(a.shares.rolled_back)}</span>
                    </div>
                  ) : <span className="chip text-ink-muted">none decided</span>}
                </td>
                <td className="whitespace-nowrap px-3 py-1.5 text-right font-mono text-xs tabular-nums">
                  {a.decision_hours.median == null ? "—" : `${a.decision_hours.median} h · ${a.decision_hours.slowest_tenth} h`}
                </td>
                <td className="whitespace-nowrap px-3 py-1.5 text-right font-mono text-xs tabular-nums text-ink-soft">≈ {a.hours_reclaimed}</td>
              </tr>
            ))}
            {rows.length === 0 && (
              <tr><td colSpan={7} className="px-3 py-2"><span className="chip text-ink-muted">no proposal in the period</span></td></tr>
            )}
          </tbody>
        </table>
      </div>
      <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="agent-value-basis">
        <span className="chip text-warn">hours · assumed per decided proposal, never measured</span>
        <span className="chip text-ink-muted">changes no tier</span>
        {result.licence_ceiling && <span className="chip text-ink-muted">licence caps at {result.licence_ceiling}</span>}
      </div>
    </div>
  );
}
