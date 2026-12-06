"""What a person recorded for the small-savings and deposit checks (B-540): a deposit paid into a capped scheme, and what was
considered about a Sukanya Samriddhi account. Each is added and never edited: a correction is a new row. Nothing here moves money.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Boolean, Date, ForeignKey, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class SavingsContribution(Base):
    """One deposit into a PPF, Sukanya Samriddhi or SCSS account, from its passbook or statement.

    A correction is a second row with `reverses_id` set, which takes the first out of every sum. `beneficiary_id` is the child a
    Sukanya account is in the name of."""

    __tablename__ = "savings_contribution"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), index=True)
    beneficiary_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"), nullable=True)
    kind: Mapped[str] = mapped_column(String(8))                       # ppf | ssy | scss
    account_label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    paid_on: Mapped[date] = mapped_column(Date)
    amount: Mapped[float] = mapped_column(Numeric(18, 2))
    reverses_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("savings_contribution.id", ondelete="SET NULL"), nullable=True)
    source_document: Mapped[str] = mapped_column(String(300))
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))


class SsyConsideration(Base):
    """What was decided about a Sukanya Samriddhi account for a child, with the facts the check stood on.

    `girl_child` is as the birth certificate states it and is never worked out. `outcome` is `ineligible` (the check failed and is
    recorded as such), `not_opened` (eligible or not assessed, and not pursued, with a reason) or `opened`. The latest row for a child stands."""

    __tablename__ = "ssy_consideration"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), index=True)
    girl_child: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    outcome: Mapped[str] = mapped_column(String(12))
    check_result: Mapped[dict] = mapped_column(JSON, default=dict)
    source_document: Mapped[str] = mapped_column(String(300))
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))
