"""Values overlays: screens recorded from a named document, an IPS held to what is recorded compliant, substitutes, and
the sector tilt a restriction causes (B-442, India L200-3 section 7).

No index, screening feed or ESG score is read (licences). A screen result is what research or the portfolio team
recorded from a document, for one instrument and one provider, added and never edited: each provider's latest document
stands. Nothing is looked through, scored or worked out from a name or a sector.

An instrument's standing on a screen is one of four: compliant (every provider that states a result says so),
non_compliant (every one says not), disputed (they disagree) or not_screened (none states one; a provider's "not
covered" withdraws its own). Not screened is not non-compliant, and it is not compliant.

Two things act on it, and they are different:
  - A client's IPS may buy only what is recorded compliant with a screen, by any provider or by the one the document
    names (`investment_policy.required_screens`, an adviser's record, a new IPS version). Whatever is not recorded
    compliant is not bought (`bars`, read by `shelf.barred`: the rebalancer, a direct order and a SIP). Only what is
    recorded non-compliant is treated as restricted (`screened_out`, read by `ips`), so the monitor raises it and the
    rebalancer proposes selling it. What is not screened or disputed is kept and named. Sales are never stopped.
  - A recorded non-compliance with an exclusion screen (tobacco and the rest) writes that flag on the instrument, so a
    mandate that already excludes the flag reads it. Only flags written here are taken off again. A disputed one bars a
    purchase for a mandate that excludes it and flags nothing.

A substitute is what the IPS names to be bought where the mandate may not buy another instrument. A tilt is a sleeve
limit of the IPS (`ips_sleeves`). The sector tilt is the unrestricted model's sector mix against the mix the
restrictions leave, from sector splits recorded from documents; what has none reads unclassified.

Read API for other modules (firm_id is keyword-only):
    standing(session, firm_id=...)                    {instrument_id: {screen: [ScreenResult]}}: each provider's latest
    stand(results, provider=None)                     pure: compliant | non_compliant | disputed | not_screened
    sector_splits(session, firm_id=...)               {instrument_id: SectorSplit}: the latest document of each
    restricted_mix(session, mandate_id, firm_id=...)  the unrestricted model and what the restrictions leave of it, as
                                                      instrument weights (B-443); None where not this firm's mandate
    sector_mix(lines, splits)                         pure: the sector shares of a mix's equity
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, ips_sleeves
from app.models.enums import UserRole
from app.models.graph import Account, Household, LegalEntity, Mandate, Person
from app.models.portfolio import Holding, Instrument, InvestmentPolicy, ModelPortfolio, TargetAllocation
from app.models.tenant import Firm
from app.models.values_overlay import InstrumentScreen, InstrumentSectorSplit
from app.provenance import ledger

# A screen a client's terms may require. The last five are things a mandate excludes, and a recorded non-compliance
# with one is also written as the instrument's flag.
SCREENS = {"shariah": "Shariah", "esg": "ESG", "tobacco": "Tobacco", "alcohol": "Alcohol", "gambling": "Gambling",
           "weapons": "Weapons", "fossil_fuels": "Fossil fuels"}
EXCLUSION_SCREENS = ("tobacco", "alcohol", "gambling", "weapons", "fossil_fuels")
RESULTS = {"compliant": "Compliant", "non_compliant": "Non-compliant", "not_covered": "Not covered"}
STANDINGS = {"compliant": "Compliant", "non_compliant": "Non-compliant", "disputed": "Providers disagree", "not_screened": "Not screened"}
# Who records a screen or a sector split: the people who keep the shelf.
RECORDERS = (UserRole.RESEARCH_CIO, UserRole.PORTFOLIO_TEAM)
# Who reads a client's overlay. The research team reads it by product only.
CLIENT_READERS = (UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE, UserRole.OPERATIONS,
                  UserRole.BRANCH_LEADER, UserRole.ADMIN)
MOST_AT_ONCE = 200
NOT_MODELLED = ["No Shariah index, screening feed or ESG score is read: a result is only what a person recorded from a document",
                "Funds are not looked through to what they hold: a result is for the instrument it was recorded against",
                "A result is not aged: its document's date is shown",
                "Sector names are as each document gives them and are not mapped to one classification",
                "The sector tilt is of equity only, and holdings held elsewhere are not read",
                "A forward tracking error: the tracking difference shown is measured on past prices only"]


class OverlayError(ValueError):
    """This cannot be recorded or read, with the reason."""


@dataclass(frozen=True)
class ScreenResult:
    """One provider's standing result on one screen for one instrument."""
    screen: str
    provider: str
    result: str
    as_of: date
    document: str
    recorded_by: str


@dataclass(frozen=True)
class SectorSplit:
    sectors: dict          # {sector as the document names it: fraction}
    as_of: date
    document: str
    recorded_by: str

    @property
    def unclassified(self) -> float:
        return round(max(0.0, 1.0 - sum(self.sectors.values())), 6)


@dataclass(frozen=True)
class Bar:
    code: str          # non_compliant | disputed | not_screened
    reason: str        # reads after "SYMBOL is "


def _key(text: str | None) -> str:
    return " ".join(str(text or "").split()).lower()


def _day(value: date) -> str:
    return f"{value.day} {value:%B %Y}"


# -- Reading ----------------------------------------------------------------------------------------------------------

def _latest(rows) -> dict[str, list[ScreenResult]]:
    """From rows oldest first: each screen's latest result of each provider."""
    found: dict[str, dict[str, ScreenResult]] = {}
    for r in rows:
        found.setdefault(r.screen, {})[_key(r.provider)] = ScreenResult(r.screen, r.provider, r.result, r.as_of, r.document, r.recorded_by)
    return {screen: sorted(by.values(), key=lambda x: _key(x.provider)) for screen, by in found.items()}


async def history(session: AsyncSession, *, firm_id: uuid.UUID, instrument_id: uuid.UUID | None = None) -> list[InstrumentScreen]:
    """Every screen record, the one that stands last."""
    stmt = select(InstrumentScreen).where(InstrumentScreen.firm_id == firm_id)
    if instrument_id is not None:
        stmt = stmt.where(InstrumentScreen.instrument_id == instrument_id)
    return list((await session.execute(stmt.order_by(InstrumentScreen.as_of, InstrumentScreen.created_at, InstrumentScreen.id))).scalars().all())


