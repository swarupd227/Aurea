"""AI-usage telemetry — one row per model call, for token-cost governance & ROI (Foundation
pillars 'Model gateway' and 'Telemetry & ROI')."""
from __future__ import annotations

import uuid

from sqlalchemy import Boolean, Float, ForeignKey, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class LlmUsage(Base):
    """One row per model call (B-602): which use made it, the model that answered, and fingerprints of the instructions,
    the tool catalogue and what was sent. Fingerprints and counts only: no words of a prompt, a reply or a tool result."""

    __tablename__ = "llm_usage"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    agent: Mapped[str] = mapped_column(String(48), index=True)  # agent key or 'ask' / 'assistant'
    task: Mapped[str] = mapped_column(String(24))               # advice / narrative / classify
    model: Mapped[str] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(24))           # anthropic / openai / none(fallback)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    est_cost: Mapped[float] = mapped_column(Float, default=0.0)  # USD, indicative
    is_fallback: Mapped[bool] = mapped_column(Boolean, default=False)
    redacted_count: Mapped[int] = mapped_column(Integer, default=0)
    # B-602. `agent` above is the use's key (an agent, "conversation", "client_conversation", "skill", "persona", "llm_test").
    surface: Mapped[str | None] = mapped_column(String(24), default=None)        # conversation / agent / skill / persona / admin_test
    prompt_fp: Mapped[str | None] = mapped_column(String(64), default=None)      # llm/fingerprint.py
    tools_fp: Mapped[str | None] = mapped_column(String(64), default=None)
    request_fp: Mapped[str | None] = mapped_column(String(64), default=None)
    stop_reason: Mapped[str | None] = mapped_column(String(24), default=None)
    thread_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, default=None)
    message_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, default=None, index=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, default=None, index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, default=None)
    # Milliseconds (B-602): to the whole answer, and on a streamed call to the first words. Empty where there is nothing to
    # time (no model answered, the call was not streamed, the round streamed no words) and on every row before: not recorded.
    latency_ms: Mapped[int | None] = mapped_column(Integer, default=None)
    first_token_ms: Mapped[int | None] = mapped_column(Integer, default=None)
    # Prompt caching (B-633): input the provider wrote to its cache and input it read back from it, which it bills apart
    # from `input_tokens` (the input read at full price). Empty where the call reported neither, and on every row before.
    cache_write_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    cache_read_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    # True where the model had no price in the sourced list (llm/prices.py), so `est_cost` is 0 and means "not priced",
    # never a guess (B-628). Empty on a row from before: priced as the table stood then, an unknown model at 5/15.
    unpriced: Mapped[bool | None] = mapped_column(Boolean, default=None)
    # The temperature that was sent (B-624). Empty where none was: the model refuses one, or no model was called.
    temperature: Mapped[float | None] = mapped_column(Float, default=None)
