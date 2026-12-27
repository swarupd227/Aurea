"""Who may take which decision on an agent's proposal.

Before this, every route that decides a recommendation used require_roles(*STAFF_ROLES),
which admits every role except a client. That was tolerable while approving a proposal
wrote a ledger entry and nothing else. It stopped being tolerable once approving a
rebalancing proposal started creating orders and settling them onto a client's book: a
research analyst or a branch leader could move client money.

The firm's rule:

  - Proposals that move money on the book are approved (or modified, or revised) only by
    an adviser or the portfolio team.
  - Compliance can veto them — dismiss before execution, or roll back afterwards — but
    cannot approve them. Stopping a trade and authorising one are different powers.
  - Platform administrators hold neither. Configuring the platform is not the same
    authority as instructing a client's portfolio, and require_roles' blanket admin
    override is deliberately not honoured here.
  - Approving a Client Care proposal sends words to a client, so only the people who may write to one approve it:
    the household's recorded adviser or a paraplanner (`aurea_core/client_outreach.py` asks whose client it is).
    Compliance may stop it, not approve it. No other role decides it.
  - Approving a portfolio review publishes a report to a client, so only an adviser approves it, and only the
    household's recorded one (`aurea_core/reports.approver_refusal`, B-499). Compliance may stop it, not approve it.
  - Every other proposal keeps its existing rule: any staff member.

Billing is the second thing that moves a client's money, so it gets the same shape of rule
with different people. Fees are issued and taken from cash only by operations or a branch
leader - not the adviser who earns them and not the portfolio team. Compliance may stop a
run or offset an issued one but not authorise it. Administrators hold neither.

This is the first slice of the per-role tool rights the conversation workspace needs (the
catalogue in docs/02_UX/agentic-ux-philosophy.md). It lives in one place so the gateway,
the routes and the browser can be made to read the same answer rather than each keeping
their own copy.
"""
from __future__ import annotations

from app.models.enums import AgentKey, HumanAction, UserRole

# Agents whose approved proposals create orders and settle them onto the book.
BOOK_MOVING_AGENTS: frozenset[str] = frozenset({AgentKey.DRIFT_REBALANCING.value})

TRADE_APPROVERS: frozenset[UserRole] = frozenset({UserRole.ADVISER, UserRole.PORTFOLIO_TEAM})
TRADE_VETO: frozenset[UserRole] = frozenset({UserRole.COMPLIANCE})

# A product's risk tier (aurea_core/product_tiers.py, B-535) is a label the shelf's own controls read. Research and the
# portfolio team record it; compliance signs off tier 3 and 4, and never the person who recorded the tier.
PRODUCT_TIER_RECORDERS: frozenset[UserRole] = frozenset({UserRole.RESEARCH_CIO, UserRole.PORTFOLIO_TEAM})
PRODUCT_TIER_SIGNERS: frozenset[UserRole] = frozenset({UserRole.COMPLIANCE})
PRODUCT_TIERS_NEEDING_SIGNOFF: tuple[int, ...] = (3, 4)

# Who records a part of a product's approval memo (aurea_core/product_approval.py, B-536): the people who keep the shelf, and
# operations and compliance for the parts that are theirs. A memo part is a recorded fact, not a sign-off.
PRODUCT_APPROVAL_RECORDERS: frozenset[UserRole] = frozenset({UserRole.RESEARCH_CIO, UserRole.PORTFOLIO_TEAM, UserRole.OPERATIONS, UserRole.COMPLIANCE})

# AI governance (B-606 to B-608: aurea_core/ai_register.py, ai_evaluation.py, ai_changes.py). The register is read by
# compliance and the administrator. A use's risk tier decides what a change to it needs, so it is compliance's alone; its
# named owner and its review are compliance's or the administrator's. An evaluation is recorded from its evidence by either,
# and a change that rests on one is made or accepted by somebody else. Which model a task runs on stays the administrator's
# (api/admin.AdminOnly); accepting a change the product detected in instructions, tools or a default model is compliance's.
AI_REGISTER_READERS: frozenset[UserRole] = frozenset({UserRole.COMPLIANCE, UserRole.ADMIN})

