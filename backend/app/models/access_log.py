"""Who opened which household (B-604, L200-8 India section 6).

One row when a member of staff reads a household's record through an instrumented route or a conversation tool. Added and
never edited. It holds ids and fixed words only: who, their role, which household, and the route's own pattern or the tool's
key. Nothing a person typed, no name, no figure. Failed sign-ins are on the audit log (`models/identity.AuditEvent`) and
refusals are entitlement events (`models/ai_governance.EntitlementViolation`); `aurea_core/access_log.py` reads the three.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class HouseholdAccess(Base):
    __tablename__ = "household_access"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    # No foreign key on the person or the household: the row outlives both.
    actor_user_id: Mapped[uuid.UUID] = mapped_column(Uuid, index=True)
    actor_role: Mapped[str] = mapped_column(String(32))
    household_id: Mapped[uuid.UUID] = mapped_column(Uuid, index=True)
    surface: Mapped[str] = mapped_column(String(8))          # route | tool
    what: Mapped[str] = mapped_column(String(160))           # the route's pattern ("GET /api/...{household_id}") or the tool's key


class ListAccess(Base):
    """A member of staff read a list across households (the client list, a search, the cockpit: B-635). One row per person
    and route or tool in ten minutes, and no household on it: which households a list showed is not recorded."""

    __tablename__ = "list_access"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(Uuid, index=True)
    actor_role: Mapped[str] = mapped_column(String(32))
    surface: Mapped[str] = mapped_column(String(8))          # route | tool
    what: Mapped[str] = mapped_column(String(160))           # the route's pattern or the tool's key, one of access_log.LIST_READS
