"""The conversation's tools for the account a custodian opened for a New Zealand onboarding case (B-751).

Mixed into ``ToolExecutors`` through ``NzLicenceExecutors``. The Confirm card is the module's ``prepare``: every check
the write makes, nothing written.
"""
from __future__ import annotations

from typing import Any

NZ_CUSTODY_GATED = ("record_custodian_account",)


class NzCustodyExecutors:
    """Needs the host's session, role, user_id, _firm(), _shelf_user() and _nz_actor()."""

    def _nz_custody_map(self) -> dict:
        return {"read_custodian_account": self.read_custodian_account, "record_custodian_account": self.record_custodian_account}

    async def read_custodian_account(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import nz_custody
        from app.llm.executors import ExecutorError

        firm = await self._firm()
        try:
            result = await nz_custody.overview(self.session, firm, case_id=inputs.get("case_id") or None)
        except nz_custody.CustodyError as exc:
            raise ExecutorError(str(exc))
        if not result["applies"]:
            result["message"] = ("A custodian's account is recorded by a person for a firm in New Zealand. Elsewhere the account "
                                 "opener records what the connected custodian returns.")
            return result
        c = result["counts"]
        result["message"] = (
            f"{c['accounts']} activated onboarding account(s): {c['recorded']} with the custodian's account on record, "
            f"{c['not_on_file']} with none on file, {c['opened_without_record']} marked open with no record behind it. "
            "Not on file means nothing is recorded here, not that no account exists. Nothing is transferred into an account "
            "until the custodian's account is on record.")
        return result

    async def _custodian_account_step(self, inputs: dict, *, write: bool):
        from app.aurea_core import nz_custody
        from app.llm.executors import ExecutorError

        terms = {k: inputs.get(k) for k in ("case_id", "custodian", "platform", "account_reference", "opened_on", "document", "reason")}
        try:
            if write:
                return await nz_custody.record(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                               actor=await self._nz_actor(), **terms)
            return await nz_custody.prepare(self.session, await self._firm(), self.role, **terms)
        except nz_custody.CustodyError as exc:
            raise ExecutorError(str(exc))

    async def _custodian_account_preview(self, inputs: dict) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time

        p = await self._custodian_account_step(inputs, write=False)
        before, case = p["before"], p["case"]
        on_record = (f"{before.custodian}, {before.account_reference}, version {before.version}" if before
                     else f"Reference {case.custodian_account_id}, with no record behind it" if case.custodian_account_id else "Not on file")
        return [("Account", case.prospect_name), ("Mandate", p["mandate"].name if p["mandate"] else None),
                ("Track", p["track"].name if p["track"] else None), ("On record", on_record),
                ("Custodian", p["custodian"]),
                ("Custodian taken from", "The mandate's DIMS custodian record (FMC Act 2013 s 445)" if p["dims"] is not None else None),
                ("Platform", p["platform"]), ("Account reference", p["account_reference"]),
                ("Opened", firm_time.spoken(p["opened_on"])), ("Document", p["document"]), ("Reason", p["reason"]),
                ("Effect", "The account reads as opened at the custodian from this record, and a transfer in may then be started")]

    async def record_custodian_account(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import firm_time

        done = await self._custodian_account_step(inputs, write=True)
        r, state = done["record"], done["state"]
        return {"applies": True, "as_of": firm_time.today(await self._firm()).isoformat(), "accounts": [done],
                "counts": {"accounts": 1, "recorded": 1, "not_on_file": 0, "opened_without_record": 0},
                "message": (f"Recorded account {r['account_reference']} at {r['custodian']} for {done['account']}, opened "
                            f"{r['opened_on']}. " + (f"The account now stands at {state['state'].replace('_', ' ')}, "
                                                     f"with {state['owner']}." if state else ""))}
