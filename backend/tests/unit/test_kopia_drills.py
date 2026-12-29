"""Drill through the CLI boundary using deterministic Kopia directory objects."""

import json
from datetime import UTC, datetime, timedelta

import aiosqlite
import pytest

from app.api.status import latest_drill
from app.services import kopia
from app.services.restore_drill import DUMP_MANIFEST_NAME, RestoreDrillEngine
from app.services.settings_store import set_setting
from tests.unit.test_restore_drill import _entry, _make_cfg, _rows, _sqlite_bytes

pytestmark = pytest.mark.asyncio


def stamp(hours=0):
    return (datetime.now(UTC) - timedelta(hours=hours)).isoformat()


@pytest.fixture
async def repo(tmp_path, monkeypatch):
    cfg = await _make_cfg(tmp_path, targets=())
    monkeypatch.setenv("ARKIVE_KOPIA_SCRATCH", str(tmp_path / "scratch"))
    async with aiosqlite.connect(cfg.db_path) as db:
        for key, value in {
            "restore_drill_provider": "kopia",
            "kopia_repository_id": "a" * 64,
            "kopia_source": "me@nas:/data",
            "kopia_export_path": "ready",
            "kopia_snapshot_max_hours": "12",
            "kopia_export_max_hours": "24",
            "restore_drill_max_dump_mb": "1",
        }.items():
            await set_setting(db, key, value)
    data = _sqlite_bytes(tmp_path)
    manifest = {
        "version": 1,
        "generated_at": stamp(2),
        "dumps": [
            _entry("db.sqlite", "app", "sqlite", "db", size=len(data)),
            _entry("big.sql", "sql", "postgres", "big", size=2000000),
        ],
    }
    snap = {
        "source": {"userName": "me", "host": "nas", "path": "/data"},
        "id": "new",
        "rootEntry": {"obj": "k123"},
        "startTime": stamp(1),
        "endTime": stamp(1),
        "stats": {"errorCount": 0},
    }
    objects = {
        "status": {"uniqueIDHex": "a" * 64, "clientOptions": {"readonly": True, "enableActions": False}},
        "snapshots": [snap, dict(snap, id="old", startTime=stamp(3), endTime=stamp(3), rootEntry={"obj": "k456"})],
        "k123/ready": {"entries": [{"type": "d", "name": "newer"}, {"type": "d", "name": "older"}]},
        "manifest": manifest,
        "oldmanifest": dict(manifest, generated_at=stamp(30)),
        "sqlite": data,
    }
    for run, key in [("newer", "manifest"), ("older", "oldmanifest")]:
        objects["k123/ready/" + run] = {
            "entries": [
                {"type": "f", "name": DUMP_MANIFEST_NAME, "size": 500, "obj": key},
                {"type": "f", "name": "db.sqlite", "size": len(data), "obj": "sqlite" if run == "newer" else "wrong"},
                {"type": "f", "name": "big.sql", "size": 2000000, "obj": "oversized"},
            ]
        }

    async def run(self, *args, destination=None, **kwargs):
        if args[:2] == ("repository", "connect"):
            return b""
        key = {"repository": "status", "snapshot": "snapshots"}.get(args[0], args[1])
        obj = objects[key]
        if destination:
            destination.write_bytes(obj)
            return b""
        return json.dumps(obj).encode()

    monkeypatch.setattr(kopia.KopiaProvider, "_run", run)
    return cfg, objects


async def test_selective_recovery_and_source_history(repo):
    cfg, _ = repo
    engine = RestoreDrillEngine(cfg)
    result = await engine.run_drill()
    assert result["databases_passed"] == 1
    (row,) = await _rows(cfg, "SELECT * FROM restore_drills")
    assert (row["provider"], row["snapshot_id"], row["export_run"], row["source"]) == (
        "kopia",
        "new",
        "newer",
        "me@nas:/data",
    )
    assert row["snapshot_at"] and row["export_at"]
    assert not list(kopia.scratch_root().iterdir())
    async with aiosqlite.connect(cfg.db_path) as db:
        assert (await latest_drill(db))["provider"] == "kopia"
        await set_setting(db, "kopia_source", "other@nas:/data")
        assert await latest_drill(db) is None
        await set_setting(db, "restore_drill_provider", "restic")
        assert await latest_drill(db) is None
        assert not await engine._drill_history(("restic", "", "", ""))


@pytest.mark.parametrize(
    "case,reason",
    [
        ("wrong", "identity"),
        ("writable", "read-only"),
        ("actions", "actions"),
        ("stale", "snapshot"),
        ("incomplete", "incomplete"),
        ("errors", "error"),
        ("stale_export", "export"),
        ("missing", "manifest"),
        ("corrupt", "manifest"),
        ("traversal", "manifest"),
        ("short", "manifest"),
        ("source", "source"),
    ],
)
async def test_reject_bad_recovery_point_without_fallback(repo, case, reason):
    cfg, objects = repo
    snap = objects["snapshots"][0]
    if case == "wrong":
        objects["status"]["uniqueIDHex"] = "b" * 64
    elif case == "writable":
        objects["status"]["clientOptions"]["readonly"] = False
    elif case == "actions":
        objects["status"]["clientOptions"]["enableActions"] = True
    elif case == "stale":
        for entry in objects["snapshots"]:
            entry.update(startTime=stamp(16), endTime=stamp(15))
    elif case == "incomplete":
        snap["incomplete"] = "checkpoint"
    elif case == "errors":
        snap["stats"]["errorCount"] = 1
    elif case == "stale_export":
        objects["manifest"]["generated_at"] = stamp(25)
    elif case == "missing":
        objects["k123/ready/newer"]["entries"].pop(0)
    elif case == "corrupt":
        objects["manifest"]["dumps"] = []
    elif case == "traversal":
        objects["manifest"]["dumps"][0]["file"] = "../db.sqlite"
    elif case == "short":
        objects["manifest"]["dumps"][0]["size_bytes"] = 1
    elif case == "source":
        snap["source"]["path"] = "/data2"
    result = await RestoreDrillEngine(cfg).run_drill()
    assert result["status"] == "failed"
    assert reason in result["error_message"].lower()
    assert not list(kopia.scratch_root().iterdir())


