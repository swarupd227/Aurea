"""Indian conduct scenarios (B-570) and an undecided alert staying in the queue (B-579).

    python -m tests.verify_conduct_scenarios

Against a throwaway SQLite database. Checks that:

  - an undecided alert stays in the queue however old its movements are, and is decided once;
  - monitoring reads recorded money in (India credits), and counts one movement once however many records show it;
  - a payment to a changed bank soon after the change is raised, and one to the first bank or long after is not;
  - repeated switches into regular plans within one fund house are raised; direct plans, another house and SIPs are not;
  - the new scenarios are in an Indian firm's scenario book with values a second person changes, and not in another's.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import firm_time, scenario_book, txn_monitoring
from app.core.db import Base
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.cash_movement import CashRequest
from app.models.enums import UserRole
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.india_money import IndiaCredit
from app.models.money_in import BankLink, IncomingDeposit
from app.models.onboarding import OnboardingCase
from app.models.portfolio import Instrument, Transaction
from app.models.sip import Sip
from app.models.tenant import Firm

PASS, FAIL = [], []
R = UserRole
WHY = "The bank letter and the client's instruction on file explain it"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except ExecutorError as e:
        ok = contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:110]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


class Book:
    def __init__(self, s, firm):
        self.s, self.firm, self.today = s, firm, firm_time.today(firm)
        self.instruments: dict[str, Instrument] = {}

    def ago(self, days: int) -> date:
        return self.today - timedelta(days=days)

    def stamp(self, days: int) -> datetime:
        return datetime.combine(self.ago(days), datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=6)

    async def household(self, name: str, cdd: dict | None = None):
        s, f = self.s, self.firm.id
        h = Household(id=uuid.uuid4(), firm_id=f, name=name)
        s.add(h)
        await s.flush()
        p = Person(id=uuid.uuid4(), firm_id=f, household_id=h.id, full_name=f"{name} Kumar", date_of_birth=date(1970, 1, 1))
        s.add(p)
        await s.flush()
        m = Mandate(id=uuid.uuid4(), firm_id=f, person_id=p.id, name=name, mandate_type="advisory", suitability={}, constraints={})
        s.add(m)
        await s.flush()
        a = Account(id=uuid.uuid4(), firm_id=f, mandate_id=m.id, name=name, currency="INR", cash_balance=0, registration_type="individual")
        s.add(a)
        s.add(OnboardingCase(firm_id=f, prospect_name=name, registration_type="individual", materialized={"household_id": str(h.id)},
                             intake={"cdd": cdd or {"wires_per_year": 12, "third_party_payments": False}}))
        await s.flush()
        return h, a, p

    async def txn(self, a, kind: str, amount: float, days: int, **extra):
        t = Transaction(id=uuid.uuid4(), firm_id=self.firm.id, account_id=a.id, txn_type=kind, amount=amount,
                        trade_date=self.ago(days), created_at=self.stamp(days), **extra)
        self.s.add(t)
        await self.s.flush()
        return t

    async def credit(self, a, amount: float, days: int, returned: bool = False):
        d = IncomingDeposit(id=uuid.uuid4(), firm_id=self.firm.id, account_id=a.id, method="neft", amount=amount, received_on=self.ago(days),
                            evidence="Credit advice", recorded_by="ops@t", created_at=self.stamp(days),
                            returned_on=self.ago(max(days - 2, 0)) if returned else None)
        self.s.add(d)
        await self.s.flush()
        self.s.add(IndiaCredit(firm_id=self.firm.id, deposit_id=d.id, rail="neft", bank_reference=f"N{d.id.hex[:10]}",
                               payer_name="Payer", payer_last4="1111", basis="investor"))
        await self.s.flush()
        return d

    async def paid(self, a, amount: float, days: int, link=None, book: bool = True):
        r = CashRequest(id=uuid.uuid4(), firm_id=self.firm.id, account_id=a.id, kind="withdrawal", amount=amount, payee="Own bank",
                        reason="client instruction", status="paid", requested_by="adv@t", paid_on=self.ago(days),
                        bank_link_id=link.id if link else None)
        self.s.add(r)
        await self.s.flush()
        if book:            # as `cash_movement.record_paid` does: the book carries the same payment
            await self.txn(a, "withdrawal", amount, days, lineage={"request_id": str(r.id)})
        return r

    async def bank(self, a, person, bank: str, last4: str, days: int):
        link = BankLink(id=uuid.uuid4(), firm_id=self.firm.id, account_id=a.id, bank=bank, last4=last4, owner_name=person.full_name,
                        method="voided_cheque", status="verified", verified_on=self.ago(days), evidence="Cancelled cheque",
                        recorded_by="ops@t", created_at=self.stamp(days))
        self.s.add(link)
        await self.s.flush()
        return link

    async def fund(self, symbol: str, amc: str | None, plan: str = "regular") -> Instrument:
        if symbol not in self.instruments:
            tags = {"fund_plan": plan, "amfi_code": symbol, **({"amc": amc} if amc else {})}
            inst = Instrument(id=uuid.uuid4(), firm_id=self.firm.id, symbol=symbol, name=symbol, asset_class="equity", currency="INR", values_tags=tags)
            self.s.add(inst)
            await self.s.flush()
            self.instruments[symbol] = inst
        return self.instruments[symbol]

    async def switch(self, a, sold: Instrument, bought: Instrument, days: int, amount: float = 100_000, lineage: dict | None = None):
        await self.txn(a, "sell", amount, days + 2, instrument_id=sold.id)
        await self.txn(a, "buy", amount, days, instrument_id=bought.id, lineage=lineage or {})


async def behaviour() -> None:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            firm = Firm(id=uuid.uuid4(), name="T", slug="t", base_currency="INR", jurisdiction="IN", settings={})
            us = Firm(id=uuid.uuid4(), name="U", slug="u", base_currency="USD", jurisdiction="US", settings={})
            s.add_all([firm, us])
            await s.flush()
            users = {}
            for key, role, f in (("comp", R.COMPLIANCE, firm), ("comp2", R.COMPLIANCE, firm), ("ops", R.OPERATIONS, firm), ("us", R.COMPLIANCE, us)):
                u = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t", full_name=key, role=role, hashed_password="x")
                s.add(u)
                users[key] = u
            await s.flush()
            ex = {k: ToolExecutors(s, u.id, u.role, u.firm_id) for k, u in users.items()}
            b = Book(s, firm)

            async def queue(who: str = "comp") -> dict:
                return await ex[who].read_transaction_monitoring({})

            def of(q: dict, name: str) -> list[str]:
                return sorted(a["scenario"] for a in q["alerts"] if a["household"] == name)

            print("\n=== B-579: an undecided alert stays in the queue ===")
            _, a, _p = await b.household("Old")
            await b.txn(a, "deposit", 2_000_000, 200)
            await b.txn(a, "withdrawal", 1_900_000, 195)
            _, a, _p = await b.household("Structured")
            await b.txn(a, "deposit", 950_000, 400)
            await b.txn(a, "deposit", 900_000, 398)
            _, a, _p = await b.household("Busy", {"wires_per_year": 2, "third_party_payments": False})
            for days in (96, 100, 104, 108):
                await b.txn(a, "withdrawal", 50_000, days)
            q = await queue()
            check("money in and out 200 days ago is still open", of(q, "Old"), ["in_and_out"])
            check("deposits under the line over a year ago too", of(q, "Structured"), ["under_threshold"])
            check("and payments above the baseline once the counting window has passed", of(q, "Busy"), ["above_baseline"])
            old = next((x["key"] for x in q["alerts"] if x["household"] == "Old"), None)
            if old:
                await ex["ops"].decide_monitoring_alert({"alert_key": old, "decision": "closed", "reason": WHY})
                q = await queue()
                check("decided, an old alert leaves the queue", of(q, "Old"), [])
                cases = await ex["comp"].read_surveillance_cases({})
                check("and stays in the cases as closed", [c["status"] for c in cases["cases"] if c["ref"] == old], ["closed"])
                await refused("it is decided once", ex["comp"].preview_change("decide_monitoring_alert",
                              {"alert_key": old, "decision": "closed", "reason": WHY}), "no such alert")

            print("\n=== E7: recorded money in is read ===")
            _, a, _p = await b.household("Credits")
            await b.credit(a, 950_000, 12)
            await b.credit(a, 900_000, 10)
            _, a, _p = await b.household("Through")
            await b.credit(a, 2_000_000, 20)
            await b.paid(a, 1_900_000, 15)
            _, a, _p = await b.household("Once")
            await b.txn(a, "deposit", 950_000, 8)
            await b.credit(a, 950_000, 8)
            _, a, _p = await b.household("Double")
            await b.txn(a, "deposit", 2_000_000, 20)
            await b.paid(a, 1_000_000, 15)
            _, a, _p = await b.household("Returned")
            await b.credit(a, 2_000_000, 20, returned=True)
            await b.paid(a, 1_900_000, 15)
            q = await queue()
            check("two credits under the cash line are raised", of(q, "Credits"), ["under_threshold"])
            check("a credit paid straight out is raised", of(q, "Through"), ["in_and_out"])
            got = next((x for x in q["alerts"] if x["household"] == "Through"), None)
            check("a payment shown by the request and the book counts once", got and got["figures"]["out"], 1_900_000.0)
            check("half a deposit paid out is not read as all of it", of(q, "Double"), [])
            check("a deposit shown by the credit advice and the book counts once", of(q, "Once"), [])
            got = next((x for x in q["alerts"] if x["household"] == "Returned"), None)
            check("a returned credit stays in view, marked returned", got and [m.get("returned") for m in got["moves"] if m["direction"] == "in"], [True])

            print("\n=== A changed bank, then a payment to it ===")
            _, a, p = await b.household("Changed")
            first = await b.bank(a, p, "HDFC Bank", "1001", 300)
            second = await b.bank(a, p, "Axis Bank", "2002", 20)
            await b.paid(a, 40_000, 25, first)
            q = await queue()
            check("a payment to the first bank raises nothing", of(q, "Changed"), [])
            await b.paid(a, 500_000, 12, second)
            q = await queue()
            check("a payment to the changed bank 8 days after is raised", of(q, "Changed"), ["bank_change_payout"])
            got = next((x for x in q["alerts"] if x["household"] == "Changed"), None)
            check("with the amount, the days and the bank", got and (got["figures"]["amount"], got["figures"]["days_after_change"], got["figures"]["bank"]),
                  (500_000.0, 8, "Axis Bank ending 2002"))
            _, a, p = await b.household("Settled")
            await b.bank(a, p, "HDFC Bank", "1003", 400)
            later = await b.bank(a, p, "Axis Bank", "2004", 200)
            await b.paid(a, 500_000, 100, later)
            _, a, p = await b.household("Unnamed")
            await b.bank(a, p, "HDFC Bank", "1005", 300)
            await b.paid(a, 10_000, 5)
            q = await queue()
            check("100 days after the change raises nothing", of(q, "Settled"), [])
            hid = next(str(h) for h, n in (await txn_monitoring._households(s, firm.id))[1].items() if n == "Unnamed")
            check("a payment naming no registered bank is said to be unread", any(x.startswith("bank_change_payout") for x in q["not_run"].get(hid, [])), True)

            print("\n=== Repeated switches into regular plans ===")
            x, y, z = [await b.fund(n, "Sahyadri Mutual Fund") for n in ("SAH-X", "SAH-Y", "SAH-Z")]
            other = await b.fund("OTH-A", "Konkan Mutual Fund")
            dx, dy = [await b.fund(n, "Sahyadri Mutual Fund", "direct") for n in ("SAH-DX", "SAH-DY")]
            _, a, _p = await b.household("Churned")
            for days, (sold, bought) in zip((250, 150), ((x, y), (y, z))):
                await b.switch(a, sold, bought, days)
            q = await queue()
            check("two switches are under the line of three", of(q, "Churned"), [])
            await b.switch(a, z, x, 40)
            q = await queue()
            check("a third within the year is raised", of(q, "Churned"), ["regular_switches"])
            got = next((v for v in q["alerts"] if v["household"] == "Churned"), None)
            check("with the count and what was bought", got and (got["figures"]["switches"], got["figures"]["amount"], got["figures"]["fund_houses"]),
                  (3, 300_000.0, "Sahyadri Mutual Fund"))
            _, a, _p = await b.household("Direct")
            for days in (250, 150, 40):
                await b.switch(a, dx, dy, days)
            _, a, _p = await b.household("Across")
            for days in (250, 150, 40):
                await b.switch(a, other, x, days)
            _, a, _p = await b.household("Systematic")
            orders = [str(uuid.uuid4()) for _ in range(3)]
            for days, order in zip((250, 150, 40), orders):
                await b.switch(a, x, y, days, lineage={"order_id": order})
            s.add(Sip(firm_id=firm.id, account_id=a.id, instrument_id=y.id, amount=100_000, day_of_month=5, starts_on=b.ago(300),
                      evidence_ref="Signed registration", recorded_by="adv@t", history=[{"order_id": o, "status": "bought"} for o in orders]))
            await s.flush()
            nameless = await b.fund("NIL-A", None)
            _, a, _p = await b.household("Nameless")
            await b.switch(a, x, nameless, 40)
            q = await queue()
            check("direct plans, another fund house and SIP instalments raise nothing", [of(q, n) for n in ("Direct", "Across", "Systematic")], [[], [], []])
            hid = next(str(h) for h, n in (await txn_monitoring._households(s, firm.id))[1].items() if n == "Nameless")
            check("a scheme with no fund house on file is said to be unread", any(v.startswith("regular_switches") for v in q["not_run"].get(hid, [])), True)
            card = {r["label"]: r["value"] for r in (await ex["ops"].preview_change("decide_monitoring_alert",
                    {"alert_key": got["key"], "decision": "closed", "reason": WHY}))["rows"]} if got else {}
            check("the Confirm card names the scenario", card.get("Alert"), "Repeated switches into regular plans")

            print("\n=== Their values ===")
            book = await ex["comp"].read_surveillance_scenarios({})
            rows = {r["key"]: r for r in book["scenarios"]}
            check("listed with the product's values, not calibrated",
                  [(rows[k]["basis"], {v["key"]: v["value"] for v in rows[k]["values"]}) for k in ("bank_change_payout", "regular_switches") if k in rows],
                  [(scenario_book.PRODUCT_DEFAULT, {"window_days": 30}), (scenario_book.PRODUCT_DEFAULT, {"min_switches": 3, "pair_days": 7, "lookback_days": 365})])
            await ex["comp"].propose_scenario_values({"scenario": "bank_change_payout", "values": "window_days=120", "reason": "Tested on the year held: widen it"})
            await ex["comp2"].decide_scenario_values({"scenario": "bank_change_payout", "decision": "approve", "reason": "Agreed on the test"})
            check("approved, the wider window raises the later payment", of(await queue(), "Settled"), ["bank_change_payout"])
            theirs = [r["key"] for r in (await ex["us"].read_surveillance_scenarios({}))["scenarios"]]
            check("another market's book does not list them", [k for k in ("bank_change_payout", "regular_switches") if k in theirs], [])
            await refused("nor tests them", ex["us"].read_surveillance_scenarios({"scenario": "regular_switches", "values": "min_switches=2"}), "market")
    finally:
        await db.dispose()


async def main() -> int:
    await behaviour()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
