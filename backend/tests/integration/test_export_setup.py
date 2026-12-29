"""First-run setup for installations using an external backup tool."""

import sqlite3
from unittest.mock import AsyncMock

import pytest

from tests.conftest import auth_headers, do_setup


async def test_export_only_setup(client, tmp_path, monkeypatch):
    monkeypatch.setattr("app.api.auth._default_setup_directories", lambda _: pytest.fail("unexpected scan"))
    scheduler = AsyncMock()
    client._transport.app.state.scheduler = scheduler
    result = await do_setup(client, export_only=True, run_first_backup=True, keep_session=True)
    assert result["jobs_created"] == 1
    assert result["target_created"] is False and not result["target_errors"]
    assert result["first_backup_triggered"]
    jobs = (await client.get("/api/jobs")).json()["items"]
    (job,) = jobs
    assert job["type"] == "db_export" and job["enabled"]
    assert not job["include_flash"] and not job["directories"] and not job["targets"]
    assert job["schedule"] == "0 6,18 * * *"
    scheduler.reschedule_job.assert_awaited_once_with(job["id"], job["schedule"])
    scheduler.trigger_job.assert_awaited_once_with(job["id"])
    with sqlite3.connect(tmp_path / "arkive.db") as db:
        assert not db.execute("SELECT 1 FROM storage_targets").fetchone()
        assert not db.execute("SELECT 1 FROM watched_directories").fetchone()


async def test_export_setup_can_add_regular_backups_later(client, tmp_path):
    result = await do_setup(client, export_only=True, db_dump_schedule="0 1 * * *")
    headers = auth_headers(result["api_key"])
    target = await client.post(
        "/api/targets",
        json={"name": "Local", "type": "local", "config": {"path": str(tmp_path)}},
        headers=headers,
    )
    assert target.status_code == 201
    job = {"type": "full", "name": "Full", "schedule": "0 3 * * *", "targets": [target.json()["id"]]}
    assert (await client.post("/api/jobs", json=job, headers=headers)).status_code == 201
    jobs = (await client.get("/api/jobs", headers=headers)).json()["items"]
    assert {j["type"]: j["schedule"] for j in jobs} == {"db_export": "0 1 * * *", "full": "0 3 * * *"}


@pytest.mark.parametrize(
    "extra", [{"storage": {"type": "local"}}, {"directories": ["/data"]}, {"db_dump_schedule": "bad"}]
)
async def test_invalid_export_setup_can_retry(client, extra):
    body = {"encryption_password": "test-password", "export_only": True, **extra}
    response = await client.post("/api/auth/setup", json=body)
    assert response.status_code == 422
    assert (await do_setup(client, export_only=True))["jobs_created"] == 1
