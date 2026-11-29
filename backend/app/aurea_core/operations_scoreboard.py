"""India's operations scoreboard (B-481, L200-4 India section 9): the ten operating measures, each with its numerator, its
denominator and the records behind them, worked out from what is on file when it is read. Reads only.

**Nothing is counted twice.** Each measure takes its figures from the module that owns the records and lists the records
they were counted over, so a pass or a miss can be traced to one:

  1  order straight-through     the transaction register (`txn_register`, B-466)
  2  rejection rate by cause    the same register
  3  NAV-correctness            each mutual fund order record against the cut-off rule (`mf_orders`, B-294, B-464), and the
                                root cause on any error opened on it (`error_register`, B-476)
  4  mandate and SIP health     mandate decisions and first debits as the onboarding scoreboard reads them
                                (`india_scoreboard.mandate_decisions`), later months' debit results, and the failure queue
                                (`sip_failures`, B-465)
  5  consent-campaign completion  each model-change campaign's members (`model_campaign`, B-437) and any close report
                                (`campaign_report`, B-480)
  6  match and aged breaks      the break queue and what each source's statements compared (`recon_queue`, B-470, B-472)
  7  corporate-action timeliness  `holder_actions.timeliness` (B-469)
  8  payout adherence           not assessed: payout tracking (B-473) is not built
  9  error count and cost       the error register and error account (`error_register`)
  10 incident readiness         playbooks, drills and the reporting clock (`incidents`, B-477)

A figure with nothing in its denominator reads "not assessed" and says what is missing, never nil and never a pass. An empty
register does not mean nothing happened. **No healthy-signal target is shown**: the document's illustrative levels are no
default, and the one line a firm records here, the age past which a break is aged, is shown as the firm's. Nothing here says
the firm meets any rule.

**Who reads what.** Each measure is read by those who may read its records, and is otherwise listed as left out, never shown
blank. An adviser reads their own households' records (`advisers.of_households`); the other roles the firm's. A client and
research read none of it.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import (advisers, blotter, campaign_report, error_register, firm_time, holder_actions, incidents,
                            india_scoreboard, markets, mf_orders, model_campaign as mc, recon_queue, reconciliation,
                            sip_failures, sip_mandates, txn_register)
from app.aurea_core.billing import account_owners
from app.core.security import UserRole
from app.models.graph import Household
from app.models.india_batch_a import DebitMandate
from app.models.india_money import MandateDebit
from app.models.portfolio import ModelPortfolio
from app.models.tenant import Firm
from app.models.trading import Order

NOT_ASSESSED = "not assessed"
NOT_INDIA = "The operations scoreboard is kept for an Indian firm."
READERS = frozenset({UserRole.OPERATIONS, UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE,
                     UserRole.BRANCH_LEADER, UserRole.ADMIN})
REFUSED_READ = ("The operations scoreboard is read by operations, advisers, paraplanners, the portfolio team, compliance, branch "
                "leaders and an administrator.")
NOTE = ("Worked out from what is on file. A figure with nothing to count is not assessed, which does not mean nothing happened. No "
        "target is shown: none is assumed. This does not say the firm meets any rule.")
PAYOUT_MISSING = ("No promised credit window, and no credit against one, is recorded: payout tracking is not built (B-473)")
# In the order records are listed. "linked" is a booked order an error names: it is in the denominator, and the miss it
# belongs to is the error, listed once.
RESULTS = {"miss": "Miss", "open": "Open", "linked": "In error", "pass": "Pass"}
CAMPAIGN_VIEW = "/studio/models?tab=campaigns"
SAID_NAMES = 5      # the most missed records the conversation's message names for one measure


class OperationsError(ValueError):
    """A reading that cannot be made, with the reason."""


def applies(firm: Firm | None) -> bool:
    return firm is not None and markets.code(firm.jurisdiction) == "IN"


# -- The reading ------------------------------------------------------------------------------------------------------

@dataclass
class Reading:
    """What every builder reads: the firm, its day, who is reading and the households the reading covers."""
    session: AsyncSession
    firm: Firm
    role: UserRole
    user_id: uuid.UUID | None
    today: date
    scope: set[str] | None          # an adviser's own households, as strings; None is the whole firm
    months: list[str]               # the register's own window, the latest first
    names: dict[str, str]           # household id -> name
    cache: dict = field(default_factory=dict)

    def covers(self, household_id) -> bool:
        return self.scope is None or (household_id is not None and str(household_id) in self.scope)

    def window_said(self) -> str:
        return f"{txn_register.month_said(self.months[-1])} to {txn_register.month_said(self.months[0])}"

    def may_open(self, view: str | None) -> str | None:
        """A measure links to a page only for someone whose menu has it."""
        from app.core.tools import OPEN_VIEWS

        if view is None or self.role == UserRole.ADMIN:
            return view
        pages = {route: roles for route, _, roles in OPEN_VIEWS.values()}
        return view if self.role in pages.get(view.split("?")[0], set()) else None


async def _reading(session: AsyncSession, firm: Firm, role: UserRole, user_id: uuid.UUID | None) -> Reading:
    homes = (await session.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()
    scope = None
    if role == UserRole.ADVISER:
        held = await advisers.of_households(session, firm.id)
        scope = {str(h.id) for h in homes if h.left_on is None and user_id is not None and held.get(h.id) == user_id}
    today = firm_time.today(firm)
    return Reading(session=session, firm=firm, role=role, user_id=user_id, today=today, scope=scope,
                   months=txn_register._months(today, txn_register.DEFAULT_MONTHS), names={str(h.id): h.name for h in homes})


# -- The shape of a figure, a record and a measure ----------------------------------------------------------------------

def _figure(key: str, label: str, numerator, denominator, *, of: tuple[str, str], rate=None, unit: str = "pct",
            missing: str | None = None) -> dict:
    """One numerator over one denominator, as the owning module counted them. Nothing in the denominator, or a stated reason,
    reads not assessed."""
    assessed = bool(denominator) and missing is None
    if not assessed:
        return {"key": key, "label": label, "assessed": False, "numerator": None, "denominator": None, "rate": None, "unit": unit,
                "said": NOT_ASSESSED, "missing": missing or f"Nothing on file to count under {of[1].lower()}"}
    if rate is None:
        scale = {"pct": 100, "per_hundred": 100, "per_ten_thousand": 10000}[unit]
        rate = round(scale * numerator / denominator, 1)
    shown = {"pct": f"{rate:g}%", "per_hundred": f"{rate:g} per hundred", "per_ten_thousand": f"{rate:g} per 10,000"}[unit]
    joined = "against" if unit == "per_ten_thousand" else "of"
    return {"key": key, "label": label, "assessed": True, "numerator": {"label": of[0], "value": numerator},
            "denominator": {"label": of[1], "value": denominator}, "rate": rate, "unit": unit,
            "said": f"{numerator} {joined} {denominator} ({shown})", "missing": None}


def _item(result: str, record: str, cells: list, counts: dict[str, tuple[int, int]], *, record_id=None, household_id=None,
          simulated: bool = False) -> dict:
    """One record behind a measure. `counts` is what it adds to each figure's numerator and denominator."""
    return {"result": result, "record": record, "record_id": str(record_id) if record_id else None,
            "household_id": str(household_id) if household_id else None, "cells": ["" if c is None else str(c) for c in cells],
            "counts": {k: [int(n), int(d)] for k, (n, d) in counts.items()}, "simulated": simulated}