async def standing(session: AsyncSession, *, firm_id: uuid.UUID) -> dict[uuid.UUID, dict[str, list[ScreenResult]]]:
    grouped: dict[uuid.UUID, list] = {}
    for row in await history(session, firm_id=firm_id):
        grouped.setdefault(row.instrument_id, []).append(row)
    return {i: _latest(rows) for i, rows in grouped.items()}


def stand(results: list[ScreenResult] | None, provider: str | None = None) -> str:
    """The standing the results give, over every provider or the one named. Pure."""
    stated = {r.result for r in results or [] if r.result != "not_covered" and (provider is None or _key(r.provider) == _key(provider))}
    if not stated:
        return "not_screened"
    return "disputed" if len(stated) > 1 else stated.pop()


async def sector_splits(session: AsyncSession, *, firm_id: uuid.UUID) -> dict[uuid.UUID, SectorSplit]:
    rows = (await session.execute(select(InstrumentSectorSplit).where(InstrumentSectorSplit.firm_id == firm_id).order_by(
        InstrumentSectorSplit.as_of, InstrumentSectorSplit.created_at, InstrumentSectorSplit.id))).scalars().all()
    return {r.instrument_id: SectorSplit({k: float(v) for k, v in (r.sectors or {}).items()}, r.as_of, r.document, r.recorded_by) for r in rows}


async def _instruments(session: AsyncSession, firm_id: uuid.UUID) -> list[Instrument]:
    return list((await session.execute(select(Instrument).where(Instrument.firm_id == firm_id).order_by(Instrument.symbol))).scalars().all())


async def find(session: AsyncSession, *, firm_id: uuid.UUID, ref: str | None, among: list[Instrument] | None = None) -> Instrument:
    """An instrument by its symbol, ISIN, AMFI code or name, when exactly one matches."""
    said = " ".join(str(ref or "").split())
    if not said:
        raise OverlayError("Name the instrument: its symbol, ISIN, AMFI code or name.")
    all_ = among if among is not None else await _instruments(session, firm_id)
    tag = lambda i, k: str((i.values_tags or {}).get(k) or "").upper()  # noqa: E731
    hits = ([i for i in all_ if i.symbol.upper() == said.upper()]
            or [i for i in all_ if said.upper() in (tag(i, "isin"), tag(i, "amfi_code"))])
    if not hits:
        words = [w for w in said.lower().replace("-", " ").split() if w not in ("the", "a", "an")]
        hits = [i for i in all_ if words and all(w in i.name.lower() for w in words)]
    if len(hits) > 1:
        raise OverlayError(f"'{said}' names more than one: {', '.join(f'{i.symbol} ({i.name})' for i in hits[:6])}.")
    if not hits:
        raise OverlayError(f"No instrument here is called {said}.")
    return hits[0]


# -- A version's overlay terms ----------------------------------------------------------------------------------------

def required_of(policy: InvestmentPolicy | None) -> list[dict]:
    return [{**r, "label": SCREENS.get(r["screen"], r["screen"])} for r in (policy.required_screens or [])] if policy else []


def substitutions_of(policy: InvestmentPolicy | None) -> list[dict]:
    return [dict(s) for s in (policy.substitutions or [])] if policy else []


def substitute_ids(policy: InvestmentPolicy | None) -> dict[uuid.UUID, uuid.UUID]:
    """{the instrument stood in for: what the IPS names in its place}."""
    return {uuid.UUID(s["for_id"]): uuid.UUID(s["buy_id"]) for s in substitutions_of(policy)}


def substitute_words(policy: InvestmentPolicy | None, symbol: str) -> str:
    """What is said beside a refusal to buy `symbol`, empty where the IPS names nothing in its place."""
    named = next((s for s in substitutions_of(policy) if s["for_symbol"] == symbol), None)
    return f"; IPS version {policy.version} names {named['buy_symbol']} in its place" if named else ""


def _said(required: dict) -> str:
    return SCREENS.get(required["screen"], required["screen"]) + (f" by {required['provider']}" if required.get("provider") else "")


def verdict(results: dict[str, list[ScreenResult]], required: list[dict]) -> tuple[str, dict | None]:
    """Where an instrument stands against everything a version requires: compliant, or the worst standing and the
    requirement that gives it. Pure."""
    found = [(stand(results.get(r["screen"]), r.get("provider")), r) for r in required]
    for worst in ("non_compliant", "disputed", "not_screened"):
        for state, r in found:
            if state == worst:
                return worst, r
    return "compliant", None


def reason(state: str, required: dict, results: dict[str, list[ScreenResult]], tail: str) -> str:
    """Why an instrument in this state is not bought, reading after "SYMBOL is "."""
    name = _said(required)
    own = [r for r in results.get(required["screen"], []) if r.result != "not_covered"
           and (not required.get("provider") or _key(r.provider) == _key(required["provider"]))]
    if state == "non_compliant":
        who = ", ".join(f"{r.provider} ({r.document}, {_day(r.as_of)})" for r in own)
        return f"recorded non-compliant under the {name} screen by {who}, {tail}"
    if state == "disputed":
        said = " and ".join(f"{r.provider} records {RESULTS[r.result].lower()}" for r in own)
        return f"not settled under the {name} screen, as {said}, {tail}"
    return (f"not screened under the {name} screen, as no result is on file, {tail}. Not screened is not non-compliant")


async def screen_bars(session: AsyncSession, firm: Firm, mandate: Mandate) -> dict[uuid.UUID, Bar]:
    """What this mandate may not buy because of a screen, and how it stands. Empty where its terms name none."""
    from app.aurea_core import ips

    policy = await ips.in_force(session, mandate.id)
    required = required_of(policy)
    excluded = {x for x in [*ips.exclusions_of(mandate), *((policy.restricted if policy else None) or [])] if x in EXCLUSION_SCREENS}
    if not required and not excluded:
        return {}
    everything = await standing(session, firm_id=firm.id)
    if not required and not everything:
        return {}
    out: dict[uuid.UUID, Bar] = {}
    for inst in await _instruments(session, firm.id):
        results = everything.get(inst.id) or {}
        state, need = verdict(results, required)
        if need is not None:
            words = reason(state, need, results, f"and IPS version {policy.version} buys only what is recorded compliant")
            out[inst.id] = Bar(state, words + substitute_words(policy, inst.symbol))
            continue
        for name in sorted(excluded):      # two providers disagree on something this mandate excludes
            if stand(results.get(name)) == "disputed":
                words = reason("disputed", {"screen": name}, results, "and this mandate excludes it")
                out[inst.id] = Bar("disputed", words + substitute_words(policy, inst.symbol))
                break
    return out


