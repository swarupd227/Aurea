"""Prove B-506: what was charged, on a proper invoice (L200-5 defects E14 and E15, and GST).

  1. E15: a downloaded invoice carries the day it was issued, not the day it is downloaded; a draft or held bill says it
     is not issued; money is written the way the currency's own people write it.
  2. E14: a client's annual fee reads each mandate on its own schedule; "this year" is the market's financial year; a
     performance fee taken from cash is in the client's total and on the Portfolio Manager's report.
  3. GST: the firm's GSTIN and place of supply are recorded by the administrator from a document, with a reason, behind a
     Confirm card. With none recorded there is no tax line. With one, the fee carries GST beside it at an assumed,
     unreviewed rate; the debit takes fee and tax; a credit note offsets both; the fee cap says it does not count tax; and
     nothing already issued changes.

Every figure is invented. Runs against a throwaway SQLite database.

    python -m tests.verify_invoice_gst
"""
from __future__ import annotations

import asyncio
import re
import sys
import uuid
import zlib
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api.billing import get_invoice_pdf
from app.api.canvas import download_invoice_pdf, get_fees
from app.aurea_core import billing, billing_run, billing_views, client_view, consents, firm_time, pms
from app.core.db import Base
from app.core.security import UserRole
from app.core.tools import TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.billing import BillingRun, Invoice
from app.models.client_experience import Message
from app.models.consent_registry import ConsentRecord
from app.models.enums import HumanAction
from app.models.governance import Recommendation
from app.models.graph import Account, Household, Mandate
from app.models.identity import User
from app.models.onboarding import FeeSchedule
from app.models.portfolio import Holding, Transaction
from app.models.tenant import Firm
from tests.verify_fee_gates import FAIL, PASS, Book, India, check, fresh, section

ROOT = Path(__file__).resolve().parents[2]
GSTIN = "27ABCDE1234F1Z5"          # invented, in the shape of one
TERMS = {"gstin": GSTIN, "place_of_supply": "Maharashtra", "document": "Registration certificate, folder 2",
         "reason": "Registration certificate received"}


# ── Reading the document the client gets ─────────────────────────────────────

def pdf_text(body: bytes) -> str:
    out: list[str] = []
    for raw in re.findall(rb"stream\r?\n(.*?)\r?\nendstream", body, re.S):
        try:
            data = zlib.decompress(raw)
        except zlib.error:
            continue
        for m in re.findall(rb"\(((?:\\.|[^\\()])*)\)\s*Tj", data, re.S):
            out.append(re.sub(rb"\\([()\\])", rb"\1", m).decode("latin-1"))
    return "\n".join(out)


async def staff_pdf(b, inv) -> str:
    r = await get_invoice_pdf(inv.id, user=b.users[UserRole.OPERATIONS], firm=b.firm, db=b.s)
    return pdf_text(r.body)


async def client_pdf(b, inv) -> str:
    r = await download_invoice_pdf(inv.id, household_id=inv.household_id, user=b.users[UserRole.ADVISER], firm=b.firm, db=b.s)
    return pdf_text(r.body)


@contextmanager
def clock(moment: datetime):
    """The firm's today, held at one moment."""
    real = firm_time.utcnow
    firm_time.utcnow = lambda: moment
    try:
        yield
    finally:
        firm_time.utcnow = real


# ── A firm billing in rupees, with no licence on file ────────────────────────

async def rupee_firm(s):
    b = await Book(s).open(jurisdiction="IN", slug="rupee")
    b.firm.base_currency = "INR"
    b.schedule.currency = "INR"
    admin = User(id=uuid.uuid4(), firm_id=b.firm.id, email="admin@rupee", full_name="Admin", hashed_password="x", role=UserRole.ADMIN)
    s.add(admin)
    b.users[UserRole.ADMIN] = admin
    b.inst = await b.instrument("REAL")
    await s.flush()
    return b


async def rupee_mandate(b, name, *, value=100_000_000, cash=400_000, household=None):
    """A mandate worth `value`, billed 1% a year quarterly: a quarter's fee on ten crore is 2,50,000."""
    m, a, h = await b.mandate(name, b.inst, cash=cash, household=household)
    a.currency = "INR"
    holding = (await b.s.execute(select(Holding).where(Holding.account_id == a.id))).scalar_one()
    holding.market_value = Decimal(value - cash)
    b.consent(household=h)
    await b.s.flush()
    return m, a, h


async def admin_records(b, **terms) -> dict:
    ex = ToolExecutors(b.s, b.users[UserRole.ADMIN].id, UserRole.ADMIN, b.firm.id)
    return await ex.execute("record_gst_registration", {**TERMS, **terms})


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
        check(label, "allowed", "refused")
    except ExecutorError as exc:
        check(label, contains.lower() in str(exc).lower(), True)


# ── 1. E15: the document ─────────────────────────────────────────────────────

