"""What a person recorded about the three ways to hold an overseas exposure (B-548, India L200-6 section 7).

Each row is added and never edited: a later notice or document is a new row, and the latest by its own date stands. Nothing is assumed:
a headroom is what a fund house's notice states, a GIFT City fund's terms are what its document states, and a foreign holding's particulars
are what the broker's statement states. Empty means nobody recorded it, which is not the same as none."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Date, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class OverseasFundHeadroom(Base):
    """What a fund house's notice says is left, in dollars, under the industry limit that binds an Indian scheme investing overseas.
    `limit_kind` is `securities` or `etf`. `subscriptions` is `open`, `limited` or `suspended` as the notice states, empty if it does not."""

    __tablename__ = "overseas_fund_headroom"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"), index=True)
    limit_kind: Mapped[str] = mapped_column(String(10))
    headroom_usd: Mapped[float] = mapped_column(Numeric(20, 2))
    notice_on: Mapped[date] = mapped_column(Date)
    subscriptions: Mapped[str | None] = mapped_column(String(10), nullable=True)
    source_document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))


class GiftCityFund(Base):
    """A fund domiciled in the GIFT City IFSC, as its document states it. `structure` is the document's own name for it. `lrs_applies` is
    `yes` or `no` only where a document says so. Every other term is empty when the document is silent."""

    __tablename__ = "gift_city_fund"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"), index=True)
    structure: Mapped[str] = mapped_column(String(120))
    fund_house: Mapped[str] = mapped_column(String(160))
    fund_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    minimum_usd: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    expense_ratio_pct: Mapped[float | None] = mapped_column(Numeric(6, 3), nullable=True)
    redemption_terms: Mapped[str | None] = mapped_column(String(200), nullable=True)
    lock_in_months: Mapped[int | None] = mapped_column(Integer, nullable=True)
    lrs_applies: Mapped[str | None] = mapped_column(String(3), nullable=True)
    tax_note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    notice_on: Mapped[date] = mapped_column(Date)
    source_document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))


class ForeignHoldingFact(Base):
    """The particulars of one person's direct overseas holding, from the overseas broker's statement: who holds it and where. The latest by
    the statement's date stands for a person and an instrument."""

    __tablename__ = "foreign_holding_fact"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"), index=True)
    broker: Mapped[str] = mapped_column(String(160))
    country: Mapped[str] = mapped_column(String(80))
    first_acquired_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    statement_on: Mapped[date] = mapped_column(Date)
    source_document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