async def bars(session: AsyncSession, firm: Firm, mandate: Mandate) -> dict[uuid.UUID, str]:
    """For `shelf.barred`. Purchases only."""
    return {i: b.reason for i, b in (await screen_bars(session, firm, mandate)).items()}


async def screened_out(session: AsyncSession, firm_id: uuid.UUID, policy: InvestmentPolicy | None) -> dict[str, str]:
    """{symbol: the screen} for what is recorded non-compliant with a screen the version requires: treated as restricted.
    What is not screened, or disputed, is not here."""
    required = required_of(policy)
    if not required:
        return {}
    everything = await standing(session, firm_id=firm_id)
    out = {}
    for inst in await _instruments(session, firm_id):
        state, need = verdict(everything.get(inst.id) or {}, required)
        if state == "non_compliant":
            out[inst.symbol] = _said(need)
    return out


async def unsettled(session: AsyncSession, firm_id: uuid.UUID, policy: InvestmentPolicy | None, symbols) -> list[dict]:
    """Per required screen, the held symbols whose compliance cannot be read: not screened or disputed. In the shape of an
    IPS term that is not assessed."""
    required = required_of(policy)
    if not required:
        return []
    everything = await standing(session, firm_id=firm_id)
    by_symbol = {i.symbol: i.id for i in await _instruments(session, firm_id)}
    out = []
    for r in required:
        unread = sorted(s for s in set(symbols)
                        if stand((everything.get(by_symbol.get(s)) or {}).get(r["screen"]), r.get("provider")) in ("not_screened", "disputed"))
        if unread:
            out.append({"term": f"screen:{r['screen']}", "kind": "screen", "label": f"{_said(r)} screen", "status": "not_assessed",
                        "unrecorded": unread})
    return out


async def held_notes(session: AsyncSession, firm_id: uuid.UUID, policy: InvestmentPolicy | None, symbols) -> list[str]:
    """What a rebalance says of what is held under a required screen and is kept because it cannot be read."""
    return [f"{', '.join(x['unrecorded'])} held and not recorded as settled under the {x['label']}: kept, and not added to. "
            "Not screened is not non-compliant." for x in await unsettled(session, firm_id, policy, symbols)]


# -- Recording a screen or a sector split -----------------------------------------------------------------------------

_SECTOR = re.compile(r"^(.+?)\s*[:=]?\s+(\d+(?:\.\d+)?)\s*%?$")


def parse_sectors(value) -> dict | None:
    """Shares by sector in percent as the document gives them, stored as fractions. What it leaves out stays
    unclassified."""
    if isinstance(value, dict):
        value = [f"{k} {v}" for k, v in value.items()]
    if isinstance(value, (list, tuple)):
        value = "; ".join(str(v) for v in value)
    said = str(value or "").strip()
    if not said:
        return None
    shares: dict[str, float] = {}
    names: set[str] = set()
    for part in (p.strip() for p in said.split(";")):
        if not part:
            continue
        found = _SECTOR.match(part)
        name = " ".join(found.group(1).rstrip(":= ").split()) if found else ""
        if not name or len(name) > 60:
            raise OverlayError('Give each sector with its share, for example "Financial services 32%; Information technology 14%".')
        if _key(name) in names:
            raise OverlayError(f"Give each sector once: {name} is there twice.")
        if _key(name) in ("unclassified", "not filled"):
            raise OverlayError(f"Leave '{name}' out: what the document does not classify is shown as unclassified.")
        share = float(found.group(2))
        if not 0 < share <= 100:
            raise OverlayError("A sector's share is above 0% and not above 100%.")
        names.add(_key(name))
        shares[name] = round(share / 100, 6)
    if not shares:
        return None
    if sum(shares.values()) > 1.005:
        raise OverlayError(f"The sector shares add up to {sum(shares.values()):.1%}: check the document.")
    return shares


def _text(value, limit: int, what: str) -> str | None:
    said = " ".join(str(value or "").split())
    if len(said) > limit:
        raise OverlayError(f"Keep the {what} to {limit} characters.")
    return said or None


def _choice(value, choices, what: str) -> str | None:
    said = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if not said:
        return None
    if said not in choices:
        raise OverlayError(f"The {what} is one of {', '.join(choices)}.")
    return said


async def _policies(session: AsyncSession, firm_id: uuid.UUID) -> list[tuple[Mandate, InvestmentPolicy | None]]:
    """Each active mandate with its IPS in force."""
    mandates = (await session.execute(select(Mandate).where(Mandate.firm_id == firm_id, Mandate.is_active.is_(True))
                                      .order_by(Mandate.name))).scalars().all()
    rows = (await session.execute(select(InvestmentPolicy).where(InvestmentPolicy.firm_id == firm_id)
                                  .order_by(InvestmentPolicy.version))).scalars().all()
    latest = {p.mandate_id: p for p in rows}
    return [(m, latest.get(m.id)) for m in mandates]


async def _holders(session: AsyncSession, firm_id: uuid.UUID) -> dict[uuid.UUID, set]:
    """{instrument id: the mandates holding it}."""
    rows = (await session.execute(select(Holding.instrument_id, Account.mandate_id).join(Account, Account.id == Holding.account_id)
                                  .where(Holding.firm_id == firm_id, Holding.quantity > 0))).all()
    out: dict[uuid.UUID, set] = {}
    for instrument_id, mandate_id in rows:
        out.setdefault(instrument_id, set()).add(mandate_id)
    return out


