"""The break queue and the reconciliation certificate (B-472, India L200-4 sections 5, 9 and 10).

Reconciliation finds breaks (`reconciliation.py`, `statement_files.py`). This is what people do about them, and it writes nothing
to holdings, cash, lots, orders or a break's figures and status:

  follow-up    operations or the portfolio team give a break an owner, and say where it stands with, if they know it, the day it is
               expected to clear. The note goes on the break's history and is added, never edited
  documented   worked out, never set: the latest note a person put on the break (a follow-up, or a decision made with a reason), as long
               as the difference has not changed or reopened since and its expected day has not passed; else a day a person recorded
               for the units to arrive in a statement file, until that day passes
  age          calendar days since the date of the first statement that showed the break. The age bands, and the age past which a break
               is aged, are the firm's, recorded by the administrator with a reason. With none recorded days are shown and no break is
               called young, so every standing break needs a documented status before a certificate
  match rate   holdings matched over holdings compared, from the statements' own comparisons. Nothing compared is "not assessed"
  review       a person's record that the aged breaks were reviewed, with the queue as it stood
  certificate  a person's record, for one source and one period, of what was compared, what matched, every statement that is missing
               or out of date and every holding that could not be compared (it is then partial, and names them), and every break
               standing on the source when it is issued (first seen by the period's end) with its status. The latest statement on or
               before the period's end speaks for each account, folio or demat; it counts when it is dated in the period and no older
               at the period's end than a statement may be (`reconciliation.STATEMENT_FRESH_DAYS`). Refused while a break that is aged
               has no documented status. Added and never edited: a later statement or break changes no certificate

**A certificate blocks nothing.** Whether an open break or a missing certificate should hold a bill or a report is the owner's
decision and has not been made: the standing is shown beside bills and reports and that is all it does. It records a comparison; it
is not an audit and does not say the book is right.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, reconciliation as rc, statement_files as sf
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.graph import Account
from app.models.identity import User
from app.models.portfolio import Instrument
from app.models.recon_queue import ReconCertificate, ReconReview
from app.models.reconciliation import CustodyStatement, ReconBreak
from app.models.statement_files import StatementFile
from app.models.tenant import Firm
from app.provenance import ledger

ACTORS = frozenset({UserRole.OPERATIONS, UserRole.PORTFOLIO_TEAM})
READERS = frozenset({UserRole.OPERATIONS, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE, UserRole.BRANCH_LEADER, UserRole.ADMIN})
REVIEW_EVERY_DAYS = 7       # the review is a weekly one
MAX_BREAKS_AT_ONCE = 100
QUEUE_SHOWN = 200
NOT_ASSESSED = "not assessed"
STATE_TEXT = {
    "covered": "compared",
    "no_statement": "no statement on or before the period's end",
    "none_in_period": "no statement dated in the period",
    "stale": "statement out of date at the period's end",
    "not_compared": "its comparison is not on record: compare it again",
}
WHY_NOT = {
    "no_note": "no note on it",
    "reopened": "reopened since the last note",
    "figures_changed": "the difference changed since the last note",
    "expected_day_passed": "the day it was expected to clear has passed",
}
NOTE = ("A certificate records what was compared for one source and period, and who certified it. It blocks no bill and no report, "
        "changes nothing in the book and is not an audit.")


class QueueError(rc.ReconciliationError):
    """This cannot be recorded or read, with the reason."""


def _words(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _day(value, label: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value or "").strip())
    except ValueError:
        raise QueueError(f"Give the {label} as YYYY-MM-DD.")


def _actor(role) -> None:
    if UserRole(role) not in ACTORS:
        raise QueueError("Break owners and notes, the weekly review and a reconciliation certificate are for operations and the "
                         "portfolio team.")


def _rate(matched: int, compared: int) -> float | None:
    return round(matched / compared, 4) if compared else None


# -- Age and bands -------------------------------------------------------------------------------------

def bands(firm: Firm) -> dict | None:
    return ((firm.settings or {}).get("reconciliation") or {}).get("age_bands")


def aged_line(firm: Firm) -> int | None:
    return (bands(firm) or {}).get("aged_after_days")


def is_aged(age: int, line: int | None) -> bool | None:
    """None where the firm has recorded no line: the break is neither called aged nor young."""
    return None if line is None else age > line


def band_labels(upper: list[int]) -> list[str]:
    out, low = [], 0
    for top in upper:
        out.append(f"{low} to {top} days" if top > low else f"{top} days")
        low = top + 1
    return [*out, f"over {upper[-1]} days"]


def band_of(age: int, upper: list[int] | None) -> str | None:
    if not upper:
        return None
    labels = band_labels(upper)
    return next((labels[i] for i, top in enumerate(upper) if age <= top), labels[-1])


def prepare_bands(firm: Firm, role, *, upper_days=None, aged_after_days=None, reason=None) -> dict:
    if UserRole(role) != UserRole.ADMIN:
        raise QueueError("The break age bands are a firm setting: the administrator records them.")
    why = _words(reason, 500)
    if len(why) < 5:
        raise QueueError("Give the reason for the age bands; it goes on the audit log.")
    if upper_days in (None, "", []) and aged_after_days in (None, ""):
        raise QueueError("Give the band limits in days, the age past which a break is aged, or both.")

    def whole(v, label: str) -> int:
        text = str(v).strip()
        if not text.isdigit() or not 0 <= int(text) <= 3650:
            raise QueueError(f"{label} is a whole number of days, from 0 to 3650.")
        return int(text)

    before = bands(firm) or {}
    upper = before.get("upper_days")
    if upper_days not in (None, "", []):
        parts = upper_days if isinstance(upper_days, list) else [p for p in str(upper_days).replace(";", ",").split(",") if p.strip()]
        upper = [whole(p, "A band limit") for p in parts]
        if not upper or len(upper) > 8 or upper != sorted(set(upper)):
            raise QueueError("Give up to eight band limits in days, each larger than the one before, such as the days the person states.")
    line = before.get("aged_after_days")
    if aged_after_days not in (None, ""):
        line = whole(aged_after_days, "The age past which a break is aged")
    if upper == before.get("upper_days") and line == before.get("aged_after_days"):
        raise QueueError("Those are the age bands already on record.")
    return {"before": {"upper_days": before.get("upper_days"), "aged_after_days": before.get("aged_after_days")},
            "upper_days": upper, "aged_after_days": line, "reason": why}


async def record_bands(session: AsyncSession, firm: Firm, role, *, actor: User, **terms) -> dict:
    from app.aurea_core import platform_admin

    p = prepare_bands(firm, role, **terms)
    settings = dict(firm.settings or {})
    recorded = {"upper_days": p["upper_days"], "aged_after_days": p["aged_after_days"],
                "recorded": {"by": actor.email, "on": firm_time.today(firm).isoformat(), "reason": p["reason"]}}
    settings["reconciliation"] = {**(settings.get("reconciliation") or {}), "age_bands": recorded}
    firm.settings = settings
    platform_admin.audit(session, firm.id, actor, "reconciliation.age_bands_set", subject="Reconciliation break age bands", detail={
        "before": p["before"], "after": {"upper_days": p["upper_days"], "aged_after_days": p["aged_after_days"]}, "reason": p["reason"]})
    await session.flush()
    return {"bands_recorded": recorded, "before": p["before"]}


# -- Whether a break's status is documented ------------------------------------------------------------

def documented(firm: Firm, b: ReconBreak, today: date) -> dict:
    note, lapsed = None, None
    for h in b.history or []:
        event = h.get("event")
        if h.get("note") and (event == "follow_up" or event in rc.ACTIONS):
            note, lapsed = h, None
        elif event in ("reopened", "figures_changed") and note is not None:
            note, lapsed = None, event
    why = lapsed or "no_note"
    if note is not None:
        until = note.get("expected_by")
        if until and date.fromisoformat(until) < today:
            why = "expected_day_passed"
        else:
            return {"documented": True, "basis": "note" if note["event"] == "follow_up" else note["event"], "note": note["note"],
                    "noted_by": note.get("by"), "noted_on": firm_time.today(firm, datetime.fromisoformat(note["at"])).isoformat(),
                    "why_not": None}
    expected = (b.evidence or {}).get("expected_on")
    if b.cause == "not_yet_in_feed" and expected and date.fromisoformat(expected) >= today:
        return {"documented": True, "basis": "expected_in_feed", "note": f"Expected in the file by {expected}, as recorded",
                "noted_by": None, "noted_on": None, "why_not": None}
    return {"documented": False, "basis": None, "note": None, "noted_by": None, "noted_on": None, "why_not": why}


# -- What is on file -----------------------------------------------------------------------------------

class _Ground:
    """One read of what a firm has on file about reconciliation."""

    async def read(self, session: AsyncSession, firm: Firm, *, today: date | None = None) -> "_Ground":
        self.firm = firm
        self.today = today or firm_time.today(firm)
        self.accounts = {a.id: a for a in (await session.execute(
            select(Account).where(Account.firm_id == firm.id).order_by(Account.name))).scalars().all()}
        self.households = await rc.households_of(session, list(self.accounts.values()))
        self.instruments = {i.id: i for i in (await session.execute(
            select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all()}
        self.users = {u.id: u for u in (await session.execute(
            select(User).where(User.firm_id == firm.id).order_by(User.full_name))).scalars().all()}
        self.statements = [s for s in (await session.execute(select(CustodyStatement).where(
            CustodyStatement.firm_id == firm.id, CustodyStatement.status.in_(("current", "superseded"))))).scalars().all()
            if s.account_id in self.accounts]
        self.standing = list((await session.execute(select(ReconBreak).where(
            ReconBreak.firm_id == firm.id, ReconBreak.status.in_(rc.ACTIVE_STATUSES)))).scalars().all())
        self.sources = self._sources()
        return self

    def _sources(self) -> dict[str, dict]:
        """Each source that has given a statement: a custodian by name, or a registrar, depository or consolidated statement. A unit
        is what it speaks for: an account, or an account's folio or demat."""
        out: dict[str, dict] = {}
        spoken_by_custodian: set[uuid.UUID] = set()
        for s in sorted(self.statements, key=lambda s: (s.as_of, str(s.id))):
            kind = s.source_kind or "custodian"
            name = (s.custodian or "").strip() or "Custodian not named"
            key = f"{kind}:{name.casefold()}"[:150]
            label = name if kind == "custodian" else f"{sf.KIND_LABEL.get(kind, kind)} · {name}"
            source = out.setdefault(key, {"key": key, "kind": kind, "units": {}, "statement_ids": set()})
            source["label"] = label[:180]
            source["units"].setdefault((s.account_id, s.reference), []).append(s)
            source["statement_ids"].add(str(s.id))
            if s.source_kind is None:
                spoken_by_custodian.add(s.account_id)
        # An account held with a custodian that has given statements, and none for it: named as missing.
        for a in self.accounts.values():
            key = f"custodian:{(a.custodian or '').strip().casefold()}"[:150]
            if a.id not in spoken_by_custodian and key in out:
                out[key]["units"].setdefault((a.id, None), [])
        return out

    def source(self, wanted) -> dict:
        text = _words(wanted, 200).casefold()
        if not text:
            raise QueueError("Say which source: its key or name, as read_break_queue lists them.")
        hits = [s for s in self.sources.values() if text in (s["key"].casefold(), s["label"].casefold())]
        if len(hits) != 1:
            listed = "; ".join(s["label"] for s in self.sources.values()) or "none: no statement is on file"
            raise QueueError(f"'{_words(wanted, 80)}' is not one source on file. The sources are: {listed}.")
        return hits[0]

    def who(self, account_id: uuid.UUID) -> dict:
        hh = self.households.get(account_id)
        return {"account_id": str(account_id), "account": self.accounts[account_id].name,
                "household_id": str(hh[0]) if hh else None, "household": hh[1] if hh else None}

    def breaks_of(self, source: dict) -> list[ReconBreak]:
        return [b for b in self.standing
                if source["statement_ids"] & {str(b.statement_id), *((b.evidence or {}).get("statements") or [])}]

    def sources_of(self, b: ReconBreak) -> list[str]:
        ids = {str(b.statement_id), *((b.evidence or {}).get("statements") or [])}
        return sorted(s["label"] for s in self.sources.values() if s["statement_ids"] & ids)

    def break_view(self, b: ReconBreak) -> dict:
        age = max((self.today - b.first_seen).days, 0)
        line = aged_line(self.firm)
        doc = documented(self.firm, b, self.today)
        owner = self.users.get(b.owner_id) if b.owner_id else None
        base = rc.break_row(b, self.accounts, self.instruments, self.households)
        aged = is_aged(age, line)
        return {**{k: base[k] for k in ("id", "account_id", "account", "household", "household_id", "kind", "symbol", "name", "currency",
                                        "book", "custodian_value", "difference", "status", "cause", "next_step", "first_seen",
                                        "last_seen")},
                "sources": self.sources_of(b), "age_days": age, "band": band_of(age, (bands(self.firm) or {}).get("upper_days")),
                "aged": aged, **doc, "needs_status": aged is not False and not doc["documented"],
                "owner_id": str(owner.id) if owner else None, "owner": owner.full_name if owner else None,
                "expected_by": b.expected_by.isoformat() if b.expected_by else None,
                "expected_overdue": bool(b.expected_by and b.expected_by < self.today)}


