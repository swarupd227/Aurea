"""Prove the transaction register (B-466). A person records each submission and its answer from a document, a rejected fund purchase with no
NAV day included. Rejects are per hundred submitted, by cause, month by month; a month with nothing is "not assessed". Straight-through is
confirmed with no recorded manual touch and not sent again, out of those answered. Fund orders with a registrar's confirmation on file are
read, not typed again; settlement, NAV day, errors and SIP failures are read from their own modules. No PAN or Aadhaar is kept, nothing
writes an order, holding or cash, and the India onboarding scoreboard reads the register once, counting no order twice.

Runs against a throwaway SQLite database on a fixed firm calendar. Prices, orders and documents are invented for the test.

    python -m tests.verify_txn_register
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import txn_register as route
from app.aurea_core import error_register, firm_time, india_scoreboard, mf_orders, txn_register as tr
from app.core.db import Base
from app.core.security import UserRole as R
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.india_batch_c import MfOrderRecord
from app.models.portfolio import Holding, Instrument, Price, TaxLot, Transaction
from app.models.sip import Sip
from app.models.tenant import Firm
from app.models.trading import Execution, Order
from app.models.txn_register import TxnStep, TxnSubmission
from seed import ai_governance_backfill, india_demo, india_txn_register

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
NAMES = ("read_transaction_register", "record_transaction_step")
TODAY = date(2027, 6, 16)          # a Wednesday, held still so months and days are the ones named below
_real_today = firm_time.today
firm_time.today = lambda firm, now=None: _real_today(firm, now) if now is not None else TODAY


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except (ExecutorError, tr.TxnRegisterError, HTTPException) as e:
        ok = contains.lower() in str(getattr(e, "detail", e)).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:120]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def user(s, firm, name: str, role) -> User:
    u = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{name}@{firm.slug}.test", full_name=name.title(), role=role, hashed_password="x")
    s.add(u)
    await s.flush()
    return u


async def count(s, model, *where) -> int:
    return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


async def the_book(s) -> tuple:
    """Everything the register must never write, as it stands."""
    out = []
    for model, fields in ((Order, ("status", "settlement_status", "quantity", "filled_quantity", "rejected_reason", "history")),
                          (Execution, ("quantity", "price", "settled")), (Holding, ("quantity", "market_value", "cost_basis")),
                          (TaxLot, ("quantity",)), (Transaction, ("amount",)), (Account, ("cash_balance",))):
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
        async with Session() as s:
            await demonstration(s)
    finally:
        await db.dispose()
    screens()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


async def run(s) -> None:
    firm = Firm(id=uuid.uuid4(), name="Demo", slug="demo", base_currency="INR", jurisdiction="IN",
                settings={"licences": ["investment_adviser"]})
    other = Firm(id=uuid.uuid4(), name="Other", slug="other", base_currency="INR", jurisdiction="IN",
                 settings={"licences": ["investment_adviser"]})
    nz = Firm(id=uuid.uuid4(), name="Kiwi", slug="kiwi", base_currency="NZD", jurisdiction="NZ", settings={})
    s.add_all([firm, other, nz])
    await s.flush()
    ops, comp, adviser = (await user(s, firm, "ops", R.OPERATIONS), await user(s, firm, "comp", R.COMPLIANCE),
                          await user(s, firm, "adviser", R.ADVISER))
    their_ops, nz_ops = await user(s, other, "ops", R.OPERATIONS), await user(s, nz, "ops", R.OPERATIONS)

    async def household(f, name):
        h = Household(id=uuid.uuid4(), firm_id=f.id, name=name)
        s.add(h)
        await s.flush()
        p = Person(id=uuid.uuid4(), firm_id=f.id, household_id=h.id, full_name=f"{name} person")
        s.add(p)
        await s.flush()
        m = Mandate(id=uuid.uuid4(), firm_id=f.id, person_id=p.id, name=f"{name} mandate", mandate_type="advisory", suitability={}, constraints={})
        s.add(m)
        await s.flush()
        a = Account(id=uuid.uuid4(), firm_id=f.id, mandate_id=m.id, name=f"{name} account", currency="INR", cash_balance=1000)
        s.add(a)
        await s.flush()
        return h, a, m

    home, account, mandate = await household(firm, "First")
    second, account2, _ = await household(firm, "Second")
    theirs, _, _ = await household(other, "Theirs")

    async def instrument(symbol, tags=None):
        i = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=symbol, name=symbol, asset_class="equity", currency="INR", values_tags=tags or {})
        s.add(i)
        await s.flush()
        s.add(Price(firm_id=firm.id, instrument_id=i.id, as_of=TODAY, close=10, currency="INR", source="test", is_real=True))
        await s.flush()
        return i

    share = await instrument("AAA")
    fund = await instrument("FUND-DIR", {"amfi_code": "000002", "fund_plan": "direct"})
    minute = [0]

    async def order(inst, day: date, side="buy", *, status="filled", settled="settled", acct=None):
        minute[0] += 1
        o = Order(firm_id=firm.id, account_id=(acct or account).id, instrument_id=inst.id, mandate_id=mandate.id, side=side, status=status,
                  settlement_status=settled, quantity=5, filled_quantity=5 if status == "filled" else 0, avg_fill_price=10, history=[],
                  lineage={}, created_at=datetime(day.year, day.month, day.day, 6, minute[0], tzinfo=timezone.utc))
        s.add(o)
        await s.flush()
        return o

    d7 = date(2027, 6, 7)
    on_rule = await order(fund, d7)
    late_nav = await order(fund, d7)
    waiting_order = await order(fund, date(2027, 6, 9))
    bare = await order(fund, date(2027, 6, 8))
    broken = await order(share, date(2027, 6, 9), settled="failed")
    draft = await order(share, date(2027, 6, 9), status="draft", settled="unsettled")
    blotter_rejected = await order(share, date(2027, 6, 10), status="rejected", settled="unsettled")
    others_order = await order(share, date(2027, 6, 10), "sell", acct=account2)

    def ex(u, f=firm):
        return ToolExecutors(s, u.id, u.role, f.id)

    o_, c_, a_ = ex(ops), ex(comp), ex(adviser)

    async def card(inputs, who=None) -> dict:
        return {r["label"]: r["value"] for r in (await (who or o_).preview_change("record_transaction_step", inputs))["rows"]}

    async def do(inputs, who=None):
        return await (who or o_).record_transaction_step(dict(inputs))

    async def read(inputs=None, who=None):
        return await (who or o_).read_transaction_register(inputs or {})

    async def submit(kind, day, doc, rail="bse_star_mf", **more) -> str:
        got = await do({"step": "submitted", "kind": kind, "rail": rail, "day": day, "document": doc,
                        **({} if more.get("order_reference") or more.get("resubmits") else {"household_id": str(home.id)}), **more})
        return got["recorded"].split(":")[0]

    async def answer(ref, outcome, day, **more):
        return await do({"step": outcome, "submission": ref, "day": day, "document": f"Answer for {ref}, test file", **more})

    def entry(result, ref=None, order=None):
        for i in result["items"]:
            if (ref and i["reference"] == ref) or (order and i["order"] and i["order"]["order_id"] == str(order.id)):
                return i
        return None

    def month(result, key):
        return next(m for m in result["months"] if m["month"] == key)

    async def scoreboard():
        return await india_scoreboard.rejects(s, firm, [], [])

    print("\n=== An empty register ===")
    book = await the_book(s)
    board_before = await scoreboard()
    got = await read()
    check("nothing on file is said, not read as nil", (got["empty"], got["message"]), (tr.EMPTY, tr.EMPTY))
    t = got["totals"]
    check("both rates are not assessed", (t["submitted"], t["rejects_per_hundred"], t["stp_pct"], t["state"]), (0, None, None, "not_assessed"))
    check("six months, each not assessed", (len(got["months"]), {m["state"] for m in got["months"]}), (6, {"not_assessed"}))
    check("blotter orders with nothing recorded are listed, a draft left out",
          (got["not_recorded"]["count"], str(draft.id) in {o["order_id"] for o in got["not_recorded"]["orders"]}), (7, False))

    print("\n=== A rejected fund purchase, with no NAV day ===")
    sent = {"step": "submitted", "kind": "purchase", "rail": "bse_star_mf", "day": "2027-06-02", "household_id": str(home.id),
            "folio_or_demat": "TEST-1234/01", "document": "Rail acknowledgement 1, test file"}
    rows = await card(sent)
    check("the card names the submission", (rows["Reference"], rows["Transaction"], rows["Client"], rows["Submitted"]),
          ("TXN-2027-0001 (new)", "Purchase by BSE StAR MF", "First", "Wednesday 2 June 2027"))
    check("the card writes nothing", (await count(s, TxnSubmission), await count(s, TxnStep)), (0, 0))
    first = (await do(sent))["recorded"].split(":")[0]
    await refused("confirmed once: the same document is not added again", do(sent), "already on the register")
    no = {"step": "rejected", "submission": first, "day": "2027-06-03", "cause": "kyc", "note": "KYC on hold", "document": "Rail rejection 1, test file"}
    rows = await card(no)
    check("the rejection's card names the cause, the words and the document", (rows["Cause"], rows["Note"], rows["Document"], rows["Day"]),
          ("KYC status", "KYC on hold", "Rail rejection 1, test file", "Thursday 3 June 2027"))
    await refused("a rejection needs its cause", do({**no, "cause": ""}), "cause")
    await refused("an unknown cause is refused", do({**no, "cause": "mood"}), "cause")
    await refused("another cause needs the rail's words", do({**no, "cause": "other", "note": ""}), "words")
    await refused("an answer needs its document", do({**no, "document": ""}), "filed")
    await refused("and its day", do({**no, "day": ""}), "day of the answer")
    await refused("not before it was submitted", do({**no, "day": "2027-06-01"}), "before that")
    await refused("not ahead of today", do({**no, "day": "2027-06-17"}), "ahead of today")
    await refused("a confirmation has no cause", do({**no, "step": "confirmed"}), "no cause")
    done = await do(no)
    e = done["items"][0]
    check("recorded as rejected with no order and no NAV day", (e["state"], e["cause"], e["order"], e["reason"], await count(s, MfOrderRecord)),
          ("rejected", "kyc", None, "KYC on hold", 0))
    check("not straight through", e["straight_through"], False)
    await refused("answered once", do(no), "already reads rejected")
    await refused("nor confirmed over it", do({**no, "step": "confirmed", "cause": ""}), "already reads rejected")
    check("each step reads back with who recorded it", [(x["number"], x["kind"], x["by"]) for x in e["steps"]], [(1, "rejected", ops.email)])

    print("\n=== Rejects per hundred submitted ===")
    ok1 = await submit("redemption", "2027-06-04", "Rail acknowledgement 2, test file", folio_or_demat="TEST-1234/01")
    ok2 = await submit("nominee_change", "2027-06-04", "Registrar acknowledgement 3, test file", "cams")
    wait = await submit("swp", "2027-06-10", "Registrar acknowledgement 4, test file", "kfintech")
    await answer(ok1, "confirmed", "2027-06-07")
    await answer(ok2, "confirmed", "2027-06-09")
    got = await read()
    june = month(got, "2027-06")
    check("one reject in four submitted is 25 per hundred, waiting ones included", (june["submitted"], june["rejected"], june["waiting"],
          june["rejects_per_hundred"]), (4, 1, 1, 25.0))
    check("straight-through is out of those answered", (june["answered"], june["straight_through"], june["stp_pct"]), (3, 2, 66.7))
    check("the conversation says both", ("25 rejects per hundred submitted" in got["message"], "Straight-through 66.7% (2 of 3 answered)" in got["message"]),
          (True, True))
    check("days waiting are counted", entry(got, wait)["waiting_days"], 6)

    print("\n=== A manual touch lowers the straight-through rate ===")
    touch = {"step": "touch", "submission": ok1, "touch": "follow_up", "day": "2027-06-05", "note": "Rang the registrar"}
    check("the touch's card classifies it", (await card(touch))["Touch"], "Rail or registrar chased")
    await refused("a touch is classified", do({**touch, "touch": ""}), "classify")
    await refused("another touch says what was done", do({**touch, "touch": "other", "note": ""}), "what was done")
    await do(touch)
    got = await read()
    check("one touch: 1 of 3 straight through", (got["totals"]["stp_pct"], got["totals"]["touches"], got["totals"]["touched"]), (33.3, 1, 1))
    check("every touch is counted by its class", [(x["touch"], x["count"]) for x in got["touch_classes"]], [("follow_up", 1)])
    check("the reject rate is unmoved", got["totals"]["rejects_per_hundred"], 25.0)
    await refused("the same touch once", do(touch), "already on")
    await do({"step": "touch", "submission": wait, "touch": "document_chase", "note": "Asked for the signature again"})
    got = await read()
    check("a touch on a waiting one counts when it is answered", (got["totals"]["stp_pct"], entry(got, wait)["straight_through"]), (33.3, None))
    await refused("a withdrawal says why", do({"step": "withdraw", "submission": ok1, "step_number": 2, "note": ""}), "why")
    await refused("only a standing step", do({"step": "withdraw", "submission": ok1, "step_number": 9, "note": "No such step."}), "no standing step")
    rows = await card({"step": "withdraw", "submission": ok1, "step_number": 2, "note": "It was another request."})
    check("the withdrawal's card names the step", rows["Withdraws"].startswith("Step 2: touch"), True)
    await do({"step": "withdraw", "submission": ok1, "step_number": 2, "note": "It was another request."})
    got = await read()
    check("withdrawn, the rate returns", got["totals"]["stp_pct"], 66.7)
    one = await read({"reference": ok1})
    check("and the step stays on record", [(x["number"], x["kind"], x["withdrawn"]) for x in one["items"][0]["steps"]],
          [(1, "confirmed", False), (2, "touch", True), (3, "withdraw", False)])

    print("\n=== A month with nothing is not assessed ===")
    april = await read({"month": "2027-04"})
    check("no figure for an empty month", (april["totals"]["state"], april["totals"]["rejects_per_hundred"], april["totals"]["stp_pct"], april["causes"]),
          ("not_assessed", None, None, []))
    check("and it is said", "not assessed" in april["message"], True)
    check("the same month inside the window", (month(await read(), "2027-04")["state"]), "not_assessed")
    only_waiting = await submit("contact_update", "2027-05-04", "Registrar acknowledgement 5, test file", "cams")
    may = await read({"month": "2027-05"})
    check("with nothing answered, straight-through is not assessed", (may["totals"]["rejects_per_hundred"], may["totals"]["stp_pct"]), (0.0, None))
    await refused("a month ahead is refused", read({"month": "2027-07"}), "month")
    await refused("and a malformed one", read({"month": "June"}), "month")

    print("\n=== Sent again, and the cause Pareto month by month ===")
    second_kyc = await submit("sip_registration", "2027-06-08", "Rail acknowledgement 6, test file", "nse_nmf")
    await answer(second_kyc, "rejected", "2027-06-09", cause="kyc")
    sig = await submit("bank_change", "2027-06-08", "Registrar acknowledgement 7, test file", "kfintech")
    await answer(sig, "rejected", "2027-06-10", cause="signature")
    got = await read()
    check("the largest cause first, with shares that run to 100", [(c["cause"], c["count"], c["share_pct"], c["cumulative_pct"]) for c in month(got, "2027-06")["causes"]],
          [("kyc", 2, 66.7, 66.7), ("signature", 1, 33.3, 100.0)])
    check("three rejects are open", got["open_rejects"], 3)
    await refused("only a rejected one is sent again", submit("redemption", "2027-06-11", "Ack 8, test file", resubmits=ok1), "does not read rejected")
    await refused("as the same kind", submit("redemption", "2027-06-11", "Ack 8, test file", resubmits=first), "same kind")
    await refused("not before the rejection", submit("purchase", "2027-06-02", "Ack 8, test file", resubmits=first), "before that")
    again = await submit("purchase", "2027-06-11", "Rail acknowledgement 8, test file", resubmits=first)
    await refused("sent again once", submit("purchase", "2027-06-12", "Ack 9, test file", resubmits=first), "already sent again")
    await answer(again, "confirmed", "2027-06-14")
    got = await read()
    check("confirmed after a rejection is not straight through", (entry(got, again)["straight_through"], entry(got, again)["resubmits"],
          entry(got, first)["resubmitted_as"]), (False, first, again))
    check("and the rejection is no longer open", got["open_rejects"], 2)
    check("it keeps the household of the one it sends again", entry(got, again)["household"], "First")
    await refused("the rejection under it is not withdrawn first", do({"step": "withdraw", "submission": first, "step_number": 1, "note": "A mistake here."}),
                  "withdraw that submission first")
    await refused("nor the submission itself", do({"step": "withdraw", "submission": first, "step_number": 0, "note": "A mistake here."}),
                  "withdraw that submission first")

    print("\n=== Service requests and their rails ===")
    for kind in ("sip_cease", "stp"):
        await submit(kind, "2027-06-14", f"Acknowledgement {kind}, test file", "cams")
    check("every kind of the desk's work can be recorded", sorted(tr.KINDS), sorted(
        ["purchase", "redemption", "switch", "equity_order", "sip_registration", "sip_cease", "stp", "swp", "bank_change", "nominee_change", "contact_update"]))
    await refused("a share order goes by the broker", submit("equity_order", "2027-06-14", "Ack x, test file", "cams"), "broker")
    await refused("an unknown rail is refused", submit("stp", "2027-06-14", "Ack y, test file", "pigeon"), "rail is one of")
    await refused("whose it is must be said", do({"step": "submitted", "kind": "stp", "rail": "cams", "day": "2027-06-14", "document": "Ack z, test file"}),
                  "whose it is")
    await refused("a submission needs its document", submit("stp", "2027-06-14", ""), "filed")

    print("\n=== No PAN or Aadhaar is kept ===")
    before_rows = (await count(s, TxnSubmission), await count(s, TxnStep))
    for label, terms in (("in the document", {"document": "PAN ABCDE1234F form, test file"}),
                         ("in the folio", {"folio_or_demat": "2345 6789 0123"}),
                         ("in the rail's reference", {"rail_reference": "abcde1234f"})):
        await refused(f"refused {label}", do({**sent, "day": "2027-06-15", "document": "Ack p, test file", **terms}), "PAN or an Aadhaar")
    await refused("refused in a note", do({"step": "rejected", "submission": wait, "day": "2027-06-11", "cause": "kyc",
                                          "note": "KYC of 234567890123 on hold", "document": "Rejection, test file"}), "PAN or an Aadhaar")
    check("nothing was written", (await count(s, TxnSubmission), await count(s, TxnStep)), before_rows)
    long_demat = await submit("contact_update", "2027-06-15", "Depository acknowledgement, test file", "depository", folio_or_demat="1208160012345678")
    check("a sixteen-digit demat account is kept", entry(await read(), long_demat)["folio_or_demat"], "1208160012345678")

    print("\n=== Fund orders already confirmed on file are read, not typed again ===")
    for o, reported in ((on_rule, d7), (late_nav, date(2027, 6, 8))):
        await mf_orders.record(s, firm, R.OPERATIONS, by="ops", order_id=o.id, rail="bse_star_mf", rta="cams", cutoff_rule="standard",
                               order_on=d7, order_time="10:00", funds_realised_on=d7, nav_date_reported=reported, folio="TEST-FOLIO/9",
                               document=f"Registrar confirmation {reported.isoformat()}, test file")
    before_june = month(got, "2027-06")
    got = await read()
    june = month(got, "2027-06")
    derived = entry(got, order=on_rule)
    check("each reads as submitted and confirmed, from its record", (derived["reference"], derived["source"], derived["state"], derived["kind"],
          derived["rail"], derived["folio_or_demat"], derived["answer_from"], derived["straight_through"]),
          (None, "fund_order_record", "confirmed", "purchase", "bse_star_mf", "TEST-FOLIO/9", "fund_order_record", True))
    check("the NAV day is the fund rule's reading", (derived["order"]["nav_state"], entry(got, order=late_nav)["order"]["nav_state"], got["nav_differs"]),
          ("matches", "differs", 1))
    check("both are counted and said", (june["from_fund_records"], june["submitted"] >= 2, "read from fund order records" in got["message"]), (2, True, True))
    listed = {o["order_id"] for o in got["not_recorded"]["orders"]}
    check("they leave the not-recorded list; a fund order with no record stays on it", (str(on_rule.id) in listed, str(bare.id) in listed), (False, True))
    total = got["totals"]["submitted"]
    rows = await card({"step": "touch", "order_reference": str(on_rule.id), "touch": "rekeyed", "note": "Keyed again at the rail"})
    check("a touch on one shows what is read from its record", (rows["Reference"].endswith("(new)"), rows["Transaction"], rows["Submitted"],
          rows["Submission document"]), (True, "Purchase by BSE StAR MF", "Monday 7 June 2027", "Registrar confirmation 2027-06-07, test file"))
    await do({"step": "touch", "order_reference": str(on_rule.id), "touch": "rekeyed", "note": "Keyed again at the rail"})
    got = await read()
    e = entry(got, order=on_rule)
    check("it joins the register once, still confirmed by the record, and no longer straight through",
          (got["totals"]["submitted"], e["source"], e["state"], e["answer_from"], e["straight_through"]),
          (total, "register", "confirmed", "fund_order_record", False))
    await refused("a second submission for that order is refused", do({"step": "submitted", "order_reference": str(on_rule.id), "day": "2027-06-07",
                  "document": "Another paper, test file", "rail": "bse_star_mf"}), "already on the register for that order")
    await refused("the record's rail is not contradicted", do({"step": "submitted", "order_reference": str(late_nav.id), "rail": "nse_nmf"}),
                  "fund order record says")
    # An earlier attempt on the other order that the rail rejected, recorded after the confirmation was.
    early = await submit("purchase", "2027-06-04", "Rail acknowledgement of the first attempt, test file", order_reference=str(late_nav.id))
    await answer(early, "rejected", "2027-06-04", cause="bank_name")
    got = await read()
    both = [i for i in got["items"] if i["order"] and i["order"]["order_id"] == str(late_nav.id)]
    check("the rejected attempt and the later confirmation both count, the second as sent again",
          (sorted((i["state"], i["source"], i["straight_through"]) for i in both), got["totals"]["submitted"]),
          ([("confirmed", "fund_order_record", False), ("rejected", "register", False)], total + 1))
    check("the rejection is not open", next(i for i in both if i["state"] == "rejected")["resubmitted_as"], "fund order record")
    held = await submit(None, "2027-06-09", "Rail acknowledgement for the waiting order, test file", order_reference=str(waiting_order.id))
    check("kind is read from the order", entry(await read(), held)["kind"], "purchase")
    plain = await card({"step": "rejected", "submission": held, "day": "2027-06-10", "cause": "kyc", "document": "Rejection, test file"})
    check("with no fund record, a rejection's card says nothing of one", "Fund order record" in plain, False)
    check("it waits", entry(await read(), held)["state"], "waiting")
    await mf_orders.record(s, firm, R.OPERATIONS, by="ops", order_id=waiting_order.id, rail="bse_star_mf", rta="cams", cutoff_rule="standard",
                           order_on=date(2027, 6, 9), order_time="10:00", funds_realised_on=date(2027, 6, 9), nav_date_reported=date(2027, 6, 9),
                           document="Registrar confirmation for the waiting order, test file")
    shown = await card({"step": "rejected", "submission": held, "day": "2027-06-10", "cause": "kyc", "document": "Rejection, test file"})
    check("with one, the card says its confirmation will count as a later submission", "later submission" in shown["Fund order record"], True)
    e = entry(await read(), held)
    check("until the registrar's confirmation is on file", (e["state"], e["answer_from"], e["answered_on"]), ("confirmed", "fund_order_record", "2027-06-09"))

    print("\n=== An order beside its submission ===")
    await refused("a draft order was never submitted", submit(None, "2027-06-09", "Ack d, test file", "broker", order_reference=str(draft.id)), "not been placed")
    await refused("a share order is no purchase", submit("purchase", "2027-06-09", "Ack e, test file", order_reference=str(broken.id)), "not a mutual fund")
    await refused("a service request carries no order", submit("swp", "2027-06-09", "Ack f, test file", "cams", order_reference=str(bare.id)), "carries no order")
    await refused("a buy is no redemption", submit("redemption", "2027-06-09", "Ack g, test file", order_reference=str(bare.id)), "not a redemption")
    await refused("another household's order is refused", do({"step": "submitted", "order_reference": str(others_order.id), "rail": "broker",
                  "day": "2027-06-10", "document": "Ack h, test file", "household_id": str(home.id)}), "another household")
    eq = await submit(None, "2027-06-09", "Broker acknowledgement, test file", "broker", order_reference=str(broken.id))
    await answer(eq, "confirmed", "2027-06-09")
    err = await error_register.record_error(s, firm, R.OPERATIONS, by="ops", error_class="other", summary="The fill was refused by the book.",
                                            order_reference=str(broken.id))
    got = await read()
    e = entry(got, eq)
    check("the blotter's settlement break is shown beside the confirmation", (e["order"]["settlement"], got["settlement_breaks"], e["kind"]),
          ("break", 1, "equity_order"))
    check("with the error it is on", e["order"]["errors"], [err["recorded"]])
    check("an adviser does not read the error register through it", entry(await read(who=a_), eq)["order"]["errors"], [])

    print("\n=== A submission taken back ===")
    total = (await read())["totals"]["submitted"]
    await do({"step": "withdraw", "submission": long_demat, "step_number": 0, "note": "Entered on the wrong client."})
    got = await read()
    check("it leaves the counts and the list", (got["totals"]["submitted"], entry(got, long_demat)), (total - 1, None))
    check("and stays on record", await count(s, TxnSubmission, TxnSubmission.reference == long_demat), 1)
    await refused("nothing more is added to it", answer(long_demat, "confirmed", "2027-06-15"), "withdrawn")

    print("\n=== Open ones do not age off ===")
    old = await submit("stp", "2026-09-02", "Old acknowledgement, test file", "cams")
    got = await read()
    check("listed outside the window, counted in no month", (entry(got, old)["in_window"], got["totals"]["submitted"]), (False, total - 1))
    check("a longer window counts it", (await read({"months": 12}))["totals"]["submitted"], total)

    print("\n=== One household ===")
    mine = await read({"household_id": str(second.id)})
    check("another household's register is its own", (mine["totals"]["submitted"], mine["household"], mine["not_recorded"]["count"]), (0, "Second", 1))
    await refused("another firm's household is refused", read({"household_id": str(theirs.id)}), "not this firm's")

    print("\n=== SIP failures are beside it, not inside it ===")
    rates = (await read())["totals"]
    s.add(Sip(firm_id=firm.id, account_id=account.id, instrument_id=fund.id, amount=1000, day_of_month=5, starts_on=date(2027, 5, 1),
              history=[{"month": "2027-05", "status": "missed", "on": "2027-05-05", "cause": "cash", "amount": 1000}], evidence_ref="SIP registration, test",
              recorded_by="ops"))
    await s.flush()
    got = await read()
    check("failed instalments are counted from their own queue", got["beside"]["sip_failures"]["total"] >= 1, True)
    check("and move neither rate", got["totals"], rates)

    print("\n=== The India scoreboard reads the register ===")
    check("with nothing on the register it read the blotter alone", ("register_orders" in board_before["data"], board_before["data"]["orders"]["submitted"],
          board_before["view"], board_before["chips"]), (False, 7, "/studio/consolidation", []))
    board = await scoreboard()
    every = await tr.entries(s, firm)
    orders_rows = [i for i in every if i["group"] == "order"]
    check("orders and service requests on the register are its own sources",
          (board["data"]["register_orders"]["submitted"], board["data"]["register_service"]["submitted"]),
          (len(orders_rows), len(every) - len(orders_rows)))
    covered = {i["order"]["order_id"] for i in every if i["order"]}
    check("an order on it is not counted again from the blotter", board["data"]["orders"]["submitted"], 7 - len(covered))
    check("rejects by the cause recorded", board["data"]["register_service"]["causes"], {"KYC status": 1, "Signature mismatch": 1})
    f = tr.figures(every)
    check("the straight-through rate is on it", (board["data"]["register"]["stp_pct"], board["chips"][0].startswith(f"Straight-through {f['stp_pct']:g}%"),
          board["view"]), (f["stp_pct"], True, "/studio/trades"))
    check("totals add up across the sources", board["data"]["submitted"], sum(v["submitted"] for v in board["data"].values() if isinstance(v, dict) and "causes" in v))

    print("\n=== Nothing on the book was written, and each record is on the ledger ===")
    check("orders, fills, holdings, lots, transactions and cash are as they were", await the_book(s) == book, True)
    entries_ = (await s.execute(select(LedgerEntry).where(LedgerEntry.firm_id == firm.id,
                                                          LedgerEntry.event_type == "transaction_step_recorded"))).scalars().all()
    new = sum(1 for x in entries_ if x.content["new_submission"])
    stepped = sum(1 for x in entries_ if x.content["number"])
    check("a ledger entry for every submission and step", (new, stepped), (await count(s, TxnSubmission), await count(s, TxnStep)))

    print("\n=== Who may read and record ===")
    check("the record stops for a Confirm; the read does not", [TOOLS[k].change_state for k in NAMES],
          [ToolChangeState.NO, ToolChangeState.PAUSE_FOR_CONFIRMATION])
    check("the tool's roles are the module's", (TOOLS["read_transaction_register"].roles_required, TOOLS["record_transaction_step"].roles_required),
          (set(tr.READERS), set(tr.RECORDERS)))
    check("no client holds either", [k for k in NAMES if k in CLIENT_TOOLS or k in tools_for_role(R.CLIENT)], [])
    await refused("compliance reads and does not record, on the card", card(sent, c_), "records what was submitted")
    await refused("nor in the write", do(sent, c_), "records what was submitted")
    check("compliance reads", (await read(who=c_))["can_record"], False)
    got = await do({"step": "submitted", "kind": "stp", "rail": "cams", "day": "2027-06-15", "household_id": str(second.id),
                    "document": "Adviser's acknowledgement, test file"}, a_)
    check("an adviser records", got["recorded"].endswith("submitted"), True)
    await refused("a client cannot read through the module", tr.staff_view(s, firm, R.CLIENT), "staff")
    page = await route.register(household=None, months=6, user=ops, firm=firm, session=s)
    check("the page reads what the conversation reads", page["totals"], (await read())["totals"])
    await refused("the route refuses another firm's household", route.register(household=theirs.id, months=6, user=ops, firm=firm, session=s), "not this firm's")

    print("\n=== Firm scope and market ===")
    t_ = ex(their_ops, other)
    check("another firm's register is empty", ((await read(who=t_))["empty"], await tr.entries(s, other)), (tr.EMPTY, []))
    await refused("it cannot answer this firm's submission", do({"step": "confirmed", "submission": wait, "day": "2027-06-15", "document": "Ack, test file"}, t_),
                  "not on the register here")
    await refused("nor take its order", do({"step": "submitted", "order_reference": str(bare.id), "rail": "bse_star_mf", "day": "2027-06-08",
                  "document": "Ack, test file"}, t_), "not found here")
    await refused("nor its household", do({**sent, "day": "2027-06-15"}, t_), "not this firm's")
    n_ = ex(nz_ops, nz)
    check("a firm outside India has no register", ((await read(who=n_))["applies"], "Indian firm" in (await read(who=n_))["message"]), (False, True))
    await refused("and records nothing", do(sent, n_), "Indian firm")
    await ai_governance_backfill.seed_firm(s, firm)
    check("both tools are on the AI inventory", {k for k, *_ in ai_governance_backfill._TOOLS} >= set(NAMES), True)


async def demonstration(s) -> None:
    print("\n=== The demonstration records ===")
    firm = Firm(id=uuid.uuid4(), name="Demonstration", slug="demonstration-t", base_currency="INR", jurisdiction="IN",
                settings={"demonstration": True, "licences": ["investment_adviser"]})
    real = Firm(id=uuid.uuid4(), name="Real", slug="real-t", base_currency="INR", jurisdiction="IN", settings={})
    s.add_all([firm, real])
    await s.flush()
    names = ("The Iyer Family", "The Sharma Family", "The Banerjee Household", "The D'Souza Household")
    for f in (firm, real):
        s.add_all([Household(id=uuid.uuid4(), firm_id=f.id, name=n) for n in names])
    await s.flush()
    home = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name == names[0]))).scalar_one()
    mine = await tr.record_step(s, firm, R.OPERATIONS, by="A person", step="submitted", kind="stp", rail="cams", day=TODAY,
                                household_id=str(home.id), document="A person's own acknowledgement, test file")
    skipped: list[str] = []
    check("eight submissions are added", (await india_txn_register.add(s, firm, skipped), skipped), (8, []))
    check("and none a second time", await india_txn_register.add(s, firm, []), 0)
    check("none on a firm that is not a demonstration", await india_txn_register.add(s, real, []), 0)
    rows = (await s.execute(select(TxnSubmission).where(TxnSubmission.firm_id == firm.id,
                                                        TxnSubmission.recorded_by == india_txn_register.BY))).scalars().all()
    steps = (await s.execute(select(TxnStep).where(TxnStep.firm_id == firm.id))).scalars().all()
    check("each says it is a demonstration record, with no order", (all("Demonstration record" in r.document for r in rows),
          all("Demonstration record" in x.document for x in steps if x.kind != "touch"), any(r.order_id for r in rows)), (True, True, False))
    got = await tr.staff_view(s, firm, R.OPERATIONS)
    own = next(i for i in got["items"] if i["reference"] == mine["recorded"].split(":")[0])
    check("a person's record is as it was", (own["state"], own["recorded_by"]), ("waiting", "A person"))
    demo = [i for i in await tr.entries(s, firm) if i["recorded_by"] == india_txn_register.BY]
    f = tr.figures(demo)
    check("its figures come out of the records", (f["submitted"], f["rejected"], f["waiting"], f["rejects_per_hundred"], f["straight_through"], f["stp_pct"]),
          (8, 3, 1, 37.5, 2, 28.6))
    check("three causes", sorted(c["cause"] for c in tr.pareto(demo)), ["bank_name", "kyc", "signature"])
    check("over more than one month", len({i["submitted_on"][:7] for i in demo}) > 1, True)
    check("its households are the demonstration firm's", {r[1] for r in india_txn_register.ROWS} <= {h["name"] for h in india_demo.HOUSEHOLDS}, True)
    backfill = (ROOT / "backend" / "seed" / "india_demo_backfill.py").read_text(encoding="utf-8")
    check("the backfill adds them", "await india_txn_register.add(s, firm, txn_skipped)" in backfill, True)


def screens() -> None:
    print("\n=== Wired to the conversation and the Trades page ===")
    front = ROOT / "frontend"
    renderer = (front / "app/workspace/components/artifacts/ArtifactRenderer.tsx").read_text(encoding="utf-8")
    panes = (front / "lib/paneViews.ts").read_text(encoding="utf-8")
    check("each tool has its card and its pane", [(f'case "{n}":' in renderer, f'case "{n}":' in panes) for n in NAMES], [(True, True)] * 2)
    view = (front / "components/views/TradesView.tsx").read_text(encoding="utf-8")
    check("the Trades page carries the section", "<TransactionRegisterSection" in view, True)
    check("open_view names it once", TOOLS["open_view"].description.count("transaction register"), 1)
    card = (front / "app/workspace/components/artifacts/TransactionRegisterCard.tsx").read_text(encoding="utf-8")
    check("the card has its test ids", [f'data-testid="{i}"' in card for i in ("txn-register-card", "txn-register-months", "txn-register-pareto",
          "txn-register-rows")], [True] * 4)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
