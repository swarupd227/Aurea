"use client";
import { useState } from "react";
import { KeyRound } from "lucide-react";
import { Card, Spinner } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { api } from "@/lib/api";
import { formatDateFull, who } from "@/lib/format";

// B-641: the model key a firm with no key of its own runs on. Typed here only (a secret stays on the page, never in the
// conversation); shown by its last four; each change carries a reason to the audit log (app/llm/platform_key.py).
const SOURCE: Record<string, { text: string; tone: string }> = {
  platform: { text: "Saved here", tone: "bg-ok-bg text-ok" },
  environment: { text: "Deployment secret", tone: "bg-border-soft text-ink-soft" },
};

export default function PlatformKeyCard({ onChanged }: { onChanged?: () => void }) {
  const { data, loading, refetch } = useApi<any>("/api/superadmin/model-key");
  const [key, setKey] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState<"save" | "clear" | "test" | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [test, setTest] = useState<{ ok: boolean; message: string } | null>(null);

  async function save(value: string, kind: "save" | "clear") {
    setBusy(kind); setErr(null); setTest(null);
    try {
      await api("/api/superadmin/model-key", { method: "PUT", body: { key: value, reason } });
      setKey(""); setReason(""); refetch(); onChanged?.();
    } catch (e: any) {
      setErr(e?.message || "Not saved");
    } finally { setBusy(null); }
  }

  async function runTest() {
    setBusy("test"); setErr(null);
    try { setTest(await api("/api/superadmin/model-key/test", { method: "POST" })); }
    catch (e: any) { setErr(e?.message || "Not tested"); }
    finally { setBusy(null); }
  }

  const src = data?.source ? SOURCE[data.source] : null;
  return (
    <Card className="mb-5" data-testid="platform-key-card">
      <div className="mb-3 flex items-center gap-2 font-medium text-ink">
        <KeyRound size={15} className="text-ink-muted" /> Default model key
      </div>
      {loading || !data ? <Spinner /> : (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-1.5" data-testid="platform-key-state">
            {src
              ? <span className={`chip ${src.tone}`} data-testid="platform-key-source">{src.text}</span>
              : <span className="chip bg-crit-bg text-crit" data-testid="platform-key-source">None</span>}
            {data.ending && <span className="chip bg-border-soft font-mono text-ink-soft">••••{data.ending}</span>}
            {data.set_by && <span className="chip bg-border-soft text-ink-soft">{who(data.set_by)}</span>}
            {data.updated_at && <span className="chip bg-border-soft text-ink-soft tabular-nums">{formatDateFull(data.updated_at)}</span>}
            <span className="chip bg-border-soft text-ink-soft tabular-nums" data-testid="platform-key-firms">
              {data.firms_on_default.length} of {data.firm_count} firms on it
            </span>
            {data.firms_on_default.map((n: string) => <span key={n} className="chip bg-border-soft text-ink-muted">{n}</span>)}
            {test && (
              <span className={`chip ${test.ok ? "bg-ok-bg text-ok" : "bg-crit-bg text-crit"}`} data-testid="platform-key-result">
                {test.ok ? "Accepted" : test.message}
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <input className="input min-w-0 flex-1 font-mono" type="password" autoComplete="off" placeholder="sk-ant-..."
                   value={key} onChange={(e) => setKey(e.target.value)} aria-label="Default model key" data-testid="platform-key-input" />
            <input className="input min-w-0 flex-1" value={reason} onChange={(e) => setReason(e.target.value)}
                   placeholder="Reason" aria-label="Reason" data-testid="platform-key-reason" />
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button className="btn-primary" disabled={!key.trim() || !reason.trim() || busy !== null}
                    onClick={() => save(key, "save")} data-testid="platform-key-save">
              {busy === "save" ? "Saving…" : "Save key"}
            </button>
            <button className="btn-outline text-sm" disabled={!data.source || busy !== null} onClick={runTest} data-testid="platform-key-test">
              {busy === "test" ? "Testing…" : "Test"}
            </button>
            {data.source === "platform" && (
              <button className="btn-ghost text-sm text-crit" disabled={!reason.trim() || busy !== null}
                      onClick={() => save("", "clear")} data-testid="platform-key-clear">
                {busy === "clear" ? "Removing…" : "Remove saved key"}
              </button>
            )}
            {err && <span className="chip bg-crit-bg text-crit" data-testid="platform-key-error">{err}</span>}
          </div>
        </div>
      )}
    </Card>
  );
}