async def views_of(session: AsyncSession, firm: Firm, breaks: list[ReconBreak]) -> list[dict]:
    """These breaks as the queue shows them."""
    ground = await _Ground().read(session, firm)
    return [ground.break_view(b) for b in breaks]


# -- What a source covers over a period ----------------------------------------------------------------

def _cover(ground: _Ground, source: dict, start: date, end: date) -> dict:
    """Each unit of a source over a period: the statement that speaks for it, and what that statement's comparison found."""
    units, gaps, covered_ids = [], [], set()
    items: dict[tuple, bool] = {}       # (account, holding) -> matched, for statement files
    counts = [0, 0]                     # compared, matched, for custodian statements
    custodian: list[dict] = []          # each custodian statement counted, with what it compared (B-481)
    seen_gaps: set[tuple] = set()

    def gap(account_id, kind: str, detail: str, reference=None, last: date | None = None) -> None:
        key = (account_id, kind, detail, reference)
        if key in seen_gaps:
            return
        seen_gaps.add(key)
        gaps.append({**ground.who(account_id), "kind": kind, "detail": detail, "reference": reference,
                     "last_statement": last.isoformat() if last else None})

    for (account_id, reference), statements in sorted(source["units"].items(), key=lambda u: (str(u[0][0]), u[0][1] or "")):
        until = [s for s in statements if s.as_of <= end]
        st = max(until, key=lambda s: (s.as_of, s.status == "current", s.created_at, str(s.id))) if until else None
        label = next((s.result.get("label") for s in reversed(statements) if (s.result or {}).get("label")), reference)
        if st is None:
            state = "no_statement"
        elif st.as_of < start:
            state = "none_in_period"
        elif (end - st.as_of).days > rc.STATEMENT_FRESH_DAYS:
            state = "stale"
        elif (st.result or {}).get("holdings" if st.source_kind else "positions_compared") is None:
            state = "not_compared"
        else:
            state = "covered"
        last = st.as_of if st else None
        units.append({**ground.who(account_id), "reference": label, "state": state,
                      "as_of": last.isoformat() if last else None, "document": st.source_document if st else None})
        if state != "covered":
            detail = STATE_TEXT[state] + (f" (last dated {last.isoformat()}, {(end - last).days} day(s) before it)" if last else "")
            gap(account_id, state, detail, label, last)
            continue
        covered_ids.add(str(st.id))
        result = st.result or {}
        if st.source_kind is None:
            match = result.get("match") or {"compared": result["positions_compared"], "matched": result["positions_matched"]}
            counts[0] += match["compared"]
            counts[1] += match["matched"]
            custodian.append({"statement_id": str(st.id), "account_id": account_id, "as_of": st.as_of.isoformat(),
                              "document": st.source_document, "compared": match["compared"], "matched": match["matched"]})
            for symbol in result.get("not_comparable") or []:
                gap(account_id, "not_comparable", f"{symbol}: moved since the statement's date and cannot be rolled back")
            if result.get("cash") != "compared":
                gap(account_id, "cash", "cash not on the statement" if result.get("cash") == "no_cash_on_statement"
                    else "cash not comparable")
        else:
            for holding, matched in result["holdings"].items():
                items[(account_id, holding)] = items.get((account_id, holding), True) and bool(matched)
            for n in (result.get("coverage") or {}).get("not_comparable") or []:
                gap(account_id, "not_comparable", f"{n['symbol']}: {n['reason_text']}")
            if result.get("incomplete"):
                gap(account_id, "line_unread", "a line of its folio or demat could not be read", label, last)
    compared = counts[0] + len(items)
    matched = counts[1] + sum(1 for v in items.values() if v)
    return {"units": units, "gaps": gaps, "covered_ids": covered_ids, "items": items, "counts": counts, "custodian_matches": custodian,
            "match": {"compared": compared, "matched": matched, "rate": _rate(matched, compared)}}


