import { firmLocale, who } from "@/lib/format";
import { withRef } from "@/lib/refs";

/** The yearly fee recalculation, from `aurea_core/fee_review.view` (B-511). With `say`, each row's action is a sentence to
 * the conversation, behind its Confirm card. */
interface Cap {
  state: string;
  cap: number | null;
  basis: string | null;
  charged: number | null;
  aua: number | null;
  excess: number | null;
}

interface Family {
  key: string;
  name: string;
  basis: string;
  status: string;
  bills: number;
  recalculated: number;
  not_assessed: number;
  billed: number;
  expected: number | null;
  overcharge: number;
  undercharge: number;
  definition: number;
  bps: number | null;
  family_mapping?: number;
  cap: Cap;
}

interface Line {
  line_id: string;
  kind: string;
  label: string;
  family: string;
  invoice_id: string | null;
  invoice_number: string | null;
  mandate_name: string | null;
  currency: string;
  expected: number | null;
  charged: number | null;
  variance: number | null;
  bps: number | null;
  detail: string;
  state: string;
  decisions: string[];
  reimbursed: number;
  outstanding: number;
  credited_since: boolean;
  disposition: { decision: string; reason: string; document: string; decided_by: string } | null;
}

interface Summary {
  currency: string;
  families: number;
  agree: number;
  bills: number;
  recalculated: number;
  not_assessed: number;
  overcharge: number;
  undercharge: number;
  definition: number;
  bps: number | null;
  cap_exceptions: number;
  caps_not_assessed: number;
  unissued: number;
  year_finished: boolean;
  aua_basis: { basis_label: string; document: string } | null;
  assumptions: string[];
}

export interface FeeReviewPayload {
  applies: boolean;
  scope?: "firm" | "household";
  year?: string;
  household_name?: string | null;
  review: { review_id: string; year: string; as_of: string; run_by: string; summary: Summary } | null;
  families: Family[];
  lines: Line[];
  open?: number;
  to_reimburse?: number;
  credited_since?: number;
  reimbursements: { reimbursement_id: string; invoice_number: string | null; currency: string; amount: number; interest_due: number | null; interest_paid: number; interest: { said: string | null } | null; repaid_on: string; method: string; evidence: string }[];
  conventions?: { aua_basis: { basis_label: string; document: string } | null; interest: { rate_percent: number; day_count: number; runs_from: string; document: string } | null };
  no_interest?: string;
  second_opinions?: { fee_record_id: string; household_name: string | null; charged_on: string; fee: number; assets: number; arrangement: { distributor: string; since: string; assets: number; document: string } | null }[];
  history: { review_id: string; year: string; as_of: string; run_by: string }[];
}

type Say = ((text: string) => void) | null | undefined;

