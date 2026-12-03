"""The conversation's tools for the quarter-end close (B-514, `aurea_core/quarter_close.py`).

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card
in ``preview_change``. Every card is the module's ``prepare*``: every check the write makes, nothing written.
``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

# tool -> (the module's prepare, its write, whether they read who is asking, the inputs taken)
WRITES = {
    "open_quarter_close": ("prepare_open", "open_close", False, ("quarter", "note")),
    "plan_close_step": ("prepare_step", "plan_step", False, ("quarter", "step", "owner", "due_on", "reason")),
    "draft_quarter_packs": ("prepare_drafts", "draft_packs", True, ("quarter",)),
}
QUARTER_CLOSE_TOOLS = ("read_quarter_close", *WRITES)


def _error(exc):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


class QuarterCloseExecutors:
    """Needs the host's session, user_id, role, _firm() and _me()."""

    def _quarter_close_map(self) -> dict:
        def write(tool: str):
            async def run(inputs: dict[str, Any]) -> dict[str, Any]:
                return await self._close_write(tool, inputs)

            return run

        return {"read_quarter_close": self.read_quarter_close, **{k: write(k) for k in WRITES}}

    async def read_quarter_close(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import quarter_close as qc

        try:
            out = await qc.view(self.session, await self._firm(), str(self.role), quarter=inputs.get("quarter"))
        except qc.CloseError as exc:
            raise _error(exc)
        out["message"] = qc.said(out)
        return out

    def _close_given(self, tool: str, inputs: dict) -> dict:
        _, _, asks_who, keys = WRITES[tool]
        given = {k: inputs.get(k) for k in keys}
        return {**given, "user_id": self.user_id} if asks_who else given

    async def _close_write(self, tool: str, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import quarter_close as qc

        me = await self._me()
        try:
            out = await getattr(qc, WRITES[tool][1])(self.session, await self._firm(), str(self.role),
                                                     by=me.full_name or me.email, **self._close_given(tool, inputs))
        except qc.CloseError as exc:
            raise _error(exc)
        label = out["quarter"]["label"]
        if tool == "open_quarter_close":
            out["message"] = f"The close of {label} is open, for {out['households']} household(s)."
        elif tool == "plan_close_step":
            out["message"] = f"Recorded against the close of {label}."
        else:
            done = out["drafted"]
            out["message"] = (f"{len(done['drafted'])} pack(s) of {label} drafted, each waiting for its adviser. "
                              "Nothing was published or sent."
                              + (f" Not drafted: {', '.join(done['not_drafted'])}." if done["not_drafted"] else "")
                              + (f" {done['more']} more wait for another run." if done["more"] else ""))
        return out

    async def _quarter_close_preview(self, tool: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What the Confirm card names, refused for the reasons the record would be refused."""
        from app.aurea_core import quarter_close as qc

        try:
            p = await getattr(qc, WRITES[tool][0])(self.session, await self._firm(), str(self.role),
                                                   **self._close_given(tool, inputs))
        except qc.CloseError as exc:
            raise _error(exc)
        q = p["quarter"]
        quarter = ("Quarter", f"{q['label']} · {q['from'].isoformat()} to {q['to'].isoformat()}")
        if tool == "open_quarter_close":
            return [quarter, ("Households due a package", len(p["households"])), ("Note", p["note"]),
                    ("Changes", "No bill, report or certificate")]
        if tool == "plan_close_step":
            before = p["before"]
            return [quarter, ("Step", qc.STEPS[p["step"]]),
                    ("Planned now", f"{before.owner_name}, {before.due_on.isoformat()}" if before else "Not planned"),
                    ("Owner", p["owner"].full_name or p["owner"].email),
                    ("Day", f"{p['due_on'].isoformat()} · business day {p['business_day']} ({p['calendar']})"),
                    ("Reason", p["reason"] or "First plan")]
        return [quarter, ("Packs to draft", len(p["households"])), ("Households", ", ".join(n for _, n in p["households"])),
                ("Left for another run", p["more"]), ("Already released or waiting", p["already"]),
                ("Publishes", "Nothing: each waits for its adviser's approval")]
