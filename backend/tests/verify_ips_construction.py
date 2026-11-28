"""Prove B-429, the IPS terms for Indian construction: a class's own band stands over the single one, sleeve limits
and a credit-quality floor are only what an adviser recorded from the document, what is not on file reads not assessed
and is never a breach, the monitor sees the breaches and never trades, and neither a direct order nor the rebalancer
buys further outside, while a sale that helps goes through. With none of the new terms, everything reads as before.

Runs the real rebalancer, monitor and order guard against a throwaway SQLite database.

    python -m tests.verify_ips_construction
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents import ips_drafting
from app.agents.ips_monitoring import IpsMonitoringAgent
from app.api import canvas as canvas_api, ips as api
from app.aurea_core import book_screen, firm_time, ips, ips_sleeves as sl, order_guard, risk_profile as rp
from app.aurea_core.analytics.portfolio import _drift_summary
from app.aurea_core.rebalancing import Lot, Position, optimise
from app.core.db import Base, utcnow
from app.core.tools import TOOLS, anthropic_tool_schema, validate_tool_call
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.asset_mix import AssetClassRecord
from app.models.enums import AutonomyTier, MarketType, UserRole
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.portfolio import Holding, Instrument, InvestmentPolicy, ModelPortfolio, Price, TargetAllocation, TaxLot
from app.models.risk_assessment import RiskAssessment
from app.models.scheme_facts import SchemeFact
from app.models.tenant import Firm

PASS, FAIL = [], []
SAME = {"risk_profile": "balanced", "capacity_for_loss": "medium"}
BASE = {"targets": {"equity": 0.6, "fixed_income": 0.3, "commodity": 0.1}, "drift_band": 0.05, "max_position": None,
        "min_cash": None, "profile": SAME}


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, contains: str | None = None) -> None:
    try:
        await coro
    except (ips.IpsError, ExecutorError, sl.SleeveError) as e:
        ok = contains is None or contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:150]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def terms_of(was=None, targets=None, ceiling=0.7, **given) -> dict:
    args = {"bands": None, "sleeve_limits": None, "credit_floor": None, **given}
    return sl.prepare_terms(was=was, targets=targets or BASE["targets"], drift_band=0.05, ceiling=ceiling, capacity="medium", **args)


def bad(label: str, contains: str, **given) -> None:
    try:
        terms_of(**given)
    except sl.SleeveError as e:
        check(label, contains.lower() in str(e).lower(), True)
    else:
        check(label, "accepted", "refused")


def read(cls, sub=None, credit=None):
    return {"parts": [(cls, sub, 1.0)], "credit": credit}


def pos(symbol, weight, reading):
    return {"symbol": symbol, "weight": weight, "restricted": False, "reading": reading}


def parsing() -> None:
    print("\n=== What a person gives, and what is refused ===")
    out = terms_of(bands=["commodity 5-12", "fixed income 25 to 35"], sleeve_limits=["gold 5-10", "mid and small max 30 of equity",
                   "international: max 15% of portfolio", "large min 50 of equity"], credit_floor="AAA 80%")
    check("a band per class, as fractions", out["bands"], {"commodity": {"min": 0.05, "max": 0.12}, "fixed_income": {"min": 0.25, "max": 0.35}})
    check("gold is a share of the mandate", out["sleeve_limits"]["gold"], {"min": 0.05, "max": 0.1, "of": "portfolio"})
    check("a ceiling alone, of equity", out["sleeve_limits"]["mid_and_small"], {"min": None, "max": 0.3, "of": "equity"})
    check("of the mandate where said", out["sleeve_limits"]["international"]["of"], "portfolio")
    check("a minimum alone", out["sleeve_limits"]["large"], {"min": 0.5, "max": None, "of": "equity"})
    check("the credit floor", out["sleeve_limits"]["credit_floor"], {"rating": "aaa", "min_share": 0.8})
    check("nothing given and nothing before is nothing", terms_of(), {"bands": None, "sleeve_limits": None})
    bad("cash takes no band", "cash floor", bands=["cash 2-5"])
    bad("gold is not a class", "sleeve limit", bands=["gold 5-10"])
    bad("a band needs both ends", "lowest and highest", bands=["commodity 10"])
    bad("a band must hold its target", "does not hold its target", bands=["commodity 12-20"])
    bad("an equity band may not pass the capacity ceiling", "ceiling", bands=["equity 55-75"])
    bad("an equity sleeve says what it is a share of", "of equity", sleeve_limits=["mid max 20"])
    bad("gold is not part of equity", "not part of equity", sleeve_limits=["gold max 10 of equity"])
    bad("a bare figure is not read as a ceiling or a floor", "maximum", sleeve_limits=["gold 10"])
    bad("an unknown sleeve", "unknown sleeve", sleeve_limits=["silver max 5"])
    bad("a floor needs both figures", "least share", credit_floor="AAA")
    bad("a sleeve minimum above the equity allowed", "equity these terms allow", sleeve_limits=["large min 70 of portfolio"])
    bad("each once", "once", sleeve_limits=["gold max 10", "gold min 5"])


def assessing() -> None:
    print("\n=== A class's own band over the single one ===")
    weights = {"equity": 0.6, "fixed_income": 0.28, "commodity": 0.12}
    found = lambda w=weights, **t: ips.findings_of({**BASE, **t}, weights=w, positions=[], profile=SAME)
    check("2 points over target is inside the single band", found(), [])
    own = found(bands={"commodity": {"min": 0.08, "max": 0.11}})
    check("but outside its own band", [(f["term"], f["low"], f["high"], f["excess"]) for f in own], [("allocation:commodity", 0.08, 0.11, 0.01)])
    wide = {"equity": 0.6, "fixed_income": 0.22, "commodity": 0.18}
    check("8 points over breaches the single band on both", [f["term"] for f in found(wide)], ["allocation:commodity", "allocation:fixed_income"])
    check("a wider band of its own clears its class only", [f["term"] for f in found(wide, bands={"commodity": {"min": 0.05, "max": 0.2}})],
          ["allocation:fixed_income"])
    check("a band floor on a class nothing holds is breached", [f["term"] for f in found(
        {"equity": 0.6, "fixed_income": 0.4}, targets={"equity": 0.6, "fixed_income": 0.37, "commodity": 0.03},
        bands={"commodity": {"min": 0.02, "max": 0.05}})], ["allocation:commodity"])
    check("no new term reads as before", ips.findings_of(BASE, weights=weights, positions=[], profile=SAME),
          ips.findings_of({**BASE, "bands": {}, "sleeve_limits": {}, "credit_floor": None}, weights=weights, positions=[], profile=SAME))

    print("\n=== Sleeves: breached, within or not assessed ===")
    mid = {"sleeve_limits": {"mid_and_small": {"min": None, "max": 0.3, "of": "equity"}}}
    one = lambda t, *p: sl.assess(t, list(p))[0]
    big, small = pos("BIG", 0.4, read("equity", "large")), pos("SML", 0.2, read("equity", "small"))
    r = one(mid, big, small)
    check("mid and small over its ceiling of equity", (r["status"], r["low"], r["excess"]), ("breach", 0.3333, 0.033333))
    check("under it is within", one(mid, pos("BIG", 0.5, read("equity", "large")), pos("SML", 0.1, read("equity", "small")))["status"], "within")
    blank = pos("UNK", 0.2, read("equity"))
    r = one(mid, big, blank)
    check("a size not recorded is not assessed, not a breach", (r["status"], r["low"], r["high"], r["unrecorded"]),
          ("not_assessed", 0.0, 0.3333, ["UNK"]))
    check("and no finding comes of it", sl.findings(mid, [big, blank]), [])
    r = one(mid, pos("SML", 0.5, read("equity", "small")), pos("UNK", 0.1, read("equity")))
    check("over the ceiling whatever the unknown is, is a breach", (r["status"], r["low"]), ("breach", 0.8333))
    check("an unrecorded part too small to matter leaves it within",
          one(mid, pos("BIG", 0.55, read("equity", "large")), pos("UNK", 0.05, read("equity")))["status"], "within")
    check("a flexi cap fund may be either", one(mid, big, pos("FLX", 0.2, read("equity", "flexi_or_multi")))["status"], "not_assessed")
    hybrid = pos("HYB", 0.3, read("unclassified", "hybrid"))
    check("a hybrid with no split may be equity", one(mid, pos("BIG", 0.4, read("equity", "large")), hybrid)["status"], "not_assessed")

    gold = {"sleeve_limits": {"gold": {"min": 0.05, "max": 0.1, "of": "portfolio"}}}
    check("gold inside its band", one(gold, pos("GLD", 0.08, read("gold", "security")))["status"], "within")
    check("over it", one(gold, pos("GLD", 0.14, read("gold", "security")))["status"], "breach")
    r = one(gold, big)
    check("none held is under its floor", (r["status"], r["side"], r["excess"]), ("breach", "under", 0.05))
    r = one(gold, pos("CMD", 0.08, read("unclassified", "commodity")))
    check("a commodity nobody recorded as gold is not assessed", (r["status"], r["unrecorded"]), ("not_assessed", ["CMD"]))
    check("international equity counts only what is recorded as it",
          one({"sleeve_limits": {"international": {"min": None, "max": 0.1, "of": "portfolio"}}},
              pos("FEED", 0.15, read("equity", "international")), big)["status"], "breach")

    print("\n=== The credit floor ===")
    floor = {"credit_floor": {"rating": "aaa", "min_share": 0.8}}
    aaa = pos("GOOD", 0.3, read("debt", None, {"sovereign": 0.2, "aaa": 0.75, "cash": 0.05}))
    low = pos("RISK", 0.3, read("debt", "credit_risk", {"aa": 0.5, "below_a": 0.5}))
    none = pos("MUTE", 0.3, read("debt", "short_duration"))
    check("sovereign, AAA and cash meet it", (one(floor, aaa)["status"], one(floor, aaa)["low"]), ("within", 1.0))
    r = one(floor, aaa, low)
    check("half the debt below it is a breach", (r["status"], r["high"], r["excess"]), ("breach", 0.5, 0.3))
    r = one(floor, none)
    check("unrecorded credit reads not assessed", (r["status"], r["low"], r["high"], r["unrecorded"]), ("not_assessed", 0.0, 1.0, ["MUTE"]))
    check("and is not a breach", sl.findings(floor, [none]), [])
    check("the share a profile leaves out is unknown",
          one(floor, pos("PART", 0.3, read("debt", None, {"aaa": 0.5})))["status"], "not_assessed")
    check("unrated meets no floor", one({"credit_floor": {"rating": "a", "min_share": 0.9}},
                                        pos("NR", 0.3, read("debt", None, {"unrated": 1.0})))["status"], "breach")
    check("an AA floor takes AA", one({"credit_floor": {"rating": "aa", "min_share": 0.5}}, low)["status"], "within")
    check("no debt held, nothing to breach", one(floor, big)["status"], "within")


def rebalancing() -> None:
    print("\n=== The rebalancer ===")

    def p(sym, cls, value, price=100.0):
        return Position(holding_id=sym, instrument_id=sym, symbol=sym, name=sym, asset_class=cls, market_value=value, price=price,
                        cost_basis=value, account_id="A", custodian="C", lots=[Lot(value / price, price)] if value else [])

    book = [p("EQ", "equity", 6000.0), p("BND", "fixed_income", 2700.0), p("GLD", "commodity", 1300.0)]
    targets = BASE["targets"]
    plain = optimise(positions=book, target_weights=targets, cash=0.0)
    check("3 points over is inside the single band: no rebalance", plain.needs_rebalance, False)
    own = optimise(positions=book, target_weights=targets, cash=0.0, class_bands={"commodity": (0.08, 0.12)})
    check("outside its own band: gold is sold back to target", [(o.side, o.symbol, round(o.est_value)) for o in own.orders],
          [("sell", "GLD", 300)])
    check("and the run says it drifted", own.drifted, True)
    wide = [p("EQ", "equity", 6000.0), p("BND", "fixed_income", 2200.0), p("GLD", "commodity", 1800.0)]
    check("a wider band of its own keeps a class the single band would trade",
          [o.symbol for o in optimise(positions=wide, target_weights=targets, cash=0.0, class_bands={"commodity": (0.05, 0.2)}).orders
           if o.side == "sell"], [])
    check("without a class band nothing changes", [(o.side, o.symbol) for o in optimise(positions=wide, target_weights=targets, cash=0.0).orders],
          [(o.side, o.symbol) for o in optimise(positions=wide, target_weights=targets, cash=0.0, class_bands={}, sleeves=None).orders])

    # Purchases: an equity class under target, with a mid and small ceiling.
    terms = {"sleeve_limits": {"mid_and_small": {"min": None, "max": 0.25, "of": "equity"}}}
    readings = {"SML": read("equity", "small"), "BIG": read("equity", "large"), "BND": read("debt")}
    positions = [p("SML", "equity", 900.0), p("BIG", "equity", 3100.0), p("BND", "fixed_income", 6000.0)]
    target = {"equity": 0.6, "fixed_income": 0.4}

    def run(positions_=positions, readings_=readings, picks=None):
        held_ = [{"instrument_id": x.instrument_id, "symbol": x.symbol, "market_value": x.market_value} for x in positions_]
        limits = sl.BuyLimits.for_run(terms, readings_, held_, 0.0)
        return optimise(positions=positions_, target_weights=target, cash=0.0, sleeves=limits, model_instruments=picks,
                        fee_rate=0.0, fee_minimum=0.0)

    result = run()
    buys = [(o.symbol, round(o.est_value)) for o in result.orders if o.side == "buy"]
    check("the first holding would take it past the ceiling, so the one with room is bought", buys, [("BIG", 2000)])
    # Small at its ceiling (1000 of 4000), and the large cap holding is one nothing may be added to.
    full = [p("SML", "equity", 1000.0), replace_excluded(p("BIG", "equity", 3000.0)), p("BND", "fixed_income", 6000.0)]
    only = run(full)
    check("with nothing else to buy, no purchase", [o.symbol for o in only.orders if o.side == "buy"], [])
    check("and it says which term stopped it", any("Mid and small cap" in x and "further outside" in x for x in only.limitations), True)
    check("which is not called a funding shortfall", any(" short." in x for x in only.limitations), False)
    # Room for part of it: 3100 large and nothing small, so a small cap pick may take up to a quarter of equity.
    capped = run([p("BND", "fixed_income", 6900.0), replace_excluded(p("BIG", "equity", 3100.0))], picks={"equity": p("SML", "equity", 0.0)})
    bought = [o for o in capped.orders if o.side == "buy"]
    check("a buy stops at the ceiling", [(o.symbol, round(o.est_value)) for o in bought], [("SML", 1033)])
    unread = run(readings_={"SML": read("equity", "small"), "BND": read("debt")})
    check("an instrument with no recorded size is not stopped", [o.symbol for o in unread.orders if o.side == "buy"], ["BIG"])
    check("and is named as not assessed", any("BIG is not fully on file" in x for x in unread.limitations), True)
    check("no sleeve term, no limits object", sl.BuyLimits.for_run({"targets": target}, {}, [], 1000.0), None)


def replace_excluded(position):
    position.excluded, position.protected = True, True
    return position


async def main() -> int:
    parsing()
    assessing()
    rebalancing()
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)

        async with Session() as s:
            firm = Firm(id=uuid.uuid4(), name="T", slug="t", base_currency="INR", jurisdiction="NZ")
            other = Firm(id=uuid.uuid4(), name="O", slug="o", base_currency="INR", jurisdiction="NZ")
            s.add_all([firm, other])
            await s.flush()
            today = firm_time.today(firm)

            def person(role, name, f=firm):
                u = User(id=uuid.uuid4(), firm_id=f.id, email=f"{name}@t", full_name=name, role=role, hashed_password="x")
                s.add(u)
                return u

            adviser, para = person(UserRole.ADVISER, "sophie"), person(UserRole.PARAPLANNER, "priya")
            client = person(UserRole.CLIENT, "wei")
            await s.flush()

            def inst(sym, cls, **tags):
                i = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=sym, name=f"{sym} fund", asset_class=cls,
                               market_type=MarketType.PUBLIC, currency="INR", values_tags=tags)
                s.add(i)
                s.add(Price(firm_id=firm.id, instrument_id=i.id, as_of=today, close=100.0, currency="INR", source="yahoo", is_real=True))
                return i

            large, midf, bnd = inst("LARGE", "equity"), inst("MIDF", "equity"), inst("GOODDEBT", "fixed_income")
            risky, mute, gld = inst("RISKDEBT", "fixed_income"), inst("MUTEDEBT", "fixed_income"), inst("GOLDF", "commodity")
            plain = inst("NOSIZE", "equity")
            await s.flush()

            def fact(i, **values):
                s.add(SchemeFact(created_at=utcnow(), firm_id=firm.id, instrument_id=i.id, as_of=today, document="Factsheet, test",
                                 recorded_by="rae@t", recorded_by_role="research_cio", **values))

            fact(large, cap_segment="large")
            fact(midf, cap_segment="mid")
            fact(bnd, credit_profile={"sovereign": 0.4, "aaa": 0.6})
            fact(risky, credit_profile={"aa": 0.6, "below_a": 0.4})
            s.add(AssetClassRecord(created_at=utcnow(), firm_id=firm.id, instrument_id=gld.id, as_of=today, document="Scheme document, test",
                                   parts=[{"class": "gold", "sub": None, "share": 1.0}], recorded_by="rae@t", recorded_by_role="research_cio"))

            model = ModelPortfolio(id=uuid.uuid4(), firm_id=firm.id, name="60/30/10", drift_band=0.05)
            s.add(model)
            await s.flush()
            s.add_all([TargetAllocation(firm_id=firm.id, model_id=model.id, asset_class=c, target_weight=w, instrument_id=i.id)
                       for c, w, i in (("equity", 0.6, large), ("fixed_income", 0.3, bnd), ("commodity", 0.1, gld))])

            async def client_of(name, holdings):
                h = Household(id=uuid.uuid4(), firm_id=firm.id, name=name)
                s.add(h)
                await s.flush()
                p = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name=name)
                s.add(p)
                await s.flush()
                m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=p.id, name=f"{name} mandate", mandate_type="discretionary",
                            suitability=dict(SAME), constraints={}, model_portfolio_id=model.id)
                s.add(m)
                await s.flush()
                a = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m.id, name=f"{name} A/C", currency="INR", cash_balance=0)
                s.add(a)
                await s.flush()
                for i, value in holdings:
                    row = Holding(id=uuid.uuid4(), firm_id=firm.id, account_id=a.id, instrument_id=i.id, quantity=value / 100.0,
                                  market_value=value, cost_basis=value)
                    s.add(row)
                    await s.flush()
                    s.add(TaxLot(firm_id=firm.id, holding_id=row.id, quantity=value / 100.0, cost_per_unit=100.0,
                                 acquired_on=today - timedelta(days=400)))
                await s.flush()
                return h, m, a

            # Mid and small 25 of 60 equity, debt 10 below AAA of 30, gold 15.
            ann, ann_m, ann_a = await client_of("Ann", [(large, 35000), (midf, 20000), (bnd, 20000), (risky, 10000), (gld, 15000)])
            ben, ben_m, ben_a = await client_of("Ben", [(plain, 60000), (mute, 30000), (gld, 10000)])
            old, old_m, old_a = await client_of("Old", [(large, 60000), (bnd, 30000), (gld, 10000)])

            def write(m, **kw):
                args = {"accepted_on": today - timedelta(days=5), "document": "Signed IPS, test", "by": "sophie@t", "role": "adviser", **kw}
                return ips.record(s, m.id, firm_id=firm.id, **args)

            new_terms = {"bands": ["commodity 5-12"], "sleeve_limits": ["gold 5-10", "mid_and_small max 30 of equity"], "credit_floor": "AAA 80"}

            print("\n=== Recording ===")
            check("the new columns are there", {"bands", "sleeve_limits"} <= set(InvestmentPolicy.__table__.columns.keys()), True)
            check("only an adviser records an IPS", TOOLS["record_ips"].roles_required, {UserRole.ADVISER})
            args = {"mandate_id": str(ann_m.id), "accepted_on": str(today), "document": "Signed IPS", **new_terms}
            check("a paraplanner may not", validate_tool_call(UserRole.PARAPLANNER, "record_ips", args)[0], False)
            check("a client may not", validate_tool_call(UserRole.CLIENT, "record_ips", args)[0], False)
            check("an adviser's call is valid", validate_tool_call(UserRole.ADVISER, "record_ips", args)[0], True)
            props = anthropic_tool_schema(TOOLS["record_ips"])["input_schema"]["properties"]
            check("the model is offered all three", (props["bands"]["type"], props["sleeve_limits"]["type"], props["credit_floor"]["type"]),
                  ("array", "array", "string"))
            ex = ToolExecutors(s, adviser.id, UserRole.ADVISER, firm.id)
            card = dict(await ex._ips_preview({**args, "targets": ["equity 60", "fixed_income 30", "commodity 10"]}))
            check("the Confirm card names the bands", card["Class bands"], "Commodity 5-12%")
            check("the sleeves", card["Sleeve limits"], "Gold 5-10% of the mandate, Mid and small cap at most 30% of equity")
            check("and the floor", card["Credit floor"], "At least 80% of debt rated AAA or better")
            check("a preview writes nothing", await ips.in_force(s, ann_m.id), None)
            await refused("a paraplanner is refused at the executor too",
                          ToolExecutors(s, para.id, UserRole.PARAPLANNER, firm.id).record_ips(args), "only an adviser")
            try:
                await api.record(ann_m.id, api.RecordIn(accepted_on=today, document="Signed IPS", **new_terms), user=para, firm=firm, db=s)
                check("and on the route", "allowed", 403)
            except HTTPException as e:
                check("and on the route", e.status_code, 403)
            await refused("an equity band over the ceiling is refused", write(ann_m, bands=["equity 55-75"]), "ceiling")
            await refused("another firm cannot record on it", ips.record(s, ann_m.id, firm_id=other.id, accepted_on=today,
                          document="Signed IPS", by="x", role="adviser", **new_terms), "not found")

            await write(old_m)
            was = await ips.in_force(s, old_m.id)
            check("an IPS with none of them holds none", (was.bands, was.sleeve_limits), (None, None))
            out = await api.record(ann_m.id, api.RecordIn(accepted_on=today - timedelta(days=5), document="Signed IPS", **new_terms),
                                   user=adviser, firm=firm, db=s)
            check("recorded on the route", out["version"], 1)
            v1 = await ips.in_force(s, ann_m.id)
            check("as fractions", (v1.bands, v1.sleeve_limits["credit_floor"]),
                  ({"commodity": {"min": 0.05, "max": 0.12}}, {"rating": "aaa", "min_share": 0.8}))
            await refused("the same terms are not a new version", write(ann_m, reason="Same again", accepted_on=today, document="Signed IPS"),
                          "terms of version 1")
            await write(ann_m, reason="Cash floor added", min_cash=0.0, accepted_on=today)
            v2 = await ips.in_force(s, ann_m.id)
            check("a later version carries what it does not mention", (v2.version, v2.bands, v2.sleeve_limits), (2, v1.bands, v1.sleeve_limits))
            await refused("a carried band that no longer holds its target is refused", write(
                ann_m, reason="New targets", accepted_on=today, targets={"equity": 0.5, "fixed_income": 0.3, "commodity": 0.2}),
                "version 2's commodity band")
            await write(ann_m, reason="Floor removed in the new document", accepted_on=today, credit_floor="none")
            check("'none' removes one and keeps the rest", (await ips.in_force(s, ann_m.id)).sleeve_limits.keys() - {"gold", "mid_and_small"}, set())
            gone = dict(await ex._ips_preview({"mandate_id": str(ann_m.id), "accepted_on": str(today), "document": "Signed IPS", "reason": "Bands gone",
                                              "bands": ["none"]}))
            check("and the card says removed", gone["Class bands"].startswith("Removed"), True)
            await write(ann_m, reason="Floor back", accepted_on=today, credit_floor="AAA 80")
            await ips.record_guardrails(s, ann_m.id, firm_id=firm.id, accepted_on=today, document="IPS addendum", by="sophie@t", role="adviser",
                                        terms={"upper_band": 0.2, "lower_band": 0.2, "cut": 0.1, "raise": 0.1}, reason="Guardrails agreed")
            latest = await ips.in_force(s, ann_m.id)
            check("a guardrail version carries them too", (latest.bands, latest.sleeve_limits), (v1.bands, v1.sleeve_limits))
            await write(ben_m, **new_terms)

            print("\n=== The monitor ===")
            view = await ips.for_mandate(s, ann_m.id, firm_id=firm.id)
            terms = sorted(f["term"] for f in view["findings"])
            check("every breach is seen", terms, ["allocation:commodity", "credit_floor", "sleeve:gold", "sleeve:mid_and_small"])
            check("status", view["status"], "breach")
            check("figures for the card", [(x["term"], x["status"], x["low"]) for x in view["limits"]],
                  [("sleeve:gold", "breach", 0.15), ("sleeve:mid_and_small", "breach", 0.3636), ("credit_floor", "breach", 0.6667)])
            ben_view = await ips.for_mandate(s, ben_m.id, firm_id=firm.id)
            check("a book with nothing recorded has no sleeve or credit breach",
                  [f["term"] for f in ben_view["findings"] if f["kind"] in ("sleeve", "credit")], [])
            check("they read not assessed", sorted(x["term"] for x in ben_view["unassessed"]), ["credit_floor", "sleeve:mid_and_small"])
            check("and the mandate does not read as within", ben_view["status"], "not_assessed")
            old_view = await ips.for_mandate(s, old_m.id, firm_id=firm.id)
            check("an IPS with none of the terms reads as before", (old_view["status"], old_view["limits"], old_view["findings"]), ("within", [], []))
            said = (await ex.read_ips_monitoring({"mandate_id": str(ben_m.id)}))["message"]
            check("the tool says what is not assessed", "Not assessed" in said and "AAA" in said, True)

            before_holdings = (await s.execute(select(Holding.id, Holding.quantity).order_by(Holding.id))).all()
            sensed = await IpsMonitoringAgent().sense(SimpleNamespace(session=s, firm=firm))
            drafts = await IpsMonitoringAgent().think(SimpleNamespace(session=s, firm=firm), sensed)
            mine = next(d for d in drafts if d.subject.id == ann_m.id)
            check("the monitor's words name the sleeve", "mid and small cap 36.4% of equity against a limit of 30.0%" in mine.summary, True)
            check("and the credit floor", "Debt rated AAA or better 66.7% of debt against a floor of 80.0%" in mine.summary, True)
            check("nothing for the book it cannot assess", [d for d in drafts if d.subject.id == ben_m.id and "mid" in d.summary], [])
            check("the monitor trades nothing", (await s.execute(select(Holding.id, Holding.quantity).order_by(Holding.id))).all(), before_holdings)
            accepted = await ips.accept(s, ann_m, firm=firm, terms=["sleeve:gold"], reason="Held for now", by="sophie@t", recommendation_id=None)
            view = await ips.for_mandate(s, ann_m.id, firm_id=firm.id)
            check("a sleeve breach can be accepted for a time", (accepted["accepted"], [f["term"] for f in view["excepted"]]),
                  (["sleeve:gold"], ["sleeve:gold"]))

            print("\n=== A direct order ===")
            instruments = {i.symbol: i for i in (large, midf, bnd, risky, mute, gld, plain)}

            async def review(m, a, *orders):
                rows = [{"side": side, "symbol": i.symbol, "instrument_id": str(i.id), "quantity": value / 100.0, "est_value": float(value),
                         "est_price": 100.0, "asset_class": str(i.asset_class)} for side, i, value in orders]
                return await order_guard.review(s, firm=firm, mandate=m, account=a, orders=rows, instruments=instruments, unpriced=[])

            r = await review(ann_m, ann_a, ("sell", large, 5000), ("buy", midf, 5000))
            check("a buy that widens the sleeve is refused", any("Mid and small cap would be" in x and "maximum in IPS version" in x for x in r["refused"]), True)
            r = await review(ann_m, ann_a, ("sell", risky, 4000))
            check("a sale that helps is not", r["refused"], [])
            r = await review(ann_m, ann_a, ("sell", midf, 5000), ("buy", large, 5000))
            check("nor a switch out of the sleeve", r["refused"], [])
            r = await review(ann_m, ann_a, ("sell", bnd, 5000), ("buy", risky, 5000))
            check("a buy that widens the credit breach is refused", any("Debt rated AAA or better would be" in x and "under the 80.0% minimum" in x
                                                                      for x in r["refused"]), True)
            r = await review(ann_m, ann_a, ("sell", risky, 5000), ("buy", bnd, 5000))
            check("a switch that helps is not", r["refused"], [])
            r = await review(ann_m, ann_a, ("sell", risky, 5000), ("buy", mute, 5000))
            check("an unrecorded buy is not refused", r["refused"], [])
            check("and is named on the card", any("MUTEDEBT is not fully on file" in x for x in r["notes"]), True)
            r = await review(ann_m, ann_a, ("sell", large, 3000), ("buy", gld, 3000))
            check("gold past what was accepted is refused", any(x.startswith("Gold would be") for x in r["refused"]), True)
            r = await review(old_m, old_a, ("sell", large, 3000), ("buy", midf, 3000))
            check("with none of the terms, nothing new is said", (r["refused"], [n for n in r["notes"] if "fully on file" in n]), ([], []))

            print("\n=== At approval ===")
            rows = lambda *o: [{"side": side, "symbol": i.symbol, "instrument_id": str(i.id), "est_value": float(v)} for side, i, v in o]
            widened = await ips.purchases_widen(s, ann_m, firm=firm, orders=rows(("sell", large, 5000), ("buy", midf, 5000)))
            check("a modified set that buys further outside is refused", bool(widened), True)
            check("one whose sales alone move a share is not", await ips.purchases_widen(
                s, ann_m, firm=firm, orders=rows(("sell", large, 5000), ("buy", bnd, 5000))), [])
            check("no new term, nothing to check", await ips.purchases_widen(s, old_m, firm=firm, orders=rows(("buy", midf, 5000))), [])

            print("\n=== The rebalancer on a client's terms ===")
            _, cat_m, cat_a = await client_of("Cat", [(large, 28000), (midf, 12000), (bnd, 49000), (gld, 11000)])
            await write(cat_m, targets={"equity": 0.55, "fixed_income": 0.35, "commodity": 0.10},
                        sleeve_limits=["mid_and_small max 30 of equity"])
            await s.commit()
            from app.agents import drift_rebalancing as drift
            from app.atlas.base import AgentContext, Subject

            def context(m, config=None):
                return AgentContext(session=s, firm=firm, run=None, tier=AutonomyTier.TIER_2, guardrails={}, config=config or {},
                                    subject=Subject("mandate", m.id, m.name))

            ctx = context(cat_m)
            agent = drift.DriftRebalancingAgent()
            sensed = await agent.sense(ctx)
            check("the run carries the terms", sensed["ips"]["sleeve_limits"]["mid_and_small"]["max"], 0.3)
            check("and each instrument's reading", sensed["sleeve_readings"][str(midf.id)]["parts"][0][1], "mid")
            drafts = await agent.think(ctx, sensed)
            buys = [o for o in drafts[0].payload["order_set"] if o["side"] == "buy" and o["asset_class"] == "equity"]
            check("equity is bought outside the sleeve that is at its ceiling", [o["symbol"] for o in buys], ["LARGE"])
            _, dan_m, dan_a = await client_of("Dan", [(large, 40000), (bnd, 20000), (gld, 40000)])
            await write(dan_m, targets={"equity": 0.55, "fixed_income": 0.35, "commodity": 0.10}, bands=["commodity 8-12"])
            await s.commit()
            ctx = context(dan_m)
            drafts = await agent.think(ctx, await agent.sense(ctx))
            check("a banded mandate's proposal says so", "outside its IPS bands" in drafts[0].title, True)
            check("and carries the bands", drafts[0].payload["ips"]["bands"], {"commodity": {"min": 0.08, "max": 0.12}})
            ctx = context(dan_m, {"overrides": {"drift_band": 0.5}})
            check("a revision's band holds that run alone", await agent.think(ctx, await agent.sense(ctx)), [])

            print("\n=== Other readers of the band ===")
            _, eve_m, _ = await client_of("Eve", [(large, 63000), (bnd, 28000), (gld, 9000)])
            await write(eve_m, bands=["equity 58-62"])
            summary = await _drift_summary(s, firm.id)
            row = next(r for r in summary["by_mandate"] if r["mandate"] == eve_m.name)
            check("analytics reads the class's own band", row["needs_rebalance"], True)
            row = next(r for r in summary["by_mandate"] if r["mandate"] == old_m.name)
            check("and the single one where there is none", row["needs_rebalance"], False)
            eve_h = await s.get(Person, eve_m.person_id)
            screened = await book_screen.screen(s, firm.id, only=["over_equity_target"])
            check("the book screen does too", str(eve_h.household_id) in [r["household_id"] for r in screened["households"]], True)
            line = ips_drafting._policy_line(await ips.for_mandate(s, ann_m.id, firm_id=firm.id))
            check("an IPS draft states the terms as recorded", "Mid and small cap at most 30% of equity" in line and "Commodity 5-12%" in line, True)

            print("\n=== The capacity ceiling holds when a profile is adopted ===")
            fay, fay_m, _ = await client_of("Fay", [(large, 40000), (bnd, 50000), (gld, 10000)])
            await write(fay_m, targets={"equity": 0.4, "fixed_income": 0.5, "commodity": 0.1}, bands=["equity 35-45"])
            s.add(RiskAssessment(firm_id=firm.id, household_id=fay.id, answers={}, scoring_version=1, tolerance="conservative",
                                 capacity="low", indicated="conservative", completed_by="c@t", completed_by_role="client", completed_at=utcnow()))
            await s.flush()
            try:
                await rp.prepare_decision(s, firm.id, fay_m.id, decision="adopt", reason=None)
                check("an IPS band reaching past the new ceiling stops adoption", "allowed", "refused")
            except rp.RiskProfileError as e:
                check("an IPS band reaching past the new ceiling stops adoption", "allows up to 45% equity" in str(e), True)

            print("\n=== What the client reads ===")
            wei = await s.get(Person, ann_m.person_id)
            client.person_id = wei.id
            await s.flush()
            mine = await ToolExecutors(s, client.id, UserRole.CLIENT, firm.id).read_my_ips({})
            policy = mine["policies"][0]
            check("the terms they accepted", (policy["bands"], sorted(policy["sleeve_limits"]), policy["credit_floor"]["rating"]),
                  (v1.bands, ["gold", "mid_and_small"], "aaa"))
            check("and nothing the monitor found", [k for k in policy if k in ("findings", "limits", "unassessed", "status")], [])
            page = await canvas_api.canvas_ips(household_id=None, user=client, firm=firm, db=s)
            check("the same on their page", page["policies"][0], policy)
            client.person_id = old_m.person_id
            await s.flush()
            page = await canvas_api.canvas_ips(household_id=None, user=client, firm=firm, db=s)
            if page["policies"][0]["mandate"] == old_m.name:
                check("a version with none of them shows what it did before", sorted(page["policies"][0]),
                      sorted(["mandate", "version", "accepted_on", "targets", "drift_band", "max_position", "min_cash", "restricted"]))
            check("no client reads the monitor", validate_tool_call(UserRole.CLIENT, "read_ips_monitoring", {})[0], False)
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for label in FAIL:
        print(f"  FAILED: {label}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
