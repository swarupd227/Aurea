"""What a model call costs, from the provider's published list, and what a model accepts (B-624).

Every price carries its source and the date it was read. A model with no price here is "not priced": its call records
nothing towards spend and is counted as unpriced, never charged a rate someone made up. Moving the firm to another model
is change control's (B-608) and evaluation's (B-607), not this table's: a price listed here is not a recommendation.
"""
from __future__ import annotations

SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing"
AS_OF = "2026-12-26"
BASIS = "Anthropic first-party list price, USD per million tokens, base input and output; cache, batch, fast mode, long context and data residency not applied."

# model id -> (input, output), USD per million tokens, read off SOURCE on AS_OF.
ANTHROPIC = {
    "claude-fable-5-2": (8.0, 40.0),
    "claude-mythos-5-2": (8.0, 40.0),
    "claude-fable-5-1": (10.0, 50.0),
    "claude-mythos-5-1": (10.0, 50.0),
    "claude-fable-5": (10.0, 50.0),
    "claude-opus-5-6": (4.0, 20.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0),
    "claude-opus-4-7": (5.0, 25.0),
    "claude-opus-4-6": (5.0, 25.0),
    "claude-sonnet-5-6": (2.0, 10.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-sonnet-4-6": (3.0, 15.0),
    # Prompts up to 100,000 tokens; longer prompts are priced higher and are not separated here.
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5": (1.0, 5.0),
}
# A dated id is the same model as its alias on the list.
ALIASES = {"claude-haiku-4-5-20251001": "claude-haiku-4-5"}

PRICES = {**ANTHROPIC, **{dated: ANTHROPIC[alias] for dated, alias in ALIASES.items()}}

# Models that refuse a sampling temperature: sending one is an error, so it is dropped, and the call says so.
_NO_TEMPERATURE = ("claude-opus-4-7", "claude-opus-4-8", "claude-opus-5", "claude-sonnet-5", "claude-haiku-5",
                   "claude-fable-", "claude-mythos-")

# What each routed task asks for (ch. 2 of the book: a classification is not sampled). The conversation's own setting is
# CONVERSATION; persona's read is a classification and asks for 0.
TEMPERATURE = {"classify": 0.0, "advice": 0.4, "narrative": 0.5}
CONVERSATION = 0.5


def price_of(model: str | None) -> tuple[float, float] | None:
    return PRICES.get(model or "")


def priced(model: str | None) -> bool:
    return price_of(model) is not None


def cost(model: str | None, input_tokens: int, output_tokens: int) -> float | None:
    """The call's cost at list price, or None when the model is not priced here."""
    p = price_of(model)
    if p is None:
        return None
    return round((input_tokens * p[0] + output_tokens * p[1]) / 1_000_000, 6)


def accepts_temperature(model: str | None) -> bool:
    m = (model or "").lower()
    return not any(m.startswith(prefix) for prefix in _NO_TEMPERATURE)


def temperature_for(task: str | None) -> float:
    return TEMPERATURE.get(task or "", TEMPERATURE["advice"])


def table() -> dict:
    """The list as a figure: each model with its price, the source and its date."""
    return {"source": SOURCE, "as_of": AS_OF, "basis": BASIS,
            "models": [{"model": m, "input": p[0], "output": p[1], "temperature": accepts_temperature(m)} for m, p in ANTHROPIC.items()]}
