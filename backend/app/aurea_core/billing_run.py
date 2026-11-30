"""The billing run lifecycle (L200-5): propose, approve and issue, take the fee, credit.

`billing.preview` works out what is due. This module makes it real, and keeps the controls
that make a bill defensible:

  proposed -> issued     A run is proposed by the billing agent and issued only when a person
                         approves it. Locked and re-read on approval, so two approvals arriving
                         together cannot both bill the client.
  held                   Every gate is worked again at approval (`fee_gates`), and a bill with a block
                         on it is not issued. Only a finding on its prices (stale, synthetic or
                         missing) may be accepted by the approver, with a reason recorded on the
                         invoice; a gate on the agreement or the cap, a currency we cannot convert
                         or an empty account never can.
  debit                  Taken only while the client's authority to debit fees stands on the consent
                         registry, from the mandate's own cash and no further: no overdraft, no part
                         payment, no sale of assets to raise the cash. Without the authority or the
                         cash the bill is issued, unpaid, with the reason.
  credit                 An issued invoice is never edited or deleted. It is offset in full by a
                         credit note, and cash already taken is put back as its own entry - the
                         rule a settled trade already follows: offset, never reversed.
  ended terms            Where fee terms ended before the days a bill charged for, `fee_terms.rebill`
                         credits it in full and bills the days they ran: the cash already taken stands
                         against that bill, and the rest is a refund a person records as repaid.
  once                   A day of a mandate is on one standing bill, whichever fee terms billed it.
  tax                    `amount` is the fee; any GST sits beside it (`gst.py`), worked on the draft
                         and again at approval. The debit takes both and a credit note offsets both.
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import fee_file, fee_gates, firm_time, gst, markets
from app.aurea_core.billing import entry_billed, preview, standing_days
from app.aurea_core.billing_reconcile import merge_checks, reconcile_invoice
from app.core.db import utcnow
from app.models.billing import BillingRun, Invoice
from app.models.enums import RecommendationStatus
from app.models.fee_review import FeeReimbursement
from app.models.governance import Recommendation
from app.models.graph import Account
from app.models.portfolio import Transaction

# The only blocks an approver may accept, each with a reason: the findings on the bill's prices. A currency we
# cannot convert, an account with nothing in it, an arrangement not in force or a licence's gate are not judgement calls.
OVERRIDABLE_BLOCKS = frozenset(fee_gates.PRICE_BLOCKS)


class BillingError(Exception):
    """A billing action that cannot be taken, with a reason fit to show the user."""


def _d(x) -> Decimal:
    return Decimal(str(x if x is not None else 0))


async def _next_number(session: AsyncSession, firm_id: uuid.UUID, prefix: str, as_of: date) -> str:
    stem = f"{prefix}-{as_of:%Y%m}-"
    existing = (await session.execute(
        select(Invoice.invoice_number).where(Invoice.firm_id == firm_id, Invoice.invoice_number.like(f"{stem}%"))
    )).scalars().all()
    top = max((int(n.rsplit("-", 1)[1]) for n in existing if n), default=0)
    return f"{stem}{top + 1:04d}"


async def open_run(session: AsyncSession, firm_id: uuid.UUID) -> BillingRun | None:
    """The run awaiting a decision, if any. A run whose proposal was dismissed can never be
    approved, so it is cancelled here rather than blocking every run after it."""
    run = (await session.execute(
        select(BillingRun).where(BillingRun.firm_id == firm_id, BillingRun.status == "proposed")
    )).scalars().first()
    if run is None or not await _dismissed(session, run):
        return run
    run.status = "cancelled"
    await session.execute(
        update(Invoice).where(Invoice.run_id == run.id, Invoice.status == "draft").values(status="void")
    )
    await session.flush()
    return None


async def _dismissed(session: AsyncSession, run: BillingRun) -> bool:
    if run.agent_run_id is None:
        return False
    recs = (await session.execute(
        select(Recommendation).where(Recommendation.run_id == run.agent_run_id)
    )).scalars().all()
    return bool(recs) and all(r.status == RecommendationStatus.DISMISSED for r in recs)


async def _unbilled(session: AsyncSession, firm_id: uuid.UUID, pv: dict) -> tuple[list[dict], int, dict]:
    """What a preview would bill that has not been billed: the entries, how many were already, and
    the held bills they supersede. A held bill has not been billed, so a new draft replaces it."""
    existing = (await session.execute(
        select(Invoice).where(Invoice.firm_id == firm_id, Invoice.kind == "invoice",
                              Invoice.status.in_(("issued", "debited", "held")))
    )).scalars().all()
    billed = {(str(i.arrangement_id), i.period_start.isoformat()) for i in existing if i.status != "held"}
    held = {(str(i.arrangement_id), i.period_start.isoformat()): i for i in existing if i.status == "held"}
    # Billed by the mandate's days as well, so terms that replaced others never charge a day again (B-510). A bill that
    # shares only some days is drafted and held by the reconciliation, which names the bill to credit.
    days = await standing_days(session, firm_id)
    entries = [e for e in pv["arrangements"]
               if (e["arrangement_id"], e["period_start"]) not in billed and not entry_billed(e, days)]
    return entries, len(pv["arrangements"]) - len(entries), held


async def what_would_bill(session: AsyncSession, firm_id: uuid.UUID, *, as_of: date | None = None) -> dict:
    """What a run now would draft, before each bill is reconciled to its agreement. Writes nothing."""
    run = (await session.execute(
        select(BillingRun).where(BillingRun.firm_id == firm_id, BillingRun.status == "proposed")
    )).scalars().first()
    waiting = run if run is not None and not await _dismissed(session, run) else None
    pv = await preview(session, firm_id, as_of=as_of or await firm_time.today_of(session, firm_id))
    entries, already, _ = await _unbilled(session, firm_id, pv)
    amounts: dict[str, float] = defaultdict(float)
    for e in entries:
        if not e["blocked"] and e["currency"]:
            amounts[e["currency"]] += float(e["amount"])
    return {"waiting": waiting, "bills": len(entries), "blocked": sum(1 for e in entries if e["blocked"]),
            "amounts": {k: round(v, 2) for k, v in amounts.items()}, "already_billed": already,
            "no_agreement": len(pv["no_agreement"])}


async def propose_run(
    session: AsyncSession, firm_id: uuid.UUID, *, as_of: date | None = None, trigger: str = "manual",
    agent_run_id: uuid.UUID | None = None,
) -> BillingRun | None:
    """Persist what a run would bill as draft invoices awaiting approval.

    Returns None when there is nothing to bill. Raises BillingError if a run is already
    waiting: two open runs would double-bill the same period the moment both were approved."""
    as_of = as_of or await firm_time.today_of(session, firm_id)
    waiting = await open_run(session, firm_id)
    if waiting is not None:
        raise BillingError(f"A billing run for {waiting.as_of.isoformat()} is already awaiting approval.")

    taken: dict = {}
    pv = await preview(session, firm_id, as_of=as_of, taken=taken)
    entries, already, held = await _unbilled(session, firm_id, pv)
    if not entries:
        return None

    run = BillingRun(firm_id=firm_id, as_of=as_of, status="proposed", trigger=trigger,
                     agent_run_id=agent_run_id, summary={})
    session.add(run)
    await session.flush()

    drafts: list[Invoice] = []
    for e in entries:
        old = held.get((e["arrangement_id"], e["period_start"]))
        if old is not None:
            old.status = "void"
        inv = Invoice(
            firm_id=firm_id, run_id=run.id, kind="invoice", status="draft",
            arrangement_id=uuid.UUID(e["arrangement_id"]), mandate_id=uuid.UUID(e["mandate_id"]),
            household_id=uuid.UUID(e["household_id"]) if e["household_id"] else None,
            mandate_name=e["mandate_name"], household_name=e["household_name"],
            period_start=date.fromisoformat(e["period_start"]), period_end=date.fromisoformat(e["period_end"]),
            amount=e["amount"], currency=e["currency"] or "INR", calculation=e, checks=e["checks"],
        )
        session.add(inv)
        drafts.append(inv)
    await session.flush()
    # The holdings, prices and dates each draft was worked on, kept beside it (B-511).
    for inv in drafts:
        fee_file.take_snapshot(session, inv, taken[(str(inv.arrangement_id), inv.period_start.isoformat())])

    # Reconcile each against the agreement it claims to follow, now that it has an id.
    for inv in drafts:
        inv.checks = merge_checks(inv.checks, await reconcile_invoice(session, inv))
    tax = await gst.stamp(session, firm_id, drafts)
    await session.flush()

    by_currency: dict[str, float] = defaultdict(float)
    for inv in drafts:
        if not any(c["severity"] == "block" for c in inv.checks):
            by_currency[inv.currency] += float(inv.amount)
    run.summary = {"invoices": len(drafts),
                   "blocked": sum(1 for i in drafts if any(c["severity"] == "block" for c in i.checks)),
                   "amount_by_currency": {k: round(v, 2) for k, v in by_currency.items()}, **tax,
                   "already_billed": already, "no_agreement": pv["no_agreement"]}
    await session.flush()
    return run


async def post_debit(session: AsyncSession, invoice: Invoice) -> dict:
    """Take an issued invoice's amount from the mandate's cash - never more than is there, and only while the
    client's authority to debit fees stands on the consent registry, read now.

    No overdraft, no part-payment and no sale of assets to raise cash: without the authority or
    the cash the bill stays issued and unpaid and why is recorded for a person to deal with. A
    fee that quietly liquidated a client's holdings would be a trade nobody approved."""
    if invoice.status != "issued" or invoice.debit_status == "posted":
        raise BillingError("Only an issued bill whose fee has not been taken is debited.")
    amount = gst.total(invoice)    # the fee and its tax
    if amount <= 0:
        invoice.debit_status, invoice.debit_detail = "nothing_due", {}
        return {"status": "nothing_due"}
    may = await fee_gates.authority(session, invoice.firm_id, household_id=await fee_gates.household_of(session, invoice),
                                    mandate_id=invoice.mandate_id)
    if not may["granted"]:
        invoice.debit_status, invoice.debit_detail = "no_authority", {"reason": may["reason"]}
        return {"status": "no_authority", **invoice.debit_detail}
    accounts = (await session.execute(
        select(Account).where(Account.firm_id == invoice.firm_id, Account.mandate_id == invoice.mandate_id)
    )).scalars().all()
    accounts.sort(key=lambda a: -_d(a.cash_balance))
    today = await firm_time.today_of(session, invoice.firm_id)   # the fee is dated on the firm's day
    available = sum((_d(a.cash_balance) for a in accounts), Decimal(0))
    if available < amount:
        invoice.debit_status = "insufficient_cash"
        invoice.debit_detail = {"needed": float(amount), "available": float(available),
                                "shortfall": float(amount - available)}
        return {"status": "insufficient_cash", **invoice.debit_detail}

    remaining, taken = amount, []
    for acc in accounts:
        take = min(_d(acc.cash_balance), remaining)
        if take <= 0:
            continue
        acc.cash_balance = _d(acc.cash_balance) - take
        session.add(Transaction(
            firm_id=invoice.firm_id, account_id=acc.id, instrument_id=None, txn_type="fee",
            quantity=0, price=0, amount=take, trade_date=today,
            lineage={"invoice_id": str(invoice.id), "invoice_number": invoice.invoice_number,
                     "period_start": invoice.period_start.isoformat(), "period_end": invoice.period_end.isoformat(),
                     **({"fee": float(invoice.amount), "tax": float(invoice.tax_amount)} if invoice.tax_amount is not None else {})},
        ))
        taken.append({"account_id": str(acc.id), "amount": float(take)})
        remaining -= take
    invoice.status, invoice.debit_status, invoice.debited_at = "debited", "posted", utcnow()
    invoice.debit_detail = {"accounts": taken}
    return {"status": "posted", "accounts": taken}


