"""Prove the program-selection file (B-440, L200-3 India sections 4 and 9): every program considered, with rejections,
and a refresh asked for when a ticket-size gate is crossed.

  - every program on the ladder takes a status and a reason; a missing one is refused;
  - a program below its ticket-size minimum is never "chosen" (the SIF one read per holder, as an order is), and no
    asset figure is "needs a fact", which is not a no; a SIF kept in play carries its derivative statement;
  - a named product answers to the shelf and the fee-only rule; the firm's licences say who places a program;
  - only an adviser or paraplanner records, the pre-advice gate applies, and versions are added and never edited;
  - a client reads none of it, and one firm never reads or records on another's;
  - the Confirm card names the change, refuses what recording would refuse, and writes nothing;
  - crossing a gate raises exactly one task for the recorded adviser; no asset figure raises none;
  - it is a tab of the advice file, beside the conversation;
  - the demonstration seed records the Mehtas' file once and never over a person's.

Runs against throwaway SQLite databases.

    python -m tests.verify_program_selection
"""
from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from datetime import timedelta
from pathlib import Path

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import firm_time, law_figures, program_selection as ps
from app.core.db import Base, utcnow
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.engagement import Task
from app.models.enums import UserRole as R
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person, RelationshipEdge
from app.models.identity import User
from app.models.india_rem_d import ManagerAffiliation
from app.models.portfolio import Instrument
from app.models.product_distribution import ProductTargetMarket
from app.models.program_selection import ProgramOption, ProgramSelection
from app.models.shelf import ProductDecision
from app.models.tenant import Firm
from app.provenance import ledger

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
KEYS = ("read_program_selection", "record_program_selection")
READERS = {R.ADVISER, R.PARAPLANNER, R.PORTFOLIO_TEAM, R.COMPLIANCE, R.BRANCH_LEADER}
LAKH = 100_000


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, ps.ProgramError) as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:160]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def lines(**changes) -> list[dict]:
    """A full ladder, everything declined unless said; a keyword is a program's status, or its whole line."""
    out = []
    for program in ps.PROGRAMS:
        said = changes.get(program, "declined")
        line = {"program": program, "status": said} if isinstance(said, str) else {"program": program, **said}
        line.setdefault("reason", f"Reason on file for {program}")
        if program == "sif" and line["status"] in ("chosen", "shortlisted"):
            line.setdefault("derivative_statement", "The strategy uses derivatives, as explained to the client")
        if program == "sif" and line["status"] == "chosen":    # B-537: a chosen SIF carries its two suitability items
            line.setdefault("shorting_understood", True)
            line.setdefault("interval_liquidity_understood", True)
        out.append(line)
    return out


