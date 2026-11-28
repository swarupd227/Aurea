"use client";

import { reviewDay } from "./ReviewsCard";

// India (B-446): the research file and its watch. What research recorded, each trigger's clock and what was decided.
// Fields, figures and chips only; the evidence is shown as recorded, with its report and date.

const SHELF: Record<string, [string, string]> = {
  approved: ["approved", "text-ok"], watch: ["watch", "text-warn"], closed: ["closed", "text-crit"], not_reviewed: ["no shelf decision", "text-ink-muted"],
};
const READING: Record<string, [string, string]> = {
  firing: ["firing", "text-crit"], clear: ["clear", "text-ok"], not_assessed: ["not assessed", "text-warn"],
};

const Chip = ({ children, tone = "text-ink-muted", title, testid }: { children: React.ReactNode; tone?: string; title?: string; testid?: string }) => (
  <span className={`chip ${tone}`} title={title} data-testid={testid}>{children}</span>
);

const evidenceTitle = (items: any[]) => items.map((e) => `${e.finding} (${e.source}, ${e.as_of})`).join("\n");

export function ShelfChip({ status }: { status: string }) {
  const [word, tone] = SHELF[status] ?? [status, "text-ink-muted"];
  return <Chip tone={tone}>{word}</Chip>;
}

function Head({ children }: { children: string[] }) {
  return (
    <thead>
      <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
        {children.map((h) => <th key={h} className="px-3 py-1.5 font-medium">{h}</th>)}
      </tr>
    </thead>
  );
}

function Part({ title, testid, children }: { title: string; testid: string; children: React.ReactNode }) {
  return (
    <div className="border-t border-border-soft py-2" data-testid={testid}>
      <div className="tile-label px-3">{title}</div>
      {children}
    </div>
  );
}

