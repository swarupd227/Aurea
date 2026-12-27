import { who } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

/** A household's own currency, as a person recorded it (aurea_core/household_currency.py, B-713). Chips only: what it
 * is now, what stood before, who recorded it from which document, and that nothing is converted. */
export function HouseholdCurrencyCard({ result }: { result: any }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="household-currency-card">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Currency · {result.household}</div>
        <span className="chip font-mono text-ink">{result.currency}</span>
      </div>
      <div className="flex flex-wrap gap-1.5 px-3 py-2">
        {result.was && <span className="chip text-ink-muted">was {result.was}{result.was_source === "firm" ? " · the firm's" : ""}</span>}
        {result.recorded_by && <span className="chip text-ink-muted" title={result.document}>{who(result.recorded_by)} · {reviewDay(result.recorded_on)}</span>}
        {result.document && <span className="chip max-w-full whitespace-normal text-left text-ink-muted" data-testid="household-currency-document">{result.document}</span>}
        {result.not_converted && <span className="chip text-warn">nothing converted</span>}
      </div>
    </div>
  );
}