def _measure(figures: list[dict], *, columns: list[str], items: list[dict], period: str, chips: list[str] | None = None,
             missing: list[str] | None = None, view: str | None = None) -> dict:
    return {"figures": figures, "columns": ["Result", "Record", *columns], "items": items, "period": period, "chips": chips or [],
            "missing": [*(f"{f['label']}: {f['missing']}" for f in figures if not f["assessed"]), *(missing or [])], "view": view}


def _client(book: Reading, household_id) -> str:
    return book.names.get(str(household_id), "No household") if household_id else "No household"


# -- 1 and 2: the transaction register --------------------------------------------------------------------------------

async def _register(book: Reading) -> tuple[list[dict], list[str]]:
    """The register's entries in the window and in scope, with what can be said about what is outside both rates."""
    if "register" not in book.cache:
        every = await txn_register.entries(book.session, book.firm, role=book.role)
        mine = [i for i in every if book.covers(i["household_id"]) and i["submitted_on"][:7] in book.months]
        covered = {i["order"]["order_id"] for i in every if i["order"]}
        unrecorded = 0
        for home in ([None] if book.scope is None else sorted(book.scope)):
            unrecorded += (await txn_register._unrecorded(book.session, book.firm, covered, set(book.months), home))["count"]
        notes = [f"{unrecorded} order(s) on the blotter with nothing recorded: in neither side"] if unrecorded else []
        book.cache["register"] = (mine, notes)
    return book.cache["register"]


def _reference(entry: dict) -> str:
    if entry["reference"]:
        return entry["reference"]
    confirmation = (entry["order"] or {}).get("confirmation")
    return f"Fund order record {confirmation or entry['order']['order_id'][:8]}"


async def order_stp(book: Reading) -> dict:
    items, notes = await _register(book)
    parts = [("all", "All transactions", items), ("orders", "Orders", [i for i in items if i["group"] == "order"]),
             ("service", "Service requests", [i for i in items if i["group"] == "service"])]
    figures = []
    for key, label, mine in parts:
        got = txn_register.figures(mine)
        figures.append(_figure(key, label, got["straight_through"], got["answered"], of=("Straight through", "Answered"),
                               rate=got["stp_pct"]))
    records = []
    for i in items:
        group = "orders" if i["group"] == "order" else "service"
        if i["straight_through"] is None:
            result, why = "open", f"Waiting {i['waiting_days']} d for an answer"
        elif i["straight_through"]:
            result, why = "pass", i["source_label"]
        else:
            reasons = [f"Rejected: {i['cause_label']}"] if i["state"] == "rejected" else []
            reasons += [f"Manual touch: {t['label']}" for t in i["touches"]]
            reasons += [f"Sent again after {i['resubmits']}"] if i["resubmits"] else []
            result, why = "miss", "; ".join(reasons)
        counted = (int(result == "pass"), int(result != "open"))
        records.append(_item(result, _reference(i), [i["kind_label"], i["household"] or "No household", i["submitted_on"], why],
                             {"all": counted, group: counted}, record_id=i["id"] or i["order"]["order_id"],
                             household_id=i["household_id"]))
    got = txn_register.figures(items)
    chips = [f"{got['touches']} manual touch(es) recorded", *notes]
    if got["from_fund_records"]:
        chips.append(f"{got['from_fund_records']} read from fund order records: only a recorded touch is counted")
    return _measure(figures, columns=["Transaction", "Client", "Sent", "Why"], items=records, period=book.window_said(),
                    chips=chips, view="/studio/trades")


