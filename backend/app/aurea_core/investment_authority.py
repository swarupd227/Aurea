"""A New Zealand DIMS mandate's investment authority: the limits a client wrote down, and the book read against them
(B-728).

The authority is the client's written permission to manage their holdings. Section 437 of the FMC Act 2013 makes it
cover the nature or type of investments and the limits on the proportion of each asset type; where there are no
limits, or they can change without the investor's written consent, the document must say so. A person records it from
the document: the asset types allowed (as asset classes), a lowest and highest share for a class, and what the document
says about having no limits and about change without consent. Added and never edited: a change is a new version, and
the highest version is in force. Nothing here works a limit out, and no authority on file does not mean none was
granted.

The rebalancer and a direct order work inside it. Orders are read as a set against the book they would leave
(`ips.book_after`, the weights the IPS reads): a purchase into a type the authority does not allow, and a class taken
past its limit or further past it, are refused. A break the orders leave no worse is the monitor's to raise
(`dims_limits.py`), so a sale that helps is not stopped by what it is helping. `act()` asks again and places nothing if
a newer version has been recorded since the proposal. Cash is not an investment type; a limit recorded for cash is read
like any other.

It is read only for a mandate on the DIMS track (`licences.NZ_DIMS`). On the advice track the client answers every
trade, and an authority to manage is not what the service rests on.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, ips, law_figures, licences
from app.aurea_core.valuation import latest_prices
from app.core.db import utcnow
from app.models.enums import AssetClass, UserRole
from app.models.graph import Mandate
from app.models.identity import AuditEvent
from app.models.nz_dims import InvestmentAuthority
from app.models.portfolio import Instrument
from app.models.tenant import Firm

RECORDERS = frozenset({UserRole.ADVISER, UserRole.PORTFOLIO_TEAM})
REFUSED_ROLE = "An adviser or the portfolio team records an investment authority, from the document the client signed."
CLASSES = tuple(c.value for c in AssetClass)
CASH = AssetClass.CASH.value
SOURCE_KEY = "nz_dims_investment_authority"
EPS = 1e-9
# How much further past a limit a price may carry a set between its proposal and its approval before it is refused.
WORSE_BY = 0.01
SHOWN_VERSIONS = 5


class AuthorityError(ValueError):
    """An authority that cannot be recorded, with the reason."""


def applies(firm, mandate: Mandate | None) -> bool:
    track = licences.track_for(firm, mandate) if mandate is not None else None
    return track is not None and track.key == licences.NZ_DIMS


async def in_force(session: AsyncSession, mandate_id: uuid.UUID) -> InvestmentAuthority | None:
    return (await session.execute(select(InvestmentAuthority).where(InvestmentAuthority.mandate_id == mandate_id)
                                  .order_by(InvestmentAuthority.version.desc()).limit(1))).scalars().first()


def view(a: InvestmentAuthority) -> dict:
    limits = {c: {"min": (v or {}).get("min"), "max": (v or {}).get("max")} for c, v in (a.limits or {}).items()}
    return {"id": str(a.id), "version": a.version, "granted_on": a.granted_on.isoformat(), "document": a.document,
            "investment_types": list(a.investment_types or []), "limits": limits, "states_no_limits": bool(a.states_no_limits),
            "changeable_without_consent": bool(a.changeable_without_consent), "reason": a.reason, "recorded_by": a.recorded_by,
            "recorded_by_role": a.recorded_by_role}


def stamp(a: InvestmentAuthority | None) -> dict | None:
    """What a proposal carries, so approving it can tell whether the authority has changed since."""
    return {"id": str(a.id), "version": a.version, "granted_on": a.granted_on.isoformat()} if a else None


async def moved_on(session: AsyncSession, mandate: Mandate, stamped: dict | None) -> InvestmentAuthority | None:
    """The authority now in force, if it is not the one a proposal was sized to."""
    now = await in_force(session, mandate.id)
    return now if (str(now.id) if now else None) != (stamped or {}).get("id") else None


def findings_of(terms: dict, weights: dict[str, float]) -> list[dict]:
    """Every limit the book is outside, each with how far. Pure. `weights` are shares of the mandate by asset class,
    cash included."""
    found = []
    allowed = terms.get("investment_types") or []
    if allowed:
        for cls, w in sorted(weights.items()):
            if cls != CASH and w > EPS and cls not in allowed:
                found.append({"term": f"type:{cls}", "kind": "type", "asset_class": cls, "weight": w, "excess": w})
    for cls, lim in sorted((terms.get("limits") or {}).items()):
        w = float(weights.get(cls, 0.0))
        low, high = lim.get("min"), lim.get("max")
        if high is not None and w > float(high) + EPS:
            found.append({"term": f"proportion:{cls}", "kind": "proportion", "asset_class": cls, "weight": w, "low": low,
                          "high": high, "excess": w - float(high)})
        elif low is not None and w < float(low) - EPS:
            found.append({"term": f"proportion:{cls}", "kind": "proportion", "asset_class": cls, "weight": w, "low": low,
                          "high": high, "excess": float(low) - w})
    return found


def words(f: dict) -> str:
    cls = f["asset_class"].replace("_", " ")
    if f["kind"] == "type":
        return f"{cls} at {f['weight']:.1%}, a type the authority does not allow"
    if f.get("high") is not None and f["weight"] > float(f["high"]):
        return f"{cls} {f['weight']:.1%} against a highest share of {float(f['high']):.1%}"
    return f"{cls} {f['weight']:.1%} against a lowest share of {float(f['low']):.1%}"


def said(f: dict, version: int) -> str:
    cls = f["asset_class"].replace("_", " ").capitalize()
    v = f"investment authority version {version}"
    if f["kind"] == "type":
        return f"{cls} is not a type of investment the {v} allows."
    if f.get("high") is not None and f["weight"] > float(f["high"]):
        return f"{cls} would be {f['weight']:.1%} of this mandate, over the {float(f['high']):.1%} limit in the {v}."
    return f"{cls} would be {f['weight']:.1%} of this mandate, under the {float(f['low']):.1%} limit in the {v}."


async def _with_instruments(session: AsyncSession, firm: Firm, orders: list[dict]) -> list[dict]:
    """Orders carrying their instrument, as `ips.book_after` reads them. One with no instrument of this firm is left out."""
    missing = [uuid.UUID(str(o["instrument_id"])) for o in orders if o.get("instrument") is None and o.get("instrument_id")]
    found = {str(i.id): i for i in (await session.execute(select(Instrument).where(
        Instrument.firm_id == firm.id, Instrument.id.in_(missing)))).scalars().all()} if missing else {}
    out = []
    for o in orders:
        inst = o.get("instrument") or found.get(str(o.get("instrument_id")))
        if inst is not None:
            out.append({**o, "instrument": inst})
    return out


async def orders_against(session: AsyncSession, mandate: Mandate, *, firm: Firm, orders: list[dict],
                         slack: float = 0.0) -> tuple[InvestmentAuthority | None, list[dict]]:
    """The authority in force for a DIMS mandate, and the limits these orders would break or break further. A break the
    orders leave no worse is the monitor's. Writes nothing."""
    if not applies(firm, mandate):
        return None, []
    authority = await in_force(session, mandate.id)
    if authority is None:
        return None, []
    terms = view(authority)
    book = await ips.book_after(session, mandate, firm=firm, orders=await _with_instruments(session, firm, orders))
    if book["total"] <= 0:
        return authority, []
    was = {f["term"]: f["excess"] for f in findings_of(terms, book["weights_before"])}
    return authority, [f for f in findings_of(terms, book["weights_after"]) if f["excess"] > was.get(f["term"], 0.0) + slack + EPS]


