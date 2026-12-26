"""The audit binder (B-562, L200-7 India sections 8 and 10: the mock audit).

One read, for a period, over the auditor's sample frame: what each register holds and each thing it shows as not on file.
**Every figure and every state is the owning module's**: nothing here decides when a profile is stale, an approval expired or
a complaint late, and nothing is worked out or repaired.

    period      the one given, or the named audit's own, else this financial year; never past the firm's today. A register
                of events (advice, bills, complaints) is read for the period. A standing register (capacity, certificates,
                profiles) is read as it stands on the day, because it keeps no state for an earlier one, and says so.
    section     "gaps listed", "no gap listed", "not assessed" (nothing on file to read) or "not applicable". No section
                and no binder is ever called complete, clean or compliant.
    restricted  suspicious-report timeliness, the FIU-IND returns and monitoring alerts are compliance's alone. They are
                kept apart in a frozen binder and left out of anyone else's read and download. No client or household is
                named in the suspicious-report rows.
    frozen      compliance keeps the binder as it reads on a day: a reference and a fingerprint, added and never edited,
                downloadable as it was whatever the registers say later.

Compliance reads and freezes; a branch leader reads. Nobody else, and no client.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import uuid
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import (ad_approval, ad_library, advice_citations, advice_practice, adviser_certification, associations,
                            audit_findings, billing, capacity_register, communications, complaints, compliance_calendar,
                            compliance_program, consents, fee_file, fee_review, firm_time, fiu_reports, india_agreements,
                            markets, pmla_supervision, pre_advice, profile_refresh, regulatory_changes, segregation_control,
                            surveillance_cases)
from app.models.advice_file import AdviceRecommendation
from app.models.aml_monitoring import AmlInvestigation
from app.models.audit_binder import AuditBinderSnapshot
from app.models.billing import Invoice
from app.models.enums import UserRole
from app.models.graph import Household
from app.models.identity import User
from app.models.tenant import Firm
from app.provenance import ledger

READERS = ("compliance", "branch_leader")
RECORDERS = ("compliance",)
RESTRICTED_READERS = ("compliance",)
NOT_APPLICABLE = "The audit binder is assembled for a firm holding an Indian licence."
REFUSED_READ = "The audit binder is read by compliance and a branch leader."
REFUSED_FREEZE = "A binder is frozen by compliance."
NOT_COMPLIANT = ("What each register holds and what it shows as not on file. A section with no gap listed is not a statement "
                 "that anything is in order, and nothing here says the firm complies with anything.")
STATES = {"gaps": "Gaps listed", "none_listed": "No gap listed", "not_assessed": "Not assessed",
          "not_applicable": "Not applicable"}
AT_PERIOD, AT_TODAY = "period", "today"


class BinderError(ValueError):
    """A binder that cannot be read or frozen, with the reason."""


def _may(actor: User | None, firm: Firm, roles: tuple, words: str) -> None:
    if actor is None or actor.firm_id != firm.id or str(actor.role) not in roles:
        raise BinderError(words)


def _day(value: Any, label: str) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        raise BinderError(f"{label} must be a date, YYYY-MM-DD.")


class _Period:
    def __init__(self, start: date, end: date):
        self.start, self.end = start, end

    def has(self, value: Any) -> bool:
        if not value:
            return False
        day = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
        return self.start <= day <= self.end


async def scope(session: AsyncSession, firm: Firm, *, period_from: Any = None, period_to: Any = None, audit: Any = None) -> dict:
    """The period and sample frame a binder is read over."""
    today = firm_time.today(firm)
    start, end = _day(period_from, "period_from"), _day(period_to, "period_to")
    engagement = None
    if audit not in (None, ""):
        if start or end:
            raise BinderError("Name the audit or give a period, not both: an audit is read over its own period.")
        try:
            engagement = await audit_findings.engagement(session, firm.id, audit)
        except audit_findings.FindingError as exc:
            raise BinderError(str(exc))
        start, end = engagement.period_from, engagement.period_to
    end = min(end or today, today)
    if start is None:
        start = markets.tax_year(markets.for_firm(firm), end)["start"]
    if start > today:
        raise BinderError("The period has not started.")
    if start.year < 2000:
        raise BinderError("Give a period that starts in 2000 or later.")
    if start > end:
        raise BinderError("The period runs from period_from to period_to.")
    return {"period": _Period(start, end), "today": today, "audit": engagement.reference if engagement else None,
            "frame": [dict(f) for f in (engagement.sample_frame or [])] if engagement else []}


# ── One section ──────────────────────────────────────────────────────────────

def _row(subject: Any, detail: Any) -> dict:
    return {"subject": str(subject or "Firm"), "detail": " ".join(str(detail).split())}


def _section(key: str, label: str, area: str, basis: str, *, figures: list = (), gaps: list = (), records: list = (),
             population: int | None = None, applies: bool = True) -> dict:
    gaps, records = list(gaps), list(records)
    held = len(records) if population is None else population
    state = "not_applicable" if not applies else "gaps" if gaps else "not_assessed" if not held else "none_listed"
    return {"key": key, "label": label, "area": area, "basis": basis, "state": state,
            "figures": [{"label": k, "value": "not assessed" if v is None else v} for k, v in figures],
            "gaps": gaps, "records": records}


def _na(key: str, label: str, area: str, basis: str) -> dict:
    return _section(key, label, area, basis, applies=False)


# ── The sections, each from its own module ───────────────────────────────────

# The pre-advice gate's checks (`pre_advice.status`) are shared out: the agreement and the risk profile to their own
# sections, every other to the consent registry's.
_NOT_CONSENT = ("agreement", "risk_profile", "family")


def _check_rows(gated: list[dict], keys) -> tuple[list, list]:
    gaps, records = [], []
    for g in gated:
        for c in g["checks"]:
            if not keys(c["key"]):
                continue
            records.append(_row(g["household"], f"{c['label']}: {c['detail']}"))
            if c["state"] == "fail":
                gaps.append(_row(g["household"], f"{c['label']}: {c['detail']}"))
    return gaps, records


async def _agreements(session, firm, p: _Period, gated) -> dict:
    gaps, records = _check_rows(gated, lambda k: k == "agreement")
    other = await india_agreements.overview(session, firm)
    names = {"pms_not_on_file": "PMS items not on file", "pms_breaches": "PMS items outside the rule",
             "aif_missing": "AIF items not on file", "broking_missing": "Broking and demat items not on file",
             "commission_missing": "Commission disclosure not on file", "missing_euin": "Fund orders with no EUIN or declaration",
             "schemes_not_given": "Scheme documents not given", "nri_issues": "NRI checklist items open"}
    for h in other.get("households", []):
        open_ = [f"{label}: {int(h['counts'][k])}" for k, label in names.items() if h["counts"].get(k)]
        if open_:
            gaps.append(_row(h["household"], "; ".join(open_)))
        records.append(_row(h["household"], "Relationships: " + (", ".join(h["relationships"]) or "none read")))
    return _section("agreements", "Agreements", "agreements", AT_TODAY, gaps=gaps, records=records,
                    figures=[("Households on the adviser's track", len(gated))], population=len(records))


async def _profiles(session, firm, p, gated) -> dict:
    view = await profile_refresh.view(session, firm)
    if not view["applies"]:
        return _na("risk_profiles", "Risk profiles", "risk_profiles", AT_TODAY)
    gaps, records, unasked = [], [], set()
    for r in view["profiles"]:
        who = r["household"] + (f", {r['of']}" if r["of"] else "")
        records.append(_row(who, f"{r['indicated'] or 'no questionnaire'}; answered {r['answered_on'] or 'not on file'}; "
                                 f"refresh due {r['due_on'] or 'not assessed'}"))
        if r["state"] == "overdue":
            gaps.append(_row(who, f"Refresh past its day {r['due_on']}"))
        elif r["state"] == "not_taken":
            unasked.add(r["household"])
            gaps.append(_row(who, "No complete questionnaire on file"))
    if view["profiles"] and not view["cycle"]:
        gaps.append(_row("Firm", "No refresh cycle recorded: due dates not assessed"))
    consent, _ = _check_rows([g for g in gated if g["household"] not in unasked], lambda k: k == "risk_profile")
    c = view["counts"]
    return _section("risk_profiles", "Risk profiles", "risk_profiles", AT_TODAY, gaps=gaps + consent, records=records,
                    figures=[("Profiles in force", len(view["profiles"]) - c["not_taken"]),
                             ("Past refresh", c["overdue"] if view["cycle"] else None),
                             ("Cycle (months)", view["cycle"]["months"] if view["cycle"] else None)])


async def _advice(session, firm, p: _Period) -> dict:
    if not advice_practice.applies(firm):
        return _na("suitability", "Advice files", "suitability", AT_PERIOD)
    recs = (await session.execute(select(AdviceRecommendation).where(
        AdviceRecommendation.firm_id == firm.id, AdviceRecommendation.recommended_on >= p.start,
        AdviceRecommendation.recommended_on <= p.end).order_by(AdviceRecommendation.recommended_on,
                                                               AdviceRecommendation.id))).scalars().all()
    homes = {h.id: h.name for h in (await session.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
    gates: dict = {}
    gaps, records, cited = [], [], 0
    for rec in recs:
        c = await advice_practice._checks(session, firm, rec, gates)
        who = f"{homes.get(rec.household_id)}, {rec.recommended_on.isoformat()}"
        records.append(_row(who, f"{rec.category}: {rec.recommendation[:200]}; risk profile {c['risk_profile']}; "
                                 f"product facts {advice_citations.STATES[c['product_facts']]}; alternatives {c['alternatives']}; "
                                 f"client's decision {c['decision'] or 'not recorded'}; {advice_citations.text(rec.product_citations)}"))
        missing = []
        if c["risk_profile"] in ("not_kept", "not_on_file"):
            missing.append("risk profile " + c["risk_profile"].replace("_", " "))
        elif not c["consented_when_advised"]:
            missing.append("profile not consented when advised")
        if c.get("risk_refresh") == "past_refresh":
            missing.append("profile past refresh when advised")
        if c["product_facts"] != "cited":
            missing.append("product facts " + advice_citations.STATES[c["product_facts"]])
        else:
            cited += 1
        if not c["alternatives"]:
            missing.append("no alternative recorded")
        if not c["decision"]:
            missing.append("client's decision not recorded")
        if missing:
            gaps.append(_row(who, f"{rec.category}: " + "; ".join(missing)))
    sample = await advice_practice.overview(session, firm)
    drawn = [a for a in sample["audits"] if p.has(a["drawn_on"])]
    for a in drawn:
        if a["drawn"] > a["reviewed"]:
            gaps.append(_row(f"Sample {a['seq']}", f"{a['drawn'] - a['reviewed']} drawn file(s) with no result"))
    return _section("suitability", "Advice files", "suitability", AT_PERIOD, gaps=gaps, records=records,
                    figures=[("Recommendations", len(recs)), ("Product facts cited", cited if recs else None),
                             ("Sample draws", len(drawn)), ("Sampled files with a finding", sum(a["with_findings"] for a in drawn))])


async def _comms(session, firm, p: _Period) -> dict:
    view = await communications.overview(session, firm, UserRole.BRANCH_LEADER.value)
    if not view["applies"]:
        return _na("communications", "Advice outside Astra", "suitability", AT_PERIOD)
    records = [_row(r["household"], f"{r['reference']} {r['channel_label']} {r['happened_on']} by {r['given_by']}; "
                                    f"kept as {r['stored_form_label']} at {r['stored_at']}")
               for r in view["records"] if not r["set_aside"] and p.has(r["happened_on"])]
    advice = len(records)
    gaps = []
    for a in view["attestations"]:
        if a["answer"] == "not_all" and not a["set_aside"] and a["to"] >= p.start.isoformat() and a["from"] <= p.end.isoformat():
            gaps.append(_row(a["name"], f"Attested not all on record, {a['from']} to {a['to']}"))
    for person in view["people"]:
        records.append(_row(person["name"], f"{person['answer_label']}; attested to {person['attested_to'] or 'never'}"))
        if person["state"] == "overdue":
            gaps.append(_row(person["name"], f"Attestation past its day {person['due_on']}"))
        elif person["attested_to"] is None:
            gaps.append(_row(person["name"], "Never attested"))
    if view["people"] and not view["cycle"]:
        gaps.append(_row("Firm", "No attestation cycle recorded"))
    return _section("communications", "Advice outside Astra", "suitability", AT_PERIOD, gaps=gaps, records=records,
                    figures=[("Records in the period", advice)])


async def _fees(session, firm, p: _Period) -> dict:
    if not fee_file.applies(firm):
        return _na("fees", "Fee computations", "fees", AT_PERIOD)
    market = markets.for_firm(firm)
    billed = (await session.execute(select(func.count()).select_from(Invoice).where(
        Invoice.firm_id == firm.id, Invoice.kind == "invoice", Invoice.period_end >= p.start,
        Invoice.period_end <= p.end, Invoice.status.in_(billing.STANDING)))).scalar_one()
    gaps, records, years, day = [], [], [], p.start
    while day <= p.end:
        year = markets.tax_year(market, day)
        years.append(year)
        day = date.fromordinal(year["end"].toordinal() + 1)
    run = 0
    for year in years:
        view = await fee_review.view(session, firm.id, financial_year=year["label"])
        review = view["review"]
        if review is None:
            bills = (await session.execute(select(func.count()).select_from(Invoice).where(
                Invoice.firm_id == firm.id, Invoice.kind == "invoice", Invoice.period_end >= year["start"],
                Invoice.period_end <= year["end"], Invoice.status.in_(billing.STANDING)))).scalar_one()
            if bills:
                gaps.append(_row(f"FY {year['label']}", f"{bills} bill(s) and no recalculation on file"))
            continue
        run += 1
        records.append(_row(f"FY {year['label']}", f"Recalculated as of {review['as_of']} by {review['run_by']}; "
                                                   f"{len(view['lines'])} line(s)"))
        for line in view["lines"]:
            text = f"FY {year['label']}: {line['label']}: {line['detail']} ({line['state'].replace('_', ' ')})"
            records.append(_row(line["family"], text))
            if line["state"] in ("open", "to_reimburse"):
                gaps.append(_row(line["family"], text))
    return _section("fees", "Fee computations", "fees", AT_PERIOD, gaps=gaps, records=records,
                    figures=[("Bills in the period", billed), ("Years recalculated", f"{run} of {len(years)}")],
                    population=billed + len(records))


async def _consents(session, firm, p: _Period, gated) -> dict:
    registry = await consents.registry(session, firm.id)
    gaps, _ = _check_rows(gated, lambda k: k not in _NOT_CONSENT)
    records = [_row(r["client"], f"{r['label']} {r['status']} {r['given_on']} by {r['method']}: {r['evidence']}")
               for r in registry["records"] if r["given_on"] <= p.end.isoformat()]
    for r in registry["redeliveries_due"]:
        gaps.append(_row(r["account"], f"{r['doc_type']} due again {r['due']}"))
    given = sum(1 for r in registry["records"] if p.has(r["given_on"]))
    return _section("consents", "Consent registry", "consents", AT_TODAY, gaps=gaps, records=records,
                    figures=[("On file to the period's end", len(records)), ("Given in the period", given)])


async def _complaints(session, firm, p: _Period) -> dict:
    view = await complaints.overview(session, firm)
    if not view["applies"]:
        return _na("complaints", "Complaint register", "complaints", AT_PERIOD)
    mine = [c for c in view["complaints"] if c["received_on"] <= p.end.isoformat()
            and (c["received_on"] >= p.start.isoformat() or not c["closed_on"] or c["closed_on"] >= p.start.isoformat())]
    gaps, records = [], []
    for c in mine:
        who = f"{c['reference']} {c['complainant']}"
        records.append(_row(who, f"{c['category_label']}; received {c['received_on']}; {c['status'].replace('_', ' ')}"
                                 f"{' ' + c['closed_on'] if c['closed_on'] else ''}; limit {c['due_on']}"))
        found = []
        if c["status"] == "overdue":
            found.append(f"past the limit {c['due_on']}")
        if c["resolved_late"]:
            found.append(f"resolved after the limit, {c['days_taken']} days")
        if c["ack_late"] or c["ack_state"] == "ack_overdue":
            found.append("acknowledgement late")
        if c["past_target"]:
            found.append(f"past the firm's target {c['target_on']}")
        if c["record_missing"]:
            found.append(f"{c['record_missing'].lower()} not linked")
        if found:
            gaps.append(_row(who, "; ".join(found)))
    return _section("complaints", "Complaint register", "complaints", AT_PERIOD, gaps=gaps, records=records,
                    figures=[("Complaints", len(mine)), ("Resolved after the limit", sum(1 for c in mine if c["resolved_late"]))])


async def _adverts(session, firm, p: _Period) -> dict:
    if not ad_approval.applies(firm):
        return _na("advertisements", "Advertisement approvals", "advertisements", AT_TODAY)
    view = await ad_approval.overview(session, firm, limit=100_000)
    library = await ad_library.load(session, firm)
    gaps, records = [], []
    for s in view["submissions"]:
        v = s["validity"]
        if not (p.has(s["submitted_on"]) or s["state"] == "pending" or (v and v["state"] != "withdrawn")):
            continue
        records.append(_row(s["title"], f"{s['channel_label']}; {s['state_label']}; submitted {s['submitted_on']}"
                                        + (f"; {v['label']} {v['expires_on'] or ''}" if v else "")))
        if s["state"] == "pending":
            gaps.append(_row(s["title"], "Waiting for compliance's decision"))
    for d in library.approvals.values():
        v = library.validity(d)
        sub = library.submissions.get(d.submission_id)
        if v["state"] == "expired" and sub is not None and not library.replaced(d):
            gaps.append(_row(sub.title, f"Approval expired {v['expires_on']}, not replaced"))
    places = view["library"]["places"]
    for place in places:
        records.append(_row(place["place"], f"{place['channel_label']}; {place['state_label']}; seen {place['seen_on']}"))
        if place["action"]:
            why = place["state_label"] if place["state"] in ad_library.PLACE_ACTION else "Earlier disclosure wording"
            gaps.append(_row(place["place"], f"Live: {why.lower()}, seen {place['seen_on']}"))
    return _section("advertisements", "Advertisement approvals", "advertisements", AT_TODAY, gaps=gaps, records=records,
                    figures=[("Approved", view["approved"]), ("Waiting", view["pending"]),
                             ("Live places recorded", view["library"]["live"])])


async def _associations(session, firm, p) -> dict:
    view = await associations.overview(session, firm)
    if not view["applies"]:
        return _na("associations", "Associations and referrals", "advertisements", AT_TODAY)
    gaps, records = [], []
    for a in view["associations"]:
        if a["state"] == "set_aside":
            continue
        records.append(_row(f"{a['reference']} {a['party']}", f"{a['kind_label']}; {a['form_label']}; {a['payment_label']}; "
                                                              f"{a['registration_label']}; {a['state_label']}"))
        if a["to_read"]:
            gaps.append(_row(a["party"], a["registration_label"]))
        if a["review_state"] == "overdue":
            gaps.append(_row(a["party"], f"Review past its day {a['review_on']}"))
    return _section("associations", "Associations and referrals", "advertisements", AT_TODAY, gaps=gaps, records=records,
                    figures=[("Active", view["counts"]["active"]), ("Paid", view["counts"]["paid"])])


async def _capacity(session, firm, p) -> dict:
    view = await capacity_register.register(session, firm)
    if not view["applies"]:
        return _na("capacity", "Capacity register", "segregation", AT_TODAY)
    gaps, records = [], []
    for r in view["rows"]:
        who = f"{r['household']}, {r['mandate']}"
        records.append(_row(who, f"{r['capacity_name']}; agreement {r['agreement_on'] or 'not on file'}; "
                                 f"{r['document'] or 'no document'}; applied {r['applied_name']}"))
        if r["state"] == "not_recorded":
            gaps.append(_row(who, "Capacity not recorded"))
        elif r["state"] == "review_due":
            gaps.append(_row(who, "Review due: " + "; ".join(r["changes"])))
    c = view["counts"]
    return _section("capacity", "Capacity register", "segregation", AT_TODAY, gaps=gaps, records=records,
                    figures=[("Mandates", c["mandates"]), ("Recorded", c["recorded"]), ("Not recorded", c["not_recorded"])])


async def _segregation(session, firm, p) -> dict:
    view = await segregation_control.view(session, firm)
    if not view["applies"]:
        return _na("segregation", "Segregation control", "segregation", AT_TODAY)
    gaps, records = [], []
    for f in view["flags"]:
        case = f["case"]
        text = (f"Trail to {f['entity']} on the statement of {f['statement_on']}; "
                f"{'case ' + case['state'].replace('_', ' ') if case else 'no case'}; {f['determination_label']}")
        gaps.append(_row(f["household"], text))
        records.append(_row(f["household"], text))
    for f in view["facts_needed"]:
        gaps.append(_row(f["household"], f"Cannot be judged: {f['needs']}"))
    for r in view["control"]["runs"]:
        records.append(_row(r["run_on"], f"Control run: {r['advised']} advised, {r['exceptions']} exception(s)"))
    assessed = view["state"] == "assessed"
    return _section("segregation", "Segregation control", "segregation", AT_TODAY, gaps=gaps, records=records,
                    figures=[("Advised households", view["advised_households"]),
                             ("Exceptions", len(view["flags"]) if assessed else None),
                             ("Last run", view["control"]["last_run_on"])],
                    population=view["group_entities"])


async def _certificates(session, firm, p) -> dict:
    view = await adviser_certification.overview(session, firm)
    if not view["applies"] or not view["required"]:
        return _na("certificates", "Certificates", "certifications", AT_TODAY)
    gaps, records = [], []
    for person in view["people"]:
        for c in person["certificates"]:
            text = f"{c['label']}: {c['state_label']}" + (f", expires {c['expires_on']}" if c.get("expires_on") else "")
            records.append(_row(person["name"], text))
            if c["state"] in ("expired", "not_on_file"):
                gaps.append(_row(person["name"], text))
    return _section("certificates", "Certificates", "certifications", AT_TODAY, gaps=gaps, records=records,
                    figures=[("People", len(view["people"])), ("Expired", view["counts"]["expired"]),
                             ("Not on file", view["counts"]["not_on_file"])])


async def _registration(session, firm, p: _Period) -> dict:
    view = await compliance_calendar.overview(session, firm)
    if not view["applies"]:
        return _na("registration", "Registration and filings", "certifications", AT_PERIOD)
    gaps = [_row("Firm", f"{label} not recorded") for label in view["officers_missing"]]
    records = [_row("Firm", f"{o['label']}: {o['value'] or 'not recorded'}") for o in view["officers"]]
    due = [i for i in view["items"] if p.has(i["due_on"])]
    for i in due:
        who = f"{i['label']} {i['period']}"
        records.append(_row(who, f"Due {i['due_on']}; " + (f"filed {i['filed_on']}, {i['reference']}" if i["filed_on"] else i["state"].replace("_", " "))))
        if i["state"] == "overdue":
            gaps.append(_row(who, f"Not recorded as filed, due {i['due_on']}"))
        elif i["filed_on"] and i["filed_on"] > i["due_on"]:
            gaps.append(_row(who, f"Filed {i['filed_on']}, after {i['due_on']}"))
    return _section("registration", "Registration and filings", "certifications", AT_PERIOD, gaps=gaps, records=records,
                    figures=[("Filings due in the period", len(due)), ("Recorded as filed", sum(1 for i in due if i["filed_on"]))])


async def _policies(session, firm, p) -> dict:
    # Read as a branch leader reads it, so a row compliance alone sees never enters the shared part of a binder.
    view = await compliance_program.overview(session, firm_id=firm.id, role=UserRole.BRANCH_LEADER)
    gaps, records = [], []
    rules = [r for r in view["wsp_rules"] if r["is_active"]]
    for r in rules:
        found = r["artefact"] or r["evidence"]
        records.append(_row(r["obligation"], f"{r['designated_role']}; {r['frequency']}; {r['supervisory_activity']}; "
                                             + ("read by compliance only" if r["state"] == "restricted" else
                                                f"evidence {found['on']}" if found else "nothing on file")))
        if r["state"] == "none":
            gaps.append(_row(r["obligation"], "Nothing on file"))
        elif r["stale"]:
            gaps.append(_row(r["obligation"], "Evidence older than its frequency"))
    active = [c for c in view["conflicts"] if c["status"] == "active"]
    for c in active:
        records.append(_row(c["title"], f"Owner {c['owner']}; mitigation: {c['mitigation']}; disclosure: {c['disclosure']}; "
                                        f"last reviewed {(c['last_reviewed_at'] or 'never')[:10]}"))
        if c["days_overdue"]:
            gaps.append(_row(c["title"], f"Review {c['days_overdue']} days overdue"))
    if not rules:
        gaps.append(_row("Firm", "No obligations grid on file"))
    if not active:
        gaps.append(_row("Firm", "No conflicts inventory on file"))
    return _section("policies", "Policies and conflicts", "other", AT_TODAY, gaps=gaps, records=records,
                    figures=[("Obligations", len(rules) or None), ("Active conflicts", len(active) or None)])


async def _changes(session, firm, p: _Period) -> dict:
    view = await regulatory_changes.overview(session, firm)
    if not view["applies"]:
        return _na("regulatory_changes", "Regulatory changes", "other", AT_PERIOD)
    gaps, records = [], []
    for c in view["changes"]:
        if c["state"] == "set_aside" or c["received_on"] > p.end.isoformat() or not (c["open"] or p.has(c["received_on"])):
            continue
        who = f"{c['reference']} {c['title']}"
        records.append(_row(who, f"{c['issuer_label']} {c['source_reference']}; received {c['received_on']}; {c['state_label']}; "
                                 + "; ".join(f"{x['procedure']} updated {x['on']}" for x in c["procedures"])))
        if c["open"]:
            gaps.append(_row(who, c["state_label"] + (f", {c['unread_days']} days" if c["unread_days"] is not None else "")))
    return _section("regulatory_changes", "Regulatory changes", "other", AT_PERIOD, gaps=gaps, records=records,
                    figures=[("Changes", len(records))])


async def _aml(session, firm, p, actor) -> dict:
    view = await pmla_supervision.overview(session, firm, actor)
    if not view["applies"]:
        return _na("aml", "AML programme", "aml", AT_TODAY)
    gaps, records = [], []
    for person in view["people"]:
        t = person["aml"]
        records.append(_row(person["person"], f"AML training {t['held_on']}: {t['covered']}" if t else "No AML training on file"))
        if not t:
            gaps.append(_row(person["person"], "No AML training on file"))
        elif t["overdue"]:
            gaps.append(_row(person["person"], f"Training past its day {t['next_due_on']}"))
    test = view["test"]
    if test["last"] is None:
        gaps.append(_row("Firm", "No independent AML test on file"))
    else:
        records.append(_row(test["last"]["reference"], f"Independent test by {test['last']['by_whom']}, opened {test['last']['opened_on']}"))
    if test["plan"] and test["plan"]["overdue"]:
        gaps.append(_row("Firm", f"Planned test not opened by {test['plan']['planned_on']}"))
    for r in view["rehearsals"]:
        records.append(_row(r["held_on"], f"Escalation rehearsal: {r['result_label']}: {r['scenario']}"))
    if not view["rehearsals"]:
        gaps.append(_row("Firm", "No escalation rehearsal on file"))
    return _section("aml", "AML programme", "aml", AT_TODAY, gaps=gaps, records=records,
                    figures=[("Staff with training on file", f"{view['counts']['aml_recorded']} of {view['counts']['people']}"),
                             ("Independent tests", test["tests"]), ("Rehearsals", len(view["rehearsals"]))])


def _case_rows(cases: list[dict], p: _Period) -> tuple[list, list]:
    gaps, records = [], []
    for c in cases:
        raised = c["raised_on"]
        if not (c["status"] == "open" or p.has(raised)) or (raised and raised[:10] > p.end.isoformat()):
            continue
        who = c["household"] or c["label"]
        records.append(_row(who, f"{c['label']}; raised {raised}; {c['status']}; outcome {(c['outcome'] or 'not recorded').replace('_', ' ')}"
                                 + (f"; check {c['check']}" if c["check"] else "")))
        if c["status"] == "open":
            gaps.append(_row(who, f"{c['label']}: open, raised {raised}"))
        elif not c["outcome"]:
            gaps.append(_row(who, f"{c['label']}: no outcome recorded"))
        elif c["sampled"] and not c["check"]:
            gaps.append(_row(who, f"{c['label']}: quality check waiting"))
    return gaps, records


async def _surveillance(session, firm, p: _Period) -> dict:
    view = await surveillance_cases.for_firm(session, firm, role=UserRole.BRANCH_LEADER)      # conduct flags only
    gaps, records = _case_rows(view["cases"], p)
    return _section("surveillance", "Conduct flags", "other", AT_PERIOD, gaps=gaps, records=records,
                    figures=[("Flags", len(records))])


async def _findings(session, firm, p: _Period, actor) -> dict:
    view = await audit_findings.overview(session, firm, actor)
    gaps, records = [], []
    for a in view["audits"]:
        records.append(_row(a["reference"], f"{a['kind_label']} by {a['by_whom']}, {a['period_from']} to {a['period_to']}; "
                                            f"{a['findings']} finding(s); concluded {a['concluded_on'] or 'not recorded'}"))
        for r in a["open_requests"]:
            gaps.append(_row(a["reference"], f"Request {r['seq']} unanswered: {r['words']}"))
    for f in view["findings"]:
        if f["found_on"] > p.end.isoformat() or (f["closed_on"] and f["closed_on"] < p.start.isoformat()):
            continue
        evidence = "; ".join(s["document"] for s in f["steps"] if s["kind"] == "remediation")
        records.append(_row(f"{f['reference']} {f['title']}", f"{f['source']}; owner {f['owner']}; due {f['due_on']}; "
                                                              f"{f['state'].replace('_', ' ')}; evidence: {evidence or 'none'}"))
        if f["state"] != "closed":
            gaps.append(_row(f"{f['reference']} {f['title']}",
                             f"{f['state'].replace('_', ' ')}, due {f['due_on']}" + (f", {f['days_over']} days over" if f["overdue"] else "")))
    for a in view["actions"]:
        if p.has(a["dated_on"]):
            records.append(_row(a["reference"], f"{a['label']} from {a['authority']}, {a['dated_on']}"
                                                f"{', ' + a['amount_text'] if a['amount_text'] else ''}"))
    for s in view["not_carried"]:
        gaps.append(_row(s["title"], "Found elsewhere, not on the findings register"))
    return _section("findings", "Audits and findings", "other", AT_PERIOD, gaps=gaps, records=records,
                    figures=[("Audits and inspections", len(view["audits"])),
                             ("Findings open", sum(1 for f in view["findings"] if f["state"] != "closed"))])


# ── What compliance alone reads ──────────────────────────────────────────────

async def _suspicious_reports(session, firm, p: _Period, today: date) -> dict:
    fiu = await fiu_reports.overview(session, firm)
    if fiu is None:
        return _na("str", "Suspicious reports and FIU-IND returns", "aml", AT_PERIOD)
    rows = list((await session.execute(select(AmlInvestigation).where(AmlInvestigation.firm_id == firm.id))).scalars().all())
    mine = [i for i in rows if p.has(i.suspicion_on) or p.has(i.reported_on)
            or (i.suspicion_on is not None and i.suspicion_on <= p.end and not i.reported_on and i.status != "closed")]
    timed = fiu_reports.timeliness(mine, {}, today=today)
    gaps, records = [], []
    for n, r in enumerate(timed["items"], start=1):
        # No client is named: the binder shows how long each report took, not whom it concerns.
        who = f"Report {n}"
        records.append(_row(who, f"Suspicion {r['suspicion_on'] or 'not recorded'}; filed {r['reported_on'] or 'not filed'}; "
                                 f"{r['working_days'] if r['working_days'] is not None else 'not measured'} working day(s); {r['state'].replace('_', ' ')}"))
        if r["state"] in ("overdue", "filed_late", "not_measured"):
            gaps.append(_row(who, f"{r['state'].replace('_', ' ')}, suspicion {r['suspicion_on'] or 'not recorded'}"))
    for r in fiu["reports"]:
        if not p.has(f"{r['period']}-01"):
            continue
        who = f"{r['label']} {r['period']}"
        records.append(_row(who, f"Due {r['due_on']}; {r['state'].replace('_', ' ')}" + (f"; {r['reference']}" if r["reference"] else "")))
        if r["state"] in ("overdue", "filed_late"):
            gaps.append(_row(who, f"{r['state'].replace('_', ' ')}, due {r['due_on']}"))
    gaps += [_row("Firm", f"No {k} recorded") for k in fiu["officers_missing"]]
    return _section("str", "Suspicious reports and FIU-IND returns", "aml", AT_PERIOD, gaps=gaps, records=records,
                    figures=[("Reports measured", timed["measured"]), ("In time", timed["in_time"] if timed["measured"] else None),
                             ("Line, working days (assumed)", timed["line_working_days"])])


async def _monitoring(session, firm, p: _Period) -> dict:
    view = await surveillance_cases.for_firm(session, firm, role=UserRole.COMPLIANCE)
    gaps, records = _case_rows([c for c in view["cases"] if c["kind"] == "alert"], p)
    return _section("monitoring", "Monitoring alerts", "aml", AT_PERIOD, gaps=gaps, records=records,
                    figures=[("Alerts", len(records))])


# ── The binder ───────────────────────────────────────────────────────────────

async def assemble(session: AsyncSession, firm: Firm, actor: User, *, period_from: Any = None, period_to: Any = None,
                   audit: Any = None) -> dict:
    """The binder as it reads now, in full. Writes nothing."""
    _may(actor, firm, READERS, REFUSED_READ)
    if not audit_findings.applies(firm):
        raise BinderError(NOT_APPLICABLE)
    s = await scope(session, firm, period_from=period_from, period_to=period_to, audit=audit)
    p, today = s["period"], s["today"]
    gated = await pre_advice.for_firm(session, firm)
    sections = [
        await _agreements(session, firm, p, gated), await _profiles(session, firm, p, gated),
        await _advice(session, firm, p), await _comms(session, firm, p), await _fees(session, firm, p),
        await _consents(session, firm, p, gated), await _complaints(session, firm, p), await _adverts(session, firm, p),
        await _associations(session, firm, p), await _capacity(session, firm, p), await _segregation(session, firm, p),
        await _certificates(session, firm, p), await _registration(session, firm, p), await _policies(session, firm, p),
        await _changes(session, firm, p), await _aml(session, firm, p, actor), await _surveillance(session, firm, p),
        await _findings(session, firm, p, actor),
    ]
    # What the audit's letter names comes first and is marked.
    named = {f["area"] for f in s["frame"]}
    for section in sections:
        section["asked"] = section["area"] in named
    sections.sort(key=lambda x: not x["asked"])
    covered = {x["area"] for x in sections if x["area"] != "other"}
    not_assembled = [{"area": audit_findings.AREAS[f["area"]], "note": f.get("note")} for f in s["frame"] if f["area"] not in covered]
    restricted = []
    if str(actor.role) in RESTRICTED_READERS:
        restricted = [await _suspicious_reports(session, firm, p, today), await _monitoring(session, firm, p)]
        for section in restricted:
            section["asked"], section["compliance_only"] = section["area"] in named, True
    return {"period_from": p.start.isoformat(), "period_to": p.end.isoformat(), "read_on": today.isoformat(),
            "audit": s["audit"], "sections": sections, "not_assembled": not_assembled, "restricted": restricted}


def _totals(sections: list[dict]) -> dict:
    return {"sections": len(sections), "gaps": sum(s.get("gap_count", len(s["gaps"])) for s in sections),   # a screen may list fewer than it counts
            "with_gaps": sum(1 for s in sections if s["state"] == "gaps"),
            "not_assessed": sum(1 for s in sections if s["state"] == "not_assessed")}


def _shown(full: dict, *, gaps: int | None) -> dict:
    """A binder for a screen: figures and gaps, with the records left to the frozen download."""
    sections = []
    for s in [*full["sections"], *full["restricted"]]:
        kept = s["gaps"] if gaps is None else s["gaps"][:gaps]
        sections.append({**{k: v for k, v in s.items() if k != "records"}, "state_label": STATES[s["state"]], "gaps": kept,
                         "gap_count": len(s["gaps"]), "record_count": len(s["records"])})
    return {**{k: full[k] for k in ("period_from", "period_to", "read_on", "audit", "not_assembled")}, "sections": sections,
            "totals": _totals(sections), "states": STATES, "not_compliant": NOT_COMPLIANT}


def _fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


async def _rows(session: AsyncSession, firm_id: uuid.UUID) -> list[AuditBinderSnapshot]:
    return list((await session.execute(select(AuditBinderSnapshot).where(AuditBinderSnapshot.firm_id == firm_id)
                                       .order_by(AuditBinderSnapshot.reference.desc()))).scalars().all())


def _listed(r: AuditBinderSnapshot) -> dict:
    return {"reference": r.reference, "audit": r.audit_reference, "period_from": r.period_from.isoformat(),
            "period_to": r.period_to.isoformat(), "frozen_on": r.frozen_on.isoformat(), "frozen_by": r.recorded_by,
            "fingerprint": r.content_hash, "gaps": _totals(r.content["sections"])["gaps"]}


async def snapshot(session: AsyncSession, firm: Firm, actor: User, reference: Any) -> tuple[AuditBinderSnapshot, dict]:
    """A frozen binder as this person may read it."""
    _may(actor, firm, READERS, REFUSED_READ)
    said = str(reference or "").strip().upper()
    row = next((r for r in await _rows(session, firm.id) if r.reference == said), None)
    if row is None:
        raise BinderError("No frozen binder by that reference.")
    full = {"period_from": row.period_from.isoformat(), "period_to": row.period_to.isoformat(),
            "read_on": row.frozen_on.isoformat(), "audit": row.audit_reference, "sections": row.content["sections"],
            "not_assembled": row.content["not_assembled"],
            "restricted": row.restricted if str(actor.role) in RESTRICTED_READERS else []}
    return row, full


async def view(session: AsyncSession, firm: Firm, actor: User, *, period_from: Any = None, period_to: Any = None,
               audit: Any = None, reference: Any = None, gaps: int | None = None) -> dict:
    """The binder, live or frozen, with the frozen ones listed."""
    _may(actor, firm, READERS, REFUSED_READ)
    if not audit_findings.applies(firm):
        return {"applies": False, "why": NOT_APPLICABLE, "sections": [], "snapshots": []}
    frozen = None
    if reference not in (None, ""):
        row, full = await snapshot(session, firm, actor, reference)
        frozen = _listed(row)
    else:
        full = await assemble(session, firm, actor, period_from=period_from, period_to=period_to, audit=audit)
    return {"applies": True, **_shown(full, gaps=gaps), "frozen": frozen, "can_freeze": str(actor.role) in RECORDERS,
            "snapshots": [_listed(r) for r in await _rows(session, firm.id)]}


async def prepare_freeze(session: AsyncSession, firm: Firm, actor: User, *, period_from: Any = None, period_to: Any = None,
                         audit: Any = None) -> dict:
    """Every check freezing makes, and what it would keep. Writes nothing."""
    _may(actor, firm, RECORDERS, REFUSED_FREEZE)
    full = await assemble(session, firm, actor, period_from=period_from, period_to=period_to, audit=audit)
    return {"full": full, "totals": _totals(full["sections"]), "restricted_totals": _totals(full["restricted"])}


async def freeze(session: AsyncSession, firm: Firm, actor: User, **terms) -> AuditBinderSnapshot:
    full = (await prepare_freeze(session, firm, actor, **terms))["full"]
    today = firm_time.today(firm)
    prefix = f"BND-{today.year}-"
    taken = [int(r.reference[len(prefix):]) for r in await _rows(session, firm.id) if r.reference.startswith(prefix)]
    content = {"sections": full["sections"], "not_assembled": full["not_assembled"]}
    row = AuditBinderSnapshot(
        firm_id=firm.id, reference=f"{prefix}{max(taken, default=0) + 1:04d}", audit_reference=full["audit"],
        period_from=date.fromisoformat(full["period_from"]), period_to=date.fromisoformat(full["period_to"]), frozen_on=today,
        content=content, restricted=full["restricted"], content_hash=_fingerprint(content),
        restricted_hash=_fingerprint(full["restricted"]), recorded_by=actor.email[:200])
    session.add(row)
    await session.flush()
    # The ledger carries nothing of the compliance-only part but its fingerprint.
    await ledger.append_entry(session, firm_id=firm.id, event_type="audit_binder_frozen", actor=actor.email, content={
        "binder": row.reference, "audit": row.audit_reference, "period_from": full["period_from"], "period_to": full["period_to"],
        "gaps": _totals(content["sections"])["gaps"], "fingerprint": row.content_hash,
        "compliance_only_fingerprint": row.restricted_hash})
    return row


# ── Download ─────────────────────────────────────────────────────────────────

def _cell(value: Any) -> str:
    """A spreadsheet reads a leading =, +, - or @ as a formula; what a register holds is text."""
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


async def download(session: AsyncSession, firm: Firm, actor: User, reference: Any) -> tuple[str, str]:
    """A frozen binder as one CSV: (file name, text)."""
    row, full = await snapshot(session, firm, actor, reference)
    out = io.StringIO()
    w = csv.writer(out)

    def line(*cells):
        w.writerow([_cell(c) for c in cells])

    line("Binder", row.reference, "Firm", firm.name)
    line("Period", f"{full['period_from']} to {full['period_to']}", "Audit", row.audit_reference or "none named")
    line("Frozen on", full["read_on"], "Frozen by", row.recorded_by)
    line("Fingerprint", row.content_hash, "", "")
    if full["restricted"]:
        line("Compliance-only fingerprint", row.restricted_hash, "", "")
    line("Note", NOT_COMPLIANT, "", "")
    line("Section", "Entry", "Subject", "Detail")
    for s in [*full["sections"], *full["restricted"]]:
        label = s["label"] + (" (compliance only)" if s.get("compliance_only") else "")
        basis = "for the period" if s["basis"] == AT_PERIOD else f"as it stood on {full['read_on']}"
        line(label, "state", STATES[s["state"]], basis + ("; named in the audit's sample frame" if s.get("asked") else ""))
        for f in s["figures"]:
            line(label, "figure", f["label"], f["value"])
        for entry, rows in (("gap", s["gaps"]), ("record", s["records"])):
            for r in rows:
                line(label, entry, r["subject"], r["detail"])
    for n in full["not_assembled"]:
        line(n["area"], "state", "Not assembled here", n["note"] or "")
    return f"audit-binder-{row.reference}.csv", "\ufeff" + out.getvalue()
