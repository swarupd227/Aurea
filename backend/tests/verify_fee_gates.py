"""Prove B-501: a fee is taken only when every gate still holds (L200-5 defects E4, E11, E12 and the billing part of E13).

  1. E4: no fee leaves a client's cash without a fee-debit authority standing on the consent registry for that client. The
     bill is issued and unpaid, with the reason, and the client is told truthfully.
  2. E13: a bill on a synthetic or unpriced valuation is held, as a stale one is. A person may accept it with a reason.
  3. E12: every gate is worked again at approval: the cap, the agreement, the advance term, the Portfolio Manager's
     agreement and the price. The approver sees why a bill is held before confirming.
  4. E11: the cap's reading does not count a billed period twice.
  5. A confirmed performance fee line answers to the same consent, and to the agreement as it now stands.
  6. What was already taken without a gate is listed, and nothing is rewritten.
  7. The demonstration firms' consents: added by a labelled backfill only where nothing is on file.

Every figure is invented. Runs against a throwaway SQLite database.

    python -m tests.verify_fee_gates
"""
from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents.billing import BillingAgent
from app.atlas import runtime
from app.atlas.base import AgentContext, Subject
from app.aurea_core import adviser_fees, billing, billing_run, billing_views, consents, firm_time, pms
from app.core.db import Base, utcnow
from app.core.tools import TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.billing import BillingRun, FeeArrangement, Invoice
from app.models.client_experience import Message
from app.models.consent_registry import ConsentRecord
from app.models.enums import AutonomyTier, HumanAction, RecommendationStatus, UserRole
from app.models.governance import AgentRun, Recommendation
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.onboarding import FeeSchedule, OnboardingCase
from app.models.portfolio import Holding, Instrument, Price, Transaction
from app.models.tenant import Firm

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))

PASS, FAIL = [], []
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def section(title: str, fn) -> None:
    """One part's checks. A part that raises is one failure, and the rest still run."""
    print(f"\n=== {title} ===")
    try:
        await fn()
    except Exception as exc:  # noqa: BLE001 - reported as a failure with what raised
        FAIL.append(title)
        print(f"  FAIL  {title}: {type(exc).__name__}: {str(exc)[:400]}")


def codes(inv, severity: str = "block") -> list[str]:
    return sorted(c["code"] for c in (inv.checks or []) if c["severity"] == severity)


# ── A firm outside India, built by hand ─────────────────────────────────────────

