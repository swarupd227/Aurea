"""The conversation's tools for the regulatory change register (B-560).

Mixed into ``ToolExecutors``. Every card is the module's ``prepare_*``: every check the write makes, nothing written.
"""
from __future__ import annotations

from typing import Any

CHANGE_TOOLS = ("read_regulatory_changes", "record_regulatory_change", "record_regulatory_change_step")
CHANGE_TERMS = ("issuer", "source_reference", "title", "issued_on", "received_on", "effective_on", "document", "owner", "rules",
                "figures")
STEP_TERMS = ("change", "kind", "on", "person", "impact", "due_on", "procedure", "document", "note", "rules", "figures", "owner",
              "step_number")


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


class RegulatoryChangeExecutors:
    """Needs the host's session, role, _firm() and _shelf_user()."""

    def _regulatory_change_map(self) -> dict:
        return {k: getattr(self, k) for k in CHANGE_TOOLS}

    async def _change_call(self, name: str, inputs: dict, keys, **extra) -> Any:
        from app.aurea_core import regulatory_changes as engine
        from app.llm.executors import ExecutorError

        try:
            return await getattr(engine, name)(self.session, await self._firm(), self.role, **_terms(inputs, keys), **extra)
        except engine.ChangeError as exc:
            raise ExecutorError(str(exc))

    async def read_regulatory_changes(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import regulatory_changes as engine

        result = await self._change_call("staff_view", inputs, ("reference",))
        result["message"] = engine.said(result)
        return result

    async def _change_write(self, name: str, inputs: dict, keys) -> dict[str, Any]:
        result = await self._change_call(name, inputs, keys, by=await self._shelf_user())
        result["message"] = f"Recorded on {result['recorded']}. Nothing is blocked and no rule or figure changed."
        for t in result["tasks_raised"]:
            result["message"] += f" A task was raised for {t['to'] or 'nobody in particular'}: {t['title']}."
        return result

    async def record_regulatory_change(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._change_write("record_change", inputs, CHANGE_TERMS)

    async def record_regulatory_change_step(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._change_write("record_step", inputs, STEP_TERMS)

    async def _regulatory_change_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, regulatory_changes as engine

        def day(value):
            return firm_time.spoken(value) if value else None

        if tool_key == "record_regulatory_change":
            p = await self._change_call("prepare_change", inputs, CHANGE_TERMS)
            return [("Entry", p["reference"]), ("Issuer", engine.ISSUERS[p["issuer"]]), ("Their reference", p["source_reference"]),
                    ("Title", p["title"]), ("Dated", day(p["issued_on"])), ("Reached the firm", day(p["received_on"])),
                    ("Takes effect", day(p["effective_on"]) or "No day stated"), ("Document", p["document"]),
                    ("Owner", p["owner"].full_name), ("Rules", ", ".join(p["rules"]) or None),
                    ("Law figures", ", ".join(p["figures"]) or None), ("Task", "Read it, for the owner"), ("Blocks", "Nothing")]
        p = await self._change_call("prepare_step", inputs, STEP_TERMS)
        row, kind = p["row"], p["kind"]
        pairs = [("Change", f"{row.reference}: {row.title}"), ("Now", engine.STATES[p["state"]]), ("Step", engine.STEP_KINDS[kind])]
        if kind == "read":
            pairs += [("Read on", day(p["on"])), ("Read by", p["person"])]
        elif kind == "impact":
            pairs += [("Impact", engine.IMPACTS[p["impact"]]), ("Assessed", day(p["on"]))]
            if p["impact"] == "procedure_change":
                pairs += [("Update due", day(p["due_on"]) or "No day set"), ("Task", "Update the procedure, for the owner")]
        elif kind == "procedure":
            pairs += [("Procedure", p["procedure"]), ("Updated on", day(p["on"])), ("Document", p["document"])]
        elif kind == "owner":
            pairs += [("Owner", f"{row.owner_name} -> {p['person']}")]
        elif kind == "link":
            pairs += [("Rules", ", ".join(p["rules"]) or None), ("Law figures", ", ".join(p["figures"]) or None),
                      ("Effect", "A link only: no rule or figure changes")]
        elif kind == "withdraw":
            pairs += [("Withdraws", f"Step {p['target'].number}: {engine.STEP_KINDS[p['target'].kind]}")]
        return pairs + [("Why" if kind != "note" else "Note", p["note"])]
