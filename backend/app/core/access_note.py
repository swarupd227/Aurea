"""Every API route notes who opened which household, and each refusal (B-604, aurea_core/access_log.py).

One dependency on the whole router. After a route answers, a member of staff's request that named a household (the path's
`household_id`, or `household_id` / `household` in the query) is one row. A request that named a record instead (an account,
mandate, onboarding case, meeting, order, proposal, task or report, in the path or the query) is resolved to the record's one
household after the route answered, and is a row for that household (B-635); a record with no household records none. A
list across households that `access_log.LIST_READS` names is one list read for the person and the route, with no household.
A route that answers 403 is an entitlement event, and so is a 403 or 404 on a household that belongs to another firm. Who is
asking is read from the signed token alone, so this asks the database nothing before the route runs, and a failure to write
is swallowed: the log never fails the request it records. Any other route is not recorded, and neither is anything outside
`/api`.
"""
from __future__ import annotations

import jwt
from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_db
from app.core.security import oauth2_scheme

HOUSEHOLD_PARAMS = ("household_id", "household")


def _claims(token: str | None) -> dict | None:
    """Who the token says is asking: user, firm and role. None for no token, a bad one, or one still waiting on MFA."""
    if not token:
        return None
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except jwt.PyJWTError:
        return None
    if payload.get("pre_auth") or not payload.get("sub") or not payload.get("firm") or not payload.get("role"):
        return None
    return {"user_id": payload["sub"], "firm_id": payload["firm"], "role": payload["role"]}


def _household(request: Request) -> str | None:
    found = request.path_params.get("household_id")
    for name in HOUSEHOLD_PARAMS:
        found = found or request.query_params.get(name)
    return str(found) if found else None


def _pattern(request: Request) -> str:
    """The route as the code names it, never the address asked for: "GET /api/studio/households/{household_id}"."""
    route = request.scope.get("route")
    return f"{request.method} {getattr(route, 'path', None) or 'unmatched'}"


async def note_access(request: Request, token: str | None = Depends(oauth2_scheme), db: AsyncSession = Depends(get_db)):
    try:
        yield
    except HTTPException as exc:
        if exc.status_code in (403, 404):
            try:
                await _refused(request, token, db, exc.status_code)
            except Exception:
                pass
        raise
    else:
        try:
            who, household_id = _claims(token), _household(request)
            if who:
                from app.aurea_core import access_log

                what = _pattern(request)
                if household_id:
                    await access_log.note_read(db, firm_id=who["firm_id"], user_id=who["user_id"], role=who["role"],
                                               household_id=household_id, surface="route", what=what)
                elif what in access_log.LIST_READS["route"]:
                    await access_log.note_list(db, firm_id=who["firm_id"], user_id=who["user_id"], role=who["role"],
                                               surface="route", what=what)
                else:
                    records = access_log.records_named(request.path_params) + access_log.records_named(request.query_params)
                    if records:
                        await access_log.note_record_read(db, firm_id=who["firm_id"], user_id=who["user_id"], role=who["role"],
                                                          records=records, surface="route", what=what)
        except Exception:
            pass


async def _refused(request: Request, token: str | None, db: AsyncSession, status: int) -> None:
    from app.aurea_core import access_log

    who = _claims(token)
    if who is None:
        return
    household_id = _household(request)
    kind = None
    if household_id:
        await db.rollback()         # the refused request is rolled back anyway; start clean before asking
        if await access_log.outside_firm(db, who["firm_id"], household_id):
            kind = access_log.FIRM_SCOPE
    if kind is None and status == 403:
        kind = access_log.ROUTE_FORBIDDEN
    if kind:
        await access_log.note_refusal(db, firm_id=who["firm_id"], user_id=who["user_id"], role=who["role"], kind=kind,
                                      subject=_pattern(request), own_commit=True)
