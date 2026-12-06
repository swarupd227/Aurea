"""A loan against securities, as its sanction letter states it (B-547).

`SecuritiesPledge` records which units a lender holds a lien on; this records the loan those units secure. Each row is added and never edited: a new
sanction letter or a fresh statement of what is drawn is a second row that names the one it replaces, and a repayment in full is a `closed` row
naming the loan it closes. The latest row nobody replaced or closed stands. Every figure is the lender's, from its document: the advance rate and the
margin trigger are never assumed, and none is a default."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Date, ForeignKey, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class SecuritiesLoan(Base):
    """`kind` is `loan` or `closed`. Percentages are stored as percentages (50 is fifty percent). `margin_call_ltv` is the loan-to-value, in
    percent, at which the lender's letter says it may call for margin. `platform_earns` is `yes` or `no` as a document states it, with where it is
    filed; empty means nobody has recorded it, which is not the same as no."""

    __tablename__ = "securities_loan"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    person_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"), nullable=True)
    kind: Mapped[str] = mapped_column(String(8), default="loan")
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("securities_loan.id", ondelete="SET NULL"), nullable=True)
    lender: Mapped[str] = mapped_column(String(160))
    sanctioned_amount: Mapped[float] = mapped_column(Numeric(18, 2))
    drawn_amount: Mapped[float | None] = mapped_column(Numeric(18, 2), nullable=True)
    drawn_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    advance_rate: Mapped[float] = mapped_column(Numeric(7, 4))
    interest_rate: Mapped[float] = mapped_column(Numeric(7, 4))
    rate_type: Mapped[str | None] = mapped_column(String(8), nullable=True)           # fixed | floating, as the letter says
    margin_call_ltv: Mapped[float | None] = mapped_column(Numeric(7, 4), nullable=True)
    sanctioned_on: Mapped[date] = mapped_column(Date)
    source_document: Mapped[str] = mapped_column(String(300))
    platform_earns: Mapped[str | None] = mapped_column(String(3), nullable=True)      # yes | no
    earning_note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    earning_document: Mapped[str | None] = mapped_column(String(300), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(200))
