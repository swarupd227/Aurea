import { firmLocale, money } from "@/lib/format";
import { CAUSE_TEXT, KIND_TEXT, figure, type ReconBreak } from "./ReconciliationCard";

export interface FileReference {
  reference: string;
  state: "compared" | "outside" | "older" | "replaced" | "waiting";
  reason: string | null;
  lines: number;
  account: string | null;
  household: string | null;
  matched_by: string | null;
  kind: string | null;
}

export interface OutsideLine {
  row: number;
  reference: string;
  isin: string;
  name: string | null;
  units: number;
  value: number | null;
  holder: string | null;
  held_away: "on_file" | "offer" | "needs_value";
}

export interface FileAccount {
  account_id: string;
  account: string;
  household: string | null;
  compared: number;
  matched: number;
  not_comparable: { symbol: string; isin: string | null; reason: string; reason_text: string; references: string[] }[];
}

export interface StatementFileFull {
  id: string;
  kind_label: string;
  source_label: string;
  as_of: string;
  age_days: number;
  document: string;
  lines_read: number;
  refused: { row: number; reason: string; account: string | null }[];
  references: FileReference[];
  outside: OutsideLine[];
  accounts: FileAccount[];
}

const STATE: Record<string, { text: string; tone: string }> = {
  compared: { text: "compared", tone: "text-ink" },
  outside: { text: "outside the book", tone: "text-warn" },
  older: { text: "older, not compared", tone: "text-warn" },
  replaced: { text: "replaced by a newer", tone: "text-ink-muted" },
  waiting: { text: "at next recheck", tone: "text-ink-muted" },
};

const n = (v: number) => v.toLocaleString(firmLocale(), { maximumFractionDigits: 6 });

function Figure({ label, value, tone = "text-ink" }: { label: string; value: string | number; tone?: string }) {
  return (
    <div>
      <div className="text-[10px] uppercase tracking-wide text-ink-muted">{label}</div>
      <div className={`font-mono text-xl tabular-nums ${tone}`}>{value}</div>
    </div>
  );
}

