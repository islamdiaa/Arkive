"""One verdict on a SQLite copy for the dumper, the weekly verification and the drill.

Arkive checks a copy with the SQLite in its own image, while every app brings
its own. A healthy database can fail that check in three ways, and none of
them is damage:

- It needs something only the app has: a collation, a function, a tokenizer or
  a newer full-text option (Plex's ``icu_root`` and ``collating``). Then
  ``PRAGMA integrity_check`` stops before it reads a page. Since 3.44 it also
  opens every full-text table, so a tokenizer that never mattered before stops
  it too.
- Its full-text index does not match its table, or cannot be compared with it
  (also new in 3.44, which reports even a healthy contentless FTS4 table). The
  index only repeats text from the app's tables, and the app can rebuild it.
- Its schema is written for a newer SQLite. The image has Debian 13's 3.46.
  Up to 0.7.6 it had 3.40, which could not read audiobookshelf's triggers:
  they use ``GROUP_CONCAT(... ORDER BY ...)``, which SQLite reads since
  3.44. SQLite then refuses every statement with
  ``malformed database schema (<name>) - near "ORDER": syntax error``. With
  its writable_schema flag set it skips the entries it cannot parse and
  checks the rest. A skipped trigger or view owns no pages, so ``ok`` still
  covers every page of the file. A skipped table or index leaves its pages
  unaccounted for (``Page N is never used``); that copy is ``unverifiable``.

An ``unverifiable`` copy is kept, but only after ``table_damage`` has checked
its ordinary tables one by one, so real damage in it still fails. Anything
else the check reports is a failed copy.
"""

from __future__ import annotations

import asyncio
import re
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import quote

# integrity_check needs something the stock sqlite3 does not have.
UNVERIFIABLE_MARKERS = (
    "no such collation sequence",
    "no such module",
    "no such function",
    "unknown function",
    "no such tokenizer",  # FTS5
    "unknown tokenizer",  # FTS3 and FTS4
    "error in tokenizer constructor",
    # A full-text table made by a newer SQLite than this one.
    "unrecognized option",
    "unrecognized parameter",
    "invalid fts5 file format",
)

# For a connection of Python's sqlite3 module.
WRITABLE_SCHEMA = "PRAGMA writable_schema=ON;"
# For the sqlite3 shell. Since SQLite 3.42 the shell opens its connection in
# defensive mode, where the pragma does nothing; this dot-command sets the same
# flag in old and new shells. It prints the setting ("    writable_schema on"),
# which ``shell_output`` takes out again.
SHELL_WRITABLE_SCHEMA = ".dbconfig writable_schema on"
_DBCONFIG_ECHO_RE = re.compile(r"^\s*writable_schema (?:on|off)\s*$", re.IGNORECASE)

_SCHEMA_ERROR_RE = re.compile(r"malformed database schema \((?P<name>[^)\n]*)\) - (?P<reason>[^\n]*)", re.IGNORECASE)
# What SQLite says about schema text it cannot parse. Damage to the schema
# reads differently ("invalid rootpage", "database disk image is malformed").
_PARSE_REASONS = ("syntax error", "unrecognized token", "unknown table option")
# SQLite 3.40 and 3.41 say "Page 3 is never used"; 3.44 and later say "Page 3: never used".
_UNUSED_PAGE_RE = re.compile(r"^page \d+(?::| is) never used$", re.IGNORECASE)
_TEXT_INDEX_RE = re.compile(
    r"^(?:malformed inverted index for FTS\d+ table \S.*"
    r"|unable to validate the inverted index for FTS\d+ table \S.*?: (?P<reason>.+))$",
    re.IGNORECASE,
)
# Result codes that mean the file itself is bad or could not be read.
_DAMAGE_CODES = (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_IOERR)


@dataclass(frozen=True)
class SqliteCheck:
    """``status`` is ``ok``, ``unverifiable`` or ``failed``.

    ``detail`` is SQLite's own text for the last two. ``skipped_schema`` names
    the schema entry this SQLite could not parse when the check ran without it.
    """

    status: str
    detail: str = ""
    skipped_schema: str | None = None


def unparsed_schema_object(text: str | None) -> str | None:
    """Name of the schema entry this SQLite cannot parse, or ``None``."""
    match = _SCHEMA_ERROR_RE.search(text or "")
    if match and any(reason in match.group("reason").lower() for reason in _PARSE_REASONS):
        return match.group("name").strip() or "unnamed"
    return None


def _is_text_index_finding(line: str) -> bool:
    match = _TEXT_INDEX_RE.match(line)
    if not match:
        return False
    reason = (match.group("reason") or "").strip().lower()
    # "database disk image is malformed" as the reason is damage.
    return reason in ("", "sql logic error") or is_unverifiable(reason)


def only_harmless(lines: Iterable[str], *, unused_pages: bool = False) -> bool:
    """True when integrity_check reported something, and none of it is damage.

    That is a full-text index out of step with its table and, with
    ``unused_pages`` (some schema entries were skipped), pages that no parsed
    table or index owns.
    """
    found = False
    for line in lines:
        line = line.strip()
        if not line or line.startswith("***"):
            continue
        if not (_is_text_index_finding(line) or (unused_pages and _UNUSED_PAGE_RE.match(line))):
            return False
        found = True
    return found


