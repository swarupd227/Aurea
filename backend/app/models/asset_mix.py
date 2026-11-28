"""What a person recorded about which asset class a holding is (B-427, India L200-3). Added and never edited; which row
stands is `aurea_core/asset_mix.py`. A row is either for an instrument (every holding of it) or for one holding held
elsewhere (`holding_key`, which a later statement of the same holding keeps).
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class AssetClassRecord(Base):
    """One document's word on the class, or the split, of an instrument or of one holding held elsewhere."""

    __tablename__ = "asset_class_record"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"), nullable=True, index=True)
    household_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), nullable=True, index=True)
    holding_key: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)  # consolidation.holding_key
    as_of: Mapped[date] = mapped_column(Date)               # the document's date
    document: Mapped[str] = mapped_column(String(300))
    # [{"class": "equity", "sub": "large" | null, "share": 0.65}]: shares are fractions and may add to less than 1.
    parts: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    credit_profile: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)  # of its debt, fractions
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))
