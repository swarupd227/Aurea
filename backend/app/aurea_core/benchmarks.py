"""What a benchmark instrument's closes are: a price alone, or a total return (B-503).

A person of the portfolio or research team records it from the document that says so; it is added, never edited, and
the latest stands. With nothing recorded, closes that all came from a market price feed are read as price only (the
feed's closes add no income), and anything else, an index symbol included, is "basis not recorded". Only a recorded
total return lets alpha stand beside a benchmark (`performance.benchmark_comparison`). Nothing here downloads, seeds
or values anything: a total return series from licensed data is B-509.
"""
from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time
from app.core.db import utcnow
from app.core.decision_rights import STAFF
from app.models.benchmarks import BenchmarkBasis
from app.models.enums import UserRole
from app.models.portfolio import Instrument, ModelPortfolio, Price
from app.models.tenant import Firm

PRICE_ONLY, TOTAL_RETURN, NOT_RECORDED = "price_only", "total_return", "not_recorded"
BASES = (PRICE_ONLY, TOTAL_RETURN)
LABELS = {PRICE_ONLY: "price only", TOTAL_RETURN: "total return", NOT_RECORDED: "basis not recorded"}
FEEDS = frozenset({"yahoo", "yahoo_history", "stooq", "alphavantage"})     # market price feeds: a close, no income
OWNERS = frozenset({UserRole.RESEARCH_CIO, UserRole.PORTFOLIO_TEAM})
READERS = STAFF
REFUSED_ROLE = "A benchmark's basis is recorded by the portfolio team or research."


class BenchmarkError(ValueError):
    """A refusal fit to show the person."""


def reading(row: BenchmarkBasis | None, symbol: str, sources: Iterable[str], firm: Firm | None = None) -> dict:
    """The basis that stands for one instrument, and where it comes from. `sources` are those of the closes held or used."""
    sources = {s for s in sources}
    if row is not None:
        basis, came = row.basis, "recorded"
    elif sources and sources <= FEEDS and not symbol.startswith("^"):     # an index level may or may not carry income
        basis, came = PRICE_ONLY, "feed"
    else:
        basis, came = NOT_RECORDED, None
    return {"basis": basis, "basis_label": LABELS[basis], "basis_from": came,
            "document": row.document if row else None, "recorded_by": row.recorded_by if row else None,
            "recorded_on": firm_time.today(firm, row.created_at).isoformat() if row and row.created_at else None}


async def standing(session: AsyncSession, instrument_ids: Iterable[uuid.UUID], *, firm_id: uuid.UUID) -> dict[uuid.UUID, BenchmarkBasis]:
    """The latest record for each instrument that has one."""
    ids = list(instrument_ids)
    if not ids:
        return {}
    rows = (await session.execute(select(BenchmarkBasis).where(
        BenchmarkBasis.firm_id == firm_id, BenchmarkBasis.instrument_id.in_(ids))
        .order_by(BenchmarkBasis.created_at.asc()))).scalars().all()
    return {r.instrument_id: r for r in rows}


async def _instrument(session: AsyncSession, firm_id: uuid.UUID, symbol: str) -> Instrument | None:
    return (await session.execute(select(Instrument).where(
        Instrument.firm_id == firm_id, Instrument.symbol == symbol))).scalar_one_or_none()


async def _held(session: AsyncSession, instrument: Instrument) -> list[tuple]:
    return list((await session.execute(select(Price.as_of, Price.source).where(
        Price.instrument_id == instrument.id).order_by(Price.as_of.asc()))).all())


async def _used_by(session: AsyncSession, firm_id: uuid.UUID) -> dict[str, list[str]]:
    """Which models name each symbol in their benchmark."""
    from app.aurea_core.performance import parse_benchmark

    out: dict[str, list[str]] = {}
    for m in (await session.execute(select(ModelPortfolio).where(
            ModelPortfolio.firm_id == firm_id).order_by(ModelPortfolio.name))).scalars().all():
        for symbol, _ in parse_benchmark(m.benchmark_symbol):
            out.setdefault(symbol, []).append(m.name)
    return out


