"""The conversation's tools for personal data (B-609, B-610, B-615): the firm's privacy notice, the register of requests a
person makes about their own data, and the exports.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm cards in
``preview_change``. ``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

DATA_PROTECTION_TOOLS = ("record_data_notice",)


def _error(message):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(message))


class DataProtectionExecutors:
    """Needs the host's session, firm_id, user_id, role, _firm(), _shelf_user() and _exit_day()."""

    def _data_protection_map(self) -> dict:
        return {k: getattr(self, k) for k in DATA_PROTECTION_TOOLS}

    def _notice_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"version": inputs.get("version"), "effective_on": self._exit_day(inputs.get("effective_on"), "effective_on"),
                "purposes": inputs.get("purposes"), "data_categories": inputs.get("data_categories"), "document": inputs.get("document")}

    async def record_data_notice(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import data_protection

        try:
            result = await data_protection.record_notice(self.session, await self._firm(), by=await self._shelf_user(), role=self.role,
                                                         **self._notice_args(inputs))
        except data_protection.DataProtectionError as exc:
            raise _error(exc)
        result["message"] = "Recorded. " + data_protection.said(result)
        return result

    async def _data_protection_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import data_protection, firm_time

        if tool_key == "record_data_notice":
            try:
                r = await data_protection.prepare_notice(self.session, await self._firm(), role=self.role, **self._notice_args(inputs))
            except data_protection.DataProtectionError as exc:
                raise _error(exc)
            covers = [f"{p['label']} ({data_protection.PROCESSING[p['processing']]})" if p["processing"] else p["label"] for p in r["purposes"]]
            return [("Version", r["version"]), ("In effect from", firm_time.spoken(r["effective_on"])), ("Purposes", "; ".join(covers)),
                    ("Kinds of data", "; ".join(r["data_categories"])), ("Document", r["document"]),
                    ("Lawful basis", "Not assessed: waits for counsel"),
                    ("Changes", "Adds this version; it is not edited after, and changes no consent on file")]
        raise _error(f"No preview for {tool_key}.")
