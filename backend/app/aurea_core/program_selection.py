"""The program-selection file (B-440, L200-3 India sections 4 and 9): every program considered for a household, with
where it stands (chosen, shortlisted, deferred or declined) and why, and a request to refresh it when a gate is crossed.

Choosing a program is advice, so what was rejected is on file beside what was chosen. Every rung of the ladder takes a
status and a reason in the adviser's words; a program may carry further lines for a named product or a provider's
proposal (PMS deferred, one bank's PMS declined). The file is added and never edited: a change is the next version.
Only an adviser or paraplanner records, on the same terms as the advice file (`advice_file`), and the pre-advice gate
applies to a new record. A client reads none of it.

Nothing here is a rule of its own about who may buy what. A ticket-size minimum is `product_gates` (the SIF one read
per holder, as it reads it), a named product answers to `shelf.barred` and to the fee-only rule of
`product_distribution`, and the firm's licences decide who places a program (`licences`). A program below its minimum
is never "chosen"; with no asset figure on file it needs a fact first, which is not a no. A category that opens is
never a recommendation.

The gates are read on the day a version is recorded and kept with it. `raise_due` (the worker) compares them with
today's and raises one task for the household's recorded adviser for each gate whose state differs, once per version.
A gate that needs a fact today raises nothing. It changes no file, mandate or order.

A version also keeps the cost comparison as it stood the day it was recorded (`program_costs.compare`, B-441), worked on
the amount, model or mix the person gave, else the recorded assets and the models followed. A later cost document or
expense ratio changes what is read today and never what is on a version.

**Reading it from another module** (program cost stacks, the construction scoreboard):
`current(session, household_id, firm_id=...)` is the version in force, or None; `one(session, selection_id,
firm_id=...)` is any version. Both return `{id, household_id, version, decided_on, document, assets, gates, standing:
{program: status}, options: [{id, program, program_label, status, reason, product, instrument_id, symbol,
derivative_statement, quote_reference}], recorded_by, recorded_by_role}`. `PROGRAMS` names the ladder in order.
"""
from __future__ import annotations

import copy
import uuid
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import (advice_file, advisers, firm_time, law_figures, licences, pre_advice, product_distribution,
                            product_gates, shelf, tasks)
from app.models.engagement import Task
from app.models.enums import TaskStatus
from app.models.graph import Household, Mandate, Person
from app.models.portfolio import Instrument
from app.models.program_selection import OPTION_STATUSES, PROGRAM_KEYS, ProgramOption, ProgramSelection
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = advice_file.RECORDERS
READERS = advice_file.READERS
REFUSED_ROLE = "The program-selection file is recorded by an adviser or paraplanner."

# The ladder, in order. `categories` are product_gates' own: a program with none has no ticket-size minimum kept for it.
# `placed_by` are the licences under which the firm itself may place it, as the L200-3 module reads (not reviewed).
PROGRAMS: dict[str, dict] = {
    "mf_model": {"label": "Mutual fund model portfolio", "categories": (),
                 "placed_by": ("investment_adviser", "mutual_fund_distributor"), "own_service": True},
    "ria_direct": {"label": "Adviser-led direct portfolio", "categories": (),
                   "placed_by": ("investment_adviser",), "own_service": True},
    "sif": {"label": "Specialised Investment Fund", "categories": ("sif",),
            "placed_by": ("investment_adviser", "mutual_fund_distributor"), "own_service": False},
    "pms": {"label": "Portfolio Management Service", "categories": ("pms",),
            "placed_by": ("pms_discretionary", "pms_non_discretionary"), "own_service": False},
    "aif_1_2": {"label": "AIF Category I or II", "categories": ("aif_1", "aif_2"), "placed_by": (), "own_service": False},
    "aif_3": {"label": "AIF Category III", "categories": ("aif_3",), "placed_by": (), "own_service": False},
}
assert tuple(PROGRAMS) == PROGRAM_KEYS
ALIASES = {"mf_models": "mf_model", "mutual_fund_model": "mf_model", "ria": "ria_direct", "aif_1": "aif_1_2", "aif_2": "aif_1_2",
           "aif_i_ii": "aif_1_2", "aif_iii": "aif_3"}
