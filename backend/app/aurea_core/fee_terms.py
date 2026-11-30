"""Fee terms changed, ended and refunded (B-510, L200-5 defect E17).

Terms used to be set only at onboarding: a cap hold said a person changes the agreement and nothing let them, ended terms
never had their last part billed, and a client who was leaving was still billed in advance.

  record     One person records a change or an end from the signed document: the day it takes effect (never in the future
             and never assumed), the document and their reason. Nothing changes yet.
  decide     A second person, who may approve billing, confirms it or declines it. Only then do the old terms end the day
             before the new ones start, or on the last day stated. An end or change is added and never edited.
  bill       The billing engine bills each day of a mandate once: the old terms to their last day, valued on the book as it
             stood then, and the new terms from the next (`billing._calculate`). Both go through a billing run and its gates.
  refund     A standing bill that runs past the last day is credited in full and the days that ran are billed again pro
             rata. What was taken stands against that bill; the rest is owed back. A bill that carried GST is billed again
             at its own rate and registration, and what stands, what is unexpired and what is owed back count the tax.
  repaid     A person records the money going back, from its evidence. The days since the terms ended are reported. No
             service level is set: none was given, so none is supplied.

An issued invoice is never edited. Nothing here sets a fee, works out a term or says the arrangement complies. The writes
here are shared by the conversation's tools; the page reads.
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import billing, billing_run, fee_file, fees as fees_core, firm_time, gst, markets
from app.core import decision_rights
from app.core.db import utcnow
from app.models.billing import BillingRun, FeeArrangement, Invoice
from app.models.enums import UserRole
from app.models.fee_terms import FeeRefund, FeeRepayment, FeeTermsChange
from app.models.graph import Account, Household, Mandate
from app.models.onboarding import FeeSchedule
from app.models.portfolio import Transaction
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.OPERATIONS, UserRole.BRANCH_LEADER})
CONFIRMERS = decision_rights.BILLING_APPROVERS                                     # operations, branch leader
DECLINERS = decision_rights.BILLING_APPROVERS | decision_rights.BILLING_VETO       # and compliance, which may only stop
METHODS = {"bank_transfer": "Bank transfer to the client", "cheque": "Cheque to the client",
           "to_account": "Back into the client's account here", "other": "Other, as the evidence states"}
MIN_TEXT = 5
CENT = Decimal("0.01")
REFUND_DAYS = "Days counted from the last day the terms ran. No time limit is set here."


class FeeTermsError(ValueError):
    """This cannot be done, with the reason."""


def _d(x) -> Decimal:
    return Decimal(str(x if x is not None else 0))


def _text(value, what: str) -> str:
    said = (value or "").strip()
    if len(said) < MIN_TEXT:
        raise FeeTermsError(what)
    return said[:300]


def _day(value, what: str, source: str = "the signed document") -> date:
    if isinstance(value, date):
        return value
    if value in (None, ""):
        raise FeeTermsError(f"Give {what}, from {source}. It is not assumed.")
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        raise FeeTermsError(f"Give {what} as YYYY-MM-DD.")


def _uuid(value, what: str) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError:
        raise FeeTermsError(f"Give the {what} from read_fee_terms.")


def _same(a: str | None, b: str | None) -> bool:
    return (a or "").strip().lower() == (b or "").strip().lower()


async def _mandate(session: AsyncSession, firm_id: uuid.UUID, mandate_id) -> Mandate:
    mandate = await session.get(Mandate, _uuid(mandate_id, "mandate"))
    if mandate is None or mandate.firm_id != firm_id:
        raise FeeTermsError("That mandate is not in this firm.")
    return mandate


async def _running(session: AsyncSession, mandate: Mandate) -> FeeArrangement:
    arr = (await session.execute(select(FeeArrangement).where(
        FeeArrangement.firm_id == mandate.firm_id, FeeArrangement.mandate_id == mandate.id,
        FeeArrangement.status == "active"))).scalars().first()
    if arr is None:
        raise FeeTermsError(f"No fee terms are running on {mandate.name}.")
    if not arr.is_confirmed:
        raise FeeTermsError(f"{mandate.name}'s fee terms are still waiting for their second person; they are confirmed before they change.")
    return arr


async def _waiting(session: AsyncSession, mandate: Mandate) -> FeeTermsChange | None:
    return (await session.execute(select(FeeTermsChange).where(
        FeeTermsChange.firm_id == mandate.firm_id, FeeTermsChange.mandate_id == mandate.id,
        FeeTermsChange.status == "waiting"))).scalars().first()


async def _household(session: AsyncSession, mandate: Mandate) -> Household | None:
    hid = (await billing._mandate_households(session, mandate.firm_id, [mandate])).get(mandate.id)
    return await session.get(Household, hid) if hid else None


async def _value(session: AsyncSession, mandate: Mandate) -> float:
    """What an AUA-mode fee of this mandate would be worked on today."""
    ids = [a for (a,) in (await session.execute(select(Account.id).where(
        Account.firm_id == mandate.firm_id, Account.mandate_id == mandate.id))).all()]
    firm = await session.get(Firm, mandate.firm_id)
    recorded = await fee_file.standing_convention(session, firm.id, "aua_basis")
    left_out = recorded is not None and recorded.basis == "securities_only" and mandate.id in await fee_file.aua_scope(
        session, firm, [mandate], firm_time.today(firm))
    key = "securities" if left_out else "value"
    return sum(v[key] for v in (await billing._valuations(session, mandate.firm_id, ids)).values())


# ── Unexpired fees ────────────────────────────────────────────────────────────

def pro_rata(amount, window: tuple[date, date], last_day: date) -> dict:
    """A bill's amount over the days it charges for, split at the last day the terms ran. The part that ran is rounded to
    the cent and the rest is what is left, so the two always add to the bill."""
    days = (window[1] - window[0]).days + 1
    ran = max(0, (min(window[1], last_day) - window[0]).days + 1)
    earned = (_d(amount) * ran / days).quantize(CENT, rounding=ROUND_HALF_UP)
    return {"days": days, "days_run": ran, "earned": earned, "unexpired": _d(amount) - earned}


def split(inv: Invoice, window: tuple[date, date], last_day: date) -> dict:
    """A bill split at the last day: the fee pro rata, and what that comes to with the tax the bill carries (gst.py). The
    tax on the days that ran is worked at the bill's own rate; the unexpired figure is what the bill asked for less what
    stands, so the two always add to it."""
    part = pro_rata(inv.amount, window, last_day)
    tax = None if inv.tax_rate is None else gst.tax_on(part["earned"], inv.tax_rate)
    charged, stands = gst.total(inv), part["earned"] + (tax or 0)
    return {**part, "earned_tax": tax, "charged_total": charged, "earned_total": stands, "unexpired_total": charged - stands}


async def _bills_past(session: AsyncSession, firm_id: uuid.UUID, arrangement_id: uuid.UUID, last_day: date) -> list[dict]:
    """The standing bills of these terms that charge for a day after `last_day`."""
    out = []
    for inv in (await session.execute(select(Invoice).where(
            Invoice.firm_id == firm_id, Invoice.arrangement_id == arrangement_id, Invoice.kind == "invoice",
            Invoice.status.in_(billing.STANDING)).order_by(Invoice.period_start, Invoice.invoice_number))).scalars().all():
        window = billing.covered_days(inv.period_start, inv.period_end, inv.calculation)
        if window and window[1] > last_day:
            out.append({"invoice": inv, "window": window, **split(inv, window, last_day)})
    return out


def _past_view(row: dict, last_day: date) -> dict:
    inv = row["invoice"]
    return {"invoice_id": str(inv.id), "number": inv.invoice_number, "mandate_id": str(inv.mandate_id) if inv.mandate_id else None,
            "mandate_name": inv.mandate_name, "household_name": inv.household_name, "currency": inv.currency,
            "from": row["window"][0].isoformat(), "to": row["window"][1].isoformat(), "last_day": last_day.isoformat(),
            "days": row["days"], "days_run": row["days_run"], "charged": float(row["charged_total"]), "earned": float(row["earned_total"]),
            "unexpired": float(row["unexpired_total"]), "includes_gst": inv.tax_amount is not None, "taken": inv.debit_status == "posted"}


async def _billed_through(session: AsyncSession, firm_id: uuid.UUID, mandate_id: uuid.UUID) -> date | None:
    windows = (await billing.standing_days(session, firm_id)).get(str(mandate_id), [])
    return max((hi for _, hi in windows), default=None)


# ── Recording a change or an end ──────────────────────────────────────────────

async def _recording(session: AsyncSession, firm_id: uuid.UUID, role, mandate_id) -> tuple[Mandate, FeeArrangement]:
    if role not in RECORDERS:
        raise FeeTermsError("Fee terms are recorded by an adviser, a paraplanner, operations or a branch leader, from the signed document.")
    mandate = await _mandate(session, firm_id, mandate_id)
    arr = await _running(session, mandate)
    if await _waiting(session, mandate) is not None:
        raise FeeTermsError(f"A change to {mandate.name}'s fee terms is already waiting for a second person. It is decided first.")
    return mandate, arr


async def _schedule(session: AsyncSession, firm_id: uuid.UUID, given) -> FeeSchedule:
    """A schedule of the firm's library, by its id or its code: a fee is selected, never typed."""
    rows = (await session.execute(select(FeeSchedule).where(FeeSchedule.firm_id == firm_id))).scalars().all()
    said = str(given).strip().lower()
    found = next((s for s in rows if str(s.id) == said or s.code.lower() == said), None)
    if found is None or not found.is_active:
        raise FeeTermsError("That is not a fee schedule in the firm's library. read_fee_terms lists them.")
    return found


