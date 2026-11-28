"""What the construction scoreboard keeps (B-448, `aurea_core/construction_scoreboard.py`). Everything else it shows is
worked out when it is read.

`BandObservation` is written by the worker alone: that a mandate was seen outside a band on one day and was still there
on another. It says nothing about the days before the first sighting. `PlanException` is a person's record of why a
regular-plan holding is kept, added and never edited; the latest for a mandate and scheme stands.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Date, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class BandObservation(Base):
    __tablename__ = "band_observation"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    mandate_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mandate.id", ondelete="CASCADE"), index=True)
    term: Mapped[str] = mapped_column(String(80))  # allocation:equity, as an IPS finding names it
    first_seen: Mapped[date] = mapped_column(Date)
    last_seen: Mapped[date] = mapped_column(Date)
    # The day it was first seen back inside, or the mandate stopped being managed. A later breach is a new row.
    closed_on: Mapped[date | None] = mapped_column(Date, nullable=True)


class PlanException(Base):
    __tablename__ = "plan_exception"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    mandate_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mandate.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"), index=True)
    reason: Mapped[str] = mapped_column(Text)
    document: Mapped[str] = mapped_column(String(300))
    recorded_on: Mapped[date] = mapped_column(Date)
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))
    # The order of the records for one mandate and scheme, which a timestamp alone does not settle.
    seq: Mapped[int] = mapped_column(Integer, default=1)
