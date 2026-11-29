"""A rebalance to the scheme lines of a governed model (B-432, India L200-3 sections 5 and 7).

A governed model names the schemes it buys (`model_governance`). The class targets stay what they were, the client's IPS
where one is in force and the model otherwise, and each class's target is split between that class's lines in the
proportion of their weights. An ungoverned model has none of this: `rebalancing.optimise` takes no plan for it.

  - A purchase goes to the line, in the plan the mandate's licence buys; where the line cannot be bought, to the
    substitute the version records; where neither can, nothing is bought and the amount is the adviser's to place.
    Where the client's IPS names its own substitute for a line this mandate may not buy (B-442), that one stands in
    place of the version's.
  - A line cannot be bought where there is no such plan on file, the IPS restricts it, the mandate excludes it, the shelf
    bars it, the market's tax or trade window bars it today, it has no price, or the IPS's position or sleeve limit leaves
    no room for any of it. A private holding is not barred: it is subscribed to outside the OMS, and is said so.
  - What is held in another plan of a line's scheme, or in its substitute, counts toward that line.
  - A holding on no line is off the model. It is never added to, and it is sold only when its class is over its target
    (or the IPS will not have it). In a class that is over, what stands above each scheme's target is sold first, the
    off-model holdings whole, in the rebalancer's tax order; only what those cannot raise comes from the rest.
  - A line's own band is not read: a rebalance is still started by a class outside its band.

`read` is the one function here that reads the database; `Plan` is pure. Nothing here writes or trades.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from sqlalchemy import select

from app.aurea_core.rebalancing import Position
from app.models.enums import MarketType
from app.models.portfolio import Instrument

_NOTHING = 1.0   # less than one unit of money is nothing to buy or sell


# -- Reading the lines for one mandate ----------------------------------------------------------------------------------

def _same_scheme(a: Instrument, b: Instrument) -> bool:
    """Two plans or options of one scheme, as the scheme master names them. Never read from the instrument's name alone."""
    from app.aurea_core.model_governance import option_of

    scheme = lambda i: str((i.values_tags or {}).get("scheme") or "").strip().lower()  # noqa: E731
    if not scheme(a) or scheme(a) != scheme(b) or str(a.asset_class) != str(b.asset_class):
        return False
    one, two = option_of(a), option_of(b)
    return one is None or two is None or one == two


