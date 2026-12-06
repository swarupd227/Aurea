"""The conversation's tools for the small-savings and deposit checks (B-540): read the caps, Sukanya eligibility and the deposit insurer's limit
against what is recorded, record a deposit from a passbook, and record what was considered about a Sukanya account.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in ``preview_change``.
Every card is the module's ``prepare_*``: every check the write makes, nothing written. ``ExecutorError`` is imported where it is raised,
because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

SAVINGS_CHECK_TOOLS = ("read_savings_checks", "record_savings_contribution", "record_ssy_consideration")
CONTRIBUTION_TERMS = ("household_id", "person_id", "kind", "paid_on", "amount", "document", "account_label", "beneficiary_id", "reverses_id", "reason")
CONSIDERATION_TERMS = ("household_id", "person_id", "outcome", "document", "girl_child", "reason")


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


class SavingsChecksExecutors:
    """Needs the host's session, firm_id, role, _firm() and _shelf_user()."""

    def _savings_checks_map(self) -> dict:
        return {k: getattr(self, k) for k in SAVINGS_CHECK_TOOLS}

    async def read_savings_checks(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import savings_checks
        from app.llm.executors import ExecutorError, _parse_uuid

        firm = await self._firm()
        if not inputs.get("household_id"):
            result = await savings_checks.reading(self.session, firm)
        else:
            hid = _parse_uuid(inputs["household_id"], "household_id")
            try:
                await savings_checks._household(self.session, firm, hid)
            except savings_checks.CheckError as exc:
                raise ExecutorError(str(exc))
            result = await savings_checks.reading(self.session, firm, hid)
        if not result.get("applies"):
            result["message"] = "These checks are made for an Indian firm."
            return result
        ins = result["deposit_insurance"]
        result["message"] = (f"{len(result['caps'])} deposit total(s) read against a cap, {sum(1 for c in result['caps'] if c['state'] == 'over')} over; "
                             f"{len(result['not_assessed'])} scheme(s) not assessed or prompted; {ins['over']} bank(s) holding a depositor above the insurer's limit. "
                             "The limits are assumed figures that counsel has not reviewed. No deposit recorded does not mean none was made. Nothing moves money.")
        return result

    async def record_savings_contribution(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import savings_checks
        from app.llm.executors import ExecutorError

        try:
            result = await savings_checks.record_contribution(self.session, await self._firm(), self.role, by=await self._shelf_user(), **_terms(inputs, CONTRIBUTION_TERMS))
        except savings_checks.CheckError as exc:
            raise ExecutorError(str(exc))
        a = result["after"]
        result["message"] = (("Reversed. " if result["reversal"] else "Recorded. ") + f"{a['who']}'s {a['label']} deposits read {a['recorded']:,.0f} against {a['cap']:,.0f} "
                             f"({a['basis']})" + (f": over by {a['over_by']:,.0f}, as the passbook shows it." if a["state"] == "over" else ".") + " It moves no money.")
        return result

    async def record_ssy_consideration(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import savings_checks
        from app.llm.executors import ExecutorError

        try:
            result = await savings_checks.record_consideration(self.session, await self._firm(), self.role, by=await self._shelf_user(), **_terms(inputs, CONSIDERATION_TERMS))
        except savings_checks.CheckError as exc:
            raise ExecutorError(str(exc))
        result["message"] = f"Recorded for {result['person']}: {result['label'].lower()}. {result['check']['said']} It opens nothing and moves no money."
        return result

    # -- Confirm cards -----------------------------------------------------------------------------------

    async def _savings_checks_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, savings_checks
        from app.llm.executors import ExecutorError

        firm = await self._firm()
        spoken = lambda d: firm_time.spoken(d) if d else None  # noqa: E731
        try:
            if tool_key == "record_savings_contribution":
                p = await savings_checks.prepare_contribution(self.session, firm, self.role, **_terms(inputs, CONTRIBUTION_TERMS))
                a = p["after"]
                return [("Household", p["household"].name), ("Recording", "A reversal of an earlier deposit" if p["reverses"] else "A deposit"), ("Scheme", p["label"]),
                        ("Depositor", p["person"].full_name), ("Child", p["beneficiary"].full_name if p["beneficiary"] else None), ("Account", p["account_label"]),
                        ("Amount", f"{p['amount']:,.2f}"), ("Paid on", spoken(p["paid_on"])), ("Financial year", p["year"]),
                        ("Then recorded", f"{a['recorded']:,.0f} of {a['cap']:,.0f} ({a['basis']})"),
                        ("Against the limit", f"Over by {a['over_by']:,.0f}: shown as recorded, the limit is an assumed figure counsel has not reviewed" if a["state"] == "over" else f"{a['headroom']:,.0f} left"),
                        ("Reason", p["reason"]), ("Evidence", p["document"]), ("Note", "It moves no money; no deposit recorded does not mean none was made")]
            if tool_key == "record_ssy_consideration":
                p = await savings_checks.prepare_consideration(self.session, firm, self.role, **_terms(inputs, CONSIDERATION_TERMS))
                c = p["check"]
                return [("Household", p["household"].name), ("Child", p["child"].full_name), ("Recording", p["label"]),
                        ("Date of birth", spoken(__import__("datetime").date.fromisoformat(c["date_of_birth"])) if c.get("date_of_birth") else "Not on file"),
                        ("Age condition", {"met": "Met", "not_met": "Not met", "not_assessed": "Not assessed"}[c["age_condition"]]),
                        ("Girl child", {"stated_yes": "Yes, as stated", "stated_no": "No, as stated", "not_assessed": "Not on file"}[c["girl_condition"]]),
                        ("The check says", c["said"]), ("Reason", p["reason"]), ("Evidence", p["document"]),
                        ("Note", "A newer record for this child replaces this one; it opens nothing and moves no money")]
        except savings_checks.CheckError as exc:
            raise ExecutorError(str(exc))
        return []
