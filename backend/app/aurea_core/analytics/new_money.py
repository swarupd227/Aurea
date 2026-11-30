"""Net new money over a stated period, from the money movements on file (B-504).

This replaces "net new assets" worked as every buy less every sale, which counted trading as new money. A trade, a
dividend, a corporate action and a fee are not new money and are never read here.

What is read:
  - money in: a deposit a person recorded from the custodian's credit (`money_in`), and a deposit or contribution on
    the activity ledger that is not the same one;
  - deposits returned: a recorded deposit's return;
  - payments out: a withdrawal on the ledger, which is what a paid cash request writes;
  - transfers in and out: transfers on the ledger, and a transfer into the firm whose receipt is in its file
    (`transfer_file`), at the amount recorded for it.

A movement between two of the firm's own accounts is neither. A transfer with no value is listed and left out of the
sum, never read as nothing. A movement in another currency is counted and left out. With nothing recorded in the
period the figure is None: no record does not mean no money moved. Nothing here writes."""
from __future__ import annotations

import uuid
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core.billing import _mandate_households
from app.foundation import owners as foundation_owners
from app.models.graph import Account, Household, Mandate
from app.models.money_in import IncomingDeposit
from app.models.onboarding import OnboardingCase, TransferRequest
from app.models.portfolio import Instrument, Transaction
from app.models.tenant import Firm
from app.models.transfer_file import TransferFileEntry

_IN = ("deposit", "contribution", "transfer_in")
_OUT = ("withdrawal", "transfer_out")
KINDS = ("money_in", "returned", "payments_out", "transfers_in", "transfers_out")
_SIGN = {"money_in": 1, "returned": -1, "payments_out": -1, "transfers_in": 1, "transfers_out": -1}
# One movement recorded twice (by a person, and again by the ledger or the transfer file) is the same amount a few days apart.
_SAME_DAYS = 3


def _empty(frm: date, to: date, currency: str, reason: str) -> dict:
    return {"from": frm.isoformat(), "to": to.isoformat(), "currency": currency, "net": None,
            **{k: None for k in KINDS}, "movements": 0, "unvalued": [], "other_currency": 0, "not_assessed": reason}


def _same(a: float, a_on: date, b: float, b_on: date) -> bool:
    return abs(a - b) < 0.005 and abs((a_on - b_on).days) <= _SAME_DAYS


