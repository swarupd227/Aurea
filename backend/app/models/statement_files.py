"""An Indian statement file - a registrar's, a depository's or a consolidated account statement - and what a person
recorded so it can be matched (B-470, `aurea_core/statement_files.py`).

`StatementFile` keeps the lines read from a file a person supplied, the ones refused and what loading it found. The part of
it that speaks to an account of the book is held as one `CustodyStatement` per account and folio or demat
(`models/reconciliation.py`). `StatementReference` says which account a folio or demat is; `FeedExpectation` says the day a
person expects an order to show in the files. Both are added and never edited: the latest stands.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class StatementFile(Base):
    __tablename__ = "statement_file"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    source_kind: Mapped[str] = mapped_column(String(16))            # registrar | depository | cas
    source: Mapped[str] = mapped_column(String(16))                 # cams | kfintech | nsdl | cdsl | cams_kfintech
    as_of: Mapped[date] = mapped_column(Date, index=True)
    source_document: Mapped[str] = mapped_column(String(255))
    # Every line read, each with its folio or demat as typed and normalised, exactly as the file states it.
    lines: Mapped[list] = mapped_column(JSON, default=list)
    # [{"row": 4, "account": "...", "reason": "..."}] - listed, never repaired.
    refused: Mapped[list] = mapped_column(JSON, default=list)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    imported_by: Mapped[str] = mapped_column(String(120), default="unknown")


class StatementReference(Base):
    """Which account of the book a folio or a demat account is, as a person recorded it from a document."""

    __tablename__ = "statement_reference"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    reference: Mapped[str] = mapped_column(String(60), index=True)  # normalised: no spaces, upper case
    label: Mapped[str] = mapped_column(String(80))                  # as typed
    kind: Mapped[str] = mapped_column(String(8))                    # folio | demat
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("account.id", ondelete="CASCADE"), index=True)
    document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))


class FeedExpectation(Base):
    """The day a person expects a booked order to show in the registrar's or depository's file."""

    __tablename__ = "feed_expectation"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("order.id", ondelete="CASCADE"), index=True)
    expected_on: Mapped[date] = mapped_column(Date)
    document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
