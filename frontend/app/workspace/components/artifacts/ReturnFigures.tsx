/** XIRR and TWRR, each labelled, for a household, its goals and each held scheme (B-507). Figures, tables and chips. */

export interface ReturnFigure {
  label: string;
  status: "assessed" | "not_assessed" | "suppressed";
  value: number | null;
  reasons: string[];
}

export interface MoneyMoved {
  opening_value: number;
  money_in: number;
  money_out: number;
  income: number;
  closing_value: number;
  purchases: number;
  sales: number;
  added_share: number | null;
  sip_instalments?: number;
  sip_amount?: number;
}

export interface ReturnBlock {
  from: string | null;
  to: string | null;
  days: number | null;
  months: number;
  annualised: boolean;
  money: ReturnFigure;
  time: ReturnFigure;
  gap: number | null;
  moved: MoneyMoved | null;
  suppressed: string[];
}

export interface GoalReturn {
  goal_id: string;
  name: string;
  basis: "accounts" | "recorded_share" | null;
  basis_label: string | null;
  funded_by: { label: string; share: number }[];
  returns: ReturnBlock;
}

export interface SchemeReturn {
  instrument_id: string;
  symbol: string;
  name: string;
  from: string | null;
  to: string | null;
  value: number | null;
  client: ReturnFigure;
  scheme: ReturnFigure;
  gap: number | null;
  moved: MoneyMoved | null;
  notes: string[];
}

export interface ReturnPolicyStands {
  min_months: number | null;
  min_value: number | null;
  currency: string;
  recorded_by: string;
  recorded_on: string | null;
}

const pct = (n: number) => `${n > 0 ? "+" : ""}${(n * 100).toFixed(2)}%`;
const points = (n: number) => `${n > 0 ? "+" : ""}${(n * 100).toFixed(2)} pts`;
const tone = (n: number | null) => (n === null ? "text-ink-muted" : n >= 0 ? "text-ok" : "text-crit");
const amount = (n: number) => n.toLocaleString("en-IN", { maximumFractionDigits: 0 });
const said = (f: ReturnFigure) => (f.status === "suppressed" ? "Suppressed" : "Not assessed");

function Figure({ f, testId }: { f: ReturnFigure; testId?: string }) {
  return (
    <div className="min-w-[110px]" data-testid={testId}>
      <div className="text-[10px] uppercase tracking-wide text-ink-muted">{f.label}</div>
      {f.value !== null ? (
        <div className={`font-mono text-base tabular-nums ${tone(f.value)}`}>{pct(f.value)}</div>
      ) : (
        <div className="font-mono text-sm text-warn" title={f.reasons.join("; ")}>{said(f)}</div>
      )}
    </div>
  );
}

function Cell({ f }: { f: ReturnFigure }) {
  return (
    <td className="px-3 py-1.5 text-right align-top">
      {f.value !== null ? (
        <span className={`font-mono tabular-nums ${tone(f.value)}`}>{pct(f.value)}</span>
      ) : (
        <span className="text-xs text-warn" title={f.reasons.join("; ")}>{said(f)}</span>
      )}
      <div className="text-[10px] text-ink-muted">{f.label}</div>
    </td>
  );
}

const reasonsOf = (...figures: ReturnFigure[]) => Array.from(new Set(figures.flatMap((f) => f.reasons)));

function Gap({ value }: { value: number | null }) {
  return <span className="font-mono tabular-nums text-ink">{value === null ? "—" : points(value)}</span>;
}

