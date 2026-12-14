"""A seal on the decision ledger: the one number a person can keep somewhere the firm's own database does not reach.

The ledger is hash-chained, and each entry's hash commits to every entry before it. The chain lives in the firm's own database,
so anyone who can rewrite every row from some point on can rewrite the chain to match. A seal is the head's number and hash on a
day. Kept outside (emailed to an outside address, printed, held by the auditor), it lets a later check say whether the entry
at that number still has that hash, and so whether anything before it was changed since.

Reads, writes and keeps nothing: the firm's database holds no copy of a seal, because a copy here would prove nothing. A seal
is not a certificate. It shows the ledger as it was, changed or not, and says nothing about whether what the entries record
was true, or whether a person did what the record says.
"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time
from app.core.db import utcnow
from app.models.governance import LedgerEntry
from app.provenance import ledger

KEEP = ("Keep the code outside Astra, where no administrator of the firm's database can change it: in an email to an address "
        "outside the firm, on paper, or with the auditor.")
NOT_A_CERTIFICATE = ("A seal shows whether the ledger changed since it was taken. It does not say the entries are true or that "
                     "anyone did what they record.")


def code(seq: int, entry_hash: str) -> str:
    return f"{seq}:{entry_hash}"


def parse(text: str) -> tuple[int, str] | None:
    """A code in the form `seq:hash`, as `seal` gave it. None where it is not one."""
    try:
        seq, h = str(text).strip().split(":", 1)
        seq = int(seq)
    except (ValueError, AttributeError):
        return None
    h = h.strip().lower()
    if seq < 1 or len(h) != 64 or any(c not in "0123456789abcdef" for c in h):
        return None
    return seq, h


async def _head(session: AsyncSession, firm) -> LedgerEntry | None:
    return (await session.execute(select(LedgerEntry).where(LedgerEntry.firm_id == firm.id)
                                  .order_by(LedgerEntry.seq.desc(), LedgerEntry.created_at.desc()).limit(1))).scalar_one_or_none()


async def seal(session: AsyncSession, firm) -> dict:
    """The ledger's head now, with whether the whole chain still checks."""
    head = await _head(session, firm)
    chain = await ledger.verify_chain(session, firm.id)
    base = {"day": firm_time.today(firm).isoformat(), "taken_at": utcnow().isoformat(), "chain": chain,
            "chain_line": ledger.integrity_line(chain), "keep": KEEP, "not_a_certificate": NOT_A_CERTIFICATE}
    if head is None:
        return {**base, "empty": True, "entries": 0, "seal": None}
    return {**base, "empty": False, "entries": chain["count"], "seq": head.seq, "hash": head.entry_hash,
            "seal": code(head.seq, head.entry_hash)}


async def check(session: AsyncSession, firm, held: str) -> dict:
    """Whether the entry at a held seal's number still has its hash, and whether the chain still holds from there to the head."""
    parsed = parse(held)
    if parsed is None:
        return {"state": "not_a_seal", "reason": "A seal reads as a number, a colon and a 64-character hash, as an earlier seal gave it.",
                "not_a_certificate": NOT_A_CERTIFICATE}
    seq, want = parsed
    here = (await session.execute(select(LedgerEntry).where(LedgerEntry.firm_id == firm.id, LedgerEntry.seq == seq))).scalars().all()
    chain = await ledger.verify_chain(session, firm.id)
    added = (await session.execute(select(func.count()).select_from(LedgerEntry)
                                   .where(LedgerEntry.firm_id == firm.id, LedgerEntry.seq > seq))).scalar_one()
    base = {"held_seq": seq, "chain": chain, "chain_line": ledger.integrity_line(chain), "not_a_certificate": NOT_A_CERTIFICATE}
    if not here:
        return {**base, "state": "missing", "added_since": added,
                "reason": f"No entry at number {seq} is on the ledger now. An entry was removed, or the seal is another firm's."}
    broken = chain["broken_at_seq"]
    if broken is not None and broken <= seq:
        return {**base, "state": "changed_up_to_the_seal", "added_since": added,
                "reason": (f"The chain breaks at entry {broken}, at or before the seal's number {seq}: an entry up to there no longer "
                           "matches its own hash or links to nothing, so something the seal covers was changed.")}
    if any(e.entry_hash == want for e in here):
        if chain["valid"]:
            return {**base, "state": "holds", "added_since": added,
                    "reason": (f"The entry at number {seq} still has the hash in the seal, and the chain checks through to the head. "
                               f"Nothing before it has changed since the seal; {added} entr{'y was' if added == 1 else 'ies were'} added after it.")}
        return {**base, "state": "holds_but_chain_broken", "added_since": added,
                "reason": (f"The entry at number {seq} still has the hash in the seal, which means nothing up to it changed. "
                           f"The chain breaks later, at entry {chain['broken_at_seq']}.")}
    return {**base, "state": "differs", "added_since": added, "now": here[0].entry_hash[:16],
            "reason": (f"The entry at number {seq} has a different hash from the seal (now {here[0].entry_hash[:16]}…). "
                       "The entry, or one before it, was changed after the seal.")}


def message(v: dict, held: str | None = None) -> str:
    if held:
        return v["reason"] + " " + v["chain_line"] + " " + v["not_a_certificate"]
    if v["empty"]:
        return "The ledger is empty, so there is nothing to seal. " + v["not_a_certificate"]
    return (f"Ledger seal at entry {v['seq']} on {v['day']}: {v['seal']}. {v['chain_line']} {v['keep']} "
            f"Later, give it back to check whether anything before it changed. {v['not_a_certificate']}")
