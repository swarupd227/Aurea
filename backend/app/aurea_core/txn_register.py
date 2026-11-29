"""The transaction register: each submission and its answer, rejects by cause and the straight-through rate (B-466, India L200-4 sections 3
and 9).

A person records each instruction sent to a rail or a registrar (a purchase, redemption, switch or share order, or a service request: SIP
registration or cease, STP, SWP, bank, nominee or contact change) from the document that shows it, and then what happened to it, each from its
own document. Everything is added once and never edited:

  submitted   the instruction, with the day it went, its rail and, where there is one, the order on the blotter. A rejected fund purchase needs
              no NAV day. Sending a rejected one again is a new submission that names the one it sends again
  confirmed   the rail's or the registrar's confirmation
  rejected    the answer with its cause (KYC status, bank-name mismatch, third-party payment, signature mismatch, stale folio data, other) and,
              if given, the rail's words
  touch       something a person had to do by hand, classified. The classes are this build's own: no published list was read
  withdraw    an answer, a touch or the submission itself taken back, with the reason; the step stays on record

Where a submission stands is worked out from its steps. A mutual fund order with a registrar's confirmation already on file (`mf_orders`,
B-294) is read as submitted and confirmed rather than typed again, and an answer a person records on the register stands over it. An order's
settlement (`blotter`, B-463), NAV day (`mf_orders`, B-464) and errors (`error_register`, B-476) are read from those modules and shown beside
it; failed SIP instalments and debits (`sip_failures`, B-465) are counted there and shown beside the register, never inside its rates.

Rejects are per hundred submitted. Straight-through is confirmed with no manual touch recorded and not sent again after a rejection, out of
those answered: a touch nobody recorded cannot be counted. A submission counts in the month it was sent. A month with nothing submitted is
"not assessed", never nil, and the figures cover only what is on the register: orders on the blotter with nothing recorded are listed as such.

No rail or registrar is connected (that needs exchange membership and the registrar), so nothing is confirmed here by anyone but a person from a
document. No PAN or Aadhaar is kept. Nothing here writes an order, a holding, a unit or cash, and nothing is sent anywhere.
"""
from __future__ import annotations

import re
import uuid
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import blotter, error_register, firm_time, kyc_india, market_holidays, markets, mf_figures, mf_orders, sip_failures
from app.aurea_core.billing import account_owners
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.enums import OrderStatus
from app.models.graph import Household
from app.models.portfolio import Instrument
from app.models.tenant import Firm
from app.models.trading import Execution, Order
from app.models.txn_register import TxnStep, TxnSubmission
from app.provenance import ledger

RECORDERS = frozenset({UserRole.OPERATIONS, UserRole.ADVISER, UserRole.PARAPLANNER})
READERS = frozenset({UserRole.OPERATIONS, UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE,
                     UserRole.BRANCH_LEADER, UserRole.ADMIN})

ORDER_KINDS = {"purchase": "Purchase", "redemption": "Redemption", "switch": "Switch", "equity_order": "Share order"}
SERVICE_KINDS = {"sip_registration": "SIP registration", "sip_cease": "SIP cease", "stp": "STP", "swp": "SWP", "bank_change": "Bank change",
                 "nominee_change": "Nominee change", "contact_update": "Contact update"}
KINDS = {**ORDER_KINDS, **SERVICE_KINDS}
FUND_KINDS = ("purchase", "redemption", "switch")
RAILS = {**{k: v for k, v in mf_orders.RAILS.items() if k != "other"}, "cams": "CAMS", "kfintech": "KFintech", "broker": "Broker or exchange",
         "depository": "Depository participant", "other": "Another rail"}
CAUSES = {"kyc": "KYC status", "bank_name": "Bank-name mismatch", "third_party": "Third-party payment", "signature": "Signature mismatch",
          "stale_folio": "Stale folio data", "other": "Other"}
# This build's own classification: no published list of manual touches was read.
TOUCHES = {"rekeyed": "Keyed again by hand", "data_correction": "Data corrected", "document_chase": "Document or signature chased",
           "follow_up": "Rail or registrar chased", "manual_path": "Sent outside the rail", "other": "Another touch"}
STEPS = ("submitted", "confirmed", "rejected", "touch", "withdraw")
ANSWERS = ("confirmed", "rejected")
STATES = {"waiting": "Waiting", "confirmed": "Confirmed", "rejected": "Rejected"}
SOURCES = {"register": "Recorded on the register", "fund_order_record": "From the fund order record"}
NOT_PLACED = (OrderStatus.DRAFT, OrderStatus.STAGED)
NEVER_SENT = (OrderStatus.DRAFT, OrderStatus.STAGED, OrderStatus.CANCELLED)
DEFAULT_MONTHS, MAX_MONTHS, UNRECORDED_SHOWN = 6, 24, 20
NOT_ASSESSED = "not assessed"
EMPTY = "Nothing is on the transaction register. That does not mean nothing was submitted or rejected."
NOTE = ("From what a person recorded and from fund orders with a registrar's confirmation on file; no rail or registrar is connected. Rejects are "
        "per hundred submitted; straight-through is confirmed with no recorded manual touch and not sent again, out of those answered. Nothing "
        "here writes an order, holding or cash.")
