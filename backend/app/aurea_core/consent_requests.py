"""A consent request is data: its last day, the words sent and the chase (B-479, India L200-4 sections 8 and 10).

An adviser's approval raises the request (`consent.hold`), bound to the exact orders. This module holds what a person says
about it and what became of it. The answer is still recorded only by `runtime.client_response`, from the evidence.

  words     `compose` writes the trades, the proposal's own tax estimate and the reason. A person who looks after the client
            sends them in their own name behind a Confirm card showing those words, through the same checks as any message to
            a client (the executors). Each send is an event pointing at the message, added and never edited.
  last day  stated by a person, when the request is sent or when a campaign is opened. None stated means none: nothing
            expires by default. Once stated it is not moved, because it is what the client was told. After it nothing is
            recorded on the request and nothing is placed.
  chase     the days a person stated, counted from the day the request was first sent, or from the day the answer was asked
            for where it has not been sent. `sweep` gives the household's recorded adviser a task when one passes, and one
            task when a request closes unanswered after its last day.

Nothing here contacts a client, records an answer, changes an order or places one. No email or WhatsApp service is
connected: the words go to the secure thread, or to a connected WhatsApp provider inside its 24-hour window.
"""
from __future__ import annotations

import re
import uuid
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import advisers, consent, firm_time, markets, messages, tasks
from app.core.db import utcnow
from app.models.client_experience import Message
from app.models.consent import ConsentRequestEvent, TradeConsent
from app.models.enums import RecommendationStatus, UserRole
from app.models.governance import Recommendation
from app.models.graph import Household, Mandate
from app.models.identity import User
from app.models.model_campaign import ModelCampaign
from app.models.tenant import Firm
from app.provenance import ledger

TASK_SOURCE = "consent_request"
SENDERS = messages.WRITERS
# Who reads where each request stands, as the licences page does: research and clients do not.
READERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE,
                     UserRole.OPERATIONS, UserRole.BRANCH_LEADER, UserRole.ADMIN})
# Who reads the words that were sent: those who look after the client, and those who supervise it.
WORD_READERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.COMPLIANCE, UserRole.BRANCH_LEADER, UserRole.ADMIN})
LIVE = (RecommendationStatus.APPROVED, RecommendationStatus.MODIFIED)
STATES = ("awaiting", "expired", "declined", "given", "withdrawn")
CHASES_MAX, CHASE_DAY_MAX, REASON_MAX, LIMIT = 10, 365, 1000, 60
NOT_CONNECTED = "No email service is connected, so nothing is emailed"


class ConsentRequestError(ValueError):
    """This cannot be done with a consent request, with the reason."""


class NotAllowed(ConsentRequestError):
    """This person may not do it."""


# -- The terms a person states ----------------------------------------------------------------------------------------

def parse_day(value, field: str = "expires_on") -> date | None:
    if value is None or isinstance(value, date):
        return value
    if not str(value).strip():
        return None
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise ConsentRequestError(f"Give {field} as YYYY-MM-DD.") from None


def parse_chase(value) -> list[int] | None:
    """The chase days as whole days after the request, or None where none were stated."""
    if value is None or value == [] or (isinstance(value, str) and not value.strip()):
        return None
    parts = [p for p in re.split(r"[,;\s]+|\band\b", value.strip()) if p] if isinstance(value, str) else (
        value if isinstance(value, (list, tuple)) else [value])
    days = []
    for part in parts:
        text = str(part).strip()
        if not text.isdigit() or not 1 <= int(text) <= CHASE_DAY_MAX:
            raise ConsentRequestError(f"Give the chase days as whole numbers from 1 to {CHASE_DAY_MAX}, such as 2,5.")
        days.append(int(text))
    days = sorted(set(days))
    if len(days) > CHASES_MAX:
        raise ConsentRequestError(f"State at most {CHASES_MAX} chase days.")
    return days


