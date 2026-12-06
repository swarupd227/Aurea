"""The asset mix across a household's whole balance sheet (B-427, India L200-3 sections 3 and 10).

Everything net worth counts, by asset class: the managed book, holdings held elsewhere, and the recorded assets, in
equity (by cap segment), debt (by duration, with its credit), gold, REIT and InvIT, cash, property, business and
unclassified. The financial slice (all but property held directly, a business, physical gold and other assets) is
shown apart, and every class carries two shares: of the financial assets and of all assets. Debts are not taken off.

It counts what `balance_sheet.for_household` counts and nothing else, so the parts and the unclassified add up to the
assets there: holdings listed line by line stand in for a total recorded for the same owner at the same institution,
and money in another currency is listed and left out of every sum.

A class is never guessed, and never read from a name. It comes from, the first that applies:
    what a person recorded for the holding, or for its instrument (`record_class`, from a document);
    the savings class a held-away line was recorded as (EPF and PPF as debt, a Sovereign Gold Bond as gold, an
    NPS account's equity only as far as its statement states the share);
    a tax class a person recorded that names what the thing is (physical gold, land or a building, a foreign share);
    the firm's instrument the line names by ISIN or symbol, with what its documents state (`scheme_facts.py`);
    the class recorded on the held-away line itself, or the balance sheet item's kind.
Otherwise it is unclassified, with why. A hybrid or multi-asset holding with no recorded split is unclassified and is
not halved. A commodity is not read as gold until someone records it. Funds are not looked through.

Read API for other modules (firm_id is keyword-only):
    positions(session, household_id, firm_id=...)      [Position] or None: each thing owned, with its parts, whether it
                                                       is financial, and `account_id` or `holding_key` to assign it by.
                                                       A position's parts always add up to its value.
    summarise(positions)                               pure: totals, classes with subclasses and both shares, and the
                                                       debt by credit. Run it over any subset of positions.
    for_household(session, household_id, firm_id=...)  `summarise` over everything, with the positions, what is
                                                       unclassified and what is not converted; None if not this firm's.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import balance_sheet, consolidation, firm_time, india_savings, scheme_facts
from app.aurea_core.graph import household_brain, profile_held_away, replaced_by
from app.aurea_core.valuation import latest_prices
from app.core.db import utcnow
from app.models.asset_mix import AssetClassRecord
from app.models.consolidation import ConsolidationFacts
from app.models.enums import UserRole
from app.models.graph import Account, LegalEntity, Person
from app.models.held_away import HeldAwayHolding
from app.models.portfolio import Holding, Instrument
from app.models.tenant import Firm
from app.provenance import ledger

CLASSES = {"equity": "Equity", "debt": "Debt", "gold": "Gold", "reit_invit": "REIT and InvIT", "cash": "Cash", "property": "Property",
           "alternatives": "Alternatives", "commodity": "Other commodity", "business": "Business", "unclassified": "Unclassified"}
# Shown even at nothing, so a class with nothing on file reads as such.
ALWAYS = ("equity", "debt", "gold", "reit_invit", "cash", "property", "unclassified")
SAVINGS_SUBS = {"ppf": "small_savings", "ssy": "small_savings", "scss": "small_savings", "nsc": "small_savings", "epf": "provident_fund",
                "g_sec": "government_security", "listed_bond": "listed_bond", "mld": "mld",
                "po_td": "small_savings", "po_rd": "small_savings", "po_mis": "small_savings", "frsb": "government_security"}
SOVEREIGN_SAVINGS = ("ppf", "ssy", "scss", "nsc", "g_sec", "po_td", "po_rd", "po_mis", "frsb")
UNCLASSIFIED = {"no_class": "No instrument or class on file", "hybrid": "Hybrid or multi-asset, no split recorded",
                "commodity": "Commodity, not recorded as gold or other", "remainder": "Rest of the mix not recorded",
                "total_only": "A total with no holdings listed", "profile": "Profile figure, no holdings",
                "unit_linked": "Unit-linked, no split recorded", "other_asset": "Other asset"}
SUBS = {
    "equity": dict(scheme_facts.CAP_SEGMENTS),
    "debt": {**scheme_facts.DEBT_KINDS, "small_savings": "Small savings", "provident_fund": "Provident fund",
             "government_security": "Government security", "listed_bond": "Listed bond", "mld": "Market-linked debenture"},
    "gold": {"physical": "Physical gold", "digital": "Digital gold", "etf": "Gold ETF", "fund_of_etf": "Gold fund (fund of ETFs)",
             "sovereign_gold_bond": "Sovereign Gold Bond", "security": "Fund, ETF or paper gold"},
    "property": {"direct": "Held directly", "security": "Held as a security"},
    "unclassified": UNCLASSIFIED,
}
NO_SUB = {"equity": "Size not recorded", "debt": "Duration not recorded"}
# What a person may name as a class, and the subclasses they may name for it.
RECORDABLE = ("equity", "debt", "gold", "reit_invit", "cash", "property", "alternatives", "commodity")
# A gold fund fact: what the research team read from the scheme document (an ETF held in demat, or a fund of ETFs bought by SIP).
GOLD_FUND_KINDS = {"etf": "Gold ETF", "fund_of_etf": "Gold fund (fund of ETFs)"}
RECORD_SUBS = {"equity": scheme_facts.CAP_SEGMENTS, "debt": scheme_facts.DEBT_KINDS, "gold": GOLD_FUND_KINDS}
# What is not a security, read from where it is recorded: digital gold and physical gold (a disclosure, never a ban).
OUTSIDE_SECURITIES = (("gold", "physical"), ("gold", "digital"))
INSTRUMENT_RECORDERS = (UserRole.RESEARCH_CIO, UserRole.PORTFOLIO_TEAM)
HOLDING_RECORDERS = (UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.OPERATIONS)
READERS = (UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE, UserRole.OPERATIONS,
           UserRole.BRANCH_LEADER)
NOT_MODELLED = ["Funds are not looked through to what they hold",
                "A hybrid fund's split is read only where someone recorded it",
                "Debts are not taken off any class",
                "Money in another currency is not converted"]


class AssetMixError(ValueError):
    """This cannot be recorded, with the reason."""


@dataclass(frozen=True)
class Part:
    cls: str
    sub: str | None
    amount: float
    credit: dict | None = None       # a debt part's shares by rating, as fractions; what they leave out is not stated


@dataclass(frozen=True)
class Position:
    """One thing the household owns, as net worth counts it."""
    key: str
    source: str                      # managed | held_away | balance_item | profile
    name: str
    value: float
    financial: bool
    parts: tuple[Part, ...]
    basis: str
    owner_id: uuid.UUID | None = None
    owner: str | None = None
    symbol: str | None = None
    institution: str | None = None
    instrument_id: uuid.UUID | None = None
    account_id: uuid.UUID | None = None
    line_id: uuid.UUID | None = None
    holding_key: str | None = None
    synthetic: bool = False


@dataclass(frozen=True)
class Standing:
    """What stands for one instrument or holding: the latest document stating the parts, and the latest stating credit."""
    parts: list | None = None
    parts_from: tuple[date, str] | None = None
    credit: dict | None = None
    credit_from: tuple[date, str] | None = None


# -- Classifying (pure) ---------------------------------------------------------------------------------------------

def _by_class_on_file(asset_class: str | None) -> tuple[str, str | None]:
    """The class and subclass a recorded asset class reads as."""
    return {"equity": ("equity", None), "fixed_income": ("debt", None), "cash": ("cash", None), "property": ("property", "security"),
            "alternatives": ("alternatives", None), "commodity": ("unclassified", "commodity"),
            "multi_asset": ("unclassified", "hybrid")}.get(str(asset_class or ""), ("unclassified", "no_class"))


_BY_TAX_CLASS = {"physical_gold": ("gold", "physical"), "land_building": ("property", "direct"), "foreign_shares": ("equity", "international"),
                 "listed_equity": ("equity", None), "unlisted": ("equity", None), "unlisted_debt": ("debt", None),
                 "reit_invit": ("reit_invit", None)}
_PHYSICAL = ("physical_gold", "land_building")


def classify(*, instrument: Instrument | None = None, facts=None, own: Standing | None = None, general: Standing | None = None,
             line_class: str | None = None, savings: str | None = None, details: dict | None = None,
             tax_class: str | None = None) -> tuple[list[tuple[str, str | None, float]], bool, dict | None, str]:
    """([(class, subclass, share)] adding to 1, is it financial, the credit of its debt, what it was read from). Pure.
    `own` is what was recorded for this holding, `general` for its instrument, `facts` the instrument's scheme facts."""
    tags = (instrument.values_tags or {}) if instrument is not None else {}
    physical = tax_class in _PHYSICAL
    recorded = own if own and own.parts else general if general and general.parts else None
    if recorded:
        shares = [(p["class"], p.get("sub"), float(p["share"])) for p in recorded.parts]
        basis = "Recorded for this holding" if recorded is own else "Recorded for the instrument"
    elif savings:
        basis = "Savings class recorded"
        if savings == "nps":
            equity = (details or {}).get("equity_share_percent")
            shares = [("unclassified", "hybrid", 1.0)] if equity is None else [("equity", None, float(equity) / 100)]
            basis = basis if equity is None else "Equity share as the NPS statement states it"
        elif savings == "ulip":
            shares = [("unclassified", "unit_linked", 1.0)]
        elif savings == "sgb":
            shares = [("gold", "sovereign_gold_bond", 1.0)]
        elif savings in ("digital_gold", "physical_gold"):
            shares = [("gold", savings.split("_")[0], 1.0)]
        elif savings == "reit_invit":
            shares = [("reit_invit", None, 1.0)]
        else:
            shares = [("debt", SAVINGS_SUBS.get(savings), 1.0)]
    elif physical:
        shares, basis = [(*_BY_TAX_CLASS[tax_class], 1.0)], "Tax class recorded"
    elif instrument is not None:
        if tags.get("tax_class") == "reit_invit":
            shares, basis = [("reit_invit", None, 1.0)], "Instrument's class"
        else:
            shares, basis = [(*_by_class_on_file(str(instrument.asset_class)), 1.0)], "Instrument's class"
    elif tax_class in _BY_TAX_CLASS:
        shares, basis = [(*_BY_TAX_CLASS[tax_class], 1.0)], "Tax class recorded"
    else:
        cls, sub = _by_class_on_file(line_class)
        shares, basis = [(cls, sub, 1.0)], "Class recorded on the line" if line_class else "Nothing on file"

    filled = []
    for cls, sub, share in shares:
        if sub is None and facts is not None:
            sub = facts.cap_segment if cls == "equity" else facts.debt_kind if cls == "debt" else None
            if sub is not None:
                basis = basis if "scheme record" in basis else f"{basis} and scheme record"
        if sub is None and cls == "gold":
            sub = "physical" if physical else "security"
        if share > 0:
            filled.append((cls, sub, share))
    left = 1.0 - sum(s for _, _, s in filled)
    if left > 1e-6:
        filled.append(("unclassified", "remainder", left))

    credit = None
    if any(c == "debt" for c, _, _ in filled):
        credit = ((own.credit if own else None) or (general.credit if general else None)
                  or (facts.credit_profile if facts is not None else None) or ({"sovereign": 1.0} if savings in SOVEREIGN_SAVINGS else None))
    return filled, not (physical or savings == "physical_gold"), credit, basis


