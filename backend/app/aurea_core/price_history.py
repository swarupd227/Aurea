"""Price and reference history from a file a person supplies, so returns can be measured (B-444).

A person loads a scheme's NAV history, or another instrument's price history, from a file they obtained themselves.
Nothing here downloads anything: there is no automated AMFI history fetch (an owner decision on terms of use) and no
index series (a licence from its provider).

**A supplied price never values or fills anything.** It is kept in `price_history_point`, never in `price`. Valuation,
orders, billing, performance and every other reader of `price` cannot see it, so it cannot overwrite a price the product
holds, make a holding look priced or let an order fill. It is read only through `read_series`.

**A price the product holds wins.** Where a date has a real price in `price` (a feed's quote or an AMFI NAV) and the
file says something else, the row is not stored and is listed as a difference. A real price that arrives later also
wins, and the disagreement shows on the series. A placeholder or a stated valuation in `price` is not a real price: it
is left as it is and is never part of a series.

**Added, never edited.** A date already loaded from a standing file is not loaded twice; a different figure for it is
listed and not stored. A mistaken file is withdrawn as a whole, with a reason: its points stop being read and a
corrected file can then be loaded. Nothing is interpolated, carried forward or filled.

The read API for a measure built on this (B-445):

    series = await read_series(session, [instrument_id, ...], firm_id=firm.id, start=None, end=None)
    series[instrument_id].points   # ascending, at most one per date, only dates somebody actually has
    point.on, point.value, point.basis ("fetched" | "supplied_file"), point.source, point.import_id
    series[instrument_id].coverage(), .differences, .imports (who loaded each file, when, from what)
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time
from app.core.decision_rights import STAFF
from app.models.enums import MarketType, UserRole
from app.models.identity import AuditEvent, User
from app.models.portfolio import Instrument, Price
from app.models.price_history import PriceHistoryPoint, PriceImport
from app.models.tenant import Firm

# The two bases a point of a series can stand on.
FETCHED = "fetched"
FILE = "supplied_file"

# Staff read; a client never does. Operations, who look after prices, and the two research desks load and withdraw.
READERS = frozenset(str(r) for r in STAFF if r != UserRole.SUPERADMIN)
LOADERS = frozenset(str(r) for r in (UserRole.OPERATIONS, UserRole.PORTFOLIO_TEAM, UserRole.RESEARCH_CIO, UserRole.ADMIN))
REFUSED_ROLE = ("Price history is loaded and withdrawn by operations, the portfolio team, research or an administrator.")

PAGE = "page"
CONVERSATION = "conversation"
MAX_CHARS = 20_000_000
MAX_ROWS = 200_000
# Through the conversation the Confirm card shows every point it would add, so only a short list goes that way.
CONVERSATION_MAX_ROWS = 60
LISTED_DIFFERENCES = 100

AMFI_FORMAT = "amfi_history"
CSV_FORMAT = "csv"
FORMAT_TEXT = {AMFI_FORMAT: "AMFI NAV file", CSV_FORMAT: "CSV"}

# Rows that are not stored, and why, in the words a chip shows.
SKIPPED_TEXT = {
    "unknown_code": "code not on the instrument list",
    "matches_two": "code on two instruments",
    "private": "private holding, valued by its statement",
    "other_instrument": "another instrument",
    "other_currency": "another currency",
    "no_identifier": "no instrument named",
    "unreadable_date": "date not read",
    "unreadable_value": "no readable value",
    "wrong_columns": "wrong number of columns",
}
NO_EFFECT = "Adds history for measuring returns; values no holding, fills no order and changes no price already held"

_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DAY_MONTH = re.compile(r"^\d{1,2}-[A-Za-z]{3}-\d{4}$")
_NUMBER = re.compile(r"^\d+(\.\d+)?$")
_SIX = Decimal("0.000001")
_LIMIT = Decimal("10000000000000")  # Numeric(20, 6)


class PriceHistoryError(Exception):
    """A load or withdrawal that is refused, with a reason fit to show the person."""


# ── Reading the file ─────────────────────────────────────────────────────────────────────

@dataclass
class _Row:
    key_kind: str | None  # amfi_code | isin | symbol | None (the file names no instrument)
    key: str | None
    name: str | None  # the name the file itself writes, shown beside ours so a wrong code is seen
    on: date
    value: Decimal
    places: int
    currency: str | None


def _date(text: str) -> date | None:
    """YYYY-MM-DD or 01-Jan-2024. Anything that could be read two ways (01/02/2024) is not read."""
    try:
        if _ISO.match(text):
            found = date.fromisoformat(text)
        elif _DAY_MONTH.match(text):
            found = datetime.strptime(text, "%d-%b-%Y").date()
        else:
            return None
    except ValueError:
        return None
    return found if found.year >= 1900 else None


def _value(text: str) -> tuple[Decimal, int] | None:
    """A plain positive decimal and the places it was written to. No separators: "12,5" is never guessed at."""
    if not _NUMBER.match(text):
        return None
    number = Decimal(text)
    if number >= _LIMIT:
        return None
    stored = number.quantize(_SIX, rounding=ROUND_HALF_UP)
    if stored <= 0:
        return None
    written = len(text.split(".")[1]) if "." in text else 0
    return stored, min(max(written, 2), 6)


def _norm(heading: str) -> str:
    return " ".join(heading.replace("_", " ").strip().lower().split())


def _amfi_header(lines: list[str]) -> tuple[int, list[str]] | None:
    for n, line in enumerate(lines[:50]):
        if ";" in line:
            heads = [_norm(h) for h in line.split(";")]
            if {"scheme code", "net asset value", "date"} <= set(heads):
                return n, heads
    return None


def _parse_amfi(lines: list[str], start: int, heads: list[str]) -> tuple[list[_Row], Counter, int]:
    """AMFI's semicolon file, read by its own column headings. Lines with no ";" are its section and fund-house titles."""
    code_at, nav_at, date_at = heads.index("scheme code"), heads.index("net asset value"), heads.index("date")
    name_at = heads.index("scheme name") if "scheme name" in heads else None
    rows, bad, seen = [], Counter(), 0
    for line in lines[start + 1:]:
        if ";" not in line:
            continue
        parts = [p.strip() for p in line.split(";")]
        if [_norm(p) for p in parts] == heads:
            continue
        seen += 1
        if len(parts) != len(heads):
            bad["wrong_columns"] += 1
            continue
        code = parts[code_at]
        if not code.isdigit():
            bad["no_identifier"] += 1
            continue
        on = _date(parts[date_at])
        if on is None:
            bad["unreadable_date"] += 1
            continue
        value = _value(parts[nav_at])
        if value is None:
            bad["unreadable_value"] += 1
            continue
        rows.append(_Row("amfi_code", code, parts[name_at] if name_at is not None else None, on, value[0], value[1], "INR"))
    return rows, bad, seen


