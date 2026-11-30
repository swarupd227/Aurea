"""What a person recorded about an instrument used as a benchmark (B-503): whether its closes are a price alone or a
total return, from the document that says so. Added and never edited; the latest stands."""
from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class BenchmarkBasis(Base):
    __tablename__ = "benchmark_basis"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"), index=True)
    basis: Mapped[str] = mapped_column(String(16))               # price_only | total_return
    document: Mapped[str] = mapped_column(String(300))
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))
