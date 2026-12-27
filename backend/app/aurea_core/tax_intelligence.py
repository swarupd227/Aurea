"""Tax Intelligence — jurisdiction-dispatched tax optimisation engine.

Jurisdiction routing:
  NZ  — PIE rate gap, KiwiSaver contributions, bright-line, an assumed withdrawal order; no loss harvest (a
        capital-account loss is not deductible), and what is left out is nz_tax_inputs.NOT_MODELLED
  US  — 5 modules: CGT classification + NIIT, RMD planning, gift tracker, Roth conversion, withdrawal sequencing
  UK  — 6 modules: CGT annual exempt amount, ISA allowance, pension allowance, PET clock, dividend allowance, withdrawal sequencing
  IN  — per taxpayer and per demat: aurea_core/tax_india.py
Any other country has no report, and says so.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, law_figures, markets, nz_tax_inputs, tax_india
from app.aurea_core.graph import household_brain, list_households
from app.aurea_core.wash_sale import WINDOW_DAYS
from app.models.portfolio import Holding, Instrument, TaxLot
from app.models.tenant import Firm

# ── NZ constants ──────────────────────────────────────────────────────────────
# The government contribution, from aurea_core/law_figures.py with its source and date (B-120). It was 50c per $1 up
# to $521.43 until 30 June 2025.
_GOVT_TOPUP_MAX = law_figures.value("nz_ks_govt_max")
_GOVT_TOPUP_RATE = law_figures.value("nz_ks_govt_rate")
_GOVT_TOPUP_INCOME_LIMIT = law_figures.value("nz_ks_govt_income_limit")
_WASH_SALE_WINDOW = WINDOW_DAYS
# The bright-line period, the KiwiSaver member rates and the prescribed investor rates are law_figures', read on the
# firm's date (nz_bright_line_years, nz_ks_member_rates, nz_pir_rates). An employer's contribution rate is the
# employment contract's, read from profile.tax.employer_contribution_rate where a person recorded it; with none on file
# it is not assumed (B-120). There is no assumed return here: the 7% that priced a "PIE saving" had no source (B-717).

# ── US constants ──────────────────────────────────────────────────────────────
_US_NIIT_THRESHOLD_MFJ = 250_000      # NIIT ($200k single / $250k married)
_US_NIIT_THRESHOLD_SINGLE = 200_000
_US_NIIT_RATE = 0.038
# The RMD table and start age are aurea_core/rmd.py's, one rule for the account card, the cash page and this view.
# The ordinary income brackets are law_figures' us_brackets_mfj / us_brackets_single, a version per tax year read on
# the firm's date (B-210).

# ── UK constants ──────────────────────────────────────────────────────────────
# UK figures for 2026/27, checked against Budget 2025 OOTLAR Annex A on 20 Nov 2026 (B-197)
_UK_CGT_EXEMPT = 3_000               # annual exempt amount
_UK_CGT_RATE_BASIC = 0.18            # investments (basic rate taxpayer)
_UK_CGT_RATE_HIGHER = 0.24           # investments (higher / additional rate)
_UK_ISA_ALLOWANCE = 20_000           # per person per year
_UK_PENSION_AA = 60_000              # annual allowance
_UK_PENSION_TAPER_THRESHOLD = 260_000  # adjusted income above this → taper
_UK_PENSION_MIN_AA = 10_000          # minimum tapered allowance
_UK_PENSION_LSA = 268_275            # Lump Sum Allowance (tax-free cash cap)
_UK_DIVIDEND_ALLOWANCE = 500         # annual dividend allowance
_UK_DIVIDEND_RATE_BASIC = 0.1075     # from 6 Apr 2026 (ITA 2007 s 8, as amended by Finance Act 2026)
_UK_DIVIDEND_RATE_HIGHER = 0.3575
_UK_DIVIDEND_RATE_ADDITIONAL = 0.3935
_UK_ESTIMATED_EQUITY_YIELD = 0.025   # used to estimate dividend income from portfolio


def _age(dob: str | None, today: date) -> int | None:
    """Age on the firm's calendar (firm_time.today), so a birthday turns over on the firm's day."""
    if not dob:
        return None
    try:
        y, m, d = map(int, dob.split("-"))
        return today.year - y - ((today.month, today.day) < (m, d))
    except Exception:
        return None


# ── Internal helpers ──────────────────────────────────────────────────────────

async def _load_lots(session: AsyncSession, brain: dict, *, today: date) -> list[dict]:
    """`today` is the firm's date: days held and the wash-sale window are counted on its calendar."""
    account_ids = [uuid.UUID(a["id"]) for a in brain.get("accounts", [])]
    if not account_ids:
        return []

    account_map = {a["id"]: a for a in brain.get("accounts", [])}
    mandate_map = {m["id"]: m for m in brain.get("mandates", [])}

    holdings = (
        await session.execute(select(Holding).where(Holding.account_id.in_(account_ids)))
    ).scalars().all()
    if not holdings:
        return []

    holding_ids = [h.id for h in holdings]
    holding_map = {h.id: h for h in holdings}

    lots = (
        await session.execute(select(TaxLot).where(TaxLot.holding_id.in_(holding_ids)))
    ).scalars().all()

    instrument_ids = list({h.instrument_id for h in holdings})
    instruments = (
        await session.execute(select(Instrument).where(Instrument.id.in_(instrument_ids)))
    ).scalars().all()
    instrument_map = {i.id: i for i in instruments}

    holding_unit_price: dict[uuid.UUID, float] = {}
    for h in holdings:
        qty = float(h.quantity or 0)
        mv = float(h.market_value or 0)
        if qty > 0:
            holding_unit_price[h.id] = mv / qty

    # The household wash-sale calendar (L200-4 §7.2): which recent purchases, in which
    # account, of which instrument — not just whether "some" recent purchase exists.
    # Anywhere in the household, per the module: a spouse's account or an IRA repurchasing
    # the same security is exactly the case a single-account check misses.
    recent_purchases: dict[uuid.UUID, list[dict]] = {}
    for lot in lots:
        days_held = (today - lot.acquired_on).days
        if days_held <= _WASH_SALE_WINDOW:
            h = holding_map.get(lot.holding_id)
            if not h:
                continue
            acc = account_map.get(str(h.account_id)) or {}
            recent_purchases.setdefault(h.instrument_id, []).append({
                "lot_id": str(lot.id), "account_name": acc.get("name", ""),
                "acquired_on": lot.acquired_on.isoformat(), "quantity": float(lot.quantity),
                "days_ago": days_held,
            })

    result = []
    for lot in lots:
        h = holding_map.get(lot.holding_id)
        if not h:
            continue
        inst = instrument_map.get(h.instrument_id)
        current_price = holding_unit_price.get(h.id, float(lot.cost_per_unit))
        acc = account_map.get(str(h.account_id)) or {}
        mandate_id = acc.get("mandate_id")
        mandate = mandate_map.get(mandate_id) or {} if mandate_id else {}
        days_held = (today - lot.acquired_on).days
        qty = float(lot.quantity)
        cost_per_unit = float(lot.cost_per_unit)
        # IRC §1091 disallows a LOSS repurchased within the window — a gain lot has no
        # wash-sale consequence at all, however recently the instrument was rebought.
        is_loss_lot = current_price < cost_per_unit
        # A lot's own acquisition never counts as a conflict with itself; excluded by
        # construction since a flagged (old) lot's days_held always exceeds the window,
        # while `recent_purchases` only holds lots within it.
        conflicts = recent_purchases.get(h.instrument_id, []) if is_loss_lot and days_held > _WASH_SALE_WINDOW else []
        disallowed_loss = round(qty * (cost_per_unit - current_price), 2) if conflicts else 0.0

        result.append({
            "lot_id": str(lot.id),
            "account_id": str(h.account_id),
            "account_name": acc.get("name", ""),
            "mandate_id": mandate_id,
            "mandate_name": mandate.get("name", ""),
            "symbol": inst.symbol if inst else "",
            "instrument_name": inst.name if inst else "",
            "quantity": qty,
            "cost_per_unit": cost_per_unit,
            "current_price": current_price,
            "acquired_on": lot.acquired_on.isoformat(),
            "holding_days": days_held,
            "wash_sale_risk": bool(conflicts),
            "wash_sale_disallowed_loss": disallowed_loss,
            "wash_sale_conflicts": conflicts,
        })
    return result


