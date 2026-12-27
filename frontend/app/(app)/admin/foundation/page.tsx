"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { ShieldCheck, BookOpen, CheckCircle2, Network, Lock, BarChart3, AlertTriangle, Cpu, Save, Settings2 } from "lucide-react";
import PageHeader from "@/components/PageHeader";
import { Card, Spinner } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { api, getUser } from "@/lib/api";
import { firmCurrency, firmLocale, firmMarket } from "@/lib/format";

const ICONS: Record<string, any> = {
  governance: ShieldCheck, grounding: BookOpen, eval: CheckCircle2,
  model_gateway: Network, security: Lock, telemetry: BarChart3,
};
const CATS = ["names", "accounts", "emails", "ids"];

export default function Foundation() {
  const { data, loading, refetch } = useApi<any>("/api/admin/foundation");
  const { data: book } = useApi<any>("/api/rulebook");
  const [cfg, setCfg] = useState<any>(null);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [reason, setReason] = useState("");
  const [failed, setFailed] = useState<string | null>(null);
  const [role, setRole] = useState<string | null>(null);
  useEffect(() => setRole(getUser()?.role ?? null), []);
  // Each control is its owner's: compliance sets governance, an administrator the platform (backend rulebook.SETTINGS).
  const ownerOf: Record<string, string> = Object.fromEntries((book?.settings || []).map((s: any) => [s.key, s.owner]));
  const lock = (k: string) => {
    const who = ownerOf[k];
    if (!who || !role) return undefined;
    const mine = (who === "compliance" && role === "compliance") || (who === "an administrator" && role === "admin");
    return mine ? undefined : who === "compliance" ? "Compliance" : "An administrator";
  };

  useEffect(() => { if (data?.policy && !cfg) setCfg({ ...data.policy }); }, [data, cfg]);
  if (loading || !data || !cfg) return <Spinner />;

  const usage = data.usage || {};
  const ev = data.eval || {};
  const set = (k: string, v: any) => setCfg({ ...cfg, [k]: v });
  const toggleCat = (c: string) => {
    const has = (cfg.pii_categories || []).includes(c);
    set("pii_categories", has ? cfg.pii_categories.filter((x: string) => x !== c) : [...(cfg.pii_categories || []), c]);
  };

  async function save() {
    setSaving(true);
    setFailed(null);
    try {
      await api("/api/admin/foundation", { method: "PUT", body: { policy: cfg, reason } });
      setSaved(true); setReason(""); setTimeout(() => setSaved(false), 1500); refetch();
    } catch (e: any) {
      setFailed(e?.message || "Not saved.");
    } finally { setSaving(false); }
  }

  return (
    <div>
      <PageHeader title="Agent controls"
        sub="Settings every agent reads on every run."
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <input className="input w-64" placeholder="Reason for the change (on the audit log)" aria-label="Reason for the change"
              value={reason} onChange={(e) => setReason(e.target.value)} data-testid="foundation-reason" />
            <button className="btn-primary" onClick={save} disabled={saving || !reason.trim()}><Save size={16} /> {saving ? "Saving…" : saved ? "Saved" : "Save configuration"}</button>
          </div>
        } />
      {failed && <p className="mb-4 rounded-lg bg-crit-bg px-3 py-2 text-sm text-crit" role="alert">{failed}</p>}

      {/* Six pillars */}
      <div className="grid md:grid-cols-2 gap-4 mb-6">
        {(data.pillars || []).map((p: any) => {
          const Icon = ICONS[p.key] || Cpu;
          const strong = p.status === "strong";
          return (
            <Card key={p.key}>
              <div className="flex items-start gap-3">
                <span className={`h-10 w-10 rounded-xl flex items-center justify-center shrink-0 ${strong ? "bg-ok-bg text-ok" : "bg-warn-bg text-warn"}`}><Icon size={20} /></span>
                <div className="flex-1 min-w-0">
                  <div className="flex items-center gap-2">
                    <h3 className="font-semibold text-ink">{p.title}</h3>
                    <span className={`chip ${strong ? "bg-ok-bg text-ok" : "bg-warn-bg text-warn"}`}>
                      {strong ? <><CheckCircle2 size={11} /> Inherited</> : <><AlertTriangle size={11} /> {p.status === "attention" ? "Attention" : "Partial"}</>}
                    </span>
                  </div>
                  <p className="text-sm text-ink-soft mt-0.5">{p.summary}</p>
                  <p className="text-xs text-ink-muted mt-1.5">{p.detail}</p>
                </div>
              </div>
            </Card>
          );
        })}
      </div>

      {/* Configuration — wired controls */}
      <Card className="mb-6">
        <div className="font-semibold text-ink mb-1 flex items-center gap-2"><Settings2 size={17} /> Policy configuration</div>
        <p className="text-xs text-ink-muted mb-4">Read by the agents on every run.</p>
        <div className="grid md:grid-cols-2 lg:grid-cols-3 gap-x-6 gap-y-5">

          <Group title="Model gateway" icon={Network}>
            <Toggle label="Fallback to secondary provider" v={cfg.fallback_enabled} on={(b) => set("fallback_enabled", b)} locked={lock("fallback_enabled")} />
            <Num label="Monthly cost cap (USD, 0 = none)" v={cfg.monthly_cost_cap_usd} on={(n) => set("monthly_cost_cap_usd", n)} step={5} locked={lock("monthly_cost_cap_usd")} />
            <Num label="Max tokens per call" v={cfg.max_tokens_default} on={(n) => set("max_tokens_default", n)} step={100} locked={lock("max_tokens_default")} />
            <div className="text-[11px] text-ink-muted">Per-task model selection is in the Models tab.</div>
          </Group>

          <Group title="Security & compliance" icon={Lock}>
            <Toggle label="Mask recognised personal data before model calls" v={cfg.pii_redaction} on={(b) => set("pii_redaction", b)} locked={lock("pii_redaction")} />
            <div>
              <div className="label">Mask categories <Owner who={lock("pii_categories")} /></div>
              <div className="flex flex-wrap gap-2 mt-1">
                {CATS.map((c) => (
                  <button key={c} onClick={() => toggleCat(c)} disabled={!!lock("pii_categories")}
                    className={`chip ${(cfg.pii_categories || []).includes(c) ? "bg-ink text-paper" : "bg-border-soft text-ink-muted"}`}>{c}</button>
                ))}
              </div>
            </div>
            <Num label="Block actions below confidence (%)" v={Math.round((cfg.min_confidence || 0) * 100)} on={(n) => set("min_confidence", n / 100)} step={5} locked={lock("min_confidence")} />
          </Group>

          <Group title="Governance & guardrails" icon={ShieldCheck}>
            <Toggle label="Require human approval everywhere" v={cfg.require_approval_everywhere} on={(b) => set("require_approval_everywhere", b)} locked={lock("require_approval_everywhere")} />
            {/* At a New Zealand firm it is read only for a household taxed elsewhere (B-815). */}
            <Num label={`Default CGT budget (${firmCurrency()})${firmMarket() === "NZ" ? ", households taxed outside New Zealand" : ""}`} v={cfg.default_cgt_budget} on={(n) => set("default_cgt_budget", n)} step={1000} locked={lock("default_cgt_budget")} blank="None on file" />
            <Num label="Max turnover (%, 0 = none)" v={Math.round((cfg.max_turnover_pct || 0) * 100)} on={(n) => set("max_turnover_pct", n / 100)} step={5} locked={lock("max_turnover_pct")} />
          </Group>

          <Group title="Eval & quality gates" icon={CheckCircle2}>
            <Toggle label="Block model/config change unless gates green" v={cfg.enforce_eval_gate} on={(b) => set("enforce_eval_gate", b)} locked={lock("enforce_eval_gate")} />
            <div className="text-xs text-ink-muted">Gates now: <b className={ev.all_green ? "text-ok" : "text-warn"}>{ev.passed}/{ev.total} green</b></div>
          </Group>

          <Group title="Sign-in & access log" icon={Lock}>
            <Num label="Failed sign-ins before a lock (0 = none)" v={cfg.signin_lockout_failures} on={(n) => set("signin_lockout_failures", n)} step={1} locked={lock("signin_lockout_failures")} testid="foundation-lockout-failures" />
            <Num label="Minutes counted, and the lock lasts (0 = none)" v={cfg.signin_lockout_minutes} on={(n) => set("signin_lockout_minutes", n)} step={5} locked={lock("signin_lockout_minutes")} testid="foundation-lockout-minutes" />
            <div className="flex flex-wrap gap-1">
              <span className={`chip ${cfg.signin_lockout_failures > 0 && cfg.signin_lockout_minutes > 0 ? "text-ink-muted" : "text-warn"}`} data-testid="foundation-lockout-state">
                {cfg.signin_lockout_failures > 0 && cfg.signin_lockout_minutes > 0 ? "lockout set" : "no lockout · both figures needed"}
              </span>
            </div>
            <Text label="Source of the log's stated period" v={cfg.access_log_retention_source} on={(t) => set("access_log_retention_source", t)} locked={lock("access_log_retention_source")} blank="None stated" testid="foundation-retention-source" />
            <Text label="Log kept for (the firm's stated period)" v={cfg.access_log_retention} on={(t) => set("access_log_retention", t)} locked={lock("access_log_retention")} blank="Not assessed" testid="foundation-retention" />
            <div className="flex flex-wrap gap-1">
              <span className={`chip ${cfg.access_log_retention && cfg.access_log_retention_source ? "text-ink-muted" : "text-warn"}`} data-testid="foundation-retention-state">
                {cfg.access_log_retention && cfg.access_log_retention_source ? "firm's stated period" : "not assessed"}
              </span>
              <span className="chip text-ink-muted" data-testid="foundation-retention-removes-nothing">removes nothing</span>
            </div>
          </Group>

          <Group title="Grounding & context" icon={BookOpen}>
            <Toggle label="Require firm-research citations" v={cfg.require_grounding} on={(b) => set("require_grounding", b)} locked={lock("require_grounding")} />
            <Num label="RAG retrieval depth (top-k)" v={cfg.rag_top_k} on={(n) => set("rag_top_k", n)} step={1} locked={lock("rag_top_k")} />
          </Group>

        </div>
      </Card>

      {/* Capital Market Assumptions */}
      <CmaPanel />

      {/* Per-agent overrides */}
      <PerAgentOverrides firmPolicy={data.policy} />

      {/* AI use-case inventory (L200-8 §8) */}
      <AIGovernancePanel />

      {/* Telemetry + eval status */}
      <div className="grid lg:grid-cols-2 gap-5">
        <Card>
          <div className="font-semibold text-ink mb-3 flex items-center gap-2"><BarChart3 size={17} /> AI usage & cost</div>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 mb-4">
            <Stat label="Model calls" value={usage.calls ?? 0} />
            <Stat label="Tokens" value={(usage.total_tokens ?? 0).toLocaleString(firmLocale())} />
            <Stat label="Est. cost, all time" value={`$${(usage.est_cost ?? 0).toFixed(2)}`}
              note={usage.unpriced_calls ? `${usage.unpriced_calls} calls not priced` : undefined} />
            <Stat label="This month" value={`$${(usage.month_cost ?? 0).toFixed(2)}`}
              note={usage.monthly_cap ? `cap $${Number(usage.monthly_cap).toLocaleString(firmLocale())}` : "no cap"}
              over={usage.monthly_cap > 0 && (usage.month_cost ?? 0) >= usage.monthly_cap} />
          </div>
          <Mix title="By model" data={usage.by_model} total={usage.calls} />
          <Mix title="By agent" data={usage.by_agent} total={usage.calls} />
          <div className="mt-3 flex flex-wrap items-center gap-1.5 text-xs text-ink-muted">
            <span className="chip tabular-nums text-ink-muted">fallback {(((usage.fallback_rate ?? 0) * 100)).toFixed(0)}%</span>
            <span className="chip tabular-nums text-ink-muted">{usage.redacted_entities ?? 0} values masked</span>
            <span className={`chip tabular-nums ${usage.cut_off_calls ? "text-warn" : "text-ink-muted"}`} data-testid="usage-cut-offs">{usage.cut_off_calls ?? 0} answers cut off</span>
            {usage.prices && <span className="chip tabular-nums text-ink-muted" data-testid="usage-prices" title={`${usage.prices.source} · ${usage.prices.not_applied}`}>list prices read {usage.prices.as_of}</span>}
            {(usage.unpriced_models ?? []).length > 0 && (
              <span className="chip text-warn" data-testid="usage-unpriced" title="A call on a model with no price adds nothing to the cost or to the monthly cap">
                no price: {usage.unpriced_models.join(", ")} · {usage.unpriced_calls} calls
              </span>
            )}
          </div>
        </Card>
        <Card>
          <div className="flex items-center justify-between mb-3">
            <div className="font-semibold text-ink flex items-center gap-2"><CheckCircle2 size={17} /> Eval gates · {ev.agent}</div>
            <span className={`chip ${ev.all_green ? "bg-ok-bg text-ok" : "bg-warn-bg text-warn"}`}>{ev.passed}/{ev.total} green</span>
          </div>
          <div className="space-y-1.5">
            {(ev.cases || []).map((c: any) => (
              <div key={c.key} className="flex items-center gap-2 text-sm">
                {c.passed ? <CheckCircle2 size={14} className="text-ok shrink-0" /> : <AlertTriangle size={14} className="text-crit shrink-0" />}
                <span className="text-ink-soft">{c.name}</span>
                <span className="chip bg-border-soft text-ink-muted ml-auto">{c.category}</span>
              </div>
            ))}
          </div>
        </Card>
      </div>
    </div>
  );
}

