"use client";

import { reviewDay } from "./ReviewsCard";

// India (B-445): the scheme screen. Measures from real history, recorded disclosures and recorded limits. Figures and
// chips only: a reason or a document is a chip's title, and nothing is scored or ranked.

const pct = (v: number | null | undefined, signed = false) => (v == null ? "—" : `${signed && v > 0 ? "+" : ""}${(v * 100).toFixed(1)}%`);

const BUCKETS: Record<string, string> = {
  large: "Large cap", mid: "Mid cap", small: "Small cap", international: "International", equity: "All equity", debt: "Debt",
  cash: "Cash", other: "Other",
};
const BOUND: Record<string, string> = { min: "at least", max: "at most" };
const STATE: Record<string, [string, string]> = {
  within: ["within", "text-ok"], below: ["below", "text-crit"], above: ["above", "text-crit"], not_stated: ["not stated", "text-warn"],
};

const Chip = ({ children, tone = "text-ink-muted", title, testid }: { children: React.ReactNode; tone?: string; title?: string; testid?: string }) => (
  <span className={`chip ${tone}`} title={title} data-testid={testid}>{children}</span>
);

const NotAssessed = ({ reason }: { reason?: string | null }) => <Chip title={reason ?? undefined}>not assessed</Chip>;

function Section({ title, testid, chips, children }: { title: string; testid: string; chips?: React.ReactNode; children?: React.ReactNode }) {
  return (
    <div className="border-t border-border-soft px-3 py-2" data-testid={testid}>
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="tile-label mr-auto">{title}</span>
        {chips}
      </div>
      {children}
    </div>
  );
}

function Figure({ value, under, tone = "text-ink", title }: { value: string; under?: string; tone?: string; title?: string }) {
  return (
    <div title={title}>
      <div className={`font-mono text-xs tabular-nums ${tone}`}>{value}</div>
      {under && <div className="font-mono text-[10px] tabular-nums text-ink-muted">{under}</div>}
    </div>
  );
}

const span = (m: any) => (m.from_on ? `${reviewDay(m.from_on)} to ${reviewDay(m.to_on)}` : undefined);

const ROWS: [string, (w: any) => React.ReactNode][] = [
  ["Rolling, median a year", (w) => w.rolling.assessed
    ? <Figure value={pct(w.rolling.median)} under={`${pct(w.rolling.low)} to ${pct(w.rolling.high)}`} title={span(w.rolling)} />
    : <NotAssessed reason={w.rolling.reason} />],
  ["Windows · below zero", (w) => w.rolling.assessed
    ? <Figure value={`${w.rolling.windows} · ${w.rolling.negative}`} under={w.rolling.possible > w.rolling.windows ? `${w.rolling.possible - w.rolling.windows} not held` : undefined} />
    : <Figure value={String(w.rolling.windows)} tone="text-ink-muted" />],
  ["Latest window", (w) => w.rolling.assessed
    ? <Figure value={pct(w.rolling.latest.return)} under={reviewDay(w.rolling.latest.to_on)} title={span(w.rolling.latest)} />
    : <span className="text-ink-muted">—</span>],
  ["Ahead of reference", (w) => {
    const a = w.rolling.against;
    if (!w.rolling.assessed || !a) return <span className="text-ink-muted">—</span>;
    return a.assessed
      ? <Figure value={`${a.ahead} of ${a.windows}`} under={`${pct(a.median)} · ref ${pct(a.reference_median)}`} title="Medians over the windows both cover" />
      : <NotAssessed reason={a.reason} />;
  }],
  ["Deepest fall", (w) => w.drawdown.assessed
    ? <Figure value={pct(w.drawdown.depth)} tone={w.drawdown.depth < 0 && !w.drawdown.recovered_on ? "text-warn" : "text-ink"}
        under={w.drawdown.trough_on ? (w.drawdown.recovered_on ? `back ${reviewDay(w.drawdown.recovered_on)}` : "not recovered") : undefined}
        title={w.drawdown.trough_on ? `${reviewDay(w.drawdown.peak_on)} to ${reviewDay(w.drawdown.trough_on)}, ${w.drawdown.dates} dates` : `${w.drawdown.dates} dates`} />
    : <NotAssessed reason={w.drawdown.reason} />],
  ["Month-end fall · ref", (w) => w.drawdown.assessed
    ? <Figure value={`${pct(w.drawdown.month_end)} · ${pct(w.drawdown.reference_month_end)}`} title={w.drawdown.reference_reason ?? span(w.drawdown)} />
    : <span className="text-ink-muted">—</span>],
  ["Downside capture", (w) => w.capture.assessed
    ? <Figure value={pct(w.capture.capture)} under={`${w.capture.down_months} falling months`}
        title={`Mean falling month ${pct(w.capture.scheme_down)} against ${pct(w.capture.reference_down)}, ${span(w.capture)}`} />
    : <NotAssessed reason={w.capture.reason} />],
  ["Manager", (w) => w.predates_manager == null
    ? <span className="text-ink-muted">—</span>
    : w.predates_manager
      ? <Chip tone="text-warn" testid="scheme-screen-tenure" title={w.rolling.assessed && w.rolling.under_manager != null ? `${w.rolling.under_manager} of ${w.rolling.windows} rolling windows start under this manager` : undefined}>before manager</Chip>
      : <Chip>this manager</Chip>],
];

