"use client";

import { Fragment } from "react";
import { money } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

// The asset mix across a household's whole balance sheet (`read_asset_mix`, B-427): each class over the financial
// assets and over all assets, with its subclasses, the debt by rating and what is unclassified. Figures and chips only.
// For staff: no client reads it.

interface Amounts {
  amount: number;
  financial: number;
  share_of_assets: number | null;
  share_of_financial: number | null;
}

export interface AssetMix {
  household_id: string;
  household: string;
  currency: string | null;
  as_of: string;
  totals: { assets: number; financial: number; not_financial: number; unclassified: number };
  classes: (Amounts & { key: string; label: string; subs: (Amounts & { key: string | null; label: string })[] })[];
  outside_securities?: { amount: number; share_of_assets: number | null; parts: { key: string; label: string; amount: number }[] };
  debt_credit: { key: string; label: string; amount: number; share_of_debt: number }[];
  unclassified: { key: string; name: string; symbol: string | null; owner: string | null; amount: number; why: string; why_label: string; financial: boolean }[];
  not_converted: { name: string; amount: number; currency: string }[];
  synthetic: boolean;
  not_modelled: string[];
}

export const isAssetMix = (r: any): r is AssetMix => Array.isArray(r?.classes) && !!r?.totals && Array.isArray(r?.unclassified);

const pct = (v: number | null) => (v == null ? "—" : `${(v * 100).toFixed(1)}%`);
const SHOWN = 8;

function Row({ label, a, ccy, sub, tone }: { label: string; a: Amounts; ccy?: string; sub?: boolean; tone?: string }) {
  const name = sub ? "pl-6 text-ink-muted" : tone ?? "text-ink";
  const figure = `px-3 py-1.5 text-right font-mono tabular-nums ${sub ? "text-ink-muted" : "text-ink"}`;
  return (
    <tr data-testid={sub ? "asset-mix-sub" : "asset-mix-row"}>
      <td className={`px-3 py-1.5 ${name}`}>{label}</td>
      <td className={figure}>{money(a.financial, ccy)}</td>
      <td className={figure}>{pct(a.share_of_financial)}</td>
      <td className={figure}>{money(a.amount, ccy)}</td>
      <td className={figure}>{pct(a.share_of_assets)}</td>
    </tr>
  );
}

