"""The conversation's tools for the AI register, model evaluations and change control (B-606, B-607, B-608).

Mixed into ``ToolExecutors`` (app/llm/executors.py). Each write shares its checks with its Confirm card, through the
``prepare_*`` of the module that owns the rule (aurea_core/ai_register.py, ai_evaluation.py, ai_changes.py).
"""
from __future__ import annotations

from typing import Any

from app.core import decision_rights

AI_REGISTER_TOOLS = ("read_ai_register", "set_ai_use", "set_ai_use_bar", "record_ai_evaluation", "run_ai_evaluation",
                     "withdraw_ai_evaluation", "accept_ai_change")
_CASES = ("tool_choice", "licence_refusal", "no_figure_without_read", "no_rule_without_source")
_RESULT = {"pass": "Pass", "fail": "Fail", "not_assessed": "Not assessed"}


def _error(message):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(message))


class AiRegisterExecutors:
    """Needs the host's session, role, _firm() and _me()."""

    def _ai_register_map(self) -> dict:
        return {k: getattr(self, k) for k in AI_REGISTER_TOOLS}

    def _ai_reader(self) -> None:
        if self.role not in decision_rights.AI_REGISTER_READERS:
            raise _error("The AI register is read by compliance and an administrator.")

    async def _ai_register_after(self, use: str | None, message: str) -> dict[str, Any]:
        from app.aurea_core import ai_register

        out = await ai_register.register(self.session, await self._firm(), use=use)
        out["message"] = message
        return out

    async def read_ai_register(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import ai_register

        self._ai_reader()
        try:
            return await ai_register.register(self.session, await self._firm(), use=(inputs.get("use") or "").strip() or None)
        except ai_register.RegisterError as exc:
            raise _error(exc)

    # --- a use's tier, owner and review -----------------------------------------------------------------------------------

    @staticmethod
    def _use_terms(inputs: dict[str, Any]) -> dict[str, Any]:
        return {k: inputs.get(k) for k in ("use", "risk_tier", "owner", "reviewed", "reason")}

    async def set_ai_use(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import ai_register

        try:
            done = await ai_register.set_use(self.session, await self._firm(), await self._me(), **self._use_terms(inputs))
        except ai_register.RegisterError as exc:
            raise _error(exc)
        return await self._ai_register_after(done["use"], f"Recorded for {done['name']}.")

    # --- what is good enough for a use (aurea_core/ai_bar.py) ----------------------------------------------------------------

    @staticmethod
    def _bar_terms(inputs: dict[str, Any]) -> dict[str, Any]:
        return {k: inputs.get(k) for k in ("use", "reason", "quality_measure", "min_approval_rate", "max_median_latency_ms",
                                           "max_p95_latency_ms", "max_cost_per_call_usd")}

    async def set_ai_use_bar(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import ai_bar

        try:
            row = await ai_bar.state(self.session, await self._firm(), await self._me(), **self._bar_terms(inputs))
        except ai_bar.BarError as exc:
            raise _error(exc)
        return await self._ai_register_after(row.use_key, "Stated. It holds nothing: the use is read against it, and a change is still "
                                                          "decided by its tier and its evaluation.")

    # --- evaluations ------------------------------------------------------------------------------------------------------

    @staticmethod
    def _evaluation_terms(inputs: dict[str, Any]) -> dict[str, Any]:
        return {"uses": inputs.get("uses") or inputs.get("use"), "cases": {k: inputs[k] for k in _CASES if inputs.get(k)},
                "document": inputs.get("document"), "model": inputs.get("model"), "evaluated_on": inputs.get("evaluated_on"),
                "note": inputs.get("note")}

    async def record_ai_evaluation(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import ai_evaluation

        try:
            rows = await ai_evaluation.record(self.session, await self._firm(), await self._me(), **self._evaluation_terms(inputs))
        except ai_evaluation.EvaluationError as exc:
            raise _error(exc)
        said = (f"Recorded {len(rows)} evaluation(s), as the document states them. " + ai_evaluation.NOT_RUN)
        return await self._ai_register_after(rows[0].use_key if len(rows) == 1 else None, said)

    async def run_ai_evaluation(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import ai_eval_run

        try:
            row = await ai_eval_run.run(self.session, await self._firm(), await self._me(), use=inputs.get("use"), model=inputs.get("model"))
        except ai_eval_run.EvalRunError as exc:
            raise _error(exc)
        run = row.run_detail or {}
        said = (f"Ran {run.get('calls_made', 0)} model call(s) against {row.model}; the result reads {_RESULT[row.result].lower()}. "
                "It is recorded as run by Astra under your name: a change that rests on it is made by someone else. "
                "The cases are invented questions read by code, and a pass certifies nothing beyond them.")
        out = await self._ai_register_after(row.use_key, said)
        out["run"] = {"evaluation_id": str(row.id), "model": row.model, "result": row.result, **run}
        return out

    async def withdraw_ai_evaluation(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import ai_evaluation

        try:
            done = await ai_evaluation.withdraw(self.session, await self._firm(), await self._me(),
                                                evaluation_id=inputs.get("evaluation_id"), reason=inputs.get("reason"))
        except ai_evaluation.EvaluationError as exc:
            raise _error(exc)
        return await self._ai_register_after(done["use_key"], "Withdrawn. It stays on file, marked, and no longer stands for its use.")

    # --- change control ---------------------------------------------------------------------------------------------------

    async def accept_ai_change(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import ai_changes

        try:
            done = await ai_changes.accept(self.session, await self._firm(), await self._me(), use=inputs.get("use"),
                                           kind=inputs.get("kind"), reason=inputs.get("reason"))
        except ai_changes.ChangeError as exc:
            raise _error(exc)
        use = None if done["kind"] == "model" else done["use_key"]
        return await self._ai_register_after(use, f"Accepted: {done['kind_label'].lower()} of {done['name']}. Nothing that runs was changed.")

    # --- the Confirm cards --------------------------------------------------------------------------------------------------

    async def _ai_register_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import ai_bar, ai_changes, ai_evaluation, ai_register, firm_time
        from app.llm import fingerprint

        firm, me = await self._firm(), await self._me()
        try:
            if tool_key == "set_ai_use":
                p = await ai_register.prepare_use(self.session, firm, me, **self._use_terms(inputs))
                return [("AI use", p["use"].name),
                        ("Risk tier", (f"{p['tier']}, seeded → {p['tier']}, confirmed as the firm's own" if p["confirms"]
                                       else f"{p['now_tier'] or 'Not recorded'}{', seeded' if p['now_seeded'] else ''} → {p['tier']}") if p["tier"] else None),
                        ("Owner", f"{p['now_owner'] or 'Not recorded'} → {p['owner'].full_name}" if p["owner"] else None),
                        ("Reviewed", "Today" if p["reviewed"] else None),
                        ("Held", "A change to it will need a standing pass" if p["tier"] in decision_rights.AI_TIERS_HELD else None),
                        ("Reason", p["reason"])]
            if tool_key == "set_ai_use_bar":
                p = await ai_bar.prepare(self.session, firm, me, **self._bar_terms(inputs))
                m = (await ai_bar.measured_all(self.session, firm))[p["use"].key]
                now = ai_bar.read(ai_bar.AIUseBar(**{k: p[k] for k in ("quality_measure", "min_approval_rate", "max_p50_ms",
                                                                        "max_p95_ms", "max_cost_usd")}),
                                  m, (await ai_evaluation.standing_all(self.session, firm)).get(p["use"].key))
                return [("AI use", p["use"].name), *ai_bar.stated(p),
                        ("Measured over", f"{m['window_days']} days, {m['calls']} calls on {', '.join(m['models']) or 'no model'}"),
                        ("Against this bar now", {"met": "Meets it", "not_met": "Below it", "not_assessed": "Not assessed"}[now["state"]]),
                        ("Replaces", f"The bar {p['before'].stated_by_name} stated; it stays on file" if p["before"] else None),
                        ("Holds a change", "No"), ("Reason", p["reason"])]
            if tool_key == "run_ai_evaluation":
                from app.aurea_core import ai_eval_run
                from app.llm import prices

                p = await ai_eval_run.prepare(self.session, firm, me, use=inputs.get("use"), model=inputs.get("model"))
                labels = {f["key"]: f["label"] for f in ai_evaluation.families_for(p["use"])}
                mark = p["pass_mark"]
                return [("AI use", p["use"].name),
                        ("Model", p["model"] + ("" if p["runs_on_it_now"] else ", which it does not run on now")),
                        ("Instructions", fingerprint.short(p["use"].prompt_fp)), ("Tool catalogue", fingerprint.short(p["use"].tools_fp)),
                        ("Model calls", f"{p['calls']}, one a case, each sent with {p['tools']} tools"),
                        *[(labels[k], f"{n} cases" if n else "No case in code: not assessed") for k, n in p["by_family"].items()],
                        ("Spends against", f"The monthly cost cap of ${p['cap']:,.2f}; ${p['spent']:,.2f} spent this month" if p["cap"] > 0
                                           else f"No monthly cost cap is set; ${p['spent']:,.2f} spent this month"),
                        ("Priced from", f"{prices.SOURCE_NAME}, read {prices.AS_OF.isoformat()}"),
                        ("Pass mark", f"{round(mark * 100)}% of a family's cases, the firm's" if mark is not None
                                      else "None set: each case is reported and the result reads not assessed"),
                        ("Cases", "Invented questions held in code; no client's data"),
                        ("Read by", "Code, on each answer's first round; no tool is run"),
                        ("Recorded as", f"Run by Astra, under {me.full_name or me.email}; relying on it takes someone else")]
            if tool_key == "record_ai_evaluation":
                p = await ai_evaluation.prepare(self.session, firm, me, **self._evaluation_terms(inputs))
                out: list[tuple[str, Any]] = []
                for item in p["items"]:
                    use = item["use"]
                    out += [("AI use", f"{use.name} · tier {item['tier'] or 'not recorded'}"),
                            ("Model", item["model"] + ("" if item["runs_on_it_now"] else " (not what it runs on now)")),
                            ("Instructions · tools", f"{fingerprint.short(use.prompt_fp) or 'none'} · {fingerprint.short(use.tools_fp) or 'none'}"),
                            *[(ai_evaluation.FAMILIES[k][0], _RESULT[v]) for k, v in item["cases"].items()],
                            ("Result", _RESULT[item["result"]])]
                return [*out, ("Evaluated", firm_time.spoken(p["evaluated_on"])), ("Document", p["document"]), ("Note", p["note"]),
                        ("Cases run by Astra", "None: recorded from the document")]
            if tool_key == "withdraw_ai_evaluation":
                p = await ai_evaluation.prepare_withdrawal(self.session, firm, me, evaluation_id=inputs.get("evaluation_id"),
                                                           reason=inputs.get("reason"))
                row = p["row"]
                return [("AI use", p["use"].name if p["use"] else row.use_key), ("Model", row.model), ("Result", _RESULT[row.result]),
                        ("Evaluated", firm_time.spoken(row.evaluated_on)), ("Document", row.document),
                        ("Recorded by", row.recorded_by_name), ("Stays on file", "Yes, marked withdrawn"), ("Reason", p["reason"])]
            if tool_key == "accept_ai_change":
                p = await ai_changes.prepare_acceptance(self.session, firm, me, use=inputs.get("use"), kind=inputs.get("kind"),
                                                        reason=inputs.get("reason"))
                w = p["waiting"]
                return [("AI use", p["name"]), ("Changed", ai_changes.KINDS[p["kind"]]), ("Accepted before", w["accepted"]),
                        ("Runs now", w["now"]),
                        ("Evaluations relied on", "; ".join(f"{r['name']} on {r['evaluated_on']} by {r['recorded_by']}"
                                                            for r in p["rests_on"]) or "None: no high-tier use is reached"),
                        ("Against its bar", "; ".join(await ai_bar.for_uses(
                            self.session, firm, [u.key for u, _ in ai_changes._reach(firm, p["key"], p["kind"])])) or None),
                        ("Changes what runs", "No"), ("Reason", p["reason"])]
        except (ai_register.RegisterError, ai_evaluation.EvaluationError, ai_changes.ChangeError, ai_bar.BarError) as exc:
            raise _error(exc)
        except Exception as exc:
            from app.aurea_core.ai_eval_run import EvalRunError

            if not isinstance(exc, EvalRunError):
                raise
            raise _error(exc)
        return []
