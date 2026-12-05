"""A fee is taken only when every gate still holds (B-501).

A bill is drafted on one day and approved on another, and what held then may not hold now. So at approval each gate is
worked again, on the bill's own amount: the agreement (`billing_reconcile`), an Investment Adviser's signed agreement,
advance term and yearly cap (`fee_cap`), a Portfolio Manager's recorded agreement (`pms`), and the prices the amount
rests on. The same reading is what the approver sees before confirming, so a bill is never held for a reason first met
afterwards.

Two controls are separate. A price that is stale, synthetic or missing holds a bill, and a person who may approve the
run can accept it with their reason. The authority to debit is the client's: it is read from the consent registry at the
moment the cash would move, nobody here can stand in for it, and without it the bill is issued and unpaid.

Nothing already issued or taken is rewritten. `taken_without_gate` lists it for a person to credit.
"""
from __future__ import annotations

import copy
import uuid
from datetime import date, timezone

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import billing, billing_reconcile, consents, firm_time, gst, markets
from app.models.billing import BillingRun, Invoice
from app.models.consent_registry import ConsentRecord
from app.models.graph import Account, Mandate
from app.models.onboarding import OnboardingCase
from app.models.tenant import Firm

PRICE_BLOCKS = billing.PRICE_BLOCKS
# Worked from facts on file, so replaced by today's reading at approval: the adviser's fee gates and a PM's agreement.
FACT_CODES = frozenset({"no_signed_agreement", "advance_fee_period", "fee_mode_differs", "sebi_fee_cap", "no_pms_agreement",
                        "pms_opex", "pms_performance_fee", "pms_exit_load", "pms_benchmarks", "pms_fixed_rate_differs",
                        "aua_basis_differs"})
MIN_REASON = 5
NO_REASON = ("Say why the price on these bills is accepted, in your own words: a stale, synthetic or missing price holds a fee, "
             "and the reason is recorded on each bill.")
NONE_ON_FILE = "No authority to debit fees is on file in the consent registry for this client."


# ── The client's authority to debit ──────────────────────────────────────────

async def _records(session: AsyncSession, firm_id: uuid.UUID) -> tuple[list, dict[str, set]]:
    """Every fee-debit record of the firm, and the onboarding cases that opened each mandate."""
    rows = list((await session.execute(select(ConsentRecord).where(
        ConsentRecord.firm_id == firm_id, ConsentRecord.kind == "fee_debit"))).scalars().all())
    opened: dict[str, set] = {}
    for case_id, materialized in (await session.execute(
            select(OnboardingCase.id, OnboardingCase.materialized).where(OnboardingCase.firm_id == firm_id))).all():
        if (materialized or {}).get("mandate_id"):
            opened.setdefault(str(materialized["mandate_id"]), set()).add(case_id)
    return rows, opened


def speaking_for(rows: list, opened: dict[str, set], household_id, mandate_id) -> list:
    """The consent records that speak for one mandate's money: those recorded against its household, and those on the
    onboarding case that opened it. Another case in the household opened another account, so it says nothing here."""
    cases = opened.get(str(mandate_id), set())
    return [r for r in rows if (household_id is not None and r.household_id == household_id) or (r.case_id is not None and r.case_id in cases)]


async def consent_rows(session: AsyncSession, firm_id: uuid.UUID, *, household_id, mandate_id) -> list[ConsentRecord]:
    """Every kind of consent that speaks for the mandate (see `speaking_for`)."""
    opened = (await _records(session, firm_id))[1]
    cases = opened.get(str(mandate_id), set())
    clauses = []
    if household_id is not None:
        clauses.append(ConsentRecord.household_id == household_id)
    if cases:
        clauses.append(ConsentRecord.case_id.in_(list(cases)))
    if not clauses:
        return []
    return list((await session.execute(select(ConsentRecord).where(ConsentRecord.firm_id == firm_id, or_(*clauses)))).scalars().all())


def _reading(rows: list) -> dict:
    """Whether the authority stands on these records: the latest of them, granted or withdrawn."""
    stands = consents.standing(rows).get("fee_debit")
    if stands is None:
        return {"granted": False, "reason": NONE_ON_FILE}
    if stands.status != "granted":
        return {"granted": False, "reason": f"No authority to debit fees stands for this client: it was withdrawn on {stands.given_on.isoformat()}."}
    return {"granted": True, "reason": None, "given_on": stands.given_on.isoformat(), "evidence": stands.evidence}