function Windows({ windows }: { windows: any[] }) {
  return (
    <div className="overflow-x-auto border-t border-border-soft">
      <table className="w-full text-xs" data-testid="scheme-screen-windows">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            <th className="px-3 py-1.5 font-medium">Measure</th>
            {windows.map((w) => <th key={w.years} className="px-3 py-1.5 text-right font-medium">{w.years} year{w.years > 1 ? "s" : ""}</th>)}
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {ROWS.map(([label, cell]) => (
            <tr key={label}>
              <td className="px-3 py-1.5 text-ink-muted">{label}</td>
              {windows.map((w) => <td key={w.years} className="px-3 py-1.5 text-right align-top">{cell(w)}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Drift({ drift }: { drift: any }) {
  const holdings = drift.holdings;
  return (
    <Section title="Style against recorded limits" testid="scheme-screen-drift" chips={
      <>
        {drift.as_of && <Chip title={drift.document}>disclosed {reviewDay(drift.as_of)}</Chip>}
        {drift.limits_as_of && <Chip title={drift.limits_document}>limits {reviewDay(drift.limits_as_of)}</Chip>}
        {drift.outside.length > 0 && <Chip tone="text-crit" testid="scheme-screen-outside">{drift.outside.length} outside</Chip>}
        {!drift.assessed && <NotAssessed reason={drift.reason} />}
      </>
    }>
      {drift.limits.length > 0 && (
        <div className="mt-1.5 space-y-1">
          {drift.limits.map((x: any) => {
            const [word, tone] = STATE[x.state] ?? [x.state, "text-ink-muted"];
            const run = drift.outside.find((o: any) => o.bucket === x.bucket && o.bound === x.bound);
            return (
              <div key={`${x.bucket}-${x.bound}`} className="flex flex-wrap items-center gap-1.5">
                <span className="mr-auto text-xs text-ink-muted">{BUCKETS[x.bucket]} {BOUND[x.bound]} {pct(x.limit)}</span>
                <span className="font-mono text-xs tabular-nums text-ink">{pct(x.share)}</span>
                <Chip tone={tone}>{word}</Chip>
                {run && run.since !== run.as_of && <Chip tone="text-crit">since {reviewDay(run.since)}</Chip>}
              </div>
            );
          })}
        </div>
      )}
      {drift.split && (
        <div className="mt-1.5 flex flex-wrap gap-1.5">
          {Object.entries(drift.split as Record<string, number>).map(([k, v]) => <Chip key={k}>{BUCKETS[k] ?? k} {pct(v)}</Chip>)}
          {drift.disclosures.length > 1 && (
            <Chip title={drift.disclosures.map((d: any) => `${d.as_of}: ${Object.entries(d.split as Record<string, number>).map(([k, v]) => `${BUCKETS[k] ?? k} ${pct(v)}`).join(", ")}`).join("\n")}>
              {drift.disclosures.length} disclosures
            </Chip>
          )}
        </div>
      )}
      {holdings && (
        <div className="mt-1.5">
          <div className="flex flex-wrap gap-1.5">
            <Chip title={holdings.document}>{holdings.listed.length} holdings · {pct(holdings.listed_share)} · {reviewDay(holdings.as_of)}</Chip>
            {holdings.previous_as_of && <Chip>compared with {reviewDay(holdings.previous_as_of)}</Chip>}
            {holdings.not_in_list_now.map((h: any) => <Chip key={h.name} tone="text-warn" title="In the earlier list, not in this one">{h.name} off the list</Chip>)}
          </div>
          <div className="mt-1 grid grid-cols-1 gap-x-4 sm:grid-cols-2">
            {holdings.listed.slice(0, 10).map((h: any) => (
              <div key={h.name} className="flex items-center gap-1.5 py-0.5" title={h.isin ?? undefined}>
                <span className="mr-auto min-w-0 truncate text-xs text-ink-muted">{h.name}</span>
                {h.new && <Chip tone="text-warn">new</Chip>}
                {h.change != null && h.change !== 0 && <span className="font-mono text-[10px] tabular-nums text-ink-muted">{pct(h.change, true)}</span>}
                <span className="font-mono text-xs tabular-nums text-ink">{pct(h.weight)}</span>
              </div>
            ))}
          </div>
          {holdings.listed.length > 10 && <Chip>+{holdings.listed.length - 10} more</Chip>}
        </div>
      )}
    </Section>
  );
}

function ScreenList({ result }: { result: any }) {
  const rows: any[] = result.schemes ?? [];
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="scheme-screen-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Scheme screen</div>
        <div className="flex flex-wrap gap-1.5">
          <Chip>{rows.length} schemes</Chip>
          <Chip>{result.with_history ?? 0} with history</Chip>
          {result.outside > 0 && <Chip tone="text-crit">{result.outside} outside a limit</Chip>}
          <Chip title={result.note}>not ranked</Chip>
        </div>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs" data-testid="scheme-screen-list">
          <thead>
            <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
              <th className="px-3 py-1.5 font-medium">Scheme</th>
              <th className="px-3 py-1.5 text-right font-medium">Month-ends</th>
              <th className="px-3 py-1.5 font-medium">Rolling read</th>
              <th className="px-3 py-1.5 font-medium">Reference</th>
              <th className="px-3 py-1.5 font-medium">Manager since</th>
              <th className="px-3 py-1.5 text-right font-medium">Expense</th>
              <th className="px-3 py-1.5 font-medium">Portfolio</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {rows.map((s) => (
              <tr key={s.symbol} data-testid="scheme-screen-row" title={s.name}>
                <td className="px-3 py-1.5 font-mono text-ink">{s.symbol}</td>
                <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink-muted" title={s.first ? `${reviewDay(s.first)} to ${reviewDay(s.last)}` : undefined}>{s.month_ends}</td>
                <td className="px-3 py-1.5">
                  <div className="flex flex-wrap gap-1">
                    {s.rolling_years.length ? s.rolling_years.map((y: number) => <Chip key={y}>{y}y</Chip>) : <NotAssessed reason="too little real history" />}
                  </div>
                </td>
                <td className="px-3 py-1.5 font-mono text-ink-muted">{s.reference ?? "none named"}</td>
                <td className="px-3 py-1.5 text-ink-muted" title={s.manager ?? undefined}>{s.manager_since ? reviewDay(s.manager_since) : "—"}</td>
                <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink-muted">{s.ter_pct == null ? "—" : `${s.ter_pct}%`}</td>
                <td className="px-3 py-1.5">
                  <div className="flex flex-wrap gap-1">
                    {s.portfolio_as_of ? <Chip>{reviewDay(s.portfolio_as_of)}</Chip> : <span className="text-ink-muted">—</span>}
                    {s.outside > 0 && <Chip tone="text-crit">{s.outside} outside</Chip>}
                    {s.inflow_status === "suspended" && <Chip tone="text-crit">inflows suspended</Chip>}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function SchemeScreenCard({ result }: { result: any }) {
  if (Array.isArray(result.schemes)) return <ScreenList result={result} />;
  const h = result.history, ref = result.reference, manager = result.manager, expense = result.expense, capacity = result.capacity;
  const sources = Object.entries((h.sources ?? {}) as Record<string, number>).map(([k, n]) => `${k}: ${n}`).join("\n");
  const files = (h.files ?? []).map((f: any) => `${f.file_name ?? "rows"}: ${f.source_note} (${f.loaded_by}, ${f.loaded_on})`).join("\n");
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="scheme-screen-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="min-w-0">
          <div className="truncate text-sm font-medium text-ink">Scheme screen · {result.name}</div>
          <div className="font-mono text-xs text-ink-muted">{result.symbol}</div>
        </div>
        <div className="flex flex-wrap gap-1.5">
          <Chip title={result.note}>measures only</Chip>
          <Chip title={(result.method ?? []).join("\n")}>price return</Chip>
        </div>
      </div>
      <div className="flex flex-wrap gap-1.5 px-3 py-2">
        {h.month_ends
          ? <Chip title={sources || undefined}>{h.month_ends} month-ends · {reviewDay(h.first)} to {reviewDay(h.last)}</Chip>
          : <Chip tone="text-warn">no month-end held</Chip>}
        {h.fetched > 0 && <Chip tone="text-ok" title={sources}>{h.fetched} fetched</Chip>}
        {h.from_file > 0 && <Chip tone="text-warn" title={files}>{h.from_file} from a file</Chip>}
        {h.months_missing > 0 && <Chip tone="text-warn" title={(h.missing ?? []).join(", ")}>{h.months_missing} months not held</Chip>}
        {h.differences > 0 && <Chip tone="text-warn" title="The fetched price is used">{h.differences} file differences</Chip>}
        {h.stale && <Chip tone="text-warn">latest {reviewDay(h.latest_on)}</Chip>}
        <Chip testid="scheme-screen-reference" tone={ref ? "text-ink-muted" : "text-warn"}
          title={ref ? `${ref.name}. ${ref.document} (${ref.as_of}). ${ref.month_ends} month-ends held` : undefined}>
          {ref ? `reference ${ref.symbol}` : "no reference named"}
        </Chip>
        {result.document_benchmark && <Chip title="No index series is held">document benchmark: {result.document_benchmark}</Chip>}
      </div>
      <Windows windows={result.windows ?? []} />
      <Section title="Manager" testid="scheme-screen-manager" chips={
        <>
          {manager.recorded
            ? <Chip title={manager.document}>{manager.name}{manager.since ? ` · since ${reviewDay(manager.since)} · ${manager.years} years` : ""}</Chip>
            : <NotAssessed reason={manager.reason} />}
          {manager.recorded && !manager.since && <Chip tone="text-warn">start not recorded</Chip>}
          {manager.history.length > 1 && (
            <Chip tone="text-warn" title={manager.history.map((m: any) => `${m.name}${m.since ? ` since ${m.since}` : ""} (${m.as_of})`).join("\n")}>
              {manager.history.length} managers on file
            </Chip>
          )}
        </>
      } />
      <Section title="Expense ratio" testid="scheme-screen-expense" chips={
        <>
          {expense.series.slice(-6).map((r: any) => <Chip key={r.as_of} title={r.document}>{r.ter_pct}% · {reviewDay(r.as_of)}</Chip>)}
          {expense.assessed
            ? <Chip tone={expense.change_points > 0 ? "text-warn" : "text-ink-muted"}>{expense.change_points > 0 ? "+" : ""}{expense.change_points} points</Chip>
            : <NotAssessed reason={expense.reason} />}
        </>
      } />
      <Section title="Assets and inflows" testid="scheme-screen-capacity" chips={
        <>
          {capacity.aum.slice(-4).map((a: any) => <Chip key={a.on} title={a.document}>{a.shown} · {reviewDay(a.on)}</Chip>)}
          {capacity.aum_change != null ? <Chip>{pct(capacity.aum_change, true)}</Chip> : <NotAssessed reason={capacity.aum_reason} />}
          {capacity.inflow_status
            ? <Chip tone={capacity.inflow_status === "open" ? "text-ink-muted" : capacity.inflow_status === "suspended" ? "text-crit" : "text-warn"}
                title={capacity.inflows.map((i: any) => `${i.as_of}: ${i.status}${i.note ? `, ${i.note}` : ""} (${i.document})`).join("\n")}>
                inflows {capacity.inflow_status}
              </Chip>
            : <Chip>inflows not recorded</Chip>}
          <Chip title={capacity.limit}>no capacity figure</Chip>
        </>
      } />
      <Drift drift={result.drift} />
      {(result.not_modelled ?? []).length > 0 && (
        <div className="border-t border-border-soft px-3 py-2"><Chip title={result.not_modelled.join("\n")}>{result.not_modelled.length} not modelled</Chip></div>
      )}
    </div>
  );
}
