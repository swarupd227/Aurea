"""Prove B-511: the fee file and the yearly recalculation (L200-5 defect E16).

  1. E16: an adviser's AUA-mode fee counted cash while the cap reading leaves it out. It is measured and said, nothing is
     decided: with no recorded definition the bill is as before and marked; recorded as securities only, new bills leave
     cash out, a draft that still counts it is held, and issued bills are reported, not rewritten.
  2. Each draft keeps the holdings, prices and dates it was worked on; assets they do not evidence are "not assessed".
  3. The year is recalculated for every family against agreement, mode, cap and asset evidence: a planted overcharge shows in
     money and basis points, a family over its cap is named, and no invoice, fee term or cash changes.
  4. Family mapping, second-opinion arrangements, mode, duplicate days and householded groups.
  5. A person dispositions each line and records a reimbursement from evidence, never more than is outstanding; interest only
     on the convention the firm recorded.
  6. Every write is a tool behind a Confirm card; roles and firm are checked; a client holds none.

Every figure is invented and worked by hand beside its check. Runs against a throwaway SQLite database.

    python -m tests.verify_fee_review
"""
from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import structlog
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import adviser_fees, billing, billing_run, fee_file, fee_review, fee_terms, firm_time, markets, reconciliation, sebi_family
from app.core.db import Base, utcnow
from app.core.tools import TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.billing import BillingRun, FeeArrangement, Invoice
from app.models.consent_registry import ConsentRecord
from app.models.enums import UserRole
from app.models.fee_review import FeeAuaSnapshot, FeeReimbursement, FeeReview, FeeReviewLine
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, LegalEntity, Mandate, Person, RelationshipEdge
from app.models.identity import User
from app.models.india_gates import AccreditedInvestor
from app.models.india_rem_e import AgreementContent
from app.models.onboarding import FeeSchedule
from app.models.portfolio import Holding, Instrument, Price, Transaction
from app.models.tenant import Firm

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))

PASS, FAIL = [], []
NOW = datetime(2025, 3, 1, tzinfo=timezone.utc)
DOC = "Signed paper, filed in the client folder"
WHY = "Checked against the signed agreement"
WRITES = ("recalculate_fees", "decide_fee_variance", "record_fee_reimbursement", "record_fee_convention", "link_second_opinion_fee")
YEAR = "2025-26"
QUARTERS = (date(2025, 7, 1), date(2025, 10, 1), date(2026, 1, 1), date(2026, 4, 1))    # each bills the quarter before


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except (fee_review.FeeReviewError, fee_file.FeeFileError, ExecutorError, billing_run.BillingError) as exc:
        ok = contains.lower() in str(exc).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(exc)[:110]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def section(title: str, fn) -> None:
    print(f"\n=== {title} ===")
    try:
        await fn()
    except Exception as exc:  # noqa: BLE001 - reported as a failure with what raised
        import traceback

        traceback.print_exc()
        FAIL.append(title)
        print(f"  FAIL  {title}: {type(exc).__name__}: {str(exc)[:400]}")


