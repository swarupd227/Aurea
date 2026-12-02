"""A client report says what it rests on (B-499, defect E9).

    python -m tests.verify_report_basis

Against a throwaway SQLite database holding the India demonstration firm (invented prices), with the model refused.
Checks that:

  - a drafted report states the day of its figures, the prices under them with each synthetic one named, that
    projections are estimates, and the firm's disclosure words, or that none are recorded; it claims no values the
    client has not stated;
  - a synthetic holding shows on the Confirm card, the conversation's cards, the client's page, their home and the
    wealth summary PDF;
  - the disclosure words are compliance's to record, behind a Confirm card, and a draft written before them is redrafted;
    no legal text is written for the firm;
  - only the household's recorded adviser approves a report; operations, research, a paraplanner, an administrator,
    another adviser and compliance do not, and compliance may still stop one;
  - an Indian household without the adviser's paperwork cannot be published to, from any route;
  - a draft from before this, one for another household and one for a household with no adviser are not published;
  - what was published before is listed for a person, and nothing is rewritten.
"""
from __future__ import annotations

import asyncio
import re
import sys
import uuid
import zlib
from datetime import timedelta
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import canvas, engage, studio
from app.api.threads import _my_open_proposals
from app.atlas import runtime
from app.atlas.base import Subject
from app.aurea_core import advisers, client_view, firm_time, pre_advice, report_release, reports, rulebook
from app.aurea_core.graph import household_brain
from app.aurea_core.valuation import revalue_firm
from app.core import decision_rights
from app.core.db import Base, utcnow
from app.llm import service as llm_mod
from app.llm.embeddings import embedding_service
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.engagement import ClientReport
from app.models.enums import AgentKey, HumanAction, RecommendationStatus, ReportStatus, UserRole
from app.models.governance import LedgerEntry, Recommendation
from app.models.graph import Household, Person, RelationshipEdge
from app.models.identity import User
from app.models.portfolio import Instrument, Price
from seed import india_demo

embedding_service._tried = True     # no model is downloaded: research is matched on its words

PASS, FAIL = [], []
R = UserRole
REPORTING = AgentKey.RESEARCH_REPORTING
ROOT = Path(__file__).resolve().parents[2]
WORDS = ("Investments in securities market are subject to market risks. Registration granted by SEBI in no way guarantees "
         "performance or assures returns. To the best of our knowledge these records are as held on file — charges in ₹.")


class Refused:
    async def complete(self, **_kw):
        raise RuntimeError("the model refused the call")


llm_mod.get_provider = lambda _name: Refused()


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}", flush=True)


async def section(title: str, fn) -> None:
    """One part's checks. A section that raises (the feature is not there) is one failure, and the rest still run."""
    print(f"\n=== {title} ===", flush=True)
    try:
        await fn()
    except Exception as exc:  # noqa: BLE001 - reported as a failure with what raised
        FAIL.append(title)
        print(f"  FAIL  {title}: {type(exc).__name__}: {str(exc)[:300]}", flush=True)


async def refused(label: str, call, says: str | None = None) -> None:
    try:
        await call
    except (ExecutorError, pre_advice.PreAdviceError, decision_rights.DecisionForbidden, rulebook.RulebookError) as exc:
        check(label, "refused", "refused")
        if says:
            check(f"  and says: {says}", says.lower() in str(exc).lower() or str(exc), True)
    else:
        check(label, "allowed", "refused")


async def route_refuses(label: str, call, status: int, says: str | None = None) -> None:
    try:
        await call
    except HTTPException as exc:
        check(label, exc.status_code, status)
        if says:
            check(f"  and says: {says}", says.lower() in str(exc.detail).lower() or str(exc.detail), True)
    else:
        check(label, "allowed", status)


def pdf_text(raw: bytes) -> str:
    """The words drawn on the PDF's pages: its streams inflated, each drawn string joined by a space."""
    out = b""
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, re.S):
        try:
            out += zlib.decompress(m.group(1))
        except zlib.error:
            out += m.group(1)
    drawn = re.findall(rb"\(((?:\\.|[^\\()])*)\)\s*Tj", out)
    return " ".join(" ".join(re.sub(rb"\\(.)", rb"\1", d).decode("latin-1") for d in drawn).split())


