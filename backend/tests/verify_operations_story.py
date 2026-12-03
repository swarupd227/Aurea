"""The operations story on the demonstration firm (B-483, India L200-4 section 10).

    python -m tests.verify_operations_story

Against throwaway SQLite files, with the model, the research store, the price feed and the backfill's tax run stood in for, it builds
the demonstration firm, runs the whole backfill and walks the story. This checks that:

  - the backfill adds it: v2026.5 approved by a second person, a campaign whose runs stop at proposals, three approvals that place
    nothing, a request sent and unanswered, two simulated answers, documented breaks, a review, a certificate and a wrong-plan error;
  - it writes no holding, cash, lot, trade or order, records no consent as given, and every record says it is a demonstration record;
  - a second run adds nothing, on the same day and after the campaign has run its course;
  - the walk goes on as the product works it: the chase, one expiry, a late answer refused, the close report, the scoreboard;
  - a person's records are never written over, and each part left out says why;
  - the older corporate-action backfill writes nothing to an Indian firm.
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import shutil
import sys
import tempfile
import uuid
from datetime import timedelta
from pathlib import Path

from sqlalchemy import String, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents import drift_rebalancing as drift
from app.atlas import runtime
from app.atlas.base import Subject
from app.aurea_core import (campaign_report, consent, consent_requests, firm_time, model_campaign as mc, model_governance as mg,
                            operations_scoreboard, recon_queue, reconciliation, statement_files)
from app.conduit import service
from app.core.db import Base
from app.llm.embeddings import embedding_service
from app.llm.executors import ToolExecutors
from app.models.client_experience import Message
from app.models.consent import ConsentRequestEvent, TradeConsent
from app.models.corporate_actions import CorporateAction
from app.models.engagement import Task
from app.models.enums import AgentKey, MarketType, UserRole as R  # noqa: F401
from app.models.error_register import ErrorRecord, ErrorStep
from app.models.governance import LedgerEntry, Recommendation
from app.models.graph import Account, Household, Mandate
from app.models.identity import User
from app.models.model_campaign import ModelCampaign, ModelCampaignMember
from app.models.model_governance import ModelVersion, ModelVersionEvent
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, TaxLot, Transaction
from app.models.recon_queue import ReconCertificate, ReconReview
from app.models.reconciliation import CustodyStatement, ReconBreak
from app.models.statement_files import StatementFile
from app.models.tenant import Firm
from app.models.trading import Order
from seed import corporate_actions_backfill, india_demo, india_demo_backfill as backfill, india_operations as story, india_reporting

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
REAL_ADD = story.add
REAL_TODAY = firm_time.today


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


@contextlib.contextmanager
def days_on(n: int):
    """The firm's day, n days from now: what the worker and a person would see then."""
    def later(firm, now=None):
        return REAL_TODAY(firm, now) + timedelta(days=n) if now is None else REAL_TODAY(firm, now)

    firm_time.today = later
    try:
        yield
    finally:
        firm_time.today = REAL_TODAY


@contextlib.asynccontextmanager
async def opened(path: Path):
    db = create_async_engine(f"sqlite+aiosqlite:///{path.as_posix()}")
    try:
        yield async_sessionmaker(db, expire_on_commit=False)
    finally:
        await db.dispose()


async def firm_of(s) -> Firm:
    return (await s.execute(select(Firm).where(Firm.slug == india_demo.SLUG))).scalar_one()


async def rows(s, model, *where) -> list:
    return list((await s.execute(select(model).where(*where))).scalars().all())


async def count(s, model, *where) -> int:
    return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


async def everything(s) -> dict:
    """Every row of every table, so that "writes nothing" means nothing."""
    await s.flush()
    return {t.name: sorted(repr(tuple(r)) for r in (await s.execute(select(t))).all()) for t in Base.metadata.sorted_tables}


async def the_book(s) -> dict:
    """What the story may not touch: cash, holdings, lots, trades and orders."""
    out = {}
    for model in (Account, Holding, TaxLot, Transaction, Order):
        t = model.__table__
        out[t.name] = sorted(repr(tuple(r)) for r in (await s.execute(select(t))).all())
    return out


