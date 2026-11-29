"""The conversation's tools for a campaign's impact before it is opened and the report it closes on (B-480,
aurea_core/campaign_report.py). Mixed into ``ModelCampaignExecutors``, which registers them with the campaign's own. The
close's Confirm card is the module's ``prepare_close``: every check closing makes and the figures it would keep, nothing
written. ``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

REPORT_TOOLS = ("preview_campaign_impact", "close_model_campaign")
SHOWN = 25          # the most clients a card names one by one
NAMED = 60          # the most members the conversation is handed


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


class CampaignReportExecutors:
    """Needs the host's session, firm_id, role, user_id, _firm(), _me() and read_model_campaign()."""

    async def preview_campaign_impact(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import campaign_report as cr, markets, model_campaign as mc

        firm = await self._firm()
        try:
            result = await cr.impact(self.session, firm, role=self.role, user_id=self.user_id, model=inputs.get("model"),
                                     minimum_trade=inputs.get("minimum_trade"))
        except mc.CampaignError as exc:
            raise _error(exc)
        result["message"] = cr.said_impact(result, markets.money_for(firm))
        result["rows_more"] = max(len(result["rows"]) - NAMED, 0)
        result["rows"] = result["rows"][:NAMED]
        return result

    async def close_model_campaign(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import model_campaign as mc, campaign_report as cr

        firm = await self._firm()
        try:
            done = await cr.close(self.session, firm, await self._me(), campaign=inputs.get("campaign_id"),
                                  model=inputs.get("model"))
        except mc.CampaignError as exc:
            raise _error(exc)
        result = await self.read_model_campaign({"campaign_id": str(done["campaign"].id)})
        result["message"] = (f"Closed the campaign for {result['model']} {result['label']}; its report is frozen. "
                             f"{done['tasks_raised']} adviser task(s) raised. Nothing was placed and no client was contacted. "
                             f"{cr.said_close(result['close'])}")
        return result

    async def _campaign_close_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import campaign_report as cr, firm_time, markets, model_campaign as mc

        firm = await self._firm()
        try:
            p = await cr.prepare_close(self.session, firm, await self._me(), campaign=inputs.get("campaign_id"),
                                       model=inputs.get("model"))
        except mc.CampaignError as exc:
            raise _error(exc)
        r, say = p["report"], markets.money_for(firm)
        count, assets, drift, gains, left = (r["completion"], r["by_assets"], r["drift"], r["gain_totals"], r["residue_totals"])
        rows: list[tuple[str, Any]] = [
            ("Campaign", f"{r['model']} {r['label']}, window ended {firm_time.spoken(p['campaign'].window_end)}"
                         + (", superseded by a newer version" if p["status"] == "superseded" else "")),
            ("Completed within the window", f"{count['executed']} of {count['of']} proposed"
                                            + ("" if count["rate_pct"] is None else f", {count['rate_pct']}%")),
            ("Completed by assets", "Not assessed" if assets["rate_pct"] is None else
             f"{say(assets['executed'])} of {say(assets['of'])}, {assets['rate_pct']}%, over {assets['mandates']} mandate(s)"),
            ("Left out of the figure by assets", "; ".join(f"{u['client']} · {u['mandate']}: {u['why']}" for u in assets["unpriced"])
             or "None"),
            ("Drift after execution", f"{drift['within']} within tolerance, {drift['outside']} outside, "
                                      f"{drift['not_assessed']} not assessed"),
            ("Gains against budgets", f"{gains['inside']} inside, {gains['over']} over, {gains['no_budget']} with no budget, "
                                      f"{gains['not_assessed']} not assessed"),
            ("Residue", f"{left['count']} mandate(s)" + ("" if left["assets"] is None else f", {say(left['assets'])}"))]
        named = [x for x in r["rows"] if x["residue"]]
        for x in named[:SHOWN]:
            rows.append((f"{x['client']} · {x['mandate']}", f"{x['reason'].rstrip('.')} (adviser {x['adviser']})"))
        if len(named) > SHOWN:
            rows.append(("And", f"{len(named) - SHOWN} more mandate(s), each in the report"))
        rows.append(("Effect", "Keeps these figures as they stand at Confirm, once, and they are not worked again. Raises the "
                               "adviser's task for any unfinished client not yet given one. Places nothing, contacts nobody and "
                               "changes no proposal or consent"))
        return rows
