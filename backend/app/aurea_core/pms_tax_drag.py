"""What a PMS manager's trading costs a client in tax, in rupees beside the return the manager reports (B-546, L200-6 R18).

**A Portfolio Manager trades in the client's own name, so every sale is the client's own gain or loss** (SEBI PMS Regulations; the securities sit in the
client's demat). A high-turnover strategy therefore realises tax each year the manager's return statement does not show. This holds what it takes to
read that cost and nothing it would have to guess:

- **What is recorded.** A person reads a client's realised gains and losses for a completed tax year, and the strategy's portfolio turnover, off the
  manager's capital gains statement or the demat's (`record_realised_year`, added and never edited, the latest row for a client and year stands).
  They go in `tax_india`'s four buckets, signed, and a bucket the document does not state is *not stated*, never zero. A tax year still running is
  refused: its statement is not out. The turnover, the manager's reported return and the portfolio's opening value are each recorded only where the
  statement states them.
- **Per taxpayer, never across a family** (`tax_india`'s rule). A person, an HUF and a trust are each alone; two of one taxpayer's PMS mandates are
  one taxpayer's year and net, a husband and a wife never do. Losses are set off as `tax_india.set_off` does and taxed as `tax_india.tax_on` does:
  the same rates, the same exemption, the same estimate flags, and `tax_india.NOT_MODELLED` travels with it. Nothing else the taxpayer sold is read.
- **The drag is in rupees**, beside the reported return in rupees and in points of the opening value where the statement gives both. Without a
  statement for a client, the year is "not assessed". Nothing is interpolated and no turnover is assumed; no line is drawn at which turnover is "high".
- **The book is a second reading, not a sum.** A client's sales in the book this tax year, from the lots settlement relieved (first in, first out),
  are listed beside the recorded years and added to nothing.

Laid out, not advised on: it recommends no manager and no change of strategy, and the figure is an estimate for a qualified person to check.
"""
from __future__ import annotations

import re
import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, markets, pms, pms_ledger, tax_india
from app.core.db import utcnow
from app.models.graph import LegalEntity, Mandate, Person
from app.models.pms_tax_drag import PmsRealisedYear
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = pms_ledger.RECORDERS
BUCKETS = tax_india.BUCKETS
BUCKET_LABELS = {tax_india.ST_EQUITY: "Short-term equity", tax_india.LT_EQUITY: "Long-term equity",
                 tax_india.ST_SLAB: "Short-term, slab-taxed", tax_india.LT_OTHER: "Long-term, other"}
SOURCES = ("statement", "demat")
YEARS_SHOWN = 3
BASIS = ("Realised gains and turnover as the manager's capital gains statement or the demat states them, recorded by a person; tax is an estimate "
         "worked per taxpayer on the Income-tax Act 2025 rates held in law_figures, never across a family")
RETURN_BASIS = "The manager's reported return as the statement states it, taken as before this tax"
NOT_MODELLED = list(tax_india.NOT_MODELLED) + [
    "Anything the taxpayer sold or earned outside the PMS, and losses brought forward",
    "The rates of the year recorded when they differ from the current ones in law_figures",
    "Tax already deducted at source or paid in advance on these gains",
]


class DragError(ValueError):
    """This cannot be recorded or read, with the reason."""


def _year_end(label: str) -> date:
    m = re.fullmatch(r"(\d{4})-(\d{2})", (label or "").strip())
    if not m or (int(m.group(1)) + 1) % 100 != int(m.group(2)):
        raise DragError("Give the tax year as it is named in India, for example 2025-26.")
    return markets.tax_year(markets.MARKETS["IN"], date(int(m.group(1)), 4, 1))["end"]


def _money(value, label: str) -> float | None:
    if value in (None, ""):
        return None
    try:
        return round(float(str(value).replace(",", "")), 2)
    except ValueError:
        raise DragError(f"{label[0].upper() + label[1:]} is a number in rupees, negative for a loss.")


def _positive(value, label: str) -> float | None:
    if value in (None, ""):
        return None
    try:
        out = float(str(value).replace(",", ""))
    except ValueError:
        raise DragError(f"{label[0].upper() + label[1:]} is a number.")
    if out < 0:
        raise DragError(f"{label[0].upper() + label[1:]} cannot be negative.")
    return out


# ── Recording ─────────────────────────────────────────────────────────────────────────────────