def changed(before: dict, after: dict) -> list[str]:
    return sorted(k for k in before if before[k] != after[k])


async def run_backfill(maker) -> str:
    """The whole backfill, with the price feed and the firm-wide tax run stood in for."""
    async def prices(session, firm_id):
        firm = await session.get(Firm, firm_id)
        have = await rows(session, Price, Price.firm_id == firm_id)
        for p in have:
            p.is_real, p.source = True, "test"
        priced = {p.instrument_id for p in have}
        for i in await rows(session, Instrument, Instrument.firm_id == firm_id):
            if i.id not in priced:
                session.add(Price(firm_id=firm_id, instrument_id=i.id, as_of=firm_time.today(firm), close=80, currency="INR",
                                  source="test", is_real=True))
        return {"resolved": len(have), "failed": []}

    async def no_agent(*args, **kwargs):
        return None

    async def nothing(session, firm, skipped):
        return {}

    # The quarter close's records come after the story and certify other sources; `verify_india_reporting` covers them.
    real = backfill.SessionLocal, backfill.run_agent, service.sync_market_data, india_reporting.add
    backfill.SessionLocal, backfill.run_agent, service.sync_market_data, india_reporting.add = maker, no_agent, prices, nothing
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            await backfill.main()
    finally:
        backfill.SessionLocal, backfill.run_agent, service.sync_market_data, india_reporting.add = real
    return out.getvalue()


def story_lines(said: str) -> list[str]:
    return [line for line in said.splitlines() if "Operations story" in line]


async def build_base(path: Path) -> None:
    """The demonstration firm with everything the other items add, and not yet the story."""
    async with opened(path) as maker:
        async with maker.kw["bind"].begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with maker() as s:
            await india_demo.build(s, quotes=None)
            await s.commit()

        async def not_yet(*args, **kwargs):
            return 0

        story.add = not_yet
        try:
            await run_backfill(maker)
        finally:
            story.add = REAL_ADD


# -- The story ------------------------------------------------------------------------------------------------------------

async def walk(path: Path) -> None:
    seen: dict = {}

    async def watched(s, firm, skipped):
        before, all_before = await the_book(s), await everything(s)
        n = await REAL_ADD(s, firm, skipped)
        seen.update(n=n, skipped=list(skipped), book=changed(before, await the_book(s)), tables=changed(all_before, await everything(s)))
        return n

    async with opened(path) as maker:
        story.add = watched
        try:
            print("\n=== The backfill adds the story ===")
            said = await run_backfill(maker)
            check("the backfill runs it and says what it added", story_lines(said),
                  ["Operations story: 15 demonstration record(s) added."])
            check("no part is left out", seen["skipped"], [])
            check("no cash, holding, lot, trade or order is written", seen["book"], [])
            check("nor a price, a payout-bearing request or a corporate action",
                  [t for t in seen["tables"] if t in ("price", "cash_request", "corporate_action", "corporate_action_entitlement",
                                                      "instrument", "custody_statement", "statement_file")], [])

            async with maker() as s:
                await first_day(s)

            print("\n=== A second run ===")
            said = await run_backfill(maker)
            check("the same day, it adds nothing", story_lines(said), ["Operations story: 0 demonstration record(s) added."])
            check("and writes nothing at all", (seen["n"], seen["tables"]), (0, []))
        finally:
            story.add = REAL_ADD

        async with maker() as s:
            await later(s)
        async with maker() as s:
            await long_columns(s)