def split_value(value: float, shares: list[tuple[str, str | None, float]], credit: dict | None) -> tuple[Part, ...]:
    """The value in its parts, the last taking what rounding leaves so they add up to it."""
    out, used = [], 0.0
    for n, (cls, sub, share) in enumerate(shares):
        amount = value - used if n == len(shares) - 1 else round(value * share, 2)
        used += amount
        out.append(Part(cls, sub, amount, credit if cls == "debt" else None))
    return tuple(out)


def sub_label(cls: str, sub: str | None) -> str:
    return SUBS.get(cls, {}).get(sub) or NO_SUB.get(cls) or "Not recorded"


# -- Records --------------------------------------------------------------------------------------------------------

async def _rows(session: AsyncSession, firm_id: uuid.UUID) -> list[AssetClassRecord]:
    """Every record, the one that stands last."""
    return list((await session.execute(select(AssetClassRecord).where(AssetClassRecord.firm_id == firm_id)
                .order_by(AssetClassRecord.as_of, AssetClassRecord.created_at, AssetClassRecord.id))).scalars().all())


def _stand(rows: list[AssetClassRecord]) -> Standing:
    out: dict = {}
    for r in rows:        # oldest document first, so a later one that states a thing stands over it
        if r.parts is not None:
            out["parts"], out["parts_from"] = r.parts, (r.as_of, r.document)
        if r.credit_profile is not None:
            out["credit"], out["credit_from"] = r.credit_profile, (r.as_of, r.document)
    return Standing(**out)