async def document() -> None:
    async with fresh() as s:
        b = await rupee_firm(s)
        m, a, h = await rupee_mandate(b, "Asha")
        run, rec = await b.propose()
        draft = await b.bill(run, m)
        check("the proposal writes the money in rupees, in lakhs", "₹2,50,000.00" in rec.title, True)
        text = await staff_pdf(b, draft)
        check("a draft says it is not issued", "not issued" in text.lower(), True)
        check("and shows no day of issue", bool(re.search(r"Issued \d\d \w+ \d{4}", text)), False)
        check("money is written as the currency's people write it", ("Rs 2,50,000.00" in text, "250,000.00" in text), (True, False))

        draft.status = "held"
        await s.flush()
        text = await staff_pdf(b, draft)
        check("a held bill says it is held and not issued", ("held" in text.lower(), "not issued" in text.lower(),
                                                            bool(re.search(r"Issued \d\d \w+ \d{4}", text))), (True, True, False))
        draft.status = "draft"
        await b.decide(rec)
        bill = await b.bill(run, m)
        bill.issued_at = datetime(2026, 10, 5, 6, tzinfo=timezone.utc)
        await s.flush()
        with clock(datetime(2026, 11, 2, 6, tzinfo=timezone.utc)):
            first = await staff_pdf(b, bill)
        with clock(datetime(2027, 3, 9, 6, tzinfo=timezone.utc)):
            again = await client_pdf(b, bill)
        check("an issued invoice carries its day of issue", "Issued 05 October 2026" in first, True)
        check("downloaded again months later, the same day", "Issued 05 October 2026" in again, True)
        check("and not the day it was downloaded", ("November 2026" in first, "March 2027" in again), (False, False))
        check("it does not say it is unissued", "not issued" in again.lower(), False)
        note = await billing_run.credit_invoice(s, bill, reason="Billed in error", by="ops@test")
        text = await staff_pdf(b, note)
        check("a credit note carries its own day and rupees", ("Credit note" in text, "Rs 2,50,000.00" in text,
                                                              bool(re.search(r"Issued \d\d \w+ \d{4}", text))), (True, True, True))
        await s.refresh(bill)
        check("and the credited invoice says it was credited", "credited" in (await staff_pdf(b, bill)).lower(), True)


# ── 2. E14: what a client is told they pay ───────────────────────────────────

async def annual_fee() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        inst = await b.instrument("REAL")
        half = FeeSchedule(id=uuid.uuid4(), firm_id=b.firm.id, code="H", name="Half", fee_type="flat_bps", flat_bps=50, currency="NZD")
        s.add(half)
        await s.flush()
        one, _, home = await b.mandate("First", inst)
        two, _, _ = await b.mandate("Second", inst, household=home)
        two.fee_schedule_id = half.id
        three, _, _ = await b.mandate("Third", inst, household=home)
        three.fee_schedule_id = None
        from app.models.billing import FeeArrangement

        for arr in (await s.execute(select(FeeArrangement).where(FeeArrangement.mandate_id == two.id))).scalars().all():
            arr.fee_schedule_id = half.id
        for arr in (await s.execute(select(FeeArrangement).where(FeeArrangement.mandate_id == three.id))).scalars().all():
            await s.delete(arr)
        await s.flush()
        r = await client_view.fees(s, b.firm, home.id)
        check("each mandate is charged on its own schedule: 10,000 and 5,000", r["annual_fee"], 15_000.0)
        check("the rate is read on the money that has one", r["fee_bps"], 75.0)
        check("the whole household's money is still shown", r["aum"], 3_000_000.0)
        check("a mandate with no rate on file is named, not charged another's",
              [(x["mandate_name"], x["annual_fee"]) for x in r.get("mandates", [])],
              [("First", 10_000.0), ("Second", 5_000.0), ("Third", None)])


async def ended_terms() -> None:
    from app.models.billing import FeeArrangement
    from app.models.tenant import FirmSegment

    async with fresh() as s:
        b = await Book(s).open()
        inst = await b.instrument("REAL")
        s.add(FirmSegment(firm_id=b.firm.id, slug="core", label="Core", fee_tier_bps=200, min_aum_usd=0, is_active=True))
        one, _, home = await b.mandate("Ended", inst)
        home.segment = "core"

        async def end(mandate):
            arr = (await s.execute(select(FeeArrangement).where(FeeArrangement.mandate_id == mandate.id))).scalar_one()
            arr.status, arr.ended_on, mandate.fee_schedule_id = "ended", date(2026, 9, 30), None
            await s.flush()

        await end(one)
        r = await client_view.fees(s, b.firm, home.id)
        check("ended terms are not replaced by a segment estimate", (r["source"], r["annual_fee"], r["fee_bps"]), ("not_on_file", None, None))
        check("and the client reads when they ended", [(x["mandate_name"], x["terms_ended_on"]) for x in r.get("mandates", [])],
              [("Ended", "2026-09-30")])
        await b.mandate("Running", inst, household=home)
        r = await client_view.fees(s, b.firm, home.id)
        check("beside terms that run, only those are charged", (r["source"], r["annual_fee"]), ("confirmed_fee_schedule", 10_000.0))
        check("the ended mandate carries no fee", [(x["mandate_name"], x["annual_fee"], x["terms_ended_on"]) for x in r["mandates"]],
              [("Ended", None, "2026-09-30"), ("Running", 10_000.0, None)])