def _terms_view(schedule: FeeSchedule | None, method: str, frequency: str, householding: bool) -> dict:
    return {"schedule_id": str(schedule.id) if schedule else None, "schedule_code": schedule.code if schedule else None,
            "schedule_name": schedule.name if schedule else None, "fee_type": schedule.fee_type if schedule else None,
            "currency": schedule.currency if schedule else None, "billing_method": method, "billing_frequency": frequency,
            "householding": householding}


async def prepare_change(session: AsyncSession, firm_id: uuid.UUID, role, *, mandate_id, effective_on=None, document=None,
                         reason=None, fee_schedule=None, billing_method=None, billing_frequency=None, householding=None) -> dict:
    """Every check a recorded change passes, nothing written."""
    mandate, arr = await _recording(session, firm_id, role, mandate_id)
    if mandate.exit_hold or not mandate.is_active:
        raise FeeTermsError(f"{mandate.name} is closed or its client is leaving: its fee terms are ended, not changed.")
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    day = _day(effective_on, "the first day of the new terms")
    if day > today:
        raise FeeTermsError("New terms are recorded from the day they take effect, not before it.")
    if day <= arr.effective_from:
        raise FeeTermsError(f"The new terms must start after the running ones did, on {arr.effective_from.isoformat()}.")
    old_schedule = await session.get(FeeSchedule, arr.fee_schedule_id)
    schedule = await _schedule(session, firm_id, fee_schedule) if fee_schedule not in (None, "") else old_schedule
    method = (billing_method or arr.billing_method).strip().lower()
    frequency = (billing_frequency or arr.billing_frequency).strip().lower()
    held = arr.householding if householding is None else bool(householding)
    if (schedule.id, method, frequency, held) == (arr.fee_schedule_id, arr.billing_method, arr.billing_frequency, arr.householding):
        raise FeeTermsError("Nothing differs from the running terms. Say what the signed document changes.")
    value = await _value(session, mandate)
    problems = [p for p in fees_core.validate(schedule, billing_method=method, billing_frequency=frequency, aum=value or None)
                if value > 0 or not p.startswith("No billable AUM")]
    if problems:
        raise FeeTermsError("These terms cannot be recorded: " + " ".join(problems))
    return {"kind": "change", "mandate": mandate, "arrangement": arr, "household": await _household(session, mandate),
            "effective_on": day, "old_ends": day - timedelta(days=1), "schedule": schedule, "method": method,
            "frequency": frequency, "householding": held, "document": _text(document, "Say which signed document this comes from and where it is filed."),
            "reason": _text(reason, "Say why the terms change, in your own words."),
            "before": _terms_view(old_schedule, arr.billing_method, arr.billing_frequency, arr.householding),
            "after": _terms_view(schedule, method, frequency, held), "value": value,
            "annual_before": fees_core.compute_annual_fee(old_schedule, value)["annual_fee"],
            "annual_after": fees_core.compute_annual_fee(schedule, value)["annual_fee"],
            "billed_through": await _billed_through(session, firm_id, mandate.id),
            "past": [_past_view(r, day - timedelta(days=1)) for r in await _bills_past(session, firm_id, arr.id, day - timedelta(days=1))]}


