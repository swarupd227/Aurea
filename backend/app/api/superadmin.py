"""Superadmin API — platform-level multi-tenant firm management.

Only users with role=SUPERADMIN can access these endpoints. The superadmin is a
platform operator who can create and manage tenant firms. Each new firm is auto-provisioned
with default segments, mandate types, notification configs, connectors, and agent configs."""
from __future__ import annotations

import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_db, utcnow
from app.core.security import get_current_user, hash_password
from app.models.connectors import Connector
from app.models.enums import AgentKey, AutonomyTier, ConnectorStatus, UserRole
from app.models.identity import AuditEvent, User, UserInviteToken
from app.models.tenant import AgentConfig, Firm, FirmSegment, MandateTypeConfig, NotificationConfig

router = APIRouter(prefix="/api/superadmin", tags=["superadmin"])

# Default provisioning data (mirrors db_bootstrap.py)
_DEFAULT_SEGMENTS = [
    ("private_wealth", "Private Wealth", 75, 500_000, "High-net-worth individuals and families"),
    ("mass_affluent", "Mass Affluent", 100, 100_000, "Emerging affluent clients"),
    ("for_purpose", "For Purpose", 50, None, "Charities, foundations and community organisations"),
    ("institutional", "Institutional", 25, 5_000_000, "Institutional investors and family offices"),
    ("next_gen", "Next Gen", 100, None, "Next-generation heirs and young investors"),
]
_DEFAULT_MANDATE_TYPES = [
    ("discretionary", "Discretionary", AutonomyTier.TIER_2, "Full discretion within mandate guardrails"),
    ("advisory", "Advisory", AutonomyTier.TIER_1, "Recommendations require client or adviser approval"),
    ("execution_only", "Execution Only", AutonomyTier.TIER_1, "Client-directed, no advice provided"),
]
_DEFAULT_NOTIF_CONFIGS = [
    ("high_severity_flag", "email", True, ["admin"], {"throttle_minutes": 30}),
    ("high_severity_flag", "in_app", True, [], {}),
    ("agent_paused", "email", True, ["admin"], {}),
    ("agent_paused", "in_app", True, [], {}),
    ("recommendation_pending", "in_app", True, [], {}),
    ("daily_digest", "email", False, ["admin"], {"digest_time": "08:00"}),
    ("daily_digest", "in_app", False, [], {}),
]


async def _superadmin_only(user: User = Depends(get_current_user)) -> User:
    if user.role != UserRole.SUPERADMIN:
        raise HTTPException(status_code=403, detail="Superadmin access required.")
    return user


@router.get("/firms")
async def list_firms(
    actor: User = Depends(_superadmin_only),
    db: AsyncSession = Depends(get_db),
):
    firms = (await db.execute(select(Firm).order_by(Firm.name))).scalars().all()
    result = []
    for f in firms:
        user_count = len((await db.execute(select(User).where(User.firm_id == f.id))).scalars().all())
        result.append({
            "id": str(f.id), "slug": f.slug, "name": f.name,
            "legal_name": f.legal_name, "jurisdiction": f.jurisdiction,
            "base_currency": f.base_currency, "is_active": f.is_active,
            "user_count": user_count,
            "created_at": f.created_at.isoformat() if f.created_at else None,
            # B-641: whether the firm holds its own model key, or runs on the platform's default.
            "own_model_key": bool((f.llm_config or {}).get("anthropic_api_key")),
        })
    return result


# ── The platform's default model key (B-641) ─────────────────────────────────
# What a firm with no key of its own runs on. Typed on this page only, never through the conversation; never returned
# whole; each change with a reason on the audit log, without the key (app/llm/platform_key.py).
class ModelKeyIn(BaseModel):
    key: str | None = None        # empty clears the saved default, back to the deployment's
    reason: str | None = None


async def _model_key_status(db: AsyncSession) -> dict:
    from app.llm import platform_key

    await platform_key.load(db)
    firms = (await db.execute(select(Firm).order_by(Firm.name))).scalars().all()
    on_default = [f.name for f in firms if not (f.llm_config or {}).get("anthropic_api_key")]
    return {**platform_key.status(), "firms_on_default": on_default, "firm_count": len(firms)}


@router.get("/model-key")
async def get_model_key(actor: User = Depends(_superadmin_only), db: AsyncSession = Depends(get_db)):
    return await _model_key_status(db)


@router.put("/model-key")
async def set_model_key(body: ModelKeyIn, actor: User = Depends(_superadmin_only), db: AsyncSession = Depends(get_db)):
    from app.llm import platform_key

    try:
        await platform_key.save(db, actor, key=body.key, reason=body.reason)
    except platform_key.KeyError_ as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return await _model_key_status(db)


@router.post("/model-key/test")
async def test_model_key(actor: User = Depends(_superadmin_only), db: AsyncSession = Depends(get_db)):
    from app.llm import platform_key

    await platform_key.load(db)
    return await platform_key.test()


class FirmCreate(BaseModel):
    name: str
    slug: str | None = None
    legal_name: str | None = None
    jurisdiction: str = "IN"
    regulator: str | None = None           # none sent: the firm's own market's (markets.MARKETS), never SEBI by default (B-461)
    base_currency: str = "INR"
    licences: list[str] | None = None      # SEBI licence keys (aurea_core/licences.LICENCES); none held when not given
    admin_email: str
    admin_name: str


