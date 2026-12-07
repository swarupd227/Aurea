"use client";

import { Card, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { ComplianceFigures, ComplianceHead, ComplianceMetric } from "@/app/workspace/components/artifacts/ComplianceScoreboardCard";
import { ViewHeader } from "./ViewHeader";
import { ViewLink } from "./ViewNav";

/** India's compliance scoreboard: the nine compliance measures, worked out from what is on file. */
export function ComplianceScoreboardView() {
  const { data, loading, error, refetch } = useApi<any>("/api/compliance-scoreboard", []);
  if (error) return <div className="view-container"><Card><ErrorState what="the compliance scoreboard" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={4} /></div>;
  return (
    <div className="view-container" data-testid="compliance-score-view">
      <ViewHeader title="Compliance scoreboard" meta={data.applies ? <ComplianceHead result={data} /> : undefined} />
      {!data.applies && <Card><span className="chip text-ink-muted">Kept for an Indian firm</span></Card>}
      {data.applies && data.metrics.length > 4 && (
        <Card className="mb-3 overflow-hidden p-0" data-testid="compliance-score-summary">
          <div className="divide-y divide-border-soft">
            {data.metrics.map((m: any) => (
              <a key={m.key} href={`#compliance-${m.key.replace(/_/g, "-")}`}
                className="flex flex-wrap items-center gap-1.5 px-3 py-1.5 hover:bg-border-soft focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent">
                <span className="mr-auto text-xs text-ink">{m.label}</span>
                {m.misses > 0 && <span className="chip tabular-nums text-crit">{m.misses} missed</span>}
                <ComplianceFigures m={m} />
              </a>
            ))}
          </div>
        </Card>
      )}
      <div className="flex flex-col gap-3">
        {data.metrics.map((m: any) => (
          <ComplianceMetric key={m.key} m={m} link={m.view ? <ViewLink href={m.view} className="chip text-ink-muted underline-offset-2 hover:underline">Open</ViewLink> : undefined} />
        ))}
      </div>
    </div>
  );
}