async def prepare_screen(session: AsyncSession, firm: Firm, role, *, symbol=None, symbols=None, document=None, as_of=None, screen=None,
                         result=None, provider=None, sectors=None) -> dict:
    """Everything recording would refuse, refused without writing, and what each instrument's standing becomes."""
    if role not in RECORDERS:
        raise OverlayError("The research team or the portfolio team records a screen or a sector split, from its document.")
    refs = [r for r in [symbol, *(symbols or [])] if str(r or "").strip()]
    if not refs:
        raise OverlayError("Name the instrument: its symbol, ISIN, AMFI code or name.")
    if len(refs) > MOST_AT_ONCE:
        raise OverlayError(f"Record at most {MOST_AT_ONCE} instruments at once.")
    all_ = await _instruments(session, firm.id)
    found = [await find(session, firm_id=firm.id, ref=r, among=all_) for r in refs]
    instruments = list({i.id: i for i in found}.values())
    named = _text(document, 300, "document's name")
    if not named or len(named) < 5:
        raise OverlayError("Name the document this is read from: the screening report, list, certificate or factsheet.")
    today = firm_time.today(firm)
    try:
        day = as_of if isinstance(as_of, date) else date.fromisoformat(str(as_of or ""))
    except ValueError:
        raise OverlayError("Give the document's date, YYYY-MM-DD.")
    if day > today:
        raise OverlayError("The document's date cannot be ahead.")
    which = _choice(screen, SCREENS, "screen")
    said = _choice(result, RESULTS, "result")
    who = _text(provider, 120, "provider's name")
    split = parse_sectors(sectors)
    if (which or said) and not (which and said and who):
        raise OverlayError("A screen result needs the screen, the result and the provider the document is from.")
    if who and not which:
        raise OverlayError("A provider goes with a screen and its result.")
    if not which and not split:
        raise OverlayError("Record a screen result, a sector split, or both.")
    if split and len(instruments) > 1:
        raise OverlayError("A sector split is one instrument's: record it for one at a time.")

    holders = await _holders(session, firm.id)
    policies = await _policies(session, firm.id)
    rows = await history(session, firm_id=firm.id)
    changes = []
    for inst in instruments:
        mine = [r for r in rows if r.instrument_id == inst.id]
        if which is None:
            changes.append({"instrument": inst})
            continue
        if any(r.screen == which and _key(r.provider) == _key(who) and r.result == said and r.as_of == day and r.document == named for r in mine):
            raise OverlayError(f"{inst.symbol} already has this result from {who} in that document of {_day(day)}.")
        before = _latest(mine).get(which, [])
        new = InstrumentScreen(screen=which, provider=who, result=said, as_of=day, document=named, recorded_by="")
        after = _latest(sorted([*mine, new], key=lambda r: r.as_of)).get(which, [])      # the new row is the latest of its day
        outranked = next((r for r in before if _key(r.provider) == _key(who) and r.as_of > day), None)
        held = holders.get(inst.id, set())

        def counts(state_of) -> tuple[int, str | None]:
            requiring = [(m, state_of(r)) for m, p in policies if m.id in held
                         for r in required_of(p) if r["screen"] == which]
            return len(requiring), requiring[0][1] if requiring else None

        excluding = 0
        if which in EXCLUSION_SCREENS:
            from app.aurea_core import ips

            excluding = sum(1 for m, p in policies if m.id in held
                            and which in {*ips.exclusions_of(m), *((p.restricted if p else None) or [])})
        changes.append({"instrument": inst, "was": stand(before), "becomes": stand(after), "providers": after, "outranked": outranked,
                        "requiring": counts(lambda r: stand(after, r.get("provider"))), "excluding": excluding})
    return {"instruments": instruments, "screen": which, "result": said, "provider": who, "document": named, "as_of": day,
            "sectors": split, "changes": changes}


async def _write_flags(session: AsyncSession, firm_id: uuid.UUID, inst: Instrument) -> None:
    """The instrument's flags from the exclusion screens that stand non-compliant. A flag that was already there by
    another route is not ours, and is never taken off here."""
    results = _latest(await history(session, firm_id=firm_id, instrument_id=inst.id))
    tags = dict(inst.values_tags or {})
    ours = set(tags.get("screen_flags") or [])
    others = [f for f in tags.get("flags") or [] if f not in ours]
    add = [s for s in EXCLUSION_SCREENS if stand(results.get(s)) == "non_compliant" and s not in others]
    if set(add) == ours:
        return
    tags["flags"], tags["screen_flags"] = others + add, add
    inst.values_tags = tags


async def record_screen(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    ready = await prepare_screen(session, firm, role, **terms)
    from app.core.db import utcnow

    for inst in ready["instruments"]:
        if ready["screen"]:
            session.add(InstrumentScreen(created_at=utcnow(), firm_id=firm.id, instrument_id=inst.id, screen=ready["screen"],
                                         result=ready["result"], provider=ready["provider"], as_of=ready["as_of"],
                                         document=ready["document"], recorded_by=by, recorded_by_role=str(role)))
        if ready["sectors"]:
            session.add(InstrumentSectorSplit(created_at=utcnow(), firm_id=firm.id, instrument_id=inst.id, sectors=ready["sectors"],
                                              as_of=ready["as_of"], document=ready["document"], recorded_by=by,
                                              recorded_by_role=str(role)))
        await session.flush()
        if ready["screen"] in EXCLUSION_SCREENS:
            await _write_flags(session, firm.id, inst)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="instrument_screen_recorded", actor=by, content={
        "symbols": [i.symbol for i in ready["instruments"]], "screen": ready["screen"], "result": ready["result"],
        "provider": ready["provider"], "sectors": ready["sectors"], "document": ready["document"], "as_of": ready["as_of"].isoformat()})
    return ready


# -- Recording a client's overlay terms --------------------------------------------------------------------------------

def _lines(given) -> list[str] | None:
    """None where nothing was given, [] where the document sets none."""
    if given is None:
        return None
    if isinstance(given, str):
        given = re.split(r"[;\n]", given)
    items = [" ".join(str(x).split()) for x in given]
    items = [x for x in items if x]
    if not items:
        return None
    return [] if [x.lower() for x in items] == ["none"] else items


