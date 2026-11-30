"""Read side of billing, shared by the API and the conversation tools so there is one copy of
what an invoice, a run and the exception queue look like (a tool never keeps its own copy of
domain logic).

Everything here is scoped to the caller's firm: an id from a request or a language model is
never trusted on its own.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import billing_run, fee_gates, fee_terms, fees_taken, firm_time, gst
from app.models.tenant import Firm
from app.models.billing import BillingRun, Invoice
from app.models.enums import RecommendationStatus
from app.models.governance import Recommendation


def invoice_view(inv: Invoice, *, detail: bool = False, credit_of_number: str | None = None) -> dict:
    out = {
        "id": str(inv.id), "number": inv.invoice_number, "kind": inv.kind, "status": inv.status,
        "run_id": str(inv.run_id), "mandate_id": str(inv.mandate_id) if inv.mandate_id else None,
        "mandate_name": inv.mandate_name,
        "household_id": str(inv.household_id) if inv.household_id else None,
        "household_name": inv.household_name,
        "period_start": inv.period_start.isoformat(), "period_end": inv.period_end.isoformat(),
        # The days charged for, where they are fewer than the period, and the bill a pro rata one replaces (B-510).
        "covered_from": (inv.calculation or {}).get("covered_from"), "covered_to": (inv.calculation or {}).get("covered_to"),
        "final_part": bool((inv.calculation or {}).get("final_part")), "pro_rata_of": (inv.calculation or {}).get("pro_rata_of"),
        "amount": float(inv.amount), "currency": inv.currency,
        # The fee, any tax beside it, and what the bill asks for (gst.py).
        "tax_rate": None if inv.tax_rate is None else float(inv.tax_rate),
        "tax_amount": None if inv.tax_amount is None else float(inv.tax_amount),
        "total": float(gst.total(inv)), "gst": (inv.calculation or {}).get("gst"),
        "checks": inv.checks or [], "overrides": inv.overrides or [],
        "debit_status": inv.debit_status,
        "shortfall": (inv.debit_detail or {}).get("shortfall"),
        "debit_reason": (inv.debit_detail or {}).get("reason"),
        "issued_at": inv.issued_at.isoformat() if inv.issued_at else None, "issued_by": inv.issued_by,
        "credit_of": credit_of_number, "credit_reason": inv.credit_reason,
    }
    if detail:
        calc = inv.calculation or {}
        out["calculation"] = {k: calc.get(k) for k in (
            "schedule", "billing_method", "billing_frequency", "householded", "period_fraction",
            "periods_per_year", "billable_value", "group_value", "annual_fee", "effective_bps",
            "breakdown", "accounts", "valuation")}
    return out


async def _number_of(session: AsyncSession, invoice_id: uuid.UUID | None) -> str | None:
    if invoice_id is None:
        return None
    orig = await session.get(Invoice, invoice_id)
    return orig.invoice_number if orig else None


async def run_view(session: AsyncSession, run: BillingRun, *, with_invoices: bool = False) -> dict:
    rec = None
    if run.agent_run_id:
        rec = (await session.execute(
            select(Recommendation).where(Recommendation.run_id == run.agent_run_id,
                                         Recommendation.agent_key == "billing")
            .order_by(Recommendation.created_at.desc()))).scalars().first()
    out = {
        "id": str(run.id), "as_of": run.as_of.isoformat(), "status": run.status, "trigger": run.trigger,
        "summary": run.summary or {},
        "recommendation_id": str(rec.id) if rec else None,
        "awaiting_decision": bool(rec and rec.status == RecommendationStatus.PROPOSED),
        "approved_by": run.approved_by, "approved_at": run.approved_at.isoformat() if run.approved_at else None,
    }
    if with_invoices:
        rows = (await session.execute(
            select(Invoice).where(Invoice.run_id == run.id, Invoice.status != "void")
            .order_by(Invoice.household_name, Invoice.mandate_name))).scalars().all()
        out["invoices"] = [invoice_view(i, credit_of_number=await _number_of(session, i.credit_of_id)) for i in rows]
        if run.status == "proposed":
            await _at_approval(session, run, out)
    return out


async def _at_approval(session: AsyncSession, run: BillingRun, out: dict) -> None:
    """A run still waiting reads as it would be approved now: each draft's checks worked again, what approving would do
    with it, and each adviser family's cap (B-501). Writes nothing."""
    now = {r["invoice_id"]: r for r in await fee_gates.review(session, run)}
    for row in out["invoices"]:
        fresh = now.get(row["id"])
        if fresh:
            row["checks"] = fresh["checks"]
            row["at_approval"] = {"outcome": fresh["outcome"], "why": fresh["why"]}
            row.update({k: fresh[k] for k in ("tax_amount", "total", "gst")})
    tax: dict[str, float] = {}
    for r in now.values():
        if r["outcome"] != "held" and r["tax_amount"] is not None:
            tax[r["currency"]] = round(tax.get(r["currency"], 0.0) + r["tax_amount"], 2)
    out["summary"] = {k: v for k, v in out["summary"].items() if k != "tax_by_currency"} | ({"tax_by_currency": tax} if tax else {})
    out["fee_caps"] = fee_gates.family_caps(list(now.values()))