async def authority(session: AsyncSession, firm_id: uuid.UUID, *, household_id, mandate_id) -> dict:
    rows, opened = await _records(session, firm_id)
    return _reading(speaking_for(rows, opened, household_id, mandate_id))


async def household_of(session: AsyncSession, invoice: Invoice) -> uuid.UUID | None:
    """The household the billed mandate belongs to today; the bill's own where the mandate is gone."""
    mandate = await session.get(Mandate, invoice.mandate_id) if invoice.mandate_id else None
    if mandate is None:
        return invoice.household_id
    return (await billing._mandate_households(session, invoice.firm_id, [mandate])).get(mandate.id)


# ── Every gate, worked again ─────────────────────────────────────────────────

async def recheck(session: AsyncSession, run: BillingRun, drafts: list[Invoice]) -> dict[uuid.UUID, dict]:
    """Each draft's checks as they stand today, with an adviser's family cap where one reaches it. Writes nothing."""
    firm = await session.get(Firm, run.firm_id)
    today = firm_time.today(firm)
    mine: list[dict] = []
    for inv in drafts:
        calc = copy.deepcopy(inv.calculation or {})
        stored = [c for c in (inv.checks or []) if c.get("source") != "reconcile"]
        valuation = calc.get("valuation") or {}
        dated = "prices" in valuation
        # The calculation's own findings stand. The price ones are judged again today, on the prices the amount rests on; a
        # draft made before prices were kept one by one keeps its stale finding, and its valuation ages from its own date.
        own = [c for c in stored if c["code"] not in FACT_CODES and c["code"] not in PRICE_BLOCKS]
        # The last part of ended terms is valued on its last day, so its prices are as old as they were then (B-510).
        as_at = valuation.get("basis") == "as_at"
        priced = billing.price_checks(valuation, date.fromisoformat(valuation["basis_date"]) if as_at else today)
        if not dated and not any(c["code"] == "stale_valuation" for c in priced):
            kept = [c for c in stored if c["code"] == "stale_valuation"]
            basis = valuation.get("basis_date")
            if not kept and basis and (today - date.fromisoformat(basis)).days > billing.MAX_STALE_DAYS:
                kept = [{"code": "stale_valuation", "severity": "block",
                         "detail": f"This bill was valued on {basis}, {(today - date.fromisoformat(basis)).days} days ago."}]
            priced = kept + priced
        entry = {**calc, "checks": own + priced, "amount": float(inv.amount), "arrangement_id": str(inv.arrangement_id),
                 "mandate_id": str(inv.mandate_id), "household_id": str(inv.household_id) if inv.household_id else None,
                 "period_start": inv.period_start.isoformat(), "period_end": inv.period_end.isoformat()}
        entry.pop("fee_cap", None)
        entry.pop("pms_fee", None)
        mine.append(entry)
    # A family's cap reads all its mandates, so the ones this run does not bill are there too, and add nothing to "this bill".
    drafted = {(e["arrangement_id"], e["period_start"]) for e in mine}
    others = [{**e, "not_this_bill": True} for e in await billing.bills_as_of(session, run.firm_id, as_of=run.as_of)
              if (e["arrangement_id"], e["period_start"]) not in drafted]
    await billing.apply_gates(session, firm, mine + others, today)
    return {inv.id: {"checks": e["checks"], "fee_cap": e.get("fee_cap")} for inv, e in zip(drafts, mine)}


async def drafts_of(session: AsyncSession, run: BillingRun) -> list[Invoice]:
    return list((await session.execute(select(Invoice).where(
        Invoice.run_id == run.id, Invoice.status == "draft").order_by(Invoice.mandate_name))).scalars().all())


