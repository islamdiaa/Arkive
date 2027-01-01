"""Exercise the real dump pipeline with SQLite files and a Docker test double."""

import gzip
import json
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest
import pytest_asyncio

from app.api.setup_checklist import _first_backup
from app.core.config import ArkiveConfig
from app.core.database import init_db, run_migrations
from app.models.discovery import DiscoveredContainer, DiscoveredDatabase
from app.services.database_export import DatabaseExport
from app.services.database_health import HISTORY_RECORDS, database_health
from app.services.db_dumper import DUMP_MANIFEST_NAME, DBDumper, read_dump_manifest
from app.services.db_exclusions import set_excluded
from app.services.freshness import evaluate_freshness
from app.services.orchestrator import BackupOrchestrator
from tests.conftest import auth_headers, build_test_client, do_setup
from tests.unit.test_dump_formats import _container, _docker, _pg_db, _pg_handler, _set_compression, pg_dump_output


async def test_export_job_crud(tmp_path):
    async with build_test_client(tmp_path) as client:
        headers = auth_headers((await do_setup(client))["api_key"])
        job = {"type": "db_export", "name": "Exports", "schedule": "0 6 * * *"}
        resp = await client.post("/api/jobs", json=job, headers=headers)
        assert resp.status_code == 201
        assert not resp.json()["include_flash"]
        exported = await client.get("/api/settings/export", headers=headers)
        imported = await client.post(
            "/api/settings/import", content=exported.content, headers={**headers, "Content-Type": "application/x-yaml"}
        )
        assert imported.status_code == 200, imported.text
        path = "/api/jobs/" + resp.json()["id"]
        restored = (await client.get(path, headers=headers)).json()
        assert restored["type"] == "db_export" and not restored["include_flash"]
        assert restored["export_path"].endswith(f"/exports/{resp.json()['id']}/ready")
        changed = await client.post(
            "/api/settings/import",
            content=exported.content.replace(b"db_export", b"full"),
            headers={**headers, "Content-Type": "application/x-yaml"},
        )
        assert changed.json()["warnings"]
        assert (await client.get(path, headers=headers)).json()["type"] == "db_export"
        for bad in (
            {"targets": ["t"]},
            {"directories": ["/data"]},
            {"include_databases": False},
            {"include_flash": True},
        ):
            assert (await client.post("/api/jobs", json=job | bad, headers=headers)).status_code == 422
            assert (await client.put(path, json=bad, headers=headers)).status_code == 422
        assert (await client.put(path, json={"schedule": "0 8 * * *"}, headers=headers)).status_code == 200


@pytest.mark.parametrize(
    ("job_id", "title", "body"),
    [
        ("normal", "Backup Failed", "Backup 'Nightly' failed"),
        ("exp", "Database Export Failed", "'Exports' failed"),
    ],
)
async def test_failure_notification(pipeline, monkeypatch, job_id, title, body):
    with sqlite3.connect(pipeline.config.db_path) as db:
        db.execute("INSERT INTO backup_jobs(id,name,type,schedule) VALUES('normal','Nightly','full','0 2 * * *')")
    error = "x" * 220
    monkeypatch.setattr(pipeline, "_check_disk_space_for_backup", AsyncMock(side_effect=RuntimeError(error)))
    assert (await pipeline.run_backup(job_id))["status"] == "failed"
    pipeline.notifier.send.assert_awaited_once_with(
        "backup.failed", title, f"{body}: {error[:200]}", severity="error", job_id=job_id
    )


async def test_delete_export_warns_and_keeps_published_files(pipeline, tmp_path):
    await pipeline.run_backup("exp")
    root = tmp_path / "exports" / "exp"

    def files():
        return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}

    before = files()
    assert any(p.name == DUMP_MANIFEST_NAME for p in before)
    async with build_test_client(tmp_path) as client:
        headers = auth_headers((await do_setup(client))["api_key"])
        response = await client.delete("/api/jobs/exp", headers=headers)
        assert response.status_code == 200
        assert f"Unencrypted dumps remain in {root}/" in response.json()["message"]
        assert (await client.get("/api/jobs/exp", headers=headers)).status_code == 404
    assert files() == before


