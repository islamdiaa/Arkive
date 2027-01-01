"""One claim covers both copies, even if either copy is unavailable."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiosqlite
import pytest

from app.api.status import latest_drill
from app.services import restore_drill as rd
from app.services.settings_store import set_setting
from tests.unit.test_restore_drill import _entry, _make_cfg, _rows, _sqlite_bytes

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def batch(tmp_path, monkeypatch):
    cfg = await _make_cfg(tmp_path, targets=())
    monkeypatch.setenv("ARKIVE_DRILL_SCRATCH", str(tmp_path / "scratch"))
    async with aiosqlite.connect(cfg.db_path) as db:
        for key, value in {
            "restore_drill_provider": "external_restic",
            "external_restic_primary": "one",
            "external_restic_secondary": "two",
            "external_restic_identity": json.dumps(["a" * 64] * 2, separators=(",", ":")),
            "external_restic_tag": "general",
            "external_restic_host": "",
            "external_restic_export_path": "/data/ready",
            "restore_drill_max_databases": "1",
        }.items():
            await set_setting(db, key, value)
    data = _sqlite_bytes(tmp_path)
    state = SimpleNamespace(
        reads=[],
        fail="",
        events=[],
        runs=["v1", "v1"],
        digests=["abc", "abc"],
        dumps=[_entry(f"{n}.db", n, "sqlite", n, size=len(data)) for n in ("a", "b")],
    )

    class Reader(rd.ExternalResticProvider):
        snapshot_id = snapshot_at = export_run = export_at = manifest_digest = None
        repository_verified = False

        def __init__(self, settings, profile, scratch):
            self.key = profile.key
            self.scratch = scratch

        async def select_snapshot(self):
            state.events.append(self.key)
            assert not (self.scratch / "leftover").exists()
            (self.scratch / "leftover").touch()
            if self.key == state.fail:
                raise rd.DrillRepositoryError("repository unavailable")
            n = ("one", "two").index(self.key)
            self.snapshot_id = self.key
            self.repository_verified = True
            self.export_run, self.manifest_digest = state.runs[n], state.digests[n]
            return rd.DrillSnapshot(self.key, self.key)

        async def list_files(self, snapshot):
            files = {d["file"]: {"size": d["size_bytes"]} for d in state.dumps}
            return {rd.DUMP_MANIFEST_NAME: {}, **files}

        async def read_manifest(self, snapshot, scratch):
            return {"dumps": state.dumps}

        async def restore_files(self, snapshot, names, directory):
            state.reads.append((self.key, names))
            directory.mkdir(parents=True)
            for filename in names:
                (directory / filename).write_bytes(data)
            return directory

    def profile(key):
        return SimpleNamespace(key=key, label=key.upper(), repository_id="a" * 64, repository="/" + key)

    monkeypatch.setattr(rd, "ExternalResticProvider", Reader)
    monkeypatch.setattr(rd, "load_profile", profile)
    engine = rd.RestoreDrillEngine(cfg)
    engine.min_free_bytes = 0
    return engine, state, Reader


@pytest.mark.parametrize("failed", ["one", "two"])
async def test_failure_on_either_copy_cannot_be_hidden_by_other(batch, failed):
    engine, state, _ = batch
    state.fail = failed
    summary = await engine.run_drill()
    assert summary["status"] == "failed"
    assert state.events == ["one", "two"]
    (row,) = await _rows(engine.config, "SELECT * FROM restore_drills")
    assert {r["location_key"]: r["status"] for r in json.loads(row["locations"])} == {
        key: "failed" if key == failed else "passed" for key in ("one", "two")
    }
    assert row["databases_passed"] == 1


async def test_identical_exports_repeat_sample_and_rotate_together(batch):
    engine, state, _ = batch
    for _ in range(2):
        assert (await engine.run_drill())["status"] == "passed"
    assert state.reads == [("one", ["a.db"]), ("two", ["a.db"]), ("one", ["b.db"]), ("two", ["b.db"])]
    async with aiosqlite.connect(engine.config.db_path) as db:
        assert (await latest_drill(db))["status"] == "passed"
        await set_setting(db, "external_restic_secondary", "three")
        assert await latest_drill(db) is None


@pytest.mark.parametrize("block", ["host bind mount", "roles dump exceeds"])
async def test_blocked_sql_leaves_the_only_slot_for_sqlite(batch, monkeypatch, block):
    engine, state, _ = batch
    state.dumps[0] = _entry("a.sql", "a", "postgres", "a")
    host = AsyncMock(return_value=None)
    monkeypatch.setattr(engine, "_resolve_host_restore_dir", host)
    if block == "roles dump exceeds":
        host.return_value = "/scratch"
        state.dumps.append(_entry("roles.sql", "a", "postgres", "", kind="globals", size=2049 * rd.MIB))

    summary = await engine.run_drill()
    assert summary["status"] == "passed" and summary["databases_passed"] == 2
    assert state.reads == [("one", ["b.db"]), ("two", ["b.db"])]
    (row,) = await _rows(engine.config, "SELECT locations FROM restore_drills")
    for location in json.loads(row["locations"]):
        (sql,) = [r for r in location["results"] if r["dump_file"] == "a.sql"]
        assert sql["status"] == "skipped" and block in sql["detail"]

    # When SQL becomes eligible its earlier skip must not count as a test.
    host.return_value = "/scratch"
    state.dumps = state.dumps[:2]
    monkeypatch.setattr(engine, "_drill_sql_blocking", lambda *args: ("passed", "loaded"))
    assert (await engine.run_drill())["status"] == "passed"
    assert state.reads[-2:] == [("one", ["a.sql"]), ("two", ["a.sql"])]


async def test_all_sql_blocked_skips_both_copies(batch, monkeypatch):
    engine, state, _ = batch
    state.dumps = [_entry("a.sql", "a", "postgres", "a")]
    monkeypatch.setattr(engine, "_resolve_host_restore_dir", AsyncMock(return_value=None))
    assert (await engine.run_drill())["status"] == "skipped"
    assert state.events == ["one", "two"] and not state.reads


async def test_matching_mirror_cannot_substitute_sqlite_when_sql_becomes_blocked(batch, monkeypatch):
    engine, state, _ = batch
    state.dumps[0] = _entry("a.sql", "a", "postgres", "a")
    monkeypatch.setattr(engine, "_resolve_host_restore_dir", AsyncMock(side_effect=["/scratch", None]))
    monkeypatch.setattr(engine, "_drill_sql_blocking", lambda *args: ("passed", "loaded"))
    assert (await engine.run_drill())["status"] == "limited"
    assert state.reads == [("one", ["a.sql"])]


@pytest.mark.parametrize("attribute", ["runs", "digests"])
async def test_different_export_or_manifest_limits_evidence(batch, attribute):
    engine, state, _ = batch
    getattr(state, attribute)[1] = "different"
    summary = await engine.run_drill()
    assert summary["status"] == "limited"
    assert summary["databases_passed"] == 2


async def test_cancellation_stops_second_copy_and_releases_claim(batch, monkeypatch):
    engine, state, reader = batch

    async def cancel(self):
        assert engine.is_running()
        with pytest.raises(rd.DrillAlreadyRunningError):
            await engine.start_drill()
        raise asyncio.CancelledError

    monkeypatch.setattr(reader, "select_snapshot", cancel)
    with pytest.raises(asyncio.CancelledError):
        await engine.run_drill()
    assert not engine.is_running()
    (row,) = await _rows(engine.config, "SELECT * FROM restore_drills")
    assert row["status"] == "failed"
    assert [r["status"] for r in json.loads(row["locations"])] == ["failed", "unattempted"]
    assert not list(rd.scratch_root().iterdir())


@pytest.mark.parametrize("failed", ["one", "two"])
async def test_database_failure_identifies_the_right_copy_and_is_retested(batch, monkeypatch, failed):
    from app.services.database_health import _drill_results, _last_drill

    engine, state, reader = batch
    restore = reader.restore_files

    async def broken(self, snapshot, names, directory):
        await restore(self, snapshot, names, directory)
        if self.key == failed:
            (directory / names[0]).write_bytes(b"broken")
        return directory

    monkeypatch.setattr(reader, "restore_files", broken)
    assert (await engine.run_drill())["status"] == "failed"
    async with aiosqlite.connect(engine.config.db_path) as db:
        drill = _last_drill(await _drill_results(db, limit=1))
        assert drill["status"] == "failed"
        assert drill["snapshot_id"] == failed
        assert "not a valid SQLite database" in drill["detail"]
    monkeypatch.setattr(reader, "restore_files", restore)
    assert (await engine.run_drill())["status"] == "passed"
    assert state.reads[-2:] == [("one", ["a.db"]), ("two", ["a.db"])]


async def test_cleanup_error_stops_mirror(batch, monkeypatch):
    engine, state, _ = batch
    cleanup = rd.shutil.rmtree

    def reject(path, *args, **kwargs):
        if path.name.startswith("drill-"):
            raise OSError("cleanup failed")
        cleanup(path, *args, **kwargs)

    monkeypatch.setattr(rd.shutil, "rmtree", reject)
    assert (await engine.run_drill())["status"] == "failed"
    assert state.events == ["one"]


async def test_skip_after_pass_no_longer_completes_external_checklist(batch):
    from app.api.setup_checklist import DONE, _restore_test

    engine, _, _ = batch
    assert (await engine.run_drill())["status"] == "passed"
    engine.min_free_bytes = 10**18
    assert (await engine.run_drill())["status"] == "skipped"
    async with aiosqlite.connect(engine.config.db_path) as db:
        assert (await _restore_test(db))["state"] != DONE


async def test_three_skips_on_one_copy_alert_even_when_the_other_passes(batch, monkeypatch):
    from unittest.mock import MagicMock

    from app.services.scheduler import ArkiveScheduler

    engine, _, reader = batch
    notifier = MagicMock()
    notifier.send = AsyncMock()
    scheduler = ArkiveScheduler(orchestrator=MagicMock(), config=engine.config, notifier=notifier)
    restore = reader.restore_files

    async def skip(self, *args):
        if self.key == "two":
            raise rd.DrillSkip("insufficient disk space")
        return await restore(self, *args)

    monkeypatch.setattr(reader, "restore_files", skip)
    for _ in range(3):
        assert (await engine.run_drill())["status"] == "limited"
    await scheduler._alert_on_untested_drills()
    notifier.send.assert_awaited_once()
    assert "two" in notifier.send.await_args.args[2]


async def test_restart_retains_finished_copy_and_marks_interrupted_copy(batch):
    engine, _, _ = batch
    drill_id, _, outcome = await engine._claim("manual")
    outcome.locations[0].update(status="passed")
    outcome.locations[1].update(status="running")
    await engine._save_progress(drill_id, outcome)
    await rd.RestoreDrillEngine(engine.config).recover_after_restart()
    (row,) = await _rows(engine.config, "SELECT * FROM restore_drills")
    assert row["status"] == "failed"
    assert [loc["status"] for loc in json.loads(row["locations"])] == ["passed", "failed"]


async def test_missing_profile_does_not_fall_back_to_managed_restic(batch, monkeypatch):
    engine, state, _ = batch
    load = rd.load_profile

    def missing(key):
        if key == "one":
            raise rd.DrillRepositoryError("missing profile")
        return load(key)

    monkeypatch.setattr(rd, "load_profile", missing)
    summary = await engine.run_drill()
    assert summary["status"] == "failed"
    assert state.events == ["two"]


async def test_one_location_only_and_unrelated_settings_do_not_affect_history(batch):
    engine, state, _ = batch
    async with aiosqlite.connect(engine.config.db_path) as db:
        await set_setting(db, "external_restic_secondary", "")
        await set_setting(db, "external_restic_identity", json.dumps(["a" * 64]))
        summary = await engine.run_drill()
        assert summary["status"] == "passed" and state.events == ["one"]
        await set_setting(db, "restore_drill_max_databases", "2")
        assert (await latest_drill(db))["id"] == summary["drill_id"]
        await set_setting(db, "external_restic_tag", "other")
        assert await latest_drill(db) is None
