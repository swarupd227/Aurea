"use client";

import { reviewDay } from "./ReviewsCard";

// India (B-446): the exit protocol. Who holds a product, what each sale would turn on, and the route out. Figures and
// chips only; every money figure arrives already written in the firm's currency, and nothing here is a tax figure.

const BASIS: Record<string, string> = { exit: "text-crit", closed: "text-warn", none: "text-ink-muted" };
const ROUTE: Record<string, string> = { in_kind: "transfer in kind", sale: "taxable sale" };
const units = (v: number) => v.toLocaleString(undefined, { maximumFractionDigits: 3 });

const Chip = ({ children, tone = "text-ink-muted", title, testid }: { children: React.ReactNode; tone?: string; title?: string; testid?: string }) => (
  <span className={`chip ${tone}`} title={title} data-testid={testid}>{children}</span>
);

function Head({ children }: { children: string[] }) {
  return (
    <thead>
      <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
        {children.map((h) => <th key={h} className="px-3 py-1.5 font-medium">{h}</th>)}
      </tr>
    </thead>
  );
}

function Overview({ result }: { result: any }) {
  const rows: any[] = result.products ?? [];
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="exit-protocol-card">
      <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
        <div className="text-sm font-medium text-ink">Exit protocol</div>
        <div className="flex flex-wrap gap-1.5">
          <Chip tone={result.exiting ? "text-crit" : "text-ink-muted"} testid="exit-count">{result.exiting} being exited</Chip>
          {result.closed_held > 0 && <Chip tone="text-warn">{result.closed_held} closed, no exit recorded</Chip>}
          {result.scope === "yours" && <Chip>your clients</Chip>}
          <Chip title={result.note}>nothing traded</Chip>
        </div>
      </div>
      {rows.length > 0 && (
        <div className="overflow-x-auto border-t border-border-soft">
          <table className="w-full text-xs" data-testid="exit-products">
            <Head>{["Product", "Basis", "Households", "Value", "SIPs", "Elsewhere", "Route"]}</Head>
            <tbody className="divide-y divide-border-soft">
              {rows.map((p) => (
                <tr key={p.symbol} data-testid="exit-product-row" title={p.name}>
                  <td className="px-3 py-1.5 font-mono text-ink">{p.symbol}</td>
                  <td className="px-3 py-1.5"><Chip tone={BASIS[p.basis]}>{p.basis === "exit" ? "exit" : "closed"}{p.decided_on ? ` · ${reviewDay(p.decided_on)}` : ""}</Chip></td>
                  <td className="px-3 py-1.5 font-mono tabular-nums text-ink-muted">{p.households}</td>
                  <td className="px-3 py-1.5 font-mono tabular-nums text-ink">{p.value_said}{p.unvalued > 0 && <Chip tone="text-warn">{p.unvalued} not valued</Chip>}</td>
                  <td className="px-3 py-1.5 font-mono tabular-nums text-ink-muted">{p.sips}</td>
                  <td className="px-3 py-1.5 font-mono tabular-nums text-ink-muted">{p.held_away}</td>
                  <td className="px-3 py-1.5 text-ink-muted">{ROUTE[p.route]}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function Terms({ tax }: { tax: any }) {
  if (!tax) return <span className="text-ink-muted">—</span>;
  if (!tax.assessed) return <Chip tone="text-warn" title={tax.reason}>not assessed</Chip>;
  return (
    <div className="font-mono text-xs tabular-nums">
      <div className="text-ink">{units(tax.long_units)} long{tax.long_gain_said ? ` · ${tax.long_gain_said}` : ""}</div>
      <div className={tax.short_units > 0 ? "text-warn" : "text-ink-muted"}>
        {units(tax.short_units)} {tax.never_long ? "never long" : "short"}{tax.short_gain_said ? ` · ${tax.short_gain_said}` : ""}
      </div>
      {tax.all_long_on && <div className="text-ink-muted">all long {reviewDay(tax.all_long_on)}</div>}
    </div>
  );
}

function Load({ load }: { load: any }) {
  if (!load) return <span className="text-ink-muted">—</span>;
  if (!load.recorded) return <Chip>not recorded</Chip>;
  return (
    <div className="font-mono text-xs tabular-nums" title={load.terms ?? undefined}>
      <div className={load.units_inside > 0 ? "text-warn" : "text-ink-muted"}>{load.units_inside == null ? "lots not on file" : `${units(load.units_inside)} inside`}</div>
      {load.free_on && <div className="text-ink-muted">free {reviewDay(load.free_on)}</div>}
    </div>
  );
}

function Product({ result }: { result: any }) {
  const t = result.totals, detail = result.detail;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="exit-protocol-card">
      <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
        <div className="min-w-0">
          <div className="truncate text-sm font-medium text-ink">Who holds · {result.name}</div>
          <div className="font-mono text-xs text-ink-muted">{result.symbol}</div>
        </div>
        <div className="flex flex-wrap gap-1.5">
          <Chip tone={BASIS[result.basis]} testid="exit-basis" title={result.exit ? `${result.exit.by}, ${result.exit.decided_on}: ${result.exit.reason}` : undefined}>
            {result.basis_label}{result.exit ? ` · ${reviewDay(result.exit.decided_on)}` : ""}
          </Chip>
          <Chip tone="text-ink" testid="exit-route" title={result.route_label}>{ROUTE[result.route]}</Chip>
        </div>
      </div>
      <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
        <Chip tone="text-ink">{t.households} households · {t.accounts} accounts</Chip>
        <Chip tone="text-ink">{t.value_said}</Chip>
        {t.unvalued > 0 && <Chip tone="text-warn">{t.unvalued} not valued</Chip>}
        {result.price ? <Chip>price {reviewDay(result.price.on)}</Chip> : <Chip tone="text-warn">no real price</Chip>}
        {result.scope === "yours" && <Chip>your clients</Chip>}
        {!detail && <Chip title="Tax lots, SIPs and pledges are not read by your role">holders only</Chip>}
      </div>
      {result.holders.length > 0 && (
        <div className="overflow-x-auto border-t border-border-soft">
          <table className="w-full text-xs" data-testid="exit-holders">
            <Head>{["Client", "Account", "Units", "Value", ...(detail ? ["Term at today's price", "Exit load"] : [])]}</Head>
            <tbody className="divide-y divide-border-soft">
              {result.holders.map((h: any, n: number) => (
                <tr key={`${h.account}-${n}`} data-testid="exit-holder-row">
                  <td className="px-3 py-1.5 align-top"><div className="text-ink">{h.client}</div><div className="text-ink-muted">{h.adviser}</div></td>
                  <td className="px-3 py-1.5 align-top text-ink-muted" title={h.mandate ?? undefined}>{h.account}</td>
                  <td className="px-3 py-1.5 align-top font-mono tabular-nums text-ink">
                    {units(h.units)}{h.pledged > 0 && <div><Chip tone="text-warn">{units(h.pledged)} pledged</Chip></div>}
                  </td>
                  <td className="px-3 py-1.5 align-top font-mono tabular-nums text-ink">{h.value_said}</td>
                  {detail && <td className="px-3 py-1.5 align-top"><Terms tax={h.tax} /></td>}
                  {detail && <td className="px-3 py-1.5 align-top"><Load load={h.exit_load} /></td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {result.sips.length > 0 && (
        <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2" data-testid="exit-sips">
          {result.sips.map((s: any, n: number) => (
            <Chip key={n} tone="text-warn" title="Only the client's instruction ends a SIP">{s.client} · SIP {s.amount_said} on day {s.day_of_month}</Chip>
          ))}
        </div>
      )}
      {result.held_away.length > 0 && (
        <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2" data-testid="exit-held-away">
          {result.held_away.map((h: any, n: number) => (
            <Chip key={n} title="Held elsewhere; nothing here moves it">{h.client} · {h.institution} {h.value_said} · {reviewDay(h.value_on)}</Chip>
          ))}
        </div>
      )}
      <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
        <Chip title={result.note}>nothing traded · estimates</Chip>
        <Chip title={(result.not_modelled ?? []).join("\n")}>{(result.not_modelled ?? []).length} not modelled</Chip>
      </div>
    </div>
  );
}

export function ExitProtocolCard({ result }: { result: any }) {
  return Array.isArray(result.products) ? <Overview result={result} /> : <Product result={result} />;
}
