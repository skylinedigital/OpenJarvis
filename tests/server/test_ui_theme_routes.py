"""Auth and validation for /v1/ui/theme."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("fastapi", reason="openjarvis[server] not installed")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server.auth_middleware import AuthMiddleware
from openjarvis.server.auth_session import sign_session
from openjarvis.server.ui_theme_routes import router

API_KEY = "oj_sk_test123"
VALID = {
    "preset": "executive-glass",
    "accent": "gold",
    "density": "spacious",
    "radius": "rounded",
    "navStyle": "floating-rail",
    "fontPairing": "editorial",
}


def _app(api_key: str = API_KEY) -> FastAPI:
    app = FastAPI()
    app.add_middleware(AuthMiddleware, api_key=api_key)
    app.include_router(router)
    return app


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    return tmp_path


def test_theme_requires_auth(home):
    client = TestClient(_app())
    assert client.get("/v1/ui/theme").status_code == 401
    assert client.put("/v1/ui/theme", json=VALID).status_code == 401
    assert client.delete("/v1/ui/theme").status_code == 401


def test_bearer_round_trip_and_reset(home):
    client = TestClient(_app())
    headers = {"Authorization": f"Bearer {API_KEY}"}
    initial = client.get("/v1/ui/theme", headers=headers)
    assert initial.status_code == 200
    assert initial.json()["preset"] == "classic"
    assert initial.json()["navStyle"] == "sidebar"

    saved = client.put("/v1/ui/theme", json=VALID, headers=headers)
    assert saved.status_code == 200
    assert saved.json()["preset"] == "executive-glass"
    assert saved.json()["navStyle"] == "floating-rail"
    on_disk = json.loads((home / "ui_theme.json").read_text(encoding="utf-8"))
    assert on_disk["accent"] == "gold"
    assert "nav_style" not in on_disk

    again = client.get("/v1/ui/theme", headers=headers)
    assert again.json()["fontPairing"] == "editorial"

    reset = client.delete("/v1/ui/theme", headers=headers)
    assert reset.status_code == 200
    assert reset.json()["preset"] == "classic"
    assert not (home / "ui_theme.json").exists()


def test_rejects_unknown_fields_and_bad_accent(home):
    client = TestClient(_app())
    headers = {"Authorization": f"Bearer {API_KEY}"}
    extra = {**VALID, "owner": "secret"}
    assert client.put("/v1/ui/theme", json=extra, headers=headers).status_code == 422
    bad_preset = {**VALID, "preset": "not-a-theme"}
    assert (
        client.put("/v1/ui/theme", json=bad_preset, headers=headers).status_code == 422
    )
    for accent in ("javascript:alert(1)", "#gg0000", "#12345", "preset;"):
        body = {**VALID, "accent": accent}
        assert client.put("/v1/ui/theme", json=body, headers=headers).status_code == 422
    assert not (home / "ui_theme.json").exists()
    short = {**VALID, "accent": "#abc"}
    saved = client.put("/v1/ui/theme", json=short, headers=headers)
    assert saved.status_code == 200
    assert saved.json()["accent"] == "#aabbcc"
    stored = json.loads((home / "ui_theme.json").read_text(encoding="utf-8"))
    assert stored["accent"] == "#aabbcc"


def test_cookie_write_requires_origin(home):
    client = TestClient(_app())
    token = sign_session(API_KEY)
    cookie = {"cookie": f"oj_session={token}"}
    blocked = client.put("/v1/ui/theme", json=VALID, headers=cookie)
    assert blocked.status_code == 403
    allowed = client.put(
        "/v1/ui/theme",
        json=VALID,
        headers={**cookie, "Origin": "http://testserver"},
    )
    assert allowed.status_code == 200
    deleted = client.delete(
        "/v1/ui/theme",
        headers={**cookie, "Origin": "http://testserver"},
    )
    assert deleted.status_code == 200


def test_corrupt_file_falls_back_to_default(home):
    (home / "ui_theme.json").write_text("{not json", encoding="utf-8")
    client = TestClient(_app())
    response = client.get(
        "/v1/ui/theme",
        headers={"Authorization": f"Bearer {API_KEY}"},
    )
    assert response.status_code == 200
    assert response.json()["preset"] == "classic"


def test_keyless_server_allows_theme(home):
    client = TestClient(_app(""))
    assert client.get("/v1/ui/theme").status_code == 200
