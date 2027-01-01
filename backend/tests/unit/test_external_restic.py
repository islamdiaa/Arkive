"""Exercise mounted profiles and the read-only Restic command boundary."""

import asyncio
import json

import pytest

from app.services.external_restic import ExternalResticProvider, ExternalResticSettings, discover_profiles, load_profile
from app.services.snapshot_provider import DUMP_MANIFEST_NAME, DrillRepositoryError
from tests.unit.test_external_snapshot import manifest, stamp

REPO_ID = "a" * 64
SNAPSHOT_ID = "b" * 64
ROOT = "/exports/ready"
RUN = ROOT + "/run"


@pytest.fixture
def mounted(tmp_path, monkeypatch):
    monkeypatch.setenv("ARKIVE_RESTIC_PROFILES", str(tmp_path))
    folder = tmp_path / "primary"
    folder.mkdir()
    (folder / "password").write_text("private")
    (folder / "rclone.conf").write_text("private")
    (folder / "profile.json").write_text(
        json.dumps(dict(label="Main", repository="rclone:cloud:my/repo/", repository_id=REPO_ID))
    )
    return folder


def test_profiles(mounted):
    (mounted.parent / "other").symlink_to(mounted)
    (mounted.parent / "bad").mkdir()
    profile = load_profile("primary")
    assert discover_profiles() == [profile]
    assert profile.repository == "rclone:cloud:my/repo"
    assert profile.repository not in repr(profile)
    for key in ["../primary", "other", "bad"]:
        with pytest.raises(DrillRepositoryError):
            load_profile(key)
    (mounted / "rclone.conf").unlink()
    with pytest.raises(DrillRepositoryError):
        load_profile("primary")


@pytest.mark.parametrize("repository", ["../path", "sftp:user@host", "rclone::http:secret", "rclone:a:../secret"])
def test_invalid_locations_are_redacted(mounted, repository):
    (mounted / "profile.json").write_text(json.dumps(dict(label="x", repository=repository, repository_id=REPO_ID)))
    with pytest.raises(DrillRepositoryError) as error:
        load_profile("primary")
    assert repository not in str(error.value)


@pytest.mark.parametrize("path", ["", ".", "rel", "/a/../b", "//foo", "/a//foo", "/a/.", "/a/ready/"])
def test_ready_path_is_absolute_and_canonical(path):
    with pytest.raises(ValueError):
        ExternalResticSettings.validate_setting("external_restic_export_path", path)


def node(path, kind="dir", size=0):
    return dict(message_type="node", path=path, name=path.split("/")[-1], type=kind, size=size)


@pytest.fixture
def repo(mounted, monkeypatch):
    settings = ExternalResticSettings(
        external_restic_primary="primary",
        external_restic_tag="general",
        external_restic_host="nas",
        external_restic_export_path=ROOT,
    )
    reader = ExternalResticProvider(settings, load_profile("primary"), mounted.parent)
    snap = dict(id=SNAPSHOT_ID, time=stamp(1), paths=["/exports"], hostname="nas", tags=["extra", "general"])
    header = dict(id=SNAPSHOT_ID, message_type="snapshot")
    data = json.dumps(manifest()).encode()
    fixture = {
        "config": dict(id=REPO_ID),
        "snapshots": [
            dict(snap, id="c" * 64, time=stamp(3)),
            snap,
            dict(snap, id="d" * 64, time=stamp(0), tags=["general-immich"]),
            dict(snap, id="e" * 64, time=stamp(0), hostname="other"),
        ],
        ROOT: [header, node(ROOT), node(RUN)],
        RUN: [
            header,
            node(RUN),
            node(RUN + "/" + DUMP_MANIFEST_NAME, "file", len(data)),
            node(RUN + "/database.sql", "file", 3),
            node(RUN + "/roles.sql", "file", 3),
        ],
        RUN + "/" + DUMP_MANIFEST_NAME: data,
        RUN + "/database.sql": b"sql",
    }
    calls = []

    class Process:
        def __init__(self, payload):
            self.stdout = asyncio.StreamReader()
            self.stdout.feed_data(payload)
            self.stdout.feed_eof()
            self.returncode = 0

        async def wait(self):
            return self.returncode

    async def launch(*args, env, **kwargs):
        calls.append(args)
        assert "--no-cache" in args and "--no-lock" in args
        assert env["RESTIC_REPOSITORY"] == "rclone:cloud:my/repo"
        assert env["RESTIC_PASSWORD_FILE"] == str(mounted / "password")
        assert env["RCLONE_CONFIG"] == str(mounted / "rclone.conf")
        assert "RESTIC_PASSWORD_COMMAND" not in env
        assert "private" not in repr(args)
        if "cat" in args:
            payload = json.dumps(fixture["config"]).encode()
        elif "snapshots" in args:
            payload = json.dumps(fixture["snapshots"]).encode()
        else:
            assert SNAPSHOT_ID in args
            obj = fixture[args[-1]]
            if "ls" in args:
                payload = b"".join(json.dumps(entry).encode() + b"\n" for entry in obj)
            else:
                assert "dump" in args
                payload = obj
        return Process(payload)

    monkeypatch.setenv("RESTIC_PASSWORD_COMMAND", "private")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    return reader, fixture, calls


