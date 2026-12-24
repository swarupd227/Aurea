"use client";

/** A client's own answer to a trade consent request, on their own page (aurea_core/client_consent.py, B-598). Buttons,
 * never a conversation tool. Agreeing places the orders, so it takes a second step. Nothing shows while it is off. */
import { useState } from "react";
import { Card, ErrorState } from "@/components/ui";
import { api } from "@/lib/api";
import { money, titleCase, units } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import { reviewDay } from "@/app/workspace/components/artifacts/ReviewsCard";

type Mode = null | "agree" | "change";

const ANSWERED: Record<string, string> = {
  agreed: "You agreed. The orders were sent to be placed.",
  declined: "You declined. Nothing was placed.",
  change: "Sent to your adviser. Nothing was placed.",
};

function Request({ r, onAnswered }: { r: any; onAnswered: (kind: string | null) => void }) {
  const [mode, setMode] = useState<Mode>(null);
  const [words, setWords] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const count = `${r.orders.length} ${r.orders.length === 1 ? "order" : "orders"}`;

  async function answer(kind: "agreed" | "declined" | "change") {
    setBusy(true);
    setError(null);
    try {
      await api(`/api/canvas/consents/${r.recommendation_id}`, {
        body: { given: kind === "agreed", order_digest: r.order_digest, wants_changes: kind === "change", note: words.trim() || null },
      });
      onAnswered(kind);
    } catch (e: any) {
      // A closed or changed request says so; the list is read again so what is shown is what can be answered.
      setError(e?.message || "Your answer was not recorded.");
      onAnswered(null);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-2 py-3 last:pb-0" data-testid="client-consent-request">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="mr-auto text-sm font-medium text-ink">{r.account}</span>
        {r.asked_on && <span className="chip tabular-nums text-ink-muted">asked {reviewDay(r.asked_on)}</span>}
        {r.answer_by && <span className="chip tabular-nums text-warn">answer by {reviewDay(r.answer_by)}</span>}
      </div>
      <div>
        <table className="w-full text-sm" data-testid="client-consent-orders">
          <thead><tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            <th className="py-1 pr-3 font-medium">Order, and about what it is worth</th><th className="py-1 text-right font-medium">Quantity</th>
          </tr></thead>
          <tbody className="divide-y divide-border-soft">
            {r.orders.map((o: any, i: number) => (
              <tr key={i}>
                <td className="py-1.5 pr-3 text-ink">
                  {titleCase(o.side)} {o.name}
                  {o.name !== o.symbol && <span className="ml-1.5 font-mono text-xs text-ink-muted">{o.symbol}</span>}
                  <div className="font-mono text-xs tabular-nums text-ink-soft" data-testid="client-consent-value">
                    {o.est_value == null ? <span className="text-warn">not estimated</span> : `about ${money(o.est_value, r.currency)}`}
                  </div>
                </td>
                <td className="whitespace-nowrap py-1.5 text-right align-top font-mono text-xs tabular-nums text-ink">{units(o.quantity)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {mode === null && (
        <div className="flex flex-wrap gap-2">
          <button className="btn-primary text-sm" data-testid="client-consent-agree" disabled={busy} onClick={() => setMode("agree")}>Agree</button>
          <button className="btn-outline text-sm" data-testid="client-consent-change" disabled={busy} onClick={() => setMode("change")}>I want something changed</button>
          <button className="btn-outline text-sm" data-testid="client-consent-decline" disabled={busy} onClick={() => answer("declined")}>Decline</button>
        </div>
      )}
      {mode === "agree" && (
        <div className="flex flex-wrap items-center gap-2" data-testid="client-consent-confirm-step">
          <span className="chip text-warn">Agreeing places {r.orders.length === 1 ? "this order" : `these ${count}`}</span>
          <button className="btn-primary text-sm" data-testid="client-consent-confirm" disabled={busy} autoFocus onClick={() => answer("agreed")}>
            {busy ? "Sending…" : `Yes, place ${count}`}
          </button>
          <button className="btn-outline text-sm" disabled={busy} onClick={() => setMode(null)}>Back</button>
        </div>
      )}
      {mode === "change" && (
        <div className="space-y-2">
          <textarea className="input w-full text-sm" rows={3} autoFocus value={words} maxLength={1000} aria-label="What you want changed"
            placeholder="What you want changed" data-testid="client-consent-words" onChange={(e) => setWords(e.target.value)} />
          <div className="flex flex-wrap gap-2">
            <button className="btn-primary text-sm" data-testid="client-consent-send" disabled={busy || words.trim().length < 3} onClick={() => answer("change")}>
              {busy ? "Sending…" : "Send to my adviser"}
            </button>
            <button className="btn-outline text-sm" disabled={busy} onClick={() => setMode(null)}>Back</button>
          </div>
        </div>
      )}
      {error && <div className="text-xs text-crit" role="alert" data-testid="client-consent-error">{error}</div>}
    </div>
  );
}

export function ClientConsent() {
  const { data, error, refetch } = useApi<any>("/api/canvas/consents", []);
  const [answered, setAnswered] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const requests: any[] = data?.requests ?? [];
  // A read that failed says so: a request may be waiting with a date on it.
  if (error) return <Card className="mb-4"><ErrorState what="requests waiting for your answer" message={error} onRetry={refetch} /></Card>;
  if (!data?.switched_on || (!requests.length && !answered && !failed)) return null;
  return (
    <Card className="mb-4" data-testid="canvas-consents">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft pb-2.5">
        <span className="mr-auto text-sm font-medium text-ink">Waiting for your answer</span>
        <span className="chip text-ink-muted" title={data.note}>accounts in your own name only</span>
      </div>
      {answered && <div className="pt-3"><span className="chip text-ok" role="status" data-testid="client-consent-answered">{ANSWERED[answered]}</span></div>}
      {failed && <div className="pt-3 text-xs text-crit" role="alert">{failed}</div>}
      <div className="divide-y divide-border-soft">
        {requests.map((r) => (
          <Request key={r.recommendation_id} r={r} onAnswered={(kind) => {
            // A refused answer may take the request off the list, so its reason is kept here too.
            if (kind) { setAnswered(kind); setFailed(null); }
            else setFailed("Your answer was not recorded. The request may have closed or changed: speak to your adviser.");
            refetch();
          }} />
        ))}
      </div>
    </Card>
  );
}
