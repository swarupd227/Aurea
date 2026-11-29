"""No SIP dies silently: every failed instalment and debit, its cause, what was done and how long recovery took (B-465).

A failure is worked out from what is on file and is never typed in as one:

  instalment missed      the SIP's own run record (`sip.run_due`), with the cause it recorded
  instalment not tried   a month the SIP owed, whose day has passed, with no record of any try
  debit bounced          a later month's debit a person recorded as failed, from the bank's or the fund's notice
  first debit failed     the first debit under a mandate, recorded the same way (`india_money.record_first_debit`)

It is open until something on file closes it. An instalment is recovered by a later month's instalment bought, or a later
month's debit confirmed. A bounce is recovered only by a debit confirmed (the bank's own re-presentation recorded for the
same month, or a later month's): a purchase on the book says nothing about the bank. A person records what they did, added
and never edited, and may close a failure as needing nothing more, which is never counted as a recovery. A failure of a
SIP a person has since ended reads ended. One open failure is one task for the household's recorded adviser, raised once.

Live NACH and UPI results need a provider that is not connected, so a bounce is only what a person records. Nothing here
retries or presents a debit, buys or sells, writes cash, or tells the client.
"""
from __future__ import annotations

import calendar
import re
import statistics
import uuid
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import advisers, firm_time, india_money, market_holidays, sip as sip_engine, sip_mandates, sip_step_up
from app.core.db import utcnow
from app.models.engagement import Task
from app.models.graph import Account, Household, Mandate
from app.models.identity import User
from app.models.india_batch_a import DebitMandate
from app.models.india_money import MandateDebit
from app.models.portfolio import Instrument
from app.models.sip import Sip, SipFollowUp
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = sip_mandates.RECORDERS
KINDS = {"missed": "Instalment missed", "not_tried": "Instalment not tried", "debit_bounced": "Debit bounced",
         "first_debit_failed": "First debit failed"}
# The kinds a person may close: a first debit stays in the mandate queue until a confirmed debit takes it out.
CLOSABLE = ("missed", "not_tried", "debit_bounced")
CAUSES = {"cash": "Short of cash", "mandate": "Mandate", "nav": "No recent NAV", "plan": "Plan or licence", "account": "Account",
          "order": "Order not filled", "bank": "Bank return", "not_tried": "No try on file", "recorded": "As recorded"}
STATES = {"open": "Open", "recovered": "Recovered", "closed": "Closed by a person", "ended": "SIP ended"}
SOURCE_NOTE = "The SIP's own record of the instalment, or the bank's result as a person recorded it"
NOTE = ("Worked from the SIPs' own run records and the debit results a person recorded; no bank or UPI feed is connected. Nothing is retried, "
        "no debit is presented, no money moves and the client is not told.")
_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def month_said(month: str) -> str:
    return f"{date(int(month[:4]), int(month[5:7]), 1):%B %Y}"


def _month(day: date) -> str:
    return day.strftime("%Y-%m")


def _earliest(found: list[tuple[date, str]]) -> tuple[date, str] | None:
    return min(found) if found else None


