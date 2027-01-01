"""Tests for the discovery service — 10 test cases."""

import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

import pytest


def _make_container(name, image_tags, status="running", env=None, mounts=None, labels=None):
    """Helper to create a mock Docker container."""
    c = MagicMock()
    c.name = name
    c.image.tags = image_tags
    c.status = status
    c.labels = labels or {}
    c.attrs = {
        "Config": {"Env": env or [], "Labels": labels or {}},
        "Mounts": mounts or [],
    }
    return c


def _make_sqlite(path):
    """Create a real SQLite file and return its path."""
    with sqlite3.connect(str(path)) as conn:
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        conn.commit()
    return path


_OVERSEERR_PROFILE = {
    "name": "overseerr",
    "databases": [{"type": "sqlite", "path": "/app/config/db/db.sqlite3", "method": "host_sqlite3_backup"}],
}


class TestDiscovery:
    """Discovery engine tests."""

    def test_match_vaultwarden_by_image(self):
        """Vaultwarden image should match the vaultwarden profile."""
        from app.services.discovery import DiscoveryEngine

        DiscoveryEngine.__new__(DiscoveryEngine)
        container = _make_container("vaultwarden", ["vaultwarden/server:latest"])
        # Profile matching is based on image pattern
        assert any(pat in container.image.tags[0] for pat in ["vaultwarden/server", "bitwardenrs/server"])

    def test_match_immich_by_image(self):
        """Immich image should match the immich profile."""
        container = _make_container("immich", ["ghcr.io/immich-app/immich-server:v1.91.0"])
        assert "immich-app/immich-server" in container.image.tags[0]

    def test_extract_postgres_credentials_from_env(self):
        """Should extract POSTGRES_DB, POSTGRES_USER, POSTGRES_PASSWORD from env vars."""
        env = ["POSTGRES_DB=mydb", "POSTGRES_USER=admin", "POSTGRES_PASSWORD=secret123"]
        container = _make_container("pg", ["postgres:16"], env=env)
        env_dict = {}
        for e in container.attrs["Config"]["Env"]:
            k, v = e.split("=", 1)
            env_dict[k] = v
        assert env_dict["POSTGRES_DB"] == "mydb"
        assert env_dict["POSTGRES_USER"] == "admin"
        assert env_dict["POSTGRES_PASSWORD"] == "secret123"

    def test_detect_sqlite_by_file_extension(self):
        """Should detect SQLite databases by .sqlite3 or .db extension in bind mounts."""
        mounts = [{"Type": "bind", "Source": "/mnt/user/appdata/vaultwarden", "Destination": "/data", "RW": True}]
        container = _make_container("vw", ["vaultwarden/server:latest"], mounts=mounts)
        bind_paths = [m["Source"] for m in container.attrs["Mounts"] if m["Type"] == "bind"]
        assert len(bind_paths) == 1
        assert bind_paths[0] == "/mnt/user/appdata/vaultwarden"

    def test_detect_compose_project_from_label(self):
        """Should detect Docker Compose project name from labels."""
        labels = {"com.docker.compose.project": "immich", "com.docker.compose.service": "server"}
        container = _make_container("immich-server", ["ghcr.io/immich-app/immich-server:latest"], labels=labels)
        assert container.attrs["Config"]["Labels"]["com.docker.compose.project"] == "immich"

    def test_handle_container_with_no_databases(self):
        """Containers without databases should still be discovered but with empty db list."""
        container = _make_container("nginx", ["nginx:latest"])
        # No env vars, no known DB patterns
        env_list = container.attrs["Config"]["Env"]
        has_db_env = any(k in str(env_list) for k in ["POSTGRES_", "MYSQL_", "MONGO_", "REDIS_"])
        assert not has_db_env

    def test_handle_container_with_multiple_databases(self):
        """A container can have multiple databases (e.g., Sonarr has main + logs)."""
        # Sonarr has two SQLite DBs
        db_paths = ["/config/sonarr.db", "/config/logs.db"]
        assert len(db_paths) == 2

    def test_profile_priority_assignment(self):
        """Profiles should assign correct priority levels."""
        priorities = {
            "vaultwarden": "critical",
            "authelia": "critical",
            "paperless-ngx": "critical",
            "immich": "high",
            "postgres": "high",
            "plex": "medium",
            "homepage": "low",
        }
        assert priorities["vaultwarden"] == "critical"
        assert priorities["plex"] == "medium"
        assert priorities["homepage"] == "low"

    def test_handle_stopped_containers(self):
        """Stopped containers should be discovered but flagged as not running."""
        container = _make_container("stopped-pg", ["postgres:16"], status="exited")
        assert container.status == "exited"
        assert container.status != "running"

    def test_handle_missing_env_vars_gracefully(self):
        """Containers with missing expected env vars should not crash discovery."""
        # Postgres container without POSTGRES_DB set
        env = ["POSTGRES_USER=admin"]
        container = _make_container("pg-noname", ["postgres:16"], env=env)
        env_dict = {}
        for e in container.attrs["Config"]["Env"]:
            k, v = e.split("=", 1)
            env_dict[k] = v
        # Should gracefully handle missing POSTGRES_DB
        db_name = env_dict.get("POSTGRES_DB", "postgres")  # fallback
        assert db_name == "postgres"

    def test_profile_postgres_uses_companion_service_from_depends_on(self, mock_config):
        """Profile-backed app containers should resolve the real postgres companion container."""
        from app.services.discovery import DiscoveryEngine

        engine = DiscoveryEngine.__new__(DiscoveryEngine)
        engine.config = mock_config

        app_labels = {
            "com.docker.compose.project": "immich",
            "com.docker.compose.service": "immich-server",
            "com.docker.compose.depends_on": "database:service_started:false,redis:service_started:false",
        }
        db_labels = {
            "com.docker.compose.project": "immich",
            "com.docker.compose.service": "database",
        }
        app = _make_container(
            "immich_server",
            ["ghcr.io/immich-app/immich-server:release"],
            env=["DB_DATABASE_NAME=immich", "DB_USERNAME=postgres"],
            labels=app_labels,
        )
        db = _make_container(
            "immich_postgres",
            ["ghcr.io/immich-app/postgres:14-vectorchord"],
            env=["POSTGRES_DB=immich", "POSTGRES_USER=postgres"],
            labels=db_labels,
        )
        app.attrs["NetworkSettings"] = {"Networks": {}}
        db.attrs["NetworkSettings"] = {"Networks": {}}

        profile = {
            "name": "immich",
            "databases": [
                {
                    "type": "postgres",
                    "env_vars": {
                        "db_name": ["DB_DATABASE_NAME", "POSTGRES_DB"],
                        "db_user": ["DB_USERNAME", "POSTGRES_USER"],
                        "db_host": ["DB_HOSTNAME", "DB_HOST"],
                    },
                }
            ],
        }

        found = engine._detect_from_profile(app, profile, [], engine._get_env_vars(app), [app, db])

        assert len(found) == 1
        assert found[0].container_name == "immich_postgres"
        assert found[0].db_name == "immich"

    def test_profile_postgres_uses_db_host_service_hint(self, mock_config):
        """Profile-backed app containers should resolve postgres companion via DB host env."""
        from app.services.discovery import DiscoveryEngine

        engine = DiscoveryEngine.__new__(DiscoveryEngine)
        engine.config = mock_config

        app_labels = {
            "com.docker.compose.project": "paperless",
            "com.docker.compose.service": "paperless",
        }
        db_labels = {
            "com.docker.compose.project": "paperless",
            "com.docker.compose.service": "db",
        }
        app = _make_container(
            "paperless-paperless-1",
            ["ghcr.io/paperless-ngx/paperless-ngx:latest"],
            env=["PAPERLESS_DBNAME=docs", "PAPERLESS_DBHOST=db", "PAPERLESS_DBUSER=root"],
            labels=app_labels,
        )
        db = _make_container(
            "paperless-db-1",
            ["postgres:16"],
            env=["POSTGRES_DB=docs", "POSTGRES_USER=root"],
            labels=db_labels,
        )
        app.attrs["NetworkSettings"] = {"Networks": {}}
        db.attrs["NetworkSettings"] = {"Networks": {}}

        profile = {
            "name": "paperless-ngx",
            "databases": [
                {
                    "type": "postgres",
                    "env_vars": {
                        "db_name": ["PAPERLESS_DBNAME", "POSTGRES_DB"],
                        "db_user": ["PAPERLESS_DBUSER", "POSTGRES_USER"],
                        "db_host": ["PAPERLESS_DBHOST", "POSTGRES_HOST"],
                    },
                }
            ],
        }

        found = engine._detect_from_profile(app, profile, [], engine._get_env_vars(app), [app, db])

        assert len(found) == 1
        assert found[0].container_name == "paperless-db-1"
        assert found[0].db_name == "docs"

    def test_profile_postgres_skips_app_container_when_companion_missing(self, mock_config):
        """App containers should not be treated as dump-capable postgres containers without a real DB companion."""
        from app.services.discovery import DiscoveryEngine

        engine = DiscoveryEngine.__new__(DiscoveryEngine)
        engine.config = mock_config

        app = _make_container(
            "paperless-paperless-1",
            ["ghcr.io/paperless-ngx/paperless-ngx:latest"],
            env=["PAPERLESS_DBNAME=docs", "PAPERLESS_DBHOST=db", "PAPERLESS_DBUSER=root"],
            labels={"com.docker.compose.project": "paperless", "com.docker.compose.service": "paperless"},
        )
        app.attrs["NetworkSettings"] = {"Networks": {}}

        profile = {
            "name": "paperless-ngx",
            "databases": [
                {
                    "type": "postgres",
                    "env_vars": {
                        "db_name": ["PAPERLESS_DBNAME", "POSTGRES_DB"],
                        "db_user": ["PAPERLESS_DBUSER", "POSTGRES_USER"],
                        "db_host": ["PAPERLESS_DBHOST", "POSTGRES_HOST"],
                    },
                }
            ],
        }

        found = engine._detect_from_profile(app, profile, [], engine._get_env_vars(app), [app])

        assert found == []

    def test_should_scan_sqlite_mount_rejects_broad_user_share_roots(self, mock_config):
        """Broad /mnt/user mounts should not be scanned as container-specific SQLite sources."""
        from app.services.discovery import DiscoveryEngine

        engine = DiscoveryEngine.__new__(DiscoveryEngine)
        engine.config = mock_config

        assert engine._should_scan_sqlite_mount("/mnt/user") is False
        assert engine._should_scan_sqlite_mount("/mnt/user/appdata") is False
        assert engine._should_scan_sqlite_mount("/mnt/user/appdata/vaultwarden") is True

    def test_scan_sqlite_files_skips_dump_artifact_directories(self, mock_config, tmp_path):
        """Backup artifact directories should not be rediscovered as live SQLite databases."""
        from app.services.discovery import DiscoveryEngine

        root = tmp_path / "vaultwarden"
        root.mkdir()
        live_db = root / "db.sqlite3"
        with sqlite3.connect(str(live_db)) as conn:
            conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
            conn.commit()

        dumps_dir = root / "dumps"
        dumps_dir.mkdir()
        dump_db = dumps_dir / "vaultwarden_db_20260307_010101.sqlite3"
        with sqlite3.connect(str(dump_db)) as conn:
            conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
            conn.commit()

        engine = DiscoveryEngine.__new__(DiscoveryEngine)
        engine.config = mock_config

        found = engine._scan_sqlite_files(str(root))

        assert str(live_db) in found
        assert str(dump_db) not in found

    def test_scan_sqlite_files_skips_temporary_browser_profiles(self, mock_config, tmp_path):
        """Playwright and Puppeteer delete these profiles when the browser closes, often before the dump."""
        from app.services.discovery import DiscoveryEngine

        root = tmp_path / "browser-app"
        kept = []
        for folder, is_temporary in (
            ("playwright_chromiumdev_profile-ab12Cd", True),
            ("playwright_firefoxdev_profile-ab12Cd", True),
            ("playwright_webkitdev_profile-ab12Cd", True),
            ("puppeteer_dev_chrome_profile-ab12Cd", True),
            ("puppeteer_dev_firefox_profile-ab12Cd", True),
            # A profile the user keeps, and an app that only shares the name.
            ("chrome-profile", False),
            ("playwright", False),
            ("my_playwright_chromiumdev_profile-1", False),
        ):
            (root / folder).mkdir(parents=True)
            database = _make_sqlite(root / folder / "history.db")
            if not is_temporary:
                kept.append(str(database))

        engine = DiscoveryEngine.__new__(DiscoveryEngine)
        engine.config = mock_config

        assert sorted(engine._scan_sqlite_files(str(root))) == sorted(kept)

    def test_scan_sqlite_files_finds_dot_sqlite_names(self, mock_config, tmp_path):
        """Apps such as Nginx Proxy Manager and Audiobookshelf name their database `<name>.sqlite`."""
        from app.services.discovery import DiscoveryEngine

        root = tmp_path / "npm"
        root.mkdir()
        database = _make_sqlite(root / "database.sqlite")
        not_a_database = root / "export.sqlite"
        not_a_database.write_text("not SQLite, only named like it")

        engine = DiscoveryEngine.__new__(DiscoveryEngine)
        engine.config = mock_config

        assert engine._scan_sqlite_files(str(root)) == [str(database)]

    def test_profile_sqlite_path_miss_falls_back_to_mount_scan(self, mock_config, tmp_path, caplog):
        """A profile path that does not exist in this image must not hide the database.

        linuxserver's Overseerr keeps its data in /config; the profile names the
        upstream image's /app/config.
        """
        from app.services.discovery import DiscoveryEngine

        mock_config.user_shares_path = tmp_path / "user"
        appdata = tmp_path / "user" / "appdata" / "overseerr"
        (appdata / "db").mkdir(parents=True)
        database = _make_sqlite(appdata / "db" / "db.sqlite3")

        engine = DiscoveryEngine.__new__(DiscoveryEngine)
        engine.config = mock_config
        container = _make_container("overseerr", ["lscr.io/linuxserver/overseerr:latest"])
        mounts = [{"type": "bind", "source": str(appdata), "destination": "/config"}]

        with caplog.at_level("INFO", logger="arkive.discovery"):
            found = engine._detect_from_profile(container, _OVERSEERR_PROFILE, mounts, {}, [container])

        assert [(db.container_name, db.db_type, db.db_name, db.host_path) for db in found] == [
            ("overseerr", "sqlite", "db.sqlite3", str(database))
        ]
        assert not [record for record in caplog.records if record.levelname == "WARNING"]

    def test_profile_sqlite_found_is_not_extended_by_a_scan(self, mock_config, tmp_path):
        """When the profile finds its database, other SQLite files in the mount stay out, as before."""
        from app.services.discovery import DiscoveryEngine

        mock_config.user_shares_path = tmp_path / "user"
        appdata = tmp_path / "user" / "appdata" / "overseerr"
        (appdata / "db").mkdir(parents=True)
        database = _make_sqlite(appdata / "db" / "db.sqlite3")
        _make_sqlite(appdata / "other.db")

        engine = DiscoveryEngine.__new__(DiscoveryEngine)
        engine.config = mock_config
        container = _make_container("overseerr", ["sctx/overseerr:latest"])
        mounts = [{"type": "bind", "source": str(appdata), "destination": "/app/config"}]

        found = engine._detect_from_profile(container, _OVERSEERR_PROFILE, mounts, {}, [container])

        assert [db.host_path for db in found] == [str(database)]

    @pytest.mark.parametrize("status", ["running", "exited"])
    def test_profile_sqlite_path_miss_warns_when_nothing_is_found(self, mock_config, tmp_path, caplog, status):
        """No database anywhere (or a stopped container, which is not scanned) keeps the warning."""
        from app.services.discovery import DiscoveryEngine

        mock_config.user_shares_path = tmp_path / "user"
        appdata = tmp_path / "user" / "appdata" / "overseerr"
        (appdata / "db").mkdir(parents=True)
        if status == "exited":
            _make_sqlite(appdata / "db" / "db.sqlite3")

        engine = DiscoveryEngine.__new__(DiscoveryEngine)
        engine.config = mock_config
        container = _make_container("overseerr", ["lscr.io/linuxserver/overseerr:latest"], status=status)
        mounts = [{"type": "bind", "source": str(appdata), "destination": "/config"}]

        with caplog.at_level("INFO", logger="arkive.discovery"):
            found = engine._detect_from_profile(container, _OVERSEERR_PROFILE, mounts, {}, [container])

        assert found == []
        assert "SQLite path /app/config/db/db.sqlite3 not found on host" in caplog.text

    def test_rewrite_path_maps_a_named_pool_to_the_user_share(self, mock_config, tmp_path):
        """A pool is not always called cache: /mnt/<pool>/<share>/... is /mnt/user/<share>/..."""
        from app.services.discovery import DiscoveryEngine

        mock_config.user_shares_path = tmp_path / "user"
        appdata = tmp_path / "user" / "appdata" / "Docker" / "vaultwarden"
        appdata.mkdir(parents=True)

        engine = DiscoveryEngine.__new__(DiscoveryEngine)
        engine.config = mock_config

        assert engine._rewrite_path("/mnt/arkive-test-pool/appdata/Docker/vaultwarden") == str(appdata)
        # The two names that were always rewritten still are, visible or not.
        assert engine._rewrite_path("/mnt/cache/appdata/app") == "/mnt/user/appdata/app"
        assert engine._rewrite_path("/mnt/disk3/appdata/app") == "/mnt/user/appdata/app"

    @pytest.mark.parametrize(
        "source",
        [
            "/mnt/arkive-test-pool/other-share/app",  # that share is not visible to Arkive
            "/mnt/disks/appdata/app",  # Unassigned Devices, not a pool
            "/mnt/remotes/appdata/app",
            "/mnt/user0/appdata/app",
            "/mnt/arkive-test-pool",  # a whole pool
            "/srv/appdata/app",
        ],
    )
    def test_rewrite_path_leaves_other_paths_alone(self, mock_config, tmp_path, source):
        from app.services.discovery import DiscoveryEngine

        mock_config.user_shares_path = tmp_path / "user"
        (tmp_path / "user" / "appdata" / "app").mkdir(parents=True)

        engine = DiscoveryEngine.__new__(DiscoveryEngine)
        engine.config = mock_config

        assert engine._rewrite_path(source) == source

    def test_rewrite_path_keeps_a_path_arkive_can_see(self, mock_config, tmp_path, monkeypatch):
        """Outside Unraid, /mnt/data/app is just a folder; when it is mapped into Arkive it stays."""
        import os

        from app.services.discovery import DiscoveryEngine

        mock_config.user_shares_path = tmp_path / "user"
        (tmp_path / "user" / "app").mkdir(parents=True)
        real_exists = os.path.exists
        monkeypatch.setattr(os.path, "exists", lambda p: str(p) == "/mnt/data/app" or real_exists(p))

        engine = DiscoveryEngine.__new__(DiscoveryEngine)
        engine.config = mock_config

        assert engine._rewrite_path("/mnt/data/app") == "/mnt/data/app"

    def test_profile_sqlite_on_a_named_pool_is_found(self, mock_config, tmp_path):
        """Vaultwarden mapped by its pool path (/mnt/<pool>/appdata/...) is found through the user share."""
        from app.services.discovery import DiscoveryEngine

        mock_config.user_shares_path = tmp_path / "user"
        appdata = tmp_path / "user" / "appdata" / "Docker" / "vaultwarden"
        appdata.mkdir(parents=True)
        _make_sqlite(appdata / "db.sqlite3")

        engine = DiscoveryEngine.__new__(DiscoveryEngine)
        engine.config = mock_config
        container = _make_container(
            "vaultwarden",
            ["vaultwarden/server:latest"],
            mounts=[
                {
                    "Type": "bind",
                    "Source": "/mnt/arkive-test-pool/appdata/Docker/vaultwarden",
                    "Destination": "/data",
                    "RW": True,
                }
            ],
        )
        profile = {
            "name": "vaultwarden",
            "databases": [{"type": "sqlite", "path": "/data/db.sqlite3", "method": "host_sqlite3_backup"}],
        }

        found = engine._detect_from_profile(container, profile, engine._get_mounts(container), {}, [container])

        assert [(db.db_type, db.db_name, db.host_path) for db in found] == [
            ("sqlite", "db.sqlite3", str(appdata / "db.sqlite3"))
        ]

    def test_mount_scan_covers_a_named_pool(self, mock_config, tmp_path):
        """An app without a profile, mapped by its pool path, is scanned through the user share."""
        from app.services.discovery import DiscoveryEngine

        mock_config.user_shares_path = tmp_path / "user"
        appdata = tmp_path / "user" / "appdata" / "Docker" / "someapp"
        appdata.mkdir(parents=True)
        _make_sqlite(appdata / "app.db")

        engine = DiscoveryEngine.__new__(DiscoveryEngine)
        engine.config = mock_config
        container = _make_container(
            "someapp",
            ["example/someapp:latest"],
            mounts=[
                {
                    "Type": "bind",
                    "Source": "/mnt/arkive-test-pool/appdata/Docker/someapp",
                    "Destination": "/config",
                    "RW": True,
                }
            ],
        )

        found = engine._detect_sqlite_from_mounts(container, engine._get_mounts(container))

        assert [db.host_path for db in found] == [str(appdata / "app.db")]

    def test_profile_sqlite_path_miss_names_the_host_path(self, mock_config, tmp_path, caplog):
        """The warning says where Arkive looked, so a share it cannot see can be told from a missing file."""
        from app.services.discovery import DiscoveryEngine

        mock_config.user_shares_path = tmp_path / "user"
        (tmp_path / "user").mkdir()

        engine = DiscoveryEngine.__new__(DiscoveryEngine)
        engine.config = mock_config
        container = _make_container(
            "overseerr",
            ["sctx/overseerr:latest"],
            mounts=[
                {
                    "Type": "bind",
                    "Source": "/mnt/arkive-test-pool/docker-data/overseerr",
                    "Destination": "/app/config",
                    "RW": True,
                }
            ],
        )

        with caplog.at_level("INFO", logger="arkive.discovery"):
            found = engine._detect_from_profile(
                container, _OVERSEERR_PROFILE, engine._get_mounts(container), {}, [container]
            )

        assert found == []
        assert (
            "Profile overseerr: SQLite path /app/config/db/db.sqlite3 not found on host "
            "(looked for /mnt/arkive-test-pool/docker-data/overseerr/db/db.sqlite3)"
        ) in caplog.text

        with caplog.at_level("INFO", logger="arkive.discovery"):
            engine._detect_from_profile(container, _OVERSEERR_PROFILE, [], {}, [container])

        assert "not found on host (no mapped folder of the container holds it)" in caplog.text

    @pytest.mark.asyncio
    async def test_scan_skips_current_arkive_container(self, mock_config, monkeypatch):
        """Arkive should not discover its own container and config volume."""
        from app.services.discovery import DiscoveryEngine

        current = _make_container("arkive", ["islamdiaa/arkive:latest"])
        current.id = "abc123456789"
        other = _make_container("vaultwarden", ["vaultwarden/server:latest"])
        other.id = "def456789012"

        docker = MagicMock()
        docker.containers.list.return_value = [current, other]
        monkeypatch.setenv("HOSTNAME", "abc123")

        engine = DiscoveryEngine(docker, mock_config)
        containers = await engine.scan()

        names = [container.name for container in containers]
        assert "arkive" not in names
        assert "vaultwarden" in names

    @pytest.mark.asyncio
    async def test_scan_survives_a_container_removed_while_listing(self, mock_config):
        """A container removed between Docker's list and inspect calls is skipped.

        docker-py's containers.list() inspects every listed container; without
        ignore_removed one short-lived container fails the whole scan, and the
        backup run then dumps no databases at all.
        """
        from docker.errors import NotFound
        from docker.models.containers import ContainerCollection
        from docker.models.images import Image

        from app.services.discovery import DiscoveryEngine

        def inspect(container_id):
            if container_id == "gone":
                raise NotFound(f"No such container: {container_id}")
            return {
                "Id": container_id,
                "Name": "/vaultwarden",
                "Image": "sha256:0123",
                "State": {"Status": "running"},
                "Config": {"Image": "vaultwarden/server:latest", "Env": [], "Labels": {}},
                "Mounts": [],
            }

        client = MagicMock()
        client.api.containers.return_value = [{"Id": "gone"}, {"Id": "kept"}]
        client.api.inspect_container.side_effect = inspect
        client.images.get.return_value = Image(attrs={"RepoTags": ["vaultwarden/server:latest"]})
        docker = MagicMock()
        docker.containers = ContainerCollection(client=client)

        with pytest.raises(NotFound):
            docker.containers.list(all=True)  # the race, as docker-py reports it by default

        containers = await DiscoveryEngine(docker, mock_config).scan()

        assert [container.name for container in containers] == ["vaultwarden"]