class Book:
    """An invented Indian adviser. Every unit is priced at 10, so a mandate's securities are ten times its units."""

    def __init__(self, s):
        self.s = s

    async def open(self, slug="review", licences=("investment_adviser",), jurisdiction="IN"):
        s = self.s
        self.firm = Firm(id=uuid.uuid4(), name=slug, slug=slug, base_currency="INR", jurisdiction=jurisdiction,
                         settings={"licences": list(licences)})
        s.add(self.firm)
        await s.flush()
        self.today = firm_time.today(self.firm)
        self.one = FeeSchedule(id=uuid.uuid4(), firm_id=self.firm.id, code="AUA1", name="One per cent of assets", fee_type="flat_bps",
                               flat_bps=100, currency="INR")
        self.flat = FeeSchedule(id=uuid.uuid4(), firm_id=self.firm.id, code="FIX", name="Fixed Rs 1,51,000", fee_type="flat_fee",
                                flat_fee=151000, currency="INR")
        s.add_all([self.one, self.flat])
        self.users = {}
        for key, role in (("ops", UserRole.OPERATIONS), ("ops2", UserRole.OPERATIONS), ("adviser", UserRole.ADVISER),
                          ("leader", UserRole.BRANCH_LEADER), ("compliance", UserRole.COMPLIANCE), ("admin", UserRole.ADMIN),
                          ("client", UserRole.CLIENT)):
            u = User(id=uuid.uuid4(), firm_id=self.firm.id, email=f"{key}@{slug}", full_name=key.title(), hashed_password="x", role=role)
            s.add(u)
            self.users[key] = u
        self.inst = Instrument(id=uuid.uuid4(), firm_id=self.firm.id, symbol="UNIT", name="Unit", asset_class="equity", currency="INR")
        s.add(self.inst)
        await s.flush()
        return self

    async def price(self, day: date, close=10, real=True, instrument=None):
        if (await self.s.execute(select(Price.id).where(Price.instrument_id == (instrument or self.inst).id, Price.as_of == day))).first():
            return
        self.s.add(Price(firm_id=self.firm.id, instrument_id=(instrument or self.inst).id, as_of=day, close=close, currency="INR",
                         source="test" if real else "synthetic", is_real=real))
        await self.s.flush()

    async def household(self, name):
        home = Household(id=uuid.uuid4(), firm_id=self.firm.id, name=name)
        self.s.add(home)
        await self.s.flush()
        self.s.add(ConsentRecord(firm_id=self.firm.id, household_id=home.id, kind="advisory_agreement", status="granted", given_by=name,
                                 given_on=date(2025, 3, 1), method="e_signature", evidence="Signed agreement on file", recorded_by="x"))
        self.s.add(ConsentRecord(firm_id=self.firm.id, household_id=home.id, kind="fee_debit", status="granted", given_by=name,
                                 given_on=date(2025, 3, 1), method="signed_form", evidence="Signed authority on file", recorded_by="x"))
        self.s.add(AgreementContent(firm_id=self.firm.id, household_id=home.id, annexure_a=True, mitc=True, source_document=DOC,
                                    recorded_by="x"))
        await self.s.flush()
        return home

    async def mandate(self, name, *, securities, cash, schedule=None, home=None, entity=False, householding=False, instrument=None):
        s = self.s
        home = home or await self.household(f"{name} household")
        if entity:
            owner = LegalEntity(id=uuid.uuid4(), firm_id=self.firm.id, household_id=home.id, name=f"{name} trust", entity_type="trust")
        else:
            owner = Person(id=uuid.uuid4(), firm_id=self.firm.id, household_id=home.id, full_name=name)
        s.add(owner)
        await s.flush()
        m = Mandate(id=uuid.uuid4(), firm_id=self.firm.id, name=name, mandate_type="advisory", is_active=True,
                    constraints={"service_track": "investment_adviser"},
                    **({"entity_id": owner.id} if entity else {"person_id": owner.id}))
        s.add(m)
        await s.flush()
        a = Account(id=uuid.uuid4(), firm_id=self.firm.id, mandate_id=m.id, name=f"{name} account", currency="INR",
                    cash_balance=Decimal(str(cash)))
        s.add(a)
        await s.flush()
        s.add(Holding(id=uuid.uuid4(), firm_id=self.firm.id, account_id=a.id, instrument_id=(instrument or self.inst).id,
                      quantity=Decimal(str(securities / 10)), market_value=Decimal(str(securities)), cost_basis=Decimal("0")))
        await billing.activate_arrangement(
            s, firm_id=self.firm.id, mandate=m, fee_schedule_id=(schedule or self.one).id, billing_method="arrears",
            billing_frequency="quarterly", householding=householding, effective_from=date(2025, 4, 1), set_by="maker@x", set_at=NOW,
            confirmed_by="checker@x", confirmed_at=utcnow())      # confirmed after the schedules were written
        await s.flush()
        return m, a, home, owner

    async def run(self, as_of: date, *, approve=True, debits=False):
        await self.price(as_of - timedelta(days=1))
        run = await billing_run.propose_run(self.s, self.firm.id, as_of=as_of)
        if run is not None and approve:
            await billing_run.approve_run(self.s, run, approved_by="ops@review", acknowledge=list(billing.PRICE_BLOCKS),
                                          reason="Test run on invented past prices", post_debits=debits)
        return run

    async def bills(self, mandate) -> list[Invoice]:
        return list((await self.s.execute(select(Invoice).where(
            Invoice.mandate_id == mandate.id, Invoice.status != "void", Invoice.kind == "invoice")
            .order_by(Invoice.period_start, Invoice.created_at))).scalars().all())

    async def snapshot(self, inv) -> FeeAuaSnapshot | None:
        return (await self.s.execute(select(FeeAuaSnapshot).where(FeeAuaSnapshot.invoice_id == inv.id))).scalars().first()

    async def recalc(self, who="ops", year=YEAR):
        u = self.users[who]
        await fee_review.run(self.s, self.firm.id, u.role, by=u.email, financial_year=year)
        return await fee_review.view(self.s, self.firm.id, financial_year=year)

    async def convention(self, **terms):
        u = self.users["compliance"]
        return await fee_file.record_convention(self.s, self.firm.id, u.role, by=u.email, document=DOC, reason=WHY, **terms)

    async def decide(self, line, decision, who="leader"):
        u = self.users[who]
        return await fee_review.disposition(self.s, self.firm.id, u.role, by=u.email, line_id=line["line_id"], decision=decision,
                                            reason=WHY, document=DOC)

    async def reimburse(self, line, amount, who="ops2", **terms):
        u = self.users[who]
        terms = {"repaid_on": self.today.isoformat(), "method": "bank_transfer", "evidence": "Bank advice, filed", **terms}
        return await fee_review.record_reimbursement(self.s, self.firm.id, u.role, by=u.email, line_id=line["line_id"], amount=amount, **terms)

    def tools(self, who="ops"):
        u = self.users[who]
        return ToolExecutors(self.s, u.id, u.role, self.firm.id)

    async def counts(self):
        async def n(model):
            return (await self.s.execute(select(func.count()).select_from(model))).scalar_one()

        invoices = [(str(i.id), i.status, float(i.amount)) for i in (await self.s.execute(select(Invoice).order_by(Invoice.id))).scalars().all()]
        cash = sorted((str(a.id), float(a.cash_balance)) for a in (await self.s.execute(select(Account))).scalars().all())
        return invoices, cash, await n(Transaction), await n(FeeArrangement), await n(BillingRun)


@asynccontextmanager
async def fresh():
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            yield s
    finally:
        await db.dispose()