async def standing(session: AsyncSession, *, firm_id: uuid.UUID) -> tuple[dict, dict]:
    """({instrument_id: Standing}, {(household_id, holding_key): Standing})."""
    by_instrument: dict = {}
    by_holding: dict = {}
    for r in await _rows(session, firm_id):
        if r.instrument_id is not None:
            by_instrument.setdefault(r.instrument_id, []).append(r)
        elif r.holding_key:
            by_holding.setdefault((r.household_id, r.holding_key), []).append(r)
    return ({k: _stand(v) for k, v in by_instrument.items()}, {k: _stand(v) for k, v in by_holding.items()})


# -- Reading a household --------------------------------------------------------------------------------------------

def match_instrument(line: HeldAwayHolding, instruments: list[Instrument]) -> Instrument | None:
    """The firm's instrument a held-away line names, by ISIN, else by symbol. Never by name, and never by a symbol
    whose instrument carries a different ISIN from the line's."""
    isin, symbol = (line.isin or "").upper(), (line.symbol or "").upper()
    theirs = lambda i: str((i.values_tags or {}).get("isin") or "").upper()
    if isin:
        hit = next((i for i in instruments if theirs(i) == isin), None)
        if hit is not None:
            return hit
    if symbol:
        for i in instruments:
            if (i.symbol.upper() == symbol or (i.market_symbol or "").upper() == symbol) and not (isin and theirs(i) and theirs(i) != isin):
                return i
    return None


