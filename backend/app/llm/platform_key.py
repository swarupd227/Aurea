"""The platform's default model key (B-641): what a firm with no key of its own runs on.

A firm's own key (Admin, Models; `firm.llm_config`) comes first. Without one a call uses the platform owner's default,
saved on `/superadmin` and kept in `platform_setting`; without that, the deployment's `ANTHROPIC_API_KEY`. The key is
typed on the page and never through the conversation or a tool, is never returned whole (only its last four characters),
and never reaches the audit log. The backend and the worker are separate processes, so each reads the row again when
its copy is a minute old (`fresh`), which every model call passes through (`usage.gateway_params`).
"""
from __future__ import annotations

import re
import time

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings

SETTING = "anthropic_default_key"
MAX_AGE_SECONDS = 60
_SHAPE = re.compile(r"sk-ant-[A-Za-z0-9_\-]{16,200}")

_cached: dict = {"key": None, "set_by": None, "updated_at": None, "loaded": 0.0}


class KeyError_(ValueError):
    pass


def current() -> str | None:
    """The key a firm with none of its own uses: the platform's saved default, else the deployment's."""
    return _cached["key"] or settings.anthropic_api_key or None


def source() -> str | None:
    """Where `current()` comes from: "platform" (saved here), "environment" (the deployment's secret) or None."""
    if _cached["key"]:
        return "platform"
    return "environment" if settings.anthropic_api_key else None


def ending(key: str | None) -> str | None:
    return key[-4:] if key else None


async def load(session: AsyncSession) -> None:
    from app.models.tenant import PlatformSetting

    row = (await session.execute(select(PlatformSetting).where(PlatformSetting.key == SETTING))).scalar_one_or_none()
    value = (row.value or {}) if row else {}
    _cached.update(key=value.get("key") or None, set_by=row.set_by if row else None,
                   updated_at=row.updated_at.isoformat() if row and row.updated_at else None, loaded=time.monotonic())


async def fresh(session: AsyncSession) -> None:
    """Read the row again if this process's copy is a minute old, so a save on one container reaches the other."""
    if time.monotonic() - _cached["loaded"] > MAX_AGE_SECONDS or not _cached["loaded"]:
        await load(session)


def status() -> dict:
    """What the page shows: where the key comes from, its last four, and who saved it. Never the key."""
    key = current()
    return {"source": source(), "ending": ending(key), "set_by": _cached["set_by"] if _cached["key"] else None,
            "updated_at": _cached["updated_at"] if _cached["key"] else None,
            "environment_ending": ending(settings.anthropic_api_key or None)}


async def save(session: AsyncSession, actor, *, key: str | None, reason: str | None) -> dict:
    """Save the default (or clear it with an empty key, which goes back to the deployment's). A reason is required, the
    key must look like an Anthropic key, and the audit entry names its last four and never the key."""
    from app.models.identity import AuditEvent
    from app.models.tenant import PlatformSetting

    reason = (reason or "").strip()
    if not reason:
        raise KeyError_("Give the reason for the change; it goes on the audit log.")
    key = (key or "").strip()
    if key and not _SHAPE.fullmatch(key):
        raise KeyError_("That is not an Anthropic API key: it starts with sk-ant- and has no spaces.")
    await load(session)
    before = _cached["key"]
    if key == (before or ""):
        raise KeyError_("That is already the platform's default key." if key else "No platform default key is saved.")
    row = (await session.execute(select(PlatformSetting).where(PlatformSetting.key == SETTING))).scalar_one_or_none()
    if row is None:
        row = PlatformSetting(key=SETTING)
        session.add(row)
    row.value = {"key": key} if key else None
    row.set_by, row.reason = actor.email, reason
    session.add(AuditEvent(firm_id=actor.firm_id, actor_id=actor.id, actor_email=actor.email,
                           event_type="platform.model_key_set" if key else "platform.model_key_cleared",
                           subject="Platform default model key",
                           detail={"before_ending": ending(before), "after_ending": ending(key) if key else None,
                                   "reason": reason}))
    await session.flush()
    await load(session)
    return status()


async def test() -> dict:
    """Ask Anthropic whether the key a firm with none of its own would use is accepted. A model list is free."""
    key = current()
    if not key:
        return {"ok": False, "message": "No default key: neither saved here nor set on the deployment."}
    try:
        from anthropic import AsyncAnthropic

        await AsyncAnthropic(api_key=key).models.list(limit=1)
        return {"ok": True, "message": "Accepted by Anthropic."}
    except Exception as exc:  # pragma: no cover - network dependent
        name = type(exc).__name__
        return {"ok": False, "message": "Refused by Anthropic: the key is not valid." if "Authentication" in name
                else f"Anthropic could not be reached ({name})."}
