"""The quarterly client pack (B-512, L200-5 India sections 2, 6, 7 and 9).

One report per household for the last finished quarter: both return measures, goals and the funded ratio, allocation
against the policy accepted, fees paid, gains realised and exemption used, and the disclosures. It is a client report of
kind `quarterly_pack`, so it reaches a client only by its recorded adviser approving its proposal (reports.py).

**Every figure is another module's**, read once when the pack is drafted and frozen on it: returns from
`performance` / `return_measures`, net of fees and realised tax from `net_returns`, goals and the funded ratio from
`plan_record.figures_of`, allocation from `ips` and `household_policy`, fees from `client_view.billing` and
`net_returns.fee_money`. No model writes a word of it. Each section says its source and its day, and a section that
cannot be worked out says "Not assessed" and why. Nothing is estimated to fill it.

**What is left out.** No benchmark (its values need a licence). No return for a Portfolio Manager account (an unverified
book figure is not for a client; the PMS report carries the verified one). No return on a part history.

**The quarter's returns** are read from the months the engine already measured: counted only where they run unbroken
from the quarter's first day to its last, else not assessed. Holdings, goals and allocation are as they stand on the
day of drafting, and say so.

**The firm's template and disclosure blocks** are added and never edited, by compliance. A new template version
changes new drafts only. A block recorded or changed after a draft was written means the draft is written again before
it may be published. The product supplies no legal words.

Release checks, restatement and delivery are B-513's: its entry point belongs in `reports.release_refusal`, which is
asked on the Confirm card and again as a pack is published.
"""
from __future__ import annotations

import re
import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import (advertising, client_view, firm_time, fees_taken, household_policy, ips, markets, net_returns,
                            performance, plan_record, pms, return_measures)
from app.models.enums import UserRole
from app.models.graph import Account, Household
from app.models.report_pack import ReportDisclosureBlock, ReportPackTemplate
from app.models.tenant import Firm
from app.provenance import ledger

KIND = "quarterly_pack"
ASSESSED, PART, NOT_ASSESSED = "assessed", "part", "not_assessed"
SECTIONS = {"returns": "Returns", "goals": "Goals and funded ratio", "allocation": "Allocation against policy",
            "fees": "Fees paid", "gains": "Realised gains and exemption used"}
STATUS_SAID = {ASSESSED: "Assessed", PART: "Partly assessed", NOT_ASSESSED: "Not assessed"}
RECORDERS = frozenset({str(UserRole.COMPLIANCE)})
READERS = frozenset(str(r) for r in (UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.RESEARCH_CIO, UserRole.COMPLIANCE,
                                     UserRole.BRANCH_LEADER, UserRole.ADMIN))
REFUSED_ROLE = "The pack's template and disclosure blocks are recorded by compliance."
REDRAFT_BLOCKS = ("The firm's disclosure blocks are not the ones in this pack (recorded, changed or withdrawn since it was "
                  "written). Redraft it.")
NO_BENCHMARK = "No benchmark comparison: benchmark values are not licensed"
PMS_LEFT_OUT = "Portfolio Manager accounts are left out of the returns: their report carries the verified figure"
MAX_WORDS = 2000


class PackError(ValueError):
    """A refusal fit to show the person."""


# -- The firm's template and blocks ---------------------------------------------------------------------------------------

async def template(session: AsyncSession, *, firm_id: uuid.UUID) -> dict:
    """The template in force: version 0, every section in the product's order, where compliance has recorded none."""
    row = (await session.execute(select(ReportPackTemplate).where(ReportPackTemplate.firm_id == firm_id)
                                 .order_by(ReportPackTemplate.version.desc()).limit(1))).scalars().first()
    if row is None:
        return {"version": 0, "sections": list(SECTIONS), "reason": None, "recorded_by": None, "recorded_on": None}
    firm = await session.get(Firm, firm_id)
    return {"version": row.version, "sections": [k for k in row.sections if k in SECTIONS], "reason": row.reason,
            "recorded_by": row.recorded_by, "recorded_on": firm_time.today(firm, row.created_at).isoformat()}


