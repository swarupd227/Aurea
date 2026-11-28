"""The conversation's tools for the scheme screen (B-445): read the measures, record a scheme's portfolio from a
disclosure, and record what the screen reads a scheme against. Mixed into ``ToolExecutors`` (app/llm/executors.py),
which registers the tools and asks this for their Confirm cards. Every card is the module's ``prepare``: every check
the write makes, nothing written. ``ExecutorError`` is imported where it is raised, because executors.py imports this.
"""
from __future__ import annotations

from typing import Any

SCREEN_TOOLS = ("read_scheme_screen", "record_scheme_portfolio", "record_scheme_basis")
PORTFOLIO_TERMS = ("symbol", "document", "as_of", "cap_split", "holdings")
BASIS_TERMS = ("symbol", "document", "as_of", "reference", "limits")


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


def _pct(value: float) -> str:
    return f"{round(value * 100, 1):g}%"


def summary(result: dict) -> str:
    """One scheme's screen in a few sentences for the model: what can be read, and why the rest cannot."""
    from app.aurea_core import scheme_screen as screen

    history = result["history"]
    said = [f"{result['symbol']}: " + (f"{history['month_ends']} month-end(s) of real history, {history['first']} to {history['last']}."
                                       if history["month_ends"] else "no month-end of real history is held.")]
    ref = result["reference"]
    said.append(f"Reference: {ref['name']} ({ref['symbol']}), an instrument named for this scheme, not a benchmark." if ref
                else "No reference is named, so nothing is compared.")
    for window in result["windows"]:
        years, roll, fall, capture = window["years"], window["rolling"], window["drawdown"], window["capture"]
        parts = []
        if roll["assessed"]:
            text = (f"rolling median {_pct(roll['median'])} a year over {roll['windows']} windows "
                    f"(low {_pct(roll['low'])}, high {_pct(roll['high'])})")
            against = roll["against"]
            if against and against["assessed"]:
                text += (f", ahead of the reference in {against['ahead']} of {against['windows']} windows both cover "
                         f"(medians {_pct(against['median'])} and {_pct(against['reference_median'])})")
            parts.append(text)
        if fall["assessed"]:
            parts.append(f"deepest fall {_pct(fall['depth'])}")
        if capture["assessed"]:
            parts.append(f"downside capture {_pct(capture['capture'])} over {capture['down_months']} falling months")
        unread = [f"{what} ({m['reason']})" for what, m in (("rolling", roll), ("drawdown", fall), ("downside capture", capture))
                  if not m["assessed"]]
        if unread:
            parts.append("not assessed: " + ", ".join(unread))
        if window["predates_manager"]:
            parts.append("starts before the recorded manager took over")
        said.append(f"{years}-year: " + "; ".join(parts) + ".")
    drift = result["drift"]
    if drift["outside"]:
        said.append("Outside a recorded limit: " + "; ".join(
            f"{screen.BUCKETS[o['bucket']]} {_pct(o['share'])} against {screen.BOUNDS[o['bound']]} {_pct(o['limit'])}, "
            f"disclosures from {o['since']} to {o['as_of']}" for o in drift["outside"]) + ".")
    elif drift["assessed"]:
        said.append(f"The disclosure of {drift['as_of']} is within every recorded limit it states a share for"
                    + (f"; {drift['not_stated']} limit(s) have no share stated." if drift["not_stated"] else "."))
    else:
        said.append(f"Style drift not assessed: {drift['reason']}.")
    if result["manager"]["reason"]:
        said.append(f"Tenure: {result['manager']['reason']}.")
    if not result["expense"]["assessed"]:
        said.append(f"Expense trend not assessed: {result['expense']['reason']}.")
    if history["from_file"]:
        said.append(f"{history['from_file']} date(s) come from a supplied file.")
    return " ".join(said)


