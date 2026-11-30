"""Analytics shows only what is on file (B-504, defect E7 and the analytics part of E6).

    python -m tests.verify_analytics_on_file

Against a throwaway SQLite database, an Indian firm and a second firm:

  - a trade, a dividend and a fee change no net new money; recorded deposits, returns, payments out, transfers out and a
    transfer whose receipt is in its file do, each once, over the stated period; a movement between two of the firm's
    accounts is neither; one with no value is listed and one in another currency is counted;
  - fees are the invoices on file less credit notes, never a rate per segment; cost to serve, margin, revenue yield and
    lifetime value are not assessed; no value tier;
  - wallet share is read only where something is held away on file, by the analytics and by the Wallet Share Scout, and
    a proposal raised on the old guess is listed and closed by its backfill;
  - the India firm shows no tax figure; each household is set beside its own benchmark, with no difference where it is
    not matched, and no benchmark for the book;
  - no attrition or engagement score; hours count decisions only and no cost is displaced; an adviser's scorecard counts
    their own decisions; a resolved flag is not open; nothing measured is not nought;
  - the conversation's tool says the same, is read-only, keeps its roles and reads one firm.
"""
from __future__ import annotations

import asyncio
import os
import sys
import traceback
import uuid
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents.wallet_share_scout import WalletShareScoutAgent
from app.api import analytics as api
from app.atlas.base import AgentContext, Subject
from app.aurea_core import firm_time, performance
from app.aurea_core.analytics import old_estimates, overview
from app.core.db import Base, utcnow
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ToolExecutors
from app.models.balance_sheet import BalanceItem
from app.models.billing import BillingRun, Invoice
from app.models.engagement import Meeting
from app.models.enums import RecommendationStatus, UserRole
from app.models.governance import AgentRun, Recommendation, SurveillanceFlag
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.money_in import IncomingDeposit
from app.models.onboarding import OnboardingCase, TransferRequest
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, Transaction
from app.models.tenant import Firm
from app.models.transfer_file import TransferFileEntry
from seed import analytics_estimates_backfill

PASS, FAIL = [], []
R = UserRole
ROOT = Path(__file__).resolve().parents[2]


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


def keys_of(value) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in keys_of(v)}
    if isinstance(value, list):
        return {k for v in value for k in keys_of(v)}
    return set()


def new(model, **kw):
    return model(id=uuid.uuid4(), **kw)


async def behaviour() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as s:
            await scenario(s)
    finally:
        await engine.dispose()


