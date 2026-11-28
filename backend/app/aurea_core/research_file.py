"""The research file and its watch (B-446, India L200-3 section 8): what research chose, on what evidence, what it
watches, and what it decided when a trigger fired.

**The file.** For one scheme (one plan, as the shelf, the facts and the screen hold it), a one-page thesis recorded by
research or the portfolio team: its role, its segment, **active or passive**, why it is held, what would end it, the
triggers that put it back in front of research, the days research gives itself to decide one, and the date the thesis
is due for review. Versions are added and never edited; the latest stands. The same people record the active-or-passive
choice for a **segment**.

**Evidence.** A choice of active or passive is never stated bare. It carries the report or note it rests on, that
document's date and the finding in the research team's own words, or (for a thesis) rests on the segment's recorded
choice where that says the same. A finding such as a SPIVA scorecard's is stated only as recorded here, with its report
and date: nothing here reads, summarises or supplies one.

**Triggers.** Each is stated by research with its own figure; nothing is a default. A trigger fires only on recorded
facts, read through `scheme_screen`: a later document naming another manager, a recorded disclosure outside a limit
recorded from the scheme document, assets recorded above a figure or grown past one since the thesis was written, or
a measure against the named reference on real history. Where the facts do not allow a reading it is **not assessed**,
which neither fires nor clears anything.

**The clock.** A trigger that fires is a watch item, raised on a day and due to be decided by that day plus the
thesis's own number of days. It stays open, and ages, until a person dispositions it, even if the facts later stop
showing it. One open item stands for a trigger: a rerun brings it up to date and its clock keeps running. Once decided,
it is raised again only if the facts show something else (another manager, another limit) or stop showing it and then
show it again.

**The disposition.** Research or the portfolio team (`decision_rights.RESEARCH_WATCH_AGENTS`) decides, with a reason:
keep (the shelf is left as it is), watch (the shelf moves to watch) or exit (the shelf closes it, and each household
holding it gets a task for its adviser). Nothing here places an order, sells, or changes a holding, model or mandate.
Watch never reopens a closed product. Withdrawing a disposition reopens the item and leaves the shelf, which is
research's to record again.

No research file on file does not mean a scheme was never researched.

Read API (firm_id is keyword-only):
    await standing_theses(session, firm_id=...)     {instrument_id: ResearchThesis} in force
    await standing_choices(session, firm_id=...)    {segment: SegmentChoice} in force
    await items_on_file(session, firm_id=...)       [(WatchItem, [WatchDisposition oldest first])]
    item_state(dispositions)                        "open", "keep", "watch" or "exit"
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, markets, product_exit, scheme_facts, scheme_screen, shelf, tasks as task_rules
from app.core import decision_rights
from app.core.db import utcnow
from app.models.engagement import Task
from app.models.enums import AgentKey, RecommendationStatus, TaskStatus
from app.models.governance import Recommendation
from app.models.portfolio import Holding, Instrument
from app.models.research_file import ResearchThesis, SegmentChoice, WatchDisposition, WatchItem
from app.models.tenant import Firm
from app.provenance import ledger

AGENT = AgentKey.SCHEME_WATCH.value
RECORDERS = scheme_facts.RECORDERS
READERS = product_exit.READERS
SEGMENTS = {**scheme_facts.CAP_SEGMENTS, **scheme_facts.DEBT_KINDS, "gold": "Gold"}
CHOICES = {"active": "Active", "passive": "Passive"}
ROLES = {"core": "Core", "satellite": "Satellite"}
DECISIONS = {"keep": "Keep", "watch": "Watch", "exit": "Exit"}
STATES = {"open": "Open", "keep": "Kept", "watch": "On watch", "exit": "Exit"}
KINDS = {"manager_change": "Manager change", "style_drift": "Style drift", "assets_growth": "Asset surge", "assets_above": "Asset size",
         "behind_reference": "Behind the reference", "downside_capture": "Downside capture"}
MAX_CLOCK_DAYS = 90
MAX_EVIDENCE = 5
MAX_TRIGGERS = 12
NOT_MODELLED = [
    "A benchmark or total return index: performance is read against the instrument named as the reference",
    "A strategy's capacity: an asset trigger uses the figure research states",
    "A research report's contents: only the finding a person recorded, with its report and date",
    "PMS and AIF managers: their documents are on the manager diligence file, not here",
]
EVIDENCE_NOTE = "Findings are as the research team recorded them, from the report and date named"
EXAMPLE_TRIGGERS = ('"manager change; style drift; assets up 40%; assets above 20000 crore; 3y behind reference by 2 points; '
                    '3y downside capture above 110%"')


class ResearchError(ValueError):
    """This cannot be recorded or decided, with the reason."""


def applies(firm: Firm | None) -> bool:
    return scheme_facts.applies(firm)


def _may_record(firm: Firm, role) -> None:
    if not applies(firm):
        raise ResearchError("The research file is kept for an Indian firm's mutual fund schemes.")
    if role not in RECORDERS:
        raise ResearchError("The research team or the portfolio team records the research file.")


# -- Reading ----------------------------------------------------------------------------------------------------------

async def thesis_history(session: AsyncSession, *, firm_id: uuid.UUID, instrument_id: uuid.UUID | None = None) -> list[ResearchThesis]:
    stmt = select(ResearchThesis).where(ResearchThesis.firm_id == firm_id)
    if instrument_id is not None:
        stmt = stmt.where(ResearchThesis.instrument_id == instrument_id)
    return list((await session.execute(stmt.order_by(ResearchThesis.version, ResearchThesis.created_at))).scalars().all())


async def standing_theses(session: AsyncSession, *, firm_id: uuid.UUID) -> dict[uuid.UUID, ResearchThesis]:
    return {t.instrument_id: t for t in await thesis_history(session, firm_id=firm_id)}


async def standing_choices(session: AsyncSession, *, firm_id: uuid.UUID) -> dict[str, SegmentChoice]:
    rows = (await session.execute(select(SegmentChoice).where(SegmentChoice.firm_id == firm_id)
                                  .order_by(SegmentChoice.seq, SegmentChoice.created_at))).scalars().all()
    return {r.segment: r for r in rows}


async def items_on_file(session: AsyncSession, *, firm_id: uuid.UUID, instrument_id: uuid.UUID | None = None) \
        -> list[tuple[WatchItem, list[WatchDisposition]]]:
    stmt = select(WatchItem).where(WatchItem.firm_id == firm_id)
    if instrument_id is not None:
        stmt = stmt.where(WatchItem.instrument_id == instrument_id)
    items = (await session.execute(stmt.order_by(WatchItem.raised_on, WatchItem.created_at, WatchItem.id))).scalars().all()
    decided: dict[uuid.UUID, list[WatchDisposition]] = {}
    if items:
        for row in (await session.execute(select(WatchDisposition).where(WatchDisposition.firm_id == firm_id)
                                          .order_by(WatchDisposition.seq, WatchDisposition.created_at))).scalars().all():
            decided.setdefault(row.item_id, []).append(row)
    return [(i, decided.get(i.id, [])) for i in items]


def item_state(dispositions: list[WatchDisposition]) -> str:
    last = dispositions[-1] if dispositions else None
    return "open" if last is None or last.decision == "withdrawn" else last.decision


def item_view(item: WatchItem, dispositions: list[WatchDisposition], today: date, inst: Instrument | None = None) -> dict:
    state = item_state(dispositions)
    last = dispositions[-1] if dispositions and state != "open" else None
    first = next((d for d in dispositions if d.decision != "withdrawn"), None) if state != "open" else None
    return {
        "id": str(item.id), "symbol": inst.symbol if inst else None, "name": inst.name if inst else None,
        "kind": item.kind, "kind_label": KINDS.get(item.kind, item.kind), "finding": item.finding,
        "raised_on": item.raised_on.isoformat(), "due_on": item.due_on.isoformat(), "last_seen": item.last_seen.isoformat(),
        "cleared_on": item.cleared_on.isoformat() if item.cleared_on else None, "state": state, "state_label": STATES[state],
        "age_days": ((last.decided_on if last else today) - item.raised_on).days,
        "past_clock": state == "open" and today > item.due_on,
        "days_past": (today - item.due_on).days if state == "open" and today > item.due_on else None,
        "within_clock": None if first is None else first.decided_on <= item.due_on,
        "disposition": None if last is None else {
            "decision": last.decision, "label": DECISIONS[last.decision], "reason": last.reason, "document": last.document,
            "by": last.decided_by, "on": last.decided_on.isoformat()},
    }


async def under_exit(session: AsyncSession, firm_id: uuid.UUID) -> set[uuid.UUID]:
    """Instruments with an exit recorded that still stands (`product_exit.exit_records`)."""
    return set(await product_exit.exit_records(session, firm_id))


# -- Parsing ------------------------------------------------------------------------------------------------------------

def _words(value, low: int, high: int, what: str, *, required: bool = True) -> str | None:
    said = " ".join(str(value or "").split())
    if not said and not required:
        return None
    if not low <= len(said) <= high:
        raise ResearchError(f"Give {what}, in {low} to {high} characters.")
    return said


def _pick(value, choices: dict, what: str) -> str:
    said = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if said not in choices:
        by_label = {v.lower().replace("-", "_").replace(" ", "_"): k for k, v in choices.items()}
        said = by_label.get(said, said)
    if said not in choices:
        raise ResearchError(f"The {what} is one of {', '.join(choices)}.")
    return said


def _day(value, what: str) -> date:
    if value in (None, ""):
        raise ResearchError(f"Give {what}, YYYY-MM-DD.")
    try:
        return value if isinstance(value, date) else date.fromisoformat(str(value).strip())
    except ValueError:
        raise ResearchError(f"Give {what} as YYYY-MM-DD.")


def parse_evidence(value, today: date) -> list[dict]:
    """[] where none was given; else each item with its report or note, that document's date and the recorded finding."""
    if value in (None, "", []):
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise ResearchError("Give each piece of evidence as a source (the report or note), as_of (its date) and finding.")
    items = [value] if isinstance(value, dict) else list(value)
    if len(items) > MAX_EVIDENCE:
        raise ResearchError(f"Record at most {MAX_EVIDENCE} pieces of evidence.")
    out = []
    for item in items:
        if not isinstance(item, dict):
            raise ResearchError("Give each piece of evidence as a source (the report or note), as_of (its date) and finding.")
        source = _words(item.get("source"), 5, 200, "the report or note the evidence is from")
        day = _day(item.get("as_of"), "the date of that report or note")
        if day > today:
            raise ResearchError("A report cannot be dated ahead.")
        out.append({"source": source, "as_of": day.isoformat(), "finding": _words(item.get("finding"), 10, 500,
                                                                                 "the finding as the research team records it")})
    return out