async def review(session: AsyncSession, run: BillingRun, *, acknowledge=()) -> list[dict]:
    """What approving the run now would do with each draft, and why. Writes nothing."""
    drafts = await drafts_of(session, run)
    fresh = await recheck(session, run, drafts)
    accepted = set(acknowledge) & set(PRICE_BLOCKS)
    out, spent = [], {}
    firm = await session.get(Firm, run.firm_id)
    today = firm_time.today(firm)
    for inv in drafts:
        checks = billing_reconcile.merge_checks(fresh[inv.id]["checks"], await billing_reconcile.reconcile_invoice(session, inv))
        blocks = [c for c in checks if c["severity"] == "block"]
        # The tax as approving now would add it (gst.py): what leaves the cash is the fee and the tax.
        _, tax, said = gst.worked(firm, inv.amount, today)
        row = {"invoice_id": str(inv.id), "mandate_name": inv.mandate_name, "household_name": inv.household_name,
               "household_id": str(inv.household_id) if inv.household_id else None, "amount": float(inv.amount), "currency": inv.currency,
               "tax_amount": None if tax is None else float(tax), "total": round(float(inv.amount) + float(tax or 0), 2), "gst": said,
               "checks": checks, "fee_cap": fresh[inv.id]["fee_cap"], "accepted": [], "why": None}
        if any(c["code"] not in accepted for c in blocks):
            row.update(outcome="held", why="; ".join(c["detail"] for c in blocks))
        else:
            row["accepted"] = blocks
            may = await authority(session, inv.firm_id, household_id=await household_of(session, inv), mandate_id=inv.mandate_id)
            accounts = (await session.execute(select(Account).where(
                Account.firm_id == inv.firm_id, Account.mandate_id == inv.mandate_id))).scalars().all()
            cash = spent.get(inv.mandate_id, sum(float(a.cash_balance or 0) for a in accounts))
            amount = row["total"]
            if amount <= 0:
                row.update(outcome="nothing_due")
            elif not may["granted"]:
                row.update(outcome="no_authority", why=may["reason"])
            elif cash < amount:
                row.update(outcome="short", why=f"Not enough cash: short {markets.money(amount - cash, inv.currency, dp=2)}.")
            else:
                spent[inv.mandate_id] = cash - amount
                row.update(outcome="take")
        out.append(row)
    return out


def family_caps(entries: list[dict]) -> list[dict]:
    """Each adviser family's cap as it reads on these bills, one row a family and year, with the law it rests on."""
    out: dict[tuple, dict] = {}
    for e in entries:
        view = e.get("fee_cap")
        if not view:
            continue
        key = (view.get("year"), view.get("exempt", False), view.get("cap"), view.get("billed_this_year"), view.get("this_bill"),
               view.get("yearly_charge"), tuple((view.get("family") or {}).get("members") or []) or e.get("household_id"))
        row = out.setdefault(key, {**{k: view.get(k) for k in (
            "year", "cap", "basis", "billed_this_year", "this_bill", "yearly_charge", "second_opinion_fee", "over", "excludes_gst")},
            "exempt": view.get("exempt", False), "members": (view.get("family") or {}).get("members") or [], "households": [],
            "household_ids": [], "mandates": [], "figures": [f for f in view.get("figures", []) if f["key"] in ("in_ia_fee_fixed_cap", "in_ia_fee_aua_cap")]
            or view.get("figures", [])})
        if e.get("household_name") and e["household_name"] not in row["households"]:
            row["households"].append(e["household_name"])
            row["household_ids"].append(e.get("household_id"))
        if e.get("mandate_name") and e["mandate_name"] not in row["mandates"]:
            row["mandates"].append(e["mandate_name"])
    return sorted(out.values(), key=lambda r: r["households"])


# ── A person accepting a price ───────────────────────────────────────────────

def reason_given(payload: dict, note: str | None) -> str:
    return str((payload or {}).get("reason") or note or "").strip()


def approval_refusal(rec, *, note: str | None, changed: dict | None) -> str | None:
    """Why this billing run may not be approved as asked: a price accepted with no reason. Checked before anything is
    decided, so the proposal stays open."""
    if str(rec.agent_key) != "billing":
        return None
    payload = {**(rec.payload or {}), **(changed or {})}
    if set(payload.get("acknowledge") or []) & set(PRICE_BLOCKS) and len(reason_given(payload, note)) < MIN_REASON:
        return NO_REASON
    return None


def acceptance(rec, action: str, note: str | None) -> dict:
    """The changed payload for approving a run while accepting its price findings, from the conversation."""
    if str(rec.agent_key) != "billing":
        raise ValueError("Price checks are accepted only on a billing run.")
    if action not in ("approve", "modify"):
        raise ValueError("Price checks are accepted when the run is approved, not when it is dismissed.")
    if len((note or "").strip()) < MIN_REASON:
        raise ValueError(NO_REASON)
    return {**(rec.modified_payload or {}), "acknowledge": list(PRICE_BLOCKS), "reason": note.strip()}