async def prepare_terms(session: AsyncSession, firm_id: uuid.UUID, *, required_screens, substitutions, was: InvestmentPolicy | None,
                        restricted: list, exclusions: list) -> dict:
    """The two columns of the next IPS version, or why they cannot be recorded. What is not given is carried from the
    version in force; "none" removes it. Writes nothing."""
    wanted, swaps = _lines(required_screens), _lines(substitutions)
    required = list((was.required_screens if was else None) or [])
    if wanted is not None:
        required = []
        for line in wanted:
            found = re.match(r"^(.+?)(?:\s+by\s+(.+))?$", line, re.IGNORECASE)
            name = _choice(found.group(1), SCREENS, "screen")
            who = _text(found.group(2), 120, "provider's name")
            if any(r["screen"] == name for r in required):
                raise OverlayError(f"Give each screen once: {SCREENS[name]} is there twice.")
            required.append({"screen": name, "provider": who})
    kept = list((was.substitutions if was else None) or [])
    if swaps is not None:
        from app.aurea_core import ips

        all_ = await _instruments(session, firm_id)
        everything = await standing(session, firm_id=firm_id)
        kept = []
        for line in swaps:
            pair = re.match(r"^(.+?)\s*(?:->|=>)\s*(.+)$", line)
            if pair:
                replaced, buy = pair.group(1), pair.group(2)
            else:
                pair = re.match(r"^(.+?)\s+for\s+(.+)$", line, re.IGNORECASE)
                if not pair:
                    raise OverlayError(f"A substitute is the instrument stood in for and the one bought in its place, like 'ABC -> XYZ', "
                                       f"not '{line}'.")
                buy, replaced = pair.group(1), pair.group(2)
            x = await find(session, firm_id=firm_id, ref=replaced, among=all_)
            y = await find(session, firm_id=firm_id, ref=buy, among=all_)
            if x.id == y.id:
                raise OverlayError(f"{x.symbol} cannot stand in for itself.")
            if str(x.asset_class) != str(y.asset_class):
                raise OverlayError(f"{y.symbol} is {str(y.asset_class).replace('_', ' ')} and {x.symbol} is "
                                   f"{str(x.asset_class).replace('_', ' ')}: a substitute is in the same asset class.")
            if any(s["for_id"] == str(x.id) for s in kept):
                raise OverlayError(f"Name one substitute for {x.symbol}.")
            if (y.values_tags or {}).get("sin") or ips.restricted_by(y, [*restricted, *exclusions]):
                raise OverlayError(f"{y.symbol} is restricted or excluded for this mandate, so it cannot stand in.")
            state, need = verdict(everything.get(y.id) or {}, required)
            if need is not None:
                why = reason(state, need, everything.get(y.id) or {}, "and these terms buy only what is recorded compliant")
                raise OverlayError(f"{y.symbol} cannot stand in: it is {why}.")
            kept.append({"for_id": str(x.id), "for_symbol": x.symbol, "buy_id": str(y.id), "buy_symbol": y.symbol})
        chained = sorted({s["buy_symbol"] for s in kept} & {s["for_symbol"] for s in kept})
        if chained:
            raise OverlayError(f"{', '.join(chained)} is both stood in for and a substitute. Name each substitute directly.")
    return {"required_screens": required or None, "substitutions": kept or None}


async def prepare_overlay(session: AsyncSession, mandate_id: uuid.UUID, *, firm_id: uuid.UUID, accepted_on: date | None, document: str | None,
                          reason_: str | None, required_screens=None, substitutions=None) -> dict:
    """What recording the overlay terms the client accepted would refuse, refused without writing. They are terms of the
    IPS, so one must be in force, and recording them is a new version carrying every other term over unchanged."""
    from app.aurea_core import ips

    was = await ips.in_force(session, mandate_id)
    if was is None or was.firm_id != firm_id:
        raise OverlayError("This mandate has no IPS in force. Record the IPS first: screens and substitutes are terms of it.")
    if _lines(required_screens) is None and _lines(substitutions) is None:
        raise OverlayError("Give what the document states: the screens a purchase must be recorded compliant with, or the substitutes. "
                           "'none' removes either.")
    try:
        ready = await ips.prepare_record(session, mandate_id, firm_id=firm_id, accepted_on=accepted_on, document=document, reason=reason_,
                                         required_screens=required_screens, substitutions=substitutions, **ips._guardrail_carry(was))
    except ips.IpsError as exc:
        raise OverlayError(str(exc))
    return ready


async def preview_effect(session: AsyncSession, firm: Firm, ready: dict) -> dict:
    """What the terms a version would set mean for this mandate's holdings today, and the household's other mandates that
    require no screen. Writes nothing."""
    mandate = ready["mandate"]
    required = list(ready["required_screens"] or [])
    everything = await standing(session, firm_id=firm.id)
    held = await _held(session, mandate)
    states: dict[str, list[str]] = {"compliant": [], "non_compliant": [], "disputed": [], "not_screened": []}
    if required:
        for row in held:
            state, _ = verdict(everything.get(row["instrument"].id) or {}, required)
            states[state].append(row["instrument"].symbol)
    compliant = 0
    if required:
        compliant = sum(1 for i in await _instruments(session, firm.id) if verdict(everything.get(i.id) or {}, required)[0] == "compliant")
    home = await _household_of(session, mandate)
    others = []
    if home is not None and required:
        for m, p in await _policies(session, firm.id):
            if m.id != mandate.id and not required_of(p):
                other = await _household_of(session, m)
                if other is not None and other.id == home.id:
                    others.append(m.name)
    return {"states": states, "buyable": compliant, "other_mandates": others}


async def record_overlay(session: AsyncSession, mandate_id: uuid.UUID, *, firm_id: uuid.UUID, accepted_on: date | None, document: str | None,
                         by: str, role: str, reason_: str | None, required_screens=None, substitutions=None) -> int:
    """The new IPS version's number."""
    from app.aurea_core import ips

    await prepare_overlay(session, mandate_id, firm_id=firm_id, accepted_on=accepted_on, document=document, reason_=reason_,
                          required_screens=required_screens, substitutions=substitutions)
    was = await ips.in_force(session, mandate_id)
    done = await ips.record(session, mandate_id, firm_id=firm_id, accepted_on=accepted_on, document=document, by=by, role=role,
                            reason=reason_, required_screens=required_screens, substitutions=substitutions, **ips._guardrail_carry(was))
    return done["version"]


# -- Mixes and sector tilt ---------------------------------------------------------------------------------------------

async def _household_of(session: AsyncSession, mandate: Mandate) -> Household | None:
    owner = None
    if mandate.person_id:
        owner = await session.get(Person, mandate.person_id)
    elif mandate.entity_id:
        owner = await session.get(LegalEntity, mandate.entity_id)
    return await session.get(Household, owner.household_id) if owner and owner.household_id else None