async def read(session, *, firm_id: uuid.UUID, resolved: list, exclusions: set[str], restricted: list[str], barred: dict,
               prices: dict, unit_dp, account=None, stand_ins: dict | None = None) -> list[dict]:
    """Each line of an approved version as this mandate may buy it today, JSON-able: the scheme in the licence's plan, its
    substitute, why either may not be bought, and which instruments count as it. `resolved` is
    `model_governance.resolve_lines`; `unit_dp(instrument)` gives the decimals it trades in; `stand_ins` is what the IPS
    names in place of an instrument (`values_overlay.substitute_ids`)."""
    from app.aurea_core import ips

    instruments = {i.id: i for i in (await session.execute(select(Instrument).where(Instrument.firm_id == firm_id))).scalars().all()}

    def choice(chosen: uuid.UUID | None, symbol: str | None, name: str | None, note: str | None) -> dict:
        inst = instruments.get(chosen) if chosen else None
        if inst is None:
            return {"instrument_id": None, "symbol": symbol or "?", "name": name or symbol or "",
                    "bar": ["no_plan", note or "no plan of it that this mandate's licence buys is on file"]}
        tags = inst.values_tags or {}
        bar = (["ips", "restricted by the IPS"] if restricted and ips.restricted_by(inst, restricted)
               else ["excluded", "excluded for this mandate"] if tags.get("sin") or ips.restricted_by(inst, exclusions)
               else ["shelf", barred[inst.id]] if inst.id in barred else None)
        price = prices.get(inst.id)
        return {"instrument_id": str(inst.id), "symbol": inst.symbol, "name": inst.name, "bar": bar,
                "price": float(price.close) if price else 0.0, "tradeable": inst.market_type == MarketType.PUBLIC,
                "unit_dp": unit_dp(inst), "account_id": str(account.id) if account else "",
                "custodian": (account.custodian or "—") if account else ""}

    out: dict[tuple, dict] = {}
    named: list[tuple[dict, list, list]] = []      # each line, with the instruments it and its substitute name
    for r in resolved:
        line = r.line
        if line.instrument_id is None:     # a cash line buys nothing
            continue
        buys = choice(r.instrument_id, line.symbol, line.name, r.note)
        key = (line.asset_class, buys["instrument_id"] or buys["symbol"])
        substitute = (choice(r.substitute_id, line.substitute_symbol, None, None) if line.substitute_id else None)
        own = [i for i in (r.instrument_id, line.instrument_id) if i in instruments]
        stand = [i for i in (r.substitute_id, line.substitute_id) if i in instruments]
        # The client's own substitute, where this mandate may not buy the line and may buy what is named.
        named_by_ips = next((stand_ins[i] for i in (r.instrument_id, line.instrument_id) if i in (stand_ins or {})), None)
        if buys["bar"] and named_by_ips in instruments and str(instruments[named_by_ips].asset_class) == line.asset_class:
            theirs = choice(named_by_ips, None, None, None)
            if not theirs["bar"]:
                substitute, stand = theirs, [named_by_ips, *stand]
        if key in out:       # two lines that this mandate buys as one scheme
            row = out[key]
            row["weight"] = round(row["weight"] + line.target_weight, 6)
            row["substitute"] = row["substitute"] or substitute
        else:
            row = out[key] = {"asset_class": line.asset_class, "weight": line.target_weight, "role": line.role, "line": buys,
                              "substitute": substitute, "family": [], "stand_ins": []}
        named.append((row, own, stand))

    # Which holdings count as which line: what a line names first, then substitutes, then other plans of either.
    claimed: set[uuid.UUID] = set()

    def claim(row: dict, instrument_id: uuid.UUID) -> None:
        if instrument_id not in claimed and str(instruments[instrument_id].asset_class) == row["asset_class"]:
            claimed.add(instrument_id)
            row["family"].append(str(instrument_id))

    for row, own, _ in named:
        for i in own:
            claim(row, i)

    def stands(row: dict, instrument_id: uuid.UUID) -> None:
        if instrument_id not in claimed and str(instruments[instrument_id].asset_class) == row["asset_class"] \
                and str(instrument_id) not in row["stand_ins"]:
            row["stand_ins"].append(str(instrument_id))

    for row, _, stand in named:
        for i in stand:
            stands(row, i)
    substitutes = {uuid.UUID(i) for row in out.values() for i in row["stand_ins"]}
    for row, own, _ in named:
        for i, inst in instruments.items():
            if i not in substitutes and any(_same_scheme(inst, instruments[o]) for o in own):
                claim(row, i)
    for row, _, stand in named:
        for i, inst in instruments.items():
            if any(_same_scheme(inst, instruments[o]) for o in stand):
                stands(row, i)
    return list(out.values())


def instrument_ids(lines: list[dict] | None) -> list[str]:
    """Every instrument a run may buy for these lines, for the readings an IPS sleeve limit needs."""
    return [c["instrument_id"] for row in lines or [] for c in (row["line"], row["substitute"]) if c and c["instrument_id"]]


# -- The plan the optimiser works to (pure) -----------------------------------------------------------------------------

@dataclass
class Choice:
    """One instrument a line may be bought in. No position where there is no plan to buy; `bar` is (code, words)."""
    symbol: str
    name: str
    position: Position | None
    bar: tuple[str, str] | None = None


@dataclass
class SchemeLine:
    asset_class: str
    weight: float
    line: Choice
    substitute: Choice | None = None
    family: set[str] = field(default_factory=set)      # instruments that are this scheme
    stand_ins: set[str] = field(default_factory=set)   # instruments that are its substitute
    role: str | None = None
    reduced: bool = False       # a model-change campaign only (B-437): the version cut this scheme's share of its class


