"""Reconciling an Indian statement file: a registrar's, a depository's or a consolidated account statement (B-470, India L200-4
section 5). A person supplies the file's lines; no feed is invented and none is fetched.

One file covers many folios and demats. Each line is a folio or demat, an ISIN and units on the file's date. The rules:

  matched      the folio or demat to an account of the book by what a person recorded: a recorded link first, else the account's own
               number, else a mutual fund order record naming that folio for one account only. The ISIN to the firm's instrument that
               carries it, never by name or symbol. Neither is guessed: an unmatched folio or demat is listed as outside the book's
               accounts (and may be recorded as held elsewhere, by a person, with the held-away tool), and an unmatched ISIN on a
               matched account is an "unmapped security" break
  kept apart   each folio and demat has its own statement: a newer file replaces the one before it for that folio or demat only, an older
               one is refused for it, and two accounts are never netted. The book holds units per account and not per folio, so where
               one account holds a scheme in several folios their units are added for that account and each folio's is shown
  compared     only what the file can speak to, against the book as it stood on the file's date (`reconciliation.book_as_of`). A folio
               speaks for the schemes it states or has stated; a demat speaks for every security of its account that is not a fund held
               in a folio. A holding is "not comparable" where no statement loaded speaks to it, a folio or demat that holds it has no
               statement or one of another date, a line of it could not be read, its instrument has no ISIN on file, or it has been split
               since. None of that is a break
  causes       beside the custodian reconciliation's own: a NAV day (from a mutual fund order record) after the file's date, units not yet
               in the file against the day a person recorded they were expected, and that day passed
  never        a holding, cash, a lot, a trade or an order is written. Breaks are the same `ReconBreak` rows every reader uses, each kept
               under the same id while it stands

Exchange and registrar file formats are not read as such: the person gives the columns. Transaction lines are not matched (B-471).
"""
from __future__ import annotations

import re
import uuid
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import account_aggregator, firm_time, mf_orders, reconciliation as rc
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.graph import Account
from app.models.held_away import HeldAwayHolding
from app.models.portfolio import Holding, Instrument, Transaction
from app.models.reconciliation import CustodyStatement, ReconBreak
from app.models.statement_files import FeedExpectation, StatementFile, StatementReference
from app.models.tenant import Firm
from app.models.trading import Order
from app.provenance import ledger

ACTORS = frozenset({UserRole.OPERATIONS, UserRole.PORTFOLIO_TEAM})
SOURCES = {"registrar": {"cams": "CAMS", "kfintech": "KFintech"},
           "depository": {"nsdl": "NSDL", "cdsl": "CDSL"},
           "cas": {"cams_kfintech": "CAMS / KFintech CAS", "nsdl": "NSDL CAS", "cdsl": "CDSL CAS"}}
KIND_LABEL = {"registrar": "Registrar file", "depository": "Depository file", "cas": "Consolidated account statement"}
REFERENCE_KINDS = ("folio", "demat")
# Any Indian ISIN, government securities and gold bonds included: the held-away reader's pattern covers company and fund ISINs only.
ISIN = re.compile(r"^IN[0-9A-Z]{9}[0-9]$")
MAX_LINES = 2000
COLUMNS_NEEDED = ("account", "isin", "units")
# How far back an order whose expected day has passed is still read as the likely cause of a difference.
OVERDUE_LOOKBACK_DAYS = 31
NOT_COMPARABLE = {
    "no_isin": "no ISIN on file for the instrument",
    "isin_shared": "more than one instrument carries its ISIN",
    "in_no_statement": "no statement loaded speaks to it",
    "statement_missing": "a folio or demat that holds it has no statement loaded",
    "dates_differ": "its folios or demats are stated on different dates",
    "line_unread": "a line of its folio or demat could not be read",
    "split_since": "split since the statement's date",
}


class StatementFileError(rc.ReconciliationError):
    """This cannot be loaded or recorded, with the reason."""


def applies(firm: Firm | None) -> bool:
    return mf_orders.applies(firm)


def normalise(reference) -> str:
    return "".join(str(reference or "").split()).upper()


def _isin_of(inst: Instrument) -> str:
    return str((inst.values_tags or {}).get("isin") or "").strip().upper()


def _d(v) -> Decimal:
    return v if isinstance(v, Decimal) else Decimal(str(v if v is not None else 0))


def _require(firm: Firm | None, role=None, *, writing: bool = False) -> None:
    if not applies(firm):
        raise StatementFileError("A registrar, depository or consolidated account statement file is reconciled for an Indian firm.")
    if writing and role not in ACTORS:
        raise StatementFileError("Loading a statement file, linking a folio or demat and recording an expected day are for operations "
                                 "and the portfolio team.")


def _day(value, label: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value or "").strip())
    except ValueError:
        raise StatementFileError(f"Give the {label} as YYYY-MM-DD.")


def _document(value, what: str) -> str:
    text = (value or "").strip()
    if len(text) < 4:
        raise StatementFileError(f"Say which document {what} comes from and where it is filed. A fact with no source is not recorded.")
    return text


async def _instruments(session: AsyncSession, firm_id: uuid.UUID) -> tuple[dict, dict, set]:
    """Instruments by id, the one instrument carrying each ISIN, and the ISINs more than one carries."""
    rows = (await session.execute(select(Instrument).where(Instrument.firm_id == firm_id))).scalars().all()
    by_id = {i.id: i for i in rows}
    by_isin: dict[str, list] = {}
    for i in rows:
        if _isin_of(i):
            by_isin.setdefault(_isin_of(i), []).append(i)
    return by_id, {k: v[0] for k, v in by_isin.items() if len(v) == 1}, {k for k, v in by_isin.items() if len(v) > 1}


async def _accounts(session: AsyncSession, firm_id: uuid.UUID) -> dict[uuid.UUID, Account]:
    return {a.id: a for a in (await session.execute(select(Account).where(Account.firm_id == firm_id))).scalars().all()}


# -- Which account a folio or demat is -----------------------------------------------------------------

