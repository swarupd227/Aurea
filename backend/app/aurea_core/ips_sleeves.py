"""IPS terms for construction: a band of a class's own, sleeve limits and a credit-quality floor (B-429, India L200-3).

Terms of the client's IPS like the others (`ips.py`): recorded by an adviser from the document, added with a new version,
carried to the next unless it states its own, and never worked out. No figure here is a default.

    bands          {class: {"min", "max"}}: that class's own range, which stands over the single drift band
    sleeve_limits  {sleeve: {"min", "max", "of": "portfolio" | "equity"}}, and under "credit_floor"
                   {"rating", "min_share"}: at least that share of the debt held, rated that or better

A sleeve and a credit rating are read as `asset_mix.py` reads them, from what a person recorded and what the scheme
documents state (`scheme_facts.py`). Nothing is read from a name. What is not on file is unknown, so a term answers in
three ways: breached only where the book is outside it whatever the unknown turns out to be, within only where it is
inside whatever it turns out to be, and otherwise not assessed. A hybrid with no recorded split may be anything, so it
is unknown for every sleeve and for the debt. Cash and sovereign paper inside a fund meet any floor; "unrated" meets none.

The reading is pure over positions of {"symbol", "weight", "reading": {"parts": [(class, sub, share)], "credit"}}.
Only `reader` reads the database, and nothing here writes it or trades.
"""
from __future__ import annotations

import re
import uuid

CLASSES = {"equity": "Equity", "fixed_income": "Fixed income", "cash": "Cash", "alternatives": "Alternatives",
           "property": "Property", "commodity": "Commodity", "multi_asset": "Multi asset"}
SLEEVES = {"gold": "Gold", "large": "Large cap", "mid": "Mid cap", "small": "Small cap",
           "mid_and_small": "Mid and small cap", "international": "International equity"}
FLOORS = {"sovereign": "Sovereign", "aaa": "AAA", "aa": "AA", "a": "A"}
_LADDER = ("sovereign", "aaa", "aa", "a")
# The equity sizes (asset_mix's subclasses) that are in a sleeve, and those that may be partly in it.
_IN = {"large": {"large"}, "mid": {"mid"}, "small": {"small"}, "mid_and_small": {"mid", "small", "mid_and_small"},
       "international": {"international"}}
_MAY = {"large": {"large_and_mid", "flexi_or_multi"}, "mid": {"large_and_mid", "mid_and_small", "flexi_or_multi"},
        "small": {"mid_and_small", "flexi_or_multi"}, "mid_and_small": {"large_and_mid", "flexi_or_multi"}, "international": set()}
TOLERANCE = 1e-6
NOT_MODELLED = ["The rebalancer does not sell to bring a sleeve or the credit floor back inside",
                "Funds are not looked through to what they hold",
                "A credit floor is read over the whole of the debt, not issue by issue"]


class SleeveError(ValueError):
    """Terms that cannot be recorded, with the reason."""


# -- What a person gave -------------------------------------------------------------------------------------------------

def _items(given) -> list[str] | None:
    """None where nothing was given, [] where the document sets none, else one line per term."""
    if given is None:
        return None
    if isinstance(given, str):
        given = re.split(r"[;,\n]", given)
    items = [" ".join(str(x).lower().replace("%", " ").replace(":", " ").split()) for x in given]
    items = [x for x in items if x]
    if not items:
        return None
    if items == ["none"]:
        return []
    return items


def _percent(text: str, what: str) -> float:
    value = float(text)
    if not 0 <= value <= 100:
        raise SleeveError(f"{what} must be between 0% and 100%.")
    return round(value / 100, 6)


_NUMBER = r"(\d+(?:\.\d+)?)"
_RANGE = re.compile(rf"^{_NUMBER}\s*(?:-|to)\s*{_NUMBER}$")
_ENDS = re.compile(rf"^(?:(?:min|at least)\s+{_NUMBER})?\s*(?:(?:and\s+)?(?:max|at most)\s+{_NUMBER})?$")
_LINE = re.compile(r"^([a-z_ \-]+?)\s+(?=\d|min\b|max\b|at\b)(.+)$")


def _name(text: str) -> str:
    return re.sub(r"[\s\-]+", "_", text.strip())