def check_terms(today: date, *, expires_on=None, chase_days=None) -> tuple[date | None, list[int] | None]:
    last = parse_day(expires_on)
    if last is not None and last < today:
        raise ConsentRequestError("The last day to answer cannot be in the past.")
    return last, parse_chase(chase_days)


def _listed(days: list[int]) -> str:
    said = [str(d) for d in days]
    return said[0] if len(said) == 1 else f"{', '.join(said[:-1])} and {said[-1]}"


def last_day_words(last: date | None) -> str:
    return firm_time.spoken(last) if last else "None stated: the request does not expire"


def chase_words(days: list[int] | None) -> str:
    if not days:
        return "None stated"
    return (f"A task for the client's adviser {_listed(days)} day(s) after the request is first sent, or after it was asked for "
            "where it is not sent. Nothing is sent to the client by it")


async def campaign_terms(session: AsyncSession, firm: Firm, rec: Recommendation) -> dict:
    """What the campaign that raised this proposal stated for its consent requests (B-437). Nothing where there is none."""
    none = {"expires_on": None, "chase_days": None}
    ref = ((rec.payload or {}).get("campaign") or {}).get("campaign_id")
    if not ref:
        return none
    row = await session.get(ModelCampaign, uuid.UUID(str(ref)))
    if row is None or row.firm_id != firm.id:
        return none
    return {"expires_on": row.consent_expires_on, "chase_days": row.chase_days}


async def _asks_consent(session: AsyncSession, firm: Firm, rec: Recommendation) -> bool:
    track, _ = await consent._track(session, firm, rec)
    return bool(track is not None and track.may_execute and track.per_trade_consent
                and (rec.modified_payload or rec.payload or {}).get("order_set"))


async def approval_refusal(session: AsyncSession, firm: Firm, rec: Recommendation) -> str | None:
    """Why approving would raise a request nobody could answer, or None."""
    last = (await campaign_terms(session, firm, rec))["expires_on"]
    if last is None or firm_time.today(firm) <= last or not await _asks_consent(session, firm, rec):
        return None
    return (f"The campaign's consent requests expired: their last day was {firm_time.spoken(last)}. No consent could be recorded "
            "for this proposal, so nothing would be placed. Dismiss it.")


async def approval_rows(session: AsyncSession, firm: Firm, rec: Recommendation) -> list[tuple[str, str]]:
    """What approving adds to the request, for the Confirm card. Nothing where no campaign stated any term."""
    terms = await campaign_terms(session, firm, rec)
    if not (terms["expires_on"] or terms["chase_days"]) or not await _asks_consent(session, firm, rec):
        return []
    return [("Consent: last day to answer", last_day_words(terms["expires_on"])), ("Consent: chase", chase_words(terms["chase_days"]))]


# -- The words ------------------------------------------------------------------------------------------------------------

def _orders(rec: Recommendation) -> list[dict]:
    return (rec.modified_payload or rec.payload or {}).get("order_set") or []


def _units(order: dict) -> str:
    return f"{float(order.get('quantity') or 0):.12g}"


def tax_lines(firm: Firm, rec: Recommendation) -> list[str]:
    """The proposal's own tax estimate. Not worked again: where the orders are not those it was worked on, or something it
    needs was not on file, it is not assessed."""
    payload = rec.payload or {}
    if rec.modified_payload and consent.digest(rec.modified_payload.get("order_set")) != consent.digest(payload.get("order_set")):
        return ["Estimated tax: not assessed for these trades, which were changed after the estimate was worked."]
    tax = payload.get("india_tax") or {}
    if tax.get("estimated_tax") is None:
        return ["Estimated tax: not assessed on this proposal."]
    if tax.get("incomplete"):
        missing = " and ".join(str(m).replace("slab_rate", "slab rate").replace("income", "annual income") for m in tax["incomplete"])
        return [f"Estimated tax: not assessed, no {missing} on file."]
    say, who = markets.money_for(firm), f" for {tax['taxpayer']}" if tax.get("taxpayer") else ""
    out = []
    gain = payload.get("estimated_realised_gain")
    if gain is not None:
        out.append(f"Estimated realised {'loss' if gain < 0 else 'gain'}: about {say(abs(float(gain)))}.")
    amount = float(tax["estimated_tax"])
    effect = (f"lower this tax year's tax by about {say(abs(amount))}" if amount < 0
              else f"add about {say(amount)} to this tax year's tax")
    out.append(f"Estimated tax{who}: these trades {effect}.")
    out.append("These are estimates for a qualified person to check.")
    return out


