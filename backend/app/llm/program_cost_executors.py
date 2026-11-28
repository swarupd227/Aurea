"""The conversation's tools for what each program costs a year (B-441): lay the programs side by side for one household,
and record a program's cost document.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card
in ``preview_change``. The card is the module's ``prepare_quote``: every check the write makes, nothing written.
``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

PROGRAM_COST_TOOLS = ("compare_program_costs", "record_program_quote")
_COMPARE = ("household_id", "amount", "model", "lines", "years")


def _error(exc):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def kept_rows(costs: dict) -> list[str]:
    """Each column of a comparison in a few words, for the Confirm card that keeps it with a selection."""
    from app.aurea_core import markets

    out = []
    for s in costs.get("stacks") or []:
        name = s["title"] + (f" ({s['provider']})" if s["provider"] and s["key"].startswith("quote:") else "")
        figure = "not assessed" if s["total"] is None else (
            f"{markets.money(s['total'], costs['currency'])} a year" + (" before any performance fee" if s["total_note"] else ""))
        out.append(f"{name}: {figure}")
    return out


def _yes_no(value: Any) -> str:
    return "Yes" if str(value).strip().lower() in ("true", "yes", "1") else "No"


class ProgramCostExecutors:
    """Needs the host's session, firm_id, role and _shelf_user()."""

    def _program_cost_map(self) -> dict:
        return {k: getattr(self, k) for k in PROGRAM_COST_TOOLS}

    async def compare_program_costs(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import program_costs as pc

        # The gateway checks the catalogue's roles; this re-checks.
        if str(self.role) not in pc.READERS:
            raise _error(pc.REFUSED_READER)
        if not inputs.get("household_id"):
            raise _error("Name the household: the costs are laid out for one household at a time.")
        try:
            return await pc.compare(self.session, self.firm_id, **{k: inputs.get(k) for k in _COMPARE})
        except pc.CostError as exc:
            raise _error(exc)

    async def record_program_quote(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import program_costs as pc

        if str(self.role) not in pc.RECORDERS:
            raise _error(pc.REFUSED_ROLE)
        try:
            quote = await pc.record_quote(self.session, self.firm_id, recorded_by=await self._shelf_user(), role=str(self.role),
                                          **{k: inputs.get(k) for k in pc.TERM_KEYS})
        except pc.CostError as exc:
            raise _error(exc)
        whose = quote["household"] or "any client"
        result = {"applies": True, "quote": quote, "household_id": quote["household_id"],
                  "message": (f"{quote['program_label']}: {quote['provider']}'s cost document of {quote['as_of']} recorded for {whose}. It places "
                              "nothing and sends nothing; a version of a selection already on file keeps the comparison it was recorded with."
                              + (f" {quote['offered_note']}." if quote["offered_note"] else ""))}
        return result

    async def _program_quote_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What the Confirm card names, refused for the reasons recording it would be refused."""
        from app.aurea_core import firm_time, markets, program_costs as pc

        if str(self.role) not in pc.RECORDERS:
            raise _error(pc.REFUSED_ROLE)
        try:
            r = await pc.prepare_quote(self.session, self.firm_id, role=str(self.role), **{k: inputs.get(k) for k in pc.TERM_KEYS})
        except pc.CostError as exc:
            raise _error(exc)
        ccy = r["firm"].base_currency or "INR"

        def charge(pct, amount) -> str:
            parts = [f"{pct:g}% a year" if pct is not None else None, f"{markets.money(amount, ccy, dp=2)} a year" if amount is not None else None]
            return " and ".join(p for p in parts if p) or "Not recorded: this program's total will read not assessed"

        rows: list[tuple[str, Any]] = [
            ("For", r["household"].name if r["household"] else "Every client"), ("Program", r["label"]),
            ("Plans", pc.PLAN_TEXT[r["plan"]] if r["plan"] else None), ("Provider", r["provider"]), ("Product", r["product"])]
        if r["program"] in pc.QUOTED_PROGRAMS:
            rows.append(("Management fee or expense ratio", charge(r["fixed_pct"], r["fixed_amount"])))
        rows.append(("Custody", charge(r["custody_pct"], r["custody_amount"])))
        rows.append((r["other_label"] or "Other charges", charge(r["other_pct"], r["other_amount"])))
        if r["program"] in pc.QUOTED_PROGRAMS:
            stated = [f"{r['performance_pct']:g}%" if r["performance_pct"] is not None else None,
                      f"hurdle {r['hurdle_pct']:g}%" if r["hurdle_pct"] is not None else None,
                      None if r["high_water_mark"] is None else ("high-water mark" if r["high_water_mark"] else "no high-water mark"),
                      r["performance_terms"]]
            rows.append(("Performance fee", ", ".join(s for s in stated if s) or "Not recorded: this program's total will read not assessed"))
            rows.append(("Advice fee beside it", _yes_no(r["advice_fee_applies"])))
            rows.append(("Pays a third party", _yes_no(r["pays_third_party"])))
            ok, why = pc.offered(r["firm"], r["pays_third_party"])
            if not ok:
                rows.append(("Offered", why))
        rows += [("Exit terms", r["exit_terms"] or "Not recorded"), ("Document", r["document"]), ("Dated", firm_time.spoken(r["as_of"]))]
        if r["before"] is not None:
            rows.append(("Stands over", f"The document of {firm_time.spoken(r['before'].as_of)}"))
        rows.append(("Changes", "Adds a cost document; edits nothing, places no order and sends nothing to the client"))
        return [(label, value) for label, value in rows if value not in (None, "")]
