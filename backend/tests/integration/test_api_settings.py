"""
API integration tests for settings endpoints.

Tests: get, bulk update, single key update, forbidden key, reset, export, import, cron preview.
"""

import json

import pytest
import yaml

from tests.conftest import auth_headers, do_setup

pytestmark = pytest.mark.asyncio


async def setup_auth(client):
    data = await do_setup(client)
    return data["api_key"]


async def test_get_settings_after_setup(client):
    """GET /api/settings should return items array including setup_completed_at."""
    api_key = await setup_auth(client)
    resp = await client.get("/api/settings", headers=auth_headers(api_key))
    assert resp.status_code == 200
    body = resp.json()
    assert "items" in body
    assert "total" in body
    keys = [item["key"] for item in body["items"]]
    assert "setup_completed_at" in keys


async def test_bulk_update(client):
    """PUT /api/settings should update multiple settings."""
    api_key = await setup_auth(client)
    resp = await client.put(
        "/api/settings",
        json={"settings": {"theme": "dark", "log_level": "DEBUG"}},
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "items" in body
    assert body["total"] == 2


async def test_bulk_update_retention_days_round_trip(client):
    """PUT /api/settings should accept retention_days and return it on GET."""
    api_key = await setup_auth(client)
    resp = await client.put(
        "/api/settings",
        json={"settings": {"retention_days": 45}},
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 200

    get_resp = await client.get("/api/settings", headers=auth_headers(api_key))
    assert get_resp.status_code == 200
    assert get_resp.json()["retention_days"] == 45


async def test_backup_timeout_round_trip_export_import_and_reset(client):
    api_key = await setup_auth(client)
    headers = auth_headers(api_key)
    assert (await client.get("/api/settings", headers=headers)).json()["backup_timeout_minutes"] == 60
    response = await client.put("/api/settings", json={"settings": {"backup_timeout_minutes": 1440}}, headers=headers)
    assert response.status_code == 200
    exported = await client.get("/api/settings/export", headers=headers)
    settings = yaml.safe_load(exported.text)["arkive_config"]["settings"]
    assert any(s["key"] == "backup_timeout_minutes" and s["value"] == "1440" for s in settings)
    assert (
        await client.put("/api/settings/backup_timeout_minutes", json={"value": "0"}, headers=headers)
    ).status_code == 200
    assert (await client.get("/api/settings", headers=headers)).json()["backup_timeout_minutes"] == 0
    imported = await client.post(
        "/api/settings/import", content=exported.content, headers={**headers, "Content-Type": "application/x-yaml"}
    )
    assert imported.status_code == 200
    assert (await client.get("/api/settings", headers=headers)).json()["backup_timeout_minutes"] == 1440
    await client.post("/api/settings/reset", json={"confirm": True}, headers=headers)
    assert (await client.get("/api/settings", headers=headers)).json()["backup_timeout_minutes"] == 60


@pytest.mark.parametrize("value", ["-1", "10081", "1.5", "", "invalid"])
async def test_backup_timeout_rejects_invalid_values_on_every_write_path(client, value):
    headers = auth_headers(await setup_auth(client))
    assert (
        await client.put("/api/settings", json={"backup_timeout_minutes": value}, headers=headers)
    ).status_code == 422
    assert (
        await client.put("/api/settings/backup_timeout_minutes", json={"value": value}, headers=headers)
    ).status_code == 422
    imported = yaml.safe_dump(
        {"arkive_config": {"version": 1, "settings": [{"key": "backup_timeout_minutes", "value": value}]}}
    )
    response = await client.post(
        "/api/settings/import", content=imported.encode(), headers={**headers, "Content-Type": "application/x-yaml"}
    )
    assert response.status_code == 200
    assert any("backup_timeout_minutes" in warning for warning in response.json()["warnings"])
    assert (await client.get("/api/settings", headers=headers)).json()["backup_timeout_minutes"] == 60


async def test_single_key_update(client):
    """PUT /api/settings/{key} should update a specific setting."""
    api_key = await setup_auth(client)
    resp = await client.put(
        "/api/settings/theme",
        json={"value": "light"},
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["key"] == "theme"
    assert body["value"] == "light"


async def test_cannot_update_api_key_hash(client):
    """PUT /api/settings/api_key_hash should return 403."""
    api_key = await setup_auth(client)
    resp = await client.put(
        "/api/settings/api_key_hash",
        json={"value": "evil"},
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 403
    assert "api_key_hash" in resp.json().get("detail", resp.json().get("message", "")).lower()


async def test_reset_settings(client):
    """POST /api/settings/reset with confirm=true should reset settings."""
    api_key = await setup_auth(client)
    resp = await client.post(
        "/api/settings/reset",
        json={"confirm": True},
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "reset" in body["message"].lower()
    assert "api_key_hash" in body["preserved"]


async def test_reset_without_confirm(client):
    """POST /api/settings/reset with confirm=false should return 400."""
    api_key = await setup_auth(client)
    resp = await client.post(
        "/api/settings/reset",
        json={"confirm": False},
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 400
    assert "confirm" in resp.json().get("detail", resp.json().get("message", "")).lower()


async def test_export_config(client):
    """GET /api/settings/export should return YAML content."""
    api_key = await setup_auth(client)
    resp = await client.get("/api/settings/export", headers=auth_headers(api_key))
    assert resp.status_code == 200
    assert "yaml" in resp.headers.get("content-type", "").lower()
    # Validate the body is parseable YAML
    parsed = yaml.safe_load(resp.text)
    assert "arkive_config" in parsed


async def test_import_config(client):
    """POST /api/settings/import with YAML body should import settings."""
    api_key = await setup_auth(client)
    yaml_body = yaml.dump(
        {
            "arkive_config": {
                "version": 1,
                "settings": [
                    {"key": "theme", "value": "dark", "encrypted": False},
                ],
                "storage_targets": [],
                "backup_jobs": [],
                "watched_directories": [],
                "notification_channels": [],
            }
        }
    )
    resp = await client.post(
        "/api/settings/import",
        content=yaml_body.encode("utf-8"),
        headers={
            **auth_headers(api_key),
            "Content-Type": "application/x-yaml",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "restored" in body
    assert body["restored"]["settings"] >= 1


async def test_cron_preview(client):
    """GET /api/settings/cron-preview with valid cron should return next_runs."""
    api_key = await setup_auth(client)
    resp = await client.get(
        "/api/settings/cron-preview?cron=0 2 * * *",
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "next_runs" in body
    assert len(body["next_runs"]) == 3
    assert body["cron"] == "0 2 * * *"


async def test_cron_preview_shows_the_schedulers_times(client):
    """The preview is built from the scheduler's trigger, not from croniter in UTC."""
    from datetime import UTC

    from app.utils.cron import next_fire_times

    api_key = await setup_auth(client)
    resp = await client.get(
        "/api/settings/cron-preview?expr=0 3 1-7 * 0",
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 200
    expected = [f.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") for f in next_fire_times("0 3 1-7 * 0", count=3)]
    assert resp.json()["next_runs"] == expected


@pytest.mark.parametrize("expr", ["0 3 L * *", "0 7 * * 5%233", "0 23-3 * * *", "0 0 30 2 *"])
async def test_cron_preview_refuses_what_the_scheduler_cannot_run(client, expr):
    api_key = await setup_auth(client)
    resp = await client.get(
        f"/api/settings/cron-preview?expr={expr}",
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 400
    assert "unsupported cron expression" in json.dumps(resp.json()).lower()


async def test_cron_preview_invalid(client):
    """GET /api/settings/cron-preview with invalid cron should return 400."""
    api_key = await setup_auth(client)
    resp = await client.get(
        "/api/settings/cron-preview?cron=invalid",
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 400
    assert "invalid" in resp.json().get("detail", resp.json().get("message", "")).lower()


async def test_import_rejects_invalid_watched_exclusions_before_replacing_directories(client, tmp_path):
    headers = auth_headers(await setup_auth(client))
    created = await client.post(
        "/api/directories",
        json={"path": str(tmp_path), "label": "Keep", "exclude_patterns": ["cache/"]},
        headers=headers,
    )
    assert created.status_code == 201
    payload = {
        "arkive_config": {
            "watched_directories": [{"path": str(tmp_path), "label": "Invalid", "exclude_patterns": ["../outside"]}]
        }
    }
    rejected = await client.post(
        "/api/settings/import",
        content=yaml.safe_dump(payload),
        headers={**headers, "Content-Type": "application/x-yaml"},
    )
    assert rejected.status_code == 422
    listed = await client.get("/api/directories", headers=headers)
    assert listed.json()["directories"][0]["id"] == created.json()["id"]
    assert listed.json()["directories"][0]["exclude_patterns"] == ["cache/"]