async def standing(session: AsyncSession, firm_id: uuid.UUID, mandate_id: uuid.UUID | None = None) -> list[PmsRealisedYear]:
    """The latest row for each client and year, oldest year first."""
    q = select(PmsRealisedYear).where(PmsRealisedYear.firm_id == firm_id)
    if mandate_id is not None:
        q = q.where(PmsRealisedYear.mandate_id == mandate_id)
    rows = (await session.execute(q.order_by(PmsRealisedYear.created_at, PmsRealisedYear.id))).scalars().all()
    latest = {(r.mandate_id, r.tax_year): r for r in rows}
    return sorted(latest.values(), key=lambda r: (r.tax_year, str(r.mandate_id)))


async def prepare_realised(session: AsyncSession, firm: Firm, role, *, mandate_id, tax_year, document: str | None, source: str | None = "statement",
                           st_equity=None, lt_equity=None, st_slab=None, lt_other=None, turnover_ratio=None, reported_return_pct=None,
                           opening_value=None) -> dict:
    if role not in RECORDERS:
        raise DragError("The portfolio team or operations records a client's realised gains, from the manager's statement.")
    mandate = await pms_ledger._client(session, firm, mandate_id)
    label = str(tax_year or "").strip()
    if _year_end(label) >= firm_time.today(firm):
        raise DragError(f"The tax year {label} has not ended, so its statement is not out. Record it once it is.")
    source = (source or "statement").strip().lower()
    if source not in SOURCES:
        raise DragError("The source is the manager's statement or the demat's (statement or demat).")
    if len((document or "").strip()) < 5:
        raise DragError("Say where the statement is filed.")
    gains = {"st_equity": _money(st_equity, "short-term equity gain"), "lt_equity": _money(lt_equity, "long-term equity gain"),
             "st_slab": _money(st_slab, "short-term slab-taxed gain"), "lt_other": _money(lt_other, "long-term other gain")}
    if all(v is None for v in gains.values()):
        raise DragError("Give at least one realised gain or loss the statement states (a loss is negative); one it does not state is left out, not zero.")
    turnover = _positive(turnover_ratio, "the turnover")
    opening = _positive(opening_value, "the opening value")
    if opening is not None and opening <= 0:
        raise DragError("The opening value must be more than zero.")
    ret = None
    if reported_return_pct not in (None, ""):
        try:
            ret = round(float(str(reported_return_pct).replace("%", "").replace(",", "")) / 100.0, 6)
        except ValueError:
            raise DragError("The reported return is a percentage, for example 14.2.")
        if ret <= -1.0:
            raise DragError("A return cannot be a loss of more than the whole portfolio.")
    prior = next((r for r in await standing(session, firm.id, mandate.id) if r.tax_year == label), None)
    new = {**gains, "turnover_ratio": turnover, "reported_return": ret, "opening_value": opening}
    if prior is not None and prior.source == source and all(
            (None if getattr(prior, k) is None else float(getattr(prior, k))) == v for k, v in new.items()):
        raise DragError(f"That statement is already recorded for {label}.")
    return {"mandate": mandate, "tax_year": label, "source": source, "gains": gains, "turnover_ratio": turnover, "reported_return": ret,
            "opening_value": opening, "document": document.strip(), "replaces": prior}


async def record_realised_year(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_realised(session, firm, role, **terms)
    session.add(PmsRealisedYear(created_at=utcnow(), firm_id=firm.id, mandate_id=p["mandate"].id, tax_year=p["tax_year"], source=p["source"],
                                turnover_ratio=p["turnover_ratio"], reported_return=p["reported_return"], opening_value=p["opening_value"],
                                document=p["document"], recorded_by=by, **p["gains"]))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="pms_realised_year_recorded", actor=by, content={
        "mandate_id": str(p["mandate"].id), "tax_year": p["tax_year"], "source": p["source"], "gains": p["gains"],
        "turnover_ratio": p["turnover_ratio"], "document": p["document"]})
    return await overview(session, firm, mandate_id=p["mandate"].id)


# ── Reading ───────────────────────────────────────────────────────────────────────────────────

async def _owner(session: AsyncSession, mandate: Mandate):
    person = await session.get(Person, mandate.person_id) if mandate.person_id else None
    entity = await session.get(LegalEntity, mandate.entity_id) if mandate.entity_id else None
    return person, entity


def _gains_of(row: PmsRealisedYear) -> dict:
    return {"st_equity": row.st_equity, "lt_equity": row.lt_equity, "st_slab": row.st_slab, "lt_other": row.lt_other}


def _f(value) -> float | None:
    return None if value is None else float(value)


