"""One record per model call (B-602), and the totals read from them for cost governance and telemetry.

Every call to a model goes through `generate` here or the conversation's gateway, and each writes one `LlmUsage` row: the
use that made the call, the model that answered, the tokens, and fingerprints of the instructions, the tool catalogue and
what was sent (llm/fingerprint.py). No words of a prompt, a reply or a tool result are kept. `stamp` is what a reply or a
proposal carries of its calls. `tests.verify_model_calls` holds every caller of `llm_service` to this module and the gateway.
"""
from __future__ import annotations

import uuid
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.llm import prices, redaction
from app.llm.base import LLMResult
from app.models.telemetry import LlmUsage

# The surfaces a model is called from. A use's key says which one of them (an agent's key, "conversation", ...).
SURFACES = ("conversation", "agent", "skill", "persona", "admin_test")
CONVERSATION, CLIENT_CONVERSATION = "conversation", "client_conversation"

# List prices with their source and date (llm/prices.py, B-624). Labelled "est." in the UI.
PRICES = prices.PRICES


def est_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    """The call's cost at list price. A model not priced here adds nothing, and is counted as unpriced in `summary`:
    before B-624 it was charged a made-up 5/15."""
    return prices.cost(model, input_tokens, output_tokens) or 0.0


async def record(session: AsyncSession, firm_id, *, agent: str, task: str, result: LLMResult, surface: str | None = None,
                 thread_id=None, message_id=None, run_id=None, user_id=None) -> LlmUsage:
    """Persist one row for one model call (including fallbacks, so fallback-rate is visible) and hand it back."""
    u = result.usage or {}
    i, o = int(u.get("input_tokens", 0) or 0), int(u.get("output_tokens", 0) or 0)
    row = LlmUsage(
        firm_id=firm_id, agent=(agent or "agent")[:48], task=task, model=result.model,
        provider=result.provider, input_tokens=i, output_tokens=o,
        est_cost=est_cost(result.model, i, o), is_fallback=bool(result.is_fallback),
        redacted_count=int(getattr(result, "redacted_count", 0) or 0),
        surface=surface, prompt_fp=getattr(result, "prompt_fp", None), tools_fp=getattr(result, "tools_fp", None),
        request_fp=getattr(result, "request_fp", None), temperature=getattr(result, "temperature", None), stop_reason=(result.stop_reason or None) and str(result.stop_reason)[:24],
        thread_id=thread_id, message_id=message_id, run_id=run_id, user_id=user_id,
        latency_ms=getattr(result, "latency_ms", None), first_token_ms=getattr(result, "first_token_ms", None),
    )
    session.add(row)
    session.info.setdefault(_SEEN, []).append(row)
    return row


_SEEN = "model_calls"      # this session's call records, in order (Session.info), so a caller can tell which were its own


def mark(session: AsyncSession) -> int:
    """Where this session's calls stand now; `since` gives the ones made after it."""
    return len(session.info.get(_SEEN, []))


def since(session: AsyncSession, at: int) -> list[LlmUsage]:
    return list(session.info.get(_SEEN, [])[at:])


async def record_stream(session: AsyncSession, firm_id, *, agent: str, task: str, done: dict[str, Any], **where) -> LlmUsage:
    """One row for one streamed round of the conversation, from the service's final event."""
    result = LLMResult(text="", model=done.get("model") or "unknown", provider=done.get("provider") or "none",
                       stop_reason=done.get("stop_reason"), usage=done.get("usage") or {},
                       is_fallback=bool(done.get("is_fallback")), redacted_count=int(done.get("redacted_count") or 0),
                       prompt_fp=done.get("prompt_fp"), tools_fp=done.get("tools_fp"), request_fp=done.get("request_fp"),
                       latency_ms=done.get("latency_ms"), first_token_ms=done.get("first_token_ms"), temperature=done.get("temperature"))
    return await record(session, firm_id, agent=agent, task=task, result=result, surface="conversation", **where)


def stamp(rows: list[LlmUsage]) -> dict[str, Any]:
    """What a reply or a proposal carries of the model calls behind it: how many, which models, and the fingerprints
    of the instructions and tools they ran on. `calls` 0 says no model was called for it."""
    live = [r for r in rows if not r.is_fallback]

    def distinct(values) -> list[str]:
        return sorted({v for v in values if v})

    return {"calls": len(rows), "fallback_calls": len(rows) - len(live),
            "models": distinct(r.model for r in live), "providers": distinct(r.provider for r in live),
            "prompt_fps": distinct(r.prompt_fp for r in rows), "tools_fps": distinct(r.tools_fp for r in rows),
            "call_ids": [str(r.id) for r in rows if r.id is not None]}


async def stamp_for_run(session: AsyncSession, run_id) -> dict[str, Any]:
    """The stamp of an agent run's model calls so far, for the proposal it raises and its ledger entry."""
    rows = (await session.execute(select(LlmUsage).where(LlmUsage.run_id == run_id).order_by(LlmUsage.created_at))).scalars().all()
    return stamp(list(rows))


