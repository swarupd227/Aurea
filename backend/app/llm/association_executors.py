"""The conversation's tools for the association and referral register (B-566).

Mixed into ``ToolExecutors``. Every card is the module's ``prepare_*``: every check the write makes, nothing written.
"""
from __future__ import annotations

from typing import Any

ASSOCIATION_TOOLS = ("read_associations", "record_association", "record_association_step")
ASSOCIATION_TERMS = ("party", "kind", "agreed_on", "registration", "registration_detail", "form", "payment", "payment_terms",
                     "review_on", "document")
STEP_TERMS = ("association", "kind", "on", "next_review_on", "registration", "registration_detail", "form", "payment",
              "payment_terms", "document", "note", "step_number")


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


class AssociationExecutors:
    """Needs the host's session, role, _firm() and _shelf_user()."""

    def _association_map(self) -> dict:
        return {k: getattr(self, k) for k in ASSOCIATION_TOOLS}

    async def _association_call(self, name: str, inputs: dict, keys, **extra) -> Any:
        from app.aurea_core import associations as engine
        from app.llm.executors import ExecutorError

        try:
            return await getattr(engine, name)(self.session, await self._firm(), self.role, **_terms(inputs, keys), **extra)
        except engine.AssociationError as exc:
            raise ExecutorError(str(exc))

    async def read_associations(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import associations as engine

        result = await self._association_call("staff_view", inputs, ("reference",))
        result["message"] = engine.said(result)
        return result

    async def _association_write(self, name: str, inputs: dict, keys) -> dict[str, Any]:
        result = await self._association_call(name, inputs, keys, by=await self._shelf_user())
        result["message"] = f"Recorded on {result['recorded']}. Nothing is blocked and nobody is told."
        return result

    async def record_association(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._association_write("record_association", inputs, ASSOCIATION_TERMS)

    async def record_association_step(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._association_write("record_step", inputs, STEP_TERMS)

    async def _association_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import associations as engine
        from app.aurea_core import firm_time

        def day(value):
            return firm_time.spoken(value) if value else None

        if tool_key == "record_association":
            p = await self._association_call("prepare_association", inputs, ASSOCIATION_TERMS)
            return [("Entry", p["reference"]), ("With", p["party"]), ("Party", engine.KINDS[p["kind"]]),
                    ("Dated", day(p["agreed_on"])),
                    ("Registration", p["registration_detail"] or engine.REGISTRATIONS[p["registration"]]),
                    ("Form", engine.FORMS[p["form"]]), ("Payment", engine.PAYMENTS[p["payment"]]),
                    ("Payment terms", p["payment_terms"]), ("Review", day(p["review_on"]) or "No day set"),
                    ("Document", p["document"]), ("Permitted forms", "Not read by counsel"), ("Blocks", "Nothing")]
        p = await self._association_call("prepare_step", inputs, STEP_TERMS)
        row, kind = p["row"], p["kind"]
        pairs = [("Arrangement", f"{row.reference}: {row.party}"), ("Now", engine.STATES[p["state"]]),
                 ("Step", engine.STEP_KINDS[kind])]
        if kind == "review":
            pairs += [("Reviewed on", day(p["on"])), ("Next review", day(p["review_on"]) or "No day set")]
        elif kind == "change":
            labels = {"registration": engine.REGISTRATIONS, "form": engine.FORMS, "payment": engine.PAYMENTS}
            for field, (before, after) in p["changes"].items():
                names = labels.get(field, {})
                if field == "review_on":
                    before, after = day(_date(before)), day(_date(after))
                pairs.append((field.replace("_", " ").capitalize().replace("Review on", "Review"),
                              f"{names.get(before, before) or 'none'} -> {names.get(after, after) or 'none'}"))
        elif kind == "end":
            pairs += [("Ended on", day(p["on"]))]
        elif kind == "withdraw":
            pairs += [("Withdraws", f"Step {p['target'].number}: {engine.STEP_KINDS[p['target'].kind]}")]
        return pairs + [("Document", p["document"]), ("Why" if kind not in ("note", "review") else "Note", p["note"])]


def _date(value):
    from datetime import date

    return date.fromisoformat(value) if value else None