async def first_day(s) -> None:
    firm = await firm_of(s)
    today = firm_time.today(firm)
    users = {}
    for u in sorted(await rows(s, User, User.firm_id == firm.id), key=lambda u: u.email):
        users.setdefault(u.role, u)

    def ex(role) -> ToolExecutors:
        return ToolExecutors(s, users[role].id, role, firm.id)

    print("\n=== v2026.5 ===")
    models = {m.name: m for m in await rows(s, ModelPortfolio, ModelPortfolio.firm_id == firm.id)}
    stands = await mg.in_force(s, firm_id=firm.id, model_id=models[story.MODEL].id)
    check("Core Balanced v2026.5 is in force, as a demonstration", (stands.label, stands.demonstration), ("v2026.5", True))
    check("approved by a second person, from named minutes", (stands.proposed_by != stands.approved_by, stands.minutes_document),
          (True, story.MINUTES))
    check("five points moved from the equity line to the gilt line",
          sorted((l.symbol, l.target_weight) for l in stands.lines),
          [("EMBASSY.NS", 0.1), ("GILT5YBEES.NS", 0.35), ("GOLDBEES.NS", 0.1), ("NIFTYBEES.NS", 0.45)])
    check("the other models stay as they were",
          sorted([(await mg.in_force(s, firm_id=firm.id, model_id=m.id)).label for n, m in models.items() if n != story.MODEL]),
          ["v2026.4", "v2026.4"])

    print("\n=== The campaign ===")
    campaigns = await rows(s, ModelCampaign, ModelCampaign.firm_id == firm.id)
    c = campaigns[0]
    check("one campaign, a demonstration, with its terms",
          (len(campaigns), c.demonstration, c.version_label, c.window_end, c.chase_days, c.consent_expires_on, c.min_trade),
          (1, True, "v2026.5", today + timedelta(days=14), [1], None, None))
    members = await mc.members(s, firm, c)
    followers = await mg.followers(s, firm_id=firm.id, model_id=c.model_id)
    check("every follower appears once", sorted(m["mandate_id"] for m in members), sorted(str(m.id) for m in followers))
    state = {story._holder(m["mandate"]): m for m in members}
    check("one request awaits its answer, two are declined",
          (state["Sameer Mehta"]["state"], state["Rajesh Sharma HUF"]["state"], state["Meera Sharma"]["state"]),
          ("consent_awaited", "declined", "declined"))
    check("the answers are simulated, one asking for changes",
          [(state[h]["simulated"], state[h]["wants_changes"]) for h in ("Rajesh Sharma HUF", "Meera Sharma")],
          [(True, False), (True, True)])
    check("proposals are left for a person to decide, one of them needing consent",
          sorted((story._holder(m["mandate"]), m["needs_consent"]) for m in members if m["state"] == "proposed"),
          [("Anjali Mehta", True), ("Rajesh Sharma", True), ("Rohan Pinto", False)])
    check("those that could not be proposed say why",
          (all(m["note"] for m in members if m["state"] == "skipped"), sum(1 for m in members if m["state"] == "skipped")), (True, 3))
    ids = [uuid.UUID(m["recommendation_id"]) for m in members if m["recommendation_id"]]
    check("no order stands on any campaign proposal", await count(s, Order, Order.recommendation_id.in_(ids)), 0)
    consents = await rows(s, TradeConsent, TradeConsent.recommendation_id.in_(ids))
    check("no consent is recorded as given", sorted(x.status for x in consents), ["awaiting", "declined", "declined"])
    check("who asked for each says it is the demonstration's",
          {x.requested_by for x in consents} | {x.recorded_by for x in consents if x.recorded_by}, {story.BY})
    awaiting = next(x for x in consents if x.status == "awaiting")
    check("the sent request has its last day and chase", (awaiting.expires_on, awaiting.chase_days), (today + timedelta(days=1), [1]))
    sent = await rows(s, ConsentRequestEvent, ConsentRequestEvent.firm_id == firm.id)
    check("sent once, in the secure thread", [(e.kind, e.channel, e.by_name) for e in sent], [("sent", "portal", story.BY)])
    message = await s.get(Message, sent[0].message_id)
    home = await s.get(Household, message.household_id)
    check("in the adviser's name, to a household with no client sign-in",
          (message.author_name, home.name, await count(s, User, User.firm_id == firm.id, User.role == R.CLIENT,
                                                       User.full_name.like("%Mehta%"))),
          (users[R.ADVISER].full_name, "The Sameer Mehta Household", 0))
    check("the words are those trades', and say they are a demonstration",
          (all(o["symbol"] in message.body for o in awaiting.orders), "Demonstration record" in message.body), (True, True))

    print("\n=== The breaks and the certificate ===")
    queue = await recon_queue.queue(s, firm)
    ops = users[R.OPERATIONS]
    check("the two timing breaks each have an owner and a documented status",
          sorted((b["cause"], b["documented"], b["owner"], b["basis"]) for b in queue["queue"]),
          [("nav_date_difference", True, ops.full_name, "note"), ("not_yet_in_feed", True, ops.full_name, "note")])
    reviews = await rows(s, ReconReview, ReconReview.firm_id == firm.id)
    certificates = await rows(s, ReconCertificate, ReconCertificate.firm_id == firm.id)
    check("one review and one certificate, the demonstration's",
          ([r.recorded_by for r in reviews], [x.issued_by for x in certificates]), ([story.BY], [story.BY]))
    cert = certificates[0]
    check("partial, naming what could not be compared, and saying it is a demonstration",
          (cert.coverage, bool(cert.content["gaps"]), "Demonstration record" in cert.note), ("partial", True, True))
    check("its match is what the comparison found", (cert.matched, cert.compared), (1, 3))
    notes = [h["note"] for b in await rows(s, ReconBreak, ReconBreak.firm_id == firm.id) for h in b.history or [] if h.get("note")]
    check("every note says it is a demonstration record", (len(notes), [n for n in notes if "Demonstration record" not in n]), (2, []))
    check("no break is cleared or accepted by it",
          sorted(str(b.status) for b in await rows(s, ReconBreak, ReconBreak.firm_id == firm.id)), ["open", "open"])

    print("\n=== The wrong-plan error ===")
    errors = await rows(s, ErrorRecord, ErrorRecord.firm_id == firm.id)
    got = (await ex(R.COMPLIANCE).execute("read_errors", {}))
    one = got["errors"][0]
    check("one error, awaiting compliance's review", (len(errors), one["error_class"], one["status"], one["recorded_by"]),
          (1, "wrong_plan", "awaiting_review", story.BY))
    check("no order linked, no household named, no cost", (one["orders"], one["household"], one["cost"]["state"]),
          ([], None, "not_assessed"))
    words = [errors[0].summary, *[x.note for x in await rows(s, ErrorStep, ErrorStep.firm_id == firm.id)]]
    check("every word of it says it is a demonstration record", [w for w in words if "Demonstration record" not in w], [])

    print("\n=== The deadline, the payout and what the conversation reads ===")
    events = await rows(s, CorporateAction, CorporateAction.firm_id == firm.id)
    ahead = [e for e in events if e.election_deadline is not None and e.election_deadline.date() > today]
    check("the rights issue's closing day is ahead, and no event is added",
          (len(events), [e.action_type for e in ahead]), (2, ["rights_issue"]))
    versions = await rows(s, ModelVersion, ModelVersion.firm_id == firm.id, ModelVersion.label == "v2026.5")
    minutes = [x.document for x in await rows(s, ModelVersionEvent, ModelVersionEvent.version_id == versions[0].id)]
    check("the pack, the minutes and the campaign's reason say they are the demonstration's",
          ["demonstration" in w.lower() for w in (versions[0].pack, versions[0].pack_document, *minutes, c.reason)], [True] * 5)
    for role, tool, inputs in ((R.PORTFOLIO_TEAM, "read_model_campaign", {"model": story.MODEL}),
                               (R.ADVISER, "read_consent_requests", {}), (R.OPERATIONS, "read_break_queue", {}),
                               (R.OPERATIONS, "read_recon_certificate", {}), (R.OPERATIONS, "read_corporate_actions", {}),
                               (R.ADMIN, "read_operations_scoreboard", {})):
        answer = await ex(role).execute(tool, inputs)
        check(f"{tool} answers the {role.value}", bool(answer.get("message")), True)
    today_board = await operations_scoreboard.view(s, firm, role=R.ADMIN, user_id=None)
    match = next(f for m in today_board["metrics"] if m["key"] == "recon" for f in m["figures"] if f["key"] == "match")
    check("the scoreboard reads the statement's match rate while it is current",
          (match["numerator"]["value"], match["denominator"]["value"]), (1, 3))
    before = await everything(s)
    preview = await campaign_report.impact(s, firm, role=R.PORTFOLIO_TEAM, user_id=users[R.PORTFOLIO_TEAM].id, model=story.MODEL)
    check("the preview reads who has what, and writes nothing", (preview["counts"]["in_scope"], await everything(s) == before),
          (len(followers), True))
    await s.rollback()