async def household_wash_sale_calendar(
    session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID
) -> dict | None:
    """Just the wash-sale calendar — the lots a loss-harvest would disallow right now,
    and which account's recent purchase is the reason — without running the full
    jurisdiction-dispatched tax report. Household-wide by construction: `_load_lots`
    walks every account under every mandate under every person/entity in the household."""
    brain = await household_brain(session, household_id, firm_id=firm_id)
    if not brain:
        return None

    # IRC §1091 binds a household taxed in the US and nobody else (aurea_core/wash_sale.applies), read as the
    # rebalancer reads it: the household's own jurisdiction, else the firm's. Anyone else has no calendar (B-18).
    from app.aurea_core import wash_sale

    firm = await session.get(Firm, firm_id)
    jurisdiction = markets.code((brain["household"].get("values") or {}).get("jurisdiction") or (firm.jurisdiction if firm else None))
    if not wash_sale.applies(jurisdiction):
        return {
            "household_id": str(household_id),
            "household_name": brain["household"]["name"],
            "jurisdiction": jurisdiction,
            "applies": False,
            "lots_checked": 0,
            "violations": [],
            "total_disallowed_loss": 0,
        }

    lots = await _load_lots(session, brain, today=firm_time.today(firm))
    flagged = [l for l in lots if l["wash_sale_risk"]]

    return {
        "household_id": str(household_id),
        "household_name": brain["household"]["name"],
        "jurisdiction": jurisdiction,
        "applies": True,
        "lots_checked": len(lots),
        "violations": sorted(flagged, key=lambda l: -l["wash_sale_disallowed_loss"]),
        "total_disallowed_loss": round(sum(l["wash_sale_disallowed_loss"] for l in flagged), 2),
    }


# ════════════════════════════════════════════════════════════════════════════════
# NZ MODULES
# ════════════════════════════════════════════════════════════════════════════════
# Put right on 26 Dec 2026 against the sources read for the market alignment (reports/NZ; B-700 to B-718). What this
# report leaves out is nz_tax_inputs.NOT_MODELLED and travels with it. Every figure is an estimate.

def _scan_loss_harvest_nz(lots: list[dict]) -> dict:
    """Lots standing below cost, as a count and a total, and nothing else. A loss on shares held on capital account is
    not deductible (Inland Revenue IS 24/10), so selling one saves no tax: no harvest is offered and no saving is shown
    (B-703). It showed 28% of every loss as a saving. Whether a person's shares are on revenue account is a fact nothing
    here records, so deductibility is "not assessed", never assumed either way."""
    below = [(lot["current_price"] - lot["cost_per_unit"]) * lot["quantity"] for lot in lots
             if lot["current_price"] < lot["cost_per_unit"]]
    return {
        "opportunities": [],
        "count": 0,
        "total_harvestable_loss": 0,
        "unrealised_losses": {"count": len(below), "total": round(sum(below), 2)},
        "deductible": "not_assessed",
        **nz_tax_inputs.LOSS_NOT_DEDUCTIBLE,
    }


def _pie_optimisation(brain: dict, *, today: date | None = None) -> dict:
    """Who holds direct investments on a marginal rate above the top prescribed investor rate, as figures: the two
    rates and the gap in points. A prescribed investor rate is the one a person recorded; with none it reads "not on
    file", and 28% is never put in its place (that is only what a PIE applies when it is given none). No saving is
    worked out: the old "value x 7% x the gap" was no rule, the 7% had no source, and a PIE is taxed on its taxable
    income, not on a portfolio's return (B-717). Nothing here recommends a restructure."""
    persons = brain.get("persons", [])
    mandates = brain.get("mandates", [])
    accounts = brain.get("accounts", [])
    top_pir = max(law_figures.rates("nz_pir_rates", today))

    mandate_value: dict[str, float] = {}
    for acc in accounts:
        mid = acc.get("mandate_id")
        if mid:
            mandate_value[mid] = mandate_value.get(mid, 0) + (acc.get("total_value") or 0)

    flags, people = [], []
    for person in persons:
        tax = (person.get("profile") or {}).get("tax") or {}
        marginal = tax.get("marginal_rate")
        pir = tax.get("pir")
        name = person.get("preferred_name") or person["full_name"]
        people.append({"person_name": name, "pir_pct": round(pir * 100, 1) if pir is not None else None,
                       "pir_on_file": pir is not None})
        # The gap is real only above the cap: a rate at or under 28% has a prescribed investor rate to match it.
        if not marginal or marginal <= top_pir:
            continue
        for m in (m for m in mandates if m.get("person_id") == person["id"]):
            acct_type = (m.get("constraints") or {}).get("account_type", "direct")
            value = mandate_value.get(m["id"], 0)
            if acct_type != "direct" or value <= 0:
                continue
            flags.append({
                "person_name": name,
                "mandate_name": m["name"],
                "current_treatment": "direct",
                "marginal_rate_pct": round(marginal * 100, 1),
                "pir_pct": round(pir * 100, 1) if pir is not None else None,
                "pir_on_file": pir is not None,
                "rate_gap_points": round((marginal - (pir if pir is not None else top_pir)) * 100, 1),
                "gap_measured_against": "recorded PIR" if pir is not None else "the top prescribed investor rate",
                "mandate_value": round(value, 2),
                "estimated_annual_saving": None,
            })

    return {
        "flags": flags,
        "count": len(flags),
        "people": people,
        "total_annual_saving": 0,
        "saving": "not_assessed",
        "saving_reason": "No rule gives a saving from a portfolio's value: a PIE is taxed on its taxable income",
        "law": law_figures.cited(("nz_pir_rates", "nz_pir_default"), today) if today else [],
    }


def _pct_of(rate: float) -> float | int:
    """A rate as a percentage figure: 3.5 stays 3.5 and 4.0 reads 4."""
    pct = round(rate * 100, 2)
    return int(pct) if pct == int(pct) else pct


def _kiwisaver_optimisation(brain: dict, *, today: date) -> dict:
    persons = brain.get("persons", [])
    recommendations = []
    # The member rates in force on the firm's date. 3% left the list on 1 Apr 2026 and exists only as a temporary
    # reduction Inland Revenue grants (B-702); the list here was 3, 4, 6, 8, 10.
    member_rates = law_figures.rates("nz_ks_member_rates", today)
    reduced = law_figures.value("nz_ks_temp_reduction_rate", today)

    for person in persons:
        tax = (person.get("profile") or {}).get("tax") or {}
        marginal = tax.get("marginal_rate")
        current_rate = tax.get("kiwisaver_rate")
        annual_income = tax.get("annual_income")

        if not marginal or not current_rate or not annual_income:
            continue
        employer_rate = tax.get("employer_contribution_rate")
        eligible = annual_income <= _GOVT_TOPUP_INCOME_LIMIT

        def govt_for(own: float) -> float:
            return min(_GOVT_TOPUP_MAX, own * _GOVT_TOPUP_RATE) if eligible else 0.0

        rate_analysis = []
        for rate in member_rates:
            own = annual_income * rate
            govt = govt_for(own)
            emp = annual_income * employer_rate if employer_rate is not None else None
            rate_analysis.append({
                "rate_pct": _pct_of(rate),
                "own_contribution": round(own, 2),
                "employer_match": round(emp, 2) if emp is not None else None,
                "govt_topup": round(govt, 2),
                "net_annual_benefit": round(govt + (emp or 0), 2),
            })

        # The lowest rate that captures the most government contribution: the employer's share is the same at every rate.
        best = max(rate_analysis, key=lambda x: (x["govt_topup"], -x["rate_pct"]))
        current_own = annual_income * current_rate
        current_govt = govt_for(current_own)
        if current_rate in member_rates:
            status = "in_force"
        elif current_rate == reduced:
            status = "temporary_reduction_recorded" if tax.get("kiwisaver_temporary_reduction") else "temporary_reduction_only"
        else:
            status = "not_a_member_rate"
        captures = current_govt >= best["govt_topup"]

        recommendations.append({
            "person_name": person.get("preferred_name") or person["full_name"],
            "annual_income": annual_income,
            "current_rate_pct": _pct_of(current_rate),
            "current_rate_status": status,
            "recommended_rate_pct": _pct_of(current_rate) if captures and status != "not_a_member_rate" else best["rate_pct"],
            "current_govt_topup": round(current_govt, 2),
            "max_govt_topup": _GOVT_TOPUP_MAX if eligible else 0,
            "govt_topup_eligible": eligible,
            "employer_rate_pct": round(employer_rate * 100, 2) if employer_rate is not None else None,
            "employer_match_annual": round(annual_income * employer_rate, 2) if employer_rate is not None else None,
            "rate_analysis": rate_analysis,
            "law": law_figures.cited(("nz_ks_govt_rate", "nz_ks_govt_max", "nz_ks_govt_income_limit", "nz_ks_member_rates",
                                      "nz_ks_default_rate", "nz_ks_temp_reduction_rate"), today),
            "not_on_file": [] if employer_rate is not None else ["employer contribution rate"],
            "action": (
                "KiwiSaver rate captures the government contribution." if captures else
                f"At {_pct_of(current_rate)}% the member's own contributions do not reach the full government contribution of "
                f"${_GOVT_TOPUP_MAX:,.2f}/yr; {best['rate_pct']}% is the lowest member rate that does."
            ),
        })

    return {"recommendations": recommendations, "count": len(recommendations)}


