"""Commitments to private funds and what has happened on them (B-590).

A commitment is recorded from its subscription document: the fund, the amount committed, its currency and who holds it.
Calls, distributions, a NAV and the manager's expected calls are recorded from their notices and statements as events on
it, each with its document. Both are added and never edited: a wrong figure is a new event, and a commitment that has
ended says so with its reason. The absence of a commitment means nothing is on file with the firm, not that the client
has none.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

EVENT_KINDS = ("call", "call_funded", "distribution", "nav", "expected_calls")


class PrivateCommitment(Base):
    __tablename__ = "private_commitment"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    person_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"), nullable=True)
    fund: Mapped[str] = mapped_column(String(200))
    manager: Mapped[str | None] = mapped_column(String(200), nullable=True)
    vintage: Mapped[int | None] = mapped_column(nullable=True)
    committed: Mapped[float] = mapped_column(Numeric(20, 2))
    currency: Mapped[str] = mapped_column(String(3))
    signed_on: Mapped[date] = mapped_column(Date)
    investment_period_ends: Mapped[date | None] = mapped_column(Date, nullable=True)
    source_document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
    ended_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    ended_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)


class PrivateFundEvent(Base):
    __tablename__ = "private_fund_event"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    commitment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("private_commitment.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    on: Mapped[date] = mapped_column(Date)                         # the notice's or statement's date
    amount: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    due_on: Mapped[date | None] = mapped_column(Date, nullable=True)   # a call's due date
    detail: Mapped[dict] = mapped_column(JSON, default=dict)        # call_funded: {"call_id"}; expected_calls: {"by_year": {"2027": n}}
    source_document: Mapped[str] = mapped_column(String(300))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))
