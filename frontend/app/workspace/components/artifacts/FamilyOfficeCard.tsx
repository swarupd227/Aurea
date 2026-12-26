/** Family governance and family-office coverage (aurea_core/family_office.py, B-592): each service on file with its
 * evidence or not on file, the council as its latest charter states it, its meetings and when the next falls due.
 * Chips and tables; the decision rules are quoted from the charter, not written here. It advises nothing. */
import { reviewDay } from "./ReviewsCard";

const TONE: Record<string, string> = { on_file: "text-ok", not_on_file: "text-warn", not_kept_here: "text-ink-muted", not_used: "text-ink-muted" };
const WORD: Record<string, string> = { on_file: "on file", not_on_file: "not on file", not_kept_here: "not kept here", not_used: "not used here" };

export function FamilyOfficeCard({ result }: { result: any }) {
  const cover: any[] = result.coverage ?? [];
  const ch = result.charter;
  const meetings: any[] = result.meetings ?? [];
  const nm = result.next_meeting ?? {};
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="family-office-card">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Family office</div>
        <span className="chip text-ink-soft">{result.household}</span>
        <span className="chip tabular-nums text-ok">{result.on_file} on file</span>
        {result.not_on_file > 0 && <span className="chip tabular-nums text-warn">{result.not_on_file} not on file</span>}
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-sm" data-testid="family-office-coverage">
          <thead>
            <tr className="text-left text-xs text-ink-muted">
              <th className="px-3 py-1.5 font-normal">Service</th>
              <th className="px-3 py-1.5 font-normal">Status</th>
              <th className="px-3 py-1.5 font-normal">Evidence</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {cover.map((c) => (
              <tr key={c.service}>
                <td className="whitespace-nowrap px-3 py-1.5 text-ink">{c.label}</td>
                <td className="whitespace-nowrap px-3 py-1.5"><span className={`chip ${TONE[c.status] ?? "text-ink-muted"}`}>{WORD[c.status] ?? c.status}</span></td>
                <td className="min-w-[10rem] px-3 py-1.5 text-xs text-ink-muted">
                  {c.status === "not_on_file" ? <span className="chip text-ink-muted">may be held elsewhere</span> : c.evidence}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="border-t border-border-soft px-3 py-2" data-testid="family-office-council">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-xs text-ink-muted">Council</span>
          {ch ? (
            <>
              <span className="chip tabular-nums text-ink-soft">adopted {reviewDay(ch.adopted_on)}</span>
              <span className="chip min-w-0 max-w-full whitespace-normal text-left text-ink-muted">{ch.document}</span>
              <span className="chip tabular-nums text-ink-muted">{ch.meeting_every_months ? `meets every ${ch.meeting_every_months} months` : "cadence not stated"}</span>
              {(result.earlier_charters ?? []).length > 0 && <span className="chip tabular-nums text-ink-muted">{result.earlier_charters.length} earlier {result.earlier_charters.length === 1 ? "charter" : "charters"}</span>}
            </>
          ) : <span className="chip text-ink-muted">no charter on file</span>}
        </div>
        {ch && (
          <div className="flex flex-wrap gap-1 pt-1.5">
            {ch.members.length === 0 && <span className="chip text-ink-muted">no members named</span>}
            {ch.members.map((m: any, i: number) => <span key={i} className="chip text-ink-soft">{m.name} · {m.role}</span>)}
          </div>
        )}
        {ch && ch.decision_rules?.length > 0 && (
          <div className="pt-1.5">
            <span className="chip text-ink-muted">decision rules · quoted from the charter</span>
            <ul className="space-y-0.5 pt-1.5 text-xs text-ink-soft" data-testid="family-office-rules">
              {ch.decision_rules.map((r: string, i: number) => <li key={i} className="border-l border-border pl-2">&ldquo;{r}&rdquo;</li>)}
            </ul>
          </div>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="family-office-meetings">
        <span className="text-xs text-ink-muted">Meetings</span>
        <span className="chip tabular-nums text-ink-muted">{meetings.length} on record</span>
        {meetings.slice(0, 4).map((m) => (
          <span key={m.id} className="chip tabular-nums text-ink-soft" title={(m.decisions ?? []).join("; ")}>
            {reviewDay(m.held_on)} · {m.attendees.length} attended{m.decisions?.length ? ` · ${m.decisions.length} decided` : ""}
          </span>
        ))}
        {nm.due_on
          ? <span className={`chip tabular-nums ${nm.overdue ? "text-crit" : "text-ink-soft"}`}>next {reviewDay(nm.due_on)}{nm.overdue ? ` · overdue ${nm.days_over} days` : ""}</span>
          : ch && <span className="chip text-ink-muted">next · no date</span>}
      </div>
    </div>
  );
}
