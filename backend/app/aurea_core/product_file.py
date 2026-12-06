"""The product file (B-551, L200-6 section 15 row 18): one read-only view of one product, whole.

It holds the five lenses of the approval memo (economics, tax, liquidity, operations, suitability), and under each lens the
readings other modules already keep for the product: the shelf decision's cost terms, the scheme's recorded expense ratio, the
tax class, the exit load and inflow status, a debt scheme's maturity, the target market's liquidity and lock-in. It carries the
product's tier and sign-off, its target market and the shelf decision, and the alternatives that were rejected where a person
recorded the product among them (a program selection's declined or deferred lines, and an adviser's alternatives that name it).

It only reads. It writes nothing, adds no table and works out no figure: every item is what another module holds, with that
module's document, and a lens or reading nothing is recorded for reads "not assessed". The remaining parts of the memo
(readiness, counterparty, training, sales limits) are carried as the memo has them. An adviser sees the alternatives rejected
for their own clients' households only; the others see the firm's.
"""
from __future__ import annotations

import re
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import (category_checks, debt_facts, firm_time, product_distribution as pd, program_selection, scheme_facts, shelf)
from app.models.advice_file import AdviceRecommendation
from app.models.enums import UserRole
from app.models.identity import User
from app.models.graph import Household
from app.models.portfolio import Instrument
from app.models.program_selection import ProgramOption, ProgramSelection
from app.models.tenant import Firm

NOT_ASSESSED = "not assessed"
LENSES = ("economics", "tax", "liquidity", "operations", "suitability")
LABELS = {"economics": "Economics", "tax": "Tax", "liquidity": "Liquidity", "operations": "Operations", "suitability": "Suitability"}
OTHER_PARTS = ("operational_readiness", "counterparty", "training", "sales_limits")
REJECTED = ("declined", "deferred")


def _item(key: str, label: str, value, source: str | None = None, as_of: str | None = None) -> dict:
    """One reading. A value nobody recorded is not assessed, and says so."""
    if value in (None, "", [], {}):
        return {"key": key, "label": label, "state": NOT_ASSESSED, "value": None, "source": None, "as_of": None}
    return {"key": key, "label": label, "state": "recorded", "value": str(value), "source": source, "as_of": as_of}


def _pct(x: float | None) -> str | None:
    return None if x is None else f"{round(x, 4):g}%"


def _memo(parts: list[dict]) -> dict[str, dict]:
    return {p["part"]: p for p in parts}


