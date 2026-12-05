import { firmLocale, who } from "@/lib/format";
import { withRef } from "@/lib/refs";

/** A mandate's fee terms, what waits for a second person, what is to be billed again and what is owed back, from
 * `aurea_core/fee_terms.view` (B-510). With `say`, each row's action is a sentence to the conversation, behind its Confirm card. */
interface Terms {
  schedule_name: string | null;
  billing_method: string | null;
  billing_frequency: string | null;
  effective_from?: string;
  ended_on?: string | null;
  end_document?: string | null;
}

export interface FeeTermsPayload {
  scope: "firm" | "household";
  household_name: string | null;
  mandates: { mandate_id: string; mandate_name: string; household_name: string | null; leaving: string | null; closed: boolean; running: Terms | null; ended: Terms[] }[];
  waiting: { change_id: string; kind: "change" | "end"; mandate_id: string; mandate_name: string; household_name: string | null; effective_on: string; after: Terms | null; document: string; recorded_by: string }[];
  unexpired: { invoice_id: string; number: string | null; mandate_name: string; household_name: string | null; currency: string; last_day: string; days: number; days_run: number; charged: number; earned: number; unexpired: number; includes_gst?: boolean; taken: boolean }[];
  final_parts: { mandate_id: string; mandate_name: string; household_name: string | null; from: string; to: string; amount: number; currency: string; state: string; checks: { code: string; detail: string }[] }[];
  refunds: { refund_id: string; mandate_name: string; household_name: string | null; currency: string; due: number; repaid: number; outstanding: number; state: string; terms_ended_on: string; days: number; invoice_number: string | null; rebill_number: string | null; includes_gst?: boolean }[];
  refund_days: string;
}

type Say = ((text: string) => void) | null | undefined;

