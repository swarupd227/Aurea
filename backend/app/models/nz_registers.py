"""New Zealand registers that have no table of their own elsewhere (B-737).

An outsourcing arrangement is what compliance recorded from the agreement: who does what for the firm. A row is added and
never edited; the latest for a provider stands and the earlier ones stay on file. Nothing here says an arrangement meets a
licence condition.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Boolean, Date, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class OutsourcingArrangement(Base):
    __tablename__ = "outsourcing_arrangement"
    __table_args__ = (UniqueConstraint("firm_id", "provider_key", "version", name="uq_outsourcing_arrangement_version"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(200))                           # as the agreement names it
    provider_key: Mapped[str] = mapped_column(String(80), index=True)            # the name folded, so versions line up
    version: Mapped[int] = mapped_column(Integer)                                # 1, 2, 3 for this provider; the highest stands
    is_platform: Mapped[bool] = mapped_column(Boolean, default=False)            # this platform itself
    services: Mapped[str] = mapped_column(String(500))                           # what it does for the firm, in the agreement's words
    holds_client_information: Mapped[bool] = mapped_column(Boolean)              # as the agreement states
    document: Mapped[str] = mapped_column(String(300))                           # the agreement and where it is filed
    agreed_on: Mapped[date] = mapped_column(Date)
    next_review_on: Mapped[date | None] = mapped_column(Date, nullable=True)     # only a day the firm's document states
    ended_on: Mapped[date | None] = mapped_column(Date, nullable=True)           # the arrangement ended; the row stays
    reason: Mapped[str] = mapped_column(String(500))
    recorded_by: Mapped[str] = mapped_column(String(200))
