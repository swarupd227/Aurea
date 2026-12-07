"""What the segregation control found on a day (B-558): the artefact of the scheduled join.

Added and never edited. A row is added the first time the control runs in a month, and again in that month only when what it
found changed. `rows` is the exceptions as they stood, so a later record does not rewrite what was seen.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class SegregationRun(Base):
    __tablename__ = "segregation_run"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    run_on: Mapped[date] = mapped_column(Date)
    month: Mapped[str] = mapped_column(String(7), index=True)     # YYYY-MM on the firm's calendar
    state: Mapped[str] = mapped_column(String(16))                # assessed | not_assessed
    advised: Mapped[int] = mapped_column(Integer)                 # households with an Investment Adviser capacity on record
    exceptions: Mapped[int] = mapped_column(Integer)
    needs_fact: Mapped[int] = mapped_column(Integer)
    rows: Mapped[list] = mapped_column(JSON, default=list)
    found: Mapped[list] = mapped_column(JSON, default=list)       # the keys compared, to tell whether anything changed