class SchemeScreenExecutors:
    """Needs the host's session, firm_id, role, _firm() and _shelf_user()."""

    def _scheme_screen_map(self) -> dict:
        return {k: getattr(self, k) for k in SCREEN_TOOLS}

    async def read_scheme_screen(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import scheme_facts, scheme_screen as screen

        firm = await self._firm()
        if not scheme_facts.applies(firm):
            return {**await screen.overview(self.session, firm), "message": "The scheme screen is read for an Indian firm."}
        if not inputs.get("symbol"):
            result = await screen.overview(self.session, firm)
            result["message"] = (f"{len(result['schemes'])} scheme(s), {result['with_history']} with at least one month-end of real "
                                 f"history, {result['outside']} outside a recorded limit. Listed by symbol: nothing is ranked.")
            return result
        try:
            inst = await screen.find_scheme(self.session, firm_id=self.firm_id, ref=inputs.get("symbol"))
        except screen.ScreenError as exc:
            raise _error(exc)
        result = await screen.view(self.session, firm, inst)
        result["message"] = summary(result)
        return result

    async def record_scheme_portfolio(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import scheme_screen as screen

        firm = await self._firm()
        try:
            ready = await screen.record_portfolio(self.session, firm, self.role, by=await self._shelf_user(),
                                                  **_terms(inputs, PORTFOLIO_TERMS))
        except screen.ScreenError as exc:
            raise _error(exc)
        result = await screen.view(self.session, firm, ready["instrument"])
        result["message"] = "Recorded from the disclosure. No shelf decision, holding or order is changed. " + summary(result)
        return result

    async def record_scheme_basis(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import scheme_screen as screen

        firm = await self._firm()
        try:
            ready = await screen.record_basis(self.session, firm, self.role, by=await self._shelf_user(), **_terms(inputs, BASIS_TERMS))
        except screen.ScreenError as exc:
            raise _error(exc)
        result = await screen.view(self.session, firm, ready["instrument"])
        said = ["Recorded."]
        if ready["outranked"]:
            said.append(f"A later document already states the {' and '.join(ready['outranked'])}, so that stands.")
        result["message"] = " ".join(said) + " " + summary(result)
        return result

    async def _scheme_screen_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, scheme_screen as screen

        firm = await self._firm()
        try:
            if tool_key == "record_scheme_portfolio":
                p = await screen.prepare_portfolio(self.session, firm, self.role, **_terms(inputs, PORTFOLIO_TERMS))
                inst = p["instrument"]
                rows: list[tuple[str, Any]] = [("Scheme", f"{inst.symbol} · {inst.name}"), ("Document", p["document"]),
                                               ("Stated for", firm_time.spoken(p["as_of"]))]
                if p["cap_split"]:
                    rows.append(("Split", screen.say_split(p["cap_split"])))
                if p["holdings"]:
                    rows.append(("Holdings", " · ".join(f"{h['name']}{' (' + h['isin'] + ')' if h['isin'] else ''} "
                                                        f"{round(h['weight'] * 100, 2):g}%" for h in p["holdings"])))
                for x in p["against"]:
                    rows.append((f"{screen.BUCKETS[x['bucket']]} {screen.BOUNDS[x['bound']]} {round(x['share'] * 100, 2):g}%",
                                 screen.STATES[x["state"]]))
                if p["replaces"] is not None:
                    rows.append(("Replaces", f"The record of the same date, from {p['replaces'].document}. It stays on file"))
                rows.append(("Changes", "What the scheme screen reads; no shelf decision, holding or order"))
                return rows
            p = await screen.prepare_basis(self.session, firm, self.role, **_terms(inputs, BASIS_TERMS))
            inst = p["instrument"]
            rows = [("Scheme", f"{inst.symbol} · {inst.name}"), ("Document", p["document"]), ("Dated", firm_time.spoken(p["as_of"]))]

            def named(ref):
                return f"{ref.symbol} · {ref.name}" if ref is not None else "None named"

            def stands(what: str, new: str, old: str) -> str:
                if what in p["outranked"]:
                    return f"{new}. Kept on record; {old} stands, from a later document"
                return f"{old} becomes {new}" if old != new else new

            if p["states_reference"]:
                rows.append(("Reference", stands("reference", named(p["reference"]), named(p["before_reference"]))))
                if p["reference"] is not None:
                    n = p["reference_month_ends"]
                    rows.append(("Reference history", f"{n} month-end(s) of real history held" if n
                                 else "No real history held, so comparisons read not assessed"))
                if "reference" not in p["outranked"]:
                    rows.append(("Held away", "Holdings of this scheme held elsewhere are compared with this reference"
                                 if p["reference"] is not None else "Holdings of this scheme held elsewhere go back to the class reference"))
            if p["limits"] is not None:
                rows.append(("Limits", stands("limits", screen.say_limits(p["limits"]), screen.say_limits(p["before_limits"] or []))))
            rows.append(("Changes", "What the scheme is read against; no shelf decision, holding or order"))
            return rows
        except screen.ScreenError as exc:
            raise _error(exc)
