"""The yearly cost of each program on India's ladder, side by side in rupees for one household (B-441, L200-3 India
sections 4, 5 and 10).

Every line comes from something on file, and says what:

  expense ratios   each scheme's ratio recorded from its document (`record_scheme_ter`), weighted over the lines of a mix
                   the person states, a model they name, or the models the household's mandates follow
  advice fee       the household's confirmed fee agreement on its Investment Adviser mandates, with SEBI's cap beside it
  everything else  a program's cost document as a person recorded it (`program_quote`): management fee or expense ratio,
                   custody, other charges, performance and exit terms, whether the advice fee is charged beside it

**A line with nothing on file is "not assessed", never a charge of nothing, and a program with such a line has no
total.** A recorded 0 is what the document states. No indicative figure is used. A performance fee is never worked out:
its terms are shown and the total says it is not in it. Exit terms are shown and are not a yearly cost. A program that
pays a third party is shown for comparison and not offered by a fee-only adviser (`product_distribution.fee_only`).

Two columns come from the models: direct plans plus the advice fee, and the same lines on regular plans, which pay the
distributor out of the ratio. The others come one for each cost document on file for a SIF, PMS or AIF, and one empty
column for a program with none. Columns stand in the ladder's order, never by cost, and nothing here recommends one.

`compare` writes nothing. The program-selection file keeps the comparison as it stood when a version was recorded
(`program_selection.record`), so a later document changes what is read today and not what is on file.
"""
from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import (billing, distribution_separation, fees as fees_core, firm_time, law_figures, markets, model_governance,
                            planning, pre_advice, product_distribution, product_gates, program_selection as ps, scheme_facts)
from app.core.db import utcnow
from app.models.billing import FeeArrangement
from app.models.graph import Account, Household, Mandate
from app.models.onboarding import FeeSchedule
from app.models.portfolio import Holding, Instrument, ModelPortfolio, TargetAllocation
from app.models.program_quote import ProgramQuote
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = ps.RECORDERS
READERS = ps.READERS
REFUSED_ROLE = "A program's cost document is recorded by an adviser or paraplanner."
REFUSED_READER = "The cost comparison is read by advisers, paraplanners, the portfolio team, compliance and branch leaders."
NOT_INDIA = "The program ladder and its costs are kept for an Indian firm."

MODEL_PROGRAMS = ("mf_model", "ria_direct")          # held through fund plans: their product cost is the schemes' ratios
QUOTED_PROGRAMS = ("sif", "pms", "aif_1_2", "aif_3")
PLAN_TEXT = {"direct": "Direct plans", "regular": "Regular plans"}
TITLES = {"direct": "Direct plans plus the advice fee", "regular": "Fund model on regular plans"}
NOT_ASSESSED, RECORDED, NONE_STATED, NOT_CHARGED = "not_assessed", "recorded", "none_stated", "not_charged"
CAP_KEYS = ["in_ia_fee_fixed_cap", "in_ia_fee_aua_cap"]
MAX_YEARS = 40
NOT_INCLUDED = [
    "Performance fees: the terms are shown and no figure is worked out",
    "Exit loads and exit charges: shown as terms, not a yearly cost",
    "GST on any fee, unless a cost document records it as a charge",
    "Tax, including tax a Category III fund pays itself",
    "Securities transaction tax, brokerage and demat charges, unless a cost document records them",
    "The cost of moving money into a program",
]
NOT_ADVICE = "Costs laid side by side from what is on file. Nothing here recommends a program."
NO_FIGURE = "No indicative or industry figure is used: a line with nothing on file is not assessed."


class CostError(ValueError):
    """This cannot be recorded or compared, with the reason."""


def _money(firm: Firm, amount: float) -> str:
    return markets.money(amount, firm.base_currency or "INR")


def _num(value) -> float | None:
    return None if value is None else float(value)


def _said_pct(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".") + "%"


# -- Recording a cost document -------------------------------------------------------------------------------------------

def _text(value: Any, most: int, label: str) -> str | None:
    text = " ".join(str(value or "").split())
    if len(text) > most:
        raise CostError(f"{label} is at most {most} characters.")
    return text or None


