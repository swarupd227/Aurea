"""New Zealand: the account a custodian opened is what a person recorded, and the document matrix's overlay (B-751).

  - A New Zealand case has no US default and no stand-in: until a person records the custodian's account it stays at
    "submitted", and nothing is transferred into it.
  - Operations or the adviser records the custodian, the platform, the reference, the day and the document behind a
    Confirm card; the record is added and never edited, and the account's state is worked out from it.
  - On the DIMS track the custodian's name is the mandate's DIMS custodian record (s 445), not typed a second time.
  - The document matrix asks a New Zealand company and trust for what regs 11 and 11A and s 23(2) were read to ask, and
    an attorney for their date of birth and address; what was not read on a page is left out and named.
  - India and the US read as they did.

Runs against a throwaway SQLite database. No key is read and nothing leaves the machine.

    python -m tests.verify_nz_custodian
"""
from __future__ import annotations

import uuid
from datetime import timedelta
from types import SimpleNamespace as N

from fastapi import HTTPException
from sqlalchemy import func, select

from app.api import onboarding as api
from app.aurea_core import account_states, document_matrix as dm, law_figures, nz_custody
from app.core.db import utcnow
from app.core.tools import CLIENT_TOOLS, TOOLS
from app.models.enums import UserRole
from app.models.identity import AuditEvent
from app.models.nz_custody import CustodianAccountRecord
from app.models.nz_dims import DimsCustodian
from app.models.onboarding import OnboardingCase, OnboardingParty, TransferRequest
from tests.nz_w1_fixture import book, check, ex, finish, refused, run, world

DOC = "Custodian's account confirmation, 3 December 2026, client file"


async def a_case(w, name: str, *, track: str | None = None, activated: bool = True, firm=None, **over):
    """An onboarding case opened into a household, mandate and account, as activation leaves it."""
    b = await book(w, name, track=track, firm=firm)
    f = firm or w.firm
    now = utcnow()
    case = OnboardingCase(id=uuid.uuid4(), firm_id=f.id, prospect_name=name, registration_type="individual", intake={},
                          status="approved" if activated else "review", agreement_sent_at=now - timedelta(days=9),
                          agreement_signed_at=now - timedelta(days=8), activated_at=now - timedelta(days=6) if activated else None,
                          materialized={"household_id": str(b.household.id), "mandate_id": str(b.mandate.id),
                                        "account_id": str(b.account.id)} if activated else {}, **over)
    w.s.add(case)
    await w.s.flush()
    return case, b


async def transfer_in(w, case, firm=None):
    return await api.create_transfer(case.id, api.TransferCreate(transfer_type="wire", direction="in", amount=50_000),
                                     user=w.ops, firm=firm or w.firm, db=w.s)


async def state(w, case) -> str:
    transfers = list((await w.s.execute(select(TransferRequest).where(TransferRequest.case_id == case.id))).scalars().all())
    return account_states.state_of(case, data_complete=True, gates_blocking=False, transfers=transfers, first_fill=None)["state"]


async def records(w, case) -> list:
    return list((await w.s.execute(select(CustodianAccountRecord).where(CustodianAccountRecord.case_id == case.id)
                                   .order_by(CustodianAccountRecord.version))).scalars().all())


