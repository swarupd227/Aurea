"""What a person recorded for the scheme screen (B-445, India L200-3): a scheme's portfolio as a monthly disclosure
states it, and what the screen reads the scheme against (a named reference instrument, and the limits its scheme
document states). Both are added and never edited; which row stands is `aurea_core/scheme_screen.py`.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Boolean, Date, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class SchemePortfolio(Base):
    """One disclosure's portfolio for one plan of a scheme. NULL is "this record does not state it"."""

    __tablename__ = "scheme_portfolio"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"), index=True)
    as_of: Mapped[date] = mapped_column(Date)               # the date the portfolio is stated for
    document: Mapped[str] = mapped_column(String(300))
    cap_split: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)   # {"large": 0.62, ...}, fractions
    holdings: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)    # [{"name", "isin", "weight"}]
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))


class SchemeScreenBasis(Base):
    """What the screen reads a scheme against. `states_reference` with no instrument is "no reference from now"; limits
    [] is "no limit from now". NULL limits leave the limits on file standing."""

    __tablename__ = "scheme_screen_basis"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"), index=True)
    as_of: Mapped[date] = mapped_column(Date)               # the document's date
    document: Mapped[str] = mapped_column(String(300))
    states_reference: Mapped[bool] = mapped_column(Boolean, default=False)
    reference_instrument_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("instrument.id", ondelete="SET NULL"), nullable=True)
    limits: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)      # [{"bucket", "bound", "share"}]
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))
