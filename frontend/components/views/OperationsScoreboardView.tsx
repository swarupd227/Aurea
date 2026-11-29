"use client";

import { Card, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { OperationsHead, OperationsMetric } from "@/app/workspace/components/artifacts/OperationsScoreboardCard";
import { ViewHeader } from "./ViewHeader";
import { ViewLink } from "./ViewNav";

/** India's operations scoreboard: the ten operating measures, worked out from what is on file. */
export function OperationsScoreboardView() {
  const { data, loading, error, refetch } = useApi<any>("/api/operations-scoreboard", []);
  if (error) return <div className="view-container"><Card><ErrorState what="the operations scoreboard" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={4} /></div>;
  return (
    <div className="view-container" data-testid="operations-view">
      <ViewHeader title="Operations scoreboard" meta={data.applies ? <OperationsHead result={data} /> : undefined} />
      {!data.applies && <Card><span className="chip text-ink-muted">Kept for an Indian firm</span></Card>}
      <div className="flex flex-col gap-3">
        {data.metrics.map((m: any) => (
          <OperationsMetric key={m.key} m={m} link={m.view ? <ViewLink href={m.view} className="chip text-ink-muted underline-offset-2 hover:underline">Open</ViewLink> : undefined} />
        ))}
      </div>
    </div>
  );
}
