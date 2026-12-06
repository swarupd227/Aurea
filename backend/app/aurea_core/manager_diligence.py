"""PMS and AIF manager diligence from documents (B-447, India L200-3 sections 4 and 8).

Everything here is what a person read off a manager's own document. There is no performance feed, nothing is fetched and
no return is worked out. Records are added and never edited; a product is one kind, manager and name, and anything not on
file reads "not assessed".

**Terms.** One record is one document and holds only the terms that document states. A later document (by its own date)
stands over an earlier one term by term, and each term shows the document it came from. For a Portfolio Manager the fee
terms are read against the caps on file, each a `law_figures` row with its source: the minimum investment, no upfront
fee, operating expenses and exit loads (`pms.py`'s own readings), a performance fee on the client's high-water mark and
direct onboarding. For an Alternative Investment Fund the minimum commitment is read against its row; no fee cap for a
fund is on file, and the screen says so. A Specialised Investment Fund (`sif`, B-537) is one strategy: its category, structure
(open ended, interval or close ended), subscription and redemption windows, short exposure limit and exit load are shown as
its document states them, and only its minimum is read against a row (`in_sif_min_ticket`, per PAN across a manager's
strategies); no limit on short exposure or exit load is on file, so none is read. The private placement memorandum's drawdown, gate, valuation and tenure terms
are shown as facts; nothing says what a memorandum ought to state.

**Returns.** Each period's figure as the document states it, with the basis it names. Only a Portfolio Manager's
SEBI-format time-weighted return can be verified, by a second person, against a source they name that is not the document
the figures came from. Everything else reads unverified or not in the regulator's format, and neither is stated to a
client. The format's own text has not been read (`in_pms_twrr_rule`): the check is the person's.

**Dispersion** across client accounts is the manager's figure. Where none is on file it reads "not provided".

Reads and records only. Nothing here recommends a manager, changes the shelf, a mandate or a holding, or says a manager
or the firm complies with anything.

Read API (firm_id is keyword-only):
    standing(session, firm_id=...)        {(kind, manager key, product key): Product} with the standing terms
    overview(session, firm, role=...)     every product on file, flags first
    view(session, firm, role=..., ...)    the products a person named
    aif_terms(session, firm_id=..., fund_name=..., today=...)    a fund's memorandum terms, by its name
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, law_figures, markets, pms, product_distribution, product_gates
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.manager_diligence import ManagerDiligence, ManagerReturns, ReturnsVerification
from app.models.portfolio import Instrument
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = frozenset({UserRole.RESEARCH_CIO, UserRole.PORTFOLIO_TEAM})
VERIFIERS = frozenset({UserRole.RESEARCH_CIO, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE})
READERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.RESEARCH_CIO, UserRole.COMPLIANCE,
                     UserRole.OPERATIONS, UserRole.BRANCH_LEADER, UserRole.ADMIN})
REFUSED_READ = "Manager diligence is read by the firm's staff."
NOT_INDIA = "PMS, SIF and AIF manager diligence is kept for an Indian firm."

KINDS = {"pms": "Portfolio Management Service", "aif": "Alternative Investment Fund", "sif": "Specialised Investment Fund"}
CATEGORIES = {"aif_1": "Category I", "aif_2": "Category II", "aif_3": "Category III"}
BASES = {"twrr": "SEBI-format TWRR, as stated", "model": "Model portfolio", "aggregate": "Aggregate across accounts", "irr": "IRR",
         "other": "Another basis"}
FEE_BASES = {"net": "Net of fees", "gross": "Gross of fees"}
PERIODS = {"1m": "1 month", "3m": "3 months", "6m": "6 months", "1y": "1 year", "2y": "2 years", "3y": "3 years", "5y": "5 years",
           "10y": "10 years", "since_inception": "Since inception"}
VERIFICATION_STATES = {"verified": "Verified", "withdrawn": "Withdrawn"}
RETURN_STATES = {"verified": "Verified", "unverified": "Unverified", "not_regulator_format": "Not SEBI-format TWRR"}
STRUCTURES = {"open_ended": "Open ended", "interval": "Interval", "close_ended": "Close ended"}
NOT_AIF_STRUCTURES = ("interval",)       # an interval structure is a SIF's: an AIF is open ended or close ended
FREQUENCIES = {"monthly": "Monthly", "quarterly": "Quarterly", "half_yearly": "Half yearly", "yearly": "Yearly"}
NONE_STATED = "none_stated"
PASS, FAIL, NA, NO_CAP = pms.PASS, pms.FAIL, pms.NA, "no_cap"
CHECK_LABELS = {PASS: "Within", FAIL: "Flagged", NA: "Not assessed", NO_CAP: "No cap on file"}

# term -> (label, the kinds it belongs to, how it is read, the group it is shown in)
BOTH = ("pms", "aif")
MINIMUM = ("pms", "aif", "sif")
TERMS: dict[str, tuple[str, tuple[str, ...], str, str]] = {
    "minimum_amount": ("Minimum investment", MINIMUM, "money", "fees"),
    "upfront_fee_pct": ("Upfront fee", BOTH, "pct_fee", "fees"),
    "management_fee_pct": ("Management fee a year", BOTH, "pct_fee", "fees"),
    "performance_fee_pct": ("Performance fee", BOTH, "pct", "fees"),
    "hurdle_pct": ("Hurdle a year", BOTH, "pct", "fees"),
    "high_water_mark": ("High-water mark", BOTH, "yes_no", "fees"),
    "operating_expense_pct": ("Operating expenses a year", BOTH, "pct_fee", "fees"),
    "exit_load_pct": ("Exit load by year", ("pms",), "loads", "fees"),
    "direct_onboarding": ("Direct onboarding offered", ("pms",), "yes_no", "fees"),
    "commitment_period_months": ("Commitment period, months", ("aif",), "whole", "drawdown"),
    "drawdown_notice_days": ("Drawdown notice, days", ("aif",), "whole", "drawdown"),
    "drawdown_terms": ("Drawdown and default", ("aif",), "words", "drawdown"),
    "structure": ("Structure", ("aif", "sif"), "structure", "gate"),
    "lock_in_months": ("Lock-in, months", ("aif",), "whole", "gate"),
    "gate_terms": ("Redemption gate", ("aif",), "gate", "gate"),
    "valuation_frequency": ("Valuation frequency", ("aif",), "frequency", "valuation"),
    "valuer": ("Valuer", ("aif",), "short", "valuation"),
    "valuation_terms": ("Valuation method", ("aif",), "words", "valuation"),
    "tenure_months": ("Tenure, months", ("aif",), "whole", "tenure"),
    "extension_months": ("Extension, months", ("aif",), "whole", "tenure"),
    # A SIF strategy (B-537): each as the strategy's own document states it; none is read against a limit here.
    "strategy_category": ("Strategy category", ("sif",), "short", "sif"),
    "subscription_terms": ("Subscription window", ("sif",), "words", "sif"),
    "redemption_terms": ("Redemption window", ("sif",), "words", "sif"),
    "short_exposure_pct": ("Short exposure limit, percent of net assets", ("sif",), "pct", "sif"),
    "sif_exit_load_terms": ("Exit load", ("sif",), "words", "fees"),
}
GROUPS = {"fees": "Fees and minimum", "drawdown": "Drawdown", "gate": "Gates and exit", "valuation": "Valuation", "tenure": "Tenure",
          "sif": "Strategy and liquidity"}
AIF_GROUPS = ("drawdown", "gate", "valuation", "tenure")
GROUPS_OF = {"pms": ("fees",), "aif": ("fees", *AIF_GROUPS), "sif": ("fees", "gate", "sif")}
PMS_LAW = ["in_pms_min_ticket", "in_pms_no_upfront_fee", "in_pms_opex_cap", "in_pms_exit_load_y1", "in_pms_exit_load_y2",
           "in_pms_exit_load_y3", "in_pms_high_water_mark_rule", "in_pms_direct_onboarding", "in_pms_twrr_rule"]
AIF_LAW = ["in_aif_min_ticket", "in_aif_documents"]
SIF_LAW = ["in_sif_min_ticket", "in_sif_framework_rule", "in_sif_strategy_terms_rule", "in_sif_derivative_statement_rule"]
NOT_FOR_CLIENT = "Not stated to a client: a return is stated only where verified."
NOTE = ("What a person recorded from each manager's document. Not on file is not assessed. A check within a cap does not mean the "
        "manager or the firm is compliant, and nothing here recommends a manager.")
NOT_MODELLED = [
    "No performance feed: no APMI or vendor figure is fetched, and no return is worked out",
    "The SEBI performance reporting format's own text: a person checks a return against the source they name",
    "A benchmark's own return: only a figure the manager's document states",
    "A fee cap for an Alternative Investment Fund: none is on file",
    "A Specialised Investment Fund's derivative, short-exposure and exit-load limits: none is on file, so each is shown as its document states it",
    "An accredited investor's lower minimum, and a fund manager's own employees",
    "Investment and operational diligence beyond these terms: team, process, custody and audit",
]


class DiligenceError(ValueError):
    """This cannot be recorded or read, with the reason."""


def applies(firm: Firm | None) -> bool:
    market = markets.for_firm(firm) if firm else None
    return market is not None and market.code == "IN"


def _may(firm: Firm, role, allowed: frozenset, said: str) -> None:
    if not applies(firm):
        raise DiligenceError(NOT_INDIA)
    if role not in allowed:
        raise DiligenceError(said)


def _may_read(role) -> None:
    if role not in READERS:
        raise DiligenceError(REFUSED_READ)


# -- Parsing ----------------------------------------------------------------------------------------------------------

def key_of(text) -> str:
    return " ".join(str(text or "").split()).casefold()


def _words(value, low: int, high: int, what: str, *, required: bool = True) -> str | None:
    said = " ".join(str(value or "").split())
    if not said and not required:
        return None
    if not low <= len(said) <= high:
        raise DiligenceError(f"Give {what}, in {low} to {high} characters.")
    return said


def _slug(value) -> str:
    return re.sub(r"[\s\-/]+", "_", str(value or "").strip().lower()).strip("_")


def _pick(value, choices: dict, what: str, aliases: dict | None = None) -> str:
    said = _slug(value)
    said = (aliases or {}).get(said, said)
    if said not in choices:
        raise DiligenceError(f"The {what} is one of {', '.join(choices)}.")
    return said


def kind_of(value) -> str:
    return _pick(value, KINDS, "kind", {"portfolio_management_service": "pms", "alternative_investment_fund": "aif",
                                        "specialised_investment_fund": "sif", "specialized_investment_fund": "sif"})


def category_of(value) -> str:
    return _pick(value, CATEGORIES, "category", {"aif_i": "aif_1", "aif_ii": "aif_2", "aif_iii": "aif_3", "category_i": "aif_1",
                                                 "category_ii": "aif_2", "category_iii": "aif_3", "1": "aif_1", "2": "aif_2",
                                                 "3": "aif_3", "i": "aif_1", "ii": "aif_2", "iii": "aif_3"})


def _day(value, what: str, today: date) -> date:
    if value in (None, ""):
        raise DiligenceError(f"Give {what}, YYYY-MM-DD.")
    try:
        day = value if isinstance(value, date) else date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        raise DiligenceError(f"Give {what} as YYYY-MM-DD.")
    if day > today:
        raise DiligenceError(f"{what[0].upper()}{what[1:]} cannot be in the future.")
    return day


def _number(value, what: str, low: float, high: float) -> float:
    try:
        n = float(str(value).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        raise DiligenceError(f"{what} is a number, as the document states it.")
    if not low <= n <= high:
        raise DiligenceError(f"{what} must be between {low:g} and {high:,.0f}: check the document and its unit.")
    return round(n, 4)


def _whole(value, what: str, low: int, high: int) -> int:
    n = _number(value, what, low, high)
    if n != int(n):
        raise DiligenceError(f"{what} is a whole number, as the document states it.")
    return int(n)


def _yes_no(value, what: str) -> bool:
    if isinstance(value, bool):
        return value
    said = str(value).strip().lower()
    if said in ("true", "yes", "1"):
        return True
    if said in ("false", "no", "0"):
        return False
    raise DiligenceError(f"Say yes or no for {what.lower()}, as the document states it.")


def _parse_term(term: str, value):
    label, _, how, _ = TERMS[term]
    if how == "money":
        return _number(value, label, 1, 1e13)
    if how == "pct_fee":
        return _number(value, label, 0, 20)
    if how == "pct":
        return _number(value, label, 0, 100)
    if how == "yes_no":
        return _yes_no(value, label)
    if how == "whole":
        return _whole(value, label, 0, 600 if term.endswith("months") else 365)
    if how == "words":
        return _words(value, 5, 600, label.lower())
    if how == "short":
        return _words(value, 3, 160, "the valuer or the strategy category, as the document names them")
    if how == "structure":
        return _pick(value, STRUCTURES, "structure", {"open": "open_ended", "closed": "close_ended", "closed_ended": "close_ended",
                                                      "close": "close_ended", "interval_fund": "interval", "interval_ended": "interval"})
    if how == "frequency":
        return _pick(value, FREQUENCIES, "valuation frequency", {"halfyearly": "half_yearly", "semi_annual": "half_yearly",
                                                                 "annual": "yearly", "annually": "yearly"})
    if how == "gate":
        if _slug(value) in ("none", "no_gate", NONE_STATED):
            return NONE_STATED
        return _words(value, 5, 600, "the redemption gate as the memorandum states it, or none")
    # loads: the first three years' shares, each a percentage; "none" is a document that states no exit load.
    if isinstance(value, str) and _slug(value) in ("none", "nil", NONE_STATED):
        return []
    parts = list(value) if isinstance(value, (list, tuple)) else [p for p in re.split(r"[,;]", str(value)) if p.strip()]
    if not parts or len(parts) > 3:
        raise DiligenceError("Give the exit load for up to the first three years, as percentages in order (2, 1, 0), or none.")
    return [_number(p, "An exit load", 0, 25) for p in parts]


def _objects(value, what: str) -> list[dict]:
    if value in (None, "", []):
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise DiligenceError(f"Give {what} as a list.")
    items = [value] if isinstance(value, dict) else list(value)
    if not all(isinstance(i, dict) for i in items):
        raise DiligenceError(f"Give {what} as a list, one entry a period.")
    if len(items) > len(PERIODS):
        raise DiligenceError(f"Give each period once in {what}.")
    return items


def _period(value) -> str:
    said = _slug(value)
    said = re.sub(r"_?(months?|mths?)$", "m", said)
    said = re.sub(r"_?(years?|yrs?)$", "y", said)
    said = {"inception": "since_inception", "si": "since_inception"}.get(said, said)
    if said not in PERIODS:
        raise DiligenceError(f"A period is one of {', '.join(PERIODS)}.")
    return said


def parse_periods(value, *, benchmark: str | None) -> list[dict]:
    out: dict[str, dict] = {}
    for item in _objects(value, "the returns"):
        period = _period(item.get("period"))
        if period in out:
            raise DiligenceError(f"{PERIODS[period]} is given twice.")
        if item.get("return_pct") in (None, ""):
            raise DiligenceError(f"Give the {PERIODS[period].lower()} return as return_pct, as the document states it.")
        against = item.get("benchmark_pct")
        if against not in (None, "") and not benchmark:
            raise DiligenceError("A benchmark figure needs the benchmark's name, as the document states it.")
        out[period] = {"period": period, "return_pct": _number(item["return_pct"], "A return", -100, 1000),
                       "benchmark_pct": None if against in (None, "") else _number(against, "A benchmark return", -100, 1000)}
    return [out[p] for p in PERIODS if p in out]


def parse_dispersion(value) -> list[dict]:
    out: dict[str, dict] = {}
    for item in _objects(value, "the dispersion"):
        period = _period(item.get("period"))
        if period in out:
            raise DiligenceError(f"Dispersion for {PERIODS[period].lower()} is given twice.")
        if item.get("highest_pct") in (None, "") or item.get("lowest_pct") in (None, ""):
            raise DiligenceError("Dispersion needs the highest and the lowest client account return (highest_pct and lowest_pct), "
                                 "as the manager states them.")
        high = _number(item["highest_pct"], "The highest return", -100, 1000)
        low = _number(item["lowest_pct"], "The lowest return", -100, 1000)
        if low > high:
            raise DiligenceError("The lowest account return cannot be above the highest.")
        mid = item.get("median_pct")
        mid = None if mid in (None, "") else _number(mid, "The median return", -100, 1000)
        if mid is not None and not low <= mid <= high:
            raise DiligenceError("The median lies between the lowest and the highest.")
        accounts = item.get("accounts")
        out[period] = {"period": period, "highest_pct": high, "lowest_pct": low, "median_pct": mid,
                       "accounts": None if accounts in (None, "") else _whole(accounts, "The number of accounts", 1, 10_000_000)}
    return [out[p] for p in PERIODS if p in out]


# -- Reading the records ----------------------------------------------------------------------------------------------

@dataclass
class Product:
    kind: str
    manager: str
    product: str
    category: str | None = None
    instrument_id: uuid.UUID | None = None
    terms: dict = field(default_factory=dict)       # term -> {value, document, as_of, recorded_by}
    records: list = field(default_factory=list)     # ManagerDiligence, oldest document first
    returns: list = field(default_factory=list)     # ManagerReturns, oldest first

    @property
    def key(self) -> tuple[str, str, str]:
        return self.kind, key_of(self.manager), key_of(self.product)


async def _diligence_rows(session: AsyncSession, firm_id: uuid.UUID) -> list[ManagerDiligence]:
    return list((await session.execute(select(ManagerDiligence).where(ManagerDiligence.firm_id == firm_id)
                                       .order_by(ManagerDiligence.as_of, ManagerDiligence.seq, ManagerDiligence.created_at))).scalars().all())


async def _returns_rows(session: AsyncSession, firm_id: uuid.UUID) -> list[ManagerReturns]:
    return list((await session.execute(select(ManagerReturns).where(ManagerReturns.firm_id == firm_id)
                                       .order_by(ManagerReturns.document_date, ManagerReturns.seq, ManagerReturns.created_at))).scalars().all())


async def _verification_rows(session: AsyncSession, firm_id: uuid.UUID) -> dict[uuid.UUID, list[ReturnsVerification]]:
    out: dict[uuid.UUID, list[ReturnsVerification]] = {}
    for r in (await session.execute(select(ReturnsVerification).where(ReturnsVerification.firm_id == firm_id)
                                    .order_by(ReturnsVerification.seq, ReturnsVerification.created_at))).scalars().all():
        out.setdefault(r.returns_id, []).append(r)
    return out


def _put(book: dict, row) -> Product:
    k = (row.kind, key_of(row.manager), key_of(row.product))
    if k not in book:
        book[k] = Product(kind=row.kind, manager=row.manager, product=row.product)
    return book[k]


def _apply(p: Product, row: ManagerDiligence) -> None:
    """One document over what stands: it replaces only the terms it states."""
    p.records.append(row)
    p.manager, p.product = row.manager, row.product
    p.category = row.category or p.category
    p.instrument_id = row.instrument_id or p.instrument_id
    for term, value in (row.terms or {}).items():
        p.terms[term] = {"value": value, "document": row.document, "as_of": row.as_of.isoformat(), "recorded_by": row.recorded_by}


async def standing(session: AsyncSession, *, firm_id: uuid.UUID) -> dict[tuple[str, str, str], Product]:
    book: dict[tuple[str, str, str], Product] = {}
    for row in await _diligence_rows(session, firm_id):
        _apply(_put(book, row), row)
    for row in await _returns_rows(session, firm_id):
        _put(book, row).returns.append(row)
    return book


# -- Checks against the caps on file ----------------------------------------------------------------------------------

def _check(key: str, label: str, state: str, detail: str, source: str | None, term: dict | None = None) -> dict:
    return {"key": key, "label": label, "state": state, "state_label": CHECK_LABELS[state], "detail": detail, "source": source,
            "document": term["document"] if term else None, "as_of": term["as_of"] if term else None}


def _not_stated(key: str, label: str, source: str) -> dict:
    return _check(key, label, NA, "No document on file states it", source)


def _pct_said(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".") + "%"


def _sif_checks(terms: dict) -> list[dict]:
    """A SIF strategy's own terms as its document states them. No limit for short exposure or an exit load is on file, so
    none is read against one: a stated figure is shown ("no cap on file"), an unstated one is not assessed."""
    out: list[dict] = []
    t = terms.get("short_exposure_pct")
    if t is None:
        out.append(_not_stated("short_exposure", "Short exposure limit", "in_sif_strategy_terms_rule"))
    else:
        out.append(_check("short_exposure", "Short exposure limit", NO_CAP,
                          f"States {_pct_said(float(t['value']))} of net assets. No limit on file is read against it", "in_sif_strategy_terms_rule", t))
    t = terms.get("sif_exit_load_terms")
    if t is None:
        out.append(_not_stated("exit_load", "Exit load", "in_sif_strategy_terms_rule"))
    else:
        out.append(_check("exit_load", "Exit load", NO_CAP, f"States: {t['value']}. No cap on file is read against it", "in_sif_strategy_terms_rule", t))
    s = terms.get("structure")
    if s is None:
        out.append(_not_stated("structure", "Structure", "in_sif_framework_rule"))
    else:
        out.append(_check("structure", "Structure", NO_CAP, STRUCTURES[s["value"]] + (
            ": units are redeemed only in the windows stated" if s["value"] != "open_ended" else ""), "in_sif_framework_rule", s))
    return out


def checks(kind: str, terms: dict, today: date) -> list[dict]:
    """The standing terms against the caps on file. A term no document states is not assessed, never a pass."""
    out: list[dict] = []
    get = terms.get
    money = lambda x: markets.money(float(x), "INR")  # noqa: E731
    floor_key = {"pms": "in_pms_min_ticket", "aif": "in_aif_min_ticket", "sif": "in_sif_min_ticket"}[kind]
    floor_label = "Minimum commitment" if kind == "aif" else "Minimum investment"
    t = get("minimum_amount")
    if t is None:
        out.append(_not_stated("minimum", floor_label, floor_key))
    else:
        floor = law_figures.value(floor_key, today)
        ok = float(t["value"]) >= floor
        aside = "" if ok else (" (an accredited investor's lower figure is not read)" if kind in ("pms", "sif")
                               else " (a manager's own employee's lower figure is not read)")
        if kind == "sif":
            aside += "; the floor is across all of a manager's strategies, per PAN"
        out.append(_check("minimum", floor_label, PASS if ok else FAIL, f"States {money(t['value'])}; the floor on file is {money(floor)}{aside}",
                          floor_key, t))
    if kind == "sif":
        return out + _sif_checks(terms)
    if kind == "aif":
        stated = [f"{TERMS[k][0].lower()} {_pct_said(float(terms[k]['value']))}"
                  for k in ("upfront_fee_pct", "management_fee_pct", "performance_fee_pct", "hurdle_pct", "operating_expense_pct") if k in terms]
        if stated:
            first = next(terms[k] for k in ("upfront_fee_pct", "management_fee_pct", "performance_fee_pct", "hurdle_pct",
                                            "operating_expense_pct") if k in terms)
            out.append(_check("fees", "Fee terms", NO_CAP, f"No fee cap for a fund is on file. Stated: {', '.join(stated)}", None, first))
        else:
            out.append(_check("fees", "Fee terms", NA, "No document on file states them", None))
        return out
    t = get("upfront_fee_pct")
    if t is None:
        out.append(_not_stated("upfront", "No upfront fee", "in_pms_no_upfront_fee"))
    else:
        v = float(t["value"])
        out.append(_check("upfront", "No upfront fee", PASS if v == 0 else FAIL,
                          "States no upfront fee" if v == 0 else f"States an upfront fee of {_pct_said(v)}", "in_pms_no_upfront_fee", t))
    t = get("operating_expense_pct")
    if t is None:
        out.append(_not_stated("opex", "Operating expenses within the cap", "in_pms_opex_cap"))
    else:
        state, detail = pms.opex_against_cap(float(t["value"]) / 100, today)
        out.append(_check("opex", "Operating expenses within the cap", state, detail, "in_pms_opex_cap", t))
    t = get("exit_load_pct")
    if t is None:
        out.append(_not_stated("exit_load", "Exit load within the caps", "in_pms_exit_load_y1"))
    elif not t["value"]:
        out.append(_check("exit_load", "Exit load within the caps", PASS, "States no exit load", "in_pms_exit_load_y1", t))
    else:
        state, detail = pms.exit_load_against_caps([float(v) / 100 for v in t["value"]], today)
        out.append(_check("exit_load", "Exit load within the caps", state, detail, "in_pms_exit_load_y1", t))
    t, mark = get("performance_fee_pct"), get("high_water_mark")
    label = "Performance fee on the high-water mark"
    if t is None:
        out.append(_not_stated("performance_fee", label, "in_pms_high_water_mark_rule"))
    elif float(t["value"]) == 0:
        out.append(_check("performance_fee", label, PASS, "States no performance fee", "in_pms_high_water_mark_rule", t))
    elif mark is None:
        out.append(_check("performance_fee", label, NA, f"{_pct_said(float(t['value']))}; no document states a high-water mark either way",
                          "in_pms_high_water_mark_rule", t))
    else:
        out.append(_check("performance_fee", label, PASS if mark["value"] else FAIL,
                          f"{_pct_said(float(t['value']))} " + ("on the client's high-water mark" if mark["value"]
                                                                else "charged without the client's own high-water mark"),
                          "in_pms_high_water_mark_rule", mark))
    t = get("direct_onboarding")
    if t is None:
        out.append(_not_stated("direct_onboarding", "Direct onboarding offered", "in_pms_direct_onboarding"))
    else:
        out.append(_check("direct_onboarding", "Direct onboarding offered", PASS if t["value"] else FAIL,
                          "Offered" if t["value"] else "The document says it is not offered", "in_pms_direct_onboarding", t))
    return out


# -- Views ------------------------------------------------------------------------------------------------------------

def term_said(term: str, value) -> str:
    _, _, how, _ = TERMS[term]
    if how == "money":
        return markets.money(float(value), "INR")
    if how in ("pct", "pct_fee"):
        return _pct_said(float(value))
    if how == "yes_no":
        return "Yes" if value else "No"
    if how == "loads":
        return ", ".join(f"year {i + 1} {_pct_said(float(v))}" for i, v in enumerate(value)) or "Document states none"
    if how == "structure":
        return STRUCTURES[value]
    if how == "frequency":
        return FREQUENCIES[value]
    if how == "gate" and value == NONE_STATED:
        return "Document states none"
    return str(value)


def term_label(term: str, kind: str) -> str:
    return "Minimum commitment" if term == "minimum_amount" and kind == "aif" else TERMS[term][0]


def groups_view(kind: str, terms: dict) -> list[dict]:
    """The standing terms in their groups. A memorandum group with nothing on file is listed, not assessed."""
    out = []
    for group, label in GROUPS.items():
        if group not in GROUPS_OF[kind]:
            continue
        rows = [{"term": k, "label": term_label(k, kind), "said": term_said(k, terms[k]["value"]), "value": terms[k]["value"],
                 "document": terms[k]["document"], "as_of": terms[k]["as_of"]}
                for k, spec in TERMS.items() if spec[3] == group and k in terms and kind in spec[1]]
        out.append({"group": group, "label": label, "state": "on_file" if rows else "not_on_file", "terms": rows})
    return out


def _return_state(row: ManagerReturns, checks_on: list[ReturnsVerification]) -> tuple[str, ReturnsVerification | None]:
    if row.kind != "pms" or row.basis != "twrr":
        return "not_regulator_format", None
    last = checks_on[-1] if checks_on else None
    return ("verified", last) if last is not None and last.state == "verified" else ("unverified", None)


def returns_view(row: ManagerReturns, checks_on: list[ReturnsVerification]) -> dict:
    state, letter = _return_state(row, checks_on)
    return {
        "id": str(row.id), "basis": row.basis, "basis_label": BASES.get(row.basis or ""), "fee_basis": row.fee_basis,
        "fee_basis_label": FEE_BASES.get(row.fee_basis or "", "Net or gross not stated"),
        "period_end": row.period_end.isoformat() if row.period_end else None, "benchmark": row.benchmark,
        "periods": [{**p, "label": PERIODS[p["period"]]} for p in row.periods or []],
        "state": state, "state_label": RETURN_STATES[state], "client_may_be_told": state == "verified",
        "verification": None if letter is None else {"checked_against": letter.checked_against, "checked_on": letter.checked_on.isoformat(),
                                                     "document": letter.document, "by": letter.recorded_by, "note": letter.note},
        "document": row.document, "document_date": row.document_date.isoformat(), "recorded_by": row.recorded_by,
    }


def dispersion_view(rows: list[ManagerReturns]) -> dict:
    """The latest document that states a spread, else "not provided", with the day it was asked for where recorded."""
    given = [r for r in rows if r.dispersion]
    asked = [r for r in rows if r.dispersion_asked_on]
    if not given:
        last = max((r.dispersion_asked_on for r in asked), default=None)
        return {"state": "not_provided", "label": "Not provided", "asked_on": last.isoformat() if last else None, "rows": [],
                "document": None, "period_end": None}
    row = max(given, key=lambda r: (r.period_end or r.document_date, r.document_date, r.seq))
    return {"state": "provided", "label": "As the manager states it", "asked_on": None,
            "period_end": row.period_end.isoformat() if row.period_end else None, "document": row.document,
            "document_date": row.document_date.isoformat(),
            "rows": [{**d, "label": PERIODS[d["period"]], "spread_pct": round(d["highest_pct"] - d["lowest_pct"], 4)}
                     for d in row.dispersion]}


def latest_returns(rows: list[ManagerReturns]) -> ManagerReturns | None:
    with_figures = [r for r in rows if r.periods]
    return max(with_figures, key=lambda r: (r.period_end or r.document_date, r.document_date, r.seq)) if with_figures else None


def product_view(p: Product, verified: dict, symbols: dict, today: date) -> dict:
    found = checks(p.kind, p.terms, today)
    latest = latest_returns(p.returns)
    people = [r.recorded_by for r in [*p.records, *p.returns]]
    return {
        "kind": p.kind, "kind_label": KINDS[p.kind], "manager": p.manager, "product": p.product, "category": p.category,
        "category_label": CATEGORIES.get(p.category or ""), "symbol": symbols.get(p.instrument_id),
        "demonstration": any(str(who).startswith("seed:") for who in people),
        "terms_on_file": bool(p.records), "groups": groups_view(p.kind, p.terms), "checks": found,
        "flags": [c["label"] for c in found if c["state"] == FAIL],
        "not_assessed": [c["label"] for c in found if c["state"] == NA],
        "returns": returns_view(latest, verified.get(latest.id, [])) if latest is not None else None,
        "dispersion": dispersion_view(p.returns),
        "returns_history": [returns_view(r, verified.get(r.id, [])) for r in reversed(p.returns) if r.periods and r is not latest],
        "documents": [{"document": r.document, "as_of": r.as_of.isoformat(), "recorded_by": r.recorded_by,
                       "terms": [term_label(k, p.kind) for k in TERMS if k in (r.terms or {})]} for r in reversed(p.records)],
    }


def _frame(firm: Firm, role) -> dict:
    return {"applies": applies(firm), "as_of": firm_time.today(firm).isoformat(), "can_record": role in RECORDERS,
            "can_verify": role in VERIFIERS, "note": NOTE, "not_modelled": NOT_MODELLED, "not_for_client": NOT_FOR_CLIENT}


def _matches(p: Product, kind: str | None, words: list[str], symbol: str | None) -> bool:
    if kind and p.kind != kind:
        return False
    named = f"{p.manager} {p.product} {symbol or ''}".casefold()
    return all(w in named for w in words)


async def view(session: AsyncSession, firm: Firm, *, role, product: str | None = None, kind: str | None = None,
               instrument_id: uuid.UUID | None = None, only: tuple[str, str, str] | None = None) -> dict:
    """Every product on file, those a person named, or the `only` one just recorded (kind, manager, product).
    Flagged fee terms first, then what is not verified. Reads only."""
    _may_read(role)
    frame = _frame(firm, role)
    if not frame["applies"]:
        return {**frame, "products": [], "message": NOT_INDIA}
    today = firm_time.today(firm)
    book = await standing(session, firm_id=firm.id)
    verified = await _verification_rows(session, firm.id)
    ids = {p.instrument_id for p in book.values() if p.instrument_id}
    symbols = {i.id: i.symbol for i in (await session.execute(select(Instrument).where(Instrument.id.in_(ids)))).scalars().all()} if ids else {}
    wanted = kind_of(kind) if kind not in (None, "") else None
    words = key_of(product).split()
    mine = None if only is None else (only[0], key_of(only[1]), key_of(only[2]))
    chosen = [p for p in book.values() if _matches(p, wanted, words, symbols.get(p.instrument_id))
              and (instrument_id is None or p.instrument_id == instrument_id) and (mine is None or p.key == mine)]
    products = [product_view(p, verified, symbols, today) for p in chosen]
    products.sort(key=lambda v: (-len(v["flags"]), v["returns"] is not None and v["returns"]["state"] == "verified", v["kind"],
                                 v["manager"].casefold(), v["product"].casefold()))
    kinds = {v["kind"] for v in products} or ({wanted} if wanted else set(KINDS))
    keys = (PMS_LAW if "pms" in kinds else []) + (AIF_LAW if "aif" in kinds else []) + (SIF_LAW if "sif" in kinds else [])
    return {
        **frame, "query": product or None, "products": products,
        "counts": {"products": len(products), "flagged": sum(1 for v in products if v["flags"]),
                   "without_returns": sum(1 for v in products if v["returns"] is None),
                   "unverified": sum(1 for v in products if v["returns"] is not None and v["returns"]["state"] != "verified"),
                   "dispersion_not_provided": sum(1 for v in products if v["dispersion"]["state"] == "not_provided")},
        "law": law_figures.cited(keys, today),
    }


async def overview(session: AsyncSession, firm: Firm, *, role) -> dict:
    return await view(session, firm, role=role)


async def aif_terms(session: AsyncSession, *, firm_id: uuid.UUID, fund_name: str) -> dict:
    """A fund's memorandum terms for the commitment that names it: matched on the fund's name exactly (ignoring case and
    spacing), never on a likeness. Two managers' funds of one name are ambiguous and neither is read."""
    book = await standing(session, firm_id=firm_id)
    found = [p for p in book.values() if p.kind == "aif" and p.key[2] == key_of(fund_name) and p.records]
    if len(found) != 1:
        return {"state": "ambiguous" if found else "not_on_file", "manager": None, "category": None,
                "groups": groups_view("aif", {})[1:]}
    p = found[0]
    return {"state": "on_file", "manager": p.manager, "category": p.category, "groups": groups_view("aif", p.terms)[1:]}


