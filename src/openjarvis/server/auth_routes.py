"""Owner login, logout, and session inspection."""

from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from openjarvis.server.auth_middleware import _api_keys_match
from openjarvis.server.auth_session import (
    COOKIE_NAME,
    client_address,
    cookie_mutation_allowed,
    hosted_session_secret,
    login_rate_limited,
    owner_passphrases,
    passphrase_matches,
    session_max_age,
    session_secrets,
    sign_session,
    verify_session,
)
from openjarvis.server.hosted import hosted_mode
from openjarvis.server.security_store import revoke_session

router = APIRouter(tags=["auth"])


class LoginRequest(BaseModel):
    passphrase: str = ""
    key: str = Field(default="", description="Alias for passphrase.")


def _presented_passphrase(body: LoginRequest) -> str:
    return body.passphrase or body.key


def _expected_api_key(request: Request) -> str:
    configured = getattr(request.app.state, "api_key", "") or ""
    return configured or os.environ.get("OPENJARVIS_API_KEY", "")


def _bearer_matches(request: Request) -> bool:
    expected = _expected_api_key(request)
    if not expected:
        return False
    auth = request.headers.get("authorization", "")
    scheme, _, token = auth.partition(" ")
    return scheme.lower() == "bearer" and _api_keys_match(token, expected)


def _cookie_matches(request: Request) -> bool:
    token = request.cookies.get(COOKIE_NAME, "")
    extra = _expected_api_key(request)
    return verify_session(token, session_secrets(extra))


def _require_origin(request: Request) -> None:
    if cookie_mutation_allowed(
        request.method,
        request.headers.get("origin", ""),
        request.headers.get("host", ""),
    ):
        return
    raise HTTPException(status_code=403, detail="Origin not allowed")


def _set_session_cookie(response: JSONResponse, token: str) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=session_max_age(),
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )


@router.post("/auth/login")
async def login(body: LoginRequest, request: Request) -> JSONResponse:
    """Verify the owner passphrase and set the session cookie."""
    _require_origin(request)
    address = client_address(
        request.client.host if request.client else None,
        request.headers.get("x-forwarded-for", ""),
    )
    if login_rate_limited(address):
        raise HTTPException(status_code=429, detail="Too many login attempts")
    if not owner_passphrases():
        raise HTTPException(status_code=503, detail="Owner login is not configured")
    secret = hosted_session_secret()
    if not secret:
        raise HTTPException(
            status_code=503,
            detail="Session signing secret is not configured",
        )
    if not passphrase_matches(_presented_passphrase(body)):
        raise HTTPException(status_code=401, detail="Invalid passphrase")
    response = JSONResponse({"authenticated": True, "hosted": hosted_mode()})
    _set_session_cookie(response, sign_session(secret))
    return response


@router.post("/auth/logout")
async def logout(request: Request) -> JSONResponse:
    """Clear the owner session cookie and revoke it server-side."""
    _require_origin(request)
    token = request.cookies.get(COOKIE_NAME, "")
    if token:
        revoke_session(token)
    response = JSONResponse({"authenticated": False, "hosted": hosted_mode()})
    response.delete_cookie(
        COOKIE_NAME,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return response


@router.get("/auth/session")
async def session(request: Request) -> dict[str, bool]:
    """Report whether this browser or bearer token is signed in."""
    return {
        "authenticated": _cookie_matches(request) or _bearer_matches(request),
        "hosted": hosted_mode(),
    }