_VALUE_HEADS = ("close", "nav", "value", "price", "net asset value")
_KEY_HEADS = {"symbol": "symbol", "isin": "isin", "amfi code": "amfi_code", "scheme code": "amfi_code"}


def _parse_csv(text: str) -> tuple[list[_Row], Counter, int]:
    try:
        table = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    except csv.Error as exc:
        raise PriceHistoryError(f"The file could not be read as CSV: {exc}.")
    heads = [_norm(h) for h in table[0]] if table else []
    values = [h for h in heads if h in _VALUE_HEADS]
    keys = [h for h in heads if h in _KEY_HEADS]
    if heads.count("date") != 1 or len(values) != 1 or len(keys) > 1:
        raise PriceHistoryError(
            "The columns were not recognised. A CSV needs a header row with one 'date' column, exactly one of 'close', 'nav', "
            "'value' or 'price', and at most one of 'symbol', 'isin' or 'amfi_code' ('currency' is optional). AMFI's "
            "semicolon file is read by its 'Scheme Code', 'Net Asset Value' and 'Date' headings.")
    date_at, value_at = heads.index("date"), heads.index(values[0])
    key_at = heads.index(keys[0]) if keys else None
    currency_at = heads.index("currency") if "currency" in heads else None
    name_at = heads.index("scheme name") if "scheme name" in heads else (heads.index("name") if "name" in heads else None)
    rows, bad, seen = [], Counter(), 0
    for parts in table[1:]:
        parts = [p.strip() for p in parts]
        seen += 1
        if len(parts) != len(heads):
            bad["wrong_columns"] += 1
            continue
        key = parts[key_at] if key_at is not None else None
        if key_at is not None and not key:
            bad["no_identifier"] += 1
            continue
        on = _date(parts[date_at])
        if on is None:
            bad["unreadable_date"] += 1
            continue
        value = _value(parts[value_at])
        if value is None:
            bad["unreadable_value"] += 1
            continue
        currency = (parts[currency_at] or None) if currency_at is not None else None
        if currency and currency.islower():  # "GBp" is pence, not pounds, so mixed case is left as written
            currency = currency.upper()
        rows.append(_Row(_KEY_HEADS[keys[0]] if keys else None, key, parts[name_at] if name_at is not None else None, on,
                         value[0], value[1], currency))
    return rows, bad, seen


