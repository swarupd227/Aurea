"""A household's currency is stored, recorded by a person, and read (B-713, B-16).

A household in a firm used to be shown in the firm's currency whatever its money was in, so a US or UK household of a New
Zealand firm read as NZD. The currency is now a fact on the household: none recorded means the firm's, and says so. A
person records it through a tool with a Confirm card. Nothing converts: an item in another currency is listed and left
out of every sum, measured against the household's own currency.

Run from backend/:  .venv\\Scripts\\python.exe -m tests.verify_nz_currency
"""
from __future__ import annotations

import asyncio
import pathlib
import sys
import uuid
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.aurea_core import balance_sheet, protection
from app.aurea_core.graph import household_brain
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.balance_sheet import BalanceItem
from app.models.enums import UserRole
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import AuditEvent, User
from app.models.tenant import Firm

PASS, FAIL = [], []
ROOT = pathlib.Path(__file__).resolve().parents[2]
TOOL = "record_household_currency"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, contains: str | None = None) -> None:
    try:
        await coro
    except ExecutorError as e:
        ok = contains is None or contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:120]}")
    except Exception as e:  # noqa: BLE001
        FAIL.append(label)
        print(f"  FAIL  {label}: raised {type(e).__name__}: {e}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def book(s, firm, name, currency, *, jurisdiction=None) -> Household:
    h = Household(id=uuid.uuid4(), firm_id=firm.id, name=name, values={"jurisdiction": jurisdiction} if jurisdiction else {})
    s.add(h)
    await s.flush()
    p = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name=f"{name} Person", date_of_birth=date(1975, 1, 1), profile={})
    s.add(p)
    await s.flush()
    m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=p.id, name=f"{name} mandate", mandate_type="advisory", suitability={}, constraints={})
    s.add(m)
    await s.flush()
    s.add(Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m.id, name=f"{name} A/C", currency=currency, cash_balance=250000))
    for amount, ccy, lender in ((100000, "USD", "US mortgage"), (5000, "NZD", "NZ car loan")):
        s.add(BalanceItem(firm_id=firm.id, household_id=h.id, side="liability", kind="mortgage" if ccy == "USD" else "other_debt", name=lender,
                          amount=amount, currency=ccy, as_of=date(2026, 12, 1), source_document="statement", recorded_by="test"))
    await s.flush()
    return h


