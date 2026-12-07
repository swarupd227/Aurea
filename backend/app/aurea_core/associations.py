"""The association and referral register (B-566, India L200-7 sections 3 and 4).

Compliance records, from its document, an arrangement with a content creator, a referrer, a product maker or a platform: the
registration as the document states it, the form the arrangement takes, what is paid in the document's own words, and a review
day only where a person gives one. Each later step is added and never edited:

  review      the day it was reviewed, what was found, the document, and the next review day if one is set
  change      new terms from a document (registration, form, payment or review day), with why
  end         the day it ended, with why
  withdraw    a review, change or end recorded in error
  set_aside   the whole entry, recorded in error
  note        anything else

A registration is what the document says and is checked with nobody. Which forms of association are permitted is for counsel and
has not been read, so nothing here calls an arrangement permitted or refuses one. A creator or referrer whose document states no
registration is marked for compliance to read. No payment is worked out. A review day raises compliance's task through the
India reminders and **blocks nothing**. The register feeds the conflicts inventory; the conflict's mitigation and disclosure stay
a person's words. An empty register does not mean the firm has no such arrangement, and nothing says the firm is compliant.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, governance
from app.core.security import UserRole
from app.models.associations import Association, AssociationStep
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = frozenset({UserRole.COMPLIANCE})
READERS = governance.READERS                      # compliance, a branch leader, operations and an administrator
DUE_SOON = 30

KINDS = {"content_creator": "Content creator", "referrer": "Referrer", "manufacturer": "Product maker", "platform": "Platform"}
REGISTRATIONS = {"stated": "Registration stated", "states_none": "Document states none", "not_stated": "Document does not say"}
FORMS = {"investor_education": "Investor education", "promotion": "Promotion", "referral": "Client referrals",
         "revenue_share": "Revenue share", "other": "Another form"}
PAYMENTS = {"none": "No payment", "fixed": "Fixed fee", "per_referral": "Per referral", "revenue_share": "Share of revenue",
            "other": "Another payment", "not_stated": "Document does not say"}
PAID = ("fixed", "per_referral", "revenue_share", "other")
LOOK_AT = ("content_creator", "referrer")          # the kinds a missing registration is marked on
STEP_KINDS = {"review": "Reviewed", "change": "Terms changed", "end": "Ended", "note": "Note", "withdraw": "Withdraw a step",
              "set_aside": "Set aside as recorded in error"}
WITHDRAWABLE = ("review", "change", "end")
STATES = {"active": "Active", "ended": "Ended", "set_aside": "Set aside"}
TERMS = ("registration", "registration_detail", "form", "payment", "payment_terms")
EMPTY = "Nothing is on the association register. That does not mean the firm has no such arrangement."
NOTE = ("What compliance recorded from each document. A registration is as the document states it and is checked with nobody, the "
        "permitted forms of association have not been read by counsel, and nothing here says the firm is compliant.")


class AssociationError(ValueError):
    """This cannot be recorded or read, with the reason."""


def applies(firm: Firm | None) -> bool:
    return governance.applies(firm)


def _words(value) -> str:
    return " ".join(str(value or "").split())


def _text(value, least: int, limit: int, ask: str, what: str) -> str:
    words = _words(value)
    if len(words) < least:
        raise AssociationError(ask)
    if len(words) > limit:
        raise AssociationError(f"The {what} is over {limit:,} characters.")
    return words


def _optional(value, limit: int, what: str) -> str | None:
    words = _words(value)
    if len(words) > limit:
        raise AssociationError(f"The {what} is over {limit:,} characters.")
    return words or None


def _choice(value, choices: dict, what: str) -> str:
    key = _words(value).lower().replace("-", "_").replace(" ", "_")
    if key not in choices:
        raise AssociationError(f"The {what} is one of {', '.join(choices)}. Take it from the document.")
    return key


def _day(value, label: str) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        raise AssociationError(f"Give {label} as YYYY-MM-DD.")


def _past(value, label: str, today: date) -> date:
    day = _day(value, label)
    if day > today:
        raise AssociationError(f"{label[0].upper()}{label[1:]} cannot be in the future.")
    return day


def _document(value) -> str:
    return _text(value, 5, 300, "Name the document the record rests on, and where it is filed.", "document")


def _check_terms(terms: dict) -> None:
    """The terms agree with themselves: a stated registration is quoted, a payment says what the document says."""
    if terms["registration"] == "stated" and not terms["registration_detail"]:
        raise AssociationError("Give the registration as the document states it.")
    if terms["registration"] != "stated" and terms["registration_detail"]:
        raise AssociationError("A registration is quoted only where the document states one.")
    if terms["payment"] in PAID and not terms["payment_terms"]:
        raise AssociationError("Give the payment terms in the document's own words.")
    if terms["payment"] not in PAID and terms["payment_terms"]:
        raise AssociationError("Payment terms are given only where the document provides for a payment.")


# -- Reading the rows --------------------------------------------------------------------------------------------------

async def _all(session: AsyncSession, firm_id: uuid.UUID) -> list[tuple[Association, list[AssociationStep]]]:
    rows = (await session.execute(select(Association).where(Association.firm_id == firm_id)
                                  .order_by(Association.reference))).scalars().all()
    steps: dict[uuid.UUID, list] = {}
    for s in (await session.execute(select(AssociationStep).where(AssociationStep.firm_id == firm_id)
                                    .order_by(AssociationStep.number))).scalars().all():
        steps.setdefault(s.association_id, []).append(s)
    return [(r, steps.get(r.id, [])) for r in rows]


def standing(steps: list[AssociationStep]) -> list[AssociationStep]:
    gone = {s.target_number for s in steps if s.kind == "withdraw"}
    return [s for s in steps if s.number not in gone and s.kind != "withdraw"]


def _latest(steps, kind: str):
    return next((s for s in reversed(standing(steps)) if s.kind == kind), None)


def state_of(steps: list[AssociationStep]) -> str:
    if _latest(steps, "set_aside"):
        return "set_aside"
    return "ended" if _latest(steps, "end") else "active"


def terms_of(row: Association, steps: list[AssociationStep]) -> dict:
    """The terms as they stand: what was first recorded, then each change in turn."""
    terms = {f: getattr(row, f) for f in TERMS}
    for s in standing(steps):
        if s.kind == "change":
            terms.update({f: after for f, (_, after) in (s.changes or {}).items() if f in TERMS})
    return terms


def review_day(row: Association, steps: list[AssociationStep]) -> date | None:
    """The next review day: the last one a review or a change gave. A review that set no next day leaves none."""
    day = row.review_on
    for s in standing(steps):
        if s.kind == "review" or (s.kind == "change" and s.review_on):
            day = s.review_on
    return day


async def find(session: AsyncSession, reference, *, firm_id: uuid.UUID) -> tuple[Association, list[AssociationStep]]:
    wanted = _words(reference).upper()
    rows = await _all(session, firm_id)
    found = [(r, s) for r, s in rows if r.reference == wanted]
    if not found:
        named = [(r, s) for r, s in rows if r.party.upper() == wanted and state_of(s) != "set_aside"]
        found = [x for x in named if state_of(x[1]) == "active"] or named
    if len(found) != 1:
        raise AssociationError(f"No single arrangement '{_words(reference)}' is on the register. Give its ASC reference: "
                               "read_associations lists them.")
    return found[0]


# -- Recording ---------------------------------------------------------------------------------------------------------

def _gate(firm: Firm, role) -> None:
    if not applies(firm):
        raise AssociationError("The association register is kept for a firm holding an Indian licence.")
    if UserRole(role) not in RECORDERS:
        raise AssociationError("The association register is recorded by compliance, from the documents.")


async def prepare_association(session: AsyncSession, firm: Firm, role, *, party=None, kind=None, agreed_on=None,
                              registration=None, registration_detail=None, form=None, payment=None, payment_terms=None,
                              review_on=None, document=None) -> dict:
    _gate(firm, role)
    today = firm_time.today(firm)
    name = _text(party, 2, 200, "Name who the arrangement is with.", "name")
    what = _choice(kind, KINDS, "kind of party")
    agreed = _past(agreed_on, "the day the document is dated", today)
    terms = {"registration": _choice(registration, REGISTRATIONS, "registration"),
             "registration_detail": _optional(registration_detail, 200, "registration"),
             "form": _choice(form, FORMS, "form of the arrangement"),
             "payment": _choice(payment, PAYMENTS, "payment"),
             "payment_terms": _optional(payment_terms, 500, "payment terms")}
    _check_terms(terms)
    review = _day(review_on, "the review day") if review_on else None
    if review and review < agreed:
        raise AssociationError("The review day cannot be before the day the document is dated.")
    filed = _document(document)
    rows = await _all(session, firm.id)
    for row, steps in rows:
        if row.party.lower() == name.lower() and row.kind == what and state_of(steps) == "active" \
                and terms_of(row, steps)["form"] == terms["form"]:
            raise AssociationError(f"That arrangement is already on the register as {row.reference}: add a step to it.")
    prefix = f"ASC-{today.year}-"
    last = max((int(r.reference.rsplit("-", 1)[1]) for r, _ in rows if r.reference.startswith(prefix)), default=0)
    return {"reference": f"{prefix}{last + 1:04d}", "party": name, "kind": what, "agreed_on": agreed, **terms,
            "review_on": review, "document": filed}


async def record_association(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_association(session, firm, role, **terms)
    row = Association(firm_id=firm.id, recorded_by=by[:200], **p)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="association_recorded", actor=by, content={
        **p, "agreed_on": p["agreed_on"].isoformat(), "review_on": p["review_on"].isoformat() if p["review_on"] else None})
    return {**await staff_view(session, firm, role), "recorded": row.reference}


async def prepare_step(session: AsyncSession, firm: Firm, role, *, association=None, kind=None, on=None, next_review_on=None,
                       registration=None, registration_detail=None, form=None, payment=None, payment_terms=None, document=None,
                       note=None, step_number=None) -> dict:
    _gate(firm, role)
    today = firm_time.today(firm)
    row, steps = await find(session, association, firm_id=firm.id)
    kind = _words(kind).lower()
    if kind not in STEP_KINDS:
        raise AssociationError(f"A step is one of {', '.join(STEP_KINDS)}.")
    state = state_of(steps)
    if state == "set_aside":
        raise AssociationError(f"{row.reference} was set aside as recorded in error: nothing more is added to it.")
    if state == "ended" and kind in ("review", "change", "end"):
        raise AssociationError(f"{row.reference} has ended. Withdraw that step first if it is wrong, or record a new arrangement.")
    out = {"row": row, "kind": kind, "state": state, "on": today, "review_on": None, "changes": None, "document": None,
           "note": _optional(note, 2000, "note"), "target": None}
    if on and kind in ("review", "change", "end"):
        out["on"] = _past(on, "the day", today)
    if kind in ("review", "change", "end") and out["on"] < row.agreed_on:
        raise AssociationError(f"That is before the document is dated ({row.agreed_on.isoformat()}).")
    if next_review_on and kind in ("review", "change"):
        out["review_on"] = _day(next_review_on, "the next review day")
        if out["review_on"] <= out["on"]:
            raise AssociationError("The next review day is after the day of this step.")
    if kind == "review":
        out["note"] = _text(note, 5, 2000, "Say what the review found.", "note")
        out["document"] = _document(document)
    elif kind == "change":
        now = terms_of(row, steps)
        new = dict(now)
        if registration:
            new["registration"] = _choice(registration, REGISTRATIONS, "registration")
            if new["registration"] != "stated":
                new["registration_detail"] = None
        if registration_detail:
            new["registration_detail"] = _optional(registration_detail, 200, "registration")
        if form:
            new["form"] = _choice(form, FORMS, "form of the arrangement")
        if payment:
            new["payment"] = _choice(payment, PAYMENTS, "payment")
            if new["payment"] not in PAID:
                new["payment_terms"] = None
        if payment_terms:
            new["payment_terms"] = _optional(payment_terms, 500, "payment terms")
        _check_terms(new)
        out["changes"] = {f: [now[f], new[f]] for f in TERMS if new[f] != now[f]}
        before = review_day(row, steps)
        if out["review_on"] and out["review_on"] != before:
            out["changes"]["review_on"] = [before.isoformat() if before else None, out["review_on"].isoformat()]
        if not out["changes"]:
            raise AssociationError("Say what changed: nothing given differs from what is on file.")
        out["note"] = _text(note, 5, 2000, "Say why the terms change.", "reason")
        out["document"] = _document(document)
    elif kind == "end":
        if not on:
            raise AssociationError("Give the day it ended as YYYY-MM-DD.")
        out["note"] = _text(note, 5, 2000, "Say why it ended.", "reason")
        out["document"] = _optional(document, 300, "document")
    elif kind == "note":
        out["note"] = _text(note, 5, 2000, "Say what to note.", "note")
    elif kind == "set_aside":
        out["note"] = _text(note, 8, 2000, "Say why the entry is wrong.", "reason")
    else:  # withdraw
        try:
            number = int(float(step_number))
        except (TypeError, ValueError):
            raise AssociationError("Give the number of the step to withdraw.")
        target = next((s for s in standing(steps) if s.number == number), None)
        if target is None or target.kind not in WITHDRAWABLE:
            raise AssociationError(f"Step {number} is not one that can be withdrawn.")
        if target.kind != "end" and any(s.kind in ("change", "end") and s.number > number for s in standing(steps)):
            raise AssociationError(f"A later step rests on step {number}: withdraw that one first.")
        out["target"] = target
        out["note"] = _text(note, 5, 2000, "Say why it is withdrawn.", "reason")
    return out


async def record_step(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_step(session, firm, role, **terms)
    row = p["row"]
    _, steps = await find(session, row.reference, firm_id=firm.id)
    step = AssociationStep(firm_id=firm.id, association_id=row.id, number=len(steps) + 1, kind=p["kind"], happened_on=p["on"],
                           review_on=p["review_on"], changes=p["changes"], document=p["document"], note=p["note"],
                           target_number=p["target"].number if p["target"] else None, recorded_by=by[:200])
    session.add(step)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="association_step", actor=by, content={
        "reference": row.reference, "step": step.number, "kind": step.kind, "on": step.happened_on.isoformat(),
        "review_on": step.review_on.isoformat() if step.review_on else None, "changes": step.changes, "document": step.document,
        "note": step.note, "withdraws": step.target_number})
    return {**await staff_view(session, firm, role, reference=row.reference), "recorded": row.reference, "step": step.number}


# -- Views -------------------------------------------------------------------------------------------------------------

def _view(row: Association, steps: list, today: date) -> dict:
    state, terms = state_of(steps), terms_of(row, steps)
    due = review_day(row, steps) if state == "active" else None
    reviewed, ended = _latest(steps, "review"), _latest(steps, "end")
    gone = {s.target_number for s in steps if s.kind == "withdraw"}
    review_state = None if state != "active" else "not_set" if due is None else \
        "overdue" if due < today else "due_soon" if (due - today).days <= DUE_SOON else "upcoming"
    return {
        "id": str(row.id), "reference": row.reference, "party": row.party, "kind": row.kind, "kind_label": KINDS[row.kind],
        "agreed_on": row.agreed_on.isoformat(), "document": row.document, "state": state, "state_label": STATES[state],
        "registration": terms["registration"], "registration_label": REGISTRATIONS[terms["registration"]],
        "registration_detail": terms["registration_detail"], "form": terms["form"], "form_label": FORMS[terms["form"]],
        "payment": terms["payment"], "payment_label": PAYMENTS[terms["payment"]], "payment_terms": terms["payment_terms"],
        "to_read": state == "active" and row.kind in LOOK_AT and terms["registration"] != "stated",
        "review_on": due.isoformat() if due else None, "review_state": review_state,
        "reviewed_on": reviewed.happened_on.isoformat() if reviewed else None,
        "ended_on": ended.happened_on.isoformat() if ended else None,
        "steps": [{"number": s.number, "kind": s.kind, "label": STEP_KINDS[s.kind], "on": s.happened_on.isoformat(),
                   "review_on": s.review_on.isoformat() if s.review_on else None, "changes": s.changes, "document": s.document,
                   "note": s.note, "withdraws": s.target_number, "withdrawn": s.number in gone, "by": s.recorded_by}
                  for s in steps],
        "recorded_by": row.recorded_by}


async def _views(session: AsyncSession, firm: Firm) -> list[dict]:
    today = firm_time.today(firm)
    return [_view(r, s, today) for r, s in await _all(session, firm.id)]


def _counts(views: list[dict]) -> dict:
    live = [v for v in views if v["state"] == "active"]
    return {"active": len(live), "ended": sum(1 for v in views if v["state"] == "ended"),
            "paid": sum(1 for v in live if v["payment"] in PAID), "to_read": sum(1 for v in live if v["to_read"]),
            "review_overdue": sum(1 for v in live if v["review_state"] == "overdue"),
            "review_not_set": sum(1 for v in live if v["review_state"] == "not_set")}


async def overview(session: AsyncSession, firm: Firm, *, reference: str | None = None) -> dict:
    today = firm_time.today(firm)
    if not applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "associations": [],
                "message": "The association register is kept for a firm holding an Indian licence."}
    views = await _views(session, firm)
    wanted = views
    if reference:
        row, _ = await find(session, reference, firm_id=firm.id)
        wanted = [v for v in views if v["id"] == str(row.id)]
    # Active first: the review that is latest, then the soonest, then those with no day.
    order = {s: i for i, s in enumerate(STATES)}
    wanted = sorted(wanted, key=lambda v: (order[v["state"]], v["review_on"] or "9999", v["reference"]))
    return {"applies": True, "as_of": today.isoformat(), "one": bool(reference), "associations": wanted,
            "state": "assessed" if any(v["state"] != "set_aside" for v in views) else "not_assessed",
            "counts": _counts(views), "empty": None if views else EMPTY, "note": NOTE}


async def staff_view(session: AsyncSession, firm: Firm, role, **terms) -> dict:
    if UserRole(role) not in READERS:
        raise AssociationError("The association register is read by compliance, a branch leader, operations and an administrator.")
    return {**await overview(session, firm, **terms), "can_record": UserRole(role) in RECORDERS}


async def conflict_facts(session: AsyncSession, firm: Firm) -> dict[str, str]:
    """What the register holds for the two conflicts it feeds, as a short figure (B-559's inventory)."""
    live = [v for v in await _views(session, firm) if v["state"] != "set_aside"]

    def said(rows: list[dict]) -> str:
        if not rows:
            return "Not assessed: nothing on the association register"
        c = _counts(rows)
        out = f"Active arrangements on file: {c['active']}. Paid: {c['paid']}. Ended: {c['ended']}"
        if c["to_read"]:
            out += f". No registration on the document: {c['to_read']}"
        return out

    return {"in.referral_arrangements": said([v for v in live if v["kind"] != "platform"]),
            "in.platform_revenue_share": said([v for v in live if v["kind"] == "platform"])}


async def deadline_items(session: AsyncSession, firm: Firm) -> list[dict]:
    """Each active arrangement's review for the countdown, from the recorded day only. The reference and the day lead the
    label, so a long name cut off a task's title still leaves the reminder job one task per review period."""
    out = []
    for v in await _views(session, firm):
        if v["state"] != "active":
            continue
        due = date.fromisoformat(v["review_on"]) if v["review_on"] else None
        when = f" on {v['review_on']}" if due else ""
        out.append({"label": f"Review {v['reference']}{when}: arrangement with {v['party']}", "due": due, "source": v["document"],
                    "detail": None if due else "No review day recorded"})
    return out


def said(result: dict) -> str:
    if not result.get("applies"):
        return result["message"]
    if result.get("empty"):
        return result["empty"]
    if result.get("one"):
        v = result["associations"][0]
        review = f"review {v['review_on']}" if v["review_on"] else "no review day recorded"
        return f"{v['reference']}, {v['party']} ({v['kind_label'].lower()}): {v['state_label'].lower()}" + (
            f", {review}." if v["state"] == "active" else ".")
    c = result["counts"]
    out = f"{c['active']} active arrangement(s), {c['paid']} with a payment, {c['ended']} ended."
    if c["to_read"]:
        out += f" {c['to_read']} creator or referrer with no registration on the document."
    out += f" {c['review_overdue']} review(s) overdue, {c['review_not_set']} with no review day."
    return out
