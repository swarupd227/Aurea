"""The advertisement library (B-565, India L200-7): what happens to a piece after compliance decides it.

`ad_approval` says what was approved. This keeps, each added and never edited:

  how long   an approval stands to the day compliance recorded for it, else for the period the firm set (compliance, with a reason),
             else with no end on file. No period is assumed. Past its day it covers no text; within 14 days it is a re-review task.
  withdrawal compliance withdraws an approval with a reason; it covers no text from then on.
  where      a person records that a piece is live at a place, or has been taken down, from what they saw. Words copied from the
             place are compared with the approved wording by their hash. Nothing here crawls, publishes or takes anything down.
  blocks     the disclosure blocks marketing carries, in the firm's own words from a document. A new version leaves the earlier one
             readable as "earlier wording" wherever a text still carries it. A block missing from a text is shown, and a person decides.
  reference  an outside body's approval reference, as a person recorded it. Nothing requires it.

Live material with no standing approval, changed words or an earlier block raises compliance's task and blocks nothing. A place
nobody recorded is not read, and none recorded does not mean nothing is live.
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import ad_approval, firm_time
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.ad_library import AdDisclosureBlock, AdLibraryEvent, AdPlacement
from app.models.india_batch_c import AdDecision, AdSubmission
from app.models.tenant import Firm
from app.provenance import ledger

DUE_WITHIN = 14
MAX_PERIOD = 3650
STEPS = {"withdraw": "Withdraw the approval", "review_by": "Set the day it stands to", "external_reference": "Record an outside approval reference"}
VALIDITY = {"current": "Stands", "due": "Re-review due", "expired": "Expired", "withdrawn": "Withdrawn", "no_end": "No end set"}
PLACE_STATES = {"matches": "Approved wording", "not_compared": "Words not compared", "differs": "Words differ from the approval",
                "no_approval": "No approval on file", "expired": "Approval expired", "withdrawn": "Approval withdrawn", "removed": "Taken down"}
PLACE_ACTION = ("differs", "no_approval", "expired", "withdrawn")
SOURCE = "The firm's advertisement library, as its people recorded it"


class AdLibraryError(ad_approval.AdApprovalError):
    """This cannot be done, with the reason."""


def _norm(text: str | None) -> str:
    return " ".join((text or "").split()).casefold()


def _need_india(firm: Firm) -> None:
    if not ad_approval.applies(firm):
        raise AdLibraryError("The advertisement library is for a firm that holds an Indian licence.")


def _compliance(role) -> None:
    if role not in ad_approval.DECIDERS:
        raise AdLibraryError("Compliance records this.")


def day(value, label: str) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise AdLibraryError(f"{label} is a date, YYYY-MM-DD.")


def _short(value: str | None, limit: int, label: str) -> str | None:
    out = " ".join((value or "").split()) or None
    if out and len(out) > limit:
        raise AdLibraryError(f"{label} is at most {limit} characters.")
    return out


class Library:
    """One read of the firm's library, and every state worked out from it."""

    def __init__(self, firm: Firm, events, blocks, places, approvals, submissions):
        self.firm, self.today = firm, firm_time.today(firm)
        self.events, self.blocks, self.places = events, blocks, places
        self.approvals = approvals              # approval id -> AdDecision (approvals only)
        self.submissions = submissions          # submission id -> AdSubmission
        periods = [e for e in events if e.kind == "period"]
        self.period_event = periods[-1] if periods else None
        self.period = self.period_event.days if self.period_event else None

    def latest(self, kind: str, approval_id) -> AdLibraryEvent | None:
        return next((e for e in reversed(self.events) if e.kind == kind and e.approval_id == approval_id), None)

    def validity(self, d: AdDecision) -> dict:
        own = self.latest("review_by", d.id)
        if own is not None:
            ends, basis = own.expires_on, "Recorded for this approval"
        elif self.period:
            ends, basis = firm_time.today(self.firm, d.created_at) + timedelta(days=self.period), f"The firm's period of {self.period} days"
        else:
            ends, basis = None, "No day recorded and the firm has set no period"
        gone = self.latest("withdrawn", d.id)
        if gone is not None:
            state = "withdrawn"
        elif ends is None:
            state = "no_end"
        elif ends < self.today:
            state = "expired"
        else:
            state = "due" if (ends - self.today).days <= DUE_WITHIN else "current"
        ref = self.latest("external_ref", d.id)
        return {"state": state, "label": VALIDITY[state], "expires_on": ends.isoformat() if ends else None, "basis": basis,
                "withdrawn_reason": gone.reason if gone else None, "withdrawn_by": gone.recorded_by if gone else None,
                "external_reference": None if ref is None else {"reference": ref.reference, "issued_by": ref.issued_by,
                                                                "on": ref.on_date.isoformat() if ref.on_date else None}}

    def stands(self, d: AdDecision) -> bool:
        return self.validity(d)["state"] in ("current", "due", "no_end")

    # -- Disclosure blocks --------------------------------------------------------------------------------

    def current_blocks(self) -> dict[str, AdDisclosureBlock]:
        latest: dict[str, AdDisclosureBlock] = {}
        for b in sorted(self.blocks, key=lambda x: x.version):
            latest[b.name_key] = b
        return {k: b for k, b in latest.items() if not b.retired}

    def read_blocks(self, text: str | None) -> list[dict]:
        """Each current block against a text: carried, an earlier wording carried, or missing."""
        body, out = _norm(text), []
        for key, b in sorted(self.current_blocks().items()):
            if _norm(b.body) in body:
                state = "carried"
            elif any(x.name_key == key and x.version < b.version and _norm(x.body) != _norm(b.body) and _norm(x.body) in body for x in self.blocks):
                state = "earlier"
            else:
                state = "missing"
            out.append({"name": b.name, "version": b.version, "state": state})
        return out

    # -- Places -------------------------------------------------------------------------------------------

    def latest_places(self) -> dict[tuple[str, str], AdPlacement]:
        out: dict[tuple[str, str], AdPlacement] = {}
        for p in self.places:
            out[(p.channel, _norm(p.place))] = p
        return out

    def place_state(self, p: AdPlacement) -> str:
        if not p.live:
            return "removed"
        d = self.approvals.get(p.approval_id)
        if d is None:
            return "no_approval"
        v = self.validity(d)["state"]
        if v in ("expired", "withdrawn"):
            return v
        if p.text_hash is None:
            return "not_compared"
        return "matches" if p.text_hash == d.text_hash else "differs"

    def place_row(self, p: AdPlacement) -> dict:
        d = self.approvals.get(p.approval_id)
        sub = self.submissions.get(d.submission_id) if d else None
        state = self.place_state(p)
        blocks = self.read_blocks(p.seen_text) if p.live and p.seen_text else []
        return {"place": p.place, "channel": p.channel, "channel_label": ad_approval.CHANNELS.get(p.channel), "state": state,
                "state_label": PLACE_STATES[state], "seen_on": p.seen_on.isoformat(), "approval_id": str(d.id) if d else None,
                "title": sub.title if sub else None, "earlier_blocks": [b["name"] for b in blocks if b["state"] == "earlier"],
                "missing_blocks": [b["name"] for b in blocks if b["state"] == "missing"], "evidence": p.evidence,
                "recorded_by": p.recorded_by,
                "action": state in PLACE_ACTION or any(b["state"] == "earlier" for b in blocks)}

    def place_rows(self) -> list[dict]:
        rows = [self.place_row(p) for p in self.latest_places().values()]
        return sorted(rows, key=lambda r: (not r["action"], r["state"] == "removed", r["place"].casefold()))

    # -- Re-reviews ---------------------------------------------------------------------------------------

    def replaced(self, d: AdDecision) -> bool:
        """A later standing approval of the same words, or of the submission that follows this one, takes this one's place."""
        for other in self.approvals.values():
            if other.id == d.id or other.created_at < d.created_at or not self.stands(other):
                continue
            sub = self.submissions.get(other.submission_id)
            if other.text_hash == d.text_hash or (sub is not None and sub.supersedes_id == d.submission_id):
                return True
        return False

    def deadline_items(self) -> list[dict]:
        out = []
        for d in self.approvals.values():
            v = self.validity(d)
            sub = self.submissions.get(d.submission_id)
            if v["state"] == "withdrawn" or sub is None or self.replaced(d):
                continue
            name = f"{sub.title[:70]} ({str(d.id)[:8]})"
            if v["expires_on"]:
                out.append({"label": f"Advertisement re-review: {name}, approval stands to {v['expires_on']}", "due": date.fromisoformat(v["expires_on"]),
                            "source": SOURCE, "detail": v["basis"]})
            if v["state"] != "expired":
                for b in self.read_blocks(sub.body):
                    if b["state"] == "earlier":
                        out.append({"label": f"Advertisement re-review: {name} carries earlier {b['name'][:40]} wording, before version {b['version']}",
                                    "due": self.today, "source": SOURCE, "detail": "The disclosure block has a newer version"})
        for p in self.latest_places().values():
            r = self.place_row(p)
            if r["action"]:
                why = r["state_label"] if r["state"] in PLACE_ACTION else "Earlier disclosure wording"
                out.append({"label": f"Live material: {p.place[:80]}: {why.lower()}, seen {r['seen_on']}", "due": p.seen_on, "source": SOURCE,
                            "detail": f"{r['channel_label']}; {p.evidence}"})
        return out