def of(view, kind, name=None):
    return [x for x in view["lines"] if x["kind"] == kind and (name is None or x["mandate_name"] == name or name in x["family"])]


def family(view, name):
    return next(f for f in view["families"] if name in f["name"])


# ── The parts ────────────────────────────────────────────────────────────────

async def the_basis() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        asha, account, home, person = await b.mandate("Asha", securities=4_000_000, cash=400_000)
        trust, _, _, _ = await b.mandate("Family", securities=2_000_000, cash=100_000, entity=True)
        ravi, _, _, rich = await b.mandate("Ravi", securities=1_000_000, cash=200_000)
        s.add(AccreditedInvestor(firm_id=b.firm.id, person_id=rich.id, state="granted", valid_from=date(2025, 1, 1),
                                 valid_to=date(2028, 1, 1), source_document=DOC, recorded_by="x"))
        await s.flush()
        await b.run(QUARTERS[0])
        bill = (await b.bills(asha))[0]
        # 1% a year of 4,400,000, a quarter: 11,000. The cap reading counts 4,000,000.
        check("E16 reproduced: the AUA-mode fee counts cash", (float(bill.amount), bill.calculation["billable_value"]), (11_000.0, 4_400_000.0))
        check("while the cap reading leaves it out", bill.calculation["fee_cap"]["aua"], 4_000_000.0)
        check("and the bill now says which was assumed", [c["code"] for c in bill.checks if c["code"].startswith("aua_")], ["aua_basis_assumed"])
        check("a trust's and an accredited investor's fee carry no such mark",
              [c["code"] for m in (trust, ravi) for c in (await b.bills(m))[0].checks if c["code"].startswith("aua_")], [])

        snap = await b.snapshot(bill)
        p = snap.positions[0]
        check("the draft keeps the holdings, prices and dates", (p["symbol"], p["quantity"], p["price"], p["price_date"], float(snap.securities),
                                                                float(snap.cash), snap.basis_date),
              ("UNIT", 400_000.0, 10.0, (QUARTERS[0] - timedelta(days=1)).isoformat(), 4_000_000.0, 400_000.0, QUARTERS[0]))
        check("and they evidence the assets", fee_file.evidence(snap, bill)["state"], "evidenced")

        # A draft proposed before the definition is recorded is held at approval.
        waiting = await b.run(QUARTERS[1], approve=False)
        await refused("only compliance records the definition",
                      fee_file.record_convention(s, b.firm.id, UserRole.OPERATIONS, by="ops", kind="aua_basis", basis="securities_only",
                                                 document=DOC, reason=WHY), "Compliance")
        await refused("it needs its document", fee_file.record_convention(s, b.firm.id, UserRole.COMPLIANCE, by="c", kind="aua_basis",
                                                                         basis="securities_only", reason=WHY, document=""), "document")
        await refused("and is not assumed", fee_file.record_convention(s, b.firm.id, UserRole.COMPLIANCE, by="c", kind="aua_basis",
                                                                      document=DOC, reason=WHY), "not assumed")
        await b.convention(kind="aua_basis", basis="securities_only")
        await billing_run.approve_run(s, waiting, approved_by="ops@review", acknowledge=list(billing.PRICE_BLOCKS),
                                      reason="Test run on invented past prices", post_debits=False)
        late = (await b.bills(asha))[1]
        check("a draft still counting cash is held", (late.status, "aua_basis_differs" in [c["code"] for c in late.checks]), ("held", True))
        check("the trust's draft in the same run is issued", (await b.bills(trust))[1].status, "issued")
        await b.run(QUARTERS[1])
        again = (await b.bills(asha))[-1]
        check("drafted again it counts securities only", (again.status, float(again.amount), again.calculation["billable_value"],
                                                          again.calculation["aua_basis"]), ("issued", 10_000.0, 4_000_000.0, "securities_only"))
        check("the accredited investor's fee is the agreement's", float((await b.bills(ravi))[-1].amount), 3_000.0)
        check("the issued bill is not rewritten", float((await b.bills(asha))[0].amount), 11_000.0)

        view = await b.recalc()
        old = of(view, "overcharge", "Asha")
        check("the recalculation reports the cash counted on the issued bill: 1,000",
              (len(old), old[0]["variance"], "cash" in old[0]["detail"]), (1, 1_000.0, True))
        # 1,000 on 4,000,000 for a quarter of a year: 10 basis points a year.
        check("in basis points", old[0]["bps"], 10.0)
        check("and no definition line once it is recorded", of(view, "aua_definition"), [])

        card = await b.tools("adviser").preview_change("change_fee_terms", {
            "mandate_id": str(asha.id), "effective_on": b.today.isoformat(), "document": DOC, "reason": WHY, "billing_frequency": "monthly"})
        rows = {r["label"]: r["value"] for r in card["rows"]}
        check("a change of terms is shown on the same basis", "40,000.00" in rows["A year on today's value"], True)

    async with fresh() as s:
        b = await Book(s).open(slug="both")
        asha, *_ = await b.mandate("Asha", securities=4_000_000, cash=400_000)
        await b.convention(kind="aua_basis", basis="cash_and_securities")
        await b.run(QUARTERS[0])
        bill = (await b.bills(asha))[0]
        view = await b.recalc()
        check("recorded as cash and securities, the fee counts both and says so",
              (float(bill.amount), "aua_basis_recorded" in [c["code"] for c in bill.checks], of(view, "aua_definition"), of(view, "overcharge")),
              (11_000.0, True, [], []))


