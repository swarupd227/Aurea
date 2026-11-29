"""Prove the NAV day is right and shown before the order (B-464, India L200-4 section 3).

  - every mutual fund purchase takes the NAV of the day its funds were realised, whatever its amount: a Rs 10,000 purchase with no
    realisation day is "not assessed", and with one the NAV is the later day. The retired Rs 2 lakh line is read by nothing
  - "if sent now": 2:50 pm and 3:10 pm, the cut-off minute, a Friday and a weekend, a liquid scheme at 1:30 pm, the firm's day and
    not the server's; a recorded cut-off moves the day and reads "recorded", otherwise "assumed"
  - which rule a scheme reads under comes from what is on file and never its name; with nothing to tell, both days are shown
  - the Confirm card of a direct order, of approving a proposal and of recording the client's consent each show the day, name
    "assumed" and write nothing; nothing outside India, and nothing for a share
  - the demonstration orders carry their realisation days; a firm seeded before gains them once, and a person's record stays

Builds small firms and the Indian demonstration firm (invented prices, no network) on a throwaway SQLite database.

    python -m tests.verify_nav_day
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents import drift_rebalancing as drift
from app.atlas import runtime
from app.atlas.base import Subject
from app.aurea_core import anchor_map, counsel_review, firm_time, law_figures, mf_figures, mf_orders, nav_day, risk_profile, scheme_facts
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, TOOLS, tools_for_role
from app.llm.embeddings import embedding_service
from app.llm.executors import ToolExecutors
from app.models.consent_registry import ConsentRecord
from app.models.enums import AgentKey, HumanAction, MarketType, UserRole
from app.models.governance import Recommendation
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.india_batch_c import MfOrderRecord
from app.models.india_rem_e import AgreementContent, MfFigure
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, TargetAllocation, TaxLot
from app.models.scheme_facts import SchemeFact
from app.models.tenant import Firm
from app.models.trading import Order
from seed import india_batch_c, india_demo

R = UserRole
PASS, FAIL = [], []
WED = date(2026, 11, 25)       # a Wednesday
FRI, SAT, MON = date(2026, 11, 27), date(2026, 11, 28), date(2026, 11, 30)


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


def ist(day: date, hhmm: str) -> datetime:
    """A moment on the Indian clock, as the UTC instant the server holds."""
    h, m = (int(x) for x in hhmm.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=timezone.utc) - timedelta(hours=5, minutes=30)


def rule_checks() -> None:
    print("\n=== Every purchase takes the realisation day ===")

    def rule(**kw):
        base = dict(side="buy", rule="standard", order_on=WED, order_time="10:30", funds_realised_on=None, today=WED)
        return mf_orders.nav_date_for(**{**base, **kw})

    none = rule()
    check("a purchase with no realisation day is not assessed", (none["state"], none["nav_date"], "every purchase" in none["needs"]),
          ("not_assessed", None, True))
    check("with one, the NAV is the later day", rule(funds_realised_on=WED + timedelta(days=1))["nav_date"], WED + timedelta(days=1))
    check("funds in before the order was taken: the cut-off day", rule(funds_realised_on=WED - timedelta(days=1))["nav_date"], WED)
    check("2:50 pm with funds in: that day", rule(order_time="14:50", funds_realised_on=WED)["nav_date"], WED)
    check("3:10 pm with funds in: the next day", rule(order_time="15:10", funds_realised_on=WED)["nav_date"], WED + timedelta(days=1))
    check("a redemption needs no realisation day", rule(side="sell")["nav_date"], WED)
    check("the retired amount line is no figure, and the rule is one", ("in_mf_large_amount" in law_figures.VERSIONS,
          law_figures.get(mf_orders.REALISATION).unit, law_figures.get(mf_orders.REALISATION).value), (False, "rule", None))
    source = law_figures.get(mf_orders.REALISATION).source
    check("the rule says it is assumed, what it was read from and to verify",
          (source.startswith("ASSUMED: "), "L200-4 India edition" in source, "verify" in source, "circular was not read" in source),
          (True, True, True, True))
    check("it is on the anchor map and not among the figures a firm records",
          (mf_orders.REALISATION in anchor_map.KEYS, mf_orders.REALISATION in mf_figures.FIGURES, len(mf_figures.FIGURES)), (True, False, 3))


async def main() -> int:
    rule_checks()
    embedding_service._tried = True

    async def _no_research(*a, **k):
        return []

    async def _fallback(ctx, *, fallback, **k):
        return fallback

    drift.knowledge.retrieve = _no_research
    drift.narrate = _fallback

    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            zero = {"fee_bps": 0, "fee_minimum": 0}
            india = Firm(id=uuid.uuid4(), name="Ganga", slug="ganga", jurisdiction="IN", regulator="SEBI", base_currency="INR",
                         settings={"timezone": "Asia/Kolkata", "demonstration": True,
                                   "licences": ["investment_adviser", "pms_discretionary"], "execution": zero})
            other = Firm(id=uuid.uuid4(), name="Other", slug="other", jurisdiction="IN", base_currency="INR",
                         settings={"timezone": "Asia/Kolkata"})
            nz = Firm(id=uuid.uuid4(), name="Tui", slug="tui", jurisdiction="NZ", regulator="FMA", base_currency="NZD",
                      settings={"execution": zero})
            s.add_all([india, other, nz])
            await s.flush()
            today = firm_time.today(india)
            users = {}
            for key, role, f in (("ann", R.ADVISER, india), ("cora", R.COMPLIANCE, india), ("ops", R.OPERATIONS, india),
                                 ("nann", R.ADVISER, nz)):
                users[key] = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t.test", full_name=key.title(), hashed_password="x",
                                  role=role, is_active=True)
                s.add(users[key])
            await s.flush()
            ann = users["ann"]

            def ex(u):
                return ToolExecutors(s, u.id, u.role, u.firm_id)

            async def card(u, tool, inputs) -> list[tuple[str, str]]:
                return [(r["label"], r["value"]) for r in (await ex(u).preview_change(tool, inputs))["rows"]]

            def navs(rows) -> list[str]:
                return [v for k, v in rows if k == nav_day.LABEL]

            async def count(model) -> int:
                return (await s.execute(select(func.count()).select_from(model))).scalar_one()

            async def instrument(f, symbol, cls, tags, name=None):
                i = Instrument(id=uuid.uuid4(), firm_id=f.id, symbol=symbol, name=name or symbol, asset_class=cls,
                               market_type=MarketType.PUBLIC, currency=f.base_currency, values_tags=tags)
                s.add(i)
                await s.flush()
                s.add(Price(firm_id=f.id, instrument_id=i.id, as_of=today, close=100, currency=f.base_currency, source="amfi", is_real=True))
                return i

            def tags(code, **extra):
                return {"tax_class": "equity_fund", "amfi_code": code, "fund_plan": "direct", **extra}

            fund = await instrument(india, "FUND", "equity", tags("100001"))
            debt = await instrument(india, "DEBT", "fixed_income", tags("100002"), name="A Liquid Sounding Fund")
            heading = await instrument(india, "HEAD", "fixed_income", tags("100003", amfi_category="Open Ended Schemes(Debt Scheme - Liquid Fund)"))
            overnight = await instrument(india, "OVER", "cash", tags("100004", amfi_category="Open Ended Schemes(Debt Scheme - Overnight Fund)"))
            corp = await instrument(india, "CORP", "fixed_income", tags("100005", amfi_category="Open Ended Schemes(Debt Scheme - Corporate Bond Fund)"))
            recorded = await instrument(india, "REC", "fixed_income", tags("100006", amfi_category="Open Ended Schemes(Debt Scheme - Corporate Bond Fund)"))
            share = await instrument(india, "SHARE.NS", "equity", {"tax_class": "listed_equity"})
            nz_eq = await instrument(nz, "NZFUND", "equity", tags("100007"))
            s.add(SchemeFact(firm_id=india.id, instrument_id=recorded.id, as_of=today - timedelta(days=5), document="Scheme document on file",
                             debt_kind="liquid", recorded_by="r", recorded_by_role="research_cio"))
            await s.flush()

            print("\n=== Which rule a scheme reads under: what is on file, never a name ===")
            facts = await scheme_facts.standing(s, firm_id=india.id)
            check("a recorded debt kind stands over AMFI's heading",
                  (nav_day.rule_of(recorded, facts.get(recorded.id))[0], "Scheme document on file" in nav_day.rule_of(recorded, facts.get(recorded.id))[1]),
                  ("liquid_overnight", True))
            check("AMFI's liquid, overnight and corporate bond headings",
                  [nav_day.rule_of(i)[0] for i in (heading, overnight, corp)], ["liquid_overnight", "liquid_overnight", "standard"])
            check("an equity scheme is a standard one", nav_day.rule_of(fund)[0], "standard")
            check("a debt scheme with nothing on file is not decided, whatever its name says", nav_day.rule_of(debt), (None, nav_day.NO_CATEGORY))

            print("\n=== If sent now ===")

            async def one(symbol, side, at):
                found = await nav_day.for_orders(s, india, [{"symbol": symbol, "side": side}], at=at)
                return found["orders"][0]["options"][0]

            early, late = await one("FUND", "buy", ist(WED, "14:50")), await one("FUND", "buy", ist(WED, "15:10"))
            check("a purchase at 2:50 pm: that day, if funds are in by 3:00 pm",
                  (early["nav_day"], early["in_time"], early["funds_by"]), (WED.isoformat(), True, f"{WED.isoformat()} 3:00 pm"))
            check("a purchase at 3:10 pm: the next day, funds by 3:00 pm that day",
                  (late["nav_day"], late["in_time"], late["funds_by"]),
                  ((WED + timedelta(days=1)).isoformat(), False, f"{(WED + timedelta(days=1)).isoformat()} 3:00 pm"))
            check("on the cut-off minute: still that day", (await one("FUND", "buy", ist(WED, "15:00")))["nav_day"], WED.isoformat())
            sale = await one("FUND", "sell", ist(WED, "14:50"))
            check("a redemption has no funds to realise", (sale["nav_day"], sale["funds_by"]), (WED.isoformat(), None))
            check("Friday afternoon and a Saturday: Monday",
                  [(await one("FUND", "sell", ist(FRI, "15:10")))["nav_day"], (await one("FUND", "sell", ist(SAT, "10:00")))["nav_day"]],
                  [MON.isoformat(), MON.isoformat()])
            check("a liquid purchase at 1:20 pm and 1:40 pm",
                  [(await one("HEAD", "buy", ist(WED, t)))["nav_day"] for t in ("13:20", "13:40")],
                  [WED.isoformat(), (WED + timedelta(days=1)).isoformat()])
            check("a liquid redemption at 1:40 pm is in time for 3:00 pm", (await one("HEAD", "sell", ist(WED, "13:40")))["nav_day"], WED.isoformat())
            night = await nav_day.for_orders(s, india, [{"symbol": "FUND", "side": "sell"}], at=datetime(2026, 11, 25, 20, 0, tzinfo=timezone.utc))
            check("the firm's day, not the server's", (night["day"], night["time"]), ((WED + timedelta(days=1)).isoformat(), "1:30 am"))
            unknown = await nav_day.for_orders(s, india, [{"symbol": "DEBT", "side": "buy"}], at=ist(WED, "14:00"))
            row = unknown["orders"][0]
            check("an undecided scheme shows both days and chooses none",
                  (row["rule"], [(o["rule"], o["nav_day"]) for o in row["options"]]),
                  (None, [("standard", WED.isoformat()), ("liquid_overnight", (WED + timedelta(days=1)).isoformat())]))
            words = nav_day.order_words(row)
            check("and says it is not assessed", ("not assessed" in words, "standard cut-off 3:00 pm" in words, "liquid or overnight cut-off 1:30 pm" in words),
                  (True, True, True))
            check("a share, a sale of nothing and another firm's symbol give no rows",
                  (await nav_day.for_orders(s, india, [{"symbol": "SHARE.NS", "side": "buy"}]), await nav_day.for_orders(s, india, []),
                   await nav_day.for_orders(s, other, [{"symbol": "FUND", "side": "buy"}])), (None, None, None))
            check("outside India there is none", await nav_day.card_rows(s, nz, [{"symbol": "NZFUND", "side": "buy"}]), [])

            print("\n=== The card rows name what is assumed ===")
            rows = await nav_day.card_rows(s, india, [{"symbol": "FUND", "side": "buy"}], at=ist(WED, "14:50"))
            said = dict(rows)
            check("the day, the funds condition and the assumed cut-off",
                  all(x in said[nav_day.LABEL] for x in ("Buy FUND", "25 November 2026", "if funds are realised by 3:00 pm", "assumed")), True)
            check("the realisation rule is assumed and counsel has not reviewed it",
                  ("Rule assumed" in said["Funds realised"], "Counsel: " + counsel_review.STATES["not_reviewed"].lower() in said["Funds realised"]),
                  (True, True))
            check("when it was worked, and that no fund holiday list is recorded",
                  ("2:50 pm" in said["Worked at"], "no fund holiday list is recorded" in said["Worked at"], "consent" in said["Worked at"]), (True, True, False))
            check("the paper venue says its fill may not be that day's NAV", said["Paper fill"], nav_day.PAPER)
            after = dict(await nav_day.card_rows(s, india, [{"symbol": "FUND", "side": "sell"}], at=ist(WED, "15:10"), waits=True))
            check("a redemption after the cut-off says so, has no funds row, and waits for consent",
                  ("sent after the cut-off" in after[nav_day.LABEL], "Funds realised" in after, "consent" in after["Worked at"]), (True, False, True))
            weekend = dict(await nav_day.card_rows(s, india, [{"symbol": "FUND", "side": "sell"}], at=ist(SAT, "10:00")))
            check("a weekend is not a business day", "not a business day" in weekend[nav_day.LABEL], True)

            print("\n=== A recorded cut-off moves the day ===")
            s.add(MfFigure(firm_id=india.id, figure_key="in_mf_large_amount", value=100_000, source="An old line, recorded before", as_of=today,
                           reason="Before the line was retired", recorded_by="t"))
            await s.flush()
            check("a row stored under the retired line is read by nothing",
                  (await mf_figures.values(s, india), [f["key"] for f in (await mf_figures.overview(s, india))["figures"]]),
                  ({}, list(mf_figures.FIGURES)))
            await mf_figures.record(s, india, R.COMPLIANCE, by="cora", figure_key="in_mf_cutoff_standard", value="14:00",
                                    source="An invented circular for this check", as_of=today, reason="Testing the preview")
            moved = dict(await nav_day.card_rows(s, india, [{"symbol": "FUND", "side": "buy"}], at=ist(WED, "14:50")))[nav_day.LABEL]
            check("2:50 pm is now after the recorded 2:00 pm, and reads recorded",
                  ("26 November 2026" in moved, "cut-off 2:00 pm, recorded: An invented circular" in moved), (True, True))

            print("\n=== The clock and the read tool ===")
            clock = await nav_day.clock(s, india, at=ist(WED, "14:30"))
            by = {(r["rule"], r["side"]): (r["nav_day"], r["cutoff"], r["cutoff_state"]) for r in clock["rows"]}
            check("four kinds of order", by, {
                ("standard", "buy"): ((WED + timedelta(days=1)).isoformat(), "2:00 pm", "recorded"),
                ("standard", "sell"): ((WED + timedelta(days=1)).isoformat(), "2:00 pm", "recorded"),
                ("liquid_overnight", "buy"): ((WED + timedelta(days=1)).isoformat(), "1:30 pm", "assumed"),
                ("liquid_overnight", "sell"): (WED.isoformat(), "3:00 pm", "assumed")})
            read = await ex(ann).execute("read_mf_orders", {})
            check("the read tool carries it and says it, naming assumed",
                  (len(read["if_sent_now"]["rows"]), "If sent now" in read["message"], "assumed" in read["message"],
                   mf_orders.REALISATION in [f["key"] for f in read["figures"]]), (4, True, True, True))
            check("the tool says it answers that question, and no client holds it",
                  ("if_sent_now" in TOOLS["read_mf_orders"].description, "read_mf_orders" in CLIENT_TOOLS,
                   "read_mf_orders" in [getattr(t, "key", t) for t in tools_for_role(R.CLIENT)]), (True, False, False))
            check("no tool description names the retired line",
                  [k for k, t in TOOLS.items() if "in_mf_large_amount" in t.description or "large-purchase line" in t.description
                   or any("in_mf_large_amount" in i.description for i in t.inputs)], [])

            print("\n=== A Rs 10,000 order on the book ===")

            async def family(f, name):
                h = Household(id=uuid.uuid4(), firm_id=f.id, name=name, values={})
                s.add(h)
                await s.flush()
                return h

            async def book(f, h, name, model_id=None, *, track=None, holdings=(), cash=0):
                p = Person(id=uuid.uuid4(), firm_id=f.id, household_id=h.id, full_name=name,
                           profile={"tax": {"regime": "new", "marginal_rate": 0.30, "annual_income": 6_000_000}})
                s.add(p)
                await s.flush()
                m = Mandate(id=uuid.uuid4(), firm_id=f.id, person_id=p.id, name=f"{name} managed", mandate_type="advisory",
                            model_portfolio_id=model_id, suitability={"capacity_for_loss": "high"},
                            constraints={"service_track": track} if track else {})
                s.add(m)
                await s.flush()
                a = Account(id=uuid.uuid4(), firm_id=f.id, mandate_id=m.id, name=f"{name} demat", currency=f.base_currency,
                            custodian="CDSL", cash_balance=cash)
                s.add(a)
                await s.flush()
                for i, units in holdings:
                    held = Holding(id=uuid.uuid4(), firm_id=f.id, account_id=a.id, instrument_id=i.id, quantity=units,
                                   market_value=units * 100, cost_basis=units * 80)
                    s.add(held)
                    await s.flush()
                    s.add(TaxLot(firm_id=f.id, holding_id=held.id, quantity=units, cost_per_unit=80, acquired_on=today - timedelta(days=800)))
                    await s.flush()
                return m, a

            async def paperwork(f, h, name):
                await risk_profile.submit(s, h.id, {q["key"]: q["options"][1] for q in risk_profile.QUESTIONS},
                                          firm_id=f.id, by="test", role="adviser")
                for kind in ("advisory_agreement", "ai_use_disclosure", "investor_charter", "risk_profile"):
                    s.add(ConsentRecord(firm_id=f.id, household_id=h.id, kind=kind, status="granted", given_by=name,
                                        given_on=firm_time.today(f), method="e_signature", evidence="Signed pack", recorded_by="test"))
                s.add(AgreementContent(firm_id=f.id, household_id=h.id, annexure_a=True, mitc=True, source="person",
                                       source_document="Signed pack", recorded_by="test"))
                await s.flush()

            core = ModelPortfolio(id=uuid.uuid4(), firm_id=india.id, name="ganga core", drift_band=0.05)
            s.add(core)
            await s.flush()
            s.add_all([TargetAllocation(firm_id=india.id, model_id=core.id, asset_class="equity", target_weight=0.5, instrument_id=fund.id),
                       TargetAllocation(firm_id=india.id, model_id=core.id, asset_class="fixed_income", target_weight=0.5, instrument_id=debt.id)])
            sharma = await family(india, "The Sharma Family")
            await paperwork(india, sharma, "Rajesh")
            m_pms, a_pms = await book(india, sharma, "Meera", track="pms_discretionary", cash=50_000)
            m_ia, _ = await book(india, sharma, "Rajesh", core.id, track="investment_adviser", holdings=[(fund, 1000)])
            nz_home = await family(nz, "The Ngata Family")
            nzm, _ = await book(nz, nz_home, "Aroha", cash=50_000)

            day = today - timedelta(days=10)
            while day.weekday() >= 5:
                day -= timedelta(days=1)
            bought = Order(firm_id=india.id, account_id=a_pms.id, instrument_id=fund.id, mandate_id=m_pms.id, side="buy", status="filled",
                           quantity=100, filled_quantity=100, avg_fill_price=100, reason="A purchase for the check")
            s.add(bought)
            await s.flush()
            nxt = day + timedelta(days=1)
            while nxt.weekday() >= 5:
                nxt += timedelta(days=1)
            terms = dict(order_id=bought.id, rail="bse_star_mf", rta="cams", cutoff_rule="standard", order_on=day, order_time="10:30",
                         nav_date_reported=nxt, amount_inr=10_000, document="Rail confirmation, filed")
            await mf_orders.record(s, india, R.OPERATIONS, by="ops", **terms)
            got = (await mf_orders.overview(s, india))["orders"][0]
            check("with no realisation day it is not assessed", (got["amount"], got["state"], got["expected_nav_date"]),
                  (10_000.0, "not_assessed", None))
            await mf_orders.record(s, india, R.OPERATIONS, by="ops", **{**terms, "funds_realised_on": nxt, "reason": "Realisation day received"})
            got = (await mf_orders.overview(s, india))["orders"][0]
            check("with one, the NAV is the later day", (got["state"], got["expected_nav_date"]), ("matches", nxt.isoformat()))

            print("\n=== The direct order card ===")
            before = (await count(Order), await count(MfOrderRecord))
            place = {"mandate_id": str(m_pms.id), "reason": "Client asked to invest",
                     "orders": [{"symbol": "FUND", "side": "buy", "quantity": 10}, {"symbol": "SHARE.NS", "side": "buy", "quantity": 5}]}
            shown = await card(ann, "execute_orders", place)
            keys = [k for k, _ in shown]
            check("one row for the fund and none for the share", (len(navs(shown)), "Buy FUND" in navs(shown)[0]), (1, True))
            check("it names recorded or assumed, the rule's review and the paper fill",
                  ("recorded: " in navs(shown)[0], "Rule assumed" in dict(shown)["Funds realised"], "Paper fill" in keys, "Venue" in keys),
                  (True, True, True, True))
            check("the card writes nothing", (await count(Order), await count(MfOrderRecord)), before)
            share_only = await card(ann, "execute_orders", {**place, "orders": [{"symbol": "SHARE.NS", "side": "buy", "quantity": 5}]})
            check("an order with no fund carries no NAV row", [k for k, _ in share_only if k in (nav_day.LABEL, "Funds realised", "Paper fill")], [])
            nz_card = await card(users["nann"], "execute_orders", {"mandate_id": str(nzm.id), "reason": "Client asked to invest",
                                                                  "orders": [{"symbol": "NZFUND", "side": "buy", "quantity": 1}]})
            check("a New Zealand card is as before", navs(nz_card), [])

            print("\n=== The proposal card and the consent card ===")
            await runtime.run_agent(s, firm=india, agent_key=AgentKey.DRIFT_REBALANCING, subject=Subject("mandate", m_ia.id, m_ia.name),
                                    trigger="manual", require_human=True)
            await s.flush()
            rec = (await s.execute(select(Recommendation).where(Recommendation.subject_id == m_ia.id,
                                                                Recommendation.status == "proposed"))).scalar_one()
            sides = sorted((o["side"], o["symbol"]) for o in rec.payload["order_set"])
            check("the rebalancer proposes a sale of one fund and a purchase of another", sides, [("buy", "DEBT"), ("sell", "FUND")])
            decide = await card(ann, "decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"})
            words = navs(decide)
            check("approval shows each fund order's day", (len(words), any("Buy DEBT: not assessed" in w for w in words),
                                                           any(w.startswith("Sell FUND: ") for w in words)), (2, True, True))
            check("and that the orders wait for consent, with assumed named",
                  ("consent" in dict(decide)["Worked at"], "assumed" in str(words)), (True, True))
            check("a dismissal shows none", navs(await card(ann, "decide_recommendation", {"recommendation_id": str(rec.id), "action": "dismiss"})), [])
            await runtime.decide(s, firm=india, recommendation=rec, action=HumanAction.APPROVE, actor_id=ann.id, actor_label="ann@t.test")
            answer = {"recommendation_id": str(rec.id), "channel": "email", "evidence_ref": "The client's reply, filed"}
            yes = await card(ann, "record_client_consent", {**answer, "given": True})
            check("a yes places them now, and the card shows each day", (len(navs(yes)), "consent" in dict(yes)["Worked at"]), (2, False))
            check("a no shows none", navs(await card(ann, "record_client_consent", {**answer, "given": False})), [])
            check("no card placed anything", (await s.execute(select(func.count()).select_from(Order).where(
                Order.recommendation_id == rec.id))).scalar_one(), 0)

            print("\n=== The demonstration orders ===")
            demo = await india_demo.build(s)
            await s.flush()

            async def standing():
                recs = await mf_orders._latest(s, demo.id)
                return {float(r.amount_inr): r for r in recs.values()}

            async def states():
                ov = await mf_orders.overview(s, demo)
                return {r["amount"]: r["state"] for r in ov["orders"]}

            want = {10_000.0: "matches", 25_000.0: "differs", 500_000.0: "matches", 300_000.0: "not_assessed"}
            check("two match, one differs, one is not assessed", await states(), want)
            check("a new firm needs no correction", await india_batch_c.realisation_days(s, demo), 0)
            # As a firm seeded before B-464 holds them.
            by_amount = await standing()
            for amount in (10_000.0, 25_000.0):
                by_amount[amount].funds_realised_on = None
            await s.flush()
            check("before the correction both read not assessed",
                  [(await states())[a] for a in (10_000.0, 25_000.0)], ["not_assessed", "not_assessed"])
            held, n0 = await count(Holding), await count(MfOrderRecord)
            check("the backfill step adds two", await india_batch_c.realisation_days(s, demo), 2)
            check("and the readings are right again", await states(), want)
            fixed = await standing()
            check("each appended with a reason, saying it is invented, the earlier row kept",
                  ([("invented" in (fixed[a].reason or ""), india_batch_c.SOURCE in fixed[a].source_document,
                     fixed[a].funds_realised_on == fixed[a].order_on) for a in (10_000.0, 25_000.0)], await count(MfOrderRecord) - n0),
                  ([(True, True, True)] * 2, 2))
            check("a second run adds nothing, and no holding was written",
                  (await india_batch_c.realisation_days(s, demo), await count(Holding)), (0, held))
            # A person's own record with no realisation day is left as they left it.
            theirs = fixed[10_000.0]
            await mf_orders.record(s, demo, R.OPERATIONS, by="a person", order_id=theirs.order_id, rail=theirs.rail, rta=theirs.rta,
                                   cutoff_rule=theirs.cutoff_rule, order_on=theirs.order_on, order_time=theirs.order_time,
                                   nav_date_reported=theirs.nav_date_reported, amount_inr=10_000, document="The confirmation a person read",
                                   funds_realised_on=None, reason="As the confirmation shows it")
            check("a person's record is never overwritten",
                  (await india_batch_c.realisation_days(s, demo), (await standing())[10_000.0].recorded_by), (0, "a person"))
            demo.settings = {**demo.settings, "demonstration": False}
            check("a firm that is not a demonstration is left alone", await india_batch_c.realisation_days(s, demo), 0)
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for label in FAIL:
        print(f"  FAILED: {label}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