async def sif_terms(session: AsyncSession, *, firm_id: uuid.UUID, instrument_id: uuid.UUID | None = None, product: str | None = None) -> dict:
    """A SIF strategy's terms for the program-selection line that names it: by its shelf product, else by the strategy's name
    exactly (ignoring case and spacing), never a likeness. Two of one name are ambiguous and neither is read."""
    book = await standing(session, firm_id=firm_id)
    mine = [p for p in book.values() if p.kind == "sif" and p.records]
    found = [p for p in mine if instrument_id is not None and p.instrument_id == instrument_id]
    if not found and product:
        found = [p for p in mine if p.key[2] == key_of(product)]
    if len(found) != 1:
        return {"state": "ambiguous" if found else "not_on_file", "manager": None, "product": product, "groups": []}
    p = found[0]
    return {"state": "on_file", "manager": p.manager, "product": p.product, "groups": groups_view("sif", p.terms),
            "structure": (p.terms.get("structure") or {}).get("value")}


# -- Recording the terms ----------------------------------------------------------------------------------------------

def _identity(kind, manager, product) -> tuple[str, str, str]:
    return (kind_of(kind), _words(manager, 3, 160, "the manager's name, as the document states it"),
            _words(product, 3, 200, "the investment approach or the fund's scheme, as the document names it"))