async def later(s) -> None:
    """What happens after the backfill is the product's own: the worker's sweep and a person's close."""
    firm = await firm_of(s)
    users = {}
    for u in sorted(await rows(s, User, User.firm_id == firm.id), key=lambda u: u.email):
        users.setdefault(u.role, u)
    campaign = (await rows(s, ModelCampaign, ModelCampaign.firm_id == firm.id))[0]
    row = (await rows(s, TradeConsent, TradeConsent.firm_id == firm.id, TradeConsent.status == "awaiting",
                      TradeConsent.expires_on.is_not(None)))[0]
    rec = await s.get(Recommendation, row.recommendation_id)
    book = await the_book(s)

    print("\n=== The chase, then one expiry ===")
    with days_on(1):
        check("the day after it was sent, the worker chases it", await consent_requests.sweep(s, firm), {"expired": 0, "chased": 1})
    with days_on(2):
        check("the day after its last day, it expires", await consent_requests.sweep(s, firm), {"expired": 1, "chased": 0})
        check("and not twice", await consent_requests.sweep(s, firm), {"expired": 0, "chased": 0})
        view = await consent_requests.overview(s, firm, role=R.ADVISER, user_id=users[R.ADVISER].id)
        check("one expired, two declined, none consented",
              (view["counts"]["expired"], view["counts"]["declined"], view["counts"]["given"]), (1, 2, 0))
        try:
            await runtime.client_response(s, firm=firm, recommendation=rec, given=True, channel="simulated", evidence_ref=None,
                                          note=None, actor_label="a person")
            refused = ""
        except consent.ConsentError as exc:
            refused = str(exc)
        check("a late answer is refused", "expired" in refused, True)
        skipped: list[str] = []
        before = await everything(s)
        check("run again after the expiry, the story adds nothing",
              (await story.add(s, firm, skipped), skipped, changed(before, await everything(s))), (0, [], []))

    print("\n=== The close and the scoreboard ===")
    with days_on(15):
        check("the window over, each unfinished client is a task", (await mc.chase(s, firm))["raised"] > 0, True)
        done = await campaign_report.close(s, firm, users[R.PORTFOLIO_TEAM], campaign=str(campaign.id))
        report = done["close"].report
        check("a person closes it: nothing executed, the residue named",
              (report["completion"]["executed"], report["completion"]["of"] > 0,
               all(r["reason"] for r in report["rows"] if r["residue"]), done["close"].demonstration), (0, True, True, True))
        board = await operations_scoreboard.view(s, firm, role=R.ADMIN, user_id=None)
        got = {m["key"]: {f["key"]: f for f in m["figures"]} for m in board["metrics"]}
        for metric, figure in (("campaign_completion", "consented"), ("recon", "aged"), ("errors", "rate"),
                               ("corporate_actions", "verified"), ("mandate_sip", "recovered"), ("order_stp", "all")):
            check(f"the scoreboard assesses {metric}.{figure}", got[metric][figure]["assessed"], True)
        check("by then the statement is too old for a match rate", got["recon"]["match"]["assessed"], False)
        check("payouts stay not assessed", got["payouts"]["within_window"]["assessed"], False)
        simulated = next(m for m in board["metrics"] if m["key"] == "campaign_completion")["chips"]
        check("and says which answers were simulated", [x for x in simulated if "simulated" in x],
              ["2 simulated answer(s): demonstration only"])
        before = await everything(s)
        skipped = []
        check("run again after the close, the story adds nothing",
              (await story.add(s, firm, skipped), skipped, changed(before, await everything(s))), (0, [], []))
    check("through the chase, the expiry and the close, the book is unchanged", changed(book, await the_book(s)), [])
    await s.commit()