STATUS_TEXT = {"chosen": "Chosen", "shortlisted": "Shortlisted", "deferred": "Deferred", "declined": "Declined"}
# A SIF line that keeps the strategy in play says, in the file, what it does with derivatives.
STATEMENT_NEEDED = ("chosen", "shortlisted")
# B-537: and a SIF line that is chosen carries two structured items beside the statement: the client understood shorting, and
# understood that an interval or closed structure redeems only in its windows. The adviser records each from the client's file;
# nothing here works either out. A shortlisted line may carry them, and one that says no is the work still to do.
SUITABILITY_ITEMS = {"shorting_understood": "that the strategy goes short", "interval_liquidity_understood": "the strategy's redemption windows"}
GATE_NOW = {product_gates.OPEN: "now opens", product_gates.BELOW: "is now below its minimum"}
GATE_WAS = {product_gates.OPEN: "it opened", product_gates.BELOW: "it was below its minimum", product_gates.NEEDS: "no asset figure was on file"}
TASK_SOURCE = "program_refresh"
NOT_ADVICE = "A category that opens is a category the household may be offered, never a recommendation to buy it."
PLACING_NOTE = "Which licence places which program is the product's reading, not reviewed by counsel."
NOT_ON_FILE = "No selection on file does not mean no program was ever considered."
NOT_INDIA = "The program ladder and its selection file are kept for an Indian firm."


class ProgramError(ValueError):
    """A selection that cannot be recorded or read, with the reason."""


def applies(firm: Firm | None) -> bool:
    return product_gates.applies(firm)


def execution(firm: Firm, program: str) -> dict:
    """Whether the firm's licences let it place a program itself. A firm with no licence on file is told nothing."""
    held = licences.held(firm)
    if not held:
        return {"state": "no_licence", "licences": [], "said": "No licence is on file for the firm, so nothing is said about who places it"}
    by = [l for l in held if l.key in PROGRAMS[program]["placed_by"] and l.may_execute]
    if not by:
        return {"state": "elsewhere", "licences": [],
                "said": "No licence on file for the firm places it: the firm may advise on it, and the client or the provider carries it out"}
    names = [l.name for l in by]
    consent = " and each trade takes the client's consent" if all(l.per_trade_consent for l in by) else ""
    return {"state": "firm", "licences": names, "said": f"The firm may place it under {' or '.join(names)}{consent}"}


async def _mandates(session: AsyncSession, firm: Firm, household_id: uuid.UUID) -> list[Mandate]:
    rows = (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id, Mandate.is_active.is_(True))
                                  .order_by(Mandate.name))).scalars().all()
    return [m for m in rows if await pre_advice.household_of_mandate(session, m) == household_id]


async def gates_today(session: AsyncSession, firm: Firm, household_id: uuid.UUID) -> tuple[dict, dict]:
    """The household's recorded assets and each gated program's state today, as `product_gates` reads them. The SIF
    minimum is read per holder where a mandate holder is on file, as an order into one would be."""
    view = await product_gates.open_to(session, firm, household_id)
    rows = {r["category"]: r for r in view["categories"]}
    holders = {str(m.person_id) for m in await _mandates(session, firm, household_id) if m.person_id}
    gates: dict[str, dict] = {}
    for key, spec in PROGRAMS.items():
        if not spec["categories"]:
            continue
        category = spec["categories"][0]
        row = rows[category]
        state, assets, said = row["state"], row["assets"], row["said"].replace(product_gates.CATEGORIES[category]["label"], spec["label"])
        lines = [h for h in view["sif_by_holder"] if h["person_id"] in holders] if key == "sif" else []
        if lines:
            order = (product_gates.OPEN, product_gates.NEEDS, product_gates.BELOW)
            best = sorted(lines, key=lambda h: (order.index(h["state"]), -(h["assets"] or 0)))[0]
            state, assets, said = best["state"], best["assets"], f"{best['person']}: {best['said']}"
        gates[key] = {"state": state, "state_text": product_gates.STATE_TEXT[state], "label": spec["label"], "minimum": row["minimum"],
                      "figure": row["figure"], "assets": assets, "said": said}
    return view["assets"], gates


