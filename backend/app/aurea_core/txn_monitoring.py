"""Transaction monitoring, investigations and suspicious activity reports (L200-1 §5.5).

Scenarios run over each household's money movements, against what the household said to expect when it was onboarded
(the facts the risk rating recorded). A movement is a book transaction, a paid cash request or a recorded deposit
(B-570), and one that two of those show is counted once. An alert is worked out each time it is read, from everything
held, keyed by its scenario and the movements behind it, so the same movements raise it once; a person decides it,
closed with a reason or escalated, and until then it stays in the queue however old it is (B-579). A decided alert
leaves the queue after a while and stays in the surveillance cases. Escalation opens an investigation, or joins the
household's open one. India's conduct scenarios are `conduct_scenarios`'.

The report's clock is the market's: in the US a SAR is due 30 days from detection, 60 when no subject is identified,
and continuing activity is reviewed at 90 days and reported again within 120; in New Zealand a SAR goes to the
Commissioner of Police as soon as practicable and no later than 3 working days after suspicion is formed (AML/CFT Act
2009 s 40(1)), the days, the cash and wire lines of a prescribed transaction and its 20 working days being law figures
(B-716); in India an STR 7 working days after, and India's day count and cash line are assumed
figures in law_figures. A market with none of these gets no clock, and
says so. Whether to report is compliance's decision, and the reference is the filing's own. In India the suspicion and
report steps carry the firm's recorded Principal Officer, and are refused while none is recorded (B-390). Deciding to exit a
client goes through a forum of at least two people, recorded with its minutes.

Each scenario's values are the scenario book's (`scenario_book`, B-568): the product's own until a second person approves
new ones, and approving them closes no open alert. Whether a decided alert was substantiated, and the quality check on
that, are `surveillance_cases`'.

None of it reaches a client: no client route or tool reads it, and a message to a client under investigation is
refused if it speaks of monitoring, an investigation or a report. A baseline nobody recorded is not a baseline: the
scenarios that need one are not run for that household, and the reason is shown.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import conduct_scenarios, firm_time, law_figures, markets, scenario_book, surveillance_cases
from app.aurea_core.billing import _mandate_households
from app.models.aml_monitoring import AlertDecision, AmlInvestigation
from app.models.cash_movement import CashRequest
from app.models.graph import Account, Household, Mandate
from app.models.india_money import IndiaCredit
from app.models.money_in import IncomingDeposit
from app.models.onboarding import OnboardingCase
from app.models.portfolio import Transaction
from app.models.tenant import Firm
from app.provenance import ledger

IN_TYPES = {"deposit", "transfer_in", "contribution"}
OUT_TYPES = {"withdrawal", "transfer_out"}
SCENARIOS = {
    "under_threshold": "Deposits kept under the reporting threshold",
    "in_and_out": "Money in and straight back out",
    "above_baseline": "Payments out above what was declared",
    "undeclared_third_party": "A third-party payment nobody declared",
    **conduct_scenarios.LABELS,
}
# The cash reporting line, in the firm's currency.
THRESHOLD = {"US": 10000, "NZ": int(law_figures.value("nz_aml_ptr_cash_threshold")), "IN": int(law_figures.value("in_pml_cash_threshold"))}
LOOKBACK_DAYS = 90
DECIDED_SHOWN_DAYS = LOOKBACK_DAYS + 30   # how long a decided alert stays listed; an undecided one has no limit
SAME_DEPOSIT_DAYS = 3                      # a recorded deposit and a book entry this close, same account and amount, are one
REGIMES = {
    "US": {"report": "SAR", "to": "FinCEN", "from": "detection", "days": 30, "no_subject_days": 60, "review_days": 90, "again_days": 120},
    # New Zealand (B-716): as soon as practicable and no later than the law figure's working days after the suspicion is
    # formed, to the Commissioner of Police; the Police Financial Intelligence Unit, through goAML, is the channel.
    "NZ": {"report": "SAR", "to": "the Commissioner of Police (the Police Financial Intelligence Unit, through goAML)", "from": "suspicion",
           "working_days": int(law_figures.value("nz_aml_sar_days")), "as_soon_as_practicable": True,
           "source": law_figures.get("nz_aml_sar_days").source, "aml_supervisor": "Department of Internal Affairs",
           "aml_supervisor_source": law_figures.get("nz_aml_single_supervisor_start").source},
    "IN": {"report": "STR", "to": "FIU-IND", "from": "suspicion", "working_days": int(law_figures.value("in_pml_str_working_days"))},
}
# A prescribed transaction report, where a market has one (B-716): New Zealand's lines and its day count, as law figures.
# The monitor names them; it files nothing, and no scenario here tells an international wire from a domestic one.
PRESCRIBED = {
    "NZ": {"report": "PTR", "to": "the Commissioner of Police", "test": "at or above",
           "cash_threshold": int(law_figures.value("nz_aml_ptr_cash_threshold")),
           "wire_threshold": int(law_figures.value("nz_aml_ptr_wire_threshold")),
           "report_working_days": int(law_figures.value("nz_aml_ptr_days")), "as_soon_as_practicable": True,
           "source": "; ".join(dict.fromkeys(law_figures.get(k).source for k in
                                             ("nz_aml_ptr_wire_threshold", "nz_aml_ptr_cash_threshold", "nz_aml_ptr_days")))},
}
_TIPPING = re.compile(r"suspicious|\bSARs?\b|\bSTRs?\b|investigat|monitoring|FinCEN|\bFIU\b|money laundering|reported (you|your)", re.I)


class MonitoringError(ValueError):
    """This cannot be recorded, with the reason."""


def _key(scenario: str, household_id, ids: list[str]) -> str:
    return f"{scenario}:{str(household_id)[:8]}:" + hashlib.sha1("|".join(sorted(ids)).encode()).hexdigest()[:16]


def _alert(scenario: str, moves: list[dict], figures: dict) -> dict:
    return {"scenario": scenario, "moves": moves, "figures": figures}


def _split(data: scenario_book.Data, direction: str) -> list[dict]:
    return sorted([m for m in data.moves if m["direction"] == direction], key=lambda m: m["on"])


def _under_threshold(data: scenario_book.Data, v: dict) -> tuple[list[dict], list[str]]:
    """Enough deposits close under the line within the window, together over it."""
    threshold = data.threshold
    near = [m for m in _split(data, "in") if threshold * v["near_pct"] / 100 <= m["amount"] < threshold]
    alerts, used = [], set()
    for i, m in enumerate(near):
        if m["id"] in used:
            continue
        group = [x for x in near[i:] if (x["on"] - m["on"]).days <= v["window_days"] and x["id"] not in used]
        if len(group) >= v["min_count"] and sum(x["amount"] for x in group) >= threshold:
            used |= {x["id"] for x in group}
            alerts.append(_alert("under_threshold", group, {"total": round(sum(x["amount"] for x in group), 2),
                                                            "count": len(group), "threshold": threshold}))
    return alerts, []


def _in_and_out(data: scenario_book.Data, v: dict) -> tuple[list[dict], list[str]]:
    """Most of a deposit paid out soon after it."""
    outs, alerts = _split(data, "out"), []
    for m in _split(data, "in"):
        after = [o for o in outs if 0 <= (o["on"] - m["on"]).days <= v["window_days"]]
        if after and sum(o["amount"] for o in after) * 100 >= v["paid_out_pct"] * m["amount"]:
            alerts.append(_alert("in_and_out", [m, *after], {"in": m["amount"], "out": round(sum(o["amount"] for o in after), 2),
                                                             "days": max((o["on"] - m["on"]).days for o in after)}))
    return alerts, []


def _above_baseline(data: scenario_book.Data, v: dict) -> tuple[list[dict], list[str]]:
    if data.baseline is None:
        return [], ["above_baseline: no expected activity on file"]
    wires = data.baseline.get("wires_per_year")
    if wires in (None, ""):
        return [], ["above_baseline: no expected payments per year on file"]
    days = v["lookback_days"]
    expected = float(wires) * days / 365
    line = max(v["times_expected"] * expected, expected + v["extra_payments"])
    # Every stretch of that many days held, not only the one ending today: an undecided alert does not age out (B-579).
    outs, alerts, used = _split(data, "out"), [], set()
    for i, m in enumerate(outs):
        if m["id"] in used:
            continue
        group = [x for x in outs[i:] if (x["on"] - m["on"]).days <= days and x["id"] not in used]
        if len(group) > line:
            used |= {x["id"] for x in group}
            alerts.append(_alert("above_baseline", group, {"payments": len(group), "expected": round(expected, 1), "days": days}))
    return alerts, []


def _third_party(data: scenario_book.Data, v: dict) -> tuple[list[dict], list[str]]:
    if data.baseline is None:
        return [], ["undeclared_third_party: no expected activity on file"]
    declared = data.baseline.get("third_party_payments")
    if declared is True:
        return [], []
    if declared is None:
        return [], ["undeclared_third_party: third-party payments not declared either way"]
    return [_alert("undeclared_third_party", [o], {"amount": o["amount"], "payee": o.get("payee")})
            for o in _split(data, "out") if o.get("third_party")], []


for _s in (
    scenario_book.Scenario("under_threshold", SCENARIOS["under_threshold"], (
        scenario_book.Value("near_pct", "A deposit counts from this share of the reporting line", 80, 50, 99, "percent"),
        scenario_book.Value("window_days", "Deposits this many days apart count together", 7, 1, 30, "days"),
        scenario_book.Value("min_count", "Deposits needed", 2, 2, 20, "count")), _under_threshold),
    scenario_book.Scenario("in_and_out", SCENARIOS["in_and_out"], (
        scenario_book.Value("paid_out_pct", "Share of the deposit paid out", 80, 50, 100, "percent"),
        scenario_book.Value("window_days", "Paid out within this many days", 14, 1, 30, "days")), _in_and_out),
    scenario_book.Scenario("above_baseline", SCENARIOS["above_baseline"], (
        scenario_book.Value("times_expected", "More than this many times the payments expected", 2, 1, 10, "times"),
        scenario_book.Value("extra_payments", "And more than the expected plus this many", 2, 0, 50, "count"),
        scenario_book.Value("lookback_days", "Counted over this many days", LOOKBACK_DAYS, 30, 120, "days")), _above_baseline),
    scenario_book.Scenario("undeclared_third_party", SCENARIOS["undeclared_third_party"], (), _third_party),
):
    scenario_book.register(_s)


def scenarios(moves: list[dict], baseline: dict | None, *, threshold: float, today: date,
              values: dict | None = None) -> tuple[list[dict], list[str]]:
    """Run every scenario over one household's movements. Returns the alerts and the scenarios not run, with why."""
    return scenario_book.run_all(scenario_book.Data(moves, baseline, threshold, today), values)


