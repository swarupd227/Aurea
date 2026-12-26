"use client";

import { Card, Empty, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { getUser } from "@/lib/api";
import { reviewDay } from "@/app/workspace/components/artifacts/ReviewsCard";
import { ConsentRequestsCard } from "@/app/workspace/components/artifacts/ConsentRequestsCard";
import { DataNotices, DataProtectionCounts, DataPurposes } from "@/app/workspace/components/artifacts/DataProtectionCard";
import { DataRequestCounts, DataRequestRows } from "@/app/workspace/components/artifacts/DataRequestsCard";
import { ViewLink } from "./ViewNav";
import { AllClients, ViewHeader } from "./ViewHeader";

const th = "px-4 py-2 font-medium";

type Tab = "registry" | "requests" | "notices" | "data_requests";

function Tabs({ tab, household }: { tab: Tab; household: string | null }) {
  const requests = tab === "requests";
  const tabClass = (on: boolean) => `whitespace-nowrap rounded-md px-2.5 py-1 text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent ${
    on ? "bg-border-soft font-medium text-ink" : "text-ink-muted hover:bg-border-soft hover:text-ink"}`;
  const to = (params: string[]) => `/studio/consents${params.length ? `?${params.join("&")}` : ""}`;
  const one = household ? [`household=${household}`] : [];
  return (
    <div className="mb-4 flex flex-wrap gap-1" data-testid="consents-tabs">
      <ViewLink href={to(one)} className={tabClass(tab === "registry")} aria-current={tab === "registry" ? "page" : undefined} data-testid="consents-tab-registry">Registry</ViewLink>
      <ViewLink href={to(["tab=requests", ...one])} className={tabClass(requests)} aria-current={requests ? "page" : undefined} data-testid="consents-tab-requests">Trade requests</ViewLink>
      <ViewLink href={to(["tab=notices", ...one])} className={tabClass(tab === "notices")} aria-current={tab === "notices" ? "page" : undefined} data-testid="consents-tab-notices">Privacy notices</ViewLink>
      <ViewLink href={to(["tab=data_requests", ...one])} className={tabClass(tab === "data_requests")} aria-current={tab === "data_requests" ? "page" : undefined} data-testid="consents-tab-data-requests">Data requests</ViewLink>
    </div>
  );
}

/** Requests for a client's consent to trades (B-479). One is sent in the conversation, behind its Confirm card. */
function Requests({ household }: { household: string | null }) {
  const { data, loading, error, refetch } = useApi<any>(household ? `/api/consent-requests?household=${household}` : "/api/consent-requests", [household]);
  return (
    <div className="view-container">
      <ViewHeader title="Consents" actions={household ? <AllClients href="/studio/consents?tab=requests" /> : undefined} />
      <Tabs tab="requests" household={household} />
      {error ? <Card><ErrorState what="the consent requests" message={error} onRetry={refetch} /></Card>
        : loading || !data || (data.household_id ?? null) !== household ? <SkeletonList count={3} />
        : <ConsentRequestsCard result={data} />}
    </div>
  );
}

/** Every consent a client gave or withdrew, with its evidence, what stands, and disclosures due again; and, on its
 * second tab, the requests for consent to trades. */
export function ConsentsView({ household = null, tab = null }: { household?: string | null; tab?: string | null }) {
  return tab === "requests" ? <Requests household={household} /> : tab === "notices" ? <Notices household={household} />
    : tab === "data_requests" ? <DataRequests household={household} /> : <Registry household={household} />;
}

/** Requests people made about their own data (B-610). One is recorded in the conversation, behind its Confirm card. */
function DataRequests({ household }: { household: string | null }) {
  const { data, loading, error, refetch } = useApi<any>(household ? `/api/data-requests?household=${household}` : "/api/data-requests", [household]);
  const box = "overflow-hidden rounded-lg border border-border bg-surface";
  // An export answers an access request (B-615); compliance and the administrator make one.
  const exports = typeof window !== "undefined" && ["compliance", "admin"].includes(getUser()?.role ?? "");
  return (
    <div className="view-container" data-testid="consents-data-requests">
      <ViewHeader title="Consents" actions={household ? <AllClients href="/studio/consents?tab=data_requests" /> : undefined} />
      <Tabs tab="data_requests" household={household} />
      {error ? <Card><ErrorState what="the data requests" message={error} onRetry={refetch} /></Card>
        : loading || !data || (data.household_id ?? null) !== household ? <SkeletonList count={3} />
        : !data.applies ? <Empty><span className="chip text-ink-muted" data-testid="consents-data-requests-na">not kept · firm in India only</span></Empty>
        : (
          <div className="flex flex-col gap-3">
            <div className={`${box} flex flex-wrap items-center gap-1.5 px-3 py-2`}><DataRequestCounts result={data} /></div>
            <div className={box}><DataRequestRows requests={data.requests} onClient={!!household} action={exports ? (r: any) => (
              r.kind === "access" && r.household_id && r.open
                ? <ViewLink href={`/studio/data-exports?household=${r.household_id}&request=${r.reference}`} className="chip text-ink hover:bg-border-soft focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent" aria-label={`Export for request ${r.reference}`} data-testid="data-request-export">Export</ViewLink>
                : null) : undefined} /></div>
          </div>
        )}
    </div>
  );
}

/** The firm's privacy notice versions and each household's purposes as they stand (B-609). A version is recorded in the
 * conversation, behind its Confirm card, by compliance. */
function Notices({ household }: { household: string | null }) {
  const { data, loading, error, refetch } = useApi<any>(household ? `/api/consents?household=${household}` : "/api/consents", [household]);
  const box = "overflow-hidden rounded-lg border border-border bg-surface";
  const dp = data?.data_protection;
  return (
    <div className="view-container" data-testid="consents-notices">
      <ViewHeader title="Consents" actions={household ? <AllClients href="/studio/consents?tab=notices" /> : undefined} />
      <Tabs tab="notices" household={household} />
      {error ? <Card><ErrorState what="the privacy notices" message={error} onRetry={refetch} /></Card>
        : loading || !data || (data.household_id ?? null) !== household ? <SkeletonList count={3} />
        : !dp ? <Empty><span className="chip text-ink-muted" data-testid="consents-notices-na">not recorded · firm in India only</span></Empty>
        : (
          <div className="flex flex-col gap-3">
            <div className={`${box} flex flex-wrap items-center gap-1.5 px-3 py-2`}><DataProtectionCounts result={dp} /></div>
            <div className={box}><DataNotices notices={dp.notices} /></div>
            <div className={box}><DataPurposes result={dp} /></div>
          </div>
        )}
    </div>
  );
}

function Registry({ household }: { household: string | null }) {
  const { data, loading, error, refetch } = useApi<any>(household ? `/api/consents?household=${household}` : "/api/consents", [household]);
  if (error) return <div className="view-container"><Card><ErrorState what="consents" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data || (data.household_id ?? null) !== household) return <div className="view-container"><SkeletonList count={3} /></div>;
  return (
    <div className="view-container">
      <ViewHeader title="Consents" actions={household ? <AllClients href="/studio/consents" /> : undefined} />
      <Tabs tab="registry" household={household} />
      {data.standing && (
        <Card className="mb-4"><div className="flex flex-wrap gap-1.5" data-testid="consents-standing">
          {data.kinds.map((k: any) => {
            const s = data.standing[k.kind];
            return <span key={k.kind} className={`chip ${s?.status === "granted" ? "text-ok" : s ? "text-warn" : "text-ink-muted"}`}>{k.label} {s ? s.status : "not on file"}</span>;
          })}
          {data.from_agreements.map((a: any, i: number) => <span key={i} className="chip text-ok">discretion in the signed agreement</span>)}
        </div></Card>
      )}
      {data.redeliveries_due.length > 0 && (
        <Card className="mb-4"><div className="flex flex-wrap gap-1.5" data-testid="consents-redeliveries">
          {data.redeliveries_due.map((r: any, i: number) => <span key={i} className="chip text-warn">{r.account} · {r.doc_type.replace(/_/g, " ")} due {reviewDay(r.due)}</span>)}
        </div></Card>
      )}
      {data.records.length === 0 ? <Empty>No consents recorded.</Empty> : (
        <Card className="overflow-hidden p-0"><div className="overflow-x-auto"><table className="w-full text-sm" data-testid="consents-rows">
          <thead><tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">{!household && <th className={th}>Client</th>}<th className={th}>Consent</th><th className={th}>Status</th><th className={th}>Given by</th><th className={th}>When</th><th className={th}>Evidence</th></tr></thead>
          <tbody className="divide-y divide-border-soft">
            {data.records.map((r: any) => (
              <tr key={r.id}>
                {!household && <td className="px-4 py-2 text-ink">{r.client}</td>}
                <td className="px-4 py-2 text-ink">{r.label}</td>
                <td className="px-4 py-2"><span className={`chip ${r.status === "granted" ? "text-ok" : "text-warn"}`}>{r.status}</span></td>
                <td className="px-4 py-2 text-xs text-ink-muted">{r.given_by}</td>
                <td className="px-4 py-2 font-mono text-xs text-ink-muted">{reviewDay(r.given_on)} · {r.method.replace(/_/g, " ")}</td>
                <td className="px-4 py-2 text-xs text-ink-muted">{r.evidence}</td>
              </tr>
            ))}
          </tbody>
        </table></div></Card>
      )}
    </div>
  );
}