def _figure(value: Any, label: str, most: float, *, places: int = 4, least: float = 0.0) -> float | None:
    if value in (None, ""):
        return None
    try:
        figure = float(str(value).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        raise CostError(f"{label} must be a number, as the document states it.")
    if not (least <= figure <= most):
        raise CostError(f"{label} must be between {least:g} and {most:,.0f}: check the document and its unit.")
    return round(figure, places)


def _yes_no(value: Any, label: str) -> bool | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        return value
    said = str(value).strip().lower()
    if said in ("true", "yes", "1"):
        return True
    if said in ("false", "no", "0"):
        return False
    raise CostError(f"Say yes or no for {label}.")


def _program(value: Any) -> str:
    said = str(value or "").strip().lower().replace("-", "_").replace(" ", "_").replace("/", "_")
    program = ps.ALIASES.get(said, said)
    if program not in ps.PROGRAMS:
        raise CostError(f"A program is one of: {', '.join(ps.PROGRAMS)}.")
    return program


async def _household(session: AsyncSession, firm: Firm, household_id: Any) -> Household:
    try:
        hid = household_id if isinstance(household_id, uuid.UUID) else uuid.UUID(str(household_id))
    except (TypeError, ValueError):
        raise CostError("household_id must be an id from a read tool.")
    household = await session.get(Household, hid)
    if household is None or household.firm_id != firm.id:
        raise CostError("That household is not in this firm.")
    return household


async def _quote_rows(session: AsyncSession, firm_id: uuid.UUID) -> list[ProgramQuote]:
    return list((await session.execute(select(ProgramQuote).where(ProgramQuote.firm_id == firm_id).order_by(
        ProgramQuote.as_of, ProgramQuote.created_at, ProgramQuote.id))).scalars().all())


def _key(row) -> tuple:
    get = row.get if isinstance(row, dict) else lambda k: getattr(row, k)
    return (get("program"), get("plan"), (get("provider") or "").lower(), (get("product") or "").lower())


def standing_quotes(rows: list[ProgramQuote], household_id: uuid.UUID | None) -> list[ProgramQuote]:
    """The documents that stand for one household: the latest for each program, plan, provider and product, with the
    household's own standing over a provider's terms for any client. Another household's are never read."""
    latest: dict[tuple, ProgramQuote] = {}
    for r in rows:
        if r.household_id is None or r.household_id == household_id:
            latest[(r.household_id, *_key(r))] = r
    own = {_key(r) for (hid, *_), r in latest.items() if hid is not None}
    return [r for (hid, *_), r in latest.items() if hid is not None or _key(r) not in own]


def offered(firm: Firm, pays_third_party: bool | None) -> tuple[bool, str | None]:
    if pays_third_party and product_distribution.fee_only(firm):
        return False, "Shown for comparison only: it pays a third party, and a fee-only adviser offers nothing it is paid to distribute"
    return True, None


TERM_KEYS = ("program", "plan", "provider", "product", "symbol", "household_id", "fixed_pct", "fixed_amount", "custody_pct",
             "custody_amount", "other_pct", "other_amount", "other_label", "performance_pct", "hurdle_pct", "high_water_mark",
             "performance_terms", "exit_terms", "advice_fee_applies", "pays_third_party", "document", "as_of")
_STORED = ("fixed_pct", "fixed_amount", "custody_pct", "custody_amount", "other_pct", "other_amount", "other_label",
           "performance_pct", "hurdle_pct", "high_water_mark", "performance_terms", "exit_terms", "advice_fee_applies",
           "pays_third_party")


async def prepare_quote(session: AsyncSession, firm_id: uuid.UUID, *, role: str | None, program: Any = None, provider: Any = None,
                        document: Any = None, as_of: Any = None, household_id: Any = None, plan: Any = None, product: Any = None,
                        symbol: Any = None, fixed_pct=None, fixed_amount=None, custody_pct=None, custody_amount=None,
                        other_pct=None, other_amount=None, other_label=None, performance_pct=None, hurdle_pct=None,
                        high_water_mark=None, performance_terms=None, exit_terms=None, advice_fee_applies=None,
                        pays_third_party=None) -> dict:
    """Everything recording would refuse, refused without writing, and what would be recorded."""
    if role is None or str(role) not in RECORDERS:
        raise CostError(REFUSED_ROLE)
    firm = await session.get(Firm, firm_id)
    if not ps.applies(firm):
        raise CostError(NOT_INDIA)
    key = _program(program)
    label = ps.PROGRAMS[key]["label"]
    household = None
    if household_id not in (None, ""):
        household = await _household(session, firm, household_id)
        if household.left_on is not None:
            raise CostError(f"{household.name} has left the firm; a new cost document is not recorded for them.")
    shown = _text(document, 2000, "The document")
    if not shown or len(shown) < 5:
        raise CostError("Name the document the costs are read from: the proposal, price sheet or agreement, and where it is filed.")
    today = firm_time.today(firm)
    try:
        day = as_of if isinstance(as_of, date) else date.fromisoformat(str(as_of or "").strip()[:10])
    except ValueError:
        raise CostError("Give the document's date, YYYY-MM-DD.")
    if day > today:
        raise CostError("The document's date cannot be ahead.")
    who = _text(provider, 200, "The provider")
    if not who or len(who) < 2:
        raise CostError("Name the provider, as the document does.")

    terms: dict = {
        "fixed_pct": _figure(fixed_pct, "The management fee or expense ratio (percent a year)", 20),
        "fixed_amount": _figure(fixed_amount, "The yearly fee amount", 1e12, places=2),
        "custody_pct": _figure(custody_pct, "Custody (percent a year)", 10),
        "custody_amount": _figure(custody_amount, "The yearly custody amount", 1e12, places=2),
        "other_pct": _figure(other_pct, "Other charges (percent a year)", 10),
        "other_amount": _figure(other_amount, "The yearly amount of other charges", 1e12, places=2),
        "other_label": _text(other_label, 120, "What the other charges are"),
        "performance_pct": _figure(performance_pct, "The performance fee (percent of the gain the document names)", 60),
        "hurdle_pct": _figure(hurdle_pct, "The hurdle (percent)", 100),
        "high_water_mark": _yes_no(high_water_mark, "the high-water mark"),
        "performance_terms": _text(performance_terms, 2000, "The performance terms"),
        "exit_terms": _text(exit_terms, 2000, "The exit terms"),
        "advice_fee_applies": _yes_no(advice_fee_applies, "whether the advice fee is charged beside it"),
        "pays_third_party": _yes_no(pays_third_party, "whether it pays a third party"),
    }
    route = str(plan or "").strip().lower() or None
    name, instrument_id = _text(product, 200, "The product's name"), None
    if key in MODEL_PROGRAMS:
        if key == "ria_direct":
            route = route or "direct"
            if route != "direct":
                raise CostError(f"{label} is held in direct plans: record a regular-plan document under the fund model portfolio.")
        if route not in PLAN_TEXT:
            raise CostError(f"Say which plans the document is for: direct or regular ({label}).")
        typed = [k for k in ("fixed_pct", "fixed_amount", "performance_pct", "hurdle_pct", "high_water_mark", "performance_terms",
                             "advice_fee_applies", "pays_third_party") if terms[k] is not None]
        if typed or str(symbol or "").strip():
            raise CostError(f"For {label} the product cost comes from each scheme's recorded expense ratio and the advice fee from the fee "
                            "agreement. Record only custody, other charges and exit terms here.")
        if all(terms[k] is None for k in ("custody_pct", "custody_amount", "other_pct", "other_amount", "exit_terms")):
            raise CostError("Give what the document states: custody, other charges or exit terms. Give 0 where it states none.")
    else:
        if route:
            raise CostError(f"{label} has no direct or regular plan to name.")
        if str(symbol or "").strip():
            try:
                inst = await product_distribution.instrument(session, firm.id, str(symbol).strip())
            except product_distribution.DistributionError as exc:
                raise CostError(f"{exc} Give a product that is not on file in `product`, without a symbol.")
            category = await product_gates.category_of(session, firm, inst.id)
            if category and category not in ps.PROGRAMS[key]["categories"]:
                raise CostError(f"{inst.symbol} is on the shelf as {product_gates.CATEGORIES[category]['label']}, not {label}.")
            instrument_id, name = inst.id, name or inst.name[:200]
            market = await product_distribution.target_market(session, firm.id, inst.id)
            if market is not None and market.conflict == "third_party_payment":
                if terms["pays_third_party"] is False:
                    raise CostError(f"{inst.symbol}'s target market on file says it pays a third party.")
                terms["pays_third_party"] = True
        if all(terms[k] is None for k in ("fixed_pct", "fixed_amount", "custody_pct", "custody_amount", "other_pct", "other_amount",
                                          "performance_pct", "performance_terms", "exit_terms")):
            raise CostError("Give what the document states: a fee, custody, other charges, performance terms or exit terms.")
        if terms["advice_fee_applies"] is None:
            raise CostError("Say whether the household's advice fee is charged beside this program (advice_fee_applies: yes or no).")
        if terms["pays_third_party"] is None:
            raise CostError("Say whether the program pays anyone other than the client's adviser, such as a distributor's commission "
                            "(pays_third_party: yes or no), as the document states.")
        if (terms["hurdle_pct"] is not None or terms["high_water_mark"] is not None) \
                and terms["performance_pct"] is None and terms["performance_terms"] is None:
            raise CostError("A hurdle or high-water mark goes with the performance fee: give the fee or its terms.")
    if terms["other_label"] and terms["other_pct"] is None and terms["other_amount"] is None:
        raise CostError("Naming the other charges goes with their percentage or amount.")

    ready = {"program": key, "plan": route, "provider": who, "product": name, "instrument_id": instrument_id,
             "household_id": household.id if household else None, "document": shown, "as_of": day, **terms}
    same = [r for r in await _quote_rows(session, firm.id) if r.household_id == ready["household_id"] and _key(r) == _key(ready)]
    before = same[-1] if same else None
    if before is not None:
        if day < before.as_of:
            raise CostError(f"A document of {before.as_of.isoformat()} is already on file: a later one stands over an earlier one.")
        if day == before.as_of and before.document == shown and all(
                (_num(getattr(before, k)) if k.endswith(("_pct", "_amount")) else getattr(before, k)) == ready[k] for k in _STORED):
            raise CostError("Nothing changes: this cost document is already on file.")
    return {**ready, "firm": firm, "household": household, "before": before, "label": label}


def quote_view(firm: Firm, r: ProgramQuote, household: str | None = None) -> dict:
    ok, why = offered(firm, r.pays_third_party if r.program not in MODEL_PROGRAMS else r.plan == "regular")
    return {"id": str(r.id), "household_id": str(r.household_id) if r.household_id else None, "household": household,
            "program": r.program, "program_label": ps.PROGRAMS[r.program]["label"], "plan": r.plan, "provider": r.provider,
            "product": r.product, **{k: (_num(getattr(r, k)) if k.endswith(("_pct", "_amount")) else getattr(r, k)) for k in _STORED},
            "document": r.document, "as_of": r.as_of.isoformat(), "recorded_by": r.recorded_by, "offered": ok, "offered_note": why}


async def record_quote(session: AsyncSession, firm_id: uuid.UUID, *, recorded_by: str, role: str | None, **terms) -> dict:
    """Add a cost document. Edits nothing, places nothing and sends nothing."""
    p = await prepare_quote(session, firm_id, role=role, **terms)
    row = ProgramQuote(created_at=utcnow(), firm_id=firm_id, household_id=p["household_id"], program=p["program"], plan=p["plan"],
                       provider=p["provider"], product=p["product"], instrument_id=p["instrument_id"], document=p["document"],
                       as_of=p["as_of"], recorded_by=recorded_by, recorded_by_role=str(role), **{k: p[k] for k in _STORED})
    session.add(row)
    await session.flush()
    view = quote_view(p["firm"], row, p["household"].name if p["household"] else None)
    await ledger.append_entry(session, firm_id=firm_id, event_type="program_quote_recorded", actor=recorded_by, content={
        "quote_id": view["id"], "household_id": view["household_id"], "program": row.program, "plan": row.plan,
        "provider": row.provider, "as_of": view["as_of"], "document": row.document})
    return view


# -- The mix the models are worked on -------------------------------------------------------------------------------------

def _basis_line(inst: Instrument | None, weight: float, asset_class: str) -> dict:
    return {"instrument_id": str(inst.id) if inst else None, "symbol": inst.symbol if inst else None, "name": inst.name if inst else None,
            "asset_class": str(asset_class), "weight": round(float(weight), 6)}


async def _instruments(session: AsyncSession, firm_id: uuid.UUID) -> dict[uuid.UUID, Instrument]:
    return {i.id: i for i in (await session.execute(select(Instrument).where(Instrument.firm_id == firm_id))).scalars().all()}


async def _model_lines(session: AsyncSession, firm: Firm, model: ModelPortfolio, insts: dict) -> tuple[list[dict], dict]:
    approved = await model_governance.in_force(session, firm_id=firm.id, model_id=model.id)
    if approved is not None:
        lines = [(l.instrument_id, l.target_weight, l.asset_class) for l in approved.lines]
    else:
        rows = (await session.execute(select(TargetAllocation).where(TargetAllocation.model_id == model.id))).scalars().all()
        lines = [(r.instrument_id, float(r.target_weight), str(r.asset_class)) for r in rows]
        lines.sort(key=lambda l: (str(l[2]), -l[1]))
    meta = {"model_id": str(model.id), "model": model.name, "approved": approved is not None,
            "version": approved.label if approved else None, "vintage": approved.vintage if approved else None}
    return [_basis_line(insts.get(i), w, c) for i, w, c in lines], meta


async def _stated_lines(raw: Any, insts: dict) -> list[dict]:
    if not isinstance(raw, list) or not raw:
        raise CostError("A stated mix is a list of {symbol, weight}.")
    by_symbol = {i.symbol.upper(): i for i in insts.values()}
    parsed = []
    for item in raw:
        if not isinstance(item, dict):
            raise CostError("Give each line of the mix as a symbol and a weight.")
        symbol = str(item.get("symbol") or "").strip()
        inst = by_symbol.get(symbol.upper())
        if inst is None:
            raise CostError(f"{symbol or 'A line'} is not an instrument on this firm's file.")
        weight = _figure(item.get("weight"), f"The weight of {inst.symbol}", 100, places=6)
        if not weight:
            raise CostError(f"Give the weight of {inst.symbol}.")
        parsed.append((inst, weight))
    if len({i.id for i, _ in parsed}) != len(parsed):
        raise CostError("A scheme is given twice in the mix.")
    total = sum(w for _, w in parsed)
    scale = 100.0 if total > 1.5 else 1.0
    if abs(total / scale - 1) > 0.001:
        raise CostError(f"The weights of a mix add to 1 (or 100%): these add to {total:g}.")
    return [_basis_line(i, w / scale, str(i.asset_class)) for i, w in parsed]


async def _mandate_value(session: AsyncSession, mandate: Mandate) -> float:
    accounts = (await session.execute(select(Account).where(Account.mandate_id == mandate.id))).scalars().all()
    if not accounts:
        return 0.0
    held = (await session.execute(select(Holding.market_value).where(Holding.account_id.in_([a.id for a in accounts]),
                                                                     Holding.quantity > 0))).scalars().all()
    return sum(float(a.cash_balance or 0) for a in accounts) + sum(float(v or 0) for v in held)


async def _basis(session: AsyncSession, firm: Firm, household: Household, *, model: Any, lines: Any, insts: dict) -> dict:
    """The mix the model columns are worked on, and where it came from."""
    if lines not in (None, "", []):
        return {"kind": "stated_mix", "said": "A mix of schemes the person stated", "models": [],
                "lines": await _stated_lines(lines, insts), "missing": None}
    if str(model or "").strip():
        try:
            chosen = await model_governance.find(session, firm_id=firm.id, ref=str(model).strip())
        except model_governance.ModelError as exc:
            raise CostError(str(exc))
        out, meta = await _model_lines(session, firm, chosen, insts)
        said = f"{chosen.name} {meta['version']}" if meta["approved"] else f"{chosen.name}, not a committee-approved version"
        return {"kind": "model", "said": said, "models": [{**meta, "share": 1.0}], "lines": out,
                "missing": None if out else f"{chosen.name} has no lines on file"}
    followed: dict[uuid.UUID, list[Mandate]] = {}
    for m in await ps._mandates(session, firm, household.id):
        if m.model_portfolio_id:
            followed.setdefault(m.model_portfolio_id, []).append(m)
    none = {"kind": "none", "said": "No mix", "models": [], "lines": []}
    if not followed:
        return {**none, "missing": "No mandate of the household follows a model: name a model or state a mix"}
    values = {mid: sum([await _mandate_value(session, m) for m in ms]) for mid, ms in followed.items()}
    if len(followed) > 1 and any(v <= 0 for v in values.values()):
        return {**none, "missing": "The household's mandates follow more than one model and not every one has a value on file to weigh them by: "
                                   "name a model or state a mix"}
    total = sum(values.values())
    combined: dict[tuple, dict] = {}
    models = []
    for mid, mandates in followed.items():
        chosen = await session.get(ModelPortfolio, mid)
        if chosen is None or chosen.firm_id != firm.id:
            return {**none, "missing": "A mandate follows a model that is not on file"}
        share = 1.0 if len(followed) == 1 else values[mid] / total
        out, meta = await _model_lines(session, firm, chosen, insts)
        if not out:
            return {**none, "missing": f"{chosen.name} has no lines on file"}
        models.append({**meta, "share": round(share, 6), "mandates": sorted(m.name for m in mandates)})
        for line in out:
            mark = (line["instrument_id"], line["asset_class"])
            if mark in combined:
                combined[mark]["weight"] = round(combined[mark]["weight"] + line["weight"] * share, 6)
            else:
                combined[mark] = {**line, "weight": round(line["weight"] * share, 6)}
    models.sort(key=lambda m: m["model"])
    said = " and ".join(f"{m['model']} {m['version'] or '(not approved)'}" + (f" at {m['share']:.0%}" if len(models) > 1 else "") for m in models)
    if len(models) > 1:
        said += ", weighed by each mandate's value today"
    return {"kind": "household_models", "said": said, "models": models, "lines": list(combined.values()), "missing": None}


# -- Lines ---------------------------------------------------------------------------------------------------------------

def _line(name: str, label: str, state: str, said: str, *, amount: float | None = None, pct: float | None = None,
          source: dict | None = None, detail: list | None = None) -> dict:
    row = {"line": name, "label": label, "state": state, "amount": amount, "pct": pct, "said": said, "source": source}
    if detail is not None:
        row["detail"] = detail
    return row


def _source(r: ProgramQuote) -> dict:
    return {"document": r.document, "as_of": r.as_of.isoformat(), "recorded_by": r.recorded_by}


def _quoted(firm: Firm, r: ProgramQuote | None, name: str, label: str, pct_value, flat_value, amount: float | None, missing: str) -> dict:
    """One line read from a cost document: its percentage on the amount compared, its yearly amount, or both."""
    pct_value, flat_value = _num(pct_value), _num(flat_value)
    if r is None or (pct_value is None and flat_value is None):
        return _line(name, label, NOT_ASSESSED, missing)
    stated = " and ".join(s for s in (_said_pct(pct_value) + " a year" if pct_value is not None else None,
                                      _money(firm, flat_value) + " a year" if flat_value is not None else None) if s)
    if not (pct_value or flat_value):
        return _line(name, label, NONE_STATED, f"{label}: the document states none", amount=0.0, pct=pct_value, source=_source(r))
    if pct_value and amount is None:
        return _line(name, label, NOT_ASSESSED, f"{label} is {stated}: no amount is on file to work it on", pct=pct_value, source=_source(r))
    worked = round((amount or 0) * (pct_value or 0) / 100 + (flat_value or 0), 2)
    return _line(name, label, RECORDED, f"{label}: {stated}", amount=worked, pct=pct_value, source=_source(r))


def _products(firm: Firm, basis: dict, plan: str, ters: dict, insts: dict, amount: float | None) -> dict:
    """The schemes' expense ratios in one plan, weighted over the mix. One ratio not on file and the line is not assessed."""
    label = "Expense ratios"
    if basis["missing"]:
        return _line("product", label, NOT_ASSESSED, basis["missing"], detail=[])
    detail, needs = [], []
    for line in basis["lines"]:
        inst = insts.get(uuid.UUID(line["instrument_id"])) if line["instrument_id"] else None
        scheme = str((inst.values_tags or {}).get("scheme") or "").strip() if inst else ""
        row = {"symbol": line["symbol"], "scheme": scheme or None, "asset_class": line["asset_class"], "weight": line["weight"],
               "plan": plan, "ter": None, "as_of": None, "document": None, "amount": None, "needs": None}
        ter = ters.get((scheme.lower(), plan)) if scheme else None
        if inst is None:
            row["needs"] = f"the {line['asset_class'].replace('_', ' ')} line names no scheme"
        elif not scheme:
            row["needs"] = f"{inst.symbol} has no scheme on file, so no expense ratio"
        elif ter is None:
            row["needs"] = f"the {plan} plan's expense ratio of {scheme}"
        else:
            row.update(ter=float(ter.ter_pct), as_of=ter.as_of.isoformat(), document=ter.source_document)
            if amount is not None:
                row["amount"] = round(amount * line["weight"] * row["ter"] / 100, 2)
        if row["needs"]:
            needs.append(row["needs"])
        detail.append(row)
    weighted = None if needs else round(sum(d["weight"] * d["ter"] for d in detail), 6)
    if needs:
        return _line("product", label, NOT_ASSESSED, "Not on file: " + "; ".join(needs), detail=detail)
    if amount is None:
        return _line("product", label, NOT_ASSESSED, f"Weighted {_said_pct(weighted)} a year: no amount is on file to work it on",
                     pct=weighted, detail=detail)
    return _line("product", label, RECORDED, f"{PLAN_TEXT[plan]}, weighted {_said_pct(weighted)} a year",
                 amount=round(sum(d["amount"] for d in detail), 2), pct=weighted, detail=detail)


def _load_said(slabs: list | None) -> str:
    if slabs is None:
        return "exit load not recorded"
    if not slabs:
        return "the document states no exit load"
    return ", ".join(f"{_said_pct(s['rate'] * 100)} within {s['within_days']} days" for s in slabs)


def _loads(basis: dict, plan: str, insts: dict, facts: dict) -> list[str]:
    out = []
    for line in basis["lines"]:
        inst = insts.get(uuid.UUID(line["instrument_id"])) if line["instrument_id"] else None
        if inst is None:
            continue
        tags = inst.values_tags or {}
        if tags.get("scheme") and tags.get("fund_plan") not in (None, plan):
            inst = next((i for i in insts.values() if (i.values_tags or {}).get("scheme") == tags["scheme"]
                         and (i.values_tags or {}).get("fund_plan") == plan), None)
        if inst is None:
            out.append(f"{tags['scheme']}: the {plan} plan is not on file, exit load not recorded")
            continue
        held = facts.get(inst.id)
        out.append(f"{inst.symbol}: {_load_said(held.exit_load if held else None)}")
    return out


# -- The advice fee and its cap -------------------------------------------------------------------------------------------

async def _advice_fee(session: AsyncSession, firm: Firm, household_id: uuid.UUID, amount: float | None) -> dict:
    """The yearly advice fee under the household's confirmed agreement on its Investment Adviser mandates. A flat fee is
    what the agreement states. A percentage schedule is worked on the amount compared, and only where one schedule covers
    the household: how another amount would split between two is not on file."""
    def no(why: str) -> dict:
        return {"state": NOT_ASSESSED, "amount": None, "said": why, "agreements": [], "_groups": []}

    mandates = await pre_advice.adviser_mandates(session, firm, household_id)
    if not mandates:
        return no("No mandate under the Investment Adviser is on file for this household, so no advice fee is on file")
    ids = [m.id for m in mandates]
    arrangements = list((await session.execute(select(FeeArrangement).where(
        FeeArrangement.firm_id == firm.id, FeeArrangement.status == "active", FeeArrangement.mandate_id.in_(ids)))).scalars().all())
    covered = {a.mandate_id for a in arrangements}
    uncovered = [m.name for m in mandates if m.id not in covered and await _mandate_value(session, m) > 0]
    if uncovered:
        return no(f"No fee agreement is on file for {', '.join(uncovered)}")
    if not arrangements:
        return no("No fee agreement is on file for this household")
    names = {m.id: m.name for m in mandates}
    pending = [names[a.mandate_id] for a in arrangements if not a.is_confirmed]
    if pending:
        return no(f"The fee agreement for {', '.join(sorted(pending))} is not yet confirmed by a second person")
    schedules = {s.id: s for s in (await session.execute(select(FeeSchedule).where(FeeSchedule.firm_id == firm.id))).scalars().all()}
    groups: dict[tuple, list] = {}
    for a in sorted(arrangements, key=lambda a: names[a.mandate_id]):
        mark = ("hh", a.fee_schedule_id, a.billing_frequency, a.billing_method) if a.householding else ("solo", a.id)
        groups.setdefault(mark, []).append(a)
    chosen = [(schedules.get(members[0].fee_schedule_id), members) for members in groups.values()]
    if any(s is None for s, _ in chosen):
        return no("A fee agreement names a schedule that is not on file")
    foreign = sorted({s.currency for s, _ in chosen if s.currency != (firm.base_currency or "INR")})
    if foreign:
        return no(f"The fee schedule bills in {', '.join(foreign)}, and no conversion is applied")
    blank = [s.name for s, _ in chosen if (s.fee_type == "flat_fee" and s.flat_fee is None)
             or (s.fee_type == "flat_bps" and s.flat_bps is None) or (s.fee_type == "tiered_bps" and not s.tiers)]
    if blank:
        return no(f"The fee schedule {', '.join(blank)} states no rate")
    flat = all(s.fee_type == "flat_fee" for s, _ in chosen)
    if not flat and len(chosen) > 1:
        return no("The household has more than one fee agreement and one is a percentage of assets: how the amount compared would "
                  "split between them is not on file")
    if not flat and amount is None:
        return no("The fee is a percentage of assets and no amount is on file to work it on")
    agreements, total = [], 0.0
    for schedule, members in chosen:
        calc = fees_core.compute_annual_fee(schedule, amount if schedule.fee_type != "flat_fee" else 1.0)
        total += calc["annual_fee"]
        agreements.append({"schedule": schedule.name, "code": schedule.code, "fee_type": schedule.fee_type, "yearly": calc["annual_fee"],
                           "mandates": [names[a.mandate_id] for a in members],
                           "confirmed_by": sorted({a.confirmed_by for a in members}),
                           "effective_from": min(a.effective_from for a in members).isoformat()})
    total = round(total, 2)
    said = (f"The agreed fixed fee, {_money(firm, total)} a year" if flat else
            f"{chosen[0][0].name} worked on {_money(firm, amount)}: {_money(firm, total)} a year")
    return {"state": RECORDED, "amount": total, "said": said, "agreements": agreements, "_groups": [s for s, _ in chosen]}


def _advice_line(advice: dict) -> dict:
    source = None
    if advice["agreements"]:
        source = {"document": "Fee agreement on file: " + "; ".join(f"{a['schedule']} ({', '.join(a['mandates'])})" for a in advice["agreements"]),
                  "as_of": max(a["effective_from"] for a in advice["agreements"]),
                  "recorded_by": ", ".join(sorted({p for a in advice["agreements"] for p in a["confirmed_by"] if p}))}
    return _line("advice_fee", "Advice fee", advice["state"], advice["said"], amount=advice["amount"], source=source)


async def _fee_cap(session: AsyncSession, firm: Firm, household_id: uuid.UUID, advice: dict, today: date) -> dict:
    """SEBI's cap for the family beside the advice fee, as the billing preview reads it."""
    figures = law_figures.cited(CAP_KEYS, today)
    preview = await billing.preview(session, firm.id, as_of=today)
    view = next((e["fee_cap"] for e in preview["arrangements"] if e.get("household_id") == str(household_id) and e.get("fee_cap")
                 and not e["fee_cap"].get("earlier_year")), None)
    if view is None:
        return {"state": NOT_ASSESSED, "cap": None, "basis": None, "over": None, "figures": figures,
                "said": "No bill is worked for this household today, so its family's cap is not read"}
    if view.get("exempt"):
        return {"state": "exempt", "cap": None, "basis": view["basis"], "over": False, "figures": figures, "said": view["said"]}
    over = advice["amount"] is not None and advice["amount"] > view["cap"] + 0.005
    return {"state": "read", "cap": view["cap"], "basis": view["basis"], "year": view["year"], "over": bool(over or view["over"]),
            "billed_this_year": view["billed_this_year"], "yearly_charge": view["yearly_charge"], "figures": figures,
            "excludes_gst": view.get("excludes_gst", False),
            "said": f"Cap for {view['year']}: {_money(firm, view['cap'])} ({view['basis']}). GST is not counted. The billing run holds a bill over it."}


# -- Columns -------------------------------------------------------------------------------------------------------------

def _stack(key: str, program: str, programs: list[str], title: str, lines: list[dict], amount: float | None, *, provider=None,
           product=None, plan=None, is_offered=True, note=None, performance=None, exit_terms=None, quote_id=None) -> dict:
    """A column: its lines, and a total only where every line is on file."""
    missing = [l["said"] for l in lines if l["state"] == NOT_ASSESSED]
    if performance is not None and performance["state"] == "not_recorded":
        missing.append(performance["said"])
    total = None if missing else round(sum(l["amount"] for l in lines if l["state"] != NOT_CHARGED), 2)
    return {"key": key, "program": program, "programs": programs, "title": title, "provider": provider, "product": product,
            "plan": plan, "offered": is_offered, "offered_note": note, "lines": lines, "total": total,
            "total_pct": round(total / amount * 100, 4) if total is not None and amount else None, "missing": missing,
            "performance": performance, "exit_terms": exit_terms or [], "quote_id": quote_id,
            "total_note": "Before any performance fee" if performance and performance["state"] == "terms" else None}


def _performance(r: ProgramQuote | None) -> dict:
    if r is None or (r.performance_pct is None and not r.performance_terms):
        return {"state": "not_recorded", "pct": None, "hurdle_pct": None, "high_water_mark": None, "terms": None,
                "said": "Performance terms are not recorded"}
    pct, hurdle = _num(r.performance_pct), _num(r.hurdle_pct)
    if pct == 0 and not r.performance_terms:
        return {"state": "none", "pct": 0.0, "hurdle_pct": hurdle, "high_water_mark": r.high_water_mark, "terms": None,
                "said": "The document states no performance fee"}
    parts = [f"{_said_pct(pct)} performance fee" if pct is not None else "Performance fee"]
    if hurdle is not None:
        parts.append(f"over a {_said_pct(hurdle)} hurdle")
    if r.high_water_mark is not None:
        parts.append("with a high-water mark" if r.high_water_mark else "with no high-water mark")
    return {"state": "terms", "pct": pct, "hurdle_pct": hurdle, "high_water_mark": r.high_water_mark, "terms": r.performance_terms,
            "said": " ".join(parts) + (f". {r.performance_terms}" if r.performance_terms else "")}


def _route_quote(quotes: list[ProgramQuote], plan: str) -> ProgramQuote | None:
    mine = [r for r in quotes if r.program in MODEL_PROGRAMS and r.plan == plan]
    return max(mine, key=lambda r: (r.household_id is not None, r.as_of, r.created_at, str(r.id)), default=None)


def _model_stack(firm: Firm, plan: str, basis: dict, ters: dict, insts: dict, facts: dict, quotes: list, advice: dict,
                 amount: float | None) -> dict:
    quote = _route_quote(quotes, plan)
    word = PLAN_TEXT[plan].lower()
    lines = [
        _products(firm, basis, plan, ters, insts, amount),
        _quoted(firm, quote, "custody", "Custody", quote.custody_pct if quote else None, quote.custody_amount if quote else None, amount,
                f"No document on file states the custody charge for {word}"),
        _quoted(firm, quote, "other", (quote.other_label if quote and quote.other_label else "Other charges"),
                quote.other_pct if quote else None, quote.other_amount if quote else None, amount,
                f"No document on file states the other charges for {word}"),
    ]
    exits = _loads(basis, plan, insts, facts)
    if quote and quote.exit_terms:
        exits.append(quote.exit_terms)
    if plan == "direct":
        lines.append(_advice_line(advice))
        placing = ps.execution(firm, "ria_direct")
        is_offered = placing["state"] != "elsewhere"
        note = None if is_offered else "No licence on file lets the firm give this for a fee: shown for comparison"
        programs = ["mf_model", "ria_direct"]
    else:
        lines.append(_line("advice_fee", "Advice fee", NOT_CHARGED,
                           "No advice fee in this column: a regular plan's expense ratio pays the distributor"))
        is_offered, note = offered(firm, True)
        programs = ["mf_model"]
    return _stack(plan, "ria_direct" if plan == "direct" else "mf_model", programs, TITLES[plan], lines, amount,
                  provider=quote.provider if quote else None, plan=plan, is_offered=is_offered, note=note, exit_terms=exits,
                  quote_id=str(quote.id) if quote else None)


def _quote_stack(firm: Firm, program: str, r: ProgramQuote | None, advice: dict, amount: float | None) -> dict:
    label = ps.PROGRAMS[program]["label"]
    none = f"No cost document is on file for {label}"

    def miss(what: str) -> str:
        return none if r is None else f"{what} is not recorded for {r.provider}"

    lines = [
        _quoted(firm, r, "product", "Management fee or expense ratio", r.fixed_pct if r else None, r.fixed_amount if r else None, amount,
                miss("The management fee or expense ratio")),
        _quoted(firm, r, "custody", "Custody", r.custody_pct if r else None, r.custody_amount if r else None, amount, miss("The custody charge")),
        _quoted(firm, r, "other", (r.other_label if r and r.other_label else "Other charges"), r.other_pct if r else None,
                r.other_amount if r else None, amount, miss("Any other charge")),
    ]
    if r is None:
        lines.append(_line("advice_fee", "Advice fee", NOT_ASSESSED, f"{none}, so whether the advice fee is charged beside it is not recorded"))
    elif r.advice_fee_applies:
        lines.append(_advice_line(advice))
    else:
        lines.append(_line("advice_fee", "Advice fee", NOT_CHARGED, "Recorded as not charged beside this program", source=_source(r)))
    is_offered, note = offered(firm, r.pays_third_party if r else None)
    stack = _stack(f"quote:{r.id}" if r else program, program, [program], label, lines, amount, provider=r.provider if r else None,
                   product=r.product if r else None, is_offered=is_offered, note=note, performance=_performance(r),
                   exit_terms=[r.exit_terms] if r and r.exit_terms else [], quote_id=str(r.id) if r else None)
    if r is None:
        stack["missing"] = [none]    # one thing is missing: the document
    return stack


# -- The gap between direct and regular -----------------------------------------------------------------------------------

def _gap(firm: Firm, direct: dict, regular: dict) -> dict:
    """Regular less direct, in rupees a year: on the expense ratios alone, and on everything each column holds."""
    def of(stack: dict, name: str) -> float | None:
        line = next(l for l in stack["lines"] if l["line"] == name)
        return line["amount"] if line["state"] == RECORDED else None

    d, r = of(direct, "product"), of(regular, "product")
    ratios = round(r - d, 2) if d is not None and r is not None else None
    whole = round(regular["total"] - direct["total"], 2) if direct["total"] is not None and regular["total"] is not None else None
    said = []
    if ratios is not None:
        said.append(f"Expense ratios: regular plans cost {_money(firm, abs(ratios))} a year {'more' if ratios >= 0 else 'less'} than direct")
    else:
        said.append("The difference in expense ratios is not assessed")
    if whole is not None:
        said.append(f"all in, with the advice fee, regular plans cost {_money(firm, abs(whole))} a year {'more' if whole >= 0 else 'less'} "
                    "than direct plans plus the fee")
    else:
        said.append("the all-in difference is not assessed")
    return {"ratios": ratios, "all_in": whole, "said": "; ".join(said) + "."}


def _compound(firm: Firm, years: int, amount: float | None, basis: dict, direct: dict, regular: dict, advice: dict) -> dict:
    """What the two columns' costs leave of the amount after some years, on the assumption set's return for the mix.
    Arithmetic on stated figures, taken before fees: not a forecast."""
    aset = planning.assumption_set(firm.settings, firm.jurisdiction)
    out = {"years": years, "state": NOT_ASSESSED, "return": None, "direct": None, "regular": None, "difference": None,
           "assumptions": {"source": aset["source"], "version": aset["version"]}}
    if direct["total"] is None or regular["total"] is None or not amount:
        return {**out, "said": "The gap over years is not assessed: both model columns need a total and an amount."}
    unknown = sorted({l["asset_class"] for l in basis["lines"] if l["asset_class"] not in aset["cma"]})
    if unknown:
        return {**out, "said": f"The gap over years is not assessed: the assumption set has no return for {', '.join(unknown)}."}
    rate = sum(l["weight"] * float(aset["cma"][l["asset_class"]][0]) for l in basis["lines"])

    def after(stack: dict) -> float:
        lines = {l["line"]: l for l in stack["lines"]}
        percent = (lines["product"]["pct"] or 0) / 100
        flat = 0.0
        for name in ("custody", "other"):
            percent += (lines[name]["pct"] or 0) / 100
            flat += lines[name]["amount"] - round(amount * (lines[name]["pct"] or 0) / 100, 2)
        value = float(amount)
        for _ in range(years):
            fee = 0.0
            if lines["advice_fee"]["state"] == RECORDED:
                fee = sum(fees_core.compute_annual_fee(s, value if s.fee_type != "flat_fee" else 1.0)["annual_fee"] or 0
                          for s in advice["_groups"]) if value > 0 else 0.0
            value = max(value * (1 + rate) - (value * percent + flat + fee), 0.0)
        return round(value, 2)

    d, r = after(direct), after(regular)
    return {**out, "state": "worked", "return": round(rate, 6), "direct": d, "regular": r, "difference": round(d - r, 2),
            "said": (f"After {years} year(s) at {rate:.2%} a year before fees ({aset['source']} assumptions"
                     f"{', version ' + str(aset['version']) if aset['version'] else ', no version recorded'}): direct plans plus the fee leave "
                     f"{_money(firm, d)}, regular plans {_money(firm, r)}. Arithmetic on stated figures, not a forecast.")}


# -- The comparison ------------------------------------------------------------------------------------------------------

def _said(firm: Firm, view: dict) -> str:
    if view["amount"] is None:
        head = f"{view['household']}: no amount is on file to compare on. State an amount."
    else:
        head = f"{view['household']}: yearly cost on {_money(firm, view['amount'])} ({view['amount_basis']}). Model columns: {view['basis']['said']}."
    parts = []
    for s in view["stacks"]:
        name = s["title"] + (f" ({s['provider']})" if s["provider"] and s["program"] in QUOTED_PROGRAMS else "")
        if s["total"] is None:
            more = len(s["missing"]) - 2
            text = f"{name}: not assessed ({'; '.join(s['missing'][:2])}{f'; and {more} more' if more > 0 else ''})"
        else:
            text = f"{name}: {_money(firm, s['total'])} a year" + (", before any performance fee" if s["total_note"] else "")
        parts.append(text + (f" [{s['offered_note']}]" if s["offered_note"] else ""))
    tail = [view["gap"]["said"], view["advice_fee"]["said"] + ".", view["fee_cap"]["said"]]
    if view["compounding"]:
        tail.append(view["compounding"]["said"])
    return " ".join([head, ". ".join(parts) + ".", *tail, NO_FIGURE, "Nothing here recommends a program."])


async def compare(session: AsyncSession, firm_id: uuid.UUID, *, household_id: Any, amount: Any = None, model: Any = None,
                  lines: Any = None, years: Any = None, standing: dict | None = None) -> dict:
    """Each program's yearly cost for one household, side by side. Writes nothing."""
    firm = await session.get(Firm, firm_id)
    household = await _household(session, firm, household_id)
    today = firm_time.today(firm)
    base = {"household_id": str(household.id), "household": household.name, "as_of": today.isoformat(),
            "currency": firm.base_currency or "INR"}
    if not ps.applies(firm):
        return {**base, "applies": False, "stacks": [], "message": NOT_INDIA}
    span = None
    if years not in (None, "", 0):
        try:
            span = int(str(years))
        except ValueError:
            raise CostError("years is a whole number.")
        if not 1 <= span <= MAX_YEARS:
            raise CostError(f"years is between 1 and {MAX_YEARS}.")
    given = _figure(amount, "The amount compared", 1e13, places=2)
    if given is not None and given <= 0:
        raise CostError("The amount compared must be above nothing.")
    if given is not None:
        total, amount_basis = given, "the amount the person stated"
    else:
        money = await product_gates.investable(session, firm, household.id)
        total = money["amount"]
        amount_basis = "recorded financial assets today: managed, held away and cash" if total is not None else "no asset figure on file"
    insts = await _instruments(session, firm.id)
    basis = await _basis(session, firm, household, model=model, lines=lines, insts=insts)
    ters = distribution_separation._standing_ter(await distribution_separation._ter_rows(session, firm.id))
    facts = await scheme_facts.standing(session, firm_id=firm.id)
    quotes = standing_quotes(await _quote_rows(session, firm.id), household.id)
    advice = await _advice_fee(session, firm, household.id, total)

    direct = _model_stack(firm, "direct", basis, ters, insts, facts, quotes, advice, total)
    regular = _model_stack(firm, "regular", basis, ters, insts, facts, quotes, advice, total)
    stacks = [regular, direct]    # the ladder's order: the fund model, then adviser-led direct
    for program in QUOTED_PROGRAMS:
        mine = sorted((r for r in quotes if r.program == program),
                      key=lambda r: (r.household_id is None, r.provider.lower(), (r.product or "").lower()))
        stacks.extend(_quote_stack(firm, program, r, advice, total) for r in mine)
        if not mine:
            stacks.append(_quote_stack(firm, program, None, advice, total))
    if standing is None:
        held = await ps.current(session, household.id, firm_id=firm.id)
        standing = held["standing"] if held else {}
    _, gates = await ps.gates_today(session, firm, household.id)
    for s in stacks:
        # A column the firm does not offer carries no standing: a model chosen on direct plans is not the regular column chosen.
        s["standing"] = {p: standing[p] for p in s["programs"] if p in standing} if s["offered"] or s["program"] in QUOTED_PROGRAMS else {}
        gate = gates.get(s["program"])
        s["gate"] = {k: gate[k] for k in ("state", "state_text", "minimum", "said")} if gate else None
        s["amount_below_minimum"] = bool(gate and total is not None and total < gate["minimum"])
    view = {**base, "applies": True, "amount": total, "amount_basis": amount_basis, "basis": basis, "stacks": stacks,
            "gap": _gap(firm, direct, regular),
            "advice_fee": {k: v for k, v in advice.items() if not k.startswith("_")},
            "fee_cap": await _fee_cap(session, firm, household.id, advice, today),
            "compounding": _compound(firm, span, total, basis, direct, regular, advice) if span else None,
            "assessed": sum(1 for s in stacks if s["total"] is not None),
            "not_assessed": sum(1 for s in stacks if s["total"] is None),
            "not_included": NOT_INCLUDED, "note": NOT_ADVICE, "no_figure": NO_FIGURE}
    view["message"] = _said(firm, view)
    return view
