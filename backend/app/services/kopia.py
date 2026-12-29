"""Read-only, per-drill Kopia connection. Only operator-mounted files contain credentials."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

from pydantic import AfterValidator, BaseModel, Field, TypeAdapter

from app.services.snapshot_provider import DUMP_MANIFEST_NAME, MAX_MANIFEST_BYTES, DrillRepositoryError, DrillSnapshot


def scratch_root() -> Path:
    return Path(os.environ.get("ARKIVE_KOPIA_SCRATCH") or tempfile.gettempdir()) / "arkive-kopia"


def _relative(path: str) -> str:
    if path != "." and not all(re.fullmatch(r"[\w .-]+", p) and p not in (".", "..") for p in path.split("/")):
        raise ValueError("Use a relative path to the published export directory")
    return path


class KopiaSettings(BaseModel):
    kopia_repository_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    kopia_source: str = Field(pattern=r"^[^@\s-][^@\s]*@[^:\s]+:/[^\r\n]*$", max_length=1024)
    kopia_export_path: Annotated[str, Field(max_length=1024), AfterValidator(_relative)]
    kopia_snapshot_max_hours: int = Field(ge=1, le=8760)
    kopia_export_max_hours: int = Field(ge=1, le=8760)

    @classmethod
    def validate_setting(cls, key: str, value: str):
        TypeAdapter(cls.model_fields[key].rebuild_annotation()).validate_python(value)


def _timestamp(value: str, label: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None:
            return parsed
    except (TypeError, ValueError):
        pass
    raise DrillRepositoryError(f"Invalid Kopia {label} timestamp")


def _fresh(at: datetime, hours: int, label: str):
    age = datetime.now(UTC) - at
    if age < -timedelta(minutes=5) or age > timedelta(hours=hours):
        raise DrillRepositoryError(
            f"Kopia {label} age {age.total_seconds() / 3600:.1f} h outside allowed range (max {hours} h)"
        )


class KopiaProvider:
    def __init__(self, settings: KopiaSettings, scratch: Path):
        self.settings = settings
        self.scratch = scratch
        self.snapshot_id = self.snapshot_at = self.export_run = self.export_at = None
        self._files: dict[str, dict] = {}
        self._manifest: dict = {}

    async def _run(self, *args: str, destination: Path | None = None, limit: int = MAX_MANIFEST_BYTES) -> bytes:
        # Never inherit a user's repository, password command, cache, or action settings.
        password = Path(os.getenv("ARKIVE_KOPIA_PASSWORD_FILE", "/run/secrets/kopia-password"))
        try:
            env = {
                "HOME": str(self.scratch),
                "TMPDIR": str(self.scratch),
                "KOPIA_PASSWORD": password.read_text().rstrip("\r\n"),
                "KOPIA_CHECK_FOR_UPDATES": "false",
            }
            proc = await asyncio.create_subprocess_exec(
                os.getenv("ARKIVE_KOPIA_BINARY", "/usr/local/bin/kopia"),
                "--config-file=" + str(self.scratch / "repository.config"),
                "--no-persist-credentials",
                "--disable-file-logging",
                "--disable-content-log",
                "--no-progress",
                *(["--no-use-keychain"] if sys.platform == "darwin" else []),
                *args,
                env=env,
                cwd=self.scratch,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except (OSError, ValueError):
            raise DrillRepositoryError("Kopia unavailable. Check the binary and mounted password file.") from None

        # Stream dump bytes directly to scratch. Never forward CLI output (including storage secrets).
        data = bytearray()
        written = 0
        stream = None
        try:
            if destination:
                stream = destination.open("xb")
            async with asyncio.timeout(1800 if destination else 120):
                while chunk := await proc.stdout.read(256 * 1024):
                    written += len(chunk)
                    if written > limit:
                        raise DrillRepositoryError("Kopia output exceeds expected size")
                    if stream:
                        await asyncio.to_thread(stream.write, chunk)
                    else:
                        data.extend(chunk)
                if await proc.wait():
                    operation = " ".join(args[:2]) if args[0] != "show" else "read object"
                    raise DrillRepositoryError(
                        f"Kopia {operation} failed. Check repository access, credentials and source."
                    )
        except OSError:
            raise DrillRepositoryError("Kopia scratch write failed") from None
        except TimeoutError:
            raise DrillRepositoryError("Kopia operation timed out") from None
        finally:
            if stream:
                stream.close()
            if proc.returncode is None:
                proc.kill()
                await proc.communicate()
        if destination and written != limit:
            raise DrillRepositoryError("Kopia returned a truncated dump")
        return bytes(data)

    async def _json(self, *args: str):
        try:
            return json.loads(await self._run(*args))
        except (ValueError, RecursionError):
            raise DrillRepositoryError("Invalid Kopia metadata or export manifest") from None

    async def select_snapshot(self) -> DrillSnapshot:
        await self._run(
            "repository",
            "connect",
            "from-config",
            "--file=" + os.getenv("ARKIVE_KOPIA_CONFIG_FILE", "/run/secrets/kopia.config"),
            "--readonly",
            "--no-enable-actions",
            "--no-check-for-updates",
            "--cache-directory=" + str(self.scratch / "cache"),
            "--content-cache-size-mb=1",
            "--content-cache-size-limit-mb=2",
            "--metadata-cache-size-mb=8",
            "--metadata-cache-size-limit-mb=16",
        )
        status = await self._json("repository", "status", "--json")
        if status.get("uniqueIDHex") != self.settings.kopia_repository_id:
            raise DrillRepositoryError("Kopia repository identity mismatch")
        options = status.get("clientOptions") or {}
        if options.get("readonly") is not True or options.get("enableActions") is not False:
            raise DrillRepositoryError("Kopia requires read-only access with actions disabled")

        # Include failed checkpoints and repeated content. Otherwise Kopia can hide the newest attempt.
        snapshots = await self._json(
            "snapshot", "list", "--incomplete", "--show-identical", "--json", self.settings.kopia_source
        )
        user, rest = self.settings.kopia_source.split("@", 1)
        host, path = rest.split(":", 1)
        matches = [s for s in snapshots if s.get("source") == {"userName": user, "host": host, "path": path}]
        if not matches:
            raise DrillRepositoryError("No Kopia snapshot for the configured source")
        snap = max(matches, key=lambda s: _timestamp(s.get("startTime"), "snapshot"))
        self.snapshot_id = snap.get("id")
        self.snapshot_at = snap.get("endTime")
        root = snap.get("rootEntry") or {}
        stats = snap.get("stats") or {}
        if (
            not self.snapshot_id
            or not self.snapshot_at
            or snap.get("incomplete")
            or not root.get("obj")
            or stats.get("errorCount") != 0
            or stats.get("ignoredErrorCount")
            or (root.get("summ") or {}).get("numFailed")
        ):
            raise DrillRepositoryError("Newest Kopia snapshot is incomplete or contains errors")
        _fresh(_timestamp(self.snapshot_at, "snapshot"), self.settings.kopia_snapshot_max_hours, "snapshot")
        return DrillSnapshot(root["obj"], self.snapshot_id)

    async def _directory(self, path: str) -> dict[str, dict]:
        directory = await self._json("show", path)
        if not isinstance(directory, dict) or not isinstance(directory.get("entries"), list):
            raise DrillRepositoryError("Invalid Kopia export directory")
        files = {}
        for entry in directory["entries"]:
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or entry["name"] in files:
                raise DrillRepositoryError("Invalid Kopia directory entry")
            files[entry["name"]] = entry
        return files

    async def list_files(self, snapshot: DrillSnapshot) -> dict[str, dict]:
        base = snapshot.id
        if self.settings.kopia_export_path != ".":
            base += "/" + self.settings.kopia_export_path
        runs = await self._directory(base)
        newest = None
        for run, entry in runs.items():
            if entry.get("type") != "d" or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run):
                raise DrillRepositoryError("Unexpected entry in Kopia export directory")
            files = await self._directory(f"{base}/{run}")
            meta = files.pop(DUMP_MANIFEST_NAME, {})
            if meta.get("type") != "f" or not meta.get("obj") or not 0 < meta.get("size", 0) <= MAX_MANIFEST_BYTES:
                raise DrillRepositoryError("Missing or invalid Kopia export manifest")
            manifest = await self._json("show", meta["obj"])
            if not isinstance(manifest, dict):
                raise DrillRepositoryError("Invalid Kopia export manifest")
            generated = _timestamp(manifest.get("generated_at"), "manifest")
            if newest == generated:
                raise DrillRepositoryError("Ambiguous Kopia export manifest timestamps")
            if newest is None or generated > newest:
                newest = generated
                self.export_run, self.export_at = run, manifest["generated_at"]
                self._files, self._manifest = files, manifest
        if newest is None:
            raise DrillRepositoryError("No published Kopia export")
        _fresh(newest, self.settings.kopia_export_max_hours, "export")
        self._validate_manifest()
        return {**self._files, DUMP_MANIFEST_NAME: {}}

    def _validate_manifest(self):
        dumps = self._manifest.get("dumps")
        if self._manifest.get("version") != 1 or not isinstance(dumps, list) or not dumps:
            raise DrillRepositoryError("Empty or unsupported Kopia export manifest")
        seen = set()
        for item in dumps:
            if not isinstance(item, dict):
                raise DrillRepositoryError("Invalid Kopia manifest entry")
            name = item.get("file")
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name in (".", ".."):
                raise DrillRepositoryError("Invalid Kopia manifest filename")
            entry = self._files.get(name, {})
            if (
                name in seen
                or entry.get("type") != "f"
                or not entry.get("obj")
                or not isinstance(entry.get("size"), int)
                or entry["size"] <= 0
                or entry["size"] != item.get("size_bytes")
                or not isinstance(item.get("container_name"), str)
                or not item.get("container_name")
                or not item.get("db_type")
                or item.get("kind") not in ("database", "globals", "accounts")
                or item.get("integrity") not in ("ok", "skipped", "unverifiable")
            ):
                raise DrillRepositoryError("Incomplete Kopia export or inconsistent manifest")
            seen.add(name)
        if seen != self._files.keys() or not any(d["kind"] == "database" for d in dumps):
            raise DrillRepositoryError("Kopia manifest does not cover the export")

    async def read_manifest(self, snapshot: DrillSnapshot, scratch: Path) -> dict:
        return self._manifest

    async def restore_files(self, snapshot: DrillSnapshot, names: list[str], destination: Path) -> Path:
        destination.mkdir()
        for name in names:
            entry = self._files[name]
            await self._run("show", entry["obj"], destination=destination / name, limit=entry["size"])
        return destination
