"""Domain enumerations shared across the platform.

Kept as str-enums so they serialise cleanly to JSON and store as plain text — values
are deliberately stable strings (changing one is a data migration)."""
from __future__ import annotations

from enum import Enum


class StrEnum(str, Enum):
    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.value


# ── People & roles ────────────────────────────────────────────────────────────
class UserRole(StrEnum):
    """Spec §4 internal personas, mapped to RBAC roles."""

    SUPERADMIN = "superadmin"  # Platform-level: cross-firm firm management
    ADMIN = "admin"
    ADVISER = "adviser"
    PARAPLANNER = "paraplanner"
    PORTFOLIO_TEAM = "portfolio_team"
    RESEARCH_CIO = "research_cio"
    COMPLIANCE = "compliance"
    OPERATIONS = "operations"
    BRANCH_LEADER = "branch_leader"
    CLIENT = "client"  # Canvas


# ── Client graph ──────────────────────────────────────────────────────────────
class EntityType(StrEnum):
    """Legal-entity kinds — for-purpose & family structures are first-class (spec §4)."""

    TRUST = "trust"
    FOUNDATION = "foundation"
    CHARITY = "charity"
    COMPANY = "company"
    PARTNERSHIP = "partnership"
    IWI = "iwi"  # indigenous / iwi organisation
    SMSF = "smsf"  # self-managed / retirement scheme
    ESTATE = "estate"
    HUF = "huf"  # Hindu Undivided Family: its own taxpayer in India


class ClientSegment(StrEnum):
    MASS_AFFLUENT = "mass_affluent"
    PRIVATE_WEALTH = "private_wealth"
    FOR_PURPOSE = "for_purpose"
    INSTITUTIONAL = "institutional"
    NEXT_GEN = "next_gen"


class MandateType(StrEnum):
    DISCRETIONARY = "discretionary"
    ADVISORY = "advisory"
    EXECUTION_ONLY = "execution_only"


class RelationshipKind(StrEnum):
    ADVISER = "adviser"
    SPOUSE = "spouse"
    PARENT = "parent"
    CHILD = "child"
    TRUSTEE = "trustee"
    BENEFICIARY = "beneficiary"
    PROFESSIONAL = "professional"  # accountant, lawyer
    INTERGENERATIONAL = "intergenerational"


# ── Portfolio ─────────────────────────────────────────────────────────────────
class AssetClass(StrEnum):
    EQUITY = "equity"
    FIXED_INCOME = "fixed_income"
    CASH = "cash"
    ALTERNATIVES = "alternatives"  # private markets, hedge, real assets
    PROPERTY = "property"
    COMMODITY = "commodity"
    MULTI_ASSET = "multi_asset"


class MarketType(StrEnum):
    PUBLIC = "public"
    PRIVATE = "private"


# ── Agents & governance ───────────────────────────────────────────────────────
class AutonomyTier(StrEnum):
    """The autonomy ladder (spec §7.1)."""

    TIER_1 = "tier_1"  # assistive — drafts, human authors
    TIER_2 = "tier_2"  # supervised — acts on approval (HITL gate)
    TIER_3 = "tier_3"  # bounded autonomy — pre-approved, low-risk, post-hoc review


class AgentKey(StrEnum):
    ONBOARDING_KYC_AML = "onboarding_kyc_aml"
    BOOK_INTEGRATION = "book_integration"
    MEETING_PREP = "meeting_prep"
    MEETING_COMPANION = "meeting_companion"
    RESEARCH_REPORTING = "research_reporting"
    DRIFT_REBALANCING = "drift_rebalancing"
    NEXT_BEST_ACTION = "next_best_action"
    CLIENT_CARE = "client_care"
    CONDUCT_SURVEILLANCE = "conduct_surveillance"
    ESTATE_SUCCESSION = "estate_succession"
    TAX_INTELLIGENCE = "tax_intelligence"
    BEHAVIOURAL_FINANCE = "behavioural_finance"
    REGULATORY_COUNTDOWN = "regulatory_countdown"
    # L100 additions
    IPS_DRAFTING = "ips_drafting"
    ASSET_LOCATION = "asset_location"
    WALLET_SHARE_SCOUT = "wallet_share_scout"
    GLIDE_PATH = "glide_path"
    REVERSE_CHURNING = "reverse_churning"
    # L200 additions
    ADVERSE_MEDIA_PEP = "adverse_media_pep"
    EDD_SOW_NARRATOR = "edd_sow_narrator"
    ROLLOVER_PTE_DOCUMENTER = "rollover_pte_documenter"
    NIGO_PREVENTION = "nigo_prevention"
    ABANDONMENT_RECOVERY = "abandonment_recovery"
    PIPELINE_FOLLOW_UP = "pipeline_follow_up"
    WARM_INTRODUCTION = "warm_introduction"
    # Phase 3 mock integrations
    CIP_IDENTITY_VERIFIER = "cip_identity_verifier"
    CUSTODIAN_ACCOUNT_OPENER = "custodian_account_opener"
    # Operations
    BILLING = "billing"
    RECONCILIATION = "reconciliation"
    IPS_MONITORING = "ips_monitoring"
    PROTECTION_PLANNING = "protection_planning"
    # Distribution (B-228)
    PRODUCT_MATCH = "product_match"
    # The plan of record's client summary (B-196)
    PLAN_SUMMARY = "plan_summary"
    # The quarterly client pack (B-512, aurea_core/quarterly_pack.py).
    QUARTERLY_PACK = "quarterly_pack"
    # India: watch triggers on the research file (B-446)
    SCHEME_WATCH = "scheme_watch"
    # New Zealand: a DIMS mandate's limit breaks and their two reporting clocks (B-729)
    DIMS_LIMIT_MONITOR = "dims_limit_monitor"