def parse(text: str) -> tuple[str, list[_Row], Counter, int]:
    """(format, readable rows, unreadable rows by reason, data rows seen)."""
    clean = (text or "").lstrip(chr(0xFEFF)).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not clean:
        raise PriceHistoryError("The file is empty.")
    if len(clean) > MAX_CHARS:
        raise PriceHistoryError("The file is too large to load at once; split it into smaller files.")
    lines = clean.split("\n")
    header = _amfi_header(lines)
    if header:
        fmt, (rows, bad, seen) = AMFI_FORMAT, _parse_amfi(lines, *header)
    else:
        fmt, (rows, bad, seen) = CSV_FORMAT, _parse_csv(clean)
    if seen > MAX_ROWS:
        raise PriceHistoryError(f"The file has {seen:,} rows; load at most {MAX_ROWS:,} at once.")
    if not seen:
        raise PriceHistoryError("The file has a header and no rows.")
    return fmt, rows, bad, seen


# ── Working out what a file would add ────────────────────────────────────────────────────

def _figure(value) -> str:
    """A stored figure as it is shown: no trailing zeros beyond two places."""
    text = f"{Decimal(str(value)).quantize(_SIX, rounding=ROUND_HALF_UP):f}"
    whole, _, part = text.partition(".")
    return f"{whole}.{part.rstrip('0').ljust(2, '0')}"


def _agrees(said, held, places: int) -> bool:
    step = Decimal(1).scaleb(-places)
    return Decimal(str(said)).quantize(step, rounding=ROUND_HALF_UP) == Decimal(str(held)).quantize(step, rounding=ROUND_HALF_UP)


def _said(value: str | None, limit: int, what: str) -> str | None:
    text = " ".join((value or "").split())
    if len(text) > limit:
        raise PriceHistoryError(f"{what} is at most {limit} characters.")
    return text or None


@dataclass
class _Plan:
    file_format: str
    digest: str
    file_name: str | None
    source_note: str | None
    counts: dict
    adds: list = field(default_factory=list)  # (Instrument, _Row)
    differences: list = field(default_factory=list)
    instruments: list = field(default_factory=list)  # per instrument, for the card and the page
    unknown: list = field(default_factory=list)