async def prepare_end(session: AsyncSession, firm_id: uuid.UUID, role, *, mandate_id, last_day=None, document=None, reason=None) -> dict:
    """Every check a recorded end passes, nothing written."""
    mandate, arr = await _recording(session, firm_id, role, mandate_id)
    firm = await session.get(Firm, firm_id)
    day = _day(last_day, "the last day of the terms")
    if day > firm_time.today(firm):
        raise FeeTermsError("An end is recorded once its last day has come, not before it.")
    if day < arr.effective_from:
        raise FeeTermsError(f"These terms started on {arr.effective_from.isoformat()}; they cannot end before that.")
    schedule = await session.get(FeeSchedule, arr.fee_schedule_id)
    through = await _billed_through(session, firm_id, mandate.id)
    return {"kind": "end", "mandate": mandate, "arrangement": arr, "household": await _household(session, mandate),
            "effective_on": day, "document": _text(document, "Say which signed document ends the terms and where it is filed."),
            "reason": _text(reason, "Say why the terms end, in your own words."),
            "before": _terms_view(schedule, arr.billing_method, arr.billing_frequency, arr.householding), "billed_through": through,
            "past": [_past_view(r, day) for r in await _bills_past(session, firm_id, arr.id, day)]}


async def record(session: AsyncSession, firm_id: uuid.UUID, role, *, kind: str, by: str, **terms) -> FeeTermsChange:
    """Keep what the signed document says, to wait for a second person. The running terms are untouched."""
    p = await (prepare_change if kind == "change" else prepare_end)(session, firm_id, role, **terms)
    row = FeeTermsChange(
        firm_id=firm_id, mandate_id=p["mandate"].id, arrangement_id=p["arrangement"].id, kind=kind, status="waiting",
        effective_on=p["effective_on"], document=p["document"], reason=p["reason"], recorded_by=by, recorded_at=utcnow(),
        **({"fee_schedule_id": p["schedule"].id, "billing_method": p["method"], "billing_frequency": p["frequency"],
            "householding": p["householding"]} if kind == "change" else {}))
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="fee_terms_recorded", actor=by, content={
        "change_id": str(row.id), "mandate_id": str(row.mandate_id), "kind": kind, "effective_on": row.effective_on.isoformat(),
        "document": row.document, "reason": row.reason})
    return row


# ── The second person ─────────────────────────────────────────────────────────