def compose(firm: Firm, rec: Recommendation, mandate: str, *, expires_on: date | None, reason: str | None = None) -> str:
    """The words of a request: these exact trades, the tax estimate and the reason. The same record gives the same words."""
    say = markets.money_for(firm)
    lines = [f"Your consent is asked for these trades on {mandate}:", ""]
    for n, o in enumerate(_orders(rec), 1):
        name = f" ({o['name']})" if o.get("name") and o.get("name") != o.get("symbol") else ""
        value = f", about {say(float(o['est_value']))}" if o.get("est_value") is not None else ", value not estimated"
        why = f". {str(o['reason']).rstrip('.')}" if o.get("reason") else ""
        lines.append(f"{n}. {str(o.get('side') or '').title()} {_units(o)} {o.get('symbol')}{name}{value}{why}.")
    lines += ["", "Values are estimates at the prices when this was proposed.", *tax_lines(firm, rec)]
    campaign = (rec.payload or {}).get("campaign")
    if campaign:
        lines.append(f"These follow the approved version {campaign['label']} of the {campaign['model']} model.")
    if reason:
        lines += ["", f"Why: {reason}"]
    lines.append("")
    if expires_on:
        lines.append(f"The last day to answer is {firm_time.spoken(expires_on)}. After that day this request lapses and nothing is placed.")
    lines.append("Please answer by email, on a recorded call or in a signed document: yes, no, or what you would change. "
                 "Nothing is placed unless you consent to these exact trades.")
    return "\n".join(lines)


def check_translation(rec: Recommendation, translation: str | None) -> None:
    """Words in another language are the person's, and still name every trade by its symbol and units."""
    text = (translation or "").strip()
    if not text:
        return
    missing = [f"{_units(o)} {o.get('symbol')}" for o in _orders(rec)
               if str(o.get("symbol")) not in text or _units(o) not in text.replace(",", "")]
    if missing:
        raise ConsentRequestError("The translation must name every trade by its symbol and units, written in digits. Not found: "
                                  + "; ".join(missing) + ".")


# -- Sending --------------------------------------------------------------------------------------------------------------

