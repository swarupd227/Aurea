"""Provider-agnostic LLM interfaces. Anthropic is the default; others plug in behind these."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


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


    @property
    def cut_off(self) -> bool:
        """The answer ran into the length limit and stopped there (B-625). It is not a finished answer."""
        return str(self.stop_reason or "") == "max_tokens"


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