async def rejection_rate(book: Reading) -> dict:
    items, notes = await _register(book)
    got, causes = txn_register.figures(items), txn_register.pareto(items)
    figures = [_figure("rejected", "Rejected", got["rejected"], got["submitted"], of=("Rejected", "Submitted"),
                       rate=got["rejects_per_hundred"], unit="per_hundred")]
    figures += [_figure(f"cause_{c['cause']}", c["label"], c["count"], got["submitted"], of=(c["label"], "Submitted"),
                        unit="per_hundred") for c in causes]
    records = []
    for i in items:
        result = {"rejected": "miss", "confirmed": "pass", "waiting": "open"}[i["state"]]
        counts = {"rejected": (int(result == "miss"), 1),
                  **{f"cause_{c['cause']}": (int(result == "miss" and i["cause"] == c["cause"]), 1) for c in causes}}
        again = f"Sent again as {i['resubmitted_as']}" if i["resubmitted_as"] else "Not sent again" if result == "miss" else ""
        records.append(_item(result, _reference(i), [
            i["kind_label"], i["household"] or "No household", i["submitted_on"], i["cause_label"] or i["state_label"],
            "; ".join(x for x in (i["reason"], again) if x), i["answer_document"]], counts,
            record_id=i["id"] or i["order"]["order_id"], household_id=i["household_id"]))
    chips = [*notes, *([f"{got['waiting']} waiting for an answer, counted as submitted"] if got["waiting"] else [])]
    return _measure(figures, columns=["Transaction", "Client", "Sent", "Cause or state", "Words and what followed", "Answer filed"],
                    items=records, period=book.window_said(), chips=chips, view="/studio/trades")


# -- 3: NAV correctness -------------------------------------------------------------------------------------------------

async def _order_errors(book: Reading) -> dict[str, list[tuple[str, str | None]]]:
    """Each order's errors on the register, with the root cause on file: only for a role that reads the register."""
    out: dict[str, list[tuple[str, str | None]]] = {}
    for row, steps in await error_register._rows(book.session, book.firm.id):
        if error_register.status_of(steps) == "not_an_error":
            continue
        cause = error_register.root_cause_of(steps)
        label = error_register.ROOT_CAUSES.get(cause.root_cause, cause.root_cause) if cause else None
        linked = {str(s.order_id) for s in error_register.standing(steps) if s.kind == "order" and s.order_id}
        if row.source_kind == "nav_break" and row.source_id:
            linked.add(str(row.source_id))
        for order_id in linked:
            out.setdefault(order_id, []).append((row.reference, label))
    return out


async def nav_correctness(book: Reading) -> dict:
    view = await mf_orders.overview(book.session, book.firm)
    rows = [r for r in view["orders"] if book.covers(r["household_id"]) and r["order_on"][:7] in book.months]
    reads_errors = book.role in error_register.READERS
    linked = await _order_errors(book) if reads_errors else {}
    ids = [uuid.UUID(r["order_id"]) for r in rows]
    orders = {str(o.id): o for o in (await book.session.execute(select(Order).where(
        Order.firm_id == book.firm.id, Order.id.in_(ids or [uuid.uuid4()])))).scalars().all()}
    records = []
    compared = differs = caused = 0
    for r in rows:
        order = orders[r["order_id"]]
        reference = blotter.confirmation(order, firm_time.today(book.firm, order.created_at))
        errors = linked.get(r["order_id"], [])
        counts: dict = {}
        if r["state"] == "not_assessed":
            result, why = "open", f"Not assessed: needs {r['needs']}"
        else:
            compared += 1
            wrong = r["state"] == "differs"
            differs += wrong
            gap = r["gap_days"]
            result, why = (("miss", f"{abs(gap)} day(s) {'later' if gap > 0 else 'earlier'} than the rule gives") if wrong
                           else ("pass", ""))
            counts["differs"] = (int(wrong), 1)
            if wrong and reads_errors:
                has = any(cause for _, cause in errors)
                caused += has
                counts["root_caused"] = (int(has), 1)
                why += "; " + ("; ".join(f"{ref}: {cause or 'no root cause yet'}" for ref, cause in errors) if errors
                               else "no error opened")
        records.append(_item(result, reference, [r["symbol"], r["household"] or "No household", r["rail_label"], r["order_on"],
                                                 r["expected_nav_date"] or NOT_ASSESSED, r["nav_date"], why],
                             counts, record_id=r["order_id"], household_id=r["household_id"]))
    figures = [_figure("differs", "NAV day differs from the rule", differs, compared, of=("Differs", "Orders compared"),
                       missing=None if compared else "No fund order has a rail record that the cut-off rule can be worked on")]
    chips = [view["calendar"]["chip"]] if view.get("calendar") else []
    if reads_errors:
        figures.append(_figure("root_caused", "Incidents with a root cause on file", caused, differs,
                               of=("Root cause on file", "Incidents"),
                               missing=None if differs else "No NAV-day incident on record to root-cause"))
    else:
        chips.append("Root causes are on the error register, which your role does not read")
    without = [r for r in view["without_rail"] if book.covers(r["household_id"])]
    if without:
        chips.append(f"{len(without)} fund order(s) with no rail recorded: not measured")
    return _measure(figures, columns=["Scheme", "Client", "Rail", "Ordered", "Rule's NAV day", "Allotted", "Cause"], items=records,
                    period=book.window_said(), chips=chips, view="/studio/trades")


# -- 4: mandates and SIPs -------------------------------------------------------------------------------------------------