async def prepare_terms(session: AsyncSession, firm: Firm, role, *, kind=None, manager=None, product=None, document=None, as_of=None,
                        category=None, symbol=None, **terms) -> dict:
    """Everything recording would refuse, refused without writing, and how the product would read afterwards."""
    _may(firm, role, RECORDERS, "The research team or the portfolio team records a manager's terms, from the document.")
    kind, who, what = _identity(kind, manager, product)
    today = firm_time.today(firm)
    shown = _words(document, 5, 300, "the document and where it is filed")
    day = _day(as_of, "the document's date", today)
    unknown = [k for k in terms if k not in TERMS]
    if unknown:
        raise DiligenceError(f"Not a term read here: {', '.join(unknown)}.")
    given = {k: v for k, v in terms.items() if v not in (None, "", [])}
    wrong = [TERMS[k][0].lower() for k in given if kind not in TERMS[k][1]]
    if wrong:
        raise DiligenceError(f"{KINDS[kind]} records no {', '.join(wrong)}.")
    stated = {k: _parse_term(k, given[k]) for k in TERMS if k in given}
    if not stated:
        raise DiligenceError("Give at least one term the document states. A term it does not state is left out, never filled in.")
    book = await standing(session, firm_id=firm.id)
    before = book.get((kind, key_of(who), key_of(what)))
    cat = None
    if kind == "aif":
        cat = category_of(category) if category not in (None, "") else (before.category if before else None)
        if cat is None:
            raise DiligenceError("Say the fund's category (aif_1, aif_2 or aif_3), as the memorandum states it.")
        if before is not None and before.category and cat != before.category:
            raise DiligenceError(f"{what} is on file as {CATEGORIES[before.category]}. Check the memorandum.")
    elif category not in (None, ""):
        raise DiligenceError("A category is an AIF's. A Portfolio Management Service has none, and a Specialised Investment Fund's "
                             "strategy category is the strategy_category term.")
    if "structure" in stated and kind == "aif" and stated["structure"] in NOT_AIF_STRUCTURES:
        raise DiligenceError("An interval structure is a Specialised Investment Fund's: an AIF is open ended or close ended.")
    inst = None
    if symbol not in (None, ""):
        try:
            inst = await product_distribution.instrument(session, firm.id, str(symbol))
        except product_distribution.DistributionError as exc:
            raise DiligenceError(str(exc))
        shelf_category = await product_gates.category_of(session, firm, inst.id)
        if shelf_category and shelf_category != (cat or kind):
            raise DiligenceError(f"{inst.symbol} is on the shelf as {product_gates.CATEGORIES[shelf_category]['label']}, "
                                 f"not {CATEGORIES.get(cat or '', KINDS[kind])}.")
    if before is not None and any(r.document == shown and r.as_of == day and r.terms == stated and r.category == cat for r in before.records):
        raise DiligenceError("Those terms from that document are already on file.")
    after = Product(kind=kind, manager=who, product=what, category=cat,
                    instrument_id=inst.id if inst else (before.instrument_id if before else None),
                    terms=dict(before.terms) if before else {})
    replaced = []
    for term, value in stated.items():
        old = after.terms.get(term)
        if old is not None and old["as_of"] > day.isoformat():
            replaced.append({"term": term, "label": term_label(term, kind), "standing": term_said(term, old["value"]),
                             "from": old["as_of"], "stays": True})
            continue
        if old is not None and old["value"] != value:
            replaced.append({"term": term, "label": term_label(term, kind), "standing": term_said(term, old["value"]),
                             "from": old["as_of"], "stays": False})
        after.terms[term] = {"value": value, "document": shown, "as_of": day.isoformat(), "recorded_by": ""}
    return {"kind": kind, "manager": who, "product": what, "category": cat, "instrument": inst, "terms": stated, "document": shown,
            "as_of": day, "replaced": replaced, "checks": checks(kind, after.terms, today)}


