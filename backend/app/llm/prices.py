"""The price list a model call's cost is worked out from (B-624), each price with its source and the day it was read.

A price is the provider's published list price in US dollars for a million tokens, read from the page named in `SOURCE`
on `AS_OF`. It is not what a firm pays: a negotiated rate, a cloud platform's own price, the batch discount, the US-only
inference multiplier and fast mode are not applied, and say so (`NOT_APPLIED`). A model that is not in the list has no
price: its calls cost nothing here and are counted as unpriced, never guessed at (B-628). Before B-624 an unknown model
was priced at a made-up 5/15, and claude-opus-4-8 at 15/75 where its list price is 5/25.

Four kinds of token are priced apart, because the provider bills them apart (B-633): input not read from the cache, input
written to the 5-minute cache, input read from the cache, and output. The 1-hour cache write is listed and not used: this
product writes only the 5-minute cache.

Adding a model: read its row from the source, add it with today's date in `AS_OF` if every row was re-read, and never
add a price that was not read from a source.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing"
SOURCE_NAME = "Anthropic's published API price list"
AS_OF = date(2026, 12, 26)
IDS_SOURCE = "https://platform.claude.com/docs/en/about-claude/models/overview"
CURRENCY = "USD"
NOT_APPLIED = ("List prices only: a negotiated rate, a cloud platform's own price, the batch discount, the US-only "
               "inference multiplier and fast mode are not applied.")


@dataclass(frozen=True)
class Price:
    """US dollars for a million tokens."""
    input: float
    output: float
    cache_write: float          # written to the 5-minute cache
    cache_read: float
    cache_write_1h: float | None = None
    # A model priced by the length of its prompt: at or under `long_over` prompt tokens these prices apply, over it `long`.
    long_over: int | None = None
    long: "Price | None" = None


def _p(inp: float, out: float, write: float, read: float, write_1h: float) -> Price:
    return Price(input=inp, output=out, cache_write=write, cache_read=read, cache_write_1h=write_1h)


_FABLE_52 = _p(8, 40, 10, 0.20, 16)
_FABLE_51 = _p(10, 50, 12.50, 0.25, 20)
_FABLE_5 = _p(10, 50, 12.50, 1, 20)
_OPUS_56 = _p(4, 20, 5, 0.20, 8)
_OPUS_5 = _p(5, 25, 6.25, 0.50, 10)          # also Opus 4.8, 4.7, 4.6 and 4.5
_SONNET_56 = _p(2, 10, 2.50, 0.10, 4)
_SONNET_5 = _p(2, 10, 2.50, 0.20, 4)
_SONNET_46 = _p(3, 15, 3.75, 0.30, 6)
_HAIKU_45 = _p(1, 5, 1.25, 0.10, 2)
_HAIKU_55 = Price(input=0.10, output=0.50, cache_write=0.125, cache_read=0.01, cache_write_1h=0.20, long_over=100_000,
                  long=_p(0.50, 2.50, 0.625, 0.05, 1))

# Model id -> its list price. The ids are the provider's own (IDS_SOURCE); a dated id and its alias are one model.
PRICES: dict[str, Price] = {
    "claude-fable-5-2": _FABLE_52, "claude-mythos-5-2": _FABLE_52,
    "claude-fable-5-1": _FABLE_51, "claude-mythos-5-1": _FABLE_51,
    "claude-fable-5": _FABLE_5, "claude-mythos-5": _FABLE_5,
    "claude-opus-5-6": _OPUS_56, "claude-opus-5-5": _OPUS_56,
    "claude-opus-5": _OPUS_5, "claude-opus-4-8": _OPUS_5, "claude-opus-4-7": _OPUS_5, "claude-opus-4-6": _OPUS_5,
    "claude-opus-4-5": _OPUS_5, "claude-opus-4-5-20251101": _OPUS_5,
    "claude-sonnet-5-6": _SONNET_56, "claude-sonnet-5-5": _SONNET_56,
    "claude-sonnet-5": _SONNET_5,
    "claude-sonnet-4-6": _SONNET_46,
    "claude-haiku-5-5": _HAIKU_55,
    "claude-haiku-4-5": _HAIKU_45, "claude-haiku-4-5-20251001": _HAIKU_45,
}

# The stand-in a call records when no model answered. It is not a model and has nothing to price.
NO_MODEL = "deterministic-fallback"

# Models the provider accepts a temperature on. Every other model is sent none: the newer ones refuse it. Read from the
# provider's migration notes (the claude-api reference, cached 10 Dec 2026), and not re-read from the live page on AS_OF.
ACCEPTS_TEMPERATURE = frozenset({"claude-opus-4-6", "claude-sonnet-4-6", "claude-opus-4-5", "claude-opus-4-5-20251101",
                                 "claude-haiku-4-5", "claude-haiku-4-5-20251001"})

# What each routed task asks for: a classification is not sampled. The conversation's own setting is CONVERSATION.
# These are what is asked; what a call sent is on its record, and is none where the model takes none.
TEMPERATURE = {"classify": 0.0, "advice": 0.4, "narrative": 0.5}
CONVERSATION = 0.5


def accepts_temperature(model: str | None) -> bool:
    """Whether a temperature is sent to this model. A model not known to accept one is sent none, a model not on the
    list included: the provider's default is then what it runs on, and the call's record says none was sent."""
    return model in ACCEPTS_TEMPERATURE


def temperature_for(task: str | None) -> float:
    """The temperature a routed task asks for; a task that is not a route asks as advice does."""
    return TEMPERATURE.get(task or "", TEMPERATURE["advice"])


def price_of(model: str | None) -> Price | None:
    return PRICES.get(model or "")


def is_priced(model: str | None) -> bool:
    return model == NO_MODEL or model in PRICES


def routed_models(firm) -> dict[str, str]:
    """The model each task runs on for a firm: what it routed, else the platform's default."""
    from app.llm.service import TASK_DEFAULTS

    stored = getattr(firm, "model_config_json", None) or {}
    return {task: stored.get(task) or default for task, default in TASK_DEFAULTS.items()}


