from __future__ import annotations

import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel

from backend.config import Settings, get_settings


class ActorContext(BaseModel):
    actor_id: str
    roles: list[str]
    auth_mode: str


def create_access_token(
    *,
    actor_id: str,
    roles: list[str],
    settings: Settings,
) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": actor_id,
        "roles": roles,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.jwt_ttl_minutes)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def generate_csrf_token() -> str:
    return secrets.token_urlsafe(24)


def _decode_token(token: str, settings: Settings) -> ActorContext:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
        actor_id = str(payload.get("sub", "")).strip()
        if not actor_id or actor_id.lower() == "anonymous":
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid actor subject.")
        roles = [str(r) for r in (payload.get("roles") or [])]
        return ActorContext(actor_id=actor_id, roles=roles, auth_mode="jwt")
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session token expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid authentication token.") from exc


async def get_current_actor(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_csrf_token: Optional[str] = Header(default=None),
    x_actor_id: Optional[str] = Header(default=None),
    sql_agent_session: Optional[str] = Cookie(default=None),
    sql_agent_csrf: Optional[str] = Cookie(default=None),
    settings: Settings = Depends(get_settings),
) -> ActorContext:
    """
    Resolve authenticated operator identity from Bearer JWT or HTTP-only session cookie.
    Enforces CSRF double-submit header on state-changing requests when cookie auth is used.
    In explicit AUTH_MODE=demo, permits local operator header fallback when no JWT is present.
    """
    token: Optional[str] = None
    used_cookie = False

    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    elif sql_agent_session:
        token = sql_agent_session
        used_cookie = True

    if token:
        if used_cookie and request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if not sql_agent_csrf or not x_csrf_token or not secrets.compare_digest(sql_agent_csrf, x_csrf_token):
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF token validation failed.")
        return _decode_token(token, settings)

    if settings.auth_mode == "demo":
        actor = (x_actor_id or os.getenv("DEMO_ACTOR_ID", "studio-operator")).strip()
        if not actor or actor.lower() == "anonymous":
            actor = "studio-operator"
        return ActorContext(
            actor_id=actor,
            roles=["db_reader", "db_writer", "db_approver", "db_admin"],
            auth_mode="demo_unauthenticated",
        )

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required.",
    )


def require_roles(*required_roles: str):
    async def _checker(actor: ActorContext = Depends(get_current_actor)) -> ActorContext:
        if not required_roles:
            return actor
        if set(actor.roles) & set(required_roles):
            return actor
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Missing required role. Needs one of: {list(required_roles)}",
        )

    return _checker
