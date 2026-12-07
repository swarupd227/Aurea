"""India's compliance scoreboard (B-574, L200-7 India section 9): the nine measures of the document's catalogue, each with its
numerator, its denominator and the records behind them, worked out from what is on file when it is read. Reads only.

**Each measure is its owner's figure.** Nothing is recorded here and nothing is counted another way than the register does:

  1  change-tracking currency   `regulatory_changes` (B-560): changes read, and procedure updates recorded
  2  artefact coverage          `compliance_program` (B-559): obligations a module evidences, and evidence standing
  3  audit readiness            `audit_findings` (B-561) beside the fee recalculation (`fee_review`) and the advice file
                                sample (`advice_practice`): both done by the day each recorded annual audit opened
  4  advertisement compliance   `ad_library` (B-565): places recorded as live, and approvals past their day
  5  complaint performance      `complaints` (B-567), with the monthly complaint data on `compliance_calendar`
  6  segregation integrity      `capacity_register` (B-557) and `segregation_control` (B-558)
  7  EUIN and ARN hygiene       `india_agreements` (each fund order's EUIN), `distributor_numbers` and `adviser_certification`
  8  STR and screening clocks   `fiu_reports` (compliance alone), `india_scoreboard.screening` and `screening_lists`
  9  training register          `pmla_supervision` (B-573)

A figure with nothing in its denominator reads "not assessed" and says what is missing, never nil and never a pass. An empty
register does not mean nothing happened. **No healthy-signal target is shown**: the document's levels are no default, and
where a firm recorded a day of its own (a complaint target, an update due, an approval's end) it is read as the firm's.
Nothing here says the firm meets any rule.

**Who reads what.** Compliance, a branch leader, operations and an administrator. A measure, or a figure in one, is read only
by those who may read its records, and is otherwise named as left out. Advisers read their own part on the registers
themselves; a client reads none of it.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import (ad_approval, ad_library, adviser_certification, advice_practice, aml_review, audit_findings,
                            capacity_register, complaints, compliance_calendar, compliance_program, distributor_numbers, fiu_reports, firm_time,
                            india_agreements, india_scoreboard, pmla_supervision, regulatory_changes, screening_lists,
                            segregation_control)
from app.aurea_core.operations_scoreboard import RESULTS, _figure, _item, _measure
from app.core.security import UserRole
from app.models.fee_review import FeeReview
from app.models.graph import Household
from app.models.identity import User
from app.models.onboarding import OnboardingCase, OnboardingParty
from app.models.tenant import Firm

NOT_INDIA = "The compliance scoreboard is kept for an Indian firm."
READERS = frozenset({UserRole.COMPLIANCE, UserRole.BRANCH_LEADER, UserRole.OPERATIONS, UserRole.ADMIN})
REFUSED_READ = "The compliance scoreboard is read by compliance, branch leaders, operations and an administrator."
NOTE = ("Worked out from what is on file. A figure with nothing to count is not assessed, which does not mean nothing happened. No "
        "target is shown: none is assumed. This does not say the firm meets any rule.")
SAID_NAMES = 5
NO_LICENCE = "This register is kept for a firm holding an Indian licence"
ALL = "All on file"


class ScoreboardError(ValueError):
    """A reading that cannot be made, with the reason."""


def applies(firm: Firm | None) -> bool:
    return complaints.applies(firm)


@dataclass
class Reading:
    session: AsyncSession
    firm: Firm
    actor: User
    role: UserRole
    today: date
    cache: dict = field(default_factory=dict)

    def reads(self, tool: str) -> bool:
        """Whether the conversation's own read tool admits this role, so this and it cannot drift apart."""
        from app.core.tools import TOOLS

        return self.role in TOOLS[tool].roles_required

    def may_open(self, view: str | None) -> str | None:
        from app.core.tools import OPEN_VIEWS

        if view is None or self.role == UserRole.ADMIN:
            return view
        pages = {route: roles for route, _, roles in OPEN_VIEWS.values()}
        return view if self.role in pages.get(view.split("?")[0], set()) else None


def _not_kept(figures: tuple, view: str, why: str = NO_LICENCE) -> dict:
    return _measure([_figure(k, label, 0, 0, of=(label, "Records"), missing=why) for k, label in figures], columns=[], items=[],
                    period="Not measured", view=view)