const money = (n: number, cur: string) => `${cur} ${n.toLocaleString(firmLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const head = "text-left text-[10px] uppercase tracking-wide text-ink-muted";
const cell = "px-3 py-1.5";
const num = `${cell} text-right font-mono tabular-nums whitespace-nowrap`;
const date = `${cell} font-mono text-xs text-ink-muted whitespace-nowrap`;
const said = (t: Terms | null) => (t ? `${t.schedule_name} · ${t.billing_frequency} · ${t.billing_method}` : "—");

function Who({ name, sub }: { name: string; sub: string | null }) {
  return (
    <td className={cell}>
      <div className="text-ink">{sub ?? name}</div>
      {sub && <div className="text-xs text-ink-muted">{name}</div>}
    </td>
  );
}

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

export function FeeTermsTables({ data, say, all = true }: { data: FeeTermsPayload; say?: Say; all?: boolean }) {
  const terms = all ? data.mandates : [];
  return (
    <div className="divide-y divide-border-soft">
      {data.waiting.length > 0 && (
        <Table testId="fee-terms-waiting" titles={[["Waiting for a second person"], ["Change"], ["From or to"], ["Recorded by"], [""]]}>
          {data.waiting.map((c) => (
            <tr key={c.change_id}>
              <Who name={c.mandate_name} sub={c.household_name} />
              <td className={cell}>
                <span className="chip text-warn" title={c.document}>{c.kind === "end" ? "end" : "change"}</span>
                {c.after && <div className="font-mono text-[10px] text-ink-muted">{said(c.after)}</div>}
              </td>
              <td className={date}>{c.effective_on}</td>
              <td className={`${cell} text-xs text-ink-muted`}>{who(c.recorded_by)}</td>
              <td className={cell}>
                {say && (
                  <button className="btn-outline" data-testid="fee-terms-confirm"
                    onClick={() => say(withRef(`Confirm the waiting fee terms ${c.kind} ${c.change_id} for ${c.household_name ?? c.mandate_name}.`, "mandate", c.mandate_id))}>
                    Confirm
                  </button>
                )}
              </td>
            </tr>
          ))}
        </Table>
      )}
      {data.unexpired.length > 0 && (
        <Table testId="fee-terms-unexpired" titles={[["Runs past the last day"], ["Days run", true], ["Charged", true], ["Ran", true], ["Unexpired", true], [""]]}>
          {data.unexpired.map((u) => (
            <tr key={u.invoice_id}>
              <Who name={`${u.number} · to ${u.last_day}`} sub={u.household_name ?? u.mandate_name} />
              <td className={num}>{u.days_run} / {u.days}</td>
              <td className={`${num} text-ink-muted`}>{money(u.charged, u.currency)}</td>
              <td className={`${num} text-ink-muted`}>{money(u.earned, u.currency)}</td>
              <td className={`${num} text-ink`}>{money(u.unexpired, u.currency)}{u.includes_gst && <div className="text-[10px] text-ink-muted">incl. GST</div>}{!u.taken && <div className="text-[10px] text-ink-muted">not taken</div>}</td>
              <td className={cell}>
                {say && (
                  <button className="btn-outline" data-testid="fee-terms-rebill"
                    onClick={() => say(withRef(`Credit ${u.number} in full and bill it again pro rata.`, "invoice", u.invoice_id))}>
                    Credit and rebill
                  </button>
                )}
              </td>
            </tr>
          ))}
        </Table>
      )}
      {data.final_parts.length > 0 && (
        <Table testId="fee-terms-final-parts" titles={[["Last part to bill"], ["Days"], ["Amount", true], ["State"]]}>
          {data.final_parts.map((f) => (
            <tr key={`${f.mandate_id}-${f.from}`}>
              <Who name={f.mandate_name} sub={f.household_name} />
              <td className={date}>{f.from} → {f.to}</td>
              <td className={`${num} text-ink`}>{money(f.amount, f.currency)}</td>
              <td className={cell}>
                <div className="flex flex-wrap gap-1">
                  <span className="chip text-ink-muted">{f.state}</span>
                  {f.checks.map((c) => <span key={c.code} className="chip text-crit" title={c.detail}>{c.code.replace(/_/g, " ")}</span>)}
                </div>
              </td>
            </tr>
          ))}
        </Table>
      )}
      {data.refunds.length > 0 && (
        <Table testId="fee-terms-refunds" titles={[["Refund"], ["Terms ran to"], ["Due", true], ["Repaid", true], ["Days", true], ["State"]]}>
          {data.refunds.map((r) => (
            <tr key={r.refund_id}>
              <Who name={[r.invoice_number, r.rebill_number].filter(Boolean).join(" → ")} sub={r.household_name ?? r.mandate_name} />
              <td className={date}>{r.terms_ended_on}</td>
              <td className={`${num} text-ink`}>{money(r.due, r.currency)}{r.includes_gst && <div className="text-[10px] text-ink-muted">incl. GST</div>}</td>
              <td className={`${num} text-ink-muted`}>{money(r.repaid, r.currency)}</td>
              <td className={`${num} text-ink-muted`} title={data.refund_days}>{r.days}</td>
              <td className={cell}>
                <span className={`chip ${r.state === "repaid" ? "text-ok" : "text-warn"}`}>{r.state}</span>
                {say && r.state !== "repaid" && (
                  <button className="btn-outline ml-1" data-testid="fee-terms-repayment"
                    onClick={() => say(`I want to record a repayment of fee refund ${r.refund_id} for ${r.household_name ?? r.mandate_name}. Ask me for the amount, day, method and evidence.`)}>
                    Record repayment
                  </button>
                )}
              </td>
            </tr>
          ))}
        </Table>
      )}
      {terms.length > 0 && (
        <Table testId="fee-terms-mandates" titles={[["Fee terms"], ["Running"], ["Since"], ["Ended"]]}>
          {terms.map((m) => (
            <tr key={m.mandate_id}>
              <Who name={m.mandate_name} sub={m.household_name} />
              <td className={cell}>
                <div className="font-mono text-xs text-ink">{said(m.running)}</div>
                <div className="flex flex-wrap gap-1">
                  {!m.running && <span className="chip text-ink-muted">no terms running</span>}
                  {m.leaving && <span className="chip text-warn">{m.leaving === "leaving" ? "leaving" : "estate"}</span>}
                  {m.closed && <span className="chip text-ink-muted">closed</span>}
                </div>
              </td>
              <td className={date}>{m.running?.effective_from ?? "—"}</td>
              <td className={date}>
                {m.ended.filter((e) => e.end_document).map((e) => (
                  <div key={`${e.effective_from}-${e.ended_on}`} title={e.end_document ?? undefined}>{e.ended_on} · {e.schedule_name}</div>
                ))}
              </td>
            </tr>
          ))}
        </Table>
      )}
    </div>
  );
}

export function FeeTermsCard({ result }: { result: FeeTermsPayload }) {
  const owed = result.refunds.filter((r) => r.state !== "repaid").length;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="fee-terms-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Fee terms{result.household_name ? ` · ${result.household_name}` : ""}</div>
        <div className="flex flex-wrap gap-1.5">
          <span className={`chip ${result.waiting.length ? "text-warn" : "text-ink-muted"}`}>{result.waiting.length} waiting</span>
          <span className={`chip ${result.unexpired.length ? "text-warn" : "text-ink-muted"}`}>{result.unexpired.length} to rebill</span>
          <span className={`chip ${owed ? "text-warn" : "text-ink-muted"}`}>{owed} refunds due</span>
        </div>
      </div>
      <FeeTermsTables data={result} />
    </div>
  );
}