@pytest_asyncio.fixture
async def pipeline(tmp_path, monkeypatch):
    monkeypatch.setenv("ARKIVE_CONFIG_DIR", str(tmp_path))
    cfg = ArkiveConfig(config_dir=tmp_path)
    cfg.ensure_dirs()
    await init_db(cfg.db_path)
    await run_migrations(cfg.db_path)
    with sqlite3.connect(cfg.db_path) as db:
        db.execute(
            "INSERT INTO backup_jobs(id,name,type,schedule,include_flash) VALUES('exp','Exports','db_export','0 6 * * *',0)"
        )
        db.execute("INSERT INTO settings(key,value) VALUES('min_disk_space_bytes','0')")
    source = tmp_path / "app.db"
    with sqlite3.connect(source) as db:
        db.execute("CREATE TABLE things AS SELECT 42 AS id")
    pg = _container("pg", ["POSTGRES_USER=alice", "POSTGRES_DB=app"], _pg_handler)
    discovery = MagicMock()
    discovery.scan = AsyncMock(
        return_value=[
            DiscoveredContainer(
                name="app",
                image="app",
                status="running",
                databases=[
                    DiscoveredDatabase(container_name="app", db_type="sqlite", db_name="app.db", host_path=str(source))
                ],
            ),
            DiscoveredContainer(name="pg", image="postgres:16", status="running", databases=[_pg_db()]),
        ]
    )
    return BackupOrchestrator(
        discovery,
        DBDumper(_docker(pg), cfg),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(send=AsyncMock()),
        MagicMock(publish=AsyncMock()),
        cfg,
    )


@pytest.mark.parametrize("compression", ["none", "gzip"])
async def test_publish_complete_set(pipeline, tmp_path, compression):
    _set_compression(pipeline.config, compression)
    if compression == "gzip":
        with sqlite3.connect(pipeline.config.db_path) as db:
            db.execute("INSERT INTO storage_targets(id,name,type) VALUES('target','Local','local')")
    result = await pipeline.run_backup("exp", trigger="scheduled")
    assert result["status"] == "success", result
    folder = tmp_path / "exports" / "exp" / "ready" / result["run_id"]
    entries = read_dump_manifest(folder)["dumps"]
    assert len(entries) == 3
    files = {e["db_type"]: folder / e["file"] for e in entries if e["kind"] == "database"}
    with sqlite3.connect(files["sqlite"]) as db:
        assert db.execute("SELECT id FROM things").fetchone() == (42,)
    data = files["postgres"].read_bytes()
    assert (gzip.decompress(data) if compression == "gzip" else data) == pg_dump_output("app")
    assert not pipeline.backup_engine.mock_calls
    assert not pipeline.cloud_manager.mock_calls
    assert not list(pipeline.config.dump_dir.iterdir())
    async with aiosqlite.connect(pipeline.config.db_path) as db:
        db.row_factory = aiosqlite.Row
        rows = await db.execute_fetchall("SELECT host_path FROM job_run_databases")
        assert {row[0] for row in rows} == {str(folder / e["file"]) for e in entries}
        stale = await evaluate_freshness(db, datetime.now(UTC) + timedelta(days=3))
        assert stale["stale_jobs"][0]["job_type"] == "db_export"
        assert not (await _first_backup(db))["done"]
        assert (await evaluate_freshness(db))["jobs"][0]["last_good_at"]
        assert not await db.execute_fetchall("SELECT * FROM job_run_targets")


async def test_failed_export_keeps_last_two(pipeline, tmp_path):
    ready = tmp_path / "exports" / "exp" / "ready"
    runs = [await pipeline.run_backup("exp") for _ in range(3)]
    assert {p.name for p in ready.iterdir()} == {r["run_id"] for r in runs[-2:]}
    pipeline.discovery.scan.return_value.pop()
    assert (await pipeline.run_backup("exp"))["status"] == "partial"
    (tmp_path / "app.db").unlink()
    assert (await pipeline.run_backup("exp"))["status"] == "failed"
    assert {p.name for p in ready.iterdir()} == {r["run_id"] for r in runs[-2:]}


