"""The capacity a mandate is in, as a person recorded it from the client's signed agreement (B-557).

Added and never edited: a correction or a change of capacity is a new row, and the latest for a mandate stands.
`mandate_type` and `accounts` are what the mandate looked like when it was recorded, so a later change can be seen.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class CapacityRecord(Base):
    __tablename__ = "capacity_record"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    mandate_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mandate.id", ondelete="CASCADE"), index=True)
    licence: Mapped[str] = mapped_column(String(40))            # a key of licences.LICENCES
    agreement_on: Mapped[date] = mapped_column(Date)
    source_document: Mapped[str] = mapped_column(String(300))
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    mandate_type: Mapped[str] = mapped_column(String(24))
    accounts: Mapped[list] = mapped_column(JSON, default=list)  # [{id, name, registration}] open at recording
    recorded_by: Mapped[str] = mapped_column(String(200))
