/** What is on file for one proposal (aurea_core/advice_proof.py, B-596): the advice, its licence and paperwork, who
 * decided, the client's consent, the orders and the ledger entries. It states the record and its gaps, never a finding. */
import { CHANNEL_TEXT } from "@/components/ConsentPanel";
import { money, titleCase, who } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

const day = (iso: string | null | undefined) => (iso ? reviewDay(iso.slice(0, 10)) : "not recorded");

function Chip({ children, tone = "text-ink-muted", title, testid }: { children: React.ReactNode; tone?: string; title?: string; testid?: string }) {
  return <span className={`chip tabular-nums ${tone}`} title={title} data-testid={testid}>{children}</span>;
}

function Part({ label, children, testid }: { label: string; children: React.ReactNode; testid: string }) {
  return (
    <div className="space-y-1.5 border-b border-border-soft px-3 py-2" data-testid={testid}>
      <div className="tile-label">{label}</div>
      {children}
    </div>
  );
}

const Chips = ({ children }: { children: React.ReactNode }) => <div className="flex flex-wrap gap-1.5">{children}</div>;

const CHECK_TEXT: Record<string, string> = { pass: "met", fail: "short", "n/a": "does not apply" };

const CONSENT_TONE: Record<string, string> = { given: "text-ok", awaiting: "text-warn", declined: "text-warn", expired: "text-crit" };

