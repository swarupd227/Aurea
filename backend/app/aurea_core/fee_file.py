"""The fee file (B-511, L200-5 defect E16): what a bill rested on, and the two conventions a firm records.

  snapshot     When a bill is drafted, the holdings, quantities, values, prices and price dates it was worked on are kept
               beside it, added and never edited. It evidences the assets only if every position has a real or stated price,
               within its limit (or accepted by the approver, for an old one), whose value follows from the quantity, and the
               sums agree with the bill's own. Otherwise the assets are "not assessed". Nothing is rebuilt for older bills.
  AUA basis    What counts as assets under advice is not reviewed here. The cap reading (`fee_cap.py`) counts securities
               only; an AUA-mode bill counted cash as well (E16). Until the firm records which it is, from a document, bills
               are worked as before and each says so. Recorded as securities only, new bills leave cash out and a draft that
               still counts it is held. Nothing already issued is rewritten.
  interest     A reimbursement carries interest only on the convention the firm recorded: a rate, a day count and the day it
               runs from. With none recorded no interest is worked out, which does not mean none is owed.

Both conventions are compliance's, each from a document with a reason, on the ledger. Nothing here says a fee complies.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import accredited, licences, markets, pre_advice
from app.core.db import utcnow
from app.models.enums import UserRole
from app.models.fee_review import FeeAuaSnapshot, FeeConvention
from app.models.graph import Mandate
from app.models.tenant import Firm
from app.provenance import ledger

BASES = {"securities_only": "Securities only, cash left out", "cash_and_securities": "Cash and securities"}
DAY_COUNTS = (365, 360)
RUNS_FROM = {"taken": "The day the fee was taken from cash", "billed": "The day the bill was issued"}
CONVENTION_KINDS = {"aua_basis": "Definition of assets under advice", "interest": "Interest on a reimbursed fee"}
CONVENTION_RECORDERS = frozenset({UserRole.COMPLIANCE})
UNREVIEWED = "Counsel's reading is not checked here."
NO_INTEREST = "No interest convention recorded: none worked out. That does not mean none is owed."
BASIS_GATE = "aua_basis_differs"
MIN_TEXT = 5


class FeeFileError(ValueError):
    """This cannot be done, with the reason."""


def applies(firm: Firm | None) -> bool:
    market = markets.for_firm(firm) if firm else None
    return market is not None and market.code == "IN" and bool(licences.held(firm))


# ── Conventions ──────────────────────────────────────────────────────────────

async def conventions(session: AsyncSession, firm_id: uuid.UUID) -> list[FeeConvention]:
    return list((await session.execute(select(FeeConvention).where(FeeConvention.firm_id == firm_id)
                                       .order_by(FeeConvention.recorded_at, FeeConvention.id))).scalars().all())


async def standing_convention(session: AsyncSession, firm_id: uuid.UUID, kind: str) -> FeeConvention | None:
    """The latest recorded of a kind, or None: nothing is supplied where a person recorded nothing."""
    return next((c for c in reversed(await conventions(session, firm_id)) if c.kind == kind), None)


def convention_view(c: FeeConvention | None) -> dict | None:
    if c is None:
        return None
    rate = float(c.annual_rate) if c.annual_rate is not None else None
    return {"kind": c.kind, "label": CONVENTION_KINDS[c.kind], "basis": c.basis, "basis_label": BASES.get(c.basis) if c.basis else None,
            "rate_percent": round(rate * 100, 4) if rate is not None else None, "day_count": c.day_count, "runs_from": c.runs_from,
            "runs_from_label": RUNS_FROM.get(c.runs_from) if c.runs_from else None, "document": c.document, "reason": c.reason,
            "recorded_by": c.recorded_by, "recorded_on": c.recorded_at.date().isoformat()}


async def prepare_convention(session: AsyncSession, firm_id: uuid.UUID, role, *, kind=None, basis=None, rate_percent=None, day_count=None,
                             runs_from=None, document=None, reason=None) -> dict:
    """Every check a recorded convention passes, nothing written."""
    firm = await session.get(Firm, firm_id)
    if not applies(firm):
        raise FeeFileError("A fee convention is recorded for a licensed Indian firm.")
    if role not in CONVENTION_RECORDERS:
        raise FeeFileError("Compliance records a fee convention, from the document that states it.")
    kind = str(kind or "").strip().lower()
    if kind not in CONVENTION_KINDS:
        raise FeeFileError(f"A convention is one of {', '.join(CONVENTION_KINDS)}.")
    out = {"kind": kind, "basis": None, "annual_rate": None, "day_count": None, "runs_from": None}
    if kind == "aua_basis":
        said = str(basis or "").strip().lower()
        if said not in BASES:
            raise FeeFileError(f"The basis is one of {', '.join(BASES)}, as the document states it. It is not assumed.")
        out["basis"] = said
    else:
        try:
            rate = float(rate_percent)
        except (TypeError, ValueError):
            raise FeeFileError("Give the interest rate in percent a year, as the document states it. No rate is assumed.")
        if not 0 <= rate < 100:
            raise FeeFileError("The rate is a percent a year, from 0 to under 100.")
        try:
            days = int(day_count)
        except (TypeError, ValueError):
            raise FeeFileError("Give the day count, 365 or 360, as the document states it.")
        if days not in DAY_COUNTS:
            raise FeeFileError("The day count is 365 or 360.")
        start = str(runs_from or "").strip().lower()
        if start not in RUNS_FROM:
            raise FeeFileError("Say what interest runs from: taken (the day the fee was taken) or billed (the day the bill was issued).")
        out.update(annual_rate=round(rate / 100, 6), day_count=days, runs_from=start)
    if len((document or "").strip()) < MIN_TEXT:
        raise FeeFileError("Say which document states this (counsel's opinion or the firm's approved policy) and where it is filed.")
    if len((reason or "").strip()) < MIN_TEXT:
        raise FeeFileError("Say why it is recorded, in your own words.")
    before = await standing_convention(session, firm_id, kind)
    if before is not None and before.basis == out["basis"] and before.day_count == out["day_count"] and before.runs_from == out["runs_from"] \
            and (float(before.annual_rate) if before.annual_rate is not None else None) == out["annual_rate"]:
        raise FeeFileError("That is already the convention recorded.")
    return {**out, "document": document.strip()[:300], "reason": reason.strip()[:300], "before": before}


async def record_convention(session: AsyncSession, firm_id: uuid.UUID, role, *, by: str, **terms) -> FeeConvention:
    p = await prepare_convention(session, firm_id, role, **terms)
    p.pop("before")
    row = FeeConvention(firm_id=firm_id, recorded_by=by, recorded_at=utcnow(), **p)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="fee_convention_recorded", actor=by, content={
        "convention_id": str(row.id), "kind": row.kind, "basis": row.basis, "day_count": row.day_count, "runs_from": row.runs_from,
        "annual_rate": float(row.annual_rate) if row.annual_rate is not None else None, "document": row.document, "reason": row.reason})
    return row


# ── Which bills the definition reaches ───────────────────────────────────────

async def aua_scope(session: AsyncSession, firm: Firm, mandates: list[Mandate], day: date) -> set[uuid.UUID]:
    """The mandates whose AUA-mode fee SEBI's cap reaches on `day`: on the adviser's track, a person's (not an accredited
    investor's on that day) or an HUF's. A trust's, a company's and an accredited investor's fee is the agreement's own."""
    if not applies(firm) or not mandates:
        return set()
    from app.aurea_core import fee_cap

    mine = []
    for m in mandates:
        track = licences.track_for(firm, m)
        if track is not None and track.key == pre_advice.ADVISER:
            mine.append(str(m.id))
    if not mine:
        return set()
    exempt = await accredited.accredited_persons(session, firm, day)
    capped, _ = await fee_cap._capped(session, mine, exempt)
    return {uuid.UUID(i) for i in capped}


def apply_basis(row: dict, currency: str, recorded: FeeConvention | None) -> None:
    """One AUA-mode row of a bill inside the cap's scope, in place: what it counts, and a finding that says so."""
    cash = sum(a["cash"] for a in row["accts"])
    securities = sum(a["securities"] for a in row["accts"])
    row["aua_basis"] = "cash_and_securities"
    if recorded is not None and recorded.basis == "securities_only":
        row["aua_basis"], row["value"] = "securities_only", securities
        row["checks"].append({"code": "aua_basis", "severity": "info",
                              "detail": f"Billed on securities only, {markets.money(cash, currency, dp=2)} of cash left out, as the firm recorded "
                                        f"the definition of assets under advice ({recorded.document}). {UNREVIEWED}"})
    elif cash > 0:
        said = ("as the firm recorded the definition" if recorded is not None else
                "and no definition of assets under advice is recorded: which it is has been assumed")
        row["checks"].append({"code": "aua_basis_recorded" if recorded is not None else "aua_basis_assumed", "severity": "warn",
                              "detail": f"This AUA-mode fee counts {markets.money(cash, currency, dp=2)} of cash, {said}; the cap reading counts "
                                        f"securities only. {UNREVIEWED}"})