def _bright_line_check(brain: dict, *, today: date) -> dict:
    """Each property against the bright-line test as it stands: one 2-year period for all residential land, from the
    day the title was registered to the day a sale agreement is entered into (Inland Revenue IR1229). So a property
    whose title was registered less than two years before the firm's today is inside the period, and one registered
    earlier is outside it.

    It used to read the other way round, flagging a property past its period as "still within" and skipping one inside
    it, on "2 years for the first property, 10 for any other", which has not been the law since 1 July 2024 (B-700,
    B-701). A date on file that is not known to be the registration date (`acquired_on`) is not assessed: an agreement
    date can be months before registration, and the difference decides the answer. The main home exclusion is a fact a
    person records, never assumed. Outside the period does not mean a sale is untaxed: the other land rules are named
    in NOT_MODELLED."""
    years = int(law_figures.value("nz_bright_line_years", today))
    rows = []
    for person in brain.get("persons", []):
        properties = (person.get("profile") or {}).get("properties") or []
        for idx, prop in enumerate(properties):
            row = {
                "person_name": person.get("preferred_name") or person["full_name"],
                "property_address": prop.get("address", f"Property {idx + 1}"),
                "property_value": prop.get("value"),
                "acquired_on": prop.get("acquired_on"),
                "title_registered_on": prop.get("title_registered_on"),
                "test_years": years,
                "main_home": "recorded" if prop.get("main_home") is True else "recorded as not" if prop.get("main_home") is False else "not on file",
                "period_ends_on": None, "days_since_registration": None, "days_until_period_ends": None,
            }
            try:
                registered = date.fromisoformat(prop["title_registered_on"]) if prop.get("title_registered_on") else None
            except ValueError:
                registered = None
            if registered is None:
                rows.append({**row, "status": "not_assessed", "reason": "title registration date not on file"})
                continue
            try:
                ends = registered.replace(year=registered.year + years)
            except ValueError:      # 29 February
                ends = registered.replace(year=registered.year + years, day=28)
            row.update({"period_ends_on": ends.isoformat(), "days_since_registration": (today - registered).days,
                        "days_until_period_ends": max(0, (ends - today).days)})
            if today >= ends:
                row["status"] = "outside"
            elif prop.get("main_home") is True:
                row["status"] = "main_home_recorded"
            else:
                row["status"] = "within"
            rows.append(row)

    flags = sorted((r for r in rows if r["status"] == "within"), key=lambda r: r["days_until_period_ends"])
    return {
        "flags": flags, "count": len(flags), "properties": rows,
        "not_assessed": sum(1 for r in rows if r["status"] == "not_assessed"),
        "outside": sum(1 for r in rows if r["status"] == "outside"),
        "main_home_recorded": sum(1 for r in rows if r["status"] == "main_home_recorded"),
        "law": law_figures.cited(("nz_bright_line_years", "nz_bright_line_start", "nz_bright_line_main_home_share"), today),
    }


def _withdrawal_sequencing_nz(brain: dict, *, today: date | None = None) -> dict:
    mandates = brain.get("mandates", [])
    accounts = brain.get("accounts", [])

    mandate_value: dict[str, float] = {}
    for acc in accounts:
        mid = acc.get("mandate_id")
        if mid:
            mandate_value[mid] = mandate_value.get(mid, 0) + (acc.get("total_value") or 0)

    sequences = []
    for m in mandates:
        constraints = m.get("constraints") or {}
        acct_type = constraints.get("account_type", "direct")
        value = mandate_value.get(m["id"], 0)

        if acct_type == "kiwisaver":
            priority, label = 4, "4 — Draw last"
            # It said "locked until 65". 65 is the NZ Super age, and savings can come out earlier on stated grounds (B-718).
            rationale = "KiwiSaver: available at the NZ Super age (65), and earlier only on the grounds listed."
        elif acct_type == "pie":
            priority, label = 3, "3 — Third"
            rationale = "PIE fund: taxed inside the fund at the investor's prescribed investor rate."
        elif m.get("mandate_type") in ("advisory", "execution_only"):
            priority, label = 1, "1 — Draw first"
            rationale = "Direct holdings: no lock-in."
        else:
            priority, label = 2, "2 — Second"
            rationale = "Discretionary: after direct advisory holdings, before a PIE or KiwiSaver."

        sequences.append({
            "mandate_name": m["name"], "mandate_type": m.get("mandate_type"),
            "account_type": acct_type, "value": round(value, 2),
            "withdrawal_priority": priority, "priority_label": label, "rationale": rationale,
        })

    sequences.sort(key=lambda x: x["withdrawal_priority"])
    return {
        "sequences": sequences, "count": len(sequences),
        "basis": "assumed",
        "kiwisaver_early_access": nz_tax_inputs.early_access(today),
        "kiwisaver_access_source": nz_tax_inputs.KIWISAVER_ACCESS_SOURCE,
        "guidance": (
            "An assumed order, not a rule: what can be reached first, KiwiSaver last because of when it can be withdrawn. "
            "Tax on each draw is not modelled."
        ),
    }


def _nz_tax_report(brain: dict, lots: list[dict], *, today: date) -> dict:
    loss_harvest = _scan_loss_harvest_nz(lots)
    pie_opt = _pie_optimisation(brain, today=today)
    ks_opt = _kiwisaver_optimisation(brain, today=today)
    bright = _bright_line_check(brain, today=today)
    withdrawal = _withdrawal_sequencing_nz(brain, today=today)

    return {
        "jurisdiction": "NZ",
        "currency": "NZD",
        "loss_harvest": loss_harvest,
        "pie_optimisation": pie_opt,
        "kiwisaver": ks_opt,
        "bright_line": bright,
        "withdrawal_sequencing": withdrawal,
        "not_modelled": nz_tax_inputs.NOT_MODELLED,
        "estimate_only": True,
        "summary": {
            "total_flags": pie_opt["count"] + ks_opt["count"] + bright["count"],
            # Kept at nought for whoever reads the keys: no harvest is offered and no saving is worked out for a New
            # Zealand taxpayer (B-703, B-717). `loss_saving` and `pie_saving` say why, so nought is not read as a finding.
            "harvestable_loss": 0,
            "estimated_tax_saving": 0,
            "annual_pie_saving": 0,
            "loss_saving": "not_assessed",
            "pie_saving": "not_assessed",
            "lots_below_cost": loss_harvest["unrealised_losses"]["count"],
            "bright_line_flags": bright["count"],
            "bright_line_not_assessed": bright["not_assessed"],
        },
    }


# ════════════════════════════════════════════════════════════════════════════════
# US MODULES
# ════════════════════════════════════════════════════════════════════════════════

def _us_marginal(brain: dict, person: dict) -> float:
    """A person's marginal rate: the one read off their standing return (B-183), else their profile's, else the top."""
    from app.aurea_core import tax_returns

    ret = tax_returns.covering(brain, person["id"])
    if ret and ret.get("marginal_rate") is not None:
        return float(ret["marginal_rate"])
    return float(((person.get("profile") or {}).get("tax") or {}).get("marginal_rate", 0.37))


def _us_carryforwards(brain: dict) -> dict:
    """Capital losses carried forward on the standing returns (B-183): they offset gains before any harvest does."""
    rows = [{"tax_year": r["tax_year"], "people": r["people"], "amount": c["amount"], "document": r["document"]}
            for r in (brain.get("tax_returns") or []) for c in r.get("carryforwards") or [] if c["kind"] == "capital_loss"]
    return {"capital_loss": round(sum(x["amount"] for x in rows), 2), "on_returns": rows,
            "basis": "returns_on_file" if brain.get("tax_returns") else "no_return_on_file"}


