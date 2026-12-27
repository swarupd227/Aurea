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
from app.llm.base import LLMResult, is_cut_off
from app.models.telemetry import LlmUsage

# The surfaces a model is called from. A use's key says which one of them (an agent's key, "conversation", ...).
SURFACES = ("conversation", "agent", "skill", "persona", "admin_test", "evaluation")
EVALUATION = "evaluation"      # a fixed case run against a model (aurea_core/ai_eval_run.py): recorded, and no part of a use's own figures
CONVERSATION, CLIENT_CONVERSATION = "conversation", "client_conversation"

CUT_OFF = "max_tokens"         # the stop reason a cut-off answer is recorded under; every reason that reads cut off is llm/base.CUT_OFF_REASONS (B-625)


def est_cost(model: str, input_tokens: int, output_tokens: int, cache_write_tokens: int = 0,
             cache_read_tokens: int = 0) -> float | None:
    """A call's cost at the sourced list price (llm/prices.py), or None for a model that has no price there. An unknown
    model is never given a rate (B-628): its call is recorded as unpriced and counts for nothing in a total."""
    cost = prices.cost(model, input_tokens, output_tokens, cache_write_tokens, cache_read_tokens)
    return None if cost is None else round(cost, 6)


def cut_off(stop_reason) -> bool:
    """Whether an answer ran into the length limit and stopped there, unfinished (llm/base.is_cut_off)."""
    return is_cut_off(stop_reason)