def drag_for(rows: list[tuple[PmsRealisedYear, str]], *, slab_rate, income) -> dict:
    """One taxpayer's year: `rows` are the taxpayer's own PMS rows for it (row, client name). Losses net within the taxpayer and the tax is
    `tax_india`'s, on the PMS gains alone."""
    gains = {b: 0.0 for b in BUCKETS}
    not_stated: list[str] = []
    for row, client in rows:
        for b in BUCKETS:
            v = _f(getattr(row, b))
            if v is None:
                not_stated.append(f"{client}: {BUCKET_LABELS[b].lower()}")
            else:
                gains[b] += v
    gains = {b: round(v, 2) for b, v in gains.items()}
    position = tax_india.set_off(gains, None, slab_rate=slab_rate)
    tax = tax_india.tax_on(position, slab_rate=slab_rate, income=income)
    net_total = round(sum(gains.values()), 2)
    realised_gain = round(sum(max(v, 0.0) for v in gains.values()), 2)
    opening = [_f(r.opening_value) for r, _ in rows]
    returns = [_f(r.reported_return) for r, _ in rows]
    whole = all(o is not None for o in opening)
    total_opening = round(sum(opening), 2) if whole else None
    reported_rupees = round(sum(o * r for o, r in zip(opening, returns)), 2) if whole and all(r is not None for r in returns) else None
    amount = tax["amount"]
    incomplete = list(tax["incomplete"])
    drag_points = round(amount / total_opening, 6) if total_opening else None
    return {"gains": gains, "net_total": net_total, "set_off": position, "tax": amount, "tax_incomplete": incomplete,
            "effective_rate": round(amount / realised_gain, 4) if realised_gain > 0 else None,
            "opening_value": total_opening, "reported_return_rupees": reported_rupees,
            "reported_return": round(reported_rupees / total_opening, 6) if reported_rupees is not None and total_opening else None,
            "drag_points": drag_points,
            "after_tax_return": round(reported_rupees / total_opening - drag_points, 6) if reported_rupees is not None and total_opening else None,
            "not_stated": not_stated}


async def _taxpayer_rows(session: AsyncSession, firm: Firm, mandates: list[Mandate]) -> list[dict]:
    """Every taxpayer's recorded years, each worked alone."""
    by_id = {m.id: m for m in mandates}
    owners: dict[tuple, dict] = {}
    for row in await standing(session, firm.id):
        mandate = by_id.get(row.mandate_id)
        if mandate is None:
            continue
        key = ("p", mandate.person_id) if mandate.person_id else ("e", mandate.entity_id)
        slot = owners.setdefault(key, {"mandate": mandate, "years": {}})
        slot["years"].setdefault(row.tax_year, []).append((row, mandate))
    agreements: dict[uuid.UUID, str | None] = {}
    out = []
    for slot in owners.values():
        person, entity = await _owner(session, slot["mandate"])
        inputs = tax_india._tax_inputs(person, entity)
        name = person.full_name if person else (entity.name if entity else slot["mandate"].name)
        for year in sorted(slot["years"]):
            pairs = slot["years"][year]
            for _, m in pairs:
                if m.id not in agreements:
                    ag = await pms.standing(session, firm.id, m.id)
                    agreements[m.id] = ag.strategy if ag else None
            worked = drag_for([(r, m.name) for r, m in pairs], slab_rate=inputs["slab_rate"], income=inputs["income"])
            out.append({"taxpayer": name, "taxpayer_kind": "person" if person else "entity", "tax_year": year, **worked,
                        "slab_rate_on_file": inputs["slab_rate"] is not None, "income_on_file": inputs["income"] is not None,
                        "clients": [{"mandate_id": str(m.id), "client": m.name, "strategy": agreements[m.id], "source": r.source,
                                     "turnover_ratio": _f(r.turnover_ratio), "reported_return": _f(r.reported_return), "opening_value": _f(r.opening_value),
                                     "gains": {b: _f(getattr(r, b)) for b in BUCKETS}, "document": r.document, "recorded_by": r.recorded_by,
                                     "recorded_on": r.created_at.date().isoformat() if r.created_at else None} for r, m in pairs]})
    return out


