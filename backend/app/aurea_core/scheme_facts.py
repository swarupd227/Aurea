"""Mutual fund schemes: adding one by its AMFI code, and what its documents say about it (B-426, India L200-3).

A scheme is an instrument carrying an AMFI code. `add_scheme` reads its name, ISIN, fund house, plan and AMFI's
category heading from AMFI's NAVAll.txt, takes its asset class and tax class from the person (a tax class is never
guessed from a category or a name), and writes no price: the NAV comes from the price sync, as AMFI's.

Everything else construction turns on is recorded by research or the portfolio team from a document, added and never
edited. Each fact stands on its own: the latest document that states it, by the document's date and then by when it
was recorded, so a later document that does not mention a fact leaves it standing. None is "not recorded". An empty
exit load is "the document states none", which is a different thing. Nothing here is estimated.

A recorded suspension of inflows is read by `shelf.barred`, so the rebalancer, a direct order and a SIP buy none of
that plan of the scheme. Sales are never stopped.

Read API for other modules (firm_id is keyword-only):
    standing(session, firm_id=...)                    {instrument_id: SchemeFacts}, for instruments with a record
    facts_of(session, firm_id=..., instrument_id=...) SchemeFacts, every fact None where nothing is on file
    schemes(session, firm_id=...)                     the firm's instruments that carry an AMFI code
    identity(instrument)                              amfi_code, isin, scheme, plan, amc, tax_class, category
    is_scheme(instrument)

SchemeFacts carries cap_segment, debt_kind, credit_profile ({bucket: fraction}), exit_load (None, [] or
[{"rate": fraction, "within_days": int}] by rising within_days: a slab's rate is for units redeemed within that many
days), inflow_status, inflow_note, aum (rupees), aum_on, manager_name, manager_since, benchmark_name, option, and
`sources[field]` with each fact's document and date.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, markets
from app.aurea_core.consolidation import TAX_CLASSES as ALL_TAX_CLASSES
from app.conduit import marketdata
from app.core.db import utcnow
from app.models.enums import AssetClass, MarketType, UserRole
from app.models.portfolio import Instrument
from app.models.scheme_facts import SchemeFact
from app.models.tenant import Firm
from app.provenance import ledger

# Who adds a scheme and records its facts: the people who keep the shelf.
RECORDERS = (UserRole.RESEARCH_CIO, UserRole.PORTFOLIO_TEAM)
PLANS = ("direct", "regular")
# How the Act treats a mutual fund unit, as the person reads it from the scheme document.
TAX_CLASSES = {k: ALL_TAX_CLASSES[k] for k in ("equity_fund", "specified_fund", "other_listed")}
CAP_SEGMENTS = {"large": "Large cap", "mid": "Mid cap", "small": "Small cap", "large_and_mid": "Large and mid cap",
                "mid_and_small": "Mid and small cap", "flexi_or_multi": "Flexi or multi cap", "international": "International"}
DEBT_KINDS = {"overnight": "Overnight", "liquid": "Liquid", "money_market": "Money market", "ultra_short": "Ultra short duration",
              "low_duration": "Low duration", "short_duration": "Short duration", "medium_duration": "Medium duration",
              "long_duration": "Long duration", "dynamic": "Dynamic duration", "corporate_bond": "Corporate bond",
              "banking_psu": "Banking and PSU", "gilt": "Gilt", "target_maturity": "Target maturity", "credit_risk": "Credit risk",
              "floater": "Floating rate", "other": "Other debt"}
CREDIT_BUCKETS = {"sovereign": "Sovereign", "aaa": "AAA", "aa": "AA", "a": "A", "below_a": "Below A", "unrated": "Unrated", "cash": "Cash"}
INFLOWS = {"open": "Open", "limited": "Limited", "suspended": "Suspended"}
OPTIONS = {"growth": "Growth", "idcw": "IDCW"}
# The facts in the order they are read, and the columns that travel together from one document.
LABELS = {"cap_segment": "Cap segment", "debt_kind": "Debt kind", "credit_profile": "Credit profile", "exit_load": "Exit load",
          "inflow_status": "Inflows", "aum": "Assets under management", "manager_name": "Fund manager", "benchmark_name": "Benchmark",
          "option": "Option"}
GROUPS = {"cap_segment": ("cap_segment",), "debt_kind": ("debt_kind",), "credit_profile": ("credit_profile",), "exit_load": ("exit_load",),
          "inflow_status": ("inflow_status", "inflow_note"), "aum": ("aum", "aum_on"), "manager_name": ("manager_name", "manager_since"),
          "benchmark_name": ("benchmark_name",), "option": ("option",)}
EQUITY_FACTS, DEBT_FACTS = ("cap_segment",), ("debt_kind", "credit_profile")
CRORE = 10_000_000
NOT_MODELLED = [
    "A share of units free of exit load, or a load that differs between a redemption and a switch",
    "A suspension of some purchases only, or a cap for each investor: recorded as limited with its note, and not enforced",
    "A scheme's holdings and ratings issue by issue",
    "A scheme data feed: a fact changes only when a person records a later document",
]


class SchemeError(ValueError):
    """This cannot be added or recorded, with the reason."""


@dataclass(frozen=True)
class Source:
    document: str
    as_of: date
    recorded_by: str


@dataclass(frozen=True)
class SchemeFacts:
    """The facts standing for one instrument. None is "not recorded"."""
    instrument_id: uuid.UUID
    cap_segment: str | None = None
    debt_kind: str | None = None
    credit_profile: dict | None = None
    exit_load: list | None = None
    inflow_status: str | None = None
    inflow_note: str | None = None
    aum: float | None = None
    aum_on: date | None = None
    manager_name: str | None = None
    manager_since: date | None = None
    benchmark_name: str | None = None
    option: str | None = None
    sources: dict = field(default_factory=dict)

    @property
    def suspended(self) -> bool:
        return self.inflow_status == "suspended"


def applies(firm: Firm | None) -> bool:
    market = markets.for_firm(firm) if firm else None
    return market is not None and market.code == "IN"


def is_scheme(instrument: Instrument | None) -> bool:
    return bool(instrument is not None and (instrument.values_tags or {}).get("amfi_code"))


def identity(instrument: Instrument) -> dict:
    tags = instrument.values_tags or {}
    return {"amfi_code": tags.get("amfi_code"), "isin": tags.get("isin"), "scheme": tags.get("scheme"), "plan": tags.get("fund_plan"),
            "amc": tags.get("amc"), "tax_class": tags.get("tax_class"), "category": tags.get("amfi_category")}


# -- Reading ----------------------------------------------------------------------------------------------------------

async def _instruments(session: AsyncSession, firm_id: uuid.UUID) -> list[Instrument]:
    return list((await session.execute(select(Instrument).where(Instrument.firm_id == firm_id).order_by(Instrument.symbol))).scalars().all())


async def schemes(session: AsyncSession, *, firm_id: uuid.UUID) -> list[Instrument]:
    return [i for i in await _instruments(session, firm_id) if is_scheme(i)]


async def history(session: AsyncSession, *, firm_id: uuid.UUID, instrument_id: uuid.UUID | None = None) -> list[SchemeFact]:
    """Every record, the one that stands last."""
    stmt = select(SchemeFact).where(SchemeFact.firm_id == firm_id)
    if instrument_id is not None:
        stmt = stmt.where(SchemeFact.instrument_id == instrument_id)
    return list((await session.execute(stmt.order_by(SchemeFact.as_of, SchemeFact.created_at, SchemeFact.id))).scalars().all())


def _stand(instrument_id: uuid.UUID, rows: list[SchemeFact]) -> SchemeFacts:
    values: dict = {}
    sources: dict = {}
    for row in rows:        # oldest document first, so a later one that states a fact stands over it
        for lead, columns in GROUPS.items():
            if getattr(row, lead) is None:
                continue
            for column in columns:
                value = getattr(row, column)
                values[column] = float(value) if column == "aum" and value is not None else value
            sources[lead] = Source(row.document, row.as_of, row.recorded_by)
    return SchemeFacts(instrument_id=instrument_id, sources=sources, **values)


async def standing(session: AsyncSession, *, firm_id: uuid.UUID) -> dict[uuid.UUID, SchemeFacts]:
    grouped: dict[uuid.UUID, list[SchemeFact]] = {}
    for row in await history(session, firm_id=firm_id):
        grouped.setdefault(row.instrument_id, []).append(row)
    return {i: _stand(i, rows) for i, rows in grouped.items()}


async def facts_of(session: AsyncSession, *, firm_id: uuid.UUID, instrument_id: uuid.UUID) -> SchemeFacts:
    return _stand(instrument_id, await history(session, firm_id=firm_id, instrument_id=instrument_id))


async def bars(session: AsyncSession, *, firm_id: uuid.UUID) -> dict[uuid.UUID, str]:
    """What may not be bought because its inflows are suspended, for `shelf.barred`. Purchases only."""
    out: dict[uuid.UUID, str] = {}
    for instrument_id, facts in (await standing(session, firm_id=firm_id)).items():
        if facts.suspended:
            source = facts.sources["inflow_status"]
            out[instrument_id] = (f"not open to new money: its inflows are suspended, as the document of {source.as_of.day} "
                                  f"{source.as_of:%B %Y} on file states ({source.document})")
    return out


async def find(session: AsyncSession, *, firm_id: uuid.UUID, ref: str | None) -> Instrument:
    """A scheme by its symbol, AMFI code or name, when exactly one matches."""
    said = " ".join(str(ref or "").split())
    if not said:
        raise SchemeError("Name the scheme: its symbol, AMFI code or name.")
    all_ = await _instruments(session, firm_id)
    hits = [i for i in all_ if i.symbol.upper() == said.upper()] or [i for i in all_ if identity(i)["amfi_code"] == said]
    if not hits:
        words = [w for w in said.lower().replace("-", " ").split() if w not in ("the", "a", "an")]
        hits = [i for i in all_ if is_scheme(i) and words and all(w in i.name.lower() for w in words)]
    if len(hits) > 1:
        raise SchemeError(f"'{said}' names more than one: {', '.join(f'{i.symbol} ({i.name})' for i in hits[:6])}.")
    if not hits:
        raise SchemeError(f"No scheme here is called {said}. Add it by its AMFI code first.")
    if not is_scheme(hits[0]):
        raise SchemeError(f"{hits[0].symbol} carries no AMFI code, so it is not read as a mutual fund scheme here.")
    return hits[0]


# -- Parsing what a person gave -----------------------------------------------------------------------------------------

def _text(value, limit: int, what: str) -> str | None:
    said = " ".join(str(value or "").split())
    if len(said) > limit:
        raise SchemeError(f"Keep the {what} to {limit} characters.")
    return said or None


def _choice(value, choices: dict, what: str) -> str | None:
    said = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if not said:
        return None
    if said not in choices:
        raise SchemeError(f"The {what} is one of {', '.join(choices)}.")
    return said


def _date(value, what: str, today: date) -> date | None:
    if value in (None, ""):
        return None
    try:
        day = value if isinstance(value, date) else date.fromisoformat(str(value))
    except ValueError:
        raise SchemeError(f"Give the {what} as YYYY-MM-DD.")
    if day > today:
        raise SchemeError(f"The {what} cannot be ahead.")
    return day


def _document(value) -> str:
    named = _text(value, 300, "document's name")
    if not named or len(named) < 5:
        raise SchemeError("Name the document this is read from: the scheme information document, factsheet or notice.")
    return named


_SLAB = re.compile(r"^(\d+(?:\.\d+)?)\s*%\s*(?:if redeemed |if redeemed or switched out )?within\s*(\d+)\s*days?\.?$", re.IGNORECASE)


def parse_exit_load(value) -> list[dict] | None:
    """None where nothing was given; [] only for the word "none"; else the slabs as the document states them."""
    if isinstance(value, (list, tuple)):
        value = "; ".join(str(v) for v in value)
    said = str(value or "").strip()
    if not said:
        return None
    if said.lower() in ("none", "nil"):
        return []
    slabs: dict[int, float] = {}
    for part in (p.strip() for p in said.split(";")):
        if not part:
            continue
        found = _SLAB.match(part)
        if not found:
            raise SchemeError('Give the exit load as the document states it, for example "1% within 365 days; 0.5% within 730 days" '
                              '(in days), or "none" where the document states there is no load.')
        rate, days = float(found.group(1)), int(found.group(2))
        if not 0 < rate <= 10:
            raise SchemeError("An exit load slab is above 0% and not above 10%: check the document.")
        if not 0 < days <= 3650 or days in slabs:
            raise SchemeError("Each exit load slab has its own period, from 1 to 3650 days.")
        slabs[days] = round(rate / 100, 6)
    return [{"rate": slabs[d], "within_days": d} for d in sorted(slabs)] or None


_CREDIT = re.compile(r"^([A-Za-z_ \-]+?)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*%?$")
_CREDIT_NAMES = {"sovereign": "sovereign", "sov": "sovereign", "g_sec": "sovereign", "aaa": "aaa", "aa": "aa", "a": "a",
                 "below_a": "below_a", "unrated": "unrated", "cash": "cash"}


def parse_credit_profile(value) -> dict | None:
    """Shares by rating, in percent as the document gives them, stored as fractions. What it leaves out stays unstated."""
    if isinstance(value, dict):
        value = "; ".join(f"{k} {v}%" for k, v in value.items())
    if isinstance(value, (list, tuple)):
        value = "; ".join(str(v) for v in value)
    said = str(value or "").strip()
    if not said:
        return None
    shares: dict[str, float] = {}
    for part in (p.strip() for p in re.split(r"[;,]", said)):
        if not part:
            continue
        found = _CREDIT.match(part)
        key = _CREDIT_NAMES.get(found.group(1).strip().lower().replace("-", "_").replace(" ", "_")) if found else None
        if key is None or key in shares:
            raise SchemeError(f'Give each rating once with its share, for example "sovereign 20%; AAA 70%". Ratings are: {", ".join(CREDIT_BUCKETS)}.')
        shares[key] = float(found.group(2))
    if not shares:
        return None
    if sum(shares.values()) > 100.5 or any(v > 100 for v in shares.values()):
        raise SchemeError("The credit shares add to more than 100%: check the document.")
    return {k: round(shares[k] / 100, 6) for k in CREDIT_BUCKETS if k in shares}


# -- Adding a scheme ----------------------------------------------------------------------------------------------------

def _may_record(firm: Firm, role) -> None:
    if not applies(firm):
        raise SchemeError("Mutual fund schemes are added by AMFI code for an Indian firm.")
    if role not in RECORDERS:
        raise SchemeError("The research team or the portfolio team adds a scheme and records its facts, from its documents.")


def _plan_in_column(value: str | None) -> str | None:
    found = re.match(r"^(direct|regular)(?:\s+plan)?$", (value or "").strip(), re.IGNORECASE)
    return found.group(1).lower() if found else None


def _plan_in_name(name: str) -> str | None:
    """Only the plan's own words: a fund may be called "Regular Savings" in either plan."""
    found = {m.lower() for pair in re.findall(r"\b(direct|regular)\s+plan\b|-\s*(direct|regular)\s*(?=-|$)", name, re.IGNORECASE) for m in pair if m}
    return found.pop() if len(found) == 1 else None