@router.post("/firms", status_code=201)
async def create_firm(
    body: FirmCreate,
    actor: User = Depends(_superadmin_only),
    db: AsyncSession = Depends(get_db),
):
    """Create a new tenant firm with full auto-provisioning of defaults."""
    slug = (body.slug or body.name.lower().replace(" ", "_").replace("-", "_"))[:64]
    slug = "".join(c if c.isalnum() or c == "_" else "_" for c in slug)

    if (await db.execute(select(Firm).where(Firm.slug == slug))).scalar_one_or_none():
        raise HTTPException(400, f"A firm with slug '{slug}' already exists.")

    admin_email = body.admin_email.lower().strip()
    if (await db.execute(select(User).where(User.email == admin_email))).scalar_one_or_none():
        raise HTTPException(400, f"A user with email '{admin_email}' already exists.")

    from app.aurea_core import licences as _licences, markets as _markets
    held = [k for k in (body.licences or []) if k]
    if bad := [k for k in held if k not in _licences.LICENCES]:
        raise HTTPException(400, f"Not a licence this platform knows: {', '.join(bad)}.")
    home = _markets.code(body.jurisdiction)
    if any(_licences.LICENCES[k].market == "IN" for k in held) and home != "IN":
        raise HTTPException(400, "A SEBI licence belongs to a firm in India.")
    if any(_licences.LICENCES[k].market == "NZ" for k in held) and home != "NZ":
        raise HTTPException(400, "A New Zealand licence belongs to a firm in New Zealand.")

    # 1. Create firm
    firm = Firm(
        slug=slug, name=body.name, legal_name=body.legal_name,
        jurisdiction=body.jurisdiction,
        regulator=(body.regulator or "").strip() or getattr(_markets.get(body.jurisdiction), "regulator", None),
        base_currency=body.base_currency,
        branding={}, settings=({"licences": held} if held else {}), model_config_json={}, llm_config={},
        is_active=True,
    )
    db.add(firm)
    await db.flush()

    # 2. Default client segments
    for seg_slug, label, fee_bps, min_aum, desc in _DEFAULT_SEGMENTS:
        db.add(FirmSegment(
            firm_id=firm.id, slug=seg_slug, label=label,
            # The default minimums are US dollar figures: another currency's firm starts with none, to be stated in its own money (B-255).
            fee_tier_bps=fee_bps, min_aum_usd=min_aum if (body.base_currency or "USD") == "USD" else None,
            currency="USD" if (body.base_currency or "USD") == "USD" and min_aum is not None else None,
            description=desc, is_active=True,
        ))

    # 3. Default mandate types
    for mt_slug, label, tier, desc in _DEFAULT_MANDATE_TYPES:
        db.add(MandateTypeConfig(
            firm_id=firm.id, slug=mt_slug, label=label,
            default_autonomy_tier=tier, description=desc,
        ))

    # 4. Default notification configs
    for ev, ch, en, recip, cfg in _DEFAULT_NOTIF_CONFIGS:
        db.add(NotificationConfig(
            firm_id=firm.id, event_type=ev, channel=ch,
            enabled=en, recipients=recip, config=cfg,
        ))

    # 5. Default connectors (market data + one per domain)
    from app.conduit.registry import default_connectors
    for pdef in default_connectors():
        db.add(Connector(
            firm_id=firm.id, domain=pdef.domain, provider_key=pdef.key,
            display_name=pdef.display_name, status=ConnectorStatus.MOCK,
            use_mock=True, sync_cron=pdef.default_cron, config={},
        ))

    # 6. Default agent configs (all enabled at Tier 1)
    for key in AgentKey:
        db.add(AgentConfig(
            firm_id=firm.id, agent_key=key,
            enabled=True, default_tier=AutonomyTier.TIER_1, config={},
        ))

    # 7. Admin user + invite token
    admin_user = User(
        firm_id=firm.id, email=admin_email, full_name=body.admin_name,
        hashed_password=hash_password(secrets.token_urlsafe(32)),
        role=UserRole.ADMIN, is_active=False,
    )
    db.add(admin_user)
    await db.flush()

    tok = UserInviteToken(
        firm_id=firm.id, user_id=admin_user.id,
        token=secrets.token_urlsafe(48), token_type="invite",
        expires_at=utcnow() + timedelta(days=7),
    )
    db.add(tok)

    invite_url = f"{settings.frontend_url}/accept-invite?token={tok.token}"

    db.add(AuditEvent(
        firm_id=firm.id, actor_id=actor.id, actor_email=actor.email,
        event_type="superadmin.firm_created", subject=slug,
        detail={"admin_email": admin_email, "name": body.name},
    ))

    import structlog
    # The invite link is a credential: it is in this reply to the platform owner, not in the log (B-154).
    structlog.get_logger().info("firm_provisioned", slug=slug, admin=admin_email)

    return {
        "id": str(firm.id), "slug": slug, "name": body.name,
        "admin_email": admin_email,
        "invite_url": invite_url,
        "invite_token": tok.token,
    }


@router.patch("/firms/{firm_id}/status")
async def toggle_firm_status(
    firm_id: str,
    body: dict | None = None,
    actor: User = Depends(_superadmin_only),
    db: AsyncSession = Depends(get_db),
):
    """Switch a tenant firm on or off: `{"is_active": false}` signs its people out (core/security.get_current_user)
    and stops them signing in. Said, not toggled, so a repeated request does not undo itself."""
    from uuid import UUID
    try:
        firm = await db.get(Firm, UUID(firm_id))
    except ValueError:
        firm = None
    if not firm:
        raise HTTPException(404, "Firm not found.")
    wanted = (body or {}).get("is_active")
    firm.is_active = (not firm.is_active) if wanted is None else bool(wanted)
    db.add(AuditEvent(
        firm_id=firm.id, actor_id=actor.id, actor_email=actor.email,
        event_type="superadmin.firm_status_changed", subject=firm.slug,
        detail={"is_active": firm.is_active},
    ))
    return {"id": str(firm.id), "slug": firm.slug, "is_active": firm.is_active}
