"""Provider-agnostic LLM interfaces. Anthropic is the default; others plug in behind these."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

# A model that stopped because it ran out of room (B-625): Anthropic's max_tokens and context window, OpenAI's length.
CUT_OFF_REASONS = frozenset({"max_tokens", "length", "model_context_window_exceeded"})
CUT_OFF_NOTE = "[Cut off at the length limit: this answer is not complete. Ask me to continue.]"


def is_cut_off(stop_reason) -> bool:
    return str(stop_reason or "") in CUT_OFF_REASONS


@dataclass
class LLMMessage:
    role: str  # "user" | "assistant"
    content: str


@dataclass
class LLMResult:
    text: str
    model: str
    provider: str
    stop_reason: str | None = None
    usage: dict = field(default_factory=dict)
    # True when produced by the deterministic fallback rather than a live model.
    is_fallback: bool = False
    # Number of PII entities masked before the prompt was sent (0 if redaction off).
    redacted_count: int = 0
    # What the call ran on (B-602, llm/fingerprint.py): the instructions, the tools offered and what was sent. Never words.
    prompt_fp: str | None = None
    tools_fp: str | None = None
    request_fp: str | None = None
    # How long the call took, in milliseconds (B-602): to the whole answer, and on a streamed call to the first words.
    # None where there is nothing to time: no model answered, or the call was not streamed. Never a guess.
    latency_ms: int | None = None
    first_token_ms: int | None = None
    # The temperature that was sent, or None where none was: the model refuses one, or no model was called (B-624).
    temperature: float | None = None
    # The row that records this call (llm/usage.py), once written.
    record: object | None = None
    # What a structured call returned in its schema's shape (B-625), already unmasked; None for a plain call.
    data: dict | None = None

    @property
    def cut_off(self) -> bool:
        """The model stopped at the length limit (B-625): what it wrote is not finished and is never shown or stored as if it were."""
        return is_cut_off(self.stop_reason)


class LLMProvider(Protocol):
    name: str

    async def complete(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        model: str,
        max_tokens: int = 1024,
        temperature: float = 0.4,
    ) -> LLMResult: ...

    def available(self) -> bool: ...