/** The table, the debt by rating and what is unclassified: the card's body and the net worth page's section. */
export function AssetMixBody({ mix }: { mix: AssetMix }) {
  const ccy = mix.currency ?? undefined;
  const open = mix.unclassified.slice(0, SHOWN);
  return (
    <>
      <div className="overflow-x-auto">
        <table className="w-full text-xs" data-testid="asset-mix-classes">
          <thead>
            <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
              <th className="px-3 py-1.5 font-medium">Class</th>
              <th className="px-3 py-1.5 text-right font-medium">Financial</th>
              <th className="px-3 py-1.5 text-right font-medium">Of financial</th>
              <th className="px-3 py-1.5 text-right font-medium">All assets</th>
              <th className="px-3 py-1.5 text-right font-medium">Of all</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {mix.classes.map((c) => (
              <Fragment key={c.key}>
                <Row label={c.label} a={c} ccy={ccy} tone={c.key === "unclassified" && c.amount ? "text-warn" : undefined} />
                {c.subs.map((s) => <Row key={`${c.key}:${s.key}`} label={s.label} a={s} ccy={ccy} sub />)}
              </Fragment>
            ))}
            <Row label="Total" ccy={ccy} a={{ amount: mix.totals.assets, financial: mix.totals.financial,
              share_of_assets: mix.totals.assets ? 1 : null, share_of_financial: mix.totals.financial ? 1 : null }} />
          </tbody>
        </table>
      </div>
      {(mix.outside_securities?.parts.length ?? 0) > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="asset-mix-outside-securities">
          <span className="tile-label">Outside securities regulation</span>
          {mix.outside_securities!.parts.map((p) => (
            <span key={p.key} className="chip tabular-nums text-warn" title="Not a security: no regulator's investor protection of a fund or a bond">{p.label} {money(p.amount, ccy)}</span>
          ))}
          <span className="chip tabular-nums text-ink-muted">{pct(mix.outside_securities!.share_of_assets)} of assets</span>
        </div>
      )}
      {mix.debt_credit.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="asset-mix-credit">
          <span className="tile-label">Debt by rating</span>
          {mix.debt_credit.map((c) => (
            <span key={c.key} className="chip tabular-nums text-ink-muted" title={money(c.amount, ccy)}>{c.label} {pct(c.share_of_debt)}</span>
          ))}
        </div>
      )}
      {open.length > 0 && (
        <div className="border-t border-border-soft px-3 py-2" data-testid="asset-mix-unclassified">
          <div className="tile-label mb-1">Unclassified</div>
          <div className="divide-y divide-border-soft">
            {open.map((u) => (
              <div key={`${u.key}:${u.why}`} className="flex flex-wrap items-center gap-1.5 py-1 text-xs">
                <span className="mr-auto min-w-0 break-words text-ink">{u.name}{u.owner && <span className="ml-1.5 text-ink-muted">{u.owner}</span>}</span>
                <span className="chip text-warn">{u.why_label}</span>
                <span className="font-mono tabular-nums text-ink-muted">{money(u.amount, ccy)}</span>
              </div>
            ))}
          </div>
          {mix.unclassified.length > open.length && <span className="chip text-ink-muted">+{mix.unclassified.length - open.length} more</span>}
        </div>
      )}
    </>
  );
}

export function AssetMixChips({ mix }: { mix: AssetMix }) {
  const ccy = mix.currency ?? undefined;
  return (
    <div className="flex flex-wrap gap-1.5">
      <span className="chip tabular-nums text-ink-muted">financial {money(mix.totals.financial, ccy)}</span>
      <span className="chip tabular-nums text-ink-muted">all {money(mix.totals.assets, ccy)}</span>
      <span className="chip text-ink-muted">before debts</span>
      {mix.not_converted.length > 0 && (
        <span className="chip text-warn" title={mix.not_converted.map((n) => `${n.name}: ${money(n.amount, n.currency)}`).join("\n")}>{mix.not_converted.length} not converted</span>
      )}
      {mix.synthetic && <span className="chip text-warn">synthetic price</span>}
      <span className="chip text-ink-muted" title={mix.not_modelled.join("\n")}>{mix.not_modelled.length} not modelled</span>
    </div>
  );
}

/** What a record made of one instrument: how it reads, with no client's figures. */
function RecordedClass({ result }: { result: any }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="asset-class-card">
      <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
        <div className="min-w-0 break-words text-sm font-medium text-ink">{result.recorded}</div>
        <div className="flex flex-wrap gap-1.5">
          <span className="chip text-ink">{result.reads_as}</span>
          {result.credit && <span className="chip text-ink-muted">{result.credit}</span>}
          <span className="chip text-ink-muted" title={result.document}>{reviewDay(result.document_date)}</span>
          {result.outranked && <span className="chip text-warn">a later document stands</span>}
        </div>
      </div>
    </div>
  );
}

export function AssetMixCard({ result }: { result: any }) {
  if (!isAssetMix(result)) return <RecordedClass result={result} />;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="asset-mix-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Asset mix · {result.household}</div>
        <AssetMixChips mix={result} />
      </div>
      {(result as any).reads_as && (
        <div className="flex flex-wrap gap-1.5 border-b border-border-soft px-3 py-2">
          <span className="chip text-ink">{(result as any).recorded}</span>
          <span className="chip text-ok">{(result as any).reads_as}</span>
        </div>
      )}
      <AssetMixBody mix={result} />
    </div>
  );
}
