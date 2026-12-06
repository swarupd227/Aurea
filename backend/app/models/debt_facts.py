"""What a person recorded about a debt scheme's maturity, modified duration and yield from its factsheet (B-545, India L200-6).
Added and never edited; which row stands for each fact is `aurea_core/debt_facts.py`. A NULL column is "this document was not
read for it", which is not "none".
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Date, ForeignKey, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class DebtFact(Base):
    """One document's debt facts about one scheme."""

    __tablename__ = "debt_fact"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"), index=True)
    as_of: Mapped[date] = mapped_column(Date)                        # the document's date
    document: Mapped[str] = mapped_column(String(300))
    maturity_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    modified_duration: Mapped[float | None] = mapped_column(Numeric(8, 3), nullable=True)   # years, as the document states it
    stated_yield: Mapped[float | None] = mapped_column(Numeric(7, 3), nullable=True)        # percent a year, as the document states it
    yield_basis: Mapped[str | None] = mapped_column(String(120), nullable=True)             # the document's own name for it
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))