def _choice_of(c: dict | None, asset_class: str) -> Choice | None:
    if c is None:
        return None
    position = None
    if c.get("instrument_id"):
        position = Position(holding_id="", instrument_id=c["instrument_id"], symbol=c["symbol"], name=c["name"],
                            asset_class=asset_class, market_value=0.0, price=float(c.get("price") or 0.0), cost_basis=0.0,
                            account_id=c.get("account_id") or "", custodian=c.get("custodian") or "",
                            tradeable=bool(c.get("tradeable", True)), unit_dp=c.get("unit_dp"))
    return Choice(c["symbol"], c["name"], position, tuple(c["bar"]) if c.get("bar") else None)


class Plan:
    """The scheme targets of one run. `bind` takes the class targets that govern and the book's value."""

    def __init__(self, lines: list[SchemeLine]):
        self.lines = lines
        self.total = 0.0
        self.targets: list[float] = [0.0] * len(lines)     # each line's share of the book
        self.class_targets: dict[str, float] = {}
        self.outcome: dict[int, dict] = {}                 # what came of each purchase wanted

    @classmethod
    def from_sensed(cls, rows: list[dict] | None) -> "Plan | None":
        if rows is None:
            return None
        return cls([SchemeLine(r["asset_class"], float(r["weight"]), _choice_of(r["line"], r["asset_class"]),
                               _choice_of(r.get("substitute"), r["asset_class"]), set(r.get("family") or []),
                               set(r.get("stand_ins") or []), r.get("role"), bool(r.get("reduced"))) for r in rows])

    def bind(self, class_targets: dict[str, float], total: float) -> None:
        self.total, self.class_targets = total, dict(class_targets)
        weights: dict[str, float] = {}
        for l in self.lines:
            weights[l.asset_class] = weights.get(l.asset_class, 0.0) + l.weight
        self.targets = [class_targets.get(l.asset_class, 0.0) * l.weight / weights[l.asset_class] for l in self.lines]

    def _of_class(self, asset_class: str) -> list[int]:
        return [i for i, l in enumerate(self.lines) if l.asset_class == asset_class]

    def names(self, asset_class: str) -> bool:
        return bool(self._of_class(asset_class))

    def unfillable(self, asset_class: str) -> bool:
        """Every instrument the class's lines could be bought in is a private holding: an order would not clear it."""
        found = [c.position for i in self._of_class(asset_class) for c in (self.lines[i].line, self.lines[i].substitute)
                 if c is not None and c.position is not None]
        return bool(found) and not any(p.tradeable for p in found)

    # -- What counts as what ----------------------------------------------------------------------------------------

    def _counted(self, positions: list[Position], sold: dict[str, float]) -> tuple[list[list], list]:
        """(per line, the [position, value, kind] counted toward it; the [position, value] on no line), net of sales."""
        per: list[list] = [[] for _ in self.lines]
        off: list = []
        waiting: list = []
        for p in positions:
            value = p.market_value - sold.get(p.holding_id, 0.0)
            if value <= 1e-9:
                continue
            at = next((i for i, l in enumerate(self.lines)
                       if l.asset_class == p.asset_class and p.instrument_id in l.family), None)
            if at is not None:
                buys = self.lines[at].line.position
                per[at].append([p, value, "line" if buys is not None and buys.instrument_id == p.instrument_id else "other_plan"])
                continue
            named = [i for i, l in enumerate(self.lines) if l.asset_class == p.asset_class and p.instrument_id in l.stand_ins]
            if named:
                waiting.append((p, value, named))
            else:
                off.append([p, value])
        for p, value, named in waiting:
            # A substitute two lines share fills the line that cannot be bought first, then the heavier.
            order = sorted(named, key=lambda i: (self.lines[i].line.bar is None, -self.lines[i].weight, i))
            for n, i in enumerate(order):
                gap = max(0.0, self.targets[i] * self.total - sum(v for _, v, _ in per[i]))
                take = value if n == len(order) - 1 else min(value, gap)
                if take > 1e-9:
                    per[i].append([p, take, "substitute"])
                    value -= take
        return per, off

    def kind_of(self, position: Position) -> tuple[str, str | None]:
        """(line, other_plan, substitute or off_model; the line's symbol)."""
        for l in self.lines:
            if l.asset_class == position.asset_class and position.instrument_id in l.family:
                buys = l.line.position
                return ("line" if buys is not None and buys.instrument_id == position.instrument_id else "other_plan"), l.line.symbol
        for l in self.lines:
            if l.asset_class == position.asset_class and position.instrument_id in l.stand_ins:
                return "substitute", l.line.symbol
        return "off_model", None

    # -- Selling ----------------------------------------------------------------------------------------------------

    def sell_first(self, asset_class: str, positions: list[Position], sold: dict[str, float]) -> list[tuple[Position, float]]:
        """In a class over its target, the holdings that stand above their scheme's target and how much of each does: an
        excluded or off-model holding whole, and of a line only what is over, another plan or the substitute before the
        line itself. In the rebalancer's order: excluded first, then losses and the smallest gains."""
        per, off = self._counted(positions, sold)
        allowed: dict[str, list] = {}

        def allow(p: Position, amount: float) -> None:
            if amount > 1e-6:
                allowed.setdefault(p.holding_id, [p, 0.0])[1] += amount

        gain = lambda p: p.market_value - p.cost_basis  # noqa: E731
        for p, value in off:
            if p.asset_class == asset_class and not p.protected:
                allow(p, value)
        for i in self._of_class(asset_class):
            excess = sum(v for _, v, _ in per[i]) - self.targets[i] * self.total
            for p, value, kind in sorted(per[i], key=lambda r: (not r[0].excluded, r[2] == "line", gain(r[0]))):
                if p.protected:
                    continue
                take = value if p.excluded else min(value, max(0.0, excess))
                allow(p, take)
                excess -= take
        return [(p, amount) for p, amount in sorted(allowed.values(), key=lambda r: (not r[0].excluded, gain(r[0])))]

    # -- What a new version replaces (B-437) -------------------------------------------------------------------------

    def _goals(self, asset_class: str, value: float) -> dict[int, float]:
        """What each line of a class would hold if the class stood at `value`."""
        whole = sum(self.lines[i].weight for i in self._of_class(asset_class))
        return {i: value * self.lines[i].weight / whole for i in self._of_class(asset_class)} if whole else {}

    def replacements(self, asset_class: str, positions: list[Position], sold: dict[str, float], leaving: set[str],
                     value: float, room_for) -> tuple[list[tuple[Position, float, str]], list[str]]:
        """What a model-change campaign sells in one class that is to stand at `value`: the holdings of schemes the version
        no longer names, then what stands above its share in a scheme the version cut. No more is sold than the class is
        over `value` plus what its lines are short of and may be bought (`room_for(index)`, the most today), so nothing is
        sold for a replacement that cannot be bought. Returns the sales, each with its reason, and what stayed and why."""
        per, off = self._counted(positions, sold)
        goals = self._goals(asset_class, value)
        gain = lambda p: p.market_value - p.cost_basis  # noqa: E731
        found: list[tuple[Position, float, str]] = [
            (p, amount, "Sell a scheme the new model version replaces")
            for p, amount in sorted(off, key=lambda r: gain(r[0])) if p.asset_class == asset_class and p.instrument_id in leaving]
        for i, goal in goals.items():
            if not self.lines[i].reduced:
                continue
            excess = sum(v for _, v, _ in per[i]) - goal
            for p, amount, kind in sorted(per[i], key=lambda r: (r[2] == "line", gain(r[0]))):
                take = min(amount, max(0.0, excess))
                if take > 1e-6:
                    found.append((p, take, "Trim to the new model version's share"))
                    excess -= take
        now = sum(p.market_value - sold.get(p.holding_id, 0.0) for p in positions if p.asset_class == asset_class)
        room = max(0.0, now - value) + sum(min(max(0.0, goal - sum(v for _, v, _ in per[i])), room_for(i))
                                           for i, goal in goals.items())
        sales, kept = [], []
        for p, amount, reason in found:
            if p.protected or not p.tradeable:
                kept.append(f"{p.symbol} is replaced by the new version, and it "
                            f"{'was kept back by the adviser' if p.protected else 'is not traded here'}, so it was left.")
                continue
            if p.transfers and not p.excluded:
                # A systematic transfer draws from it (B-458): the rebalancer holds the sale back and says so, and it
                # takes none of the room the other replacements are sold into.
                sales.append((p, amount, reason))
                continue
            take = min(amount, room)
            if take >= _NOTHING:
                sales.append((p, take, reason))
                room -= take
            if amount - max(take, 0.0) >= _NOTHING:
                kept.append(f"Part or all of {p.symbol} that the new version replaces is kept: nothing that takes its place "
                            "can be bought for it.")
        return sales, kept

    # -- Buying -----------------------------------------------------------------------------------------------------

    def wants(self, asset_class: str, wanted: float, positions: list[Position], sold: dict[str, float],
              value: float | None = None) -> list[tuple[int, float]]:
        """A class's shortfall split between its lines in proportion to what each is short of its own target, or of its
        share of `value` where the class is to stand at that instead (B-437)."""
        per, _ = self._counted(positions, sold)
        goals = (self._goals(asset_class, value) if value is not None
                 else {i: self.targets[i] * self.total for i in self._of_class(asset_class)})
        gaps = {i: max(0.0, goal - sum(v for _, v, _ in per[i])) for i, goal in goals.items()}
        short = sum(gaps.values())
        if short <= 1e-9:
            return []
        return sorted(((i, wanted * gap / short) for i, gap in gaps.items() if gap > 1e-9), key=lambda r: (-r[1], r[0]))

    def choose(self, index: int, blocked) -> tuple[str | None, Choice | None, list[tuple[str, Choice, tuple]]]:
        """The line, else its substitute, else neither: (which, the choice, what was passed over and why).
        `blocked(position)` gives (code, words, trade window or None) for what the run itself bars."""
        line = self.lines[index]
        passed: list = []
        for kind, choice in (("line", line.line), ("substitute", line.substitute)):
            if choice is None:
                continue
            why = ((*choice.bar, None) if choice.bar else ("no_plan", "no plan of it is on file", None) if choice.position is None
                   else blocked(choice.position))
            if why is None:
                return kind, choice, passed
            passed.append((kind, choice, why))
        return None, None, passed

    def note(self, index: int, **what) -> None:
        self.outcome.setdefault(index, {}).update(what)

    def unbought(self, symbol: str, asset_class: str, why: str) -> None:
        """A purchase for this line was left out of the order set after it was sized (B-480): the line reads not bought."""
        for i, line in enumerate(self.lines):
            if line.line.symbol == symbol and line.asset_class == asset_class:
                self.note(i, bought=None, why="minimum", why_text=why)

    # -- Drift per scheme -------------------------------------------------------------------------------------------

    def rows(self, positions: list[Position], orders: list) -> list[dict]:
        """Each scheme's weight now, its target and after the orders; then what is held on no line."""
        if self.total <= 0:
            return []
        per, off = self._counted(positions, {})
        share = lambda value: round(value / self.total, 4)  # noqa: E731
        whole: dict[str, float] = {}
        for p in positions:
            whole[p.instrument_id] = whole.get(p.instrument_id, 0.0) + p.market_value
        out = []
        for i, l in enumerate(self.lines):
            parts: dict[str, float] = {}
            includes: dict[str, float] = {}
            for p, value, kind in per[i]:
                parts[p.instrument_id] = parts.get(p.instrument_id, 0.0) + value / whole[p.instrument_id]
                if kind != "line":
                    includes[p.symbol] = includes.get(p.symbol, 0.0) + value
            buys = l.line.position
            if buys is not None:
                parts.setdefault(buys.instrument_id, 1.0)
            held = sum(v for _, v, _ in per[i])
            got = self.outcome.get(i) or {}
            out.append({"asset_class": l.asset_class, "symbol": l.line.symbol, "name": l.line.name, "role": l.role,
                        "off_model": False, "target": round(self.targets[i], 4), "held": share(held),
                        "drift": round(held / self.total - self.targets[i], 4),
                        "includes": [{"symbol": s, "weight": share(v)} for s, v in includes.items()],
                        "substitute": l.substitute.symbol if l.substitute else None, "bought": got.get("bought"),
                        "why": got.get("why"), "why_text": got.get("why_text"), "parts": {k: round(v, 6) for k, v in parts.items()}})
        for asset_class, target in self.class_targets.items():
            if asset_class != "cash" and target > 1e-9 and not self._of_class(asset_class):
                out.append({"asset_class": asset_class, "symbol": None, "name": None, "role": None, "off_model": False,
                            "target": round(target, 4), "held": 0.0, "drift": round(-target, 4), "includes": [], "substitute": None,
                            "bought": None, "why": "no_scheme", "why_text": "the approved model names no scheme for this class",
                            "parts": {}})
        grouped: dict[tuple, list] = {}
        for p, value in off:
            row = grouped.setdefault((p.asset_class, p.instrument_id), [p, 0.0])
            row[1] += value
        for (asset_class, instrument_id), (p, value) in sorted(grouped.items(), key=lambda kv: (kv[0][0], -kv[1][1])):
            if asset_class == "cash":
                continue
            out.append({"asset_class": asset_class, "symbol": p.symbol, "name": p.name, "role": None, "off_model": True,
                        "target": 0.0, "held": share(value), "drift": share(value), "includes": [], "substitute": None,
                        "bought": None, "why": None, "why_text": None, "parts": {instrument_id: 1.0}})
        return after(out, [vars(o) for o in orders], self.total)