async def generate(session: AsyncSession, firm, *, use: str, surface: str, task: str, system: str, prompt: str,
                   max_tokens: int, fallback: Callable[[], str] | None = None, temperature: float | None = None,
                   agent_key=None, mask: "redaction.Masker | None" = None, run_id=None, user_id=None,
                   prompt_fp: str | None = None, schema: dict | None = None) -> LLMResult:
    """A model call that is not the conversation's: the firm's routing, cost cap, token ceiling and masker, and one
    record of it. `agent_key` is whose foundation overrides and cost cap apply; `mask` is given only by a caller whose
    words name no client (the administrator's connection test)."""
    from app.llm.service import firm_llm_creds, llm_service, route_of

    gp = await gateway_params(session, firm, base_max_tokens=max_tokens, agent_key=agent_key, mask=mask)
    if temperature is None:  # each routed task states its own setting (B-624): a classification is not sampled
        temperature = prices.temperature_for(route_of(task))
    result = await llm_service.generate(
        task=task, system=system, prompt=prompt, firm_model_config=(firm.model_config_json or {}),
        creds=firm_llm_creds(firm), max_tokens=gp["max_tokens"], temperature=temperature, fallback=fallback,
        mask=gp["mask"], allow_fallback=gp["allow_fallback"], force_fallback=gp["force_fallback"], prompt_fp=prompt_fp,
        **({"schema": schema} if schema else {}))
    try:
        result.record = await record(session, firm.id, agent=use, task=task, result=result, surface=surface,
                                     run_id=run_id, user_id=user_id)
    except Exception:  # the record must never break the work it records
        pass
    await note_changes(session, firm, use)
    return result


async def note_changes(session: AsyncSession, firm, use: str) -> None:
    """Change control reads each use at its model calls (B-608, aurea_core/ai_changes.observe): the first call sets what
    the use ran on, and a later call that finds different instructions, tools or model adds a detected entry."""
    try:
        from app.aurea_core import ai_changes

        await ai_changes.observe(session, firm, use)
    except Exception as exc:  # pragma: no cover - never breaks the call it follows
        from app.core.logging import get_logger

        get_logger("aurea.llm").warning("ai_change_observe_failed", use=use, error=str(exc))


def month_start(firm, now=None):
    """The first instant of the firm's current calendar month, on its own clock, as a UTC instant. The cost cap is
    monthly (B-629): spend before this does not count against it."""
    from datetime import datetime, timezone

    from app.aurea_core import firm_time

    day = firm_time.today(firm, now)
    return datetime(day.year, day.month, 1, tzinfo=firm_time.zone(firm)).astimezone(timezone.utc)


async def month_cost(session: AsyncSession, firm, agent: str | None = None, now=None) -> float:
    """Estimated spend this calendar month on the firm's clock, the firm's or one agent's, as the cap reads it."""
    q = select(func.coalesce(func.sum(LlmUsage.est_cost), 0.0)).where(
        LlmUsage.firm_id == firm.id, LlmUsage.created_at >= month_start(firm, now))
    if agent is not None:
        q = q.where(LlmUsage.agent == agent)
    return float((await session.execute(q)).scalar_one() or 0.0)


async def agent_cost(session: AsyncSession, firm_id, agent: str) -> float:
    """Estimated spend for a single agent, over all time (reporting). The cap reads `month_cost`."""
    total = (await session.execute(
        select(func.coalesce(func.sum(LlmUsage.est_cost), 0.0))
        .where(LlmUsage.firm_id == firm_id, LlmUsage.agent == agent)
    )).scalar_one()
    return float(total or 0.0)


async def gateway_params(session: AsyncSession, firm, *, base_max_tokens: int, agent_key=None, mask=None) -> dict:
    """Resolve model-gateway params and the masker from the effective (firm + per-agent) policy. A caller that already
    holds its masker (the conversation keeps one for the turn) passes it."""
    from app.core.foundation import agent_overrides, merge, policy as foundation_policy
    base = foundation_policy(firm)
    ov = await agent_overrides(session, firm.id, agent_key) if agent_key else {}
    pol = merge(base, ov)
    cap = float(pol.get("monthly_cost_cap_usd") or 0)
    force_fb = False
    if cap > 0:  # an agent-specific cap measures that agent's spend this month; a firm cap the firm's
        spend = await month_cost(session, firm, str(agent_key) if ov.get("monthly_cost_cap_usd") is not None else None)
        force_fb = spend >= cap
    return {
        "mask": mask if mask is not None else await redaction.for_firm(session, firm),
        "allow_fallback": bool(pol.get("fallback_enabled", True)), "force_fallback": force_fb,
        "max_tokens": min(base_max_tokens, int(pol.get("max_tokens_default") or base_max_tokens)),
    }


async def summary(session: AsyncSession, firm_id: uuid.UUID) -> dict:
    """Aggregate usage for the telemetry / foundation panels."""
    rows = (await session.execute(
        select(LlmUsage).where(LlmUsage.firm_id == firm_id)
    )).scalars().all()
    total_calls = len(rows)
    by_model: dict[str, int] = {}
    by_agent: dict[str, int] = {}
    in_tok = out_tok = cost = redacted = fallback = 0
    unpriced: dict[str, int] = {}
    for r in rows:
        if not r.is_fallback and not prices.priced(r.model):
            unpriced[r.model] = unpriced.get(r.model, 0) + 1
        by_model[r.model] = by_model.get(r.model, 0) + 1
        by_agent[r.agent] = by_agent.get(r.agent, 0) + 1
        in_tok += r.input_tokens
        out_tok += r.output_tokens
        cost += r.est_cost
        redacted += r.redacted_count
        fallback += 1 if r.is_fallback else 0
    return {
        "calls": total_calls,
        "input_tokens": in_tok, "output_tokens": out_tok, "total_tokens": in_tok + out_tok,
        "est_cost": round(cost, 4),
        # A model with no list price is counted, never priced at a guess (B-624).
        "unpriced_calls": sum(unpriced.values()), "unpriced_models": unpriced,
        "prices": {"source": prices.SOURCE, "as_of": prices.AS_OF, "basis": prices.BASIS},
        "redacted_entities": redacted,
        "fallback_calls": fallback,
        "fallback_rate": round(fallback / total_calls, 3) if total_calls else 0.0,
        "by_model": dict(sorted(by_model.items(), key=lambda kv: -kv[1])),
        "by_agent": dict(sorted(by_agent.items(), key=lambda kv: -kv[1])),
    }