async def financial_year() -> None:
    async with fresh() as s:
        b = await rupee_firm(s)
        m, a, h = await rupee_mandate(b, "Asha")
        run = BillingRun(firm_id=b.firm.id, as_of=date(2026, 4, 5), status="issued", summary={})
        s.add(run)
        await s.flush()
        for n, (day, amount) in enumerate(((date(2026, 2, 15), 1000), (date(2026, 5, 10), 2000)), 1):
            s.add(Invoice(firm_id=b.firm.id, run_id=run.id, kind="invoice", status="issued", household_id=h.id, mandate_id=m.id,
                          mandate_name=m.name, period_start=day.replace(day=1), period_end=day, amount=amount, currency="INR",
                          invoice_number=f"INV-{n}", issued_at=datetime(day.year, day.month, day.day, 6, tzinfo=timezone.utc)))
        await s.flush()
        with clock(datetime(2026, 11, 30, 6, tzinfo=timezone.utc)):
            r = await client_view.fees(s, b.firm, h.id)
            firm_view = await billing_views.overview(s, b.firm.id)
        check("this year is April to March: February's bill is last year's", r["billed_ytd"], 2000.0)
        check("every year is listed, by financial year", [(y["financial_year"], y["total"]) for y in r.get("years", [])],
              [("2026-27", 2000.0), ("2025-26", 1000.0)])
        check("the firm's billed figure is the financial year's too", firm_view["billed_this_year"], {"INR": 2000.0})
        with clock(datetime(2026, 3, 20, 6, tzinfo=timezone.utc)):
            r = await client_view.fees(s, b.firm, h.id)
        check("in March, the year is the one that began last April", r["billed_ytd"], 1000.0)


async def performance_fee_india() -> None:
    from app.aurea_core import pms_ledger
    from app.models.india_polish import PmsFeeLine
    from seed import india_demo

    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            await india_demo.build(s, quotes=None)
            await s.commit()

        async def scenario(title, fn):
            async with Session() as s:
                firm = (await s.execute(select(Firm).where(Firm.slug == india_demo.SLUG))).scalar_one()
                try:
                    await section(title, lambda: fn(s, firm))
                finally:
                    await s.rollback()

        async def debited(s, firm):
            i = await India(s, firm).open()
            home = i.households["The Iyer Family"]
            karthik = next(m for m in await pms.pms_mandates(s, firm) if m.name.startswith("Karthik"))
            for kind in ("fee_debit", "e_delivery"):
                await consents.record(s, firm.id, by="test", case_id=None, household_id=home.id, kind=kind, status="granted", given_by="The client",
                                      method="signed_form", evidence="Signed form on file", given_on=firm_time.today(firm) - timedelta(days=5))
            for acc in (await s.execute(select(Account).where(Account.mandate_id == karthik.id))).scalars().all():
                acc.cash_balance = Decimal("500000")
            start, end, _ = pms.last_quarter(firm_time.today(firm))
            run = BillingRun(firm_id=firm.id, as_of=end, status="issued", summary={})
            s.add(run)
            await s.flush()
            bill = Invoice(firm_id=firm.id, run_id=run.id, kind="invoice", status="issued", household_id=home.id, household_name=home.name,
                           mandate_id=karthik.id, mandate_name=karthik.name, period_start=start, period_end=end, amount=5000, currency="INR",
                           invoice_number="INV-PMS-1", issued_at=datetime.now(timezone.utc))
            line = PmsFeeLine(firm_id=firm.id, mandate_id=karthik.id, period_start=start, period_end=end, amount=1000, currency="INR",
                              working={"period_basis": pms.WHOLE_PERIOD}, confirmed_by="confirmer@test", created_at=datetime.now(timezone.utc))
            s.add_all([bill, line])
            await s.flush()
            before = await client_view.fees(s, firm, home.id)
            report = await pms.client_report(s, firm, karthik.id)
            check("before the debit, the report counts the bill alone", (report["fees_billed"], report.get("fees_total")), (5000.0, 5000.0))
            await pms_ledger.debit_fee_line(s, firm, UserRole.PORTFOLIO_TEAM, by=i.users[UserRole.PORTFOLIO_TEAM].email, fee_line_id=line.id)
            after = await client_view.fees(s, firm, home.id)
            check("a debited performance fee is in the client's total", round(after["billed_ytd"] - (before["billed_ytd"] or 0), 2), 1000.0)
            check("and listed as its own line", [(p["amount"], p["mandate_name"]) for p in after.get("performance_fees", [])
                                                 if p["period_start"] == start.isoformat()], [(1000.0, karthik.name)])
            year = (after.get("years") or [{}])[0]
            check("the year shows it apart from the bills", year.get("performance"), 1000.0)
            report = await pms.client_report(s, firm, karthik.id)
            check("the Portfolio Manager's report counts it", (report["fees_billed"], report.get("performance_fees_taken"), report.get("fees_total")),
                  (5000.0, 1000.0, 6000.0))
            detail = await billing_views.invoice_detail(s, firm.id, bill.id)
            check("the invoice shows it was taken apart, and its own amount is unchanged",
                  (detail["amount"], [p["amount"] for p in detail.get("performance_fees", [])]), (5000.0, [1000.0]))
            r = await get_invoice_pdf(bill.id, user=i.users[UserRole.OPERATIONS], firm=firm, db=s)
            text = pdf_text(r.body)
            check("and so does its document", ("not part of this invoice" in text.lower(), "Rs 1,000.00" in text), (True, True))
            staff = await ToolExecutors(s, i.users[UserRole.OPERATIONS].id, UserRole.OPERATIONS, firm.id).execute(
                "read_billing", {"household_id": str(home.id)})
            check("staff read every fee taken by year in the conversation",
                  ((staff.get("years") or [{}])[0].get("performance"), [p["amount"] for p in staff.get("performance_fees", [])]), (1000.0, [1000.0]))

        async def capped(s, firm):
            i = await India(s, firm).open()
            home = "The D'Souza Household"
            await i.annual(home, 150_000)
            admin = i.users[UserRole.ADMIN]
            ex = ToolExecutors(s, admin.id, UserRole.ADMIN, firm.id)
            await ex.execute("record_gst_registration", dict(TERMS))
            entry = (await i.entry(home))[0]
            cap = entry["fee_cap"]
            check("the cap is read on the fee, not on fee plus tax", (cap["this_bill"], cap["over"], entry["blocked"]), (150_000.0, False, False))
            check("and says it does not count tax", cap.get("excludes_gst"), True)
            run = await i.run()
            await billing_run.approve_run(s, run, approved_by="ops@test")
            bill = (await i.bills(run, home))[0]
            check("GST is on the bill beside the fee", (float(bill.amount), float(bill.tax_amount)), (150_000.0, 27_000.0))
            overview = await billing_views.overview(s, firm.id)
            row = next(c for c in overview["fee_caps"] if home in c["households"])
            check("the billing view's cap counts the fee alone and says so", (row["billed_this_year"], row.get("excludes_gst")), (150_000.0, True))
            from app.aurea_core import licences

            shown = next(c for c in (await licences.overview(s, firm))["fee_caps"] if c["household"] == home)
            check("so does the licences view", shown.get("excludes_gst"), True)

        await scenario("2. E14: a debited performance fee", debited)
        await scenario("3. GST and SEBI's fee cap", capped)
    finally:
        await db.dispose()


