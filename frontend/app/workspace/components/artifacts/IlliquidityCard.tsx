import { money } from "@/lib/format";
import { CounselChip } from "./GovernanceCard";
import { reviewDay } from "./ReviewsCard";

// India (B-447): AIF commitments against the client's written illiquidity budget, each fund's memorandum terms, and the
// fund tax statements as recorded. Fields, figures and chips only.

const STATE: Record<string, string> = { within: "text-ok", over: "text-crit", not_assessed: "text-warn" };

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

const Figure = ({ label, value, tone = "text-ink" }: { label: string; value: string; tone?: string }) => (
  <div>
    <div className="tile-label">{label}</div>
    <div className={`font-mono text-sm tabular-nums ${tone}`}>{value}</div>
  </div>
);

export function BudgetFigures({ view }: { view: any }) {
  const b = view.budget;
  const t = view.totals;
  return (
    <div data-testid="illiquidity-budget">
      <div className="grid grid-cols-2 gap-3 px-3 py-2 cq-md:grid-cols-4">
        <Figure label="Committed" value={money(t.commitment)} />
        <Figure label="Uncalled" value={money(t.uncalled)} />
        <Figure label="Budget" value={b.limit === null ? "—" : money(b.limit)} />
        <Figure label={b.state === "over" ? "Over by" : "Left"} tone={STATE[b.state]}
          value={b.state === "over" ? money(b.over_by) : b.headroom === null ? "—" : money(b.headroom)} />
      </div>
      <div className="flex flex-wrap gap-1.5 px-3 pb-2">
        <Chip tone={STATE[b.state]} title={b.reason ?? undefined}>{b.state_label}</Chip>
        {b.on_file ? <Chip title={b.document}>version {b.version} · {b.stated} · {reviewDay(b.accepted_on)}</Chip> : <Chip tone="text-warn">no budget on file</Chip>}
        {b.on_file && b.financial_assets !== null && <Chip>financial assets {money(b.financial_assets)}</Chip>}
        {b.synthetic && <Chip tone="text-warn">demonstration price in assets</Chip>}
        {b.demonstration && <Chip tone="text-warn">demonstration</Chip>}
        {t.unpaid > 0 && <Chip tone={t.overdue ? "text-crit" : "text-warn"}>called unpaid {money(t.unpaid)}</Chip>}
        <Chip>blocks nothing</Chip>
        <Chip title={(view.not_counted ?? []).join("\n")}>AIF commitments only</Chip>
      </div>
    </div>
  );
}

