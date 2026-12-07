"""Surveillance cases and scenario values (B-568, India L200-7 section 6).

A case's outcome (was it substantiated) and the quality check on it are entries added to a monitoring alert or a conduct
flag, never edited; where a case stands is worked out from them. A scenario's values change by a proposal and a second
person's decision, each a row of its own. Nothing here is read by a client or an adviser.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Boolean, Date, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class CaseEntry(Base):
    __tablename__ = "surveillance_case_entry"
    __table_args__ = (UniqueConstraint("firm_id", "subject_kind", "subject_ref", "number", name="uq_case_entry_number"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    subject_kind: Mapped[str] = mapped_column(String(8))                    # alert | flag
    subject_ref: Mapped[str] = mapped_column(String(120), index=True)       # the alert's key, or the flag's id
    number: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(8))                            # outcome | qa
    result: Mapped[str] = mapped_column(String(20))                         # substantiated | not_substantiated; upheld | overturned
    reason: Mapped[str] = mapped_column(String(500))
    scenario: Mapped[str] = mapped_column(String(64))                       # the alert's scenario, or the flag's kind or category
    household_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), nullable=True)
    decision_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)    # the alert decision an outcome speaks of
    sampled: Mapped[bool] = mapped_column(Boolean, default=False)           # drawn for a quality check when recorded
    sample_one_in: Mapped[int | None] = mapped_column(Integer, nullable=True)
    recorded_on: Mapped[date] = mapped_column(Date)
    recorded_by: Mapped[str] = mapped_column(String(200))


class ScenarioChange(Base):
    __tablename__ = "surveillance_scenario_change"
    __table_args__ = (UniqueConstraint("firm_id", "scenario", "number", name="uq_scenario_change_number"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    scenario: Mapped[str] = mapped_column(String(64))
    number: Mapped[int] = mapped_column(Integer)                            # the version this would be
    values: Mapped[dict] = mapped_column(JSON, default=dict)                # every value of the scenario, not only what moved
    reason: Mapped[str] = mapped_column(String(500))
    preview: Mapped[dict] = mapped_column(JSON, default=dict)               # the counts as they stood when proposed
    proposed_on: Mapped[date] = mapped_column(Date)
    proposed_by: Mapped[str] = mapped_column(String(200))


class ScenarioDecision(Base):
    __tablename__ = "surveillance_scenario_decision"
    __table_args__ = (UniqueConstraint("change_id", name="uq_scenario_decision_change"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    change_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("surveillance_scenario_change.id", ondelete="CASCADE"))
    decision: Mapped[str] = mapped_column(String(12))                       # approved | rejected
    reason: Mapped[str] = mapped_column(String(500))
    carried: Mapped[list] = mapped_column(JSON, default=list)               # open alerts the new values would no longer raise
    decided_on: Mapped[date] = mapped_column(Date)
    decided_by: Mapped[str] = mapped_column(String(200))