# -- Certificates --------------------------------------------------------------------------------------

async def _certificates(session: AsyncSession, firm_id: uuid.UUID) -> list[ReconCertificate]:
    return list((await session.execute(select(ReconCertificate).where(ReconCertificate.firm_id == firm_id)
                                       .order_by(ReconCertificate.reference))).scalars().all())


def _header(row: ReconCertificate, rows: list[ReconCertificate]) -> dict:
    later = [r for r in rows if (r.source_key, r.period_start, r.period_end) == (row.source_key, row.period_start, row.period_end)
             and r.reference > row.reference]
    return {"reference": row.reference, "source_key": row.source_key, "source_label": row.source_label,
            "period_start": row.period_start.isoformat(), "period_end": row.period_end.isoformat(), "coverage": row.coverage,
            "compared": row.compared, "matched": row.matched, "rate": _rate(row.matched, row.compared),
            "gaps": len((row.content or {}).get("gaps") or []), "breaks": (row.content or {}).get("break_counts") or {},
            "issued_on": row.issued_on.isoformat(), "issued_by": row.issued_by,
            "replaced_by": later[-1].reference if later else None}


def _fingerprint(coverage: str, match: dict, content: dict) -> tuple:
    return (coverage, match["compared"], match["matched"],
            sorted((u["account_id"], u["reference"] or "", u["as_of"] or "", u["state"]) for u in content["statements"]),
            sorted((g["account_id"], g["kind"], g["detail"]) for g in content["gaps"]),
            sorted((b["id"], b["status"], b["difference"], b["documented"], b["note"] or "") for b in content["breaks"]))