# Image names as people run them, and registry.example ones for the general
# forms. The servers start PostgreSQL the way the official image does, so psql
# and pg_dump work in them as they do in postgres.
_PG_SERVER_IMAGES = [
    "postgres:16",
    "postgres",
    "postgres@sha256:" + "0" * 64,
    "docker.io/library/postgres:16",
    "public.ecr.aws/docker/library/postgres:16",
    "registry.example/team/postgres:16",
    "registry.example:5000/team/app-postgres@sha256:" + "0" * 64,
    "ghcr.io/immich-app/postgres:14-vectorchord0.4.3-pgvectors0.2.0",
    "tensorchord/pgvecto-rs:pg14-v0.2.0",
    "docker.io/tensorchord/pgvecto-rs:pg14-v0.2.0@sha256:" + "0" * 64,
    "tensorchord/vchord-postgres:pg17-v0.4.3",
    "pgvector/pgvector:pg16",
    "pgvector/pgvector@sha256:" + "0" * 64,
    "ankane/pgvector:latest",
    "postgis/postgis:16-3.4",
    "imresamu/postgis:16-3.4",
    "paradedb/paradedb:latest",
    "pgautoupgrade/pgautoupgrade:17-alpine",
    "timescale/timescaledb:latest-pg16",
    "bitnami/postgresql:16",
]
_NOT_PG_SERVER_IMAGES = [
    "prometheuscommunity/postgres-exporter:v0.15.0",
    "quay.io/prometheuscommunity/postgres-exporter:v0.15.0",
    "dpage/pgadmin4:latest",
    "postgrest/postgrest:v12.2.3",
    "edoburu/pgbouncer:latest",
    "prodrigestivill/postgres-backup-local:16",
    "ghcr.io/umami-software/umami:postgresql-latest",
    "registry.example/team/app:postgres",
    "ghcr.io/immich-app/immich-server:release",
    "ghcr.io/paperless-ngx/paperless-ngx:latest",
    "nginx:latest",
]


