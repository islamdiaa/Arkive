"""Find out whether a named rclone remote stores its data on this machine.

An administrator's remote can be a plain local path, or a wrapper (alias,
crypt, union, ...) around one. rclone reports such a remote as working, so
Arkive has to look at the path itself: inside the container's own filesystem
every backup would be lost with the next update.
"""

from __future__ import annotations

import configparser
import csv
import os
import posixpath
import re
from pathlib import Path

from app.services.repo_paths import build_repo_path
from app.utils.mounts import ephemeral_path_reason

# Wrappers that store data under other names or in other files than the ones
# they show, so only the folder they start from is known.
_OPAQUE_WRAPPERS = frozenset({"cache", "chunker", "compress", "crypt", "hasher"})
# "remote:path", "remote,option=value:path" or, on the fly, ":backend:path".
# Without a colon before the first slash, rclone reads a local path.
_REMOTE_RE = re.compile(r"(:?)([^:/,]+)(?:,[^:]*)?:(.*)", re.S)


class RemoteStorageError(ValueError):
    """The remote works, but a backup stored there would not last."""


def _read_remotes(rclone_config: Path) -> dict[str, dict[str, str]]:
    parser = configparser.ConfigParser(
        interpolation=None, strict=False, allow_no_value=True, default_section="\0", delimiters=("=",)
    )
    try:
        # rclone ignores indentation; configparser would join such a line to the one above.
        lines = Path(rclone_config).read_text(encoding="utf-8").splitlines()
        parser.read_string("\n".join(line.strip() for line in lines))
    except (OSError, UnicodeError, configparser.Error):
        return {}
    return {name: {key: value or "" for key, value in parser[name].items()} for name in parser.sections()}


def local_repository_paths(rclone_config: Path, target: dict) -> list[tuple[str, bool]]:
    """Local paths that hold the repository of an ``rclone`` target.

    Each path comes with True when it is the repository folder itself, and
    False when it is the folder a wrapper such as crypt keeps it in. The list
    is empty when no local path is known, which is not proof of a remote copy.
    """
    remotes = _read_remotes(rclone_config)
    found: list[tuple[str, bool]] = []

    def add_local(path: str, exact: bool) -> None:
        # restic starts rclone in Arkive's working directory.
        entry = (os.path.abspath(path or "."), exact)
        if entry not in found:
            found.append(entry)

    def follow(spec: str, rest: str, exact: bool, seen: frozenset[str]) -> None:
        match = _REMOTE_RE.fullmatch(spec)
        if match is None:
            add_local(posixpath.join(spec, rest), exact)
            return
        on_the_fly, name, base = match.groups()
        path = posixpath.join(base, rest) if rest else base
        if not on_the_fly:
            walk(name, path, exact, seen)
        elif name == "local":
            add_local(path, exact)

    def walk(name: str, path: str, exact: bool, seen: frozenset[str]) -> None:
        section = remotes.get(name)
        if section is None or name in seen:
            return
        seen = seen | {name}
        kind = section.get("type", "").strip().lower()
        remote = section.get("remote", "").strip()
        if kind == "local":
            add_local(path, exact)
        elif kind == "alias":
            follow(remote, path.lstrip("/"), exact, seen)
        elif kind in _OPAQUE_WRAPPERS:
            follow(remote, "", False, seen)
        elif kind in ("union", "combine"):
            for upstream in _upstreams(section.get("upstreams", "")):
                rest = path.lstrip("/")
                if kind == "combine":
                    folder, _, upstream = upstream.partition("=")
                    first, _, rest = rest.partition("/")
                    if first != folder:
                        continue
                elif upstream.endswith((":ro", ":nc")):
                    continue  # rclone creates no files there
                else:
                    upstream = upstream.removesuffix(":writeback")
                follow(upstream, rest, exact, seen)

    # "rclone:<remote>:<path>", with a validated remote name and path.
    _, name, path = build_repo_path(target).split(":", 2)
    walk(name, path, True, frozenset())
    return found


def _upstreams(value: str) -> list[str]:
    """Split a space-separated list the way rclone does, with "quoted items"."""
    return [item for row in csv.reader([value.strip()], delimiter=" ") for item in row if item]


def check_remote_storage(rclone_config: Path, target: dict) -> None:
    """Raise RemoteStorageError when backups on this remote would be lost."""
    for path, _exact in local_repository_paths(rclone_config, target):
        reason = ephemeral_path_reason(os.path.realpath(path))
        if reason:
            raise RemoteStorageError(
                f"This rclone remote stores its data in {path}, which is not persistent storage ({reason}); "
                "backups there are lost when the container is re-created. Use a Local path target on a mapped "
                "host directory, or point the remote at one."
            )