class ActivityKind(StrEnum):
    """Live agent-activity events — the workforce 'pulse' (agentic UX)."""

    WATCHING = "watching"      # on-duty / monitoring heartbeat
    SENSING = "sensing"        # gathering signals from the brain
    THINKING = "thinking"      # reasoning / optimising
    PROPOSED = "proposed"      # surfaced a recommendation for a human
    ACTED = "acted"            # executed (incl. autonomous Tier-3)
    DECIDED = "decided"        # human approved / modified / dismissed
    FLAGGED = "flagged"        # conduct surveillance flag
    ROLLED_BACK = "rolled_back"
    SCANNED = "scanned"        # book-wide scan
    DELEGATED = "delegated"    # human delegated a task in natural language


class AgentRunStatus(StrEnum):
    PENDING = "pending"
    SENSING = "sensing"
    THINKING = "thinking"
    AWAITING_APPROVAL = "awaiting_approval"  # HITL gate
    ACTING = "acting"
    COMPLETED = "completed"
    DISMISSED = "dismissed"
    FAILED = "failed"
    PAUSED = "paused"  # kill-switch / surveillance pause


class RecommendationStatus(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    MODIFIED = "modified"
    DISMISSED = "dismissed"
    EXECUTED = "executed"
    EXPIRED = "expired"
    ROLLED_BACK = "rolled_back"


class HumanAction(StrEnum):
    APPROVE = "approve"
    MODIFY = "modify"
    DISMISS = "dismiss"


class SurveillanceSeverity(StrEnum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


# ── Connectors (Conduit) ──────────────────────────────────────────────────────
class ConnectorDomain(StrEnum):
    CUSTODY = "custody"
    PORTFOLIO_ACCOUNTING = "portfolio_accounting"
    OMS_EXECUTION = "oms_execution"
    MARKET_RESEARCH_DATA = "market_research_data"
    PRIVATE_MARKETS = "private_markets"
    HELD_AWAY = "held_away"
    INVESTMENT_ENGINE = "investment_engine"
    CRM = "crm"
    PRODUCTIVITY_BI = "productivity_bi"
    AML_KYC = "aml_kyc"
    DOCUMENTS_ESIGN = "documents_esign"
    OPEN_API_EVENTS = "open_api_events"


class ConnectorStatus(StrEnum):
    CONFIGURED = "configured"
    CONNECTED = "connected"
    DISABLED = "disabled"
    ERROR = "error"
    MOCK = "mock"  # running on mock data


# ── Acquire & onboard ─────────────────────────────────────────────────────────
class PartyRole(StrEnum):
    """A role a person or entity holds on an account.

    L200 §5: "every role on the account must have a screened identity record" — the
    control for the sanctions-breach failure mode. That check is only possible if every
    role is modelled, not just beneficial owners.
    """
    OWNER = "owner"
    JOINT_OWNER = "joint_owner"
    TRUSTEE = "trustee"
    SETTLOR = "settlor"
    BENEFICIARY = "beneficiary"
    BENEFICIAL_OWNER = "beneficial_owner"   # 25%+ owner under the CDD Rule
    CONTROL_PERSON = "control_person"
    AUTHORISED_SIGNER = "authorised_signer"
    POA_HOLDER = "poa_holder"
    CUSTODIAN = "custodian"                 # UTMA/UGMA adult custodian
    MINOR = "minor"                         # UTMA/UGMA beneficiary minor
    EXECUTOR = "executor"                   # estate / inherited
    KARTA = "karta"                         # India: the HUF's manager, who acts and signs for it
    COPARCENER = "coparcener"               # India: a member with a birthright in the HUF's property
    GUARDIAN = "guardian"                   # India: runs a minor's account; the minor never trades
    PROTECTOR = "protector"                 # India: a trust's protector, always a beneficial owner (B-391)


class PartyScreeningStatus(StrEnum):
    NOT_SCREENED = "not_screened"
    CLEAR = "clear"
    REVIEW = "review"
    BLOCKED = "blocked"


class RegistrationType(StrEnum):
    """Account registration type — drives document matrix and beneficiary/BO requirements."""
    INDIVIDUAL = "individual"
    JOINT_JTWROS = "joint_jtwros"       # Joint Tenants with Right of Survivorship
    JOINT_TIC = "joint_tic"             # Tenants in Common
    JOINT_ALL = "joint_all"             # India: joint holding, every holder signs
    JOINT_ANYONE = "joint_anyone"       # India: joint holding, anyone or survivor
    JOINT_TBE = "joint_tbe"             # Tenancy by the entirety: spouses, in a state that allows it
    COMMUNITY_PROPERTY = "community_property"
    TRADITIONAL_IRA = "traditional_ira"
    ROTH_IRA = "roth_ira"
    SEP_IRA = "sep_ira"
    SIMPLE_IRA = "simple_ira"
    EMPLOYER_ROLLOVER = "employer_rollover"
    TRUST = "trust"
    ENTITY_LLC = "entity_llc"
    ENTITY_CORP = "entity_corp"
    ENTITY_PARTNERSHIP = "entity_partnership"
    ENTITY_LLP = "entity_llp"           # India: a limited liability partnership
    CUSTODIAL_UTMA = "custodial_utma"
    CUSTODIAL_UGMA = "custodial_ugma"
    ESTATE_INHERITED = "estate_inherited"
    INHERITED_IRA = "inherited_ira"      # RMD rules differ from a general estate account — L200-1 §4
    PLAN_529 = "plan_529"
    DAF = "daf"
    HSA = "hsa"
    HUF = "huf"                          # India: a Hindu Undivided Family, a taxpayer of its own, run by its karta
    NRI_NRE = "nri_nre"                  # India: a non-resident Indian's account funded from abroad (NRE), repatriable
    NRI_NRO = "nri_nro"                  # India: a non-resident Indian's account for Indian income (NRO), repatriation limited
    MINOR_GUARDIAN = "minor_guardian"    # India: a minor's account, run by a guardian; the minor never trades


class NIGORootCause(StrEnum):
    """Structured root-cause taxonomy for NIGO (Not In Good Order) rejections."""
    MISSING_SIGNATURE = "missing_signature"
    TITLE_MISMATCH = "title_mismatch"
    STALE_FORM = "stale_form"
    WRONG_TENANCY = "wrong_tenancy"
    MISSING_BENEFICIARY = "missing_beneficiary"
    MISSING_ID = "missing_id"
    BENEFICIAL_OWNER_INCOMPLETE = "beneficial_owner_incomplete"


class AMLRiskTier(StrEnum):
    """Customer AML risk rating — drives CDD/EDD depth and review cadence."""
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class EDDStatus(StrEnum):
    """CDD vs EDD depth indicator on an onboarding case."""
    NONE = "none"
    CDD = "cdd"
    EDD_PENDING = "edd_pending"
    EDD_COMPLETE = "edd_complete"


class OnboardingStatus(StrEnum):
    INTAKE = "intake"  # prospect captured, documents pending
    SCREENING = "screening"  # docs extracted, AML run
    REVIEW = "review"  # agent proposal awaiting compliance
    APPROVED = "approved"  # materialised into the client brain
    REJECTED = "rejected"


class BookBatchStatus(StrEnum):
    RECEIVED = "received"  # inbound feed loaded
    RECONCILED = "reconciled"  # mappings proposed, awaiting operations
    COMMITTED = "committed"  # mappings written as golden records
    REJECTED = "rejected"


# ── Advise & engage ───────────────────────────────────────────────────────────
class MeetingStatus(StrEnum):
    SCHEDULED = "scheduled"
    PREPPED = "prepped"  # a brief has been assembled
    COMPLETED = "completed"  # notes captured & actions decided


class TaskStatus(StrEnum):
    OPEN = "open"
    DONE = "done"
    DISMISSED = "dismissed"


class ReportStatus(StrEnum):
    DRAFT = "draft"
    CLIENT_READY = "client_ready"  # reviewed & approved for the client


class MessageAuthor(StrEnum):
    CLIENT = "client"
    ADVISER = "adviser"
    AGENT = "agent"  # agent-drafted, adviser-approved outreach


class HeirJourneyStatus(StrEnum):
    INVITED = "invited"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"


# ── Order & trade lifecycle ───────────────────────────────────────────────────
class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"


class TimeInForce(StrEnum):
    DAY = "day"
    GTC = "gtc"  # good till cancelled


class OrderStatus(StrEnum):
    """The states an order moves through. Transitions are enforced in aurea_core.orders —
    an order never changes state by direct assignment.

    DRAFT is the proposal an agent produced; nothing is committed to a venue until an
    adviser approves and it is PLACED. FILLED/CANCELLED/REJECTED/EXPIRED are terminal:
    a filled order cannot be undone, only offset by a further order."""

    DRAFT = "draft"
    STAGED = "staged"  # approved and queued, not yet at the venue
    PLACED = "placed"  # accepted by the venue, working
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"


class SettlementStatus(StrEnum):
    """Whether a fill has been applied to the book (holding, tax lots, transaction)."""

    UNSETTLED = "unsettled"
    SETTLED = "settled"
    FAILED = "failed"


class LotRelief(StrEnum):
    """Which tax lots a sale consumes. Chosen per firm; drives realised gain."""

    FIFO = "fifo"
    HIFO = "hifo"  # highest cost first — minimises realised gain
    LIFO = "lifo"