/** The household's two returns, the gap between them and the dated money behind it. */
export function HouseholdReturns({ returns, policy }: { returns: ReturnBlock; policy?: ReturnPolicyStands | null }) {
  const m = returns.moved;
  const why = reasonsOf(returns.money, returns.time);
  return (
    <div className="space-y-2" data-testid="return-figures">
      <div className="flex flex-wrap gap-x-6 gap-y-2">
        <Figure f={returns.money} testId="return-money-weighted" />
        <Figure f={returns.time} testId="return-time-weighted" />
        {returns.gap !== null && (
          <div className="min-w-[88px]" data-testid="return-gap">
            <div className="text-[10px] uppercase tracking-wide text-ink-muted">Gap · timing of money</div>
            <div className="font-mono text-base tabular-nums text-ink">{points(returns.gap)}</div>
          </div>
        )}
      </div>
      <div className="flex flex-wrap gap-1.5">
        {why.map((r) => <span key={r} className="chip text-warn">{r}</span>)}
        {m && (
          <>
            <span className="chip text-ink-muted">Opening {amount(m.opening_value)}</span>
            <span className="chip text-ink-muted">In {amount(m.money_in)} · {m.purchases} purchase(s)</span>
            {!!m.sip_instalments && <span className="chip text-ink-muted">SIP {amount(m.sip_amount ?? 0)} · {m.sip_instalments}</span>}
            {m.sales > 0 && <span className="chip text-ink-muted">Out {amount(m.money_out)} · {m.sales} sale(s)</span>}
            {m.income !== 0 && <span className="chip text-ink-muted">Income {amount(m.income)}</span>}
            <span className="chip text-ink-muted">Closing {amount(m.closing_value)}</span>
            {m.added_share !== null && <span className="chip text-ink-muted">{Math.round(m.added_share * 100)}% added after start</span>}
          </>
        )}
        {policy && (policy.min_months || policy.min_value) && (
          <span className="chip text-ink-muted">
            Return policy{policy.min_months ? ` · from ${policy.min_months} mo` : ""}
            {policy.min_value ? ` · from ${policy.currency} ${amount(policy.min_value)}` : ""}
          </span>
        )}
      </div>
    </div>
  );
}

export function GoalReturns({ goals }: { goals: GoalReturn[] }) {
  if (!goals.length) return null;
  return (
    <div className="overflow-x-auto" data-testid="goal-returns">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            <th className="px-3 py-1.5 font-medium">Goal</th>
            <th className="px-3 py-1.5 text-right font-medium">Money-weighted</th>
            <th className="px-3 py-1.5 text-right font-medium">Time-weighted</th>
            <th className="px-3 py-1.5 text-right font-medium">Gap</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {goals.map((g) => {
            const r = g.returns;
            return (
              <tr key={g.goal_id}>
                <td className="px-3 py-1.5 align-top text-ink">
                  {g.name}
                  <div className="mt-1 flex flex-wrap gap-1">
                    {g.basis_label && <span className="chip text-ink-muted">{g.basis_label}</span>}
                    {g.funded_by.map((f) => <span key={f.label} className="chip text-ink-muted">{f.label}{f.share < 1 ? ` · ${Math.round(f.share * 100)}%` : ""}</span>)}
                    {r.from && <span className="chip text-ink-muted">{r.from} → {r.to}</span>}
                    {reasonsOf(r.money, r.time).map((x) => <span key={x} className="chip text-warn">{x}</span>)}
                  </div>
                </td>
                <Cell f={r.money} />
                <Cell f={r.time} />
                <td className="px-3 py-1.5 text-right align-top"><Gap value={r.gap} /></td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function SchemeReturns({ schemes }: { schemes: SchemeReturn[] }) {
  if (!schemes.length) return null;
  return (
    <div className="overflow-x-auto" data-testid="scheme-returns">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            <th className="px-3 py-1.5 font-medium">Scheme</th>
            <th className="px-3 py-1.5 text-right font-medium">Household</th>
            <th className="px-3 py-1.5 text-right font-medium">Scheme</th>
            <th className="px-3 py-1.5 text-right font-medium">Gap</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {schemes.map((s) => (
            <tr key={s.instrument_id}>
              <td className="px-3 py-1.5 align-top text-ink" title={s.name}>
                {s.symbol}
                <div className="mt-1 flex flex-wrap gap-1">
                  {s.from && <span className="chip text-ink-muted">held {s.from}{s.to ? ` → ${s.to}` : ""}</span>}
                  {s.moved && <span className="chip text-ink-muted">In {amount(s.moved.money_in)} · {s.moved.purchases} purchase(s)</span>}
                  {!!s.moved?.sip_instalments && <span className="chip text-ink-muted">{s.moved.sip_instalments} SIP</span>}
                  {s.notes.map((n) => <span key={n} className="chip text-ink-muted">{n}</span>)}
                  {reasonsOf(s.client, s.scheme).map((x) => <span key={x} className="chip text-warn">{x}</span>)}
                </div>
              </td>
              <Cell f={s.client} />
              <Cell f={s.scheme} />
              <td className="px-3 py-1.5 text-right align-top"><Gap value={s.gap} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
