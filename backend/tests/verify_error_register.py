"""Prove the error register and error account (B-476). An error is opened by hand or from a settlement break, a NAV-day break or a
reconciliation break by its reference, and opening it resolves no break. Operations records and compliance reviews, never the same person.
Closing needs a root cause. A cost is a document's figure and is otherwise not assessed. A filled order is offset, never reversed. The rate is
errors per ten thousand booked orders and an empty register is not "no errors". A repeating root cause is flagged. Nothing here writes an
order, a holding, a lot or cash.

Runs against a throwaway SQLite database. Prices, orders and documents are invented for the test.

    python -m tests.verify_error_register
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import error_register as route
from app.aurea_core import blotter, error_register as er, firm_time, mf_orders, reconciliation
from app.conduit import execution
from app.core.db import Base, utcnow
from app.core.security import UserRole as R
from app.core.tools import TOOLS, ToolChangeState, tools_for_role, validate_tool_call
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.error_register import ErrorRecord, ErrorStep
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.portfolio import Holding, Instrument, Price, TaxLot, Transaction
from app.models.reconciliation import ReconBreak
from app.models.tenant import Firm
from app.models.trading import Execution, Order
from seed import ai_governance_backfill

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
NAMES = ("read_errors", "record_error", "record_error_step", "review_error")


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except (ExecutorError, er.ErrorRegisterError) as e:
        ok = contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:110]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def user(s, firm, name: str, role) -> User:
    u = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{name}@{firm.slug}.test", full_name=name.title(), role=role, hashed_password="x")
    s.add(u)
    await s.flush()
    return u


async def count(s, model) -> int:
    return (await s.execute(select(func.count()).select_from(model))).scalar_one()


async def the_book(s) -> tuple:
    """Everything the register must never write, as it stands."""
    out = []
    for model, fields in ((Order, ("status", "settlement_status", "quantity", "filled_quantity", "rejected_reason")),
                          (Execution, ("quantity", "price", "settled")), (Holding, ("quantity", "market_value", "cost_basis")),
                          (TaxLot, ("quantity",)), (Transaction, ("amount",)), (Account, ("cash_balance",)),
                          (ReconBreak, ("status", "difference", "history", "resolved_by"))):
        rows = (await s.execute(select(model).order_by(model.id))).scalars().all()
        out.append((model.__name__, [(str(r.id), *(str(getattr(r, f)) for f in fields)) for r in rows]))
    return tuple(out)


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            await run(s)
    finally:
        await db.dispose()
    screens()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


async def run(s) -> None:
    firm = Firm(id=uuid.uuid4(), name="Demo", slug="demo", base_currency="INR", jurisdiction="IN",
                settings={"licences": ["investment_adviser"], "execution": {"fee_bps": 0, "fee_minimum": 0}})
    other = Firm(id=uuid.uuid4(), name="Other", slug="other", base_currency="INR", jurisdiction="IN",
                 settings={"licences": ["investment_adviser"]})
    s.add_all([firm, other])
    await s.flush()
    ops, ops2, comp = await user(s, firm, "ops", R.OPERATIONS), await user(s, firm, "ops2", R.OPERATIONS), await user(s, firm, "comp", R.COMPLIANCE)
    adviser, leader = await user(s, firm, "adviser", R.ADVISER), await user(s, firm, "leader", R.BRANCH_LEADER)
    their_ops, their_comp = await user(s, other, "ops", R.OPERATIONS), await user(s, other, "comp", R.COMPLIANCE)
    home = Household(id=uuid.uuid4(), firm_id=firm.id, name="Demo household")
    s.add(home)
    await s.flush()
    person = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name="Demo person")
    s.add(person)
    await s.flush()
    mandate = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=person.id, name="Demo mandate", mandate_type="advisory",
                      suitability={"capacity_for_loss": "high"}, constraints={})
    s.add(mandate)
    await s.flush()
    accounts = [Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandate.id, name=n, currency="INR", cash_balance=c)
                for n, c in (("Demo account", 100), ("Second account", 100_000))]
    s.add_all(accounts)
    await s.flush()
    account, second = accounts
    today = firm_time.today(firm)

    async def instrument(symbol, tags=None):
        i = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=symbol, name=symbol, asset_class="equity", currency="INR", values_tags=tags or {})
        s.add(i)
        await s.flush()
        s.add(Price(firm_id=firm.id, instrument_id=i.id, as_of=today, close=10, currency="INR", source="test", is_real=True))
        await s.flush()
        return i

    aaa, bbb = await instrument("AAA"), await instrument("BBB")
    regular = await instrument("FUND-REG", {"amfi_code": "000001", "fund_plan": "regular"})
    direct = await instrument("FUND-DIR", {"amfi_code": "000002", "fund_plan": "direct"})

    async def order(inst, side="buy", *, acct=None, status="filled", settled="settled", days_ago=0, minutes=0, quantity=5):
        o = Order(firm_id=firm.id, account_id=(acct or second).id, instrument_id=inst.id, mandate_id=mandate.id, side=side, status=status,
                  settlement_status=settled, quantity=quantity, filled_quantity=quantity if status == "filled" else 0, avg_fill_price=10,
                  history=[], lineage={}, created_at=utcnow() - timedelta(days=days_ago) + timedelta(minutes=minutes))
        s.add(o)
        await s.flush()
        return o

    # -- what is on file before the register is touched ---------------------------------------------------
    done = await execution.execute_order_set(s, firm=firm, mandate_id=mandate.id, actor="adviser", order_set=[{
        "account_id": str(account.id), "instrument_id": str(aaa.id), "side": "buy", "quantity": 1000, "symbol": "AAA", "reason": "Test"}])
    broken = await s.get(Order, uuid.UUID((done["placed"] or done["failed"])[0]["order_id"]))
    await s.refresh(broken)
    broken_ref = blotter.confirmation(broken, firm_time.today(firm, broken.created_at))
    monday = today - timedelta(days=today.weekday() + 7)
    nav_order = await order(direct, days_ago=(today - monday).days)
    on_rule = await order(direct, days_ago=(today - monday).days, minutes=1)
    for o, reported in ((nav_order, monday + timedelta(days=1)), (on_rule, monday)):
        await mf_orders.record(s, firm, R.OPERATIONS, by="ops", order_id=o.id, rail="bse_star_mf", rta="cams", cutoff_rule="standard",
                               order_on=monday, order_time="10:00", funds_realised_on=monday, nav_date_reported=reported,
                               document="Rail confirmation, test file")
    s.add(Holding(firm_id=firm.id, account_id=account.id, instrument_id=bbb.id, quantity=100, market_value=1000, cost_basis=900))
    await s.flush()
    await reconciliation.import_statement(s, firm.id, account_id=account.id, as_of=today, positions=[{"symbol": "BBB", "quantity": 90}],
                                          source_document="Custodian statement, test file", imported_by="ops")
    recon = (await s.execute(select(ReconBreak))).scalars().one()
    wrong = await order(regular, days_ago=3)                                  # a regular plan bought for a direct one
    offset = await order(regular, "sell", days_ago=2)
    offset2 = await order(regular, "sell", days_ago=2, minutes=1)
    replacement = await order(direct, days_ago=2, minutes=2)
    same_side = await order(regular, days_ago=1)
    elsewhere = await order(regular, "sell", acct=account, days_ago=1)
    other_fund = await order(direct, "sell", days_ago=1)
    earlier = await order(regular, "sell", days_ago=9)
    dead = await order(regular, "sell", status="rejected", settled="unsettled", days_ago=1)
    await order(aaa, days_ago=500)                                            # booked, outside a year
    await order(aaa, settled="unsettled")                                     # filled and not booked
    booked_in_window = 10     # nav_order, on_rule, wrong, offset, offset2, replacement, same_side, elsewhere, other_fund, earlier
    before = await the_book(s)

    def ex(u, role=None, f=firm):
        return ToolExecutors(s, u.id, role or u.role, f.id)

    o_, c_ = ex(ops), ex(comp)

    async def card(executor, tool, inputs) -> dict:
        return {r["label"]: r["value"] for r in (await executor.preview_change(tool, inputs))["rows"]}

    def one(result) -> dict:
        return result["errors"][0]

    async def read(ref) -> dict:
        return one(await o_.read_errors({"reference": ref}))

    print("\n=== An empty register ===")
    got = await o_.read_errors({})
    check("no error on file is not 'no errors'", (got["empty"], got["message"]), (er.EMPTY, er.EMPTY))
    check("the rate is not assessed, not nil", (got["rate"]["per_ten_thousand"], got["rate"]["state"], "does not mean" in got["rate"]["why"]),
          (None, "not_assessed", True))
    check("and the error account is not assessed", (got["account"]["net"], got["account"]["cost"]), (None, None))

    print("\n=== Who holds the tools ===")
    check("reading changes nothing; the rest stop for a Confirm",
          [TOOLS[n].change_state for n in NAMES], [ToolChangeState.NO] + [ToolChangeState.PAUSE_FOR_CONFIRMATION] * 3)
    check("a client holds none of them", [n for n in NAMES if n in tools_for_role(R.CLIENT)], [])
    check("operations records", sorted(r.value for r in TOOLS["record_error"].roles_required | TOOLS["record_error_step"].roles_required),
          ["operations"])
    check("compliance reviews", sorted(r.value for r in TOOLS["review_error"].roles_required), ["compliance"])
    check("readers", sorted(r.value for r in TOOLS["read_errors"].roles_required),
          ["admin", "branch_leader", "compliance", "operations", "portfolio_team"])
    check("an adviser and an administrator may not record",
          [validate_tool_call(r, "record_error", {"error_class": "other", "summary": "x"})[0] for r in (R.ADVISER, R.ADMIN)], [False, False])
    manual = {"error_class": "other", "summary": "A statement of what happened, for the test."}
    for role in (R.ADVISER, R.COMPLIANCE, R.ADMIN, R.CLIENT):
        await refused(f"the module refuses {role.value} recording", er.record_error(s, firm, role, by="x", **manual), "operations")
    await refused("and an adviser reading", ex(adviser).read_errors({}), "read by operations")
    dependency = route.ReaderDep.dependency
    for role in (R.ADVISER, R.PARAPLANNER, R.CLIENT, R.RESEARCH_CIO):
        try:
            await dependency(user=User(role=role))
            check(f"the route refuses {role.value}", "let in", "403")
        except HTTPException as e:
            check(f"the route refuses {role.value}", str(e.status_code), "403")
    check("the route answers a branch leader, who records and reviews nothing",
          [(r := await route.register(days=365, user=leader, firm=firm, session=s))["can_record"], r["can_review"]], [False, False])

    print("\n=== Opened from a settlement break, by its confirmation ===")
    terms = {"error_class": "other", "summary": "The order was sent without the cash for it.", "break_reference": broken_ref}
    shown = await card(o_, "record_error", terms)
    check("the card names the break and the order", (shown["Opened from"], "settlement break" in shown["Order in error"], shown["Client"]),
          (f"Settlement break {broken_ref}", True, "Demo household"))
    check("and says it resolves nothing", shown["The break"].startswith("Stays where it is"), True)
    check("showing it writes nothing", (await count(s, ErrorRecord), await count(s, ErrorStep)), (0, 0))
    result = await o_.record_error(terms)
    first = result["recorded"]
    e = await read(first)
    check("numbered by the firm's year", first, f"ERR-{today.year}-0001")
    check("the break, the day and the client come from the record", (e["source"]["kind"], e["occurred_on"], e["household"]),
          ("settlement_break", firm_time.today(firm, broken.created_at).isoformat(), "Demo household"))
    check("the order is linked as the one in error", [(o["role"], o["order_id"], o["state"]) for o in e["orders"]],
          [("in_error", str(broken.id), "settlement break")])
    check("found the same day, worked from the dates", (e["found"], e["days_to_find"]), ("same_day", 0))
    check("the break is still open", e["source"]["open"], True)
    check("the blotter still reads it as a break", (await blotter.for_firm(s, firm.id))["summary"]["settlement_breaks"], 1)
    check("the message says the break is not resolved", "not resolved" in result["message"], True)
    check("a new error is open, with no root cause and its cost not assessed",
          (e["status"], e["root_cause"], e["cost"]["state"], e["cost"]["net"]), ("open", None, "not_assessed", None))
    await refused("the same break is not opened twice", o_.record_error(terms), f"{first} is already")
    await refused("nor by the order's id", o_.preview_change("record_error", {**terms, "break_reference": str(broken.id)}), "already")

    print("\n=== From a NAV-day break and a reconciliation break ===")
    nav = await o_.record_error({"error_class": "missed_cut_off", "summary": "The NAV day allotted was a day late.",
                                 "break_reference": str(nav_order.id), "found_on": today.isoformat()})
    e = await read(nav["recorded"])
    check("a NAV-day break by the order's id", (e["source"]["kind"], e["source"]["open"], e["occurred_on"]),
          ("nav_break", True, monday.isoformat()))
    check("with what the break showed", (e["source"]["evidence"]["nav_expected"], e["source"]["evidence"]["nav_reported"]),
          (monday.isoformat(), (monday + timedelta(days=1)).isoformat()))
    check("found days later", (e["found"], e["days_to_find"]), ("later", (today - monday).days))
    await refused("a NAV day that matches the rule is no break",
                  o_.record_error({**manual, "break_reference": str(on_rule.id), "break_kind": "nav_break"}), "does not differ")
    await refused("an order that is no break", o_.record_error({**manual, "break_reference": str(wrong.id)}), "no break")
    await refused("an order that is not a settlement break",
                  o_.record_error({**manual, "break_reference": str(wrong.id), "break_kind": "settlement_break"}), "not a settlement break")
    rec = await o_.record_error({"error_class": "duplicate", "summary": "Units on the book that the custodian does not show.",
                                 "break_reference": str(recon.id)})
    e = await read(rec["recorded"])
    check("a reconciliation break by its id", (e["source"]["kind"], e["source"]["evidence"]["difference"], e["source"]["now"]),
          ("recon_break", -10.0, "break open"))
    check("the day it happened is not on the break, so it is not assessed", (e["occurred_on"], e["found"]), (None, "not_assessed"))
    check("the reconciliation break is where it was", (str(recon.status), recon.resolved_by), ("open", None))
    await refused("an unknown reference", o_.record_error({**manual, "break_reference": str(uuid.uuid4())}), "not found")
    await refused("a break kind that is none", o_.record_error({**manual, "break_reference": str(recon.id), "break_kind": "cash"}), "kind of break")

    print("\n=== By hand ===")
    await refused("a class that is none", o_.record_error({**manual, "error_class": "typo"}), "class of error")
    await refused("no account of what happened", o_.record_error({**manual, "summary": "bad"}), "what happened")
    await refused("found in the future", o_.record_error({**manual, "found_on": (today + timedelta(days=1)).isoformat()}), "future")
    await refused("happened after it was found",
                  o_.record_error({**manual, "occurred_on": today.isoformat(), "found_on": (today - timedelta(days=1)).isoformat()}), "after that")
    plan = (await o_.record_error({"error_class": "wrong_plan", "summary": "The regular plan was bought where the direct plan was meant.",
                                   "order_reference": str(wrong.id), "occurred_on": (today - timedelta(days=3)).isoformat()}))["recorded"]
    e = await read(plan)
    check("a wrong plan, with its order and client", (e["class_label"], [o["symbol"] for o in e["orders"]], e["household"], e["source"]),
          ("Wrong plan", ["FUND-REG"], "Demo household", None))

    print("\n=== Another firm sees and touches none of it ===")
    theirs = ex(their_ops, f=other)
    check("their register is empty", (await theirs.read_errors({}))["counts"]["total"], 0)
    await refused("nor reads one by reference", theirs.read_errors({"reference": plan}), "not on the register")
    await refused("nor opens from our settlement break", theirs.record_error({**manual, "break_reference": str(broken.id)}), "not found")
    await refused("nor from our reconciliation break",
                  theirs.record_error({**manual, "break_reference": str(recon.id), "break_kind": "recon_break"}), "not found")
    await refused("nor links our order", theirs.record_error({**manual, "order_reference": str(wrong.id)}), "not found")
    await refused("nor our household", theirs.record_error({**manual, "household_id": str(home.id)}), "not this firm")
    await refused("nor adds a step", theirs.record_error_step({"error": plan, "kind": "note", "note": "Something that was done."}), "not on the register")
    await refused("nor reviews", ex(their_comp, f=other).review_error({"error": plan, "outcome": "closed", "note": "Looked at and closed."}),
                  "not on the register")

    print("\n=== Closing needs a root cause and another reviewer ===")
    close = {"error": plan, "outcome": "closed", "note": "Read the order, the offset and the instruction."}
    await refused("no root cause, no card", c_.preview_change("review_error", close), "root cause")
    await refused("no root cause, no closing", c_.review_error(close), "root cause")
    await refused("operations does not review", o_.review_error(close), "compliance")
    await refused("compliance does not record steps", c_.record_error_step({"error": plan, "kind": "note", "note": "Something that was done."}),
                  "operations records")
    step = {"error": plan, "kind": "root_cause", "root_cause": "reference_data", "note": "The scheme master listed the wrong plan first."}
    await refused("a cause that is none", o_.record_error_step({**step, "root_cause": "bad_luck"}), "root cause is one of")
    await refused("a cause with no words", o_.record_error_step({**step, "note": ""}), "what led to it")
    shown = await card(o_, "record_error_step", step)
    check("the step's card", (shown["Step"], shown["Root cause"], shown["Writes"].startswith("The register only")),
          ("Root cause", "Scheme, plan or folio data wrong", True))
    await ex(ops2).record_error_step(step)
    check("with a cause it awaits review", (await read(plan))["status"], "awaiting_review")
    await refused("the recorder cannot review it, whatever role they hold by then",
                  ex(ops, R.COMPLIANCE).review_error(close), "someone else")
    await refused("nor can the person who added a step", ex(ops2, R.COMPLIANCE).review_error(close), "someone else")
    shown = await card(c_, "review_error", close)
    check("the review card shows the cause, the cost and the orders", (shown["Root cause"].startswith("Scheme, plan"), shown["Cost"],
          "In error: Buy 5 FUND-REG" in shown["Linked orders"]), (True, "Not assessed: no document", True))
    check("showing it closes nothing", (await read(plan))["status"], "awaiting_review")
    await c_.review_error(close)
    e = await read(plan)
    check("compliance closed it", (e["status"], e["review"]["by"], e["recorded_by"]), ("closed", comp.email, ops.email))
    await refused("closed once only", c_.review_error(close), "already closed")
    await refused("nothing is added to a closed error", o_.record_error_step({"error": plan, "kind": "note", "note": "Something more was done."}),
                  "reopens")
    await c_.review_error({"error": plan, "outcome": "reopened", "note": "The cost document has arrived."})
    check("reopened, it is open", (await read(plan))["status"], "open")
    await refused("only a closed one is reopened", c_.review_error({"error": plan, "outcome": "reopened", "note": "Reopen it once more."}),
                  "nothing to reopen")

    print("\n=== A filled order is offset, never reversed ===")
    link = {"error": plan, "kind": "order", "order_role": "offset", "order_reference": str(offset.id)}
    await refused("an offset needs an order in error", o_.record_error_step({**link, "error": rec["recorded"]}), "order in error first")
    for label, wrong_one in (("the same side", same_side), ("another account", elsewhere), ("another instrument", other_fund),
                             ("one placed before the error", earlier)):
        await refused(f"{label} offsets nothing", o_.record_error_step({**link, "order_reference": str(wrong_one.id)}), "opposite side")
    await refused("a rejected order offsets nothing", o_.record_error_step({**link, "order_reference": str(dead.id)}), "rejected")
    shown = await card(o_, "record_error_step", link)
    check("the card names the offset", (shown["Linked as"], "Sell 5 FUND-REG" in shown["Order"]), ("Offset", True))
    await o_.record_error_step({**link, "order_reference": blotter.confirmation(offset, firm_time.today(firm, offset.created_at))})
    await o_.record_error_step({**link, "order_role": "replacement", "order_reference": str(replacement.id)})
    e = await read(plan)
    check("offset and replacement linked, by confirmation or id", sorted((o["role"], o["side"], o["symbol"]) for o in e["orders"]),
          [("in_error", "buy", "FUND-REG"), ("offset", "sell", "FUND-REG"), ("replacement", "buy", "FUND-DIR")])
    await refused("not linked twice", o_.record_error_step(link), "already linked")
    dup = (await o_.record_error({"error_class": "duplicate", "summary": "The same purchase went out a second time.",
                                  "order_reference": str(wrong.id)}))["recorded"]
    await refused("one order offsets one error", o_.record_error_step({**link, "error": dup}), f"already offsets {plan}")
    await o_.record_error_step({**link, "error": dup, "order_reference": str(offset2.id)})

    print("\n=== A cost is a document's figure ===")
    cost = {"error": plan, "kind": "cost", "amount": "1,250.50", "document": "Error account voucher EA-1, test file"}
    await refused("no document, no cost", o_.record_error_step({**cost, "document": ""}), "not assessed")
    check("it still reads not assessed", ((await read(plan))["cost"]["state"], (await read(plan))["cost"]["net"]), ("not_assessed", None))
    await refused("no amount", o_.record_error_step({"error": plan, "kind": "cost", "document": cost["document"]}), "amount")
    await refused("a negative amount", o_.record_error_step({**cost, "amount": -1}), "nil or more")
    await refused("not a number", o_.record_error_step({**cost, "amount": "NaN"}), "nil or more")
    await refused("more than paise", o_.record_error_step({**cost, "amount": "1.005"}), "two decimal")
    shown = await card(o_, "record_error_step", cost)
    check("the card shows the figure in rupees and its document", (shown["Amount"], shown["Document"]), ("₹1,250.50", cost["document"]))
    await o_.record_error_step(cost)
    await refused("the same line twice", o_.record_error_step(cost), "already on the error")
    await o_.record_error_step({"error": plan, "kind": "cost", "cost_kind": "recovery", "amount": 250, "document": "Fund house credit note, test file"})
    e = await read(plan)
    check("charged, recovered and net", (e["cost"]["state"], e["cost"]["cost"], e["cost"]["recovery"], e["cost"]["net"]),
          ("recorded", 1250.5, 250.0, 1000.5))
    account_ = (await o_.read_errors({}))["account"]
    check("the error account, with the rest not assessed",
          (account_["net"], account_["errors_with_cost"], account_["errors_not_assessed"]), (1000.5, 1, 4))
    recovery = e["cost"]["lines"][1]["number"]
    await refused("a withdrawal says why", o_.record_error_step({"error": plan, "kind": "withdraw", "step_number": recovery}), "why")
    await o_.record_error_step({"error": plan, "kind": "withdraw", "step_number": recovery, "note": "Credit note was for another folio."})
    e = await read(plan)
    check("withdrawn from the figure and kept on record",
          (e["cost"]["net"], [x["withdrawn"] for x in e["steps"] if x["number"] == recovery]), (1250.5, [True]))
    await refused("withdrawn once", o_.record_error_step({"error": plan, "kind": "withdraw", "step_number": recovery, "note": "Once more again."}),
                  "standing")
    await c_.review_error({"error": plan, "outcome": "returned", "note": "Say what was changed so it cannot recur."})
    check("returned to operations", (await read(plan))["status"], "returned")
    await o_.record_error_step({"error": plan, "kind": "note", "note": "The scheme master now lists the direct plan alone."})
    check("back for review once something is added", (await read(plan))["status"], "awaiting_review")
    await c_.review_error(close)

    print("\n=== A repeating root cause is flagged ===")
    check("one error with a cause is no repeat", (await o_.read_errors({}))["repeats"], [])
    await o_.record_error_step({"error": dup, "kind": "root_cause", "root_cause": "reference_data", "note": "The folio on file was stale."})
    got = await o_.read_errors({})
    check("two with one cause are", [(x["root_cause"], x["count"], x["references"]) for x in got["repeats"]],
          [("reference_data", 2, sorted([plan, dup]))])
    check("and each says so", sorted(x["reference"] for x in got["errors"] if x["repeat"]), sorted([plan, dup]))
    check("the conversation is told", "Repeating root causes" in got["message"], True)
    for ref in (first, nav["recorded"]):
        await o_.record_error_step({"error": ref, "kind": "root_cause", "root_cause": "other", "note": "Something nobody coded yet."})
    check("'another cause' twice is no repeat", [x["root_cause"] for x in (await o_.read_errors({}))["repeats"]], ["reference_data"])
    number = (await read(dup))["root_cause"]["number"]
    await o_.record_error_step({"error": dup, "kind": "root_cause", "root_cause": "instruction_capture", "note": "It was keyed in twice."})
    check("a later cause stands over the earlier", ((await read(dup))["root_cause"]["code"], (await o_.read_errors({}))["repeats"]),
          ("instruction_capture", []))
    await o_.record_error_step({"error": dup, "kind": "withdraw", "step_number": (await read(dup))["root_cause"]["number"],
                                "note": "The log shows otherwise."})
    check("withdrawing it brings the earlier back", ((await read(dup))["root_cause"]["number"], len((await o_.read_errors({}))["repeats"])),
          (number, 1))

    print("\n=== Errors per ten thousand booked orders ===")
    got = await o_.read_errors({})
    r = got["rate"]
    check("booked orders in the window, no break, no unbooked fill, nothing older", r["booked_orders"], booked_in_window)
    check("five errors against them", (r["errors"], r["per_ten_thousand"], r["state"]),
          (5, round(5 / booked_in_window * 10000, 2), "assessed"))
    check("a longer window counts the older order", (await o_.read_errors({"days": 600}))["rate"]["booked_orders"], booked_in_window + 1)
    short = (await o_.read_errors({"days": 1}))["rate"]
    check("a one-day window counts today's booked orders alone", short["booked_orders"], 0)
    check("and with none, the rate is not assessed", (short["per_ten_thousand"], short["why"]), (None, "no booked order in the window"))
    check("same day, later and not assessed", [got["counts"][f"found_{k}"] for k in ("same_day", "later", "not_assessed")], [1, 2, 2])
    empty = await er.rate(s, firm, [], 365, today)
    check("orders booked and no error on file is not a nil rate", (empty["booked_orders"], empty["per_ten_thousand"]), (booked_in_window, None))

    print("\n=== Not an error ===")
    nae = {"error": rec["recorded"], "outcome": "not_an_error", "note": "A custodian timing difference, not an error."}
    await o_.record_error_step({"error": rec["recorded"], "kind": "cost", "amount": 0, "document": "Voucher showing nil, test file"})
    await refused("not with a cost on it", c_.review_error(nae), "cost line")
    line = (await read(rec["recorded"]))["cost"]["lines"][0]["number"]
    await o_.record_error_step({"error": rec["recorded"], "kind": "withdraw", "step_number": line, "note": "No cost arose."})
    await c_.review_error(nae)
    got = await o_.read_errors({})
    check("kept on the register, left out of the rate", (got["counts"]["total"], got["counts"]["not_an_error"], got["rate"]["errors"]), (5, 1, 4))
    check("its break is still open", (str(recon.status), (await read(rec["recorded"]))["source"]["open"]), ("open", True))
    again = await o_.record_error({**manual, "break_reference": str(recon.id)})
    check("and that break may be opened again", again["recorded"], f"ERR-{today.year}-0006")

    print("\n=== Nothing on the book was written ===")
    check("orders, fills, holdings, lots, transactions, cash and breaks are as they were", await the_book(s) == before, True)
    types = [x.event_type for x in (await s.execute(select(LedgerEntry).where(LedgerEntry.firm_id == firm.id,
             LedgerEntry.event_type.like("error_%")))).scalars().all()]
    check("each opening and review is on the ledger", (types.count("error_recorded"), types.count("error_reviewed")), (6, 5))
    steps = await count(s, ErrorStep)
    opened_with_order = (await s.execute(select(func.count()).select_from(ErrorStep).where(ErrorStep.number == 1, ErrorStep.kind == "order"))).scalar_one()
    check("every step beyond an opening order has its entry", types.count("error_step_recorded") + types.count("error_reviewed") + opened_with_order,
          steps)

    print("\n=== A break that clears later leaves the error as it was ===")
    await mf_orders.record(s, firm, R.OPERATIONS, by="ops", order_id=nav_order.id, rail="bse_star_mf", rta="cams", cutoff_rule="standard",
                           order_on=monday, order_time="10:00", funds_realised_on=monday, nav_date_reported=monday,
                           document="Corrected confirmation, test file", reason="The registrar corrected the day")
    e = await read(nav["recorded"])
    check("the register says the break no longer shows", (e["source"]["open"], e["source"]["now"]), (False, "break no longer shows"))
    check("the error stays, with what the break showed when opened", (e["status"], e["source"]["evidence"]["nav_reported"]),
          ("awaiting_review", (monday + timedelta(days=1)).isoformat()))

    print("\n=== The page, the pane and the inventory ===")
    check("the pane opens for operations", (await o_.open_view({"view": "errors"}))["view"], "/studio/errors")
    await refused("and not for an adviser", ex(adviser).open_view({"view": "errors"}), "")
    check("the route gives the same register", (await route.register(days=365, user=ops, firm=firm, session=s))["counts"],
          (await o_.read_errors({}))["counts"])
    await ai_governance_backfill.seed_firm(s, firm)
    check("the four tools are on the AI inventory", {k for k, *_ in ai_governance_backfill._TOOLS} >= set(NAMES), True)


def screens() -> None:
    print("\n=== Wired to the conversation and the menu ===")
    front = ROOT / "frontend"
    renderer = (front / "app/workspace/components/artifacts/ArtifactRenderer.tsx").read_text(encoding="utf-8")
    panes = (front / "lib/paneViews.ts").read_text(encoding="utf-8")
    check("each tool has its card and its pane", [(f'case "{n}":' in renderer, f'case "{n}":' in panes) for n in NAMES], [(True, True)] * 4)
    nav = (front / "lib/nav.ts").read_text(encoding="utf-8")
    money = nav[nav.index('key: "money"'):nav.index('key: "insights"')]
    check("the page joins Money & trades", '"/studio/errors"' in money, True)
    check("the page exists", (front / "app/(app)/studio/errors/page.tsx").exists(), True)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
