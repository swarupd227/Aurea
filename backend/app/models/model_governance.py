"""A model portfolio as a versioned, committee-approved product (B-431, aurea_core/model_governance.py).

A version is what a person proposed: the lines the model buys, its band, the planning assumptions it was built on and
the pack put to the committee. What became of it, each quarterly review and each retirement step are events. Both are
added and never edited. Approving writes the version's lines through to `target_allocation`, which every reader of a
model already reads, and marks the model governed.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Boolean, Date, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class ModelVersion(Base):
    __tablename__ = "model_version"
    __table_args__ = (UniqueConstraint("model_id", "version", name="uq_model_version_number"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    model_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("model_portfolio.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(24))                  # what the committee calls it, e.g. v2026.4
    change_class: Mapped[str] = mapped_column(String(24))           # worked from what differs, never typed
    changes: Mapped[dict] = mapped_column(JSON, default=dict)       # class_weights, schemes, terms: whether each moved
    lines: Mapped[list] = mapped_column(JSON, default=list)         # asset_class, instrument, weight, role, substitute, band
    previous_lines: Mapped[list] = mapped_column(JSON, default=list)   # what stood when it was proposed
    drift_band: Mapped[float] = mapped_column(Numeric(5, 4))
    previous_drift_band: Mapped[float] = mapped_column(Numeric(5, 4))
    benchmark_symbol: Mapped[str | None] = mapped_column(String(32), nullable=True)
    previous_benchmark_symbol: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # The planning assumptions it was built on. Neither is filled where the firm has none on file.
    assumption_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    vintage: Mapped[str | None] = mapped_column(String(24), nullable=True)
    pack: Mapped[str] = mapped_column(Text)                         # the proposer's case, in their words
    pack_document: Mapped[str] = mapped_column(String(300))
    figures: Mapped[dict] = mapped_column(JSON, default=dict)       # the pack's figures as they stood when proposed
    proposed_on: Mapped[date] = mapped_column(Date)
    proposed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    proposed_by_name: Mapped[str] = mapped_column(String(200))
    proposed_by_role: Mapped[str] = mapped_column(String(32))
    demonstration: Mapped[bool] = mapped_column(Boolean, default=False)


class ModelVersionEvent(Base):
    __tablename__ = "model_version_event"
    __table_args__ = (UniqueConstraint("model_id", "seq", name="uq_model_version_event_seq"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    model_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("model_portfolio.id", ondelete="CASCADE"), index=True)
    version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_version.id", ondelete="CASCADE"), nullable=True, index=True)
    seq: Mapped[int] = mapped_column(Integer)                       # the order events happened in, per model
    # proposed | approved | rejected | reviewed | retiring | retirement_withdrawn | retired
    kind: Mapped[str] = mapped_column(String(24))
    happened_on: Mapped[date] = mapped_column(Date)                 # the meeting or review date, on the firm's calendar
    by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    by_name: Mapped[str] = mapped_column(String(200))
    by_role: Mapped[str] = mapped_column(String(32))
    document: Mapped[str | None] = mapped_column(String(300), nullable=True)    # the minutes or review pack
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)        # a review's figures, a retirement's successor