class _Tally:
    """Numerators and denominators added from the records listed, so a figure and its records cannot differ."""

    def __init__(self) -> None:
        self.records: list[dict] = []
        self.of: dict[str, list[int]] = {}

    def add(self, result: str, record: str, cells: list, counts: dict[str, bool], *, record_id=None, household_id=None,
            simulated: bool = False) -> None:
        for key, passed in counts.items():
            got = self.of.setdefault(key, [0, 0])
            got[0] += bool(passed)
            got[1] += 1
        self.records.append(_item(result, record, cells, {k: (bool(v), 1) for k, v in counts.items()}, record_id=record_id,
                                  household_id=household_id, simulated=simulated))

    def figure(self, key: str, label: str, of: tuple[str, str], missing: str) -> dict:
        n, d = self.of.get(key, (0, 0))
        return _figure(key, label, n, d, of=of, missing=None if d else missing)


# -- 1: change-tracking currency ------------------------------------------------------------------------------------------

async def change_currency(book: Reading) -> dict:
    view = "/studio/regulatory-changes"
    if not regulatory_changes.applies(book.firm):
        return _not_kept((("read", "Changes read"), ("updated", "Procedure updates recorded")), view)
    got = await regulatory_changes.overview(book.session, book.firm)
    tally = _Tally()
    for c in got["changes"]:
        if c["state"] == "set_aside":
            continue
        counts = {"read": bool(c["read_on"])}
        if c["state"] in ("update_pending", "updated"):
            counts["updated"] = c["state"] == "updated"
        if c["state"] == "unread":
            result, why = "open", f"Unread {c['unread_days']} d"
        elif c["state"] == "update_pending":
            result = "miss" if c["update_overdue"] else "open"
            why = f"Update due {c['update_due_on']}" if c["update_due_on"] else "No day set for the update"
        else:
            result = "open" if c["state"] == "read" else "pass"
            why = f"Read {c['read_on']} by {c['read_by']}"
        tally.add(result, c["reference"], [f"{c['issuer_label']} {c['source_reference']}", c["received_on"], c["owner"],
                                           c["state_label"], why], counts, record_id=c["id"])
    none = "No regulatory change is on the register, which does not mean nothing changed"
    figures = [tally.figure("read", "Changes read", ("Read", "Changes on the register"), none),
               tally.figure("updated", "Procedure updates recorded", ("Updated", "Assessed as needing an update"),
                            "No change is assessed as needing a procedure update")]
    currency = got["currency"]
    chips = ["No reading period is assumed"]
    if currency["oldest_unread_days"] is not None:
        chips.append(f"Oldest unread {currency['oldest_unread_days']} d")
    if currency["average_days_to_read"] is not None:
        chips.append(f"Average {currency['average_days_to_read']:g} d to read")
    return _measure(figures, columns=["Change", "Received", "Owner", "State", "Detail"], items=tally.records, period=ALL,
                    chips=chips, view=view)


# -- 2: artefact coverage -------------------------------------------------------------------------------------------------

async def artefact_coverage(book: Reading) -> dict:
    rows = await compliance_program.grid(book.session, firm_id=book.firm.id, role=book.role)
    cover = await compliance_program.evidence_coverage(book.session, firm_id=book.firm.id, rows=rows)
    tally = _Tally()
    restricted = 0
    for r in rows:
        if not r["is_active"]:
            continue
        counts = {"automated": r["evidence_automated"]}
        if r["state"] == "restricted":
            restricted += 1
        else:
            counts["current"] = r["state"] == "current"
        result = "pass" if r["state"] == "current" else "miss" if r["stale"] else "open"
        on = (r["artefact"] or {}).get("on") or (r["evidence"] or {}).get("on") or ""
        state = {"current": "Current", "overdue": "Overdue", "none": "Nothing on file", "restricted": "Not read by your role"}[r["state"]]
        tally.add(result, r["rule_key"], [r["obligation"], r["module"] or "Attested by a person", state, on], counts,
                  record_id=r["id"])
    none = "No active obligation is on the grid"
    figures = [tally.figure("automated", "Evidenced by a module", ("Read from a module", "Active obligations"), none),
               tally.figure("current", "With current evidence", ("Current", "Active obligations read"), none)]
    chips = [f"{cover['manual_attestation']} rest on a person's attestation", f"{len(cover['stale_evidence'])} stale"]
    if cover["inactive_rules"]:
        chips.append(f"{cover['inactive_rules']} inactive row(s) not counted")
    if restricted:
        chips.append(f"{restricted} row(s) your role does not read")
    return _measure(figures, columns=["Obligation", "Evidence from", "State", "On"], items=tally.records, period="As it stands",
                    chips=chips, view="/admin/regulatory")


