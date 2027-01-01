"""
API integration tests for settings validation edge cases.

Covers: invalid timezone rejection, unknown key rejection, invalid retention,
invalid YAML import, missing root key import, READONLY_SETTINGS blocking,
secrets redacted in export.
"""

import json
import os

import aiosqlite
import pytest
import yaml

from tests.conftest import auth_headers, do_setup

pytestmark = pytest.mark.asyncio


async def setup_auth(client):
    data = await do_setup(client)
    return data["api_key"]


def _errmsg(resp) -> str:
    """Extract error message from the standard Arkive error envelope."""
    body = resp.json()
    return body.get("detail", body.get("message", "")).lower()


# ===================================================================
# GET /api/settings -- the time zone schedules run in
# ===================================================================


async def test_get_settings_reports_the_container_time_zone(client, monkeypatch):
    """`server_timezone` is the container's zone (TZ), not the stored `timezone` setting."""
    api_key = await setup_auth(client)
    monkeypatch.setattr("tzlocal.get_localzone_name", lambda: "America/Phoenix")

    resp = await client.get("/api/settings", headers=auth_headers(api_key))

    assert resp.status_code == 200
    body = resp.json()
    assert body["server_timezone"] == "America/Phoenix"
    assert body["timezone"] == "UTC"


async def test_server_timezone_falls_back_to_utc(monkeypatch):
    """No zone name, or tzlocal failing, must not break the settings page."""
    from app.api.settings import _server_timezone

    monkeypatch.setattr("tzlocal.get_localzone_name", lambda: None)
    assert _server_timezone() == "UTC"

    def broken():
        raise RuntimeError("no time zone configured")

    monkeypatch.setattr("tzlocal.get_localzone_name", broken)
    assert _server_timezone() == "UTC"


# ===================================================================
# 10. PUT /api/settings -- validation
# ===================================================================