_TRIGGER_FORMS = (
    ("manager_change", re.compile(r"^manager(?: (?:change|exit|changes|leaves))$")),
    ("style_drift", re.compile(r"^(?:style )?drift(?: outside (?:a )?(?:recorded )?limits?)?$")),
    ("assets_growth", re.compile(r"^assets? (?:up|grown|grow|growth)(?: by| of| above)? (?P<threshold>\d+(?:\.\d+)?) ?%(?: or more)?$")),
    ("assets_above", re.compile(r"^assets? (?:above|over) (?:rs\.? ?|₹ ?)?(?P<threshold>[\d,]+(?:\.\d+)?) ?(?:crore|cr)$")),
    ("behind_reference", re.compile(r"^(?P<years>\d+) ?-? ?(?:y|yr|year|years) (?:rolling )?(?:median )?behind (?:the )?reference by "
                                    r"(?P<threshold>\d+(?:\.\d+)?) ?(?:points?|pts?|percentage points?)(?: or more)?$")),
    ("downside_capture", re.compile(r"^(?P<years>\d+) ?-? ?(?:y|yr|year|years) downside capture (?:above|over) "
                                    r"(?P<threshold>\d+(?:\.\d+)?) ?%$")),
)
_BOUNDS = {"assets_growth": (0, 1000), "assets_above": (0, 100_000_000), "behind_reference": (0, 50), "downside_capture": (0, 500)}


