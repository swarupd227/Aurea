"""A frozen audit binder (B-562). Rules in `aurea_core/audit_binder.py`.

One row is the binder exactly as it read on the day it was frozen. Added and never edited. What only compliance may read is
kept apart from what a branch leader reads too, each with its own fingerprint.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class AuditBinderSnapshot(Base):
    __tablename__ = "audit_binder_snapshot"
    __table_args__ = (UniqueConstraint("firm_id", "reference", name="uq_audit_binder_snapshot_reference"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    reference: Mapped[str] = mapped_column(String(24))
    audit_reference: Mapped[str | None] = mapped_column(String(24), nullable=True)     # the audit it was assembled for
    period_from: Mapped[date] = mapped_column(Date)
    period_to: Mapped[date] = mapped_column(Date)
    frozen_on: Mapped[date] = mapped_column(Date)
    content: Mapped[dict] = mapped_column(JSON)                  # {"sections": [...], "not_assembled": [...]}
    restricted: Mapped[list] = mapped_column(JSON, default=list)  # sections compliance alone reads
    content_hash: Mapped[str] = mapped_column(String(64))
    restricted_hash: Mapped[str] = mapped_column(String(64))
    recorded_by: Mapped[str] = mapped_column(String(200))