def heading(report, name: str) -> str:
    return next((x["body"] for x in report.sections if x["heading"] == name), "")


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
            dsouza, banerjee, sharma = homes["The D'Souza Household"], homes["The Banerjee Household"], homes["The Sharma Family"]
            staff = {u.role: u for u in (await s.execute(select(User).where(User.firm_id == firm.id, User.role != R.CLIENT))).scalars().all()}
            compliance = staff[R.COMPLIANCE]
            adviser = await advisers.adviser_of(s, firm.id, dsouza.id)

            def user(name, role, **kw):
                u = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{uuid.uuid4().hex}@x.test", full_name=name,
                         hashed_password="x", role=role, is_active=True, **kw)
                s.add(u)
                return u
            other, para = user("Other Adviser", R.ADVISER), user("Pat Paraplanner", R.PARAPLANNER)
            research, ops, admin = user("Rae Search", R.RESEARCH_CIO), user("Olu Ops", R.OPERATIONS), user("Ad Min", R.ADMIN)
            member = (await s.execute(select(Person).where(Person.household_id == dsouza.id).order_by(Person.full_name))).scalars().first()
            client = user("A Client", R.CLIENT, person_id=member.id)
            await s.commit()

            # One of the first household's holdings has a real price; the rest keep the demonstration's invented ones.
            brain = await household_brain(s, dsouza.id, firm_id=firm.id)
            symbols = sorted({p["instrument"] for a in brain["accounts"] for p in a["positions"]})
            real = symbols[0]
            inst = (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id, Instrument.symbol == real))).scalar_one()
            await s.execute(delete(Price).where(Price.instrument_id == inst.id))
            s.add(Price(firm_id=firm.id, instrument_id=inst.id, as_of=today - timedelta(days=1), close=100, currency="INR",
                        source="yahoo", is_real=True))
            await s.flush()
            await revalue_firm(s, firm.id)
            await s.commit()
            synthetic = symbols[1:]

            def ex(who):
                return ToolExecutors(s, who.id, who.role, firm.id)

            async def draft(home):
                await runtime.run_agent(s, firm=firm, agent_key=REPORTING, subject=Subject("household", home.id, home.name))
                await s.commit()
                rec = (await s.execute(select(Recommendation).where(
                    Recommendation.agent_key == REPORTING.value, Recommendation.status == "proposed",
                    Recommendation.subject_id == home.id).execution_options(populate_existing=True))).scalars().one()
                report = await s.get(ClientReport, uuid.UUID(rec.payload["report_id"]), populate_existing=True)
                # Its invented prices hold it until the household's adviser accepts them (B-513, verify_report_release).
                theirs = await advisers.adviser_of(s, firm.id, home.id)
                if theirs and (await report_release.price_check(s, firm, report))["state"] == "held":
                    await report_release.accept_prices(s, firm, theirs.role, user_id=theirs.id, by=theirs.full_name,
                                                       report_id=report.id, reason="Demonstration prices, said in the report")
                    await s.commit()
                return rec, report

            async def decide(rec, who, action=HumanAction.APPROVE, **kw):
                out = await runtime.decide(s, firm=firm, recommendation=rec, action=action, actor_id=who.id,
                                           actor_label=f"{who.full_name} ({who.role})", **kw)
                await s.commit()
                return out

            async def card(who, rec, action="approve") -> dict:
                got = await ex(who).preview_change("decide_recommendation", {"recommendation_id": str(rec.id), "action": action})
                return {r["label"]: r["value"] for r in got["rows"]}

            async def untouched(label, rec, report):
                await s.refresh(rec)
                await s.refresh(report)
                check(label, (str(rec.status), str(report.status), report.published_at), ("proposed", "draft", None))

            check("one household's paperwork is on file and the Banerjees' is not",
                  [(lambda x: (x["applies"], x["met"]))(await pre_advice.status(s, firm, h.id)) for h in (dsouza, banerjee)], [(True, True), (True, False)])
            check("it holds a synthetic price and a real one", (bool(synthetic), real not in synthetic), (True, True))
            state = {}

            async def drafted():
                rec, report = await draft(dsouza)
                state.update(rec=rec, report=report)
                text = reports.client_text(report)
                basis = heading(report, "What these figures rest on")
                check("the report states the day its figures were taken", f"Figures taken on {today.isoformat()}" in basis, True)
                check("  and the dates of the prices under them", f"{(today - timedelta(days=1)).isoformat()}" in basis, True)
                named = basis.split("Synthetic price", 1)[-1].split("Stated valuation")[0]
                check("each synthetic holding is named in the report's words", [x for x in synthetic if x not in named], [])
                check("  the real-priced one is not called synthetic", f"({real})" in named or re.search(rf"\b{re.escape(real)}\b", named) is not None, False)
                check("  on its record too", (report.data.get("price_source"), report.data["price_basis"]["synthetic"]), ("synthetic", synthetic))
                check("projections are called estimates", ("estimates on assumptions" in basis,
                                                           "estimated likelihood" in heading(report, "Goals — are you on track?"),
                                                           heading(report, "Scenario & stress testing").startswith("Estimates")), (True, True, True))
                check("with no words recorded it says so, and writes none", heading(report, "Disclosures"),
                      f"{firm.name} has recorded no disclosure wording for its reports.")
                check("a household with no values on file is told of none",
                      [w for w in ("stated values", "stated exclusions", "recorded values", "values-aligned", "themes on file", "exclusions on file")
                       if w in (text + rec.summary).lower()], [])
                check("  and the record says why", report.data.get("values_omitted"), "not_on_file")
                check("the proposal says synthetic and no words", ("Synthetic price under its figures" in rec.summary,
                                                                  rec.payload.get("disclosure_recorded")), (True, False))
                check("nothing in it reads as a promise or needs an advertisement", await reports.promotion_refusal(s, firm, report), None)

            await section("What a draft states", drafted)

            async def cards():
                rec, report = state["rec"], state["report"]
                rows = await card(adviser, rec)
                check("the Confirm card names the synthetic holdings", rows.get("Synthetic price"), ", ".join(synthetic))
                check("  and the prices, estimates and words",
                      (str(today - timedelta(days=1)) in rows.get("Prices", ""), rows.get("Projections"), rows.get("Disclosure words")),
                      (True, "Estimates", "None recorded by the firm"))
                listed = next(v for v in (await ex(adviser).execute("read_reports", {}))["reports"] if v["id"] == str(report.id))
                check("the reports card carries the basis", (listed["price_basis"]["synthetic"], listed["disclosure_recorded"]), (synthetic, False))
                page = await engage.get_report(report.id, firm=firm, db=s)
                check("  and so does the staff page", page["price_basis"]["synthetic"], synthetic)

            await section("The cards", cards)

            async def who():
                rec, report = state["rec"], state["report"]
                check("only an adviser may approve or change a report",
                      [set(decision_rights.roles_for(REPORTING.value, d)) for d in ("approve", "modify", "revise")], [{R.ADVISER}] * 3)
                check("compliance may stop or withdraw one", [R.COMPLIANCE in decision_rights.roles_for(REPORTING.value, d) for d in ("dismiss", "rollback")], [True, True])
                check("compliance is not chased for it", decision_rights.queue_action(R.COMPLIANCE, REPORTING.value), None)
                for person in (ops, research, para, admin, compliance):
                    await refused(f"{decision_rights.UserRole(person.role).value}: no card", card(person, rec), "client's adviser")
                    await refused("  nor at execution", ex(person).execute("decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"}))
                    await refused("  nor in the domain", decide(rec, person), "client's adviser")
                    await route_refuses("  nor from the page", studio.decide_recommendation(rec.id, studio.DecisionIn(action=HumanAction.APPROVE), user=person, firm=firm, db=s), 403)
                await refused("another adviser: no card", card(other, rec), f"{adviser.full_name}'s client")
                await refused("  nor at execution", ex(other).execute("decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"}), adviser.full_name)
                await route_refuses("  nor from the page", studio.decide_recommendation(rec.id, studio.DecisionIn(action=HumanAction.APPROVE), user=other, firm=firm, db=s), 409, adviser.full_name)
                await untouched("nothing was decided or published", rec, report)
                asked = {u.full_name: rec.id in [r.id for r, _ in await _my_open_proposals(s, u)] for u in (adviser, other, compliance, research, ops)}
                check("Needs-you asks the household's adviser and nobody else", [n for n, v in asked.items() if v], [adviser.full_name])
                check("compliance is offered the card that stops it", (await card(compliance, rec, "dismiss")).get("Decision"), "Dismiss")
                await refused("operations is offered no card to dismiss it", card(ops, rec, "dismiss"))

            await section("Who may publish", who)

            async def words():
                rec, report = state["rec"], state["report"]
                inputs = {"key": "report_disclosure", "value": WORDS, "reason": "Words agreed by compliance"}
                await refused("an adviser does not set the disclosure words", ex(adviser).preview_change("set_agent_control", inputs), "compliance's to set")
                shown = {r["label"]: r["value"] for r in (await ex(compliance).preview_change("set_agent_control", inputs))["rows"]}
                check("compliance is shown the exact words on a Confirm card", (shown["Now"], shown["Becomes"]), ("Not set", WORDS))
                await ex(compliance).execute("set_agent_control", inputs)
                await s.commit()
                await s.refresh(firm)
                await refused("a draft written before them is not published", card(adviser, rec), "Redraft")
                await refused("  nor at execution", decide(rec, adviser), "disclosure words")
                await untouched("  and nothing was spent", rec, report)
                rec, report = await draft(dsouza)
                state.update(rec=rec, report=report)
                check("a redraft carries them as recorded", heading(report, "Disclosures"), WORDS)
                check("  and the card says so", (await card(adviser, rec)).get("Disclosure words"), "The firm's, as recorded")
                check("the firm's own words do not make a report promotional", await reports.promotion_refusal(s, firm, report), None)
                report.sections = [*report.sections, {"heading": "Outlook", "body": "We are the best in the city."}]
                check("  other promotional text still needs an approval", "No approval is cited" in (await reports.promotion_refusal(s, firm, report) or ""), True)
                report.sections = report.sections[:-1]
                await s.commit()

            await section("The firm's disclosure words", words)

            async def old_drafts():
                rec, report = state["rec"], state["report"]
                kept = dict(report.data)
                report.data = {k: v for k, v in kept.items() if k not in ("price_basis", "disclosure")}
                await s.commit()
                await refused("a draft from before reports said what they rest on: no card", card(adviser, rec), "Redraft")
                await refused("  nor published", decide(rec, adviser), "Redraft")
                report.data = kept
                await s.commit()
                sharma_rec, sharma_report = await draft(sharma)
                await refused("a change that points at another household's report is refused",
                              decide(rec, adviser, HumanAction.MODIFY, modified_payload={**rec.payload, "report_id": str(sharma_report.id)}),
                              "another household")
                await untouched("  neither is published", rec, sharma_report)
                check("  a household with themes on file reads them", "Themes on file: education." in heading(sharma_report, "Your recorded values"), True)
                check("  and no claim about exclusions it has not stated", "exclusion" in reports.client_text(sharma_report).lower(), False)

            await section("Drafts that may not go", old_drafts)

            async def paperwork():
                rec, report = await draft(banerjee)
                theirs = await advisers.adviser_of(s, firm.id, banerjee.id)
                why = "before the client's paperwork"
                await refused("a household without the paperwork: no card", card(theirs, rec), why)
                await refused("  nor at execution", ex(theirs).execute("decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"}), why)
                await refused("  nor in the domain", decide(rec, theirs), why)
                await route_refuses("  nor from the page", studio.decide_recommendation(rec.id, studio.DecisionIn(action=HumanAction.APPROVE), user=theirs, firm=firm, db=s), 409, why)
                await refused("  nor changed", decide(rec, theirs, HumanAction.MODIFY, modified_payload=dict(rec.payload)), why)
                await untouched("nothing reached the household", rec, report)
                stopped = await decide(rec, compliance, HumanAction.DISMISS)
                check("compliance may still dismiss it", str(stopped.status), "dismissed")

            await section("Advice not before paperwork", paperwork)

            async def publish():
                rec, report = state["rec"], state["report"]
                await ex(adviser).execute("decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"})
                await s.commit()
                await s.refresh(report)
                check("the household's adviser publishes it", str(report.status), "client_ready")
                seen = await canvas.canvas_report(report.id, user=client, firm=firm, db=s)
                check("the client's page carries the synthetic holdings", seen["data"]["price_basis"]["synthetic"], synthetic)
                check("  and the words", [x["body"] for x in seen["sections"] if x["heading"] == "Disclosures"], [WORDS])
                mine = await ex(client).execute("read_my_report", {"report_id": str(report.id)})
                check("the client's card carries them too", (mine["data"]["price_basis"]["synthetic"], mine["data"]["disclosure"]["recorded"]), (synthetic, True))
                home = await client_view.home(s, dsouza.id, firm=firm)
                check("their home says the total rests on synthetic prices", home["price_basis"]["synthetic"], synthetic)
                check("  and so does their list of reports", home["reports"][0]["synthetic_prices"], synthetic)
                state["published"] = (rec, report)

            await section("Publication, and what the client sees", publish)

            async def summary_pdf():
                text = pdf_text((await canvas.download_summary_pdf(household_id=None, user=client, firm=firm, db=s)).body)
                check("the wealth summary is dated, with its prices", (f"Valued on {today.strftime('%d %B %Y')}" in text,
                                                                      (today - timedelta(days=1)).isoformat() in text), (True, True))
                part = text.split("Synthetic price", 1)[-1][:1500]
                check("  names each synthetic holding", [x for x in synthetic if x not in part], [])
                check("  calls likelihoods estimates", "estimates" in text.lower(), True)
                check("  carries the firm's words, in the letters the PDF can draw",
                      all(w in text for w in ("subject to market risks", "in no way guarantees", "charges in INR")), True)
                check("  and no legal line the firm did not write", "Not financial advice" in text, False)
                firm.settings = {**firm.settings, "foundation": {k: v for k, v in (firm.settings.get("foundation") or {}).items() if k != "report_disclosure"}}
                await s.commit()
                text = pdf_text((await canvas.download_summary_pdf(household_id=None, user=client, firm=firm, db=s)).body)
                check("with none recorded it says so", "has recorded no disclosure wording" in text, True)

            await section("The wealth summary PDF", summary_pdf)

            async def whose():
                rec, report = await draft(dsouza)
                await advisers.assign(s, firm.id, actor=admin, household_ids=[dsouza.id], adviser="Other Adviser", reason="Handed over")
                await s.commit()
                await refused("after a change of adviser the former one does not publish", decide(rec, adviser), "Other Adviser's client")
                check("  the new one is offered the card", (await card(other, rec)).get("Client"), dsouza.name)
                await advisers.assign(s, firm.id, actor=admin, household_ids=[dsouza.id], adviser="none", reason="Unassigned")
                await s.commit()
                await refused("a household with no adviser: no card", card(other, rec), "unassigned")
                await refused("  nor published", decide(rec, other), "assign_adviser")
                await untouched("  the draft stays a draft", rec, report)

            await section("Whose client", whose)

            async def before():
                from seed import report_basis_backfill

                run_of = (await s.execute(select(Recommendation).where(Recommendation.agent_key == REPORTING.value))).scalars().first()
                old = ClientReport(id=uuid.uuid4(), firm_id=firm.id, household_id=banerjee.id, title="Old review", period="As at 2026-11-01",
                                   status=ReportStatus.CLIENT_READY, published_at=utcnow(), data={"allocation": {"cash": 1}},
                                   sections=[{"heading": "Values alignment", "body": "Your portfolio is framed against your stated values. No holdings conflict with your stated exclusions."}])
                s.add(old)
                await s.flush()
                s.add(Recommendation(id=uuid.uuid4(), firm_id=firm.id, run_id=run_of.run_id, agent_key=REPORTING.value, tier="tier_1",
                                     status=RecommendationStatus.EXECUTED, title="Old", summary="s", rationale="r", confidence=0.8, priority=3,
                                     subject_type="household", subject_id=banerjee.id, subject_label=banerjee.name, decided_by=ops.id,
                                     decided_at=utcnow(), payload={"report_id": str(old.id)}, evidence={}, citations=[]))
                await s.commit()

                async def snapshot():
                    return ((await s.execute(select(func.count()).select_from(LedgerEntry))).scalar_one(),
                            sorted((str(r.id), str(r.status), str(r.data), reports.client_text(r)) for r in (await s.execute(select(ClientReport))).scalars().all()),
                            sorted((str(r.id), str(r.status)) for r in (await s.execute(select(Recommendation))).scalars().all()))
                held = await snapshot()
                found = await report_basis_backfill.found(s, firm)
                row = next(x for x in found["published"] if x["report_id"] == str(old.id))
                check("an old published report is listed with each thing it lacked", sorted(row["why"]),
                      sorted(["no price basis", "no disclosure words", "claims stated values; none are on file",
                              "published by someone who is not the household's adviser", "the household's paperwork is not on file"]))
                check("  a report published now is not", [x for x in found["published"] if x["title"].startswith("Portfolio review — The D")], [])
                check("the printout names it", any("Old review" in line for line in report_basis_backfill.lines(found)), True)
                check("listing writes nothing", await snapshot(), held)
                rec, report = state["published"]
                await studio.rollback_recommendation(rec.id, None, user=compliance, firm=firm, db=s)
                await s.commit()
                await s.refresh(report)
                check("compliance may withdraw a published one", (str(report.status), report.published_at), ("draft", None))

            await section("What went out before, listed and never rewritten", before)

            async def screens():
                front = ROOT / "frontend"
                for path in ("components/views/ReportView.tsx", "app/(app)/canvas/report/[id]/page.tsx",
                             "app/workspace/components/artifacts/MyReportCard.tsx", "app/workspace/components/artifacts/PageReadCards.tsx",
                             "components/RecommendationCard.tsx", "components/views/CanvasView.tsx"):
                    check(f"{path} shows the price basis", "ReportBasis" in (front / path).read_text(encoding="utf-8"), True)

            await section("The screens", screens)
    finally:
        await db.dispose()
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
