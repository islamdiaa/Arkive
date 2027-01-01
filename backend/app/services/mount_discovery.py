"""Read-only inventory of mounts attached to Docker containers."""

import os
import stat
from collections.abc import Callable
from pathlib import Path

from app.utils.mounts import own_container_id

SYSTEM_ROOTS = ("/proc", "/sys", "/dev", "/run", "/var/run", "/etc", "/var/lib/docker")


def _absolute(value: str) -> str | None:
    if not isinstance(value, str) or not value.startswith("/") or ".." in value.split("/"):
        return None
    return os.path.normpath(value)


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _overlap(path: str, root: str) -> bool:
    return _under(path, root) or _under(root, path)


def _translate(source: str, mappings: list[tuple[str, str]], shadowed: list[str]) -> str | None:
    """Use actual self mounts; reject paths hidden by a different nested mount."""
    for host, dest in sorted(mappings, key=lambda pair: (-len(pair[0]), pair[1])):
        if not _under(source, host):
            continue
        candidate = os.path.normpath(os.path.join(dest, os.path.relpath(source, host)))
        if any(_under(candidate, root) or _under(root, candidate) for root in shadowed):
            continue
        reverse = max((pair for pair in mappings if _under(candidate, pair[1])), key=lambda pair: len(pair[1]))
        nested = [pair for pair in mappings if pair[1] != candidate and _under(pair[1], candidate)]
        if any(os.path.normpath(os.path.join(source, os.path.relpath(d, candidate))) != h for h, d in nested):
            continue
        if os.path.normpath(os.path.join(reverse[0], os.path.relpath(candidate, reverse[1]))) == source:
            return candidate
    return None


def _classify(
    kind: str,
    source: str,
    mappings: list[tuple[str, str]],
    protected: list[str],
    shadowed: list[str],
    rewrite_path: Callable[[str], str] | None = None,
) -> tuple:
    if kind not in ("bind", "volume"):
        return None, "excluded", "Non-persistent or unsupported mount type", None
    source = _absolute(source)
    if not source:
        return None, "unavailable", "Docker did not provide an absolute source", None
    # Docker-managed volume paths are expected below /var/lib/docker.
    roots = SYSTEM_ROOTS if kind == "bind" else SYSTEM_ROOTS[:-1]
    if source == "/" or any(_overlap(source, root) for root in roots):
        return None, "excluded", "System path", None
    if source.endswith(".sock"):
        return None, "excluded", "Socket path", None
    # Prefer the exact Docker source. A pool alias is not a way around a
    # shadowed direct mapping. Keep the original source for display and grouping.
    rewritten = _absolute(rewrite_path(source)) if kind == "bind" and rewrite_path else None
    path = _translate(source, mappings, shadowed)
    if path is None and rewritten and rewritten != source and not any(_under(source, host) for host, _ in mappings):
        path = _translate(rewritten, mappings, shadowed)
    if any(_overlap(candidate, root) for candidate in (source, rewritten) if candidate for root in protected):
        return path, "excluded", "Overlaps Arkive configuration, cache or backup storage", None
    if path is None:
        return None, "unavailable", "No verified mount mapping into Arkive", None
    try:
        if os.path.realpath(path) != path:
            return path, "unavailable", "Path contains a symbolic link; mapping not verified", None
        mode = os.stat(path).st_mode
        if stat.S_ISDIR(mode):
            if not os.access(path, os.R_OK | os.X_OK):
                return path, "unavailable", "Directory is not readable/searchable", "directory"
            # Probe only the root; never recurse or open application data.
            with os.scandir(path) as entries:
                next(entries, None)
            if (Path(path) / ".arkive-exclude").exists():
                return path, "excluded", "Arkive exclusion marker present", "directory"
            return path, "accessible", "Root readable; contents not verified", "directory"
        if stat.S_ISREG(mode):
            if os.access(path, os.R_OK):
                return path, "accessible", "File readable", "file"
            return path, "unavailable", "File is not readable", "file"
        return path, "excluded", "Special file (socket, device or FIFO)", None
    except OSError:
        return path, "unavailable", "Mapped path cannot be read", None


def _mounts(container) -> list[dict]:
    mounts = list(container.attrs.get("Mounts") or [])
    destinations = {mount.get("Destination") for mount in mounts}
    for dest in container.attrs.get("HostConfig", {}).get("Tmpfs") or {}:
        if dest not in destinations:
            mounts.append({"Type": "tmpfs", "Destination": dest})
    return mounts


def scan_mounts(docker, protected_paths: list[str], rewrite_path: Callable[[str], str] | None = None) -> dict:
    """Inspect all containers (including stopped); never change backup configuration."""
    containers = docker.containers.list(all=True, ignore_removed=True)
    own_id = own_container_id()
    own = next((c for c in containers if c.id == own_id), None)
    mappings = []
    shadowed = []
    if own is not None:
        for mount in _mounts(own):
            source = _absolute(mount.get("Source", ""))
            dest = _absolute(mount.get("Destination", ""))
            if source and dest and mount.get("Type") in ("bind", "volume"):
                mappings.append((source, dest))
            elif dest:
                shadowed.append(dest)
    protected = []
    for path in protected_paths:
        matching = [(host, dest) for host, dest in mappings if _under(path, dest)]
        if matching:
            host, dest = max(matching, key=lambda pair: len(pair[1]))
            root = os.path.normpath(os.path.join(host, os.path.relpath(path, dest)))
            protected.append(root)
            if rewrite_path:
                rewritten = _absolute(rewrite_path(root))
                if rewritten and rewritten != root:
                    protected.append(rewritten)
    items = {}
    for container in containers:
        for mount in _mounts(container):
            kind = mount.get("Type", "unknown")
            source = mount.get("Source") or ""
            name = mount.get("Name") or ""
            destination = mount.get("Destination") or ""
            # Source-less mounts (e.g. tmpfs) are container-specific.
            key = (kind, _absolute(source) or source, name) if source else (kind, container.id, destination)
            if key not in items:
                path, status, reason, path_kind = _classify(kind, source, mappings, protected, shadowed, rewrite_path)
                items[key] = {
                    "type": kind,
                    "source": source,
                    "volume_name": name or None,
                    "arkive_path": path,
                    "status": status,
                    "reason": reason,
                    "path_kind": path_kind,
                    "consumers": [],
                }
            items[key]["consumers"].append(
                {
                    "container": container.name,
                    "status": container.status,
                    "destination": destination,
                    "read_only": not mount.get("RW", True),
                    "is_arkive": container.id == own_id,
                }
            )
    for item in items.values():
        if item["status"] != "excluded" and all(c["is_arkive"] for c in item["consumers"]):
            item["status"] = "excluded"
            item["reason"] = "Used only by Arkive; not an application mount"
    return {
        "mounts": sorted(items.values(), key=lambda item: (item["source"], item["type"], item["volume_name"] or "")),
        "container_count": len(containers),
        "mapping_verified": own is not None,
    }
