"""New Zealand DIMS: the investment authority, the custodian, limit breaks and the reports on them (B-727 to B-729).

Every table is added to and never edited, except a limit break, which the monitor keeps as it stands (last seen, cleared)
and a person closes by recording what was done. The highest `version` for a mandate is the one in force.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Boolean, Date, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class InvestmentAuthority(Base):
    """The written investment authority a client granted (FMC Act 2013 s 437), as a person read it off the document."""

    __tablename__ = "investment_authority"
    __table_args__ = (UniqueConstraint("mandate_id", "version", name="uq_investment_authority_version"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    mandate_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mandate.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    granted_on: Mapped[date] = mapped_column(Date)
    document: Mapped[str] = mapped_column(String(300))
    # The asset types the authority allows, as asset classes. Empty: the document names no limit on type.
    investment_types: Mapped[list] = mapped_column(JSON, default=list)
    # asset class -> {"min": share or None, "max": share or None}. Empty: the document sets no proportion.
    limits: Mapped[dict] = mapped_column(JSON, default=dict)
    # What s 437(3) makes the document say, recorded as it says it.
    states_no_limits: Mapped[bool] = mapped_column(Boolean, default=False)
    changeable_without_consent: Mapped[bool] = mapped_column(Boolean, default=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(24))


class DimsCustodian(Base):
    """Who holds a DIMS mandate's money and property (s 445), from the custody agreement or the client agreement."""

    __tablename__ = "dims_custodian"
    __table_args__ = (UniqueConstraint("mandate_id", "version", name="uq_dims_custodian_version"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    mandate_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mandate.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(200))
    appointed_on: Mapped[date] = mapped_column(Date)
    document: Mapped[str] = mapped_column(String(300))
    body_corporate: Mapped[bool] = mapped_column(Boolean)
    is_licensee: Mapped[bool] = mapped_column(Boolean)
    associated: Mapped[bool] = mapped_column(Boolean, default=False)
    # Where the licence's condition permitting an associated custodian is filed. None: not on file.
    condition_document: Mapped[str | None] = mapped_column(String(300), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))


class DimsLimitBreak(Base):
    """One limit of an investment authority that the book was found outside, from the day it was first seen."""

    __tablename__ = "dims_limit_break"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    mandate_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mandate.id", ondelete="CASCADE"), index=True)
    authority_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("investment_authority.id", ondelete="CASCADE"))
    term: Mapped[str] = mapped_column(String(48))            # type:<class> | proportion:<class>
    first_seen_on: Mapped[date] = mapped_column(Date)       # the firm's day: when the firm became aware
    last_seen_on: Mapped[date] = mapped_column(Date)
    cleared_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    weight: Mapped[float] = mapped_column(Numeric(7, 4))    # as last seen
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    price_source: Mapped[str | None] = mapped_column(String(12), nullable=True)
    # A person's record that it was reported to the FMA, from the filing.
    reported_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    report_reference: Mapped[str | None] = mapped_column(String(200), nullable=True)
    reported_by: Mapped[str | None] = mapped_column(String(200), nullable=True)


class DimsLimitReport(Base):
    """A person's record that a quarter's limit break report was filed with the FMA (reg 231), with its reference."""

    __tablename__ = "dims_limit_report"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    quarter_end: Mapped[date] = mapped_column(Date)
    filed_on: Mapped[date] = mapped_column(Date)
    reference: Mapped[str] = mapped_column(String(200))
    breaks_reported: Mapped[int] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))
