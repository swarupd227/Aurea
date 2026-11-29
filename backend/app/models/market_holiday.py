"""A year's holiday list as a person recorded it from the circular (B-468, `aurea_core/market_holidays.py`).

One row is one version of one calendar for one year: the whole list as it stands after that record, with the circular each day came
from. Added and never edited: the latest version stands.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class MarketHoliday(Base):
    __tablename__ = "market_holiday"
    __table_args__ = (UniqueConstraint("firm_id", "calendar", "year", "version", name="uq_market_holiday_version"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    calendar: Mapped[str] = mapped_column(String(12))           # exchange | clearing | fund
    year: Mapped[int] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(8))                # list | change
    # The standing list after this record: [{"day": "YYYY-MM-DD", "name": str | None, "circular": str}].
    days: Mapped[list] = mapped_column(JSON, default=list)
    added: Mapped[list] = mapped_column(JSON, default=list)     # ISO days this record added
    withdrawn: Mapped[list] = mapped_column(JSON, default=list)  # ISO days this record took off
    document: Mapped[str] = mapped_column(String(300))          # the circular, and where it is filed
    circular_on: Mapped[date] = mapped_column(Date)
    reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))
