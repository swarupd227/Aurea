"""A household's allocation policy against its total financial assets, and a portfolio per goal plus a liquidity base
(B-430, India L200-3 sections 3 and 10).

Both tables are added to and never edited. A changed policy is a new `household_policy` row with the next version and its
own portfolios; the ones before it stay as they were recorded. `aurea_core/household_policy.py` reads them.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class HouseholdPolicy(Base):
    """One version of the allocation a client accepted for the household, from a named document."""

    __tablename__ = "household_policy"
    __table_args__ = (UniqueConstraint("household_id", "version", name="uq_household_policy_version"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    accepted_on: Mapped[date] = mapped_column(Date)
    document: Mapped[str] = mapped_column(String(300))
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # {class: share} against the household's financial assets, adding to 1. International equity is a line of its own
    # and counts as equity.
    targets: Mapped[dict] = mapped_column(JSON, default=dict)
    # The single band either side of each target, where the document states one. A fraction.
    drift_band: Mapped[float | None] = mapped_column(Numeric(6, 5), nullable=True)
    # [{"person_id", "person", "equity"}]: the equity each member said they would prefer, as the document states it.
    preferred: Mapped[list] = mapped_column(JSON, default=list)
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))


class GoalPortfolio(Base):
    """One goal's portfolio in a policy version, or the household's liquidity base."""

    __tablename__ = "goal_portfolio"
    __table_args__ = (UniqueConstraint("policy_id", "position", name="uq_goal_portfolio_position"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    policy_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household_policy.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))               # goal | liquidity
    goal_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("goal.id", ondelete="SET NULL"), nullable=True)
    name: Mapped[str] = mapped_column(String(200))              # the goal's name as it was recorded
    targets: Mapped[dict] = mapped_column(JSON, default=dict)
    # [{"from": "YYYY-MM-DD", "targets": {...}}] as the document states it, oldest first.
    glide: Mapped[list] = mapped_column(JSON, default=list)
    # [{"key": "account:<id>" | "line:<holding key>" | "item:<id>", "share": fraction, "label"}]. Assigning moves nothing.
    assigned: Mapped[list] = mapped_column(JSON, default=list)
    # The liquidity base's amount, where the document states one.
    amount: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
