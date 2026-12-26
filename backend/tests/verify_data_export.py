"""Prove the exports of the client master, the transactions and the SIP registry (B-615): compliance and the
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
from app.core.db import Base
from app.core.tools import OPEN_VIEWS, TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.engagement import Task
from app.models.enums import UserRole
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, LegalEntity, Mandate, Person
from app.models.identity import AuditEvent, User
from app.models.portfolio import Instrument, Transaction
from app.models.sip import Sip
from app.models.tenant import Firm

PASS, FAIL = [], []
PAN = "ABCPI1234K"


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


async def main() -> int:
    pure()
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
                           kyc={"id_number": "SECRET-ID-1"}, profile={"note": "private profile note"})
                s.add(p)
                await s.flush()
                m = Mandate(id=uuid.uuid4(), firm_id=f.id, person_id=p.id, name=f"{name} mandate", mandate_type="advisory")
                s.add(m)
                await s.flush()
                a = Account(id=uuid.uuid4(), firm_id=f.id, mandate_id=m.id, name=evil, account_number="FOLIO-1", custodian="CAMS")
                i = Instrument(id=uuid.uuid4(), firm_id=f.id, symbol="FUND" + name[0], name="@Fund " + name, asset_class="equity", currency="INR")
                s.add_all([a, i])
                await s.flush()
                s.add(Transaction(firm_id=f.id, account_id=a.id, instrument_id=i.id, txn_type="buy", quantity=10, price=100, amount=-1000,
                                  trade_date=today - timedelta(days=5), lineage={"note": "private lineage"}))
                s.add(Sip(firm_id=f.id, account_id=a.id, instrument_id=i.id, amount=5000, day_of_month=5, starts_on=today - timedelta(days=90),
                          evidence_ref="+registration form 12", recorded_by="Ops", history=[{"status": "bought"}, {"status": "paused"}]))
                homes[name] = h
            s.add(LegalEntity(id=uuid.uuid4(), firm_id=firm.id, household_id=homes["Iyer family"].id, name="Iyer Trust", entity_type="trust", pan="AAATI1234K"))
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
            await refused("the file is one of three", data_export.download(s, firm, users["comp"], "holdings"), "one of")
            await refused("another firm's household is refused", data_export.download(s, firm, users["comp"], "client_master",
                          household_id=homes["Other family"].id), "not found")

            print("\n=== The tool exports nothing ===")
            out = await ex["comp"].read_data_exports({})
            check("it counts rows by file", {d["key"]: d["rows"] for d in out["datasets"]}, {"client_master": 9, "transactions": 2, "sip_registry": 2})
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

            print("\n=== The route ===")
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
