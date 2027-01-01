"""Release check using only the image's own Restic, rclone and SQLite."""

import asyncio
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite

from app.core.config import ArkiveConfig
from app.core.database import init_db, run_migrations
from app.services.restore_drill import RestoreDrillEngine
from app.services.settings_store import set_setting
from app.services.snapshot_provider import DUMP_MANIFEST_NAME


def fingerprint(base):
    return {
        p.relative_to(base): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).digest())
        for p in base.rglob("*")
        if p.is_file()
    }


async def exercise(root):
    config = ArkiveConfig(config_dir=root)
    await init_db(config.db_path)
    await run_migrations(config.db_path)
    profiles = root / "profiles"
    os.environ.update(ARKIVE_RESTIC_PROFILES=str(profiles), ARKIVE_DRILL_SCRATCH=str(root / "scratch"))
    ready = root / "exports" / "ready"
    run = ready / "sample"
    run.mkdir(parents=True)
    dump = run / "app.sqlite"
    with sqlite3.connect(dump) as db:
        db.execute("CREATE TABLE sample (v TEXT)")
        db.execute("INSERT INTO sample VALUES ('restored')")
    manifest = {
        "version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "dumps": [
            {
                "file": dump.name,
                "container_name": "app",
                "db_type": "sqlite",
                "db_name": "app",
                "kind": "database",
                "integrity": "ok",
                "size_bytes": dump.stat().st_size,
            }
        ],
    }
    (run / DUMP_MANIFEST_NAME).write_text(json.dumps(manifest))
    primary = root / "repositories" / "original"
    mirror = primary.parent / "copy"
    password = secrets.token_hex()

    def restic(*args):
        return subprocess.check_output(
            ["restic", "--no-cache", "-r", str(primary), *args], env=dict(os.environ, RESTIC_PASSWORD=password)
        )

    restic("init")
    repo_id = json.loads(restic("cat", "config"))["id"]
    restic("backup", "--tag", "general", str(ready.parent))
    shutil.rmtree(ready)
    ready.mkdir()
    (ready / "unrelated").touch()
    restic("backup", "--tag", "general-extra", str(ready.parent))
    shutil.rmtree(ready.parent)
    shutil.copytree(primary, mirror)
    before = fingerprint(primary.parent)
    for key, repository in (("first", str(primary)), ("second", "rclone:mirror:copy")):
        folder = profiles / key
        folder.mkdir(parents=True)
        (folder / "profile.json").write_text(json.dumps(dict(label=key, repository=repository, repository_id=repo_id)))
        (folder / "password").write_text(password)
    (profiles / "second/rclone.conf").write_text(f"[mirror]\ntype = alias\nremote = {primary.parent}\n")

    async with aiosqlite.connect(config.db_path) as db:
        for key, value in {
            "restore_drill_provider": "external_restic",
            "external_restic_primary": "first",
            "external_restic_secondary": "second",
            "external_restic_tag": "general",
            "external_restic_identity": json.dumps([repo_id, repo_id], separators=(",", ":")),
            "external_restic_export_path": str(ready),
        }.items():
            await set_setting(db, key, value)

    engine = RestoreDrillEngine(config)
    summary = await engine.run_drill()
    assert summary["status"] == "passed" and summary["databases_passed"] == 2, summary
    (profiles / "first/password").write_text("wrong")
    summary = await engine.run_drill()
    assert summary["status"] == "failed" and summary["databases_passed"] == 1, summary
    assert before == fingerprint(primary.parent)
    assert not list((root / "scratch/arkive-drills").iterdir())
    print("External Restic drill passed, including independent mirror recovery after a primary error.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        asyncio.run(exercise(Path(temp)))
