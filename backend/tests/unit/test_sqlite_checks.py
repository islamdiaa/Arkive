"""A SQLite copy this image's SQLite cannot read is not a damaged copy.

The schema entries here are rewritten to text no SQLite parses, which is what
a trigger written for a newer SQLite looks like to an older one.
"""

import re
import shutil
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.config import ArkiveConfig
from app.models.discovery import DiscoveredDatabase
from app.services import sqlite_checks
from app.services.db_dumper import DBDumper
from app.services.restore_drill import verify_sqlite_file
from app.services.verify_engine import VerifyEngine
from app.utils.subprocess_runner import CommandResult, run_command

CLI_SCHEMA_ERROR = (
    'Error: in prepare, malformed database schema (update_names_on_insert) - near "ORDER": syntax error (11)'
)
# The same refusal as the shell of SQLite 3.53 words it.
NEWER_CLI_SCHEMA_ERROR = (
    "Parse error in 2nd command line argument: "
    'malformed database schema (update_names_on_insert) - near "ORDER": syntax error (11)'
)
# What ".dbconfig writable_schema on" prints before the statement's own output.
ECHO = "    writable_schema on\n"


def newer_schema_db(path: Path, entry: str = "trigger") -> Path:
    """A healthy database with one schema entry SQLite cannot parse."""
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("CREATE TABLE audit (n INTEGER)")
    conn.execute("CREATE TRIGGER items_ai AFTER INSERT ON items BEGIN INSERT INTO audit VALUES (1); END")
    conn.executemany("INSERT INTO items (name) VALUES (?)", [("alpha",), ("beta",)])
    conn.commit()
    conn.execute("PRAGMA writable_schema=ON")
    if entry == "trigger":
        conn.execute(
            "UPDATE sqlite_master SET sql = replace(sql, 'VALUES (1)', 'VALUES (1 FROM THE FUTURE)') "
            "WHERE name = 'items_ai'"
        )
    else:
        conn.execute(
            "UPDATE sqlite_master SET sql = 'CREATE TABLE audit (n INTEGER FROM THE FUTURE)' WHERE name = 'audit'"
        )
    conn.commit()
    conn.close()
    return path


