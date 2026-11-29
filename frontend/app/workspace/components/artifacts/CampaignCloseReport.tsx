"use client";

import { money, pct } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

// B-480: the report a campaign was closed on, as it was frozen. Figures, tables and chips only: a reason is the title
// of its chip. A measure with nothing to count reads "not assessed".

const Chip = ({ children, tone = "text-ink-muted", title, testid }: { children: React.ReactNode; tone?: string; title?: string; testid?: string }) => (
  <span className={`chip ${tone}`} title={title} data-testid={testid}>{children}</span>
);

const VERDICT: Record<string, [string, string]> = {
  inside: ["inside budget", "text-ok"], over: ["over budget", "text-crit"], no_budget: ["no budget on file", "text-ink-muted"],
  not_assessed: ["not assessed", "text-warn"],
};

const words = (s: string | null | undefined) => String(s ?? "").replace(/_/g, " ");

function Figure({ label, children, testid }: { label: string; children: React.ReactNode; testid: string }) {
  return (
    <div className="min-w-0" data-testid={testid}>
      <div className="tile-label">{label}</div>
      <div className="font-mono text-xs tabular-nums text-ink">{children}</div>
    </div>
  );
}

const NotAssessed = () => <span className="text-ink-muted">not assessed</span>;

export function CampaignCloseReport({ report }: { report: any }) {
  const rows: any[] = report.rows ?? [];
  const residue = rows.filter((r) => r.residue);
  const executed = rows.filter((r) => r.drift);
  const gains: any[] = report.gains ?? [];
  const { completion, by_assets: assets, drift, residue_totals: left, gain_totals: tax } = report;
  const cash = (n: number | null | undefined) => (n === null || n === undefined ? <NotAssessed /> : money(n, report.currency));
  return (
    <div className="border-t border-border" data-testid="campaign-close">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="tile-label mr-auto">Close report</span>
        <Chip tone="text-ink" title={`closed by ${report.closed_by}`}>frozen {reviewDay(report.closed_on)}</Chip>
        {report.oldest_price && <Chip>oldest price {reviewDay(report.oldest_price)}</Chip>}
        {report.closed_as === "superseded" && <Chip tone="text-warn">superseded</Chip>}
        {report.demonstration && <Chip tone="text-warn">demonstration</Chip>}
        {(report.not_read ?? []).map((n: string) => <Chip key={n} title={n}>SIP money not read</Chip>)}
      </div>
      <div className="grid grid-cols-2 gap-2 border-b border-border-soft px-3 py-2 sm:grid-cols-4">
        <Figure label="Completed, by count" testid="campaign-close-completion">
          {completion.rate_pct == null ? <NotAssessed /> : <>{completion.executed} / {completion.of} · {completion.rate_pct}%</>}
        </Figure>
        <Figure label="Completed, by assets" testid="campaign-close-assets">
          {assets.rate_pct == null ? <NotAssessed /> : <>{money(assets.executed, report.currency)} / {money(assets.of, report.currency)} · {assets.rate_pct}%</>}
        </Figure>
        <Figure label="Within tolerance" testid="campaign-close-drift">
          {drift.measured ? <>{drift.within} / {drift.measured}{drift.max != null && <> · max {pct(drift.max)}</>}</> : <NotAssessed />}
        </Figure>
        <Figure label="Residue" testid="campaign-close-residue-count">{left.count}{left.assets != null && <> · {money(left.assets, report.currency)}</>}</Figure>
      </div>
      <div className="flex flex-wrap gap-1.5 border-b border-border-soft px-3 py-2">
        {assets.unpriced?.map((u: any) => <Chip key={`${u.client}-${u.mandate}`} tone="text-warn" title={u.why} testid="campaign-close-unpriced">{u.client} left out: unpriced</Chip>)}
        {drift.median != null && <Chip>drift {pct(drift.min)} · median {pct(drift.median)} · {pct(drift.max)}</Chip>}
        {drift.not_assessed > 0 && <Chip tone="text-warn">{drift.not_assessed} drift not assessed</Chip>}
        {tax.over > 0 && <Chip tone="text-crit">{tax.over} over budget</Chip>}
        {tax.inside > 0 && <Chip tone="text-ok">{tax.inside} inside budget</Chip>}
        {left.without_task > 0 && <Chip tone="text-warn">{left.without_task} with no task</Chip>}
      </div>
      {executed.length > 0 && (
        <div className="overflow-x-auto border-b border-border-soft">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-left text-ink-muted"><th className="px-3 py-1.5 font-normal">Executed</th><th className="px-3 py-1.5 font-normal">After execution</th><th className="px-3 py-1.5 text-right font-normal">Largest drift</th><th className="px-3 py-1.5 text-right font-normal">Tolerance</th><th className="px-3 py-1.5 text-right font-normal">Largest scheme gap</th><th className="px-3 py-1.5 text-right font-normal">Assets</th></tr>
            </thead>
            <tbody className="divide-y divide-border-soft">
              {executed.map((r) => (
                <tr key={r.mandate_id} data-testid="campaign-close-dispersion">
                  <td className="px-3 py-1.5 align-top"><div className="text-ink">{r.client}</div><div className="text-ink-muted">{r.mandate}</div></td>
                  <td className="px-3 py-1.5 align-top">
                    <span className="flex flex-wrap gap-1">
                      {r.drift.assessed ? (
                        <>
                          <Chip tone={r.drift.within ? "text-ok" : "text-crit"} title={(r.drift.classes ?? []).map((c: any) => `${words(c.asset_class)} ${pct(c.held)} against ${pct(c.target)}`).join(", ")}>{r.drift.within ? "within" : "outside"}</Chip>
                          <Chip>{r.drift.basis === "ips" ? "IPS" : "model"}</Chip>
                          {r.drift.replaced_held > 0 && <Chip tone="text-warn">replaced schemes {pct(r.drift.replaced_held)}</Chip>}
                        </>
                      ) : <Chip tone="text-warn" title={r.drift.why}>not assessed</Chip>}
                      {!r.in_window && <Chip tone="text-warn">after window</Chip>}
                      {r.dropped > 0 && <Chip tone="text-warn">{r.dropped} under minimum</Chip>}
                      {r.simulated && <Chip tone="text-warn">simulated answer</Chip>}
                    </span>
                  </td>
                  <td className="px-3 py-1.5 text-right align-top font-mono tabular-nums">{r.drift.assessed ? pct(r.drift.max_drift) : "—"}</td>
                  <td className="px-3 py-1.5 text-right align-top font-mono tabular-nums text-ink-muted">{r.drift.assessed ? (r.drift.banded ? "IPS bands" : pct(r.drift.band)) : "—"}</td>
                  <td className="px-3 py-1.5 text-right align-top font-mono tabular-nums text-ink-muted">{r.drift.scheme_gap ? `${r.drift.scheme_gap.symbol} ${pct(r.drift.scheme_gap.gap)}` : "—"}</td>
                  <td className="px-3 py-1.5 text-right align-top font-mono tabular-nums">{cash(r.assets)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {gains.length > 0 && (
        <div className="overflow-x-auto border-b border-border-soft">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-left text-ink-muted"><th className="px-3 py-1.5 font-normal">Taxpayer</th><th className="px-3 py-1.5 font-normal">Budget</th><th className="px-3 py-1.5 text-right font-normal">Campaign gain</th><th className="px-3 py-1.5 text-right font-normal">Budget</th><th className="px-3 py-1.5 text-right font-normal">Used this year</th><th className="px-3 py-1.5 text-right font-normal">Left</th><th className="px-3 py-1.5 text-right font-normal">Exemption left</th></tr>
            </thead>
            <tbody className="divide-y divide-border-soft">
              {gains.map((g) => {
                const [label, tone] = VERDICT[g.verdict] ?? [words(g.verdict), "text-ink-muted"];
                return (
                  <tr key={`${g.household_id}-${g.taxpayer}-${g.tax_year}`} data-testid="campaign-close-gain">
                    <td className="px-3 py-1.5 text-ink">{g.taxpayer} <span className="text-ink-muted">{g.tax_year}</span></td>
                    <td className="px-3 py-1.5"><span className="flex flex-wrap gap-1"><Chip tone={tone}>{label}</Chip>{g.not_assessed > 0 && <Chip tone="text-warn">{g.not_assessed} sale(s) not assessed</Chip>}</span></td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums">{cash(g.campaign_gain)}</td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums">{g.budget == null ? "—" : money(g.budget, report.currency)}</td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink-muted">{g.used == null ? "—" : money(g.used, report.currency)}</td>
                    <td className={`px-3 py-1.5 text-right font-mono tabular-nums ${g.left < 0 ? "text-crit" : "text-ink"}`}>{g.left == null ? "—" : money(g.left, report.currency)}</td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink-muted">{g.exemption ? money(g.exemption.left, report.currency) : "—"}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-ink-muted"><th className="px-3 py-1.5 font-normal">Not completed</th><th className="px-3 py-1.5 font-normal">Why</th><th className="px-3 py-1.5 font-normal">Scheduled</th><th className="px-3 py-1.5 text-right font-normal">Assets</th></tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {residue.map((r) => (
              <tr key={r.mandate_id} data-testid="campaign-close-residue">
                <td className="px-3 py-1.5 align-top"><div className="text-ink">{r.client}</div><div className="text-ink-muted">{r.mandate} · {r.adviser}</div></td>
                <td className="px-3 py-1.5 align-top"><Chip tone="text-warn" title={r.reason ?? undefined} testid="campaign-close-reason">{r.state === "executed" ? "executed after window" : String(r.state_label).toLowerCase()}</Chip></td>
                <td className="px-3 py-1.5 align-top">{r.task ? <Chip>task due {reviewDay(r.task.due)}</Chip> : <Chip tone="text-warn">no task</Chip>}</td>
                <td className="px-3 py-1.5 text-right align-top font-mono tabular-nums">{cash(r.assets)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {residue.length === 0 && <div className="px-3 py-1.5"><Chip tone="text-ok">no residue</Chip></div>}
        {report.rows_more > 0 && <div className="px-3 py-1.5"><Chip>+{report.rows_more} more</Chip></div>}
      </div>
    </div>
  );
}