async def approve_run(
    session: AsyncSession, run: BillingRun, *, approved_by: str,
    acknowledge: list[str] | None = None, reason: str | None = None, post_debits: bool = True,
) -> dict:
    """Issue the run's invoices and take the fees. Once only: the run is locked and its
    status re-read, so two approvals arriving together cannot both bill the client."""
    acknowledged = set(acknowledge or []) & OVERRIDABLE_BLOCKS
    reason = (reason or "").strip()
    if acknowledged and len(reason) < fee_gates.MIN_REASON:
        raise BillingError(fee_gates.NO_REASON)
    run = (await session.execute(
        select(BillingRun).where(BillingRun.id == run.id).with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one()
    if run.status != "proposed":
        raise BillingError(f"This billing run is already {run.status}.")

    drafts = await fee_gates.drafts_of(session, run)
    # Between proposal and approval a schedule can be edited, an agreement withdrawn, a fee term recorded or a price
    # grow old: every gate is worked again, on all the drafts together, before any is issued.
    fresh = await fee_gates.recheck(session, run, drafts)
    await gst.stamp(session, run.firm_id, drafts)    # the tax as the registration stands at approval
    now = utcnow()
    counts = {"issued": 0, "held": 0, "debited": 0, "insufficient_cash": 0, "no_authority": 0, "overridden": 0}
    issued_by_currency: dict[str, float] = defaultdict(float)

    for inv in drafts:
        inv.checks = merge_checks(fresh[inv.id]["checks"], await reconcile_invoice(session, inv))
        if fresh[inv.id]["fee_cap"]:
            inv.calculation = {**(inv.calculation or {}), "fee_cap": fresh[inv.id]["fee_cap"]}
        blocks = [c["code"] for c in (inv.checks or []) if c["severity"] == "block"]
        if blocks and not all(b in acknowledged for b in blocks):
            inv.status = "held"
            counts["held"] += 1
            continue
        if blocks:
            inv.overrides = [{"code": b, "accepted_by": approved_by, "at": now.isoformat(), "reason": reason}
                             for b in blocks]
            counts["overridden"] += 1
        inv.invoice_number = await _next_number(session, run.firm_id, "INV", run.as_of)
        inv.status, inv.issued_at, inv.issued_by = "issued", now, approved_by
        await session.flush()
        counts["issued"] += 1
        issued_by_currency[inv.currency] += float(inv.amount)
        if post_debits:
            outcome = await post_debit(session, inv)
            if outcome["status"] == "posted":
                counts["debited"] += 1
            elif outcome["status"] in ("insufficient_cash", "no_authority"):
                counts[outcome["status"]] += 1

    run.status, run.approved_by, run.approved_at = "issued", approved_by, now
    run.summary = {**(run.summary or {}), "result": {**counts, "issued_by_currency": {
        k: round(v, 2) for k, v in issued_by_currency.items()},
        **gst.summed([i for i in drafts if i.status in ("issued", "debited")])}}
    await session.flush()
    return run.summary["result"]


def check_creditable(inv: Invoice) -> dict:
    """What crediting would refuse, and what it would put back in cash. Writes nothing."""
    if inv.kind != "invoice" or inv.status not in ("issued", "debited"):
        raise BillingError(f"A {inv.status} {inv.kind.replace('_', ' ')} cannot be credited.")
    paid = (inv.debit_detail or {}).get("accounts", []) if inv.debit_status == "posted" else []
    return {"returned": sum(float(_d(row["amount"])) for row in paid), "accounts": len(paid)}


async def check_not_reimbursed(session: AsyncSession, inv: Invoice) -> None:
    """Money already reimbursed on a bill would go back twice if it were then credited in full (B-511)."""
    paid = (await session.execute(select(FeeReimbursement.amount).where(
        FeeReimbursement.firm_id == inv.firm_id, FeeReimbursement.invoice_id == inv.id))).scalars().all()
    if paid:
        total = markets.money(float(sum(_d(a) for a in paid)), inv.currency, dp=2)
        raise BillingError(f"{total} is already recorded as reimbursed on {inv.invoice_number}: crediting it in full would return "
                           "that money twice.")


async def credit_invoice(session: AsyncSession, invoice: Invoice, *, reason: str, by: str, return_cash: bool = True) -> Invoice:
    """Offset an issued invoice in full. The invoice is kept; a credit note is added, and any
    cash taken for it is put back as its own entry - nothing is edited or deleted.

    `return_cash=False` is for ended fee terms only (`fee_terms.rebill`): what was taken stands against the bill raised
    again for the days that ran, and the rest goes back when a person records the repayment from its evidence."""
    inv = (await session.execute(
        select(Invoice).where(Invoice.id == invoice.id).with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one()
    check_creditable(inv)
    await check_not_reimbursed(session, inv)

    now = utcnow()
    today = await firm_time.today_of(session, inv.firm_id)   # the note is numbered and dated on the firm's day
    note = Invoice(
        firm_id=inv.firm_id, run_id=inv.run_id, kind="credit_note", credit_of_id=inv.id, status="issued",
        arrangement_id=inv.arrangement_id, mandate_id=inv.mandate_id, household_id=inv.household_id,
        mandate_name=inv.mandate_name, household_name=inv.household_name,
        period_start=inv.period_start, period_end=inv.period_end, amount=-_d(inv.amount), currency=inv.currency,
        calculation={"credit_of": inv.invoice_number, **gst.carried(inv)}, **gst.offset(inv), checks=[], issued_at=now, issued_by=by,
        credit_reason=reason, invoice_number=await _next_number(session, inv.firm_id, "CN", today),
    )
    session.add(note)
    await session.flush()

    if inv.debit_status == "posted" and return_cash:
        paid = (inv.debit_detail or {}).get("accounts", [])
        for row in paid:
            acc = await session.get(Account, uuid.UUID(row["account_id"]))
            if acc is None:
                continue
            acc.cash_balance = _d(acc.cash_balance) + _d(row["amount"])
            session.add(Transaction(
                firm_id=inv.firm_id, account_id=acc.id, instrument_id=None, txn_type="fee_credit",
                quantity=0, price=0, amount=_d(row["amount"]), trade_date=today,
                lineage={"invoice_id": str(inv.id), "credit_note_id": str(note.id),
                         "credit_note_number": note.invoice_number, "reason": reason},
            ))
        note.debit_status, note.debit_detail, note.debited_at = "posted", {"accounts": paid}, now
    inv.status = "credited"
    await session.flush()
    return note


async def credit_run(session: AsyncSession, run: BillingRun, *, reason: str, by: str) -> dict:
    invoices = (await session.execute(
        select(Invoice).where(Invoice.run_id == run.id, Invoice.kind == "invoice",
                              Invoice.status.in_(("issued", "debited")))
    )).scalars().all()
    notes = [await credit_invoice(session, i, reason=reason, by=by) for i in invoices]
    if run.status == "issued":
        run.status = "credited"
    await session.flush()
    return {"credit_notes": len(notes), "credited": round(sum(-float(n.amount) for n in notes), 2),
            **({"tax": round(sum(-float(n.tax_amount or 0) for n in notes), 2)} if any(n.tax_amount is not None for n in notes) else {})}
