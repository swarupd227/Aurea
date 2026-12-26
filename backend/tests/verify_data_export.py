"""Prove the exports of the client master, the transactions and the SIP registry (B-615), and of the contract records as
JSON with their nested details masked by field name (B-653): compliance and the
administrator alone; inside the firm; a PAN masked; a text cell a spreadsheet would run written as text; every export
on the audit log with who, which file and how many rows, never its contents; and the tool exports nothing itself.

Runs against a throwaway SQLite database.

    python -m tests.verify_data_export
"""
from __future__ import annotations

import asyncio
import csv
import inspect
import io
import json
import sys
import uuid
from datetime import date, timedelta

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import data_exports as api
from app.aurea_core import access_log, data_export, firm_time
from app.core import access_note, decision_rights
from app.core.db import Base, utcnow
from app.core.tools import OPEN_VIEWS, TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.engagement import Task
from app.models.enums import UserRole
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, LegalEntity, Mandate, Person
from app.models.identity import AuditEvent, User
from app.models.crm import CrmActivity, CrmContact, CrmOpportunity
from app.models.portfolio import Holding, Instrument, Price, TaxLot, Transaction
from app.models.sip import Sip
from app.models.tenant import Firm

PASS, FAIL = [], []
PAN = "ABCPI1234K"
AADHAAR, PASSPORT, BANK, TAXID, PHONE = "4321 8765 2468", "Z7654321", "50100012345678", "IRD-098-765-432", "919876543210"
KYC = {"id_number": "SECRET-ID-1", "pan": PAN, "aadhaar_number": AADHAAR, "passport": {"number": PASSPORT, "expiry": "2031-04-01", "country": "IN"},
       "bank": {"name": "HDFC Bank", "account_number": BANK}, "tax_id": TAXID, "phone": PHONE, "status": "verified", "id_verified": True,
       "aml_screened": True, "pep_check": "clear-SCREEN-RESULT", "loose": AADHAAR, "said": f"gave PAN {PAN} at the branch",
       "documents": [{"type": "address proof", "document_number": "DOC-11223344"}]}


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, data_export.ExportError) as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:120]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def parse(text: str) -> list[dict]:
    return list(csv.DictReader(io.StringIO(text)))


def pure() -> None:
    print("\n=== A cell a spreadsheet would run is written as text ===")
    check("each formula start is prefixed", [data_export.safe(v) for v in ("=1+1", "+SUM(A1)", "-2+3", "@cmd", "\tx", "\r=1")],
          ["'=1+1", "'+SUM(A1)", "'-2+3", "'@cmd", "'\tx", "'\r=1"])
    check("a number stays a number, negative included", [data_export.safe(v) for v in (-5.5, 0, 12)], [-5.5, 0, 12])
    check("ordinary text, a day, a yes and nothing are plain", [data_export.safe(v) for v in ("Iyer family", date(2026, 12, 1), True, None)],
          ["Iyer family", "2026-12-01", "yes", ""])
    text = data_export.to_csv(("a", "b"), [{"a": '=HYPERLINK("http://x","y")', "b": "ok, fine"}])
    check("and survives the file", parse(text), [{"a": "'=HYPERLINK(\"http://x\",\"y\")", "b": "ok, fine"}])