def _us_cgt_analysis(lots: list[dict], brain: dict) -> dict:
    """CGT classification, NIIT threshold alerts, and wash-sale warnings."""
    persons = brain.get("persons", [])
    adults = [p for p in persons if not p.get("is_next_gen")]
    married = len(adults) >= 2
    niit_threshold = _US_NIIT_THRESHOLD_MFJ if married else _US_NIIT_THRESHOLD_SINGLE

    short_term_gains, short_term_losses = [], []
    long_term_gains, long_term_losses = [], []

    for lot in lots:
        gain = (lot["current_price"] - lot["cost_per_unit"]) * lot["quantity"]
        entry = {**lot, "unrealised_gain": round(gain, 2)}
        if lot["holding_days"] < 366:
            (short_term_gains if gain > 500 else short_term_losses if gain < -1_000 else []).append(entry)
        else:
            (long_term_gains if gain > 500 else long_term_losses if gain < -1_000 else []).append(entry)

    total_st_gains = sum(l["unrealised_gain"] for l in short_term_gains)
    total_lt_gains = sum(l["unrealised_gain"] for l in long_term_gains)
    total_harvestable = abs(sum(l["unrealised_gain"] for l in short_term_losses + long_term_losses))

    incomes = [p.get("profile", {}).get("tax", {}).get("annual_income", 0) or 0 for p in adults]
    total_income = sum(incomes)
    niit_exposed = total_income > niit_threshold

    # Estimated tax saving: converting ST → LT (assuming 22% vs 15% rate)
    potential_rate_saving = total_st_gains * 0.07  # 22% ordinary vs 15% LTCG

    return {
        "short_term_gains": sorted(short_term_gains, key=lambda x: -x["unrealised_gain"])[:8],
        "long_term_gains": sorted(long_term_gains, key=lambda x: -x["unrealised_gain"])[:8],
        "loss_lots": sorted(short_term_losses + long_term_losses, key=lambda x: x["unrealised_gain"])[:8],
        "total_short_term_gains": round(total_st_gains, 2),
        "total_long_term_gains": round(total_lt_gains, 2),
        "total_harvestable_losses": round(total_harvestable, 2),
        "married": married,
        "niit_threshold": niit_threshold,
        "estimated_income": total_income,
        "niit_exposed": niit_exposed,
        "niit_additional_tax": round(total_lt_gains * _US_NIIT_RATE, 2) if niit_exposed else 0,
        "potential_st_to_lt_saving": round(potential_rate_saving, 2),
        "wash_sale_violations": [l for l in lots if l.get("wash_sale_risk")],
        "st_conversion_action": (
            f"${total_st_gains:,.0f} in short-term gains will be taxed at ordinary income rates. "
            "Holding these positions for 12+ months converts them to long-term capital gains "
            f"(15–20% vs up to {_us_marginal(brain, adults[0])*100:.0f}% ordinary). "
            f"Potential saving: ~${potential_rate_saving:,.0f}."
        ) if total_st_gains > 10_000 else None,
        "niit_action": (
            f"Income of ${total_income:,.0f} exceeds the ${niit_threshold:,} NIIT threshold. "
            f"Net investment income will incur an additional 3.8% NIIT. "
            "Consider tax-loss harvesting or deferring income to reduce exposure."
        ) if niit_exposed else None,
    }


def _us_rmd_planning(brain: dict, *, today: date) -> dict:
    """RMDs for the owners who reach their start age this year, and the years to go for those 65 and over. The
    divisor and the start age are the law's (aurea_core/rmd.py, B-170); the balance is the IRA value on the person's
    profile, which is not a 31 December value, and says so. The account card reads each IRA's own year-end value."""
    from app.aurea_core import rmd as rmd_rule

    persons = brain.get("persons", [])
    alerts = []

    for person in persons:
        if person.get("is_next_gen"):
            continue
        tax = (person.get("profile") or {}).get("tax") or {}
        ira = tax.get("ira_value", 0) or 0
        roth = tax.get("roth_value", 0) or 0
        if not ira or not person.get("date_of_birth"):
            continue
        try:
            dob = date.fromisoformat(str(person["date_of_birth"])[:10])
        except ValueError:
            continue

        age = rmd_rule.age_in_year(dob, today.year)   # the age reached this year, which the table is read at
        start = rmd_rule.start_age(dob)
        name = person.get("preferred_name") or person["full_name"]

        if age >= start:
            factor = rmd_rule.divisor(age)
            rmd_amount = ira / factor
            alerts.append({
                "person_name": name, "age": age, "starts_at_age": start,
                "ira_balance": ira, "roth_balance": roth, "balance_source": "profile",
                "rmd_required": True,
                "estimated_rmd": round(rmd_amount, 2),
                "life_expectancy_factor": factor,
                "severity": "high",
                "action": (
                    f"RMD required this year: about ${rmd_amount:,.0f} by 31 December "
                    f"(IRA balance on file ${ira:,.0f}, divisor {factor} at age {age}). "
                    "A missed RMD carries a 25% excise tax, 10% if corrected within two years (SECURE 2.0)."
                ),
            })
        elif age >= 65:
            years_to_rmd = start - age
            alerts.append({
                "person_name": name, "age": age, "starts_at_age": start,
                "ira_balance": ira, "roth_balance": roth, "balance_source": "profile",
                "rmd_required": False,
                "years_to_rmd": years_to_rmd,
                "severity": "medium",
                "action": f"RMDs start in the year {name} reaches {start} ({years_to_rmd} year(s) away). IRA balance on file ${ira:,.0f}.",
            })

    return {
        "alerts": alerts, "count": len(alerts),
        "rmd_active": sum(1 for a in alerts if a.get("rmd_required")),
        "total_rmd_this_year": round(sum(a.get("estimated_rmd", 0) for a in alerts if a.get("rmd_required")), 2),
        "law": rmd_rule.law(),
        "not_modelled": rmd_rule.NOT_MODELLED,
        "guidance": (
            "RMDs start in the year an owner reaches 73 if born 1951 to 1959, or 75 if born 1960 or later (SECURE 2.0). "
            "Roth IRAs have no lifetime RMD. The RMDs of several IRAs may be totalled and taken from any of them. "
            "Figures here use the IRA value on the profile; each account's card uses its value at 31 December."
        ),
    }


def _us_gift_tracker(brain: dict, *, today: date) -> dict:
    """Annual gift exclusion utilisation and 529 superfunding opportunity."""
    annual = law_figures.value("us_annual_gift_exclusion", today)
    persons = brain.get("persons", [])
    adults = [p for p in persons if not p.get("is_next_gen")]
    heirs = [p for p in persons if p.get("is_next_gen")]
    married = len(adults) >= 2

    # The recipients are the next generation on file. Anyone outside the household is not on file and is not
    # counted: it used to assume four (B-120).
    total_recipients = len(heirs)
    max_annual = len(adults) * total_recipients * annual

    # The federal exclusion in force, from aurea_core/law_figures.py (P.L. 119-21), not a "post-sunset" guess.
    exemption = law_figures.value("us_basic_exclusion", today) * (2 if married else 1)
    totals = brain.get("totals", {})
    gross_estate = totals.get("total_value", 0) or 0
    estate_exposed = gross_estate > exemption

    superfunding = None
    if heirs:
        superfunding = {
            "available": True,
            "max_per_recipient": annual * 5,
            "max_total": annual * 5 * (2 if married else 1) * len(heirs),
            "action": (
                f"529 superfunding: up to ${annual * 5:,.0f}/beneficiary "
                + (f"(${annual * 10:,.0f} with gift-splitting for a married couple) " if married else "")
                + "removes the full amount from the taxable estate immediately while treating it as 5 years of annual exclusion gifts."
            ),
        }

    return {
        "annual_exclusion_per_donor": annual,
        "donors": len(adults),
        "married": married,
        "gift_splitting_available": married,
        "effective_annual_per_recipient": annual * (2 if married else 1),
        "max_annual_exclusion_gifts": round(max_annual, 0),
        "recipients_on_file": total_recipients,
        "not_on_file": ["recipients outside the household"],
        "estate_exclusion": exemption,
        "estate_exposed": estate_exposed,
        "law": law_figures.cited(("us_annual_gift_exclusion", "us_basic_exclusion"), today),
        "529_superfunding": superfunding,
        "action": (
            f"Annual exclusion: each donor may give ${annual:,.0f}/recipient tax-free. "
            + (f"With gift-splitting, a married couple can give ${annual * 2:,.0f}/recipient: "
               f"${max_annual:,.0f} across the {total_recipients} next-generation member(s) on file this year." if married else "")
            + (" Gifting reduces an estate above the federal exclusion." if estate_exposed else "")
        ),
        "qualified_exclusions": {
            "tuition": "Direct payment to educational institutions: unlimited, not a taxable gift.",
            "medical": "Direct payment to medical providers: unlimited, not a taxable gift.",
        },
    }


_FILING_LABEL = {"married_filing_jointly": "married filing jointly", "single": "single"}
_BRACKETS_FOR = {"married_filing_jointly": "us_brackets_mfj", "single": "us_brackets_single"}


