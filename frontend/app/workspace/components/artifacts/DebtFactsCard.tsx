"use client";

// India (B-545): a debt scheme's recorded maturity, modified duration and stated yield, and the target-maturity ladder (a goal's date against
// the schemes that mature near it). Figures and chips only: every source and caveat is a chip's title. The yield is the document's own
// figure, never worked out here, and the ladder is laid out and not advised on: no likelihood, no pick.

const Chip = ({ children, tone = "text-ink-muted", title, testid }: { children: React.ReactNode; tone?: string; title?: string; testid?: string }) => (
  <span className={`chip tabular-nums ${tone}`} title={title} data-testid={testid}>{children}</span>
);

const NA = (label: string, testid?: string) => <Chip tone="text-warn" title="Not recorded from a document" testid={testid}>{`${label} not assessed`}</Chip>;

function gapText(days: number): string {
  if (days === 0) return "matures on the goal date";
  const n = Math.abs(days);
  const span = n >= 365 ? `${(n / 365.25).toFixed(1)} years` : `${n} days`;
  return days < 0 ? `${span} before the goal` : `${span} after the goal`;
}

/** A scheme's recorded facts: maturity, modified duration, stated yield with the document's name for it, each with its document. */
export function DebtFactRows({ schemes }: { schemes: any[] }) {
  return (
    <div className="divide-y divide-border-soft" data-testid="debt-facts">
      {schemes.map((s) => (
        <div key={s.symbol} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5" data-testid="debt-fact" title={s.name}>
          <span className="mr-auto text-sm text-ink">{s.symbol}{s.plan ? ` · ${s.plan}` : ""}</span>
          {s.debt_kind && <Chip title="Debt kind recorded on the scheme">{String(s.debt_kind).replace(/_/g, " ")}</Chip>}
          {s.maturity_on
            ? <Chip tone={s.matured ? "text-warn" : "text-ink-muted"} title={s.sources.maturity_on ? `${s.sources.maturity_on.document}, ${s.sources.maturity_on.as_of}` : undefined} testid="debt-maturity">{s.matured ? `Matured ${s.maturity_on}` : `Matures ${s.maturity_on}`}</Chip>
            : NA("Maturity", "debt-maturity-missing")}
          {s.modified_duration != null
            ? <Chip title={s.sources.modified_duration ? `${s.sources.modified_duration.document}, ${s.sources.modified_duration.as_of}` : undefined} testid="debt-duration">{`Modified duration ${s.modified_duration} yrs`}</Chip>
            : NA("Duration", "debt-duration-missing")}
          {s.stated_yield != null
            ? <Chip title={`${s.yield_basis ?? "Yield"}, as the document states it; not worked out here`} testid="debt-yield">{`${s.yield_basis ?? "Yield"} ${s.stated_yield}%`}</Chip>
            : NA("Yield", "debt-yield-missing")}
          {s.suspended && <Chip tone="text-warn" title="Inflows are suspended: no new purchase">Inflows suspended</Chip>}
        </div>
      ))}
    </div>
  );
}

/** Each goal's recorded date and the schemes whose recorded maturity is nearest it. */
export function TargetMaturityRows({ ladder }: { ladder: any }) {
  const goals: any[] = ladder?.goals ?? (ladder?.funds ? [ladder] : []);
  return (
    <div className="divide-y divide-border-soft" data-testid="target-maturity">
      {goals.length === 0 && <div className="px-3 py-2"><Chip tone="text-warn" testid="target-maturity-empty">No dated goal to lay out</Chip></div>}
      {goals.map((g) => (
        <div key={g.goal_id ?? g.name} className="px-3 py-1.5" data-testid="target-maturity-goal">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="mr-auto text-sm text-ink">{g.name}</span>
            {g.target_date ? <Chip title="The goal's recorded date">{g.target_date}</Chip> : NA("Goal date", "target-maturity-no-date")}
            {g.status === "no_scheme" && <Chip tone="text-warn" title="No scheme on file has a recorded maturity after today" testid="target-maturity-none">No scheme with a maturity recorded</Chip>}
          </div>
          {(g.funds ?? []).length > 0 && (
            <div className="mt-1 flex flex-col gap-1">
              {g.funds.map((f: any) => (
                <div key={f.symbol} className="flex flex-wrap items-center gap-1.5" data-testid="target-maturity-fund" title={f.name}>
                  <span className="mr-auto text-xs text-ink-soft">{f.symbol}</span>
                  <Chip testid="target-maturity-gap" title={`Matures ${f.maturity_on}`}>{`${f.maturity_on} · ${gapText(f.gap_days)}`}</Chip>
                  {f.held && <Chip tone="text-ink" title="The household holds it">Held</Chip>}
                  {f.debt_kind && <Chip>{String(f.debt_kind).replace(/_/g, " ")}</Chip>}
                  {f.modified_duration != null ? <Chip title="Recorded from the factsheet">{`Modified duration ${f.modified_duration} yrs`}</Chip> : NA("Duration")}
                  {f.stated_yield != null ? <Chip title={`${f.yield_basis ?? "Yield"}, as the document states it`}>{`${f.yield_basis ?? "Yield"} ${f.stated_yield}%`}</Chip> : NA("Yield")}
                  {f.suspended && <Chip tone="text-warn" title="Inflows are suspended: no new purchase">Inflows suspended</Chip>}
                </div>
              ))}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

/** A tool result for the conversation: the recorded facts, or the ladder for a household. */
export function DebtFactsCard({ result }: { result: any }) {
  if (result.applies === false) {
    return <div className="rounded-lg border border-border bg-surface px-3 py-2"><span className="chip text-ink-muted">Not an Indian firm</span></div>;
  }
  const ladder = Array.isArray(result.goals);
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="debt-facts-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">{ladder ? `Target-maturity ladder${result.household ? ` · ${result.household}` : ""}` : "Debt scheme facts"}</div>
        <span className="chip text-ink-muted" title="As a person recorded them from a factsheet; no yield to maturity is worked here">As recorded</span>
        <span className="chip text-ink-muted" title={result.note}>Laid out, not advised</span>
      </div>
      {ladder
        ? <TargetMaturityRows ladder={result} />
        : (result.schemes ?? []).length === 0 ? <div className="px-3 py-2"><span className="chip text-warn" data-testid="debt-facts-empty">Nothing recorded to read</span></div>
          : <DebtFactRows schemes={result.schemes} />}
    </div>
  );
}