async def _links(session: AsyncSession, firm_id: uuid.UUID) -> dict[str, StatementReference]:
    """The link standing for each folio or demat: the latest a person recorded."""
    out: dict[str, StatementReference] = {}
    for r in (await session.execute(select(StatementReference).where(StatementReference.firm_id == firm_id)
                                    .order_by(StatementReference.created_at, StatementReference.id))).scalars().all():
        out[r.reference] = r
    return out


async def resolve_references(session: AsyncSession, firm_id: uuid.UUID) -> tuple[dict[str, dict], dict[str, str]]:
    """(folio or demat -> the account it is and how that is known, folio or demat -> why records disagree about it)."""
    accounts = await _accounts(session, firm_id)
    numbers: dict[str, set] = {}
    for a in accounts.values():
        if normalise(a.account_number):
            numbers.setdefault(normalise(a.account_number), set()).add(a.id)
    folios: dict[str, set] = {}
    latest = await mf_orders._latest(session, firm_id)
    if latest:
        owner = dict((await session.execute(select(Order.id, Order.account_id).where(Order.id.in_(list(latest))))).all())
        for order_id, record in latest.items():
            if normalise(record.folio) and owner.get(order_id) in accounts:
                folios.setdefault(normalise(record.folio), set()).add(owner[order_id])
    found: dict[str, dict] = {}
    doubtful: dict[str, str] = {}
    for ref in set(numbers) | set(folios):
        candidates = numbers.get(ref, set()) | folios.get(ref, set())
        if len(candidates) > 1:
            doubtful[ref] = "more than one account carries it on file: link it to the right one"
            continue
        by_number = ref in numbers
        found[ref] = {"account_id": next(iter(candidates)), "kind": None if by_number else "folio",
                      "matched_by": "account number" if by_number else "mutual fund order record"}
    for ref, link in (await _links(session, firm_id)).items():
        if link.account_id in accounts:
            found[ref] = {"account_id": link.account_id, "kind": link.kind, "matched_by": "recorded link", "document": link.document}
            doubtful.pop(ref, None)
    return found, doubtful


# -- Reading a file ------------------------------------------------------------------------------------

def read_lines(text: str, as_of: date) -> tuple[list[dict], list[dict]]:
    """(the lines read, the rows refused). A refused row is listed with its folio or demat and why; none is repaired."""
    try:
        lines, refused = account_aggregator.parse_cas(text, need=COLUMNS_NEEDED, isin_pattern=ISIN, max_lines=MAX_LINES)
    except account_aggregator.AggregatorError as exc:
        raise StatementFileError(str(exc))
    bad = {r["row"] for r in refused}
    rows = iter(n for n in range(2, 2 + len(lines) + len(bad)) if n not in bad)
    good: list[dict] = []
    for ln in lines:
        row = next(rows)
        entry = {"row": row, "reference": normalise(ln["account"]), "label": ln["account"][:80], "isin": ln["isin"],
                 "name": ln["name"] or None, "units": ln["units"], "value": ln["value"], "holder": ln["holder"]}
        if ln.get("date") and ln["date"] != as_of.isoformat():
            refused.append({"row": row, "account": ln["account"], "isin": ln["isin"],
                            "reason": f"the line is dated {ln['date']}, and the file {as_of.isoformat()} (dates are YYYY-MM-DD)"})
        elif len(entry["reference"]) < 3 or len(entry["reference"]) > 60:
            refused.append({"row": row, "account": ln["account"], "isin": ln["isin"],
                            "reason": "a folio or demat number is 3 to 60 characters"})
        else:
            good.append(entry)
    counts: dict[tuple, int] = {}
    for g in good:
        counts[(g["reference"], g["isin"])] = counts.get((g["reference"], g["isin"]), 0) + 1
    once = []
    for g in good:
        if counts[(g["reference"], g["isin"])] > 1:
            refused.append({"row": g["row"], "account": g["label"], "isin": g["isin"],
                            "reason": f"{g['isin']} appears twice for {g['label']} - which line is right?"})
        else:
            once.append(g)
    return once, sorted(refused, key=lambda r: r["row"])


async def prepare_file(session: AsyncSession, firm: Firm, role, *, source_kind=None, source=None, as_of=None,
                       source_document=None, lines=None) -> dict:
    """Everything loading the file checks, writing nothing."""
    _require(firm, role, writing=True)
    kind = (source_kind or "").strip().lower()
    if kind not in SOURCES:
        raise StatementFileError(f"The file is one of {', '.join(f'{k} ({v})' for k, v in KIND_LABEL.items())}.")
    from_whom = (source or "").strip().lower()
    if from_whom not in SOURCES[kind]:
        raise StatementFileError(f"A {KIND_LABEL[kind].lower()} comes from one of {', '.join(SOURCES[kind])}.")
    today = firm_time.today(firm)
    day = _day(as_of, "date the file is struck as at")
    if day > today:
        raise StatementFileError(f"A statement cannot be dated in the future ({day.isoformat()}).")
    document = _document(source_document, "the file")
    good, refused = read_lines(lines or "", day)
    if not good:
        raise StatementFileError("No line could be read from that file: "
                                 + "; ".join(f"row {r['row']}: {r['reason']}" for r in refused[:4]))
    resolved, doubtful = await resolve_references(session, firm.id)
    accounts = await _accounts(session, firm.id)
    current = (await session.execute(select(CustodyStatement).where(
        CustodyStatement.firm_id == firm.id, CustodyStatement.status == "current",
        CustodyStatement.reference.is_not(None)))).scalars().all()
    newest = {(s.account_id, s.reference): s.as_of for s in current}
    references: dict[str, dict] = {}
    for ln in good:
        ref = ln["reference"]
        if ref not in references:
            hit = resolved.get(ref)
            state, reason = "outside", doubtful.get(ref)
            if hit:
                held = newest.get((hit["account_id"], ref))
                if held is not None and held > day:
                    state, reason = "older", f"a statement dated {held.isoformat()} is already on file for it"
                else:
                    state = "compared"
            references[ref] = {"reference": ln["label"], "state": state, "reason": reason, "lines": 0,
                               "account_id": hit["account_id"] if hit else None,
                               "account": accounts[hit["account_id"]].name if hit else None,
                               "matched_by": hit["matched_by"] if hit else None}
        references[ref]["lines"] += 1
    if all(r["state"] == "older" for r in references.values()):
        raise StatementFileError("A newer statement is already on file for every folio and demat in this file, so none of it "
                                 f"would be compared: {next(iter(references.values()))['reason']}.")
    return {"source_kind": kind, "source": from_whom, "as_of": day, "document": document[:255], "lines": good,
            "refused": refused, "references": references}