async def _alternatives(session: AsyncSession, firm: Firm, inst: Instrument, user: User | None) -> dict:
    """Where a person recorded this product as an option not taken. Never worked out: a program line names the instrument,
    and an adviser's alternative counts only where its own words name the symbol or the product."""
    from app.aurea_core import advisers

    mine: set[uuid.UUID] | None = None
    if user is not None and str(user.role) == str(UserRole.ADVISER):
        owned = await advisers.of_households(session, firm.id)
        mine = {h for h, a in owned.items() if a == user.id}
    names = {h.id: h.name for h in (await session.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
    # A program line counts for the selection in force: the latest version of each household.
    in_force = await program_selection._in_force(session, firm.id)
    lines = []
    for household_id, sel in in_force.items():
        if mine is not None and household_id not in mine:
            continue
        for o in (await session.execute(select(ProgramOption).where(ProgramOption.selection_id == sel.id, ProgramOption.instrument_id == inst.id)
                                         .order_by(ProgramOption.position))).scalars().all():
            if o.status in REJECTED:
                lines.append({"source": "program selection", "household": names.get(household_id), "option": o.product or inst.name,
                              "program": program_selection.PROGRAMS[o.program]["label"], "status": o.status, "why": o.reason,
                              "decided_on": sel.decided_on.isoformat(), "document": sel.document})
    words = [w for w in {inst.symbol, inst.name} if w and len(w) >= 3]
    pattern = re.compile(r"(?<!\w)(?:%s)(?!\w)" % "|".join(re.escape(w) for w in words), re.I) if words else None
    if pattern is not None:
        for r in (await session.execute(select(AdviceRecommendation).where(AdviceRecommendation.firm_id == firm.id)
                                        .order_by(AdviceRecommendation.recommended_on.desc()))).scalars().all():
            if mine is not None and r.household_id not in mine:
                continue
            for alt in r.alternatives or []:
                if pattern.search(str(alt.get("option") or "")):
                    lines.append({"source": "advice file", "household": names.get(r.household_id), "option": alt.get("option"), "program": None,
                                  "status": "rejected", "why": alt.get("why_rejected"), "decided_on": r.recommended_on.isoformat(), "document": None})
    lines.sort(key=lambda x: x["decided_on"], reverse=True)
    return {"lines": lines, "count": len(lines), "scope": "the clients you advise" if mine is not None else "the firm",
            "note": "Only where a person recorded this product as an option not taken; none here does not mean none was weighed."}


async def reading(session: AsyncSession, firm: Firm, inst: Instrument, *, role, user: User | None = None) -> dict:
    """One product's file. Reads only; the readings are other modules' and each carries its own source."""
    today = firm_time.today(firm)
    state = await pd.offerable(session, firm, inst)
    memo = state["approval"]
    held = _memo(memo["parts"])
    tier, tm, decision, signed = state["tier"], state["target_market"], state["decision"], state["signoff"]
    is_scheme = scheme_facts.is_scheme(inst)

    scheme = await scheme_facts.view(session, firm, inst) if is_scheme and scheme_facts.applies(firm) else None
    facts = {f["key"]: f for f in (scheme or {}).get("facts", [])}
    checked = None
    if is_scheme and category_checks.applies(firm) and role is not None:
        try:
            rows = (await category_checks.view(session, firm, role=role, symbol=inst.symbol))["schemes"]
            checked = rows[0] if rows else None
        except category_checks.CategoryError:
            checked = None
    debt = None
    if is_scheme and scheme_facts.applies(firm):
        try:
            rows = (await debt_facts.overview(session, firm, inst.symbol))["schemes"]
            debt = rows[0] if rows else None
        except debt_facts.DebtError:
            debt = None

    def fact(key: str, label: str) -> dict:
        f = facts.get(key)
        return _item(key, label, f["value"] if f else None, f["document"] if f else None, f["as_of"] if f else None)

    expense = _item("shelf_expense_ratio", "Expense ratio on the shelf decision", _pct(float(decision.expense_ratio) * 100) if decision and decision.expense_ratio is not None else None,
                    decision.document if decision else None, decision.reviewed_on.isoformat() if decision else None)
    ter = checked["ter"] if checked else None
    cap = checked["cap"] if checked else None
    readings = {
        "economics": [expense,
                      _item("share_class", "Share class and family", " · ".join(x for x in (decision.share_class, decision.family) if x) if decision else None,
                            decision.document if decision else None),
                      _item("ter", "Expense ratio recorded for the scheme", _pct(ter["ter_pct"]) if ter else None, ter["document"] if ter else None, ter["as_of"] if ter else None),
                      _item("cap", "Against the expense cap", (cap["reason"] or cap["state"].replace("_", " ")) if cap else None, "category checks"),
                      fact("aum", "Assets under management")],
        "tax": [_item("tax_class", "How the Act treats a unit", scheme["tax_class_label"] if scheme else None,
                      scheme["tax_class_document"] if scheme else None)],
        "liquidity": [_item("liquidity", "Liquidity in the target market", tm.liquidity if tm else None, tm.document if tm else None, tm.as_of.isoformat() if tm else None),
                      _item("lock_years", "Lock-in, years", tm.lock_years if tm and tm.lock_years else None, tm.document if tm else None),
                      fact("exit_load", "Exit load"),
                      _item("maturity", "Maturity", debt["maturity_on"] if debt else None, (debt["sources"].get("maturity_on") or {}).get("document") if debt else None),
                      _item("minimum_class", "Who may buy it", decision.minimum_class.replace("_", " ") if decision and decision.minimum_class else None,
                            decision.document if decision else None)],
        "operations": [fact("inflow_status", "Inflows"),
                       _item("category", "Ticket-size category", decision.category if decision else None, decision.document if decision else None),
                       _item("next_review", "Shelf review due", decision.next_review_on.isoformat() if decision and decision.next_review_on else None,
                             decision.document if decision else None)],
        "suitability": [_item("objectives", "Objectives it is for", ", ".join(tm.objectives) if tm and tm.objectives else None, tm.document if tm else None),
                        _item("risk_profiles", "Risk profiles it is for", ", ".join(tm.risk_profiles) if tm and tm.risk_profiles else None, tm.document if tm else None),
                        _item("complexity", "Complexity", tm.complexity if tm else None, tm.document if tm else None),
                        _item("conflict", "Conflict", tm.conflict.replace("_", " ") if tm else None, tm.document if tm else None),
                        _item("negative_market", "Not for", ", ".join(str(x) for x in tm.negative_market) if tm and tm.negative_market else None,
                              tm.document if tm else None)],
    }
    lenses = []
    for key in LENSES:
        part = held[f"lens_{key}"]
        lenses.append({"lens": key, "label": LABELS[key], "state": part["state"], "summary": part["summary"], "document": part["document"],
                       "recorded_on": part["recorded_on"], "recorded_by": part["recorded_by"], "versions": part["versions"],
                       "readings": readings[key], "readings_recorded": sum(1 for r in readings[key] if r["state"] == "recorded")})
    rest = [held[k] for k in OTHER_PARTS]
    return {
        "symbol": inst.symbol, "product": inst.name, "asset_class": str(inst.asset_class), "scheme": is_scheme, "as_of": today.isoformat(),
        "lenses": lenses, "other_parts": rest,
        "memo": {"status": memo["status"], "recorded": memo["recorded"], "total": memo["total"], "complete": memo["complete"]},
        "tier": {"tier": tier["tier"], "label": tier["label"], "needs_signoff": tier["needs_signoff"], "signed": tier["signed"],
                 "signed_by": tier["signed_by"], "signed_on": tier["signed_on"], "recorded_by": tier["recorded_by"], "document": tier["document"],
                 "in_force": tier["in_force"]},
        "target_market": pd.tm_view(tm),
        "distribution_signoff": {"by": signed.decided_by, "on": signed.decided_on.isoformat()} if signed else None,
        "offerable": state["offerable"], "why_not": state["why_not"],
        "shelf": {"status": decision.status if decision else "not_reviewed", "reviewed_on": decision.reviewed_on.isoformat() if decision else None,
                  "next_review_on": decision.next_review_on.isoformat() if decision and decision.next_review_on else None,
                  "document": decision.document if decision else None, "decided_by": decision.decided_by if decision else None,
                  "enforced": shelf.enforced(firm), "inflows_suspended": bool(scheme and scheme.get("suspended"))},
        "alternatives": await _alternatives(session, firm, inst, user),
        "blocks_offer": False,
        "note": "Read from the product's own records. Nothing is worked out here, and a lens with nothing recorded reads not assessed.",
    }


__all__ = ["LENSES", "NOT_ASSESSED", "reading"]
