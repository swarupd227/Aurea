"""A stated "good enough" bar for an AI use, with the measured figures beside it (B-606).

A bar is what a person said: a quality measure, how long a call may take (the median and the 95th percentile) and what a
call may cost. Compliance states it, with a reason, as it sets the use's tier, because both are a judgement of the use
and neither belongs to whoever runs the models. Added and never edited: a new bar is a new row and the latest stands. It is
never a default: a use with no bar reads "not assessed", and so does a part of a bar nobody stated.

The measured figures are read, never estimated, over the last `WINDOW_DAYS` days, from the model calls on record
(`llm_usage`) on the model or models the use runs on now, and from the decided proposals:

  latency   the median and 95th percentile of the time to the whole answer, over calls a model answered that carry a
            time. Calls from before latency was recorded carry none and are not counted.
  cost      the mean cost of one model call (a conversation turn of three rounds is three calls), from its tokens and the
            price list. A call on a model with no price is not given one: the cost then reads not assessed.
  quality   either the approval rate of the use's decided proposals (approved, modified or executed, over those and the
            dismissed and rolled back), or where its evaluation stands (aurea_core/ai_evaluation.py).

Fewer than `MIN_CALLS` calls, or `MIN_DECIDED` decided proposals, is too few to measure and reads "not assessed": the two
floors are this module's own choice, named wherever a figure is shown.

A bar holds nothing. A use that reads below its bar is shown as such, on the register and on the Confirm card of a model
change or an acceptance that reaches it; what a change needs is still decided by the tier and the evaluation alone.
"""
from __future__ import annotations

import math
import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import ai_register
from app.core import decision_rights
from app.core.db import utcnow
from app.models.ai_governance import BAR_QUALITY_MEASURES, AIUseBar
from app.models.enums import RecommendationStatus, UserRole
from app.models.governance import Recommendation
from app.models.identity import AuditEvent, User
from app.models.telemetry import LlmUsage
from app.models.tenant import Firm

WINDOW_DAYS = 90
MIN_CALLS = 20          # fewer timed (or priced) calls than this is too few to measure
MIN_DECIDED = 10        # fewer decided proposals than this is too few for an approval rate
_APPROVED = (RecommendationStatus.APPROVED, RecommendationStatus.MODIFIED, RecommendationStatus.EXECUTED)
_DECIDED = (*_APPROVED, RecommendationStatus.DISMISSED, RecommendationStatus.ROLLED_BACK)
PARTS = {"quality": "Quality", "p50": "Median latency", "p95": "95th percentile latency", "cost": "Cost a call"}


class BarError(Exception):
    """A bar that cannot be stated, in words a person can act on."""


def percentile(values: list[int], q: float) -> int | None:
    """The nearest-rank percentile of what was measured: always one of the values, never interpolated."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def priced_cost(model: str, input_tokens: int, output_tokens: int) -> float | None:
    """A call's cost from the price list, or None for a model that has no price: it is never given the fallback rate."""
    from app.llm import usage

    price = usage.PRICES.get(model)
    if price is None:
        return None
    return (input_tokens * price[0] + output_tokens * price[1]) / 1_000_000


def _number(value, what: str, *, whole: bool = False):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        n = float(str(value).strip().rstrip("%"))
    except ValueError:
        raise BarError(f"{what} is a number; '{value}' is not one.")
    if not math.isfinite(n) or n <= 0:
        raise BarError(f"{what} is more than nought.")
    return int(round(n)) if whole else n


def _out(row: AIUseBar) -> dict:
    return {"id": str(row.id), "use_key": row.use_key, "quality_measure": row.quality_measure,
            "min_approval_rate": row.min_approval_rate, "max_p50_ms": row.max_p50_ms, "max_p95_ms": row.max_p95_ms,
            "max_cost_usd": row.max_cost_usd, "reason": row.reason, "stated_by": row.stated_by_name,
            "stated_at": row.stated_at.isoformat()}


