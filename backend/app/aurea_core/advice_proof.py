"""The proof of one piece of advice: what the record holds about one agent proposal, in the order it happened.

Reads, writes nothing, works nothing out. Every part is another module's own record, read as it stands:

    advice      the proposal, the agent, the tier it ran at, what it cited (the recommendation)
    licence     the track the proposal was put under and what that track asks, as stamped on it when it was raised
    paperwork   the pre-advice gate for the client's household **as of today**, not as of the approval (it keeps no earlier state)
    decision    who decided, when, what they said and whether they changed the orders
    consent     the client's answer: how, on what evidence, who recorded it, and whether it covers the orders as they now stand
    orders      what was placed, at which venue, in what state. A paper venue says so; it reached no market
    ledger      the entries written about this proposal, each rechecked against its own hash and its link to the one before,
                and the firm's whole chain checked as the Provenance page does

`gaps` lists what the record does not show or shows as short of what the licence asks. It is a list of facts: nothing here
says the advice was suitable, that the firm complied, or that a person did what the record says. An entry a person typed from
a document proves what was typed. The ledger's chain is held in the firm's own database; it shows a later edit to an entry,
and it is not anchored anywhere outside it.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import consent as consent_mod
from app.aurea_core import firm_time, licences, pre_advice
from app.models.consent import ConsentRequestEvent, TradeConsent
from app.models.governance import LedgerEntry, Recommendation
from app.models.graph import Mandate
from app.models.identity import User
from app.models.portfolio import Instrument
from app.models.trading import Order
from app.provenance import ledger

NOT_A_FINDING = ("This is what is on file about this proposal. It does not say the advice was suitable, that the firm complied, "
                 "or that anything a person recorded happened as recorded.")
CHAIN_NOTE = "The chain is kept in the firm's own database and is not anchored outside it."


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def _final_orders(rec: Recommendation) -> list[dict]:
    return list((rec.modified_payload or rec.payload or {}).get("order_set") or [])


async def _person(session: AsyncSession, user_id) -> str | None:
    if not user_id:
        return None
    user = await session.get(User, user_id)
    return (user.email if user else None) or str(user_id)


async def _ledger_part(session: AsyncSession, firm, rec: Recommendation) -> dict:
    rows = (await session.execute(
        select(LedgerEntry).where(LedgerEntry.firm_id == firm.id, LedgerEntry.recommendation_id == rec.id)
        .order_by(LedgerEntry.seq.asc(), LedgerEntry.created_at.asc()))).scalars().all()
    entries = []
    for e in rows:
        hashes = ledger.compute_hash(e.prev_hash, e.seq, e.event_type, e.content) == e.entry_hash
        if e.seq == 1:
            links = e.prev_hash == ledger.GENESIS
        else:
            before = (await session.execute(select(LedgerEntry.entry_hash).where(
                LedgerEntry.firm_id == firm.id, LedgerEntry.seq == e.seq - 1))).scalars().all()
            links = e.prev_hash in set(before)
        entries.append({"seq": e.seq, "event": e.event_type, "actor": e.actor, "at": _iso(e.created_at),
                        "hash": e.entry_hash[:16], "hashes_to_its_content": hashes, "links_to_the_one_before": links})
    chain = await ledger.verify_chain(session, firm.id)
    return {"entries": entries, "chain": chain, "chain_line": ledger.integrity_line(chain), "note": CHAIN_NOTE}


async def _consent_part(session: AsyncSession, firm, rec: Recommendation, licence: dict | None) -> dict | None:
    row = (await session.execute(select(TradeConsent).where(TradeConsent.recommendation_id == rec.id))).scalar_one_or_none()
    if row is None:
        return None
    events = (await session.execute(select(ConsentRequestEvent).where(ConsentRequestEvent.consent_id == row.id)
                                    .order_by(ConsentRequestEvent.happened_on.asc()))).scalars().all()
    covers = consent_mod.digest(_final_orders(rec)) == row.order_digest
    return {"status": row.status, "licence": row.licence, "channel": row.channel, "evidence_ref": row.evidence_ref,
            "simulated": bool(row.simulated), "requested_by": row.requested_by, "recorded_by": row.recorded_by,
            "recorded_at": _iso(row.recorded_at), "covers_the_orders_as_they_stand": covers,
            "orders_covered": len(row.orders or []), "expires_on": _iso(row.expires_on),
            "events": [{"kind": v.kind, "on": v.happened_on.isoformat(), "by": v.by_name} for v in events]}


async def _orders_part(session: AsyncSession, firm, rec: Recommendation) -> dict:
    rows = (await session.execute(
        select(Order, Instrument.symbol).join(Instrument, Instrument.id == Order.instrument_id)
        .where(Order.firm_id == firm.id, Order.recommendation_id == rec.id).order_by(Order.created_at.asc()))).all()
    lines = [{"symbol": sym, "side": str(o.side), "quantity": float(o.quantity), "status": str(o.status),
              "venue": o.venue, "filled_quantity": float(o.filled_quantity or 0)} for o, sym in rows]
    return {"count": len(lines), "lines": lines, "venues": sorted({line["venue"] for line in lines if line["venue"]})}


async def _paperwork(session: AsyncSession, firm, rec: Recommendation) -> dict:
    """The gate as it reads today. None of this is the state at the approval."""
    today = firm_time.today(firm).isoformat()
    if rec.subject_type != "mandate" or not rec.subject_id:
        return {"as_of": today, "applies": False, "reason": "The proposal's subject is not a mandate."}
    mandate = await session.get(Mandate, rec.subject_id)
    if mandate is None or mandate.firm_id != firm.id:
        return {"as_of": today, "applies": False, "reason": "The mandate is not on file."}
    household_id = await pre_advice.household_of_mandate(session, mandate)
    if household_id is None:
        return {"as_of": today, "applies": False, "reason": "The mandate is tied to no household."}
    s = await pre_advice.status(session, firm, household_id)
    return {"as_of": today, "applies": s["applies"], "met": s["met"], "household": s["household"],
            "missing": s["missing"], "checks": [{"label": c["label"], "state": c["state"], "source": c["source"]}
                                                for c in s["checks"]]}


def _gaps(rec: Recommendation, licence: dict | None, paperwork: dict, consent: dict | None, orders: dict, led: dict) -> list[str]:
    gaps: list[str] = []
    needs = bool(licence and licence.get("per_trade_consent"))
    placed = any(line["status"] not in ("draft", "rejected", "cancelled") for line in orders["lines"])
    if not any(e["event"] == "recommendation" for e in led["entries"]):
        gaps.append("No 'recommendation' entry about this proposal is on the ledger.")
    if rec.status in ("approved", "modified", "executed", "dismissed") and not any(e["event"] == "decision" for e in led["entries"]):
        gaps.append("The proposal has been decided, and no 'decision' entry about it is on the ledger.")
    for e in led["entries"]:
        if not e["hashes_to_its_content"] or not e["links_to_the_one_before"]:
            gaps.append(f"Ledger entry {e['seq']} ({e['event']}) no longer matches its hash or links to nothing before it.")
    if not led["chain"]["valid"]:
        gaps.append(f"The firm's ledger chain breaks at entry {led['chain']['broken_at_seq']}.")
    if needs and consent is None and rec.status in ("approved", "modified", "executed"):
        gaps.append("The licence asks for the client's consent to each trade, and no consent request is on file for this proposal."
                    + (" Orders are on file for it." if placed else ""))
    if consent:
        if consent["status"] == "awaiting":
            gaps.append("The client's consent is awaited; nothing has been placed on it.")
        elif consent["status"] == "expired":
            # Said here because the model otherwise offers to send the request again, which nothing can do.
            gaps.append("The consent request expired unanswered. It cannot be sent again: a fresh run of the agent raises a new "
                        "proposal, whose consent is asked afresh.")
        elif consent["status"] == "declined":
            gaps.append("The client declined.")
        if consent["status"] == "given" and consent["simulated"]:
            gaps.append("The consent is simulated, for a demonstration firm; it is not a client's answer.")
        if consent["status"] == "given" and not consent["evidence_ref"] and not consent["simulated"]:
            gaps.append("The consent is recorded with no evidence reference.")
        if consent["status"] == "given" and not consent["covers_the_orders_as_they_stand"]:
            gaps.append("The consent covers different orders from the ones the proposal now holds.")
    if paperwork.get("applies") and not paperwork.get("met"):
        gaps.append("The pre-advice paperwork reads short today: " + "; ".join(paperwork["missing"]) + ".")
    if placed and consent and consent["status"] != "given" and needs:
        gaps.append("Orders are past draft and the consent on file is not a yes.")
    # Orders written before the ledger carried an 'execution' entry have none; that is said, not hidden.
    if placed and not any(e["event"] == "execution" for e in led["entries"]):
        gaps.append("Orders are on file for this proposal, and no 'execution' entry about them is on the ledger "
                    "(none was written before 24 December 2026).")
    if rec.status in ("approved", "modified", "executed") and not rec.decided_by:
        gaps.append("The proposal reads as approved with no person recorded as having decided it.")
    return gaps


async def for_recommendation(session: AsyncSession, firm, recommendation_id) -> dict | None:
    """The proof for one proposal of the firm's, or None where it is not there or is another firm's."""
    try:
        rid = uuid.UUID(str(recommendation_id))
    except (TypeError, ValueError):
        return None
    rec = await session.get(Recommendation, rid)
    if rec is None or rec.firm_id != firm.id:
        return None
    payload = rec.payload or {}
    licence = payload.get("licence")
    led = await _ledger_part(session, firm, rec)
    cons = await _consent_part(session, firm, rec, licence)
    orders = await _orders_part(session, firm, rec)
    paper = await _paperwork(session, firm, rec)
    final = _final_orders(rec)
    out = {
        "recommendation_id": str(rec.id),
        "advice": {"title": rec.title, "agent": str(rec.agent_key), "tier": str(rec.tier), "status": str(rec.status),
                   "subject": rec.subject_label, "proposed_at": _iso(rec.created_at),
                   "sources_named": sorted((rec.evidence or {}).keys()), "citations": len(rec.citations or []),
                   "orders_proposed": len(final)},
        # The model calls of the run that raised it (B-602): models and fingerprints. None: raised before calls were recorded.
        "model_calls": rec.model_stamp,
        "licence": licence,
        "paperwork": paper,
        "decision": {"decided_by": await _person(session, rec.decided_by), "decided_at": _iso(rec.decided_at),
                     "note": rec.decision_note, "orders_changed_by_the_decider": rec.modified_payload is not None},
        "consent": cons,
        "orders": orders,
        "ledger": led,
    }
    out["gaps"] = _gaps(rec, licence, paper, cons, orders, led)
    out["not_a_finding"] = NOT_A_FINDING
    return out


def message(v: dict) -> str:
    a, d, c, o, led = v["advice"], v["decision"], v["consent"], v["orders"], v["ledger"]
    who = f"decided by {d['decided_by']}" if d["decided_by"] else "not yet decided by a person"
    lic = (v["licence"] or {}).get("name") or "no licence stamped on it"
    cons = ("no consent request on file" if c is None else
            f"consent {c['status']}" + (f" by {c['channel']}" if c["channel"] else "") + (" (simulated)" if c["simulated"] else ""))
    ords = f"{o['count']} order(s) on file" + (f" at {', '.join(o['venues'])}" if o["venues"] else "")
    line = (f"{a['title']}: {a['status']}, {who}; licence: {lic}; {cons}; {ords}; {len(led['entries'])} ledger entr"
            f"{'y' if len(led['entries']) == 1 else 'ies'}. {led['chain_line']} ")
    line += (f"{len(v['gaps'])} gap(s) listed: " + " ".join(v["gaps"]) + " ") if v["gaps"] else "No gap listed. "
    return line + v["not_a_finding"]
