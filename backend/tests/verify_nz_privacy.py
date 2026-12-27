"""New Zealand: access and correction requests with the Privacy Act's clock, a client's own ask as a task, the AI
register's anchors to the Privacy Commissioner's guidance, and the access log and data export on a New Zealand firm
(B-795, B-800, B-802).

Twenty working days after the day a request is received (ss 44, 63), on the Act's own working day (s 7(1): no weekends, no
day from 25 December to 15 January; public holidays not modelled, and said). An extension moves the day only when the
person was told inside that time (ss 48, 65). Access is refused only on a ground in sections 49 to 53. Nothing is given,
corrected or sent, and nothing says a request was answered lawfully.

Runs against a throwaway SQLite database.

    python -m tests.verify_nz_privacy
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import func, select

from app.aurea_core import client_data_request, client_view, data_export, data_requests, law_figures, nz_ai_anchors, nz_privacy_requests as npr
from app.aurea_core import nz_working_days as wd
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState
from app.models.data_protection import DataRequest, DataRequestStep
from app.models.engagement import Task
from app.models.enums import TaskStatus, UserRole
from app.models.identity import AuditEvent, User
from tests.nz_w1_fixture import book, check, ex, finish, refused, run, world

DAY = date(2026, 12, 27)


def pure() -> None:
    print("\n=== The Act's figures, read on the page ===")
    f = law_figures.get("nz_privacy_request_days", DAY)
    check("20 working days, sections 44 and 63, read on the page", (f.value, f.unit, "44" in f.source, "63" in f.source, "read on the page" in f.source),
          (20, "working days", True, True, True))
    check("the working day's own definition is cited", "7(1)" in law_figures.get("nz_privacy_working_day", DAY).source, True)
    check("the day received is not counted", wd.add_privacy_act_working_days(date(2026, 6, 1), 1), date(2026, 6, 2))
    check("a request on 18 December 2026 is due after the close-down", wd.add_privacy_act_working_days(date(2026, 12, 18), 20), date(2027, 2, 8))
    check("public holidays are said to be not modelled", "public holidays" in wd.PRIVACY_ACT_SAID.lower() and "not modelled" in wd.PRIVACY_ACT_SAID.lower(), True)
    check("every refusal ground names its section", all(v.startswith("Section 4") or v.startswith("Section 5") for v in npr.REFUSAL_GROUNDS.values()), True)
    check("a client holds no state-changing privacy tool", [k for k in CLIENT_TOOLS if TOOLS[k].change_state != ToolChangeState.NO and "priv" in k], [])


async def main() -> int:
    pure()
    w = await world()
    s, today = w.s, w.today
    b = await book(w, "Ngata")
    comp, adviser, admin = ex(w, w.compliance), ex(w, w.adviser), ex(w, w.admin)

    print("\n=== A request and its day ===")
    r = await adviser.execute("read_data_requests", {})
    check("New Zealand's register, with the Act's clock", (r["applies"], r["market"], r["clock"]["days"], r["counts"]["total"]), (True, "NZ", 20, 0))
    check("the message names the working day and what is not modelled", ("25 December to 15 January" in r["message"], "not modelled" in r["message"],
                                                                        "answered lawfully" in r["message"]), (True, True, True))
    received = today - timedelta(days=3)
    new = {"kind": "access", "made_by": "Aroha Ngata", "channel": "email", "evidence": "Email of the day, vault/dr-1.eml",
           "summary": "A copy of everything held about her.", "household_id": str(b.household.id), "received_on": received.isoformat()}
    await refused("erasure is not a Privacy Act request here", adviser.preview_change("record_data_request", {**new, "kind": "erasure"}), "one of access, correction")
    await refused("a day is not given by hand", adviser.preview_change("record_data_request", {**new, "due_on": today.isoformat(), "due_basis": "we said so"}),
                  "20 working days")
    await refused("only the person or their representative asks", adviser.preview_change("record_data_request", {**new, "capacity": "nominee"}), "representative")
    card = await adviser.preview_change("record_data_request", new)
    labels = {x["label"]: x["value"] for x in card["rows"]}
    check("the card names the day and what it rests on", ("20 Privacy Act working days" in labels["Decision due"], "not modelled" in labels["Decision due"]), (True, True))
    check("the card wrote nothing", (await s.execute(select(func.count()).select_from(DataRequest))).scalar(), 0)
    out = await adviser.execute("record_data_request", new)
    one = out["requests"][0]
    ref, due = one["reference"], wd.add_privacy_act_working_days(received, 20)
    check("due 20 Privacy Act working days after receipt", (one["clock"]["due_on"], one["clock"]["state"], one["clock"]["definition"]),
          (due.isoformat(), "running", wd.PRIVACY_ACT))
    task = (await s.execute(select(Task).where(Task.source == "data_request"))).scalars().one()
    check("a task for compliance carrying that day", (task.assigned_to, task.due_date), (w.compliance.id, due))

    print("\n=== Steps ===")
    step = {"reference": ref, "evidence": "File note, vault/dr-1-notes.pdf"}
    await refused("an adviser does not decide", adviser.preview_change("record_data_request", {**step, "step": "decided", "outcome": "accepted", "note": "All held."}),
                  "compliance")
    await refused("India's acknowledged step is not here", comp.preview_change("record_data_request", {**step, "step": "acknowledged"}), "The step is one of")
    await refused("a refusal of access names a ground in the Act", comp.preview_change("record_data_request", {
        **step, "step": "decided", "outcome": "refused", "note": "We would rather not."}), "sections 49 to 53")
    await refused("an extension gives the Act's reason", comp.preview_change("record_data_request", {
        **step, "step": "extended", "until": (due + timedelta(days=14)).isoformat(), "note": "Told by email that it needs longer."}), "one of the Act's reasons")
    await refused("an extension is to a later day", comp.preview_change("record_data_request", {
        **step, "step": "extended", "until": due.isoformat(), "ground": "large_quantity", "note": "Told by email that it needs longer."}), "after the day now due")
    longer = due + timedelta(days=14)
    card = await comp.preview_change("record_data_request", {**step, "step": "extended", "until": longer.isoformat(), "ground": "large_quantity",
                                                             "note": "Told by email: two more weeks, because of the volume."})
    labels = {x["label"]: x["value"] for x in card["rows"]}
    check("the card says the person was told in time and what moves", (labels["Told inside the 20 working days"], longer.isoformat() in labels["Changes"]), ("Yes", True))
    out = await comp.execute("record_data_request", {**step, "step": "extended", "until": longer.isoformat(), "ground": "large_quantity",
                                                     "note": "Told by email: two more weeks, because of the volume."})
    c = out["requests"][0]["clock"]
    check("the day moved, the original kept", (c["due_on"], c["original_due_on"], c["extended"], c["extension"]["told_in_time"]),
          (longer.isoformat(), due.isoformat(), True, True))
    out = await comp.execute("record_data_request", {**step, "step": "decided", "outcome": "accepted", "note": "Everything held is to be given."})
    check("accepted inside its days", (out["requests"][0]["state"], out["requests"][0]["clock"]["state"]), ("accepted", "decided_in_time"))
    await refused("access is not marked given before identity is confirmed", comp.preview_change("record_data_request", {**step, "step": "fulfilled"}),
                  "identity was confirmed")
    out = await adviser.execute("record_data_request", {**step, "step": "identity_checked", "evidence": "Passport sighted on a video call, file note"})
    check("whoever looks after the client records the identity check", out["requests"][0]["identity_checked"], True)
    check("the basis of a decision is compliance's to read", [x["note"] for x in out["requests"][0]["steps"] if x["step"] == "decided"], [None])
    out = await comp.execute("record_data_request", {**step, "step": "fulfilled"})
    check("done", (out["requests"][0]["state"], out["requests"][0]["open"]), ("done", False))
    await refused("a closed request takes nothing more", comp.preview_change("record_data_request", {**step, "step": "charge_told", "note": "NZD 20 for copying."}),
                  "closed request")

    print("\n=== An old request: overdue, an extension told too late, a refusal with its ground ===")
    old = today - timedelta(days=70)
    out = await comp.execute("record_data_request", {"kind": "access", "made_by": "Tane Rewi", "channel": "letter", "evidence": "Letter, vault/dr-2.pdf",
                                                     "summary": "The notes of his review meetings.", "received_on": old.isoformat()})
    ref2 = out["requests"][0]["reference"]
    c = out["requests"][0]["clock"]
    old_due = wd.add_privacy_act_working_days(old, 20)
    check("past its working days with no decision", (c["state"], c["due_on"], c["working_days_over"] > 0), ("overdue", old_due.isoformat(), True))
    step2 = {"reference": ref2, "evidence": "File note, vault/dr-2-notes.pdf"}
    card = await comp.preview_change("record_data_request", {**step2, "step": "extended", "until": (today + timedelta(days=10)).isoformat(),
                                                             "ground": "consultations", "note": "Told today that it needs longer."})
    labels = {x["label"]: x["value"] for x in card["rows"]}
    check("an extension told after the 20 working days moves nothing, and the card says so", (labels["Told inside the 20 working days"], "Moves nothing" in labels["Changes"]),
          ("No", True))
    out = await comp.execute("record_data_request", {**step2, "step": "extended", "until": (today + timedelta(days=10)).isoformat(),
                                                     "ground": "consultations", "note": "Told today that it needs longer."})
    c = out["requests"][0]["clock"]
    check("the day is still the original, the late telling on record", (c["due_on"], c["extended"], c["extension"]["told_in_time"]), (old_due.isoformat(), False, False))
    out = await comp.execute("record_data_request", {**step2, "step": "decided", "outcome": "refused", "ground": "s53_another_person",
                                                     "note": "The notes are of a joint meeting and name his former partner throughout."})
    one = out["requests"][0]
    check("refused on a section 53 ground, after its days", (one["state"], one["refusal_ground"], one["clock"]["state"]), ("refused", "s53_another_person", "decided_late"))
    out = await comp.execute("record_data_request", {"kind": "correction", "made_by": "Aroha Ngata", "channel": "portal", "evidence": "Portal message 81",
                                                     "summary": "Her date of birth is wrong on the file.", "household_id": str(b.household.id)})
    ref3 = out["requests"][0]["reference"]
    await refused("a correction refusal takes no access ground", comp.preview_change("record_data_request", {
        "reference": ref3, "evidence": "File note 3", "step": "decided", "outcome": "refused", "ground": "s52_trade_secret", "note": "The passport agrees with the file."}),
        "statement_offered")
    out = await comp.execute("record_data_request", {"reference": ref3, "evidence": "File note 3", "step": "decided", "outcome": "refused",
                                                     "ground": "statement_offered", "note": "The passport agrees with the file."})
    check("a refused correction records that a statement of correction was offered", out["requests"][0]["statement_offered"], True)
    r = await comp.execute("read_data_requests", {})
    check("the counts", (r["counts"]["total"], r["counts"]["open"], r["counts"]["decided_late"], r["counts"]["extension_told_late"]), (3, 0, 1, 1))
    check("steps were added, none edited", (await s.execute(select(func.count()).select_from(DataRequestStep))).scalar(), 7)

    print("\n=== The export of a household's file answers an access request (B-802) ===")
    r = await comp.execute("read_data_exports", {})
    check("the export summary reads on a New Zealand firm", ("files" in r or "datasets" in r or "message" in r, bool(r["message"])), (True, True))
    name, text, count = await data_export.download(s, w.firm, w.compliance, "client_master", household_id=b.household.id, request=ref)
    check("the client master for the household, tied to its request", (name.startswith("client-master-household"), count > 0, "Ngata" in text), (True, True, True))
    event = (await s.execute(select(AuditEvent).where(AuditEvent.firm_id == w.firm.id, AuditEvent.event_type == data_requests.EVENT))).scalars().one()
    check("one audit entry names the request and no contents", (event.detail["request"], "Ngata" in str(event.detail)), (ref, False))
    await refused("an adviser takes no export", data_export.download(s, w.firm, w.adviser, "client_master"), None, kinds=(data_export.ExportError,))
    r = await comp.execute("read_access_log", {"days": 7})
    check("the access log reads on a New Zealand firm", (isinstance(r, dict), bool(r.get("message"))), (True, True))
    await refused("an adviser does not read the access log", adviser.execute("read_access_log", {}), "compliance and the administrator")

    print("\n=== A client's own ask is a task ===")
    client = User(firm_id=w.firm.id, email=f"client-{w.firm.slug}@example.test", full_name="Aroha Ngata", hashed_password="x", role=UserRole.CLIENT)
    s.add(client)
    await s.flush()
    view = await client_view.privacy(s, w.firm, b.household.id, who="Aroha Ngata")
    check("the client sees two fixed asks and no time", ([x["kind"] for x in view["requests"]], view["response_time"], view["market"], view["notice"]),
          (["access", "correction"], "not_stated", "NZ", None))
    await refused("erasure is not offered", client_data_request.ask_request(s, w.firm, b.household, client, kind="erasure"), "one of access, correction",
                  kinds=(client_data_request.ClientDataRequestError,))
    n = (await s.execute(select(func.count()).select_from(DataRequest))).scalar()
    sent = await client_data_request.ask_request(s, w.firm, b.household, client, kind="access")
    ask = await s.get(Task, __import__("uuid").UUID(sent["task_id"]))
    by = wd.add_privacy_act_working_days(today, 20)
    check("a task for compliance, nothing on the register", (sent["recorded"], sent["to"], ask.assigned_to, ask.due_date, ask.status,
                                                           (await s.execute(select(func.count()).select_from(DataRequest))).scalar()),
          (False, "compliance", w.compliance.id, by, TaskStatus.OPEN, n))
    check("the task carries the day and says whose question the clock is", (by.isoformat() in ask.detail, "privacy officer" in ask.detail), (True, True))
    await refused("not twice while open", client_data_request.ask_request(s, w.firm, b.household, client, kind="access"), "already raised",
                  kinds=(client_data_request.ClientDataRequestError,))
    view = await client_view.privacy(s, w.firm, b.household.id, who="Aroha Ngata")
    check("the ask shows as open to the client", {x["kind"]: x["open"] for x in view["requests"]}, {"access": True, "correction": False})

    print("\n=== The AI register's anchors (B-800) ===")
    r = await comp.execute("read_ai_register", {})
    a = r["nz_anchors"]
    check("eight anchors, guidance and not law, read on the page", (len(a["anchors"]), a["guidance"], a["is_law"], a["read_on_page"]), (8, True, False, True))
    check("no anchor is said to be met", {x["met"] for x in a["anchors"]}, {"not_assessed"})
    check("what the register does not keep says so", [x["key"] for x in a["anchors"] if x["register_holds"] == nz_ai_anchors.NOT_KEPT],
          ["necessity_review", "impact_assessment", "transparency", "maori_engagement", "no_retention"])
    check("the message says a count is not a finding", "not a finding that it is met" in r["message"], True)

    print("\n=== Elsewhere nothing changes ===")
    us = await world(jurisdiction="US", licences=None)
    r = await ex(us, us.compliance).execute("read_ai_register", {})
    check("a US firm's AI register carries no New Zealand anchors", "nz_anchors" in r, False)
    r = await ex(us, us.adviser).execute("read_data_requests", {})
    check("a US firm's data request register is as before", (r["applies"], r.get("market")), (False, None))
    view = await client_view.privacy(us.s, us.firm, __import__("uuid").uuid4())
    check("a US client's privacy view is as before", (view["applies"], view["requests"]), (False, []))
    check("India's register does not apply to a New Zealand firm", data_requests.applies(w.firm), False)
    for x in (w, us):
        await x.s.close()
        await x.db.dispose()
    return finish()


if __name__ == "__main__":
    run(main)
