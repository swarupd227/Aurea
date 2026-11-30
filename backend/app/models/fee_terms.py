"""Changing, ending and refunding a mandate's fee terms (B-510). Rules in `aurea_core/fee_terms.py`.

`FeeTermsChange` is what one person recorded from the signed document and a second person decides. `FeeRefund` is what is
owed back after an ended term's bill was credited in full and billed again pro rata. `FeeRepayment` is money a person
says went back, from its evidence: added, never edited.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class FeeTermsChange(Base):
    __tablename__ = "fee_terms_change"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    mandate_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mandate.id", ondelete="CASCADE"), index=True)
    arrangement_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fee_arrangement.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(8))                           # change | end
    status: Mapped[str] = mapped_column(String(12), default="waiting", index=True)   # waiting | confirmed | declined
    # A change: the first day of the new terms. An end: the last day of the terms.
    effective_on: Mapped[date] = mapped_column(Date)
    fee_schedule_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("fee_schedule.id", ondelete="RESTRICT"), nullable=True)
    billing_method: Mapped[str | None] = mapped_column(String(16), nullable=True)
    billing_frequency: Mapped[str | None] = mapped_column(String(16), nullable=True)
    householding: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    document: Mapped[str] = mapped_column(String(300))
    reason: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    new_arrangement_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)


class FeeRefund(Base):
    __tablename__ = "fee_refund"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    mandate_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("mandate.id", ondelete="SET NULL"), nullable=True, index=True)
    household_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    mandate_name: Mapped[str] = mapped_column(String(200))
    household_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    invoice_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("invoice.id", ondelete="CASCADE"), unique=True)
    credit_note_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("invoice.id", ondelete="CASCADE"))
    rebill_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("invoice.id", ondelete="SET NULL"), nullable=True)
    currency: Mapped[str] = mapped_column(String(8))
    charged: Mapped[float] = mapped_column(Numeric(20, 2))                 # what was taken, any GST included
    earned: Mapped[float] = mapped_column(Numeric(20, 2))                  # the days the terms ran, billed again, GST included
    due: Mapped[float] = mapped_column(Numeric(20, 2))                     # the unexpired part, to go back
    terms_ended_on: Mapped[date] = mapped_column(Date)                     # the last day the terms ran
    taken_on: Mapped[date] = mapped_column(Date)                           # when the fee left the client's cash
    status: Mapped[str] = mapped_column(String(12), default="outstanding", index=True)   # outstanding | repaid
    raised_by: Mapped[str] = mapped_column(String(200))


class FeeRepayment(Base):
    __tablename__ = "fee_repayment"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    refund_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fee_refund.id", ondelete="CASCADE"), index=True)
    amount: Mapped[float] = mapped_column(Numeric(20, 2))
    repaid_on: Mapped[date] = mapped_column(Date)
    method: Mapped[str] = mapped_column(String(16))
    account_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)    # only where it went back into a client account here
    evidence: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