async def order_refusals(session: AsyncSession, firm: Firm, mandate: Mandate, orders: list[dict], *, slack: float = 0.0) -> list[str]:
    """Why these orders may not be placed against the investment authority, as sentences. Empty where none applies."""
    authority, found = await orders_against(session, mandate, firm=firm, orders=orders, slack=slack)
    return [said(f, authority.version) for f in found] if authority else []


async def book_findings(session: AsyncSession, firm: Firm, mandate: Mandate, prices: dict | None = None) -> dict:
    """The mandate's book as it stands against the authority in force: {"authority", "findings", "weights", "price_source"}.
    Writes nothing. An empty book is not assessed."""
    authority = await in_force(session, mandate.id)
    if authority is None:
        return {"authority": None, "findings": [], "weights": {}, "price_source": None, "assessed": False}
    book = await ips._book(session, mandate, [], prices if prices is not None else await latest_prices(session, firm.id))
    if book["total"] <= 0:
        return {"authority": authority, "findings": [], "weights": {}, "price_source": None, "assessed": False}
    return {"authority": authority, "findings": findings_of(view(authority), book["weights"]), "weights": book["weights"],
            "price_source": "synthetic" if book["synthetic"] else "real", "assessed": True}


async def for_mandate(session: AsyncSession, firm: Firm, mandate: Mandate) -> dict:
    """One mandate's authority, its earlier versions and the book against it, for a card."""
    today = firm_time.today(firm)
    rows = (await session.execute(select(InvestmentAuthority).where(InvestmentAuthority.mandate_id == mandate.id)
                                  .order_by(InvestmentAuthority.version.desc()))).scalars().all()
    read = await book_findings(session, firm, mandate)
    return {"mandate_id": str(mandate.id), "mandate": mandate.name, "applies": applies(firm, mandate), "as_of": today.isoformat(),
            "authority": view(rows[0]) if rows else None,
            "versions": [{"version": r.version, "granted_on": r.granted_on.isoformat(), "document": r.document, "reason": r.reason,
                          "recorded_by": r.recorded_by} for r in rows[:SHOWN_VERSIONS]],
            "assessed": read["assessed"], "weights": read["weights"], "price_source": read["price_source"],
            "findings": read["findings"], "source": law_figures.get(SOURCE_KEY, today).source}


