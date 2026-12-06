"use client";

// India (B-542): whether a product is an ETF or an index fund, what each needs, and the screen a person recorded for an ETF (spread, premium or
// discount, average traded value) read against assumed lines. Figures and chips only: every source and caveat is a chip's title. Nothing is
// fetched, no iNAV is held, and a fact not recorded reads "not assessed".

import { money } from "@/lib/format";

const Chip = ({ children, tone = "text-ink-muted", title, testid }: { children: React.ReactNode; tone?: string; title?: string; testid?: string }) => (
  <span className={`chip tabular-nums ${tone}`} title={title} data-testid={testid}>{children}</span>
);

const NA = (label: string, testid?: string) => <Chip tone="text-warn" title="Not recorded from a screen or document" testid={testid}>{`${label} not assessed`}</Chip>;
const from = (s: any) => (s ? `${s.document}, ${s.as_of}` : undefined);

/** One product's needs and recorded screen. */
export function EtfFactRows({ products, lines }: { products: any[]; lines?: any }) {
  return (
    <div className="divide-y divide-border-soft" data-testid="etf-facts">
      {products.map((p) => (
        <div key={p.symbol} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5" data-testid="etf-fact" title={p.name}>
          <span className="mr-auto text-sm text-ink">{p.symbol}{p.plan ? ` · ${p.plan}` : ""}</span>
          {p.vehicle ? <Chip tone="text-ink" title={from(p.sources.vehicle)} testid="etf-vehicle">{p.vehicle_label}</Chip> : NA("Vehicle", "etf-vehicle-missing")}
          {p.needs && <Chip title="As the requirements document states it; assumed, not reviewed by counsel" testid="etf-demat">{p.needs.demat ? "Demat needed" : "No demat"}</Chip>}
          {p.needs && <Chip title="SIPs here run on fund units only" testid="etf-sip">{p.needs.sip ? "SIP supported" : "No SIP"}</Chip>}
          {p.needs && <Chip>{p.needs.rail}</Chip>}
          {p.vehicle === "etf" && (
            <>
              {p.spread_pct != null ? <Chip title={from(p.sources.spread_pct)} testid="etf-spread">{`Spread ${p.spread_pct}%`}</Chip> : NA("Spread", "etf-spread-missing")}
              {p.premium_discount_pct != null
                ? <Chip title={`${from(p.sources.premium_discount_pct)}; against the iNAV the source states, none is held here`} testid="etf-premium">{`${Math.abs(p.premium_discount_pct)}% ${p.premium_discount_pct > 0 ? "premium" : p.premium_discount_pct < 0 ? "discount" : "to iNAV"}`}</Chip>
                : NA("Premium or discount", "etf-premium-missing")}
              {p.avg_traded_value != null
                ? <Chip title={`${from(p.sources.avg_traded_value)}; spans ${p.traded_value_days} days`} testid="etf-traded">{`Traded ${money(Math.round(p.avg_traded_value), "INR")} a day`}</Chip>
                : NA("Traded value", "etf-traded-missing")}
              {p.screen && p.screen.state === "ok" && <Chip testid="etf-screen-ok" title={lines ? `Assumed lines: spread ${lines.max_spread_pct}%, traded value ${lines.min_traded_value}, age ${lines.max_age_days} days` : undefined}>Screen readable</Chip>}
              {p.screen && p.screen.state === "not_assessed" && <Chip tone="text-warn" testid="etf-screen-absent" title="No screen recorded: a market order on it is flagged">Screen not assessed</Chip>}
              {p.screen && p.screen.state === "check" && (p.screen.reasons ?? []).map((r: any, i: number) => (
                <Chip key={i} tone="text-warn" testid="etf-screen-check" title={r.say}>{r.kind === "stale" ? "Screen stale" : r.kind === "missing" ? "Screen incomplete" : "Screen thin"}</Chip>
              ))}
            </>
          )}
        </div>
      ))}
    </div>
  );
}

/** A tool result for the conversation: the recorded passive facts. */
export function EtfFactsCard({ result }: { result: any }) {
  if (result.applies === false) {
    return <div className="rounded-lg border border-border bg-surface px-3 py-2"><span className="chip text-ink-muted">Not an Indian firm</span></div>;
  }
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="etf-facts-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">ETF and index fund facts</div>
        <span className="chip text-ink-muted" title={result.note}>As recorded</span>
        <span className="chip text-warn" title={result.lines_note} data-testid="etf-assumed-lines">Assumed lines · not reviewed</span>
        {result.lines && (
          <span className="flex w-full flex-wrap gap-1.5" data-testid="etf-lines">
            <span className="chip tabular-nums text-ink-muted">{`spread over ${result.lines.max_spread_pct}%`}</span>
            <span className="chip tabular-nums text-ink-muted">{`traded value under ${money(result.lines.min_traded_value, "INR")}`}</span>
            <span className="chip tabular-nums text-ink-muted">{`screen older than ${result.lines.max_age_days} days`}</span>
            <span className="chip tabular-nums text-ink-muted">{`order over ${result.lines.max_order_share_pct}% of a day`}</span>
          </span>
        )}
      </div>
      {(result.products ?? []).length === 0
        ? <div className="px-3 py-2"><span className="chip text-warn" data-testid="etf-facts-empty">Nothing recorded to read</span></div>
        : <EtfFactRows products={result.products} lines={result.lines} />}
    </div>
  );
}
