"""Firm-level Common-Foundation policy — the configurable scaffold every agent inherits.

Stored in `firm.settings['foundation']`; `policy(firm)` merges it over the defaults. Each key is
wired to real behaviour (see callers): the model gateway, PII redaction, surveillance thresholds,
autonomy cap, default guardrails, eval gate and grounding policy."""
from __future__ import annotations

DEFAULTS: dict = {
    # Model gateway
    "fallback_enabled": True,        # try the secondary provider if the primary fails
    "monthly_cost_cap_usd": 0.0,     # 0 = no cap; over cap → live calls blocked, deterministic fallback
    "max_tokens_default": 1200,      # ceiling applied to model calls
    # Security & compliance
    "pii_redaction": True,
    "pii_categories": ["names", "accounts", "emails", "ids"],
    "min_confidence": 0.5,           # actions below this are flagged/held by surveillance
    # Governance & guardrails
    "require_approval_everywhere": False,  # cap every agent at a human checkpoint (no auto-act)
    "default_cgt_budget": 15000,     # fallback CGT budget when a mandate doesn't set one; never on an Indian book (defaults)
    "max_turnover_pct": 0.0,         # 0 = no cap; rebalances above this raise a surveillance flag
    # Eval & quality gates
    "enforce_eval_gate": True,       # block a model/config change unless the golden gates are green
    # Grounding & context
    "require_grounding": False,      # escalate "no firm research cited" from advisory to blocking
    "rag_top_k": 3,                  # retrieval depth for grounded reasoning
    # A persona from public sources (B-202): off until compliance records the lawful basis and switches it on
    "persona_profiling": False,
    "client_portal_consent": False,
    # A client sees which roles opened their file and when (B-591, aurea_core/client_basis.py): off until compliance says.
    "client_access_log": False,
    "persona_basis": "",
    # The disclosure words on every client report and wealth summary (B-499, aurea_core/report_basis.py): compliance's, as
    # written. None until compliance records them, and a report then says none are recorded.
    "report_disclosure": "",
    # Outside agents calling Astra's tools through MCP (B-166, aurea_core/outside_agents.py): off until the administrator
    # switches them on. Off, no key is made and every key already made is refused.
    "outside_agents": False,
    # Sign-in lockout (B-604, aurea_core/access_log.py): no line is assumed. 0 is none, and both must be set for a lockout.
    "signin_lockout_failures": 0,
    "signin_lockout_minutes": 0,
    # How long the security and access log is kept, as the firm states it, and where that comes from (B-636). None is
    # assumed: both are empty until compliance states them. Stating a period removes nothing; nothing here deletes a record.
    "access_log_retention_source": "",
    "access_log_retention": "",
    # What an AI use's bar is measured over (B-628, aurea_core/ai_bar.py): the window and the fewest calls and decided
    # proposals a figure needs. These are the product's own figures, named as that until compliance sets the firm's.
    "ai_bar_window_days": 90,
    "ai_bar_min_calls": 20,
    "ai_bar_min_decided": 10,
    # The share of a family's cases that must pass when Astra runs an evaluation (B-631, aurea_core/ai_eval_run.py).
    # No mark is assumed: 0 is none set, and a run then reports each case and reads not assessed.
    "ai_eval_pass_mark": 0.0,
}


# Keys an individual agent may override (a subset that makes sense per-agent).
OVERRIDABLE = [
    "monthly_cost_cap_usd", "min_confidence", "require_approval_everywhere", "max_tokens_default",
    "require_grounding", "rag_top_k", "default_cgt_budget", "max_turnover_pct", "fallback_enabled",
]


def defaults(firm) -> dict:
    """The platform's defaults as they apply to this firm. The default gain budget is a figure nobody recorded and would
    read as rupees on an Indian book, so there is none there until the firm saves its own (B-425)."""
    from app.aurea_core import markets

    out = dict(DEFAULTS)
    if firm is not None and markets.code(getattr(firm, "jurisdiction", None)) == "IN":
        out["default_cgt_budget"] = None
    return out


async def default_gain_budget(session, firm, agent_key, pol: dict, *, indian_household: bool):
    """The gain budget where a mandate records none: the effective policy's (`pol`). A household taxed in India takes
    only a figure the firm itself saved, on the agent or firm-wide, whatever the firm's own market."""
    if not indian_household:
        return pol.get("default_cgt_budget")
    own = (await agent_overrides(session, firm.id, agent_key)).get("default_cgt_budget")
    if own is not None:
        return own
    return ((getattr(firm, "settings", None) or {}).get("foundation") or {}).get("default_cgt_budget")


def policy(firm) -> dict:
    """The effective foundation policy for a firm (defaults ← stored overrides)."""
    settings = (getattr(firm, "settings", None) or {})
    out = defaults(firm)
    # "sources" beside the policy is which system owns each data domain (app/foundation/owners.py), not a control.
    out.update({k: v for k, v in (settings.get("foundation") or {}).items() if k != "sources"})
    only_sources = set(settings.get("foundation") or {}) == {"sources"}
    # Back-compat: an older top-level pii_redaction toggle.
    if ("foundation" not in settings or only_sources) and "pii_redaction" in settings:
        out["pii_redaction"] = bool(settings["pii_redaction"])
    return out


def merge(base: dict, overrides: dict | None) -> dict:
    """Layer per-agent overrides on top of the firm policy (only known, non-null keys)."""
    out = dict(base)
    for k, v in (overrides or {}).items():
        if k in DEFAULTS and v is not None:
            out[k] = v
    return out


async def agent_overrides(session, firm_id, agent_key) -> dict:
    """The foundation overrides stored on an agent's config (empty if none)."""
    from sqlalchemy import select
    from app.models.tenant import AgentConfig
    cfg = (await session.execute(
        select(AgentConfig).where(AgentConfig.firm_id == firm_id, AgentConfig.agent_key == str(agent_key))
    )).scalar_one_or_none()
    return (cfg.config or {}).get("foundation") or {} if cfg else {}


async def for_agent(session, firm, agent_key) -> dict:
    """The effective policy for one agent: firm policy with its own overrides layered on."""
    base = policy(firm)
    if not agent_key:
        return base
    return merge(base, await agent_overrides(session, firm.id, agent_key))
