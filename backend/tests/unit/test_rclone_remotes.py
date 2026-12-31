"""Existing rclone remotes that keep their data on this server."""

import os
import shutil
import subprocess

import aiosqlite
import pytest

from app.core.config import ArkiveConfig
from app.core.security import encrypt_config
from app.services import rclone_remotes
from app.services.cloud_manager import CloudManager, RcloneConfigError
from app.services.rclone_remotes import RemoteStorageError, check_remote_storage, local_repository_paths
from tests.conftest import auth_headers, do_setup

CONF = """
[cloud]
type = pcloud
token = fake%token

[nas]
type = local

[share]
type = alias
remote = /mnt/user/backups

[nested]
type = alias
remote = share:deep/er

[inline]
type = alias
remote = :local:/mnt/user/inline

[options]
  type = alias
  remote = nas,links=true:/mnt/user/options

[relative]
type = alias
remote = backups

[cloudalias]
type = alias
remote = cloud:folder

[secret]
type = crypt
remote = share:encrypted
password = fake

[cloudsecret]
type = crypt
remote = cloud:encrypted

[pool]
type = union
upstreams = /mnt/disk1/b "/mnt/disk 2/b" /mnt/disk3/b:ro /mnt/disk4/b:nc cloud:b /mnt/disk5/b:writeback

[tree]
type = combine
upstreams = one=/mnt/user/one two=cloud:two

[loop]
type = alias
remote = loop:x

[server]
type = sftp
host = 192.0.2.1
"""


@pytest.fixture
def conf(tmp_path):
    path = tmp_path / "rclone.conf"
    path.write_text(CONF)
    return path


def _target(name, path="", target_id="t1"):
    return {"id": target_id, "type": "rclone", "config": {"remote_name": name, "remote_path": path}}


@pytest.mark.parametrize(
    ("name", "path", "expected"),
    [
        ("cloud", "x", []),
        ("server", "x", []),
        ("missing", "x", []),
        ("cloudalias", "x", []),
        ("cloudsecret", "x", []),
        ("loop", "x", []),
        ("nas", "x", [(os.path.abspath("x/arkive-backups"), True)]),
        ("relative", "x", [(os.path.abspath("backups/x/arkive-backups"), True)]),
        ("share", "", [("/mnt/user/backups/arkive-backups", True)]),
        ("share", "x/y", [("/mnt/user/backups/x/y/arkive-backups", True)]),
        ("nested", "x", [("/mnt/user/backups/deep/er/x/arkive-backups", True)]),
        ("inline", "x", [("/mnt/user/inline/x/arkive-backups", True)]),
        ("options", "x", [("/mnt/user/options/x/arkive-backups", True)]),
        ("secret", "x", [("/mnt/user/backups/encrypted", False)]),
        (
            "pool",
            "x",
            [(f"/mnt/{disk}/b/x/arkive-backups", True) for disk in ("disk1", "disk 2", "disk5")],
        ),
        ("tree", "one/x", [("/mnt/user/one/x/arkive-backups", True)]),
        ("tree", "two/x", []),
        ("tree", "", []),
    ],
)
def test_local_paths_behind_a_remote(conf, name, path, expected):
    assert local_repository_paths(conf, _target(name, path)) == expected


@pytest.mark.parametrize(
    "text", [None, "", "not an ini file", "[share]\n[share]\ntype = alias\n", "[pool]\ntype = union\n"]
)
def test_unreadable_config_claims_nothing(tmp_path, text):
    path = tmp_path / "rclone.conf"
    if text is not None:
        path.write_text(text)
    assert local_repository_paths(path, _target("cloud")) == []
    assert local_repository_paths(path, _target("pool")) == []


@pytest.fixture
def only_mnt_persists(monkeypatch):
    monkeypatch.setattr(
        rclone_remotes,
        "ephemeral_path_reason",
        lambda path: None if path.startswith("/mnt/") else "it is inside the container's own filesystem",
    )


@pytest.mark.parametrize("name", ["nas", "relative"])
def test_storage_inside_the_container_is_refused(conf, only_mnt_persists, name):
    with pytest.raises(RemoteStorageError, match="not persistent storage"):
        check_remote_storage(conf, _target(name))


@pytest.mark.parametrize("name", ["cloud", "server", "share", "secret", "pool", "missing"])
def test_persistent_and_remote_storage_is_accepted(conf, only_mnt_persists, name):
    check_remote_storage(conf, _target(name))