def parse_triggers(value) -> list[dict]:
    parts = ([str(v) for v in value] if isinstance(value, (list, tuple)) else re.split(r"[;\n]", str(value or "")))
    out: list[dict] = []
    for raw in parts:
        said = " ".join(raw.split()).lower().rstrip(".")
        if not said:
            continue
        for kind, form in _TRIGGER_FORMS:
            found = form.match(said)
            if found:
                break
        else:
            raise ResearchError(f"'{raw.strip()}' is not a trigger read here. State each with its figure, separated by semicolons: "
                                f"{EXAMPLE_TRIGGERS}.")
        trigger: dict = {"kind": kind}
        groups = found.groupdict()
        if groups.get("years"):
            trigger["years"] = int(groups["years"])
            if trigger["years"] not in scheme_screen.WINDOWS:
                raise ResearchError(f"The screen reads {', '.join(str(y) for y in scheme_screen.WINDOWS)} year windows.")
        if groups.get("threshold"):
            trigger["threshold"] = float(groups["threshold"].replace(",", ""))
            low, high = _BOUNDS[kind]
            if not low < trigger["threshold"] <= high:
                raise ResearchError(f"'{raw.strip()}': the figure must be above {low:g} and not above {high:,.0f}.")
        if any(trigger_key(t) == trigger_key(trigger) for t in out):
            raise ResearchError(f"'{raw.strip()}' is given twice.")
        out.append(trigger)
    if not out:
        raise ResearchError(f"State at least one watch trigger, with its figure: {EXAMPLE_TRIGGERS}.")
    if len(out) > MAX_TRIGGERS:
        raise ResearchError(f"State at most {MAX_TRIGGERS} triggers.")
    return out


def trigger_key(trigger: dict) -> str:
    return ":".join([trigger["kind"], str(trigger.get("years", "")), f"{trigger['threshold']:g}" if "threshold" in trigger else ""])


def trigger_label(trigger: dict, say) -> str:
    kind, years, t = trigger["kind"], trigger.get("years"), trigger.get("threshold")
    if kind == "manager_change":
        return "Manager change"
    if kind == "style_drift":
        return "Style drift outside a recorded limit"
    if kind == "assets_growth":
        return f"Assets up {t:g}% or more since the thesis"
    if kind == "assets_above":
        return f"Assets above {say(t * scheme_facts.CRORE)}"
    if kind == "behind_reference":
        return f"{years}-year rolling median behind the reference by {t:g} points or more"
    return f"{years}-year downside capture above {t:g}%"


# -- Whether a trigger fires --------------------------------------------------------------------------------------------

def _said(day: str | date | None) -> str:
    return firm_time.spoken(date.fromisoformat(day) if isinstance(day, str) else day) if day else "no date"