async def _tax_classes(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID) -> dict[str, str]:
    """The tax class a person recorded for each held-away holding (the consolidation workbench), the latest standing."""
    rows = (await session.execute(select(ConsolidationFacts).where(
        ConsolidationFacts.firm_id == firm_id, ConsolidationFacts.household_id == household_id,
        ConsolidationFacts.tax_class.is_not(None)).order_by(ConsolidationFacts.seq, ConsolidationFacts.created_at))).scalars().all()
    return {r.holding_key: r.tax_class for r in rows}


@dataclass
class _Context:
    """What reading any holding of this firm needs, loaded once."""
    instruments: list
    facts: dict
    by_instrument: dict
    by_holding: dict


async def _context(session: AsyncSession, firm_id: uuid.UUID) -> _Context:
    instruments = list((await session.execute(select(Instrument).where(Instrument.firm_id == firm_id)
                       .order_by(Instrument.symbol))).scalars().all())
    by_instrument, by_holding = await standing(session, firm_id=firm_id)
    return _Context(instruments, await scheme_facts.standing(session, firm_id=firm_id), by_instrument, by_holding)


def _line_reading(ctx: _Context, line: HeldAwayHolding, tax_class: str | None) -> dict:
    """The arguments `classify` takes for one held-away line."""
    attributes = line.attributes or {}
    savings = attributes.get("savings_kind") if attributes.get("savings_kind") in india_savings.KINDS else None
    inst = match_instrument(line, ctx.instruments)
    return {"instrument": inst, "facts": ctx.facts.get(inst.id) if inst else None,
            "own": ctx.by_holding.get((line.household_id, consolidation.holding_key(line))),
            "general": ctx.by_instrument.get(inst.id) if inst else None, "line_class": line.asset_class, "savings": savings,
            "details": attributes.get("details"), "tax_class": tax_class}


async def positions(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID) -> list[Position] | None:
    """Everything the household owns that net worth counts, each in its parts, or None if it is not this firm's."""
    brain = await household_brain(session, household_id, firm_id=firm_id)
    if brain is None:
        return None
    household_id = uuid.UUID(brain["household"]["id"])
    firm = await session.get(Firm, firm_id)
    ctx = await _context(session, firm_id)
    by_id = {i.id: i for i in ctx.instruments}
    persons = (await session.execute(select(Person).where(Person.household_id == household_id))).scalars().all()
    entities = (await session.execute(select(LegalEntity).where(LegalEntity.household_id == household_id))).scalars().all()
    names = {p.id: p.full_name for p in persons} | {e.id: e.name for e in entities}
    out: list[Position] = []

    def add(key, source, name, value, shares, financial, credit, basis, **more):
        if round(value, 2) == 0:
            return
        owner_id = more.get("owner_id")
        out.append(Position(key=key, source=source, name=name, value=value, financial=financial,
                            parts=split_value(value, shares, credit), basis=basis,
                            owner=names.get(owner_id) if owner_id else "Joint", **more))

    # The managed book: each holding and each account's cash.
    owners = {m["id"]: m["person_id"] or m["entity_id"] for m in brain["mandates"]}
    prices = await latest_prices(session, firm_id)
    for view in brain["accounts"]:
        account = await session.get(Account, uuid.UUID(view["id"]))
        owner = owners.get(view["mandate_id"])
        owner = uuid.UUID(owner) if owner else None
        cash = float(account.cash_balance or 0)
        add(f"account:{account.id}:cash", "managed", f"Cash, {account.name}", cash, [("cash", None, 1.0)], True, None, "Account cash",
            owner_id=owner, institution=account.custodian, account_id=account.id)
        held = (await session.execute(select(Holding).where(Holding.account_id == account.id).order_by(Holding.id))).scalars().all()
        for h in held:
            inst = by_id.get(h.instrument_id)
            price = prices.get(h.instrument_id)
            shares, financial, credit, basis = classify(instrument=inst, facts=ctx.facts.get(h.instrument_id),
                                                        general=ctx.by_instrument.get(h.instrument_id))
            add(f"holding:{h.id}", "managed", inst.name if inst else "Unknown instrument", float(h.market_value or 0), shares, financial,
                credit, basis, owner_id=owner, symbol=inst.symbol if inst else None, institution=account.custodian,
                instrument_id=h.instrument_id, account_id=account.id,
                synthetic=bool(price is not None and price.source == "synthetic"))

    # Held elsewhere, line by line.
    items = await balance_sheet.current_items(session, household_id, firm_id=firm_id)
    usable, _ = balance_sheet.in_currency(items, firm)
    lines, _ = await balance_sheet.held_away_lines(session, household_id, firm=firm)
    taxed = await _tax_classes(session, firm_id, household_id)
    for line in sorted(lines, key=lambda l: (l.institution, l.instrument_name, str(l.id))):
        key = consolidation.holding_key(line)
        reading = _line_reading(ctx, line, taxed.get(key))
        shares, financial, credit, basis = classify(**reading)
        inst = reading["instrument"]
        add(f"line:{line.id}", "held_away", line.instrument_name, float(line.value), shares, financial, credit, basis,
            owner_id=line.person_id or line.entity_id, symbol=line.symbol or (inst.symbol if inst else None), institution=line.institution,
            instrument_id=inst.id if inst else None, line_id=line.id, holding_key=key)

    # Recorded assets that net worth counts.
    kinds = {"cash": ("cash", None, True), "property": ("property", "direct", False), "business": ("business", None, False),
             "gold": ("gold", "physical", False), "held_away_investment": ("unclassified", "total_only", True),
             "pension": ("unclassified", "total_only", True), "other_asset": ("unclassified", "other_asset", False)}
    for item in balance_sheet.counted_items(usable, lines):
        if item.side != "asset":
            continue
        cls, sub, financial = kinds.get(item.kind, ("unclassified", "no_class", False))
        add(f"item:{item.id}", "balance_item", item.name, float(item.amount), [(cls, sub, 1.0)], financial, None, "Balance sheet item",
            owner_id=item.person_id)

    # What a person's profile states, where nothing recorded stands in for it.
    stated = [(p, "held_away", "Held elsewhere, as the profile states", amount) for p, amount in profile_held_away(persons, usable, lines)]
    stated += [(p, "retirement", "Retirement accounts, as the profile states", balance_sheet.retirement_accounts_of(p))
               for p in persons if not replaced_by(usable, "pension", p)]
    for p, what, name, amount in stated:
        add(f"profile:{p.id}:{what}", "profile", name, amount, [("unclassified", "profile", 1.0)], True, None, "Profile figure",
            owner_id=p.id)
    return out