async def the_year() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        asha, account, home, _ = await b.mandate("Asha", securities=4_000_000, cash=400_000)
        beta, beta_account, beta_home, _ = await b.mandate("Bharat", securities=1_000_000, cash=500_000, schedule=b.flat)
        trust, *_ = await b.mandate("Family", securities=2_000_000, cash=100_000, entity=True)
        idle = await b.household("Idle household")
        p = Person(id=uuid.uuid4(), firm_id=b.firm.id, household_id=idle.id, full_name="Idle")
        s.add(p)
        await s.flush()
        s.add(Mandate(id=uuid.uuid4(), firm_id=b.firm.id, person_id=p.id, name="Idle", mandate_type="advisory", is_active=True,
                      constraints={"service_track": "investment_adviser"}))
        await s.flush()
        for day in QUARTERS:
            await b.run(day, debits=day == QUARTERS[3])
        bills = await b.bills(asha)
        check("four quarters billed", [float(i.amount) for i in bills], [11_000.0] * 4)

        before = await b.counts()
        view = await b.recalc()
        check("the recalculation writes no invoice, fee term, run or cash", await b.counts(), before)
        summary = view["review"]["summary"]
        check("the full population is read, a family with nothing billed included",
              (summary["families"], family(view, "Idle")["status"]), (4, "nothing_billed"))
        check("every bill is worked again", (summary["bills"], summary["recalculated"], summary["not_assessed"]), (12, 12, 0))
        check("nothing is overcharged", (summary["overcharge"], summary["undercharge"], of(view, "overcharge")), (0.0, 0.0, []))
        cash_lines = of(view, "aua_definition", "Asha")
        # 400,000 of cash at 1% for a quarter: 1,000 a bill. 1,000 / 4,400,000 / 0.25 = 9.09 bps.
        check("with no definition recorded, what the cash adds is its own line", ([x["variance"] for x in cash_lines], cash_lines[0]["bps"]),
              ([1_000.0] * 4, 9.09))
        asha_family = family(view, "Asha")
        check("the AUA family's cap rests on its evidenced securities", (asha_family["cap"]["state"], asha_family["cap"]["aua"],
                                                                        asha_family["cap"]["charged"]), ("within", 4_000_000.0, 44_000.0))
        check("2.5% of 4,000,000 in AUA mode", asha_family["cap"]["cap"], 100_000.0)
        check("the trust is outside the cap", family(view, "Family")["cap"]["state"], "outside")
        check("the fixed-fee family is at its cap, not over", (family(view, "Bharat")["cap"]["state"], family(view, "Bharat")["cap"]["charged"]),
              ("within", 151_000.0))

        # Planted: one AUA bill 2,200 too high, one fixed bill 7,250 too high.
        bills[1].amount = Decimal("13200")
        fixed = await b.bills(beta)
        fixed[3].amount = Decimal("45000")
        await s.flush()
        before = await b.counts()
        view = await b.recalc()
        check("and still writes none", await b.counts(), before)
        over = of(view, "overcharge", "Asha")
        # 2,200 on 4,400,000 for a quarter of a year: 20 basis points a year.
        check("a planted overcharge shows in money and basis points", [(x["charged"], x["expected"], x["variance"], x["bps"]) for x in over],
              [(13_200.0, 11_000.0, 2_200.0, 20.0)])
        # Over the family's four quarters: 2,200 / (4,400,000 x 1 year) = 5 bps.
        check("the family's year in basis points", family(view, "Asha")["bps"], 5.0)
        flat_over = of(view, "overcharge", "Bharat")
        check("the fixed bill is read against the agreement", [(x["expected"], x["variance"]) for x in flat_over], [(37_750.0, 7_250.0)])
        cap = of(view, "cap_excess", "Bharat")
        check("and the family is over its cap by 7,250", [(x["charged"], x["expected"], x["variance"]) for x in cap],
              [(158_250.0, 151_000.0, 7_250.0)])
        s_ = view["review"]["summary"]
        check("the year's totals", (s_["overcharge"], s_["cap_exceptions"], s_["cap_excess"], s_["with_variance"]), (9_450.0, 1, 7_250.0, 2))
        check("both reviews stay on file", len(view["history"]), 2)

        # ── Disposition and reimbursement ──
        line = over[0]
        await refused("an adviser dispositions nothing", fee_review.disposition(
            s, b.firm.id, UserRole.ADVISER, by="a", line_id=line["line_id"], decision="reimburse", reason=WHY, document=DOC), "Operations")
        await refused("money before a disposition is refused", b.reimburse(line, 100), "reimburse first")
        await refused("the person who issued the bill does not explain it away", fee_review.disposition(
            s, b.firm.id, UserRole.OPERATIONS, by="ops@review", line_id=line["line_id"], decision="explained", reason=WHY, document=DOC),
            "second person")
        await refused("a disposition needs its document", fee_review.disposition(
            s, b.firm.id, UserRole.BRANCH_LEADER, by="l", line_id=line["line_id"], decision="reimburse", reason=WHY, document=""), "document")
        await refused("an overcharge is not 'not recovered'", b.decide(line, "not_recovered"), "reimburse or explained")
        await b.decide(line, "reimburse")
        await refused("more than outstanding is refused", b.reimburse(line, 2_200.01), "more than")
        await refused("interest with no convention is refused", b.reimburse(line, 2_200, interest_paid=10), "No interest convention")
        await refused("compliance records no money", b.reimburse(line, 100, who="compliance"), "operations")
        await refused("no evidence, no record", b.reimburse(line, 100, evidence=""), "shows it was reimbursed")
        cash_before = float(account.cash_balance)
        before = await b.counts()
        p = await b.reimburse(line, 1_200, method="to_account", account_id=str(account.id))
        check("part is recorded, with no interest worked and said so",
              (float(p["left"]), p["interest_due"], "none worked out" in p["interest_terms"]["said"]), (1_000.0, None, True))
        await s.refresh(account)
        check("only the account named gains the cash", float(account.cash_balance) - cash_before, 1_200.0)
        after = await b.counts()
        check("no invoice or fee term changes", (after[0], after[3], after[4]), (before[0], before[3], before[4]))
        txn = (await s.execute(select(Transaction).where(Transaction.txn_type == "fee_credit"))).scalars().all()
        check("as its own entry", [float(t.amount) for t in txn], [1_200.0])
        view = await fee_review.view(s, b.firm.id, financial_year=YEAR)
        mine = next(x for x in view["lines"] if x["line_id"] == line["line_id"])
        check("the line shows what is outstanding", (mine["state"], mine["reimbursed"], mine["outstanding"]), ("to_reimburse", 1_200.0, 1_000.0))
        await refused("money paid keeps the line to be reimbursed", b.decide(line, "explained"), "already recorded")
        await refused("a reimbursed bill is not then credited in full", billing_run.credit_invoice(s, bills[1], reason=WHY, by="l"), "twice")
        await refused("nor offered on a card", b.tools("leader").preview_change("credit_invoice", {"invoice_id": str(bills[1].id), "reason": WHY}),
                      "twice")

        # A convention recorded: 9% a year, actual/365, from the day the fee was taken.
        await refused("a rate is not assumed", fee_file.record_convention(s, b.firm.id, UserRole.COMPLIANCE, by="c", kind="interest",
                                                                          day_count=365, runs_from="taken", document=DOC, reason=WHY), "No rate")
        await b.convention(kind="interest", rate_percent=9, day_count=365, runs_from="taken")
        p = await b.reimburse(line, 500)
        check("a bill never taken from cash has no day to run from: not assessed", (p["interest_due"], p["interest_terms"]["state"]),
              (None, "not_assessed"))
        flat_line = flat_over[0]
        await b.decide(flat_line, "reimburse")
        taken = fixed[3]
        check("the last quarter was taken from cash", taken.debit_status, "posted")
        taken.debited_at = utcnow() - timedelta(days=100)
        await s.flush()
        p = await b.reimburse(flat_line, 7_250, interest_paid=178.77)
        # 7,250 x 9% x 100 / 365 = 178.77
        check("interest on the recorded convention", (float(p["interest_due"]), p["interest_terms"]["days"], float(p["interest_paid"])),
              (178.77, 100, 178.77))
        view = await fee_review.view(s, b.firm.id, financial_year=YEAR)
        capped = of(view, "cap_excess", "Bharat")[0]
        check("the same money is not owed twice: the cap line has nothing outstanding", (capped["reimbursed"], capped["outstanding"]),
              (7_250.0, 0.0))
        await b.decide(capped, "reimburse")
        await refused("so nothing more is recorded on it", b.reimburse(capped, 1), "Nothing is outstanding")

        old = line
        view = await b.recalc()
        carried = of(view, "overcharge", "Asha")[0]
        check("a later run carries the decision and what was paid", (carried["state"], carried["reimbursed"], carried["outstanding"]),
              ("to_reimburse", 1_700.0, 500.0))
        check("the settled line reads reimbursed", of(view, "overcharge", "Bharat")[0]["state"], "reimbursed")
        await refused("an older run's line is not decided", b.decide(old, "reimburse"), "later recalculation")

        # ── The file of one bill ──
        file = await fee_review.bill_file(s, b.firm.id, bills[1].id)
        check("a bill's file holds the agreement, the assets and what was found",
              (file["agreement"]["schedule"], file["agreement"]["confirmed_by"], file["assets"]["state"], len(file["assets"]["positions"]),
               sorted(f["kind"] for f in file["findings"]), len(file["reimbursements"])),
              ("One per cent of assets", "checker@x", "evidenced", 1, ["aua_definition", "overcharge"], 2))
        listed = await fee_review.household_file(s, b.firm.id, home.id, YEAR)
        check("and the household's bills are listed for sampling", (len(listed["bills"]), {x["assets_state"] for x in listed["bills"]}),
              (4, {"evidenced"}))