def catalogue() -> None:
    print("\n=== The tools, who holds them, and where it opens ===")
    check("reading changes nothing", TOOLS["read_program_selection"].change_state, ToolChangeState.NO)
    check("recording stops for a Confirm", TOOLS["record_program_selection"].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
    check("read by those who advise or supervise", TOOLS["read_program_selection"].roles_required, READERS)
    check("recorded by an adviser or paraplanner", TOOLS["record_program_selection"].roles_required, {R.ADVISER, R.PARAPLANNER})
    check("a client holds neither", [k for k in KEYS if k in CLIENT_TOOLS or k in tools_for_role(R.CLIENT)], [])
    view = (ROOT / "backend" / "app" / "aurea_core" / "client_view.py").read_text(encoding="utf-8")
    check("the client's own view reads none of it", "program_selection" in view, False)
    route = (ROOT / "backend" / "app" / "api" / "program_selection.py").read_text(encoding="utf-8")
    check("the route admits no client", "CLIENT" in route.split("ReaderDep", 1)[1].split("\n\n", 1)[0], False)
    module = (ROOT / "backend" / "app" / "aurea_core" / "program_selection.py").read_text(encoding="utf-8")
    check("nothing in the module edits or deletes a record", any(w in module for w in ("session.delete", "setattr(", "flag_modified")), False)
    worker = (ROOT / "backend" / "app" / "atlas" / "worker.py").read_text(encoding="utf-8")
    check("the worker asks for refreshes", ("program_selection.raise_due" in worker, 'id="program_refresh"' in worker), (True, True))

    front = ROOT / "frontend"
    read = lambda p: (front / p).read_text(encoding="utf-8")  # noqa: E731
    renderer, panes = read("app/workspace/components/artifacts/ArtifactRenderer.tsx"), read("lib/paneViews.ts")
    check("each tool draws a card and opens the view", [k for k in KEYS if f'case "{k}":' not in renderer or f'case "{k}":' not in panes], [])
    check("the view is a tab of the advice file", all(w in read("components/views/AdviceFileView.tsx")
          for w in ("advice-tab-programs", "ProgramSelectionView")), True)
    check("the pane and the page pass the tab", ("tab={pane.query.tab" in read("app/workspace/components/WorkPane.tsx"),
          'tab={params.get("tab")}' in read("app/(app)/studio/advice-file/page.tsx")), (True, True))
    check("no menu entry of its own", "/studio/program-selection" in read("lib/nav.ts"), False)
    card = read("app/workspace/components/artifacts/ProgramSelectionCard.tsx")
    check("the card shows the ladder", all(w in card for w in ("program-selection-card", "program-ladder", "program-derivative", "program-crossed")), True)


async def build(s, licences, slug):
    firm = Firm(id=uuid.uuid4(), name=slug.title(), slug=slug, base_currency="INR", jurisdiction="IN", settings={"licences": licences})
    s.add(firm)
    await s.flush()
    return firm


def user(s, firm, name, role):
    u = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{uuid.uuid4().hex}@x.test", full_name=name, role=role, hashed_password="x", is_active=True)
    s.add(u)
    return u


async def home(s, firm, name, *, cash=None, track="pms_discretionary", pan=None):
    h = Household(id=uuid.uuid4(), firm_id=firm.id, name=name)
    s.add(h)
    await s.flush()
    p = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name=f"{name} Holder", pan=pan)
    s.add(p)
    await s.flush()
    m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=p.id, name=f"{name} mandate", mandate_type="advisory", suitability={},
                constraints={"service_track": track})
    s.add(m)
    await s.flush()
    a = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m.id, name=f"{name} account", currency="INR", cash_balance=cash or 0)
    s.add(a)
    await s.flush()
    return h, p, m, a


