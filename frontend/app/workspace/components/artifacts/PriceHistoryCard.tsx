import type { ReactNode } from "react";
import { firmLocale } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

/** Price history loaded from a file a person supplies (B-444): the series held per instrument, with the basis of each
 * value, what a file added or was refused, and the files themselves. Figures and chips only. */

interface Counts {
  rows: number; added: number; already_on_file: number; agrees_with_fetched: number; differs_from_fetched: number;
  differs_from_loaded: number; two_values_in_file: number; repeated_in_file: number; beside_placeholder: number;
  skipped: Record<string, number>;
}
export interface PriceFile {
  import_id: string; file_name: string | null; source_note: string; format_text: string; channel: string; loaded_by: string;
  loaded_on: string; counts: Counts; withdrawn: { on: string; by: string; reason: string } | null;
}
interface Added { symbol: string; name: string; name_in_file: string | null; currency: string; add: number; first: string | null; last: string | null; agrees: number; differs: number; already: number }
interface Difference { kind?: string; symbol?: string; on: string; file_value: string | number; held_value?: string | null; held_source?: string | null; fetched_value?: number; source?: string }

const SKIPPED: Record<string, string> = {
  unknown_code: "unknown code", matches_two: "code on two instruments", private: "private holding", other_instrument: "another instrument",
  other_currency: "another currency", no_identifier: "no instrument named", unreadable_date: "date not read",
  unreadable_value: "no readable value", wrong_columns: "wrong columns",
};

function figure(v: string | number | null | undefined) {
  if (v === null || v === undefined) return "—";
  return typeof v === "number" ? v.toLocaleString(firmLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 6 }) : v;
}

function span(first: string | null | undefined, last: string | null | undefined) {
  return first ? `${reviewDay(first)} to ${reviewDay(last)}` : "—";
}

export function BasisChip({ basis, source }: { basis: string; source?: string }) {
  return basis === "fetched"
    ? <span className="chip text-ok">fetched{source ? ` · ${source}` : ""}</span>
    : <span className="chip text-warn">from a file</span>;
}

export function CountChips({ counts }: { counts: Counts }) {
  const chips: [number, string, string][] = [
    [counts.added, "added", "text-ink"],
    [counts.agrees_with_fetched, "agree with fetched", "text-ink-muted"],
    [counts.already_on_file, "already loaded", "text-ink-muted"],
    [counts.differs_from_fetched, "differ from fetched", "text-crit"],
    [counts.differs_from_loaded, "differ from a loaded file", "text-crit"],
    [counts.two_values_in_file, "two figures in the file", "text-crit"],
    [counts.repeated_in_file, "repeated", "text-ink-muted"],
    [counts.beside_placeholder, "beside a placeholder, left as it is", "text-ink-muted"],
  ];
  return (
    <div className="flex flex-wrap gap-1.5">
      <span className="chip text-ink-muted tabular-nums">{counts.rows} rows</span>
      {chips.filter(([n]) => n > 0).map(([n, label, tone]) => <span key={label} className={`chip tabular-nums ${tone}`}>{n} {label}</span>)}
      {Object.entries(counts.skipped ?? {}).map(([k, n]) => <span key={k} className="chip text-ink-muted tabular-nums">{n} skipped · {SKIPPED[k] ?? k}</span>)}
    </div>
  );
}