class Book:
    """A small firm: each mandate holds 1,000,000, billed 1% a year quarterly in arrears, 2,500 a bill."""

    def __init__(self, s):
        self.s = s

    async def open(self, *, jurisdiction="NZ", demonstration=False, slug="test"):
        s = self.s
        self.firm = Firm(id=uuid.uuid4(), name=slug, slug=slug, base_currency="NZD", jurisdiction=jurisdiction,
                         settings={"demonstration": True} if demonstration else {})
        s.add(self.firm)
        await s.flush()
        self.today = firm_time.today(self.firm)
        self.schedule = FeeSchedule(id=uuid.uuid4(), firm_id=self.firm.id, code="F", name="One per cent", fee_type="flat_bps",
                                    flat_bps=100, currency="NZD")
        s.add(self.schedule)
        self.users = {}
        for role in (UserRole.OPERATIONS, UserRole.ADVISER, UserRole.BRANCH_LEADER, UserRole.COMPLIANCE):
            u = User(id=uuid.uuid4(), firm_id=self.firm.id, email=f"{role.value}@{slug}", full_name=role.value.title(),
                     hashed_password="x", role=role)
            s.add(u)
            self.users[role] = u
        await s.flush()
        return self

    async def instrument(self, symbol, *, days_old=3, real=True, priced=True):
        inst = Instrument(id=uuid.uuid4(), firm_id=self.firm.id, symbol=symbol, name=symbol, asset_class="equity")
        self.s.add(inst)
        await self.s.flush()
        if priced:
            self.s.add(Price(firm_id=self.firm.id, instrument_id=inst.id, as_of=self.today - timedelta(days=days_old),
                             close=10, currency="NZD", source="test" if real else "synthetic", is_real=real))
            await self.s.flush()
        return inst

    async def mandate(self, name, inst, *, cash=10_000, household=None, source="seed", notes=None):
        s = self.s
        if household is None:
            household = Household(id=uuid.uuid4(), firm_id=self.firm.id, name=f"{name} household")
            s.add(household)
            await s.flush()
        p = Person(id=uuid.uuid4(), firm_id=self.firm.id, household_id=household.id, full_name=name)
        s.add(p)
        await s.flush()
        m = Mandate(id=uuid.uuid4(), firm_id=self.firm.id, person_id=p.id, name=name, mandate_type="advisory", is_active=True)
        s.add(m)
        await s.flush()
        a = Account(id=uuid.uuid4(), firm_id=self.firm.id, mandate_id=m.id, name=f"{name} account", currency="NZD",
                    cash_balance=Decimal(str(cash)))
        s.add(a)
        await s.flush()
        s.add(Holding(id=uuid.uuid4(), firm_id=self.firm.id, account_id=a.id, instrument_id=inst.id, quantity=Decimal("1"),
                      market_value=Decimal(str(1_000_000 - cash)), cost_basis=Decimal("0")))
        await billing.activate_arrangement(
            s, firm_id=self.firm.id, mandate=m, fee_schedule_id=self.schedule.id, billing_method="arrears",
            billing_frequency="quarterly", householding=False, effective_from=date(2020, 1, 1), set_by="maker@x", set_at=NOW,
            confirmed_by="checker@x", confirmed_at=NOW, source=source, notes=notes)
        await s.flush()
        return m, a, household

    def consent(self, status="granted", *, household=None, case=None, days_ago=10, kind="fee_debit", at=None):
        row = ConsentRecord(firm_id=self.firm.id, household_id=household.id if household is not None else None,
                            case_id=case.id if case is not None else None, kind=kind, status=status, given_by="The client",
                            given_on=self.today - timedelta(days=days_ago), method="signed_form", evidence="Signed form on file",
                            recorded_by="adviser@test")
        if at is not None:
            row.created_at = at
        self.s.add(row)
        return row

    async def case(self, name, household, mandate):
        row = OnboardingCase(id=uuid.uuid4(), firm_id=self.firm.id, prospect_name=name,
                             materialized={"household_id": str(household.id), "mandate_id": str(mandate.id)})
        self.s.add(row)
        await self.s.flush()
        return row

    async def propose(self):
        """The billing agent's run and its proposal."""
        s = self.s
        ar = AgentRun(firm_id=self.firm.id, agent_key="billing", status="sensing", tier="tier_2", trigger="manual",
                      started_at=utcnow())
        s.add(ar)
        await s.flush()
        ctx = AgentContext(session=s, firm=self.firm, run=ar, tier=AutonomyTier.TIER_2, guardrails={}, config={},
                           subject=Subject("firm", self.firm.id, self.firm.name))
        agent = BillingAgent()
        draft = (await agent.think(ctx, await agent.sense(ctx)))[0]
        rec = Recommendation(firm_id=self.firm.id, run_id=ar.id, agent_key="billing", tier="tier_2",
                             status=RecommendationStatus.PROPOSED, title=draft.title, summary=draft.summary,
                             payload=draft.payload, subject_type="firm", subject_id=self.firm.id, subject_label=self.firm.name)
        s.add(rec)
        await s.flush()
        run = await s.get(BillingRun, uuid.UUID(draft.payload["billing_run_id"]))
        return run, rec

    async def decide(self, rec, action=HumanAction.APPROVE, **kwargs):
        ops = self.users[UserRole.OPERATIONS]
        return await runtime.decide(self.s, firm=self.firm, recommendation=rec, action=action, actor_id=ops.id,
                                    actor_label=ops.email, **kwargs)

    async def bill(self, run, mandate) -> Invoice:
        return (await self.s.execute(select(Invoice).where(
            Invoice.run_id == run.id, Invoice.mandate_id == mandate.id, Invoice.kind == "invoice"))).scalars().first()

    async def cash(self, account) -> float:
        await self.s.refresh(account)
        return float(account.cash_balance)

    async def fees_taken(self, account) -> int:
        return (await self.s.execute(select(func.count()).select_from(Transaction).where(
            Transaction.account_id == account.id, Transaction.txn_type == "fee"))).scalar_one()

    def tools(self, role=UserRole.OPERATIONS):
        return ToolExecutors(self.s, self.users[role].id, role, self.firm.id)


@__import__("contextlib").asynccontextmanager
async def fresh():
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            yield s
    finally:
        await db.dispose()


# ── 1. E4: the authority to debit ─────────────────────────────────────────────