async def blocks(session: AsyncSession, *, firm_id: uuid.UUID) -> list[ReportDisclosureBlock]:
    """The latest version of each block that stands (a withdrawn one does not)."""
    latest: dict[str, ReportDisclosureBlock] = {}
    for row in (await session.execute(select(ReportDisclosureBlock).where(ReportDisclosureBlock.firm_id == firm_id)
                                      .order_by(ReportDisclosureBlock.version))).scalars().all():
        latest[row.key] = row
    return [latest[k] for k in sorted(latest) if not latest[k].withdrawn]


async def setup_view(session: AsyncSession, *, firm_id: uuid.UUID) -> dict:
    firm = await session.get(Firm, firm_id)
    stands = await template(session, firm_id=firm_id)
    return {"view": "pack_setup", "template": {**stands, "titles": [SECTIONS[k] for k in stands["sections"]]},
            "sections": [{"key": k, "title": v, "included": k in stands["sections"]} for k, v in SECTIONS.items()],
            "blocks": [{"key": b.key, "title": b.title, "version": b.version, "words": b.words, "reason": b.reason,
                        "recorded_by": b.recorded_by, "recorded_on": firm_time.today(firm, b.created_at).isoformat()}
                       for b in await blocks(session, firm_id=firm_id)]}


def _may(role) -> None:
    if str(role) not in RECORDERS:
        raise PackError(REFUSED_ROLE)


def _reason(value) -> str:
    why = " ".join(str(value or "").split())
    if len(why) < 10:
        raise PackError("Say why, in at least a few words.")
    if len(why) > 500:
        raise PackError("Keep the reason to 500 characters.")
    return why


async def prepare_template(session: AsyncSession, *, firm_id: uuid.UUID, role, sections=None, reason=None) -> dict:
    """Every check the record makes, nothing written."""
    _may(role)
    given = sections.split(",") if isinstance(sections, str) else list(sections or [])
    keys = [str(k).strip().lower() for k in given if str(k).strip()]
    unknown = [k for k in keys if k not in SECTIONS]
    if unknown or not keys or len(set(keys)) != len(keys):
        raise PackError(f"Name each section once, from {', '.join(SECTIONS)}.")
    stands = await template(session, firm_id=firm_id)
    if keys == stands["sections"]:
        raise PackError("Nothing changes: that is already the template.")
    return {"version": stands["version"] + 1, "sections": keys, "reason": _reason(reason),
            "before": ", ".join(SECTIONS[k] for k in stands["sections"]), "after": ", ".join(SECTIONS[k] for k in keys)}


async def record_template(session: AsyncSession, *, firm_id: uuid.UUID, role, by: str, **given) -> dict:
    p = await prepare_template(session, firm_id=firm_id, role=role, **given)
    session.add(ReportPackTemplate(firm_id=firm_id, version=p["version"], sections=p["sections"], reason=p["reason"], recorded_by=by))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="report_pack_template_recorded", actor=by, content={
        "version": p["version"], "sections": p["sections"], "reason": p["reason"]})
    return await setup_view(session, firm_id=firm_id)


