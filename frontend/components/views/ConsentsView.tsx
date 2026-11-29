"use client";

import { Card, Empty, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { reviewDay } from "@/app/workspace/components/artifacts/ReviewsCard";
import { ConsentRequestsCard } from "@/app/workspace/components/artifacts/ConsentRequestsCard";
import { ViewLink } from "./ViewNav";
import { AllClients, ViewHeader } from "./ViewHeader";

const th = "px-4 py-2 font-medium";

function Tabs({ requests, household }: { requests: boolean; household: string | null }) {
  const tabClass = (on: boolean) => `whitespace-nowrap rounded-md px-2.5 py-1 text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent ${
    on ? "bg-border-soft font-medium text-ink" : "text-ink-muted hover:bg-border-soft hover:text-ink"}`;
  const to = (params: string[]) => `/studio/consents${params.length ? `?${params.join("&")}` : ""}`;
  const one = household ? [`household=${household}`] : [];
  return (
    <div className="mb-4 flex flex-wrap gap-1" data-testid="consents-tabs">
      <ViewLink href={to(one)} className={tabClass(!requests)} aria-current={requests ? undefined : "page"} data-testid="consents-tab-registry">Registry</ViewLink>
      <ViewLink href={to(["tab=requests", ...one])} className={tabClass(requests)} aria-current={requests ? "page" : undefined} data-testid="consents-tab-requests">Trade requests</ViewLink>
    </div>
  );
}

/** Requests for a client's consent to trades (B-479). One is sent in the conversation, behind its Confirm card. */
function Requests({ household }: { household: string | null }) {
  const { data, loading, error, refetch } = useApi<any>(household ? `/api/consent-requests?household=${household}` : "/api/consent-requests", [household]);
  return (
    <div className="view-container">
      <ViewHeader title="Consents" actions={household ? <AllClients href="/studio/consents?tab=requests" /> : undefined} />
      <Tabs requests household={household} />
      {error ? <Card><ErrorState what="the consent requests" message={error} onRetry={refetch} /></Card>
        : loading || !data || (data.household_id ?? null) !== household ? <SkeletonList count={3} />
        : <ConsentRequestsCard result={data} />}
    </div>
  );
}

/** Every consent a client gave or withdrew, with its evidence, what stands, and disclosures due again; and, on its
 * second tab, the requests for consent to trades. */
export function ConsentsView({ household = null, tab = null }: { household?: string | null; tab?: string | null }) {
  return tab === "requests" ? <Requests household={household} /> : <Registry household={household} />;
}

function Registry({ household }: { household: string | null }) {
  const { data, loading, error, refetch } = useApi<any>(household ? `/api/consents?household=${household}` : "/api/consents", [household]);
  if (error) return <div className="view-container"><Card><ErrorState what="consents" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data || (data.household_id ?? null) !== household) return <div className="view-container"><SkeletonList count={3} /></div>;
  return (
    <div className="view-container">
      <ViewHeader title="Consents" actions={household ? <AllClients href="/studio/consents" /> : undefined} />
      <Tabs requests={false} household={household} />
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