def evaluate(trigger: dict, baseline: dict, screen: dict | None, say) -> dict:
    """One trigger against the screen: firing (with its finding and what makes it distinct), clear, or not assessed."""
    def unread(why: str) -> dict:
        return {"state": "not_assessed", "reason": why, "finding": None, "evidence": "", "facts": {}}

    def clear(finding: str) -> dict:
        return {"state": "clear", "reason": None, "finding": finding, "evidence": "", "facts": {}}

    def firing(finding: str, evidence: str, facts: dict) -> dict:
        return {"state": "firing", "reason": None, "finding": finding[:500], "evidence": evidence[:200], "facts": facts}

    if screen is None:
        return unread("this is not read as a scheme")
    kind, t = trigger["kind"], trigger.get("threshold")
    if kind == "manager_change":
        was, now = baseline.get("manager_name"), screen["manager"]
        if not was:
            return unread("no manager was on file when the thesis was written")
        if not now["name"]:
            return unread("no manager is recorded")
        if now["name"].strip().lower() == was.strip().lower():
            return clear(f"{was} still recorded as manager")
        return firing(f"Manager recorded as {now['name']}"
                      + (f", since {_said(now['since'])}" if now["since"] else "")
                      + f"; {was} when the thesis was written (document of {_said(now['as_of'])}: {now['document']})",
                      now["name"].strip().lower(), {"manager": now["name"], "was": was, "document": now["document"], "as_of": now["as_of"]})
    if kind == "style_drift":
        drift = screen["drift"]
        if drift["outside"]:
            parts = [f"{scheme_screen.BUCKETS[o['bucket']]} {round(o['share'] * 100, 2):g}% against {scheme_screen.BOUNDS[o['bound']]} "
                     f"{round(o['limit'] * 100, 2):g}%" for o in drift["outside"]]
            return firing(f"Outside a recorded limit: {'; '.join(parts)} (disclosure of {_said(drift['as_of'])})",
                          ",".join(sorted(f"{o['bucket']}.{o['bound']}" for o in drift["outside"])),
                          {"outside": drift["outside"], "document": drift["document"], "as_of": drift["as_of"]})
        if not drift["assessed"]:
            return unread(drift["reason"])
        if drift["not_stated"]:
            return unread(f"the latest disclosure states no share for {drift['not_stated']} recorded limit(s)")
        return clear(f"Within every recorded limit, disclosure of {_said(drift['as_of'])}")
    if kind in ("assets_growth", "assets_above"):
        series = screen["capacity"]["aum"]
        latest = series[-1] if series else None
        if latest is None:
            return unread("no assets figure is recorded")
        facts = {"aum": latest["aum"], "on": latest["on"], "document": latest["document"]}
        if kind == "assets_above":
            line = t * scheme_facts.CRORE
            if latest["aum"] > line:
                return firing(f"Assets {latest['shown']} on {_said(latest['on'])}, above {say(line)} ({latest['document']})", "above", facts)
            return clear(f"Assets {latest['shown']} on {_said(latest['on'])}")
        was, was_on = baseline.get("aum"), baseline.get("aum_on")
        if not was:
            return unread("no assets figure was on file when the thesis was written")
        if latest["on"] < was_on:
            return unread("no assets figure as late as the one the thesis was written on")
        grown = latest["aum"] / was - 1
        if grown * 100 >= t - 1e-9:
            return firing(f"Assets {latest['shown']} on {_said(latest['on'])}, up {grown * 100:.1f}% from {say(was)} on {_said(was_on)} "
                          f"({latest['document']})", f"from {was_on}", {**facts, "was": was, "was_on": was_on, "growth": round(grown, 4)})
        return clear(f"Assets {'up' if grown >= 0 else 'down'} {abs(grown) * 100:.1f}% since {_said(was_on)}")
    window = next(w for w in screen["windows"] if w["years"] == trigger["years"])
    ref = screen["reference"]
    years = trigger["years"]
    if ref is None:
        return unread("no reference is named for this scheme")
    if kind == "behind_reference":
        rolling = window["rolling"]
        if not rolling["assessed"]:
            return unread(rolling["reason"])
        against = rolling["against"]
        if not against or not against["assessed"]:
            return unread(against["reason"] if against else "the reference is not compared")
        behind = (against["reference_median"] - against["median"]) * 100
        line = (f"{years}-year rolling median {against['median'] * 100:.2f}% a year against {against['reference_median'] * 100:.2f}% for "
                f"the reference {ref['symbol']}, {against['windows']} windows to {_said(rolling['to_on'])}")
        if behind >= t - 1e-9:
            return firing(f"{line}: behind by {behind:.2f} points", ref["symbol"],
                          {"median": against["median"], "reference_median": against["reference_median"], "windows": against["windows"],
                           "reference": ref["symbol"], "to_on": rolling["to_on"]})
        return clear(line)
    capture = window["capture"]
    if not capture["assessed"]:
        return unread(capture["reason"])
    line = (f"{years}-year downside capture {capture['capture'] * 100:.1f}% against the reference {ref['symbol']}, "
            f"{capture['down_months']} falling months to {_said(capture['to_on'])}")
    if capture["capture"] * 100 > t + 1e-9:
        return firing(line, ref["symbol"], {"capture": capture["capture"], "down_months": capture["down_months"],
                                            "reference": ref["symbol"], "to_on": capture["to_on"]})
    return clear(line)


# -- Raising and refreshing watch items ---------------------------------------------------------------------------------

async def raise_items(session: AsyncSession, firm: Firm, *, instrument_id: uuid.UUID | None = None) -> dict:
    """Read each standing thesis's triggers against the recorded facts. Writes watch items only: one raised the day a
    trigger first fires, brought up to date while one stands open, marked cleared the day the facts stop showing it.
    A scheme under a recorded exit raises nothing."""
    out = {"read": 0, "raised": 0, "seen": 0, "cleared": 0}
    if not applies(firm):
        return out
    today = firm_time.today(firm)
    theses = await standing_theses(session, firm_id=firm.id)
    exiting = await under_exit(session, firm.id)
    ids = [i for i in theses if i not in exiting and (instrument_id is None or i == instrument_id)]
    if not ids:
        return out
    screens = await scheme_screen.screens(session, firm_id=firm.id, instrument_ids=ids, today=today)
    say = markets.money_for(firm)
    filed: dict[tuple, list] = {}
    for item, rows in await items_on_file(session, firm_id=firm.id):
        filed.setdefault((item.instrument_id, item.signature.split("|", 1)[0]), []).append((item, rows))
    for iid in ids:
        thesis = theses[iid]
        if iid not in screens:
            continue
        out["read"] += 1
        for trigger in thesis.triggers:
            key = trigger_key(trigger)
            reading = evaluate(trigger, thesis.baseline or {}, screens[iid], say)
            mine = filed.get((iid, key), [])
            if reading["state"] == "not_assessed":
                continue
            if reading["state"] == "clear":
                for item, _ in mine:
                    if item.cleared_on is None:
                        item.cleared_on = today
                        out["cleared"] += 1
                continue
            signature = f"{key}|{reading['evidence']}"
            facts = json.loads(json.dumps(reading["facts"], default=str))
            open_ = [item for item, rows in mine if item_state(rows) == "open"]
            if open_:
                item = open_[-1]    # the clock it was raised on keeps running
                item.signature, item.finding, item.facts = signature, reading["finding"], facts
                item.thesis_id, item.last_seen, item.cleared_on = thesis.id, today, None
                out["seen"] += 1
                continue
            last = mine[-1][0] if mine else None
            if last is not None and last.signature == signature and last.cleared_on is None:
                last.last_seen = today      # decided already, and the facts show nothing else
                out["seen"] += 1
                continue
            for item, _ in mine:
                if item.cleared_on is None:
                    item.cleared_on = today
            session.add(WatchItem(created_at=utcnow(), firm_id=firm.id, instrument_id=iid, thesis_id=thesis.id, kind=trigger["kind"],
                                  signature=signature, finding=reading["finding"], facts=facts, raised_on=today,
                                  due_on=today + timedelta(days=thesis.clock_days), last_seen=today))
            out["raised"] += 1
    await session.flush()
    return out


async def open_items(session: AsyncSession, firm: Firm, *, instrument_id: uuid.UUID | None = None) \
        -> list[tuple[WatchItem, list[WatchDisposition]]]:
    return [(i, d) for i, d in await items_on_file(session, firm_id=firm.id, instrument_id=instrument_id) if item_state(d) == "open"]