async def recording() -> None:
    w = await world()
    s, firm = w.s, w.firm
    ops, adviser = ex(w, w.ops), ex(w, w.adviser)

    print("\n=== Who holds the tools ===")
    check("operations and the adviser record it", TOOLS["record_custodian_account"].roles_required, {UserRole.OPERATIONS, UserRole.ADVISER})
    check("a client holds neither tool", [k for k in ("record_custodian_account", "read_custodian_account") if k in CLIENT_TOOLS], [])
    check("recording pauses on a Confirm card", str(TOOLS["record_custodian_account"].change_state.value), "pause")

    print("\n=== With nothing recorded the account stays at submitted, and nothing goes into it ===")
    case, b = await a_case(w, "Aroha Ngata")
    terms = {"case_id": str(case.id), "custodian": "Harbour Custody Limited", "platform": "Harbour Wrap", "account_reference": "HC-204417",
             "opened_on": (w.today - timedelta(days=2)).isoformat(), "document": DOC}
    read = await ops.execute("read_custodian_account", {"case_id": str(case.id)})
    acc = read["accounts"][0]
    check("it reads not on file, with no custodian named", (acc["record"], acc["opened"], b.account.custodian, case.custodian_name), (None, False, None, None))
    check("and says not on file does not mean none exists", "not that no account exists" in read["message"], True)
    check("the account's state is submitted", (acc["state"]["state"], await state(w, case)), ("submitted", "submitted"))
    try:
        await transfer_in(w, case)
        check("a transfer in is refused", "accepted", "refused")
    except HTTPException as e:
        check("a transfer in is refused", (e.status_code, "custodian" in str(e.detail).lower()), (409, True))

    print("\n=== What is refused ===")
    await refused("a paraplanner does not record it", ex(w, w.para).preview_change("record_custodian_account", terms), "Operations or the adviser")
    await refused("nor compliance", ex(w, w.compliance).preview_change("record_custodian_account", terms), "Operations or the adviser")
    await refused("a day in the future", ops.preview_change("record_custodian_account", {**terms, "opened_on": (w.today + timedelta(days=2)).isoformat()}), "future")
    await refused("no reference", ops.preview_change("record_custodian_account", {**terms, "account_reference": ""}), "reference")
    await refused("no document", ops.preview_change("record_custodian_account", {**terms, "document": ""}), "document")
    await refused("no custodian named on the advice track", ops.preview_change("record_custodian_account", {**terms, "custodian": ""}), "Name the custodian")
    for stand_in in ("schwab", "mock_schwab", "simulated_depository"):
        await refused(f"a connector's stand-in ({stand_in}) is not a custodian", ops.preview_change(
            "record_custodian_account", {**terms, "custodian": stand_in}), "stand-in")
    early, _ = await a_case(w, "Not Yet Activated", activated=False)
    await refused("a case not activated in the book", ops.preview_change("record_custodian_account", {**terms, "case_id": str(early.id)}), "not been activated")
    check("nothing was written by any of it", (await s.execute(select(func.count()).select_from(CustodianAccountRecord))).scalar_one(), 0)

    print("\n=== Recorded behind a Confirm card, and the state is worked out from it ===")
    card = await ops.preview_change("record_custodian_account", terms)
    labels = {r["label"]: r["value"] for r in card["rows"]}
    check("the card shows what would be recorded", (labels.get("On record"), labels.get("Custodian"), labels.get("Platform"), labels.get("Account reference"),
                                                    labels.get("Document")), ("Not on file", "Harbour Custody Limited", "Harbour Wrap", "HC-204417", DOC))
    check("the card says the day with its weekday", (w.today - timedelta(days=2)).strftime("%A") in str(labels.get("Opened")), True)
    check("and writes nothing", ((await s.execute(select(func.count()).select_from(CustodianAccountRecord))).scalar_one(), case.custodian_push_status), (0, None))
    done = await ops.execute("record_custodian_account", terms)
    acc = done["accounts"][0]
    check("it is on record as given", (acc["record"]["custodian"], acc["record"]["platform"], acc["record"]["account_reference"],
                                       acc["record"]["opened_on"], acc["record"]["version"], acc["record"]["from_dims_record"]),
          ("Harbour Custody Limited", "Harbour Wrap", "HC-204417", terms["opened_on"], 1, False))
    check("who recorded it is kept", (acc["record"]["recorded_by_role"], bool(acc["record"]["recorded_by"])), ("operations", True))
    check("the account's state is now open, read from the evidence", (acc["state"]["state"], await state(w, case)), ("open", "open"))
    check("the case carries the custodian's own name and reference", (case.custodian_name, case.custodian_account_id, case.custodian_push_status),
          ("Harbour Custody Limited", "HC-204417", "active"))
    await s.refresh(b.account)
    check("and so does the account in the book", b.account.custodian, "Harbour Custody Limited")
    check("the opening is never read as before the signature", case.custodian_push_at > case.agreement_signed_at, True)
    clocks = account_states.clocks([case], transfers_by_case={}, fills={})
    check("the paperwork clock counts it, with nothing out of order", (clocks["paperwork"]["out_of_order"], len(clocks["out_of_order"])), (0, 0))
    check("it is on the audit log once", (await s.execute(select(func.count()).select_from(AuditEvent).where(
        AuditEvent.event_type == "custodian_account.recorded"))).scalar_one(), 1)
    made = await transfer_in(w, case)
    check("a transfer in is now taken", (made["transfer_type"], made["direction"]), ("wire", "in"))
    check("and the account moves on to funding in progress", await state(w, case), "funding_in_progress")

    print("\n=== Added, never edited ===")
    await refused("recorded again only with a reason", ops.preview_change("record_custodian_account", {**terms, "account_reference": "HC-204418"}), "say why")
    await refused("the same again changes nothing", ops.preview_change("record_custodian_account", {**terms, "reason": "Checking"}), "Nothing changes")
    fixed = await adviser.execute("record_custodian_account", {**terms, "account_reference": "HC-204418", "reason": "The confirmation's last digit was misread"})
    rows = await records(w, case)
    check("the correction is a second version and the first is kept", [(r.version, r.account_reference, r.recorded_by_role) for r in rows],
          [(1, "HC-204417", "operations"), (2, "HC-204418", "adviser")])
    check("the card shows both", [v["version"] for v in fixed["accounts"][0]["versions"]], [2, 1])
    check("the case follows the one in force", case.custodian_account_id, "HC-204418")
    other, _ = await a_case(w, "Second Account")
    await refused("a reference already on another account", ops.preview_change(
        "record_custodian_account", {**terms, "case_id": str(other.id), "account_reference": "hc-204418"}), "already on Aroha Ngata")

    print("\n=== An account marked open with no record behind it ===")
    seeded, _ = await a_case(w, "The Brennan Family", custodian_account_id="ACC-88213004", custodian_push_status="active",
                             custodian_push_at=utcnow() - timedelta(days=2))
    view = (await ops.execute("read_custodian_account", {"case_id": str(seeded.id)}))["accounts"][0]
    check("it reads as opened without a record", (view["opened"], view["opened_without_record"], view["reference_on_case"]), (True, True, "ACC-88213004"))
    try:
        await transfer_in(w, seeded)
        check("nothing is transferred into it until a person records the account", "accepted", "refused")
    except HTTPException as e:
        check("nothing is transferred into it until a person records the account", (e.status_code, "on record" in str(e.detail)), (409, True))
    mine = {**terms, "case_id": str(seeded.id), "opened_on": firm_today_minus(w, 2)}
    await refused("a different reference needs a reason", ops.preview_change("record_custodian_account", {**mine, "account_reference": "HC-900001"}), "Say why")
    was = seeded.custodian_push_at
    await ops.execute("record_custodian_account", {**mine, "account_reference": "ACC-88213004"})
    check("recording the reference it carries needs none, and keeps the instant it was opened", (len(await records(w, seeded)), seeded.custodian_push_at == was), (1, True))
    made = await transfer_in(w, seeded)
    check("and then a transfer in is taken", made["direction"], "in")

    print("\n=== On the DIMS track the custodian is the mandate's own record (s 445) ===")
    dcase, db_ = await a_case(w, "Whetu Trust", track="nz_dims")
    dterms = {"case_id": str(dcase.id), "account_reference": "SC-77001", "opened_on": terms["opened_on"], "document": DOC}
    await refused("with no DIMS custodian on file it is refused, naming where to record one", ops.preview_change(
        "record_custodian_account", {**dterms, "custodian": "Harbour Custody Limited"}), "record_dims_custodian")
    s.add(DimsCustodian(firm_id=firm.id, mandate_id=db_.mandate.id, version=1, name=firm.name, appointed_on=w.today - timedelta(days=30),
                        document="Client agreement, client file", body_corporate=True, is_licensee=True, associated=False, recorded_by="test"))
    await s.flush()
    await refused("the licensee itself does not count, and it says so", ops.preview_change("record_custodian_account", dterms), "recorded as the licensee itself")
    s.add(DimsCustodian(firm_id=firm.id, mandate_id=db_.mandate.id, version=2, name="Southern Custody Limited", appointed_on=w.today - timedelta(days=20),
                        document="Custody agreement, client file", body_corporate=True, is_licensee=False, associated=False,
                        reason="Custody moved", recorded_by="test"))
    await s.flush()
    await refused("a name that disagrees with the DIMS record", ops.preview_change(
        "record_custodian_account", {**dterms, "custodian": "Harbour Custody Limited"}), "Southern Custody Limited, not Harbour Custody Limited")
    card = await ops.preview_change("record_custodian_account", dterms)
    labels = {r["label"]: r["value"] for r in card["rows"]}
    check("with the name left out the card takes it from the DIMS record", (labels.get("Custodian"), "s 445" in str(labels.get("Custodian taken from"))),
          ("Southern Custody Limited", True))
    done = (await ops.execute("record_custodian_account", dterms))["accounts"][0]
    check("and the record points at it rather than keeping a second copy of who the custodian is",
          (done["record"]["custodian"], done["record"]["from_dims_record"], done["dims"]["applies"], done["dims"]["counts"], done["track"]),
          ("Southern Custody Limited", True, True, True, "nz_dims"))
    check("no DIMS custodian was written by recording the account", (await s.execute(select(func.count()).select_from(DimsCustodian).where(
        DimsCustodian.mandate_id == db_.mandate.id))).scalar_one(), 2)
    advice = (await ops.execute("read_custodian_account", {"case_id": str(case.id)}))["accounts"][0]
    check("an advice-track account carries no DIMS record", (advice["track"], advice["dims"]["applies"]), ("nz_fap", False))

    print("\n=== The firm's list, and the case page's payload ===")
    listed = await ops.execute("read_custodian_account", {})
    check("activated accounts are listed and counted", (listed["counts"]["accounts"], listed["counts"]["recorded"], listed["counts"]["not_on_file"],
                                                        listed["counts"]["opened_without_record"]), (4, 3, 1, 0))
    check("a case not activated is not listed", "Not Yet Activated" in [a["account"] for a in listed["accounts"]], False)
    payload = await api.get_case(case.id, firm=firm, db=s)
    check("the case view carries the record", (payload["custodian_account"]["record"]["account_reference"], payload["custodian_name"]),
          ("HC-204418", "Harbour Custody Limited"))
    await s.close()
    await w.db.dispose()