# ── Recording one, from the document ─────────────────────────────────────────────────────────────────────────────────

def _share(value, what: str) -> float | None:
    if value in (None, ""):
        return None
    try:
        x = float(value)
    except (TypeError, ValueError):
        raise AuthorityError(f"{what} is a share between 0 and 1 (0.6 for 60%).")
    if not 0.0 <= x <= 1.0:
        raise AuthorityError(f"{what} is a share between 0 and 1 (0.6 for 60%).")
    return round(x, 4)


def _limits(given) -> dict:
    if given in (None, "", {}):
        return {}
    if isinstance(given, list):       # [{asset_class, min, max}], as a model tends to hand a table over
        given = {str((row or {}).get("asset_class") or "").strip().lower(): row for row in given}
    if not isinstance(given, dict):
        raise AuthorityError("Give the limits by asset class: {asset_class: {min, max}}.")
    out = {}
    for cls, lim in given.items():
        key = str(cls).strip().lower()
        if key not in CLASSES:
            raise AuthorityError(f"'{cls}' is not an asset class here. Use one of {', '.join(CLASSES)}.")
        lim = lim if isinstance(lim, dict) else {}
        low = _share(lim.get("min"), f"The lowest share of {key}")
        high = _share(lim.get("max"), f"The highest share of {key}")
        if low is None and high is None:
            raise AuthorityError(f"Give a lowest or a highest share for {key}, as the authority states it.")
        if low is not None and high is not None and low > high:
            raise AuthorityError(f"The lowest share of {key} is above its highest.")
        out[key] = {"min": low, "max": high}
    if sum(v["min"] or 0.0 for v in out.values()) > 1.0 + EPS:
        raise AuthorityError("The lowest shares add up to more than the whole mandate.")
    return out


def _flag(value) -> bool:
    return value is True or str(value).strip().lower() in ("true", "yes")


