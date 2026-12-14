"""Prove a ledger seal shows whether anything before it changed, and that nothing is kept here.

    python -m tests.verify_ledger_seal

Against a throwaway SQLite database:

  - a seal is the head's number and hash, with whether the whole chain checks, and an empty ledger has none;
  - a seal held earlier still holds after entries are added, and says how many were added;
  - an entry changed before the seal's number, or one removed, makes the check say so; a break after it leaves the seal holding;
  - a seal that is not one, or another firm's, is named; checking writes nothing; only compliance and a branch leader may read it;
  - no sentence calls a seal a certificate or the ledger tamper-proof.
"""
from __future__ import annotations

import asyncio
import sys
import uuid

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import ledger_seal
from app.core.db import Base
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import UserRole
from app.models.governance import LedgerEntry
from app.models.identity import User
from app.models.tenant import Firm
from app.provenance import ledger

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            firm = Firm(id=uuid.uuid4(), name="Astra India", slug="india", jurisdiction="IN", regulator="SEBI", base_currency="INR",
                        settings={"timezone": "Asia/Kolkata"})
            other = Firm(id=uuid.uuid4(), name="Other", slug="other", jurisdiction="IN", regulator="SEBI", base_currency="INR", settings={})
            s.add_all([firm, other])
            await s.flush()
            comp = User(id=uuid.uuid4(), firm_id=firm.id, email="c@x", full_name="C", hashed_password="x", role=UserRole.COMPLIANCE)
            adm = User(id=uuid.uuid4(), firm_id=firm.id, email="ad@x", full_name="Ad", hashed_password="x", role=UserRole.ADMIN)
            s.add_all([comp, adm])
            await s.flush()

            async def add(n, f=firm):
                for i in range(n):
                    await ledger.append_entry(s, firm_id=f.id, event_type="decision", content={"i": i, "note": f"entry {i}"}, actor="t")

            def forget():
                # Make the session read the rows again: only the ledger's, so nothing else is loaded lazily.
                for o in list(s.identity_map.values()):
                    if isinstance(o, LedgerEntry):
                        s.expire(o)

            async def rows():
                return (await s.execute(select(func.count()).select_from(LedgerEntry))).scalar_one()

            print("\n=== A seal ===")
            e = await ledger_seal.seal(s, firm)
            check("an empty ledger has nothing to seal", (e["empty"], e["seal"]), (True, None))
            await add(5)
            v = await ledger_seal.seal(s, firm)
            head = (await s.execute(select(LedgerEntry).where(LedgerEntry.firm_id == firm.id, LedgerEntry.seq == 5))).scalar_one()
            check("it is the head's number and hash", v["seal"], f"5:{head.entry_hash}")
            check("and the chain checks", (v["chain"]["valid"], v["entries"]), (True, 5))
            check("it says where to keep it", "outside" in v["keep"], True)
            held = v["seal"]
            check("it parses back", ledger_seal.parse(held), (5, head.entry_hash))
            check("a bad one does not", [ledger_seal.parse(x) for x in ("", "5", "x:abc", "0:" + "a" * 64, "5:" + "g" * 64)], [None] * 5)

            print("\n=== Later, nothing changed ===")
            await add(3)
            n = await rows()
            c = await ledger_seal.check(s, firm, held)
            check("the seal holds and says how many were added", (c["state"], c["added_since"]), ("holds", 3))
            check("checking wrote nothing", await rows(), n)

            print("\n=== An entry before the seal is changed ===")
            await s.execute(update(LedgerEntry).where(LedgerEntry.firm_id == firm.id, LedgerEntry.seq == 3)
                            .values(content={"i": 2, "note": "changed later"}))
            await s.flush()
            forget()
            c = await ledger_seal.check(s, firm, held)
            check("a change before the seal's number is named as a change the seal covers", c["state"], "changed_up_to_the_seal")
            check("and the break is at the changed entry", c["chain"]["broken_at_seq"], 3)

            print("\n=== A seal taken then a later entry changed ===")
            f2 = Firm(id=uuid.uuid4(), name="Second", slug="second", jurisdiction="IN", regulator="SEBI", base_currency="INR", settings={})
            s.add(f2)
            await s.flush()
            await add(4, f2)
            held2 = (await ledger_seal.seal(s, f2))["seal"]
            await add(3, f2)
            await s.execute(update(LedgerEntry).where(LedgerEntry.firm_id == f2.id, LedgerEntry.seq == 6)
                            .values(content={"i": 1, "note": "changed after the seal"}))
            await s.flush()
            forget()
            c = await ledger_seal.check(s, f2, held2)
            check("the sealed entry still matches", c["state"], "holds_but_chain_broken")
            check("and the break is named after it", c["chain"]["broken_at_seq"], 6)

            print("\n=== The sealed entry itself changed, or removed ===")
            f3 = Firm(id=uuid.uuid4(), name="Third", slug="third", jurisdiction="IN", regulator="SEBI", base_currency="INR", settings={})
            s.add(f3)
            await s.flush()
            await add(4, f3)
            held3 = (await ledger_seal.seal(s, f3))["seal"]
            await add(2, f3)
            await s.execute(update(LedgerEntry).where(LedgerEntry.firm_id == f3.id, LedgerEntry.seq == 4)
                            .values(content={"i": 3, "note": "rewritten"}))
            await s.flush()
            forget()
            c = await ledger_seal.check(s, f3, held3)
            check("a sealed entry rewritten in place is named, not passed because its stored hash was left", c["state"],
                  "changed_up_to_the_seal")
            await s.execute(delete(LedgerEntry).where(LedgerEntry.firm_id == f3.id, LedgerEntry.seq == 4))
            await s.flush()
            forget()
            c = await ledger_seal.check(s, f3, held3)
            check("a removed entry is named", c["state"], "missing")

            print("\n=== Another firm's seal, and a rewritten chain ===")
            c = await ledger_seal.check(s, other, held)
            check("another firm has no such entry", c["state"], "missing")
            c = await ledger_seal.check(s, f2, "4:" + "0" * 64)
            check("a hash that was never the entry's differs", c["state"], "differs")

            print("\n=== Through the tool, and who may read ===")
            t = ToolExecutors(s, comp.id, UserRole.COMPLIANCE, f2.id)
            out = await t.read_ledger_seal({})
            check("compliance takes a seal", out["seal"] is not None and out["message"].startswith("Ledger seal at entry"), True)
            check("the sentence says it is not a certificate", "not say the entries are true" in out["message"], True)
            out = await t.read_ledger_seal({"held_seal": held2})
            check("and checks one", out["state"], "holds_but_chain_broken")
            out = await t.read_ledger_seal({"held_seal": "nonsense"})
            check("a non-seal is named", out["state"], "not_a_seal")
            for role in (UserRole.ADMIN, UserRole.ADVISER, UserRole.CLIENT):
                try:
                    await ToolExecutors(s, adm.id, role, firm.id).read_ledger_seal({})
                    check(f"{role.value} may not", False, True)
                except ExecutorError:
                    check(f"{role.value} may not", True, True)
            blob = " ".join([out["message"], (await ledger_seal.seal(s, f2))["not_a_certificate"], ledger_seal.KEEP])
            check("no word of tamper-proof or certified", any(w in blob.lower() for w in ("tamper-proof", "certified", "guarantee")), False)
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
