"""Prove the corporate-actions arithmetic (L200-4 §5.1) does what each event type is supposed to do,
and that corporate actions are safe and reachable (B-462).

Arithmetic: a cash dividend adds cash and books a Transaction, a split rescales quantity and
cost-per-unit so total cost basis is unchanged, a return of capital reduces basis and cash without
touching quantity.

Safety: another firm's id is refused by every engine function, route and tool; an entitlement posts
and is elected once; nothing is marked posted unless something is applied or a person states what
was received; each goes on the ledger; a bonus issue captured through the API fires India's
stripping guard; and the read carries the ids, names and deadlines the post tool needs.

The arithmetic is the reading outside India (a US firm: money reaches the account's cash). The safety
checks run on an Indian firm, where it goes to the holder's bank (B-469, proven in full by
verify_holder_actions).

Runs against a throwaway SQLite database so it needs no cloud connection.

    python -m tests.verify_corporate_actions
"""
from __future__ import annotations

import ast
import asyncio
import sys
import tempfile
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import httpx
from fastapi import FastAPI
from sqlalchemy import event, func, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  — registers every table on Base.metadata
from app.api import corporate_actions as routes
from app.aurea_core import corporate_actions as engine
from app.aurea_core import harvest_guard
from app.aurea_core.corporate_actions import CorporateActionError, CorporateActionNotFound
from app.core.db import Base, get_db
from app.core.security import get_current_user
from app.core.tools import TOOLS
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.corporate_actions import (
    ACTION_TYPES, BONUS_ISSUE, CorporateAction, CorporateActionEntitlement,
)
from app.models.enums import UserRole
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, LegalEntity, Mandate, Person, RelationshipEdge
from app.models.identity import User
from app.models.portfolio import Holding, Instrument, TaxLot, Transaction
from app.models.tenant import Firm
from app.provenance import ledger

PASS, FAIL = [], []
PROOF = "Signed election form, filed"


def check(label: str, got, want) -> None:
    ok = (abs(float(got) - float(want)) < 0.01) if isinstance(want, (int, float, Decimal)) \
        and not isinstance(want, bool) else got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, call, expect: str) -> None:
    try:
        await call
    except (CorporateActionError, ExecutorError) as exc:
        check(label, expect.lower() in str(exc).lower() or str(exc), True)
    else:
        check(label, "no refusal", f"refused: {expect}")


def unscoped_signatures() -> list[str]:
    """Every engine function that takes a session must require firm_id, keyword-only."""
    source = Path(engine.__file__).read_text(encoding="utf-8")
    wrong = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.AsyncFunctionDef) or node.name.startswith("_apply"):
            continue
        if not node.args.args or node.args.args[0].arg != "session":
            continue
        kwonly = {a.arg: d for a, d in zip(node.args.kwonlyargs, node.args.kw_defaults)}
        if "firm_id" not in kwonly or kwonly["firm_id"] is not None:
            wrong.append(node.name)
    return wrong


