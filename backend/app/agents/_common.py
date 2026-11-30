"""Shared helpers for agents — grounded LLM narration with deterministic fallback."""
from __future__ import annotations

from app.atlas.base import AgentContext
from app.aurea_core import markets
from app.llm import usage as usage_mod
from app.llm.service import firm_llm_creds, llm_service


async def narrate(
    ctx: AgentContext,
    *,
    task: str,
    system: str,
    prompt: str,
    fallback: str,
    max_tokens: int = 900,
) -> str:
    """Generate grounded text — with per-firm model + key config, PII redaction, and usage telemetry."""
    return (await _generate(ctx, task=task, system=system, prompt=prompt, fallback=fallback, max_tokens=max_tokens)).text


async def written(ctx: AgentContext, *, task: str, system: str, prompt: str, max_tokens: int = 900) -> str | None:
    """What a model wrote, or None. For words that may reach a client, where no stand-in is ever supplied (B-498)."""
    result = await _generate(ctx, task=task, system=system, prompt=prompt, fallback="", max_tokens=max_tokens)
    return None if result.is_fallback else (result.text or "").strip() or None


async def _generate(ctx: AgentContext, *, task: str, system: str, prompt: str, fallback: str, max_tokens: int):
    firm = ctx.firm
    agent_key = getattr(getattr(ctx, "run", None), "agent_key", None)
    gp = await usage_mod.gateway_params(ctx.session, firm, base_max_tokens=max_tokens, agent_key=agent_key)
    result = await llm_service.generate(
        task=task,
        system=system,
        prompt=prompt,
        firm_model_config=(firm.model_config_json or {}),
        creds=firm_llm_creds(firm),
        max_tokens=gp["max_tokens"],
        fallback=lambda: fallback,
        pii_terms=gp["pii_terms"], pii_categories=gp["pii_categories"], redact=gp["redact"],
        allow_fallback=gp["allow_fallback"], force_fallback=gp["force_fallback"],
    )
    try:
        await usage_mod.record(ctx.session, firm.id, agent=str(agent_key or "agent"), task=task, result=result)
    except Exception:  # telemetry must never break a run
        pass
    return result


def firm_voice(ctx: AgentContext) -> str:
    b = ctx.firm.branding or {}
    market = markets.for_firm(ctx.firm)
    return (
        f"You are a governed AI agent inside {ctx.firm.name}, an advice-led wealth firm "
        f"regulated by the {ctx.firm.regulator or 'local regulator'} in {market.name if market else ctx.firm.jurisdiction}. "
        f"State money in {ctx.firm.base_currency}. "
        "Write in the firm's professional, measured voice. Be precise, cite the firm's own "
        "research where provided, never give the impression of final authority — the named "
        "human adviser always decides. Avoid hype and absolute guarantees."
    )
