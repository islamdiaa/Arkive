"""
Extended integration tests for the /api/status endpoint.

Tests:
- Response includes `next_backup` field
- `next_backup` is None when no scheduler or no jobs
- `next_backup` returns an ISO string when scheduler has jobs
"""

from unittest.mock import MagicMock

import aiosqlite
import pytest

from tests.conftest import auth_headers, do_setup

pytestmark = pytest.mark.asyncio


async def test_status_includes_next_backup_field(client):
    """GET /api/status always includes `next_backup` key in response."""
    resp = await client.get("/api/status")
    assert resp.status_code == 200
    body = resp.json()
    assert "next_backup" in body


async def test_next_backup_is_none_when_no_scheduler(client):
    """next_backup is None when app.state.scheduler is None (test default)."""
    # The conftest fixture sets scheduler = None
    resp = await client.get("/api/status")
    assert resp.status_code == 200
    assert resp.json()["next_backup"] is None


async def test_next_backup_is_none_when_no_jobs(client):
    """next_backup is None when scheduler exists but has no jobs."""
    mock_scheduler = MagicMock()
    mock_scheduler.get_all_next_runs.return_value = {}

    # Inject the mock scheduler into app state
    transport = client._transport
    app = transport.app
    app.state.scheduler = mock_scheduler

    try:
        resp = await client.get("/api/status")
        assert resp.status_code == 200
        assert resp.json()["next_backup"] is None
    finally:
        app.state.scheduler = None


async def test_next_backup_returns_soonest_iso_string(client):
    """next_backup returns the soonest ISO timestamp when scheduler has jobs."""
    mock_scheduler = MagicMock()
    mock_scheduler.get_all_next_runs.return_value = {
        "job1": "2026-03-02T06:00:00",
        "job2": "2026-03-01T18:00:00",  # soonest
        "job3": "2026-03-03T07:00:00",
    }

    transport = client._transport
    app = transport.app
    app.state.scheduler = mock_scheduler

    try:
        resp = await client.get("/api/status")
        assert resp.status_code == 200
        body = resp.json()
        assert body["next_backup"] == "2026-03-01T18:00:00"
    finally:
        app.state.scheduler = None


async def test_next_backup_handles_scheduler_exception(client):
    """next_backup is None if scheduler.get_all_next_runs() raises."""
    mock_scheduler = MagicMock()
    mock_scheduler.get_all_next_runs.side_effect = RuntimeError("scheduler error")

    transport = client._transport
    app = transport.app
    app.state.scheduler = mock_scheduler

    try:
        resp = await client.get("/api/status")
        assert resp.status_code == 200
        assert resp.json()["next_backup"] is None
    finally:
        app.state.scheduler = None


async def test_status_platform_falls_back_to_live_runtime_when_setting_missing(client):
    """Status should report live runtime platform even if settings.platform is absent."""
    transport = client._transport
    app = transport.app

    async with aiosqlite.connect(app.state.config.db_path) as db:
        await db.execute("DELETE FROM settings WHERE key = 'platform'")
        await db.commit()

    resp = await client.get("/api/status")
    assert resp.status_code == 200
    expected_platform = app.state.platform if isinstance(app.state.platform, str) else app.state.platform.value
    assert resp.json()["platform"] == expected_platform


