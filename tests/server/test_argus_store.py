"""Argus SQLite store, model routing, and idempotent import."""

from __future__ import annotations

import json

from openjarvis.server.argus_store import (
    ArgusStore,
    get_argus_store,
)
from tests.server.argus_support import sample_export


def test_fresh_store_is_wal_and_autonomy_defaults_off(argus_home):
    store = ArgusStore(argus_home / "argus.db")
    try:
        assert store.journal_mode() == "wal"
        assert store.is_empty()
        settings = store.settings_map()
        assert settings["autonomy_enabled"] is False
        assert settings["global_daily_budget_usd"] == 15.0
        assert settings["max_queue_depth_per_agent"] == 3
        assert settings["max_tasks_per_cycle"] == 2
        assert settings["task_timeout_minutes"] == 15
        summary = store.summary()
        assert summary["agents"] == 0
        assert summary["autonomy_enabled"] is False
    finally:
        store.close()


def test_import_is_idempotent_and_assigns_cost_routing(argus_home):
    store = ArgusStore(argus_home / "argus.db")
    try:
        payload = sample_export(autonomy=True)
        first = store.import_payload(payload, preserve_autonomy=False)
        assert first["agents"] == 3
        assert first["projects"] == 2
        assert first["assignments"] == 3
        assert first["autonomy_enabled"] is False

        sentinel = store.get_agent("sentinel")
        forge = store.get_agent("agt-forge")
        recon = store.get_agent("recon")
        assert sentinel is not None and forge is not None and recon is not None
        assert sentinel["primary_model"] == "claude-sonnet-4-6"
        assert sentinel["fallback_model"] == "openrouter/auto"
        assert sentinel["cron_expr"] == "15 * * * *"
        assert forge["requires_approval"] is True
        assert forge["primary_model"] == "gpt-4o"
        assert forge["fallback_model"] == "openrouter/auto"
        assert recon["primary_model"] == "gemini-3.1-flash-lite"
        assert recon["requires_approval"] is False
        assert store.top_project_for_agent("sentinel")["slug"] == "sample-alpha"

        payload["agents"][0]["name"] = "Sample Sentinel Revised"
        payload["agents"][0].pop("runtime_config", None)
        second = store.import_payload(payload, preserve_autonomy=False)
        assert second["agents"] == 3
        assert len(store.list_agents()) == 3
        assert len(store.list_projects()) == 2
        assert len(store.list_assignments()) == 3
        revised = store.get_agent("agt-sentinel")
        assert revised is not None
        assert revised["name"] == "Sample Sentinel Revised"
        assert revised["primary_model"] == "claude-sonnet-4-6"
        assert revised["cron_expr"] == "15 * * * *"
        assert store.settings_map()["autonomy_enabled"] is False
    finally:
        store.close()


def test_preserve_autonomy_keeps_an_explicit_on_switch(argus_home):
    store = ArgusStore(argus_home / "argus.db")
    try:
        forced = store.import_payload(sample_export(autonomy=True))
        assert forced["autonomy_enabled"] is False
        kept = store.import_payload(
            sample_export(autonomy=True),
            preserve_autonomy=True,
        )
        assert kept["autonomy_enabled"] is True
        updated = store.update_settings({"global_daily_budget_usd": 9})
        assert updated["values"]["global_daily_budget_usd"] == 9
        assert updated["values"]["autonomy_enabled"] is True
    finally:
        store.close()


def test_operator_can_edit_model_cap_and_gate(argus_home):
    store = ArgusStore(argus_home / "argus.db")
    try:
        store.import_payload(sample_export())
        updated = store.update_agent(
            "recon",
            {
                "primary_model": "gpt-4o-mini",
                "fallback_model": "openrouter/auto",
                "max_daily_spend_usd": 0.5,
                "requires_approval": True,
                "cron_expr": "0 6 * * *",
                "is_enabled": False,
                "system_prompt": "Edited fixture prompt.",
            },
        )
        assert updated["primary_model"] == "gpt-4o-mini"
        assert updated["max_daily_spend_usd"] == 0.5
        assert updated["requires_approval"] is True
        assert updated["cron_expr"] == "0 6 * * *"
        assert updated["is_enabled"] is False
        assert updated["system_prompt"] == "Edited fixture prompt."
    finally:
        store.close()


def test_empty_database_seeds_from_private_json_with_autonomy_off(argus_home):
    payload = sample_export(autonomy=True)
    (argus_home / "argus_seed.json").write_text(json.dumps(payload), encoding="utf-8")
    store = get_argus_store()
    assert store.path == argus_home / "argus.db"
    assert len(store.list_agents()) == 3
    assert store.settings_map()["autonomy_enabled"] is False
    assert len(get_argus_store().list_agents()) == 3


def test_findings_and_project_crud(argus_home):
    store = ArgusStore(argus_home / "argus.db")
    try:
        store.import_payload(sample_export())
        created = store.create_project(
            {
                "name": "Sample Gamma",
                "category": "lab",
                "description": "Added from the API.",
                "health_score": 50,
            }
        )
        assert created["slug"] == "sample-gamma"
        patched = store.update_project(
            created["id"],
            {"health_score": 55, "is_active": False},
        )
        assert patched["health_score"] == 55
        assert patched["is_active"] is False
        finding = store.add_finding(
            agent_id="agt-recon",
            project_id="prj-beta",
            task_id=None,
            priority="P0",
            title="Fixture alert",
            summary="Synthetic only.",
        )
        resolved = store.update_finding(finding["id"], {"status": "resolved"})
        assert resolved["status"] == "resolved"
        assert store.summary()["open_findings"]["P0"] == 0
    finally:
        store.close()
