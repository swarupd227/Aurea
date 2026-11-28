"""The conversation's tools for rebalancing frictions (B-434): read what trading costs besides tax, and record that a
mandate holds loaded units.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card in
``preview_change``. The card is the module's ``prepare``: every check the write makes, nothing written. ``ExecutorError``
is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select

FRICTION_TOOLS = ("read_sale_frictions", "set_load_hold")
# The people who advise, trade or supervise: the roles the catalogue gives the read.
READERS = ("adviser", "paraplanner", "portfolio_team", "compliance", "operations", "branch_leader", "admin")
_NOT_INDIA = "Exit loads, STT and the 12-month boundary are worked for a household taxed in India."


def _error(exc):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


class FrictionExecutors:
    """Needs the host's session, firm_id, role, _firm() and _shelf_user()."""

    def _friction_map(self) -> dict:
        return {k: getattr(self, k) for k in FRICTION_TOOLS}

    async def _listed_orders(self, mandate, given: list) -> list[dict]:
        """The orders a person named, each on the mandate's account that holds it (a purchase on the first account)."""
        from app.models.graph import Account
        from app.models.portfolio import Holding, Instrument

        accounts = (await self.session.execute(select(Account).where(Account.mandate_id == mandate.id))).scalars().all()
        if not accounts:
            raise _error(f"{mandate.name} has no account.")
        out = []
        for o in given:
            if not isinstance(o, dict):
                raise _error("Each order is {symbol, side, quantity}.")
            symbol, side = str(o.get("symbol") or "").strip(), str(o.get("side") or "sell").strip().lower()
            try:
                units = float(o.get("quantity"))
            except (TypeError, ValueError):
                raise _error(f"{symbol or 'An order'}: the quantity must be a number.")
            if not symbol or side not in ("buy", "sell") or units <= 0:
                raise _error("Each order needs a symbol, a side of buy or sell and a quantity above zero.")
            inst = (await self.session.execute(select(Instrument).where(
                Instrument.firm_id == self.firm_id, Instrument.symbol == symbol))).scalar_one_or_none()
            if inst is None:
                raise _error(f"Unknown instrument symbol: {symbol}")
            holder = (await self.session.execute(
                select(Holding.account_id).where(Holding.instrument_id == inst.id, Holding.account_id.in_([a.id for a in accounts]))
                .order_by(Holding.quantity.desc()).limit(1))).scalar_one_or_none()
            account_id = holder if side == "sell" and holder else accounts[0].id
            out.append({"symbol": symbol, "side": side, "quantity": units, "instrument_id": str(inst.id), "account_id": str(account_id)})
        return out

    async def read_sale_frictions(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import frictions, markets
        from app.models.governance import Recommendation

        if str(self.role) not in READERS:
            raise _error("What a trade costs is read by the firm's staff who advise, trade or supervise.")
        firm = await self._firm()
        rec_id, mandate, orders, source = inputs.get("recommendation_id"), None, None, "holdings"
        try:
            if rec_id:
                try:
                    rec = await self.session.get(Recommendation, uuid.UUID(str(rec_id)))
                except ValueError:
                    rec = None
                if rec is None or rec.firm_id != self.firm_id:
                    raise _error("That is not a proposal on file here. Look it up with read_recommendations and use its id.")
                orders = (rec.modified_payload or rec.payload or {}).get("order_set") or []
                if not orders:
                    raise _error("That proposal places no order.")
                source = "proposal"
                if str(rec.subject_type) == "mandate" and rec.subject_id:
                    mandate = await frictions.mandate_of(self.session, firm, rec.subject_id)
            elif inputs.get("mandate_id"):
                mandate = await frictions.mandate_of(self.session, firm, inputs["mandate_id"])
                if inputs.get("orders"):
                    orders, source = await self._listed_orders(mandate, inputs["orders"]), "orders"
                else:
                    orders = await frictions.holdings_of(self.session, firm, mandate)
            else:
                raise _error("Give a mandate_id, or a recommendation_id for a proposal's orders.")
        except frictions.FrictionError as exc:
            raise _error(exc)
        found = await frictions.for_orders(self.session, firm=firm, orders=orders)
        head = {"applies": found is not None, "source": source, "mandate_id": str(mandate.id) if mandate else None,
                "mandate_name": mandate.name if mandate else None, "hold": frictions.hold_record(mandate) if mandate else None}
        if found is None:
            return {**head, "message": "Nothing to work out: " + (_NOT_INDIA if orders else "the mandate holds nothing.")}
        result = {**head, **found}
        what = {"proposal": "the proposal's orders", "orders": "the orders named",
                "holdings": "selling each holding in full"}[source]
        lines = "; ".join(f"{label}: {value.replace(chr(10), '; ')}"
                          for label, value in frictions.card_rows(found, markets.money_for(firm)) if label != "Basis")
        hold = head["hold"]
        held = ("" if mandate is None else " No setting on loaded units is recorded for this mandate." if hold is None
                else f" This mandate records that loaded units are {'held' if hold['on'] else 'not held'}.")
        result["message"] = (f"{head['mandate_name'] or 'The orders'}, {what}, as of {found['as_of']}. {lines}. {frictions.basis_of(found)}"
                             f" An exit load not on file is not assessed, never nil.{held} Nothing was sold or placed.")
        return result

    async def set_load_hold(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import frictions

        try:
            done = await frictions.set_hold(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                            mandate_id=inputs.get("mandate_id"), hold=inputs.get("hold"), reason=inputs.get("reason"))
        except frictions.FrictionError as exc:
            raise _error(exc)
        mandate = done.pop("mandate")
        result = await self.read_sale_frictions({"mandate_id": str(mandate.id)})
        result["recorded"] = done
        result["message"] = (f"Recorded: loaded units are {'held' if done['on'] else 'no longer held'} on {mandate.name}. "
                             f"Nothing was sold or placed. {result['message']}")
        return result

    async def _load_hold_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What the Confirm card names, refused for the reasons recording it would be refused."""
        from app.aurea_core import firm_time, frictions

        try:
            p = await frictions.prepare_hold(self.session, await self._firm(), self.role, mandate_id=inputs.get("mandate_id"),
                                             hold=inputs.get("hold"), reason=inputs.get("reason"))
        except frictions.FrictionError as exc:
            raise _error(exc)
        say = lambda held: "Held" if held else "Not held"  # noqa: E731
        before = p["before"]

        def loaded(row: dict) -> str:
            days = sorted(x["load_free_on"] for x in row["lots"] if x["load_rate"] and x["load_free_on"])
            free = f", free from {firm_time.spoken(__import__('datetime').date.fromisoformat(days[-1]))}" if days else ", no day frees them"
            return f"{row['symbol']}: {row['exit_load']['loaded_units']:,.12g} units{free}"

        return [("Mandate", p["mandate"].name),
                ("Loaded units", f"{say(before['on']) if before else 'Not recorded'} becomes {say(p['hold'])}"),
                ("Under load now", "\n".join(loaded(r) for r in p["loaded"]) or "None on file"),
                ("Not assessed", "\n".join(f"{r['symbol']}: {r['exit_load']['needs']}" for r in p["unknown"])),
                ("Reason", p["reason"]),
                ("Effect", ("The rebalancer trims only units known to be free of exit load, and holds a scheme with no load on file. "
                            "A sale the IPS or an exclusion requires is not held, and a direct order is flagged, not refused. "
                            if p["hold"] else "The rebalancer trims loaded units as it would any others. ")
                           + "Nothing is sold or placed")]
