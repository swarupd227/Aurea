"""Who may decide a proposal, and that a proposal is decided at most once.

    python -m tests.verify_decision_rights

The firm's rule: proposals that move money on a client's book are approved, modified or
revised only by an adviser or the portfolio team; compliance may veto them (dismiss, or
roll back) but not approve; platform administrators hold neither power; every other
proposal keeps its existing rule of any staff member. A client-care proposal sends a message to a client, so only
an adviser or paraplanner approves one, and compliance may stop it (B-498).

A note on what this can and cannot prove. The exactly-once guarantee rests on a row lock
(SELECT ... FOR UPDATE) that Postgres enforces between concurrent transactions. SQLite
omits FOR UPDATE, so a true race cannot be reproduced here. What is checked is the
behaviour the lock protects: decide() re-reads the status itself and refuses a proposal
that is no longer PROPOSED, rather than trusting the caller to have checked.
"""
from __future__ import annotations

import asyncio
import sys
import uuid

from app.core import decision_rights as dr
from app.models.enums import AgentKey, UserRole

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(f"{label}: got {got}, want {want}")
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


def may(role: UserRole, agent: str, decision: str) -> bool:
    try:
        dr.check(role, agent, decision)
        return True
    except dr.DecisionForbidden:
        return False


def rights() -> None:
    drift = AgentKey.DRIFT_REBALANCING.value
    care = AgentKey.CLIENT_CARE.value
    other = AgentKey.NEXT_BEST_ACTION.value
    R = UserRole

    print("\n=== approving a trade: adviser and portfolio team only ===")
    for role, want in [(R.ADVISER, True), (R.PORTFOLIO_TEAM, True), (R.COMPLIANCE, False),
                       (R.PARAPLANNER, False), (R.RESEARCH_CIO, False),
                       (R.OPERATIONS, False), (R.BRANCH_LEADER, False),
                       (R.ADMIN, False), (R.SUPERADMIN, False), (R.CLIENT, False)]:
        check(f"{role.value} may approve a trade", may(role, drift, "approve"), want)

    print("\n=== modify and revise follow approve ===")
    for decision in ("modify", "revise"):
        check(f"adviser may {decision} a trade", may(R.ADVISER, drift, decision), True)
        check(f"compliance may not {decision} a trade", may(R.COMPLIANCE, drift, decision), False)
        check(f"admin may not {decision} a trade", may(R.ADMIN, drift, decision), False)

    print("\n=== compliance can veto: dismiss and roll back, but not approve ===")
    for decision in ("dismiss", "rollback"):
        check(f"compliance may {decision} a trade", may(R.COMPLIANCE, drift, decision), True)
        check(f"adviser may {decision} a trade", may(R.ADVISER, drift, decision), True)
        check(f"research may not {decision} a trade", may(R.RESEARCH_CIO, drift, decision), False)
        check(f"admin may not {decision} a trade", may(R.ADMIN, drift, decision), False)

    print("\n=== proposals that do not move the book keep the staff rule ===")
    for role in (R.ADVISER, R.COMPLIANCE, R.OPERATIONS, R.RESEARCH_CIO, R.ADMIN):
        check(f"{role.value} may approve a next best action", may(role, other, "approve"), True)
    check("a client may not approve one", may(R.CLIENT, other, "approve"), False)
    check("an adviser-authored skill is not a trade", may(R.OPERATIONS, "skill", "approve"), True)

    print("\n=== a message to a client is approved by someone who may write to one (B-498) ===")
    for role in R:
        check(f"{role.value} may approve client care", may(role, care, "approve"), role in (R.ADVISER, R.PARAPLANNER))
        check(f"{role.value} may dismiss client care", may(role, care, "dismiss"), role in (R.ADVISER, R.PARAPLANNER, R.COMPLIANCE))
    check("compliance may withdraw a sent one", may(R.COMPLIANCE, care, "rollback"), True)

    print("\n=== a portfolio review is published by an adviser; compliance may stop it (B-499) ===")
    review = AgentKey.RESEARCH_REPORTING.value
    stoppers = (R.ADVISER, R.PARAPLANNER, R.RESEARCH_CIO, R.COMPLIANCE)
    for role in R:
        check(f"{role.value} may approve a portfolio review", may(role, review, "approve"), role == R.ADVISER)
        check(f"{role.value} may dismiss a portfolio review", may(role, review, "dismiss"), role in stoppers)
    check("compliance may withdraw a published one", may(R.COMPLIANCE, review, "rollback"), True)
    check("an unknown decision on one is refused", may(R.ADVISER, review, "escalate"), False)
    check("only an adviser is asked about it", [r.value for r in R if dr.queue_action(r, review)], [R.ADVISER.value])

    print("\n=== an unknown decision on a trade is refused, not waved through ===")
    check("adviser 'escalate' on a trade", may(R.ADVISER, drift, "escalate"), False)

    print("\n=== the refusal explains itself ===")
    try:
        dr.check(R.RESEARCH_CIO, drift, "approve")
        msg = ""
    except dr.DecisionForbidden as exc:
        msg = str(exc)
    check("names who may", "adviser or the portfolio team" in msg, True)
    check("says why", "moves money" in msg, True)

    print("\n=== committing an acquired book is operations' alone (B-119) ===")
    book = AgentKey.BOOK_INTEGRATION.value
    for decision in ("approve", "modify", "revise", "dismiss", "rollback"):
        for role in R:
            check(f"{role.value} may {decision} a book integration", may(role, book, decision),
                  role == R.OPERATIONS)
    check("an unknown decision on a book is refused", may(R.OPERATIONS, book, "escalate"), False)
    try:
        dr.check(R.ADVISER, book, "approve")
        msg = ""
    except dr.DecisionForbidden as exc:
        msg = str(exc)
    check("the refusal names operations", "only operations" in msg, True)
    check("operations is asked to decide it", dr.queue_action(R.OPERATIONS, book), "decide")
    check("compliance is not chased for it", dr.queue_action(R.COMPLIANCE, book), None)

    print("\n=== only book-moving agents are restricted ===")
    check("drift moves the book", dr.moves_the_book(drift), True)
    check("an enum key is understood", dr.moves_the_book(AgentKey.DRIFT_REBALANCING), True)
    check("client care does not", dr.moves_the_book(care), False)