async def unevidenced() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        asha, *_ = await b.mandate("Asha", securities=4_000_000, cash=0)
        beta, *_ = await b.mandate("Bharat", securities=1_000_000, cash=0, schedule=b.flat)
        fake = Instrument(id=uuid.uuid4(), firm_id=b.firm.id, symbol="FAKE", name="Fake", asset_class="equity", currency="INR")
        s.add(fake)
        await s.flush()
        syn, *_ = await b.mandate("Chitra", securities=2_000_000, cash=0, instrument=fake)
        odd, *_ = await b.mandate("Dev", securities=3_000_000, cash=0)
        holding = (await s.execute(select(Holding).join(Account, Account.id == Holding.account_id)
                                   .where(Account.mandate_id == odd.id))).scalars().first()
        holding.market_value = Decimal("3500000")
        await b.price(QUARTERS[0] - timedelta(days=2), real=False, instrument=fake)
        await b.run(QUARTERS[0])
        old = (await b.bills(asha))[0]
        await s.execute(delete(FeeAuaSnapshot).where(FeeAuaSnapshot.invoice_id == old.id))    # a bill raised before snapshots
        await s.execute(delete(FeeAuaSnapshot).where(FeeAuaSnapshot.invoice_id == (await b.bills(beta))[0].id))
        view = await b.recalc()
        by = {x["mandate_name"]: x for x in view["lines"] if x["kind"] == "aua_not_assessed"}
        check("an unevidenced snapshot reads not assessed", sorted(by), ["Asha", "Chitra", "Dev"])
        check("with no figure worked", (by["Asha"]["expected"], by["Asha"]["variance"], by["Asha"]["charged"]), (None, None, 10_000.0))
        check("a bill with no snapshot says so", "No snapshot" in by["Asha"]["detail"], True)
        check("a synthetic price is not evidence", "synthetic price" in by["Chitra"]["detail"], True)
        check("nor a value that does not follow from its price", "does not follow" in by["Dev"]["detail"], True)
        check("their caps are not assessed", sorted(x["family"] for x in of(view, "cap_not_assessed")),
              ["Asha household", "Chitra household", "Dev household"])
        check("an unshared fixed fee needs no assets", (family(view, "Bharat")["recalculated"], family(view, "Bharat")["cap"]["state"]),
              (1, "within"))
        s_ = view["review"]["summary"]
        check("the summary counts them apart", (s_["bills"], s_["recalculated"], s_["not_assessed"], s_["overcharge"]), (4, 1, 3, 0.0))
        check("and the families read not assessed", family(view, "Asha")["status"], "not_assessed")

        # Valued on a past day with a price dated after it: no evidence of that day.
        row = await b.snapshot((await b.bills(syn))[0])
        positions = [{**row.positions[0], "price_basis": "market", "price_date": (row.basis_date + timedelta(days=3)).isoformat()}]
        row.positions = positions
        check("a price dated after the day valued is not evidence",
              "after the day" in " ".join(fee_file.evidence(row, (await b.bills(syn))[0])["why"]), True)


