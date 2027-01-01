"""Container discovery engine using docker-py."""

import asyncio
import logging
import os
import re
import time
from pathlib import Path

import yaml

from app.core.config import ArkiveConfig
from app.models.discovery import DiscoveredContainer, DiscoveredDatabase
from app.services.db_dumper import mysql_login_candidates, mysql_login_refused, postgres_user_from_env
from app.utils.redact import redact_credentials

logger = logging.getLogger("arkive.discovery")

# Image regex patterns for DB detection
POSTGRES_PATTERNS = [
    # The official image by any registry path, tag or digest, and every image
    # whose name ends in "postgres" (ghcr.io/immich-app/postgres,
    # tensorchord/vchord-postgres), as the postgres profile matches them.
    re.compile(r"(^|/)[^/:@]*postgres([:@]\S+)?$"),
    re.compile(r"^library/postgres"),
    re.compile(r"^bitnami/postgresql"),
    re.compile(r"(^|/)timescale/timescaledb"),
    re.compile(r"immich.*postgres"),
    # Images that add an extension to the official one and start the server
    # through its entrypoint, so psql and pg_dump work in them the same way.
    re.compile(r"(^|/)(postgis|imresamu)/postgis([:@]|$)"),
    re.compile(r"(^|/)(pgvector|ankane)/pgvector([:@]|$)"),
    re.compile(r"(^|/)tensorchord/pgvecto-rs([:@]|$)"),
    re.compile(r"(^|/)paradedb/paradedb([:@]|$)"),
    re.compile(r"(^|/)pgautoupgrade/pgautoupgrade([:@]|$)"),
]
# The profile of the PostgreSQL server image itself. A container that matches
# it is the server. Every other profile with a postgres entry describes an app
# whose database runs in another container.
POSTGRES_SERVER_PROFILE = "postgres"
MYSQL_PATTERNS = [
    re.compile(r"^mysql(:\S+)?$"),
    re.compile(r"^mariadb(:\S+)?$"),
    re.compile(r"^library/mysql"),
    re.compile(r"^library/mariadb"),
    re.compile(r"^linuxserver/mariadb"),
    re.compile(r"^bitnami/mariadb"),
]
MONGO_PATTERNS = [
    re.compile(r"^mongo(:\S+)?$"),
    re.compile(r"^library/mongo"),
    re.compile(r"^bitnami/mongodb"),
]
REDIS_PATTERNS = [
    re.compile(r"^redis(:\S+)?$"),
    re.compile(r"^library/redis"),
    re.compile(r"^bitnami/redis"),
    re.compile(r"^valkey/valkey"),
]

# Every database in a Postgres cluster is dumped, not only the one named by the
# container env. Enumerate connectable, non-template databases owned by the
# connecting role (superusers are members of every role, so they see all);
# databases a non-superuser cannot read would only fail every dump.
PG_LIST_DATABASES_SQL = (
    "SELECT datname FROM pg_database WHERE datallowconn AND NOT datistemplate "
    "AND has_database_privilege(datname, 'CONNECT') AND pg_has_role(datdba, 'MEMBER') "
    "ORDER BY 1"
)
# The "postgres" maintenance database is only dumped when it holds user tables
# (or is the database the container is configured with).
PG_HAS_USER_TABLES_SQL = (
    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_class c "
    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
    "WHERE c.relkind IN ('r', 'p') AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
    "AND n.nspname NOT LIKE 'pg\\_%')"
)
PG_MAINTENANCE_DB = "postgres"
# Keep a hung server from stalling discovery.
_PSQL_ENV = {"PGCONNECT_TIMEOUT": "5", "PGOPTIONS": "-c statement_timeout=15000"}

# Every application database in a MariaDB/MySQL server is dumped too (a shared
# MariaDB container commonly serves several apps), not only MYSQL_DATABASE.
# The connecting user only sees databases it has privileges on.
MYSQL_LIST_DATABASES_SQL = (
    "SELECT schema_name FROM information_schema.schemata "
    "WHERE schema_name NOT IN ('mysql', 'information_schema', 'performance_schema', 'sys') "
    "ORDER BY schema_name"
)
# MariaDB 11+ images only ship "mariadb", MySQL images only "mysql".
_MYSQL_CLIENTS = ("mariadb", "mysql")