async def standing(session: AsyncSession, firm_id: uuid.UUID) -> dict[str, AIUseBar]:
    """Each use's bar as it stands: the latest stated."""
    rows = (await session.execute(select(AIUseBar).where(AIUseBar.firm_id == firm_id).order_by(AIUseBar.stated_at))).scalars().all()
    return {row.use_key: row for row in rows}


async def history(session: AsyncSession, firm: Firm, use_key: str) -> list[dict]:
    rows = (await session.execute(select(AIUseBar).where(AIUseBar.firm_id == firm.id, AIUseBar.use_key == use_key)
                                  .order_by(AIUseBar.stated_at.desc()))).scalars().all()
    return [{**_out(r), "stands": i == 0} for i, r in enumerate(rows)]


async def measured_all(session: AsyncSession, firm: Firm) -> dict[str, dict]:
    """The measured figures for every use, over the window, on the models each runs on now."""
    since = utcnow() - timedelta(days=WINDOW_DAYS)
    calls = (await session.execute(
        select(LlmUsage.agent, LlmUsage.model, LlmUsage.latency_ms, LlmUsage.first_token_ms, LlmUsage.input_tokens, LlmUsage.output_tokens)
        .where(LlmUsage.firm_id == firm.id, LlmUsage.created_at >= since, LlmUsage.is_fallback.is_(False)))).all()
    by_use: dict[str, list] = {}
    for row in calls:
        by_use.setdefault(row[0], []).append(row)
    decided = {(str(a), RecommendationStatus(s)): n for a, s, n in (await session.execute(
        select(Recommendation.agent_key, Recommendation.status, func.count())
        .where(Recommendation.firm_id == firm.id, Recommendation.decided_at >= since, Recommendation.status.in_(_DECIDED))
        .group_by(Recommendation.agent_key, Recommendation.status))).all()}
    out = {}
    for use in ai_register.catalogue():
        now = set(ai_register.models_for(firm, use).values())
        mine = [r for r in by_use.get(use.key, []) if r[1] in now]
        timed = [r[2] for r in mine if r[2] is not None]
        first = [r[3] for r in mine if r[3] is not None]
        costs = [priced_cost(r[1], r[4] or 0, r[5] or 0) for r in mine]
        unpriced = sorted({r[1] for r, c in zip(mine, costs) if c is None})
        enough_time, enough_cost = len(timed) >= MIN_CALLS, len(mine) >= MIN_CALLS and not unpriced
        approved = sum(decided.get((use.key, s), 0) for s in _APPROVED)
        total = sum(decided.get((use.key, s), 0) for s in _DECIDED)
        out[use.key] = {
            "window_days": WINDOW_DAYS, "min_calls": MIN_CALLS, "min_decided": MIN_DECIDED,
            "models": sorted(now), "calls": len(mine), "timed_calls": len(timed),
            "p50_ms": percentile(timed, 0.5) if enough_time else None,
            "p95_ms": percentile(timed, 0.95) if enough_time else None,
            "first_token_calls": len(first),
            "first_token_p50_ms": percentile(first, 0.5) if len(first) >= MIN_CALLS else None,
            "cost_per_call_usd": round(sum(costs) / len(costs), 6) if enough_cost else None,
            "unpriced_models": unpriced,
            "decided": total, "approved": approved,
            "approval_rate": round(approved / total, 4) if total >= MIN_DECIDED else None,
        }
    return out