def summarise(held: list[Position]) -> dict:
    """Totals, each class with its subclasses and both shares, and the debt by credit. Pure."""
    assets = sum(p.value for p in held)
    financial = sum(p.value for p in held if p.financial)
    amounts: dict = {}
    credit: dict = {}
    for p in held:
        for part in p.parts:
            row = amounts.setdefault(part.cls, {}).setdefault(part.sub, [0.0, 0.0])
            row[0] += part.amount
            row[1] += part.amount if p.financial else 0.0
            if part.cls == "debt":
                profile = part.credit or {}
                for bucket, share in profile.items():
                    credit[bucket] = credit.get(bucket, 0.0) + part.amount * share
                rest = 1.0 - sum(profile.values())
                if rest > 1e-6:
                    credit["not_stated"] = credit.get("not_stated", 0.0) + part.amount * rest

    def shares(total: float, in_financial: float) -> dict:
        return {"amount": round(total, 2), "financial": round(in_financial, 2),
                "share_of_assets": round(total / assets, 4) if assets > 0 else None,
                "share_of_financial": round(in_financial / financial, 4) if financial > 0 else None}

    classes = []
    for cls, label in CLASSES.items():
        subs = amounts.get(cls, {})
        if not subs and cls not in ALWAYS:
            continue
        order = list(SUBS.get(cls, {})) + [None]
        listed = [{"key": s, "label": sub_label(cls, s), **shares(*subs[s])} for s in sorted(subs, key=lambda s: order.index(s) if s in order else len(order))]
        # A class with nothing to tell apart lists no subclass.
        if cls not in NO_SUB and all(s["key"] is None for s in listed):
            listed = []
        classes.append({"key": cls, "label": label, **shares(sum(v[0] for v in subs.values()), sum(v[1] for v in subs.values())), "subs": listed})
    debt = sum(v[0] for v in amounts.get("debt", {}).values())
    labels = {**scheme_facts.CREDIT_BUCKETS, "not_stated": "Not stated"}
    return {
        "totals": {"assets": round(assets, 2), "financial": round(financial, 2), "not_financial": round(assets - financial, 2),
                   "unclassified": round(sum(v[0] for v in amounts.get("unclassified", {}).values()), 2)},
        "classes": classes,
        "outside_securities": _outside_securities(amounts, assets),
        "debt_credit": [{"key": k, "label": labels[k], "amount": round(credit[k], 2), "share_of_debt": round(credit[k] / debt, 4)}
                        for k in labels if debt > 0 and round(credit.get(k, 0.0), 2) != 0],
    }


def _outside_securities(amounts: dict, assets: float) -> dict:
    """What is held as digital or physical gold: outside securities regulation, shown beside the mix and never taken out of it."""
    parts = [{"key": sub, "label": sub_label(cls, sub), "amount": round(amounts.get(cls, {}).get(sub, (0.0, 0.0))[0], 2)}
             for cls, sub in OUTSIDE_SECURITIES if amounts.get(cls, {}).get(sub, (0.0, 0.0))[0]]
    total = round(sum(x["amount"] for x in parts), 2)
    return {"amount": total, "share_of_assets": round(total / assets, 4) if assets > 0 and total else None, "parts": parts,
            "figure": "in_gold_outside_securities"}