async def long_columns(s) -> None:
    long = []
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            size = getattr(column.type, "length", None)
            if isinstance(column.type, String) and size:
                worst = (await s.execute(select(func.max(func.length(column))))).scalar_one()
                if worst and worst > size:
                    long.append((table.name, column.name, worst, size))
    check("every string fits its column, as Postgres would hold it", long, [])


# -- A person's records ----------------------------------------------------------------------------------------------------

async def on_copy(base: Path, work: Path, name: str, part) -> None:
    path = work / f"{name}.db"
    shutil.copyfile(base, path)
    async with opened(path) as maker:
        async with maker() as s:
            firm = await firm_of(s)
            users = {}
            for u in sorted(await rows(s, User, User.firm_id == firm.id), key=lambda u: u.email):
                users.setdefault(u.role, u)
            await part(s, firm, users)


async def run(s, firm) -> tuple[int, str]:
    skipped: list[str] = []
    n = await REAL_ADD(s, firm, skipped)
    return n, " | ".join(skipped)


async def own_campaign(s, firm, users) -> None:
    print("\n=== A person's campaign is not superseded ===")
    today = firm_time.today(firm)
    await mc.open_campaign(s, firm, users[R.PORTFOLIO_TEAM], model=story.MODEL, window_ends=today + timedelta(days=5),
                           reason="A person opened this campaign.")
    book = await the_book(s)
    n, why = await run(s, firm)
    check("the story's campaign is left out and says why", ("not closed" in why, await count(s, ModelCampaign)), (True, 1))
    check("no version is added over theirs", await count(s, ModelVersion, ModelVersion.label == "v2026.5"), 0)
    check("the certificate and the error are still added", (n, await count(s, ReconCertificate), await count(s, ErrorRecord)),
          (7, 1, 1))
    check("the book is unchanged", changed(book, await the_book(s)), [])
    check("a second run adds nothing", (await run(s, firm))[0], 0)