# ── 3. GST ───────────────────────────────────────────────────────────────────

async def no_gstin() -> None:
    async with fresh() as s:
        b = await rupee_firm(s)
        m, a, h = await rupee_mandate(b, "Asha")
        run, rec = await b.propose()
        draft = await b.bill(run, m)
        check("with no GSTIN there is no tax line", (draft.tax_rate, draft.tax_amount, draft.calculation.get("gst")),
              (None, None, {"state": "no_gstin"}))
        await b.decide(rec)
        bill = await b.bill(run, m)
        view = await billing_views.invoice_detail(s, b.firm.id, bill.id)
        check("the card says why: no GSTIN on file", (view["gst"]["state"], view["tax_amount"], view["total"]), ("no_gstin", None, 250_000.0))
        check("the fee alone leaves the cash", await b.cash(a), 150_000.0)
        text = await staff_pdf(b, bill)
        check("the document shows no GST", ("GST" in text, "Rs 2,50,000.00" in text), (False, True))
        overview = await billing_views.overview(s, b.firm.id)
        check("the billing view says none is on file", (overview["gst"]["applies"], overview["gst"]["recorded"]), (True, False))
        mine = await client_view.fees(s, b.firm, h.id)
        check("the client's page is told there is no GST line", (mine["gst"]["applies"], mine["gst"]["recorded"]), (True, False))