async def arithmetic(Session) -> None:
    async with Session() as s:
        firm = Firm(id=uuid.uuid4(), name="Test", slug="test", jurisdiction="US", base_currency="USD")
        acct = Account(id=uuid.uuid4(), firm_id=firm.id, name="A1", currency="USD",
                       cash_balance=Decimal("1000"))
        inst = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="AAA", name="Alpha",
                          asset_class="equity")
        s.add_all([firm, acct, inst])
        await s.flush()

        holding = Holding(id=uuid.uuid4(), firm_id=firm.id, account_id=acct.id,
                          instrument_id=inst.id, quantity=Decimal("100"),
                          market_value=Decimal("10000"), cost_basis=Decimal("6000"))
        s.add(holding)
        await s.flush()
        s.add(TaxLot(firm_id=firm.id, holding_id=holding.id, quantity=Decimal("100"),
                     cost_per_unit=Decimal("60"), acquired_on=date(2024, 1, 15)))
        await s.flush()
        mine = {"firm_id": firm.id}
        by = {"firm_id": firm.id, "actor": "ops@test"}

        print("\n=== entitlement computation: one row per account holding the instrument ===")
        div = CorporateAction(id=uuid.uuid4(), firm_id=firm.id, instrument_id=inst.id,
                              action_type="cash_dividend", status="announced", is_voluntary=False,
                              payable_date=date(2026, 3, 1), details={"cash_per_share": 2.0})
        s.add(div)
        await s.flush()
        created = await engine.compute_entitlements(s, div.id, **mine)
        check("one entitlement created for the one holding account", len(created), 1)
        again = await engine.compute_entitlements(s, div.id, **mine)
        check("computing entitlements twice creates nothing the second time", len(again), 0)

        print("\n=== cash dividend: cash posted, Transaction booked, shares unchanged ===")
        ent = created[0]
        posted = await engine.post_entitlement(s, ent.id, **by)
        check("cash amount = 100 shares x $2.00", posted.cash_amount, 200.0)
        await s.refresh(acct)
        check("account cash balance increased by the dividend", acct.cash_balance, 1200.0)
        await s.refresh(holding)
        check("dividend does not change share quantity", holding.quantity, 100.0)
        txns = (await s.execute(select(Transaction).where(Transaction.account_id == acct.id))).scalars().all()
        check("a dividend Transaction was booked", len(txns), 1)
        check("Transaction amount matches the posted cash", txns[0].amount, 200.0)

        print("\n=== a corporate action never posts twice ===")
        await refused("a second posting is refused", engine.post_entitlement(s, ent.id, **by), "exactly once")
        await refused("stated figures do not reopen it",
                      engine.post_entitlement(s, ent.id, cash_amount=1.0, **by), "exactly once")
        for later in ("verified", "claim_raised"):
            ent.status, ent.posted_at = later, None
            await s.flush()
            await refused(f"nor does a {later.replace('_', ' ')} one post again",
                          engine.post_entitlement(s, ent.id, **by), "exactly once")

        print("\n=== 2-for-1 split: quantity doubles, cost-per-unit halves, total basis unchanged ===")
        split = CorporateAction(id=uuid.uuid4(), firm_id=firm.id, instrument_id=inst.id,
                                action_type="split", status="announced", is_voluntary=False,
                                details={"ratio": 2.0})
        s.add(split)
        await s.flush()
        [split_ent] = await engine.compute_entitlements(s, split.id, **mine)
        await engine.post_entitlement(s, split_ent.id, **by)
        await s.refresh(holding)
        check("quantity doubled", holding.quantity, 200.0)
        lots = (await s.execute(select(TaxLot).where(TaxLot.holding_id == holding.id))).scalars().all()
        check("one tax lot", len(lots), 1)
        check("lot quantity doubled", lots[0].quantity, 200.0)
        check("lot cost-per-unit halved", lots[0].cost_per_unit, 30.0)
        total_basis = sum(float(l.quantity) * float(l.cost_per_unit) for l in lots)
        check("total cost basis unchanged by a split", total_basis, 6000.0)

        print("\n=== return of capital: basis and cash fall, quantity untouched ===")
        roc = CorporateAction(id=uuid.uuid4(), firm_id=firm.id, instrument_id=inst.id,
                              action_type="return_of_capital", status="announced", is_voluntary=False,
                              payable_date=date(2026, 6, 1), details={"cash_per_share": 5.0})
        s.add(roc)
        await s.flush()
        [roc_ent] = await engine.compute_entitlements(s, roc.id, **mine)
        check("RoC entitlement sees the post-split share count", roc_ent.shares_entitled, 200.0)
        await engine.post_entitlement(s, roc_ent.id, **by)
        await s.refresh(acct)
        # 200 shares x $5.00 = $1000 returned; prior cash was 1200.
        check("RoC cash amount", roc_ent.cash_amount, 1000.0)
        check("account cash balance increased by the RoC amount", acct.cash_balance, 2200.0)
        await s.refresh(holding)
        lots = (await s.execute(select(TaxLot).where(TaxLot.holding_id == holding.id))).scalars().all()
        # $1000 of basis returned across 200 shares -> cost_per_unit falls by $5: 30 -> 25.
        check("lot cost-per-unit reduced by the per-share return", lots[0].cost_per_unit, 25.0)
        check("holding.quantity untouched by RoC", holding.quantity, 200.0)

        print("\n=== a voluntary event records the human's cost-basis call, not an invented one ===")
        merger = CorporateAction(id=uuid.uuid4(), firm_id=firm.id, instrument_id=inst.id,
                                 action_type="merger", status="announced", is_voluntary=True,
                                 details={"options": ["cash", "stock"]})
        s.add(merger)
        await s.flush()
        [merger_ent] = await engine.compute_entitlements(s, merger.id, **mine)
        await s.refresh(merger)
        check("a voluntary event opens for election", merger.status, "election_open")
        await refused("an empty election is refused",
                      engine.elect(s, merger_ent.id, choice="  ", evidence=PROOF, **by), "choice")
        await refused("a choice too long to store is refused",
                      engine.elect(s, merger_ent.id, choice="x" * 33, evidence=PROOF, **by), "at most 32")
        await refused("an election with nothing to show it is refused",
                      engine.elect(s, merger_ent.id, choice="stock", **by), "shows the client")
        elected = await engine.elect(s, merger_ent.id, choice="stock", evidence=PROOF, firm_id=firm.id, actor="adviser@test")
        check("election recorded", elected.election_choice, "stock")
        check("election status", elected.status, "elected")
        await refused("re-electing after election is refused",
                      engine.elect(s, merger_ent.id, choice="cash", evidence=PROOF, **by), "not open for election")
        await refused("a voluntary event posted with no figures is refused",
                      engine.post_entitlement(s, merger_ent.id, **by), "amounts stated")
        await refused("an empty basis note states nothing either",
                      engine.post_entitlement(s, merger_ent.id, cost_basis_adjustment={}, **by), "amounts stated")
        check("it stays elected, not posted", (merger_ent.status, merger_ent.posted_at), ("elected", None))
        posted_merger = await engine.post_entitlement(
            s, merger_ent.id, cash_amount=0, share_amount=42,
            cost_basis_adjustment={"kind": "merger_fair_value", "allocated_by": "adviser@test"}, **by,
        )
        check("merger posting keeps the human-supplied basis note, not a computed one",
              posted_merger.cost_basis_adjustment["kind"], "merger_fair_value")

        print("\n=== a voluntary dividend is not applied from its terms: it waits for stated figures ===")
        choice = CorporateAction(id=uuid.uuid4(), firm_id=firm.id, instrument_id=inst.id,
                                 action_type="cash_dividend", status="announced", is_voluntary=True,
                                 details={"cash_per_share": 3.0})
        s.add(choice)
        await s.flush()
        [choice_ent] = await engine.compute_entitlements(s, choice.id, **mine)
        await refused("no figures, no posting", engine.post_entitlement(s, choice_ent.id, **by), "amounts stated")
        await engine.post_entitlement(s, choice_ent.id, cash_amount=0, **by)
        await s.refresh(acct)
        check("a stated nil is recorded and no cash moves", (float(choice_ent.cash_amount), float(acct.cash_balance)),
              (0.0, 2200.0))

        print("\n=== an event with no terms, or a split with no holding left, posts nothing ===")
        bare = CorporateAction(id=uuid.uuid4(), firm_id=firm.id, instrument_id=inst.id,
                               action_type="split", status="announced", details={"ratio": "two"})
        gone = CorporateAction(id=uuid.uuid4(), firm_id=firm.id, instrument_id=inst.id,
                               action_type="split", status="announced", details={"ratio": 2})
        s.add_all([bare, gone])
        await s.flush()
        [bare_ent] = await engine.compute_entitlements(s, bare.id, **mine)
        [gone_ent] = await engine.compute_entitlements(s, gone.id, **mine)
        await refused("a ratio that is no number", engine.post_entitlement(s, bare_ent.id, **by), "no split ratio")
        gone_ent.holding_id = None
        await s.flush()
        await refused("the holding is gone", engine.post_entitlement(s, gone_ent.id, **by), "no longer on file")
        check("neither is marked posted", (bare_ent.status, gone_ent.status), ("pending", "pending"))

        print("\n=== a book another product keeps is not written to ===")
        firm.settings = {"foundation": {"sources": {"positions": "wealth.mcp"}}}
        await s.flush()
        await refused("posting is refused, naming the owner",
                      engine.post_entitlement(s, gone_ent.id, cash_amount=5, **by), "keeps this firm's book")
        firm.settings = {}
        await s.flush()

        print("\n=== every posting and election is on the ledger ===")
        entries = (await s.execute(select(LedgerEntry).where(LedgerEntry.firm_id == firm.id)
                                   .order_by(LedgerEntry.seq))).scalars().all()
        kinds = [e.event_type for e in entries]
        check("five postings, one election", (kinds.count("corporate_action_posted"),
                                              kinds.count("corporate_action_elected")), (5, 1))
        check("each names who did it", {e.actor for e in entries}, {"ops@test", "adviser@test"})
        check("and says whether the book changed",
              [e.content["book_changed"] for e in entries if e.event_type == "corporate_action_posted"],
              [True, True, True, False, False])
        check("the chain holds", (await ledger.verify_chain(s, firm.id))["valid"], True)


