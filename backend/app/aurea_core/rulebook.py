"""The firm's rulebook and agent controls, and who may change them.

The rules are the regime's (`compliance/ontology.py`), each with its law, so a new rule is code. What a firm may change is
whether a rule is checked and how severe a breach is: a high breach blocks the proposal and pauses the agent that raised
it. That is compliance's decision, with a reason, on the audit log. The agent controls (`core/foundation.py`) split the
same way: the governance settings (approval everywhere, minimum confidence, turnover cap, default tax budget, research
required, PII redaction) are compliance's, and the platform settings (model fallback, cost cap, tokens, eval gate,
retrieval depth) the administrator's. Nothing here assesses anything; `compliance/engine.py` reads what is set.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.compliance.ontology import current_id, current_ids, framework_for
from app.core import foundation
from app.core.db import utcnow
from app.models.compliance import ComplianceCheck
from app.models.enums import UserRole
from app.models.identity import AuditEvent, User
from app.models.tenant import Firm

SEVERITIES = ("high", "medium", "low")
SEVERITY_EFFECT = {"high": "a breach blocks the proposal and pauses the agent that raised it",
                   "medium": "a breach is flagged for review", "low": "a breach is noted"}
IMPACT_DAYS = 90
TEXT_MAX = 400
TEXT_LIMITS = {"report_disclosure": 2000}     # a disclosure block runs longer than a one-line control

# setting -> (label, kind, owner)
SETTINGS: dict[str, tuple[str, str, UserRole]] = {
    "require_approval_everywhere": ("Approval needed everywhere, whatever an agent's tier", "bool", UserRole.COMPLIANCE),
    "min_confidence": ("Proposals below this confidence are flagged", "share", UserRole.COMPLIANCE),
    "max_turnover_pct": ("Rebalances above this turnover are flagged (0 is no cap)", "share", UserRole.COMPLIANCE),
    "default_cgt_budget": ("Tax budget where a mandate sets none", "money", UserRole.COMPLIANCE),
    "require_grounding": ("Advice must cite firm research, or it is a high breach", "bool", UserRole.COMPLIANCE),
    "pii_redaction": ("Names on file and recognised identifiers are masked before model calls", "bool", UserRole.COMPLIANCE),
    "pii_categories": ("What is masked: names, accounts, emails, ids", "list", UserRole.COMPLIANCE),
    # A persona from public sources (B-202, aurea_core/persona.py): profiling needs a lawful basis, so it is off until
    # compliance switches it on with the basis in the privacy notice's words.
    "persona_profiling": ("Persona from public sources runs (needs a lawful basis)", "bool", UserRole.COMPLIANCE),
    "persona_basis": ("Lawful basis for profiling, in the privacy notice's words", "text", UserRole.COMPLIANCE),
    # The firm's own disclosure words, printed on every client report and wealth summary (B-499, report_basis.py).
    "report_disclosure": ("Disclosure words on every client report and wealth summary", "text", UserRole.COMPLIANCE),
    # Outside agents calling Astra's tools as a named person, through MCP (B-166, aurea_core/outside_agents.py).
    # A client answers their own consent request, signed in (aurea_core/client_consent.py). Off until counsel has been asked.
    "client_portal_consent": ("Clients may answer a trade consent request on their own page", "bool", UserRole.COMPLIANCE),
    "client_access_log": ("Clients see which roles at the firm opened their file, and when", "bool", UserRole.COMPLIANCE),
    "outside_agents": ("Outside agents may call Astra's tools through MCP, with a person's key", "bool", UserRole.ADMIN),
    # Sign-in lockout (B-604, aurea_core/access_log.py). No figure is assumed: both are 0 until the administrator sets them.
    "signin_lockout_failures": ("Failed sign-ins on one account before it is locked (0 is no lockout)", "number", UserRole.ADMIN),
    "signin_lockout_minutes": ("Minutes those failures are counted over, and the lock lasts (0 is no lockout)", "number", UserRole.ADMIN),
    # How long the security and access log is kept (B-636, aurea_core/access_log.py): the firm's own statement, in its words,
    # with where it comes from. None is assumed. Stating it removes nothing: nothing here deletes a record.
    "access_log_retention_source": ("Where the stated period for the security and access log comes from (the firm's policy or the rule, by name)", "text", UserRole.COMPLIANCE),
    "access_log_retention": ("How long the security and access log is kept, as the firm states it (stating it removes nothing)", "text", UserRole.COMPLIANCE),
    # What an AI use's bar is measured over (B-628, aurea_core/ai_bar.py), and the pass mark of an evaluation Astra runs
    # (B-631, aurea_core/ai_eval_run.py). Compliance's, because they decide what a figure on the register can be trusted for.
    "ai_bar_window_days": ("Days an AI use's bar is measured over", "number", UserRole.COMPLIANCE),
    "ai_bar_min_calls": ("Fewest model calls before an AI use's latency or cost is measured", "number", UserRole.COMPLIANCE),
    "ai_bar_min_decided": ("Fewest decided proposals before an AI use's approval rate is measured", "number", UserRole.COMPLIANCE),
    "ai_eval_pass_mark": ("Share of a family's cases that must pass in an evaluation Astra runs (0 is none set)", "share", UserRole.COMPLIANCE),
    "fallback_enabled": ("Fall back to the second model provider", "bool", UserRole.ADMIN),
    "monthly_cost_cap_usd": ("Monthly model cost cap, USD (0 is none)", "number", UserRole.ADMIN),
    "max_tokens_default": ("Most tokens per model call", "number", UserRole.ADMIN),
    "enforce_eval_gate": ("A model or config change needs the evaluation gates green", "bool", UserRole.ADMIN),
    "rag_top_k": ("Research passages read per question", "number", UserRole.ADMIN),
}


# A figure that is a count or a number of days: nought would measure on nothing.
AT_LEAST_ONE = frozenset({"ai_bar_window_days", "ai_bar_min_calls", "ai_bar_min_decided"})


class RulebookError(Exception):
    """A change that cannot be made, in words a person can act on."""


def _config(firm: Firm) -> tuple[set[str], dict[str, str]]:
    c = (firm.settings or {}).get("compliance") or {}
    # Read under the ids the pack carries now: a rule switched off under an id it used to have stays off (ontology.RENAMED).
    return current_ids(set(c.get("disabled") or [])), current_ids(dict(c.get("severity") or {}))


def owner_word(role: UserRole) -> str:
    return "compliance" if role == UserRole.COMPLIANCE else "an administrator"


async def _fired(session: AsyncSession, firm: Firm) -> dict[str, int]:
    """How often each rule failed in the last 90 days."""
    since = utcnow() - timedelta(days=IMPACT_DAYS)
    out: dict[str, int] = {}
    for results in (await session.execute(select(ComplianceCheck.results).where(
            ComplianceCheck.firm_id == firm.id, ComplianceCheck.created_at >= since))).scalars().all():
        for r in results or []:
            if r.get("status") == "fail":
                rid = current_id(r.get("rule_id"))      # an assessment stored before a rule was renumbered
                out[rid] = out.get(rid, 0) + 1
    return out


async def for_firm(session: AsyncSession, firm: Firm) -> dict:
    fw = framework_for(firm)
    disabled, sev = _config(firm)
    fired = await _fired(session, firm)
    pol = foundation.policy(firm)
    stored = (firm.settings or {}).get("foundation") or {}
    reach = applies_to(firm)
    return {
        "regime": fw.regime, "name": fw.name, "version": fw.version, "authority": fw.authority,
        "rules": [{"id": r.id, "code": r.code, "citation": r.citation, "title": r.title, "category": r.category,
                   "severity": sev.get(r.id, r.severity), "default_severity": r.severity, "enabled": r.id not in disabled,
                   "applies_to": list(r.applies_to), "fired_90d": fired.get(r.id, 0)} for r in fw.rules],
        "settings": [{"key": k, "label": label, "kind": kind, "value": pol.get(k), "default": foundation.defaults(firm).get(k),
                      "set_by_firm": k in stored, "owner": owner_word(who), **({"applies_to": reach[k]} if k in reach else {})}
                     for k, (label, kind, who) in SETTINGS.items()],
        "impact_days": IMPACT_DAYS,
    }


async def prepare_rule(session: AsyncSession, firm: Firm, *, rule_id: str | None, enabled=None, severity: str | None = None,
                       reason: str | None) -> dict:
    fw = framework_for(firm)
    wanted = current_id((rule_id or "").strip())
    named = [r for r in fw.rules if r.id == wanted] or [r for r in fw.rules if r.code == wanted]
    if not named:
        raise RulebookError(f"No rule {rule_id!r} in {fw.name}; read_compliance_rules lists them.")
    if len(named) > 1:     # a code is a section of the law, and several rules can rest on one: never take the first
        raise RulebookError(f"{wanted} is the code of {len(named)} rules in {fw.name}: "
                            + "; ".join(f"{r.id} ({r.title})" for r in named) + ". Give the rule's id.")
    rule = named[0]
    reason = (reason or "").strip()
    if not reason:
        raise RulebookError("Give the reason for the change; it goes on the audit log beside the rule.")
    if severity is not None and str(severity).lower() not in SEVERITIES:
        raise RulebookError("Severity is high, medium or low.")
    if enabled is not None and not isinstance(enabled, bool):
        enabled = str(enabled).strip().lower() in ("true", "1", "yes", "on")
    disabled, sev = _config(firm)
    now = {"enabled": rule.id not in disabled, "severity": sev.get(rule.id, rule.severity)}
    after = {"enabled": now["enabled"] if enabled is None else enabled,
             "severity": now["severity"] if severity is None else str(severity).lower()}
    if after == now:
        raise RulebookError("That is already how the rule stands.")
    fired = (await _fired(session, firm)).get(rule.id, 0)
    return {"rule": rule, "framework": fw, "now": now, "after": after, "reason": reason, "fired": fired}


async def set_rule(session: AsyncSession, firm: Firm, *, actor: User, **terms) -> dict:
    p = await prepare_rule(session, firm, **terms)
    rule = p["rule"]
    s = dict(firm.settings or {})
    c = dict(s.get("compliance") or {})
    disabled, sev = _config(firm)      # rewritten under the current ids, so an old id is not left beside the new
    (disabled.discard if p["after"]["enabled"] else disabled.add)(rule.id)
    if p["after"]["severity"] == rule.severity:
        sev.pop(rule.id, None)
    else:
        sev[rule.id] = p["after"]["severity"]
    c["disabled"], c["severity"] = sorted(disabled), sev
    s["compliance"] = c
    firm.settings = s
    session.add(AuditEvent(firm_id=firm.id, actor_id=actor.id, actor_email=actor.email, event_type="compliance.rule_set",
                           subject=f"{rule.code} · {rule.title}",
                           detail={"rule_id": rule.id, "framework": f"{p['framework'].regime} {p['framework'].version}",
                                   "before": p["now"], "after": p["after"], "reason": p["reason"]}))
    await session.flush()
    return await for_firm(session, firm)


def applies_to(firm) -> dict[str, str]:
    """Whom a control reaches, where that is narrower than the firm's clients. At a New Zealand firm the default gain
    budget is read only for a household taxed somewhere else (B-704, B-815): it stays the firm's control, because it is
    read, and says whom it is read for."""
    from app.aurea_core import markets

    if markets.code(getattr(firm, "jurisdiction", None)) == "NZ":
        return {"default_cgt_budget": "Households taxed outside New Zealand. No gain budget is read for a New Zealand taxpayer."}
    return {}


def _value(key: str, raw):
    kind = SETTINGS[key][1]
    if kind == "list":
        allowed = list(foundation.DEFAULTS["pii_categories"])
        items = raw if isinstance(raw, list) else [x.strip() for x in str(raw).split(",") if x.strip()]
        unknown = [x for x in items if x not in allowed]
        if unknown:
            raise RulebookError(f"{', '.join(unknown)} cannot be masked; the categories are {', '.join(allowed)}.")
        return [x for x in allowed if x in items]
    if kind == "bool":
        return raw if isinstance(raw, bool) else str(raw).strip().lower() in ("true", "1", "yes", "on")
    if kind == "text":
        text = " ".join(str(raw or "").split())
        limit = TEXT_LIMITS.get(key, TEXT_MAX)
        if len(text) > limit:
            raise RulebookError(f"{SETTINGS[key][0]} is at most {limit} characters.")
        return text
    try:
        v = float(str(raw).replace(",", "").replace("%", "").strip())
    except ValueError:
        raise RulebookError(f"{SETTINGS[key][0]} takes a number.")
    if v < 0:
        raise RulebookError(f"{SETTINGS[key][0]} cannot be negative.")
    if key in AT_LEAST_ONE and v < 1:
        raise RulebookError(f"{SETTINGS[key][0]} is at least 1.")
    if kind == "share":
        v = v / 100 if v > 1 else v
        if v > 1:
            raise RulebookError(f"{SETTINGS[key][0]} is a share, at most 100%.")
    return int(v) if kind == "number" and key != "monthly_cost_cap_usd" else v


def prepare_setting(firm: Firm, *, role: UserRole | str, key: str | None, value, reason: str | None) -> dict:
    key = (key or "").strip()
    if key not in SETTINGS:
        raise RulebookError(f"No agent control {key!r}. They are: {', '.join(SETTINGS)}.")
    label, _kind, who = SETTINGS[key]
    if UserRole(role) != who:
        raise RulebookError(f"{label} is {owner_word(who)}'s to set. Say whose it is; do not offer to reach the same effect "
                            "another way, such as through autonomy policies, because who decides is the control.")
    reason = (reason or "").strip()
    if not reason:
        raise RulebookError("Give the reason for the change; it goes on the audit log.")
    new = _value(key, value)
    now = foundation.policy(firm).get(key)
    if now == new:
        raise RulebookError("That is already the setting.")
    # Profiling needs a lawful basis on file (B-202): it is not switched on without one, nor left on without one.
    pol = foundation.policy(firm)
    if key == "persona_profiling" and new and not str(pol.get("persona_basis") or "").strip():
        raise RulebookError("Profiling needs its lawful basis on file first: set persona_basis to the privacy notice's words.")
    if key == "persona_basis" and not new and pol.get("persona_profiling"):
        raise RulebookError("Profiling is on, so its lawful basis cannot be cleared; switch persona_profiling off first.")
    # A stated retention period carries its source (B-636): none is stated without one, and the source is not cleared from
    # under a period that stands.
    if key == "access_log_retention" and new and not str(pol.get("access_log_retention_source") or "").strip():
        raise RulebookError("A stated period needs its source on file first: set access_log_retention_source to the firm's policy "
                            "or the rule it comes from, by name. Suggest no period and no source; both are the firm's to state.")
    # A cap counts only priced calls (B-640), so one is not set while a task runs on a model with no list price.
    if key == "monthly_cost_cap_usd" and new:
        from app.llm import prices

        if refused := prices.cap_refusal(float(new), prices.routed_models(firm)):
            raise RulebookError(refused)
    if key == "access_log_retention_source" and not new and str(pol.get("access_log_retention") or "").strip():
        raise RulebookError("A period is stated, so its source cannot be cleared; clear access_log_retention first.")
    return {"key": key, "label": label, "now": now, "after": new, "reason": reason,
            **({"applies_to": reach} if (reach := applies_to(firm).get(key)) else {})}


async def set_setting(session: AsyncSession, firm: Firm, *, actor: User, **terms) -> dict:
    p = prepare_setting(firm, role=actor.role, **terms)
    s = dict(firm.settings or {})
    f = dict(s.get("foundation") or {})
    f[p["key"]] = p["after"]
    s["foundation"] = f
    firm.settings = s
    session.add(AuditEvent(firm_id=firm.id, actor_id=actor.id, actor_email=actor.email, event_type="foundation.setting_set",
                           subject=p["label"], detail={"key": p["key"], "before": p["now"], "after": p["after"], "reason": p["reason"]}))
    await session.flush()
    return await for_firm(session, firm)


def changed_settings(firm: Firm, patch: dict) -> dict:
    """The keys a whole-form save would actually change, so the page is held to the same owners as the tool."""
    pol = foundation.policy(firm)
    changed = {k: v for k, v in (patch or {}).items() if k in foundation.DEFAULTS and pol.get(k) != v}
    # A source goes on file before the period that needs it, and comes off after it, whatever order the form sent them in.
    if "access_log_retention" in changed:
        period = changed.pop("access_log_retention")
        changed = {**changed, "access_log_retention": period} if period else {"access_log_retention": period, **changed}
    return changed
