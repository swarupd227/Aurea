"""A systematic investment plan: a client's standing instruction to buy a mutual fund each month (India row 4)."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Boolean, Date, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Sip(Base):
    """A monthly purchase of one fund in one account, for a fixed amount, from the client's signed registration."""

    __tablename__ = "sip"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("account.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"))
    amount: Mapped[float] = mapped_column(Numeric(20, 2))
    day_of_month: Mapped[int] = mapped_column(Integer)
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date | None] = mapped_column(Date)
    # Where the client's signed registration is on file. Empty only when simulated, on a demonstration firm.
    evidence_ref: Mapped[str | None] = mapped_column(String(300))
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)
    recorded_by: Mapped[str] = mapped_column(String(200))
    ended_on: Mapped[date | None] = mapped_column(Date)
    ended_by: Mapped[str | None] = mapped_column(String(200))
    end_reason: Mapped[str | None] = mapped_column(String(300))
    # The month (YYYY-MM) of the last instalment tried: one try a month, as a bank's SIP debit is.
    last_month: Mapped[str | None] = mapped_column(String(7))
    history: Mapped[list] = mapped_column(JSON, default=list)
    # A step-up, only as the registration states it (B-394, aurea_core/sip_step_up.py): a percentage, how often, and the
    # most any one instalment may be. All empty is a level SIP.
    step_up_percent: Mapped[float | None] = mapped_column(Numeric(5, 2))
    step_up_every_months: Mapped[int | None] = mapped_column(Integer)
    step_up_cap: Mapped[float | None] = mapped_column(Numeric(20, 2))
    # The goal a person recorded this SIP as saving towards: that goal's contributions in every projection are this schedule.
    goal_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("goal.id", ondelete="SET NULL"), index=True)


class SipPause(Base):
    """The client's instruction not to buy for a time, between two days, from their document (B-465). Added and never edited:
    the latest row for the same first day stands, and a pause ended early is a later row with an earlier last day."""

    __tablename__ = "sip_pause"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    sip_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sip.id", ondelete="CASCADE"), index=True)
    from_on: Mapped[date] = mapped_column(Date)
    to_on: Mapped[date] = mapped_column(Date)                         # the last paused day
    document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))


class SipFollowUp(Base):
    """What a person did about one failed instalment or debit (B-465), added and never edited. `closes` is the person's
    decision that nothing more is to be done: it is not a recovery and is never counted as one."""

    __tablename__ = "sip_follow_up"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("account.id", ondelete="CASCADE"), index=True)
    failure_key: Mapped[str] = mapped_column(String(200), index=True)
    done: Mapped[str] = mapped_column(String(300))
    document: Mapped[str | None] = mapped_column(String(300), nullable=True)
    closes: Mapped[bool] = mapped_column(Boolean, default=False)
    recorded_by: Mapped[str] = mapped_column(String(200))