def _band_line(line: str) -> tuple[str, dict]:
    found = _LINE.match(line)
    ends = _RANGE.match(found.group(2)) if found else None
    if ends is None and found:
        both = _ENDS.match(found.group(2))
        ends = both if both and both.group(1) and both.group(2) else None
    if ends is None:
        raise SleeveError(f"A class band is a class with its lowest and highest percentage, like 'commodity 5-10', not '{line}'.")
    cls = _name(re.sub(r"\s+band$", "", found.group(1)))
    if cls == "cash":
        raise SleeveError("Cash takes no band: it answers to the cash floor (min_cash).")
    if cls in SLEEVES:
        raise SleeveError(f"{SLEEVES[cls]} is not an asset class here: record it as a sleeve limit, like '{cls} 5-10'.")
    if cls not in CLASSES:
        raise SleeveError(f"Unknown asset class: {cls}. A band is for one of {', '.join(c for c in CLASSES if c != 'cash')}.")
    low, high = _percent(ends.group(1), cls), _percent(ends.group(2), cls)
    if low > high:
        raise SleeveError(f"The {CLASSES[cls].lower()} band runs from its lowest to its highest percentage.")
    return cls, {"min": low, "max": high}


def _sleeve_line(line: str) -> tuple[str, dict]:
    basis = None
    said = re.search(r"\s+of\s+(?:the\s+)?(equity|portfolio|mandate)$", line)
    if said:
        basis = "equity" if said.group(1) == "equity" else "portfolio"
        line = line[:said.start()]
    found = _LINE.match(line)
    if not found:
        raise SleeveError(f"A sleeve limit is a sleeve and its percentage, like 'gold 5-10' or 'mid_and_small max 30 of equity', not '{line}'.")
    sleeve = re.sub(r"_(?:cap|sleeve|equity)$", "", _name(found.group(1)))
    sleeve = {"mid_small": "mid_and_small", "mid_and_small_cap": "mid_and_small"}.get(sleeve, sleeve)
    if sleeve not in SLEEVES:
        raise SleeveError(f"Unknown sleeve: {found.group(1)}. A sleeve is one of {', '.join(SLEEVES)}.")
    rest = found.group(2).strip()
    ranged, ends = _RANGE.match(rest), _ENDS.match(rest)
    if ranged:
        low, high = ranged.group(1), ranged.group(2)
    elif ends and (ends.group(1) or ends.group(2)):
        low, high = ends.group(1), ends.group(2)
    else:
        raise SleeveError(f"Say whether {SLEEVES[sleeve].lower()} has a maximum ('max 30'), a minimum ('min 5') or a range ('5-10').")
    if sleeve == "gold":
        if basis == "equity":
            raise SleeveError("Gold is not part of equity: its limit is a share of the mandate.")
        basis = "portfolio"
    elif basis is None:
        raise SleeveError(f"Say what the {SLEEVES[sleeve].lower()} limit is a share of, 'of equity' or 'of portfolio', as the document states it.")
    low = _percent(low, sleeve) if low is not None else None
    high = _percent(high, sleeve) if high is not None else None
    if low is not None and high is not None and low > high:
        raise SleeveError(f"The {SLEEVES[sleeve].lower()} minimum is above its maximum.")
    if not low and high is None:
        raise SleeveError(f"A minimum of 0% limits nothing: leave the {SLEEVES[sleeve].lower()} limit out.")
    return sleeve, {"min": low, "max": high, "of": basis}


_FLOOR = re.compile(rf"^(sovereign|aaa|aa|a)(?:\s+(?:or better|or above|and above))?\s+(?:(?:min|at least)\s+)?{_NUMBER}(?:\s+of\s+(?:the\s+)?debt)?$")


def _floor(given) -> dict | None:
    """None where nothing was given, {} where the document sets none."""
    said = " ".join(str(given or "").lower().replace("%", " ").replace(":", " ").split())
    if not said:
        return None
    if said == "none":
        return {}
    found = _FLOOR.match(said)
    if not found:
        raise SleeveError("A credit floor is a rating and the least share of the debt rated that or better, like 'AAA 80', as the document "
                          f"states both. Ratings: {', '.join(FLOORS.values())}.")
    share = _percent(found.group(2), "The share of the debt")
    if share == 0:
        raise SleeveError("A floor on 0% of the debt limits nothing.")
    return {"rating": found.group(1), "min_share": share}