async def prepare(session: AsyncSession, firm_id: uuid.UUID, *, role: str, text: str, source_note: str | None = None,
                  file_name: str | None = None, symbol: str | None = None, channel: str = PAGE,
                  require_source: bool = True, lock: bool = False) -> _Plan:
    """Everything a load would do, and every reason it would be refused. Writes nothing."""
    if str(role) not in LOADERS:
        raise PriceHistoryError(REFUSED_ROLE)
    note = _said(source_note, 300, "Where the file came from")
    if require_source and (note is None or len(note) < 3):
        raise PriceHistoryError("Say where the file came from: who published it and how you got it.")
    name = _said(file_name, 200, "The file name")
    fmt, rows, bad, seen = parse(text)
    if channel == CONVERSATION and seen > CONVERSATION_MAX_ROWS:
        raise PriceHistoryError(f"That is {seen:,} rows. Through the conversation at most {CONVERSATION_MAX_ROWS} are loaded, so "
                                "that every figure can be checked on the card; load the file on the Prices page.")

    firm = await session.get(Firm, firm_id)
    if firm is None:
        raise PriceHistoryError("Firm not found.")
    today = firm_time.today(firm)
    held = (await session.execute(select(Instrument).where(Instrument.firm_id == firm_id))).scalars().all()
    index: dict[tuple[str, str], list[Instrument]] = defaultdict(list)
    for i in held:
        tags = i.values_tags or {}
        index[("symbol", i.symbol.upper())].append(i)
        for kind in ("amfi_code", "isin"):
            if tags.get(kind):
                index[(kind, str(tags[kind]).strip().upper())].append(i)
    asked = None
    if (symbol or "").strip():
        found = index.get(("symbol", symbol.strip().upper()))
        if not found:
            raise PriceHistoryError(f"No instrument '{symbol.strip()[:32]}' is on the firm's list.")
        asked = found[0]
    if asked is None and any(r.key_kind is None for r in rows):
        raise PriceHistoryError("The file does not name its instrument; say which instrument (symbol) it is for.")

    skipped = Counter(bad)
    unknown: dict[str, str | None] = {}
    matched: list[tuple[Instrument, _Row]] = []
    for row in rows:
        if row.key_kind is None:
            instrument = asked
        else:
            found = index.get((row.key_kind, row.key.upper()), [])
            if not found:
                skipped["unknown_code"] += 1
                unknown.setdefault(row.key, row.name)
                continue
            if len(found) > 1:
                skipped["matches_two"] += 1
                continue
            instrument = found[0]
            if asked is not None and instrument.id != asked.id:
                skipped["other_instrument"] += 1
                continue
        if str(instrument.market_type) == str(MarketType.PRIVATE):
            skipped["private"] += 1
        elif row.currency is not None and row.currency != (instrument.currency or "").upper():
            skipped["other_currency"] += 1
        else:
            matched.append((instrument, row))

    ahead = sorted((r.on, i.symbol) for i, r in matched if r.on > today)
    if ahead:
        raise PriceHistoryError(f"The file has {len(ahead)} row(s) dated after today ({firm_time.spoken(today)}), the first "
                                f"{firm_time.spoken(ahead[0][0])} for {ahead[0][1]}. Nothing was loaded; check the file.")

    by_day: dict[tuple[uuid.UUID, date], list[tuple[Instrument, _Row]]] = defaultdict(list)
    for instrument, row in matched:
        by_day[(instrument.id, row.on)].append((instrument, row))
    ids = sorted({i for i, _ in by_day}, key=str)
    real: dict[tuple[uuid.UUID, date], tuple[Decimal, str]] = {}
    placeholder: set[tuple[uuid.UUID, date]] = set()
    loaded: dict[tuple[uuid.UUID, date], Decimal] = {}
    if ids:
        if lock:  # two loads of the same dates wait for each other
            # FOR NO KEY UPDATE: a price fetch writing rows that reference the instrument is not held up.
            await session.execute(select(Instrument.id).where(Instrument.id.in_(ids)).order_by(Instrument.id)
                                  .with_for_update(key_share=True))
        first, last = min(d for _, d in by_day), max(d for _, d in by_day)
        for p in (await session.execute(select(Price).where(
                Price.firm_id == firm_id, Price.instrument_id.in_(ids), Price.as_of >= first, Price.as_of <= last))).scalars().all():
            if p.is_real:
                real[(p.instrument_id, p.as_of)] = (Decimal(str(p.close)), p.source)
            else:
                placeholder.add((p.instrument_id, p.as_of))
        for iid, on, value in (await session.execute(
                select(PriceHistoryPoint.instrument_id, PriceHistoryPoint.as_of, PriceHistoryPoint.value)
                .join(PriceImport, PriceImport.id == PriceHistoryPoint.import_id)
                .where(PriceHistoryPoint.firm_id == firm_id, PriceImport.withdrawn_on.is_(None),
                       PriceHistoryPoint.instrument_id.in_(ids), PriceHistoryPoint.as_of >= first,
                       PriceHistoryPoint.as_of <= last))).all():
            loaded[(iid, on)] = Decimal(str(value))

    counts = Counter(added=0, already_on_file=0, repeated_in_file=0, agrees_with_fetched=0, differs_from_fetched=0,
                     differs_from_loaded=0, two_values_in_file=0, beside_placeholder=0)
    adds, differences = [], []
    per: dict[uuid.UUID, dict] = {}

    def line(instrument: Instrument, row: _Row) -> dict:
        return per.setdefault(instrument.id, {
            "instrument_id": str(instrument.id), "symbol": instrument.symbol, "name": instrument.name,
            "name_in_file": row.name, "currency": instrument.currency, "add": 0, "first": None, "last": None,
            "agrees": 0, "differs": 0, "already": 0, "points": []})

    def differ(kind: str, instrument: Instrument, on: date, file_value: str, held_value: str | None, held_source: str | None) -> None:
        differences.append({"kind": kind, "symbol": instrument.symbol, "on": on.isoformat(), "file_value": file_value,
                            "held_value": held_value, "held_source": held_source})

    for key in sorted(by_day, key=lambda k: (by_day[k][0][0].symbol, k[1])):
        group = by_day[key]
        instrument, row = group[0]
        entry = line(instrument, row)
        if len({r.value for _, r in group}) > 1:  # which is right is not for us to pick
            counts["two_values_in_file"] += len(group)
            entry["differs"] += 1
            differ("two_values_in_file", instrument, row.on, " and ".join(sorted({_figure(r.value) for _, r in group})), None, None)
            continue
        counts["repeated_in_file"] += len(group) - 1
        if key in real:
            if _agrees(row.value, real[key][0], row.places):
                counts["agrees_with_fetched"] += 1
                entry["agrees"] += 1
            else:
                counts["differs_from_fetched"] += 1
                entry["differs"] += 1
                differ("differs_from_fetched", instrument, row.on, _figure(row.value), _figure(real[key][0]), real[key][1])
        elif key in loaded:
            if loaded[key] == row.value:
                counts["already_on_file"] += 1
                entry["already"] += 1
            else:
                counts["differs_from_loaded"] += 1
                entry["differs"] += 1
                differ("differs_from_loaded", instrument, row.on, _figure(row.value), _figure(loaded[key]), FILE)
        else:
            counts["added"] += 1
            counts["beside_placeholder"] += 1 if key in placeholder else 0
            adds.append((instrument, row))
            entry["add"] += 1
            entry["first"] = entry["first"] or row.on.isoformat()
            entry["last"] = row.on.isoformat()
            if seen <= CONVERSATION_MAX_ROWS:
                entry["points"].append({"on": row.on.isoformat(), "value": _figure(row.value)})

    return _Plan(
        file_format=fmt, digest=hashlib.sha256((text or "").strip().encode("utf-8")).hexdigest(), file_name=name,
        source_note=note, counts={"rows": seen, **counts, "skipped": {k: v for k, v in skipped.items() if v},
                                  "unknown_codes": len(unknown)},
        adds=adds, differences=differences, instruments=sorted(per.values(), key=lambda r: r["symbol"]),
        unknown=[{"code": k, "name": v} for k, v in list(unknown.items())[:20]])