async def _next_reference(session: AsyncSession, firm: Firm, today: date) -> str:
    n = (await session.execute(select(func.count()).select_from(ReconCertificate)
                               .where(ReconCertificate.firm_id == firm.id))).scalar_one() + 1
    while True:
        ref = f"RC-{today.year}-{n:04d}"
        if not (await session.execute(select(ReconCertificate.id).where(
                ReconCertificate.firm_id == firm.id, ReconCertificate.reference == ref))).first():
            return ref
        n += 1


async def prepare_certificate(session: AsyncSession, firm: Firm, role, *, source=None, period_start=None, period_end=None,
                              note=None) -> dict:
    """Everything issuing a certificate would refuse, refused without writing, and exactly what it would say."""
    _actor(role)
    ground = await _Ground().read(session, firm)
    chosen = ground.source(source)
    start, end = _day(period_start, "first day of the period"), _day(period_end, "last day of the period")
    if end > ground.today:
        raise QueueError(f"A period cannot be certified before it ends: {end.isoformat()} is after today.")
    if start > end:
        raise QueueError("The period starts after it ends.")
    cover = _cover(ground, chosen, start, end)
    mine = ground.breaks_of(chosen)
    inside = [ground.break_view(b) for b in mine if b.first_seen <= end]
    open_ones = [b for b in inside if b["needs_status"]]
    if open_ones:
        line = aged_line(firm)
        which = (f"break(s) older than {line} day(s)" if line is not None else "standing break(s)")
        why = "" if line is not None else " The firm has recorded no age past which a break is aged, so every standing break needs one."
        named = "; ".join(f"{b['symbol'] or 'Cash'} on {b['account']} ({b['age_days']} day(s), {WHY_NOT[b['why_not']]})"
                          for b in sorted(open_ones, key=lambda b: -b["age_days"])[:6])
        raise QueueError(f"No certificate: {len(open_ones)} {which} have no documented status: {named}"
                         + (f"; and {len(open_ones) - 6} more" if len(open_ones) > 6 else "")
                         + f".{why} Record where each stands with record_break_follow_up.")
    # Breaks a person marked fixed whose statement is one this certificate counts: the statement still shows the difference.
    resolved = (await session.execute(select(ReconBreak).where(
        ReconBreak.firm_id == firm.id, ReconBreak.status == "resolved"))).scalars().all()
    fixed = [ground.break_view(b) for b in resolved if str(b.statement_id) in cover["covered_ids"]]
    fields = ("id", "account_id", "account", "household", "symbol", "kind", "currency", "book", "custodian_value", "difference",
              "status", "cause", "first_seen", "age_days", "aged", "documented", "basis", "note", "noted_by", "owner", "expected_by")
    listed = [{k: b[k] for k in fields} for b in sorted(inside + fixed, key=lambda b: (-b["age_days"], b["id"]))]
    outside: list[str] = []
    file_ids = {s.file_id for ss in chosen["units"].values() for s in ss if s.file_id and str(s.id) in cover["covered_ids"]}
    if file_ids:
        known, _ = await sf.resolve_references(session, firm.id)
        for f in (await session.execute(select(StatementFile).where(StatementFile.id.in_(file_ids)))).scalars().all():
            outside += [ln["label"] for ln in f.lines or [] if ln["reference"] not in known]
    content = {
        "statements": cover["units"], "gaps": cover["gaps"], "outside": sorted(set(outside)), "breaks": listed,
        "break_counts": {"standing": len(inside), "aged": None if aged_line(firm) is None else sum(1 for b in inside if b["aged"]),
                         "documented": sum(1 for b in inside if b["documented"]),
                         "not_yet_aged_undocumented": sum(1 for b in inside if not b["documented"]), "marked_fixed": len(fixed),
                         "first_seen_after_period": len(mine) - len(inside)},
        "aged_after_days": aged_line(firm), "match": cover["match"], "as_at": ground.today.isoformat(),
    }
    coverage = "partial" if cover["gaps"] else "full"
    rows = await _certificates(session, firm.id)
    same = [r for r in rows if (r.source_key, r.period_start, r.period_end) == (chosen["key"], start, end)]
    if same and _fingerprint(coverage, cover["match"], content) == _fingerprint(same[-1].coverage, same[-1].content["match"],
                                                                                same[-1].content):
        raise QueueError(f"{same[-1].reference} already certifies that source for that period, and nothing on it has changed since.")
    return {"source": chosen, "period_start": start, "period_end": end, "coverage": coverage, "match": cover["match"],
            "content": content, "note": _words(note, 500) or None, "replaces": same[-1].reference if same else None,
            "reference": await _next_reference(session, firm, ground.today), "today": ground.today}