async def prepare_scheme(session: AsyncSession, firm: Firm, role, *, amfi_code=None, asset_class: str | None = None, tax_class: str | None = None,
                         document: str | None = None, plan: str | None = None, symbol: str | None = None, scheme: str | None = None,
                         amc: str | None = None) -> dict:
    """Everything adding would refuse, refused without writing. Reads AMFI's file for the code."""
    _may_record(firm, role)
    code = str(amfi_code or "").strip()
    if not re.fullmatch(r"\d{3,9}", code):
        raise SchemeError("Give the scheme's AMFI code, digits only.")
    here = await _instruments(session, firm.id)
    taken = next((i for i in here if str(identity(i)["amfi_code"] or "") == code), None)
    if taken is not None:
        raise SchemeError(f"AMFI code {code} is already {taken.symbol} here. Record its facts instead.")
    cls = _choice(asset_class, {c.value: c.value for c in AssetClass}, "asset class")
    if cls is None:
        raise SchemeError(f"Say its asset class: one of {', '.join(c.value for c in AssetClass)}. It is not read from the category.")
    klass = _choice(tax_class, TAX_CLASSES, "tax class")
    if klass is None:
        raise SchemeError(f"Say how the Act treats it, as the scheme document shows: one of {', '.join(TAX_CLASSES)}. It is never read from the category.")
    named = _document(document)
    said_plan = re.sub(r"\s*plan$", "", str(plan or "").strip().lower()) or None
    if said_plan is not None and said_plan not in PLANS:
        raise SchemeError("The plan is direct or regular.")

    found, why = await marketdata.fetch_amfi_schemes({code})
    if why:
        raise SchemeError(f"{why}, so the code cannot be checked. Nothing is added without AMFI's line for it.")
    line = found.get(code)
    if line is None:
        raise SchemeError(f"AMFI's NAV file has no scheme with the code {code} in a layout read here, so nothing is added.")
    from_file = _plan_in_column(line.plan) or _plan_in_name(line.name)
    if from_file and said_plan and from_file != said_plan:
        raise SchemeError(f"AMFI's line for {code} is the {from_file} plan, not the {said_plan} plan: check the code.")
    chosen = from_file or said_plan
    if chosen is None:
        raise SchemeError(f"AMFI's line for {code} does not say whether it is the direct or the regular plan. Give it, as the scheme document states it.")
    name = line.name
    for part in (line.plan, line.option):
        if part and part.lower() not in name.lower():
            name = f"{name} - {part}"
    if line.isin:
        same = next((i for i in here if str(identity(i)["isin"] or "").upper() == line.isin), None)
        if same is not None:
            raise SchemeError(f"ISIN {line.isin} is already {same.symbol} here.")
    house = _text(amc, 200, "fund house's name")
    if house and line.amc and house.lower() != line.amc.lower():
        raise SchemeError(f"AMFI lists {code} under {line.amc}, not {house}: check the code.")
    base = _text(scheme, 200, "scheme's name")
    if base is None:
        if line.plan:       # the layout keeps the plan apart, so the name column is the scheme
            base = line.name
        else:
            cut = re.split(r"\s*-\s*(?:direct|regular)\b", line.name, maxsplit=1, flags=re.IGNORECASE)
            base = cut[0].strip() if len(cut) > 1 else None
    sym = (_text(symbol, 32, "symbol") or f"AMFI-{code}").upper()
    if any(i.symbol.upper() == sym for i in here):
        raise SchemeError(f"{sym} is already a product here. Give another symbol.")
    return {"symbol": sym, "name": name[:200], "asset_class": cls, "amfi_code": code, "isin": line.isin, "plan": chosen,
            "plan_from": "AMFI's line" if from_file else "the scheme document", "scheme": base, "amc": line.amc or house,
            "tax_class": klass, "category": line.category, "document": named}


