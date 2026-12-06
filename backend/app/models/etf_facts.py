"""What a person recorded about an exchange-traded or index product from a screen or document (B-542, India L200-6).
Added and never edited; which row stands for each fact is `aurea_core/etf_facts.py`. A NULL column is "this record did not state it",
which is not "none".
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Date, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class EtfFact(Base):
    """One screen's or document's passive-product facts about one instrument."""

    __tablename__ = "etf_fact"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"), index=True)
    as_of: Mapped[date] = mapped_column(Date)                         # the screen's or document's date
    document: Mapped[str] = mapped_column(String(300))                # the screen or document it was read from
    vehicle: Mapped[str | None] = mapped_column(String(16), nullable=True)                         # etf or index_fund
    spread_pct: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)                 # bid-ask spread, percent of the price
    premium_discount_pct: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)       # percent against the stated iNAV; a premium is positive
    avg_traded_value: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)          # rupees a day, as the screen states it
    traded_value_days: Mapped[int | None] = mapped_column(Integer, nullable=True)                  # the days that average spans
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))