def _nothing_to_add(plan: _Plan) -> str:
    c = plan.counts
    parts = [f"{c['agrees_with_fetched']} agree with a price already fetched" if c["agrees_with_fetched"] else None,
             f"{c['already_on_file']} are already loaded" if c["already_on_file"] else None,
             f"{c['differs_from_fetched']} differ from a fetched price, which stands" if c["differs_from_fetched"] else None,
             f"{c['differs_from_loaded']} differ from a loaded file, which stands until it is withdrawn" if c["differs_from_loaded"] else None,
             f"{c['two_values_in_file']} give two figures for one date" if c["two_values_in_file"] else None,
             *(f"{v} {SKIPPED_TEXT[k]}" for k, v in c["skipped"].items())]
    return f"Nothing in this file would be added ({c['rows']} row(s): {'; '.join(p for p in parts if p)}). Nothing was recorded."


def preview_view(plan: _Plan) -> dict:
    """What the page shows before a person confirms."""
    return {"preview": True, "file_name": plan.file_name, "format": plan.file_format, "format_text": FORMAT_TEXT[plan.file_format],
            "counts": plan.counts, "instruments": plan.instruments, "differences": plan.differences[:LISTED_DIFFERENCES],
            "unknown": plan.unknown, "can_load": bool(plan.adds)}