SQLITE_HEADER = b"SQLite format 3\x00"
SKIP_DIRS = {
    "media",
    "movies",
    "tv",
    "downloads",
    "music",
    "audiobooks",
    "photos",
    "transcode",
    "cache",
    "tmp",
    "node_modules",
    ".git",
    # Backup artifact directories should never be rediscovered as live DBs.
    "dump",
    "dumps",
    "backup",
    "backups",
    "restore",
    "restores",
}
# Throwaway browser profiles that Playwright and Puppeteer create under a random
# name in the temp folder and delete when the browser closes. The SQLite files in
# them are usually gone before they can be dumped, and nothing ever reads them
# again. Named in docs/troubleshooting.md with the skipped folders.
TEMP_PROFILE_DIR = re.compile(
    r"playwright_(chromium|firefox|webkit)dev_profile-|puppeteer_dev_(chrome|firefox)_profile-"
)
SKIP_FILES = {"Thumbs.db"}
# Names in /mnt on Unraid that are not pools: the user-share views, and where
# the Unassigned Devices plugin mounts disks and network shares.
NOT_POOL_NAMES = {"user", "user0", "disks", "remotes", "addons", "rootshare"}
# File names the bind-mount scan looks at; the SQLite header decides.
SQLITE_SUFFIXES = (".sqlite3", ".sqlite", ".db")
MAX_DEPTH = 3


