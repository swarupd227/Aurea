"""The regulatory change register (B-560, India L200-7).

A circular or other change is added once, from the document. What is done about it (read, assessed, a procedure updated, a new
owner, a link to a rule or a law figure) is a later step, added and never edited. Where a change stands is worked out from its
steps and never set.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class RegulatoryChange(Base):
    __tablename__ = "regulatory_change"
    __table_args__ = (UniqueConstraint("firm_id", "reference", name="uq_regulatory_change_reference"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    reference: Mapped[str] = mapped_column(String(20))                       # REG-YYYY-NNNN, ours
    issuer: Mapped[str] = mapped_column(String(16))
    source_reference: Mapped[str] = mapped_column(String(120))               # the issuer's own number
    title: Mapped[str] = mapped_column(String(300))
    issued_on: Mapped[date] = mapped_column(Date)
    received_on: Mapped[date] = mapped_column(Date)                          # the day it reached the firm: an unread item ages from here
    effective_on: Mapped[date | None] = mapped_column(Date, nullable=True)   # only a day the document states
    source_document: Mapped[str] = mapped_column(String(300))
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    owner_name: Mapped[str] = mapped_column(String(200))
    rules: Mapped[list] = mapped_column(JSON, default=list)              # rulebook rule ids
    figures: Mapped[list] = mapped_column(JSON, default=list)            # law figure keys
    recorded_by: Mapped[str] = mapped_column(String(200))


class RegulatoryChangeStep(Base):
    __tablename__ = "regulatory_change_step"
    __table_args__ = (UniqueConstraint("change_id", "number", name="uq_regulatory_change_step_number"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    change_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("regulatory_change.id", ondelete="CASCADE"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    happened_on: Mapped[date] = mapped_column(Date)
    person: Mapped[str | None] = mapped_column(String(200), nullable=True)   # who read it, or the new owner
    impact: Mapped[str | None] = mapped_column(String(20), nullable=True)    # procedure_change | no_change | not_applicable
    due_on: Mapped[date | None] = mapped_column(Date, nullable=True)         # the firm's own day for the update, never assumed
    procedure: Mapped[str | None] = mapped_column(String(200), nullable=True)
    document: Mapped[str | None] = mapped_column(String(300), nullable=True)
    note: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    rules: Mapped[list | None] = mapped_column(JSON, nullable=True)
    figures: Mapped[list | None] = mapped_column(JSON, nullable=True)
    target_number: Mapped[int | None] = mapped_column(Integer, nullable=True)    # a withdrawal: the step it withdraws
    recorded_by: Mapped[str] = mapped_column(String(200))
