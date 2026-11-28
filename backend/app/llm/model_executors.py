"""The conversation's tools for governed model portfolios (B-431): read a model with its versions and monitoring
figures, propose a version, decide it, record a quarterly review, and retire a model. Mixed into ``ToolExecutors``
(app/llm/executors.py), which registers the tools and asks this for their Confirm cards. Every card is the module's
``prepare_*``: every check the write makes, nothing written. ``ExecutorError`` is imported where it is raised, because
executors.py imports this module.
"""
from __future__ import annotations

import json
from typing import Any

MODEL_TOOLS = ("read_model", "propose_model_version", "decide_model_version", "record_model_review", "retire_model",
               "move_mandate_model")
PROPOSAL_TERMS = ("model", "lines", "pack", "pack_document", "label", "vintage", "drift_band", "benchmark_symbol")
DECISION_TERMS = ("model", "decision", "minutes_document", "meeting_on", "reason")
REVIEW_TERMS = ("model", "document", "outcome", "reviewed_on", "note")
RETIRE_TERMS = ("model", "step", "document", "reason", "move_by", "successor")
MOVE_TERMS = ("mandate_id", "model", "reason")


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _terms(inputs: dict, keys) -> dict:
    out = {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}
    if isinstance(out.get("lines"), str):
        try:
            out["lines"] = json.loads(out["lines"])
        except ValueError:
            raise _error(ValueError("lines is a list of {symbol, target_weight}."))
    if "lines" in out and not isinstance(out["lines"], list):
        raise _error(ValueError("lines is a list of {symbol, target_weight}."))
    return out


def _pct(value) -> str:
    return "none" if value is None else f"{value:.1%}"


def _line_rows(lines: list[dict]) -> list[tuple[str, str]]:
    """Each line that stands or would stand: what it was, what it becomes, and what is recorded beside it."""
    rows = []
    for l in lines:
        name = l.get("symbol") or "Cash"
        weight = f"{_pct(l['from'])} becomes {_pct(l['to'])}" if l.get("from") != l.get("to") else f"{_pct(l['to'])}, unchanged"
        said = [l["asset_class"].replace("_", " "), weight]
        if l.get("role"):
            said.append(f"role {l['role']}")
        if l.get("substitute"):
            said.append(f"substitute {l['substitute']}")
        if l.get("band"):
            said.append(f"line band {l['band']:.1%}")
        if l.get("to") is not None and l.get("barred"):
            said.append(l["barred"])
        elif l.get("to") is not None and l.get("shelf") == "watch":
            said.append("on watch")
        rows.append((f"Line {name}", ", ".join(said)))
    return rows


def _assumptions(version: int | None, vintage: str | None) -> str:
    if version is None:
        return "No planning assumption version is on file, so none is referenced"
    return f"Version {version}, vintage {vintage}" if vintage else f"Version {version}, which has no vintage name"


def _following(figures: dict, say) -> str:
    n, ips = figures.get("followers", 0), figures.get("followers_under_ips", 0)
    said = f"{n} mandate(s), {say(figures.get('value') or 0)}"
    return said + (f"; {ips} measured against an accepted IPS, whose class weights do not move" if ips else "")