def firm_today_minus(w, days: int) -> str:
    return (w.today - timedelta(days=days)).isoformat()


async def elsewhere() -> None:
    print("\n=== A firm outside New Zealand is untouched ===")
    us = await world(licences=None, jurisdiction="US")
    case, _ = await a_case(us, "A US client", custodian_name="schwab", custodian_account_id="SCH-1", custodian_push_status="active",
                           custodian_push_at=utcnow())
    read = await ex(us, us.ops).execute("read_custodian_account", {})
    check("the read says it does not apply", (read["applies"], read["accounts"]), (False, []))
    await refused("and nothing is recorded there", ex(us, us.ops).preview_change("record_custodian_account", {
        "case_id": str(case.id), "custodian": "Harbour Custody Limited", "account_reference": "X-1", "opened_on": us.today.isoformat(), "document": DOC}),
        "New Zealand")
    made = await api.create_transfer(case.id, api.TransferCreate(transfer_type="wire", direction="in", amount=1_000), user=us.ops, firm=us.firm, db=us.s)
    check("a US account opened by its connector takes a transfer as it did, with no record asked", made["direction"], "in")
    payload = await api.get_case(case.id, firm=us.firm, db=us.s)
    check("and its case view carries no New Zealand record", "custodian_account" in payload, False)
    await us.s.close()
    await us.db.dispose()


