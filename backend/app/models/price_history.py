"""Price history loaded from a file a person supplies (B-444).

Kept apart from `price` on purpose: nothing that values a holding, fills an order or bills a fee reads these tables, so a
file can neither overwrite a price the product holds nor stand in for one. `app/aurea_core/price_history.py` is the only
reader and writer.

Points are added and never edited. A mistaken file is withdrawn as a whole, with a reason; its record and points stay.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Index, Numeric, SmallInteger, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class PriceImport(Base):
    """One file a person loaded: who, when, from what, and what became of each row."""

    __tablename__ = "price_import"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    channel: Mapped[str] = mapped_column(String(16))  # page | conversation
    file_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Where the person says the file came from, in their words.
    source_note: Mapped[str] = mapped_column(String(300))
    file_format: Mapped[str] = mapped_column(String(16))  # amfi_history | csv
    digest: Mapped[str] = mapped_column(String(64))  # sha256 of the text as read
    loaded_by: Mapped[str] = mapped_column(String(254))
    loaded_by_name: Mapped[str] = mapped_column(String(200))
    loaded_by_role: Mapped[str] = mapped_column(String(32))
    loaded_on: Mapped[date] = mapped_column(Date)  # the firm's day
    counts: Mapped[dict] = mapped_column(JSON, default=dict)
    # Rows that disagreed with a price already held, and were not stored. Capped; `counts` has the full number.
    differences: Mapped[list] = mapped_column(JSON, default=list)
    withdrawn_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    withdrawn_by: Mapped[str | None] = mapped_column(String(254), nullable=True)
    withdrawn_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class PriceHistoryPoint(Base):
    """One dated value of one instrument, as one file gave it."""

    __tablename__ = "price_history_point"
    __table_args__ = (
        UniqueConstraint("import_id", "instrument_id", "as_of", name="uq_price_history_point"),
        Index("ix_price_history_point_series", "firm_id", "instrument_id", "as_of"),
    )

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"))
    import_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("price_import.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"), index=True)
    as_of: Mapped[date] = mapped_column(Date)
    value: Mapped[float] = mapped_column(Numeric(20, 6))
    currency: Mapped[str] = mapped_column(String(3))
    # Decimal places the file wrote (at least 2, at most 6): a later fetched price agrees if it rounds to the same.
    places: Mapped[int] = mapped_column(SmallInteger, default=6)
