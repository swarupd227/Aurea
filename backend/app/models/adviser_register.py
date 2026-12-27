"""New Zealand's adviser register (B-730): what a person recorded about each person who gives advice for the firm.

Added and never edited: a change (a new scope, an expiry, a nomination ended) is a new version for that person, and the
highest version stands.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

FINANCIAL_ADVISER, NOMINATED_REPRESENTATIVE = "financial_adviser", "nominated_representative"
KINDS = (FINANCIAL_ADVISER, NOMINATED_REPRESENTATIVE)


class AdviserRegistration(Base):
    __tablename__ = "adviser_registration"
    __table_args__ = (UniqueConstraint("user_id", "version", name="uq_adviser_registration_version"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app_user.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(28))
    title: Mapped[str] = mapped_column(String(120))                 # the title clients are shown
    # A financial adviser's own number on the Financial Service Providers Register, as recorded. None: not on file.
    fsp_number: Mapped[str | None] = mapped_column(String(24), nullable=True)
    # A nomination (reg 229M): the day it takes effect, its expiry date if any, the day it expired, and any interposed persons.
    effective_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    expired_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    interposed: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # The nature and scope the provider set (s 431R): asset classes the person may advise on, and the provider's own words.
    scope_classes: Mapped[list] = mapped_column(JSON, default=list)
    scope: Mapped[str | None] = mapped_column(Text, nullable=True)
    document: Mapped[str] = mapped_column(String(300))
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))
