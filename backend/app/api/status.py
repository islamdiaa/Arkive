"""System status API routes — no auth required for healthcheck."""

import asyncio
import json
import logging
import shutil
import sqlite3
import time

import aiosqlite
from fastapi import APIRouter, Depends, Request

from app import __version__
from app.core.dependencies import get_db, request_has_valid_credentials
from app.models.status import StatusResponse
from app.services.backup_coverage import evaluate_backup_coverage
from app.services.db_dumper import server_dump_keys
from app.services.db_exclusions import excluded_identities
from app.services.db_exclusions import identity as db_identity
from app.services.freshness import evaluate_freshness
from app.services.host_identity import resolve_hostname
from app.services.offsite import docker_client_for, evaluate_offsite

logger = logging.getLogger("arkive.status")

router = APIRouter(prefix="/status", tags=["status"])

_start_time = time.time()

# Disk space thresholds (bytes)
_DISK_WARN_THRESHOLD = 500 * 1024 * 1024  # 500 MB
_DISK_CRIT_THRESHOLD = 100 * 1024 * 1024  # 100 MB


def _health_alias(overall_status: str) -> str:
    """Return the legacy dashboard-compatible health label."""
    return "healthy" if overall_status == "ok" else overall_status


def _get_next_backup(request: Request) -> str | None:
    """Return the soonest next backup time from the scheduler, or None."""
    try:
        scheduler = getattr(request.app.state, "scheduler", None)
        if scheduler is None:
            return None
        next_runs = scheduler.get_all_next_runs()
        if not next_runs:
            return None
        # get_all_next_runs() returns dict[str, str] of ISO strings
        return min(next_runs.values())
    except Exception:
        return None


def _check_scheduler_health(request: Request) -> dict:
    """Check if the scheduler is running."""
    scheduler = getattr(request.app.state, "scheduler", None)
    if scheduler is None:
        return {"ok": False, "message": "Scheduler not initialized"}
    inner = getattr(scheduler, "scheduler", None)
    if inner is None:
        return {"ok": False, "message": "APScheduler instance missing"}
    if not getattr(inner, "running", False):
        return {"ok": False, "message": "Scheduler not running"}
    return {"ok": True, "message": "running"}


def _check_disk_space(config_dir: str = "/config") -> dict:
    """Check available disk space on the config volume."""
    try:
        usage = shutil.disk_usage(config_dir)
        free_bytes = usage.free
        total_bytes = usage.total
        used_pct = round((usage.used / total_bytes) * 100, 1) if total_bytes > 0 else 0
        result = {
            "ok": True,
            "free_bytes": free_bytes,
            "total_bytes": total_bytes,
            "used_percent": used_pct,
            "message": f"{used_pct}% used, {free_bytes // (1024 * 1024)} MB free",
        }
        if free_bytes < _DISK_CRIT_THRESHOLD:
            result["ok"] = False
            result["message"] = f"CRITICAL: Only {free_bytes // (1024 * 1024)} MB free"
        elif free_bytes < _DISK_WARN_THRESHOLD:
            result["message"] = f"WARNING: Only {free_bytes // (1024 * 1024)} MB free"
        return result
    except Exception as e:
        return {"ok": False, "free_bytes": 0, "total_bytes": 0, "used_percent": 0, "message": f"Cannot check disk: {e}"}


def _targets_degrade_status(total: int, healthy: int, unchecked: int) -> bool:
    """Whether target health turns an otherwise ok status into ``degraded``.

    A target that has not had its first health check yet (status ``unknown``,
    for up to five minutes after it is added) is not known to be unhealthy:
    counting it made every new install report ``degraded`` right after setup.
    A check that fails sets ``error``, which does count.
    """
    return total > 0 and healthy + unchecked < total


