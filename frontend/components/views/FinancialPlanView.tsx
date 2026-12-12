"use client";

import { useState, type ReactNode } from "react";

import { Card, Empty, ErrorState, SkeletonList } from "@/components/ui";
import { money } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import { bandChip, pct1 } from "@/app/workspace/components/artifacts/PlanCard";
import { ScenariosTable } from "@/app/workspace/components/artifacts/ScenarioCard";
import { GoalSizingBody, GoalSizingChips } from "@/app/workspace/components/artifacts/GoalSizingCard";
import { RetirementStackBody, RetirementStackChips } from "@/app/workspace/components/artifacts/RetirementStackCard";
import { PlanningMeasuresBody, PlanningMeasuresChips } from "@/app/workspace/components/artifacts/PlanningMeasuresCard";
import { SocialSecurityTable } from "@/app/workspace/components/artifacts/SocialSecurityCard";
import { HealthcareChips, HealthcareTable } from "@/app/workspace/components/artifacts/HealthcareCard";
import { TriggerChips, TriggersTable } from "@/app/workspace/components/artifacts/PlanTriggersCard";
import { BenefitChips, BenefitsTable } from "@/app/workspace/components/artifacts/EmployerBenefitsCard";
import { GuardrailChips, GuardrailTable } from "@/app/workspace/components/artifacts/GuardrailCard";
import { SurvivorScenarios } from "@/app/workspace/components/artifacts/SurvivorCard";
import { agesOfLabel, basisLabel, planToLabel, RATE_ASSUMED, returnsLabel } from "@/lib/planBasis";
import { PlanInputsChips, SequenceIllustration } from "@/components/PlanInputs";
import { FiguresTable, FreshnessChip, PlanStateChip, ReviewNeedChip, SummaryChip } from "@/app/workspace/components/artifacts/PlanRecordCard";
import { AdviceHoldChips } from "@/app/workspace/components/artifacts/AdvicePracticeCard";
import { reviewDay } from "@/app/workspace/components/artifacts/ReviewsCard";
import { withRef } from "@/lib/refs";
import { HouseholdPolicyView } from "./HouseholdPolicyView";
import { ViewLink, useViewNav } from "./ViewNav";
import { AllClients, ViewHeader } from "./ViewHeader";

function Tile({ label, value, tone = "text-ink" }: { label: string; value: string | number; tone?: string }) {
  return (
    <Card>
      <div className="tile-label">{label}</div>
      <div className={`font-mono text-lg tabular-nums ${tone}`}>{value}</div>
    </Card>
  );
}

const th = "px-4 py-2 font-medium";

/** Every goal sized and funded, with its horizon's vehicle categories (B-394). The step-up typed here is only tried out:
 * a goal is recorded or changed through the conversation, and in the pane these buttons are sentences handed to it. */
