/** Survivor readiness (aurea_core/survivor.py, B-584): for each of a couple dying first, the survivor's income stream by
 * stream, the plan's likelihood without and with the life cover on file, and the deceased's accounts and will. Tables and
 * chips; it decides nothing. */
import { money } from "@/lib/format";

const amt = (v: number | null | undefined) => (v == null ? "—" : money(v));
const pct = (v: number | null | undefined) => (v == null ? "—" : `${Math.round(v * 100)}%`);
const said = (k: string) => k.replace(/_/g, " ");

function Head({ children, right = false }: { children?: React.ReactNode; right?: boolean }) {
  return <th className={`px-3 py-1.5 font-mono text-[11px] font-normal uppercase tracking-wider text-ink-muted ${right ? "text-right" : "text-left"}`}>{children}</th>;
}

function Scenario({ sc }: { sc: any }) {
  const p = sc.plan;
  const ss = sc.social_security;
  return (
    <div className="border-b border-border-soft last:border-b-0" data-testid="survivor-scenario">
      <div className="flex flex-wrap items-center gap-1.5 px-3 pt-2.5 pb-1.5">
        <span className="text-sm font-medium text-ink">If {sc.dies} dies first</span>
        <span className="chip tabular-nums text-ink-muted">{sc.survivor}, {sc.survivor_age}</span>
        {p.after == null
          ? <span className="chip text-warn" data-testid="survivor-plan-not-assessed">plan for the survivor not assessed</span>
          : <span className="chip tabular-nums text-ink">plan likelihood {pct(p.before)} → {pct(p.after)}</span>}
        {p.after_with_cover != null
          ? <span className="chip tabular-nums text-ok">{pct(p.after_with_cover)} with {amt(sc.life_cover_paid)} life cover</span>
          : <span className="chip text-warn">no life cover on file</span>}
        {ss.status === "assessed" && <span className="chip tabular-nums text-ink-muted">survivor benefit {amt(ss.survivor_benefit)}</span>}
        {ss.status === "not_assessed" && <span className="chip text-warn" title={ss.reason}>survivor benefit not assessed</span>}
        <span className={`chip ${sc.will.on_file ? "text-ink-muted" : "text-warn"}`}>{sc.will.on_file ? `will ${sc.will.signed_on}` : "no will on file"}</span>
      </div>
      {sc.income.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-sm" data-testid="survivor-income">
            <thead><tr><Head>Income</Head><Head right>Before</Head><Head right>After</Head><Head>What happens</Head></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {sc.income.map((r: any, i: number) => (
                <tr key={i}>
                  <td className="px-3 py-1.5 text-ink">{r.name}<span className="ml-1 text-xs text-ink-muted">{r.person}</span></td>
                  <td className="whitespace-nowrap px-3 py-1.5 text-right font-mono text-xs tabular-nums text-ink-muted">{amt(r.before)}</td>
                  <td className="whitespace-nowrap px-3 py-1.5 text-right font-mono text-xs tabular-nums text-ink">{r.after == null ? "—" : amt(r.after)}</td>
                  <td className="px-3 py-1.5">
                    <span className={`chip ${r.status === "not_assessed" ? "text-warn" : r.status.startsWith("stops") ? "text-warn" : "text-ink-muted"}`} title={r.why}>{said(r.status)}</span>
                    {r.joint_option_would_keep != null && <span className="chip ml-1 tabular-nums text-ink-muted">joint option keeps {amt(r.joint_option_would_keep)}</span>}
                  </td>
                </tr>
              ))}
              <tr>
                <td className="px-3 py-1.5 text-ink">Total a year</td>
                <td className="whitespace-nowrap px-3 py-1.5 text-right font-mono text-xs tabular-nums text-ink-muted">{amt(sc.income_before)}</td>
                <td className="whitespace-nowrap px-3 py-1.5 text-right font-mono text-xs tabular-nums text-ink">{amt(sc.income_after)}</td>
                <td className="px-3 py-1.5">{sc.income_not_assessed > 0 && <span className="chip text-warn">{sc.income_not_assessed} not assessed</span>}</td>
              </tr>
            </tbody>
          </table>
        </div>
      )}
      {sc.accounts.length > 0 && (
        <div className="flex flex-wrap gap-1.5 px-3 py-2" data-testid="survivor-accounts">
          {sc.accounts.map((a: any) => (
            <span key={a.account} className={`chip ${a.beneficiaries.length ? "text-ink-muted" : "text-warn"}`} title={a.passes}>
              {a.account} · {a.beneficiaries.length ? a.beneficiaries.join(", ") : "through the estate"}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

export function SurvivorScenarios({ result }: { result: any }) {
  return <div>{(result.scenarios ?? []).map((sc: any) => <Scenario key={sc.dies_id} sc={sc} />)}</div>;
}

export function SurvivorCard({ result }: { result: any }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="survivor-card">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">If either dies first · {result.household}</div>
        <span className="chip text-ink-muted">today&rsquo;s money</span>
        <span className="chip text-ink-muted">estimate</span>
        {result.status !== "assessed" && <span className="chip text-warn">not assessed</span>}
      </div>
      {result.status !== "assessed" && result.reason && (
        <div className="px-3 py-2"><span className="chip min-w-0 max-w-full text-warn" title={result.reason} data-testid="survivor-reason"><span className="truncate">{result.reason}</span></span></div>
      )}
      {result.status === "assessed" && <SurvivorScenarios result={result} />}
      {(result.not_modelled ?? []).length > 0 && (
        <div className="flex flex-wrap gap-1 border-t border-border-soft px-3 py-2">
          {result.not_modelled.map((k: string) => <span key={k} className="chip text-ink-muted">{said(k)} not modelled</span>)}
        </div>
      )}
    </div>
  );
}
