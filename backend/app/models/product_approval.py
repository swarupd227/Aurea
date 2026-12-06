"""One part of a product's approval memo (B-536, L200-6 R39): added and never edited, the latest per part stands."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Date, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class ProductApprovalPart(Base):
    """What a person read from a document about one part of a product's memo, and who said so."""

    __tablename__ = "product_approval_part"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"), index=True)
    part: Mapped[str] = mapped_column(String(24))
    summary: Mapped[str] = mapped_column(Text)
    document: Mapped[str] = mapped_column(String(300))
    counterparty: Mapped[str | None] = mapped_column(String(200), nullable=True)   # the AMC, insurer or manager, for the counterparty review
    recorded_on: Mapped[date] = mapped_column(Date)
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))