def damage_items_table(path: Path) -> None:
    """Overwrite the cell pointers of the items table's root page."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA writable_schema=ON")
    page_size = conn.execute("PRAGMA page_size").fetchone()[0]
    root = conn.execute("SELECT rootpage FROM sqlite_master WHERE name = 'items'").fetchone()[0]
    conn.close()
    with open(path, "r+b") as f:
        f.seek((root - 1) * page_size + 8)
        f.write(b"\xff" * 8)


class TestMessages:
    @pytest.mark.parametrize(
        "text",
        [
            CLI_SCHEMA_ERROR,
            NEWER_CLI_SCHEMA_ERROR,
            'malformed database schema (update_names_on_insert) - near "ORDER": syntax error',
            'malformed database schema (u) - unrecognized token: "1_000_000"',
            "malformed database schema (t) - unknown table option: FUTURE",
        ],
    )
    def test_schema_text_this_sqlite_cannot_parse(self, text):
        assert sqlite_checks.unparsed_schema_object(text) in ("update_names_on_insert", "u", "t")

    @pytest.mark.parametrize(
        "text",
        [
            "malformed database schema (items) - invalid rootpage",
            "database disk image is malformed",
            "row 12 missing from index idx_bookmarks",
            "ok",
            "",
            None,
        ],
    )
    def test_damage_is_not_a_newer_schema(self, text):
        assert sqlite_checks.unparsed_schema_object(text) is None

    def test_unused_pages_in_both_spellings(self):
        assert sqlite_checks.only_harmless(["*** in database main ***", "Page 3 is never used"], unused_pages=True)
        assert sqlite_checks.only_harmless(
            ["*** in database main ***", "Page 3: never used", "Page 4: never used"], unused_pages=True
        )

    def test_unused_pages_next_to_damage_do_not_count(self):
        lines = ["*** in database main ***", "Page 3 is never used", "On tree page 2 cell 0: Offset 65535 out of range"]
        assert not sqlite_checks.only_harmless(lines, unused_pages=True)
        assert not sqlite_checks.only_harmless([], unused_pages=True)
        assert not sqlite_checks.only_harmless(["*** in database main ***"], unused_pages=True)

    def test_shell_command_sets_the_flag_with_a_dot_command(self):
        # Not the pragma: the shell is in defensive mode since SQLite 3.42 and ignores it.
        assert sqlite_checks.tolerant_command("/x.db", "PRAGMA integrity_check;", readonly=True) == [
            "sqlite3",
            "-readonly",
            "/x.db",
            ".dbconfig writable_schema on",
            "PRAGMA integrity_check;",
        ]
        assert sqlite_checks.tolerant_command("/x.db", "PRAGMA journal_mode=DELETE;")[:2] == ["sqlite3", "/x.db"]

    def test_shell_output_drops_the_dot_command_line(self):
        assert sqlite_checks.shell_output(ECHO + "ok\n") == "ok"
        assert sqlite_checks.shell_output(ECHO + "*** in database main ***\nPage 3: never used\n") == (
            "*** in database main ***\nPage 3: never used"
        )
        assert sqlite_checks.shell_output("ok\n") == "ok"
        assert sqlite_checks.shell_output(None) == ""


def _runner(first: CommandResult, retry: CommandResult | None = None):
    calls = []

    async def run(cmd, **kwargs):
        calls.append(cmd)
        return retry if sqlite_checks.SHELL_WRITABLE_SCHEMA in cmd else first

    return run, calls


class TestCheckCopy:
    @pytest.mark.asyncio
    async def test_ok_needs_no_second_run(self):
        run, calls = _runner(CommandResult(0, "ok\n", "", 0.1, ""))
        check = await sqlite_checks.check_copy("/x.db", run)
        assert check == sqlite_checks.SqliteCheck("ok")
        assert len(calls) == 1

    @pytest.mark.asyncio
    async def test_damage_fails_without_a_second_run(self):
        run, calls = _runner(CommandResult(0, "row 12 missing from index idx_bookmarks\n", "", 0.1, ""))
        check = await sqlite_checks.check_copy("/x.db", run)
        assert check.status == "failed" and "idx_bookmarks" in check.detail
        assert len(calls) == 1

    @pytest.mark.asyncio
    async def test_newer_trigger_is_checked_without_it(self):
        retry = CommandResult(0, ECHO + "ok\n", "", 0.1, "")
        run, calls = _runner(CommandResult(11, "", CLI_SCHEMA_ERROR, 0.1, ""), retry)
        check = await sqlite_checks.check_copy("/x.db", run)
        assert check.status == "ok"
        assert check.skipped_schema == "update_names_on_insert"
        assert calls[1] == sqlite_checks.tolerant_command("/x.db", "PRAGMA integrity_check;", readonly=True)

    @pytest.mark.asyncio
    async def test_newer_shell_wording_is_recognised(self):
        retry = CommandResult(0, ECHO + "ok\n", "", 0.1, "")
        run, calls = _runner(CommandResult(1, "", NEWER_CLI_SCHEMA_ERROR, 0.1, ""), retry)
        check = await sqlite_checks.check_copy("/x.db", run)
        assert check.status == "ok" and len(calls) == 2

    @pytest.mark.asyncio
    async def test_newer_table_is_unverifiable(self):
        retry = CommandResult(0, ECHO + "*** in database main ***\nPage 3 is never used\n", "", 0.1, "")
        run, _ = _runner(CommandResult(11, "", CLI_SCHEMA_ERROR, 0.1, ""), retry)
        check = await sqlite_checks.check_copy("/x.db", run)
        assert check.status == "unverifiable"
        assert "syntax error" in check.detail

    @pytest.mark.asyncio
    async def test_newer_schema_with_damage_fails(self):
        retry = CommandResult(
            0,
            ECHO + "*** in database main ***\nOn tree page 3 cell 1: Offset 65535 out of range 4061..4092\n",
            "Error: stepping, database disk image is malformed (11)",
            0.1,
            "",
        )
        run, _ = _runner(CommandResult(11, "", CLI_SCHEMA_ERROR, 0.1, ""), retry)
        check = await sqlite_checks.check_copy("/x.db", run)
        assert check.status == "failed"
        assert "Offset 65535" in check.detail and "writable_schema" not in check.detail


class TestDrillCheck:
    def test_newer_trigger_passes_with_integrity_checked(self, tmp_path):
        path = newer_schema_db(tmp_path / "abs.sqlite")
        status, detail = verify_sqlite_file(path)
        assert status == "passed"
        assert detail.startswith("integrity_check ok; 2 tables")
        assert "'items_ai'" in detail and "newer SQLite" in detail

    def test_newer_table_passes_as_not_verifiable(self, tmp_path):
        path = newer_schema_db(tmp_path / "abs.sqlite", entry="table")
        status, detail = verify_sqlite_file(path)
        assert status == "passed"
        assert "not verifiable" in detail and "needs a newer SQLite" in detail

    def test_newer_trigger_with_damage_fails(self, tmp_path):
        path = newer_schema_db(tmp_path / "abs.sqlite")
        damage_items_table(path)
        status, detail = verify_sqlite_file(path)
        assert status == "failed"

    def test_damaged_schema_root_is_not_excused(self, tmp_path):
        path = tmp_path / "bad.sqlite"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO items (name) VALUES ('alpha')")
        conn.commit()
        conn.execute("PRAGMA writable_schema=ON")
        conn.execute("UPDATE sqlite_master SET rootpage = 99 WHERE name = 'items'")
        conn.commit()
        conn.close()
        status, _ = verify_sqlite_file(path)
        assert status == "failed"


def _dumper(tmp_path):
    config = MagicMock()
    config.dump_dir = tmp_path
    return DBDumper(MagicMock(), config)


def _fake_sqlite3(journal_calls: list, retry_stdout: str):
    """A sqlite3 3.40 that meets a trigger written for 3.44."""

    async def fake_run(cmd, **kwargs):
        sql = cmd[-1]
        if sql.startswith(".backup"):
            conn = sqlite3.connect(sql.split(" ", 1)[1].strip("'"))
            conn.execute("CREATE TABLE t (a)")
            conn.close()
            return CommandResult(0, "", "", 0.1, "")
        tolerant = sqlite_checks.SHELL_WRITABLE_SCHEMA in cmd
        if "journal_mode" in sql:
            journal_calls.append(cmd)
            return (
                CommandResult(0, ECHO + "delete\n", "", 0.1, "")
                if tolerant
                else CommandResult(11, "", CLI_SCHEMA_ERROR, 0.1, "")
            )
        if tolerant:
            return CommandResult(0, ECHO + retry_stdout, "", 0.1, "")
        return CommandResult(11, "", CLI_SCHEMA_ERROR, 0.1, "")

    return fake_run


class TestDumper:
    @pytest.mark.asyncio
    async def test_newer_trigger_is_dumped_and_checked(self, tmp_path):
        dumper = _dumper(tmp_path)
        src = tmp_path / "src.sqlite"
        src.write_bytes(b"x")
        journal_calls = []
        with patch("app.services.db_dumper.run_command", side_effect=_fake_sqlite3(journal_calls, "ok\n")):
            result = await dumper._dump_sqlite(
                DiscoveredDatabase(
                    container_name="audiobookshelf", db_type="sqlite", db_name="absdatabase.sqlite", host_path=str(src)
                )
            )
        assert result.status == "success"
        assert result.integrity_check == "ok"
        assert Path(result.dump_path).exists()
        # The journal mode switch is repeated in the mode that can run it.
        assert len(journal_calls) == 2
        assert journal_calls[1] == sqlite_checks.tolerant_command(journal_calls[0][1], "PRAGMA journal_mode=DELETE;")

    @pytest.mark.asyncio
    async def test_newer_table_is_kept_as_unverifiable(self, tmp_path):
        dumper = _dumper(tmp_path)
        src = tmp_path / "src.sqlite"
        src.write_bytes(b"x")
        fake = _fake_sqlite3([], "*** in database main ***\nPage 3 is never used\n")
        with patch("app.services.db_dumper.run_command", side_effect=fake):
            result = await dumper._dump_sqlite(
                DiscoveredDatabase(container_name="app", db_type="sqlite", db_name="app.sqlite", host_path=str(src))
            )
        assert result.status == "success"
        assert result.integrity_check == "skipped"
        assert result.integrity_detail == "unverifiable"

    @pytest.mark.asyncio
    async def test_newer_schema_with_damage_is_a_failed_dump(self, tmp_path):
        dumper = _dumper(tmp_path)
        src = tmp_path / "src.sqlite"
        src.write_bytes(b"x")
        fake = _fake_sqlite3([], "*** in database main ***\nOn tree page 3 cell 1: Offset 65535 out of range\n")
        with patch("app.services.db_dumper.run_command", side_effect=fake):
            result = await dumper._dump_sqlite(
                DiscoveredDatabase(container_name="app", db_type="sqlite", db_name="app.sqlite", host_path=str(src))
            )
        assert result.status == "failed"
        assert "Offset 65535" in result.error
        assert not list(tmp_path.glob("*.sqlite3*"))


class TestWeeklyVerification:
    @pytest.mark.asyncio
    async def test_unknown_collation_is_not_a_failed_dump(self, tmp_path):
        engine = VerifyEngine(ArkiveConfig(config_dir=tmp_path))
        plex = MagicMock(returncode=1, stdout="", stderr="Error: no such collation sequence: icu_root")
        with patch("app.services.verify_engine.run_command", AsyncMock(return_value=plex)):
            check = await engine._check_sqlite_dump("/plex.sqlite3")
        assert check["status"] == "success"
        assert "not verifiable" in check["output"] and check["error"] is None

    @pytest.mark.asyncio
    async def test_newer_trigger_is_not_a_failed_dump(self, tmp_path):
        engine = VerifyEngine(ArkiveConfig(config_dir=tmp_path))
        retry = CommandResult(0, ECHO + "ok\n", "", 0.1, "")
        run, calls = _runner(CommandResult(11, "", CLI_SCHEMA_ERROR, 0.1, ""), retry)
        with patch("app.services.verify_engine.run_command", side_effect=run):
            check = await engine._check_sqlite_dump("/abs.sqlite3")
        assert check["status"] == "success" and check["output"] == "ok"
        assert len(calls) == 2


def search_db(path: Path, table: str, own: tuple[str, str] | None = None, *, damage: bool = False) -> Path:
    """A database with one full-text table; ``own`` rewrites its definition to something only the app has."""
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
    conn.executemany("INSERT INTO items (name) VALUES (?)", [(f"item {i}",) for i in range(50)])
    conn.execute(f"CREATE VIRTUAL TABLE search USING {table}")
    conn.commit()
    if own:
        conn.execute("PRAGMA writable_schema=ON")
        done = conn.execute("UPDATE sqlite_master SET sql = replace(sql, ?, ?) WHERE name = 'search'", own)
        assert done.rowcount == 1
        conn.commit()
    conn.close()
    if damage:
        damage_items_table(path)
    return path


# What SQLite 3.46 prints for a healthy database it cannot check, with a table
# that gives this message and the definition only the app's SQLite can open.
CANNOT_OPEN = {
    "unknown tokenizer: collating": ("fts4(content='items', name, tokenize=unicode61)", ("unicode61", "collating")),
    "unknown tokenizer: icu": ("fts3(name, tokenize=porter)", ("porter", "icu en_US")),
    "no such tokenizer: calibre": ("fts5(name, tokenize='unicode61')", ("unicode61", "calibre")),
    "error in tokenizer constructor": ("fts5(name, tokenize='porter ascii')", ("porter ascii", "ascii future 1")),
    'unrecognized option: "locale"': ("fts5(name, columnsize=1)", ("columnsize=1", "locale=9")),
    "unrecognized parameter: future=desc": ("fts4(name, order=desc)", ("order=desc", "future=desc")),
}
FULL_TEXT_FINDINGS = [
    "malformed inverted index for FTS4 table main.search",
    "malformed inverted index for FTS5 table main.search",
    "unable to validate the inverted index for FTS4 table main.search: SQL logic error",
]
needs_shell = pytest.mark.skipif(shutil.which("sqlite3") is None, reason="no sqlite3 binary")


class TestFullTextTables:
    """SQLite 3.44 and later also check full-text tables. Plex lost its dump to that in 0.7.7."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("message", [*CANNOT_OPEN, "unknown function: title_sort()", "no such module: vec0"])
    async def test_message_is_not_damage(self, message, tmp_path):
        table, own = CANNOT_OPEN.get(message, ("fts4(name)", None))
        path = search_db(tmp_path / "app.db", table, own)
        run, _ = _runner(CommandResult(1, "", f"Error: in prepare, {message}\n", 0.1, ""))
        check = await sqlite_checks.check_copy(str(path), run)
        assert check.status == "unverifiable" and message in check.detail

    @pytest.mark.asyncio
    @pytest.mark.parametrize("message", CANNOT_OPEN)
    async def test_damage_beside_it_fails(self, message, tmp_path):
        path = search_db(tmp_path / "app.db", *CANNOT_OPEN[message], damage=True)
        run, _ = _runner(CommandResult(1, "", f"Error: in prepare, {message}\n", 0.1, ""))
        check = await sqlite_checks.check_copy(str(path), run)
        assert check.status == "failed"
        assert re.search("out of range|malformed", check.detail)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("finding", FULL_TEXT_FINDINGS)
    async def test_index_out_of_step_is_not_damage(self, finding, tmp_path):
        path = search_db(tmp_path / "app.db", "fts4(content='items', name)")
        run, _ = _runner(CommandResult(0, finding + "\n", "", 0.1, ""))
        check = await sqlite_checks.check_copy(str(path), run)
        assert check == sqlite_checks.SqliteCheck("unverifiable", finding)

    @pytest.mark.parametrize(
        "line",
        [
            "row 1 missing from index idx_items",
            "database disk image is malformed",
            "unable to validate the inverted index for FTS5 table main.search: database disk image is malformed",
            "In RTree main.places:",
        ],
    )
    @pytest.mark.asyncio
    async def test_damage_is_never_excused(self, line, tmp_path):
        run, _ = _runner(CommandResult(0, f"{FULL_TEXT_FINDINGS[0]}\n{line}\n", "", 0.1, ""))
        check = await sqlite_checks.check_copy(str(tmp_path / "x.db"), run)
        assert check.status == "failed" and line in check.detail

    @pytest.mark.asyncio
    async def test_damage_printed_before_the_message_fails(self, tmp_path):
        run, _ = _runner(CommandResult(1, "row 1 missing from index i\n", "Error: unknown tokenizer: icu", 0.1, ""))
        assert (await sqlite_checks.check_copy(str(tmp_path / "x.db"), run)).status == "failed"

    def test_table_with_the_apps_collation_is_passed_over(self, tmp_path):
        path = search_db(tmp_path / "plex.db", *CANNOT_OPEN["unknown tokenizer: collating"])
        conn = sqlite3.connect(path)
        conn.create_collation("icu_root", lambda a, b: (a > b) - (a < b))
        conn.execute('CREATE TABLE "it\'s a\ntable" (title TEXT)')
        conn.execute('CREATE INDEX by_title ON "it\'s a\ntable" (title COLLATE icu_root)')
        conn.commit()
        conn.close()
        assert sqlite_checks.table_damage(str(path)) is None
        damage_items_table(path)
        # SQLite words the same damage in one of two ways.
        assert re.search("out of range|malformed", sqlite_checks.table_damage(str(path)))

    def test_no_verdict_when_the_time_is_up_or_the_file_is_missing(self, tmp_path):
        path = search_db(tmp_path / "app.db", "fts4(name)", damage=True)
        assert sqlite_checks.table_damage(str(path), timeout=-1) is None
        assert sqlite_checks.table_damage(str(tmp_path / "missing.db")) is None
        assert not (tmp_path / "missing.db").exists()

    # The real SQLite of the machine that runs the tests. Before 3.44 it calls
    # these databases "ok"; from 3.44 on it prints the messages above.
    @needs_shell
    @pytest.mark.asyncio
    @pytest.mark.parametrize("table, own", [*CANNOT_OPEN.values(), ("fts4(content='', name)", None)])
    async def test_real_databases_are_dumped_unless_damaged(self, table, own, tmp_path):
        dumper = _dumper(tmp_path / "dumps")

        async def dump(path):
            return await dumper._dump_sqlite(
                DiscoveredDatabase(container_name="plex", db_type="sqlite", db_name=path.name, host_path=str(path))
            )

        healthy = search_db(tmp_path / "healthy.db", table, own)
        with sqlite3.connect(healthy) as conn:
            if not own:
                conn.execute("INSERT INTO search (docid, name) SELECT id, name FROM items")
        conn.close()
        result = await dump(healthy)
        assert result.status == "success", result.error
        assert result.integrity_check in ("ok", "skipped")
        assert verify_sqlite_file(Path(result.dump_path))[0] == "passed"
        engine = VerifyEngine(ArkiveConfig(config_dir=tmp_path))
        assert (await engine._check_sqlite_dump(result.dump_path))["status"] == "success"

        damaged = search_db(tmp_path / "damaged.db", table, own, damage=True)
        result = await dump(damaged)
        assert result.status == "failed", "a damaged table must fail the dump"
        assert verify_sqlite_file(damaged)[0] == "failed"

    @needs_shell
    @pytest.mark.asyncio
    async def test_real_index_out_of_step_is_kept(self, tmp_path):
        path = search_db(tmp_path / "app.db", "fts4(content='items', name)")
        with sqlite3.connect(path) as conn:
            conn.execute("INSERT INTO search (search) VALUES ('rebuild')")
            conn.execute("UPDATE items SET name = 'renamed' WHERE id < 5")
        conn.close()
        check = await sqlite_checks.check_copy(str(path), run_command)
        assert check.status in ("ok", "unverifiable")
        assert verify_sqlite_file(path)[0] == "passed"