def _view(p: Position) -> dict:
    ident = lambda v: str(v) if v else None
    return {"key": p.key, "source": p.source, "name": p.name, "symbol": p.symbol, "institution": p.institution, "owner": p.owner,
            "value": round(p.value, 2), "financial": p.financial, "basis": p.basis, "synthetic": p.synthetic,
            "account_id": ident(p.account_id), "line_id": ident(p.line_id), "holding_key": p.holding_key,
            "parts": [{"class": x.cls, "label": CLASSES[x.cls], "sub": x.sub,
                       "sub_label": sub_label(x.cls, x.sub) if x.sub or x.cls in NO_SUB else None, "amount": round(x.amount, 2)} for x in p.parts]}


async def for_household(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID) -> dict | None:
    held = await positions(session, household_id, firm_id=firm_id)
    if held is None:
        return None
    sheet = await balance_sheet.for_household(session, household_id, firm_id=firm_id)
    firm = await session.get(Firm, firm_id)
    _, foreign_lines = await balance_sheet.held_away_lines(session, uuid.UUID(sheet["household_id"]), firm=firm)
    unclassified = [{"key": p.key, "name": p.name, "symbol": p.symbol, "institution": p.institution, "owner": p.owner,
                     "line_id": str(p.line_id) if p.line_id else None, "financial": p.financial, "amount": round(x.amount, 2),
                     "why": x.sub, "why_label": UNCLASSIFIED.get(x.sub, UNCLASSIFIED["no_class"])}
                    for p in held for x in p.parts if x.cls == "unclassified" and round(x.amount, 2) != 0]
    unclassified.sort(key=lambda r: (-r["amount"], r["name"]))
    return {
        "household_id": sheet["household_id"], "household": sheet["household"], "currency": sheet["currency"],
        "as_of": firm_time.today(firm).isoformat(), **summarise(held),
        "positions": [_view(p) for p in sorted(held, key=lambda p: (-p.value, p.name, p.key))],
        "unclassified": unclassified,
        "not_converted": [{"name": i["name"], "amount": i["amount"], "currency": i["currency"], "kind": i["kind"]}
                          for i in sheet["not_converted"] if i["side"] == "asset"]
        + [{"name": l.instrument_name, "amount": float(l.value), "currency": l.currency, "kind": "held_away_holding"} for l in foreign_lines],
        "synthetic": any(p.synthetic for p in held),
        "not_modelled": NOT_MODELLED,
    }


# -- Recording ------------------------------------------------------------------------------------------------------

def _key(value) -> str:
    return re.sub(r"[\s\-/]+", "_", str(value or "").strip().lower()).strip("_")


def _class_named(value) -> str:
    said = _key(value)
    said = {"fixed_income": "debt", "reit": "reit_invit", "invit": "reit_invit", "reit_and_invit": "reit_invit",
            "other_commodity": "commodity"}.get(said, said)
    if said not in RECORDABLE:
        raise AssetMixError(f"The class is one of {', '.join(RECORDABLE)}.")
    return said


def _sub_named(cls: str, value) -> str | None:
    said = _key(value)
    if not said:
        return None
    if cls == "equity" and said not in scheme_facts.CAP_SEGMENTS:
        said = re.sub(r"_cap$", "", said)
    if cls not in RECORD_SUBS:
        raise AssetMixError(f"A subclass is recorded for equity (a cap segment), debt (a duration kind) or gold (a gold fund kind), not for {CLASSES[cls].lower()}.")
    if said not in RECORD_SUBS[cls]:
        raise AssetMixError(f"For {cls} the subclass is one of {', '.join(RECORD_SUBS[cls])}.")
    return said


_PIECE = re.compile(r"^([A-Za-z_ /\-]+?)(?:\s*:\s*([A-Za-z_ \-]+?))?\s+(\d+(?:\.\d+)?)\s*%$")


def parse_split(value) -> list[dict] | None:
    """A split as a document states it, e.g. "equity 65%; debt 30%; cash 5%" or "equity: large 40%; ...". What it leaves
    out of 100% stays unclassified."""
    if isinstance(value, (list, tuple)):
        value = "; ".join(str(v) for v in value)
    said = str(value or "").strip()
    if not said:
        return None
    seen: dict = {}
    for piece in (p.strip() for p in re.split(r"[;,]", said)):
        if not piece:
            continue
        found = _PIECE.match(piece)
        if not found:
            raise AssetMixError('Give the split as the document states it, for example "equity 65%; debt 30%; cash 5%".')
        cls = _class_named(found.group(1))
        sub = _sub_named(cls, found.group(2))
        share = float(found.group(3))
        if (cls, sub) in seen or not 0 < share <= 100:
            raise AssetMixError("Give each class of the split once, with a share above 0% and not above 100%.")
        seen[(cls, sub)] = share
    if not seen:
        return None
    if sum(seen.values()) > 100.5:
        raise AssetMixError("The shares add to more than 100%: check the document.")
    total = max(sum(seen.values()), 100.0)
    return [{"class": c, "sub": s, "share": round(v / total, 6)} for (c, s), v in seen.items()]