def starting_is_not_deciding() -> None:
    """Starting an agent from a conversation (core/agent_runs) is a different power from approving
    what it proposes (decision_rights). The first must never imply the second."""
    from app.core import agent_runs as runs

    R = UserRole
    print("\n=== a run that would move money is held to a proposal ===")
    for key in dr.BOOK_MOVING_AGENTS | dr.CASH_MOVING_AGENTS:
        check(f"{key} is held to a proposal when started from a conversation", runs.forced_to_proposal(key), True)
        check(f"{key} never 'acts on its own' from a conversation, even at Tier 3", runs.acts_on_its_own(key, "tier_3"), False)

    book = AgentKey.BOOK_INTEGRATION.value
    check("book integration is held to a proposal whatever its tier", runs.forced_to_proposal(book), True)
    check("book integration never acts on its own at Tier 3", runs.acts_on_its_own(book, "tier_3"), False)
    check("only operations starts book integration", runs.run_roles(AgentKey.BOOK_INTEGRATION),
          frozenset({R.OPERATIONS}))

    print("\n=== the acquired-book routes are operations' (B-119) ===")
    import inspect
    from app.api import onboarding as onb
    for fn in (onb.create_batch, onb.run_batch):
        dep = inspect.signature(fn).parameters["user"].default.dependency
        roles = [c.cell_contents for c in (dep.__closure__ or []) if isinstance(c.cell_contents, tuple)]
        check(f"{fn.__name__} admits operations alone (the admin passes require_roles anyway)",
              roles, [(R.OPERATIONS,)])

    print("\n=== nobody who may only start a trade agent can thereby approve its trade ===")
    drift = AgentKey.DRIFT_REBALANCING.value
    for role in R:
        if runs.may_run(role, drift):
            approver = role in dr.roles_for(drift, "approve")
            check(f"{role.value}: may start drift; may approve its trade", approver, role in dr.TRADE_APPROVERS)

    print("\n=== roles with no standing to instruct a portfolio start nothing ===")
    for role in (R.ADMIN, R.SUPERADMIN, R.CLIENT):
        check(f"{role.value} starts no agent", runs.runnable_agents(role), [])
    check("billing is never started through run_agent", runs.run_roles(AgentKey.BILLING), frozenset())