async def load(session: AsyncSession, firm: Firm) -> Library:
    async def rows(model):
        return list((await session.execute(select(model).where(model.firm_id == firm.id).order_by(model.created_at, model.id))).scalars().all())

    return Library(firm, await rows(AdLibraryEvent), await rows(AdDisclosureBlock), await rows(AdPlacement),
                   {d.id: d for d in await rows(AdDecision) if d.decision == "approved"}, {x.id: x for x in await rows(AdSubmission)})


async def deadline_items(session: AsyncSession, firm: Firm) -> list[dict]:
    if not ad_approval.applies(firm):
        return []
    return (await load(session, firm)).deadline_items()


async def _raise_now(session: AsyncSession, firm: Firm) -> list[dict]:
    """The tasks due now, under the titles the daily job reads, so none is raised twice."""
    from app.aurea_core import india_reminders

    items = []
    for d in await deadline_items(session, firm):
        days = (d["due"] - firm_time.today(firm)).days
        if days <= DUE_WITHIN:
            items.append({"kind": "ad_review", "label": d["label"], "due_on": d["due"].isoformat(), "source": d["source"], "assumed": None, "days": days})
    return await india_reminders.raise_firm_items(session, firm, items)


def summary(lib: Library) -> dict:
    places = lib.place_rows()
    live = [p for p in places if p["state"] != "removed"]
    states = [lib.validity(d)["state"] for d in lib.approvals.values()]
    blocks = [{"name": b.name, "version": b.version, "body": b.body, "document": b.source_document, "recorded_by": b.recorded_by,
               "on": firm_time.today(lib.firm, b.created_at).isoformat()} for _, b in sorted(lib.current_blocks().items())]
    return {"period_days": lib.period, "period_reason": lib.period_event.reason if lib.period_event else None,
            "due": states.count("due"), "expired": states.count("expired"), "withdrawn": states.count("withdrawn"), "blocks": blocks, "places": places,
            # Nothing recorded as live is not assessed, never a clean count.
            "live": len(live) if places else None, "live_needing_action": sum(1 for p in live if p["action"]) if places else None}