# A PAN is five letters, four digits and a letter.
_PAN = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{5}[0-9]{4}[A-Za-z](?![A-Za-z0-9])")


class TxnRegisterError(ValueError):
    """This cannot be recorded or read, with the reason."""


def applies(firm: Firm | None) -> bool:
    return mf_orders.applies(firm)


def _day(value, label: str, today: date) -> date:
    if value in (None, ""):
        raise TxnRegisterError(f"Give the {label} as YYYY-MM-DD, as the document shows it.")
    try:
        day = value if isinstance(value, date) else date.fromisoformat(str(value).strip())
    except ValueError:
        raise TxnRegisterError(f"Give the {label} as YYYY-MM-DD.")
    if day > today:
        raise TxnRegisterError(f"The {label} cannot be ahead of today.")
    return day


def _text(value, label: str, limit: int) -> str | None:
    """Free text as it will be kept: tidied, within its length, and carrying no PAN or Aadhaar."""
    text = " ".join(str(value or "").split())
    if not text:
        return None
    if len(text) > limit:
        raise TxnRegisterError(f"The {label} is up to {limit} characters.")
    if _PAN.search(text) or kyc_india.AADHAAR_NUMBER.search(text):
        raise TxnRegisterError(f"The {label} reads as carrying a PAN or an Aadhaar number, and neither is kept on this register. Leave it out.")
    return text


# -- Working a submission from its steps ----------------------------------------------------------------------

def standing(steps: list[TxnStep]) -> list[TxnStep]:
    """The steps that count: every one a later withdrawal has not taken back."""
    gone = {s.target_number for s in steps if s.kind == "withdraw"}
    return [s for s in sorted(steps, key=lambda s: s.number) if s.number not in gone and s.kind != "withdraw"]


def is_withdrawn(steps: list[TxnStep]) -> bool:
    return any(s.kind == "withdraw" and s.target_number == 0 for s in steps)


def answer_of(steps: list[TxnStep]) -> TxnStep | None:
    found = [s for s in standing(steps) if s.kind in ANSWERS]
    return found[-1] if found else None


async def _rows(session: AsyncSession, firm_id: uuid.UUID) -> list[tuple[TxnSubmission, list[TxnStep]]]:
    records = (await session.execute(select(TxnSubmission).where(TxnSubmission.firm_id == firm_id)
                                     .order_by(TxnSubmission.submitted_on, TxnSubmission.reference))).scalars().all()
    steps: dict[uuid.UUID, list[TxnStep]] = {}
    for s in (await session.execute(select(TxnStep).where(TxnStep.firm_id == firm_id).order_by(TxnStep.number))).scalars().all():
        steps.setdefault(s.submission_id, []).append(s)
    return [(r, steps.get(r.id, [])) for r in records]


async def _fund_records(session: AsyncSession, firm: Firm) -> dict:
    return await mf_orders._latest(session, firm.id) if mf_orders.in_force(firm) else {}


