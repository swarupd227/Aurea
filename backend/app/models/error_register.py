"""The error register and error account (B-476, India L200-4 section 8).

An error is added once, as found. What is done about it (a root cause, a linked order, a cost from its document, compliance's review) is a
later step, added and never edited. Where an error stands is worked out from those steps. Nothing here is a holding, a unit or cash.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class ErrorRecord(Base):
    __tablename__ = "error_record"
    __table_args__ = (UniqueConstraint("firm_id", "reference", name="uq_error_record_reference"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    reference: Mapped[str] = mapped_column(String(20))
    error_class: Mapped[str] = mapped_column(String(24))
    summary: Mapped[str] = mapped_column(String(1000))                           # what happened, in the recorder's words
    occurred_on: Mapped[date | None] = mapped_column(Date, nullable=True)        # None: not known, so "found the same day" is not assessed
    found_on: Mapped[date] = mapped_column(Date, index=True)
    household_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("household.id", ondelete="SET NULL"), nullable=True, index=True)
    # The break it was opened from, if one, with what the break showed that day. Opening an error resolves no break.
    source_kind: Mapped[str | None] = mapped_column(String(20), nullable=True)   # settlement_break | nav_break | recon_break
    source_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)     # the order's or the reconciliation break's id
    source_evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    recorded_by: Mapped[str] = mapped_column(String(200))


class ErrorStep(Base):
    __tablename__ = "error_step"
    __table_args__ = (UniqueConstraint("error_id", "number", name="uq_error_step_number"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    error_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("error_record.id", ondelete="CASCADE"), index=True)
    number: Mapped[int] = mapped_column(Integer)                                 # 1, 2, 3 within the error
    kind: Mapped[str] = mapped_column(String(16))                                # root_cause | order | cost | note | withdraw | review
    root_cause: Mapped[str | None] = mapped_column(String(24), nullable=True)
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("order.id", ondelete="SET NULL"), nullable=True, index=True)
    order_role: Mapped[str | None] = mapped_column(String(16), nullable=True)    # in_error | offset | replacement
    cost_kind: Mapped[str | None] = mapped_column(String(12), nullable=True)     # cost | recovery
    amount: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)  # as the document states it, never worked out
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    document: Mapped[str | None] = mapped_column(String(300), nullable=True)
    outcome: Mapped[str | None] = mapped_column(String(16), nullable=True)       # a review: closed | returned | not_an_error | reopened
    note: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    target_number: Mapped[int | None] = mapped_column(Integer, nullable=True)    # a withdrawal: the step it withdraws
    recorded_by: Mapped[str] = mapped_column(String(200))