async def mandate_health(book: Reading) -> dict:
    s, firm = book.session, book.firm
    owners = await account_owners(s, firm.id)

    def home(account_id) -> str | None:
        return (owners.get(account_id) or {}).get("household_id")

    def account(account_id) -> str:
        return (owners.get(account_id) or {}).get("account") or ""

    every = await india_scoreboard._rows(s, DebitMandate, firm.id)
    debits = await india_scoreboard._rows(s, MandateDebit, firm.id)
    records: list[dict] = []
    tally = {k: [0, 0] for k in ("registration", "first_debit", "later_debit")}

    def count(key: str, passed: bool) -> tuple[int, int]:
        tally[key][0] += passed
        tally[key][1] += 1
        return int(passed), 1

    pending = unpresented = 0
    for row, outcome, debit in india_scoreboard.mandate_decisions(every, debits, book.today):
        hid = home(row.account_id)
        if not book.covers(hid):
            continue
        what = f"{sip_mandates.TYPES.get(row.mandate_type, row.mandate_type)} registration"
        if outcome == "pending":
            pending += 1
            records.append(_item("open", f"Mandate {row.reference}", [_client(book, hid), account(row.account_id), what,
                                                                      "Requested, not decided"], {}, record_id=row.id, household_id=hid))
            continue
        ok = outcome == "registered"
        records.append(_item("pass" if ok else "miss", f"Mandate {row.reference}",
                             [_client(book, hid), account(row.account_id), what, "Registered" if ok else row.reason or "Failed"],
                             {"registration": count("registration", ok)}, record_id=row.id, household_id=hid))
        if not ok:
            continue
        if debit is None:
            unpresented += 1
            continue
        confirmed = debit.outcome == "confirmed"
        records.append(_item("pass" if confirmed else "miss", f"First debit, mandate {row.reference}",
                             [_client(book, hid), account(row.account_id), f"Debit of {debit.debited_on.isoformat()}",
                              "Confirmed" if confirmed else debit.reason or "Failed"],
                             {"first_debit": count("first_debit", confirmed)}, record_id=debit.id, household_id=hid))
    months: dict[tuple, list] = {}
    for d in debits:
        if d.instalment_month and book.covers(home(d.account_id)):
            months.setdefault((d.account_id, d.sip_id, d.reference, d.instalment_month), []).append(d)
    for (account_id, _sip, reference, month), rows in months.items():
        failed = [d for d in rows if d.outcome == "failed"]
        hid = home(account_id)
        detail = "Confirmed"
        if failed:
            detail = (failed[-1].reason or "Failed") + ("; later confirmed" if any(d.outcome == "confirmed" for d in rows) else "")
        records.append(_item("miss" if failed else "pass", f"Debit for {sip_failures.month_said(month)}, mandate {reference}",
                             [_client(book, hid), account(account_id), "Later month's debit", detail],
                             {"later_debit": count("later_debit", not failed)}, record_id=rows[-1].id, household_id=hid))

    queue = [f for f in (await sip_failures.view(s, firm))["failures"] if book.covers(f["household_id"])]
    lost = sip_failures.summary(queue)
    chased = 0
    for f in queue:
        counts = {"recovered": (int(f["state"] == "recovered"), 1)}
        followed = f["task"] is not None or f["follow_up"] is not None
        if f["state"] == "open":
            chased += followed
            counts["chased"] = (int(followed), 1)
        if f["state"] == "recovered":
            result, detail = "pass", f"Recovered after {f['days_to_recover']} d: {f['recovered_by']}"
        elif f["state"] == "open":
            result = "open" if followed else "miss"
            told = [f"task {f['task']}" if f["task"] else "", f"done: {f['follow_up']['done']}" if f["follow_up"] else ""]
            detail = f"Open {f['age_days']} d; " + ("; ".join(t for t in told if t) if followed else "no task and nothing recorded")
        else:
            result, detail = "miss", f"{f['state_label']}, not recovered"
        records.append(_item(result, f["title"], [f["household"] or "No household", f["account"], f"{f['label']}: {f['cause_label']}",
                                                  detail], counts, record_id=f["key"], household_id=f["household_id"]))
    figures = [
        _figure("registration", "Registration success", *tally["registration"], of=("Registered", "Registrations decided")),
        _figure("first_debit", "First-debit success", *tally["first_debit"], of=("Confirmed", "First debits recorded")),
        _figure("later_debit", "Later debits with no bounce", *tally["later_debit"], of=("Never bounced", "Months with a result")),
        _figure("recovered", "Failures recovered", lost["recovered"], lost["total"], of=("Recovered", "Failures on file")),
        _figure("chased", "Open failures with a task or a note", chased, lost["open"], of=("Followed up", "Open failures"),
                missing=None if lost["open"] else "No failure is open"),
    ]
    median = lost["median_days_to_recover"]
    chips = [f"Median recovery {median:g} day(s)" if median is not None else "Recovery time not assessed"]
    if pending:
        chips.append(f"{pending} registration(s) requested and not decided")
    if unpresented:
        chips.append(f"{unpresented} registered with no first debit recorded")
    chips.append("Debit results are what a person recorded: no bank or UPI feed")
    return _measure(figures, columns=["Client", "Account", "What", "Detail"], items=records, period="All on file", chips=chips,
                    view="/studio/money-in")


# -- 5: consent campaigns -------------------------------------------------------------------------------------------------