async def the_checks() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        a1, _, shared, p1 = await b.mandate("Meera", securities=2_000_000, cash=0, householding=True)
        a2, *_ = await b.mandate("Mohan", securities=6_000_000, cash=0, home=shared, householding=True)
        solo, _, apart, p3 = await b.mandate("Nikhil", securities=1_000_000, cash=0)
        s.add(RelationshipEdge(firm_id=b.firm.id, kind="spouse", from_type="person", from_id=p1.id, to_type="person", to_id=p3.id,
                               attributes={}))
        await s.flush()
        await b.run(QUARTERS[0])
        await b.run(QUARTERS[1])
        view = await b.recalc()
        check("a householded group is worked again and agrees",
              (view["review"]["summary"]["recalculated"], of(view, "overcharge"), of(view, "undercharge")), (6, [], []))
        mapping = of(view, "family_mapping")
        check("a recorded relationship billed apart is named", (len(mapping), "Meera" in mapping[0]["detail"], "Nikhil" in mapping[0]["detail"]),
              (1, True, True))

        await s.execute(delete(FeeAuaSnapshot).where(FeeAuaSnapshot.invoice_id == (await b.bills(a2))[0].id))
        view = await b.recalc()
        check("a group with one member unevidenced is not assessed",
              sorted(x["mandate_name"] for x in of(view, "aua_not_assessed")), ["Meera", "Mohan"])

        # A second bill for days already billed.
        first = (await b.bills(solo))[1]
        copy = Invoice(firm_id=b.firm.id, run_id=first.run_id, kind="invoice", status="issued", invoice_number="INV-DUP-0001",
                       arrangement_id=first.arrangement_id, mandate_id=first.mandate_id, household_id=first.household_id,
                       mandate_name=first.mandate_name, household_name=first.household_name, period_start=first.period_start,
                       period_end=first.period_end, amount=first.amount, currency="INR", calculation=dict(first.calculation),
                       checks=[], issued_at=utcnow(), issued_by="ops@review")
        s.add(copy)
        await s.flush()
        await fee_file.copy_snapshot(s, first, copy)
        view = await b.recalc()
        dup = of(view, "overcharge", "Nikhil")
        check("days billed twice show as an overcharge of the whole second bill",
              [(x["invoice_number"], x["expected"], x["variance"], "already on an earlier bill" in x["detail"]) for x in dup],
              [("INV-DUP-0001", 0.0, 2_500.0, True)])

        await adviser_fees.record(s, b.firm, UserRole.ADVISER, by="a", household_id=apart.id, kind="mode", mode="fixed",
                                  effective_on="2025-04-01", document=DOC)
        fee = await adviser_fees.record(s, b.firm, UserRole.ADVISER, by="a", household_id=apart.id, kind="second_opinion",
                                        effective_on="2025-11-01", assets=500_000, rate=0.02, fee=9_000, document=DOC)
        view = await b.recalc()
        check("a mode other than the one elected is named", len(of(view, "mode_differs", "Nikhil")), 3)
        second = of(view, "second_opinion", "Nikhil")
        check("a second-opinion fee with no distribution arrangement is named",
              ([x["charged"] for x in second], "No distribution arrangement" in second[0]["detail"]), ([9_000.0], True))
        check("and counts toward the family's cap", family(view, "Nikhil")["cap"]["second_opinion_fee"], 9_000.0)
        record_id = view["second_opinions"][0]["fee_record_id"]
        args = {"fee_record_id": record_id, "distributor": "A Distributor", "since": "2024-01-15", "assets": 400_000, "document": DOC}
        await refused("an arrangement that began after the fee is refused", fee_review.record_arrangement(
            s, b.firm.id, UserRole.COMPLIANCE, by="c", **{**args, "since": "2026-01-01"}), "already existed")
        await fee_review.record_arrangement(s, b.firm.id, UserRole.COMPLIANCE, by="c", **args)
        view = await b.recalc()
        check("assets under it smaller than the fee's are named", "more than" in of(view, "second_opinion")[0]["detail"], True)
        await fee_review.record_arrangement(s, b.firm.id, UserRole.COMPLIANCE, by="c", **{**args, "assets": 500_000})
        view = await b.recalc()
        check("linked, the finding goes", (of(view, "second_opinion"), view["second_opinions"][0]["arrangement"]["distributor"]),
              ([], "A Distributor"))

        await sebi_family.record(s, b.firm, by="a", person_id=p3.id, of_person_id=p1.id, relation="spouse", document=DOC)
        view = await b.recalc()
        joined = family(view, "Meera")
        check("recorded as one family, they are read as one and nothing is flagged",
              ("Nikhil household" in joined["name"], joined["basis"], of(view, "family_mapping")), (True, "recorded", []))


