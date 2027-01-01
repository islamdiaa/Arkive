"""Restore drills: prove database dumps restore FROM the backup repository.

Weekly verification only inspects the dump files sitting on local disk. A
drill retrieves selected dumps from a repository snapshot and loads
them into a database instance, the way a real disaster recovery would.

- SQLite dumps are opened read-only and must pass ``PRAGMA integrity_check``.
- Postgres / MariaDB / MySQL dumps are loaded into a throwaway container
  started from the source container's own image (no network, CPU/memory
  capped, labelled ``arkive.drill``), then the restored user tables are
  counted and compared with the ``CREATE TABLE`` statements in the dump.

A drill never holds the backup lock (restic restore is non-exclusive) and
never touches a live database container. Its throwaway containers and scratch
files are always removed, and a crash mid-drill is cleaned up at the next
startup (``recover_after_restart`` / ``remove_leftover_containers``).
"""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import tarfile
import time
import uuid
import zlib
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import aiosqlite

from app.core.activity import log_activity
from app.core.config import ArkiveConfig
from app.services import sqlite_checks
from app.services.db_dumper import dump_prefix, mysql_login_refused
from app.services.external_restic import ExternalResticProvider, ExternalResticSettings, load_profile
from app.services.external_snapshot import ExternalSnapshotProvider, scratch_root
from app.services.lock_manager import BackupLockManager
from app.services.mysql_accounts import ACCOUNTS_DB_NAME, ACCOUNTS_KIND
from app.services.settings_store import DEFAULTS, get_int_setting
from app.services.snapshot_provider import DUMP_MANIFEST_NAME as DUMP_MANIFEST_NAME
from app.services.snapshot_provider import MAX_MANIFEST_BYTES as MAX_MANIFEST_BYTES
from app.services.snapshot_provider import (
    DrillRepositoryError,
    DrillSnapshot,
    NoDrillSnapshot,
    ResticProvider,
    SnapshotProvider,
)
from app.utils.mounts import host_path_for, running_in_container
from app.utils.redact import redact_credentials

logger = logging.getLogger("arkive.restore_drill")

DRILL_LABEL = "arkive.drill"
DRILL_DIR_PREFIX = "drill-"
# Ownership marker written into every drill scratch dir; the startup sweep only
# deletes directories that carry it (users may restore into restore_dir too).
DRILL_MARKER = ".arkive-drill"
_DRILL_DIR_RE = re.compile(r"^drill-([0-9a-f]{32})$")

MIB = 1024 * 1024
# Without a host path for the restore dir, the drill database lives in
# Docker's own storage (docker.img on Unraid), so only small dumps are drilled.
NO_HOST_PATH_MAX_BYTES = 512 * MIB

SQL_SERVER_TYPES = frozenset({"postgres", "mariadb", "mysql"})
DRILLABLE_TYPES = SQL_SERVER_TYPES | {"sqlite"}
NOT_DRILLED_TYPES = frozenset({"mongodb", "redis"})
# In the message of a drill skipped because the snapshot held dumps but none it
# can test (untested types, roles dumps, over the size limit). The setup
# checklist looks for it to accept a file restore test instead.
NOTHING_TO_DRILL = "has no drill-testable database dumps"

PG_DUMP_TRAILER = b"PostgreSQL database dump complete"
PG_DUMPALL_TRAILER = b"PostgreSQL database cluster dump complete"
MYSQL_DUMP_TRAILER = b"-- Dump completed"

_SQLITE_EXTENSIONS = (".sqlite3", ".sqlite", ".db")
# Dump *file* names are sanitised by the dumper (safe_name); restic --include
# treats them as patterns, so anything else is refused.
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
_UNSAFE_CHARS_RE = re.compile(r"[^a-zA-Z0-9_.\-]")
_DUMP_NAME_RE = re.compile(r"^(?P<prefix>.+)_(?P<ts>\d{8}_\d{6})\.(?P<ext>[A-Za-z0-9.]+)$")
_NON_DUMP_FILES = {DUMP_MANIFEST_NAME, "arkive_self.db"}
_NON_DUMP_PREFIXES = ("flash_",)
_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")

# Paths inside the throwaway container (chosen here, never user-controlled).
CONTAINER_DUMP_DIR = "/arkive-drill"
CONTAINER_DUMP_FILE = "/arkive-drill/dump.sql"
CONTAINER_GLOBALS_FILE = "/arkive-drill/globals.sql"
CONTAINER_LOAD_ERR = "/tmp/arkive-drill-load.err"  # nosec B108 - inside the throwaway drill container
CONTAINER_GLOBALS_ERR = "/tmp/arkive-drill-globals.err"  # nosec B108 - inside the throwaway drill container

# Fixed shell scripts: variable parts arrive through the exec environment and
# are only ever expanded inside double quotes.
_PG_LOAD_SCRIPT = (
    'psql -X -q -v ON_ERROR_STOP=1 -h 127.0.0.1 -U "$ARKIVE_DRILL_USER" '
    '-d "$ARKIVE_DRILL_MAINTDB" -f ' + CONTAINER_DUMP_FILE + " >/dev/null 2>" + CONTAINER_LOAD_ERR
)
# Roles first, as in a real restore: the database dump assigns its objects to
# them. No ON_ERROR_STOP: like the restore plan's plain psql, every statement
# runs, and the errors are judged afterwards (pg_globals_errors). pg_dumpall
# writes a plain "CREATE ROLE x;", which fails with "already exists" for every
# role the image's own init scripts created in the drill server; that is
# harmless (the "ALTER ROLE x WITH ..." after it still applies the dumped
# attributes). VERBOSITY=verbose adds the SQLSTATE to each message, so the
# check does not depend on the server's message language.
_PG_GLOBALS_SCRIPT = (
    'psql -X -q -v VERBOSITY=verbose -h 127.0.0.1 -U "$ARKIVE_DRILL_USER" '
    '-d "$ARKIVE_DRILL_MAINTDB" -f ' + CONTAINER_GLOBALS_FILE + " >/dev/null 2>" + CONTAINER_GLOBALS_ERR
)
# psql's messages from the roles load are read back in full (two lines per
# role that already existed); more than this is reported, not skipped.
_GLOBALS_ERR_MAX_BYTES = 1024 * 1024
_MYSQL_LOAD_SCRIPT = (
    '"$ARKIVE_DRILL_CLIENT" -h 127.0.0.1 --protocol=tcp -uroot <'
    + CONTAINER_DUMP_FILE
    + " >/dev/null 2>"
    + CONTAINER_LOAD_ERR
)

_PG_COUNT_SQL = (
    "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE c.relkind IN ('r', 'p') "
    "AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
    "AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%' "
    "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass "
    "AND d.objid = c.oid AND d.deptype = 'e')"
)
_MYSQL_COUNT_SQL = (
    "SELECT COUNT(*) FROM information_schema.tables WHERE table_type = 'BASE TABLE' "
    "AND table_schema NOT IN ('mysql', 'information_schema', 'performance_schema', 'sys')"
)
# A container without MYSQL_DATABASE has its "mysql" system schema (accounts,
# grants) dumped. Its tables live in that schema, which the count above
# leaves out; count that schema itself (the drill server already has one, so
# this only confirms the load did not drop it).
_MYSQL_SYSTEM_COUNT_SQL = {
    "mysql": (
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_type = 'BASE TABLE' AND table_schema = 'mysql'"
    ),
}


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe(value: str) -> str:
    """Same file-name sanitisation DBDumper uses for dump names."""
    return _UNSAFE_CHARS_RE.sub("_", value)


def valid_pg_dbname(name: str | None) -> bool:
    """Same rule as the dumper: names only ever reach psql as one argv element
    or an env var, so the hazards are libpq reading them as a connection string
    ("=", a URI with "/") or as an option (leading "-"), plus control characters.
    Spaces, capitals and Unicode are fine."""
    if not name or name.startswith("-") or "=" in name or "/" in name:
        return False
    return not any(ord(ch) < 32 or ord(ch) == 127 for ch in name)


def _psql_token(text: str) -> str | None:
    """First psql meta-command argument: a double-quoted token ("" is a literal
    quote) or a bare word."""
    text = text.strip()
    if not text:
        return None
    if not text.startswith('"'):
        return text.split()[0]
    out: list[str] = []
    i = 1
    while i < len(text):
        ch = text[i]
        if ch == '"':
            if text[i + 1 : i + 2] == '"':
                out.append('"')
                i += 2
                continue
            return "".join(out)
        out.append(ch)
        i += 1
    return None  # unterminated quote


def _conninfo_value(conninfo: str, key: str) -> str | None:
    """Value of ``key`` in a libpq "k=v k='quoted v'" string (backslash escapes;
    doubled single quotes tolerated)."""
    i, n = 0, len(conninfo)
    while i < n:
        while i < n and conninfo[i].isspace():
            i += 1
        start = i
        while i < n and conninfo[i] != "=" and not conninfo[i].isspace():
            i += 1
        name = conninfo[start:i]
        while i < n and conninfo[i].isspace():
            i += 1
        if i >= n or conninfo[i] != "=":
            return None
        i += 1
        while i < n and conninfo[i].isspace():
            i += 1
        value: list[str] = []
        if i < n and conninfo[i] == "'":
            i += 1
            while i < n:
                ch = conninfo[i]
                if ch == "\\" and i + 1 < n:
                    value.append(conninfo[i + 1])
                    i += 2
                elif ch == "'" and conninfo[i + 1 : i + 2] == "'":
                    value.append("'")
                    i += 2
                elif ch == "'":
                    i += 1
                    break
                else:
                    value.append(ch)
                    i += 1
            else:
                return None  # unterminated quote
        else:
            while i < n and not conninfo[i].isspace():
                if conninfo[i] == "\\" and i + 1 < n:
                    i += 1
                value.append(conninfo[i])
                i += 1
        if name == key:
            return "".join(value)
    return None


def parse_pg_connect(arg: str) -> str | None:
    """Database name from the argument of a pg_dump ``\\connect`` line.

    pg_dump writes ``\\connect appdb``, ``\\connect "MixedCase"`` or, for any
    other name, ``\\connect -reuse-previous=on "dbname='my db'"``.
    """
    arg = arg.strip()
    reuse_previous = arg.startswith("-reuse-previous=")
    if reuse_previous:
        arg = arg.partition(" ")[2]
    token = _psql_token(arg)
    if token is None:
        return None
    if reuse_previous or (token.startswith("dbname=") and not arg.startswith('"')):
        return _conninfo_value(token, "dbname")
    return token


_DOLLAR_QUOTE_RE = re.compile(rb"\$(?:[A-Za-z_\x80-\xff][A-Za-z0-9_\x80-\xff]*)?\$")