class DiscoveryEngine:
    """Discovers Docker containers and their databases."""

    def __init__(self, docker_client, config: ArkiveConfig):
        self.docker = docker_client
        self.config = config
        self.profiles: list[dict] = []
        # Per-scan cache of enumerated Postgres databases, keyed by container
        # name + configured database (a companion DB container is reached from
        # its app container too).
        self._pg_database_cache: dict[str, list[DiscoveredDatabase]] = {}
        # Per-scan coverage warnings keyed by Postgres container name.
        self._pg_warnings: dict[str, list[str]] = {}
        self._load_profiles()

    def _load_profiles(self) -> None:
        """Load YAML profiles from profiles directory."""
        profiles_dir = self.config.profiles_dir
        if not profiles_dir.exists():
            logger.warning("Profiles directory not found: %s", profiles_dir)
            return
        for f in sorted(profiles_dir.glob("*.yaml")):
            try:
                profile = yaml.safe_load(f.read_text())
                if profile:
                    self.profiles.append(profile)
            except Exception as e:
                logger.error("Failed to load profile %s: %s", f.name, e)

    def _match_profile(self, image: str) -> dict | None:
        """Match container image against profiles."""
        for profile in self.profiles:
            if profile.get("name") == "_fallback":
                continue
            patterns = profile.get("image_patterns", [])
            for pattern in patterns:
                # Profiles use glob-style wildcards (e.g. "postgres:*")
                regex = pattern.replace("*", ".*")
                if re.search(regex, image):
                    return profile
        return None

    def _get_fallback_profile(self) -> dict | None:
        """Get the fallback profile."""
        for profile in self.profiles:
            if profile.get("name") == "_fallback":
                return profile
        return None

    def _rewrite_path(self, host_path: str) -> str:
        """Rewrite Unraid pool and array-disk paths to /mnt/user/ paths."""
        if host_path.startswith("/mnt/cache/"):
            return host_path.replace("/mnt/cache/", "/mnt/user/", 1)
        match = re.match(r"^/mnt/disk\d+/(.+)$", host_path)
        if match:
            return f"/mnt/user/{match.group(1)}"
        # A pool can have any name (/mnt/nvme/appdata/app), and Arkive sees its
        # folders only as user shares. Other systems keep their own data under
        # /mnt too, so the path changes only when Arkive cannot see it as it
        # stands and the same folder exists under the user shares.
        match = re.match(r"^/mnt/([^/]+)/(.+)$", host_path)
        if match and match.group(1) not in NOT_POOL_NAMES and not os.path.exists(host_path):
            candidate = os.path.join(str(self.config.user_shares_path), match.group(2))
            if os.path.exists(candidate):
                return candidate
        return host_path

    def _get_env_vars(self, container) -> dict[str, str]:
        """Extract environment variables from container."""
        # null, not a list, for an image that defines no variables
        env_list = container.attrs.get("Config", {}).get("Env") or []
        env_dict = {}
        for item in env_list:
            if "=" in item:
                key, _, value = item.partition("=")
                env_dict[key] = value
        return env_dict

    def _get_image_name(self, container) -> str:
        """Get the image name from container."""
        try:
            tags = container.image.tags
            if tags:
                return tags[0]
        except Exception:
            pass
        return container.attrs.get("Config", {}).get("Image", "unknown")

    def _get_mounts(self, container) -> list[dict]:
        """Get container mounts with path rewriting."""
        mounts = container.attrs.get("Mounts") or []
        result = []
        for m in mounts:
            source = self._rewrite_path(m.get("Source", ""))
            result.append(
                {
                    "type": m.get("Type", ""),
                    "source": source,
                    "destination": m.get("Destination", ""),
                    "rw": m.get("RW", True),
                }
            )
        return result

    @staticmethod
    def _mounts_holding(container_path: str, mounts: list[dict]) -> list[dict]:
        """The mounts whose folder holds a container path, deepest first.

        The first one is where the app reads and writes the path. A file at the
        same path in one of the others is hidden from the app by the first.
        Compared folder by folder: ``/app/conf`` does not hold ``/app/config/x``.
        """
        path = os.path.normpath(container_path)
        holding = []
        for mount in mounts:
            dest = os.path.normpath(mount["destination"] or ".")
            if path == dest or path.startswith(dest.rstrip("/") + "/"):
                holding.append((len(dest), mount))
        return [mount for _, mount in sorted(holding, key=lambda item: item[0], reverse=True)]

    @staticmethod
    def _path_in_mount(container_path: str, mount: dict) -> str | None:
        """Host path of a container path that ``mount`` holds (None: a mount without a host folder)."""
        if not mount["source"]:
            return None
        relative = os.path.normpath(container_path)[len(os.path.normpath(mount["destination"])) :].lstrip("/")
        return os.path.join(mount["source"], relative)

    @staticmethod
    def _normalize_hint(value: str) -> str:
        """Normalize compose/container identifiers for loose matching."""
        return re.sub(r"[^a-z0-9]+", "", (value or "").lower())

    @staticmethod
    def _compose_project(container) -> str:
        """Get docker compose project label when available."""
        return str(container.labels.get("com.docker.compose.project", "") or "")

    @staticmethod
    def _compose_service(container) -> str:
        """Get docker compose service label when available."""
        return str(container.labels.get("com.docker.compose.service", "") or "")

    def _compose_depends_on_services(self, container) -> list[str]:
        """Parse docker compose depends_on label into service names."""
        raw = str(container.labels.get("com.docker.compose.depends_on", "") or "").strip()
        if not raw:
            return []
        services: list[str] = []
        for item in raw.split(","):
            service = item.split(":", 1)[0].strip()
            if service:
                services.append(service)
        return services

    def _find_companion_container(
        self,
        source_container,
        all_containers: list,
        *,
        hint: str,
        expected_db_type: str,
    ):
        """Resolve a companion DB container by compose service/name hint."""
        if not hint:
            return None

        normalized_hint = self._normalize_hint(hint)
        source_project = self._compose_project(source_container)
        best_match = None
        best_score = -1

        for candidate in all_containers:
            if candidate.name == source_container.name:
                continue
            candidate_image_type = self._detect_image_type(self._get_image_name(candidate))
            if candidate_image_type != expected_db_type:
                continue

            score = 0
            candidate_project = self._compose_project(candidate)
            if source_project and candidate_project == source_project:
                score += 100
            elif source_project and candidate_project and candidate_project != source_project:
                continue

            names_to_match = {
                candidate.name,
                self._compose_service(candidate),
                str(candidate.attrs.get("Config", {}).get("Hostname", "") or ""),
            }

            networks = candidate.attrs.get("NetworkSettings", {}).get("Networks", {}) or {}
            for network_data in networks.values():
                for alias in network_data.get("Aliases", []) or []:
                    names_to_match.add(str(alias or ""))

            normalized_names = {self._normalize_hint(name) for name in names_to_match if name}

            if normalized_hint in normalized_names:
                score += 50
            else:
                composed_prefixes = {
                    self._normalize_hint(f"{source_project}-{hint}"),
                    self._normalize_hint(f"{source_project}_{hint}"),
                }
                candidate_name_normalized = self._normalize_hint(candidate.name)
                if any(candidate_name_normalized.startswith(prefix) for prefix in composed_prefixes if prefix):
                    score += 25

            if score > best_score:
                best_match = candidate
                best_score = score

        return best_match if best_score > 0 else None

    def _scan_sqlite_files(self, host_path: str) -> list[str]:
        """Scan a host path for SQLite files with depth limit."""
        found = []
        if not os.path.isdir(host_path):
            return found

        base_depth = host_path.rstrip("/").count("/")
        for dirpath, dirnames, filenames in os.walk(host_path):
            current_depth = dirpath.rstrip("/").count("/") - base_depth
            if current_depth >= MAX_DEPTH:
                dirnames.clear()
                continue
            # Skip known large directories and throwaway browser profiles
            dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS and not TEMP_PROFILE_DIR.match(d)]

            for fname in filenames:
                if fname in SKIP_FILES:
                    continue
                if fname.endswith(("-journal", "-wal", "-shm")):
                    continue
                if fname.endswith(SQLITE_SUFFIXES):
                    fpath = os.path.join(dirpath, fname)
                    try:
                        with open(fpath, "rb") as f:
                            header = f.read(16)
                            if header == SQLITE_HEADER:
                                found.append(fpath)
                    except (PermissionError, OSError):
                        continue
        return found

    def _should_scan_sqlite_mount(self, source: str) -> bool:
        """Only scan app-specific mounts, not broad share roots like /mnt/user/appdata."""
        shares_root = Path(self.config.user_shares_path)
        normalized = Path(os.path.normpath(source))
        try:
            relative = normalized.relative_to(shares_root)
        except ValueError:
            return False
        return len(relative.parts) >= 2

    @staticmethod
    def _is_current_container(container) -> bool:
        """Skip the Arkive container itself to avoid rediscovering its own config volume."""
        current_container_id = os.environ.get("HOSTNAME", "").strip()
        if not current_container_id:
            return False
        container_id = str(getattr(container, "id", "") or "")
        return container_id.startswith(current_container_id)

    def _detect_postgres(self, container, env: dict, mounts: list[dict]) -> list[DiscoveredDatabase]:
        """Detect Postgres databases: the env-configured one plus every other
        database in the cluster (see ``_postgres_databases``)."""
        db_name = env.get("POSTGRES_DB") or env.get("DB_DATABASE_NAME") or env.get("DB_NAME") or "postgres"
        return self._postgres_databases(container, env, db_name)

    def _psql_query(self, container, user: str, database: str, sql: str) -> tuple[list[str] | None, str]:
        """Run a read-only query with psql inside ``container``.

        Returns ``(rows, "")`` on success, ``(None, error)`` on failure.
        """
        try:
            exit_code, output = container.exec_run(
                ["psql", "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-U", user, "-d", database, "-c", sql],
                environment=_PSQL_ENV,
                demux=True,
            )
        except Exception as e:
            return None, redact_credentials(str(e))[:200] or type(e).__name__
        stdout, stderr = output if isinstance(output, tuple) else (output, b"")
        if exit_code != 0 or not isinstance(stdout, (bytes, bytearray)):
            message = ""
            if isinstance(stderr, (bytes, bytearray)):
                message = stderr.decode(errors="replace").strip().splitlines()[-1:] or [""]
                message = message[0]
            return None, redact_credentials(message)[:200] or f"psql exited with code {exit_code}"
        return [line for line in stdout.decode(errors="replace").splitlines() if line.strip()], ""

    def _enumerate_postgres_databases(self, container, env: dict, configured_db: str) -> tuple[list[str] | None, str]:
        """Database names in the container's cluster: ``(names, "")`` or ``(None, error)``."""
        user = postgres_user_from_env(env)
        error = ""
        for connect_db in dict.fromkeys([configured_db, PG_MAINTENANCE_DB]):
            names, error = self._psql_query(container, user, connect_db, PG_LIST_DATABASES_SQL)
            if names is not None:
                return names, ""
        return None, error

    def _add_pg_warning(self, container_name: str, message: str) -> None:
        warnings = self.__dict__.setdefault("_pg_warnings", {}).setdefault(container_name, [])
        if message not in warnings:
            warnings.append(message)

    def _postgres_databases(self, container, env: dict, configured_db: str) -> list[DiscoveredDatabase]:
        """All databases to dump for a Postgres container.

        The configured database always comes first (so nothing discovered
        before enumeration existed disappears). Other databases come from
        ``PG_LIST_DATABASES_SQL``; the ``postgres`` maintenance database only
        when it contains user tables. A stopped container is not queried (its
        dumps are skipped anyway). When listing fails on a running container,
        only the configured database is returned and a coverage warning is
        recorded for the container (``DiscoveredContainer.warnings``).
        """
        cache = self.__dict__.setdefault("_pg_database_cache", {})
        cache_key = f"{container.name}\x00{configured_db}"
        cached = cache.get(cache_key)
        if cached is not None:
            return list(cached)

        names = [configured_db]
        if getattr(container, "status", None) != "running":
            logger.debug("Postgres %s is not running; not listing its databases", container.name)
        else:
            enumerated, error = self._enumerate_postgres_databases(container, env, configured_db)
            if enumerated is None:
                logger.warning(
                    "Postgres %s: could not list databases (%s); using %s only", container.name, error, configured_db
                )
                self._add_pg_warning(
                    container.name,
                    f"could not list databases in {container.name} ({error}); only {configured_db} is being backed up",
                )
            else:
                user = postgres_user_from_env(env)
                for name in enumerated:
                    if name in names:
                        continue
                    if name == PG_MAINTENANCE_DB:
                        has_tables, error = self._psql_query(container, user, PG_MAINTENANCE_DB, PG_HAS_USER_TABLES_SQL)
                        if has_tables is None:
                            self._add_pg_warning(
                                container.name,
                                f"could not check the postgres database in {container.name} for tables "
                                f"({error}); it is not being backed up",
                            )
                            continue
                        if has_tables != ["t"]:
                            logger.debug("Postgres %s: skipping empty maintenance database", container.name)
                            continue
                    names.append(name)

        databases = [
            DiscoveredDatabase(container_name=container.name, db_type="postgres", db_name=name, host_path=None)
            for name in names
        ]
        cache[cache_key] = databases
        return list(databases)

    def _detect_mysql(self, container, env: dict) -> list[DiscoveredDatabase]:
        """Detect MySQL/MariaDB databases: the env-configured one plus every
        other application database in the server (see ``_mysql_databases``)."""
        db_name = env.get("MYSQL_DATABASE") or env.get("MARIADB_DATABASE") or "mysql"
        return self._mysql_databases(container, env, db_name)

    def _mysql_query(self, container, env: dict, sql: str) -> tuple[list[str] | None, str]:
        """Run a read-only query with the container's mariadb/mysql client.

        Returns ``(rows, "")`` on success, ``(None, error)`` on failure. When
        the server refuses a login the next one is tried
        (``mysql_login_candidates``); the error is the first login's.
        """
        first_error = ""
        for user, password in mysql_login_candidates(env):
            rows, error, refused = self._mysql_query_as(container, user, password, sql)
            if rows is not None:
                return rows, ""
            first_error = first_error or error
            if not refused:
                break
        return None, first_error

    @staticmethod
    def _mysql_query_as(container, user: str, password: str, sql: str) -> tuple[list[str] | None, str, bool]:
        """``_mysql_query`` with one login: ``(rows, error, login refused)``."""
        exec_env = {"MYSQL_PWD": password} if password else {}
        error = ""
        refused = False
        for client in _MYSQL_CLIENTS:
            try:
                exit_code, output = container.exec_run(
                    [client, "-u", user, "--connect-timeout=5", "-N", "-B", "-e", sql],
                    environment=exec_env or None,
                    demux=True,
                )
            except Exception as e:
                return None, redact_credentials(str(e))[:200] or type(e).__name__, False
            stdout, stderr = output if isinstance(output, tuple) else (output, b"")
            if exit_code == 0:
                # No rows (a server without application databases) is no output at all.
                text = stdout.decode(errors="replace") if isinstance(stdout, (bytes, bytearray)) else ""
                return [line for line in text.splitlines() if line.strip()], "", False
            message = ""
            for stream in (stderr, stdout):
                if isinstance(stream, (bytes, bytearray)) and stream.strip():
                    message = stream.decode(errors="replace").strip().splitlines()[-1]
                    break
            error = redact_credentials(message)[:200] or f"{client} exited with code {exit_code}"
            if exit_code in (126, 127) or "executable file not found" in message:
                continue  # this image ships the other client
            refused = mysql_login_refused(message)
            break
        return None, error, refused

    def _mysql_databases(self, container, env: dict, configured_db: str) -> list[DiscoveredDatabase]:
        """All databases to dump for a MariaDB/MySQL container.

        The configured database always comes first (so nothing discovered
        before enumeration existed disappears), then every other non-system
        database the connecting user can see. A stopped container is not
        queried. When listing fails on a running container, only the
        configured database is returned and a coverage warning is recorded
        for the container (``DiscoveredContainer.warnings``).
        """
        cache = self.__dict__.setdefault("_pg_database_cache", {})
        cache_key = f"mysql\x00{container.name}\x00{configured_db}"
        cached = cache.get(cache_key)
        if cached is not None:
            return list(cached)

        names = [configured_db]
        if getattr(container, "status", None) == "running":
            enumerated, error = self._mysql_query(container, env, MYSQL_LIST_DATABASES_SQL)
            if enumerated is None:
                logger.warning(
                    "MySQL/MariaDB %s: could not list databases (%s); using %s only",
                    container.name,
                    error,
                    configured_db,
                )
                self._add_pg_warning(
                    container.name,
                    f"could not list databases in {container.name} ({error}); only {configured_db} is being backed up",
                )
            else:
                names.extend(name for name in enumerated if name not in names)
        else:
            logger.debug("MySQL/MariaDB %s is not running; not listing its databases", container.name)

        databases = [
            DiscoveredDatabase(container_name=container.name, db_type="mariadb", db_name=name, host_path=None)
            for name in names
        ]
        cache[cache_key] = databases
        return list(databases)

    def _detect_mongo(self, container, env: dict) -> list[DiscoveredDatabase]:
        """Detect MongoDB databases."""
        db_name = env.get("MONGO_INITDB_DATABASE") or "admin"
        return [
            DiscoveredDatabase(
                container_name=container.name,
                db_type="mongodb",
                db_name=db_name,
                host_path=None,
            )
        ]

    def _detect_redis(self, container) -> list[DiscoveredDatabase]:
        """Detect Redis databases."""
        return [
            DiscoveredDatabase(
                container_name=container.name,
                db_type="redis",
                db_name="redis",
                host_path=None,
            )
        ]

    def _detect_sqlite_from_mounts(
        self, container, mounts: list[dict], skip_hidden: bool = False
    ) -> list[DiscoveredDatabase]:
        """Detect SQLite databases from bind mounts.

        ``skip_hidden`` leaves out files the app cannot see because another
        mount covers their folder.
        """
        dbs = []
        for mount in mounts:
            if mount["type"] != "bind":
                continue
            source = mount["source"]
            if not self._should_scan_sqlite_mount(source):
                continue
            sqlite_files = self._scan_sqlite_files(source)
            for fpath in sqlite_files:
                if skip_hidden:
                    container_path = os.path.join(mount["destination"], os.path.relpath(fpath, source))
                    holding = self._mounts_holding(container_path, mounts)
                    if holding and holding[0] is not mount:
                        continue
                db_name = os.path.basename(fpath)
                dbs.append(
                    DiscoveredDatabase(
                        container_name=container.name,
                        db_type="sqlite",
                        db_name=db_name,
                        host_path=fpath,
                    )
                )
        return dbs

    def _warn_hidden_sqlite(self, container, container_path: str, mounts: list[dict]) -> None:
        """Report a profile's database in a folder Arkive cannot see, when an old copy lies under that mount.

        The copy shows that the app kept a database there, so the run must
        not end in success without it. A folder Arkive can see and that has
        no such file is no reason to warn: the app may use another database.
        """
        holding = self._mounts_holding(container_path, mounts)
        if not holding or not holding[0]["source"] or os.path.exists(holding[0]["source"]):
            return
        for mount in holding[1:]:
            hidden = self._path_in_mount(container_path, mount)
            if hidden and os.path.isfile(hidden):
                self._add_pg_warning(
                    container.name,
                    f"SQLite database {container_path} of {container.name} is not being backed up: "
                    f"Arkive cannot see its folder {holding[0]['source']}. "
                    f"{hidden} is not the file the app uses",
                )
                return

    def _detect_from_profile(
        self, container, profile: dict, mounts: list[dict], env: dict, all_containers: list
    ) -> list[DiscoveredDatabase]:
        """Detect databases based on profile definition."""
        dbs = []
        missing_sqlite: list[tuple[str, str | None]] = []
        for db_def in profile.get("databases", []):
            db_type = db_def.get("type", "")

            if db_type == "sqlite":
                container_path = db_def.get("container_path") or db_def.get("path", "")
                holding = self._mounts_holding(container_path, mounts)
                host_path = self._path_in_mount(container_path, holding[0]) if holding else None
                if host_path and os.path.exists(host_path):
                    dbs.append(
                        DiscoveredDatabase(
                            container_name=container.name,
                            db_type="sqlite",
                            db_name=os.path.basename(container_path),
                            host_path=host_path,
                        )
                    )
                else:
                    missing_sqlite.append((container_path, host_path))

            elif db_type == "postgres":
                # Check for companion container
                companion_pattern = db_def.get("companion_container_pattern")
                target_container = container
                target_env = env
                target_resolved = False
                # A container that matches the server's own profile holds its
                # databases itself, whatever its image is called and whatever
                # it depends on. Only an app's profile points to another
                # container.
                is_server = profile.get("name") == POSTGRES_SERVER_PROFILE

                if is_server:
                    pass
                elif companion_pattern:
                    for c in all_containers:
                        if re.search(companion_pattern, c.name):
                            target_container = c
                            target_env = self._get_env_vars(c)
                            target_resolved = True
                            break
                else:
                    env_vars = db_def.get("env_vars", {})
                    db_host_keys = env_vars.get("db_host", ["DB_HOSTNAME", "DB_HOST", "POSTGRES_HOST"])
                    db_host = next((env.get(key, "").strip() for key in db_host_keys if env.get(key, "").strip()), "")
                    if db_host:
                        companion = self._find_companion_container(
                            container,
                            all_containers,
                            hint=db_host,
                            expected_db_type="postgres",
                        )
                        if companion is not None:
                            target_container = companion
                            target_env = self._get_env_vars(companion)
                            target_resolved = True

                    if not target_resolved:
                        for service_name in self._compose_depends_on_services(container):
                            companion = self._find_companion_container(
                                container,
                                all_containers,
                                hint=service_name,
                                expected_db_type="postgres",
                            )
                            if companion is not None:
                                target_container = companion
                                target_env = self._get_env_vars(companion)
                                target_resolved = True
                                break

                is_server = is_server or self._detect_image_type(self._get_image_name(container)) == "postgres"
                if not target_resolved and not is_server:
                    logger.info(
                        "Profile %s: skipping postgres discovery for %s; no companion postgres container found",
                        profile["name"],
                        container.name,
                    )
                    continue

                env_vars = db_def.get("env_vars", {})
                db_name_keys = env_vars.get("db_name", ["POSTGRES_DB", "DB_DATABASE_NAME", "DB_NAME"])

                db_name = None
                for key in db_name_keys:
                    if key in target_env:
                        db_name = target_env[key]
                        break
                if not db_name:
                    db_name = db_def.get("default_db", "postgres")

                dbs.extend(self._postgres_databases(target_container, target_env, db_name))

            elif db_type in ("mysql", "mariadb"):
                env_vars = db_def.get("env_vars", {})
                db_name_keys = env_vars.get("db_name", ["MYSQL_DATABASE", "MARIADB_DATABASE"])
                db_name = None
                for key in db_name_keys:
                    if key in env:
                        db_name = env[key]
                        break
                if not db_name:
                    db_name = db_def.get("default_db", "mysql")
                dbs.extend(self._mysql_databases(container, env, db_name))

            elif db_type == "mongodb":
                env_vars = db_def.get("env_vars", {})
                db_name_keys = env_vars.get("db_name", ["MONGO_INITDB_DATABASE"])
                db_name = None
                for key in db_name_keys:
                    if key in env:
                        db_name = env[key]
                        break
                if not db_name:
                    db_name = db_def.get("default_db", "admin")
                dbs.append(
                    DiscoveredDatabase(
                        container_name=container.name,
                        db_type="mongodb",
                        db_name=db_name,
                        host_path=None,
                    )
                )

            elif db_type == "redis":
                dbs.append(
                    DiscoveredDatabase(
                        container_name=container.name,
                        db_type="redis",
                        db_name="redis",
                        host_path=None,
                    )
                )

        if missing_sqlite:
            # The same app is published with different data folders (Overseerr:
            # /app/config upstream, /config from linuxserver), so a profile path
            # can miss a database that is there. When none of the profile's
            # SQLite files was found, scan the mounts as for an app without a
            # profile.
            scanned: list[DiscoveredDatabase] = []
            if container.status == "running" and not any(db.db_type == "sqlite" for db in dbs):
                scanned = self._detect_sqlite_from_mounts(container, mounts, skip_hidden=True)
            for container_path, _ in missing_sqlite:
                self._warn_hidden_sqlite(container, container_path, mounts)
            if scanned:
                logger.info(
                    "Profile %s: %s not found on host; found %d SQLite database(s) by scanning the mounts of %s",
                    profile["name"],
                    ", ".join(container_path for container_path, _ in missing_sqlite),
                    len(scanned),
                    container.name,
                )
                dbs.extend(scanned)
            else:
                # Name the host path as well: when Arkive cannot see a folder
                # (a share that is not mapped into its container), that path
                # is what the user has to compare with their mappings.
                for container_path, host_path in missing_sqlite:
                    where = f"looked for {host_path}" if host_path else "no mapped folder of the container holds it"
                    logger.warning(
                        "Profile %s: SQLite path %s not found on host (%s)",
                        profile["name"],
                        container_path,
                        where,
                    )

        return dbs

    def _detect_image_type(self, image: str) -> str | None:
        """Detect database type from image name."""
        for pattern in POSTGRES_PATTERNS:
            if pattern.search(image):
                return "postgres"
        for pattern in MYSQL_PATTERNS:
            if pattern.search(image):
                return "mysql"
        for pattern in MONGO_PATTERNS:
            if pattern.search(image):
                return "mongodb"
        for pattern in REDIS_PATTERNS:
            if pattern.search(image):
                return "redis"
        return None

    async def scan(self) -> list[DiscoveredContainer]:
        """Scan all Docker containers and detect databases.

        docker-py calls and the SQLite filesystem walk are blocking, so the
        scan runs in a worker thread to keep the API responsive.
        """
        return await asyncio.to_thread(self._scan_blocking)

    def _scan_blocking(self) -> list[DiscoveredContainer]:
        start = time.monotonic()
        self._pg_database_cache = {}
        self._pg_warnings = {}
        # ignore_removed: docker-py lists the containers and then inspects each
        # one, and a container removed in between (a finished CI job, a cron
        # container, a build step) would otherwise fail the whole scan.
        containers = self.docker.containers.list(all=True, ignore_removed=True)
        all_containers = containers
        discovered = []

        for container in containers:
            try:
                if self._is_current_container(container):
                    continue
                image = self._get_image_name(container)
                env = self._get_env_vars(container)
                mounts = self._get_mounts(container)
                profile = self._match_profile(image)
                priority = "medium"
                profile_name = None

                databases: list[DiscoveredDatabase] = []

                if profile:
                    profile_name = profile["name"]
                    priority = profile.get("priority", "medium")
                    databases = self._detect_from_profile(container, profile, mounts, env, all_containers)
                else:
                    # Auto-detection
                    db_type = self._detect_image_type(image)
                    if db_type == "postgres":
                        databases = self._detect_postgres(container, env, mounts)
                    elif db_type in ("mysql", "mariadb"):
                        databases = self._detect_mysql(container, env)
                    elif db_type == "mongodb":
                        databases = self._detect_mongo(container, env)
                    elif db_type == "redis":
                        databases = self._detect_redis(container)

                    # Also scan for SQLite files in bind mounts
                    if container.status == "running":
                        sqlite_dbs = self._detect_sqlite_from_mounts(container, mounts)
                        databases.extend(sqlite_dbs)

                compose_project = container.labels.get("com.docker.compose.project")
                ports = []
                port_bindings = container.attrs.get("NetworkSettings", {}).get("Ports", {})
                if port_bindings:
                    for port, bindings in port_bindings.items():
                        if bindings:
                            for b in bindings:
                                ports.append(f"{b.get('HostPort', '')}:{port}")

                discovered.append(
                    DiscoveredContainer(
                        name=container.name,
                        image=image,
                        status=container.status,
                        databases=databases,
                        profile=profile_name,
                        priority=priority,
                        ports=ports,
                        mounts=mounts,
                        compose_project=compose_project,
                    )
                )

            except Exception as e:
                logger.error("Error scanning container %s: %s", container.name, e)
                # Leaving it out would end the run in success without its
                # databases, and the clean-up would age out their last dumps.
                discovered.append(
                    DiscoveredContainer(
                        name=container.name,
                        image=str((container.attrs.get("Config") or {}).get("Image") or "unknown"),
                        status=container.status,
                        scan_failed=True,
                        warnings=[
                            f"container {container.name} could not be scanned, its databases are not backed up ({e})"
                        ],
                    )
                )

        # Report each Postgres coverage warning once: on the DB container's own
        # entry, or on the first entry that references its databases.
        by_name = {c.name: c for c in discovered}
        for pg_name, messages in self._pg_warnings.items():
            owner = by_name.get(pg_name) or next(
                (c for c in discovered if any(d.container_name == pg_name for d in c.databases)),
                None,
            )
            if owner is not None:
                owner.warnings.extend(m for m in messages if m not in owner.warnings)

        duration = time.monotonic() - start
        logger.info(
            "Discovery scan completed: %d containers, %d databases in %.2fs",
            len(discovered),
            sum(len(c.databases) for c in discovered),
            duration,
        )
        return discovered