async def test_interrupted_prune_leaves_only_complete_sets_and_retries_at_start(pipeline, tmp_path, monkeypatch):
    ready = tmp_path / "exports/exp/ready"
    oldest = ready / (await pipeline.run_backup("exp"))["run_id"]
    newest = ready / (await pipeline.run_backup("exp"))["run_id"]
    interrupted = []
    remove = shutil.rmtree

    def interrupt(folder, *args, **kwargs):
        if Path(folder).name == oldest.name:
            (folder / DUMP_MANIFEST_NAME).unlink()
            interrupted.append(folder)
            raise OSError("interrupted after removing the manifest")
        return remove(folder, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "rmtree", interrupt)
        published = await pipeline.run_backup("exp")
    assert published["status"] == "success"
    assert len(interrupted) == 1 and interrupted[0].exists()
    expected = {newest, ready / published["run_id"]}
    assert set(ready.iterdir()) == expected
    assert all(read_dump_manifest(folder)["dumps"] for folder in expected)

    # Even a run which never publishes must finish the previous cleanup.
    pg = pipeline.discovery.scan.return_value.pop()
    assert (await pipeline.run_backup("exp"))["status"] == "partial"
    assert not interrupted[0].exists()
    assert set(ready.iterdir()) == expected
    pipeline.discovery.scan.return_value.append(pg)
    for _ in range(3):
        assert (await pipeline.run_backup("exp"))["status"] == "success"
        assert len(list(ready.iterdir())) == 2


@pytest.mark.parametrize("restart", [False, True])
def test_interrupted_staging_cleanup_keeps_marker_until_last(tmp_path, monkeypatch, restart):
    export = DatabaseExport(tmp_path, "exp", "00000001")
    export.prepare()
    staging = export.staging
    marker = staging / ".arkive-export"
    (staging / "unfinished").mkdir()

    def interrupt(folder):
        # A recursive delete of staging may visit its marker first.
        if folder == staging:
            marker.unlink()
        raise OSError("interrupted during cleanup")

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "rmtree", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            if restart:
                DatabaseExport(tmp_path, "exp", "00000002").prepare()
            else:
                export.discard()
    assert marker.is_file()
    DatabaseExport(tmp_path, "exp", "00000003").prepare()
    assert list(staging.iterdir()) == [marker]


def test_empty_staging_after_marker_removal_can_be_reused(tmp_path):
    export = DatabaseExport(tmp_path, "exp", "00000001")
    export.staging.mkdir(parents=True)
    export.prepare()
    assert (export.staging / ".arkive-export").is_file()


@pytest.mark.parametrize("name", [".staging", ".pruning"])
def test_cleanup_refuses_unowned_files_and_linked_markers(tmp_path, name):
    export = DatabaseExport(tmp_path, "exp", "00000001")
    folder = tmp_path / "exports/exp" / name
    folder.mkdir(parents=True)
    keep = folder / "keep"
    keep.write_text("unrelated")
    with pytest.raises(ValueError):
        export.prepare()
    (folder / ".arkive-export").symlink_to(keep)
    with pytest.raises(ValueError):
        export.prepare()
    assert keep.read_text() == "unrelated"


