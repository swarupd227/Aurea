"""The conversation's tools for the transition glidepath, India (B-436): draft it, adopt it, read what was adopted.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card in
``preview_change``. The card is the module's ``prepare_adoption``: every check adopting makes, nothing written.
``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

TRANSITION_TOOLS = ("draft_transition_plan", "adopt_transition_plan", "read_transition_plan")
_DRAFT_TERMS = ("exits", "sell_despite_load", "years")
_SHOWN = 8


def _error(exc):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _terms(inputs: dict, keys) -> dict:
    return {k: (None if inputs.get(k) == "" else inputs.get(k)) for k in keys}


def _adoption_terms(inputs: dict) -> dict:
    out = _terms(inputs, ("household_id", "document", "reason", *_DRAFT_TERMS))
    out["draft_code"] = inputs.get("draft") or None
    return out


def slim(plan: dict) -> dict:
    """A plan as the conversation and its card carry it, without what only the frozen record needs."""
    if "sales" not in plan:
        return plan
    out = {k: v for k, v in plan.items() if k != "positions"}
    out["sales"] = [{k: v for k, v in r.items() if k not in ("buckets", "lots")} for r in plan["sales"]]
    return out


def _pct(value) -> str:
    return "not assessed" if value is None else f"{value * 100:.1f}%"


def _named(rows: list[dict], say_one) -> str:
    return "; ".join(say_one(r) for r in rows[:_SHOWN]) + (f"; and {len(rows) - _SHOWN} more" if len(rows) > _SHOWN else "")


def plan_message(plan: dict, say) -> str:
    """The plan in a few sentences, for the answer."""
    from app.aurea_core import transition

    t = plan["totals"]
    adopted = plan.get("state") == "adopted"
    out = f"{plan['household']}: "
    if not t["sales"]:
        out += "no sale is scheduled. "
    else:
        out += (f"{t['sales']} sale(s) of {t['holdings_sold']} holding(s) over tax year(s) {', '.join(t['years'])}, gain about "
                f"{say(t['gain'])}, tax about {say(t['tax_estimate'])}, exit load {say(t['exit_load'])}"
                + (f" ({t['waited_for_load']} sale(s) wait for a load-free day)" if t["waited_for_load"] else "") + ". ")
    for payer in plan["taxpayers"]:
        for year in payer["years"]:
            if year["sales"]:
                out += f"{payer['taxpayer']} {year['tax_year']}: {transition.say_budget(year, say)}. "
    if plan["first"]:
        out += "First, without a sale: " + _named(plan["first"], lambda r: f"{r['action_label'].lower()} of {r['holding']} ({r['status_label'].lower()})") + ". "
    if plan["left_over"]:
        out += "Left over: " + _named(plan["left_over"], lambda r: f"{r['holding']} ({r['taxpayer']}), {r['units']:,.3f} units: {r['why_label'].lower()}") + ". "
    if plan["not_assessed"]:
        out += "Not assessed, so not scheduled: " + _named(plan["not_assessed"], lambda r: f"{r['holding']} ({', '.join(r['missing'])})") + ". "
    if plan["unclassified"]:
        out += f"{len(plan['unclassified'])} holding(s) held elsewhere are not classified, so are not in the schedule. "
    first, last = plan["exhibit"][0], plan["exhibit"][-1]
    if first["distance_by_line"] is not None:
        out += (f"Distance from model weights, at prices held flat, goes from {_pct(first['distance_by_line'])} today to "
                f"{_pct(last['distance_by_line'])} by {last['quarter']} by model line ({_pct(first['distance_by_class'])} to "
                f"{_pct(last['distance_by_class'])} by asset class); it is not a tracking error. ")
    out += "Estimates; nothing here places an order or approves one."
    if not adopted:
        out += f" Draft code {plan['fingerprint']}: nothing is saved until an adviser adopts it."
    return out


class TransitionExecutors:
    """Needs the host's session, firm_id, role, _firm() and _shelf_user()."""

    def _transition_map(self) -> dict:
        return {k: getattr(self, k) for k in TRANSITION_TOOLS}

    def _transition_reader(self) -> None:
        from app.aurea_core import transition

        # The gateway checks the catalogue's roles; this re-checks, and the module checks the writer again.
        if str(self.role) not in transition.READERS:
            raise _error("A transition plan is read by the firm's staff who advise, trade or supervise.")

    async def draft_transition_plan(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import markets, transition

        self._transition_reader()
        try:
            plan = await transition.draft(self.session, inputs.get("household_id"), firm_id=self.firm_id,
                                          **_terms(inputs, _DRAFT_TERMS))
        except transition.TransitionError as exc:
            raise _error(exc)
        if plan["applies"]:
            plan["message"] = plan_message(plan, markets.money_for(await self._firm()))
        return slim(plan)

    async def read_transition_plan(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import markets, transition

        self._transition_reader()
        try:
            if not inputs.get("household_id"):
                result = await transition.for_firm(self.session, self.firm_id)
                if result["applies"]:
                    names = ", ".join(f"{h['household']} (version {h['version']})" for h in result["households"])
                    result["message"] = f"Adopted transition plans: {names}." if names else "No transition plan is adopted yet."
                return result
            result = await transition.read(self.session, inputs["household_id"], firm_id=self.firm_id)
        except transition.TransitionError as exc:
            raise _error(exc)
        if not result["applies"]:
            return result
        if result["adopted"] is None:
            result["message"] = f"No transition plan is adopted for {result['household']}. draft_transition_plan shows one as it stands."
            return result
        a = result["adopted"]
        moved = result["moved_since"]
        result["message"] = (f"Version {a['version']}, adopted by {a['adopted_by']} on {a['adopted_on']} from: {a['document']}. The figures "
                             f"are as they stood then. " + plan_message(a["plan"], markets.money_for(await self._firm()))
                             + (" Moved since: " + _named(moved, lambda r: f"{r['holding']} ({r['what'].lower()})") + "." if moved else ""))
        result["adopted"] = {**a, "plan": slim(a["plan"])}
        return result

    async def adopt_transition_plan(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import transition

        try:
            result = await transition.adopt(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                            **_adoption_terms(inputs))
        except transition.TransitionError as exc:
            raise _error(exc)
        result["adopted"] = {**result["adopted"], "plan": slim(result["adopted"]["plan"])}
        result["message"] = (f"{result['recorded']} for {result['household']}. The figures are frozen as shown. No order was placed or "
                             "approved, no holding moved and no SIP changed.")
        return result

    async def _transition_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What the Confirm card names, refused for the reasons adopting would be refused."""
        from app.aurea_core import firm_time, markets, transition

        firm = await self._firm()
        say = markets.money_for(firm)
        try:
            p = await transition.prepare_adoption(self.session, firm, self.role, **_adoption_terms(inputs))
        except transition.TransitionError as exc:
            raise _error(exc)
        plan, t = p["plan"], p["plan"]["totals"]
        years = [(f"{payer['taxpayer']}, {y['tax_year']}", transition.say_budget(y, say))
                 for payer in plan["taxpayers"] for y in payer["years"] if y["sales"]]
        codes = sum(1 for r in plan["first"] if r["action"] == "code_change")
        moves = len(plan["first"]) - codes
        first, last = plan["exhibit"][0], plan["exhibit"][-1]
        previous = p["previous"]
        return [("Client", p["household"].name), ("Version", str(p["version"])),
                ("Sales", f"{t['sales']} of {t['holdings_sold']} holding(s), {say(t['value'])}" if t["sales"] else "None scheduled"),
                *[(f"Sale {n}", f"{firm_time.spoken(_day(r['date']))}: {r['taxpayer']}, {r['holding']}, {r['units']:,.3f} units"
                                f"{' (part)' if r['part'] else ''}, gain {say(r['gain'])}, "
                                + ("exit load not recorded" if r["exit_load"] is None else f"exit load {say(r['exit_load'])}"))
                  for n, r in enumerate(plan["sales"][:_SHOWN], 1)],
                ("More sales", f"{len(plan['sales']) - _SHOWN} more, as drafted" if len(plan["sales"]) > _SHOWN else None),
                *years,
                ("First, without a sale", f"{codes} code change(s), {moves} transfer(s)" if plan["first"] else None),
                ("Left over", _named(plan["left_over"], lambda r: f"{r['holding']} ({r['why_label'].lower()})") if plan["left_over"] else "Nothing"),
                ("Not assessed", _named(plan["not_assessed"], lambda r: r["holding"]) if plan["not_assessed"] else None),
                ("Distance from model", f"{_pct(first['distance_by_line'])} today, {_pct(last['distance_by_line'])} by {last['quarter']}"
                 if first["distance_by_line"] is not None else None),
                ("Prices", "Held flat as of today; estimates"),
                ("Replaces", f"Version {previous.version}, adopted {firm_time.spoken(previous.adopted_on)}" if previous else None),
                ("Reason", p["reason"]), ("Document", p["document"]),
                ("Effect", "Freezes these figures as the adopted plan. Places and approves no order, moves no holding or cash, changes "
                           "no SIP, and is not the client's consent to a trade")]


def _day(value: str):
    from datetime import date

    return date.fromisoformat(value)