def _keyed(lines: list[str] | None, read, what: str) -> dict | None:
    if lines is None:
        return None
    out: dict = {}
    for line in lines:
        key, value = read(line)
        if key in out:
            raise SleeveError(f"Give each {what} once.")
        out[key] = value
    return out


def prepare_terms(*, bands, sleeve_limits, credit_floor, was, targets: dict, drift_band: float, ceiling: float | None,
                  capacity: str | None) -> dict:
    """The two columns of the next version, or the reason they cannot be recorded. What is not given is carried from the
    version in force (`was`); "none" removes it. Writes nothing."""
    new_bands = _keyed(_items(bands), _band_line, "class band")
    new_sleeves = _keyed(_items(sleeve_limits), _sleeve_line, "sleeve limit")
    new_floor = _floor(credit_floor)
    before = dict((was.sleeve_limits if was is not None else None) or {})
    floor_before = before.pop("credit_floor", None)
    ranges = new_bands if new_bands is not None else dict((was.bands if was is not None else None) or {})
    sleeves = new_sleeves if new_sleeves is not None else before
    floor = new_floor if new_floor is not None else floor_before

    carried = f"Version {was.version}'s " if was is not None and new_bands is None else "The "
    for cls, band in ranges.items():
        target = targets.get(cls, 0.0)
        if not band["min"] - TOLERANCE <= target <= band["max"] + TOLERANCE:
            raise SleeveError(f"{carried}{CLASSES[cls].lower()} band of {_span(band['min'], band['max'])} does not hold its target of "
                              f"{_pct(target)}. Give the bands the document states, or 'none' if it sets none.")
    equity = ranges.get("equity")
    if equity and ceiling is not None and equity["max"] > ceiling + TOLERANCE:
        raise SleeveError(f"An equity maximum of {_pct(equity['max'])} is above the {ceiling:.0%} ceiling for {capacity} capacity.")
    most_equity = equity["max"] if equity else targets.get("equity", 0.0) + drift_band
    for sleeve, limit in sleeves.items():
        if sleeve != "gold" and limit["of"] == "portfolio" and (limit["min"] or 0.0) > most_equity + TOLERANCE:
            raise SleeveError(f"A {SLEEVES[sleeve].lower()} minimum of {_pct(limit['min'])} of the mandate is above the {_pct(most_equity)} "
                              f"equity these terms allow.")
    stored = {**sleeves, **({"credit_floor": floor} if floor else {})}
    return {"bands": ranges or None, "sleeve_limits": stored or None}


# -- Saying the terms ----------------------------------------------------------------------------------------------------

def _pct(value: float) -> str:
    return f"{round(value * 100, 2):g}%"


def _span(low: float, high: float) -> str:
    return f"{round(low * 100, 2):g}-{_pct(high)}"


def _limit_words(low: float | None, high: float | None) -> str:
    if low is not None and high is not None:
        return _span(low, high)
    return f"at most {_pct(high)}" if high is not None else f"at least {_pct(low)}"


def split(stored: dict | None) -> tuple[dict, dict | None]:
    """The sleeve limits and the credit floor kept in one column."""
    sleeves = dict(stored or {})
    floor = sleeves.pop("credit_floor", None)
    return sleeves, floor


def said_bands(bands: dict | None) -> str | None:
    return ", ".join(f"{CLASSES[c]} {_span(b['min'], b['max'])}" for c, b in (bands or {}).items()) or None


def said_sleeves(sleeves: dict | None) -> str | None:
    return ", ".join(f"{SLEEVES[s]} {_limit_words(v['min'], v['max'])} of {'equity' if v['of'] == 'equity' else 'the mandate'}"
                     for s, v in (sleeves or {}).items()) or None


def said_floor(floor: dict | None) -> str | None:
    return f"At least {_pct(floor['min_share'])} of debt rated {FLOORS[floor['rating']]} or better" if floor else None