async def find(session: AsyncSession, firm: Firm, *, household_id: uuid.UUID | None = None, account_id: uuid.UUID | None = None) -> list[dict]:
    """Every failure on file, in whatever state, for the firm, one household or one account. Writes nothing."""
    if not sip_mandates.applies(firm):
        return []
    today = firm_time.today(firm)
    accounts = {a.id: a for a in (await session.execute(select(Account).where(Account.firm_id == firm.id))).scalars().all()}
    mandates = (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id))).scalars().all()
    homes = await india_money._mandate_households(session, firm.id, list(mandates))
    home_of = {a.id: homes.get(a.mandate_id) for a in accounts.values()}
    ids = {a for a in accounts if (household_id is None or home_of[a] == household_id) and (account_id is None or a == account_id)}
    if not ids:
        return []
    sips = [s for s in (await session.execute(select(Sip).where(Sip.firm_id == firm.id).order_by(Sip.starts_on, Sip.created_at, Sip.id))).scalars().all()
            if s.account_id in ids]
    debits = [d for d in (await session.execute(select(MandateDebit).where(MandateDebit.firm_id == firm.id)
                                                .order_by(MandateDebit.created_at, MandateDebit.id))).scalars().all() if d.account_id in ids]
    if not sips and not debits:
        return []
    funds = {i.id: i.name for i in (await session.execute(select(Instrument).where(
        Instrument.id.in_([s.instrument_id for s in sips] or [uuid.uuid4()])))).scalars().all()}
    held = await sip_engine.pauses(session, firm.id, [s.id for s in sips])
    calendar = (await market_holidays.standing(session, firm)).fund     # the days an instalment is tried (B-468)
    done: dict[str, list[SipFollowUp]] = {}
    for f in (await session.execute(select(SipFollowUp).where(SipFollowUp.firm_id == firm.id)
                                    .order_by(SipFollowUp.created_at, SipFollowUp.id))).scalars().all():
        done.setdefault(f.failure_key, []).append(f)
    registered: dict[tuple, DebitMandate] = {}       # when each reference was first recorded as registered
    for r in (await session.execute(select(DebitMandate).where(DebitMandate.firm_id == firm.id, DebitMandate.kind == "registered")
                                    .order_by(DebitMandate.created_at, DebitMandate.id))).scalars().all():
        registered.setdefault((r.account_id, r.reference), r)
    out: list[dict] = []

    def add(key: str, kind: str, *, account: Account, row: Sip | None, failed_on: date, recovery: tuple[date, str] | None, month: str | None,
            amount: float, cause: str, reason: str | None, title: str, reference: str | None = None, due_on: date | None = None,
            booked: bool = False) -> None:
        notes = done.get(key, [])
        if recovery is not None:
            state = "recovered"
        elif any(n.closes for n in notes):
            state = "closed"
        elif row is not None and row.ended_on is not None:
            state = "ended"
        else:
            state = "open"
        said = [{"done": n.done, "by": n.recorded_by, "on": firm_time.today(firm, n.created_at).isoformat(), "document": n.document,
                 "closes": n.closes} for n in notes]
        out.append({
            "key": key, "kind": kind, "label": KINDS[kind], "title": title, "sip_id": str(row.id) if row else None,
            "fund": funds.get(row.instrument_id) if row else None, "day": row.day_of_month if row else None,
            "account_id": str(account.id), "account": account.name,
            "household_id": str(home_of[account.id]) if home_of.get(account.id) else None, "reference": reference,
            "month": month, "due_on": due_on.isoformat() if due_on else None, "failed_on": failed_on.isoformat(), "amount": round(float(amount), 2),
            "cause": cause, "cause_label": CAUSES[cause], "reason": reason, "booked": booked, "state": state, "state_label": STATES[state],
            "recovered_on": recovery[0].isoformat() if recovery else None, "recovered_by": recovery[1] if recovery else None,
            "days_to_recover": max((recovery[0] - failed_on).days, 0) if recovery else None,
            "age_days": max((today - failed_on).days, 0), "follow_ups": said, "follow_up": said[-1] if said else None})

    for row in sips:
        account = accounts[row.account_id]
        fund = funds.get(row.instrument_id, "a fund")
        history = list(row.history or [])
        bought = [(h.get("month"), date.fromisoformat(h["on"])) for h in history if h.get("status") == "bought"]
        mine = [d for d in debits if d.sip_id == row.id and d.instalment_month]
        confirmed = [(d.instalment_month, d.debited_on) for d in mine if d.outcome == "confirmed"]
        alone = sum(1 for s in sips if s.account_id == row.account_id and s.ended_on is None) <= 1
        firsts = [d.debited_on for d in debits if d.account_id == row.account_id and not d.instalment_month and d.outcome == "confirmed"]

        def instalment_recovery(month: str, since: date) -> tuple[date, str] | None:
            found = [(on, "Instalment bought") for m, on in bought if m > month]
            found += [(on, "Debit confirmed") for m, on in confirmed if m > month]
            if alone:          # one SIP on the account: a new mandate's confirmed first debit is this SIP's
                found += [(on, "Debit confirmed") for on in firsts if on > since]
            return _earliest(found)

        def instalment_title(month: str, word: str) -> str:
            return f"SIP instalment for {month_said(month)} {word}: {fund} day {row.day_of_month} on {account.name}"

        tried = set()
        for h in history:
            tried.add(h.get("month"))
            if h.get("status") != "missed":
                continue
            month, since = h["month"], date.fromisoformat(h["on"])
            add(f"miss|{row.id}|{month}", "missed", account=account, row=row, failed_on=since, recovery=instalment_recovery(month, since),
                month=month, amount=h.get("amount") or row.amount, cause=h.get("cause") if h.get("cause") in CAUSES else "recorded",
                reason=h.get("reason"), title=instalment_title(month, "missed"),
                due_on=date.fromisoformat(h.get("due_on") or h["on"]))

        on = sip_engine.first_instalment(row, firm)
        while sip_engine.try_day(on, calendar) < today - timedelta(days=1):
            if ((row.ends_on is not None and on > row.ends_on)
                    or (row.ended_on is not None and sip_engine.try_day(on, calendar) >= row.ended_on)):
                break
            month, since = _month(on), sip_engine.try_day(on, calendar)
            if month not in tried and sip_engine.paused_by(held.get(row.id), on) is None:
                add(f"miss|{row.id}|{month}", "not_tried", account=account, row=row, failed_on=since,
                    recovery=instalment_recovery(month, since), month=month,
                    amount=sip_step_up.amount_on(sip_step_up.terms(row), on), cause="not_tried",
                    reason="No try is recorded for this month's instalment", title=instalment_title(month, "not tried"), due_on=on)
            on = sip_engine.month_after(on)

        groups: dict[tuple, list[MandateDebit]] = {}
        for d in mine:
            groups.setdefault((d.reference, d.instalment_month), []).append(d)
        for (ref, month), rows in groups.items():
            failed = [d for d in rows if d.outcome == "failed"]
            if not failed:
                continue
            since = min(d.debited_on for d in failed)
            found = [(d.debited_on, "Debit confirmed") for d in rows if d.outcome == "confirmed" and d.debited_on >= since]
            found += [(on_, "Debit confirmed") for m, on_ in confirmed if m > month]
            add(f"bounce|{row.id}|{ref}|{month}", "debit_bounced", account=account, row=row, failed_on=since, recovery=_earliest(found),
                month=month, amount=failed[-1].amount, cause="bank", reason=failed[-1].reason, reference=ref,
                title=f"SIP debit for {month_said(month)} bounced under mandate {ref}: {fund} on {account.name}",
                booked=any(m == month for m, _ in bought))

    first: dict[tuple, list[MandateDebit]] = {}
    for d in debits:
        if not d.instalment_month:
            first.setdefault((d.account_id, d.reference), []).append(d)
    for (aid, ref), rows in first.items():
        failed = [d for d in rows if d.outcome == "failed"]
        if not failed:
            continue
        since = min(d.debited_on for d in failed)
        found = [(d.debited_on, "Debit confirmed") for d in debits if d.account_id == aid and d.reference == ref and d.outcome == "confirmed"
                 and d.debited_on >= since]
        # Or the first debit of a mandate recorded after the failure, which replaced this one.
        for d in debits:
            other = registered.get((d.account_id, d.reference))
            if (d.account_id == aid and d.reference != ref and not d.instalment_month and d.outcome == "confirmed" and d.debited_on > since
                    and other is not None and other.created_at.replace(tzinfo=None) >= failed[0].created_at.replace(tzinfo=None)):
                found.append((d.debited_on, "Debit confirmed"))
        running = [s for s in sips if s.account_id == aid and s.ended_on is None]
        add(f"first|{aid}|{ref}", "first_debit_failed", account=accounts[aid], row=running[0] if len(running) == 1 else None, failed_on=since,
            recovery=_earliest(found), month=None, amount=failed[-1].amount, cause="bank", reason=failed[-1].reason, reference=ref,
            title=f"First debit of {failed[-1].debited_on.isoformat()} failed under mandate {ref} on {accounts[aid].name}")
    return out