def pure_masking() -> None:
    print("\n=== A nested field is read by its name ===")
    want = {"pan": "pan", "PanNumber": "pan", "pan_no": "pan", "company": None, "aadhaar_number": "government_id", "uidNumber": "government_id",
            "passport": "government_id", "tax_id": "government_id", "taxIdentificationNumber": "government_id", "ssn": "government_id",
            "driving_licence": "government_id", "id_number": "government_id", "document_number": "government_id",
            "bank_account_number": "bank", "bankAccount": "bank", "iban": "bank", "upi_id": "bank", "bank": "bank",
            "date_of_birth": "whole", "dob": "whole", "phone": "whole", "mobile_number": "whole", "email": "whole", "account_number": "whole", "folio": "whole",
            "aml_screened": "withheld", "pep_check": "withheld", "sanctions_hit": "withheld", "monitoring": "withheld", "notes": "withheld", "comment": "withheld",
            "status": None, "id_verified": None, "occupation": None, "tax": None, "residency": None, "expansion": None, "spending": None}
    check("each name is what it says", {k: data_export.classify(k) for k in want}, want)
    check("a number inside an identifier's block is that identifier", (data_export.classify("number", "government_id"), data_export.classify("account_number", "bank")),
          ("government_id", "bank"))
    check("the last four show, and four or fewer show none", (data_export.last_four("4321 8765 2468"), data_export.last_four("1234"), data_export.last_four(987654)),
          ("\u2022" * 6 + "2468", "\u2022" * 6, "\u2022" * 6 + "7654"))
    seen = data_export.Masking()
    out = data_export.masked_record("person", {"external_id": "x", "full_name": "A", "email": "a@b.test", "kyc": {
        "passport": {"number": "Z1234567", "expiry": "2030-01-01", "country": "IN"}, "phone": "919876543210", "weird key! 9988776655": "v",
        "banks": [{"bank_account": "9988776655", "holder": "A"}], "tax_id": None, "id_verified": True}}, seen)
    check("an expiry and a country inside a passport are not the identifier", (out["kyc"]["passport"], out["kyc"]["banks"]),
          ({"number": "\u2022" * 6 + "4567", "expiry": "2030-01-01", "country": "IN"}, [{"bank_account": "\u2022" * 6 + "6655", "holder": "A"}]))
    check("a phone of twelve digits is a phone, not an Aadhaar number", out["kyc"]["phone"], "919876543210")
    check("nothing and a yes are left as they are", (out["kyc"]["tax_id"], out["kyc"]["id_verified"]), (None, True))
    report = seen.report()
    check("the report lists field names", (report["masked"]["government_id"]["fields"], report["masked"]["bank"]["fields"], report["left_whole"]["fields"]),
          (["person.kyc.passport.number"], ["person.kyc.banks.[].bank_account"], ["person.email", "person.kyc.phone"]))
    check("and a field name that could itself be data is not written down", "9988776655" in json.dumps(report), False)