def said_terms(terms: dict | None) -> str:
    """Every term of this module a version holds, as one line, empty where it holds none."""
    terms = terms or {}
    parts = [("class bands", said_bands(terms.get("bands"))), ("sleeve limits", said_sleeves(terms.get("sleeve_limits"))),
             ("credit floor", said_floor(terms.get("credit_floor")))]
    return "; ".join(f"{name} {text}" for name, text in parts if text)


def card_rows(ready: dict) -> list[tuple[str, str | None]]:
    """What the Confirm card says of these terms, from what `ips.prepare_record` readied: a term the version in force
    held and this one does not reads as removed."""
    was = ready.get("was")
    sleeves, floor = split(ready["sleeve_limits"])
    old_sleeves, old_floor = split(was.sleeve_limits if was is not None else None)

    def row(label: str, now: str | None, before) -> tuple[str, str | None]:
        return label, now or ("Removed: this version sets none" if before else None)

    return [row("Class bands", said_bands(ready["bands"]), was.bands if was is not None else None),
            row("Sleeve limits", said_sleeves(sleeves), old_sleeves), row("Credit floor", said_floor(floor), old_floor)]


def carried(policy) -> dict:
    """These terms of a version, only those it holds, as a proposal carries them."""
    if policy is None:
        return {}
    sleeves, floor = split(policy.sleeve_limits)
    return {k: v for k, v in (("bands", dict(policy.bands or {})), ("sleeve_limits", sleeves), ("credit_floor", floor)) if v}


def limited(terms: dict | None) -> bool:
    """Whether these terms hold anything that needs each instrument's reading."""
    return bool(terms and (terms.get("sleeve_limits") or terms.get("credit_floor")))


# -- Reading a book (pure) ----------------------------------------------------------------------------------------------

def _parts(position: dict) -> tuple[list, dict]:
    reading = position.get("reading") or {}
    return reading.get("parts") or [("unclassified", "no_class", 1.0)], reading.get("credit") or {}


def _may_hold_equity(cls: str, sub: str | None) -> bool:
    return cls == "unclassified" and sub != "commodity"


def _sleeve(sleeve: str, limit: dict, positions: list[dict]) -> dict:
    known = maybe = equity = unread = 0.0
    unrecorded: list[str] = []
    for p in positions:
        for cls, sub, share in _parts(p)[0]:
            amount = p["weight"] * share
            if sleeve == "gold":
                known += amount if cls == "gold" else 0.0
                if cls == "unclassified":
                    maybe += amount
                    unrecorded.append(p["symbol"])
                continue
            if cls == "equity":
                equity += amount
                if sub in _IN[sleeve]:
                    known += amount
                elif sub is None or sub in _MAY[sleeve]:
                    maybe += amount
                    unrecorded.append(p["symbol"])
            elif _may_hold_equity(cls, sub):
                unread += amount
                unrecorded.append(p["symbol"])
    if limit["of"] == "equity":
        # Lowest where none of the unread is in the sleeve but all of it is equity; highest where all of it is both.
        base = equity + unread
        low, high = (known / base, (known + maybe + unread) / base) if base > TOLERANCE else (None, None)
    else:
        low, high = known, known + maybe + unread
    return {"term": f"sleeve:{sleeve}", "kind": "sleeve", "sleeve": sleeve, "label": SLEEVES[sleeve], "of": limit["of"],
            "min": limit.get("min"), "max": limit.get("max"), "low": low, "high": high, "unrecorded": unrecorded}


def _credit(floor: dict, positions: list[dict]) -> dict:
    meets = {"cash", *_LADDER[:_LADDER.index(floor["rating"]) + 1]}
    debt = met = unstated = unread = 0.0
    unrecorded: list[str] = []
    for p in positions:
        parts, credit = _parts(p)
        for cls, sub, share in parts:
            amount = p["weight"] * share
            if cls == "debt":
                debt += amount
                met += amount * sum(v for k, v in credit.items() if k in meets)
                rest = max(0.0, 1.0 - sum(credit.values()))
                if rest > 0.005:
                    unstated += amount * rest
                    unrecorded.append(p["symbol"])
            elif _may_hold_equity(cls, sub):
                unread += amount
                unrecorded.append(p["symbol"])
    base = debt + unread
    low, high = (met / base, min(1.0, (met + unstated + unread) / base)) if base > TOLERANCE else (None, None)
    return {"term": "credit_floor", "kind": "credit", "label": f"Debt rated {FLOORS[floor['rating']]} or better", "of": "debt",
            "rating": floor["rating"], "min": floor["min_share"], "max": None, "low": low, "high": high, "unrecorded": unrecorded}