async def authority() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        inst = await b.instrument("REAL")
        ok, ok_a, ok_h = await b.mandate("Granted", inst)
        none, none_a, none_h = await b.mandate("Never", inst)
        gone, gone_a, gone_h = await b.mandate("Withdrawn", inst)
        cased, cased_a, cased_h = await b.mandate("ByCase", inst)
        first, first_a, pair_h = await b.mandate("PairFirst", inst)
        second, second_a, _ = await b.mandate("PairSecond", inst, household=pair_h)
        back, back_a, back_h = await b.mandate("CaseWithdrawn", inst)
        b.consent(household=ok_h)
        b.consent(household=gone_h)
        b.consent(household=back_h)
        b.consent(case=await b.case("ByCase", cased_h, cased))
        b.consent(case=await b.case("PairFirst", pair_h, first))
        await b.case("PairSecond", pair_h, second)
        theirs = await b.case("CaseWithdrawn", back_h, back)
        b.consent("withdrawn", case=theirs, days_ago=1)
        await s.flush()
        run, rec = await b.propose()
        # Withdrawn after the run was drafted: the registry is read when the fee is taken.
        b.consent("withdrawn", household=gone_h, days_ago=0)
        await s.flush()
        await b.decide(rec)
        result = (await s.get(BillingRun, run.id)).summary["result"]

        check("a granted authority: the fee is taken", (await b.cash(ok_a), (await b.bill(run, ok)).debit_status), (7_500.0, "posted"))
        inv = await b.bill(run, none)
        check("none on file: nothing leaves the cash", (await b.cash(none_a), await b.fees_taken(none_a)), (10_000.0, 0))
        check("the bill is issued and unpaid, and says why",
              (inv.status, inv.debit_status, "no authority to debit fees" in ((inv.debit_detail or {}).get("reason") or "").lower()),
              ("issued", "no_authority", True))
        inv = await b.bill(run, gone)
        check("withdrawn after the draft: no debit", (await b.cash(gone_a), inv.status, inv.debit_status), (10_000.0, "issued", "no_authority"))
        check("the reason names the withdrawal", "withdrawn" in ((inv.debit_detail or {}).get("reason") or "").lower(), True)
        check("an authority recorded on the onboarding case that opened the account counts", await b.cash(cased_a), 7_500.0)
        check("another person's case does not authorise this account", (await b.cash(first_a), await b.cash(second_a)), (7_500.0, 10_000.0))
        check("a withdrawal recorded on the case overrides the household's earlier grant", await b.cash(back_a), 10_000.0)
        check("the run's result counts them", (result["issued"], result["debited"], result.get("no_authority"), result["insufficient_cash"]),
              (7, 3, 4, 0))
        said = {m.household_id: m.body for m in (await s.execute(select(Message).where(Message.firm_id == b.firm.id))).scalars().all()}
        body = said.get(none_h.id, "")
        check("the client is not told there was no cash", ("not enough cash" in body, "no authority to debit" in body), (False, True))

        overview = await billing_views.overview(s, b.firm.id)
        check("the unpaid list names each with its reason",
              sorted(i["mandate_name"] for i in overview["exceptions"]["unpaid"] if i.get("debit_reason")),
              ["CaseWithdrawn", "Never", "PairSecond", "Withdrawn"])
        view = await b.tools().execute("read_billing", {})
        check("read_billing says so too", "no authority" in view["message"].lower(), True)

        # The authority recorded afterwards takes nothing by itself: credit, then bill again.
        b.consent(household=none_h, days_ago=0)
        await s.flush()
        await billing_run.credit_invoice(s, await b.bill(run, none), reason="Authority now on file", by="ops@test")
        run2, rec2 = await b.propose()
        await b.decide(rec2)
        check("with it on file, a rebill takes the fee once", (await b.cash(none_a), await b.fees_taken(none_a)), (7_500.0, 1))
        try:
            await b.decide(rec2)
            check("a second approval is refused", "decided", "refused")
        except runtime.AlreadyDecidedError:
            check("a second approval is refused", "refused", "refused")
        check("and takes nothing more", (await b.cash(ok_a), await b.cash(none_a)), (7_500.0, 7_500.0))


# ── 2 and 3. E13 and E12: price, and what the approver sees ───────────────────