async def test_api_refuses_a_remote_that_would_lose_backups(client, only_mnt_persists, monkeypatch):
    state = client._transport.app.state
    headers = auth_headers((await do_setup(client))["api_key"])
    monkeypatch.setattr(state, "cloud_manager", CloudManager(state.config))
    state.config.rclone_config.write_text(CONF)
    body = {"name": "NAS", "type": "rclone", "config": {"remote_name": "nas", "remote_path": "x"}}

    created = await client.post("/api/targets", json=body, headers=headers)
    assert created.status_code == 422
    assert "not persistent storage" in created.text
    tested = await client.post("/api/targets/test-connection", json=body, headers=headers)
    assert tested.json()["success"] is False
    assert "not persistent storage" in tested.json()["message"]

    body["config"]["remote_name"] = "missing"
    tested = await client.post("/api/targets/test-connection", json=body, headers=headers)
    assert "Named remote not found" in tested.json()["message"]

    body["config"]["remote_name"] = "share"
    created = await client.post("/api/targets", json=body, headers=headers)
    assert created.status_code in (200, 201)
    updated = await client.put(
        f"/api/targets/{created.json()['id']}", json={"config": {"remote_name": "nas"}}, headers=headers
    )
    assert updated.status_code == 422


async def test_run_fails_the_target_instead_of_losing_the_backup(tmp_path, only_mnt_persists):
    """The remote can change after the target was added, so every run checks it."""
    from app.core.database import init_db, run_migrations
    from tests.unit.test_backup_pipeline_hardening import make_orchestrator

    config = ArkiveConfig(config_dir=tmp_path)
    config.ensure_dirs()
    await init_db(config.db_path)
    await run_migrations(config.db_path)
    config.rclone_config.write_text(CONF)
    async with aiosqlite.connect(config.db_path) as db:
        for name in ("nas", "share"):
            await db.execute(
                "INSERT INTO storage_targets (id, name, type, enabled, config) VALUES (?, ?, 'rclone', 1, ?)",
                (name, name, encrypt_config({"remote_name": name}, str(config.config_dir))),
            )
        await db.execute(
            "INSERT INTO backup_jobs (id, name, type, schedule, include_databases, include_flash) "
            "VALUES ('job', 'Job', 'full', '0 1 * * *', 0, 0)"
        )
        await db.commit()
    orch = make_orchestrator(config)
    orch.cloud_manager = CloudManager(config)

    result = await orch.run_backup("job", run_id="r1")

    assert result["status"] in ("partial", "failed")
    assert [c.args[0]["id"] for c in orch.backup_engine.backup.await_args_list] == ["share"]
    assert [c.args[0]["id"] for c in orch.backup_engine.init_repo.await_args_list] == ["share"]
    async with aiosqlite.connect(config.db_path) as db:
        rows = await (await db.execute("SELECT target_id, status, error FROM job_run_targets")).fetchall()
    rows = {row[0]: row for row in rows}
    assert rows["nas"][1] == "failed" and "not persistent storage" in rows["nas"][2]
    assert rows["share"][1] == "success"


async def test_repository_behind_a_remote_is_kept_out_of_the_backup(tmp_path):
    from app.core.database import init_db, run_migrations
    from tests.unit.test_backup_pipeline_hardening import make_orchestrator

    config = ArkiveConfig(config_dir=tmp_path / "config")
    config.ensure_dirs()
    await init_db(config.db_path)
    await run_migrations(config.db_path)
    config.rclone_config.write_text(
        f"[share]\ntype = alias\nremote = {tmp_path}/share\n[secret]\ntype = crypt\nremote = {tmp_path}/crypt\n"
    )
    repo = tmp_path / "share" / "arkive-backups"
    repo.mkdir(parents=True)
    (tmp_path / "crypt").mkdir()
    async with aiosqlite.connect(config.db_path) as db:
        for name in ("share", "secret", "missing"):
            await db.execute(
                "INSERT INTO storage_targets (id, name, type, enabled, config) VALUES (?, ?, 'rclone', 1, ?)",
                (name, name, encrypt_config({"remote_name": name}, str(config.config_dir))),
            )
        await db.commit()
        excludes = await make_orchestrator(config)._internal_excludes(db)

    assert str(repo) in excludes
    assert (repo / ".arkive-exclude").exists()
    # The folder below a crypt remote may hold other data, so it stays in.
    assert str(tmp_path / "crypt") not in excludes
    assert not (tmp_path / "crypt" / ".arkive-exclude").exists()


