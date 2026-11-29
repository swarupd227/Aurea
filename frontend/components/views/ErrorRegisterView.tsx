"use client";

import { Card, Empty, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { ErrorFigures, ErrorRow, RepeatChips } from "@/app/workspace/components/artifacts/ErrorRegisterCard";
import { ViewHeader } from "./ViewHeader";

/** The errors a firm recorded, where each stands, what documents say they cost and which causes repeat. */
export function ErrorRegisterView() {
  const { data, loading, error, refetch } = useApi<any>("/api/error-register", []);
  if (error) return <div className="view-container"><Card><ErrorState what="the error register" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={3} /></div>;
  const c = data.counts;
  return (
    <div className="view-container">
      <ViewHeader title="Error register" meta={<>
        <span className="chip text-ink-muted">{c.open} open</span>
        <span className="chip text-ink-muted">{c.awaiting_review} awaiting review</span>
        {c.returned > 0 && <span className="chip text-warn">{c.returned} returned</span>}
        <span className="chip text-ok">{c.closed} closed</span>
        {c.not_an_error > 0 && <span className="chip text-ink-muted">{c.not_an_error} not an error</span>}
        <span className="chip text-ink-muted">rate over {data.rate.days} days</span>
        {data.rate.register_from && <span className="chip tabular-nums text-ink-muted">register from {data.rate.register_from}</span>}
      </>} />
      <Card className="mb-4 overflow-hidden p-0"><ErrorFigures result={data} /><RepeatChips result={data} /></Card>
      {data.errors.length === 0 ? <Empty>None on the register: not the same as no errors.</Empty> : (
        <Card className="overflow-hidden p-0">
          <div className="divide-y divide-border-soft" data-testid="errors-rows">
            {data.errors.map((e: any) => <ErrorRow key={e.id} e={e} />)}
          </div>
        </Card>
      )}
    </div>
  );
}