async def test_limited_integrity_is_not_a_clean_pass(repo, tmp_path):
    import sqlite3

    cfg, objects = repo
    path = tmp_path / "collation.db"
    with sqlite3.connect(path) as db:
        db.create_collation("custom", lambda a, b: (a > b) - (a < b))
        db.execute("CREATE TABLE items (name TEXT UNIQUE COLLATE custom)")
        db.execute("INSERT INTO items VALUES ('z'), ('a')")
    objects["sqlite"] = path.read_bytes()
    objects["k123/ready/newer"]["entries"][1]["size"] = len(objects["sqlite"])
    objects["manifest"]["dumps"][0]["size_bytes"] = len(objects["sqlite"])
    summary = await RestoreDrillEngine(cfg).run_drill()
    assert summary["status"] == "limited" and summary["databases_passed"] == 0


async def test_interrupted_drill_cleans_connection_and_records_failure(repo, monkeypatch):
    import asyncio

    cfg, _ = repo

    async def interrupt(self, *args):
        (self.scratch / "repository.config").write_text("private")
        raise asyncio.CancelledError

    monkeypatch.setattr(kopia.KopiaProvider, "_run", interrupt)
    with pytest.raises(asyncio.CancelledError):
        await RestoreDrillEngine(cfg).run_drill()
    (row,) = await _rows(cfg, "SELECT * FROM restore_drills")
    assert row["provider"] == "kopia" and row["status"] == "failed"
    assert not list(kopia.scratch_root().iterdir())


async def test_cli_isolated_credentials_and_sanitized_failures(tmp_path, monkeypatch):
    import sys

    binary = tmp_path / "kopia"
    binary.write_text(
        f"#!{sys.executable}\n"
        + """
import os, sys
args = sys.argv
assert os.environ["KOPIA_PASSWORD"] == "temporary-secret"
assert "KOPIA_CONFIG_PATH" not in os.environ
assert "temporary-secret" not in " ".join(args)
assert "--config-file=" + os.path.join(os.getcwd(), "repository.config") in args
assert "--no-persist-credentials" in args
if "connect" in args:
    assert "--readonly" in args and "--no-enable-actions" in args
    assert "--cache-directory=" + os.path.join(os.getcwd(), "cache") in args
    sys.exit(0)
assert "status" in args
print("temporary-secret", file=sys.stderr)
print("temporary-secret")
sys.exit(1)
"""
    )
    binary.chmod(0o700)
    password = tmp_path / "password"
    password.write_text("temporary-secret\n")
    monkeypatch.setenv("ARKIVE_KOPIA_BINARY", str(binary))
    monkeypatch.setenv("ARKIVE_KOPIA_PASSWORD_FILE", str(password))
    monkeypatch.setenv("KOPIA_CONFIG_PATH", "unrelated.config")
    monkeypatch.setenv("KOPIA_PASSWORD", "unrelated")
    settings = kopia.KopiaSettings(
        kopia_repository_id="a" * 64,
        kopia_source="user@nas:/app",
        kopia_export_path=".",
        kopia_snapshot_max_hours=24,
        kopia_export_max_hours=24,
    )
    with pytest.raises(kopia.DrillRepositoryError, match="repository status failed") as failure:
        await kopia.KopiaProvider(settings, tmp_path).select_snapshot()
    assert "temporary-secret" not in str(failure.value)


async def test_implicit_root_path_counts_for_current_history(repo):
    cfg, objects = repo
    async with aiosqlite.connect(cfg.db_path) as db:
        await db.execute("DELETE FROM settings WHERE key='kopia_export_path'")
        await db.commit()
        for key in list(objects):
            if key.startswith("k123/ready"):
                objects[key.replace("k123/ready", "k123")] = objects.pop(key)
        result = await RestoreDrillEngine(cfg).run_drill()
        assert result["status"] == "passed"
        assert (await latest_drill(db))["id"] == result["drill_id"]


async def test_new_snapshot_cannot_change_selected_dump(repo):
    cfg, objects = repo
    provider = kopia.KopiaProvider(
        kopia.KopiaSettings(
            kopia_repository_id="a" * 64,
            kopia_source="me@nas:/data",
            kopia_export_path="ready",
            kopia_snapshot_max_hours=24,
            kopia_export_max_hours=24,
        ),
        cfg.restore_dir,
    )
    snapshot = await provider.select_snapshot()
    objects["snapshots"].append(dict(objects["snapshots"][0], id="later", startTime=stamp(), rootEntry={"obj": "k999"}))
    await provider.list_files(snapshot)
    directory = await provider.restore_files(snapshot, ["db.sqlite"], cfg.restore_dir / "out")
    assert (directory / "db.sqlite").read_bytes() == objects["sqlite"]
    assert snapshot.display_id == "new"
