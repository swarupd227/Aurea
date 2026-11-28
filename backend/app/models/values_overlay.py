"""What a person recorded about an instrument from a named document, for a values overlay (B-442, India L200-3): a
screening result by provider, and the sector split a document states. Both are added and never edited; which row stands
is `aurea_core/values_overlay.py`.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class InstrumentScreen(Base):
    """One provider's result on one screen for one instrument, as one document states it."""

    __tablename__ = "instrument_screen"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"), index=True)
    screen: Mapped[str] = mapped_column(String(24))
    result: Mapped[str] = mapped_column(String(16))      # compliant | non_compliant | not_covered
    provider: Mapped[str] = mapped_column(String(120))
    as_of: Mapped[date] = mapped_column(Date)            # the document's date
    document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))


class InstrumentSectorSplit(Base):
    """The share of one instrument in each sector, as one document states it. What it leaves out stays unclassified."""

    __tablename__ = "instrument_sector_split"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"), index=True)
    sectors: Mapped[dict] = mapped_column(JSON, default=dict)   # {sector as the document names it: fraction}
    as_of: Mapped[date] = mapped_column(Date)
    document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))
