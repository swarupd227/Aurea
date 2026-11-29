"""Prove the break queue and the reconciliation certificate (B-472). A break has an owner, an age and a documented status that is
worked out from what a person recorded. A certificate is a person's: refused while an aged break has no documented status, partial
and naming what it does not cover where a source is missing or out of date, unchanged by anything that happens afterwards, and
"not assessed" where nothing was compared. The age line is the firm's: with none, every standing break needs a status. It all
sits beside bills and reports and blocks nothing, and nothing here writes a holding, cash, a lot, a trade or an order.

Runs against a throwaway SQLite database. Prices, folios, statements and documents are invented for the test.

    python -m tests.verify_recon_queue
"""
from __future__ import annotations

import asyncio
import copy
import sys
import uuid
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import reconciliation as route
from app.aurea_core import billing_views, error_register as er, reconciliation as rc, recon_queue as rq, reports
from app.core.db import Base
from app.core.security import UserRole as R
from app.core.tools import TOOLS, ToolChangeState, tools_for_role, validate_tool_call
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.follow_ups import FOLLOWS
from app.models.engagement import ClientReport
from app.models.governance import LedgerEntry
from app.models.identity import AuditEvent
from app.models.recon_queue import ReconCertificate, ReconReview
from app.models.reconciliation import ReconBreak
from app.models.tenant import Firm
from seed import ai_governance_backfill
from tests.verify_statement_files import Ground, count, isin, the_book, user

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
READS = ("read_break_queue", "read_recon_certificate")
WRITES = ("record_break_follow_up", "record_recon_review", "issue_recon_certificate", "set_recon_age_bands")
NAMES = (*READS, *WRITES)


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except (ExecutorError, rc.ReconciliationError, er.ErrorRegisterError) as e:
        ok = contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:150]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def story(s) -> None:
    g = await Ground().build(s)
    users = {R.OPERATIONS: g.ops, R.ADMIN: g.admin}
    for name, role in (("pm", R.PORTFOLIO_TEAM), ("comp", R.COMPLIANCE), ("adv", R.ADVISER), ("lead", R.BRANCH_LEADER),
                       ("cli", R.CLIENT)):
        users[role] = await user(s, g.firm, name, role)

    def ex(role, firm=g.firm, u=None):
        return ToolExecutors(s, (u or users[role]).id, role, firm.id)

    ops, admin = ex(R.OPERATIONS), ex(R.ADMIN)

    async def card(executor, tool, inputs) -> dict:
        return {r["label"]: r["value"] for r in (await executor.preview_change(tool, inputs))["rows"]}

    day = lambda n: g.today - timedelta(days=n)  # noqa: E731
    a = await g.account("Account A")
    b = await g.account("Account B")
    a.custodian = b.custodian = "Demo Custody"
    shares = await g.instrument("SHARE", isin(1, "INE"), fund=False)
    other_share = await g.instrument("OTHER", isin(2, "INE"), fund=False)
    await g.hold(a, shares, 100)
    await g.hold(a, other_share, 50)
    await g.hold(a, await g.instrument("SOLD", isin(3, "INE"), fund=False), 0)

    async def custodian(on, quantity, other=50, cash="1000", document="Custodian statement, test file"):
        return await rc.import_statement(s, g.firm.id, account_id=a.id, as_of=on, cash_balance=cash, imported_by="ops",
                                         positions=[{"symbol": "SHARE", "quantity": quantity}, {"symbol": "OTHER", "quantity": other}],
                                         source_document=document)

    async def queue(today=None):
        return await rq.queue(s, g.firm, today=today)

    print("\n=== An empty queue ===")
    got = await ops.read_break_queue({})
    check("nothing compared is not assessed", (got["match"]["rate"], got["match"]["compared"], "not assessed" in got["message"]),
          (None, 0, True))
    check("no review on record, and it is due", (got["reviews"]["days_since"], got["reviews"]["due"]), (None, True))
    check("no certificate", (await ops.read_recon_certificate({}))["certificate"], None)
    check("nothing on file puts nothing beside a bill",
          "reconciliation" in await billing_views.household_invoices(s, g.firm.id, g.home.id), False)

    print("\n=== Age bands are the firm's ===")
    await custodian(day(10), 90)
    q = await queue()
    brk = q["queue"][0]
    check("with no bands the days are shown and no break is called young or aged",
          (brk["age_days"], brk["band"], brk["aged"], q["counts"]["aged"], brk["needs_status"], q["bands"]), (10, None, None, None, True, None))
    check("a line neither side holds is not counted as a match", (q["sources"][0]["compared"], q["match"]["compared"]), (0, 0))
    await refused("a source ten days old is out of date today, so nothing is assessed from it",
                  rq.certificate(s, g.firm, reference="RC-2000-0001"), "no certificate")
    terms = {"upper_days": "3,7,30", "aged_after_days": 7, "reason": "The operations committee's ageing, test minute."}
    for role in (R.OPERATIONS, R.PORTFOLIO_TEAM, R.COMPLIANCE):
        await refused(f"{role.value} does not set the bands", ex(role).set_recon_age_bands(terms), "administrator")
    await refused("a reason is needed", admin.set_recon_age_bands({"aged_after_days": 7}), "reason")
    await refused("a figure is needed", admin.set_recon_age_bands({"reason": "No figure stated."}), "give the band limits")
    await refused("limits rise", admin.set_recon_age_bands({**terms, "upper_days": "7,3"}), "larger than the one before")
    await refused("days are whole", admin.set_recon_age_bands({**terms, "aged_after_days": "2.5"}), "whole number of days")
    shown = await card(admin, "set_recon_age_bands", terms)
    check("the card shows before and after", (shown["Band limits, days"], shown["Aged after, days"]), ("none → 3, 7, 30", "none → 7"))
    check("showing it writes nothing", rq.bands(g.firm), None)
    await admin.set_recon_age_bands(terms)
    log = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == "reconciliation.age_bands_set"))).scalars().one()
    check("on the audit log with the reason", (log.actor_email, log.detail["reason"]), (users[R.ADMIN].email, terms["reason"]))
    brk = (await queue())["queue"][0]
    check("the break is aged and banded", (brk["band"], brk["aged"], brk["needs_status"], brk["why_not"]),
          ("8 to 30 days", True, True, "no_note"))

    print("\n=== A certificate is refused while an aged break has no documented status ===")
    await custodian(day(1), 90, document="Custodian statement of yesterday, test file")
    period = {"source": "Demo Custody", "period_start": day(14).isoformat(), "period_end": g.today.isoformat()}
    await refused("refused at the card, naming the break", ops.preview_change("issue_recon_certificate", period),
                  "SHARE on Account A (10 day(s), no note on it)")
    await refused("refused at the write", ops.issue_recon_certificate(period), "no documented status")
    check("nothing issued", await count(s, ReconCertificate), 0)
    row = (await g.breaks(a))[0]
    await ops.resolve_recon_break({"break_id": str(row.id), "action": "escalated"})
    await refused("a decision with no words documents nothing", ops.issue_recon_certificate(period), "no documented status")

    print("\n=== Following up a break ===")
    book = await the_book(s)
    follow = {"break_ids": [str(row.id)], "owner": users[R.PORTFOLIO_TEAM].email, "note": "Raised with the custodian, ticket 14.",
              "expected_by": (g.today + timedelta(days=3)).isoformat()}
    for role in (R.COMPLIANCE, R.ADVISER, R.ADMIN, R.CLIENT, R.BRANCH_LEADER):
        await refused(f"{role.value} records no follow-up", ex(role).record_break_follow_up(follow), "operations and the portfolio team")
    await refused("an owner is in operations or the portfolio team",
                  ops.record_break_follow_up({**follow, "owner": users[R.COMPLIANCE].email}), "owned by one person")
    await refused("an expected day goes with a note", ops.record_break_follow_up({**follow, "note": ""}), "goes with a note")
    await refused("and is not in the past", ops.record_break_follow_up({**follow, "expected_by": day(1).isoformat()}), "in the past")
    await refused("something must be said", ops.record_break_follow_up({"break_ids": [str(row.id)]}), "owner, a note")
    shown = await card(ops, "record_break_follow_up", follow)
    check("the card names the break, owner, words and day",
          ("SHARE" in shown["Breaks"], shown["Owner"], shown["Where it stands"], shown["Book and break status"]),
          (True, "Pm", follow["note"], "Unchanged"))
    check("showing it writes nothing", (row.owner_id, row.expected_by), (None, None))
    before = (str(row.status), float(row.difference), len(row.history))
    done = await ops.record_break_follow_up(follow)
    check("recorded, status and figures unchanged", (str(row.status), float(row.difference), len(row.history) - before[2],
                                                     done["followed_up"][0]["owner"]), (before[0], before[1], 2, "Pm"))
    brk = (await queue())["queue"][0]
    check("documented by the note", (brk["documented"], brk["basis"], brk["needs_status"], brk["expected_overdue"]),
          (True, "note", False, False))
    later = (await queue(today=g.today + timedelta(days=4)))["queue"][0]
    check("once the expected day passes it needs a fresh status",
          (later["documented"], later["why_not"], later["expected_overdue"]), (False, "expected_day_passed", True))
    owners = {o["name"]: o["breaks"] for o in (await queue())["owners"]}
    check("owners are operations and the portfolio team, with their breaks", owners, {"Ops": 0, "Pm": 1})

    print("\n=== A certificate names what it does not cover ===")
    shown = await card(ops, "issue_recon_certificate", period)
    check("the card says partial and names the account with no statement",
          (shown["Coverage"], "Account B" in shown["Not covered"], shown["Matched"], shown["Bills and reports"]),
          ("Partial", True, "1 of 2 holding(s), 50.0%", "Not blocked either way"))
    check("showing it writes nothing", await count(s, ReconCertificate), 0)
    for role in (R.COMPLIANCE, R.ADVISER, R.ADMIN, R.CLIENT, R.BRANCH_LEADER):
        await refused(f"{role.value} issues none", ex(role).issue_recon_certificate(period), "operations and the portfolio team")
    await refused("not before the period ends", ops.issue_recon_certificate(
        {**period, "period_end": (g.today + timedelta(days=1)).isoformat()}), "before it ends")
    await refused("nor a period that ends before it starts", ops.issue_recon_certificate(
        {**period, "period_start": g.today.isoformat(), "period_end": day(1).isoformat()}), "starts after it ends")
    await refused("nor a source nobody gave a statement", ops.issue_recon_certificate({**period, "source": "Nobody"}), "not one source")
    done = await ops.issue_recon_certificate(period)
    first = done["certificate"]
    ref1 = first["reference"]
    check("issued, partial, in the person's name",
          (ref1.startswith("RC-"), first["coverage"], first["matched"], first["compared"], first["issued_by"]),
          (True, "partial", 1, 2, users[R.OPERATIONS].email))
    check("with the break, its status and owner as they stood",
          [(x["symbol"], x["status"], x["documented"], x["note"], x["owner"], x["age_days"]) for x in first["content"]["breaks"]],
          [("SHARE", "escalated", True, follow["note"], "Pm", 10)])
    check("the missing account is a gap", [(x["account"], x["kind"]) for x in first["content"]["gaps"]], [("Account B", "no_statement")])
    await refused("the same certificate is not issued twice", ops.issue_recon_certificate(period), "already certifies")
    check("and nothing so far wrote the book", await the_book(s), book)
    frozen = copy.deepcopy((first["content"], first["coverage"], first["matched"], first["compared"]))

    print("\n=== A later break does not edit an issued certificate ===")
    await custodian(g.today, 80, other=40, cash=None, document="Custodian statement of today, test file")
    check("a new break and a changed one", sorted(x.symbol for x in await g.breaks(a)), ["OTHER", "SHARE"])
    again = await ops.read_recon_certificate({"reference": ref1})
    c = again["certificate"]
    check("the certificate reads as it was issued", (c["content"], c["coverage"], c["matched"], c["compared"]), frozen)
    check("what stands since is shown apart from it", again["since"], {"standing_not_on_it": 1, "on_it_still_standing": 1})
    brk = next(x for x in (await queue())["queue"] if x["symbol"] == "SHARE")
    check("a changed difference lapses the note", (brk["documented"], brk["why_not"], brk["owner"]), (False, "figures_changed", "Pm"))
    await refused("so the aged one needs a status again", ops.issue_recon_certificate(period), "difference changed")
    await ops.record_break_follow_up({"break_ids": str(row.id), "note": "Custodian is correcting both lines."})
    done = await ops.issue_recon_certificate(period)
    second = done["certificate"]
    counts = second["content"]["break_counts"]
    check("a young undocumented break does not hold it and is counted",
          (counts["standing"], counts["documented"], counts["not_yet_aged_undocumented"], counts["aged"]), (2, 1, 1, 1))
    check("no cash on the statement is named", sorted(x["kind"] for x in second["content"]["gaps"]), ["cash", "no_statement"])
    old = (await ops.read_recon_certificate({"reference": ref1}))["certificate"]
    check("the first names its replacement and is otherwise as issued",
          (old["replaced_by"], old["content"]), (second["reference"], frozen[0]))

    print("\n=== With no aged line every standing break needs a status ===")
    settings = dict(g.firm.settings)
    g.firm.settings = {k: v for k, v in settings.items() if k != "reconciliation"}
    await refused("the young one too", ops.issue_recon_certificate(period), "no age past which a break is aged")
    g.firm.settings = settings

    print("\n=== A stale source gives a partial certificate naming it ===")
    c_acct = await g.account("Account C")
    d_acct = await g.account("Account D")
    f1, f2, f3 = (await g.instrument("FUNDONE", isin(11)), await g.instrument("FUNDTWO", isin(12)), await g.instrument("FUNDTHREE", isin(13)))
    await g.hold(c_acct, f1, 10)
    await g.hold(c_acct, f2, 20)
    await g.hold(d_acct, f3, 30)
    await g.link("F/1", c_acct)
    await g.link("F/2", c_acct)
    await g.link("F/3", d_acct)
    await g.load([f"F/1,{isin(11)},10"], kind="registrar", source="kfintech", on=day(20), document="KFintech file, old, test")
    await g.load([f"F/2,{isin(12)},20"], kind="registrar", source="kfintech", on=day(1), document="KFintech file, new, test")
    await g.load([f"F/3,{isin(13)},30"], kind="registrar", source="cams", on=day(20), document="CAMS file, old, test")
    month = {"period_start": day(30).isoformat(), "period_end": g.today.isoformat()}
    done = await ops.issue_recon_certificate({**month, "source": "registrar:kfintech"})
    c = done["certificate"]
    gaps = c["content"]["gaps"]
    check("partial, naming the folio that is out of date and its date",
          (c["coverage"], [(x["reference"], x["kind"], x["last_statement"]) for x in gaps]),
          ("partial", [("F/1", "stale", day(20).isoformat())]))
    check("only the current folio is counted", (c["matched"], c["compared"], c["rate"]), (1, 1, 1.0))
    done = await ops.issue_recon_certificate({**month, "source": "Registrar file · CAMS"})
    c = done["certificate"]
    check("a source wholly out of date: partial and not assessed",
          (c["coverage"], c["matched"], c["compared"], c["rate"], "not assessed" in done["message"]), ("partial", 0, 0, None, True))
    past = await rq.prepare_certificate(s, g.firm, R.OPERATIONS, source="registrar:cams", period_start=day(25), period_end=day(19))
    check("for the period it was current in, the same source is full", (past["coverage"], past["match"]["rate"]), ("full", 1.0))
    before_any = await rq.prepare_certificate(s, g.firm, R.OPERATIONS, source="registrar:cams", period_start=day(40), period_end=day(30))
    check("before its first statement it is named and not assessed",
          (before_any["coverage"], [x["kind"] for x in before_any["content"]["gaps"]], before_any["match"]["rate"]),
          ("partial", ["no_statement"], None))
    inside = await rq.prepare_certificate(s, g.firm, R.OPERATIONS, source="registrar:cams", period_start=day(10), period_end=g.today)
    check("a statement from before the period is not in it", [x["kind"] for x in inside["content"]["gaps"]], ["none_in_period"])

    q = await queue()
    by = {x["key"]: x for x in q["sources"]}
    check("each source has its match rate now, and what is not current",
          ((by["registrar:kfintech"]["rate"], by["registrar:kfintech"]["units_compared"], by["registrar:kfintech"]["units"]),
           by["registrar:cams"]["rate"], by["custodian:demo custody"]["rate"], q["match"]["compared"], q["match"]["matched"]),
          ((1.0, 1, 2), None, 0.0, 3, 1))

    print("\n=== An expected feed day documents a timing break until it passes ===")
    e_acct = await g.account("Account E")
    f4 = await g.instrument("FUNDFOUR", isin(14))
    await g.link("F/4", e_acct)
    order = await g.bought(e_acct, f4, 5, day(2))
    from app.aurea_core import statement_files as sf

    await sf.record_expectation(s, g.firm, R.OPERATIONS, by="ops", order_reference=str(order.id),
                                expected_on=g.today + timedelta(days=1), document="Registrar's note, test file")
    await g.load([f"F/4,{isin(14)},0"], kind="registrar", source="kfintech", on=day(1), document="KFintech file for F/4, test")
    brk = next(x for x in (await queue())["queue"] if x["symbol"] == "FUNDFOUR")
    check("documented by the day a person recorded", (brk["cause"], brk["documented"], brk["basis"]),
          ("not_yet_in_feed", True, "expected_in_feed"))
    brk = next(x for x in (await queue(today=g.today + timedelta(days=2)))["queue"] if x["symbol"] == "FUNDFOUR")
    check("not after it", brk["documented"], False)

    print("\n=== The weekly review ===")
    note = {"note": "Reviewed with the portfolio team; the custodian owes a correction."}
    await refused("compliance records no review", ex(R.COMPLIANCE).record_recon_review(note), "operations and the portfolio team")
    await refused("a review says what it found", ops.record_recon_review({"note": "ok"}), "what the review found")
    shown = await card(ops, "record_recon_review", note)
    check("the card counts what is kept", (shown["Standing breaks"], str(shown["Reviewed"]).startswith("1 older than 7"),
                                           shown["Breaks"]), ("3", True, "Unchanged"))
    check("showing it writes nothing", await count(s, ReconReview), 0)
    done = await ex(R.PORTFOLIO_TEAM).record_recon_review(note)
    check("recorded with the aged breaks as they stood", (done["review"]["reviewed"], done["review"]["standing"],
                                                          done["reviewed"][0]["symbol"]), (1, 3, "SHARE"))
    got = await queue()
    check("the queue says when it was held", (got["reviews"]["days_since"], got["reviews"]["due"]), (0, False))
    check("a week on it is due again", (await queue(today=g.today + timedelta(days=7)))["reviews"]["due"], True)

    print("\n=== Beside bills and reports, blocking nothing ===")
    report = ClientReport(firm_id=g.firm.id, household_id=g.home.id, title="Test report", status="draft", sections=[], data={})
    s.add(report)
    await s.flush()
    standing = (await billing_views.household_invoices(s, g.firm.id, g.home.id))["reconciliation"]
    mine = standing["households"][str(g.home.id)]
    check("beside a household's bills: breaks and certificates, blocking nothing",
          (standing["blocks"], mine["standing_breaks"], sorted(x["source_label"] for x in mine["certificates"]),
           mine["certified_accounts"], mine["accounts"]),
          (False, 3, ["Demo Custody", "Registrar file · KFintech"], 2, 5))
    view = (await reports.views(s, g.firm.id, [report]))[0]
    check("beside its report", (view["reconciliation"]["standing_breaks"], view["status"], view["can_withdraw"]), (3, "draft", False))
    check("and through the conversation", (await ex(R.ADVISER).read_reports({}))["reports"][0]["reconciliation"]["standing_breaks"], 3)
    gates = ("billing_run.py", "billing.py", "billing_reconcile.py", "order_guard.py")
    check("no billing, order or publishing path reads it",
          [n for n in gates if "recon_queue" in (ROOT / "backend" / "app" / "aurea_core" / n).read_text(encoding="utf-8")]
          + [n for n in ("atlas/runtime.py", "agents/billing.py", "agents/research_reporting.py")
             if "recon_queue" in (ROOT / "backend" / "app" / n).read_text(encoding="utf-8")], [])

    print("\n=== The error register still opens from a break ===")
    opened = await er.record_error(s, g.firm, R.OPERATIONS, by="ops", error_class="other",
                                   summary="The custodian and the book disagree on a share.", break_reference=str(row.id))
    check("opened by reference, and the break stands",
          (opened is not None, str((await s.get(ReconBreak, row.id)).status)), (True, "escalated"))

    print("\n=== Firm scope, closed breaks and other markets ===")
    other = Firm(id=uuid.uuid4(), name="Other", slug="other", base_currency="USD", jurisdiction="US", settings={})
    s.add(other)
    await s.flush()
    theirs = await user(s, other, "ops", R.OPERATIONS)
    them = ex(R.OPERATIONS, other, theirs)
    got = await them.read_break_queue({})
    check("another firm sees none of it", (got["queue"], got["sources"], got["certificates"]), ([], [], []))
    await refused("nor a certificate by its reference", them.read_recon_certificate({"reference": ref1}), "no certificate")
    await refused("nor a break", them.record_break_follow_up({"break_ids": [str(row.id)], "note": "Not ours to note."}), "not found")
    await refused("nor a source", them.issue_recon_certificate(period), "not one source")
    await ops.resolve_recon_break({"break_id": str(row.id), "action": "resolved", "note": "Fixed at the custodian, test."})
    await refused("a closed break takes nothing more", ops.record_break_follow_up(
        {"break_ids": [str(row.id)], "note": "Too late for this."}), "closed")
    fixed = await rq.prepare_certificate(s, g.firm, R.OPERATIONS, **period)
    check("a break marked fixed while its statement still shows it is on the certificate",
          (fixed["content"]["break_counts"]["marked_fixed"],
           [x["status"] for x in fixed["content"]["breaks"] if x["symbol"] == "SHARE"]), (1, ["resolved"]))

    print("\n=== Tools, ledger, pane and inventory ===")
    check("reading changes nothing; each write stops for a Confirm", [TOOLS[n].change_state for n in NAMES],
          [ToolChangeState.NO] * 2 + [ToolChangeState.PAUSE_FOR_CONFIRMATION] * 4)
    check("a client holds none", [n for n in NAMES if n in tools_for_role(R.CLIENT)], [])
    check("an adviser holds none", [n for n in NAMES if n in tools_for_role(R.ADVISER)], [])
    check("operations and the portfolio team record",
          [sorted(x.value for x in TOOLS[n].roles_required) for n in WRITES[:3]], [["operations", "portfolio_team"]] * 3)
    check("the administrator alone sets the bands", [x.value for x in TOOLS["set_recon_age_bands"].roles_required], ["admin"])
    check("readers are the reconciliation's", [TOOLS[n].roles_required == TOOLS["read_reconciliation"].roles_required for n in READS],
          [True, True])
    check("compliance may not certify", validate_tool_call(R.COMPLIANCE, "issue_recon_certificate", {})[0], False)
    check("the route's readers are the same", rq.READERS, TOOLS["read_break_queue"].roles_required)
    got = await route.queue(user=users[R.COMPLIANCE], firm=g.firm, db=s)
    check("compliance reads the route and cannot act", (got["can_act"], got["blocks"]), (False, False))
    check("the certificate's route gives the same",
          (await route.certificate(ref1, user=users[R.OPERATIONS], firm=g.firm, db=s))["certificate"]["reference"], ref1)
    events = sorted({x.event_type for x in (await s.execute(select(LedgerEntry).where(LedgerEntry.firm_id == g.firm.id))).scalars().all()})
    check("each record is on the ledger", [e for e in events if e.startswith("recon_")],
          ["recon_break_follow_up", "recon_certificate_issued", "recon_review_recorded"])
    check("the pane opens for operations", (await ops.open_view({"view": "reconciliation"}))["view"], "/studio/reconciliation")
    check("follow-ups are offered", all(n in FOLLOWS for n in READS), True)
    await ai_governance_backfill.seed_firm(s, g.firm)
    check("the six tools are on the AI inventory", {k for k, *_ in ai_governance_backfill._TOOLS} >= set(NAMES), True)
    for rel in ("frontend/lib/paneViews.ts", "frontend/app/workspace/components/artifacts/ArtifactRenderer.tsx"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        check(f"{rel.split('/')[-1]} knows each tool", [n for n in NAMES if f'case "{n}"' not in text], [])
    boot = (ROOT / "backend" / "app" / "db_bootstrap.py").read_text(encoding="utf-8")
    check("the new columns are added to a database that has the table",
          [c for c in ("owner_id UUID", "expected_by DATE") if f"ALTER TABLE recon_break ADD COLUMN IF NOT EXISTS {c}" not in boot], [])


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            await story(s)
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