function AIGovernancePanel() {
  const { data, refetch } = useApi<any>("/api/admin/ai-governance/summary");
  const { data: useCases, refetch: refetchUseCases } = useApi<any>("/api/admin/ai-governance/use-cases");
  const [busy, setBusy] = useState<string | null>(null);

  if (!data) return null;

  const TIER_COLOR: Record<string, string> = {
    high: "bg-crit-bg text-crit", medium: "bg-warn-bg text-warn", low: "bg-border-soft text-ink-muted",
  };

  async function markReviewed(id: string) {
    setBusy(id);
    try {
      await api(`/api/admin/ai-governance/use-cases/${id}`, { method: "PATCH", body: { mark_reviewed: true } });
      await Promise.all([refetch(), refetchUseCases()]);
    } finally {
      setBusy(null);
    }
  }

  const overdueKeys = new Set((data.overdue_review as any[]).map((r) => r.use_case_key));
  // The agents and the conversation are on the AI register, read from the code (B-627): this list keeps what the
  // register does not carry row by row, the high-stakes tools and the planning engines.
  const rows = ((useCases?.items || []) as any[]).filter((u) => u.category === "tool" || u.category === "model");
  // A planning engine shows the assumption version it runs on today, beside its review (B-189).
  const modelOf = new Map(((data.models ?? []) as any[]).map((m) => [m.use_case_key, m]));

  return (
    <Card className="mb-6">
      <div className="flex items-center justify-between mb-1">
        <div className="font-semibold text-ink flex items-center gap-2"><Cpu size={17} /> Tools and planning engines</div>
        <span className="flex flex-wrap items-center gap-1.5">
          <span className="chip tabular-nums text-ink-muted">{rows.length} listed</span>
          <span className="chip tabular-nums text-ink-muted">{rows.filter((u) => u.risk_tier === "high").length} high tier</span>
          <Link href="/studio/ai-register" className="chip text-ink underline-offset-2 hover:underline" data-testid="ai-inventory-register-link">Agents, conversation and changes: AI register</Link>
        </span>
      </div>
      <div className="divide-y divide-border-soft max-h-96 overflow-y-auto mt-3">
        {rows.map((u: any) => (
          <div key={u.id} className="py-2.5 flex items-center gap-3">
            {overdueKeys.has(u.use_case_key)
              ? <AlertTriangle size={15} className="text-warn shrink-0" />
              : <CheckCircle2 size={15} className="text-ok shrink-0" />}
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2 flex-wrap">
                <span className="font-medium text-ink text-sm">{u.name}</span>
                <span className={`chip ${TIER_COLOR[u.risk_tier]}`}>{u.risk_tier}</span>
                {u.tier_basis === "seeded" && <span className="chip bg-border-soft text-warn" data-testid="ai-inventory-seeded">seeded</span>}
                <span className="chip bg-border-soft text-ink-muted">{u.category}</span>
                {modelOf.has(u.use_case_key) && (
                  <span className="chip bg-border-soft text-ink-muted font-mono" data-testid={`ai-model-assumptions-${u.use_case_key}`}
                    title={modelOf.get(u.use_case_key).method}>
                    {modelOf.get(u.use_case_key).assumptions.source} assumptions · v{modelOf.get(u.use_case_key).assumptions.version}
                  </span>
                )}
              </div>
              <div className="text-xs text-ink-muted mt-0.5">
                {u.owner} · {u.last_reviewed_at ? `reviewed ${u.last_reviewed_at.slice(0, 10)}` : "never reviewed"}
              </div>
            </div>
            <button className="btn-outline text-xs shrink-0" disabled={busy === u.id} onClick={() => markReviewed(u.id)}>
              {busy === u.id ? "Saving…" : "Mark reviewed"}
            </button>
          </div>
        ))}
      </div>
    </Card>
  );
}