def _us_roth_conversion(brain: dict, *, today: date) -> dict:
    """Room for a Roth conversion, laid out and not recommended (B-171, L200-2 §5.3).

    Taxable income is counted once per return: a couple filing jointly has one return and one bracket, so its room is
    the couple's. Where a filed return is on file (B-183, `brain["tax_returns"]`, recorded from the document), its
    filing status, taxable income and each person's Form 8606 basis are read, and the return's year is named: last
    year's income against this year's brackets is a starting point, and says so. Without one, the filing status is the
    one recorded on a profile or the household, else assumed from the adults, and the income is the profiles'
    `annual_income`, which is not a return's taxable income, and says so. The brackets are the tax year the firm's
    `today` falls in; a year with none on file is not assessed."""
    from app.aurea_core import tax_returns

    persons = brain.get("persons", [])
    # A person with no id (a brain built by hand) still has a place on a return.
    adults = [{**p, "id": p.get("id") or f"_{i}"} for i, p in enumerate(persons) if not p.get("is_next_gen")]
    by_id = {p["id"]: p for p in adults}
    tax_of = lambda p: (p.get("profile") or {}).get("tax") or {}  # noqa: E731
    label_of = lambda f: tax_returns.FILING_STATUSES.get(f, f)  # noqa: E731
    filed = sorted((r for r in (brain.get("tax_returns") or []) if any(i in by_id for i in r["person_ids"])),
                   key=lambda r: -r["tax_year"])
    recorded = (((brain.get("household") or {}).get("values") or {}).get("filing_status")
                or next((tax_of(p).get("filing_status") for p in adults if tax_of(p).get("filing_status")), None))
    filing = filed[0]["filing_status"] if filed else (recorded or ("married_filing_jointly" if len(adults) >= 2 else "single"))

    # Each return: a filed one, for the people on it; the adults on none are grouped as their filing status says.
    groups: list[tuple[list[dict], dict | None]] = []
    covered: set[str] = set()
    for r in filed:
        ids = [i for i in r["person_ids"] if i in by_id]
        if ids and not covered & set(ids):
            groups.append(([by_id[i] for i in ids], r))
            covered |= set(ids)
    rest = [p for p in adults if p["id"] not in covered]
    rest_filing = recorded or ("married_filing_jointly" if len(rest) >= 2 else "single")
    if rest:
        groups += [(rest, None)] if rest_filing == "married_filing_jointly" and len(rest) >= 2 else [([p], None) for p in rest]

    assumed = {}
    if any(r is None for _, r in groups):
        if not recorded:
            assumed["filing_status"] = (f"{label_of(rest_filing)}, from the {len(rest)} adult(s) on file with no return; "
                                        "no filing status is recorded")
        assumed["taxable_income"] = "the annual income on each profile, for the adults with no return on file"
    base = {"tax_year": today.year, "filing_status": filing, "filing_status_recorded": bool(filed or recorded),
            "assumed": assumed, "returns_on_file": [{"tax_year": r["tax_year"], "people": r["people"],
                                                     "filing_status": r["filing_status"], "document": r["document"]} for r in filed],
            "total_ira_balance": round(sum(tax_of(p).get("ira_value", 0) or 0 for p in adults), 2)}

    def not_assessed(reason: str) -> dict:
        return {**base, "status": "not_assessed", "reason": reason, "candidates": [], "count": 0, "law": [],
                "guidance": reason}

    candidates, keys, skipped = [], set(), []
    for people, ret in groups:
        status = ret["filing_status"] if ret else ("married_filing_jointly" if len(people) > 1 else
                                                    (rest_filing if rest_filing != "married_filing_jointly" else "single"))
        ira = sum(tax_of(p).get("ira_value", 0) or 0 for p in people)
        if not ira:
            continue
        names = [p.get("preferred_name") or p["full_name"] for p in people]
        bracket_key = _BRACKETS_FOR.get(status)
        if bracket_key is None or law_figures.get(bracket_key, today).status(today) != "in_force":
            skipped.append(f"{' & '.join(names)}: no {label_of(status)} brackets are on file for {today.year}")
            continue
        keys.add(bracket_key)
        brackets = law_figures.bands(bracket_key, today)
        roth = sum(tax_of(p).get("roth_value", 0) or 0 for p in people)
        income = float(ret["taxable_income"]) if ret else sum(tax_of(p).get("annual_income", 0) or 0 for p in people)
        basis = sum(float((ret or {}).get("basis_8606", {}).get(p["id"]) or 0) for p in people) if ret else None
        label = f"Joint return: {' & '.join(names)}" if len(people) > 1 else names[0]
        top, rate = next((bound, r) for bound, r in brackets if income < bound)
        room = 0.0 if top == float("inf") else top - income
        # Pro-rata (Form 8606): with nondeductible basis on file, only the rest of a conversion is taxed. The IRA here is
        # the balance on file; every traditional, SEP and SIMPLE IRA the person holds counts in the law's sum.
        share = round(max(0.0, 1 - basis / ira), 4) if basis else None
        where = f"on the {ret['tax_year']} return" if ret else "on file (no return on file)"
        candidates.append({
            "person_name": label, "people": names, "filing_status": status,
            "ira_balance": ira, "roth_balance": roth,
            "taxable_income": income, "income_source": "return" if ret else "profile",
            "return_year": ret["tax_year"] if ret else None, "return_document": ret["document"] if ret else None,
            "basis_8606": basis, "taxable_share": share,
            "marginal_rate_pct": round(rate * 100, 1),
            "bracket_top": None if top == float("inf") else top,
            "room_to_bracket_top": round(room, 2),
            "in_low_bracket": rate <= 0.24,
            "action": (
                f"Taxable income {where} of ${income:,.0f} sits in the {rate * 100:.0f}% bracket for {today.year}"
                + (f", ${room:,.0f} below its top of ${top:,.0f}. Income converted within that room is taxed at {rate * 100:.0f}%."
                   if top != float("inf") else ", the top bracket.")
                + (f" With ${basis:,.0f} of Form 8606 basis, {share:.0%} of a conversion is taxable." if share is not None else "")
                + (f" The {ret['tax_year']} return's income is read against {today.year}'s brackets." if ret and ret["tax_year"] != today.year else "")
            ),
        })

    if not candidates and skipped:
        return not_assessed("; ".join(skipped) + ".")
    return {
        **base, "status": "assessed", "candidates": candidates, "count": len(candidates), "not_assessed": skipped,
        "guidance": (
            f"Each row is one return for {today.year}'s brackets: its taxable income, the bracket its last dollar falls in "
            "and the room to that bracket's top. A conversion is ordinary income that year. This lays the room out; whether "
            "to convert is the client's decision with their adviser."
        ),
        "law": law_figures.cited(tuple(sorted(keys)), today),
    }


def _us_withdrawal_seq(brain: dict, window: dict | None = None) -> dict:
    """Where the money is, and the order to draw it. With the Roth window worked (B-190), the order is each year's
    bracket room: a traditional draw inside the room is taxed at that bracket's rate, and the rest of the year's draw is
    laid out beside it, so the fixed taxable-traditional-Roth rule is not used. Without it the usual order stands, and
    says why."""
    mandates = brain.get("mandates", [])
    accounts = brain.get("accounts", [])
    persons = brain.get("persons", [])

    mandate_value: dict[str, float] = {}
    for acc in accounts:
        mid = acc.get("mandate_id")
        if mid:
            mandate_value[mid] = mandate_value.get(mid, 0) + (acc.get("total_value") or 0)

    sequences = []
    for m in mandates:
        constraints = m.get("constraints") or {}
        acct_type = constraints.get("account_type", "direct")
        value = mandate_value.get(m["id"], 0)

        if acct_type == "roth":
            priority, label = 4, "4 — Draw last"
            rationale = "Roth IRA/401(k): no RMDs, tax-free growth and withdrawals. Preserve to maximise tax-free compound growth and pass to heirs income-tax-free."
        elif acct_type in ("ira", "401k", "traditional"):
            priority, label = 3, "3 — Third"
            rationale = "Traditional IRA/401(k): tax-deferred, subject to RMDs from age 73. Draw after taxable to reduce future RMD burden."
        elif m.get("mandate_type") in ("advisory", "execution_only"):
            priority, label = 1, "1 — Draw first"
            rationale = "Taxable brokerage: draw first. Use losses to offset gains, manage short vs long-term classification, and benefit from step-up in basis at death."
        else:
            priority, label = 2, "2 — Second"
            rationale = "Discretionary taxable: draw before retirement accounts to defer tax-deferred and tax-free growth."

        sequences.append({
            "mandate_name": m["name"], "mandate_type": m.get("mandate_type"),
            "account_type": acct_type, "value": round(value, 2),
            "withdrawal_priority": priority, "priority_label": label, "rationale": rationale,
        })

    # Include retirement accounts not in mandate system
    for person in [p for p in persons if not p.get("is_next_gen")]:
        tax = (person.get("profile") or {}).get("tax") or {}
        name = person.get("preferred_name") or person["full_name"]
        ira = tax.get("ira_value", 0) or 0
        roth = tax.get("roth_value", 0) or 0
        if ira > 0:
            sequences.append({
                "mandate_name": f"{name} — Traditional IRA", "mandate_type": "retirement",
                "account_type": "ira", "value": ira,
                "withdrawal_priority": 3, "priority_label": "3 — Third",
                "rationale": "Traditional IRA: RMDs required from 73. Draw after taxable accounts to delay and minimise RMD impact.",
            })
        if roth > 0:
            sequences.append({
                "mandate_name": f"{name} — Roth IRA", "mandate_type": "retirement",
                "account_type": "roth", "value": roth,
                "withdrawal_priority": 4, "priority_label": "4 — Draw last",
                "rationale": "Roth IRA: no RMDs, permanent tax-free status. The longest-duration tax-advantaged asset — let it compound.",
            })

    sequences.sort(key=lambda x: x["withdrawal_priority"])
    if window and window.get("status") == "assessed":
        role = {"ira": (1, "traditional · inside each year's room"), "401k": (1, "traditional · inside each year's room"),
                "traditional": (1, "traditional · inside each year's room"), "roth": (3, "Roth · no RMD, tax-free")}
        for s in sequences:
            s["withdrawal_priority"], s["priority_label"] = role.get(s["account_type"], (2, "taxable · beyond the room"))
            s["rationale"] = None
        sequences.sort(key=lambda x: x["withdrawal_priority"])
        by_year = [{"year": y["year"], "draw": y["draw"], "bracket": y["bracket"],
                    "room": (y["room_in_bracket"] or {}).get("room"), "within_room": y["draw_within_room"],
                    "beyond_room": y["draw_beyond_room"]} for y in window["years"]]
        return {
            "sequences": sequences, "count": len(sequences), "basis": "room_each_year", "by_year": by_year,
            "money_basis": "today", "decides": window["decides"],
            "guidance": (
                "Each year a traditional draw inside the bracket's room is taxed at that bracket's rate; the rest of the "
                "year's draw is laid out beside it, from taxable money or above the room. The room is the Roth window's, "
                "year by year in today's money. This lays the order out; which account to draw from is the client's."
            ),
        }
    return {
        "basis": "usual_order",
        "not_by_year": (window or {}).get("reason") if window else None,
        "sequences": sequences, "count": len(sequences),
        "guidance": (
            "US optimal withdrawal order: (1) taxable accounts — use annual CGT exempt amounts and loss-harvesting; "
            "(2) Traditional IRA/401(k) — defer to manage RMD timing; (3) Roth — maximise tax-free compound growth. "
            "The Roth conversion rows lay out the room in each year's bracket."
        ),
    }


