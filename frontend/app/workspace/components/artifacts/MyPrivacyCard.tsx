import { reviewDay } from "./ReviewsCard";
import { CardHead, CardShell, Chip } from "./CanvasCardParts";

// A client's own privacy record (aurea_core/client_view.privacy, B-650 and B-651): the notice version given to them, each
// purpose as it stands, and their own open asks. Fixed fields only. The buttons are on the client's page alone: they send
// a request to the adviser or to compliance and record nothing. Figures and chips; the agent's message has the sentences.

type Asks = {
  onWithdraw?: (purpose: string) => void;
  onRequest?: (kind: string) => void;
  busy?: boolean;
  sent?: string | null;
};

/** The body both the card and the client's page show. With no handlers it only reads. */
export function PrivacyPanel({ result, onWithdraw, onRequest, busy, sent }: { result: any } & Asks) {
  const notice = result.notice ?? {};
  const purposes: any[] = result.purposes ?? [];
  const requests: any[] = result.requests ?? [];
  // New Zealand (B-795): no notice register here; the client may ask to see or correct their information, as a task.
  if (result.market === "NZ") {
    return (
      <>
        <div className="flex flex-wrap items-center gap-1.5 px-3 py-2" data-testid="my-privacy-requests">
          <span className="text-xs text-ink-muted">Your information</span>
          {requests.map((q) => q.open ? <Chip key={q.kind} testid="my-privacy-request-open">{q.label} · open with the firm</Chip> : onRequest ? (
            <button key={q.kind} className="btn-outline px-2 py-1 text-xs" disabled={busy} onClick={() => onRequest(q.kind)} data-testid="my-privacy-request-ask">
              {q.label}
            </button>
          ) : <Chip key={q.kind}>{q.label} · none open</Chip>)}
        </div>
        <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2">
          {sent && <span className="chip bg-ok-bg text-ok" data-testid="my-privacy-sent">{sent}</span>}
          <Chip testid="my-privacy-not-recorded">a request records nothing</Chip>
          <Chip>a person records it from your evidence</Chip>
          <Chip testid="my-privacy-response-time">response time · not stated here</Chip>
        </div>
      </>
    );
  }
  return (
    <>
      <div className="flex flex-wrap items-center gap-1.5 px-3 py-2" data-testid="my-privacy-notice">
        <span className="text-xs text-ink-muted">Privacy notice</span>
        {notice.state === "given" ? (
          <>
            <Chip tone="text-ink">version {notice.version ?? "not recorded"}</Chip>
            <Chip>given {reviewDay(notice.on)}</Chip>
            {notice.current ? <Chip tone="text-ok">version in effect</Chip> : <Chip tone="text-warn">{notice.in_effect ? `a newer version is in effect · ${notice.in_effect}` : "no version in effect"}</Chip>}
          </>
        ) : <Chip tone="text-warn">not on file</Chip>}
      </div>
      {purposes.length ? (
        <table className="w-full text-sm" data-testid="my-privacy-purposes">
          <thead>
            <tr className="text-left text-xs text-ink-muted">
              <th className="px-3 py-1.5 font-normal">Purpose</th><th className="px-3 py-1.5 font-normal">Stands</th>
              <th className="px-3 py-1.5 font-normal">Since</th>{onWithdraw && <th className="px-3 py-1.5 font-normal" />}
            </tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {purposes.map((p) => (
              <tr key={p.purpose} data-testid="my-privacy-purpose-row">
                <td className="px-3 py-1.5 text-ink">{p.purpose}</td>
                <td className="px-3 py-1.5">
                  <Chip tone={p.state === "granted" ? "text-ok" : "text-warn"}>{p.state === "granted" ? "consented" : "withdrawn"}</Chip>
                </td>
                <td className="whitespace-nowrap px-3 py-1.5 font-mono text-xs tabular-nums text-ink-muted">{reviewDay(p.on)}</td>
                {onWithdraw && (
                  <td className="px-3 py-1.5 text-right">
                    {p.state !== "granted" ? null : p.ask_open ? <Chip testid="my-privacy-withdraw-open">asked · with your adviser</Chip> : (
                      <button className="btn-outline px-2 py-1 text-xs" disabled={busy} onClick={() => onWithdraw(p.purpose)} data-testid="my-privacy-withdraw-ask">
                        Ask to withdraw
                      </button>
                    )}
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <div className="px-3 py-2" data-testid="my-privacy-purposes"><Chip>no consent by purpose on file</Chip></div>
      )}
      <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="my-privacy-requests">
        <span className="text-xs text-ink-muted">Data requests</span>
        {requests.map((q) => q.open ? <Chip key={q.kind} testid="my-privacy-request-open">{q.label} · open with the firm</Chip> : onRequest ? (
          <button key={q.kind} className="btn-outline px-2 py-1 text-xs" disabled={busy} onClick={() => onRequest(q.kind)} data-testid="my-privacy-request-ask">
            {q.label}
          </button>
        ) : <Chip key={q.kind}>{q.label} · none open</Chip>)}
      </div>
      <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2">
        {sent && <span className="chip bg-ok-bg text-ok" data-testid="my-privacy-sent">{sent}</span>}
        <Chip testid="my-privacy-not-recorded">a request records nothing</Chip>
        <Chip>a person records it from your evidence</Chip>
        <Chip tone="text-warn" testid="my-privacy-response-time">response time · not assessed</Chip>
        <Chip>not on file is not the same as not given</Chip>
      </div>
    </>
  );
}

export function MyPrivacyCard({ result }: { result: any }) {
  const purposes: any[] = result.purposes ?? [];
  return (
    <CardShell testid="my-privacy-card">
      <CardHead title="Your data and consents">
        {result.market === "NZ" ? (
          <Chip>{(result.requests ?? []).filter((q: any) => q.open).length} open with the firm</Chip>
        ) : result.applies ? (
          <>
            <Chip>{purposes.filter((p) => p.state === "granted").length} consented</Chip>
            <Chip>{purposes.filter((p) => p.state !== "granted").length} withdrawn</Chip>
          </>
        ) : <Chip>does not apply here</Chip>}
      </CardHead>
      {result.applies && <PrivacyPanel result={result} />}
    </CardShell>
  );
}