async def db_checks() -> None:
    from app.aurea_core import held_away

    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            firm = await build(s, ["investment_adviser", "pms_discretionary"], "oak-in")
            mfd = await build(s, ["mutual_fund_distributor"], "mfd-in")
            us = Firm(id=uuid.uuid4(), name="US", slug="us-p", base_currency="USD", jurisdiction="US", settings={})
            s.add(us)
            await s.flush()
            today = firm_time.today(firm)
            ann, pat, cora, opal = (user(s, firm, "Ann Adviser", R.ADVISER), user(s, firm, "Pat Para", R.PARAPLANNER),
                                    user(s, firm, "Cora Compliance", R.COMPLIANCE), user(s, firm, "Opal Ops", R.OPERATIONS))
            cleo = user(s, firm, "Cleo Client", R.CLIENT)
            mira = user(s, mfd, "Mira Adviser", R.ADVISER)
            uma = user(s, us, "Uma Adviser", R.ADVISER)
            gate, asha, gate_mandate, gate_account = await home(s, firm, "Gate", cash=20 * LAKH)
            empty, *_ = await home(s, firm, "Empty")
            split, ravi, _, _ = await home(s, firm, "Split", cash=5 * LAKH, pan="ABCPR1234F")
            unready, *_ = await home(s, firm, "Unready", cash=20 * LAKH, track="investment_adviser")
            gone, *_ = await home(s, firm, "Gone", cash=20 * LAKH)
            gone.left_on = today - timedelta(days=3)
            theirs, *_ = await home(s, mfd, "Distributed", cash=20 * LAKH, track="mutual_fund_distributor")
            abroad, *_ = await home(s, us, "Abroad", cash=20 * LAKH)
            s.add(RelationshipEdge(firm_id=firm.id, kind="adviser", from_type="user", from_id=ann.id, to_type="household", to_id=gate.id))
            await held_away.record_holding(s, split.id, firm_id=firm.id, by="a", institution="A bank", instrument_name="A deposit",
                                           value=20 * LAKH, value_on=today, source_document="Statement, filed")

            def product(symbol, name, **tags):
                i = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=symbol, name=name, asset_class="equity", currency="INR", values_tags=tags)
                s.add(i)
                return i

            pms_p, shut, paid, aif = (product("PMS1", "Invented PMS Strategy"), product("SHUT1", "Invented Closed Fund"),
                                      product("PAID1", "Invented Commission Fund"),
                                      product("AIF1", "Invented Private Fund", manager="Invented AIF Managers"))
            await s.flush()

            def decide(i, status="approved", category=None):
                s.add(ProductDecision(created_at=utcnow(), firm_id=firm.id, instrument_id=i.id, status=status, rationale="r", document="d",
                                      reviewed_on=today, category=category, decided_by="r", decided_by_role="research_cio"))

            decide(pms_p, category="pms")
            decide(shut, status="closed")
            decide(paid)
            decide(aif, category="aif_2")
            s.add(ProductTargetMarket(firm_id=firm.id, instrument_id=paid.id, version=1, conflict="third_party_payment", disclosure="Paid",
                                      document="d", as_of=today, recorded_by="r", recorded_by_role="research_cio"))
            await s.commit()

            def ex(u):
                return ToolExecutors(s, u.id, u.role, u.firm_id)

            async def count(model, *where):
                return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()

            def terms(h, programs, **more):
                return {"household_id": str(h.id), "programs": programs, "document": "Selection note, signed by the client", **more}

            async def card(u, h, programs, **more):
                return await ex(u).preview_change("record_program_selection", terms(h, programs, **more))

            async def record(u, h, programs, **more):
                return await ex(u).execute("record_program_selection", terms(h, programs, **more))

            print("\n=== The ladder today ===")
            view = await ps.for_household(s, gate.id, firm_id=firm.id)
            gates = {p["program"]: (p["gate"] or {}).get("state") for p in view["programs"]}
            check("six programs, in ladder order", [p["program"] for p in view["programs"]], list(ps.PROGRAMS))
            check("at Rs 20 lakh the SIF opens, PMS and AIF are below, models have no minimum", gates,
                  {"mf_model": None, "ria_direct": None, "sif": "open", "pms": "below", "aif_1_2": "below", "aif_3": "below"})
            check("licences say who places each", {p["program"]: p["execution"]["state"] for p in view["programs"]},
                  {"mf_model": "firm", "ria_direct": "firm", "sif": "firm", "pms": "firm", "aif_1_2": "elsewhere", "aif_3": "elsewhere"})
            check("each minimum carries its law figure and source",
                  all(f.get("source") and f.get("as_of") for f in view["figures"]), True)
            check("nothing on file yet", (view["current"], view["history"], view["refresh"]), (None, [], []))
            got = {p["program"]: p["gate"]["state"] for p in (await ps.for_household(s, empty.id, firm_id=firm.id))["programs"] if p["gate"]}
            check("no asset figure needs a fact first, never a no", set(got.values()), {"needs_fact"})
            sif = next(p for p in (await ps.for_household(s, split.id, firm_id=firm.id))["programs"] if p["program"] == "sif")["gate"]
            check("the SIF minimum is read per holder where a PAN is recorded", (sif["state"], sif["assets"], "per PAN" in sif["said"]),
                  ("below", 5.0 * LAKH, True))

            print("\n=== What recording refuses ===")
            good = lines(mf_model="chosen", sif="shortlisted", pms="deferred")
            await refused("a missing program", card(ann, gate, [l for l in good if l["program"] != "aif_3"]), "every program", "AIF Category III")
            await refused("a missing reason", card(ann, gate, [{**l, "reason": ""} if l["program"] == "pms" else l for l in good]), "say why", "deferred")
            await refused("a status that is not one of four", card(ann, gate, lines(pms="maybe")), "needs a status")
            await refused("a program not on the ladder", card(ann, gate, good + [{"program": "ulip", "status": "declined", "reason": "No cover need"}]), "program is one of")
            await refused("the same line twice", card(ann, gate, good + [good[0]]), "twice")
            await refused("no document", card(ann, gate, good, document=""), "document")
            await refused("a future day", card(ann, gate, good, decided_on=(today + timedelta(days=1)).isoformat()), "once it is made")
            await refused("a program below its minimum cannot be chosen", card(ann, gate, lines(pms="chosen")), "cannot be chosen", "50")
            await refused("nor the AIF", card(ann, gate, lines(aif_3="chosen")), "cannot be chosen", "AIF Category III")
            await refused("nor a SIF the holder's own assets do not reach", card(ann, split, lines(sif="chosen")), "cannot be chosen", "per PAN")
            await refused("a SIF kept in play without its derivative statement",
                          card(ann, gate, lines(sif={"status": "shortlisted", "derivative_statement": ""})), "derivative statement")
            await refused("a name too long for its column", card(ann, gate, lines(pms={"status": "declined", "product": "x" * 201})), "200")
            await refused("a product in another category", card(ann, gate, lines(sif={"status": "declined", "symbol": "PMS1"})), "on the shelf as")
            await refused("an unknown symbol", card(ann, gate, lines(mf_model={"status": "chosen", "symbol": "NOPE"})), "no product")
            await refused("a closed product cannot be chosen", card(ann, gate, lines(mf_model={"status": "chosen", "symbol": "SHUT1"})), "cannot be chosen", "closed")
            await refused("a fee-only adviser's firm offers nothing that pays a third party",
                          _fee_only(s, firm, ann, split, card), "fee-only")
            await refused("the pre-advice gate holds a household on the adviser's track", card(ann, unready, good), "before the client's paperwork")
            check("  and the read says so", (await ps.for_household(s, unready.id, firm_id=firm.id))["pre_advice"]["met"], False)
            await refused("a household that has left", card(ann, gone, good), "left the firm")
            await refused("compliance records nothing", record(cora, gate, good), "adviser or paraplanner")
            await refused("  nor in the module itself", ps.record(s, firm.id, recorded_by="c", role="compliance", **terms(gate, good)), "adviser or paraplanner")
            await refused("  nor a client", record(cleo, gate, good), "adviser or paraplanner")
            await refused("a client reads nothing", ex(cleo).execute("read_program_selection", {"household_id": str(gate.id)}), "")
            await refused("a firm that holds only a distributor's licence does not run an adviser-led portfolio",
                          card(mira, theirs, lines(ria_direct="chosen")), "no licence", "run")
            await refused("a firm outside India keeps no ladder", card(uma, abroad, good), "Indian firm")
            check("  and its read says so", (await ex(uma).execute("read_program_selection", {}))["applies"], False)
            await refused("  and opens no programs tab", ex(uma).open_view({"view": "advice_file", "tab": "programs"}), "Indian firm")
            check("nothing was written by any refusal", (await count(ProgramSelection), await count(ProgramOption)), (0, 0))

            print("\n=== The Confirm card, then version 1 ===")
            two_pms = good + [{"program": "pms", "status": "declined", "reason": "The bank's pitch adds a fee layer", "product": "A bank's PMS (invented)",
                               "quote_reference": "Pitch deck, filed"}]
            shown = {r["label"]: str(r["value"]) for r in (await card(ann, gate, two_pms))["rows"]}
            check("the card names each program with its status and reason",
                  [all(w in shown[ps.PROGRAMS[k]["label"]] for w in ("Reason on file",)) for k in ps.PROGRAMS], [True] * 6)
            check("  the bank's line, its quote and the gate", all(w in shown["Portfolio Management Service"] for w in
                  ("A bank's PMS", "Pitch deck", "Below the minimum")), True)
            check("  and what changes", ("never" not in shown["Changes"], "places no order" in shown["Changes"], shown["Version"]), (True, True, "1"))
            check("the card writes nothing", await count(ProgramSelection), 0)
            out = await record(pat, gate, two_pms)
            now = out["current"]
            check("version 1 is on file", (now["version"], now["recorded_by_role"], len(now["options"])), (1, "paraplanner", 7))
            check("each program stands at its strongest line", now["standing"],
                  {"mf_model": "chosen", "ria_direct": "declined", "sif": "shortlisted", "pms": "deferred", "aif_1_2": "declined", "aif_3": "declined"})
            check("with the assets and gates as read that day",
                  (now["assets"]["amount"], now["assets"]["read_on"], now["gates"]["sif"]["state"], now["gates"]["pms"]["state"]),
                  (20.0 * LAKH, today.isoformat(), "open", "below"))
            check("the read API gives the same",
                  [await ps.current(s, gate.id, firm_id=firm.id) == now, await ps.one(s, uuid.UUID(now["id"]), firm_id=firm.id) == now], [True, True])
            check("the message says nothing was placed or sent", ("Nothing was placed" in out["message"], "never a recommendation" in out["message"]), (True, True))
            check("it is on the ledger, and the chain holds",
                  (await count(LedgerEntry, LedgerEntry.firm_id == firm.id, LedgerEntry.event_type == "program_selection_recorded"),
                   (await ledger.verify_chain(s, firm.id))["valid"]), (1, True))
            await refused("another firm reads nothing of it", ex(mira).execute("read_program_selection", {"household_id": str(gate.id)}), "not found")
            await refused("  nor a version by id", ps.one(s, uuid.UUID(now["id"]), firm_id=mfd.id), "not on this firm")
            await refused("  nor records on it", record(mira, gate, good), "not in this firm")
            check("  and its current reads nothing", await ps.current(s, gate.id, firm_id=mfd.id), None)

            print("\n=== No asset figure, and a product's own lower minimum ===")
            await record(ann, empty, lines(pms="chosen"))
            check("with no asset figure a program may be chosen: it needs a fact, which is not a no",
                  (await ps.current(s, empty.id, firm_id=firm.id))["gates"]["pms"]["state"], "needs_fact")
            staff_min = float(law_figures.value("in_aif_min_ticket_employee", today))
            gate_account.cash_balance = staff_min
            await s.flush()
            s.add(ManagerAffiliation(created_at=utcnow(), firm_id=firm.id, person_id=asha.id, manager="Invented AIF Managers", role="employee",
                                     state="in_force", effective_on=today, document="d", recorded_by="o"))
            await s.flush()
            if staff_min < float(law_figures.value("in_aif_min_ticket", today)):
                card_ = await card(ann, gate, lines(aif_1_2={"status": "chosen", "symbol": "AIF1"}))
                check("a manager's own employee reaches the lower minimum on that manager's product", bool(card_["rows"]), True)
            gate_account.cash_balance = 20 * LAKH
            await s.commit()

            print("\n=== Asking for a refresh ===")

            async def refresh_tasks(h):
                return (await s.execute(select(Task).where(Task.household_id == h.id, Task.source == "program_refresh")
                                        .order_by(Task.title))).scalars().all()

            check("with nothing crossed nothing is raised", (await ps.raise_due(s, firm))["raised"], 0)
            gate_account.cash_balance = 60 * LAKH
            await s.flush()
            view = await ps.for_household(s, gate.id, firm_id=firm.id)
            check("the file shows the one gate crossed", [(c["program"], c["was"], c["now"]) for c in view["refresh"]], [("pms", "below", "open")])
            check("  and the firm's list does too", [(r["household"], len(r["refresh"])) for r in
                  (await ps.for_firm(s, firm.id))["households"] if r["refresh"]], [("Gate", 1)])
            check("reading raises nothing", len(await refresh_tasks(gate)), 0)
            done = await ps.raise_due(s, firm)
            made = await refresh_tasks(gate)
            check("crossing a gate raises exactly one task", (done["raised"], len(made)), (1, 1))
            check("for the recorded adviser, naming the program and the version",
                  (made[0].assigned_to, "Portfolio Management Service now opens" in made[0].title, "version 1" in made[0].title, made[0].due_date),
                  (ann.id, True, True, today))
            check("a second pass raises nothing", ((await ps.raise_due(s, firm))["raised"], len(await refresh_tasks(gate))), (0, 1))
            made[0].status = "done"
            await s.flush()
            check("a closed task is not raised again", ((await ps.raise_due(s, firm))["raised"], len(await refresh_tasks(gate))), (0, 1))
            check("no asset figure raises none", len(await refresh_tasks(empty)), 0)
            gate_account.cash_balance = 0
            await s.flush()
            check("nor does a figure that has gone from file", ((await ps.raise_due(s, firm))["raised"],
                  (await ps.for_household(s, gate.id, firm_id=firm.id))["refresh"]), (0, []))
            gate_account.cash_balance = 5 * LAKH
            await s.flush()
            done = await ps.raise_due(s, firm)
            check("a gate crossed downward is raised too", (done["raised"], [t["program"] for t in done["tasks"]]), (1, ["sif"]))
            check("the version on file is untouched", (await ps.current(s, gate.id, firm_id=firm.id))["gates"]["sif"]["state"], "open")

            print("\n=== The next version ===")
            gate_account.cash_balance = 60 * LAKH
            await s.flush()
            await refused("not decided before the one in force", card(ann, gate, good, decided_on=(today - timedelta(days=1)).isoformat()), "not decided before")
            out = await record(ann, gate, lines(mf_model="chosen", pms="chosen", sif="shortlisted"))
            check("version 2 stands, and nothing is crossed against it", (out["current"]["version"], out["refresh"]), (2, []))
            first = await ps.one(s, uuid.UUID(now["id"]), firm_id=firm.id)
            check("version 1 is as it was", first == now, True)
            check("both are in the history", [v["version"] for v in out["history"]], [2, 1])
            check("a new version raises no task of its own", (await ps.raise_due(s, firm))["raised"], 0)
            counts = (await ex(cora).execute("read_program_selection", {}))["counts"]
            check("the firm's figures count households still here", counts, {"households": 4, "on_file": 2, "refresh_due": 0})
            gone.left_on = None
            await s.flush()

            print("\n=== Beside the conversation, and the page's route ===")
            seen = [{"tool_key": "read_program_selection", "inputs": {}, "result": {"household_id": str(gate.id)}}]
            got = await ex(ann).open_view({"view": "advice_file", "tab": "programs", "household_id": str(gate.id)}, turn=seen)
            check("open_view opens the tab on one client", got["view"], f"/studio/advice-file?tab=programs&household={gate.id}")
            check("  or on all", (await ex(ann).open_view({"view": "advice_file", "tab": "programs"}))["view"], "/studio/advice-file?tab=programs")
            check("  and the advice file as before", (await ex(ann).open_view({"view": "advice_file"}))["view"], "/studio/advice-file")
            await refused("  never on an id no tool returned", ex(ann).open_view({"view": "advice_file", "tab": "programs", "household_id": str(empty.id)}, turn=seen), "did not come")
            from app.api import program_selection as api

            page = await api.read(household=gate.id, user=ann, firm=firm, session=s)
            check("the route reads the same, and says who may record", (page["current"]["version"], page["can_record"]), (2, True))
            page = await api.read(household=None, user=cora, firm=firm, session=s)
            check("compliance reads it and records nothing", (page["counts"]["on_file"], page["can_record"]), (2, False))
            check("operations holds neither tool", [k for k in KEYS if k in tools_for_role(opal.role)], [])
    finally:
        await db.dispose()