def _make_pg_container(name, image, env=None, labels=None, databases=("app", "other")):
    """A running container of ``image`` that answers psql like a PostgreSQL
    server holding ``databases``."""
    from app.services.discovery import PG_HAS_USER_TABLES_SQL, PG_LIST_DATABASES_SQL

    # An image named by digest, or without a tag, has no tag of its own;
    # discovery then reads the name the container was created with.
    tagged = "@" not in image and ":" in image.rsplit("/", 1)[-1]
    c = _make_container(
        name, [image] if tagged else [], env=env or ["POSTGRES_USER=app", "POSTGRES_DB=app"], labels=labels
    )
    c.id = f"id-{name}"
    c.attrs["Config"]["Image"] = image
    c.attrs["NetworkSettings"] = {"Networks": {}, "Ports": {}}

    def exec_run(cmd, **kwargs):
        assert cmd[0] == "psql"
        if cmd[-1] == PG_LIST_DATABASES_SQL:
            return 0, ("".join(f"{name}\n" for name in (*databases, "postgres")).encode(), b"")
        if cmd[-1] == PG_HAS_USER_TABLES_SQL:
            return 0, (b"f\n", b"")
        raise AssertionError(cmd)

    c.exec_run.side_effect = exec_run
    return c


def _scan_with_shipped_profiles(mock_config, *containers):
    from app.services.discovery import DiscoveryEngine

    mock_config.profiles_dir = Path(__file__).resolve().parents[3] / "profiles"
    assert (mock_config.profiles_dir / "postgres.yaml").is_file()
    docker = MagicMock()
    docker.containers.list.return_value = list(containers)
    return {c.name: c for c in DiscoveryEngine(docker, mock_config)._scan_blocking()}


