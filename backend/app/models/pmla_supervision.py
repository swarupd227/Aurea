"""AML supervision records (B-573): who was trained, escalation rehearsals and the planned independent test. Rules in
`aurea_core/pmla_supervision.py`. Every row is added and never edited.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Boolean, Date, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class ComplianceTraining(Base):
    __tablename__ = "compliance_training"
    __table_args__ = (UniqueConstraint("firm_id", "person_id", "subject", "held_on", "covered", name="uq_compliance_training_once"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    person_id: Mapped[uuid.UUID] = mapped_column(index=True)
    person_name: Mapped[str] = mapped_column(String(200))
    person_role: Mapped[str] = mapped_column(String(40))                 # the role held on the day it was recorded
    subject: Mapped[str] = mapped_column(String(16))                     # aml | compliance
    covered: Mapped[str] = mapped_column(String(500))                    # the typologies or topics, as the record states
    held_on: Mapped[date] = mapped_column(Date)
    delivered_by: Mapped[str] = mapped_column(String(200))
    next_due_on: Mapped[date | None] = mapped_column(Date, nullable=True)    # the firm's own day, where it states one
    document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))


class EscalationRehearsal(Base):
    __tablename__ = "escalation_rehearsal"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    held_on: Mapped[date] = mapped_column(Date)
    scenario: Mapped[str] = mapped_column(String(500))
    result: Mapped[str] = mapped_column(String(12))                      # passed | gaps | failed
    findings: Mapped[str | None] = mapped_column(Text, nullable=True)
    participants: Mapped[list] = mapped_column(JSON, default=list)       # names of the staff who took part
    principal_officer: Mapped[str] = mapped_column(String(200))          # the Principal Officer recorded on the day
    officer_took_part: Mapped[bool] = mapped_column(Boolean)
    clock_rehearsed: Mapped[bool] = mapped_column(Boolean)
    next_planned_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))


class AmlTestPlan(Base):
    __tablename__ = "aml_test_plan"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    planned_on: Mapped[date] = mapped_column(Date)                       # the day the firm states the next test is to open by
    recorded_on: Mapped[date] = mapped_column(Date)
    document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
