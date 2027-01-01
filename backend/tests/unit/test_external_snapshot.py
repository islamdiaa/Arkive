"""Contract for read-only access to published Arkive exports."""

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.services.external_snapshot import ExternalEntry, ExternalSnapshotProvider
from app.services.snapshot_provider import DUMP_MANIFEST_NAME, MAX_MANIFEST_BYTES, DrillRepositoryError, DrillSnapshot


def stamp(hours):
    return (datetime.now(UTC) - timedelta(hours=hours)).isoformat()


def manifest(hours=2):
    common = dict(container_name="app", db_type="postgres", size_bytes=3, integrity="ok")
    return {
        "version": 1,
        "generated_at": stamp(hours),
        "dumps": [
            dict(common, file="database.sql", kind="database", db_name="app"),
            dict(common, file="roles.sql", kind="globals", db_name="globals"),
        ],
    }


class MemoryReader(ExternalSnapshotProvider):
    def __init__(self):
        super().__init__(snapshot_max_hours=24, export_max_hours=24)
        self.at = stamp(1)
        self.entries = {"root": []}
        self.contents = {}
        self.add("z", manifest(48))
        self.add("a", manifest())

    def add(self, run, document):
        if run not in self.entries:
            self.entries["root"].append(ExternalEntry(run, "dir", 0, run))
        self.contents[run] = json.dumps(document, indent=2).encode()
        self.entries[run] = [
            ExternalEntry(DUMP_MANIFEST_NAME, "file", len(self.contents[run]), run),
            ExternalEntry("database.sql", "file", 3, "database"),
            ExternalEntry("roles.sql", "file", 3, "roles"),
        ]
        self.contents["database"] = b"sql"

    async def _select(self):
        return DrillSnapshot("snapshot", "snapshot"), self.at, "root"

    async def _directory(self, snapshot, reference):
        return self.entries[reference]

    async def _read(self, snapshot, entry, destination=None):
        data = self.contents[entry.reference]
        if destination:
            destination.write_bytes(data)
        return data


async def test_newest_manifest_and_pinned_snapshot(tmp_path):
    reader = MemoryReader()
    snapshot = await reader.select_snapshot()
    reader.entries["z"].pop()  # Only the newest run requires complete file coverage.
    files = await reader.list_files(snapshot)
    assert reader.export_run == "a"
    assert reader.manifest_digest == hashlib.sha256(reader.contents["a"]).hexdigest()
    assert files["database.sql"]["size"] == 3
    assert await reader.read_manifest(snapshot, tmp_path) == json.loads(reader.contents["a"])
    wrong = DrillSnapshot("new", "new")
    with pytest.raises(DrillRepositoryError):
        await reader.restore_files(wrong, ["database.sql"], tmp_path / "wrong")
    with pytest.raises(DrillRepositoryError):
        await reader.restore_files(snapshot, ["../../database.sql"], tmp_path / "wrong")
    directory = await reader.restore_files(snapshot, ["database.sql"], tmp_path / "good")
    assert [p.name for p in directory.iterdir()] == ["database.sql"]


@pytest.mark.parametrize("case", ["ambiguous", "invalid", "truncated", "missing", "oversized", "unsupported", "naive"])
async def test_reject_ambiguous_or_unreadable_retained_manifest(case):
    reader = MemoryReader()
    if case == "ambiguous":
        reader.add("z", json.loads(reader.contents["a"]))
    elif case == "invalid":
        reader.contents["z"] = b"!" * len(reader.contents["z"])
    elif case == "truncated":
        reader.contents["z"] = reader.contents["z"][:-1]
    elif case == "missing":
        reader.entries["z"].pop(0)
    elif case == "oversized":
        reader.entries["z"][0] = replace(reader.entries["z"][0], size=MAX_MANIFEST_BYTES + 1)
    elif case == "unsupported":
        reader.add("z", dict(manifest(48), version=True))
    else:
        reader.add("z", dict(manifest(48), generated_at="2025-12-01T12:00:00"))
    with pytest.raises(DrillRepositoryError, match="ambiguous|z"):
        await reader.list_files(await reader.select_snapshot())


@pytest.mark.parametrize(
    "case", ["extra", "link", "duplicate", "unsafe", "missing", "role_size", "duplicate_item", "bad"]
)
async def test_selected_run_requires_complete_regular_files(case):
    reader = MemoryReader()
    files = reader.entries["a"]
    if case == "extra":
        files.append(ExternalEntry("extra", "file", 1, "other"))
    elif case == "link":
        files[1] = replace(files[1], kind="symlink")
    elif case == "duplicate":
        files.append(files[1])
    elif case == "unsafe":
        files[1] = replace(files[1], name="../database.sql")
    elif case == "missing":
        files.pop()
    else:
        data = manifest()
        if case == "role_size":
            data["dumps"][1]["size_bytes"] = 3.0
        elif case == "duplicate_item":
            data["dumps"].append(data["dumps"][0])
        else:
            data["dumps"][0]["integrity"] = "failed"
        reader.add("a", data)
    with pytest.raises(DrillRepositoryError):
        await reader.list_files(await reader.select_snapshot())


@pytest.mark.parametrize("age", [25, -1])
@pytest.mark.parametrize("source", ["snapshot", "export"])
async def test_independent_age_limits(age, source):
    reader = MemoryReader()
    if source == "snapshot":
        reader.at = stamp(age)
    else:
        reader.add("a", manifest(age))
    with pytest.raises(DrillRepositoryError, match=source):
        await reader.list_files(await reader.select_snapshot())
