"""A MariaDB server whose root account has no password for local connections.

The linuxserver image gives MYSQL_ROOT_PASSWORD to root@'%' and, in data
folders it has set up since January 2025, leaves root@localhost without one. A
client inside the container is root@localhost to the server, so the password
is refused and no password is accepted (seen on lscr.io/linuxserver/mariadb
11.8.10-r0-ls243). Arkive runs its clients inside the container: discovery, the
dumps, the accounts dump and the guided restore all met "Access denied".
"""

import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.models.discovery import DiscoveredDatabase
from app.services.db_dumper import (
    DBDumper,
    mysql_credentials_from_env,
    mysql_login_candidates,
    mysql_login_refused,
)
from app.services.discovery import MYSQL_LIST_DATABASES_SQL, DiscoveryEngine
from app.services.guided_restore import DatabaseRef, _MySQLDriver, _StepFailed
from app.services.mysql_accounts import ACCOUNTS_KIND, dump_accounts
from tests.unit.test_mysql_accounts import MYSQL_DUMP, mariadb_server

ROOT_PW = "root-pass"
APP = ("filerun", "app-pass")
ENV = [f"MYSQL_ROOT_PASSWORD={ROOT_PW}", f"MYSQL_USER={APP[0]}", f"MYSQL_PASSWORD={APP[1]}", "MYSQL_DATABASE=filerun"]

# What each kind of server lets in.
LINUXSERVER = {("root", "")}  # root@localhost has no password
OFFICIAL = {("root", ROOT_PW)}
APP_ONLY = {APP}  # root's password was changed after the container was created
NOBODY: set = set()


def _server(accepted, env=ENV, name="mdb", tags=("lscr.io/linuxserver/mariadb:latest",), answer=None, down=False):
    """A container whose MariaDB lets in the logins in ``accepted``.

    ``logins`` records ``(tool, user, password)`` per client run. ``answer``
    maps a statement to the client's output; ``down`` makes every connection
    fail the way a stopped server does.
    """
    container = MagicMock()
    container.name = name
    container.status = "running"
    container.image.tags = list(tags)
    container.labels = {}
    container.attrs = {
        "Config": {"Env": list(env), "Image": tags[0], "Labels": {}},
        "Mounts": [],
        "NetworkSettings": {"Networks": {}, "Ports": {}},
    }
    container.client.api = None
    container.logins = []

    def exec_run(cmd, demux=False, stream=False, environment=None, **kwargs):
        cmd = list(cmd)
        if cmd[1:] == ["--version"]:
            return (0, (b"11.8.10-MariaDB", None)) if cmd[0].startswith("mariadb") else (127, (None, b"not found"))
        dump_tool = cmd[0] in ("mariadb-dump", "mysqldump")
        assert dump_tool or cmd[0] == "mariadb", cmd
        user = cmd[cmd.index("-u") + 1]
        password = (environment or {}).get("MYSQL_PWD", "")
        container.logins.append((cmd[0], user, password))

        def failed(code, message):
            data = message.encode() + b"\n"
            return (code, iter([(None, data)])) if stream else (code, (None, data))

        if down:
            text = "Can't connect to local server through socket '/run/mysqld/mysqld.sock' (2)"
            return (
                failed(2, f'{cmd[0]}: Got error: 2002: "{text}" when trying to connect')
                if dump_tool
                else failed(1, f"ERROR 2002 (HY000): {text}")
            )
        if (user, password) not in accepted:
            text = f"Access denied for user '{user}'@'localhost' (using password: {'YES' if password else 'NO'})"
            return (
                failed(2, f'{cmd[0]}: Got error: 1045: "{text}" when trying to connect')
                if dump_tool
                else failed(1, f"ERROR 1045 (28000): {text}")
            )
        if dump_tool:
            return (0, iter([(MYSQL_DUMP, None)])) if stream else (0, (MYSQL_DUMP, None))
        sql = cmd[-1].removeprefix("--execute=")
        return 0, ((answer(sql) if answer else "").encode() or None, None)

    container.exec_run.side_effect = exec_run
    return container


def _dumper(container, mock_config) -> DBDumper:
    docker = MagicMock()
    docker.containers.get.side_effect = lambda name: container
    return DBDumper(docker, mock_config)


def _db(name="filerun") -> DiscoveredDatabase:
    return DiscoveredDatabase(container_name="mdb", db_type="mariadb", db_name=name)


