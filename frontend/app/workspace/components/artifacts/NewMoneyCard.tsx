import { NewMoney } from "@/components/NewMoney";

/** What read_new_money and set_new_money_months show beside the answer (B-435): figures, tables and chips only. */
export function NewMoneyCard({ result }: { result: any }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="new-money-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">{result.mandate_name}, new money first</div>
        {result.recorded && <span className="chip text-ok">recorded</span>}
      </div>
      <div className="px-3 py-2">
        {result.found ? <NewMoney found={result.found} /> : <span className="chip text-ink-muted">Nothing to work out</span>}
      </div>
    </div>
  );
}