# -- Recording the file -----------------------------------------------------------------------------------------------

async def prepare_choice(session: AsyncSession, firm: Firm, role, *, segment=None, choice=None, reason=None, evidence=None) -> dict:
    _may_record(firm, role)
    seg = _pick(segment, SEGMENTS, "segment")
    picked = _pick(choice, CHOICES, "choice")
    why = _words(reason, 10, 600, "the research team's reason")
    found = parse_evidence(evidence, firm_time.today(firm))
    if not found:
        raise ResearchError("A segment is recorded as active or passive with its evidence: the report or note, its date and the finding.")
    before = (await standing_choices(session, firm_id=firm.id)).get(seg)
    if before is not None and (before.choice, before.reason, before.evidence) == (picked, why, found):
        raise ResearchError("That choice, reason and evidence are already on file for this segment.")
    return {"segment": seg, "choice": picked, "reason": why, "evidence": found, "before": before}


async def record_choice(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> SegmentChoice:
    ready = await prepare_choice(session, firm, role, **terms)
    row = SegmentChoice(created_at=utcnow(), firm_id=firm.id, segment=ready["segment"], choice=ready["choice"], reason=ready["reason"],
                        evidence=ready["evidence"], recorded_on=firm_time.today(firm), recorded_by=by[:200], recorded_by_role=str(role),
                        seq=(ready["before"].seq + 1) if ready["before"] else 1)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="segment_choice_recorded", actor=by, content={
        "segment": row.segment, "choice": row.choice, "reason": row.reason, "evidence": row.evidence})
    return row


async def find_scheme(session: AsyncSession, *, firm_id: uuid.UUID, ref) -> Instrument:
    try:
        return await scheme_facts.find(session, firm_id=firm_id, ref=ref)
    except scheme_facts.SchemeError as exc:
        raise ResearchError(str(exc))


async def prepare_thesis(session: AsyncSession, firm: Firm, role, *, symbol=None, role_in_portfolios=None, choice=None, segment=None,
                         why=None, would_end=None, risks=None, evidence=None, triggers=None, clock_days=None, review_due=None,
                         document=None) -> dict:
    """Everything recording would refuse, refused without writing, and what each trigger reads today."""
    _may_record(firm, role)
    inst = await find_scheme(session, firm_id=firm.id, ref=symbol)
    today = firm_time.today(firm)
    facts = await scheme_facts.facts_of(session, firm_id=firm.id, instrument_id=inst.id)
    recorded = facts.cap_segment or facts.debt_kind
    if segment in (None, "") and recorded is None:
        raise ResearchError(f"Say the segment, one of {', '.join(SEGMENTS)}: none is recorded for this scheme.")
    seg = _pick(segment, SEGMENTS, "segment") if segment not in (None, "") else recorded
    held_as = _pick(role_in_portfolios, ROLES, "role")
    picked = _pick(choice, CHOICES, "choice")
    argued = _words(why, 20, 600, "why the scheme is held")
    ends = _words(would_end, 10, 600, "what would end the case for it")
    risk = _words(risks, 10, 600, "the risks", required=False)
    own = parse_evidence(evidence, today)
    on_segment = (await standing_choices(session, firm_id=firm.id)).get(seg)
    rests_on = on_segment if on_segment is not None and on_segment.choice == picked else None
    if not own and rests_on is None:
        other = f" The {SEGMENTS[seg].lower()} segment is recorded as {on_segment.choice}." if on_segment is not None else ""
        raise ResearchError(f"A scheme is recorded as {picked} with its evidence: the report or note, its date and the finding."
                            f"{other} None is supplied here, so nothing is recorded without it.")
    watched = parse_triggers(triggers)
    try:
        days = int(str(clock_days).strip())
    except (TypeError, ValueError):
        raise ResearchError("Say in how many days a raised trigger is to be decided. There is no default.")
    if not 1 <= days <= MAX_CLOCK_DAYS:
        raise ResearchError(f"The days to decide a trigger are from 1 to {MAX_CLOCK_DAYS}.")
    due = _day(review_due, "the date the thesis is due for review")
    if due <= today:
        raise ResearchError("The review date must be after today.")
    named = _words(document, 5, 300, "the paper's name", required=False)
    baseline = {"manager_name": facts.manager_name,
                "manager_since": facts.manager_since.isoformat() if facts.manager_since else None,
                "aum": facts.aum, "aum_on": facts.aum_on.isoformat() if facts.aum_on else None}
    screen = await scheme_screen.screen_of(session, firm_id=firm.id, instrument_id=inst.id, today=today)
    say = markets.money_for(firm)
    readings = []
    for t in watched:
        r = evaluate(t, baseline, screen, say)
        readings.append({"label": trigger_label(t, say), "state": r["state"], "said": r["reason"] or r["finding"]})
    before = (await standing_theses(session, firm_id=firm.id)).get(inst.id)
    return {"instrument": inst, "segment": seg, "segment_from_facts": segment in (None, ""), "recorded_segment": recorded,
            "role": held_as, "choice": picked, "why": argued, "would_end": ends, "risks": risk, "evidence": own, "rests_on": rests_on,
            "on_segment": on_segment, "triggers": watched, "readings": readings, "clock_days": days, "review_due": due,
            "document": named, "baseline": baseline, "before": before, "version": (before.version + 1) if before else 1,
            "open_items": len(await open_items(session, firm, instrument_id=inst.id))}


