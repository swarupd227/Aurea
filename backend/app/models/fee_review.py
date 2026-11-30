"""The fee file and the yearly recalculation (B-511). Rules in `aurea_core/fee_file.py` and `aurea_core/fee_review.py`.

Every row here is added and never edited. `FeeAuaSnapshot` is the holdings, prices and dates a bill was worked on.
`FeeConvention` and `SecondOpinionArrangement` are what a person recorded from a document. A `FeeReview` and its lines are
one recalculation as it read on its day; a disposition and a reimbursement are what a person then did about a line.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import JSON, Date, DateTime, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class FeeAuaSnapshot(Base):
    __tablename__ = "fee_aua_snapshot"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    invoice_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("invoice.id", ondelete="CASCADE"), unique=True)
    basis: Mapped[str] = mapped_column(String(12))                         # snapshot | as_at
    basis_date: Mapped[date] = mapped_column(Date)
    cash: Mapped[float] = mapped_column(Numeric(20, 2))
    securities: Mapped[float] = mapped_column(Numeric(20, 2))
    positions: Mapped[list] = mapped_column(JSON, default=list)            # one row an account and instrument
    not_assessed: Mapped[list] = mapped_column(JSON, default=list)         # what could not be valued on the day
    copied_from: Mapped[str | None] = mapped_column(String(32), nullable=True)   # the bill a pro rata one was worked from
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FeeConvention(Base):
    __tablename__ = "fee_convention"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(12), index=True)              # aua_basis | interest
    basis: Mapped[str | None] = mapped_column(String(24), nullable=True)   # securities_only | cash_and_securities
    annual_rate: Mapped[float | None] = mapped_column(Numeric(7, 6), nullable=True)
    day_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    runs_from: Mapped[str | None] = mapped_column(String(8), nullable=True)      # taken | billed
    document: Mapped[str] = mapped_column(String(300))
    reason: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SecondOpinionArrangement(Base):
    """The distribution arrangement a recorded second-opinion fee rests on. The latest row for a fee stands."""

    __tablename__ = "fee_second_opinion_arrangement"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    fee_record_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("adviser_fee_record.id", ondelete="CASCADE"), index=True)
    distributor: Mapped[str] = mapped_column(String(200))
    arn: Mapped[str | None] = mapped_column(String(40), nullable=True)     # as the document states it, never checked
    since: Mapped[date] = mapped_column(Date)
    assets: Mapped[float] = mapped_column(Numeric(18, 2))
    document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FeeReview(Base):
    __tablename__ = "fee_review"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    year_label: Mapped[str] = mapped_column(String(12), index=True)
    year_start: Mapped[date] = mapped_column(Date)
    year_end: Mapped[date] = mapped_column(Date)
    as_of: Mapped[date] = mapped_column(Date)
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    families: Mapped[list] = mapped_column(JSON, default=list)             # every family, including those that agree
    run_by: Mapped[str] = mapped_column(String(200))
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FeeReviewLine(Base):
    __tablename__ = "fee_review_line"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    review_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fee_review.id", ondelete="CASCADE"), index=True)
    family_key: Mapped[str] = mapped_column(String(80))
    family: Mapped[str] = mapped_column(String(300))
    household_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    invoice_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    mandate_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    kind: Mapped[str] = mapped_column(String(32))
    currency: Mapped[str] = mapped_column(String(8), default="INR")
    expected: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    charged: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    variance: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    bps: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    detail: Mapped[str] = mapped_column(String(600))
    fingerprint: Mapped[str] = mapped_column(String(240), index=True)      # the same finding on a later run


class FeeReviewDisposition(Base):
    __tablename__ = "fee_review_disposition"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    line_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fee_review_line.id", ondelete="CASCADE"), index=True)
    fingerprint: Mapped[str] = mapped_column(String(240), index=True)
    decision: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(String(300))
    document: Mapped[str] = mapped_column(String(300))
    decided_by: Mapped[str] = mapped_column(String(200))
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FeeReimbursement(Base):
    """Money a person says went back to a client for a variance, from its evidence. It writes no invoice."""

    __tablename__ = "fee_reimbursement"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    line_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fee_review_line.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    family_key: Mapped[str] = mapped_column(String(80))
    year_label: Mapped[str] = mapped_column(String(12))
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    household_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    currency: Mapped[str] = mapped_column(String(8))
    amount: Mapped[float] = mapped_column(Numeric(20, 2))                  # the fee going back
    interest_due: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)   # on the recorded convention only
    interest_paid: Mapped[float] = mapped_column(Numeric(20, 2), default=0)
    interest_terms: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    repaid_on: Mapped[date] = mapped_column(Date)
    method: Mapped[str] = mapped_column(String(16))
    account_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    evidence: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