async def gate(session: AsyncSession, firm: Firm, entries: list[dict], as_of: date) -> None:
    """Holds a draft that counts cash after the firm recorded that assets under advice leave it out. In place."""
    recorded = await standing_convention(session, firm.id, "aua_basis") if applies(firm) else None
    if recorded is None or recorded.basis != "securities_only":
        return
    late = [e for e in entries if e.get("aua_basis") != "securities_only" and (e.get("schedule") or {}).get("fee_type") != "flat_fee"
            and any(a.get("cash", 0) > 0 for a in e.get("accounts") or [])]
    if not late:
        return
    ids = [uuid.UUID(e["mandate_id"]) for e in late]
    mandates = list((await session.execute(select(Mandate).where(Mandate.firm_id == firm.id, Mandate.id.in_(ids)))).scalars().all())
    scope = await aua_scope(session, firm, mandates, as_of)
    for e in late:
        if uuid.UUID(e["mandate_id"]) in scope:
            e["checks"].append({"code": BASIS_GATE, "severity": "block",
                                "detail": "This draft counts cash, and the firm has recorded that assets under advice are securities only. "
                                          "Dismiss the run and prepare it again."})
            e["blocked"] = True


# ── The snapshot ─────────────────────────────────────────────────────────────

def snapshot_of(valuation_basis: str, basis_date: date, accounts: list[dict]) -> dict:
    """What a bill's accounts held on the day it was worked, from `billing._valuations`."""
    return {"basis": valuation_basis, "basis_date": basis_date,
            "cash": round(sum(a["cash"] for a in accounts), 2), "securities": round(sum(a["securities"] for a in accounts), 2),
            "positions": [{"account_id": str(a["account"].id), "account": a["account"].name, **p}
                          for a in accounts for p in a.get("positions", [])],
            "not_assessed": sorted(set().union(*[a.get("not_assessed", set()) for a in accounts])) if accounts else []}


