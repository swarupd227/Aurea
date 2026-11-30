// What a client report rests on (backend `aurea_core/report_basis.py`): the day its figures were taken, the prices under
// them, that its projections are estimates, and whether it carries the firm's disclosure words. Chips only; the words
// themselves are a section of the report.

export interface PriceBasis {
  valued_on: string;
  instruments: number;
  price_from: string | null;
  price_to: string | null;
  synthetic: string[];
  declared: string[];
  unpriced: string[];
  stale: { symbol: string; as_of: string }[];
}

const Tag = ({ children, tone = "text-ink-muted", testid }: { children: React.ReactNode; tone?: string; testid?: string }) => (
  <span className={`inline-block rounded border border-border px-1.5 py-0.5 font-mono text-[11px] ${tone}`} data-testid={testid}>{children}</span>
);

/** The synthetic prices alone, for a row or a figure that has no room for the rest. */
export function SyntheticChip({ symbols }: { symbols?: string[] | null }) {
  if (!symbols?.length) return null;
  return <Tag tone="text-warn" testid="report-synthetic-price">Synthetic price: {symbols.join(", ")}</Tag>;
}

export function ReportBasisChips({ basis, disclosureRecorded }: { basis?: PriceBasis | null; disclosureRecorded?: boolean | null }) {
  if (!basis && disclosureRecorded !== false) return null;
  const span = basis?.price_from ? (basis.price_from === basis.price_to ? basis.price_to : `${basis.price_from} – ${basis.price_to}`) : null;
  return (
    <span className="inline-flex flex-wrap gap-1.5" data-testid="report-price-basis">
      {basis && <Tag>Valued {basis.valued_on}</Tag>}
      {basis && <Tag>{span ? `Prices ${span}` : "No priced holding"}</Tag>}
      {basis && <Tag>Projections are estimates</Tag>}
      <SyntheticChip symbols={basis?.synthetic} />
      {!!basis?.declared.length && <Tag>Stated valuation: {basis.declared.join(", ")}</Tag>}
      {!!basis?.unpriced.length && <Tag tone="text-warn">No price: {basis.unpriced.join(", ")}</Tag>}
      {!!basis?.stale.length && <Tag tone="text-warn">Old price: {basis.stale.map((s) => `${s.symbol} ${s.as_of}`).join(", ")}</Tag>}
      {disclosureRecorded === false && <Tag tone="text-warn" testid="report-no-disclosure">No disclosure words on file</Tag>}
    </span>
  );
}
