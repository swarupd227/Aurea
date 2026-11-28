"""A systematic transfer plan: a client's standing instruction to move money each month from a liquid fund into another
scheme of the same fund house (B-439)."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Boolean, Date, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Stp(Base):
    """A monthly redemption of a fixed amount from one liquid fund and purchase of one other fund, in one account, from
    the client's signed instruction."""

    __tablename__ = "stp"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("account.id", ondelete="CASCADE"), index=True)
    source_instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"))
    target_instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"))
    amount: Mapped[float] = mapped_column(Numeric(20, 2))
    day_of_month: Mapped[int] = mapped_column(Integer)
    starts_on: Mapped[date] = mapped_column(Date)
    # The first transfer date as the card showed it: none is made before it, so recording one moves nothing that day's
    # month has already passed.
    first_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date | None] = mapped_column(Date)
    # Where the client's signed instruction is on file. Empty only when simulated, on a demonstration firm.
    evidence_ref: Mapped[str | None] = mapped_column(String(300))
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)
    recorded_by: Mapped[str] = mapped_column(String(200))
    ended_on: Mapped[date | None] = mapped_column(Date)
    ended_by: Mapped[str | None] = mapped_column(String(200))
    end_reason: Mapped[str | None] = mapped_column(String(300))
    # The month (YYYY-MM) of the last transfer tried: one try a month.
    last_month: Mapped[str | None] = mapped_column(String(7))
    # Each transfer tried: what was redeemed and bought with its gain and load, or why it was missed.
    history: Mapped[list] = mapped_column(JSON, default=list)
