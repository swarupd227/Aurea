"""AI / LLM model-risk management (L200-8 §8) — the one piece of the platform's own
agentic-AI reference-architecture alignment that was missing: a use-case inventory with
owners and risk tiers, a change-control log for prompts/models/tools, and production
monitoring for entitlement violations at zero tolerance.

Everything else L200-8 §8 asks for already exists elsewhere and is deliberately reused,
not duplicated: golden-set evaluation (`app.provenance.eval_gates`), per-agent quality
scoring and auto-narrowing autonomy (`app.provenance.evaluation`), and usage/cost
telemetry (`app.llm.usage`). This module is the register that ties a use case's identity
(who owns it, what risk tier it's rated) to those existing signals, plus the two concepts
that had no home at all: change control and entitlement-violation logging.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.withdrawal import Withdrawable

RISK_TIERS = ("low", "medium", "high")
# model: a planning engine (B-189). call_point: somewhere a language model is called that is not an agent (B-606).
USE_CASE_CATEGORIES = ("agent", "tool", "narration", "model", "call_point")
USE_CASE_STATUSES = ("active", "retired")
CHANGE_TYPES = ("prompt", "model", "tool_definition", "risk_tier", "other")
# Where a change entry came from (B-608). None on an entry typed by hand before change control read fingerprints.
# "rebased" is not a change: it pairs a whole module's fingerprint with that of the instructions read out of it (B-627).
CHANGE_ORIGINS = ("first_seen", "detected", "accepted", "routing", "rebased")
EVALUATION_RESULTS = ("pass", "fail", "not_assessed")


class AIUseCase(Base):
    """One AI-touching capability — an agent, a conversational tool, or a narration
    point — with a named owner and a risk tier, the register L200-8 §8 calls for."""

    __tablename__ = "ai_use_case"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    use_case_key: Mapped[str] = mapped_column(String(64), index=True)  # agent_key, tool_key, or a narration label
    name: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(16), default="agent")  # agent | tool | narration
    description: Mapped[str] = mapped_column(Text)
    owner: Mapped[str] = mapped_column(String(120))
    risk_tier: Mapped[str] = mapped_column(String(8), default="medium", index=True)
    status: Mapped[str] = mapped_column(String(16), default="active")
    review_cadence_days: Mapped[int] = mapped_column(Integer, default=180)
    last_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The named person who owns it (B-606). `owner` above is a role title from the seed; None here means no person is named.
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True, default=None)
    # Whose the risk tier is (B-626): "seeded" where the seed wrote it and nobody has decided it, "person" once compliance
    # set or confirmed it with a reason. Empty on a row from before this was kept, which reads as it always did.
    tier_basis: Mapped[str | None] = mapped_column(String(16), nullable=True, default=None)


class AIChangeLogEntry(Base):
    """A change-control record for a prompt, model choice, or tool definition — treating
    the AI layer's own source "as on code" per L200-8 §8, i.e. reviewed and logged, not
    edited silently. This is a paper trail an admin records, not an automatic source-diff
    tracker — there is no in-app prompt/tool editor today for this to attach to."""

    __tablename__ = "ai_change_log_entry"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    use_case_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ai_use_case.id", ondelete="SET NULL"), nullable=True, index=True
    )
    change_type: Mapped[str] = mapped_column(String(16), default="other")
    description: Mapped[str] = mapped_column(Text)
    previous_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    changed_by: Mapped[str] = mapped_column(String(200))
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # B-608: change control read from fingerprints (aurea_core/ai_changes.py). An entry is added and never edited.
    # `use_key` is the use it is about ("task:advice" for the model a task runs on); `previous_value` and `new_value` hold
    # the fingerprints or the model names. `answers_id` is the detection an acceptance answers, `evaluation_ids` the
    # evaluations it rested on.
    use_key: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None, index=True)
    origin: Mapped[str | None] = mapped_column(String(16), nullable=True, default=None)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, default=None)
    answers_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, default=None)
    evaluation_ids: Mapped[list | None] = mapped_column(JSON, nullable=True, default=None)


class AIEvaluation(Base, Withdrawable):
    """One evaluation of one AI use, as a person recorded it from its evidence (B-607, aurea_core/ai_evaluation.py): the
    model and the fingerprints of the instructions and tools it was run on, each case family's result, and the document.
    Added and never edited; withdrawn with a reason, never deleted. `result` is worked out from `cases`, never typed."""

    __tablename__ = "ai_evaluation"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    use_key: Mapped[str] = mapped_column(String(64), index=True)
    model: Mapped[str] = mapped_column(String(100))
    prompt_fp: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tools_fp: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cases: Mapped[dict] = mapped_column(JSON, default=dict)          # family -> pass | fail | not_assessed
    result: Mapped[str] = mapped_column(String(16))
    risk_tier_at: Mapped[str | None] = mapped_column(String(8), nullable=True)   # the use's tier when recorded, if any
    document: Mapped[str] = mapped_column(String(300))
    # B-631: true where Astra ran fixed cases against the model (aurea_core/ai_eval_run.py); `run_detail` then holds each
    # case's outcome, the pass mark it was read against and the calls it made. Empty on an evaluation a person recorded.
    run_by_astra: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=None)
    run_detail: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=None)
    evaluated_on: Mapped[date] = mapped_column(Date)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    recorded_by_name: Mapped[str] = mapped_column(String(200))
    # The instant it was recorded, to the microsecond: of two evaluations dated the same day the later recorded stands.
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


BAR_QUALITY_MEASURES = ("approval_rate", "evaluation")


class AIUseBar(Base):
    """What a person said is good enough for one AI use (B-606, aurea_core/ai_bar.py): a quality measure, latency and cost
    a call, with their reason. Added and never edited: a new bar is a new row and the latest stands. A part left empty
    was not stated, and nothing here is ever a default."""

    __tablename__ = "ai_use_bar"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    use_key: Mapped[str] = mapped_column(String(64), index=True)
    quality_measure: Mapped[str | None] = mapped_column(String(16), nullable=True)     # approval_rate | evaluation
    min_approval_rate: Mapped[float | None] = mapped_column(Float, nullable=True)      # 0..1, with approval_rate
    max_p50_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_p95_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)           # a model call
    reason: Mapped[str] = mapped_column(Text)
    stated_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    stated_by_name: Mapped[str] = mapped_column(String(200))
    stated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class EntitlementViolation(Base):
    """A blocked attempt to act outside what a role/agent was entitled to — the
    zero-tolerance production-monitoring metric L200-8 §8 names. Every row here is an
    attempt the existing RBAC/decision-rights layers already stopped; this table exists so
    "how many, by whom, how often" is a query instead of unlogged noise."""

    __tablename__ = "entitlement_violation"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True
    )
    actor_role: Mapped[str] = mapped_column(String(32))
    violation_type: Mapped[str] = mapped_column(String(32))  # tool_role_forbidden | decision_rights_forbidden
    subject_key: Mapped[str] = mapped_column(String(64))     # the tool_key or agent_key involved
    detail: Mapped[str] = mapped_column(Text)
    blocked: Mapped[bool] = mapped_column(Boolean, default=True)  # always True today — nothing gets through
