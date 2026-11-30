"""GIPS composite construction and reporting (L200-5 §2.5).

Two genuinely new capabilities this needed, neither of which existed anywhere in the
platform before this module: a return SERIES for one account (the existing book-level
number in `analytics/portfolio.py` only ever compares the earliest and latest price on
file — one number, firm-wide), and asset-weighted dispersion across accounts running the
same strategy.

A composite states its period (B-502). Its return is the monthly composite returns linked over one window, each month
weighted by what each account's securities were worth at that month's start; the window is the latest unbroken run of
months, its first and last days are given, the latest month is shown beside it and marked when it is part of a month, and
under a year nothing is annualised. Dispersion is taken over the same window, on the accounts that were in every month of
it, and the benchmark is measured over the same days. Membership is as it stands today.

Honesty constraint, stated once here because it shapes every number below: a seeded demo
firm carries roughly a year of monthly price history, not the three years GIPS composites
conventionally present a standard deviation over. Rather than compute a "3-year" figure
from twelve months of data, `ex_post_std_dev` reports exactly how many months it used and
whether that meets the GIPS minimum — the same disclosure discipline the platform already
applies to a synthetic price (`price_source: "synthetic"`), applied to a data-depth
shortfall instead of a pricing one.
"""
from __future__ import annotations

import statistics
import uuid
from datetime import date, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time
from app.aurea_core.pricing import PRICE_FRESH_DAYS
from app.core.db import utcnow
from app.models.composites import Composite
from app.models.graph import Account, Mandate
from app.models.portfolio import Holding, ModelPortfolio

GIPS_MIN_MONTHS = 36


def _aware(dt):
    return dt if dt is None or dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


async def account_return_series(session: AsyncSession, account_id: uuid.UUID) -> dict:
    """Monthly returns for one account, from the same engine every other performance
    figure uses (`performance.py`): positions rebuilt at each month-end from the ledger,
    trades treated as flows, months linked. This used to be a second, cruder method -
    today's holdings weighted by today's value, held constant across the window - which
    meant a composite and a household could report different returns for the same money.
    A composite states calendar months, so a monthly bar is dated at its month's end (`whole_months`, B-500).
    """
    from app.aurea_core import performance

    account = await session.get(Account, account_id)
    if account is None:
        return {"periods": [], "starts": [], "start_values": [], "returns": [], "account_value": 0.0, "start": None,
                "end": None, "currencies": [], "synthetic_price_symbols": [], "flat_price_symbols": [], "left_out_symbols": []}
    perf = await performance.performance_for_accounts(session, [account_id], firm_id=account.firm_id, whole_months=True)
    d = perf["disclosures"]
    return {
        "periods": [p["end"] for p in perf["periods"]],
        "starts": [p["start"] for p in perf["periods"]],
        "start_values": [p["start_value"] for p in perf["periods"]],
        "returns": [p["return"] for p in perf["periods"]],
        "account_value": perf["account_value"],
        "start": perf["start"], "end": perf["end"],
        "currencies": d.get("currencies", []),
        "synthetic_price_symbols": d["synthetic_price_symbols"], "flat_price_symbols": d["unpriced_flat_symbols"],
        "left_out_symbols": sorted({x["symbol"] for x in d.get("left_out", [])}),    # of a month, by the engine (B-505)
    }


def _month_no(iso: str) -> int:
    d = date.fromisoformat(iso)
    return d.year * 12 + d.month - 1


def _linked(returns) -> float:
    factor = 1.0
    for r in returns:
        factor *= 1.0 + r
    return factor - 1.0