def _dollar_quote_state(line: bytes, open_tag: bytes | None) -> bytes | None:
    """Dollar-quote tag still open at the end of ``line`` (pg_dump writes
    function bodies as ``$$ ... $$`` / ``$_$ ... $_$``), given the tag open at
    its start. Only the tag that opened a quote closes it."""
    for match in _DOLLAR_QUOTE_RE.finditer(line):
        tag = match.group(0)
        if open_tag is None:
            open_tag = tag
        elif tag == open_tag:
            open_tag = None
    return open_tag


def _sql_identifier(token: bytes) -> tuple[str | None, bytes]:
    """Leading SQL identifier of ``token`` (double-quoted with "" escapes, or
    bare) and the rest of the line."""
    if token.startswith(b'"'):
        out = bytearray()
        i = 1
        while i < len(token):
            if token[i : i + 1] == b'"':
                if token[i + 1 : i + 2] == b'"':
                    out += b'"'
                    i += 2
                    continue
                return out.decode("utf-8", errors="replace"), token[i + 1 :]
            out += token[i : i + 1]
            i += 1
        return None, b""
    match = re.match(rb"[^\s;]+", token)
    if not match:
        return None, token
    return match.group(0).decode("utf-8", errors="replace"), token[match.end() :]


def is_bootstrap_role_line(line: bytes, role: str) -> bool:
    """True for pg_dumpall's ``CREATE ROLE <role>;`` and ``ALTER ROLE <role> WITH ...``
    lines. The drill's server already has its bootstrap superuser: re-creating
    it fails, and the ALTER would replace the drill's own password."""
    for prefix in (b"CREATE ROLE ", b"ALTER ROLE "):
        if line.startswith(prefix):
            name, rest = _sql_identifier(line[len(prefix) :])
            if name != role:
                return False
            rest = rest.strip()
            return rest == b";" if prefix == b"CREATE ROLE " else rest.startswith(b"WITH ")
    return False


# "psql:<file>:<line>: <SEVERITY>:  <SQLSTATE>: <message>" (VERBOSITY=verbose).
_PSQL_SCRIPT_MESSAGE_RE = re.compile(r"^psql:.*?:\d+: (.*)$")
_PSQL_SQLSTATE_RE = re.compile(r"^[^\s:]+:\s+([0-9A-Z]{5}): (.*)$")
_SQLSTATE_DUPLICATE_OBJECT = "42710"  # "role ... already exists"
_SQLSTATE_NOT_ERROR_CLASSES = ("00", "01", "02")  # notices, warnings, no data


def pg_globals_errors(stderr: str) -> tuple[list[str], int]:
    """Judge psql's messages from loading a roles dump (``_PG_GLOBALS_SCRIPT``).

    Returns ``(errors, existing)``: the messages that mean a role (or grant)
    was not restored, and how many objects already existed in the drill
    server. "already exists" (SQLSTATE 42710) is harmless: the image's own
    init scripts created that role, and the following ``ALTER ROLE ... WITH``
    applies the dumped attributes to it. Notices and warnings are ignored.
    A message without a SQLSTATE (psql's own errors) counts as an error.
    """
    errors: list[str] = []
    existing = 0
    for line in stderr.splitlines():
        script_message = _PSQL_SCRIPT_MESSAGE_RE.match(line.strip())
        if not script_message:
            continue  # DETAIL/HINT/LOCATION lines belong to the message above
        text = script_message.group(1)
        coded = _PSQL_SQLSTATE_RE.match(text)
        if coded is None:
            errors.append(text)
            continue
        code, message = coded.groups()
        if code[:2] in _SQLSTATE_NOT_ERROR_CLASSES:
            continue
        if code == _SQLSTATE_DUPLICATE_OBJECT:
            existing += 1
            continue
        errors.append(f"{message} (SQLSTATE {code})")
    return errors, existing


def _mb(size_bytes: int) -> int:
    return max(0, round(size_bytes / MIB))


def _human_size(size_bytes: int) -> str:
    if size_bytes >= MIB:
        return f"{size_bytes / MIB:.1f} MB"
    return f"{max(1, round(size_bytes / 1024))} KB"


class DrillAlreadyRunningError(RuntimeError):
    """A drill is already in progress."""


class DrillSkip(Exception):  # noqa: N818 - control flow, not an error
    """A database could not be tested for an environmental reason (not a dump failure)."""


class DrillFailure(Exception):  # noqa: N818 - a test result, not an error
    """The dump itself is broken (corrupt, truncated, does not load)."""


# ---------------------------------------------------------------------------
# Candidates and selection
# ---------------------------------------------------------------------------


@dataclass
class DumpCandidate:
    file: str  # basename inside the dump directory
    container_name: str
    db_type: str
    db_name: str = ""
    size_bytes: int = 0
    image: str | None = None
    kind: str = "database"  # database | globals | accounts
    in_snapshot: bool = True

    @property
    def key(self) -> tuple[str, str]:
        return (self.container_name, self.db_name or "")

    @property
    def is_sql_server(self) -> bool:
        return self.db_type in SQL_SERVER_TYPES


@dataclass
class DrillResult:
    container_name: str
    db_type: str
    db_name: str
    dump_file: str
    dump_size_bytes: int
    status: str  # passed | failed | skipped
    detail: str
    duration_seconds: float = 0.0

    @classmethod
    def for_candidate(cls, cand: DumpCandidate, status: str, detail: str, duration: float = 0.0) -> DrillResult:
        return cls(
            container_name=cand.container_name,
            db_type=cand.db_type,
            db_name=cand.db_name,
            dump_file=cand.file,
            dump_size_bytes=cand.size_bytes,
            status=status,
            detail=redact_credentials(detail)[:2000],
            duration_seconds=round(duration, 2),
        )


@dataclass
class DrillOutcome:
    status: str = "skipped"
    error_message: str | None = None
    target_id: str | None = None
    target_name: str | None = None
    snapshot_id: str | None = None
    results: list[DrillResult] = field(default_factory=list)
    provider: str = "restic"
    repository_id: str = ""
    source: str = ""
    export_path: str = ""
    snapshot_at: str | None = None
    export_run: str | None = None
    export_at: str | None = None
    locations: list[dict] = field(default_factory=list)
    selected: list[str] = field(default_factory=list)

    @property
    def scope(self) -> tuple[str, str, str, str]:
        return self.provider, self.repository_id, self.source, self.export_path

    def skip(self, reason: str) -> DrillOutcome:
        self.status = "skipped"
        self.error_message = reason
        return self

    @property
    def tested(self) -> list[DrillResult]:
        return [r for r in self.results if r.status in ("passed", "failed", "limited")]

    @property
    def passed(self) -> int:
        return sum(1 for r in self.results if r.status == "passed")

    @property
    def failed(self) -> int:
        return sum(1 for r in self.results if r.status == "failed")


def candidates_from_manifest(manifest: dict, files: dict[str, dict]) -> list[DumpCandidate]:
    """Build candidates from ``arkive-dumps-manifest.json`` entries."""
    candidates: list[DumpCandidate] = []
    for entry in manifest.get("dumps") or []:
        if not isinstance(entry, dict):
            continue
        name = os.path.basename(str(entry.get("file") or ""))
        if not name or not _SAFE_NAME_RE.match(name):
            continue
        listing = files.get(name)
        size = listing.get("size") if listing else None
        if not isinstance(size, int):
            size = entry.get("size_bytes") if isinstance(entry.get("size_bytes"), int) else 0
        candidates.append(
            DumpCandidate(
                file=name,
                container_name=str(entry.get("container_name") or ""),
                db_type=str(entry.get("db_type") or "").lower(),
                db_name=str(entry.get("db_name") or ""),
                size_bytes=size,
                image=str(entry.get("image")) if entry.get("image") else None,
                kind=str(entry.get("kind") or "database").lower(),
                in_snapshot=listing is not None,
            )
        )
    return candidates


def infer_candidates(
    files: dict[str, dict], known: list[dict], images: dict[str, str] | None = None
) -> list[DumpCandidate]:
    """Infer candidates for snapshots written before the dump manifest existed.

    Dump files are named ``<safe container>_<safe db label>_<YYYYmmdd_HHMMSS>.<ext>``;
    ``known`` holds ``{"container_name", "db_type", "db_name"}`` records from
    job_run_databases / discovered_containers.
    """
    images = images or {}
    patterns: list[tuple[str, dict]] = []
    containers: dict[str, str] = {}
    for record in known:
        container = str(record.get("container_name") or "")
        db_name = str(record.get("db_name") or "")
        db_type = str(record.get("db_type") or "").lower()
        if not container or not db_type:
            continue
        containers[_safe(container)] = container
        if db_name:
            patterns.append((f"{_safe(container)}_{_safe(db_name)}", record))
    # Longest pattern first so "app_db_x" beats "app_db".
    patterns.sort(key=lambda p: len(p[0]), reverse=True)

    # Exact file-name prefixes of each server's roles/accounts dump: the
    # identity hash tells them apart from a database named "globals" or
    # "accounts", which the name patterns below would also match.
    special: dict[str, tuple[str, str, str, str]] = {}
    for container in containers.values():
        special[dump_prefix(container, "postgres", "globals", kind="globals")] = (
            container,
            "postgres",
            "globals",
            "globals",
        )
        special[dump_prefix(container, "mariadb", ACCOUNTS_DB_NAME, kind=ACCOUNTS_KIND)] = (
            container,
            "mariadb",
            ACCOUNTS_DB_NAME,
            ACCOUNTS_KIND,
        )

    newest: dict[tuple[str, str, str, str], tuple[str, DumpCandidate]] = {}
    for name, listing in files.items():
        if (
            name in _NON_DUMP_FILES
            or name.startswith(_NON_DUMP_PREFIXES)
            or name.startswith(".")
            or name.endswith(_SIDECAR_SUFFIXES)
            or ".partial" in name
            or not _SAFE_NAME_RE.match(name)
        ):
            continue  # not a finished dump (temp file, sidecar, flash archive, ...)
        match = _DUMP_NAME_RE.match(name)
        if not match:
            continue
        prefix, ts, ext = match.group("prefix"), match.group("ts"), match.group("ext").lower()
        size = listing.get("size") if isinstance(listing.get("size"), int) else 0
        cand: DumpCandidate | None = None
        if prefix in special:
            container, db_type, db_name, kind = special[prefix]
            cand = DumpCandidate(
                file=name,
                container_name=container,
                db_type=db_type,
                db_name=db_name,
                size_bytes=size,
                image=images.get(container),
                kind=kind,
            )
        if cand is None:
            for pattern, record in patterns:
                if prefix == pattern or (
                    prefix.startswith(pattern + "-") and re.fullmatch(r"[0-9a-f]{8}", prefix[len(pattern) + 1 :])
                ):
                    container = str(record["container_name"])
                    cand = DumpCandidate(
                        file=name,
                        container_name=container,
                        db_type=str(record["db_type"]).lower(),
                        db_name=str(record["db_name"]),
                        size_bytes=size,
                        image=images.get(container),
                    )
                    break
        # New-style names end in an identity hash: "<container>_globals-<hash8>".
        roles_prefix = re.sub(r"-[0-9a-f]{8}$", "", prefix)
        if cand is None and roles_prefix.endswith("_globals") and roles_prefix[: -len("_globals")] in containers:
            container = containers[roles_prefix[: -len("_globals")]]
            cand = DumpCandidate(
                file=name,
                container_name=container,
                db_type="postgres",
                db_name="globals",
                size_bytes=size,
                image=images.get(container),
                kind="globals",
            )
        if cand is None:
            if ext == "rdb":
                db_type = "redis"
            elif ext.startswith("archive"):
                db_type = "mongodb"
            elif any(name.endswith(e) for e in _SQLITE_EXTENSIONS):
                db_type = "sqlite"
            else:
                db_type = "unknown"
            cand = DumpCandidate(
                file=name,
                container_name=prefix,
                db_type=db_type,
                db_name=name if db_type == "sqlite" else "",
                size_bytes=size,
            )
        dedupe = (cand.container_name, cand.db_type, cand.db_name, cand.kind)
        if dedupe not in newest or ts > newest[dedupe][0]:
            newest[dedupe] = (ts, cand)
    return [cand for _, cand in sorted(newest.values(), key=lambda item: item[1].file)]