class TestLoginCandidates:
    @pytest.mark.parametrize(
        ("env", "expected"),
        [
            (
                {"MYSQL_ROOT_PASSWORD": "r", "MYSQL_USER": "app", "MYSQL_PASSWORD": "a"},
                [("root", "r"), ("root", ""), ("app", "a")],
            ),
            ({"MARIADB_ROOT_PASSWORD": "r"}, [("root", "r"), ("root", "")]),
            ({"MARIADB_ROOT_PASSWORD": "r", "MARIADB_USER": "app"}, [("root", "r"), ("root", "")]),
            ({"MYSQL_USER": "app", "MYSQL_PASSWORD": "a"}, [("app", "a"), ("root", "")]),
            ({}, [("root", "")]),
        ],
    )
    def test_order(self, env, expected):
        assert mysql_login_candidates(env) == expected
        # What worked before is still tried first, so nothing changes for a
        # server that accepts it.
        assert expected[0] == mysql_credentials_from_env(env)

    @pytest.mark.parametrize(
        "message",
        [
            "ERROR 1045 (28000): Access denied for user 'root'@'localhost' (using password: YES)",
            "mariadb-dump: Got error: 1045: \"Access denied for user 'root'@'localhost' (using password: YES)\" "
            "when trying to connect",
            "error: 'Access denied for user 'root'@'localhost' (using password: YES)'",  # mariadb-admin: no number
            "ERROR 1698 (28000): Access denied for user 'root'@'localhost'",
            "ERROR 1045 (28000): Benutzer 'root'@'localhost' hat keine Zugriffsberechtigung (verwendetes Passwort: JA)",
        ],
    )
    def test_a_refused_login_is_recognised(self, message):
        assert mysql_login_refused(message)

    @pytest.mark.parametrize(
        "message",
        [
            "ERROR 2002 (HY000): Can't connect to local server through socket '/run/mysqld/mysqld.sock' (2)",
            "ERROR 1049 (42000): Unknown database 'filerun'",
            # Logged in, but not allowed to read that database.
            "mysqldump: Got error: 1044: \"Access denied for user 'app'@'%' to database 'wiki'\" when selecting the database",
            "",
            None,
        ],
    )
    def test_other_failures_are_not_a_refused_login(self, message):
        assert not mysql_login_refused(message)


class TestDumps:
    def test_dump_of_a_server_with_passwordless_local_root(self, mock_config):
        server = _server(LINUXSERVER)
        result = _dumper(server, mock_config)._dump_mariadb_blocking(_db())

        assert result.status == "success", result.error
        assert Path(result.dump_path).read_bytes() == MYSQL_DUMP
        assert server.logins == [("mariadb-dump", "root", ROOT_PW), ("mariadb-dump", "root", "")]
        assert not [n for n in os.listdir(mock_config.dump_dir) if n.endswith(".partial")]

    def test_the_login_that_worked_is_tried_first_next_time(self, mock_config):
        server = _server(LINUXSERVER)
        dumper = _dumper(server, mock_config)
        assert dumper._dump_mariadb_blocking(_db()).status == "success"
        server.logins.clear()

        assert dumper._dump_mariadb_blocking(_db("wiki")).status == "success"
        assert server.logins == [("mariadb-dump", "root", "")]

    def test_nothing_changes_for_a_server_that_takes_the_root_password(self, mock_config):
        server = _server(OFFICIAL, tags=("mariadb:11.4",))
        result = _dumper(server, mock_config)._dump_mariadb_blocking(_db())

        assert result.status == "success", result.error
        assert server.logins == [("mariadb-dump", "root", ROOT_PW)]

    def test_app_user_is_the_last_resort(self, mock_config):
        server = _server(APP_ONLY)
        result = _dumper(server, mock_config)._dump_mariadb_blocking(_db())

        assert result.status == "success", result.error
        assert [login[1:] for login in server.logins] == [("root", ROOT_PW), ("root", ""), APP]

    def test_when_no_login_works_the_error_is_the_first_refusal(self, mock_config):
        server = _server(NOBODY)
        result = _dumper(server, mock_config)._dump_mariadb_blocking(_db())

        assert result.status == "failed"
        assert "1045" in result.error and "using password: YES" in result.error
        assert len(server.logins) == 3
        assert os.listdir(mock_config.dump_dir) == []

    def test_a_server_that_is_down_is_asked_once(self, mock_config):
        server = _server(LINUXSERVER, down=True)
        result = _dumper(server, mock_config)._dump_mariadb_blocking(_db())

        assert result.status == "failed"
        assert "2002" in result.error
        assert server.logins == [("mariadb-dump", "root", ROOT_PW)]