async def campaign_completion(book: Reading) -> dict:
    s, firm = book.session, book.firm
    rows = await mc._campaigns(s, firm.id)
    facts = await mc._facts(s, firm.id) if rows else None
    models = dict((await s.execute(select(ModelPortfolio.id, ModelPortfolio.name).where(ModelPortfolio.firm_id == firm.id))).all())
    records, chips = [], []
    consent, whole = [0, 0], [0, 0]
    simulated = outside = 0
    for campaign in rows:
        mine = [m for m in await mc.members(s, firm, campaign, facts) if book.covers(m["household_id"])]
        if not mine:
            continue
        name = f"{models.get(campaign.model_id, 'Model')} {campaign.version_label}"
        got = mc.figures(mine)
        consent = [consent[0] + got["consent"]["executed"], consent[1] + got["consent"]["of"]]
        whole = [whole[0] + got["completion"]["executed"], whole[1] + got["completion"]["of"]]
        open_ = book.today <= campaign.window_end
        ends = campaign.window_end.isoformat()
        done = await mc.closed(s, campaign)
        if done is not None:
            report = campaign_report.scoped(done, facts.advisers, role=book.role, user_id=book.user_id)
            share = report["by_assets"]["rate_pct"]
            chips.append(f"{name}: closed {done.closed_on.isoformat()}, "
                         + (f"{share:g}% by assets" if share is not None else "completion by assets not assessed"))
        else:
            chips.append(f"{name}: window open to {ends}" if open_ else f"{name}: window ended {ends}, not closed")
        for m in mine:
            if m["state"] not in mc.PROPOSED_STATES:
                outside += 1
                continue
            result = "pass" if m["in_window"] else "open" if open_ and m["state"] in mc.UNFINISHED else "miss"
            standing = m["state_label"] + ("" if m["state"] != "executed" or m["in_window"] else " after the window")
            if m["simulated"]:
                standing += " (simulated answer)"
                simulated += 1
            if m["settlement_breaks"]:
                standing += " (settlement break)"
            counts = {"completion": (int(m["in_window"]), 1)}
            if m["needs_consent"]:
                counts["consented"] = (int(m["in_window"]), 1)
            records.append(_item(result, f"{m['mandate']}, proposal {str(m['recommendation_id'])[:8]}",
                                 [m["client"], name, standing, ends, m["adviser"]], counts, record_id=m["recommendation_id"],
                                 household_id=m["household_id"], simulated=m["simulated"]))
    none = None if records else "No model-change campaign with a proposal is on record"
    figures = [_figure("consented", "Consented and executed in the window", *consent,
                       of=("Executed in the window", "Instructions needing consent"),
                       missing=none or (None if consent[1] else "No campaign instruction needed a client's consent")),
               _figure("completion", "Executed in the window", *whole, of=("Executed in the window", "Proposed"), missing=none)]
    if outside:
        chips.append(f"{outside} follower(s) with no proposal: outside both rates")
    if simulated:
        chips.append(f"{simulated} simulated answer(s): demonstration only")
    return _measure(figures, columns=["Client", "Campaign", "Where it stands", "Window ends", "Adviser"], items=records,
                    period="Every campaign on record", chips=chips, view=CAMPAIGN_VIEW)


# -- 6: reconciliation ---------------------------------------------------------------------------------------------------

async def match_and_breaks(book: Reading) -> dict:
    s, firm = book.session, book.firm
    queue = await recon_queue.queue(s, firm)
    ground = await recon_queue._Ground().read(s, firm)
    start = book.today - timedelta(days=reconciliation.STATEMENT_FRESH_DAYS)
    records: list[dict] = []
    holdings: dict[tuple, dict] = {}
    for source in sorted(ground.sources.values(), key=lambda x: x["label"].casefold()):
        cover = recon_queue._cover(ground, source, start, book.today)
        for m in cover["custodian_matches"]:
            if not m["compared"]:
                continue
            who = ground.who(m["account_id"])
            records.append(_item("pass" if m["matched"] == m["compared"] else "miss",
                                 f"Statement of {m['as_of']}, {who['account']}",
                                 [who["household"] or "No household", source["label"],
                                  f"{m['matched']} of {m['compared']} holding(s) matched", m["document"]],
                                 {"match": (m["matched"], m["compared"])}, record_id=m["statement_id"],
                                 household_id=who["household_id"]))
        for (account_id, holding), matched in cover["items"].items():
            got = holdings.setdefault((account_id, holding), {"matched": True, "sources": [], "documents": []})
            got["matched"] = got["matched"] and bool(matched)
            got["sources"].append(source["label"])
            got["documents"] += [u["document"] for u in cover["units"]
                                 if u["account_id"] == str(account_id) and u["state"] == "covered" and u["document"]]
    for (account_id, holding), got in sorted(holdings.items(), key=lambda kv: (str(kv[0][0]), kv[0][1])):
        who = ground.who(account_id)
        records.append(_item("pass" if got["matched"] else "miss", f"{holding}, {who['account']}",
                             [who["household"] or "No household", "; ".join(dict.fromkeys(got["sources"])),
                              "Matched" if got["matched"] else "Differs", "; ".join(dict.fromkeys(got["documents"]))],
                             {"match": (int(got["matched"]), 1)}, household_id=who["household_id"]))
    line = recon_queue.aged_line(firm)
    documented = of = 0
    for b in sorted((ground.break_view(b) for b in ground.standing), key=lambda b: (-b["age_days"], b["id"])):
        counted = b["aged"] is not False
        if counted:
            of += 1
            documented += b["documented"]
        result = "open" if not counted else "pass" if b["documented"] else "miss"
        if b["documented"]:
            status = f"Documented: {b['note']}"
        else:
            status = recon_queue.WHY_NOT[b["why_not"]].capitalize() if counted else "Not yet aged"
        records.append(_item(result, f"Break {b['symbol'] or 'Cash'}, {b['account']}",
                             [b["household"] or "No household", "; ".join(b["sources"]),
                              f"{b['age_days']} d old; {status}", b["owner"] or "No owner"],
                             {"aged": (int(b["documented"]), 1)} if counted else {}, record_id=b["id"], household_id=b["household_id"]))
    got = queue["match"]
    label = "Aged breaks with a documented status" if line is not None else "Standing breaks with a documented status"
    figures = [
        _figure("match", "Holdings matched", got["matched"], got["compared"], of=("Matched", "Holdings compared"),
                missing=None if got["compared"] else f"No statement of the last {got['fresh_within_days']} days has compared a holding"),
        _figure("aged", label, documented, of, of=("Documented", "Aged breaks" if line is not None else "Standing breaks"),
                missing=None if of else "No aged break is standing" if line is not None else "No break is standing"),
    ]
    chips = [f"Firm's line: aged after {line} day(s)" if line is not None else
             "No age past which a break is aged is recorded: every standing break needs a status"]
    chips += [f"{b['label']}: {b['count']}" for b in queue["by_band"] if b["count"]]
    for src in queue["sources"]:
        c = src["certificate"]
        chips.append(f"{src['label']}: {src['matched']} of {src['compared']} matched; "
                     + (f"{c['reference']} ({c['coverage']}) to {c['period_end']}" if c else "no certificate"))
    since = queue["reviews"]["days_since"]
    chips.append(f"Aged-break review {since} day(s) ago" if since is not None else "No aged-break review on record")
    missing = []
    if queue["accounts_without_statement"]:
        missing.append(f"{queue['accounts_without_statement']} account(s) have no statement on file")
    uncovered = sum(src["units"] - src["units_compared"] for src in queue["sources"])
    if uncovered:
        missing.append(f"{uncovered} account, folio or demat unit(s) with no current statement")
    return _measure(figures, columns=["Client", "Source", "State", "Document or owner"], items=records,
                    period=f"Statements of the last {got['fresh_within_days']} days; breaks standing today", chips=chips,
                    missing=missing, view="/studio/reconciliation")