async def record_thesis(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    ready = await prepare_thesis(session, firm, role, **terms)
    inst = ready["instrument"]
    row = ResearchThesis(
        created_at=utcnow(), firm_id=firm.id, instrument_id=inst.id, version=ready["version"], segment=ready["segment"],
        role=ready["role"], choice=ready["choice"], why=ready["why"], would_end=ready["would_end"], risks=ready["risks"],
        evidence=ready["evidence"], segment_choice_id=ready["rests_on"].id if ready["rests_on"] else None, triggers=ready["triggers"],
        clock_days=ready["clock_days"], review_due=ready["review_due"], baseline=ready["baseline"], document=ready["document"],
        written_on=firm_time.today(firm), recorded_by=by[:200], recorded_by_role=str(role))
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="research_thesis_recorded", actor=by, content={
        "symbol": inst.symbol, "version": row.version, "segment": row.segment, "role": row.role, "choice": row.choice, "why": row.why,
        "would_end": row.would_end, "evidence": row.evidence, "triggers": row.triggers, "clock_days": row.clock_days,
        "review_due": row.review_due.isoformat()})
    return ready


# -- Disposition ------------------------------------------------------------------------------------------------------

async def _ready_disposition(session: AsyncSession, firm: Firm, inst: Instrument, *, decision, reason, document=None,
                             next_review_on=None, item_ids=None) -> dict:
    today = firm_time.today(firm)
    waiting = await open_items(session, firm, instrument_id=inst.id)
    if item_ids is not None:
        wanted = {str(i) for i in item_ids}
        waiting = [(i, d) for i, d in waiting if str(i.id) in wanted]
    if not waiting:
        raise ResearchError(f"No watch trigger on {inst.symbol} is waiting to be decided.")
    picked = _pick(decision, DECISIONS, "decision")
    why = " ".join(str(reason or "").split())
    if not 5 <= len(why) <= 1000:
        raise ResearchError("Dispositioning a watch trigger needs the reason, in the decider's words (5 to 1000 characters). Ask for it.")
    named = _words(document, 5, 300, "the minute or note", required=False)
    was = (await shelf.decisions(session, firm.id)).get(inst.id)
    status = was.status if was else None
    following = None
    if next_review_on not in (None, ""):
        if picked == "keep":
            raise ResearchError("Keeping changes nothing on the shelf, so it takes no next review date. Record the shelf decision for that.")
        following = _day(next_review_on, "the next review")
        if following <= today:
            raise ResearchError("The next review must be after today.")
    elif was is not None and was.next_review_on is not None and was.next_review_on > today:
        following = was.next_review_on
    if picked == "watch":
        if status == "closed":
            raise ResearchError(f"{inst.symbol} is closed to new money, and moving it to watch would reopen purchases. Keep it as it "
                                "stands or exit it.")
        if status is None and shelf.enforced(firm):
            raise ResearchError(f"Approved products only is on and {inst.symbol} has no shelf decision, so watch would open purchases. "
                                "Record the shelf decision first.")
    if picked == "keep":
        becomes = status
    else:
        becomes = "watch" if picked == "watch" else "closed"
    moves = picked != "keep" and (becomes != status or (next_review_on not in (None, "")))
    households = await product_exit.holder_households(session, firm, inst) if picked == "exit" else []
    return {"instrument": inst, "items": waiting, "decision": picked, "reason": why, "document": named, "was": was, "status": status,
            "becomes": becomes, "moves_shelf": moves, "next_review_on": following, "households": households, "today": today}


async def prepare_disposition(session: AsyncSession, firm: Firm, role, *, symbol=None, decision=None, reason=None, document=None,
                              next_review_on=None, item_ids=None) -> dict:
    """Everything deciding would refuse, refused without writing, and what it would change."""
    if not applies(firm):
        raise ResearchError("The research file is kept for an Indian firm's mutual fund schemes.")
    try:
        decision_rights.check(role, AGENT, "approve")
    except (decision_rights.DecisionForbidden, ValueError) as exc:
        raise ResearchError(str(exc))
    inst = await find_scheme(session, firm_id=firm.id, ref=symbol)
    return await _ready_disposition(session, firm, inst, decision=decision, reason=reason, document=document,
                                    next_review_on=next_review_on, item_ids=item_ids)


async def refusal(session: AsyncSession, firm: Firm, rec: Recommendation, *, note: str | None, changed: dict | None = None) -> str | None:
    """Why approving a watch proposal would record nothing, refused before it is decided. None for any other agent."""
    if str(rec.agent_key) != AGENT:
        return None
    payload = {**(rec.payload or {}), **(changed or {})}
    inst = await session.get(Instrument, rec.subject_id) if rec.subject_id else None
    if inst is None or inst.firm_id != firm.id:
        return "The scheme this proposal is about is not on file."
    try:
        await _ready_disposition(session, firm, inst, decision=payload.get("disposition"), reason=note,
                                 item_ids=[i["id"] for i in payload.get("items") or []])
    except ResearchError as exc:
        return str(exc)
    return None


async def _exit_tasks(session: AsyncSession, firm: Firm, inst: Instrument, ready: dict, *, due: date, by_user: uuid.UUID | None) -> list[str]:
    """One task for each household the exit reaches, for its recorded adviser; none where one is already open."""
    made = []
    for h in ready["households"]:
        title = f"Plan the exit of {inst.name} with {h['household']}"[: task_rules.TITLE_MAX]
        already = (await session.execute(select(func.count(Task.id)).where(
            Task.firm_id == firm.id, Task.household_id == h["household_id"], Task.source == AGENT, Task.title == title,
            Task.status == TaskStatus.OPEN))).scalar()
        if already:
            continue
        holds = f"{h['units']:,.3f} units held" if h["units"] else "no units held"
        detail = (f"Research recorded an exit on {firm_time.spoken(ready['today'])}: {ready['reason']} {holds}"
                  + ("; a SIP is registered into it, which only the client's instruction ends" if h["sip"] else "")
                  + ". Nothing has been sold: any sale or transfer is decided with the client.")
        task = Task(firm_id=firm.id, household_id=h["household_id"], title=title, detail=detail, status=TaskStatus.OPEN, source=AGENT,
                    subject_label=h["household"], due_date=due, assigned_to=h["adviser_id"],
                    assigned_by=by_user if h["adviser_id"] else None)
        session.add(task)
        await session.flush()
        made.append(str(task.id))
    return made


