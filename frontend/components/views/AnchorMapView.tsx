"use client";

import { Card, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { AnchorCounts, AnchorTables } from "@/app/workspace/components/artifacts/AnchorMapCard";
import { ViewHeader } from "./ViewHeader";

/** India's construction anchor map: each rule's source, as-of day and counsel status, and what is not yet read. */
export function AnchorMapView() {
  const { data, loading, error, refetch } = useApi<any>("/api/anchor-map", []);
  if (error) return <div className="view-container"><Card><ErrorState what="the anchor map" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={4} /></div>;
  return (
    <div className="view-container" data-testid="anchor-map-view">
      <ViewHeader title="Anchor map" meta={data.applies ? <><span className="chip text-ink-muted">as of {data.as_of}</span><AnchorCounts counts={data.counts} /></> : undefined} />
      {!data.applies && <Card><span className="chip text-ink-muted">Kept for an Indian firm</span></Card>}
      <div className="flex flex-col gap-3">
        {data.anchors.map((a: any) => (
          <div key={a.key} className="overflow-hidden rounded-lg border border-border bg-surface" data-testid={`anchor-${a.key.replace(/_/g, "-")}`}>
            <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
              <span className="mr-auto text-sm font-medium text-ink">{a.label}</span>
              <AnchorCounts counts={a.counts} />
            </div>
            <AnchorTables anchor={a} />
          </div>
        ))}
      </div>
    </div>
  );
}
