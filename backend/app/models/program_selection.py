"""The program-selection file (B-440): which of the five India program rungs a household takes, and what was rejected.

Both tables are added to and never edited. A changed selection is a new `program_selection` row with the next version,
and the one before it stays as it was recorded.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Boolean, Date, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

# The program ladder (L200-3 India section 4). AIF Categories I and II share one rung and one minimum.
PROGRAM_KEYS = ("mf_model", "ria_direct", "sif", "pms", "aif_1_2", "aif_3")
# Strongest first: where a program has more than one option on file, the program stands at the strongest of them.
OPTION_STATUSES = ("chosen", "shortlisted", "deferred", "declined")


class ProgramSelection(Base):
    """One recorded selection for a household: the day, the document, and the assets and ticket-size gates as read then."""

    __tablename__ = "program_selection"
    __table_args__ = (UniqueConstraint("household_id", "version", name="uq_program_selection_version"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    decided_on: Mapped[date] = mapped_column(Date)
    # The file note, signed paper or meeting record that shows the selection.
    document: Mapped[str] = mapped_column(Text)
    # product_gates.investable as read on the day it was recorded, with that day: {amount, managed, held_away, cash, basis, read_on}.
    assets: Mapped[dict] = mapped_column(JSON, default=dict)
    # {program: {state, label, minimum, assets, waived, said}} for each program with a ticket-size gate, as read then.
    gates: Mapped[dict] = mapped_column(JSON, default=dict)
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))
    # program_costs.compare as it stood the day the version was recorded (B-441). Empty on a version recorded before: not kept.
    cost_comparison: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class ProgramOption(Base):
    """One program considered in a selection, or one named product within it: where it stands and why."""

    __tablename__ = "program_option"
    __table_args__ = (UniqueConstraint("selection_id", "position", name="uq_program_option_position"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    selection_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("program_selection.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    program: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(Text)
    # The product or provider's proposal, in the adviser's words; instrument_id where it is a product on this firm's file.
    product: Mapped[str | None] = mapped_column(String(200), nullable=True)
    instrument_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("instrument.id", ondelete="SET NULL"), nullable=True)
    # SIF strategies use derivatives, and the suitability file says so, in the adviser's words.
    derivative_statement: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A SIF line's structured suitability items (B-537), as the adviser records them from the client's file: the client understood
    # that the strategy goes short, and that an interval or closed structure redeems only in its windows. None is not recorded.
    shorting_understood: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    interval_liquidity_understood: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # Where the provider's cost quote is, if one is on file. Nothing is read from it here.
    quote_reference: Mapped[str | None] = mapped_column(String(200), nullable=True)