def assess(terms: dict, positions: list[dict]) -> list[dict]:
    """Each sleeve limit and the credit floor against the book: the range its share lies in on what is on file, whether
    it is within, breached or not assessed, how far outside it certainly is, and what is not recorded."""
    rows = [_sleeve(s, limit, positions) for s, limit in (terms.get("sleeve_limits") or {}).items()]
    if terms.get("credit_floor"):
        rows.append(_credit(terms["credit_floor"], positions))
    for row in rows:
        low, high, floor, ceiling = row["low"], row["high"], row["min"], row["max"]
        over = low - ceiling if low is not None and ceiling is not None else 0.0
        under = floor - high if high is not None and floor is not None else 0.0
        row["excess"] = round(max(over, under), 6) if max(over, under) > TOLERANCE else 0.0
        row["side"] = ("over" if over >= under else "under") if row["excess"] else None
        surely = low is None or ((ceiling is None or high <= ceiling + TOLERANCE) and (floor is None or low >= floor - TOLERANCE))
        row["status"] = "breach" if row["excess"] else "within" if surely else "not_assessed"
        row["low"], row["high"] = (None if v is None else round(v, 4) for v in (low, high))
        row["unrecorded"] = sorted(set(row["unrecorded"]))
    return rows


def findings(terms: dict, positions: list[dict]) -> list[dict]:
    """The terms the book is certainly outside, in the shape `ips.findings_of` gives. `weight` is the share on the side
    it is outside: the least it can be where it is over, the most it can be where it is under."""
    out = []
    for row in assess(terms, positions):
        if row["status"] != "breach":
            continue
        over = row["side"] == "over"
        found = {"term": row["term"], "kind": row["kind"], "label": row["label"], "of": row["of"], "side": row["side"],
                 "weight": row["low"] if over else row["high"], "limit": row["max"] if over else row["min"],
                 "certain": row["low"] == row["high"], "excess": row["excess"]}
        found.update({"sleeve": row["sleeve"]} if row["kind"] == "sleeve" else {"rating": row["rating"]})
        out.append(found)
    return out


def unread(terms: dict, symbol: str, reading: dict | None) -> str | None:
    """What buying this instrument would add that no limit can read, or None where it is fully on file."""
    named = [r["label"] for r in assess(terms, [{"symbol": symbol, "weight": 1.0, "reading": reading}]) if r["unrecorded"]]
    return f"{symbol} is not fully on file for: {', '.join(named)}. What it adds there is not assessed." if named else None


def words(found: dict) -> str:
    """A finding in the monitor's words."""
    least = "" if found["certain"] else ("at least " if found["side"] == "over" else "at most ")
    bound = "limit" if found["side"] == "over" else "floor"
    basis = " of equity" if found["of"] == "equity" else " of debt" if found["of"] == "debt" else ""
    return f"{found['label'].lower() if found['kind'] == 'sleeve' else found['label']} {least}{found['weight']:.1%}{basis} against a {bound} of {found['limit']:.1%}"


def refusal(found: dict, version: int) -> str:
    """Why a set of orders is refused for this term."""
    over = found["side"] == "over"
    least = "" if found["certain"] else ("at least " if over else "at most ")
    base = "the debt held" if found["of"] == "debt" else "its equity" if found["of"] == "equity" else "this mandate"
    limit = f"{found['limit']:.1%}"
    bound = f"over the {limit} maximum" if over else f"under the {limit} minimum"
    return f"{found['label']} would be {least}{found['weight']:.1%} of {base}, {bound} in IPS version {version}."


# -- Reading instruments ------------------------------------------------------------------------------------------------

async def reader(session, firm_id: uuid.UUID):
    """A function giving an instrument's reading: its parts and the credit of its debt, as the asset mix reads them."""
    from app.aurea_core import asset_mix, scheme_facts

    facts = await scheme_facts.standing(session, firm_id=firm_id)
    recorded, _ = await asset_mix.standing(session, firm_id=firm_id)

    def read(inst) -> dict | None:
        if inst is None:
            return None
        parts, _, credit, _ = asset_mix.classify(instrument=inst, facts=facts.get(inst.id), general=recorded.get(inst.id))
        return {"parts": [list(p) for p in parts], "credit": credit}

    return read