async def _held(session: AsyncSession, mandate: Mandate) -> list[dict]:
    """The mandate's holdings, one row per instrument, with their share of the book, cash included."""
    accounts = (await session.execute(select(Account).where(Account.mandate_id == mandate.id))).scalars().all()
    cash = sum(float(a.cash_balance or 0) for a in accounts)
    values: dict[uuid.UUID, float] = {}
    for h in (await session.execute(select(Holding).where(Holding.account_id.in_([a.id for a in accounts]), Holding.quantity > 0))).scalars().all():
        values[h.instrument_id] = values.get(h.instrument_id, 0.0) + float(h.market_value or 0)
    total = sum(values.values()) + cash
    instruments = {i.id: i for i in (await session.execute(select(Instrument).where(Instrument.id.in_(list(values))))).scalars().all()} if values else {}
    rows = [{"instrument": instruments[i], "value": v, "weight": v / total if total > 0 else 0.0} for i, v in values.items() if i in instruments]
    return sorted(rows, key=lambda r: (-r["value"], r["instrument"].symbol))


async def restricted_mix(session: AsyncSession, mandate_id: uuid.UUID, *, firm_id: uuid.UUID) -> dict | None:
    """The model this mandate is managed to, as instrument weights, without and with its restrictions (B-443).

    Both use the same class targets: the IPS's where one is in force, else the model's, each split between the model's
    lines of the class by their weights. A governed model's lines are in the plan the licence buys. `restricted` replaces
    a line the restrictions rule out with the IPS's substitute, else the model's own where it passes, else leaves it
    unfilled: nothing is spread over the rest. Restrictions are the IPS's restricted list, the mandate's exclusions and
    its screens; the shelf's other bars are not read.

    {"mandate_id", "mandate", "policy_version", "targets_from": "ips"|"model", "model": {"id","name","version"},
     "unrestricted": [line], "restricted": [line], "restrictions": bool, "differs": bool, "reason": why there is none}
    A line is {"instrument_id" (None where nothing fills it), "symbol", "asset_class", "weight", "source":
    "model"|"substitute"|"model_substitute"|"unfilled", "in_place_of": symbol|None, "why": str|None}; each list's
    weights add up to the targets, which add up to 1.
    """
    from app.aurea_core import ips, model_governance

    firm = await session.get(Firm, firm_id)
    mandate = await session.get(Mandate, mandate_id)
    if mandate is None or mandate.firm_id != firm_id:
        return None
    policy = await ips.in_force(session, mandate.id)
    required = required_of(policy)
    restricted = list((policy.restricted if policy else None) or [])
    ruled = list(dict.fromkeys([*restricted, *ips.exclusions_of(mandate)]))
    out = {"mandate_id": str(mandate.id), "mandate": mandate.name, "policy_version": policy.version if policy else None,
           "targets_from": "ips" if policy else "model", "model": None, "unrestricted": [], "restricted": [],
           "restrictions": bool(required or ruled), "differs": False, "reason": None}
    model = await session.get(ModelPortfolio, mandate.model_portfolio_id) if mandate.model_portfolio_id else None
    if model is None or model.firm_id != firm_id:
        return {**out, "reason": "This mandate has no model, so there is no unrestricted mix to read it against."}
    approved = await model_governance.for_mandate(session, firm_id=firm_id, mandate=mandate)
    if model.governed and approved is None:
        return {**out, "reason": f"The {model.name} model has no approved version."}
    out["model"] = {"id": str(model.id), "name": model.name, "version": model_governance.stamp(approved)["label"] if approved else None}
    if approved:
        lines = [{"asset_class": str(r.line.asset_class), "weight": float(r.line.target_weight),
                  "instrument_id": r.instrument_id or r.line.instrument_id, "substitute_id": r.substitute_id or r.line.substitute_id}
                 for r in await model_governance.resolve_lines(session, firm, mandate, approved)]
    else:
        rows = (await session.execute(select(TargetAllocation).where(TargetAllocation.model_id == model.id).order_by(
            TargetAllocation.asset_class, TargetAllocation.target_weight.desc(), TargetAllocation.instrument_id))).scalars().all()
        lines = [{"asset_class": str(t.asset_class), "weight": float(t.target_weight), "instrument_id": t.instrument_id,
                  "substitute_id": None} for t in rows]
    targets: dict[str, float] = {}
    if policy:
        targets = {c: float(w) for c, w in (policy.targets or {}).items()}
    else:
        for line in lines:
            targets[line["asset_class"]] = targets.get(line["asset_class"], 0.0) + line["weight"]
    instruments = {i.id: i for i in await _instruments(session, firm_id)}
    everything = await standing(session, firm_id=firm_id)
    stand_ins = substitute_ids(policy)

    def barred_by(inst: Instrument) -> str | None:
        if (inst.values_tags or {}).get("sin") or ips.restricted_by(inst, ruled):
            return "restricted or excluded for this mandate"
        results = everything.get(inst.id) or {}
        state, need = verdict(results, required)
        if need is not None:
            return reason(state, need, results, "and the IPS buys only what is recorded compliant")
        for name in ruled:
            if name in EXCLUSION_SCREENS and stand(results.get(name)) == "disputed":
                return reason("disputed", {"screen": name}, results, "and this mandate excludes it")
        return None

    def entry(inst, asset_class, weight, source, in_place_of=None, why=None) -> dict:
        return {"instrument_id": str(inst.id) if inst else None, "symbol": inst.symbol if inst else None, "asset_class": asset_class,
                "weight": round(weight, 6), "source": source, "in_place_of": in_place_of, "why": why}

    def add(into: list, row: dict) -> None:
        same = next((x for x in into if all(x[k] == row[k] for k in ("instrument_id", "asset_class", "source", "in_place_of", "why"))), None)
        if same:
            same["weight"] = round(same["weight"] + row["weight"], 6)
        else:
            into.append(row)

    for asset_class, target in targets.items():
        if target <= 1e-9:
            continue
        mine = [l for l in lines if l["asset_class"] == asset_class]
        whole = sum(l["weight"] for l in mine)
        if not mine or whole <= 0:
            why = "held as cash" if asset_class == "cash" else "the model names no instrument for this class"
            for side in ("unrestricted", "restricted"):
                add(out[side], entry(None, asset_class, target, "unfilled", why=why))
            continue
        for line in mine:
            weight = target * line["weight"] / whole
            inst = instruments.get(line["instrument_id"])
            if inst is None:
                why = "held as cash" if asset_class == "cash" else "the model names no instrument for this line"
                for side in ("unrestricted", "restricted"):
                    add(out[side], entry(None, asset_class, weight, "unfilled", why=why))
                continue
            add(out["unrestricted"], entry(inst, asset_class, weight, "model"))
            why = barred_by(inst)
            if why is None:
                add(out["restricted"], entry(inst, asset_class, weight, "model"))
                continue
            taken = None
            for source, candidate in (("substitute", stand_ins.get(inst.id)), ("model_substitute", line["substitute_id"])):
                other = instruments.get(candidate) if candidate else None
                if other is not None and str(other.asset_class) == asset_class and barred_by(other) is None:
                    taken = entry(other, asset_class, weight, source, in_place_of=inst.symbol, why=why)
                    break
            add(out["restricted"], taken or entry(None, asset_class, weight, "unfilled", in_place_of=inst.symbol, why=why))

    def held_by(side: str) -> dict:
        found: dict = {}
        for x in out[side]:
            found[x["instrument_id"]] = round(found.get(x["instrument_id"], 0.0) + x["weight"], 5)
        return found

    out["differs"] = held_by("unrestricted") != held_by("restricted")
    return out