def read(bar: AIUseBar | None, m: dict, evaluation: dict | None) -> dict:
    """A use read against its bar: each stated part met, not met or not assessed, and the whole as its worst. With no bar
    the use is not assessed: nothing is compared with a figure nobody stated."""
    if bar is None:
        return {"state": "not_assessed", "why": "no bar stated", "parts": []}
    parts = []

    def part(key: str, stated: str, value, ok: bool | None, why: str | None = None) -> None:
        parts.append({"key": key, "label": PARTS[key], "bar": stated, "measured": value,
                      "state": "not_assessed" if ok is None else "met" if ok else "not_met", "why": why})

    few_calls = f"{m['timed_calls']} timed calls in {m['window_days']} days; {m['min_calls']} needed"
    if bar.quality_measure == "approval_rate":
        rate = m["approval_rate"]
        part("quality", f"approval rate at least {round(bar.min_approval_rate * 100)}%",
             None if rate is None else f"{round(rate * 100)}% of {m['decided']}",
             None if rate is None else rate >= bar.min_approval_rate,
             None if rate is not None else f"{m['decided']} decided proposals in {m['window_days']} days; {m['min_decided']} needed")
    elif bar.quality_measure == "evaluation":
        state = (evaluation or {}).get("state") or "none"
        part("quality", "a standing evaluation that passed", state, True if state == "pass" else False if state == "fail" else None,
             None if state in ("pass", "fail") else {"none": "no evaluation on file", "stale": "its evaluation is of something it no longer runs on",
                                                      "not_assessed": "its evaluation reads not assessed"}.get(state, state))
    if bar.max_p50_ms is not None:
        v = m["p50_ms"]
        part("p50", f"at most {bar.max_p50_ms} ms", v, None if v is None else v <= bar.max_p50_ms, None if v is not None else few_calls)
    if bar.max_p95_ms is not None:
        v = m["p95_ms"]
        part("p95", f"at most {bar.max_p95_ms} ms", v, None if v is None else v <= bar.max_p95_ms, None if v is not None else few_calls)
    if bar.max_cost_usd is not None:
        v = m["cost_per_call_usd"]
        why = None if v is not None else (f"no price for {', '.join(m['unpriced_models'])}" if m["unpriced_models"]
                                          else f"{m['calls']} calls in {m['window_days']} days; {m['min_calls']} needed")
        part("cost", f"at most ${bar.max_cost_usd:g} a call", v, None if v is None else v <= bar.max_cost_usd, why)
    states = [p["state"] for p in parts]
    return {"state": "not_met" if "not_met" in states else "not_assessed" if "not_assessed" in states else "met",
            "why": None, "parts": parts}


async def readings(session: AsyncSession, firm: Firm, evaluations: dict[str, dict]) -> dict[str, dict]:
    """For every use: its bar as it stands, what was measured, and the one read against the other."""
    bars, measured = await standing(session, firm.id), await measured_all(session, firm)
    return {key: {"bar": _out(bars[key]) if key in bars else None, "measured": m,
                  "against_bar": read(bars.get(key), m, evaluations.get(key))} for key, m in measured.items()}


def said(name: str, reading: dict) -> str:
    """One use against its bar, in a line a Confirm card can carry."""
    label = {"met": "meets its bar", "not_met": "below its bar", "not_assessed": "not assessed against its bar"}[reading["state"]]
    below = [p["label"].lower() for p in reading["parts"] if p["state"] == "not_met"]
    return f"{name}: {label}" + (f" ({', '.join(below)})" if below else "")


async def for_uses(session: AsyncSession, firm: Firm, keys: list[str]) -> list[str]:
    """What a change's Confirm card says of the uses it reaches that have a bar. Shown, and holds nothing."""
    from app.aurea_core import ai_evaluation

    bars = await standing(session, firm.id)
    wanted = [k for k in dict.fromkeys(keys) if k in bars]
    if not wanted:
        return []
    measured, evaluations = await measured_all(session, firm), await ai_evaluation.standing_all(session, firm)
    return [said(ai_register.use_named(k).name, read(bars[k], measured[k], evaluations.get(k))) for k in wanted]


