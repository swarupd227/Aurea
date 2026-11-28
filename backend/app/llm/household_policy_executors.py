"""The conversation's tools for a household's allocation policy (B-430): read actual against policy, and record a version
the client accepted. Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers the tools and asks this for the
Confirm card. The card is the module's ``prepare``: every check the write makes, nothing written. ``ExecutorError`` is
imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

import uuid
from typing import Any

HOUSEHOLD_POLICY_TOOLS = ("read_household_policy", "record_household_policy")
_TERMS = ("household_id", "accepted_on", "document", "targets", "portfolios", "drift_band", "preferred_equity", "reason")


def _error(message):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(message))


def _chance(portfolio: dict) -> str:
    """A goal's likelihood, and beside it the second figure where there is one, named so it cannot be read as the first."""
    said = f"likelihood {portfolio['likelihood']['success_probability']:.0%} from current holdings"
    second = portfolio["on_policy_targets"]
    if second:
        return f"{said}; on policy targets {second['success_probability']:.0%} (a second figure, not the likelihood)"
    return f"{said}; no figure on policy targets: {portfolio['no_second_figure'].lower()}"


def _said(view: dict, say) -> str:
    """The read in a few sentences: what the model states comes from these figures and the result beside them."""
    pct = lambda v: "no share" if v is None else f"{v * 100:.1f}%"  # noqa: E731
    now = view["current"]
    if now is None:
        said = [f"{view['household']}: no allocation policy on file. Financial assets {say(view['financial_total'])}."]
        if view["classes"]:
            said.append("Held: " + "; ".join(f"{r['label']} {pct(r['share'])}" for r in view["classes"]) + ".")
        return " ".join(said)
    said = [f"{view['household']}: allocation policy version {now['version']}, accepted {now['accepted_on']}, against financial assets of "
            f"{say(view['financial_total'])}. Equity counted with international: target {pct(now['equity_counted'])}."]
    said.append("Actual against target: " + "; ".join(
        f"{r['label']} {pct(r['share'])}" + (f" against {pct(r['target'])}" if r["target"] is not None else "")
        + (f" ({r['status'].replace('_', ' ')})" if r["status"] else "") for r in view["classes"]) + ".")
    for p in view["portfolios"]:
        line = f"{p['name']}: {say(p['value'])} assigned"
        if p["likelihood"]:
            line += f", {_chance(p)}"
        if p["equity_too_near"]:
            line += ", holds equity within three years of its date"
        said.append(line + ".")
    if any(p["on_policy_targets"] for p in view["portfolios"]):
        said.append("The figures on policy targets assume each goal's money is on its targets from today; they are for staff and change "
                    "no likelihood.")
    if view["aggregate"]:
        said.append(f"The portfolios' targets together, weighted by what is assigned, hold {pct(view['aggregate']['equity_counted'])} equity.")
    outside = [a for a in view["accounts"] if a["status"] == "outside"]
    if outside:
        said.append("Now outside its ceiling or IPS: " + ", ".join(a["label"] for a in outside) + ".")
    later = [a for a in view["accounts"] if a["status"] != "outside" and a["outside_from"]]
    if later:
        said.append("Outside from a later glide step: " + ", ".join(f"{a['label']} from {a['outside_from']}" for a in later) + ".")
    if view["unassigned_total"]:
        said.append(f"{say(view['unassigned_total'])} of financial assets is in no portfolio.")
    if view["missing"]:
        said.append(f"{len(view['missing'])} assigned holding(s) are no longer on file.")
    if view["synthetic"]:
        said.append("Some of the managed book is valued at an invented price.")
    return " ".join(said)