function PlanGoals({ household, name, canRecord }: { household: string; name: string; canRecord: boolean }) {
  const [typed, setTyped] = useState("");
  const [step, setStep] = useState<number | null>(null);
  const nav = useViewNav();
  const { data, error } = useApi<any>(`/api/plan/goals?household=${household}${step != null ? `&step_up=${step}` : ""}`, [household, step]);
  if (error || !data || data.household_id !== household) return null;
  const say = nav.say;
  const apply = () => {
    const v = Number(typed);
    setStep(typed.trim() && v > 0 && v <= 50 ? v : null);
  };
  return (
    <Card className="mb-4 overflow-hidden p-0" data-testid="plan-goals">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <div className="mr-1 text-sm font-medium text-ink">Goals</div>
          <GoalSizingChips result={data} />
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <label className="flex items-center gap-1.5 text-xs text-ink-muted">
            Step-up % a year
            <input className="input w-20 text-xs" inputMode="decimal" value={typed} onChange={(e) => setTyped(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && apply()} onBlur={apply} data-testid="plan-goals-step-up" />
          </label>
          {say && canRecord && <button className="btn-outline text-xs" data-testid="plan-goals-add" onClick={() => say(withRef(`Add a goal for ${name}.`, "household", household))}>Add goal</button>}
        </div>
      </div>
      <GoalSizingBody result={data} />
    </Card>
  );
}

/** India's planning measures (B-400): the construction-first order for one household, or every household's with the
 * firm's shares. It shows only for India. The emergency fund is recorded through the conversation. */
function PlanMeasures({ household = null, name }: { household?: string | null; name?: string }) {
  const nav = useViewNav();
  const { data, error } = useApi<any>(household ? `/api/plan/measures?household=${household}` : "/api/plan/measures", [household]);
  if (error || !data || data.applies === false || (household ? data.household_id !== household : data.scope !== "firm")) return null;
  const say = nav.say;
  return (
    <Card className="mb-4 overflow-hidden p-0" data-testid="plan-measures">
      <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <div className="mr-1 text-sm font-medium text-ink">Planning measures</div>
          <PlanningMeasuresChips result={data} />
        </div>
        {say && household && data.can_record && (
          <button className="btn-outline text-xs" data-testid="plan-measures-emergency" onClick={() => say(withRef(`Record the emergency fund for ${name}.`, "household", household))}>Record emergency fund</button>
        )}
      </div>
      <PlanningMeasuresBody result={data} />
    </Card>
  );
}

/** India's retirement stack inside the projection (B-395). It shows only for an Indian household. An annuity rate or a
 * drawing typed here is only tried out; a contribution or a quote is recorded through the conversation, and these buttons
 * are sentences handed to it. */
function PlanRetirementStack({ household, name }: { household: string; name: string }) {
  const [typed, setTyped] = useState({ rate: "", monthly: "" });
  const [tried, setTried] = useState({ rate: 0, monthly: 0 });
  const nav = useViewNav();
  const query = `${tried.rate ? `&annuity_rate=${tried.rate}` : ""}${tried.monthly ? `&monthly_withdrawal=${tried.monthly}` : ""}`;
  const { data, error } = useApi<any>(`/api/plan/retirement-stack?household=${household}${query}`, [household, query]);
  if (error || !data || data.household_id !== household || data.applies === false) return null;
  const say = nav.say;
  const apply = () => {
    const rate = Number(typed.rate);
    const monthly = Number(typed.monthly.replace(/,/g, ""));
    setTried({ rate: rate > 0 && rate <= 20 ? rate : 0, monthly: monthly > 0 ? monthly : 0 });
  };
  const ask = (sentence: string) => say?.(withRef(sentence, "household", household));
  const field = (key: "rate" | "monthly", label: string, testid: string) => (
    <label className="flex items-center gap-1.5 text-xs text-ink-muted">
      {label}
      <input className="input w-24 text-xs" inputMode="decimal" value={typed[key]} onChange={(e) => setTyped({ ...typed, [key]: e.target.value })}
        onKeyDown={(e) => e.key === "Enter" && apply()} onBlur={apply} data-testid={testid} />
    </label>
  );
  return (
    <Card className="mb-4 overflow-hidden p-0" data-testid="plan-retirement-stack">
      <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <div className="mr-1 text-sm font-medium text-ink">Retirement stack</div>
          <RetirementStackChips result={data} />
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {data.status === "on_file" && field("rate", "Try annuity %", "plan-stack-annuity")}
          {data.status === "on_file" && field("monthly", "Try a month", "plan-stack-monthly")}
          {say && data.can_record && <button className="btn-outline text-xs" data-testid="plan-stack-contribution" onClick={() => ask(`Record a monthly provident fund or pension contribution for ${name}.`)}>Record contribution</button>}
          {say && data.can_record && <button className="btn-outline text-xs" data-testid="plan-stack-quote" onClick={() => ask(`Record a quoted annuity rate for ${name}.`)}>Record annuity quote</button>}
        </div>
      </div>
      <RetirementStackBody result={data} />
    </Card>
  );
}

/** Social Security for a US couple, pair by pair (B-184). It lays the claims out; the claim is the client's. */
function PlanSocialSecurity({ household }: { household: string }) {
  const { data } = useApi<any>(`/api/plan/social-security?household=${household}`, [household]);
  if (!data || data.status === "not_assessed" || !(data.pairs ?? []).length) return null;
  return (
    <Card className="mb-4 overflow-hidden p-0" data-testid="plan-social-security">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-4 py-2.5">
        <div className="text-sm font-medium text-ink">Social Security</div>
        <span className="chip text-ink-muted">today&rsquo;s money</span>
        <span className="chip text-ink-muted">lays out · the claim is the client&rsquo;s</span>
        {data.status === "one_statement" && <span className="chip text-warn">one statement · spousal and survivor not assessed</span>}
      </div>
      <SocialSecurityTable result={data} />
    </Card>
  );
}

/** What has given the plan a reason to be looked at again, and how fast it was (B-188). The tier is set in the conversation. */
function PlanTriggers({ household }: { household: string }) {
  const { data } = useApi<any>(`/api/plan/triggers?household=${household}`, [household]);
  if (!data || (!(data.triggers ?? []).length && !data.tier)) return null;
  return (
    <Card className="mb-4 overflow-hidden p-0" data-testid="plan-triggers-section">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-4 py-2.5">
        <div className="text-sm font-medium text-ink">Triggers</div>
        <TriggerChips result={data} />
      </div>
      <TriggersTable result={data} />
    </Card>
  );
}

/** If either of a couple dies first: income, the plan and the papers (B-584). Shown for a couple only. */
function PlanSurvivor({ household }: { household: string }) {
  const { data } = useApi<any>(`/api/plan/survivor?household=${household}`, [household]);
  // Hidden for a household that is not a couple; a couple the read could not assess says why.
  if (!data || (data.status !== "assessed" && data.applies !== true)) return null;
  return (
    <Card className="mb-4 overflow-hidden p-0" data-testid="plan-survivor">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-4 py-2.5">
        <div className="text-sm font-medium text-ink">If either dies first</div>
        <span className="chip text-ink-muted">today&rsquo;s money</span>
        <span className="chip text-ink-muted">estimate</span>
        <span className="chip text-ink-muted">spending held · single-filer tax not modelled</span>
        {data.status !== "assessed" && <span className="chip text-warn">not assessed</span>}
      </div>
      {data.status === "assessed"
        ? <SurvivorScenarios result={data} />
        : data.reason && <div className="px-4 py-2"><span className="chip text-warn" title={data.reason}>{data.reason}</span></div>}
    </Card>
  );
}

/** Guardrail spending beside fixed spending, from the terms on the IPS (B-180). It shows only when the IPS has terms. */
function PlanGuardrails({ household }: { household: string }) {
  const { data } = useApi<any>(`/api/plan/guardrails?household=${household}`, [household]);
  if (!data || data.status !== "assessed") return null;
  return (
    <Card className="mb-4 overflow-hidden p-0" data-testid="plan-guardrails">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-4 py-2.5">
        <div className="text-sm font-medium text-ink">Guardrail spending</div>
        <GuardrailChips result={data} />
      </div>
      <GuardrailTable result={data} />
    </Card>
  );
}

/** What an employer's plan gives each person, from the plan document (B-193). Recorded in the conversation; moves no figure. */
function PlanEmployerBenefits({ household }: { household: string }) {
  const { data } = useApi<any>(`/api/plan/employer-benefits?household=${household}`, [household]);
  if (!data || !(data.benefits ?? []).length) return null;
  return (
    <Card className="mb-4 overflow-hidden p-0" data-testid="plan-employer-benefits">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-4 py-2.5">
        <div className="text-sm font-medium text-ink">Employer benefits</div>
        <BenefitChips result={data} />
      </div>
      <BenefitsTable result={data} />
    </Card>
  );
}

/** The household's saved scenarios, ranked (B-179). They are run and saved in the conversation. */
function PlanScenarios({ household }: { household: string }) {
  const { data } = useApi<any>(`/api/plan/scenarios?household=${household}`, [household]);
  const rows: any[] = data?.scenarios ?? [];
  if (!rows.length) return null;
  return (
    <Card className="mb-4 overflow-hidden p-0" data-testid="plan-scenarios">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-4 py-2.5">
        <div className="text-sm font-medium text-ink">Scenarios</div>
        <span className="chip text-ink-muted">ranked by points per 10k given up</span>
        <span className="chip text-ink-muted">saving changes no record</span>
      </div>
      <ScenariosTable rows={rows} />
    </Card>
  );
}
const num = "px-4 py-2 text-right font-mono text-xs tabular-nums text-ink-muted";

const EVENT_KIND: Record<string, string> = { baseline: "Baseline", review: "Review", delivery: "Delivery" };

/** The household's plan of record (B-181): where it stands, worked out from what is recorded; the baseline's frozen
 * figures beside today's; the delivered plan, its freshness and tasks; and every event. A baseline, a review and a
 * delivery are recorded through the conversation: in the pane these buttons are sentences handed to it, so each goes
 * through its tool and Confirm card. Readers outside the record's roles get nothing back, and see nothing. */
function PlanRecordSection({ household }: { household: string }) {
  const nav = useViewNav();
  const { data, error } = useApi<any>(`/api/plan-record?household=${household}`, [household]);
  if (error || !data || data.household_id !== household) return null;
  const st = data.state as string;
  const say = nav.say;
  const name = data.household as string;
  const ask = (sentence: string) => say?.(withRef(sentence, "household", data.household_id));
  const canBaseline = data.can_prepare && data.data.missing.length === 0 && (["data_complete", "delivered", "implementing", "complete"].includes(st) || !!data.sent_back);
  const canReview = data.can_review && ["baseline", "scenarios", "in_review"].includes(st);
  const canDeliver = data.can_prepare && (st === "reviewed" || (["baseline", "scenarios"].includes(st) && !data.review_need?.needed));
  const record = data.plan_of_record;
  const c = data.complexity;
  // The client's summary (B-196) is drafted by its agent from the frozen figures; a new draft is offered when the plan
  // may go to the client and none is drafted, or the newest is a draft or of an earlier baseline.
  const summary = data.summary;
  const summaryCurrent = summary && data.baseline && summary.baseline_id === data.baseline.id;
  const canSummarise = data.can_prepare && data.summary_ready?.ok && !(summaryCurrent && (summary.with_client || summary.awaiting_decision));
  return (
    <Card className="mb-4 overflow-hidden p-0" data-testid="plan-record">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <div className="mr-1 text-sm font-medium text-ink">Plan of record</div>
          <PlanStateChip state={st} />
          {data.version ? <span className="chip tabular-nums text-ink-muted">v{data.version}</span> : null}
          <span className="chip text-ink-muted">{data.owner} next</span>
          <ReviewNeedChip need={data.review_need} />
          <FreshnessChip f={data.freshness} />
          <SummaryChip summary={summary} baselineId={data.baseline?.id} />
          <AdviceHoldChips gate={data.pre_advice} />
        </div>
        {say && (
          <div className="flex flex-wrap gap-1.5">
            {summary && <ViewLink href={`/studio/reports/${summary.report_id}`} className="btn-outline text-xs" data-testid="plan-record-summary-open">Open summary</ViewLink>}
            {canSummarise && <button className="btn-outline text-xs" data-testid="plan-record-summary" onClick={() => ask(`Draft the plan summary for ${name}.`)}>Draft summary</button>}
            {canBaseline && <button className="btn-outline text-xs" data-testid="plan-record-baseline" onClick={() => ask(`Record a plan baseline for ${name}.`)}>Record baseline</button>}
            {canReview && <button className="btn-outline text-xs" data-testid="plan-record-review" onClick={() => ask(`Record my review of ${name}'s plan baseline.`)}>Record review</button>}
            {canDeliver && <button className="btn-outline text-xs" data-testid="plan-record-deliver" onClick={() => ask(`Record that ${name}'s plan was delivered.`)}>Record delivery</button>}
          </div>
        )}
      </div>
      <div className="flex flex-wrap gap-1.5 px-4 py-2.5" data-testid="plan-record-facts">
        <span className="chip tabular-nums text-ink-muted">facts {data.data.on_file}/{data.data.read}</span>
        {data.data.missing.map((m: any) => <span key={m.text} className="chip text-warn">missing {m.text}</span>)}
        <span className="chip tabular-nums text-ink-muted" title={c.parts.filter((p: any) => p.count).map((p: any) => `${p.count} ${p.part.replace(/_/g, " ")}`).join(", ")}>complexity {c.score}</span>
        {data.scenarios_since_baseline > 0 && <span className="chip tabular-nums text-ink-muted">{data.scenarios_since_baseline} scenarios since baseline</span>}
        {data.sent_back && <span className="chip text-warn" title={data.sent_back.findings ?? undefined}>sent back {reviewDay(data.sent_back.happened_on)} · new baseline needed</span>}
        {data.review && <span className={`chip ${data.review.outcome === "passed" ? "text-ok" : "text-warn"}`}>review {data.review.outcome} · {data.review.recorded_by}</span>}
      </div>
      {data.baseline && (
        <div className="border-t border-border-soft">
          <div className="flex flex-wrap gap-1.5 px-4 pt-2.5">
            <span className="chip text-ink-muted">baseline {reviewDay(data.baseline.happened_on)} · {data.baseline.recorded_by}</span>
            <span className="chip text-ink-muted">assumptions {data.baseline.figures?.assumption_version}</span>
            <span className="chip text-ink-muted">estimates</span>
          </div>
          <FiguresTable frozen={data.baseline.figures} today={data.today} differences={data.differences} />
        </div>
      )}
      {record && (
        <div className="border-t border-border-soft" data-testid="plan-record-delivered">
          <div className="flex flex-wrap gap-1.5 px-4 py-2.5">
            <span className="chip text-ok">v{record.version} delivered {reviewDay(record.happened_on)}</span>
            <span className="chip text-ink-muted" title={record.evidence ?? undefined}>{record.evidence_kind}</span>
            <span className="chip text-ink-muted">figures frozen · assumptions {record.figures?.assumption_version}</span>
            <span className="chip text-ink-muted">{record.review?.needed ? `reviewed ${reviewDay(record.review.on)} · ${record.review.by}` : "no review needed"}</span>
          </div>
          {record.tasks.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-sm" data-testid="plan-record-tasks">
                <thead><tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted"><th className={th}>Action item</th><th className={th}>For</th><th className={th}>Due</th><th className={th}>Status</th></tr></thead>
                <tbody className="divide-y divide-border-soft">
                  {record.tasks.map((t: any) => (
                    <tr key={t.id}>
                      <td className="px-4 py-2 text-ink">{t.title}</td>
                      <td className="px-4 py-2 text-xs text-ink-muted">{t.assigned_to ?? "unassigned"}</td>
                      <td className={`px-4 py-2 font-mono text-xs tabular-nums ${t.overdue ? "text-crit" : "text-ink-muted"}`}>{t.due_date ? reviewDay(t.due_date) : "—"}</td>
                      <td className="px-4 py-2"><span className={`chip ${t.status === "open" ? "text-info" : "text-ink-muted"}`}>{t.status}</span></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
      {data.history.length > 0 && (
        <div className="overflow-x-auto border-t border-border-soft">
          <table className="w-full text-sm" data-testid="plan-record-history">
            <thead><tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted"><th className={th}>Event</th><th className={`${th} text-right`}>Version</th><th className={th}>On</th><th className={th}>By</th><th className={th}>Outcome</th></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {data.history.map((e: any) => (
                <tr key={e.id}>
                  <td className="px-4 py-2 text-ink">{EVENT_KIND[e.kind] ?? e.kind}</td>
                  <td className={num}>v{e.version}</td>
                  <td className="px-4 py-2 font-mono text-xs tabular-nums text-ink-muted">{reviewDay(e.happened_on)}</td>
                  <td className="px-4 py-2 text-xs text-ink-muted">{e.recorded_by}</td>
                  <td className="px-4 py-2">
                    {e.outcome && <span className={`chip ${e.outcome === "passed" ? "text-ok" : "text-warn"}`} title={e.findings ?? undefined}>{e.outcome}</span>}
                    {e.evidence_kind && <span className="chip text-ink-muted" title={e.evidence ?? undefined}>{e.evidence_kind}{e.action_items ? ` · ${e.action_items} items` : ""}</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

/** The plan's page, with one client's tabs: the plan, and the allocation policy against actual (B-430). */
export function FinancialPlanView({ household = null, tab = null }: { household?: string | null; tab?: string | null }) {
  if (!household) return <Plan />;
  const allocation = tab === "allocation";
  const tabClass = (on: boolean) => `whitespace-nowrap rounded-md px-2.5 py-1 text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent ${
    on ? "bg-border-soft font-medium text-ink" : "text-ink-muted hover:bg-border-soft hover:text-ink"}`;
  const tabs = (
    <div className="mb-4 flex flex-wrap gap-1" data-testid="plan-tabs">
      <ViewLink href={`/studio/plan?household=${household}`} className={tabClass(!allocation)} aria-current={allocation ? undefined : "page"} data-testid="plan-tab-plan">Plan</ViewLink>
      <ViewLink href={`/studio/plan?household=${household}&tab=allocation`} className={tabClass(allocation)} aria-current={allocation ? "page" : undefined} data-testid="plan-tab-allocation">Allocation policy</ViewLink>
    </div>
  );
  return allocation ? <HouseholdPolicyView household={household} tabs={tabs} /> : <Plan household={household} tabs={tabs} />;
}

/** One household's plan, read beside the conversation. What it works from is recorded through Astra, because
 * each figure comes from a statement; with no household it lists whom to open. */
function Plan({ household = null, tabs }: { household?: string | null; tabs?: ReactNode }) {
  const { data, loading, error, refetch } = useApi<any>(household ? `/api/plan?household=${household}` : "/api/plan", [household]);
  if (error) return <div className="view-container"><Card><ErrorState what="the financial plan" message={error} onRetry={refetch} /></Card></div>;
  // Moving between the list and one client, the last response is still here for a render.
  if (loading || !data || (data.household_id ?? null) !== household) return <div className="view-container"><SkeletonList count={4} /></div>;

  if (!household) {
    return (
      <div className="view-container">
        <ViewHeader title="Financial plan" />
        <PlanMeasures />
        {data.households.length === 0 ? <Empty>No households.</Empty> : (
          <Card className="overflow-hidden p-0">
            <div className="divide-y divide-border-soft" data-testid="plan-clients">
              {data.households.map((h: any) => (
                <ViewLink key={h.household_id} href={`/studio/plan?household=${h.household_id}`} className="block px-4 py-2 text-sm text-ink hover:underline">{h.household}</ViewLink>
              ))}
            </div>
          </Card>
        )}
      </div>
    );
  }

  const r = data.retirement;
  const c = data.cash;
  const reserve = c.reserve;
  const f = data.funded;
  return (
    <div className="view-container">
      <ViewHeader title={`Financial plan · ${data.household}`} actions={<AllClients href="/studio/plan" />} />
      {tabs}
      <div className="mb-4 grid grid-cols-2 gap-3 cq-md:grid-cols-5" data-testid="plan-summary">
        <Tile label="Probability of success" value={r ? `${Math.round(r.success_probability * 100)}%` : "—"} tone={r?.on_track ? "text-ok" : "text-warn"} />
        <Tile label="Funded ratio" value={f?.ratio != null ? f.ratio.toFixed(2) : "—"} tone={f?.ratio != null && f.ratio < 1 ? "text-warn" : "text-ink"} />
        <Tile label="Sustainable a year" value={r ? money(r.sustainable_income) : "—"} />
        <Tile label="Withdrawal rate" value={r?.withdrawal_rate != null ? pct1(r.withdrawal_rate) : "—"} tone="text-ink-muted" />
        <Tile label="All cash, in months of spending" value={reserve.status === "assessed" ? `${reserve.months} months` : "not assessed"} tone={reserve.status === "assessed" && reserve.months < reserve.target_months ? "text-warn" : "text-ink-muted"} />
      </div>
      <Card className="mb-4">
        <div className="flex flex-wrap gap-1.5" data-testid="plan-basis">
          <span className="chip text-ink-muted">estimates from what is on file</span>
          <span className="chip text-ink-muted" data-testid="plan-returns-source">{returnsLabel(data.assumptions_source)}</span>
          {data.assumptions_version != null && <span className="chip tabular-nums text-ink-muted">assumptions v{data.assumptions_version}</span>}
          {r?.band && bandChip[r.band] && <span className={`chip ${bandChip[r.band][1]}`} data-testid="plan-band">{bandChip[r.band][0]}</span>}
          {f?.ratio != null && (
            <span className="chip tabular-nums text-ink-muted" data-testid="plan-funded">
              {money(f.assets)} book{f.stack_assets != null ? ` + ${money(f.stack_assets)} retirement stack` : ""} / {money(f.pv_needs)} needs today · {pct1(f.discount_rate)} {f.discount_whose === "firm" ? "firm rate" : "cash return"}
            </span>
          )}
          {f?.ratio != null && <span className="chip text-ink-muted">contributions, earnings and {f.stack_assets != null ? "other " : ""}held away not counted</span>}
          {f?.ratio_without_stack != null && <span className="chip tabular-nums text-ink-muted" data-testid="plan-funded-without">funded {f.ratio_without_stack.toFixed(2)} without the stack</span>}
          {r?.stack && <span className="chip tabular-nums text-ink-muted" data-testid="plan-success-without">success {Math.round(r.stack.without.success_probability * 100)}% without the stack</span>}
          {f?.tiers === "not_on_file" && <span className="chip text-ink-muted">no goal tiers · every goal counted</span>}
          {r?.failed_shortfall_today ? (
            <span className="chip tabular-nums text-warn">failed paths · out at {r.median_depletion_age} · {money(r.failed_shortfall_today)} unpaid</span>
          ) : null}
          {r && <span className="chip text-ink-muted" data-testid="plan-money-basis">today&rsquo;s money</span>}
          {r && <span className="chip text-ink-muted">{{ stated: "income stated", recorded_spending: "income from recorded spending", assumed_draw: "income assumed at 5% of the pot" }[r.income_basis as string]}</span>}
          {c.basis === "assets_only" && <span className="chip text-warn">assets only</span>}
          <span className="chip text-ink-muted">tax and survivor income not modelled</span>
          {(data.assumption_basis ?? []).map((b: any) => (
            <span key={b.key} className="chip text-ink-muted" data-testid="plan-market-basis" title={`${b.source} · ${b.basis}`}>{basisLabel(b)}</span>
          ))}
        </div>
      </Card>

      <PlanRecordSection household={household} />

      {data.inputs && (
        <Card className="mb-4 overflow-hidden p-0" data-testid="plan-inputs-card">
          <div className="border-b border-border-soft px-4 py-2.5 text-sm font-medium text-ink">What it works from</div>
          <div className="grid grid-cols-2 gap-3 px-4 py-3 cq-md:grid-cols-4">
            {[["Oldest input", data.inputs.oldest ? `${data.inputs.oldest.days}d` : "—"],
              [`Older than ${data.inputs.line_days}d`, `${data.inputs.older_than_line} of ${data.inputs.inputs}`],
              ["Undated", data.inputs.undated],
              ["Facts on file", data.inputs.completeness?.read ? `${data.inputs.completeness.on_file}/${data.inputs.completeness.read}` : "—"]].map(([label, v]) => (
              <div key={label as string}><div className="tile-label">{label}</div><div className="font-mono text-sm tabular-nums text-ink">{v}</div></div>
            ))}
          </div>
          <div className="border-t border-border-soft px-4 py-2.5">
            <PlanInputsChips inputs={data.inputs} />
          </div>
        </Card>
      )}

      {r && (
        <Card className="mb-4 overflow-hidden p-0" data-testid="plan-retirement">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-4 py-2.5">
            <div className="text-sm font-medium text-ink" data-testid="plan-retirement-span">Retirement at {r.retirement_age}, {planToLabel(r)}</div>
            <div className="flex flex-wrap gap-1.5">
              {agesOfLabel(r) && <span className="chip text-ink-muted">{agesOfLabel(r)}</span>}
              {r.plan_to?.assumed && <span className="chip text-warn">plan-to age assumed</span>}
            </div>
          </div>
          <div className="grid grid-cols-2 gap-3 px-4 py-3 cq-md:grid-cols-4">
            {[["Income needed", money(r.income_need ?? r.income_target)], ["Counted on", money(r.guaranteed_income)], ["From the portfolio", money(r.income_target)], ["Projected pot", money(r.projected_at_retirement_today ?? r.projected_at_retirement)],
              // The 4% rule of thumb is a US figure: the plan carries it for a US household and for nobody else (B-393).
              ...(r.rule_of_thumb_income != null ? [["At the 4% rule", money(r.rule_of_thumb_income)]] : []),
              ["Early crash", `${Math.round(r.sequence_risk.early_crash * 100)}%`],
              ["Essentials covered", r.essentials_covered != null ? pct1(r.essentials_covered) : "—"], ["Depletes at", r.median_depletion_age ?? "—"]].map(([label, v]) => (
              <div key={label as string}><div className="tile-label">{label}</div><div className="font-mono text-sm tabular-nums text-ink">{v}</div></div>
            ))}
          </div>
          <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-4 py-2.5">
            {r.levers.map((l: any) => <span key={l.key} className="chip text-ink-muted">{l.label}: {Math.round(l.success * 100)}%</span>)}
          </div>
          {r.sequence_risk?.illustration && (
            <div className="border-t border-border-soft px-4 py-2.5">
              <SequenceIllustration ill={r.sequence_risk.illustration} testid="plan-sequence-illustration" />
            </div>
          )}
        </Card>
      )}

      <PlanMeasures household={data.household_id} name={data.household} />

      <PlanRetirementStack key={data.household_id} household={data.household_id} name={data.household} />

      <PlanGoals household={data.household_id} name={data.household} canRecord={!!data.can_record} />

      <Card className="mb-4 overflow-hidden p-0">
        <div className="border-b border-border-soft px-4 py-2.5 text-sm font-medium text-ink">Income to count on</div>
        {data.streams.length === 0 ? <div className="px-4 py-3"><span className="chip text-ink-muted">none on file</span></div> : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm" data-testid="plan-streams">
              <thead><tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted"><th className={th}>Income</th><th className={`${th} text-right`}>A year</th><th className={`${th} text-right`}>From age</th><th className={th}>Choices</th></tr></thead>
              <tbody className="divide-y divide-border-soft">
                {data.streams.map((s: any) => (
                  <tr key={s.id} title={s.document}>
                    <td className="px-4 py-2 text-ink">{s.name}<span className="ml-1 text-xs text-ink-muted">{s.person}</span></td>
                    <td className={num}>{money(s.planned_annual)}</td>
                    <td className={num}>{s.start_age}{s.end_age ? <span className="text-ink-muted"> to {s.end_age}</span> : null}</td>
                    <td className="px-4 py-2">
                      <div className="flex flex-wrap gap-1.5">
                        {s.claiming?.claims.map((x: any) => <span key={x.age} className="chip text-ink-muted" title={x.breaks_even ? Object.entries(x.breaks_even).map(([k, v]) => `beats ${k} by ${v}`).join(", ") : undefined}>at {x.age}: {money(x.annual)}</span>)}
                        {s.pension_options?.lump_sum != null && <span className="chip text-ink-muted">lump {money(s.pension_options.lump_sum)} · {s.pension_options.years_to_match_lump}y{s.pension_options.implied_return != null ? ` · ${pct1(s.pension_options.implied_return)} implied` : ""}</span>}
                        {s.pension_options?.joint_annual != null && <span className="chip text-ink-muted">joint {money(s.pension_options.joint_annual)} · costs {pct1(s.pension_options.cost_of_joint)}</span>}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card className="mb-4 overflow-hidden p-0">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-4 py-2.5">
          <div className="text-sm font-medium text-ink">Cash and debts</div>
          <div className="flex flex-wrap gap-1.5">
            <span className="chip text-ink-muted">{money(reserve.cash)} cash</span>
            {reserve.status === "assessed" && reserve.short_by > 0 && <span className="chip text-warn">short {money(reserve.short_by)} of {reserve.target_months} months</span>}
            {c.cash_flow.status === "assessed" && <span className={`chip ${c.cash_flow.surplus < 0 ? "text-crit" : "text-ok"}`}>{money(c.cash_flow.surplus)}/yr surplus before tax</span>}
          </div>
        </div>
        {c.debts.length === 0 ? <div className="px-4 py-3"><span className="chip text-ink-muted">no debt on file</span></div> : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm" data-testid="plan-debts">
              <thead><tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted"><th className={th}>Debt</th><th className={`${th} text-right`}>Owed</th><th className={`${th} text-right`}>Rate</th><th className={`${th} text-right`}>Clears in</th><th className={`${th} text-right`}>Interest left</th><th className={th}>Status</th></tr></thead>
              <tbody className="divide-y divide-border-soft">
                {c.debts.map((d: any) => (
                  <tr key={d.id}>
                    <td className="px-4 py-2 text-ink">{d.name}</td>
                    <td className={num}>{money(d.balance)}</td>
                    <td className={num}>{d.rate != null ? pct1(d.rate) : "—"}</td>
                    <td className={num}>{d.years_to_clear != null ? `${d.years_to_clear}y` : "—"}</td>
                    <td className={num}>{d.interest_left != null ? money(d.interest_left) : "—"}</td>
                    <td className="px-4 py-2">{d.status === "assessed" ? d.dearer_than_the_portfolio && <span className="chip text-warn">dearer than the portfolio</span> : <span className="chip text-ink-muted">not assessed</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card className="mb-4 overflow-hidden p-0">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-4 py-2.5">
          <div className="text-sm font-medium text-ink">Net worth, projected at {pct1(c.expected_return)}</div>
          {c.cash_flow.status === "assessed" && <span className="chip text-ink-muted">adds the surplus before tax</span>}
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-sm" data-testid="plan-projection">
            <thead><tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted"><th className={th}>Year</th><th className={`${th} text-right`}>Invested</th><th className={`${th} text-right`}>Owed</th><th className={`${th} text-right`}>Net worth</th></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {c.projection.filter((_: any, i: number) => i % 3 === 0 || i === c.projection.length - 1).map((y: any) => (
                <tr key={y.year}><td className="px-4 py-2 font-mono text-xs text-ink">{y.year}</td><td className={num}>{money(y.invested)}</td><td className={num}>{money(y.owed)}</td><td className={num}>{money(y.net_worth)}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      {r?.healthcare && r.healthcare.status !== "not_assessed" && (
        <Card className="mb-4 overflow-hidden p-0" data-testid="plan-healthcare">
          <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-4 py-2.5">
            <div className="text-sm font-medium text-ink">Healthcare the plan funds</div>
            <HealthcareChips result={r.healthcare} />
          </div>
          <HealthcareTable result={r.healthcare} />
        </Card>
      )}
      <PlanTriggers household={household} />
      <PlanEmployerBenefits household={household} />
      <PlanGuardrails household={household} />
      <PlanSurvivor household={household} />
      <PlanSocialSecurity household={household} />
      <PlanScenarios household={household} />

      {data.education.length > 0 && (
        <Card className="overflow-hidden p-0">
          <div className="border-b border-border-soft px-4 py-2.5 text-sm font-medium text-ink">Education</div>
          <div className="overflow-x-auto">
            <table className="w-full text-sm" data-testid="plan-education">
              <thead><tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted"><th className={th}>For</th><th className={`${th} text-right`}>From</th><th className={`${th} text-right`}>Total cost</th><th className={`${th} text-right`}>Likelihood</th>{data.education.some((e: any) => e.in_529 != null) && <th className={`${th} text-right`}>In 529s</th>}<th className={th}>Basis</th></tr></thead>
              <tbody className="divide-y divide-border-soft">
                {data.education.map((e: any) => (
                  <tr key={e.goal} title={e.cost_source}>
                    <td className="px-4 py-2 text-ink">{e.student ?? e.goal}</td>
                    <td className={num}>{e.start_year ?? "—"}</td>
                    <td className={num}>{e.total_cost != null ? money(e.total_cost) : "not assessed"}</td>
                    <td className={e.likelihood == null ? num : num.replace("text-ink-muted", e.on_track ? "text-ok" : "text-warn")}>{e.likelihood != null ? `${Math.round(e.likelihood * 100)}%` : "—"}</td>
                    {data.education.some((x: any) => x.in_529 != null) && <td className={num}>{money(e.in_529 ?? 0)}</td>}
                    <td className="px-4 py-2">
                      <div className="flex flex-wrap gap-1.5">
                        {e.inflation != null && <span className="chip text-ink-muted">{money(e.total_cost_today)} today · +{pct1(e.inflation)}/yr</span>}
                        {(e.assumed || []).filter((k: string) => RATE_ASSUMED[k]).map((k: string) => <span key={k} className="chip text-warn">{RATE_ASSUMED[k]}</span>)}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </div>
  );
}
