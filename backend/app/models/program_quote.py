"""A recorded cost document for a program on India's ladder (B-441): a provider's proposal, price sheet or terms.

Added to and never edited: a later document is a new row, and the latest for the same household, program, plan,
provider and product stands. A column left empty was not recorded, which is not a charge of nothing; a recorded 0 is
what the document states. Percentages are a year's, as the document writes them (1.5 is 1.5%); amounts are a year's,
in the firm's currency.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Boolean, Date, ForeignKey, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class ProgramQuote(Base):
    __tablename__ = "program_quote"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    # The household the document was given for; empty where it is a provider's terms for any client.
    household_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), nullable=True, index=True)
    program: Mapped[str] = mapped_column(String(16))
    # direct or regular, for the two programs held through fund plans; empty for the others.
    plan: Mapped[str | None] = mapped_column(String(8), nullable=True)
    provider: Mapped[str] = mapped_column(String(200))
    product: Mapped[str | None] = mapped_column(String(200), nullable=True)
    instrument_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("instrument.id", ondelete="SET NULL"), nullable=True)
    # The management fee or expense ratio, and custody and every other charge: a percentage, an amount, or both.
    fixed_pct: Mapped[float | None] = mapped_column(Numeric(7, 4), nullable=True)
    fixed_amount: Mapped[float | None] = mapped_column(Numeric(18, 2), nullable=True)
    custody_pct: Mapped[float | None] = mapped_column(Numeric(7, 4), nullable=True)
    custody_amount: Mapped[float | None] = mapped_column(Numeric(18, 2), nullable=True)
    other_pct: Mapped[float | None] = mapped_column(Numeric(7, 4), nullable=True)
    other_amount: Mapped[float | None] = mapped_column(Numeric(18, 2), nullable=True)
    other_label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # Performance terms are kept as stated and never worked into a figure. 0 is "the document states none".
    performance_pct: Mapped[float | None] = mapped_column(Numeric(7, 4), nullable=True)
    hurdle_pct: Mapped[float | None] = mapped_column(Numeric(7, 4), nullable=True)
    high_water_mark: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    performance_terms: Mapped[str | None] = mapped_column(Text, nullable=True)
    exit_terms: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Whether the household's advice fee is charged beside this program, and whether the program pays anyone other than
    # the client's adviser (a distributor's commission): both said by the person from the documents, never assumed.
    advice_fee_applies: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    pays_third_party: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    document: Mapped[str] = mapped_column(Text)
    as_of: Mapped[date] = mapped_column(Date)
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))
