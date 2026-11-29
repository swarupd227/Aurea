/** Where a household's reconciliation stands, shown beside its bills and reports (B-472). Figures only; it blocks nothing. */
export interface HouseholdStanding {
  standing_breaks: number;
  accounts: number;
  certified_accounts: number;
  certificates: { reference: string; source_label: string; period_start: string; period_end: string; coverage: "full" | "partial" }[];
}

export interface ReconBeside {
  blocks: false;
  households: Record<string, HouseholdStanding>;
}

export function ReconStanding({ standing }: { standing?: HouseholdStanding | null }) {
  if (!standing) return null;
  return (
    <span className="mt-0.5 flex flex-wrap gap-1" data-testid="recon-standing">
      {standing.standing_breaks > 0 && <span className="chip tabular-nums text-warn">{standing.standing_breaks} recon break(s)</span>}
      {standing.certificates.map((c) => (
        <span key={c.reference} className={`chip tabular-nums ${c.coverage === "full" ? "text-ink-muted" : "text-warn"}`}
          title={`${c.source_label} · ${c.period_start} to ${c.period_end} · blocks nothing`}>
          {c.reference} to {c.period_end} · {c.coverage}
        </span>
      ))}
      {standing.certificates.length === 0 && <span className="chip text-ink-muted" title="Blocks nothing">no recon certificate</span>}
      {standing.certificates.length > 0 && standing.certified_accounts < standing.accounts && (
        <span className="chip tabular-nums text-ink-muted">{standing.certified_accounts} of {standing.accounts} accounts certified</span>
      )}
    </span>
  );
}
