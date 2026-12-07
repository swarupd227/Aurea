"""The association and referral register (B-566, India L200-7).

An arrangement with a content creator, referrer, product maker or platform is added once, from its document. What happens to it
(a review, changed terms, its end) is a later step, added and never edited. Where it stands and its next review day are worked
out from the steps and never set.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Association(Base):
    __tablename__ = "association"
    __table_args__ = (UniqueConstraint("firm_id", "reference", name="uq_association_reference"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    reference: Mapped[str] = mapped_column(String(20))                       # ASC-YYYY-NNNN, ours
    party: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(16))
    agreed_on: Mapped[date] = mapped_column(Date)                            # the day the document is dated
    registration: Mapped[str] = mapped_column(String(12))                    # stated | states_none | not_stated
    registration_detail: Mapped[str | None] = mapped_column(String(200), nullable=True)   # as the document states it
    form: Mapped[str] = mapped_column(String(20))
    payment: Mapped[str] = mapped_column(String(16))
    payment_terms: Mapped[str | None] = mapped_column(String(500), nullable=True)         # the document's words: nothing is worked out
    review_on: Mapped[date | None] = mapped_column(Date, nullable=True)      # the day a person gave, never assumed
    document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))


class AssociationStep(Base):
    __tablename__ = "association_step"
    __table_args__ = (UniqueConstraint("association_id", "number", name="uq_association_step_number"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    association_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("association.id", ondelete="CASCADE"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(12))
    happened_on: Mapped[date] = mapped_column(Date)
    review_on: Mapped[date | None] = mapped_column(Date, nullable=True)      # the next review day this step gave
    changes: Mapped[dict | None] = mapped_column(JSON, nullable=True)        # a change: {field: [before, after]}
    document: Mapped[str | None] = mapped_column(String(300), nullable=True)
    note: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    target_number: Mapped[int | None] = mapped_column(Integer, nullable=True)    # a withdrawal: the step it withdraws
    recorded_by: Mapped[str] = mapped_column(String(200))
