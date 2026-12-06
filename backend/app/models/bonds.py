"""What a person recorded from a REIT or InvIT distribution statement (B-541): one payment split into its components. Added and never
edited: a correction is a new row naming the one it corrects, with a reason. Nothing here moves money or works out a tax."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Date, ForeignKey, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class ReitDistribution(Base):
    """A distribution as its statement splits it: interest, dividend, repayment of capital and other, in rupees as the statement states them.

    `trust_kind` is `reit` or `invit`. `corrects_id` set means this row stands in place of that one."""

    __tablename__ = "reit_distribution"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    person_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"), nullable=True)
    trust_kind: Mapped[str] = mapped_column(String(8))
    unit_name: Mapped[str] = mapped_column(String(200))
    paid_on: Mapped[date] = mapped_column(Date)
    interest: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    dividend: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    repayment_of_capital: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    other: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    stated_total: Mapped[float | None] = mapped_column(Numeric(18, 2), nullable=True)
    corrects_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("reit_distribution.id", ondelete="SET NULL"), nullable=True)
    source_document: Mapped[str] = mapped_column(String(300))
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))