async def recording() -> None:
    from app.aurea_core import platform_admin

    async with fresh() as s:
        b = await rupee_firm(s)
        admin = b.users[UserRole.ADMIN]
        ex = ToolExecutors(s, admin.id, UserRole.ADMIN, b.firm.id)
        tool = TOOLS["record_gst_registration"]
        check("recording stops for a Confirm card, the administrator's alone", (tool.change_state, tool.roles_required),
              (ToolChangeState.PAUSE_FOR_CONFIRMATION, {UserRole.ADMIN}))
        card = await ex.preview_change("record_gst_registration", dict(TERMS))
        shown = {r["label"]: r["value"] for r in card["rows"]}
        check("the card names the number, the place, the document and the reason",
              (shown.get("GSTIN"), shown.get("Place of supply"), shown.get("Evidence"), shown.get("Reason")),
              (f"not recorded → {GSTIN}", "not recorded → Maharashtra", TERMS["document"], TERMS["reason"]))
        check("and the rate as assumed and unreviewed", ("18%" in shown.get("GST on a fee", ""), "assumed" in shown.get("GST on a fee", "").lower(),
                                                         "not reviewed" in shown.get("GST on a fee", "").lower()), (True, True, True))
        check("showing it writes nothing", (b.firm.settings or {}).get("gst"), None)
        for role in (UserRole.OPERATIONS, UserRole.COMPLIANCE, UserRole.BRANCH_LEADER, UserRole.ADVISER):
            other = ToolExecutors(s, b.users[role].id, role, b.firm.id)
            await refused(f"{role.value} may not record it", other.preview_change("record_gst_registration", dict(TERMS)), "administrator")
            await refused(f"nor run it past the card ({role.value})", other.execute("record_gst_registration", dict(TERMS)), "administrator")
        for label, change, why in (("a number in the wrong shape", {"gstin": "ABC"}, "15 characters"),
                                   ("no place of supply", {"place_of_supply": ""}, "place of supply"),
                                   ("no document", {"document": ""}, "document"),
                                   ("no reason", {"reason": ""}, "why")):
            await refused(f"{label} is refused", ex.preview_change("record_gst_registration", {**TERMS, **change}), why)
        try:
            platform_admin.prepare_firm(b.firm, settings={"gst": {"gstin": GSTIN}})
            check("the firm's general settings cannot set it", "allowed", "refused")
        except platform_admin.AdminError:
            check("the firm's general settings cannot set it", "refused", "refused")
        result = await admin_records(b)
        reg = b.firm.settings["gst"]
        check("it is recorded with who, when, the document and the reason",
              (reg["gstin"], reg["place_of_supply"], reg["recorded_by"], reg["document"], reg["reason"], reg["recorded_on"]),
              (GSTIN, "Maharashtra", admin.email, TERMS["document"], TERMS["reason"], b.today.isoformat()))
        check("the answer is the billing card's", (isinstance(result["invoices"], list), result["gst"]["gstin"]), (True, GSTIN))
        from app.models.governance import LedgerEntry
        from app.models.identity import AuditEvent

        events = (await s.execute(select(AuditEvent.event_type).where(AuditEvent.firm_id == b.firm.id))).scalars().all()
        entries = (await s.execute(select(LedgerEntry.event_type).where(LedgerEntry.firm_id == b.firm.id))).scalars().all()
        check("on the audit log and the ledger", ("gst_registration.recorded" in events, "gst_registration_recorded" in entries), (True, True))
        await refused("the same again changes nothing", ex.preview_change("record_gst_registration", dict(TERMS)), "nothing changes")
        await admin_records(b, place_of_supply="Karnataka", document="Amended certificate", reason="Office moved")
        reg = b.firm.settings["gst"]
        check("a change keeps what stood before", (reg["place_of_supply"], [h["place_of_supply"] for h in reg["history"]]),
              ("Karnataka", ["Maharashtra"]))
        await ex.execute("record_gst_registration", {"withdraw": "yes", "document": "Cancellation order", "reason": "Registration cancelled"})
        reg = b.firm.settings["gst"]
        check("a cancelled registration is recorded, and kept", (reg["gstin"], [h["gstin"] for h in reg["history"]]), (None, [GSTIN, GSTIN]))
        run, _ = await b.propose() if await rupee_mandate(b, "Asha") else (None, None)
        check("after it, a new bill has no tax line", [i.tax_amount for i in (await s.execute(select(Invoice).where(Invoice.run_id == run.id))).scalars().all()], [None])
        nz = await Book(s).open(slug="kiwi")
        kiwi = User(id=uuid.uuid4(), firm_id=nz.firm.id, email="admin@kiwi", full_name="A", hashed_password="x", role=UserRole.ADMIN)
        s.add(kiwi)
        await s.flush()
        await refused("a firm outside India has no GSTIN to record", ToolExecutors(s, kiwi.id, UserRole.ADMIN, nz.firm.id).preview_change(
            "record_gst_registration", dict(TERMS)), "india")
        check("a client holds no tool that records it", UserRole.CLIENT in tool.roles_required, False)


