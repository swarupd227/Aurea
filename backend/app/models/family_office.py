"""A family's governance as its charter and its minutes state it (B-592).

A charter is recorded from the signed document: who sits on the family council and in what role, the rules the family
decides by, in its own words, and how often the council meets. A new charter is a new row, and the latest adopted stands;
nothing is edited. A meeting is recorded from its minutes or a note: the day it was held, who attended, what it covered and
what it decided. No charter on file means the firm holds none, not that the family has none.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class FamilyCharter(Base):
    __tablename__ = "family_charter"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    # [{"person_id": str | None, "name": str, "role": str}]: a member may be someone the firm holds no record for.
    members: Mapped[list] = mapped_column(JSON, default=list)
    decision_rules: Mapped[list] = mapped_column(JSON, default=list)      # [str], in the charter's words
    meeting_every_months: Mapped[int | None] = mapped_column(Integer, nullable=True)
    adopted_on: Mapped[date] = mapped_column(Date)
    source_document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))


class FamilyMeeting(Base):
    __tablename__ = "family_meeting"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    held_on: Mapped[date] = mapped_column(Date)
    attendees: Mapped[list] = mapped_column(JSON, default=list)           # [str], names as the minutes give them
    covered: Mapped[str | None] = mapped_column(Text, nullable=True)
    decisions: Mapped[list] = mapped_column(JSON, default=list)           # [str], as the minutes record them
    source_document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