def select_candidates(
    candidates: list[DumpCandidate],
    history: dict[tuple[str, str], tuple[str, str]],
    max_databases: int,
    max_bytes: int,
    *,
    rotate_single: bool = False,
    blocked: dict[str, str] | None = None,
) -> tuple[list[DumpCandidate], list[tuple[DumpCandidate, str, str]]]:
    """Choose which dumps to drill.

    ``history`` maps (container, db_name) -> (last drilled at, last status).
    Databases whose last drill failed go first (so a failure is re-checked
    rather than rotated away), then never-drilled ones, then the least
    recently drilled. At least one SQL-server database is included when any
    exists, and with two or more slots at least one SQLite database too.

    Returns (chosen, [(candidate, status, reason)]) for everything not chosen
    for a reason: a manifest entry missing from the snapshot is ``failed`` (a
    dump that should be restorable is not there); intentional exclusions
    (roles dump, untested type, over the size cap) are ``skipped``.
    """
    excluded: list[tuple[DumpCandidate, str, str]] = []
    testable: list[DumpCandidate] = []
    limit_mb = max(1, max_bytes // MIB)
    for cand in candidates:
        if not cand.in_snapshot:
            excluded.append((cand, "failed", "listed in the snapshot's dump manifest but missing from the snapshot"))
        elif cand.kind == "globals":
            excluded.append(
                (
                    cand,
                    "skipped",
                    "roles/globals dump; loaded ahead of this server's database dumps when they are drilled",
                )
            )
        elif cand.kind == ACCOUNTS_KIND:
            # A drill loads one database into an empty server; table and
            # column grants for the server's other databases would fail there
            # although a real restore (accounts after all databases) succeeds.
            # The file's completion trailer is checked when it is written.
            excluded.append(
                (
                    cand,
                    "skipped",
                    "users and grants dump; not loaded by drills (restored after all of this server's "
                    "databases, see the restore plan)",
                )
            )
        elif cand.kind != "database":
            excluded.append((cand, "skipped", f"{cand.kind} dump; not drill-tested"))
        elif cand.db_type in NOT_DRILLED_TYPES:
            excluded.append((cand, "skipped", f"{cand.db_type} dumps are not drill-tested"))
        elif cand.db_type not in DRILLABLE_TYPES:
            excluded.append(
                (cand, "skipped", "database type unknown (no manifest entry or discovery record); not drill-tested")
            )
        elif cand.size_bytes > max_bytes:
            excluded.append((cand, "skipped", f"dump is {_mb(cand.size_bytes)} MB; limit is {limit_mb} MB"))
        elif blocked and cand.file in blocked:
            excluded.append((cand, "skipped", blocked[cand.file]))
        else:
            testable.append(cand)

    def order(cand: DumpCandidate):
        last_at, last_status = history.get(cand.key, ("", ""))
        return (0 if last_status == "failed" else 1, last_at, cand.container_name, cand.db_name, cand.file)

    testable.sort(key=order)
    chosen = testable[: max(1, max_databases)]

    def swap_in(predicate, protect) -> None:
        if not chosen or any(predicate(c) for c in chosen):
            return
        extra = next((c for c in testable if predicate(c) and c not in chosen), None)
        if extra is None:
            return
        for i in range(len(chosen) - 1, -1, -1):
            if not protect(i):
                chosen[i] = extra
                return

    if not rotate_single or len(chosen) > 1:
        swap_in(lambda c: c.is_sql_server, lambda i: False)
    if len(chosen) >= 2:
        sql_count = lambda: sum(1 for c in chosen if c.is_sql_server)  # noqa: E731
        swap_in(lambda c: c.db_type == "sqlite", lambda i: chosen[i].is_sql_server and sql_count() == 1)
    chosen.sort(key=order)
    return chosen, excluded


# ---------------------------------------------------------------------------
# Dump file checks (blocking)
# ---------------------------------------------------------------------------


def verify_sqlite_file(path: Path, report_limits: bool = False) -> tuple[str, str]:
    """Open a restored SQLite file read-only and check it. Returns (status, detail)."""
    try:
        size = path.stat().st_size
    except OSError as exc:
        return "failed", f"restored file is not readable: {exc}"
    if size == 0:
        return "failed", "restored file is empty"
    uri = f"file:{quote(str(path))}?mode=ro&immutable=1"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5)
    except sqlite3.Error as exc:
        return "failed", f"cannot open restored SQLite file: {exc}"
    count_tables = "SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    try:
        # Set when the schema is written for a newer SQLite than this one
        # (sqlite_checks): the file is then checked without those entries.
        skipped_schema = None
        try:
            tables = conn.execute(count_tables).fetchone()[0]
        except sqlite3.DatabaseError as exc:
            skipped_schema = sqlite_checks.unparsed_schema_object(str(exc))
            if not skipped_schema:
                return "failed", f"not a valid SQLite database: {exc}"
            newer = f"schema needs a newer SQLite: {exc}"
            try:
                conn.execute(sqlite_checks.WRITABLE_SCHEMA)
                tables = conn.execute(count_tables).fetchone()[0]
            except sqlite3.DatabaseError as retry_exc:
                return "failed", f"not a valid SQLite database: {retry_exc}"
        unverifiable = None
        try:
            rows = [str(r[0]) for r in conn.execute("PRAGMA integrity_check").fetchall()]
        except sqlite3.Error as exc:
            message = str(exc)
            if not sqlite_checks.is_unverifiable(message):
                return "failed", f"integrity_check error: {message}"
            unverifiable, rows = f"app-specific collation/extension: {message}", []
        if rows and rows != ["ok"]:
            text = "; ".join(rows[:5])
            lines = [line for row in rows for line in row.splitlines()]
            if sqlite_checks.only_harmless(lines):
                unverifiable = f"full-text index: {text}"
            elif skipped_schema and sqlite_checks.only_harmless(lines, unused_pages=True):
                unverifiable = newer
            else:
                return "failed", f"integrity_check reported: {text[:500]}"
        if unverifiable:
            damage = sqlite_checks.table_damage(str(path), tolerant=skipped_schema is not None)
            if damage:
                return "failed", f"integrity_check reported: {damage[:500]}"
        if tables == 0:
            return "failed", "no tables found in a non-empty database file"
        limited_status = "limited" if report_limits else "passed"
        if unverifiable:
            return limited_status, f"{tables} tables; integrity not verifiable with stock SQLite ({unverifiable[:240]})"
        if skipped_schema:
            return limited_status, (
                f"integrity_check ok; {tables} tables; checked without schema entry "
                f"{skipped_schema!r}, which needs a newer SQLite than Arkive's"
            )
        return "passed", f"integrity_check ok; {tables} tables"
    finally:
        conn.close()


@dataclass
class PreparedDump:
    path: Path
    size_bytes: int
    create_tables: int
    database: str | None
    trailer_ok: bool
    # Postgres: the cluster's roles dump, loaded before the database dump.
    globals_path: Path | None = None


def prepare_sql_dump(src: Path, dest: Path, db_type: str, min_free_bytes: int = 0) -> PreparedDump:
    """Put a plain-SQL copy of the dump at ``dest`` (gunzipping if needed) and
    scan it in one streaming pass: CREATE TABLE count, target database (pg
    ``\\connect``), completion trailer. Never reads the whole file into memory.

    While gunzipping, stops with DrillSkip if free space on ``dest``'s
    filesystem drops below ``min_free_bytes`` (the restore dir usually shares
    a disk with live appdata).
    """
    with open(src, "rb") as fh:
        gzipped = fh.read(2) == b"\x1f\x8b"
    postgres = db_type == "postgres"
    create_tables = 0
    database: str | None = None
    in_copy = False
    at_line_start = True
    # Function / procedure bodies are not statements of the dump itself: a
    # "CREATE TABLE" at the start of a line inside one is not a table the dump
    # creates. Postgres bodies are dollar-quoted; mysqldump writes routines and
    # triggers between "DELIMITER ;;" and "DELIMITER ;".
    dollar_tag: bytes | None = None
    in_delimiter_block = False

    if gzipped:
        reader = gzip.open(src, "rb")
        writer = open(dest, "wb")
    else:
        if src != dest:
            os.replace(src, dest)
        reader = open(dest, "rb")
        writer = None
    written = 0
    next_space_check = 0
    try:
        while True:
            line = reader.readline(MIB)
            if not line:
                break
            if writer is not None:
                writer.write(line)
                written += len(line)
                if min_free_bytes and written >= next_space_check:
                    next_space_check = written + 64 * MIB
                    if shutil.disk_usage(dest.parent).free < min_free_bytes:
                        raise DrillSkip("not enough free disk space to decompress the dump")
            starts_line = at_line_start
            at_line_start = line.endswith(b"\n")
            if not starts_line:
                if postgres and not in_copy:
                    dollar_tag = _dollar_quote_state(line, dollar_tag)
                continue  # continuation of a line longer than MIB
            if in_copy:
                if line.rstrip(b"\r\n") == b"\\.":
                    in_copy = False
                continue
            if postgres:
                in_body = dollar_tag is not None
                dollar_tag = _dollar_quote_state(line, dollar_tag)
                if in_body:
                    continue
            elif line.startswith(b"DELIMITER "):
                in_delimiter_block = line.split()[1:2] != [b";"]
                continue
            elif in_delimiter_block:
                continue
            if line.startswith(b"CREATE TABLE ") or line.startswith(b"CREATE UNLOGGED TABLE "):
                create_tables += 1
            elif postgres and line.startswith(b"COPY ") and line.rstrip().endswith(b"FROM stdin;"):
                in_copy = True
            elif postgres and database is None and line.startswith(b"\\connect "):
                database = parse_pg_connect(
                    line[len(b"\\connect ") :].rstrip(b"\r\n").decode("utf-8", errors="replace")
                )
    except (EOFError, zlib.error, gzip.BadGzipFile) as exc:
        raise DrillFailure(f"corrupt gzip stream: {exc}") from exc
    finally:
        reader.close()
        if writer is not None:
            writer.close()
    if gzipped:
        try:
            os.remove(src)
        except OSError:
            pass

    size = dest.stat().st_size
    with open(dest, "rb") as fh:
        fh.seek(max(0, size - 4096))
        tail = fh.read()
    trailer = PG_DUMP_TRAILER if postgres else MYSQL_DUMP_TRAILER
    return PreparedDump(
        path=dest, size_bytes=size, create_tables=create_tables, database=database, trailer_ok=trailer in tail
    )


