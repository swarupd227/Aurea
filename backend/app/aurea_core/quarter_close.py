"""The quarter-end close and its measures (B-514, L200-5 India sections 7 to 9).

One reading of a calendar quarter's close, in the document's order: the reconciliation certificate, the returns, the
billing, the client reports and, at the financial year's end, the tax pack. **A step's state is never set.** Each is read
from what other modules hold: certificates (`recon_queue`), the quarter's returns and outlier scan (`quarterly_pack`,
`return_measures`, `report_release`), bills and the days they cover (`billing`), packs and how they were released
(`reports`, `report_release`) and realised tax (`net_returns`). Nothing here blocks anything: the order is shown, and the
certificate holds no bill or report (the owner's decision, B-472).

What a person records, added and never edited: that a close was opened (which keeps the households a package is due to),
and each step's owner and planned day. Days are counted as business days after the quarter's end, on the exchange's
recorded holiday list (assumed to be the working day meant), else weekdays, and the reading says which.

**The eight measures** carry their numerator, denominator and the records behind each pass and miss. An empty denominator
is "not assessed". Cycle time is given only for a finished close: opened, and every household still with the firm sent
its pack. The distributor's trail reconciliation is "not built" (B-515). No target is assumed.

`draft_packs` runs the Quarterly Client Pack agent for the households with no pack yet, for the last finished quarter
only (the pack agent drafts no other). Each stops at its own proposal, for its adviser.
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import (adviser_fees, advisers, billing, fee_review, fee_terms, firm_time, licences, market_holidays,
                            markets, net_returns, performance, pms, pre_advice, quarterly_pack, recon_queue,
                            reconciliation, report_release, reports, return_measures)
from app.core import agent_runs
from app.core.security import UserRole
from app.models.billing import FeeArrangement, Invoice
from app.models.engagement import ClientReport
from app.models.enums import AgentKey
from app.models.graph import Account, Household, Mandate
from app.models.identity import User
from app.models.portfolio import Holding
from app.models.quarter_close import CloseRecord, CloseStep
from app.models.tenant import Firm
from app.provenance import ledger

R = UserRole
READERS = frozenset({R.ADVISER, R.PARAPLANNER, R.PORTFOLIO_TEAM, R.COMPLIANCE, R.OPERATIONS, R.BRANCH_LEADER, R.ADMIN})
PLANNERS = frozenset({R.OPERATIONS, R.BRANCH_LEADER, R.COMPLIANCE})
STEPS = {"certificate": "Reconciliation certificate", "returns": "Returns", "billing": "Billing", "reports": "Client reports",
         "tax_pack": "Year-end tax pack"}
DONE, PART, OPEN, NOT_ASSESSED, NOT_DUE = "done", "part", "open", "not_assessed", "not_due"
STATE_SAID = {DONE: "Done", PART: "Partly done", OPEN: "Open", NOT_ASSESSED: "Not assessed", NOT_DUE: "Quarter not ended"}
QUARTERS_BACK = 6
MAX_DRAFTS = 50     # one confirmation drafts at most this many; the card says how many wait
PACK_AGENT = AgentKey.QUARTERLY_PACK


class CloseError(ValueError):
    """A refusal fit to show the person."""


def _reader(role) -> None:
    if UserRole(role) not in READERS:
        raise CloseError("The quarter's close is read by advisers, paraplanners, the portfolio team, operations, "
                         "compliance, branch leaders and administrators.")


def _planner(role) -> None:
    if UserRole(role) not in PLANNERS:
        raise CloseError("A close is opened and planned by operations, a branch leader or compliance.")


def quarters(firm: Firm) -> list[dict]:
    """The quarter in progress and the finished ones before it, newest first."""
    today = firm_time.today(firm)
    month = 3 * ((today.month - 1) // 3) + 3
    end = date(today.year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    out = []
    for _ in range(QUARTERS_BACK):
        q = quarterly_pack.last_quarter(firm, end + timedelta(days=1))
        out.append({**q, "finished": q["to"] < today})
        end = q["from"] - timedelta(days=1)
    return out


def quarter_named(firm: Firm, wanted=None) -> dict:
    """By its label or last day; the last finished quarter when none is named."""
    known = quarters(firm)
    text = " ".join(str(wanted or "").split()).casefold()
    if not text:
        return next(q for q in known if q["finished"])
    for q in known:
        if text in (q["label"].casefold(), q["to"].isoformat()):
            return q
    raise CloseError("Name the quarter by its label or last day: " + ", ".join(q["label"] for q in known) + ".")


def _year_end(firm: Firm, q: dict) -> dict | None:
    """The tax year this quarter closes, for an Indian firm; else None."""
    market = markets.for_firm(firm)
    if market is None or market.code != "IN":
        return None
    year = markets.tax_year(market, q["to"])
    return year if markets.tax_year(market, q["to"] + timedelta(days=1))["label"] != year["label"] else None


async def _households_by_account(session: AsyncSession, firm: Firm) -> dict[uuid.UUID, list[uuid.UUID]]:
    accounts = list((await session.execute(select(Account).where(Account.firm_id == firm.id))).scalars().all())
    out: dict[uuid.UUID, list[uuid.UUID]] = {}
    for account_id, home in (await reconciliation.households_of(session, accounts)).items():
        if home and home[0]:
            out.setdefault(uuid.UUID(str(home[0])), []).append(account_id)
    return out


async def _names(session: AsyncSession, firm: Firm) -> dict[uuid.UUID, str]:
    """The households still with the firm."""
    return {h.id: h.name for h in (await session.execute(select(Household).where(
        Household.firm_id == firm.id, Household.left_on.is_(None)))).scalars().all()}


async def population(session: AsyncSession, firm: Firm, kept: list[str] | None = None) -> dict[uuid.UUID, dict]:
    """The households a package is due to: still with the firm and holding something in an account here. With `kept`, the
    households a close was opened with, less any that have left since."""
    names, accounts = await _names(session, firm), await _households_by_account(session, firm)
    if kept is not None:
        wanted = [uuid.UUID(h) for h in kept if uuid.UUID(h) in names]
    else:
        held = set((await session.execute(select(Holding.account_id).where(
            Holding.firm_id == firm.id, Holding.quantity > 0))).scalars().all())
        wanted = [h for h, ids in accounts.items() if h in names and held.intersection(ids)]
    return {h: {"name": names[h], "accounts": accounts.get(h, [])} for h in sorted(wanted, key=lambda h: names[h])}


async def _record(session: AsyncSession, firm: Firm, q: dict) -> CloseRecord | None:
    return (await session.execute(select(CloseRecord).where(CloseRecord.firm_id == firm.id,
                                                            CloseRecord.quarter_end == q["to"]))).scalars().first()


async def _plans(session: AsyncSession, firm: Firm, record: CloseRecord | None) -> dict[str, CloseStep]:
    if record is None:
        return {}
    rows = (await session.execute(select(CloseStep).where(CloseStep.firm_id == firm.id, CloseStep.close_id == record.id)
                                  .order_by(CloseStep.created_at, CloseStep.id))).scalars().all()
    return {r.step: r for r in rows}      # the latest stands


# -- The packs of a quarter -----------------------------------------------------------------------------------------------

async def _packs(session: AsyncSession, firm: Firm, q: dict) -> dict:
    """Every pack of the quarter: drafted, released (and when first), proposed, restated, delivered."""
    rows = [r for r in (await session.execute(select(ClientReport).where(ClientReport.firm_id == firm.id)
                                              .order_by(ClientReport.created_at, ClientReport.id))).scalars().all()
            if (r.data or {}).get("kind") == quarterly_pack.KIND
            and ((r.data.get("pack") or {}).get("quarter") or {}).get("to") == q["to"].isoformat()]
    released_ids = {r.id for r in await report_release._released(session, firm)}
    latest = await reports.proposals(session, firm.id)
    deliveries: dict[uuid.UUID, list] = {}
    for d in await report_release._rows(session, report_release.ReportDelivery, firm.id):
        deliveries.setdefault(d.report_id, []).append(d)
    restated = {r.report_id for r in await report_release._rows(session, report_release.ReportRestatement, firm.id)}
    today = firm_time.today(firm)
    released = []
    for r in rows:
        if r.id not in released_ids:
            continue
        rec = latest.get(str(r.id))
        moment = r.published_at or (rec.decided_at if rec else None)     # a withdrawn one has lost its publish time
        released.append({"report": r, "on": firm_time.today(firm, moment) if moment else None,
                         "delivery": report_release._standing(deliveries.get(r.id, []), today)["state"],
                         "restated": r.id in restated})
    return {"all": rows, "released": released, "proposals": latest}


def _waiting(packs: dict, report: ClientReport) -> bool:
    rec = packs["proposals"].get(str(report.id))
    return rec is not None and str(rec.status) == "proposed"


# -- The steps ------------------------------------------------------------------------------------------------------------

def _row(record: str, result: str, detail: str, household_id=None) -> dict:
    return {"record": record, "result": result, "detail": detail, "household_id": str(household_id) if household_id else None}


def _step(key: str, state: str, rows: list[dict], *, done_on: date | None = None, notes=(), part: int = 0,
          whole: int = 0, held: list[str] | None = None) -> dict:
    if held is None:
        held = [r["record"] for r in rows if r["result"] != "pass"]
    return {"key": key, "label": STEPS[key], "state": state, "state_label": STATE_SAID[state], "part": part, "whole": whole,
            "done_on": done_on.isoformat() if done_on and state == DONE else None, "rows": rows, "notes": list(notes),
            "held": held}


def _state(part: int, whole: int) -> str:
    return NOT_ASSESSED if not whole else DONE if part == whole else PART if part else OPEN


async def _certificate_step(session: AsyncSession, firm: Firm, q: dict, people: dict) -> dict:
    ground = await recon_queue._Ground().read(session, firm)
    certificates = await recon_queue._certificates(session, firm.id)
    rows, held, full, partial, days = [], set(), 0, 0, []
    sources = sorted(ground.sources.values(), key=lambda s: s["label"].casefold())
    for source in sources:
        homes = sorted({ground.who(a)["household"] for a, _ in source["units"] if ground.who(a)["household"]})
        mine = [c for c in certificates if c.source_key == source["key"] and c.period_end == q["to"]]
        if not mine:
            rows.append(_row(source["label"], "miss",
                             f"No certificate to {q['to'].isoformat()}: {', '.join(homes) or 'no household'}"))
            held.update(homes)
            continue
        c = max(mine, key=lambda c: c.reference)
        days.append(c.issued_on)
        if c.coverage == "full":
            full += 1
            rows.append(_row(source["label"], "pass", f"{c.reference}, full, {c.matched} of {c.compared} matched"))
            continue
        partial += 1
        gaps = (c.content or {}).get("gaps") or []
        named = sorted({g["household"] for g in gaps if g.get("household")})
        held.update(named)
        rows.append(_row(source["label"], "miss",
                         f"{c.reference}, partial, {len(gaps)} gap(s): {', '.join(named) or 'no household'}"))
    spoken = {a for s in sources for a, _ in s["units"]}
    silent = [v["name"] for v in people.values() if not spoken.intersection(v["accounts"])]
    if silent and sources:
        rows.append(_row("No source", "miss", f"No statement from any source: {', '.join(silent)}"))
        held.update(silent)
    whole = len(sources) + (1 if silent and sources else 0)
    state = PART if partial and not full else _state(full, whole)
    return _step("certificate", state, rows, part=full, whole=whole, done_on=max(days, default=None), held=sorted(held),
                 notes=["Blocks no bill or report"] + ([] if sources else ["No statement on file"]))


async def _returns_step(session: AsyncSession, firm: Firm, q: dict, people: dict) -> dict:
    policy = await return_measures.standing(session, firm_id=firm.id)
    managed: set = set()
    for m in await pms.pms_mandates(session, firm):
        managed.update((await session.execute(select(Account.id).where(Account.mandate_id == m.id))).scalars().all())
    rows, passed, counted, synthetic, outside = [], 0, 0, 0, 0
    for hid, home in people.items():
        own = [a for a in home["accounts"] if a not in managed]
        if not own:
            outside += 1
            continue
        counted += 1
        perf = await performance.performance_for_accounts(session, own, firm_id=firm.id, with_flows=True, whole_months=True)
        if not perf.get("start"):
            rows.append(_row(home["name"], NOT_ASSESSED, "Not enough price history", hid))
            continue
        reading, why = quarterly_pack.quarter_reading(perf, q["from"], q["to"])
        if reading is None:
            rows.append(_row(home["name"], NOT_ASSESSED, why, hid))
            continue
        got = quarterly_pack._whole_window(return_measures.window_returns(reading, policy, firm), reading["part_history"])
        short = [r for k in ("money", "time") if got[k]["status"] != return_measures.ASSESSED for r in got[k]["reasons"]]
        if short:
            rows.append(_row(home["name"], NOT_ASSESSED, "; ".join(dict.fromkeys(short)), hid))
            continue
        scan = await report_release.scan(session, firm, hid, start=q["from"], end=q["to"])
        invented = (perf.get("disclosures") or {}).get("synthetic_price_symbols") or []
        said_price = f"; synthetic price: {', '.join(invented)}" if invented else ""
        if scan["open"]:
            rows.append(_row(home["name"], "miss", f"{scan['open']} outlier(s) open{said_price}", hid))
        elif scan["state"] != report_release.PASSED:
            why = next((m["why"] for m in scan["mandates"] if m["why"]), scan["summary"])
            rows.append(_row(home["name"], NOT_ASSESSED, f"Outlier scan: {why}{said_price}", hid))
        else:
            passed += 1
            synthetic += bool(invented)
            explained = len(scan["outliers"])
            rows.append(_row(home["name"], "pass", "Both measures, scan passed"
                             + (f", {explained} outlier(s) explained" if explained else "") + said_price, hid))
    notes = ([f"{synthetic} passing on a synthetic price"] if synthetic else []) + (
        [f"{outside} Portfolio Manager only, left out"] if outside else [])
    return _step("returns", _state(passed, counted), rows, part=passed, whole=counted, notes=notes)


async def _billing_step(session: AsyncSession, firm: Firm, q: dict) -> dict:
    arrangements = [a for a in (await session.execute(select(FeeArrangement).where(
        FeeArrangement.firm_id == firm.id, FeeArrangement.status.in_(("active", "ended")),
        FeeArrangement.effective_from <= q["to"]))).scalars().all() if a.is_confirmed]     # unconfirmed terms bill nothing
    mandates = {m.id: m for m in (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id))).scalars().all()}
    homes = await billing._mandate_households(session, firm.id, list(mandates.values()))
    names = {h.id: h.name for h in (await session.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
    standing = await billing.standing_days(session, firm.id)
    invoices = list((await session.execute(select(Invoice).where(
        Invoice.firm_id == firm.id, Invoice.kind == "invoice", Invoice.period_end >= q["from"],
        Invoice.period_start <= q["to"]))).scalars().all())
    windows: dict[uuid.UUID, list] = {}
    later = 0
    for a in sorted(arrangements, key=lambda a: (a.effective_from, str(a.id))):
        mandate = mandates.get(a.mandate_id)
        if mandate is None or (a.ended_on is not None and a.ended_on < q["from"]):
            continue
        if mandate.exit_hold and a.billing_method == "advance" and a.ended_on is None:
            continue       # a leaving client is billed no period in advance
        _, end = billing._period_containing(a.billing_frequency, q["to"])
        if a.billing_method == "arrears" and end > q["to"] and (a.ended_on is None or a.ended_on > q["to"]):
            later += 1     # billed in arrears after a period that runs past the quarter
            continue
        window = (max(q["from"], a.effective_from), min(q["to"], a.ended_on or q["to"]))
        if window[0] <= window[1]:
            windows.setdefault(a.mandate_id, []).append(window)
    rows, billed, days = [], 0, []
    for mid, wanted in windows.items():
        mandate, hid = mandates[mid], homes.get(mid)
        label = f"{names.get(hid, 'No household')} · {mandate.name}"
        mine = [i for i in invoices if i.mandate_id == mid]
        if all(billing.all_billed(w, standing.get(str(mid), [])) for w in wanted):
            billed += 1
            issued = [i for i in mine if i.status in billing.STANDING]
            days += [firm_time.today(firm, i.issued_at) for i in issued if i.issued_at]
            rows.append(_row(label, "pass", ", ".join(sorted(i.invoice_number or "" for i in issued)), hid))
            continue
        held = [i for i in mine if i.status == "held"]
        if held:
            codes = sorted({c["code"] for i in held for c in (i.checks or []) if c["severity"] == "block"})
            rows.append(_row(label, "miss", f"Held: {', '.join(codes).replace('_', ' ') or 'see the bill'}", hid))
        elif any(i.status == "draft" for i in mine):
            rows.append(_row(label, "miss", "Drafted, waiting for approval", hid))
        else:
            rows.append(_row(label, "miss", "Not billed", hid))
    notes = [f"{later} billed in arrears after a later period end"] if later else []
    return _step("billing", _state(billed, len(windows)), rows, part=billed, whole=len(windows), notes=notes,
                 done_on=max(days, default=None))


async def _reports_step(session: AsyncSession, firm: Firm, people: dict, packs: dict) -> dict:
    by_home: dict[uuid.UUID, list] = {}
    for r in packs["all"]:
        by_home.setdefault(r.household_id, []).append(r)
    released = {x["report"].id: x for x in packs["released"]}
    rows, sent, days = [], 0, []
    funnel = {"due": len(people), "drafted": 0, "released": 0, "delivered": 0}
    for hid, home in people.items():
        mine = by_home.get(hid, [])
        out = [released[r.id] for r in mine if r.id in released]
        funnel["drafted"] += bool(mine)
        if out:
            sent += 1
            funnel["released"] += 1
            proven = any(x["delivery"] == "proven" for x in out)
            funnel["delivered"] += proven
            first = min((x["on"] for x in out if x["on"]), default=None)
            if first:
                days.append(first)
            rows.append(_row(home["name"], "pass", "Released, delivery " + ("proven" if proven else "not proven"), hid))
            continue
        waiting = [r for r in mine if _waiting(packs, r)]
        if waiting:
            held = await report_release.refusal(session, firm, waiting[-1])
            rows.append(_row(home["name"], "miss", "Held by the price check" if held else "Waiting for its adviser", hid))
        else:
            rows.append(_row(home["name"], "miss", "Draft with no open proposal" if mine else "Not drafted", hid))
    step = _step("reports", _state(sent, len(people)), rows, part=sent, whole=len(people), done_on=max(days, default=None))
    step["funnel"] = funnel
    return step


async def _tax_step(session: AsyncSession, firm: Firm, year: dict, people: dict, packs: dict) -> dict:
    released = {x["report"].household_id: x for x in packs["released"]}
    rows, ready, counted, days = [], 0, 0, []
    for hid, home in people.items():
        household = await session.get(Household, hid)
        tax = await net_returns.realised_tax(session, firm, household, tax_year=year["label"])
        if not tax["applies"] or not tax["taxpayers"]:
            continue
        counted += 1
        unassessed = [t for t in tax["taxpayers"] if t["estimated_tax"]["status"] != net_returns.ASSESSED]
        needs = sorted({n for t in unassessed for n in t["needs"]})
        pack = released.get(hid)
        sections = ((pack["report"].data.get("pack") or {}).get("sections") or []) if pack else []
        gains = next((s for s in sections if s["key"] == "gains"), None)
        if unassessed:
            rows.append(_row(home["name"], "miss", "; ".join(needs) or "Tax not assessed", hid))
        elif gains is None or gains["status"] != quarterly_pack.ASSESSED:
            rows.append(_row(home["name"], "miss", "Gains and exemption not in a released pack", hid))
        else:
            ready += 1
            if pack["on"]:
                days.append(pack["on"])
            rows.append(_row(home["name"], "pass", "Gains and exemption released", hid))
    return _step("tax_pack", _state(ready, counted), rows, part=ready, whole=counted, done_on=max(days, default=None),
                 notes=[f"Tax year {year['label']}", "Estimates", "Whether advance tax applies: not assessed"])


# -- The measures ---------------------------------------------------------------------------------------------------------

def _figure(label: str, part: int, whole: int) -> dict:
    return {"label": label, "part": part, "whole": whole, "share": round(part / whole, 4) if whole else None}


def _measure(key: str, label: str, figures: list[dict], rows: list[dict], notes=(), state: str | None = None) -> dict:
    assessed = any(f["whole"] for f in figures)
    return {"key": key, "label": label, "state": state or ("assessed" if assessed else NOT_ASSESSED), "figures": figures,
            "rows": rows, "notes": list(notes), "days": None}


def _business_days(calendar, end: date, until: date) -> int:
    return sum(1 for n in range(1, (until - end).days + 1) if calendar.is_open(end + timedelta(days=n)))


def _cycle(q: dict, record: CloseRecord | None, packs: dict, people: dict, calendar, steps: list[dict]) -> dict:
    out = _measure("cycle_time", "Close cycle time", [], [], state=NOT_ASSESSED)
    if record is None:
        return {**out, "notes": ["The close was not opened"]}
    first: dict[uuid.UUID, date] = {}
    for x in packs["released"]:
        hid = x["report"].household_id
        if x["on"] and (hid not in first or x["on"] < first[hid]):
            first[hid] = x["on"]
    out["rows"] = [_row(v["name"], "pass" if h in first else "miss",
                        f"Released {first[h].isoformat()}" if h in first else "Not released", h) for h, v in people.items()]
    waiting = [h for h in people if h not in first]
    if not people:
        out["notes"] = ["No household was due a package"]
    elif waiting:
        out["notes"] = [f"Not finished: {len(waiting)} of {len(people)} not released"]
    else:
        last = max(first[h] for h in people)
        short = [s["label"] for s in steps if s["state"] != DONE]
        out.update(state="assessed", days=_business_days(calendar, q["to"], last),
                   notes=[f"Last released {last.isoformat()}", calendar.chip(q["to"], last),
                          f"Not green: {', '.join(short)}" if short else "Every step done"])
    return out


async def _fee_accuracy(session: AsyncSession, firm: Firm, q: dict) -> dict:
    key, label = "fee_accuracy", "Fee accuracy"
    market = markets.for_firm(firm)
    if market is None or market.code != "IN" or not licences.held(firm):
        return _measure(key, label, [], [], ["The yearly recalculation is for a licensed Indian firm"])
    year = markets.tax_year(market, q["to"])["label"]
    review = await fee_review._latest(session, firm.id, year)
    if review is None or review.as_of <= q["to"]:
        return _measure(key, label, [], [], [f"No recalculation of {year} run since the quarter ended"])
    summary = review.summary
    counted = [f for f in review.families or [] if f["status"] != "nothing_billed"]
    rows = [_row(f["name"], "pass" if f["status"] == "agrees" else NOT_ASSESSED if f["status"] == "not_assessed" else "miss",
                 f"Recalculation of {year} on {review.as_of.isoformat()}: {f['status'].replace('_', ' ')}") for f in counted]
    return _measure(key, label, [_figure("Families that agree", sum(f["status"] == "agrees" for f in counted), len(counted))],
                    rows, [f"{year}, year to {review.as_of.isoformat()}", f"Cap exceptions {summary['cap_exceptions']}",
                           f"Caps not assessed {summary['caps_not_assessed']}",
                           "Variance not assessed" if summary["bps"] is None else f"Variance {summary['bps']} bps"])


async def _hygiene(session: AsyncSession, firm: Firm, q: dict) -> dict:
    mandates = {m.id: m for m in (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id))).scalars().all()}
    today = firm_time.today(firm)
    rows, terms, within, advance = [], {}, 0, 0
    bills = (await session.execute(select(Invoice).where(
        Invoice.firm_id == firm.id, Invoice.kind == "invoice", Invoice.status.in_(billing.STANDING),
        Invoice.period_end >= q["from"], Invoice.period_start <= q["to"]).order_by(Invoice.invoice_number))).scalars().all()
    for inv in bills:
        mandate = mandates.get(inv.mandate_id)
        track = licences.track_for(firm, mandate) if mandate else None
        if (inv.calculation or {}).get("billing_method") != "advance" or track is None or track.key != pre_advice.ADVISER:
            continue       # the limit is SEBI's, for an investment adviser's advance fee
        if inv.household_id not in terms:
            terms[inv.household_id] = await adviser_fees.household_terms(session, firm, inv.household_id)
        long = adviser_fees.advance_check({"period_start": inv.period_start.isoformat(),
                                           "period_end": inv.period_end.isoformat()}, terms[inv.household_id], today)
        advance += 1
        within += long is None
        rows.append(_row(inv.invoice_number or inv.mandate_name, "miss" if long else "pass",
                         long or f"Advance to {inv.period_end.isoformat()}", inv.household_id))
    repaid = owed = 0
    for r in await fee_terms.refunds(session, firm.id):
        ended = date.fromisoformat(r["terms_ended_on"])
        if ended > q["to"] or (ended < q["from"] and r["state"] == "repaid"):
            continue
        owed += 1
        repaid += r["state"] == "repaid"
        rows.append(_row(f"{r['household_name']} · {r['mandate_name']}", "pass" if r["state"] == "repaid" else "miss",
                         f"Refund {r['state']}, {r['days']} day(s), bill {r['invoice_number']}", r["household_id"]))
    for r in await fee_terms.unexpired(session, firm.id):
        owed += 1
        rows.append(_row(f"{r['household_name']} · {r['mandate_name']}", "miss", "Unexpired advance not yet credited"))
    return _measure("advance_refund", "Advance and refund hygiene",
                    [_figure("Advance bills within the limit", within, advance), _figure("Refunds repaid", repaid, owed)],
                    rows, ["No refund time limit recorded: days shown"])


def _pack_measures(packs: dict, names: dict) -> tuple[dict, dict, dict]:
    dual, restated, delivery = [], [], []
    for x in packs["released"]:
        data, hid = x["report"].data or {}, x["report"].household_id
        name = names.get(hid, x["report"].title)
        returns = next((s for s in (data.get("pack") or {}).get("sections") or [] if s["key"] == "returns"), None)
        gross = (((returns or {}).get("figures") or {}).get("quarter") or {}).get("gross") or {}
        both = all((gross.get(k) or {}).get("status") == return_measures.ASSESSED and gross[k].get("label")
                   for k in ("money", "time"))
        dual.append(_row(name, "pass" if both else "miss",
                         "Both returns labelled" if both else "Both quarter returns are not in the pack", hid))
        restated.append(_row(name, "miss" if x["restated"] else "pass", "Restated" if x["restated"] else "Not restated", hid))
        delivery.append(_row(name, "pass" if x["delivery"] == "proven" else "miss",
                             x["delivery"].replace("_", " ").capitalize(), hid))
    n = len(packs["released"])
    count = lambda rows, result: sum(r["result"] == result for r in rows)  # noqa: E731
    return (_measure("dual_metric", "Dual-metric reporting", [_figure("Released packs showing both", count(dual, "pass"), n)], dual),
            _measure("restatement_rate", "Restatement rate", [_figure("Released packs restated", count(restated, "miss"), n)],
                     restated),
            _measure("delivery", "Delivery evidence",
                     [_figure("Released packs with delivery proven", count(delivery, "pass"), n)], delivery))


# -- The one reading ------------------------------------------------------------------------------------------------------

async def view(session: AsyncSession, firm: Firm, role, *, quarter=None) -> dict:
    _reader(role)
    q = quarter_named(firm, quarter)
    record = await _record(session, firm, q)
    plans = await _plans(session, firm, record)
    calendar = (await market_holidays.standing(session, firm)).exchange
    today = firm_time.today(firm)
    people = await population(session, firm, kept=record.households if record else None)
    packs = await _packs(session, firm, q)
    year = _year_end(firm, q)
    if q["finished"]:
        steps = [await _certificate_step(session, firm, q, people), await _returns_step(session, firm, q, people),
                 await _billing_step(session, firm, q), await _reports_step(session, firm, people, packs)]
        if year:
            steps.append(await _tax_step(session, firm, year, people, packs))
    else:
        steps = [_step(k, NOT_DUE, []) for k in STEPS if k != "tax_pack" or year]
    for s in steps:
        plan = plans.get(s["key"])
        done = date.fromisoformat(s["done_on"]) if s["done_on"] else None
        s["owner"] = plan.owner_name if plan else None
        s["due_on"] = plan.due_on.isoformat() if plan else None
        s["due_day"] = _business_days(calendar, q["to"], plan.due_on) if plan else None
        s["done_day"] = _business_days(calendar, q["to"], done) if done else None
        s["overdue"] = bool(plan and s["state"] != DONE and plan.due_on < today)
    returns = next(s for s in steps if s["key"] == "returns")
    dual, restated, delivery = _pack_measures(packs, await _names(session, firm))
    measures = [
        _cycle(q, record, packs, people, calendar, steps),
        _measure("return_validation", "Return validation coverage",
                 [_figure("Households passing", returns["part"], returns["whole"])], returns["rows"], returns["notes"]),
        dual,
        await _fee_accuracy(session, firm, q),
        await _hygiene(session, firm, q),
        _measure("trail", "Trail reconciliation", [], [], ["Not built"], state="not_built"),
        restated,
        delivery,
    ]
    return {
        "as_of": today.isoformat(),
        "quarter": {"label": q["label"], "from": q["from"].isoformat(), "to": q["to"].isoformat(), "finished": q["finished"]},
        "quarters": [{"label": x["label"], "to": x["to"].isoformat()} for x in quarters(firm)],
        "opened": {"by": record.recorded_by, "on": firm_time.today(firm, record.created_at).isoformat(), "note": record.note,
                   "households": len(record.households)} if record else None,
        "households": len(people), "calendar": calendar.chip(q["to"], max(today, q["to"] + timedelta(days=1))),
        "tax_season": bool(year), "steps": steps, "measures": measures,
    }


def said(result: dict) -> str:
    q = result["quarter"]
    steps = "; ".join(f"{s['label']}: {s['state_label'].lower()}" + (f" ({s['part']} of {s['whole']})" if s["whole"] else "")
                      for s in result["steps"])
    measures = []
    for m in result["measures"]:
        if m["days"] is not None:
            measures.append(f"{m['label']}: {m['days']} business day(s)")
        elif m["state"] == "assessed" and m["figures"]:
            measures.append(f"{m['label']}: " + ", ".join(f"{f['part']} of {f['whole']}" for f in m["figures"] if f["whole"]))
        else:
            measures.append(f"{m['label']}: {m['state'].replace('_', ' ')}")
    opened = "opened" if result["opened"] else "not opened"
    return f"Close of {q['label']}, to {q['to']}, {opened}. {steps}. Measures: {'; '.join(measures)}."


# -- What a person records ------------------------------------------------------------------------------------------------

def _words(value, label: str) -> str:
    text = " ".join(str(value or "").split())
    if not 5 <= len(text) <= 500:
        raise CloseError(f"Give {label}, in 5 to 500 characters.")
    return text


async def prepare_open(session: AsyncSession, firm: Firm, role, *, quarter=None, note=None) -> dict:
    _planner(role)
    q = quarter_named(firm, quarter)
    if await _record(session, firm, q) is not None:
        raise CloseError(f"The close of {q['label']} is already open.")
    people = await population(session, firm)
    if not people:
        raise CloseError("No household holds anything here, so there is no close to open.")
    return {"quarter": q, "households": people, "note": _words(note, "a note on this close")}


async def open_close(session: AsyncSession, firm: Firm, role, *, by: str, **given) -> dict:
    p = await prepare_open(session, firm, role, **given)
    q = p["quarter"]
    session.add(CloseRecord(firm_id=firm.id, quarter_label=q["label"][:16], quarter_start=q["from"], quarter_end=q["to"],
                            households=[str(h) for h in p["households"]], note=p["note"], recorded_by=by[:200]))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="quarter_close_opened", actor=by, content={
        "quarter": q["label"], "to": q["to"].isoformat(), "households": len(p["households"]), "note": p["note"]})
    return await view(session, firm, role, quarter=q["to"].isoformat())


async def prepare_step(session: AsyncSession, firm: Firm, role, *, quarter=None, step=None, owner=None, due_on=None,
                       reason=None) -> dict:
    _planner(role)
    q = quarter_named(firm, quarter)
    record = await _record(session, firm, q)
    if record is None:
        raise CloseError(f"Open the close of {q['label']} first (open_quarter_close).")
    key = str(step or "").strip().lower()
    allowed = [k for k in STEPS if k != "tax_pack" or _year_end(firm, q)]
    if key not in allowed:
        raise CloseError(f"The step is one of: {', '.join(allowed)}.")
    wanted = " ".join(str(owner or "").split()).casefold()
    staff = [u for u in (await session.execute(select(User).where(User.firm_id == firm.id, User.is_active.is_(True))))
             .scalars().all() if UserRole(u.role) in READERS]
    hits = [u for u in staff if wanted and wanted in (str(u.id), (u.email or "").casefold(), (u.full_name or "").casefold())]
    if len(hits) != 1:
        raise CloseError("Name one active colleague as the owner, by full name or email.")
    try:
        day = date.fromisoformat(str(due_on or "").strip())
    except ValueError:
        raise CloseError("Give the planned day as YYYY-MM-DD.") from None
    if not q["to"] < day <= q["to"] + timedelta(days=366):
        raise CloseError(f"The planned day is after the quarter ends on {q['to'].isoformat()}, within a year of it.")
    before = (await _plans(session, firm, record)).get(key)
    if before is not None and (before.owner_id, before.due_on) == (hits[0].id, day):
        raise CloseError("Nothing changes: that is already the plan.")
    why = _words(reason, "why the plan changes") if before is not None else (" ".join(str(reason or "").split())[:500] or None)
    calendar = (await market_holidays.standing(session, firm)).exchange
    return {"quarter": q, "record": record, "step": key, "owner": hits[0], "due_on": day, "reason": why, "before": before,
            "business_day": _business_days(calendar, q["to"], day), "calendar": calendar.chip(q["to"], day)}


async def plan_step(session: AsyncSession, firm: Firm, role, *, by: str, **given) -> dict:
    p = await prepare_step(session, firm, role, **given)
    name = p["owner"].full_name or p["owner"].email
    session.add(CloseStep(firm_id=firm.id, close_id=p["record"].id, step=p["step"], owner_id=p["owner"].id,
                          owner_name=name[:200], due_on=p["due_on"], reason=p["reason"], recorded_by=by[:200]))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="quarter_close_step_planned", actor=by, content={
        "quarter": p["quarter"]["label"], "step": p["step"], "owner": p["owner"].email, "due_on": p["due_on"].isoformat(),
        "reason": p["reason"]})
    return await view(session, firm, role, quarter=p["quarter"]["to"].isoformat())


async def prepare_drafts(session: AsyncSession, firm: Firm, role, *, user_id, quarter=None) -> dict:
    """Who a bulk draft would write a pack for. An adviser drafts for their own households."""
    from app.provenance import policy

    if not agent_runs.may_run(role, PACK_AGENT):
        raise CloseError("Packs are drafted by an adviser, paraplanner, the portfolio team or a branch leader.")
    q = quarter_named(firm, quarter)
    last = quarter_named(firm)
    if q["to"] != last["to"]:
        raise CloseError(f"A pack is drafted for the last finished quarter only: {last['label']}.")
    paused, why = await policy.agent_paused(session, firm.id, PACK_AGENT)
    if paused:
        raise CloseError(f"The Quarterly Client Pack agent is paused and will not run: {why}")
    record = await _record(session, firm, q)
    people = await population(session, firm, kept=record.households if record else None)
    if str(role) == str(R.ADVISER):
        held = await advisers.of_households(session, firm.id)
        people = {k: v for k, v in people.items() if held.get(k) == user_id}
    packs = await _packs(session, firm, q)
    done = {x["report"].household_id for x in packs["released"]}
    done |= {r.household_id for r in packs["all"] if _waiting(packs, r)}
    todo = [(hid, v["name"]) for hid, v in people.items() if hid not in done]
    if not todo:
        raise CloseError(f"No household you may draft for is without a pack of {q['label']}.")
    return {"quarter": q, "households": todo[:MAX_DRAFTS], "more": max(len(todo) - MAX_DRAFTS, 0),
            "already": len(people) - len(todo)}


async def draft_packs(session: AsyncSession, firm: Firm, role, *, user_id, by: str, quarter=None) -> dict:
    from app.atlas import runtime
    from app.atlas.base import Subject

    p = await prepare_drafts(session, firm, role, user_id=user_id, quarter=quarter)
    for hid, name in p["households"]:
        await runtime.run_agent(session, firm=firm, agent_key=PACK_AGENT, subject=Subject("household", hid, name),
                                require_human=True)
    packs = await _packs(session, firm, p["quarter"])
    waiting = {r.household_id for r in packs["all"] if _waiting(packs, r)}
    await ledger.append_entry(session, firm_id=firm.id, event_type="quarter_packs_drafted", actor=by, content={
        "quarter": p["quarter"]["label"], "asked": len(p["households"]),
        "drafted": sum(1 for hid, _ in p["households"] if hid in waiting)})
    out = await view(session, firm, role, quarter=p["quarter"]["to"].isoformat())
    out["drafted"] = {"drafted": [n for h, n in p["households"] if h in waiting],
                      "not_drafted": [n for h, n in p["households"] if h not in waiting], "more": p["more"]}
    return out