def _reference_kind(source_kind: str, link_kind: str | None, lines: list[dict], by_isin: dict) -> str:
    if source_kind == "registrar":
        return "folio"
    if source_kind == "depository":
        return "demat"
    if link_kind:
        return link_kind
    # A consolidated statement mixes both: a reference that lists a security that is not a fund is a demat; otherwise it is read as
    # a folio, which claims nothing about a holding it does not list.
    return "demat" if any(ln["isin"] in by_isin and not mf_orders.is_fund(by_isin[ln["isin"]]) for ln in lines) else "folio"


async def _apply(session: AsyncSession, firm: Firm, file: StatementFile, account: Account, reference: str,
                 link_kind: str | None) -> CustodyStatement:
    """The part of a file that speaks to one folio or demat, as that account's statement. The one before it for the same folio or
    demat is superseded."""
    by_id, by_isin, _ = await _instruments(session, firm.id)
    mine = [ln for ln in file.lines or [] if ln["reference"] == reference]
    incomplete = any(not r.get("account") or normalise(r["account"]) == reference for r in file.refused or [])
    for prior in (await session.execute(select(CustodyStatement).where(
            CustodyStatement.account_id == account.id, CustodyStatement.reference == reference,
            CustodyStatement.status == "current"))).scalars().all():
        prior.status = "superseded"
    row = CustodyStatement(
        firm_id=firm.id, account_id=account.id, custodian=SOURCES[file.source_kind][file.source], as_of=file.as_of,
        positions=[{"symbol": by_isin[ln["isin"]].symbol if ln["isin"] in by_isin else ln["isin"], "isin": ln["isin"],
                    "quantity": ln["units"]} for ln in mine],
        cash_balance=None, currency=account.currency, source_document=file.source_document, imported_by=file.imported_by,
        status="current", source_kind=file.source_kind, reference=reference, file_id=file.id,
        result={"reference_kind": _reference_kind(file.source_kind, link_kind, mine, by_isin), "incomplete": incomplete,
                "label": mine[0]["label"] if mine else reference, "tolerances": rc.tolerances(firm)})
    session.add(row)
    await session.flush()
    return row


async def apply_pending(session: AsyncSession, firm: Firm, only: str | None = None) -> set[uuid.UUID]:
    """Give every folio or demat that now has an account its statement from the newest file that lists it, where it does not
    already hold one as new. Returns the accounts touched."""
    files = (await session.execute(select(StatementFile).where(StatementFile.firm_id == firm.id)
                                   .order_by(StatementFile.as_of.desc(), StatementFile.created_at.desc()))).scalars().all()
    if not files:
        return set()
    resolved, _ = await resolve_references(session, firm.id)
    accounts = await _accounts(session, firm.id)
    seen: set[str] = set()
    touched: set[uuid.UUID] = set()
    for f in files:
        for ref in sorted({ln["reference"] for ln in f.lines or []}):
            if ref in seen or (only is not None and ref != only):
                continue
            seen.add(ref)
            hit = resolved.get(ref)
            if hit is None:
                continue
            held = (await session.execute(select(CustodyStatement).where(
                CustodyStatement.account_id == hit["account_id"], CustodyStatement.reference == ref,
                CustodyStatement.status == "current"))).scalars().first()
            if held is not None and (held.file_id == f.id or held.as_of > f.as_of):
                continue
            await _apply(session, firm, f, accounts[hit["account_id"]], ref, hit.get("kind"))
            touched.add(hit["account_id"])
    return touched


# -- Comparing an account with what its folios and demats state -----------------------------------------

async def _file_breaks(session: AsyncSession, account_id: uuid.UUID) -> list[ReconBreak]:
    """The standing breaks on an account that statement files opened."""
    return list((await session.execute(
        select(ReconBreak).join(CustodyStatement, CustodyStatement.id == ReconBreak.statement_id)
        .where(ReconBreak.account_id == account_id, ReconBreak.status.in_(rc.ACTIVE_STATUSES),
               CustodyStatement.source_kind.is_not(None)))).scalars().all())