# -- 3: audit readiness ---------------------------------------------------------------------------------------------------

async def audit_readiness(book: Reading) -> dict:
    view = "/studio/audits"
    if not audit_findings.applies(book.firm):
        return _not_kept((("fee", "Fee recalculation before the audit"), ("closed", "Findings closed")), view)
    s, firm = book.session, book.firm
    register = await audit_findings.overview(s, firm, book.actor)
    runs = (await s.execute(select(FeeReview).where(FeeReview.firm_id == firm.id)
                            .order_by(FeeReview.run_at, FeeReview.id))).scalars().all()
    reads_sample = book.reads("read_advice_audit")
    samples = (await advice_practice.overview(s, firm))["audits"] if reads_sample else []
    tally = _Tally()
    annual = sorted((a for a in register["audits"] if a["kind"] == "annual_audit"), key=lambda a: a["opened_on"])
    for a in annual:
        opened, start, end = a["opened_on"], a["period_from"], a["period_to"]
        fee = [r for r in runs if r.as_of.isoformat() <= opened and r.year_start.isoformat() <= end and r.year_end.isoformat() >= start]
        counts = {"fee": bool(fee)}
        parts = [f"Fee recalculation {fee[-1].year_label} run {fee[-1].as_of.isoformat()}" if fee else "No fee recalculation by then"]
        if reads_sample:
            done = [x for x in samples if x["drawn_on"] <= opened and x["since"] <= end and x["until"] >= start and x["drawn"]
                    and all(f["result"] and f["result"]["reviewed_on"] <= opened for f in x["files"])]
            counts["sample"] = bool(done)
            parts.append(f"Sample {done[0]['seq']} of {done[0]['drawn']} file(s) reviewed" if done else "No file sample reviewed by then")
        tally.add("pass" if all(counts.values()) else "miss", a["reference"],
                  ["Annual audit", f"Opened {opened}", "; ".join(parts), a["by_whom"]], counts, record_id=a["id"])
    for x in samples:
        for f in x["files"]:
            tally.add("pass" if f["result"] else "open", f"Sample {x['seq']}: {f['household']}",
                      ["Sampled advice file", f"Drawn {x['drawn_on']}",
                       f"Reviewed {f['result']['reviewed_on']}: {f['result']['outcome']}" if f["result"] else "Not reviewed",
                       f["recorded_by"]], {"files": bool(f["result"])}, record_id=f["recommendation_id"],
                      household_id=f["household_id"])
    for f in register["findings"]:
        closed = f["state"] == "closed"
        result = "pass" if closed else "miss" if f["overdue"] else "open"
        tally.add(result, f["reference"], ["Finding", f"Due {f['due_on']}",
                                           f"{f['title']}: {'closed ' + f['closed_on'] if closed else f['state'].replace('_', ' ')}",
                                           f["owner"]], {"closed": closed}, record_id=f["id"])
    no_audit = "No annual audit is on the register to be ready for"
    figures = [tally.figure("fee", "Fee recalculation before the audit", ("Run by the day it opened", "Annual audits"), no_audit)]
    chips = [f"Latest fee recalculation {runs[-1].year_label}, {runs[-1].as_of.isoformat()}" if runs else "No fee recalculation on file"]
    if reads_sample:
        figures.append(tally.figure("sample", "File sample before the audit", ("Reviewed by the day it opened", "Annual audits"), no_audit))
        figures.append(tally.figure("files", "Sampled files reviewed", ("Reviewed", "Files drawn"), "No advice file sample is drawn"))
        chips.append(f"Latest file sample drawn {max(x['drawn_on'] for x in samples)}" if samples else "No file sample on file")
    else:
        chips.append("The advice file sample is not read by your role")
    figures.append(tally.figure("closed", "Findings closed", ("Closed", "Findings on the register"),
                                "No finding is on the register, which does not mean there is none"))
    if register["not_carried"]:
        chips.append(f"{len(register['not_carried'])} found and not carried to the register")
    return _measure(figures, columns=["What", "Day", "Detail", "Who"], items=tally.records, period=ALL, chips=chips, view=view)


# -- 4: advertisements ----------------------------------------------------------------------------------------------------

