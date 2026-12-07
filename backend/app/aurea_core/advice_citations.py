"""Product facts cited on advice (B-564, India L200-7 item 8): the research or product records a recommendation relies on,
frozen as read.

The person names the products. For each, the records on file here that are dated on or before the day the advice was made
are read and kept with the recommendation: the research thesis, the shelf decision, the facts recorded from scheme
documents, the approval memo and the target market. Naming one record keeps that one alone. Nothing is summarised, worked
out or supplied: each fact is what another module holds, with that module's document, and a later version of a record
changes nothing already kept.

A recommendation reads **cited** when it names at least one product and every product named has a record; otherwise
**not cited**; one made before this was kept reads **not kept**. A product with nothing on file may still be named: it
blocks nothing, and the sample audit shows the file as not cited. Cited says a record is attached, not that it bears out
what the recommendation says: that is the reviewer's to read.
"""
from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, product_approval, product_distribution, research_file, scheme_facts
from app.models.portfolio import Instrument
from app.models.product_approval import ProductApprovalPart
from app.models.product_distribution import ProductTargetMarket
from app.models.shelf import ProductDecision

KINDS = {"research": "Research thesis", "shelf": "Shelf decision", "scheme": "Scheme documents", "memo": "Approval memo",
         "target_market": "Target market"}
_ALIASES = {"research_thesis": "research", "thesis": "research", "research_file": "research", "shelf_decision": "shelf",
            "scheme_documents": "scheme", "scheme_document": "scheme", "scheme_facts": "scheme", "approval_memo": "memo"}
STATES = {"cited": "cited", "not_cited": "not cited", "not_kept": "not kept"}
MOST_PRODUCTS = 10


class CitationError(ValueError):
    """A record that cannot be cited, with the reason."""


def state(citations: list | None) -> str:
    if citations is None:
        return "not_kept"
    return "cited" if citations and all(p.get("records") for p in citations) else "not_cited"


def parse(value: Any) -> list[tuple[str, str | None]]:
    """[(product as said, record kind or None for every record)], from a list of symbols or {symbol, record}."""
    if value in (None, "", []):
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = [value]
    items = [value] if isinstance(value, (str, dict)) else value
    if not isinstance(items, list):
        raise CitationError("Give each product relied on as {symbol, record}; record may be left out.")
    out: list[tuple[str, str | None]] = []
    for item in items:
        if isinstance(item, str):
            item = {"symbol": item}
        if not isinstance(item, dict):
            raise CitationError("Give each product relied on as {symbol, record}; record may be left out.")
        symbol = str(item.get("symbol") or item.get("product") or "").strip()
        if not symbol:
            raise CitationError("Name the product by its symbol or name.")
        kind = str(item.get("record") or "").strip().lower().replace(" ", "_").replace("-", "_") or None
        if kind is not None:
            kind = _ALIASES.get(kind, kind)
            if kind not in KINDS:
                raise CitationError(f"A record is one of: {', '.join(KINDS)}.")
        out.append((symbol, kind))
    return out


def _fact(label: str, value: Any) -> dict | None:
    return None if value in (None, "", [], {}) else {"label": label, "value": str(value)}


def _record(kind: str, ids: list, on: date, document: str | None, facts: list) -> dict:
    return {"kind": kind, "label": KINDS[kind], "record_ids": [str(i) for i in ids], "on": on.isoformat(), "document": document,
            "facts": [f for f in facts if f]}


async def _research(session: AsyncSession, firm_id: uuid.UUID, inst: Instrument, on: date) -> dict | None:
    rows = [t for t in await research_file.thesis_history(session, firm_id=firm_id, instrument_id=inst.id) if t.written_on <= on]
    if not rows:
        return None
    t = rows[-1]
    evidence = "; ".join(f"{e['finding']} ({e['source']}, {e['as_of']})" for e in t.evidence or [])
    return _record("research", [t.id], t.written_on, t.document, [
        _fact("Version", t.version), _fact("Segment", research_file.SEGMENTS.get(t.segment, t.segment)),
        _fact("Active or passive", research_file.CHOICES.get(t.choice, t.choice)), _fact("Why held", t.why),
        _fact("Would end it", t.would_end), _fact("Risks", t.risks), _fact("Evidence", evidence)])


async def _shelf(session: AsyncSession, firm_id: uuid.UUID, inst: Instrument, on: date) -> dict | None:
    d = (await session.execute(select(ProductDecision).where(
        ProductDecision.firm_id == firm_id, ProductDecision.instrument_id == inst.id, ProductDecision.reviewed_on <= on)
        .order_by(ProductDecision.reviewed_on.desc(), ProductDecision.created_at.desc()).limit(1))).scalars().first()
    if d is None:
        return None
    ratio = None if d.expense_ratio is None else f"{round(float(d.expense_ratio) * 100, 4):g}%"
    return _record("shelf", [d.id], d.reviewed_on, d.document, [
        _fact("Status", d.status), _fact("Rationale", d.rationale), _fact("Expense ratio", ratio),
        _fact("Share class", d.share_class), _fact("Tier", d.tier)])


