"""What reached a client, or waits to, from before B-498, and closing the proposals that still carry it.

Before B-498 approving a Client Care proposal sent the agent's staff rationale to the client, and a client report drafted
with no model carried a house view nobody recorded. This lists, for every firm, each such message already sent and each
report draft or published report with that text, so a person can withdraw it (roll the proposal back) or write to the
client. It rewrites and deletes nothing.

    python -m seed.client_text_backfill             # reads only, and prints
    python -m seed.client_text_backfill --expire    # also closes the undecided proposals that carry it (ledger says why)

Either way is safe to run again: a second --expire finds nothing left to close.
"""
from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import select

from app.aurea_core import client_outreach
from app.core.db import SessionLocal
from app.core.logging import configure_logging
from app.models.tenant import Firm


async def run(session, firm: Firm, *, expire: bool) -> list[str]:
    """One firm's report, as lines. With `expire` it closes the undecided proposals first; without, it writes nothing."""
    closed = await client_outreach.expire_old(session, firm.id) if expire else None
    return client_outreach.report_lines(await client_outreach.old_text(session, firm.id), closed)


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
    parser.add_argument("--expire", action="store_true", help="also close the undecided proposals that carry the old text")
    configure_logging()
    asyncio.run(main(parser.parse_args().expire))
