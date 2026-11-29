"use client";

import { Card, Empty, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { ClockBasis, FreezeRows, IncidentFigures, IncidentRow, PlaybookRows } from "@/app/workspace/components/artifacts/IncidentsCard";
import { ViewHeader } from "./ViewHeader";

/** The incidents compliance recorded with their clocks, the playbooks and drills behind them, and the change freezes. */
export function IncidentsView() {
  const { data, loading, error, refetch } = useApi<any>("/api/incidents", []);
  if (error) return <div className="view-container"><Card><ErrorState what="the incident register" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={3} /></div>;
  if (!data.applies) return <div className="view-container"><Empty>Kept for a firm holding an Indian licence.</Empty></div>;
  return (
    <div className="view-container">
      <ViewHeader title="Incidents" meta={<>
        <span className="chip text-ink-muted">{data.counts.open} open</span>
        <span className="chip text-ink-muted">{data.counts.closed} closed</span>
        {data.clocks.not_classified > 0 && <span className="chip text-warn">{data.clocks.not_classified} not classified</span>}
        {data.freeze_now.length > 0 && <span className="chip text-warn">change freeze in force</span>}
      </>} />
      <Card className="mb-4 overflow-hidden p-0"><IncidentFigures result={data} /><ClockBasis result={data} /><FreezeRows result={data} /></Card>
      {data.incidents.length === 0 ? <Empty>None on the register: not the same as none happening.</Empty> : (
        <Card className="mb-4 overflow-hidden p-0">
          <div className="divide-y divide-border-soft" data-testid="incidents-rows">
            {data.incidents.map((i: any) => <IncidentRow key={i.id} i={i} />)}
          </div>
        </Card>
      )}
      <Card className="overflow-hidden p-0"><PlaybookRows result={data} /></Card>
    </div>
  );
}