async def _locked(session: AsyncSession, rec_id: uuid.UUID) -> tuple[Recommendation | None, TradeConsent | None]:
    """The proposal and its request as they stand, locked: the lock `runtime.client_response` takes, in its order."""
    rec = (await session.execute(select(Recommendation).where(Recommendation.id == rec_id)
                                 .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    row = (await session.execute(select(TradeConsent).where(TradeConsent.recommendation_id == rec_id)
                                 .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    return rec, row


async def _events(session: AsyncSession, firm_id: uuid.UUID, ids: list) -> dict[uuid.UUID, list[ConsentRequestEvent]]:
    out: dict[uuid.UUID, list[ConsentRequestEvent]] = {}
    if ids:
        for e in (await session.execute(select(ConsentRequestEvent).where(
                ConsentRequestEvent.firm_id == firm_id, ConsentRequestEvent.consent_id.in_(ids))
                .order_by(ConsentRequestEvent.happened_on, ConsentRequestEvent.created_at))).scalars().all():
            out.setdefault(e.consent_id, []).append(e)
    return out


async def _home(session: AsyncSession, firm: Firm, mandate_id) -> tuple[Mandate | None, Household | None]:
    from app.aurea_core import wash_sale

    mandate = await session.get(Mandate, mandate_id) if mandate_id else None
    if mandate is None or mandate.firm_id != firm.id:
        return None, None
    household_id = await wash_sale.household_of(session, mandate)
    home = await session.get(Household, household_id) if household_id else None
    return mandate, home if home is not None and home.firm_id == firm.id else None


async def prepare_send(session: AsyncSession, firm: Firm, role, *, recommendation_id: uuid.UUID, expires_on=None,
                       chase_days=None, reason: str | None = None, lock: bool = False) -> dict:
    """Everything sending would refuse, and the words it would send. Writes nothing; `lock` holds the rows for the send."""
    if UserRole(role) not in SENDERS:
        raise NotAllowed("A request for a client's consent goes in an adviser's or paraplanner's name.")
    if lock:
        rec, row = await _locked(session, recommendation_id)
    else:
        rec = await session.get(Recommendation, recommendation_id)
        row = (await session.execute(select(TradeConsent).where(
            TradeConsent.recommendation_id == recommendation_id))).scalar_one_or_none()
    if rec is None or rec.firm_id != firm.id:
        raise ConsentRequestError("That proposal is not on this firm's books.")
    today = firm_time.today(firm)
    try:
        consent._answerable(row, rec, today)
    except consent.ConsentError as exc:
        raise ConsentRequestError(str(exc)) from None
    if rec.status not in LIVE:
        raise ConsentRequestError(f"This proposal is {str(rec.status).replace('_', ' ')}, so there is no request to send.")
    asked_last, asked_chase = parse_day(expires_on), parse_chase(chase_days)
    if asked_last is not None:
        if row.expires_on and asked_last != row.expires_on:
            raise ConsentRequestError(f"The last day on this request is {firm_time.spoken(row.expires_on)}, as it was stated. It is "
                                      "not moved. Leave expires_on out.")
        if asked_last < today:
            raise ConsentRequestError("The last day to answer cannot be in the past.")
    if asked_chase and row.chase_days and asked_chase != row.chase_days:
        raise ConsentRequestError(f"This request is chased {_listed(row.chase_days)} day(s) after it, as it was stated. Leave "
                                  "chase_days out.")
    why = " ".join(str(reason or "").split())
    if len(why) > REASON_MAX:
        raise ConsentRequestError(f"Keep the reason to {REASON_MAX} characters.")
    mandate, home = await _home(session, firm, row.mandate_id)
    if home is None:
        raise ConsentRequestError("This mandate has no household with a message thread, so the request cannot be sent from here.")
    last, chase = row.expires_on or asked_last, row.chase_days or asked_chase
    sent = [e for e in (await _events(session, firm.id, [row.id])).get(row.id, []) if e.kind == "sent"]
    return {"rec": rec, "consent": row, "mandate": mandate, "household": home, "expires_on": last, "chase_days": chase,
            "adviser": await advisers.adviser_of(session, firm.id, home.id), "sent_before": sent,
            "body": compose(firm, rec, mandate.name, expires_on=last, reason=why or None)}


async def channel_refusal(session: AsyncSession, firm: Firm, household: Household, channel: str | None) -> str | None:
    """A WhatsApp template's wording cannot carry a client's trades, so outside the 24-hour window the request does not go there."""
    from app.aurea_core import whatsapp

    if (channel or "").strip().lower() != "whatsapp":
        return None
    opted = await whatsapp.opt_in(session, firm.id, household.id)
    if opted is None or opted.status != "granted" or whatsapp.provider_for(firm) is None:
        return None      # whatsapp.plan refuses these, in its own words
    if (await whatsapp.window(session, firm.id, household.id))["open"]:
        return None
    return ("A consent request carries the client's exact trades, which a WhatsApp template cannot, and WhatsApp allows other "
            "words only within 24 hours of the client's last message there. Send the request in the secure thread.")


async def record_send(session: AsyncSession, firm: Firm, p: dict, message: Message, *, channel: str, english: str,
                      by: str) -> ConsentRequestEvent:
    """After a person's Confirm and the message: the terms stated with it and the send, on the request. `p` is
    `prepare_send(lock=True)`'s result."""
    rec, row = p["rec"], p["consent"]
    row.expires_on, row.chase_days = p["expires_on"], p["chase_days"]
    event = ConsentRequestEvent(firm_id=firm.id, consent_id=row.id, kind="sent", happened_on=firm_time.today(firm),
                                message_id=message.id, channel=channel, by_name=by[:254], created_at=utcnow())
    session.add(event)
    consent.stamp(rec, consent._state(row))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="consent_request_sent", agent_key=rec.agent_key,
                              run_id=rec.run_id, recommendation_id=rec.id, actor=by, content={
                                  "household_id": str(p["household"].id), "message_id": str(message.id), "channel": channel,
                                  "words": message.body, "english": english, "orders": row.orders,
                                  "order_digest": row.order_digest,
                                  "expires_on": row.expires_on.isoformat() if row.expires_on else None,
                                  "chase_days": row.chase_days})
    return event


async def answer_rows(session: AsyncSession, firm: Firm, row: TradeConsent) -> list[tuple[str, str]]:
    """What the card recording an answer adds about the request, where anything is on file."""
    sent = [e for e in (await _events(session, firm.id, [row.id])).get(row.id, []) if e.kind == "sent"]
    out = []
    if sent:
        out.append(("Request sent", f"{len(sent)} time(s), last on {firm_time.spoken(sent[-1].happened_on)} by {sent[-1].by_name}"))
    if row.expires_on:
        out.append(("Last day to answer", firm_time.spoken(row.expires_on)))
    return out


# -- The chase and the last day -------------------------------------------------------------------------------------------

async def _task(session: AsyncSession, firm: Firm, row: TradeConsent, title: str, detail: str, today: date) -> tuple:
    mandate, home = await _home(session, firm, row.mandate_id)
    adviser = await advisers.adviser_of(session, firm.id, home.id) if home else None
    name = mandate.name if mandate else "a mandate"
    task = tasks.new(firm.id, f"{home.name if home else name}: {title} ({name})"[:tasks.TITLE_MAX], household=home,
                     due_date=today, assignee=adviser, by=None)
    task.source, task.detail = TASK_SOURCE, detail
    session.add(task)
    await session.flush()
    return task


async def sweep(session: AsyncSession, firm: Firm) -> dict:
    """Close each request whose last day has passed, with one task, and give a task for a chase day that has passed. It
    sends nothing to a client, records no answer and places nothing. Run again it adds nothing."""
    today = firm_time.today(firm)
    waiting = (await session.execute(select(TradeConsent).where(
        TradeConsent.firm_id == firm.id, TradeConsent.status == "awaiting").order_by(TradeConsent.created_at))).scalars().all()
    expired = chased = 0
    for found in [w for w in waiting if w.expires_on or w.chase_days]:
        rec, row = await _locked(session, found.recommendation_id)
        if row is None or row.status != "awaiting" or rec is None or rec.status not in LIVE:
            continue
        events = (await _events(session, firm.id, [row.id])).get(row.id, [])
        sent = [e for e in events if e.kind == "sent"]
        asked = firm_time.today(firm, row.created_at) if row.created_at else today
        said = f"Sent {len(sent)} time(s), last on {firm_time.spoken(sent[-1].happened_on)}." if sent else "Not sent from Astra."
        if consent.lapsed(row, today):
            row.status = "expired"
            note = f"Nothing was placed: the client's consent request expired unanswered; its last day was {firm_time.spoken(row.expires_on)}."
            consent.stamp(rec, consent._state(row))
            rec.payload = {**(rec.payload or {}), "execution_result": {"executed": False, "note": note}}
            task = await _task(session, firm, row, "consent request expired unanswered",
                               f"{note} {said} Follow up with the client: a fresh run raises a new proposal and asks again. "
                               "Nothing was sent to the client by this.", today)
            session.add(ConsentRequestEvent(firm_id=firm.id, consent_id=row.id, kind="expired", happened_on=today,
                                            task_id=task.id, created_at=utcnow()))
            await ledger.append_entry(session, firm_id=firm.id, event_type="client_consent_expired", agent_key=rec.agent_key,
                                      run_id=rec.run_id, recommendation_id=rec.id, actor="system", content={
                                          "recommendation": rec.title, "last_day": row.expires_on.isoformat(),
                                          "orders": row.orders, "order_digest": row.order_digest, "task_id": str(task.id)})
            expired += 1
        elif row.chase_days:
            since = sent[0].happened_on if sent else asked
            done = max((e.chase_day or 0 for e in events if e.kind == "chased" and e.counted_from == since), default=0)
            due = [d for d in row.chase_days if done < d <= (today - since).days]
            if not due:
                continue
            day = max(due)      # one task however many days passed while nothing ran
            from_what = "the day it was first sent" if sent else "the day the answer was asked for"
            ends = (f"The last day to answer is {firm_time.spoken(row.expires_on)}." if row.expires_on
                    else "No last day to answer is stated.")
            task = await _task(session, firm, row, f"no answer to the consent request after {day} day(s)",
                               f"Chase day {day} of {_listed(row.chase_days)}, counted from {from_what}, "
                               f"{firm_time.spoken(since)}. {said} {ends} Nothing was sent to the client by the chase.", today)
            session.add(ConsentRequestEvent(firm_id=firm.id, consent_id=row.id, kind="chased", happened_on=today, chase_day=day,
                                            counted_from=since, task_id=task.id, created_at=utcnow()))
            chased += 1
        await session.flush()
    return {"expired": expired, "chased": chased}


# -- Reading --------------------------------------------------------------------------------------------------------------

async def overview(session: AsyncSession, firm: Firm, *, role, user_id: uuid.UUID | None,
                   household_id: uuid.UUID | None = None) -> dict:
    """Every consent request as this person may read it: an adviser sees their own households. Writes nothing."""
    from app.aurea_core import licences, model_governance as mg

    if UserRole(role) not in READERS:
        raise NotAllowed("Consent requests are read by the firm's advice, portfolio, compliance and operations staff.")
    today = firm_time.today(firm)
    pairs = (await session.execute(
        select(TradeConsent, Recommendation).join(Recommendation, Recommendation.id == TradeConsent.recommendation_id)
        .where(TradeConsent.firm_id == firm.id).order_by(TradeConsent.created_at.desc()))).all()
    mandates = {m.id: m for m in (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id))).scalars().all()}
    homes = await mg._households(session, firm.id, list(mandates.values()))
    held = await advisers.of_households(session, firm.id)
    names = {u.id: u.full_name for u in (await session.execute(select(User).where(User.firm_id == firm.id))).scalars().all()}
    scoped = UserRole(role) == UserRole.ADVISER
    kept = []
    for row, rec in pairs:
        home = homes.get(row.mandate_id)
        if household_id is not None and (home is None or home.id != household_id):
            continue
        if scoped and (home is None or held.get(home.id) != user_id):
            continue
        if row.status == "awaiting":
            state = "withdrawn" if rec.status not in LIVE else "expired" if consent.lapsed(row, today) else "awaiting"
        else:
            state = row.status
        kept.append((row, rec, home, state))
    kept.sort(key=lambda k: (STATES.index(k[3]), k[0].expires_on or date.max))     # newest first within these
    shown = kept[:LIMIT]
    events = await _events(session, firm.id, [k[0].id for k in shown])
    words: dict = {}
    ids = [e.message_id for es in events.values() for e in es if e.message_id]
    if ids and UserRole(role) in WORD_READERS:
        words = {m.id: m.body for m in (await session.execute(select(Message).where(
            Message.firm_id == firm.id, Message.id.in_(ids)))).scalars().all()}
    rows = []
    for row, rec, home, state in shown:
        mine = events.get(row.id, [])
        sent = [e for e in mine if e.kind == "sent"]
        chases = [e for e in mine if e.kind == "chased"]
        asked = firm_time.today(firm, row.created_at) if row.created_at else today
        since = sent[0].happened_on if sent else asked
        done = max((e.chase_day or 0 for e in chases if e.counted_from == since), default=0)
        ahead = next((d for d in row.chase_days or [] if d > done), None) if state == "awaiting" else None
        next_on = since + timedelta(days=ahead) if ahead else None
        if next_on and row.expires_on and next_on > row.expires_on:
            next_on = None
        mandate = mandates.get(row.mandate_id)
        rows.append({
            "consent_id": str(row.id), "recommendation_id": str(row.recommendation_id),
            "household_id": str(home.id) if home else None, "client": home.name if home else "No household",
            "mandate": mandate.name if mandate else rec.subject_label, "adviser": names.get(held.get(home.id) if home else None, "Unassigned"),
            "title": rec.title, "state": state, "closed": row.status == "expired", "asked_on": asked.isoformat(),
            "days": (today - asked).days,
            "orders": [{k: o.get(k) for k in ("side", "symbol", "quantity", "est_value")} for o in row.orders or []],
            "expires_on": row.expires_on.isoformat() if row.expires_on else None,
            "days_left": (row.expires_on - today).days if row.expires_on and state == "awaiting" else None,
            "chase_days": row.chase_days or [], "next_chase_on": next_on.isoformat() if next_on else None,
            "sends": [{"on": e.happened_on.isoformat(), "by": e.by_name, "channel": e.channel,
                       **({"words": words[e.message_id]} if e.message_id in words else {})} for e in sent],
            "chases": [{"day": e.chase_day, "on": e.happened_on.isoformat()} for e in chases],
            "answered_on": firm_time.today(firm, row.recorded_at).isoformat() if row.recorded_at else None,
            "channel": row.channel, "wants_changes": bool(row.wants_changes), "note": row.note, "simulated": bool(row.simulated)})
    counts = {s: sum(1 for k in kept if k[3] == s) for s in STATES}
    awaiting = [r for r in rows if r["state"] == "awaiting"]
    return {"applies": bool(licences.held(firm)), "as_of": today.isoformat(), "scope": "yours" if scoped else "firm",
            "household_id": str(household_id) if household_id else None, "counts": counts,
            "not_sent": sum(1 for r in awaiting if not r["sends"]), "no_last_day": sum(1 for r in awaiting if not r["expires_on"]),
            "requests": rows, "more": max(len(kept) - len(shown), 0), "total": len(kept), "note": NOT_CONNECTED}


def said(result: dict) -> str:
    """The requests in a few lines for the conversation."""
    if not result["applies"]:
        return "This firm has no licence on file that asks for a client's consent to a trade."
    if not result["total"]:
        return "No request for a client's consent is on record" + (" among your households." if result["scope"] == "yours" else ".")
    c = result["counts"]
    parts = [f"{result['total']} consent request(s): {c['awaiting']} awaiting an answer ({result['not_sent']} not sent from here, "
             f"{result['no_last_day']} with no last day stated), {c['expired']} expired unanswered, {c['declined']} declined, "
             f"{c['given']} consented, {c['withdrawn']} withdrawn."]
    day = lambda d: firm_time.spoken(date.fromisoformat(d))  # noqa: E731
    waiting = [f"{r['client']} ({r['mandate']}, asked {day(r['asked_on'])}, "
               + (f"last sent {day(r['sends'][-1]['on'])}" if r["sends"] else "not sent")
               + (f", last day {day(r['expires_on'])}" if r["expires_on"] else ", no last day")
               + f", adviser {r['adviser']})" for r in result["requests"] if r["state"] == "awaiting"]
    if waiting:
        parts.append("Awaiting: " + "; ".join(waiting[:15]) + (" and more." if len(waiting) > 15 else "."))
    parts.append("Nothing is sent to a client unless a person confirms the words.")
    return " ".join(parts)
