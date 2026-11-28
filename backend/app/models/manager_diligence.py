"""PMS and AIF manager diligence (B-447, India L200-3 sections 4 and 8): what a person read off a manager's own documents
about one investment approach or fund, the returns it states, and who verified them.

All three tables are added to and never edited. `manager_diligence` holds the terms one document states (only those it
states); a later document stands over an earlier one term by term. `manager_returns` holds the returns, and the spread
across client accounts, that one document states. A verification, or its withdrawal, is a new row.
`aurea_core/manager_diligence.py` reads them.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class ManagerDiligence(Base):
    """The terms one document states for one PMS investment approach or AIF scheme."""

    __tablename__ = "manager_diligence"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(8))                       # pms | aif
    manager: Mapped[str] = mapped_column(String(160))
    product: Mapped[str] = mapped_column(String(200))                  # the investment approach, or the fund's scheme
    category: Mapped[str | None] = mapped_column(String(8), nullable=True)      # aif_1 | aif_2 | aif_3, as the memorandum states
    instrument_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("instrument.id", ondelete="SET NULL"), nullable=True)
    # {term: value} for each term this document states. A term it does not state is absent.
    terms: Mapped[dict] = mapped_column(JSON, default=dict)
    document: Mapped[str] = mapped_column(String(300))
    as_of: Mapped[date] = mapped_column(Date)                          # the document's own date
    seq: Mapped[int] = mapped_column(Integer, default=1)               # per firm: the order of recording
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))


class ManagerReturns(Base):
    """The returns, and the spread across client accounts, that one document states for one approach or fund."""

    __tablename__ = "manager_returns"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(8))
    manager: Mapped[str] = mapped_column(String(160))
    product: Mapped[str] = mapped_column(String(200))
    basis: Mapped[str | None] = mapped_column(String(12), nullable=True)        # twrr | model | aggregate | irr | other
    fee_basis: Mapped[str | None] = mapped_column(String(8), nullable=True)     # net | gross, where the document says
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)        # what the figures run to
    # [{"period": "1y", "return_pct": 12.3, "benchmark_pct": 11.0 or null}] as stated. Empty on a dispersion-only record.
    periods: Mapped[list] = mapped_column(JSON, default=list)
    benchmark: Mapped[str | None] = mapped_column(String(160), nullable=True)
    # [{"period", "accounts", "highest_pct", "lowest_pct", "median_pct"}] as stated; empty where none was given.
    dispersion: Mapped[list] = mapped_column(JSON, default=list)
    dispersion_asked_on: Mapped[date | None] = mapped_column(Date, nullable=True)   # asked for, and not given
    document: Mapped[str] = mapped_column(String(300))
    document_date: Mapped[date] = mapped_column(Date)
    seq: Mapped[int] = mapped_column(Integer, default=1)
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))
    recorded_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)


class ReturnsVerification(Base):
    """A second person's check of one record of returns against the source they name, or its withdrawal."""

    __tablename__ = "manager_returns_verification"
    __table_args__ = (UniqueConstraint("returns_id", "seq", name="uq_manager_returns_verification_seq"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    returns_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("manager_returns.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer, default=1)               # per record of returns: the highest stands
    state: Mapped[str] = mapped_column(String(12))                     # verified | withdrawn
    checked_against: Mapped[str] = mapped_column(String(200))          # the published or independent source
    checked_on: Mapped[date] = mapped_column(Date)
    document: Mapped[str] = mapped_column(String(300))                 # where the check is filed
    note: Mapped[str | None] = mapped_column(String(600), nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))
