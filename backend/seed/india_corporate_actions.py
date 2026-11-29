"""Two corporate actions on the demonstration firm (B-469): an invented dividend and an invented rights issue.

Both notices and every statement behind them are invented for the demonstration firm and say so. They are not announcements by the
companies named: no event feed is connected. Each is recorded through the module's own functions, dated against the firm's today:

  a dividend      entitlements computed at the record date; one holder's credit posted with the tax a demonstration statement shows,
                  and verified against it; the rest waiting to be posted
  a rights issue  entitlements computed; one holder's election recorded from a demonstration instruction; the others open, so each
                  gets an adviser task before the closing day

No holder's choice is advised or filled in. Run from `seed.india_demo_backfill`; an event is added once, never where any event of that
kind is already on file for the instrument, and no record a person made is touched.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import corporate_actions as engine, firm_time, holder_actions, markets
from app.core.security import UserRole
from app.models.corporate_actions import CorporateAction, CorporateActionEntitlement
from app.models.graph import Account
from app.models.portfolio import Instrument
from app.models.tenant import Firm

MARK = "demonstration notice (invented)"
NOTE = "Demonstration record, invented for the demonstration firm"
BY = "seed: corporate actions (demonstration)"
DIVIDEND_SYMBOL, RIGHTS_SYMBOL = "INFY.NS", "HDFCBANK.NS"


def _back(day: date) -> date:
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _forward(day: date) -> date:
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


async def add(s: AsyncSession, firm: Firm, skipped: list[str]) -> int:
    market = markets.for_firm(firm)
    if not (firm.settings or {}).get("demonstration") or not market or market.code != "IN":
        return 0
    today = firm_time.today(firm)
    added = 0

    async def fresh(symbol: str, kind: str) -> bool:
        instrument = (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id,
                                                               Instrument.symbol == symbol))).scalars().first()
        if instrument is None:
            skipped.append(f"Corporate actions: {symbol} is not on file, so its demonstration {kind.replace('_', ' ')} is not added.")
            return False
        return (await s.execute(select(CorporateAction.id).where(
            CorporateAction.firm_id == firm.id, CorporateAction.instrument_id == instrument.id,
            CorporateAction.action_type == kind).limit(1))).first() is None

    async def holders(action: CorporateAction) -> list[tuple[CorporateActionEntitlement, str]]:
        await engine.compute_entitlements(s, action.id, firm_id=firm.id)
        rows = (await s.execute(select(CorporateActionEntitlement, Account.name).join(
            Account, Account.id == CorporateActionEntitlement.account_id).where(
            CorporateActionEntitlement.corporate_action_id == action.id).order_by(Account.name))).all()
        return [(row, name) for row, name in rows]

    async def notice(**terms) -> CorporateAction:
        row = await holder_actions.record_notice(s, firm, UserRole.OPERATIONS, by=BY, **terms)
        row.source = MARK
        await s.flush()
        return row

    if await fresh(DIVIDEND_SYMBOL, "cash_dividend"):
        record = _back(today - timedelta(days=18))
        paid = max(record, _back(today - timedelta(days=6)))
        try:
            async with s.begin_nested():
                action = await notice(symbol=DIVIDEND_SYMBOL, action_type="cash_dividend", record_date=record, ex_date=record,
                                      payable_date=paid, cash_per_share=18, document=f"Dividend notice, filed ({NOTE})")
                rows = await holders(action)
                if rows:
                    first = rows[0][0]
                    gross = (Decimal(str(first.shares_entitled)) * 18).quantize(Decimal("0.01"))
                    tax = (gross / 10).quantize(Decimal("0.01"))      # the figure on the invented statement
                    await engine.post_entitlement(s, first.id, firm_id=firm.id, actor=BY, tax_deducted=tax,
                                                  document=f"Bank credit advice, filed ({NOTE})")
                    await holder_actions.verify(s, firm, UserRole.OPERATIONS, by=BY, entitlement_id=first.id,
                                                cash_received=gross - tax, document=f"Bank statement line, filed ({NOTE})")
            added += 1
        except engine.CorporateActionError as exc:
            skipped.append(f"Corporate actions: the demonstration dividend is not added: {exc}")

    if await fresh(RIGHTS_SYMBOL, "rights_issue"):
        record = _back(today - timedelta(days=9))
        closes = _forward(today + timedelta(days=12))
        try:
            async with s.begin_nested():
                action = await notice(symbol=RIGHTS_SYMBOL, action_type="rights_issue", record_date=record, ex_date=record,
                                      election_deadline=f"{closes.isoformat()} 17:00", new_shares=1, held_shares=15, price=550,
                                      document=f"Rights letter of offer, filed ({NOTE})")
                for row, _name in await holders(action):
                    rights = int(Decimal(str(row.shares_entitled)) // 15)
                    if rights:
                        await holder_actions.record_election(
                            s, firm, UserRole.PARAPLANNER, None, by=BY, entitlement_id=row.id, choice="apply", quantity=rights,
                            evidence=f"Client's emailed instruction, filed ({NOTE})")
                        break
                await holder_actions.sweep(s, firm)
            added += 1
        except engine.CorporateActionError as exc:
            skipped.append(f"Corporate actions: the demonstration rights issue is not added: {exc}")
    return added