def _check_binaries() -> dict:
    """Check that restic and rclone are available on PATH."""
    missing = []
    for binary in ["restic", "rclone"]:
        if not shutil.which(binary):
            missing.append(binary)
    if missing:
        return {"ok": False, "message": f"Missing binaries: {', '.join(missing)}"}
    return {"ok": True, "message": "restic and rclone available"}


async def _fetch_setting(db: aiosqlite.Connection, key: str) -> str | None:
    """Return a setting value, tolerating first-boot schema races."""
    try:
        cursor = await db.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = await cursor.fetchone()
    except (sqlite3.OperationalError, aiosqlite.OperationalError):
        return None
    return row["value"] if row and row["value"] is not None else None


async def recovery_kit_confirmed(db: aiosqlite.Connection) -> bool:
    """True once the user confirmed saving a recovery kit generated after the
    current encryption password was set."""
    try:
        cursor = await db.execute(
            "SELECT key, value, updated_at FROM settings "
            "WHERE key IN ('recovery_kit_confirmed_at', 'encryption_password')"
        )
        rows = {row[0]: (row[1], row[2]) for row in await cursor.fetchall()}
    except (sqlite3.OperationalError, aiosqlite.OperationalError):
        return False
    confirmed = rows.get("recovery_kit_confirmed_at")
    if not confirmed or not confirmed[0]:
        return False
    password = rows.get("encryption_password")
    return not password or (password[1] or "") <= confirmed[0]


async def latest_drill(db: aiosqlite.Connection) -> dict | None:
    """Most recent finished restore drill, or None."""
    try:
        cursor = await db.execute(
            """SELECT id, status, started_at, completed_at, databases_tested,
                      databases_passed, databases_failed
               FROM restore_drills
               WHERE status != 'running'
               ORDER BY started_at DESC, rowid DESC
               LIMIT 1"""
        )
        row = await cursor.fetchone()
    except (sqlite3.OperationalError, aiosqlite.OperationalError):
        return None
    if not row:
        return None
    keys = ("id", "status", "started_at", "completed_at", "databases_tested", "databases_passed", "databases_failed")
    return {key: row[i] for i, key in enumerate(keys)}


async def _check_db_health(db: aiosqlite.Connection) -> dict:
    """Check DB connectivity with a simple query."""
    try:
        cursor = await db.execute("SELECT 1")
        await cursor.fetchone()
        return {"ok": True, "message": "connected"}
    except Exception as e:
        return {"ok": False, "message": f"DB error: {e}"}


async def compute_trust_score(db: aiosqlite.Connection) -> int:
    """Compute overall trust score from latest per-target verification runs.

    Returns the average score of the most recent completed run per target,
    or 0 when no completed runs exist. Shared by status and verification APIs.
    """
    try:
        # Latest *finished* run per target that still exists: an in-progress or
        # skipped run must not hide the last real score, and runs of deleted
        # targets must not drag the average down forever.
        cursor = await db.execute(
            """SELECT trust_score
               FROM verification_runs vr
               INNER JOIN (
                   SELECT target_id, MAX(rowid) AS latest_rowid
                   FROM verification_runs
                   WHERE status NOT IN ('running', 'skipped')
                   GROUP BY target_id
               ) lpt ON vr.target_id = lpt.target_id AND vr.rowid = lpt.latest_rowid
               WHERE vr.target_id IN (SELECT id FROM storage_targets)"""
        )
        scored_rows = await cursor.fetchall()
    except (sqlite3.OperationalError, aiosqlite.OperationalError):
        return 0
    if not scored_rows:
        return 0
    return round(sum(r["trust_score"] for r in scored_rows) / len(scored_rows))


