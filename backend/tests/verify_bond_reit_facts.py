"""Prove a listed bond's facts and a REIT or InvIT distribution's parts (B-541, L200-6 sections 6 and 7).

Covers a bond recorded from its contract note: face value, units, coupon, maturity, stated yield, rating with its agency and day, platform, all
validated (a rating needs its agency and day, a figure ahead of today or a negative one is refused); a second bond at one institution not taken for a
newer statement of the first; a fact not recorded reading "not assessed" and nothing standing in for it; the coupon income worked only where face
value, units and coupon are all recorded; the bond counted once in net worth, replaced by a newer statement; a distribution split into interest,
dividend, repayment of capital and other, parts that must add to the stated total, added and never edited (a correction names the row it replaces, with a
reason), totals by tax year; the bond line in the after-tax comparison for the holder only, from the stated yield and "not assessed" without one; the
tools, their Confirm cards, who may hold them (never a client) and every refusal; and that no OBPP, rating or yield figure was invented in law_figures.

Builds the Indian demonstration firm (invented prices, no network) on a throwaway SQLite database.

    python -m tests.verify_bond_reit_facts
"""
from __future__ import annotations

import asyncio
import re
import sys
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import bonds, firm_time, india_after_tax, india_savings, law_figures
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.bonds import ReitDistribution
from app.models.enums import UserRole
from app.models.graph import Household, Person
from app.models.held_away import HeldAwayHolding
from app.models.identity import User
from seed import india_demo