async def test_failed_publication_rename_leaves_recoverable_staging(pipeline, tmp_path, monkeypatch):
    staging = tmp_path / "exports/exp/.staging"
    rename = Path.rename

    def fail_rename(path, target):
        if path == staging:
            assert (staging / ".arkive-export").is_file()
            raise OSError("publication interrupted")
        return rename(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", fail_rename)
        result = await pipeline.run_backup("exp")
        assert result["status"] == "failed" and "publication interrupted" in result["error"]
    assert (await pipeline.run_backup("exp"))["status"] == "success"


async def test_missing_database_expires_from_last_publication(pipeline, tmp_path, monkeypatch):
    ready = tmp_path / "exports/exp/ready"
    first = await pipeline.run_backup("exp")
    published = ready / first["run_id"]
    timestamp = datetime.fromisoformat(read_dump_manifest(published)["generated_at"])
    clock = MagicMock()
    monkeypatch.setattr("app.services.orchestrator.datetime", clock)
    pipeline.discovery.scan.return_value.pop()
    for days in (1, 29, 30):
        clock.now.return_value = timestamp + timedelta(days=days)
        assert (await pipeline.run_backup("exp"))["status"] == "partial"
        assert list(ready.iterdir()) == [published]
    clock.now.return_value += timedelta(seconds=1)
    remaining = pipeline.discovery.scan.return_value
    pipeline.discovery.scan.return_value = []
    assert (await pipeline.run_backup("exp"))["status"] == "failed"
    pipeline.discovery.scan.return_value = remaining
    with monkeypatch.context() as patch:
        patch.setattr(DBDumper, "_update_manifest", AsyncMock())
        assert (await pipeline.run_backup("exp"))["status"] == "failed"
    assert list(ready.iterdir()) == [published]
    result = await pipeline.run_backup("exp")
    assert result["status"] == "success"
    assert set(ready.iterdir()) == {published, ready / result["run_id"]}
    assert [d["db_type"] for d in read_dump_manifest(ready / result["run_id"])["dumps"]] == ["sqlite"]


async def test_partial_retries_cannot_displace_the_published_size_baseline(pipeline, tmp_path):
    with sqlite3.connect(tmp_path / "app.db", isolation_level=None) as source:
        source.execute("CREATE TABLE padding AS SELECT zeroblob(6100000) AS data")
        for _ in range(4):
            assert (await pipeline.run_backup("exp"))["status"] == "success"
        pg = pipeline.discovery.scan.return_value.pop()
        for _ in range(HISTORY_RECORDS):
            assert (await pipeline.run_backup("exp"))["status"] == "partial"
        source.execute("DROP TABLE padding")
        source.execute("VACUUM")
    pipeline.discovery.scan.return_value.append(pg)
    assert (await pipeline.run_backup("exp"))["status"] == "partial"


async def test_invalid_previous_entry_cannot_hide_missing_database(pipeline, tmp_path):
    ready = tmp_path / "exports/exp/ready"
    published = ready / (await pipeline.run_backup("exp"))["run_id"]
    manifest = read_dump_manifest(published)
    for entry in manifest["dumps"]:
        if entry["db_type"] == "postgres":
            del entry["file"]
    (published / DUMP_MANIFEST_NAME).write_text(json.dumps(manifest))
    pipeline.discovery.scan.return_value.pop()
    assert (await pipeline.run_backup("exp"))["status"] == "partial"
    assert list(ready.iterdir()) == [published]


async def test_future_manifest_blocks_publication_and_pruning(pipeline, tmp_path):
    ready = tmp_path / "exports/exp/ready"
    first = ready / (await pipeline.run_backup("exp"))["run_id"]
    second = ready / (await pipeline.run_backup("exp"))["run_id"]
    manifest = read_dump_manifest(first)
    manifest["generated_at"] = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    (first / DUMP_MANIFEST_NAME).write_text(json.dumps(manifest))
    assert (await pipeline.run_backup("exp"))["status"] == "partial"
    assert set(ready.iterdir()) == {first, second}


async def test_touching_an_older_set_cannot_expire_a_recent_database(pipeline, tmp_path):
    ready = tmp_path / "exports/exp/ready"
    first = ready / (await pipeline.run_backup("exp"))["run_id"]
    second = ready / (await pipeline.run_backup("exp"))["run_id"]
    manifest = read_dump_manifest(first)
    manifest["generated_at"] = (datetime.now(UTC) - timedelta(days=31)).isoformat()
    (first / DUMP_MANIFEST_NAME).write_text(json.dumps(manifest))
    first.touch()
    pipeline.discovery.scan.return_value.pop()
    assert (await pipeline.run_backup("exp"))["status"] == "partial"
    assert set(ready.iterdir()) == {first, second}


@pytest.mark.parametrize("missing", [True, False])
async def test_bad_previous_manifest_cannot_expire_missing_database(pipeline, tmp_path, missing):
    result = await pipeline.run_backup("exp")
    ready = tmp_path / "exports/exp/ready"
    published = ready / result["run_id"]
    pipeline.discovery.scan.return_value.pop()
    if missing:
        (published / DUMP_MANIFEST_NAME).unlink()
    else:
        (published / DUMP_MANIFEST_NAME).write_text(json.dumps({"dumps": [], "generated_at": "bad"}))
    blocked = await pipeline.run_backup("exp")
    assert blocked["status"] == "partial"
    with sqlite3.connect(pipeline.config.db_path) as db:
        message = db.execute("SELECT error_message FROM job_runs WHERE id = ?", (blocked["run_id"],)).fetchone()[0]
    assert "Cannot verify previous export manifest" in message and published.name in message
    assert list(ready.iterdir()) == [published]


async def test_explicit_exclusion_does_not_wait_for_loss_window(pipeline):
    assert (await pipeline.run_backup("exp"))["status"] == "success"
    async with aiosqlite.connect(pipeline.config.db_path) as db:
        await set_excluded(db, _pg_db().model_dump(), True)
    assert (await pipeline.run_backup("exp"))["status"] == "success"


async def test_export_only_shrink_can_be_accepted(pipeline, tmp_path):
    async with build_test_client(tmp_path) as client:
        headers = auth_headers((await do_setup(client))["api_key"])
        with sqlite3.connect(tmp_path / "app.db", isolation_level=None) as source:
            source.execute("CREATE TABLE padding AS SELECT zeroblob(6100000) AS data")
            for _ in range(4):
                assert (await pipeline.run_backup("exp"))["status"] == "success"
            ready = tmp_path / "exports/exp/ready"
            published = set(ready.iterdir())
            source.execute("DROP TABLE padding")
            source.execute("VACUUM")

        for _ in range(3):
            assert (await pipeline.run_backup("exp"))["status"] == "partial"
            assert set(ready.iterdir()) == published

        async def health():
            response = await client.get("/api/databases/health", headers=headers)
            return next(item for item in response.json()["items"] if item["db_type"] == "sqlite")

        item = await health()
        assert item["shrunk"] and item["trend"][-1]["shrunk"]
        assert item["size_change_percent"] is None
        assert item["size_bytes"] == (tmp_path / "app.db").stat().st_size
        assert item["restorable_as_of"] is None
        response = await client.post("/api/databases/health/accept-size", json={"key": item["key"]}, headers=headers)
        assert response.status_code == 200
        assert response.json()["accepted_from"] == item["last_success_at"]
        assert not (await health())["shrunk"]
        assert (await pipeline.run_backup("exp"))["status"] == "success"
        assert (await health())["status"] == "ok"
        assert len(list(ready.iterdir())) == 2


async def test_later_upload_does_not_make_export_restorable(pipeline):
    assert (await pipeline.run_backup("exp"))["status"] == "success"
    async with aiosqlite.connect(pipeline.config.db_path) as db:
        db.row_factory = aiosqlite.Row
        await db.executescript("""
            INSERT INTO storage_targets(id,name,type) VALUES('target','Local','local');
            INSERT INTO backup_jobs(id,name,type,schedule) VALUES('flash','Flash','flash','0 6 * * *');
            INSERT INTO job_runs(id,job_id,status,trigger,completed_at) VALUES('other','flash','success','manual','2099-01-01T00:00:00Z');
            INSERT INTO job_run_targets(run_id,target_id,status,snapshot_id) VALUES('other','target','success','snapshot');
        """)
        health = await database_health(db)
        assert len(health["items"]) == 2
        assert all(item["status"] == "ok" and item["size_bytes"] for item in health["items"])
        assert all(item["restorable_as_of"] is None for item in health["items"])


async def test_missing_manifest_never_published(pipeline, tmp_path, monkeypatch):
    monkeypatch.setattr(DBDumper, "_update_manifest", AsyncMock())
    assert (await pipeline.run_backup("exp"))["status"] == "failed"
    assert not list((tmp_path / "exports/exp/ready").iterdir())
    with sqlite3.connect(pipeline.config.db_path) as db:
        assert not db.execute("SELECT 1 FROM job_run_databases WHERE host_path IS NOT NULL").fetchone()


async def test_cancel_during_dump_discards_staging(pipeline, tmp_path, monkeypatch):
    dump_all = DBDumper.dump_all

    async def cancelled(*args):
        results = await dump_all(*args)
        await pipeline.cancel()
        return results

    monkeypatch.setattr(DBDumper, "dump_all", cancelled)
    assert (await pipeline.run_backup("exp"))["status"] == "cancelled"
    assert not (tmp_path / "exports/exp/.staging").exists()
    assert not list((tmp_path / "exports/exp/ready").iterdir())
