"""The conversation's tools for report release checks, return outliers, restatements and delivery evidence (B-513,
`aurea_core/report_release.py`).

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card
in ``preview_change``. Every card is the module's ``prepare*``: every check the write makes, nothing written.
``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

# tool -> (the module's prepare, its write, whether they read who is asking, the inputs taken)
WRITES = {
    "accept_report_prices": ("prepare_acceptance", "accept_prices", True, ("report_id", "reason")),
    "record_return_band": ("prepare_band", "record_band", False, ("strategy_id", "low_pct", "high_pct", "reason")),
    "disposition_return_outlier": ("prepare_disposition", "record_disposition", True,
                                   ("household_id", "mandate_id", "month_end", "disposition", "note")),
    "restate_report": ("prepare_restatement", "restate", True, ("report_id", "tier", "cause")),
    "record_report_delivery": ("prepare_delivery", "record_delivery", True,
                               ("report_id", "channel", "status", "on_date", "recipient", "evidence")),
}
REPORT_RELEASE_TOOLS = ("read_report_release", *WRITES)
_SAID = {
    "accept_report_prices": "Accepted. The report may now be approved.",
    "record_return_band": "Band recorded.",
    "disposition_return_outlier": "Recorded against that month.",
    "restate_report": "Restatement recorded and the released report kept as it was. Nothing was withdrawn or sent.",
    "record_report_delivery": "Delivery evidence recorded. Nothing was sent.",
}


def _error(exc):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


class ReportReleaseExecutors:
    """Needs the host's session, firm_id, user_id, role, _firm() and _me()."""

    def _report_release_map(self) -> dict:
        def write(tool: str):
            async def run(inputs: dict[str, Any]) -> dict[str, Any]:
                return await self._release_write(tool, inputs)

            return run

        return {"read_report_release": self.read_report_release, **{k: write(k) for k in WRITES}}

    async def read_report_release(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import report_release as rr

        if str(self.role) not in rr.READERS:
            raise _error("Release checks are read by the firm's staff.")
        firm = await self._firm()
        try:
            if inputs.get("report_id"):
                out = await rr.report_view(self.session, firm, inputs["report_id"])
                parts = [f"{c['label']}: {c['state'].replace('_', ' ')} ({c['summary']})" for c in out["checks"]]
                out["message"] = f"'{out['title']}' for {out['household_name']}. " + "; ".join(parts) + "."
            elif inputs.get("household_id"):
                out = await rr.household_view(self.session, firm, inputs["household_id"])
                out["message"] = f"Return outliers for {out['household_name']}: {out['checks'][0]['summary']}."
            else:
                out = await rr.overview(self.session, firm)
                out["message"] = "; ".join(
                    f"{m['label']}: " + (f"{m['part']} of {m['whole']}" if m["whole"] else "not assessed")
                    for m in out["measures"]) + f". {len(out['to_work'])} delivery(ies) not proven."
        except rr.ReleaseError as exc:
            raise _error(exc)
        return out

    def _release_given(self, tool: str, inputs: dict) -> dict:
        _, _, asks_who, keys = WRITES[tool]
        given = {k: inputs.get(k) for k in keys}
        return {**given, "user_id": self.user_id} if asks_who else given

    async def _release_write(self, tool: str, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import report_release as rr

        me = await self._me()
        try:
            out = await getattr(rr, WRITES[tool][1])(self.session, await self._firm(), str(self.role),
                                                     by=me.full_name or me.email, **self._release_given(tool, inputs))
        except rr.ReleaseError as exc:
            raise _error(exc)
        out["message"] = _SAID[tool]
        return out

    async def _report_release_preview(self, tool: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What the Confirm card names, refused for the reasons the record would be refused."""
        from app.aurea_core import report_release as rr

        try:
            p = await getattr(rr, WRITES[tool][0])(self.session, await self._firm(), str(self.role),
                                                   **self._release_given(tool, inputs))
        except rr.ReleaseError as exc:
            raise _error(exc)
        if tool == "accept_report_prices":
            return [("Report", p["report"].title), ("Client", p["household"].name), ("Prices accepted", p["check"]["summary"]),
                    ("Reason", p["reason"]), ("Publishes", "Nothing: the report still waits for its approval")]
        if tool == "record_return_band":
            return [("Strategy", p["name"]), ("A month's return, now", p["before"]), ("Becomes", p["after"]),
                    ("Reason", p["reason"]), ("Holds", "Nothing: an outlier is shown, with its disposition")]
        if tool == "disposition_return_outlier":
            o = p["outlier"]
            return [("Client", p["household"].name), ("Accounts", o["accounts"]), ("Month to", o["month_end"]),
                    ("Return", f"{o['return'] * 100:+.2f}%"), ("Band", f"{o['low'] * 100:+.2f}% to {o['high'] * 100:+.2f}%"),
                    ("Money moved in the month", f"{o['net_flow']:,.2f}"),
                    ("Disposition", rr.DISPOSITIONS[p["disposition"]]), ("Found", p["note"]),
                    ("Changes", "No price, holding or ledger line")]
        if tool == "restate_report":
            return [("Report", p["report"].title), ("Client", p["household"].name), ("Period", p["report"].period),
                    ("Tier", p["tier"]), ("Cause", p["cause"]), ("Kept", "The report as released, unchanged"),
                    ("Client can read it", "Yes, until it is withdrawn" if p["with_client"] else "No, withdrawn"),
                    ("Sends", "Nothing")]
        return [("Report", p["report"].title), ("Client", p["household"].name), ("Channel", rr.CHANNELS[p["channel"]]),
                ("Status", rr.STATUSES[p["status"]]), ("On", p["on"].isoformat()), ("To", p["recipient"]),
                ("Evidence", p["evidence"]), ("Sends", "Nothing")]
