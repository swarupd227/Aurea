"""A new model version put to its followers as a consented campaign (B-437, India L200-3 sections 5 and 9).

The portfolio team opens a campaign for the approved version in force, with the last day of its window as they state it
(`decision_rights.CAMPAIGN_OPENERS`). Opening runs the rebalancer once for each mandate following the model, in a swap
mode: what the version replaced is proposed even inside the band (`scheme_lines.Plan.replacements`). Every run stops at
a proposal. A campaign places nothing, contacts nobody and changes no decision right, consent, licence or gate: each
proposal is decided, consented and placed exactly as any other (`runtime.decide`, `runtime.client_response`).

  - A mandate under an accepted IPS gets scheme changes only, against the IPS's class targets. Where the version moved a
    class weight the IPS does not state, the mandate is listed as needing a new IPS version, which only an adviser records.
  - A hold, missing paperwork, a KYC hold or an agreement that breaks a rule skips the mandate with the reason the
    approval would be refused with.
  - Where a client stands is never stored: it is read from the proposal, the consent on it and its orders.
  - One campaign per version. Opening it again runs only the followers that have no proposal that stands: nobody is
    proposed twice, and a decision or an answer is never asked again.
  - After the window closes, each client who has not finished becomes one task for their adviser (`chase`).
  - The opener may state the last day of the campaign's consent requests and their chase days (B-479,
    `consent_requests.py`). None stated means none: the window's end expires nothing. A request closed unanswered can be
    proposed again while the window is open and its last day has not passed.
  - No exchange rail is used: orders go to the firm's venue as for any rebalance.
  - The opener may state a minimum trade (B-480). None stated means none. Each trade under it is listed and left out, a
    sale the IPS or an exclusion requires excepted, and a follower with nothing at or over it is listed as such.
  - A campaign may be previewed and, once its window has ended, closed on a frozen report (`campaign_report.py`, B-480).

Where a campaign proposal is still open, any later rebalancing run of that mandate stays in swap mode (`for_run`), so
the one open proposal is brought up to date and no second one is raised.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import advisers, consent, consent_requests, firm_time, licences, markets, model_governance as mg
from app.core import decision_rights
from app.core.logging import get_logger
from app.models.consent import TradeConsent
from app.models.enums import AgentKey, MandateType, RecommendationStatus, UserRole
from app.models.governance import Recommendation
from app.models.graph import Household, Mandate
from app.models.identity import User
from app.models.model_campaign import ModelCampaign, ModelCampaignClose, ModelCampaignMember
from app.models.model_governance import ModelVersion
from app.models.portfolio import Instrument, ModelPortfolio
from app.models.tenant import Firm
from app.models.trading import Order
from app.provenance import ledger, policy as agent_policy

log = get_logger("aurea.model_campaign")

AGENT = AgentKey.DRIFT_REBALANCING
TRIGGER = "model_campaign"
TASK_SOURCE = "model_campaign"
ATTEMPTS = ("proposed", "skipped", "no_change")
REASON_MAX, NOTE_MAX = 500, 1000
# Who reads where each client stands: consents and advice are client files, which research does not read.
READERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE,
                     UserRole.BRANCH_LEADER, UserRole.ADMIN})
REFUSED_READ = ("A model-change campaign names each client's proposal and consent: it is read by advisers, paraplanners, the "
                "portfolio team, compliance and branch leaders.")
REFUSED_OPEN = "The portfolio team opens a model-change campaign. No other role does, an administrator included."

# Listed in this order: who has not finished first.
STATES = {"consent_awaited": "Awaiting the client's consent", "proposed": "Proposed, awaiting a decision",
          "approved": "Approved, not filled and booked in full", "skipped": "Not proposed", "not_proposed": "Joined after opening",
          "needs_new_ips": "Needs a new IPS", "under_minimum": "Every trade under the minimum",
          "expired": "Consent request expired unanswered",
          "declined": "Declined by the client", "dismissed": "Dismissed by the adviser",
          "withdrawn": "Withdrawn", "executed": "Executed", "no_change": "Nothing to change"}
UNFINISHED = ("proposed", "consent_awaited", "approved")           # a task once the window closes
PROPOSED_STATES = (*UNFINISHED, "executed", "expired", "declined", "dismissed")   # a withdrawn proposal counts nowhere
NO_RAIL = "Orders go to the firm's venue, as for any rebalance; no exchange order rail is used."


class CampaignError(ValueError):
    """This cannot be done with a campaign, with the reason."""


class NotAllowed(CampaignError):
    """This person may not do it."""


# -- What a version changed, and what that means for one mandate -------------------------------------------------------

def class_changes(approved: mg.Approved) -> dict[str, tuple[float, float]]:
    """The classes whose weight this version moved: (what it was, what it is)."""
    was, now = mg._by_class(approved.previous_lines), approved.class_weights()
    return {c: (was.get(c, 0.0), now.get(c, 0.0)) for c in sorted(set(was) | set(now))
            if abs(was.get(c, 0.0) - now.get(c, 0.0)) > 1e-6}


def new_ips_for(approved: mg.Approved, policy) -> list[dict]:
    """The class weights a mandate would get only through a new IPS version: those this version moved to something the
    accepted IPS does not state. Empty with no IPS, where the model's weights simply apply."""
    if policy is None:
        return []
    stated = {c: float(w) for c, w in (policy.targets or {}).items()}
    return [{"asset_class": c, "ips": round(stated.get(c, 0.0), 5), "version": round(now, 5)}
            for c, (_, now) in class_changes(approved).items() if abs(stated.get(c, 0.0) - now) > 1e-4]


