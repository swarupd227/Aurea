"""Net of fees, and realised tax beside the return (B-508, L200-5 India sections 2 and 7).

`after_costs` is the one reading: the household's performance card and the conversation show it, and the quarterly
client pack (B-512) reads it. Its three parts:

  returns  the household's money-weighted and time-weighted figures **gross** (as `return_measures.py` gives them) and
           **net of fees**, over the same window, and the points between them.
  fees     every fee that left the household's cash, each once, less whatever came back on it: a credit, a refund after
           terms ended, a reimbursement, into an account here or paid to the client. A bill is not counted until money
           is taken for it; one issued and not taken is listed apart. Any GST charged is inside the fee and is said.
  tax      for an Indian household, each taxpayer alone for one tax year: gains realised by holding class, the
           exemption used and an estimate of the tax, from the same lots and set-off the tax engine reads. Nothing is
           netted across a family and there is no family total.

**Which fees a net figure takes off.** Those taken after the window's first day and up to its last, less what came back
on them whenever it did. A credit inside the window counts on its own day; a later one reduces the fee on the fee's day.
A refund of a fee taken before the window is not this window's money. So a net figure is never above the gross one, and
with no fee it is the gross one. Money paid back as interest is not a fee returned and is not counted.

Fees are paid from cash and the return is measured on securities, so a net figure reads each fee as money the holdings
had to pay for. Other expenses (brokerage, transaction taxes, custody) are not taken off. Estimates only. Nothing here
writes.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import (firm_time, gain_budget, gst, harvest_guard, law_figures, markets, performance,
                            return_measures, tax_india, tax_india_full)
from app.models.billing import Invoice
from app.models.fee_review import FeeReimbursement
from app.models.fee_terms import FeeRefund, FeeRepayment
from app.models.graph import Account, Household, LegalEntity, Mandate, Person
from app.models.portfolio import Transaction
from app.models.tenant import Firm

NOT_ASSESSED, ASSESSED, PART = return_measures.NOT_ASSESSED, return_measures.ASSESSED, "part"
FIRST_RATED_YEAR = date(2026, 4, 1)      # the tax rates held are those of Tax Year 2026-27 (`tax_india`)
BASIS = "Net of fees taken from cash, less what came back"
NOT_TAKEN_OFF = "Brokerage, taxes, custody not deducted"
TAX_ROLES_ONLY = "Tax by taxpayer is not shown to this role"
NOT_INDIA = "Realised tax: India only"
ESTIMATE = tax_india_full.ESTIMATE
TAX_LAWS = ["in_cg_equity_lt_exemption", "in_cg_equity_st_rate", "in_cg_equity_lt_rate", "in_cess"]


# -- Fees, each once ---------------------------------------------------------------------------------------------------

async def fee_money(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID, account_ids: list) -> dict:
    """Every fee taken from the household's cash, one row per fee (however many accounts it came from), each with what came
    back on it. `unmatched` is money recorded as returned that is more than the fees on file."""
    ids = list(account_ids) or [uuid.uuid4()]
    currency = dict((await session.execute(select(Account.id, Account.currency).where(Account.id.in_(ids)))).all())
    txns = (await session.execute(select(Transaction).where(
        Transaction.firm_id == firm_id, Transaction.account_id.in_(ids), Transaction.txn_type.in_(("fee", "fee_credit")))
        .order_by(Transaction.trade_date, Transaction.created_at))).scalars().all()
    invoices = {str(i.id): i for i in (await session.execute(
        select(Invoice).where(Invoice.firm_id == firm_id, Invoice.household_id == household_id))).scalars().all()}
    by_number = {i.invoice_number: str(i.id) for i in invoices.values() if i.invoice_number}
    reimbursed = (await session.execute(select(FeeReimbursement).where(FeeReimbursement.firm_id == firm_id))).scalars().all()
    reimbursed_invoice = {str(r.id): (str(r.invoice_id) if r.invoice_id else None) for r in reimbursed}

    fees: dict[tuple, dict] = {}
    returns: list[dict] = []
    for t in txns:
        line, cur, amount = t.lineage or {}, currency.get(t.account_id), float(t.amount or 0)
        if str(t.txn_type) == "fee_credit":
            key = str(line.get("invoice_id") or reimbursed_invoice.get(str(line.get("fee_reimbursement_id"))) or "") or None
            returns.append({"on": t.trade_date, "amount": amount, "invoice_id": key, "currency": cur})
            continue
        if line.get("pms_fee_line_id"):
            key, kind = ("pms", line["pms_fee_line_id"], cur), "performance"
        elif line.get("invoice_id"):
            key, kind = ("bill", line["invoice_id"], cur), "bill"
        else:
            key, kind = ("ledger", str(t.id), cur), "ledger"
        bill = invoices.get(str(line.get("invoice_id"))) if kind == "bill" else None
        charged_tax = line.get("tax")
        row = fees.setdefault(key, {
            "on": t.trade_date, "kind": kind, "currency": cur, "taken": 0.0, "returned": 0.0, "returns": [],
            "invoice_id": line.get("invoice_id") if kind == "bill" else None,
            "invoice_number": line.get("invoice_number") or (bill.invoice_number if bill else None),
            "tax_share": (float(charged_tax) / (float(line["fee"]) + float(charged_tax))
                          if charged_tax is not None and float(line["fee"]) + float(charged_tax) else None)})
        row["taken"] += amount

    # Money paid to the client outside the book: no ledger line, only the record of it.
    for r, cur, invoice_id in (await session.execute(
            select(FeeRepayment, FeeRefund.currency, FeeRefund.invoice_id).join(FeeRefund, FeeRefund.id == FeeRepayment.refund_id)
            .where(FeeRepayment.firm_id == firm_id, FeeRefund.household_id == household_id,
                   FeeRepayment.account_id.is_(None)))).all():
        returns.append({"on": r.repaid_on, "amount": float(r.amount), "invoice_id": str(invoice_id), "currency": cur})
    for r in reimbursed:
        if r.household_id == household_id and r.account_id is None and float(r.amount or 0) > 0:
            returns.append({"on": r.repaid_on, "amount": float(r.amount),
                            "invoice_id": str(r.invoice_id) if r.invoice_id else None, "currency": r.currency})

    rows = sorted(fees.values(), key=lambda f: (f["on"], f["invoice_number"] or ""))

    def give(row: dict, back: dict, left: float) -> float:
        part = min(left, round(row["taken"] - row["returned"], 2))
        if part <= 0:
            return left
        row["returned"] += part
        row["returns"].append((back["on"], part))
        return round(left - part, 2)

    unmatched = []
    for back in sorted(returns, key=lambda r: r["on"]):
        left, wanted, seen = back["amount"], back["invoice_id"], set()
        # A bill raised again after terms ended is covered by what the credited bill took: follow it back to that money.
        while wanted and wanted not in seen:
            seen.add(wanted)
            for row in rows:
                if row["invoice_id"] == wanted and row["currency"] == back["currency"]:
                    left = give(row, back, left)
            bill = invoices.get(wanted)
            wanted = by_number.get(((bill.debit_detail or {}) if bill else {}).get("set_off_from"))
        # Money back that names no fee on file (a family's cap): against the latest fees taken by then.
        for row in reversed(rows):
            if left <= 0:
                break
            if row["currency"] == back["currency"] and row["on"] <= back["on"]:
                left = give(row, back, left)
        if left > 0:
            unmatched.append({"on": back["on"].isoformat(), "amount": round(left, 2), "currency": back["currency"]})

    held = [i for i in invoices.values()
            if i.kind == "invoice" and i.status == "issued" and i.debit_status not in ("posted", "nothing_due")]
    not_taken = [{"currency": cur, "amount": round(sum(float(gst.total(i)) for i in held if i.currency == cur), 2),
                  "bills": sum(1 for i in held if i.currency == cur)} for cur in sorted({i.currency for i in held})]
    return {"rows": rows, "unmatched": unmatched, "billed_not_taken": not_taken}


def _in_window(row: dict, start: date | None, end: date | None) -> bool:
    return start is not None and start < row["on"] <= end


def fee_flows(rows: list[dict], start: date, end: date) -> list[tuple[date, float]]:
    """The dated amounts a net figure adds to the gross ones, as the investor sees them: a fee paid is money in."""
    out = []
    for row in rows:
        if not _in_window(row, start, end):
            continue
        paid = row["taken"]
        for on, amount in row["returns"]:
            if row["on"] <= on <= end:
                out.append((on, amount))
            else:
                paid -= amount
        if round(paid, 2):
            out.append((row["on"], -round(paid, 2)))
    return sorted(out)


def _fees_view(money: dict, start: date | None, end: date | None, firm: Firm) -> dict:
    lines = []
    for row in money["rows"]:
        net = round(row["taken"] - row["returned"], 2)
        tax = None if row["tax_share"] is None else round(net * row["tax_share"], 2)
        lines.append({"on": row["on"].isoformat(), "kind": row["kind"], "invoice_number": row["invoice_number"],
                      "currency": row["currency"], "taken": round(row["taken"], 2), "returned": round(row["returned"], 2),
                      "net": net, "gst": tax, "in_window": _in_window(row, start, end)})
    totals = []
    for cur in sorted({l["currency"] for l in lines}):
        for inside in (True, False):
            mine = [l for l in lines if l["currency"] == cur and l["in_window"] is inside]
            if not mine:
                continue
            totals.append({
                "currency": cur, "in_window": inside, "count": len(mine),
                **{k: round(sum(l[k] for l in mine), 2) for k in ("taken", "returned", "net")},
                "performance": round(sum(l["net"] for l in mine if l["kind"] == "performance"), 2),
                "gst": round(sum(l["gst"] or 0 for l in mine), 2),
                "fees_with_gst": sum(1 for l in mine if l["gst"] is not None)})
    taxed = any(l["gst"] is not None for l in lines)
    note = (f"GST charged on a bill is inside the fee ({gst.RATE_SAID})" if taxed
            else "No fee taken carries a GST line" if lines and gst.applies(firm) else None)
    return {"lines": lines[::-1], "totals": totals, "billed_not_taken": money["billed_not_taken"],
            "unmatched_returns": money["unmatched"], "gst_included": taxed, "gst_note": note}


# -- Gross beside net --------------------------------------------------------------------------------------------------

def net_figures(perf: dict, rows: list[dict], gross: dict) -> dict:
    """The net-of-fees block beside a gross `window_returns` block of the same engine result (read with its flows)."""
    money_name = f"{gross['money']['label']}, net of fees"
    time_name = f"{gross['time']['label']}, net of fees"

    def blank(name: str, like: dict, why: list[str] | None = None) -> dict:
        if gross["suppressed"]:
            return return_measures.figure(name, suppressed=gross["suppressed"])
        return return_measures.figure(name, reasons=why or like["reasons"])

    out = {k: gross[k] for k in ("from", "to", "days", "months", "annualised", "suppressed")}
    out["gross"] = {"money": gross["money"], "time": gross["time"]}
    drag = {"money": None, "time": None}
    if not gross["from"] or gross["suppressed"]:
        return {**out, "net": {"money": blank(money_name, gross["money"]), "time": blank(time_name, gross["time"])},
                "drag": drag, "fee_count": 0}
    start, end, days = date.fromisoformat(gross["from"]), date.fromisoformat(gross["to"]), gross["days"]
    flows = fee_flows(rows, start, end)
    counted = [r for r in rows if _in_window(r, start, end)]
    held_in = set(perf["disclosures"].get("currencies") or [])
    foreign = sorted({r["currency"] for r in counted} - held_in)
    mixed = ([f"fees in {', '.join(sorted({r['currency'] for r in counted}))} beside holdings in "
              f"{', '.join(sorted(held_in))}: nothing is converted"] if counted and (foreign or len(held_in) > 1) else None)

    money = blank(money_name, gross["money"], mixed)
    if gross["money"]["status"] == ASSESSED and not mixed:
        dated = [(date.fromisoformat(f["on"]), f["amount"]) for f in perf["flows"]] + flows
        rate = return_measures.money_weighted(dated, days)
        money = return_measures.figure(money_name, rate, None if rate is not None else ["no single rate prices these dated amounts"])

    time = blank(time_name, gross["time"], mixed)
    if gross["time"]["status"] == ASSESSED and not mixed:
        factor, placed, lost = 1.0, set(), False
        for month in perf["monthly"]:
            a, b = date.fromisoformat(month["start"]), date.fromisoformat(month["end"])
            inside = [i for i, (on, _) in enumerate(flows) if a < on <= b]
            placed.update(inside)
            factor *= 1.0 + month["return"] + sum(flows[i][1] for i in inside) / month["base"]
        lost = len(placed) != len(flows)
        if lost:
            time = return_measures.figure(time_name, reasons=["a fee falls in a month that measures no return"])
        else:
            time = return_measures.figure(time_name, return_measures.over_window(round(factor - 1.0, 4), days))
    if money["status"] == ASSESSED:
        drag["money"] = return_measures.gap(gross["money"], money)
    if time["status"] == ASSESSED:
        drag["time"] = return_measures.gap(gross["time"], time)
    return {**out, "net": {"money": money, "time": time}, "drag": drag, "fee_count": len(counted)}


# -- Realised gains and the tax estimate, per taxpayer -------------------------------------------------------------------

async def _taxpayers(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID) -> list:
    """Everyone in the household who holds or held a mandate, a person or an entity each alone."""
    mandates = (await session.execute(select(Mandate).where(Mandate.firm_id == firm_id))).scalars().all()
    out = []
    for model, attr, name in ((Person, "person_id", Person.full_name), (LegalEntity, "entity_id", LegalEntity.name)):
        owners = {getattr(m, attr) for m in mandates if getattr(m, attr)}
        members = (await session.execute(select(model).where(model.firm_id == firm_id, model.household_id == household_id)
                                         .order_by(name))).scalars().all()
        out += [m for m in members if m.id in owners]
    return out


async def realised_tax(session: AsyncSession, firm: Firm, household: Household, *, tax_year: str | None = None,
                       today: date | None = None) -> dict:
    """Each taxpayer's gains realised in one tax year, by holding class, the exemption they used and the tax on them as an
    estimate. Raises `gain_budget.GainBudgetError` for a tax year that is not one."""
    if not harvest_guard.applies(firm, household.values):
        return {"applies": False, "reason": NOT_INDIA, "taxpayers": []}
    today = today or firm_time.today(firm)
    year = gain_budget._year_named(tax_year, today)
    if year["start"] > today:
        raise gain_budget.GainBudgetError("That tax year has not begun.")
    rated = year["start"] >= FIRST_RATED_YEAR
    rows = []
    for row in await _taxpayers(session, firm.id, household.id):
        view, _ = await gain_budget._position(session, firm, row, household, year=year, today=today)
        person = row if isinstance(row, Person) else None
        entity = None if person else row
        book, outside = view["buckets"]["realised"], view["buckets"]["outside"]
        realised = {b: round(book[b] + outside[b], 2) for b in tax_india.BUCKETS}
        missing = view["not_assessed"]["book_sales"] + view["not_assessed"]["outside_exits"]
        inputs = tax_india._tax_inputs(person, entity)
        brought = await tax_india_full.brought_forward(
            session, firm.id, person_id=person.id if person else None, entity_id=entity.id if entity else None,
            today=min(today, year["end"]), fallback=inputs["brought"])
        exemption = estimate = settled = None
        needs: list[str] = []
        if not rated:
            needs.append(f"the rates for {year['label']} are not held")
        if missing:
            needs.append(f"{missing} sale(s) with no lots on file, so their gain is not known")
        if rated:
            settled = tax_india.set_off(realised, brought, slab_rate=inputs["slab_rate"])
            tax = tax_india.tax_on(settled, slab_rate=inputs["slab_rate"], income=inputs["income"])
            exemption = {"limit": tax_india.LTCG_EXEMPTION, "used": settled["exempt_used"], "left": settled["exempt_left"]}
            if "slab_rate" in tax["incomplete"]:
                needs.append("no slab rate on file for gains taxed at it")
            if "income" in tax["incomplete"] and tax["amount"]:
                needs.append("no income on file: surcharge is read on the gains alone")
            unknown = missing or "slab_rate" in tax["incomplete"]
            estimate = {"amount": None if unknown else tax["amount"],
                        "status": NOT_ASSESSED if unknown else PART if needs else ASSESSED}
        residency_label = None
        if person is not None:
            from app.aurea_core import residency

            seen = await residency.person_view(session, firm, person, today=today)
            if seen["tax"]["status"] == "non_resident":
                residency_label = "Non-resident: tax at source and treaty relief are not modelled"
        rows.append({
            "taxpayer": view["taxpayer"], "person_id": view["person_id"], "entity_id": view["entity_id"],
            "kind": str(entity.entity_type) if entity else "individual",
            "realised": realised, "outside_book": outside, "net_realised": round(sum(realised.values()), 2),
            "sales_not_assessed": missing, "brought_forward": brought,
            "carry_forward": settled["carry_forward"] if settled else None, "exemption": exemption,
            "estimated_tax": estimate or {"amount": None, "status": NOT_ASSESSED}, "needs": needs, "residency": residency_label,
        })
    return {"applies": True, "tax_year": year["label"], "from": year["start"].isoformat(),
            "to": min(today, year["end"]).isoformat(), "complete_year": today > year["end"], "currency": "INR",
            "taxpayers": rows, "estimate_only": True, "note": ESTIMATE, "law": law_figures.cited(TAX_LAWS, today),
            "not_modelled": tax_india.NOT_MODELLED + [gain_budget.NOT_COUNTED[0]]}


# -- The one reading ----------------------------------------------------------------------------------------------------

async def after_costs(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID, tax_year: str | None = None,
                      with_tax: bool = True) -> dict | None:
    """`{household_id, currency, basis, notes, returns, fees, tax}` for one household; None if it is not this firm's.

    returns  {from, to, days, months, annualised, suppressed, gross: {money, time}, net: {money, time},
              drag: {money, time}, fee_count}; each figure is {label, status, value, reasons}
    fees     {lines, totals, billed_not_taken, unmatched_returns, gst_included, gst_note}
    tax      {applies, reason} or {applies, tax_year, from, to, taxpayers, note, law, not_modelled}; the tax year is the
             one named ("2026-27"), else the one today falls in, and is not the return's window"""
    household = await session.get(Household, household_id)
    if household is None or household.firm_id != firm_id:
        return None
    firm = await session.get(Firm, firm_id)
    account_ids = await performance.household_account_ids(session, household_id, firm_id=firm_id) or []
    perf = await performance.performance_for_accounts(session, account_ids, firm_id=firm_id, with_flows=True)
    gross = return_measures.window_returns(perf, await return_measures.standing(session, firm_id=firm_id), firm)
    money = await fee_money(session, firm_id, household_id, account_ids)
    start = date.fromisoformat(gross["from"]) if gross["from"] else None
    end = date.fromisoformat(gross["to"]) if gross["to"] else None
    tax = (await realised_tax(session, firm, household, tax_year=tax_year) if with_tax
           else {"applies": False, "reason": TAX_ROLES_ONLY, "taxpayers": []})
    return {"household_id": str(household.id), "household": household.name, "currency": firm.base_currency, "basis": BASIS,
            "notes": [NOT_TAKEN_OFF, "Fees from cash, return on securities"],
            "returns": net_figures(perf, money["rows"], gross), "fees": _fees_view(money, start, end, firm), "tax": tax}


