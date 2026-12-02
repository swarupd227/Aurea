"""What was checked before a client report went out, what was restated after it, and how it reached the client (B-513,
`aurea_core/report_release.py`). Every row is added and never edited."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


def _firm():
    return mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)


class _By:
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))


class ReportPriceAcceptance(_By, Base):
    """A person accepting the price flags under one draft, with their reason. It stands only for those exact flags."""

    __tablename__ = "report_price_acceptance"

    firm_id: Mapped[uuid.UUID] = _firm()
    report_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client_report.id", ondelete="CASCADE"), index=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    flags: Mapped[dict] = mapped_column(JSON, default=dict)
    reason: Mapped[str] = mapped_column(String(500))


class ReturnBand(_By, Base):
    """The band the firm records for a month's return, for one model portfolio or (empty) every strategy without its own."""

    __tablename__ = "return_band"

    firm_id: Mapped[uuid.UUID] = _firm()
    model_portfolio_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_portfolio.id", ondelete="CASCADE"),
                                                                 nullable=True)
    low: Mapped[float] = mapped_column(Numeric(9, 6))
    high: Mapped[float] = mapped_column(Numeric(9, 6))
    reason: Mapped[str] = mapped_column(String(500))


class ReturnOutlier(_By, Base):
    """What a person found about one month outside its band, with the figures as they read then."""

    __tablename__ = "return_outlier"

    firm_id: Mapped[uuid.UUID] = _firm()
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    mandate_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mandate.id", ondelete="CASCADE"))
    month_start: Mapped[date] = mapped_column(Date)
    month_end: Mapped[date] = mapped_column(Date)
    month_return: Mapped[float] = mapped_column(Numeric(12, 6))
    net_flow: Mapped[float] = mapped_column(Numeric(20, 2))
    disposition: Mapped[str] = mapped_column(String(32))
    note: Mapped[str] = mapped_column(String(500))


class ReportRestatement(_By, Base):
    """A released report that was wrong: its tier, its cause and the report as it was."""

    __tablename__ = "report_restatement"

    firm_id: Mapped[uuid.UUID] = _firm()
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    report_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client_report.id", ondelete="CASCADE"), unique=True)
    tier: Mapped[int] = mapped_column(Integer)
    cause: Mapped[str] = mapped_column(String(500))
    kept: Mapped[dict] = mapped_column(JSON, default=dict)     # title, period, sections and data as released


class ReportDelivery(_By, Base):
    """One thing known about how a report reached its client: a person's record of its evidence, or the client opening it."""

    __tablename__ = "report_delivery"

    firm_id: Mapped[uuid.UUID] = _firm()
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    report_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client_report.id", ondelete="CASCADE"), index=True)
    channel: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))
    happened_on: Mapped[date] = mapped_column(Date)
    recipient: Mapped[str] = mapped_column(String(200))
    evidence: Mapped[str] = mapped_column(String(500))