async def _database_stats(db: aiosqlite.Connection) -> tuple[int, int, bool]:
    """Return discovered database totals and latest dump health.

    healthy counts databases that succeeded in the most recent run that
    actually produced database dump records. If no such run exists yet,
    healthy remains 0 and has_health_sample is False.
    """
    try:
        cursor = await db.execute("SELECT databases FROM discovered_containers")
        rows = await cursor.fetchall()
    except (sqlite3.OperationalError, aiosqlite.OperationalError):
        return 0, 0, False

    excluded = await excluded_identities(db)
    discovered_keys: set[tuple[str, str, str]] = set()
    for row in rows:
        raw = row["databases"] if isinstance(row, aiosqlite.Row) else row[0]
        try:
            databases = json.loads(raw or "[]")
        except (json.JSONDecodeError, TypeError):
            databases = []

        for entry in databases:
            if not isinstance(entry, dict):
                continue
            container_name = str(entry.get("container_name") or "").strip()
            db_name = str(entry.get("db_name") or "").strip()
            db_type = str(entry.get("db_type") or "").strip()
            if container_name and db_name and db_type and db_identity(entry) not in excluded:
                discovered_keys.add((container_name, db_name, db_type))

    total_databases = len(discovered_keys)
    if total_databases == 0:
        return 0, 0, False

    try:
        cursor = await db.execute(
            """SELECT jr.id
               FROM job_runs jr
               WHERE jr.job_id NOT IN (SELECT id FROM backup_jobs WHERE type = 'db_export') AND EXISTS (
                   SELECT 1 FROM job_run_databases jrd WHERE jrd.run_id = jr.id
               )
               ORDER BY jr.started_at DESC
               LIMIT 1"""
        )
        latest_run = await cursor.fetchone()
    except (sqlite3.OperationalError, aiosqlite.OperationalError):
        return total_databases, 0, False
    if not latest_run:
        return total_databases, 0, False

    run_id = latest_run["id"] if isinstance(latest_run, aiosqlite.Row) else latest_run[0]
    try:
        cursor = await db.execute(
            """SELECT container_name, db_name, db_type, status, db_key
               FROM job_run_databases
               WHERE run_id = ?""",
            (run_id,),
        )
        rows = await cursor.fetchall()
    except (sqlite3.OperationalError, aiosqlite.OperationalError):
        return total_databases, 0, False

    successful_keys: set[tuple[str, str, str]] = set()
    for row in rows:
        row_dict = (
            dict(row)
            if isinstance(row, aiosqlite.Row)
            else {
                "container_name": row[0],
                "db_name": row[1],
                "db_type": row[2],
                "status": row[3],
                "db_key": row[4],
            }
        )
        if row_dict.get("db_key") and row_dict["db_key"] in server_dump_keys(row_dict["container_name"]):
            continue  # a server's roles/accounts dump, not a database named "globals"/"accounts"
        if row_dict["status"] == "success":
            successful_keys.add((row_dict["container_name"], row_dict["db_name"], row_dict["db_type"]))

    healthy_databases = sum(1 for key in discovered_keys if key in successful_keys)
    return total_databases, healthy_databases, True