async def prepare(session: AsyncSession, firm: Firm, actor: User, *, use: str | None, reason: str | None,
                  quality_measure: str | None = None, min_approval_rate=None, max_median_latency_ms=None,
                  max_p95_latency_ms=None, max_cost_per_call_usd=None) -> dict:
    """Every check `state` makes, nothing written."""
    if UserRole(actor.role) not in decision_rights.AI_BAR_OWNERS:
        raise BarError("What is good enough for an AI use is compliance's to state, as its risk tier is. Say whose it is; do not offer another way.")
    u = ai_register.use_named(use)
    if u is None:
        raise BarError(f"No AI use called '{use}'. read_ai_register lists them.")
    from app.aurea_core import ai_evaluation

    if not (u.calls_model or await ai_evaluation._seen(session, firm, u)):
        raise BarError(f"{u.name} calls no language model, so there is no call to hold to a bar.")
    measure = (quality_measure or "").strip().lower().replace(" ", "_") or None
    if measure is not None and measure not in BAR_QUALITY_MEASURES:
        raise BarError("A quality measure is approval_rate (of the use's decided proposals) or evaluation (a standing pass).")
    rate = _number(min_approval_rate, "The approval rate")
    if rate is not None:
        rate = rate / 100 if rate > 1 else rate
        if rate > 1:
            raise BarError("An approval rate is at most 100%.")
    if measure == "approval_rate":
        if u.kind not in ("agent", "skill"):
            raise BarError(f"{u.name} raises no proposals a person decides, so it has no approval rate; its quality measure is evaluation.")
        if rate is None:
            raise BarError("Say the approval rate that is good enough; none is assumed.")
    elif rate is not None:
        raise BarError("An approval rate is given with quality_measure approval_rate.")
    p50, p95 = _number(max_median_latency_ms, "The median latency", whole=True), _number(max_p95_latency_ms, "The 95th percentile latency", whole=True)
    if p50 is not None and p95 is not None and p95 < p50:
        raise BarError("The 95th percentile cannot be under the median.")
    cost = _number(max_cost_per_call_usd, "The cost a call")
    if measure is None and p50 is None and p95 is None and cost is None:
        raise BarError("A bar states at least one of: a quality measure, a median latency, a 95th percentile latency, a cost a call. None is assumed.")
    why = (reason or "").strip()
    if not why:
        raise BarError("Give the reason for this bar; it goes on the audit log beside it.")
    before = (await standing(session, firm.id)).get(u.key)
    return {"use": u, "quality_measure": measure, "min_approval_rate": rate, "max_p50_ms": p50, "max_p95_ms": p95,
            "max_cost_usd": cost, "reason": why, "before": before}


async def state(session: AsyncSession, firm: Firm, actor: User, **terms) -> AIUseBar:
    """Add the bar. The one before it stays on file and no longer stands."""
    p = await prepare(session, firm, actor, **terms)
    row = AIUseBar(firm_id=firm.id, use_key=p["use"].key, quality_measure=p["quality_measure"],
                   min_approval_rate=p["min_approval_rate"], max_p50_ms=p["max_p50_ms"], max_p95_ms=p["max_p95_ms"],
                   max_cost_usd=p["max_cost_usd"], reason=p["reason"], stated_by=actor.id,
                   stated_by_name=actor.full_name or actor.email, stated_at=utcnow())
    session.add(row)
    await session.flush()
    session.add(AuditEvent(firm_id=firm.id, actor_id=actor.id, actor_email=actor.email, event_type="ai.bar_stated", subject=p["use"].name,
                           detail={"use": p["use"].key, "bar_id": str(row.id), "replaces": str(p["before"].id) if p["before"] else None,
                                   "bar": {k: v for k, v in _out(row).items() if k not in ("id", "use_key", "reason", "stated_by", "stated_at")},
                                   "reason": p["reason"]}))
    await session.flush()
    return row


def stated(p_or_row) -> list[tuple[str, str | None]]:
    """A bar's parts as a card's rows; a part nobody stated reads so."""
    get = (lambda k: p_or_row[k]) if isinstance(p_or_row, dict) else (lambda k: getattr(p_or_row, k))
    measure = get("quality_measure")
    return [
        ("Quality", "Not stated" if measure is None else "A standing evaluation that passed" if measure == "evaluation"
         else f"Approval rate at least {round(get('min_approval_rate') * 100)}% of decided proposals"),
        ("Median latency", f"At most {get('max_p50_ms')} ms" if get("max_p50_ms") is not None else "Not stated"),
        ("95th percentile latency", f"At most {get('max_p95_ms')} ms" if get("max_p95_ms") is not None else "Not stated"),
        ("Cost a model call", f"At most ${get('max_cost_usd'):g}" if get("max_cost_usd") is not None else "Not stated"),
    ]
