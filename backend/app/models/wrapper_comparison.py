"""A recorded wrapper comparison (B-534, L200-6 R16): SIF, Category III AIF and an advisory-implemented hedge on one stated return,
as it stood on the day, kept with the program-selection version in force. Added and never edited."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, Float, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class WrapperComparison(Base):
    __tablename__ = "wrapper_comparison"
    __table_args__ = (UniqueConstraint("household_id", "version", name="uq_wrapper_comparison_version"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    # The program-selection version in force when it was recorded; None where the household had none.
    selection_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("program_selection.id", ondelete="SET NULL"), nullable=True, index=True)
    selection_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    recorded_on: Mapped[date] = mapped_column(Date)
    # The adviser's own stated yearly return before tax, percent: an assumption they stated, not a forecast.
    rate: Mapped[float] = mapped_column(Float)
    amount: Mapped[float] = mapped_column(Float)
    months: Mapped[int] = mapped_column(Integer)
    document: Mapped[str] = mapped_column(String(300))
    # wrapper_comparison.comparison as it stood, with the terms stated.
    comparison: Mapped[dict] = mapped_column(JSON, default=dict)
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))
