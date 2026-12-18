/** Succession for an adviser's book (aurea_core/succession.py, B-587): each household with the advisers already on its
 * team who could take it, and the hand-overs made with their drafted introduction. It assigns nobody: each hand-over is
 * assign_adviser, and the letter goes only when the new adviser sends it. Figures, tables and chips. */
import { reviewDay } from "./ReviewsCard";

export function SuccessionCard({ result }: { result: any }) {
  const rows: any[] = result.households ?? [];
  const done: any[] = result.handed_over ?? [];
  const s = result.summary ?? {};
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="succession-card">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Succession · {result.adviser?.name}</div>
        {result.adviser && !result.adviser.active && <span className="chip text-ink-muted">inactive</span>}
        <span className="chip tabular-nums text-ink">{s.to_hand_over ?? 0} to hand over</span>
        {s.no_adviser_on_team > 0 && <span className="chip tabular-nums text-warn">{s.no_adviser_on_team} with no adviser on the team</span>}
        <span className="chip tabular-nums text-ink-muted">{s.handed_over ?? 0} handed over</span>
        {result.as_of && <span className="chip tabular-nums text-ink-muted">as of {reviewDay(result.as_of)}</span>}
        {result.scoped_to_you && <span className="chip text-ink-muted">yours only</span>}
      </div>
      {rows.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-sm" data-testid="succession-households">
            <thead>
              <tr className="text-left text-xs text-ink-muted">
                <th className="px-3 py-1.5 font-normal">Household</th>
                <th className="px-3 py-1.5 font-normal">On its team who could take it</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-soft">
              {rows.map((r) => (
                <tr key={r.household_id}>
                  <td className="px-3 py-1.5 align-top text-ink">{r.household}</td>
                  <td className="px-3 py-1.5">
                    <div className="flex flex-wrap gap-1">
                      {r.candidates.length
                        ? r.candidates.map((c: any) => (
                          <span key={c.user_id} className="chip tabular-nums text-ink">
                            {c.name} · {c.role_on_team.replace(/_/g, " ")} · leads {c.leads} {c.leads === 1 ? "household" : "households"}
                            {c.headroom != null && (
                              <span className={`ml-1 ${c.headroom < 0 ? "text-warn" : "text-ink-muted"}`}>
                                · {c.headroom >= 0 ? `${c.headroom} headroom` : `${-c.headroom} over`}
                              </span>
                            )}
                          </span>
                        ))
                        : <span className="chip text-warn">no adviser on the team</span>}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {done.length > 0 && (
        <div className="overflow-x-auto border-t border-border-soft" data-testid="succession-handed-over">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-xs text-ink-muted">
                <th className="px-3 py-1.5 font-normal">Handed over</th>
                <th className="px-3 py-1.5 font-normal">To</th>
                <th className="px-3 py-1.5 font-normal">On</th>
                <th className="px-3 py-1.5 font-normal">Reason</th>
                <th className="px-3 py-1.5 font-normal">Letter</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-soft">
              {done.map((r) => (
                <tr key={r.household_id}>
                  <td className="px-3 py-1.5 text-ink">{r.household}</td>
                  <td className="px-3 py-1.5 text-ink">{r.to}</td>
                  <td className="whitespace-nowrap px-3 py-1.5 font-mono text-xs tabular-nums text-ink-soft">{reviewDay(r.on)}</td>
                  <td className="min-w-[12rem] px-3 py-1.5 text-xs text-ink-muted">{r.reason || "not recorded"}</td>
                  {/* The record cannot say whether it was sent, so the chip says only that it is drafted. */}
                  <td className="px-3 py-1.5">{r.wrote_since
                    ? <span className="chip text-ok" title="A message in the new adviser's name since the hand-over">wrote {reviewDay(r.wrote_since)}</span>
                    : <span className="chip text-ink-muted" title="Goes only when the new adviser sends it">letter drafted</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {!rows.length && !done.length && (
        <div className="px-3 py-2"><span className="chip text-ink-muted">no households to hand over</span></div>
      )}
    </div>
  );
}
