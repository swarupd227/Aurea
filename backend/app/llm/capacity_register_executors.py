"""The conversation's tools for the client-to-capacity register (B-557).

Mixed into ``ToolExecutors``. The card is the module's ``prepare``: every check the write makes, nothing written.
"""
from __future__ import annotations

from typing import Any


class CapacityRegisterExecutors:
    """Needs the host's session, role, _firm() and _shelf_user()."""

    def _capacity_map(self) -> dict:
        return {"read_capacity_register": self.read_capacity_register, "record_capacity": self.record_capacity}

    async def read_capacity_register(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import capacity_register as engine
        from app.llm.executors import ExecutorError

        try:
            result = await engine.register(self.session, await self._firm(), household_id=inputs.get("household_id"))
        except engine.CapacityError as exc:
            raise ExecutorError(str(exc))
        if not result["applies"]:
            result["message"] = "This firm has no licences on file, so there is no capacity register."
            return result
        c = result["counts"]
        result["message"] = (f"{c['mandates']} mandate(s){' for ' + result['household'] if result['household'] else ''}: "
                             f"{c['recorded']} with a capacity on record, {c['review_due']} due for review, {c['not_recorded']} not recorded. "
                             "A mandate not recorded is held to a default, which says nothing about its capacity.")
        return result

    async def _capacity_step(self, inputs: dict, *, write: bool):
        from app.aurea_core import capacity_register as engine
        from app.llm.executors import ExecutorError

        terms = {k: inputs.get(k) for k in ("mandate_id", "capacity", "agreement_signed_on", "document", "reason")}
        try:
            if write:
                return await engine.record(self.session, await self._firm(), self.role, by=await self._shelf_user(), **terms)
            return await engine.prepare(self.session, await self._firm(), self.role, **terms)
        except engine.CapacityError as exc:
            raise ExecutorError(str(exc))

    async def _capacity_preview(self, inputs: dict) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time

        p = await self._capacity_step(inputs, write=False)
        before, applied, licence = p["before"], p["applied"], p["licence"]

        def consent(l) -> str:
            return "No trades" if not l.may_execute else "Client consents to every trade" if l.per_trade_consent else "No per-trade consent"

        on_record = "Not recorded"
        if before:
            from app.aurea_core.licences import LICENCES

            name = LICENCES[before.licence].name if before.licence in LICENCES else before.licence
            on_record = f"{name}, agreement of {firm_time.spoken(before.agreement_on)}"
        return [("Client", p["household"]), ("Mandate", p["mandate"].name), ("On record", on_record),
                ("Applied now", f"{applied.name}: {consent(applied)}" if applied else None),
                ("Capacity", f"{licence.name}: {consent(licence)}"), ("Agreement signed", firm_time.spoken(p["agreement_on"])),
                ("Document", p["document"]), ("Open accounts", ", ".join(a["name"] for a in p["accounts"]) or "None"),
                ("Reason", p["reason"])]

    async def record_capacity(self, inputs: dict[str, Any]) -> dict[str, Any]:
        done = await self._capacity_step(inputs, write=True)
        return {**done, "message": f"Recorded {done['mandate']} as {done['capacity_name']}."}