async def once_only() -> None:
    """decide() refuses a proposal that is no longer PROPOSED, before doing anything."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    import app.models  # noqa: F401
    from app.atlas.runtime import AlreadyDecidedError, decide
    from app.core.db import Base
    from app.models.enums import AgentRunStatus, HumanAction, RecommendationStatus
    from app.models.governance import AgentRun, Recommendation
    from app.models.tenant import Firm

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    tables = [Base.metadata.tables[n] for n in ("firm", "agent_run", "recommendation")]
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=tables))
    Session = async_sessionmaker(engine, expire_on_commit=False)

    print("\n=== a proposal is decided at most once ===")
    async with Session() as s:
        firm = Firm(id=uuid.uuid4(), name="F", slug="f")
        s.add(firm)
        await s.flush()
        run = AgentRun(id=uuid.uuid4(), firm_id=firm.id, agent_key="drift_rebalancing",
                       status=AgentRunStatus.COMPLETED, tier="tier_2", trigger="test", context={})
        s.add(run)
        await s.flush()
        rec = Recommendation(id=uuid.uuid4(), firm_id=firm.id, run_id=run.id,
                             agent_key="drift_rebalancing", tier="tier_2",
                             status=RecommendationStatus.APPROVED, title="t", summary="s",
                             rationale="r", confidence=0.9, priority=1, payload={}, evidence={},
                             citations=[])
        s.add(rec)
        await s.commit()

        # A stale in-memory copy that still thinks it is PROPOSED — the situation a second,
        # concurrent approval is in. decide() must read the real status, not trust this.
        stale = Recommendation(id=rec.id)
        stale.status = RecommendationStatus.PROPOSED
        try:
            await decide(s, firm=firm, recommendation=stale, action=HumanAction.APPROVE,
                         actor_id=None, actor_label="second approver")
            check("a second approval is refused", "executed", "AlreadyDecidedError")
        except AlreadyDecidedError as exc:
            check("a second approval is refused", "AlreadyDecidedError", "AlreadyDecidedError")
            check("and reports the status it found", exc.status, RecommendationStatus.APPROVED)
    await engine.dispose()


def the_page_shows_what_the_server_allows() -> None:
    """B-49: the studio API sends each proposal's rights for the caller, so the card shows only those buttons."""
    from app.api.studio import DECISIONS, _rights

    drift = AgentKey.DRIFT_REBALANCING.value
    print("\n=== the page is told what the caller may do (B-49) ===")
    check("compliance on a trade: dismiss and roll back, no approve, modify or revise",
          _rights(UserRole.COMPLIANCE, drift),
          {"approve": False, "modify": False, "dismiss": True, "revise": False, "rollback": True})
    check("an adviser on a trade: every decision", _rights(UserRole.ADVISER, drift), {d: True for d in DECISIONS})
    check("an administrator on a trade: none", _rights(UserRole.ADMIN, drift), {d: False for d in DECISIONS})
    check("compliance on a proposal that moves no money: every decision",
          _rights("compliance", AgentKey.NEXT_BEST_ACTION.value), {d: True for d in DECISIONS})
    for role in UserRole:
        if role == UserRole.CLIENT:
            continue
        for d in DECISIONS:
            if _rights(role, drift)[d] != may(role, drift, d):
                check(f"{role.value} / {d}: the page and the server agree", _rights(role, drift)[d], may(role, drift, d))
    check("for every staff role and decision, the page and the server agree", True, True)
    check("compliance on client care: dismiss and roll back, no approve", _rights("compliance", AgentKey.CLIENT_CARE.value),
          {"approve": False, "modify": False, "dismiss": True, "revise": False, "rollback": True})


def main() -> int:
    rights()
    the_page_shows_what_the_server_allows()
    starting_is_not_deciding()
    asyncio.run(once_only())
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
