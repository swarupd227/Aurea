"""The segregation control (B-558, L200-7 India sections 2, 6 and 10): the register joined to what the other arm earns.

  the join       `distribution_separation.check` reads the capacity register (a capacity a person recorded, never the default
                 applied to an order) against the trail compliance recorded from a statement. Beside each exception stand the
                 advisory invoices issued on those mandates, and its case if it has one.
  the schedule   `run` is the worker's: it keeps what it found (one record a month, and another when that changes) and gives
                 compliance a task each month for an exception with no case, and for a household it cannot judge.
  the case       an exception is carried onto the findings register (`audit_findings`, source "segregation") by compliance,
                 who names the owner and the day: remediation with its evidence, and closure by a second person, are that
                 register's. It does not close while the records still show the exception.

An exception is a flag for compliance and not a finding of breach. Nothing here moves a folio, stops a trail, changes a bill
or tells a client; those are a person's steps, recorded with their evidence.
"""
from __future__ import annotations

import hashlib
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import distribution_separation as ds, firm_time, licences, markets
from app.models.audit_findings import AuditFinding, AuditFindingStep
from app.models.billing import Invoice
from app.models.graph import Household
from app.models.segregation_control import SegregationRun
from app.models.tenant import Firm
from app.provenance import ledger

SOURCE_KIND = "segregation"
SOURCE = "The segregation control: the capacity register joined to the trail compliance recorded and the advisory invoices"
BY = "Segregation control"
ISSUED = ("issued", "debited")          # a bill that stands: not a draft, held, void or credited


def _base(household_id, entity: str, since) -> str:
    """One exception: the household, the group company and the statement the current run of trail started on."""
    return f"{household_id}:{hashlib.sha1(entity.lower().encode()).hexdigest()[:8]}:{since.isoformat()}"


def _same(ref: str) -> str:
    """A reference without the number a recurrence adds."""
    return ":".join(ref.split(":")[:3])


async def _since(session: AsyncSession, firm_id: uuid.UUID) -> dict[tuple[str, str], object]:
    out: dict = {}
    for r in await ds._trail_rows(session, firm_id):
        key = (str(r.household_id), r.entity_name.lower())
        if r.kind != "earns":
            out.pop(key, None)
        else:
            out.setdefault(key, r.statement_on)
    return out


async def _cases(session: AsyncSession, firm: Firm) -> dict[str, list[dict]]:
    """Each exception's findings on the register, oldest first, with where each stands."""
    from app.aurea_core import audit_findings

    today = firm_time.today(firm)
    found = (await session.execute(select(AuditFinding).where(AuditFinding.firm_id == firm.id, AuditFinding.source_kind == SOURCE_KIND)
                                   .order_by(AuditFinding.reference))).scalars().all()
    out: dict[str, list[dict]] = {}
    if not found:
        return out
    steps: dict = {}
    for s in (await session.execute(select(AuditFindingStep).where(AuditFindingStep.firm_id == firm.id)
                                    .order_by(AuditFindingStep.seq))).scalars().all():
        steps.setdefault(s.finding_id, []).append(s)
    for f in found:
        now = audit_findings.standing(f, steps.get(f.id, []), today)
        out.setdefault(_same(f.source_ref or ""), []).append({
            "reference": f.reference, "ref": f.source_ref, "state": now["state"], "owner": now["owner"],
            "due_on": now["due_on"].isoformat(), "overdue": now["overdue"]})
    return out


async def _invoices(session: AsyncSession, firm: Firm, mandate_ids: list[str]) -> dict:
    """The advisory fee bills standing on these mandates."""
    rows = (await session.execute(select(Invoice).where(
        Invoice.firm_id == firm.id, Invoice.kind == "invoice", Invoice.status.in_(ISSUED),
        Invoice.mandate_id.in_([uuid.UUID(m) for m in mandate_ids])).order_by(Invoice.period_end, Invoice.id))).scalars().all()
    amount = round(sum(float(i.amount) for i in rows), 2) if rows else None
    return {"count": len(rows), "amount": amount,
            "amount_text": markets.money(amount, firm.base_currency or "INR") if rows else None,
            "latest_period_to": rows[-1].period_end.isoformat() if rows else None}


async def _runs(session: AsyncSession, firm_id: uuid.UUID) -> list[SegregationRun]:
    return list((await session.execute(select(SegregationRun).where(SegregationRun.firm_id == firm_id)
                                       .order_by(SegregationRun.created_at, SegregationRun.id))).scalars().all())


async def view(session: AsyncSession, firm: Firm, *, household_id: uuid.UUID | None = None) -> dict:
    """The check with each exception's invoices and case. Writes nothing."""
    out = await ds.check(session, firm, household_id=household_id)
    if not out["applies"]:
        return out
    since = await _since(session, firm.id)
    cases = await _cases(session, firm) if out["flags"] else {}
    for f in out["flags"]:
        base = _base(f["household_id"], f["entity"], since[(f["household_id"], f["entity"].lower())])
        found = cases.get(base, [])
        case = found[-1] if found and found[-1]["state"] != "closed" else None
        # After a closed case, the same trail showing again is a new exception.
        f["source_id"] = case["ref"] if case else base if not found else f"{base}:{len(found) + 1}"
        f["case"] = {k: v for k, v in case.items() if k != "ref"} if case else None
        f["advisory_invoices"] = await _invoices(session, firm, [m["mandate_id"] for m in f["mandates"]])
    runs = await _runs(session, firm.id)
    out["control"] = {"last_run_on": runs[-1].run_on.isoformat() if runs else None, "without_case": sum(1 for f in out["flags"] if not f["case"]),
                      "runs": [{"run_on": r.run_on.isoformat(), "state": r.state, "advised": r.advised, "exceptions": r.exceptions,
                                "needs_fact": r.needs_fact} for r in reversed(runs[-12:])]}
    return out