async def test_exact_selector_then_only_pinned_reads(repo, tmp_path):
    reader, fixture, calls = repo
    snapshot = await reader.select_snapshot()
    assert reader.repository_verified
    assert snapshot.id == SNAPSHOT_ID
    fixture["snapshots"].clear()
    await reader.list_files(snapshot)
    assert not any("database.sql" in call[-1] for call in calls)
    dest = await reader.restore_files(snapshot, ["database.sql"], tmp_path / "out")
    assert (dest / "database.sql").read_bytes() == b"sql"
    assert len(calls) == 6


@pytest.mark.parametrize(
    "case",
    [
        "identity",
        "untagged",
        "coverage",
        "stale",
        "tie",
        "id",
        "errors",
        "empty",
        "link",
        "wrong_path",
        "changed",
        "malformed",
    ],
)
async def test_no_fallback(repo, case):
    reader, fixture, _ = repo
    snap = fixture["snapshots"][1]
    if case == "identity":
        fixture["config"]["id"] = "0" * 64
    elif case == "untagged":
        fixture["snapshots"] = [dict(snap, tags=None)]
    elif case == "coverage":
        snap["paths"] = ["/export"]
    elif case == "stale":
        fixture["snapshots"] = [dict(snap, time=stamp(25))]
    elif case == "tie":
        fixture["snapshots"].append(dict(snap, id="f" * 64))
    elif case == "id":
        snap["id"] = "--latest"
    elif case == "errors":
        snap["summary"] = {"errors": 1}
    elif case == "empty":
        fixture[ROOT] = []
    elif case == "link":
        fixture[RUN][-1]["type"] = "symlink"
    elif case == "wrong_path":
        fixture[ROOT][-1]["path"] = ROOT + "/else/run"
    elif case == "changed":
        fixture[ROOT][0]["id"] = "f" * 64
    else:
        fixture[ROOT].append(None)
    with pytest.raises(DrillRepositoryError):
        await reader.list_files(await reader.select_snapshot())


@pytest.mark.parametrize("data", [b"sq", b"sql!"])
async def test_reject_short_or_oversized_dump(repo, data, tmp_path):
    reader, fixture, _ = repo
    snapshot = await reader.select_snapshot()
    await reader.list_files(snapshot)
    fixture[RUN + "/database.sql"] = data
    with pytest.raises(DrillRepositoryError):
        await reader.restore_files(snapshot, ["database.sql"], tmp_path / "out")


@pytest.mark.parametrize("response", [b'{"id": "private"', b"private"])
async def test_partial_metadata_and_cli_failure_hide_raw_output(repo, monkeypatch, response):
    reader, _, _ = repo

    class Broken:
        returncode = 1 if response == b"private" else 0
        stdout = asyncio.StreamReader()

        async def wait(self):
            return self.returncode

    async def launch(*args, **kwargs):
        proc = Broken()
        proc.stdout.feed_data(response)
        proc.stdout.feed_eof()
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    with pytest.raises(DrillRepositoryError) as exc:
        await reader.select_snapshot()
    assert "private" not in str(exc.value)
    assert not reader.repository_verified


async def test_cancel_terminates_process_group_and_drains_output(repo, monkeypatch):
    reader, _, _ = repo
    events = []
    started = asyncio.Event()

    class Blocked:
        pid = 333
        returncode = None
        stdout = asyncio.StreamReader()

        async def communicate(self):
            events.append("drained")

    async def launch(*args, **kwargs):
        assert kwargs["start_new_session"]
        started.set()
        return Blocked()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    monkeypatch.setattr("app.services.external_restic.os.killpg", lambda pid, sig: events.append(pid))
    task = asyncio.create_task(reader.select_snapshot())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events == [333, "drained"]