# The security and access log (B-604, aurea_core/access_log.py): failed sign-ins, who opened which household, refusals. Read by
# compliance, whose supervision it serves, and the administrator, who keeps the users. No adviser, branch leader or client
# reads who looked at what. The lockout line is a platform setting, so it is the administrator's (rulebook.SETTINGS).
ACCESS_LOG_READERS: frozenset[UserRole] = frozenset({UserRole.COMPLIANCE, UserRole.ADMIN})

# Personal data (B-609, B-610, B-615; aurea_core/data_protection.py, data_requests.py, data_export.py). The firm's privacy
# notice is recorded by compliance, as the persona's basis is. A request a person makes about their own data is recorded by
# whoever looks after clients, and assigned, decided and marked done by compliance: the adviser a grievance may be about does
# not decide it, and no administrator does. An export of the client master, the transactions or the SIP registry is made by
# compliance, who answer an access request, or the administrator, who already holds the firm's import and its client list.
DATA_NOTICE_RECORDERS: frozenset[UserRole] = frozenset({UserRole.COMPLIANCE})
DATA_REQUEST_RECORDERS: frozenset[UserRole] = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.OPERATIONS, UserRole.COMPLIANCE,
                                                         UserRole.BRANCH_LEADER})
DATA_REQUEST_DECIDERS: frozenset[UserRole] = frozenset({UserRole.COMPLIANCE})
DATA_EXPORTERS: frozenset[UserRole] = frozenset({UserRole.COMPLIANCE, UserRole.ADMIN})
AI_USE_TIER_OWNERS: frozenset[UserRole] = frozenset({UserRole.COMPLIANCE})
AI_USE_KEEPERS: frozenset[UserRole] = frozenset({UserRole.COMPLIANCE, UserRole.ADMIN})
AI_EVALUATION_RECORDERS: frozenset[UserRole] = frozenset({UserRole.COMPLIANCE, UserRole.ADMIN})
# Running Astra's own fixed cases against a model (aurea_core/ai_eval_run.py) spends against the firm's cost cap and
# records an evaluation in the starter's name, so it is theirs who may record one. Relying on it still takes someone else.
AI_EVALUATION_RUNNERS: frozenset[UserRole] = AI_EVALUATION_RECORDERS
AI_CHANGE_ACCEPTERS: frozenset[UserRole] = frozenset({UserRole.COMPLIANCE})
# What is good enough for a use (aurea_core/ai_bar.py) is stated by whoever sets its tier: both are a judgement of the use,
# and the administrator who runs the models does not mark their own work.
AI_BAR_OWNERS: frozenset[UserRole] = AI_USE_TIER_OWNERS
# The tiers at which a missing or failed evaluation holds a change (owner decision 7 on L200-8: high-tier uses).
AI_TIERS_HELD: frozenset[str] = frozenset({"high"})

# Who records a new version of the firm's planning assumptions (aurea_core/assumptions.py, B-174): research and the
# portfolio team, as with the house view and the model portfolios. The administrator's capital market table writes a
# version through the same record.
ASSUMPTION_OWNERS: frozenset[UserRole] = frozenset({UserRole.RESEARCH_CIO, UserRole.PORTFOLIO_TEAM})

# Who proposes, approves, reviews and retires a version of a model portfolio (aurea_core/model_governance.py, B-431):
# research and the portfolio team. Whoever proposed a version never approves it, and whoever recorded a retirement plan
# never completes it. An administrator holds none of these.
MODEL_GOVERNORS: frozenset[UserRole] = frozenset({UserRole.PORTFOLIO_TEAM, UserRole.RESEARCH_CIO})

# Who opens a campaign putting an approved version to the mandates that follow it (aurea_core/model_campaign.py, B-437):
# the portfolio team, who govern models and may start the rebalancer. It decides nothing on any proposal it raises.
CAMPAIGN_OPENERS: frozenset[UserRole] = frozenset({UserRole.PORTFOLIO_TEAM})

# Agents whose approved proposals issue fees and take them from client cash.
CASH_MOVING_AGENTS: frozenset[str] = frozenset({AgentKey.BILLING.value})
BILLING_APPROVERS: frozenset[UserRole] = frozenset({UserRole.OPERATIONS, UserRole.BRANCH_LEADER})
BILLING_VETO: frozenset[UserRole] = frozenset({UserRole.COMPLIANCE})

