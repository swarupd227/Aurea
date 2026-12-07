"""The conversation's tools for a distributor's numbers (B-569), mixed into ``ToolExecutors``.

The Confirm card is the module's ``prepare``: every check the write makes, nothing written. ``ExecutorError`` is imported where it is
raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

TERMS = ("kind", "number", "holder", "user_id", "arn", "valid_from", "valid_to", "status", "status_on", "document")


def _terms(inputs: dict) -> dict:
    return {k: inputs.get(k) for k in TERMS if inputs.get(k) not in (None, "")}


class DistributorNumberExecutors:
    """Needs the host's session, role, _firm() and _shelf_user()."""

    def _distributor_number_map(self) -> dict:
        return {"read_distributor_numbers": self.read_distributor_numbers, "record_distributor_number": self.record_distributor_number}

    async def read_distributor_numbers(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import distributor_numbers as dn

        result = await dn.overview(self.session, await self._firm())
        if not result["applies"]:
            result["message"] = "A distributor's numbers are read for an Indian firm."
            return result
        c = result["counts"]
        result["message"] = (f"{len(result['arns'])} ARN(s) and {len(result['people'])} person(s) with an EUIN to read; "
                             f"{c['due_soon']} due within 90 days, {c['expired'] + c['suspended'] + c['cancelled']} past validity or stopped, "
                             f"{c['order_problems']} order(s) whose EUIN does not agree with the records. {dn.SAID}")
        return result

    async def record_distributor_number(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import distributor_numbers as dn
        from app.llm.executors import ExecutorError

        try:
            result = await dn.record(self.session, await self._firm(), self.role, by=await self._shelf_user(), **_terms(inputs))
        except dn.NumberError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded as the document states it. Nothing is checked with AMFI."
        return result

    async def _distributor_number_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import distributor_numbers as dn, firm_time
        from app.llm.executors import ExecutorError

        try:
            p = await dn.prepare(self.session, await self._firm(), self.role, **_terms(inputs))
        except dn.NumberError as exc:
            raise ExecutorError(str(exc))
        row, before = p["row"], p["before"]
        return [("Number", f"{dn.KINDS[row.kind]} {row.number}"), ("Held by", row.holder), ("Under", row.under_arn),
                ("Valid from", firm_time.spoken(row.valid_from)), ("Valid to", firm_time.spoken(row.valid_to)),
                ("Status, as reported", row.status), ("Since", firm_time.spoken(row.status_on) if row.status_on else None),
                ("Reads as", dn.LABELS[p["state_after"]]),
                ("Replaces", "Nothing on file" if before is None else f"{before.number}, valid to {firm_time.spoken(before.valid_to)}"),
                ("Evidence", row.document), ("Note", "From the document; nothing is checked with AMFI")]
