"""The transition glidepath a person adopted (B-436).

Both tables are added to and never edited. A new adoption is a new `transition_plan` row with the household's next
version; the one before it stays as it was recorded, with an event saying it was superseded. `plan` holds the figures
as they stood on the day, so a later price, statement or budget changes nothing in it. Nothing here is an order, an
approval or the client's consent.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class TransitionPlan(Base):
    __tablename__ = "transition_plan"
    __table_args__ = (UniqueConstraint("household_id", "version", name="uq_transition_plan_version"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    adopted_on: Mapped[date] = mapped_column(Date)
    adopted_by: Mapped[str] = mapped_column(String(200))
    document: Mapped[str] = mapped_column(String(300))
    reason: Mapped[str] = mapped_column(String(500))
    inputs: Mapped[dict] = mapped_column(JSON, default=dict)      # what was drafted from: exits, loads not waited for, years
    plan: Mapped[dict] = mapped_column(JSON, default=dict)        # the figures and rows, frozen
    fingerprint: Mapped[str] = mapped_column(String(40))


class TransitionEvent(Base):
    __tablename__ = "transition_event"
    __table_args__ = (UniqueConstraint("plan_id", "seq", name="uq_transition_event_seq"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("transition_plan.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))                 # adopted | superseded
    happened_on: Mapped[date] = mapped_column(Date)
    by_name: Mapped[str] = mapped_column(String(200))
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