class HouseholdPolicyExecutors:
    """Needs the host's session, firm_id, role, _firm() and _shelf_user()."""

    def _household_policy_map(self) -> dict:
        return {k: getattr(self, k) for k in HOUSEHOLD_POLICY_TOOLS}

    async def read_household_policy(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import household_policy, markets

        # The gateway checks the catalogue's roles; this re-checks.
        if self.role not in household_policy.READERS:
            raise _error("Your role cannot read a client's allocation policy.")
        try:
            household_id = uuid.UUID(str(inputs.get("household_id")))
        except ValueError:
            raise _error("Give the household_id from search_households.")
        result = await household_policy.for_household(self.session, household_id, firm_id=self.firm_id)
        if result is None:
            raise _error(f"Household {household_id} not found or access denied")
        result["message"] = _said(result, markets.money_for(await self._firm()))
        return result

    async def record_household_policy(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import household_policy, markets

        firm = await self._firm()
        try:
            result = await household_policy.record(self.session, firm, self.role, by=await self._shelf_user(),
                                                   **{k: inputs.get(k) for k in _TERMS})
        except household_policy.PolicyError as exc:
            raise _error(exc)
        result["message"] = (f"Version {result['recorded_version']} of {result['household']}'s allocation policy is recorded. No money "
                             f"moved and no mandate, IPS, order or likelihood changed. {_said(result, markets.money_for(firm))}")
        return result

    async def _household_policy_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What the Confirm card names, refused for the reasons recording it would be refused."""
        from app.aurea_core import firm_time, household_policy as hp, markets

        firm = await self._firm()
        try:
            r = await hp.prepare(self.session, firm, self.role, **{k: inputs.get(k) for k in _TERMS})
        except hp.PolicyError as exc:
            raise _error(exc)
        pct = lambda v: f"{round(v * 100, 1):g}%"  # noqa: E731
        say = lambda v: markets.money(v, r["currency"])  # noqa: E731
        rows: list[tuple[str, Any]] = [
            ("Client", r["household"].name), ("Version", f"{r['version']}" + (f", after version {r['was']['version']}" if r["was"] else "")),
            ("Accepted", firm_time.spoken(r["accepted_on"])), ("Document", r["document"])]
        if r["reason"]:
            rows.append(("Reason", r["reason"]))
        rows.append(("Household targets", f"{hp.said_targets(r['targets'])} · equity counted {pct(hp.equity_of(r['targets']))}"))
        rows.append(("Band", f"{pct(r['drift_band'])} either side" if r["drift_band"] is not None else "None stated"))
        for p in r["portfolios"]:
            parts = [hp.said_targets(p["targets"])]
            parts += [f"from {s['from']}: {hp.said_targets(s['targets'])}" for s in p["glide"]]
            if p["amount"] is not None:
                parts.append(f"amount {say(p['amount'])}")
            for a in p["assigned"]:
                holder = r["holders"][a["key"]]
                share = "" if a["share"] >= 1 else f" {pct(a['share'])} of"
                parts.append(f"{holder.owner}:{share} {holder.label} ({say(holder.value * a['share'])})")
            if not p["assigned"]:
                parts.append("nothing assigned")
            rows.append((p["name"], " · ".join(parts)))
        for person in r["people"]:
            if person["capacity"] is None and person["preferred_equity"] is None and not person["assigned"]:
                continue
            parts = [f"capacity {person['capacity']}, ceiling {pct(person['ceiling'])}" if person["ceiling"] is not None
                     else "capacity not on file"]
            if person["preferred_equity"] is not None:
                parts.append(f"prefers {pct(person['preferred_equity'])} equity")
            if person["equity"] is not None:
                parts.append(f"assigned {say(person['assigned'])} at {pct(person['equity'])} equity")
            rows.append((f"Capacity · {person['person']}", " · ".join(parts)))
        # Each managed account on its own line; what is held elsewhere has no IPS and is summed up in one.
        for c in (c for c in r["checks"] if c["kind"] == "account"):
            parts = [f"{pct(c['equity'])} equity", f"within the {pct(c['ceiling'])} ceiling" if c["ceiling"] is not None else "ceiling not on file",
                     f"within IPS v{c['ips_version']}" if c["ips_version"] else "no IPS on file"]
            if c["not_read"]:
                parts.append(f"not read against: {', '.join(c['not_read'])}")
            rows.append((f"Check · {c['label']}", " · ".join(parts)))
        outside = [c for c in r["checks"] if c["kind"] != "account"]
        if outside:
            unread = [f"{c['label']} ({c['owner']})" for c in outside if c["ceiling"] is None]
            parts = [f"{len(outside) - len(unread)} within their owner's ceiling"]
            if unread:
                parts.append(f"ceiling not on file for {', '.join(unread)}")
            rows.append(("Check · held elsewhere", " · ".join(parts)))
        if r["likelihoods"]:
            rows.append(("Likelihood, and on policy targets", " · ".join(
                f"{g['goal']}: likelihood {g['likelihood']:.0%}, " + (f"on policy targets {g['on_policy_targets']:.0%}"
                if g["on_policy_targets"] is not None else "no figure on policy targets (no share recorded)")
                for g in r["likelihoods"])))
        rows.append(("In no portfolio", say(r["unassigned"])))
        rows.append(("Changes", f"{hp.CHANGES}. Assigning is not transferring"))
        return rows