async def _next_seq(session: AsyncSession, model, firm_id: uuid.UUID) -> int:
    last = (await session.execute(select(model.seq).where(model.firm_id == firm_id).order_by(model.seq.desc()).limit(1))).scalars().first()
    return (last or 0) + 1


async def record_terms(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    ready = await prepare_terms(session, firm, role, **terms)
    row = ManagerDiligence(
        created_at=utcnow(), firm_id=firm.id, kind=ready["kind"], manager=ready["manager"], product=ready["product"],
        category=ready["category"], instrument_id=ready["instrument"].id if ready["instrument"] else None, terms=ready["terms"],
        document=ready["document"], as_of=ready["as_of"], seq=await _next_seq(session, ManagerDiligence, firm.id),
        recorded_by=by[:200], recorded_by_role=str(role))
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="manager_diligence_recorded", actor=by, content={
        "kind": row.kind, "manager": row.manager, "product": row.product, "category": row.category, "terms": row.terms,
        "document": row.document, "as_of": row.as_of.isoformat()})
    return ready


# -- Recording the returns --------------------------------------------------------------------------------------------

async def prepare_returns(session: AsyncSession, firm: Firm, role, *, kind=None, manager=None, product=None, document=None,
                          document_date=None, basis=None, fee_basis=None, period_end=None, returns=None, benchmark=None,
                          dispersion=None, dispersion_asked_on=None) -> dict:
    _may(firm, role, RECORDERS, "The research team or the portfolio team records a manager's returns, from the document.")
    kind, who, what = _identity(kind, manager, product)
    today = firm_time.today(firm)
    shown = _words(document, 5, 300, "the document and where it is filed")
    dated = _day(document_date, "the document's date", today)
    named = _words(benchmark, 3, 160, "the benchmark as the document names it", required=False)
    periods = parse_periods(returns, benchmark=named)
    spread = parse_dispersion(dispersion)
    asked = None if dispersion_asked_on in (None, "") else _day(dispersion_asked_on, "the day dispersion was asked for", today)
    if not periods and not spread and asked is None:
        raise DiligenceError("Give the returns the document states, the dispersion across client accounts, or the day dispersion was "
                             "asked for and not given.")
    if spread and asked is not None:
        raise DiligenceError("Either the manager gave the dispersion or it was asked for and not given: not both.")
    picked = None
    if periods:
        if basis in (None, ""):
            raise DiligenceError(f"Say the basis the document states: {', '.join(BASES)}. A return with no stated basis is 'other'.")
        picked = _pick(basis, BASES, "basis", {"time_weighted": "twrr", "time_weighted_rate_of_return": "twrr", "sebi_twrr": "twrr"})
        if picked == "twrr" and kind != "pms":
            raise DiligenceError("SEBI-format TWRR is a Portfolio Manager's format; no format for a fund's performance has been read here. "
                                 "Record a fund's figures as irr, aggregate, model or other, as the document states.")
    elif basis not in (None, ""):
        raise DiligenceError("A basis goes with the returns it describes.")
    fees = None if fee_basis in (None, "") else _pick(fee_basis, FEE_BASES, "fee basis", {"net_of_fees": "net", "gross_of_fees": "gross"})
    end = None
    if periods or spread:
        end = _day(period_end, "the date the figures run to", today)
        if end > dated:
            raise DiligenceError("A document cannot state figures to a date after its own.")
    book = await standing(session, firm_id=firm.id)
    before = book.get((kind, key_of(who), key_of(what)))
    if before is not None and any(r.document == shown and r.period_end == end and (r.periods or []) == periods
                                  and (r.dispersion or []) == spread and r.basis == picked and r.dispersion_asked_on == asked
                                  for r in before.returns):
        raise DiligenceError("Those figures from that document are already on file.")
    state = None if not periods else ("unverified" if picked == "twrr" else "not_regulator_format")
    return {"kind": kind, "manager": who, "product": what, "document": shown, "document_date": dated, "basis": picked,
            "fee_basis": fees, "period_end": end, "periods": periods, "benchmark": named, "dispersion": spread, "asked_on": asked,
            "state": state, "terms_on_file": bool(before and before.records)}


