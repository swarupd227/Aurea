"""A household's written illiquidity budget, and a fund's tax statement as a person recorded it (B-447, India L200-3
sections 4 and 8).

Both tables are added to and never edited: a changed budget is the next version, and a revised statement stands over the
earlier one for its year. `aurea_core/illiquidity.py` reads them against the AIF commitments on file.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class LiquidityBudget(Base):
    """The most a household accepted committing to money it cannot draw at will, from a named document."""

    __tablename__ = "liquidity_budget"
    __table_args__ = (UniqueConstraint("household_id", "version", name="uq_liquidity_budget_version"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    # Exactly one of the two, as the document states it.
    amount: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)      # INR
    share: Mapped[float | None] = mapped_column(Numeric(6, 5), nullable=True)        # of financial assets, a fraction
    accepted_on: Mapped[date] = mapped_column(Date)
    document: Mapped[str] = mapped_column(String(300))
    note: Mapped[str | None] = mapped_column(String(600), nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))


class FundTaxStatement(Base):
    """What a fund's tax statement to one investor states for one tax year. Nothing is worked out from it."""

    __tablename__ = "fund_tax_statement"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    commitment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("aif_commitment.id", ondelete="CASCADE"), index=True)
    tax_year: Mapped[str] = mapped_column(String(7))                                 # "2025-26"
    statement: Mapped[str] = mapped_column(String(160))                              # its name, as headed
    issued_on: Mapped[date] = mapped_column(Date)
    # Rupees as stated for this investor. None where the statement does not state it; 0 is what it states.
    tax_paid_by_fund: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    tax_deducted: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    income: Mapped[list] = mapped_column(JSON, default=list)                         # [{"head", "amount"}], a loss negative
    document: Mapped[str] = mapped_column(String(300))
    note: Mapped[str | None] = mapped_column(String(600), nullable=True)
    seq: Mapped[int] = mapped_column(Integer, default=1)                             # per commitment and year
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))
