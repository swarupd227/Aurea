import { firmLocale, who } from "@/lib/format";

/** What a bill rests on, or a client's bills of a year, from `aurea_core/fee_review.bill_file` and `household_file` (B-511). */
interface Position {
  account: string;
  symbol: string;
  quantity: number;
  value: number;
  price: number | null;
  price_date: string | null;
  price_basis: string | null;
}

export interface FeeFilePayload {
  scope: "bill" | "household";
  household_name: string | null;
  // One bill
  number?: string | null;
  status?: string;
  mandate_name?: string;
  amount?: number;
  currency?: string;
  from?: string;
  to?: string;
  agreement?: { schedule: string | null; billing_method: string; billing_frequency: string; effective_from: string; ended_on: string | null; set_by: string | null; confirmed_by: string | null; confirmed_on: string | null } | null;
  mode_elected?: { mode_label: string | null; effective_on: string; document: string } | null;
  billable_value?: number | null;
  aua_basis?: string | null;
  fee_cap?: { year: string | null; cap: number | null; basis: string | null; over: boolean | null; exempt: boolean | null } | null;
  assets?: { state: string; why: string[]; notes: string[]; basis_date?: string; cash?: number; securities?: number; positions?: Position[]; copied_from?: string | null };
  checks?: { code: string; severity: string; detail: string }[];
  issued_by?: string | null;
  issued_on?: string | null;
  taken_on?: string | null;
  credit_notes?: { number: string | null; amount: number; reason: string | null }[];
  findings?: { line_id: string; label: string; variance: number | null; state: string; detail: string }[];
  reimbursements?: { reimbursement_id: string; amount: number; repaid_on: string }[];
  // A household's year
  year?: string;
  bills?: { invoice_id: string; number: string | null; kind: string; status: string; mandate_name: string; from: string; to: string; amount: number; currency: string; assets_state: string | null; assets_why: string[]; basis_date: string | null; securities: number | null; cash: number | null }[];
}