async def own_consent(s, firm, users) -> None:
    print("\n=== A consent a person is waiting for ===")
    mandate = (await rows(s, Mandate, Mandate.firm_id == firm.id, Mandate.name == "Meera Sharma - Balanced"))[0]
    runs = await runtime.run_agent(s, firm=firm, agent_key=AgentKey.DRIFT_REBALANCING, trigger="manual",
                                   subject=Subject("mandate", mandate.id, mandate.name), require_human=True)
    rec = (await rows(s, Recommendation, Recommendation.run_id == runs.id))
    if not rec:
        rec = await rows(s, Recommendation, Recommendation.subject_id == mandate.id, Recommendation.status == "proposed")
    from app.models.enums import HumanAction

    await runtime.decide(s, firm=firm, recommendation=rec[0], action=HumanAction.APPROVE, actor_id=users[R.ADVISER].id,
                         actor_label="A person")
    n, why = await run(s, firm)
    check("no new version stops it: the campaign is left out",
          ("waiting for the client's consent" in why, await count(s, ModelCampaign),
           await count(s, ModelVersion, ModelVersion.label == "v2026.5")), (True, 0, 0))


async def own_version(s, firm, users) -> None:
    print("\n=== A person's own version ===")
    await mg.propose(s, firm, users[R.RESEARCH_CIO], model=story.MODEL, pack="A person's own case for a new version.",
                     pack_document="A person's pack", label="v-own", drift_band=0.04)
    n, why = await run(s, firm)
    check("a version waiting for a decision is left to its people",
          ("waiting for a decision" in why, await count(s, ModelCampaign)), (True, 0))
    await mg.decide(s, firm, users[R.PORTFOLIO_TEAM], model=story.MODEL, decision="approve", minutes_document="A person's minutes")
    n, why = await run(s, firm)
    check("nor is anything added over a version they approved",
          ("not the demonstration's v2026.4" in why, await count(s, ModelCampaign),
           await count(s, ModelVersion, ModelVersion.label == "v2026.5")), (True, 0, 0))