def composite_months(per_account: list[dict]) -> list[dict]:
    """The composite's return month by month, oldest first: each account's return for the month, weighted by what its
    securities were worth at the month's start. A return that runs over more than one month (no price in between) belongs
    to no month and is left out, and so is an account that held nothing when the month began."""
    by_month: dict[int, list[dict]] = {}
    for acc in per_account:
        for start, end, value, ret in zip(acc["starts"], acc["periods"], acc["start_values"], acc["returns"]):
            month = _month_no(end)
            if month - _month_no(start) == 1 and value > 0:
                by_month.setdefault(month, []).append(
                    {"account": acc.get("account_id"), "start": start, "end": end, "value": value, "return": ret})
    out = []
    for month in sorted(by_month):
        rows = by_month[month]
        total = sum(r["value"] for r in rows)
        out.append({
            "month_no": month, "month": date(month // 12, month % 12 + 1, 1).strftime("%b %Y"),
            "start": min(r["start"] for r in rows), "end": max(r["end"] for r in rows),
            "earliest_end": min(r["end"] for r in rows),
            "return": sum(r["value"] * r["return"] for r in rows) / total,
            "assets_at_start": round(total, 2), "accounts": len(rows), "rows": rows,
        })
    return out


def composite_window(months: list[dict], today: date) -> dict:
    """The one period every composite figure is stated over: the latest unbroken run of months, its linked return, and
    the dispersion of the accounts that were in every month of it. Annualised only at a year or more."""
    run: list[dict] = []
    for m in reversed(months):
        if run and run[0]["month_no"] - m["month_no"] != 1:
            break
        run.insert(0, m)
    empty = {"window": None, "months": [], "latest_month": None, "gross_return": None, "gross_return_annualised": None,
             "internal_dispersion": None, "dispersion_accounts": 0, "full_window": {}, "months_before_a_gap": 0}
    if not run:
        return empty

    start, end = run[0]["start"], run[-1]["end"]
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days
    gross = _linked(m["return"] for m in run)
    # Only the latest month can be part of one: it is not over on the firm's calendar, or its closes stop short of its end.
    last_day = date.fromisoformat(end)
    month_end = (last_day.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    part = today <= month_end or (month_end - last_day).days > PRICE_FRESH_DAYS
    complete = len(run) - (1 if part else 0)
    a_year = days >= 365 or complete >= 12

    seen: dict = {}
    for m in run:
        for r in m["rows"]:
            seen.setdefault(r["account"], []).append(r)
    # Each account present in every month: its own linked return, weighted by its value when the window opened.
    full = {a: (rows[0]["value"], _linked(r["return"] for r in rows)) for a, rows in seen.items() if len(rows) == len(run)}
    dispersion = None
    if len(full) >= 2:
        weight = sum(v for v, _ in full.values())
        mean = sum(v * r for v, r in full.values()) / weight
        dispersion = round((sum(v * (r - mean) ** 2 for v, r in full.values()) / weight) ** 0.5, 4)

    shown = [{"month": m["month"], "start": m["start"], "end": m["end"], "return": round(m["return"], 6),
              "assets_at_start": m["assets_at_start"], "accounts": m["accounts"], "part_month": part and m is run[-1]} for m in run]
    latest = run[-1]
    short = (date.fromisoformat(latest["end"]) - date.fromisoformat(latest["earliest_end"])).days > PRICE_FRESH_DAYS
    return {
        "window": {"start": start, "end": end, "months": len(run), "complete_months": complete,
                   "under_a_year": not a_year,
                   "latest_month_ends_differ_from": latest["earliest_end"] if short else None},
        "months": shown, "latest_month": shown[-1],
        "gross_return": round(gross, 4),
        "gross_return_annualised": round((1.0 + gross) ** (365.0 / days) - 1.0, 4) if a_year and days > 0 else None,
        "internal_dispersion": dispersion, "dispersion_accounts": len(full),
        "full_window": {a: round(r, 6) for a, (_, r) in full.items()},
        "months_before_a_gap": len(months) - len(run),
    }


BENCHMARK_CHANGED = "benchmark_changed"


async def record_benchmark_change(
    session: AsyncSession, model: ModelPortfolio, *, to: str | None, actor: str, reason: str,
) -> bool:
    """Set a model's benchmark and put the change on the ledger, which is where a composite's
    GIPS disclosure of it is read from. Every path that changes a benchmark goes through here.
    Returns False when nothing changed."""
    from app.provenance import ledger

    before = model.benchmark_symbol or None
    to = to or None
    if to == before:
        return False
    model.benchmark_symbol = to
    await ledger.append_entry(
        session, firm_id=model.firm_id, event_type=BENCHMARK_CHANGED, actor=actor,
        content={"model_id": str(model.id), "model": model.name, "from": before, "to": to, "reason": reason})
    return True


async def benchmark_changes(session: AsyncSession, model: ModelPortfolio) -> list[dict]:
    """Every change to this model's benchmark, oldest first: date, from, to, why, by whom.
    GIPS requires a composite presentation to disclose a benchmark change, its date and the
    reason. Entries written before the model id was recorded are matched by the model's name."""
    from app.aurea_core.performance import benchmark_label
    from app.models.governance import LedgerEntry

    rows = (await session.execute(
        select(LedgerEntry).where(LedgerEntry.firm_id == model.firm_id,
                                  LedgerEntry.event_type == BENCHMARK_CHANGED)
        .order_by(LedgerEntry.seq.asc())
    )).scalars().all()
    out = []
    for e in rows:
        c = e.content or {}
        if c.get("model_id") != str(model.id) and not (c.get("model_id") is None and c.get("model") == model.name):
            continue
        out.append({
            "date": e.created_at.date().isoformat() if e.created_at else None,
            "from": c.get("from"), "from_label": benchmark_label(c.get("from")) or "none",
            "to": c.get("to"), "to_label": benchmark_label(c.get("to")) or "none",
            "reason": c.get("reason"), "by": e.actor,
        })
    return out


async def composite_report(session: AsyncSession, composite: Composite) -> dict:
    from app.aurea_core import performance
    from app.models.enums import MandateType

    model = await session.get(ModelPortfolio, composite.model_portfolio_id)
    # Only discretionary mandates: an advisory account on the same model is the client's own
    # decisions, which GIPS keeps out of a composite - and out of the firm definition check.
    mandates = (await session.execute(
        select(Mandate).where(
            Mandate.firm_id == composite.firm_id, Mandate.model_portfolio_id == composite.model_portfolio_id,
            Mandate.mandate_type == MandateType.DISCRETIONARY,
        )
    )).scalars().all()
    mandate_ids = [m.id for m in mandates]
    accounts = (
        await session.execute(select(Account).where(Account.mandate_id.in_(mandate_ids)))
    ).scalars().all() if mandate_ids else []

    now = utcnow()
    seasoning_cutoff = now - timedelta(days=composite.seasoning_days)
    # Seasoning is for an account that joins after the composite was built. One the firm already
    # managed when it was built is part of the back-book the composite was built from. The
    # platform records when an account was opened, not when its mandate moved onto this model,
    # so an older account moved onto the model later is counted as back-book.
    constructed = _aware(composite.created_at) or now
    qualifying, excluded_unseasoned, excluded_small = [], [], []
    value_of: dict[uuid.UUID, float] = {}
    for a in accounts:
        value = float(a.cash_balance or 0) + sum(
            float(h.market_value or 0) for h in
            (await session.execute(select(Holding).where(Holding.account_id == a.id))).scalars().all()
        )
        if composite.minimum_account_size and value < float(composite.minimum_account_size):
            excluded_small.append(a.name)
            continue
        created = _aware(a.created_at)
        if created is not None and created > constructed and created > seasoning_cutoff:
            excluded_unseasoned.append(a.name)
            continue
        qualifying.append(a)
        value_of[a.id] = value

    per_account = []
    for a in qualifying:
        series = await account_return_series(session, a.id)
        per_account.append({"account_id": str(a.id), "account_name": a.name, **series})

    # Composite assets are valued as the firm definition check values them (holdings and cash),
    # so the composites can be read against the firm's discretionary total. Returns are weighted
    # by the securities value each month began with.
    composite_assets = sum(value_of[a.id] for a in qualifying)
    measured = composite_window(composite_months(per_account), await firm_time.today_of(session, composite.firm_id))
    window = measured["window"]
    full = measured.pop("full_window")
    for acc in per_account:
        acc["window_return"] = full.get(acc["account_id"])
    currencies = sorted({c for p in per_account for c in p["currencies"]})

    # The standard deviation of the window's complete months: a part month is not a month. Annualised from a year.
    monthly = [m["return"] for m in measured["months"] if not m["part_month"]]
    months_used = len(monthly)
    annualised = months_used >= 12
    ex_post_std_dev = None
    if months_used >= 2:
        ex_post_std_dev = round(statistics.pstdev(monthly) * (12 ** 0.5 if annualised else 1.0), 4)

    # The benchmark is measured over exactly the window the composite was, in the composite's money.
    compared = await performance.benchmark_comparison(
        session, model.benchmark_symbol if model else None, window["start"] if window else None,
        window["end"] if window else None, firm_id=composite.firm_id, currencies=currencies)
    benchmark = {**compared, "symbol": model.benchmark_symbol} if compared["measured"] else None
    # What the benchmark is and how it changed are disclosed whether or not it could be measured.
    benchmark_disclosure = {
        "symbol": model.benchmark_symbol if model else None,
        "label": compared["label"],
        "basis": ("fixed-weight blend, weights set at the start of the period, not rebalanced"
                  if model and len(performance.parse_benchmark(model.benchmark_symbol)) > 1 else None),
        "measured": benchmark is not None,
        "series_basis": compared["basis"], "series_basis_label": compared["basis_label"], "currency": compared["currency"],
        "start_on": compared["start_on"], "end_on": compared["end_on"], "parts": compared["parts"],
        "synthetic_symbols": compared["synthetic_symbols"],
        "reasons": compared["reasons"] if model and model.benchmark_symbol else [],
        "changes": await benchmark_changes(session, model) if model else [],
    }

    return {
        "composite_id": str(composite.id), "name": composite.name,
        "strategy": model.name if model else None,
        "inclusion_criteria": composite.inclusion_criteria,
        "creation_date": composite.creation_date.isoformat(),
        "seasoning_days": composite.seasoning_days,
        "constructed_on": constructed.date().isoformat(),
        "accounts_included": len(qualifying),
        "accounts_excluded_unseasoned": excluded_unseasoned,
        "accounts_excluded_below_minimum": excluded_small,
        "composite_assets": round(composite_assets, 2),
        **measured,
        "net_return": None,  # fee data is not reliably linked per account — reported honestly absent, not estimated
        "weighting": "each month by securities value at its start",
        "accounts_not_in_every_month": [p["account_name"] for p in per_account if p["account_id"] not in full],
        "currencies": currencies,
        "synthetic_price_symbols": sorted({x for p in per_account for x in p["synthetic_price_symbols"]}),
        "flat_price_symbols": sorted({x for p in per_account for x in p["flat_price_symbols"]}),
        "left_out_symbols": sorted({x for p in per_account for x in p["left_out_symbols"]}),
        "ex_post_std_dev": {
            "value": ex_post_std_dev, "months_used": months_used, "annualised": annualised,
            "months_required_for_gips": GIPS_MIN_MONTHS,
            "meets_gips_minimum": months_used >= GIPS_MIN_MONTHS,
        },
        "benchmark": benchmark,
        "benchmark_disclosure": benchmark_disclosure,
        "accounts": per_account,
    }


def summary(report: dict) -> str:
    """The composite's figures in one line for the conversation, each with the period it is over."""
    name, window = report["name"], report["window"]
    if window is None:
        return f"{name}: {report['accounts_included']} account(s), no return computed yet."
    latest = report["latest_month"]
    said = [f"{name}: {report['accounts_included']} account(s), gross return {report['gross_return']:+.1%} from "
            f"{window['start']} to {window['end']} ({window['months']} month(s) linked"
            + (", under a year so not annualised)" if window["under_a_year"]
               else f", {report['gross_return_annualised']:+.1%} a year)")]
    said.append(f"latest month {latest['month']}{' (part month)' if latest['part_month'] else ''} {latest['return']:+.1%}")
    if report["internal_dispersion"] is not None:
        said.append(f"dispersion {report['internal_dispersion']:.1%} over the same window across "
                    f"{report['dispersion_accounts']} account(s) in every month")
    b, d = report["benchmark"], report["benchmark_disclosure"]
    if b:
        said.append(f"benchmark {b['label']} ({b['basis_label']}, {b['currency']}, closes of {b['start_on']} and "
                    f"{b['end_on']}) {b['return']:+.1%}")
    elif d["label"]:
        said.append(f"benchmark {d['label']} not measured: {', '.join(d['reasons']) or 'no window'}")
    if report.get("left_out_symbols"):
        said.append(f"left out of a month (no value for a transfer, or an unreadable split): {', '.join(report['left_out_symbols'])}")
    std = report["ex_post_std_dev"]
    if std["value"] is not None:
        said.append(f"ex-post std dev {std['value']:.1%} {'annualised' if std['annualised'] else 'monthly, not annualised'} "
                    f"({std['months_used']}/{std['months_required_for_gips']} months, "
                    f"{'meets' if std['meets_gips_minimum'] else 'short of'} the GIPS minimum)")
    return "; ".join(said) + ". Gross of fees, securities only."


async def firm_definition_check(session: AsyncSession, firm_id: uuid.UUID) -> dict:
    """GIPS's "foundational sin" per L200-5 §2.5: the claimed firm must be all
    discretionary fee-paying assets, not a narrowed subset chosen to exclude bad history.
    Compares total discretionary AUM against AUM actually captured in an active
    composite."""
    from app.models.enums import MandateType

    mandates = (await session.execute(
        select(Mandate).where(Mandate.firm_id == firm_id, Mandate.mandate_type == MandateType.DISCRETIONARY)
    )).scalars().all()
    mandate_ids = {m.id for m in mandates}
    if not mandate_ids:
        return {"discretionary_aum": 0.0, "composite_aum": 0.0, "uncaptured_aum": 0.0, "clean": True}

    accounts = (
        await session.execute(select(Account).where(Account.mandate_id.in_(mandate_ids)))
    ).scalars().all()

    modeled_mandate_ids = {m.id for m in mandates if m.model_portfolio_id is not None}
    discretionary_aum = captured_aum = 0.0
    for a in accounts:
        value = float(a.cash_balance or 0) + sum(
            float(h.market_value or 0) for h in
            (await session.execute(select(Holding).where(Holding.account_id == a.id))).scalars().all()
        )
        discretionary_aum += value
        if a.mandate_id in modeled_mandate_ids:
            captured_aum += value

    uncaptured = round(discretionary_aum - captured_aum, 2)
    return {
        "discretionary_aum": round(discretionary_aum, 2),
        "composite_eligible_aum": round(captured_aum, 2),
        "uncaptured_aum": uncaptured,
        "clean": uncaptured < 0.01,
    }