def _us_tax_report(brain: dict, lots: list[dict], *, today: date, window: dict | None = None) -> dict:
    cgt = _us_cgt_analysis(lots, brain)
    rmd = _us_rmd_planning(brain, today=today)
    gift = _us_gift_tracker(brain, today=today)
    roth = _us_roth_conversion(brain, today=today)
    withdrawal = _us_withdrawal_seq(brain, window)

    total_flags = (
        (1 if cgt["total_short_term_gains"] > 10_000 else 0)
        + (1 if cgt["niit_exposed"] else 0)
        + len(cgt["wash_sale_violations"])
        + rmd["rmd_active"]
        + sum(1 for c in roth["candidates"] if c["in_low_bracket"] and c["room_to_bracket_top"] > 0)
    )

    return {
        "jurisdiction": "US",
        "currency": "USD",
        "cgt_analysis": cgt,
        "rmd_planning": rmd,
        "gift_tracker": gift,
        "roth_conversion": roth,
        "withdrawal_sequencing": withdrawal,
        # The Roth window year by year, from retirement to the first RMD (B-190), when the caller asked for it.
        "roth_window": window,
        # The returns a person recorded from the documents, and what they carry forward (B-183).
        "returns_on_file": [{"tax_year": r["tax_year"], "people": r["people"], "filing_status": r["filing_status"],
                             "document": r["document"]} for r in (brain.get("tax_returns") or [])],
        "carryforwards": _us_carryforwards(brain),
        "summary": {
            "total_flags": total_flags,
            "harvestable_loss": cgt["total_harvestable_losses"],
            "estimated_tax_saving": round(
                cgt["potential_st_to_lt_saving"]
                + cgt["total_harvestable_losses"] * 0.20,  # at 20% LTCG rate
                2,
            ),
            "rmd_required": rmd["rmd_active"],
            "roth_opportunity": sum(1 for c in roth["candidates"] if c["in_low_bracket"] and c["room_to_bracket_top"] > 0),
        },
    }


# ════════════════════════════════════════════════════════════════════════════════
# UK MODULES
# ════════════════════════════════════════════════════════════════════════════════

def _uk_cgt_allowance(lots: list[dict], brain: dict) -> dict:
    """CGT annual exempt amount utilisation, gain/loss inventory, and key rate changes."""
    persons = brain.get("persons", [])
    adults = [p for p in persons if not p.get("is_next_gen")]

    gains, losses = [], []
    for lot in lots:
        gain = (lot["current_price"] - lot["cost_per_unit"]) * lot["quantity"]
        entry = {**lot, "unrealised_gain": round(gain, 2)}
        if gain > 500:
            gains.append(entry)
        elif gain < -1_000:
            losses.append(entry)

    total_gains = sum(l["unrealised_gain"] for l in gains)
    total_losses = abs(sum(l["unrealised_gain"] for l in losses))

    total_exempt = _UK_CGT_EXEMPT * len(adults)
    net_gains_after_exempt = max(0, total_gains - total_exempt)
    estimated_cgt = net_gains_after_exempt * _UK_CGT_RATE_HIGHER
    flag = total_gains > total_exempt

    return {
        "annual_exempt_amount": _UK_CGT_EXEMPT,
        "total_exempt_available": total_exempt,
        "total_unrealised_gains": round(total_gains, 2),
        "total_harvestable_losses": round(total_losses, 2),
        "net_taxable_gains": round(net_gains_after_exempt, 2),
        "estimated_cgt_at_higher_rate": round(estimated_cgt, 2),
        "gain_lots": sorted(gains, key=lambda x: -x["unrealised_gain"])[:8],
        "loss_lots": sorted(losses, key=lambda x: x["unrealised_gain"])[:8],
        "flag": flag,
        "action": (
            f"Unrealised gains of £{total_gains:,.0f} exceed the £{total_exempt:,} combined annual "
            f"exempt amount ({len(adults)} × £{_UK_CGT_EXEMPT:,}). "
            + (f"£{total_losses:,.0f} in harvestable losses can offset gains before 5 April. " if total_losses > 500 else "")
            + f"Estimated CGT at higher rate if crystallised: £{estimated_cgt:,.0f}."
        ) if flag else (
            f"Unrealised gains (£{total_gains:,.0f}) are within the £{total_exempt:,} annual exempt amount — no immediate CGT exposure."
        ),
        "key_changes": (
            "Oct 2024 Budget changes: CGT rates on investments raised to 18% (basic) / 24% (higher/additional). "
            f"Annual exempt amount: £3,000 (down from £12,300 in 2022/23). "
            "Consider using the full £3,000/person allowance each tax year — it cannot be carried forward."
        ),
    }


def _uk_isa_allowance(brain: dict) -> dict:
    """ISA allowance utilisation and wrapper strategy."""
    persons = brain.get("persons", [])
    adults = [p for p in persons if not p.get("is_next_gen")]
    under18 = [p for p in persons if p.get("is_next_gen")]

    person_flags = []
    total_isa_value = 0.0

    for person in adults:
        tax = (person.get("profile") or {}).get("tax") or {}
        isa_value = tax.get("isa_value", 0) or 0
        total_isa_value += isa_value
        name = person.get("preferred_name") or person["full_name"]

        person_flags.append({
            "person_name": name,
            "isa_value": isa_value,
            "annual_allowance": _UK_ISA_ALLOWANCE,
            "action": (
                f"{name} holds £{isa_value:,.0f} in ISA. Ensure the £20,000 annual Stocks & Shares ISA "
                "allowance is maximised before 5 April — gains and income inside are tax-free for life."
            ),
        })

    return {
        "annual_allowance": _UK_ISA_ALLOWANCE,
        "persons": person_flags,
        "total_isa_value": round(total_isa_value, 2),
        "junior_isa": {
            "available": len(under18) > 0,
            "allowance": 9_000,
            "beneficiaries": [p.get("preferred_name") or p["full_name"] for p in under18],
        } if under18 else None,
        "guidance": (
            "ISA: up to £20,000/year per adult completely free from CGT, income tax, and dividend tax — forever. "
            "Stocks & Shares ISA is the primary vehicle for long-term investment growth. "
            "Unused annual allowance cannot be carried forward — it is strictly use-it-or-lose-it. "
            "Innovative Finance ISAs and Lifetime ISAs (LISA, up to age 40, up to £4,000/yr) are additional options."
        ),
    }


