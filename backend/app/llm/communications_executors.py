"""The conversation's tools for the communications record (B-572).

Mixed into ``ToolExecutors``. Every card is the module's ``prepare_*``: every check the write makes, nothing written.
"""
from __future__ import annotations

from typing import Any

COMMS_TOOLS = ("read_communications", "record_off_channel_advice", "attest_communications", "set_aside_communication",
               "set_communication_attestation_cycle")
RECORD_TERMS = ("household_id", "channel", "happened_on", "advised", "stored_form", "stored_at", "person_id", "given_by",
                "recommendation_id")
ATTEST_TERMS = ("answer", "period_from", "period_to", "exceptions")
ASIDE_TERMS = ("reference", "reason")
CYCLE_TERMS = ("months", "source", "reason")
_WRITES = {"record_off_channel_advice": ("record", "prepare_record", RECORD_TERMS),
           "attest_communications": ("attest", "prepare_attestation", ATTEST_TERMS),
           "set_aside_communication": ("set_aside", "prepare_set_aside", ASIDE_TERMS),
           "set_communication_attestation_cycle": ("set_cycle", "prepare_cycle", CYCLE_TERMS)}


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


class CommunicationsExecutors:
    """Needs the host's session, role, user_id, _firm() and _own_household()."""

    def _communications_map(self) -> dict:
        return {k: getattr(self, k) for k in COMMS_TOOLS}

    async def _comms(self, call):
        from app.aurea_core import communications as engine
        from app.llm.executors import ExecutorError
        from app.models.identity import User

        try:
            return await call(engine, await self._firm(), await self.session.get(User, self.user_id))
        except engine.CommsError as exc:
            raise ExecutorError(str(exc))

    async def read_communications(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import communications as engine

        household = (await self._own_household(inputs["household_id"])).id if inputs.get("household_id") else None
        result = await self._comms(lambda e, firm, actor: e.overview(self.session, firm, self.role, actor=actor,
                                                                     household_id=household))
        result["message"] = engine.said(result)
        return result

    async def _comms_write(self, tool_key: str, inputs: dict) -> dict[str, Any]:
        name, _, keys = _WRITES[tool_key]
        result = await self._comms(lambda e, firm, actor: getattr(e, name)(self.session, firm, self.role, actor=actor,
                                                                           **_terms(inputs, keys)))
        done = f"Recorded as {result['recorded']}." if result.get("recorded") else "The attestation cycle is recorded."
        result["message"] = f"{done} Nothing is blocked, nothing is sent and the client is not told."
        return result

    async def record_off_channel_advice(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._comms_write("record_off_channel_advice", inputs)

    async def attest_communications(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._comms_write("attest_communications", inputs)

    async def set_aside_communication(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._comms_write("set_aside_communication", inputs)

    async def set_communication_attestation_cycle(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._comms_write("set_communication_attestation_cycle", inputs)

    async def _communications_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import communications as engine
        from app.aurea_core import firm_time

        def day(value):
            from datetime import date

            if not value:
                return None
            return firm_time.spoken(date.fromisoformat(value) if isinstance(value, str) else value)

        name = _WRITES[tool_key][1]
        keys = _WRITES[tool_key][2]
        if name == "prepare_cycle":
            async def cycle_card(e, firm, actor):
                return e.prepare_cycle(firm, self.role, **_terms(inputs, keys))

            p = await self._comms(cycle_card)
            was = f"every {p['was']['months']} months" if p["was"] else "none recorded"
            return [("Attestation cycle", f"every {p['months']} months" if p["months"] else "none"), ("Now", was),
                    ("Stated in", p["source"]), ("Why", p["reason"]), ("Blocks", "Nothing")]
        p = await self._comms(lambda e, firm, actor: getattr(e, name)(self.session, firm, self.role, actor=actor,
                                                                      **_terms(inputs, keys)))
        if tool_key == "record_off_channel_advice":
            paperwork = {"complete": "Complete", "incomplete": "Incomplete today: recorded all the same"}.get(p["paperwork"])
            return [("Entry", p["reference"]), ("Client", p["household"].name),
                    ("Person", p["person"].full_name if p["person"] else None), ("Channel", engine.CHANNELS[p["channel"]]),
                    ("Given on", day(p["happened_on"])), ("Given by", p["giver"].full_name), ("Advised", p["advised"]),
                    ("Copy", engine.FORMS[p["stored_form"]]), ("Kept at", p["stored_at"]),
                    ("Advice file", "Tied to a recommendation" if p["recommendation"] else "Not tied"),
                    ("Paperwork before advice", paperwork), ("Keep until at least", day(p["keep_until"]))]
        if tool_key == "attest_communications":
            return [("Entry", p["reference"]), ("Period", f"{day(p['period_from'])} to {day(p['period_to'])}"),
                    ("Your answer", engine.ANSWERS[p["answer"]]), ("Not on record", p["exceptions"]),
                    ("Your records for the period", str(p["records_on_file"])), ("Keep until at least", day(p["keep_until"]))]
        row = p["row"]
        what = (f"Attestation by {row.user_name}" if p["reference"].startswith("ATT-")
                else f"{engine.CHANNELS[row.channel]} of {day(row.happened_on)}, {row.given_by}")
        return [("Entry", p["reference"]), ("Is", what), ("Why", p["reason"]), ("The entry", "Kept, marked set aside")]
