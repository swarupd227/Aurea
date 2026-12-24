"""Incidents, drills and change-freeze windows (B-477, India L200-4 sections 8 and 9).

An incident is added once, as noticed. What is done about it (a classification, a report made to an authority, a manual path, an
extension request, a client communication, a restoration, closing) is a later step, added and never edited. Where an incident and its
clock stand is worked out from those steps. A playbook's versions are rows of the governance register (`models/india_governance.py`).
Nothing here is filed or sent, and a freeze window stops nothing.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Incident(Base):
    __tablename__ = "incident"
    __table_args__ = (UniqueConstraint("firm_id", "reference", name="uq_incident_reference"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    reference: Mapped[str] = mapped_column(String(20))
    category: Mapped[str] = mapped_column(String(24))
    summary: Mapped[str] = mapped_column(String(1000))                           # what happened, in the recorder's words
    noticed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)        # a reporting clock runs from here
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)   # None: not known
    recorded_by: Mapped[str] = mapped_column(String(200))


class IncidentStep(Base):
    __tablename__ = "incident_step"
    __table_args__ = (UniqueConstraint("incident_id", "number", name="uq_incident_step_number"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incident.id", ondelete="CASCADE"), index=True)
    number: Mapped[int] = mapped_column(Integer)                                 # 1, 2, 3 within the incident
    kind: Mapped[str] = mapped_column(String(20))
    classification: Mapped[str | None] = mapped_column(String(20), nullable=True)   # cyber | cyber_not_listed | not_cyber
    party: Mapped[str | None] = mapped_column(String(20), nullable=True)         # who a report or an extension request went to
    happened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reference: Mapped[str | None] = mapped_column(String(300), nullable=True)    # the acknowledgement or where it is filed
    approval_id: Mapped[str | None] = mapped_column(String(36), nullable=True)   # a communication: the advertisement approval cited
    citation_state: Mapped[str | None] = mapped_column(String(16), nullable=True)    # what that citation read when recorded
    message_text: Mapped[str | None] = mapped_column(Text, nullable=True)        # the words a person says were used; nothing sends them
    note: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    target_number: Mapped[int | None] = mapped_column(Integer, nullable=True)    # a withdrawal: the step it withdraws
    recorded_by: Mapped[str] = mapped_column(String(200))


class DrillRecord(Base):
    """A drill a person says was held, against the playbook version standing that day."""

    __tablename__ = "drill_record"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    playbook: Mapped[str] = mapped_column(String(24), index=True)
    version: Mapped[str] = mapped_column(String(40))
    held_on: Mapped[date] = mapped_column(Date)
    scenario: Mapped[str] = mapped_column(String(500))
    result: Mapped[str] = mapped_column(String(16))                              # passed | gaps | failed
    findings: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    clock_rehearsed: Mapped[bool] = mapped_column(Boolean, default=False)        # whether the reporting clock was rehearsed
    next_drill_on: Mapped[date | None] = mapped_column(Date, nullable=True)      # only a day the document states
    source_document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
    # B-612: how long the rehearsed report took from the scenario's notice, in minutes, as the drill record states. None: not timed.
    report_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)


class PlaybookNotification(Base):
    """One line of a playbook's notification tree (B-612): who is told, in what order, and within what time where the approved
    playbook states one. A tree is recorded whole for one playbook version; a later recording for the same version stands
    over the earlier one, which stays on file. Nothing here tells anybody, and the time is the firm's own, never a legal clock."""

    __tablename__ = "playbook_notification"
    __table_args__ = (UniqueConstraint("firm_id", "playbook", "version", "recording", "position", name="uq_playbook_notification_line"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    playbook: Mapped[str] = mapped_column(String(24), index=True)
    version: Mapped[str] = mapped_column(String(40))
    recording: Mapped[int] = mapped_column(Integer)                              # 1, 2, 3 for this playbook version; the highest stands
    position: Mapped[int] = mapped_column(Integer)                               # the order the playbook gives
    party: Mapped[str] = mapped_column(String(20))
    within_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)   # from noticing, as the playbook states; None: no time stated
    told_by: Mapped[str] = mapped_column(String(200))                            # the role or person the playbook names
    source_document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))


class FreezeWindow(Base):
    """A change-freeze window the firm recorded, or the withdrawal of one. It is shown and enforces nothing."""

    __tablename__ = "freeze_window"
    __table_args__ = (UniqueConstraint("firm_id", "reference", name="uq_freeze_window_reference"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    reference: Mapped[str] = mapped_column(String(20))
    label: Mapped[str] = mapped_column(String(200))
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date] = mapped_column(Date)
    reason: Mapped[str] = mapped_column(String(1000))
    source_document: Mapped[str] = mapped_column(String(300))
    withdraws: Mapped[str | None] = mapped_column(String(20), nullable=True)     # the window this row withdraws, by its reference
    recorded_by: Mapped[str] = mapped_column(String(200))
