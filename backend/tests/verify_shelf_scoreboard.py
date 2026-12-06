"""Prove the shelf measures on India's construction scoreboard (B-550, L200-6 R45 to R49): wrapper-comparison coverage, tier exposure,
legacy-product workdown, eligibility checks logged, review currency by tier.

  - each measure equals a hand count of one seeded book, firm-wide and for one adviser's households;
  - a product with no tier is its own row and is never given one; a tier awaiting sign-off is counted and said;
  - a closed, barred or past-review position is legacy, and a product with no real price is left out of every value;
  - an eligibility check is counted from the gate stored with the program-selection file, never read again;
  - an empty book reads not assessed and says what is missing; the shelf measures a role may not read are left out;
  - nothing here writes, and no function named for_household is added without a keyword-only firm_id.

Runs against a throwaway SQLite database.

    python -m tests.verify_shelf_scoreboard
"""
from __future__ import annotations

import asyncio
import inspect
import sys
import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import construction_scoreboard as cs
from app.aurea_core import firm_time
from app.core.db import Base
from app.models.enums import UserRole as R
from app.models.program_selection import ProgramSelection
from app.models.shelf import ProductDecision, ProductTierSignoff
from app.models.tenant import Firm
from app.models.wrapper_comparison import WrapperComparison
from tests import verify_construction_scoreboard as vc

check, by_key, sides = vc.check, vc.by_key, vc.sides
SHELF = vc.SHELF