async def prepare_block(session: AsyncSession, *, firm_id: uuid.UUID, role, key=None, title=None, words=None, withdraw=None,
                        reason=None) -> dict:
    _may(role)
    slug = re.sub(r"[^a-z0-9]+", "_", str(key or "").strip().lower()).strip("_")
    if not slug or len(slug) > 40:
        raise PackError("Name the block in up to 40 characters, for example past_performance.")
    rows = (await session.execute(select(ReportDisclosureBlock).where(
        ReportDisclosureBlock.firm_id == firm_id, ReportDisclosureBlock.key == slug)
        .order_by(ReportDisclosureBlock.version.desc()).limit(1))).scalars().first()
    standing = rows if rows is not None and not rows.withdrawn else None
    off = str(withdraw).strip().lower() in ("true", "1", "yes")
    if off:
        if standing is None:
            raise PackError("No block of that name stands, so there is nothing to withdraw.")
        heading, text = standing.title, standing.words
    else:
        heading = " ".join(str(title or (standing.title if standing else "")).split())
        text = str(words or "").strip()
        if not heading or len(heading) > 120:
            raise PackError("Give the block a heading of up to 120 characters.")
        if not text:
            raise PackError("Give the words exactly as the firm decided them.")
        if len(text) > MAX_WORDS:
            raise PackError(f"Keep a block to {MAX_WORDS} characters.")
        firm = await session.get(Firm, firm_id)
        promise = advertising.refusal(firm, f"{heading}\n{text}", what="disclosure block")
        if promise:
            raise PackError(promise)
        if standing is not None and (standing.title, standing.words) == (heading, text):
            raise PackError("Nothing changes: those are the words that stand.")
    return {"key": slug, "title": heading, "words": text, "withdrawn": off, "version": (rows.version if rows else 0) + 1,
            "reason": _reason(reason), "before": standing.words if standing else None}


async def record_block(session: AsyncSession, *, firm_id: uuid.UUID, role, by: str, **given) -> dict:
    p = await prepare_block(session, firm_id=firm_id, role=role, **given)
    session.add(ReportDisclosureBlock(firm_id=firm_id, key=p["key"], version=p["version"], title=p["title"], words=p["words"],
                                      withdrawn=p["withdrawn"], reason=p["reason"], recorded_by=by))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="report_disclosure_block_recorded", actor=by, content={
        "key": p["key"], "version": p["version"], "withdrawn": p["withdrawn"], "title": p["title"], "words": p["words"],
        "reason": p["reason"]})
    return await setup_view(session, firm_id=firm_id)


async def release_refusal(session: AsyncSession, firm: Firm, data: dict | None) -> str | None:
    """Why a pack may not be published for want of the blocks that stand now, or None (also for any other report)."""
    if (data or {}).get("kind") != KIND:
        return None
    now = [[b.key, b.version] for b in await blocks(session, firm_id=firm.id)]
    return None if now == [list(x) for x in (data.get("pack") or {}).get("blocks", [])] else REDRAFT_BLOCKS


def card_rows(data: dict | None) -> list[tuple[str, str | None]]:
    """What the Confirm card of a pack's publication adds."""
    if (data or {}).get("kind") != KIND:
        return []
    pack = data["pack"]
    out = [("Quarter", f"{pack['quarter']['label']} · {pack['quarter']['from']} to {pack['quarter']['to']}")]
    out += [(s["title"], STATUS_SAID[s["status"]]) for s in pack["sections"]]
    out.append(("Disclosure blocks", f"{len(pack['blocks'])} approved" if pack["blocks"] else "None recorded by the firm"))
    return out


# -- The quarter --------------------------------------------------------------------------------------------------------