def sector_mix(lines: list[dict], splits: dict) -> dict | None:
    """The sector shares of the equity in a mix of {"instrument_id", "asset_class", "weight"}: {"sectors": {name key:
    (name, share)}, "unclassified": share, "not_filled": share}, adding up to 1. None where it holds no equity. Pure."""
    equity = [l for l in lines if l["asset_class"] == "equity" and l["weight"] > 0]
    total = sum(l["weight"] for l in equity)
    if total <= 0:
        return None
    sectors: dict[str, list] = {}
    unclassified = not_filled = 0.0
    for line in equity:
        share = line["weight"] / total
        if line["instrument_id"] is None:
            not_filled += share
            continue
        split = splits.get(uuid.UUID(str(line["instrument_id"])))
        if split is None:
            unclassified += share
            continue
        # A document's shares may add to a little over 100 through rounding: they are read as the whole.
        scale = max(1.0, sum(split.sectors.values()))
        for name, part in split.sectors.items():
            sectors.setdefault(_key(name), [name, 0.0])[1] += share * part / scale
        unclassified += share * max(0.0, 1.0 - sum(split.sectors.values()))
    return {"sectors": {k: tuple(v) for k, v in sectors.items()}, "unclassified": unclassified, "not_filled": not_filled}


def tilt(model: dict | None, overlay: dict | None, held: dict | None) -> dict:
    """The three sector mixes side by side. The tilt is the restricted mix less the unrestricted model, and is given
    only where both have some equity classified: otherwise it is not assessed."""
    mixes = {"model": model, "restricted": overlay, "held": held}
    names: dict[str, str] = {}
    for mix in mixes.values():
        for key, (name, _) in (mix or {}).get("sectors", {}).items():
            names.setdefault(key, name)
    assessed = bool(model and overlay and model["sectors"] and overlay["sectors"])
    share = lambda mix, key: None if mix is None else round(mix["sectors"].get(key, (None, 0.0))[1], 4)  # noqa: E731
    rows = [{"sector": name, **{side: share(mix, key) for side, mix in mixes.items()},
             "tilt": round(overlay["sectors"].get(key, ("", 0.0))[1] - model["sectors"].get(key, ("", 0.0))[1], 4) if assessed else None}
            for key, name in names.items()]
    rows.sort(key=lambda r: (-abs(r["tilt"] or 0.0), -(r["model"] or 0.0), -(r["held"] or 0.0), r["sector"]))
    rest = {part: {side: None if mix is None else round(mix[part], 4) for side, mix in mixes.items()}
            for part in ("unclassified", "not_filled")}
    why = None
    if not assessed:
        why = ("There is no equity in the model to compare." if not (model and overlay)
               else "No sector split is recorded for the equity in the model, or in what the restrictions leave of it.")
    return {"status": "assessed" if assessed else "not_assessed", "reason": why, "rows": rows, **rest}


# -- Views --------------------------------------------------------------------------------------------------------------

def _screens_view(results: dict[str, list[ScreenResult]], names, provider_of: dict | None = None) -> list[dict]:
    out = []
    for screen in names:
        own = results.get(screen) or []
        named = (provider_of or {}).get(screen)
        state = stand(own, named)
        out.append({"screen": screen, "label": SCREENS.get(screen, screen), "status": state, "status_label": STANDINGS[state],
                    "required_provider": named, "disagreement": stand(own) == "disputed",
                    "providers": [{"provider": r.provider, "result": r.result, "result_label": RESULTS[r.result],
                                   "as_of": r.as_of.isoformat(), "document": r.document} for r in own]})
    return out


def _split_view(split: SectorSplit | None) -> dict | None:
    if split is None:
        return None
    return {"sectors": [{"sector": n, "share": v} for n, v in sorted(split.sectors.items(), key=lambda kv: -kv[1])],
            "unclassified": split.unclassified, "as_of": split.as_of.isoformat(), "document": split.document}


async def product_view(session: AsyncSession, firm: Firm, inst: Instrument) -> dict:
    """One instrument: each screen's providers, whether they disagree, and its recorded sector split. No client is named."""
    results = _latest(await history(session, firm_id=firm.id, instrument_id=inst.id))
    split = (await sector_splits(session, firm_id=firm.id)).get(inst.id)
    holders = (await _holders(session, firm.id)).get(inst.id, set())
    requiring: dict[str, int] = {}
    for m, p in await _policies(session, firm.id):
        for r in required_of(p):
            if m.id in holders:
                requiring[r["screen"]] = requiring.get(r["screen"], 0) + 1
    tags = inst.values_tags or {}
    ours = list(tags.get("screen_flags") or [])
    return {"view": "product", "symbol": inst.symbol, "name": inst.name, "asset_class": str(inst.asset_class),
            "screens": _screens_view(results, [s for s in SCREENS if s in results]), "sector_split": _split_view(split),
            "flags": list(tags.get("flags") or []), "flags_from_screens": ours,
            "requiring": [{"screen": s, "label": SCREENS[s], "mandates_holding": n} for s, n in requiring.items()],
            "not_modelled": NOT_MODELLED, "today": firm_time.today(firm).isoformat()}