async def overview(session: AsyncSession, firm_id: uuid.UUID) -> dict:
    """What a billing officer needs first: the run waiting on them and everything that is wrong."""
    open_run = await billing_run.open_run(session, firm_id)
    held = (await session.execute(
        select(Invoice).where(Invoice.firm_id == firm_id, Invoice.status == "held")
        .order_by(Invoice.household_name))).scalars().all()
    unpaid = (await session.execute(
        select(Invoice).where(Invoice.firm_id == firm_id, Invoice.kind == "invoice", Invoice.status == "issued",
                              Invoice.debit_status.in_(("insufficient_cash", "no_authority")))
        .order_by(Invoice.household_name))).scalars().all()
    recent = (await session.execute(
        select(BillingRun).where(BillingRun.firm_id == firm_id, BillingRun.status != "cancelled")
        .order_by(BillingRun.created_at.desc()).limit(8))).scalars().all()
    from app.aurea_core.billing import preview
    pv = await preview(session, firm_id)
    billed: dict[str, float] = {}
    taxed: dict[str, float] = {}
    performance: dict[str, float] = {}
    issued = (await session.execute(
        select(Invoice).where(Invoice.firm_id == firm_id, Invoice.status.in_(("issued", "debited", "credited"))
                              | (Invoice.kind == "credit_note")))).scalars().all()
    # This year is the market's financial year, and a bill's day is the firm's, not the server's (B-506).
    firm = await session.get(Firm, firm_id)
    year = fees_taken.financial_year(firm, firm_time.today(firm))
    for i in issued:
        if i.issued_at and year["start"] <= firm_time.today(firm, i.issued_at) <= year["end"]:
            billed[i.currency] = round(billed.get(i.currency, 0.0) + float(i.amount), 2)
            if i.tax_amount is not None:
                taxed[i.currency] = round(taxed.get(i.currency, 0.0) + float(i.tax_amount), 2)
    for p in await fees_taken.performance_fees(session, firm):
        if year["start"] <= date.fromisoformat(p["taken_on"]) <= year["end"]:
            performance[p["currency"]] = round(performance.get(p["currency"], 0.0) + p["amount"], 2)
    out = {
        "open_run": await run_view(session, open_run, with_invoices=True) if open_run else None,
        "exceptions": {
            "no_agreement": pv["no_agreement"],
            "not_billed": pv["not_billed"],       # leaving, deceased or closed with terms still running (B-510)
            "held": [invoice_view(i) for i in held],
            "unpaid": [invoice_view(i) for i in unpaid],
            # Fees already taken that today's gates would not have let go. Listed, never rewritten.
            "taken_without_gate": await fee_gates.taken_without_gate(session, firm_id),
        },
        "recent_runs": [await run_view(session, r) for r in recent],
        "billed_this_year": billed,
        "fee_terms": await fee_terms.open_items(session, firm_id),
        "financial_year": year["label"],
        "gst_this_year": taxed,
        "performance_this_year": performance,
        "gst": gst.status(firm),
    }
    # Each adviser family's cap: as the waiting run reads it where one bills the family, else as it stands today.
    waiting = (out["open_run"] or {}).get("fee_caps") or []
    covered = {h for c in waiting for h in c["household_ids"]}
    out["fee_caps"] = sorted(waiting + [c for c in fee_gates.family_caps(pv["arrangements"]) if not covered & set(c["household_ids"])],
                             key=lambda c: c["households"])
    bills = [*((out["open_run"] or {}).get("invoices") or []), *out["exceptions"]["held"], *out["exceptions"]["unpaid"],
             *out["exceptions"]["taken_without_gate"]]
    return await _beside_reconciliation(session, firm_id, out, [b["household_id"] for b in bills])