@pytest.mark.parametrize(
    ("folder", "patterns", "warned"),
    [
        ("secret", "[]", True),
        ("secret", '["other/"]', True),
        ("secret", '["secret/"]', False),
        # The exclusion filters refuse such a path; the backup still has to run.
        ("sec\tret", '["other/"]', False),
    ],
)
async def test_run_warns_when_a_wrapped_repository_is_in_a_watched_directory(tmp_path, folder, patterns, warned):
    from app.core.database import init_db, run_migrations
    from tests.unit.test_backup_pipeline_hardening import make_orchestrator

    config = ArkiveConfig(config_dir=tmp_path / "config")
    config.ensure_dirs()
    await init_db(config.db_path)
    await run_migrations(config.db_path)
    watched = tmp_path / "watched"
    (watched / folder).mkdir(parents=True)
    config.rclone_config.write_text(f"[secret]\ntype = crypt\nremote = {watched}/{folder}\n")
    async with aiosqlite.connect(config.db_path) as db:
        await db.execute(
            "INSERT INTO storage_targets (id, name, type, enabled, config) VALUES ('s', 'Vault', 'rclone', 1, ?)",
            (encrypt_config({"remote_name": "secret"}, str(config.config_dir)),),
        )
        await db.execute(
            "INSERT INTO watched_directories (id, path, label, exclude_patterns, enabled) VALUES ('d', ?, 'W', ?, 1)",
            (str(watched), patterns),
        )
        await db.execute(
            "INSERT INTO backup_jobs (id, name, type, schedule, include_databases, include_flash) "
            "VALUES ('job', 'Job', 'full', '0 1 * * *', 0, 0)"
        )
        await db.commit()
    orch = make_orchestrator(config)

    result = await orch.run_backup("job", run_id="r1")

    async with aiosqlite.connect(config.db_path) as db:
        message = (await (await db.execute("SELECT error_message FROM job_runs")).fetchone())[0] or ""
    assert (f"Vault: this remote stores its data in {watched}/{folder}" in message) is warned, message
    assert result["status"] == ("partial" if warned else "success")
    orch.backup_engine.backup.assert_awaited_once()


async def test_encrypted_config_is_left_alone(tmp_path):
    manager = CloudManager(ArkiveConfig(config_dir=tmp_path))
    encrypted = "# Encrypted rclone configuration File\n\nRCLONE_ENCRYPT_V0:\nZmFrZQ==\n"
    manager.rclone_config.write_text(encrypted)
    for target in (_target("cloud"), {"id": "b2id", "type": "b2", "config": {"key_id": "k", "app_key": "s"}}):
        with pytest.raises(RcloneConfigError, match="encrypted"):
            await manager.write_target_config(target)
    assert manager.rclone_config.read_text() == encrypted


@pytest.mark.skipif(shutil.which("rclone") is None, reason="rclone is not installed")
@pytest.mark.parametrize("name", ["share", "nested", "inline", "options", "relative", "pool", "tree", "nas"])
def test_paths_match_real_rclone(tmp_path, monkeypatch, name):
    """rclone itself writes where local_repository_paths says it does."""
    path = tmp_path / "rclone.conf"
    path.write_text(CONF.replace("/mnt/", f"{tmp_path}/mnt/").replace("type = pcloud", "type = memory"))
    for folder in ("disk1/b", "disk 2/b", "disk3/b", "disk4/b", "disk5/b", "user/one"):
        (tmp_path / "mnt" / folder).mkdir(parents=True)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    remote_path = "one/x" if name == "tree" else "x"
    monkeypatch.chdir(cwd)
    expected = {folder for folder, _ in local_repository_paths(path, _target(name, remote_path))}
    result = subprocess.run(
        ["rclone", "--config", str(path), "rcat", f"{name}:{remote_path}/arkive-backups/config"],
        input=b"x",
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    written = {str(found.parent) for found in tmp_path.rglob("arkive-backups/config")}
    # A union picks one upstream for a new file; the others are candidates.
    assert written and written <= expected
    if name != "pool":
        assert written == expected
