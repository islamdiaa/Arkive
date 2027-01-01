"""SQLite database initialization and schema management."""

import logging
from pathlib import Path

import aiosqlite

logger = logging.getLogger("arkive.database")

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
INSERT OR IGNORE INTO schema_version (version) VALUES (1);

CREATE TABLE IF NOT EXISTS backup_jobs (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT 'full',
    schedule TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    targets TEXT NOT NULL DEFAULT '[]',
    directories TEXT NOT NULL DEFAULT '[]',
    exclude_patterns TEXT NOT NULL DEFAULT '[]',
    include_databases INTEGER NOT NULL DEFAULT 1,
    include_flash INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS storage_targets (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    config TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'unknown',
    last_tested TEXT,
    snapshot_count INTEGER NOT NULL DEFAULT 0,
    total_size_bytes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS job_runs (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES backup_jobs(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'running',
    trigger TEXT NOT NULL DEFAULT 'scheduled',
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    completed_at TEXT,
    duration_seconds INTEGER,
    databases_discovered INTEGER DEFAULT 0,
    databases_dumped INTEGER DEFAULT 0,
    databases_failed INTEGER DEFAULT 0,
    flash_backed_up INTEGER DEFAULT 0,
    flash_size_bytes INTEGER DEFAULT 0,
    total_size_bytes INTEGER DEFAULT 0,
    error_message TEXT
);

CREATE INDEX IF NOT EXISTS idx_job_runs_job_id ON job_runs(job_id);
CREATE INDEX IF NOT EXISTS idx_job_runs_started_at ON job_runs(started_at DESC);

CREATE TABLE IF NOT EXISTS restore_runs (
    id TEXT PRIMARY KEY,
    target_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    paths TEXT NOT NULL DEFAULT '[]',
    restore_to TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    completed_at TEXT,
    duration_seconds INTEGER,
    error_message TEXT
);

CREATE INDEX IF NOT EXISTS idx_restore_runs_started_at ON restore_runs(started_at DESC);

CREATE TABLE IF NOT EXISTS job_run_targets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES job_runs(id) ON DELETE CASCADE,
    target_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    snapshot_id TEXT,
    upload_bytes INTEGER DEFAULT 0,
    duration_seconds INTEGER DEFAULT 0,
    error TEXT
);

CREATE INDEX IF NOT EXISTS idx_job_run_targets_run_id ON job_run_targets(run_id);

CREATE TABLE IF NOT EXISTS job_run_databases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES job_runs(id) ON DELETE CASCADE,
    container_name TEXT NOT NULL,
    db_type TEXT NOT NULL,
    db_name TEXT,
    dump_size_bytes INTEGER DEFAULT 0,
    integrity_check TEXT DEFAULT 'skipped',
    status TEXT NOT NULL DEFAULT 'pending',
    host_path TEXT,
    error TEXT
);

CREATE INDEX IF NOT EXISTS idx_job_run_databases_run_id ON job_run_databases(run_id);

CREATE TABLE IF NOT EXISTS snapshots (
    id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    full_id TEXT NOT NULL,
    time TEXT NOT NULL,
    hostname TEXT,
    paths TEXT NOT NULL DEFAULT '[]',
    tags TEXT NOT NULL DEFAULT '[]',
    size_bytes INTEGER DEFAULT 0,
    cached_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    PRIMARY KEY (id, target_id)
);

CREATE INDEX IF NOT EXISTS idx_snapshots_time ON snapshots(time DESC);

CREATE TABLE IF NOT EXISTS activity_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,
    action TEXT NOT NULL,
    message TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '{}',
    severity TEXT NOT NULL DEFAULT 'info',
    timestamp TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_activity_log_timestamp ON activity_log(timestamp DESC);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    encrypted INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS notification_channels (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    config TEXT NOT NULL DEFAULT '{}',
    events TEXT NOT NULL DEFAULT '[]',
    last_sent TEXT,
    last_status TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS discovered_containers (
    name TEXT PRIMARY KEY,
    image TEXT,
    status TEXT,
    ports TEXT NOT NULL DEFAULT '[]',
    mounts TEXT NOT NULL DEFAULT '[]',
    databases TEXT NOT NULL DEFAULT '[]',
    profile TEXT,
    priority TEXT DEFAULT 'medium',
    compose_project TEXT,
    last_scanned TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS watched_directories (
    id TEXT PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL,
    exclude_patterns TEXT NOT NULL DEFAULT '[]',
    enabled INTEGER NOT NULL DEFAULT 1,
    size_bytes INTEGER,
    file_count INTEGER,
    last_scanned TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS size_history (
    date TEXT NOT NULL,
    target_id TEXT NOT NULL,
    total_size_bytes INTEGER NOT NULL,
    snapshot_count INTEGER NOT NULL,
    PRIMARY KEY (date, target_id)
);

-- Guided restores: one database loaded back into its running container from a
-- snapshot (or, kind 'undo', from the safety dump taken first). A new table,
-- so it is created here on every start rather than by a numbered migration,
-- which other branches could also claim. Like every table above, this
-- definition is frozen: later column changes go in MIGRATIONS.
CREATE TABLE IF NOT EXISTS guided_restores (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'restore',
    parent_id TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    phase TEXT,
    method TEXT NOT NULL,
    container_name TEXT NOT NULL,
    db_type TEXT NOT NULL,
    db_name TEXT NOT NULL,
    host_path TEXT,
    target_id TEXT,
    snapshot_id TEXT,
    dump_file TEXT,
    dump_size_bytes INTEGER NOT NULL DEFAULT 0,
    work_dir TEXT,
    safety_dump_path TEXT,
    safety_dump_size_bytes INTEGER NOT NULL DEFAULT 0,
    database_changed INTEGER,
    db_owner TEXT,
    stop_containers TEXT NOT NULL DEFAULT '[]',
    stopped_containers TEXT NOT NULL DEFAULT '[]',
    steps TEXT NOT NULL DEFAULT '[]',
    instructions TEXT NOT NULL DEFAULT '[]',
    warnings TEXT NOT NULL DEFAULT '[]',
    bytes_done INTEGER NOT NULL DEFAULT 0,
    bytes_total INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    completed_at TEXT,
    duration_seconds INTEGER
);
CREATE INDEX IF NOT EXISTS idx_guided_restores_started ON guided_restores(started_at DESC);
"""


# Each entry is a list of SQL statements for that version.
# Version 1 is the baseline — already applied on first install via SCHEMA_SQL.
MIGRATIONS: dict[int, list[str]] = {
    # 1: baseline, applied by init_db
    2: [
        """CREATE TABLE IF NOT EXISTS restore_runs (
            id TEXT PRIMARY KEY,
            target_id TEXT NOT NULL,
            snapshot_id TEXT NOT NULL,
            paths TEXT NOT NULL DEFAULT '[]',
            restore_to TEXT,
            status TEXT NOT NULL DEFAULT 'running',
            started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            completed_at TEXT,
            duration_seconds INTEGER,
            error_message TEXT
        )""",
        "CREATE INDEX IF NOT EXISTS idx_restore_runs_started_at ON restore_runs(started_at DESC)",
    ],
    3: [
        """CREATE TABLE IF NOT EXISTS verification_runs (
            id TEXT PRIMARY KEY,
            target_id TEXT NOT NULL REFERENCES storage_targets(id) ON DELETE CASCADE,
            started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            completed_at TEXT,
            status TEXT NOT NULL DEFAULT 'running',
            trust_score INTEGER DEFAULT 0,
            files_checked INTEGER DEFAULT 0,
            files_passed INTEGER DEFAULT 0,
            databases_checked INTEGER DEFAULT 0,
            databases_passed INTEGER DEFAULT 0,
            restic_check_passed INTEGER DEFAULT 0,
            error_message TEXT
        )""",
        """CREATE INDEX IF NOT EXISTS idx_verification_runs_target_started
            ON verification_runs(target_id, started_at DESC)""",
    ],
    4: [
        "CREATE INDEX IF NOT EXISTS idx_snapshots_target_id ON snapshots(target_id)",
        "CREATE INDEX IF NOT EXISTS idx_activity_log_type ON activity_log(type, timestamp DESC)",
        "CREATE INDEX IF NOT EXISTS idx_job_runs_job_started ON job_runs(job_id, started_at DESC)",
        # The 5-minute target health check used to write an activity entry on
        # every run (~290/day), drowning real events. It now only records
        # status changes; drop the routine entries.
        "DELETE FROM activity_log WHERE type = 'system' AND action = 'health_check'",
        # Foreign keys were never enabled on runtime connections, so deleting a
        # job or target left orphans behind. Cascades work now; clean up old ones.
        "DELETE FROM job_run_targets WHERE run_id NOT IN (SELECT id FROM job_runs)",
        "DELETE FROM job_run_databases WHERE run_id NOT IN (SELECT id FROM job_runs)",
        "DELETE FROM verification_runs WHERE target_id NOT IN (SELECT id FROM storage_targets)",
    ],
    5: [
        # Restore drills: database dumps are restored from a snapshot and loaded
        # into a throwaway instance to prove they actually restore.
        """CREATE TABLE IF NOT EXISTS restore_drills (
            id TEXT PRIMARY KEY,
            trigger TEXT NOT NULL DEFAULT 'scheduled',
            status TEXT NOT NULL DEFAULT 'running',
            target_id TEXT,
            snapshot_id TEXT,
            started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            completed_at TEXT,
            duration_seconds INTEGER,
            databases_tested INTEGER NOT NULL DEFAULT 0,
            databases_passed INTEGER NOT NULL DEFAULT 0,
            databases_failed INTEGER NOT NULL DEFAULT 0,
            error_message TEXT
        )""",
        "CREATE INDEX IF NOT EXISTS idx_restore_drills_started ON restore_drills(started_at DESC)",
        """CREATE TABLE IF NOT EXISTS restore_drill_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            drill_id TEXT NOT NULL REFERENCES restore_drills(id) ON DELETE CASCADE,
            container_name TEXT NOT NULL,
            db_type TEXT NOT NULL,
            db_name TEXT,
            dump_file TEXT,
            dump_size_bytes INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL,
            detail TEXT,
            duration_seconds REAL NOT NULL DEFAULT 0
        )""",
        "CREATE INDEX IF NOT EXISTS idx_restore_drill_results_drill ON restore_drill_results(drill_id)",
        """CREATE INDEX IF NOT EXISTS idx_restore_drill_results_db
            ON restore_drill_results(container_name, db_name)""",
        # Channels that asked for backup failures also want to hear about the
        # failure modes that were added alongside them.
        *[
            f"""UPDATE notification_channels
                SET events = json_insert(events, '$[#]', '{event}')
                WHERE json_valid(events)
                  AND EXISTS (SELECT 1 FROM json_each(notification_channels.events)
                              WHERE value = 'backup.failed')
                  AND NOT EXISTS (SELECT 1 FROM json_each(notification_channels.events)
                                  WHERE value = '{event}')"""  # nosec B608 - constant event names
            for event in ("backup.stale", "drill.failed", "verification.failed", "target.error")
        ],
    ],
    6: [
        # Partial runs used to be sent as backup.failed; they now have their
        # own event. Keep channels that wanted failures hearing about them.
        """UPDATE notification_channels
            SET events = json_insert(events, '$[#]', 'backup.partial')
            WHERE json_valid(events)
              AND EXISTS (SELECT 1 FROM json_each(notification_channels.events)
                          WHERE value = 'backup.failed')
              AND NOT EXISTS (SELECT 1 FROM json_each(notification_channels.events)
                              WHERE value = 'backup.partial')""",
        # Whether a run's container discovery worked (NULL: not attempted or
        # recorded before this column). A failed discovery records zero
        # databases, which must not read as "this system has no databases".
        "ALTER TABLE job_runs ADD COLUMN discovery_ok INTEGER",
    ],
    7: [
        # "No offsite copy" (backup.no_offsite) is a new event; channels that
        # asked for backup failures hear about it too, as in migrations 5 and 6.
        """UPDATE notification_channels
            SET events = json_insert(events, '$[#]', 'backup.no_offsite')
            WHERE json_valid(events)
              AND EXISTS (SELECT 1 FROM json_each(notification_channels.events)
                          WHERE value = 'backup.failed')
              AND NOT EXISTS (SELECT 1 FROM json_each(notification_channels.events)
                              WHERE value = 'backup.no_offsite')""",
    ],
    8: [
        # Per-database health. job_run_databases could not tell apart two
        # databases with the same container and name (same-basename SQLite
        # files) and only knew when the run started, not when each dump was
        # taken. db_key is the database identity (dump_prefix, the same key
        # dump files and exclusions use; NULL on older rows, derived from the
        # dump file name when read); dumped_at is when the dump began, i.e.
        # the point in time it captures (NULL on older rows: the run start).
        # shrink_flagged is 1 when the run flagged this dump as a sharp
        # shrink, else NULL; flagged dumps never become the size baseline, so
        # a shrink keeps warning until the size returns or it is accepted.
        "ALTER TABLE job_run_databases ADD COLUMN db_key TEXT",
        "ALTER TABLE job_run_databases ADD COLUMN dumped_at TEXT",
        "ALTER TABLE job_run_databases ADD COLUMN shrink_flagged INTEGER",
        # Per-database history lookups (services/database_health.py), however
        # many runs there are: by identity, and by name for older rows.
        "CREATE INDEX IF NOT EXISTS idx_job_run_databases_key ON job_run_databases(db_key, status, shrink_flagged)",
        """CREATE INDEX IF NOT EXISTS idx_job_run_databases_legacy
            ON job_run_databases(container_name, status, shrink_flagged) WHERE db_key IS NULL""",
    ],
    9: [
        "ALTER TABLE job_run_targets ADD COLUMN stats TEXT",
    ],
    10: [
        # Before directory exclusions were honored, one-click suggestions
        # silently saved these exact sets. Clear them once, including disabled
        # directories, rather than shrink backups on upgrade. Match the whole
        # array regardless of order; leave custom and malformed values alone.
        """UPDATE watched_directories SET exclude_patterns = '[]'
           WHERE CASE WHEN json_valid(exclude_patterns) THEN
               CASE WHEN json_type(exclude_patterns) = 'array' THEN
                   (SELECT json_group_array(value) FROM (
                       SELECT value FROM json_each(watched_directories.exclude_patterns)
                       ORDER BY value
                   ))
               END
           END IN ('["*.log"]', '["*.log","cache/"]', '["*.log","cache/","thumbs/"]')""",
    ],
    11: [
        "ALTER TABLE restore_drills ADD COLUMN provider TEXT NOT NULL DEFAULT 'restic'",
        "ALTER TABLE restore_drills ADD COLUMN repository_id TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE restore_drills ADD COLUMN source TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE restore_drills ADD COLUMN export_path TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE restore_drills ADD COLUMN snapshot_at TEXT",
        "ALTER TABLE restore_drills ADD COLUMN export_run TEXT",
        "ALTER TABLE restore_drills ADD COLUMN export_at TEXT",
        "ALTER TABLE restore_drills ADD COLUMN locations TEXT NOT NULL DEFAULT '[]'",
        # History remains browsable across providers. Only the selected source counts as current evidence.
        """CREATE VIEW current_restore_drills AS
           SELECT rowid AS sequence, * FROM restore_drills
           WHERE provider = COALESCE((SELECT value FROM settings WHERE key='restore_drill_provider'), 'restic')
           AND (provider = 'restic' OR (
             repository_id = (SELECT value FROM settings WHERE key='external_restic_identity')
             AND source = json_array(
               (SELECT value FROM settings WHERE key='external_restic_primary'),
               COALESCE((SELECT value FROM settings WHERE key='external_restic_secondary'), ''),
               (SELECT value FROM settings WHERE key='external_restic_tag'),
               COALESCE((SELECT value FROM settings WHERE key='external_restic_host'), '')
             )
             AND export_path = (SELECT value FROM settings WHERE key='external_restic_export_path')
           ))""",
    ],
}


async def run_migrations(db_path: str | Path) -> int:
    """Apply pending schema migrations. Returns number of migrations applied."""
    db_path = Path(db_path)
    async with aiosqlite.connect(db_path) as db:
        await db.execute("BEGIN EXCLUSIVE")
        try:
            cursor = await db.execute("SELECT MAX(version) FROM schema_version")
            row = await cursor.fetchone()
            current = row[0] if row and row[0] is not None else 0
        except Exception as e:
            logger.warning("Could not read schema_version (fresh DB?): %s", e)
            current = 0

        pending = sorted(v for v in MIGRATIONS if v > current)
        if not pending:
            await db.execute("COMMIT")
            return 0

        for version in pending:
            try:
                for sql in MIGRATIONS[version]:
                    await db.execute(sql)
                await db.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
            except Exception as exc:
                await db.rollback()
                logger.error("Migration %d failed: %s", version, exc)
                raise RuntimeError(f"Migration {version} failed: {exc}") from exc
        await db.execute("COMMIT")

        return len(pending)


async def init_db(db_path: str | Path) -> Path:
    """Initialize the database with schema and WAL mode."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(db_path) as db:
        await db.executescript(SCHEMA_SQL)
        await db.commit()
    logger.info("Database initialized at %s", db_path)
    return db_path


async def flush_wal(db_path: str | Path) -> None:
    """Flush WAL on shutdown."""
    async with aiosqlite.connect(db_path) as db:
        await db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    logger.info("WAL flushed for %s", db_path)