async def test_status_marks_unraid_migration_ready_when_appdata_and_flash_are_covered(client):
    """Coverage should become migration-ready when Unraid appdata and flash are protected."""
    import aiosqlite

    setup_data = await do_setup(client, directories=["/mnt/user/appdata"])
    transport = client._transport
    app = transport.app
    app.state.platform = "unraid"

    async with aiosqlite.connect(app.state.config.db_path) as db:
        # Coverage now requires a successful backup after the watched directory
        # configuration exists, so pin the directory timestamp before the fake run.
        await db.execute(
            "UPDATE watched_directories SET created_at = ? WHERE path = ?",
            ("2026-03-08T00:00:00Z", "/mnt/user/appdata"),
        )
        await db.execute(
            """INSERT INTO backup_jobs
               (id, name, type, schedule, enabled, targets, directories, exclude_patterns,
                include_databases, include_flash, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "flash-job",
                "Flash Backup",
                "flash",
                "0 0 * * *",
                1,
                "[]",
                "[]",
                "[]",
                0,
                1,
                "2026-03-08T00:00:00Z",
                "2026-03-08T00:00:00Z",
            ),
        )
        await db.execute(
            """INSERT INTO job_runs
               (id, job_id, status, trigger, started_at, completed_at, flash_backed_up, flash_size_bytes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "flash-run",
                "flash-job",
                "success",
                "manual",
                "2026-03-08T00:00:00Z",
                "2026-03-08T00:02:00Z",
                1,
                1234,
            ),
        )
        await db.execute(
            """INSERT INTO backup_jobs
               (id, name, type, schedule, enabled, targets, directories, exclude_patterns,
                include_databases, include_flash, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "dir-job",
                "Cloud Sync",
                "full",
                "0 1 * * *",
                1,
                "[]",
                "[]",
                "[]",
                0,
                0,
                "2026-03-08T00:00:00Z",
                "2026-03-08T00:00:00Z",
            ),
        )
        await db.execute(
            """INSERT INTO job_runs
               (id, job_id, status, trigger, started_at, completed_at, total_size_bytes)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                "dir-run",
                "dir-job",
                "success",
                "manual",
                "2026-03-12T00:00:00Z",
                "2026-03-12T00:03:00Z",
                1024,
            ),
        )
        await db.commit()

    resp = await client.get("/api/status", headers=auth_headers(setup_data["api_key"]))
    assert resp.status_code == 200
    coverage = resp.json()["coverage"]
    assert coverage["appdata_protected"] is True
    assert coverage["flash_protected"] is True
    assert coverage["migration_ready"] is True
    assert coverage["warnings"] == []

    # Another watched directory's exclusions keep appdata out of every backup.
    async with aiosqlite.connect(app.state.config.db_path) as db:
        await db.execute(
            """INSERT INTO watched_directories (id, path, label, exclude_patterns, enabled, created_at)
               VALUES ('parent', '/mnt/user', 'Shares', '["appdata/"]', 1, '2026-03-01T00:00:00Z')"""
        )
        await db.commit()
    resp = await client.get("/api/status", headers=auth_headers(setup_data["api_key"]))
    coverage = resp.json()["coverage"]
    assert coverage["appdata_protected"] is False
    assert coverage["migration_ready"] is False
    assert coverage["protected_directories"] == ["/mnt/user"]
    assert coverage["warnings"] == [
        "/mnt/user/appdata is not backed up: another watched directory's exclusions cover it."
    ]


async def test_unchecked_target_does_not_degrade_status():
    """A target waiting for its first health check is not counted as unhealthy."""
    from app.api.status import _targets_degrade_status

    assert _targets_degrade_status(total=1, healthy=0, unchecked=1) is False
    assert _targets_degrade_status(total=2, healthy=1, unchecked=1) is False
    assert _targets_degrade_status(total=0, healthy=0, unchecked=0) is False
    # A failed check sets "error": that target is neither healthy nor unchecked.
    assert _targets_degrade_status(total=1, healthy=0, unchecked=0) is True
    assert _targets_degrade_status(total=3, healthy=1, unchecked=1) is True


async def test_status_with_a_new_target_matches_status_with_a_healthy_one(client):
    """Right after setup the target is `unknown`; that must read like a healthy one, and `error` must not."""
    await do_setup(client, storage={"type": "local", "name": "Local", "path": "/tmp/arkive-status-test-repo"})
    db_path = client._transport.app.state.config.db_path

    async def status_with(target_status: str) -> str:
        async with aiosqlite.connect(db_path) as db:
            await db.execute("UPDATE storage_targets SET status = ?", (target_status,))
            await db.commit()
            cursor = await db.execute("SELECT COUNT(*) FROM storage_targets")
            assert (await cursor.fetchone())[0] == 1
        resp = await client.get("/api/status")
        assert resp.status_code == 200
        return resp.json()["status"]

    healthy = await status_with("online")
    assert await status_with("unknown") == healthy
    if healthy == "ok":
        assert await status_with("error") == "degraded"