PASS, FAIL = [], []
ERRORS = (bonds.BondError, india_savings.SavingsError, ExecutorError, ValueError)
R = UserRole


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, contains: str | None = None) -> None:
    try:
        await coro
    except ERRORS as e:
        ok = contains is None or contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:120]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            firm = await india_demo.build(s)
            await s.commit()
            today = firm_time.today(firm)
            users = {u.role: u for u in (await s.execute(select(User).where(User.firm_id == firm.id))).scalars().all()}
            people = {p.full_name: p for p in (await s.execute(select(Person).where(Person.firm_id == firm.id))).scalars().all()}
            homes = {h.name: h for h in (await s.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
            iyer = homes["The Iyer Family"]
            karthik, lakshmi = people["Karthik Iyer"], people["Lakshmi Iyer"]
            karthik.profile = {**(karthik.profile or {}), "tax": {"marginal_rate": 0.3, "annual_income": 2_000_000}}
            await s.flush()
            rated = (today - timedelta(days=40)).isoformat()
            bought = (today - timedelta(days=200)).isoformat()
            matures = (today + timedelta(days=900)).isoformat()
            terms = dict(household_id=iyer.id, person_id=karthik.id, institution="A demonstration depository (invented)", value=1_020_000, value_on=today,
                         document="Contract note 4471 and the term sheet, filed", isin="inE000000001", face_value=1_000, units=1_000, coupon_rate=9.5, stated_yield=9.9,
                         maturity_on=matures, rating="AA-", rating_agency="A demonstration agency (invented)", rated_on=rated, platform="A demonstration bond platform (invented)",
                         bought_on=bought, issuer="A demonstration issuer (invented)")

            print("\n=== Nothing is invented: no figure for a rating, a yield or the platform rules ===")
            check("no OBPP, rating or yield figure was added to law_figures", [k for k in law_figures.VERSIONS if re.search(r"obpp|rating|bond_yield|ytm", k)], [])
            check("the unit-distribution rule's source still says its character was not read", "was not read" in law_figures.get("in_reit_invit_rule").source, True)

            print("\n=== A bond recorded from its contract note ===")
            n0 = (await s.execute(select(func.count()).select_from(HeldAwayHolding))).scalar_one()
            p = await bonds.prepare_bond(s, firm, R.ADVISER, **terms)
            check("a card carries the cleaned facts, the ISIN upper-cased", (p["details"]["isin"], p["details"]["face_value"], p["details"]["rating"]), ("INE000000001", 1000.0, "AA-"))
            check("showing it writes nothing", (await s.execute(select(func.count()).select_from(HeldAwayHolding))).scalar_one(), n0)
            await refused("compliance does not record a bond", bonds.prepare_bond(s, firm, R.COMPLIANCE, **terms), "records")
            await refused("a rating without its agency is refused", bonds.prepare_bond(s, firm, R.ADVISER, **{**terms, "rating_agency": None}), "all three or none")
            await refused("a rating without its day is refused", bonds.prepare_bond(s, firm, R.ADVISER, **{**terms, "rated_on": None}), "all three or none")
            await refused("a rating dated ahead is refused", bonds.prepare_bond(s, firm, R.ADVISER, **{**terms, "rated_on": (today + timedelta(days=1)).isoformat()}), "ahead")
            await refused("a negative face value is refused", bonds.prepare_bond(s, firm, R.ADVISER, **{**terms, "face_value": -1}), "more than")
            await refused("a yield that is not a number is refused", bonds.prepare_bond(s, firm, R.ADVISER, **{**terms, "stated_yield": "high"}), "number")
            await refused("a yield over thirty is refused", bonds.prepare_bond(s, firm, R.ADVISER, **{**terms, "stated_yield": 55}), "above")
            await refused("bought after it matured is refused", bonds.prepare_bond(s, firm, R.ADVISER, **{**terms, "maturity_on": (today - timedelta(days=300)).isoformat()}), "matured")
            await refused("no ISIN and no label is refused", bonds.prepare_bond(s, firm, R.ADVISER, **{**terms, "isin": None}), "isin")
            await refused("no document is refused", bonds.prepare_bond(s, firm, R.ADVISER, **{**terms, "document": ""}))
            await refused("a firm outside India is refused", bonds.prepare_bond(
                s, type("F", (), {"jurisdiction": "NZ", "settings": {}, "id": firm.id, "base_currency": "NZD"})(), R.ADVISER, **terms))
            rec = await bonds.record_bond(s, firm, R.ADVISER, by="adviser", **terms)
            b = rec["bond"]["bond"]
            check("recorded, the coupon income is face x bonds x coupon", (b["annual_coupon"], b["face_total"]), (95_000.0, 1_000_000.0))
            check("its rating carries the agency and the day it was given", (b["rating"]["rating"], b["rating"]["rated_on"], b["rating"]["age_days"]), ("AA-", rated, 40))
            check("the platform, the stated yield and the maturity are as recorded", (b["platform"], b["stated_yield"], b["maturity_on"], b["matured"]),
                  ("A demonstration bond platform (invented)", 9.9, matures, False))
            check("with every fact on file nothing reads not assessed", (b["not_assessed"], b["note"]), ([], None))
            check("no yield to maturity is worked", "ytm" in " ".join(b), False)
            ev = (await s.execute(select(func.count()).select_from(HeldAwayHolding).where(HeldAwayHolding.status == "current"))).scalar_one()

            print("\n=== A second bond is a second bond; a newer statement replaces the first ===")
            second = await bonds.record_bond(s, firm, R.ADVISER, by="adviser", **{**terms, "isin": "INE000000002", "value": 500_000, "face_value": 500, "rating": None,
                                                                                    "rating_agency": None, "rated_on": None, "stated_yield": None, "coupon_rate": None})
            check("two bonds at one institution stand side by side", len([h for h in second["holdings"] if h["kind"] == "listed_bond"]), 2)
            sb = second["bond"]["bond"]
            check("a fact not recorded reads not assessed, and nothing stands in for it", (sb["rating"], sb["stated_yield"], sb["annual_coupon"], sorted(sb["not_assessed"])),
                  (None, None, None, ["coupon", "rating", "stated yield"]))
            again = await bonds.record_bond(s, firm, R.ADVISER, by="adviser", **{**terms, "value": 1_030_000, "stated_yield": 9.6})
            bonds_now = [h for h in again["holdings"] if h["kind"] == "listed_bond"]
            check("a newer statement replaces the same bond, so net worth counts it once", (len(bonds_now), sorted(h["value"] for h in bonds_now)), (2, [500_000.0, 1_030_000.0]))
            check("and carries the new yield", [h["bond"]["stated_yield"] for h in bonds_now if h["value"] == 1_030_000.0], [9.6])
            check("the replaced line is no longer current", (await s.execute(select(func.count()).select_from(HeldAwayHolding).where(HeldAwayHolding.status == "current"))).scalar_one(), ev + 1)
            gen = await india_savings.record(s, firm, R.ADVISER, by="adviser", household_id=iyer.id, kind="listed_bond", institution="A demonstration depository (invented)", value=10_000,
                                             value_on=today, document="Statement, filed", account_label="OLD-BOND")
            old = next(h for h in gen["holdings"] if h.get("account_label") == "OLD-BOND")
            check("a bond recorded the old way still reads, every fact not assessed", (old["bond"]["rating"], len(old["bond"]["not_assessed"])), (None, 6))

            print("\n=== A distribution split into its parts ===")
            dt = dict(household_id=iyer.id, person_id=lakshmi.id, trust_kind="reit", unit_name="A demonstration REIT (invented)", paid_on=today - timedelta(days=20),
                      document="Distribution statement, filed", interest=1_200, dividend=800, repayment_of_capital=500, other=0, stated_total=2_500)
            d0 = (await s.execute(select(func.count()).select_from(ReitDistribution))).scalar_one()
            pd = await bonds.prepare_distribution(s, firm, R.ADVISER, **dt)
            check("a card carries the parts, their total and the tax year", (pd["parts"]["interest"], pd["total"], bool(pd["tax_year"])), (1200.0, 2500.0, True))
            check("showing it writes nothing", (await s.execute(select(func.count()).select_from(ReitDistribution))).scalar_one(), d0)
            await refused("compliance does not record one", bonds.prepare_distribution(s, firm, R.COMPLIANCE, **dt), "records")
            await refused("parts that do not add to the stated total are refused", bonds.prepare_distribution(s, firm, R.ADVISER, **{**dt, "stated_total": 2_600}), "add to")
            await refused("no parts at all is refused", bonds.prepare_distribution(s, firm, R.ADVISER, **{**dt, "interest": None, "dividend": None, "repayment_of_capital": None, "stated_total": None}), "parts")
            await refused("a negative part is refused", bonds.prepare_distribution(s, firm, R.ADVISER, **{**dt, "other": -5, "stated_total": None}), "below")
            await refused("a trust that is neither is refused", bonds.prepare_distribution(s, firm, R.ADVISER, **{**dt, "trust_kind": "fund"}), "reit or an invit")
            await refused("a day ahead is refused", bonds.prepare_distribution(s, firm, R.ADVISER, **{**dt, "paid_on": today + timedelta(days=1)}), "ahead")
            await refused("a unitholder from another household is refused", bonds.prepare_distribution(s, firm, R.ADVISER, **{**dt, "person_id": people["Subir Banerjee"].id}), "not in this household")
            first = await bonds.record_distribution(s, firm, R.ADVISER, by="adviser", **dt)
            check("recorded, the shares are as the statement splits it", first["recorded"]["shares"], {"interest": 48.0, "dividend": 32.0, "repayment_of_capital": 20.0, "other": 0.0})
            check("the year's totals add the parts, not the total alone", (first["years"][0]["parts"]["interest"], first["years"][0]["total"]), (1200.0, 2500.0))
            await refused("the same distribution twice is refused", bonds.prepare_distribution(s, firm, R.ADVISER, **dt), "already on file")
            await refused("a correction needs its reason", bonds.prepare_distribution(s, firm, R.ADVISER, **{**dt, "corrects_id": first["recorded"]["id"], "interest": 1_300, "stated_total": None}), "why")
            fixed = await bonds.record_distribution(s, firm, R.ADVISER, by="adviser", **{**dt, "corrects_id": first["recorded"]["id"], "interest": 1_300, "stated_total": None,
                                                                                           "reason": "The statement was reissued"})
            check("a correction stands in place of the first: one row reads, the year follows", (len(fixed["rows"]), fixed["rows"][0]["total"], fixed["years"][0]["total"]), (1, 2_600.0, 2_600.0))
            check("the first row is still on record, never edited", (await s.execute(select(func.count()).select_from(ReitDistribution))).scalar_one(), d0 + 2)
            await refused("a corrected row cannot be corrected again", bonds.prepare_distribution(s, firm, R.ADVISER, **{**dt, "corrects_id": first["recorded"]["id"], "reason": "Again, for a test"}), "already been corrected")
            inv = await bonds.record_distribution(s, firm, R.OPERATIONS, by="ops", household_id=iyer.id, trust_kind="invit", unit_name="A demonstration InvIT (invented)",
                                                  paid_on=today - timedelta(days=5), document="InvIT statement, filed", interest=700, other=300)
            check("an InvIT is its own row and the year totals both", (len(inv["rows"]), inv["years"][0]["total"]), (2, 3_600.0))
            none = await bonds.distributions(s, firm, homes["The Banerjee Household"].id)
            check("a household with none reads none on file, not zero paid", (none["rows"], "does not mean none was paid" in none["not_on_file"]), ([], True))
            check("the savings view carries them with the bond facts", (len((await india_savings.household_view(s, firm, iyer.id))["distributions"]), "bond" in next(
                h for h in (await india_savings.household_view(s, firm, iyer.id))["holdings"] if h["kind"] == "listed_bond")), (2, True))

            print("\n=== The bond line in the after-tax comparison ===")
            cmp = await india_after_tax.comparison(s, firm, household_id=iyer.id, amount=1_000_000, months=36)
            rows = {r["name"]: r for r in cmp["taxpayers"]}
            kb = rows["Karthik Iyer"]
            check("the holder's row has a bond line for each bond", sorted(x["label"] for x in kb["bonds"]), ["INE000000001", "INE000000002", "OLD-BOND"])
            line = next(x for x in kb["bonds"] if x["label"] == "INE000000001")
            expect = india_after_tax.held("deposit", 9.6, 1_000_000, 36, india_after_tax.effective_rates(0.3, kb["surcharge_rate"]), treatment="interest")
            check("it is the stated yield taxed as interest at slab", (line["state"], line["after_tax_value"], line["stated_yield"]), ("assessed", expect["after_tax_value"], 9.6))
            check("a bond with no stated yield is not assessed, and no yield stands in", [(x["state"], x.get("after_tax_value")) for x in kb["bonds"] if x["label"] == "INE000000002"], [("not_assessed", None)])
            check("the gain away from par is named as not modelled", any("away from par" in n for n in cmp["not_modelled"]), True)
            others = [r for n, r in rows.items() if n != "Karthik Iyer" and r["state"] == "assessed"]
            check("another taxpayer's row carries no bond of Karthik's", all(not [x for x in o["bonds"] if x["label"] == "INE000000001"] for o in others), True)

            print("\n=== The tools, their cards and who holds them ===")
            for key in ("record_bond_facts", "record_reit_distribution"):
                check(f"{key} stops for a Confirm card, for staff who record", (TOOLS[key].change_state, UserRole.CLIENT in TOOLS[key].roles_required, UserRole.COMPLIANCE in TOOLS[key].roles_required),
                      (ToolChangeState.PAUSE_FOR_CONFIRMATION, False, False))
            check("read_bonds_reits changes nothing and no client holds it", (TOOLS["read_bonds_reits"].change_state, UserRole.CLIENT in TOOLS["read_bonds_reits"].roles_required), (ToolChangeState.NO, False))
            adv = ToolExecutors(s, users[R.ADVISER].id, R.ADVISER, firm.id)
            comp = ToolExecutors(s, users[R.COMPLIANCE].id, R.COMPLIANCE, firm.id)
            t = {k: (str(v) if k in ("household_id", "person_id") else (v.isoformat() if hasattr(v, "isoformat") else v)) for k, v in
                 {**terms, "isin": "INE000000003", "value": 250_000, "face_value": 250, "units": 1_000}.items()}
            n1 = (await s.execute(select(func.count()).select_from(HeldAwayHolding))).scalar_one()
            card = await adv.preview_change("record_bond_facts", t)
            labels = {r["label"]: r["value"] for r in card["rows"]}
            check("the bond card names the rating with its agency and day, the yield and the platform", (labels["Rating"].startswith("AA- by A demonstration agency"), "9.9" in labels["Stated yield"],
                                                                                                         labels["Platform"].startswith("A demonstration bond platform")), (True, True, True))
            check("a card writes nothing by being shown", (await s.execute(select(func.count()).select_from(HeldAwayHolding))).scalar_one(), n1)
            await refused("compliance's card is refused: not its to record", comp.preview_change("record_bond_facts", t), "records")
            await refused("a card for a rating missing its day is refused", adv.preview_change("record_bond_facts", {**t, "rated_on": ""}), "all three or none")
            done = await adv.execute("record_bond_facts", t)
            check("confirmed, it is recorded once and the message says nothing is bought or sold", ((await s.execute(select(func.count()).select_from(HeldAwayHolding))).scalar_one(),
                                                                                                  "buys and sells nothing" in done["message"]), (n1 + 1, True))
            dcard = await adv.preview_change("record_reit_distribution", {"household_id": str(iyer.id), "trust_kind": "reit", "unit_name": "Another demonstration REIT (invented)",
                                                                           "paid_on": (today - timedelta(days=3)).isoformat(), "document": "Statement, filed", "dividend": 900, "interest": 100})
            dl = {r["label"]: r["value"] for r in dcard["rows"]}
            check("the distribution card shows each part and the total", (dl["Interest"].replace(",", "").endswith("100.00") or "100" in dl["Interest"], "1,000" in dl["Total"]), (True, True))
            await refused("a card that would not add to the statement is refused", adv.preview_change("record_reit_distribution", {
                "household_id": str(iyer.id), "trust_kind": "reit", "unit_name": "Another demonstration REIT (invented)", "paid_on": (today - timedelta(days=3)).isoformat(),
                "document": "Statement, filed", "dividend": 900, "stated_total": 5}), "add to")
            await adv.execute("record_reit_distribution", {"household_id": str(iyer.id), "trust_kind": "reit", "unit_name": "Another demonstration REIT (invented)",
                                                           "paid_on": (today - timedelta(days=3)).isoformat(), "document": "Statement, filed", "dividend": 900, "interest": 100})
            read = await comp.execute("read_bonds_reits", {"household_id": str(iyer.id)})
            check("compliance reads them; the message says nothing is fetched or sold", ("nothing is fetched" in read["message"], len(read["bonds"]), len(read["distributions"])), (True, 4, 3))
            book = await comp.execute("read_bonds_reits", {})
            check("the book's reading covers every household", len(book["bonds"]) >= len(read["bonds"]), True)
            await refused("another firm's household is not found", comp.execute("read_bonds_reits", {"household_id": "00000000-0000-0000-0000-000000000001"}))
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