async def issue_certificate(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    # The breaks are locked first, so none changes between the check and the record.
    await session.execute(select(ReconBreak.id).where(
        ReconBreak.firm_id == firm.id, ReconBreak.status.in_(rc.ACTIVE_STATUSES)).with_for_update())
    p = await prepare_certificate(session, firm, role, **terms)
    row = ReconCertificate(
        firm_id=firm.id, reference=p["reference"], source_key=p["source"]["key"], source_label=p["source"]["label"],
        period_start=p["period_start"], period_end=p["period_end"], coverage=p["coverage"], compared=p["match"]["compared"],
        matched=p["match"]["matched"], content=p["content"], note=p["note"], issued_on=p["today"], issued_by=by[:200],
        created_at=utcnow())
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="recon_certificate_issued", actor=by, content={
        "certificate": row.reference, "source": row.source_label, "period_start": row.period_start.isoformat(),
        "period_end": row.period_end.isoformat(), "coverage": row.coverage, "compared": row.compared, "matched": row.matched,
        "gaps": len(p["content"]["gaps"]), "breaks": [b["id"] for b in p["content"]["breaks"]], "replaces": p["replaces"]})
    return await certificate(session, firm, reference=row.reference)


async def certificate(session: AsyncSession, firm: Firm, *, reference=None) -> dict:
    """One certificate as it was issued (the newest when none is named), the others listed, and apart from it what stands on its
    source now that it does not carry."""
    rows = await _certificates(session, firm.id)
    out = {"certificates": [_header(r, rows) for r in reversed(rows)][:50], "certificate": None, "since": None, "blocks": False,
           "note": NOTE}
    if reference:
        wanted = str(reference).strip().upper()
        row = next((r for r in rows if r.reference == wanted), None)
        if row is None:
            raise QueueError(f"There is no certificate {wanted} here.")
    elif rows:
        row = rows[-1]
    else:
        return out
    out["certificate"] = {**_header(row, rows), "content": row.content, "certifier_note": row.note}
    ground = await _Ground().read(session, firm)
    source = ground.sources.get(row.source_key)
    carried = {b["id"] for b in (row.content or {}).get("breaks") or []}
    now = {str(b.id) for b in ground.standing}
    out["since"] = {
        "standing_not_on_it": sum(1 for b in (ground.breaks_of(source) if source else []) if str(b.id) not in carried),
        "on_it_still_standing": len(carried & now)}
    return out