def prepare_pg_globals(src: Path, dest: Path, bootstrap_role: str) -> bool:
    """Write the roles dump (pg_dumpall --globals-only) to ``dest`` as plain
    SQL without the statements for the drill server's own bootstrap superuser
    (see ``is_bootstrap_role_line``). Returns whether the completion trailer
    was present. Removes ``src`` when it differs from ``dest``.
    """
    with open(src, "rb") as fh:
        gzipped = fh.read(2) == b"\x1f\x8b"
    tail = b""
    try:
        with gzip.open(src, "rb") if gzipped else open(src, "rb") as reader, open(dest, "wb") as writer:
            for line in reader:
                tail = (tail + line)[-4096:]
                if not is_bootstrap_role_line(line, bootstrap_role):
                    writer.write(line)
    except (EOFError, zlib.error, gzip.BadGzipFile) as exc:
        raise DrillFailure(f"the roles dump is a corrupt gzip stream: {exc}") from exc
    if src != dest:
        try:
            os.remove(src)
        except OSError:
            pass
    return PG_DUMPALL_TRAILER in tail


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


@dataclass
class _ServerSpec:
    db_type: str
    image: str
    data_dir: str
    env: dict[str, str]
    password: str
    pg_user: str = "postgres"
    client: str | None = None  # mysql/mariadb client binary
    admin: str | None = None  # mysqladmin/mariadb-admin

    @property
    def is_postgres(self) -> bool:
        return self.db_type == "postgres"

    def mysql_env(self) -> dict[str, str]:
        """The client's environment for root: its password, when it has one
        in this server (see RestoreDrillEngine._mysql_login)."""
        return {"MYSQL_PWD": self.password} if self.password else {}