function PerAgentOverrides({ firmPolicy }: { firmPolicy: any }) {
  const { data: cat } = useApi<any[]>("/api/agents/catalogue");
  const { data: cfgs, refetch } = useApi<any[]>("/api/admin/agents");
  const [open, setOpen] = useState<string | null>(null);
  const [draft, setDraft] = useState<any>({});
  const [busy, setBusy] = useState(false);
  if (!cat) return null;
  const byKey: Record<string, any> = {};
  (cfgs || []).forEach((c) => (byKey[c.agent_key] = c.config?.foundation || {}));

  function edit(key: string) {
    const f = byKey[key] || {};
    setDraft({
      monthly_cost_cap_usd: f.monthly_cost_cap_usd ?? "",
      min_confidence: f.min_confidence != null ? Math.round(f.min_confidence * 100) : "",
      max_tokens_default: f.max_tokens_default ?? "",
      rag_top_k: f.rag_top_k ?? "",
      require_approval_everywhere: f.require_approval_everywhere === undefined ? "" : String(f.require_approval_everywhere),
      require_grounding: f.require_grounding === undefined ? "" : String(f.require_grounding),
    });
    setOpen(open === key ? null : key);
  }
  async function save(key: string) {
    setBusy(true);
    const f: any = {};
    if (draft.monthly_cost_cap_usd !== "") f.monthly_cost_cap_usd = Number(draft.monthly_cost_cap_usd);
    if (draft.min_confidence !== "") f.min_confidence = Number(draft.min_confidence) / 100;
    if (draft.max_tokens_default !== "") f.max_tokens_default = Number(draft.max_tokens_default);
    if (draft.rag_top_k !== "") f.rag_top_k = Number(draft.rag_top_k);
    if (draft.require_approval_everywhere !== "") f.require_approval_everywhere = draft.require_approval_everywhere === "true";
    if (draft.require_grounding !== "") f.require_grounding = draft.require_grounding === "true";
    try { await api(`/api/admin/agents/${key}`, { method: "PATCH", body: { config: { foundation: f } } }); setOpen(null); refetch(); }
    finally { setBusy(false); }
  }

  return (
    <Card className="mb-6">
      <div className="font-semibold text-ink mb-1 flex items-center gap-2"><Cpu size={17} /> Per-agent overrides</div>
      <p className="text-xs text-ink-muted mb-3">Tune any agent independently — blank fields inherit the firm policy above.</p>
      <div className="divide-y divide-border-soft">
        {cat.map((a) => {
          const ov = byKey[a.agent_key] || {};
          const n = Object.keys(ov).length;
          const isOpen = open === a.agent_key;
          return (
            <div key={a.agent_key} className="py-2">
              <button onClick={() => edit(a.agent_key)} className="w-full flex items-center gap-2 text-left">
                <span className="text-sm font-medium text-ink flex-1">{a.name}</span>
                {n > 0 ? <span className="chip bg-info-bg text-info">{n} override{n > 1 ? "s" : ""}</span>
                       : <span className="chip bg-border-soft text-ink-muted">inherits firm</span>}
                <span className="text-xs text-ink-muted">{isOpen ? "Close" : "Edit"}</span>
              </button>
              {isOpen && (
                <div className="mt-3 grid sm:grid-cols-3 gap-3">
                  <OvNum label={`Cost cap $ (firm ${firmPolicy.monthly_cost_cap_usd || 0})`} v={draft.monthly_cost_cap_usd} on={(x: any) => setDraft({ ...draft, monthly_cost_cap_usd: x })} />
                  <OvNum label={`Min confidence % (firm ${Math.round((firmPolicy.min_confidence || 0) * 100)})`} v={draft.min_confidence} on={(x: any) => setDraft({ ...draft, min_confidence: x })} />
                  <OvNum label={`Max tokens (firm ${firmPolicy.max_tokens_default})`} v={draft.max_tokens_default} on={(x: any) => setDraft({ ...draft, max_tokens_default: x })} />
                  <OvNum label={`RAG top-k (firm ${firmPolicy.rag_top_k})`} v={draft.rag_top_k} on={(x: any) => setDraft({ ...draft, rag_top_k: x })} />
                  <OvSel label="Require approval" v={draft.require_approval_everywhere} on={(x: any) => setDraft({ ...draft, require_approval_everywhere: x })} />
                  <OvSel label="Require grounding" v={draft.require_grounding} on={(x: any) => setDraft({ ...draft, require_grounding: x })} />
                  <div className="sm:col-span-3 flex justify-end">
                    <button className="btn-primary text-sm" disabled={busy} onClick={() => save(a.agent_key)}><Save size={14} /> {busy ? "Saving…" : "Save override"}</button>
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </Card>
  );
}
function OvNum({ label, v, on }: any) {
  return (
    <div>
      <label className="label">{label}</label>
      <input type="number" className="input" placeholder="inherit" value={v} onChange={(e) => on(e.target.value)} />
    </div>
  );
}
function OvSel({ label, v, on }: any) {
  return (
    <div>
      <label className="label">{label}</label>
      <select className="input" value={v} onChange={(e) => on(e.target.value)}>
        <option value="">Inherit</option><option value="true">On</option><option value="false">Off</option>
      </select>
    </div>
  );
}

const CMA_CLASSES = ["equity", "fixed_income", "cash", "alternatives", "property", "commodity", "multi_asset"] as const;
const CMA_LABELS: Record<string, string> = {
  equity: "Equity", fixed_income: "Fixed income", cash: "Cash",
  alternatives: "Alternatives", property: "Property", commodity: "Commodity", multi_asset: "Multi-asset",
};

function CmaPanel() {
  const { data, loading, refetch } = useApi<any>("/api/admin/foundation/cmas");
  const [draft, setDraft] = useState<Record<string, [string, string]>>({});
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    if (data?.effective && Object.keys(draft).length === 0) {
      const init: Record<string, [string, string]> = {};
      for (const cls of CMA_CLASSES) {
        const [r, v] = data.effective[cls] || [0, 0];
        init[cls] = [String(Math.round(r * 1000) / 10), String(Math.round(v * 1000) / 10)];
      }
      setDraft(init);
    }
  }, [data]);

  async function save() {
    setSaving(true);
    const cmas: Record<string, number[]> = {};
    for (const cls of CMA_CLASSES) {
      const [r, v] = draft[cls] || ["0", "0"];
      cmas[cls] = [Number(r) / 100, Number(v) / 100];
    }
    try {
      await api("/api/admin/foundation/cmas", { method: "PUT", body: { cmas } });
      setSaved(true); setTimeout(() => setSaved(false), 1500); refetch();
    } finally { setSaving(false); }
  }

  if (loading || !data) return null;

  return (
    <Card className="mb-6">
      <div className="flex items-center justify-between mb-1">
        <div className="font-semibold text-ink flex items-center gap-2"><BarChart3 size={17} /> Capital Market Assumptions (CMAs)</div>
        <button className="btn-outline text-xs py-0.5 px-3" onClick={save} disabled={saving}>
          <Save size={13} /> {saving ? "Saving…" : saved ? "Saved" : "Save CMAs"}
        </button>
      </div>
      <p className="text-xs text-ink-muted mb-4">Firm-level return and volatility assumptions used by the planning & projection engine. Enter as percentages (e.g. 7.5 for 7.5%). Defaults shown if no overrides.</p>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-border">
              <th className="text-left py-1.5 pr-4 text-ink-muted font-medium">Asset class</th>
              <th className="text-left py-1.5 pr-4 text-ink-muted font-medium">Expected return %</th>
              <th className="text-left py-1.5 text-ink-muted font-medium">Volatility %</th>
            </tr>
          </thead>
          <tbody>
            {CMA_CLASSES.map((cls) => {
              const [r, v] = draft[cls] || ["", ""];
              const isOverridden = data.overrides?.[cls] != null;
              return (
                <tr key={cls} className="border-b border-border-soft last:border-0">
                  <td className="py-1.5 pr-4 text-ink font-medium">
                    {CMA_LABELS[cls]}
                    {isOverridden && <span className="ml-2 chip bg-info-bg text-info text-[10px]">overridden</span>}
                  </td>
                  <td className="py-1.5 pr-4">
                    <input type="number" step="0.1" className="input w-24 text-sm" value={r}
                      onChange={(e) => setDraft({ ...draft, [cls]: [e.target.value, v] })} />
                  </td>
                  <td className="py-1.5">
                    <input type="number" step="0.1" className="input w-24 text-sm" value={v}
                      onChange={(e) => setDraft({ ...draft, [cls]: [r, e.target.value] })} />
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function Group({ title, icon: Icon, children }: any) {
  return (
    <div className="space-y-2.5">
      <div className="tile-label flex items-center gap-1.5"><Icon size={13} /> {title}</div>
      {children}
    </div>
  );
}
/** A control another role sets: shown, not editable, with whose it is (aurea_core/rulebook.py). */
function Owner({ who }: { who?: string }) {
  return who ? <span className="chip bg-border-soft text-ink-muted text-[10px]">{who} sets this</span> : null;
}
function Toggle({ label, v, on, locked }: { label: string; v: boolean; on: (b: boolean) => void; locked?: string }) {
  return (
    <div className="flex items-center justify-between gap-2">
      <span className="text-sm text-ink-soft">{label} <Owner who={locked} /></span>
      <button onClick={() => on(!v)} disabled={!!locked} className={`h-6 w-11 rounded-full transition-colors relative shrink-0 disabled:opacity-50 ${v ? "bg-ok" : "bg-border"}`}>
        <span className={`absolute top-1 h-4 w-4 rounded-full bg-ink shadow-sm transition-all ${v ? "left-6" : "left-1"}`} />
      </button>
    </div>
  );
}
/** `blank`: what an unrecorded figure reads, for a setting that may have none. Left empty it stays unrecorded, not zero. */
function Num({ label, v, on, step = 1, locked, blank, testid }: { label: string; v: number | null; on: (n: any) => void; step?: number; locked?: string; blank?: string; testid?: string }) {
  return (
    <div>
      <label className="label">{label} <Owner who={locked} /></label>
      <input type="number" className="input disabled:opacity-50" step={step} value={v ?? (blank ? "" : 0)} placeholder={blank} disabled={!!locked} data-testid={testid} aria-label={label}
        onChange={(e) => on(blank && e.target.value === "" ? null : Number(e.target.value))} />
    </div>
  );
}
/** A control in the firm's own words (a stated period, its source). Empty stays unstated. */
function Text({ label, v, on, locked, blank, testid }: { label: string; v: string | null; on: (t: string) => void; locked?: string; blank?: string; testid?: string }) {
  return (
    <div>
      <label className="label">{label} <Owner who={locked} /></label>
      <input type="text" className="input disabled:opacity-50" value={v ?? ""} placeholder={blank} disabled={!!locked} maxLength={400} data-testid={testid} aria-label={label}
        onChange={(e) => on(e.target.value)} />
    </div>
  );
}
function Stat({ label, value, note, over }: { label: string; value: any; note?: string; over?: boolean }) {
  return (
    <div className="rounded-lg border border-border bg-surface p-3">
      <div className="text-[11px] uppercase tracking-wide text-ink-muted">{label}</div>
      <div className={`text-lg font-semibold tabular-nums ${over ? "text-crit" : "text-ink"}`}>{value}</div>
      {note && <div className={`text-xs tabular-nums ${over ? "text-crit" : "text-ink-muted"}`}>{over ? `at or over ${note}` : note}</div>}
    </div>
  );
}
function Mix({ title, data, total }: { title: string; data: Record<string, number>; total: number }) {
  const entries = Object.entries(data || {}).slice(0, 5);
  if (entries.length === 0) return null;
  return (
    <div className="mb-3">
      <div className="tile-label mb-1">{title}</div>
      <div className="space-y-1">
        {entries.map(([k, n]) => (
          <div key={k} className="flex items-center gap-2 text-xs">
            <span className="text-ink-soft w-40 truncate">{k.replace(/_/g, " ")}</span>
            <div className="flex-1 h-2 rounded-full bg-border-soft overflow-hidden"><div className="h-full bg-ink-muted" style={{ width: `${total ? (n / total) * 100 : 0}%` }} /></div>
            <span className="text-ink-muted tabular-nums w-8 text-right">{n}</span>
          </div>
        ))}
      </div>
    </div>
  );
}
