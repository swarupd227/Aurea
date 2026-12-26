"use client";

import { Card, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { AccessCounts, AccessLists, AccessNotLogged, AccessReads, AccessRefusals, AccessSignins } from "@/app/workspace/components/artifacts/AccessLogCard";
import { reviewDay } from "@/app/workspace/components/artifacts/ReviewsCard";
import { ViewHeader } from "./ViewHeader";

/** The security and access log (B-604): failed sign-ins, who opened which household, refusals. Read only. */
export function AccessLogView() {
  const { data, loading, error, refetch } = useApi<any>("/api/access-log", []);
  if (error) return <div className="view-container"><Card><ErrorState what="the security and access log" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={4} /></div>;
  const box = "overflow-hidden rounded-lg border border-border bg-surface";
  return (
    <div className="view-container" data-testid="access-log-view">
      <ViewHeader title="Security and access log" meta={<><span className="chip tabular-nums text-ink-muted">as of {reviewDay(data.as_of)}</span><span className="chip tabular-nums text-ink-muted">last {data.window_days} days</span></>} />
      <div className="flex flex-col gap-3">
        <div className={`${box} flex flex-wrap items-center gap-1.5 px-3 py-2`}><AccessCounts result={data} /></div>
        <div className={box}><AccessSignins signins={data.signins} /></div>
        <div className={box}><AccessReads reads={data.reads} /></div>
        {data.lists && <div className={box}><AccessLists lists={data.lists} /></div>}
        <div className={box}><AccessRefusals refusals={data.refusals} /></div>
        <div className={box}><AccessNotLogged rows={data.not_logged} /></div>
      </div>
    </div>
  );
}
