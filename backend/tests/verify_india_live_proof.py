"""Prove the live India proof harness (app/tools_live/india_live_proof.py) passes on the demonstration seed and can write nothing.

Builds the Indian firm exactly as verify_india_demo does (seed/india_demo.py, invented prices, no network), commits it, then
runs the harness on a fresh session as the container would, and expects every check to PASS. It then proves the guards on that
database: a section that tries to write is stopped and reported, a SELECT-only run leaves every table's row count where it was,
and the harness itself added nothing.

    python -m tests.verify_india_live_proof
"""
from __future__ import annotations

import asyncio
import sys

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import firm_time
from app.core.db import Base
from app.models.engagement import Task
from app.models.graph import Household
from app.models.india_batch_c import MfOrderRecord
from app.models.portfolio import Instrument, Price
from app.models.tenant import Firm
from app.tools_live import india_live_proof as proof
from seed import india_demo, india_statement_files

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def counts(session) -> dict[str, int]:
    out = {}
    for t in Base.metadata.sorted_tables:
        out[t.name] = (await session.execute(text(f'select count(*) from "{t.name}"'))).scalar_one()
    return out


async def rail_check(session) -> list[tuple[str, str]]:
    """The harness's own rail-count line, from its group run under its guards: (PASS or FAIL, what was observed)."""
    lines: list[str] = []
    P = proof.Proof(session, out=lines.append)
    remove = proof.install_guards(session)
    try:
        await proof.load(P)
        await proof.g_batch_c(P)
    finally:
        remove()
    return [(line.split()[0], line.rsplit(" | ", 1)[1]) for line in lines if "fund orders carry a rail" in line]


async def rail_counts(Session) -> None:
    """B-533: nine with the demonstration statement file on the firm, four without, and neither number passes for the other."""
    # Everything here is on one session that is never committed.
    async with Session() as s:
        firm = (await s.execute(select(Firm).where(Firm.slug == proof.SLUG))).scalar_one()
        check("without the demonstration statement file, four", await rail_check(s), [("PASS", "(4, 1, 1)")])

        funds = (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id, Instrument.symbol.in_(
            (india_statement_files.HDFC, india_statement_files.UTI, india_statement_files.PPFAS))))).scalars().all()
        for inst in funds:
            s.add(Price(firm_id=firm.id, instrument_id=inst.id, as_of=firm_time.today(firm), close=80, currency="INR",
                        source="test", is_real=True))
        await s.flush()
        skipped: list[str] = []
        check("the demonstration file goes on", (await india_statement_files.add(s, firm, skipped), skipped), (6, []))
        await s.flush()
        check("with it, nine", await rail_check(s), [("PASS", "(9, 1, 1)")])

        await s.execute(delete(MfOrderRecord).where(MfOrderRecord.recorded_by == india_statement_files.BY))
        check("the file's five losing their rail fails it", await rail_check(s), [("FAIL", "(4, 1, 1)")])


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            await india_demo.build(s)
            await s.commit()

        print("\n=== The harness on the seeded firm ===")
        async with Session() as s:
            before = await counts(s)
            lines: list[str] = []
            P = await proof.run(s, out=lambda line: (lines.append(line), print(line))[1])
            await s.rollback()
        fails = [l for l in lines if l.startswith("FAIL")]
        check("every check passes", fails, [])
        check("the proof ran a real number of checks", P.passed >= 120, True)
        check("the slug the harness reads is the seed's", proof.SLUG, india_demo.SLUG)

        print("\n=== It wrote nothing ===")
        async with Session() as s:
            after = await counts(s)
        check("every table has the rows it had", {k: v for k, v in after.items() if v != before[k]}, {})

        print("\n=== The guards, on this database ===")
        async with Session() as s:
            P2 = proof.Proof(s, out=lambda line: None)
            remove = proof.install_guards(s)
            try:
                firm_found = await proof.load(P2)
                check("the firm is found under the guards", firm_found, True)
                n_tasks = (await s.execute(select(func.count()).select_from(Task))).scalar_one()

                async with P2.section("a read that adds a row", "test"):
                    s.sync_session.add(Task(firm_id=P2.firm.id, title="should never exist"))     # past add()'s own refusal
                    await s.flush()
                check("a flush with a new row is stopped and reported as a FAIL", (P2.failed, P2.passed > 0), (1, True))

                async with P2.section("a read that changes a row", "test"):
                    h = next(iter(P2.houses.values()))
                    h.name = h.name + " (edited)"
                    await s.flush()
                check("a flush with a changed row is stopped and reported as a FAIL", P2.failed, 2)
                await s.rollback()

                async with P2.section("a read that deletes a row", "test"):
                    await s.delete(next(iter(P2.houses.values())))
                check("a delete is stopped and reported", P2.failed, 3)

                async with P2.section("a read that commits", "test"):
                    await s.commit()
                check("a commit is stopped and reported", P2.failed, 4)

                async with P2.section("a read that sends an UPDATE", "test"):
                    await s.execute(text(f"update {Household.__tablename__} set name = 'x'"))
                check("a raw UPDATE is stopped at the cursor and reported", P2.failed, 5)
                await s.rollback()
                check("a SELECT still runs under the guards", (await s.execute(select(func.count()).select_from(Task))).scalar_one(), n_tasks)
                check("and the household names are as they were", [h for h in (await s.execute(select(Household.name))).scalars().all() if "edited" in h or h == "x"], [])
            finally:
                remove()
        async with Session() as s:
            check("the guard tests left the database as it was", await counts(s), before)

        print("\n=== The rail count follows the statement file (B-533) ===")
        await rail_counts(Session)

        print("\n=== The guards' own self-test ===")
        results = await proof.guard_selftest()
        check("each guard stops what it should, and a SELECT runs", [ok for ok, _ in results], [True] * len(results))
        check("there are six of them", len(results), 6)

        print("\n=== A database with no demonstration firm ===")
        empty_db = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with empty_db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(empty_db, expire_on_commit=False)() as s:
            P3 = await proof.run(s, out=lambda line: None, selftest=False)
        await empty_db.dispose()
        check("it fails, saying the firm is missing, and runs nothing else", (P3.failed, P3.passed), (1, 0))
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
