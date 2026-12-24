"""Prove the proof of one piece of advice reads what is on file, in order, and writes nothing.

    python -m tests.verify_advice_proof

Against a throwaway SQLite database (the model and the research store are stubbed), on an Indian firm that holds two licences:

  - a fresh proposal shows its licence and its own ledger entry, and lists no gap before anyone has acted;
  - an adviser's approval shows the consent awaited and no order placed, then the client's yes shows how it was given, who
    recorded it, that it covers the orders as they stand, and the orders on the paper venue, with no gap listed;
  - changed orders after a request read as not covered; a simulated yes says it is simulated; a household with no paperwork reads
    short; an entry changed after it was written fails its own hash and breaks the chain;
  - reading changes no row; another firm gets nothing; a client, a bad id and an id from another firm are refused through the tool;
  - no sentence calls the advice suitable or the firm compliant.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents import drift_rebalancing as drift
from app.atlas import runtime
from app.atlas.base import Subject
from app.aurea_core import advice_proof, firm_time, risk_profile
from app.core.db import Base
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.consent import TradeConsent
from app.models.consent_registry import ConsentRecord
from app.models.enums import AgentKey, HumanAction, MarketType, UserRole
from app.models.governance import LedgerEntry, Recommendation
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.india_rem_e import AgreementContent
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, TargetAllocation, TaxLot
from app.models.tenant import Firm
from app.models.trading import Order

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            async def _no_research(*a, **k):
                return []

            async def _fallback(ctx, *, fallback, **k):
                return fallback

            drift.knowledge.retrieve = _no_research
            drift.narrate = _fallback

            firm = Firm(id=uuid.uuid4(), name="Astra India", slug="india", jurisdiction="IN", regulator="SEBI", base_currency="INR",
                        settings={"timezone": "Asia/Kolkata", "demonstration": True, "licences": ["investment_adviser"],
                                  "execution": {"fee_bps": 0, "fee_minimum": 0}})
            other = Firm(id=uuid.uuid4(), name="Other", slug="other", jurisdiction="IN", regulator="SEBI", base_currency="INR",
                         settings={"licences": ["investment_adviser"]})
            s.add_all([firm, other])
            await s.flush()
            today = firm_time.today(firm)
            adviser = User(id=uuid.uuid4(), firm_id=firm.id, email="a@x", full_name="A", hashed_password="x", role=UserRole.ADVISER)
            client = User(id=uuid.uuid4(), firm_id=firm.id, email="c@x", full_name="C", hashed_password="x", role=UserRole.CLIENT)
            s.add_all([adviser, client])
            await s.flush()

            async def book(name, *, paperwork=True):
                f = firm
                eq = Instrument(id=uuid.uuid4(), firm_id=f.id, symbol=f"EQ{uuid.uuid4().hex[:12]}", name="Equity", asset_class="equity",
                                market_type=MarketType.PUBLIC, currency="INR", values_tags={"tax_class": "listed_equity"})
                fi = Instrument(id=uuid.uuid4(), firm_id=f.id, symbol=f"FI{uuid.uuid4().hex[:12]}", name="Gilt", asset_class="fixed_income",
                                market_type=MarketType.PUBLIC, currency="INR", values_tags={"tax_class": "specified_fund"})
                s.add_all([eq, fi])
                await s.flush()
                for i in (eq, fi):
                    s.add(Price(firm_id=f.id, instrument_id=i.id, as_of=today, close=100, currency="INR", source="yahoo", is_real=True))
                model = ModelPortfolio(id=uuid.uuid4(), firm_id=f.id, name=f"{name} model", drift_band=0.05)
                s.add(model)
                await s.flush()
                s.add_all([TargetAllocation(firm_id=f.id, model_id=model.id, asset_class="equity", target_weight=0.5, instrument_id=eq.id),
                           TargetAllocation(firm_id=f.id, model_id=model.id, asset_class="fixed_income", target_weight=0.5, instrument_id=fi.id)])
                h = Household(id=uuid.uuid4(), firm_id=f.id, name=name, values={})
                s.add(h)
                await s.flush()
                p = Person(id=uuid.uuid4(), firm_id=f.id, household_id=h.id, full_name=f"{name} client")
                s.add(p)
                await s.flush()
                m = Mandate(id=uuid.uuid4(), firm_id=f.id, person_id=p.id, name=f"{name} mandate", mandate_type="advisory",
                            model_portfolio_id=model.id, suitability={"capacity_for_loss": "high"},
                            constraints={"cgt_budget": 9000000, "service_track": "investment_adviser"})
                s.add(m)
                await s.flush()
                a = Account(id=uuid.uuid4(), firm_id=f.id, mandate_id=m.id, name=f"{name} demat", currency="INR", custodian="CDSL", cash_balance=0)
                s.add(a)
                await s.flush()
                hold = Holding(id=uuid.uuid4(), firm_id=f.id, account_id=a.id, instrument_id=eq.id, quantity=1000, market_value=100000, cost_basis=80000)
                s.add(hold)
                await s.flush()
                s.add(TaxLot(firm_id=f.id, holding_id=hold.id, quantity=1000, cost_per_unit=80, acquired_on=today - timedelta(days=800)))
                await s.flush()
                if paperwork:
                    await risk_profile.submit(s, h.id, {q["key"]: q["options"][1] for q in risk_profile.QUESTIONS},
                                              firm_id=f.id, by="test", role="adviser")
                    for kind in ("advisory_agreement", "ai_use_disclosure", "investor_charter", "risk_profile"):
                        s.add(ConsentRecord(firm_id=f.id, household_id=h.id, kind=kind, status="granted", given_by=name,
                                            given_on=today, method="e_signature", evidence="Signed pack", recorded_by="test"))
                    s.add(AgreementContent(firm_id=f.id, household_id=h.id, annexure_a=True, mitc=True, source="person",
                                           source_document="Signed pack", recorded_by="test"))
                    await s.flush()
                return m

            async def propose(m):
                run = await runtime.run_agent(s, firm=firm, agent_key=AgentKey.DRIFT_REBALANCING,
                                              subject=Subject("mandate", m.id, m.name), trigger="manual", require_human=True)
                await s.flush()
                return (await s.execute(select(Recommendation).where(Recommendation.run_id == run.id))).scalars().first()

            async def approve(rec):
                return await runtime.decide(s, firm=firm, recommendation=rec, action=HumanAction.APPROVE, actor_id=adviser.id,
                                            actor_label=adviser.email)

            async def answer(rec, channel="email", evidence="Email 31 Oct"):
                return await runtime.client_response(s, firm=firm, recommendation=rec, given=True, channel=channel,
                                                     evidence_ref=evidence, note=None, actor_label="a@x")

            async def counts():
                out = []
                for t in (Order, LedgerEntry, TradeConsent, Recommendation):
                    out.append((await s.execute(select(func.count()).select_from(t))).scalar_one())
                return tuple(out)

            def text(v) -> str:
                return advice_proof.message(v)

            print("\n=== A fresh proposal ===")
            m1 = await book("Sharma")
            rec = await propose(m1)
            v = await advice_proof.for_recommendation(s, firm, rec.id)
            check("it says which licence", (v["licence"] or {}).get("key"), "investment_adviser")
            check("its own ledger entries are there, the proposal first", [e["event"] for e in v["ledger"]["entries"]],
                  ["recommendation", "compliance", "surveillance"])
            check("the entry hashes and links", (v["ledger"]["entries"][0]["hashes_to_its_content"], v["ledger"]["entries"][0]["links_to_the_one_before"]), (True, True))
            check("the chain is intact", v["ledger"]["chain"]["valid"], True)
            check("nobody has decided it", v["decision"]["decided_by"], None)
            check("no consent asked yet, and that is not a gap", (v["consent"], v["gaps"]), (None, []))
            check("the paperwork reads met today, and says today", (v["paperwork"]["met"], v["paperwork"]["as_of"]), (True, today.isoformat()))

            print("\n=== Approved, the client's answer awaited ===")
            rec = await approve(rec)
            v = await advice_proof.for_recommendation(s, firm, rec.id)
            check("it names who decided", v["decision"]["decided_by"], "a@x")
            check("the consent is awaited", v["consent"]["status"], "awaiting")
            check("no order was placed", v["orders"]["count"], 0)
            check("the gap says the consent is awaited", any("consent is awaited" in g for g in v["gaps"]), True)
            check("the ledger holds the proposal and the decision", [e["event"] for e in v["ledger"]["entries"]][-1], "decision")

            print("\n=== Changed orders ===")
            payload = dict(rec.payload)
            changed = [{**o, "quantity": o["quantity"] - 1} for o in payload["order_set"]]
            rec.modified_payload = {**payload, "order_set": changed}
            await s.flush()
            v = await advice_proof.for_recommendation(s, firm, rec.id)
            check("the consent does not cover them", v["consent"]["covers_the_orders_as_they_stand"], False)
            rec.modified_payload = None
            await s.flush()
            v = await advice_proof.for_recommendation(s, firm, rec.id)
            check("and does again when they are as they were", v["consent"]["covers_the_orders_as_they_stand"], True)

            print("\n=== The client's yes ===")
            rec = await answer(rec)
            v = await advice_proof.for_recommendation(s, firm, rec.id)
            c = v["consent"]
            check("how it was given and on what", (c["status"], c["channel"], c["evidence_ref"], c["recorded_by"], c["simulated"]),
                  ("given", "email", "Email 31 Oct", "a@x", False))
            check("it covers the orders as they stand", c["covers_the_orders_as_they_stand"], True)
            check("orders are on file with a venue named", (v["orders"]["count"] > 0, bool(v["orders"]["venues"])), (True, True))
            check("the ledger holds the client's answer", "client_consent" in [e["event"] for e in v["ledger"]["entries"]], True)
            ex = [e for e in v["ledger"]["entries"] if e["event"] == "execution"]
            check("and the execution after it, once", ([e["event"] for e in v["ledger"]["entries"]][-2:], len(ex)), (["client_consent", "execution"], 1))
            entry = (await s.execute(select(LedgerEntry).where(LedgerEntry.recommendation_id == rec.id, LedgerEntry.event_type == "execution"))).scalar_one()
            check("the entry lists the orders placed", (entry.content["executed"], len(entry.content["orders"])), (True, v["orders"]["count"]))
            check("no gap is listed", v["gaps"], [])
            n = await counts()
            await advice_proof.for_recommendation(s, firm, rec.id)
            await advice_proof.for_recommendation(s, firm, rec.id)
            check("reading it changes no row", await counts(), n)

            print("\n=== Orders from before the ledger carried an execution entry ===")
            await s.delete(entry)
            await s.flush()
            vo = await advice_proof.for_recommendation(s, firm, rec.id)
            check("a gap says the entry is missing", any("no 'execution' entry" in g for g in vo["gaps"]), True)

            print("\n=== A simulated yes ===")
            m2 = await book("Rao")
            r2 = await approve(await propose(m2))
            r2 = await answer(r2, channel="simulated", evidence=None)
            v2 = await advice_proof.for_recommendation(s, firm, r2.id)
            check("it says it is simulated", (v2["consent"]["simulated"], any("simulated" in g for g in v2["gaps"])), (True, True))

            print("\n=== A consent request that expired ===")
            me = await book("Lapsed")
            re_ = await approve(await propose(me))
            row = (await s.execute(select(TradeConsent).where(TradeConsent.recommendation_id == re_.id))).scalar_one()
            row.status = "expired"
            await s.flush()
            ve = await advice_proof.for_recommendation(s, firm, re_.id)
            check("the gap says it cannot be sent again", any("cannot be sent again" in g and "fresh run" in g for g in ve["gaps"]), True)

            print("\n=== No paperwork ===")
            m3 = await book("Bare", paperwork=False)
            r3 = await propose(m3)
            v3 = await advice_proof.for_recommendation(s, firm, r3.id)
            check("the paperwork reads short, with what is missing", (v3["paperwork"]["met"], len(v3["paperwork"]["missing"]) > 0), (False, True))
            check("and a gap says so", any("paperwork reads short" in g for g in v3["gaps"]), True)

            print("\n=== Through the tool, and who may read ===")
            tools = ToolExecutors(s, adviser.id, UserRole.ADVISER, firm.id)
            out = await tools.read_advice_proof({"recommendation_id": str(rec.id)})
            check("the conversation reads it and says what it is not", "does not say the advice was suitable" in out["message"], True)
            check("no sentence calls it compliant", " is compliant" in text(out).lower() or " are compliant" in text(out).lower(), False)
            for role, why in ((UserRole.CLIENT, "a client"), (UserRole.ADMIN, "an administrator")):
                try:
                    await ToolExecutors(s, client.id, role, firm.id).read_advice_proof({"recommendation_id": str(rec.id)})
                    check(f"{why} may not read it", False, True)
                except ExecutorError:
                    check(f"{why} may not read it", True, True)
            for bad in ("not-an-id", str(uuid.uuid4())):
                try:
                    await tools.read_advice_proof({"recommendation_id": bad})
                    check(f"{bad[:12]} is refused", False, True)
                except ExecutorError:
                    check(f"{bad[:12]} is refused", True, True)
            check("another firm gets nothing", await advice_proof.for_recommendation(s, other, rec.id), None)

            print("\n=== An entry changed after it was written ===")
            entry = (await s.execute(select(LedgerEntry).where(LedgerEntry.recommendation_id == rec.id,
                                                               LedgerEntry.event_type == "decision"))).scalar_one()
            await s.execute(update(LedgerEntry).where(LedgerEntry.id == entry.id).values(content={**entry.content, "note": "changed later"}))
            await s.flush()
            s.expire(entry)
            vt = await advice_proof.for_recommendation(s, firm, rec.id)
            check("the entry fails its own hash", [e["hashes_to_its_content"] for e in vt["ledger"]["entries"] if e["event"] == "decision"], [False])
            check("the chain is reported broken", vt["ledger"]["chain"]["valid"], False)
            check("a gap names it", any("no longer matches its hash" in g for g in vt["gaps"]), True)
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