async def scenario(s) -> None:
    firm = Firm(id=uuid.uuid4(), name="Oak", slug="oak-sh", base_currency="INR", jurisdiction="IN", settings={"licences": ["investment_adviser"]})
    bare = Firm(id=uuid.uuid4(), name="Bare", slug="bare-sh", base_currency="INR", jurisdiction="IN", settings={})
    us = Firm(id=uuid.uuid4(), name="US", slug="us-sh", base_currency="USD", jurisdiction="US", settings={})
    s.add_all([firm, bare, us])
    await s.flush()
    today = firm_time.today(firm)
    b = vc.Book(s, firm, today)
    ann, bo = b.user("Ann Adviser", R.ADVISER), b.user("Bo Adviser", R.ADVISER)
    cora, rita, nina = b.user("Cora Compliance", R.COMPLIANCE), b.user("Rita Research", R.RESEARCH_CIO), b.user("Nina Adviser", R.ADVISER, bare)
    uma = b.user("Uma Adviser", R.ADVISER, us)
    await s.flush()

    async def read(u, f=None):
        return await cs.view(s, f or firm, role=u.role, user_id=u.id)

    print("\n=== An empty book: nothing is a zero or a pass ===")
    empty = by_key(await cs.view(s, bare, role=R.ADVISER, user_id=nina.id))
    check("the five are listed", [k for k in empty if k in SHELF], SHELF)
    check("none is assessed, each says what is missing, none carries a figure",
          [k for k in SHELF if empty[k]["assessed"] or not empty[k]["missing"] or empty[k]["numerator"] is not None], [])
    check("a US firm is not read", (await cs.view(s, us, role=R.ADVISER, user_id=uma.id))["applies"], False)

    # ── The book ────────────────────────────────────────────────────────────
    sifa, aifc, plain = b.product("SIFA", "equity"), b.product("AIFC", "equity"), b.product("PLAIN", "equity")
    pmsx, closed, old = b.product("PMSX", "equity"), b.product("CLOSED", "equity"), b.product("OLD", "equity")
    nodec, synth, gated = b.product("NODEC", "equity"), b.product("SYNTH", "equity", real=False), b.product("GATED", "equity")
    alpha, alpha_p = await b.home("Alpha", ann)
    beta, beta_p = await b.home("Beta", bo)
    gamma, gamma_p = await b.home("Gamma")
    await b.mandate(alpha_p, "Alpha advised", [(sifa, 400000), (aifc, 300000), (plain, 100000)])
    await b.mandate(beta_p, "Beta advised", [(sifa, 200000), (pmsx, 100000), (closed, 50000), (old, 50000)])
    await b.mandate(gamma_p, "Gamma advised", [(nodec, 100000), (synth, 100000), (gated, 80000)])

    ids = {}

    def decide(i, *, reviewed, next_in, tier=None, status="approved", category=None, minimum_class=None):
        row = ProductDecision(id=uuid.uuid4(), firm_id=firm.id, instrument_id=i.id, status=status, rationale="Team view", document="Paper on file",
                              reviewed_on=today - timedelta(days=reviewed), next_review_on=None if next_in is None else today + timedelta(days=next_in),
                              category=category, tier=tier, minimum_class=minimum_class, decided_by="r", decided_by_role="research_cio")
        s.add(row)
        ids[i.symbol] = row.id

    decide(sifa, reviewed=20, next_in=30, tier=3, category="sif")
    decide(aifc, reviewed=100, next_in=-3, tier=4, category="aif_3")
    decide(plain, reviewed=10, next_in=30, tier=1)
    decide(pmsx, reviewed=15, next_in=None, tier=2, category="pms")
    decide(closed, reviewed=30, next_in=20, status="closed")
    decide(old, reviewed=50, next_in=-10)
    decide(synth, reviewed=5, next_in=5, tier=1)
    decide(gated, reviewed=8, next_in=9, tier=2, minimum_class="accredited")
    await s.flush()
    s.add(ProductTierSignoff(firm_id=firm.id, instrument_id=sifa.id, decision_id=ids["SIFA"], tier=3, reason="Read the document",
                             decided_on=today, decided_by="c", decided_by_role="compliance"))       # tier 4 is left unsigned
    gates = {"sif": {"state": "open", "state_text": "Opens"}, "aif_3": {"state": "below", "state_text": "Below the minimum"}}
    s.add(ProgramSelection(firm_id=firm.id, household_id=alpha.id, version=1, decided_on=today, document="File note", assets={}, gates=gates,
                           recorded_by="a", recorded_by_role="adviser"))
    s.add(WrapperComparison(firm_id=firm.id, household_id=alpha.id, version=1, recorded_on=today, rate=10.0, amount=1000000.0, months=36,
                            document="Strategy note", comparison={}, recorded_by="a", recorded_by_role="adviser"))
    await s.flush()

    m = by_key(await read(cora))
    print("\n=== Wrapper-comparison coverage ===")
    w = m["wrapper_coverage"]
    check("one of two households holding a SIF or Category III AIF has a comparison kept", (sides(w), w["count"]), ((1, 2, 50.0), "1 of 2 with a comparison kept"))
    check("by name, the one without first", [(i["client"], i["state"], i["products"]) for i in w["data"]["items"]],
          [("Beta", "none", ["SIFA"]), ("Alpha", "kept", ["AIFC", "SIFA"])])
    check("a PMS is not a wrapper the comparison lays out", "PMSX" in str(w["rows"]), False)

    print("\n=== Tier exposure: no tier is its own row, never a default ===")
    t = m["tier_exposure"]
    check("1,180,000 of 1,380,000 priced is in a tiered product", sides(t), (1180000, 1380000, 85.5))
    check("value by tier", {i["label"]: i["value"] for i in t["data"]["items"]},
          {"Tier 1": 100000, "Tier 2": 180000, "Tier 3": 600000, "Tier 4": 300000, "Not tiered": 200000})
    check("the untiered are named in their own row", next(i for i in t["data"]["items"] if i["tier"] is None)["products"], ["CLOSED", "NODEC", "OLD"])
    check("a tier 4 with no sign-off is said, a signed tier 3 is not",
          [(i["label"], i["awaiting_signoff"]) for i in t["data"]["items"] if i["awaiting_signoff"]], [("Tier 4", ["AIFC"])])
    check("a product with no real price is left out and counted", (t["data"]["unpriced"], "SYNTH" in str(t["data"]["items"])), (1, False))
    check("the liquidity budget is named as not read", any("liquidity budget" in x for x in t["missing"]), True)

    print("\n=== Legacy-product workdown ===")
    lg = m["legacy_workdown"]
    check("seven positions worth 1,180,000 of 1,380,000", (sides(lg), lg["data"]["positions"]), ((1180000, 1380000, 85.5), 7))
    why = {i["symbol"]: i["why"] for i in lg["data"]["items"]}
    check("closed, past review, barred for the mandate",
          (why["CLOSED"], why["OLD"], why["GATED"][0].startswith("barred: only for a accredited investor")),
          (["closed to new money"], ["review 10 d past due"], True))
    check("a ticket the recorded assets do not reach is barred, and a product both barred and past review says both",
          (why["AIFC"][0].startswith("barred: out of reach: AIF Category III"), why["AIFC"][1], "PLAIN" in why, "NODEC" in why),
          (True, "review 3 d past due", False, False))
    check("each position is its own line", sorted(i["symbol"] for i in lg["data"]["items"]),
          ["AIFC", "CLOSED", "GATED", "OLD", "PMSX", "SIFA", "SIFA"])
    check("progress over time is said not to be measured", any("progress over time" in x for x in lg["missing"]), True)

    print("\n=== Eligibility checks logged ===")
    el = m["eligibility_logged"]
    check("two of four household and program pairs have a gate on file", (sides(el), el["data"]["below"]), ((2, 4, 50.0), 1))
    check("by name", sorted((i["client"], i["program"], i["state"]) for i in el["data"]["items"]),
          [("Alpha", "aif_3", "logged"), ("Alpha", "sif", "logged"), ("Beta", "pms", "no_file"), ("Beta", "sif", "no_file")])
    check("the gate shown is the one stored with the file", next(r for r in el["rows"] if r[1] == "AIFC" or "AIFC" in r[2])[3],
          "Gate on file: Below the minimum, v1 " + today.isoformat())
    check("a check is said not to be tied to a recommendation", any("not tied to a recommendation" in x for x in el["missing"]), True)

    print("\n=== Review currency by tier ===")
    rv = m["review_by_tier"]
    check("five of seven dated products are in date", (sides(rv), rv["count"]), ((5, 7, 71.4), "5 of 7 in date; 2 past due"))
    check("each state", {k: rv["data"][k] for k in cs.REVIEW_TIER_STATES}, {"past_due": 2, "no_date": 1, "in_date": 5, "never": 1})
    rows = {r[0]: r for r in rv["rows"]}
    check("tier 4 past due, last reviewed 100 days ago", rows["Tier 4"], ["Tier 4", "1", "1", "0", "0", "0", "100 d", "100 d"])
    check("no tier: held 3, one past due, one in date, one with no decision; 50 and 30 days since review",
          rows["Not tiered"], ["Not tiered", "3", "1", "0", "1", "1", "50 d", "40 d"])
    check("a tier 3 or 4 past due is named in a chip", any("Tier 3 or 4 past due: AIFC" in c for c in rv["chips"]), True)

    print("\n=== Scope and entitlement ===")
    mine, his = by_key(await read(ann)), by_key(await read(bo))
    check("Ann's tiers: all of hers are tiered", (sides(mine["tier_exposure"]), sides(mine["legacy_workdown"])), ((800000, 800000, 100.0), (700000, 800000, 87.5)))
    check("Ann's wrapper coverage and eligibility", (sides(mine["wrapper_coverage"]), sides(mine["eligibility_logged"])), ((1, 1, 100.0), (2, 2, 100.0)))
    check("Bo's", (sides(his["wrapper_coverage"]), sides(his["eligibility_logged"]), sides(his["legacy_workdown"])),
          ((0, 1, 0.0), (0, 2, 0.0), (400000, 400000, 100.0)))
    check("no other household is named to Ann", [n for n in ("Beta", "Gamma") if n in str(mine["wrapper_coverage"]) + str(mine["eligibility_logged"])], [])
    seen = await read(rita)
    check("research reads the three that name no client file", [k for k in by_key(seen) if k in SHELF], ["tier_exposure", "legacy_workdown", "review_by_tier"])
    check("and is told it does not read the other two", [x for x in seen["left_out"] if x in ("Wrapper-comparison coverage", "Eligibility checks logged")],
          ["Wrapper-comparison coverage", "Eligibility checks logged"])
    check("every row is as wide as its table", [k for k in SHELF if any(len(r) != len(m[k]["columns"]) for r in m[k]["rows"])], [])
    beta.left_on = today
    await s.flush()
    after = by_key(await read(cora))
    check("Beta leaves: wrapper and eligibility fall to Alpha alone", (sides(after["wrapper_coverage"]), sides(after["eligibility_logged"])),
          ((1, 1, 100.0), (2, 2, 100.0)))

    print("\n=== Reading writes nothing ===")
    counts = [(await s.execute(select(func.count()).select_from(t))).scalar_one() for t in (ProductDecision, ProgramSelection, WrapperComparison)]
    await read(cora)
    again = [(await s.execute(select(func.count()).select_from(t))).scalar_one() for t in (ProductDecision, ProgramSelection, WrapperComparison)]
    check("no row is added", again, counts)
    bad = [n for n, fn in inspect.getmembers(cs, inspect.isfunction)
           if n == "for_household" and inspect.signature(fn).parameters["firm_id"].kind is not inspect.Parameter.KEYWORD_ONLY]
    check("no for_household without a keyword-only firm_id", bad, [])


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            await scenario(s)
    finally:
        await db.dispose()
    print(f"\n{'=' * 64}\n{len(vc.PASS)} passed, {len(vc.FAIL)} failed")
    for f in vc.FAIL:
        print(f"  FAILED: {f}")
    return 1 if vc.FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