async def record_returns(session: AsyncSession, firm: Firm, role, *, by: str, user_id: uuid.UUID | None = None, **terms) -> dict:
    ready = await prepare_returns(session, firm, role, **terms)
    row = ManagerReturns(
        created_at=utcnow(), firm_id=firm.id, kind=ready["kind"], manager=ready["manager"], product=ready["product"],
        basis=ready["basis"], fee_basis=ready["fee_basis"], period_end=ready["period_end"], periods=ready["periods"],
        benchmark=ready["benchmark"], dispersion=ready["dispersion"], dispersion_asked_on=ready["asked_on"], document=ready["document"],
        document_date=ready["document_date"], seq=await _next_seq(session, ManagerReturns, firm.id), recorded_by=by[:200],
        recorded_by_role=str(role), recorded_by_id=user_id)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="manager_returns_recorded", actor=by, content={
        "returns_id": str(row.id), "kind": row.kind, "manager": row.manager, "product": row.product, "basis": row.basis,
        "period_end": row.period_end.isoformat() if row.period_end else None, "periods": row.periods, "dispersion": row.dispersion,
        "dispersion_asked_on": row.dispersion_asked_on.isoformat() if row.dispersion_asked_on else None, "document": row.document})
    return {**ready, "id": row.id}


# -- Verifying a record of returns ------------------------------------------------------------------------------------

