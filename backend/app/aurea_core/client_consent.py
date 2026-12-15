"""A client answers their own consent request, signed in as themself.

Until now every answer was typed in by staff from the evidence (aurea_core/consent.py), which stays. This is a second way, off
until compliance switches `client_portal_consent` on with a reason. It is a button on the client's page, never a conversation
tool, so clients still hold no state-changing tools.

A client answers only for an account in their own name: not a relative's, a trust's or an HUF's, which staff record from the
evidence. The answer carries the digest of the orders the client was shown, so it cannot land on orders that changed under
them. It goes through runtime.client_response like any other answer, so it executes once.

What a portal sign-in is worth as consent under a licence is for counsel; nothing here says it is enough.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import consent, firm_time, licences
from app.core import foundation
from app.models.consent import CLIENT_PORTAL, TradeConsent
from app.models.governance import Recommendation
from app.models.graph import Mandate
from app.models.identity import User
from app.models.portfolio import Instrument

SETTING = "client_portal_consent"
OFF = "Answering here is not switched on. Tell your adviser your answer and they will record it."


def on(firm) -> bool:
    return bool(foundation.policy(firm).get(SETTING))


async def _mine(session: AsyncSession, firm, user: User):
    """The requests on accounts in this person's own name, newest first."""
    if user.person_id is None:
        return []
    return (await session.execute(
        select(TradeConsent, Recommendation, Mandate)
        .join(Recommendation, Recommendation.id == TradeConsent.recommendation_id)
        .join(Mandate, Mandate.id == TradeConsent.mandate_id)
        .where(TradeConsent.firm_id == firm.id, Mandate.person_id == user.person_id, Mandate.entity_id.is_(None))
        .order_by(TradeConsent.created_at.desc()))).all()


async def waiting(session: AsyncSession, firm, user: User) -> dict:
    if not on(firm):
        return {"switched_on": False, "requests": [], "note": OFF}
    today = firm_time.today(firm)
    out = []
    for row, rec, mandate in await _mine(session, firm, user):
        if row.status != "awaiting" or consent.lapsed(row, today):
            continue
        orders = consent._final(rec).get("order_set") or []
        if consent.digest(orders) != row.order_digest:
            continue        # changed since it was asked: there is nothing the client can answer
        lines = []
        for o in row.orders or []:
            ins = await session.get(Instrument, uuid.UUID(str(o["instrument_id"])))
            lines.append({"side": o.get("side"), "symbol": o.get("symbol"), "name": ins.name if ins else o.get("symbol"),
                          "quantity": o.get("quantity"), "est_value": o.get("est_value")})
        out.append({"recommendation_id": str(rec.id), "account": mandate.name, "licence": licences.LICENCES[row.licence].name,
                    "currency": firm.base_currency, "orders": lines, "order_digest": row.order_digest,
                    "asked_on": row.created_at.date().isoformat() if row.created_at else None,
                    "answer_by": row.expires_on.isoformat() if row.expires_on else None})
    return {"switched_on": True, "requests": out,
            "note": "Only accounts in your own name are shown. For any other, speak to your adviser."}


async def check(session: AsyncSession, firm, user: User, recommendation_id: uuid.UUID, order_digest: str) -> Recommendation:
    """The proposal this person may answer, or why not. Writes nothing."""
    if not on(firm):
        raise consent.ConsentError(OFF)
    for row, rec, _ in await _mine(session, firm, user):
        if rec.id == recommendation_id:
            if order_digest != row.order_digest:
                raise consent.ConsentError("These are not the orders you were shown. Read the request again.")
            return rec
    raise LookupError("No consent request of yours with that number.")


def evidence(user: User) -> str:
    return f"Signed in to the client portal as {user.email} and answered on their own page"[:200]