async def add_scheme(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> Instrument:
    """The instrument, with what AMFI's file says and the tax class the person read. No price is written."""
    ready = await prepare_scheme(session, firm, role, **terms)
    tags = {"amfi_code": ready["amfi_code"], "isin": ready["isin"], "scheme": ready["scheme"], "amc": ready["amc"],
            "fund_plan": ready["plan"], "tax_class": ready["tax_class"], "tax_class_document": ready["document"],
            "amfi_category": ready["category"]}
    inst = Instrument(firm_id=firm.id, symbol=ready["symbol"], name=ready["name"], asset_class=ready["asset_class"],
                      market_type=MarketType.PUBLIC, currency="INR", market_symbol=None,
                      values_tags={k: v for k, v in tags.items() if v}, private_attributes={})
    session.add(inst)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="scheme_added", actor=by, content={
        "symbol": inst.symbol, "name": inst.name, "asset_class": ready["asset_class"], **inst.values_tags})
    return inst


# -- Recording facts ----------------------------------------------------------------------------------------------------

async def prepare_facts(session: AsyncSession, firm: Firm, role, *, symbol: str | None = None, document: str | None = None, as_of=None,
                        cap_segment=None, debt_kind=None, credit_profile=None, exit_load=None, inflow_status=None, inflow_note=None,
                        aum_crore=None, aum_on=None, manager_name=None, manager_since=None, benchmark_name=None, option=None,
                        tax_class=None, amc=None, plan=None) -> dict:
    """Everything recording would refuse, refused without writing, and which facts would stand."""
    _may_record(firm, role)
    inst = await find(session, firm_id=firm.id, ref=symbol)
    today = firm_time.today(firm)
    named = _document(document)
    day = _date(as_of, "document's date", today)
    if day is None:
        raise SchemeError("Give the document's date, YYYY-MM-DD.")

    values: dict = {
        "cap_segment": _choice(cap_segment, CAP_SEGMENTS, "cap segment"), "debt_kind": _choice(debt_kind, DEBT_KINDS, "debt kind"),
        "credit_profile": parse_credit_profile(credit_profile), "exit_load": parse_exit_load(exit_load),
        "inflow_status": _choice(inflow_status, INFLOWS, "inflow status"), "inflow_note": _text(inflow_note, 300, "inflow note"),
        "manager_name": _text(manager_name, 200, "manager's name"), "manager_since": _date(manager_since, "date the manager took over", today),
        "benchmark_name": _text(benchmark_name, 200, "benchmark's name"), "option": _choice(option, OPTIONS, "option"),
        "aum": None, "aum_on": _date(aum_on, "date of the assets figure", today),
    }
    if aum_crore not in (None, ""):
        try:
            crore = float(str(aum_crore).replace(",", ""))
        except ValueError:
            raise SchemeError("Give the assets under management in rupees crore, as the document states them.")
        if not 0 < crore < 100_000_000:
            raise SchemeError("The assets under management, in rupees crore, must be above nothing: check the figure and its unit.")
        values["aum"] = round(crore * CRORE, 2)
    if (values["aum"] is None) != (values["aum_on"] is None):
        raise SchemeError("Assets under management go with the date they are stated for: give both.")
    if values["inflow_note"] and not values["inflow_status"]:
        raise SchemeError("An inflow note goes with the inflow status: open, limited or suspended.")
    if values["manager_since"] and not values["manager_name"]:
        raise SchemeError("The date a manager took over goes with the manager's name.")
    cls = str(inst.asset_class)
    if values["cap_segment"] and cls not in ("equity", "multi_asset"):
        raise SchemeError(f"{inst.symbol} is {cls.replace('_', ' ')}, so it takes no cap segment.")
    if (values["debt_kind"] or values["credit_profile"]) and cls not in ("fixed_income", "cash", "multi_asset"):
        raise SchemeError(f"{inst.symbol} is {cls.replace('_', ' ')}, so it takes no debt kind or credit profile.")

    # What the instrument itself carries: the tax class, fund house and plan.
    tags = inst.values_tags or {}
    marks: dict = {}
    klass = _choice(tax_class, TAX_CLASSES, "tax class")
    if klass:
        since = tags.get("tax_class_as_of")
        if since and day.isoformat() < since:
            raise SchemeError(f"The tax class on file is read from a document of {since}: a later document stands over an earlier one.")
        marks.update(tax_class=klass, tax_class_document=named, tax_class_as_of=day.isoformat())
    house = _text(amc, 200, "fund house's name")
    if house:
        marks["amc"] = house
    said_plan = re.sub(r"\s*plan$", "", str(plan or "").strip().lower()) or None
    if said_plan:
        if said_plan not in PLANS:
            raise SchemeError("The plan is direct or regular.")
        if tags.get("fund_plan") and tags["fund_plan"] != said_plan:
            raise SchemeError(f"{inst.symbol} is the {tags['fund_plan']} plan: the plan belongs to its AMFI code. Add the other plan by its own code.")
        if not tags.get("fund_plan"):
            marks["fund_plan"] = said_plan

    facts = {k: v for k, v in values.items() if v is not None}
    if not facts and not marks:
        raise SchemeError("Record at least one fact the document states.")
    rows = await history(session, firm_id=firm.id, instrument_id=inst.id)
    before = _stand(inst.id, rows)
    # A fact a later document already states is kept on record and does not stand.
    outranked = {lead: before.sources[lead] for lead in GROUPS if lead in facts and lead in before.sources and before.sources[lead].as_of > day}
    here = await schemes(session, firm_id=firm.id)
    others = [i for i in here if i.id != inst.id and tags.get("scheme") and identity(i)["scheme"] == tags.get("scheme")]
    return {"instrument": inst, "document": named, "as_of": day, "facts": facts, "marks": marks, "before": before, "outranked": outranked,
            "other_plans": others}