async def prices() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        real, fake = await b.instrument("REAL"), await b.instrument("FAKE", real=False)
        none = await b.instrument("NOPRICE", priced=False)
        old, ageing = await b.instrument("OLD", days_old=60), await b.instrument("AGEING", days_old=30)
        good, good_a, h1 = await b.mandate("Good", real)
        syn, syn_a, h2 = await b.mandate("Synthetic", fake)
        unp, unp_a, h3 = await b.mandate("Unpriced", none)
        stale, stale_a, h4 = await b.mandate("Stale", old)
        for h in (h1, h2, h3, h4):
            b.consent(household=h)
        await s.flush()
        pv = {e["mandate_name"]: e for e in (await billing.preview(s, b.firm.id))["arrangements"]}
        check("a synthetic price holds a bill", (pv["Synthetic"]["blocked"], [c["code"] for c in pv["Synthetic"]["checks"] if c["severity"] == "block"]),
              (True, ["synthetic_price"]))
        check("so does a holding with no price", [c["code"] for c in pv["Unpriced"]["checks"] if c["severity"] == "block"], ["unpriced_holdings"])
        check("a market price holds nothing", pv["Good"]["blocked"], False)

        run, rec = await b.propose()
        ex = b.tools()
        card = await ex.preview_change("decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"})
        rows = {r["label"]: r["value"] for r in card["rows"]}
        check("the Confirm card names each held bill and why",
              sorted(k for k in rows if k.startswith("Held")),
              ["Held: Stale", "Held: Synthetic", "Held: Unpriced"])
        check("with the price named", "FAKE" in rows.get("Held: Synthetic", ""), True)
        check("and what will be taken", "2,500" in rows.get("Taken from cash", ""), True)
        check("the card writes nothing", ((await b.bill(run, good)).status, await b.cash(good_a)), ("draft", 10_000.0))
        for label, inputs in (("accepting the prices with no reason", {"accept_price_checks": True}),
                              ("a one-word reason", {"accept_price_checks": True, "note": "ok"})):
            try:
                await ex.preview_change("decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve", **inputs})
                check(f"no card for {label}", "offered", "refused")
            except ExecutorError as exc:
                check(f"no card for {label}", "reason" in str(exc).lower(), True)
            try:
                await ex.execute("decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve", **inputs})
                check(f"nor is it executed: {label}", "executed", "refused")
            except ExecutorError:
                check(f"nor is it executed: {label}", "refused", "refused")
        try:
            await b.decide(rec, HumanAction.MODIFY, modified_payload={"acknowledge": ["synthetic_price"]})
            check("the page's route refuses it too", "decided", "refused")
        except Exception as exc:  # noqa: BLE001
            check("the page's route refuses it too", "reason" in str(exc).lower(), True)
        await s.refresh(rec)
        check("and nothing was decided", (rec.status, rec.decided_by), (RecommendationStatus.PROPOSED, None))
        try:
            await billing_run.approve_run(s, run, approved_by="ops@test", acknowledge=["synthetic_price"])
            check("nor does the run itself take it", "approved", "refused")
        except billing_run.BillingError:
            check("nor does the run itself take it", "refused", "refused")
        try:
            await b.tools(UserRole.ADVISER).preview_change("decide_recommendation", {
                "recommendation_id": str(rec.id), "action": "approve", "accept_price_checks": True, "note": "I know this price"})
            check("an adviser may not accept them", "offered", "refused")
        except ExecutorError:
            check("an adviser may not accept them", "refused", "refused")

        ask = {"recommendation_id": str(rec.id), "action": "approve", "accept_price_checks": True,
               "note": "Checked against the custodian statement"}
        card = await ex.preview_change("decide_recommendation", ask)
        rows = {r["label"]: r["value"] for r in card["rows"]}
        check("the card shows what is accepted and on what reason",
              (sorted(k for k in rows if k.startswith("Accepted")), rows.get("Reason")),
              (["Accepted: Stale", "Accepted: Synthetic", "Accepted: Unpriced"], "Checked against the custodian statement"))
        await ex.execute("decide_recommendation", ask)
        inv = await b.bill(run, syn)
        check("confirmed: issued and taken, the reason on the bill",
              (inv.status, [(o["code"], o["reason"], o["accepted_by"]) for o in inv.overrides], await b.cash(syn_a)),
              ("debited", [("synthetic_price", "Checked against the custodian statement", b.users[UserRole.OPERATIONS].email)], 7_500.0))
        check("each once", (await b.fees_taken(syn_a), await b.fees_taken(unp_a), await b.fees_taken(stale_a), await b.fees_taken(good_a)), (1, 1, 1, 1))
        check("the clean bill carries no override", (await b.bill(run, good)).overrides, [])

    # The price is judged again on the day of approval.
    async with fresh() as s:
        b = await Book(s).open()
        ageing = await b.instrument("AGEING", days_old=30)
        m, a, h = await b.mandate("Ageing", ageing)
        b.consent(household=h)
        await s.flush()
        run, rec = await b.propose()
        check("30 days old when drafted: no block", codes(await b.bill(run, m)), [])
        real_today = firm_time.today
        firm_time.today = lambda firm, now=None: real_today(firm, now) + timedelta(days=10) if now is None else real_today(firm, now)
        try:
            rows = {r["label"]: r["value"] for r in (await b.tools().preview_change(
                "decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"}))["rows"]}
            check("the card says it has gone stale", "40 days old" in rows.get("Held: Ageing", ""), True)
            shown = (await billing_views.overview(s, b.firm.id))["open_run"]["invoices"][0]
            check("so does the page, for the run still waiting",
                  (shown["at_approval"]["outcome"], [c["code"] for c in shown["checks"] if c["severity"] == "block"]),
                  ("held", ["stale_valuation"]))
            check("reading it changes nothing", codes(await b.bill(run, m)), [])
            await b.decide(rec)
        finally:
            firm_time.today = real_today
        inv = await b.bill(run, m)
        check("approved ten days later: held", (inv.status, codes(inv), await b.cash(a)), ("held", ["stale_valuation"], 10_000.0))

    # A draft written before this change carries the synthetic price as a warning: approval still holds it.
    async with fresh() as s:
        b = await Book(s).open()
        fake = await b.instrument("FAKE", real=False)
        m, a, h = await b.mandate("Old draft", fake)
        b.consent(household=h)
        await s.flush()
        run, rec = await b.propose()
        inv = await b.bill(run, m)
        inv.checks = [{**c, "severity": "warn"} if c["code"] == "synthetic_price" else c for c in inv.checks]
        await s.flush()
        await b.decide(rec)
        check("an older draft on a synthetic price is held at approval", ((await b.bill(run, m)).status, await b.cash(a)), ("held", 10_000.0))


