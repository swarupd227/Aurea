"""Invented NAV history a seed wrote for mutual funds (B-505).

A fund's NAV is AMFI's, by scheme code, and is never invented. `seed/run.py` `_seed_price_history` nevertheless gave a
fund the price feed could not answer for twelve monthly points on a straight line back from its latest price. It no
longer does; this finds what it wrote.

    python -m seed.fund_nav_backfill            # list only, changes nothing
    python -m seed.fund_nav_backfill --remove   # remove the rows shown as removable

A row is the seed's only where all of this holds: the instrument is a fund (it carries an AMFI scheme code), the row is
marked `synthetic_history` and not real, and it sits on the seed's own path: dated a whole number m (1 to 12) of
30-day steps before a first of a month, at (1 - 0.012 m) of one base shared with at least two other rows of that
instrument and that month. Any other marked row is listed and kept. A proven row is also kept where the account book
holds the fund and no real NAV is on file, because removing it would leave the holding with no price at all. Nothing
else is touched: no holding, cash, lot, bill or report, and what was already worked out on these rows is not rewritten.
Safe to run twice.
"""
from __future__ import annotations

import asyncio
import sys
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import select

import app.models  # noqa: F401
from app.core.db import SessionLocal
from app.core.logging import configure_logging
from app.models.portfolio import Holding, Instrument, Price
from app.models.tenant import Firm

MARK = "synthetic_history"
MIN_ON_PATH = 3
_ROUNDING = 0.0002     # the seed rounded each close to four places


def on_seed_path(rows: list[Price]) -> set:
    """The ids of the rows that stand on one straight path the seed's offline fallback draws."""
    paths: dict = defaultdict(list)     # anchor (a first of a month) -> (row, m)
    for row in rows:
        for m in range(1, 13):
            anchor = row.as_of + timedelta(days=30 * m)
            if anchor.day == 1:
                paths[anchor].append((row, m))
    found: set = set()
    for members in paths.values():
        for first, step in members:
            base = float(first.close) / (1 - 0.012 * step)
            fit = [r for r, m in members if abs(float(r.close) - base * (1 - 0.012 * m)) <= _ROUNDING]
            if len(fit) >= MIN_ON_PATH:
                found |= {r.id for r in fit}
    return found


async def review(s, firm: Firm) -> list[dict]:
    """Each fund of the firm with marked rows: which may be removed and which are kept, with why. Writes nothing."""
    out = []
    instruments = (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id).order_by(Instrument.symbol))).scalars().all()
    for inst in instruments:
        if not (inst.values_tags or {}).get("amfi_code"):
            continue
        prices = (await s.execute(select(Price).where(Price.instrument_id == inst.id).order_by(Price.as_of))).scalars().all()
        marked = [p for p in prices if p.source == MARK and not p.is_real]
        if not marked:
            continue
        proven = on_seed_path(marked)
        held = (await s.execute(select(Holding.id).where(Holding.instrument_id == inst.id, Holding.quantity > 0)
                                .limit(1))).first() is not None
        real = any(p.is_real for p in prices)
        keep_all = held and not real
        removable = [] if keep_all else [p for p in marked if p.id in proven]
        kept = [p for p in marked if p not in removable]
        why = []
        if keep_all and proven:
            why.append("held, and no real NAV is on file")
        if any(p.id not in proven for p in marked):
            why.append("not on the seed's path, so not shown to be the seed's")
        out.append({"symbol": inst.symbol, "removable": removable, "kept": kept, "why": "; ".join(why)})
    return out


def _span(rows: list[Price]) -> str:
    return f"{len(rows)} row(s), {rows[0].as_of.isoformat()} to {rows[-1].as_of.isoformat()}"


async def run(s, firm: Firm, *, remove: bool = False) -> tuple[int, list[str]]:
    """(rows removed, one line per fund). Removes nothing unless asked."""
    removed, lines = 0, []
    for found in await review(s, firm):
        said = []
        if found["removable"]:
            said.append(f"{'removed' if remove else 'removable'}: {_span(found['removable'])}")
            if remove:
                for row in found["removable"]:
                    await s.delete(row)
                removed += len(found["removable"])
        if found["kept"]:
            said.append(f"kept, still marked synthetic: {_span(found['kept'])} ({found['why']})")
        lines.append(f"{firm.slug}: {found['symbol']}: " + ". ".join(said))
    await s.flush()
    return removed, lines


async def main(remove: bool = False) -> None:
    async with SessionLocal() as s:
        removed, lines = 0, []
        for firm in (await s.execute(select(Firm).order_by(Firm.slug))).scalars().all():
            n, found = await run(s, firm, remove=remove)
            removed += n
            lines += found
        if remove:
            await s.commit()
    if not lines:
        print("\nNo fund carries an invented NAV history.\n")
        return
    print("\nInvented fund NAV history:")
    for line in lines:
        print(f"  {line}")
    print(f"\n{removed} row(s) removed.\n" if remove else "\nNothing was changed. Re-run with --remove to remove the removable rows.\n")


if __name__ == "__main__":
    configure_logging()
    asyncio.run(main("--remove" in sys.argv))
