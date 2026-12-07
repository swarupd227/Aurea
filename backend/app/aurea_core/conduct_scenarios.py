"""Indian conduct scenarios in the monitoring queue (B-570): a changed bank followed by a payment to it, and repeated
switches into regular plans.

Both read only what is on the book and what a person recorded, for an Indian firm. A changed bank is the one
`india_money.bank_state` calls a change; a payment is a paid cash request to it, soon after it was registered. A switch is
`fund_switches`' own reading over time: a sale of one scheme and, within a few days, a purchase of another from the same
fund house in the same account, counted where the scheme bought is a regular plan. A SIP instalment is the client's
standing instruction and is not counted. Where a fact is missing (a payment naming no registered bank, a scheme with no
fund house) the scenario says what it did not read.

The values are the scenario book's: the product's own, not calibrated, until a second person approves others. An alert is
a question for a person, not a finding of mis-selling or fraud. Login and device signals need a vendor and are not read.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import fund_switches, scenario_book
from app.models.cash_movement import CashRequest
from app.models.graph import Account
from app.models.money_in import BankLink
from app.models.portfolio import Instrument, Transaction
from app.models.sip import Sip
from app.models.tenant import Firm

BANK = "bank_change_payout"
SWITCHES = "regular_switches"
LABELS = {BANK: "A changed bank, then a payment to it", SWITCHES: "Repeated switches into regular plans"}


def _bank_change_payout(data: scenario_book.Data, v: dict) -> tuple[list[dict], list[str]]:
    alerts = []
    for p in data.extra.get("bank_payouts") or []:
        after = (p["on"] - p["changed_on"]).days
        if not 0 <= after <= v["window_days"]:
            continue
        change = {"id": f"b:{p['link_id']}", "on": p["changed_on"], "amount": 0.0, "direction": "none", "kind": "bank_change", "bank": p["bank"]}
        payment = {"id": p["id"], "on": p["on"], "amount": p["amount"], "direction": "out", "kind": p["kind"], "payee": p["payee"]}
        alerts.append({"scenario": BANK, "moves": [change, payment],
                       "figures": {"amount": p["amount"], "days_after_change": after, "bank": p["bank"], "cooling_off_days": p["cooling_days"]}})
    unread = [f"{BANK}: a payment out names no registered bank"] if data.extra.get("unnamed_payout") else []
    return alerts, unread


def _switches(trades: list[dict], pair_days: int) -> list[dict]:
    """Each day an account bought a regular plan after selling another scheme of the same fund house."""
    sales = sorted((t for t in trades if t["side"] == "sell"), key=lambda t: t["on"])
    used: set[str] = set()
    found: dict[tuple, dict] = {}
    for buy in sorted((t for t in trades if t["side"] == "buy" and t["plan"] == "regular" and not t["sip"]), key=lambda t: (t["on"], t["id"])):
        key = (buy["account"], buy["house"], buy["on"])
        if key in found:                           # a second purchase that day is the same switch
            found[key]["buys"].append(buy)
            continue
        sold = next((s for s in sales if s["id"] not in used and s["account"] == buy["account"] and s["house"] == buy["house"]
                     and s["symbol"] != buy["symbol"] and 0 <= (buy["on"] - s["on"]).days <= pair_days), None)
        if sold is not None:
            used.add(sold["id"])
            found[key] = {"on": buy["on"], "amc": buy["amc"], "sale": sold, "buys": [buy]}
    return sorted(found.values(), key=lambda s: s["on"])


def _regular_switches(data: scenario_book.Data, v: dict) -> tuple[list[dict], list[str]]:
    switches = _switches(data.extra.get("fund_trades") or [], v["pair_days"])
    alerts, used = [], set()
    for i, first in enumerate(switches):
        if i in used:
            continue
        group = [(j, s) for j, s in enumerate(switches) if j >= i and j not in used and (s["on"] - first["on"]).days <= v["lookback_days"]]
        if len(group) < v["min_switches"]:
            continue
        used |= {j for j, _ in group}
        legs = [t for _, s in group for t in (s["sale"], *s["buys"])]
        alerts.append({"scenario": SWITCHES,
                       "moves": [{"id": t["id"], "on": t["on"], "amount": t["amount"], "direction": t["side"], "kind": t["side"],
                                  "symbol": t["symbol"]} for t in legs],
                       "figures": {"switches": len(group), "amount": round(sum(b["amount"] for _, s in group for b in s["buys"]), 2),
                                   "days": (group[-1][1]["on"] - first["on"]).days,
                                   "fund_houses": ", ".join(sorted({s["amc"] for _, s in group}))}})
    unread = [f"{SWITCHES}: no fund house on file for a regular plan bought"] if data.extra.get("no_fund_house") else []
    return alerts, unread


scenario_book.register(scenario_book.Scenario(BANK, LABELS[BANK], (
    scenario_book.Value("window_days", "Paid within this many days of the change", 30, 1, 180, "days"),), _bank_change_payout, market="IN"))
scenario_book.register(scenario_book.Scenario(SWITCHES, LABELS[SWITCHES], (
    scenario_book.Value("min_switches", "Switches needed", 3, 2, 20, "count"),
    scenario_book.Value("pair_days", "Bought within this many days of the sale", 7, 0, 30, "days"),
    scenario_book.Value("lookback_days", "Counted over this many days", 365, 30, 730, "days")), _regular_switches, market="IN"))


async def _bank_payouts(session: AsyncSession, firm: Firm, account_household: dict, out: dict) -> None:
    from app.aurea_core import india_money

    rows = (await session.execute(select(CashRequest).where(CashRequest.firm_id == firm.id, CashRequest.status == "paid")
                                  .order_by(CashRequest.paid_on, CashRequest.id))).scalars().all()
    states: dict = {}
    for r in rows:
        hid = account_household.get(r.account_id)
        if not hid or r.paid_on is None:
            continue
        extra = out.setdefault(hid, {})
        link = await session.get(BankLink, r.bank_link_id) if r.bank_link_id else None
        if link is None:
            extra["unnamed_payout"] = True
            continue
        if link.id not in states:
            account = await session.get(Account, link.account_id)
            investor = await india_money.investor(session, firm, account)
            own = investor is not None and link.status != "failed" and india_money.match(link.owner_name, investor["name"]) != "none"
            states[link.id] = await india_money.bank_state(session, firm, account, link) if own else None
        state = states[link.id]
        if state and state["change"]:
            extra.setdefault("bank_payouts", []).append(
                {"id": f"c:{r.id}", "on": r.paid_on, "amount": float(r.amount), "kind": r.kind, "payee": r.payee, "link_id": str(link.id),
                 "bank": f"{link.bank} ending {link.last4}", "changed_on": state["changed_on"], "cooling_days": state["cooling_days"]})


async def _fund_trades(session: AsyncSession, firm: Firm, account_household: dict, out: dict) -> None:
    sip_orders = {str(e["order_id"]) for history in (await session.execute(select(Sip.history).where(Sip.firm_id == firm.id))).scalars().all()
                  for e in history or [] if e.get("order_id")}
    rows = (await session.execute(select(Transaction, Instrument).join(Instrument, Instrument.id == Transaction.instrument_id)
                                  .where(Transaction.firm_id == firm.id, Transaction.txn_type.in_(("buy", "sell")))
                                  .order_by(Transaction.trade_date, Transaction.id))).all()
    for t, inst in rows:
        hid, tags = account_household.get(t.account_id), inst.values_tags or {}
        if not hid or not (tags.get("amfi_code") or tags.get("fund_plan")):
            continue
        house = fund_switches.house(tags.get("amc"))
        if not house:
            if t.txn_type == "buy" and tags.get("fund_plan") == "regular":
                out.setdefault(hid, {})["no_fund_house"] = True
            continue
        out.setdefault(hid, {}).setdefault("fund_trades", []).append(
            {"id": f"t:{t.id}", "on": t.trade_date, "amount": abs(float(t.amount)), "side": t.txn_type, "symbol": inst.symbol,
             "account": str(t.account_id), "house": house, "amc": tags["amc"], "plan": tags.get("fund_plan"),
             "sip": str((t.lineage or {}).get("order_id")) in sip_orders})


async def load(session: AsyncSession, firm: Firm, account_household: dict) -> dict:
    """household id -> what these scenarios read beyond money movements (`scenario_book.Data.extra`)."""
    from app.aurea_core import india_money

    out: dict = {}
    if india_money.applies(firm):
        await _bank_payouts(session, firm, account_household, out)
        await _fund_trades(session, firm, account_household, out)
    return out