def crossings(recorded: dict, now: dict) -> list[dict]:
    """Each gate whose state today differs from the one kept with the file. A gate needing a fact today is not crossed."""
    out = []
    for program, gate in now.items():
        was = (recorded.get(program) or {}).get("state")
        if was is None or gate["state"] == product_gates.NEEDS or gate["state"] == was:
            continue
        out.append({"program": program, "label": gate["label"], "was": was, "now": gate["state"], "minimum": gate["minimum"],
                    "said": gate["said"]})
    return out


# ── Recording ───────────────────────────────────────────────────────────────

def _words(value: Any, most: int, label: str) -> str | None:
    text = str(value or "").strip()
    if len(text) > most:
        raise ProgramError(f"{label} is at most {most} characters.")
    return text or None


def _yes_no(value: Any, key: str) -> bool | None:
    """One structured suitability item as given: yes, no, or not recorded (None)."""
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        return value
    said = str(value).strip().lower()
    if said in ("true", "yes", "y", "1"):
        return True
    if said in ("false", "no", "n", "0"):
        return False
    raise ProgramError(f"{key} is yes or no, as the client's file shows it.")


def _lines(raw: Any) -> list[dict]:
    """The lines as given, checked for shape: each a program, a status and why, and every program present."""
    if not isinstance(raw, list) or not raw:
        raise ProgramError("Give each program with its status and reason: " + ", ".join(PROGRAMS) + ".")
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ProgramError("Give each line as a program, a status and a reason.")
        said = str(item.get("program") or "").strip().lower().replace("-", "_").replace(" ", "_").replace("/", "_")
        program = ALIASES.get(said, said)
        if program not in PROGRAMS:
            raise ProgramError(f"A program is one of: {', '.join(PROGRAMS)}.")
        label = PROGRAMS[program]["label"]
        status = str(item.get("status") or "").strip().lower()
        if status not in OPTION_STATUSES:
            raise ProgramError(f"{label} needs a status: {', '.join(OPTION_STATUSES)}.")
        reason = _words(item.get("reason") or item.get("why"), 2000, "A reason")
        if not reason or len(reason) < 5:
            raise ProgramError(f"Say why {label} is {status}: the reason goes in the file.")
        product = _words(item.get("product"), 200, "A product's name")
        symbol = _words(item.get("symbol"), 200, "A symbol")
        mark = (program, (symbol or product or "").lower())
        if mark in seen:
            raise ProgramError(f"{label} is given twice for the same product: one line for each.")
        seen.add(mark)
        out.append({"program": program, "status": status, "reason": reason, "product": product, "symbol": symbol,
                    "derivative_statement": _words(item.get("derivative_statement"), 2000, "The derivative statement"),
                    **{k: _yes_no(item.get(k), k) for k in SUITABILITY_ITEMS},
                    "quote_reference": _words(item.get("quote_reference"), 200, "A quote reference")})
    missing = [spec["label"] for key, spec in PROGRAMS.items() if key not in {l["program"] for l in out}]
    if missing:
        raise ProgramError(f"Every program on the ladder needs a status and a reason. Not given: {', '.join(missing)}.")
    out.sort(key=lambda l: PROGRAM_KEYS.index(l["program"]))
    return out


