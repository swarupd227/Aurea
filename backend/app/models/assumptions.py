"""The firm's planning assumptions as one versioned record (B-174).

Each row is a whole version: every figure a projection runs on (returns and volatility by class, inflation by index,
retirement and plan-to ages, the success targets, the cash reserve, how old a planning input may be, the refresh line),
with the source of each figure the firm set. A version is added and never edited; the latest stands. Recording one
writes its figures through to `firm.settings`, which every engine already reads, and names the households whose
success moved by more than the refresh line.
"""
from __future__ import annotations

import uuid

from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class AssumptionSetVersion(Base):
    __tablename__ = "assumption_set_version"
    __table_args__ = (UniqueConstraint("firm_id", "vintage", name="uq_assumption_set_vintage"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    figures: Mapped[dict] = mapped_column(JSON, default=dict)     # figure key -> value, the whole set as it stood
    sources: Mapped[dict] = mapped_column(JSON, default=dict)     # figure key -> where the firm's figure came from
    changed: Mapped[list] = mapped_column(JSON, default=list)     # the figures this version changed
    reason: Mapped[str] = mapped_column(String(400))
    made_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    made_by_name: Mapped[str] = mapped_column(String(200))
    refresh: Mapped[dict] = mapped_column(JSON, default=dict)     # households whose success moved, and the tasks raised
    # The workings (aurea_core/cma_build_up.py, B-428). Components, the methodology note and the cross-checks stand as
    # they were at this version; a vintage is the name of this version alone. Empty on every version recorded before.
    vintage: Mapped[str | None] = mapped_column(String(24), nullable=True)
    vintage_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    methodology: Mapped[str | None] = mapped_column(Text, nullable=True)
    components: Mapped[dict | None] = mapped_column(JSON, default=dict, nullable=True)     # class -> component -> value, source, as_of
    cross_checks: Mapped[list | None] = mapped_column(JSON, default=list, nullable=True)   # shown beside the figures, never used