def after(rows: list[dict], orders: list[dict], total: float) -> list[dict]:
    """The rows with each scheme's weight after these orders, over the same total: a purchase counts to the line it was
    for, a sale to the lines the holding counted toward. A set a person modified is read the same way."""
    if not rows or not total:
        return rows
    out = []
    for r in rows:
        moved = 0.0
        for o in orders:
            value = float(o.get("est_value") or 0)
            if o.get("side") == "buy":
                if r["symbol"] and o.get("scheme") == r["symbol"] and o.get("asset_class") == r["asset_class"]:
                    moved += value
            elif o.get("asset_class") == r["asset_class"]:
                moved -= value * float(r["parts"].get(str(o.get("instrument_id")), 0.0))
        out.append({**r, "after": round(max(0.0, r["held"] + moved / total), 4)})
    return out


def drift_of(payload: dict) -> list[dict]:
    """A proposal's drift per scheme, read against the orders it carries now. Empty for an ungoverned model."""
    return after(payload.get("scheme_drift") or [], payload.get("order_set") or [],
                 float((payload.get("summary") or {}).get("total_value") or 0))


def card_rows(payload: dict) -> list[tuple[str, str]]:
    """What the approval card says of the lines this set does not buy as the model names them."""
    bought = {o.get("scheme") for o in payload.get("order_set") or [] if o.get("model_role") == "substitute"}
    out = []
    for r in payload.get("scheme_drift") or []:
        if not r.get("why"):
            continue
        name = r["symbol"] or r["asset_class"].replace("_", " ")
        if r.get("bought") == "substitute" and r["symbol"] in bought:
            out.append(("Substitute", f"{r['substitute']} in place of {name}: {r['why_text']}"))
        elif not r.get("bought"):
            out.append(("Not bought", f"{name}: {r['why_text']}"))
    return out
