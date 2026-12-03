"""What the quarter close needs on the demonstration firm (B-516), for the last finished quarter.

Everything here is invented for the demonstration firm and says so. Each record goes through the function a person's own
entry goes through; every figure shown afterwards is worked by the product.

  prices       A month-end close for a held share or ETF in a month with **no price of any kind**, stored as synthetic
               (never real, never a market price) on a path back from the first price on file after it. A month with any
               price is left as it is, and a fund gets none: its NAV is AMFI's (B-505)
  statements   A depository statement dated the quarter's last day for each CDSL and NSDL demat account, stating what the
               book held that day, so it agrees by construction. One NSDL account is left out
  certificates One per depository: CDSL on what it compared, NSDL partial, naming the account with no statement
  a band       One return band for strategies with none of their own, recorded as compliance
  blocks       Two disclosure blocks, recorded as compliance, where the firm has none and no pack is drafted
  fee terms    One change on an invented signed supplement, **left waiting** for a second person. Nothing changes until
               they confirm
  the close    Opened for the quarter, each step with an owner and a planned day

**No holding, cash, lot, trade or order is written.** Nothing is billed, approved, released, delivered, restated or
consented to: those are a person's, in the demonstration. Each part is added once and left out where a person has
recorded something it would stand on. Run from `seed.india_demo_backfill`, last of the records.
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import (fee_terms, firm_time, markets, quarter_close, quarterly_pack, recon_queue, reconciliation,
                            report_release)
from app.core.security import UserRole
from app.models.billing import FeeArrangement
from app.models.engagement import ClientReport
from app.models.enums import MarketType
from app.models.fee_terms import FeeTermsChange
from app.models.graph import Account, Mandate, Person
from app.models.identity import User
from app.models.portfolio import Holding, Instrument, Price, Transaction
from app.models.quarter_close import CloseRecord
from app.models.recon_queue import ReconCertificate
from app.models.reconciliation import CustodyStatement
from app.models.report_pack import ReportDisclosureBlock
from app.models.report_release import ReturnBand
from app.models.statement_files import StatementFile
from app.models.tenant import Firm
from seed import india_statement_files
from seed.india_row6 import SOURCE as TERMS_SEEDED

SOURCE = "Demonstration record, invented for the demonstration firm"
BY = "seed: India reporting (demonstration)"
PRICE_SOURCE = "synthetic"     # what price_basis reads as synthetic
STEP_PER_MONTH = 0.005
DEPOSITORIES = ("CDSL", "NSDL")
LEFT_OUT = ("NSDL", "Kapoor Family Trust demat")
BAND = (-8, 8)
BLOCKS = (
    ("demonstration-data", "About these figures",
     f"{SOURCE}: the holdings, fees and some prices in this report are invented. It is not advice and shows no real client."),
    ("past-performance", "Past performance",
     f"{SOURCE}: past performance does not indicate future results. Investments are subject to market risks."),
)
FEE_HOLDER = "Meera Sharma"
PLAN = (("certificate", UserRole.OPERATIONS, 3), ("returns", UserRole.PORTFOLIO_TEAM, 5), ("billing", UserRole.OPERATIONS, 7),
        ("reports", UserRole.ADVISER, 10), ("tax_pack", UserRole.ADVISER, 14))


def _applies(firm: Firm) -> bool:
    market = markets.for_firm(firm)
    return bool((firm.settings or {}).get("demonstration")) and market is not None and market.code == "IN"


async def _person(s: AsyncSession, firm: Firm, role: UserRole) -> User | None:
    return (await s.execute(select(User).where(User.firm_id == firm.id, User.role == role, User.is_active.is_(True))
                            .order_by(User.email).limit(1))).scalars().first()


def _month_ends(first: date, today: date) -> list[date]:
    """Each month's last day from `first`'s month to the last month that has ended."""
    out, day = [], today.replace(day=1) - timedelta(days=1)
    while day >= first:
        out.append(day)
        day = day.replace(day=1) - timedelta(days=1)
    return sorted(out)


async def _prices(s: AsyncSession, firm: Firm, q: dict, skipped: list[str]) -> int:
    moved = set((await s.execute(select(Holding.instrument_id).where(Holding.firm_id == firm.id))).scalars().all())
    moved |= set((await s.execute(select(Transaction.instrument_id).where(
        Transaction.firm_id == firm.id, Transaction.instrument_id.is_not(None)))).scalars().all())
    instruments = (await s.execute(select(Instrument).where(
        Instrument.firm_id == firm.id, Instrument.market_type == MarketType.PUBLIC).order_by(Instrument.symbol))).scalars().all()
    ends = _month_ends(q["from"] - timedelta(days=1), firm_time.today(firm))
    added, unpriced = 0, []
    for inst in instruments:
        if inst.id not in moved or (inst.values_tags or {}).get("amfi_code"):
            continue
        rows = (await s.execute(select(Price).where(Price.instrument_id == inst.id).order_by(Price.as_of))).scalars().all()
        have = {(p.as_of.year, p.as_of.month) for p in rows}
        for end in ends:
            if (end.year, end.month) in have:
                continue
            after = next((p for p in rows if p.as_of > end), None)
            if after is None:
                unpriced.append(inst.symbol)
                break
            back = (after.as_of.year - end.year) * 12 + after.as_of.month - end.month
            s.add(Price(firm_id=firm.id, instrument_id=inst.id, as_of=end, currency=after.currency, source=PRICE_SOURCE,
                        close=round(float(after.close) * (1 - STEP_PER_MONTH * back), 4), is_real=False))
            added += 1
    if unpriced:
        skipped.append(f"Month-end prices: {', '.join(unpriced)} has no later price to draw from, so none is added.")
    await s.flush()
    return added


async def _statements(s: AsyncSession, firm: Firm, q: dict, skipped: list[str]) -> int:
    operations = await _person(s, firm, UserRole.OPERATIONS)
    if operations is None:
        skipped.append("Quarter-end statements: nobody active here holds the operations role.")
        return 0
    accounts = (await s.execute(select(Account).where(Account.firm_id == firm.id).order_by(Account.name))).scalars().all()
    symbols = {i.id: i.symbol for i in (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all()}
    # The statement-file story leaves an account with any statement alone, so its account waits until its file is on record.
    story_done = (await s.execute(select(StatementFile.id).where(
        StatementFile.firm_id == firm.id, StatementFile.imported_by == india_statement_files.BY).limit(1))).first() is not None
    held_back = set()
    if not story_done:
        held_back = set((await s.execute(select(Account.id).join(Mandate, Mandate.id == Account.mandate_id)
                                         .join(Person, Person.id == Mandate.person_id).where(
            Mandate.firm_id == firm.id, Person.full_name == india_statement_files.HOLDER))).scalars().all())
    added = 0
    for depository in DEPOSITORIES:
        mine = [a for a in accounts if (a.custodian or "").strip().upper() == depository]
        if not mine:
            continue
        theirs = (await s.execute(select(CustodyStatement.imported_by).where(
            CustodyStatement.firm_id == firm.id, CustodyStatement.account_id.in_([a.id for a in mine]),
            CustodyStatement.source_kind.is_(None)))).scalars().all()
        if BY in theirs:
            continue
        if theirs:
            skipped.append(f"Quarter-end statements: a {depository} statement is already on record, so none is added for it.")
            continue
        for a in mine:
            if a.id in held_back or (depository, a.name) == LEFT_OUT:
                continue
            book = await reconciliation.book_as_of(s, a, q["to"])
            positions = [{"symbol": symbols[i], "quantity": float(n)} for i, n in book["positions"].items()
                         if n > 0 and i not in book["not_comparable"]]
            cash = float(book["cash"]) if book["cash_comparable"] and book["cash"] >= 0 else None
            if not positions and cash is None:
                continue
            await reconciliation.import_statement(
                s, firm.id, account_id=a.id, as_of=q["to"], positions=positions, cash_balance=cash, custodian=depository,
                source_document=f"{depository} statement to {q['to'].isoformat()} ({SOURCE})", imported_by=BY)
            added += 1
        key = f"custodian:{depository.casefold()}"
        if (await s.execute(select(ReconCertificate.id).where(
                ReconCertificate.firm_id == firm.id, ReconCertificate.source_key == key,
                ReconCertificate.period_end == q["to"]).limit(1))).first():
            continue
        await recon_queue.issue_certificate(
            s, firm, UserRole.OPERATIONS, by=BY, source=key, period_start=q["from"], period_end=q["to"],
            note=f"{SOURCE}: certifies what the demonstration statements compared, and names what they could not.")
        added += 1
    return added


async def _band(s: AsyncSession, firm: Firm, skipped: list[str]) -> int:
    if (await s.execute(select(ReturnBand.id).where(ReturnBand.firm_id == firm.id).limit(1))).first():
        return 0
    if await _person(s, firm, UserRole.COMPLIANCE) is None:
        skipped.append("Return band: nobody active here holds the compliance role.")
        return 0
    await report_release.record_band(s, firm, UserRole.COMPLIANCE, by=BY, low_pct=BAND[0], high_pct=BAND[1],
                                     reason=f"{SOURCE}: a band to show the outlier check. It is no recommendation.")
    return 1


async def _blocks(s: AsyncSession, firm: Firm, skipped: list[str]) -> int:
    if (await s.execute(select(ReportDisclosureBlock.id).where(ReportDisclosureBlock.firm_id == firm.id).limit(1))).first():
        return 0
    packs = (await s.execute(select(ClientReport).where(ClientReport.firm_id == firm.id))).scalars().all()
    if any((r.data or {}).get("kind") == quarterly_pack.KIND for r in packs):
        skipped.append("Disclosure blocks: a quarterly pack is already drafted, so none is added under it.")
        return 0
    if await _person(s, firm, UserRole.COMPLIANCE) is None:
        skipped.append("Disclosure blocks: nobody active here holds the compliance role.")
        return 0
    for key, title, words in BLOCKS:
        await quarterly_pack.record_block(s, firm_id=firm.id, role=UserRole.COMPLIANCE, by=BY, key=key, title=title, words=words,
                                          reason=f"{SOURCE}: a block to show a pack under compliance's words.")
    return len(BLOCKS)


async def _fee_change(s: AsyncSession, firm: Firm, skipped: list[str]) -> int:
    if (await s.execute(select(FeeTermsChange.id).where(FeeTermsChange.firm_id == firm.id).limit(1))).first():
        return 0
    mandate = (await s.execute(select(Mandate).join(Person, Person.id == Mandate.person_id).where(
        Mandate.firm_id == firm.id, Person.full_name == FEE_HOLDER).order_by(Mandate.name).limit(1))).scalars().first()
    if mandate is None:
        return 0
    terms = (await s.execute(select(FeeArrangement).where(
        FeeArrangement.firm_id == firm.id, FeeArrangement.mandate_id == mandate.id,
        FeeArrangement.status == "active"))).scalars().first()
    today = firm_time.today(firm)
    first = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)     # this quarter's first day
    if terms is None or terms.notes != TERMS_SEEDED or terms.billing_method != "arrears" or first <= terms.effective_from:
        skipped.append(f"Fee terms change: {mandate.name} does not run the demonstration's terms from before this quarter.")
        return 0
    await fee_terms.record(s, firm.id, UserRole.ADVISER, kind="change", by=BY, mandate_id=mandate.id, effective_on=first,
                           billing_method="advance", document=f"Signed supplement to the advisory agreement ({SOURCE})",
                           reason=f"{SOURCE}: the client asks to pay each quarter in advance.")
    return 1


async def _close(s: AsyncSession, firm: Firm, q: dict, skipped: list[str]) -> int:
    if (await s.execute(select(CloseRecord.id).where(CloseRecord.firm_id == firm.id).limit(1))).first():
        return 0
    if await _person(s, firm, UserRole.OPERATIONS) is None:
        skipped.append("Quarter close: nobody active here holds the operations role.")
        return 0
    wanted = q["to"].isoformat()
    await quarter_close.open_close(s, firm, UserRole.OPERATIONS, by=BY, quarter=wanted,
                                   note=f"{SOURCE}: the close of {q['label']}, opened for the walkthrough.")
    added, today = 1, firm_time.today(firm)
    for step, role, days in PLAN:
        owner = await _person(s, firm, role)
        if owner is None or (step == "tax_pack" and quarter_close._year_end(firm, q) is None):
            continue
        await quarter_close.plan_step(s, firm, UserRole.OPERATIONS, by=BY, quarter=wanted, step=step, owner=owner.email,
                                      due_on=(today + timedelta(days=days)).isoformat())
        added += 1
    return added


async def add(s: AsyncSession, firm: Firm, skipped: list[str]) -> dict[str, int]:
    """How many demonstration records each part added. A part that is refused is named in `skipped` and undone alone."""
    parts = ("prices", "statements and certificates", "return band", "disclosure blocks", "fee terms change", "close")
    out = dict.fromkeys(parts, 0)
    if not _applies(firm):
        return out
    q = quarter_close.quarter_named(firm)
    steps = (_prices(s, firm, q, skipped), _statements(s, firm, q, skipped), _band(s, firm, skipped),
             _blocks(s, firm, skipped), _fee_change(s, firm, skipped), _close(s, firm, q, skipped))
    refusals = (ValueError, reconciliation.ReconciliationError, recon_queue.QueueError, report_release.ReleaseError,
                quarterly_pack.PackError, fee_terms.FeeTermsError, quarter_close.CloseError)
    for part, step in zip(parts, steps):
        try:
            async with s.begin_nested():
                out[part] = await step
        except refusals as exc:
            skipped.append(f"Quarter close demonstration: the {part} is left out: {exc}")
    await s.flush()
    return out
