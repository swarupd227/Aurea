"""A consolidated statement file with timing breaks on the demonstration firm (B-470).

Everything here is invented for the demonstration firm and says so in its documents: five mutual fund purchases booked on Elaine
D'Souza's account at the real NAV on file, their rail records, the day one of them is expected in the registrar's file, and one
consolidated account statement, loaded through the module's own functions. Compared with the book it shows:

  HDFC folio    its units agree
  UTI folio     short by the latest purchase, whose NAV day the registrar reports after the statement's date
  PPFAS folio   short by the latest purchase, which a person expects in the file on a later day
  one folio     outside the book's accounts, offered to be recorded as held elsewhere
  the shares    not comparable: no statement speaks to them

Run from `seed.india_demo_backfill`; it adds nothing where its own file is on record, and nothing where the account already has a
statement or already holds one of the three funds, because that is a person's or the book's own. A fund with no real NAV on file
is not bought: the step is reported as skipped and a later run tries again.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, mf_orders, statement_files
from app.core.security import UserRole
from app.models.enums import OrderSide, OrderStatus, SettlementStatus
from app.models.graph import Account, Mandate, Person
from app.models.portfolio import Holding, Instrument, Price, TaxLot, Transaction
from app.models.reconciliation import CustodyStatement
from app.models.statement_files import StatementFile
from app.models.tenant import Firm
from app.models.trading import Order

SOURCE = "Demonstration record, invented for the demonstration firm"
BY = "seed: statement files (demonstration)"
HOLDER = "Elaine D'Souza"
HDFC, UTI, PPFAS = "HDFC-CORPBOND-DIRECT", "UTI-NIFTY50-DIRECT", "PPFAS-FLEXI-DIRECT"
FOLIO = {HDFC: "DEMO-RCN-HDFC/01", UTI: "DEMO-RCN-UTI/01", PPFAS: "DEMO-RCN-PPF/01"}
OUTSIDE = "DEMO-RCN-OUT/09"
# (fund, rupees, whether it is the latest purchase, which the statement does not show yet)
PURCHASES = ((HDFC, 20_000, False), (UTI, 20_000, False), (PPFAS, 25_000, False), (UTI, 10_000, True), (PPFAS, 15_000, True))


def _weekday_before(day: date) -> date:
    day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _weekday_from(day: date) -> date:
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


async def _book(s: AsyncSession, firm: Firm, account: Account, inst: Instrument, day: date, amount: float, price: float) -> tuple[Order, float]:
    """One demonstration purchase on the book, as `orders.settle` would have written it: order, trade, units, lot and cash."""
    qty = round(amount / price, 3)
    cost = round(qty * price, 2)
    order = Order(firm_id=firm.id, account_id=account.id, instrument_id=inst.id, mandate_id=account.mandate_id, side=OrderSide.BUY,
                  status=OrderStatus.FILLED, settlement_status=SettlementStatus.SETTLED, quantity=qty, est_price=price, est_value=cost,
                  filled_quantity=qty, avg_fill_price=price, fees=0, venue="demonstration",
                  reason=f"A demonstration purchase ({SOURCE})", created_at=datetime(day.year, day.month, day.day, 5, 30, tzinfo=timezone.utc))
    s.add(order)
    await s.flush()
    holding = (await s.execute(select(Holding).where(Holding.account_id == account.id, Holding.instrument_id == inst.id))).scalar_one_or_none()
    if holding is None:
        holding = Holding(firm_id=firm.id, account_id=account.id, instrument_id=inst.id, quantity=0, market_value=0, cost_basis=0,
                          lineage={"source": "demonstration", "as_of": day.isoformat()}, confidence=0.95)
        s.add(holding)
        await s.flush()
    holding.quantity = round(float(holding.quantity) + qty, 6)
    holding.cost_basis = round(float(holding.cost_basis) + cost, 2)
    holding.market_value = round(float(holding.quantity) * price, 2)
    s.add(TaxLot(firm_id=firm.id, holding_id=holding.id, quantity=qty, cost_per_unit=price, acquired_on=day))
    account.cash_balance = round(float(account.cash_balance) - cost, 2)
    s.add(Transaction(firm_id=firm.id, account_id=account.id, instrument_id=inst.id, txn_type="buy", quantity=qty, price=price,
                      amount=cost, trade_date=day, lineage={"order_id": str(order.id), "source": "demonstration", "fees": 0}))
    await s.flush()
    return order, qty


async def add(s: AsyncSession, firm: Firm, skipped: list[str]) -> int:
    if not (firm.settings or {}).get("demonstration") or not statement_files.applies(firm):
        return 0
    if (await s.execute(select(StatementFile.id).where(StatementFile.firm_id == firm.id, StatementFile.imported_by == BY).limit(1))).first():
        return 0
    account = (await s.execute(select(Account).join(Mandate, Mandate.id == Account.mandate_id).join(Person, Person.id == Mandate.person_id)
                               .where(Mandate.firm_id == firm.id, Person.full_name == HOLDER)
                               .order_by(Account.created_at, Account.name))).scalars().first()
    if account is None:
        skipped.append(f"Statement files: {HOLDER} has no account here.")
        return 0
    funds = {i.symbol: i for i in (await s.execute(select(Instrument).where(
        Instrument.firm_id == firm.id, Instrument.symbol.in_((HDFC, UTI, PPFAS))))).scalars().all()}
    prices: dict[str, float] = {}
    for symbol, inst in funds.items():
        price = (await s.execute(select(Price).where(Price.instrument_id == inst.id, Price.is_real.is_(True))
                                 .order_by(Price.as_of.desc()))).scalars().first()
        if price is not None and (inst.values_tags or {}).get("isin"):
            prices[symbol] = float(price.close)
    if len(prices) < 3:
        skipped.append("Statement files: a demonstration fund has no real NAV or no ISIN on file yet; run the backfill again after prices sync.")
        return 0
    if (await s.execute(select(CustodyStatement.id).where(CustodyStatement.account_id == account.id).limit(1))).first():
        skipped.append(f"Statement files: {account.name} already has a statement on file, so it is left as it is.")
        return 0
    if (await s.execute(select(Holding.id).where(Holding.account_id == account.id,
                                                 Holding.instrument_id.in_([i.id for i in funds.values()])).limit(1))).first():
        skipped.append(f"Statement files: {account.name} already holds one of the demonstration funds, so nothing is booked on it.")
        return 0
    if float(account.cash_balance) < sum(amount for _, amount, _ in PURCHASES):
        skipped.append(f"Statement files: {account.name} does not hold the cash for the demonstration purchases.")
        return 0

    today = firm_time.today(firm)
    struck = _weekday_before(_weekday_before(today))          # the statement's date
    earlier = _weekday_before(struck - timedelta(days=10))
    allotted = _weekday_from(struck + timedelta(days=1))
    expected = _weekday_from(today)
    evidence = f"Rail and registrar confirmation, filed ({SOURCE})"
    shown: dict[str, float] = {}
    late = None
    try:
        async with s.begin_nested():
            for symbol, amount, latest in PURCHASES:
                day = struck if latest else earlier
                order, qty = await _book(s, firm, account, funds[symbol], day, amount, prices[symbol])
                nav = allotted if latest and symbol == UTI else day
                await mf_orders.record(s, firm, UserRole.OPERATIONS, by=BY, order_id=order.id, rail="bse_star_mf",
                                       rta="kfintech" if symbol == UTI else "cams", cutoff_rule="standard", order_on=day, order_time="10:15",
                                       funds_realised_on=nav, nav_date_reported=nav, folio=FOLIO[symbol], amount_inr=amount, document=evidence)
                if not latest:
                    shown[symbol] = qty
                elif symbol == PPFAS:
                    late = order
            rows = ["account,isin,units,name,value,holder"]
            for symbol, units in shown.items():
                rows.append(f"{FOLIO[symbol]},{funds[symbol].values_tags['isin']},{units:.3f},{funds[symbol].name},"
                            f"{units * prices[symbol]:.2f},{HOLDER}")
            rows.append(f"{OUTSIDE},{funds[PPFAS].values_tags['isin']},120.500,{funds[PPFAS].name},{120.5 * prices[PPFAS]:.2f},{HOLDER}")
            await statement_files.record_expectation(s, firm, UserRole.OPERATIONS, by=BY, order_reference=str(late.id),
                                                     expected_on=expected, document=f"Registrar's note of the allotment, filed ({SOURCE})")
            await statement_files.import_file(s, firm, UserRole.OPERATIONS, by=BY, source_kind="cas", source="cams_kfintech",
                                              as_of=struck, source_document=f"CAMS and KFintech consolidated statement, filed ({SOURCE})",
                                              lines="\n".join(rows))
    except (mf_orders.MfOrderError, statement_files.StatementFileError) as exc:
        skipped.append(f"Statement files: {exc}")
        return 0
    return len(PURCHASES) + 1
