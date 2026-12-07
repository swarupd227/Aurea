"use client";

import { Card, Empty, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { ChangeFigures, ChangeRow } from "@/app/workspace/components/artifacts/RegulatoryChangesCard";
import { ViewHeader } from "./ViewHeader";

/** The circulars and changes compliance recorded: what is unread and for how long, and what each became. */
export function RegulatoryChangesView() {
  const { data, loading, error, refetch } = useApi<any>("/api/regulatory-changes", []);
  if (error) return <div className="view-container"><Card><ErrorState what="the regulatory change register" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={3} /></div>;
  if (!data.applies) return <div className="view-container"><Empty>Kept for a firm holding an Indian licence.</Empty></div>;
  return (
    <div className="view-container">
      <ViewHeader title="Regulatory changes" meta={<>
        <span className="chip text-ink-muted">{data.currency.total} on the register</span>
        <span className="chip text-ink-muted">recorded by hand · no feed</span>
      </>} />
      <Card className="mb-4 overflow-hidden p-0"><ChangeFigures result={data} /></Card>
      {data.changes.length === 0 ? <Empty>None on the register: not the same as nothing changing.</Empty> : (
        <Card className="overflow-hidden p-0">
          <div className="divide-y divide-border-soft" data-testid="regchange-rows">
            {data.changes.map((c: any) => <ChangeRow key={c.id} c={c} />)}
          </div>
        </Card>
      )}
    </div>
  );
}