async def _beside_reconciliation(session: AsyncSession, firm_id: uuid.UUID, out: dict, household_ids: list) -> dict:
    """Where each billed household's reconciliation stands, shown beside the bills; it holds none (B-472)."""
    from app.aurea_core import recon_queue

    standing = await recon_queue.beside(session, firm_id, household_ids)
    if standing is not None:
        out["reconciliation"] = standing
    return out


async def household_invoices(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID) -> dict:
    rows = (await session.execute(
        select(Invoice).where(Invoice.firm_id == firm_id, Invoice.household_id == household_id,
                              Invoice.status.in_(("issued", "debited", "credited", "held")))
        .order_by(Invoice.period_end.desc(), Invoice.invoice_number.desc()))).scalars().all()
    from app.aurea_core.billing import preview

    caps = fee_gates.family_caps((await preview(session, firm_id))["arrangements"])
    firm = await session.get(Firm, firm_id)
    performance = await fees_taken.performance_fees(session, firm, household_id=household_id)
    out = {"household_id": str(household_id),
           # Every fee taken, by financial year, performance fees included (fees_taken.py).
           "years": fees_taken.by_year(firm, rows, performance, await fees_taken.repayments(session, firm, household_id=household_id)),
           "performance_fees": performance, "gst": gst.status(firm),
           "invoices": [invoice_view(i, credit_of_number=await _number_of(session, i.credit_of_id)) for i in rows],
           "fee_caps": [c for c in caps if str(household_id) in c["household_ids"]],
           "taken_without_gate": await fee_gates.taken_without_gate(session, firm_id, household_id=household_id)}
    return await _beside_reconciliation(session, firm_id, out, [household_id])


async def invoice_document(session: AsyncSession, firm: Firm, inv: Invoice) -> dict:
    """One bill as a person reads it, on a card or as a PDF: the day it was issued on the firm's calendar, its tax, and
    any performance fee taken for the same period, which is not part of it."""
    view = invoice_view(inv, detail=True, credit_of_number=await _number_of(session, inv.credit_of_id))
    if inv.status == "draft":     # not issued: it reads as approving it today would tax it
        rate, tax, said = gst.worked(firm, inv.amount, firm_time.today(firm))
        view.update(tax_rate=None if rate is None else float(rate), tax_amount=None if tax is None else float(tax),
                    total=float(inv.amount) + float(tax or 0), gst=said)
    if view["gst"] is None and gst.applies(firm):
        view["gst"] = {"state": "no_line"}
    view["issued_on"] = firm_time.today(firm, inv.issued_at).isoformat() if inv.issued_at else None
    view["set_off_from"] = (inv.debit_detail or {}).get("set_off_from")     # covered by what an earlier bill took
    view["performance_fees"] = (await fees_taken.performance_fees(
        session, firm, mandate_id=inv.mandate_id, period_start=inv.period_start)
        if inv.kind == "invoice" and inv.mandate_id else [])
    return view


async def invoice_detail(session: AsyncSession, firm_id: uuid.UUID, invoice_id: uuid.UUID) -> dict | None:
    inv = await session.get(Invoice, invoice_id)
    if inv is None or inv.firm_id != firm_id:
        return None
    return await invoice_document(session, await session.get(Firm, firm_id), inv)