class ModelExecutors:
    """Needs the host's session, firm_id, role, _firm() and _me()."""

    def _model_map(self) -> dict:
        return {k: getattr(self, k) for k in MODEL_TOOLS}

    async def _model_result(self, firm, mp, message: str) -> dict[str, Any]:
        from app.aurea_core import model_governance as mg

        return {**await mg.view(self.session, firm, mp), "message": message}

    async def read_model(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import model_governance as mg

        firm = await self._firm()
        if not str(inputs.get("model") or "").strip():
            result = await mg.overview(self.session, firm)
            cover = result["coverage"]
            governed = sum(1 for m in result["models"] if m["state"] in ("governed", "retiring"))
            waiting = sum(1 for m in result["models"] if m["pending"])
            share = "not assessed" if cover["share"] is None else f"{cover['share']:.0%}"
            result["message"] = (f"{len(result['models'])} model(s), {governed} governed, {waiting} version(s) waiting for a decision. "
                                 f"Managed assets inside approved versions: {share} ({cover['covered_mandates']} of "
                                 f"{cover['mandates']} mandates).")
            return result
        try:
            mp = await mg.find(self.session, firm_id=self.firm_id, ref=inputs.get("model"))
        except mg.ModelError as exc:
            raise _error(exc)
        result = await mg.view(self.session, firm, mp)
        now, waiting, review, watched = result["in_force"], result["pending"], result["review"], result["monitoring"]
        said = [f"{mp.name}: " + (f"{result['state']}, version {now['label']} approved {now['decided_on']} by {now['decided_by']}."
                                  if now else "not governed; no version has been approved.")]
        if now:
            v = result["vintage"]
            said.append(f"Assumptions: {_assumptions(v['built_on_version'], v['built_on'])}."
                        + (f" The firm's assumptions have since moved to version {v['latest_version']}." if v["moved_on"] else ""))
        if waiting:
            said.append(f"{waiting['label']}, proposed by {waiting['proposed_by']}, waits for a decision by a different person of "
                        "the portfolio team or research.")
        if review:
            said.append(f"Next review {'was due' if review['overdue'] else 'due'} {review['next_due']}.")
        said.append(f"{watched['followers']} mandate(s) follow it, {watched['outside_band']} outside the band.")
        result["message"] = " ".join(said)
        return result

    async def propose_model_version(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import model_governance as mg

        firm = await self._firm()
        try:
            row = await mg.propose(self.session, firm, await self._me(), **_terms(inputs, PROPOSAL_TERMS))
        except mg.ModelError as exc:
            raise _error(exc)
        mp = await mg.find(self.session, firm_id=self.firm_id, ref=str(row.model_id))
        return await self._model_result(
            firm, mp, f"Proposed {mp.name} {row.label}: {mg.CHANGE_CLASSES[row.change_class].lower()}. The model is unchanged. A "
                      "different person of the portfolio team or research approves or rejects it from the committee minutes.")

    async def decide_model_version(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import model_governance as mg

        firm = await self._firm()
        try:
            p = await mg.decide(self.session, firm, await self._me(), **_terms(inputs, DECISION_TERMS))
        except mg.ModelError as exc:
            raise _error(exc)
        mp, v = p["model"], p["version"]
        if p["decision"] == "reject":
            return await self._model_result(firm, mp, f"Rejected {mp.name} {v.label}. The model is unchanged.")
        return await self._model_result(
            firm, mp, f"Approved {mp.name} {v.label}. The model now holds its lines and changes only through another approved "
                      f"version. {p['followers']} mandate(s) follow it; a rebalance proposed on an earlier version will be "
                      f"refused. No order was placed. The quarterly review is due {p['review_due'].isoformat()}.")

    async def record_model_review(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import model_governance as mg

        firm = await self._firm()
        try:
            p = await mg.record_review(self.session, firm, await self._me(), **_terms(inputs, REVIEW_TERMS))
        except mg.ModelError as exc:
            raise _error(exc)
        mp = p["model"]
        return await self._model_result(
            firm, mp, f"Recorded the review of {mp.name} {p['version'].label}: {mg.OUTCOMES[p['outcome']].lower()}, with the "
                      f"figures as they stand today. The next is due {p['next_due'].isoformat()}. The model is unchanged.")

    async def retire_model(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import model_governance as mg

        firm = await self._firm()
        try:
            p = await mg.record_retirement(self.session, firm, await self._me(), **_terms(inputs, RETIRE_TERMS))
        except mg.ModelError as exc:
            raise _error(exc)
        mp = p["model"]
        if p["step"] == "retiring":
            message = (f"Recorded the retirement plan for {mp.name}. No new mandate is put on it, and {p.get('tasks', 0)} task(s) "
                       "went to the followers' advisers. No mandate was moved.")
        elif p["step"] == "withdraw":
            message = f"Withdrew the retirement plan for {mp.name}. It stays governed, and its open move tasks were dismissed."
        else:
            message = f"{mp.name} is retired. Its versions and minutes stay on record."
        return await self._model_result(firm, mp, message)

    async def move_mandate_model(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import model_governance as mg

        firm = await self._firm()
        try:
            p = await mg.move_mandate(self.session, firm, await self._me(), **_terms(inputs, MOVE_TERMS))
        except mg.ModelError as exc:
            raise _error(exc)
        closed = len(p["open_proposals"])
        return await self._model_result(
            firm, p["to"], f"{p['mandate'].name} now follows {p['to'].name}"
                           + (f" instead of {p['from'].name}" if p["from"] else "") + "."
                           + (f" {closed} open rebalance proposal(s) worked to the old model were closed." if closed else "")
                           + " No order was placed and the client was not contacted.")

    async def _model_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, markets, model_governance as mg

        firm = await self._firm()
        say = markets.money_for(firm)
        me = await self._me()
        try:
            if tool_key == "propose_model_version":
                p = await mg.prepare_proposal(self.session, firm, me, **_terms(inputs, PROPOSAL_TERMS))
                mp, f = p["model"], p["figures"]
                band = (f"{p['previous_drift_band']:.1%} becomes {p['drift_band']:.1%}"
                        if abs(p["drift_band"] - p["previous_drift_band"]) > 1e-9 else f"{p['drift_band']:.1%}, unchanged")
                benchmark = (f"{p['previous_benchmark'] or 'none'} becomes {p['benchmark'] or 'none'}"
                             if p["benchmark"] != p["previous_benchmark"] else None)
                ceiling = f.get("lowest_equity_ceiling")
                return [("Model", mp.name), ("Version", p["label"]), ("Change", mg.CHANGE_CLASSES[p["change_class"]]),
                        *_line_rows(f["lines"]), ("Band", band), ("Benchmark", benchmark),
                        ("Assumptions", _assumptions(p["assumption_version"], p["vintage"])),
                        ("Followers", _following(f, say)),
                        ("Equity", _pct(f["equity"]) + (f"; the lowest follower's capacity ceiling is {ceiling:.0%}" if ceiling is not None else "")),
                        ("Case", p["pack"]), ("Proposal pack", p["pack_document"]),
                        ("Effect", "The model does not change. A different person of the portfolio team or research decides it")]
            if tool_key == "decide_model_version":
                p = await mg.prepare_decision(self.session, firm, me, **_terms(inputs, DECISION_TERMS))
                mp, v = p["model"], p["version"]
                approve = p["decision"] == "approve"
                f = v.figures or {}
                return [("Decision", "Approve" if approve else "Reject"), ("Model", mp.name), ("Version", v.label),
                        ("Change", mg.CHANGE_CLASSES[v.change_class]),
                        ("Proposed", f"{v.proposed_by_name}, {firm_time.spoken(v.proposed_on)}"),
                        *_line_rows(f.get("lines") or []),
                        ("Band", f"{float(v.previous_drift_band):.1%} becomes {float(v.drift_band):.1%}"
                         if abs(float(v.drift_band) - float(v.previous_drift_band)) > 1e-9 else f"{float(v.drift_band):.1%}, unchanged"),
                        ("Benchmark", f"{v.previous_benchmark_symbol or 'none'} becomes {v.benchmark_symbol or 'none'}"
                         if v.benchmark_symbol != v.previous_benchmark_symbol else None),
                        ("Assumptions", _assumptions(v.assumption_version, v.vintage)),
                        ("Followers", f"{p['followers']} mandate(s)"), ("Case", v.pack), ("Proposal pack", v.pack_document),
                        ("Minutes", p["minutes"]), ("Meeting", firm_time.spoken(p["on"])), ("Reason", p["reason"]),
                        ("Effect", ("The model takes these lines and changes only through another approved version. Rebalances are "
                                    "worked to it; a client's IPS still outranks it. No order is placed") if approve
                         else "The model is unchanged"),
                        ("Next review", firm_time.spoken(p["review_due"]) if approve else None)]
            if tool_key == "record_model_review":
                p = await mg.prepare_review(self.session, firm, me, **_terms(inputs, REVIEW_TERMS))
                mp, f = p["model"], p["figures"]
                barred = [f"{l['symbol']} is {l['barred']}" for l in f["lines"] if l.get("barred")]
                return [("Model", f"{mp.name} {p['version'].label}"), ("Review held", firm_time.spoken(p["on"])),
                        ("Outcome", mg.OUTCOMES[p["outcome"]]), ("Review pack", p["document"]), ("Note", p["note"]),
                        ("Followers today", f"{f['followers']} mandate(s), {say(f['value'])}"),
                        ("Outside the band today", f"{f['outside_band']} of {f['followers']}"),
                        ("Held outside the model today", f"{say(f['off_model_value'])}"
                         + (f" ({f['off_model_share']:.1%})" if f["off_model_share"] is not None else "")),
                        ("Lines taking no new money", "; ".join(barred) or None),
                        ("Next review", firm_time.spoken(p["next_due"])),
                        ("Effect", "Added to the record and not edited. The model does not change")]
            if tool_key == "move_mandate_model":
                p = await mg.prepare_move(self.session, firm, me, **_terms(inputs, MOVE_TERMS))
                ceiling = p["ceiling"]
                return [("Client", p["household"].name), ("Mandate", p["mandate"].name),
                        ("From", p["from"].name if p["from"] else "No model"),
                        ("To", p["to"].name + (f" {p['approved'].label}" if p["approved"] else ", no approved version")),
                        ("Equity", _pct(p["equity"]) + (f"; capacity ceiling {ceiling:.0%}" if ceiling is not None
                                                        else "; no capacity for loss on file, so no ceiling is checked")),
                        ("IPS", f"Version {p['policy'].version} still sets the weights" if p["policy"] else None),
                        ("Open rebalances closed", str(len(p["open_proposals"])) if p["open_proposals"] else None),
                        ("Reason", p["reason"]), ("Effect", "No order is placed and the client is not contacted")]
            p = await mg.prepare_retirement(self.session, firm, me, **_terms(inputs, RETIRE_TERMS))
            mp, step = p["model"], p["step"]
            names = ", ".join(m.name for m in p["followers"][:6]) + (" and more" if len(p["followers"]) > 6 else "")
            return [("Model", mp.name),
                    ("Step", {"retiring": "Record the retirement plan", "withdraw": "Withdraw the retirement plan",
                              "retired": "Record it retired"}[step]),
                    ("Followers", f"{len(p['followers'])}: {names}" if p["followers"] else "None"),
                    ("Move followers by", firm_time.spoken(p["move_by"]) if p["move_by"] else None),
                    ("Successor named", p["successor"].name if p["successor"] else None),
                    ("Plan recorded by", p["plan"].by_name if p["plan"] else None),
                    ("Minutes", p["document"]), ("Reason", p["reason"]),
                    ("Effect", {"retiring": f"No new mandate is put on it. {len(p['followers'])} task(s) to the followers' advisers. "
                                            "No mandate is moved",
                                "withdraw": "It stays governed and open to new mandates",
                                "retired": "It takes no mandate and no new version. Its record stays"}[step])]
        except mg.ModelError as exc:
            raise _error(exc)
