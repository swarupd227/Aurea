"use client";

import { useState } from "react";
import { Upload } from "lucide-react";
import { Card, ErrorState, SkeletonCard } from "@/components/ui";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { withRef } from "@/lib/refs";
import { AddedTable, CountChips, Differences, PriceFiles, SeriesTable, type PriceFile } from "@/app/workspace/components/artifacts/PriceHistoryCard";
import { reviewDay } from "@/app/workspace/components/artifacts/ReviewsCard";
import { useViewNav } from "./ViewNav";

/** Price history from a file the person obtained (B-444). The file stays on the page, as the CSV import does: it is
 * read here, what it would add is shown, and only a confirm loads it. Beside the conversation, withdrawing a file is
 * asked of Astra and waits on its Confirm card. */
export function PriceHistoryPanel() {
  const nav = useViewNav();
  const { data, loading, error, refetch } = useApi<any>("/api/price-history");
  const [file, setFile] = useState<{ name: string; text: string } | null>(null);
  const [source, setSource] = useState("");
  const [symbol, setSymbol] = useState("");
  const [preview, setPreview] = useState<any>(null);
  const [done, setDone] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const [withdrawing, setWithdrawing] = useState<string | null>(null);
  const [reason, setReason] = useState("");

  if (error) return <Card className="mt-4"><ErrorState message={error} onRetry={refetch} what="price history" /></Card>;
  if (loading || !data) return <div className="mt-4"><SkeletonCard rows={3} /></div>;

  const body = (f: { name: string; text: string }) => ({ csv_text: f.text, file_name: f.name.slice(0, 200), source: source.trim() || undefined, symbol: symbol.trim() || undefined });

  async function look(f: { name: string; text: string }) {
    setFailed(null); setPreview(null); setDone(null); setBusy(true);
    try {
      setPreview(await api("/api/price-history/preview", { body: body(f) }));
    } catch (e: any) {
      setFailed(e?.message || "Not read.");
    } finally {
      setBusy(false);
    }
  }
  async function choose(chosen: File | undefined) {
    if (!chosen) return;
    const next = { name: chosen.name, text: await chosen.text() };
    setFile(next);
    await look(next);
  }
  async function confirm() {
    if (!file) return;
    setFailed(null); setBusy(true);
    try {
      setDone(await api("/api/price-history", { body: body(file) }));
      setFile(null); setPreview(null); setSource(""); setSymbol("");
      await refetch();
      nav.changed();
    } catch (e: any) {
      setFailed(e?.message || "Not loaded.");
    } finally {
      setBusy(false);
    }
  }
  function ask(f: PriceFile) {
    if (nav.say) {
      return nav.say(withRef(`Withdraw the price history ${f.file_name ? `file ${f.file_name}` : "given in the conversation"}, loaded by ${f.loaded_by} on ${reviewDay(f.loaded_on)}.`,
        "price_import", f.import_id));
    }
    setWithdrawing(f.import_id); setReason(""); setFailed(null);
  }
  async function withdraw() {
    if (!withdrawing) return;
    setBusy(true); setFailed(null);
    try {
      await api(`/api/price-history/${withdrawing}/withdraw`, { body: { reason: reason.trim() } });
      setWithdrawing(null); setDone(null);
      await refetch();
      nav.changed();
    } catch (e: any) {
      setFailed(e?.message || "Not withdrawn.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card className="mt-4 overflow-hidden p-0">
      <div data-testid="price-history-panel">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-4 py-3">
          <div className="text-sm font-semibold text-ink">History from files</div>
          <div className="flex flex-wrap gap-1.5">
            <span className="chip text-ink-muted">for measuring returns</span>
            <span className="chip text-ink-muted">values nothing · fills nothing</span>
            <span className="chip text-ink-muted">nothing downloaded</span>
          </div>
        </div>

        {data.can_load && (
          <div className="border-b border-border-soft px-4 py-3">
            <div className="flex flex-wrap items-center gap-2">
              <input className="input w-72 text-xs" placeholder="Where the file came from" aria-label="Where the file came from"
                value={source} maxLength={300} onChange={(e) => setSource(e.target.value)} data-testid="price-history-source" />
              <input className="input w-40 text-xs" placeholder="Symbol, if not in file" aria-label="Instrument symbol, if the file names none"
                value={symbol} maxLength={32} onChange={(e) => setSymbol(e.target.value)} onBlur={() => file && look(file)} />
              <label className="btn-ghost cursor-pointer text-xs">
                <Upload size={12} /> Choose file
                <input type="file" accept=".csv,.txt,text/csv,text/plain" className="sr-only" aria-label="Price or NAV history file"
                  onChange={(e) => { choose(e.target.files?.[0]); e.target.value = ""; }} data-testid="price-history-file" />
              </label>
              <span className="chip text-ink-muted">AMFI NAV file or CSV</span>
              {failed && <span className="chip text-crit" role="alert">{failed}</span>}
            </div>
          </div>
        )}

        {preview && file && (
          <div className="border-b border-border-soft" data-testid="price-history-preview">
            <div className="flex flex-wrap items-center gap-1.5 px-4 py-2">
              <span className="chip text-ink">{file.name}</span>
              <span className="chip text-ink-muted">{preview.format_text}</span>
              <CountChips counts={preview.counts} />
              {preview.unknown.slice(0, 5).map((u: any) => <span key={u.code} className="chip text-ink-muted">unknown {u.code}</span>)}
            </div>
            <AddedTable rows={preview.instruments} />
            <Differences rows={preview.differences} />
            <div className="flex flex-wrap items-center gap-2 px-4 py-2">
              <button className="btn-primary text-xs" disabled={busy || !preview.can_load || source.trim().length < 3} onClick={confirm} data-testid="price-history-load">
                Load {preview.counts.added} date(s)
              </button>
              <button className="btn-ghost text-xs" disabled={busy} onClick={() => { setPreview(null); setFile(null); setFailed(null); }}>Not now</button>
              {preview.can_load && source.trim().length < 3 && <span className="chip text-warn">say where it came from</span>}
            </div>
          </div>
        )}

        {done && (
          <div className="border-b border-border-soft px-4 py-2" role="status" data-testid="price-history-done">
            <CountChips counts={done.counts} />
          </div>
        )}

        {data.instruments.length > 0 && <div className="border-b border-border-soft"><SeriesTable rows={data.instruments} /></div>}

        {data.imports.length === 0 ? <div className="px-4 py-3"><span className="chip text-ink-muted">no file loaded</span></div> : (
          <PriceFiles files={data.imports} action={(f) => !data.can_load ? null : withdrawing === f.import_id ? (
            <span className="flex flex-wrap items-center gap-1.5">
              <input className="input w-56 text-xs" placeholder="Reason" aria-label="Reason for withdrawing" value={reason} onChange={(e) => setReason(e.target.value)} />
              <button className="btn-primary text-xs" disabled={busy || reason.trim().length < 3} onClick={withdraw}>Confirm</button>
              <button className="btn-ghost text-xs" onClick={() => setWithdrawing(null)}>Not now</button>
            </span>
          ) : (
            <button className="btn-ghost text-xs" data-testid="price-history-withdraw" onClick={() => ask(f)}>Withdraw</button>
          )} />
        )}
      </div>
    </Card>
  );
}