# Agents whose approved proposals record decisions on reconciliation breaks - escalating a
# difference to a custodian. No money moves, but the decision belongs to the people who can take a
# break to the custodian, the same people the reconciliation routes admit.
RECON_AGENTS: frozenset[str] = frozenset({AgentKey.RECONCILIATION.value})
RECON_DECIDERS: frozenset[UserRole] = frozenset({UserRole.OPERATIONS, UserRole.PORTFOLIO_TEAM})

# Agents whose approved proposals commit an acquired book: approving writes the inbound clients, accounts and
# holdings into the client brain as golden records. The book's page and its routes are operations' (B-119), so
# the decision is too - and nobody else's, including the adviser whose clients they may become.
BOOK_INTEGRATION_AGENTS: frozenset[str] = frozenset({AgentKey.BOOK_INTEGRATION.value})
BOOK_INTEGRATION_DECIDERS: frozenset[UserRole] = frozenset({UserRole.OPERATIONS})

# Agents whose approved proposals accept a breach of a client's IPS. No money moves, but it sets aside
# the client's own terms, so it takes the people who may trade on them, and compliance keeps its veto.
IPS_AGENTS: frozenset[str] = frozenset({AgentKey.IPS_MONITORING.value})

# Agents whose proposals are about supervising the other agents and the people using them. Supervision is
# compliance's and the branch leader's (provenance/supervision.py), so an adviser is neither asked nor allowed:
# a flag may be about their own advice.
SUPERVISION_AGENTS: frozenset[str] = frozenset({AgentKey.CONDUCT_SURVEILLANCE.value})
SUPERVISORS: frozenset[UserRole] = frozenset({UserRole.COMPLIANCE, UserRole.BRANCH_LEADER})
# Who sees a supervision proposal in a list at all: the supervisors, and the administrators who keep the platform.
SUPERVISION_READERS: frozenset[UserRole] = SUPERVISORS | {UserRole.ADMIN, UserRole.SUPERADMIN}

# Agents whose proposals choose which clients are offered a product. Choosing is advice: the adviser the list names
# approves it, or a branch leader (`named_decider`); compliance may stop a list or withdraw one, not approve it.
DISTRIBUTION_AGENTS: frozenset[str] = frozenset({AgentKey.PRODUCT_MATCH.value})
DISTRIBUTION_DECIDERS: frozenset[UserRole] = frozenset({UserRole.ADVISER, UserRole.BRANCH_LEADER})

# Agents whose proposals put a client's plan summary in front of them (B-196). The plan is advice the adviser gives, so an
# adviser approves it, and the household's recorded adviser when it has one (`named_decider`); compliance may stop it
# or withdraw it, not approve it.
PLAN_SUMMARY_AGENTS: frozenset[str] = frozenset({AgentKey.PLAN_SUMMARY.value})
PLAN_SUMMARY_DECIDERS: frozenset[UserRole] = frozenset({UserRole.ADVISER})

# Agents whose approved proposals publish a portfolio review to a client (B-499). Publishing is the adviser's, the
# household's recorded one; the people who work on reports, and compliance, may dismiss a draft or withdraw one.
# The quarterly client pack (B-512) is published on the same terms.
PORTFOLIO_REVIEW_AGENTS: frozenset[str] = frozenset({AgentKey.RESEARCH_REPORTING.value, AgentKey.QUARTERLY_PACK.value})
PORTFOLIO_REVIEW_APPROVERS: frozenset[UserRole] = frozenset({UserRole.ADVISER})
PORTFOLIO_REVIEW_STOPPERS: frozenset[UserRole] = frozenset({
    UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.RESEARCH_CIO, UserRole.COMPLIANCE})
# Every agent whose approved proposal puts a report in front of a client.
CLIENT_REPORT_AGENTS: frozenset[str] = PORTFOLIO_REVIEW_AGENTS | PLAN_SUMMARY_AGENTS