def alert_view(found: dict, household_id, household: str | None, values: dict) -> dict:
    """One raised alert as the queue, a preview and a carried alert show it, with the values it was raised on."""
    moves = found["moves"]
    ids = [i for m in moves for i in (m["id"], *m.get("also", ()))]
    return {"key": _key(found["scenario"], household_id, ids), "household_id": str(household_id),
            "household": household, "scenario": found["scenario"], "label": scenario_book.label(found["scenario"]),
            "figures": found["figures"], "first_on": min(m["on"] for m in moves).isoformat(),
            "last_on": max(m["on"] for m in moves).isoformat(), "moves": [{**m, "on": m["on"].isoformat()} for m in moves],
            "values": dict(values)}


def _add_working_days(start: date, n: int) -> date:
    d = start
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def clock(inv: AmlInvestigation, code: str, today: date) -> dict:
    """When the report is due, from the market's regime."""
    regime = REGIMES.get(code)
    if regime is None:
        return {"regime": None, "due": None, "says": f"No reporting clock is set for {code or 'this market'}."}
    out = {"regime": {k: v for k, v in regime.items()}, "due": None, "review_due": None, "again_due": None}
    if inv.reported_on and regime.get("review_days"):
        out["review_due"] = (inv.reported_on + timedelta(days=regime["review_days"])).isoformat()
        out["again_due"] = (inv.reported_on + timedelta(days=regime["again_days"])).isoformat()
    if inv.reported_on:
        return out
    if regime["from"] == "detection":
        due = inv.detected_on + timedelta(days=regime["days"] if inv.subject_known else regime["no_subject_days"])
    elif inv.suspicion_on:
        due = _add_working_days(inv.suspicion_on, regime["working_days"])
    else:
        return {**out, "says": "The clock starts when suspicion is formed; that is not recorded."}
    out["due"] = due.isoformat()
    out["days_left"] = (due - today).days
    if regime.get("working_days"):
        out["assumes"] = "Working days are weekdays; public holidays are not counted, so a holiday in the period makes the real day later."
    return out