async def prepare_decision(session: AsyncSession, firm_id: uuid.UUID, role, *, by: str, change_id, decision=None, note=None) -> dict:
    change = await session.get(FeeTermsChange, _uuid(change_id, "waiting change's id"))
    if change is None or change.firm_id != firm_id:
        raise FeeTermsError("That change is not this firm's.")
    if change.status != "waiting":
        raise FeeTermsError(f"That change is already {change.status}.")
    said = str(decision or "").strip().lower()
    if said not in ("confirm", "decline"):
        raise FeeTermsError("The decision is confirm or decline.")
    mandate = await session.get(Mandate, change.mandate_id)
    if said == "confirm":
        if role not in CONFIRMERS:
            raise FeeTermsError("Fee terms are confirmed by operations or a branch leader.")
        if _same(by, change.recorded_by):
            raise FeeTermsError("A second person confirms: the one who recorded these terms may not also confirm them.")
        arr = await session.get(FeeArrangement, change.arrangement_id)
        if arr is None or arr.status != "active":
            raise FeeTermsError("The terms this was recorded against no longer run. Decline it and record it again.")
        if change.kind == "change":
            schedule = await session.get(FeeSchedule, change.fee_schedule_id)
            if schedule is None or not schedule.is_active:
                raise FeeTermsError("The fee schedule of the new terms is no longer in the library. Decline it and record it again.")
            if mandate.exit_hold or not mandate.is_active:
                raise FeeTermsError(f"{mandate.name} is closed or its client is leaving since this was recorded. Decline it and end the terms.")
    else:
        if role not in DECLINERS and not (role in RECORDERS and _same(by, change.recorded_by)):
            raise FeeTermsError("Operations, a branch leader or compliance declines it, or the person who recorded it withdraws it.")
        _text(note, "Say why it is declined.")
        arr = await session.get(FeeArrangement, change.arrangement_id)
    last_day = change.effective_on - timedelta(days=1) if change.kind == "change" else change.effective_on
    schedule = await session.get(FeeSchedule, change.fee_schedule_id) if change.fee_schedule_id else None
    old = await session.get(FeeSchedule, arr.fee_schedule_id) if arr is not None else None
    return {"change": change, "decision": said, "note": (note or "").strip()[:300] or None, "mandate": mandate, "arrangement": arr,
            "household": await _household(session, mandate), "last_day": last_day,
            "before": _terms_view(old, arr.billing_method, arr.billing_frequency, arr.householding) if arr is not None else None,
            "after": _terms_view(schedule, change.billing_method, change.billing_frequency, change.householding) if change.kind == "change" else None,
            "past": [_past_view(r, last_day) for r in await _bills_past(session, firm_id, change.arrangement_id, last_day)]}


async def decide(session: AsyncSession, firm_id: uuid.UUID, role, *, by: str, change_id, decision=None, note=None) -> dict:
    """Once only: the change is locked and its status re-read. Confirming ends the old terms, and for a change starts the
    new ones. It writes no invoice and moves no cash."""
    wanted = _uuid(change_id, "waiting change's id")
    await session.execute(select(FeeTermsChange).where(FeeTermsChange.id == wanted).with_for_update()
                          .execution_options(populate_existing=True))
    p = await prepare_decision(session, firm_id, role, by=by, change_id=wanted, decision=decision, note=note)
    change, arr, mandate = p["change"], p["arrangement"], p["mandate"]
    now = utcnow()
    change.decided_by, change.decided_at, change.decision_note = by, now, p["note"]
    if p["decision"] == "decline":
        change.status = "declined"
    else:
        firm = await session.get(Firm, firm_id)
        if change.kind == "change":
            new = await billing.activate_arrangement(
                session, firm_id=firm_id, mandate=mandate, fee_schedule_id=change.fee_schedule_id,
                billing_method=change.billing_method, billing_frequency=change.billing_frequency, householding=bool(change.householding),
                effective_from=change.effective_on, set_by=change.recorded_by, set_at=change.recorded_at, confirmed_by=by,
                confirmed_at=now, source="manual", notes=f"Changed from: {change.document}")
            new.replaces_id, new.replaced_on = arr.id, firm_time.today(firm)
            change.new_arrangement_id = new.id
        else:
            arr.status, arr.ended_on = "ended", change.effective_on
            mandate.fee_schedule_id = None           # the client's fee panel reads the schedule off the mandate: none runs now
        arr.end_document, arr.end_reason = change.document, change.reason
        change.status = "confirmed"
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type=f"fee_terms_{change.status}", actor=by, content={
        "change_id": str(change.id), "mandate_id": str(change.mandate_id), "kind": change.kind,
        "effective_on": change.effective_on.isoformat(), "recorded_by": change.recorded_by, "note": p["note"]})
    return p


# ── Full credit and rebill pro rata ───────────────────────────────────────────

async def prepare_rebill(session: AsyncSession, firm_id: uuid.UUID, role, *, invoice_id) -> dict:
    if role not in CONFIRMERS:
        raise FeeTermsError("Crediting a bill returns money, so only operations or a branch leader may do it.")
    inv = await session.get(Invoice, _uuid(invoice_id, "bill's id"))
    if inv is None or inv.firm_id != firm_id:
        raise FeeTermsError("That bill is not this firm's.")
    if inv.kind != "invoice" or inv.status not in billing.STANDING:
        raise FeeTermsError(f"A {inv.status} {inv.kind.replace('_', ' ')} is not billed again.")
    arr = await session.get(FeeArrangement, inv.arrangement_id) if inv.arrangement_id else None
    if arr is None or arr.status != "ended" or not (arr.end_document and arr.ended_on):
        raise FeeTermsError("The fee terms this bill was raised on have not been ended from a signed document. End or change them first.")
    window = billing.covered_days(inv.period_start, inv.period_end, inv.calculation)
    if window is None or window[1] <= arr.ended_on:
        raise FeeTermsError(f"This bill charges for no day after {arr.ended_on.isoformat()}, so nothing of it is unexpired.")
    part = split(inv, window, arr.ended_on)
    taken = inv.debit_status == "posted"
    return {"invoice": inv, "arrangement": arr, "window": window, "taken": taken, "refund": part["unexpired_total"] if taken else Decimal(0),
            **part}


