"""New Zealand: the complaints register reads New Zealand's clocks, and names the firm's scheme as recorded (B-735).

The notice in 2 working days unless resolved sooner (FMC Regulations reg 229F), the scheme after 2 months or the scheme's
own shorter period (DRS Rules Regulations Sch 2), 3 months on a deadline notice, a six-year long stop that is shown and
never worked, and the caps, each a law figure read on the page. The firm's dispute resolution scheme is what its
administrator recorded, or not on file. One tool per capability: India's keys, dispatched by market, on India's tables.

Runs against a throwaway SQLite database.

    python -m tests.verify_nz_complaints
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import func, select

from app.aurea_core import complaints, law_figures, nz_complaints as nc, nz_registration, nz_working_days as wd
from app.core.tools import TOOLS
from app.models.complaints import Complaint, ComplaintEvent
from app.models.engagement import Task
from app.models.enums import TaskStatus, UserRole
from app.models.identity import AuditEvent
from tests.nz_w1_fixture import book, check, ex, finish, refused, run, world


def pure() -> None:
    print("\n=== The clocks are law figures, read on the page ===")
    for key, value, cite in (("nz_complaint_notice_days", 2, "229F"), ("nz_complaint_scheme_months", 2, "Schedule 2"),
                             ("nz_complaint_deadline_notice_months", 3, "Schedule 2"), ("nz_complaint_long_stop_years", 6, "Schedule 2"),
                             ("nz_scheme_cap_lump_sum", 500000, "Schedule 2")):
        f = law_figures.get(key, date(2026, 12, 27))
        check(f"{key} is {value}, cited, read on the page",
              (f.value, cite.lower() in f.source.lower() or "sch 2" in f.source.lower(), "read on the page" in f.source), (value, True, True))
    print("\n=== Working days ===")
    fri = date(2026, 12, 4)
    check("two weekdays after a Friday is the Tuesday", wd.add_weekdays(fri, 2), date(2026, 12, 8))
    check("the Privacy Act's working day leaves out 25 December to 15 January",
          [wd.is_privacy_act_working_day(d) for d in (date(2026, 12, 24), date(2026, 12, 25), date(2027, 1, 15), date(2027, 1, 18))],
          [True, False, False, True])
    check("20 Privacy Act working days from 10 December 2026 run past the close-down", wd.add_privacy_act_working_days(date(2026, 12, 10), 20),
          date(2027, 1, 29))
    check("two months after 31 December is the last day of February", wd.add_months(date(2026, 12, 31), 2), date(2027, 2, 28))
    clock = {"scheme_months": 2, "scheme_period_days": None}
    check("the scheme date is two months on, on the regulations", nc.scheme_from(date(2026, 3, 10), clock), (date(2026, 5, 10), "regulations"))
    check("a shorter period in the scheme's rules wins", nc.scheme_from(date(2026, 3, 10), {**clock, "scheme_period_days": 40}),
          (date(2026, 4, 19), "scheme_rules"))
    check("the tools are India's own keys, with no New Zealand copy",
          [k for k in TOOLS if "complaint" in k and "nz" in k], [])


async def main() -> int:
    pure()
    w = await world()
    s, today = w.s, w.today
    household = (await book(w, "Aroha")).household
    comp, adviser, admin = ex(w, w.compliance), ex(w, w.adviser), ex(w, w.admin)

    print("\n=== An empty register, and no scheme on file ===")
    r = await comp.execute("read_complaints", {})
    check("New Zealand's register, not India's", (r["applies"], r["market"], r["counts"]["total"]), (True, "NZ", 0))
    check("no scheme on file reads not on file", r["scheme"]["state"], "not_on_file")
    check("an empty register does not say none was made", "does not mean none" in r["empty"], True)
    check("it never says the firm is compliant", "does not say the firm handles complaints in good order" in r["message"], True)
    check("the message names weekdays and the long stop", ("weekdays" in r["message"], "long stop is not worked" in r["message"]), (True, True))
    check("every clock carries its source", all(f["source"] and f["read_on_page"] for f in r["law"]), True)
    check("three caps are listed", [c["amount"] for c in r["caps"]], [500000, 2600, 10000])
    await refused("an adviser does not read the register", adviser.execute("read_complaints", {}), "read by compliance")

    print("\n=== The administrator records the scheme, from the document ===")
    await refused("compliance does not record the scheme", comp.preview_change("record_nz_registration", {
        "dispute_scheme": "fsc", "scheme_document": "FSCL membership letter, vault/fsc.pdf", "reason": "From the letter"}), "administrator")
    await refused("a scheme needs its document", admin.preview_change("record_nz_registration", {"dispute_scheme": "fsc", "reason": "From the letter"}),
                  "scheme_document")
    await refused("the filing month is never December", admin.preview_change("record_nz_registration", {
        "confirmation_month": "December", "registration_document": "FSPR entry", "reason": "From the register"}), "December or January")
    terms = {"dispute_scheme": "fsc", "scheme_member_number": "M-4411", "scheme_document": "FSCL membership letter, vault/fsc.pdf",
             "reason": "Recorded from the membership letter"}
    card = await admin.preview_change("record_nz_registration", terms)
    check("the card names the scheme", any(x["label"] == "Dispute resolution scheme" and "Financial Services Complaints" in x["value"]
                                           for x in card["rows"]), True)
    check("the card wrote nothing", nz_registration.scheme_view(w.firm)["state"], "not_on_file")
    out = await admin.execute("record_nz_registration", terms)
    check("recorded", (out["scheme"]["state"], out["scheme"]["member_number"]), ("on_file", "M-4411"))
    check("on the audit log", (await s.execute(select(func.count()).select_from(AuditEvent).where(
        AuditEvent.firm_id == w.firm.id, AuditEvent.event_type == "nz_registration.recorded"))).scalar(), 1)
    await refused("the same again changes nothing", admin.preview_change("record_nz_registration", terms), "Nothing changes")

    print("\n=== A complaint, its notice and its task ===")
    received = today - timedelta(days=1)
    c1 = {"complainant": "Aroha Ngata", "source": "email", "category": "fees", "summary": "She says the fee on her statement is not the one agreed.",
          "received_on": received.isoformat(), "household_id": str(household.id)}
    await refused("a SCORES number is India's", adviser.preview_change("record_complaint", {**c1, "scores_reference": "SEBIE/1"}), "SCORES")
    await refused("India's source is not New Zealand's", adviser.preview_change("record_complaint", {**c1, "source": "exchange"}), "where it came in")
    card = await adviser.preview_change("record_complaint", c1)
    labels = {x["label"]: x["value"] for x in card["rows"]}
    check("the card names the notice's day, says weekdays, and names the scheme on file",
          ("weekdays" in labels["Notice due"], "Financial Services Complaints" in labels["Scheme on file"]), (True, True))
    check("the card wrote nothing", (await s.execute(select(func.count()).select_from(Complaint))).scalar(), 0)
    out = await adviser.execute("record_complaint", c1)
    check("an adviser records and does not read", (bool(out["recorded"]), out["complaints"], out["market"]), (True, [], "NZ"))
    ref = out["recorded"]
    r = await comp.execute("read_complaints", {})
    one = r["complaints"][0]
    notice_due = wd.add_weekdays(received, 2)
    check("the notice is due two weekdays after receipt", one["notice_due_on"], notice_due.isoformat())
    check("the scheme date is two months on", (one["scheme_from"], one["scheme_basis"]), (wd.add_months(received, 2).isoformat(), "regulations"))
    check("open, the notice due", (one["status"], one["notice_state"]), ("open", "overdue" if today > notice_due else "due"))
    check("the long stop is not worked", "Not worked" in one["long_stop"], True)
    task = (await s.execute(select(Task).where(Task.firm_id == w.firm.id, Task.source == "complaint"))).scalars().one()
    check("compliance has a task carrying the notice's day", (task.assigned_to, task.due_date, task.status), (w.compliance.id, notice_due, TaskStatus.OPEN))

    print("\n=== Steps: who may, and what each needs ===")
    await refused("a notice says where it is filed", adviser.preview_change("record_complaint_step", {"complaint": ref, "kind": "notice_given"}), "filed")
    await refused("an adviser does not decide", adviser.preview_change("record_complaint_step", {
        "complaint": ref, "kind": "resolved", "outcome": "upheld", "note": "Fee corrected and refunded."}), "compliance's or a branch leader's")
    await refused("India's step is not New Zealand's", comp.preview_change("record_complaint_step", {"complaint": ref, "kind": "atr_filed"}), "A step is one of")
    await refused("a deadline notice needs the decision first", comp.preview_change("record_complaint_step", {
        "complaint": ref, "kind": "deadline_notice", "reference": "Letter 4"}), "final decision")
    out = await adviser.execute("record_complaint_step", {"complaint": ref, "kind": "notice_given", "reference": "Email of today, vault/c1-notice.eml"})
    check("the notice is recorded by whoever looks after the client", "process overview" in out["recorded"], True)
    await s.refresh(task)
    check("the notice closes its task", task.status, TaskStatus.DONE)
    r = await comp.execute("read_complaints", {})
    check("the notice reads given", r["complaints"][0]["notice_state"], "given" if today <= notice_due else "given_late")
    await refused("a decision names its outcome", comp.preview_change("record_complaint_step", {"complaint": ref, "kind": "resolved", "note": "Done."}), "outcome")
    card = await comp.preview_change("record_complaint_step", {"complaint": ref, "kind": "resolved", "outcome": "upheld",
                                                               "note": "Fee corrected and the difference refunded."})
    labels = {x["label"]: x["value"] for x in card["rows"]}
    check("with no deadline notice the card says the limit does not run", "does not run" in labels["Deadline notice"], True)
    out = await comp.execute("record_complaint_step", {"complaint": ref, "kind": "resolved", "outcome": "upheld",
                                                       "note": "Fee corrected and the difference refunded."})
    one = out["complaints"][0]
    check("resolved, no deadline notice, so no scheme deadline", (one["status"], one["deadline_state"], one["scheme_deadline"]),
          ("resolved", "no_deadline_notice", None))
    await refused("a closed complaint takes no second decision", comp.preview_change("record_complaint_step", {
        "complaint": ref, "kind": "resolved", "outcome": "upheld", "note": "Again."}), "already has")
    out = await comp.execute("record_complaint_step", {"complaint": ref, "kind": "deadline_notice", "reference": "Decision letter, vault/c1.pdf"})
    one = out["complaints"][0]
    check("a deadline notice gives three months", (one["deadline_state"], one["scheme_deadline"]), ("running", wd.add_months(today, 3).isoformat()))
    out = await comp.execute("record_complaint_step", {"complaint": ref, "kind": "escalated_scheme", "reference": "FSCL 2026/881"})
    check("at the scheme, with its reference", (out["complaints"][0]["at_scheme"], out["complaints"][0]["scheme_reference"]), (True, "FSCL 2026/881"))

    print("\n=== An old complaint, a decision with its deadline notice, and one resolved sooner ===")
    old = today - timedelta(days=80)
    out = await comp.execute("record_complaint", {"complainant": "Tane Rewi", "source": "letter", "category": "advice",
                                                  "summary": "He says the advice to switch funds was not suitable for him.",
                                                  "received_on": old.isoformat()})
    old_ref = out["recorded"]
    one = next(c for c in out["complaints"] if c["reference"] == old_ref)
    check("past the day the client may go to the scheme, the notice not on record", (one["status"], one["notice_state"], one["about_advice"]),
          ("past_period", "overdue", True))
    check("counted", (out["counts"]["past_period"], out["counts"]["notice_overdue"]), (1, 1))
    out = await comp.execute("record_complaint_step", {"complaint": old_ref, "kind": "resolved", "outcome": "not_upheld",
                                                       "note": "The advice record supports the recommendation.", "deadline_notice": True,
                                                       "reference": "Decision letter, vault/c2.pdf"})
    one = next(c for c in out["complaints"] if c["reference"] == old_ref)
    check("decided after the period, with the deadline notice in the same step",
          (one["decided_after_period"], one["deadline_state"], one["scheme_deadline"]), (True, "running", wd.add_months(today, 3).isoformat()))
    check("two events were written for it", (await s.execute(select(func.count()).select_from(ComplaintEvent).join(
        Complaint, Complaint.id == ComplaintEvent.complaint_id).where(Complaint.reference == old_ref))).scalar(), 2)
    out = await comp.execute("record_complaint", {"complainant": "Mere Tui", "source": "phone", "category": "service_delay",
                                                  "summary": "She waited three weeks for a call back about her transfer."})
    quick = out["recorded"]
    out = await comp.execute("record_complaint_step", {"complaint": quick, "kind": "resolved", "outcome": "upheld", "note": "Apology given and the transfer completed."})
    one = next(c for c in out["complaints"] if c["reference"] == quick)
    check("resolved sooner, so the notice is not owed", one["notice_state"], "resolved_sooner")

    print("\n=== The scheme's own shorter period, only as recorded ===")
    await admin.execute("record_nz_registration", {"scheme_period_days": 40, "reason": "From the scheme's rules, clause 7"})
    out = await comp.execute("record_complaint", {"complainant": "Hemi Paki", "source": "website", "category": "other",
                                                  "summary": "He says his portal login shows another person's name."})
    one = next(c for c in out["complaints"] if c["reference"] == out["recorded"])
    check("the scheme's rules now set the date", (one["scheme_from"], one["scheme_basis"]), ((today + timedelta(days=40)).isoformat(), "scheme_rules"))

    print("\n=== A firm that is not in New Zealand keeps what it had ===")
    us = await world(jurisdiction="US", licences=None)
    r = await ex(us, us.compliance).execute("read_complaints", {})
    check("a US firm is told the register is India's, as before", (r["applies"], "Indian firm" in r["message"]), (False, True))
    await refused("and records nothing through New Zealand's path", ex(us, us.admin).preview_change("record_nz_registration", {
        "dispute_scheme": "fsc", "scheme_document": "A letter somewhere", "reason": "Trying it"}), "New Zealand")
    check("India's register still applies only to India", (complaints.applies(w.firm), nc.applies(us.firm)), (False, False))
    for x in (w, us):
        await x.s.close()
        await x.db.dispose()
    return finish()


if __name__ == "__main__":
    run(main)
