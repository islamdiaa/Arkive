"""Publish complete database exports for external snapshot tools."""

import logging
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

from app.services.db_dumper import DUMP_MANIFEST_NAME, DumpResult, read_dump_manifest
from app.services.db_exclusions import identity

logger = logging.getLogger("arkive.database_export")


class DatabaseExport:
    """One private staging area per job, serialized by the backup lock."""

    def __init__(self, config_dir: Path, job_id: str, run_id: str):
        if not all(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", part) for part in (job_id, run_id)):
            raise ValueError("Invalid database export ID")
        root = config_dir / "exports" / job_id
        self.staging = root / ".staging"
        self._prepared = False
        self.ready = root / "ready"
        self.destination = self.ready / run_id

    def prepare(self) -> None:
        for path in (self.ready.parent.parent, self.ready.parent, self.ready):
            if path.is_symlink():
                raise ValueError("Export directories must not be symbolic links")
            path.mkdir(mode=0o700, exist_ok=True)
        if self.staging.is_symlink():
            raise ValueError("Export staging must not be a symbolic link")
        if self.staging.exists():
            if not (self.staging / ".arkive-export").is_file():
                raise ValueError("Refusing to clean unknown staging directory")
            shutil.rmtree(self.staging)
        self.staging.mkdir(mode=0o700)
        self._prepared = True
        (self.staging / ".arkive-export").touch(mode=0o600)

    def discard(self) -> None:
        if self._prepared and self.staging.exists():
            shutil.rmtree(self.staging)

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
            if not (folder / DUMP_MANIFEST_NAME).is_file():
                return "Cannot verify previous export manifest"
            manifest = read_dump_manifest(folder, strict=True)
            try:
                published_at = datetime.fromisoformat(manifest["generated_at"])
            except (KeyError, TypeError, ValueError):
                return "Cannot verify previous export manifest"
            if published_at.tzinfo is None or published_at > datetime.now(UTC) or not manifest["dumps"]:
                return "Cannot verify previous export manifest"
            previous.append((published_at, folder, manifest["dumps"]))

        if previous:
            # Only use mtime to break ties between sets published in the same second.
            previous.sort(key=lambda item: (item[0], item[1].stat().st_mtime_ns), reverse=True)
            published_at, _, dumps = previous[0]
            current = {identity(e) for e in entries if e["kind"] == "database"}
            missing = [e for e in dumps if e["kind"] == "database" and identity(e) not in current | exclusions]
            if missing and published_at >= loss_cutoff:
                return "Missing databases: " + ", ".join(f"{e['container_name']}/{e['db_name']}" for e in missing)

        (self.staging / ".arkive-export").unlink()
        self.staging.rename(self.destination)
        for _, old, _ in previous[1:]:
            try:
                shutil.rmtree(old)
            except OSError as exc:
                logger.warning("Could not prune old database export %s: %s", old, exc)
        return None