def _shares(lines) -> dict:
    """Each scheme's share of its class in a set of lines."""
    whole = mg._by_class(lines)
    out: dict = {}
    for l in lines:
        if l.instrument_id and whole.get(l.asset_class):
            out[l.instrument_id] = out.get(l.instrument_id, 0.0) + l.target_weight / whole[l.asset_class]
    return out


async def _leaving(session: AsyncSession, firm: Firm, mandate: Mandate, approved: mg.Approved) -> list[str]:
    """The instruments of the schemes this version no longer names: the line or its substitute, in any plan of it."""
    from app.aurea_core import scheme_lines

    kept = {l.instrument_id for l in approved.lines if l.instrument_id}
    gone: set[uuid.UUID] = set()
    for l in approved.previous_lines:
        if l.instrument_id and l.instrument_id not in kept:
            gone |= {i for i in (l.instrument_id, l.substitute_id) if i and i not in kept}
    if not gone:
        return []
    instruments = list((await session.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all())
    by_id = {i.id: i for i in instruments}
    licence = licences.track_for(firm, mandate)
    out = set(gone)
    for i in gone:
        if i not in by_id:
            continue
        bought, _ = mg.plan_of_scheme(by_id[i], licence, instruments)
        if bought is not None:
            out.add(bought.id)
        out |= {o.id for o in instruments if scheme_lines._same_scheme(o, by_id[i])}
    return sorted(str(i) for i in out - kept)


# -- What a rebalancing run is told ------------------------------------------------------------------------------------

async def for_run(session: AsyncSession, firm: Firm, mandate: Mandate, approved: mg.Approved, policy, *, lines: list[dict],
                  asked: str | None = None, preview: dict | None = None) -> dict | None:
    """What a run of this mandate carries of a campaign, or None. `asked` is the campaign being opened; without it, the
    mandate is in swap mode only while the proposal a campaign gave it is still open. Marks on `lines` which schemes'
    share of their class the version cut. `preview` is a campaign not yet opened, read without writing (B-480)."""
    if preview is not None:
        row = SimpleNamespace(id=None, version_id=approved.version_id, version_label=approved.label,
                              window_end=None, min_trade=preview.get("minimum_trade"))
    elif asked:
        row = await session.get(ModelCampaign, uuid.UUID(str(asked)))
        if row is None or row.firm_id != firm.id or row.version_id != approved.version_id:
            return None
    else:
        row = await _holding(session, firm.id, mandate.id, approved.version_id)
        if row is None:
            return None
    before, now = _shares(approved.previous_lines), _shares(approved.lines)
    cut = {str(i) for i, share in now.items() if i in before and share < before[i] - 1e-6}
    for line in lines or []:
        line["reduced"] = bool(cut & set(line.get("family") or []))
    return {"campaign_id": str(row.id) if row.id else None, "model": approved.model_name, "label": row.version_label,
            "version_id": str(row.version_id), "window_ends": row.window_end.isoformat() if row.window_end else None,
            **({"minimum_trade": float(row.min_trade)} if row.min_trade else {}),
            # Class targets an IPS states do not move with a model, so no class of such a mandate is moved to the version's.
            "moved": [] if policy else sorted(class_changes(approved)), "needs_new_ips": new_ips_for(approved, policy),
            "leaving": await _leaving(session, firm, mandate, approved)}


async def _holding(session: AsyncSession, firm_id: uuid.UUID, mandate_id: uuid.UUID, version_id: uuid.UUID) -> ModelCampaign | None:
    """The campaign of this version that holds an open proposal for the mandate."""
    row = (await session.execute(select(ModelCampaign).where(
        ModelCampaign.firm_id == firm_id, ModelCampaign.version_id == version_id))).scalars().first()
    if row is None:
        return None
    rows = await _rows(session, row)
    attempt = _attempt(rows, mandate_id)
    if attempt is None or attempt.kind != "proposed":
        return None
    rec = _current((await _records(session, row, rows, [mandate_id])).get(mandate_id))
    return row if rec is not None and str(rec.status) == RecommendationStatus.PROPOSED else None


def words(campaign: dict) -> str:
    """What a proposal's summary says of the campaign it carries."""
    said = f"Model-change campaign for {campaign['model']} {campaign['label']}, window ends {campaign['window_ends']}."
    if campaign.get("needs_new_ips"):
        moved = ", ".join(f"{r['asset_class'].replace('_', ' ')} {r['ips']:.0%} in the IPS against {r['version']:.0%}"
                          for r in campaign["needs_new_ips"])
        said += f" Class weights stay as the accepted IPS states ({moved}): those need a new IPS version."
    return said


def stamp(campaign: dict) -> dict:
    """What the proposal's payload keeps."""
    return {k: campaign[k] for k in ("campaign_id", "model", "label", "version_id", "window_ends", "needs_new_ips",
                                     "minimum_trade") if k in campaign}


# -- Reading the record ------------------------------------------------------------------------------------------------

async def _rows(session: AsyncSession, campaign: ModelCampaign) -> list[ModelCampaignMember]:
    return list((await session.execute(select(ModelCampaignMember).where(ModelCampaignMember.campaign_id == campaign.id)
                                       .order_by(ModelCampaignMember.seq))).scalars().all())


def _attempt(rows, mandate_id: uuid.UUID) -> ModelCampaignMember | None:
    return next((r for r in reversed(rows) if r.mandate_id == mandate_id and r.kind in ATTEMPTS), None)


async def _records(session: AsyncSession, campaign: ModelCampaign, rows, mandate_ids) -> dict[uuid.UUID, list[Recommendation]]:
    """Each mandate's proposals of this campaign: those it was given, those stamped with it, and revisions of them."""
    if not mandate_ids:
        return {}
    found = (await session.execute(select(Recommendation).where(
        Recommendation.firm_id == campaign.firm_id, Recommendation.agent_key == AGENT,
        Recommendation.subject_type == "mandate", Recommendation.subject_id.in_(list(mandate_ids))))).scalars().all()
    linked = {str(r.recommendation_id) for r in rows if r.recommendation_id}
    mine = lambda rec: ((rec.payload or {}).get("campaign") or {}).get("campaign_id") == str(campaign.id)  # noqa: E731
    out: dict[uuid.UUID, list[Recommendation]] = {}
    for rec in found:
        if str(rec.id) in linked or mine(rec) or (rec.payload or {}).get("revised_from") in linked:
            out.setdefault(rec.subject_id, []).append(rec)
    return out


def _current(recs: list[Recommendation] | None) -> Recommendation | None:
    """The proposal that stands for a mandate: not one revised away, and not an expired one where another stands."""
    if not recs:
        return None
    revised = {(r.payload or {}).get("revised_from") for r in recs}
    alive = [r for r in recs if str(r.id) not in revised] or recs
    alive = [r for r in alive if str(r.status) != RecommendationStatus.EXPIRED] or alive
    return max(alive, key=lambda r: (str(r.status) == RecommendationStatus.PROPOSED, r.created_at, str(r.id)))


def _state_of(rec: Recommendation, answer: TradeConsent | None, filled: bool, superseded: bool) -> tuple[str, str | None]:
    status = str(rec.status)
    newer = "a newer version is approved, so nothing is placed on this proposal"
    if status in (RecommendationStatus.EXPIRED, RecommendationStatus.ROLLED_BACK):
        return "withdrawn", rec.decision_note
    if answer is not None and answer.status == "declined":
        note = answer.note or rec.decision_note
        return "declined", f"Wants changes: {note}" if answer.wants_changes else note
    if answer is not None and answer.status == "expired":
        return "expired", ((rec.payload or {}).get("execution_result") or {}).get("note")
    if status == RecommendationStatus.DISMISSED:
        if (rec.decision_note or "").startswith("Superseded by revision"):
            return "withdrawn", rec.decision_note
        return "dismissed", rec.decision_note
    if filled:
        return "executed", None
    if status == RecommendationStatus.PROPOSED:
        return ("withdrawn", newer) if superseded else ("proposed", None)
    if answer is not None and answer.status == "awaiting":
        return "consent_awaited", newer if superseded else None
    return "approved", ((rec.payload or {}).get("execution_result") or {}).get("note")


@dataclass
class _Facts:
    """What the members of a campaign are read from."""
    mandates: dict
    homes: dict
    advisers: dict
    names: dict


async def _facts(session: AsyncSession, firm_id: uuid.UUID) -> _Facts:
    mandates = {m.id: m for m in (await session.execute(select(Mandate).where(Mandate.firm_id == firm_id))).scalars().all()}
    homes = await mg._households(session, firm_id, list(mandates.values()))
    names = {u.id: u.full_name for u in (await session.execute(select(User).where(User.firm_id == firm_id))).scalars().all()}
    return _Facts(mandates, homes, await advisers.of_households(session, firm_id), names)


async def members(session: AsyncSession, firm: Firm, campaign: ModelCampaign, facts: _Facts | None = None) -> list[dict]:
    """Every mandate of a campaign once, with where it stands today: those recorded, and, while the version is in force,
    those that follow the model now."""
    from app.aurea_core import ips
    from app.aurea_core.construction_scoreboard import _filled
    from app.aurea_core.orders import booked, is_break

    facts = facts or await _facts(session, firm.id)
    approved = await mg.approved_version(session, firm_id=firm.id, version_id=campaign.version_id)
    stands = await mg.in_force(session, firm_id=firm.id, model_id=campaign.model_id)
    superseded = stands is None or stands.version_id != campaign.version_id
    following = {m.id for m in await mg.followers(session, firm_id=firm.id, model_id=campaign.model_id)}
    rows = await _rows(session, campaign)
    ids = [i for i in dict.fromkeys([*(r.mandate_id for r in rows), *(() if superseded else following)]) if i in facts.mandates]
    records = await _records(session, campaign, rows, ids)
    current = {i: _current(records.get(i)) for i in ids}
    rec_ids = [r.id for r in current.values() if r is not None]
    answers: dict = {}
    orders: dict[uuid.UUID, list[Order]] = {}
    if rec_ids:
        answers = {c.recommendation_id: c for c in (await session.execute(select(TradeConsent).where(
            TradeConsent.firm_id == firm.id, TradeConsent.recommendation_id.in_(rec_ids)))).scalars().all()}
        for o in (await session.execute(select(Order).where(
                Order.firm_id == firm.id, Order.recommendation_id.in_(rec_ids)))).scalars().all():
            orders.setdefault(o.recommendation_id, []).append(o)
    today = firm_time.today(firm)
    out = []
    for i in ids:
        mandate = facts.mandates[i]
        home = facts.homes.get(i)
        if home is not None and home.left_on:
            continue
        attempt = _attempt(rows, i)
        rec = current[i] if attempt is not None and attempt.kind == "proposed" else None
        held_ips = await ips.in_force(session, i)
        new_ips = new_ips_for(approved, held_ips) if approved else []
        answer = answers.get(rec.id) if rec is not None else None
        executed_on = None
        orders_n = broken = 0
        if rec is not None:
            final = rec.modified_payload or rec.payload or {}
            mine = orders.get(rec.id, [])
            lines = (answer.orders or []) if answer is not None else consent.order_lines(final.get("order_set") or [])
            filled = (answer is None or answer.status == "given") and str(rec.status) in (
                RecommendationStatus.APPROVED, RecommendationStatus.MODIFIED, RecommendationStatus.EXECUTED) and _filled(lines, mine)
            state, note = _state_of(rec, answer, filled, superseded)
            orders_n = len(final.get("order_set") or [])
            broken = sum(1 for o in mine if is_break(o))
            if broken and state != "executed":
                why = "; ".join(dict.fromkeys(o.rejected_reason for o in mine if is_break(o) and o.rejected_reason))
                note = f"Settlement break: {broken} order(s) filled at the venue and refused by the book. {why}".strip()
            if state == "executed":
                moments = [o.completed_at or o.settled_at or o.created_at for o in mine if booked(o)]
                executed_on = max(firm_time.today(firm, m) for m in moments if m) if any(moments) else None
        elif attempt is None:
            state, note = "not_proposed", None
        elif attempt.kind == "skipped":
            state, note = "skipped", attempt.reason
        elif attempt.kind == "no_change":
            state = "under_minimum" if attempt.skip_code == "under_minimum" else "needs_new_ips" if new_ips else "no_change"
            note = attempt.reason
        else:
            state, note = "withdrawn", "its proposal is no longer on file"
        # Past its last day and not yet closed by the worker: nothing can be recorded on it, so it reads as expired.
        if state == "consent_awaited" and answer is not None and consent.lapsed(answer, today):
            state, note = "expired", consent.lapsed_words(answer)
        again = bool(answer is not None and answer.status == "expired" and state == "expired"
                     and (campaign.consent_expires_on is None or today <= campaign.consent_expires_on))
        track = licences.track_for(firm, mandate)
        needs_consent = answer is not None or bool(track is not None and track.per_trade_consent and track.may_execute)
        asked = firm_time.today(firm, rec.created_at) if rec is not None and rec.created_at else None
        adviser = facts.advisers.get(home.id) if home else None
        out.append({
            "mandate_id": str(i), "mandate": mandate.name, "household_id": str(home.id) if home else None,
            "client": home.name if home else "No household", "adviser": facts.names.get(adviser, "Unassigned"),
            "state": state, "state_label": STATES[state], "note": note, "follows": i in following,
            "recommendation_id": str(rec.id) if rec is not None else None, "orders": orders_n,
            "proposed_on": asked.isoformat() if asked else None, "days": (today - asked).days if asked else None,
            "needs_consent": needs_consent, "consent": answer.status if answer is not None else None,
            "simulated": bool(answer is not None and answer.simulated),
            "wants_changes": bool(answer is not None and answer.wants_changes),
            "expires_on": answer.expires_on.isoformat() if answer is not None and answer.expires_on else None,
            "ask_again": again,                            # closed unanswered, and opening again may ask afresh
            "executed_on": executed_on.isoformat() if executed_on else None,
            "in_window": bool(state == "executed" and executed_on and executed_on <= campaign.window_end),
            "needs_new_ips": new_ips, "settlement_breaks": broken,
            "task_id": next((str(r.task_id) for r in rows if r.mandate_id == i and r.kind == "chased" and r.task_id), None)})
    order = list(STATES)
    out.sort(key=lambda m: (order.index(m["state"]), -(m["days"] or 0), m["client"], m["mandate"]))
    return out


def figures(rows: list[dict]) -> dict:
    """The campaign's measures over these members: executed within the window over proposed, and, of the proposals that
    needed the client's consent, those consented and executed within it."""
    def measure(of: list[dict]) -> dict:
        done = sum(1 for m in of if m["in_window"])
        return {"executed": done, "of": len(of), "rate_pct": round(100 * done / len(of), 1) if of else None}

    proposed = [m for m in rows if m["state"] in PROPOSED_STATES]
    return {"counts": {s: n for s in STATES if (n := sum(1 for m in rows if m["state"] == s))}, "members": len(rows),
            "completion": measure(proposed), "consent": measure([m for m in proposed if m["needs_consent"]]),
            "executed_late": sum(1 for m in proposed if m["state"] == "executed" and not m["in_window"]),
            "unfinished": sum(1 for m in rows if m["state"] in UNFINISHED),
            "needs_new_ips": sum(1 for m in rows if m["needs_new_ips"]), "tasks": sum(1 for m in rows if m["task_id"])}


async def closed(session: AsyncSession, campaign: ModelCampaign) -> ModelCampaignClose | None:
    """The report a campaign was closed on (B-480), if it has been."""
    return (await session.execute(select(ModelCampaignClose).where(
        ModelCampaignClose.campaign_id == campaign.id))).scalars().first()


async def _status(session: AsyncSession, firm: Firm, campaign: ModelCampaign) -> str:
    stands = await mg.in_force(session, firm_id=firm.id, model_id=campaign.model_id)
    if stands is None or stands.version_id != campaign.version_id:
        return "superseded"
    return "ended" if firm_time.today(firm) > campaign.window_end else "open"


async def view(session: AsyncSession, firm: Firm, campaign: ModelCampaign, *, role: UserRole | str,
               user_id: uuid.UUID | None, facts: _Facts | None = None) -> dict:
    """One campaign as this person may read it: an adviser sees their own households alone. Writes nothing."""
    if str(role) not in READERS:
        raise NotAllowed(REFUSED_READ)
    facts = facts or await _facts(session, firm.id)
    rows = await members(session, firm, campaign, facts)
    scoped = str(role) == UserRole.ADVISER
    if scoped:
        mine = {str(h) for h, u in facts.advisers.items() if u == user_id}
        rows = [m for m in rows if m["household_id"] in mine]
    approved = await mg.approved_version(session, firm_id=firm.id, version_id=campaign.version_id)
    model = await session.get(ModelPortfolio, campaign.model_id)
    done = await closed(session, campaign)
    from app.aurea_core import campaign_report

    return {
        "applies": True, "kind": "campaign", "campaign_id": str(campaign.id), "model_id": str(campaign.model_id),
        "model": model.name if model else "", "label": campaign.version_label, "version_id": str(campaign.version_id),
        "opened_on": campaign.opened_on.isoformat(), "window_ends": campaign.window_end.isoformat(),
        "days_left": (campaign.window_end - firm_time.today(firm)).days,
        "status": "closed" if done else await _status(session, firm, campaign),
        "minimum_trade": float(campaign.min_trade) if campaign.min_trade else None, "currency": firm.base_currency,
        "closed_on": done.closed_on.isoformat() if done else None,
        "close": campaign_report.scoped(done, facts.advisers, role=role, user_id=user_id) if done else None,
        "reason": campaign.reason, "opened_by": campaign.opened_by_name, "demonstration": campaign.demonstration,
        "consent_expires_on": campaign.consent_expires_on.isoformat() if campaign.consent_expires_on else None,
        "chase_days": campaign.chase_days or [],
        "scope": "yours" if scoped else "firm", "as_of": firm_time.today(firm).isoformat(),
        "class_changes": [{"asset_class": c, "from": a, "to": b} for c, (a, b) in class_changes(approved).items()] if approved else [],
        **figures(rows), "rows": rows, "note": NO_RAIL}


async def _campaigns(session: AsyncSession, firm_id: uuid.UUID) -> list[ModelCampaign]:
    return list((await session.execute(select(ModelCampaign).where(ModelCampaign.firm_id == firm_id)
                                       .order_by(ModelCampaign.opened_on.desc(), ModelCampaign.created_at.desc()))).scalars().all())


async def overview(session: AsyncSession, firm: Firm, *, role: UserRole | str, user_id: uuid.UUID | None) -> dict:
    """Every campaign with its figures, and the governed models whose version in force has none."""
    if str(role) not in READERS:
        raise NotAllowed(REFUSED_READ)
    facts = await _facts(session, firm.id)
    campaigns, have = [], set()
    for row in await _campaigns(session, firm.id):
        got = await view(session, firm, row, role=role, user_id=user_id, facts=facts)
        got.pop("rows")
        got.pop("close")
        campaigns.append(got)
        have.add(row.version_id)
    without = []
    for model in (await session.execute(select(ModelPortfolio).where(
            ModelPortfolio.firm_id == firm.id, ModelPortfolio.governed.is_(True), ModelPortfolio.retired_on.is_(None))
            .order_by(ModelPortfolio.name))).scalars().all():
        stands = await mg.in_force(session, firm_id=firm.id, model_id=model.id)
        if stands and stands.version_id not in have and not stands.retiring:
            without.append({"model_id": str(model.id), "model": model.name, "label": stands.label,
                            "approved_on": stands.approved_on.isoformat(),
                            "followers": len(await mg.followers(session, firm_id=firm.id, model_id=model.id))})
    return {"applies": True, "kind": "campaigns", "as_of": firm_time.today(firm).isoformat(),
            "campaigns": campaigns, "without": without, "note": NO_RAIL}


async def find(session: AsyncSession, firm: Firm, *, campaign=None, model=None) -> ModelCampaign:
    """A campaign by its id, or the latest one of a model."""
    if campaign:
        try:
            row = await session.get(ModelCampaign, uuid.UUID(str(campaign)))
        except ValueError:
            row = None
        if row is None or row.firm_id != firm.id:
            raise CampaignError("That campaign is not on this firm's books.")
        return row
    try:
        mp = await mg.find(session, firm_id=firm.id, ref=model)
    except mg.ModelError as exc:
        raise CampaignError(str(exc)) from None
    versions = {v.id: v.version for v in (await session.execute(select(ModelVersion).where(
        ModelVersion.firm_id == firm.id, ModelVersion.model_id == mp.id))).scalars().all()}
    mine = [c for c in await _campaigns(session, firm.id) if c.model_id == mp.id]
    if not mine:
        raise CampaignError(f"No campaign has been opened for {mp.name}.")
    return max(mine, key=lambda c: versions.get(c.version_id, 0))


def said(result: dict) -> str:
    """A campaign, or all of them, in a few lines for the conversation."""
    def one(c: dict) -> str:
        done, consented = c["completion"], c["consent"]
        counts = ", ".join(f"{STATES[s].lower()} {n}" for s, n in c["counts"].items()) or "no members"
        return (f"{c['model']} {c['label']}, {c['status']}, window ends {c['window_ends']}: {counts}. Executed within the window "
                f"{done['executed']} of {done['of']} proposed; of those needing consent, {consented['executed']} of {consented['of']}.")

    if result["kind"] == "campaigns":
        parts = [one(c) for c in result["campaigns"]] or ["No model-change campaign is on record."]
        if result["without"]:
            parts.append("Versions in force with no campaign: "
                         + ", ".join(f"{w['model']} {w['label']}" for w in result["without"]) + ".")
        return " ".join(parts)
    parts = [one(result)]
    if result.get("close"):
        from app.aurea_core import campaign_report

        parts.append(campaign_report.said_close(result["close"]))
    waiting = [f"{m['client']} ({STATES[m['state']].lower()}, adviser {m['adviser']})" for m in result["rows"] if m["state"] in UNFINISHED]
    if waiting:
        parts.append("Not finished: " + "; ".join(waiting[:20]) + (" and more." if len(waiting) > 20 else "."))
    skipped = [f"{m['mandate']}: {m['note']}" for m in result["rows"] if m["state"] == "skipped"]
    if skipped:
        parts.append("Not proposed: " + "; ".join(skipped[:10]))
    ips_rows = [m["mandate"] for m in result["rows"] if m["needs_new_ips"]]
    if ips_rows:
        parts.append(f"Need a new IPS version for the new class weights: {', '.join(ips_rows[:20])}.")
    return " ".join(parts)


# -- Opening ------------------------------------------------------------------------------------------------------------

async def _gate(session: AsyncSession, firm: Firm, mandate: Mandate) -> tuple[str, str] | None:
    """Why the rebalancer is not run for this mandate: its own hold, a consent already waiting, or a reason approving a
    rebalance for it would be refused."""
    from app.aurea_core import kyc_india, pms, pre_advice

    if mandate.exit_hold:
        return "hold", "On hold while its client leaves or an estate settles."
    if await consent.waiting_on_mandate(session, mandate.id):
        return "consent_waiting", "An approved proposal is waiting for the client's consent."
    asked = SimpleNamespace(agent_key=AGENT.value, subject_type="mandate", subject_id=mandate.id)
    for code, check in (("pre_advice", pre_advice.refusal), ("pms", pms.refusal), ("kyc", kyc_india.refusal)):
        why = await check(session, firm, asked)
        if why:
            return code, why
    return None


def _day(value) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        raise CampaignError("Give the last day of the window as YYYY-MM-DD.") from None


def parse_minimum(value) -> float | None:
    """A minimum trade as a person stated it, in the firm's currency. None stated means none: no amount is assumed."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        amount = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        raise CampaignError("Give the minimum trade as an amount in figures, such as 5000.") from None
    if not amount.is_finite() or not Decimal("0.01") <= amount < Decimal(10) ** 12:
        raise CampaignError("The minimum trade is an amount above zero. Leave it out for no minimum.")
    return float(round(amount, 2))


async def prepare(session: AsyncSession, firm: Firm, actor: User, *, model, window_ends=None, reason: str | None = None,
                  consent_expires_on=None, chase_days=None, minimum_trade=None) -> dict:
    """Everything opening would refuse, refused without writing, and what it would do with each follower."""
    from app.core import agent_runs

    if actor.role not in decision_rights.CAMPAIGN_OPENERS or not agent_runs.may_run(actor.role, AGENT):
        raise NotAllowed(REFUSED_OPEN)
    try:
        mp = await mg.find(session, firm_id=firm.id, ref=model)
    except mg.ModelError as exc:
        raise CampaignError(str(exc)) from None
    approved = await mg.in_force(session, firm_id=firm.id, model_id=mp.id)
    if approved is None:
        raise CampaignError(f"{mp.name} has no approved version in force. A campaign carries an approved version to its followers.")
    if approved.retiring or mp.retired_on:
        raise CampaignError(f"{mp.name} is {'retired' if mp.retired_on else 'retiring'}, so its followers are moved, not propagated to.")
    paused, why = await agent_policy.agent_paused(session, firm.id, AGENT)
    if paused:
        raise CampaignError(f"The rebalancer is paused and will not run: {why}")
    today = firm_time.today(firm)
    row = (await session.execute(select(ModelCampaign).where(
        ModelCampaign.firm_id == firm.id, ModelCampaign.version_id == approved.version_id))).scalars().first()
    said_reason = " ".join(str(reason or "").split())
    if len(said_reason) > REASON_MAX:
        raise CampaignError(f"Keep the reason to {REASON_MAX} characters.")
    if row is None:
        if window_ends in (None, ""):
            raise CampaignError("State the last day of the campaign window. None is assumed.")
        end = _day(window_ends)
        if end < today:
            raise CampaignError("The window cannot end in the past.")
        if len(said_reason) < 5:
            raise CampaignError("Say why the campaign is opened.")
    else:
        end = row.window_end
        if today > end:
            raise CampaignError(f"The campaign for {mp.name} {approved.label} closed on {firm_time.spoken(end)}. One campaign is "
                                "opened per version; a later change is a new version with its own.")
        if window_ends not in (None, "") and _day(window_ends) != end:
            raise CampaignError(f"The campaign for {mp.name} {approved.label} is open until {firm_time.spoken(end)}. Its window "
                                "is what completion is measured against, so it does not move.")
    asked_minimum = parse_minimum(minimum_trade)
    if row is None:
        minimum = asked_minimum
    else:
        minimum = float(row.min_trade) if row.min_trade else None
        if asked_minimum is not None and asked_minimum != minimum:
            raise CampaignError("The campaign's minimum trade was stated when it was opened and does not change. Leave "
                                "minimum_trade out.")
    try:
        if row is None:
            last, chase_on = consent_requests.check_terms(today, expires_on=consent_expires_on, chase_days=chase_days)
        else:
            last, chase_on = row.consent_expires_on, row.chase_days
            for asked, kept in ((consent_requests.parse_day(consent_expires_on, "consent_expires_on"), last),
                                (consent_requests.parse_chase(chase_days), chase_on)):
                if asked is not None and asked != kept:
                    raise CampaignError("The campaign's consent terms were stated when it was opened and do not change. Leave "
                                        "consent_expires_on and chase_days out.")
    except consent_requests.ConsentRequestError as exc:
        raise CampaignError(str(exc)) from None
    following = await mg.followers(session, firm_id=firm.id, model_id=mp.id)
    if not following:
        raise CampaignError(f"No active mandate follows {mp.name}, so there is nobody to propose it to.")
    facts = await _facts(session, firm.id)
    plan = await plan_followers(session, firm, approved, row, following, facts)
    if row is not None and not any(p["action"] == "run" or (p["action"] == "skip" and not p["recorded"]) for p in plan):
        raise CampaignError(f"Nothing to add to the campaign for {mp.name} {approved.label}: every follower already has its "
                            "proposal or answer, or is skipped for the reason on record. No proposal is raised twice.")
    return {"model": mp, "approved": approved, "campaign": row, "window_end": end, "reason": said_reason, "on": today,
            "plan": plan, "class_changes": class_changes(approved), "consent_expires_on": last, "chase_days": chase_on,
            "minimum_trade": minimum}


async def plan_followers(session: AsyncSession, firm: Firm, approved: mg.Approved, row: ModelCampaign | None, following,
                         facts: _Facts) -> list[dict]:
    """What opening would do with each of these followers: run the rebalancer, skip it with the reason, or keep what
    stands. Writes nothing."""
    from app.aurea_core import ips

    standing = {m["mandate_id"]: m for m in await members(session, firm, row, facts)} if row else {}
    rows = await _rows(session, row) if row else []
    plan = []
    for mandate in following:
        home = facts.homes.get(mandate.id)
        was = standing.get(str(mandate.id))
        attempt = _attempt(rows, mandate.id)
        item = {"mandate": mandate, "client": home.name if home else "No household",
                "needs_new_ips": new_ips_for(approved, await ips.in_force(session, mandate.id))}
        if attempt is not None and attempt.kind == "proposed" and was and was["state"] != "withdrawn" and not was["ask_again"]:
            plan.append({**item, "action": "keep", "why": was["state_label"]})
            continue
        gate = await _gate(session, firm, mandate)
        if gate:
            # A reason already on record is not recorded a second time.
            same = attempt is not None and attempt.kind == "skipped" and attempt.skip_code == gate[0]
            plan.append({**item, "action": "skip", "code": gate[0], "why": gate[1], "recorded": same})
        else:
            plan.append({**item, "action": "run", "why": None})
    return plan


def _add(session: AsyncSession, campaign: ModelCampaign, seq: int, mandate_id: uuid.UUID, kind: str, on: date, **what) -> int:
    if what.get("reason"):
        what["reason"] = what["reason"][:NOTE_MAX]
    session.add(ModelCampaignMember(firm_id=campaign.firm_id, campaign_id=campaign.id, mandate_id=mandate_id, seq=seq + 1,
                                    kind=kind, happened_on=on, **what))
    return seq + 1


async def _run(session: AsyncSession, firm: Firm, campaign: ModelCampaign, mandate: Mandate) -> tuple[str, dict]:
    """One mandate's rebalancing run in swap mode, held at a proposal. (member kind, what to record)."""
    from app.atlas import proposals, runtime
    from app.atlas.base import Subject

    try:
        async with session.begin_nested():
            run = await runtime.run_agent(
                session, firm=firm, agent_key=AGENT, subject=Subject("mandate", mandate.id, mandate.name), trigger=TRIGGER,
                mandate_type=MandateType(mandate.mandate_type), overrides={"campaign": str(campaign.id)}, require_human=True)
    except runtime.AgentPausedError as exc:
        return "skipped", {"skip_code": "paused", "reason": f"The rebalancer is paused: {exc}"}
    except Exception as exc:  # one mandate's failure is that mandate's, and is said
        log.exception("model_campaign_run_failed", mandate=str(mandate.id), error=str(exc))
        return "skipped", {"skip_code": "run_failed", "reason": "The rebalancer could not run for this mandate."}
    context = run.context or {}
    wanted = [uuid.UUID(i) for i in context.get("refreshed") or []]
    found = list((await session.execute(select(Recommendation).where(
        Recommendation.firm_id == firm.id, (Recommendation.run_id == run.id) | Recommendation.id.in_(wanted)))).scalars().all())
    if found:
        rec = found[0]
        # An earlier open rebalance of this mandate was worked to the version before: one open proposal per mandate.
        others = (await session.execute(select(Recommendation).where(
            Recommendation.firm_id == firm.id, Recommendation.agent_key == AGENT, Recommendation.subject_id == mandate.id,
            Recommendation.status == RecommendationStatus.PROPOSED, Recommendation.id != rec.id).with_for_update())).scalars().all()
        for old in others:
            await proposals.expire(session, old, run_id=run.id, reason=(
                f"Replaced by the proposal of the {campaign.version_label} model-change campaign ({rec.id})."))
        return "proposed", {"recommendation_id": rec.id}
    held = context.get("held_by_preference") or []
    if held:
        return "skipped", {"skip_code": "held", "reason": "Held by a person's recorded preference: "
                           + "; ".join(str(h.get("reason") or h.get("title") or "") for h in held)}
    sensed = context.get("sensed") or {}
    if not sensed.get("applicable"):
        return "skipped", {"skip_code": "not_applicable", "reason": sensed.get("reason") or "The rebalancer does not apply."}
    if small := context.get("campaign_dropped"):
        say = markets.money_for(firm)
        return "no_change", {"skip_code": "under_minimum", "reason": "Every trade is under the campaign's minimum trade: "
                             + "; ".join(f"{d['side']} {d['quantity']:.12g} {d['symbol']} ({say(d['value'])})" for d in small) + "."}
    outcome = context.get("campaign_outcome") or []
    if outcome:
        return "skipped", {"skip_code": "no_order", "reason": "No order could be raised: " + " ".join(outcome)}
    return "no_change", {"reason": "Nothing this version replaced is held, and no class it moved needs an order."}


async def open_campaign(session: AsyncSession, firm: Firm, actor: User, *, demonstration: bool = False, **terms) -> dict:
    """Open the campaign for the version in force, or add the followers that have no proposal to the open one."""
    first = await prepare(session, firm, actor, **terms)
    await mg._locked(session, first["model"])       # two openings never both run a mandate
    p = await prepare(session, firm, actor, **{**terms, "model": str(first["model"].id)})
    mp, approved, campaign = p["model"], p["approved"], p["campaign"]
    by = actor.full_name or actor.email
    opened = campaign is None
    if opened:
        campaign = ModelCampaign(
            firm_id=firm.id, model_id=mp.id, version_id=approved.version_id, version_label=approved.label, opened_on=p["on"],
            window_end=p["window_end"], reason=p["reason"], opened_by=actor.id, opened_by_name=by,
            consent_expires_on=p["consent_expires_on"], chase_days=p["chase_days"], min_trade=p["minimum_trade"],
            demonstration=demonstration or approved.demonstration)
        session.add(campaign)
        await session.flush()
    rows = await _rows(session, campaign)
    seq = rows[-1].seq if rows else 0
    done = {"proposed": 0, "skipped": 0, "no_change": 0, "kept": 0}
    for item in p["plan"]:
        mandate = item["mandate"]
        if item["action"] == "keep" or (item["action"] == "skip" and item["recorded"]):
            done["kept"] += 1
            continue
        if item["action"] == "skip":
            kind, what = "skipped", {"skip_code": item["code"], "reason": item["why"]}
        else:
            kind, what = await _run(session, firm, campaign, mandate)
        was = _attempt(rows, mandate.id)
        if was is not None and kind != "proposed" and (was.kind, was.skip_code, was.reason) == (
                kind, what.get("skip_code"), (what.get("reason") or "")[:NOTE_MAX] or None):
            done["kept"] += 1      # the same outcome is not recorded twice
            continue
        seq = _add(session, campaign, seq, mandate.id, kind, p["on"], **what)
        done[kind] += 1
        await session.flush()
    from app.aurea_core.platform_admin import audit

    content = {"campaign_id": str(campaign.id), "model": mp.name, "version": approved.label, "window_ends": campaign.window_end.isoformat(),
               "reason": p["reason"] or campaign.reason, **done,
               "consent_expires_on": campaign.consent_expires_on.isoformat() if campaign.consent_expires_on else None,
               "chase_days": campaign.chase_days,
               "minimum_trade": float(campaign.min_trade) if campaign.min_trade else None}
    audit(session, firm.id, actor, "model_campaign.opened" if opened else "model_campaign.extended", subject=mp.name, detail=content)
    await ledger.append_entry(session, firm_id=firm.id, event_type="model_campaign_opened", actor=by, content=content)
    await session.flush()
    return {"campaign": campaign, "opened": opened, **done}


# -- After the window ---------------------------------------------------------------------------------------------------

async def chase(session: AsyncSession, firm: Firm, only: uuid.UUID | None = None) -> dict:
    """One task for the recorded adviser for each client who has not finished once a window has closed, once per client and
    campaign. It writes the task and the record of it: nothing is sent to a client, decided or placed."""
    from app.aurea_core import tasks

    today = firm_time.today(firm)
    raised = 0
    due = [c for c in await _campaigns(session, firm.id) if c.window_end < today and only in (None, c.id)]
    if not due:
        return {"raised": 0}
    facts = await _facts(session, firm.id)
    for campaign in due:
        await session.execute(select(ModelCampaign).where(ModelCampaign.id == campaign.id).with_for_update())
        model = await session.get(ModelPortfolio, campaign.model_id)
        rows = await _rows(session, campaign)
        chased = {r.mandate_id for r in rows if r.kind == "chased"}
        seq = rows[-1].seq if rows else 0
        for m in await members(session, firm, campaign, facts):
            mandate_id = uuid.UUID(m["mandate_id"])
            if m["state"] not in UNFINISHED or mandate_id in chased:
                continue
            home = await session.get(Household, uuid.UUID(m["household_id"])) if m["household_id"] else None
            adviser = await advisers.adviser_of(session, firm.id, home.id) if home else None
            named = f"{model.name if model else 'Model'} {campaign.version_label}"
            task = tasks.new(firm.id, f"{m['client']}: {named} not completed by {firm_time.spoken(campaign.window_end)}"[:tasks.TITLE_MAX],
                             household=home, due_date=today, assignee=adviser, by=campaign.opened_by)
            task.source = TASK_SOURCE
            task.detail = (f"{m['mandate']}: {STATES[m['state']].lower()}. The model-change campaign's window has closed. Nothing "
                           "was sent to the client by the campaign.")
            session.add(task)
            await session.flush()
            seq = _add(session, campaign, seq, mandate_id, "chased", today, task_id=task.id,
                       recommendation_id=uuid.UUID(m["recommendation_id"]) if m["recommendation_id"] else None,
                       reason=STATES[m["state"]])
            raised += 1
    await session.flush()
    return {"raised": raised}
