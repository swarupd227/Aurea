import { CHANNEL_TEXT } from "@/components/ConsentPanel";
import { money, units } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

// B-479: each request for a client's consent to trades: its orders, when it was sent and the words sent, the last day,
// the chase and where it stands. Figures, tables and chips; the words are the record of what was sent, opened on request.

const Chip = ({ children, tone = "text-ink-muted", title, testid }: { children: React.ReactNode; tone?: string; title?: string; testid?: string }) => (
  <span className={`chip ${tone}`} title={title} data-testid={testid}>{children}</span>
);

const STATE_TONE: Record<string, string> = {
  awaiting: "text-warn", expired: "text-crit", declined: "text-crit", given: "text-ok", withdrawn: "text-ink-muted",
};
const STATE_LABEL: Record<string, string> = {
  awaiting: "awaiting", expired: "expired unanswered", declined: "declined", given: "consented", withdrawn: "withdrawn",
};
const SENT_BY: Record<string, string> = { portal: "secure thread", whatsapp: "WhatsApp" };
const SHOWN_ORDERS = 6;

function Row({ r }: { r: any }) {
  const sends: any[] = r.sends ?? [];
  const last = sends[sends.length - 1];
  const orders: any[] = r.orders ?? [];
  const words = [...sends].reverse().find((s) => s.words);
  const chased: any[] = r.chases ?? [];
  return (
    <div className="space-y-1.5 px-3 py-2" data-testid="consent-request-row">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="mr-auto min-w-0 text-xs"><span className="font-medium text-ink">{r.client}</span> <span className="text-ink-muted">{r.mandate} · {r.adviser}</span></span>
        <Chip tone={STATE_TONE[r.state]} title={r.note ?? undefined} testid="consent-request-state">{STATE_LABEL[r.state] ?? r.state}</Chip>
        {r.wants_changes && <Chip tone="text-warn" title={r.note ?? undefined} testid="consent-request-changes">wants changes</Chip>}
        {r.channel && <Chip>{CHANNEL_TEXT[r.channel] ?? r.channel}{r.answered_on ? ` · ${reviewDay(r.answered_on)}` : ""}</Chip>}
        {r.simulated && <Chip tone="text-warn">simulated answer</Chip>}
      </div>
      <div className="flex flex-wrap gap-1.5">
        {orders.slice(0, SHOWN_ORDERS).map((o, i) => (
          <Chip key={i} tone="text-ink"><span className="font-mono tabular-nums">{o.side} {units(o.quantity)} {o.symbol}{o.est_value != null ? ` · ${money(o.est_value)}` : ""}</span></Chip>
        ))}
        {orders.length > SHOWN_ORDERS && <Chip>+{orders.length - SHOWN_ORDERS} more</Chip>}
      </div>
      <div className="flex flex-wrap gap-1.5">
        <Chip>asked {reviewDay(r.asked_on)} · {r.days} d</Chip>
        {last ? (
          <Chip tone="text-ink" testid="consent-request-sent" title={last.by ?? undefined}>sent {reviewDay(last.on)} · {SENT_BY[last.channel] ?? last.channel}{sends.length > 1 ? ` · ${sends.length} times` : ""}</Chip>
        ) : (
          <Chip tone={r.state === "awaiting" ? "text-warn" : "text-ink-muted"} testid="consent-request-sent">not sent from here</Chip>
        )}
        <Chip testid="consent-request-expiry" tone={r.expires_on ? "text-ink" : "text-ink-muted"}>
          {r.expires_on ? `last day ${reviewDay(r.expires_on)}${r.days_left != null ? ` · ${r.days_left} d left` : ""}` : "no last day"}
        </Chip>
        {r.chase_days?.length ? <Chip>chase day {r.chase_days.join(", ")}</Chip> : <Chip>no chase stated</Chip>}
        {r.next_chase_on && <Chip>next chase {reviewDay(r.next_chase_on)}</Chip>}
        {chased.length > 0 && <Chip tone="text-warn" title={chased.map((c) => `day ${c.day}: ${reviewDay(c.on)}`).join(", ")}>{chased.length} chase task{chased.length > 1 ? "s" : ""}</Chip>}
        {r.closed && <Chip tone="text-warn">task raised · nothing placed</Chip>}
      </div>
      {words && (
        <details>
          <summary className="cursor-pointer text-xs text-ink-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">Words sent {reviewDay(words.on)}</summary>
          <pre className="mt-1 whitespace-pre-wrap rounded-md border border-border-soft p-2 font-sans text-xs text-ink-soft" data-testid="consent-request-words">{words.words}</pre>
        </details>
      )}
    </div>
  );
}

export function ConsentRequestsCard({ result }: { result: any }) {
  const rows: any[] = result.requests ?? [];
  const counts: Record<string, number> = result.counts ?? {};
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="consent-requests-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">Trade consent requests</span>
        {result.sent && <Chip tone="text-ok" testid="consent-request-just-sent">sent · {SENT_BY[result.sent.channel] ?? result.sent.channel}</Chip>}
        {result.applies === false && <Chip>no licence asks for consent</Chip>}
        {Object.entries(counts).filter(([, n]) => n > 0).map(([s, n]) => <Chip key={s} tone={STATE_TONE[s]}>{STATE_LABEL[s] ?? s} {n}</Chip>)}
        {result.not_sent > 0 && <Chip tone="text-warn">{result.not_sent} not sent</Chip>}
        {result.no_last_day > 0 && <Chip>{result.no_last_day} with no last day</Chip>}
        {result.scope === "yours" && <Chip>your households</Chip>}
        {result.note && <Chip title={result.note}>no email service</Chip>}
      </div>
      <div className="divide-y divide-border-soft">
        {rows.length === 0 && <div className="px-3 py-2"><Chip>none on record</Chip></div>}
        {rows.map((r) => <Row key={r.consent_id} r={r} />)}
      </div>
      {result.more > 0 && <div className="px-3 py-1.5"><Chip>+{result.more} more</Chip></div>}
    </div>
  );
}
