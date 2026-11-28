"""The conversation's tool for the measured historical tracking difference of a mandate's restrictions (B-443). Mixed
into ``ToolExecutors`` (app/llm/executors.py). It reads `aurea_core/tracking.py` and changes nothing. ``ExecutorError``
is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import or_, select


def _error(message):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(message))


class TrackingExecutors:
    """Needs the host's session, firm_id and role."""

    def _tracking_map(self) -> dict:
        return {"read_restriction_cost": self.read_restriction_cost}

    async def _attach_restriction_cost(self, view: dict, mandate_id) -> None:
        """Puts the figures on one mandate's IPS view, for those who read a client's overlay and where it is restricted."""
        from app.aurea_core import tracking, values_overlay as vo

        if self.role not in vo.CLIENT_READERS:
            return
        cost = await tracking.restriction_cost(self.session, mandate_id, firm_id=self.firm_id)
        if cost and cost["restrictions"]:
            view["restriction_cost"] = cost

    async def read_restriction_cost(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import tracking, values_overlay as vo
        from app.llm.executors import _parse_uuid
        from app.models.graph import Household, LegalEntity, Mandate, Person

        if self.role not in vo.CLIENT_READERS:
            raise _error("A client's restricted mix is read by their advisory team, not by this role.")
        household = None
        if inputs.get("mandate_id"):
            ids = [_parse_uuid(inputs["mandate_id"], "mandate_id")]
        elif inputs.get("household_id"):
            household = await self.session.get(Household, _parse_uuid(inputs["household_id"], "household_id"))
            if household is None or household.firm_id != self.firm_id:
                raise _error("Household not found or access denied")
            people = select(Person.id).where(Person.household_id == household.id)
            entities = select(LegalEntity.id).where(LegalEntity.household_id == household.id)
            ids = list((await self.session.execute(select(Mandate.id).where(
                Mandate.firm_id == self.firm_id, Mandate.is_active.is_(True),
                or_(Mandate.person_id.in_(people), Mandate.entity_id.in_(entities))).order_by(Mandate.name))).scalars().all())
        else:
            raise _error("Give a mandate_id or a household_id.")
        rows = []
        for mandate_id in ids:
            cost = await tracking.restriction_cost(self.session, mandate_id, firm_id=self.firm_id)
            if cost is None:
                raise _error("Mandate not found or access denied")
            rows.append(cost)
        message = (" ".join(f"{r['mandate']}: {tracking.said(r)}." for r in rows)
                   or f"{household.name} has no active mandate.")
        return {"view": "restriction_cost", "household_id": str(household.id) if household else None,
                "household": household.name if household else None, "mandates": rows, "message": message}