async def taxed() -> None:
    async with fresh() as s:
        b = await rupee_firm(s)
        old, old_a, old_h = await rupee_mandate(b, "Before")
        run, rec = await b.propose()
        await b.decide(rec)
        earlier = await b.bill(run, old)
        earlier_pdf = await staff_pdf(b, earlier)
        # A second quarter's worth of mandates, drafted before the registration is recorded.
        m, a, h = await rupee_mandate(b, "Asha")
        thin, thin_a, _ = await rupee_mandate(b, "Thin", cash=260_000)
        run, rec = await b.propose()
        check("drafted before it was recorded: no tax yet", (await b.bill(run, m)).tax_amount, None)
        await admin_records(b)
        waiting = (await billing_views.overview(s, b.firm.id))["open_run"]
        row = next(r for r in waiting["invoices"] if r["mandate_name"] == "Asha")
        check("the waiting run reads as approving it now would bill it", (row["amount"], row["tax_amount"], row["total"]),
              (250_000.0, 45_000.0, 295_000.0))
        short = next(r for r in waiting["invoices"] if r["mandate_name"] == "Thin")
        check("cash that covers the fee and not the tax is short", short["at_approval"]["outcome"], "short")
        ex = b.tools()
        card = await ex.preview_change("decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"})
        shown = {r["label"]: r["value"] for r in card["rows"]}
        check("the Confirm card shows the fee, the GST and what leaves the cash",
              (shown.get("Issued"), shown.get("GST"), shown.get("Taken from cash")),
              ("2 bill(s), ₹5,00,000.00", "₹90,000.00 (rate assumed, not reviewed)", "1 bill(s), ₹2,95,000.00"))
        await b.decide(rec)
        bill, other = await b.bill(run, m), await b.bill(run, thin)
        check("the invoice carries the rate and the tax beside the fee", (float(bill.amount), float(bill.tax_rate), float(bill.tax_amount)),
              (250_000.0, 0.18, 45_000.0))
        check("the debit takes the fee and the tax", (await b.cash(a), bill.debit_status), (105_000.0, "posted"))
        txn = (await s.execute(select(Transaction).where(Transaction.account_id == a.id, Transaction.txn_type == "fee"))).scalar_one()
        check("in one entry that says what it is made of", (float(txn.amount), txn.lineage.get("fee"), txn.lineage.get("tax")),
              (295_000.0, 250_000.0, 45_000.0))
        check("with cash for the fee alone, nothing is taken", (await b.cash(thin_a), other.debit_status, other.debit_detail.get("needed")),
              (260_000.0, "insufficient_cash", 295_000.0))
        summary = (await s.get(BillingRun, run.id)).summary
        check("the run's record shows the tax apart", (summary["result"]["issued_by_currency"], summary["result"].get("tax_by_currency")),
              ({"INR": 500_000.0}, {"INR": 90_000.0}))
        words = [x.body for x in (await s.execute(select(Message).where(Message.firm_id == b.firm.id, Message.household_id == h.id))).scalars().all()]
        check("the client is told the total that left the account", any("₹2,95,000.00" in w and "GST ₹45,000.00" in w for w in words), True)
        text = await client_pdf(b, bill)
        check("the document shows the GSTIN, the place of supply, the tax and the total",
              (GSTIN in text, "Maharashtra" in text, "GST at 18%" in text, "Rs 45,000.00" in text, "Rs 2,95,000.00" in text),
              (True, True, True, True, True))
        check("and that the rate is assumed and unreviewed", ("assumed" in text.lower(), "not reviewed" in text.lower()), (True, True))
        view = await billing_views.invoice_detail(s, b.firm.id, bill.id)
        check("the card carries the same", (view["tax_amount"], view["total"], view["gst"]["state"], view["gst"]["gstin"]),
              (45_000.0, 295_000.0, "charged", GSTIN))
        mine = await client_view.fees(s, b.firm, h.id)
        year = mine["years"][0]
        check("the client's year shows fee, GST and what was taken", (year["fees"], year["gst"], year["total"], year["taken"], mine["billed_ytd"]),
              (250_000.0, 45_000.0, 295_000.0, 295_000.0, 295_000.0))
        check("and never who recorded the registration", "admin@rupee" in str(mine), False)

        await s.refresh(earlier)
        check("an invoice issued before it keeps no tax", (earlier.tax_rate, earlier.tax_amount, earlier.calculation.get("gst")),
              (None, None, {"state": "no_gstin"}))
        check("and downloads exactly as it did", await staff_pdf(b, earlier), earlier_pdf)
        await admin_records(b, gstin="29ABCDE1234F1Z3", place_of_supply="Karnataka", document="New certificate", reason="Moved state")
        again = await client_pdf(b, bill)
        check("a later change leaves an issued invoice as it was", (GSTIN in again, "29ABCDE1234F1Z3" in again, "Maharashtra" in again),
              (True, False, True))

        note_view = await b.tools().preview_change("credit_invoice", {"invoice_id": str(bill.id), "reason": "Client query upheld"})
        shown = {r["label"]: r["value"] for r in note_view["rows"]}
        check("the credit card names the fee, the GST and the cash returned",
              (shown.get("Credited"), shown.get("GST credited"), shown.get("Back to cash", "").startswith("₹2,95,000.00")),
              ("₹2,50,000.00", "₹45,000.00", True))
        note = await billing_run.credit_invoice(s, bill, reason="Client query upheld", by="ops@test")
        check("the credit note offsets both", (float(note.amount), float(note.tax_rate), float(note.tax_amount)), (-250_000.0, 0.18, -45_000.0))
        check("and the whole of it is back in cash", await b.cash(a), 400_000.0)
        text = await staff_pdf(b, note)
        check("its document shows both, under the registration it offsets",
              ("Rs 45,000.00" in text, "Rs 2,95,000.00" in text, GSTIN in text), (True, True, True))
        mine = await client_view.fees(s, b.firm, h.id)
        check("and the year nets to nothing", (mine["years"][0]["total"], mine["years"][0]["gst"], mine["years"][0]["taken"]), (0.0, 0.0, 0.0))

        preview = await b.tools().preview_change("run_billing", {})
        check("preparing a run says what GST it would carry", any(r["label"] == "GST" for r in preview["rows"]), True)


# ── 4. Terms that ended (B-510), with GST ────────────────────────────────────

async def terms_firm(s):
    """B-510's book in India: quarterly terms of 1% on 10,00,000, so a quarter's fee is 2,500 and its GST 450."""
    from tests.verify_fee_terms import Book as TermsBook

    b = await TermsBook(s).open(slug="gstterms")
    b.firm.jurisdiction, b.firm.base_currency = "IN", "INR"
    b.one.currency = b.two.currency = "INR"
    await s.flush()
    b.today = firm_time.today(b.firm)
    await ToolExecutors(s, b.users["admin"].id, UserRole.ADMIN, b.firm.id).execute("record_gst_registration", dict(TERMS))

    async def mandate(name, inst, **kwargs):
        m, a, home = await b.mandate(name, inst, **kwargs)
        a.currency = "INR"
        await s.flush()
        return m, a, home

    b.rupee_mandate = mandate
    return b