async def _households(session: AsyncSession, firm_id: uuid.UUID) -> tuple[dict, dict]:
    """account id -> household id, and household id -> name."""
    mandates = (await session.execute(select(Mandate).where(Mandate.firm_id == firm_id))).scalars().all()
    owners = await _mandate_households(session, firm_id, list(mandates))
    accounts = (await session.execute(select(Account).where(Account.firm_id == firm_id))).scalars().all()
    names = {h.id: h.name for h in (await session.execute(select(Household).where(Household.firm_id == firm_id))).scalars().all()}
    return {a.id: owners.get(a.mandate_id) for a in accounts}, names


async def _baselines(session: AsyncSession, firm_id: uuid.UUID) -> dict:
    """household id -> the expected activity its onboarding recorded."""
    out = {}
    for c in (await session.execute(select(OnboardingCase).where(OnboardingCase.firm_id == firm_id))).scalars().all():
        hid = (c.materialized or {}).get("household_id")
        cdd = (c.intake or {}).get("cdd")
        if hid and cdd:
            out[uuid.UUID(str(hid))] = cdd
    return out


async def _moves(session: AsyncSession, firm_id: uuid.UUID, account_household: dict) -> dict:
    """household id -> every money movement held, each once."""
    paid = (await session.execute(select(CashRequest).where(CashRequest.firm_id == firm_id, CashRequest.status == "paid",
                                                            CashRequest.paid_on.is_not(None))
                                  .order_by(CashRequest.paid_on, CashRequest.id))).scalars().all()
    requests = {str(r.id) for r in paid}
    booked: dict[str, list[str]] = {}          # cash request id -> the book entry written when it was recorded paid
    rows: list[tuple] = []                     # (account id, movement, when it was first recorded)
    for t in (await session.execute(select(Transaction).where(Transaction.firm_id == firm_id, Transaction.txn_type.in_(IN_TYPES | OUT_TYPES))
                                    .order_by(Transaction.trade_date, Transaction.id))).scalars().all():
        request = str((t.lineage or {}).get("request_id"))
        if request in requests:
            booked.setdefault(request, []).append(f"t:{t.id}")
            continue
        rows.append((t.account_id, {"id": f"t:{t.id}", "on": t.trade_date, "amount": abs(float(t.amount)),
                                    "direction": "in" if t.txn_type in IN_TYPES else "out", "kind": t.txn_type}, t.created_at))
    for r in paid:
        # Both ids stay in the alert's key, so an alert decided when the two were read apart stays decided.
        also = booked.get(str(r.id))
        rows.append((r.account_id, {"id": f"c:{r.id}", "on": r.paid_on, "amount": float(r.amount), "direction": "out", "kind": r.kind,
                                    "third_party": r.third_party, "payee": r.payee, **({"also": also} if also else {})}, r.created_at))
    details = {c.deposit_id: c for c in (await session.execute(select(IndiaCredit).where(IndiaCredit.firm_id == firm_id))).scalars().all()}
    unmatched = [i for i, (_, m, _at) in enumerate(rows) if m["direction"] == "in"]
    for d in (await session.execute(select(IncomingDeposit).where(IncomingDeposit.firm_id == firm_id)
                                    .order_by(IncomingDeposit.received_on, IncomingDeposit.id))).scalars().all():
        c = details.get(d.id)
        # A returned deposit stays: what was paid out against it is still to be explained, and an open alert does not vanish.
        move = {"id": f"d:{d.id}", "on": d.received_on, "amount": float(d.amount), "direction": "in", "kind": c.rail if c else d.method,
                **({"payer": c.payer_name} if c else {}), **({"returned": True} if d.returned_on else {})}
        same = [i for i in unmatched if rows[i][0] == d.account_id and abs(rows[i][1]["amount"] - move["amount"]) < 0.005
                and abs((rows[i][1]["on"] - d.received_on).days) <= SAME_DEPOSIT_DAYS]
        if not same:
            rows.append((d.account_id, move, d.created_at))
            continue
        i = min(same, key=lambda i: abs((rows[i][1]["on"] - d.received_on).days))
        unmatched.remove(i)
        # Whichever was recorded first keeps its identity, so the later record does not raise a decided alert again.
        if d.created_at and rows[i][2] and d.created_at < rows[i][2]:
            rows[i] = (d.account_id, move, d.created_at)
    by: dict = {}
    for account_id, move, _at in rows:
        hid = account_household.get(account_id)
        if hid:
            by.setdefault(hid, []).append(move)
    return by