def _uk_pension_allowance(brain: dict) -> dict:
    """Pension annual allowance, taper for high earners, and carry-forward opportunity."""
    persons = brain.get("persons", [])
    adults = [p for p in persons if not p.get("is_next_gen")]

    person_flags = []
    for person in adults:
        tax = (person.get("profile") or {}).get("tax") or {}
        pension_pot = tax.get("pension_pot", 0) or 0
        income = tax.get("annual_income", 0) or 0
        name = person.get("preferred_name") or person["full_name"]

        if income > _UK_PENSION_TAPER_THRESHOLD:
            taper_reduction = min(_UK_PENSION_AA - _UK_PENSION_MIN_AA, (income - _UK_PENSION_TAPER_THRESHOLD) / 2)
            effective_aa = max(_UK_PENSION_MIN_AA, _UK_PENSION_AA - taper_reduction)
        else:
            effective_aa = _UK_PENSION_AA

        tapered = effective_aa < _UK_PENSION_AA

        person_flags.append({
            "person_name": name,
            "pension_pot": pension_pot,
            "annual_income": income,
            "standard_allowance": _UK_PENSION_AA,
            "effective_allowance": round(effective_aa),
            "tapered": tapered,
            "lump_sum_allowance": _UK_PENSION_LSA,
            "action": (
                f"⚠ Tapered allowance applies: income (£{income:,.0f}) exceeds £{_UK_PENSION_TAPER_THRESHOLD:,}. "
                f"Effective allowance reduced to £{effective_aa:,.0f}. "
                "Pension contributions above this trigger an annual allowance charge — seek specialist advice."
            ) if tapered else (
                f"{name} holds £{pension_pot:,.0f} in pension. Standard allowance £{_UK_PENSION_AA:,}/year. "
                "Consider carry-forward of unused allowance from prior 3 years for larger one-off contributions."
            ),
        })

    return {
        "annual_allowance": _UK_PENSION_AA,
        "persons": person_flags,
        "guidance": (
            "Pension annual allowance: £60,000/year (2026/27). Tax relief at marginal rate — "
            "a higher-rate taxpayer effectively contributes £60k for a net £36k cost. "
            "High earners (adjusted income >£260k): tapered allowance applies, reducing to £10k minimum. "
            "Carry-forward: unused allowance from the past 3 tax years can be added to this year's allowance. "
            "Lifetime Allowance abolished April 2024; replaced by Lump Sum Allowance (£268,275 tax-free cash). "
            "Post-death: pension pots outside estate until April 2027 — review drawdown strategy now."
        ),
    }


def _uk_pet_clock(brain: dict) -> dict:
    """PET 7-year clock, taper relief schedule, and annual exemptions."""
    persons = brain.get("persons", [])
    adults = [p for p in persons if not p.get("is_next_gen")]
    goals = brain.get("goals", [])
    legacy_goals = [g for g in goals if g.get("kind") == "legacy"]

    taper_schedule = [
        {"years_survived": y, "taper_pct": t, "iht_pct_payable": round((1 - t / 100) * 40, 1)}
        for y, t in [(0, 0), (3, 20), (4, 40), (5, 60), (6, 80), (7, 100)]
    ]

    return {
        "survival_period_years": 7,
        "taper_schedule": taper_schedule,
        "tracked_pets": [],
        "annual_exemption": {"amount": 3_000, "per_person": True,
                             "note": "£3,000/year per donor reduces the estate immediately (not a PET)."},
        "small_gift_exemption": {"amount": 250, "per_recipient": True,
                                 "note": "£250/person/year — unlimited recipients, no PET rules apply."},
        "wedding_gifts": {"child": 5_000, "grandchild": 2_500, "other": 1_000,
                          "note": "Wedding/civil partnership gifts: exempt up to these amounts per donor."},
        "planning_note": (
            "Potentially Exempt Transfers (PETs): any gift starts a 7-year survival clock. "
            "If the donor survives 7 years, the gift is fully exempt from IHT. "
            "Taper relief applies from year 3 — IHT payable reduces progressively. "
            "Gifts to a spouse or civil partner are always 100% exempt regardless of survival. "
            + (f"This household has {len(legacy_goals)} legacy goal(s) — "
               "consider documenting gifts to start the clock formally." if legacy_goals else
               "Consider adding legacy goals to model systematic gifting strategy.")
        ),
        "persons": len(adults),
    }


def _uk_dividend_allowance(brain: dict) -> dict:
    """Dividend allowance utilisation and ISA wrapper strategy."""
    persons = brain.get("persons", [])
    adults = [p for p in persons if not p.get("is_next_gen")]
    accounts = brain.get("accounts", [])

    # Dividend income from the household's own equity on file, at a yield that is assumed and named as such: no
    # dividend history is held. It used to take 60% of every portfolio as equity (B-120).
    total_portfolio = sum(acc.get("total_value", 0) or 0 for acc in accounts)
    equity_value = float(((brain.get("totals") or {}).get("by_asset_class") or {}).get("equity", 0) or 0)
    estimated_dividends = equity_value * _UK_ESTIMATED_EQUITY_YIELD
    per_person = estimated_dividends / max(1, len(adults))

    total_allowance = _UK_DIVIDEND_ALLOWANCE * len(adults)
    flag = per_person > _UK_DIVIDEND_ALLOWANCE
    estimated_excess = max(0, estimated_dividends - total_allowance)
    estimated_tax = estimated_excess * _UK_DIVIDEND_RATE_HIGHER  # assume higher rate

    return {
        "annual_allowance": _UK_DIVIDEND_ALLOWANCE,
        "persons": len(adults),
        "total_allowance": total_allowance,
        "estimated_annual_dividends": round(estimated_dividends, 2),
        "equity_value": round(equity_value, 2),
        "portfolio_value": round(total_portfolio, 2),
        "assumed": {"equity_dividend_yield": _UK_ESTIMATED_EQUITY_YIELD, "tax_band": "higher rate"},
        "estimated_per_person": round(per_person, 2),
        "flag": flag,
        "estimated_excess": round(estimated_excess, 2),
        "estimated_tax": round(estimated_tax, 2),
        "action": (
            f"Estimated dividend income of ~£{per_person:,.0f}/person likely exceeds the £{_UK_DIVIDEND_ALLOWANCE:,} allowance. "
            f"Approximately £{estimated_excess:,.0f} excess dividend income may attract tax at {_UK_DIVIDEND_RATE_HIGHER*100:.2f}%. "
            "Moving dividend-paying holdings into ISA wrappers eliminates this tax entirely."
        ) if flag else (
            f"Estimated dividend income (£{per_person:,.0f}/person) appears within the £{_UK_DIVIDEND_ALLOWANCE:,} annual allowance."
        ),
        "key_changes": (
            f"Dividend allowance: £{_UK_DIVIDEND_ALLOWANCE:,} (2026/27; £1,000 in 2023/24 and £2,000 before that). "
            f"Rates from 6 April 2026: basic {_UK_DIVIDEND_RATE_BASIC*100:.2f}%, higher {_UK_DIVIDEND_RATE_HIGHER*100:.2f}%, "
            f"additional {_UK_DIVIDEND_RATE_ADDITIONAL*100:.2f}%. Dividends within ISA: completely tax-free."
        ),
    }


def _uk_withdrawal_seq(brain: dict) -> dict:
    """UK-optimal withdrawal sequencing: GIA → SIPP → ISA."""
    mandates = brain.get("mandates", [])
    accounts = brain.get("accounts", [])
    persons = brain.get("persons", [])

    mandate_value: dict[str, float] = {}
    for acc in accounts:
        mid = acc.get("mandate_id")
        if mid:
            mandate_value[mid] = mandate_value.get(mid, 0) + (acc.get("total_value") or 0)

    sequences = []
    for m in mandates:
        constraints = m.get("constraints") or {}
        acct_type = constraints.get("account_type", "direct")
        value = mandate_value.get(m["id"], 0)

        if acct_type == "isa":
            priority, label = 3, "3 — Draw last"
            rationale = "ISA: completely tax-free growth and income. Preserve as the most tax-efficient wrapper — no CGT, no income tax ever."
        elif acct_type in ("sipp", "pension"):
            priority, label = 2, "2 — Second"
            rationale = f"SIPP/Pension: 25% tax-free cash (up to £{_UK_PENSION_LSA:,} LSA), remainder taxed as income. Draw before ISA; plan drawdown to stay in basic-rate band."
        else:
            priority, label = 1, "1 — Draw first"
            rationale = f"GIA (taxable): draw first to utilise the £{_UK_CGT_EXEMPT:,} annual CGT exempt amount and manage taxable gains systematically."

        sequences.append({
            "mandate_name": m["name"], "mandate_type": m.get("mandate_type"),
            "account_type": acct_type, "value": round(value, 2),
            "withdrawal_priority": priority, "priority_label": label, "rationale": rationale,
        })

    for person in [p for p in persons if not p.get("is_next_gen")]:
        tax = (person.get("profile") or {}).get("tax") or {}
        name = person.get("preferred_name") or person["full_name"]
        pension = tax.get("pension_pot", 0) or 0
        isa = tax.get("isa_value", 0) or 0
        if pension > 0:
            sequences.append({
                "mandate_name": f"{name} — Pension (SIPP)", "mandate_type": "pension",
                "account_type": "sipp", "value": pension,
                "withdrawal_priority": 2, "priority_label": "2 — Second",
                "rationale": f"Pension: 25% tax-free cash up to £{_UK_PENSION_LSA:,}, remainder as taxable income. Model drawdown to stay in the 20% basic-rate band where possible.",
            })
        if isa > 0:
            sequences.append({
                "mandate_name": f"{name} — ISA", "mandate_type": "isa",
                "account_type": "isa", "value": isa,
                "withdrawal_priority": 3, "priority_label": "3 — Draw last",
                "rationale": "ISA: the ultimate tax-efficient wrapper — no CGT, no income tax on dividends or interest. Preserve until all other sources are drawn down.",
            })

    sequences.sort(key=lambda x: x["withdrawal_priority"])
    return {
        "sequences": sequences, "count": len(sequences),
        "guidance": (
            "UK optimal withdrawal order: (1) GIA — utilise £3,000 CGT exempt amount, harvest losses before April 5; "
            "(2) SIPP/Pension — take 25% tax-free cash, manage income drawdown to stay in basic-rate band; "
            "(3) ISA — preserve the tax-free wrapper as long as possible for compound growth."
        ),
    }