async def record_facts(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    ready = await prepare_facts(session, firm, role, **terms)
    inst, facts, marks = ready["instrument"], ready["facts"], ready["marks"]
    if facts:
        session.add(SchemeFact(created_at=utcnow(), firm_id=firm.id, instrument_id=inst.id, as_of=ready["as_of"], document=ready["document"],
                               recorded_by=by, recorded_by_role=str(role), **facts))
    if marks:
        inst.values_tags = {**(inst.values_tags or {}), **marks}
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="scheme_facts_recorded", actor=by, content={
        "symbol": inst.symbol, "document": ready["document"], "as_of": ready["as_of"].isoformat(),
        **{k: v.isoformat() if isinstance(v, date) else v for k, v in {**marks, **facts}.items()}})
    return ready


# -- Views ----------------------------------------------------------------------------------------------------------------

def facts_for_class(asset_class: str) -> list[str]:
    """The facts that mean something for this asset class."""
    hidden = set()
    if asset_class not in ("equity", "multi_asset"):
        hidden.update(EQUITY_FACTS)
    if asset_class not in ("fixed_income", "cash", "multi_asset"):
        hidden.update(DEBT_FACTS)
    return [k for k in LABELS if k not in hidden]


def show(values: dict, key: str, say) -> str | None:
    """One fact as figures and a few words, or None where it is not recorded. `values` is a facts dict."""
    value = values.get(key)
    if value is None:
        return None
    if key == "cap_segment":
        return CAP_SEGMENTS[value]
    if key == "debt_kind":
        return DEBT_KINDS[value]
    if key == "credit_profile":
        rest = round((1 - sum(value.values())) * 100, 2)
        parts = [f"{CREDIT_BUCKETS[k]} {round(v * 100, 2):g}%" for k, v in value.items()]
        return ", ".join(parts + ([f"not stated {rest:g}%"] if rest >= 0.5 else []))
    if key == "exit_load":
        return "; ".join(f"{round(s['rate'] * 100, 4):g}% within {s['within_days']} days" for s in value) or "Document states none"
    if key == "inflow_status":
        note = values.get("inflow_note")
        return f"{INFLOWS[value]}: {note}" if note else INFLOWS[value]
    if key == "aum":
        on = values.get("aum_on")
        return f"{say(value)} on {on.day} {on:%b %Y}" if on else say(value)
    if key == "manager_name":
        since = values.get("manager_since")
        return f"{value}, since {since.day} {since:%b %Y}" if since else value
    if key == "option":
        return OPTIONS[value]
    return str(value)