export function AdviceProofCard({ result }: { result: any }) {
  const { advice: a, licence, paperwork: p, decision: d, consent: c, orders: o, ledger: l } = result;
  const gaps: string[] = result.gaps ?? [];
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="advice-proof-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto min-w-0 text-sm font-medium text-ink">Proof of advice · {a.title}</span>
        <Chip tone={gaps.length ? "text-warn" : "text-ink-muted"} testid="advice-proof-gap-count">
          {gaps.length ? `${gaps.length} ${gaps.length === 1 ? "gap" : "gaps"} listed` : "no gap listed"}
        </Chip>
      </div>

      {gaps.length > 0 && (
        <ul className="divide-y divide-border-soft border-b border-border-soft" data-testid="advice-proof-gaps">
          {gaps.map((g, i) => <li key={i} className="px-3 py-1.5 text-xs text-warn">{g}</li>)}
        </ul>
      )}

      <Part label="Advice" testid="advice-proof-advice">
        <Chips>
          {a.subject && <Chip tone="text-ink">{a.subject}</Chip>}
          <Chip>{titleCase(a.status)}</Chip>
          <Chip>proposed {day(a.proposed_at)}</Chip>
          <Chip>{a.agent.replace(/_/g, " ")} · {a.tier.replace(/_/g, " ")}</Chip>
          <Chip>{a.citations} {a.citations === 1 ? "citation" : "citations"}</Chip>
          <Chip>{a.orders_proposed} {a.orders_proposed === 1 ? "order" : "orders"} proposed</Chip>
          <Chip title={a.sources_named.join(", ")}>{a.sources_named.length} evidence fields</Chip>
          <Chip>{licence?.name ?? "no licence stamped"}</Chip>
          {result.model_calls == null
            ? <Chip tone="text-warn">model calls not recorded</Chip>
            : result.model_calls.calls === 0
              ? <Chip>no model call</Chip>
              : <Chip title={[`instructions ${result.model_calls.prompt_fps.join(", ")}`, result.model_calls.tools_fps.length ? `tool catalogue ${result.model_calls.tools_fps.join(", ")}` : null].filter(Boolean).join("\n")}>
                  {result.model_calls.models.length ? result.model_calls.models.join(", ") : "no model answered"} · {result.model_calls.calls} {result.model_calls.calls === 1 ? "call" : "calls"}
                </Chip>}
        </Chips>
      </Part>

      <Part label={`Paperwork · read ${day(p.as_of)}, not at the approval`} testid="advice-proof-paperwork">
        <Chips>
          {!p.applies
            ? <Chip title={p.reason}>{p.reason ?? "does not apply"}</Chip>
            : <>
                <Chip tone={p.met ? "text-ink-muted" : "text-warn"}>{p.met ? "nothing missing today" : "short today"}</Chip>
                {(p.checks ?? []).map((k: any) => (
                  <Chip key={k.label} tone={k.state === "fail" ? "text-warn" : "text-ink-muted"} title={k.source ?? undefined}>
                    {k.label}: {CHECK_TEXT[k.state] ?? k.state}
                  </Chip>
                ))}
              </>}
        </Chips>
      </Part>

      <Part label="Decision" testid="advice-proof-decision">
        <Chips>
          {d.decided_by
            ? <><Chip tone="text-ink">{who(d.decided_by)}</Chip><Chip>{day(d.decided_at)}</Chip></>
            : <Chip tone="text-warn">no person recorded</Chip>}
          {d.orders_changed_by_the_decider && <Chip>orders changed by the decider</Chip>}
          {d.note && <Chip title={d.note}><span className="max-w-[26rem] truncate">{d.note}</span></Chip>}
        </Chips>
      </Part>

      <Part label="Client consent" testid="advice-proof-consent">
        <Chips>
          {!c ? <Chip>no consent request on file</Chip> : <>
            <Chip tone={CONSENT_TONE[c.status] ?? "text-ink-muted"}>{titleCase(c.status)}</Chip>
            {c.simulated && <Chip tone="text-warn" testid="advice-proof-simulated">Simulated, not a client&rsquo;s answer</Chip>}
            {c.channel && !c.simulated && <Chip>{CHANNEL_TEXT[c.channel] ?? c.channel}</Chip>}
            {c.recorded_at && <Chip>{day(c.recorded_at)} · {who(c.recorded_by)}</Chip>}
            {c.evidence_ref && <Chip title={c.evidence_ref}><span className="max-w-[26rem] truncate">{c.evidence_ref}</span></Chip>}
            <Chip tone={c.covers_the_orders_as_they_stand ? "text-ink-muted" : "text-warn"}>
              {c.covers_the_orders_as_they_stand ? "covers the orders as they stand" : "covers different orders"}
            </Chip>
          </>}
        </Chips>
      </Part>

      <Part label="Orders" testid="advice-proof-orders">
        {o.count === 0 ? <Chips><Chip>no order on file</Chip></Chips> : <>
          <Chips>
            {o.venues.map((v: string) => (
              <Chip key={v} tone={v.includes("paper") ? "text-warn" : "text-ink-muted"}>{v.includes("paper") ? `${v.replace(/_/g, " ")} venue · no market reached` : v.replace(/_/g, " ")}</Chip>
            ))}
          </Chips>
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead><tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
                <th className="py-1 pr-3 font-medium">Order</th><th className="py-1 pr-3 text-right font-medium">Quantity</th>
                <th className="py-1 pr-3 text-right font-medium">Filled</th><th className="py-1 font-medium">Status</th>
              </tr></thead>
              <tbody className="divide-y divide-border-soft">
                {o.lines.map((x: any, i: number) => (
                  <tr key={i}>
                    <td className="py-1 pr-3 text-ink">{titleCase(x.side)} {x.symbol}</td>
                    <td className="py-1 pr-3 text-right font-mono tabular-nums text-ink">{x.quantity}</td>
                    <td className="py-1 pr-3 text-right font-mono tabular-nums text-ink-muted">{x.filled_quantity}</td>
                    <td className="py-1 text-ink-muted">{x.status.replace(/_/g, " ")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>}
      </Part>

      <div className="space-y-1.5 px-3 py-2" data-testid="advice-proof-ledger">
        <div className="tile-label">Ledger</div>
        <Chips>
          <Chip tone={l.chain.valid ? "text-ink-muted" : "text-crit"}>{l.chain.valid ? "firm’s chain checks" : `chain breaks at ${l.chain.broken_at_seq}`}</Chip>
          <Chip title={l.note}>not anchored outside the database</Chip>
        </Chips>
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <tbody className="divide-y divide-border-soft">
              {l.entries.map((e: any) => (
                <tr key={e.seq}>
                  <td className="py-1 pr-3 font-mono tabular-nums text-ink-muted">{e.seq}</td>
                  <td className="py-1 pr-3 text-ink">{e.event.replace(/_/g, " ")}</td>
                  <td className="py-1 pr-3 text-ink-muted">{who(e.actor)}</td>
                  <td className="py-1 pr-3 tabular-nums text-ink-muted">{day(e.at)}</td>
                  <td className="py-1 pr-3 font-mono text-ink-muted">{e.hash}</td>
                  <td className={`py-1 ${e.hashes_to_its_content && e.links_to_the_one_before ? "text-ink-muted" : "text-crit"}`}>
                    {!e.hashes_to_its_content ? "does not match its hash" : !e.links_to_the_one_before ? "links to nothing before it" : "matches"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      <div className="border-t border-border-soft px-3 py-2"><Chip title={result.not_a_finding}>the record, not a finding</Chip></div>
    </div>
  );
}
