"""New Zealand: the account a custodian opened for an onboarding case, as a person recorded it (B-751).

Added to and never edited: a correction is a new version, and the highest `version` for a case is the one that stands.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Date, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class CustodianAccountRecord(Base):
    """One account at a custodian, from the custodian's own confirmation: who holds it, the platform it is run on, the
    reference the custodian gave and the day it was opened."""

    __tablename__ = "custodian_account_record"
    __table_args__ = (UniqueConstraint("case_id", "version", name="uq_custodian_account_record_version"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("onboarding_case.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    custodian: Mapped[str] = mapped_column(String(120))
    # The platform the account is administered on, where the document names one. None: not on file.
    platform: Mapped[str | None] = mapped_column(String(120), nullable=True)
    account_reference: Mapped[str] = mapped_column(String(64))
    opened_on: Mapped[date] = mapped_column(Date)
    document: Mapped[str] = mapped_column(String(300))
    # On the DIMS track who the custodian is, is the mandate's own record (dims_custodian); this points at it.
    dims_custodian_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("dims_custodian.id", ondelete="SET NULL"), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(24))
