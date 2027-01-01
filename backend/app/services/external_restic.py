"""Read an independently managed Restic repository through a mounted profile."""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
from contextlib import nullcontext, suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Annotated, Self

from pydantic import AfterValidator, BaseModel, Field, TypeAdapter, model_validator

from app.services.external_snapshot import ExternalEntry, ExternalSnapshotProvider, timestamp
from app.services.repo_paths import existing_remote_location
from app.services.snapshot_provider import MAX_MANIFEST_BYTES, DrillRepositoryError, DrillSnapshot

_KEY = r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}"
_ID = re.compile(r"[0-9a-f]{64}")
_TEXT = r"^[^\x00-\x1f\x7f]+$"


def _absolute(path: str) -> str:
    if (
        not path.startswith("/")
        or path.startswith("//")
        or "\\" in path
        or ".." in path.split("/")
        or str(PurePosixPath(path)) != path
    ):
        raise ValueError("Use a canonical absolute path to the published exports")
    return path


class ExternalResticSettings(BaseModel):
    external_restic_primary: str = Field(pattern=f"^{_KEY}$")
    external_restic_secondary: str = Field(default="", pattern=f"^({_KEY})?$")
    external_restic_tag: str = Field(pattern=_TEXT, max_length=256)
    external_restic_host: str = Field(default="", pattern=r"^[^\x00-\x20\x7f]*$", max_length=256)
    external_restic_export_path: Annotated[str, Field(pattern=_TEXT, max_length=1024), AfterValidator(_absolute)]
    external_restic_snapshot_max_hours: int = Field(default=24, ge=1, le=8760)
    external_restic_export_max_hours: int = Field(default=24, ge=1, le=8760)

    @classmethod
    def validate_setting(cls, key: str, value: str):
        TypeAdapter(cls.model_fields[key].rebuild_annotation()).validate_python(value)

    @model_validator(mode="after")
    def _selectors(self) -> Self:
        if self.external_restic_primary == self.external_restic_secondary or not self.external_restic_tag.strip():
            raise ValueError("Use distinct locations and an exact tag")
        return self

    @property
    def locations(self) -> tuple[str, ...]:
        return tuple(key for key in (self.external_restic_primary, self.external_restic_secondary) if key)


@dataclass(frozen=True)
class ExternalResticProfile:
    key: str
    label: str
    repository_id: str
    repository: str = field(repr=False)
    directory: Path = field(repr=False)


def _profiles() -> Path:
    return Path(os.getenv("ARKIVE_RESTIC_PROFILES", "/run/secrets/arkive-restic"))


def _locator(value: str) -> str:
    if value.startswith("/"):
        return str(Path(_absolute(value.rstrip("/") or "/")).resolve())
    backend, name, path = value.split(":", 2)
    if backend != "rclone":
        raise ValueError
    name, path = existing_remote_location({"remote_name": name, "remote_path": path})
    return f"rclone:{name}:" + "/".join(part for part in path.split("/") if part)


def load_profile(key: str) -> ExternalResticProfile:
    try:
        if not re.fullmatch(_KEY, key):
            raise ValueError
        directory = _profiles() / key
        if directory.is_symlink():
            raise ValueError
        config = directory / "profile.json"
        if not config.is_file() or config.is_symlink() or config.stat().st_size > 16384:
            raise ValueError
        data = json.loads(config.read_bytes())
        label, identity = data["label"], data["repository_id"]
        if not _ID.fullmatch(identity) or not re.fullmatch(_TEXT, label) or not label.strip() or len(label) > 128:
            raise ValueError
        repository = _locator(data["repository"])
        files = ["password", "rclone.conf"] if repository.startswith("rclone:") else ["password"]
        for name in files:
            path = directory / name
            if path.is_symlink() or not path.is_file() or not path.stat().st_size:
                raise ValueError
        return ExternalResticProfile(key, label, identity, repository, directory)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        raise DrillRepositoryError("External Restic profile is missing or invalid") from None


def discover_profiles() -> list[ExternalResticProfile]:
    profiles = []
    try:
        for path in sorted(_profiles().iterdir()):
            with suppress(DrillRepositoryError):
                profiles.append(load_profile(path.name))
    except OSError:
        return []
    return profiles


def _json(data: bytes):
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        raise DrillRepositoryError("Malformed Restic metadata") from None