@router.get("")
async def get_status(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """Health check and system status — no auth required.

    Returns status as one of: ok, degraded, error.
    - ok: all checks pass
    - degraded: non-critical checks failing (disk warning, targets unhealthy)
    - error: critical checks failing (DB down, scheduler stopped, disk critical)

    Unauthenticated callers (Docker HEALTHCHECK, the login page) get a minimal
    payload; the full dashboard data (paths, hostname, backup history, disk
    usage) requires a valid API key or browser session — or setup mode.
    """
    checks = {}
    issues = []

    # 1. DB connectivity (critical -- nothing works without the DB)
    checks["database"] = await _check_db_health(db)
    if not checks["database"]["ok"]:
        issues.append(("critical", "database"))

    # 2. Scheduler health (degraded -- app can still serve UI/setup)
    checks["scheduler"] = _check_scheduler_health(request)
    if not checks["scheduler"]["ok"]:
        issues.append(("warning", "scheduler"))

    # 3. Disk space
    config_dir = str(getattr(getattr(request.app.state, "config", None), "config_dir", "/config"))
    checks["disk"] = _check_disk_space(config_dir)
    if not checks["disk"]["ok"]:
        issues.append(("critical", "disk"))
    elif checks["disk"].get("free_bytes", 0) < _DISK_WARN_THRESHOLD:
        issues.append(("warning", "disk"))

    # 4. Binary availability (degraded -- setup wizard works without them)
    checks["binaries"] = _check_binaries()
    if not checks["binaries"]["ok"]:
        issues.append(("warning", "binaries"))

    # Determine overall status
    critical_issues = [i for i in issues if i[0] == "critical"]
    warning_issues = [i for i in issues if i[0] == "warning"]

    if critical_issues:
        overall_status = "error"
    elif warning_issues:
        overall_status = "degraded"
    else:
        overall_status = "ok"

    # Setup check
    api_key_hash = await _fetch_setting(db, "api_key_hash")
    setup_completed = api_key_hash is not None

    if setup_completed and not request_has_valid_credentials(request, api_key_hash):
        return {
            "status": overall_status,
            "health": _health_alias(overall_status),
            "version": __version__,
            "setup_completed": True,
            "authenticated": False,
        }

    # Platform
    runtime_platform = getattr(getattr(request.app, "state", None), "platform", None)
    if isinstance(runtime_platform, str):
        runtime_platform_value = runtime_platform
    else:
        runtime_platform_value = getattr(runtime_platform, "value", "linux")
    platform = (await _fetch_setting(db, "platform")) or runtime_platform_value
    server_name = await _fetch_setting(db, "server_name")

    # Last backup
    try:
        cursor = await db.execute(
            "SELECT * FROM job_runs WHERE job_id NOT IN (SELECT id FROM backup_jobs WHERE type = 'db_export') ORDER BY started_at DESC LIMIT 1"
        )
        last_run = await cursor.fetchone()
    except (sqlite3.OperationalError, aiosqlite.OperationalError):
        last_run = None
    last_backup = None
    if last_run:
        last_backup = {
            "status": last_run["status"],
            "started_at": last_run["started_at"],
            "completed_at": last_run["completed_at"],
            "duration_seconds": last_run["duration_seconds"],
        }

    # Targets
    try:
        cursor = await db.execute("SELECT COUNT(*) as total FROM storage_targets")
        total_targets = (await cursor.fetchone())["total"]
        cursor = await db.execute(
            "SELECT COUNT(*) as healthy FROM storage_targets WHERE status IN ('healthy', 'online', 'ok')"
        )
        healthy_targets = (await cursor.fetchone())["healthy"]
        cursor = await db.execute("SELECT COUNT(*) as unchecked FROM storage_targets WHERE status = 'unknown'")
        unchecked_targets = (await cursor.fetchone())["unchecked"]
    except (sqlite3.OperationalError, aiosqlite.OperationalError):
        total_targets = 0
        healthy_targets = 0
        unchecked_targets = 0
        if overall_status == "ok":
            overall_status = "degraded"

    # Target health as a warning if some targets are unhealthy
    if _targets_degrade_status(total_targets, healthy_targets, unchecked_targets) and overall_status == "ok":
        overall_status = "degraded"

    # Databases
    total_databases, healthy_databases, has_database_health_sample = await _database_stats(db)

    if (
        has_database_health_sample
        and total_databases > 0
        and healthy_databases < total_databases
        and overall_status == "ok"
    ):
        overall_status = "degraded"

    # Backup freshness: a job without a recent good backup is an error — this
    # is what catches backups that silently stopped happening.
    backup_freshness = await evaluate_freshness(db)
    if backup_freshness["stale"]:
        overall_status = "error"

    # A failed restore drill means a dump in the repository did not restore.
    last_drill = await latest_drill(db)
    if last_drill and last_drill["status"] == "failed" and overall_status == "ok":
        overall_status = "degraded"

    # Storage
    try:
        cursor = await db.execute("SELECT COALESCE(SUM(total_size_bytes), 0) as total FROM storage_targets")
        total_bytes = (await cursor.fetchone())["total"]
    except (sqlite3.OperationalError, aiosqlite.OperationalError):
        total_bytes = 0

    # Snapshot count
    try:
        cursor = await db.execute("SELECT COUNT(*) as cnt FROM snapshots")
        total_snapshots = (await cursor.fetchone())["cnt"]
    except (sqlite3.OperationalError, aiosqlite.OperationalError):
        total_snapshots = 0

    # Verification / Trust Score
    trust_score = 0
    last_verified_at = None
    verification_status_obj = None
    try:
        cursor = await db.execute(
            """SELECT status, started_at, completed_at
               FROM verification_runs
               WHERE status NOT IN ('running', 'skipped')
                 AND target_id IN (SELECT id FROM storage_targets)
               ORDER BY started_at DESC
               LIMIT 1"""
        )
        latest_vr = await cursor.fetchone()
        if latest_vr:
            vr_status = latest_vr["status"]
            last_verified_at = latest_vr["completed_at"] or latest_vr["started_at"]
            trust_score = await compute_trust_score(db)
            verification_status_obj = {
                "trust_score": trust_score,
                "last_verified_at": last_verified_at,
                "verification_passing": vr_status == "passed",
            }
    except (sqlite3.OperationalError, aiosqlite.OperationalError):
        pass

    user_shares_path = str(getattr(getattr(request.app.state, "config", None), "user_shares_path", "/mnt/user"))
    coverage = await evaluate_backup_coverage(
        db,
        platform=platform,
        user_shares_path=user_shares_path,
    )

    # Derive flat convenience fields for the frontend dashboard
    last_backup_status = last_backup["status"] if last_backup else None

    # Count discovered containers from the discovered_containers table
    try:
        cursor = await db.execute("SELECT COUNT(*) as cnt FROM discovered_containers")
        containers_discovered = (await cursor.fetchone())["cnt"]
    except (sqlite3.OperationalError, aiosqlite.OperationalError):
        containers_discovered = 0

    # resolve_hostname may call the Docker API (blocking) — keep it off the loop.
    try:
        hostname = await asyncio.to_thread(
            resolve_hostname, app=request.app, settings={"server_name": server_name or ""}
        )
    except Exception:
        hostname = server_name or ""

    # 3-2-1: is any copy off this server? A warning only — it never changes
    # overall_status, the heartbeat or the freshness verdict.
    try:
        offsite = await evaluate_offsite(db, config_dir=config_dir, docker_client=docker_client_for(request.app))
    except Exception as exc:
        logger.warning("Offsite check failed: %s", exc)
        offsite = None

    return StatusResponse(
        status=overall_status,
        health=_health_alias(overall_status),
        version=__version__,
        hostname=hostname,
        uptime_seconds=int(time.time() - _start_time),
        platform=platform,
        setup_completed=setup_completed,
        checks=checks,
        last_backup=last_backup,
        last_backup_status=last_backup_status,
        next_backup=_get_next_backup(request),
        targets={"total": total_targets, "healthy": healthy_targets},
        databases={"total": total_databases, "healthy": healthy_databases},
        storage={"total_bytes": total_bytes},
        containers_discovered=containers_discovered,
        databases_found=total_databases,
        targets_configured=total_targets,
        total_snapshots=total_snapshots,
        storage_used_bytes=total_bytes,
        trust_score=trust_score,
        last_verified_at=last_verified_at,
        verification_status=verification_status_obj,
        coverage=coverage,
        backup_freshness={
            "stale": backup_freshness["stale"],
            "checked_at": backup_freshness["checked_at"],
            "stale_jobs": backup_freshness["stale_jobs"],
        },
        recovery_kit_confirmed=await recovery_kit_confirmed(db),
        last_drill=last_drill,
        offsite=offsite,
    )