/** The breaks a file opened, each folio's or demat's units beside the account's total. */
export function FileBreaks({ rows }: { rows: ReconBreak[] }) {
  if (rows.length === 0) return null;
  return (
    <div className="overflow-x-auto border-t border-border-soft" data-testid="statement-file-breaks">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            <th className="px-3 py-1.5 font-medium">Break</th>
            <th className="px-3 py-1.5 text-right font-medium">Book · statement</th>
            <th className="px-3 py-1.5 font-medium">Likely cause</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((b) => {
            const f = figure(b);
            return (
              <tr key={b.id}>
                <td className="px-3 py-1.5">
                  <div className="text-ink">{b.symbol ?? "Cash"} <span className="text-xs text-ink-muted">{KIND_TEXT[b.kind]}</span></div>
                  <div className="text-xs text-ink-muted">{b.household ? `${b.household} · ` : ""}{b.account}</div>
                  {b.references?.map((r) => (
                    <div key={r.reference} className="font-mono text-xs tabular-nums text-ink-muted">{r.reference} · {n(r.units)} · {r.as_of}</div>
                  ))}
                </td>
                <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink-muted">
                  {f.book} · {f.custodian} <span className={b.status === "explained" || b.status === "dismissed" ? "text-ink-muted" : "text-crit"}>{f.diff}</span>
                </td>
                <td className="px-3 py-1.5">
                  <span className="chip text-ink-muted">{CAUSE_TEXT[b.cause] ?? b.cause}</span>
                  {b.evidence?.nav_date && <span className="chip ml-1 tabular-nums text-ink-muted">NAV {b.evidence.nav_date}</span>}
                  {b.evidence?.expected_on && <span className="chip ml-1 tabular-nums text-ink-muted">expected {b.evidence.expected_on}</span>}
                  {b.status !== "open" && <span className="chip ml-1 text-ink-muted">{b.status}</span>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** One loaded file: what was read, which account each folio or demat is, what is outside the book and what could not be compared.
 * `onAsk`, in the work pane, hands a line to the conversation, where recording it waits on a Confirm card. */
export function StatementFileBody({ file, breaks, onAsk }: { file: StatementFileFull; breaks: ReconBreak[]; onAsk?: (sentence: string) => void }) {
  const compared = file.accounts.reduce((s, a) => s + a.compared, 0);
  const matched = file.accounts.reduce((s, a) => s + a.matched, 0);
  const uncovered = file.accounts.reduce((s, a) => s + a.not_comparable.length, 0);
  const open = breaks.filter((b) => b.status === "open" || b.status === "escalated").length;
  return (
    <>
      <div className="flex flex-wrap gap-x-8 gap-y-2 px-3 py-3" data-testid="statement-file-figures">
        <Figure label="Lines read" value={file.lines_read} />
        <Figure label="Matched" value={`${matched} / ${compared}`} />
        <Figure label="Open breaks" value={open} tone={open ? "text-crit" : "text-ink"} />
        <Figure label="Not comparable" value={uncovered} tone={uncovered ? "text-warn" : "text-ink"} />
        <Figure label="Outside the book" value={file.outside.length} tone={file.outside.length ? "text-warn" : "text-ink"} />
        <Figure label="Rows refused" value={file.refused.length} tone={file.refused.length ? "text-crit" : "text-ink"} />
      </div>
      <div className="divide-y divide-border-soft border-t border-border-soft" data-testid="statement-file-references">
        {file.references.map((r) => (
          <div key={r.reference} className="flex flex-wrap items-center justify-between gap-2 px-3 py-1.5">
            <div className="min-w-0">
              <span className="font-mono text-xs text-ink">{r.reference}</span>
              <span className="ml-2 text-xs text-ink-muted">{r.account ? `${r.household ? `${r.household} · ` : ""}${r.account}` : ""}</span>
            </div>
            <div className="flex flex-wrap gap-1.5">
              <span className="chip tabular-nums text-ink-muted">{r.lines} line{r.lines === 1 ? "" : "s"}</span>
              {r.matched_by && <span className="chip text-ink-muted">{r.matched_by}</span>}
              <span className={`chip ${STATE[r.state]?.tone ?? "text-ink-muted"}`} title={r.reason ?? undefined}>{STATE[r.state]?.text ?? r.state}</span>
            </div>
          </div>
        ))}
      </div>
      <FileBreaks rows={breaks} />
      {file.outside.length > 0 && (
        <div className="divide-y divide-border-soft border-t border-border-soft" data-testid="statement-file-outside">
          {file.outside.map((l) => (
            <div key={l.row} className="flex flex-wrap items-center justify-between gap-2 px-3 py-1.5">
              <div className="min-w-0">
                <div className="text-xs text-ink">{l.name ?? l.isin}</div>
                <div className="font-mono text-xs tabular-nums text-ink-muted">{l.reference} · {l.isin} · {n(l.units)}{l.value !== null ? ` · ${money(l.value, "INR")}` : ""}</div>
              </div>
              {l.held_away === "on_file" ? <span className="chip text-ink-muted">held elsewhere, on file</span>
                : l.held_away === "needs_value" ? <span className="chip text-ink-muted">no value on the line</span>
                : onAsk ? (
                  <button className="btn-outline text-xs" data-testid="statement-file-held-away"
                    onClick={() => onAsk(
                      `Record as held elsewhere, once I name the client and the institution: ${l.name ?? l.isin}, ISIN ${l.isin}, folio or demat ${l.reference}, `
                      + `${l.units} units, value ${l.value} as at ${file.as_of}${l.holder ? `, holder ${l.holder}` : ""}, from "${file.document}".`)}>
                    Record held elsewhere
                  </button>
                ) : <span className="chip text-warn">can be recorded as held elsewhere</span>}
            </div>
          ))}
        </div>
      )}
      {uncovered > 0 && (
        <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2" data-testid="statement-file-not-comparable">
          {file.accounts.flatMap((a) => a.not_comparable.map((x) => (
            <span key={`${a.account_id}-${x.symbol}`} className="chip text-warn" title={`${a.account} · ${x.reason_text}`}>{x.symbol} · {x.reason.replace(/_/g, " ")}</span>
          )))}
        </div>
      )}
      {file.refused.length > 0 && (
        <div className="divide-y divide-border-soft border-t border-border-soft" data-testid="statement-file-refused">
          {file.refused.map((r) => (
            <div key={`${r.row}-${r.reason}`} className="flex flex-wrap gap-1.5 px-3 py-1.5">
              <span className="chip tabular-nums text-crit">row {r.row}</span>
              {r.account && <span className="chip font-mono text-ink-muted">{r.account}</span>}
              <span className="chip text-ink-muted">{r.reason}</span>
            </div>
          ))}
        </div>
      )}
    </>
  );
}

export function StatementFileCard({ result }: { result: any }) {
  if (result.linked) {
    const k = result.linked;
    return (
      <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="statement-reference-card">
        <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
          <span className="chip font-mono text-ink">{k.reference}</span>
          <span className="text-ink-muted">→</span>
          <span className="chip text-ink">{k.household ? `${k.household} · ` : ""}{k.account}</span>
          <span className="chip text-ink-muted">{k.kind}</span>
          {k.moved_from && <span className="chip text-warn">taken off {k.moved_from}</span>}
        </div>
        <FileBreaks rows={result.breaks_rows ?? []} />
      </div>
    );
  }
  if (result.expected) {
    const e = result.expected;
    return (
      <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="statement-expected-card">
        <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
          <span className="chip font-mono text-ink">{e.confirmation}</span>
          <span className="chip tabular-nums text-ink-muted">{e.side} {n(e.units)} {e.symbol}</span>
          <span className="chip text-ink-muted">{e.account}</span>
          <span className="chip tabular-nums text-ink">expected {e.expected_on}</span>
        </div>
        <FileBreaks rows={result.breaks_rows ?? []} />
      </div>
    );
  }
  if (result.recorded_change) {
    const t = result.tolerances;
    return (
      <div className="flex flex-wrap items-center gap-1.5 rounded-lg border border-border bg-surface px-3 py-2" data-testid="recon-tolerances-card">
        <span className="chip tabular-nums text-ink">{t.units} units</span>
        <span className="chip tabular-nums text-ink">{t.paise} paise</span>
        {t.recorded && <span className="chip text-ink-muted">{t.recorded.by} · {t.recorded.on}</span>}
      </div>
    );
  }
  const file: StatementFileFull | null = result.file;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="statement-file-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">{file ? file.kind_label : "Statement files"}</div>
        <div className="flex flex-wrap gap-1.5">
          {file ? (
            <>
              <span className="chip text-ink-muted">{file.source_label}</span>
              <span className="chip tabular-nums text-ink-muted">as at {file.as_of}</span>
            </>
          ) : <span className="chip text-ink-muted">{result.applies === false ? "Indian firms" : "none loaded"}</span>}
        </div>
      </div>
      {file && <StatementFileBody file={file} breaks={result.breaks_rows ?? []} />}
    </div>
  );
}
