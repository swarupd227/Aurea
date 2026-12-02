"""Release checks, return outliers, restatements and delivery evidence for client reports (B-513).

    python -m tests.verify_report_release

Against a throwaway SQLite database holding the India demonstration firm (invented prices), with the model refused.
Checks that:

  - a draft resting on a synthetic price is not published until the household's adviser accepts those exact prices with
    a reason, through a Confirm card that writes nothing by being shown; a different set of flags asks again;
  - the reconciliation standing and the benchmark map are shown and hold nothing;
  - with no band recorded outliers are not assessed; with one, a month outside it is listed with the money that moved,
    dispositioned by a person, and holds nothing;
  - a restatement keeps the released report as it was, with tier and cause, and names its replacement once published;
  - delivery counts only with evidence: sent is not proof, a bounce stays to be worked, the client opening it in Canvas
    is recorded once and nobody else's opening is;
  - the firm's measures read not assessed on an empty denominator; roles, firm scope and clients are refused.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import canvas, engage
from app.atlas import runtime
from app.atlas.base import Subject
from app.aurea_core import advisers, firm_time, pre_advice, report_release as rr, reports
from app.aurea_core.graph import household_brain
from app.aurea_core.valuation import revalue_firm
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState
from app.llm import service as llm_mod
from app.llm.embeddings import embedding_service
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.report_release_executors import REPORT_RELEASE_TOOLS, WRITES
from app.models.engagement import ClientReport
from app.models.enums import AgentKey, HumanAction, UserRole
from app.models.governance import LedgerEntry, Recommendation
from app.models.graph import Household, Person
from app.models.identity import User
from app.models.portfolio import Instrument, Price
from app.models.report_release import (
    ReportDelivery, ReportPriceAcceptance, ReportRestatement, ReturnBand, ReturnOutlier,
)
from app.models.tenant import Firm
from seed import india_demo

embedding_service._tried = True     # no model is downloaded

PASS, FAIL = [], []
R = UserRole
REPORTING = AgentKey.RESEARCH_REPORTING
ROOT = Path(__file__).resolve().parents[2]
TABLES = (ReportPriceAcceptance, ReturnBand, ReturnOutlier, ReportRestatement, ReportDelivery)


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
    except (ExecutorError, pre_advice.PreAdviceError, rr.ReleaseError) as exc:
        check(label, "refused", "refused")
        if says:
            check(f"  and says: {says}", says.lower() in str(exc).lower() or str(exc), True)
    else:
        check(label, "allowed", "refused")


def month_ends(today: date, n: int) -> list[date]:
    out, d = [], today.replace(day=1) - timedelta(days=1)
    for _ in range(n):
        out.append(d)
        d = d.replace(day=1) - timedelta(days=1)
    return sorted(out)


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
            homes = {h.name: h for h in (await s.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
            home = homes["The D'Souza Household"]
            staff = {u.role: u for u in (await s.execute(select(User).where(User.firm_id == firm.id, User.role != R.CLIENT))).scalars().all()}
            compliance = staff[R.COMPLIANCE]
            adviser = await advisers.adviser_of(s, firm.id, home.id)

            def user(name, role, **kw):
                u = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{uuid.uuid4().hex}@x.test", full_name=name,
                         hashed_password="x", role=role, is_active=True, **kw)
                s.add(u)
                return u
            other, para = user("Other Adviser", R.ADVISER), user("Pat Paraplanner", R.PARAPLANNER)
            research, ops = user("Rae Search", R.RESEARCH_CIO), user("Olu Ops", R.OPERATIONS)
            member = (await s.execute(select(Person).where(Person.household_id == home.id).order_by(Person.full_name))).scalars().first()
            client = user("A Client", R.CLIENT, person_id=member.id)
            stranger = Firm(id=uuid.uuid4(), name="Other", slug="other-firm", base_currency="INR", jurisdiction="IN")
            s.add(stranger)
            await s.commit()

            def ex(who):
                return ToolExecutors(s, who.id, who.role, firm.id)

            async def rows_in(model) -> int:
                return (await s.execute(select(func.count()).select_from(model))).scalar_one()

            async def draft():
                await runtime.run_agent(s, firm=firm, agent_key=REPORTING, subject=Subject("household", home.id, home.name))
                await s.commit()
                rec = (await s.execute(select(Recommendation).where(
                    Recommendation.agent_key == REPORTING.value, Recommendation.status == "proposed",
                    Recommendation.subject_id == home.id).execution_options(populate_existing=True))).scalars().one()
                return rec, await s.get(ClientReport, uuid.UUID(rec.payload["report_id"]), populate_existing=True)

            async def approve(rec, who=adviser):
                await runtime.decide(s, firm=firm, recommendation=rec, action=HumanAction.APPROVE, actor_id=who.id,
                                     actor_label=f"{who.full_name} ({who.role})")
                await s.commit()

            async def card(who, tool, **inputs) -> dict:
                before = [await rows_in(t) for t in TABLES] + [await rows_in(LedgerEntry)]
                got = await ex(who).preview_change(tool, inputs)
                check(f"  the {tool} card writes nothing", [await rows_in(t) for t in TABLES] + [await rows_in(LedgerEntry)], before)
                return {r["label"]: r["value"] for r in got["rows"]}

            async def run(who, tool, **inputs) -> dict:
                out = await ex(who).execute(tool, inputs)
                await s.commit()
                return out

            def by_key(result) -> dict:
                return {c["key"]: c for c in result["checks"]}

            print("\n=== Nothing released yet ===", flush=True)
            first = await rr.overview(s, firm)
            check("every measure with an empty denominator is not assessed",
                  [m["share"] for m in first["measures"]], [None, None, None])

            print("\n=== The price check holds ===", flush=True)
            rec, report = await draft()
            rid = str(report.id)
            view = await run(adviser, "read_report_release", report_id=rid)
            found = by_key(view)
            check("the draft's synthetic prices are held", (found["prices"]["state"], view["held"], bool(found["prices"]["flags"]["synthetic"])),
                  ("held", ["prices"], True))
            check("only the price check can hold", {k: c["holds"] for k, c in found.items()},
                  {"prices": True, "reconciliation": False, "benchmarks": False, "outliers": False})
            check("with no band recorded outliers are not assessed", found["outliers"]["state"], "not_assessed")
            check("the benchmark map names the accounts with none", (found["benchmarks"]["state"], bool(found["benchmarks"]["uncovered"])),
                  ("shown", True))
            await refused("approving it is refused", approve(rec), "price check")
            await refused("so is the Confirm card of the approval",
                          ex(adviser).preview_change("decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"}),
                          "accept_report_prices")
            await s.refresh(report)
            check("the report is still a draft", (str(report.status), report.published_at), ("draft", None))
            why = "Demonstration prices, the client is told so in the report"
            await refused("another adviser cannot accept them", run(other, "accept_report_prices", report_id=rid, reason=why), "recorded adviser")
            await refused("operations cannot", run(ops, "accept_report_prices", report_id=rid, reason=why), "recorded adviser")
            await refused("a reason is needed", run(adviser, "accept_report_prices", report_id=rid, reason="ok"), "reason")
            shown = await card(adviser, "accept_report_prices", report_id=rid, reason=why)
            check("the card names the prices and the reason", (shown["Reason"], "synthetic" in shown["Prices accepted"]), (why, True))
            out = await run(adviser, "accept_report_prices", report_id=rid, reason=why)
            check("accepted, and nothing holds", (by_key(out)["prices"]["state"], out["held"]), ("accepted", []))
            await refused("it is not accepted twice", run(adviser, "accept_report_prices", report_id=rid, reason=why), "already")

            kept = dict(report.data)
            report.data = {**kept, "price_basis": {**kept["price_basis"], "unpriced": ["NEWFLAG"]}}
            await s.flush()
            check("a different set of flags is held again", (await rr.price_check(s, firm, report))["state"], "held")
            report.data = {**kept, "price_basis": {**kept["price_basis"], "synthetic": [], "stale": [], "unpriced": []}}
            await s.flush()
            check("a draft with no flag passes", (await rr.price_check(s, firm, report))["state"], "passed")
            report.data = kept
            await s.commit()

            await refused("a draft cannot be restated", run(adviser, "restate_report", report_id=rid, tier=1, cause="A wrong price"), "never reached")
            await refused("nor its delivery recorded",
                          run(adviser, "record_report_delivery", report_id=rid, channel="email", status="sent", on_date=today.isoformat(),
                              recipient="Client", evidence="msg-0001"), "not published")
            got = await ex(adviser).preview_change("decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"})
            lines = {r["label"]: r["value"] for r in got["rows"]}
            check("the approval card lists the four checks",
                  [k for k in lines if k.startswith("Check · ")],
                  ["Check · Prices", "Check · Reconciliation", "Check · Benchmark map", "Check · Return outliers"])
            check("  with who accepted the price and why", why in lines["Check · Prices"], True)
            await approve(rec)
            await s.refresh(report)
            check("approved and published", str(report.status), "client_ready")

            print("\n=== Delivery evidence ===", flush=True)
            check("published is not delivered", (await rr.report_view(s, firm, report.id))["delivery"]["state"], "none_recorded")
            sent = dict(report_id=rid, channel="email", status="sent", on_date=today.isoformat(), recipient="The client", evidence="msg-0001")
            await refused("no evidence, not recorded", run(adviser, "record_report_delivery", **{**sent, "evidence": ""}), "evidence")
            await refused("a day not yet arrived is refused",
                          run(adviser, "record_report_delivery", **{**sent, "on_date": (today + timedelta(days=2)).isoformat()}), "not arrived")
            await refused("a status nobody reports is refused", run(adviser, "record_report_delivery", **{**sent, "status": "opened"}), "status")
            await refused("research does not record delivery", run(research, "record_report_delivery", **sent), "paraplanner")
            shown = await card(para, "record_report_delivery", **sent)
            check("the card says nothing is sent", shown["Sends"], "Nothing")
            out = await run(para, "record_report_delivery", **sent)
            check("sent is not proof", out["delivery"]["state"], "sent_not_proven")
            out = await run(para, "record_report_delivery", **{**sent, "status": "bounced", "evidence": "bounce-0001"})
            check("a bounce is to be worked", (out["delivery"]["state"], out["delivery"]["days_since_failure"]), ("failed", 0))
            check("  and listed for the firm", [x["state"] for x in (await rr.overview(s, firm))["to_work"]], ["failed"])

            async def opens(who):
                await canvas.canvas_report(report.id, user=who, firm=firm, db=s)
                await s.commit()
                return [d for d in (await rr.report_view(s, firm, report.id))["deliveries"] if d["channel"] == "canvas"]

            check("staff opening it is not delivery", len(await opens(adviser)), 0)
            check("the client opening it is", len(await opens(client)), 1)
            check("  kept once", len(await opens(client)), 1)
            again = await rr.report_view(s, firm, report.id)
            check("delivery is proven", again["delivery"]["state"], "proven")
            measures = {m["label"]: (m["part"], m["whole"]) for m in (await rr.overview(s, firm))["measures"]}
            check("one released report, delivery proven, none restated",
                  (measures["Released reports with delivery proven"], measures["Released reports restated"]), ((1, 1), (0, 1)))

            print("\n=== Restatement ===", flush=True)
            cause = "A holding was priced from the wrong day"
            await refused("operations cannot restate", run(ops, "restate_report", report_id=rid, tier=1, cause=cause), "compliance")
            await refused("another adviser cannot", run(other, "restate_report", report_id=rid, tier=1, cause=cause), "recorded adviser")
            await refused("a tier of 1 to 3", run(adviser, "restate_report", report_id=rid, tier=4, cause=cause), "tier")
            await refused("with a cause", run(adviser, "restate_report", report_id=rid, tier=1, cause=""), "cause")
            shown = await card(compliance, "restate_report", report_id=rid, tier=1, cause=cause)
            check("the card says the client still reads it", shown["Client can read it"], "Yes, until it is withdrawn")
            sections, title = list(report.sections), report.title
            out = await run(compliance, "restate_report", report_id=rid, tier=1, cause=cause)
            check("tier and cause recorded, no replacement yet",
                  (out["restatement"]["tier"], out["restatement"]["cause"], out["restatement"]["replaced_by"]), (1, cause, None))
            await s.refresh(report)
            check("nothing was withdrawn or rewritten", (str(report.status), report.sections == sections), ("client_ready", True))
            await refused("restated once", run(adviser, "restate_report", report_id=rid, tier=2, cause=cause), "already")
            await ex(adviser).withdraw_report({"report_id": rid})
            await s.commit()
            await asyncio.sleep(1.1)     # SQLite keeps whole seconds on a server default
            rec2, report2 = await draft()
            check("the corrected report is a new draft", report2.id != report.id, True)
            row = (await s.execute(select(ReportRestatement))).scalar_one()
            check("the released report is kept as it was", (row.kept["title"], row.kept["sections"] == sections), (title, True))
            check("a withdrawn report still counts as released", (await rr.report_view(s, firm, report.id))["released"], True)
            await run(adviser, "accept_report_prices", report_id=str(report2.id), reason=why)
            await approve(rec2)
            replaced = (await rr.report_view(s, firm, report.id))["restatement"]["replaced_by"]
            check("once published, it is named as the replacement", replaced and replaced["report_id"], str(report2.id))

            print("\n=== Return outliers ===", flush=True)
            brain = await household_brain(s, home.id, firm_id=firm.id)
            symbols = sorted({p["instrument"] for a in brain["accounts"] for p in a["positions"]})
            ends = month_ends(today, 6)
            for inst in (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id, Instrument.symbol.in_(symbols)))).scalars().all():
                await s.execute(delete(Price).where(Price.instrument_id == inst.id))
                # Flat, then a fifth up in the last month: invented for this suite, and marked real so the engine reads it.
                for d, close in [*[(d, 100) for d in ends[:-1]], (ends[-1], 120), (today - timedelta(days=1), 120)]:
                    s.add(Price(firm_id=firm.id, instrument_id=inst.id, as_of=d, close=close, currency="INR", source="yahoo", is_real=True))
            await s.flush()
            await revalue_firm(s, firm.id)
            await s.commit()
            hid = str(home.id)
            band = dict(low_pct=-5, high_pct=5, reason="The committee's monthly band for review")
            await refused("an adviser records no band", run(adviser, "record_return_band", **band), "compliance or research")
            await refused("low is below high", run(research, "record_return_band", **{**band, "low_pct": 6}), "below")
            shown = await card(research, "record_return_band", **band)
            check("the band card says none stood", shown["A month's return, now"], "None recorded")
            await run(research, "record_return_band", **band)
            scan = by_key(await run(adviser, "read_report_release", household_id=hid))["outliers"]
            check("a month outside the band is an open outlier", (scan["state"], len(scan["outliers"]) > 0, scan["open"] == len(scan["outliers"])),
                  ("shown", True, True))
            o = scan["outliers"][0]
            check("  with the money that moved beside it", ("net_flow" in o, o["return"] > 0.05, o["month_end"]), (True, True, ends[-1].isoformat()))
            what = dict(household_id=hid, mandate_id=o["mandate_id"], month_end=o["month_end"], note="Every holding rose in the month")
            await refused("a disposition is one of three", run(ops, "disposition_return_outlier", **what, disposition="fine"), "one of")
            await refused("a paraplanner does not disposition",
                          run(para, "disposition_return_outlier", **what, disposition="explained_market"), "operations")
            await refused("a month that is no outlier is refused",
                          run(ops, "disposition_return_outlier", **{**what, "month_end": ends[-3].isoformat()}, disposition="explained_market"),
                          "no outlier")
            shown = await card(ops, "disposition_return_outlier", **what, disposition="to_correct")
            check("the card says no price changes", shown["Changes"], "No price, holding or ledger line")
            out = await run(ops, "disposition_return_outlier", **what, disposition="to_correct")
            to_correct = by_key(out)["outliers"]
            check("a line to correct stays open", to_correct["open"], len(to_correct["outliers"]))
            for each in to_correct["outliers"]:
                await run(adviser, "disposition_return_outlier", household_id=hid, mandate_id=each["mandate_id"],
                          month_end=each["month_end"], disposition="explained_market", note="Every holding rose in the month")
            done = by_key(await rr.household_view(s, firm, home.id))["outliers"]
            check("once each is explained, none is open and the scan passes", (done["open"], done["state"]), (0, "passed"))
            check("the firm-wide band is read for every mandate", all(m["band"] for m in done["mandates"]), True)
            coverage = (await rr.overview(s, firm))["measures"][0]
            check("coverage counts households with securities", (coverage["whole"] > 0, coverage["part"] >= 1), (True, True))
            third = await rr.checks(s, firm, report2, start=ends[-2], end=ends[-1])
            check("a pack can ask for its own period", by_key(third)["outliers"]["mandates"][0]["months"], 1)

            print("\n=== Reconciliation is shown, never held ===", flush=True)
            recon = by_key(third)["reconciliation"]
            check("it holds nothing", (recon["holds"], "reconciliation" in third["held"]), (False, False))

            print("\n=== Who and which firm ===", flush=True)
            for key in REPORT_RELEASE_TOOLS:
                tool = TOOLS[key]
                check(f"{key}: no client, and a write confirms",
                      (R.CLIENT in tool.roles_required, tool.change_state == ToolChangeState.PAUSE_FOR_CONFIRMATION), (False, key in WRITES))
            await refused("a client reads no checks", ex(client).read_report_release({"report_id": rid}), "staff")
            await refused("another firm's report is not here", rr.report_view(s, stranger, report.id), "not a report")
            await refused("nor its household", rr.household_view(s, stranger, home.id), "not a household")
            check("every record left a ledger line",
                  {"report_price_accepted", "report_delivery_recorded", "report_restated", "return_band_recorded", "return_outlier_dispositioned"}
                  <= set((await s.execute(select(LedgerEntry.event_type).where(LedgerEntry.firm_id == firm.id))).scalars().all()), True)
            page = await engage.report_release_checks(report2.id, firm=firm, db=s)
            check("the page reads what the tool reads", (page["scope"], [c["key"] for c in page["checks"]]),
                  ("report", ["prices", "reconciliation", "benchmarks", "outliers"]))
            ui = ROOT / "frontend"
            check("the card is wired into the conversation and the report page",
                  all("ReportReleaseCard" in (ui / p).read_text(encoding="utf-8")
                      for p in ("app/workspace/components/artifacts/ArtifactRenderer.tsx", "components/views/ReportView.tsx")), True)
            check("reports.release_refusal reads the price check", await reports.release_refusal(s, firm, report2), None)
    finally:
        await db.dispose()

    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