async def _check_line(session: AsyncSession, firm: Firm, household_id: uuid.UUID, line: dict, gates: dict, mandates: list[Mandate]) -> None:
    """What the line's own program and product refuse, from the modules that already hold each rule."""
    program, spec = line["program"], PROGRAMS[line["program"]]
    label = spec["label"]
    inst: Instrument | None = None
    category = None
    if line["symbol"]:
        try:
            inst = await product_distribution.instrument(session, firm.id, line["symbol"])
        except product_distribution.DistributionError as exc:
            raise ProgramError(f"{exc} Give a product that is not on file in `product`, without a symbol.")
        category = await product_gates.category_of(session, firm, inst.id)
        if category and category not in spec["categories"]:
            raise ProgramError(f"{inst.symbol} is on the shelf as {product_gates.CATEGORIES[category]['label']}, not {label}.")
        line["symbol"], line["product"] = inst.symbol, line["product"] or inst.name[:200]
    line["instrument_id"] = inst.id if inst else None
    if program == "sif" and line["status"] in STATEMENT_NEEDED and len(line["derivative_statement"] or "") < 10:
        raise ProgramError(f"A {label} that is {line['status']} needs the derivative statement for the suitability file, "
                           "in the adviser's words: SIF strategies use derivatives.")
    if program != "sif" and any(line.get(k) is not None for k in SUITABILITY_ITEMS):
        raise ProgramError(f"{label} takes no SIF suitability items: shorting and interval liquidity are a SIF's.")
    if program == "sif" and line["status"] == "chosen":
        missing = [k for k in SUITABILITY_ITEMS if line.get(k) is None]
        if missing:
            raise ProgramError(f"A {label} that is chosen needs the suitability items from the client's file, yes or no: "
                               "shorting_understood and interval_liquidity_understood (not recorded: "
                               + ", ".join(missing) + ").")
        no = [said for k, said in SUITABILITY_ITEMS.items() if line.get(k) is False]
        if no:
            raise ProgramError(f"{label} cannot be chosen while the file says the client has not understood {' or '.join(no)}. "
                               "Record it as shortlisted or deferred, with the reason.")
    if line["status"] != "chosen":
        return
    placing = execution(firm, program)
    if spec["own_service"] and placing["state"] == "elsewhere":
        raise ProgramError(f"{label} cannot be chosen: no licence on file lets the firm run it.")
    if inst is not None:
        market = await product_distribution.target_market(session, firm.id, inst.id)
        if market and market.conflict == "third_party_payment" and product_distribution.fee_only(firm):
            raise ProgramError(f"{inst.symbol} cannot be chosen: the firm is a fee-only adviser, and offers no product it is paid to distribute.")
        if mandates:
            bars = [(await shelf.barred(session, firm, m)).get(inst.id) for m in mandates]
            if all(bars):
                raise ProgramError(f"{inst.symbol} cannot be chosen: it is {bars[0]}.")
        else:
            decision = (await shelf.decisions(session, firm.id)).get(inst.id)
            if decision is not None and decision.status == "closed":
                raise ProgramError(f"{inst.symbol} cannot be chosen: it is closed to new money by the research team.")
    gate = gates.get(program)
    if gate and gate["state"] == product_gates.BELOW:
        # A product's own lower minimum (a manager's employee) is product_gates' to say.
        if inst is not None and category:
            for person_id in {m.person_id for m in mandates if m.person_id}:
                got = await product_gates.line_for(session, firm, inst, household_id=household_id, person_id=person_id, category=category)
                if got and got["state"] == product_gates.OPEN:
                    return
        raise ProgramError(f"{label} cannot be chosen: {gate['said']}. Record it as shortlisted, deferred or declined, with the reason.")


async def _latest(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID) -> ProgramSelection | None:
    return (await session.execute(select(ProgramSelection).where(
        ProgramSelection.firm_id == firm_id, ProgramSelection.household_id == household_id)
        .order_by(ProgramSelection.version.desc()).limit(1))).scalars().first()