async def own_notes(s, firm, users) -> None:
    print("\n=== A person's note and review ===")
    breaks = await rows(s, ReconBreak, ReconBreak.firm_id == firm.id)
    mine = sorted(breaks, key=lambda b: b.symbol)[0]
    await recon_queue.record_follow_up(s, firm, R.OPERATIONS, by="A person", break_ids=[mine.id], note="A person's own note.")
    await recon_queue.record_review(s, firm, R.OPERATIONS, by="A person", note="A person reviewed the queue.")
    kept = list(mine.history)
    n, why = await run(s, firm)
    await s.refresh(mine)
    check("their note stands as it was, with no owner put on it", (mine.history == kept, mine.owner_id), (True, None))
    check("their review is the only one", [r.recorded_by for r in await rows(s, ReconReview)], ["A person"])


async def own_certificate(s, firm, users) -> None:
    print("\n=== A person's own certificate ===")
    file = (await rows(s, StatementFile, StatementFile.firm_id == firm.id))[0]
    breaks = await rows(s, ReconBreak, ReconBreak.firm_id == firm.id)
    await recon_queue.record_follow_up(s, firm, R.OPERATIONS, by="A person", break_ids=[b.id for b in breaks],
                                       note="A person's own note.")
    key = (await recon_queue.queue(s, firm))["sources"][0]["key"]
    await recon_queue.issue_certificate(s, firm, R.OPERATIONS, by="A person", source=key, period_start=file.as_of.replace(day=1),
                                        period_end=file.as_of, note="A person's certificate.")
    n, why = await run(s, firm)
    check("none is issued beside theirs, and it says why",
          ("already on record" in why, [c.issued_by for c in await rows(s, ReconCertificate)], await count(s, ReconReview)),
          (True, ["A person"], 0))


async def own_statement(s, firm, users) -> None:
    print("\n=== A person's own statement from the source ===")
    file = (await rows(s, StatementFile, StatementFile.firm_id == firm.id))[0]
    first = next(ln for ln in file.lines if ln["reference"].startswith("DEMO-RCN-HDFC"))
    await statement_files.import_file(
        s, firm, R.OPERATIONS, by="A person", source_kind=file.source_kind, source=file.source, as_of=firm_time.today(firm),
        source_document="A person's statement, test file",
        lines=f"account,isin,units\n{first['label']},{first['isin']},{first['units']}")
    before = await rows(s, ReconBreak, ReconBreak.firm_id == firm.id)
    histories = [list(b.history or []) for b in before]
    n, why = await run(s, firm)
    check("its breaks and certificate are left to them",
          ("left to them" in why, await count(s, ReconCertificate), [list(b.history or []) for b in before] == histories),
          (True, 0, True))


async def missing_parts(s, firm, users) -> None:
    print("\n=== What is not on file is not invented ===")
    for b in await rows(s, ReconBreak):
        await s.delete(b)
    for st in await rows(s, CustodyStatement, CustodyStatement.file_id.is_not(None)):
        await s.delete(st)
    for f in await rows(s, StatementFile):
        await s.delete(f)
    nifty = (await rows(s, Instrument, Instrument.firm_id == firm.id, Instrument.symbol == "NIFTYBEES.NS"))[0]
    for p in await rows(s, Price, Price.instrument_id == nifty.id):
        p.is_real, p.source = False, "synthetic"
    await s.flush()
    n, why = await run(s, firm)
    check("no real price: no campaign; no statement file: no certificate",
          ("no real price" in why, "not on file" in why, n, await count(s, ModelCampaign), await count(s, ReconCertificate)),
          (True, True, 3, 0, 0))
    settings = dict(firm.settings)
    firm.settings = {k: v for k, v in settings.items() if k != "demonstration"}
    check("a firm that is not a demonstration gets nothing", await run(s, firm), (0, ""))
    firm.settings, firm.jurisdiction = settings, "US"
    check("nor one outside India", await run(s, firm), (0, ""))