# ── 6. Already taken without a gate: listed, never rewritten ──────────────────

async def already_taken() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        real = await b.instrument("REAL")
        m, a, h = await b.mandate("Before", real)
        fine, _, h2 = await b.mandate("Fine", real)
        b.consent(household=h2)
        await s.flush()
        run, rec = await b.propose()
        await b.decide(rec)
        # What the run did before this change: took the fee with nothing on file, on a synthetic price.
        inv = await b.bill(run, m)
        inv.status, inv.debit_status, inv.debited_at = "debited", "posted", utcnow()
        inv.debit_detail = {"accounts": [{"account_id": str(a.id), "amount": 2500.0}]}
        inv.calculation = {**inv.calculation, "valuation": {**inv.calculation["valuation"], "synthetic_price_symbols": ["FAKE"]}}
        await s.flush()
        before = (inv.status, inv.amount, dict(inv.debit_detail), await b.cash(a))
        listed = (await billing_views.overview(s, b.firm.id))["exceptions"]["taken_without_gate"]
        check("the fee taken with no authority and a synthetic price is listed, and only it",
              [(i["mandate_name"], i["why"]) for i in listed],
              [("Before", ["no fee-debit authority on file when it was taken", "synthetic price, accepted by nobody: FAKE"])])
        # An authority recorded later does not make the earlier debit an authorised one.
        b.consent(household=h, days_ago=0)
        await s.flush()
        listed = (await billing_views.overview(s, b.firm.id))["exceptions"]["taken_without_gate"]
        check("recording it afterwards does not clear the earlier debit", [i["mandate_name"] for i in listed], ["Before"])
        await s.refresh(inv)
        check("and nothing was rewritten", (inv.status, inv.amount, dict(inv.debit_detail), await b.cash(a)), before)
        await billing_run.credit_invoice(s, inv, reason="Taken without authority", by="ops@test")
        listed = (await billing_views.overview(s, b.firm.id))["exceptions"]["taken_without_gate"]
        check("crediting it takes it off the list", listed, [])


# ── India: E11, E12 and the performance fee line ──────────────────────────────

