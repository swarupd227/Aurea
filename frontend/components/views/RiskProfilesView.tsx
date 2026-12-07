"use client";

import { useState } from "react";
import { Card, Empty, ErrorState, SkeletonList } from "@/components/ui";
import { api } from "@/lib/api";
import { money } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import { withRef } from "@/lib/refs";
import { ProfileRefresh, RiskStatusChip, type RiskHousehold, type RiskMandate } from "@/app/workspace/components/artifacts/RiskProfileCard";
import { ViewLink, useViewNav } from "./ViewNav";
import { AllClients, ViewHeader } from "./ViewHeader";

const OPEN = ["more_risk", "less_risk", "none_on_file"];

/** The book's refresh read narrowed to one client, with its counts. */
function oneRefresh(refresh: any, household: string) {
  const profiles = refresh.profiles.filter((p: any) => p.household_id === household);
  const counts = Object.fromEntries(Object.keys(refresh.counts).map((k) => [k, profiles.filter((p: any) => p.state === k).length]));
  return { ...refresh, profiles, counts };
}

/** What the questionnaire cannot see, beside it: figures only, and they change nothing. */
function WealthAgainstNeeds({ household }: { household: string }) {
  const { data } = useApi<any>(`/api/risk-profiles/households/${household}`, [household]);
  const w = data?.household_id === household ? data.wealth : null;
  if (!w) return null;
  const need = data.return_need;
  const gap = data.people_compared?.gap;
  const people: any[] = (data.people_compared?.people ?? []).filter((p: any) => p.assessment);
  const rate = (v: number | null | undefined) => (v == null ? "—" : `${(v * 100).toFixed(1)}%`);
  return (
    <div className="mt-2 flex flex-wrap gap-1.5" data-testid="risk-wealth">
      {need && (need.status === "assessed"
        ? <>
            <span className="chip tabular-nums text-ink" data-testid="risk-return-need" title={need.basis}>
              needs ask for {need.already_covered ? "no growth" : need.beyond_reach ? "over 40%" : rate(need.required_return)} a year
            </span>
            {need.expected && <span className="chip tabular-nums text-ink-muted">expected {rate(need.expected.compound)}</span>}
            {need.margin != null && <span className={`chip tabular-nums ${need.margin >= 0 ? "text-ok" : "text-warn"}`}>margin {rate(need.margin)}</span>}
            <span className="chip text-ink-muted">{need.tiers === "on_file" ? "needs goals" : "goals not tiered · all counted"}</span>
            {(need.assumed ?? []).map((a: string) => <span key={a} className="chip text-warn">assumed · {a}</span>)}
          </>
        : <span className="chip text-warn" data-testid="risk-return-need" title={need.reason}>return need not assessed</span>)}
      {people.length > 0 && people.map((p: any) => (
        <span key={p.person_id} className="chip text-ink-muted" data-testid="risk-person">
          {p.person} · tolerance {p.assessment.tolerance} · capacity {p.assessment.capacity} · {p.assessment.indicated}
        </span>
      ))}
      {gap && <span className={`chip ${gap.indicated ? "text-warn" : "text-ok"}`} data-testid="risk-people-gap">
        {gap.indicated ? `${gap.indicated} step${gap.indicated > 1 ? "s" : ""} apart${gap.takes_less_risk ? ` · ${gap.takes_less_risk} takes less` : ""}` : "same profile"}
      </span>}
      <span className="chip text-ink-muted">can draw on {money(w.liquid)}</span>
      <span className="chip text-ink-muted">{w.basis === "assets_only" ? "no debt on file" : `owes ${money(w.owed)}`}</span>
      {w.status === "assessed"
        ? <><span className="chip text-ink-muted">spends {money(w.annual_spending)} a year</span><span className="chip text-ink">covers {w.years_covered} years</span></>
        : <span className="chip text-warn">spending not on file</span>}
    </div>
  );
}

/** What each client's questionnaire indicates, beside what is on file, or one client's when opened on
 * it. In the work pane, a decision is the conversation's tool behind its Confirm card; on a page the
 * controls act directly. */
