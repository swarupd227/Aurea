"use client";

import { useState } from "react";
import { Upload } from "lucide-react";
import { Card, Empty } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { withRef } from "@/lib/refs";
import { StatementFileBody } from "@/app/workspace/components/artifacts/StatementFileCard";
import { useViewNav, ViewLink } from "./ViewNav";

const SOURCES: Record<string, [string, string][]> = {
  cas: [["cams_kfintech", "CAMS / KFintech CAS"], ["nsdl", "NSDL CAS"], ["cdsl", "CDSL CAS"]],
  registrar: [["cams", "CAMS"], ["kfintech", "KFintech"]],
  depository: [["nsdl", "NSDL"], ["cdsl", "CDSL"]],
};
const KINDS: [string, string][] = [["cas", "Consolidated account statement"], ["registrar", "Registrar file"], ["depository", "Depository file"]];
const EMPTY = { source_kind: "cas", source: "cams_kfintech", as_of: "", document: "", lines: "" };

/** An Indian firm's statement files on the Reconciliation view (B-470). Loading a file and linking a folio or demat are the
 * conversation's tools behind their Confirm cards, so the controls are offered beside the conversation only. */
export function StatementFilesPanel({ accounts }: { accounts: any[] }) {
  const nav = useViewNav();
  const [fileId, setFileId] = useState("");
  const { data } = useApi<any>(`/api/reconciliation/files${fileId ? `?file_id=${fileId}` : ""}`, [fileId]);
  const [loading, setLoading] = useState(false);
  const [form, setForm] = useState(EMPTY);
  const [link, setLink] = useState({ reference: "", kind: "folio", account_id: "", document: "" });

  if (!data || !data.applies) return null;
  const file = data.file;
  const canAsk = Boolean(nav.say) && data.can_act;
  const outside: string[] = file ? file.references.filter((r: any) => r.state === "outside").map((r: any) => r.reference) : [];
  const ready = form.as_of && form.document.trim().length >= 4 && form.lines.trim();
  const linkReady = link.reference && link.account_id && link.document.trim().length >= 4;

  function ask() {
    nav.say?.(`Load this ${KINDS.find((k) => k[0] === form.source_kind)?.[1].toLowerCase()} (source_kind ${form.source_kind}, source ${form.source}) `
      + `as at ${form.as_of}, from the document "${form.document.trim()}". Lines:\n${form.lines.trim()}`);
    setForm(EMPTY);
    setLoading(false);
  }

  function askLink() {
    const account = accounts.find((a: any) => a.account_id === link.account_id);
    nav.say?.(withRef(
      `Record that ${link.kind} ${link.reference} is the account ${account?.account ?? ""}, from the document "${link.document.trim()}".`,
      "account", link.account_id));
    setLink({ reference: "", kind: "folio", account_id: "", document: "" });
  }

  return (
    <div className="mb-4" data-testid="statement-files">
      <h2 className="mb-2 text-sm font-medium text-ink">Statement files</h2>
      <Card className="mb-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap gap-1.5">
            <span className="chip tabular-nums text-ink-muted">{data.files.length} loaded</span>
            <span className="chip tabular-nums text-ink-muted">tolerance {data.tolerances.units} units</span>
            <span className="chip tabular-nums text-ink-muted">{data.tolerances.paise} paise</span>
            {data.links.length > 0 && <span className="chip tabular-nums text-ink-muted">{data.links.length} folio or demat link(s)</span>}
          </div>
          {canAsk && !loading && (
            <button className="btn-outline text-xs" data-testid="statement-file-load" onClick={() => setLoading(true)}>
              <Upload size={13} className="mr-1.5 inline" /> Load a file
            </button>
          )}
          {!nav.say && data.can_act && (
            <ViewLink href="/workspace?view=/studio/reconciliation" className="btn-outline text-xs">Load in the conversation</ViewLink>
          )}
        </div>
        {canAsk && loading && (
          <div className="mt-4 grid gap-3 cq-md:grid-cols-2" data-testid="statement-file-form">
            <label className="block">
              <div className="tile-label">Kind of file</div>
              <select className="input w-full" value={form.source_kind} aria-label="Kind of file"
                onChange={(e) => setForm({ ...form, source_kind: e.target.value, source: SOURCES[e.target.value][0][0] })}>
                {KINDS.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
              </select>
            </label>
            <label className="block">
              <div className="tile-label">From</div>
              <select className="input w-full" value={form.source} aria-label="From" onChange={(e) => setForm({ ...form, source: e.target.value })}>
                {SOURCES[form.source_kind].map(([k, label]) => <option key={k} value={k}>{label}</option>)}
              </select>
            </label>
            <label className="block">
              <div className="tile-label">Struck as at</div>
              <input type="date" className="input w-full" value={form.as_of} aria-label="Struck as at"
                onChange={(e) => setForm({ ...form, as_of: e.target.value })} />
            </label>
            <label className="block">
              <div className="tile-label">Source document</div>
              <input className="input w-full" value={form.document} aria-label="Statement file document"
                onChange={(e) => setForm({ ...form, document: e.target.value })} />
            </label>
            <label className="block cq-md:col-span-2">
              <div className="tile-label">Lines, CSV with a header: account, isin, units</div>
              <textarea className="input h-40 w-full font-mono text-xs" value={form.lines} aria-label="Statement file lines"
                placeholder="account,isin,units,name,value,holder" onChange={(e) => setForm({ ...form, lines: e.target.value })} />
            </label>
            <div className="flex gap-2 cq-md:col-span-2">
              <button className="btn-primary text-xs" disabled={!ready} data-testid="statement-file-ask" onClick={ask}>Ask Astra</button>
              <button className="btn-outline text-xs" onClick={() => setLoading(false)}>Cancel</button>
            </div>
          </div>
        )}
        {canAsk && outside.length > 0 && (
          <div className="mt-4 grid gap-3 cq-md:grid-cols-4" data-testid="statement-reference-form">
            <select className="input w-full" value={link.reference} aria-label="Folio or demat" onChange={(e) => setLink({ ...link, reference: e.target.value })}>
              <option value="">Folio or demat outside the book</option>
              {outside.map((r) => <option key={r} value={r}>{r}</option>)}
            </select>
            <select className="input w-full" value={link.kind} aria-label="Folio or demat kind" onChange={(e) => setLink({ ...link, kind: e.target.value })}>
              <option value="folio">folio</option>
              <option value="demat">demat</option>
            </select>
            <select className="input w-full" value={link.account_id} aria-label="Account it is" onChange={(e) => setLink({ ...link, account_id: e.target.value })}>
              <option value="">Account it is</option>
              {accounts.map((a: any) => <option key={a.account_id} value={a.account_id}>{a.household ? `${a.household} · ` : ""}{a.account}</option>)}
            </select>
            <input className="input w-full" value={link.document} aria-label="Document for the link" placeholder="Document that shows it"
              onChange={(e) => setLink({ ...link, document: e.target.value })} />
            <button className="btn-outline text-xs cq-md:col-span-4 cq-md:justify-self-start" disabled={!linkReady} data-testid="statement-reference-ask" onClick={askLink}>Ask Astra to link</button>
          </div>
        )}
      </Card>
      {!file ? <Empty>No file loaded.</Empty> : (
        <Card className="overflow-hidden p-0">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
            <select className="input max-w-full py-1 text-xs" value={file.id} aria-label="Statement file shown" data-testid="statement-file-pick"
              onChange={(e) => setFileId(e.target.value)}>
              {data.files.map((f: any) => <option key={f.id} value={f.id}>{f.as_of} · {f.source_label}</option>)}
            </select>
            <span className="max-w-full truncate text-xs text-ink-muted" title={file.document}>{file.document}</span>
          </div>
          <StatementFileBody file={file} breaks={data.breaks_rows} onAsk={canAsk ? (s) => nav.say?.(s) : undefined} />
        </Card>
      )}
    </div>
  );
}
