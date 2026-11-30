"""What a client report rests on (B-499): the day its figures were taken, the prices under the holdings, that its
projections are estimates, and the firm's own disclosure words.

The prices are read as a bill reads them (billing._valuations, the same age limits): a synthetic price, a stated
valuation, a holding with no price and a price past its limit are each named, in the report's words and as chips beside
it. Nothing is valued again, and no price is worked out. The disclosure words are what compliance recorded (the agent
control `report_disclosure`, with a reason on the audit log); where none is recorded the report says so, and no legal
text is written for the firm.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import billing
from app.core import foundation
from app.models.portfolio import Instrument

DISCLOSURE_KEY = "report_disclosure"
BASIS_HEADING = "What these figures rest on"
DISCLOSURE_HEADING = "Disclosures"
SOURCES = {"firm": "set by the firm", "market": "suggested for the market", "platform": "the platform's defaults"}
REDRAFT_BASIS = ("This draft was written before a report stated what its figures rest on (the day, the prices under them "
                 "and that projections are estimates). Redraft the report.")
REDRAFT_WORDS = ("The firm's disclosure words are not the ones in this draft (recorded or changed since it was written). "
                 "Redraft it.")


async def prices(session: AsyncSession, firm_id: uuid.UUID, account_ids: list, today: date) -> dict:
    """The prices under these accounts' holdings, judged on `today`."""
    ids = [a if isinstance(a, uuid.UUID) else uuid.UUID(str(a)) for a in account_ids]
    valued = (await billing._valuations(session, firm_id, ids)).values()
    priced = {p for v in valued for p in v["priced"]}                       # (symbol, price date, limit in days)
    synthetic = sorted({s for v in valued for s in v["synthetic"]})
    declared = sorted({s for v in valued for s in v["declared"]})
    unpriced = sorted({s for v in valued for s in v["unpriced"]})
    stale = sorted(({"symbol": s, "as_of": d.isoformat()} for s, d, limit in priced if (today - d).days > limit),
                   key=lambda x: x["symbol"])
    dates = sorted(d for _, d, _ in priced)
    flagged = {*synthetic, *declared, *unpriced, *(x["symbol"] for x in stale)}
    names = dict((await session.execute(select(Instrument.symbol, Instrument.name).where(
        Instrument.firm_id == firm_id, Instrument.symbol.in_(sorted(flagged))))).all()) if flagged else {}
    return {"valued_on": today.isoformat(), "instruments": len({s for s, _, _ in priced} | set(unpriced)),
            "price_from": dates[0].isoformat() if dates else None, "price_to": dates[-1].isoformat() if dates else None,
            "synthetic": synthetic, "declared": declared, "unpriced": unpriced, "stale": stale, "names": names}


def words(basis: dict, *, dated: bool = True) -> str:
    """The price basis as a client reads it. `dated` off where the day is already said beside it."""
    named = (lambda s: f"{basis['names'][s]} ({s})" if (basis.get("names") or {}).get(s) not in (None, "", s) else s)
    n = basis["instruments"]
    out = [f"Figures taken on {basis['valued_on']}."] if dated else []
    if not n:
        out.append("No priced holding is on file; cash is the balance on file.")
    else:
        if basis["price_from"]:
            span = (f"dated {basis['price_to']}" if basis["price_from"] == basis["price_to"]
                    else f"dated {basis['price_from']} to {basis['price_to']}")
            out.append(f"{n} holding(s), on the latest prices on file, {span}; cash is the balance on file.")
        if basis["synthetic"]:
            out.append("Synthetic price, which is not a market price, so figures resting on it are not market values: "
                       + ", ".join(map(named, basis["synthetic"])) + ".")
        if basis["declared"]:
            out.append("Stated valuation from a document, not a market price: " + ", ".join(map(named, basis["declared"])) + ".")
        if basis["unpriced"]:
            out.append("No price on file, carried at the recorded amount: " + ", ".join(map(named, basis["unpriced"])) + ".")
        if basis["stale"]:
            out.append("Price older than its age limit: "
                       + ", ".join(f"{named(x['symbol'])}, dated {x['as_of']}" for x in basis["stale"]) + ".")
    return " ".join(out)


def estimate_words(version, source: str, *, what: str = "Goal likelihoods, scenario results and value-at-risk") -> str:
    on = f"assumptions version {version}, " if version is not None else "assumptions "
    return f"{what} are estimates on {on}{SOURCES.get(source, source)}. They are not a forecast."


def disclosure(firm) -> dict:
    """The firm's recorded disclosure words, or that none are recorded."""
    said = str(foundation.policy(firm).get(DISCLOSURE_KEY) or "").strip()
    return {"recorded": bool(said), "words": said or None}


def none_recorded(firm) -> str:
    return f"{firm.name} has recorded no disclosure wording for its reports."


def disclosure_section(firm, said: dict) -> dict:
    return {"heading": DISCLOSURE_HEADING, "body": said["words"] or none_recorded(firm)}


def release_refusal(firm, data: dict | None) -> str | None:
    """Why a draft may not go to its client for want of what it rests on, or None. Read only on a draft one of the
    report agents wrote: a portfolio review carries its allocation, a plan summary its kind."""
    data = data or {}
    summary = data.get("kind") == "plan_summary"
    if not summary and "allocation" not in data:
        return None
    if not summary and "price_basis" not in data:
        return REDRAFT_BASIS
    held = data.get("disclosure")
    if held is None or held.get("words") != disclosure(firm)["words"]:
        return REDRAFT_WORDS
    return None


def summary(data: dict | None) -> dict:
    """What a list shows beside a report: its price basis and whether it carries the firm's words. Nulls where the
    report does not say (written before it did, or recorded another way)."""
    data = data or {}
    return {"price_basis": data.get("price_basis"),
            "disclosure_recorded": (data.get("disclosure") or {}).get("recorded") if "disclosure" in data else None}


def card_rows(data: dict | None) -> list[tuple[str, str]]:
    """The rows the Confirm card of a publication adds."""
    data = data or {}
    out: list[tuple[str, str]] = []
    basis = data.get("price_basis")
    if basis:
        span = (basis["price_to"] if basis["price_from"] == basis["price_to"]
                else f"{basis['price_from']} to {basis['price_to']}") if basis["price_from"] else None
        out.append(("Prices", f"{basis['instruments']} holding(s) · {span}" if span else "No priced holding on file"))
        out += [(label, ", ".join(basis[key])) for key, label in (
            ("synthetic", "Synthetic price"), ("declared", "Stated valuation"), ("unpriced", "No price on file")) if basis[key]]
        if basis["stale"]:
            out.append(("Price past its age limit", ", ".join(f"{x['symbol']} {x['as_of']}" for x in basis["stale"])))
        out.append(("Projections", "Estimates"))
    elif data.get("kind") == "plan_summary":
        out.append(("Prices", "Not recorded with the plan's baseline"))
    if "disclosure" in data:
        out.append(("Disclosure words", "The firm's, as recorded" if data["disclosure"]["recorded"] else "None recorded by the firm"))
    return out