async def prepare(session: AsyncSession, firm_id: uuid.UUID, *, role: str | None, household_id: Any, programs: Any, document: Any,
                  decided_on: Any = None, cost_amount: Any = None, cost_model: Any = None, cost_lines: Any = None) -> dict:
    """Everything recording would refuse, refused without writing, and what would be recorded."""
    if role is None or str(role) not in RECORDERS:
        raise ProgramError(REFUSED_ROLE)
    firm = await session.get(Firm, firm_id)
    if not applies(firm):
        raise ProgramError(NOT_INDIA)
    try:
        hid = uuid.UUID(str(household_id))
    except (TypeError, ValueError):
        raise ProgramError("household_id must be an id from a read tool.")
    household = await session.get(Household, hid)
    if household is None or household.firm_id != firm.id:
        raise ProgramError("That household is not in this firm.")
    if household.left_on is not None:
        raise ProgramError(f"{household.name} has left the firm; a new selection is not recorded for them.")
    held = await pre_advice.household_refusal(session, firm, household.id)
    if held:
        raise ProgramError(held)
    today = firm_time.today(firm)
    try:
        decided = date.fromisoformat(str(decided_on).strip()[:10]) if decided_on not in (None, "") else today
    except ValueError:
        raise ProgramError("decided_on must be a date, YYYY-MM-DD.")
    if decided > today:
        raise ProgramError("A selection is recorded once it is made, not before.")
    prior = await _latest(session, firm.id, household.id)
    if prior is not None and decided < prior.decided_on:
        raise ProgramError(f"Version {prior.version} was decided on {prior.decided_on.isoformat()}; a new one is not decided before it.")
    shown = _words(document, 2000, "The document")
    if not shown or len(shown) < 5:
        raise ProgramError("Name the document that shows the selection: a signed paper, a file note or a meeting record.")
    lines = _lines(programs)
    assets, gates = await gates_today(session, firm, household.id)
    mandates = await _mandates(session, firm, household.id)
    for line in lines:
        await _check_line(session, firm, household.id, line, gates, mandates)
    # B-441: the comparison as it stands today, kept with the version. Imported here because program_costs reads this module.
    from app.aurea_core import counsel_review, program_costs

    try:
        compared = await program_costs.compare(session, firm.id, household_id=household.id, amount=cost_amount, model=cost_model,
                                               lines=cost_lines, standing=standing(lines))
    except program_costs.CostError as exc:
        raise ProgramError(str(exc))
    await counsel_review.annotate(session, firm, compared)    # each law figure keeps the mark it was shown with
    return {"costs": {k: v for k, v in compared.items() if k != "message"},"household": household, "firm": firm, "decided_on": decided, "document": shown, "lines": lines,
            "assets": {**assets, "read_on": today.isoformat()}, "gates": gates, "version": (prior.version if prior else 0) + 1,
            "prior": prior}


async def record(session: AsyncSession, firm_id: uuid.UUID, *, recorded_by: str, role: str | None, **terms) -> dict:
    """Add the household's next version of the file. Edits nothing, places nothing and sends nothing."""
    ready = await prepare(session, firm_id, role=role, **terms)
    row = ProgramSelection(firm_id=firm_id, household_id=ready["household"].id, version=ready["version"], decided_on=ready["decided_on"],
                           document=ready["document"], assets=ready["assets"], gates=ready["gates"], cost_comparison=ready["costs"],
                           recorded_by=recorded_by, recorded_by_role=str(role))
    session.add(row)
    await session.flush()
    for position, line in enumerate(ready["lines"]):
        session.add(ProgramOption(firm_id=firm_id, selection_id=row.id, position=position, program=line["program"], status=line["status"],
                                  reason=line["reason"], product=line["product"], instrument_id=line["instrument_id"],
                                  derivative_statement=line["derivative_statement"], quote_reference=line["quote_reference"],
                                  shorting_understood=line["shorting_understood"],
                                  interval_liquidity_understood=line["interval_liquidity_understood"]))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="program_selection_recorded", actor=recorded_by, content={
        "selection_id": str(row.id), "household_id": str(row.household_id), "version": row.version,
        "programs": [{"program": l["program"], "status": l["status"]} for l in ready["lines"]],
        "sif_suitability": [{"product": l["product"], **{k: l[k] for k in SUITABILITY_ITEMS}} for l in ready["lines"] if l["program"] == "sif"]})
    return await one(session, row.id, firm_id=firm_id)


# ── Reading ─────────────────────────────────────────────────────────────────

def standing(options: list[dict]) -> dict[str, str]:
    """Where each program stands: the strongest of its lines."""
    out: dict[str, str] = {}
    for key in PROGRAMS:
        mine = [o["status"] for o in options if o["program"] == key]
        if mine:
            out[key] = min(mine, key=OPTION_STATUSES.index)
    return out


