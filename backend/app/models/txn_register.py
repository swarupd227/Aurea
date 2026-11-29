"""The transaction register (B-466, India L200-4 sections 3 and 9).

A submission is one instruction sent to a rail or a registrar, added once from its document. What happened to it (confirmed, rejected, a
manual touch, a withdrawal) is a later step, added and never edited. Where it stands is worked out from those steps. Nothing here is an
order, a holding, a unit or cash, and no PAN or Aadhaar is kept.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Date, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class TxnSubmission(Base):
    __tablename__ = "txn_submission"
    __table_args__ = (UniqueConstraint("firm_id", "reference", name="uq_txn_submission_reference"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    reference: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(24))                                    # purchase | redemption | ... | bank_change
    rail: Mapped[str] = mapped_column(String(16))
    rail_reference: Mapped[str | None] = mapped_column(String(60), nullable=True)    # the rail's own request number
    folio_or_demat: Mapped[str | None] = mapped_column(String(40), nullable=True)
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("order.id", ondelete="SET NULL"), nullable=True, index=True)
    account_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("account.id", ondelete="SET NULL"), nullable=True)
    household_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("household.id", ondelete="SET NULL"), nullable=True, index=True)
    submitted_on: Mapped[date] = mapped_column(Date, index=True)
    document: Mapped[str] = mapped_column(String(300))
    # The rejected submission this one sends again, if one. A submission sent again is not straight-through.
    resubmits_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("txn_submission.id", ondelete="SET NULL"), nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))


class TxnStep(Base):
    __tablename__ = "txn_step"
    __table_args__ = (UniqueConstraint("submission_id", "number", name="uq_txn_step_number"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    submission_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("txn_submission.id", ondelete="CASCADE"), index=True)
    number: Mapped[int] = mapped_column(Integer)                                     # 1, 2, 3 within the submission
    kind: Mapped[str] = mapped_column(String(12))                                    # confirmed | rejected | touch | withdraw
    on_day: Mapped[date] = mapped_column(Date)
    cause: Mapped[str | None] = mapped_column(String(16), nullable=True)             # a rejection: kyc | bank_name | ...
    touch: Mapped[str | None] = mapped_column(String(20), nullable=True)             # a manual touch: its classification
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)             # the rail's words, what was done, or why withdrawn
    document: Mapped[str | None] = mapped_column(String(300), nullable=True)
    target_number: Mapped[int | None] = mapped_column(Integer, nullable=True)        # a withdrawal: the step withdrawn; 0 is the submission
    recorded_by: Mapped[str] = mapped_column(String(200))
