"""Consolidation proposals from before B-504 that state an amount held away nobody recorded.

For every firm this lists each Wallet Share Scout proposal whose amount is not what is on file, open or decided, so a
person can look at the task or the conversation it led to. It rewrites and deletes nothing.

    python -m seed.analytics_estimates_backfill             # reads only, and prints
    python -m seed.analytics_estimates_backfill --expire    # also closes the undecided ones (ledger says why)

Either way is safe to run again: a second --expire finds nothing left to close.
"""
from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import select

from app.aurea_core.analytics import old_estimates
from app.core.db import SessionLocal
from app.core.logging import configure_logging
from app.models.tenant import Firm


async def run(session, firm: Firm, *, expire: bool) -> list[str]:
    """One firm's report, as lines. With `expire` it closes the undecided ones; without, it writes nothing."""
    closed = await old_estimates.expire_old(session, firm.id) if expire else []
    left = await old_estimates.find(session, firm.id)
    waiting = [p for p in left if p["status"] == "proposed"]
    decided = [p for p in left if p["status"] != "proposed"]
    out = [f"Undecided proposals closed: {len(closed)}" if expire else
           f"Undecided proposals on a figure not on file: {len(waiting)} (none closed: this run only reads)"]
    out += [f"  {p['title']} ({p['recommendation_id']}): states {p['stated']:,.0f}, on file {p['on_file']:,.0f}"
            for p in (closed if expire else waiting)]
    out.append(f"Decided proposals on a figure not on file, left as they are: {len(decided)}")
    out += [f"  {p['title']} ({p['recommendation_id']}, {p['status']}): states {p['stated']:,.0f}, on file {p['on_file']:,.0f}"
            for p in decided]
    return out


async def main(expire: bool) -> None:
    async with SessionLocal() as s:
        for firm in (await s.execute(select(Firm).order_by(Firm.name))).scalars().all():
            lines = await run(s, firm, expire=expire)
            if expire:
                await s.commit()          # without --expire nothing was written, so nothing is committed
            print(f"\n{firm.slug}\n" + "\n".join(lines))
        print()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--expire", action="store_true", help="also close the undecided proposals that state a figure not on file")
    configure_logging()
    asyncio.run(main(parser.parse_args().expire))