# -- 7: corporate actions -------------------------------------------------------------------------------------------------

async def corporate_timeliness(book: Reading) -> dict:
    got = await holder_actions.timeliness(book.session, book.firm, book.scope, listed=True)
    e, v = got["elections"], got["verification"]
    records = []
    for h in e["holders"]:
        ok = h["surfaced"] and h["elected"]
        records.append(_item("pass" if ok else "miss", f"{h['symbol']} {h['event']}, {h['account']}",
                             [h["client"], "Election", h["deadline"],
                              "Task before the deadline and election recorded by it" if ok else "; ".join(h["missed"])],
                             {"surfaced": (int(h["surfaced"]), 1), "elected": (int(h["elected"]), 1)},
                             record_id=h["entitlement_id"] or h["corporate_action_id"], household_id=h["household_id"]))
    for p in v["postings"]:
        result = {"verified": "pass", "claim": "miss", "waiting": "open"}[p["state"]]
        detail = {"verified": "Verified against the statement", "claim": f"Claim open: {p['claim']}",
                  "waiting": "Posted, not verified"}[p["state"]]
        records.append(_item(result, f"{p['symbol']} {p['event']}, {p['account']}", [p["client"], "Posting", p["posted_on"], detail],
                             {"verified": (int(p["state"] == "verified"), 1)}, record_id=p["entitlement_id"],
                             household_id=p["household_id"]))
    none_due = None if e["due"] else "No election deadline has passed for a direct holder"
    figures = [
        _figure("surfaced", "Put to an adviser before the deadline", e["surfaced"], e["due"], of=("Task in time", "Deadlines passed"),
                missing=none_due),
        _figure("elected", "Election recorded by the deadline", e["elected"], e["due"], of=("Recorded in time", "Deadlines passed"),
                missing=none_due),
        _figure("verified", "Postings verified", v["verified"], v["posted"], of=("Verified", "Posted"),
                missing=None if v["posted"] else "No entitlement of a direct holder is posted"),
    ]
    chips = ["A deadline still ahead is not counted"]
    if e["events_without_deadline"]:
        chips.append(f"{e['events_without_deadline']} event(s) with no deadline on file: not measured")
    return _measure(figures, columns=["Client", "What", "Day", "Detail"], items=records, period="All on file", chips=chips,
                    view="/studio/corporate-actions")


# -- 8: payouts -------------------------------------------------------------------------------------------------------------

async def payout_adherence(book: Reading) -> dict:
    figures = [_figure("within_window", "Credited within the promised window", 0, 0, of=("In the window", "Payouts promised"),
                       missing=PAYOUT_MISSING)]
    return _measure(figures, columns=[], items=[], period="Not measured")


# -- 9: errors --------------------------------------------------------------------------------------------------------------

