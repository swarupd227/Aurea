import { who } from "@/lib/format";

const STATE: Record<string, [string, string]> = {
  recorded: ["Recorded", "text-ok"],
  review_due: ["Review due", "text-warn"],
  not_recorded: ["Not recorded", "text-warn"],
  ended: ["Mandate ended", "text-ink-muted"],
};

const SHOWN = 8;

function Row({ r }: { r: any }) {
  const [label, tone] = STATE[r.state] ?? [r.state, "text-ink-muted"];
  return (
    <div className="space-y-1 px-3 py-2" data-testid="capacity-register-row">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="mr-auto text-sm text-ink">
          {r.household ? `${r.household} · ` : ""}
          {r.mandate}
        </span>
        {r.capacity && <span className="chip text-ink">{r.capacity_name}</span>}
        <span className={`chip ${tone}`}>{label}</span>
        {r.basis !== "recorded" && r.applied_name && r.state !== "ended" && (
          <span className="chip text-ink-muted">Held to {r.applied_name}{r.basis === "default" ? " by default" : ""}</span>
        )}
      </div>
      {r.document && (
        <div className="text-[11px] text-ink-faint">
          Agreement <span className="font-mono tabular-nums">{r.agreement_on}</span> · {r.document} · {who(r.recorded_by)}
        </div>
      )}
      {(r.changes ?? []).length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {r.changes.map((c: string) => <span key={c} className="chip text-warn">{c}</span>)}
        </div>
      )}
      {(r.history ?? []).length > 1 && (
        <details className="text-[11px] text-ink-faint">
          <summary className="cursor-pointer">History ({r.history.length})</summary>
          {r.history.map((h: any, i: number) => (
            <div key={i}>
              <span className="font-mono tabular-nums">{h.recorded_on}</span> {h.capacity_name} · agreement {h.agreement_on} · {h.document} · {who(h.recorded_by)}
              {h.reason ? ` · ${h.reason}` : ""}
            </div>
          ))}
        </details>
      )}
    </div>
  );
}

export function CapacityRows({ rows }: { rows: any[] }) {
  return (
    <div className="divide-y divide-border-soft" data-testid="capacity-register-rows">
      {rows.map((r) => <Row key={r.mandate_id} r={r} />)}
    </div>
  );
}

export function CapacityChips({ counts }: { counts: any }) {
  return (
    <>
      <span className="chip text-ink-muted">{counts.recorded} of {counts.mandates} recorded</span>
      {counts.review_due > 0 && <span className="chip text-warn">{counts.review_due} to review</span>}
      {counts.not_recorded > 0 && <span className="chip text-warn">{counts.not_recorded} not recorded</span>}
    </>
  );
}

/** Which capacity each mandate is in, as recorded from the signed agreement. */
export function CapacityRegisterCard({ result }: { result: any }) {
  // A confirmed record answers with the client's register inside it.
  const view = result.register ?? result;
  if (!view.applies) return null;
  const open: any[] = view.rows.filter((r: any) => r.state !== "recorded");
  const rows: any[] = view.household ? view.rows : [...open, ...view.rows.filter((r: any) => r.state === "recorded")].slice(0, SHOWN);
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="capacity-register-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">Capacity register{view.household ? ` · ${view.household}` : ""}</span>
        <CapacityChips counts={view.counts} />
      </div>
      <CapacityRows rows={rows} />
      {view.rows.length > rows.length && <div className="px-3 pb-2"><span className="chip text-ink-muted">+{view.rows.length - rows.length} more</span></div>}
    </div>
  );
}