async def pro_rata() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        asha, *_ = await b.mandate("Asha", securities=4_000_000, cash=0)
        await b.run(QUARTERS[0], debits=False)
        bill = (await b.bills(asha))[0]
        change = await fee_terms.record(s, b.firm.id, UserRole.ADVISER, kind="end", by="a", mandate_id=asha.id, last_day="2025-05-15",
                                        document=DOC, reason=WHY)
        await fee_terms.decide(s, b.firm.id, UserRole.BRANCH_LEADER, by="l", change_id=change.id, decision="confirm")
        view = await b.recalc()
        unexpired = of(view, "overcharge", "Asha")
        # 45 of 91 days ran: 10,000 x 45 / 91 = 4,945.05, so 5,054.95 is over.
        check("a bill running past ended terms shows the days outside them",
              [(x["expected"], x["variance"], "outside the dates" in x["detail"]) for x in unexpired], [(4_945.05, 5_054.95, True)])
        stale = unexpired[0]
        await b.decide(stale, "reimburse")
        done = await fee_terms.rebill(s, b.firm.id, UserRole.OPERATIONS, by="o", invoice_id=bill.id)
        check("the earlier run's line reads credited since", (await fee_review.view(s, b.firm.id))["credited_since"] >= 1, True)
        await refused("and no money is recorded on a credited bill", b.reimburse(stale, 100), "credited since")
        again = done["rebill"]
        kept = await b.snapshot(again)
        check("the pro rata bill carries the assets of the one it replaces", (kept.copied_from, float(kept.securities)),
              (bill.invoice_number, 4_000_000.0))
        view = await b.recalc()
        check("and agrees", (view["review"]["summary"]["recalculated"], of(view, "overcharge"), of(view, "undercharge")), (1, [], []))