def _view_inv(inv: AmlInvestigation, name: str | None, code: str, today: date) -> dict:
    return {"id": str(inv.id), "household_id": str(inv.household_id), "household": name, "status": inv.status, "detected_on": inv.detected_on.isoformat(),
            "subject_known": inv.subject_known, "suspicion_on": inv.suspicion_on.isoformat() if inv.suspicion_on else None,
            "reported_on": inv.reported_on.isoformat() if inv.reported_on else None, "report_reference": inv.report_reference,
            "steps": inv.steps or [], "clock": clock(inv, code, today),
            "chronology": sorted((f for s in inv.steps or [] for f in s.get("chronology") or []), key=lambda f: f["on"]),
            "principal_officer": next((s["principal_officer"] for s in reversed(inv.steps or []) if s.get("principal_officer")), None),
            "exit": next((s for s in reversed(inv.steps or []) if s.get("step") == "exit_decision"), None)}


async def inputs(session: AsyncSession, firm_id: uuid.UUID) -> tuple[dict, dict, date]:
    """What the scenarios read: household id -> `scenario_book.Data`, household names, and the first movement's day."""
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    threshold = _cash_line(firm)
    account_household, names = await _households(session, firm_id)
    baselines = await _baselines(session, firm_id)
    moves = await _moves(session, firm_id, account_household)
    extra = await conduct_scenarios.load(session, firm, account_household)
    data = {hid: scenario_book.Data(moves.get(hid, []), baselines.get(hid), threshold, today, extra.get(hid, {}))
            for hid in {**moves, **extra}}
    since = min((m["on"] for rows in moves.values() for m in rows), default=today)
    return data, names, since