async def record(session: AsyncSession, firm_id, *, agent: str, task: str, result: LLMResult, surface: str | None = None,
                 thread_id=None, message_id=None, run_id=None, user_id=None) -> LlmUsage:
    """Persist one row for one model call (including fallbacks, so fallback-rate is visible) and hand it back."""
    u = result.usage or {}
    i, o = int(u.get("input_tokens", 0) or 0), int(u.get("output_tokens", 0) or 0)
    # Prompt caching (B-633): the provider reports what it wrote to the cache and what it read from it apart from the
    # input it read at full price, and bills each apart. A call that reported neither leaves both empty: not recorded.
    wrote, read = u.get("cache_creation_input_tokens"), u.get("cache_read_input_tokens")
    cost = est_cost(result.model, i, o, int(wrote or 0), int(read or 0))
    row = LlmUsage(
        firm_id=firm_id, agent=(agent or "agent")[:48], task=task, model=result.model,
        provider=result.provider, input_tokens=i, output_tokens=o,
        est_cost=cost or 0.0, unpriced=cost is None, is_fallback=bool(result.is_fallback),
        cache_write_tokens=None if wrote is None else int(wrote), cache_read_tokens=None if read is None else int(read),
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


async def record_stream(session: AsyncSession, firm_id, *, agent: str, task: str, done: dict[str, Any],
                        surface: str = "conversation", **where) -> LlmUsage:
    """One row for one streamed round of the conversation, from the service's final event."""
    result = LLMResult(text="", model=done.get("model") or "unknown", provider=done.get("provider") or "none",
                       stop_reason=done.get("stop_reason"), usage=done.get("usage") or {},
                       is_fallback=bool(done.get("is_fallback")), redacted_count=int(done.get("redacted_count") or 0),
                       prompt_fp=done.get("prompt_fp"), tools_fp=done.get("tools_fp"), request_fp=done.get("request_fp"),
                       latency_ms=done.get("latency_ms"), first_token_ms=done.get("first_token_ms"),
                       temperature=done.get("temperature"))
    return await record(session, firm_id, agent=agent, task=task, result=result, surface=surface, **where)


def stamp(rows: list[LlmUsage]) -> dict[str, Any]:
    """What a reply or a proposal carries of the model calls behind it: how many, which models, and the fingerprints
    of the instructions and tools they ran on. `calls` 0 says no model was called for it."""
    live = [r for r in rows if not r.is_fallback]

    def distinct(values) -> list[str]:
        return sorted({v for v in values if v})

    return {"calls": len(rows), "fallback_calls": len(rows) - len(live),
            # An answer that ran into the length limit is not a finished one (B-625): the reply says so.
            "cut_off_calls": sum(1 for r in rows if cut_off(r.stop_reason)),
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
                   prompt_fp: str | None = None, partial: bool = False, schema: dict | None = None) -> LLMResult:
    """A model call that is not the conversation's: the firm's routing, cost cap, token ceiling and masker, and one
    record of it. `agent_key` is whose foundation overrides and cost cap apply; `mask` is given only by a caller whose
    words name no client (the administrator's connection test). `schema` asks for tool-shaped output: the result's
    `data` is the schema's fields, and None when the model gave none or was cut off.

    An answer that ran into the length limit comes back with no words (B-625): a caller that reads a structure out of
    the answer would otherwise read half of one as the whole. The result still says `cut_off`, and the record keeps the
    stop reason and the tokens. A caller that writes prose and marks it unfinished itself passes `partial`."""
    from app.llm.service import firm_llm_creds, llm_service, route_of

    if route_of(task) == "classify":      # sorting into kinds is not writing: asked the same way, it answers the same way (B-624)
        temperature = 0.0
    gp = await gateway_params(session, firm, base_max_tokens=max_tokens, agent_key=agent_key, mask=mask)
    if temperature is None:  # each routed task states its own setting (llm/prices.TEMPERATURE, B-624)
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
    if result.cut_off and not partial:
        result.text = ""
    return result


async def converse(session: AsyncSession, firm, *, use: str, surface: str, system: str, messages: list[dict[str, Any]],
                   tools: list[dict[str, Any]] | None, task: str, model: str | None = None, max_tokens: int = 1500,
                   temperature: float = 0.5, prompt_fp: str | None = None, user_id=None) -> dict[str, Any]:
    """One round of the conversation's own kind of call, made outside a conversation: instructions, messages and a tool
    catalogue, through the same masker, routing, cost cap and token ceiling, and one record of it. What comes back is the
    final event with the words under `text` and the record under `record`. `model` names the model to run on in place of
    the firm's routing for `task` (an evaluation of a model the firm has not moved to yet)."""
    from app.llm.service import firm_llm_creds, llm_service, route_of

    gp = await gateway_params(session, firm, base_max_tokens=max_tokens)
    routing = dict(firm.model_config_json or {})
    if model:
        routing[route_of(task)] = model
    words, done = [], {}
    async for event in llm_service.stream(
            task=task, system=system, messages=messages, tools=tools, mask=gp["mask"], firm_model_config=routing,
            creds=firm_llm_creds(firm), max_tokens=gp["max_tokens"], temperature=temperature,
            force_fallback=gp["force_fallback"], prompt_fp=prompt_fp):
        if event["type"] == "text":
            words.append(event["text"])
        elif event["type"] == "done":
            done = dict(event)
    done["text"] = "".join(words)
    try:
        done["record"] = await record_stream(session, firm.id, agent=use, task=task, done=done, surface=surface, user_id=user_id)
        await session.flush()      # so the caller can name the record of the call
    except Exception:  # the record must never break the work it records
        done["record"] = None
    return done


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
    from app.llm import platform_key

    await platform_key.fresh(session)     # the platform's default key, read again when a minute old (B-641)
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


async def month_unpriced(session: AsyncSession, firm, now=None) -> dict:
    """This month's calls on a model with no price: how many, and on which models. The cap cannot count them, and says so."""
    rows = (await session.execute(
        select(LlmUsage.model, func.count()).where(LlmUsage.firm_id == firm.id, LlmUsage.created_at >= month_start(firm, now),
                                                   LlmUsage.unpriced.is_(True)).group_by(LlmUsage.model))).all()
    return {"calls": sum(n for _, n in rows), "models": sorted(m for m, _ in rows)}


async def summary(session: AsyncSession, firm_id: uuid.UUID) -> dict:
    """Aggregate usage for the telemetry / foundation panels. `est_cost` is the sum of what was priced: a call on a model
    with no price adds nothing to it and is counted under `unpriced_calls`, with its model named."""
    rows = (await session.execute(
        select(LlmUsage).where(LlmUsage.firm_id == firm_id)
    )).scalars().all()
    total_calls = len(rows)
    by_model: dict[str, int] = {}
    by_agent: dict[str, int] = {}
    in_tok = out_tok = cost = redacted = fallback = wrote = read = unpriced = cut = 0
    unpriced_models: set[str] = set()
    unpriced_by_model: dict[str, int] = {}
    for r in rows:
        by_model[r.model] = by_model.get(r.model, 0) + 1
        by_agent[r.agent] = by_agent.get(r.agent, 0) + 1
        in_tok += r.input_tokens
        out_tok += r.output_tokens
        wrote += r.cache_write_tokens or 0
        read += r.cache_read_tokens or 0
        cost += r.est_cost
        redacted += r.redacted_count
        fallback += 1 if r.is_fallback else 0
        cut += 1 if cut_off(r.stop_reason) else 0
        if r.unpriced:
            unpriced += 1
            unpriced_models.add(r.model)
            unpriced_by_model[r.model] = unpriced_by_model.get(r.model, 0) + 1
    return {
        "calls": total_calls,
        "input_tokens": in_tok, "output_tokens": out_tok, "total_tokens": in_tok + out_tok + wrote + read,
        "cache_write_tokens": wrote, "cache_read_tokens": read,
        "est_cost": round(cost, 4),
        "unpriced_calls": unpriced, "unpriced_models": sorted(unpriced_models), "unpriced_by_model": unpriced_by_model,
        "cut_off_calls": cut,
        "prices": {"source": prices.SOURCE, "source_name": prices.SOURCE_NAME, "as_of": prices.AS_OF.isoformat(),
                   "not_applied": prices.NOT_APPLIED},
        "redacted_entities": redacted,
        "fallback_calls": fallback,
        "fallback_rate": round(fallback / total_calls, 3) if total_calls else 0.0,
        "by_model": dict(sorted(by_model.items(), key=lambda kv: -kv[1])),
        "by_agent": dict(sorted(by_agent.items(), key=lambda kv: -kv[1])),
    }