const money = (n: number | null | undefined, cur = "INR") =>
  n === null || n === undefined ? "—" : `${cur} ${n.toLocaleString(firmLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const words = (s: string) => s.replace(/_/g, " ");
const head = "text-left text-[10px] uppercase tracking-wide text-ink-muted";
const cell = "px-3 py-1.5";
const num = `${cell} text-right font-mono tabular-nums whitespace-nowrap`;

function Table({ titles, testId, children }: { titles: [string, boolean?][]; testId: string; children: React.ReactNode }) {
  return (
    <div className="overflow-x-auto" data-testid={testId}>
      <table className="w-full text-sm">
        <thead>
          <tr className={head}>
            {titles.map(([t, right], n) => <th key={`${t}-${n}`} className={`${cell} font-medium ${right ? "text-right" : ""}`}>{t}</th>)}
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">{children}</tbody>
      </table>
    </div>
  );
}

function Fact({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div>
      <div className="tile-label">{label}</div>
      <div className="font-mono text-xs text-ink">{value}</div>
    </div>
  );
}

export function FeeFileCard({ result }: { result: FeeFilePayload }) {
  if (result.scope === "household") {
    return (
      <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="fee-file-card">
        <div className="border-b border-border-soft px-3 py-2 text-sm font-medium text-ink">Fee file · {result.household_name} · {result.year}</div>
        <Table testId="fee-file-bills" titles={[["Bill"], ["Period"], ["Amount", true], ["Securities", true], ["Cash", true], ["Assets"]]}>
          {(result.bills ?? []).map((b) => (
            <tr key={b.invoice_id}>
              <td className={cell}>
                <div className="text-ink">{b.number ?? "Draft"}{b.kind === "credit_note" ? " · credit note" : ""}</div>
                <div className="text-xs text-ink-muted">{b.mandate_name} · {b.status}</div>
              </td>
              <td className={`${cell} font-mono text-xs text-ink-muted whitespace-nowrap`}>{b.from} → {b.to}</td>
              <td className={`${num} text-ink`}>{money(b.amount, b.currency)}</td>
              <td className={`${num} text-ink-muted`}>{money(b.securities, b.currency)}</td>
              <td className={`${num} text-ink-muted`}>{money(b.cash, b.currency)}</td>
              <td className={cell}>
                {b.assets_state && (
                  <span className={`chip ${b.assets_state === "evidenced" ? "text-ok" : "text-warn"}`} title={b.assets_why.join(" ")}>{words(b.assets_state)}</span>
                )}
              </td>
            </tr>
          ))}
        </Table>
      </div>
    );
  }
  const a = result.assets;
  const g = result.agreement;
  const cur = result.currency;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="fee-file-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Fee file · {result.number ?? "Draft"} · {result.household_name ?? result.mandate_name}</div>
        <div className="flex flex-wrap gap-1.5">
          <span className="chip text-ink-muted">{result.status}</span>
          <span className={`chip ${a?.state === "evidenced" ? "text-ok" : "text-warn"}`} title={a?.why.join(" ")}>
            assets {words(a?.state ?? "not_assessed")}
          </span>
        </div>
      </div>
      <div className="grid grid-cols-2 gap-3 px-3 py-2 cq-md:grid-cols-4">
        <Fact label="Amount" value={money(result.amount, cur)} />
        <Fact label="Days" value={`${result.from} → ${result.to}`} />
        <Fact label="Billed on" value={money(result.billable_value, cur)} />
        <Fact label="Assets counted" value={result.aua_basis ? words(result.aua_basis) : "—"} />
        <Fact label="Agreement" value={g ? `${g.schedule} · ${g.billing_frequency} · ${g.billing_method}` : "not on file"} />
        <Fact label="Terms" value={g ? `${g.effective_from} → ${g.ended_on ?? "running"}` : "—"} />
        <Fact label="Set / confirmed" value={g ? `${who(g.set_by)} / ${who(g.confirmed_by)}` : "—"} />
        <Fact label="Mode elected" value={result.mode_elected ? `${result.mode_elected.mode_label} from ${result.mode_elected.effective_on}` : "not on file"} />
        <Fact label="Cap as billed" value={result.fee_cap ? (result.fee_cap.exempt ? "exempt" : `${money(result.fee_cap.cap, cur)} · ${result.fee_cap.year}`) : "—"} />
        <Fact label="Issued" value={result.issued_on ? `${result.issued_on} · ${who(result.issued_by)}` : "—"} />
        <Fact label="Taken" value={result.taken_on ?? "—"} />
        <Fact label="Valued on" value={a?.basis_date ?? "—"} />
      </div>
      {(a?.positions?.length ?? 0) > 0 && (
        <Table testId="fee-file-assets" titles={[["Holding"], ["Quantity", true], ["Price", true], ["Price date"], ["Basis"], ["Value", true]]}>
          {a?.positions?.map((p) => (
            <tr key={`${p.account}-${p.symbol}`}>
              <td className={cell}><div className="text-ink">{p.symbol}</div><div className="text-xs text-ink-muted">{p.account}</div></td>
              <td className={`${num} text-ink-muted`}>{p.quantity.toLocaleString(firmLocale())}</td>
              <td className={`${num} text-ink-muted`}>{money(p.price, cur)}</td>
              <td className={`${cell} font-mono text-xs text-ink-muted`}>{p.price_date ?? "—"}</td>
              <td className={cell}><span className={`chip ${p.price_basis === "market" ? "text-ink-muted" : "text-warn"}`}>{p.price_basis ?? "no price"}</span></td>
              <td className={`${num} text-ink`}>{money(p.value, cur)}</td>
            </tr>
          ))}
        </Table>
      )}
      <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
        {a?.securities !== undefined && <span className="chip text-ink-muted">securities {money(a.securities, cur)}</span>}
        {a?.cash !== undefined && <span className="chip text-ink-muted">cash {money(a.cash, cur)}</span>}
        {a?.copied_from && <span className="chip text-ink-muted">assets of {a.copied_from}</span>}
        {a?.why.map((w) => <span key={w} className="chip text-warn" title={w}>{w.length > 48 ? `${w.slice(0, 48)}…` : w}</span>)}
        {result.checks?.filter((c) => c.severity !== "info").map((c) => (
          <span key={c.code} className={`chip ${c.severity === "block" ? "text-crit" : "text-warn"}`} title={c.detail}>{words(c.code)}</span>
        ))}
        {result.findings?.map((f) => (
          <span key={f.line_id} className="chip text-warn" title={f.detail}>{f.label}{f.variance !== null ? ` ${money(f.variance, cur)}` : ""} · {words(f.state)}</span>
        ))}
        {result.credit_notes?.map((n) => <span key={n.number} className="chip text-ink-muted" title={n.reason ?? undefined}>{n.number} {money(n.amount, cur)}</span>)}
        {result.reimbursements?.map((r) => <span key={r.reimbursement_id} className="chip text-ok">reimbursed {money(r.amount, cur)} · {r.repaid_on}</span>)}
      </div>
    </div>
  );
}
