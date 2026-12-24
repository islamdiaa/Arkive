"""One verdict on a SQLite copy for the dumper, the weekly verification and the drill.

Arkive checks a copy with the SQLite in its own image, while every app brings
its own. A healthy database can be unreadable here in two ways, and neither
is damage:

- It needs something only the app has: a collation, a module, a function or
  a tokenizer (Plex's ``icu_root``). ``PRAGMA integrity_check`` cannot
  evaluate it, so the copy is ``unverifiable`` and kept.
- Its schema is written for a newer SQLite. The image has Debian 13's 3.46.
  Up to 0.7.6 it had 3.40, which could not read audiobookshelf's triggers:
  they use ``GROUP_CONCAT(... ORDER BY ...)``, which SQLite reads since
  3.44. SQLite then refuses every statement with
  ``malformed database schema (<name>) - near "ORDER": syntax error``. With
  its writable_schema flag set it skips the entries it cannot parse and
  checks the rest. A skipped trigger or view owns no pages, so ``ok`` still
  covers every page of the file. A skipped table or index leaves its pages
  unaccounted for (``Page N is never used``); that copy is ``unverifiable``.

Anything else the check reports is a failed copy.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

# integrity_check needs something the stock sqlite3 does not have.
UNVERIFIABLE_MARKERS = (
    "no such collation sequence",
    "no such module",
    "no such function",
    "no such tokenizer",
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


def only_unused_pages(lines: Iterable[str]) -> bool:
    """True when integrity_check reported nothing but pages no parsed table or index owns."""
    found = False
    for line in lines:
        line = line.strip()
        if not line or line.startswith("***"):
            continue
        if not _UNUSED_PAGE_RE.match(line):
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


def _detail(result) -> str:
    return (result.stdout or result.stderr or "").strip()


async def check_copy(path: str, run, *, timeout: int | None = 300) -> SqliteCheck:
    """Run ``PRAGMA integrity_check`` on ``path`` with the sqlite3 binary.

    ``run`` is the caller's ``run_command``, so a test that patches it in the
    caller's module sees these commands too.
    """
    result = await run(["sqlite3", path, "PRAGMA integrity_check"], timeout=timeout)
    output = f"{result.stdout or ''}\n{result.stderr or ''}"
    if is_unverifiable(output):
        return SqliteCheck("unverifiable", _detail(result))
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
    if is_unverifiable(f"{stdout}\n{stderr}"):
        return SqliteCheck("unverifiable", retry_detail, skipped)
    clean = retry.returncode == 0 and "error" not in stderr.lower()
    if clean and stdout.strip().lower() == "ok":
        return SqliteCheck("ok", "", skipped)
    if clean and only_unused_pages(stdout.splitlines()):
        return SqliteCheck("unverifiable", _detail(result), skipped)
    return SqliteCheck("failed", retry_detail or _detail(result), skipped)