async def advertising(book: Reading) -> dict:
    view = "/studio/licences"
    if not ad_approval.applies(book.firm):
        return _not_kept((("covered", "Live under a standing approval"), ("reviewed", "Re-reviews done")), view)
    library = await ad_library.load(book.session, book.firm)
    tally = _Tally()
    places = [p for p in library.place_rows() if p["state"] != "removed"]
    for p in places:
        counts = {"covered": p["state"] in ("matches", "not_compared", "differs")}
        if p["state"] in ("matches", "differs"):
            counts["wording"] = p["state"] == "matches"
        result = "miss" if p["action"] else "open" if p["state"] == "not_compared" else "pass"
        why = p["state_label"] + (f"; earlier {', '.join(p['earlier_blocks'])} wording" if p["earlier_blocks"] else "")
        tally.add(result, p["place"], [p["channel_label"], p["title"] or "No approval", f"Seen {p['seen_on']}", why], counts,
                  record_id=p["approval_id"])
    for d in library.approvals.values():
        validity = library.validity(d)
        if validity["state"] not in ("expired", "due"):
            continue
        sub = library.submissions.get(d.submission_id)
        name = f"{sub.title if sub else 'Approval'} ({str(d.id)[:8]})"
        replaced = library.replaced(d)
        counts = {"reviewed": replaced} if validity["state"] == "expired" else {}
        result = "pass" if replaced else "miss" if validity["state"] == "expired" else "open"
        tally.add(result, name, ["Approval", sub.title if sub else "", f"Stands to {validity['expires_on']}",
                                 "Replaced by a standing approval" if replaced else validity["label"]], counts, record_id=d.id)
    unplaced = "No place is recorded as live, which does not mean nothing is live"
    figures = [tally.figure("covered", "Live under a standing approval", ("Under a standing approval", "Places recorded as live"), unplaced),
               tally.figure("wording", "Live wording as approved", ("Approved wording", "Live places compared"),
                            "No live place has words compared with an approval" if places else unplaced),
               tally.figure("reviewed", "Re-reviews done", ("Replaced", "Approvals past their day"), "No approval is past its day")]
    chips = ["Only what a person recorded: nothing is crawled",
             f"Firm's period: {library.period} days" if library.period else "No approval period set by the firm"]
    return _measure(figures, columns=["Where", "Piece", "Day", "State"], items=tally.records, period="As it stands", chips=chips,
                    view=view)


# -- 5: complaints --------------------------------------------------------------------------------------------------------

async def complaint_performance(book: Reading) -> dict:
    s, firm = book.session, book.firm
    got = await complaints.overview(s, firm)
    internal = got["internal"]
    target = got["clocks"].get("target_days")
    today = book.today.isoformat()
    tally = _Tally()
    for c in got["complaints"]:
        counts: dict[str, bool] = {}
        words = []
        over = today > c["due_on"]
        if c["scores_reference"]:
            filed = next((e["on"] for e in c["events"] if e["kind"] == "atr_filed"), None)
            if filed:
                counts["scores"] = filed <= c["due_on"]
                words.append(f"Action Taken Report {filed}")
            elif over and c["status"] != "withdrawn":
                counts["scores"] = False
                words.append("No Action Taken Report by the limit")
        if c["status"] == "resolved":
            counts["in_time"] = not c["resolved_late"]
            words.append(f"Resolved in {c['days_taken']} d")
            if c["closed_on"] >= internal["since"]:
                outside = c["source"] in complaints.OUTSIDE_SOURCES or c["escalated_scores"] or c["escalated_odr"] or c["stages"]
                counts["internal"] = not outside
                if target:
                    counts["target"] = bool(c["within_target"])
        elif c["status"] == "overdue":
            counts["in_time"] = False
            words.append(f"Open past {c['due_on']}")
        elif c["status"] == "withdrawn":
            words.append("Withdrawn")
        else:
            words.append(f"Open, due {c['due_on']}")
        missed = counts.get("scores") is False or counts.get("in_time") is False
        result = "miss" if missed else "pass" if c["status"] in ("resolved", "withdrawn") else "open"
        tally.add(result, c["reference"], [c["source_label"], c["category_label"], f"Received {c['received_on']}", "; ".join(words)],
                  counts, record_id=c["id"], household_id=c["household_id"])
    if compliance_calendar.applies(firm):
        for i in (await compliance_calendar.overview(s, firm))["items"]:
            if i["obligation"] != "complaints_monthly" or i["state"] not in ("filed", "overdue"):
                continue
            on_time = i["state"] == "filed" and i["filed_on"] <= i["due_on"]
            tally.add("pass" if on_time else "miss", f"Complaint data {i['period']}",
                      ["Month-end disclosure", "Annexure C", f"Due {i['due_on']}",
                       f"Recorded {i['filed_on']}: {i['reference']}" if i["filed_on"] else "Not recorded"], {"published": on_time})
    none = "No complaint on the register has this to count, which does not mean none was made"
    figures = [
        tally.figure("scores", "SCORES response within the limit", ("Report filed in time", "SCORES complaints answered or past it"), none),
        tally.figure("in_time", "Resolved within the limit", ("In time", "Resolved or past the limit"), none),
        tally.figure("internal", "Resolved without an outside forum", ("Inside the firm", "Resolved in the last year"),
                     "No complaint was resolved in the last year"),
        tally.figure("published", "Monthly complaint data recorded in time", ("Recorded by its day", "Months due"),
                     "No month's complaint data has fallen due on the calendar"),
    ]
    if target:
        figures.insert(3, tally.figure("target", "Within the firm's internal target", ("Within it", "Resolved in the last year"),
                                       "No complaint was resolved in the last year"))
    chips = [f"Limit {got['clocks']['resolve_days']} days",
             f"Firm's internal target: day {target}" if target else "No internal target recorded"]
    return _measure(figures, columns=["Source", "About", "Day", "Detail"], items=tally.records,
                    period="All on file; internal figures over the last year", chips=chips, view="/studio/licences")