class India:
    def __init__(self, s, firm):
        self.s, self.firm = s, firm

    async def open(self):
        s, firm = self.s, self.firm
        self.today = firm_time.today(firm)
        self.users = {}
        for u in (await s.execute(select(User).where(User.firm_id == firm.id, User.is_active.is_(True)).order_by(User.email))).scalars().all():
            self.users.setdefault(UserRole(u.role), u)
        self.households = {h.name: h for h in (await s.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
        # Market prices, current today: what the deployed firm's price sync gives it.
        for p in (await s.execute(select(Price).where(Price.firm_id == firm.id))).scalars().all():
            p.is_real, p.source = True, "test"
        have = {p.instrument_id: p for p in (await s.execute(select(Price).where(Price.firm_id == firm.id).order_by(Price.as_of))).scalars().all()}
        for p in have.values():
            p.as_of = self.today
        for i in (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all():
            if i.id not in have:
                s.add(Price(firm_id=firm.id, instrument_id=i.id, as_of=self.today, close=80, currency="INR", source="test", is_real=True))
        await s.flush()
        return self

    async def mandates(self, household: str) -> list[Mandate]:
        from app.aurea_core import pre_advice

        return await pre_advice.adviser_mandates(self.s, self.firm, self.households[household].id)

    async def annual(self, household: str, amount: int) -> list[Mandate]:
        """The household on one fixed fee a year, in advance, so a single bill is the year's whole charge."""
        s = self.s
        schedule = FeeSchedule(firm_id=self.firm.id, code=f"T-{amount}", name="Fixed", fee_type="flat_fee", flat_fee=amount, currency="INR")
        s.add(schedule)
        await s.flush()
        mandates = await self.mandates(household)
        for m in mandates:
            await billing.activate_arrangement(
                s, firm_id=self.firm.id, mandate=m, fee_schedule_id=schedule.id, billing_method="advance", billing_frequency="annually",
                householding=True, effective_from=date(self.today.year, 1, 1), set_by="maker@x", set_at=NOW, confirmed_by="checker@x",
                confirmed_at=NOW)
        return mandates

    async def entry(self, household: str) -> list[dict]:
        return [e for e in (await billing.preview(self.s, self.firm.id))["arrangements"] if e["household_name"] == household]

    async def run(self):
        run = await billing_run.propose_run(self.s, self.firm.id)
        return run

    async def bills(self, run, household: str) -> list[Invoice]:
        return list((await self.s.execute(select(Invoice).where(
            Invoice.run_id == run.id, Invoice.household_name == household, Invoice.kind == "invoice"))).scalars().all())


async def india() -> None:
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

        await scenario("4. E11: a billed period is not counted twice against the cap", cap_once)
        await scenario("3. E12: a second-opinion fee recorded after the draft", late_second_opinion)
        await scenario("3. E12: an advance term and a withdrawn agreement recorded after the draft", late_terms)
        await scenario("3. E12: a Portfolio Manager agreement recorded after the draft", late_pms)
        await scenario("5. A performance fee line answers to the same gates", pms_debit)
        await scenario("7. The demonstration consents, India", demo_india)
    finally:
        await db.dispose()


async def cap_once(s, firm) -> None:
    i = await India(s, firm).open()
    home = "The D'Souza Household"
    await i.annual(home, 150_000)
    before = (await i.entry(home))[0]
    check("before billing, a fee within the cap", (before["fee_cap"]["over"], before["fee_cap"]["this_bill"], before["fee_cap"]["billed_this_year"]),
          (False, 150_000.0, 0.0))
    run = await i.run()
    await billing_run.approve_run(s, run, approved_by="ops@test")
    check("it is issued", [b.status in ("issued", "debited") for b in await i.bills(run, home)], [True])
    after = (await i.entry(home))[0]
    check("after the run, the family's total is unchanged",
          (after["fee_cap"]["billed_this_year"], after["fee_cap"]["this_bill"], after["fee_cap"]["over"], after["blocked"]),
          (150_000.0, 0, False, False))
    overview = await billing_views.overview(s, firm.id)
    cap = next((c for c in overview.get("fee_caps", []) if home in c["households"]), None)
    check("the billing view carries the family's cap",
          cap and (cap["cap"], cap["billed_this_year"], cap["this_bill"], cap["over"], cap["figures"][0]["source"][:4]),
          (151_000.0, 150_000.0, 0, False, "SEBI"))
    mine = await ToolExecutors(s, i.users[UserRole.OPERATIONS].id, UserRole.OPERATIONS, firm.id).execute(
        "read_billing", {"household_id": str(i.households[home].id)})
    check("and so does the household's, in the conversation", [c["households"] for c in mine.get("fee_caps", [])], [[home]])


async def late_second_opinion(s, firm) -> None:
    i = await India(s, firm).open()
    home = "The D'Souza Household"
    await i.annual(home, 120_000)
    run = await i.run()
    check("within the cap when drafted", [codes(b) for b in await i.bills(run, home)], [[]])
    await adviser_fees.record(s, firm, UserRole.ADVISER, by="adviser@test", household_id=i.households[home].id, kind="second_opinion",
                              assets=2_000_000, rate=0.02, fee=40_000, document="Second-opinion invoice, folder 4")
    await billing_run.approve_run(s, run, approved_by="ops@test")
    check("a second-opinion fee recorded since holds it at approval", [(b.status, codes(b)) for b in await i.bills(run, home)],
          [("held", ["sebi_fee_cap"])])


async def late_terms(s, firm) -> None:
    i = await India(s, firm).open()
    home, other = "The D'Souza Household", "The Banerjee Household"
    await i.annual(home, 120_000)
    run = await i.run()
    check("both drafts are clean", [codes(b) for h in (home, other) for b in await i.bills(run, h)], [[], []])
    await adviser_fees.record(s, firm, UserRole.ADVISER, by="adviser@test", household_id=i.households[home].id, kind="advance",
                              advance_months=3, document="Amended agreement, clause 6")
    await consents.record(s, firm.id, by="test", case_id=None, household_id=i.households[other].id, kind="advisory_agreement",
                          status="withdrawn", given_by="The client", method="signed_form", evidence="Termination letter", given_on=None)
    await billing_run.approve_run(s, run, approved_by="ops@test")
    check("an advance term recorded since holds it", [(b.status, codes(b)) for b in await i.bills(run, home)], [("held", ["advance_fee_period"])])
    check("an agreement withdrawn since holds it", [(b.status, codes(b)) for b in await i.bills(run, other)], [("held", ["no_signed_agreement"])])
    untouched = await i.bills(run, "The Sharma Family")
    check("a family nothing changed for is issued", (len(untouched), all(b.status in ("issued", "debited") for b in untouched)), (3, True))


async def late_pms(s, firm) -> None:
    i = await India(s, firm).open()
    home = "The Iyer Family"
    run = await i.run()
    check("clean when drafted", [codes(b) for b in await i.bills(run, home)], [[]])
    mandate = (await pms.pms_mandates(s, firm))
    karthik = next(m for m in mandate if m.name.startswith("Karthik"))
    await pms.record(s, firm, by="test", mandate_id=karthik.id, strategy="Astra India Growth Strategy (demonstration)", kind="discretionary",
                     signed_on=firm_time.today(firm), document="Amended agreement on file", initial_corpus=12_000_000, segregated=True,
                     fee_type="hybrid", fixed_rate=0.01, performance_rate=0.2, hurdle_rate=0.1, high_water_mark=False)
    await billing_run.approve_run(s, run, approved_by="ops@test")
    check("an agreement recorded since that breaks a stated rule holds it", [(b.status, codes(b)) for b in await i.bills(run, home)],
          [("held", ["pms_performance_fee"])])


async def pms_debit(s, firm) -> None:
    from app.aurea_core import pms_ledger
    from app.models.india_polish import PmsFeeLine

    i = await India(s, firm).open()
    home = "The Iyer Family"
    household = i.households[home]
    karthik = next(m for m in await pms.pms_mandates(s, firm) if m.name.startswith("Karthik"))
    for row in (await s.execute(select(ConsentRecord).where(ConsentRecord.household_id == household.id,
                                                            ConsentRecord.kind == "fee_debit"))).scalars().all():
        await s.delete(row)
    for kind in ("fee_debit", "e_delivery"):
        await consents.record(s, firm.id, by="test", case_id=None, household_id=household.id, kind=kind, status="granted", given_by="The client",
                              method="signed_form", evidence="Signed form on file", given_on=firm_time.today(firm) - timedelta(days=5))
    run = await i.run()
    await billing_run.approve_run(s, run, approved_by="ops@test")
    bill = (await i.bills(run, home))[0]
    check("the bill is issued", bill.status in ("issued", "debited"), True)
    for a in (await s.execute(select(Account).where(Account.mandate_id == karthik.id))).scalars().all():
        a.cash_balance = Decimal("500000")
    # A line worked on the whole period (B-500): one without that mark is on the old basis and is never debited.
    line = PmsFeeLine(firm_id=firm.id, mandate_id=karthik.id, period_start=bill.period_start, period_end=bill.period_end, amount=1000,
                      currency="INR", working={"period_basis": pms.WHOLE_PERIOD}, confirmed_by="confirmer@test", created_at=utcnow())
    s.add(line)
    await s.flush()
    pm = i.users[UserRole.PORTFOLIO_TEAM]
    await pms_ledger.prepare_debit(s, firm, UserRole.PORTFOLIO_TEAM, by=pm.email, fee_line_id=line.id)
    check("with every gate holding the debit is offered", True, True)

    async def refused(label, contains):
        try:
            await pms_ledger.prepare_debit(s, firm, UserRole.PORTFOLIO_TEAM, by=pm.email, fee_line_id=line.id)
            check(label, "offered", "refused")
        except pms_ledger.LedgerError as exc:
            check(label, contains in str(exc).lower(), True)

    case = OnboardingCase(id=uuid.uuid4(), firm_id=firm.id, prospect_name="Karthik Iyer",
                          materialized={"household_id": str(household.id), "mandate_id": str(karthik.id)})
    s.add(case)
    await s.flush()
    withdrawn = ConsentRecord(firm_id=firm.id, case_id=case.id, kind="fee_debit", status="withdrawn", given_by="The client",
                              given_on=firm_time.today(firm), method="signed_form", evidence="Letter on file", recorded_by="test")
    s.add(withdrawn)
    await s.flush()
    await refused("a withdrawal recorded on the client's onboarding case stops it", "authority to debit")
    await s.delete(withdrawn)
    await s.flush()
    await pms.record(s, firm, by="test", mandate_id=karthik.id, strategy="Astra India Growth Strategy (demonstration)", kind="discretionary",
                     signed_on=firm_time.today(firm), document="Amended agreement on file", initial_corpus=12_000_000, segregated=True,
                     fee_type="hybrid", fixed_rate=0.01, performance_rate=0.2, hurdle_rate=0.1, high_water_mark=False)
    await refused("an agreement that now breaks a stated rule stops it", "agreement")


# ── 7. The demonstration firms' consents ──────────────────────────────────────

async def demo_india(s, firm) -> None:
    from app.aurea_core import fee_gates
    from seed import fee_authority_backfill as demo

    mine = (await s.execute(select(ConsentRecord).where(ConsentRecord.firm_id == firm.id, ConsentRecord.recorded_by == demo.BY))).scalars().all()
    check("a freshly built firm has them", (len(mine) > 0, all("invented" in r.evidence.lower() and "no client gave it" in r.evidence.lower() for r in mine)),
          (True, True))
    check("only the authority to debit fees", sorted({(r.kind, r.status) for r in mine}), [("fee_debit", "granted")])
    arrangements = (await s.execute(select(FeeArrangement).where(FeeArrangement.firm_id == firm.id, FeeArrangement.status == "active"))).scalars().all()
    homes = await billing._mandate_households(s, firm.id, list((await s.execute(select(Mandate).where(Mandate.firm_id == firm.id))).scalars().all()))
    without = [str(a.mandate_id) for a in arrangements
               if not (await fee_gates.authority(s, firm.id, household_id=homes.get(a.mandate_id), mandate_id=a.mandate_id))["granted"]]
    check("every demonstration arrangement has an authority on file", without, [])
    check("a second run adds nothing", await demo.add(s, firm), 0)
    # A firm built before this: the records are removed, one household has withdrawn, and the backfill's step is run.
    for r in mine:
        await s.delete(r)
    await s.flush()
    sharma = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name == "The Sharma Family"))).scalar_one()
    await consents.record(s, firm.id, by="a person", case_id=None, household_id=sharma.id, kind="fee_debit", status="withdrawn",
                          given_by="The client", method="signed_form", evidence="Letter on file", given_on=None)
    added = await demo.add(s, firm)
    check("the step adds them where nothing is on file", added, len({r.household_id for r in mine}) - 1)
    stands = consents.standing(list((await s.execute(select(ConsentRecord).where(
        ConsentRecord.household_id == sharma.id, ConsentRecord.kind == "fee_debit"))).scalars().all()))
    check("what a person recorded stands", (stands["fee_debit"].status, stands["fee_debit"].recorded_by), ("withdrawn", "a person"))
    import inspect

    from seed import india_demo_backfill

    check("the India backfill runs the step", "fee_authority_backfill" in inspect.getsource(india_demo_backfill.main), True)