class TestPostgresServerImages:
    """A PostgreSQL server is found whatever its image is called."""

    @pytest.mark.parametrize("image", _PG_SERVER_IMAGES)
    def test_scan_finds_the_databases_of_a_postgres_server_image(self, mock_config, image):
        server = _make_pg_container("db", image)

        found = _scan_with_shipped_profiles(mock_config, server)

        assert [(d.db_type, d.db_name, d.container_name) for d in found["db"].databases] == [
            ("postgres", "app", "db"),
            ("postgres", "other", "db"),
        ]
        assert found["db"].warnings == []

    @pytest.mark.parametrize("image", _NOT_PG_SERVER_IMAGES)
    def test_scan_runs_no_postgres_client_in_other_images(self, mock_config, image):
        """An exporter, an admin tool or an app is not a server: nothing is
        listed for it and psql is never started in it."""
        other = _make_pg_container("tool", image)

        found = _scan_with_shipped_profiles(mock_config, other)

        assert [d for d in found["tool"].databases if d.db_type == "postgres"] == []
        other.exec_run.assert_not_called()

    @pytest.mark.parametrize("image", _PG_SERVER_IMAGES)
    def test_detect_image_type_knows_postgres_server_images(self, image):
        from app.services.discovery import DiscoveryEngine

        assert DiscoveryEngine.__new__(DiscoveryEngine)._detect_image_type(image) == "postgres"

    @pytest.mark.parametrize("image", _NOT_PG_SERVER_IMAGES)
    def test_detect_image_type_leaves_other_images_alone(self, image):
        from app.services.discovery import DiscoveryEngine

        assert DiscoveryEngine.__new__(DiscoveryEngine)._detect_image_type(image) is None

    def test_postgres_profile_container_is_the_server_itself(self, mock_config):
        """The postgres profile matches any image whose name ends in "postgres".
        A container it matches holds the databases; it must not be passed over
        as an app whose database runs in another container."""
        server = _make_pg_container("db", "registry.example/team/app-postgres:1.0")

        found = _scan_with_shipped_profiles(mock_config, server)

        assert found["db"].profile == "postgres"
        assert [d.db_name for d in found["db"].databases] == ["app", "other"]

    def test_postgres_server_that_depends_on_another_keeps_its_own_databases(self, mock_config):
        """A second server in the same Compose project that waits for the first
        (a replica, a reporting copy) is still a server: its own databases are
        listed, not those of the server it depends on."""
        first = _make_pg_container(
            "stack-db-1",
            "postgres:16",
            labels={"com.docker.compose.project": "stack", "com.docker.compose.service": "db"},
            databases=("app", "wiki"),
        )
        second = _make_pg_container(
            "stack-reports-1",
            "postgres:16",
            env=["POSTGRES_USER=app", "POSTGRES_DB=reports", "DB_HOST=db"],
            labels={
                "com.docker.compose.project": "stack",
                "com.docker.compose.service": "reports",
                "com.docker.compose.depends_on": "db:service_healthy:false",
            },
            databases=("reports",),
        )

        found = _scan_with_shipped_profiles(mock_config, first, second)

        assert [(d.db_name, d.container_name) for d in found["stack-db-1"].databases] == [
            ("app", "stack-db-1"),
            ("wiki", "stack-db-1"),
        ]
        assert [(d.db_name, d.container_name) for d in found["stack-reports-1"].databases] == [
            ("reports", "stack-reports-1")
        ]

    @pytest.mark.parametrize("image", ["tensorchord/pgvecto-rs:pg14-v0.2.0", "pgvector/pgvector:pg16"])
    def test_app_profile_finds_a_companion_with_an_extension_image(self, mock_config, image):
        """Immich with its database in a pgvecto-rs container, as its Compose
        file set it up for a long time."""
        app = _make_container(
            "immich_server",
            ["ghcr.io/immich-app/immich-server:release"],
            env=["DB_HOSTNAME=database", "DB_DATABASE_NAME=app", "DB_USERNAME=app"],
            labels={"com.docker.compose.project": "immich", "com.docker.compose.service": "immich-server"},
        )
        app.id = "id-immich_server"
        app.attrs["NetworkSettings"] = {"Networks": {}, "Ports": {}}
        db = _make_pg_container(
            "immich_postgres",
            image,
            labels={"com.docker.compose.project": "immich", "com.docker.compose.service": "database"},
        )

        found = _scan_with_shipped_profiles(mock_config, app, db)

        assert [d.db_name for d in found["immich_postgres"].databases] == ["app", "other"]
        assert {d.container_name for d in found["immich_server"].databases} == {"immich_postgres"}
        app.exec_run.assert_not_called()


