"""The conversation's tools for personal data (B-609, B-610, B-615): the firm's privacy notice, the register of requests a
person makes about their own data, and the exports.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm cards in
``preview_change``. ``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

DATA_PROTECTION_TOOLS = ("record_data_notice", "read_data_requests", "record_data_request", "read_data_exports")
_REQUEST = ("kind", "made_by", "capacity", "channel", "evidence", "summary", "nominee_name", "due_basis")
_STEP = ("reference", "step", "outcome", "note", "evidence", "owner_email")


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

    # -- The data request register (B-610) --
    async def _data_user(self):
        from app.aurea_core import data_requests
        from app.models.identity import User

        user = await self.session.get(User, self.user_id)
        if user is None or user.firm_id != self.firm_id or str(user.role) != str(self.role):
            raise _error(data_requests.REFUSED_RECORD)
        return user

    def _data_request_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.llm.executors import _parse_uuid

        return {**{k: inputs.get(k) for k in _REQUEST},
                "household_id": _parse_uuid(inputs["household_id"], "household_id") if inputs.get("household_id") else None,
                "received_on": self._exit_day(inputs.get("received_on"), "received_on"), "due_on": self._exit_day(inputs.get("due_on"), "due_on")}

    def _data_step_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {**{k: inputs.get(k) for k in _STEP}, "on": self._exit_day(inputs.get("on"), "on")}

    @staticmethod
    def _is_step(inputs: dict[str, Any]) -> bool:
        return bool(inputs.get("reference") or inputs.get("step"))

    async def read_data_requests(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import data_requests
        from app.llm.executors import _parse_uuid

        try:
            result = await data_requests.for_firm(
                self.session, await self._firm(), role=self.role, reference=inputs.get("reference"),
                household_id=_parse_uuid(inputs["household_id"], "household_id") if inputs.get("household_id") else None)
        except data_requests.DataRequestError as exc:
            raise _error(exc)
        result["message"] = data_requests.said(result)
        return result

    async def record_data_request(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import data_requests

        try:
            if self._is_step(inputs):
                result = await data_requests.record_step(self.session, await self._firm(), await self._data_user(), **self._data_step_args(inputs))
            else:
                result = await data_requests.record(self.session, await self._firm(), await self._data_user(), **self._data_request_args(inputs))
        except data_requests.DataRequestError as exc:
            raise _error(exc)
        one = result["requests"][0]
        result["message"] = f"Recorded. {one['reference']} is {one['state_label'].lower()}. " + result["clock"]["label"] + "."
        return result

    async def _data_request_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import data_requests, firm_time

        firm = await self._firm()
        try:
            if self._is_step(inputs):
                r = await data_requests.prepare_step(self.session, firm, role=self.role, **self._data_step_args(inputs))
                row = r["request"]
                return [("Request", f"{row.reference} · {data_requests.KINDS[row.kind]}"), ("Made by", row.made_by),
                        ("Step", data_requests.STEPS[r["step"]]), ("On", firm_time.spoken(r["on"])),
                        ("Decision", data_requests.OUTCOMES.get(r["outcome"] or "")), ("Rests on", r["note"]),
                        ("Owner", (r["owner"].full_name or r["owner"].email) if r["owner"] else None), ("Evidence", r["evidence"]),
                        ("Changes", r["effect"] + "; the step is not edited after")]
            r = await data_requests.prepare(self.session, firm, role=self.role, **self._data_request_args(inputs))
        except data_requests.DataRequestError as exc:
            raise _error(exc)
        return [("Request", data_requests.KINDS[r["kind"]]), ("Client", r["whose"] or "Not a client on file"), ("Made by", r["made_by"]),
                ("As", data_requests.CAPACITIES[r["capacity"]]), ("Nominee", r["nominee_name"]), ("Arrived", firm_time.spoken(r["received_on"])),
                ("How", r["channel"].replace("_", " ")), ("Asked", r["summary"]), ("Evidence", r["evidence"]),
                ("Due", f"{firm_time.spoken(r['due_on'])} · {r['due_basis']}" if r["due_on"] else "No day recorded; the response time is not assessed"),
                ("Changes", "Adds the request and a task for compliance; it is not edited after, and deletes nothing")]

    # -- Exports of the firm's own records (B-615). Reads only: the file leaves through its route. --
    async def read_data_exports(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import data_export

        try:
            result = await data_export.summary(self.session, await self._firm(), role=self.role)
        except data_export.ExportError as exc:
            raise _error(exc)
        result["message"] = data_export.said(result)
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
        if tool_key == "record_data_request":
            return await self._data_request_preview(inputs)
        raise _error(f"No preview for {tool_key}.")