def allowed(*, instrument: Instrument | None = None, line_class: str | None = None, savings: str | None = None,
            tax_class: str | None = None) -> tuple[set[str] | None, bool]:
    """(the classes a record may name, or None for any; whether it is a hybrid, which takes a split). A record fills
    in what is not on file and never contradicts what is."""
    if savings:
        if savings in ("nps", "ulip"):
            return None, True
        return {{"sgb": "gold", "digital_gold": "gold", "physical_gold": "gold", "reit_invit": "reit_invit"}.get(savings, "debt")}, False
    if tax_class in _PHYSICAL:
        return {_BY_TAX_CLASS[tax_class][0]}, False
    if instrument is not None and (instrument.values_tags or {}).get("tax_class") == "reit_invit":
        return {"reit_invit"}, False
    on_file = str(instrument.asset_class) if instrument is not None else None
    if on_file is None:
        if tax_class in _BY_TAX_CLASS:
            return {_BY_TAX_CLASS[tax_class][0]}, False
        on_file = line_class
    if on_file == "multi_asset":
        return None, True
    return {"equity": {"equity"}, "fixed_income": {"debt"}, "cash": {"cash"}, "property": {"property", "reit_invit"},
            "alternatives": {"alternatives", "reit_invit"}, "commodity": {"gold", "commodity"}}.get(on_file or ""), False


def describe(shares: list[tuple[str, str | None, float]]) -> str:
    out = []
    for cls, sub, share in shares:
        label = CLASSES[cls] + (f" ({sub_label(cls, sub).lower()})" if sub or cls in NO_SUB else "")
        out.append(label if len(shares) == 1 else f"{label} {round(share * 100, 2):g}%")
    return ", ".join(out)


def _describe_credit(credit: dict | None) -> str | None:
    if not credit:
        return None
    return scheme_facts.show({"credit_profile": credit}, "credit_profile", str)


async def _find_instrument(ctx: _Context, ref: str) -> Instrument:
    said = " ".join(str(ref or "").split())
    hits = [i for i in ctx.instruments if i.symbol.upper() == said.upper()]
    hits = hits or [i for i in ctx.instruments if (i.market_symbol or "").upper() == said.upper()]
    hits = hits or [i for i in ctx.instruments if str((i.values_tags or {}).get("isin") or "").upper() == said.upper()]
    if not hits:
        words = [w for w in said.lower().replace("-", " ").split() if w not in ("the", "a", "an")]
        hits = [i for i in ctx.instruments if words and all(w in i.name.lower() for w in words)]
    if len(hits) > 1:
        raise AssetMixError(f"'{said}' names more than one: {', '.join(f'{i.symbol} ({i.name})' for i in hits[:6])}.")
    if not hits:
        raise AssetMixError(f"No instrument here is called {said}. A holding held elsewhere with none is named by its line id, from read_asset_mix.")
    return hits[0]