async def contract_records(s, firm, other, users, homes, ex, today) -> None:
    print("\n=== The contract records, as JSON (B-653) ===")
    before = (await s.execute(select(func.count()).select_from(AuditEvent).where(AuditEvent.event_type == data_export.EVENT))).scalar_one()
    name, text, count = await data_export.download(s, firm, users["comp"], "contract_records")
    doc = json.loads(text)
    check("the file is JSON, named for what it is, with every record counted", (name, count, doc["scope"], doc["contract_version"]),
          (f"contract-records-firm-{today.isoformat()}.json", 23, "firm", "1"))
    check("every domain of the contract is in it", tuple(doc["domains"]), data_export.CONTRACT_DOMAINS)
    check("each kind of record, counted", doc["records"], {"household": 2, "person": 2, "legal_entity": 1, "mandate": 2, "account": 2, "holding": 2, "tax_lot": 2,
                                                         "txn": 2, "instrument": 2, "price": 2, "crm_contact": 2, "crm_opportunity": 1, "crm_activity": 1})
    check("holdings, tax lots, prices and the CRM are there", ({r["entity"] for r in doc["domains"]["positions"]}, {r["entity"] for r in doc["domains"]["prices"]},
                                                              {r["entity"] for r in doc["domains"]["crm"]}),
          ({"holding", "tax_lot"}, {"instrument", "price"}, {"crm_contact", "crm_opportunity", "crm_activity"}))
    check("only this firm's", [w for w in ("Other family", "Other Prospect", "FUNDO") if w in text], [])
    person = next(r for r in doc["domains"]["parties"] if r["entity"] == "person" and r["full_name"] == "Iyer Person")
    kyc = person["kyc"]
    tail = lambda v: "\u2022" * 6 + v.replace(" ", "")[-4:]
    check("a PAN is masked wherever it sits: its own field, the nested one, and inside other words",
          (person["pan_masked"], kyc["pan"], kyc["said"]), (tail(PAN), tail(PAN), f"gave PAN {tail(PAN)} at the branch"))
    check("no whole PAN is anywhere in the file", [p for p in (PAN, "AAATI1234K") if p in text], [])
    check("a government identifier shows its last four", (kyc["aadhaar_number"], kyc["passport"]["number"], kyc["tax_id"], kyc["id_number"], kyc["documents"][0]["document_number"]),
          (tail(AADHAAR), tail(PASSPORT), tail(TAXID), tail("SECRET-ID-1"), tail("DOC-11223344")))
    check("and so does a bank account, the bank's name left", (kyc["bank"]["account_number"], kyc["bank"]["name"]), (tail(BANK), "HDFC Bank"))
    check("twelve digits alone are masked under any name", kyc["loose"], tail(AADHAAR))
    check("none of them is whole anywhere in the file", [w for w in (AADHAAR, AADHAAR.replace(" ", ""), PASSPORT, BANK, TAXID, "SECRET-ID-1", "DOC-11223344") if w in text], [])
    check("a date of birth, a phone and an email are as on record", (person["email"], kyc["phone"], person["profile"]["date_of_birth"], kyc["passport"]["expiry"]),
          ("p@example.test", PHONE, "1975-03-02", "2031-04-01"))
    check("account and folio numbers are as on record", {r["account_number"] for r in doc["domains"]["accounts"] if r["entity"] == "account"}, {"FOLIO-1"})
    check("what is not an identifier is as on record", (kyc["status"], kyc["id_verified"], person["profile"]["occupation"]), ("verified", True, "Surgeon"))
    check("screening fields are withheld", [k for k in ("aml_screened", "pep_check") if k in kyc] + [w for w in ("SCREEN-RESULT",) if w in text], [])
    check("and every staff note: the household's, the contact's, the activity's, a nested one",
          [w for w in ("STAFF-NOTE-ON-HOUSEHOLD", "STAFF-NOTE-ON-CONTACT", "STAFF-NOTE-ON-ACTIVITY", "private profile note", "household values note") if w in text], [])
    home = next(r for r in doc["domains"]["parties"] if r["entity"] == "household" and r["name"] == "Iyer family")
    check("a household's values are carried, and a lineage less its note", (home["values"], {json.dumps(r["lineage"]) for r in doc["domains"]["activity"]}),
          ({"exclusions": ["tobacco"]}, {json.dumps({})}))
    m = doc["masking"]
    check("the file says what it masked, by field name", (m["masked"]["pan"]["fields"], m["masked"]["government_id"]["fields"], m["masked"]["bank"]["fields"]),
          (["legal_entity.pan", "person.kyc.pan", "person.kyc.said", "person.pan"],
           ["person.kyc.aadhaar_number", "person.kyc.documents.[].document_number", "person.kyc.id_number", "person.kyc.loose", "person.kyc.passport.number", "person.kyc.tax_id"],
           ["person.kyc.bank.account_number"]))
    check("what it left whole", m["left_whole"]["fields"], ["account.account_number", "crm_contact.email", "crm_contact.phone", "person.email", "person.kyc.phone", "person.profile.date_of_birth"])
    check("and what it withheld", m["withheld"]["fields"], ["crm_activity.detail", "crm_contact.notes", "household.notes", "household.values.notes", "person.kyc.aml_screened",
                                                           "person.kyc.pep_check", "person.profile.note", "txn.lineage.note"])
    check("it says the rule is by field name, and what the owner still decides", ("Not a reading of the text" in m["rule"], m["owner_decides"] == data_export.OWNER_DECIDES,
                                                                                (m["pan"], m["account_numbers"])), (True, True, ("masked", "account and folio numbers as on record")))
    check("it never says the file is free of identifiers", [w for w in ("anonymis", "de-identified", "compliant", "no identifiers") if w in text.lower()], [])

    print("\n=== One household's ===")
    name, text, count = await data_export.download(s, firm, users["admin"], "contract_records", household_id=homes["Iyer family"].id)
    one = json.loads(text)
    check("its own records alone", (name, one["scope"], one["household_id"], one["records"]),
          (f"contract-records-household-{today.isoformat()}.json", "household", str(homes["Iyer family"].id),
           {"household": 1, "person": 1, "legal_entity": 1, "mandate": 1, "account": 1, "holding": 1, "tax_lot": 1, "txn": 1, "instrument": 1, "price": 1,
            "crm_contact": 1, "crm_opportunity": 1, "crm_activity": 1}))
    check("nothing of the other household, and no contact tied to none", [w for w in ("Rao", "FUNDR", "Cold Prospect", "cold@example.test") if w in text], [])
    check("and it says how many contacts it left out, never who", one["not_included"], [{"domain": "crm", "what": "contacts recorded against no household, or another", "count": 1}])
    await refused("a request must be that household's access request", data_export.download(s, firm, users["comp"], "contract_records", request="DR-0001"), "another household")
    _, text, _ = await data_export.download(s, firm, users["comp"], "contract_records", household_id=homes["Iyer family"].id, request="DR-0001")
    check("for an access request it is still masked", [w for w in (PAN, AADHAAR, PASSPORT, BANK) if w in text], [])

    print("\n=== The audit entry says what was masked and what was left whole, by field name ===")
    events = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == data_export.EVENT, AuditEvent.subject == "contract_records")
                              .order_by(AuditEvent.created_at, AuditEvent.id))).scalars().all()
    after = (await s.execute(select(func.count()).select_from(AuditEvent).where(AuditEvent.event_type == data_export.EVENT))).scalar_one()
    check("three downloads, three entries, the refused one none", (len(events), after - before, {e.firm_id for e in events}), (3, 3, {firm.id}))
    whole = next(e for e in events if e.detail["scope"] == "firm").detail
    check("who, the file, the format and how many of each", (whole["dataset"], whole["format"], whole["rows"], whole["records"]["tax_lot"], whole["pan"]),
          ("contract_records", "json", 23, 2, "masked"))
    check("the masked fields by name", (whole["masked"]["pan"], whole["masked"]["bank"], "person.kyc.aadhaar_number" in whole["masked"]["government_id"]),
          (["legal_entity.pan", "person.kyc.pan", "person.kyc.said", "person.pan"], ["person.kyc.bank.account_number"], True))
    check("the fields left whole, and that account and folio numbers are as on record", (whole["left_whole"], whole["account_numbers"]),
          (["account.account_number", "crm_contact.email", "crm_contact.phone", "person.email", "person.kyc.phone", "person.profile.date_of_birth"],
           "account and folio numbers as on record"))
    check("the fields withheld, and the rule", ("household.notes" in whole["withheld"], "person.kyc.pep_check" in whole["withheld"], "not a reading of free text" in whole["masking_rule"]), (True, True, True))
    by_request = [e.detail for e in events if e.detail.get("request")]
    check("the request it answered is named", [(d["request"], d["scope"], d["household_id"]) for d in by_request], [("DR-0001", "household", str(homes["Iyer family"].id))])
    logged = json.dumps([e.detail for e in events])
    check("never a value", [w for w in ("Iyer", "Rao", "FOLIO-1", PAN, "234K", "2468", PHONE, "p@example.test", "Surgeon", "STAFF-NOTE") if w in logged], [])
    made = (await ex["admin"].read_data_exports({}))["exports"]
    mine = [e for e in made if e["dataset"] == "contract_records"]
    check("the exports made show the JSON file with counts of field names, not the names' values", sorted((e["format"], e["rows"], e["masked_fields"], e["whole_fields"], e["withheld_fields"]) for e in mine),
          sorted([("JSON", 23, 11, 6, 8), ("JSON", 13, 11, 6, 8), ("JSON", 13, 11, 6, 8)]))
    check("and a CSV export carries no such count", {(e["format"], e["masked_fields"]) for e in made if e["dataset"] != "contract_records"}, {("CSV", None)})
    check("the other firm reads none of it", (await ex["othercomp"].read_data_exports({}))["exports"], [])
    await refused("a client is refused whatever household they name", data_export.download(s, firm, users["client"], "contract_records", household_id=homes["Iyer family"].id),
                  "compliance or the administrator")
    check("a whole PAN is not built (B-652 waits for the owner)", [n for n in dir(data_export) if "unmask" in n.lower() or "whole_pan" in n.lower()], [])


