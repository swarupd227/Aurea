"""Drift & Tax-Managed Rebalancing — the lighthouse agent (spec §7.2, Table 10, §14).

Continuously monitors holdings vs the client's accepted IPS, or the target model where none is
on file, runs whole-portfolio, tax-aware
optimisation, drafts a multi-custodian order set with a plain-language rationale grounded in
the firm's house views, and routes it to the adviser for approve / modify / dismiss at
Tier 2. On approval it routes the draft order set to the (mock) OMS — no live execution.

A screen the IPS requires and the substitutes it names are read from `values_overlay.py` (B-442): what is recorded
non-compliant is sold as restricted, what is not screened is kept and not added to.

A fund a running systematic transfer draws from is never trimmed or swapped (`stp_holds.py`, B-458): a sale the IPS or
an exclusion requires still goes ahead, and the proposal says what it leaves the transfer.

For an Indian household, new money is read first (`new_money.py`, B-435): where the months an adviser recorded are enough
for the SIP flow to close the drift, no holding is trimmed, and approving raises one task. No SIP is ever changed here."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from sqlalchemy import select

from app.agents._common import firm_voice, narrate
from app.atlas.base import AgentContext, BaseAgent, RecommendationDraft, Subject
from app.aurea_core import cash_movement, consent, dims_gate, firm_time, frictions, fund_switches, gain_budget, harvest_guard, india_onboarding, investment_authority, ips, ips_sleeves, knowledge, licences, markets, model_governance, new_money, nz_tax_inputs, scheme_lines, shelf, stp_holds, tax_india, values_overlay, wash_sale
from app.aurea_core.risk_profile import CAPACITY_EQUITY_MAX as _CAPACITY_EQUITY_MAX, model_fit, on_file
from app.aurea_core.rebalancing import Lot, Position, WashSaleGuard, indian_unit_dp, optimise
from app.aurea_core.valuation import latest_prices
import uuid

from app.models.enums import AgentKey, AutonomyTier, MarketType
from app.models.graph import Account, Household, Mandate
from app.models.portfolio import Holding, Instrument, ModelPortfolio, TargetAllocation, TaxLot


class DriftRebalancingAgent(BaseAgent):
    key = AgentKey.DRIFT_REBALANCING
    name = "Drift & Tax-Managed Rebalancing"
    lifecycle_stage = "manage_optimise"
    default_tier = AutonomyTier.TIER_2
    scheduled = True

    async def sense(self, ctx: AgentContext) -> dict:
        s = ctx.session
        mandate = await s.get(Mandate, ctx.subject.id) if ctx.subject.id else None
        if mandate is None or mandate.model_portfolio_id is None:
            return {"applicable": False, "reason": "No mandate or target model."}
        if mandate.exit_hold:
            return {"applicable": False, "reason": "This mandate is on hold while its client leaves or an estate settles."}
        # A book whose positions come from a product that keeps no tax lots: the gain on a sale cannot be worked out,
        # so nothing is proposed rather than a sale on a guessed gain (B-162). A native firm always has its lots.
        from app.foundation import owners as foundation_owners

        if lots_gap := foundation_owners.lacks(ctx.firm, "tax_lots"):
            return {"applicable": False, "reason": lots_gap + " A rebalance is worked from the lots it would sell."}
        # Orders already approved and waiting for the client: a second set would race the first.
        if await consent.waiting_on_mandate(s, mandate.id):
            return {"applicable": False, "reason": "An approved proposal is waiting for the client's consent."}

        household_id = await wash_sale.household_of(s, mandate)
        household = await s.get(Household, household_id) if household_id else None
        india = harvest_guard.applies(ctx.firm, household.values if household else None)
        today = firm_time.today(ctx.firm)

        model = await s.get(ModelPortfolio, mandate.model_portfolio_id)
        if model.retired_on:
            return {"applicable": False, "reason": f"The {model.name} model has been retired. A person moves the mandate to another."}
        # A governed model is worked from its approved version (B-431), each scheme in the plan the licence buys.
        approved = await model_governance.in_force(s, firm_id=ctx.firm.id, model_id=model.id) if model.governed else None
        if model.governed and approved is None:
            return {"applicable": False, "reason": f"The {model.name} model has no approved version to work to."}
        # The client's accepted IPS outranks the house model. The model still names what to buy.
        policy = await ips.in_force(s, mandate.id)
        if approved:
            resolved = await model_governance.resolve_lines(s, ctx.firm, mandate, approved)
            targets = sorted((SimpleNamespace(asset_class=r.line.asset_class, target_weight=r.line.target_weight,
                                              instrument_id=r.instrument_id or r.line.instrument_id) for r in resolved),
                             key=lambda t: (-t.target_weight, str(t.instrument_id or "")))
        else:
            targets = (
                await s.execute(
                    select(TargetAllocation).where(TargetAllocation.model_id == model.id)
                    .order_by(TargetAllocation.target_weight.desc(), TargetAllocation.instrument_id)
                )
            ).scalars().all()
        ov = (ctx.config or {}).get("overrides") or {}
        exclusions = set(ips.exclusions_of(mandate)) | set(ov.get("exclude") or [])
        # What the IPS restricts, and what a screen it requires records as non-compliant (B-442).
        restricted = ([*(policy.restricted or []), *await values_overlay.screened_out(s, ctx.firm.id, policy)] if policy else [])
        exclusions |= set(restricted)
        # What the shelf bars may not be bought, whatever the model nominates. It is not an exclusion: an
        # excluded position is divested, and a closed product is a person's decision to leave.
        off_shelf = await shelf.barred(s, ctx.firm, mandate)
        target_weights: dict[str, float] = {}
        # The instrument the model nominates per class, so a class no account yet holds can
        # still be bought into. TargetAllocation.instrument_id has existed all along and was
        # never populated or read, which is why an under-weight class with no existing
        # holding produced "no instrument available" and no order.
        model_picks: dict[str, dict] = {}
        # What the IPS names in place of an instrument this mandate may not buy (B-442).
        swaps = values_overlay.substitute_ids(policy)

        def may_buy(inst) -> bool:
            return bool(inst and not (inst.values_tags or {}).get("sin") and not ips.restricted_by(inst, exclusions)
                        and inst.id not in off_shelf)

        async def stand_in(inst):
            other = await s.get(Instrument, swaps[inst.id]) if inst and inst.id in swaps and not may_buy(inst) else None
            return other if may_buy(other) and str(other.asset_class) == str(inst.asset_class) else None

        def pick_of(inst, **extra) -> dict:
            return {
                "instrument_id": str(inst.id), "symbol": inst.symbol,
                "name": inst.name, "asset_class": inst.asset_class,
                "market_type": inst.market_type,
                "unit_dp": indian_unit_dp(inst.symbol, inst.market_symbol, inst.values_tags) if india else None,
                **extra,
            }

        for t in targets:
            target_weights[t.asset_class] = target_weights.get(t.asset_class, 0.0) + float(t.target_weight)
            if t.instrument_id and t.asset_class not in model_picks:
                inst = await s.get(Instrument, t.instrument_id)
                if inst and not ips.restricted_by(inst, exclusions) and inst.id not in off_shelf:
                    model_picks[t.asset_class] = pick_of(inst)
                elif other := await stand_in(inst):
                    model_picks[t.asset_class] = pick_of(other, substitute_for=inst.symbol)
        if policy:
            target_weights = {c: float(w) for c, w in (policy.targets or {}).items()}

        accounts = (
            await s.execute(select(Account).where(Account.mandate_id == mandate.id))
        ).scalars().all()
        prices = await latest_prices(s, ctx.firm.id)
        accepted = await ips.accepted_terms(s, policy, today)
        funds = await shelf.diversified(s, ctx.firm.id)

        # Adviser revision overrides (from a "Revise with comments" request) — applied for this
        # run only, never mutating the mandate. `protect` = do-not-sell holdings.
        protect = {s.upper() for s in (ov.get("protect") or [])}
        # Units a lender holds a lien on (B-296): they stay in the book at their value, and are not units the rebalancer may sell.
        from app.aurea_core import pledges

        pledged = await pledges.pledged_map(s, ctx.firm.id, [a.id for a in accounts]) if pledges.in_force(ctx.firm) else {}
        # The holdings running systematic transfers draw from (B-458): no trim or swap sells them.
        drawn = await stp_holds.running(s, firm_id=ctx.firm.id, account_ids=[a.id for a in accounts], today=today)
        positions: list[dict] = []
        cash = 0.0
        for acc in accounts:
            cash += float(acc.cash_balance or 0)
            holdings = (
                await s.execute(select(Holding).where(Holding.account_id == acc.id))
            ).scalars().all()
            # Eager-load tax lots for all these holdings (async — no lazy loading).
            holding_ids = [h.id for h in holdings]
            lots_by_holding: dict = {}
            if holding_ids:
                for lt in (
                    await s.execute(select(TaxLot).where(TaxLot.holding_id.in_(holding_ids)))
                ).scalars().all():
                    lots_by_holding.setdefault(lt.holding_id, []).append(lt)
            for h in holdings:
                inst = await s.get(Instrument, h.instrument_id)
                price = prices.get(h.instrument_id)
                px = float(price.close) if price else (float(h.market_value) / float(h.quantity) if h.quantity else 0)
                tags = (inst.values_tags or {}) if inst else {}
                excluded = bool(tags.get("sin")) or any(t in exclusions for t in tags.get("flags", [])) \
                    or (inst.symbol in exclusions if inst else False)
                tax_class = tax_india.tax_class_of(inst) if india else None
                under_lien = pledged.get((acc.id, h.instrument_id), 0.0)
                lot_rows = [{"quantity": float(lt.quantity), "cost_per_unit": float(lt.cost_per_unit),
                             "acquired_on": lt.acquired_on.isoformat(),
                             "bucket": tax_india.bucket(tax_class, lt.acquired_on, today) if india else None}
                            for lt in sorted(lots_by_holding.get(h.id, []), key=lambda lt: lt.acquired_on)]
                # The depository marks units, not lots, so the units free to sell are taken oldest first and the newest are the ones left under lien.
                for lot in reversed(lot_rows):
                    if under_lien <= 1e-9:
                        break
                    take = min(lot["quantity"], under_lien)
                    lot["quantity"] = round(lot["quantity"] - take, 6)
                    under_lien -= take
                lot_rows = [l for l in lot_rows if l["quantity"] > 1e-9]
                positions.append({
                    "holding_id": str(h.id), "instrument_id": str(h.instrument_id),
                    "symbol": inst.symbol if inst else "?", "name": inst.name if inst else "",
                    "asset_class": inst.asset_class if inst else "multi_asset",
                    "market_value": float(h.market_value or 0), "price": px,
                    "cost_basis": float(h.cost_basis or 0),
                    "account_id": str(acc.id), "custodian": acc.custodian or "—",
                    "excluded": excluded, "protected": bool(inst and inst.symbol in protect),
                    "ips_restricted": bool(policy and inst and ips.restricted_by(inst, restricted) and f"restricted:{inst.symbol}" not in accepted),
                    "over_limit_accepted": bool(inst and f"position:{inst.symbol}" in accepted), "diversified": h.instrument_id in funds,
                    "tradeable": bool(inst and inst.market_type == MarketType.PUBLIC),
                    "unit_dp": indian_unit_dp(inst.symbol, inst.market_symbol, inst.values_tags) if india and inst else None,
                    "confidence": float(h.confidence or 1.0),
                    "lots": lot_rows, "pledged": pledged.get((acc.id, h.instrument_id), 0.0),
                    **({"transfers": drawn[(acc.id, h.instrument_id)]} if (acc.id, h.instrument_id) in drawn else {}),
                })

        # A mandate that holds loaded units (B-434): each holding may be trimmed only as far as its queue is free of load.
        holds = bool(india) and frictions.holds_loaded(mandate)
        if holds:
            loads = await frictions.loads_for(s, firm_id=ctx.firm.id, instruments=[
                await s.get(Instrument, uuid.UUID(i)) for i in sorted({p["instrument_id"] for p in positions})])
            for p in positions:
                load = loads[uuid.UUID(p["instrument_id"])]
                queue = [{"units": l["quantity"], "acquired_on": l["acquired_on"]} for l in p["lots"]]
                free, until = frictions.free_front(load, queue, today)
                if free < sum(l["units"] for l in queue) - 1e-6 or load is None:
                    p["load_cap"] = free
                    p["load_note"] = ("no exit load is on file for it, so none of it is known to be free of one" if load is None
                                      else f"under an exit load until {firm_time.spoken(until)}" if until
                                      else "under an exit load that no day frees")

        # What is held and may not be bought, with a substitute named: it takes the class's purchases of an ungoverned
        # model, largest holding first, where the model's own nomination did not already give one (B-442).
        if not approved:
            for p in sorted(positions, key=lambda p: -p["market_value"]):
                if (model_picks.get(p["asset_class"]) or {}).get("substitute_for"):
                    continue
                if other := await stand_in(await s.get(Instrument, uuid.UUID(p["instrument_id"]))):
                    model_picks[p["asset_class"]] = pick_of(other, substitute_for=p["symbol"])

        # Where a buy goes when nothing is held to say: the account with the most cash (B-453), for scheme lines and picks alike.
        cash_account = max(accounts, key=lambda a: float(a.cash_balance or 0), default=None)
        # A governed model is bought by its scheme lines (B-432): each in the licence's plan, with its recorded substitute.
        lines = await scheme_lines.read(
            s, firm_id=ctx.firm.id, resolved=resolved, exclusions=exclusions, barred=off_shelf, prices=prices,
            restricted=restricted, stand_ins=swaps,
            account=cash_account,
            unit_dp=lambda inst: indian_unit_dp(inst.symbol, inst.market_symbol, inst.values_tags) if india else None,
        ) if approved else None
        # A model-change campaign (B-437): while this mandate's campaign proposal is being raised or is open, what the
        # version replaced is proposed too, against the IPS's class targets where one is in force.
        from app.aurea_core import model_campaign

        campaign = await model_campaign.for_run(s, ctx.firm, mandate, approved, policy, lines=lines,
                                                asked=ov.get("campaign"), preview=ov.get("campaign_preview")) if approved else None

        from app.core import foundation
        pol = await foundation.for_agent(ctx.session, ctx.firm, self.key)
        drift_band = (float(ov["drift_band"]) if ov.get("drift_band") is not None
                      else float(policy.drift_band if policy else approved.drift_band if approved else model.drift_band))
        # A household taxed in India is held to what its taxpayer has left of the year's budget (B-433), across all their
        # mandates; an adviser's revision may hold this run tighter, never looser. Elsewhere the mandate's own figure.
        taxpayer = await gain_budget.for_mandate(s, ctx.firm, mandate, today=today) if india else None
        # A household taxed in New Zealand carries no gain budget at all: a gain on shares held on capital account is not
        # taxed, so a budget would hold back sales for a tax that is not charged (B-704). Whatever the mandate, a
        # revision or the firm's default says, none is carried, and the proposal says why.
        taxed_in = markets.code(((household.values if household else None) or {}).get("jurisdiction") or ctx.firm.jurisdiction)
        budget_off = None if nz_tax_inputs.gain_budget_applies(taxed_in) else nz_tax_inputs.GAIN_BUDGET_OFF
        if budget_off:
            cgt_budget = None
        elif taxpayer and taxpayer["budget"]:
            cgt_budget = taxpayer["room"] if ov.get("cgt_budget") is None else min(float(ov["cgt_budget"]), taxpayer["room"])
        else:
            cgt_budget = ov["cgt_budget"] if ov.get("cgt_budget") is not None else (mandate.constraints or {}).get("cgt_budget")
            if cgt_budget is None:  # the firm-wide default where the mandate sets none; on an Indian book only one the firm saved
                cgt_budget = await foundation.default_gain_budget(ctx.session, ctx.firm, self.key, pol, indian_household=india)
        # Risk capacity (financial ability to absorb loss) from suitability — used in
        # think() to apply an equity ceiling. Deliberately NOT defaulted here: "nobody
        # assessed this" and "assessed as medium" are different facts, and collapsing
        # them let an unassessed mandate breach a ceiling it was never measured against.
        capacity_for_loss = (mandate.suitability or {}).get("capacity_for_loss")
        # India: free cash, the SIPs on the mandate and the months an adviser will wait for them (B-435).
        read = None
        if india and new_money.sip_mandates.applies(ctx.firm):
            read = await new_money.sensed(
                s, ctx.firm, mandate, today=today, positions=positions, picks=list(model_picks.values()), lines=lines,
                exclusions=exclusions, barred=off_shelf, cash=cash,
                restricted=restricted,
                max_position=float(policy.max_position) if policy and policy.max_position is not None else None)

        # What the venue charges nothing on, among what this run may trade, so a purchase is sized as it will settle.
        from app.conduit import execution

        traded = [uuid.UUID(i) for i in (*(p["instrument_id"] for p in (*positions, *model_picks.values())),
                                         *scheme_lines.instrument_ids(lines))]
        no_fee = sorted(str(i.id) for i in (await s.execute(select(Instrument).where(
            Instrument.firm_id == ctx.firm.id, Instrument.id.in_(traded)))).scalars().all()
            if execution.venue_charges_nothing(ctx.firm, i)) if traded else []

        return {
            "applicable": True,
            "no_fee": no_fee,
            "new_money": read,
            "load_hold": frictions.hold_record(mandate) if holds else None,
            "mandate": {"id": str(mandate.id), "name": mandate.name, "type": mandate.mandate_type},
            "model": {"id": str(model.id), "name": model.name, "drift_band": drift_band},
            "model_version": model_governance.stamp(approved),
            "target_weights": target_weights,
            "ips": {**ips.stamp(policy),
                    "max_position": float(policy.max_position) if policy.max_position is not None else None,
                    "min_cash": float(policy.min_cash) if policy.min_cash is not None else None,
                    **ips_sleeves.carried(policy)} if policy else None,
            # B-429: a revision's band holds this run alone, class bands included; the readings serve the sleeve limits.
            "class_bands": None if ov.get("drift_band") is not None else ips_sleeves.carried(policy).get("bands"),
            "sleeve_readings": await ips_sleeves.readings_for(s, ctx.firm.id, ips_sleeves.carried(policy),
                [*(p["instrument_id"] for p in (*positions, *model_picks.values())), *scheme_lines.instrument_ids(lines)]),
            "scheme_lines": lines,
            "overlay_notes": await values_overlay.held_notes(s, ctx.firm.id, policy, [p["symbol"] for p in positions]),
            "campaign": campaign,
            "cgt_budget": cgt_budget,
            "gain_budget_off": budget_off,
            "gain_budget": gain_budget.slim(taxpayer) if taxpayer else None,
            "positions": positions,
            "cash_account": {"id": str(cash_account.id), "custodian": cash_account.custodian or "—"} if cash_account else None,
            "model_picks": [
                {**pick, "price": float(p.close) if (p := prices.get(uuid.UUID(pick["instrument_id"]))) else 0.0}
                for pick in model_picks.values()
            ],
            "cash": cash,
            "revision_note": ov.get("note"),
            "capacity_for_loss": capacity_for_loss,
            "risk_profile": on_file(mandate.suitability)[0],
            "wash_sale": await wash_sale.guard(s, ctx.firm, mandate),
            "held_back": (await cash_movement.held_back(s, ctx.firm, mandate))["total"],
            "off_shelf": [str(i) for i in off_shelf],
            "licence": licences.describe(licences.track_for(ctx.firm, mandate)),
            # New Zealand: the investment authority a DIMS mandate's set is sized inside, stamped for act() (B-728).
            "authority": (investment_authority.stamp(await investment_authority.in_force(s, mandate.id))
                          if investment_authority.applies(ctx.firm, mandate) else None),
            "india": {
                "guard": await harvest_guard.guard(s, ctx.firm, mandate, today=today),
                "position": await tax_india.position_for(s, ctx.firm, mandate, today=today),
                "stcg_budget": (mandate.constraints or {}).get("stcg_budget"),
            } if india else None,
        }

    def _optimise(self, ctx: AgentContext, sensed: dict, *, trim: bool = True):
        """The rebalancer's order set for what was sensed, and the IPS purchase limits it was held to. With `trim`
        False, no class is trimmed for being over its band (B-435)."""
        positions = [
            Position(
                holding_id=p["holding_id"], instrument_id=p["instrument_id"], symbol=p["symbol"],
                name=p["name"], asset_class=p["asset_class"], market_value=p["market_value"],
                price=p["price"], cost_basis=p["cost_basis"], account_id=p["account_id"],
                custodian=p["custodian"], excluded=p["excluded"], protected=p.get("protected", False),
                tradeable=p.get("tradeable", True), unit_dp=p.get("unit_dp"),
                load_cap=p.get("load_cap"), load_note=p.get("load_note"), transfers=p.get("transfers"),
                lots=[Lot(l["quantity"], l["cost_per_unit"],
                          acquired_on=date.fromisoformat(l["acquired_on"]) if l.get("acquired_on") else None,
                          bucket=l.get("bucket")) for l in p["lots"]],
            )
            for p in sensed["positions"]
        ]
        # A governed model is bought by its lines, and nothing else is picked for it (B-432).
        plan = scheme_lines.Plan.from_sensed(sensed.get("scheme_lines"))
        # An ungoverned one: one representative instrument per class to buy into. The model's own nomination
        # wins; an existing non-excluded holding is the fallback for classes the model does
        # not name.
        model_instruments = {}
        # With nothing held, a pick has no holding to follow, so it goes to the account with the most cash (B-453): an order
        # that names no account cannot be placed. With holdings, `optimise` places it where the mandate's other money is.
        home = (sensed.get("cash_account") or {}) if not sensed["positions"] else {}
        for pick in sensed.get("model_picks", []):
            model_instruments[pick["asset_class"]] = Position(
                holding_id="", instrument_id=pick["instrument_id"], symbol=pick["symbol"],
                name=pick["name"], asset_class=pick["asset_class"], market_value=0.0,
                price=float(pick.get("price") or 0.0), cost_basis=0.0, account_id=home.get("id") or "",
                custodian=home.get("custodian") or "", tradeable=(pick.get("market_type") == MarketType.PUBLIC), unit_dp=pick.get("unit_dp"),
            )
        for p in positions:
            if not p.excluded:
                model_instruments.setdefault(p.asset_class, p)

        # The venue's own fee model, so proposed buys are sized net of what execution will
        # charge rather than assuming the default.
        exec_cfg = ((ctx.firm.settings or {}).get("execution") or {})
        washed = sensed.get("wash_sale") or {}
        india = sensed.get("india")
        rules = (india["guard"] if india else washed)
        say = markets.money_for(ctx.firm)
        stcg_budget = (india or {}).get("stcg_budget")
        policy = sensed.get("ips") or {}
        limits = ips_sleeves.BuyLimits.for_run(policy, sensed.get("sleeve_readings") or {}, sensed["positions"], sensed["cash"])
        class_bands = sensed.get("class_bands") or {}
        result = optimise(
            class_bands={c: (b["min"], b["max"]) for c, b in class_bands.items()}, sleeves=limits,
            wash=WashSaleGuard(no_loss_sale=rules.get("no_loss_sale") or {}, no_buy=rules.get("no_buy") or {},
                               no_sell=rules.get("no_sell") or {}),
            fifo=bool(india), whole_units=bool(india), say_money=say,
            bucket_budgets={tax_india.ST_EQUITY: float(stcg_budget)} if stcg_budget is not None else None,
            positions=positions,
            target_weights=sensed["target_weights"],
            cash=sensed["cash"],
            drift_band=sensed["model"]["drift_band"],
            cgt_budget=sensed.get("cgt_budget"),
            model_instruments=model_instruments,
            fee_rate=float(exec_cfg.get("fee_bps", 10)) / 10000.0,
            fee_minimum=float(exec_cfg.get("fee_minimum", 5)), no_fee=set(sensed.get("no_fee") or []),
            min_cash=policy.get("min_cash"), max_position=policy.get("max_position"), held_back=sensed.get("held_back") or 0.0,
            restricted={p["instrument_id"] for p in sensed["positions"] if p.get("ips_restricted")},
            keep_over_limit={p["instrument_id"] for p in sensed["positions"] if p.get("over_limit_accepted")},
            funds={p["instrument_id"] for p in sensed["positions"] if p.get("diversified")},
            not_buyable=set(sensed.get("off_shelf") or []), schemes=plan, trim=trim, swap=sensed.get("campaign"),
            stand_ins={p["instrument_id"]: p["substitute_for"] for p in sensed.get("model_picks", []) if p.get("substitute_for")},
            min_trade=(sensed.get("campaign") or {}).get("minimum_trade"),       # a campaign's stated minimum (B-480)
        )
        return result, limits

    def _new_money(self, ctx: AgentContext, sensed: dict, drifted: bool):
        """New money against this drift (B-435): the figures, and the run with no trim sale they were worked from."""
        base, limits = self._optimise(ctx, sensed, trim=False)
        policy = sensed.get("ips") or {}
        bands = sensed.get("class_bands") or {}
        capacity = (sensed.get("capacity_for_loss") or "").strip().lower()
        found = new_money.assess(
            read=sensed["new_money"], base=base, drifted=drifted, drift_band=sensed["model"]["drift_band"],
            class_bands={c: (b["min"], b["max"]) for c, b in bands.items()}, cash=sensed["cash"],
            held_back=sensed.get("held_back") or 0.0, min_cash=policy.get("min_cash"),
            equity_max=_CAPACITY_EQUITY_MAX.get(capacity), today=date.fromisoformat(sensed["new_money"]["as_of"]),
            fillable=new_money.within_limits(sensed["new_money"], limits, base.orders))
        return found, base, limits

    async def read_new_money(self, ctx: AgentContext) -> dict:
        """What a run would read of new money on this mandate today. Writes nothing."""
        sensed = await self.sense(ctx)
        if not sensed.get("applicable"):
            return {"reason": sensed.get("reason")}
        if not sensed.get("new_money"):
            return {"reason": "New money first is worked for an Indian firm's household taxed in India."}
        sensed = {**sensed, "campaign": None}      # new money is read against drift, not a model change (B-437)
        full, _ = self._optimise(ctx, sensed)
        found, _, _ = self._new_money(ctx, sensed, full.drifted)
        return {"found": found}

    async def think(self, ctx: AgentContext, sensed: dict) -> list[RecommendationDraft]:
        if not sensed.get("applicable"):
            return []

        result, limits = self._optimise(ctx, sensed)
        campaign = sensed.get("campaign")
        if campaign and not result.orders:
            # B-437: a campaign proposes orders or nothing, and says what stopped one.
            ctx.run.context = {**(ctx.run.context or {}), "campaign_outcome": result.limitations,
                               **({"campaign_dropped": result.dropped} if result.dropped else {})}
            return []
        if not result.needs_rebalance:
            return []
        # B-435: where an adviser's recorded months are enough for the SIP flow, no holding is trimmed. A model-change
        # instruction is the version's whole move, so new money is not read first for one.
        waiting = None
        if sensed.get("new_money") and result.drifted and not campaign:
            waiting, base, base_limits = self._new_money(ctx, sensed, True)
            if waiting["deferred"]:
                result, limits = base, base_limits
                # The task already stands and there is nothing to buy: a standing follow-up is not raised again.
                if not result.orders and await new_money.follow_up_stands(ctx.session, ctx.firm.id, ctx.subject.id):
                    return []
            elif not new_money.worth_showing(waiting):
                waiting = None
        positions = sensed["positions"]
        washed = sensed.get("wash_sale") or {}
        india = sensed.get("india")
        say = markets.money_for(ctx.firm)
        class_bands = sensed.get("class_bands") or {}
        if limits:
            result.limitations.extend(limits.after(result.orders))
        result.limitations.extend(sensed.get("overlay_notes") or [])      # held under a required screen, not settled (B-442)

        # Risk capacity guardrail (F1): the proposed equity weight must sit inside what
        # the client can financially absorb.
        #
        # Only when that capacity has actually been assessed. An unassessed mandate used
        # to inherit "medium", whose 70% ceiling the firm's own 75% growth model exceeds
        # by construction — so every growth mandate breached on every run and the
        # kill-switch paused the agent permanently. That is a missing field, not a
        # suitability failure, and the two need different handling: a gap gets recorded
        # for someone to complete, a breach stops the trade.
        capacity = (sensed.get("capacity_for_loss") or "").strip().lower() or None
        proposed_equity = result.target_weights.get("equity", 0.0)
        suitability_gaps: list[str] = []

        if capacity is None:
            suitability_gaps.append(
                "Capacity for loss has not been assessed for this mandate, so the equity "
                "ceiling cannot be checked. Complete the suitability assessment to "
                "restore this control."
            )
        elif capacity not in _CAPACITY_EQUITY_MAX:
            suitability_gaps.append(
                f"Capacity for loss is recorded as '{capacity}', which is not one of "
                f"{', '.join(sorted(_CAPACITY_EQUITY_MAX))}. The equity ceiling cannot be "
                f"checked until it is corrected."
            )
        else:
            equity_max = _CAPACITY_EQUITY_MAX[capacity]
            if proposed_equity > equity_max:
                result.guardrail_breaches.append(
                    f"Proposed equity ({proposed_equity:.0%}) exceeds risk capacity limit "
                    f"({equity_max:.0%}) for capacity_for_loss='{capacity}'"
                )

        # An IPS outranks the model, so it is only the model's own risk that can part from the profile.
        profile = sensed.get("risk_profile")
        if not sensed.get("ips") and model_fit(profile, sensed["model"]["name"]) == "above_profile":
            suitability_gaps.append(f"The {sensed['model']['name']} model takes more risk than this mandate's {profile} profile. "
                                    f"A person should move the mandate to a model that fits, or keep it with a reason.")

        # Data confidence across positions.
        confs = [p["confidence"] for p in sensed["positions"]] or [1.0]
        data_confidence = sum(confs) / len(confs)

        # Ground the rationale in the firm's house views (retrieval depth is policy-configurable).
        from app.core import foundation
        rag_k = int((await foundation.for_agent(ctx.session, ctx.firm, self.key)).get("rag_top_k", 3))
        citations = await knowledge.retrieve(
            ctx.session, ctx.firm.id,
            query=f"rebalancing drift asset allocation {' '.join(sensed['target_weights'])}",
            k=rag_k,
        )

        orders = [_order_dict(o) for o in result.orders]
        # New Zealand (B-728): a set that would take a DIMS mandate outside its investment authority, or further outside
        # it, is not proposed. The optimiser is not sized to the authority, so the run says what stopped it and a person
        # looks at the model against the authority; a break already standing is the limit monitor's.
        if sensed.get("authority"):
            mandate = await ctx.session.get(Mandate, ctx.subject.id)
            outside = await investment_authority.order_refusals(ctx.session, ctx.firm, mandate, orders) if mandate else []
            if outside:
                ctx.run.context = {**(ctx.run.context or {}), "authority_outcome": outside}
                return []
        # B-458: what a running systematic transfer kept back, and what a required sale leaves it.
        required = (await stp_holds.sales(ctx.session, ctx.firm, orders)
                    if any(p.get("transfers") for p in positions) else [])
        result.limitations.extend(stp_holds.sale_words(r, say) for r in required)
        transfer_hold = {"held": result.transfer_held, "sold": required} if result.transfer_held or required else None
        sells = [o for o in orders if o["side"] == "sell"]
        buys = [o for o in orders if o["side"] == "buy"]

        payload = {
            "order_set": orders,
            "mandate": {"name": sensed["mandate"]["name"], "type": sensed["mandate"]["type"]},
            "ips": sensed.get("ips"),
            "summary": {
                "total_value": result.total_value,
                "max_drift": result.max_drift,
                "drift_band": result.drift_band,
                "turnover": result.turnover,
                "turnover_pct": result.turnover_pct,
                "n_sells": len(sells),
                "n_buys": len(buys),
            },
            "current_weights": result.current_weights,
            "target_weights": result.target_weights,
            "drifts": result.drifts,
            "estimated_realised_gain": result.estimated_realised_gain,
            "harvested_losses": result.harvested_losses,
            "cgt_budget": sensed.get("cgt_budget"),
            **({"gain_budget_off": sensed["gain_budget_off"]} if sensed.get("gain_budget_off") else {}),
            "wash_sale": {"applies": bool(washed.get("applies")), "jurisdiction": washed.get("jurisdiction"),
                          "held": [] if india else result.wash_sale_held},
            "currency": ctx.firm.base_currency,
        }
        if sensed.get("licence"):
            payload["licence"] = sensed["licence"]
        if sensed.get("authority"):
            payload["authority"] = sensed["authority"]
        if india:
            position = india["position"]
            payload["india_tax"] = {
                "lot_method": "FIFO", "law": tax_india.LAW, "tax_year": position["tax_year"],
                "taxpayer": position["taxpayer"], "buckets": result.gains_by_bucket,
                **tax_india.proposal_tax(result.gains_by_bucket, position),
                "held": result.wash_sale_held, "conflicts": harvest_guard.conflicts(orders, india["guard"]),
                "flags": harvest_guard.flags(orders, india["guard"]),
                "benefit": {"used": position["benefit_used"], "limit": position["benefit_limit"]},
                "on_exchange": True,
            }
            if position["benefit_used"] > position["benefit_limit"]:
                result.guardrail_breaches.append(
                    f"The year's tax benefit from losses for {position['taxpayer']} is above the "
                    f"{say(position['benefit_limit'])} GAAR threshold. Escalate before harvesting more."
                )
        if campaign:                      # the model-change campaign this proposal carries (B-437)
            from app.aurea_core import model_campaign

            payload["campaign"] = model_campaign.stamp(campaign)
            if result.dropped:            # trades under the campaign's stated minimum, listed and not placed (B-480)
                payload["dropped_trades"] = {"minimum": campaign["minimum_trade"], "trades": result.dropped}
            if sensed.get("new_money"):
                result.limitations.append("New money is not read first for a model-change instruction: its sales are proposed.")
        if sensed.get("gain_budget"):
            payload["gain_budget"] = sensed["gain_budget"]
        # B-438: a scheme sold and another of the same fund house bought is a sale and a purchase for tax, and the run says so.
        if switched := await fund_switches.for_orders(ctx.session, ctx.firm, orders):
            payload["switches"] = switched
        if waiting:                       # free cash, the SIP flow, the months and the suggested redirection (B-435)
            payload["new_money"] = waiting
            if waiting["deferred"]:
                result.limitations.append(f"{new_money.outcome(waiting)}. {waiting['basis_note']}")
        if transfer_hold:
            payload["transfer_hold"] = transfer_hold
        if sensed.get("load_hold"):       # what the mandate's hold on loaded units kept out of this set (B-434)
            payload["load_hold"] = {"reason": sensed["load_hold"].get("reason"), "held": result.load_held}
        if india:                         # each order's exit load, STT, short-term lots and what waiting changes (B-434)
            worked = await frictions.for_orders(ctx.session, firm=ctx.firm, orders=orders)
            if worked:
                payload["frictions"] = worked
        version = sensed.get("model_version")
        if version:       # the approved version these orders were worked to (B-431); act() places nothing if it moves
            payload["model_version"] = version
        if result.schemes:       # drift per scheme of a governed model (B-432)
            payload["scheme_drift"] = result.schemes
        if sensed.get("revision_note"):
            payload["revision_note"] = sensed["revision_note"]
        evidence = {
            "data_confidence": round(data_confidence, 3),
            "cgt_budget": sensed.get("cgt_budget"),
            "guardrail_breaches": result.guardrail_breaches,
            "suitability_gaps": suitability_gaps,
            "capacity_for_loss": capacity,
            "proposed_equity": proposed_equity,
            "limitations": result.limitations,
            "price_source": "Conduit market-data feed (latest close)",
            "n_positions": len(positions),
        }
        if suitability_gaps:
            payload["suitability_gaps"] = suitability_gaps

        rationale = await self._rationale(ctx, sensed, result, citations, waiting, transfer_hold)
        # A gap is not a breach, but it does mean a control could not be applied — so it
        # costs confidence rather than stopping the recommendation.
        penalty = 0.6 if result.guardrail_breaches else (0.85 if suitability_gaps else 1.0)
        confidence = round(min(data_confidence, 0.95) * penalty, 3)

        title = (
            f"Rebalance {sensed['mandate']['name']}: max drift "
            + (f"{result.max_drift:.1%}, outside its IPS bands" if class_bands
               else f"{result.max_drift:.1%} exceeds {result.drift_band:.0%} band")
        ) if result.drifted else f"Sell down {sensed['mandate']['name']}: holdings outside its IPS"
        if campaign:      # one title for the life of the instruction, so a later run brings this one up to date (B-437)
            title = f"Model change for {sensed['mandate']['name']}: {campaign['model']} {campaign['label']}"[:280]
        summary = (
            f"{len(sells)} sell / {len(buys)} buy orders, turnover "
            f"{say(result.turnover)} ({result.turnover_pct:.1%}). Estimated realised gain "
            f"{say(result.estimated_realised_gain)}"
            + (f", harvesting {say(result.harvested_losses)} of losses" if result.harvested_losses else "")
            + "."
        )
        if version:
            summary = f"{summary} Model: {version['model']} {version['label']}."
        if campaign:
            from app.aurea_core import model_campaign

            summary = f"{summary} {model_campaign.words(campaign)}"
        if waiting and waiting["deferred"]:
            summary = (f"{new_money.outcome(waiting)}. {len(buys)} buy / {len(sells)} sell orders, turnover "
                       f"{say(result.turnover)}." + (f" Model: {version['model']} {version['label']}." if version else ""))
        swapped = [f"{o.symbol} for {o.scheme}" if o.model_role else f"{o.symbol} for {o.reason.removeprefix('Substitute for ')}"
                   for o in result.orders if o.model_role == "substitute" or o.reason.startswith("Substitute for ") and not o.model_role]
        if swapped:
            summary = f"{summary} Substitute bought: {', '.join(swapped)}."
        if india_onboarding.applies(ctx.firm):    # an order on an all-sign joint account says who must sign (B-385)
            for account in (await ctx.session.execute(select(Account).where(Account.mandate_id == ctx.subject.id))).scalars().all():
                signers = await india_onboarding.holder_note(ctx.session, ctx.firm, account)
                if signers:
                    summary = f"{summary} {signers}"

        return [RecommendationDraft(
            title=title, summary=summary, rationale=rationale, confidence=confidence, priority=2,
            subject=Subject("mandate", ctx.subject.id, sensed["mandate"]["name"]),
            payload=payload, evidence=evidence, citations=citations,
        )]

    async def _rationale(self, ctx, sensed, result, citations, waiting: dict | None = None,
                         transfer_hold: dict | None = None) -> str:
        drift_lines = "\n".join(
            f"  - {c}: now {result.current_weights.get(c,0):.1%} vs target {result.target_weights.get(c,0):.1%} "
            f"(drift {result.drifts.get(c,0):+.1%})"
            for c in result.target_weights
        )
        say = markets.money_for(ctx.firm)
        india = sensed.get("india")
        if result.schemes:     # a governed model: each scheme against its own target, and what is not bought as it is named
            drift_lines += "\n  By scheme:\n" + "\n".join(
                f"  - {r['symbol'] or r['asset_class']}: now {r['held']:.1%} vs target {r['target']:.1%}, after {r['after']:.1%}"
                + (" (off the model: never added to)" if r["off_model"] else "")
                + (f" ({r['why_text']}" + (f"; substitute {r['substitute']} bought" if r["bought"] == "substitute" else "") + ")"
                   if r["why"] else "")
                for r in result.schemes)
        order_lines = "\n".join(
            f"  - {o.side.upper()} {o.quantity:.12g} {o.symbol} (~{say(o.est_value)}; "
            f"gain {say(o.est_realised_gain)}; {o.reason})"
            for o in result.orders
        )
        research = "\n".join(f"  - [{c['title']}] {c['excerpt'][:200]}" for c in citations) or "  (none)"
        policy = sensed.get("ips")
        version = sensed.get("model_version")
        named = f"the {sensed['model']['name']} model" + (f", approved version {version['label']}" if version else "")
        measured = (f"its accepted IPS (version {policy['version']})" + (f", buying what {named} names" if version else "") if policy
                    else f"{named}, as no IPS is on file")
        banded = sensed.get("class_bands")
        tolerance = "the bands its IPS sets" if banded else f"its {result.drift_band:.0%} tolerance"
        if banded:
            drift_lines += f"\n  Class bands in the IPS: {ips_sleeves.said_bands(banded)}; other classes within the single band"
        fallback = (
            (f"The {sensed['mandate']['name']} mandate has drifted beyond "
             f"{tolerance} against {measured} (max drift {result.max_drift:.1%}). The proposed "
             f"order set realigns the portfolio to target while managing tax: estimated realised "
             if result.drifted else
             f"The {sensed['mandate']['name']} mandate holds positions its IPS does not allow. The proposed order set "
             f"brings them back inside it while managing tax: estimated realised ")
            + f"gain {say(result.estimated_realised_gain)}"
            + (f", with {say(result.harvested_losses)} of losses harvested" if result.harvested_losses else "")
            + f", on {say(result.turnover)} turnover. "
            + ("Lots are relieved first-in first-out, as the law requires for demat holdings, and tax is "
               "worked out for this taxpayer alone. " if india else
               "Tax lots were selected losses-first to minimise the tax cost. ")
            + "The adviser should review and approve, modify or dismiss."
        )
        revision = ""
        if sensed.get("revision_note"):
            revision = (f"\n\nThis is a REVISED proposal. The adviser asked: \"{sensed['revision_note']}\". "
                        "Open the rationale by acknowledging how this revision reflects that request.")
        prompt = (
            "Draft a concise, plain-language rationale (2 short paragraphs) for the following "
            "rebalancing recommendation, for an adviser to review. Explain WHY (drift vs target) "
            + ("and HOW tax was managed (first-in first-out relief, which the law fixes, and which tax "
               "bucket the gains fall in; never say a lot was chosen). Ground it in "
               if india else "and HOW tax was managed (lot selection, loss harvesting, CGT budget). Ground it in ") +
            "the firm research excerpts where relevant and reference them by title."
            + revision + "\n\n"
            f"Mandate: {sensed['mandate']['name']} ({sensed['mandate']['type']})\n"
            f"Targets measured against: {measured}\n"
            f"Allocation drift:\n{drift_lines}\n\n"
            f"Proposed orders:\n{order_lines}\n\n"
            f"Estimated realised gain: {say(result.estimated_realised_gain)}; "
            f"harvested losses: {say(result.harvested_losses)}; "
            f"CGT budget: {_budget_words(sensed.get('cgt_budget'), sensed.get('gain_budget'), say)}\n\n"
            f"Firm research excerpts:\n{research}\n"
        )
        if waiting and waiting["deferred"]:      # B-435: no holding is trimmed, so the words must not say one is
            said = f"{new_money.outcome(waiting)}. {new_money.figures(waiting, say)} {waiting['basis_note']}"
            fallback = (f"The {sensed['mandate']['name']} mandate has drifted beyond {tolerance} against {measured} (max drift "
                        f"{result.max_drift:.1%}). {said} Approving adds a task for the adviser and changes no SIP. "
                        "The adviser should review and approve, modify or dismiss.")
            prompt += (f"\nNew money first: {said}\nNo holding is trimmed for being over its band. Say so, give these figures "
                       "as flat-price estimates, and never say a SIP was changed or will change: a redirection is a "
                       "suggestion for the adviser to take to the client.\n")
        elif waiting:
            said = f"{new_money.outcome(waiting)}. {new_money.figures(waiting, say)}"
            fallback = f"{fallback} New money was read first. {said}"
            prompt += f"\nNew money was read first, and the sales above stand. {said}\n"
        if campaign := sensed.get("campaign"):      # B-437: a new model version put to this mandate
            from app.aurea_core import model_campaign

            said = model_campaign.words(campaign)
            fallback = (f"The approved version {campaign['label']} of the {campaign['model']} model is proposed for the "
                        f"{sensed['mandate']['name']} mandate, measured against {measured}. {said} The order set carries what the "
                        f"version replaces, with estimated realised gain {say(result.estimated_realised_gain)} on "
                        f"{say(result.turnover)} turnover. The adviser should review and approve, modify or dismiss.")
            prompt += (f"\nThis proposal carries a model change: {said} Say that the orders move the mandate to the new version, "
                       "whether or not a class is outside its band. Never say the client has been told, asked or has consented.\n")
        if transfer_hold:      # B-458: the words must say what a systematic transfer kept back or will miss
            said = " ".join([*(stp_holds.held_words(r, say) for r in transfer_hold["held"]),
                             *(stp_holds.sale_words(r, say) for r in transfer_hold["sold"])])
            fallback = f"{fallback} {said}"
            prompt += (f"\nSystematic transfers: {said}\nSay this as it is: never say a holding that was held back is sold, "
                       "and never say a transfer was changed or ended.\n")
        return await narrate(ctx, task="advice", system=firm_voice(ctx), prompt=prompt, fallback=fallback)

    async def act(self, ctx: AgentContext, recommendation) -> dict:
        """Execute the approved order set: place it, fill it, and settle it onto the book.

        This used to return {"executed": True} without writing anything, so an approval
        moved no cash, no position and no tax lot — and the next run proposed the same
        trades again. It now creates real orders carrying this recommendation's id, routes
        them to the firm's configured venue, and settles the fills.
        """
        # B-435: the task a held-back sale leaves behind, where approval has not raised it already.
        await self.approved(ctx, recommendation)
        task = (recommendation.payload or {}).get("follow_up_task")
        result = await self._place(ctx, recommendation)
        if task:
            placed = (recommendation.modified_payload or recommendation.payload or {}).get("order_set")
            result["task_id"] = task["task_id"]
            result["note"] = f"{result['note']} {task['note']}" if placed else task["note"]
        return result

    async def approved(self, ctx: AgentContext, recommendation) -> None:
        """At approval, before any consent is asked for the orders: the SIP task (B-435). No SIP is touched."""
        if (recommendation.payload or {}).get("follow_up_task"):
            return
        task = await new_money.raise_follow_up(ctx.session, ctx.firm, recommendation)
        if task:
            recommendation.payload = {**(recommendation.payload or {}), "follow_up_task": task}

    def on_approval(self, rec) -> str:
        """What approving a proposal with no orders does, for the Confirm card."""
        found = (rec.modified_payload or rec.payload or {}).get("new_money")
        return new_money.approval_words(found) if found else "Nothing is placed"

    async def _place(self, ctx: AgentContext, recommendation) -> dict:
        """Place the approved orders, behind every check that can have changed since the proposal."""
        from app.conduit import execution

        payload = recommendation.modified_payload or recommendation.payload or {}
        order_set = payload.get("order_set", [])
        if not order_set:
            return {"executed": False, "note": "No orders in the approved set."}

        # A proposal can wait days for its approval, and another account in the household may have
        # traded meanwhile. The set is sized as a whole - a held sale funds a buy - so nothing is
        # placed rather than part of it; a fresh run re-sizes around whatever changed.
        mandate = await ctx.session.get(Mandate, ctx.subject.id) if ctx.subject.type == "mandate" else None
        if mandate is not None:
            if mandate.exit_hold:
                return {"executed": False, "note": "Nothing was placed: this mandate has gone on hold since this was proposed."}
            refused = await consent.blocked(ctx.session, firm=ctx.firm, rec=recommendation)
            if refused:
                return {"executed": False, "note": refused}
            off_shelf, _ = await shelf.order_refusals(ctx.session, ctx.firm, mandate, order_set)
            if off_shelf:
                return {"executed": False, "note": f"Nothing was placed: {' '.join(off_shelf)} Run the agent again for a fresh set."}
            # A mandate that holds loaded units (B-434): the hold may be newer than the set, or the set modified.
            loaded = await frictions.hold_conflicts(ctx.session, ctx.firm, mandate, order_set)
            if loaded:
                return {"executed": False, "note": f"Nothing was placed: {' '.join(loaded)} Run the agent again for a fresh set."}
            # A systematic transfer may be newer than the set (B-458): the rebalancer sells nothing it draws from.
            drawn = await stp_holds.refusals(ctx.session, ctx.firm, recommendation, order_set)
            if drawn:
                return {"executed": False, "note": f"Nothing was placed: {' '.join(drawn)} Run the agent again for a fresh set."}
            # The taxpayer's gain budget again (B-433): a consent can take days, and other sales use the same budget.
            over = await gain_budget.refusal(ctx.session, ctx.firm, recommendation, orders=order_set)
            if over:
                return {"executed": False, "note": f"Nothing was placed: {over} Run the agent again for a fresh set."}
            # Worked to the model version in force when it was proposed (B-431). The stamp comes from the agent's own
            # payload, so a modification cannot lose it.
            stale = await model_governance.moved_on(ctx.session, firm_id=ctx.firm.id, mandate=mandate,
                                                    stamped=(recommendation.payload or {}).get("model_version"))
            if stale:
                return {"executed": False, "note": f"Nothing was placed: {stale}. Run the agent again for a fresh set."}
            # Sized to the terms in force when it was proposed. The stamp comes from the agent's own
            # payload, so a modification cannot lose it.
            newer = await ips.moved_on(ctx.session, mandate, (recommendation.payload or {}).get("ips"))
            if newer:
                return {"executed": False,
                        "note": (f"Nothing was placed: IPS version {newer.version} has been recorded since this was "
                                 f"proposed. Run the agent again for a fresh set.")}
            # New Zealand (B-727, B-728): the DIMS track still open, the set sized to the authority still in force, and a
            # modified set still inside it. A price may carry a set a little further between proposal and approval.
            closed = await dims_gate.mandate_refusal(ctx.session, ctx.firm, mandate)
            if closed:
                return {"executed": False, "note": f"Nothing was placed: {closed}"}
            if investment_authority.applies(ctx.firm, mandate):
                granted = await investment_authority.moved_on(ctx.session, mandate, (recommendation.payload or {}).get("authority"))
                if granted:
                    return {"executed": False,
                            "note": (f"Nothing was placed: investment authority version {granted.version} has been recorded "
                                     f"since this was proposed. Run the agent again for a fresh set.")}
                outside = await investment_authority.order_refusals(ctx.session, ctx.firm, mandate, order_set,
                                                                    slack=investment_authority.WORSE_BY)
                if outside:
                    return {"executed": False, "note": f"Nothing was placed: {' '.join(outside)} Run the agent again for a fresh set."}
            # A modified set, or a fact recorded since, may leave a purchase outside a sleeve limit or the credit floor (B-429).
            widened = await ips.purchases_widen(ctx.session, mandate, firm=ctx.firm, orders=order_set)
            if widened:
                return {"executed": False, "note": f"Nothing was placed: {' '.join(widened)} Run the agent again for a fresh set."}
            household_id = await wash_sale.household_of(ctx.session, mandate)
            household = await ctx.session.get(Household, household_id) if household_id else None
            if harvest_guard.applies(ctx.firm, household.values if household else None):
                rules = await harvest_guard.guard(ctx.session, ctx.firm, mandate, today=firm_time.today(ctx.firm))
                barred = harvest_guard.conflicts(order_set, rules)
                if barred:
                    names = ", ".join(sorted({c["symbol"] for c in barred}))
                    return {"executed": False, "harvest_guard_held": barred,
                            "note": (f"Nothing was placed: {names} is barred by the harvest guard since this was "
                                     f"proposed. Run the agent again for a fresh set.")}
            clash = wash_sale.conflicts(order_set, await wash_sale.guard(ctx.session, ctx.firm, mandate))
            if clash:
                names = ", ".join(sorted({c["symbol"] for c in clash}))
                return {"executed": False, "wash_sale_held": clash,
                        "note": (f"Nothing was placed: {names} would now be a wash sale, because of a trade in "
                                 f"the household since this was proposed. Run the agent again for a fresh set.")}

        result = await execution.execute_order_set(
            ctx.session, firm=ctx.firm, order_set=order_set,
            recommendation_id=recommendation.id,
            mandate_id=ctx.subject.id if ctx.subject.type == "mandate" else None,
            actor="adviser",
        )
        # "executed" means the book moved, not that a message was sent.
        result["executed"] = result["orders_settled"] > 0
        result["note"] = result.get("note") or (
            f"{result['orders_settled']} of {result['orders_created']} order(s) filled and "
            f"settled via '{result['venue']}'"
            + ("" if result["reaches_market"] else " (paper venue — real prices and real "
                                                   "book entries, but no market was reached)")
            + (f". {result['orders_failed']} could not be executed."
               if result["orders_failed"] else ".")
            + execution.breaks_said(result["breaks"])
        )
        return result

    async def rollback(self, ctx: AgentContext, recommendation) -> dict:
        """Cancel what has not executed. A filled order is offset, never reversed."""
        from sqlalchemy import select

        from app.aurea_core import orders as order_engine
        from app.models.trading import Order

        withdrawn = await new_money.withdraw_follow_up(ctx.session, recommendation)     # B-435
        rows = (await ctx.session.execute(
            select(Order).where(Order.recommendation_id == recommendation.id)
        )).scalars().all()
        if not rows:
            return {"reversed": bool(withdrawn and "taken off" in withdrawn), "orders_recalled": 0,
                    "note": " ".join(filter(None, ("No orders were ever raised for this recommendation.", withdrawn)))}

        cancelled, already_filled, broken = 0, 0, 0
        for order in rows:
            outcome = await order_engine.cancel(
                ctx.session, order, actor="adviser", note="recommendation rolled back")
            if outcome.get("cancelled"):
                cancelled += 1
            elif order_engine.is_break(order):
                broken += 1
            elif str(order.status) == "filled":
                already_filled += 1

        note = f"{cancelled} order(s) cancelled before execution."
        if already_filled:
            note += (f" {already_filled} had already filled and settled — those positions "
                     f"remain on the book and can only be offset by a further order, not "
                     f"reversed.")
        if broken:
            note += (f" {broken} filled at the venue and the book refused them: that settlement break stays for operations, "
                     f"and rolling back does not clear it.")
        return {"reversed": cancelled > 0, "orders_recalled": cancelled, "already_filled": already_filled,
                **({"settlement_breaks": broken} if broken else {}), "note": " ".join(filter(None, (note, withdrawn)))}


def _budget_words(budget, taxpayer: dict | None = None, say=None):
    """What the rationale's prompt is told. With none on file the model must not name or assume one."""
    if taxpayer and taxpayer.get("amount") is not None:
        return (f"{say(budget)} of gain left for this proposal, from {taxpayer['taxpayer']}'s {say(taxpayer['amount'])} budget for "
                f"{taxpayer['tax_year']}: {say(taxpayer['used'])} used and {say(taxpayer['pending'])} awaiting consent or settlement")
    return "none on file; do not name or assume one" if budget is None else budget


def _order_dict(o) -> dict:
    of_model = {k: v for k, v in (("model_role", o.model_role), ("scheme", o.scheme),         # a governed model only (B-432)
                                  ("load_exempt", o.load_exempt),                               # a hold on loaded units only (B-434)
                                  ("transfer_exempt", o.transfer_exempt)) if v}                 # an STP's source only (B-458)
    return {
        **of_model,
        "side": o.side, "symbol": o.symbol, "name": o.name, "instrument_id": o.instrument_id,
        "asset_class": o.asset_class, "quantity": o.quantity, "est_price": o.est_price,
        "est_value": o.est_value, "account_id": o.account_id, "custodian": o.custodian,
        "est_realised_gain": o.est_realised_gain, "reason": o.reason, "gain_buckets": o.gain_buckets,
    }