async def _view(session: AsyncSession, row: ProgramSelection) -> dict:
    rows = (await session.execute(select(ProgramOption).where(ProgramOption.selection_id == row.id)
                                  .order_by(ProgramOption.position))).scalars().all()
    ids = {o.instrument_id for o in rows if o.instrument_id}
    symbols = {i.id: i.symbol for i in (await session.execute(select(Instrument).where(Instrument.id.in_(ids)))).scalars().all()} if ids else {}
    options = [{"id": str(o.id), "program": o.program, "program_label": PROGRAMS[o.program]["label"], "status": o.status, "reason": o.reason,
                "product": o.product, "instrument_id": str(o.instrument_id) if o.instrument_id else None,
                "symbol": symbols.get(o.instrument_id), "derivative_statement": o.derivative_statement,
                "shorting_understood": o.shorting_understood, "interval_liquidity_understood": o.interval_liquidity_understood,
                "quote_reference": o.quote_reference} for o in rows]
    return {"id": str(row.id), "household_id": str(row.household_id), "version": row.version, "decided_on": row.decided_on.isoformat(),
            "document": row.document, "assets": row.assets, "gates": row.gates, "standing": standing(options), "options": options,
            "cost_comparison": copy.deepcopy(row.cost_comparison),    # a reader marks its own copy, never the record
            "recorded_by": row.recorded_by, "recorded_by_role": row.recorded_by_role}


async def one(session: AsyncSession, selection_id: uuid.UUID, *, firm_id: uuid.UUID) -> dict:
    row = await session.get(ProgramSelection, selection_id)
    if row is None or row.firm_id != firm_id:
        raise ProgramError("That selection is not on this firm's file.")
    return await _view(session, row)


async def current(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID) -> dict | None:
    """The version in force for a household, or None where none is on file."""
    row = await _latest(session, firm_id, household_id)
    return await _view(session, row) if row is not None else None


async def for_household(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID) -> dict | None:
    """The ladder for one household: each program's gate today, who places it, where it stands on the version in force,
    the earlier versions, and the gates crossed since that version was recorded."""
    household = await session.get(Household, household_id)
    if household is None or household.firm_id != firm_id:
        return None
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    base = {"household_id": str(household.id), "household": household.name, "as_of": today.isoformat()}
    if not applies(firm):
        return {**base, "applies": False, "programs": [], "current": None, "history": [], "refresh": [], "message": NOT_INDIA}
    rows = (await session.execute(select(ProgramSelection).where(
        ProgramSelection.firm_id == firm.id, ProgramSelection.household_id == household.id)
        .order_by(ProgramSelection.version.desc()))).scalars().all()
    views = [await _view(session, r) for r in rows]
    now = views[0] if views else None
    assets, gates = await gates_today(session, firm, household.id)
    crossed = crossings(now["gates"], gates) if now and household.left_on is None else []
    programs = []
    from app.aurea_core import manager_diligence

    for key, spec in PROGRAMS.items():
        options = [dict(o) for o in now["options"] if o["program"] == key] if now else []
        if key == "sif":
            # B-537: the strategy's terms as its document states them, beside the suitability items. Today's reading, not the version's,
            # so it sits on a copy and never on the version.
            for o in options:
                o["sif_terms"] = await manager_diligence.sif_terms(session, firm_id=firm.id,
                                                                   instrument_id=uuid.UUID(o["instrument_id"]) if o["instrument_id"] else None,
                                                                   product=o["product"])
        programs.append({
            "program": key, "label": spec["label"], "gate": gates.get(key),
            "gate_recorded": ((now or {}).get("gates") or {}).get(key, {}).get("state") if now else None,
            "execution": execution(firm, key), "standing": now["standing"].get(key) if now else None,
            "options": options,
            "crossed": any(c["program"] == key for c in crossed)})
    return {**base, "applies": True, "assets": assets, "programs": programs, "current": now,
            "history": [{k: v[k] for k in ("id", "version", "decided_on", "standing", "recorded_by", "recorded_by_role")} for v in views],
            "refresh": crossed, "refresh_due": bool(crossed), "pre_advice": await pre_advice.held_view(session, firm, household.id),
            "figures": law_figures.cited(product_gates.LAW_KEYS, today), "note": NOT_ADVICE, "placing_note": PLACING_NOTE,
            "not_on_file": NOT_ON_FILE}


