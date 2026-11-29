"""The conversation's tools for corporate actions of a direct holder (B-469): the notice, the election and the verification.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in
``preview_change``; reading, computing and posting stay there. Every card is the module's ``prepare_*``: every check the
write makes, nothing written. ``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

import uuid
from typing import Any

HOLDER_ACTION_TOOLS = ("record_corporate_action", "record_election", "verify_entitlement")
NOTICE_TERMS = ("symbol", "action_type", "record_date", "ex_date", "payable_date", "election_deadline", "document",
                "allotment_date", "cash_per_share", "ratio", "new_shares", "held_shares", "price", "cost_percent",
                "resulting_symbol")
ELECTION_TERMS = ("choice", "quantity", "evidence")
VERIFY_TERMS = ("shares_received", "cash_received", "tax_deducted", "document")
POST_FIGURES = ("cash_amount", "share_amount", "tax_deducted", "effective_on", "document")


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


def _entitlement_id(inputs: dict) -> uuid.UUID:
    try:
        return uuid.UUID(str(inputs.get("entitlement_id") or ""))
    except ValueError:
        raise _error(ValueError("Give the entitlement_id from read_corporate_actions."))


class HolderActionExecutors:
    """Needs the host's session, role, user_id, firm_id, _firm() and _shelf_user()."""

    def _holder_action_map(self) -> dict:
        return {k: getattr(self, k) for k in HOLDER_ACTION_TOOLS}

    async def _event(self, corporate_action_id) -> list[dict]:
        """One event as this person reads it, for the card after a write."""
        from app.aurea_core import corporate_actions as engine, holder_actions

        held = await holder_actions.scope(self.session, firm_id=self.firm_id, role=self.role, user_id=self.user_id)
        return await engine.read(self.session, firm_id=self.firm_id, corporate_action_id=corporate_action_id, households=held)

    async def record_corporate_action(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import corporate_actions as engine, holder_actions

        try:
            row = await holder_actions.record_notice(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                                     **_terms(inputs, NOTICE_TERMS))
        except engine.CorporateActionError as exc:
            raise _error(exc)
        return {"actions": await self._event(row.id), "corporate_action_id": str(row.id),
                "message": "Recorded the notice. No book changed; compute its entitlements on or after the record date."}

    async def record_election(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import corporate_actions as engine, holder_actions

        entitlement_id = _entitlement_id(inputs)
        try:
            row = await holder_actions.record_election(
                self.session, await self._firm(), self.role, self.user_id, by=await self._shelf_user(),
                entitlement_id=entitlement_id, **_terms(inputs, ELECTION_TERMS))
        except engine.CorporateActionError as exc:
            raise _error(exc)
        return {"actions": await self._event(row.corporate_action_id), "entitlement_id": str(row.id), "status": row.status,
                "message": "Recorded the client's election. Nothing was applied, tendered, paid or placed by this."}

    async def verify_entitlement(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import corporate_actions as engine, holder_actions

        entitlement_id = _entitlement_id(inputs)
        try:
            row = await holder_actions.verify(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                              entitlement_id=entitlement_id, **_terms(inputs, VERIFY_TERMS))
        except engine.CorporateActionError as exc:
            raise _error(exc)
        said = (f"A claim is raised: {row.claim_detail}" if row.status == "claim_raised"
                else "Verified: the statement shows what was posted.")
        return {"actions": await self._event(row.corporate_action_id), "entitlement_id": str(row.id), "status": row.status,
                "message": f"{said} No book changed."}

    # -- Confirm cards -----------------------------------------------------------------------------------

    async def _holder_action_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import corporate_actions as engine, firm_time, holder_actions, markets

        firm = await self._firm()
        spoken = lambda d: firm_time.spoken(d) if d else None  # noqa: E731
        money = lambda v: markets.money(float(v), firm.base_currency, dp=2)  # noqa: E731
        count = holder_actions._count
        try:
            if tool_key == "record_corporate_action":
                p = await holder_actions.prepare_notice(self.session, firm, self.role, **_terms(inputs, NOTICE_TERMS))
                action = engine.CorporateAction(action_type=p["action_type"], details=p["details"])
                deadline = p["election_deadline"]
                return [("Instrument", f"{p['instrument'].symbol}, {p['instrument'].name}"),
                        ("Event", holder_actions.WORDS[p["action_type"]].capitalize()),
                        ("Record date", spoken(p["record_date"])), ("Ex date", spoken(p["ex_date"])),
                        ("Payable", spoken(p["payable_date"])),
                        ("Elections close", f"{spoken(deadline.date())} at {deadline:%H:%M}" if deadline else None),
                        *[(t["label"], t["value"]) for t in holder_actions.terms_view(firm, action)],
                        ("Notice", p["details"]["document"]), ("Writes", "The event only: no book, order or election")]
            if tool_key == "record_election":
                p = await holder_actions.prepare_election(
                    self.session, firm, self.role, self.user_id, entitlement_id=_entitlement_id(inputs),
                    **_terms(inputs, ELECTION_TERMS))
                action, row = p["action"], p["row"]
                choices = holder_actions.CHOICES.get(action.action_type, {})
                ratio = holder_actions.ratio_shares(action, row.shares_entitled)
                view = engine.deadline_view(firm, action.election_deadline)
                return [("Event", holder_actions.WORDS[action.action_type].capitalize()),
                        ("Instrument", p["instrument"].symbol if p["instrument"] else None),
                        ("Client", p["client"]), ("Account", p["account_name"]),
                        ("Held at record date", count(row.shares_entitled)),
                        ("Rights", count(ratio.to_integral_value(holder_actions.ROUND_DOWN))
                         if action.action_type == "rights_issue" and ratio is not None else None),
                        ("Choice", choices.get(p["choice"], p["choice"])),
                        ("Quantity", count(p["quantity"]) if p["quantity"] is not None else None),
                        ("Shown by", p["evidence"]),
                        ("Elections close", f"{view['deadline_date']} at {view['deadline_time']}" if view["deadline_date"] else None),
                        ("Effect", "Recorded once: nothing is applied, tendered, paid or placed")]
            if tool_key == "verify_entitlement":
                p = await holder_actions.prepare_verification(
                    self.session, firm, self.role, entitlement_id=_entitlement_id(inputs), **_terms(inputs, VERIFY_TERMS))
                action, want = p["action"], p["expected"]
                return [("Event", holder_actions.WORDS.get(action.action_type, action.action_type).capitalize()),
                        ("Instrument", p["instrument"].symbol if p["instrument"] else None),
                        ("Client", p["client"]), ("Account", p["account_name"]),
                        ("Money expected", money(want["cash"]) if want["cash"] is not None else None),
                        ("Money shown", money(p["cash_received"]) if p["cash_received"] is not None else None),
                        ("Tax deducted", money(p["tax_deducted"]) if p["tax_deducted"] is not None else None),
                        ("Shares expected", count(want["shares"]) if want["shares"] is not None else None),
                        ("Shares shown", count(p["shares_received"]) if p["shares_received"] is not None else None),
                        ("Differences", " ".join(p["differences"]) or None),
                        ("Outcome", "Claim raised" if p["differences"] else "Verified"),
                        ("Statement", p["document"]), ("Writes", "The verification only: no book changes")]
        except engine.CorporateActionError as exc:
            raise _error(exc)
        return []