def cap_refusal(cap: float, models: dict[str, str]) -> str | None:
    """B-640: a monthly cost cap counts only what has a list price, so while one is set no task runs on a model without
    one. The words of the refusal, or None. Nothing is guessed: a firm that needs the model sets the cap to 0 first."""
    if not cap or cap <= 0:
        return None
    unpriced = sorted({m for m in models.values() if m and not is_priced(m)})
    if not unpriced:
        return None
    return (f"{', '.join(unpriced)} {'has' if len(unpriced) == 1 else 'have'} no list price on file, so the monthly cost cap "
            f"(USD {cap:g}) could not count {'its' if len(unpriced) == 1 else 'their'} calls. Choose a priced model, or set "
            "the cap to 0 first.")


def cost(model: str | None, input_tokens: int = 0, output_tokens: int = 0, cache_write_tokens: int = 0,
         cache_read_tokens: int = 0) -> float | None:
    """What one call cost at the list price, or None for a model with no price. A call no model answered cost nothing."""
    if model == NO_MODEL:
        return 0.0
    price = price_of(model)
    if price is None:
        return None
    if price.long is not None and (input_tokens + cache_write_tokens + cache_read_tokens) > (price.long_over or 0):
        price = price.long
    return (input_tokens * price.input + cache_write_tokens * price.cache_write + cache_read_tokens * price.cache_read
            + output_tokens * price.output) / 1_000_000


def table() -> dict:
    """The list as a person reads it: each model's prices, the source and the day it was read."""
    def row(model: str, p: Price) -> dict:
        out = {"model": model, "input": p.input, "output": p.output, "cache_write": p.cache_write, "cache_read": p.cache_read,
               "temperature": accepts_temperature(model)}
        if p.long is not None:
            out["over_prompt_tokens"] = p.long_over
            out["over"] = {"input": p.long.input, "output": p.long.output, "cache_write": p.long.cache_write,
                           "cache_read": p.long.cache_read}
        return out
    return {"source": SOURCE, "source_name": SOURCE_NAME, "as_of": AS_OF.isoformat(), "currency": CURRENCY,
            "unit": "a million tokens", "not_applied": NOT_APPLIED, "models": [row(m, p) for m, p in PRICES.items()]}