async def main() -> int:
    print("\n=== B-713: the tool ===")
    tool = TOOLS.get(TOOL)
    check("the tool exists and stops for a Confirm card",
          (tool is not None, tool.change_state == ToolChangeState.PAUSE_FOR_CONFIRMATION if tool else None), (True, True))
    check("the column is added to a deployed database", "ALTER TABLE household ADD COLUMN IF NOT EXISTS currency" in
          (ROOT / "backend" / "app" / "db_bootstrap.py").read_text(encoding="utf-8"), True)
    check("the tool has a card and opens beside the conversation",
          [f'case "{TOOL}":' in (ROOT / "frontend" / p).read_text(encoding="utf-8")
           for p in ("app/workspace/components/artifacts/ArtifactRenderer.tsx", "lib/paneViews.ts")], [True, True])

    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            firm = Firm(id=uuid.uuid4(), name="Kea", slug="kea", base_currency="NZD", jurisdiction="NZ", regulator="FMA", settings={})
            other = Firm(id=uuid.uuid4(), name="Other", slug="other-nz", base_currency="NZD", jurisdiction="NZ", regulator="FMA", settings={})
            s.add_all([firm, other])
            await s.flush()
            adviser = User(id=uuid.uuid4(), firm_id=firm.id, email="a@kea.test", full_name="Aroha", role=UserRole.ADVISER, hashed_password="x")
            compliance = User(id=uuid.uuid4(), firm_id=firm.id, email="c@kea.test", full_name="Cam", role=UserRole.COMPLIANCE, hashed_password="x")
            s.add_all([adviser, compliance])
            home = await book(s, firm, "Ngata", "NZD")
            abroad = await book(s, firm, "Smith", "USD", jurisdiction="US")
            elsewhere = await book(s, other, "Elsewhere", "USD")
            await s.commit()

            print("\n=== with nothing recorded, the firm's currency, and it says so ===")
            brain = await household_brain(s, abroad.id, firm_id=firm.id)
            check("the brain reads the firm's currency", (brain["currency"], brain.get("currency_source")), ("NZD", "firm"))
            sheet = await balance_sheet.for_household(s, abroad.id, firm_id=firm.id)
            check("the balance sheet is in NZD and leaves the USD mortgage out", (sheet["currency"], sheet["liabilities"]["total"],
                  [i["name"] for i in sheet["not_converted"]]), ("NZD", 5000.0, ["US mortgage"]))

            if tool is None:
                print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
                return 1
            print("\n=== a person records it, behind a Confirm card ===")
            ex = ToolExecutors(s, adviser.id, adviser.role, firm.id)
            args = {"household_id": str(abroad.id), "currency": "usd", "source_document": "Custodian statement, Nov 2026"}
            before = (await s.execute(select(func.count()).select_from(AuditEvent))).scalar()
            preview = await ex.preview_change(TOOL, args)
            shown = {r["label"]: r["value"] for r in (preview or {}).get("rows", [])}
            check("the card names the household, the currency, what stood and the document",
                  (shown.get("Household"), shown.get("Currency"), shown.get("Was"), shown.get("Document")),
                  ("Smith", "USD", "NZD · the firm's, none recorded", "Custodian statement, Nov 2026"))
            await s.refresh(abroad)
            check("showing the card writes nothing", (abroad.currency, (await s.execute(select(func.count()).select_from(AuditEvent))).scalar() - before), (None, 0))
            await refused("a currency no market here uses", ex.preview_change(TOOL, {**args, "currency": "XYZ"}), "one of")
            await refused("no document", ex.preview_change(TOOL, {**args, "source_document": " "}), "document")
            await refused("a household whose accounts are in another currency",
                          ex.preview_change(TOOL, {**args, "household_id": str(home.id)}), "NZD")
            await refused("another firm's household", ex.preview_change(TOOL, {**args, "household_id": str(elsewhere.id)}), "not found")
            await refused("compliance does not record it",
                          ToolExecutors(s, compliance.id, compliance.role, firm.id).preview_change(TOOL, args), "adviser")

            out = await ex.execute(TOOL, args)
            await s.commit()
            await s.refresh(abroad)
            check("it is stored on the household", abroad.currency, "USD")
            check("the result is figures for the card", (out.get("household"), out.get("currency"), out.get("currency_source"), out.get("was")),
                  ("Smith", "USD", "household", "NZD"))
            check("and names what is not done", out.get("not_converted"), True)
            events = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == "household.currency_recorded"))).scalars().all()
            check("on the audit log, with the document", [(e.subject, e.detail.get("currency"), e.detail.get("was"), e.detail.get("document")) for e in events],
                  [("Smith", "USD", "NZD", "Custodian statement, Nov 2026")])
            await refused("recording the same again", ex.preview_change(TOOL, args), "already")

            print("\n=== and it is read ===")
            brain = await household_brain(s, abroad.id, firm_id=firm.id)
            check("the brain reads the household's currency", (brain["currency"], brain.get("currency_source")), ("USD", "household"))
            sheet = await balance_sheet.for_household(s, abroad.id, firm_id=firm.id)
            check("the balance sheet is in USD, counts the USD mortgage and leaves the NZD loan out",
                  (sheet["currency"], sheet["liabilities"]["total"], [i["name"] for i in sheet["not_converted"]]), ("USD", 100000.0, ["NZ car loan"]))
            check("and says whose currency it is", sheet.get("currency_source"), "household")
            cover = await protection.for_household(s, abroad.id, firm_id=firm.id)
            check("protection reads it too", cover["currency"], "USD")
            unchanged = await balance_sheet.for_household(s, home.id, firm_id=firm.id)
            check("a household with none recorded is unchanged", (unchanged["currency"], unchanged.get("currency_source"), unchanged["liabilities"]["total"]),
                  ("NZD", "firm", 5000.0))
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