async def card_rows(session: AsyncSession, firm_id: uuid.UUID, rec, *, acknowledge: list[str], reason: str | None) -> list[tuple[str, str]]:
    """The Confirm card's rows for approving a billing run: what is issued, what is taken, and why anything is not."""
    run_id = (rec.payload or {}).get("billing_run_id")
    run = await session.get(BillingRun, uuid.UUID(str(run_id))) if run_id else None
    if run is None or run.firm_id != firm_id or run.status != "proposed":
        return []
    rows = await review(session, run, acknowledge=acknowledge)

    def money(which: list[dict], key: str) -> str:
        by: dict[str, float] = {}
        for r in which:
            by[r["currency"]] = by.get(r["currency"], 0.0) + r[key]
        return " + ".join(markets.money(v, c, dp=2) for c, v in by.items())

    def totals(which: list[dict], key: str) -> str:
        return f"{len(which)} bill(s)" + (", " + money(which, key) if which else "")

    issued = [r for r in rows if r["outcome"] != "held"]
    out = [("Issued", totals(issued, "amount"))]
    taxed = [r for r in issued if r["tax_amount"] is not None]
    if taxed:
        out.append(("GST", f"{money(taxed, 'tax_amount')} ({gst.RATE_SAID})"))
    elif any((r["gst"] or {}).get("state") == "no_gstin" for r in issued):
        out.append(("GST", "No GSTIN on file: no tax line"))
    out.append(("Taken from cash", totals([r for r in rows if r["outcome"] == "take"], "total")))
    for r in rows:
        name = r["mandate_name"]
        if r["outcome"] == "held":
            out.append((f"Held: {name}", r["why"]))
        elif r["outcome"] in ("no_authority", "short"):
            out.append((f"Issued, not taken: {name}", r["why"]))
        if r["accepted"]:
            out.append((f"Accepted: {name}", "; ".join(c["detail"] for c in r["accepted"])))
    if any(r["accepted"] for r in rows):
        out.append(("Reason", (reason or "").strip()))
    return out


# ── What was already taken without a gate ────────────────────────────────────

async def taken_without_gate(session: AsyncSession, firm_id: uuid.UUID, *, household_id: uuid.UUID | None = None) -> list[dict]:
    """Fees taken that today's gates would not have let go: no authority on file at the moment of the debit, or a synthetic
    or missing price nobody accepted. Read only: a person credits the bill, or writes to the client. A credited bill is
    already offset and is not listed."""
    query = select(Invoice).where(Invoice.firm_id == firm_id, Invoice.kind == "invoice", Invoice.status == "debited",
                                  Invoice.debit_status == "posted")
    if household_id is not None:
        query = query.where(Invoice.household_id == household_id)
    invoices = (await session.execute(query.order_by(Invoice.household_name, Invoice.invoice_number))).scalars().all()
    if not invoices:
        return []
    firm = await session.get(Firm, firm_id)
    records, opened = await _records(session, firm_id)

    def naive(d):
        return d if d is None or d.tzinfo is None else d.astimezone(timezone.utc).replace(tzinfo=None)

    out = []
    for inv in invoices:
        why = []
        if inv.debited_at is not None:
            day = firm_time.today(firm, inv.debited_at)
            then = [r for r in speaking_for(records, opened, inv.household_id, inv.mandate_id)
                    if r.given_on <= day and naive(r.created_at) <= naive(inv.debited_at)]
            if not _reading(then)["granted"]:
                why.append("no fee-debit authority on file when it was taken")
        valuation = (inv.calculation or {}).get("valuation") or {}
        accepted = {o.get("code") for o in (inv.overrides or [])}
        for key, code, label in (("synthetic_price_symbols", "synthetic_price", "synthetic price"),
                                 ("unpriced_symbols", "unpriced_holdings", "no price")):
            if valuation.get(key) and code not in accepted:
                why.append(f"{label}, accepted by nobody: {', '.join(valuation[key])}")
        if why:
            out.append({"id": str(inv.id), "number": inv.invoice_number, "mandate_name": inv.mandate_name,
                        "household_name": inv.household_name, "household_id": str(inv.household_id) if inv.household_id else None,
                        "amount": float(gst.total(inv)), "currency": inv.currency,     # what left the cash, tax included
                        "taken_on": firm_time.today(firm, inv.debited_at).isoformat() if inv.debited_at else None, "why": why})
    return out