def _uk_tax_report(brain: dict, lots: list[dict]) -> dict:
    cgt = _uk_cgt_allowance(lots, brain)
    isa = _uk_isa_allowance(brain)
    pension = _uk_pension_allowance(brain)
    pet = _uk_pet_clock(brain)
    div = _uk_dividend_allowance(brain)
    withdrawal = _uk_withdrawal_seq(brain)

    total_flags = (
        (1 if cgt["flag"] else 0)
        + (1 if div["flag"] else 0)
        + sum(1 for p in pension["persons"] if p["tapered"])
    )

    return {
        "jurisdiction": "UK",
        "currency": "GBP",
        "cgt_allowance": cgt,
        "isa_allowance": isa,
        "pension_allowance": pension,
        "pet_clock": pet,
        "dividend_allowance": div,
        "withdrawal_sequencing": withdrawal,
        "summary": {
            "total_flags": total_flags,
            "harvestable_loss": cgt["total_harvestable_losses"],
            "estimated_tax_saving": round(cgt["total_harvestable_losses"] * _UK_CGT_RATE_HIGHER, 2),
            "cgt_flag": cgt["flag"],
            "dividend_flag": div["flag"],
        },
    }


# ════════════════════════════════════════════════════════════════════════════════
# Public API
# ════════════════════════════════════════════════════════════════════════════════

async def for_household(
    session: AsyncSession,
    household_id: uuid.UUID,
    firm_jurisdiction: str | None,
    *,
    firm_id: uuid.UUID,
    window: bool = False,
) -> dict | None:
    """A household's tax report in its own market. `window` adds the US Roth window year by year (B-190), which runs the
    retirement plan, so the page and the conversation ask for it and a firm-wide scan does not."""
    brain = await household_brain(session, household_id, firm_id=firm_id)
    if not brain:
        return None

    # The firm's date: ages, holding periods and the law in force are read on its calendar, not the server's.
    today = await firm_time.today_of(session, firm_id)
    jurisdiction = markets.code((brain["household"]["values"] or {}).get("jurisdiction") or firm_jurisdiction)
    market = markets.get(jurisdiction)

    from app.foundation import owners as foundation_owners

    # A book whose positions come from a product that keeps no tax lots: every figure here is worked from lots, so it
    # is not assessed, never estimated (B-162). A native firm always has its lots.
    lots_gap = foundation_owners.lacks(await session.get(Firm, firm_id), "tax_lots")
    if lots_gap and market is not None and market.tax_report:
        result = {"jurisdiction": jurisdiction, "supported": False, "not_assessed": lots_gap,
                  "summary": {"total_flags": None, "harvestable_loss": None, "estimated_tax_saving": None}}
    elif market is None or not market.tax_report:
        result = {"jurisdiction": jurisdiction, "supported": False,
                  "summary": {"total_flags": 0, "harvestable_loss": 0, "estimated_tax_saving": 0}}
    elif jurisdiction == "IN":
        result = await tax_india.report(session, brain, firm=await session.get(Firm, firm_id))
    elif jurisdiction == "US":
        rw = None
        if window:
            from app.aurea_core import roth_window

            rw = await roth_window.for_household(session, household_id, firm_id=firm_id)
        result = _us_tax_report(brain, await _load_lots(session, brain, today=today), today=today, window=rw)
        if window:
            # Giving from an IRA and in stock, laid out on the tax page (B-192); bunching needs the yearly giving said.
            from app.aurea_core import giving

            result["giving"] = await giving.for_household(session, household_id, firm_id=firm_id)
            # What the household kept after tax over the last twelve months (B-585).
            from app.aurea_core import after_tax

            result["after_tax"] = await after_tax.for_household(session, household_id, firm_id=firm_id)
    elif jurisdiction == "UK":
        result = _uk_tax_report(brain, await _load_lots(session, brain, today=today))
    else:
        result = _nz_tax_report(brain, await _load_lots(session, brain, today=today), today=today)

    result.update({
        "household_id": str(household_id),
        "household_name": brain["household"]["name"],
        "total_portfolio_value": brain["totals"]["total_value"],
        "generated_at": today.isoformat(),
    })
    return result


async def for_firm(session: AsyncSession, firm_id: uuid.UUID, firm_jurisdiction: str | None) -> dict:
    households = await list_households(session, firm_id)

    # Per-jurisdiction aggregates
    nz_harvest: list[dict] = []
    nz_pie: list[dict] = []
    nz_ks: list[dict] = []
    nz_bright: list[dict] = []
    nz_bright_unread = 0
    nz_below = {"count": 0, "total": 0.0}
    us_results: list[dict] = []
    uk_results: list[dict] = []
    in_results: list[dict] = []
    not_supported = 0
    not_assessed = 0

    for h in households:
        hh_id = uuid.UUID(h["id"])
        result = await for_household(session, hh_id, firm_jurisdiction, firm_id=firm_id)
        if not result:
            continue
        if result.get("not_assessed"):   # no tax lots from the positions source (B-162): counted, not read as nothing
            not_assessed += 1
            not_supported += 1
            continue

        jur = result.get("jurisdiction")   # every report names it; none is not New Zealand
        hh_ctx = {"household_id": h["id"], "household_name": h["name"]}

        if jur == "NZ":
            for opp in result["loss_harvest"]["opportunities"]:
                nz_harvest.append({**opp, **hh_ctx})
            for flag in result["pie_optimisation"]["flags"]:
                nz_pie.append({**flag, **hh_ctx})
            for rec in result["kiwisaver"]["recommendations"]:
                nz_ks.append({**rec, **hh_ctx})
            for flag in result["bright_line"]["flags"]:
                nz_bright.append({**flag, **hh_ctx})
            nz_bright_unread += result["bright_line"]["not_assessed"]
            nz_below["count"] += result["loss_harvest"]["unrealised_losses"]["count"]
            nz_below["total"] += result["loss_harvest"]["unrealised_losses"]["total"]
        elif jur == "US":
            us_results.append({**result, **hh_ctx})
        elif jur == "UK":
            uk_results.append({**result, **hh_ctx})
        elif jur == "IN":
            in_results.append({**result, **hh_ctx})
        else:
            not_supported += 1

    nz_harvest.sort(key=lambda x: x["unrealised_loss"])
    nz_bright.sort(key=lambda x: x["days_until_period_ends"])

    return {
        "total_households_scanned": len(households),
        "jurisdictions": {
            "NZ": len([h for h in households]) - len(us_results) - len(uk_results) - len(in_results) - not_supported,
            "US": len(us_results),
            "UK": len(uk_results),
            "IN": len(in_results),
            "not_supported": not_supported,
            "not_assessed": not_assessed,
        },
        # NZ aggregates (backward compat)
        "loss_harvest": {
            "opportunities": nz_harvest, "count": len(nz_harvest),
            "total_harvestable_loss": round(sum(o["unrealised_loss"] for o in nz_harvest), 2),
            # No saving on a New Zealand share loss: a capital-account loss is not deductible (B-703). Nought, with why.
            "estimated_tax_saving": 0, "deductible": "not_assessed", **nz_tax_inputs.LOSS_NOT_DEDUCTIBLE,
            "unrealised_losses": {"count": nz_below["count"], "total": round(nz_below["total"], 2)},
        },
        "pie_optimisation": {
            "flags": nz_pie, "count": len(nz_pie),
            "total_annual_saving": 0, "saving": "not_assessed",      # no rule prices it (B-717)
        },
        "kiwisaver": {"recommendations": nz_ks, "count": len(nz_ks)},
        "bright_line": {"flags": nz_bright, "count": len(nz_bright), "not_assessed": nz_bright_unread},
        "nz_not_modelled": nz_tax_inputs.NOT_MODELLED,
        # US / UK per-household summaries
        "us_households": [
            {
                "household_id": r["household_id"], "household_name": r["household_name"],
                "total_portfolio_value": r["total_portfolio_value"],
                "summary": r["summary"], "currency": "USD",
            }
            for r in us_results
        ],
        "uk_households": [
            {
                "household_id": r["household_id"], "household_name": r["household_name"],
                "total_portfolio_value": r["total_portfolio_value"],
                "summary": r["summary"], "currency": "GBP",
            }
            for r in uk_results
        ],
        "in_households": [
            {
                "household_id": r["household_id"], "household_name": r["household_name"],
                "total_portfolio_value": r["total_portfolio_value"], "tax_year": r["tax_year"],
                "summary": r["summary"], "currency": "INR",
            }
            for r in in_results
        ],
        "generated_at": (await firm_time.today_of(session, firm_id)).isoformat(),
    }
