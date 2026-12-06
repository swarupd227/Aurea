"use client";

import { Card, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { ConstructionFigures, ConstructionHead, ConstructionMetric } from "@/app/workspace/components/artifacts/ConstructionScoreboardCard";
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
      {data.applies && data.metrics.length > 4 && (
        <Card className="mb-3 overflow-hidden p-0" data-testid="construction-summary">
          <div className="divide-y divide-border-soft">
            {data.metrics.map((m: any) => (
              <a key={m.key} href={`#construction-${m.key.replace(/_/g, "-")}`}
                className="flex flex-wrap items-center gap-1.5 px-3 py-1.5 hover:bg-border-soft focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent">
                <span className="mr-auto text-xs text-ink">{m.label}</span>
                <ConstructionFigures m={m} />
              </a>
            ))}
          </div>
        </Card>
      )}
      <div className="flex flex-col gap-3">
        {data.metrics.map((m: any) => (
          <ConstructionMetric key={m.key} m={m} link={m.view ? <ViewLink href={m.view} className="chip text-ink-muted underline-offset-2 hover:underline">Open</ViewLink> : undefined} />
        ))}
      </div>
    </div>
  );
}