def import_view(row: PriceImport) -> dict:
    return {"import_id": str(row.id), "file_name": row.file_name, "source_note": row.source_note, "format": row.file_format,
            "format_text": FORMAT_TEXT.get(row.file_format, row.file_format), "channel": row.channel,
            "loaded_by": row.loaded_by_name, "loaded_by_email": row.loaded_by, "loaded_by_role": row.loaded_by_role,
            "loaded_on": row.loaded_on.isoformat(), "counts": row.counts or {},
            "withdrawn": None if row.withdrawn_on is None else {"on": row.withdrawn_on.isoformat(), "by": row.withdrawn_by,
                                                                "reason": row.withdrawn_reason}}


async def load(session: AsyncSession, firm_id: uuid.UUID, *, by: User, role: str, text: str, source_note: str | None,
               file_name: str | None = None, symbol: str | None = None, channel: str = PAGE) -> dict:
    """Store the dates the file adds, with who loaded it and from what. The caller commits."""
    plan = await prepare(session, firm_id, role=role, text=text, source_note=source_note, file_name=file_name,
                         symbol=symbol, channel=channel, lock=True)
    if not plan.adds:
        raise PriceHistoryError(_nothing_to_add(plan))
    firm = await session.get(Firm, firm_id)
    row = PriceImport(
        firm_id=firm_id, channel=channel, file_name=plan.file_name, source_note=plan.source_note, file_format=plan.file_format,
        digest=plan.digest, loaded_by=by.email, loaded_by_name=by.full_name, loaded_by_role=str(role),
        loaded_on=firm_time.today(firm), counts=plan.counts, differences=plan.differences[:LISTED_DIFFERENCES])
    session.add(row)
    await session.flush()
    session.add_all([PriceHistoryPoint(firm_id=firm_id, import_id=row.id, instrument_id=i.id, as_of=r.on, value=r.value,
                                       currency=(i.currency or "").upper()[:3], places=r.places) for i, r in plan.adds])
    session.add(AuditEvent(firm_id=firm_id, actor_id=by.id, actor_email=by.email, event_type="price.history_loaded",
                           subject=(plan.file_name or "Price history from a file")[:200],
                           detail={"import_id": str(row.id), "source_note": plan.source_note, "channel": channel,
                                   "digest": plan.digest, "counts": plan.counts,
                                   "instruments": [r["symbol"] for r in plan.instruments if r["add"]][:50]}))
    await session.flush()
    return {**import_view(row), "instruments": plan.instruments, "differences": row.differences, "unknown": plan.unknown}


