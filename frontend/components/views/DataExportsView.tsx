"use client";

import { useState } from "react";
import { Card, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { API_BASE, getToken } from "@/lib/api";
import { DataExportChips, DataExportFiles, DataExportsMade } from "@/app/workspace/components/artifacts/DataExportsCard";
import { reviewDay } from "@/app/workspace/components/artifacts/ReviewsCard";
import { ViewHeader } from "./ViewHeader";

function download(dataset: string, household: string | null, request: string | null) {
  const query = new URLSearchParams();
  if (household) query.set("household", household);
  if (household && request) query.set("request", request);
  const tail = query.toString() ? `?${query.toString()}` : "";
  return fetch(`${API_BASE}/api/data-exports/${dataset}/download${tail}`, { headers: { Authorization: `Bearer ${getToken()}` } })
    .then((r) => (r.ok ? r.blob().then((blob) => ({ blob, name: /filename=([^;]+)/.exec(r.headers.get("content-disposition") ?? "")?.[1] })) : Promise.reject(r.status)))
    .then(({ blob, name }) => {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = name ?? dataset;
      a.click();
      URL.revokeObjectURL(a.href);
    });
}

/** Exports of the client master, the transactions, the SIP registry (B-615) and the contract records as JSON (B-653), for the firm or, with `?household=`, one
 * household (and `&request=` the data access request it answers). Each download is one entry on the audit log. */
export function DataExportsView({ household = null, request = null }: { household?: string | null; request?: string | null }) {
  const { data, loading, error, refetch } = useApi<any>("/api/data-exports", []);
  const [busy, setBusy] = useState("");
  const [failed, setFailed] = useState("");
  if (error) return <div className="view-container"><Card><ErrorState what="the data exports" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={3} /></div>;
  const box = "overflow-hidden rounded-lg border border-border bg-surface";
  const take = (key: string) => {
    setFailed("");
    setBusy(key);
    download(key, household, request).then(() => refetch()).catch(() => setFailed(key)).finally(() => setBusy(""));
  };
  return (
    <div className="view-container" data-testid="data-exports-view">
      <ViewHeader title="Data exports" meta={<span className="chip tabular-nums text-ink-muted">as of {reviewDay(String(data.as_of).slice(0, 10))}</span>} />
      <div className="flex flex-col gap-3">
        <div className={`${box} flex flex-wrap items-center gap-1.5 px-3 py-2`}>
          <span className="chip text-ink-soft" data-testid="data-exports-scope">{household ? "one household" : "whole firm"}</span>
          {household && request && <span className="chip font-mono text-ink-soft" data-testid="data-exports-request">{request}</span>}
          <DataExportChips result={data} />
          {failed && <span className="chip text-crit" role="alert" data-testid="data-export-failed">{failed.replace(/_/g, " ")} · not downloaded</span>}
        </div>
        <div className={box}>
          <DataExportFiles result={data} action={(key, label) => {
            const format = data.datasets.find((d: any) => d.key === key)?.format ?? "CSV";
            return (
              <button className="btn-outline text-xs" data-testid="data-export-download" disabled={busy !== ""} aria-label={`Download ${label} as ${format}`}
                onClick={() => take(key)}>{busy === key ? "Preparing" : `Download ${format}`}</button>
            );
          }} />
        </div>
        <div className={box}><DataExportsMade exports={data.exports} /></div>
      </div>
    </div>
  );
}
