"""Every fee a client was charged, by financial year (B-506).

A fee reaches a client two ways: a bill (`Invoice`, offset by a credit note, with any GST beside it) and a Portfolio
Manager's performance fee line debited from their cash (`PmsFeeDebit`), which has no invoice of its own. The client's
page and tool, the staff billing view, the invoice and the Portfolio Manager's report read both here, so none leaves the
performance fee out. A year is the market's own (April to March in India), on the firm's calendar, by the day a bill was
issued or a fee was taken. Nothing here writes.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, markets
from app.models.fee_terms import FeeRefund, FeeRepayment
from app.models.graph import Mandate
from app.models.india_polish import PmsFeeLine
from app.models.india_rem_d import PmsFeeDebit

ISSUED = ("issued", "debited", "credited")      # with the credit notes, which carry their own negative amounts


def financial_year(firm, day: date) -> dict:
    """The market's tax year `day` falls in; the calendar year for a firm with no market."""
    market = markets.get(getattr(firm, "jurisdiction", None))
    if market is None:
        return {"label": str(day.year), "start": date(day.year, 1, 1), "end": date(day.year, 12, 31)}
    return markets.tax_year(market, day)


async def performance_fees(session: AsyncSession, firm, *, household_id: uuid.UUID | None = None,
                           mandate_id: uuid.UUID | None = None, period_start: date | None = None,
                           ending: tuple[date, date] | None = None) -> list[dict]:
    """Performance fees taken from cash, the latest first: for a household, a mandate, a period's start, or periods that
    end within `ending`. Only an Indian firm has any: the Portfolio Manager licence that carries the line is India's."""
    market = markets.get(getattr(firm, "jurisdiction", None))
    if market is None or market.code != "IN":
        return []
    query = (select(PmsFeeDebit, PmsFeeLine).join(PmsFeeLine, PmsFeeLine.id == PmsFeeDebit.fee_line_id)
             .where(PmsFeeDebit.firm_id == firm.id, PmsFeeDebit.status == "posted"))
    if mandate_id is not None:
        query = query.where(PmsFeeDebit.mandate_id == mandate_id)
    if period_start is not None:
        query = query.where(PmsFeeLine.period_start == period_start)
    if ending is not None:
        query = query.where(PmsFeeLine.period_end >= ending[0], PmsFeeLine.period_end <= ending[1])
    rows = (await session.execute(query)).all()
    if not rows:
        return []
    mandates = list((await session.execute(select(Mandate).where(
        Mandate.firm_id == firm.id, Mandate.id.in_({d.mandate_id for d, _ in rows})))).scalars().all())
    from app.aurea_core import billing

    homes = await billing._mandate_households(session, firm.id, mandates)
    names = {m.id: m.name for m in mandates}
    out = [{"id": str(d.id), "mandate_id": str(d.mandate_id), "mandate_name": names.get(d.mandate_id),
            "household_id": str(homes[d.mandate_id]) if homes.get(d.mandate_id) else None,
            "period_start": line.period_start.isoformat(), "period_end": line.period_end.isoformat(),
            "amount": float(d.amount), "currency": d.currency, "taken_on": firm_time.today(firm, d.created_at).isoformat()}
           for d, line in rows if household_id is None or homes.get(d.mandate_id) == household_id]
    return sorted(out, key=lambda r: (r["taken_on"], r["period_start"]), reverse=True)


async def repayments(session: AsyncSession, firm, *, household_id: uuid.UUID | None = None) -> list[dict]:
    """Fees recorded as paid back after terms ended (`fee_terms.record_repayment`), with the day each went."""
    query = (select(FeeRepayment, FeeRefund.currency).join(FeeRefund, FeeRefund.id == FeeRepayment.refund_id)
             .where(FeeRepayment.firm_id == firm.id))
    if household_id is not None:
        query = query.where(FeeRefund.household_id == household_id)
    return [{"amount": float(r.amount), "currency": currency, "repaid_on": r.repaid_on.isoformat()}
            for r, currency in (await session.execute(query)).all()]


def by_year(firm, invoices: list, performance: list[dict], repaid: list[dict] = ()) -> list[dict]:
    """A row per financial year and currency, the latest first.

    fees         billed, less credit notes, before tax        gst    the tax on them
    performance  performance fees taken from cash             total  the three together
    taken        what has left the client's cash and not been put back: paid bills, tax included, and performance fees,
                 less repayments recorded. A bill covered by what an earlier one took is not new money."""
    rows: dict[tuple[str, str], dict] = {}

    def row(day: date, currency: str) -> dict:
        label = financial_year(firm, day)["label"]
        return rows.setdefault((label, currency), {"financial_year": label, "currency": currency, "fees": 0.0, "gst": 0.0,
                                                   "performance": 0.0, "total": 0.0, "taken": 0.0})

    for inv in invoices:
        if inv.status not in ISSUED or not inv.issued_at:
            continue
        r = row(firm_time.today(firm, inv.issued_at), inv.currency)
        fee, tax = float(inv.amount), float(inv.tax_amount or 0)
        r["fees"] += fee
        r["gst"] += tax
        r["total"] += fee + tax
        # Billed again after terms ended, and covered by what the credited bill took: counted there, not twice.
        if inv.debit_status == "posted" and not (inv.debit_detail or {}).get("set_off_from"):
            r["taken"] += fee + tax
    for p in performance:
        r = row(date.fromisoformat(p["taken_on"]), p["currency"])
        for key in ("performance", "total", "taken"):
            r[key] += p["amount"]
    for p in repaid:
        row(date.fromisoformat(p["repaid_on"]), p["currency"])["taken"] -= p["amount"]
    for r in rows.values():
        for key in ("fees", "gst", "performance", "total", "taken"):
            r[key] = round(r[key], 2) + 0.0
    return [rows[k] for k in sorted(rows, key=lambda k: (k[0], k[1]), reverse=True)]