def _split_accounts(paid: list[dict], amount: Decimal) -> list[dict]:
    """The part of what was taken that stands against the bill raised again, account by account."""
    out, left = [], amount
    for row in paid:
        part = min(_d(row["amount"]), left)
        if part > 0:
            out.append({"account_id": row["account_id"], "amount": float(part)})
            left -= part
    return out


async def rebill(session: AsyncSession, firm_id: uuid.UUID, role, *, by: str, invoice_id) -> dict:
    """Credit the bill in full, bill the days the terms ran, and record what is owed back. The original is never edited.
    Cash already taken stands against the new bill and nothing is returned here; a bill never paid is taken, if at all, by
    the same debit as any issued bill (the client's authority and the cash, read now)."""
    wanted = _uuid(invoice_id, "bill's id")
    await session.execute(select(Invoice).where(Invoice.id == wanted).with_for_update().execution_options(populate_existing=True))
    p = await prepare_rebill(session, firm_id, role, invoice_id=wanted)
    inv, arr = p["invoice"], p["arrangement"]
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    paid = list((inv.debit_detail or {}).get("accounts", [])) if p["taken"] else []
    taken_at = inv.debited_at
    reason = f"Fee terms ended on {arr.ended_on.isoformat()}: credited in full and the days they ran billed again pro rata."
    note = await billing_run.credit_invoice(session, inv, reason=reason, by=by, return_cash=False)
    again = None
    if p["earned"] > 0:
        now = utcnow()
        tax = {} if p["earned_tax"] is None else {"tax_by_currency": {inv.currency: float(p["earned_tax"])}}
        run = BillingRun(firm_id=firm_id, as_of=today, status="issued", trigger="fee_terms", approved_by=by, approved_at=now,
                         summary={"invoices": 1, "result": {"issued": 1, "issued_by_currency": {inv.currency: float(p["earned"])}, **tax}})
        session.add(run)
        await session.flush()
        calc = {**(inv.calculation or {}), "covered_from": p["window"][0].isoformat(), "covered_to": arr.ended_on.isoformat(),
                "period_fraction": round(p["days_run"] / ((inv.period_end - inv.period_start).days + 1), 6),
                "amount": float(p["earned"]), "final_part": True, "terms_ended_on": arr.ended_on.isoformat(),
                "pro_rata_of": inv.invoice_number, "days_billed": p["days"], "days_run": p["days_run"]}
        calc.pop("fee_cap", None)
        again = Invoice(
            firm_id=firm_id, run_id=run.id, kind="invoice", status="issued", arrangement_id=arr.id, mandate_id=inv.mandate_id,
            household_id=inv.household_id, mandate_name=inv.mandate_name, household_name=inv.household_name,
            period_start=inv.period_start, period_end=inv.period_end, amount=p["earned"], currency=inv.currency, calculation=calc,
            # The bill's own rate and registration (in `calc`), never today's: it is the same supply, for fewer days (B-506).
            tax_rate=inv.tax_rate, tax_amount=p["earned_tax"],
            checks=[{"code": "pro_rata_rebill", "severity": "info",
                     "detail": f"{p['days_run']} of the {p['days']} days of {inv.invoice_number}, billed again."}],
            overrides=list(inv.overrides or []), issued_at=now, issued_by=by,
            invoice_number=await billing_run._next_number(session, firm_id, "INV", today))
        session.add(again)
        await session.flush()
        await fee_file.copy_snapshot(session, inv, again)
        if p["taken"]:
            again.status, again.debit_status, again.debited_at = "debited", "posted", taken_at
            again.debit_detail = {"accounts": _split_accounts(paid, gst.total(again)), "set_off_from": inv.invoice_number}
        else:
            await billing_run.post_debit(session, again)
    refund = None
    if p["refund"] > 0:
        refund = FeeRefund(
            firm_id=firm_id, mandate_id=inv.mandate_id, household_id=inv.household_id, mandate_name=inv.mandate_name,
            household_name=inv.household_name, invoice_id=inv.id, credit_note_id=note.id, rebill_id=again.id if again else None,
            currency=inv.currency, charged=p["charged_total"], earned=p["earned_total"], due=p["refund"], terms_ended_on=arr.ended_on,
            taken_on=firm_time.today(firm, taken_at) if taken_at else today, status="outstanding", raised_by=by)
        session.add(refund)
    note.debit_detail = {"set_off": again.invoice_number if again else None, "refund_due": float(p["refund"])}
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="fee_rebilled_pro_rata", actor=by, content={
        "invoice": inv.invoice_number, "credit_note": note.invoice_number, "rebill": again.invoice_number if again else None,
        "charged": float(p["charged_total"]), "earned": float(p["earned_total"]), "refund_due": float(p["refund"]),
        "last_day": arr.ended_on.isoformat()})
    return {"invoice": inv, "credit_note": note, "rebill": again, "refund": refund, **{k: p[k] for k in ("days", "days_run", "earned")}}