def take_snapshot(session: AsyncSession, invoice, taken: dict) -> FeeAuaSnapshot:
    row = FeeAuaSnapshot(firm_id=invoice.firm_id, invoice_id=invoice.id, taken_at=utcnow(), **taken)
    session.add(row)
    return row


async def snapshots(session: AsyncSession, firm_id: uuid.UUID, invoice_ids: list | None = None) -> dict[uuid.UUID, FeeAuaSnapshot]:
    query = select(FeeAuaSnapshot).where(FeeAuaSnapshot.firm_id == firm_id)
    if invoice_ids is not None:
        query = query.where(FeeAuaSnapshot.invoice_id.in_(invoice_ids))
    return {s.invoice_id: s for s in (await session.execute(query)).scalars().all()}


async def copy_snapshot(session: AsyncSession, original, again) -> None:
    """A bill raised again pro rata rests on the original's assets: the same snapshot, naming where it came from."""
    kept = (await snapshots(session, original.firm_id, [original.id])).get(original.id)
    if kept is None:
        return
    take_snapshot(session, again, {"basis": kept.basis, "basis_date": kept.basis_date, "cash": kept.cash, "securities": kept.securities,
                                   "positions": list(kept.positions or []), "not_assessed": list(kept.not_assessed or []),
                                   "copied_from": original.invoice_number})


def evidence(snapshot: FeeAuaSnapshot | None, invoice) -> dict:
    """Whether the snapshot evidences the assets the bill was worked on, and if not, why."""
    if snapshot is None:
        return {"state": "not_assessed", "why": ["No snapshot of holdings and prices was kept for this bill."], "notes": []}
    why, notes = [], []
    if snapshot.not_assessed:
        why.append("No value on the day for " + ", ".join(snapshot.not_assessed) + ".")
    accepted = {o.get("code"): o.get("accepted_by") for o in (invoice.overrides or [])}
    total = 0.0
    for p in snapshot.positions or []:
        sym, value = p["symbol"], float(p["value"])
        total += value
        if p.get("price") is None or not p.get("price_date"):
            why.append(f"No price on file for {sym}.")
            continue
        if p.get("price_basis") == "synthetic":
            why.append(f"{sym} is on a synthetic price.")
        elif p.get("price_basis") == "declared":
            notes.append(f"{sym} rests on a stated valuation.")
        age = (snapshot.basis_date - date.fromisoformat(p["price_date"])).days
        if age < 0:
            why.append(f"{sym}'s price is dated {p['price_date']}, after the day valued.")
        if p.get("limit_days") is not None and age > p["limit_days"]:
            if "stale_valuation" in accepted:
                notes.append(f"{sym}'s price was {age} days old, accepted by {accepted['stale_valuation']}.")
            else:
                why.append(f"{sym}'s price was {age} days old, past its limit of {p['limit_days']}.")
        worked = float(p["quantity"]) * float(p["price"])
        if abs(worked - value) > max(1.0, abs(value) * 0.0001):
            why.append(f"{sym}'s recorded value does not follow from its quantity and price.")
    if abs(total - float(snapshot.securities)) > 1.0:
        why.append("The positions kept do not add to the securities figure.")
    accounts = (invoice.calculation or {}).get("accounts") or []
    if accounts and any(abs(sum(float(a.get(key) or 0) for a in accounts) - float(getattr(snapshot, key))) > 1.0
                        for key in ("cash", "securities")):
        why.append("The snapshot differs from the bill's own account figures.")
    return {"state": "not_assessed" if why else "evidenced", "why": why, "notes": notes}


def snapshot_view(snapshot: FeeAuaSnapshot | None, invoice) -> dict:
    out = evidence(snapshot, invoice)
    if snapshot is not None:
        out.update(basis=snapshot.basis, basis_date=snapshot.basis_date.isoformat(), cash=float(snapshot.cash),
                   securities=float(snapshot.securities), positions=list(snapshot.positions or []), copied_from=snapshot.copied_from)
    return out