async def prepare_record(session: AsyncSession, firm: Firm, role, *, symbol: str | None = None, holding_id=None, asset_class=None,
                         sub_class=None, split=None, credit_profile=None, document: str | None = None, as_of=None) -> dict:
    """Everything recording would refuse, refused without writing, and how the holding reads before and after."""
    if bool(str(symbol or "").strip()) == bool(str(holding_id or "").strip()):
        raise AssetMixError("Name one thing: an instrument by its symbol, or one holding held elsewhere by its line id.")
    ctx = await _context(session, firm.id)
    line = household = None
    if holding_id:
        if role not in HOLDING_RECORDERS:
            raise AssetMixError("An adviser, paraplanner or operations records the class of one client's holding, from its statement.")
        try:
            line = await session.get(HeldAwayHolding, uuid.UUID(str(holding_id)))
        except ValueError:
            raise AssetMixError("Give the holding's line id, from read_asset_mix.")
        if line is None or line.firm_id != firm.id:
            raise AssetMixError("That holding was not found.")
        if line.status != "current":
            raise AssetMixError("That holding has ended. Name the line that stands for it now.")
        from app.models.graph import Household

        household = await session.get(Household, line.household_id)
        tax_class = (await _tax_classes(session, firm.id, line.household_id)).get(consolidation.holding_key(line))
        reading = _line_reading(ctx, line, tax_class)
        inst = reading["instrument"]
        label = f"{line.instrument_name} at {line.institution}"
    else:
        if role not in INSTRUMENT_RECORDERS:
            raise AssetMixError("The research team or the portfolio team records an instrument's class, which every holding of it reads.")
        inst = await _find_instrument(ctx, symbol)
        reading = {"instrument": inst, "facts": ctx.facts.get(inst.id), "general": ctx.by_instrument.get(inst.id)}
        label = f"{inst.symbol} · {inst.name}"

    named = " ".join(str(document or "").split())
    if not 5 <= len(named) <= 300:
        raise AssetMixError("Name the document this is read from (up to 300 characters): a factsheet, statement or scheme document.")
    today = firm_time.today(firm)
    if as_of in (None, ""):
        raise AssetMixError("Give the document's date, YYYY-MM-DD.")
    try:
        day = as_of if isinstance(as_of, date) else date.fromisoformat(str(as_of))
    except ValueError:
        raise AssetMixError("Give the document's date, YYYY-MM-DD.")
    if day > today:
        raise AssetMixError("The document's date cannot be ahead.")

    given_split = parse_split(split)
    if given_split and (str(asset_class or "").strip() or str(sub_class or "").strip()):
        raise AssetMixError("Give either one class or a split, not both.")
    if str(sub_class or "").strip() and not str(asset_class or "").strip():
        raise AssetMixError("A subclass goes with its class.")
    try:
        credit = scheme_facts.parse_credit_profile(credit_profile)
    except scheme_facts.SchemeError as exc:
        raise AssetMixError(str(exc))
    if scheme_facts.is_scheme(inst) and (str(sub_class or "").strip() or credit):
        raise AssetMixError(f"{inst.symbol} is a mutual fund scheme: its cap segment, debt kind and credit profile are recorded with "
                            "record_scheme_facts, from its documents.")
    classes, hybrid = allowed(instrument=inst, line_class=reading.get("line_class"), savings=reading.get("savings"),
                              tax_class=reading.get("tax_class"))
    parts = given_split
    if str(asset_class or "").strip():
        if hybrid:
            raise AssetMixError("This is a hybrid or multi-asset holding: record the split the document states, not one class.")
        cls = _class_named(asset_class)
        parts = [{"class": cls, "sub": _sub_named(cls, sub_class), "share": 1.0}]
    if not parts and not credit:
        raise AssetMixError("Record a class, a split or a credit profile, as the document states it.")
    if parts and classes is not None:
        wrong = sorted({p["class"] for p in parts} - classes)
        if wrong:
            raise AssetMixError(f"It is on file as {' or '.join(CLASSES[c].lower() for c in sorted(classes))}, so it is not recorded as "
                                f"{', '.join(CLASSES[c].lower() for c in wrong)}. Correct the class at its source if it is wrong.")

    which = "own" if line is not None else "general"
    before = reading.get(which) or Standing()
    shares, _, credit_before, _ = classify(**reading)
    parts_later = parts is not None and before.parts_from is not None and before.parts_from[0] > day
    credit_later = credit is not None and before.credit_from is not None and before.credit_from[0] > day
    merged = Standing(parts=parts if parts and not parts_later else before.parts,
                      parts_from=(day, named) if parts and not parts_later else before.parts_from,
                      credit=credit if credit and not credit_later else before.credit,
                      credit_from=(day, named) if credit and not credit_later else before.credit_from)
    after, _, credit_after, _ = classify(**{**reading, which: merged})
    if credit and not any(c == "debt" for c, _, _ in after):
        raise AssetMixError("A credit profile goes with debt, and none of this reads as debt.")
    return {"label": label, "instrument": inst, "line": line, "household": household, "document": named, "as_of": day, "parts": parts,
            "credit": credit, "reads_now": describe(shares), "will_read": describe(after), "credit_now": _describe_credit(credit_before),
            "credit_will": _describe_credit(credit_after), "outranked": parts_later or credit_later}


async def record_class(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    """Add the record. For one holding it returns the household's mix; for an instrument, how it now reads, and no
    client's figures."""
    ready = await prepare_record(session, firm, role, **terms)
    line, inst = ready["line"], ready["instrument"]
    row = AssetClassRecord(created_at=utcnow(), firm_id=firm.id, instrument_id=None if line is not None else inst.id,
                           household_id=line.household_id if line is not None else None,
                           holding_key=consolidation.holding_key(line) if line is not None else None, as_of=ready["as_of"],
                           document=ready["document"], parts=ready["parts"], credit_profile=ready["credit"], recorded_by=by,
                           recorded_by_role=str(role))
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="asset_class_recorded", actor=by, content={
        "record_id": str(row.id), "instrument": inst.symbol if line is None else None,
        "line_id": str(line.id) if line is not None else None, "household_id": str(line.household_id) if line is not None else None,
        "document": ready["document"], "as_of": ready["as_of"].isoformat(), "parts": ready["parts"], "credit_profile": ready["credit"]})
    said = {"recorded": ready["label"], "reads_as": ready["will_read"], "credit": ready["credit_will"], "outranked": ready["outranked"],
            "document": ready["document"], "document_date": ready["as_of"].isoformat()}
    if line is not None:
        return {**await for_household(session, line.household_id, firm_id=firm.id), **said}
    return {**said, "symbol": inst.symbol, "name": inst.name, "scope": "instrument"}