async def sources(session: AsyncSession, firm: Firm) -> list[dict]:
    """Each exception as the findings register takes it in (`audit_findings`)."""
    now = await view(session, firm)
    if not now["applies"]:
        return []
    today = firm_time.today(firm)
    seen: dict[str, object] = {}
    for r in await _runs(session, firm.id):
        for row in r.rows or []:
            seen.setdefault(row["source_id"], r.run_on)
    out = []
    for f in now["flags"]:
        bills = f["advisory_invoices"]
        words = (f"Investment Adviser capacity on record for {', '.join(m['mandate'] for m in f['mandates'])}. {f['entity']} (ARN {f['arn']}) "
                 f"earns trail from the household on the statement of {f['statement_on']}. "
                 f"{str(bills['count']) + ' advisory invoice(s) standing, ' + bills['amount_text'] if bills['count'] else 'No advisory invoice standing'}. "
                 "A flag for compliance, not a finding of breach.")
        out.append({"source_kind": SOURCE_KIND, "source_id": f["source_id"], "source_ref": f["source_id"],
                    "title": f"Segregation: {f['household']}, trail to {f['entity']}"[:200], "words": words,
                    "found_on": seen.get(f["source_id"], today), "document": f["document"]})
    return out


async def still_shown(session: AsyncSession, firm: Firm, source_ref: str) -> str | None:
    """Why the case behind this reference may not close yet: what the records still show. None where they no longer do."""
    household_id = source_ref.split(":")[0]
    now = await view(session, firm)
    since = await _since(session, firm.id)
    for f in [*now.get("flags", []), *now.get("facts_needed", [])]:
        day = since.get((f["household_id"], f["entity"].lower()))
        if f["household_id"] == household_id and day and _base(f["household_id"], f["entity"], day) == _same(source_ref):
            return (f"The records still show {f['entity']} earning trail from {f['household']}. Record from the statement that the trail "
                    "has ceased, counsel's determination, or the capacity the new agreement gives, then close it.")
    return None


async def run(session: AsyncSession, firm: Firm) -> dict:
    """The scheduled control: keep what was found, and give compliance its tasks. A second run the same day adds nothing."""
    from app.aurea_core import india_reminders

    if not ds.applies(firm) or not licences.held(firm):
        return {"applies": False, "recorded": False, "raised": 0}
    now = await view(session, firm)
    today = firm_time.today(firm)
    month = today.strftime("%Y-%m")
    found = [f"state:{now['state']}", f"advised:{now['advised_households']}", *sorted(f"x:{f['source_id']}" for f in now["flags"]),
             *sorted(f"n:{n['household_id']}:{n['entity'].lower()}:{n['needs']}" for n in now["facts_needed"])]
    this_month = [r for r in await _runs(session, firm.id) if r.month == month]
    recorded = not this_month or this_month[-1].found != found
    if recorded:
        rows = [{"source_id": f["source_id"], "household": f["household"], "entity": f["entity"], "statement_on": f["statement_on"],
                 "mandates": [m["mandate"] for m in f["mandates"]], "invoices": f["advisory_invoices"]["count"],
                 "case": f["case"]["reference"] if f["case"] else None} for f in now["flags"]]
        session.add(SegregationRun(firm_id=firm.id, run_on=today, month=month, state=now["state"], advised=now["advised_households"],
                                   exceptions=len(now["flags"]), needs_fact=len(now["facts_needed"]), rows=rows, found=found))
        await session.flush()
        await ledger.append_entry(session, firm_id=firm.id, event_type="segregation_control_run", actor=BY, content={
            "month": month, "state": now["state"], "advised_households": now["advised_households"],
            "exceptions": [r["source_id"] for r in rows], "needs_fact": len(now["facts_needed"])})

    when = today.strftime("%b %Y")
    wanted = [(f["household_id"], f"Segregation exception {when}: {f['household']}, trail to {f['entity']}: open a case")
              for f in now["flags"] if not f["case"]]
    wanted += [(n["household_id"], f"Segregation check {when}: {n['household']}, {n['entity']}: needs a fact first") for n in now["facts_needed"]]
    owner = await india_reminders.compliance_owner(session, firm)
    have = await india_reminders._raised(session, firm.id)
    raised = 0
    for household_id, label in wanted:
        household = await session.get(Household, uuid.UUID(household_id))
        item = {"label": label, "due_on": today.isoformat(), "source": SOURCE, "assumed": None}
        if household is None or (india_reminders._title(item), household.id) in have:
            continue
        session.add(india_reminders._task(firm.id, item, household=household, owner=owner,
                                          unassigned_note="No active compliance user is recorded, so nobody is named."))
        have.add((india_reminders._title(item), household.id))
        raised += 1
    await session.flush()
    return {"applies": True, "recorded": recorded, "raised": raised, "exceptions": len(now["flags"]), "needs_fact": len(now["facts_needed"])}
