"""What a person recorded about a mutual fund scheme from its documents (B-426, India L200-3). Added and never
edited; which row stands for each fact is `aurea_core/scheme_facts.py`. A NULL column is "this document was not
read for it", so an empty `exit_load` list (the document states no load) is not the same as NULL (not recorded).
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class SchemeFact(Base):
    """One document's facts about one scheme, in one plan."""

    __tablename__ = "scheme_fact"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"), index=True)
    as_of: Mapped[date] = mapped_column(Date)               # the document's date
    document: Mapped[str] = mapped_column(String(300))
    cap_segment: Mapped[str | None] = mapped_column(String(20), nullable=True)
    debt_kind: Mapped[str | None] = mapped_column(String(24), nullable=True)
    credit_profile: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)  # {"aaa": 0.7, ...}, fractions
    exit_load: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)       # [{"rate": 0.01, "within_days": 365}]
    inflow_status: Mapped[str | None] = mapped_column(String(12), nullable=True)
    inflow_note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    aum: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)                     # in rupees
    aum_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    manager_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    manager_since: Mapped[date | None] = mapped_column(Date, nullable=True)
    benchmark_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    option: Mapped[str | None] = mapped_column(String(8), nullable=True)                         # growth or idcw
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))