async def view(session: AsyncSession, *, firm_id: uuid.UUID) -> dict:
    """Every symbol a model is compared with, or that has a record: what it is, its currency and the closes held."""
    used = await _used_by(session, firm_id)
    firm = await session.get(Firm, firm_id)
    recorded = (await session.execute(select(Instrument.symbol).join(
        BenchmarkBasis, BenchmarkBasis.instrument_id == Instrument.id).where(BenchmarkBasis.firm_id == firm_id))).scalars().all()
    items = []
    for symbol in sorted(set(used) | set(recorded)):
        instrument = await _instrument(session, firm_id, symbol)
        if instrument is None:
            items.append({"symbol": symbol, "name": None, "on_file": False, "currency": None, "closes": 0,
                          "first": None, "last": None, "sources": [], "synthetic": False, "used_by": used.get(symbol, []),
                          **reading(None, symbol, ())})
            continue
        held = await _held(session, instrument)
        sources = sorted({s for _, s in held})
        row = (await standing(session, [instrument.id], firm_id=firm_id)).get(instrument.id)
        items.append({"symbol": symbol, "name": instrument.name, "on_file": True, "currency": instrument.currency,
                      "closes": len(held), "first": held[0][0].isoformat() if held else None,
                      "last": held[-1][0].isoformat() if held else None, "sources": sources,
                      "synthetic": "synthetic" in sources, "used_by": used.get(symbol, []), **reading(row, symbol, sources, firm)})
    return {"benchmarks": items}


async def prepare(session: AsyncSession, *, firm_id: uuid.UUID, role: str, symbol=None, basis=None, document=None,
                  note=None) -> dict:
    """Every check the record makes, nothing written."""
    if str(role) not in OWNERS:
        raise BenchmarkError(REFUSED_ROLE)
    symbol = str(symbol or "").strip()
    instrument = await _instrument(session, firm_id, symbol) if symbol else None
    if instrument is None:
        raise BenchmarkError(f"No instrument with symbol '{symbol}' is on file. read_benchmarks lists the benchmarks in use.")
    basis = str(basis or "").strip().lower().replace(" ", "_").replace("-", "_")
    if basis not in BASES:
        raise BenchmarkError("Say whether the series is price_only or total_return.")
    document = " ".join(str(document or "").split())
    if not document:
        raise BenchmarkError("Name the document that says so: the index provider's methodology or the fund's factsheet.")
    note = " ".join(str(note or "").split()) or None
    if len(document) > 300 or len(note or "") > 300:
        raise BenchmarkError("Keep the document's name and the note to 300 characters each.")
    row = (await standing(session, [instrument.id], firm_id=firm_id)).get(instrument.id)
    if row is not None and (row.basis, row.document) == (basis, document):
        raise BenchmarkError("Nothing changes: this basis is already recorded from that document.")
    held = await _held(session, instrument)
    sources = sorted({s for _, s in held})
    return {"instrument": instrument, "basis": basis, "document": document, "note": note, "sources": sources,
            "before": reading(row, instrument.symbol, sources, await session.get(Firm, firm_id)), "used_by": (await _used_by(session, firm_id)).get(instrument.symbol, [])}


async def record(session: AsyncSession, *, firm_id: uuid.UUID, role: str, by: str, **given) -> dict:
    from app.provenance import ledger

    p = await prepare(session, firm_id=firm_id, role=role, **given)
    instrument = p["instrument"]
    row = BenchmarkBasis(firm_id=firm_id, instrument_id=instrument.id, basis=p["basis"], document=p["document"],
                         note=p["note"], recorded_by=by, created_at=utcnow())
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="benchmark_basis_recorded", actor=by, content={
        "instrument_id": str(instrument.id), "symbol": instrument.symbol, "basis": row.basis,
        "previous": p["before"]["basis"], "document": row.document})
    return {**(await view(session, firm_id=firm_id)), "recorded": instrument.symbol, "basis": row.basis,
            "basis_label": LABELS[row.basis], "recorded_on": (await firm_time.today_of(session, firm_id)).isoformat()}