async def prepare_withdrawal(session: AsyncSession, import_id, *, firm_id: uuid.UUID, role: str, reason: str | None,
                             lock: bool = False) -> tuple[PriceImport, str, list[dict]]:
    if str(role) not in LOADERS:
        raise PriceHistoryError(REFUSED_ROLE)
    try:
        wanted = uuid.UUID(str(import_id))
    except (TypeError, ValueError):
        raise PriceHistoryError("import_id must be an id from read_price_history.")
    query = select(PriceImport).where(PriceImport.id == wanted, PriceImport.firm_id == firm_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = (await session.execute(query)).scalar_one_or_none()
    if row is None:
        raise PriceHistoryError("No such file is on record.")
    if row.withdrawn_on is not None:
        raise PriceHistoryError(f"That file was already withdrawn on {firm_time.spoken(row.withdrawn_on)}.")
    why = " ".join((reason or "").split())
    if len(why) < 3:
        raise PriceHistoryError("Give the reason for withdrawing the file.")
    if len(why) > 1000:
        raise PriceHistoryError("The reason is at most 1000 characters.")
    reach = [{"symbol": s, "points": n, "first": a.isoformat(), "last": b.isoformat()} for s, n, a, b in (await session.execute(
        select(Instrument.symbol, func.count(PriceHistoryPoint.id), func.min(PriceHistoryPoint.as_of), func.max(PriceHistoryPoint.as_of))
        .join(PriceHistoryPoint, PriceHistoryPoint.instrument_id == Instrument.id)
        .where(PriceHistoryPoint.firm_id == firm_id, PriceHistoryPoint.import_id == row.id)
        .group_by(Instrument.symbol).order_by(Instrument.symbol))).all()]
    return row, why, reach


async def withdraw(session: AsyncSession, import_id, *, firm_id: uuid.UUID, by: User, role: str, reason: str | None) -> dict:
    """Stop reading a file's points. The record and the points stay. The caller commits."""
    row, why, reach = await prepare_withdrawal(session, import_id, firm_id=firm_id, role=role, reason=reason, lock=True)
    firm = await session.get(Firm, firm_id)
    row.withdrawn_on, row.withdrawn_by, row.withdrawn_reason = firm_time.today(firm), by.email, why
    session.add(AuditEvent(firm_id=firm_id, actor_id=by.id, actor_email=by.email, event_type="price.history_withdrawn",
                           subject=(row.file_name or "Price history from a file")[:200],
                           detail={"import_id": str(row.id), "reason": why, "instruments": reach[:50]}))
    await session.flush()
    return {**import_view(row), "instruments": reach}


# ── Reading a series ─────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Point:
    on: date
    value: float
    basis: str  # FETCHED or FILE
    source: str  # the feed's name on a fetched price ("amfi", "yahoo"); "supplied_file" for a file's
    import_id: uuid.UUID | None = None


@dataclass
class Series:
    """One instrument's dated values: real prices the product holds, and a file's only where it holds none."""

    instrument_id: uuid.UUID
    symbol: str
    name: str
    currency: str
    points: list[Point] = field(default_factory=list)
    # Dates where a standing file says other than a real price that arrived after it was loaded. The real price is used.
    differences: list[dict] = field(default_factory=list)
    # Points in another currency than the instrument's, left out rather than mixed in.
    other_currency: int = 0
    # The files the points came from: {import_id: {file_name, source_note, loaded_by, loaded_on, ...}}.
    imports: dict[uuid.UUID, dict] = field(default_factory=dict)

    def coverage(self) -> dict:
        by = Counter(p.basis for p in self.points)
        return {"points": len(self.points), "first": self.points[0].on.isoformat() if self.points else None,
                "last": self.points[-1].on.isoformat() if self.points else None,
                "fetched": by[FETCHED], "from_file": by[FILE]}


async def read_series(session: AsyncSession, instrument_ids: Iterable[uuid.UUID], *, firm_id: uuid.UUID,
                      start: date | None = None, end: date | None = None) -> dict[uuid.UUID, Series]:
    """Each of the firm's instruments asked for, with its series (empty where nothing is held). Another firm's id is left
    out. Only real prices and standing files; nothing is interpolated, so a gap in the dates is a gap in what is held."""
    wanted = list(set(instrument_ids))
    if not wanted:
        return {}
    out = {i.id: Series(i.id, i.symbol, i.name, (i.currency or "").upper()) for i in (await session.execute(
        select(Instrument).where(Instrument.firm_id == firm_id, Instrument.id.in_(wanted)))).scalars().all()}
    if not out:
        return {}

    def within(column):
        return [c for c in (column >= start if start else None, column <= end if end else None) if c is not None]

    days: dict[uuid.UUID, dict[date, Point]] = defaultdict(dict)
    for iid, on, close, currency, source in (await session.execute(
            select(Price.instrument_id, Price.as_of, Price.close, Price.currency, Price.source)
            .where(Price.firm_id == firm_id, Price.instrument_id.in_(list(out)), Price.is_real.is_(True), *within(Price.as_of)))).all():
        if currency != out[iid].currency:  # "GBp" (pence) is not "GBP"
            out[iid].other_currency += 1
            continue
        days[iid][on] = Point(on, float(close), FETCHED, source)
    used: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    files: dict[uuid.UUID, PriceImport] = {}
    for p, row in (await session.execute(
            select(PriceHistoryPoint, PriceImport).join(PriceImport, PriceImport.id == PriceHistoryPoint.import_id)
            .where(PriceHistoryPoint.firm_id == firm_id, PriceHistoryPoint.instrument_id.in_(list(out)),
                   PriceImport.withdrawn_on.is_(None), *within(PriceHistoryPoint.as_of))
            .order_by(PriceImport.created_at, PriceImport.id))).all():
        series = out[p.instrument_id]
        if p.currency != series.currency:
            series.other_currency += 1
            continue
        held = days[p.instrument_id].get(p.as_of)
        if held is None:
            days[p.instrument_id][p.as_of] = Point(p.as_of, float(p.value), FILE, FILE, row.id)
            used[p.instrument_id].add(row.id)
            files[row.id] = row
        elif held.basis == FETCHED and not _agrees(p.value, Decimal(str(held.value)), p.places):
            series.differences.append({"on": p.as_of.isoformat(), "file_value": float(p.value), "fetched_value": held.value,
                                       "source": held.source, "import_id": str(row.id)})
    for iid, series in out.items():
        series.points = [days[iid][d] for d in sorted(days[iid])]
        series.differences.sort(key=lambda d: d["on"])
        series.imports = {i: import_view(files[i]) for i in used[iid]}
    return out


# ── What a person reads ──────────────────────────────────────────────────────────────────

async def imports_of(session: AsyncSession, firm_id: uuid.UUID, *, limit: int = 50) -> list[PriceImport]:
    return list((await session.execute(select(PriceImport).where(PriceImport.firm_id == firm_id)
                                       .order_by(PriceImport.created_at.desc(), PriceImport.id).limit(limit))).scalars().all())


async def for_firm(session: AsyncSession, firm_id: uuid.UUID) -> dict:
    """The instruments with history from a file, what each series covers, and the files themselves."""
    ids = (await session.execute(
        select(PriceHistoryPoint.instrument_id).join(PriceImport, PriceImport.id == PriceHistoryPoint.import_id)
        .where(PriceHistoryPoint.firm_id == firm_id, PriceImport.withdrawn_on.is_(None)).distinct())).scalars().all()
    series = await read_series(session, ids, firm_id=firm_id)
    rows = [{"instrument_id": str(s.instrument_id), "symbol": s.symbol, "name": s.name, "currency": s.currency,
             **s.coverage(), "differences": len(s.differences)} for s in series.values()]
    imports = await imports_of(session, firm_id)
    total = (await session.execute(select(func.count()).select_from(PriceImport).where(PriceImport.firm_id == firm_id))).scalar_one()
    return {"scope": "firm", "instruments": sorted(rows, key=lambda r: r["symbol"]),
            "imports": [import_view(r) for r in imports], "imports_total": total}


async def for_instrument(session: AsyncSession, firm_id: uuid.UUID, symbol: str, *, shown: int = 30) -> dict:
    """One instrument's series: what it covers, its latest points with the basis of each, and every difference."""
    wanted = (symbol or "").strip()
    instrument = (await session.execute(select(Instrument).where(
        Instrument.firm_id == firm_id, func.upper(Instrument.symbol) == wanted.upper()))).scalars().first()
    if instrument is None:
        raise PriceHistoryError(f"No instrument '{wanted[:32]}' is on the firm's list.")
    series = (await read_series(session, [instrument.id], firm_id=firm_id))[instrument.id]
    touching = (await session.execute(
        select(PriceImport).where(PriceImport.firm_id == firm_id, PriceImport.id.in_(
            select(PriceHistoryPoint.import_id).where(PriceHistoryPoint.firm_id == firm_id,
                                                      PriceHistoryPoint.instrument_id == instrument.id)))
        .order_by(PriceImport.created_at.desc(), PriceImport.id))).scalars().all()
    # Rows that were not stored because a figure already held disagreed, from each standing file's own record.
    refused_rows = [{**d, "import_id": str(r.id)} for r in await imports_of(session, firm_id, limit=200) if r.withdrawn_on is None
                    for d in (r.differences or []) if d.get("symbol") == instrument.symbol]
    return {"scope": "instrument", "instrument_id": str(instrument.id), "symbol": series.symbol, "name": series.name,
            "currency": series.currency, **series.coverage(), "other_currency": series.other_currency,
            "latest": [{"on": p.on.isoformat(), "value": p.value, "basis": p.basis, "source": p.source,
                        "import_id": str(p.import_id) if p.import_id else None} for p in reversed(series.points[-shown:])],
            "differences": series.differences[-LISTED_DIFFERENCES:], "not_stored": refused_rows[:LISTED_DIFFERENCES],
            "imports": [import_view(r) for r in touching]}