# -- Follow-up: an owner, and where a break stands -----------------------------------------------------

async def _owner(session: AsyncSession, firm: Firm, wanted) -> User:
    text = _words(wanted, 254).casefold()
    people = [u for u in (await session.execute(select(User).where(User.firm_id == firm.id, User.is_active.is_(True))
                                                .order_by(User.full_name))).scalars().all() if UserRole(u.role) in ACTORS]
    hits = [u for u in people if text in (str(u.id), u.email.casefold(), u.full_name.casefold())]
    if len(hits) != 1:
        listed = "; ".join(f"{u.full_name} ({u.email})" for u in people) or "none"
        raise QueueError("A break is owned by one person in operations or the portfolio team. "
                         f"{'More than one matches that name: give the email. ' if hits else ''}They are: {listed}.")
    return hits[0]


async def prepare_follow_up(session: AsyncSession, firm: Firm, role, *, break_ids=None, owner=None, expected_by=None,
                            note=None, lock: bool = False) -> dict:
    _actor(role)
    raw = break_ids if isinstance(break_ids, list) else [p for p in str(break_ids or "").replace(";", ",").split(",") if p.strip()]
    try:
        ids = list(dict.fromkeys(i if isinstance(i, uuid.UUID) else uuid.UUID(str(i).strip()) for i in raw))
    except ValueError:
        raise QueueError("Name each break by its id, as read_break_queue returns it.")
    if not ids or len(ids) > MAX_BREAKS_AT_ONCE:
        raise QueueError(f"Name from one to {MAX_BREAKS_AT_ONCE} breaks, by the ids read_break_queue returns.")
    stmt = select(ReconBreak).where(ReconBreak.firm_id == firm.id, ReconBreak.id.in_(ids))
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    found = {b.id: b for b in (await session.execute(stmt)).scalars().all()}
    if len(found) != len(ids):
        raise QueueError("That break was not found.")
    closed = [b for b in found.values() if str(b.status) not in rc.ACTIVE_STATUSES]
    if closed:
        raise QueueError(f"A break that is {closed[0].status} is closed, so nothing more is recorded on it.")
    words = _words(note, 500) or None
    if words is not None and len(words) < 5:
        raise QueueError("Say where the break stands, in a few words.")
    person = await _owner(session, firm, owner) if str(owner or "").strip() else None
    until = _day(expected_by, "day it is expected to clear") if str(expected_by or "").strip() else None
    today = firm_time.today(firm)
    if until is not None and words is None:
        raise QueueError("Say what it is waiting for: an expected day goes with a note.")
    if until is not None and until < today:
        raise QueueError("The day a break is expected to clear cannot be in the past.")
    if words is None and person is None:
        raise QueueError("Give an owner, a note on where the break stands, or both.")
    rows = [found[i] for i in ids]
    if words is None and all(b.owner_id == person.id for b in rows):
        raise QueueError(f"{person.full_name} already owns that.")
    return {"breaks": rows, "owner": person, "expected_by": until, "note": words}