async def rebill_with_gst() -> None:
    from app.aurea_core import fee_terms, gst
    from app.models.fee_terms import FeeRefund

    async with fresh() as s:
        b = await terms_firm(s)
        m, a, home = await b.rupee_mandate("Advance", await b.instrument("AAA"), method="advance")
        await b.run()
        original = (await b.bills(m))[0]
        check("billed in advance with GST, and both taken", (float(original.amount), float(original.tax_amount or 0), await b.cash(a)),
              (2500.0, 450.0, 7050.0))
        last = max(b.cq, b.today - timedelta(days=10))
        ran = (last - b.cq).days + 1
        fee = float(fee_terms.pro_rata(2500, (b.cq, b.cq + timedelta(days=b.cq_days - 1)), last)["earned"])
        tax = float(gst.tax_on(fee, "0.18"))
        stands = round(fee + tax, 2)
        owed = round(2950 - stands, 2)
        await b.confirm(await b.record("end", m, last_day=last.isoformat()))
        u = (await fee_terms.view(s, b.firm.id, household_id=home.id))["unexpired"][0]
        check("the unexpired advance counts the tax", (u["days_run"], u["charged"], u["earned"], u["unexpired"]), (ran, 2950.0, stands, owed))
        # The registration is cancelled before the rebill: the days that ran keep the bill's own rate and registration.
        await ToolExecutors(s, b.users["admin"].id, UserRole.ADMIN, b.firm.id).execute(
            "record_gst_registration", {"withdraw": "yes", "document": "Cancellation order", "reason": "Registration cancelled"})
        card = await b.tools().preview_change("rebill_ended_fee", {"invoice_id": str(original.id)})
        rows = {r["label"]: r["value"] for r in card["rows"]}
        check("the card: credited, billed again and to be repaid, tax included",
              ("2,950.00" in rows["Credited in full"], f"{stands:,.2f}" in rows["Billed again"], f"{owed:,.2f}" in rows["To be repaid"]),
              (True, True, True))
        done = await b.tools().execute("rebill_ended_fee", {"invoice_id": str(original.id)})
        bills = {(i.kind, i.status): i for i in await b.bills(m)}
        again, note = bills[("invoice", "debited")], bills[("credit_note", "issued")]
        check("the credit note offsets fee and tax", (float(note.amount), float(note.tax_amount or 0)), (-2500.0, -450.0))
        check("the days that ran carry the original rate and its tax",
              (float(again.amount), again.tax_rate and float(again.tax_rate), again.tax_amount and float(again.tax_amount),
               (again.calculation.get("gst") or {}).get("gstin")), (fee, 0.18, tax, GSTIN))
        check("fee and tax stand against what was taken, and no cash moves", (again.debit_detail["accounts"][0]["amount"], await b.cash(a)),
              (stands, 7050.0))
        refund = (await s.execute(select(FeeRefund))).scalar_one()
        check("the refund is what was taken less what stands", (float(refund.charged), float(refund.earned), float(refund.due)),
              (2950.0, stands, owed))
        check("and the card of the terms says so", (done["refunds"][0]["due"], done["refunds"][0]["outstanding"]), (owed, owed))
        run = await s.get(BillingRun, again.run_id)
        check("the rebill's run records the tax apart", run.summary["result"].get("tax_by_currency"), {"INR": tax})
        year = (await client_view.billing(s, b.firm, home.id))["years"][0]
        check("the year: the days that ran are charged; all that was taken is still out",
              (year["fees"], year["gst"], year["total"], year["taken"]), (fee, tax, stands, 2950.0))
        text = pdf_text((await get_invoice_pdf(again.id, user=b.users["ops"], firm=b.firm, db=s)).body)
        check("the rebill's document names the days it charges for",
              (f"Days charged: {b.cq.isoformat()} to {last.isoformat()}" in text, f"Pro rata of {original.invoice_number}" in text), (True, True))
        check("with its GST, its total and what covers it",
              (f"Rs {tax:,.2f}" in text, f"Rs {stands:,.2f}" in text, f"Covered by what was taken on {original.invoice_number}" in text),
              (True, True, True))
        said = (await b.tools().execute("explain_invoice", {"invoice_id": str(again.id)}))["message"]
        check("explaining it names the days and the tax", (f"for {b.cq.isoformat()} to {last.isoformat()}" in said, "GST" in said),
              (True, True))
        base = {"refund_id": str(refund.id), "repaid_on": b.today.isoformat(), "method": "to_account", "account_id": str(a.id),
                "evidence": "Custodian statement showing the credit"}
        await refused("no more than is owed", b.tools().execute("record_fee_repayment", {**base, "amount": round(owed + 0.01, 2)}), "more than")
        await b.tools().execute("record_fee_repayment", {**base, "amount": owed})
        check("repaid with its tax: the cash is down by what ran, fee and tax", await b.cash(a), round(10000 - stands, 2))
        year = (await client_view.billing(s, b.firm, home.id))["years"][0]
        check("and the year's taken is what stayed taken", (year["total"], year["taken"]), (stands, stands))
        await billing_run.credit_invoice(s, again, reason="Waived", by="ops@test")
        year = (await client_view.billing(s, b.firm, home.id))["years"][0]
        check("crediting the rebill returns fee and tax, and the year nets to nothing",
              (await b.cash(a), year["total"], year["gst"], year["taken"]), (10000.0, 0.0, 0.0, 0.0))


