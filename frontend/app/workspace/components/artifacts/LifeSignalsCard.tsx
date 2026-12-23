/** Signals that may be a life event (aurea_core/life_signals.py, B-589): facts on file in the window, each with its
 * evidence, the kinds of event it may mean and whether a person has recorded one or dismissed it. Figures, a table and
 * chips; it records nothing. */
import { money } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

const STATUS: Record<string, string> = { open: "text-warn", recorded: "text-ok", dismissed: "text-ink-muted" };

export function LifeSignalsCard({ result }: { result: any }) {
  const rows: any[] = result.signals ?? [];
  const many = result.scope !== "household";
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="life-signals-card">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">May be a life event</div>
        {result.household && <span className="chip text-ink-soft">{result.household}</span>}
        <span className={`chip tabular-nums ${result.open ? "text-warn" : "text-ink-muted"}`}>{result.open} open</span>
        <span className="chip tabular-nums text-ink-muted">since {reviewDay(result.since)}</span>
        {result.threshold != null && <span className="chip tabular-nums text-ink-muted">money watched from {money(result.threshold, result.currency)}</span>}
        {result.scope === "yours" && <span className="chip text-ink-muted">yours only</span>}
      </div>
      {rows.length ? (
        <div className="overflow-x-auto">
          <table className="w-full text-sm" data-testid="life-signals-table">
            <thead>
              <tr className="text-left text-xs text-ink-muted">
                <th className="px-3 py-1.5 font-normal">Signal</th>
                {many && <th className="px-3 py-1.5 font-normal">Household</th>}
                <th className="px-3 py-1.5 font-normal">On</th>
                <th className="px-3 py-1.5 font-normal">Evidence</th>
                <th className="px-3 py-1.5 font-normal">May be</th>
                <th className="px-3 py-1.5 font-normal">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-soft">
              {rows.map((s) => (
                <tr key={s.key}>
                  <td className="whitespace-nowrap px-3 py-1.5 text-ink">{s.label}</td>
                  {many && <td className="px-3 py-1.5 text-ink-soft">{s.household}</td>}
                  <td className="whitespace-nowrap px-3 py-1.5 font-mono text-xs tabular-nums text-ink-soft">{reviewDay(s.on)}</td>
                  <td className="min-w-[14rem] px-3 py-1.5 text-ink-soft">
                    {s.person && <span className="mr-1 text-ink">{s.person} ·</span>}
                    {s.amount != null && <span className="mr-1 font-mono text-xs tabular-nums text-ink">{money(s.amount, result.currency)}</span>}
                    {s.evidence}
                  </td>
                  <td className="px-3 py-1.5">
                    <div className="flex flex-wrap gap-1">
                      {(s.may_be ?? []).map((k: string) => <span key={k} className="chip text-ink-soft">{k.replace(/_/g, " ")}</span>)}
                    </div>
                  </td>
                  <td className="px-3 py-1.5">
                    <span className={`chip whitespace-nowrap ${STATUS[s.status] ?? ""}`}>
                      {s.status === "recorded" ? `recorded · ${String(s.answer?.kind ?? "").replace(/_/g, " ")}` : s.status}
                    </span>
                    {s.status === "dismissed" && s.answer && (
                      <div className="mt-1 min-w-[10rem] text-xs text-ink-muted">
                        {s.answer.by ?? "someone"}{s.answer.on ? ` · ${reviewDay(s.answer.on)}` : ""}{s.answer.reason ? ` · ${s.answer.reason}` : ""}
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="px-3 py-2"><span className="chip text-ink-muted" data-testid="life-signals-none">no signals in the window</span></div>
      )}
      {(result.not_watched ?? []).length > 0 && (
        <ul className="divide-y divide-border-soft border-t border-border-soft" data-testid="life-signals-not-watched">
          {result.not_watched.map((w: string) => {
            const [what, ...why] = w.split(":");
            return (
              <li key={w} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5">
                <span className="chip text-ink-muted">not watched · {what}</span>
                {why.length > 0 && <span className="min-w-0 text-xs text-ink-muted">{why.join(":").trim()}</span>}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