async def compare_account(session: AsyncSession, firm: Firm, account: Account, *, today: date | None = None) -> dict:
    """Compare what the current statements of an account's folios and demats state with the book on their date. Opens, refreshes
    and clears breaks; writes nothing else but what the comparison found, on the statements."""
    today = today or firm_time.today(firm)
    history = (await session.execute(select(CustodyStatement).where(
        CustodyStatement.account_id == account.id, CustodyStatement.reference.is_not(None),
        CustodyStatement.status.in_(("current", "superseded"))))).scalars().all()
    current = {s.reference: s for s in history if s.status == "current"}
    existing = await _file_breaks(session, account.id)
    by_id, by_isin, shared = await _instruments(session, firm.id)
    resolved, _ = await resolve_references(session, firm.id)
    mine = {ref for ref, hit in resolved.items() if hit["account_id"] == account.id}
    links = {ref: hit.get("kind") for ref, hit in resolved.items() if ref in mine}

    stated: dict[uuid.UUID, dict[str, Decimal]] = {}
    unmapped: dict[str, dict[str, Decimal]] = {}
    for ref, st in current.items():
        for p in st.positions or []:
            inst = by_isin.get(p["isin"])
            target = stated.setdefault(inst.id, {}) if inst else unmapped.setdefault(p["isin"], {})
            target[ref] = target.get(ref, Decimal(0)) + _d(p["quantity"])
    # The folios and demats known to hold each instrument: those that have stated it, and those a mutual fund order record names.
    known: dict[uuid.UUID, set[str]] = {}
    for st in history:
        if st.reference in mine:
            for p in st.positions or []:
                if p["isin"] in by_isin:
                    known.setdefault(by_isin[p["isin"]].id, set()).add(st.reference)
    orders = {o.id: o for o in (await session.execute(select(Order).where(
        Order.firm_id == firm.id, Order.account_id == account.id, Order.filled_quantity > 0))).scalars().all()}
    for order_id, record in (await mf_orders._latest(session, firm.id, list(orders))).items() if orders else ():
        if normalise(record.folio) in mine:
            known.setdefault(orders[order_id].instrument_id, set()).add(normalise(record.folio))
    # A demat is what its statement is read as; a linked one with no statement yet is still waited for.
    demats = ({ref for ref, st in current.items() if (st.result or {}).get("reference_kind") == "demat"}
              | {ref for ref, kind in links.items() if kind == "demat" and ref not in current})

    books: dict[date, dict] = {}

    async def book_on(day: date) -> dict:
        if day not in books:
            books[day] = await rc.book_as_of(session, account, day)
        return books[day]

    held_now = {h for h, q in (await session.execute(select(Holding.instrument_id, Holding.quantity).where(
        Holding.account_id == account.id))).all() if _d(q) > 0}
    in_book = set(held_now)
    for day in {s.as_of for s in current.values()}:
        in_book |= {i for i, q in (await book_on(day))["positions"].items() if q > rc.QTY_TOLERANCE}
    candidates = in_book | set(stated) | {b.instrument_id for b in existing if b.instrument_id}

    compared: set[uuid.UUID] = set()
    counted = matched = 0
    spoken: dict[str, dict[str, bool]] = {}     # folio or demat -> each holding it was compared on, and whether it matched (B-472)
    diffs: list[dict] = []
    not_comparable: list[dict] = []

    def not_compared(inst: Instrument, reason: str, refs=()) -> None:
        if inst.id in in_book or inst.id in stated:
            not_comparable.append({"symbol": inst.symbol, "isin": _isin_of(inst) or None, "reason": reason,
                                   "reason_text": NOT_COMPARABLE[reason], "references": sorted(refs)})

    for iid in sorted(candidates, key=str) if current else ():
        inst = by_id.get(iid)
        if inst is None:
            continue
        isin = _isin_of(inst)
        if not isin:
            not_compared(inst, "no_isin")
            continue
        if isin in shared:
            not_compared(inst, "isin_shared")
            continue
        holders = set(stated.get(iid, {})) | known.get(iid, set())
        if not mf_orders.is_fund(inst):
            holders |= demats
        if not holders:
            not_compared(inst, "in_no_statement")
            continue
        absent = holders - set(current)
        if absent:
            not_compared(inst, "statement_missing", absent)
            continue
        days = {current[h].as_of for h in holders}
        if len(days) > 1:
            not_compared(inst, "dates_differ", holders)
            continue
        unread = {h for h in holders if h not in stated.get(iid, {}) and (current[h].result or {}).get("incomplete")}
        if unread:
            not_compared(inst, "line_unread", unread)
            continue
        day = days.pop()
        book = await book_on(day)
        if iid in book["not_comparable"]:
            not_compared(inst, "split_since", holders)
            continue
        units = stated.get(iid, {})
        theirs = sum(units.values(), Decimal(0))
        ours = book["positions"].get(iid, Decimal(0))
        tolerance = min(Decimal(str(((current[h].result or {}).get("tolerances") or rc.tolerances(firm))["units"])) for h in holders)
        compared.add(iid)
        differs = rc.compare({iid: ours}, {iid: theirs}, tolerance=tolerance)
        if ours != 0 or theirs != 0:
            counted += 1
            matched += 0 if differs else 1
            for h in holders:
                spoken.setdefault(h, {})[inst.symbol] = not differs
        for d in differs:
            diffs.append({**d, "symbol": inst.symbol, "isin": isin, "as_of": day, "tolerance": tolerance,
                          "references": {h: units.get(h, Decimal(0)) for h in sorted(holders)}})
    for isin, units in sorted(unmapped.items()):
        theirs = sum(units.values(), Decimal(0))
        counted += 1
        for h in units:
            spoken.setdefault(h, {})[isin] = theirs <= rc.QTY_TOLERANCE
        if theirs <= rc.QTY_TOLERANCE:
            matched += 1
            continue
        diffs.append({"instrument_id": None, "kind": "unmapped_security", "symbol": isin, "isin": isin, "book": Decimal(0),
                      "custodian": theirs, "as_of": max(current[h].as_of for h in units), "tolerance": rc.QTY_TOLERANCE,
                      "references": dict(sorted(units.items()))})

    held = {rc.identity(b.kind, b.instrument_id, b.symbol): b for b in existing}
    now = utcnow()
    opened = refreshed = cleared = 0
    seen: set[str] = set()
    cash_tol = rc.cash_tolerance(firm)
    for d in diffs:
        key = rc.identity(d["kind"], d["instrument_id"], d["symbol"])
        seen.add(key)
        verdict = await rc.explain(session, account=account, diff=d, as_of=d["as_of"], cash_tol=cash_tol, firm=firm,
                                   qty_tol=max(d["tolerance"], rc.QTY_TOLERANCE))
        statements = [current[h] for h in d["references"]]
        about = {"source": "statement_file", "isin": d["isin"],
                 "references": [{"reference": (current[h].result or {}).get("label", h), "key": h, "units": float(q),
                                 "as_of": current[h].as_of.isoformat(), "from": current[h].custodian}
                                for h, q in d["references"].items()],
                 "statements": sorted(str(s.id) for s in statements)}
        row = held.get(key)
        # Reading the same statements again (a recheck) is not seeing the break again.
        again = row is not None and (row.evidence or {}).get("statements") != about["statements"]
        statement = max(statements, key=lambda s: (s.as_of, str(s.id)))
        outcome = rc.record_difference(session, row, firm_id=firm.id, account_id=account.id, diff=d,
                                       verdict={**verdict, "evidence": {**verdict["evidence"], **about}},
                                       statement_id=statement.id, seen_on=d["as_of"], again=again, now=now)
        opened += outcome == "opened"
        refreshed += outcome == "refreshed"

    # A break clears only when the statements loaded can speak to it and no longer show it.
    listed = {p["isin"] for st in current.values() for p in st.positions or []}
    for key, row in held.items():
        if key in seen:
            continue
        evidence = row.evidence or {}
        if row.instrument_id is not None:
            if row.instrument_id not in compared:
                continue
            speaking = [s for r, s in current.items() if r in known.get(row.instrument_id, set()) or r in demats]
        else:
            refs = [r.get("key") for r in evidence.get("references") or []]
            now_mapped = row.symbol in listed and row.symbol in by_isin
            gone = bool(refs) and row.symbol not in listed and all(
                r in current and not (current[r].result or {}).get("incomplete") for r in refs)
            if not (now_mapped or gone):
                continue
            speaking = [current[r] for r in refs if r in current]
        statement = max(speaking or list(current.values()), key=lambda s: (s.as_of, str(s.id)))
        rc.clear_break(row, statement.id, now)
        cleared += 1

    coverage = {"compared": counted, "matched": matched, "not_comparable": sorted(not_comparable, key=lambda n: n["symbol"])}
    for st in current.values():
        st.result = {**(st.result or {}), "coverage": coverage, "holdings": spoken.get(st.reference, {})}
    await session.flush()
    open_now = (await session.execute(select(ReconBreak.id).where(
        ReconBreak.account_id == account.id, ReconBreak.status.in_(("open", "escalated"))))).all()
    return {"account_id": str(account.id), **coverage,
            "breaks": {"opened": opened, "refreshed": refreshed, "cleared": cleared, "open": len(open_now)}}