# ── The money going back ──────────────────────────────────────────────────────

async def _repayments(session: AsyncSession, firm_id: uuid.UUID, refund_ids: list) -> dict:
    out: dict = {}
    if refund_ids:
        for r in (await session.execute(select(FeeRepayment).where(
                FeeRepayment.firm_id == firm_id, FeeRepayment.refund_id.in_(refund_ids))
                .order_by(FeeRepayment.repaid_on, FeeRepayment.created_at))).scalars().all():
            out.setdefault(r.refund_id, []).append(r)
    return out


async def prepare_repayment(session: AsyncSession, firm_id: uuid.UUID, role, *, refund_id, amount=None, repaid_on=None, method=None,
                            evidence=None, account_id=None) -> dict:
    if role not in CONFIRMERS:
        raise FeeTermsError("A repayment is recorded by operations or a branch leader, from its evidence.")
    refund = await session.get(FeeRefund, _uuid(refund_id, "refund's id"))
    if refund is None or refund.firm_id != firm_id:
        raise FeeTermsError("That refund is not this firm's.")
    already = sum((_d(r.amount) for r in (await _repayments(session, firm_id, [refund.id])).get(refund.id, [])), Decimal(0))
    outstanding = _d(refund.due) - already
    if outstanding <= 0:
        raise FeeTermsError("That refund is already recorded as repaid in full.")
    try:
        paid = Decimal(str(amount)).quantize(CENT, rounding=ROUND_HALF_UP)
    except Exception:
        raise FeeTermsError("Give the amount repaid, as the evidence states it.")
    if not paid.is_finite() or paid <= 0:
        raise FeeTermsError("Give the amount repaid, as the evidence states it.")
    if paid > outstanding:
        raise FeeTermsError(f"{markets.money(paid, refund.currency, dp=2)} is more than the {markets.money(outstanding, refund.currency, dp=2)} outstanding.")
    firm = await session.get(Firm, firm_id)
    day = _day(repaid_on, "the day it was repaid", "the evidence")
    if day > firm_time.today(firm):
        raise FeeTermsError("A repayment is recorded once it has happened.")
    if day < refund.taken_on:
        raise FeeTermsError(f"The fee was taken on {refund.taken_on.isoformat()}; it cannot have been repaid before that.")
    how = str(method or "").strip().lower()
    if how not in METHODS:
        raise FeeTermsError(f"How it went back is one of {', '.join(METHODS)}.")
    account = None
    if how == "to_account":
        account = await session.get(Account, _uuid(account_id, "account's id")) if account_id else None
        if account is None or account.firm_id != firm_id or account.mandate_id != refund.mandate_id:
            raise FeeTermsError("Say which of this mandate's accounts it went back into (account_id).")
        if account.status == "closed":
            raise FeeTermsError(f"{account.name} is closed. Record how the client was paid instead.")
    elif account_id:
        raise FeeTermsError("An account is named only where the money went back into it (to_account).")
    return {"refund": refund, "amount": paid, "outstanding": outstanding, "left": outstanding - paid, "repaid_on": day, "method": how,
            "account": account, "evidence": _text(evidence, "Say what shows it was repaid (the bank advice or the statement) and where it is filed.")}


async def record_repayment(session: AsyncSession, firm_id: uuid.UUID, role, *, by: str, **terms) -> dict:
    """Record the money going back. Only where it went into the client's account here is the book's cash raised, as its own entry."""
    if terms.get("refund_id"):
        await session.execute(select(FeeRefund).where(FeeRefund.id == _uuid(terms["refund_id"], "refund's id")).with_for_update()
                              .execution_options(populate_existing=True))
    p = await prepare_repayment(session, firm_id, role, **terms)
    refund, account = p["refund"], p["account"]
    row = FeeRepayment(firm_id=firm_id, refund_id=refund.id, amount=p["amount"], repaid_on=p["repaid_on"], method=p["method"],
                       account_id=account.id if account else None, evidence=p["evidence"], recorded_by=by, created_at=utcnow())
    session.add(row)
    if account is not None:
        original = await session.get(Invoice, refund.invoice_id)
        account.cash_balance = _d(account.cash_balance) + p["amount"]
        session.add(Transaction(
            firm_id=firm_id, account_id=account.id, instrument_id=None, txn_type="fee_credit", quantity=0, price=0, amount=p["amount"],
            trade_date=p["repaid_on"], lineage={"fee_refund_id": str(refund.id), "invoice_id": str(refund.invoice_id),
                                                "invoice_number": original.invoice_number if original else None, "evidence": p["evidence"]}))
    if p["left"] <= 0:
        refund.status = "repaid"
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="fee_refund_repaid", actor=by, content={
        "refund_id": str(refund.id), "amount": float(p["amount"]), "outstanding": float(p["left"]), "repaid_on": p["repaid_on"].isoformat(),
        "method": p["method"], "evidence": p["evidence"]})
    return p


