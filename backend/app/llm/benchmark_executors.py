"""The conversation's tools for what a benchmark series is (B-503): read the benchmarks in use, and record from a
document whether one is price only or total return.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card
in ``preview_change``. The card is the module's ``prepare``: every check the write makes, nothing written.
``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any


def _error(exc):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _given(inputs: dict) -> dict:
    return {k: inputs.get(k) for k in ("symbol", "basis", "document", "note")}


class BenchmarkExecutors:
    """Needs the host's session, firm_id, role and _me()."""

    def _benchmark_map(self) -> dict:
        return {"read_benchmarks": self.read_benchmarks, "record_benchmark_basis": self.record_benchmark_basis}

    async def read_benchmarks(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import benchmarks

        if str(self.role) not in benchmarks.READERS:
            raise _error("Benchmarks are read by the firm's staff.")
        result = await benchmarks.view(self.session, firm_id=self.firm_id)
        items = result["benchmarks"]
        result["message"] = (
            f"{len(items)} benchmark instrument(s): " + "; ".join(
                f"{b['symbol']} {b['basis_label']}" + (f" in {b['currency']}, closes to {b['last']}" if b["last"] else ", no closes held")
                for b in items) + "." if items else "No model names a benchmark.")
        return result

    async def record_benchmark_basis(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import benchmarks

        try:
            me = await self._me()
            out = await benchmarks.record(self.session, firm_id=self.firm_id, role=str(self.role),
                                          by=me.full_name or me.email, **_given(inputs))
        except benchmarks.BenchmarkError as exc:
            raise _error(exc)
        out["message"] = f"Recorded: {out['recorded']} is {out['basis_label']}."
        return out

    async def _benchmark_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What the Confirm card names, refused for the reasons the record would be refused."""
        from app.aurea_core import benchmarks

        try:
            p = await benchmarks.prepare(self.session, firm_id=self.firm_id, role=str(self.role), **_given(inputs))
        except benchmarks.BenchmarkError as exc:
            raise _error(exc)
        instrument, before = p["instrument"], p["before"]
        return [("Benchmark", f"{instrument.symbol} · {instrument.name}"), ("Currency", instrument.currency),
                ("Closes from", ", ".join(p["sources"]) or "None held"),
                ("Stands", before["basis_label"] + (f" · {before['document']}" if before["document"] else "")),
                ("Becomes", benchmarks.LABELS[p["basis"]]), ("Document", p["document"]), ("Note", p["note"]),
                ("Used by", ", ".join(p["used_by"]) or "No model"),
                ("Alpha", "May be shown, where like for like" if p["basis"] == benchmarks.TOTAL_RETURN else "Not shown against it")]
