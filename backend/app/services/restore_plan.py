"""Restore plan generator — creates PDF disaster recovery runbook."""

import asyncio
import json
import logging
import os
import shlex
import socket
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite
from jinja2 import Environment, select_autoescape

from app.core.config import ArkiveConfig
from app.core.security import decrypt_config
from app.services import redis_swap
from app.services.db_dumper import GLOBALS_DB_NAME, dump_prefix, safe_name
from app.services.mysql_accounts import ACCOUNTS_DB_NAME, ACCOUNTS_KIND
from app.services.repo_paths import build_repo_path

logger = logging.getLogger("arkive.restore_plan")

# Database column of a MariaDB/MySQL server's users-and-grants step.
ACCOUNTS_STEP_LABEL = "users and grants (accounts dump)"

RESTORE_PLAN_TEMPLATE = """
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
body { font-family: 'Inter', 'Segoe UI', sans-serif; margin: 40px; color: #1c2333; line-height: 1.6; }
h1 { color: #0d1117; border-bottom: 3px solid #388bfd; padding-bottom: 10px; }
h2 { color: #388bfd; margin-top: 30px; }
h3 { color: #1c2333; }
table { width: 100%; border-collapse: collapse; margin: 15px 0; }
th { background: #1c2333; color: white; padding: 10px; text-align: left; }
td { padding: 8px 10px; border-bottom: 1px solid #e1e4e8; }
tr:nth-child(even) { background: #f6f8fa; }
.warning { background: #fff3cd; border-left: 4px solid #ffc107; padding: 12px; margin: 15px 0; }
.critical { background: #f8d7da; border-left: 4px solid #e94560; padding: 12px; margin: 15px 0; }
.info { background: #d1ecf1; border-left: 4px solid #388bfd; padding: 12px; margin: 15px 0; }
code { background: #f0f0f0; padding: 2px 6px; border-radius: 3px; font-family: 'JetBrains Mono', monospace; }
pre { background: #0d1117; color: #e6edf3; padding: 16px; border-radius: 6px; overflow-x: auto; }
.footer { margin-top: 40px; padding-top: 20px; border-top: 1px solid #e1e4e8; color: #666; font-size: 12px; }
</style>
</head>
<body>
<h1>🛡️ Arkive Disaster Recovery Plan</h1>
<p><strong>Server:</strong> {{ hostname }}<br>
<strong>Generated:</strong> {{ generated_at }}<br>
<strong>Platform:</strong> {{ platform }}</p>

<div class="critical">
<strong>⚠️ CRITICAL:</strong> Store this document securely. It contains the information needed to restore your entire server from scratch.
</div>

<h2>1. Restic Repository Access</h2>
<div class="warning">
<strong>Encryption Password:</strong> Your restic repository is encrypted. You MUST have the encryption password to restore any data. If you lose this password, your backups are permanently inaccessible.
</div>

<h2>2. Storage Targets</h2>
<table>
<tr><th>Name</th><th>Type</th><th>Snapshots</th><th>Size</th></tr>
{% for target in targets %}
<tr>
<td>{{ target.name }}</td>
<td>{{ target.type }}</td>
<td>{{ target.snapshot_count }}</td>
<td>{{ target.total_size_display }}</td>
</tr>
{% endfor %}
</table>

<h2>3. Backed Up Databases</h2>
<table>
<tr><th>Container</th><th>Type</th><th>Database</th><th>Restore Command</th></tr>
{% for db in databases %}
<tr>
<td>{{ db.container_name }}</td>
<td>{{ db.db_type }}</td>
<td>{{ db.db_name }}</td>
<td><code>{{ db.restore_cmd }}</code></td>
</tr>
{% endfor %}
</table>

<h2>4. Restore Procedure</h2>
<h3>Step 1: Install Arkive on new server</h3>
<pre>docker run -d \\
  --name arkive \\
  -v /mnt/user/appdata/arkive:/config \\
  -v /var/run/docker.sock:/var/run/docker.sock:ro \\
  -p 8200:8200 \\
  islamdiaa/arkive:latest</pre>

<h3>Step 2: Configure storage target</h3>
<p>Add the same storage target(s) used for backups via the Arkive UI.</p>

<h3>Step 3: List available snapshots</h3>
<p>restic asks for the encryption password (hence <code>-it</code>).</p>
<pre>docker exec -it arkive restic -r {{ targets[0].repo_path if targets else 'rclone:TARGET:arkive-backups' }} snapshots</pre>

<h3>Step 4: Restore database dumps</h3>
<pre>docker exec -it arkive restic -r {{ targets[0].repo_path if targets else 'rclone:TARGET:arkive-backups' }} restore SNAPSHOT_ID --target /config/restore/</pre>

<h3>Step 5: Restore each database</h3>
<p>Recreate each database container first (same image and environment as before), then run these
commands on the host from the restored dump directory: the Arkive config folder's
<code>restore/config/dumps</code> (e.g. <code>cd /mnt/user/appdata/arkive/restore/config/dumps</code>).
For Postgres, restore the roles before that server's databases. For MariaDB/MySQL, restore the
users and grants after all of that server's databases (table grants need the tables); the server's
own <code>root</code> account is not in that dump and keeps the new container's password.</p>
{% for db in databases %}
<p><strong>{{ db.container_name }} ({{ db.db_type }}):</strong></p>
<pre>{{ db.full_restore_cmd }}</pre>
{% endfor %}

{% if flash_available %}
<h3>Step 6: Restore Flash Config (Unraid)</h3>
<pre>tar -xf /config/restore/config/dumps/flash_TIMESTAMP.tar -C /boot/config/</pre>
<p>Older backups may be named <code>flash_TIMESTAMP.tar.gz</code>; the same <code>tar -xf</code> command auto-detects compression.</p>
{% endif %}

<h2>5. Container Inventory</h2>
<table>
<tr><th>Container</th><th>Image</th><th>Status</th><th>Priority</th></tr>
{% for container in containers %}
<tr>
<td>{{ container.name }}</td>
<td>{{ container.image }}</td>
<td>{{ container.status }}</td>
<td>{{ container.priority }}</td>
</tr>
{% endfor %}
</table>

<h2>6. Watched Directories</h2>
<table>
<tr><th>Path</th><th>Label</th></tr>
{% for dir in directories %}
<tr><td>{{ dir.path }}</td><td>{{ dir.label }}</td></tr>
{% endfor %}
</table>

<div class="footer">
Generated by Arkive v{{ version }} | {{ generated_at }}
</div>
</body>
</html>
"""