async def main() -> int:
    pure()
    pure_masking()
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            firm = Firm(id=uuid.uuid4(), name="IN", slug="in", base_currency="INR", jurisdiction="IN", settings={})
            other = Firm(id=uuid.uuid4(), name="IN2", slug="in2", base_currency="INR", jurisdiction="IN", settings={})
            s.add_all([firm, other])
            await s.flush()
            users = {}
            for key, role, f in (("adv", UserRole.ADVISER, firm), ("comp", UserRole.COMPLIANCE, firm), ("admin", UserRole.ADMIN, firm),
                                 ("ops", UserRole.OPERATIONS, firm), ("branch", UserRole.BRANCH_LEADER, firm), ("client", UserRole.CLIENT, firm),
                                 ("othercomp", UserRole.COMPLIANCE, other)):
                u = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t", full_name=key.capitalize(), role=role, hashed_password="x")
                s.add(u)
                users[key] = u
            today = firm_time.today(firm)
            homes = {}
            for f, name, evil in ((firm, "Iyer family", "=cmd|' /C calc'!A0"), (firm, "Rao family", "Rao savings"), (other, "Other family", "Other account")):
                h = Household(id=uuid.uuid4(), firm_id=f.id, name=name)
                s.add(h)
                await s.flush()
                p = Person(id=uuid.uuid4(), firm_id=f.id, household_id=h.id, full_name=name.split()[0] + " Person", email="p@example.test", pan=PAN,
                           kyc=dict(KYC), profile={"note": "private profile note", "occupation": "Surgeon", "date_of_birth": "1975-03-02"})
                s.add(p)
                await s.flush()
                m = Mandate(id=uuid.uuid4(), firm_id=f.id, person_id=p.id, name=f"{name} mandate", mandate_type="advisory")
                s.add(m)
                await s.flush()
                a = Account(id=uuid.uuid4(), firm_id=f.id, mandate_id=m.id, name=evil, account_number="FOLIO-1", custodian="CAMS")
                i = Instrument(id=uuid.uuid4(), firm_id=f.id, symbol="FUND" + name[0], name="@Fund " + name, asset_class="equity", currency="INR")
                s.add_all([a, i])
                await s.flush()
                hold = Holding(id=uuid.uuid4(), firm_id=f.id, account_id=a.id, instrument_id=i.id, quantity=10, market_value=1100, cost_basis=1000)
                s.add_all([hold, Price(firm_id=f.id, instrument_id=i.id, as_of=today - timedelta(days=1), close=110, currency="INR", source="amfi", is_real=True)])
                await s.flush()
                s.add(TaxLot(firm_id=f.id, holding_id=hold.id, quantity=10, cost_per_unit=100, acquired_on=today - timedelta(days=5)))
                s.add(Transaction(firm_id=f.id, account_id=a.id, instrument_id=i.id, txn_type="buy", quantity=10, price=100, amount=-1000,
                                  trade_date=today - timedelta(days=5), lineage={"note": "private lineage"}))
                s.add(Sip(firm_id=f.id, account_id=a.id, instrument_id=i.id, amount=5000, day_of_month=5, starts_on=today - timedelta(days=90),
                          evidence_ref="+registration form 12", recorded_by="Ops", history=[{"status": "bought"}, {"status": "paused"}]))
                homes[name] = h
            s.add(LegalEntity(id=uuid.uuid4(), firm_id=firm.id, household_id=homes["Iyer family"].id, name="Iyer Trust", entity_type="trust", pan="AAATI1234K"))
            homes["Iyer family"].values = {"exclusions": ["tobacco"], "notes": "household values note"}
            homes["Iyer family"].notes = "STAFF-NOTE-ON-HOUSEHOLD"
            known = CrmContact(id=uuid.uuid4(), firm_id=firm.id, full_name="Iyer Person", email="p@example.test", phone=PHONE, household_id=homes["Iyer family"].id,
                               notes="STAFF-NOTE-ON-CONTACT", owner_user_id=users["adv"].id)
            cold = CrmContact(id=uuid.uuid4(), firm_id=firm.id, full_name="Cold Prospect", email="cold@example.test")
            theirs = CrmContact(id=uuid.uuid4(), firm_id=other.id, full_name="Other Prospect", email="o@example.test")
            s.add_all([known, cold, theirs])
            await s.flush()
            deal = CrmOpportunity(id=uuid.uuid4(), firm_id=firm.id, contact_id=known.id, title="Second mandate", stage="lead")
            s.add(deal)
            await s.flush()
            s.add(CrmActivity(firm_id=firm.id, contact_id=known.id, opportunity_id=deal.id, activity_type="call", occurred_at=utcnow(),
                              detail="STAFF-NOTE-ON-ACTIVITY", logged_by_user_id=users["adv"].id))
            await s.flush()
            ex = {k: ToolExecutors(s, u.id, u.role, u.firm_id) for k, u in users.items()}

            print("\n=== Who exports ===")
            check("compliance and the administrator", decision_rights.DATA_EXPORTERS, frozenset({UserRole.COMPLIANCE, UserRole.ADMIN}))
            check("the tool is theirs, reads only and takes no input", (TOOLS["read_data_exports"].roles_required, TOOLS["read_data_exports"].change_state,
                                                                       TOOLS["read_data_exports"].inputs), ({UserRole.COMPLIANCE, UserRole.ADMIN}, ToolChangeState.NO, []))
            check("the view opens for compliance (and the administrator, as every view)", OPEN_VIEWS["data_exports"], ("/studio/data-exports", "Data exports", {UserRole.COMPLIANCE}))
            for who in ("adv", "ops", "branch", "client"):
                await refused(f"{who} exports nothing", data_export.download(s, firm, users[who], "client_master"), "compliance or the administrator")
                await refused(f"{who} does not read the exports", ex[who].read_data_exports({}), "compliance or the administrator")
            check("a refused export leaves no audit entry", (await s.execute(select(func.count()).select_from(AuditEvent))).scalar_one(), 0)
            await refused("the file is one of four", data_export.download(s, firm, users["comp"], "holdings"), "one of", "contract_records")
            for who in ("adv", "ops", "branch", "client"):
                await refused(f"{who} exports no contract records", data_export.download(s, firm, users[who], "contract_records"), "compliance or the administrator")
            await refused("another firm's household is refused for the JSON file too", data_export.download(s, firm, users["comp"], "contract_records",
                          household_id=homes["Other family"].id), "not found")
            check("and none of those left an audit entry", (await s.execute(select(func.count()).select_from(AuditEvent))).scalar_one(), 0)
            await refused("another firm's household is refused", data_export.download(s, firm, users["comp"], "client_master",
                          household_id=homes["Other family"].id), "not found")

            print("\n=== The tool exports nothing ===")
            out = await ex["comp"].read_data_exports({})
            check("it counts rows by file", {d["key"]: d["rows"] for d in out["datasets"]}, {"client_master": 9, "transactions": 2, "sip_registry": 2, "contract_records": 23})
            check("three are CSV and the contract records are JSON", [d["format"] for d in out["datasets"]], ["CSV", "CSV", "CSV", "JSON"])
            check("it says how the JSON file masks, and that it is not a reading of free text", ("field name" in out["masking"]["rule"], "Not a reading" in out["masking"]["rule"],
                                                                                              len(out["masking"]["owner_decides"])), (True, True, 4))
            check("the message says so too, and never that the file is free of identifiers", ("not by reading free text" in out["message"], "owner" in out["message"].lower(),
                                                                                             any(w in out["message"].lower() for w in ("no identifiers", "fully masked", "anonymis", "compliant"))), (True, True, False))
            blob = json.dumps(out, default=str)
            check("and carries no client's name, PAN or account", [w for w in ("Iyer", "Rao", PAN, "FOLIO-1", "p@example.test") if w in blob], [])
            check("it says the PAN is masked and whose decision the rest is", (out["pan"]["state"], "Owner" in out["pan"]["waits_for"]), ("masked", True))
            check("reading it wrote no audit entry", (await s.execute(select(func.count()).select_from(AuditEvent))).scalar_one(), 0)

            print("\n=== The client master ===")
            name, text, count = await data_export.download(s, firm, users["comp"], "client_master")
            rows = parse(text)
            check("the file is named for what it is, not whom", (name, count), (f"client-master-firm-{today.isoformat()}.csv", 9))
            check("its columns are the fixed ones", tuple(rows[0].keys()), data_export.COLUMNS["client_master"])
            check("two households, three people and entities, two mandates, two accounts", sorted(r["record"] for r in rows),
                  ["account", "account", "household", "household", "legal_entity", "mandate", "mandate", "person", "person"])
            check("only this firm's", [r for r in rows if "Other" in (r["household"] or "") or "Other" in r["name"]], [])
            check("account and folio numbers are as on record, not masked", {r["account_number"] for r in rows if r["record"] == "account"}, {"FOLIO-1"})
            check("a PAN is masked, a person's and an entity's", sorted({r["pan_masked"] for r in rows if r["pan_masked"]}), ["\u2022" * 6 + "234K"])
            check("no whole PAN is anywhere in the file", [p for p in (PAN, "AAATI1234K") if p in text], [])
            check("the mask keeps only the tail a person checks against", all(r["pan_masked"].endswith(("234K",)) and r["pan_masked"] != PAN for r in rows if r["pan_masked"]), True)
            check("nested details are not in it", [w for w in ("SECRET-ID-1", "private profile note") if w in text], [])
            evil = next(r for r in rows if r["record"] == "account" and r["household"] == "Iyer family")
            check("an account name that starts with = is text", evil["name"], "'=cmd|' /C calc'!A0")
            check("every account and mandate carries its household", [r["record"] for r in rows if not r["household_id"]], [])

            print("\n=== Transactions and the SIP registry ===")
            _, text, count = await data_export.download(s, firm, users["admin"], "transactions")
            rows = parse(text)
            check("the firm's two trades, with account and household", (count, sorted(r["household"] for r in rows)), (2, ["Iyer family", "Rao family"]))
            check("a negative amount is a number, not prefixed", {r["amount"] for r in rows}, {"-1000.0"})
            check("a lineage note is not in it", "private lineage" in text, False)
            _, text, count = await data_export.download(s, firm, users["comp"], "sip_registry", household_id=homes["Iyer family"].id)
            rows = parse(text)
            check("one household's SIP alone", (count, rows[0]["household"], rows[0]["amount"], rows[0]["instalments_tried"]), (1, "Iyer family", "5000.0", "1"))
            check("evidence and a fund name that start with + or @ are text", (rows[0]["evidence_ref"], rows[0]["fund"]), ("'+registration form 12", "'@Fund Iyer family"))
            check("no cell in any file starts with a formula character",
                  [c for d in data_export.DATASETS for r in parse(data_export.to_csv(data_export.COLUMNS[d], await data_export.rows_of(s, firm, d)))
                   for c in r.values() if c[:1] in ("=", "+", "@") or (c[:1] == "-" and not c.lstrip("-").replace(".", "").isdigit())], [])

            print("\n=== Every export is on the audit log, and only what it was ===")
            events = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == data_export.EVENT).order_by(AuditEvent.created_at, AuditEvent.id))).scalars().all()
            check("three exports, three entries, in this firm", (len(events), {e.firm_id for e in events}), (3, {firm.id}))
            by = {e.subject: e for e in events}
            check("who, which file, how many rows", [(by[k].actor_email, by[k].detail["rows"], by[k].detail["scope"]) for k in ("client_master", "transactions", "sip_registry")],
                  [("comp@t", 9, "firm"), ("admin@t", 2, "firm"), ("comp@t", 1, "household")])
            check("the one household is named by its id, and the PAN as masked", (by["sip_registry"].detail["household_id"], by["sip_registry"].detail["pan"]),
                  (str(homes["Iyer family"].id), "masked"))
            check("and says account and folio numbers are as on record", {e.detail["account_numbers"] for e in events}, {"account and folio numbers as on record"})
            logged = json.dumps([e.detail for e in events])
            check("never the contents", [w for w in ("Iyer", "Rao", "FOLIO-1", "calc", PAN) if w in logged], [])
            check("nothing on the decision ledger, and no task", ((await s.execute(select(func.count()).select_from(LedgerEntry))).scalar_one(),
                                                                (await s.execute(select(func.count()).select_from(Task).where(Task.source != "access_log"))).scalar_one()), (0, 0))
            out = await ex["admin"].read_data_exports({})
            check("the exports made are listed, newest first, with who and how many", sorted((e["label"], e["by"], e["rows"], e["household"]) for e in out["exports"]),
                  sorted([("SIP registry", "Comp", 1, "Iyer family"), ("Transactions", "Admin", 2, None), ("Client master", "Comp", 9, None)]))
            check("the other firm sees none of them", (await ex["othercomp"].read_data_exports({}))["exports"], [])

            print("\n=== For a data access request ===")
            await ex["adv"].execute("record_data_request", {"kind": "access", "household_id": str(homes["Iyer family"].id), "made_by": "Iyer Person",
                                                           "channel": "email", "evidence": "Email 20 Dec, client drive", "summary": "Asked for a copy of her data"})
            await ex["adv"].execute("record_data_request", {"kind": "grievance", "household_id": str(homes["Iyer family"].id), "made_by": "Iyer Person",
                                                           "channel": "email", "evidence": "Email 21 Dec, client drive", "summary": "Unhappy with a reply"})
            await refused("an export for a request is that household's", data_export.download(s, firm, users["comp"], "client_master", request="DR-0001"), "another household")
            await refused("and the request is an access request", data_export.download(s, firm, users["comp"], "client_master",
                          household_id=homes["Iyer family"].id, request="DR-0002"), "not an access request")
            await refused("an unknown request is refused", data_export.download(s, firm, users["comp"], "client_master",
                          household_id=homes["Iyer family"].id, request="DR-0099"), "no data request")
            _, text, count = await data_export.download(s, firm, users["comp"], "client_master", household_id=homes["Iyer family"].id, request="dr-0001")
            check("the household's five records only", (count, {r["household"] for r in parse(text)}), (5, {"Iyer family"}))
            seen = (await ex["comp"].read_data_requests({"reference": "DR-0001"}))["requests"][0]
            check("the request shows one export made for it", seen["exports"], 1)

            await contract_records(s, firm, other, users, homes, ex, today)

            print("\n=== The route ===")
            got = await api.download("contract_records", household=homes["Rao family"].id, request=None, user=users["comp"], firm=firm, session=s)
            check("the JSON file is a JSON attachment that is not cached", (got.media_type, got.headers["content-disposition"].startswith("attachment; filename=contract-records-household-"),
                                                                          got.headers["content-disposition"].endswith(".json"), got.headers["cache-control"]),
                  ("application/json; charset=utf-8", True, True, "no-store"))
            check("and parses, the Rao household's alone", {r["name"] for r in json.loads(got.body.decode("utf-8"))["domains"]["parties"] if r["entity"] == "household"}, {"Rao family"})
            got = await api.download("transactions", household=homes["Rao family"].id, request=None, user=users["comp"], firm=firm, session=s)
            check("it answers a CSV attachment that is not cached", (got.media_type, got.headers["content-disposition"].startswith("attachment; filename=transactions-household-"),
                                                                   got.headers["cache-control"]), ("text/csv; charset=utf-8", True, "no-store"))
            check("one row, the Rao trade", len(parse(got.body.decode("utf-8-sig"))), 1)
            for label, dataset, user, kwargs, status in (("an adviser is refused by the module", "client_master", users["adv"], {}, 403),
                                                         ("an unknown file is a bad request", "holdings", users["comp"], {}, 400),
                                                         ("another firm's household is not found", "client_master", users["comp"], {"household": homes["Other family"].id}, 404)):
                try:
                    await api.download(dataset, request=None, user=user, firm=firm, session=s, **{"household": None, **kwargs})
                    check(label, "answered", status)
                except HTTPException as e:
                    check(label, e.status_code, status)
            check("a household named on the route is recorded as a read of it", ("household" in access_note.HOUSEHOLD_PARAMS,
                                                                                 "household" in inspect.signature(api.download).parameters), (True, True))
            check("and a whole-firm export is listed as not a row per household", any("export of the whole firm" in n["what"].lower() for n in access_log.NOT_LOGGED), True)
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
