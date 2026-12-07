"""Audits, inspections, their findings and a regulator's actions (B-561). Rules in `aurea_core/audit_findings.py`.

Every row is added and never edited: an audit or inspection and its dated steps, a finding and what happened to it, and a
regulator's observation, penalty or settlement. A finding's owner, due day and state are worked from its steps.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Boolean, Date, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class AuditEngagement(Base):
    __tablename__ = "audit_engagement"
    __table_args__ = (UniqueConstraint("firm_id", "reference", name="uq_audit_engagement_reference"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    reference: Mapped[str] = mapped_column(String(24))
    kind: Mapped[str] = mapped_column(String(24))
    by_whom: Mapped[str] = mapped_column(String(200))                       # the auditor or the inspecting body, as stated
    auditor_membership: Mapped[str | None] = mapped_column(String(120), nullable=True)    # as the document states it, never checked
    period_from: Mapped[date] = mapped_column(Date)
    period_to: Mapped[date] = mapped_column(Date)
    opened_on: Mapped[date] = mapped_column(Date)
    sample_frame: Mapped[list] = mapped_column(JSON, default=list)          # [{"area": ..., "note": ...}]
    document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))


class AuditEngagementStep(Base):
    __tablename__ = "audit_engagement_step"
    __table_args__ = (UniqueConstraint("engagement_id", "seq", name="uq_audit_engagement_step_seq"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    engagement_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("audit_engagement.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))                           # request | response | report | concluded
    happened_on: Mapped[date] = mapped_column(Date)
    due_on: Mapped[date | None] = mapped_column(Date, nullable=True)        # of a request, where its letter gives one
    answers_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)  # the request a response answers
    words: Mapped[str] = mapped_column(Text)
    document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))


class AuditFinding(Base):
    __tablename__ = "audit_finding"
    __table_args__ = (UniqueConstraint("firm_id", "reference", name="uq_audit_finding_reference"),
                      # A source's finding is carried in once. A finding with no source reference is not constrained.
                      UniqueConstraint("firm_id", "source_kind", "source_ref", name="uq_audit_finding_source"))

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    reference: Mapped[str] = mapped_column(String(24))
    engagement_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("audit_engagement.id", ondelete="SET NULL"), nullable=True, index=True)
    source_kind: Mapped[str] = mapped_column(String(24))
    source_ref: Mapped[str | None] = mapped_column(String(240), nullable=True)
    title: Mapped[str] = mapped_column(String(200))
    words: Mapped[str] = mapped_column(Text)
    adverse: Mapped[bool | None] = mapped_column(Boolean, nullable=True)    # as the report states it; null is not stated
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)                 # the first owner; a later step may change it
    owner_name: Mapped[str] = mapped_column(String(200))
    found_on: Mapped[date] = mapped_column(Date)
    due_on: Mapped[date] = mapped_column(Date)                              # the first due day; a later step may change it
    document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))


class AuditFindingStep(Base):
    __tablename__ = "audit_finding_step"
    __table_args__ = (UniqueConstraint("finding_id", "seq", name="uq_audit_finding_step_seq"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    finding_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("audit_finding.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))              # remediation | reassigned | due_changed | closed | reopened
    happened_on: Mapped[date] = mapped_column(Date)
    words: Mapped[str] = mapped_column(Text)
    document: Mapped[str | None] = mapped_column(String(300), nullable=True)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    owner_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    due_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    recorded_by_id: Mapped[uuid.UUID] = mapped_column()
    recorded_by: Mapped[str] = mapped_column(String(200))


class RegulatorAction(Base):
    __tablename__ = "regulator_action"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    engagement_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("audit_engagement.id", ondelete="SET NULL"), nullable=True)
    kind: Mapped[str] = mapped_column(String(20))
    authority: Mapped[str] = mapped_column(String(120))
    reference: Mapped[str] = mapped_column(String(160))                     # the order or letter's own number
    dated_on: Mapped[date] = mapped_column(Date)
    amount: Mapped[float | None] = mapped_column(Numeric(18, 2), nullable=True)   # a penalty or settlement, as the order states
    words: Mapped[str] = mapped_column(Text)
    document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
