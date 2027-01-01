"""Read-only access to a single snapshot for a database recovery drill."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import aiosqlite

from app.core.config import ArkiveConfig
from app.core.security import decrypt_config
from app.services.backup_engine import ResticError

logger = logging.getLogger("arkive.restore_drill")
DUMP_MANIFEST_NAME = "arkive-dumps-manifest.json"
MAX_MANIFEST_BYTES = 16 * 1024 * 1024


class DrillRepositoryError(Exception):
    """The repository could not supply the requested data."""


class NoDrillSnapshot(Exception):  # noqa: N818
    """No configured target or eligible snapshot."""


@dataclass(frozen=True)
class DrillSnapshot:
    id: str
    display_id: str
    target: dict = field(default_factory=dict, repr=False)


class SnapshotProvider(Protocol):
    async def select_snapshot(self) -> DrillSnapshot: ...
    async def list_files(self, snapshot: DrillSnapshot) -> dict[str, dict]: ...
    async def read_manifest(self, snapshot: DrillSnapshot, scratch: Path) -> dict | None: ...
    async def restore_files(self, snapshot: DrillSnapshot, names: list[str], destination: Path) -> Path:
        """Return the directory containing the requested basenames."""
        ...


class ResticProvider:
    def __init__(self, config: ArkiveConfig, backup_engine):
        self.config = config
        self.backup_engine = backup_engine

    async def _load_targets(self) -> list[dict]:
        async with aiosqlite.connect(self.config.db_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute("SELECT * FROM storage_targets WHERE enabled = 1 ORDER BY created_at, rowid")
            rows = [dict(r) for r in await cursor.fetchall()]
        # Local targets restore fastest; otherwise keep the configured order.
        rows.sort(key=lambda t: 0 if t.get("type") == "local" else 1)
        targets = []
        for row in rows:
            try:
                row["config"] = decrypt_config(row.get("config") or "{}", str(self.config.config_dir))
            except Exception as exc:
                logger.warning("Drill: cannot decrypt config of target %s: %s", row.get("name"), exc)
                continue
            targets.append(row)
        return targets

    async def select_snapshot(self) -> DrillSnapshot:
        targets = await self._load_targets()
        if not targets:
            raise NoDrillSnapshot("no enabled storage targets")
        dump_dir = os.path.normpath(str(self.config.dump_dir))

        def covers(paths) -> bool:
            for p in paths or []:
                norm = os.path.normpath(str(p))
                if norm == dump_dir or dump_dir.startswith(norm.rstrip("/") + "/"):
                    return True
            return False

        errors: list[str] = []
        for target in targets:
            name = target.get("name") or target.get("id")
            try:
                snapshots = await self._list_snapshots(target)
            except Exception as exc:
                # An unreachable/locked/corrupt repository is not an empty one.
                logger.warning("Drill: listing snapshots on %s failed: %s", name, exc)
                errors.append(f"{name}: {exc}")
                continue
            matching = [s for s in snapshots or [] if isinstance(s, dict) and covers(s.get("paths"))]
            if not matching:
                continue
            snap = matching[-1]  # restic lists snapshots oldest first
            snapshot_id = str(snap.get("id") or snap.get("short_id") or "")
            if not snapshot_id:
                continue
            short_id = str(snap.get("short_id") or snapshot_id[:8])
            return DrillSnapshot(snapshot_id, short_id, target)
        if errors:
            raise DrillRepositoryError("could not list snapshots: " + "; ".join(errors))
        raise NoDrillSnapshot("no snapshot contains database dumps")

    async def list_files(self, snapshot: DrillSnapshot) -> dict[str, dict]:
        dump_dir = os.path.normpath(str(self.config.dump_dir))
        name = snapshot.target.get("name") or snapshot.target.get("id")
        try:
            entries = await self.backup_engine.ls(snapshot.target, snapshot.id, dump_dir, strict=True)
        except ResticError as exc:
            raise DrillRepositoryError(
                f"could not list {dump_dir} in snapshot {snapshot.display_id} on {name}: {exc}"
            ) from exc
        return {e["name"]: e for e in entries or [] if e.get("type") == "file" and e.get("name")}

    async def restore_files(self, snapshot: DrillSnapshot, names: list[str], destination: Path) -> Path:
        dump_dir = str(self.config.dump_dir).rstrip("/")
        result = await self.backup_engine.restore(
            target=snapshot.target,
            snapshot_id=snapshot.id,
            paths=[f"{dump_dir}/{name}" for name in names],
            restore_to=str(destination),
        )
        if result.get("status") != "success":
            raise DrillRepositoryError(
                f"restore from the repository failed: {result.get('error') or 'restic returned an error'}"
            )
        return destination / dump_dir.lstrip("/")

    async def _list_snapshots(self, target: dict) -> list[dict]:
        """Snapshots of ``target``; raises when restic fails (never [] on error)."""
        lister = getattr(self.backup_engine, "list_snapshots", None)
        if lister is None:
            lister = self.backup_engine.snapshots
        snapshots: list[dict] = await lister(target)
        return snapshots

    async def read_manifest(self, snapshot: DrillSnapshot, scratch: Path) -> dict | None:
        """The dump manifest stored in the snapshot.

        Raises DrillRepositoryError when it cannot be restored or is corrupt
        (the repository is what a drill tests). Returns None only for a
        manifest in a format this version doesn't understand (inference is
        used instead).
        """
        short_id = snapshot.display_id
        restore_to = scratch / "manifest"
        try:
            await asyncio.to_thread(restore_to.mkdir, parents=True, exist_ok=True)
            try:
                directory = await self.restore_files(snapshot, [DUMP_MANIFEST_NAME], restore_to)
            except DrillRepositoryError as exc:
                raise DrillRepositoryError(
                    f"restoring the dump manifest from snapshot {short_id} failed: {exc}"
                ) from exc
            path = directory / DUMP_MANIFEST_NAME

            def _load() -> dict | None:
                if not path.is_file():
                    raise DrillRepositoryError(
                        f"the dump manifest is missing after restoring it from snapshot {short_id}"
                    )
                if path.stat().st_size > MAX_MANIFEST_BYTES:
                    logger.warning("Drill: dump manifest is implausibly large; inferring from history")
                    return None
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (ValueError, UnicodeDecodeError) as exc:
                    raise DrillRepositoryError(
                        f"the dump manifest in snapshot {short_id} is unreadable: {exc}"
                    ) from exc
                if isinstance(data, dict) and isinstance(data.get("dumps"), list):
                    return data
                logger.warning("Drill: unrecognised dump manifest format; inferring from history")
                return None

            return await asyncio.to_thread(_load)
        finally:
            await asyncio.to_thread(shutil.rmtree, restore_to, True)