def summary(items: list[dict]) -> dict:
    """The counts, and the median days from a failure to its recovery. With nothing recovered there is no figure."""
    days = [i["days_to_recover"] for i in items if i["state"] == "recovered"]
    return {**{k: sum(1 for i in items if i["state"] == k) for k in STATES}, "total": len(items),
            "median_days_to_recover": statistics.median(days) if days else None}


async def view(session: AsyncSession, firm: Firm, *, household_id: uuid.UUID | None = None) -> dict:
    """The failure queue as a person reads it: open ones oldest first, then the rest, each with its owner and task."""
    today = firm_time.today(firm)
    if not sip_mandates.applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "failures": []}
    from app.aurea_core import india_reminders

    items = await find(session, firm, household_id=household_id)
    tasks_by = {(t.title, t.household_id): t for t in (await session.execute(select(Task).where(
        Task.firm_id == firm.id, Task.source == india_reminders.SOURCE))).scalars().all()}
    names = {h.id: h.name for h in (await session.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
    held = await advisers.of_households(session, firm.id) if items else {}
    people = {u.id: u.full_name for u in (await session.execute(select(User).where(
        User.id.in_(list(set(held.values())) or [uuid.uuid4()]), User.is_active.is_(True)))).scalars().all()}
    for item in items:
        hid = uuid.UUID(item["household_id"]) if item["household_id"] else None
        task = tasks_by.get((india_reminders._title({"label": item["title"]}), hid))
        item.update(household=names.get(hid), owner=people.get(held.get(hid)), task=str(task.status) if task is not None else None)
    items.sort(key=lambda i: (i["state"] != "open", -i["age_days"] if i["state"] == "open" else -date.fromisoformat(i["failed_on"]).toordinal(),
                              i["account"]))
    return {"applies": True, "as_of": today.isoformat(), "household_id": str(household_id) if household_id else None,
            "failures": items, "summary": summary(items), "note": NOTE}


# -- What a person did -------------------------------------------------------------------------------------------------

async def prepare_follow_up(session: AsyncSession, firm: Firm, role, *, failure: str | None = None, done: str | None = None,
                            document: str | None = None, close: bool = False) -> dict:
    india_money._require(firm, role, RECORDERS, "An adviser, paraplanner or operations records what was done about a failed instalment.")
    key = (failure or "").strip()
    item = next((i for i in await find(session, firm) if i["key"] == key), None)
    if item is None:
        raise india_money.IndiaMoneyError("No failed instalment or debit is on file under that key. Take it from the failure queue (read_sip_failures).")
    text = " ".join((done or "").split())
    if not 5 <= len(text) <= 300:
        raise india_money.IndiaMoneyError("Say what was done, in 5 to 300 characters.")
    proof = " ".join((document or "").split()) or None
    if proof and len(proof) > 300:
        raise india_money.IndiaMoneyError("Name the document in up to 300 characters.")
    if close:
        if item["kind"] not in CLOSABLE:
            raise india_money.IndiaMoneyError("A failed first debit is not closed by hand: it leaves the queue when a confirmed debit is recorded.")
        if item["state"] != "open":
            raise india_money.IndiaMoneyError(f"There is nothing to close: it reads {STATES[item['state']].lower()}.")
    return {"item": item, "done": text, "document": proof, "close": bool(close)}


async def record_follow_up(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_follow_up(session, firm, role, **terms)
    item = p["item"]
    session.add(SipFollowUp(created_at=utcnow(), firm_id=firm.id, account_id=uuid.UUID(item["account_id"]), failure_key=item["key"],
                            done=p["done"], document=p["document"], closes=p["close"], recorded_by=by[:200]))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="sip_failure_follow_up", actor=by, content={
        "failure": item["key"], "account_id": item["account_id"], "done": p["done"], "closes": p["close"], "document": p["document"]})
    return await view(session, firm, household_id=uuid.UUID(item["household_id"]) if item["household_id"] else None)


# -- A later month's debit, from the bank's or the fund's notice -------------------------------------------------------

async def prepare_debit(session: AsyncSession, firm: Firm, role, *, account_id=None, reference: str | None = None,
                        instalment_month: str | None = None, outcome: str | None = None, debited_on=None, amount=None,
                        document: str | None = None, reason: str | None = None, sip_id=None) -> dict:
    Refused = india_money.IndiaMoneyError
    india_money._require(firm, role, RECORDERS, "An adviser, paraplanner or operations records a debit result, from the bank's or the fund's notice.")
    account = await india_money._account(session, firm, account_id)
    ref = (reference or "").strip()
    rows = (await session.execute(select(DebitMandate).where(DebitMandate.firm_id == firm.id, DebitMandate.account_id == account.id,
                                                             DebitMandate.reference == ref)
                                  .order_by(DebitMandate.created_at, DebitMandate.id))).scalars().all()
    if not rows:
        raise Refused("There is no mandate on file under that reference on this account.")
    mandate = next((r for r in reversed(rows) if r.kind == "registered"), None)
    if mandate is None:
        raise Refused(f"Mandate {ref} was never registered, so it has presented no debit. Record the registration first.")
    result = (outcome or "").strip().lower()
    if result not in ("confirmed", "failed"):
        raise Refused("The debit is confirmed or failed.")
    month = (instalment_month or "").strip()
    today = firm_time.today(firm)
    if not _MONTH.match(month):
        raise Refused("Give the instalment's month as YYYY-MM.")
    if month > _month(today):
        raise Refused("Nothing is recorded ahead of the day it happened.")
    on_account = (await session.execute(select(Sip).where(Sip.firm_id == firm.id, Sip.account_id == account.id)
                                        .order_by(Sip.starts_on, Sip.created_at, Sip.id))).scalars().all()
    running = [s for s in on_account if _month(s.starts_on) <= month and (s.ends_on is None or _month(s.ends_on) >= month)
               and (s.ended_on is None or _month(s.ended_on) >= month)]
    if sip_id not in (None, ""):
        wanted = india_money._uuid(sip_id, "the SIP")
        row = next((s for s in running if s.id == wanted), None)
        if row is None:
            raise Refused(f"That SIP was not running on {account.name} in {month_said(month)}.")
    elif len(running) == 1:
        row = running[0]
    elif not running:
        raise Refused(f"No SIP on {account.name} was running in {month_said(month)}.")
    else:
        raise Refused(f"{len(running)} SIPs ran on {account.name} in {month_said(month)}: say which one (sip_id, from read_sips).")
    if debited_on in (None, ""):
        raise Refused("Give the day of the debit, as YYYY-MM-DD.")
    day = india_money._day(debited_on, today, "the day of the debit")
    year, number = int(month[:4]), int(month[5:7])
    following = sip_engine.month_after(date(year, number, 1))
    last = following.replace(day=calendar.monthrange(following.year, following.month)[1])
    if not date(year, number, 1) <= day <= last:
        raise Refused(f"A debit for {month_said(month)} is dated in that month or the one after it.")
    if day < mandate.starts_on:
        raise Refused(f"The mandate starts on {mandate.starts_on.isoformat()}: a debit cannot be before it.")
    value = india_money._amount(amount)
    if result == "confirmed" and value > float(mandate.per_debit_limit) + 1e-9:
        raise Refused(f"{india_money.rupees(value)} is above the mandate's limit of {india_money.rupees(float(mandate.per_debit_limit))} a debit, "
                      "so it cannot have been debited under it.")
    if result == "confirmed" and mandate.expires_on is not None and day > mandate.expires_on:
        raise Refused(f"The mandate expired on {mandate.expires_on.isoformat()}, so it cannot have debited after that.")
    proof = india_money._text(document, "Say where the bank's or the fund's notice is filed.", 5, 300)
    debits = (await session.execute(select(MandateDebit).where(MandateDebit.firm_id == firm.id, MandateDebit.account_id == account.id,
                                                               MandateDebit.reference == ref)
                                    .order_by(MandateDebit.created_at, MandateDebit.id))).scalars().all()
    firsts = [d for d in debits if not d.instalment_month]
    opening = _month(max(d.debited_on for d in firsts)) if firsts else _month(sip_engine.next_instalment(
        row.day_of_month, max(row.starts_on, mandate.starts_on), max(row.starts_on, mandate.starts_on)))
    if month <= opening:
        raise Refused(f"A debit for {month_said(month)} is the first debit under {ref}: record it with record_first_debit.")
    mine = [d for d in debits if d.instalment_month == month and d.sip_id == row.id]
    if any(d.outcome == "confirmed" for d in mine):
        raise Refused(f"The debit for {month_said(month)} is already recorded as confirmed.")
    if any(d.outcome == result and d.debited_on == day for d in mine):
        raise Refused("That debit is already recorded.")
    if mine and day < max(d.debited_on for d in mine):
        raise Refused(f"A failure is on file for {max(d.debited_on for d in mine).isoformat()}: this debit is earlier than it.")
    why = india_money._text(reason, "Give the reason as the bank's return states it.", 3, 300) if result == "failed" else None
    inst = await session.get(Instrument, row.instrument_id)
    return {"account": account, "mandate": mandate, "reference": ref, "sip": row, "fund": inst.name if inst else None, "month": month,
            "outcome": result, "on": day, "amount": value, "reason": why, "document": proof,
            "booked": any(h.get("month") == month and h.get("status") == "bought" for h in row.history or [])}


async def record_debit(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_debit(session, firm, role, **terms)
    session.add(MandateDebit(created_at=utcnow(), firm_id=firm.id, account_id=p["account"].id, reference=p["reference"], outcome=p["outcome"],
                             debited_on=p["on"], amount=p["amount"], reason=p["reason"], source_document=p["document"], recorded_by=by[:200],
                             instalment_month=p["month"], sip_id=p["sip"].id))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="sip_debit_result_recorded", actor=by, content={
        "account_id": str(p["account"].id), "sip_id": str(p["sip"].id), "reference": p["reference"], "month": p["month"], "outcome": p["outcome"],
        "on": p["on"].isoformat(), "amount": p["amount"], "reason": p["reason"], "document": p["document"]})
    raised = await india_money.chase_now(session, firm, p["account"]) if p["outcome"] == "failed" else []
    result = await view(session, firm, household_id=await india_money.household_of(session, firm, p["account"]))
    result["tasks_raised"] = raised
    return result