# Agents whose approved proposals send words to a client (B-498). The people who write to clients approve them, an
# adviser only for their own households (aurea_core/client_outreach.py); compliance may dismiss or withdraw one.
OUTREACH_AGENTS: frozenset[str] = frozenset({AgentKey.CLIENT_CARE.value})
OUTREACH_DECIDERS: frozenset[UserRole] = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER})

# Agents whose proposals disposition a watch trigger on the research file (B-446): approving can move a product to watch
# on the shelf or record that it is being exited. The shelf is research's and the portfolio team's, so only they decide,
# in every direction. Nothing is traded.
RESEARCH_WATCH_AGENTS: frozenset[str] = frozenset({AgentKey.SCHEME_WATCH.value})
RESEARCH_WATCH_DECIDERS: frozenset[UserRole] = frozenset({UserRole.RESEARCH_CIO, UserRole.PORTFOLIO_TEAM})

# New Zealand (B-729): a DIMS mandate outside its investment authority, and the quarter's limit break report. Approving
# takes the correction or the report on as a task: nothing trades and nothing is filed. Correcting a break is the
# portfolio team's and reporting one to the FMA is compliance's, so those two decide, in every direction. An adviser
# does not: the break may be in a book they asked for.
DIMS_LIMIT_AGENTS: frozenset[str] = frozenset({AgentKey.DIMS_LIMIT_MONITOR.value})
DIMS_LIMIT_DECIDERS: frozenset[UserRole] = frozenset({UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE})


def may_see(role: UserRole | str, agent_key: str | AgentKey) -> bool:
    """Whether a proposal from `agent_key` appears in this role's lists. Every proposal does, except supervision,
    which is about the people using the platform and is compliance's and the branch leader's."""
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) not in SUPERVISION_AGENTS:
        return True
    return UserRole(role) in SUPERVISION_READERS


def unseen_agents(role: UserRole | str) -> list[str]:
    """The agents whose proposals this role's lists leave out, for a query's NOT IN."""
    return [] if UserRole(role) in SUPERVISION_READERS else sorted(SUPERVISION_AGENTS)

STAFF: frozenset[UserRole] = frozenset(r for r in UserRole if r != UserRole.CLIENT)


class DecisionForbidden(Exception):
    """The role may not take this decision. Carries a reason fit to show the user."""


def moves_the_book(agent_key: str | AgentKey) -> bool:
    return str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in BOOK_MOVING_AGENTS


def moves_client_cash(agent_key: str | AgentKey) -> bool:
    return str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in CASH_MOVING_AGENTS


def commits_a_book(agent_key: str | AgentKey) -> bool:
    return str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in BOOK_INTEGRATION_AGENTS


def _sets_aside_an_ips(agent_key: str | AgentKey) -> bool:
    return str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in IPS_AGENTS


