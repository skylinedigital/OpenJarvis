"""Hosted cloud catalog, OpenAI payload, and reload lock."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from openjarvis.core.types import Message, Role
from openjarvis.server import cloud_router


def _user(text: str = "hi") -> Message:
    return Message(role=Role.USER, content=text)


def test_public_error_message_strips_query_secrets():
    from openjarvis.server.routes import _public_error_message

    exc = RuntimeError(
        "400 for url 'https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini?alt=sse&key=super-secret'"
    )
    text = _public_error_message(exc)
    assert "super-secret" not in text
    assert "https://generativelanguage.googleapis.com/v1beta/models/gemini" in text


def test_provider_catalog_reports_key_readiness(monkeypatch, tmp_path):
    monkeypatch.setattr(cloud_router, "_CLOUD_ENV_FILE", tmp_path / "missing.env")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GOOGLE_API_KEY", "goog-test")
    monkeypatch.delenv("OPENJARVIS_CLOUD_MODELS", raising=False)

    catalog = cloud_router.cloud_provider_catalog()
    by_id = {item["id"]: item for item in catalog["providers"]}

    assert by_id["openai"]["ready"] is True
    assert by_id["openai"]["label"] == "GPT"
    assert "gpt-4o" in by_id["openai"]["models"]
    assert "gpt-5" in by_id["openai"]["models"]
    assert by_id["anthropic"]["ready"] is False
    assert "claude-sonnet-4-6" in by_id["anthropic"]["models"]
    assert by_id["google"]["ready"] is True
    assert by_id["google"]["label"] == "Gemini"
    assert "gemini-3.1-pro-preview" in by_id["google"]["models"]


def test_cloud_models_env_overrides_defaults(monkeypatch):
    monkeypatch.setenv(
        "OPENJARVIS_CLOUD_MODELS",
        "openai=gpt-4o,gpt-5;google=gemini-2.5-pro",
    )
    models = cloud_router.configured_cloud_models()
    assert models["openai"] == ["gpt-4o", "gpt-5"]
    assert models["google"] == ["gemini-2.5-pro"]
    assert "claude-sonnet-4-6" in models["anthropic"]


def test_cloud_models_json_override(monkeypatch):
    monkeypatch.setenv(
        "OPENJARVIS_CLOUD_MODELS",
        json.dumps({"anthropic": ["claude-haiku-4-5"]}),
    )
    models = cloud_router.configured_cloud_models()
    assert models["anthropic"] == ["claude-haiku-4-5"]
    assert models["openai"]


@pytest.mark.parametrize(
    ("model", "native", "expect_temperature", "token_field"),
    [
        ("gpt-4o", True, True, "max_completion_tokens"),
        ("gpt-5", True, False, "max_completion_tokens"),
        ("o3-mini", True, False, "max_completion_tokens"),
        ("o4-mini", True, False, "max_completion_tokens"),
        ("o1-preview", True, False, "max_completion_tokens"),
        ("anthropic/claude-haiku-4.5", False, True, "max_tokens"),
    ],
)
def test_openai_chat_payload(model, native, expect_temperature, token_field):
    payload = cloud_router.openai_chat_payload(
        model,
        [_user()],
        0.2,
        128,
        native_openai=native,
    )
    assert payload[token_field] == 128
    legacy = token_field == "max_completion_tokens"
    other = "max_tokens" if legacy else "max_completion_tokens"
    assert other not in payload
    assert payload["stream"] is True
    if expect_temperature:
        assert payload["temperature"] == 0.2
    else:
        assert "temperature" not in payload


@pytest.mark.asyncio
async def test_native_openai_stream_sends_completion_tokens(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    captured: dict = {}

    class _Response:
        def raise_for_status(self) -> None:
            return None

        async def aiter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"ok"}}]}'
            yield "data: [DONE]"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc) -> bool:
            return False

    class _Client:
        def __init__(self, *args, **kwargs) -> None:
            return None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc) -> bool:
            return False

        def stream(self, method, url, json=None, headers=None):
            captured["json"] = json
            captured["url"] = url
            return _Response()

    monkeypatch.setattr(cloud_router.httpx, "AsyncClient", _Client)
    tokens = [
        token async for token in cloud_router.stream_cloud("gpt-5", [_user("hello")])
    ]
    assert tokens == ["ok"]
    assert captured["url"] == "https://api.openai.com/v1/chat/completions"
    assert captured["json"]["max_completion_tokens"] == 1024
    assert "temperature" not in captured["json"]
    assert "max_tokens" not in captured["json"]


@pytest.mark.asyncio
async def test_hosted_reload_does_not_read_or_apply_keys(monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOSTED_MODE", "true")
    monkeypatch.delenv("EVIL_API_KEY", raising=False)
    request = SimpleNamespace(
        json=AsyncMock(return_value={"keys": {"EVIL_API_KEY": "pwned"}}),
    )
    from openjarvis.server import routes

    with pytest.raises(HTTPException) as exc:
        await routes.reload_cloud_engine(request)
    assert exc.value.status_code == 403
    assert "EVIL_API_KEY" not in os.environ
    request.json.assert_not_awaited()
