"""What a person records about a quarter-end close (B-514, `aurea_core/quarter_close.py`): that it was opened, and who
owns each step by what day. Both are added and never edited. Where a step stands is never kept: it is read from evidence."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class CloseRecord(Base):
    __tablename__ = "close_record"
    __table_args__ = (UniqueConstraint("firm_id", "quarter_end"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    quarter_label: Mapped[str] = mapped_column(String(16))
    quarter_start: Mapped[date] = mapped_column(Date)
    quarter_end: Mapped[date] = mapped_column(Date)
    households: Mapped[list] = mapped_column(JSON, default=list)   # who a package is due to, as it stood at opening
    note: Mapped[str] = mapped_column(String(500))
    recorded_by: Mapped[str] = mapped_column(String(200))


class CloseStep(Base):
    __tablename__ = "close_step"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    close_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("close_record.id", ondelete="CASCADE"), index=True)
    step: Mapped[str] = mapped_column(String(16))
    owner_id: Mapped[uuid.UUID] = mapped_column()
    owner_name: Mapped[str] = mapped_column(String(200))
    due_on: Mapped[date] = mapped_column(Date)
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))