def _scheme_value(key: str, facts) -> str | None:
    value = getattr(facts, key)
    if value is None:
        return None
    if key == "cap_segment":
        return scheme_facts.CAP_SEGMENTS.get(value, value)
    if key == "debt_kind":
        return scheme_facts.DEBT_KINDS.get(value, value)
    if key == "credit_profile":
        return ", ".join(f"{k.upper()} {round(v * 100, 2):g}%" for k, v in value.items())
    if key == "exit_load":
        return "; ".join(f"{round(s['rate'] * 100, 4):g}% within {s['within_days']} days" for s in value) or "None"
    if key == "inflow_status":
        return scheme_facts.INFLOWS.get(value, value) + (f": {facts.inflow_note}" if facts.inflow_note else "")
    if key == "aum":
        return f"{value / scheme_facts.CRORE:,.2f} crore rupees" + (f" on {facts.aum_on.isoformat()}" if facts.aum_on else "")
    if key == "manager_name":
        return value + (f", since {facts.manager_since.isoformat()}" if facts.manager_since else "")
    return str(value)


async def _scheme(session: AsyncSession, firm_id: uuid.UUID, inst: Instrument, on: date) -> dict | None:
    rows = [r for r in await scheme_facts.history(session, firm_id=firm_id, instrument_id=inst.id) if r.as_of <= on]
    if not rows:
        return None
    standing = scheme_facts._stand(inst.id, rows)
    lines = []
    for key, label in scheme_facts.LABELS.items():
        source = standing.sources.get(key)
        if source is not None:
            lines.append(_fact(label, _scheme_value(key, standing)))
    if not lines:
        return None
    documents = sorted({f"{s.document} ({s.as_of.isoformat()})" for s in standing.sources.values()})
    return _record("scheme", [r.id for r in rows], max(s.as_of for s in standing.sources.values()), "; ".join(documents), lines)


async def _memo(session: AsyncSession, firm_id: uuid.UUID, inst: Instrument, on: date) -> dict | None:
    rows = (await session.execute(select(ProductApprovalPart).where(
        ProductApprovalPart.firm_id == firm_id, ProductApprovalPart.instrument_id == inst.id, ProductApprovalPart.recorded_on <= on)
        .order_by(ProductApprovalPart.created_at))).scalars().all()
    latest = {r.part: r for r in rows}
    if not latest:
        return None
    parts = [latest[k] for k in product_approval.PARTS if k in latest]
    return _record("memo", [r.id for r in parts], max(r.recorded_on for r in parts),
                   "; ".join(sorted({r.document for r in parts})),
                   [_fact(product_approval.LABELS[r.part], r.summary) for r in parts])


async def _target_market(session: AsyncSession, firm_id: uuid.UUID, inst: Instrument, on: date) -> dict | None:
    tm = (await session.execute(select(ProductTargetMarket).where(
        ProductTargetMarket.firm_id == firm_id, ProductTargetMarket.instrument_id == inst.id, ProductTargetMarket.as_of <= on)
        .order_by(ProductTargetMarket.version.desc()).limit(1))).scalars().first()
    if tm is None:
        return None
    return _record("target_market", [tm.id], tm.as_of, tm.document, [
        _fact("Version", tm.version), _fact("Risk profiles", ", ".join(tm.risk_profiles or [])), _fact("Minimum capacity", tm.min_capacity),
        _fact("Minimum horizon in years", tm.min_horizon_years),
        _fact("Minimum investment", None if tm.min_investment is None else f"{tm.currency or ''} {float(tm.min_investment):,.0f}".strip()),
        _fact("Liquidity", tm.liquidity), _fact("Lock-in years", tm.lock_years), _fact("Complexity", tm.complexity),
        _fact("Conflict", None if tm.conflict == "none" else tm.conflict.replace("_", " "))])


_READERS = {"research": _research, "shelf": _shelf, "scheme": _scheme, "memo": _memo, "target_market": _target_market}


async def prepare(session: AsyncSession, firm_id: uuid.UUID, value: Any, *, on: date) -> list[dict]:
    """What would be kept with a recommendation made on `on`. Reads only. A record asked for by kind and not on file is
    refused; a product named without one keeps whatever there is, which may be nothing."""
    wanted: dict[uuid.UUID, tuple[Instrument, list]] = {}
    for symbol, kind in parse(value):
        try:
            inst = await product_distribution.instrument(session, firm_id, symbol)
        except product_distribution.DistributionError as exc:
            raise CitationError(f"{symbol}: {exc}")
        wanted.setdefault(inst.id, (inst, []))[1].append(kind)
    if len(wanted) > MOST_PRODUCTS:
        raise CitationError(f"Name at most {MOST_PRODUCTS} products on one recommendation.")
    out = []
    for inst, kinds in wanted.values():
        every = None in kinds
        records = []
        for kind, read in _READERS.items():
            if not every and kind not in kinds:
                continue
            found = await read(session, firm_id, inst, on)
            if found is None and kind in kinds:
                raise CitationError(f"{inst.symbol} has no {KINDS[kind].lower()} on file dated on or before {firm_time.spoken(on)}, "
                                    "so it cannot be cited.")
            if found:
                records.append(found)
        out.append({"instrument_id": str(inst.id), "symbol": inst.symbol, "name": inst.name, "records": records})
    return out


def text(citations: list | None) -> str:
    """The citations as one line for a Confirm card."""
    if citations is None:
        return "Not kept: recorded before the record carried them"
    if not citations:
        return "None"
    said = []
    for p in citations:
        records = ", ".join(f"{r['label']} of {firm_time.spoken(date.fromisoformat(r['on']))} ({r['document'] or 'no document named'})"
                            for r in p["records"])
        said.append(f"{p['symbol']}: {records or 'nothing on file'}")
    return "; ".join(said)