# -- What the conversation says -------------------------------------------------------------------------------------------

def message(view: dict, firm: Firm) -> list[str]:
    say = markets.money_for(firm)
    r, fees, tax = view["returns"], view["fees"], view["tax"]
    out = []
    if r["from"] and not r["suppressed"]:
        out.append("Net of fees: " + "; ".join(return_measures._one(r["net"][k]) for k in ("money", "time")) + ".")
    inside = [t for t in fees["totals"] if t["in_window"]]
    outside = [t for t in fees["totals"] if not t["in_window"]]
    for t in inside:
        amount = markets.money(t["net"], t["currency"], dp=2)
        taxed = f", of which GST {markets.money(t['gst'], t['currency'], dp=2)}" if t["gst"] else ""
        out.append(f"Fees taken in the window, after what came back: {amount}{taxed}.")
    if r["from"] and not inside:
        out.append("No fee was taken from cash in the window, so net equals gross.")
    for t in outside:
        out.append(f"Fees taken outside the window and not in the net figure: {markets.money(t['net'], t['currency'], dp=2)}.")
    for b in fees["billed_not_taken"]:
        out.append(f"Billed and not taken from cash, so not counted: {markets.money(b['amount'], b['currency'], dp=2)}.")
    if fees["gst_note"]:
        out.append(fees["gst_note"] + ".")
    if not tax["applies"]:
        if tax["reason"] != NOT_INDIA:
            out.append(tax["reason"] + ".")
        return out
    for t in tax["taxpayers"]:
        e = t["estimated_tax"]
        estimate = "tax not assessed" if e["amount"] is None else f"estimated tax {say(e['amount'])}"
        used = f"exemption used {say(t['exemption']['used'])}, " if t["exemption"] else ""
        needs = f" ({'; '.join(t['needs'])})" if t["needs"] else ""
        out.append(f"{t['taxpayer']}, {tax['tax_year']}: net realised gains {say(t['net_realised'])}, {used}{estimate}{needs}.")
    if tax["taxpayers"]:
        out.append("Each taxpayer stands alone and nothing is netted across the family. " + tax["note"])
    return out