# -- 6: segregation -------------------------------------------------------------------------------------------------------

async def segregation(book: Reading) -> dict:
    s, firm = book.session, book.firm
    register = await capacity_register.register(s, firm)
    if not register["applies"]:
        return _not_kept((("recorded", "Mandates with a capacity recorded"), ("exceptions", "Advised households with an exception")),
                         "/studio/licences")
    tally = _Tally()
    for m in register["rows"]:
        if m["state"] == "ended":
            continue
        counts = {"recorded": m["state"] != "not_recorded"}
        if counts["recorded"]:
            counts["reviewed"] = m["state"] == "recorded"
        result = {"recorded": "pass", "review_due": "open", "not_recorded": "miss"}[m["state"]]
        detail = ("; ".join(m["changes"]) or "Recorded " + m["recorded_on"]) if m["recorded_on"] else f"Held to {m['applied_name']}, not recorded"
        tally.add(result, m["mandate"], [m["household"] or "No household", m["capacity_name"], detail], counts,
                  record_id=m["mandate_id"], household_id=m["household_id"])
    check = await segregation_control.view(s, firm)
    assessed = check["state"] == "assessed"
    advised = {m["household_id"]: m["household"] for m in register["rows"]
               if m["state"] != "ended" and m["capacity"] == "investment_adviser" and m["household_id"]}
    flagged: set[str] = set()
    for f in check["flags"]:
        case = f["case"]
        bills = f["advisory_invoices"]
        counts = {"cased": bool(case)}
        if f["household_id"] not in flagged:
            flagged.add(f["household_id"])
            counts["exceptions"] = True
        tally.add("miss", f"Exception: {f['household']}, {f['entity']}",
                  [f["household"], f"Trail to {f['entity']}",
                   f"Statement of {f['statement_on']}; {bills['count']} advisory invoice(s); "
                   + (f"case {case['reference']}" if case else "no case")], counts,
                  record_id=f["source_id"].split(":")[0], household_id=f["household_id"])
    if assessed:
        for household_id, name in sorted(advised.items(), key=lambda kv: kv[1] or ""):
            if household_id not in flagged:
                tally.add("pass", f"No exception: {name}", [name, "Advised household", "No group trail recorded against it"],
                          {"exceptions": False}, record_id=household_id, household_id=household_id)
    for n in check["facts_needed"]:
        tally.add("open", f"Needs a fact: {n['household']}", [n["household"], f"Trail to {n['entity']}", n["needs"]], {},
                  household_id=n["household_id"])
    unassessed = None if assessed else "No group entity is on file, so trail from advised households is not checked"
    figures = [
        tally.figure("recorded", "Mandates with a capacity recorded", ("Recorded", "Mandates"), "No active mandate is on file"),
        tally.figure("reviewed", "Recorded capacities not due for review", ("Current", "Recorded"), "No capacity is recorded"),
        tally.figure("exceptions", "Advised households with an exception", ("With an exception", "Advised households"),
                     unassessed or "No household has an adviser capacity recorded"),
        tally.figure("cased", "Exceptions with a case open", ("With a case", "Exceptions"),
                     unassessed or "No exception shows on what is recorded"),
    ]
    chips = ["Trail is what compliance recorded from statements"]
    last = (check.get("control") or {}).get("last_run_on")
    chips.append(f"Control last run {last}" if last else "The monthly control has not run")
    if check["households_not_recorded"]:
        chips.append(f"{check['households_not_recorded']} household(s) with no capacity recorded: not read as advised")
    return _measure(figures, columns=["Client", "Capacity or trail", "Detail"], items=tally.records, period="As it stands",
                    chips=chips, view="/studio/licences")


