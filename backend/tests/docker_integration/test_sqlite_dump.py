"""Phase 4: SQLite dump tests — real sqlite3 binary, no Docker needed."""

import os
import sqlite3

import pytest

from app.models.discovery import DiscoveredDatabase
from app.services.db_dumper import DBDumper


@pytest.mark.asyncio
class TestSQLiteDump:
    """Real SQLite dump via host sqlite3 binary."""

    async def test_sqlite_dump_success(self, tmp_config, fake_sqlite_db):
        """Real SQLite DB → dump succeeds with integrity ok."""
        dumper = DBDumper(docker_client=None, config=tmp_config)
        db = DiscoveredDatabase(
            container_name="fake-vaultwarden",
            db_type="sqlite",
            db_name="test.sqlite3",
            host_path=str(fake_sqlite_db),
        )

        result = await dumper._dump_sqlite(db)

        assert result.status == "success"
        assert result.integrity_check == "ok"
        assert result.dump_size_bytes > 0
        assert os.path.exists(result.dump_path)

        # Verify the dump is a valid SQLite DB with our data
        conn = sqlite3.connect(result.dump_path)
        rows = conn.execute("SELECT name FROM items ORDER BY id").fetchall()
        conn.close()
        assert [r[0] for r in rows] == ["alpha", "beta", "gamma"]

    async def test_sqlite_dump_no_host_path(self, tmp_config):
        """Missing host_path → status=failed."""
        dumper = DBDumper(docker_client=None, config=tmp_config)
        db = DiscoveredDatabase(
            container_name="fake-vaultwarden",
            db_type="sqlite",
            db_name="db.sqlite3",
            host_path=None,
        )

        result = await dumper._dump_sqlite(db)

        assert result.status == "failed"
        assert "host path" in (result.error or "").lower()

    async def test_sqlite_dump_invalid_path(self, tmp_config):
        """Non-existent path → status=failed."""
        dumper = DBDumper(docker_client=None, config=tmp_config)
        db = DiscoveredDatabase(
            container_name="fake-vaultwarden",
            db_type="sqlite",
            db_name="db.sqlite3",
            host_path="/tmp/nonexistent/path/db.sqlite3",
        )

        result = await dumper._dump_sqlite(db)

        assert result.status == "failed"


def _newer_schema_db(path, entry="trigger"):
    """A healthy database with one schema entry no SQLite parses: what a
    trigger written for a newer SQLite looks like to the sqlite3 in the image."""
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("CREATE TABLE audit (n INTEGER)")
    conn.execute("CREATE TRIGGER items_ai AFTER INSERT ON items BEGIN INSERT INTO audit VALUES (1); END")
    conn.executemany("INSERT INTO items (name) VALUES (?)", [("alpha",), ("beta",), ("gamma",)])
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


@pytest.mark.asyncio
class TestSchemaForNewerSqlite:
    """The real sqlite3 binary on a database whose schema it cannot parse."""

    async def test_trigger_it_cannot_parse_is_dumped_and_checked(self, tmp_config, tmp_path):
        src = _newer_schema_db(tmp_path / "absdatabase.sqlite")
        dumper = DBDumper(docker_client=None, config=tmp_config)
        db = DiscoveredDatabase(
            container_name="fake-audiobookshelf", db_type="sqlite", db_name="absdatabase.sqlite", host_path=str(src)
        )

        result = await dumper._dump_sqlite(db)

        assert result.status == "success", result.error
        assert result.integrity_check == "ok"
        # A single file in rollback-journal mode (header bytes 18 and 19), no sidecars.
        with open(result.dump_path, "rb") as f:
            assert f.read(20)[18:20] == b"\x01\x01"
        assert sorted(p.name for p in tmp_config.dump_dir.iterdir()) == [os.path.basename(result.dump_path)]
        # The rows and the trigger's own text came across unchanged.
        conn = sqlite3.connect(result.dump_path)
        conn.execute("PRAGMA writable_schema=ON")
        assert [r[0] for r in conn.execute("SELECT name FROM items ORDER BY id")] == ["alpha", "beta", "gamma"]
        trigger_sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'items_ai'").fetchone()[0]
        conn.close()
        assert "FROM THE FUTURE" in trigger_sql

        from app.services.verify_engine import VerifyEngine

        check = await VerifyEngine(tmp_config)._check_sqlite_dump(result.dump_path)
        assert check["status"] == "success" and check["output"] == "ok"

    async def test_table_it_cannot_parse_is_kept_as_unverifiable(self, tmp_config, tmp_path):
        src = _newer_schema_db(tmp_path / "app.sqlite", entry="table")
        dumper = DBDumper(docker_client=None, config=tmp_config)
        db = DiscoveredDatabase(container_name="fake-app", db_type="sqlite", db_name="app.sqlite", host_path=str(src))

        result = await dumper._dump_sqlite(db)

        assert result.status == "success", result.error
        assert result.integrity_check == "skipped"
        assert result.integrity_detail == "unverifiable"
        assert os.path.getsize(result.dump_path) == os.path.getsize(src)

        from app.services.verify_engine import VerifyEngine

        check = await VerifyEngine(tmp_config)._check_sqlite_dump(result.dump_path)
        assert check["status"] == "success" and "not verifiable" in check["output"]

    async def test_damage_next_to_a_trigger_it_cannot_parse_still_fails(self, tmp_config, tmp_path):
        src = _newer_schema_db(tmp_path / "app.sqlite")
        conn = sqlite3.connect(str(src))
        conn.execute("PRAGMA writable_schema=ON")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        root = conn.execute("SELECT rootpage FROM sqlite_master WHERE name = 'items'").fetchone()[0]
        conn.close()
        with open(src, "r+b") as f:
            f.seek((root - 1) * page_size + 8)
            f.write(b"\xff" * 8)
        dumper = DBDumper(docker_client=None, config=tmp_config)
        db = DiscoveredDatabase(container_name="fake-app", db_type="sqlite", db_name="app.sqlite", host_path=str(src))

        result = await dumper._dump_sqlite(db)

        assert result.status == "failed"
        assert "integrity check failed" in result.error
        assert list(tmp_config.dump_dir.iterdir()) == []
