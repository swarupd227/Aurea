"""The advertisement library (B-565, India L200-7): what happens to a piece after compliance decides it.

All three tables are added to and never edited. Whether an approval still stands, where a piece reads against it and which
disclosure block is current are worked out from the rows, never set.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Boolean, Date, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class AdLibraryEvent(Base):
    """One thing compliance recorded: the firm's period an approval stands ('period'), or, against one approval, a day it stands to
    ('review_by'), an outside body's approval reference ('external_ref') or its withdrawal ('withdrawn')."""

    __tablename__ = "ad_library_event"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    approval_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ad_decision.id", ondelete="CASCADE"), nullable=True)
    days: Mapped[int | None] = mapped_column(Integer, nullable=True)           # 'period'; none means no period is set
    expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)       # 'review_by'
    reference: Mapped[str | None] = mapped_column(String(120), nullable=True)  # 'external_ref'
    issued_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    on_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))


class AdPlacement(Base):
    """What a person saw at one place on one day: the piece is live there (with the words as they read, if copied) or has been taken
    down. The latest row for a place stands. Nothing is crawled."""

    __tablename__ = "ad_placement"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    channel: Mapped[str] = mapped_column(String(20))
    place: Mapped[str] = mapped_column(String(200))
    approval_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ad_decision.id", ondelete="SET NULL"), nullable=True)
    live: Mapped[bool] = mapped_column(Boolean, default=True)
    seen_on: Mapped[date] = mapped_column(Date)
    seen_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    text_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    evidence: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))


class AdDisclosureBlock(Base):
    """One version of a block of words the firm's marketing carries, from the document compliance approved it in. A change is the
    next version under the same name."""

    __tablename__ = "ad_disclosure_block"
    __table_args__ = (UniqueConstraint("firm_id", "name_key", "version", name="uq_ad_disclosure_block_version"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    name_key: Mapped[str] = mapped_column(String(80))
    version: Mapped[int] = mapped_column(Integer)
    body: Mapped[str] = mapped_column(Text)
    retired: Mapped[bool] = mapped_column(Boolean, default=False)
    source_document: Mapped[str] = mapped_column(String(300))
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))