async def recheck(session: AsyncSession, firm: Firm, *, today: date | None = None) -> dict:
    """Compare every account the files speak to again: a late posting, a new link, an ISIN recorded on an instrument or an
    expected day can change what a difference is. Nothing in the book is touched."""
    touched = await apply_pending(session, firm)
    rows = (await session.execute(select(CustodyStatement.account_id).where(
        CustodyStatement.firm_id == firm.id, CustodyStatement.status == "current",
        CustodyStatement.reference.is_not(None)))).all()
    ids = {r[0] for r in rows} | touched
    accounts = await _accounts(session, firm.id)
    cleared = opened = 0
    for aid in sorted(ids, key=str):
        out = await compare_account(session, firm, accounts[aid], today=today)
        cleared += out["breaks"]["cleared"]
        opened += out["breaks"]["opened"]
    return {"statements": len(rows), "cleared": cleared, "opened": opened}


async def import_file(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    ready = await prepare_file(session, firm, role, **terms)
    file = StatementFile(firm_id=firm.id, source_kind=ready["source_kind"], source=ready["source"], as_of=ready["as_of"],
                         source_document=ready["document"], lines=ready["lines"], refused=ready["refused"], result={},
                         imported_by=by[:120], created_at=utcnow())
    session.add(file)
    await session.flush()
    resolved, _ = await resolve_references(session, firm.id)
    accounts = await _accounts(session, firm.id)
    touched: set[uuid.UUID] = set()
    for ref, info in sorted(ready["references"].items()):
        if info["state"] != "compared":
            continue
        hit = resolved[ref]
        await _apply(session, firm, file, accounts[hit["account_id"]], ref, hit.get("kind"))
        touched.add(hit["account_id"])
    totals = {"opened": 0, "refreshed": 0, "cleared": 0}
    for aid in sorted(touched, key=str):
        out = await compare_account(session, firm, accounts[aid])
        for k in totals:
            totals[k] += out["breaks"][k]
    file.result = {"breaks": totals, "older": [r["reference"] for r in ready["references"].values() if r["state"] == "older"]}
    await session.flush()
    view = await file_view(session, firm, file)
    await ledger.append_entry(session, firm_id=firm.id, event_type="statement_file_loaded", actor=by, content={
        "file_id": str(file.id), "kind": file.source_kind, "source": file.source, "as_of": file.as_of.isoformat(),
        "document": file.source_document, "lines": len(file.lines), "refused": len(file.refused),
        "outside": len(view["file"]["outside"]), **totals})
    return view


# -- Causes an Indian record supports -------------------------------------------------------------------

async def _expectations(session: AsyncSession, firm_id: uuid.UUID, order_ids: list[uuid.UUID]) -> dict[uuid.UUID, FeedExpectation]:
    out: dict[uuid.UUID, FeedExpectation] = {}
    if order_ids:
        for e in (await session.execute(select(FeedExpectation).where(
                FeedExpectation.firm_id == firm_id, FeedExpectation.order_id.in_(order_ids))
                .order_by(FeedExpectation.created_at, FeedExpectation.id))).scalars().all():
            out[e.order_id] = e
    return out


async def timing_verdict(session: AsyncSession, firm: Firm, account: Account, instrument_id, gap: Decimal, as_of: date,
                         tolerance: Decimal) -> dict | None:
    """A cause from what a person recorded about booked orders that accounts for the difference exactly: a NAV day after the
    statement's date, units expected in the file on a later day, or on a day that has passed. `gap` is book less statement."""
    trades = (await session.execute(select(Transaction).where(
        Transaction.account_id == account.id, Transaction.instrument_id == instrument_id,
        Transaction.trade_date <= as_of).order_by(Transaction.trade_date))).scalars().all()
    booked: dict[uuid.UUID, list[Transaction]] = {}
    for t in trades:
        if str(t.txn_type) not in ("buy", "sell"):
            continue
        try:
            booked.setdefault(uuid.UUID(str((t.lineage or {}).get("order_id"))), []).append(t)
        except ValueError:
            continue
    if not booked:
        return None
    records = await mf_orders._latest(session, firm.id, list(booked))
    expected = await _expectations(session, firm.id, list(booked))

    def net(ids) -> Decimal:
        return sum((_d(t.quantity) if str(t.txn_type) == "buy" else -_d(t.quantity) for i in ids for t in booked[i]), Decimal(0))

    def accounts_for(ids) -> bool:
        return bool(ids) and abs(net(ids)) > tolerance and abs(gap - net(ids)) <= tolerance

    def evidence(ids, **more) -> dict:
        return {"orders": [{"order_id": str(i), "trade_date": max(t.trade_date for t in booked[i]).isoformat(),
                            "nav_date": records[i].nav_date_reported.isoformat() if i in records else None,
                            "expected_on": expected[i].expected_on.isoformat() if i in expected else None} for i in ids],
                "net_quantity": float(net(ids)), **more}

    allotted_later = [i for i in booked if i in records and records[i].nav_date_reported > as_of]
    if accounts_for(allotted_later):
        return rc.verdict("nav_date_difference", 0.9, "wait_for_next_statement",
                          evidence(allotted_later, nav_date=max(records[i].nav_date_reported for i in allotted_later).isoformat()))
    due = [i for i in booked if i in expected and expected[i].expected_on > as_of]
    if accounts_for(due):
        return rc.verdict("not_yet_in_feed", 0.9, "wait_for_next_statement",
                          evidence(due, expected_on=max(expected[i].expected_on for i in due).isoformat()))
    since = as_of - timedelta(days=OVERDUE_LOOKBACK_DAYS)
    late = [i for i in booked if i in expected and expected[i].expected_on <= as_of and expected[i].expected_on > since]
    for group in [[i] for i in late] + [late]:
        if accounts_for(group):
            return rc.verdict("feed_overdue", 0.7, "investigate",
                              evidence(group, expected_on=max(expected[i].expected_on for i in group).isoformat()))
    return None


# -- Linking a folio or demat --------------------------------------------------------------------------

async def prepare_reference(session: AsyncSession, firm: Firm, role, *, reference=None, kind=None, account_id=None,
                            document=None) -> dict:
    _require(firm, role, writing=True)
    ref = normalise(reference)
    if len(ref) < 3 or len(ref) > 60:
        raise StatementFileError("Give the folio or demat number, 3 to 60 characters.")
    k = (kind or "").strip().lower()
    if k not in REFERENCE_KINDS:
        raise StatementFileError("Say whether it is a folio or a demat.")
    try:
        aid = account_id if isinstance(account_id, uuid.UUID) else uuid.UUID(str(account_id))
    except ValueError:
        raise StatementFileError("Give the account by its id, as read_reconciliation returns it.")
    account = await session.get(Account, aid)
    if account is None or account.firm_id != firm.id:
        raise StatementFileError("That account is not in this firm.")
    where = _document(document, "the link")
    standing = (await _links(session, firm.id)).get(ref)
    if standing is not None and standing.account_id == aid and standing.kind == k:
        raise StatementFileError(f"That {k} is already recorded as {account.name}.")
    resolved, _ = await resolve_references(session, firm.id)
    before = resolved.get(ref)
    moves_from = await session.get(Account, before["account_id"]) if before and before["account_id"] != aid else None
    newest = None
    for f in (await session.execute(select(StatementFile).where(StatementFile.firm_id == firm.id)
                                    .order_by(StatementFile.as_of.desc(), StatementFile.created_at.desc()))).scalars().all():
        n = sum(1 for ln in f.lines or [] if ln["reference"] == ref)
        if n:
            newest = {"as_of": f.as_of, "lines": n, "document": f.source_document}
            break
    household = (await rc.households_of(session, [account])).get(account.id)
    return {"reference": ref, "label": str(reference).strip()[:80], "kind": k, "account": account, "document": where[:300],
            "household": household[1] if household else None, "moves_from": moves_from, "file": newest}


async def record_reference(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_reference(session, firm, role, **terms)
    session.add(StatementReference(firm_id=firm.id, reference=p["reference"], label=p["label"], kind=p["kind"],
                                   account_id=p["account"].id, document=p["document"], recorded_by=by[:200], created_at=utcnow()))
    await session.flush()
    old = p["moves_from"]
    cleared = 0
    if old is not None:
        # What was compared with the wrong account is taken back: its statements, and the breaks that rested on this one alone.
        retired = (await session.execute(select(CustodyStatement).where(
            CustodyStatement.account_id == old.id, CustodyStatement.reference == p["reference"],
            CustodyStatement.status.in_(("current", "superseded"))))).scalars().all()
        for st in retired:
            st.status = "unlinked"
        await session.flush()
        for b in (await session.execute(select(ReconBreak).where(
                ReconBreak.account_id == old.id, ReconBreak.status.in_(rc.ACTIVE_STATUSES)))).scalars().all():
            if [r.get("key") for r in (b.evidence or {}).get("references") or []] == [p["reference"]]:
                rc.clear_break(b, b.statement_id, utcnow(), by=by,
                               note=f"{p['label']} was linked to another account: {p['document']}", event="link_corrected")
                cleared += 1
        await session.flush()
    else:
        # The kind a person now states stands on the statement already held for it.
        for st in (await session.execute(select(CustodyStatement).where(
                CustodyStatement.account_id == p["account"].id, CustodyStatement.reference == p["reference"],
                CustodyStatement.status == "current", CustodyStatement.source_kind == "cas"))).scalars().all():
            st.result = {**(st.result or {}), "reference_kind": p["kind"]}
    touched = await apply_pending(session, firm, only=p["reference"]) | {p["account"].id} | ({old.id} if old else set())
    accounts = await _accounts(session, firm.id)
    compared = []
    for aid in sorted(touched, key=str):
        out = await compare_account(session, firm, accounts[aid])
        compared.append({**out, "account": accounts[aid].name})
    await ledger.append_entry(session, firm_id=firm.id, event_type="statement_reference_linked", actor=by, content={
        "reference": p["label"], "kind": p["kind"], "account_id": str(p["account"].id), "document": p["document"],
        "moved_from": str(old.id) if old else None})
    return {"applies": True, "linked": {"reference": p["label"], "kind": p["kind"], "account": p["account"].name,
                                        "account_id": str(p["account"].id), "household": p["household"],
                                        "moved_from": old.name if old else None, "document": p["document"]},
            "accounts": compared, "cleared_by_correction": cleared,
            "breaks_rows": await _break_rows(session, firm, touched)}


# -- The day an order is expected in the files ----------------------------------------------------------

async def prepare_expectation(session: AsyncSession, firm: Firm, role, *, order_reference=None, expected_on=None,
                              document=None) -> dict:
    _require(firm, role, writing=True)
    from app.aurea_core import blotter, error_register

    try:
        order = await error_register.find_order(session, firm, order_reference)
    except error_register.ErrorRegisterError as exc:
        raise StatementFileError(str(exc))
    if _d(order.filled_quantity) <= 0:
        raise StatementFileError("That order has not filled, so no units are due in a file for it.")
    traded = firm_time.today(firm, order.created_at)
    day = _day(expected_on, "day the order is expected in the file")
    if day < traded:
        raise StatementFileError(f"The order is dated {traded.isoformat()}: its units cannot be expected before then.")
    where = _document(document, "the expected day")
    before = (await _expectations(session, firm.id, [order.id])).get(order.id)
    if before is not None and before.expected_on == day:
        raise StatementFileError("That expected day is already recorded for the order.")
    account = await session.get(Account, order.account_id)
    inst = await session.get(Instrument, order.instrument_id)
    return {"order": order, "account": account, "instrument": inst, "trade_date": traded, "expected_on": day,
            "document": where[:300], "before": before, "confirmation": blotter.confirmation(order, traded)}


async def record_expectation(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_expectation(session, firm, role, **terms)
    session.add(FeedExpectation(firm_id=firm.id, order_id=p["order"].id, expected_on=p["expected_on"], document=p["document"],
                                recorded_by=by[:200], created_at=utcnow()))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="feed_expectation_recorded", actor=by, content={
        "order_id": str(p["order"].id), "expected_on": p["expected_on"].isoformat(), "document": p["document"]})
    # The account's breaks may now have a cause: read its statements again.
    account = p["account"]
    for st in (await session.execute(select(CustodyStatement).where(
            CustodyStatement.account_id == account.id, CustodyStatement.status == "current",
            CustodyStatement.reference.is_(None)))).scalars().all():
        await rc.reconcile(session, firm.id, st)
    await compare_account(session, firm, account)
    return {"applies": True, "expected": {
        "order_id": str(p["order"].id), "confirmation": p["confirmation"], "symbol": p["instrument"].symbol if p["instrument"] else None,
        "side": str(p["order"].side), "units": float(p["order"].filled_quantity), "account": account.name,
        "trade_date": p["trade_date"].isoformat(), "expected_on": p["expected_on"].isoformat(), "document": p["document"]},
        "breaks_rows": await _break_rows(session, firm, {account.id})}


# -- Tolerances ----------------------------------------------------------------------------------------

def prepare_tolerances(firm: Firm, role, *, units=None, paise=None, reason=None) -> dict:
    _require(firm)
    if role != UserRole.ADMIN:
        raise StatementFileError("The reconciliation tolerances are a firm setting: the administrator records them.")
    why = (reason or "").strip()
    if len(why) < 5:
        raise StatementFileError("Give the reason for the tolerances; it goes on the audit log.")
    if units in (None, "") and paise in (None, ""):
        raise StatementFileError("Give the unit tolerance, the cash tolerance in paise, or both.")
    now = rc.tolerances(firm)
    new_units, new_cash = Decimal(now["units"]), Decimal(now["cash"])
    if units not in (None, ""):
        try:
            new_units = Decimal(str(units).strip())
        except InvalidOperation:
            raise StatementFileError("The unit tolerance is a number of units, such as 0.001.")
        if not (new_units.is_finite() and 0 <= new_units < 1) or new_units != new_units.quantize(Decimal("0.000001")):
            raise StatementFileError("The unit tolerance is a fraction of a unit: from 0 to under 1, to at most six decimals.")
    if paise not in (None, ""):
        try:
            p = Decimal(str(paise).strip())
        except InvalidOperation:
            raise StatementFileError("The cash tolerance is a whole number of paise.")
        if not (p.is_finite() and p == p.to_integral_value() and 0 <= p <= 10000):
            raise StatementFileError("The cash tolerance is a whole number of paise, from 0 to 10,000 (Rs 100).")
        new_cash = (p / 100).quantize(Decimal("0.01"))
    return {"before": now, "units": format(new_units.normalize(), "f"), "cash": format(new_cash, "f"), "reason": why[:500],
            "paise": int(new_cash * 100)}


async def record_tolerances(session: AsyncSession, firm: Firm, role, *, actor, **terms) -> dict:
    from app.aurea_core import platform_admin

    p = prepare_tolerances(firm, role, **terms)
    today = firm_time.today(firm)
    settings = dict(firm.settings or {})
    settings["reconciliation"] = {**(settings.get("reconciliation") or {}), "unit_tolerance": p["units"], "cash_tolerance": p["cash"],
                                  "recorded": {"by": actor.email, "on": today.isoformat(), "reason": p["reason"]}}
    firm.settings = settings
    platform_admin.audit(session, firm.id, actor, "reconciliation.tolerances_set", subject="Reconciliation tolerances", detail={
        "before": p["before"], "after": {"units": p["units"], "cash": p["cash"]}, "reason": p["reason"]})
    await session.flush()
    return {"applies": True, "tolerances": tolerance_view(firm),
            "recorded_change": {"before": p["before"], "units": p["units"], "paise": p["paise"]}}


def tolerance_view(firm: Firm) -> dict:
    now = rc.tolerances(firm)
    recorded = ((firm.settings or {}).get("reconciliation") or {}).get("recorded")
    return {"units": now["units"], "paise": int(Decimal(now["cash"]) * 100), "recorded": recorded}


# -- Reading -------------------------------------------------------------------------------------------

async def _break_rows(session: AsyncSession, firm: Firm, account_ids) -> list[dict]:
    if not account_ids:
        return []
    accounts = await _accounts(session, firm.id)
    by_id, _, _ = await _instruments(session, firm.id)
    households = await rc.households_of(session, list(accounts.values()))
    rows = (await session.execute(select(ReconBreak).where(
        ReconBreak.firm_id == firm.id, ReconBreak.account_id.in_(list(account_ids)),
        ReconBreak.status.in_(rc.ACTIVE_STATUSES)))).scalars().all()
    rows.sort(key=lambda b: (str(b.status) not in ("open", "escalated"), -abs(float(b.difference))))
    return [rc.break_row(b, accounts, by_id, households) for b in rows[:200]]


async def file_view(session: AsyncSession, firm: Firm, file: StatementFile) -> dict:
    """One file as it stands now: what was read and refused, each folio and demat and the account it is, the lines outside the
    book's accounts, what each account's comparison covered and its breaks."""
    resolved, doubtful = await resolve_references(session, firm.id)
    accounts = await _accounts(session, firm.id)
    households = await rc.households_of(session, list(accounts.values()))
    by_id, by_isin, _ = await _instruments(session, firm.id)
    statements = (await session.execute(select(CustodyStatement).where(
        CustodyStatement.firm_id == firm.id, CustodyStatement.reference.is_not(None),
        CustodyStatement.status != "unlinked"))).scalars().all()
    applied = {(s.account_id, s.reference): s for s in statements if s.file_id == file.id}
    current = {(s.account_id, s.reference): s for s in statements if s.status == "current"}
    away = (await session.execute(select(HeldAwayHolding).where(
        HeldAwayHolding.firm_id == firm.id, HeldAwayHolding.status == "current"))).scalars().all()
    recorded_away = {(normalise(h.account_label), (h.isin or "").upper()): h for h in away if h.account_label}
    references: dict[str, dict] = {}
    outside: list[dict] = []
    touched: set[uuid.UUID] = set()
    for ln in file.lines or []:
        ref = ln["reference"]
        hit = resolved.get(ref)
        if ref not in references:
            state, reason, account = "outside", doubtful.get(ref), None
            if hit:
                account = accounts[hit["account_id"]]
                key = (account.id, ref)
                standing = current.get(key)
                if standing is not None and standing.file_id == file.id:
                    state = "compared"
                elif key in applied or (standing is not None and standing.as_of >= file.as_of):
                    state = "older" if ref in (file.result or {}).get("older", []) else "replaced"
                    reason = f"the statement of {standing.as_of.isoformat()} stands for it" if standing else None
                else:
                    state, reason = "waiting", "not compared yet: it is at the next recheck"
                touched.add(account.id)
            household = households.get(account.id) if account else None
            references[ref] = {"reference": ln["label"], "state": state, "reason": reason, "lines": 0,
                               "account": account.name if account else None, "account_id": str(account.id) if account else None,
                               "household": household[1] if household else None,
                               "household_id": str(household[0]) if household else None,
                               "matched_by": hit["matched_by"] if hit else None,
                               "kind": (applied[(account.id, ref)].result or {}).get("reference_kind")
                               if account and (account.id, ref) in applied else None}
        references[ref]["lines"] += 1
        if hit is None:
            on_file = recorded_away.get((ref, ln["isin"]))
            inst = by_isin.get(ln["isin"])
            outside.append({"row": ln["row"], "reference": ln["label"], "isin": ln["isin"], "name": ln["name"] or (inst.name if inst else None),
                            "units": ln["units"], "value": ln["value"], "holder": ln["holder"],
                            "held_away": "on_file" if on_file else "offer" if ln["value"] is not None else "needs_value"})
    covered = []
    for aid in sorted(touched, key=str):
        mine = [s for (a, _), s in current.items() if a == aid]
        coverage = next((s.result["coverage"] for s in mine if (s.result or {}).get("coverage")), None)
        household = households.get(aid)
        covered.append({"account_id": str(aid), "account": accounts[aid].name, "household": household[1] if household else None,
                        **(coverage or {"compared": 0, "matched": 0, "not_comparable": []})})
    rows = await _break_rows(session, firm, touched)
    return {"applies": True, "file": {
        "id": str(file.id), "source_kind": file.source_kind, "kind_label": KIND_LABEL.get(file.source_kind, file.source_kind),
        "source": file.source, "source_label": SOURCES.get(file.source_kind, {}).get(file.source, file.source),
        "as_of": file.as_of.isoformat(), "age_days": (firm_time.today(firm) - file.as_of).days, "document": file.source_document,
        "imported_by": file.imported_by, "lines_read": len(file.lines or []), "refused": file.refused or [],
        "references": sorted(references.values(), key=lambda r: (r["state"] != "outside", r["reference"])),
        "outside": outside, "accounts": covered, "loaded": (file.result or {}).get("breaks")},
        "breaks_rows": [r for r in rows if r["source"] == "statement_file"]}


async def overview(session: AsyncSession, firm: Firm, *, file_id=None) -> dict:
    """The files loaded, the newest (or the one asked for) in full, the folio and demat links on record and the tolerances."""
    if not applies(firm):
        return {"applies": False, "files": [], "file": None}
    files = (await session.execute(select(StatementFile).where(StatementFile.firm_id == firm.id)
                                   .order_by(StatementFile.as_of.desc(), StatementFile.created_at.desc()))).scalars().all()
    chosen = None
    if file_id not in (None, ""):
        chosen = next((f for f in files if str(f.id) == str(file_id).strip()), None)
        if chosen is None:
            raise StatementFileError("That statement file was not found here.")
    elif files:
        chosen = files[0]
    accounts = await _accounts(session, firm.id)
    view = await file_view(session, firm, chosen) if chosen else {"file": None, "breaks_rows": []}
    return {"applies": True, "as_of": firm_time.today(firm).isoformat(),
            "files": [{"id": str(f.id), "kind_label": KIND_LABEL.get(f.source_kind, f.source_kind),
                       "source_label": SOURCES.get(f.source_kind, {}).get(f.source, f.source), "as_of": f.as_of.isoformat(),
                       "document": f.source_document, "lines": len(f.lines or []), "refused": len(f.refused or []),
                       "imported_by": f.imported_by} for f in files[:50]],
            "file": view["file"], "breaks_rows": view["breaks_rows"],
            "links": [{"reference": r.label, "kind": r.kind, "account": accounts[r.account_id].name if r.account_id in accounts else None,
                       "account_id": str(r.account_id), "document": r.document, "recorded_by": r.recorded_by}
                      for r in sorted((await _links(session, firm.id)).values(), key=lambda r: r.reference)],
            "tolerances": tolerance_view(firm)}