# -- 7: EUIN and certificates ---------------------------------------------------------------------------------------------

async def euin_arn(book: Reading) -> dict:
    s, firm = book.session, book.firm
    tally = _Tally()
    ledger_book = await india_agreements._load(s, firm)
    homes = (await s.execute(select(Household).where(Household.firm_id == firm.id).order_by(Household.name))).scalars().all()
    direct = 0
    for h in homes:
        accounts = [a for m in ledger_book.mandates.get(h.id, []) for a in ledger_book.accounts.get(m.id, [])]
        for o in india_agreements._funds(ledger_book, h.id, accounts, firm)["orders"]:
            if o["euin_state"] == "direct_plan":
                direct += 1
                continue
            have = o["euin_state"] != "missing"
            said_ = {"recorded": f"EUIN {o['euin']}", "execution_only": "Execution-only declaration",
                     "missing": "No EUIN or declaration"}[o["euin_state"]]
            tally.add("pass" if have else "miss", f"{o['side']} {o['symbol']}, {o['account']}", [h.name, o["on"], said_], {"euin": have},
                      record_id=o["order_id"], household_id=h.id)
    certificates = await adviser_certification.overview(s, firm) if adviser_certification.applies(firm) else {"people": []}
    for p in certificates["people"]:
        for c in p["certificates"]:
            standing = c["state"] in ("valid", "due_soon")
            tally.add("pass" if c["state"] == "valid" else "open" if c["state"] == "due_soon" else "miss",
                      f"{adviser_certification.KINDS[c['kind']]}, {p['name']}",
                      [p["name"], c.get("expires_on"), adviser_certification.LABELS[c["state"]]], {"certified": standing})
    numbers = await distributor_numbers.overview(s, firm)
    for holder, row in ([(a["holder"], a) for a in numbers["arns"]] + [(p["person"], p) for p in numbers["people"]]):
        kind = "EUIN" if "person" in row else "ARN"
        standing = row["state"] in ("valid", "due_soon")
        tally.add("pass" if row["state"] == "valid" else "open" if row["state"] == "due_soon" else "miss",
                  f"{kind} {row['number'] or 'not on file'}, {holder}", [holder, row["valid_to"], row["state_label"]],
                  {"numbers": standing})
    for o in numbers["orders"]:
        reading = o["reading"]
        if reading["state"] == "not_assessed":
            continue
        matched = reading["state"] == "matched"
        tally.add("pass" if matched else "miss", f"EUIN {o['euin']} on {o['symbol']}", [o["household"], o["on"], reading["label"]],
                  {"matched": matched}, record_id=o["order_id"], household_id=o["household_id"])
    figures = [
        tally.figure("euin", "Fund orders with an EUIN or declaration", ("With one", "Orders outside direct plans"),
                     "No fund order outside a direct plan is on file"),
        tally.figure("certified", "Required certificates standing", ("Standing on file", "Required"),
                     "No licence held here requires a certificate of a person on file"),
        tally.figure("numbers", "ARNs and EUINs standing", ("Standing on file", "Needed or recorded"),
                     "No ARN or EUIN is recorded and none is known to be needed"),
        tally.figure("matched", "Order EUINs matching the record", ("Matching", "Checked against a record"),
                     "No order's EUIN could be checked against a recorded number"),
    ]
    chips = ["Not on file does not mean none is held"]
    if direct:
        chips.append(f"{direct} direct-plan order(s) carry neither")
    return _measure(figures, columns=["Client or person", "Day", "State"], items=tally.records, period=ALL, chips=chips,
                    missing=["Numbers are what compliance recorded from each certificate; nothing is checked with AMFI"], view="/studio/licences")


