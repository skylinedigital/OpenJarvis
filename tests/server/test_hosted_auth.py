"""Owner session cookie, bearer fallback, origin checks, and login limits."""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from openjarvis.server.auth_middleware import (  # noqa: E402
    AuthMiddleware,
    websocket_authorized,
)
from openjarvis.server.auth_routes import router as auth_router  # noqa: E402
from openjarvis.server.auth_session import (  # noqa: E402
    reset_login_rate_limit,
    sign_session,
)


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(auth_router)

    @app.get("/v1/models")
    async def models():
        return {"models": []}

    @app.post("/v1/echo")
    async def echo():
        return {"ok": True}

    app.add_middleware(AuthMiddleware, api_key="oj_sk_test123")
    return app


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("OPENJARVIS_API_KEY", "oj_sk_test123")
    monkeypatch.setenv("OPENJARVIS_OWNER_PASSPHRASE", "correct horse")
    monkeypatch.setenv("OPENJARVIS_HOSTED_MODE", "true")
    monkeypatch.delenv("OPENJARVIS_SESSION_SECRET", raising=False)
    monkeypatch.delenv("OPENJARVIS_OWNER_KEY", raising=False)
    reset_login_rate_limit()
    with TestClient(_app()) as test_client:
        yield test_client
    reset_login_rate_limit()


def _login(
    client: TestClient,
    passphrase: str = "correct horse",
    origin: str = "http://testserver",
):
    return client.post(
        "/auth/login",
        json={"passphrase": passphrase},
        headers={"Origin": origin},
    )


class TestOwnerSession:
    def test_login_sets_secure_cookie_and_authorizes(self, client):
        response = _login(client)
        assert response.status_code == 200
        assert response.json()["authenticated"] is True
        cookie = response.headers["set-cookie"]
        assert "oj_session=" in cookie
        assert "HttpOnly" in cookie
        assert "Secure" in cookie
        assert "SameSite=lax" in cookie or "SameSite=Lax" in cookie
        assert "correct horse" not in cookie

        token = response.cookies.get("oj_session")
        if not token:
            token = cookie.split("oj_session=", 1)[1].split(";", 1)[0]
        authed = client.get("/v1/models", headers={"cookie": f"oj_session={token}"})
        assert authed.status_code == 200
        session = client.get("/auth/session", headers={"cookie": f"oj_session={token}"})
        assert session.json() == {"authenticated": True, "hosted": True}

    def test_bearer_still_authorizes_without_cookie(self, client):
        response = client.get(
            "/v1/models",
            headers={"Authorization": "Bearer oj_sk_test123"},
        )
        assert response.status_code == 200
        session = client.get(
            "/auth/session",
            headers={"Authorization": "Bearer oj_sk_test123"},
        )
        assert session.json()["authenticated"] is True

    def test_missing_credentials_still_401(self, client):
        response = client.get("/v1/models")
        assert response.status_code == 401
        assert "missing" in response.json()["detail"].lower()

    def test_wrong_passphrase_and_bad_origin(self, client):
        denied = _login(client, passphrase="nope")
        assert denied.status_code == 401
        forged = _login(client, origin="https://evil.example")
        assert forged.status_code == 403

    def test_cookie_post_requires_origin(self, client):
        token = sign_session("oj_sk_test123")
        blocked = client.post("/v1/echo", headers={"cookie": f"oj_session={token}"})
        assert blocked.status_code == 403
        allowed = client.post(
            "/v1/echo",
            headers={
                "cookie": f"oj_session={token}",
                "Origin": "http://testserver",
            },
        )
        assert allowed.status_code == 200

    def test_logout_clears_cookie(self, client):
        signed_in = _login(client)
        raw_cookie = signed_in.headers["set-cookie"]
        token = raw_cookie.split("oj_session=", 1)[1].split(";", 1)[0]
        logged_out = client.post(
            "/auth/logout",
            headers={"Origin": "http://testserver", "cookie": f"oj_session={token}"},
        )
        assert logged_out.status_code == 200
        cleared = logged_out.headers["set-cookie"].lower()
        assert "oj_session=" in cleared
        session = client.get("/auth/session")
        assert session.json()["authenticated"] is False

    def test_login_rate_limit(self, client):
        for _ in range(8):
            assert _login(client, passphrase="nope").status_code == 401
        blocked = _login(client, passphrase="correct horse")
        assert blocked.status_code == 429

    def test_websocket_accepts_session_cookie(self):
        token = sign_session("oj_sk_test123")

        class _Socket:
            headers = {"cookie": f"oj_session={token}"}
            scope = {"subprotocols": []}

        assert websocket_authorized(_Socket(), "oj_sk_test123") is True

    def test_login_unconfigured(self, monkeypatch):
        monkeypatch.delenv("OPENJARVIS_OWNER_PASSPHRASE", raising=False)
        monkeypatch.delenv("OPENJARVIS_OWNER_KEY", raising=False)
        monkeypatch.setenv("OPENJARVIS_API_KEY", "oj_sk_test123")
        reset_login_rate_limit()
        with TestClient(_app()) as test_client:
            response = test_client.post(
                "/auth/login",
                json={"passphrase": "anything"},
                headers={"Origin": "http://testserver"},
            )
        assert response.status_code == 503
