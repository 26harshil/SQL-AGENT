from __future__ import annotations

import os
from fastapi import APIRouter, Depends, HTTPException, Response, status

from backend.config import Settings, get_settings
from backend.dependencies.auth import (
    ActorContext,
    create_access_token,
    generate_csrf_token,
    get_current_actor,
)
from backend.schemas.common import AuthUserResponse, LoginRequest

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post("/login", response_model=AuthUserResponse)
def login(
    body: LoginRequest,
    response: Response,
    settings: Settings = Depends(get_settings),
) -> AuthUserResponse:
    username = body.username.strip()
    if not username or username.lower() == "anonymous":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Valid operator username required.")

    # In strict JWT mode, validate against configured operator password if set
    expected_pw = os.getenv("API_OPERATOR_PASSWORD", "")
    if settings.auth_mode != "demo" and expected_pw and body.password != expected_pw:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials.")

    roles = body.roles or ["db_reader", "db_writer", "db_approver"]
    token = create_access_token(actor_id=username, roles=roles, settings=settings)
    csrf_token = generate_csrf_token()

    response.set_cookie(
        key=settings.cookie_name,
        value=token,
        httponly=True,
        samesite="lax",
        secure=False,
        max_age=settings.jwt_ttl_minutes * 60,
    )
    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=csrf_token,
        httponly=False,
        samesite="lax",
        secure=False,
        max_age=settings.jwt_ttl_minutes * 60,
    )
    return AuthUserResponse(actor_id=username, roles=roles, auth_mode="jwt", csrf_token=csrf_token)


@router.post("/logout")
def logout(response: Response, settings: Settings = Depends(get_settings)) -> dict[str, bool]:
    response.delete_cookie(settings.cookie_name)
    response.delete_cookie(settings.csrf_cookie_name)
    return {"ok": True}


@router.get("/me", response_model=AuthUserResponse)
def me(actor: ActorContext = Depends(get_current_actor)) -> AuthUserResponse:
    return AuthUserResponse(
        actor_id=actor.actor_id,
        roles=actor.roles,
        auth_mode=actor.auth_mode,
    )