def _cash_line(firm: Firm) -> float:
    return float((firm.settings or {}).get("cash_reporting_threshold") or THRESHOLD.get(markets.code(firm.jurisdiction), 10000))


async def for_firm(session: AsyncSession, firm_id: uuid.UUID, *, household_id: uuid.UUID | None = None) -> dict:
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    code = markets.code(firm.jurisdiction)
    threshold = _cash_line(firm)
    data, names, _since = await inputs(session, firm_id)
    values = {k: v["values"] for k, v in (await scenario_book.in_force(session, firm_id)).items()}
    decided = await surveillance_cases.standing_decisions(session, firm_id)
    outcomes = await surveillance_cases.outcomes(session, firm_id, "alert")
    shown_from = today - timedelta(days=DECIDED_SHOWN_DAYS)
    raised: dict[str, dict] = {}
    not_run = {}
    for hid, d in data.items():
        if household_id is not None and hid != household_id:
            continue
        found, skipped = scenario_book.run_all(d, values)
        if skipped:
            not_run[str(hid)] = skipped
        for a in found:
            row = alert_view(a, hid, names.get(hid), values.get(a["scenario"], {}))
            if row["key"] not in decided or row["last_on"] >= shown_from.isoformat():
                raised[row["key"]] = row
    alerted = {a["household_id"] for a in raised.values()}
    # Still to be decided though today's values or window no longer raise them: carried through a change of values, or
    # closed once and reopened by a quality check.
    kept = [{**a, "carried": True} for a in await scenario_book.carried(session, firm_id)]
    void = await surveillance_cases.reopened_decisions(session, firm_id)
    if void:
        for d in (await session.execute(select(AlertDecision).where(AlertDecision.firm_id == firm_id, AlertDecision.id.in_(void)))).scalars().all():
            kept.append({"key": d.alert_key, "household_id": str(d.household_id), "household": names.get(d.household_id),
                         "scenario": d.scenario, "label": scenario_book.label(d.scenario), **(d.facts or {}), "reopened": True})
    for a in kept:
        if a["key"] in raised:
            if a.get("reopened"):
                raised[a["key"]]["reopened"] = True
        elif a["key"] not in decided and (household_id is None or a["household_id"] == str(household_id)):
            raised[a["key"]] = a
    alerts = []
    for key, a in raised.items():
        d = decided.get(key)
        alerts.append({**a, "decision": {"decision": d.decision, "reason": d.reason, "by": d.decided_by,
                                         "outcome": (outcomes.get(key) or {}).get("outcome")} if d else None})
    q = select(AmlInvestigation).where(AmlInvestigation.firm_id == firm_id)
    if household_id is not None:
        q = q.where(AmlInvestigation.household_id == household_id)
    investigations = [_view_inv(i, names.get(i.household_id), code, today) for i in (await session.execute(q)).scalars().all()]
    open_alerts = [a for a in alerts if a["decision"] is None]
    # Households with something recent to read, or with an alert still listed.
    scanned = len([h for h, d in data.items() if (household_id is None or h == household_id)
                   and (str(h) in alerted or any(x["on"] >= shown_from for x in [*d.moves, *d.extra.get("fund_trades", [])]))])
    from app.aurea_core import fiu_reports

    return {"fiu": await fiu_reports.overview(session, firm), "alerts": sorted(alerts, key=lambda a: (a["decision"] is not None, a["last_on"]), reverse=False),
            "investigations": sorted(investigations, key=lambda i: (i["status"] != "open", i["clock"].get("due") or "9999")),
            "summary": {"open_alerts": len(open_alerts), "households_scanned": scanned,
                        "alert_rate_pct": round(100 * len(alerted) / scanned, 1) if scanned else None,
                        "open_investigations": sum(1 for i in investigations if i["status"] == "open"),
                        "reports_due_7_days": sum(1 for i in investigations if i["clock"].get("days_left") is not None and i["clock"]["days_left"] <= 7)},
            "not_run": not_run, "threshold": threshold, "regime": REGIMES.get(code), "prescribed": PRESCRIBED.get(code), "market": code,
            "as_of": today.isoformat(),
            "household_id": str(household_id) if household_id else None}


