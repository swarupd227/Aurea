"""New Zealand: the DIMS limit monitor reports a limit break with its two clocks, and never trades or files (B-729).

A break not corrected within 5 working days of the firm becoming aware of it is reported to the FMA; within 10 working
days after each quarter the firm reports whether any occurred (FMC Act s 438; regs 230, 231). The monitor logs the day a
break was first seen and never moves it, names both clocks, and puts each to a person: the portfolio team or
compliance. Approving adds a task. Compliance records a filing a person made, with its reference. Working days are
weekdays; holidays are not modelled and it says so (B-785 stays open).

Runs against a throwaway SQLite database.

    python -m tests.verify_nz_limit_monitor
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import func, select

from app.agents import schedules
from app.atlas import runtime
from app.atlas.base import Subject
from app.atlas.registry import get_agent
from app.aurea_core import decision_memory, dims_limits as dl, law_figures
from app.core import agent_runs, decision_rights
from app.core.tools import TOOLS
from app.models.engagement import Task
from app.models.enums import AgentKey, AutonomyTier, HumanAction, UserRole
from app.models.governance import Recommendation
from app.models.identity import AuditEvent
from app.models.nz_dims import DimsLimitBreak, DimsLimitReport, InvestmentAuthority
from app.models.portfolio import Holding
from app.models.tenant import AutonomyPolicy
from app.models.trading import Order
from tests.nz_w1_fixture import book, check, dims_papers, ex, finish, refused, run, world

KEY = AgentKey.DIMS_LIMIT_MONITOR


def pure() -> None:
    print("\n=== The two clocks are the law's, in working days ===")
    for key, days, reg in ((dl.BREAK_DAYS, 5, "230"), (dl.REPORT_DAYS, 10, "231")):
        f = law_figures.get(key, law_figures.VERSIONS[key][0].as_of)
        check(f"{key}: {days} working days, cited from reg {reg}, read on the page",
              (int(f.value), f.unit, reg in f.source, "read on the page" in f.source), (days, "working days", True, True))
    fri, mon = date(2026, 12, 4), date(2026, 12, 7)
    check("5 working days from a Friday is the next Friday", dl.add_working_days(fri, 5), date(2026, 12, 11))
    check("5 working days from a Monday is the next Monday", dl.add_working_days(mon, 5), date(2026, 12, 14))
    check("a break first seen on a Saturday counts from Monday", dl.add_working_days(date(2026, 12, 5), 5), date(2026, 12, 11))
    check("10 working days after a quarter ending Wednesday 30 September", dl.add_working_days(date(2026, 9, 30), 10), date(2026, 10, 14))
    check("weekdays between two dates", (dl.working_days_between(fri, date(2026, 12, 11)), dl.working_days_between(date(2026, 12, 11), fri)), (5, -5))
    check("the quarter before 27 December is July to September", dl.quarter_before(date(2026, 12, 27)), (date(2026, 7, 1), date(2026, 9, 30)))
    check("the quarter before 5 January is October to December", dl.quarter_before(date(2027, 1, 5)), (date(2026, 10, 1), date(2026, 12, 31)))
    check("the quarter before 1 April is January to March", dl.quarter_before(date(2027, 4, 1)), (date(2027, 1, 1), date(2027, 3, 31)))
    notes = " ".join(dl.NOTES)
    check("it says holidays are not modelled, quarters are assumed, materiality is a person's and nothing is filed",
          all(t in notes for t in ("public holidays not modelled", "Calendar quarters assumed", "Materiality not assessed", "Nothing is filed")), True)

    print("\n=== Whose it is ===")
    agent = get_agent(KEY)
    check("the agent is registered, scheduled, and stops at a proposal whatever its tier",
          (agent is not None, agent.scheduled, agent.always_proposes, agent.expires_unraised), (True, True, True, True))
    check("it has a default schedule on business days", (schedules.default_for(KEY) or ("",))[0].endswith("1-5"), True)
    for decision in ("approve", "modify", "dismiss", "rollback", "revise"):
        check(f"{decision}: the portfolio team and compliance, nobody else",
              decision_rights.roles_for(KEY, decision), frozenset({UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE}))
    check("compliance is asked to decide it, an adviser is not",
          (decision_rights.queue_action(UserRole.COMPLIANCE, KEY), decision_rights.queue_action(UserRole.PORTFOLIO_TEAM, KEY),
           decision_rights.queue_action(UserRole.ADVISER, KEY)), ("decide", "decide", None))
    try:
        decision_rights.check(UserRole.ADVISER, KEY, "approve")
        check("an adviser is refused", "allowed", "refused")
    except decision_rights.DecisionForbidden as exc:
        check("an adviser is refused, and told who decides", "portfolio team or compliance" in str(exc), True)
    check("a finding of this control is never held back by a preference", KEY.value in decision_memory.NEVER_HELD, True)
    check("it never acts for itself", agent_runs.forced_to_proposal(KEY), True)
    check("only compliance records a filing", TOOLS["record_limit_report"].roles_required, {UserRole.COMPLIANCE})
    check("the monitor is not a book-moving agent", decision_rights.moves_the_book(KEY), False)


async def recs(w, status: str | None = "proposed") -> list[Recommendation]:
    q = select(Recommendation).where(Recommendation.firm_id == w.firm.id, Recommendation.agent_key == KEY)
    if status:
        q = q.where(Recommendation.status == status)
    return list((await w.s.execute(q.order_by(Recommendation.title))).scalars().all())


async def scan(w):
    out = await runtime.run_agent(w.s, firm=w.firm, agent_key=KEY, subject=Subject("firm", w.firm.id, w.firm.name), trigger="schedule")
    await w.s.flush()
    return out


async def monitor() -> None:
    w = await world()
    s, firm = w.s, w.firm
    over = await book(w, "Over", track="nz_dims")                       # 100% equity against a 40% limit
    await dims_papers(w, over, authority={"limits": {"equity": {"min": None, "max": 0.4}}})
    fine = await book(w, "Fine", track="nz_dims", equity=30000, bonds=70000)
    await dims_papers(w, fine, authority={"limits": {"equity": {"min": None, "max": 0.4}}})
    advice = await book(w, "Advice", track="nz_fap")
    s.add(AutonomyPolicy(firm_id=firm.id, agent_key=KEY, mandate_type=None, tier=AutonomyTier.TIER_2))
    await s.flush()

    print("\n=== A break is logged the day it is first seen, once ===")
    before = await ex(w, w.compliance).execute("read_limit_breaks", {})
    check("before the monitor runs, the read lists it as found and not yet logged",
          ([b["mandate"] for b in before["unlogged"]], before["breaks"]), (["Over mandate"], []))
    seen = await dl.observe(s, firm)
    check("the monitor logs one break: the mandate over its limit", seen, {"added": 1, "standing": 0, "cleared": 0})
    row = (await s.execute(select(DimsLimitBreak))).scalar_one()
    check("with today as the day the firm became aware", (row.mandate_id, row.term, row.first_seen_on, row.cleared_on), (over.mandate.id, "proportion:equity", w.today, None))
    check("a second look adds nothing and moves no date", (await dl.observe(s, firm), (await s.execute(select(func.count()).select_from(DimsLimitBreak))).scalar_one(),
                                                              row.first_seen_on), ({"added": 0, "standing": 1, "cleared": 0}, 1, w.today))

    print("\n=== The agent puts it to a person, with the date its days run to ===")
    await scan(w)
    found = await recs(w)
    check("one proposal, for the mandate in breach", [(r.subject_type, r.subject_label) for r in found], [("mandate", "Over mandate")])
    rec = found[0]
    by = dl.add_working_days(w.today, 5).isoformat()
    check("it names the 5 working days and the date they run to", (rec.payload["break_days"], rec.payload["correct_by"], by in rec.rationale), (5, by, True))
    check("and says nothing trades, nothing is filed, and holidays are not modelled",
          all(t in rec.rationale for t in ("Nothing trades and nothing is filed", "public holidays not modelled", "person's judgement")), True)
    check("the quarter's report is not asked of a firm that began after the quarter ended",
          (await dl.quarter(s, firm))["state"], "not_asked")
    await scan(w)
    check("a second run raises no second proposal", len(await recs(w)), 1)

    print("\n=== People decide it: approving adds a task and changes nothing else ===")
    await refused("an adviser cannot approve it", ex(w, w.adviser).preview_change("decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"}))
    done = await runtime.decide(s, firm=firm, recommendation=rec, action=HumanAction.APPROVE, actor_id=w.portfolio.id, actor_label=w.portfolio.email)
    task = (await s.execute(select(Task).where(Task.source == "dims_limit_monitor"))).scalar_one()
    check("the portfolio team's approval adds them a task, due when the working days end",
          (done.status, task.assigned_to, task.due_date.isoformat(), task.household_id), ("executed", w.portfolio.id, by, over.household.id))
    check("no order was placed and no filing recorded", ((await s.execute(select(func.count()).select_from(Order))).scalar_one(),
                                                        (await s.execute(select(func.count()).select_from(DimsLimitReport))).scalar_one(), row.reported_on), (0, 0, None))
    check("the authority was not changed", (await s.execute(select(func.count()).select_from(InvestmentAuthority).where(
        InvestmentAuthority.mandate_id == over.mandate.id))).scalar_one(), 1)
    undone = await runtime.rollback(s, firm=firm, recommendation=done, actor_id=w.compliance.id, actor_label=w.compliance.email)
    await s.refresh(task)
    check("rolling back takes the task off the list", (undone.status, str(task.status)), ("rolled_back", "dismissed"))

    print("\n=== Past its working days: reportable, and a person records the filing ===")
    row.first_seen_on = w.today - timedelta(days=14)
    await s.flush()
    view = await ex(w, w.portfolio).execute("read_limit_breaks", {})
    check("a break ten working days old is past its days and not on record as reported",
          ([(b["state"], b["working_days_left"]) for b in view["breaks"]], view["counts"]["report_due"]), ([("report_due", None)], 1))
    check("the read says what it cannot know", all(t in view["message"] for t in ("public holidays are not modelled", "person's judgement", "Nothing is filed")), True)
    await scan(w)
    rec2 = (await recs(w))[0]
    check("the proposal now says it has passed its days", (rec2.payload["report_due"], rec2.priority, "has passed its days" in rec2.rationale), (1, 1, True))
    filing = {"break_id": str(row.id), "filed_on": w.today.isoformat(), "reference": "FMA-LB-2026-0042"}
    await refused("the portfolio team does not record a filing", ex(w, w.portfolio).preview_change("record_limit_report", filing), "Compliance records")
    comp = ex(w, w.compliance)
    await refused("a filing needs its reference", comp.preview_change("record_limit_report", {**filing, "reference": ""}), "reference")
    await refused("a filing dated before the break was seen is refused", comp.preview_change(
        "record_limit_report", {**filing, "filed_on": (row.first_seen_on - timedelta(days=1)).isoformat()}), "before it was first seen")
    await refused("a break and a quarter together are refused", comp.preview_change("record_limit_report", {**filing, "quarter_end": "2026-09-30"}), "one of them")
    card = await comp.preview_change("record_limit_report", filing)
    check("the card shows the break and the filing, and writes nothing", ({r["label"] for r in card["rows"]} >= {"Mandate", "First seen", "Working days ran to", "Reference"},
                                                                         row.reported_on), (True, None))
    out = await comp.execute("record_limit_report", filing)
    await s.refresh(row)
    check("recorded, by compliance, with its reference", (row.reported_on, row.report_reference, row.reported_by, out["counts"]["reported"]),
          (w.today, "FMA-LB-2026-0042", w.compliance.email, 1))
    check("on the audit log", (await s.execute(select(func.count()).select_from(AuditEvent).where(AuditEvent.event_type == "dims_limit_report.recorded"))).scalar_one(), 1)
    await refused("the same break is not recorded as reported twice", comp.preview_change("record_limit_report", filing), "already recorded")
    await scan(w)
    check("once reported, the monitor stops raising it", await recs(w), [])

    print("\n=== A new authority does not restart the clock; a book back inside clears the break ===")
    first = row.first_seen_on
    await ex(w, w.portfolio).execute("record_investment_authority", {
        "mandate_id": str(over.mandate.id), "granted_on": w.today.isoformat(), "document": "New signed authority, client file",
        "investment_types": ["equity", "fixed_income"], "limits": {"equity": {"max": 0.5}}, "reason": "Client signed a new authority"})
    await dl.observe(s, firm)
    await s.refresh(row)
    check("the same break stands from the same day", ((await s.execute(select(func.count()).select_from(DimsLimitBreak))).scalar_one(), row.first_seen_on, row.cleared_on), (1, first, None))
    hold = (await s.execute(select(Holding).where(Holding.account_id == over.account.id))).scalars().first()
    hold.market_value, over.account.cash_balance = 30000, 70000
    await s.flush()
    check("when the book is back inside, the monitor marks the day", await dl.observe(s, firm), {"added": 0, "standing": 0, "cleared": 1})
    await s.refresh(row)
    check("and never trades to get it there", (row.cleared_on, (await s.execute(select(func.count()).select_from(Order))).scalar_one()), (w.today, 0))

    print("\n=== A break corrected in time closes its proposal ===")
    hold2 = (await s.execute(select(Holding).where(Holding.account_id == fine.account.id, Holding.instrument_id == fine.eq.id))).scalar_one()
    hold2.market_value = 90000
    await s.flush()
    await scan(w)
    check("a new break is raised for the other mandate", [r.subject_label for r in await recs(w)], ["Fine mandate"])
    hold2.market_value = 30000
    await s.flush()
    await scan(w)
    closed = await recs(w, None)
    check("corrected inside its days, the open proposal is closed as resolved", [r.status for r in closed if r.subject_label == "Fine mandate"], ["expired"])
    states = {b["mandate"]: b["state"] for b in (await dl.overview(s, firm))["breaks"]}
    check("and the log keeps both: one reported, one cleared in time", states, {"Over mandate": "reported", "Fine mandate": "cleared"})
    check("a mandate on the advice track is never read", [b for b in (await dl.overview(s, firm))["breaks"] if b["mandate"] == advice.mandate.name], [])

    print("\n=== The quarter's report ===")
    for a in (await s.execute(select(InvestmentAuthority))).scalars().all():
        a.created_at = datetime.combine(dl.quarter_before(w.today)[0], time(12), tzinfo=timezone.utc)
    await s.flush()
    q = await dl.quarter(s, firm)
    end = dl.quarter_before(w.today)[1]
    check("a firm with an authority on record before the quarter ended is asked for its report, due 10 working days after",
          (q["state"] in ("due", "overdue"), q["quarter_end"], q["due_on"]), (True, end.isoformat(), dl.add_working_days(end, 10).isoformat()))
    await scan(w)
    quarterly = [r for r in await recs(w) if r.payload.get("signal") == "dims_quarter_report"]
    check("the agent raises it once, for the firm", [(r.subject_type, r.subject_label) for r in quarterly], [("firm", f"Quarter to {end.isoformat()}")])
    check("naming its 10 working days, the assumed quarters, and that nothing is filed from here",
          all(t in quarterly[0].rationale for t in ("10 working days", "calendar quarters", "Nothing is filed")), True)
    done = await runtime.decide(s, firm=firm, recommendation=quarterly[0], action=HumanAction.APPROVE, actor_id=w.compliance.id, actor_label=w.compliance.email)
    check("compliance approving adds the task and files nothing", (done.status, (await s.execute(select(func.count()).select_from(DimsLimitReport))).scalar_one()), ("executed", 0))
    report = {"quarter_end": end.isoformat(), "filed_on": w.today.isoformat(), "reference": "FMA-QLB-2026-Q3"}
    await refused("a day that ends no quarter is refused", comp.preview_change("record_limit_report", {**report, "quarter_end": "2026-10-15"}), "31 March, 30 June")
    await refused("a filing dated inside the quarter is refused", comp.preview_change("record_limit_report", {**report, "filed_on": end.isoformat()}), "after the quarter ends")
    await comp.execute("record_limit_report", report)
    check("recorded, the quarter reads as filed", ((await dl.quarter(s, firm))["state"], (await dl.quarter(s, firm))["filed"]["reference"]), ("filed", "FMA-QLB-2026-Q3"))
    await refused("the same filing twice is refused", comp.preview_change("record_limit_report", report), "already on record")
    await scan(w)
    check("and the monitor raises no further report for it", [r for r in await recs(w) if r.payload.get("signal") == "dims_quarter_report"], [])
    await s.close()
    await w.db.dispose()


async def elsewhere() -> None:
    print("\n=== Not for a firm without a DIMS licence ===")
    for j, held in (("US", None), ("IN", None), ("NZ", ["nz_fap"])):
        o = await world(licences=held, jurisdiction=j)
        await book(o, "Other")
        out = await runtime.run_agent(o.s, firm=o.firm, agent_key=KEY, subject=Subject("firm", o.firm.id, o.firm.name), trigger="schedule")
        check(f"{j}: the monitor raises nothing and logs nothing", ((await o.s.execute(select(func.count()).select_from(Recommendation))).scalar_one(),
                                                                   (await o.s.execute(select(func.count()).select_from(DimsLimitBreak))).scalar_one(),
                                                                   str(out.status)), (0, 0, "completed"))
        read = await ex(o, o.compliance).execute("read_limit_breaks", {})
        check(f"{j}: the read says it does not apply", read["applies"], False)
        await o.s.close()
        await o.db.dispose()


async def main() -> int:
    pure()
    await monitor()
    await elsewhere()
    return finish()


if __name__ == "__main__":
    run(main)
