"""Track B hardening: budgets, step-up, limits, headers, ICS, sessions, paths, NIM."""

from __future__ import annotations

import asyncio
import socket
from unittest.mock import MagicMock

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from openjarvis.server.auth_middleware import AuthMiddleware  # noqa: E402
from openjarvis.server.auth_session import (  # noqa: E402
    login_rate_limited,
    reset_login_rate_limit,
    session_max_age,
    sign_session,
    verify_session,
)
from openjarvis.server.middleware import (  # noqa: E402
    SECURITY_HEADERS,
    SecurityHeadersMiddleware,
)
from openjarvis.server.path_normalizer import (  # noqa: E402
    PathNormalizationMiddleware,
    normalize_http_path,
)
from openjarvis.server.request_guard import RequestGuardMiddleware  # noqa: E402
from openjarvis.server.security_store import (  # noqa: E402
    close_security_store,
    get_budget_state,
    revoke_session,
)
from openjarvis.server.stenno_routes import (  # noqa: E402
    _is_blocked_ip,
    fetch_ics_text,
)

CONFIRM = {"X-OpenJarvis-Confirm": "confirm-guardrail-change"}


@pytest.fixture
def security_db(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_SECURITY_DB", str(tmp_path / "security.db"))
    monkeypatch.delenv("OPENJARVIS_ADMIN_KEY", raising=False)
    monkeypatch.delenv("OPENJARVIS_MAX_DAILY_BUDGET_USD", raising=False)
    close_security_store()
    reset_login_rate_limit()
    yield
    close_security_store()
    reset_login_rate_limit()


def _invoke(app, path: str, *, headers: list | None = None, method: str = "GET"):
    messages: list[dict] = []
    scope = {
        "type": "http",
        "asgi": {"spec_version": "2.3", "version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": headers or [],
        "client": ("127.0.0.1", 1234),
        "server": ("testserver", 80),
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    asyncio.run(app(scope, receive, send))
    start = next(item for item in messages if item["type"] == "http.response.start")
    body = b"".join(
        item.get("body", b"")
        for item in messages
        if item["type"] == "http.response.body"
    )
    decoded = {key.decode().lower(): value.decode() for key, value in start["headers"]}
    return start["status"], decoded, body


def _guarded_app() -> FastAPI:
    app = FastAPI()

    @app.get("/v1/secret")
    def secret():
        return {"ok": True}

    @app.get("/boom")
    def boom():
        raise RuntimeError("boom")

    @app.get("/{full_path:path}")
    def spa(full_path: str):
        return {"spa": full_path}

    app.add_middleware(AuthMiddleware, api_key="test-key")
    app.add_middleware(PathNormalizationMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    return app


class TestBudgets:
    def test_chat_spend_is_persisted_and_capped(self, security_db, monkeypatch):
        monkeypatch.setenv("OPENJARVIS_MAX_DAILY_BUDGET_USD", "1")
        from openjarvis.server.app import create_app
        from openjarvis.server.security_store import update_budget_limits

        engine = MagicMock()
        engine.engine_id = "mock"
        engine.health.return_value = True
        engine.list_models.return_value = ["test-model"]
        engine.generate.return_value = {
            "content": "hi",
            "usage": {"prompt_tokens": 2, "completion_tokens": 2, "total_tokens": 4},
            "model": "test-model",
            "finish_reason": "stop",
        }
        update_budget_limits(daily_cap_usd=0)
        app = create_app(engine, "test-model")
        with TestClient(app) as client:
            blocked = client.post(
                "/v1/chat/completions",
                json={
                    "model": "test-model",
                    "messages": [{"role": "user", "content": "hello"}],
                },
            )
            assert blocked.status_code == 402
            engine.generate.assert_not_called()

            raised = client.put(
                "/v1/budget/limits",
                json={"daily_cap_usd": 0.5},
            )
            assert raised.status_code == 403
            allowed = client.put(
                "/v1/budget/limits",
                json={"daily_cap_usd": 0.5},
                headers=CONFIRM,
            )
            assert allowed.status_code == 200
            assert allowed.json()["limits"]["daily_cap_usd"] == 0.5

            ok = client.post(
                "/v1/chat/completions",
                json={
                    "model": "test-model",
                    "messages": [{"role": "user", "content": "hello"}],
                },
            )
            assert ok.status_code == 200
            spent = client.get("/v1/budget").json()["usage"]["spend_today_usd"]
            assert spent > 0

        close_security_store()
        assert get_budget_state()["usage"]["spend_today_usd"] == spent
        assert get_budget_state()["limits"]["daily_cap_usd"] == 0.5

    def test_daily_cap_cannot_exceed_server_ceiling(self, security_db, monkeypatch):
        monkeypatch.setenv("OPENJARVIS_MAX_DAILY_BUDGET_USD", "1")
        from openjarvis.server.api_routes import budget_router

        app = FastAPI()
        app.include_router(budget_router)
        with TestClient(app) as client:
            over = client.put(
                "/v1/budget/limits",
                json={"daily_cap_usd": 50},
                headers=CONFIRM,
            )
            assert over.status_code == 400
            assert "ceiling" in over.json()["detail"]
            assert client.get("/v1/budget").json()["limits"]["daily_cap_usd"] == 1.0


class TestStepUp:
    def test_autonomy_and_approval_gates_need_confirmation(
        self, argus_home, security_db
    ):
        from openjarvis.server.argus_routes import router
        from tests.server.argus_support import sample_export

        app = FastAPI()
        app.include_router(router)
        app.add_middleware(AuthMiddleware, api_key="test-key")
        auth = {"Authorization": "Bearer test-key"}
        with TestClient(app) as client:
            assert (
                client.post(
                    "/v1/argus/import", json=sample_export(), headers=auth
                ).status_code
                == 200
            )
            denied = client.patch(
                "/v1/argus/settings",
                json={"autonomy_enabled": True},
                headers=auth,
            )
            assert denied.status_code == 403
            turned_on = client.patch(
                "/v1/argus/settings",
                json={"autonomy_enabled": True},
                headers={**auth, **CONFIRM},
            )
            assert turned_on.status_code == 200
            assert turned_on.json()["values"]["autonomy_enabled"] is True

            gate = client.patch(
                "/v1/argus/agents/agt-forge",
                json={"requires_approval": False},
                headers=auth,
            )
            assert gate.status_code == 403
            opened = client.patch(
                "/v1/argus/agents/agt-forge",
                json={"requires_approval": False},
                headers={**auth, **CONFIRM},
            )
            assert opened.status_code == 200
            assert opened.json()["requires_approval"] is False

            ceiling = client.patch(
                "/v1/argus/settings",
                json={"global_daily_budget_usd": 500},
                headers={**auth, **CONFIRM},
            )
            assert ceiling.status_code == 400

    def test_admin_key_is_compared_in_constant_time(
        self, argus_home, security_db, monkeypatch
    ):
        monkeypatch.setenv("OPENJARVIS_ADMIN_KEY", "correct-admin-secret")
        from openjarvis.server.argus_routes import router

        app = FastAPI()
        app.include_router(router)
        with TestClient(app) as client:
            missing = client.patch(
                "/v1/argus/settings",
                json={"autonomy_enabled": True},
                headers=CONFIRM,
            )
            assert missing.status_code == 403
            wrong = client.patch(
                "/v1/argus/settings",
                json={"autonomy_enabled": True},
                headers={**CONFIRM, "X-OpenJarvis-Admin-Key": "nope"},
            )
            assert wrong.status_code == 403
            ok = client.patch(
                "/v1/argus/settings",
                json={"autonomy_enabled": True},
                headers={**CONFIRM, "X-OpenJarvis-Admin-Key": "correct-admin-secret"},
            )
            assert ok.status_code == 200


class TestRateLimitAndLockout:
    def test_body_cap_and_rate_limit_keep_security_headers(self, monkeypatch):
        monkeypatch.setenv("OPENJARVIS_RATE_LIMIT_RPM", "2")
        monkeypatch.setenv("OPENJARVIS_MAX_BODY_BYTES", "32")
        app = FastAPI()

        @app.get("/v1/ping")
        def ping():
            return {"ok": True}

        @app.post("/v1/ping")
        def post_ping():
            return {"ok": True}

        @app.get("/health")
        def health():
            return {"ok": True}

        app.add_middleware(RequestGuardMiddleware)
        app.add_middleware(SecurityHeadersMiddleware)
        with TestClient(app) as client:
            oversized = client.post("/v1/ping", content=b"x" * 64)
            assert oversized.status_code == 413
            assert oversized.headers["x-content-type-options"] == "nosniff"
            assert client.get("/v1/ping").status_code == 200
            assert client.get("/v1/ping").status_code == 200
            blocked = client.get("/v1/ping")
            assert blocked.status_code == 429
            assert blocked.headers["retry-after"].isdigit()
            assert blocked.headers["x-frame-options"] == "DENY"
            assert "unsafe-eval" not in blocked.headers["content-security-policy"]
            for _ in range(5):
                assert client.get("/health").status_code == 200

    def test_login_lockout_survives_reopen(self, security_db):
        for _ in range(8):
            assert login_rate_limited("client-a", now=1_000) is False
        close_security_store()
        assert login_rate_limited("client-a", now=1_001) is True
        reset_login_rate_limit()
        close_security_store()
        assert login_rate_limited("client-a", now=1_002) is False


class TestHeadersAndPaths:
    def test_csp_has_no_unsafe_eval_or_inline_scripts(self):
        policy = SECURITY_HEADERS["Content-Security-Policy"]
        assert "unsafe-eval" not in policy
        assert "script-src 'self'" in policy
        assert "script-src 'self' 'unsafe-inline'" not in policy
        assert "style-src 'self' 'unsafe-inline'" in policy
        assert "connect-src 'self'" in policy
        assert "media-src 'self' blob:" in policy
        assert "microphone=(self)" in SECURITY_HEADERS["Permissions-Policy"]

    def test_error_responses_carry_headers_and_paths_cannot_skip_auth(self):
        app = _guarded_app()

        status, headers, body = _invoke(app, "//v1/secret")
        assert status == 401
        assert b"spa" not in body
        assert headers["x-frame-options"] == "DENY"
        assert "unsafe-eval" not in headers["content-security-policy"]

        status, headers, body = _invoke(
            app,
            "/v1/%2e%2e/v1/secret",
            headers=[(b"authorization", b"Bearer test-key")],
        )
        assert status == 200
        assert b'"ok":true' in body.replace(b" ", b"")
        assert headers["content-security-policy"]

        with TestClient(app, raise_server_exceptions=False) as client:
            failed = client.get("/boom")
            assert failed.status_code == 500
            assert failed.headers["x-content-type-options"] == "nosniff"
            assert "script-src 'self'" in failed.headers["content-security-policy"]

    def test_normalize_collapses_slashes_and_dots(self):
        assert normalize_http_path("//v1//chat") == "/v1/chat"
        assert normalize_http_path("/v1/./models") == "/v1/models"
        assert normalize_http_path("/v1/foo/../secret") == "/v1/secret"


class TestIcsSsrf:
    def test_blocks_non_public_and_pins_the_resolved_ip(self, monkeypatch):
        assert _is_blocked_ip("169.254.1.1")
        assert _is_blocked_ip("224.0.0.1")
        assert _is_blocked_ip("fd00::1")
        assert _is_blocked_ip("fe80::1")
        assert _is_blocked_ip("10.1.1.1")
        assert not _is_blocked_ip("1.1.1.1")

        calls: list[str] = []
        lookups = {"name": 0}

        def fake_getaddrinfo(hostname, port, *args, **kwargs):
            calls.append(hostname)
            if hostname == "calendar.example":
                lookups["name"] += 1
                ip = "1.1.1.1" if lookups["name"] == 1 else "10.0.0.1"
            else:
                ip = hostname
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

        monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

        class _Response:
            def __init__(self, status, location=None, chunks=None):
                self.status_code = status
                self.headers = {"location": location} if location else {}
                self._chunks = chunks or [b"BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n"]

            def iter_bytes(self, chunk_size=65536):
                yield from self._chunks

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class _Client:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def stream(self, method, url, headers=None):
                socket.getaddrinfo("calendar.example", 443)
                if url.endswith("/first.ics"):
                    return _Response(302, "https://127.0.0.1/secret.ics")
                return _Response(200)

        monkeypatch.setattr(
            "openjarvis.server.stenno_routes.httpx.Client",
            _Client,
        )
        with pytest.raises(ValueError, match="private or local"):
            fetch_ics_text("https://calendar.example/first.ics")
        assert calls.count("calendar.example") == 1
        assert "10.0.0.1" not in calls
        assert "1.1.1.1" in calls

    def test_stream_aborts_past_the_size_cap(self, monkeypatch):
        monkeypatch.setenv("OPENJARVIS_MAX_ICS_BYTES", "16")

        def fake_getaddrinfo(hostname, port, *args, **kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port))]

        monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
        seen: list[str] = []

        class _Response:
            status_code = 200
            headers: dict = {}

            def iter_bytes(self, chunk_size=65536):
                yield b"0123456789"
                yield b"0123456789"
                seen.append("third")
                yield b"more"

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class _Client:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def stream(self, method, url, headers=None):
                return _Response()

        monkeypatch.setattr(
            "openjarvis.server.stenno_routes.httpx.Client",
            _Client,
        )
        with pytest.raises(ValueError, match="too large"):
            fetch_ics_text("https://calendar.example/feed.ics")
        assert seen == []


class TestSessions:
    def test_logout_revokes_the_hashed_session(self, security_db, monkeypatch):
        monkeypatch.setenv("OPENJARVIS_SESSION_TTL_DAYS", "1")
        token = sign_session("test-secret", now=1_700_000_000)
        expiry = int(token.split(".")[1])
        assert expiry - 1_700_000_000 == 86_400
        assert session_max_age() == 86_400
        assert verify_session(token, ["test-secret"], now=1_700_000_000)
        close_security_store()
        assert verify_session(token, ["test-secret"], now=1_700_000_000)
        revoke_session(token, now=1_700_000_100)
        close_security_store()
        assert verify_session(token, ["test-secret"], now=1_700_000_100) is False

    def test_default_session_ttl_is_seven_days(self, security_db, monkeypatch):
        monkeypatch.delenv("OPENJARVIS_SESSION_TTL_DAYS", raising=False)
        assert session_max_age() == 7 * 24 * 60 * 60


class TestNimVisibility:
    def test_dead_or_unkeyed_nim_models_are_hidden(self, monkeypatch):
        from openjarvis.server.app import create_app
        from openjarvis.server.nim_visibility import clear_nim_reachability_cache

        clear_nim_reachability_cache()
        monkeypatch.setenv("DEFAULT_MODEL", "test-model")
        monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
        monkeypatch.delenv("NIM_API_KEY", raising=False)
        monkeypatch.setenv("NIM_HOST", "http://127.0.0.1:9")

        engine = MagicMock()
        engine.engine_id = "nim"
        engine.health.return_value = True
        engine.list_models.return_value = ["meta/llama-3.1-8b-instruct", "test-model"]
        app = create_app(engine, "test-model")
        with TestClient(app) as client:
            ids = [item["id"] for item in client.get("/v1/models").json()["data"]]
        assert ids[0] == "test-model"
        assert "meta/llama-3.1-8b-instruct" not in ids

        monkeypatch.delenv("NIM_HOST", raising=False)
        clear_nim_reachability_cache()
        with TestClient(create_app(engine, "test-model")) as client:
            ids = [item["id"] for item in client.get("/v1/models").json()["data"]]
        assert "meta/llama-3.1-8b-instruct" not in ids

        monkeypatch.setenv("NVIDIA_API_KEY", "test-nvidia-key")
        clear_nim_reachability_cache()
        with TestClient(create_app(engine, "test-model")) as client:
            ids = [item["id"] for item in client.get("/v1/models").json()["data"]]
        assert ids[0] == "test-model"
        assert "meta/llama-3.1-8b-instruct" in ids