# ── Decisions ────────────────────────────────────────────────────────────────

async def prepare_alert(session: AsyncSession, firm_id: uuid.UUID, *, alert_key: str | None, decision: str | None, reason: str | None,
                        subject_known: bool | None = None, outcome: str | None = None) -> dict:
    view = await for_firm(session, firm_id)
    alert = next((a for a in view["alerts"] if a["key"] == (alert_key or "").strip()), None)
    if alert is None:
        raise MonitoringError("No such alert: read the monitoring queue for its key.")
    if alert["decision"]:
        raise MonitoringError(f"Already decided: {alert['decision']['decision']} by {alert['decision']['by']}.")
    decision = (decision or "").strip().lower()
    if decision not in ("closed", "escalated"):
        raise MonitoringError("An alert is closed, with the reason it is explained, or escalated to an investigation.")
    why = (reason or "").strip()
    if len(why) < 15:
        raise MonitoringError("Give the reason, as you would to an examiner: what explains it, or what does not.")
    said = None
    if (outcome or "").strip():
        if decision != "closed":
            raise MonitoringError("An escalated alert's outcome is recorded once its investigation is reported or closed.")
        try:
            said = surveillance_cases.outcome_of(outcome)
        except surveillance_cases.CaseError as exc:
            raise MonitoringError(str(exc))
    hid = uuid.UUID(alert["household_id"])
    existing = (await session.execute(select(AmlInvestigation).where(AmlInvestigation.household_id == hid,
                                                                      AmlInvestigation.status == "open"))).scalars().first()
    return {"alert": alert, "decision": decision, "outcome": said, "reason": why, "household_id": hid, "joins": existing,
            "subject_known": True if subject_known is None else bool(subject_known)}