def _as_values(facts: SchemeFacts) -> dict:
    return {c: getattr(facts, c) for columns in GROUPS.values() for c in columns}


def _summary(inst: Instrument, facts: SchemeFacts, say) -> dict:
    ids, relevant, values = identity(inst), facts_for_class(str(inst.asset_class)), _as_values(facts)
    return {"symbol": inst.symbol, "name": inst.name, "asset_class": str(inst.asset_class), **ids,
            "tax_class_label": TAX_CLASSES.get(ids["tax_class"]) or ALL_TAX_CLASSES.get(ids["tax_class"] or ""),
            "suspended": facts.suspended, "recorded": sum(1 for k in relevant if values[k] is not None), "of": len(relevant),
            "kind": show(values, "cap_segment", say) or show(values, "debt_kind", say), "exit_load": show(values, "exit_load", say)}


async def view(session: AsyncSession, firm: Firm, inst: Instrument) -> dict:
    """One scheme: what AMFI and each document say, what is not recorded, and its latest real NAV."""
    from app.aurea_core.valuation import latest_prices

    say = markets.money_for(firm)
    rows = await history(session, firm_id=firm.id, instrument_id=inst.id)
    facts = _stand(inst.id, rows)
    values = _as_values(facts)
    price = (await latest_prices(session, firm.id)).get(inst.id)
    everything = await standing(session, firm_id=firm.id)
    scheme = identity(inst)["scheme"]
    others = [i for i in await schemes(session, firm_id=firm.id) if i.id != inst.id and scheme and identity(i)["scheme"] == scheme]
    listed = []
    for key in facts_for_class(str(inst.asset_class)):
        source = facts.sources.get(key)
        listed.append({"key": key, "label": LABELS[key], "value": show(values, key, say), "document": source.document if source else None,
                       "as_of": source.as_of.isoformat() if source else None})
    return {**_summary(inst, facts, say), "applies": True, "today": firm_time.today(firm).isoformat(), "facts": listed,
            "tax_class_document": (inst.values_tags or {}).get("tax_class_document"),
            "nav": {"close": float(price.close), "on": price.as_of.isoformat(), "source": price.source} if price is not None and price.is_real else None,
            "other_plans": [{"symbol": i.symbol, "plan": identity(i)["plan"], "suspended": bool(everything.get(i.id) and everything[i.id].suspended)} for i in others],
            "history": [{"as_of": r.as_of.isoformat(), "document": r.document, "recorded_by": r.recorded_by,
                         "facts": [LABELS[k] for k in LABELS if getattr(r, k) is not None]} for r in reversed(rows)],
            "not_modelled": NOT_MODELLED}


async def overview(session: AsyncSession, firm: Firm) -> dict:
    """Every scheme on file, with how much of what construction reads is recorded."""
    today = firm_time.today(firm).isoformat()
    if not applies(firm):
        return {"applies": False, "today": today, "schemes": []}
    say = markets.money_for(firm)
    everything = await standing(session, firm_id=firm.id)
    rows = [_summary(i, everything.get(i.id) or SchemeFacts(i.id), say) for i in await schemes(session, firm_id=firm.id)]
    return {"applies": True, "today": today, "schemes": rows, "suspended": sum(1 for r in rows if r["suspended"]),
            "with_facts": sum(1 for r in rows if r["recorded"])}