async def record_follow_up(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_follow_up(session, firm, role, lock=True, **terms)
    now = utcnow()
    for b in p["breaks"]:
        history = list(b.history or [])
        if p["owner"] is not None and b.owner_id != p["owner"].id:
            history.append({"at": now.isoformat(), "by": by, "event": "owner_assigned", "owner": p["owner"].email})
            b.owner_id = p["owner"].id
        if p["note"] is not None:
            history.append({"at": now.isoformat(), "by": by, "event": "follow_up", "note": p["note"],
                            "expected_by": p["expected_by"].isoformat() if p["expected_by"] else None})
            b.expected_by = p["expected_by"]        # a note replaces where it stood, the expected day with it
        b.history = history
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="recon_break_follow_up", actor=by, content={
        "breaks": [str(b.id) for b in p["breaks"]], "owner": p["owner"].email if p["owner"] else None,
        "expected_by": p["expected_by"].isoformat() if p["expected_by"] else None, "note": p["note"]})
    return {"followed_up": await views_of(session, firm, p["breaks"]),
            "owner": p["owner"].full_name if p["owner"] else None, "recorded_note": p["note"],
            "expected_by": p["expected_by"].isoformat() if p["expected_by"] else None, "blocks": False}


# -- The weekly review ---------------------------------------------------------------------------------

async def prepare_review(session: AsyncSession, firm: Firm, role, *, note=None) -> dict:
    """The queue a review recorded now would be kept with: the aged breaks, or every standing one where no line is recorded."""
    _actor(role)
    words = _words(note, 1000)
    if len(words) < 10:
        raise QueueError("Say what the review found or decided, in a sentence.")
    ground = await _Ground().read(session, firm)
    views = [ground.break_view(b) for b in ground.standing]
    line = aged_line(firm)
    reviewed = sorted((v for v in views if v["aged"] is not False), key=lambda v: (-v["age_days"], v["id"]))
    fields = ("id", "account", "household", "symbol", "difference", "status", "cause", "age_days", "documented", "why_not", "owner",
              "expected_by")
    return {"note": words, "held_on": ground.today, "content": {
        "aged_after_days": line, "standing": len(views), "aged": None if line is None else len(reviewed),
        "reviewed": [{k: v[k] for k in fields} for v in reviewed],
        "needs_status": sum(1 for v in reviewed if not v["documented"]), "unowned": sum(1 for v in reviewed if not v["owner"])}}


async def record_review(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_review(session, firm, role, **terms)
    row = ReconReview(firm_id=firm.id, held_on=p["held_on"], note=p["note"], content=p["content"], recorded_by=by[:200],
                      created_at=utcnow())
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="recon_review_recorded", actor=by, content={
        "review_id": str(row.id), "held_on": row.held_on.isoformat(), "note": row.note,
        "breaks": [b["id"] for b in p["content"]["reviewed"]], "needs_status": p["content"]["needs_status"]})
    return {"review": _review_view(row), "reviewed": p["content"]["reviewed"], "blocks": False}


def _review_view(row: ReconReview) -> dict:
    c = row.content or {}
    return {"held_on": row.held_on.isoformat(), "by": row.recorded_by, "note": row.note,
            "reviewed": len(c.get("reviewed") or []), "standing": c.get("standing"), "needs_status": c.get("needs_status"),
            "unowned": c.get("unowned"), "aged_after_days": c.get("aged_after_days")}


# -- The queue -----------------------------------------------------------------------------------------