async def _book_to_date(session: AsyncSession, firm: Firm, mandate: Mandate, today: date) -> dict | None:
    """The client's sales in the book this tax year, in `tax_india`'s buckets, from the lots settlement relieved. Listed, never added in."""
    from app.aurea_core import tax_india_full

    year = markets.tax_year(markets.MARKETS["IN"], today)
    accounts = await pms._accounts(session, mandate.id)
    realised = await tax_india.realised_this_year(session, [a.id for a in accounts], year, await tax_india_full.fmv_map(session, firm.id))
    if not any(abs(v) > 0 for v in realised.values()):
        return None
    return {"tax_year": year["label"], "through": today.isoformat(), "gains": {b: round(v, 2) for b, v in realised.items()},
            "net_total": round(sum(realised.values()), 2),
            "basis": "Sales in the book this tax year, first in first out; a year still running, so not a statement"}


async def overview(session: AsyncSession, firm: Firm, *, mandate_id=None) -> dict:
    today = firm_time.today(firm)
    if not pms.applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "taxpayers": [], "clients": []}
    every = await pms.pms_mandates(session, firm)
    mandates = every
    taxpayers = await _taxpayer_rows(session, firm, every)       # the whole taxpayer's mandates net, whichever client was asked for
    if mandate_id is not None:
        try:
            want = mandate_id if isinstance(mandate_id, uuid.UUID) else uuid.UUID(str(mandate_id))
        except (TypeError, ValueError):
            raise DragError("Give the client's mandate id, from read_pms.")
        mandates = [m for m in every if m.id == want]
        if not mandates:
            raise DragError("That is not a PMS client of this firm. read_pms lists them.")
        taxpayers = [t for t in taxpayers if any(c["mandate_id"] == str(want) for c in t["clients"])]
    # Show each taxpayer's most recent years; a client's own year list is complete.
    clients = []
    for m in mandates:
        years = sorted({r.tax_year for r in await standing(session, firm.id, m.id)})
        ag = await pms.standing(session, firm.id, m.id)
        clients.append({"mandate_id": str(m.id), "client": m.name, "strategy": ag.strategy if ag else None, "years": years,
                        "state": "recorded" if years else "not_assessed",
                        "message": None if years else "No realised-gain statement is recorded for this client, so the tax their manager's trading cost is not assessed.",
                        "book_to_date": await _book_to_date(session, firm, m, today)})
    strategies: dict[str, dict] = {}
    for t in taxpayers:
        for c in t["clients"]:
            if c["turnover_ratio"] is None or not c["strategy"]:
                continue
            slot = strategies.setdefault(c["strategy"], {"strategy": c["strategy"], "by_year": {}})
            slot["by_year"].setdefault(t["tax_year"], []).append(c["turnover_ratio"])
    strategy_rows = [{"strategy": s["strategy"], "years": [{"tax_year": y, "clients": len(v), "lowest": min(v), "highest": max(v)}
                                                            for y, v in sorted(s["by_year"].items())]} for s in strategies.values()]
    shown = sorted({t["tax_year"] for t in taxpayers})[-YEARS_SHOWN:]
    taxpayers = [t for t in taxpayers if t["tax_year"] in shown]
    return {"applies": True, "as_of": today.isoformat(), "taxpayers": taxpayers, "clients": clients, "strategies": strategy_rows,
            "counts": {"clients": len(clients), "with_statement": sum(1 for c in clients if c["years"]),
                       "not_assessed": sum(1 for c in clients if not c["years"])},
            "basis": BASIS, "return_basis": RETURN_BASIS, "not_modelled": NOT_MODELLED, "estimate_only": True,
            "note": ("The tax a PMS manager's own trading realised for each client, as a person read it off the statement, taxed per taxpayer and never "
                     "across a family. An estimate for a qualified person to check; laid out, not advised on. Not recorded means not assessed.")}


async def brief(session: AsyncSession, firm: Firm, mandate: Mandate) -> dict:
    """The latest recorded year for a client's taxpayer, for the quarter report to carry as figures. Not assessed with none."""
    view = await overview(session, firm, mandate_id=mandate.id)
    mine = [t for t in view["taxpayers"] if any(c["mandate_id"] == str(mandate.id) for c in t["clients"])]
    if not mine:
        return {"state": "not_assessed", "said": "No realised-gain statement is recorded for this client."}
    t = mine[-1]
    return {"state": "recorded", "tax_year": t["tax_year"], "tax": t["tax"], "tax_incomplete": t["tax_incomplete"], "drag_points": t["drag_points"],
            "reported_return": t["reported_return"], "after_tax_return": t["after_tax_return"], "net_total": t["net_total"],
            "turnover_ratio": next((c["turnover_ratio"] for c in t["clients"] if c["mandate_id"] == str(mandate.id)), None),
            "said": "An estimate for a qualified person to check"}