const money = (n: number | null | undefined, cur = "INR") =>
  n === null || n === undefined ? "—" : `${cur} ${n.toLocaleString(firmLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const points = (n: number | null) => (n === null ? "—" : n.toLocaleString(firmLocale(), { maximumFractionDigits: 2 }));
const words = (s: string) => s.replace(/_/g, " ");
const head = "text-left text-[10px] uppercase tracking-wide text-ink-muted";
const cell = "px-3 py-1.5";
const num = `${cell} text-right font-mono tabular-nums whitespace-nowrap`;
const tone = (s: string) =>
  ["variance", "over", "open"].includes(s) ? "text-crit"
    : ["check", "not_assessed", "to_reimburse"].includes(s) ? "text-warn"
      : ["agrees", "within", "reimbursed"].includes(s) ? "text-ok" : "text-ink-muted";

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

export function FeeReviewTables({ data, say }: { data: FeeReviewPayload; say?: Say }) {
  // The summary is the whole firm's, so a view of one household does not show it.
  const s = data.scope === "household" ? undefined : data.review?.summary;
  const cur = data.review?.summary.currency ?? "INR";
  const interest = data.conventions?.interest;
  const basis = data.conventions?.aua_basis;
  return (
    <div className="divide-y divide-border-soft">
      <div className="flex flex-wrap gap-1.5 px-3 py-2">
        {s && <span className="chip text-ink-muted">{s.recalculated} / {s.bills} bills</span>}
        {s && <span className={`chip ${s.not_assessed ? "text-warn" : "text-ink-muted"}`}>{s.not_assessed} not assessed</span>}
        {s && <span className={`chip ${s.overcharge ? "text-crit" : "text-ink-muted"}`}>over {money(s.overcharge, cur)}</span>}
        {s && <span className={`chip ${s.undercharge ? "text-warn" : "text-ink-muted"}`}>under {money(s.undercharge, cur)}</span>}
        {s && <span className="chip text-ink-muted">{s.bps === null ? "bps not assessed" : `${points(s.bps)} bps`}</span>}
        {s && <span className={`chip ${s.cap_exceptions ? "text-crit" : "text-ink-muted"}`}>{s.cap_exceptions} over cap</span>}
        {s && s.caps_not_assessed > 0 && <span className="chip text-warn">{s.caps_not_assessed} caps not assessed</span>}
        {s && s.definition > 0 && <span className="chip text-warn">cash counted {money(s.definition, cur)}</span>}
        {s && s.unissued > 0 && <span className="chip text-ink-muted">{s.unissued} unissued left out</span>}
        {s && !s.year_finished && <span className="chip text-warn">year not finished</span>}
        {(data.credited_since ?? 0) > 0 && <span className="chip text-warn">{data.credited_since} credited since</span>}
        <span className={`chip ${basis ? "text-ink-muted" : "text-warn"}`} title={basis?.document}>
          AUA: {basis ? basis.basis_label : "definition not recorded"}
        </span>
        <span className={`chip ${interest ? "text-ink-muted" : "text-warn"}`} title={interest?.document ?? data.no_interest}>
          {interest ? `interest ${interest.rate_percent}% · actual/${interest.day_count} · from ${interest.runs_from}` : "no interest convention"}
        </span>
        {s?.assumptions.map((a, n) => <span key={a} className="chip text-ink-muted" title={a}>assumed {n + 1}</span>)}
      </div>
      {data.families.length > 0 && (
        <Table testId="fee-review-families" titles={[["Family"], ["Bills", true], ["Billed", true], ["Recalculated", true], ["bps", true], ["Cap", true], ["State"]]}>
          {data.families.map((f) => (
            <tr key={f.key}>
              <td className={cell}>
                <div className="text-ink">{f.name}</div>
                <div className="text-[10px] text-ink-muted">{f.basis === "recorded" ? "family recorded" : "household stands in"}</div>
              </td>
              <td className={num}>{f.recalculated} / {f.bills}</td>
              <td className={`${num} text-ink`}>{money(f.billed, cur)}</td>
              <td className={`${num} text-ink-muted`}>{money(f.expected, cur)}</td>
              <td className={`${num} text-ink-muted`}>{points(f.bps)}</td>
              <td className={num}>
                <div className="text-ink">{money(f.cap.cap, cur)}</div>
                <span className={`chip ${tone(f.cap.state)}`} title={f.cap.basis ?? undefined}>{words(f.cap.state)}</span>
                {f.cap.aua !== null && <div className="text-[10px] text-ink-muted">AUA {money(f.cap.aua, cur)}</div>}
              </td>
              <td className={cell}>
                <span className={`chip ${tone(f.status)}`}>{words(f.status)}</span>
                {(f.family_mapping ?? 0) > 0 && <span className="chip ml-1 text-warn">mapping</span>}
              </td>
            </tr>
          ))}
        </Table>
      )}
      {data.lines.length > 0 && (
        <Table testId="fee-review-lines" titles={[["Line"], ["Finding"], ["Charged", true], ["Recalculated", true], ["Variance", true], ["bps", true], ["State"], [""]]}>
          {data.lines.map((l) => (
            <tr key={l.line_id}>
              <td className={cell}>
                <div className="text-ink">{l.family}</div>
                <div className="font-mono text-[10px] text-ink-muted">{[l.invoice_number, l.mandate_name].filter(Boolean).join(" · ")}</div>
              </td>
              <td className={cell}>
                <span className="chip text-warn" title={l.detail}>{l.label}</span>
                {l.credited_since && <span className="chip ml-1 text-ink-muted">credited since</span>}
              </td>
              <td className={`${num} text-ink-muted`}>{money(l.charged, l.currency)}</td>
              <td className={`${num} text-ink-muted`}>{money(l.expected, l.currency)}</td>
              <td className={`${num} text-ink`}>
                {money(l.variance, l.currency)}
                {l.reimbursed > 0 && <div className="text-[10px] text-ok">paid {money(l.reimbursed, l.currency)}</div>}
                {l.state === "to_reimburse" && <div className="text-[10px] text-warn">due {money(l.outstanding, l.currency)}</div>}
              </td>
              <td className={`${num} text-ink-muted`}>{points(l.bps)}</td>
              <td className={cell}>
                <span className={`chip ${tone(l.state)}`} title={l.disposition ? `${l.disposition.reason} · ${l.disposition.document} · ${who(l.disposition.decided_by)}` : undefined}>
                  {words(l.state)}
                </span>
              </td>
              <td className={`${cell} whitespace-nowrap`}>
                {say && l.state === "open" && (
                  <button className="btn-outline" data-testid="fee-review-disposition"
                    onClick={() => say(`I want to disposition fee review line ${l.line_id} (${l.label}, ${l.family}). Ask me for the decision, one of ${l.decisions.join(" or ")}, the reason and the document.`)}>
                    Disposition
                  </button>
                )}
                {say && l.state === "to_reimburse" && l.outstanding > 0 && (
                  <button className="btn-outline" data-testid="fee-review-reimburse"
                    onClick={() => say(`I want to record a reimbursement on fee review line ${l.line_id} for ${l.family}. Ask me for the amount, day, method and evidence.`)}>
                    Record reimbursement
                  </button>
                )}
                {say && l.invoice_id && (
                  <button className="btn-outline ml-1" data-testid="fee-review-file"
                    onClick={() => say(withRef(`Show the fee file of bill ${l.invoice_number}.`, "invoice", l.invoice_id as string))}>
                    File
                  </button>
                )}
              </td>
            </tr>
          ))}
        </Table>
      )}
      {data.reimbursements.length > 0 && (
        <Table testId="fee-review-reimbursements" titles={[["Reimbursed"], ["On"], ["Fee", true], ["Interest due", true], ["Interest paid", true], ["How"]]}>
          {data.reimbursements.map((r) => (
            <tr key={r.reimbursement_id}>
              <td className={cell} title={r.evidence}>{r.invoice_number ?? "family cap"}</td>
              <td className={`${cell} font-mono text-xs text-ink-muted`}>{r.repaid_on}</td>
              <td className={`${num} text-ink`}>{money(r.amount, r.currency)}</td>
              <td className={`${num} text-ink-muted`}>
                {r.interest_due === null ? <span className="chip text-ink-muted" title={r.interest?.said ?? undefined}>not assessed</span> : money(r.interest_due, r.currency)}
              </td>
              <td className={`${num} text-ink-muted`}>{money(r.interest_paid, r.currency)}</td>
              <td className={`${cell} text-xs text-ink-muted`}>{words(r.method)}</td>
            </tr>
          ))}
        </Table>
      )}
      {(data.second_opinions?.length ?? 0) > 0 && (
        <Table testId="fee-review-second-opinions" titles={[["Second-opinion fee"], ["Charged"], ["Fee", true], ["On assets", true], ["Arrangement"]]}>
          {data.second_opinions?.map((o) => (
            <tr key={o.fee_record_id}>
              <td className={cell}>{o.household_name}</td>
              <td className={`${cell} font-mono text-xs text-ink-muted`}>{o.charged_on}</td>
              <td className={`${num} text-ink`}>{money(o.fee)}</td>
              <td className={`${num} text-ink-muted`}>{money(o.assets)}</td>
              <td className={cell}>
                {o.arrangement ? (
                  <span className="chip text-ink-muted" title={o.arrangement.document}>
                    {o.arrangement.distributor} · {o.arrangement.since} · {money(o.arrangement.assets)}
                  </span>
                ) : <span className="chip text-warn">not on file</span>}
                {say && !o.arrangement && (
                  <button className="btn-outline ml-1" data-testid="fee-review-arrangement"
                    onClick={() => say(`I want to record the distribution arrangement for second-opinion fee ${o.fee_record_id} of ${o.household_name}. Ask me for the distributor, the day it began, the assets and the document.`)}>
                    Record arrangement
                  </button>
                )}
              </td>
            </tr>
          ))}
        </Table>
      )}
    </div>
  );
}

export function FeeReviewCard({ result }: { result: FeeReviewPayload }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="fee-review-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">
          Fee recalculation · {result.year}{result.household_name ? ` · ${result.household_name}` : ""}
        </div>
        <div className="flex flex-wrap gap-1.5">
          {result.review ? (
            <>
              <span className="chip text-ink-muted">as of {result.review.as_of}</span>
              <span className={`chip ${result.open ? "text-warn" : "text-ink-muted"}`}>{result.open ?? 0} open</span>
              <span className={`chip ${result.to_reimburse ? "text-warn" : "text-ink-muted"}`}>{result.to_reimburse ?? 0} to reimburse</span>
            </>
          ) : <span className="chip text-warn">{result.applies ? "not run" : "not built for this firm"}</span>}
        </div>
      </div>
      <FeeReviewTables data={result} />
    </div>
  );
}