async def safety(Session) -> None:
    ids: dict = {}
    async with Session() as s:
        india = Firm(id=uuid.uuid4(), name="India", slug="india", jurisdiction="IN", base_currency="INR")
        other = Firm(id=uuid.uuid4(), name="Other", slug="other", jurisdiction="IN", base_currency="INR")
        s.add_all([india, other])
        await s.flush()
        users = {}
        for firm, role, key in ((india, UserRole.OPERATIONS, "ops"), (india, UserRole.COMPLIANCE, "compliance"),
                                (india, UserRole.ADVISER, "adviser"), (india, UserRole.CLIENT, "client"),
                                (other, UserRole.OPERATIONS, "outsider"), (other, UserRole.ADMIN, "outadmin")):
            users[key] = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{key}@test", full_name=key,
                              hashed_password="x", role=role)
        s.add_all(users.values())
        household = Household(id=uuid.uuid4(), firm_id=india.id, name="Iyer Family")
        s.add(household)
        await s.flush()
        person = Person(id=uuid.uuid4(), firm_id=india.id, household_id=household.id, full_name="Asha Iyer",
                        kyc={}, profile={})
        s.add(person)
        await s.flush()
        trust = LegalEntity(id=uuid.uuid4(), firm_id=india.id, household_id=household.id, name="Iyer Trust",
                            entity_type="trust")
        s.add(trust)
        s.add(RelationshipEdge(firm_id=india.id, kind="adviser", from_type="user", from_id=users["adviser"].id,
                               to_type="household", to_id=household.id))
        await s.flush()
        mandates = [Mandate(id=uuid.uuid4(), firm_id=india.id, person_id=person.id, name="Asha mandate",
                            mandate_type="advisory"),
                    Mandate(id=uuid.uuid4(), firm_id=india.id, entity_id=trust.id, name="Trust mandate",
                            mandate_type="advisory")]
        s.add_all(mandates)
        await s.flush()
        accounts = [Account(id=uuid.uuid4(), firm_id=india.id, mandate_id=m.id, name=name, currency="INR",
                            cash_balance=Decimal("500"))
                    for m, name in zip(mandates, ("Asha demat", "Trust demat"))]
        tcs = Instrument(id=uuid.uuid4(), firm_id=india.id, symbol="TCS", name="TCS", asset_class="equity")
        foreign = Instrument(id=uuid.uuid4(), firm_id=other.id, symbol="THEIRS", name="Theirs",
                             asset_class="equity")
        s.add_all([*accounts, tcs, foreign])
        await s.flush()
        today = date.today()
        for account in accounts:
            h = Holding(id=uuid.uuid4(), firm_id=india.id, account_id=account.id, instrument_id=tcs.id,
                        quantity=Decimal("10"), market_value=Decimal("1000"), cost_basis=Decimal("900"))
            s.add(h)
            await s.flush()
            s.add(TaxLot(firm_id=india.id, holding_id=h.id, quantity=Decimal("10"), cost_per_unit=Decimal("90"),
                         acquired_on=today - timedelta(days=60)))
        await s.commit()
        ids.update(india=india.id, other=other.id, tcs=tcs.id, foreign=foreign.id, mandate=mandates[0].id,
                   account=accounts[0].id)

    api = FastAPI()
    api.include_router(routes.router)
    who = {"user": users["ops"]}

    async def session_per_request():
        async with Session() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    api.dependency_overrides[get_db] = session_per_request
    api.dependency_overrides[get_current_user] = lambda: who["user"]

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as http:
        async def call(user: str, method: str, path: str, body=None):
            who["user"] = users[user]
            r = await http.request(method, f"/api/corporate-actions{path}", json=body)
            return r.status_code, r.json()

        async def count(model) -> int:
            async with Session() as s:
                return (await s.execute(select(func.count()).select_from(model))).scalar_one()

        print("\n=== capture: the instrument must be the firm's, and a bonus issue is an accepted type ===")
        check("another firm's instrument is refused",
              (await call("ops", "POST", "", {"instrument_id": str(ids["foreign"]), "action_type": "split"}))[0], 404)
        check("nothing was recorded", await count(CorporateAction), 0)
        check("the bonus type is named once and accepted", BONUS_ISSUE in ACTION_TYPES, True)
        record = date.today() - timedelta(days=30)
        status, body = await call("ops", "POST", "", {"instrument_id": str(ids["tcs"]), "action_type": BONUS_ISSUE})
        check("a bonus issue without a record date is refused", (status, "record date" in body["detail"]), (422, True))
        async with Session() as s:
            firm = await s.get(Firm, ids["india"])
            mandate = await s.get(Mandate, ids["mandate"])
            before = await harvest_guard.guard(s, firm, mandate, today=date.today())
        check("before the event the guard holds nothing", before["no_loss_sale"], {})
        status, bonus = await call("ops", "POST", "", {"instrument_id": str(ids["tcs"]), "action_type": BONUS_ISSUE,
                                                       "record_date": record.isoformat()})
        check("a bonus issue is created through the API", status, 200)
        async with Session() as s:
            firm = await s.get(Firm, ids["india"])
            mandate = await s.get(Mandate, ids["mandate"])
            rules = await harvest_guard.guard(s, firm, mandate, today=date.today())
        held = rules["no_loss_sale"].get(str(ids["tcs"])) or {}
        check("and fires the stripping guard", held.get("rule"), "bonus_stripping")
        check("a loss sale of it is a conflict",
              len(harvest_guard.conflicts([{"side": "sell", "instrument_id": str(ids["tcs"]),
                                            "account_id": held.get("account_id"), "est_realised_gain": -5}], rules)), 1)

        paid_on = date.today() - timedelta(days=5)
        status, dividend = await call("ops", "POST", "", {
            "instrument_id": str(ids["tcs"]), "action_type": "cash_dividend", "details": {"cash_per_share": 4},
            "record_date": record.isoformat(), "payable_date": paid_on.isoformat()})
        check("a dividend is captured", status, 200)
        status, rights = await call("ops", "POST", "", {
            "instrument_id": str(ids["tcs"]), "action_type": "rights_issue", "is_voluntary": True,
            "record_date": record.isoformat(), "details": {"new_shares": 1, "held_shares": 2, "price": 100},
            "election_deadline": "2030-03-05T17:00:00"})
        check("a voluntary rights issue is captured", status, 200)

        print("\n=== another firm's event and entitlement are refused on every route ===")
        for key in ("outsider", "outadmin"):
            check(f"{key}: compute", (await call(key, "POST", f"/{dividend['id']}/compute-entitlements", {}))[0], 404)
        check("nothing computed", await count(CorporateActionEntitlement), 0)
        for event_id in (dividend["id"], rights["id"]):
            check("its own firm computes two holders",
                  len((await call("ops", "POST", f"/{event_id}/compute-entitlements", {}))[1]["created"]), 2)
        status, listed = await call("adviser", "GET", f"/{dividend['id']}/entitlements")
        check("staff list the holders, each client named",
              (status, sorted((e["client"], e["account_name"]) for e in listed["items"])),
              (200, [("Iyer Family", "Asha demat"), ("Iyer Family", "Trust demat")]))
        check("the list says what can be posted", {e["postable"] for e in listed["items"]}, {True})
        eid = next(e["id"] for e in listed["items"] if e["account_name"] == "Asha demat")
        vid = (await call("ops", "GET", f"/{rights['id']}/entitlements"))[1]["items"][0]["id"]
        check("another firm cannot list them", (await call("outsider", "GET", f"/{dividend['id']}/entitlements"))[0], 404)
        check("nor sees the events", (await call("outsider", "GET", ""))[1]["items"], [])
        check("another firm's operations may not elect at all",
              (await call("outsider", "POST", f"/entitlements/{vid}/elect", {"choice": "apply"}))[0], 403)
        for key in ("outadmin",):
            check(f"{key}: elect", (await call(key, "POST", f"/entitlements/{vid}/elect", {"choice": "apply"}))[0], 404)
        for key in ("outsider", "outadmin"):
            check(f"{key}: post", (await call(key, "POST", f"/entitlements/{eid}/post", {}))[0], 404)
            check(f"{key}: post with figures",
                  (await call(key, "POST", f"/entitlements/{vid}/post", {"cash_amount": 1}))[0], 404)
        async with Session() as s:
            rows = (await s.execute(select(CorporateActionEntitlement))).scalars().all()
            cash = (await s.get(Account, ids["account"])).cash_balance
        check("nothing elected, posted or paid", ({r.status for r in rows}, float(cash)), ({"pending"}, 500.0))

        async with Session() as s:
            theirs = {"firm_id": ids["other"]}
            by = {**theirs, "actor": "x"}
            for label, coroutine in (
                ("read one", engine.read(s, corporate_action_id=uuid.UUID(dividend["id"]), **theirs)),
                ("prepare compute", engine.prepare_compute(s, uuid.UUID(dividend["id"]), **theirs)),
                ("compute", engine.compute_entitlements(s, uuid.UUID(dividend["id"]), **theirs)),
                ("prepare post", engine.prepare_post(s, uuid.UUID(eid), **theirs)),
                ("post", engine.post_entitlement(s, uuid.UUID(eid), **by)),
                ("elect", engine.elect(s, uuid.UUID(vid), choice="apply", **by)),
            ):
                await refused(f"engine, another firm: {label}", coroutine, "not found")
            check("another firm reads no events", await engine.read(s, **theirs), [])
            outsider = ToolExecutors(s, users["outsider"].id, UserRole.OPERATIONS, ids["other"])
            for label, coroutine in (
                ("read", outsider.read_corporate_actions({"corporate_action_id": dividend["id"]})),
                ("compute card", outsider.preview_change("compute_corporate_action_entitlements",
                                                         {"corporate_action_id": dividend["id"]})),
                ("compute", outsider.compute_corporate_action_entitlements({"corporate_action_id": dividend["id"]})),
                ("post card", outsider.preview_change("post_corporate_action_entitlement", {"entitlement_id": eid})),
                ("post", outsider.post_corporate_action_entitlement({"entitlement_id": eid})),
            ):
                await refused(f"tool, another firm: {label}", coroutine, "not found")
            check("another firm's tool lists nothing", (await outsider.read_corporate_actions({}))["actions"], [])
        check("every engine function requires firm_id", unscoped_signatures(), [])

        print("\n=== who may do what: the route and the tool agree ===")
        check("compliance cannot post", (await call("compliance", "POST", f"/entitlements/{eid}/post", {}))[0], 403)
        check("an adviser cannot post", (await call("adviser", "POST", f"/entitlements/{eid}/post", {}))[0], 403)
        for path, body in ((f"/entitlements/{eid}/post", {}), (f"/entitlements/{vid}/elect", {"choice": "apply"}),
                           ("", None)):
            check(f"a client is refused {path[-5:] or 'the list'}",
                  (await call("client", "POST" if body is not None else "GET", path, body))[0], 403)
        check("the post tool's roles", TOOLS["post_corporate_action_entitlement"].roles_required,
              {UserRole.OPERATIONS, UserRole.ADMIN})
        check("no client holds a corporate-action tool",
              [k for k, t in TOOLS.items() if "corporate_action" in k and UserRole.CLIENT in t.roles_required], [])

        print("\n=== the read carries what posting from words needs ===")
        async with Session() as s:
            run = ToolExecutors(s, users["ops"].id, UserRole.OPERATIONS, ids["india"])
            out = (await run.read_corporate_actions({}))["actions"]
            by_type = {a["action_type"]: a for a in out}
            div_view, rights_view = by_type["cash_dividend"], by_type["rights_issue"]
            one = next(e for e in div_view["entitlements"] if e["entitlement_id"] == eid)
            check("an entitlement id, client, account and shares",
                  (one["client"], one["account_name"], one["shares_entitled"], one["status"]),
                  ("Iyer Family", "Asha demat", 10.0, "pending"))
            check("the dates", (div_view["payable_date"], by_type[BONUS_ISSUE]["record_date"]),
                  (paid_on.isoformat(), record.isoformat()))
            check("a deadline given with no zone is on the firm's clock",
                  (rights_view["deadline_date"], rights_view["deadline_time"], rights_view["deadline_passed"]),
                  ("2030-03-05", "17:00", False))
            check("and is stored as that moment",
                  datetime.fromisoformat(rights_view["election_deadline"]),
                  datetime(2030, 3, 5, 11, 30, tzinfo=timezone.utc))
            check("what cannot be posted says why",
                  {(e["postable"], e["post_block"]) for e in rights_view["entitlements"]}, {(False, "needs amounts")})
            narrowed = (await run.read_corporate_actions({"client": "iyer", "corporate_action_id": dividend["id"]}))
            check("it narrows to one event and client", (len(narrowed["actions"]),
                                                         len(narrowed["actions"][0]["entitlements"])), (1, 2))
            check("an unknown client lists no event",
                  (await run.read_corporate_actions({"client": "nobody"}))["actions"], [])
            capped = await engine.read(s, firm_id=ids["india"], limit=1)
            check("holders beyond the limit are counted, not dropped",
                  (sum(len(a["entitlements"]) for a in capped), sum(a["entitlements_not_shown"] for a in capped)),
                  (1, 3))
            rows = {r["label"]: r["value"] for r in (await run.preview_change(
                "post_corporate_action_entitlement", {"entitlement_id": eid}))["rows"]}
            check("the id read back reaches the post card", (rows["Client"], rows["Account"]),
                  ("Iyer Family", "Asha demat"))
            await refused("the post tool refuses a voluntary event",
                          run.post_corporate_action_entitlement({"entitlement_id": vid}), "amounts stated")

        status, body = await call("ops", "POST", f"/entitlements/{vid}/post", {})
        check("the route refuses an empty voluntary post", (status, "amounts stated" in body["detail"]), (422, True))
        check("operations records no election",
              (await call("ops", "POST", f"/entitlements/{vid}/elect", {"choice": "apply"}))[0], 403)
        status, body = await call("adviser", "POST", f"/entitlements/{vid}/elect",
                                  {"choice": "apply", "quantity": 5, "evidence": PROOF})
        check("an adviser records the firm's own election", (status, body["status"]), (200, "elected"))

        print("\n=== two posts apply once ===")
        locked: list[str] = []

        def watch(state):
            if state.is_select:
                sql = str(state.statement.compile(dialect=postgresql.dialect()))
                if "FOR UPDATE" in sql:
                    locked.append(sql.split("FROM ", 1)[1].split()[0])

        async with Session() as first, Session() as second:
            # The second caller has already read the row as pending when the first one posts.
            stale = (await second.execute(select(CorporateActionEntitlement).where(
                CorporateActionEntitlement.id == uuid.UUID(eid)))).scalar_one()
            await second.commit()
            event.listen(first.sync_session, "do_orm_execute", watch)
            await engine.post_entitlement(first, uuid.UUID(eid), firm_id=ids["india"], actor="ops@test")
            await first.commit()
            check("its copy still says pending", stale.status, "pending")
            await refused("the second posting re-reads and is refused", engine.post_entitlement(
                second, uuid.UUID(eid), firm_id=ids["india"], actor="ops@test"), "exactly once")
            await second.rollback()
        check("the entitlement, account and holding are locked for the posting",
              locked[:3], ["corporate_action_entitlement", "account", "holding"])
        status, body = await call("ops", "POST", f"/entitlements/{eid}/post", {})
        check("the route refuses it too", status, 422)
        async with Session() as s:
            cash = (await s.get(Account, ids["account"])).cash_balance
            paid = (await s.execute(select(func.count()).select_from(Transaction).where(
                Transaction.account_id == ids["account"], Transaction.txn_type == "dividend"))).scalar_one()
            entries = (await s.execute(select(LedgerEntry).where(
                LedgerEntry.firm_id == ids["india"], LedgerEntry.event_type == "corporate_action_posted"))).scalars().all()
        check("paid once, to the bank: cash unchanged, one trade record and ledger entry", (float(cash), paid, len(entries)), (500.0, 1, 1))
        check("the other firm's ledger is untouched", await _ledger_count(Session, ids["other"]), 0)


async def _ledger_count(Session, firm_id) -> int:
    async with Session() as s:
        return (await s.execute(select(func.count()).select_from(LedgerEntry).where(
            LedgerEntry.firm_id == firm_id))).scalar_one()


async def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        for part in ("arithmetic", "safety"):
            db = create_async_engine(f"sqlite+aiosqlite:///{Path(folder, part + '.db').as_posix()}")
            async with db.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            Session = async_sessionmaker(db, expire_on_commit=False)
            if part == "arithmetic":
                await arithmetic(Session)
            else:
                await safety(Session)
            await db.dispose()  # otherwise the process hangs on the open pool at exit
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