async def tools_and_roles() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        asha, account, home, _ = await b.mandate("Asha", securities=4_000_000, cash=400_000)
        await b.run(QUARTERS[0])
        ops, adviser, compliance, client = b.tools("ops"), b.tools("adviser"), b.tools("compliance"), b.tools("client")
        check("every write pauses for confirmation", {TOOLS[k].change_state for k in WRITES}, {ToolChangeState.PAUSE_FOR_CONFIRMATION})
        check("no client holds any of the tools", [k for k in (*WRITES, "read_fee_review", "read_fee_file")
                                                   if UserRole.CLIENT in TOOLS[k].roles_required], [])
        check("a convention is compliance's", TOOLS["record_fee_convention"].roles_required, {UserRole.COMPLIANCE})

        async def card(who, tool, inputs):
            return {r["label"]: r["value"] for r in (await who.preview_change(tool, inputs))["rows"]}

        before = await b.counts()
        shown = await card(ops, "recalculate_fees", {"financial_year": YEAR})
        check("the recalculation's card names the year and what it writes",
              (shown["Financial year"].startswith(YEAR), shown["Bills worked again"], "No invoice" in shown["Writes"]), (True, "1 of 1", True))
        check("showing it writes nothing", ((await s.execute(select(func.count()).select_from(FeeReview))).scalar_one(), await b.counts()),
              (0, before))
        none = await adviser.read_fee_review({})
        check("none on file does not mean the fees agree", ("No recalculation" in none["message"], none["review"]), (True, None))
        await refused("an adviser does not run it", adviser.preview_change("recalculate_fees", {}), "Operations")
        await refused("a year that has not started", ops.preview_change("recalculate_fees", {"financial_year": "2040-41"}), "not started")
        await refused("a year it cannot read", ops.preview_change("recalculate_fees", {"financial_year": "2025"}), "2026-27")
        done = await ops.recalculate_fees({"financial_year": YEAR})
        line = next(x for x in done["lines"] if x["kind"] == "aua_definition")
        args = {"line_id": line["line_id"], "decision": "reimburse", "reason": WHY, "document": DOC}
        shown = await card(compliance, "decide_fee_variance", args)
        check("the disposition's card names the finding and the money", (shown["Bill"], shown["Variance"].endswith("1,000.00"),
                                                                       shown["Basis points"], shown["Decision"]),
              (line["invoice_number"], True, "9.09", "Reimburse"))
        await compliance.decide_fee_variance(args)
        money = {"line_id": line["line_id"], "amount": 1000, "repaid_on": b.today.isoformat(), "method": "cheque", "evidence": "Cheque copy"}
        shown = await card(ops, "record_fee_reimbursement", money)
        check("the reimbursement's card says no interest is worked and no invoice changes",
              ("none worked out" in shown["Interest on the firm's convention"], shown["Invoices"], shown["Left after"].endswith("0.00")),
              (True, "Unchanged", True))
        check("showing it writes nothing", (await s.execute(select(func.count()).select_from(FeeReimbursement))).scalar_one(), 0)
        got = await ops.record_fee_reimbursement(money)
        check("recorded through the tool", (len(got["reimbursements"]), "none worked out" in got["message"]), (1, True))
        convention = {"kind": "interest", "rate_percent": 8, "day_count": 365, "runs_from": "billed", "document": DOC, "reason": WHY}
        shown = await card(compliance, "record_fee_convention", convention)
        check("the convention's card names the rate and what it applies to",
              (shown["Rate"], shown["Day count"], "from now" in shown["Effect"]), ("8% a year, simple", "actual/365", True))
        await refused("operations records no convention", ops.preview_change("record_fee_convention", convention), "Compliance")
        got = await compliance.record_fee_convention(convention)
        check("and it reads back", got["conventions"]["interest"]["rate_percent"], 8.0)
        fee = await adviser_fees.record(s, b.firm, UserRole.ADVISER, by="a", household_id=home.id, kind="second_opinion",
                                        effective_on="2025-11-01", assets=500_000, rate=0.02, fee=9_000, document=DOC)
        record_id = fee["second_opinion"] and (await fee_review.second_opinions(s, b.firm.id))[0]["fee_record_id"]
        link = {"fee_record_id": record_id, "distributor": "A Distributor", "since": "2024-01-15", "assets": 500000, "document": DOC}
        shown = await card(adviser, "link_second_opinion_fee", link)
        check("the arrangement's card names the fee and the distributor", (shown["Distributor"], "9,000.00" in shown["Second-opinion fee"]),
              ("A Distributor", True))
        await adviser.link_second_opinion_fee(link)
        file = await adviser.read_fee_file({"invoice_id": str((await b.bills(asha))[0].id)})
        check("the adviser reads a bill's file", ("evidenced" in file["message"], file["scope"]), (True, "bill"))
        await refused("a client reads none of it", client.read_fee_review({}), "staff")
        await refused("nor a bill's file", client.read_fee_file({"invoice_id": file["invoice_id"]}), "staff")
        await refused("a file needs a bill or a client", adviser.read_fee_file({}), "invoice_id")

        other = await Book(s).open(slug="other")
        await refused("another firm's line is refused", other.tools("ops").preview_change("decide_fee_variance", args), "not this firm")
        await refused("another firm's bill is refused", other.tools("ops").read_fee_file({"invoice_id": file["invoice_id"]}), "not this firm")
        await refused("another firm's household is refused", other.tools("ops").read_fee_review({"household_id": str(home.id)}), "not in this firm")
        check("another firm sees no review", (await other.tools("ops").read_fee_review({}))["review"], None)
        abroad = await Book(s).open(slug="abroad", jurisdiction="NZ", licences=())
        check("a firm outside India is told it is not built for it", (await abroad.tools("ops").read_fee_review({}))["applies"], False)
        await refused("and runs none", abroad.tools("ops").preview_change("recalculate_fees", {}), "Indian")
        ledger_rows = (await s.execute(select(func.count()).select_from(LedgerEntry))).scalar_one()
        check("the writes are on the ledger", ledger_rows >= 4, True)

        # The new interest entry is a known cash movement.
        check("interest paid into an account is a known cash movement",
              reconciliation.cash_effect(Transaction(txn_type="fee_interest", amount=Decimal("5"), lineage={})), Decimal("5"))

        from app.api import billing as api

        got = await api.get_fee_review(financial_year=YEAR, household_id=None, user=b.users["ops"], firm=b.firm, db=s)
        check("the page reads the same view", (got["review"]["year"], len(got["lines"]) >= 1), (YEAR, True))


async def main() -> int:
    await section("1. What the fee counts", the_basis)
    await section("2. The year, a planted overcharge, disposition and reimbursement", the_year)
    await section("3. Assets not evidenced", unevidenced)
    await section("4. Families, groups, duplicates, mode and second opinion", the_checks)
    await section("5. Ended terms billed again", pro_rata)
    await section("6. Tools, cards, roles and firm", tools_and_roles)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for label in FAIL:
        print(f"  failed: {label}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