async def disposition(session: AsyncSession, firm: Firm, role, *, by: str, user_id: uuid.UUID | None = None,
                      recommendation_id: uuid.UUID | None = None, symbol=None, decision=None, reason=None, document=None,
                      next_review_on=None, item_ids=None) -> dict:
    """Decide the open watch items on one scheme: record it, move the shelf where the decision says, and for an exit
    give each holding household's adviser a task. Sells and places nothing. From the conversation (no proposal named),
    an open watch proposal on the scheme is closed once nothing is left to decide."""
    from app.atlas import proposals

    ready = await prepare_disposition(session, firm, role, symbol=symbol, decision=decision, reason=reason, document=document,
                                      next_review_on=next_review_on, item_ids=item_ids)
    inst, today = ready["instrument"], ready["today"]
    shelf_row = None
    if ready["moves_shelf"]:
        was = ready["was"]
        paper = ready["document"] or f"Research file: watch decision of {firm_time.spoken(today)}"
        # What the standing decision says of the product itself is carried, so a watch or exit lifts no gate.
        shelf_row = await shelf.record_decision(
            session, firm.id, by=by[:200], role=str(role), symbol=inst.symbol, status=ready["becomes"], rationale=ready["reason"],
            document=paper, reviewed_on=today, next_review_on=ready["next_review_on"],
            minimum_class=was.minimum_class if was else None, family=was.family if was else None,
            share_class=was.share_class if was else None,
            expense_ratio=float(was.expense_ratio) if was is not None and was.expense_ratio is not None else None)
    task_ids: list[str] = []
    if ready["decision"] == "exit":
        thesis = (await standing_theses(session, firm_id=firm.id)).get(inst.id)
        days = thesis.clock_days if thesis else max((i.due_on - i.raised_on).days for i, _ in ready["items"])
        task_ids = await _exit_tasks(session, firm, inst, ready, due=today + timedelta(days=days), by_user=user_id)
    standing_id = (shelf_row.id if shelf_row else ready["was"].id if ready["was"] is not None and ready["decision"] != "keep" else None)
    for n, (item, rows) in enumerate(ready["items"]):
        session.add(WatchDisposition(
            created_at=utcnow(), firm_id=firm.id, item_id=item.id, seq=(rows[-1].seq + 1) if rows else 1, decision=ready["decision"],
            reason=ready["reason"], document=ready["document"], decided_on=today, decided_by=by[:200], decided_by_role=str(role),
            recommendation_id=recommendation_id, shelf_decision_id=standing_id, moved_shelf=shelf_row is not None,
            task_ids=task_ids if n == 0 else []))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="watch_disposition_recorded", actor=by, recommendation_id=recommendation_id,
                              content={"symbol": inst.symbol, "decision": ready["decision"], "reason": ready["reason"],
                                       "triggers": [i.finding for i, _ in ready["items"]], "shelf_was": ready["status"],
                                       "shelf_now": ready["becomes"], "tasks": len(task_ids)})
    closed = []
    if recommendation_id is None and not await open_items(session, firm, instrument_id=inst.id):
        for rec in (await session.execute(select(Recommendation).where(
                Recommendation.firm_id == firm.id, Recommendation.agent_key == AGENT, Recommendation.subject_id == inst.id,
                Recommendation.status == RecommendationStatus.PROPOSED).with_for_update())).scalars().all():
            await proposals.expire(session, rec, run_id=None, reason=f"{DECISIONS[ready['decision']]} was recorded from the conversation.")
            closed.append(str(rec.id))
    return {**ready, "shelf_decision_id": shelf_row.id if shelf_row else None, "task_ids": task_ids, "closed_proposals": closed}


async def withdraw(session: AsyncSession, firm: Firm, recommendation_id: uuid.UUID, *, by: str, role: str) -> dict:
    """Take back what approving a proposal recorded: its items reopen on the clock they were raised on, and its open
    tasks are dismissed. A shelf decision it added stays on file, for research to record the next one."""
    today = firm_time.today(firm)
    reopened = dismissed = 0
    shelf_left = False
    for item, rows in await items_on_file(session, firm_id=firm.id):
        last = rows[-1] if rows else None
        if last is None or last.recommendation_id != recommendation_id or last.decision == "withdrawn":
            continue
        shelf_left = shelf_left or last.moved_shelf
        for task_id in last.task_ids or []:
            task = await session.get(Task, uuid.UUID(task_id))
            if task is not None and str(task.status) == TaskStatus.OPEN.value:
                task.status = TaskStatus.DISMISSED
                dismissed += 1
        session.add(WatchDisposition(created_at=utcnow(), firm_id=firm.id, item_id=item.id, seq=last.seq + 1, decision="withdrawn",
                                     reason="The decision on the proposal was rolled back.", decided_on=today, decided_by=by,
                                     decided_by_role=role, recommendation_id=recommendation_id, task_ids=[]))
        reopened += 1
    await session.flush()
    return {"reopened": reopened, "tasks_dismissed": dismissed, "shelf_left": shelf_left}


# -- Views ----------------------------------------------------------------------------------------------------------------

def _choice_view(row: SegmentChoice) -> dict:
    return {"segment": row.segment, "segment_label": SEGMENTS.get(row.segment, row.segment), "choice": row.choice,
            "choice_label": CHOICES[row.choice], "reason": row.reason, "evidence": row.evidence,
            "recorded_on": row.recorded_on.isoformat(), "recorded_by": row.recorded_by}


async def _held(session: AsyncSession, firm_id: uuid.UUID) -> dict[uuid.UUID, int]:
    rows = (await session.execute(select(Holding.instrument_id, func.count(Holding.id)).where(
        Holding.firm_id == firm_id, Holding.quantity > 0).group_by(Holding.instrument_id))).all()
    return {i: int(n) for i, n in rows}