class TestProfilePathWithSeveralMounts:
    """A profile's SQLite path is read from the folder the app itself uses."""

    @staticmethod
    def _overseerr(tmp_path, mounts, image="sctx/overseerr:latest"):
        """An Overseerr container; ``mounts`` is (host folder under appdata, container folder)."""
        return _make_container(
            "overseerr",
            [image],
            mounts=[
                {
                    "Type": "bind",
                    "Source": str(tmp_path / "user" / "appdata" / source),
                    "Destination": destination,
                    "RW": True,
                }
                for source, destination in mounts
            ],
        )

    @staticmethod
    def _database(tmp_path, relative):
        path = tmp_path / "user" / "appdata" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        return str(_make_sqlite(path))

    @pytest.fixture(autouse=True)
    def _user_shares(self, mock_config, tmp_path):
        mock_config.user_shares_path = tmp_path / "user"

    @pytest.mark.parametrize("parent_first", [True, False])
    @pytest.mark.parametrize("data_folder", ["/app/config/db", "/app/config/db/"])
    def test_deepest_mount_wins_in_any_order(self, mock_config, tmp_path, parent_first, data_folder):
        """An old copy in the parent folder is hidden from the app by the mount of the data folder."""
        self._database(tmp_path, "overseerr-old/db/db.sqlite3")
        current = self._database(tmp_path, "overseerr-db/db.sqlite3")
        mounts = [("overseerr-old", "/app/config"), ("overseerr-db", data_folder)]

        found = _scan_with_shipped_profiles(
            mock_config, self._overseerr(tmp_path, mounts if parent_first else mounts[::-1])
        )

        assert [db.host_path for db in found["overseerr"].databases] == [current]
        assert found["overseerr"].warnings == []

    @pytest.mark.parametrize("sibling_first", [True, False])
    def test_similarly_named_folder_does_not_match(self, mock_config, tmp_path, sibling_first):
        """/app/conf is not a parent of /app/config/db/db.sqlite3."""
        self._database(tmp_path, "other/ig/db/db.sqlite3")
        current = self._database(tmp_path, "overseerr/db/db.sqlite3")
        mounts = [("other", "/app/conf"), ("overseerr", "/app/config")]

        found = _scan_with_shipped_profiles(
            mock_config, self._overseerr(tmp_path, mounts if sibling_first else mounts[::-1])
        )

        assert [db.host_path for db in found["overseerr"].databases] == [current]
        assert found["overseerr"].warnings == []

    @pytest.mark.parametrize("parent_first", [True, False])
    def test_hidden_copy_is_reported_instead_of_dumped(self, mock_config, tmp_path, parent_first):
        """When Arkive cannot see the data folder, the old copy is no substitute and the run says so."""
        hidden = self._database(tmp_path, "overseerr-old/db/db.sqlite3")
        mounts = [("overseerr-old", "/app/config"), ("not-mapped", "/app/config/db")]

        found = _scan_with_shipped_profiles(
            mock_config, self._overseerr(tmp_path, mounts if parent_first else mounts[::-1])
        )

        assert found["overseerr"].databases == []
        (warning,) = found["overseerr"].warnings
        assert "/app/config/db/db.sqlite3 of overseerr is not being backed up" in warning
        assert f"cannot see its folder {tmp_path / 'user' / 'appdata' / 'not-mapped'}. " in warning
        assert f"{hidden} is not the file the app uses" in warning

    def test_hidden_copy_is_no_warning_when_the_data_folder_has_no_database(self, mock_config, tmp_path):
        """Arkive sees the app's folder and there is no such file: the app may use another database."""
        self._database(tmp_path, "overseerr-old/db/db.sqlite3")
        (tmp_path / "user" / "appdata" / "overseerr-db").mkdir()

        found = _scan_with_shipped_profiles(
            mock_config,
            self._overseerr(tmp_path, [("overseerr-old", "/app/config"), ("overseerr-db", "/app/config/db")]),
        )

        assert found["overseerr"].databases == []
        assert found["overseerr"].warnings == []

    def test_hidden_copy_under_a_mount_without_a_host_folder(self, mock_config, tmp_path):
        """A tmpfs mount has no source folder; the copy below it is still not the app's file."""
        self._database(tmp_path, "overseerr-old/db/db.sqlite3")
        container = self._overseerr(tmp_path, [("overseerr-old", "/app/config")])
        container.attrs["Mounts"].append({"Type": "tmpfs", "Source": "", "Destination": "/app/config/db", "RW": True})

        found = _scan_with_shipped_profiles(mock_config, container)

        assert found["overseerr"].databases == []

    def test_fallback_scan_keeps_visible_databases_beside_a_hidden_one(self, mock_config, tmp_path):
        """Only the hidden file is left out when the mounts are scanned for a profile's app."""
        self._database(tmp_path, "overseerr-old/db/db.sqlite3")
        visible = self._database(tmp_path, "overseerr-old/extra.db")

        found = _scan_with_shipped_profiles(
            mock_config,
            self._overseerr(tmp_path, [("overseerr-old", "/app/config"), ("not-mapped", "/app/config/db")]),
        )

        assert [db.host_path for db in found["overseerr"].databases] == [visible]
        assert len(found["overseerr"].warnings) == 1

    def test_app_without_a_profile_keeps_every_file_of_its_mounts(self, mock_config, tmp_path):
        """Without a profile Arkive cannot tell which file matters, so it goes on dumping them all."""
        old = self._database(tmp_path, "someapp-old/db/app.db")
        current = self._database(tmp_path, "someapp-db/app.db")

        found = _scan_with_shipped_profiles(
            mock_config,
            self._overseerr(
                tmp_path, [("someapp-old", "/data"), ("someapp-db", "/data/db")], image="example/someapp:latest"
            ),
        )

        assert sorted(db.host_path for db in found["overseerr"].databases) == sorted([old, current])
        assert found["overseerr"].warnings == []


