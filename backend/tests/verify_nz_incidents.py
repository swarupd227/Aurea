"""New Zealand: breaches, changes, technology incidents and privacy breaches on the incident register, each with the clock
its law gives, and the outsourcing record that names the platform (B-737, B-796, B-802).

A material breach or change goes to the FMA as soon as practicable (FMC Act s 412): no number of days is invented. The two
10 working day notices are FMA excerpts and say so. A privacy breach has no clock until a person assesses it as notifiable;
then the Act says as soon as practicable, and the Commissioner's 72 hours stands beside it labelled guidance, never making a
report late. Nothing is filed or sent.

Runs against a throwaway SQLite database.

    python -m tests.verify_nz_incidents
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import func, select

from app.aurea_core import incidents, law_figures, nz_incidents as ni, nz_outsourcing, nz_working_days as wd
from app.models.engagement import Task
from app.models.enums import TaskStatus
from app.models.incidents import Incident, IncidentStep
from app.models.nz_registers import OutsourcingArrangement
from tests.nz_w1_fixture import check, ex, finish, refused, run, world

DAY = date(2026, 12, 27)


def pure() -> None:
    print("\n=== What each clock rests on ===")
    f = law_figures.get("nz_fmc_contravention_report", DAY)
    check("a material breach is reported as soon as practicable: no number of days", (f.value, "412" in f.source, "read on the page" in f.source),
          (None, True, True))
    for key in ("nz_fap_tech_event_days", "nz_fap_service_change_days"):
        f = law_figures.get(key, DAY)
        check(f"{key}: 10 working days, an FMA excerpt whose page was not opened", (f.value, f.unit, "page not opened" in f.source), (10, "working days", True))
    f = law_figures.get("nz_privacy_notifiable_guidance_hours", DAY)
    check("the 72 hours is labelled guidance, not law", (f.value, f.label.startswith("GUIDANCE, not law")), (72, True))
    check("the Act's own notice has no hours", law_figures.get("nz_privacy_notifiable_notice", DAY).value, None)
    check("the reported shorter technology notice is named as not used", [n["key"] for n in ni.NOT_USED], ["tech_notice_72h"])
    check("no category invents a day count for 'as soon as practicable'",
          sorted(k for k, v in ni.CATEGORIES.items() if v[1] and v[1][0] == "asap"), ["material_breach", "material_change", "reg191_event"])


def at(day: date, hm: str = "09:00") -> str:
    return f"{day.isoformat()} {hm}"


async def main() -> int:
    pure()
    w = await world()
    s, today = w.s, w.today
    comp, ops, adviser, admin = ex(w, w.compliance), ex(w, w.ops), ex(w, w.adviser), ex(w, w.admin)

    print("\n=== An empty register ===")
    r = await comp.execute("read_incidents", {})
    check("New Zealand's register", (r["applies"], r["market"], r["counts"]["total"]), (True, "NZ", 0))
    check("empty does not mean nothing happened", "does not mean none happened" in r["empty"], True)
    check("the platform is named on the outsourcing record, not on file", (r["outsourcing"]["platform"]["name"], r["outsourcing"]["platform"]["state"]),
          ("Astra for Wealth", "not_on_file"))
    check("it says nothing is filed and does not say compliant", ("Nothing is filed or sent" in r["message"], "does not say the firm is compliant" in r["message"]),
          (True, True))
    check("guidance is marked guidance in the law list", [f["guidance"] for f in r["law"] if f["key"] == "nz_privacy_notifiable_guidance_hours"], [True])
    await refused("an adviser does not read it", adviser.execute("read_incidents", {}), "read by compliance")
    await refused("operations does not record", ops.preview_change("record_incident", {
        "category": "technology_incident", "summary": "The portal was unreachable for clients.", "noticed_at": at(today - timedelta(days=1))}), "Compliance records")
    await refused("India's category is not New Zealand's", comp.preview_change("record_incident", {
        "category": "cyber", "summary": "The portal was unreachable for clients.", "noticed_at": at(today - timedelta(days=1))}), "An incident is one of")

    print("\n=== A technology incident: 10 working days from discovery, an FMA excerpt ===")
    found = today - timedelta(days=20)
    terms = {"category": "technology_incident", "summary": "An intruder reached the document store through a stolen staff login.",
             "noticed_at": at(found)}
    card = await comp.preview_change("record_incident", terms)
    labels = {x["label"]: x["value"] for x in card["rows"]}
    check("the card names the day, weekdays and the excerpt", ("FMA excerpt" in labels["FMA clock"], "weekdays" in labels["FMA clock"],
                                                              wd.add_weekdays(found, 10).isoformat() in labels["FMA clock"]), (True, True, True))
    check("the card wrote nothing", (await s.execute(select(func.count()).select_from(Incident))).scalar(), 0)
    out = await comp.execute("record_incident", terms)
    tech = out["incidents"][0]
    clock = tech["clocks"][0]
    check("past its 10 weekdays, no report on record", (clock["state"], clock["due_on"], clock["excerpt"], clock["days"]),
          ("past_due", wd.add_weekdays(found, 10).isoformat(), True, 10))
    check("a task for compliance, due that day", [(t["to"], t["due_on"]) for t in out["tasks_raised"]], [("Compliance", clock["due_on"])])
    await refused("it cannot be closed with the report owed", comp.preview_change("record_incident_step", {
        "incident": tech["reference"], "kind": "close", "note": "Contained and credentials rotated."}), "owes a report to the FMA")
    await refused("a report says where it is filed", comp.preview_change("record_incident_step", {
        "incident": tech["reference"], "kind": "report", "party": "fma", "happened_at": at(today - timedelta(days=2))}), "where the report is filed")
    await refused("India's party is not New Zealand's", comp.preview_change("record_incident_step", {
        "incident": tech["reference"], "kind": "report", "party": "cert_in", "happened_at": at(today - timedelta(days=2)), "reference": "Ack 1"}), "who it went to")
    await refused("an approval id is not New Zealand's", comp.preview_change("record_incident_step", {
        "incident": tech["reference"], "kind": "note", "note": "Told the board about it.", "approval_id": "abc"}), "not recorded on a New Zealand incident")
    out = await comp.execute("record_incident_step", {"incident": tech["reference"], "kind": "report", "party": "fma",
                                                      "happened_at": at(today - timedelta(days=2)), "reference": "FMA portal acknowledgement 55-1"})
    clock = out["incidents"][0]["clocks"][0]
    check("reported after the working days reads late, with how many over", (clock["state"], clock["working_days_over"] > 0), ("late", True))
    check("the report's task is done", [t.status for t in (await s.execute(select(Task).where(Task.source == "incident"))).scalars().all()], [TaskStatus.DONE])

    print("\n=== A material breach: as soon as practicable, and never late ===")
    out = await comp.execute("record_incident", {"category": "material_breach", "summary": "Advice was given for a month by a person whose nomination had expired.",
                                                 "noticed_at": at(today - timedelta(days=45))})
    breach = out["incidents"][0]
    clock = breach["clocks"][0]
    check("no due day, no working days, days since shown", (clock["state"], clock["due_on"], clock["days"], clock["days_since"], clock["read_on_page"]),
          ("asap_open", None, None, 45, True))
    check("its task has no due date", [(t.due_date, "no number of days" in t.detail) for t in (await s.execute(select(Task).where(
        Task.source == "incident", Task.subject_label == breach["reference"]))).scalars().all()], [(None, True)])
    await refused("an assessment says what it rests on", comp.preview_change("record_incident_step", {
        "incident": breach["reference"], "kind": "classification", "classification": "not_reportable"}), "what the assessment rests on")
    await refused("a privacy assessment has no place on an FMA-only step word", comp.preview_change("record_incident_step", {
        "incident": breach["reference"], "kind": "classification", "classification": "cyber", "note": "Trying India's word here."}), "An assessment is one of")
    out = await comp.execute("record_incident_step", {"incident": breach["reference"], "kind": "report", "party": "fma",
                                                      "happened_at": at(today - timedelta(days=1)), "reference": "Letter to the FMA, vault/br-1.pdf"})
    clock = out["incidents"][0]["clocks"][0]
    check("44 days on it reads reported, not late", (clock["state"], clock["days_since"], clock["working_days_over"]), ("reported", 44, None))
    out = await comp.execute("record_incident_step", {"incident": breach["reference"], "kind": "close", "note": "Reported and the nomination renewed."})
    check("closed", out["incidents"][0]["status"], "closed")

    print("\n=== A service change held not reportable, by a person, with the reason ===")
    out = await comp.execute("record_incident", {"category": "service_change", "summary": "The firm began offering advice on managed funds to retail clients.",
                                                 "noticed_at": at(today - timedelta(days=3))})
    change = out["incidents"][0]
    check("ten weekdays from implementing, running", (change["clocks"][0]["state"], change["noticed_means"]), ("running", "implemented"))
    out = await comp.execute("record_incident_step", {"incident": change["reference"], "kind": "classification", "classification": "not_reportable",
                                                      "note": "Within the class already licensed, per the compliance committee minute."})
    check("held not reportable: no clock, and the reason is kept", (out["incidents"][0]["clocks"][0]["state"], out["incidents"][0]["assessments"][0]["code"]),
          ("no_clock", "not_reportable"))

    print("\n=== A privacy breach: no clock until assessed, then the Act's words and the guidance beside them ===")
    seen = today - timedelta(days=6)
    out = await comp.execute("record_incident", {"category": "privacy_breach", "summary": "A statement was emailed to another client with the same surname.",
                                                 "noticed_at": at(seen)})
    pb = out["incidents"][0]
    kinds = {c["key"]: c for c in pb["clocks"]}
    check("no FMA clock, and the privacy clock is not assessed", (kinds["fma"]["state"], kinds["privacy"]["state"], out["tasks_raised"]),
          ("no_clock", "not_assessed", []))
    await refused("it cannot be closed unassessed", comp.preview_change("record_incident_step", {
        "incident": pb["reference"], "kind": "close", "note": "The recipient deleted the email."}), "not yet assessed")
    await refused("notifiable needs the time the firm became aware", comp.preview_change("record_incident_step", {
        "incident": pb["reference"], "kind": "classification", "classification": "notifiable", "note": "Bank details were in the statement."}), "became aware")
    card = await comp.preview_change("record_incident_step", {"incident": pb["reference"], "kind": "classification", "classification": "notifiable",
                                                              "note": "Bank details were in the statement, so serious harm is likely.",
                                                              "happened_at": at(seen + timedelta(days=1))})
    labels = {x["label"]: x["value"] for x in card["rows"]}
    check("the card labels the 72 hours guidance, not law", "guidance, not law" in labels["After: Commissioner's guidance"], True)
    out = await comp.execute("record_incident_step", {"incident": pb["reference"], "kind": "classification", "classification": "notifiable",
                                                      "note": "Bank details were in the statement, so serious harm is likely.",
                                                      "happened_at": at(seen + timedelta(days=1))})
    p = next(c for c in out["incidents"][0]["clocks"] if c["key"] == "privacy")
    check("as soon as practicable, no due day, never past due", (p["state"], p["due_on"], p["working_days_over"]), ("asap_open", None, None))
    check("the guidance hours have passed, shown as guidance and not law", (p["guidance"]["state"], p["guidance"]["is_law"], p["guidance"]["hours"]),
          ("past", False, 72))
    check("a task for compliance to report to the Commissioner, with no due date",
          [(t["title"].endswith("report to the Privacy Commissioner"), t["due_on"]) for t in out["tasks_raised"]], [(True, None)])
    out = await comp.execute("record_incident_step", {"incident": pb["reference"], "kind": "report", "party": "privacy_commissioner",
                                                      "happened_at": at(today - timedelta(days=1)), "reference": "NotifyUs reference NU-7781"})
    p = next(c for c in out["incidents"][0]["clocks"] if c["key"] == "privacy")
    check("reported: the state is reported, and the guidance reads told after, never late in law", (p["state"], p["guidance"]["state"]), ("reported", "told_after"))
    out = await comp.execute("record_incident_step", {"incident": pb["reference"], "kind": "report", "party": "affected_people",
                                                      "happened_at": at(today - timedelta(days=1), "15:00"), "reference": "Letter to the client, vault/pb-1.pdf"})
    p = next(c for c in out["incidents"][0]["clocks"] if c["key"] == "privacy")
    check("the people affected are on record as told", p["affected_told_on"], (today - timedelta(days=1)).isoformat())
    n = (await s.execute(select(func.count()).select_from(IncidentStep))).scalar()
    out = await comp.execute("record_incident_step", {"incident": pb["reference"], "kind": "withdraw", "step_number": 2, "note": "Recorded against the wrong day."})
    check("a withdrawal adds a step and edits none", ((await s.execute(select(func.count()).select_from(IncidentStep))).scalar(), out["incidents"][0]["steps"][1]["withdrawn"]),
          (n + 1, True))
    r = await comp.execute("read_incidents", {})
    check("the counts", (r["counts"]["total"], r["counts"]["closed"], r["counts"]["late"], r["counts"]["past_due"]), (4, 1, 1, 0))

    print("\n=== The outsourcing record ===")
    r = await ops.execute("read_outsourcing", {})
    check("operations reads it; nothing on file; the platform listed", (r["counts"]["on_file"], r["platform"]["state"], r["can_record"]), (0, "not_on_file", False))
    check("its condition is marked an excerpt", [f["excerpt"] for f in r["law"] if f["key"] == "nz_fap_outsourcing"], [True])
    await refused("an adviser does not read it", adviser.execute("read_outsourcing", {}), "read by compliance")
    plat = {"platform": True, "services": "Hosts the firm's client, advice and portfolio records and runs its agents.",
            "holds_client_information": True, "document": "Master services agreement, vault/msa.pdf", "agreed_on": (today - timedelta(days=200)).isoformat(),
            "reason": "Recorded from the signed agreement"}
    await refused("the administrator does not record it", admin.preview_change("record_outsourcing", plat), "Compliance records")
    await refused("whether it holds client information is the agreement's to say", comp.preview_change("record_outsourcing", {
        k: v for k, v in plat.items() if k != "holds_client_information"}), "holds client information")
    card = await comp.preview_change("record_outsourcing", plat)
    labels = {x["label"]: x["value"] for x in card["rows"]}
    check("the card names the platform and invents no review day", ("Astra for Wealth (this platform)", "No day in the firm's document"),
          (labels["Provider"], labels["Next review"]))
    check("the card wrote nothing", (await s.execute(select(func.count()).select_from(OutsourcingArrangement))).scalar(), 0)
    out = await comp.execute("record_outsourcing", plat)
    check("the platform's arrangement is on file", (out["platform"]["state"], out["platform"]["record"]["version"], out["counts"]["holding_client_information"]),
          ("on_file", 1, 1))
    await refused("the same again changes nothing", comp.preview_change("record_outsourcing", plat), "Nothing changes")
    out = await comp.execute("record_outsourcing", {"provider": "Southern Custody Limited", "services": "Holds client money and property as custodian.",
                                                    "holds_client_information": True, "document": "Custody agreement, vault/custody.pdf",
                                                    "agreed_on": (today - timedelta(days=400)).isoformat(),
                                                    "next_review_on": (today - timedelta(days=10)).isoformat(), "reason": "From the agreement"})
    check("a second provider, its review day past", (len(out["arrangements"]), out["counts"]["review_overdue"]), (1, 1))
    out = await comp.execute("record_outsourcing", {"provider": "southern custody limited", "ended_on": (today - timedelta(days=1)).isoformat(),
                                                    "reason": "The arrangement ended; termination letter on file"})
    check("ending adds a version and keeps the first", (out["arrangements"][0]["state"], out["arrangements"][0]["version"], out["arrangements"][0]["earlier_versions"],
                                                        (await s.execute(select(func.count()).select_from(OutsourcingArrangement))).scalar()), ("ended", 2, 1, 3))
    check("it never says an arrangement meets a condition", "does not say the firm is compliant" in (await comp.execute("read_outsourcing", {}))["message"], True)

    print("\n=== Elsewhere nothing changes ===")
    us = await world(jurisdiction="US", licences=None)
    check("India's register does not apply to New Zealand, nor New Zealand's to a US firm", (incidents.applies(w.firm), ni.applies(us.firm)), (False, False))
    r = await ex(us, us.compliance).execute("read_outsourcing", {})
    check("a US firm's outsourcing read does not apply", (r["applies"], (await nz_outsourcing.overview(us.s, us.firm))["applies"]), (False, False))
    await refused("and it records none", ex(us, us.compliance).preview_change("record_outsourcing", {"provider": "Acme", "reason": "Trying it"}), "New Zealand")
    for x in (w, us):
        await x.s.close()
        await x.db.dispose()
    return finish()


if __name__ == "__main__":
    run(main)
