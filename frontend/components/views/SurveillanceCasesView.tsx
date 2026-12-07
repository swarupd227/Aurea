"use client";

import { who } from "@/lib/format";
import { Card, Empty, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { reviewDay } from "@/app/workspace/components/artifacts/ReviewsCard";
import { ViewHeader } from "./ViewHeader";

const th = "px-4 py-2 font-medium";
const head = "text-left text-[10px] uppercase tracking-wide text-ink-muted";
const words = (s?: string | null) => (s ? s.replace(/_/g, " ") : "not recorded");
const pct = (v: number | null | undefined) => (v == null ? "Not assessed" : `${v}%`);

/** Surveillance cases and the scenario book. Recorded through the conversation, behind its Confirm cards. */
export function SurveillanceCasesView() {
  const { data, loading, error, refetch } = useApi<any>("/api/surveillance-cases", []);
  if (error) return <div className="view-container"><Card><ErrorState what="surveillance cases" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={4} /></div>;
  const q = data.quality;
  const tiles: [string, string | number][] = [
    ...(data.alerts ? [["Alerts substantiated", pct(data.alerts.substantiation_pct)] as [string, string]] : []),
    ...(data.flags ? [["Flags substantiated", pct(data.flags.substantiation_pct)] as [string, string]] : []),
    ["Outcome not recorded", (data.alerts?.not_recorded ?? 0) + (data.flags?.not_recorded ?? 0)],
    ["Checks waiting", q.waiting],
    ["Checks overturned", q.checked ? `${q.overturned} of ${q.checked}` : "None checked"],
  ];
  return (
    <div className="view-container">
      <ViewHeader title="Surveillance cases" meta={<span className="chip text-ink-muted">1 in {q.one_in} checked</span>} />
      <div className="mb-4 grid grid-cols-2 gap-3 cq-sm:grid-cols-3 cq-lg:grid-cols-5" data-testid="surveillance-cases-summary">
        {tiles.map(([label, n]) => (
          <Card key={label}><div className="tile-label">{label}</div>
            <div className={`font-mono text-xl tabular-nums ${n === "Not assessed" || n === "None checked" || ((label === "Outcome not recorded" || label === "Checks waiting") && Number(n) > 0) ? "text-warn" : "text-ink"}`}>{n}</div></Card>
        ))}
      </div>
      <Card className="mb-4 overflow-hidden p-0">
        <div className="border-b border-border-soft px-4 py-2 text-sm font-medium text-ink">By scenario</div>
        {data.by_scenario.length === 0 ? <div className="px-4 py-3"><Empty>No cases.</Empty></div> : (
          <div className="overflow-x-auto"><table className="w-full text-sm" data-testid="surveillance-by-scenario">
            <thead><tr className={head}><th className={th}>Scenario</th><th className={th}>Kind</th><th className={th}>Cases</th><th className={th}>Open</th><th className={th}>Recorded</th><th className={th}>Substantiated</th><th className={th}>Rate</th></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {data.by_scenario.map((s: any) => (
                <tr key={`${s.kind}:${s.scenario}`}>
                  <td className="px-4 py-2 text-ink">{s.label}</td>
                  <td className="px-4 py-2 text-xs text-ink-muted">{s.kind}</td>
                  <td className="px-4 py-2 font-mono text-xs">{s.cases}</td>
                  <td className="px-4 py-2 font-mono text-xs">{s.open}</td>
                  <td className="px-4 py-2 font-mono text-xs">{s.with_outcome} of {s.decided}</td>
                  <td className="px-4 py-2 font-mono text-xs">{s.substantiated}</td>
                  <td className="px-4 py-2 font-mono text-xs">{pct(s.substantiation_pct)}</td>
                </tr>
              ))}
            </tbody>
          </table></div>
        )}
      </Card>
      <Card className="mb-4 overflow-hidden p-0">
        <div className="border-b border-border-soft px-4 py-2 text-sm font-medium text-ink">Cases</div>
        {data.cases.length === 0 ? <div className="px-4 py-3"><Empty>No cases.</Empty></div> : (
          <div className="overflow-x-auto"><table className="w-full text-sm" data-testid="surveillance-cases-table">
            <thead><tr className={head}><th className={th}>Case</th><th className={th}>Raised</th><th className={th}>Status</th><th className={th}>Outcome</th><th className={th}>Check</th></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {data.cases.map((c: any) => (
                <tr key={`${c.kind}:${c.ref}`} title={c.finding || undefined}>
                  <td className="px-4 py-2"><div className="text-ink">{c.household ?? c.label}</div><div className="text-xs text-ink-muted">{c.household ? c.label : `${c.severity ?? ""} ${c.kind}`}</div></td>
                  <td className="px-4 py-2 font-mono text-xs text-ink-muted">{c.raised_on ? reviewDay(c.raised_on) : "—"}</td>
                  <td className="px-4 py-2"><span className={`chip ${c.status === "open" ? "text-warn" : "text-ink-muted"}`}>{c.status}</span></td>
                  <td className="px-4 py-2"><span className={`chip ${c.outcome === "substantiated" ? "text-crit" : !c.outcome && c.status !== "open" ? "text-warn" : "text-ink-muted"}`}>{c.status === "open" && !c.outcome ? "—" : words(c.outcome)}</span></td>
                  <td className="px-4 py-2">
                    {c.check ? <span className="chip text-ok">{c.check}</span>
                      : c.sampled ? <span className="chip text-warn">due</span>
                      : c.overturned_before && !c.outcome ? <span className="chip text-crit">overturned</span> : <span className="text-xs text-ink-muted">—</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table></div>
        )}
      </Card>
      <Card className="overflow-hidden p-0">
        <div className="border-b border-border-soft px-4 py-2 text-sm font-medium text-ink">Scenario values</div>
        <div className="overflow-x-auto"><table className="w-full text-sm" data-testid="surveillance-scenarios">
          <thead><tr className={head}><th className={th}>Scenario</th><th className={th}>Values</th><th className={th}>In force</th><th className={th}>Waiting</th></tr></thead>
          <tbody className="divide-y divide-border-soft">
            {data.book.scenarios.map((s: any) => (
              <tr key={s.key}>
                <td className="px-4 py-2 text-ink">{s.label}</td>
                <td className="px-4 py-2"><div className="flex flex-wrap gap-1">{s.values.map((v: any) => <span key={v.key} className="chip font-mono text-[11px]" title={v.label}>{words(v.key)} {v.value}</span>)}</div></td>
                <td className="px-4 py-2 text-xs text-ink-muted">{s.version ? `v${s.version} · ${who(s.approved_by)} · ${reviewDay(s.approved_on)}` : s.basis}</td>
                <td className="px-4 py-2">{s.waiting ? <span className="chip text-warn">{Object.entries(s.waiting.changed).map(([k, v]: any) => `${words(k)} ${v[0]} → ${v[1]}`).join(", ")} · {who(s.waiting.proposed_by)}</span> : <span className="text-xs text-ink-muted">—</span>}</td>
              </tr>
            ))}
          </tbody>
        </table></div>
      </Card>
    </div>
  );
}