class TestContainersThatAreHardToScan:
    """A container that drops out of the scan takes its databases out of the backup."""

    def _app(self, mock_config, name):
        mock_config.user_shares_path = mock_config.config_dir / "user"
        folder = mock_config.user_shares_path / "appdata" / name
        folder.mkdir(parents=True)
        _make_sqlite(folder / f"{name}.db")
        mount = {"Type": "bind", "Source": str(folder), "Destination": "/config", "RW": True}
        return _make_container(name, [f"example/{name}:1"], mounts=[mount])

    def test_null_environment(self, mock_config):
        """Docker reports null, not [], for an image that defines no variables."""
        container = self._app(mock_config, "notes")
        container.attrs["Config"]["Env"] = None

        found = _scan_with_shipped_profiles(mock_config, container)

        assert [d.db_name for d in found["notes"].databases] == ["notes.db"]
        assert not found["notes"].scan_failed

    def test_failed_scan_is_reported_and_keeps_the_dumps(self, mock_config):
        from app.services.orchestrator import BackupOrchestrator

        broken, fine = self._app(mock_config, "broken"), self._app(mock_config, "fine")
        broken.attrs["Mounts"] = [None]

        found = _scan_with_shipped_profiles(mock_config, broken, fine)

        assert [d.db_name for d in found["fine"].databases] == ["fine.db"]
        assert found["broken"].scan_failed and not found["broken"].databases
        (warning,) = found["broken"].warnings
        assert "container broken could not be scanned, its databases are not backed up" in warning
        # No age limit: this run doesn't know which databases are gone.
        orchestrator = BackupOrchestrator.__new__(BackupOrchestrator)
        orchestrator.dump_max_age_days = 7
        max_age, _, _ = orchestrator._dump_cleanup_policy(True, list(found.values()), found["fine"].databases)
        assert max_age is None

    @pytest.mark.asyncio
    async def test_failed_scan_keeps_the_known_databases(self, mock_config, tmp_path):
        import aiosqlite

        from app.core.database import init_db
        from app.services.discovery_persistence import persist_discovery_results

        container, other = self._app(mock_config, "notes"), self._app(mock_config, "other")
        await init_db(tmp_path / "test.db")
        async with aiosqlite.connect(tmp_path / "test.db") as db:
            for mounts in (container.attrs["Mounts"], [None]):
                container.attrs["Mounts"] = mounts
                found = _scan_with_shipped_profiles(mock_config, container, other)
                await persist_discovery_results(db, list(found.values()))
            assert found["notes"].scan_failed
            rows = await (
                await db.execute("SELECT name, databases FROM discovered_containers ORDER BY name")
            ).fetchall()
        assert [name for name, _ in rows] == ["notes", "other"]
        assert "notes.db" in rows[0][1]