export function AddedTable({ rows }: { rows: Added[] }) {
  if (!rows.length) return null;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            <th className="px-3 py-1.5 font-medium">Instrument</th>
            <th className="px-3 py-1.5 text-right font-medium">Dates added</th>
            <th className="px-3 py-1.5 font-medium">From · to</th>
            <th className="px-3 py-1.5 text-right font-medium">Not stored</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((r) => (
            <tr key={r.symbol}>
              <td className="px-3 py-1.5">
                <div className="text-ink">{r.symbol} <span className="text-xs text-ink-muted">{r.name}</span></div>
                {r.name_in_file && <div className="text-xs text-ink-muted">file: {r.name_in_file}</div>}
              </td>
              <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink">{r.add}</td>
              <td className="px-3 py-1.5 font-mono tabular-nums text-ink-muted whitespace-nowrap">{span(r.first, r.last)}</td>
              <td className={`px-3 py-1.5 text-right font-mono tabular-nums ${r.differs ? "text-crit" : "text-ink-muted"}`}>
                {r.agrees + r.already + r.differs}{r.differs ? ` · ${r.differs} differ` : ""}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Differences({ rows }: { rows: Difference[] }) {
  if (!rows?.length) return null;
  return (
    <div className="flex flex-wrap gap-1.5 px-3 py-2" data-testid="price-history-differences">
      {rows.slice(0, 20).map((d, i) => (
        <span key={i} className="chip font-mono tabular-nums text-crit">
          {d.symbol ? `${d.symbol} ` : ""}{reviewDay(d.on)} · file {figure(d.file_value)}
          {d.fetched_value !== undefined ? ` · fetched ${figure(d.fetched_value)}` : d.held_value ? ` · held ${figure(d.held_value)}` : ""}
        </span>
      ))}
      {rows.length > 20 && <span className="chip text-ink-muted">{rows.length - 20} more</span>}
    </div>
  );
}

export function PriceFiles({ files, action }: { files: PriceFile[]; action?: (f: PriceFile) => ReactNode }) {
  return (
    <div className="divide-y divide-border-soft" data-testid="price-history-imports">
      {files.map((f) => (
        <div key={f.import_id} className="px-3 py-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-sm text-ink">{f.file_name ?? "Rows given in the conversation"}</span>
            <span className="chip text-ink-muted">{f.format_text}</span>
            <span className="chip text-ink-muted">{f.loaded_by} · {reviewDay(f.loaded_on)}</span>
            <span className="chip text-ink-muted tabular-nums">{f.counts.added} dates</span>
            {f.withdrawn
              ? <span className="chip text-crit" title={f.withdrawn.reason}>withdrawn {reviewDay(f.withdrawn.on)} · {f.withdrawn.reason}</span>
              : action?.(f)}
          </div>
          <div className="mt-1 text-xs text-ink-muted">from: {f.source_note}</div>
        </div>
      ))}
    </div>
  );
}

export function SeriesTable({ rows }: { rows: any[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm" data-testid="price-history-series">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            <th className="px-3 py-1.5 font-medium">Instrument</th>
            <th className="px-3 py-1.5 font-medium">From · to</th>
            <th className="px-3 py-1.5 text-right font-medium">Fetched</th>
            <th className="px-3 py-1.5 text-right font-medium">From files</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((r) => (
            <tr key={r.instrument_id}>
              <td className="px-3 py-1.5"><div className="text-ink">{r.symbol}</div><div className="text-xs text-ink-muted">{r.name}</div></td>
              <td className="px-3 py-1.5 font-mono tabular-nums text-ink-muted whitespace-nowrap">{span(r.first, r.last)}</td>
              <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink-muted">{r.fetched}</td>
              <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink">
                {r.from_file}{r.differences > 0 && <span className="chip ml-1 text-crit">{r.differences} differ</span>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Frame({ title, chips, children, testid }: { title: string; chips?: ReactNode; children?: ReactNode; testid: string }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid={testid}>
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">{title}</div>
        <div className="flex flex-wrap gap-1.5">{chips}</div>
      </div>
      {children}
    </div>
  );
}

export function PriceHistoryCard({ result }: { result: any }) {
  if (result.scope === "firm") {
    return (
      <Frame testid="price-history-card" title="Price history from files"
        chips={<><span className="chip text-ink-muted">{result.instruments.length} instrument(s)</span><span className="chip text-ink-muted">{result.imports_total} file(s)</span></>}>
        {result.instruments.length > 0 && <SeriesTable rows={result.instruments} />}
        {result.imports.length > 0 && <div className="border-t border-border-soft"><PriceFiles files={result.imports} /></div>}
      </Frame>
    );
  }
  if (result.scope === "instrument") {
    return (
      <Frame testid="price-history-card" title={`${result.symbol} · history`}
        chips={<>
          <span className="chip text-ink tabular-nums">{span(result.first, result.last)}</span>
          <span className="chip text-ok tabular-nums">{result.fetched} fetched</span>
          <span className="chip text-warn tabular-nums">{result.from_file} from files</span>
        </>}>
        {result.latest.length > 0 && (
          <table className="w-full text-sm">
            <tbody className="divide-y divide-border-soft">
              {result.latest.slice(0, 12).map((p: any) => (
                <tr key={p.on}>
                  <td className="px-3 py-1 font-mono tabular-nums text-ink-muted">{reviewDay(p.on)}</td>
                  <td className="px-3 py-1 text-right font-mono tabular-nums text-ink">{result.currency} {figure(p.value)}</td>
                  <td className="px-3 py-1 text-right"><BasisChip basis={p.basis} source={p.source} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <Differences rows={[...result.differences, ...result.not_stored]} />
        {result.imports.length > 0 && <div className="border-t border-border-soft"><PriceFiles files={result.imports} /></div>}
      </Frame>
    );
  }
  // A file just loaded, or just withdrawn.
  if (result.withdrawn) {
    return (
      <Frame testid="price-history-card" title="History file withdrawn" chips={<span className="chip text-ink-muted">record kept</span>}>
        <PriceFiles files={[result as PriceFile]} />
        <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
          {result.instruments.map((r: any) => <span key={r.symbol} className="chip font-mono tabular-nums text-ink-muted">{r.symbol} · {r.points} · {span(r.first, r.last)}</span>)}
        </div>
      </Frame>
    );
  }
  return (
    <Frame testid="price-history-card" title="History loaded from a file"
      chips={<><span className="chip text-warn">from a file</span><span className="chip text-ink-muted">values nothing · fills nothing</span></>}>
      <div className="px-3 py-2"><CountChips counts={result.counts} /></div>
      <AddedTable rows={result.instruments} />
      <Differences rows={result.differences} />
      <div className="border-t border-border-soft"><PriceFiles files={[result as PriceFile]} /></div>
    </Frame>
  );
}
