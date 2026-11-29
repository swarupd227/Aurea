"use client";

import { money, pct } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

// B-480: what a model-change campaign would do today, before it is opened. Nothing was written to make it. Figures,
// tables and chips only: a reason is the title of its chip. A value with no real price behind it reads "not assessed".

const Chip = ({ children, tone = "text-ink-muted", title, testid }: { children: React.ReactNode; tone?: string; title?: string; testid?: string }) => (
  <span className={`chip ${tone}`} title={title} data-testid={testid}>{children}</span>
);

const OUTCOME: Record<string, [string, string]> = {
  trades: ["would trade", "text-ok"], nothing: ["needs nothing", "text-ink-muted"], under_minimum: ["under minimum", "text-warn"],
  blocked: ["no order", "text-warn"], skipped: ["not proposed", "text-warn"], kept: ["already proposed", "text-ink-muted"],
};

const words = (s: string | null | undefined) => String(s ?? "").replace(/_/g, " ");

function Figure({ label, children, testid }: { label: string; children: React.ReactNode; testid?: string }) {
  return (
    <div className="min-w-0" data-testid={testid}>
      <div className="tile-label">{label}</div>
      <div className="font-mono text-xs tabular-nums text-ink">{children}</div>
    </div>
  );
}

export function CampaignImpactCard({ result }: { result: any }) {
  const rows: any[] = result.rows ?? [];
  const c = result.counts ?? {};
  const t = result.trades ?? {};
  const load = result.exit_load ?? {};
  const say = (n: number | null | undefined) => (n === null || n === undefined ? <span className="text-ink-muted">not assessed</span> : money(n, result.currency));
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="campaign-impact-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto min-w-0 truncate text-sm font-medium text-ink">{result.model} <span className="font-mono">{result.label}</span></span>
        <Chip tone="text-ink" testid="campaign-impact-preview">preview · {reviewDay(result.as_of)}</Chip>
        <Chip testid="campaign-impact-minimum">{result.minimum_trade ? `minimum ${money(result.minimum_trade, result.currency)}` : "no minimum trade"}</Chip>
        {result.scope === "yours" && <Chip>your households</Chip>}
        {result.paused && <Chip tone="text-crit" title={result.paused}>rebalancer paused</Chip>}
        {(result.not_read ?? []).map((n: string, i: number) => <Chip key={n} title={n}>{i === 0 ? "SIP money not read" : "agent holds not read"}</Chip>)}
      </div>
      <div className="grid grid-cols-2 gap-2 border-b border-border-soft px-3 py-2 sm:grid-cols-4" data-testid="campaign-impact-counts">
        <Figure label="In scope">{c.in_scope}</Figure>
        <Figure label="Would trade">{c.trades}</Figure>
        <Figure label="Need nothing">{c.nothing}</Figure>
        <Figure label="Not trading otherwise">{(c.under_minimum ?? 0) + (c.blocked ?? 0) + (c.skipped ?? 0) + (c.kept ?? 0)}</Figure>
        <Figure label="Sales">{say(t.sell_value)}</Figure>
        <Figure label="Purchases">{say(t.buy_value)}</Figure>
        <Figure label="Realised gain">{say(t.realised_gain)}</Figure>
        <Figure label="Exit load">{say(load.amount)}</Figure>
        <Figure label="Assets in scope">{say(result.assets?.in_scope)}</Figure>
        <Figure label="Assets trading">{say(result.assets?.trading)}</Figure>
        <Figure label="Left out under minimum">{t.dropped ? `${t.dropped} · ${money(t.dropped_value, result.currency)}` : "0"}</Figure>
        <Figure label="Held for exit load">{load.held_value ? money(load.held_value, result.currency) : "0"}</Figure>
      </div>
      <div className="flex flex-wrap gap-1.5 border-b border-border-soft px-3 py-2">
        {Object.entries(OUTCOME).map(([key, [label, tone]]) => (c[key] ? <Chip key={key} tone={tone}>{label} {c[key]}</Chip> : null))}
        {(result.class_changes ?? []).map((x: any) => <Chip key={x.asset_class} tone="text-ink">{words(x.asset_class)} {pct(x.from)} → {pct(x.to)}</Chip>)}
        {c.needs_new_ips > 0 && <Chip tone="text-warn">{c.needs_new_ips} need a new IPS</Chip>}
        {result.assets?.unpriced > 0 && <Chip tone="text-warn">{result.assets.unpriced} unpriced</Chip>}
        {load.not_assessed > 0 && <Chip tone="text-warn">{load.not_assessed} load not assessed</Chip>}
        <Chip title={result.note}>no exchange rail</Chip>
      </div>
      {result.taxpayers?.length > 0 && (
        <div className="overflow-x-auto border-b border-border-soft">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-left text-ink-muted"><th className="px-3 py-1.5 font-normal">Taxpayer</th><th className="px-3 py-1.5 text-right font-normal">Budget</th><th className="px-3 py-1.5 text-right font-normal">Used + pending</th><th className="px-3 py-1.5 text-right font-normal">These sales add</th><th className="px-3 py-1.5 text-right font-normal">Left after</th></tr>
            </thead>
            <tbody className="divide-y divide-border-soft">
              {result.taxpayers.map((x: any) => (
                <tr key={`${x.taxpayer}-${x.tax_year}`} data-testid="campaign-impact-taxpayer">
                  <td className="px-3 py-1.5 text-ink">{x.taxpayer} <span className="text-ink-muted">{x.tax_year}</span></td>
                  <td className="px-3 py-1.5 text-right font-mono tabular-nums">{x.amount == null ? <span className="text-ink-muted">none on file</span> : money(x.amount, result.currency)}</td>
                  <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink-muted">{money(x.used + x.pending, result.currency)}</td>
                  <td className="px-3 py-1.5 text-right font-mono tabular-nums">{money(x.adds, result.currency)}</td>
                  <td className={`px-3 py-1.5 text-right font-mono tabular-nums ${x.over ? "text-crit" : "text-ink"}`}>{x.left_after == null ? "—" : money(x.left_after, result.currency)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-ink-muted"><th className="px-3 py-1.5 font-normal">Client</th><th className="px-3 py-1.5 font-normal">Today</th><th className="px-3 py-1.5 text-right font-normal">Sell</th><th className="px-3 py-1.5 text-right font-normal">Buy</th><th className="px-3 py-1.5 text-right font-normal">Gain</th></tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {rows.map((r) => {
              const [label, tone] = OUTCOME[r.outcome] ?? [words(r.outcome), "text-ink-muted"];
              return (
                <tr key={r.mandate_id} data-testid="campaign-impact-row">
                  <td className="px-3 py-1.5 align-top"><div className="text-ink">{r.client}</div><div className="text-ink-muted">{r.mandate} · {r.adviser}</div></td>
                  <td className="px-3 py-1.5 align-top">
                    <span className="flex flex-wrap gap-1">
                      <Chip tone={tone} title={r.why ?? undefined} testid="campaign-impact-outcome">{label}</Chip>
                      {r.dropped?.length > 0 && <Chip tone="text-warn" testid="campaign-impact-dropped" title={r.dropped.map((d: any) => `${d.side} ${d.quantity} ${d.symbol} ${money(d.value, result.currency)}`).join(", ")}>{r.dropped.length} under minimum</Chip>}
                      {r.exit_load > 0 && <Chip tone="text-warn" title={r.exit_load_free_on ? `free from ${reviewDay(r.exit_load_free_on)}` : undefined}>load {money(r.exit_load, result.currency)}</Chip>}
                      {r.exit_load > 0 && r.exit_load_free_on && <Chip>free {reviewDay(r.exit_load_free_on)}</Chip>}
                      {r.load_held?.map((h: any) => <Chip key={h.symbol} tone="text-warn" title={h.why ?? undefined}>{h.symbol} held for load</Chip>)}
                      {(r.needs_new_ips ?? []).length > 0 && <Chip tone="text-warn">needs new IPS</Chip>}
                      {r.unpriced?.length > 0 && <Chip tone="text-warn" title={r.unpriced.join(", ")}>unpriced</Chip>}
                    </span>
                  </td>
                  <td className="px-3 py-1.5 text-right align-top font-mono tabular-nums">{r.sells ? <>{r.sells} · {say(r.sell_value)}</> : "—"}</td>
                  <td className="px-3 py-1.5 text-right align-top font-mono tabular-nums">{r.buys ? <>{r.buys} · {say(r.buy_value)}</> : "—"}</td>
                  <td className="px-3 py-1.5 text-right align-top font-mono tabular-nums text-ink-muted">{r.sells ? say(r.realised_gain) : "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {result.rows_more > 0 && <div className="px-3 py-1.5"><Chip>+{result.rows_more} more</Chip></div>}
        {rows.length === 0 && <div className="px-3 py-1.5"><Chip>no follower in view</Chip></div>}
      </div>
    </div>
  );
}
