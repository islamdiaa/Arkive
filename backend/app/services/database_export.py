"""Publish complete database exports for external snapshot tools."""

import logging
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

from app.services.db_dumper import DUMP_MANIFEST_NAME, DumpResult, read_dump_manifest
from app.services.db_exclusions import identity

logger = logging.getLogger("arkive.database_export")
_MARKER = ".arkive-export"


def _create_work_dir(folder: Path) -> None:
    folder.mkdir(mode=0o700)
    (folder / _MARKER).touch(mode=0o600, exist_ok=False)


def _remove_work_dir(folder: Path) -> None:
    """Keep proof of ownership until all contents have been removed."""
    if folder.is_symlink():
        raise ValueError(f"Export directory must not be a symbolic link: {folder}")
    if not folder.exists():
        return
    marker = folder / _MARKER
    if marker.is_symlink() or not marker.is_file():
        # A stop between mkdir and touch, or unlink and rmdir, leaves an empty folder.
        if any(folder.iterdir()):
            raise ValueError(f"Refusing to clean unknown export directory: {folder}")
        folder.rmdir()
        return
    for entry in folder.iterdir():
        if entry == marker:
            continue
        if not entry.is_symlink() and entry.is_dir():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    marker.unlink()
    folder.rmdir()


class DatabaseExport:
    """One private staging area per job, serialized by the backup lock."""

    def __init__(self, config_dir: Path, job_id: str, run_id: str):
        if not all(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", part) for part in (job_id, run_id)):
            raise ValueError("Invalid database export ID")
        root = config_dir / "exports" / job_id
        self.staging = root / ".staging"
        self.pruning = root / ".pruning"
        self._prepared = False
        self.ready = root / "ready"
        self.destination = self.ready / run_id

    def prepare(self) -> None:
        for path in (self.ready.parent.parent, self.ready.parent, self.ready):
            if path.is_symlink():
                raise ValueError("Export directories must not be symbolic links")
            path.mkdir(mode=0o700, exist_ok=True)
        _remove_work_dir(self.pruning)
        _remove_work_dir(self.staging)
        _create_work_dir(self.staging)
        self._prepared = True

    def discard(self) -> None:
        if self._prepared:
            _remove_work_dir(self.staging)

    def publish(self, results: list[DumpResult], exclusions: set[str], loss_cutoff: datetime) -> str | None:
        """Return a coverage warning without publishing if a database disappeared."""
        entries = read_dump_manifest(self.staging, strict=True)["dumps"]
        sizes = {Path(r.dump_path).name: r.dump_size_bytes for r in results if r.status == "success"}
        if not sizes or len(entries) != len(sizes) or {e["file"]: e["size_bytes"] for e in entries} != sizes:
            raise ValueError("Export manifest missing or incomplete")
        for name, size in sizes.items():
            file = self.staging / name
            if not size or not file.is_file() or file.is_symlink() or file.stat().st_size != size:
                raise ValueError(f"Invalid export file: {name}")

        # Only prune directories created by Arkive, never arbitrary files in a bind mount.
        previous = []
        for folder in self.ready.iterdir():
            if not re.fullmatch("[a-f0-9]{8}", folder.name) or folder.is_symlink() or not folder.is_dir():
                continue
            warning = f"Cannot verify previous export manifest in {folder.name}"
            if not (folder / DUMP_MANIFEST_NAME).is_file():
                return warning
            manifest = read_dump_manifest(folder, strict=True)
            try:
                published_at = datetime.fromisoformat(manifest["generated_at"])
            except (KeyError, TypeError, ValueError):
                return warning
            if published_at.tzinfo is None or published_at > datetime.now(UTC) or not manifest["dumps"]:
                return warning
            previous.append((published_at, folder, manifest["dumps"]))

        if previous:
            # Only use mtime to break ties between sets published in the same second.
            previous.sort(key=lambda item: (item[0], item[1].stat().st_mtime_ns), reverse=True)
            published_at, _, dumps = previous[0]
            current = {identity(e) for e in entries if e["kind"] == "database"}
            missing = [e for e in dumps if e["kind"] == "database" and identity(e) not in current | exclusions]
            if missing and published_at >= loss_cutoff:
                return "Missing databases: " + ", ".join(f"{e['container_name']}/{e['db_name']}" for e in missing)

        self.staging.rename(self.destination)
        self._prepared = False
        try:
            (self.destination / _MARKER).unlink()
        except OSError as exc:
            logger.warning("Could not remove export marker in %s: %s", self.destination, exc)

        # A stopped recursive delete must never leave a partial set in ready.
        if len(previous) > 1:
            try:
                _create_work_dir(self.pruning)
                for _, old, _ in previous[1:]:
                    old.rename(self.pruning / old.name)
                _remove_work_dir(self.pruning)
            except OSError as exc:
                logger.warning("Could not prune old database exports in %s: %s", self.pruning, exc)
        return None
