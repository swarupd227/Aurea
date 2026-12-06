"""A PMS client's realised gains and losses for a completed tax year, and the manager's turnover, as a statement states them (B-546).

Added and never edited: a corrected statement is a new row and the latest for a client and year stands. Every figure is read off the manager's
capital gains statement or the demat's, by a person; a bucket the document does not state is left empty (not stated), never zero.
"""
from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class PmsRealisedYear(Base):
    """Gains are in rupees and signed (a loss is negative). The four buckets are `tax_india`'s: short-term equity, long-term equity, short-term
    slab and long-term other. `turnover_ratio` is the portfolio turnover the statement states, in times a year (1.5 is one and a half times);
    `reported_return` is the return the manager states for the year as a fraction; `opening_value` is the portfolio's value at the year's start."""

    __tablename__ = "pms_realised_year"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    mandate_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mandate.id", ondelete="CASCADE"), index=True)
    tax_year: Mapped[str] = mapped_column(String(9))                                   # "2025-26"
    source: Mapped[str] = mapped_column(String(10), default="statement")               # statement | demat
    st_equity: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    lt_equity: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    st_slab: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    lt_other: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    turnover_ratio: Mapped[float | None] = mapped_column(Numeric(10, 4), nullable=True)
    reported_return: Mapped[float | None] = mapped_column(Numeric(10, 6), nullable=True)
    opening_value: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