async def _in_force(session: AsyncSession, firm_id: uuid.UUID) -> dict[uuid.UUID, ProgramSelection]:
    rows = (await session.execute(select(ProgramSelection).where(ProgramSelection.firm_id == firm_id)
                                  .order_by(ProgramSelection.version))).scalars().all()
    return {r.household_id: r for r in rows}


async def for_firm(session: AsyncSession, firm_id: uuid.UUID) -> dict:
    """Every household still with the firm: its version in force, where each program stands and what has been crossed."""
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    base = {"household_id": None, "as_of": today.isoformat(), "ladder": [{"program": k, "label": s["label"]} for k, s in PROGRAMS.items()]}
    if not applies(firm):
        return {**base, "applies": False, "households": [], "message": NOT_INDIA}
    latest = await _in_force(session, firm.id)
    homes = (await session.execute(select(Household).where(Household.firm_id == firm.id, Household.left_on.is_(None))
                                   .order_by(Household.name))).scalars().all()
    rows = []
    for h in homes:
        row = latest.get(h.id)
        view = await _view(session, row) if row else None
        crossed = crossings(row.gates, (await gates_today(session, firm, h.id))[1]) if row else []
        rows.append({"household_id": str(h.id), "household": h.name, "version": view["version"] if view else None,
                     "decided_on": view["decided_on"] if view else None, "standing": view["standing"] if view else {},
                     "refresh": crossed})
    rows.sort(key=lambda r: (not r["refresh"], r["version"] is None, r["household"]))
    return {**base, "applies": True, "households": rows,
            "counts": {"households": len(rows), "on_file": sum(1 for r in rows if r["version"]),
                       "refresh_due": sum(1 for r in rows if r["refresh"])},
            "note": NOT_ADVICE, "not_on_file": NOT_ON_FILE}


# ── Asking for a refresh ────────────────────────────────────────────────────

async def raise_due(session: AsyncSession, firm: Firm) -> dict:
    """One task for the household's recorded adviser for each gate crossed since its version in force was recorded,
    once per version: the title carries both, so a task a person closed is not raised again. Writes tasks only."""
    if not applies(firm):
        return {"applies": False, "raised": 0, "already": 0, "tasks": []}
    today = firm_time.today(firm)
    raised: list[dict] = []
    already = 0
    for household_id, row in (await _in_force(session, firm.id)).items():
        household = await session.get(Household, household_id)
        if household is None or household.left_on is not None:
            continue
        crossed = crossings(row.gates, (await gates_today(session, firm, household.id))[1])
        if not crossed:
            continue
        have = set((await session.execute(select(Task.title).where(
            Task.firm_id == firm.id, Task.household_id == household.id, Task.source == TASK_SOURCE))).scalars().all())
        adviser = await advisers.adviser_of(session, firm.id, household.id)
        adviser = adviser if adviser is not None and adviser.is_active else None
        for c in crossed:
            title = f"Program selection to refresh: {c['label']} {GATE_NOW[c['now']]} (file version {row.version})"[:tasks.TITLE_MAX]
            if title in have:
                already += 1
                continue
            detail = (f"{c['said'].rstrip('.')}. When version {row.version} ({row.decided_on.isoformat()}) was recorded, "
                      f"{GATE_WAS[c['was']]}. Record a new program selection with every program's status and reason. {NOT_ADVICE}"
                      + ("" if adviser else " The household has no adviser on record: assign one."))
            session.add(Task(firm_id=firm.id, household_id=household.id, title=title, detail=detail, status=TaskStatus.OPEN,
                             due_date=today, source=TASK_SOURCE, subject_label=household.name,
                             assigned_to=adviser.id if adviser else None))
            raised.append({"title": title, "household": household.name, "program": c["program"], "to": adviser.full_name if adviser else None})
    await session.flush()
    return {"applies": True, "raised": len(raised), "already": already, "tasks": raised}
