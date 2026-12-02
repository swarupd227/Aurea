"use client";

import { useEffect, useState } from "react";
import { RefreshCw, Undo2 } from "lucide-react";
import { Breadcrumb, Card, ErrorState, Spinner, StatusBadge } from "@/components/ui";
import { AllocationDonut } from "@/components/Charts";
import { useAgentRunner } from "@/components/AgentConsole";
import RecommendationCard from "@/components/RecommendationCard";
import { Markdown } from "@/app/workspace/components/Markdown";
import { useApi } from "@/lib/hooks";
import { api } from "@/lib/api";
import { withRef } from "@/lib/refs";
import { ReconStanding } from "@/app/workspace/components/artifacts/ReconStanding";
import { ViewLink, useViewNav } from "./ViewNav";
import { ViewHeader, chip } from "./ViewHeader";
import { ReportBasisChips } from "@/components/ReportBasis";
import { ReportState } from "./ReportsView";
import { ReportReleaseCard } from "@/app/workspace/components/artifacts/ReportReleaseCard";
import { PackSections } from "@/components/PackSections";
import { firmLocale } from "@/lib/format";

/** One client report, as the client would read it, and what can happen to it next. A report reaches
 * a client only by a person approving its proposal, shown below it. In the work pane, redrafting and
 * withdrawing are the conversation's tools, behind their Confirm card; on a page they act directly. */
export function ReportView({ id }: { id: string }) {
  const nav = useViewNav();
  const runner = useAgentRunner();
  const { data: r, loading, error, refetch } = useApi<any>(`/api/engage/reports/${id}`, [id]);
  const { data: release, refetch: recheck } = useApi<any>(`/api/engage/reports/${id}/release`, [id]);
  const [rec, setRec] = useState<any>(null);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (!r?.awaiting_decision) return setRec(null);
    api(`/api/studio/recommendations/${r.recommendation_id}`).then(setRec).catch(() => setRec(null));
  }, [r?.awaiting_decision, r?.recommendation_id]);

  if (loading) return <Spinner />;
  if (error || !r) return <Card><ErrorState what="this report" message={error ?? "Not found"} onRetry={refetch} /></Card>;

  function redraft() {
    // A plan summary (B-196) is redrafted by its own agent, from the plan of record's frozen figures.
    const summary = r.kind === "plan_summary";
    if (r.kind === "quarterly_pack") {
      if (nav.say) return nav.say(withRef(`Draft the quarterly client pack for ${r.household_name} again.`, "household", r.household_id));
      return runner.run({ agentKey: "quarterly_pack", subjectType: "household", subjectId: r.household_id, label: "Quarterly pack" });
    }
    if (nav.say) return nav.say(withRef(summary ? `Draft the plan summary for ${r.household_name} again.` : `Draft a fresh client report for ${r.household_name}.`,
      "household", r.household_id));
    runner.run(summary ? { agentKey: "plan_summary", subjectType: "household", subjectId: r.household_id, label: "Plan summary" }
      : { agentKey: "research_reporting", subjectType: "household", subjectId: r.household_id, label: "Research note" });
  }

  async function withdraw() {
    if (nav.say) return nav.say(withRef(`Withdraw the report "${r.title}" from ${r.household_name}.`, "report", id));
    if (!confirming) return setConfirming(true);
    setBusy(true);
    setErr(null);
    try {
      await api(`/api/studio/recommendations/${r.recommendation_id}/rollback`, { body: {} });
      setConfirming(false);
      await refetch();
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="view-container">
      {!nav.inPane && <Breadcrumb items={[{ label: "Reports", href: "/studio/reports" }, { label: r.title }]} />}
      <ViewHeader
        title={r.title}
        meta={
          <>
            <ViewLink href={`/studio/clients/${r.household_id}`} className={`${chip} hover:text-ink`}>{r.household_name}</ViewLink>
            {r.period && <span className={`${chip} tabular-nums`}>{r.period}</span>}
            <StatusBadge status={r.status} />
            <ReportState report={r} />
            {r.data?.commentary_omitted && (
              <span className={`${chip} text-warn`} data-testid="report-commentary-omitted">
                No house view · {r.data.commentary_omitted === "no_research" ? "no published research" : "model unavailable"}
              </span>
            )}
            <ReportBasisChips basis={r.data?.price_basis} disclosureRecorded={r.data?.disclosure?.recorded} />
            {r.data?.allocation && !r.data.price_basis && <span className={`${chip} text-warn`} data-testid="report-basis-missing">Price basis not recorded</span>}
            {r.data?.values_omitted && <span className={chip} data-testid="report-values-omitted">Values not on file</span>}
            <ReconStanding standing={r.reconciliation} />
            {r.published_at && <span className={`${chip} tabular-nums`}>Published {new Date(r.published_at).toLocaleDateString(firmLocale())}</span>}
          </>
        }
        actions={
          <>
            {r.can_withdraw && (
              <button className="btn-outline text-xs" data-testid="report-withdraw" disabled={busy} onClick={withdraw}>
                <Undo2 size={13} /> {confirming ? "Confirm withdraw" : "Withdraw"}
              </button>
            )}
            {r.status === "draft" && (
              <button className="btn-outline text-xs" data-testid="report-redraft" onClick={redraft}>
                <RefreshCw size={13} /> Redraft
              </button>
            )}
          </>
        }
      />
      {err && <div className="mb-3 text-xs text-crit">{err}</div>}
      {release && <div className="mb-4"><ReportReleaseCard result={release} /></div>}

      <Card>
        {r.data?.allocation && (
          <div className="mb-5 border-b border-border-soft pb-5" data-testid="report-allocation">
            <AllocationDonut data={r.data.allocation} size={160} />
          </div>
        )}
        {r.data?.pack && <div className="mb-5 border-b border-border-soft pb-5"><PackSections pack={r.data.pack} /></div>}
        <div className="space-y-5" data-testid="report-sections">
          {r.sections?.map((s: any, i: number) => (
            <section key={i}>
              <h3 className="mb-1 font-semibold text-ink">{s.heading}</h3>
              <Markdown text={s.body} className="text-sm text-ink-soft" />
            </section>
          ))}
        </div>
      </Card>

      {rec?.status === "proposed" && (
        <div className="mt-5">
          <RecommendationCard rec={rec} inReport defaultOpen onDecided={(u) => { setRec(u); refetch(); recheck(); nav.changed(); }} />
        </div>
      )}
    </div>
  );
}