function Commitment({ c, law }: { c: any; law: any[] }) {
  const m = c.memorandum;
  const rule = (law ?? []).find((f) => f.key === c.tax_rule);
  return (
    <div className="border-t border-border-soft py-2" data-testid="illiquidity-commitment">
      <div className="flex flex-wrap items-center gap-1.5 px-3 pb-1.5">
        <span className="mr-1 text-sm text-ink">{c.fund}</span>
        <Chip>{c.category_label}</Chip>
        <Chip>{c.investor}</Chip>
        <Chip title={c.document}>committed {money(c.commitment)} · {reviewDay(c.committed_on)}</Chip>
        <Chip>called {money(c.called)}</Chip>
        <Chip>uncalled {money(c.uncalled)}</Chip>
        {c.overdue > 0 && <Chip tone="text-crit">{c.overdue} call overdue</Chip>}
        {c.demonstration && <Chip tone="text-warn">demonstration</Chip>}
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs" data-testid="illiquidity-memorandum">
          <Head>{["Memorandum", "Term", "As stated"]}</Head>
          <tbody className="divide-y divide-border-soft">
            {m.groups.flatMap((g: any) => g.terms.length === 0
              ? [<tr key={g.group}><td className="px-3 py-1.5 text-ink-muted">{g.label}</td><td className="px-3 py-1.5" colSpan={2}><Chip tone="text-warn">not on file</Chip></td></tr>]
              : g.terms.map((t: any) => (
                <tr key={t.term}>
                  <td className="px-3 py-1.5 align-top text-ink-muted">{g.label}</td>
                  <td className="px-3 py-1.5 align-top text-ink-muted" title={t.document}>{t.label}</td>
                  <td className="px-3 py-1.5 align-top text-ink">{t.said}</td>
                </tr>
              )))}
          </tbody>
        </table>
      </div>
      <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-1.5">
        {rule && <Chip title={`${rule.label}. ${rule.source}`}>{c.category === "aif_3" ? "taxed at fund level" : "pass-through"} · assumed</Chip>}
        {rule && <CounselChip counsel={rule.counsel} />}
        {c.tax_statements.length === 0 && <Chip tone="text-warn">no tax statement on file</Chip>}
      </div>
      {c.tax_statements.map((s: any) => (
        <div key={s.id} className="overflow-x-auto" data-testid="illiquidity-tax-statement">
          <div className="flex flex-wrap gap-1.5 px-3 py-1.5">
            <Chip tone="text-ink">{s.tax_year}</Chip>
            <Chip title={s.document}>{s.statement} · {reviewDay(s.issued_on)}</Chip>
            {s.earlier > 0 && <Chip>{s.earlier} earlier</Chip>}
            {s.demonstration && <Chip tone="text-warn">demonstration</Chip>}
            <Chip>as stated</Chip>
          </div>
          <table className="w-full text-xs">
            <Head>{["Stated", "Amount"]}</Head>
            <tbody className="divide-y divide-border-soft">
              {[["Tax paid by the fund", s.tax_paid_by_fund], ["Tax deducted", s.tax_deducted], ...s.income.map((i: any) => [i.label, i.amount])].map(([label, v]: any) => (
                <tr key={label}>
                  <td className="px-3 py-1.5 text-ink-muted">{label}</td>
                  <td className="px-3 py-1.5 font-mono tabular-nums text-ink">{v === null ? "not stated" : money(v)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
    </div>
  );
}

/** One household: the budget and each commitment. */
export function IlliquidityHousehold({ view }: { view: any }) {
  return (
    <>
      <BudgetFigures view={view} />
      {view.commitments.length === 0 && <div className="border-t border-border-soft px-3 py-2"><Chip>no AIF commitment on file</Chip></div>}
      {view.commitments.map((c: any) => <Commitment key={c.commitment_id} c={c} law={view.law} />)}
    </>
  );
}

/** Every household with a commitment or a budget. `link` makes each name open that client. */
export function IlliquidityHouseholds({ view, limit, link }: { view: any; limit?: number; link?: (row: any) => React.ReactNode }) {
  const rows: any[] = view.households ?? [];
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs" data-testid="illiquidity-households">
        <Head>{["Client", "Committed", "Uncalled", "Budget", "Reads"]}</Head>
        <tbody className="divide-y divide-border-soft">
          {rows.slice(0, limit ?? rows.length).map((r) => (
            <tr key={r.household_id}>
              <td className="px-3 py-1.5 text-ink">{link ? link(r) : r.household}</td>
              <td className="px-3 py-1.5 font-mono tabular-nums text-ink">{money(r.totals.commitment)}</td>
              <td className="px-3 py-1.5 font-mono tabular-nums text-ink-muted">{money(r.totals.uncalled)}</td>
              <td className="px-3 py-1.5 font-mono tabular-nums text-ink-muted">{r.budget.limit === null ? "—" : money(r.budget.limit)}</td>
              <td className="px-3 py-1.5"><Chip tone={STATE[r.budget.state]} title={r.budget.reason ?? undefined}>{r.budget.on_file ? r.budget.state_label : "no budget on file"}</Chip></td>
            </tr>
          ))}
        </tbody>
      </table>
      {limit && rows.length > limit && <div className="px-3 py-1.5"><Chip>+{rows.length - limit} more</Chip></div>}
    </div>
  );
}

export function IlliquidityCard({ result }: { result: any }) {
  if (!result?.applies) return null;
  const one = !!result.budget;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="illiquidity-card">
      <div className="border-b border-border-soft px-3 py-2 text-sm font-medium text-ink">AIF commitments and budget{one ? ` · ${result.household}` : ""}</div>
      {one ? <IlliquidityHousehold view={result} /> : (
        <>
          <div className="flex flex-wrap gap-1.5 px-3 py-2">
            <Chip>{result.counts.households} client(s)</Chip>
            <Chip tone={result.counts.over ? "text-crit" : "text-ink-muted"}>{result.counts.over} over</Chip>
            <Chip tone={result.counts.no_budget ? "text-warn" : "text-ink-muted"}>{result.counts.no_budget} with no budget</Chip>
          </div>
          <IlliquidityHouseholds view={result} limit={8} />
        </>
      )}
    </div>
  );
}
