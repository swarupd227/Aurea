"""Release checks, return outliers, restatements and delivery evidence for client reports (B-513, L200-5 sections 6 to 9).

`checks(session, firm, report)` is the one entry point: a report, or a quarterly pack, is read through it. Four checks,
and only the first can hold a release (the owner's open question 4, built to its default):

  - **Prices.** A synthetic, stale or missing price named in the draft's price basis (report_basis.py) holds
    publication until the household's recorded adviser accepts those exact flags with a reason, or the draft is
    redrafted without them. A redraft with different flags, or on a later day, asks again.
  - **Reconciliation.** Where the household's reconciliation stands (recon_queue.beside). Shown; it holds nothing,
    as decided for the certificate (B-472), so a delayed feed is shown and not held.
  - **Benchmark map.** The accounts holding securities whose model names a benchmark, and those with none. Shown.
  - **Outliers.** Each mandate's months against the band the firm recorded for its strategy, with the money that moved
    beside each. Shown. With no band recorded it is "not assessed": none is ever assumed.

A restatement keeps the released report as it was, with its tier (the firm's own 1 to 3; no meaning is assumed here)
and cause. It withdraws nothing and sends nothing; the corrected report is a new draft through its own proposal.

Delivery is what a person recorded from its evidence, or the client opening the report in Canvas. Nothing here sends
anything, and a provider's delivery statuses are not read: that needs a vendor.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import advisers, firm_time, performance, recon_queue
from app.core.db import utcnow
from app.core.decision_rights import STAFF
from app.models.engagement import ClientReport
from app.models.enums import RecommendationStatus, ReportStatus, UserRole
from app.models.graph import Account, Household, Mandate
from app.models.identity import User
from app.models.portfolio import Holding, ModelPortfolio
from app.models.report_release import (
    ReportDelivery, ReportPriceAcceptance, ReportRestatement, ReturnBand, ReturnOutlier,
)
from app.provenance import ledger

PASSED, HELD, ACCEPTED, SHOWN, NOT_ASSESSED = "passed", "held", "accepted", "shown", "not_assessed"
PRICES, RECONCILIATION, BENCHMARKS, OUTLIERS = "prices", "reconciliation", "benchmarks", "outliers"
MONTHS = 3          # a quarter: the measured months the outlier scan reads when no period is given

R = UserRole
READERS = frozenset(str(r) for r in STAFF if r != R.SUPERADMIN)
BAND_ROLES = frozenset({str(R.COMPLIANCE), str(R.RESEARCH_CIO)})
OUTLIER_ROLES = frozenset({str(R.ADVISER), str(R.PORTFOLIO_TEAM), str(R.OPERATIONS)})
RESTATE_ROLES = frozenset({str(R.ADVISER), str(R.COMPLIANCE)})
DELIVERY_ROLES = frozenset({str(R.ADVISER), str(R.PARAPLANNER), str(R.OPERATIONS)})

DISPOSITIONS = {"explained_flows": "Explained by money in or out", "explained_market": "Explained by price movement",
                "to_correct": "Wrong price or ledger line, to correct"}
TIERS = (1, 2, 3)
CHANNELS = {"email": "Email", "whatsapp": "WhatsApp", "post": "Post", "hand": "By hand"}
STATUSES = {"sent": "Sent", "delivered": "Delivered", "read": "Read", "bounced": "Bounced", "failed": "Failed"}
CANVAS, OPENED = "canvas", "opened"
PROOF = frozenset({"delivered", "read", OPENED})
FAILURES = frozenset({"bounced", "failed"})


class ReleaseError(ValueError):
    """A refusal fit to show the person."""


def _role(role, allowed: frozenset, message: str) -> None:
    if str(role) not in allowed:
        raise ReleaseError(message)


def _words(value, label: str, *, least: int = 10, most: int = 500) -> str:
    said = " ".join(str(value or "").split())
    if len(said) < least:
        raise ReleaseError(f"Give {label}, in at least a few words.")
    if len(said) > most:
        raise ReleaseError(f"Keep {label} to {most} characters.")
    return said


def _id(value, label: str) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError:
        raise ReleaseError(f"That is not a {label} on file here.") from None


async def _report(session: AsyncSession, firm, report_id) -> ClientReport:
    report = await session.get(ClientReport, _id(report_id, "report"))
    if report is None or report.firm_id != firm.id:
        raise ReleaseError("That is not a report on file here.")
    return report


async def _household(session: AsyncSession, firm, household_id) -> Household:
    household = await session.get(Household, _id(household_id, "household"))
    if household is None or household.firm_id != firm.id:
        raise ReleaseError("That is not a household on file here.")
    return household


async def _own_adviser(session: AsyncSession, firm, household: Household, user_id, doing: str) -> None:
    adviser = await advisers.adviser_of(session, firm.id, household.id)
    if adviser is None or adviser.id != user_id:
        whose = f"{adviser.full_name} is their adviser." if adviser else "No adviser is on record for them."
        raise ReleaseError(f"{doing} is for {household.name}'s recorded adviser. {whose}")


async def _rows(session: AsyncSession, model, firm_id: uuid.UUID, *where) -> list:
    return list((await session.execute(select(model).where(model.firm_id == firm_id, *where)
                                       .order_by(model.created_at, model.id))).scalars().all())


def _by(firm, row) -> dict:
    return {"recorded_by": row.recorded_by, "recorded_by_role": row.recorded_by_role,
            "recorded_on": firm_time.today(firm, row.created_at).isoformat() if row.created_at else None}


async def _entry(session: AsyncSession, firm, event: str, by: str, **content) -> None:
    await ledger.append_entry(session, firm_id=firm.id, event_type=event, actor=by, content=content)


# -- Prices ---------------------------------------------------------------------------------------------------------------

def price_flags(data: dict | None) -> dict | None:
    """The synthetic, stale and missing prices under a draft's figures; None where the draft records no price basis."""
    basis = (data or {}).get("price_basis")
    if basis is None:
        return None
    return {"synthetic": sorted(basis.get("synthetic") or []),
            "stale": sorted(f"{x['symbol']} {x['as_of']}" for x in basis.get("stale") or []),
            "unpriced": sorted(basis.get("unpriced") or [])}