class TestAccountsDump:
    def test_accounts_are_dumped_as_root_without_a_password(self, mock_config):
        server = _server(LINUXSERVER, answer=mariadb_server())
        result = _dumper(server, mock_config)._dump_mysql_accounts_blocking("mdb")

        assert (result.status, result.kind) == ("success", ACCOUNTS_KIND), result.error
        assert Path(result.dump_path).read_text() == dump_accounts(mariadb_server()).sql
        assert server.logins[0] == ("mariadb", "root", ROOT_PW)
        assert set(server.logins[1:]) == {("mariadb", "root", "")}

    def test_accounts_dump_does_not_fall_back_to_the_app_user(self, mock_config):
        """Only root sees the other accounts' password hashes."""
        server = _server(APP_ONLY, answer=mariadb_server())
        result = _dumper(server, mock_config)._dump_mysql_accounts_blocking("mdb")

        assert result.status == "failed"
        assert "using password: YES" in result.error  # the first refusal
        assert [login[1:] for login in server.logins] == [("root", ROOT_PW), ("root", "")]


class TestDiscovery:
    def _engine(self, mock_config) -> DiscoveryEngine:
        engine = DiscoveryEngine.__new__(DiscoveryEngine)
        engine.config = mock_config
        engine.profiles = []
        return engine

    def test_databases_are_listed_as_root_without_a_password(self, mock_config):
        server = _server(LINUXSERVER, answer=lambda sql: "filerun\nwiki\n" if sql == MYSQL_LIST_DATABASES_SQL else "")
        engine = self._engine(mock_config)

        found = engine._detect_mysql(server, engine._get_env_vars(server))

        assert [db.db_name for db in found] == ["filerun", "wiki"]
        assert engine.__dict__.get("_pg_warnings", {}) == {}
        assert server.logins == [("mariadb", "root", ROOT_PW), ("mariadb", "root", "")]

    def test_error_of_the_first_login_is_reported_when_none_works(self, mock_config):
        server = _server(NOBODY)
        engine = self._engine(mock_config)

        rows, error = engine._mysql_query(server, engine._get_env_vars(server), MYSQL_LIST_DATABASES_SQL)

        assert rows is None
        assert "using password: YES" in error
        assert len(server.logins) == 3

    def test_a_server_that_is_down_is_asked_once(self, mock_config):
        server = _server(LINUXSERVER, down=True)
        engine = self._engine(mock_config)

        rows, error = engine._mysql_query(server, engine._get_env_vars(server), MYSQL_LIST_DATABASES_SQL)

        assert rows is None and "2002" in error
        assert server.logins == [("mariadb", "root", ROOT_PW)]


class TestGuidedRestore:
    def _driver(self) -> _MySQLDriver:
        return _MySQLDriver(DatabaseRef(container_name="mdb", db_type="mariadb", db_name="filerun"))

    def test_preflight_keeps_the_login_that_works(self):
        server = _server(LINUXSERVER, answer=lambda sql: "1\n")
        driver = self._driver()

        detail = driver.preflight(server)

        assert detail == "mariadb connects as root"
        assert driver.exists is True
        # Every later step (safety dump aside) uses this login: no password.
        assert driver.load_command() == (["mariadb", "-u", "root"], {})
        assert server.logins == [("mariadb", "root", ROOT_PW), ("mariadb", "root", "")]

    def test_preflight_with_a_server_that_takes_the_root_password(self):
        server = _server(OFFICIAL, answer=lambda sql: "0\n", tags=("mariadb:11.4",))
        driver = self._driver()

        assert "does not exist yet" in driver.preflight(server)
        assert driver.load_command() == (["mariadb", "-u", "root"], {"MYSQL_PWD": ROOT_PW})
        assert server.logins == [("mariadb", "root", ROOT_PW)]

    def test_preflight_reports_the_first_refusal(self):
        server = _server(NOBODY)

        with pytest.raises(_StepFailed) as failure:
            self._driver().preflight(server)

        assert "cannot query mdb as root" in str(failure.value)
        assert "using password: YES" in str(failure.value)
        assert len(server.logins) == 3