def is_unverifiable(text: str | None) -> bool:
    return any(marker in (text or "").lower() for marker in UNVERIFIABLE_MARKERS)


def tolerant_command(path: str, sql: str, *, readonly: bool = False) -> list[str]:
    """sqlite3 arguments that run ``sql`` without the schema entries this SQLite cannot parse."""
    options = ["-readonly"] if readonly else []
    return ["sqlite3", *options, path, SHELL_WRITABLE_SCHEMA, sql]


def shell_output(stdout: str | None) -> str:
    """Output of a ``tolerant_command`` without the line its dot-command prints."""
    return "\n".join(line for line in (stdout or "").splitlines() if not _DBCONFIG_ECHO_RE.match(line))


def table_damage(path: str, *, tolerant: bool = False, timeout: float | None = None) -> str | None:
    """Check the ordinary tables of ``path`` one by one; SQLite's text for the first damaged one.

    For a file whose full integrity_check cannot run or cannot be trusted. The
    check of a single table reads its pages and indexes and does not open the
    file's virtual tables; their contents live in ordinary tables, which are
    checked. A table this SQLite cannot check (its index uses the app's
    collation) is passed over. ``None`` means that no damage was found, also
    when the time ran out or the file could not be opened. ``tolerant`` skips
    schema entries this SQLite cannot parse.
    """
    deadline = None if timeout is None else time.monotonic() + timeout
    try:
        conn = sqlite3.connect(f"file:{quote(str(path))}?mode=ro&immutable=1", uri=True, timeout=5)
    except sqlite3.Error:
        return None
    try:
        conn.text_factory = lambda raw: raw.decode("utf-8", "replace")
        if deadline is not None:
            conn.set_progress_handler(lambda: time.monotonic() > deadline, 100_000)
        if tolerant:
            conn.execute(WRITABLE_SCHEMA)
        # Virtual tables and views have no root page of their own.
        listed = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND rootpage > 0").fetchall()
        for name in ("sqlite_schema", *(row[0] for row in listed)):
            if deadline is not None and time.monotonic() > deadline:
                return None
            quoted = name.replace("'", "''")
            rows: list[str] = []
            try:
                for row in conn.execute(f"PRAGMA integrity_check('{quoted}')"):
                    rows.append(str(row[0]))
            except sqlite3.Error as exc:
                if not _is_damage(exc):
                    continue
                # SQLite can describe the damage first and then give up on it.
                rows.append(str(exc))
            if rows and rows != ["ok"] and not only_harmless(line for row in rows for line in row.splitlines()):
                return "; ".join(rows[:5])
    except sqlite3.Error as exc:
        return str(exc) if _is_damage(exc) else None
    finally:
        conn.close()
    return None


def _is_damage(exc: sqlite3.Error) -> bool:
    # The low byte is the primary code; the rest says where it happened.
    return (getattr(exc, "sqlite_errorcode", None) or 0) & 0xFF in _DAMAGE_CODES


def _detail(result) -> str:
    return (result.stdout or result.stderr or "").strip()


def _inconclusive(result, stdout: str, *, unused_pages: bool = False) -> bool:
    """True when the check could not run, or ended with findings that are not damage."""
    stderr = result.stderr or ""
    reported = bool(stdout.strip())
    if reported and not only_harmless(stdout.splitlines(), unused_pages=unused_pages):
        return False
    if is_unverifiable(stderr):
        return True
    return reported and result.returncode == 0 and "error" not in stderr.lower()


async def check_copy(path: str, run, *, timeout: int | None = 300) -> SqliteCheck:
    """Run ``PRAGMA integrity_check`` on ``path`` with the sqlite3 binary.

    ``run`` is the caller's ``run_command``, so a test that patches it in the
    caller's module sees these commands too.
    """

    async def unverifiable(detail: str, skipped: str | None = None) -> SqliteCheck:
        damage = await asyncio.to_thread(table_damage, path, tolerant=skipped is not None, timeout=timeout)
        if damage:
            return SqliteCheck("failed", damage, skipped)
        return SqliteCheck("unverifiable", detail, skipped)

    result = await run(["sqlite3", path, "PRAGMA integrity_check"], timeout=timeout)
    output = f"{result.stdout or ''}\n{result.stderr or ''}"
    if _inconclusive(result, result.stdout or ""):
        return await unverifiable(_detail(result))
    if result.returncode == 0 and (result.stdout or "").strip().lower() == "ok":
        return SqliteCheck("ok")
    skipped = unparsed_schema_object(output)
    if not skipped:
        return SqliteCheck("failed", _detail(result))

    # Read-only: writable_schema also lifts the guard on sqlite_schema itself.
    retry = await run(tolerant_command(path, "PRAGMA integrity_check;", readonly=True), timeout=timeout)
    stdout = shell_output(retry.stdout)
    stderr = retry.stderr or ""
    retry_detail = (stdout or stderr).strip()
    if _inconclusive(retry, stdout, unused_pages=True):
        return await unverifiable(retry_detail if is_unverifiable(stderr) else _detail(result), skipped)
    clean = retry.returncode == 0 and "error" not in stderr.lower()
    if clean and stdout.strip().lower() == "ok":
        return SqliteCheck("ok", "", skipped)
    return SqliteCheck("failed", retry_detail or _detail(result), skipped)