async def scenario(s) -> None:
    firm = new(Firm, name="Demo India", slug="in", base_currency="INR", jurisdiction="IN")
    other = new(Firm, name="Other", slug="other", base_currency="INR", jurisdiction="IN")
    s.add_all([firm, other])
    await s.flush()
    today = firm_time.today(firm)
    ago = lambda n: today - timedelta(days=n)  # noqa: E731

    async def add(*rows):
        s.add_all(rows)
        await s.flush()
        return rows[0]

    anil, bela = [await add(new(User, firm_id=firm.id, email=f"{n}@x.test", full_name=n, role=R.ADVISER, hashed_password="x"))
                  for n in ("Anil", "Bela")]

    inr = await add(new(Instrument, firm_id=firm.id, symbol="INFUND", name="Fund", asset_class="equity", currency="INR"))
    nocost = await add(new(Instrument, firm_id=firm.id, symbol="NOCOST", name="No cost", asset_class="equity", currency="INR"))
    idx = await add(new(Instrument, firm_id=firm.id, symbol="INIDX", name="Reference", asset_class="equity", currency="INR"))
    spy = await add(new(Instrument, firm_id=firm.id, symbol="SPY", name="US reference", asset_class="equity", currency="USD"))
    ends, day = [], today.replace(day=1) - timedelta(days=1)
    for _ in range(6):
        ends.insert(0, day)
        day = day.replace(day=1) - timedelta(days=1)
    for n, end in enumerate(ends):
        for inst, start, step in ((inr, 100, 4), (idx, 200, 2), (spy, 400, 4), (nocost, 50, 0)):
            s.add(new(Price, firm_id=firm.id, instrument_id=inst.id, as_of=end, close=start + step * n, currency=inst.currency,
                      source="test", is_real=True))
    local = await add(new(ModelPortfolio, firm_id=firm.id, name="Local", benchmark_symbol="INIDX"))
    abroad = await add(new(ModelPortfolio, firm_id=firm.id, name="Abroad", benchmark_symbol="SPY"))

    async def household(f, name, model, *, segment="private_wealth", currency="INR", value=900000, cost=1000000,
                        cash=100000, instrument=None):
        h = await add(new(Household, firm_id=f.id, name=name, segment=segment))
        p = await add(new(Person, firm_id=f.id, household_id=h.id, full_name=f"{name} One", profile={}))
        m = await add(new(Mandate, firm_id=f.id, name=f"{name} mandate", person_id=p.id, mandate_type="advisory",
                          model_portfolio_id=model.id if model else None))
        a = await add(new(Account, firm_id=f.id, mandate_id=m.id, name=f"{name} account", currency=currency, cash_balance=cash))
        if instrument is not None:
            await add(new(Holding, firm_id=f.id, account_id=a.id, instrument_id=instrument.id, quantity=1000,
                          market_value=value, cost_basis=cost))
        return h, p, m, a

    sharma, sp, sm, sa = await household(firm, "Sharma", local, instrument=inr)
    iyer, ip, im, ia = await household(firm, "Iyer", abroad, segment="mass_affluent", instrument=inr, value=500000, cost=400000)
    mehta, mp, mm, ma = await household(firm, "Mehta", local, instrument=inr, value=300000, cost=250000)
    bare = await add(new(Account, firm_id=firm.id, mandate_id=(await add(new(
        Mandate, firm_id=firm.id, name="Mehta side", person_id=mp.id, mandate_type="advisory"))).id, name="Mehta side account",
        currency="INR", cash_balance=0))
    await add(new(Holding, firm_id=firm.id, account_id=bare.id, instrument_id=nocost.id, quantity=10, market_value=500, cost_basis=0))
    theirs, _, _, their_account = await household(other, "Elsewhere", None, cash=7)
    s.add(new(IncomingDeposit, firm_id=other.id, account_id=their_account.id, method="wire", amount=999999, received_on=ago(5),
              evidence="credit", recorded_by="x"))
    await s.commit()

    async def read():
        return await overview.compute_all(s, firm.id)

    def txn(account, kind, amount, day, **kw):
        return new(Transaction, firm_id=firm.id, account_id=account.id, txn_type=kind, amount=amount, trade_date=day,
                   quantity=kw.pop("quantity", 0), price=0, **kw)

    print("\n=== Nothing on file is not assessed, never nought and never worked out ===")
    a = await read()
    flows = a["practice"]["growth"]["net_new_money"]
    check("no money movement on file: net new money is not assessed", (a["headline"]["net_new_money"], flows["money_in"], bool(flows["not_assessed"])), (None, None, True))
    check("the period is stated: the 365 days to the firm's today", a["period"], {"from": ago(364).isoformat(), "to": today.isoformat()})
    check("no invoice: fees billed are not stated, whatever the segments", (a["headline"]["fees_billed"], a["practice"]["fees"]["by_segment"], a["practice"]["fees"]["unpaid"]), (None, {}, None))
    check("cost, profit, margin, yield and lifetime value are not assessed", set(a["practice"]["profitability"].values()), {None})
    check("  and in the headline", [a["headline"][k] for k in ("cost_to_serve", "margin", "lifetime_value")], [None, None, None])
    check("  and for each client", {(c["fees_billed"], c["lifetime_value"]) for c in a["client_intelligence"]["clients"]}, {(None, None)})
    w = a["client_intelligence"]["wallet_share"]
    check("nothing held away on file: no wallet share and nothing held away", (a["headline"]["wallet_share_on_file"], a["headline"]["held_away_on_file"], w["by_household"], w["households_not_assessed"]), (None, None, [], 3))
    gone = {"clv_segmentation", "annual_fee", "tier", "by_tier", "revenue", "fee_revenue", "firm_margin", "cost_to_serve_estimate",
            "blended_fee_rate", "effective_rate", "referral_ready_clients", "consolidation_opportunity", "net_new_assets", "roa_bps",
            "estimated_tax_alpha", "attrition", "attrition_high", "engagement", "cost_displaced_usd"}
    check("no removed figure is anywhere in the answer", sorted(keys_of(a) & gone), [])

    print("\n=== A trade is not new money ===")
    s.add_all([txn(sa, "buy", 1000000, ago(40), instrument_id=inr.id, quantity=10), txn(sa, "sell", 250000, ago(30), instrument_id=inr.id, quantity=2),
               txn(sa, "dividend", 5000, ago(20), instrument_id=inr.id), txn(sa, "fee", 1200, ago(10))])
    await s.commit()
    check("buys, sells, dividends and fees leave it not assessed", (await read())["headline"]["net_new_money"], None)

    print("\n=== Recorded money movements, each once ===")
    deposit = lambda acc, amount, day, **kw: new(IncomingDeposit, firm_id=firm.id, account_id=acc.id, method="wire", amount=amount,  # noqa: E731
                                                 received_on=day, evidence="custodian credit", recorded_by="ops", **kw)
    s.add_all([
        deposit(sa, 500000, ago(50)),
        deposit(sa, 20000, ago(45), returned_on=ago(43), return_code="R01", return_evidence="notice"),
        deposit(sa, 777000, ago(500)),                                                   # before the period
        txn(sa, "deposit", 500000, ago(49)),                                             # the same money, on the ledger too
        txn(sa, "withdrawal", 80000, ago(25), lineage={"request_id": str(uuid.uuid4())}),  # a paid cash request
        txn(ia, "transfer_out", 60000, ago(24), instrument_id=inr.id, quantity=1, lineage={"exit_id": "e1"}),
        txn(ia, "transfer_out", 15000, ago(22), lineage={"exit_id": "e2"}),              # to another of the firm's accounts
        txn(ma, "transfer_in", 15000, ago(22), lineage={"exit_id": "e2"}),
        txn(ia, "transfer_out", 0, ago(21), instrument_id=inr.id, quantity=3, lineage={"exit_id": "e3"}),   # no price that day
    ])
    case = await add(new(OnboardingCase, firm_id=firm.id, prospect_name="Mehta", status="approved", materialized={"household_id": str(mehta.id)}))
    received = await add(new(TransferRequest, firm_id=firm.id, case_id=case.id, transfer_type="acat", direction="in", amount=300000, status="settled"))
    unfiled = await add(new(TransferRequest, firm_id=firm.id, case_id=case.id, transfer_type="wire", direction="in", amount=444000, status="settled"))
    novalue = await add(new(TransferRequest, firm_id=firm.id, case_id=case.id, transfer_type="acat", direction="in", amount=None,
                            asset_description="Fund units", status="settled"))
    for t, day in ((received, ago(15)), (novalue, ago(14))):
        s.add(new(TransferFileEntry, firm_id=firm.id, transfer_id=t.id, kind="received", on=day, detail={}, evidence="statement", recorded_by="ops"))
    await s.commit()
    flows = (await read())["practice"]["growth"]["net_new_money"]
    check("money in: both deposits in the period, the ledger's copy once", flows["money_in"], 520000.0)
    check("the returned deposit comes off", flows["returned"], 20000.0)
    check("the payment out", flows["payments_out"], 80000.0)
    check("the transfer received on file; one with no receipt is not counted", flows["transfers_in"], 300000.0)
    check("the transfer out; the move between the firm's accounts is neither", flows["transfers_out"], 60000.0)
    check("net", flows["net"], 520000.0 - 20000 - 80000 + 300000 - 60000)
    check("what has no value is listed, not counted as nothing", sorted((u["kind"], u["what"]) for u in flows["unvalued"]),
          [("transfers_in", "Fund units"), ("transfers_out", "INFUND")])
    s.add(txn(sa, "buy", 9000000, ago(2), instrument_id=inr.id, quantity=90))
    await s.commit()
    check("a trade changes no net new money", (await read())["headline"]["net_new_money"], flows["net"])
    usd = await add(new(Account, firm_id=firm.id, mandate_id=sm.id, name="Dollar", currency="USD", cash_balance=0))
    s.add(deposit(usd, 5, ago(3)))
    await s.commit()
    again = (await read())["practice"]["growth"]["net_new_money"]
    check("a movement in another currency is counted and left out", (again["other_currency"], again["net"]), (1, flows["net"]))

    print("\n=== Fees are the invoices on file ===")
    run = await add(new(BillingRun, firm_id=firm.id, as_of=today, status="issued"))
    n = iter(range(100))

    def bill(home, amount, issued_days_ago, **kw):
        return new(Invoice, firm_id=firm.id, run_id=run.id, invoice_number=f"INV-{next(n)}", household_id=home.id, mandate_name="m",
                   period_start=ago(issued_days_ago + 90), period_end=ago(issued_days_ago), amount=amount,
                   currency=kw.pop("currency", "INR"), kind=kw.pop("kind", "invoice"), status=kw.pop("status", "issued"),
                   issued_at=utcnow() - timedelta(days=issued_days_ago), **kw)

    s.add_all([bill(sharma, 12000, 20, status="debited"), bill(iyer, 8000, 20, debit_status="insufficient_cash"),
               bill(sharma, 3000, 12, status="credited"), bill(sharma, -3000, 11, kind="credit_note"),
               bill(sharma, 50000, 400), bill(sharma, 999, 5, status="held"), bill(sharma, 70, 5, currency="USD")])
    await s.commit()
    a = await read()
    fees = a["practice"]["fees"]
    check("billed in the period, less the credit note", a["headline"]["fees_billed"], 20000.0)
    check("by segment, from the same invoices", fees["by_segment"], {"private_wealth": 12000.0, "mass_affluent": 8000.0})
    check("unpaid and held as they stand; another currency counted", (fees["unpaid"], fees["held"], fees["other_currency"]), (8000.0, 999.0, 1))
    clients = {c["household"]: c["fees_billed"] for c in a["client_intelligence"]["clients"]}
    check("a client's fee is what was billed to them", clients, {"Sharma": 12000.0, "Iyer": 8000.0, "Mehta": None})
    check("billing changes no cost, margin or lifetime value", set(a["practice"]["profitability"].values()), {None})

    print("\n=== Wallet share and the scout read what is on file ===")
    scout = WalletShareScoutAgent()

    async def raised():
        ctx = AgentContext(session=s, firm=firm, run=None, tier=scout.default_tier, guardrails={}, config={}, subject=Subject("firm", None, "Firm"))

        async def none(*_a, **_k):
            return []

        scout._underperforming = none
        drafts = []
        sensed = await scout.sense(ctx)
        import app.agents.wallet_share_scout as module

        async def words(_ctx, **kw):
            return kw["fallback"]

        module.narrate, keep = words, module.narrate
        try:
            drafts = await scout.think(ctx, sensed)
        finally:
            module.narrate = keep
        return drafts

    check("with nothing held away on file the scout raises nothing", len(await raised()), 0)
    run_row = await add(new(AgentRun, firm_id=firm.id, agent_key="wallet_share_scout", status="completed", tier="tier_1", trigger="manual", context={}))

    def old(home, held, status=RecommendationStatus.PROPOSED, **payload):
        return new(Recommendation, firm_id=firm.id, run_id=run_row.id, agent_key="wallet_share_scout", tier="tier_1", status=status,
                   title=f"Consolidation opportunity - {held} held away - {home.name}", summary="s", subject_type="household",
                   subject_id=home.id, subject_label=home.name, payload={"signal": "wallet_share", "held_away": held, **payload})

    guessed = await add(old(iyer, 818181.82))
    done = await add(old(mehta, 400000.0, RecommendationStatus.EXECUTED))
    s.add(new(BalanceItem, firm_id=firm.id, household_id=sharma.id, person_id=sp.id, side="asset", kind="held_away_investment",
              name="Other broker", amount=3000000, currency="INR", status="current", source_document="statement",
              as_of=ago(30), recorded_by="adviser"))
    await s.commit()
    a = await read()
    w = a["client_intelligence"]["wallet_share"]
    book = {c["household"]: c["aum"] for c in a["client_intelligence"]["clients"]}["Sharma"]
    check("the share is over the household with something on file", (w["households_on_file"], w["households_not_assessed"], [x["household"] for x in w["by_household"]]), (1, 2, ["Sharma"]))
    check("  and is its own arithmetic", (a["headline"]["held_away_on_file"], a["headline"]["wallet_share_on_file"]), (3000000.0, round(book / (book + 3000000), 4)))
    drafts = await raised()
    check("the scout raises the household with it on file, saying so", [(d.subject.label, d.payload["held_away"], d.payload["held_away_basis"]) for d in drafts], [("Sharma", 3000000.0, "on_file")])
    check("  and calls nothing an estimate", any("estimat" in (d.summary + d.rationale).lower() for d in drafts), False)
    found = await old_estimates.find(s, firm.id)
    check("proposals on the old guess are listed, open and decided", sorted((p["household"], p["status"]) for p in found), [("Iyer", "proposed"), ("Mehta", "executed")])
    lines = await analytics_estimates_backfill.run(s, firm, expire=False)
    await s.refresh(guessed)
    check("a read-only run closes nothing", (lines[0].startswith("Undecided proposals on a figure not on file: 1"), str(guessed.status)), (True, "proposed"))
    lines = await analytics_estimates_backfill.run(s, firm, expire=True)
    await s.commit()
    await s.refresh(guessed)
    await s.refresh(done)
    check("--expire closes the undecided one and leaves the decided one", (str(guessed.status), str(done.status), lines[0]), ("expired", "executed", "Undecided proposals closed: 1"))
    check("a second run finds nothing to close", (await analytics_estimates_backfill.run(s, firm, expire=True))[0], "Undecided proposals closed: 0")

    print("\n=== India: no tax figure; each household beside its own benchmark ===")
    a = await read()
    pf = a["portfolio"]
    check("no tax block and no tax or harvest figure in any layer but the book's own signals",
          sorted(k for k in keys_of(a) if "tax" in k.lower() or "harvest" in k.lower()), [])
    check("no loss-harvest signal worked from average cost", ("loss_harvest" in a["advice"]["opportunities"]["by_kind"], any("Harvest" in o["title"] for o in a["advice"]["opportunities"]["items"])), (False, False))
    p = pf["performance"]
    check("unrealised gains and losses are value less cost on file", (p["unrealised_gains"], p["unrealised_losses"], p["holdings_without_cost"]), (150000.0, 100000.0, 1))
    check("the book has no benchmark of its own", sorted({"benchmark_return", "alpha", "benchmark_symbol"} & set(p)), [])
    rows = {r["household"]: r for r in p["against_benchmarks"]}
    own = await performance.household_performance(s, sharma.id, firm_id=firm.id)
    check("a matched household reads what its own page reads", (rows["Sharma"]["return"], rows["Sharma"]["benchmark_return"], rows["Sharma"]["alpha"]), (own["twr"], own["benchmark_return"], own["alpha"]))
    check("  both measured", (rows["Sharma"]["return"] is not None, rows["Sharma"]["benchmark_return"] is not None), (True, True))
    check("  over its own window", (rows["Sharma"]["from"], rows["Sharma"]["to"]), (own["start"], own["end"]))
    check("  named", (rows["Sharma"]["benchmark"], rows["Sharma"]["not_compared"] in (None, "not_like_with_like")), ("INIDX", True))
    check("a dollar benchmark against rupees is not compared", (rows["Iyer"]["not_compared"], rows["Iyer"]["alpha"], rows["Iyer"]["benchmark_return"]), ("other_currency", None, None))
    check("an account with no benchmark is named and no difference shown", (rows["Mehta"]["not_compared"], rows["Mehta"]["alpha"], rows["Mehta"]["uncovered_accounts"]), ("accounts_without_benchmark", None, ["Mehta side account"]))
    check("the risk estimate says whose returns", pf["risk"]["returns_basis"] in ("firm", "market", "platform"), True)

    print("\n=== No scores, no invented savings, nobody else's decisions ===")
    contact = a["advice"]["contact"]
    check("contact is counted from the record", (contact["no_meeting_on_record"], contact["no_client_message"]), (3, 3))
    check("  with no score or level", sorted(keys_of(contact) & {"risk", "level", "score", "sentiment", "factors"}), [])
    ob = await api.get_onboarding_metrics(firm=other, db=s)
    check("no finished case: no yield, cycle time or NIGO rate", (ob["first_pass_yield"], ob["cycle_time"]["overall_p50_days"], ob["nigo"]["rate"]), (None, None, None))
    empty = await overview.compute_all(s, (await add(new(Firm, name="Empty", slug="empty", base_currency="INR", jurisdiction="IN"))).id)
    dq = empty["risk_data"]["data_quality"]
    check("no holdings: data quality, return, risk and shares are not assessed",
          (dq["score"], dq["completeness"], empty["headline"]["total_return"], empty["portfolio"]["risk"]["expected_return"], empty["portfolio"]["esg"]["alignment_score"],
           empty["portfolio"]["alternatives"]["pct_of_book"], empty["portfolio"]["performance"]["unrealised_gain"], empty["practice"]["growth"]["nigo_rate"],
           empty["practice"]["book_integration"]["reconciliation_progress"]), (None,) * 9)
    s.add_all([new(SurveillanceFlag, firm_id=firm.id, category="conduct", severity="low", finding="open"),
               new(SurveillanceFlag, firm_id=firm.id, category="conduct", severity="low", finding="closed", resolved=True)])
    client_run = await add(new(AgentRun, firm_id=firm.id, agent_key="client_care", status="completed", tier="tier_2", trigger="manual", context={}))
    for status in (RecommendationStatus.EXECUTED, RecommendationStatus.DISMISSED):
        s.add(new(Recommendation, firm_id=firm.id, run_id=client_run.id, agent_key="client_care", tier="tier_2", status=status,
                  title="t", summary="s", decided_by=anil.id, decided_at=utcnow()))
    s.add_all([new(Meeting, firm_id=firm.id, household_id=sharma.id, title="Held", scheduled_at=utcnow() - timedelta(days=5)),
               new(Meeting, firm_id=firm.id, household_id=sharma.id, title="To come", scheduled_at=utcnow() + timedelta(days=5))])
    from app.models.graph import RelationshipEdge

    s.add(new(RelationshipEdge, firm_id=firm.id, kind="adviser", from_type="user", from_id=anil.id, to_type="household", to_id=sharma.id))
    await s.commit()
    a = await read()
    check("a resolved flag is not an open one", a["risk_data"]["conduct"]["open_flags"], 1)
    adoption = (await api.get_adoption(firm=firm, db=s))["summary"]
    check("hours count decisions, never runs, at the stated estimate", (adoption["total_decisions"], adoption["hours_reclaimed"], adoption["minutes_per_decision"]), (3, round(3 * 25 / 60, 1), 25))
    check("  the same as practice reads", a["practice"]["capacity"]["hours_reclaimed"], adoption["hours_reclaimed"])
    check("  and no cost displaced", sorted(k for k in adoption if "cost" in k or "saved" in k), [])
    cards = {c["adviser_name"]: c for c in (await api.get_scorecards(firm=firm, db=s))["scorecards"]}
    check("each adviser's approvals are their own", (cards["Anil"]["recs_approved_90d"], cards["Bela"]["recs_approved_90d"]), (1, 0))
    check("a meeting still to come is not counted", cards["Anil"]["meetings_90d"], 1)

    print("\n=== The conversation says the same ===")
    tool = TOOLS["read_analytics"]
    check("read-only, no client", (tool.change_state, "read_analytics" in tools_for_role(R.CLIENT)), (ToolChangeState.NO, False))
    check("its roles are unchanged", sorted(r.value for r in tool.roles_required), ["admin", "adviser", "branch_leader", "portfolio_team", "research_cio"])
    check("its description promises no removed figure", any(w in tool.description for w in ("consolidation opportunity", "fee revenue and margin", "high attrition risk")), False)
    out = await ToolExecutors(s, anil.id, R.ADVISER, firm.id).execute("read_analytics", {})
    h = out["headline"]
    check("the card's headline", (h["fees_billed"], h["net_new_money"], h["held_away_on_file"], h["margin"], h["lifetime_value"]), (20000.0, flows["net"], 3000000.0, None, None))
    check("  none of the old keys, so an old answer's cannot pass for today's", sorted(set(h) & gone), [])
    check("  a basis only beside a figure that is there", all(h[k] is not None for k in out["bases"]), True)
    say = out["message"]
    check("the sentence writes money as India does", "₹20,000" in say and "₹30,00,000" in say, True)
    check("  and says what is not assessed", "Cost to serve, margin, lifetime value and attrition risk are not assessed" in say, True)
    check("  and that trades are not new money", "trades not counted" in say, True)
    theirs_out = await ToolExecutors(s, uuid.uuid4(), R.ADVISER, other.id).execute("read_analytics", {})
    check("another firm reads its own money only", (theirs_out["headline"]["net_new_money"], theirs_out["headline"]["fees_billed"], theirs_out["headline"]["held_away_on_file"]), (999999.0, None, None))


