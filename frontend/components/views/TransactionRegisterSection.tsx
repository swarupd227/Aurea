"use client";

import { Card, ErrorState } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { TxnChips, TxnFigures, TxnMonths, TxnPareto, TxnRows } from "@/app/workspace/components/artifacts/TransactionRegisterCard";

/** The Trades page's section for the transaction register (B-466): shown for an Indian firm only. */
export function TransactionRegisterSection({ household = null }: { household?: string | null }) {
  const { data, loading, error, refetch } = useApi<any>(household ? `/api/transaction-register?household=${household}` : "/api/transaction-register", [household]);
  if (error) return <Card className="mt-4"><ErrorState what="the transaction register" message={error} onRetry={refetch} /></Card>;
  if (loading || !data || !data.applies || (data.household_id ?? null) !== household) return null;
  return (
    <section className="mt-4" data-testid="txn-register-section">
      <Card className="overflow-hidden p-0">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
          <div className="text-sm font-medium text-ink">Transaction register</div>
          <div className="flex flex-wrap gap-1.5">
            <span className="chip tabular-nums text-ink-muted">last {data.months.length} months</span>
            <span className="chip tabular-nums text-ink-muted">{data.totals.submitted} submitted</span>
            {data.totals.rejected > 0 && <span className="chip tabular-nums text-crit">{data.totals.rejected} rejected</span>}
          </div>
        </div>
        {data.empty && <div className="px-3 py-2"><span className="chip text-warn">nothing recorded: not assessed</span></div>}
        <TxnFigures result={data} />
        <TxnChips result={data} />
        {!data.empty && <TxnMonths result={data} />}
        <TxnPareto result={data} />
        <TxnRows items={data.items} limit={50} />
      </Card>
    </section>
  );
}
