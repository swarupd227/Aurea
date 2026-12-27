"""Personal data records (B-609, B-610; L200-8 India section 6).

A notice is one version of the firm's own privacy notice, as compliance recorded it from the document: its purposes and the
kinds of data it names, in its own words. A request is what a person asked about their own data, as staff recorded it from
its evidence, and each step taken on it after. All are added and never edited; a row recorded in error is withdrawn with a
reason (models/withdrawal.py). Nothing here says a notice, a consent or an answer meets the Act.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.withdrawal import Withdrawable


class DataNotice(Withdrawable, Base):
    __tablename__ = "data_notice"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    version: Mapped[str] = mapped_column(String(60))
    effective_on: Mapped[date] = mapped_column(Date)
    purposes: Mapped[list] = mapped_column(JSON, default=list)            # [{"label": the notice's words, "processing": key or None}]
    data_categories: Mapped[list] = mapped_column(JSON, default=list)     # the notice's words
    document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
    simulated: Mapped[bool] = mapped_column(default=False)                # a demonstration firm's invented notice


class DataRequest(Withdrawable, Base):
    __tablename__ = "data_request"
    __table_args__ = (UniqueConstraint("firm_id", "reference", name="uq_data_request_reference"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    reference: Mapped[str] = mapped_column(String(16))
    household_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(16))              # access | correction | erasure | grievance | nomination
    made_by: Mapped[str] = mapped_column(String(200))
    capacity: Mapped[str] = mapped_column(String(24))          # self | nominee | guardian | representative
    channel: Mapped[str] = mapped_column(String(16))
    evidence: Mapped[str] = mapped_column(String(300))
    summary: Mapped[str] = mapped_column(String(500))
    nominee_name: Mapped[str | None] = mapped_column(String(200), nullable=True, default=None)
    received_on: Mapped[date] = mapped_column(Date)
    due_on: Mapped[date | None] = mapped_column(Date, nullable=True, default=None)        # only as a person recorded it
    due_basis: Mapped[str | None] = mapped_column(String(300), nullable=True, default=None)
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    simulated: Mapped[bool] = mapped_column(default=False)


class DataRequestStep(Withdrawable, Base):
    __tablename__ = "data_request_step"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    request_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("data_request.id", ondelete="CASCADE"), index=True)
    step: Mapped[str] = mapped_column(String(16))              # acknowledged | assigned | decided | fulfilled | withdrawn
    on: Mapped[date] = mapped_column(Date)
    outcome: Mapped[str | None] = mapped_column(String(16), nullable=True, default=None)   # decided: accepted | part | refused
    note: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)     # a decision's basis: its deciders read it
    evidence: Mapped[str] = mapped_column(String(300))
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True, default=None)
    # New Zealand (B-795): the day an extension runs to, and the Act's reason for an extension or a refusal.
    until: Mapped[date | None] = mapped_column(Date, nullable=True, default=None)
    ground: Mapped[str | None] = mapped_column(String(32), nullable=True, default=None)
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