# ── Reading ───────────────────────────────────────────────────────────────────

async def refunds(session: AsyncSession, firm_id: uuid.UUID, mandate_ids: set | None = None) -> list[dict]:
    rows = (await session.execute(select(FeeRefund).where(FeeRefund.firm_id == firm_id)
                                  .order_by(FeeRefund.status, FeeRefund.terms_ended_on))).scalars().all()
    rows = [r for r in rows if mandate_ids is None or r.mandate_id in mandate_ids]
    if not rows:
        return []
    paid = await _repayments(session, firm_id, [r.id for r in rows])
    ids = [i for r in rows for i in (r.invoice_id, r.credit_note_id, r.rebill_id) if i]
    found = (await session.execute(select(Invoice.id, Invoice.invoice_number, Invoice.tax_amount).where(
        Invoice.firm_id == firm_id, Invoice.id.in_(ids)))).all()
    numbers = {i: number for i, number, _ in found}
    taxed = {i for i, _, tax in found if tax is not None}
    today = await firm_time.today_of(session, firm_id)
    out = []
    for r in rows:
        mine = paid.get(r.id, [])
        repaid = sum((_d(x.amount) for x in mine), Decimal(0))
        outstanding = _d(r.due) - repaid
        until = max(x.repaid_on for x in mine) if outstanding <= 0 and mine else today
        out.append({
            "refund_id": str(r.id), "mandate_id": str(r.mandate_id) if r.mandate_id else None, "mandate_name": r.mandate_name,
            "household_id": str(r.household_id) if r.household_id else None, "household_name": r.household_name,
            "invoice_number": numbers.get(r.invoice_id), "credit_note_number": numbers.get(r.credit_note_id),
            "rebill_number": numbers.get(r.rebill_id), "currency": r.currency, "charged": float(r.charged), "earned": float(r.earned),
            "due": float(r.due), "repaid": float(repaid), "outstanding": float(outstanding), "includes_gst": r.invoice_id in taxed,
            "state": "repaid" if outstanding <= 0 else "outstanding", "terms_ended_on": r.terms_ended_on.isoformat(),
            "days": (until - r.terms_ended_on).days,
            "repayments": [{"amount": float(x.amount), "repaid_on": x.repaid_on.isoformat(), "method": x.method,
                            "evidence": x.evidence, "recorded_by": x.recorded_by} for x in mine]})
    return out


async def unexpired(session: AsyncSession, firm_id: uuid.UUID, mandate_ids: set | None = None) -> list[dict]:
    """Every standing bill of ended terms that charges for a day after their last: to be credited and billed again."""
    arrangements = (await session.execute(select(FeeArrangement).where(
        FeeArrangement.firm_id == firm_id, FeeArrangement.status == "ended", FeeArrangement.end_document.is_not(None),
        FeeArrangement.ended_on.is_not(None)))).scalars().all()
    out = []
    for arr in arrangements:
        if mandate_ids is None or arr.mandate_id in mandate_ids:
            out.extend(_past_view(r, arr.ended_on) for r in await _bills_past(session, firm_id, arr.id, arr.ended_on))
    return sorted(out, key=lambda r: (r["household_name"] or "", r["mandate_name"], r["from"]))


async def final_parts(session: AsyncSession, firm_id: uuid.UUID, mandate_ids: set | None = None) -> list[dict]:
    """The last parts of ended terms that no standing bill covers yet: what the next billing run drafts."""
    today = await firm_time.today_of(session, firm_id)
    drafted = {(str(a), s) for a, s in (await session.execute(select(Invoice.arrangement_id, Invoice.period_start).where(
        Invoice.firm_id == firm_id, Invoice.status.in_(("draft", "held"))))).all()}
    days = await billing.standing_days(session, firm_id)
    out = []
    for e in await billing.bills_as_of(session, firm_id, as_of=today):
        if not e["final_part"] or billing.entry_billed(e, days) or (mandate_ids is not None and uuid.UUID(e["mandate_id"]) not in mandate_ids):
            continue
        # Days shared with a standing bill wait for it to be credited and billed again.
        shared = any(billing.overlaps((date.fromisoformat(e["covered_from"]), date.fromisoformat(e["covered_to"])), w)
                     for w in days.get(e["mandate_id"], []))
        out.append({"mandate_id": e["mandate_id"], "mandate_name": e["mandate_name"], "household_name": e["household_name"],
                    "from": e["covered_from"], "to": e["covered_to"], "amount": e["amount"], "currency": e["currency"],
                    "valued_on": e["valuation"]["basis_date"], "checks": [c for c in e["checks"] if c["severity"] == "block"],
                    "state": "waits for a credit" if shared else
                             "on a draft or held bill" if (e["arrangement_id"], date.fromisoformat(e["period_start"])) in drafted
                             else "not drafted"})
    return sorted(out, key=lambda r: (r["household_name"] or "", r["mandate_name"], r["from"]))


