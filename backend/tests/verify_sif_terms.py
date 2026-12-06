"""Prove a Specialised Investment Fund's terms, and its structured suitability items (B-537, L200-6 India section 4).

  - a SIF is a diligence kind: its strategy category, structure (open ended, interval or close ended), subscription and
    redemption windows, short exposure limit, exit load and minimum are what its document states, added and never edited;
    a later document stands term by term; a term no document states is "not assessed", never a pass;
  - only the minimum is read against a row (`in_sif_min_ticket`); no limit for short exposure or exit load is on file, so
    none is read ("no cap on file"); the rule that says so is assumed and unreviewed until counsel records an opinion;
  - an interval structure is a SIF's: an AIF is open ended or close ended, and a PMS's or an AIF's term is no SIF's;
  - recording is a Confirm card held server-side and run once, by the research or portfolio team only, in an Indian firm;
  - a SIF line of the program-selection file carries two structured items beside the derivative statement (shorting
    understood, interval liquidity understood): a chosen line needs both, and cannot be chosen while either is no; a
    shortlisted line may leave them not recorded; no other program takes them; the line shows the strategy's terms on file;
  - nothing here places an order, edits a holding or changes a shelf decision.

Every figure and name below is a test figure. Runs against a throwaway SQLite database, with no network.

    python -m tests.verify_sif_terms
"""
from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from datetime import date, timedelta
from pathlib import Path

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import anchor_map, firm_time, law_figures, manager_diligence as md, program_selection as ps
from app.core.db import Base, utcnow
from app.core.tools import CLIENT_TOOLS, TOOLS
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.gateway import Gateway, GatewayError
from app.models.enums import UserRole as R
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.manager_diligence import ManagerDiligence
from app.models.portfolio import Instrument
from app.models.program_selection import ProgramOption
from app.models.shelf import ProductDecision
from app.models.tenant import Firm
from app.models.thread import MessageRole, PendingAction, Thread, ThreadKind, ThreadMessage, ToolCall

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
LAKH = 100_000
SIF_TERMS = ("strategy_category", "subscription_terms", "redemption_terms", "short_exposure_pct", "sif_exit_load_terms")


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, md.DiligenceError, ps.ProgramError, GatewayError) as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:170]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def states(found: list[dict]) -> dict:
    return {c["key"]: c["state"] for c in found}


def pure() -> None:
    today = date(2026, 12, 6)
    t = lambda v: {"value": v, "document": "d", "as_of": "2026-11-01"}  # noqa: E731

    print("\n=== A SIF is a kind, and interval is a structure ===")
    check("the kind is there", md.KINDS.get("sif"), "Specialised Investment Fund")
    check("interval is a structure", "interval" in md.STRUCTURES, True)
    check("a spoken kind and structure are read", (md.kind_of("Specialised Investment Fund"), md._parse_term("structure", "interval fund")),
          ("sif", "interval"))

    print("\n=== What a SIF's document is read against ===")
    check("nothing stated is not assessed, never a pass", set(states(md.checks("sif", {}, today)).values()), {"not_assessed"})
    floor = law_figures.value("in_sif_min_ticket", today)
    got = md.checks("sif", {"minimum_amount": t(floor), "short_exposure_pct": t(25), "sif_exit_load_terms": t("1% within 12 months"),
                            "structure": t("interval")}, today)
    check("the minimum at its row passes; short exposure and exit load have no cap on file",
          states(got), {"minimum": "pass", "short_exposure": "no_cap", "exit_load": "no_cap", "structure": "no_cap"})
    check("below the per-PAN minimum is flagged, naming the floor",
          [(c["state"], "per PAN" in c["detail"]) for c in md.checks("sif", {"minimum_amount": t(floor - 1)}, today) if c["key"] == "minimum"],
          [("fail", True)])
    check("each check names a law figure on file", [c["source"] for c in got if c["source"] not in law_figures.VERSIONS], [])
    check("the groups are fees, gate and strategy, each not on file", [(g["group"], g["state"]) for g in md.groups_view("sif", {})],
          [("fees", "not_on_file"), ("gate", "not_on_file"), ("sif", "not_on_file")])
    check("an AIF's groups are as they were", [g["group"] for g in md.groups_view("aif", {})],
          ["fees", "drawdown", "gate", "valuation", "tenure"])
    for label, term, value, words in (
        ("a short exposure of over a hundred percent", "short_exposure_pct", 150, "between"),
        ("a short exposure that is no number", "short_exposure_pct", "bounded", "number"),
        ("a window too short to say anything", "redemption_terms", "Day", "characters"),
        ("a structure that is not one", "structure", "perpetual", "one of"),
    ):
        try:
            md._parse_term(term, value)
            check(label, "accepted", "refused")
        except md.DiligenceError as e:
            check(label, words in str(e).lower(), True)
    check("the rule is assumed and says what was not read",
          (law_figures.get("in_sif_strategy_terms_rule", today).source.startswith("ASSUMED"),
           "not confirmed" in law_figures.get("in_sif_strategy_terms_rule", today).source), (True, True))
    check("it is on the anchor map", "in_sif_strategy_terms_rule" in anchor_map.KEYS, True)


