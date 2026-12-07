"use client";

import { Card, Empty, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { withRef } from "@/lib/refs";
import { CommsAttestations, CommsChips, CommsFigures, CommsPeople, CommsRecordRow } from "@/app/workspace/components/artifacts/CommunicationsCard";
import { useViewNav } from "./ViewNav";
import { AllClients, ViewHeader } from "./ViewHeader";

/** Advice given outside Astra as people recorded it, and their attestations. In the pane its buttons are sentences handed
 * to the conversation, so each goes through its tool and Confirm card. A client never sees it. */
export function CommunicationsView({ household = null }: { household?: string | null }) {
  const nav = useViewNav();
  const { data, loading, error, refetch } = useApi<any>(household ? `/api/communications?household_id=${household}` : "/api/communications", [household]);
  if (error) return <div className="view-container"><Card><ErrorState what="the communications record" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data || (data.applies && (data.household_id ?? null) !== household)) return <div className="view-container"><SkeletonList count={3} /></div>;
  if (!data.applies) return <div className="view-container"><Empty>Kept for a firm holding an Indian licence.</Empty></div>;
  const canAsk = !!nav.say && !!data.can_record;
  const record = () => nav.say?.(household
    ? withRef(`I want to record advice I gave ${data.household} outside Astra.`, "household", household)
    : "I want to record advice I gave a client outside Astra.");

  return (
    <div className="view-container">
      <ViewHeader title={household ? `Communications · ${data.household}` : "Communications record"} meta={<>
        <CommsChips result={data} />
        {household && <AllClients href="/studio/communications" />}
        {canAsk && <button className="chip text-ink hover:bg-border-soft" data-testid="comms-ask-record" onClick={record}>Record advice</button>}
        {canAsk && !household && <button className="chip text-ink hover:bg-border-soft" data-testid="comms-ask-attest" onClick={() => nav.say?.("I want to attest my communications.")}>Attest</button>}
      </>} />
      <Card className="mb-4 overflow-hidden p-0"><CommsFigures result={data} /></Card>
      {data.people.length > 0 && <Card className="mb-4 overflow-hidden p-0"><CommsPeople people={data.people} /></Card>}
      {data.attestations.length > 0 && <Card className="mb-4 overflow-hidden p-0"><CommsAttestations rows={data.attestations} /></Card>}
      {data.records.length === 0 ? <Empty>Nothing on record.</Empty> : (
        <Card className="overflow-hidden p-0">
          <div className="divide-y divide-border-soft" data-testid="comms-rows">
            {data.records.map((r: any) => <CommsRecordRow key={r.reference} r={r} />)}
          </div>
        </Card>
      )}
    </div>
  );
}