def source() -> None:
    print("\n=== No surface keeps a removed figure or rate ===")
    core = ROOT / "backend" / "app"
    check("the hard-coded rate card is gone", (core / "aurea_core" / "analytics" / "assumptions.py").exists(), False)
    code = "".join(p.read_text(encoding="utf-8") for p in [*(core / "aurea_core" / "analytics").glob("*.py"), core / "agents" / "wallet_share_scout.py"])
    check("no rate, cost or share is hard-coded", [w for w in ("FEE_SCHEDULE", "COST_BASE", "TENURE_YEARS", "WALLET_SHARE_DEFAULT", "* 0.28", "RATE_USD", "value_tier") if w in code], [])
    web = ROOT / "frontend"
    screens = {n: (web / n).read_text(encoding="utf-8") for n in (
        "components/views/AnalyticsView.tsx", "app/workspace/components/artifacts/PageReadCards.tsx")}
    old = ("fee_revenue", "firm_margin", "consolidation_opportunity", "net_new_assets", "estimated_tax_alpha", "tax_alpha", "clv_segmentation",
           "lifetime_value)", "attrition_high", "cost_displaced", "firm_wallet_share", "referral_ready", "engagement.avg")
    check("no page or card reads one", sorted({w for text in screens.values() for w in old if w in text}), [])
    tile = (web / "components/views/ClientView.tsx").read_text(encoding="utf-8")
    check("the client's wallet-share tile says not assessed", "Not assessed" in tile.split("function WalletShareTile")[1].split("function NextReviewChip")[0], True)


def main() -> int:
    asyncio.run(behaviour())
    source()
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    try:
        code = main()
    except BaseException:
        traceback.print_exc()
        code = 1
    sys.stdout.flush()
    sys.stderr.flush()
    # A failed run can leave the aiosqlite thread open, which would hang the process instead of failing it.
    os._exit(code)