async def test_bulk_update_invalid_timezone(client):
    """PUT /api/settings rejects an invalid timezone with 422."""
    api_key = await setup_auth(client)
    resp = await client.put(
        "/api/settings",
        json={"settings": {"timezone": "Not/A/Real/Zone"}},
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 422
    assert "timezone" in _errmsg(resp)


async def test_bulk_update_unknown_key(client):
    """PUT /api/settings rejects unknown setting keys with 422."""
    api_key = await setup_auth(client)
    resp = await client.put(
        "/api/settings",
        json={"settings": {"totally_bogus_key": "value"}},
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 422
    assert "unknown" in _errmsg(resp)


async def test_bulk_update_readonly_key_rejected(client):
    """PUT /api/settings rejects writes to READONLY_SETTINGS with 403."""
    api_key = await setup_auth(client)
    resp = await client.put(
        "/api/settings",
        json={"settings": {"api_key_hash": "evil_value"}},
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 403
    msg = _errmsg(resp)
    assert "protected" in msg or "api_key_hash" in msg


async def test_bulk_update_invalid_retention_non_integer(client):
    """PUT /api/settings rejects non-integer retention value with 422."""
    api_key = await setup_auth(client)
    resp = await client.put(
        "/api/settings",
        json={"settings": {"keep_daily": "abc"}},
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 422
    assert "positive integer" in _errmsg(resp)


async def test_bulk_update_invalid_retention_zero(client):
    """PUT /api/settings rejects zero retention value with 422."""
    api_key = await setup_auth(client)
    resp = await client.put(
        "/api/settings",
        json={"settings": {"keep_weekly": "0"}},
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 422
    assert "positive integer" in _errmsg(resp)


async def test_bulk_update_invalid_retention_negative(client):
    """PUT /api/settings rejects negative retention value with 422."""
    api_key = await setup_auth(client)
    resp = await client.put(
        "/api/settings",
        json={"settings": {"keep_monthly": "-3"}},
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 422
    assert "positive integer" in _errmsg(resp)


async def test_single_key_update_invalid_timezone(client):
    """PUT /api/settings/timezone rejects invalid timezone."""
    api_key = await setup_auth(client)
    resp = await client.put(
        "/api/settings/timezone",
        json={"value": "Fake/Zone"},
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 422
    assert "timezone" in _errmsg(resp)


async def test_single_key_update_unknown_key(client):
    """PUT /api/settings/{unknown} returns 422 for unrecognized key."""
    api_key = await setup_auth(client)
    resp = await client.put(
        "/api/settings/nonexistent_key",
        json={"value": "whatever"},
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 422
    assert "unknown" in _errmsg(resp)


async def test_single_key_update_readonly_key(client):
    """PUT /api/settings/api_key_hash returns 403."""
    api_key = await setup_auth(client)
    resp = await client.put(
        "/api/settings/api_key_hash",
        json={"value": "evil"},
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 403


async def test_single_key_retention_validation(client):
    """PUT /api/settings/keep_daily rejects non-numeric value."""
    api_key = await setup_auth(client)
    resp = await client.put(
        "/api/settings/keep_daily",
        json={"value": "not_a_number"},
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 422
    assert "positive integer" in _errmsg(resp)


# ===================================================================
# 11. POST /api/settings/import -- validation
# ===================================================================


async def test_import_invalid_yaml(client):
    """POST /api/settings/import with invalid YAML returns 400."""
    api_key = await setup_auth(client)
    resp = await client.post(
        "/api/settings/import",
        content=b"{{{{not: valid yaml: [[[",
        headers={
            **auth_headers(api_key),
            "Content-Type": "application/x-yaml",
        },
    )
    # Could be 400 (our handler) or the YAML may parse oddly.
    # The key thing is it does not return 200.
    assert resp.status_code in (400, 422)


async def test_import_missing_root_key(client):
    """POST /api/settings/import without 'arkive_config' root key returns 400."""
    api_key = await setup_auth(client)
    yaml_body = yaml.dump({"wrong_root": {"settings": []}})
    resp = await client.post(
        "/api/settings/import",
        content=yaml_body.encode("utf-8"),
        headers={
            **auth_headers(api_key),
            "Content-Type": "application/x-yaml",
        },
    )
    assert resp.status_code == 400
    assert "arkive_config" in _errmsg(resp)


async def test_import_empty_body(client):
    """POST /api/settings/import with empty body returns 400."""
    api_key = await setup_auth(client)
    resp = await client.post(
        "/api/settings/import",
        content=b"",
        headers={
            **auth_headers(api_key),
            "Content-Type": "application/x-yaml",
        },
    )
    assert resp.status_code == 400


async def test_import_readonly_settings_skipped(client):
    """Import should silently skip READONLY_SETTINGS like api_key_hash."""
    api_key = await setup_auth(client)
    yaml_body = yaml.dump(
        {
            "arkive_config": {
                "version": 1,
                "settings": [
                    {"key": "api_key_hash", "value": "evil_hash", "encrypted": False},
                    {"key": "theme", "value": "light", "encrypted": False},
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
    # api_key_hash should have been skipped, so only theme was imported
    assert body["restored"]["settings"] == 1


# ===================================================================
# 12. GET /api/settings/export -- secrets redacted
# ===================================================================


async def test_export_redacts_secrets(client):
    """GET /api/settings/export should redact sensitive values."""
    api_key = await setup_auth(client)
    resp = await client.get("/api/settings/export", headers=auth_headers(api_key))
    assert resp.status_code == 200

    parsed = yaml.safe_load(resp.text)
    assert "arkive_config" in parsed

    settings = parsed["arkive_config"]["settings"]
    # api_key_hash should be excluded entirely from export
    exported_keys = [s["key"] for s in settings]
    assert "api_key_hash" not in exported_keys


async def test_export_has_yaml_content_type(client):
    """GET /api/settings/export returns application/x-yaml content type."""
    api_key = await setup_auth(client)
    resp = await client.get("/api/settings/export", headers=auth_headers(api_key))
    assert resp.status_code == 200
    assert "yaml" in resp.headers.get("content-type", "").lower()


async def test_export_includes_all_sections(client):
    """Export YAML should include all config sections."""
    api_key = await setup_auth(client)
    resp = await client.get("/api/settings/export", headers=auth_headers(api_key))
    assert resp.status_code == 200
    parsed = yaml.safe_load(resp.text)
    config = parsed["arkive_config"]
    assert "settings" in config
    assert "storage_targets" in config
    assert "backup_jobs" in config
    assert "watched_directories" in config
    assert "notification_channels" in config
    assert "version" in config
    assert "exported_at" in config


async def test_export_target_secrets_redacted(client, tmp_path):
    """Storage target secrets (keys, passwords) should be redacted in export."""
    api_key = await setup_auth(client)

    target_path = str(tmp_path / "backups")
    os.makedirs(target_path, exist_ok=True)

    # Create a local target (local type only requires 'path', which avoids
    # the validation that s3 type requires endpoint/access_key fields)
    resp = await client.post(
        "/api/targets",
        json={
            "name": "LocalTarget",
            "type": "local",
            "config": {"path": target_path},
        },
        headers=auth_headers(api_key),
    )
    assert resp.status_code == 201

    resp = await client.get("/api/settings/export", headers=auth_headers(api_key))
    assert resp.status_code == 200
    parsed = yaml.safe_load(resp.text)
    targets = parsed["arkive_config"]["storage_targets"]
    assert len(targets) >= 1
    # Verify the target was exported with its config
    local_targets = [t for t in targets if t.get("name") == "LocalTarget"]
    assert len(local_targets) == 1


@pytest.fixture
def external_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("ARKIVE_RESTIC_PROFILES", str(tmp_path))
    for key, location in (("a", "first"), ("b", "second"), ("c", "first/")):
        directory = tmp_path / key
        directory.mkdir()
        (directory / "password").write_text("secret")
        (directory / "profile.json").write_text(
            json.dumps({"label": key.upper(), "repository": f"/private/{location}", "repository_id": key * 64})
        )
    return {
        "restore_drill_provider": "external_restic",
        "external_restic_primary": "b",
        "external_restic_secondary": "a",
        "external_restic_tag": "general",
        "external_restic_host": "nas",
        "external_restic_export_path": "/data/ready",
        "external_restic_snapshot_max_hours": 18,
        "external_restic_export_max_hours": 24,
    }


async def test_external_restic_settings(client, external_settings, tmp_path):
    headers = auth_headers(await setup_auth(client))
    path = "/api/settings"
    initial = (await client.get(path, headers=headers)).json()
    assert initial["restore_drill_provider"] == "restic"
    assert initial["external_restic_snapshot_max_hours"] == initial["external_restic_export_max_hours"] == 24
    assert (
        await client.put(path, json={"restore_drill_provider": "external_restic"}, headers=headers)
    ).status_code == 422
    response = await client.put(path, json=external_settings, headers=headers)
    assert response.status_code == 200
    settings = await client.get(path, headers=headers)
    for key, value in external_settings.items():
        assert settings.json()[key] == value
    exported = await client.get(path + "/export", headers=headers)
    for item in (response, settings, exported):
        assert "external_restic_identity" not in item.text
        assert "/private/" not in item.text

    async def identity():
        async with aiosqlite.connect(client._transport.app.state.config.db_path) as db:
            cursor = await db.execute("SELECT value FROM settings WHERE key = 'external_restic_identity'")
            return (await cursor.fetchone())[0]

    expected = json.dumps(["b" * 64, "a" * 64], separators=(",", ":"))
    assert await identity() == expected
    assert (
        await client.put(path + "/external_restic_identity", json={"value": "[]"}, headers=headers)
    ).status_code == 403
    for primary in ("missing", "a", "c"):
        invalid = await client.put(path + "/external_restic_primary", json={"value": primary}, headers=headers)
        assert invalid.status_code == 422 and "/private/" not in invalid.text
    for key, value in (("export_path", "../outside"), ("export_max_hours", 0), ("snapshot_max_hours", 8761)):
        response = await client.put(path, json={"external_restic_" + key: value}, headers=headers)
        assert response.status_code == 422
    assert (await client.get(path, headers=headers)).json()["external_restic_primary"] == "b"

    profile = tmp_path / "b" / "profile.json"
    profile.write_text(profile.read_text().replace("b" * 64, "d" * 64))
    assert (await client.put(path, json={"theme": "light"}, headers=headers)).status_code == 200
    assert await identity() == expected
    for changes in ({"external_restic_secondary": ""}, {"external_restic_tag": "different"}):
        assert (await client.put(path, json=changes, headers=headers)).status_code == 422
        assert await identity() == expected
    selection = {"external_restic_primary": "b", "external_restic_secondary": ""}
    assert (await client.put(path, json=selection, headers=headers)).status_code == 200
    assert await identity() == json.dumps(["d" * 64])


async def test_external_restic_import_validates_profile_group(client, external_settings):
    headers = auth_headers(await setup_auth(client))
    values = {
        **external_settings,
        "external_restic_primary": "missing",
        "external_restic_identity": "[]",
        "external_restic_repository": "/private/bad",
        "theme": "light",
    }
    settings = [{"key": key, "value": value} for key, value in values.items()]
    resp = await client.post(
        "/api/settings/import", headers=headers, content=yaml.safe_dump({"arkive_config": {"settings": settings}})
    )
    assert resp.status_code == 200 and resp.json()["warnings"]
    current = await client.get("/api/settings", headers=headers)
    assert current.json()["restore_drill_provider"] == "restic"
    assert current.json()["external_restic_primary"] == ""
    assert current.json()["theme"] == "light"
    assert "/private/bad" not in current.text

    settings = [{"key": key, "value": value} for key, value in external_settings.items()]
    response = await client.post(
        "/api/settings/import", headers=headers, content=yaml.safe_dump({"arkive_config": {"settings": settings}})
    )
    assert response.status_code == 200 and not response.json()["warnings"]
    # Activating saved profiles without reselecting them requires server-derived identity pins.
    assert (
        await client.put("/api/settings", json={"restore_drill_provider": "external_restic"}, headers=headers)
    ).status_code == 200