async def readings_for(session, firm_id: uuid.UUID, terms: dict | None, instrument_ids) -> dict[str, dict]:
    """{instrument id: reading} for a rebalance run, empty where the terms need none."""
    if not limited(terms):
        return {}
    from sqlalchemy import select

    from app.models.portfolio import Instrument

    ids = {uuid.UUID(str(i)) for i in instrument_ids}
    read = await reader(session, firm_id)
    found = (await session.execute(select(Instrument).where(Instrument.firm_id == firm_id, Instrument.id.in_(list(ids))))).scalars().all()
    return {str(i.id): read(i) for i in found}


# -- The rebalancer's purchases -----------------------------------------------------------------------------------------

class BuyLimits:
    """The most the rebalancer may buy of an instrument without taking a sleeve or the credit floor further outside than
    it stands after the orders already in the set. An instrument with nothing recorded takes nothing outside, so it is
    named as not assessed and not stopped."""

    def __init__(self, terms: dict, readings: dict[str, dict], held: list[dict], total: float):
        self.terms, self.readings, self.total = terms, readings, total
        self.held: dict[str, float] = {}
        self.symbols: dict[str, str] = {}
        for p in held:
            self.held[p["instrument_id"]] = self.held.get(p["instrument_id"], 0.0) + p["market_value"]
            self.symbols[p["instrument_id"]] = p["symbol"]

    @classmethod
    def for_run(cls, terms: dict | None, readings: dict, held: list[dict], cash: float) -> "BuyLimits | None":
        total = sum(p["market_value"] for p in held) + cash
        return cls(terms, readings, held, total) if limited(terms) and total > 0 else None

    def _rows(self, orders, extra: tuple[str, str, float] | None = None) -> list[dict]:
        values, symbols = dict(self.held), dict(self.symbols)
        moves = [(o.instrument_id, o.symbol, o.est_value if o.side == "buy" else -o.est_value) for o in orders]
        for instrument_id, symbol, signed in moves + ([extra] if extra else []):
            values[instrument_id] = values.get(instrument_id, 0.0) + signed
            symbols[instrument_id] = symbol
        return assess(self.terms, [{"symbol": symbols[i], "weight": v / self.total, "reading": self.readings.get(i)}
                                   for i, v in values.items() if v > 1e-6])

    def room(self, position, value: float, orders) -> tuple[float, str | None]:
        """(the most of `value` that may be bought, the term that stops the rest or None)."""
        was = {r["term"]: r["excess"] for r in self._rows(orders)}

        def stops(amount: float) -> list[str]:
            return [r["label"] for r in self._rows(orders, (position.instrument_id, position.symbol, amount))
                    if r["excess"] > was.get(r["term"], 0.0) + 1e-9]

        said = stops(value)
        if not said:
            return value, None
        low, high = 0.0, value
        for _ in range(60):
            middle = (low + high) / 2
            low, high = (low, middle) if stops(middle) else (middle, high)
        # Less than one unit of money is no room: it is only what the tolerance lets through.
        return (low if low >= 1.0 else 0.0), said[0]

    def prefer(self, first, others: list, value: float, orders):
        """`first` where the whole purchase fits it, else the instrument of those offered with the most room."""
        best, most = first, self.room(first, value, orders)[0]
        for other in others:
            if most >= value - 1e-6:
                break
            room = self.room(other, value, orders)[0]
            if room > most + 1e-6:
                best, most = other, room
        return best

    def unrecorded(self, position) -> str | None:
        """What a purchase leaves unread, said for the card."""
        return unread(self.terms, position.symbol, self.readings.get(position.instrument_id))

    def after(self, orders) -> list[str]:
        """The terms the whole set would leave further outside than they stand now, which only its sales can do."""
        was = {r["term"]: r["excess"] for r in self._rows([])}
        return [f"After these orders {r['label']} would be outside the IPS, further than it stands now. "
                "The IPS monitor will raise it." for r in self._rows(orders) if r["excess"] > was.get(r["term"], 0.0) + 1e-4]