async def error_count_and_cost(book: Reading) -> dict:
    s, firm = book.session, book.firm
    view = await error_register.overview(s, firm)
    rate, account = view["rate"], view["account"]
    since = date.fromisoformat(rate["since"])
    counted = {r.reference for r, _ in error_register.counted(await error_register._rows(s, firm.id), since, book.today)}
    money = lambda v: markets.money(v, firm.base_currency, dp=2)  # noqa: E731
    records, in_error = [], {}
    costed = caused = repeating = 0
    for e in view["errors"]:
        if e["reference"] not in counted:
            continue
        cost, cause = e["cost"], e["root_cause"]
        priced = cost["state"] == "recorded"
        costed += priced
        counts = {"rate": (1, 0), "costed": (int(priced), 1)}
        if cause:
            caused += 1
            repeating += e["repeat"]
            counts["repeat"] = (int(e["repeat"]), 1)
        for o in e["orders"]:
            if o["role"] == "in_error":
                in_error.setdefault(o["order_id"], []).append(e["reference"])
        paid = (f"Net {money(cost['net'])} from {', '.join(dict.fromkeys(line['document'] for line in cost['lines']))}"
                if priced else "Cost not assessed")
        records.append(_item("miss", e["reference"], [e["class_label"], e["household"] or "No household",
                                                      e["occurred_on"] or f"found {e['found_on']}",
                                                      cause["label"] if cause else "No root cause yet", paid, e["status_label"]],
                             counts, record_id=e["id"], household_id=e["household_id"]))
    owners = await account_owners(s, firm.id)
    for row in await error_register.booked_orders(s, firm, since, book.today):
        day = firm_time.today(firm, row.created_at)
        linked = in_error.get(str(row.id), [])
        owner = owners.get(row.account_id) or {}
        records.append(_item("linked" if linked else "pass", blotter.confirmation(row, day),
                             ["Booked order", owner.get("household") or "No household", day.isoformat(),
                              f"In error on {', '.join(linked)}" if linked else "No error linked", "", ""],
                             {"rate": (0, 1)}, record_id=row.id, household_id=owner.get("household_id")))
    figures = [
        _figure("rate", "Errors per ten thousand booked orders", rate["errors"], rate["booked_orders"], of=("Errors", "Booked orders"),
                rate=rate["per_ten_thousand"], unit="per_ten_thousand",
                missing=None if rate["state"] == "assessed" else rate["why"].capitalize()),
        _figure("costed", "Errors with a documented cost", costed, rate["errors"], of=("Cost documented", "Errors"),
                missing=None if rate["errors"] else "No error on the register in the window"),
        _figure("repeat", "Errors sharing a root cause", repeating, caused, of=("Root cause repeats", "With a root cause"),
                missing=None if caused else "No error in the window has a root cause on file"),
    ]
    chips = [f"Error account, all on file: net {money(account['net'])} from {account['errors_with_cost']} error(s); "
             f"{account['errors_not_assessed']} not assessed" if account["net"] is not None else
             "Error account: not assessed, no amount from a document is recorded"]
    chips += [f"Repeats: {r['label']} on {', '.join(r['references'])}" for r in view["repeats"]]
    return _measure(figures, columns=["Class", "Client", "Day", "Root cause or link", "Cost", "Status"], items=records,
                    period=f"{rate['days']} days to {book.today.isoformat()}", chips=chips, view="/studio/errors")


# -- 10: incidents -----------------------------------------------------------------------------------------------------------

async def incident_readiness(book: Reading) -> dict:
    view = await incidents.overview(book.session, book.firm)
    keys = (("in_date", "Playbooks within their review date"), ("drilled", "Standing playbook version drilled"),
            ("passed", "Drills passed"), ("clock", "Reported within the clock"))
    if not view["applies"]:
        figures = [_figure(k, label, 0, 0, of=(label, "Records"), missing=view["message"]) for k, label in keys]
        return _measure(figures, columns=[], items=[], period="Not measured", view="/studio/incidents")
    on_file = [p for p in view["playbooks"] if p["version"]]
    drills = view["drills"]
    records = []
    in_date = drilled = 0
    for p in on_file:
        current, tested = p["state"] != "overdue", p["tested"] == "current_version"
        in_date += current
        drilled += tested
        review = f"review {'overdue since' if not current else 'due'} {p['next_review_on']}"
        records.append(_item("pass" if current and tested else "miss", f"{p['label']} playbook v{p['version']}",
                             ["Playbook", p["approved_on"], f"{review}; {p['tested_label'].lower()}", p["document"]],
                             {"in_date": (int(current), 1), "drilled": (int(tested), 1)}, record_id=p["kind"]))
    for d in drills:
        records.append(_item("pass" if d["result"] == "passed" else "miss", f"Drill of {d['held_on']}: {d['label']} v{d['version']}",
                             ["Drill", d["held_on"], d["result_label"] + (f": {d['findings']}" if d["findings"] else "")
                              + ("; clock rehearsed" if d["clock_rehearsed"] else ""), d["document"]],
                             {"passed": (int(d["result"] == "passed"), 1)}))
    for i in view["incidents"]:
        clock = i["clock"]
        if not clock["applies"]:
            continue
        state = clock["state"]
        result = "open" if state == "running" else "pass" if state == "in_time" else "miss"
        said_ = f"{clock['label']}, due {clock['due_said']}" + (f", reported {clock['reported_said']}" if clock["reported_said"] else "")
        records.append(_item(result, i["reference"], [i["category_label"], i["noticed_said"], said_, ""],
                             {} if state == "running" else {"clock": (int(state == "in_time"), 1)}, record_id=i["id"]))
    k = view["clocks"]
    decided = k["in_time"] + k["late"] + k["past_due"]
    no_book = None if on_file else "No playbook version is on file"
    figures = [
        _figure(*keys[0], in_date, len(on_file), of=("In date", "Playbooks on file"), missing=no_book),
        _figure(*keys[1], drilled, len(on_file), of=("Drilled", "Playbooks on file"), missing=no_book),
        _figure(*keys[2], sum(1 for d in drills if d["result"] == "passed"), len(drills), of=("Passed", "Drills recorded"),
                missing=None if drills else "No drill is recorded"),
        _figure(*keys[3], k["in_time"], decided, of=("In time", "Clocks due or reported"),
                missing=None if decided else "No cyber incident on file has a clock that has been reported or has passed"),
    ]
    figure = view["law"][0]
    rehearsed = view["readiness"]["clock_rehearsed_on"]
    chips = [f"CERT-In clock {figure['value']:g} hours: assumed",
             f"Clock last rehearsed {rehearsed}" if rehearsed else "No drill records the clock rehearsed"]
    if k["running"]:
        chips.append(f"{k['running']} clock(s) running")
    if k["not_classified"]:
        chips.append(f"{k['not_classified']} incident(s) not classified: no clock")
    absent = [p["label"] for p in view["playbooks"] if not p["version"]]
    missing = [f"No playbook on file for: {', '.join(absent)}"] if absent and on_file else []
    return _measure(figures, columns=["What", "Day", "State", "Document"], items=records, period="All on file", chips=chips,
                    missing=missing, view="/studio/incidents")