async def never_places(s, firm, users) -> None:
    print("\n=== An approval that would place an order is never made ===")
    real = story.SENT_AND_UNANSWERED, story.ANSWERS
    # A discretionary mandate's approval places its orders: named for every answer, it is still never approved.
    story.SENT_AND_UNANSWERED = ("Rohan Pinto",)
    story.ANSWERS = ((("Rohan Pinto",), False, "Demonstration record: declined."),)
    book = await the_book(s)
    try:
        n, why = await run(s, firm)
    finally:
        story.SENT_AND_UNANSWERED, story.ANSWERS = real
    check("it is left proposed, and both answers say they are left out",
          (why.count("no open proposal needing consent"), await count(s, TradeConsent, TradeConsent.requested_by == story.BY)), (2, 0))
    check("the book is unchanged", changed(book, await the_book(s)), [])


# -- The older backfill and the wiring ------------------------------------------------------------------------------------

async def older_backfill(path: Path) -> None:
    print("\n=== The older corporate-action backfill ===")
    async with opened(path) as maker:
        async with maker.kw["bind"].begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with maker() as s:
            for slug, country in (("in-firm", "IN"), ("india-too", "India"), ("us-firm", "US")):
                firm = Firm(name=slug, slug=slug, jurisdiction=country, base_currency="USD", settings={})
                s.add(firm)
                await s.flush()
                s.add(Instrument(firm_id=firm.id, symbol="AAA", name="AAA", asset_class="equity", market_type=MarketType.PUBLIC,
                                 currency="USD"))
            await s.commit()
        real = corporate_actions_backfill.SessionLocal
        corporate_actions_backfill.SessionLocal = maker
        try:
            for _ in range(2):
                with contextlib.redirect_stdout(io.StringIO()):
                    await corporate_actions_backfill.backfill()
            async with maker() as s:
                async def made() -> dict:
                    return dict((await s.execute(select(Firm.slug, func.count(CorporateAction.id)).join(
                        CorporateAction, CorporateAction.firm_id == Firm.id).group_by(Firm.slug))).all())

                check("an Indian firm gets no invented event, another gets one, once", await made(), {"us-firm": 1})
                us = (await s.execute(select(Firm).where(Firm.slug == "us-firm"))).scalar_one()
                inst = (await rows(s, Instrument, Instrument.firm_id == us.id))[0]
                s.add(CorporateAction(firm_id=us.id, instrument_id=inst.id, action_type="split", details={}))
                await s.commit()
            with contextlib.redirect_stdout(io.StringIO()):
                await corporate_actions_backfill.backfill()
            async with maker() as s:
                check("and a firm with two events is skipped without failing", await count(s, CorporateAction), 2)
        finally:
            corporate_actions_backfill.SessionLocal = real


def wiring() -> None:
    print("\n=== Wiring ===")
    text = (ROOT / "backend/seed/india_demo_backfill.py").read_text(encoding="utf-8")
    check("the backfill runs the story after the statement file",
          0 < text.find("india_statement_files.add(s, firm, statement_skipped)") < text.find("india_operations.add(s, firm, story_skipped)"),
          True)
    source = Path(story.__file__).read_text(encoding="utf-8")
    check("the story constructs no holding, lot, trade or order", [w for w in ("Holding(", "TaxLot(", "Transaction(", "Order(")
                                                                   if w in source.replace("_orders(", "")], [])
    check("and never records a consent as given", "given=True" in source, False)


async def main() -> int:
    embedding_service._tried = True

    async def _no_research(*a, **k):
        return []

    async def _fallback(ctx, *, fallback, **k):
        return fallback

    drift.knowledge.retrieve = _no_research
    drift.narrate = _fallback
    assert reconciliation.ACTIVE_STATUSES      # imported for the suite's reader: the story documents standing breaks only

    wiring()
    work = Path(tempfile.mkdtemp(prefix="b483-"))
    try:
        base = work / "base.db"
        await build_base(base)
        shutil.copyfile(base, work / "walk.db")
        await walk(work / "walk.db")
        for name, part in (("campaign", own_campaign), ("consent", own_consent), ("version", own_version), ("notes", own_notes), ("certificate", own_certificate),
                           ("statement", own_statement), ("missing", missing_parts), ("places", never_places)):
            await on_copy(base, work, name, part)
        await older_backfill(work / "older.db")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
