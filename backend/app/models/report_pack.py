"""What a firm records about its quarterly client pack (B-512, `aurea_core/quarterly_pack.py`): which sections a new
draft carries, and the disclosure blocks compliance approved. Both are added and never edited: the latest version stands."""
from __future__ import annotations

import uuid

from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class ReportPackTemplate(Base):
    __tablename__ = "report_pack_template"
    __table_args__ = (UniqueConstraint("firm_id", "version"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    sections: Mapped[list] = mapped_column(JSON)          # section keys, in the order a draft carries them
    reason: Mapped[str] = mapped_column(String(500))
    recorded_by: Mapped[str] = mapped_column(String(200))


class ReportDisclosureBlock(Base):
    __tablename__ = "report_disclosure_block"
    __table_args__ = (UniqueConstraint("firm_id", "key", "version"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(40))
    version: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(120))
    words: Mapped[str] = mapped_column(Text)
    withdrawn: Mapped[bool] = mapped_column(Boolean, default=False)
    reason: Mapped[str] = mapped_column(String(500))
    recorded_by: Mapped[str] = mapped_column(String(200))
