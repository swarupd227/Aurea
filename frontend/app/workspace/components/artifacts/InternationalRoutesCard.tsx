"use client";

import { CardHead, CardShell, Chip } from "./CanvasCardParts";

// The international routes (B-548). Figures and chips only: the agent's message carries the sentences and each caveat is a chip's title.
// A headroom is what a fund house's notice states, a GIFT City fund's terms are its document's, and a cell nothing recorded reads "Not assessed".
// The checklist is items to confirm, not legal advice and not reviewed by counsel; nothing here ranks a route.

const usd = (v: number | null | undefined) => (v == null ? "Not assessed" : `USD ${v.toLocaleString("en-IN", { maximumFractionDigits: 0 })}`);
const tone = (state: string) => (state === "estimate" ? "text-ink-muted" : state === "not_assessed" ? "text-warn" : "text-ink");

export function isRoutesOverview(r: any): boolean {
  return r && typeof r === "object" && Array.isArray(r.headroom) && Array.isArray(r.gift_city_funds);
}

/** The recorded headroom and GIFT City funds, as rows of chips. */
export function RoutesRows({ result }: { result: any }) {
  const head: any[] = result.headroom ?? [];
  const gift: any[] = result.gift_city_funds ?? [];
  return (
    <div className="divide-y divide-border-soft" data-testid="international-routes">
      {head.map((h) => (
        <div key={h.id} className="flex flex-wrap items-center gap-1.5 px-3 py-2" data-testid="overseas-headroom">
          <span className="mr-auto text-sm text-ink">{h.symbol}</span>
          <span className="chip text-ink-muted" title={h.limit_label}>{h.limit_kind === "etf" ? "Overseas ETFs" : "Overseas securities"}</span>
          <span className={`chip tabular-nums ${h.no_headroom ? "text-crit" : h.headroom_usd == null ? "text-warn" : "text-ink"}`} data-testid="headroom-usd" title={`From the notice of ${h.notice_on}`}>{h.no_headroom ? "No headroom" : `Headroom ${usd(h.headroom_usd)}`}</span>
          <span className="chip tabular-nums text-ink-muted" title="Days since the notice's date">{`Notice ${h.notice_on} · ${h.days_since_notice}d`}</span>
          {h.subscriptions && <span className="chip text-ink-muted">{`Subscriptions ${h.subscriptions}`}</span>}
          {h.above_industry_figure && <span className="chip text-warn" data-testid="headroom-above-figure" title={`The industry figure held is ${usd(h.industry_figure_usd)}, assumed and not reviewed: check the notice`}>Above the figure held</span>}
        </div>
      ))}
      {gift.map((g) => (
        <div key={g.id} className="px-3 py-2" data-testid="gift-city-fund">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="mr-auto text-sm text-ink">{g.symbol}</span>
            <span className="chip text-ink-muted" title={g.structure}>GIFT City fund</span>
            <span className="chip text-ink-muted">{g.fund_house}</span>
            <span className={`chip tabular-nums ${g.minimum_usd == null ? "text-warn" : "text-ink-muted"}`}>{g.minimum_usd == null ? "Minimum not recorded" : `Minimum ${usd(g.minimum_usd)}`}</span>
            <span className={`chip tabular-nums ${g.expense_ratio_pct == null ? "text-warn" : "text-ink-muted"}`}>{g.expense_ratio_pct == null ? "Expense ratio not recorded" : `${g.expense_ratio_pct}% a year`}</span>
            <span className={`chip ${g.lock_in_months == null ? "text-warn" : "text-ink-muted"}`} title={g.redemption_terms ?? "Not recorded"}>{g.lock_in_months == null ? "Lock-in not recorded" : `Lock-in ${g.lock_in_months} months`}</span>
            <span className={`chip ${g.lrs_applies ? "text-ink-muted" : "text-warn"}`} title="Only as the document says">{g.lrs_applies === "yes" ? "Remittance counts" : g.lrs_applies === "no" ? "Remittance does not count" : "Remittance not stated"}</span>
          </div>
        </div>
      ))}
      {head.length === 0 && gift.length === 0 && <div className="px-3 py-2"><span className="chip text-ink-muted">None on file</span></div>}
      {(result.schemes_without_notice ?? []).length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 px-3 py-2" data-testid="no-notice">
          {result.schemes_without_notice.map((s: string) => <span key={s} className="chip text-warn" title="No notice recorded, so the headroom is not assessed">{`${s}: headroom not assessed`}</span>)}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
        {(result.figures ?? []).map((f: any) => (
          <span key={f.key} className="chip max-w-[22rem] truncate text-ink-muted" title={`${f.source} (as of ${f.as_of})`}>{`${f.counsel?.label ?? "Not reviewed"}: ${f.label.replace("ASSUMED: ", "")}`}</span>
        ))}
      </div>
    </div>
  );
}

/** One person's direct overseas holdings, each with its items and where each stands. */
export function ForeignItems({ result }: { result: any }) {
  const holdings: any[] = result.holdings ?? [];
  return (
    <div data-testid="foreign-asset-items">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="chip text-warn" data-testid="foreign-disclaimer" title={result.disclaimer}>Items to confirm, not legal advice</span>
        <span className="chip text-ink-muted" title={result.figure?.source}>{result.figure?.counsel?.label ?? "Wording not reviewed by counsel"}</span>
      </div>
      {holdings.length === 0 && <div className="px-3 py-2"><span className="chip text-ink-muted" data-testid="foreign-none">None on file</span></div>}
      {holdings.map((h) => (
        <div key={`${h.symbol}-${h.account}`} className="border-b border-border-soft px-3 py-2 last:border-b-0" data-testid="foreign-holding">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="mr-auto text-sm text-ink">{`${h.symbol} · ${h.account}`}</span>
            <span className="chip tabular-nums text-ok">{`${h.on_file} on file`}</span>
            <span className="chip tabular-nums text-warn">{`${h.not_on_file} not on file`}</span>
            <span className="chip tabular-nums text-ink-muted">{`${h.to_confirm} to confirm`}</span>
          </div>
          <div className="mt-1.5 flex flex-wrap gap-1.5">
            {h.items.map((i: any) => (
              <span key={i.key} data-testid={`foreign-item-${i.key}`} title={i.source ?? undefined}
                className={`chip tabular-nums ${i.state === "on_file" ? "text-ink" : i.state === "to_confirm" ? "text-ink-muted" : "text-warn"}`}>
                {`${i.label}: ${i.state === "on_file" ? i.value : i.state === "to_confirm" ? "to confirm" : "not on file"}`}
              </span>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

/** The three routes in columns, a row for each fact on cost, tax and liquidity. */
export function RouteTable({ result }: { result: any }) {
  const routes = result.routes ?? {};
  const cols: [string, string][] = [["feeder", "Feeder fund"], ["direct", "Direct (LRS)"], ["gift", "GIFT City fund"]];
  return (
    <div data-testid="route-table" className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead>
          <tr className="border-b border-border-soft text-left font-mono text-[11px] uppercase tracking-wider text-ink-muted">
            <th className="px-3 py-2">&nbsp;</th>
            {cols.map(([k, label]) => <th key={k} className="px-3 py-2" data-testid={`route-col-${k}`}>{routes[k] ? `${label} · ${routes[k].symbol}` : `${label} · not chosen`}</th>)}
          </tr>
        </thead>
        <tbody>
          {(result.rows ?? []).map((r: any) => (
            <tr key={r.key} className="border-b border-border-soft last:border-b-0" data-testid={`route-row-${r.key}`}>
              <td className="px-3 py-2 text-ink-muted"><span className="mr-1.5 font-mono text-[10px] uppercase">{r.lens_label}</span>{r.label}</td>
              {cols.map(([k]) => {
                const c = r[k];
                return (
                  <td key={k} className="px-3 py-2">
                    {c ? <span className={`tabular-nums ${tone(c.state)}`} title={c.source ?? undefined}>{c.text}{c.state === "estimate" ? " (estimate)" : ""}</span> : <span className="text-ink-muted">-</span>}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
      <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2">
        <span className="chip text-ink-muted" data-testid="route-not-advised" title={result.note}>Laid out, not advised on</span>
        <span className="chip text-warn" title={result.estimate}>Estimates are for a qualified person to check</span>
        <span className="chip text-ink-muted" title={(result.not_modelled ?? []).join("; ")}>{`Not modelled: ${(result.not_modelled ?? []).length}`}</span>
      </div>
    </div>
  );
}

/** The conversation's card for the six tools. */
export function InternationalRoutesCard({ result }: { result: any }) {
  if (result.applies === false) {
    return <CardShell testid="international-routes-card"><div className="px-3 py-2"><span className="chip text-ink-muted">Not an Indian firm</span></div></CardShell>;
  }
  if (Array.isArray(result.rows)) {
    return (
      <CardShell testid="international-routes-card">
        <CardHead title="Three routes, side by side">{result.person && <Chip>{result.person}</Chip>}</CardHead>
        <RouteTable result={result} />
      </CardShell>
    );
  }
  if (Array.isArray(result.holdings)) {
    return (
      <CardShell testid="international-routes-card">
        <CardHead title={`Foreign-asset items${result.person ? ` · ${result.person}` : ""}`}><Chip>{`${result.holdings.length} direct holding(s)`}</Chip></CardHead>
        <ForeignItems result={result} />
      </CardShell>
    );
  }
  return (
    <CardShell testid="international-routes-card">
      <CardHead title="International routes"><Chip>{`${(result.headroom ?? []).length} headroom · ${(result.gift_city_funds ?? []).length} GIFT City`}</Chip></CardHead>
      <RoutesRows result={result} />
    </CardShell>
  );
}
