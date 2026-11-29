"""The conversation's tools for model-change campaigns (B-437): open one for the approved version in force, and read
where each client stands. Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers the tools and asks this
for the Confirm card. The card is the module's ``prepare``: every check opening makes, nothing written.
``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

from app.llm.campaign_report_executors import REPORT_TOOLS, CampaignReportExecutors

CAMPAIGN_TOOLS = ("read_model_campaign", "open_model_campaign")
OPEN_TERMS = ("model", "window_ends", "reason", "consent_expires_on", "chase_days", "minimum_trade")
SHOWN = 25          # the most clients a card names one by one
NAMED = 60          # the most members the conversation is handed


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _terms(inputs: dict) -> dict:
    return {k: inputs.get(k) for k in OPEN_TERMS if inputs.get(k) not in (None, "")}


class ModelCampaignExecutors(CampaignReportExecutors):
    """Needs the host's session, firm_id, role, user_id, _firm() and _me()."""

    def _campaign_map(self) -> dict:
        return {k: getattr(self, k) for k in (*CAMPAIGN_TOOLS, *REPORT_TOOLS)}      # B-480

    async def read_model_campaign(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import model_campaign as mc

        firm = await self._firm()
        try:
            if inputs.get("campaign_id") or str(inputs.get("model") or "").strip():
                row = await mc.find(self.session, firm, campaign=inputs.get("campaign_id"), model=inputs.get("model"))
                result = await mc.view(self.session, firm, row, role=self.role, user_id=self.user_id)
                result["message"] = mc.said(result)
                result["rows_more"] = max(len(result["rows"]) - NAMED, 0)
                result["rows"] = result["rows"][:NAMED]
                if result.get("close"):         # B-480: the frozen report, cut to what the conversation is handed
                    result["close"] = {**result["close"], "rows": result["close"]["rows"][:NAMED],
                                       "rows_more": max(len(result["close"]["rows"]) - NAMED, 0)}
            else:
                result = await mc.overview(self.session, firm, role=self.role, user_id=self.user_id)
                result["message"] = mc.said(result)
        except mc.CampaignError as exc:
            raise _error(exc)
        return result

    async def open_model_campaign(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import model_campaign as mc

        firm = await self._firm()
        try:
            done = await mc.open_campaign(self.session, firm, await self._me(), **_terms(inputs))
        except mc.CampaignError as exc:
            raise _error(exc)
        result = await self.read_model_campaign({"campaign_id": str(done["campaign"].id)})
        kept = f", {done['kept']} left as they stood" if done["kept"] else ""
        result["message"] = (
            f"{'Opened the campaign' if done['opened'] else 'Added to the campaign'} for {result['model']} {result['label']}, window "
            f"ends {result['window_ends']}: {done['proposed']} proposal(s) raised, each waiting for its decision, "
            f"{done['skipped']} not proposed with the reason, {done['no_change']} with nothing to change{kept}. Nothing was placed "
            f"and no client was contacted. {result['message']}")
        return result

    async def _campaign_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import campaign_report, consent_requests, firm_time, markets, model_campaign as mc

        firm = await self._firm()
        try:
            p = await mc.prepare(self.session, firm, await self._me(), **_terms(inputs))
        except mc.CampaignError as exc:
            raise _error(exc)
        approved, row, plan = p["approved"], p["campaign"], p["plan"]
        runs = sum(1 for i in plan if i["action"] == "run")
        say = markets.money_for(firm)
        worked = await campaign_report.work_out(self.session, firm, plan, p["minimum_trade"])      # B-480: writes nothing
        today_ = [w["outcome"] for w in worked.values()]
        moved = "; ".join(f"{c.replace('_', ' ')} {a:.1%} becomes {b:.1%}" for c, (a, b) in p["class_changes"].items())
        rows: list[tuple[str, Any]] = [
            ("Model", f"{p['model'].name} {approved.label}, approved {firm_time.spoken(approved.approved_on)}"),
            ("Campaign", "Add the followers that have no proposal to the open campaign" if row else "Open a campaign"),
            ("Window ends", firm_time.spoken(p["window_end"])), ("Reason", p["reason"] or None),
            ("Consent requests: last day to answer", consent_requests.last_day_words(p["consent_expires_on"])),      # B-479
            ("Consent requests: chase", consent_requests.chase_words(p["chase_days"])),
            ("Minimum trade", f"{say(p['minimum_trade'])}: a smaller trade is listed and left out" if p["minimum_trade"]
             else "None stated: no trade is left out for its size"),                                  # B-480
            ("Class weights", moved or "Unchanged"), ("Followers", f"{len(plan)} mandate(s), the rebalancer runs for {runs}"),
            ("Impact today", ", ".join(f"{label.lower()} {today_.count(k)}" for k, label in campaign_report.OUTCOMES.items()
                                       if k in today_) or "No run")]
        for item in plan[:SHOWN]:
            if item["action"] == "run":
                said = campaign_report.said_would(worked[item["mandate"].id], say)
            else:
                said = (f"Not proposed: {item['why']}" if item["action"] == "skip" else f"Left as it stands: {item['why']}")
            if item["needs_new_ips"]:
                said += ". New class weights need a new IPS version: " + ", ".join(
                    f"{r['asset_class'].replace('_', ' ')} {r['ips']:.0%} in the IPS, {r['version']:.0%} in the version"
                    for r in item["needs_new_ips"])
            rows.append((f"{item['client']} · {item['mandate'].name}", said))
        if len(plan) > SHOWN:
            rows.append(("And", f"{len(plan) - SHOWN} more mandate(s), each treated the same way"))
        rows.append(("Effect", f"{runs} rebalancing run(s). Open rebalances they replace are closed. Each decision and consent is "
                               "as for any proposal. Nothing is placed and no client is contacted"))
        return rows