async def firm_view(session: AsyncSession, firm: Firm, *, mandates: bool) -> dict:
    """Every instrument with a screen or a sector split on file, and, for those who read clients, every mandate whose
    IPS requires a screen."""
    everything = await standing(session, firm_id=firm.id)
    splits = await sector_splits(session, firm_id=firm.id)
    rows = []
    for inst in await _instruments(session, firm.id):
        results = everything.get(inst.id) or {}
        if not results and inst.id not in splits:
            continue
        rows.append({"symbol": inst.symbol, "name": inst.name, "sector_split": inst.id in splits,
                     "screens": _screens_view(results, [s for s in SCREENS if s in results])})
    held = []
    if mandates:
        for m, p in await _policies(session, firm.id):
            if required_of(p):
                home = await _household_of(session, m)
                held.append({"mandate_id": str(m.id), "mandate": m.name, "household_id": str(home.id) if home else None,
                             "household": home.name if home else None, "ips_version": p.version, "required_screens": required_of(p)})
    return {"view": "firm", "instruments": rows, "mandates": held,
            "disagreements": sum(1 for r in rows for s in r["screens"] if s["disagreement"]), "not_modelled": NOT_MODELLED,
            "today": firm_time.today(firm).isoformat()}


async def mandate_view(session: AsyncSession, firm: Firm, mandate: Mandate) -> dict:
    """One mandate's overlay: its terms, each holding against them with every provider's result, the sector tilt and,
    where it is restricted, the measured historical tracking difference (`tracking.py`)."""
    from app.aurea_core import ips, tracking
    from app.aurea_core.valuation import latest_prices

    policy = await ips.in_force(session, mandate.id)
    required = required_of(policy)
    restricted = list((policy.restricted if policy else None) or [])
    excluded = ips.exclusions_of(mandate)
    everything = await standing(session, firm_id=firm.id)
    splits = await sector_splits(session, firm_id=firm.id)
    prices = await latest_prices(session, firm.id)
    barred = await screen_bars(session, firm, mandate)
    named = {r["screen"]: r.get("provider") for r in required}
    held = await _held(session, mandate)
    holdings = []
    for row in held:
        inst = row["instrument"]
        results = everything.get(inst.id) or {}
        ruled = bool((inst.values_tags or {}).get("sin")) or ips.restricted_by(inst, [*restricted, *excluded])
        state, _ = verdict(results, required)
        bar = barred.get(inst.id)
        if ruled or (required and state == "non_compliant"):
            standing_ = "restricted"
        elif bar is not None:
            standing_ = bar.code
        else:
            standing_ = "compliant" if required else "no_screen_required"
        shown = [s for s in SCREENS if s in results or s in named]
        holdings.append({"symbol": inst.symbol, "name": inst.name, "asset_class": str(inst.asset_class), "weight": round(row["weight"], 4),
                         "state": standing_, "why": bar.reason if bar else None, "screens": _screens_view(results, shown, named),
                         "sector_split": inst.id in splits})
    substitutions = []
    if policy and policy.substitutions:
        instruments = {i.id: i for i in await _instruments(session, firm.id)}
        for s in substitutions_of(policy):
            x, y = instruments.get(uuid.UUID(s["for_id"])), instruments.get(uuid.UUID(s["buy_id"]))
            applies = bool(x is not None and (x.id in barred or ips.restricted_by(x, [*restricted, *excluded])))
            fails = bool(y is None or y.id in barred or ips.restricted_by(y, [*restricted, *excluded]))
            substitutions.append({**s, "applies": applies, "buyable": not fails,
                                  "why": barred[y.id].reason if y is not None and y.id in barred else None})
    tilts = []
    terms = ips.terms_view(policy) if policy else None
    if terms and terms.get("sleeve_limits"):
        read = await ips_sleeves.reader(session, firm.id)
        total = sum(r["weight"] for r in held)
        positions = [{"symbol": r["instrument"].symbol, "weight": r["weight"], "reading": read(r["instrument"])} for r in held] if total > 0 else []
        tilts = [x for x in ips_sleeves.assess({"sleeve_limits": terms["sleeve_limits"]}, positions)]
    mix = await restricted_mix(session, mandate.id, firm_id=firm.id)
    sectors = tilt(sector_mix(mix["unrestricted"], splits), sector_mix(mix["restricted"], splits),
                   sector_mix([{"instrument_id": r["instrument"].id, "asset_class": str(r["instrument"].asset_class), "weight": r["weight"]}
                               for r in held], splits))
    if mix["reason"]:
        sectors["reason"] = mix["reason"]
    home = await _household_of(session, mandate)
    cost = await tracking.restriction_cost(session, mandate.id, firm_id=firm.id)
    states = ("compliant", "restricted", "non_compliant", "disputed", "not_screened", "no_screen_required")
    return {"view": "mandate", "mandate_id": str(mandate.id), "mandate": mandate.name, "household_id": str(home.id) if home else None,
            "household": home.name if home else None, "ips_version": policy.version if policy else None,
            "accepted_on": policy.accepted_on.isoformat() if policy else None, "required_screens": required, "restricted": restricted,
            "exclusions": excluded, "substitutions": substitutions, "tilts": tilts, "holdings": holdings,
            "counts": {s: sum(1 for h in holdings if h["state"] == s) for s in states},
            "mix": {"model": mix["model"], "reason": mix["reason"], "differs": mix["differs"], "targets_from": mix["targets_from"],
                    "lines": [x for x in mix["restricted"] if x["source"] != "model" and x["in_place_of"]]},
            "sectors": sectors, "restriction_cost": cost if cost["restrictions"] else None,
            "synthetic": any(not prices[r["instrument"].id].is_real for r in held if r["instrument"].id in prices),
            "not_modelled": NOT_MODELLED, "today": firm_time.today(firm).isoformat()}


async def household_view(session: AsyncSession, firm: Firm, household_id: uuid.UUID) -> dict | None:
    household = await session.get(Household, household_id)
    if household is None or household.firm_id != firm.id:
        return None
    rows = []
    for m, _ in await _policies(session, firm.id):
        home = await _household_of(session, m)
        if home is not None and home.id == household.id:
            rows.append(await mandate_view(session, firm, m))
    return {"view": "household", "household_id": str(household.id), "household": household.name, "mandates": rows,
            "not_modelled": NOT_MODELLED, "today": firm_time.today(firm).isoformat()}