async def _order_chips(session: AsyncSession, firm: Firm, ids: set[uuid.UUID], recs: dict, role) -> dict[uuid.UUID, dict]:
    """Each linked order as the blotter, the NAV rule and the error register read it. Nothing is decided here."""
    if not ids:
        return {}
    today, market = firm_time.today(firm), markets.for_firm(firm)
    orders = (await session.execute(select(Order).where(Order.firm_id == firm.id, Order.id.in_(list(ids))))).scalars().all()
    booked: dict = {}
    for oid, done in (await session.execute(select(Execution.order_id, Execution.settled).where(
            Execution.firm_id == firm.id, Execution.order_id.in_(list(ids))))).all():
        booked[oid] = booked.get(oid, True) and bool(done)
    instruments = {i.id: i for i in (await session.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all()}
    figures_ = await mf_figures.values(session, firm) if any(o.id in recs for o in orders) else {}
    calendars = await market_holidays.standing(session, firm)
    errors: dict[uuid.UUID, list[str]] = {}
    if role is not None and UserRole(role) in error_register.READERS:
        for row, steps in await error_register._rows(session, firm.id):
            if error_register.status_of(steps) == "not_an_error":
                continue
            for s in error_register.standing(steps):
                if s.kind == "order" and s.order_id in ids and row.reference not in errors.setdefault(s.order_id, []):
                    errors[s.order_id].append(row.reference)
    out = {}
    for o in orders:
        day = firm_time.today(firm, o.created_at)
        filled = float(o.filled_quantity or 0)
        settles = (blotter.settlement_date(day, market, blotter.settlement_calendar(calendars, instruments.get(o.instrument_id)))
                   if filled and market else None)
        rec = recs.get(o.id)
        out[o.id] = {"order_id": str(o.id), "confirmation": blotter.confirmation(o, day) if filled else None, "side": str(o.side),
                     "symbol": getattr(instruments.get(o.instrument_id), "symbol", "?"), "status": str(o.status),
                     "settlement": blotter.settlement_state(o, fills_booked=booked.get(o.id, False), settles=settles, today=today) if filled else None,
                     "nav_state": mf_orders.compare(rec, o, today, figures_, calendars.fund)["state"] if rec is not None else None,
                     "errors": sorted(errors.get(o.id, []))}
    return out


async def entries(session: AsyncSession, firm: Firm, *, role=None) -> list[dict]:
    """Every standing submission: those a person recorded, and each fund order with a registrar's confirmation that the register does not
    already cover. Reads only."""
    if not applies(firm):
        return []
    today = firm_time.today(firm)
    live = [(r, s) for r, s in await _rows(session, firm.id) if not is_withdrawn(s)]
    recs = await _fund_records(session, firm)
    owners = await account_owners(session, firm.id)
    homes = {str(h.id): h.name for h in (await session.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
    chips = await _order_chips(session, firm, {r.order_id for r, _ in live if r.order_id} | set(recs), recs, role)
    refs = {r.id: r.reference for r, _ in live}
    items: list[dict] = []

    def item(*, reference, source, kind, rail, submitted_on: date, state, household_id, account_id, order_id, answered_on=None, answer_from=None,
             answer=None, touches=(), resubmits=None, **more) -> dict:
        owner = owners.get(account_id) or {}
        hid = str(household_id) if household_id else owner.get("household_id")
        straight = None if state == "waiting" else state == "confirmed" and not touches and resubmits is None
        return {"reference": reference, "source": source, "source_label": SOURCES[source], "kind": kind, "kind_label": KINDS[kind],
                "group": "order" if kind in ORDER_KINDS else "service", "rail": rail, "rail_label": RAILS.get(rail, rail),
                "submitted_on": submitted_on.isoformat(), "state": state, "state_label": STATES[state], "household_id": hid,
                "household": homes.get(hid), "account": owner.get("account"), "order": chips.get(order_id) if order_id else None,
                "answered_on": answered_on.isoformat() if answered_on else None, "answer_from": answer_from,
                "days_to_answer": (answered_on - submitted_on).days if answered_on else None,
                "waiting_days": (today - submitted_on).days if state == "waiting" else None,
                "cause": answer.cause if answer is not None else None, "cause_label": CAUSES.get(answer.cause) if answer is not None else None,
                "reason": answer.note if answer is not None and state == "rejected" else None,
                "answer_document": more.pop("answer_document", answer.document if answer is not None else None),
                "touches": list(touches), "resubmits": resubmits, "resubmitted_as": None, "straight_through": straight, **more}

    for row, steps in live:
        own, rec = answer_of(steps), recs.get(row.order_id) if row.order_id else None
        # The fund order's record answers the submission it is about, where a person has recorded no answer of their own.
        from_record = own is None and rec is not None and row.submitted_on <= rec.nav_date_reported
        state = own.kind if own is not None else "confirmed" if from_record else "waiting"
        extra = {"answer_document": rec.source_document} if from_record else {}
        items.append(item(
            reference=row.reference, source="register", kind=row.kind, rail=row.rail, submitted_on=row.submitted_on, state=state,
            household_id=row.household_id, account_id=row.account_id, order_id=row.order_id,
            answered_on=own.on_day if own is not None else rec.nav_date_reported if from_record else None,
            answer_from="register" if own is not None else "fund_order_record" if from_record else None, answer=own,
            touches=[{"number": s.number, "touch": s.touch, "label": TOUCHES.get(s.touch, s.touch), "note": s.note,
                      "on": s.on_day.isoformat(), "by": s.recorded_by} for s in standing(steps) if s.kind == "touch"],
            resubmits=refs.get(row.resubmits_id), id=str(row.id), rail_reference=row.rail_reference, folio_or_demat=row.folio_or_demat,
            document=row.document, recorded_by=row.recorded_by,
            steps=[{"number": s.number, "kind": s.kind, "on": s.on_day.isoformat(), "cause": s.cause, "touch": s.touch, "note": s.note,
                    "document": s.document, "withdraws": s.target_number, "withdrawn": s.number in {x.target_number for x in steps if x.kind == "withdraw"},
                    "by": s.recorded_by} for s in sorted(steps, key=lambda s: s.number)], **extra))

    by_order: dict[str, list[dict]] = {}
    for i in items:
        if i["order"]:
            by_order.setdefault(i["order"]["order_id"], []).append(i)
    for oid, rec in recs.items():
        order = chips.get(oid)
        mine = by_order.get(str(oid), [])
        if order is None or any(i["state"] != "rejected" for i in mine):
            continue
        earlier = [i for i in mine if i["submitted_on"] <= rec.order_on.isoformat()]
        again = max(earlier, key=lambda i: (i["submitted_on"], i["reference"]))["reference"] if earlier else None
        account_id = (await session.get(Order, oid)).account_id
        items.append(item(
            reference=None, source="fund_order_record", kind="purchase" if order["side"] == "buy" else "redemption", rail=rec.rail,
            submitted_on=rec.order_on, state="confirmed", household_id=None, account_id=account_id, order_id=oid,
            answered_on=rec.nav_date_reported, answer_from="fund_order_record", resubmits=again, id=None, rail_reference=None,
            folio_or_demat=rec.folio, document=rec.source_document, answer_document=rec.source_document, recorded_by=rec.recorded_by, steps=[]))

    by_ref = {i["reference"]: i for i in items if i["reference"]}
    for i in items:
        if i["resubmits"] in by_ref:
            by_ref[i["resubmits"]]["resubmitted_as"] = i["reference"] or "fund order record"
    return items


# -- Figures ---------------------------------------------------------------------------------------------------

def pareto(items: list[dict]) -> list[dict]:
    """The rejects by cause, the largest first, each with its share and the running share."""
    counts: dict[str, int] = {}
    for i in items:
        if i["state"] == "rejected":
            counts[i["cause"]] = counts.get(i["cause"], 0) + 1
    total, running, out = sum(counts.values()), 0, []
    for cause, n in sorted(counts.items(), key=lambda kv: (-kv[1], CAUSES.get(kv[0], kv[0]))):
        running += n
        out.append({"cause": cause, "label": CAUSES.get(cause, cause), "count": n, "share_pct": round(100 * n / total, 1),
                    "cumulative_pct": round(100 * running / total, 1)})
    return out


def figures(items: list[dict]) -> dict:
    """Counts and the two rates. With nothing submitted, or nothing answered, a rate is not assessed."""
    n = len(items)
    got = {k: sum(1 for i in items if i["state"] == k) for k in STATES}
    answered = got["confirmed"] + got["rejected"]
    straight = sum(1 for i in items if i["straight_through"])
    return {"state": "assessed" if n else "not_assessed", "submitted": n, **got, "answered": answered,
            "rejects_per_hundred": round(100 * got["rejected"] / n, 1) if n else None,
            "straight_through": straight, "stp_pct": round(100 * straight / answered, 1) if answered else None,
            "touched": sum(1 for i in items if i["touches"] or i["resubmits"]),
            "touches": sum(len(i["touches"]) for i in items), "sent_again": sum(1 for i in items if i["resubmits"]),
            "from_fund_records": sum(1 for i in items if i["source"] == "fund_order_record")}


def _months(today: date, count: int) -> list[str]:
    year, month, out = today.year, today.month, []
    for _ in range(count):
        out.append(f"{year:04d}-{month:02d}")
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    return out


def month_said(month: str) -> str:
    return f"{date(int(month[:4]), int(month[5:7]), 1):%b %Y}"


async def _unrecorded(session: AsyncSession, firm: Firm, covered: set[str], months: set[str], household_id: str | None) -> dict:
    """Orders on the blotter that were sent and have nothing recorded about them: outside both rates, and said to be."""
    owners = await account_owners(session, firm.id)
    symbols = dict((await session.execute(select(Instrument.id, Instrument.symbol).where(Instrument.firm_id == firm.id))).all())
    out = []
    for o in (await session.execute(select(Order).where(Order.firm_id == firm.id).order_by(Order.created_at.desc()))).scalars().all():
        day = firm_time.today(firm, o.created_at)
        owner = owners.get(o.account_id) or {}
        if (str(o.status) in NEVER_SENT or str(o.id) in covered or day.isoformat()[:7] not in months
                or (household_id and owner.get("household_id") != household_id)):
            continue
        out.append({"order_id": str(o.id), "side": str(o.side), "symbol": symbols.get(o.instrument_id, "?"), "trade_date": day.isoformat(),
                    "status": str(o.status), "household": owner.get("household"), "account": owner.get("account")})
    return {"count": len(out), "orders": out[:UNRECORDED_SHOWN]}


async def overview(session: AsyncSession, firm: Firm, role, *, months=None, month: str | None = None, household_id=None,
                   reference: str | None = None) -> dict:
    today = firm_time.today(firm)
    if not applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "items": [], "months": []}
    if month not in (None, ""):
        month = str(month).strip()
        if not re.match(r"^\d{4}-(0[1-9]|1[0-2])$", month) or month > today.isoformat()[:7]:
            raise TxnRegisterError("Give the month as YYYY-MM, no later than this one.")
        wanted = [month]
    else:
        try:
            count = int(months) if months not in (None, "") else DEFAULT_MONTHS
        except (TypeError, ValueError):
            raise TxnRegisterError("Give the window as a number of months.")
        wanted = _months(today, max(1, min(count, MAX_MONTHS)))
    home = None
    if household_id not in (None, ""):
        try:
            row = await session.get(Household, uuid.UUID(str(household_id)))
        except ValueError:
            raise TxnRegisterError("Give the household id as a tool returned it.")
        if row is None or row.firm_id != firm.id:
            raise TxnRegisterError("That household is not this firm's.")
        home = row
    every = await entries(session, firm, role=role)
    scoped = [i for i in every if home is None or i["household_id"] == str(home.id)]
    window = set(wanted)
    inside = [i for i in scoped if i["submitted_on"][:7] in window]
    still_open = lambda i: i["state"] == "waiting" or (i["state"] == "rejected" and not i["resubmitted_as"])  # noqa: E731
    # A submission still waiting, or rejected and not sent again, does not age off the list.
    older = [i for i in scoped if i["submitted_on"][:7] < min(window) and still_open(i)]
    one = None
    if reference:
        text = str(reference).strip().upper()
        one = next((i for i in every if i["reference"] == text), None)
        if one is None:
            raise TxnRegisterError("That submission is not on the register here. read_transaction_register lists them by reference.")
    listed = [one] if one else sorted(inside + older, key=lambda i: (i["submitted_on"], i["reference"] or ""), reverse=True)
    rank = lambda i: 0 if i["state"] == "rejected" and not i["resubmitted_as"] else 1 if i["state"] == "waiting" else 2  # noqa: E731
    items = [{**i, "in_window": i["submitted_on"][:7] in window, **({} if one else {"steps": []})} for i in sorted(listed, key=rank)]
    touches = {k: sum(1 for i in inside for t in i["touches"] if t["touch"] == k) for k in TOUCHES}
    by_month = []
    for m in wanted:
        mine = [i for i in inside if i["submitted_on"][:7] == m]
        by_month.append({"month": m, "label": month_said(m), **figures(mine), "causes": pareto(mine)})
    beside = None
    from app.core.tools import TOOLS      # who may read the SIP failure queue is that tool's to say

    if role is not None and UserRole(role) in TOOLS["read_sip_failures"].roles_required:
        lost = [f for f in await sip_failures.find(session, firm, household_id=home.id if home else None) if f["failed_on"][:7] in window]
        beside = {"sip_failures": {"total": len(lost), "open": sum(1 for f in lost if f["state"] == "open")}}
    covered = {i["order"]["order_id"] for i in every if i["order"]}
    return {"applies": True, "as_of": today.isoformat(), "scope": "household" if home else "firm",
            "household_id": str(home.id) if home else None, "household": home.name if home else None,
            "from_month": min(window), "to_month": max(window), "one": one is not None,
            "totals": figures(inside), "causes": pareto(inside), "months": by_month,
            "by_kind": [{"kind": k, "label": label, **figures([i for i in inside if i["kind"] == k])}
                        for k, label in KINDS.items() if any(i["kind"] == k for i in inside)],
            "touch_classes": [{"touch": k, "label": TOUCHES[k], "count": n} for k, n in sorted(touches.items(), key=lambda kv: -kv[1]) if n],
            "items": items, "open_rejects": sum(1 for i in scoped if i["state"] == "rejected" and not i["resubmitted_as"]),
            "waiting": sum(1 for i in scoped if i["state"] == "waiting"),
            "settlement_breaks": sum(1 for i in inside if i["order"] and i["order"]["settlement"] == "break"),
            "nav_differs": sum(1 for i in inside if i["order"] and i["order"]["nav_state"] == "differs"),
            "not_recorded": await _unrecorded(session, firm, covered, window, str(home.id) if home else None),
            "beside": beside, "kinds": KINDS, "rails": RAILS, "cause_codes": CAUSES, "touch_codes": TOUCHES,
            "empty": None if scoped else EMPTY, "note": NOTE}


async def staff_view(session: AsyncSession, firm: Firm, role, **terms) -> dict:
    """The register for a role that may read it."""
    if UserRole(role) not in READERS:
        raise TxnRegisterError("The transaction register is read by the firm's staff who handle transactions.")
    return {**await overview(session, firm, role, **terms), "can_record": UserRole(role) in RECORDERS}


def said(result: dict) -> str:
    """The register in a few sentences for the tool's message. Every figure is the result's."""
    if not result["applies"]:
        return "The transaction register is kept for an Indian firm."
    if result["empty"]:
        return result["empty"]
    t = result["totals"]
    window = (month_said(result["from_month"]) if result["from_month"] == result["to_month"]
              else f"{month_said(result['from_month'])} to {month_said(result['to_month'])}")
    if not t["submitted"]:
        told = f"{window}: nothing submitted is on the register, so both rates are not assessed. "
    else:
        told = (f"{window}: {t['submitted']} submitted, {t['confirmed']} confirmed, {t['rejected']} rejected, {t['waiting']} waiting. "
                f"{t['rejects_per_hundred']:g} rejects per hundred submitted. ")
        told += (f"Straight-through {t['stp_pct']:g}% ({t['straight_through']} of {t['answered']} answered). " if t["stp_pct"] is not None
                 else "Straight-through rate not assessed: nothing is answered. ")
    if result["causes"]:
        told += "Causes: " + ", ".join(f"{c['label'].lower()} {c['count']}" for c in result["causes"]) + ". "
    if result["open_rejects"]:
        told += f"{result['open_rejects']} rejected and not sent again. "
    if t["from_fund_records"]:
        told += f"{t['from_fund_records']} read from fund order records, with no manual touch recorded on them. "
    if result["not_recorded"]["count"]:
        told += f"{result['not_recorded']['count']} order(s) on the blotter in the window have nothing recorded and are in neither rate."
    return told.strip()


# -- Recording a step ------------------------------------------------------------------------------------------

async def _find(session: AsyncSession, ref, *, firm_id: uuid.UUID, lock: bool = False) -> tuple[TxnSubmission, list[TxnStep]]:
    text = str(ref or "").strip()
    if not text:
        raise TxnRegisterError("Give the submission's reference (TXN-YYYY-NNNN), from read_transaction_register.")
    try:
        match = TxnSubmission.id == uuid.UUID(text)
    except ValueError:
        match = TxnSubmission.reference == text.upper()
    stmt = select(TxnSubmission).where(TxnSubmission.firm_id == firm_id, match)
    if lock:     # exactly once: the submission is locked and its steps read again under the lock
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise TxnRegisterError("That submission is not on the register here. read_transaction_register lists them by reference.")
    steps = (await session.execute(select(TxnStep).where(TxnStep.submission_id == row.id).order_by(TxnStep.number))).scalars().all()
    return row, list(steps)


async def _order(session: AsyncSession, firm: Firm, reference, *, lock: bool) -> Order:
    try:
        order = await error_register.find_order(session, firm, reference)
    except error_register.ErrorRegisterError as exc:
        raise TxnRegisterError(str(exc))
    if lock:
        await session.execute(select(Order.id).where(Order.id == order.id).with_for_update())
    return order


async def _next_reference(session: AsyncSession, firm: Firm, today: date) -> str:
    n = (await session.execute(select(func.count()).select_from(TxnSubmission).where(TxnSubmission.firm_id == firm.id))).scalar_one() + 1
    while True:
        ref = f"TXN-{today.year}-{n:04d}"
        if not (await session.execute(select(TxnSubmission.id).where(TxnSubmission.firm_id == firm.id, TxnSubmission.reference == ref))).first():
            return ref
        n += 1


async def _new_submission(session: AsyncSession, firm: Firm, *, kind=None, rail=None, order_reference=None, household_id=None,
                          folio_or_demat=None, rail_reference=None, resubmits=None, day=None, document=None, lock: bool = False) -> dict:
    """Everything a new submission would be refused for, and the row it would be."""
    today = firm_time.today(firm)
    order = inst = rec = None
    if order_reference:
        order = await _order(session, firm, order_reference, lock=lock)
        if str(order.status) in NOT_PLACED:
            raise TxnRegisterError("That order has not been placed, so nothing was submitted for it.")
        inst = await session.get(Instrument, order.instrument_id)
        rec = (await _fund_records(session, firm)).get(order.id)
    code = (kind or "").strip().lower()
    if not code and order is not None:      # read from the order; a switch is for the person to say
        code = "equity_order" if not mf_orders.is_fund(inst) else "purchase" if str(order.side) == "buy" else "redemption"
    if code not in KINDS:
        raise TxnRegisterError(f"The kind is one of {', '.join(KINDS)}.")
    if order is not None:
        if code in SERVICE_KINDS:
            raise TxnRegisterError(f"{KINDS[code]} is a service request and carries no order.")
        fund = mf_orders.is_fund(inst)
        if (code in FUND_KINDS) != fund:
            raise TxnRegisterError(f"{inst.symbol if inst else 'That instrument'} is {'a mutual fund' if fund else 'not a mutual fund'} on file, "
                                   f"so this is not a {KINDS[code].lower()}.")
        if (code, str(order.side)) in (("purchase", "sell"), ("redemption", "buy")):
            raise TxnRegisterError(f"That order is a {order.side}, so it is not a {KINDS[code].lower()}.")
    sent = _day(day if day not in (None, "") else rec.order_on if rec is not None else None, "day it was submitted", today)
    # What the fund order's own record says of that day is read from it, not typed again.
    same = rec if rec is not None and rec.order_on == sent else None
    by_rail = (rail or "").strip().lower() or (same.rail if same is not None else "")
    if by_rail not in RAILS:
        raise TxnRegisterError(f"The rail is one of {', '.join(RAILS)}.")
    if same is not None and by_rail != same.rail:
        raise TxnRegisterError(f"The fund order record says it went by {RAILS.get(same.rail, same.rail)} that day. Leave the rail out, or correct "
                               "that record with record_mf_order.")
    if (code == "equity_order" and by_rail not in ("broker", "other")) or (by_rail == "broker" and code != "equity_order"):
        raise TxnRegisterError("A share order goes by the broker, and the broker takes only share orders.")
    paper = _text(document if document not in (None, "") else same.source_document if same is not None else None, "document", 300)
    if not paper or len(paper) < 5:
        raise TxnRegisterError("Say where the document that shows the submission is filed.")
    folio = _text(folio_or_demat if folio_or_demat not in (None, "") else same.folio if same is not None else None, "folio or demat account", 40)
    number = _text(rail_reference, "rail's reference", 60)
    live = [(r, s) for r, s in await _rows(session, firm.id) if not is_withdrawn(s)]
    parent = None
    if resubmits:
        parent, theirs = await _find(session, resubmits, firm_id=firm.id)
        answer = answer_of(theirs)
        if is_withdrawn(theirs) or answer is None or answer.kind != "rejected":
            raise TxnRegisterError(f"{parent.reference} does not read rejected, so this does not send it again.")
        if parent.kind != code:
            raise TxnRegisterError(f"{parent.reference} is a {KINDS[parent.kind].lower()}: sending it again is the same kind.")
    elif order is not None:      # the same order sent again after a rejection
        refused = [(r, s) for r, s in live if r.order_id == order.id and answer_of(s) is not None and answer_of(s).kind == "rejected"
                   and answer_of(s).on_day <= sent and not any(c.resubmits_id == r.id for c, _ in live)]
        if refused:
            parent = max(refused, key=lambda p: (p[0].submitted_on, p[0].reference))[0]
    if parent is not None:
        sent_again = next((c for c, _ in live if c.resubmits_id == parent.id), None)
        if sent_again is not None:
            raise TxnRegisterError(f"{parent.reference} was already sent again as {sent_again.reference}.")
        answered = answer_of(next(s for r, s in live if r.id == parent.id)).on_day
        if sent < answered:
            raise TxnRegisterError(f"{parent.reference} was rejected on {answered.isoformat()}: it cannot have been sent again before that.")
    home = account_id = None
    owner = {}
    if order is not None:
        account_id = order.account_id
        owner = (await account_owners(session, firm.id)).get(order.account_id) or {}
    wanted = household_id or owner.get("household_id") or (parent.household_id if parent is not None else None)
    if wanted:
        try:
            home = await session.get(Household, uuid.UUID(str(wanted)))
        except ValueError:
            raise TxnRegisterError("Give the household id as a tool returned it.")
        if home is None or home.firm_id != firm.id:
            raise TxnRegisterError("That household is not this firm's.")
    if owner.get("household_id") and str(home.id) != owner["household_id"]:
        raise TxnRegisterError("That order is on another household's account.")
    if home is None and order is None:
        raise TxnRegisterError("Say whose it is: the household, or the order on the blotter.")
    if parent is not None and parent.household_id and home is not None and parent.household_id != home.id:
        raise TxnRegisterError(f"{parent.reference} is another household's.")
    if lock and order is None and home is not None:     # two confirmations of one document wait on the household, then read the register
        await session.execute(select(Household.id).where(Household.id == home.id).with_for_update())
        live = [(r, s) for r, s in await _rows(session, firm.id) if not is_withdrawn(s)]
    if order is not None:
        recs = await _fund_records(session, firm)
        for r, s in live:
            if r.order_id == order.id and (answer_of(s) is None or answer_of(s).kind != "rejected"):
                reads = "confirmed" if answer_of(s) is not None or order.id in recs else "waiting"
                raise TxnRegisterError(f"{r.reference} is already on the register for that order and reads {reads}.")
    for r, _ in live:
        if number and r.rail == by_rail and (r.rail_reference or "").casefold() == number.casefold():
            raise TxnRegisterError(f"{r.reference} already carries that reference from {RAILS[by_rail]}.")
        if (home is not None and r.household_id == home.id and (r.kind, r.rail, r.submitted_on) == (code, by_rail, sent)
                and (r.folio_or_demat or "").casefold() == (folio or "").casefold() and r.document.casefold() == paper.casefold()
                and r.order_id == (order.id if order else None)):
            raise TxnRegisterError(f"That document is already on the register for this {KINDS[code].lower()}, as {r.reference}.")
    row = TxnSubmission(id=uuid.uuid4(), firm_id=firm.id, reference=await _next_reference(session, firm, today), kind=code, rail=by_rail,
                        rail_reference=number, folio_or_demat=folio, order_id=order.id if order else None, account_id=account_id,
                        household_id=home.id if home else None, submitted_on=sent, document=paper,
                        resubmits_id=parent.id if parent else None, recorded_by="")
    return {"submission": row, "household": home, "order": order, "instrument": inst, "resubmits": parent, "fund_record": same}


async def prepare_step(session: AsyncSession, firm: Firm, role, *, step: str | None = None, submission: str | None = None,
                       kind: str | None = None, rail: str | None = None, order_reference: str | None = None, household_id=None,
                       folio_or_demat: str | None = None, rail_reference: str | None = None, resubmits: str | None = None, day=None,
                       cause: str | None = None, touch: str | None = None, note: str | None = None, document: str | None = None,
                       step_number=None, lock: bool = False) -> dict:
    """Everything recording a step would refuse, refused without writing."""
    if not applies(firm):
        raise TxnRegisterError("The transaction register is kept for an Indian firm.")
    if UserRole(role) not in RECORDERS:
        raise TxnRegisterError("Operations, an adviser or a paraplanner records what was submitted and what answered it, from the documents.")
    what = (step or "").strip().lower()
    if what not in STEPS:
        raise TxnRegisterError(f"The step is one of {', '.join(STEPS)}.")
    today = firm_time.today(firm)
    if what == "submitted":
        if submission:
            raise TxnRegisterError("A new submission gets its own reference. To send a rejected one again, give it as resubmits.")
        new = await _new_submission(session, firm, kind=kind, rail=rail, order_reference=order_reference, household_id=household_id,
                                    folio_or_demat=folio_or_demat, rail_reference=rail_reference, resubmits=resubmits, day=day,
                                    document=document, lock=lock)
        return {**new, "step": what, "new": True, "values": None, "target": None, "number": 0}

    new = None
    if submission:
        row, steps = await _find(session, submission, firm_id=firm.id, lock=lock)
    elif order_reference:
        order = await _order(session, firm, order_reference, lock=lock)
        live = [(r, s) for r, s in await _rows(session, firm.id) if r.order_id == order.id and not is_withdrawn(s)]
        current = [(r, s) for r, s in live if answer_of(s) is None or answer_of(s).kind != "rejected"]
        if current:
            row, steps = await _find(session, current[-1][0].reference, firm_id=firm.id, lock=lock)
        elif what == "touch" and order.id in await _fund_records(session, firm):
            # A touch on an order the register reads from its fund record puts it on the register, from that record.
            new = await _new_submission(session, firm, order_reference=str(order.id), lock=lock)
            row, steps = new["submission"], []
        else:
            raise TxnRegisterError("Nothing is waiting on the register for that order. Record the submission first, or give the reference.")
    else:
        raise TxnRegisterError("Give the submission's reference (TXN-YYYY-NNNN), or the order.")
    if is_withdrawn(steps):
        raise TxnRegisterError(f"{row.reference} was withdrawn.")
    live_steps, answer = standing(steps), answer_of(steps)
    others = [(r, s) for r, s in await _rows(session, firm.id) if r.id != row.id and not is_withdrawn(s)]
    child = next((r for r, _ in others if r.resubmits_id == row.id), None)
    values: dict = {"kind": what}
    target = None
    words = _text(note, "note", 500)
    paper = _text(document, "document", 300)
    if what in ANSWERS:
        if answer is not None:
            raise TxnRegisterError(f"{row.reference} already reads {answer.kind} (step {answer.number}). Withdraw that step first if it is wrong.")
        on = _day(day, "day of the answer", today)
        if on < row.submitted_on:
            raise TxnRegisterError(f"It was submitted on {row.submitted_on.isoformat()}, so it cannot have been answered before that.")
        if not paper or len(paper) < 5:
            raise TxnRegisterError("Say where the rail's or the registrar's answer is filed.")
        code = (cause or "").strip().lower() or None
        if what == "rejected":
            if code not in CAUSES:
                raise TxnRegisterError(f"Give the cause, as the answer shows it: one of {', '.join(CAUSES)}.")
            if code == "other" and (not words or len(words) < 3):
                raise TxnRegisterError("For another cause, give the rail's or the registrar's words.")
        elif code:
            raise TxnRegisterError("A confirmation has no cause.")
        values.update(on_day=on, cause=code, note=words, document=paper)
    elif what == "touch":
        code = (touch or "").strip().lower()
        if code not in TOUCHES:
            raise TxnRegisterError(f"Classify the manual touch: one of {', '.join(TOUCHES)}.")
        if code == "other" and (not words or len(words) < 5):
            raise TxnRegisterError("For another touch, say what was done.")
        on = _day(day, "day of the touch", today) if day not in (None, "") else today
        if on < row.submitted_on:
            raise TxnRegisterError(f"It was submitted on {row.submitted_on.isoformat()}, so nothing was done to it before that.")
        if any(s.kind == "touch" and (s.touch, s.on_day, (s.note or "").casefold()) == (code, on, (words or "").casefold()) for s in live_steps):
            raise TxnRegisterError(f"That touch is already on {row.reference}.")
        values.update(on_day=on, touch=code, note=words, document=paper)
    else:
        try:
            number = int(step_number)
        except (TypeError, ValueError):
            raise TxnRegisterError("Give the number of the step being withdrawn, or 0 for the submission itself.")
        if number:
            target = next((s for s in live_steps if s.number == number), None)
            if target is None:
                raise TxnRegisterError(f"There is no standing step {number} on {row.reference}.")
        if child is not None and (not number or target.kind == "rejected"):
            raise TxnRegisterError(f"{child.reference} sends {row.reference} again. Withdraw that submission first.")
        if (target is not None and target.kind == "rejected" and row.order_id
                and any(r.order_id == row.order_id and (answer_of(s) is None or answer_of(s).kind != "rejected") for r, s in others)):
            raise TxnRegisterError("Another submission for that order is waiting or confirmed. Withdraw it first.")
        if not words or len(words) < 5:
            raise TxnRegisterError("Say why it is withdrawn.")
        values.update(on_day=today, note=words, target_number=number)
    home = await session.get(Household, row.household_id) if row.household_id else None
    order = await session.get(Order, row.order_id) if row.order_id else None
    confirmed = (await _fund_records(session, firm)).get(row.order_id) if what == "rejected" and row.order_id else None
    return {"fund_record_confirms": confirmed if confirmed is not None and confirmed.order_on >= row.submitted_on else None,
            "submission": row, "household": home, "order": order, "instrument": new["instrument"] if new else None,
            "resubmits": new["resubmits"] if new else None, "step": what, "new": new is not None, "values": values, "target": target,
            "number": max((s.number for s in steps), default=0) + 1}


async def record_step(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_step(session, firm, role, lock=True, **terms)
    row = p["submission"]
    if p["new"]:
        row.recorded_by, row.created_at = by[:200], utcnow()
        session.add(row)
        await session.flush()
    if p["values"] is not None:
        session.add(TxnStep(firm_id=firm.id, submission_id=row.id, number=p["number"], recorded_by=by[:200], created_at=utcnow(), **p["values"]))
        await session.flush()
    v = p["values"] or {}
    await ledger.append_entry(session, firm_id=firm.id, event_type="transaction_step_recorded", actor=by, content={
        "submission_id": str(row.id), "reference": row.reference, "step": p["step"], "number": p["number"], "new_submission": p["new"],
        "kind": row.kind, "rail": row.rail, "order_id": str(row.order_id) if row.order_id else None, "submitted_on": row.submitted_on.isoformat(),
        "resubmits": p["resubmits"].reference if p["resubmits"] is not None else None,
        "day": v["on_day"].isoformat() if v else None, "cause": v.get("cause"), "touch": v.get("touch"), "note": v.get("note"),
        "document": v.get("document") or (row.document if p["new"] else None), "withdraws": v.get("target_number")})
    gone = p["step"] == "withdraw" and v.get("target_number") == 0
    said_ = f"{row.reference}: " + ("submission withdrawn" if gone else "submitted" if p["step"] == "submitted"
                                    else "step withdrawn" if p["step"] == "withdraw" else {"touch": "manual touch"}.get(p["step"], p["step"]))
    return {"recorded": said_, **await staff_view(session, firm, role, reference=None if gone else row.reference)}