def roles_for(agent_key: str | AgentKey, decision: str) -> frozenset[UserRole]:
    """The roles that may take `decision` on a proposal from `agent_key`.

    `decision` is a HumanAction value ("approve", "modify", "dismiss") or one of the
    non-HITL decisions "revise" and "rollback".
    """
    if moves_client_cash(agent_key):
        if decision in (HumanAction.APPROVE.value, HumanAction.MODIFY.value, "revise"):
            return BILLING_APPROVERS
        if decision in (HumanAction.DISMISS.value, "rollback"):
            return BILLING_APPROVERS | BILLING_VETO
        return frozenset()
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in RECON_AGENTS:
        if decision in (HumanAction.APPROVE.value, HumanAction.MODIFY.value, HumanAction.DISMISS.value,
                        "revise", "rollback"):
            return RECON_DECIDERS
        return frozenset()
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in SUPERVISION_AGENTS:
        if decision in (HumanAction.APPROVE.value, HumanAction.MODIFY.value, HumanAction.DISMISS.value,
                        "revise", "rollback"):
            return SUPERVISORS
        return frozenset()
    if commits_a_book(agent_key):
        if decision in (HumanAction.APPROVE.value, HumanAction.MODIFY.value, HumanAction.DISMISS.value,
                        "revise", "rollback"):
            return BOOK_INTEGRATION_DECIDERS
        return frozenset()
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in RESEARCH_WATCH_AGENTS:
        if decision in (HumanAction.APPROVE.value, HumanAction.MODIFY.value, HumanAction.DISMISS.value,
                        "revise", "rollback"):
            return RESEARCH_WATCH_DECIDERS
        return frozenset()
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in DIMS_LIMIT_AGENTS:
        if decision in (HumanAction.APPROVE.value, HumanAction.MODIFY.value, HumanAction.DISMISS.value,
                        "revise", "rollback"):
            return DIMS_LIMIT_DECIDERS
        return frozenset()
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in OUTREACH_AGENTS:
        if decision in (HumanAction.APPROVE.value, HumanAction.MODIFY.value, "revise"):
            return OUTREACH_DECIDERS
        if decision in (HumanAction.DISMISS.value, "rollback"):
            return OUTREACH_DECIDERS | TRADE_VETO
        return frozenset()
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in PORTFOLIO_REVIEW_AGENTS:
        if decision in (HumanAction.APPROVE.value, HumanAction.MODIFY.value, "revise"):
            return PORTFOLIO_REVIEW_APPROVERS
        if decision in (HumanAction.DISMISS.value, "rollback"):
            return PORTFOLIO_REVIEW_STOPPERS
        return frozenset()
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in DISTRIBUTION_AGENTS:
        if decision in (HumanAction.APPROVE.value, HumanAction.MODIFY.value, "revise"):
            return DISTRIBUTION_DECIDERS
        if decision in (HumanAction.DISMISS.value, "rollback"):
            return DISTRIBUTION_DECIDERS | TRADE_VETO
        return frozenset()
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in PLAN_SUMMARY_AGENTS:
        if decision in (HumanAction.APPROVE.value, HumanAction.MODIFY.value, "revise"):
            return PLAN_SUMMARY_DECIDERS
        if decision in (HumanAction.DISMISS.value, "rollback"):
            return PLAN_SUMMARY_DECIDERS | TRADE_VETO
        return frozenset()
    if not moves_the_book(agent_key) and not _sets_aside_an_ips(agent_key):
        return STAFF
    if decision in (HumanAction.APPROVE.value, HumanAction.MODIFY.value, "revise"):
        return TRADE_APPROVERS
    if decision in (HumanAction.DISMISS.value, "rollback"):
        return TRADE_APPROVERS | TRADE_VETO
    # An unrecognised decision on a book-moving proposal is refused, not allowed through.
    return frozenset()


def queue_action(role: UserRole | str, agent_key: str | AgentKey) -> str | None:
    """What, if anything, a proposal from `agent_key` asks of `role` in its Needs-you queue.

    "decide" - the role may approve it. "veto" - the role's standing on it is the veto alone
    (dismiss before execution, roll back after): compliance on a proposal that moves a client's
    book or cash. None - nothing the role should be chased for.

    Compliance is deliberately not asked about proposals that move no money. It *may* decide them
    - roles_for says any staff member can - but being chased for every client-care draft made the
    queue noise; its queue is the proposals where its veto is the control. They remain on the
    Recommendations page and in read_recommendations."""
    role = UserRole(role) if not isinstance(role, UserRole) else role
    approve = role in roles_for(agent_key, "approve")
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in SUPERVISION_AGENTS | DISTRIBUTION_AGENTS | CLIENT_REPORT_AGENTS | OUTREACH_AGENTS | DIMS_LIMIT_AGENTS:
        return "decide" if approve else None
    if role in TRADE_VETO | BILLING_VETO:
        return "veto" if role in roles_for(agent_key, "dismiss") and not approve else None
    return "decide" if approve else None


