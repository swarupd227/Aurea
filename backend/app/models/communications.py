"""The record of advice given outside Astra and its attestation (B-572, India L200-7 sections 3).

A record of a call, chat or meeting says what a person says was advised and where the copy is kept: Astra captures and holds
no recording. An attestation is a person's own statement for a period. Both are added and never edited; one recorded in error
is set aside by a later row, with why.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Date, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class CommsRecord(Base):
    __tablename__ = "comms_record"
    __table_args__ = (UniqueConstraint("firm_id", "reference", name="uq_comms_record_reference"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    reference: Mapped[str] = mapped_column(String(20))                       # COM-YYYY-NNNN, ours
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    person_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"), nullable=True)
    channel: Mapped[str] = mapped_column(String(16))
    happened_on: Mapped[date] = mapped_column(Date)
    given_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    given_by: Mapped[str] = mapped_column(String(200))
    advised: Mapped[str] = mapped_column(Text)                               # in the person's words
    stored_form: Mapped[str] = mapped_column(String(16))
    stored_at: Mapped[str] = mapped_column(String(300))                      # where the copy is kept: Astra holds none
    recommendation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("advice_recommendation.id", ondelete="SET NULL"), nullable=True)   # the advice-file record, if one
    recorded_on: Mapped[date] = mapped_column(Date)
    recorded_by: Mapped[str] = mapped_column(String(200))


class CommsAttestation(Base):
    __tablename__ = "comms_attestation"
    __table_args__ = (UniqueConstraint("firm_id", "reference", name="uq_comms_attestation_reference"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    reference: Mapped[str] = mapped_column(String(20))                       # ATT-YYYY-NNNN, ours
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    user_name: Mapped[str] = mapped_column(String(200))
    period_from: Mapped[date] = mapped_column(Date)
    period_to: Mapped[date] = mapped_column(Date)
    answer: Mapped[str] = mapped_column(String(16))                          # all_recorded | none_given | not_all
    exceptions: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    records_on_file: Mapped[int] = mapped_column(Integer)                    # theirs for the period, when they attested
    attested_on: Mapped[date] = mapped_column(Date)
    recorded_by: Mapped[str] = mapped_column(String(200))


class CommsSetAside(Base):
    __tablename__ = "comms_set_aside"
    __table_args__ = (UniqueConstraint("firm_id", "reference", name="uq_comms_set_aside_reference"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    reference: Mapped[str] = mapped_column(String(20))                       # the COM or ATT entry set aside
    reason: Mapped[str] = mapped_column(String(500))
    set_aside_on: Mapped[date] = mapped_column(Date)
    recorded_by: Mapped[str] = mapped_column(String(200))