function Items({ items, withScheme }: { items: any[]; withScheme?: boolean }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs" data-testid="research-watch-items">
        <Head>{[...(withScheme ? ["Scheme"] : []), "Trigger", "Raised", "Decide by", "Age", "Where it stands"]}</Head>
        <tbody className="divide-y divide-border-soft">
          {items.map((i) => (
            <tr key={i.id} data-testid="research-watch-item">
              {withScheme && <td className="px-3 py-1.5 align-top font-mono text-ink" title={i.name}>{i.symbol}</td>}
              <td className="px-3 py-1.5 align-top">
                <div className="text-ink">{i.kind_label}</div>
                <div className="text-ink-muted">{i.finding}</div>
                {i.cleared_on && <Chip tone="text-warn">not shown since {reviewDay(i.cleared_on)}</Chip>}
              </td>
              <td className="px-3 py-1.5 align-top font-mono tabular-nums text-ink-muted">{reviewDay(i.raised_on)}</td>
              <td className="px-3 py-1.5 align-top font-mono tabular-nums text-ink-muted">{reviewDay(i.due_on)}</td>
              <td className="px-3 py-1.5 align-top font-mono tabular-nums text-ink-muted">{i.age_days} d</td>
              <td className="px-3 py-1.5 align-top">
                {i.state === "open"
                  ? <Chip tone={i.past_clock ? "text-crit" : "text-warn"} testid="research-clock">{i.past_clock ? `${i.days_past} d past clock` : "open"}</Chip>
                  : (
                    <div className="flex flex-col items-start gap-1">
                      <Chip tone={i.state === "exit" ? "text-crit" : i.state === "watch" ? "text-warn" : "text-ok"}
                        title={`${i.disposition.by}, ${i.disposition.on}`}>{i.state_label} · {reviewDay(i.disposition.on)}</Chip>
                      <span className="text-ink-muted">{i.disposition.reason}</span>
                      {i.within_clock === false && <Chip tone="text-crit">after the clock</Chip>}
                    </div>
                  )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Overview({ result }: { result: any }) {
  const schemes: any[] = result.schemes ?? [];
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="research-file-card">
      <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
        <div className="text-sm font-medium text-ink">Research file and watch</div>
        <div className="flex flex-wrap gap-1.5">
          <Chip>{result.held ?? 0} held schemes</Chip>
          {result.held_without_thesis > 0 && <Chip tone="text-warn">{result.held_without_thesis} with no file</Chip>}
          {result.reviews_past > 0 && <Chip tone="text-crit">{result.reviews_past} reviews past due</Chip>}
          <Chip tone={result.open ? "text-warn" : "text-ink-muted"} testid="research-open">{result.open ?? 0} triggers open</Chip>
          {result.past_clock > 0 && <Chip tone="text-crit">{result.past_clock} past clock</Chip>}
          {result.exiting > 0 && <Chip tone="text-crit">{result.exiting} being exited</Chip>}
        </div>
      </div>
      {(result.segments ?? []).length > 0 && (
        <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2" data-testid="research-segments">
          {result.segments.map((c: any) => (
            <Chip key={c.segment} tone="text-ink" title={evidenceTitle(c.evidence)}>
              {c.segment_label}: {c.choice_label.toLowerCase()} · {c.evidence[0].source} · {reviewDay(c.evidence[0].as_of)}
            </Chip>
          ))}
        </div>
      )}
      {(result.watch ?? []).length > 0 && <Part title="Waiting to be decided" testid="research-waiting"><Items items={result.watch} withScheme /></Part>}
      {schemes.length > 0 && (
        <div className="overflow-x-auto border-t border-border-soft">
          <table className="w-full text-xs" data-testid="research-schemes">
            <Head>{["Scheme", "File", "Choice", "Review due", "Triggers", "Shelf"]}</Head>
            <tbody className="divide-y divide-border-soft">
              {schemes.map((s) => (
                <tr key={s.symbol} data-testid="research-scheme-row" title={s.name}>
                  <td className="px-3 py-1.5">
                    <span className="font-mono text-ink">{s.symbol}</span>
                    <span className="ml-1.5 text-ink-muted">{s.holdings ? `${s.holdings} holdings` : "not held"}</span>
                  </td>
                  <td className="px-3 py-1.5">
                    {s.thesis ? <Chip tone="text-ink">v{s.version} · {s.role} · {s.segment}</Chip> : <Chip tone="text-warn">none on file</Chip>}
                  </td>
                  <td className="px-3 py-1.5 text-ink-muted">{s.choice ?? "—"}</td>
                  <td className={`px-3 py-1.5 font-mono tabular-nums ${s.review_past ? "text-crit" : "text-ink-muted"}`}>{s.review_due ? reviewDay(s.review_due) : "—"}</td>
                  <td className="px-3 py-1.5">
                    <div className="flex flex-wrap gap-1">
                      {s.open > 0 ? <Chip tone={s.past_clock ? "text-crit" : "text-warn"}>{s.open} open</Chip> : <span className="text-ink-muted">{s.triggers || "—"}</span>}
                    </div>
                  </td>
                  <td className="px-3 py-1.5">
                    <div className="flex flex-wrap gap-1"><ShelfChip status={s.shelf_status} />{s.under_exit && <Chip tone="text-crit">exit</Chip>}</div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function Field({ label, value }: { label: string; value: string | null | undefined }) {
  if (!value) return null;
  return (
    <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-[8rem_1fr]">
      <dt className="tile-label">{label}</dt>
      <dd className="text-xs text-ink">{value}</dd>
    </div>
  );
}

function Evidence({ items }: { items: any[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs" data-testid="research-evidence">
        <Head>{["Report or note", "Dated", "Finding as recorded"]}</Head>
        <tbody className="divide-y divide-border-soft">
          {items.map((e, n) => (
            <tr key={n}>
              <td className="px-3 py-1.5 align-top text-ink">{e.source}</td>
              <td className="px-3 py-1.5 align-top font-mono tabular-nums text-ink-muted">{reviewDay(e.as_of)}</td>
              <td className="px-3 py-1.5 align-top text-ink">{e.finding}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Scheme({ result }: { result: any }) {
  const t = result.thesis;
  const rests = t?.rests_on_segment;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="research-file-card">
      <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
        <div className="min-w-0">
          <div className="truncate text-sm font-medium text-ink">Research file · {result.name}</div>
          <div className="font-mono text-xs text-ink-muted">{result.symbol}</div>
        </div>
        <div className="flex flex-wrap gap-1.5">
          <ShelfChip status={result.shelf.status} />
          <Chip>{result.holdings} holdings</Chip>
          {result.under_exit && <Chip tone="text-crit">being exited</Chip>}
          {result.open > 0 && <Chip tone={result.past_clock ? "text-crit" : "text-warn"}>{result.open} open</Chip>}
        </div>
      </div>
      {!t ? (
        <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
          <Chip tone="text-warn" testid="research-none">no research file on file</Chip>
          <Chip>not the same as never researched</Chip>
        </div>
      ) : (
        <>
          <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2" data-testid="research-thesis-chips">
            <Chip tone="text-ink">{t.choice_label}</Chip>
            <Chip>{t.role_label} · {t.segment_label}</Chip>
            <Chip title={`${t.recorded_by}${t.document ? `, ${t.document}` : ""}`}>v{t.version} · {reviewDay(t.written_on)}</Chip>
            <Chip tone={t.review_past ? "text-crit" : "text-ink-muted"}>review {reviewDay(t.review_due)}{t.review_past ? " past" : ""}</Chip>
            <Chip>decide within {t.clock_days} d</Chip>
            {result.differs_from_segment && <Chip tone="text-warn">segment recorded {result.segment_choice.choice_label.toLowerCase()}</Chip>}
          </div>
          <dl className="space-y-1 border-t border-border-soft px-3 py-2" data-testid="research-thesis">
            <Field label="Why held" value={t.why} />
            <Field label="What would end it" value={t.would_end} />
            <Field label="Risks" value={t.risks} />
          </dl>
          {t.evidence.length > 0 && <Part title="Evidence" testid="research-own-evidence"><Evidence items={t.evidence} /></Part>}
          {rests && <Part title={`Rests on the segment choice of ${reviewDay(rests.recorded_on)}`} testid="research-segment-evidence"><Evidence items={rests.evidence} /></Part>}
          <Part title="Watch triggers" testid="research-triggers">
            <div className="mt-1 space-y-1 px-3">
              {t.triggers.map((x: any) => {
                const [word, tone] = READING[x.state] ?? [x.state, "text-ink-muted"];
                return (
                  <div key={x.label} className="flex flex-wrap items-center gap-1.5" title={x.said ?? undefined}>
                    <span className="mr-auto text-xs text-ink-muted">{x.label}</span>
                    <Chip tone={tone} testid="research-trigger-state">{word}</Chip>
                  </div>
                );
              })}
            </div>
          </Part>
        </>
      )}
      {result.items.length > 0 && <Part title="Raised" testid="research-raised"><Items items={result.items} /></Part>}
      <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
        {result.history.length > 1 && <Chip title={result.history.map((h: any) => `v${h.version} ${h.choice}, ${h.written_on}, ${h.recorded_by}`).join("\n")}>{result.history.length} versions</Chip>}
        <Chip title={result.note}>findings as recorded</Chip>
        <Chip title={(result.not_modelled ?? []).join("\n")}>{(result.not_modelled ?? []).length} not modelled</Chip>
      </div>
    </div>
  );
}

export function ResearchFileCard({ result }: { result: any }) {
  return Array.isArray(result.schemes) ? <Overview result={result} /> : <Scheme result={result} />;
}
