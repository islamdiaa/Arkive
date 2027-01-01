"""Shared recovery policy for an external snapshot of published Arkive exports."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.services.snapshot_provider import DUMP_MANIFEST_NAME, MAX_MANIFEST_BYTES, DrillRepositoryError, DrillSnapshot


def scratch_root() -> Path:
    return Path(os.environ.get("ARKIVE_DRILL_SCRATCH") or tempfile.gettempdir()) / "arkive-drills"


def timestamp(value: object, label: str) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)", value
    ):
        raise DrillRepositoryError(f"Invalid {label} timestamp")
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        pass
    raise DrillRepositoryError(f"Invalid {label} timestamp")


def _fresh(at: datetime, hours: int, label: str):
    age = datetime.now(UTC) - at
    if age < -timedelta(minutes=5) or age > timedelta(hours=hours):
        raise DrillRepositoryError(
            f"{label} age {age.total_seconds() / 3600:.1f} h outside allowed range (max {hours} h)"
        )


@dataclass(frozen=True)
class ExternalEntry:
    name: str
    kind: str
    size: int
    reference: str


class ExternalSnapshotProvider(ABC):
    """One attempt. Only native readers interpret directory and file references."""

    def __init__(self, snapshot_max_hours: int, export_max_hours: int):
        self.snapshot_max_hours = snapshot_max_hours
        self.export_max_hours = export_max_hours
        self.snapshot_id: str | None = None
        self.snapshot_at: str | None = None
        self.export_run: str | None = None
        self.export_at: str | None = None
        self.manifest_digest: str | None = None
        self._snapshot: DrillSnapshot | None = None
        self._files: dict[str, ExternalEntry] = {}
        self._manifest: dict | None = None

    @abstractmethod
    async def _select(self) -> tuple[DrillSnapshot, str, str]:
        """Return the pinned snapshot, timestamp and export root reference."""

    @abstractmethod
    async def _directory(self, snapshot: DrillSnapshot, reference: str) -> list[ExternalEntry]:
        """Return only direct children, retaining native file types."""

    @abstractmethod
    async def _read(self, snapshot: DrillSnapshot, entry: ExternalEntry, destination: Path | None = None) -> bytes:
        """Read at most entry.size bytes, streaming dumps directly to destination."""

    async def select_snapshot(self) -> DrillSnapshot:
        if self._snapshot is None:
            snapshot, at, self._root = await self._select()
            self.snapshot_id, self.snapshot_at = snapshot.id, at
            _fresh(timestamp(at, "snapshot"), self.snapshot_max_hours, "snapshot")
            self._snapshot = snapshot
        return self._snapshot

    def _check_snapshot(self, snapshot: DrillSnapshot):
        if snapshot != self._snapshot:
            raise DrillRepositoryError("External snapshot changed during recovery")

    async def _entries(self, snapshot: DrillSnapshot, reference: str) -> dict[str, ExternalEntry]:
        files = {}
        for entry in await self._directory(snapshot, reference):
            if (
                not isinstance(entry.name, str)
                or not re.fullmatch(r"[A-Za-z0-9_.-]+", entry.name)
                or entry.name in (".", "..")
                or entry.name in files
                or not entry.reference
            ):
                raise DrillRepositoryError("Invalid or duplicate export directory entry")
            files[entry.name] = entry
        return files

    async def _candidate(self, snapshot: DrillSnapshot, run: ExternalEntry):
        files = await self._entries(snapshot, run.reference)
        meta = files.pop(DUMP_MANIFEST_NAME, None)
        if not meta or meta.kind != "file" or type(meta.size) is not int or not 0 < meta.size <= MAX_MANIFEST_BYTES:
            raise DrillRepositoryError("Missing or invalid export manifest")
        data = await self._read(snapshot, meta)
        if len(data) != meta.size:
            raise DrillRepositoryError("Incorrect export manifest size")
        try:
            manifest = json.loads(data)
        except (ValueError, RecursionError):
            raise DrillRepositoryError("Unreadable export manifest") from None
        if (
            not isinstance(manifest, dict)
            or type(manifest.get("version")) is not int
            or manifest["version"] != 1
            or not isinstance(manifest.get("dumps"), list)
            or not manifest["dumps"]
        ):
            raise DrillRepositoryError("Empty or unsupported export manifest")
        generated = timestamp(manifest.get("generated_at"), "manifest")
        return generated, files, manifest, hashlib.sha256(data).hexdigest()

    async def list_files(self, snapshot: DrillSnapshot) -> dict[str, dict]:
        self._check_snapshot(snapshot)
        runs = await self._entries(snapshot, self._root)
        newest = None
        tied = False
        for name, run in runs.items():
            if run.kind != "dir" or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
                raise DrillRepositoryError("Unexpected entry in published export directory")
            try:
                generated, files, manifest, digest = await self._candidate(snapshot, run)
            except DrillRepositoryError as exc:
                raise DrillRepositoryError(f"Export {name}: {exc}") from None
            if newest is None or generated > newest:
                newest, tied = generated, False
                selected = name, files, manifest, digest
            elif generated == newest:
                tied = True
        if newest is None:
            raise DrillRepositoryError("No published export")
        if tied:
            raise DrillRepositoryError("Multiple exports have ambiguous generation times")
        self.export_run, files, manifest, self.manifest_digest = selected
        self.export_at = manifest["generated_at"]
        _fresh(newest, self.export_max_hours, "export")
        _validate_manifest(manifest, files)
        self._files, self._manifest = files, manifest
        listing = {name: {"size": entry.size} for name, entry in files.items()}
        return {**listing, DUMP_MANIFEST_NAME: {}}

    async def read_manifest(self, snapshot: DrillSnapshot, scratch: Path) -> dict:
        self._check_snapshot(snapshot)
        if self._manifest is None:
            raise DrillRepositoryError("No verified export manifest")
        return self._manifest

    async def restore_files(self, snapshot: DrillSnapshot, names: list[str], destination: Path) -> Path:
        self._check_snapshot(snapshot)
        if not names or len(set(names)) != len(names) or set(names) - self._files.keys():
            raise DrillRepositoryError("Invalid export file selection")
        destination.mkdir()
        for name in names:
            entry = self._files[name]
            path = destination / name
            await self._read(snapshot, entry, path)
            if path.stat().st_size != entry.size:
                raise DrillRepositoryError("Incorrect restored file size")
        return destination


def _validate_manifest(manifest: dict, files: dict[str, ExternalEntry]):
    seen = set()
    for item in manifest["dumps"]:
        if not isinstance(item, dict) or not isinstance(name := item.get("file"), str):
            raise DrillRepositoryError("Invalid manifest entry")
        entry = files.get(name)
        if (
            name in seen
            or not entry
            or entry.kind != "file"
            or type(entry.size) is not int
            or entry.size <= 0
            or type(item.get("size_bytes")) is not int
            or entry.size != item["size_bytes"]
            or not all(isinstance(item.get(k), str) and item[k].strip() for k in ("container_name", "db_type"))
            or item.get("kind") not in ("database", "globals", "accounts")
            or item.get("integrity") not in ("ok", "skipped", "unverifiable")
        ):
            raise DrillRepositoryError("Incomplete export or inconsistent manifest")
        seen.add(name)
    if seen != files.keys() or not any(d["kind"] == "database" for d in manifest["dumps"]):
        raise DrillRepositoryError("Manifest does not cover the export")