# -- 8: STR and screening -------------------------------------------------------------------------------------------------

async def str_screening(book: Reading) -> dict:
    s, firm = book.session, book.firm
    reads_str = book.role in india_scoreboard.STR_READERS
    tally = _Tally()
    figures, chips = [], []
    if reads_str:
        got = (await fiu_reports.overview(s, firm))["str"]
        states = {"filed_in_time": ("pass", "Filed in time"), "filed_late": ("miss", "Filed late"), "overdue": ("miss", "Overdue"),
                  "open": ("open", "Within time"), "no_report": ("pass", "Closed without a report"),
                  "not_measured": ("open", "No day of suspicion: not measured")}
        for i in got["items"]:
            result, label = states[i["state"]]
            counts = ({"str": i["state"] == "filed_in_time"} if i["state"] in ("filed_in_time", "filed_late", "overdue") else {})
            days = f"{i['working_days']} working day(s)" if i["working_days"] is not None else ""
            tally.add(result, f"Determination: {i['household']}", ["Suspicious report", i["suspicion_on"], f"{label} {days}".strip()],
                      counts, record_id=i["investigation_id"])
        figures.append(tally.figure("str", "Suspicious reports within the line", ("Filed in time", "Due or filed"),
                                    "No suspicious report is due or filed with a day of suspicion recorded"))
        chips.append(f"{got['line_working_days']} working days: assumed, not reviewed; weekdays only")
    else:
        chips.append("Suspicious-report timeliness is read by compliance")
    cases = await india_scoreboard._rows(s, OnboardingCase, firm.id)
    screen = (await india_scoreboard.screening(s, firm, cases))["data"]
    # The same hits `india_scoreboard.screening` counts, laid out by party.
    parties = await india_scoreboard._rows(s, OnboardingParty, firm.id)
    decisions = await aml_review.decisions_for(s, [p.id for p in parties])
    for p in parties:
        answered = {r.hit_key for r in decisions.get(p.id, []) if r.kind == "disposition" and r.decision != "needs_info"}
        hits = {aml_review.hit_key(h) for h in p.screening_hits or []} | answered
        if not hits:
            continue
        waiting = len(hits - answered)
        tally.add("open" if waiting else "pass", f"Screening hits: {p.legal_name}",
                  ["Screening", p.screened_at.date().isoformat() if p.screened_at else "",
                   f"{len(answered)} of {len(hits)} decided"], {}, record_id=p.id)
        tally.records[-1]["counts"]["decided"] = [len(answered), len(hits)]
        got_ = tally.of.setdefault("decided", [0, 0])
        got_[0] += len(answered)
        got_[1] += len(hits)
    figures.append(tally.figure("decided", "Screening hits decided", ("Decided", "Hits"), "No screening hit is on file"))
    if screen["p50_days"] is not None:
        chips.append(f"Median {screen['p50_days']:g} d to decide, {screen['timed']} timed")
    if screen["open"]:
        chips.append(f"{screen['open']} hit(s) open")
    changes = await screening_lists.updates(s, firm.id)
    behind = await screening_lists.backlog(s, firm, changes) if changes else None
    if behind:
        late = {p["party_id"]: p for p in behind["items"]}
        for p, _case in await screening_lists._book(s, firm.id):
            missed = late.get(str(p.id))
            tally.add("miss" if missed else "pass", f"Rescreen: {p.legal_name}",
                      ["List change", missed["changed_on"] if missed else "",
                       f"Not screened since {missed['list']} {missed['version']}, {missed['age_days']} d" if missed
                       else "Screened since the latest change"], {"delta": not missed}, record_id=p.id)
    figures.append(tally.figure("delta", "Parties screened since each list change", ("Screened since", "Parties on onboarding files"),
                                "No screening list change is recorded" if not changes else "No party is on file"))
    if behind and behind["clients_without_party"]:
        chips.append(f"{behind['clients_without_party']} client(s) with no party on an onboarding file: not in this figure")
    return _measure(figures, columns=["What", "Day", "State"], items=tally.records, period=ALL, chips=chips, view="/studio/aml")


# -- 9: training ----------------------------------------------------------------------------------------------------------