async def prepare_record(session: AsyncSession, firm: Firm, role, *, mandate_id=None, granted_on=None, document: str | None = None,
                         investment_types=None, limits=None, states_no_limits=None, changeable_without_consent=None,
                         reason: str | None = None) -> dict:
    """Every check `record` makes, with nothing written."""
    if not any(l.key == licences.NZ_DIMS for l in licences.held(firm)):
        raise AuthorityError("An investment authority is recorded for a New Zealand firm that holds a DIMS licence.")
    if role not in RECORDERS:
        raise AuthorityError(REFUSED_ROLE)
    try:
        mid = mandate_id if isinstance(mandate_id, uuid.UUID) else uuid.UUID(str(mandate_id))
    except ValueError:
        raise AuthorityError("Give the mandate.")
    mandate = await session.get(Mandate, mid)
    if mandate is None or mandate.firm_id != firm.id:
        raise AuthorityError("Mandate not found.")
    if not mandate.is_active:
        raise AuthorityError("This mandate is not active.")
    today = firm_time.today(firm)
    try:
        day = granted_on if isinstance(granted_on, date) else date.fromisoformat(str(granted_on or "").strip())
    except ValueError:
        raise AuthorityError("Give the day the client granted the authority, as YYYY-MM-DD.")
    if day > today:
        raise AuthorityError("The authority's day cannot be in the future.")
    doc = " ".join((document or "").split())
    if len(doc) < 5:
        raise AuthorityError("Name the signed authority and where it is filed.")
    if len(doc) > 300:
        raise AuthorityError("Name the document in 300 characters or fewer.")
    types = list(dict.fromkeys(str(t).strip().lower() for t in (investment_types or []) if str(t).strip()))
    if bad := [t for t in types if t not in CLASSES or t == CASH]:
        raise AuthorityError(f"'{bad[0]}' is not an investment type here. Use one of {', '.join(c for c in CLASSES if c != CASH)}.")
    bounds = _limits(limits)
    no_limits = _flag(states_no_limits)
    if no_limits and (types or bounds):
        raise AuthorityError("An authority recorded as stating no limits carries none. Leave the types and limits out, or record the limits it states.")
    if not no_limits and not types and not bounds:
        raise AuthorityError("Give the types of investment and the limits the authority states. If the document says there are no "
                             "limits, record that it says so (states_no_limits).")
    if types and (outside := [c for c, v in bounds.items() if c != CASH and c not in types and (v["min"] or 0) > 0]):
        raise AuthorityError(f"{outside[0].replace('_', ' ')} has a lowest share but is not among the types allowed.")
    why = " ".join((reason or "").split()) or None
    before = await in_force(session, mandate.id)
    terms = {"granted_on": day, "document": doc, "investment_types": types, "limits": bounds, "states_no_limits": no_limits,
             "changeable_without_consent": _flag(changeable_without_consent)}
    if before is not None:
        if why is None:
            raise AuthorityError("An authority is already on record for this mandate: say why this one replaces it.")
        was = view(before)
        if all(str(was[k]) == (terms[k].isoformat() if k == "granted_on" else str(terms[k])) for k in terms):
            raise AuthorityError("Nothing changes: this authority is already on file.")
    return {"mandate": mandate, **terms, "reason": why, "before": before, "on_dims_track": applies(firm, mandate)}


async def record(session: AsyncSession, firm: Firm, role, *, by: str, actor=None, **terms) -> dict:
    p = await prepare_record(session, firm, role, **terms)
    mandate = p["mandate"]
    # Under a lock on the mandate, so two recordings cannot take the same version.
    await session.execute(select(Mandate.id).where(Mandate.id == mandate.id).with_for_update())
    version = ((await session.execute(select(func.max(InvestmentAuthority.version)).where(
        InvestmentAuthority.mandate_id == mandate.id))).scalar() or 0) + 1
    row = InvestmentAuthority(created_at=utcnow(), firm_id=firm.id, mandate_id=mandate.id, version=version, granted_on=p["granted_on"],
                              document=p["document"], investment_types=p["investment_types"], limits=p["limits"],
                              states_no_limits=p["states_no_limits"], changeable_without_consent=p["changeable_without_consent"],
                              reason=p["reason"], recorded_by=by, recorded_by_role=str(getattr(role, "value", role)))
    session.add(row)
    session.add(AuditEvent(firm_id=firm.id, actor_id=getattr(actor, "id", None), actor_email=getattr(actor, "email", None) or by,
                           event_type="investment_authority.recorded", subject=mandate.name[:200],
                           detail={"mandate_id": str(mandate.id), "version": version, "granted_on": row.granted_on.isoformat(),
                                   "document": row.document, "investment_types": row.investment_types, "limits": row.limits,
                                   "states_no_limits": row.states_no_limits,
                                   "changeable_without_consent": row.changeable_without_consent, "reason": row.reason}))
    await session.flush()
    return await for_mandate(session, firm, mandate)