def _arrangement_view(a: FeeArrangement, schedules: dict) -> dict:
    return {"arrangement_id": str(a.id), "status": a.status,
            **_terms_view(schedules.get(a.fee_schedule_id), a.billing_method, a.billing_frequency, a.householding),
            "effective_from": a.effective_from.isoformat(), "ended_on": a.ended_on.isoformat() if a.ended_on else None,
            "end_document": a.end_document, "end_reason": a.end_reason, "recorded_by": a.set_by, "confirmed_by": a.confirmed_by}


async def view(session: AsyncSession, firm_id: uuid.UUID, *, household_id=None) -> dict:
    """Each mandate's terms, what waits for a second person, what is to be billed again or for the last time, and refunds."""
    household = None
    if household_id not in (None, ""):
        household = await session.get(Household, _uuid(household_id, "household"))
        if household is None or household.firm_id != firm_id:
            raise FeeTermsError("That household is not in this firm.")
    mandates = (await session.execute(select(Mandate).where(Mandate.firm_id == firm_id).order_by(Mandate.name))).scalars().all()
    home = await billing._mandate_households(session, firm_id, list(mandates))
    if household is not None:
        mandates = [m for m in mandates if home.get(m.id) == household.id]
    ids = {m.id for m in mandates}
    names = {h.id: h.name for h in (await session.execute(select(Household).where(Household.firm_id == firm_id))).scalars().all()}
    schedules = {s.id: s for s in (await session.execute(select(FeeSchedule).where(FeeSchedule.firm_id == firm_id))).scalars().all()}
    terms: dict = {}
    for a in (await session.execute(select(FeeArrangement).where(FeeArrangement.firm_id == firm_id)
                                    .order_by(FeeArrangement.effective_from))).scalars().all():
        terms.setdefault(a.mandate_id, []).append(a)
    changes = [c for c in (await session.execute(select(FeeTermsChange).where(FeeTermsChange.firm_id == firm_id)
               .order_by(FeeTermsChange.recorded_at))).scalars().all() if c.mandate_id in ids]
    by_id = {m.id: m for m in mandates}
    rows = []
    for m in mandates:
        mine = terms.get(m.id)
        if not mine:
            continue
        running = next((a for a in mine if a.status == "active"), None)
        rows.append({"mandate_id": str(m.id), "mandate_name": m.name, "household_id": str(home[m.id]) if home.get(m.id) else None,
                     "household_name": names.get(home.get(m.id)), "leaving": m.exit_hold, "closed": not m.is_active,
                     "running": _arrangement_view(running, schedules) if running else None,
                     "ended": [_arrangement_view(a, schedules) for a in mine if a.status == "ended"]})
    rows.sort(key=lambda r: (r["household_name"] or "", r["mandate_name"]))

    def change_view(c: FeeTermsChange) -> dict:
        m = by_id[c.mandate_id]
        return {"change_id": str(c.id), "kind": c.kind, "status": c.status, "mandate_id": str(c.mandate_id), "mandate_name": m.name,
                "household_name": names.get(home.get(m.id)), "effective_on": c.effective_on.isoformat(),
                "after": _terms_view(schedules.get(c.fee_schedule_id), c.billing_method, c.billing_frequency, c.householding)
                if c.kind == "change" else None,
                "document": c.document, "reason": c.reason, "recorded_by": c.recorded_by, "decided_by": c.decided_by,
                "decision_note": c.decision_note}

    scope = ids if household is not None else None
    owed = await refunds(session, firm_id, scope)
    return {
        "scope": "household" if household is not None else "firm", "household_id": str(household.id) if household else None,
        "household_name": household.name if household else None, "as_of": (await firm_time.today_of(session, firm_id)).isoformat(),
        "mandates": rows, "waiting": [change_view(c) for c in changes if c.status == "waiting"],
        "decided": [change_view(c) for c in changes if c.status != "waiting"][-10:],
        "unexpired": await unexpired(session, firm_id, scope), "final_parts": await final_parts(session, firm_id, scope),
        "refunds": owed, "refund_days": REFUND_DAYS,
        "schedules": [{"schedule_id": str(s.id), "code": s.code, "name": s.name, "fee_type": s.fee_type, "currency": s.currency}
                      for s in sorted(schedules.values(), key=lambda s: s.code) if s.is_active],
    }


async def open_items(session: AsyncSession, firm_id: uuid.UUID) -> dict:
    """The counts a billing officer reads beside the bills."""
    waiting = (await session.execute(select(FeeTermsChange.id).where(
        FeeTermsChange.firm_id == firm_id, FeeTermsChange.status == "waiting"))).all()
    return {"waiting": len(waiting), "to_rebill": len(await unexpired(session, firm_id)),
            "refunds_outstanding": sum(1 for r in await refunds(session, firm_id) if r["state"] == "outstanding")}


async def for_mandates(session: AsyncSession, firm_id: uuid.UUID, mandate_ids: list[uuid.UUID]) -> dict:
    """What a departure or an estate still has open on its fees."""
    if not mandate_ids:
        return {"running": 0, "refunds_outstanding": 0}
    running = (await session.execute(select(FeeArrangement.id).where(
        FeeArrangement.firm_id == firm_id, FeeArrangement.mandate_id.in_(mandate_ids), FeeArrangement.status == "active"))).all()
    owed = await refunds(session, firm_id, set(mandate_ids))
    return {"running": len(running), "refunds_outstanding": sum(1 for r in owed if r["state"] == "outstanding")}