class RestorePlanGenerator:
    """Generates restore plan PDF."""

    def __init__(self, config: ArkiveConfig):
        self.config = config

    async def generate(self) -> str:
        """Generate restore plan HTML and convert to PDF. Returns PDF path."""
        from app import __version__

        async with aiosqlite.connect(self.config.db_path) as db:
            db.row_factory = aiosqlite.Row

            # Targets
            cursor = await db.execute("SELECT * FROM storage_targets WHERE enabled = 1")
            targets_raw = await cursor.fetchall()
            targets = []
            for t in targets_raw:
                t = dict(t)
                size = t.get("total_size_bytes", 0)
                t["total_size_display"] = self._format_bytes(size)
                t["config"] = decrypt_config(t.get("config", "{}"), str(self.config.config_dir))
                t["repo_path"] = self._repo_path(t)
                targets.append(t)

            # Containers
            cursor = await db.execute("SELECT * FROM discovered_containers ORDER BY priority")
            containers = [dict(c) for c in await cursor.fetchall()]

            # Directories
            cursor = await db.execute("SELECT * FROM watched_directories WHERE enabled = 1")
            directories = [dict(d) for d in await cursor.fetchall()]

            # Platform
            cursor = await db.execute("SELECT value FROM settings WHERE key = 'platform'")
            platform_row = await cursor.fetchone()
            platform = platform_row["value"] if platform_row else "linux"

        # Build database restore commands
        databases = []
        seen_databases: set[tuple] = set()
        for c in containers:
            dbs = (
                json.loads(c.get("databases", "[]")) if isinstance(c.get("databases"), str) else c.get("databases", [])
            )
            for d in dbs:
                if isinstance(d, dict):
                    db_type = d.get("db_type", "")
                    db_name = d.get("db_name", "")
                    container_name = d.get("container_name", c.get("name", ""))
                    # A companion DB is listed under both the app container and
                    # the DB container; describe it once.
                    key = (container_name, db_type, db_name, d.get("host_path"))
                    if key in seen_databases:
                        continue
                    seen_databases.add(key)
                    if db_type == "postgres" and (container_name, "globals") not in seen_databases:
                        # Roles first, so the apps' login roles exist before their databases.
                        seen_databases.add((container_name, "globals"))
                        globals_cmd, globals_full = self._get_globals_restore_commands(container_name)
                        databases.append(
                            {
                                "container_name": container_name,
                                "db_type": db_type,
                                "db_name": "roles (pg_dumpall --globals-only)",
                                "restore_cmd": globals_cmd,
                                "full_restore_cmd": globals_full,
                            }
                        )
                    restore_cmd, full_cmd = self._get_restore_commands(
                        db_type,
                        db_name,
                        container_name,
                        d.get("host_path"),
                    )
                    databases.append(
                        {
                            "container_name": container_name,
                            "db_type": db_type,
                            "db_name": db_name,
                            "restore_cmd": restore_cmd,
                            "full_restore_cmd": full_cmd,
                        }
                    )

        databases = self._with_accounts_steps(databases)

        env = Environment(autoescape=select_autoescape(["html"]))
        template = env.from_string(RESTORE_PLAN_TEMPLATE)
        html = template.render(
            hostname=socket.gethostname(),
            generated_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
            platform=platform,
            version=__version__,
            targets=targets,
            databases=databases,
            containers=containers,
            directories=directories,
            flash_available=platform == "unraid",
        )

        # Write HTML (atomically — a concurrent download may be streaming it)
        html_path = str(self.config.config_dir / "restore-plan.html")
        await asyncio.to_thread(self._atomic_write_text, html_path, html)

        # Convert to PDF. WeasyPrint is CPU-heavy and synchronous, so render in a
        # worker thread into a unique temp file and atomically swap it in.
        pdf_path = str(self.config.config_dir / "restore-plan.pdf")
        try:
            await asyncio.to_thread(self._render_pdf, html, pdf_path)
        except Exception as e:
            logger.warning("PDF generation failed (WeasyPrint): %s — falling back to HTML", e)
            pdf_path = html_path

        return pdf_path

    @staticmethod
    def _temp_path_next_to(path: str, suffix: str) -> str:
        directory = os.path.dirname(path) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".restore-plan.", suffix=suffix)
        os.close(fd)
        return tmp_path

    @classmethod
    def _atomic_write_text(cls, path: str, content: str) -> None:
        tmp_path = cls._temp_path_next_to(path, ".html.tmp")
        try:
            Path(tmp_path).write_text(content)
            os.chmod(tmp_path, 0o644)
            os.replace(tmp_path, path)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    @classmethod
    def _render_pdf(cls, html: str, pdf_path: str) -> None:
        from weasyprint import HTML

        tmp_path = cls._temp_path_next_to(pdf_path, ".pdf.tmp")
        try:
            HTML(string=html).write_pdf(tmp_path)
            os.chmod(tmp_path, 0o644)
            os.replace(tmp_path, pdf_path)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def _repo_path(self, target: dict) -> str:
        """Return the operator-facing restic repository path for a target."""
        return build_repo_path(target)

    @staticmethod
    def _dump_glob(
        container: str, db_type: str, db_name: str, ext: str, host_path: str | None = None, kind: str = "database"
    ) -> str:
        """Glob for a dump as DBDumper names it: <dump_prefix>_<UTC timestamp><ext>."""
        return f"{dump_prefix(container, db_type, db_name, host_path, kind=kind)}_[0-9]*{ext}"

    @staticmethod
    def _legacy_note(container: str, label: str, ext: str) -> str:
        """Where dumps written before file names carried an identity hash live."""
        return f"\n# dumps from Arkive 0.3 and earlier: {safe_name(container)}_{safe_name(label)}_[0-9]*{ext}"

    @staticmethod
    def _plain_or_gzip(glob: str, ext: str, restore: str) -> str:
        """Restore instructions for a dump written plain (``ext``) or gzipped (``ext``.gz),
        depending on the dump_compression setting when it was taken.

        The dump is piped in (``cat glob |``) rather than redirected: only bash
        expands a glob in a ``< glob`` redirection, sh/ash/dash look for a file
        literally named ``..._[0-9]*.sql``.
        """
        return (
            f"# plain dump ({ext}):\ncat {glob} | {restore}\n# gzip dump ({ext}.gz):\ngunzip -c {glob}.gz | {restore}"
        )

    @staticmethod
    def _psql_restore(container: str) -> str:
        """psql as the container's own bootstrap superuser: POSTGRES_USER is
        often not "postgres" (and then no role of that name exists)."""
        return f"docker exec -i {container} sh -c 'exec psql -U \"${{POSTGRES_USER:-postgres}}\" -d postgres'"

    @staticmethod
    def _mysql_restore(container: str) -> str:
        """The server's own client as root: MariaDB 11+ images have no "mysql"
        binary, MySQL images no "mariadb", and root needs its password.

        ``-p`` is passed only when a root password is set. A bare ``-p``
        (MYSQL_ALLOW_EMPTY_PASSWORD setups) makes the client ask for one, and
        with no TTY it reads the "password" from stdin: the dump's first line.

        The password is left out as well when the server refuses it and lets
        root in without one. The linuxserver image sets servers up that way:
        MYSQL_ROOT_PASSWORD goes to root@'%', and root@localhost, which a
        client inside the container is, has none. The two test logins read
        nothing from stdin, so the dump reaches the last command whole.
        """
        return (
            f"docker exec -i {container} sh -c "
            '\'c="$(command -v mariadb || command -v mysql)"; '
            'p="${MARIADB_ROOT_PASSWORD:-$MYSQL_ROOT_PASSWORD}"; '
            'if [ -n "$p" ] && ! "$c" -uroot "-p$p" -e "SELECT 1" </dev/null >/dev/null 2>&1 '
            '&& "$c" -uroot -e "SELECT 1" </dev/null >/dev/null 2>&1; then p=; fi; '
            'exec "$c" -uroot ${p:+"-p$p"}\''
        )

    @staticmethod
    def _redis_restore(container: str, glob: str) -> str:
        """POSIX sh that puts the newest Redis dump matching ``glob`` in place.

        The plan is written without asking Redis anything, so the steps find
        out what they need before stopping it: the data folder, file names
        and whether the append-only file is on from ``CONFIG GET`` while it
        runs (with REDIS_PASSWORD when the container has one), otherwise the
        redis image's defaults (/data, dump.rdb), the container's command line
        (``--appendonly yes``) and append-only files already in the folder;
        the data folder on the server from the container's mount of it; the
        Redis version (7+ keeps the append-only file in a folder) from its
        image. The commands that change files are the ones guided restore
        prints (redis_swap.py). Everything runs in a subshell, so a failed
        check stops the steps without closing the terminal.
        """
        d, rdb = '"$D/$F"', '"$R"'
        aof_dir, aof_file = '"$D/$AD"', '"$D/$AF"'
        lines = [
            "# Redis reads its data file when it starts and writes it as it stops, so the file is replaced while",
            "# the container is stopped. With the append-only file on, Redis loads that instead (moving it aside",
            "# alone makes Redis start empty), so it is rebuilt from the dump. Assumes the data folder is a volume",
            "# or bind mount; Restore > Restore a database shows the same steps with this server's exact paths.",
            "(set -e",
            f"C={container}",
            f"R=$(ls {glob} | tail -n 1)",
            '[ -n "$R" ] || { echo "no Redis dump here" >&2; exit 1; }',
            'cfg() { docker exec "$C" sh -c \'[ -z "$REDIS_PASSWORD" ] || export REDISCLI_AUTH="$REDIS_PASSWORD"; '
            'exec redis-cli CONFIG GET "$1"\' sh "$1" 2>/dev/null | awk -v k="$1" \'NR == 1 && $0 != k { exit } '
            "NR == 2 { print }'; }",
            "DIR=$(cfg dir); F=$(cfg dbfilename); AOF=$(cfg appendonly); AD=$(cfg appenddirname); AF=$(cfg appendfilename)",
            "DIR=${DIR:-/data}; F=${F:-dump.rdb}; AD=${AD:-appendonlydir}; AF=${AF:-appendonly.aof}",
            'D=$(docker inspect -f "{{range .Mounts}}{{if eq .Destination \\"$DIR\\"}}{{.Source}}{{end}}{{end}}" "$C")',
            '[ -n "$D" ] || { echo "$DIR in $C is not a volume or bind mount; copy the dump in with docker cp" >&2; exit 1; }',
            'if [ -z "$AOF" ]; then',
            "  if docker inspect -f '{{json .Config.Cmd}}' \"$C\" | grep -Eq 'appendonly(\",\"| +)yes' \\",
            '    || [ -e "$D/$AD" ] || [ -e "$D/$AF" ]; then AOF=yes; else AOF=no; fi',
            "fi",
            'V=$(docker run --rm --network none --entrypoint redis-server "$(docker inspect -f \'{{.Image}}\' "$C")" '
            "--version | sed -n 's/.* v=\\([0-9]*\\)\\..*/\\1/p')",
            '[ "$AOF" != yes ] || [ -n "$V" ] || { echo "cannot tell the Redis version of $C" >&2; exit 1; }',
            'docker stop "$C"',
            'O=$(stat -c %u:%g "$D/$F" 2>/dev/null || stat -c %u:%g "$D")',
            redis_swap.keep_copy(d),
            f"cp {rdb} {d}",
            'if [ "$AOF" = yes ] && [ "$V" -ge 7 ]; then',
            f"  {redis_swap.move_aside(aof_dir)}",
            "  "
            + redis_swap.aof_folder_from_rdb(
                rdb, aof_dir, '"$AF.1.base.rdb"', '"$D/$AD/$AF.1.base.rdb"', '"$D/$AD/$AF.manifest"'
            ),
            f'  chown -R "$O" {d} {aof_dir}',
            'elif [ "$AOF" = yes ]; then',
            f"  {redis_swap.move_aside(aof_file)}",
            f"  {redis_swap.aof_file_from_rdb(rdb, aof_file)}",
            f'  chown "$O" {d} {aof_file}',
            "else",
            f'  chown "$O" {d}',
            "fi",
            'docker start "$C")',
        ]
        return "\n".join(lines)

    def _get_globals_restore_commands(self, container: str) -> tuple[str, str]:
        """Restore commands for a Postgres cluster's roles (run before the database dumps)."""
        short = 'psql -U "$POSTGRES_USER" -d postgres < globals.sql  (restore before the databases)'
        glob = self._dump_glob(container, "postgres", GLOBALS_DB_NAME, ".sql", kind="globals")
        return short, self._plain_or_gzip(glob, ".sql", self._psql_restore(container))

    def _with_accounts_steps(self, databases: list[dict]) -> list[dict]:
        """Insert each MariaDB/MySQL server's accounts step after its last database.

        Table and column grants need their tables, so the users and grants
        are restored once every database of that server is back.
        """
        last: dict[str, int] = {}
        for index, entry in enumerate(databases):
            if entry["db_type"] in ("mariadb", "mysql"):
                last[entry["container_name"]] = index
        insert_after = {index: container for container, index in last.items()}
        ordered: list[dict] = []
        for index, entry in enumerate(databases):
            ordered.append(entry)
            container = insert_after.get(index)
            if container is not None:
                short, full = self._get_accounts_restore_commands(container)
                ordered.append(
                    {
                        "container_name": container,
                        "db_type": entry["db_type"],
                        "db_name": ACCOUNTS_STEP_LABEL,
                        "restore_cmd": short,
                        "full_restore_cmd": full,
                    }
                )
        return ordered

    def _get_accounts_restore_commands(self, container: str) -> tuple[str, str]:
        """Restore commands for a MariaDB/MySQL server's users and grants (after its databases)."""
        short = "mariadb -u root -p < accounts.sql  (MySQL: mysql; after this server's databases)"
        glob = self._dump_glob(container, "mariadb", ACCOUNTS_DB_NAME, ".sql", kind=ACCOUNTS_KIND)
        # The dump is missing when Arkive had no root password for the server
        # (recorded as skipped in the backup run): say so instead of a cat
        # error, and still report a failed load through the exit status.
        missing = (
            f"No users-and-grants dump of {container} in this restore: Arkive had no root password "
            "for this server, see the backup run. Recreate its users by hand."
        )
        full = (
            "# loads the plain (.sql) or gzip (.sql.gz) dump, whichever is there\n"
            'found=""; failed=""\n'
            f"for f in {glob} {glob}.gz; do\n"
            '  [ -e "$f" ] || continue\n'
            "  found=1\n"
            '  case "$f" in *.gz) gunzip -c "$f" ;; *) cat "$f" ;; esac | '
            f"{self._mysql_restore(container)} || failed=1\n"
            "done\n"
            f'[ -n "$found" ] || echo {shlex.quote(missing)}\n'
            '[ -z "$failed" ]'
        )
        return short, full

    def _get_restore_commands(
        self, db_type: str, db_name: str, container: str, host_path: str | None = None
    ) -> tuple[str, str]:
        """Get restore commands for a database type.

        Logical dumps are plain (``.sql``, ``.archive``) or gzipped (``.gz``)
        depending on the dump_compression setting; both forms are shown, plus
        the file name used before dump names carried an identity hash.
        """
        if db_type == "postgres":
            short = 'psql -U "$POSTGRES_USER" -d postgres < dump.sql  (gzip: gunzip -c dump.sql.gz | psql ...)'
            glob = self._dump_glob(container, db_type, db_name, ".sql")
            return short, (
                self._plain_or_gzip(glob, ".sql", self._psql_restore(container))
                + self._legacy_note(container, db_name, ".sql.gz")
            )
        elif db_type == "sqlite":
            # The dump is a complete database file. Leftover -wal/-shm files of
            # the old database must go: SQLite would replay the stale
            # write-ahead log over the restored file.
            path = shlex.quote(host_path) if host_path else f"/path/to/{shlex.quote(db_name)}"
            short = f"stop {container}, delete {db_name}-wal/-shm, copy the dump over {db_name}, start {container}"
            glob = self._dump_glob(container, db_type, db_name, ".sqlite3", host_path)
            full = (
                f"docker stop {container}\n"
                f"rm -f {path}-wal {path}-shm {path}-journal\n"
                f"cp {glob} {path}\n"
                f"docker start {container}"
            ) + self._legacy_note(container, db_name, ".sqlite3")
            return short, full
        elif db_type in ("mariadb", "mysql"):
            short = "mariadb -u root -p < dump.sql  (MySQL: mysql; gzip: gunzip -c dump.sql.gz | ...)"
            restore = self._mysql_restore(container)
            glob = self._dump_glob(container, db_type, db_name, ".sql")
            return short, (
                self._plain_or_gzip(glob, ".sql", restore) + self._legacy_note(container, db_name, ".sql.gz")
            )
        elif db_type == "mongodb":
            short = "mongorestore --archive < dump.archive  (gzip: gunzip -c dump.archive.gz | mongorestore --archive)"
            restore = f"docker exec -i {container} mongorestore --archive"
            glob = self._dump_glob(container, db_type, db_name, ".archive")
            return short, (
                self._plain_or_gzip(glob, ".archive", restore) + self._legacy_note(container, db_name, ".archive.gz")
            )
        elif db_type == "redis":
            short = (
                "stop the Redis container, copy the dump over its data file (rebuilding the append-only file when it "
                "is on), start it"
            )
            glob = self._dump_glob(container, db_type, db_name or "redis", ".rdb")
            return short, self._redis_restore(container, glob) + self._legacy_note(container, "redis", ".rdb")
        return "See documentation", "See documentation"

    def _format_bytes(self, size: int) -> str:
        for unit in ["B", "KB", "MB", "GB", "TB"]:
            if size < 1024:
                return f"{size:.1f} {unit}"
            size /= 1024
        return f"{size:.1f} PB"