def check(role: UserRole | str, agent_key: str | AgentKey, decision: str) -> None:
    """Raise DecisionForbidden unless `role` may take `decision` on this agent's proposal."""
    role = UserRole(role) if not isinstance(role, UserRole) else role
    allowed = roles_for(agent_key, decision)
    if role in allowed:
        return
    if moves_client_cash(agent_key):
        who = ("operations, a branch leader or compliance" if decision in ("dismiss", "rollback")
               else "operations or a branch leader")
        raise DecisionForbidden(
            f"This run issues fees and takes them from client cash, so only {who} may {decision} it."
        )
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in RECON_AGENTS:
        raise DecisionForbidden(
            f"This proposal decides reconciliation breaks, so only operations or the portfolio team may {decision} it."
        )
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in SUPERVISION_AGENTS:
        raise DecisionForbidden(f"This proposal is about supervising the agents and their users, so only compliance or a branch leader may {decision} it.")
    if commits_a_book(agent_key):
        raise DecisionForbidden(
            f"This proposal commits an acquired book's clients and holdings, so only operations may {decision} it."
        )
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in RESEARCH_WATCH_AGENTS:
        raise DecisionForbidden(f"This decides a watch trigger on the research file, so only research or the portfolio team may {decision} it.")
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in DIMS_LIMIT_AGENTS:
        raise DecisionForbidden(f"This is a limit break on a discretionary mandate, so only the portfolio team or compliance may {decision} it.")
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in OUTREACH_AGENTS:
        who = ("the household's adviser, a paraplanner or compliance" if decision in ("dismiss", "rollback")
               else "the household's adviser or a paraplanner")
        raise DecisionForbidden(f"This proposal sends a message to a client, so only {who} may {decision} it.")
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in PORTFOLIO_REVIEW_AGENTS:
        who = ("an adviser, a paraplanner, research or compliance" if decision in ("dismiss", "rollback")
               else "the client's adviser")
        raise DecisionForbidden(f"This puts a report in front of a client, so only {who} may {decision} it.")
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in DISTRIBUTION_AGENTS:
        who = ("an adviser, a branch leader or compliance" if decision in ("dismiss", "rollback")
               else "the adviser it names or a branch leader")
        raise DecisionForbidden(f"This list chooses which clients are offered a product, so only {who} may {decision} it.")
    if str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key) in PLAN_SUMMARY_AGENTS:
        who = "an adviser or compliance" if decision in ("dismiss", "rollback") else "the client's adviser"
        raise DecisionForbidden(f"This puts a client's plan summary in front of them, so only {who} may {decision} it.")
    if _sets_aside_an_ips(agent_key):
        who = ("an adviser, the portfolio team or compliance" if decision in ("dismiss", "rollback")
               else "an adviser or the portfolio team")
        raise DecisionForbidden(f"This proposal accepts a breach of a client's IPS, so only {who} may {decision} it.")
    if moves_the_book(agent_key):
        if decision in ("dismiss", "rollback"):
            who = "an adviser, the portfolio team or compliance"
        else:
            who = "an adviser or the portfolio team"
        raise DecisionForbidden(
            f"This proposal moves money on a client's book, so only {who} may {decision} it."
        )
    raise DecisionForbidden(f"Your role may not {decision} this proposal.")


def named_decider(role: UserRole | str, user_id, agent_key: str | AgentKey, payload: dict | None, decision: str) -> None:
    """A product list is one adviser's clients: only that adviser approves or changes it, or a branch leader. The
    role check above cannot see whose list it is, so this is asked beside it wherever a decision is taken. A plan
    summary is one household's: its recorded adviser approves it, and any adviser when it has none on record."""
    key = str(agent_key.value if isinstance(agent_key, AgentKey) else agent_key)
    if key not in DISTRIBUTION_AGENTS | PLAN_SUMMARY_AGENTS:
        return
    if decision not in (HumanAction.APPROVE.value, HumanAction.MODIFY.value, "revise"):
        return
    if key in PLAN_SUMMARY_AGENTS:
        named = (payload or {}).get("adviser_id")
        if named and str(user_id) != str(named):
            raise DecisionForbidden(f"This is {(payload or {}).get('adviser') or 'another adviser'}'s client, so only they may "
                                    f"{decision} the plan summary.")
        return
    if UserRole(role) == UserRole.BRANCH_LEADER:
        return
    named = (payload or {}).get("adviser_id")
    if not named:
        raise DecisionForbidden(f"These clients have no adviser on record, so only a branch leader may {decision} this list.")
    if str(user_id) != str(named):
        raise DecisionForbidden(f"This list is {(payload or {}).get('adviser') or 'another adviser'}'s clients, so only they "
                                f"or a branch leader may {decision} it.")
