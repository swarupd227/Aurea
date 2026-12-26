"""Aurea API entrypoint."""
from __future__ import annotations

import time
from collections import deque
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.router import api_router
from app.core.access_note import note_access
from app.core.config import settings
from app.core.db import engine
from app.core.logging import configure_logging, get_logger

configure_logging()
log = get_logger("aurea.api")


async def _ai_change_control() -> None:
    """Read every firm's AI uses against the code that has just started (B-627, aurea_core/ai_changes.at_startup), so a
    prompt or tool catalogue a deployment changed is on the change log, and put to compliance as a task, before anyone
    calls it. It never stops the product starting: a failure is logged and the next model call still detects the change."""
    try:
        from app.aurea_core import ai_changes
        from app.core.db import SessionLocal

        async with SessionLocal() as session:
            done = await ai_changes.at_startup(session)
            await session.commit()
        log.info("ai_change_control_checked", **done)
    except Exception as exc:  # noqa: BLE001 - start-up goes on
        log.warning("ai_change_control_check_failed", error=str(exc))


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("api_startup", env=settings.app_env, llm_enabled=settings.llm_enabled)
    if settings.simulations:   # stand-ins for systems we do not have yet; AUREA_SIMULATIONS=off removes them
        from app.simulations import install_all
        log.info("simulations_installed", simulations=install_all())
    await _ai_change_control()
    yield
    await engine.dispose()


app = FastAPI(
    title="Astra for Wealth — Wealth Intelligence Platform",
    description="Governed, agentic wealth management. Astra Core · Agents · Atlas · Studio · "
                "Canvas · Provenance · Conduit.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,  # JWT bearer tokens don't need CORS credentials
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Lightweight per-IP rate limiting (in-memory sliding window) ───────────────
_RATE_WINDOW = 60.0
_RATE_LIMIT = 600  # requests / window / IP
_hits: dict[str, deque] = {}


@app.middleware("http")
async def rate_limit_and_headers(request: Request, call_next):
    path = request.url.path
    if path != "/health" and request.method != "OPTIONS":
        ip = request.client.host if request.client else "unknown"
        now = time.monotonic()
        dq = _hits.setdefault(ip, deque())
        while dq and now - dq[0] > _RATE_WINDOW:
            dq.popleft()
        if len(dq) >= _RATE_LIMIT:
            return JSONResponse(status_code=429, content={"detail": "Rate limit exceeded. Slow down."})
        dq.append(now)

    response = await call_next(request)
    # Security headers.
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["X-XSS-Protection"] = "0"
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(self), camera=()"
    return response


# Who opened which household, and each refusal (B-604): app/core/access_note.py. It never fails the request it records.
app.include_router(api_router, dependencies=[Depends(note_access)])


@app.get("/health", tags=["meta"])
async def health():
    db_ok = True
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        db_ok = False
    return {
        "status": "ok" if db_ok else "degraded",
        "service": "aurea-api",
        "version": "1.0.0",
        "database": db_ok,
        "llm_enabled": settings.llm_enabled,
    }


@app.get("/", tags=["meta"])
async def root():
    return {
        "platform": "Astra for Wealth — The Wealth Intelligence Platform",
        "components": ["Astra Core", "Astra Agents", "Atlas", "Studio",
                       "Canvas", "Provenance", "Conduit"],
        "docs": "/docs",
    }