async def unpaid_and_last_part() -> None:
    from types import SimpleNamespace

    from app.agents.billing import BillingAgent
    from app.models.fee_terms import FeeRefund

    async with fresh() as s:
        b = await terms_firm(s)
        # A price on the last day of the terms below, so their last part is not held on a stale one.
        inst = await b.instrument("AAA", [(b.pq + timedelta(days=44), 10, True), (b.today - timedelta(days=3), 10, True)])
        m, a, _ = await b.rupee_mandate("Unpaid", inst, method="advance", consent=False)
        await b.run()
        original = (await b.bills(m))[0]
        await b.confirm(await b.record("end", m, last_day=b.cq.isoformat()))
        await b.tools().execute("rebill_ended_fee", {"invoice_id": str(original.id)})
        again = next(i for i in await b.bills(m) if i.kind == "invoice" and i.status == "issued")
        total = (await billing_views.invoice_detail(s, b.firm.id, again.id))["total"]
        check("never taken: nothing to repay, and the new bill asks for fee and tax",
              ((await s.execute(select(FeeRefund))).scalars().all(), again.tax_amount is not None,
               total == round(float(again.amount) + float(again.tax_amount or 0), 2)), ([], True, True))
        last = b.pq + timedelta(days=45)
        part, _, home = await b.rupee_mandate("LastPart", inst)
        await b.confirm(await b.record("end", part, last_day=last.isoformat()))
        run = await b.run()
        bill = next(i for i in await b.bills(part) if i.calculation.get("covered_to") == last.isoformat())
        days = (bill.calculation["covered_from"], bill.calculation["covered_to"])
        check("the last part is billed for its days, with GST", (days, bill.status, bill.tax_amount is not None),
              ((b.pq.isoformat(), last.isoformat()), "debited", True))
        await BillingAgent()._tell_clients(s, run, SimpleNamespace(id=None))
        words = [x.body for x in (await s.execute(select(Message).where(Message.household_id == home.id))).scalars().all()]
        check("the client is told the days it charges for, and the tax",
              any(f"for {days[0]} to {days[1]}" in w and "GST" in w for w in words), True)
        text = pdf_text((await get_invoice_pdf(bill.id, user=b.users["ops"], firm=b.firm, db=s)).body)
        check("and the document prints them", (f"Days charged: {days[0]} to {days[1]}" in text, "Last part of the fee terms" in text),
              (True, True))


async def law_and_wiring() -> None:
    from app.aurea_core import counsel_review, law_figures

    today = date(2026, 11, 30)
    fig = law_figures.get("in_gst_fee_rate", today)
    check("the rate is a law figure with its day", (fig.value, fig.unit, fig.as_of <= today), (0.18, "rate", True))
    check("marked assumed, from a learning document, unreviewed",
          (fig.source.startswith("ASSUMED: "), "L200-5" in fig.source, "not reviewed" in fig.source), (True, True, True))
    check("and in counsel's tracker", "in_gst_fee_rate" in counsel_review.india_keys(), True)
    boot = (ROOT / "backend" / "app" / "db_bootstrap.py").read_text(encoding="utf-8")
    check("a deployed database gets both columns",
          ("ALTER TABLE invoice ADD COLUMN IF NOT EXISTS tax_rate NUMERIC(6,4)" in boot,
           "ALTER TABLE invoice ADD COLUMN IF NOT EXISTS tax_amount NUMERIC(20,2)" in boot), (True, True))
    panes = (ROOT / "frontend" / "lib" / "paneViews.ts").read_text(encoding="utf-8")
    check("the recording opens billing beside the conversation", 'case "record_gst_registration":' in panes, True)
    renderer = (ROOT / "frontend" / "app" / "workspace" / "components" / "artifacts" / "ArtifactRenderer.tsx").read_text(encoding="utf-8")
    check("and draws the billing card", 'case "record_gst_registration":' in renderer, True)
    from seed import ai_governance_backfill

    check("the tool is on the AI inventory", "record_gst_registration" in {r[0] for r in ai_governance_backfill._TOOLS}, True)


async def main() -> int:
    await section("1. E15: the document a client is given", document)
    await section("2. E14: each mandate on its own schedule", annual_fee)
    await section("2. E14: terms that have ended", ended_terms)
    await section("2. E14: this year is the financial year", financial_year)
    await section("2. E14 with SEBI's cap, India demonstration", performance_fee_india)
    await section("3. GST: none on file", no_gstin)
    await section("3. GST: recording the registration", recording)
    await section("3. GST: on a bill, a debit and a credit", taxed)
    await section("3. GST: the figure and the wiring", law_and_wiring)
    await section("4. Ended terms: a pro rata rebill carries GST", rebill_with_gst)
    await section("4. Ended terms: unpaid, and the last part", unpaid_and_last_part)
    print("\n" + "=" * 64)
    print(f"{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  failed: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
