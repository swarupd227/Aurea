"""The weekly review of the break queue and the reconciliation certificate (B-472, `aurea_core/recon_queue.py`).

Both are a person's records, added and never edited. A certificate keeps the figures, the statements, the gaps and the breaks as
they stood when it was issued; what happens to a break afterwards changes no certificate. Who owns a break and the day it is
expected to clear are on the break itself (`models/reconciliation.ReconBreak`).
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class ReconReview(Base):
    """A person's review of the aged breaks, with the queue as it stood when they recorded it."""

    __tablename__ = "recon_review"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    held_on: Mapped[date] = mapped_column(Date, index=True)
    note: Mapped[str] = mapped_column(String(1000))
    content: Mapped[dict] = mapped_column(JSON, default=dict)
    recorded_by: Mapped[str] = mapped_column(String(200))


class ReconCertificate(Base):
    """What was compared for one source over one period, as a person certified it."""

    __tablename__ = "recon_certificate"
    __table_args__ = (UniqueConstraint("firm_id", "reference", name="uq_recon_certificate_reference"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    reference: Mapped[str] = mapped_column(String(16))              # RC-YYYY-NNNN
    source_key: Mapped[str] = mapped_column(String(150), index=True)
    source_label: Mapped[str] = mapped_column(String(180))
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date, index=True)
    coverage: Mapped[str] = mapped_column(String(8))                # full | partial
    compared: Mapped[int] = mapped_column(Integer, default=0)
    matched: Mapped[int] = mapped_column(Integer, default=0)
    content: Mapped[dict] = mapped_column(JSON, default=dict)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    issued_on: Mapped[date] = mapped_column(Date)
    issued_by: Mapped[str] = mapped_column(String(200))
