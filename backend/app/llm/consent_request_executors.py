"""The conversation's tools for consent requests (B-479): read where each stands, and send one in the person's name.
Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers the tools and asks this for the Confirm card. The
words are ``consent_requests.compose``'s, held to the same checks as any message to a client (``send_client_message``'s),
and the card and the send work them the same way. ``ExecutorError`` is imported where it is raised.
"""
from __future__ import annotations

import uuid
from typing import Any

CONSENT_REQUEST_TOOLS = ("read_consent_requests", "send_consent_request")


def _error(exc) -> Exception:
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


class ConsentRequestExecutors:
    """Needs the host's session, firm_id, role, user_id, _firm(), _me(), _own_household(), _client_message(),
    _message_plan(), _promotion_gate(), _advertising_rows() and _shelf_user()."""

    def _consent_request_map(self) -> dict:
        return {k: getattr(self, k) for k in CONSENT_REQUEST_TOOLS}

    async def read_consent_requests(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import consent_requests as cr

        household = await self._own_household(inputs["household_id"]) if inputs.get("household_id") else None
        try:
            result = await cr.overview(self.session, await self._firm(), role=self.role, user_id=self.user_id,
                                       household_id=household.id if household else None)
        except cr.ConsentRequestError as exc:
            raise _error(exc)
        result["message"] = cr.said(result)
        return result

    async def _consent_send(self, inputs: dict[str, Any], *, lock: bool):
        """The request, the household and the words as they would go, with every check made."""
        from app.aurea_core import consent_requests as cr

        try:
            rec_id = uuid.UUID(str(inputs.get("recommendation_id")))
        except ValueError:
            raise _error("Give the proposal's recommendation_id, from read_consent_requests.")
        firm = await self._firm()
        try:
            p = await cr.prepare_send(self.session, firm, self.role, recommendation_id=rec_id, lock=lock,
                                      expires_on=inputs.get("expires_on"), chase_days=inputs.get("chase_days"),
                                      reason=inputs.get("reason"))
            why = await cr.channel_refusal(self.session, firm, p["household"], inputs.get("channel"))
            if why:
                raise cr.ConsentRequestError(why)
            cr.check_translation(p["rec"], inputs.get("translation"))
        except cr.ConsentRequestError as exc:
            raise _error(exc)
        household, body = await self._client_message({"household_id": str(p["household"].id), "body": p["body"]})
        plan = await self._message_plan(household, {"body": p["body"], "translation": inputs.get("translation"),
                                                    "channel": inputs.get("channel")}, body)
        promotion = await self._promotion_gate({}, plan)     # a request that reads as promotional does not go
        return p, household, plan, promotion

    async def _consent_send_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import consent_requests as cr, firm_time, whatsapp

        p, household, plan, _ = await self._consent_send(inputs, lock=False)
        before = p["sent_before"]
        return [("To", household.name), ("From", (await self._me()).full_name), ("Proposal", p["rec"].title),
                ("Mandate", p["mandate"].name), ("Last day to answer", cr.last_day_words(p["expires_on"])),
                ("Chase", cr.chase_words(p["chase_days"])),
                ("Sent before", f"{len(before)} time(s), last on {firm_time.spoken(before[-1].happened_on)}" if before else None),
                *whatsapp.card_rows(plan), *await self._advertising_rows(plan["local"]),
                *(await self._advertising_rows(plan["english"]) if plan["english"] != plan["local"] else []),
                ("Effect", "Sends these words in your name. No answer is recorded and nothing is placed")]

    async def send_consent_request(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import consent_requests as cr, firm_time, messages, whatsapp

        p, household, plan, _ = await self._consent_send(inputs, lock=True)
        firm, me = await self._firm(), await self._me()
        sent = messages.from_firm(self.firm_id, household.id, plan["local"], author=me.full_name)
        self.session.add(sent)
        await self.session.flush()
        delivery = None
        if plan["channel"] != "portal" or plan["translation_state"] != "english":
            try:
                delivery = await whatsapp.submit(self.session, firm, household, sent, plan, by=await self._shelf_user())
            except whatsapp.WhatsappError as exc:
                raise _error(exc)
        await cr.record_send(self.session, firm, p, sent, channel=plan["channel"], english=plan["english"], by=me.full_name)
        result = await self.read_consent_requests({"household_id": str(household.id)})
        last = p["expires_on"]
        result["sent"] = {"recommendation_id": str(p["rec"].id), "message_id": str(sent.id), "channel": plan["channel"],
                          "words": sent.body, "expires_on": last.isoformat() if last else None, "delivery": delivery}
        went = ("in the secure thread" if plan["channel"] == "portal" else
                f"handed to WhatsApp, which reports it {delivery['state']}" if delivery and delivery["statuses"] else
                "handed to WhatsApp, which has reported no status yet")
        result["message"] = (f"The consent request went to {household.name} in your name, {went}. "
                             + (f"The last day to answer is {firm_time.spoken(last)}. " if last else "No last day is stated. ")
                             + "No answer is recorded and nothing is placed.")
        return result
