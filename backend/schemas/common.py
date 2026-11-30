from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class APIErrorDetail(BaseModel):
    code: str
    message: str
    details: Optional[dict[str, Any]] = None


class HealthComponentStatus(BaseModel):
    name: str
    status: Literal["healthy", "degraded", "unavailable"]
    detail: str = ""


class HealthResponse(BaseModel):
    status: Literal["healthy", "degraded"]
    version: str
    auth_mode: str
    enforce_four_eyes: bool
    components: list[HealthComponentStatus] = Field(default_factory=list)
    checked_at: datetime


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(default="", max_length=128)
    roles: list[str] = Field(default_factory=list)


class AuthUserResponse(BaseModel):
    actor_id: str
    roles: list[str]
    auth_mode: str
    csrf_token: str = ""
