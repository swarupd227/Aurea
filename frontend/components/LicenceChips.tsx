/** The licence a proposal was worked under and what it asks of the client: the track, then whether its orders need
 * the client's consent. Chips only; the licence is the payload's own (aurea_core/licences.describe). */
export function LicenceChips({ licence, id = "rec-licence" }: { licence?: any; id?: string }) {
  if (!licence) return null;
  return (
    <span className="inline-flex flex-wrap gap-1.5" data-testid={id}>
      <span className="chip text-ink-muted" title={licence.citation} data-testid={`${id}-name`}>{licence.name}</span>
      {licence.per_trade_consent
        ? <span className="chip text-warn" data-testid={`${id}-consent`}>orders need the client&rsquo;s consent</span>
        : licence.may_execute
          ? <span className="chip text-ink-muted" data-testid={`${id}-consent`}>no per-trade consent needed</span>
          : <span className="chip text-warn" data-testid={`${id}-consent`}>the firm does not place orders</span>}
    </span>
  );
}