async def decide_alert(session: AsyncSession, firm_id: uuid.UUID, *, by: str, **terms) -> dict:
    r = await prepare_alert(session, firm_id, **terms)
    a = r["alert"]
    inv = None
    if r["decision"] == "escalated":
        inv = r["joins"]
        if inv is None:
            inv = AmlInvestigation(firm_id=firm_id, household_id=r["household_id"], detected_on=date.fromisoformat(a["last_on"]),
                                   subject_known=r["subject_known"], opened_by=by, steps=[])
            session.add(inv)
            await session.flush()
        inv.steps = [*(inv.steps or []), {"step": "alert_added", "alert": a["key"], "scenario": a["scenario"], "by": by,
                                          "on": firm_time.today(await session.get(Firm, firm_id)).isoformat(), "note": r["reason"]}]
    row = AlertDecision(firm_id=firm_id, household_id=r["household_id"], alert_key=a["key"], scenario=a["scenario"], decision=r["decision"],
                        reason=r["reason"], facts={k: a.get(k) for k in ("figures", "moves", "first_on", "last_on", "values")},
                        investigation_id=inv.id if inv else None, decided_by=by)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="aml_alert_decided", actor=by,
                              content={"alert": a["key"], "decision": r["decision"], "investigation": str(inv.id) if inv else None})
    if r["outcome"]:
        await surveillance_cases.add_outcome(session, await session.get(Firm, firm_id), subject_kind="alert", subject_ref=a["key"],
                                             scenario=a["scenario"], household_id=r["household_id"], decision_id=row.id,
                                             result=r["outcome"], reason=r["reason"], by=by)
    return await for_firm(session, firm_id)


STEPS = ("suspicion_formed", "reported", "no_report", "continuing_review", "exit_decision", "closed", "facts")
# B-573: the steps a determination's facts chronology goes with, or "facts" on its own.
CHRONOLOGY_STEPS = ("suspicion_formed", "reported", "no_report", "facts")


def _chronology(given, today: date) -> list[dict]:
    """Each fact with the day it happened and where it is shown, in date order."""
    if given in (None, "", []):
        return []
    shape = "The chronology is a list of facts, each {on: YYYY-MM-DD, fact, source}."
    if isinstance(given, str):
        try:
            given = json.loads(given)
        except ValueError:
            raise MonitoringError(shape)
    if not isinstance(given, list) or not all(isinstance(f, dict) for f in given):
        raise MonitoringError(shape)
    if len(given) > 40:
        raise MonitoringError("Record at most 40 facts in one step.")
    out = []
    for item in given:
        try:
            day = date.fromisoformat(str(item.get("on") or "").strip())
        except ValueError:
            raise MonitoringError("Each fact carries the day it happened, YYYY-MM-DD.")
        if day > today:
            raise MonitoringError("A fact cannot be dated in the future.")
        fact, source = str(item.get("fact") or "").strip(), str(item.get("source") or "").strip()
        if not 8 <= len(fact) <= 500:
            raise MonitoringError("Each fact says what happened, in 8 to 500 characters.")
        if not 4 <= len(source) <= 300:
            raise MonitoringError("Each fact names its source: the statement, record or document that shows it.")
        out.append({"on": day.isoformat(), "fact": fact, "source": source})
    return sorted(out, key=lambda f: f["on"])