# -- The catalogue ------------------------------------------------------------------------------------------------------------

def _of_tool(key: str) -> Callable[[], frozenset]:
    """Who the conversation's own read tool admits, so this and it cannot drift apart."""
    def readers() -> frozenset:
        from app.core.tools import TOOLS

        return frozenset(TOOLS[key].roles_required)

    return readers


@dataclass(frozen=True)
class Spec:
    key: str
    label: str
    definition: str
    who: Callable[[], frozenset]
    build: Callable[[Reading], Awaitable[dict]]

    @property
    def readers(self) -> frozenset:
        return frozenset(self.who()) & READERS


# The document's catalogue, in its order.
METRICS: tuple[Spec, ...] = (
    Spec("order_stp", "Order straight-through rate",
         "Transactions confirmed with no recorded manual touch and not sent again, out of those answered",
         lambda: txn_register.READERS, order_stp),
    Spec("rejections", "Rejection rate by cause", "Registrar and rail rejects per hundred transactions submitted, by cause",
         lambda: txn_register.READERS, rejection_rate),
    Spec("nav_correctness", "NAV-correctness incidents",
         "Fund orders allotted another NAV day than the cut-off and realisation rule gives, and those root-caused",
         _of_tool("read_mf_orders"), nav_correctness),
    Spec("mandate_sip", "Mandate and SIP health", "Registration success, debit success, and failures followed up and recovered",
         _of_tool("read_sip_failures"), mandate_health),
    Spec("campaign_completion", "Consent-campaign completion", "Model-change instructions consented and executed in their window",
         lambda: mc.READERS, campaign_completion),
    Spec("recon", "Reconciliation match and aged breaks",
         "Holdings matched against statements, and aged breaks with a documented status", lambda: recon_queue.READERS,
         match_and_breaks),
    Spec("corporate_actions", "Corporate-action timeliness",
         "Elections surfaced and recorded before their deadlines, and postings verified", _of_tool("read_corporate_actions"),
         corporate_timeliness),
    Spec("payouts", "Payout SLA adherence", "Redemption and withdrawal credits within their promised windows", lambda: READERS,
         payout_adherence),
    Spec("errors", "Error count and cost", "Errors per ten thousand booked orders, and the error account",
         lambda: error_register.READERS, error_count_and_cost),
    Spec("incident_readiness", "Incident readiness", "Playbook currency, drill results and the reporting clock",
         lambda: incidents.READERS, incident_readiness),
)


async def view(session: AsyncSession, firm: Firm, *, role: UserRole | str | None, user_id: uuid.UUID | None) -> dict:
    """The ten measures as this person may read them. Reads only."""
    if role is None or str(role) not in READERS:
        raise OperationsError(REFUSED_READ)
    role = UserRole(str(role))
    if not applies(firm):
        return {"applies": False, "metrics": [], "message": NOT_INDIA}
    book = await _reading(session, firm, role, user_id)
    metrics, left_out = [], []
    for spec in METRICS:
        if role not in spec.readers:
            left_out.append(spec.label)
            continue
        got = await spec.build(book)
        order = list(RESULTS)
        got["items"].sort(key=lambda i: order.index(i["result"]))
        metrics.append({"key": spec.key, "label": spec.label, "definition": spec.definition,
                        "assessed": any(f["assessed"] for f in got["figures"]), **got,
                        "rows": [[RESULTS[i["result"]], i["record"], *i["cells"]] for i in got["items"]],
                        "misses": sum(1 for i in got["items"] if i["result"] == "miss"),
                        "view": book.may_open(got["view"])})
    return {"applies": True, "as_of": book.today.isoformat(), "scope": "firm" if book.scope is None else "yours",
            "households": None if book.scope is None else len(book.scope), "metrics": metrics,
            "assessed": sum(1 for m in metrics if m["assessed"]), "left_out": left_out, "note": NOTE}


def said(result: dict) -> str:
    """The measures in a few lines for the conversation: each figure, the records missed, and what is not assessed."""
    scope = f"your {result['households']} household(s)" if result["scope"] == "yours" else "the firm"
    parts = [f"Operations scoreboard, {scope}, as of {result['as_of']}."]
    for m in result["metrics"]:
        got = [f"{f['label']} {f['said']}" for f in m["figures"] if f["assessed"]]
        if got:
            parts.append(f"{m['label']} ({m['period']}): {'; '.join(got)}.")
            gaps = [f["label"] for f in m["figures"] if not f["assessed"]]
            if gaps:
                parts.append(f"Not assessed there: {', '.join(gaps)}.")
        else:
            parts.append(f"{m['label']}: not assessed. {'; '.join(dict.fromkeys(f['missing'] for f in m['figures']))}.")
        names = [i["record"] for i in m["items"] if i["result"] == "miss"]
        if names:
            parts.append(f"Missed: {', '.join(names[:SAID_NAMES])}"
                         + (f" and {len(names) - SAID_NAMES} more" if len(names) > SAID_NAMES else "") + ".")
    if result["left_out"]:
        parts.append(f"Not read by your role: {', '.join(result['left_out'])}.")
    parts.append("No target is recorded for these measures, so none is judged met or missed against one.")
    return " ".join(parts)