async def training(book: Reading) -> dict:
    got = await pmla_supervision.overview(book.session, book.firm, book.actor)
    tally = _Tally()
    for p in got["people"]:
        counts, words = {}, []
        for subject, label in pmla_supervision.SUBJECTS.items():
            row = p[subject]
            counts[subject] = bool(row and not row["overdue"])
            words.append(f"{label}: " + ("not on file" if not row else f"{row['held_on']}"
                                         + (f", due again {row['next_due_on']}" if row["next_due_on"] else "")
                                         + (", overdue" if row["overdue"] else "")))
        tally.add("pass" if all(counts.values()) else "miss", p["person"], [p["role"].replace("_", " "), "; ".join(words)], counts)
    none = "No active member of staff is on file"
    figures = [tally.figure(subject, f"{label} training on file", ("On file and not past its day", "Staff"), none)
               for subject, label in pmla_supervision.SUBJECTS.items()]
    return _measure(figures, columns=["Role", "Training"], items=tally.records, period="Latest on file",
                    chips=["No legal period is assumed", "Not on file does not mean not trained"], view="/studio/pmla-supervision")


# -- The catalogue --------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Spec:
    key: str
    label: str
    definition: str
    tool: str           # the owner's read tool: who it admits reads the measure
    build: Callable[[Reading], Awaitable[dict]]


# The document's catalogue, in its order.
METRICS: tuple[Spec, ...] = (
    Spec("change_tracking", "Change-tracking currency", "Circulars read, and those needing a procedure update with one recorded",
         "read_regulatory_changes", change_currency),
    Spec("artefact_coverage", "Artefact coverage", "Obligations evidenced by a module rather than a person's attestation, and evidence standing",
         "read_compliance_program", artefact_coverage),
    Spec("audit_readiness", "Audit readiness", "Fee recalculation and advice file sample done before each annual audit, and findings closed",
         "read_audit_findings", audit_readiness),
    Spec("advertising", "Advertisement compliance", "Live material under a standing approval, and expiry-driven re-reviews done",
         "read_ad_approvals", advertising),
    Spec("complaints", "Complaint performance", "Responses within the limit, monthly data recorded, and resolution inside the firm",
         "read_complaints", complaint_performance),
    Spec("segregation", "Segregation integrity", "Mandates with a capacity recorded, and cross-boundary revenue exceptions",
         "read_capacity_register", segregation),
    Spec("euin_arn", "EUIN and ARN hygiene", "Fund orders with an EUIN or declaration, and certificates current",
         "read_agreement_file", euin_arn),
    Spec("str_screening", "STR and screening clocks", "Reports within their working days, hits decided and rescreening after a list change",
         "read_aml_reviews", str_screening),
    Spec("training", "Training register", "AML and compliance training on file for the firm's staff", "read_pmla_supervision", training),
)


async def view(session: AsyncSession, firm: Firm, *, actor: User | None) -> dict:
    """The nine measures as this person may read them. Reads only."""
    if actor is None or actor.firm_id != firm.id or str(actor.role) not in READERS:
        raise ScoreboardError(REFUSED_READ)
    if not applies(firm):
        return {"applies": False, "metrics": [], "message": NOT_INDIA}
    book = Reading(session=session, firm=firm, actor=actor, role=UserRole(str(actor.role)), today=firm_time.today(firm))
    metrics, left_out = [], []
    order = list(RESULTS)
    for spec in METRICS:
        if not book.reads(spec.tool):
            left_out.append(spec.label)
            continue
        got = await spec.build(book)
        got["items"].sort(key=lambda i: order.index(i["result"]))
        metrics.append({"key": spec.key, "label": spec.label, "definition": spec.definition,
                        "assessed": any(f["assessed"] for f in got["figures"]), **got,
                        "rows": [[RESULTS[i["result"]], i["record"], *i["cells"]] for i in got["items"]],
                        "misses": sum(1 for i in got["items"] if i["result"] == "miss"), "view": book.may_open(got["view"])})
    return {"applies": True, "as_of": book.today.isoformat(), "metrics": metrics,
            "assessed": sum(1 for m in metrics if m["assessed"]), "left_out": left_out, "note": NOTE}


def said(result: dict) -> str:
    """The measures in a few lines for the conversation: each figure, the records missed, and what is not assessed."""
    parts = [f"Compliance scoreboard as of {result['as_of']}."]
    for m in result["metrics"]:
        got = [f"{f['label']} {f['said']}" for f in m["figures"] if f["assessed"]]
        gaps = [f["label"] for f in m["figures"] if not f["assessed"]]
        if got:
            parts.append(f"{m['label']}: {'; '.join(got)}.")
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