export function RiskProfilesView({ household = null }: { household?: string | null }) {
  const nav = useViewNav();
  const { data, loading, error, refetch } = useApi<any>("/api/risk-profiles");
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [deciding, setDeciding] = useState<{ id: string; mandate: string; decision: "adopt" | "keep"; reason: string } | null>(null);

  if (error) return <div className="view-container"><Card><ErrorState what="risk profiles" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={4} /></div>;
  const s = data.summary;
  const canDecide: boolean = data.can_decide;
  const homes: RiskHousehold[] = household ? data.households.filter((h: RiskHousehold) => h.household_id === household) : data.households;
  const one = household ? homes[0] ?? null : null;
  const rows = homes.flatMap((h) => (h.mandates.length ? h.mandates.map((m) => ({ h, m })) : [{ h, m: null as RiskMandate | null }]));

  async function decide() {
    if (!deciding) return;
    if (nav.say) {
      const said = deciding.decision === "adopt"
        ? `Adopt the questionnaire result for ${deciding.mandate}.`
        : `Keep what is on file for ${deciding.mandate}. Reason: ${deciding.reason.trim()}`;
      nav.say(withRef(said, "mandate", deciding.id));
      setDeciding(null);
      return;
    }
    setBusy(true);
    setMsg(null);
    try {
      const r = await api<any>(`/api/risk-profiles/mandates/${deciding.id}/decide`, {
        method: "POST", body: { decision: deciding.decision, reason: deciding.reason || null },
      });
      setMsg(`${r.mandate}: ${r.risk_profile} · ${r.capacity_for_loss}`);
      setDeciding(null);
      await refetch();
    } catch (e: any) {
      setMsg(e?.message ?? "That did not work.");
    } finally {
      setBusy(false);
    }
  }

  const ready = deciding && (deciding.decision === "adopt" || deciding.reason.trim().length >= 3);

  return (
    <div className="view-container">
      <ViewHeader title={one ? `Risk profiles · ${one.household}` : "Risk profiles"} actions={one ? <AllClients href="/studio/risk-profiles" /> : undefined} />
      {msg && <div className="mb-4 font-mono text-xs text-ink-muted" role="status" data-testid="risk-profile-status">{msg}</div>}

      {!household && (
        <div className="mb-4 grid grid-cols-2 gap-3 cq-md:grid-cols-4" data-testid="risk-profile-summary">
          {[
            ["More risk than answers", s.more_risk, s.more_risk ? "text-crit" : "text-ink-muted"],
            ["Less risk than answers", s.less_risk, s.less_risk ? "text-warn" : "text-ink-muted"],
            ["Aligned", s.aligned + s.kept, "text-ok"],
            ["Not taken", s.not_taken + s.not_scored, s.not_taken + s.not_scored ? "text-warn" : "text-ink-muted"],
          ].map(([label, v, tone]: any) => (
            <Card key={label}>
              <div className="tile-label">{label}</div>
              <div className={`font-mono text-2xl tabular-nums ${tone}`}>{v}</div>
            </Card>
          ))}
        </div>
      )}

      <Card className="mb-4">
        <div className="flex flex-wrap gap-1.5" data-testid="risk-profile-basis">
          <span className="chip text-ink-muted">indicated: lower of tolerance and capacity</span>
          <span className="chip text-ink-muted">equity ceiling: low 40% · medium 70% · high 100%</span>
          {!household && s.tension > 0 && <span className="chip text-warn">{s.tension} with tolerance and capacity apart</span>}
          {!household && s.model_above > 0 && <span className="chip text-crit">{s.model_above} on a model above their profile</span>}
        </div>
        {household && <WealthAgainstNeeds household={household} />}
      </Card>

      {data.refresh?.applies && (
        <Card className="mb-4 overflow-hidden p-0">
          <ProfileRefresh refresh={household ? oneRefresh(data.refresh, household) : data.refresh} />
        </Card>
      )}

      {rows.length === 0 ? <Empty>No households.</Empty> : (
        <Card className="overflow-hidden p-0">
          <div className="overflow-x-auto">
            <table className="w-full text-sm" data-testid="risk-profile-rows">
              <thead>
                <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
                  <th className="px-4 py-2 font-medium">Mandate</th>
                  <th className="px-4 py-2 font-medium">Tolerance</th>
                  <th className="px-4 py-2 font-medium">Capacity</th>
                  <th className="px-4 py-2 font-medium">Indicated</th>
                  <th className="px-4 py-2 font-medium">On file</th>
                  <th className="px-4 py-2 font-medium">Status</th>
                  <th className="px-4 py-2 text-right font-medium">Decide</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border-soft">
                {rows.map(({ h, m }) => {
                  const a = m?.assessment ?? h.assessment;
                  const status = m?.status ?? h.status;
                  const taken = a?.status === "scored";
                  const mine = !!m && deciding?.id === m.mandate_id;
                  return (
                    <tr key={m?.mandate_id ?? h.household_id}>
                      <td className="px-4 py-2">
                        <div className="text-ink">{m?.mandate ?? h.household}</div>
                        {m && <ViewLink href={`/studio/clients/${h.household_id}`} className="text-xs text-ink-muted hover:underline" data-testid="risk-client">{h.household}</ViewLink>}
                        {m?.assessment && <span className="chip ml-1.5 text-ink-muted" data-testid="risk-asked-alone">asked for {m.owner}</span>}
                        {m?.model_fit === "above_profile" && <span className="chip ml-1.5 text-crit" data-testid="risk-model-above">{m.model} above profile</span>}
                      </td>
                      <td className="px-4 py-2 font-mono text-xs text-ink-muted">{a?.tolerance ?? "—"}</td>
                      <td className="px-4 py-2 font-mono text-xs text-ink-muted">{a?.capacity ?? "—"}</td>
                      <td className="px-4 py-2 font-mono text-xs text-ink" title={a?.drivers.join(" · ").replace(/_/g, " ") || undefined}>{a?.indicated ?? "—"}</td>
                      <td className="px-4 py-2 font-mono text-xs text-ink-muted">{m ? `${m.risk_profile ?? "—"} · ${m.capacity_for_loss ?? "—"}` : "—"}</td>
                      <td className="px-4 py-2" title={m?.decision?.reason || undefined}><RiskStatusChip status={status} /></td>
                      <td className="px-4 py-2 text-right">
                        {!taken && <ViewLink className="btn-outline text-xs" href={`/canvas/questionnaire?household_id=${h.household_id}${m?.owner_id ? `&subject_id=${m.owner_id}` : ""}`}>Questionnaire</ViewLink>}
                        {taken && m && OPEN.includes(status) && !mine && (
                          <div className="flex justify-end gap-1.5">
                            <button className="btn-outline text-xs" data-testid="risk-adopt" disabled={!canDecide || busy}
                              title={!canDecide ? "Only an adviser decides" : undefined}
                              onClick={() => setDeciding({ id: m.mandate_id, mandate: m.mandate, decision: "adopt", reason: "" })}>Adopt</button>
                            <button className="btn-outline text-xs" data-testid="risk-keep" disabled={!canDecide || busy}
                              title={!canDecide ? "Only an adviser decides" : undefined}
                              onClick={() => setDeciding({ id: m.mandate_id, mandate: m.mandate, decision: "keep", reason: "" })}>Keep</button>
                          </div>
                        )}
                        {mine && deciding && (
                          <div className="flex flex-wrap items-center justify-end gap-1.5" data-testid="risk-confirm">
                            {deciding.decision === "adopt"
                              ? <span className="chip text-ink">{a?.indicated} · {a?.capacity}</span>
                              : <input className="input text-xs" aria-label="Reason" placeholder="Reason" value={deciding.reason}
                                  onChange={(e) => setDeciding({ ...deciding, reason: e.target.value })} />}
                            <button className="btn-primary text-xs" data-testid="risk-confirm-yes" disabled={busy || !ready} onClick={decide}>
                              {nav.say ? "Ask Astra" : "Confirm"}
                            </button>
                            <button className="btn-outline text-xs" disabled={busy} onClick={() => setDeciding(null)}>Not now</button>
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </div>
  );
}