# -- Writes ------------------------------------------------------------------------------------------------

async def _approval(session: AsyncSession, firm: Firm, approval_id) -> AdDecision:
    try:
        aid = approval_id if isinstance(approval_id, uuid.UUID) else uuid.UUID(str(approval_id))
    except ValueError:
        raise AdLibraryError("Give the approval's id from the list.")
    d = await session.get(AdDecision, aid)
    if d is None or d.firm_id != firm.id or d.decision != "approved":
        raise AdLibraryError("No approval with that id is on file here.")
    return d


def check_end(today: date, expires_on) -> date | None:
    ends = day(expires_on, "The day it stands to")
    if ends is not None and ends <= today:
        raise AdLibraryError("The day an approval stands to is after today.")
    return ends


async def prepare_step(session: AsyncSession, firm: Firm, role, *, approval_id=None, kind: str | None = None, reason: str | None = None,
                       expires_on=None, reference: str | None = None, issued_by: str | None = None, referenced_on=None) -> dict:
    _need_india(firm)
    _compliance(role)
    k = (kind or "").strip().lower()
    if k not in STEPS:
        raise AdLibraryError(f"The step is one of {', '.join(STEPS)}.")
    d = await _approval(session, firm, approval_id)
    lib = await load(session, firm)
    v = lib.validity(d)
    why = (reason or "").strip() or None
    out = {"approval": d, "submission": lib.submissions.get(d.submission_id), "kind": k, "reason": why, "validity": v, "expires_on": None,
           "reference": None, "issued_by": None, "on": None, "places": [p for p in lib.place_rows() if p["approval_id"] == str(d.id) and p["state"] != "removed"]}
    if k == "external_reference":
        out["reference"] = _short(reference, 120, "The reference")
        if not out["reference"]:
            raise AdLibraryError("Give the reference as the outside body issued it.")
        out["issued_by"] = _short(issued_by, 120, "The body")
        out["on"] = day(referenced_on, "The day of the reference")
        if out["on"] and out["on"] > lib.today:
            raise AdLibraryError("The day of the reference is not after today.")
        return out
    if v["state"] == "withdrawn":
        raise AdLibraryError("This approval is already withdrawn.")
    if not why or len(why) < 5:
        raise AdLibraryError("Give the reason.")
    if k == "review_by":
        if v["state"] == "expired":
            raise AdLibraryError("This approval has expired: the wording is submitted again and decided again.")
        if ad_approval.promises(firm, out["submission"].body if out["submission"] else None):
            raise AdLibraryError("This wording promises a return or safety, so its approval is not carried further.")
        out["expires_on"] = check_end(lib.today, expires_on)
        if out["expires_on"] is None:
            raise AdLibraryError("Give the day the approval stands to.")
    return out