async def _fee_only(s, firm, adviser, household, card):
    """The same product under a firm licensed only as an adviser."""
    before = firm.settings
    firm.settings = {"licences": ["investment_adviser"]}
    await s.flush()
    from app.aurea_core import pre_advice

    real = pre_advice.household_refusal

    async def met(*_a, **_k):
        return None

    pre_advice.household_refusal = met      # the paperwork gate is checked on its own below
    try:
        return await card(adviser, household, lines(mf_model={"status": "chosen", "symbol": "PAID1"}))
    finally:
        pre_advice.household_refusal = real
        firm.settings = before
        await s.flush()


async def seed_checks() -> None:
    print("\n=== The demonstration firm ===")
    from seed import india_demo, india_demo_backfill, india_mehta, india_programs

    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            firm = await india_demo.build(s, quotes=None)
            await s.commit()
            home_ = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name == india_mehta.HOME))).scalar_one()
            now = await ps.current(s, home_.id, firm_id=firm.id)
            check("a freshly built firm holds the Mehtas' selection", now is not None and (now["version"], now["recorded_by"]), (1, india_programs.BY))
            if now is None:
                return
            check("models chosen, the SIF shortlisted, PMS deferred, the bank's PMS declined",
                  (now["standing"]["mf_model"], now["standing"]["sif"], now["standing"]["pms"],
                   [o["status"] for o in now["options"] if o["product"] == india_programs.BANK_PMS]),
                  ("chosen", "shortlisted", "deferred", ["declined"]))
            check("every line says it is a demonstration record",
                  [o["program"] for o in now["options"] if "demonstration" not in o["reason"].lower()], [])
            check("so does the derivative statement and the document",
                  all("demonstration" in t.lower() for t in [now["document"]] + [o["derivative_statement"] for o in now["options"] if o["derivative_statement"]]), True)
            check("no cost figure and no quote is typed in", [o["quote_reference"] for o in now["options"] if o["quote_reference"]], [])
            check("a second run adds nothing", await india_programs.add(s, firm), 0)
            check("nothing is asked to be refreshed on the day", (await ps.raise_due(s, firm))["raised"], 0)
            long = []
            for model in (ProgramSelection, ProgramOption):
                for column in model.__table__.columns:
                    size = getattr(column.type, "length", None)
                    if size:
                        worst = (await s.execute(select(func.max(func.length(column))))).scalar_one()
                        if worst and worst > size:
                            long.append((column.name, worst, size))
            check("every seeded string fits its column", long, [])
            # A person's own file is left alone.
            for row in (await s.execute(select(ProgramOption))).scalars().all():
                await s.delete(row)
            for row in (await s.execute(select(ProgramSelection))).scalars().all():
                row.recorded_by = "adviser@astra-india.demo"
            await s.flush()
            check("a household with a person's own file is given nothing",
                  (await india_programs.add(s, firm), (await s.execute(select(func.count()).select_from(ProgramSelection))).scalar_one()), (0, 1))
            for row in (await s.execute(select(ProgramSelection))).scalars().all():
                await s.delete(row)
            await s.flush()
            report: list[str] = []
            check("on a firm built before, the step adds it once", (await india_programs.add(s, firm, report), report, await india_programs.add(s, firm)), (1, [], 0))
        source = Path(india_demo_backfill.__file__).read_text(encoding="utf-8")
        check("the backfill runs the step", "india_programs.add" in source, True)
    finally:
        await db.dispose()


async def main() -> int:
    catalogue()
    await db_checks()
    await seed_checks()
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