async def queue(session: AsyncSession, firm: Firm, *, today: date | None = None) -> dict:
    """The standing breaks with their owners, ages and statuses, each source's match rate now, the reviews and the certificates."""
    ground = await _Ground().read(session, firm, today=today)
    today = ground.today
    views = sorted((ground.break_view(b) for b in ground.standing),
                   key=lambda v: (not v["needs_status"], -v["age_days"], -abs(v["difference"]), v["id"]))
    line = aged_line(firm)
    recorded = bands(firm)
    upper = (recorded or {}).get("upper_days")
    certificates = await _certificates(session, firm.id)
    headers = [_header(r, certificates) for r in certificates]
    sources, files, custodian = [], {}, [0, 0]
    for source in sorted(ground.sources.values(), key=lambda s: s["label"].casefold()):
        cover = _cover(ground, source, today - timedelta(days=rc.STATEMENT_FRESH_DAYS), today)
        for key, matched in cover["items"].items():
            files[key] = files.get(key, True) and matched
        custodian = [custodian[0] + cover["counts"][0], custodian[1] + cover["counts"][1]]
        dates = [s.as_of for ss in source["units"].values() for s in ss]
        mine = [h for h in headers if h["source_key"] == source["key"]]
        sources.append({
            "key": source["key"], "label": source["label"], "kind": source["kind"], **cover["match"],
            "latest_statement": max(dates).isoformat() if dates else None, "units": len(cover["units"]),
            "units_compared": sum(1 for u in cover["units"] if u["state"] == "covered"),
            "not_covered": [{k: u[k] for k in ("account", "household", "reference", "state", "as_of")}
                            for u in cover["units"] if u["state"] != "covered"][:20],
            "gaps": len(cover["gaps"]), "standing_breaks": len(ground.breaks_of(source)),
            "certificate": max(mine, key=lambda h: (h["period_end"], h["reference"])) if mine else None})
    compared = custodian[0] + len(files)
    matched = custodian[1] + sum(1 for v in files.values() if v)
    reviews = list((await session.execute(select(ReconReview).where(ReconReview.firm_id == firm.id)
                                          .order_by(ReconReview.held_on.desc(), ReconReview.created_at.desc()))).scalars().all())
    since = (today - reviews[0].held_on).days if reviews else None
    spoken = {s.account_id for s in ground.statements}
    owners = [{"id": str(u.id), "name": u.full_name, "email": u.email, "role": str(getattr(u.role, "value", u.role)),
               "breaks": sum(1 for v in views if v["owner_id"] == str(u.id))}
              for u in ground.users.values() if u.is_active and UserRole(u.role) in ACTORS]
    by_band = [{"label": label, "count": sum(1 for v in views if v["band"] == label)} for label in band_labels(upper)] if upper else []
    return {
        "as_of": today.isoformat(),
        "bands": {"upper_days": upper, "aged_after_days": line, "recorded": recorded.get("recorded")} if recorded else None,
        "counts": {"standing": len(views), "aged": None if line is None else sum(1 for v in views if v["aged"]),
                   "documented": sum(1 for v in views if v["documented"]),
                   "needs_status": sum(1 for v in views if v["needs_status"]),
                   "unowned": sum(1 for v in views if not v["owner"])},
        "by_band": by_band, "queue": views[:QUEUE_SHOWN], "owners": owners, "sources": sources,
        "match": {"compared": compared, "matched": matched, "rate": _rate(matched, compared),
                  "fresh_within_days": rc.STATEMENT_FRESH_DAYS},
        "accounts_without_statement": len(set(ground.accounts) - spoken),
        "reviews": {"days_since": since, "due": since is None or since >= REVIEW_EVERY_DAYS,
                    "recent": [_review_view(r) for r in reviews[:5]]},
        "certificates": list(reversed(headers))[:20], "blocks": False, "note": NOTE,
    }


# -- Beside bills and reports --------------------------------------------------------------------------

async def beside(session: AsyncSession, firm_id: uuid.UUID, household_ids) -> dict | None:
    """For each household: the breaks standing on its accounts and each source's latest certificate that compared one of them. Figures
    only, for staff beside a bill or a report; it blocks nothing. None where the firm has no statement and no certificate."""
    certificates = await _certificates(session, firm_id)
    if not certificates and not (await session.execute(select(CustodyStatement.id).where(
            CustodyStatement.firm_id == firm_id).limit(1))).first():
        return None
    wanted = {str(h) for h in household_ids if h}
    accounts = list((await session.execute(select(Account).where(Account.firm_id == firm_id))).scalars().all())
    owned: dict[str, set[uuid.UUID]] = {}
    for account_id, (hid, _) in (await rc.households_of(session, accounts)).items():
        if str(hid) in wanted:
            owned.setdefault(str(hid), set()).add(account_id)
    standing = (await session.execute(select(ReconBreak.account_id).where(
        ReconBreak.firm_id == firm_id, ReconBreak.status.in_(rc.ACTIVE_STATUSES)))).scalars().all()
    latest: dict[str, ReconCertificate] = {}
    for c in sorted(certificates, key=lambda c: (c.period_end, c.reference)):
        latest[c.source_key] = c
    households = {}
    for hid in sorted(wanted):
        mine = owned.get(hid, set())
        ids = {str(a) for a in mine}
        found, compared = [], set()
        for c in sorted(latest.values(), key=lambda c: c.reference):
            hit = {u["account_id"] for u in c.content["statements"] if u["state"] == "covered" and u["account_id"] in ids}
            if hit:
                compared |= hit
                found.append({"reference": c.reference, "source_label": c.source_label, "period_start": c.period_start.isoformat(),
                              "period_end": c.period_end.isoformat(), "coverage": c.coverage})
        households[hid] = {"standing_breaks": sum(1 for a in standing if a in mine), "accounts": len(mine),
                           "certified_accounts": len(compared), "certificates": found}
    return {"blocks": False, "households": households}