async def _event(session: AsyncSession, firm: Firm, *, by: str, **values) -> AdLibraryEvent:
    row = AdLibraryEvent(created_at=utcnow(), firm_id=firm.id, recorded_by=by, **values)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="ad_library_event", actor=by, content={
        k: (v if v is None or isinstance(v, int) else str(v)) for k, v in values.items()})
    return row


async def record_step(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_step(session, firm, role, **terms)
    kind = {"withdraw": "withdrawn", "review_by": "review_by", "external_reference": "external_ref"}[p["kind"]]
    await _event(session, firm, by=by, kind=kind, approval_id=p["approval"].id, expires_on=p["expires_on"], reference=p["reference"],
                 issued_by=p["issued_by"], on_date=p["on"], reason=p["reason"])
    raised = await _raise_now(session, firm)
    return {**await ad_approval.overview(session, firm, focus=p["approval"].submission_id), "tasks_raised": raised}


async def prepare_period(session: AsyncSession, firm: Firm, role, *, days=None, reason: str | None = None) -> dict:
    _need_india(firm)
    _compliance(role)
    try:
        n = int(days)
    except (TypeError, ValueError):
        raise AdLibraryError("Give the number of days an approval stands, or 0 for no period.")
    if not 0 <= n <= MAX_PERIOD:
        raise AdLibraryError(f"The period is between 0 (none) and {MAX_PERIOD} days.")
    if len((reason or "").strip()) < 5:
        raise AdLibraryError("Give the reason, naming the policy it comes from.")
    lib = await load(session, firm)
    before = lib.period
    after = Library(firm, [*lib.events, AdLibraryEvent(kind="period", days=n or None)], lib.blocks, lib.places, lib.approvals, lib.submissions)
    changed = [after.validity(d)["state"] for d in after.approvals.values() if lib.validity(d)["state"] != after.validity(d)["state"]]
    return {"days": n or None, "before": before, "reason": reason.strip(), "expired_by_this": changed.count("expired"), "due_by_this": changed.count("due")}


async def set_period(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_period(session, firm, role, **terms)
    await _event(session, firm, by=by, kind="period", days=p["days"], reason=p["reason"])
    raised = await _raise_now(session, firm)
    return {**await ad_approval.overview(session, firm), "tasks_raised": raised}


async def prepare_placement(session: AsyncSession, firm: Firm, role, *, place: str | None = None, channel: str | None = None, seen_on=None,
                            evidence: str | None = None, approval_id=None, text: str | None = None, removed=None) -> dict:
    _need_india(firm)
    if role not in ad_approval.SUBMITTERS:
        raise AdLibraryError("Staff record where a piece is live.")
    name = _short(place, 200, "The place")
    if not name or len(name) < 3:
        raise AdLibraryError("Name the place: the page, account or list, precisely.")
    ch = (channel or "").strip().lower()
    if ch not in ad_approval.CHANNELS:
        raise AdLibraryError(f"The channel is one of {', '.join(ad_approval.CHANNELS)}.")
    lib = await load(session, firm)
    seen = day(seen_on, "The day seen")
    if seen is None or seen > lib.today:
        raise AdLibraryError("Give the day it was seen, not after today.")
    proof = _short(evidence, 300, "The evidence")
    if not proof or len(proof) < 3:
        raise AdLibraryError("Name the evidence: the screenshot or file, and where it is kept.")
    before = lib.latest_places().get((ch, _norm(name)))
    if before is not None and seen < before.seen_on:
        raise AdLibraryError(f"A later day is already on file for this place ({before.seen_on.isoformat()}).")
    gone = ad_approval._truthy(removed)
    body = (text or "").strip() or None
    if body and len(body) > ad_approval.MAX_TEXT:
        raise AdLibraryError(f"The words are over {ad_approval.MAX_TEXT:,} characters.")
    digest = ad_approval.text_hash(body) if body else None
    if gone:
        if before is None or not before.live:
            raise AdLibraryError("Nothing is on file as live at this place.")
        aid, body, digest = before.approval_id, None, None
    elif approval_id not in (None, ""):
        aid = (await _approval(session, firm, approval_id)).id
    else:
        # The words seen decide which approval they are; failing that, what was last recorded for the place.
        same = [d for d in lib.approvals.values() if digest and d.text_hash == digest]
        same.sort(key=lambda d: (lib.stands(d), d.created_at))
        aid = same[-1].id if same else (before.approval_id if before is not None and before.live else None)
        if aid is None and body is None:
            raise AdLibraryError("Give the approval's id, or the words as they read there, so the place can be read against an approval.")
    row = AdPlacement(firm_id=firm.id, channel=ch, place=name, approval_id=aid, live=not gone, seen_on=seen, seen_text=body,
                      text_hash=digest, evidence=proof)
    return {"row": row, "reading": lib.place_row(row), "before": None if before is None else lib.place_row(before)}


async def record_placement(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_placement(session, firm, role, **terms)
    row = p["row"]
    row.created_at, row.recorded_by = utcnow(), by
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="ad_placement", actor=by, content={
        "channel": row.channel, "place": row.place, "live": row.live, "seen_on": row.seen_on.isoformat(),
        "approval_id": str(row.approval_id) if row.approval_id else None, "text_hash": row.text_hash, "evidence": row.evidence})
    raised = await _raise_now(session, firm)
    return {**await ad_approval.overview(session, firm), "tasks_raised": raised}


async def prepare_block(session: AsyncSession, firm: Firm, role, *, name: str | None = None, text: str | None = None, document: str | None = None,
                        reason: str | None = None, retire=None) -> dict:
    _need_india(firm)
    _compliance(role)
    label = _short(name, 80, "The block's name")
    if not label or len(label) < 3:
        raise AdLibraryError("Name the block, for example Market risk warning.")
    proof = _short(document, 300, "The document")
    if not proof or len(proof) < 3:
        raise AdLibraryError("Name the document the wording comes from.")
    lib = await load(session, firm)
    key = _norm(label)
    versions = sorted((b for b in lib.blocks if b.name_key == key), key=lambda b: b.version)
    before = versions[-1] if versions else None
    live = before if before is not None and not before.retired else None
    end = ad_approval._truthy(retire)
    why = (reason or "").strip() or None
    body = (text or "").strip()
    if end:
        if live is None:
            raise AdLibraryError("No block of that name is in use.")
        body = live.body
    else:
        if len(body) < 10 or len(body) > 2000:
            raise AdLibraryError("Give the block's words as they are used, 10 to 2,000 characters.")
        if live is not None and _norm(live.body) == _norm(body):
            raise AdLibraryError("These are already the block's words.")
    if before is not None and (not why or len(why) < 5):
        raise AdLibraryError("Give the reason for the change.")
    row = AdDisclosureBlock(firm_id=firm.id, name=before.name if before else label, name_key=key, version=(before.version + 1) if before else 1,
                            body=body, retired=end, source_document=proof, reason=why)
    after = Library(firm, lib.events, [*lib.blocks, row], lib.places, lib.approvals, lib.submissions)
    carrying = [s.title for d in after.approvals.values() if after.stands(d) and (s := after.submissions.get(d.submission_id))
                and any(b["name"] == row.name and b["state"] == "earlier" for b in after.read_blocks(s.body))]
    return {"row": row, "before": live, "carrying_earlier": carrying}


async def record_block(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_block(session, firm, role, **terms)
    row = p["row"]
    row.created_at, row.recorded_by = utcnow(), by
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="ad_disclosure_block", actor=by, content={
        "name": row.name, "version": row.version, "retired": row.retired, "text_hash": ad_approval.text_hash(row.body), "document": row.source_document,
        "reason": row.reason})
    raised = await _raise_now(session, firm)
    return {**await ad_approval.overview(session, firm), "tasks_raised": raised}