async def db_checks() -> None:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            await scenario(s)
    finally:
        await db.dispose()


async def count(s, model, *where) -> int:
    return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


async def scenario(s) -> None:
    firm = Firm(id=uuid.uuid4(), name="Oak", slug="oak-sif", base_currency="INR", jurisdiction="IN", settings={"licences": ["investment_adviser", "pms_discretionary"]})
    kiwi = Firm(id=uuid.uuid4(), name="Kiwi", slug="kiwi-sif", base_currency="NZD", jurisdiction="NZ", settings={})
    s.add_all([firm, kiwi])
    await s.flush()
    today = firm_time.today(firm)

    def user(name, role, f=None):
        u = User(id=uuid.uuid4(), firm_id=(f or firm).id, email=f"{uuid.uuid4().hex}@x.test", full_name=name, role=role,
                 hashed_password="x", is_active=True)
        s.add(u)
        return u

    ann, pat, rita, pia = (user("Ann Adviser", R.ADVISER), user("Pat Para", R.PARAPLANNER), user("Rita Research", R.RESEARCH_CIO),
                           user("Pia Manager", R.PORTFOLIO_TEAM))
    cora, cleo, kim = user("Cora Compliance", R.COMPLIANCE), user("Cleo Client", R.CLIENT), user("Kim Research", R.RESEARCH_CIO, kiwi)
    h = Household(id=uuid.uuid4(), firm_id=firm.id, name="Gate")
    s.add(h)
    await s.flush()
    p = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name="Gate Holder")
    s.add(p)
    await s.flush()
    m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=p.id, name="Gate mandate", mandate_type="advisory", suitability={},
                constraints={"service_track": "pms_discretionary"})
    s.add(m)
    await s.flush()
    s.add(Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m.id, name="Gate account", currency="INR", cash_balance=20 * LAKH))

    def product(symbol, name, category):
        i = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=symbol, name=name, asset_class="equity", currency="INR", values_tags={})
        s.add(i)
        return i, category

    sif_i, aif_i = product("SIF1", "Invented Hybrid Long-Short", "sif"), product("AIF1", "Invented Private Fund", "aif_2")
    await s.flush()
    for i, category in (sif_i, aif_i):
        s.add(ProductDecision(created_at=utcnow(), firm_id=firm.id, instrument_id=i.id, status="approved", rationale="r", document="d",
                              reviewed_on=today, category=category, decided_by="r", decided_by_role="research_cio"))
    await s.commit()

    def ex(u):
        return ToolExecutors(s, u.id, u.role, u.firm_id)

    research, manager, adviser = ex(rita), ex(pia), ex(ann)

    print("\n=== The tools say what a SIF records ===")
    inputs = {i.name for i in TOOLS["record_manager_diligence"].inputs}
    check("each SIF term is an input", [k for k in SIF_TERMS if k not in inputs], [])
    check("the kind says sif", "sif" in next(i.description for i in TOOLS["record_manager_diligence"].inputs if i.name == "kind"), True)
    check("the program line says what a chosen SIF needs",
          all(w in TOOLS["record_program_selection"].description for w in ("shorting_understood", "interval_liquidity_understood")), True)
    check("no client tool, and the recorders are unchanged",
          ([k for k in ("record_manager_diligence", "record_program_selection") if k in CLIENT_TOOLS],
           TOOLS["record_manager_diligence"].roles_required == md.RECORDERS), ([], True))

    print("\n=== Recording a SIF's terms ===")
    base = {"kind": "sif", "manager": "Invented AMC", "product": "Invented Hybrid Long-Short", "document": "Strategy offer document, filed",
            "as_of": (today - timedelta(days=40)).isoformat(), "symbol": "SIF1"}
    terms = {**base, "strategy_category": "Hybrid long-short", "structure": "interval", "subscription_terms": "Each Monday, before 3 pm",
             "redemption_terms": "Monthly, on the first working day, with ten days' notice", "short_exposure_pct": 25,
             "sif_exit_load_terms": "1% if redeemed within 12 months", "minimum_amount": 10 * LAKH}
    for label, change, words in (
        ("an AIF's term on a SIF", {"gate_terms": "A quarter of units"}, ("records no",)),
        ("a PMS's term on a SIF", {"exit_load_pct": "2, 1, 0"}, ("records no",)),
        ("an AIF's category on a SIF", {"category": "aif_3"}, ("category",)),
        ("a shelf product in another category", {"symbol": "AIF1"}, ("on the shelf as",)),
        ("a short exposure over a hundred percent", {"short_exposure_pct": 150}, ("between",)),
        ("a date ahead", {"as_of": (today + timedelta(days=1)).isoformat()}, ("future",)),
    ):
        await refused(label, research.preview_change("record_manager_diligence", {**terms, **change}), *words)
    await refused("an interval AIF", research.preview_change(
        "record_manager_diligence", {"kind": "aif", "manager": "Invented AMC", "product": "Invented Private Fund", "category": "aif_2",
                                     "document": "Memorandum, filed", "as_of": base["as_of"], "structure": "interval"}), "specialised investment fund")
    await refused("a PMS term on a SIF's sister: sif terms on a PMS", research.preview_change(
        "record_manager_diligence", {**base, "kind": "pms", "symbol": None, "redemption_terms": "Monthly, at the manager's option"}), "records no")
    for who in (ann, pat, cora, cleo):
        await refused(f"{who.full_name} records no terms", ex(who).preview_change("record_manager_diligence", terms), "research team")
    await refused("nothing outside India", ex(kim).preview_change("record_manager_diligence", {**terms, "symbol": None}), "indian firm")

    card = {r["label"]: r["value"] for r in (await research.preview_change("record_manager_diligence", terms))["rows"]}
    check("the card names each term as stated", (card["Kind"], card["Structure"], card["Short exposure limit, percent of net assets"],
                                                 card["Strategy category"], card["Exit load"], card["On the shelf as"]),
          ("Specialised Investment Fund", "Interval", "25%", "Hybrid long-short", "1% if redeemed within 12 months", "SIF1"))
    check("and how it reads: the minimum is within, the limits have no cap on file",
          (card["Reads: Minimum investment"].startswith("Within"), card["Reads: Short exposure limit"].startswith("No cap on file")), (True, True))
    check("a card writes nothing", (await count(s, ManagerDiligence), await count(s, LedgerEntry)), (0, 0))

    async def pend(who, tool_key, tool_inputs):
        thread = Thread(id=uuid.uuid4(), firm_id=who.firm_id, kind=ThreadKind.ASK_ASTRA, created_by_user_id=who.id)
        s.add(thread)
        await s.flush()
        msg = ThreadMessage(thread_id=thread.id, role=MessageRole.ASTRA, text="", suggestions=[])
        s.add(msg)
        await s.flush()
        call = ToolCall(message_id=msg.id, tool_key=tool_key, inputs=dict(tool_inputs))
        s.add(call)
        await s.flush()
        action = PendingAction(thread_id=thread.id, tool_call_id=call.id, confirmation_text="?", requires_user_id=who.id)
        s.add(action)
        await s.commit()
        return action.id

    async def confirm(who, tool_key, tool_inputs, yes=True):
        action = await pend(who, tool_key, tool_inputs)
        result = await Gateway(s, who.id, who.role, who.firm_id).confirm_pending_action(action, yes)
        for obj in (firm, kiwi, h, p, m, sif_i[0], aif_i[0], ann, pat, rita, pia, cora, cleo, kim):
            await s.refresh(obj)
        return action, result

    await confirm(rita, "record_manager_diligence", terms, yes=False)
    check("Not now writes nothing", await count(s, ManagerDiligence), 0)
    action, done = await confirm(rita, "record_manager_diligence", terms)
    check("confirmed once", (done["status"], await count(s, ManagerDiligence)), ("confirmed", 1))
    await refused("a second Confirm runs nothing", Gateway(s, rita.id, rita.role, firm.id).confirm_pending_action(action, True), "already")
    await refused("the same document twice", research.preview_change("record_manager_diligence", terms), "already on file")
    check("the ledger has it", await count(s, LedgerEntry, LedgerEntry.event_type == "manager_diligence_recorded"), 1)

    print("\n=== Reading it ===")
    seen = (await adviser.read_manager_diligence({"kind": "sif"}))["products"][0]
    on = {t["term"]: t["said"] for g in seen["groups"] for t in g["terms"]}
    check("the kind, the symbol and the structure as stated", (seen["kind"], seen["symbol"], on["structure"]), ("sif", "SIF1", "Interval"))
    check("each SIF term is shown as the document states it",
          (on["strategy_category"], on["short_exposure_pct"], on["redemption_terms"].startswith("Monthly"), on["sif_exit_load_terms"]),
          ("Hybrid long-short", "25%", True, "1% if redeemed within 12 months"))
    check("no fee flag, no return, no dispersion invented",
          (seen["flags"], seen["returns"], seen["dispersion"]["state"]), ([], None, "not_provided"))
    cited = {f["key"]: f.get("counsel") for f in (await adviser.read_manager_diligence({"kind": "sif"}))["law"]}
    check("the figures read carry the new rule, unreviewed",
          ("in_sif_strategy_terms_rule" in cited, "in_sif_min_ticket" in cited, cited.get("in_sif_strategy_terms_rule", {}).get("state")),
          (True, True, "not_reviewed"))
    said = (await adviser.read_manager_diligence({"kind": "sif"}))["message"]
    check("the sentence states the terms and not a return", ("Hybrid long-short" in said and "Returns: not on file" in said), True)
    check("a PMS-only read leaves the SIF out", [p_["kind"] for p_ in (await adviser.read_manager_diligence({"kind": "pms"}))["products"]], [])

    await manager.record_manager_diligence({**base, "document": "Amended offer document, filed", "as_of": (today - timedelta(days=2)).isoformat(),
                                            "structure": "close_ended", "short_exposure_pct": 20})
    seen = (await adviser.read_manager_diligence({"kind": "sif"}))["products"][0]
    on = {t["term"]: (t["said"], t["document"]) for g in seen["groups"] for t in g["terms"]}
    check("a later document stands for what it states, and the rest stays",
          (on["structure"], on["short_exposure_pct"][0], on["strategy_category"][0], on["strategy_category"][1]),
          (("Close ended", "Amended offer document, filed"), "20%", "Hybrid long-short", "Strategy offer document, filed"))
    check("the earlier record is on file, never edited", await count(s, ManagerDiligence), 2)

    print("\n=== The program-selection file: structured items beside the statement ===")

    def lines(**changes) -> list[dict]:
        out = []
        for program in ps.PROGRAMS:
            said = changes.get(program, "declined")
            line = {"program": program, "status": said} if isinstance(said, str) else {"program": program, **said}
            line.setdefault("reason", f"Reason on file for {program}")
            if program == "sif" and line["status"] in ("chosen", "shortlisted"):
                line.setdefault("derivative_statement", "The strategy goes short through derivatives, as explained to the client")
            out.append(line)
        return out

    def sif_line(status, **more):
        return lines(sif={"status": status, "product": "Invented Hybrid Long-Short", "symbol": "SIF1", **more})

    def selection(programs, **more):
        return {"household_id": str(h.id), "programs": programs, "document": "Selection note, signed by the client", **more}

    both = {"shorting_understood": True, "interval_liquidity_understood": True}
    await refused("a chosen SIF with neither item recorded", adviser.preview_change("record_program_selection", selection(sif_line("chosen"))),
                  "suitability items", "not recorded")
    await refused("a chosen SIF with one item recorded", adviser.preview_change(
        "record_program_selection", selection(sif_line("chosen", shorting_understood=True))), "interval_liquidity")
    await refused("a chosen SIF while shorting is not understood", adviser.preview_change(
        "record_program_selection", selection(sif_line("chosen", **{**both, "shorting_understood": False}))), "cannot be chosen", "short")
    await refused("a chosen SIF while the windows are not understood", adviser.preview_change(
        "record_program_selection", selection(sif_line("chosen", **{**both, "interval_liquidity_understood": "no"}))), "cannot be chosen", "windows")
    await refused("an item that is not yes or no", adviser.preview_change(
        "record_program_selection", selection(sif_line("shortlisted", shorting_understood="perhaps"))), "yes or no")
    await refused("a PMS line with a SIF's items", adviser.preview_change(
        "record_program_selection", selection(lines(pms={"status": "declined", "shorting_understood": True}))), "no sif suitability")
    await refused("the derivative statement is still needed", adviser.preview_change(
        "record_program_selection", selection(sif_line("shortlisted", derivative_statement="", **both))), "derivative statement")

    short = await adviser.preview_change("record_program_selection", selection(sif_line("shortlisted")))
    rows = {r["label"]: r["value"] for r in short["rows"]}
    check("a shortlisted SIF may leave them not recorded, and the card says so",
          ("shorting: not recorded" in rows["Specialised Investment Fund"], "interval liquidity: not recorded" in rows["Specialised Investment Fund"]),
          (True, True))
    await ex(ann).execute("record_program_selection", selection(sif_line("shortlisted", shorting_understood=True, interval_liquidity_understood=False)))
    now = await ps.current(s, h.id, firm_id=firm.id)
    opt = next(o for o in now["options"] if o["program"] == "sif")
    check("version 1 keeps what was said: yes, no", (now["version"], opt["shorting_understood"], opt["interval_liquidity_understood"]), (1, True, False))

    chosen = await adviser.preview_change("record_program_selection", selection(sif_line("chosen", **both)))
    rows = {r["label"]: r["value"] for r in chosen["rows"]}
    check("a chosen SIF's card shows both items and the statement",
          ("shorting: yes" in rows["Specialised Investment Fund"], "interval liquidity: yes" in rows["Specialised Investment Fund"],
           "Derivative statement" in rows["Specialised Investment Fund"]), (True, True, True))
    check("the card writes nothing", await count(s, ProgramOption), len(ps.PROGRAMS))
    await ex(ann).execute("record_program_selection", selection(sif_line("chosen", **both)))
    check("version 2 on file, version 1 as it was",
          (await ps.current(s, h.id, firm_id=firm.id))["version"], 2)
    first = (await s.execute(select(ProgramOption).where(ProgramOption.program == "sif").order_by(ProgramOption.created_at))).scalars().all()
    check("both SIF lines are on file, the first untouched",
          [(o.status, o.shorting_understood, o.interval_liquidity_understood) for o in first],
          [("shortlisted", True, False), ("chosen", True, True)])

    view = await ps.for_household(s, h.id, firm_id=firm.id)
    sif = next(x for x in view["programs"] if x["program"] == "sif")["options"][0]
    check("the line shows the strategy's terms on file, by its shelf product",
          (sif["sif_terms"]["state"], sif["sif_terms"]["manager"], sif["sif_terms"]["structure"]), ("on_file", "Invented AMC", "close_ended"))
    await ex(ann).execute("record_program_selection", selection(lines(sif={"status": "declined", "product": "Another strategy", "reason": "Not wanted"})))
    view = await ps.for_household(s, h.id, firm_id=firm.id)
    sif = next(x for x in view["programs"] if x["program"] == "sif")["options"][0]
    check("a strategy with no terms on file says so, and nothing is made up", (sif["sif_terms"]["state"], sif["sif_terms"]["groups"]), ("not_on_file", []))
    check("a declined SIF carries no items", (sif["shorting_understood"], sif["interval_liquidity_understood"]), (None, None))
    check("the ledger keeps the items beside the statuses", await count(s, LedgerEntry, LedgerEntry.event_type == "program_selection_recorded"), 3)
    await refused("a client reads no program selection", ex(cleo).execute("read_program_selection", {"household_id": str(h.id)}), "")

    print("\n=== The screens ===")
    front = ROOT / "frontend" / "app" / "workspace" / "components" / "artifacts"
    card_src = (front / "ProgramSelectionCard.tsx").read_text(encoding="utf-8")
    check("the program card carries the suitability chips and the terms chip",
          [w for w in ("program-sif-suitability", "program-sif-${k}", "program-sif-terms")
           if w not in card_src], [])
    check("the diligence card is the one view of a SIF's terms", "diligence-terms" in (front / "ManagerDiligenceCard.tsx").read_text(encoding="utf-8"), True)


def main() -> int:
    pure()
    asyncio.run(db_checks())
    print("\n" + "=" * 64)
    print(f"{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
