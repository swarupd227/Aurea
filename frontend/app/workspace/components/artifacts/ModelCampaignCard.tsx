"use client";

import { pct } from "@/lib/format";
import { money } from "@/lib/format";
import { CampaignCloseReport } from "./CampaignCloseReport";
import { CampaignImpactCard } from "./CampaignImpactCard";
import { reviewDay } from "./ReviewsCard";

// B-437: a model version put to its followers as a consented campaign. Figures, tables and chips only: a reason is the
// title of its chip. A measure with nothing to count reads "not assessed".

const Chip = ({ children, tone = "text-ink-muted", title, testid }: { children: React.ReactNode; tone?: string; title?: string; testid?: string }) => (
  <span className={`chip ${tone}`} title={title} data-testid={testid}>{children}</span>
);

const STATUS_TONE: Record<string, string> = { open: "text-ok", ended: "text-warn", superseded: "text-ink-muted", closed: "text-ink" };
const STATE_TONE: Record<string, string> = {
  executed: "text-ok", consent_awaited: "text-warn", proposed: "text-warn", approved: "text-warn", skipped: "text-warn",
  not_proposed: "text-warn", needs_new_ips: "text-warn", expired: "text-crit", declined: "text-crit", dismissed: "text-ink-muted",
  withdrawn: "text-ink-muted", no_change: "text-ink-muted", under_minimum: "text-warn",
};
const STATE_LABEL: Record<string, string> = {
  consent_awaited: "consent awaited", proposed: "proposed", approved: "approved, not booked", skipped: "not proposed",
  not_proposed: "joined later", needs_new_ips: "needs a new IPS", declined: "declined", dismissed: "dismissed",
  withdrawn: "withdrawn", executed: "executed", no_change: "nothing to change", expired: "consent expired",
  under_minimum: "under minimum",
};

const words = (s: string | null | undefined) => String(s ?? "").replace(/_/g, " ");

function Rate({ label, m, testid }: { label: string; m: any; testid: string }) {
  return (
    <div className="min-w-0" data-testid={testid}>
      <div className="tile-label">{label}</div>
      <div className="font-mono text-xs tabular-nums text-ink">
        {m?.rate_pct == null ? <span className="text-ink-muted">not assessed</span> : <>{m.executed} / {m.of} · {m.rate_pct}%</>}
      </div>
    </div>
  );
}

function Counts({ counts }: { counts: Record<string, number> }) {
  return (
    <span className="flex flex-wrap gap-1.5">
      {Object.entries(counts ?? {}).map(([state, n]) => <Chip key={state} tone={STATE_TONE[state]}>{STATE_LABEL[state] ?? words(state)} {n}</Chip>)}
    </span>
  );
}

function Head({ c }: { c: any }) {
  return (
    <>
      <Chip tone={STATUS_TONE[c.status]} testid="model-campaign-status">{c.status}</Chip>
      <Chip tone="text-ink" title={`opened ${reviewDay(c.opened_on)} by ${c.opened_by}`}>window ends {reviewDay(c.window_ends)}{c.status === "open" ? ` · ${c.days_left} d` : ""}</Chip>
      {c.consent_expires_on && <Chip testid="model-campaign-consent-expiry">consent by {reviewDay(c.consent_expires_on)}</Chip>}
      {c.chase_days?.length > 0 && <Chip>chase day {c.chase_days.join(", ")}</Chip>}
      {c.minimum_trade && <Chip testid="model-campaign-minimum">minimum {money(c.minimum_trade, c.currency)}</Chip>}
      {c.closed_on && <Chip tone="text-ink">report {reviewDay(c.closed_on)}</Chip>}
      {c.demonstration && <Chip tone="text-warn">demonstration</Chip>}
      {c.scope === "yours" && <Chip>your households</Chip>}
    </>
  );
}

function CampaignList({ result, onSelect, onPreview }: { result: any; onSelect?: (id: string) => void; onPreview?: (model: string) => void }) {
  const rows: any[] = result.campaigns ?? [];
  const without: any[] = result.without ?? [];
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="model-campaign-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">Model-change campaigns</span>
        <Chip>{rows.length} campaigns</Chip>
        <Chip title={result.note}>no exchange rail</Chip>
      </div>
      <div className="divide-y divide-border-soft">
        {rows.length === 0 && <div className="px-3 py-2"><Chip>none on record</Chip></div>}
        {rows.map((c) => {
          const body = (
            <>
              <div className="flex w-full flex-wrap items-center gap-1.5">
                <span className="mr-auto min-w-0 truncate text-xs font-medium text-ink">{c.model} <span className="font-mono">{c.label}</span></span>
                <Head c={c} />
              </div>
              <div className="grid w-full grid-cols-2 gap-2">
                <Rate label="Executed in window" m={c.completion} testid="model-campaign-completion" />
                <Rate label="Consented and executed" m={c.consent} testid="model-campaign-consent" />
              </div>
              <Counts counts={c.counts} />
            </>
          );
          return onSelect ? (
            <button key={c.campaign_id} type="button" className="flex w-full flex-col items-start gap-1.5 px-3 py-2 text-left hover:bg-border-soft" data-testid="model-campaign-row" onClick={() => onSelect(c.campaign_id)}>{body}</button>
          ) : (
            <div key={c.campaign_id} className="flex flex-col items-start gap-1.5 px-3 py-2" data-testid="model-campaign-row">{body}</div>
          );
        })}
      </div>
      {without.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="model-campaign-without">
          <span className="tile-label mr-auto">Versions with no campaign</span>
          {without.map((w) => (onPreview ? (
            <button key={w.model_id} type="button" className="chip text-ink hover:bg-border-soft focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent" title={`approved ${reviewDay(w.approved_on)}`} data-testid="campaign-impact-open" onClick={() => onPreview(w.model_id)}>{w.model} {w.label} · {w.followers} follow · preview</button>
          ) : <Chip key={w.model_id} title={`approved ${reviewDay(w.approved_on)}`}>{w.model} {w.label} · {w.followers} follow</Chip>))}
        </div>
      )}
    </div>
  );
}