class ExternalResticProvider(ExternalSnapshotProvider):
    def __init__(self, settings: ExternalResticSettings, profile: ExternalResticProfile, scratch: Path):
        super().__init__(settings.external_restic_snapshot_max_hours, settings.external_restic_export_max_hours)
        self.settings = settings
        self.profile = profile
        self.scratch = scratch
        self.repository_verified = False

    async def _run(self, *args: str, destination: Path | None = None, limit: int = MAX_MANIFEST_BYTES) -> bytes:
        # Keep secrets off the command line and never inherit password commands or managed target credentials.
        env = {
            "HOME": str(self.scratch),
            "TMPDIR": str(self.scratch),
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "RESTIC_REPOSITORY": self.profile.repository,
            "RESTIC_PASSWORD_FILE": str(self.profile.directory / "password"),
            "RCLONE_CONFIG": str(self.profile.directory / "rclone.conf"),
        }
        try:
            proc = await asyncio.create_subprocess_exec(
                "/usr/local/bin/restic",
                "--no-lock",
                "--no-cache",
                *args,
                env=env,
                cwd=self.scratch,
                start_new_session=True,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except (OSError, ValueError):
            raise DrillRepositoryError("Restic unavailable. Check the binary and scratch storage.") from None

        data = bytearray()
        written = 0
        try:
            async with asyncio.timeout(1800 if destination else 120):
                if proc.stdout is None:
                    raise DrillRepositoryError("Missing Restic output stream")
                with destination.open("xb") if destination else nullcontext() as stream:
                    while chunk := await proc.stdout.read(256 * 1024):
                        written += len(chunk)
                        if written > limit:
                            raise DrillRepositoryError("Restic output exceeds expected size")
                        if stream:
                            await asyncio.to_thread(stream.write, chunk)
                        else:
                            data.extend(chunk)
                if await proc.wait():
                    raise DrillRepositoryError(f"Restic {args[0]} failed. Check repository access and credentials.")
        except TimeoutError:
            raise DrillRepositoryError("Restic operation timed out") from None
        except OSError:
            raise DrillRepositoryError("Restic read or scratch write failed") from None
        finally:
            if proc.returncode is None:
                # Terminate the rclone child too, including on task cancellation.
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                await proc.communicate()
        return bytes(data)

    async def _select(self) -> tuple[DrillSnapshot, str, str]:
        config = _json(await self._run("cat", "config"))
        if not isinstance(config, dict) or config.get("id") != self.profile.repository_id:
            raise DrillRepositoryError("Restic repository identity mismatch")
        self.repository_verified = True
        snapshots = _json(await self._run("snapshots", "--json"))
        if not isinstance(snapshots, list):
            raise DrillRepositoryError("Invalid Restic snapshot list")

        host = self.settings.external_restic_host
        matches = []
        for snap in snapshots:
            if not isinstance(snap, dict):
                raise DrillRepositoryError("Invalid Restic snapshot")
            tags = snap.get("tags")
            if tags is None:
                continue
            if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
                raise DrillRepositoryError("Invalid Restic snapshot tags")
            if self.settings.external_restic_tag in tags and (not host or snap.get("hostname") == host):
                matches.append((timestamp(snap.get("time"), "snapshot"), snap))
        if not matches:
            raise DrillRepositoryError("No Restic snapshot for the configured tag and host")
        matches.sort(key=lambda pair: pair[0], reverse=True)
        if len(matches) > 1 and matches[0][0] == matches[1][0]:
            raise DrillRepositoryError("Ambiguous newest Restic snapshot")
        newest = matches[0][1]
        identity = newest.get("id")
        if not isinstance(identity, str) or not _ID.fullmatch(identity):
            raise DrillRepositoryError("Invalid Restic snapshot ID")
        summary = newest.get("summary", {})
        if not isinstance(summary, dict) or newest.get("incomplete") or newest.get("errors") or summary.get("errors"):
            raise DrillRepositoryError("Newest Restic snapshot is incomplete or contains errors")
        root = self.settings.external_restic_export_path
        paths = newest.get("paths")
        if not isinstance(paths, list) or not any(
            isinstance(path, str) and ".." not in path.split("/") and PurePosixPath(root).is_relative_to(path)
            for path in paths
        ):
            raise DrillRepositoryError("Newest Restic snapshot does not cover the export path")
        return DrillSnapshot(identity, identity, {"name": self.profile.label}), newest["time"], root

    async def _directory(self, snapshot: DrillSnapshot, reference: str) -> list[ExternalEntry]:
        lines = iter((await self._run("ls", "--json", "--", snapshot.id, reference)).splitlines())
        header = _json(next(lines, b"{}"))
        if not isinstance(header, dict) or header.get("message_type") != "snapshot" or header.get("id") != snapshot.id:
            raise DrillRepositoryError("Unexpected Restic snapshot in directory listing")
        entries = []
        found = reference == "/"
        for line in lines:
            node = _json(line)
            if not isinstance(node, dict) or node.get("message_type") != "node":
                raise DrillRepositoryError("Malformed Restic directory listing")
            path, name, kind = node.get("path"), node.get("name"), node.get("type")
            if not found and path == reference and kind == "dir" and name == PurePosixPath(reference).name:
                found = True
                continue
            if not isinstance(name, str) or "/" in name or path != reference.rstrip("/") + "/" + name:
                raise DrillRepositoryError("Unexpected path in Restic directory listing")
            size = node.get("size", 0)
            if not isinstance(kind, str) or type(size) is not int:
                raise DrillRepositoryError("Invalid Restic file metadata")
            entries.append(ExternalEntry(name, kind, size, path))
        if not found:
            raise DrillRepositoryError("Missing Restic export directory")
        return entries

    async def _read(self, snapshot: DrillSnapshot, entry: ExternalEntry, destination: Path | None = None) -> bytes:
        return await self._run("dump", "--", snapshot.id, entry.reference, destination=destination, limit=entry.size)