def matrix() -> None:
    print("\n=== The document matrix overlay ===")
    nz, us, india = (N(jurisdiction=j, settings={}) for j in ("NZ", "US", "IN"))
    extra = lambda firm, reg: [f for f in dm.requirements(reg, firm=firm)["fields"] if f in dm.NZ_FIELDS]      # noqa: E731
    check("a New Zealand company is asked for what reg 11 names", extra(nz, "entity_corp"), ["legal_form", "control_structure", "binding_powers", "nominees"])
    check("a New Zealand trust for what reg 11A and s 23(2) name", extra(nz, "trust"),
          ["legal_form", "control_structure", "binding_powers", "settlors_protectors", "beneficiaries_recorded"])
    check("an individual, a joint account and a minor's are asked nothing more", [extra(nz, r) for r in ("individual", "joint_jtwros", "custodial_utma")], [[], [], []])
    check("a US firm is asked none of it", [extra(us, r) for r in ("entity_corp", "trust")], [[], []])
    check("nor an Indian firm", [extra(india, r) for r in ("entity_corp", "trust")], [[], []])
    check("a US trust reads as it did", dm.requirements("trust", firm=us)["fields"], ["trust_date", "tax_id_type", "tax_id"])
    check("each label carries where it comes from", ("reg 11A" in dm.field_label("settlors_protectors", nz), "s 23(2)" in dm.field_label("beneficiaries_recorded", nz),
                                                     "reg 11" in dm.field_label("nominees", nz)), (True, True, True))
    view = dm.matrix(nz)["nz_overlay"]
    check("the matrix shows the overlay with its sources, each read on the page",
          (sorted(view["registrations"]), all("read on the page" in x["source"] for x in view["sources"]), len(view["sources"])),
          (["entity_corp", "trust"], True, 5))
    left = " ".join(view["left_out"])
    check("and names what was left out: a minor, the power of attorney as a document, other forms", ("minor" in left, "power of attorney" in left, "partnership" in left), (True, True, True))
    check("a US or Indian matrix carries no overlay", ("nz_overlay" in dm.matrix(N(jurisdiction="US", settings={})), "nz_overlay" in dm.matrix(N(jurisdiction="IN", settings={}))), (False, False))
    for key in ("nz_aml_cdd_parties", "nz_aml_cdd_information", "nz_aml_company_information", "nz_aml_trust_information", "nz_aml_trust_beneficiaries"):
        check(f"{key} is a law figure with its source", "read on the page" in law_figures.get(key).source, True)

    today = __import__("datetime").date(2026, 12, 27)
    case = N(registration_type="trust", custodian_name=None, intake={"registration": {"trust_date": "2015-03-01", "tax_id": "49091850",
                                                                                      "signed_by": ["Mere Whetu"], "signed_on": "2026-12-20",
                                                                                      "documents": {"passport": {}, "trust_deed": {}}}})
    trustee = N(role="trustee", legal_name="Mere Whetu", dob="1970-01-01", address="1 Marine Parade", ownership_pct=None)
    out = dm.check(case, [trustee], [], firm=nz, today=today)
    missing = sorted(i["field"] for i in out["issues"] if i["description"].startswith("Not recorded"))
    check("a New Zealand trust with none of it recorded is not in good order, and each is named",
          (out["in_good_order"], missing), (False, ["beneficiaries_recorded", "binding_powers", "control_structure", "legal_form", "settlors_protectors"]))
    check("the same trust at a US firm is not asked", [i["field"] for i in dm.check(case, [trustee], [], firm=us, today=today)["issues"] if i["field"] in dm.NZ_FIELDS], [])
    case.intake["registration"].update({f: dm.clean_for(nz, f, "As the trust deed of 1 March 2015 shows", "trust")
                                        for f in ("legal_form", "control_structure", "binding_powers", "settlors_protectors", "beneficiaries_recorded")})
    check("recorded from the deed, it is in good order", dm.check(case, [trustee], [], firm=nz, today=today)["in_good_order"], True)
    for label, fn, says in (
            ("a US firm does not record a New Zealand fact", lambda: dm.clean_for(us, "legal_form", "A Delaware corporation", "entity_corp"), "New Zealand"),
            ("a fact not asked of this kind of account is refused", lambda: dm.clean_for(nz, "nominees", "None", "trust"), "not asked"),
            ("an empty one is refused", lambda: dm.clean_for(nz, "legal_form", " ", "trust"), "what the document shows")):
        try:
            fn()
            check(label, "accepted", "refused")
        except dm.MatrixError as e:
            check(label, says in str(e), True)

    attorney = N(role="poa_holder", legal_name="Hemi Whetu", dob=None, address=None, ownership_pct=None)
    out = dm.check(case, [trustee, attorney], [], firm=nz, today=today)
    acting = [i["description"] for i in out["issues"] if i["field"] == "acting_on_behalf"]
    check("an attorney with no date of birth or address holds the package, citing the Act",
          (out["in_good_order"], len(acting), "date of birth and address" in acting[0], "ss 11(1), 15" in acting[0]), (False, 1, True, True))
    attorney.dob, attorney.address = "1980-05-05", "2 Marine Parade"
    check("once both are on file it does not", dm.check(case, [trustee, attorney], [], firm=nz, today=today)["in_good_order"], True)
    attorney.dob = None
    check("a US firm's attorney is not asked", [i for i in dm.check(case, [trustee, attorney], [], firm=us, today=today)["issues"] if i["field"] == "acting_on_behalf"], [])


