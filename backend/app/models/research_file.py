"""The research file and its watch (B-446, India L200-3): a segment's active-or-passive choice with its evidence, a
scheme's one-page thesis with the triggers research watches it by, each trigger that fired, and what was decided about it.

Choices, theses and dispositions are added and never edited. A watch item is an observation the scheme watch keeps up to
date (when it was last seen, when the facts stopped showing it); which row stands, and what an item's state is, are
`aurea_core/research_file.py`.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Boolean, Date, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class SegmentChoice(Base):
    """Active or passive for one segment, as research recorded it with its evidence."""

    __tablename__ = "segment_choice"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    segment: Mapped[str] = mapped_column(String(24))
    choice: Mapped[str] = mapped_column(String(8))
    reason: Mapped[str] = mapped_column(String(600))
    evidence: Mapped[list] = mapped_column(JSON)            # [{"source", "as_of", "finding"}], never empty
    recorded_on: Mapped[date] = mapped_column(Date)
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))
    seq: Mapped[int] = mapped_column(Integer, default=1)    # per segment: the highest stands


class ResearchThesis(Base):
    """One version of a scheme's thesis."""

    __tablename__ = "research_thesis"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    segment: Mapped[str] = mapped_column(String(24))
    role: Mapped[str] = mapped_column(String(12))           # core or satellite
    choice: Mapped[str] = mapped_column(String(8))          # active or passive
    why: Mapped[str] = mapped_column(String(600))
    would_end: Mapped[str] = mapped_column(String(600))
    risks: Mapped[str | None] = mapped_column(String(600), nullable=True)
    evidence: Mapped[list] = mapped_column(JSON, default=list)      # its own; empty where it rests on the segment's
    segment_choice_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("segment_choice.id", ondelete="SET NULL"), nullable=True)
    triggers: Mapped[list] = mapped_column(JSON)            # [{"kind", "years"?, "threshold"?}]
    clock_days: Mapped[int] = mapped_column(Integer)        # days research gives itself to disposition a trigger
    review_due: Mapped[date] = mapped_column(Date)
    baseline: Mapped[dict] = mapped_column(JSON, default=dict)      # the recorded facts as they stood when written
    document: Mapped[str | None] = mapped_column(String(300), nullable=True)
    written_on: Mapped[date] = mapped_column(Date)
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))


class WatchItem(Base):
    """A trigger that fired on recorded facts, with the day it was raised and the day it is to be decided by."""

    __tablename__ = "watch_item"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instrument.id", ondelete="CASCADE"), index=True)
    thesis_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("research_thesis.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(24))
    signature: Mapped[str] = mapped_column(String(300))     # what makes this finding distinct from another of its kind
    finding: Mapped[str] = mapped_column(String(500))
    facts: Mapped[dict] = mapped_column(JSON, default=dict)
    raised_on: Mapped[date] = mapped_column(Date)
    due_on: Mapped[date] = mapped_column(Date)
    last_seen: Mapped[date] = mapped_column(Date)
    cleared_on: Mapped[date | None] = mapped_column(Date, nullable=True)   # the day the facts stopped showing it


class WatchDisposition(Base):
    """What a person decided about a watch item, with the reason. "withdrawn" reopens it."""

    __tablename__ = "watch_disposition"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("watch_item.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer, default=1)    # per item: the highest stands
    decision: Mapped[str] = mapped_column(String(12))       # keep, watch, exit or withdrawn
    reason: Mapped[str] = mapped_column(String(1000))
    document: Mapped[str | None] = mapped_column(String(300), nullable=True)
    decided_on: Mapped[date] = mapped_column(Date)
    decided_by: Mapped[str] = mapped_column(String(200))
    decided_by_role: Mapped[str] = mapped_column(String(32))
    recommendation_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("recommendation.id", ondelete="SET NULL"), nullable=True)
    # The shelf decision this one left standing (watch or exit), and whether this disposition is what recorded it.
    shelf_decision_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("product_decision.id", ondelete="SET NULL"), nullable=True)
    moved_shelf: Mapped[bool] = mapped_column(Boolean, default=False)
    task_ids: Mapped[list] = mapped_column(JSON, default=list)
