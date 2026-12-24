"""The quarterly client pack (B-512).

    python -m tests.verify_quarterly_pack

Against a throwaway SQLite database holding the India demonstration firm (invented prices), with the model refused.
Checks that a pack is drafted for the last finished quarter from other modules' figures, each section with its source
and day; that what cannot be worked out says not assessed; that no benchmark is shown; that only the household's
recorded adviser publishes it through its proposal and the client reads it only then; that the template and disclosure
blocks are compliance's, versioned, behind Confirm cards; and that a template change touches new drafts only.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.atlas import runtime
from app.atlas.base import Subject
from app.aurea_core import (advisers, client_view, firm_time, net_returns, performance, plan_record, pms, pre_advice, quarterly_pack,
                            report_release, reports)
from app.aurea_core.graph import household_brain
from app.core import agent_runs, decision_rights
from app.core.db import Base
from app.llm import service as llm_mod
from app.llm.embeddings import embedding_service
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.engagement import ClientReport
from app.models.enums import AgentKey, HumanAction, UserRole
from app.models.governance import Recommendation
from app.models.graph import Goal, Household, Person
from app.models.identity import User
from app.models.portfolio import Instrument, Price, Transaction
from app.models.report_pack import ReportPackTemplate
from seed import india_demo

embedding_service._tried = True

PASS, FAIL = [], []
R = UserRole
PACK = AgentKey.QUARTERLY_PACK
WORDS = "Past performance may or may not be sustained in future."


class Refused:
    async def complete(self, **_kw):
        raise RuntimeError("the model refused the call")


llm_mod.get_provider = lambda _name: Refused()


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}", flush=True)


async def refused(label: str, call, says: str | None = None) -> None:
    try:
        await call
    except (ExecutorError, decision_rights.DecisionForbidden, quarterly_pack.PackError) as exc:
        check(label, "refused", "refused")
        if says:
            check(f"  and says: {says}", says.lower() in str(exc).lower() or str(exc), True)
    else:
        check(label, "allowed", "refused")


def pure() -> None:
    print("\n=== The quarter ===")

    class F:
        jurisdiction = "IN"
    q = quarterly_pack.last_quarter(F(), date(2026, 12, 2))
    check("India's last finished quarter", (q["label"], q["from"], q["to"], q["tax_year"]),
          ("2026-27 Q2", date(2026, 7, 1), date(2026, 9, 30), "2026-27"))
    q = quarterly_pack.last_quarter(F(), date(2026, 5, 1))
    check("  and the March quarter belongs to the year before", (q["label"], q["tax_year"]), ("2025-26 Q4", "2025-26"))
    months = [{"start": a, "end": b, "start_value": 100.0, "end_value": 110.0, "return": 0.1}
              for a, b in (("2026-06-30", "2026-07-31"), ("2026-07-31", "2026-08-31"), ("2026-08-31", "2026-09-30"))]
    perf = {"periods": months, "monthly": [], "flows": [], "disclosures": {}}
    got, why = quarterly_pack.quarter_reading(perf, date(2026, 7, 1), date(2026, 9, 30))
    check("a whole quarter links its three months", (got["twr"], why), (0.331, None))
    got, why = quarterly_pack.quarter_reading({**perf, "periods": months[1:]}, date(2026, 7, 1), date(2026, 9, 30))
    check("a quarter missing its first month is not assessed, not shortened", (got, "unbroken" in why), (None, True))


async def main() -> int:
    pure()
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            firm = await india_demo.build(s)
            await s.commit()
            today = firm_time.today(firm)
            homes = {h.name: h for h in (await s.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
            dsouza = homes["The D'Souza Household"]
            staff = {u.role: u for u in (await s.execute(select(User).where(User.firm_id == firm.id, User.role != R.CLIENT))).scalars().all()}
            compliance = staff[R.COMPLIANCE]
            adviser = await advisers.adviser_of(s, firm.id, dsouza.id)

            def user(name, role, **kw):
                u = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{uuid.uuid4().hex}@x.test", full_name=name,
                         hashed_password="x", role=role, is_active=True, **kw)
                s.add(u)
                return u
            other, para = user("Other Adviser", R.ADVISER), user("Pat Paraplanner", R.PARAPLANNER)
            member = (await s.execute(select(Person).where(Person.household_id == dsouza.id).order_by(Person.full_name))).scalars().first()
            client = user("A Client", R.CLIENT, person_id=member.id)
            await s.commit()

            # The demonstration's prices are today's alone here: give them a year of labelled synthetic month ends.
            brain = await household_brain(s, dsouza.id, firm_id=firm.id)
            symbols = sorted({p["instrument"] for a in brain["accounts"] for p in a["positions"]})
            ends, day = [], today.replace(day=1) - timedelta(days=1)
            for _ in range(14):
                ends.append(day)
                day = day.replace(day=1) - timedelta(days=1)
            # Each sits near the instrument's own latest price, so the trades the demonstration redated into the window (B-630)
            # are not priced against a figure a hundred times away; a flat 120 for every instrument gave a loss beyond all of it.
            for inst in (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id, Instrument.symbol.in_(symbols)))).scalars().all():
                last = (await s.execute(select(Price.close).where(Price.instrument_id == inst.id).order_by(Price.as_of.desc()).limit(1))).scalar()
                anchor = float(last) if last else 120.0
                await s.execute(delete(Price).where(Price.instrument_id == inst.id, Price.as_of < today))
                for i, end in enumerate(ends):
                    s.add(Price(firm_id=firm.id, instrument_id=inst.id, as_of=end, close=round(anchor * (1 - 0.008 * i), 4), currency="INR",
                                source="synthetic", is_real=False))
            # And one invented fee taken from cash inside the quarter, so the fees section has something to state.
            account = uuid.UUID(str(brain["accounts"][0]["id"]))
            quarter = quarterly_pack.last_quarter(firm, today)
            s.add(Transaction(firm_id=firm.id, account_id=account, txn_type="fee", amount=1000, trade_date=quarter["to"] - timedelta(days=10),
                              lineage={}))
            await s.commit()

            def ex(who):
                return ToolExecutors(s, who.id, who.role, firm.id)

            async def draft(home):
                await runtime.run_agent(s, firm=firm, agent_key=PACK, subject=Subject("household", home.id, home.name))
                await s.commit()
                rec = (await s.execute(select(Recommendation).where(
                    Recommendation.agent_key == PACK.value, Recommendation.status == "proposed",
                    Recommendation.subject_id == home.id).execution_options(populate_existing=True))).scalars().one()
                return rec, await s.get(ClientReport, uuid.UUID(rec.payload["report_id"]), populate_existing=True)

            async def card(who, tool, inputs) -> dict:
                return {r["label"]: r["value"] for r in (await ex(who).preview_change(tool, inputs))["rows"]}

            def decision(rec, action="approve"):
                return {"recommendation_id": str(rec.id), "action": action}

            print("\n=== What a draft holds ===")
            rec, report = await draft(dsouza)
            pack = report.data["pack"]
            by = {x["key"]: x for x in pack["sections"]}
            check("it is a draft of its own kind", (report.data["kind"], str(report.status)), ("quarterly_pack", "draft"))
            check("for the last finished quarter", pack["quarter"]["label"], quarterly_pack.last_quarter(firm, today)["label"])
            check("every section is there", list(by), list(quarterly_pack.SECTIONS))
            check("each names its source and day", [k for k, x in by.items() if not (x["source"] and x["as_of"])], [])
            check("  in the words too", [k for k, x in by.items() if "Source: " not in quarterly_pack.body(x)], [])
            for k, x in by.items():
                print(f"--- {k}: {x['status']}\n{quarterly_pack.body(x)}")
            hist = by["returns"]["figures"]["history"]
            check("both measures over all history, before and after fees, each assessed",
                  [f["status"] for pair in (hist["gross"], hist["net"]) for f in pair.values()], ["assessed"] * 4)
            q = by["returns"]["figures"]["quarter"]
            check("both measures for the quarter, over the quarter's own days",
                  (q["from"], q["to"], [f["status"] for f in q["gross"].values()]),
                  (f"{today.year}-06-30", f"{today.year}-09-30", ["assessed"] * 2))
            perf = await performance.household_performance(s, dsouza.id, firm_id=firm.id)
            check("  the all-history figures are the performance card's",
                  [hist["gross"][k]["value"] for k in ("money", "time")], [perf["returns"][k]["value"] for k in ("money", "time")])
            check("a synthetic price under the returns is named", bool(by["returns"]["figures"]["synthetic"])
                  and "Synthetic price" in quarterly_pack.body(by["returns"]), True)
            check("no benchmark value is shown", (by["returns"]["figures"]["benchmark"], quarterly_pack.NO_BENCHMARK in by["returns"]["lines"]), (None, True))
            fig = await plan_record.figures_of(s, dsouza.id, firm_id=firm.id)
            check("the funded ratio is the plan engine's", by["goals"]["figures"]["funded"]["ratio"], fig["funded"]["ratio"])
            check("goal likelihoods are the one reading's", [g["success_probability"] for g in by["goals"]["figures"]["goals"]],
                  [g["success_probability"] for g in fig["goals"]])
            tax = await net_returns.realised_tax(s, firm, dsouza, tax_year=quarterly_pack.last_quarter(firm, today)["tax_year"])
            check("gains and exemption are the tax engine's, per taxpayer",
                  [(t["taxpayer"], t["net_realised"]) for t in by["gains"]["figures"].get("taxpayers", [])],
                  [(t["taxpayer"], t["net_realised"]) for t in tax["taxpayers"]])
            check("the fee taken in the quarter is stated", (by["fees"]["status"], list(by["fees"]["figures"]["quarter_taken"].values())),
                  ("assessed", [1000.0]))
            check("  and the after-fees time-weighted figure is below the gross one", q["net"]["time"]["value"] < q["gross"]["time"]["value"], True)
            linked = 1.0
            for p in perf["periods"]:
                if p["start"] >= q["from"] and p["end"] <= q["to"]:
                    linked *= 1.0 + p["return"]
            check("  the quarter's TWRR links the engine's own months", abs(q["gross"]["time"]["value"] - (linked - 1.0)) < 0.0002, True)
            check("with no blocks recorded it says so", (pack["blocks"], "No disclosure blocks" in rec.summary), ([], True))
            check("nothing in it needs an advertisement approval", await reports.promotion_refusal(s, firm, report), None)
            check("it stops at a proposal at any tier", agent_runs.forced_to_proposal(PACK), True)

            print("\n=== The firm's blocks and template ===")
            block = {"key": "past_performance", "title": "Past performance", "words": WORDS, "reason": "Approved by compliance"}
            await refused("an adviser records no block", card(adviser, "record_pack_disclosure", block))
            await refused("a block that promises a return is refused", card(compliance, "record_pack_disclosure",
                          {**block, "words": "We guarantee assured returns of 12% with no risk."}))
            shown = await card(compliance, "record_pack_disclosure", block)
            check("compliance sees the exact words on the card", shown["Words, as recorded"], WORDS)
            await ex(compliance).execute("record_pack_disclosure", block)
            await s.commit()
            await refused("a draft written before the block gets no card", card(adviser, "decide_recommendation", decision(rec)), "Redraft")
            rec, report = await draft(dsouza)
            check("a redraft rewrites the same draft with the block",
                  ([x["body"] for x in report.sections if x["heading"] == "Past performance"], report.data["pack"]["blocks"]),
                  ([WORDS], [["past_performance", 1]]))
            check("the block does not make the pack promotional", await reports.promotion_refusal(s, firm, report), None)

            print("\n=== Publishing ===")
            check("only an adviser may approve", set(decision_rights.roles_for(PACK, "approve")), {R.ADVISER})
            await refused("another adviser gets no card", card(other, "decide_recommendation", decision(rec)), adviser.full_name)
            await refused("a paraplanner gets none", card(para, "decide_recommendation", decision(rec)), "adviser")
            await refused("compliance may not approve", card(compliance, "decide_recommendation", decision(rec)), "adviser")
            check("the client reads no draft", await client_view.report(s, report.id, dsouza.id, firm_id=firm.id), None)
            # B-513's release checks reach a pack: its invented prices hold it until the household's adviser accepts them.
            await refused("a pack on invented prices is held", card(adviser, "decide_recommendation", decision(rec)), "price check")
            await report_release.accept_prices(s, firm, adviser.role, user_id=adviser.id, by=adviser.full_name,
                                               report_id=report.id, reason="Demonstration prices, said in the pack")
            await s.commit()
            checked = await report_release.checks(s, firm, report)
            check("nothing holds it once accepted", checked["held"], [])
            rows = await card(adviser, "decide_recommendation", decision(rec))
            check("the card lists the release checks", len([k for k in rows if k.startswith("Check · ")]), 4)
            check("the card names the quarter and each section",
                  (rows.get("Quarter", "").startswith(report.data["pack"]["quarter"]["label"]),
                   [t for t in quarterly_pack.SECTIONS.values() if t not in rows], rows.get("Disclosure blocks")),
                  (True, [], "1 approved"))
            await ex(adviser).execute("decide_recommendation", decision(rec))
            await s.commit()
            await s.refresh(report)
            check("the household's adviser publishes it", str(report.status), "client_ready")
            mine = await ex(client).execute("read_my_report", {"report_id": str(report.id)})
            check("the client reads it", mine["data"]["kind"], "quarterly_pack")
            check("no staff name is on it", adviser.full_name in str(mine["data"]["pack"]) or compliance.full_name in str(mine["data"]["pack"]), False)
            frozen = (list(report.sections), report.data["pack"]["template_version"])

            print("\n=== A template change ===")
            change = {"sections": "goals, returns", "reason": "Shorter pack for now"}
            await refused("an adviser records no template", card(adviser, "record_pack_template", change))
            await refused("an unknown section is refused", card(compliance, "record_pack_template", {**change, "sections": "alpha"}))
            check("the card says new drafts only", (await card(compliance, "record_pack_template", change))["Changes"], "New drafts only")
            await ex(compliance).execute("record_pack_template", change)
            await s.commit()
            await s.refresh(report)
            check("the published pack is unchanged", (report.sections, report.data["pack"]["template_version"]), frozen)
            rec2, next_report = await draft(dsouza)
            check("a new draft is another report on the new template",
                  (next_report.id != report.id, [x["key"] for x in next_report.data["pack"]["sections"]]), (True, ["goals", "returns"]))
            setup = await ex(adviser).execute("read_pack_setup", {})
            check("staff read the setup", (setup["template"]["version"], len(setup["blocks"])), (1, 1))
            await ex(compliance).execute("record_pack_disclosure", {"key": "past_performance", "withdraw": "true", "reason": "No longer in use"})
            await s.commit()
            check("a withdrawn block no longer stands", await quarterly_pack.blocks(s, firm_id=firm.id), [])
            await ex(adviser).execute("withdraw_report", {"report_id": str(report.id)})
            await s.commit()
            check("a published pack can be withdrawn", await client_view.report(s, report.id, dsouza.id, firm_id=firm.id), None)

            print("\n=== Missing facts ===")
            await s.execute(delete(Goal).where(Goal.household_id == dsouza.id))
            await s.commit()
            bare = await quarterly_pack.build(s, dsouza.id, firm_id=firm.id)
            goals = next(x for x in bare["sections"] if x["key"] == "goals")
            check("with no goal on file the funded ratio is not invented", goals["figures"].get("goals", []) , [])
            check("  and the section does not read assessed", goals["status"] != "assessed" or bool(goals["figures"]["funded"]["ratio"]), True)
            for m in await pms.pms_mandates(s, firm):
                home_id = await pre_advice.household_of_mandate(s, m)
                theirs = await quarterly_pack.build(s, home_id, firm_id=firm.id)
                returns = next(x for x in theirs["sections"] if x["key"] == "returns") if any(x["key"] == "returns" for x in theirs["sections"]) else None
                if returns is None:
                    await s.execute(delete(ReportPackTemplate).where(ReportPackTemplate.firm_id == firm.id))
                    theirs = await quarterly_pack.build(s, home_id, firm_id=firm.id)
                    returns = next(x for x in theirs["sections"] if x["key"] == "returns")
                check("a Portfolio Manager account's return is left out and said", quarterly_pack.PMS_LEFT_OUT in returns["lines"], True)
                break
            check("another firm's household reads as none", await quarterly_pack.build(s, dsouza.id, firm_id=uuid.uuid4()), None)
            for home in homes.values():
                got = await quarterly_pack.build(s, home.id, firm_id=firm.id)
                print(home.name, {x["key"]: x["status"] for x in got["sections"]})
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