def _fingerprint(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _mark(report: ClientReport, flags: dict) -> str:
    """What an acceptance is bound to: these flags, on figures taken that day."""
    return _fingerprint({**flags, "valued_on": report.data["price_basis"].get("valued_on")})


def _flag_words(flags: dict) -> str:
    return "; ".join(f"{label}: {', '.join(flags[key])}" for key, label in (
        ("synthetic", "synthetic price"), ("stale", "price past its age limit"), ("unpriced", "no price")) if flags[key])


async def price_check(session: AsyncSession, firm, report: ClientReport) -> dict:
    flags = price_flags(report.data)
    out = {"key": PRICES, "label": "Prices", "holds": True, "flags": flags, "accepted": None}
    if flags is None:
        return {**out, "state": NOT_ASSESSED, "summary": "No price basis is recorded on this report"}
    if not any(flags.values()):
        return {**out, "state": PASSED, "summary": "No synthetic, stale or missing price"}
    mark = _mark(report, flags)
    found = [a for a in await _rows(session, ReportPriceAcceptance, firm.id, ReportPriceAcceptance.report_id == report.id)
             if a.fingerprint == mark]
    if found:
        accepted = {"reason": found[-1].reason, **_by(firm, found[-1])}
        return {**out, "state": ACCEPTED, "summary": _flag_words(flags), "accepted": accepted}
    return {**out, "state": HELD, "summary": _flag_words(flags)}


async def refusal(session: AsyncSession, firm, report: ClientReport) -> str | None:
    """Why the release checks hold this draft, or None. Only the price check holds (reports.release_refusal reads it)."""
    check = await price_check(session, firm, report)
    if check["state"] != HELD:
        return None
    return (f"Held by the price check ({check['summary']}). Redraft the report once the price is on file, or have the "
            "household's adviser accept it with their reason (accept_report_prices).")


async def prepare_acceptance(session: AsyncSession, firm, role, *, user_id, report_id=None, reason=None) -> dict:
    _role(role, frozenset({str(R.ADVISER)}), "A price under a report is accepted by the household's recorded adviser.")
    report = await _report(session, firm, report_id)
    household = await _household(session, firm, report.household_id)
    await _own_adviser(session, firm, household, user_id, "Accepting a price")
    if str(report.status) != ReportStatus.DRAFT.value:
        raise ReleaseError("That report is already with the client, so nothing about its release is accepted now.")
    check = await price_check(session, firm, report)
    if check["state"] == ACCEPTED:
        raise ReleaseError("Those prices are already accepted on this draft.")
    if check["state"] != HELD:
        raise ReleaseError("No price holds this report, so there is nothing to accept.")
    return {"report": report, "household": household, "check": check, "reason": _words(reason, "your reason")}


async def accept_prices(session: AsyncSession, firm, role, *, user_id, by: str, **given) -> dict:
    p = await prepare_acceptance(session, firm, role, user_id=user_id, **given)
    flags = p["check"]["flags"]
    session.add(ReportPriceAcceptance(created_at=utcnow(), firm_id=firm.id, report_id=p["report"].id,
                                      fingerprint=_mark(p["report"], flags), flags=flags, reason=p["reason"], recorded_by=by,
                                      recorded_by_role=str(role)))
    await session.flush()
    await _entry(session, firm, "report_price_accepted", by, report_id=str(p["report"].id), flags=flags, reason=p["reason"])
    return await report_view(session, firm, p["report"].id)


# -- Benchmark map and reconciliation --------------------------------------------------------------------------------------

async def _accounts(session: AsyncSession, firm, household_id) -> list[Account]:
    ids = await performance.household_account_ids(session, household_id, firm_id=firm.id) or []
    if not ids:
        return []
    return list((await session.execute(select(Account).where(Account.firm_id == firm.id, Account.id.in_(ids)))).scalars().all())


async def _benchmark_check(session: AsyncSession, firm, household_id) -> dict:
    _, covered, uncovered = await performance._household_benchmark(
        session, await _accounts(session, firm, household_id), None, None)
    total = len(covered) + len(uncovered)
    out = {"key": BENCHMARKS, "label": "Benchmark map", "holds": False, "covered": covered, "uncovered": uncovered}
    if not total:
        return {**out, "state": NOT_ASSESSED, "summary": "No account holds securities"}
    return {**out, "state": SHOWN if uncovered else PASSED, "summary": f"{len(covered)} of {total} account(s) mapped"}


async def _recon_check(session: AsyncSession, firm, household_id) -> dict:
    out = {"key": RECONCILIATION, "label": "Reconciliation", "holds": False, "standing": None}
    standing = await recon_queue.beside(session, firm.id, [household_id])
    if standing is None:
        return {**out, "state": NOT_ASSESSED, "summary": "No custodian statement or certificate on file"}
    row = standing["households"].get(str(household_id)) or {}
    breaks, certified, accounts = row.get("standing_breaks", 0), row.get("certified_accounts", 0), row.get("accounts", 0)
    clean = bool(accounts) and not breaks and certified == accounts
    return {**out, "standing": row, "state": PASSED if clean else SHOWN,
            "summary": f"{breaks} break(s) standing · {certified} of {accounts} account(s) in a certificate"}


# -- Return outliers ----------------------------------------------------------------------------------------------------

async def bands(session: AsyncSession, firm) -> dict:
    """The band that stands for each strategy: model portfolio id, or None for every strategy without its own."""
    return {row.model_portfolio_id: row for row in await _rows(session, ReturnBand, firm.id)}


def _pct(value: float) -> str:
    return f"{value * 100:+.2f}%"


async def scan(session: AsyncSession, firm, household_id, *, start: date | None = None, end: date | None = None) -> dict:
    """Each mandate's measured months against its strategy's band. With `start`, the months ending after it up to `end`;
    without, the last three measured months up to `end`."""
    household_id = _id(household_id, "household")
    standing = await bands(session, firm)
    by_mandate: dict[uuid.UUID, list[Account]] = {}
    for account in await _accounts(session, firm, household_id):
        by_mandate.setdefault(account.mandate_id, []).append(account)
    said = await _rows(session, ReturnOutlier, firm.id, ReturnOutlier.household_id == household_id)
    mandates, outliers = [], []
    for mandate_id, accounts in sorted(by_mandate.items(), key=lambda kv: sorted(a.name for a in kv[1])):
        held = (await session.execute(select(Holding.id).where(
            Holding.firm_id == firm.id, Holding.account_id.in_([a.id for a in accounts])).limit(1))).first()
        if not held:
            continue
        mandate = await session.get(Mandate, mandate_id)
        model = await session.get(ModelPortfolio, mandate.model_portfolio_id) if mandate and mandate.model_portfolio_id else None
        band = (standing.get(model.id) if model else None) or standing.get(None)
        name = ", ".join(sorted(a.name for a in accounts))
        row = {"mandate_id": str(mandate_id), "accounts": name, "strategy": model.name if model else None, "band": None,
               "months": 0, "from": None, "to": None, "why": None, "notes": []}
        mandates.append(row)
        if band is None:
            row["why"] = f"no band recorded for {model.name if model else 'a mandate with no model'}"
            continue
        low, high = float(band.low), float(band.high)
        row["band"] = {"low": low, "high": high, "own": band.model_portfolio_id is not None}
        perf = await performance.performance_for_accounts(session, [a.id for a in accounts], firm_id=firm.id,
                                                          whole_months=True)
        months = [p for p in perf["periods"] if (end is None or date.fromisoformat(p["end"]) <= end)
                  and (start is None or date.fromisoformat(p["end"]) > start)]
        months = months if start is not None else months[-MONTHS:]
        if not months:
            row["why"] = "no month measured: not enough price history"
            continue
        d = perf["disclosures"]
        row.update({"months": len(months), "from": months[0]["start"], "to": months[-1]["end"]})
        row["notes"] = [f"{label}: {', '.join(d[key])}" for key, label in (
            ("synthetic_price_symbols", "synthetic price"), ("unpriced_flat_symbols", "held flat, not measured")) if d.get(key)]
        left = sorted({x["symbol"] for x in d.get("left_out", []) if x["end"] > row["from"]})
        if left:
            row["notes"].append(f"left out of a month: {', '.join(left)}")
        for p in months:
            value = p["return"]
            if low <= value <= high:
                continue
            # What a person found stands only for the figure they read: a month that has since moved is open again.
            found = [x for x in said if x.mandate_id == mandate_id and x.month_end.isoformat() == p["end"]
                     and abs(float(x.month_return) - value) < 5e-7]
            latest = found[-1] if found else None
            outliers.append({
                "mandate_id": str(mandate_id), "accounts": name, "strategy": row["strategy"], "month_start": p["start"],
                "month_end": p["end"], "return": value, "low": low, "high": high, "net_flow": p["net_flow"],
                "start_value": p["start_value"], "end_value": p["end_value"],
                "flow_share": round(p["net_flow"] / p["start_value"], 4) if p["start_value"] else None,
                "disposition": latest.disposition if latest else None,
                "disposition_label": DISPOSITIONS[latest.disposition] if latest else None,
                "note": latest.note if latest else None, "dispositioned_by": latest.recorded_by if latest else None})
    unassessed = [m for m in mandates if m["why"]]
    open_ = [o for o in outliers if o["disposition"] in (None, "to_correct")]
    if len(unassessed) == len(mandates):
        state, summary = NOT_ASSESSED, unassessed[0]["why"] if unassessed else "No mandate holds securities"
    else:
        state = SHOWN if open_ or unassessed else PASSED
        summary = f"{len(outliers)} outside band · {len(open_)} open"
        if unassessed:
            summary += f" · {len(unassessed)} mandate(s) not assessed"
    return {"key": OUTLIERS, "label": "Return outliers", "holds": False, "state": state, "summary": summary,
            "mandates": mandates, "outliers": outliers, "open": len(open_)}


async def prepare_band(session: AsyncSession, firm, role, *, strategy_id=None, low_pct=None, high_pct=None, reason=None) -> dict:
    _role(role, BAND_ROLES, "Return bands are recorded by compliance or research.")
    model = None
    if str(strategy_id or "").strip():
        model = await session.get(ModelPortfolio, _id(strategy_id, "model portfolio"))
        if model is None or model.firm_id != firm.id:
            raise ReleaseError("That is not a model portfolio on file here.")

    def number(value, label: str) -> float:
        try:
            n = float(str(value).replace("%", "").strip())
        except ValueError:
            raise ReleaseError(f"Give the {label} of a month's return in per cent, as the firm decided it.") from None
        if n != n or not -100 <= n <= 900:
            raise ReleaseError(f"The {label} is between -100 and 900 per cent.")
        return round(n / 100, 6)

    low, high = number(low_pct, "low end"), number(high_pct, "high end")
    if low >= high:
        raise ReleaseError("The low end of the band is below the high end.")
    why = _words(reason, "the reason")
    old = (await bands(session, firm)).get(model.id if model else None)
    if old and (float(old.low), float(old.high)) == (low, high):
        raise ReleaseError("Nothing changes: that is already the band.")
    return {"model": model, "name": model.name if model else "Every strategy without its own band", "low": low, "high": high,
            "reason": why, "before": f"{_pct(float(old.low))} to {_pct(float(old.high))}" if old else "None recorded",
            "after": f"{_pct(low)} to {_pct(high)}"}


async def record_band(session: AsyncSession, firm, role, *, by: str, **given) -> dict:
    p = await prepare_band(session, firm, role, **given)
    session.add(ReturnBand(created_at=utcnow(), firm_id=firm.id, model_portfolio_id=p["model"].id if p["model"] else None,
                           low=p["low"], high=p["high"], reason=p["reason"], recorded_by=by, recorded_by_role=str(role)))
    await session.flush()
    await _entry(session, firm, "return_band_recorded", by, strategy=p["name"], before=p["before"], after=p["after"],
                 reason=p["reason"])
    return await overview(session, firm)


async def prepare_disposition(session: AsyncSession, firm, role, *, user_id, household_id=None, mandate_id=None,
                              month_end=None, disposition=None, note=None) -> dict:
    _role(role, OUTLIER_ROLES, "An outlier is dispositioned by the household's adviser, the portfolio team or operations.")
    household = await _household(session, firm, household_id)
    if str(role) == str(R.ADVISER):
        await _own_adviser(session, firm, household, user_id, "Dispositioning an outlier")
    key = str(disposition or "").strip()
    if key not in DISPOSITIONS:
        raise ReleaseError(f"The disposition is one of: {', '.join(DISPOSITIONS)}.")
    try:
        day = date.fromisoformat(str(month_end or "").strip())
    except ValueError:
        raise ReleaseError("Give the month's end date, as the scan states it.") from None
    wanted = str(_id(mandate_id, "mandate"))
    result = await scan(session, firm, household.id, start=day - timedelta(days=1), end=day)
    found = next((o for o in result["outliers"] if o["mandate_id"] == wanted and o["month_end"] == day.isoformat()), None)
    if found is None:
        raise ReleaseError("No outlier stands for that mandate and month. Read the release checks for the ones that do.")
    return {"household": household, "outlier": found, "disposition": key, "note": _words(note, "what you found")}


async def record_disposition(session: AsyncSession, firm, role, *, user_id, by: str, **given) -> dict:
    p = await prepare_disposition(session, firm, role, user_id=user_id, **given)
    o = p["outlier"]
    session.add(ReturnOutlier(
        created_at=utcnow(), firm_id=firm.id, household_id=p["household"].id, mandate_id=uuid.UUID(o["mandate_id"]),
        month_start=date.fromisoformat(o["month_start"]), month_end=date.fromisoformat(o["month_end"]),
        month_return=o["return"], net_flow=o["net_flow"], disposition=p["disposition"], note=p["note"], recorded_by=by,
        recorded_by_role=str(role)))
    await session.flush()
    await _entry(session, firm, "return_outlier_dispositioned", by, household_id=str(p["household"].id),
                 mandate_id=o["mandate_id"], month_end=o["month_end"], month_return=o["return"],
                 disposition=p["disposition"], note=p["note"])
    return await household_view(session, firm, p["household"].id)


async def household_view(session: AsyncSession, firm, household_id) -> dict:
    """A household's outlier scan on its own, for a month dispositioned or a household with no report yet."""
    household = await _household(session, firm, household_id)
    found = await scan(session, firm, household.id)
    return {"scope": "household", "household_id": str(household.id), "household_name": household.name,
            "checks": [found], "held": []}


# -- The one entry point --------------------------------------------------------------------------------------------------

async def checks(session: AsyncSession, firm, report: ClientReport, *, start: date | None = None,
                 end: date | None = None) -> dict:
    """Every release check on a report or pack. `start` and `end` are the period a pack covers; without them the outlier
    scan reads the last three measured months up to the day the report's figures were taken. `held` names the checks that
    stop publication now (reports.release_refusal asks the same price check)."""
    from app.aurea_core import reports

    quarter = ((report.data or {}).get("pack") or {}).get("quarter")     # a quarterly pack names the period it covers (B-512)
    if quarter and start is None and end is None:
        start, end = date.fromisoformat(quarter["from"]), date.fromisoformat(quarter["to"])
    found = [await price_check(session, firm, report), await _recon_check(session, firm, report.household_id),
             await _benchmark_check(session, firm, report.household_id),
             await scan(session, firm, report.household_id, start=start, end=end or reports.figures_as_of(report))]
    return {"report_id": str(report.id), "checks": found,
            "held": [c["key"] for c in found if c["holds"] and c["state"] == HELD]}


async def card_rows(session: AsyncSession, firm, report: ClientReport) -> list[tuple[str, str]]:
    """The rows the Confirm card of a publication adds."""
    out = []
    for c in (await checks(session, firm, report))["checks"]:
        said = c["summary"]
        if c["key"] == PRICES and c["accepted"]:
            said = f"Accepted by {c['accepted']['recorded_by']}: {c['accepted']['reason']}"
        out.append((f"Check · {c['label']}", f"Not assessed · {said}" if c["state"] == NOT_ASSESSED else said))
    return out


# -- Released reports and restatements ---------------------------------------------------------------------------------

async def _released(session: AsyncSession, firm) -> list[ClientReport]:
    """Reports a client has been able to read: with them now, or published and since withdrawn."""
    from app.aurea_core import reports

    latest = await reports.proposals(session, firm.id)
    rows = await _rows(session, ClientReport, firm.id)
    return [r for r in rows if str(r.status) == ReportStatus.CLIENT_READY.value
            or str(getattr(latest.get(str(r.id)), "status", "")) == RecommendationStatus.ROLLED_BACK.value]


async def _is_released(session: AsyncSession, firm, report: ClientReport) -> bool:
    return any(r.id == report.id for r in await _released(session, firm))


def _kind(data: dict | None) -> str:
    return (data or {}).get("kind") or "portfolio_review"


def _naive(value):
    return value.replace(tzinfo=None) if value else None


async def _replacement(session: AsyncSession, firm, row: ReportRestatement) -> dict | None:
    """The first report of the same kind published to the household after the restatement was recorded. Worked out."""
    later = [r for r in await _rows(session, ClientReport, firm.id, ClientReport.household_id == row.household_id)
             if r.id != row.report_id and _kind(r.data) == _kind(row.kept.get("data")) and r.published_at
             and _naive(r.published_at) >= _naive(row.created_at)]
    if not later:
        return None
    first = min(later, key=lambda r: _naive(r.published_at))
    return {"report_id": str(first.id), "title": first.title, "period": first.period}


async def _restatement_view(session: AsyncSession, firm, row: ReportRestatement) -> dict:
    return {"report_id": str(row.report_id), "tier": row.tier, "cause": row.cause, "title": row.kept.get("title"),
            "period": row.kept.get("period"), "replaced_by": await _replacement(session, firm, row), **_by(firm, row)}


async def prepare_restatement(session: AsyncSession, firm, role, *, user_id, report_id=None, tier=None, cause=None) -> dict:
    _role(role, RESTATE_ROLES, "A report is restated by the household's recorded adviser or compliance.")
    report = await _report(session, firm, report_id)
    household = await _household(session, firm, report.household_id)
    if str(role) == str(R.ADVISER):
        await _own_adviser(session, firm, household, user_id, "Restating a report")
    if not await _is_released(session, firm, report):
        raise ReleaseError("That report never reached the client, so there is nothing to restate: redraft it.")
    if await _rows(session, ReportRestatement, firm.id, ReportRestatement.report_id == report.id):
        raise ReleaseError("That report is already restated.")
    try:
        level = int(float(str(tier).strip()))
    except ValueError:
        level = 0
    if level not in TIERS:
        raise ReleaseError("Give the restatement tier, 1, 2 or 3, as the firm's own tiers define it.")
    return {"report": report, "household": household, "tier": level, "cause": _words(cause, "the cause"),
            "with_client": str(report.status) == ReportStatus.CLIENT_READY.value}


async def restate(session: AsyncSession, firm, role, *, user_id, by: str, **given) -> dict:
    p = await prepare_restatement(session, firm, role, user_id=user_id, **given)
    r = p["report"]
    session.add(ReportRestatement(
        created_at=utcnow(), firm_id=firm.id, household_id=r.household_id, report_id=r.id, tier=p["tier"], cause=p["cause"],
        kept={"title": r.title, "period": r.period, "sections": r.sections, "data": r.data}, recorded_by=by,
        recorded_by_role=str(role)))
    await session.flush()
    await _entry(session, firm, "report_restated", by, report_id=str(r.id), tier=p["tier"], cause=p["cause"],
                 sections_sha256=_fingerprint({"sections": r.sections}))
    return await report_view(session, firm, r.id)


# -- Delivery evidence ----------------------------------------------------------------------------------------------------

def _delivery_view(firm, row: ReportDelivery) -> dict:
    return {"channel": row.channel, "channel_label": CHANNELS.get(row.channel, "Canvas"), "status": row.status,
            "status_label": STATUSES.get(row.status, "Opened"), "on": row.happened_on.isoformat(),
            "recipient": row.recipient, "evidence": row.evidence, **_by(firm, row)}


def _standing(rows: list[ReportDelivery], today: date) -> dict:
    """Where a released report's delivery stands: proven, failed and not proven since, sent, or nothing on file."""
    if any(r.status in PROOF for r in rows):
        return {"state": "proven", "days_since_failure": None}
    failed = [r.happened_on for r in rows if r.status in FAILURES]
    if failed:
        return {"state": "failed", "days_since_failure": (today - max(failed)).days}
    return {"state": "sent_not_proven" if rows else "none_recorded", "days_since_failure": None}


async def prepare_delivery(session: AsyncSession, firm, role, *, user_id, report_id=None, channel=None, status=None,
                           on_date=None, recipient=None, evidence=None) -> dict:
    _role(role, DELIVERY_ROLES, "Delivery is recorded by an adviser, a paraplanner or operations.")
    report = await _report(session, firm, report_id)
    household = await _household(session, firm, report.household_id)
    if not await _is_released(session, firm, report):
        raise ReleaseError("That report is not published to the client, so no delivery of it is recorded.")
    way, said = str(channel or "").strip().lower(), str(status or "").strip().lower()
    if way not in CHANNELS:
        raise ReleaseError(f"The channel is one of: {', '.join(CHANNELS)}.")
    if said not in STATUSES:
        raise ReleaseError(f"The status, as the evidence reports it, is one of: {', '.join(STATUSES)}.")
    try:
        day = date.fromisoformat(str(on_date or "").strip())
    except ValueError:
        raise ReleaseError("Give the date the evidence reports, as YYYY-MM-DD.") from None
    if day > firm_time.today(firm):
        raise ReleaseError("That date has not arrived.")
    if report.published_at and day < firm_time.today(firm, report.published_at):
        raise ReleaseError("The report was not yet published on that date.")
    return {"report": report, "household": household, "channel": way, "status": said, "on": day,
            "recipient": _words(recipient, "who it went to", least=2, most=200),
            "evidence": _words(evidence, "the evidence (a message id, a receipt, a courier slip)", least=5)}


async def record_delivery(session: AsyncSession, firm, role, *, user_id, by: str, **given) -> dict:
    p = await prepare_delivery(session, firm, role, user_id=user_id, **given)
    session.add(ReportDelivery(
        created_at=utcnow(), firm_id=firm.id, household_id=p["household"].id, report_id=p["report"].id, channel=p["channel"],
        status=p["status"], happened_on=p["on"], recipient=p["recipient"], evidence=p["evidence"], recorded_by=by,
        recorded_by_role=str(role)))
    await session.flush()
    await _entry(session, firm, "report_delivery_recorded", by, report_id=str(p["report"].id), channel=p["channel"],
                 status=p["status"], on=p["on"].isoformat(), evidence=p["evidence"])
    return await report_view(session, firm, p["report"].id)


async def opened(session: AsyncSession, firm, report_id, user: User) -> None:
    """The client opened their published report in Canvas: kept once for each person. Nobody else's reading counts."""
    if str(user.role) != str(R.CLIENT) or user.firm_id != firm.id:
        return
    report = await _report(session, firm, report_id)
    if str(report.status) != ReportStatus.CLIENT_READY.value:
        return
    seen = f"Opened in Canvas, signed in as user {user.id}"
    if await _rows(session, ReportDelivery, firm.id, ReportDelivery.report_id == report.id, ReportDelivery.evidence == seen):
        return
    session.add(ReportDelivery(
        created_at=utcnow(), firm_id=firm.id, household_id=report.household_id, report_id=report.id, channel=CANVAS,
        status=OPENED, happened_on=firm_time.today(firm), recipient=(user.full_name or user.email)[:200], evidence=seen,
        recorded_by="Canvas", recorded_by_role=str(R.CLIENT)))
    await session.flush()


# -- What is read -----------------------------------------------------------------------------------------------------

async def report_view(session: AsyncSession, firm, report_id) -> dict:
    """One report: its release checks, any restatement of it and how it reached the client."""
    report = await _report(session, firm, report_id)
    household = await _household(session, firm, report.household_id)
    deliveries = await _rows(session, ReportDelivery, firm.id, ReportDelivery.report_id == report.id)
    restated = await _rows(session, ReportRestatement, firm.id, ReportRestatement.report_id == report.id)
    released = await _is_released(session, firm, report)
    return {
        "scope": "report", "title": report.title, "period": report.period, "status": str(report.status),
        "household_id": str(household.id), "household_name": household.name, "released": released,
        **await checks(session, firm, report),
        "restatement": await _restatement_view(session, firm, restated[0]) if restated else None,
        "deliveries": [_delivery_view(firm, d) for d in deliveries],
        "delivery": _standing(deliveries, firm_time.today(firm)) if released else None,
    }


def _measure(label: str, part: int, whole: int) -> dict:
    return {"label": label, "part": part, "whole": whole, "share": round(part / whole, 4) if whole else None}


async def overview(session: AsyncSession, firm) -> dict:
    """The firm's bands, three measures (each not assessed on an empty denominator), the restatements and the
    deliveries still to be worked. No target is assumed."""
    released = await _released(session, firm)
    ids = {r.id for r in released}
    by_report: dict[uuid.UUID, list] = {}
    for d in await _rows(session, ReportDelivery, firm.id):
        by_report.setdefault(d.report_id, []).append(d)
    households = await _rows(session, Household, firm.id)
    names = {h.id: h.name for h in households}
    today = firm_time.today(firm)
    stands = {r.id: _standing(by_report.get(r.id, []), today) for r in released}
    to_work = [{"report_id": str(r.id), "title": r.title, "household_name": names.get(r.household_id), **stands[r.id]}
               for r in released if stands[r.id]["state"] != "proven"]
    restated = [r for r in await _rows(session, ReportRestatement, firm.id) if r.report_id in ids]
    standing = await bands(session, firm)
    models = {m.id: m.name for m in await _rows(session, ModelPortfolio, firm.id)}
    covered = scanned = 0
    if standing:
        for household in households:
            result = await scan(session, firm, household.id)
            if result["mandates"]:
                scanned += 1
                covered += result["state"] == PASSED
    return {
        "scope": "firm",
        "bands": [{"strategy_id": str(k) if k else None,
                   "strategy": models.get(k) if k else "Every strategy without its own band",
                   "low": float(v.low), "high": float(v.high), "reason": v.reason, **_by(firm, v)} for k, v in standing.items()],
        "strategies": [{"strategy_id": str(k), "strategy": v} for k, v in sorted(models.items(), key=lambda x: x[1])],
        "measures": [_measure("Households passing the outlier scan", covered, scanned),
                     _measure("Released reports restated", len(restated), len(released)),
                     _measure("Released reports with delivery proven", sum(s["state"] == "proven" for s in stands.values()),
                              len(released))],
        "restatements": [{**await _restatement_view(session, firm, r), "household_name": names.get(r.household_id)}
                         for r in reversed(restated)],
        "to_work": sorted(to_work, key=lambda x: (x["state"] != "failed", -(x["days_since_failure"] or 0),
                                                  x["household_name"] or "")),
    }
