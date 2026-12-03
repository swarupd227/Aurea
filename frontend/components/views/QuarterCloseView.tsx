"use client";

import { useState } from "react";
import { Card, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { QuarterCloseCard } from "@/app/workspace/components/artifacts/QuarterCloseCard";
import { ViewHeader } from "./ViewHeader";

/** The quarter-end close, quarter by quarter. Reading only: opening and planning a close are asked of Astra. */
export function QuarterCloseView() {
  const [quarter, setQuarter] = useState("");
  const { data, loading, error, refetch } = useApi<any>(`/api/quarter-close${quarter ? `?quarter=${quarter}` : ""}`, [quarter]);
  if (error) return <div className="view-container"><Card><ErrorState what="the quarter close" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={4} /></div>;
  return (
    <div className="view-container" data-testid="quarter-close-view">
      <ViewHeader
        title="Quarter close"
        meta={
          <select
            className="rounded border border-border bg-surface px-2 py-1 text-sm text-ink"
            value={data.quarter.to}
            onChange={(e) => setQuarter(e.target.value)}
            aria-label="Quarter"
            data-testid="quarter-close-select"
          >
            {data.quarters.map((q: any) => <option key={q.to} value={q.to}>{q.label}</option>)}
          </select>
        }
      />
      <QuarterCloseCard result={data} />
    </div>
  );
}
