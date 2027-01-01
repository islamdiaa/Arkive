"""Helpers for building restic repository paths from Arkive targets."""

import posixpath
import re

_OBJECT_STORE_TYPES = {"b2", "s3", "wasabi"}


def existing_remote_location(config: dict) -> tuple[str, str]:
    """Validate a named remote and its exact directory without adding Arkive's subdirectory."""
    name = config.get("remote_name", "")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}", name):
        raise ValueError("Remote name must contain only letters, digits, underscores or hyphens")
    path = config.get("remote_path", "")
    if not isinstance(path, str) or not re.fullmatch(r"[A-Za-z0-9_./-]*", path) or path.startswith("/"):
        raise ValueError(
            "Remote directory must be relative and contain only letters, digits, dots, underscores, hyphens or slashes"
        )
    if any(part in (".", "..") for part in path.split("/")):
        raise ValueError("Remote directory must not contain dot or parent segments")
    return name, path


def existing_remote(config: dict) -> str:
    name, _ = existing_remote_location(config)
    return name


def rclone_remote_name(target: dict) -> str:
    if target.get("type") == "rclone":
        return existing_remote(target.get("config", {}) or {})
    return str(target.get("id", ""))


def managed_rclone_location(target: dict, target_id_fallback: str = "TARGET") -> tuple[str, str]:
    """Return the remote and repository directory used for Arkive-managed backups."""
    config = target.get("config", {}) or {}
    path_parts: list[str] = []

    bucket = str(config.get("bucket", "") or "").strip().strip("/")
    if target.get("type") in _OBJECT_STORE_TYPES and bucket:
        path_parts.append(bucket)

    if target.get("type") == "rclone":
        remote, remote_path = existing_remote_location(config)
    else:
        remote = target.get("id", target_id_fallback)
        remote_path = str(config.get("remote_path", "") or "").strip()
    remote_path = remote_path.strip("/")
    if remote_path:
        path_parts.append(remote_path)

    path_parts.append("arkive-backups")
    return remote, posixpath.join(*path_parts)


def build_repo_path(target: dict, target_id_fallback: str = "TARGET") -> str:
    """Return the effective restic repository path for a target."""
    if target.get("type") == "local":
        local_path = target.get("config", {}).get("path", "/data/local-backup")
        return f"{local_path}/arkive-repo"

    remote, repo_path = managed_rclone_location(target, target_id_fallback)
    return f"rclone:{remote}:{repo_path}"
