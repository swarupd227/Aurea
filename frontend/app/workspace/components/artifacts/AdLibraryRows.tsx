/** The advertisement library (B-565): an approval's standing, where pieces are recorded as live, and the disclosure blocks. */
import { who } from "@/lib/format";
const VALIDITY_TONE: Record<string, string> = { current: "text-ok", due: "text-warn", expired: "text-crit", withdrawn: "text-crit", no_end: "text-ink-muted" };
const PLACE_TONE: Record<string, string> = {
  matches: "text-ok", not_compared: "text-warn", differs: "text-crit", no_approval: "text-crit", expired: "text-crit", withdrawn: "text-crit", removed: "text-ink-muted",
};

export function AdStandingChips({ row }: { row: any }) {
  const v = row.validity;
  const earlier = (row.disclosure ?? []).filter((b: any) => b.state === "earlier");
  const missing = (row.disclosure ?? []).filter((b: any) => b.state === "missing");
  return (
    <>
      {row.promises_return && <span className="chip text-crit">Promises a return</span>}
      {earlier.length > 0 && <span className="chip text-warn" title={earlier.map((b: any) => b.name).join(", ")}>Earlier disclosure</span>}
      {missing.length > 0 && <span className="chip text-warn" title={missing.map((b: any) => b.name).join(", ")}>{missing.length} {missing.length === 1 ? "block" : "blocks"} missing</span>}
      {v?.external_reference && (
        <span className="chip text-ink-muted" title={[v.external_reference.issued_by, v.external_reference.on].filter(Boolean).join(", ") || undefined}>
          Ref {v.external_reference.reference}
        </span>
      )}
      {v && (
        <span className={`chip tabular-nums ${VALIDITY_TONE[v.state]}`} title={v.withdrawn_reason ?? v.basis} data-testid="ad-validity">
          {v.label}{v.expires_on && v.state !== "withdrawn" ? ` ${v.expires_on}` : ""}
        </span>
      )}
    </>
  );
}

export function AdLibraryRows({ library }: { library: any }) {
  if (!library) return null;
  return (
    <div className="divide-y divide-border-soft" data-testid="ad-library">
      <div className="flex flex-wrap items-center gap-1.5 px-3 py-1.5">
        <span className="mr-auto text-xs text-ink-soft">Live material</span>
        <span className="chip tabular-nums text-ink-muted" title={library.period_reason ?? undefined} data-testid="ad-period">
          {library.period_days ? `Approvals stand ${library.period_days} days` : "No approval period set"}
        </span>
        {library.live == null && <span className="chip text-warn">Not assessed</span>}
        {library.live != null && <span className="chip tabular-nums text-ink-muted">{library.live} live</span>}
        {library.live_needing_action > 0 && <span className="chip tabular-nums text-crit">{library.live_needing_action} need action</span>}
      </div>
      {(library.places ?? []).map((p: any) => (
        <div key={`${p.channel}-${p.place}`} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5" data-testid="ad-place" title={`${p.evidence}; ${who(p.recorded_by)}`}>
          <span className="mr-auto text-sm text-ink">{p.place}</span>
          <span className="chip text-ink-muted">{p.channel_label}</span>
          {p.title && <span className="chip text-ink-muted" title={p.approval_id}>{p.title}</span>}
          <span className="chip tabular-nums text-ink-muted">Seen {p.seen_on}</span>
          {p.earlier_blocks.length > 0 && <span className="chip text-warn" title={p.earlier_blocks.join(", ")}>Earlier disclosure</span>}
          <span className={`chip ${PLACE_TONE[p.state]}`} data-testid="ad-place-state">{p.state_label}</span>
        </div>
      ))}
      {(library.blocks ?? []).map((b: any) => (
        <div key={b.name} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5" data-testid="ad-block" title={b.body}>
          <span className="mr-auto text-sm text-ink">{b.name}</span>
          <span className="chip text-ink-muted" title={b.document}>Disclosure block</span>
          <span className="chip tabular-nums text-ink-muted" title={`${who(b.recorded_by)}, ${b.on}`}>Version {b.version}</span>
        </div>
      ))}
    </div>
  );
}
