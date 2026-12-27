"""Static catalogue metadata for the agent roster (spec §7.2, App. B) — used by the UI."""
from __future__ import annotations

from app.models.enums import AgentKey, AutonomyTier

CATALOGUE: dict[str, dict] = {
    AgentKey.ONBOARDING_KYC_AML: {
        "name": "Onboarding · KYC · AML", "stage": "Acquire & onboard",
        "default_tier": AutonomyTier.TIER_2, "subject": "onboarding_case",
        "senses": "New prospect or referral; intake form; document upload.",
        "acts": "Enriches the prospect, verifies documents, runs AML/CFT screening, drafts "
                "suitability & mandate set-up, surfaces exceptions.",
        "checkpoint": "Compliance signs off; escalates ambiguity rather than deciding it.",
    },
    AgentKey.BOOK_INTEGRATION: {
        "name": "Book Integration", "stage": "Acquire & onboard",
        "default_tier": AutonomyTier.TIER_2, "subject": "book_batch",
        "senses": "Acquisition of an advisory book; new data feed.",
        "acts": "Reconciles and maps client, account and holding data into the client brain; flags conflicts.",
        "checkpoint": "Operations validates mappings before they become golden records.",
    },
    AgentKey.NIGO_PREVENTION: {
        "name": "NIGO Prevention", "stage": "Acquire & onboard",
        "default_tier": AutonomyTier.TIER_2, "subject": "onboarding_case",
        "senses": "The case's registration type, its required-document matrix, extracted field "
                  "confidence, beneficial owners, and intake completeness.",
        "acts": "Runs the pre-submission check before a package is sent to the custodian: scores "
                "readiness 0–100, and itemises every issue against the NIGO root-cause taxonomy "
                "(missing ID, missing beneficiary, incomplete beneficial ownership, stale form).",
        "checkpoint": "Adviser or operations clears each issue before submission; the agent "
                      "prevents rejects rather than recording them after the fact.",
    },
    AgentKey.ADVERSE_MEDIA_PEP: {
        "name": "Adverse Media & PEP Screener", "stage": "Acquire & onboard",
        "default_tier": AutonomyTier.TIER_2, "subject": "onboarding_case",
        "senses": "Every party on the case — applicant, associated parties, trustees and "
                  "beneficial owners — screened against sanctions, PEP and adverse-media lists.",
        "acts": "Writes a per-party disposition log with match scores and rationale, and raises "
                "EDD where a PEP or adverse-media hit is found. Designed to re-run as lists "
                "update rather than screening once at intake.",
        "checkpoint": "Compliance dispositions each true/false match with documented rationale.",
    },
    AgentKey.EDD_SOW_NARRATOR: {
        "name": "EDD Source-of-Wealth Narrator", "stage": "Acquire & onboard",
        "default_tier": AutonomyTier.TIER_2, "subject": "onboarding_case",
        "senses": "Intake source-of-wealth and source-of-funds statements, supporting documents, "
                  "and the case's AML risk tier.",
        "acts": "Drafts the structured source-of-wealth memorandum required for enhanced due "
                "diligence on medium and high-risk customers, and lists the corroboration gaps "
                "that still need documentary support.",
        "checkpoint": "Compliance reviews and signs off the narrative; the agent never closes EDD itself.",
    },
    AgentKey.ROLLOVER_PTE_DOCUMENTER: {
        "name": "Rollover PTE 2020-02 Documenter", "stage": "Acquire & onboard",
        "default_tier": AutonomyTier.TIER_2, "subject": "onboarding_case",
        "senses": "Rollover-type registrations, the leaving plan's fee and investment features, "
                  "and the proposed IRA advisory fee.",
        "acts": "Generates the DOL PTE 2020-02 best-interest rationale memo documenting why the "
                "rollover benefits the client, with the plan-versus-IRA fee comparison in basis "
                "points. Missing rollover rationale is a standing DOL and SEC exam focus.",
        "checkpoint": "Adviser reviews and adopts the rationale; it is a fiduciary representation.",
    },
    AgentKey.ABANDONMENT_RECOVERY: {
        "name": "Abandonment Recovery", "stage": "Acquire & onboard",
        "default_tier": AutonomyTier.TIER_1, "subject": "firm",
        "senses": "Onboarding accounts that have stayed in their state past that state's SLA, from the "
                  "onboarding board: the state, its owner, the SLA and how far over.",
        "acts": "Raises each late account with the step that moves it on and whose move it is; "
                "approving adds a task for that owner, due today.",
        "checkpoint": "A person decides whether the owner should be chased; nothing on the account changes.",
    },
    AgentKey.PIPELINE_FOLLOW_UP: {
        "name": "Pipeline Follow-up", "stage": "Acquire & onboard",
        "default_tier": AutonomyTier.TIER_1, "subject": "firm",
        "senses": "Open pipeline deals and the last call, email, meeting or note logged against each deal or its "
                  "contact, read against the stage's target: 21 days a lead, 14 qualified, 10 a proposal.",
        "acts": "Raises each deal gone quiet with its stage, how long and the next step; approving adds a task "
                "for the contact's owner, due today.",
        "checkpoint": "A person decides whether to chase; no stage moves and nothing is sent to the prospect.",
    },
    AgentKey.WARM_INTRODUCTION: {
        "name": "Warm Introduction", "stage": "Acquire & onboard",
        "default_tier": AutonomyTier.TIER_1, "subject": "firm",
        "senses": "Prospects at lead or qualified not yet met, and the links people recorded between clients, contacts "
                  "and staff, with the family, households, advisers and CRM touches the platform already holds.",
        "acts": "Raises the best way in to each prospect: the chain, the introducer's standing and who should ask; "
                "approving adds a task for that person, due in a week.",
        "checkpoint": "A person decides whether and how to ask; nobody is contacted and nothing is logged on the prospect.",
    },
    AgentKey.PRODUCT_MATCH: {
        "name": "Product Match", "stage": "Manage & optimise",
        "default_tier": AutonomyTier.TIER_1, "subject": "firm",
        "senses": "Each product approved on the shelf with a target market in force (and compliance's sign-off where "
                  "it needs one), read against every client from what is on file: the shelf, the licence, the IPS, "
                  "exclusions, the capacity ceiling, departures and the target market itself.",
        "acts": "Raises one list per adviser per product: the clients it fits, ordered by signals on file, and those who "
                "need a fact first. Approving gives the adviser a task per client who still fits and records the pitch.",
        "checkpoint": "The adviser the list names, or a branch leader, decides; nothing is sent to a client or bought.",
    },
    AgentKey.CIP_IDENTITY_VERIFIER: {
        "name": "CIP Identity Verifier", "stage": "Acquire & onboard",
        "default_tier": AutonomyTier.TIER_2, "subject": "onboarding_case",
        "senses": "Name, date of birth, address and identity-document number for each natural "
                  "person on the case.",
        "acts": "Runs the customer identification check (CIP in the US; the identity check for KYC in India) "
                "through the configured identity "
                "provider, returning a verification decision, a confidence score, and any "
                "mismatch flags against the provider's audit reference.",
        "checkpoint": "Operations reviews review/failed outcomes; a passing CIP is a precondition "
                      "for opening the custodian account.",
    },
    AgentKey.CUSTODIAN_ACCOUNT_OPENER: {
        "name": "Custodian Account Opener", "stage": "Acquire & onboard",
        "default_tier": AutonomyTier.TIER_2, "subject": "onboarding_case",
        "senses": "The approved case's registration type, party data, and verified identity record.",
        "acts": "Single-keys the captured data to the custodian's account-opening API and records "
                "the returned account number — so the same details are never re-entered by hand, "
                "which is the root cause of most NIGO and cycle-time pain.",
        "checkpoint": "Operations approves before an external account is created at the custodian.",
    },
    AgentKey.MEETING_PREP: {
        "name": "Meeting Preparation", "stage": "Advise & engage",
        "default_tier": AutonomyTier.TIER_1, "subject": "household",
        "senses": "Upcoming meeting in calendar/CRM.",
        "acts": "Assembles a prepared brief: portfolio, performance, plan changes, life events, house views, topics.",
        "checkpoint": "Adviser owns the conversation; brief is a starting point.",
    },
    AgentKey.MEETING_COMPANION: {
        "name": "Meeting Companion & Note", "stage": "Advise & engage",
        "default_tier": AutonomyTier.TIER_1, "subject": "household",
        "senses": "Live or recorded client meeting.",
        "acts": "Captures notes, drafts follow-ups, updates CRM, proposes tasks.",
        "checkpoint": "Adviser approves notes and any actions before they take effect.",
    },
    AgentKey.RESEARCH_REPORTING: {
        "name": "Research & Reporting", "stage": "Advise & engage",
        "default_tier": AutonomyTier.TIER_1, "subject": "household",
        "senses": "Reporting cycle; ad-hoc request; market event.",
        "acts": "Drafts client-ready performance summaries and commentary grounded in firm research.",
        "checkpoint": "The household's recorded adviser approves it before the client reads it; compliance may stop it.",
    },
    AgentKey.DIMS_LIMIT_MONITOR: {
        "name": "DIMS Limit Monitor", "stage": "Manage & optimise",
        "default_tier": AutonomyTier.TIER_2, "subject": "firm",
        "senses": "New Zealand: every discretionary mandate against the limits in its investment authority, the day each "
                  "break was first seen, and whether the quarter's report is on record.",
        "acts": "Puts each mandate outside its limits to a person with the date its working days run to, one proposal per "
                "mandate, and the quarter's report while it is due. Working days are weekdays; holidays are not modelled.",
        "checkpoint": "The portfolio team or compliance approves, which adds a task. Nothing trades, the authority does not "
                      "change, and nothing is filed with the FMA from here.",
    },
    AgentKey.SCHEME_WATCH: {
        "name": "Scheme Watch", "stage": "Manage & optimise",
        "default_tier": AutonomyTier.TIER_2, "subject": "firm",
        "senses": "Each research thesis's triggers (manager change, style drift, asset surge, performance against the "
                  "named reference) read against recorded scheme facts, disclosures and real price history.",
        "acts": "Raises each trigger that fires with the day it is to be decided by, one proposal per scheme; approving "
                "moves it to watch, or records an exit where the shelf already closes it. Trades nothing.",
        "checkpoint": "Research or the portfolio team decides, with a reason; dismissing leaves the trigger open.",
    },
    AgentKey.PLAN_SUMMARY: {
        "name": "Plan Summary", "stage": "Advise & engage",
        "default_tier": AutonomyTier.TIER_1, "subject": "household",
        "senses": "The household's plan of record: a baseline that passed its review, or needs none under the firm's "
                  "line, with the figures frozen on it.",
        "acts": "Sets out the client's plan summary from those frozen figures alone, as a draft report; nothing is "
                "worked out again and no model writes it.",
        "checkpoint": "The household's adviser approves before the client can read it; approving checks the plan is "
                      "still the current one, and records no delivery.",
    },
    AgentKey.QUARTERLY_PACK: {
        "name": "Quarterly Client Pack", "stage": "Advise & engage",
        "default_tier": AutonomyTier.TIER_1, "subject": "household",
        "senses": "The last finished quarter: returns, goals, allocation against policy, fees and realised gains on file.",
        "acts": "Freezes those figures into a draft pack, each with its source and day; no model writes it.",
        "checkpoint": "The household's recorded adviser approves it before the client reads it; compliance may stop it.",
    },
    AgentKey.DRIFT_REBALANCING: {
        "name": "Drift & Tax-Managed Rebalancing", "stage": "Manage & optimise",
        "default_tier": AutonomyTier.TIER_2, "subject": "mandate", "lighthouse": True,
        "senses": "Continuous monitoring of public and private holdings vs target.",
        "acts": "Runs whole-portfolio, tax-aware optimisation (lot selection, CGT budgets, loss "
                "harvesting); drafts plain-language rationale and a multi-custodian order set.",
        "checkpoint": "Adviser approves / modifies / dismisses before anything reaches the OMS.",
    },
    AgentKey.NEXT_BEST_ACTION: {
        "name": "Next-Best-Action & Growth", "stage": "Manage & optimise",
        "default_tier": AutonomyTier.TIER_1, "subject": "household",
        "senses": "Life-stage, tax, market, anomaly and relationship signals.",
        "acts": "Pushes prioritised, explainable opportunities, risks and anomalies to the adviser.",
        "checkpoint": "Adviser chooses whether and how to act.",
    },
    AgentKey.CLIENT_CARE: {
        "name": "Client Care & Retention", "stage": "Manage & optimise",
        "default_tier": AutonomyTier.TIER_1, "subject": "household",
        "senses": "Volatility; milestones; heir engagement gaps; at-risk signals.",
        "acts": "Proposes proactive, personalised outreach — stress-grounded during market stress.",
        "checkpoint": "The household's adviser or a paraplanner approves the exact words; at no tier does anything go unread.",
    },
    AgentKey.CONDUCT_SURVEILLANCE: {
        "name": "Conduct Surveillance", "stage": "Protect & govern",
        "default_tier": AutonomyTier.TIER_2, "subject": "firm",
        "senses": "Every recommendation and client communication generated on the platform.",
        "acts": "Monitors for suitability, conduct and fair-treatment risk; supervises other agents; "
                "writes to the decision ledger.",
        "checkpoint": "Flags route to compliance; can pause an agent's autonomy automatically.",
    },
    AgentKey.ESTATE_SUCCESSION: {
        "name": "Estate & Succession Planning", "stage": "Manage & optimise",
        "default_tier": AutonomyTier.TIER_1, "subject": "household",
        "senses": "Full family wealth picture: trust structures, heir readiness, private-asset concentration, "
                  "legacy goals, and the governance obligations of the client's jurisdiction.",
        "acts": "Identifies succession gaps, scores trust governance completeness, flags heir mandate gaps, "
                "and produces an estate health memo for the next adviser–client conversation.",
        "checkpoint": "Adviser reviews gaps and memo before raising in client meeting; no external effect.",
    },
    AgentKey.BEHAVIOURAL_FINANCE: {
        "name": "Behavioural Finance", "stage": "Advise & engage",
        "default_tier": AutonomyTier.TIER_1, "subject": "household",
        "senses": "Recommendation decision history (approve / modify / dismiss patterns), meeting transcripts, "
                  "and client messages for recency bias, anchoring, loss-aversion, and status quo signals. "
                  "Also monitors portfolio drawdown against the stress-playbook threshold.",
        "acts": "Builds a cognitive bias profile per client, detects behavioural signals in text, "
                "drafts a personalised stress-playbook message when drawdown exceeds threshold, "
                "and surfaces adviser coaching framing tailored to the dominant bias.",
        "checkpoint": "Adviser reviews behavioural memo and coaching advice before raising in client meeting; "
                      "stress message requires adviser approval before sending.",
    },
    AgentKey.TAX_INTELLIGENCE: {
        "name": "Tax Intelligence", "stage": "Manage & optimise",
        "default_tier": AutonomyTier.TIER_1, "subject": "household",
        "senses": "All mandates, tax lots, current prices and client tax profiles across the full book, "
                  "read on the tax rules of each client's jurisdiction.",
        "acts": "Scans for loss-harvesting and allowance opportunities, tax wrapper and contribution gaps, "
                "holding-period thresholds, and suboptimal withdrawal sequencing. "
                "Produces a per-household tax intelligence memo ranked by saving potential.",
        "checkpoint": "Adviser reviews memo before any restructure or client conversation; no external effect.",
    },
    AgentKey.REGULATORY_COUNTDOWN: {
        "name": "Regulatory Countdown", "stage": "Protect & govern",
        "default_tier": AutonomyTier.TIER_1, "subject": "household",
        "senses": "Household jurisdiction, estate values, retirement account balances, pension pot values, "
                  "and proximity to critical regulatory deadlines. Only the US (estate tax sunset Jan 2026) and "
                  "the UK (IHT pension inclusion April 2027) are proposed on. India's dates (advance tax, the return, the periodic "
                  "KYC review, the firm's filings, policy reviews and rule changes) are read in the countdown view with their "
                  "sources and never proposed on; any other country is not assessed here.",
        "acts": "Surfaces time-critical adviser alerts ranked by urgency and financial impact. "
                "Proposes specific planning actions (SLATs, GRATs, pension drawdown, whole-of-life in trust) "
                "before regulatory deadlines make planning impossible or more costly.",
        "checkpoint": "Adviser reviews alerts and initiates client conversation; no external effect.",
    },
    AgentKey.IPS_DRAFTING: {
        "name": "IPS Drafter", "stage": "Advise & engage",
        "default_tier": AutonomyTier.TIER_2, "subject": "household",
        "senses": "Full client brain — goals, mandate constraints, suitability questionnaire, "
                  "risk profile, tax situation, legal entities, and unique preferences.",
        "acts": "Generates a formal Investment Policy Statement (IPS) using the RRTTLLU framework: "
                "Return objective, Risk tolerance & capacity, Time horizon, Tax situation, "
                "Liquidity needs, Legal constraints, Unique preferences. "
                "Includes target allocation, benchmark, and rebalancing policy.",
        "checkpoint": "Adviser reviews and edits the draft IPS before delivery to the client. "
                      "The IPS is an advisory-relationship document — human authorship is required. "
                      "Nothing is monitored against a draft: its terms apply once a person records them.",
    },
    AgentKey.ASSET_LOCATION: {
        "name": "Asset Location Optimizer", "stage": "Manage & optimise",
        "default_tier": AutonomyTier.TIER_2, "subject": "household",
        "senses": "All holdings across all accounts (taxable, tax-advantaged, trust) "
                  "with asset class, account type, and tax lot information.",
        "acts": "Identifies tax-inefficient asset placement — e.g. income-heavy bonds in taxable accounts, "
                "growth equities in tax-deferred accounts. Produces a repositioning proposal that minimises "
                "tax drag without generating unnecessary capital-gains events.",
        "checkpoint": "Adviser approves before any repositioning is communicated to the portfolio team or OMS.",
    },
    AgentKey.WALLET_SHARE_SCOUT: {
        "name": "Wallet Share Scout", "stage": "Manage & optimise",
        "default_tier": AutonomyTier.TIER_1, "subject": "household",
        "senses": "Held-away asset data per person, managed AUM, household life stage, "
                  "goals, and estate situation.",
        "acts": "Surfaces consolidation opportunities from what is recorded or declared as held away, largest first. "
                "Generates personalised talking-point memos calibrated to each household's "
                "life stage, goals, and estate situation — not generic boilerplate.",
        "checkpoint": "Adviser uses talking points at the next review meeting; no external action.",
    },
    AgentKey.GLIDE_PATH: {
        "name": "Glide Path Advisor", "stage": "Manage & optimise",
        "default_tier": AutonomyTier.TIER_2, "subject": "household",
        "senses": "Household retirement goals (target date, target amount, current probability), "
                  "current equity allocation, and behavioural risk profile.",
        "acts": "For households within 7 years of a major goal, models the recommended "
                "equity step-down schedule per year. Flags households that are over-risked for "
                "their timeline and generates a de-risking rebalancing proposal. Money a dated goal "
                "spends within three years is held to no equity; retirement and legacy keep the step-down.",
        "checkpoint": "Adviser reviews and approves the proposed allocation shift before acting.",
    },
    AgentKey.REVERSE_CHURNING: {
        "name": "Reverse Churning Detector", "stage": "Protect & govern",
        "default_tier": AutonomyTier.TIER_2, "subject": "firm",
        "senses": "All households on AUM-based fee mandates and their advisory activity history "
                  "(meeting dates, recommendation dates, task dates).",
        "acts": "Flags clients on ongoing advisory fees with no documented advisory activity "
                "in 12+ months. Generates a surveillance flag (conduct risk) and drafts a "
                "suggested check-in agenda for each flagged household.",
        "checkpoint": "Compliance reviews flags; adviser initiates re-engagement.",
    },
    AgentKey.BILLING: {
        "name": "Billing", "stage": "Manage & optimise",
        "default_tier": AutonomyTier.TIER_2, "subject": "firm",
        "senses": "Each mandate's confirmed fee arrangement (schedule, method, frequency, "
                  "householding), the cash and holdings it is billed on, and the age and "
                  "source of the prices used.",
        "acts": "Works out what is due for the period - prorated, with household accounts billed "
                "on their combined balance - checks each bill for stale or synthetic prices, "
                "currency mismatches and missing agreements, and proposes the run. On approval "
                "it issues the bills and takes each fee from the mandate's own cash.",
        "checkpoint": "Operations or a branch leader approves the run; compliance may stop it or "
                      "offset it. A bill with no cash behind it stays issued and unpaid - assets "
                      "are never sold to pay a fee.",
    },
    AgentKey.RECONCILIATION: {
        "name": "Reconciliation", "stage": "Manage & optimise",
        "default_tier": AutonomyTier.TIER_2, "subject": "firm",
        "senses": "Every account's current custodian statement against the book as it stood on the "
                  "statement's date, and the open breaks with their likely causes.",
        "acts": "Re-checks each statement so a late posting can clear a break, leaves settlement-timing "
                "differences to clear on the next statement, and proposes what to do with the rest: "
                "escalate to the custodian what nothing explains or what did not clear, accept as "
                "explained what has a known cause to fix here.",
        "checkpoint": "Operations or the portfolio team approves. Nothing in the book changes, and the "
                      "agent never escalates on its own.",
    },
    AgentKey.IPS_MONITORING: {
        "name": "IPS Monitor", "stage": "Manage & optimise",
        "default_tier": AutonomyTier.TIER_2, "subject": "firm",
        "senses": "Every mandate with an IPS on file: its allocation, largest holdings, cash and restricted "
                  "holdings against the accepted terms, and whether the risk profile has changed since.",
        "acts": "Puts each mandate in breach to a person, one proposal per mandate, kept up to date while the "
                "breach stands and closed when it clears. Drift past a band is left out while a rebalance is "
                "open for that mandate.",
        "checkpoint": "An adviser or the portfolio team approves, which accepts the breaches for a limited "
                      "time under their name. Compliance may dismiss or roll back. Nothing trades and the "
                      "IPS does not change.",
    },
    AgentKey.PROTECTION_PLANNING: {
        "name": "Protection Planner", "stage": "Manage & optimise",
        "default_tier": AutonomyTier.TIER_1, "subject": "firm",
        "senses": "Every household's protection result: what each person would need if they died, could not "
                  "work or needed care, against the cover and assets on file.",
        "acts": "Puts each household with a measured gap to a person, one proposal per household, kept up to "
                "date while the gap stands and closed when it clears. Once decided, a gap comes back when it "
                "has grown or after six months. A household it cannot assess raises nothing.",
        "checkpoint": "A person approves, which adds a task to review the cover with the client. Nothing is "
                      "bought and no product is recommended, whatever the agent's tier.",
    },
}