async def compute(session: AsyncSession, firm: Firm, frm: date, to: date) -> dict:
    base = (firm.base_currency or "INR").upper()
    # A source that keeps no activity, or less of it than the period, cannot say what moved (the Foundation).
    lacks = foundation_owners.lacks(firm, "transactions_days")
    if lacks:
        return _empty(frm, to, base, lacks)
    if not foundation_owners.is_native(firm, foundation_owners.CAPABILITY_DOMAIN["transactions_days"]):
        days = foundation_owners.capability(firm, "transactions_days")
        if isinstance(days, int) and not isinstance(days, bool) and days < (to - frm).days + 1:
            return _empty(frm, to, base, f"Not assessed: the activity source supplies {days} days, less than the period.")

    accounts = {a.id: a for a in (await session.execute(select(Account).where(Account.firm_id == firm.id))).scalars().all()}
    mandates = (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id))).scalars().all()
    owners = await _mandate_households(session, firm.id, list(mandates))
    household_of = {a.id: owners.get(a.mandate_id) for a in accounts.values()}
    since = frm - timedelta(days=_SAME_DAYS)
    deposits = (await session.execute(select(IncomingDeposit).where(IncomingDeposit.firm_id == firm.id))).scalars().all()
    txns = [t for t in (await session.execute(select(Transaction).where(
        Transaction.firm_id == firm.id, Transaction.trade_date >= since, Transaction.trade_date <= to))).scalars().all()
        if str(t.txn_type).lower() in _IN + _OUT]
    symbols = {i.id: i.symbol for i in (await session.execute(
        select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all()}
    names = {h.id: h.name for h in (await session.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}

    moves: list[dict] = []
    unvalued: list[dict] = []
    other: list = []

    def add(kind: str, amount: float, on: date, account_id=None, household_id=None) -> None:
        if not frm <= on <= to:
            return
        account = accounts.get(account_id)
        if account is not None and (account.currency or base).upper() != base:
            other.append(account_id)
            return
        moves.append({"kind": kind, "amount": amount, "on": on, "household": household_id or household_of.get(account_id)})

    for d in deposits:
        add("money_in", float(d.amount), d.received_on, d.account_id)
        if d.returned_on:
            add("returned", float(d.amount), d.returned_on, d.account_id)

    # A transfer between two of the firm's accounts writes both sides: neither is new money.
    internal: set = set()
    arrived = [t for t in txns if str(t.txn_type).lower() == "transfer_in" and (t.lineage or {}).get("exit_id")]
    for t in arrived:
        pair = next((o for o in txns if o.id not in internal and str(o.txn_type).lower() == "transfer_out"
                     and (o.lineage or {}).get("exit_id") == t.lineage["exit_id"] and o.trade_date == t.trade_date
                     and o.instrument_id == t.instrument_id and abs(float(o.amount or 0) - float(t.amount or 0)) < 0.005
                     and abs(float(o.quantity or 0) - float(t.quantity or 0)) < 1e-6), None)
        if pair is not None:
            internal |= {t.id, pair.id}

    matched_in: set = set()
    matched_return: set = set()
    ledger_in: list[tuple] = []      # (household, amount, day) of what the ledger already counted as arriving
    for t in sorted(txns, key=lambda t: (t.trade_date, str(t.id))):
        if t.id in internal:
            continue
        kind, amount = str(t.txn_type).lower(), abs(float(t.amount or 0))
        if kind in _IN:
            twin = next((d for d in deposits if d.id not in matched_in and d.account_id == t.account_id
                         and _same(float(d.amount), d.received_on, amount, t.trade_date)), None)
            if twin is not None and t.instrument_id is None:
                matched_in.add(twin.id)
                ledger_in.append((household_of.get(t.account_id), amount, t.trade_date))
                continue
        if kind == "withdrawal" and not (t.lineage or {}).get("request_id"):
            twin = next((d for d in deposits if d.returned_on and d.id not in matched_return and d.account_id == t.account_id
                         and _same(float(d.amount), d.returned_on, amount, t.trade_date)), None)
            if twin is not None:
                matched_return.add(twin.id)
                continue
        bucket = ("transfers_in" if kind == "transfer_in" else "money_in" if kind in _IN
                  else "payments_out" if kind == "withdrawal" else "transfers_out")
        if amount <= 0:
            if t.instrument_id is not None and frm <= t.trade_date <= to:
                unvalued.append({"on": t.trade_date.isoformat(), "kind": bucket, "what": symbols.get(t.instrument_id),
                                 "household": names.get(household_of.get(t.account_id))})
            continue
        if kind in _IN:
            ledger_in.append((household_of.get(t.account_id), amount, t.trade_date))
        add(bucket, amount, t.trade_date, t.account_id)

    # Transfers into the firm whose receipt is in the file, from its document.
    received: dict = {}
    for e in (await session.execute(select(TransferFileEntry).where(
            TransferFileEntry.firm_id == firm.id, TransferFileEntry.kind == "received"))).scalars().all():
        if e.transfer_id not in received or e.on > received[e.transfer_id].on:
            received[e.transfer_id] = e
    if received:
        transfers = (await session.execute(select(TransferRequest).where(
            TransferRequest.firm_id == firm.id, TransferRequest.id.in_(list(received))))).scalars().all()
        cases = {c.id: c for c in (await session.execute(select(OnboardingCase).where(OnboardingCase.firm_id == firm.id))).scalars().all()}
        recorded = [(household_of.get(d.account_id), float(d.amount), d.received_on) for d in deposits]
        used_ledger: set = set()
        used_deposit: set = set()
        for t in sorted(transfers, key=lambda t: str(t.id)):
            if t.direction != "in":
                continue
            on = received[t.id].on
            case = cases.get(t.case_id)
            raw = ((case.materialized or {}) if case else {}).get("household_id")
            household = uuid.UUID(str(raw)) if raw else None
            if t.amount is None or float(t.amount) <= 0:
                if frm <= on <= to:
                    unvalued.append({"on": on.isoformat(), "kind": "transfers_in", "what": t.asset_description,
                                     "household": names.get(household) or (case.prospect_name if case else None)})
                continue
            amount = float(t.amount)
            twice = False
            for rows, used in ((ledger_in, used_ledger), (recorded, used_deposit)):
                i = next((i for i, (h, a, d) in enumerate(rows)
                          if i not in used and household and h == household and _same(a, d, amount, on)), None)
                if i is not None:
                    used.add(i)
                    twice = True
                    break
            if not twice:
                add("transfers_in", amount, on, household_id=household)

    if not moves and not unvalued:
        out = _empty(frm, to, base, "Not assessed: no money in, payment out or transfer is on file for the period.")
        out["other_currency"] = len(other)
        return out
    totals = {k: round(sum(m["amount"] for m in moves if m["kind"] == k), 2) for k in KINDS}
    return {
        "from": frm.isoformat(), "to": to.isoformat(), "currency": base,
        "net": round(sum(_SIGN[k] * v for k, v in totals.items()), 2) if moves else None,
        **{k: (v if moves else None) for k, v in totals.items()},
        "movements": len(moves), "unvalued": unvalued, "other_currency": len(other),
        "not_assessed": None if moves else "Not assessed: what moved has no value on file.",
    }