async def prepare_step(session: AsyncSession, firm_id: uuid.UUID, *, investigation_id: uuid.UUID, step: str | None, on: date | None,
                       note: str | None, reference: str | None = None, attendees: list[str] | None = None, outcome: str | None = None,
                       minutes: str | None = None, chronology=None) -> dict:
    inv = await session.get(AmlInvestigation, investigation_id)
    if inv is None or inv.firm_id != firm_id:
        raise MonitoringError("Investigation not found.")
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    step = (step or "").strip().lower()
    if step not in STEPS:
        raise MonitoringError(f"The step is one of {', '.join(STEPS)}.")
    day = on or today
    if day > today:
        raise MonitoringError("Nothing is recorded ahead of the day it happened.")
    text = (note or "").strip()
    if len(text) < 15:
        raise MonitoringError("Say what was weighed, as you would to an examiner.")
    if inv.status == "closed":
        raise MonitoringError("This investigation is closed.")
    entry = {"step": step, "on": day.isoformat(), "note": text}
    facts = _chronology(chronology, today)
    if facts and step not in CHRONOLOGY_STEPS:
        raise MonitoringError(f"A facts chronology goes with {', '.join(CHRONOLOGY_STEPS)}.")
    if step == "facts" and not facts:
        raise MonitoringError("Give the facts of the chronology, each with its day and source.")
    if facts:
        entry["chronology"] = facts
    if markets.code(firm.jurisdiction) == "IN" and step in ("suspicion_formed", "reported", "no_report"):
        from app.aurea_core import fiu_reports

        officer = fiu_reports.officers(firm)["principal_officer"]
        if not officer:
            raise MonitoringError("The firm has no Principal Officer recorded, who answers for a suspicious transaction report: the admin "
                                  "records it with the firm's registration details (record_sebi_registration).")
        entry["principal_officer"] = officer
    if step == "reported":
        if not (reference or "").strip():
            raise MonitoringError("A report is recorded with the filing's own reference.")
        entry["reference"] = reference.strip()
    if step == "no_report" and inv.reported_on:
        raise MonitoringError("A report has been filed; record a continuing review instead.")
    if step == "continuing_review" and not inv.reported_on:
        raise MonitoringError("A continuing review follows a filed report.")
    if step == "exit_decision":
        people = [p.strip() for p in (attendees or []) if p.strip()]
        if len(set(p.lower() for p in people)) < 2:
            raise MonitoringError("An exit is decided by a forum: name at least two people who took part.")
        if (outcome or "").strip().lower() not in ("exit", "retain"):
            raise MonitoringError("The forum's outcome is exit or retain.")
        if len((minutes or "").strip()) < 5:
            raise MonitoringError("Say where the forum's minutes are filed.")
        entry.update({"attendees": people, "outcome": outcome.strip().lower(), "minutes": minutes.strip()})
    return {"investigation": inv, "entry": entry, "day": day, "firm": firm}


async def record_step(session: AsyncSession, firm_id: uuid.UUID, *, by: str, **terms) -> dict:
    r = await prepare_step(session, firm_id, **terms)
    inv, entry, day = r["investigation"], {**r["entry"], "by": by}, r["day"]
    if entry["step"] == "suspicion_formed" and inv.suspicion_on is None:
        inv.suspicion_on = day
    if entry["step"] == "reported":
        inv.reported_on, inv.report_reference, inv.status = day, entry["reference"], "reported"
        inv.suspicion_on = inv.suspicion_on or day
    if entry["step"] in ("no_report", "closed"):
        inv.status = "closed"
    inv.steps = [*(inv.steps or []), entry]
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="aml_investigation_step", actor=by,
                              content={"investigation": str(inv.id), "step": entry["step"], "on": entry["on"],
                                       **({"facts": len(entry["chronology"])} if entry.get("chronology") else {})})
    return await for_firm(session, firm_id)


async def tipping_off(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID, body: str) -> None:
    """Refuse words to a client that would tell them they are being looked at."""
    open_inv = (await session.execute(select(AmlInvestigation.id).where(AmlInvestigation.firm_id == firm_id, AmlInvestigation.household_id == household_id,
                                                                         AmlInvestigation.status.in_(("open", "reported"))))).first()
    if open_inv and _TIPPING.search(body or ""):
        raise MonitoringError("This message cannot be sent as written: a message to a client that mentions monitoring, an investigation or a "
                              "report goes to compliance first. Rewrite it without that.")
