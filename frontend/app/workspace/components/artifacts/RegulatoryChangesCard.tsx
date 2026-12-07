import { who } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

const STATE_TONE: Record<string, string> = {
  unread: "text-warn", read: "text-warn", update_pending: "text-warn", updated: "text-ok", no_change: "text-ok",
  not_applicable: "text-ink-muted", set_aside: "text-ink-muted",
};
const SHOWN = 6;

/** Change-tracking currency: what is unread and for how long, and what became a dated procedure update. */
export function ChangeFigures({ result }: { result: any }) {
  const c = result.currency;
  const none = c.state === "not_assessed";
  const tiles: [string, string, string, string][] = [
    ["Read", none ? "not assessed" : `${c.read} of ${c.total}`,
      c.average_days_to_read == null ? "no read recorded" : `${c.average_days_to_read} days to read, average`, "regchange-read"],
    ["Unread", none ? "not assessed" : String(c.unread),
      c.oldest_unread_days == null ? "none unread" : `oldest ${c.oldest_unread_days} days`, "regchange-unread"],
    ["Procedures updated", c.needing_update ? `${c.updated} of ${c.needing_update}` : "not assessed",
      c.needing_update ? `${c.updates_overdue} past the firm's day` : "none assessed as needing one", "regchange-updated"],
  ];
  return (
    <div className="grid grid-cols-1 gap-px bg-border-soft cq-md:grid-cols-3" data-testid="regchange-figures">
      {tiles.map(([label, value, detail, id]) => (
        <div key={label} className="bg-surface px-3 py-2" data-testid={id}>
          <div className="tile-label">{label}</div>
          <div className={`font-mono text-lg tabular-nums ${value === "not assessed" || (id === "regchange-unread" && c.unread > 0) || (id === "regchange-updated" && c.updates_overdue > 0) ? "text-warn" : "text-ink"}`}>{value}</div>
          <div className="text-[11px] tabular-nums text-ink-muted">{detail}</div>
        </div>
      ))}
    </div>
  );
}

/** One change: whose it is, where it stands, and the rules and law figures it touches. */
export function ChangeRow({ c, steps = false }: { c: any; steps?: boolean }) {
  return (
    <div className="space-y-1.5 px-3 py-2" data-testid="regchange-row">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="mr-auto min-w-0 text-sm text-ink" title={c.document}>
          <span className="font-mono text-xs">{c.reference}</span> · {c.issuer_label} <span className="font-mono text-xs">{c.source_reference}</span> · {c.title}
        </span>
        <span className={`chip ${STATE_TONE[c.state]}`} data-testid="regchange-state">
          {c.state_label}{c.unread_days != null ? `: ${c.unread_days} days` : ""}
        </span>
      </div>
      <div className="flex flex-wrap gap-1.5">
        <span className="chip text-ink" data-testid="regchange-owner">owner {c.owner}</span>
        <span className="chip tabular-nums text-ink-muted">dated {reviewDay(c.issued_on)}</span>
        <span className="chip tabular-nums text-ink-muted">received {reviewDay(c.received_on)}</span>
        {c.effective_on && (
          <span className={`chip tabular-nums ${c.in_effect_and_open ? "text-crit" : "text-ink-muted"}`} data-testid="regchange-effective">
            effect {reviewDay(c.effective_on)}
          </span>
        )}
        {c.read_on && <span className="chip tabular-nums text-ink-muted">read {reviewDay(c.read_on)} · {who(c.read_by)}</span>}
        {c.impact && <span className="chip text-ink-muted" title={c.impact.note}>{c.impact.label}</span>}
        {c.update_due_on && (
          <span className={`chip tabular-nums ${c.update_overdue ? "text-crit" : "text-warn"}`} data-testid="regchange-due">
            update due {reviewDay(c.update_due_on)}
          </span>
        )}
        {c.procedures.map((p: any, i: number) => (
          <span key={i} className="chip tabular-nums text-ok" title={p.document} data-testid="regchange-procedure">
            {p.procedure} updated {reviewDay(p.on)}
          </span>
        ))}
        {c.rules.map((r: any) => (
          <span key={r.id} className="chip text-ink-muted" title={r.title ?? r.id} data-testid="regchange-rule">rule {r.code}</span>
        ))}
        {c.figures.map((f: any) => (
          <span key={f.key} className={`chip min-w-0 max-w-full tabular-nums ${f.read_before_change ? "text-warn" : "text-ink-muted"}`}
            title={`${f.label} · ${f.source}`} data-testid="regchange-figure">
            <span className="min-w-0 max-w-[26rem] truncate">{f.label}</span>
            <span className="shrink-0">
              · as of {reviewDay(f.as_of)}{f.read_before_change ? ", before this change" : ""}
              {f.counsel ? ` · ${f.counsel.label.toLowerCase()}` : ""}
            </span>
          </span>
        ))}
      </div>
      {steps && c.steps.length > 0 && (
        <div className="overflow-x-auto"><table className="w-full text-xs" data-testid="regchange-steps">
          <tbody className="divide-y divide-border-soft">
            {c.steps.map((s: any) => (
              <tr key={s.number} className={s.withdrawn ? "line-through" : ""} title={s.note ?? undefined}>
                <td className="py-1 pr-2 font-mono tabular-nums text-ink-muted">{s.number}</td>
                <td className="py-1 pr-2 text-ink">{s.label}</td>
                <td className="py-1 pr-2 text-ink-muted">{s.impact ?? s.procedure ?? s.person ?? (s.withdraws ? `step ${s.withdraws}` : "")}</td>
                <td className="py-1 pr-2 tabular-nums text-ink-muted">{reviewDay(s.on)}</td>
                <td className="py-1 pr-2 text-ink-muted">{s.document}</td>
                <td className="py-1 text-ink-muted">{who(s.by)}</td>
              </tr>
            ))}
          </tbody>
        </table></div>
      )}
    </div>
  );
}

export function RegulatoryChangesCard({ result }: { result: any }) {
  const rows: any[] = result.changes;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="regchange-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Regulatory changes</div>
        <span className="chip text-ink-muted">recorded by hand · no feed</span>
      </div>
      <ChangeFigures result={result} />
      {rows.length === 0 ? (
        <div className="border-t border-border-soft px-3 py-2"><span className="chip text-warn" data-testid="regchange-empty">none on the register: not the same as nothing changing</span></div>
      ) : (
        <div className="divide-y divide-border-soft border-t border-border-soft">
          {rows.slice(0, SHOWN).map((c) => <ChangeRow key={c.id} c={c} steps={result.one} />)}
          {rows.length > SHOWN && <div className="px-3 py-2"><span className="chip text-ink-muted">+{rows.length - SHOWN} more</span></div>}
        </div>
      )}
    </div>
  );
}