function CampaignDetail({ result }: { result: any }) {
  const rows: any[] = result.rows ?? [];
  const changes: any[] = result.class_changes ?? [];
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="model-campaign-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto min-w-0 truncate text-sm font-medium text-ink" title={result.reason}>{result.model} <span className="font-mono">{result.label}</span></span>
        <Head c={result} />
      </div>
      <div className="grid grid-cols-2 gap-2 border-b border-border-soft px-3 py-2 sm:grid-cols-4">
        <Rate label="Executed in window" m={result.completion} testid="model-campaign-completion" />
        <Rate label="Consented and executed" m={result.consent} testid="model-campaign-consent" />
        <div><div className="tile-label">Not finished</div><div className={`font-mono text-xs tabular-nums ${result.unfinished ? "text-warn" : "text-ink"}`}>{result.unfinished}</div></div>
        <div><div className="tile-label">Adviser tasks</div><div className="font-mono text-xs tabular-nums text-ink">{result.tasks}</div></div>
      </div>
      <div className="flex flex-wrap gap-1.5 border-b border-border-soft px-3 py-2">
        <Counts counts={result.counts} />
        {changes.map((c) => <Chip key={c.asset_class} tone="text-ink">{words(c.asset_class)} {pct(c.from)} → {pct(c.to)}</Chip>)}
        {changes.length === 0 && <Chip>class weights unchanged</Chip>}
        {result.needs_new_ips > 0 && <Chip tone="text-warn" testid="model-campaign-needs-ips">{result.needs_new_ips} need a new IPS</Chip>}
        {result.executed_late > 0 && <Chip tone="text-warn">{result.executed_late} executed after the window</Chip>}
        <Chip title={result.note}>no exchange rail</Chip>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-ink-muted"><th className="px-3 py-1.5 font-normal">Client</th><th className="px-3 py-1.5 font-normal">Where it stands</th><th className="px-3 py-1.5 font-normal">Since</th><th className="px-3 py-1.5 font-normal">Adviser</th></tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {rows.map((m) => (
              <tr key={m.mandate_id} data-testid="model-campaign-member">
                <td className="px-3 py-1.5 align-top"><div className="text-ink">{m.client}</div><div className="text-ink-muted">{m.mandate}</div></td>
                <td className="px-3 py-1.5 align-top">
                  <span className="flex flex-wrap gap-1">
                    <Chip tone={STATE_TONE[m.state]} title={m.note ?? undefined} testid="model-campaign-state">{STATE_LABEL[m.state] ?? words(m.state)}</Chip>
                    {m.state === "executed" && <Chip tone={m.in_window ? "text-ok" : "text-warn"}>{reviewDay(m.executed_on)}{m.in_window ? "" : " · after window"}</Chip>}
                    {m.orders > 0 && <Chip>{m.orders} orders</Chip>}
                    {m.settlement_breaks > 0 && <Chip tone="text-crit" title={m.note ?? undefined} testid="model-campaign-break">{m.settlement_breaks} settlement break{m.settlement_breaks === 1 ? "" : "s"}</Chip>}
                    {!m.needs_consent && <Chip>no consent needed</Chip>}
                    {m.simulated && <Chip tone="text-warn">simulated answer</Chip>}
                    {m.wants_changes && <Chip tone="text-warn" title={m.note ?? undefined}>wants changes</Chip>}
                    {(m.needs_new_ips ?? []).map((r: any) => <Chip key={r.asset_class} tone="text-warn" testid="model-campaign-needs-ips">new IPS: {words(r.asset_class)} {pct(r.ips)} → {pct(r.version)}</Chip>)}
                    {m.task_id && <Chip>task raised</Chip>}
                    {!m.follows && <Chip>moved off the model</Chip>}
                  </span>
                </td>
                <td className="px-3 py-1.5 align-top font-mono tabular-nums text-ink-muted">{m.days == null ? "—" : `${m.days} d`}</td>
                <td className="px-3 py-1.5 align-top text-ink-muted">{m.adviser}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {result.rows_more > 0 && <div className="px-3 py-1.5"><Chip>+{result.rows_more} more</Chip></div>}
        {rows.length === 0 && <div className="px-3 py-1.5"><Chip>no member in view</Chip></div>}
      </div>
      {result.close && <CampaignCloseReport report={result.close} />}
    </div>
  );
}

export function ModelCampaignCard({ result, onSelect, onPreview }: { result: any; onSelect?: (id: string) => void; onPreview?: (model: string) => void }) {
  if (result.kind === "impact") return <CampaignImpactCard result={result} />;
  return result.kind === "campaigns" ? <CampaignList result={result} onSelect={onSelect} onPreview={onPreview} /> : <CampaignDetail result={result} />;
}