async def demo_other() -> None:
    from seed import fee_authority_backfill as demo
    from seed.billing_backfill import NOTES as SEEDED_NOTES

    async with fresh() as s:
        b = await Book(s).open(demonstration=True, slug="demo")
        real = await b.instrument("REAL")
        seeded, _, h1 = await b.mandate("Seeded", real, source="seed", notes=SEEDED_NOTES)
        entered, _, h2 = await b.mandate("Entered", real, source="onboarding")
        onfile, _, h3 = await b.mandate("OnFile", real, source="seed", notes=SEEDED_NOTES)
        cased, _, h4 = await b.mandate("Cased", real, source="seed", notes=SEEDED_NOTES)
        b.consent("withdrawn", household=h3)
        b.consent("withdrawn", case=await b.case("Cased", h4, cased))
        await s.flush()
        check("the New Zealand demonstration: only the seeded arrangement with nothing on file", await demo.add(s, b.firm), 1)
        rows = (await s.execute(select(ConsentRecord).where(ConsentRecord.recorded_by == demo.BY))).scalars().all()
        check("for that household", [r.household_id for r in rows], [h1.id])
        check("twice adds nothing", await demo.add(s, b.firm), 0)
        b.firm.settings = {}
        await s.delete(rows[0])
        await s.flush()
        check("a firm that is not a demonstration gets none", await demo.add(s, b.firm), 0)
        check("a client holds no tool that records or takes one",
              [k for k in ("record_consent", "decide_recommendation", "debit_pms_fee_line", "read_billing")
               if UserRole.CLIENT in TOOLS[k].roles_required], [])
        check("deciding still stops for a Confirm card",
              (TOOLS["decide_recommendation"].change_state, "accept_price_checks" in [x.name for x in TOOLS["decide_recommendation"].inputs]),
              (ToolChangeState.PAUSE_FOR_CONFIRMATION, True))


async def main() -> int:
    await section("1. E4: no fee is taken without the authority to debit", authority)
    await section("2. E13 and E12: price, and what the approver sees", prices)
    await section("6. What was already taken without a gate is listed", already_taken)
    await section("India", india)
    await section("7. The demonstration consents, other markets", demo_other)
    print("\n" + "=" * 64)
    print(f"{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  failed: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