async def recorded_detail() -> None:
    print("\n=== A New Zealand trust's facts are recorded through the same tool as any registration detail ===")
    w = await world()
    case = OnboardingCase(id=uuid.uuid4(), firm_id=w.firm.id, prospect_name="Kererū Family Trust", registration_type="trust", is_entity=True,
                          intake={}, status="intake")
    w.s.add(case)
    await w.s.flush()
    w.s.add(OnboardingParty(firm_id=w.firm.id, case_id=case.id, role="trustee", legal_name="Mere Whetu", dob="1970-01-01"))
    await w.s.flush()
    ops = ex(w, w.ops)
    terms = {"case_id": str(case.id), "legal_form": "Express family trust; trust deed of 1 March 2015", "settlors_protectors": "Settlor Mere Whetu; no protector named",
             "evidence": "Trust deed of 1 March 2015, client file"}
    card = await ops.preview_change("record_registration_detail", terms)
    labels = [r["label"] for r in card["rows"]]
    check("the Confirm card shows the facts", ("Legal form and proof of existence" in labels, "Settlor(s) and protector(s), or that the deed names no protector" in labels), (True, True))
    out = await ops.execute("record_registration_detail", terms)
    still = sorted(i["field"] for i in out["check"]["issues"] if i["field"] in dm.NZ_FIELDS)
    check("what was recorded is on the case, and what was not is still asked", (case.intake["registration"]["legal_form"], still),
          ("Express family trust; trust deed of 1 March 2015", ["beneficiaries_recorded", "binding_powers", "control_structure"]))
    await w.s.close()
    await w.db.dispose()


async def main() -> int:
    matrix()
    await recording()
    await elsewhere()
    await recorded_detail()
    return finish()


if __name__ == "__main__":
    run(main)
