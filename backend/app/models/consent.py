"""A client's consent to a trade, on the record.

Under an Investment Adviser's licence a trade needs the client's specific and positive consent, on
every trade. An adviser's approval is not that consent, and every control elsewhere in the platform
is a staff control. So consent is its own record, bound to the exact orders it covers.

The request is data too (B-479, aurea_core/consent_requests.py): the last day an answer may be recorded and the chase days,
as a person stated them, and an event for each time the request was sent, chased or closed unanswered.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

# "expired": no answer was recorded by the last day a person stated. It is not an answer.
CONSENT_STATUSES = ("awaiting", "given", "declined", "expired")
# How the client said it. "simulated" exists for demonstration firms and is never real consent.
CONSENT_CHANNELS = ("email", "recorded_call", "signed_document", "simulated")
# The client's own answer, signed in (aurea_core/client_consent.py). Not one staff can record.
CLIENT_PORTAL = "client_portal"


class TradeConsent(Base):
    __tablename__ = "trade_consent"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    recommendation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("recommendation.id", ondelete="CASCADE"), unique=True, index=True
    )
    mandate_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("mandate.id", ondelete="SET NULL"), nullable=True, index=True
    )
    licence: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), default="awaiting", index=True)
    # What the consent covers: instrument, side and size. A changed order is a different trade.
    orders: Mapped[list] = mapped_column(JSON, default=list)
    order_digest: Mapped[str] = mapped_column(String(64))
    requested_by: Mapped[str] = mapped_column(String(254))
    channel: Mapped[str | None] = mapped_column(String(24), nullable=True)
    evidence_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)
    recorded_by: Mapped[str | None] = mapped_column(String(254), nullable=True)
    recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # B-479. Empty on every request before, which has no last day and no chase.
    expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)        # the last day an answer may be recorded
    chase_days: Mapped[list | None] = mapped_column(JSON, nullable=True)        # days after which the adviser gets a task
    wants_changes: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # a no that asks for something else


class ConsentRequestEvent(Base):
    """What happened to a consent request, added and never edited: it was sent (the words are the message's), a chase day
    passed and the adviser was given a task, or it closed unanswered after its last day and the adviser was given a task."""
    __tablename__ = "consent_request_event"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    consent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("trade_consent.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))                               # sent | chased | expired
    happened_on: Mapped[date] = mapped_column(Date)                             # on the firm's calendar
    message_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("message.id", ondelete="SET NULL"), nullable=True)
    channel: Mapped[str | None] = mapped_column(String(16), nullable=True)
    by_name: Mapped[str | None] = mapped_column(String(254), nullable=True)     # who sent it; empty for what the worker did
    chase_day: Mapped[int | None] = mapped_column(Integer, nullable=True)
    counted_from: Mapped[date | None] = mapped_column(Date, nullable=True)      # the day the chase days were counted from
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task.id", ondelete="SET NULL"), nullable=True)
