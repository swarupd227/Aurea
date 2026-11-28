"""A taxpayer's realised-gain budget for one tax year (B-433), as a person recorded it from a document.

Added and never edited: the latest record for a taxpayer and year stands, and the earlier ones stay. India is taxed per
taxpayer, so the row is a person's or an entity's, never a household's.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Date, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class GainBudget(Base):
    __tablename__ = "gain_budget"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    # Exactly one of the two: the taxpayer.
    person_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), nullable=True, index=True)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("legal_entity.id", ondelete="CASCADE"), nullable=True, index=True)
    tax_year: Mapped[str] = mapped_column(String(8))    # "2026-27"
    amount: Mapped[float] = mapped_column(Numeric(20, 2))
    document: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_on: Mapped[date] = mapped_column(Date)
    # The order of the records for one taxpayer and year, which a timestamp alone does not settle.
    seq: Mapped[int] = mapped_column(Integer, default=1)