def _frame(firm: Firm, role) -> dict:
    return {"applies": applies(firm), "today": firm_time.today(firm).isoformat(), "can_record": role in RECORDERS,
            "note": EVIDENCE_NOTE, "not_modelled": NOT_MODELLED}


async def view(session: AsyncSession, firm: Firm, inst: Instrument, *, role) -> dict:
    """One scheme's research file: the thesis in force with its evidence, what each trigger reads today, and each watch
    item with its clock. Reads only: nothing is raised by looking."""
    today = firm_time.today(firm)
    say = markets.money_for(firm)
    history = await thesis_history(session, firm_id=firm.id, instrument_id=inst.id)
    thesis = history[-1] if history else None
    choices = await standing_choices(session, firm_id=firm.id)
    decision = (await shelf.decisions(session, firm.id)).get(inst.id)
    items = [item_view(i, d, today, inst) for i, d in await items_on_file(session, firm_id=firm.id, instrument_id=inst.id)]
    items.sort(key=lambda i: (i["state"] != "open", i["due_on"] if i["state"] == "open" else "", i["raised_on"]))
    written = None
    if thesis is not None:
        screen = await scheme_screen.screen_of(session, firm_id=firm.id, instrument_id=inst.id, today=today)
        triggers = []
        for t in thesis.triggers:
            r = evaluate(t, thesis.baseline or {}, screen, say)
            triggers.append({"kind": t["kind"], "label": trigger_label(t, say), "state": r["state"], "said": r["reason"] or r["finding"]})
        rests = await session.get(SegmentChoice, thesis.segment_choice_id) if thesis.segment_choice_id else None
        written = {
            "version": thesis.version, "segment": thesis.segment, "segment_label": SEGMENTS.get(thesis.segment, thesis.segment),
            "role": thesis.role, "role_label": ROLES[thesis.role], "choice": thesis.choice, "choice_label": CHOICES[thesis.choice],
            "why": thesis.why, "would_end": thesis.would_end, "risks": thesis.risks,
            "evidence": thesis.evidence, "rests_on_segment": _choice_view(rests) if rests else None, "triggers": triggers,
            "clock_days": thesis.clock_days, "review_due": thesis.review_due.isoformat(), "review_past": thesis.review_due < today,
            "document": thesis.document, "written_on": thesis.written_on.isoformat(), "recorded_by": thesis.recorded_by,
        }
    now = choices.get(thesis.segment) if thesis else None
    exiting = inst.id in await under_exit(session, firm.id)
    return {**_frame(firm, role), "symbol": inst.symbol, "name": inst.name, "thesis": written,
            "segment_choice": _choice_view(now) if now else None,
            "differs_from_segment": bool(now and thesis and now.choice != thesis.choice),
            "shelf": {"status": decision.status if decision else "not_reviewed",
                      "next_review_on": decision.next_review_on.isoformat() if decision and decision.next_review_on else None},
            "under_exit": exiting, "items": items, "open": sum(1 for i in items if i["state"] == "open"),
            "past_clock": sum(1 for i in items if i["past_clock"]), "holdings": (await _held(session, firm.id)).get(inst.id, 0),
            "history": [{"version": t.version, "written_on": t.written_on.isoformat(), "recorded_by": t.recorded_by,
                         "choice": CHOICES[t.choice]} for t in reversed(history)]}


async def overview(session: AsyncSession, firm: Firm, *, role) -> dict:
    """Every scheme held or on file, whether it has a thesis, and the watch items waiting, oldest clock first."""
    frame = _frame(firm, role)
    if not frame["applies"]:
        return {**frame, "schemes": [], "segments": [], "watch": []}
    today = firm_time.today(firm)
    theses = await standing_theses(session, firm_id=firm.id)
    held = await _held(session, firm.id)
    decided = await shelf.decisions(session, firm.id)
    exiting = await under_exit(session, firm.id)
    by_id = {i.id: i for i in await scheme_facts.schemes(session, firm_id=firm.id)}
    watch: list[dict] = []
    for item, rows in await items_on_file(session, firm_id=firm.id):
        if item_state(rows) == "open" and item.instrument_id in by_id:
            watch.append(item_view(item, rows, today, by_id[item.instrument_id]))
    watch.sort(key=lambda i: (i["due_on"], i["symbol"]))
    schemes = []
    for iid, inst in by_id.items():
        thesis = theses.get(iid)
        mine = [w for w in watch if w["symbol"] == inst.symbol]
        if thesis is None and iid not in held and not mine:
            continue
        schemes.append({
            "symbol": inst.symbol, "name": inst.name, "holdings": held.get(iid, 0), "thesis": thesis is not None,
            "version": thesis.version if thesis else None,
            "segment": SEGMENTS.get(thesis.segment, thesis.segment) if thesis else None,
            "role": ROLES[thesis.role] if thesis else None, "choice": CHOICES[thesis.choice] if thesis else None,
            "review_due": thesis.review_due.isoformat() if thesis else None,
            "review_past": bool(thesis and thesis.review_due < today), "triggers": len(thesis.triggers) if thesis else 0,
            "open": len(mine), "past_clock": sum(1 for w in mine if w["past_clock"]),
            "shelf_status": decided[iid].status if iid in decided else "not_reviewed", "under_exit": iid in exiting})
    schemes.sort(key=lambda s: (-s["past_clock"], -s["open"], not s["holdings"], s["thesis"], s["symbol"]))
    choices = await standing_choices(session, firm_id=firm.id)
    return {**frame, "schemes": schemes, "segments": [_choice_view(choices[k]) for k in SEGMENTS if k in choices], "watch": watch,
            "held": sum(1 for s in schemes if s["holdings"]), "held_without_thesis": sum(1 for s in schemes if s["holdings"] and not s["thesis"]),
            "reviews_past": sum(1 for s in schemes if s["review_past"]), "open": len(watch),
            "past_clock": sum(1 for w in watch if w["past_clock"]), "exiting": sum(1 for s in schemes if s["under_exit"])}