async def _finish_worker(func, *args):
    """A cancelled coroutine must not remove files still used by its worker."""
    task = asyncio.create_task(asyncio.to_thread(func, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


class DrillCleanupError(RuntimeError):
    pass


class RestoreDrillEngine:
    """Runs restore drills and records them in restore_drills / restore_drill_results."""

    idle_wait_seconds: float = 3 * 3600
    idle_poll_seconds: float = 15
    ready_timeout_seconds: float = 180
    poll_seconds: float = 2
    min_load_timeout_seconds: float = 300
    max_load_timeout_seconds: float = 1800
    container_mem_limit: str = "2g"
    container_nano_cpus: int = 2_000_000_000
    container_shm_size: str = "256m"
    # Head-room always left free on the restore dir's disk.
    min_free_bytes: int = 1024 * MIB

    def __init__(
        self,
        config: ArkiveConfig,
        backup_engine=None,
        docker_client=None,
        notifier=None,
        event_bus=None,
        lock_manager: BackupLockManager | None = None,
        provider: SnapshotProvider | None = None,
    ):
        self.config = config
        self.provider = provider or (ResticProvider(config, backup_engine) if backup_engine is not None else None)
        self.docker_client = docker_client
        self.notifier = notifier
        self.event_bus = event_bus
        self.lock_manager = lock_manager or BackupLockManager(config.config_dir)
        self._current_drill_id: str | None = None
        self._task: asyncio.Task | None = None

    # ---- public API ----

    @property
    def running_drill_id(self) -> str | None:
        return self._current_drill_id

    def is_running(self) -> bool:
        return self._current_drill_id is not None

    async def start_drill(self, trigger: str = "manual") -> str:
        """Create the drill row and run it in the background. Returns the drill id."""
        drill_id, settings, outcome = await self._claim(trigger)
        self._task = asyncio.create_task(self._execute(drill_id, trigger, settings, outcome))
        return drill_id

    async def run_drill(self, trigger: str = "scheduled") -> dict:
        """Run a drill to completion (scheduler path)."""
        try:
            drill_id, settings, outcome = await self._claim(trigger)
        except DrillAlreadyRunningError:
            logger.info("Restore drill already running; %s run skipped", trigger)
            return {"status": "skipped", "reason": "already_running"}
        return await self._execute(drill_id, trigger, settings, outcome)

    async def recover_after_restart(self) -> None:
        """Startup: fail drills left 'running' by a crash and delete their scratch dirs."""
        try:
            async with aiosqlite.connect(self.config.db_path) as db:
                cursor = await db.execute(
                    "SELECT id, locations FROM restore_drills WHERE status = 'running' AND locations != '[]'"
                )
                for drill_id, data in await cursor.fetchall():
                    locations = json.loads(data)
                    for location in locations:
                        if location["status"] == "running":
                            location.update(status="failed", error_message="Interrupted by restart")
                    await db.execute(
                        "UPDATE restore_drills SET locations = ? WHERE id = ?", (json.dumps(locations), drill_id)
                    )
                cursor = await db.execute(
                    "UPDATE restore_drills SET status = 'failed', completed_at = ?, "
                    "error_message = 'Interrupted by restart' WHERE status = 'running'",
                    (_now(),),
                )
                await db.commit()
                if cursor.rowcount:
                    logger.warning("Marked %d interrupted restore drill(s) as failed", cursor.rowcount)
        except Exception as exc:
            logger.warning("Could not mark interrupted restore drills: %s", exc)
        try:
            await asyncio.to_thread(self._remove_stale_dirs)
        except Exception as exc:
            logger.warning("Could not remove stale drill directories: %s", exc)

    async def remove_leftover_containers(self) -> int:
        """Startup: remove throwaway containers left behind by a crash mid-drill."""
        if self.docker_client is None:
            return 0
        try:
            return await asyncio.to_thread(self._remove_leftover_containers_blocking)
        except Exception as exc:
            logger.warning("Could not sweep leftover drill containers: %s", exc)
            return 0

    # ---- orchestration ----

    async def _claim(self, trigger: str) -> tuple[str, dict, DrillOutcome]:
        if self._current_drill_id is not None:
            raise DrillAlreadyRunningError("A restore drill is already running")
        drill_id = uuid.uuid4().hex
        self._current_drill_id = drill_id  # set before the first await: no double start
        try:
            async with aiosqlite.connect(self.config.db_path) as db:
                await db.execute("BEGIN IMMEDIATE")
                cursor = await db.execute(
                    "SELECT key, value FROM settings WHERE key = 'restore_drill_provider' OR key GLOB 'external_restic_*'"
                )
                settings: dict[str, Any] = {**DEFAULTS, **{row[0]: row[1] for row in await cursor.fetchall()}}
                for key in ("restore_drill_max_databases", "restore_drill_max_dump_mb"):
                    settings[key] = await get_int_setting(db, key, minimum=1)
                outcome = DrillOutcome(provider=settings["restore_drill_provider"])
                if outcome.provider == "external_restic":
                    outcome.repository_id = settings.get("external_restic_identity", "")
                    selector = [
                        settings.get("external_restic_" + k, "") for k in ("primary", "secondary", "tag", "host")
                    ]
                    outcome.source = json.dumps(selector, ensure_ascii=False, separators=(",", ":"))
                    outcome.export_path = settings["external_restic_export_path"]
                    outcome.locations = [
                        {"location_key": k, "target_name": k, "status": "unattempted", "results": []}
                        for k in selector[:2]
                        if k
                    ]
                await db.execute(
                    """INSERT INTO restore_drills (id, trigger, status, started_at, provider, repository_id, source, export_path, locations)
                       VALUES (?, ?, 'running', ?, ?, ?, ?, ?, ?)""",
                    (drill_id, trigger, _now(), *outcome.scope, json.dumps(outcome.locations)),
                )
                await db.commit()
        except BaseException:
            self._current_drill_id = None
            raise
        return drill_id, settings, outcome

    async def _execute(self, drill_id: str, trigger: str, settings: dict, outcome: DrillOutcome) -> dict:
        try:
            return await self._run_claimed(drill_id, trigger, settings, outcome)
        finally:
            if self._current_drill_id == drill_id:
                self._current_drill_id = None

    async def _run_claimed(self, drill_id: str, trigger: str, settings: dict, outcome: DrillOutcome) -> dict:
        started = time.monotonic()
        try:
            await self._publish("drill:started", {"drill_id": drill_id})
            logger.info("Restore drill %s started (%s)", drill_id, trigger)
            if outcome.provider == "external_restic":
                await self._run_external(drill_id, settings, outcome)
            elif outcome.provider == "restic":
                drill_dir = Path(self.config.restore_dir) / f"{DRILL_DIR_PREFIX}{drill_id}"
                await asyncio.to_thread(self._create_drill_dir, drill_dir, drill_id)
                try:
                    await self._perform(drill_id, drill_dir, outcome, self.provider, settings)
                finally:
                    await asyncio.to_thread(shutil.rmtree, drill_dir, True)
            else:
                raise DrillRepositoryError("Unknown recovery provider")
        except DrillRepositoryError as exc:
            outcome.status = "failed"
            outcome.error_message = redact_credentials(str(exc))[:1000]
        except asyncio.CancelledError:
            outcome.status = "failed"
            outcome.error_message = "Interrupted restore drill"
            await self._persist(drill_id, outcome, int(time.monotonic() - started))
            raise
        except Exception as exc:
            logger.exception("Restore drill %s aborted", drill_id)
            outcome.status = "failed"
            outcome.error_message = redact_credentials(f"Drill aborted: {exc}")[:1000]
        duration = int(round(time.monotonic() - started))
        summary = {
            "drill_id": drill_id,
            "status": outcome.status,
            "databases_tested": len(outcome.tested),
            "databases_passed": outcome.passed,
            "databases_failed": outcome.failed,
        }
        await self._persist(drill_id, outcome, duration)
        await self._record_activity(drill_id, outcome, duration)
        await self._publish("drill:completed", summary)
        if outcome.status in ("failed", "limited"):
            await self._notify_failure(outcome)
        logger.info(
            "Restore drill %s finished: %s (%d passed, %d failed, %ds)",
            drill_id,
            outcome.status,
            outcome.passed,
            outcome.failed,
            duration,
        )
        return {**summary, "error_message": outcome.error_message}

    async def _run_external(self, drill_id: str, settings: dict, batch: DrillOutcome) -> None:
        try:
            config = ExternalResticSettings.model_validate(settings)
            identities = json.loads(batch.repository_id)
            if not isinstance(identities, list) or len(identities) != len(config.locations):
                raise ValueError
        except (ValueError, TypeError):
            raise DrillRepositoryError("Invalid external recovery settings. Save the profiles again.") from None

        directory = scratch_root() / f"{DRILL_DIR_PREFIX}{drill_id}"
        seen = set()
        previous = None
        for location, expected in zip(batch.locations, identities, strict=True):
            key = location["location_key"]
            attempt = DrillOutcome(
                provider=batch.provider,
                source=batch.source,
                repository_id=batch.repository_id,
                export_path=batch.export_path,
                target_name=key,
            )
            location.update(status="running", repository_id=expected, repository_verified=False)
            provider = None
            try:
                await self._save_progress(drill_id, batch)
                profile = load_profile(key)
                if profile.repository_id != expected:
                    raise DrillRepositoryError("Profile repository identity changed. Check and save settings again.")
                if profile.repository in seen:
                    raise DrillRepositoryError("Both profiles refer to the same repository location")
                seen.add(profile.repository)
                location["target_name"] = profile.label
                self._create_drill_dir(directory, drill_id)
                try:
                    provider = ExternalResticProvider(config, profile, directory)
                    await self._perform(drill_id, directory, attempt, provider, settings, previous)
                finally:
                    await asyncio.to_thread(shutil.rmtree, directory)
            except DrillRepositoryError as exc:
                attempt.status = "failed"
                attempt.error_message = redact_credentials(str(exc))[:1000]
            except BaseException:
                attempt.status = "failed"
                attempt.error_message = "External drill interrupted"
                raise
            finally:
                if provider is not None:
                    location.update(
                        snapshot_id=provider.snapshot_id,
                        snapshot_at=provider.snapshot_at,
                        export_run=provider.export_run,
                        export_at=provider.export_at,
                        manifest_digest=provider.manifest_digest,
                        repository_verified=provider.repository_verified,
                    )
                location.update(
                    status=attempt.status,
                    error_message=attempt.error_message,
                    databases_tested=len(attempt.tested),
                    databases_passed=attempt.passed,
                    databases_failed=attempt.failed,
                    results=[asdict(r) for r in attempt.results],
                )
                batch.results.extend(attempt.results)
            previous = {**location, "selected": attempt.selected}
            await self._save_progress(drill_id, batch)

        first = batch.locations[0]
        batch.snapshot_id = first.get("snapshot_id")
        batch.snapshot_at = first.get("snapshot_at")
        batch.export_run = first.get("export_run")
        batch.export_at = first.get("export_at")
        batch.target_name = ", ".join(r["target_name"] for r in batch.locations)
        states = {r["status"] for r in batch.locations}
        if "failed" in states:
            batch.status = "failed"
        elif states == {"skipped"}:
            batch.status = "skipped"
        elif states != {"passed"}:
            batch.status = "limited"
        elif len({r["export_run"] for r in batch.locations}) > 1:
            batch.status = "limited"
            batch.error_message = "The repositories contain different export runs."
        elif len({r["manifest_digest"] for r in batch.locations}) > 1:
            batch.status = "limited"
            batch.error_message = "The same export run has different manifests."
        else:
            batch.status = "passed"
        if batch.status != "passed" and not batch.error_message:
            batch.error_message = " | ".join(
                f"{r['target_name']}: {r['error_message'] or r['status']}"
                for r in batch.locations
                if r["status"] != "passed"
            )[:1000]

    async def _save_progress(self, drill_id: str, batch: DrillOutcome) -> None:
        async with aiosqlite.connect(self.config.db_path) as db:
            await db.execute(
                "UPDATE restore_drills SET locations = ? WHERE id = ?", (json.dumps(batch.locations), drill_id)
            )
            await db.commit()

    async def _perform(
        self,
        drill_id: str,
        drill_dir: Path,
        outcome: DrillOutcome,
        provider: SnapshotProvider | None,
        settings: dict,
        previous: dict | None = None,
    ) -> DrillOutcome:
        max_databases = settings["restore_drill_max_databases"]
        max_dump_mb = settings["restore_drill_max_dump_mb"]
        external = outcome.provider != "restic"
        if provider is None:
            return outcome.skip("backup engine not available")
        if not await self._wait_until_idle():
            return outcome.skip("a backup or restore was still running; drill postponed")

        try:
            snapshot = await provider.select_snapshot()
            outcome.target_id = snapshot.target.get("id")
            outcome.target_name = snapshot.target.get("name") or outcome.target_id or outcome.source
            short_id = outcome.snapshot_id = snapshot.display_id
            files = await provider.list_files(snapshot)
            manifest = await provider.read_manifest(snapshot, drill_dir) if DUMP_MANIFEST_NAME in files else None
        except NoDrillSnapshot as exc:
            return outcome.skip(str(exc))
        if external and manifest is None:
            raise DrillRepositoryError("Missing export manifest")
        if manifest is not None:
            candidates = candidates_from_manifest(manifest, files)
        else:
            known, images = await self._known_databases()
            candidates = infer_candidates(files, known, images)
        if not candidates:
            return outcome.skip(f"snapshot {short_id} contains no database dumps")

        roles_dumps = {
            c.container_name: c
            for c in candidates
            if c.kind == "globals" and c.db_type == "postgres" and c.in_snapshot and c.container_name
        }
        # Check external SQL prerequisites before spending a sample slot.
        host_restore_dir = None
        blocked = {}
        if external and any(c.is_sql_server for c in candidates):
            host_restore_dir = await self._resolve_host_restore_dir(drill_dir.parent)
            for cand in candidates:
                if not cand.is_sql_server or cand.kind != "database":
                    continue
                roles = roles_dumps.get(cand.container_name) if cand.db_type == "postgres" else None
                if not host_restore_dir:
                    blocked[cand.file] = "scratch needs a host bind mount for SQL imports"
                elif roles and roles.size_bytes > max_dump_mb * MIB:
                    blocked[cand.file] = "roles dump exceeds the size limit"

        history = await self._drill_history(outcome.scope)
        chosen, excluded = select_candidates(
            candidates, history, max_databases, max_dump_mb * MIB, rotate_single=external, blocked=blocked
        )
        if (
            isinstance(provider, ExternalSnapshotProvider)
            and previous
            and previous["selected"]
            and (provider.export_run, provider.manifest_digest) == (previous["export_run"], previous["manifest_digest"])
        ):
            # A newly blocked mirror must report the skip instead of testing a different sample.
            by_name = {c.file: c for c in candidates}
            outcome.selected = previous["selected"]
            chosen = [by_name[name] for name in outcome.selected if name not in blocked]
        else:
            outcome.selected = [c.file for c in chosen]
        outcome.results.extend(DrillResult.for_candidate(c, status, reason) for c, status, reason in excluded)

        if not external and chosen:
            host_restore_dir = await self._resolve_host_restore_dir(drill_dir.parent)
        for index, cand in enumerate(chosen):
            roles = roles_dumps.get(cand.container_name) if cand.db_type == "postgres" else None
            result = await self._drill_one(
                drill_id, index, cand, provider, snapshot, drill_dir, host_restore_dir, roles=roles
            )
            outcome.results.append(result)

        if outcome.failed:
            outcome.status = "failed"
            names = ", ".join(
                f"{r.container_name}/{r.db_name or r.dump_file}" for r in outcome.results if r.status == "failed"
            )
            outcome.error_message = f"{outcome.failed} database(s) did not restore: {names}"[:1000]
        elif any(r.status == "limited" for r in outcome.results):
            outcome.status = "limited"
            outcome.error_message = "Restored with limited SQLite verification. See database details."
        elif external and outcome.passed and outcome.passed < len(outcome.selected):
            outcome.status = "limited"
            outcome.error_message = "Not all selected databases could be tested."
        elif outcome.passed:
            outcome.status = "passed"
        elif not chosen:
            outcome.skip(f"snapshot {short_id} {NOTHING_TO_DRILL} ({len(excluded)} skipped)")
        else:
            chosen_files = {c.file for c in chosen}
            reasons = [
                f"{r.container_name}/{r.db_name or r.dump_file}: {r.detail}"
                for r in outcome.results
                if r.status == "skipped" and r.dump_file in chosen_files
            ]
            outcome.skip(
                (
                    f"no database could be tested ({len(reasons)} selected, none could be "
                    f"started or restored for testing): " + "; ".join(reasons)
                )[:1000]
            )
        return outcome

    @staticmethod
    def _create_drill_dir(drill_dir: Path, drill_id: str) -> None:
        drill_dir.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        drill_dir.mkdir(mode=0o700)  # never adopt an existing directory
        (drill_dir / DRILL_MARKER).write_text(drill_id)

    async def _drill_one(
        self,
        drill_id: str,
        index: int,
        cand: DumpCandidate,
        provider: SnapshotProvider,
        snapshot: DrillSnapshot,
        drill_dir: Path,
        host_restore_dir: str | None,
        roles: DumpCandidate | None = None,
    ) -> DrillResult:
        started = time.monotonic()
        work = drill_dir / f"db-{index}"
        try:
            await asyncio.to_thread(work.mkdir, parents=True, exist_ok=True)
            free = await asyncio.to_thread(lambda: shutil.disk_usage(work).free)
            needed = cand.size_bytes + (roles.size_bytes if roles else 0) + self.min_free_bytes
            if free < needed:
                raise DrillSkip(
                    f"not enough free space in {work.parent.parent} ({_mb(free)} MB free, ~{_mb(needed)} MB needed)"
                )
            files = [cand.file] + ([roles.file] if roles else [])
            directory = await provider.restore_files(snapshot, files, work / "restore")
            restored = directory / cand.file
            if not await asyncio.to_thread(restored.is_file):
                raise DrillFailure("dump file missing after restore")
            restored_roles = None
            if roles is not None:
                restored_roles = directory / roles.file
                if not await asyncio.to_thread(restored_roles.is_file):
                    raise DrillFailure(f"roles dump {roles.file} missing after restore")
            if cand.db_type == "sqlite":
                status, detail = await _finish_worker(
                    verify_sqlite_file, restored, isinstance(provider, ExternalSnapshotProvider)
                )
            else:
                status, detail = await _finish_worker(
                    self._drill_sql_blocking,
                    drill_id,
                    index,
                    cand,
                    restored,
                    work,
                    host_restore_dir,
                    restored_roles,
                )
        except DrillCleanupError:
            raise
        except DrillSkip as exc:
            status, detail = "skipped", str(exc)
        except (DrillFailure, DrillRepositoryError) as exc:
            status, detail = "failed", str(exc)
        except Exception as exc:
            if type(exc).__name__ == "DockerUnavailableError":
                status, detail = "skipped", f"Docker is not reachable: {exc}"
            else:
                # An unexpected error means the dump was not (fully) tested; it
                # is not evidence that the dump is broken.
                logger.exception("Drill of %s/%s errored", cand.container_name, cand.db_name)
                status, detail = "skipped", f"drill error, dump not tested: {exc}"
        finally:
            await asyncio.to_thread(shutil.rmtree, work, True)
        log = logger.warning if status == "failed" else logger.info
        log("Drill %s/%s (%s): %s — %s", cand.container_name, cand.db_name or cand.file, cand.db_type, status, detail)
        return DrillResult.for_candidate(cand, status, detail, time.monotonic() - started)

    # ---- SQL server drill (blocking; runs in a worker thread) ----

    def _docker(self):
        if self.docker_client is None:
            raise DrillSkip("Docker is not available")
        return self.docker_client

    def _drill_sql_blocking(
        self,
        drill_id: str,
        index: int,
        cand: DumpCandidate,
        restored: Path,
        work: Path,
        host_restore_dir: str | None,
        restored_roles: Path | None = None,
    ) -> tuple[str, str]:
        dump_dir = work / "dump"
        data_dir = work / "data"
        dump_dir.mkdir(parents=True, exist_ok=True)
        data_dir.mkdir(parents=True, exist_ok=True)
        prepared = prepare_sql_dump(restored, dump_dir / "dump.sql", cand.db_type, min_free_bytes=self.min_free_bytes)
        if not prepared.trailer_ok:
            raise DrillFailure("dump is truncated (no completion trailer)")

        # The loaded database typically takes 1-2x the plain dump size.
        needed = prepared.size_bytes * 2 + self.min_free_bytes
        free = shutil.disk_usage(work).free
        if free < needed:
            raise DrillSkip(
                f"not enough free space in {work.parent.parent} to load the dump "
                f"({_mb(free)} MB free, ~{_mb(needed)} MB needed)"
            )

        host_work = None
        if host_restore_dir:
            host_work = os.path.join(host_restore_dir, os.path.relpath(work, work.parent.parent))
        elif prepared.size_bytes > NO_HOST_PATH_MAX_BYTES:
            raise DrillSkip(
                f"dump is {_mb(prepared.size_bytes)} MB and the host path of "
                f"{work.parent.parent} could not be resolved; without it only dumps under "
                f"{NO_HOST_PATH_MAX_BYTES // MIB} MB are drilled (they would load into Docker's own storage)"
            )

        docker = self._docker()
        image, source_env, src_entrypoint, src_cmd = self._source_details(docker, cand)
        if not image:
            raise DrillSkip(f"source image for {cand.container_name} is unknown (container gone and no image recorded)")
        image_config = self._ensure_image(docker, image)
        spec = self._server_spec(cand.db_type, image, source_env, image_config)
        if spec.is_postgres and restored_roles is not None:
            globals_path = dump_dir / "globals.sql"
            if not prepare_pg_globals(restored_roles, globals_path, spec.pg_user):
                raise DrillFailure("the roles dump is truncated (no completion trailer)")
            prepared.globals_path = globals_path

        volumes = None
        if host_work:
            volumes = {
                os.path.join(host_work, "data"): {"bind": spec.data_dir, "mode": "rw"},
                os.path.join(host_work, "dump"): {"bind": CONTAINER_DUMP_DIR, "mode": "ro"},
            }

        attempts: list[tuple[Any, Any, str]] = []
        if (src_entrypoint or src_cmd) and (
            src_entrypoint != image_config.get("Entrypoint") or src_cmd != image_config.get("Cmd")
        ):
            attempts.append((src_entrypoint, src_cmd, "source container's command"))
        attempts.append((None, None, "image default command"))

        tar_path = None if host_work else self._build_dump_tar(prepared.path, work, prepared.globals_path)
        notes: list[str] = []
        for attempt, (entrypoint, command, label) in enumerate(attempts):
            container = None
            try:
                # Until the server is ready nothing about the dump has been
                # tested: start-up problems (s6 images, required env, resource
                # limits, slow storage) are "skipped", never "failed".
                try:
                    container = self._create_container(
                        docker,
                        drill_id,
                        index,
                        attempt,
                        spec,
                        entrypoint,
                        command,
                        volumes,
                    )
                    if tar_path is not None:
                        with open(tar_path, "rb") as fh:
                            if not container.put_archive("/", fh):
                                raise DrillSkip("could not copy the dump into the drill container")
                    container.start()
                    ready, why = self._wait_ready(container, spec)
                except DrillSkip:
                    raise
                except Exception as exc:
                    if type(exc).__name__ == "DockerUnavailableError":
                        raise
                    raise DrillSkip(
                        f"could not start a throwaway {spec.db_type} server from {image}: "
                        f"{exc}; the dump was not tested"
                    ) from exc
                if not ready:
                    if why.startswith("container exited") and attempt + 1 < len(attempts):
                        notes.append(f"with the {label}: {why}")
                        continue
                    raise DrillSkip(f"database server from {image} did not start ({why}); the dump was not tested")
                # Server is up: from here on a problem is a real restore failure,
                # including unexpected errors (e.g. the server dying mid-load).
                try:
                    status, detail = self._load_and_check(container, spec, prepared, cand)
                except (DrillFailure, DrillSkip):
                    raise
                except Exception as exc:
                    if type(exc).__name__ == "DockerUnavailableError":
                        raise
                    raise DrillFailure(f"error while loading or verifying the dump: {exc}") from exc
                if notes:
                    detail += f" (retried with the {label}; {notes[0][:200]})"
                return status, detail
            finally:
                if container is not None and not self._remove_container(container):
                    raise DrillCleanupError("Could not remove disposable drill container")
                if attempt + 1 < len(attempts):
                    shutil.rmtree(data_dir, ignore_errors=True)
                    data_dir.mkdir(parents=True, exist_ok=True)
        raise DrillSkip("database server did not start")  # pragma: no cover - loop always returns

    def _source_details(self, docker, cand: DumpCandidate) -> tuple[str | None, dict, Any, Any]:
        attrs: dict = {}
        try:
            attrs = docker.containers.get(cand.container_name).attrs or {}
        except Exception as exc:
            if type(exc).__name__ == "DockerUnavailableError":
                raise
            logger.debug("Source container %s not inspectable: %s", cand.container_name, exc)
        config = attrs.get("Config") or {}
        env: dict[str, str] = {}
        for item in config.get("Env") or []:
            key, sep, value = str(item).partition("=")
            if sep:
                env[key] = value
        image = cand.image or config.get("Image")
        return image, env, config.get("Entrypoint"), config.get("Cmd")

    @staticmethod
    def _ensure_image(docker, image: str) -> dict:
        try:
            image_obj = docker.images.get(image)
        except Exception as exc:
            if type(exc).__name__ == "DockerUnavailableError":
                raise
            try:
                image_obj = docker.images.pull(image)
            except Exception as pull_exc:
                raise DrillSkip(f"image {image} is not available: {pull_exc}") from pull_exc
        return dict((getattr(image_obj, "attrs", None) or {}).get("Config") or {})

    @staticmethod
    def _server_spec(db_type: str, image: str, source_env: dict, image_config: dict) -> _ServerSpec:
        image_env: dict[str, str] = {}
        for item in image_config.get("Env") or []:
            key, sep, value = str(item).partition("=")
            if sep:
                image_env[key] = value
        password = secrets.token_urlsafe(24)
        if db_type == "postgres":
            env = {
                k: source_env[k]
                for k in ("POSTGRES_USER", "POSTGRES_DB", "POSTGRES_INITDB_ARGS", "PGDATA")
                if source_env.get(k)
            }
            env["POSTGRES_PASSWORD"] = password
            data_dir = env.get("PGDATA") or image_env.get("PGDATA") or "/var/lib/postgresql/data"
            return _ServerSpec(
                db_type=db_type,
                image=image,
                data_dir=data_dir,
                env=env,
                password=password,
                pg_user=env.get("POSTGRES_USER") or "postgres",
            )
        volumes = image_config.get("Volumes") or {}
        data_dir = "/var/lib/mysql"
        if "/var/lib/mysql" not in volumes and "/config" in volumes:
            data_dir = "/config"  # linuxserver-style images
        env = {"MARIADB_ROOT_PASSWORD": password, "MYSQL_ROOT_PASSWORD": password}
        return _ServerSpec(db_type=db_type, image=image, data_dir=data_dir, env=env, password=password)

    def _create_container(
        self, docker, drill_id: str, index: int, attempt: int, spec: _ServerSpec, entrypoint, command, volumes
    ):
        kwargs: dict[str, Any] = {
            "image": spec.image,
            "environment": spec.env,
            "labels": {DRILL_LABEL: drill_id},
            "network_mode": "none",
            "nano_cpus": self.container_nano_cpus,
            "mem_limit": self.container_mem_limit,
            "shm_size": self.container_shm_size,
            "name": f"arkive-drill-{drill_id[:12]}-{index}-{attempt}",
        }
        if entrypoint is not None:
            kwargs["entrypoint"] = entrypoint
        if command is not None:
            kwargs["command"] = command
        if volumes:
            kwargs["volumes"] = volumes
        uid = os.geteuid()
        if uid != 0:
            # Files the drill database writes must stay deletable by Arkive.
            kwargs["user"] = f"{uid}:{os.getegid()}"
        return docker.containers.create(**kwargs)

    @staticmethod
    def _build_dump_tar(dump_path: Path, work: Path, globals_path: Path | None = None) -> Path:
        """Tar the dump as CONTAINER_DUMP_FILE (and the roles dump as
        CONTAINER_GLOBALS_FILE) for put_archive (no shell, no path interpolation)."""
        tar_path = work / "dump.tar"
        with tarfile.open(tar_path, "w") as tar:
            dir_info = tarfile.TarInfo(CONTAINER_DUMP_DIR.lstrip("/"))
            dir_info.type = tarfile.DIRTYPE
            dir_info.mode = 0o755
            dir_info.mtime = int(time.time())
            tar.addfile(dir_info)
            members = [(dump_path, CONTAINER_DUMP_FILE)]
            if globals_path is not None:
                members.append((globals_path, CONTAINER_GLOBALS_FILE))
            for source, name in members:
                file_info = tarfile.TarInfo(name.lstrip("/"))
                file_info.size = source.stat().st_size
                file_info.mode = 0o644
                file_info.mtime = int(time.time())
                with open(source, "rb") as fh:
                    tar.addfile(file_info, fh)
        for source, _name in members:
            try:
                source.unlink()  # the tar now holds the only needed copy
            except OSError:
                pass
        return tar_path

    @staticmethod
    def _exec(container, cmd: list[str], env: dict | None = None) -> tuple[int | None, str]:
        """Short command; non-streaming exec_run reports the real exit code."""
        result = container.exec_run(cmd, environment=env or None)
        output = result.output if hasattr(result, "output") else result[1]
        code = result.exit_code if hasattr(result, "exit_code") else result[0]
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        return code, output or ""

    def _exec_long(self, container, cmd: list[str], env: dict, timeout: float) -> int | None:
        """Long-running command: detached exec + exec_inspect polling.

        A streamed exec would hit the Docker client's read timeout while psql
        runs silently for minutes, and exec_run(stream=True) never reports an
        exit code at all.
        """
        api = getattr(getattr(container, "client", None), "api", None)
        if api is None or not hasattr(api, "exec_create"):
            return self._exec(container, cmd, env)[0]
        exec_id = api.exec_create(container.id, cmd, stdout=True, stderr=True, environment=env)["Id"]
        api.exec_start(exec_id, detach=True)
        deadline = time.monotonic() + timeout
        not_started_since = None
        while True:
            info = api.exec_inspect(exec_id) or {}
            if not info.get("Running"):
                if info.get("ExitCode") is not None:
                    return info["ExitCode"]
                not_started_since = not_started_since or time.monotonic()
                if time.monotonic() - not_started_since > 30:
                    return None
            if time.monotonic() >= deadline:
                raise DrillFailure(f"load did not finish within {int(timeout // 60)} minutes")
            time.sleep(self.poll_seconds)

    def _resolve_mysql_binaries(self, container, spec: _ServerSpec) -> bool:
        for attr, names in (("client", ("mariadb", "mysql")), ("admin", ("mariadb-admin", "mysqladmin"))):
            if getattr(spec, attr):
                continue
            for name in names:
                try:
                    code, _ = self._exec(container, [name, "--version"])
                except Exception:
                    return False
                if code == 0:
                    setattr(spec, attr, name)
                    break
        return bool(spec.client and spec.admin)

    def _mysql_login(self, container, spec: _ServerSpec) -> tuple[bool, str]:
        """Log in to the drill server as root over TCP, as the load will.

        The image was given a random root password. The official images put
        it on every root account. The linuxserver image puts it on root@'%'
        and leaves root@localhost, which a connection from inside the
        container is matched to, without a password: the password is refused
        there and none is accepted. ``spec.password`` becomes the one that
        works. Returns ``(logged in, the first refusal)``.
        """
        refusal = ""
        for password in dict.fromkeys((spec.password, "")):
            code, output = self._exec(
                container,
                [spec.client or "mysql", "-h", "127.0.0.1", "--protocol=tcp", "-uroot", "-N", "-B", "-e", "SELECT 1"],
                {"MYSQL_PWD": password} if password else None,
            )
            if code == 0:
                spec.password = password
                return True, ""
            refusal = refusal or (output.strip().splitlines() or [f"exit {code}"])[-1][:200]
            if not mysql_login_refused(output):
                break
        return False, refusal

    def _wait_ready(self, container, spec: _ServerSpec) -> tuple[bool, str]:
        deadline = time.monotonic() + self.ready_timeout_seconds
        login_error = ""
        while True:
            try:
                container.reload()
            except Exception as exc:
                return False, f"container vanished: {exc}"
            status = getattr(container, "status", "")
            if status in ("exited", "dead"):
                return False, f"container exited: {self._log_tail(container)}"
            if status == "running":
                try:
                    if spec.is_postgres:
                        code, _ = self._exec(
                            container, ["pg_isready", "-q", "-h", "127.0.0.1", "-U", spec.pg_user, "-d", "postgres"]
                        )
                    elif self._resolve_mysql_binaries(container, spec):
                        code, _ = self._exec(
                            container,
                            [spec.admin, "ping", "-h", "127.0.0.1", "--protocol=tcp", "-uroot"],
                            spec.mysql_env(),
                        )
                        if code == 0:
                            # ping also answers 0 for a server that refuses
                            # the login, and a server the drill cannot log in
                            # to has not tested the dump.
                            logged_in, login_error = self._mysql_login(container, spec)
                            code = 0 if logged_in else 1
                    else:
                        code = None
                except Exception:
                    code = None
                if code == 0:
                    return True, ""
            if time.monotonic() >= deadline:
                if not spec.is_postgres and not (spec.client and spec.admin):
                    return False, "no mysql/mariadb client found in the image"
                if login_error:
                    return False, (
                        f"root could not log in to it after {int(self.ready_timeout_seconds)}s: {login_error}"
                    )
                return False, (f"not ready after {int(self.ready_timeout_seconds)}s: {self._log_tail(container)}")
            time.sleep(self.poll_seconds)

    def _load_timeout(self, size_bytes: int) -> float:
        return min(
            self.max_load_timeout_seconds,
            max(self.min_load_timeout_seconds, self.min_load_timeout_seconds + size_bytes / MIB),
        )

    def _load_and_check(
        self, container, spec: _ServerSpec, prepared: PreparedDump, cand: DumpCandidate
    ) -> tuple[str, str]:
        timeout = self._load_timeout(prepared.size_bytes)
        load_started = time.monotonic()
        roles_note = ""
        if spec.is_postgres:
            # The manifest / history name is authoritative; the dump's own
            # \\connect line is the fallback.
            database = next((name for name in (cand.db_name, prepared.database) if valid_pg_dbname(name)), None)
            if database is None:
                raise DrillFailure("could not determine which database the dump creates")
            maintenance_db = "template1" if database == "postgres" else "postgres"
            env = {
                "PGPASSWORD": spec.password,
                "ARKIVE_DRILL_USER": spec.pg_user,
                "ARKIVE_DRILL_MAINTDB": maintenance_db,
            }
            if prepared.globals_path is not None:
                roles_note = self._load_pg_globals(container, env)
            code = self._exec_long(container, ["sh", "-c", _PG_LOAD_SCRIPT], env, timeout)
            tool = "psql"
        else:
            env = {**spec.mysql_env(), "ARKIVE_DRILL_CLIENT": spec.client or "mysql"}
            code = self._exec_long(container, ["sh", "-c", _MYSQL_LOAD_SCRIPT], env, timeout)
            tool = spec.client or "mysql"
        load_seconds = int(time.monotonic() - load_started)
        if code != 0:
            errors = self._load_errors(container)
            hint = ""
            if spec.is_postgres and prepared.globals_path is None and re.search(r'role ".*" does not exist', errors):
                hint = (
                    " (the snapshot has no roles dump for this server, so the roles that own its objects "
                    "could not be created first)"
                )
            raise DrillFailure(f"{tool} load exited with code {code}: {errors}{hint}")

        if spec.is_postgres:
            code, output = self._exec(
                container,
                ["psql", "-X", "-tA", "-h", "127.0.0.1", "-U", spec.pg_user, "-d", database, "-c", _PG_COUNT_SQL],
                {"PGPASSWORD": spec.password},
            )
        else:
            code, output = self._exec(
                container,
                [
                    spec.client or "mysql",
                    "-h",
                    "127.0.0.1",
                    "--protocol=tcp",
                    "-uroot",
                    "-N",
                    "-B",
                    "-e",
                    _MYSQL_SYSTEM_COUNT_SQL.get(cand.db_name, _MYSQL_COUNT_SQL),
                ],
                spec.mysql_env(),
            )
        numbers = re.findall(r"^\s*(\d+)\s*$", output, re.MULTILINE)
        if code != 0 or not numbers:
            raise DrillFailure(f"could not count restored tables: {output.strip()[-300:] or code}")
        restored = int(numbers[-1])
        expected = prepared.create_tables
        size_note = f"{_human_size(prepared.size_bytes)} loaded in {load_seconds}s into {spec.image}{roles_note}"
        if expected == 0:
            return "passed", f"dump declares no tables; loaded cleanly ({size_note})"
        if restored == 0:
            raise DrillFailure(f"load finished but no tables were restored (dump declares {expected})")
        if restored < expected:
            raise DrillFailure(f"only {restored} of {expected} tables were restored")
        extra = f" (dump declares {expected})" if restored != expected else ""
        return "passed", f"{restored} tables restored{extra}; {size_note}"

    def _load_pg_globals(self, container, env: dict) -> str:
        """Load the roles dump ahead of the database dump (see
        ``_PG_GLOBALS_SCRIPT``). Raises DrillFailure when a role or grant did
        not load; returns a note for the result detail."""
        code = self._exec_long(container, ["sh", "-c", _PG_GLOBALS_SCRIPT], env, self.min_load_timeout_seconds)
        if code != 0:
            raise DrillFailure(
                f"the roles dump (pg_dumpall --globals-only) did not load (psql exited with code "
                f"{code}): {self._load_errors(container, CONTAINER_GLOBALS_ERR)}"
            )
        # Not knowing what went wrong is not "nothing went wrong".
        code, output = self._exec(container, ["head", "-c", str(_GLOBALS_ERR_MAX_BYTES + 1), CONTAINER_GLOBALS_ERR])
        if code != 0:
            raise DrillFailure(f"could not read psql's messages from loading the roles dump (exit code {code})")
        errors, existing = pg_globals_errors(output)
        if len(output.encode()) > _GLOBALS_ERR_MAX_BYTES:
            errors.append(f"more than {_GLOBALS_ERR_MAX_BYTES // 1024} KiB of messages; the rest was not checked")
        if errors:
            more = f" (and {len(errors) - 3} more)" if len(errors) > 3 else ""
            raise DrillFailure(
                "the roles dump (pg_dumpall --globals-only) did not load cleanly: "
                + redact_credentials(" | ".join(errors[:3]))[:600]
                + more
            )
        if existing:
            return f"; roles dump loaded ({existing} already existed in the drill server, created by its image)"
        return "; roles dump loaded"

    def _load_errors(self, container, path: str = CONTAINER_LOAD_ERR) -> str:
        try:
            _code, output = self._exec(container, ["tail", "-c", "1500", path])
        except Exception:
            output = ""
        lines = [ln for ln in output.strip().splitlines() if ln.strip()]
        errors = [ln for ln in lines if "ERROR" in ln or "error" in ln.lower()] or lines
        return redact_credentials(" | ".join(errors[-3:]))[:600] or "no error output"

    @staticmethod
    def _log_tail(container) -> str:
        try:
            raw = container.logs(tail=15)
            text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        except Exception:
            return "no logs"
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return redact_credentials(" | ".join(lines[-4:]))[:600] or "no logs"

    @staticmethod
    def _remove_container(container) -> bool:
        try:
            container.remove(force=True, v=True)
            return True
        except Exception as exc:
            logger.warning(
                "Could not remove drill container %s: %s",
                getattr(container, "name", getattr(container, "id", "?")),
                exc,
            )
            return False

    # ---- startup sweep helpers ----

    def _remove_stale_dirs(self) -> None:
        for root in (Path(self.config.restore_dir), scratch_root()):
            self._sweep_root(root)

    def _sweep_root(self, root: Path) -> None:
        if not root.is_dir():
            return
        for entry in root.iterdir():
            # Only directories this engine created: exact name format AND the
            # ownership marker naming the same drill. A user restore into e.g.
            # restore_dir/drill-recovery is never touched.
            match = _DRILL_DIR_RE.match(entry.name)
            if not match or entry.is_symlink() or not entry.is_dir():
                continue
            if match.group(1) == self._current_drill_id:
                continue
            try:
                owner = (entry / DRILL_MARKER).read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if owner != match.group(1):
                continue
            shutil.rmtree(entry, ignore_errors=True)
            logger.info("Removed stale drill directory %s", entry)

    def _remove_leftover_containers_blocking(self) -> int:
        removed = 0
        for container in self.docker_client.containers.list(
            all=True, filters={"label": DRILL_LABEL}, ignore_removed=True
        ):
            labels = getattr(container, "labels", None) or {}
            if self._current_drill_id and labels.get(DRILL_LABEL) == self._current_drill_id:
                continue
            if self._remove_container(container):
                removed += 1
        if removed:
            logger.warning("Removed %d leftover restore drill container(s)", removed)
        return removed

    # ---- data access ----

    async def _wait_until_idle(self) -> bool:
        deadline = time.monotonic() + self.idle_wait_seconds
        while True:
            try:
                self.lock_manager.cleanup_stale_backup_lock()
                busy = self.lock_manager.is_backup_running() or self.lock_manager.is_restore_running()
            except Exception as exc:
                logger.debug("Lock check failed: %s", exc)
                busy = False
            if not busy:
                return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(self.idle_poll_seconds)

    async def _known_databases(self) -> tuple[list[dict], dict[str, str]]:
        known: list[dict] = []
        images: dict[str, str] = {}
        try:
            async with aiosqlite.connect(self.config.db_path) as db:
                db.row_factory = aiosqlite.Row
                cursor = await db.execute(
                    """SELECT DISTINCT container_name, db_type, db_name FROM job_run_databases
                       WHERE run_id IN (
                           SELECT jr.id FROM job_runs jr
                           WHERE EXISTS (SELECT 1 FROM job_run_databases d WHERE d.run_id = jr.id)
                           ORDER BY jr.started_at DESC LIMIT 20)"""
                )
                known.extend(dict(r) for r in await cursor.fetchall())
                cursor = await db.execute("SELECT name, image, databases FROM discovered_containers")
                for row in await cursor.fetchall():
                    if row["image"]:
                        images[row["name"]] = row["image"]
                    try:
                        entries = json.loads(row["databases"] or "[]")
                    except (TypeError, ValueError):
                        entries = []
                    for entry in entries:
                        if isinstance(entry, dict):
                            known.append({k: entry.get(k) for k in ("container_name", "db_type", "db_name")})
        except Exception as exc:
            logger.warning("Drill: could not read database history: %s", exc)
        return known, images

    async def _drill_history(self, scope: tuple[str, str, str, str]) -> dict[tuple[str, str], tuple[str, str]]:
        history: dict[tuple[str, str], tuple[str, str]] = {}
        try:
            async with aiosqlite.connect(self.config.db_path) as db:
                if scope[0] == "external_restic":
                    # Keep a failure open until that same copy of the database passes.
                    cursor = await db.execute(
                        """SELECT d.started_at, loc.value ->> 'location_key',
                                  r.value ->> 'container_name', r.value ->> 'db_name', r.value ->> 'status'
                           FROM restore_drills d, json_each(d.locations) loc, json_each(loc.value, '$.results') r
                           WHERE (d.provider, d.repository_id, d.source, d.export_path) = (?, ?, ?, ?)
                             AND d.status != 'running' AND r.value ->> 'status' IN ('passed', 'failed', 'limited')
                           ORDER BY d.started_at, d.rowid""",
                        scope,
                    )
                    latest = {}
                    for at, key, container, name, status in await cursor.fetchall():
                        latest[key, container, name] = (at, status)
                    for (_, container, name), result in latest.items():
                        current = history.get((container, name))
                        if current is None or result[1] == "failed" or (current[1] != "failed" and result < current):
                            history[container, name] = result
                    return history
                cursor = await db.execute(
                    """SELECT r.container_name, COALESCE(r.db_name, ''), r.status, d.started_at
                       FROM restore_drill_results r JOIN restore_drills d ON d.id = r.drill_id
                       WHERE r.status IN ('passed', 'failed', 'limited')
                       AND (d.provider, d.repository_id, d.source, d.export_path) = (?, ?, ?, ?)
                       ORDER BY d.started_at, r.id""",
                    scope,
                )
                for container, db_name, status, started_at in await cursor.fetchall():
                    history[(container, db_name)] = (started_at or "", status)
        except Exception as exc:
            logger.warning("Drill: could not read drill history: %s", exc)
        return history

    async def _resolve_host_restore_dir(self, root: Path) -> str | None:
        restore_dir = str(root)
        if not running_in_container():
            return restore_dir
        if self.docker_client is None:
            return None
        try:
            host = await asyncio.to_thread(host_path_for, restore_dir, self.docker_client)
        except Exception as exc:
            logger.debug("Host path lookup failed: %s", exc)
            return None
        if host and host.startswith("/var/lib/docker/"):
            # A named/anonymous volume lives in Docker's own storage anyway.
            return None
        return host

    async def _persist(self, drill_id: str, outcome: DrillOutcome, duration: int) -> None:
        try:
            async with aiosqlite.connect(self.config.db_path) as db:
                await db.execute(
                    """UPDATE restore_drills
                       SET status = ?, target_id = ?, snapshot_id = ?, completed_at = ?,
                           duration_seconds = ?, databases_tested = ?, databases_passed = ?,
                           databases_failed = ?, error_message = ?, snapshot_at = ?, export_run = ?, export_at = ?, locations = ?
                       WHERE id = ?""",
                    (
                        outcome.status,
                        outcome.target_id,
                        outcome.snapshot_id,
                        _now(),
                        duration,
                        len(outcome.tested),
                        outcome.passed,
                        outcome.failed,
                        outcome.error_message,
                        outcome.snapshot_at,
                        outcome.export_run,
                        outcome.export_at,
                        json.dumps(outcome.locations),
                        drill_id,
                    ),
                )
                await db.executemany(
                    """INSERT INTO restore_drill_results
                       (drill_id, container_name, db_type, db_name, dump_file, dump_size_bytes,
                        status, detail, duration_seconds)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        (
                            drill_id,
                            r.container_name,
                            r.db_type or "unknown",
                            r.db_name,
                            r.dump_file,
                            r.dump_size_bytes or 0,
                            r.status,
                            r.detail,
                            r.duration_seconds,
                        )
                        for r in outcome.results
                    ],
                )
                await db.commit()
        except Exception as exc:
            logger.error("Could not persist restore drill %s: %s", drill_id, exc)
            raise

    async def _record_activity(self, drill_id: str, outcome: DrillOutcome, duration: int) -> None:
        tested = len(outcome.tested)
        if outcome.status == "passed":
            message = f"Restore drill passed: {outcome.passed} database(s) restored from snapshot {outcome.snapshot_id}"
            severity = "info"
        elif outcome.status == "failed":
            message = f"Restore drill failed: {outcome.error_message or f'{outcome.failed} of {tested} failed'}"
            severity = "error"
        else:
            message = f"Restore drill skipped: {outcome.error_message or 'nothing to test'}"
            severity = "warning"
        if outcome.status == "limited":
            message = outcome.error_message or "Limited restore verification"
        if outcome.locations:
            message = (
                "External Restic "
                + ", ".join(f"{r['location_key']} {r['status']}" for r in outcome.locations)
                + ". "
                + message
            )
        details = {
            "drill_id": drill_id,
            "status": outcome.status,
            "provider": outcome.provider,
            "source": outcome.source,
            "export_run": outcome.export_run,
            "target_id": outcome.target_id,
            "snapshot_id": outcome.snapshot_id,
            "duration_seconds": duration,
            "databases_tested": tested,
            "databases_passed": outcome.passed,
            "databases_failed": outcome.failed,
            "results": [
                {
                    "container_name": r.container_name,
                    "db_name": r.db_name,
                    "db_type": r.db_type,
                    "status": r.status,
                    "detail": r.detail[:300],
                }
                for r in outcome.results
            ][:50],
        }
        try:
            async with aiosqlite.connect(self.config.db_path) as db:
                await log_activity(db, "system", "restore_drill", message[:500], details, severity=severity)
        except Exception as exc:
            logger.warning("Could not record restore drill activity: %s", exc)

    async def _notify_failure(self, outcome: DrillOutcome) -> None:
        if not self.notifier:
            return
        failures = [r for r in outcome.results if r.status == "failed"]
        lines = [
            f"- {r.container_name}/{r.db_name or r.dump_file} ({r.db_type}): {r.detail[:300]}" for r in failures[:10]
        ]
        body = (
            f"{len(failures)} of {len(outcome.tested)} database dump(s) from snapshot "
            f"{outcome.snapshot_id} on {outcome.target_name} could not be restored."
        )
        if lines:
            body += "\n" + "\n".join(lines)
        elif outcome.error_message:
            body = outcome.error_message
        limited = outcome.status == "limited"
        if outcome.locations:
            body = (
                "\n".join(
                    f"{r['location_key']}: {r['status']} {r.get('error_message') or ''}" for r in outcome.locations
                )
                + "\n"
                + body
            )
        try:
            await self.notifier.send(
                "drill.failed",
                "Restore Drill Limited" if limited else "Restore Drill Failed",
                body,
                severity="warning" if limited else "error",
                dedupe_key="restore_drill" if outcome.provider == "restic" else "drill:" + outcome.source,
            )
        except Exception as exc:
            logger.warning("Failed to send restore drill notification: %s", exc)

    async def _publish(self, event: str, payload: dict) -> None:
        if self.event_bus is None:
            return
        try:
            result = self.event_bus.publish(event, payload)
            if asyncio.iscoroutine(result):
                await result
        except Exception as exc:
            logger.debug("Could not publish %s: %s", event, exc)
