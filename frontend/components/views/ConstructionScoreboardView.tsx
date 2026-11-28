"use client";

import { Card, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { ConstructionHead, ConstructionMetric } from "@/app/workspace/components/artifacts/ConstructionScoreboardCard";
import { ViewHeader } from "./ViewHeader";
import { ViewLink } from "./ViewNav";

/** India's construction scoreboard: the portfolio construction metric catalogue, worked out from what is on file. */
export function ConstructionScoreboardView() {
  const { data, loading, error, refetch } = useApi<any>("/api/construction-scoreboard", []);
  if (error) return <div className="view-container"><Card><ErrorState what="the construction scoreboard" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={4} /></div>;
  return (
    <div className="view-container" data-testid="construction-view">
      <ViewHeader title="Construction scoreboard" meta={data.applies ? <ConstructionHead result={data} /> : undefined} />
      {!data.applies && <Card><span className="chip text-ink-muted">Kept for an Indian firm</span></Card>}
      <div className="flex flex-col gap-3">
        {data.metrics.map((m: any) => (
          <ConstructionMetric key={m.key} m={m} link={m.view ? <ViewLink href={m.view} className="chip text-ink-muted underline-offset-2 hover:underline">Open</ViewLink> : undefined} />
        ))}
      </div>
    </div>
  );
}