def last_quarter(firm: Firm, today: date) -> dict:
    """The last finished calendar quarter. Named by the market's financial year where that starts on a month's first day
    (India: "2026-27 Q2"), else by the calendar year."""
    start_of_this = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
    end = start_of_this - timedelta(days=1)
    start = date(end.year, 3 * ((end.month - 1) // 3) + 1, 1)
    year = fees_taken.financial_year(firm, start)
    if year["start"].day == 1 and (year["start"].month - 1) % 3 == 0:
        label = f"{year['label']} Q{((start.month - year['start'].month) % 12) // 3 + 1}"
    else:
        label = f"{start.year} Q{(start.month - 1) // 3 + 1}"
    return {"label": label, "from": start, "to": end, "tax_year": fees_taken.financial_year(firm, end)["label"]}


def quarter_reading(perf: dict, start: date, end: date) -> tuple[dict | None, str | None]:
    """The engine's result narrowed to one quarter, from the months it measured; or why there is none."""
    opening, closing = (start - timedelta(days=1)).isoformat(), end.isoformat()
    months = [p for p in perf.get("periods") or [] if p["start"] >= opening and p["end"] <= closing]
    unbroken = (months and months[0]["start"] == opening and months[-1]["end"] == closing
                and all(a["end"] == b["start"] for a, b in zip(months, months[1:])))
    if not unbroken:
        return None, f"the months on file do not run unbroken from {opening} to {closing}"
    total = 1.0
    for m in months:
        total *= 1.0 + m["return"]
    flows = [{"on": opening, "amount": -months[0]["start_value"], "kind": "opening"}]
    flows += [f for f in perf["flows"] if f["kind"] in ("trade", "income") and opening < f["on"] <= closing]
    flows.append({"on": closing, "amount": months[-1]["end_value"], "kind": "closing"})
    return {"start": opening, "end": closing, "twr": round(total - 1.0, 4), "end_value": months[-1]["end_value"],
            "flows": flows, "part_history": perf.get("part_history") or [], "disclosures": perf["disclosures"],
            "monthly": [m for m in perf["monthly"] if m["start"] >= opening and m["end"] <= closing]}, None


# -- The sections -------------------------------------------------------------------------------------------------------

def _section(key: str, status: str, *, source: str, as_of: str, lines=(), why=(), figures: dict | None = None) -> dict:
    return {"key": key, "title": SECTIONS[key], "status": status, "source": source, "as_of": as_of, "lines": list(lines),
            "why": list(dict.fromkeys(why)), "figures": figures or {}}


def _pct(value: float, signed: bool = True) -> str:
    return f"{value * 100:+.2f}%" if signed else f"{value * 100:.0f}%"


def _whole_window(block: dict, part: list[str]) -> dict:
    """`window_returns` with no figure on a part history, for both measures."""
    if not part:
        return block
    return {**block, **{k: return_measures.figure(block[k]["label"], reasons=part, suppressed=block["suppressed"])
                        for k in ("money", "time")}}


async def _returns(session, firm, household_id, account_ids, quarter, today) -> dict:
    source = "Holdings, transactions and prices on file"
    managed = [a for m in await pms.pms_mandates(session, firm) for a in
               (await session.execute(select(Account.id).where(Account.mandate_id == m.id))).scalars().all()]
    own = [a for a in account_ids if a not in set(managed)]
    left_out = len(own) != len(account_ids)
    perf = await performance.performance_for_accounts(session, own, firm_id=firm.id, with_flows=True, whole_months=True)
    policy = await return_measures.standing(session, firm_id=firm.id)
    money = await net_returns.fee_money(session, firm.id, household_id, own)
    lines, why, figures, got = [], [], {}, []
    synthetic = (perf.get("disclosures") or {}).get("synthetic_price_symbols") or []

    def said(name: str, reading: dict) -> None:
        gross = _whole_window(return_measures.window_returns(reading, policy, firm), reading.get("part_history") or [])
        net = net_returns.net_figures(reading, money["rows"], gross)
        figures[name] = {"from": gross["from"], "to": gross["to"], "gross": {k: gross[k] for k in ("money", "time")},
                         "net": net["net"]}
        span = f"{gross['from']} to {gross['to']}" if gross["from"] else "no window measured"
        title = f"Quarter {quarter['label']}" if name == "quarter" else "All history on file"
        for basis, pair in (("before fees", gross), ("after fees", net["net"])):
            for k in ("money", "time"):
                f = pair[k]
                got.append(f["status"] == return_measures.ASSESSED)
                if f["status"] == return_measures.ASSESSED:
                    lines.append(f"{title}, {span}, {basis}: {f['label']} {_pct(f['value'])}")
                else:
                    lines.append(f"{title}, {span}, {basis}: {f['label']} not shown ({'; '.join(f['reasons'])})")
                    why.extend(f["reasons"])

    if not own:
        why.append("no account outside the Portfolio Manager's is on file" if left_out else "no account is on file")
    elif not perf.get("start"):
        missing = "not enough price history to measure a window"
        lines.append(f"No return is measured: {missing}")
        why.append(missing)
    else:
        reading, missing = quarter_reading(perf, quarter["from"], quarter["to"])
        if reading is None:
            lines.append(f"Quarter {quarter['label']}: returns not assessed ({missing})")
            why.append(missing)
            got.append(False)
        else:
            said("quarter", reading)
        said("history", perf)
    if not left_out and account_ids:
        whole = await performance.performance_for_accounts(session, account_ids, firm_id=firm.id, with_flows=True,
                                                          whole_months=True)
        for g in await return_measures.goal_returns(session, household_id, account_ids, whole, firm_id=firm.id):
            x = g["returns"]
            ok = [x[k] for k in ("money", "time") if x[k]["status"] == return_measures.ASSESSED]
            if ok and not whole.get("part_history"):
                lines.append(f"Goal {g['name']}, {x['from']} to {x['to']}, before fees ({g['basis_label']}): "
                             + "; ".join(f"{f['label']} {_pct(f['value'])}" for f in ok))
            else:
                lines.append(f"Goal {g['name']}: return not assessed")
    if left_out:
        lines.append(PMS_LEFT_OUT)
        why.append(PMS_LEFT_OUT)
    if synthetic:
        lines.append(f"Synthetic price under these returns, so they are not market returns: {', '.join(synthetic)}")
    lines.append("Securities only; cash and money held elsewhere are not counted. After fees: fees taken from cash only")
    lines.append(NO_BENCHMARK)
    status = NOT_ASSESSED if not any(got) else ASSESSED if all(got) and not left_out else PART
    as_of = perf.get("end") or today.isoformat()
    return _section("returns", status, source=source, as_of=as_of, lines=lines, why=why,
                    figures={**figures, "synthetic": synthetic, "benchmark": None})


async def _goals(session, firm, household_id, today) -> dict:
    source = "The plan engine on the recorded goals"
    try:
        fig = await plan_record.figures_of(session, household_id, firm_id=firm.id)
    except plan_record.PlanRecordError as exc:
        return _section("goals", NOT_ASSESSED, source=source, as_of=today.isoformat(), why=[str(exc)])
    goals, funded, say = fig["goals"], fig["funded"], markets.money_for(firm)
    if not goals and not fig["retirement"]:
        return _section("goals", NOT_ASSESSED, source=source, as_of=today.isoformat(), why=["no goal is on file"])
    lines = [f"{g['name']}: estimated likelihood {_pct(g['success_probability'], False)}, "
             + ("on track" if g["on_track"] else "needs attention") for g in goals]
    r = fig["retirement"]
    if r and r.get("success_probability") is not None:
        lines.append(f"Retirement income: estimated likelihood {_pct(r['success_probability'], False)}")
    why = []
    if funded.get("ratio") is not None:
        lines.append(f"Funded ratio {funded['ratio']:.2f}: assets of {say(funded['assets'])}"
                     + (f" and {say(funded['stack_assets'])} in retirement accounts held elsewhere" if funded.get("stack_assets") else "")
                     + f" against needs worth {say(funded['pv_needs'])} today, discounted at {float(funded['discount_rate']):.1%} a year")
    else:
        lines.append("Funded ratio: not assessed (no need to measure against)")
        why.append("no need on file to measure a funded ratio against")
    lines.append(f"Estimates on assumptions version {fig['assumptions_version']}, not a forecast")
    return _section("goals", PART if why else ASSESSED, source=source, as_of=fig["as_of"], lines=lines, why=why,
                    figures={"goals": goals, "funded": funded, "assumptions_version": fig["assumptions_version"],
                             "assumptions_source": fig["assumptions_source"]})


async def _allocation(session, firm, household_id, today) -> dict:
    source = "Holdings on file against the accepted policy"
    lines, why, figures, held = [], [], {"mandates": [], "household": None}, []
    whole = await household_policy.for_household(session, household_id, firm_id=firm.id)
    if whole and whole.get("current"):
        rows = [r for r in whole["classes"] if r["share"] is not None]
        figures["household"] = {"version": whole["current"]["version"], "accepted_on": whole["current"]["accepted_on"], "rows": rows}
        lines += [f"Household policy v{whole['current']['version']}, {r['label']}: {_pct(r['share'], False)} held"
                  + (f", target {_pct(r['target'], False)}" if r["target"] is not None else "") for r in rows]
        held.append(bool(rows))
    for m in (await ips.for_household(session, household_id, firm_id=firm.id) or {}).get("mandates", []):
        weights = {k: v for k, v in (m["weights"] or {}).items() if v}
        accepted = m["measured_against"] == "ips"
        # A model's targets are not a policy anyone accepted, so they are not shown as one.
        targets = m["targets"] if accepted else {}
        figures["mandates"].append({"mandate": m["mandate"], "accepted_policy": accepted, "weights": weights, "targets": targets,
                                    "synthetic": m["price_source"] == "synthetic"})
        if not weights:
            lines.append(f"{m['mandate']}: nothing held, not assessed")
            why.append(f"{m['mandate']}: nothing held")
            held.append(False)
            continue
        mix = "; ".join(f"{k.replace('_', ' ')} {_pct(v, False)}"
                        + (f" (policy {_pct(targets[k], False)})" if k in targets else "") for k, v in sorted(weights.items()))
        lines.append(f"{m['mandate']}: {mix}" + ("" if accepted else "; no accepted investment policy on file"))
        held.append(accepted)
        if not accepted:
            why.append(f"{m['mandate']}: no accepted investment policy on file")
        if m["price_source"] == "synthetic":
            lines.append(f"{m['mandate']}: weights rest on a synthetic price")
    if not figures["mandates"] and not figures["household"]:
        why.append("no mandate or household policy on file")
    status = ASSESSED if held and all(held) else PART if any(held) else NOT_ASSESSED
    return _section("allocation", status, source=source, as_of=today.isoformat(), lines=lines, why=why, figures=figures)


async def _fees(session, firm, household_id, account_ids, quarter, today) -> dict:
    source = "Issued bills, performance fees and repayments on file"
    charged = await client_view.billing(session, firm, household_id)
    money = await net_returns.fee_money(session, firm.id, household_id, account_ids)
    years = [y for y in charged["years"] if y["financial_year"] in {charged["financial_year"], quarter["tax_year"]}]
    inside = [r for r in money["rows"] if quarter["from"] <= r["on"] <= quarter["to"]]
    if not charged["years"] and not money["rows"] and not money["billed_not_taken"]:
        return _section("fees", NOT_ASSESSED, source=source, as_of=today.isoformat(), why=["no fee is on file"])
    say = lambda amount, ccy: markets.money(amount, ccy, dp=2)
    taken = {c: round(sum(r["taken"] - r["returned"] for r in inside if r["currency"] == c), 2)
             for c in sorted({r["currency"] for r in inside})}
    lines = [f"Taken from cash in {quarter['label']}, after what came back: {say(v, c)}" for c, v in taken.items()]
    if not taken:
        lines.append(f"No fee was taken from cash in {quarter['label']}")
    for y in years:
        lines.append(f"Financial year {y['financial_year']}: charged {say(y['total'], y['currency'])}"
                     f" (fees {say(y['fees'], y['currency'])}, GST {say(y['gst'], y['currency'])}, performance fees "
                     f"{say(y['performance'], y['currency'])}); taken from cash and not returned {say(y['taken'], y['currency'])}")
    lines += [f"Billed and not taken from cash: {say(b['amount'], b['currency'])}" for b in money["billed_not_taken"]]
    return _section("fees", ASSESSED, source=source, as_of=today.isoformat(), lines=lines,
                    figures={"quarter_taken": taken, "years": years, "billed_not_taken": money["billed_not_taken"]})


async def _gains(session, firm, household, quarter, today) -> dict:
    source = "Tax lots, sales and recorded outside gains"
    tax = await net_returns.realised_tax(session, firm, household, tax_year=quarter["tax_year"], today=today)
    if not tax["applies"] or not tax["taxpayers"]:
        why = tax.get("reason") or "no taxpayer holds a mandate here"
        return _section("gains", NOT_ASSESSED, source=source, as_of=today.isoformat(), why=[why])
    say = markets.money_for(firm)
    lines, why, whole = [], [], True
    for t in tax["taxpayers"]:
        classes = ", ".join(f"{k.replace('_', ' ')} {say(v)}" for k, v in t["realised"].items() if v)
        lines.append(f"{t['taxpayer']}: net realised gains {say(t['net_realised'])}" + (f" ({classes})" if classes else ""))
        e, x = t["estimated_tax"], t["exemption"]
        if x:
            lines.append(f"{t['taxpayer']}: exemption used {say(x['used'])} of {say(x['limit'])}")
        lines.append(f"{t['taxpayer']}: " + ("tax not assessed" if e["amount"] is None else f"estimated tax {say(e['amount'])}")
                     + (f" ({'; '.join(t['needs'])})" if t["needs"] else ""))
        if t["residency"]:
            lines.append(f"{t['taxpayer']}: {t['residency']}")
        if e["status"] != net_returns.ASSESSED:
            whole = False
            why.extend(t["needs"])
    lines.append("Each taxpayer stands alone; nothing is netted across the family. " + tax["note"])
    return _section("gains", ASSESSED if whole else PART, source=f"{source}, {tax['tax_year']} from {tax['from']}",
                    as_of=tax["to"], lines=lines, why=why,
                    figures={"tax_year": tax["tax_year"], "from": tax["from"], "to": tax["to"], "taxpayers": tax["taxpayers"],
                             "law": tax["law"], "not_modelled": tax["not_modelled"]})


async def build(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID) -> dict | None:
    """The pack as it would be frozen today: the quarter, the template and blocks in force, and each section."""
    household = await session.get(Household, household_id)
    if household is None or household.firm_id != firm_id:
        return None
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    quarter = last_quarter(firm, today)
    shape = await template(session, firm_id=firm_id)
    standing = await blocks(session, firm_id=firm_id)
    account_ids = await performance.household_account_ids(session, household_id, firm_id=firm_id) or []
    makers = {"returns": lambda: _returns(session, firm, household_id, account_ids, quarter, today),
              "goals": lambda: _goals(session, firm, household_id, today),
              "allocation": lambda: _allocation(session, firm, household_id, today),
              "fees": lambda: _fees(session, firm, household_id, account_ids, quarter, today),
              "gains": lambda: _gains(session, firm, household, quarter, today)}
    return {"quarter": {"label": quarter["label"], "from": quarter["from"].isoformat(), "to": quarter["to"].isoformat()},
            "as_of": today.isoformat(), "template_version": shape["version"],
            "blocks": [[b.key, b.version] for b in standing],
            "block_words": [{"key": b.key, "title": b.title, "words": b.words, "version": b.version} for b in standing],
            "sections": [await makers[k]() for k in shape["sections"]]}


def body(section: dict) -> str:
    """One section as a client reads it: its figures, or that it is not assessed and why, then its source and day."""
    lines = [f"- {line}" for line in section["lines"]]
    if section["status"] == NOT_ASSESSED:
        lines = [f"Not assessed: {'; '.join(section['why']) or 'nothing on file to measure'}.", *lines]
    return "\n".join([*lines, "", f"Source: {section['source']}. As at {section['as_of']}."])