async def prepare_verification(session: AsyncSession, firm: Firm, role, *, by: str, user_id: uuid.UUID | None = None, returns_id=None,
                               state=None, checked_against=None, checked_on=None, document=None, note=None) -> dict:
    _may(firm, role, VERIFIERS, "The research team, the portfolio team or compliance verifies a manager's returns.")
    try:
        rid = returns_id if isinstance(returns_id, uuid.UUID) else uuid.UUID(str(returns_id))
    except (TypeError, ValueError):
        raise DiligenceError("Give the returns record's id, from read_manager_diligence.")
    row = await session.get(ManagerReturns, rid)
    if row is None or row.firm_id != firm.id or not row.periods:
        raise DiligenceError("No record of returns with that id is on this firm's file.")
    if row.kind != "pms" or row.basis != "twrr":
        raise DiligenceError(f"Those figures are recorded as {BASES.get(row.basis or '', 'another basis').lower()} for "
                             f"{KINDS[row.kind].lower()}, not SEBI-format TWRR: they cannot be verified as performance. Record the "
                             "manager's SEBI-format figures from their own document.")
    kind = "verified" if state in (None, "") else _pick(state, VERIFICATION_STATES, "state")
    history = (await _verification_rows(session, firm.id)).get(row.id, [])
    standing_now = history[-1] if history else None
    is_verified = standing_now is not None and standing_now.state == "verified"
    if kind == "verified":
        if (user_id is not None and row.recorded_by_id == user_id) or row.recorded_by == by:
            raise DiligenceError("A second person verifies: not the one who recorded the figures.")
        if is_verified:
            raise DiligenceError(f"Already verified by {standing_now.recorded_by} against {standing_now.checked_against}.")
    elif not is_verified:
        raise DiligenceError("There is no verification on file for those figures to withdraw.")
    source = _words(checked_against, 5, 200, "the source the figures were checked against, as it is named")
    filed = _words(document, 5, 300, "where the check is filed")
    if kind == "verified" and key_of(row.document) in (key_of(source), key_of(filed)):
        raise DiligenceError("Check the figures against a source other than the document they came from.")
    day = _day(checked_on, "the day it was checked", firm_time.today(firm))
    if row.period_end and day < row.period_end:
        raise DiligenceError("Figures cannot be checked before the date they run to.")
    said = _words(note, 5, 600, "the note", required=kind == "withdrawn")
    return {"returns": row, "state": kind, "checked_against": source, "checked_on": day, "document": filed, "note": said,
            "seq": (standing_now.seq + 1) if standing_now else 1}


async def record_verification(session: AsyncSession, firm: Firm, role, *, by: str, user_id: uuid.UUID | None = None, **terms) -> dict:
    ready = await prepare_verification(session, firm, role, by=by, user_id=user_id, **terms)
    row = ReturnsVerification(
        created_at=utcnow(), firm_id=firm.id, returns_id=ready["returns"].id, seq=ready["seq"], state=ready["state"],
        checked_against=ready["checked_against"], checked_on=ready["checked_on"], document=ready["document"], note=ready["note"],
        recorded_by=by[:200], recorded_by_role=str(role))
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="manager_returns_verification", actor=by, content={
        "returns_id": str(row.returns_id), "manager": ready["returns"].manager, "product": ready["returns"].product, "state": row.state,
        "checked_against": row.checked_against, "checked_on": row.checked_on.isoformat(), "document": row.document, "note": row.note})
    return ready
