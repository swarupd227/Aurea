"""Shared helpers for agents — grounded LLM narration with deterministic fallback."""
from __future__ import annotations

from app.atlas.base import AgentContext
from app.aurea_core import markets
from app.llm import usage as usage_mod


CUT_OFF_NOTE = "[Cut off at the length limit: unfinished.]"


async def narrate(
    ctx: AgentContext,
    *,
    task: str,
    system: str,
    prompt: str,
    fallback: str,
    max_tokens: int = 900,
) -> str:
    """Generate grounded text — with per-firm model + key config, PII redaction, and usage telemetry. Words that ran into
    the length limit end with a note saying so (B-625): they are never left reading as finished."""
    result = await _generate(ctx, task=task, system=system, prompt=prompt, fallback=fallback, max_tokens=max_tokens)
    return f"{result.text.rstrip()} {CUT_OFF_NOTE}" if result.cut_off else result.text


async def written(ctx: AgentContext, *, task: str, system: str, prompt: str, max_tokens: int = 900) -> str | None:
    """What a model wrote, or None. For words that may reach a client, where no stand-in is ever supplied (B-498)."""
    result = await _generate(ctx, task=task, system=system, prompt=prompt, fallback="", max_tokens=max_tokens)
    if result.is_fallback or result.cut_off:      # half an answer is not words to put before a client (B-625)
        return None
    return (result.text or "").strip() or None


async def _generate(ctx: AgentContext, *, task: str, system: str, prompt: str, fallback: str, max_tokens: int):
    run = getattr(ctx, "run", None)
    agent_key = getattr(run, "agent_key", None)
    # One record of the call, tied to the run, so the proposal it raises can say which model wrote for it (B-602).
    return await usage_mod.generate(
        ctx.session, ctx.firm, use=str(agent_key or "agent"), surface="agent", task=task, system=system, prompt=prompt,
        max_tokens=max_tokens, fallback=lambda: fallback, agent_key=agent_key, run_id=getattr(run, "id", None),
        partial=True)      # narrate and written say what they do with words that were cut off


def firm_voice(ctx: AgentContext) -> str:
    b = ctx.firm.branding or {}
    market = markets.for_firm(ctx.firm)
    return (
        f"You are a governed AI agent inside {ctx.firm.name}, an advice-led wealth firm "
        f"regulated by the {markets.regulator_of(ctx.firm) or 'local regulator'} in {market.name if market else ctx.firm.jurisdiction}. "
        f"State money in {ctx.firm.base_currency}. "
        "Write in the firm's professional, measured voice. Be precise, cite the firm's own "
        "research where provided, never give the impression of final authority — the named "
        "human adviser always decides. Avoid hype and absolute guarantees."
    )
