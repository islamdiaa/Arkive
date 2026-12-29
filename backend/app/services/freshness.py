"""Backup freshness: is every scheduled job still producing good backups?

A job is *stale* when its last good run is older than its schedule allows, or
when the scheduler cannot run its schedule at all. This catches what per-run
notifications cannot: runs that never happen (scheduler stopped, container
down, a schedule that never fires) and runs that "complete" without backing up
the databases they exist for.

A run counts as good when it succeeded, or when it was partial but still
wrote a snapshot — and, for jobs that dump databases on a system that has
had databases before, dumped at least one.
"""

import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from functools import lru_cache

import aiosqlite
from croniter import croniter

from app.services.settings_store import get_int_setting
from app.utils.cron import schedule_problem

logger = logging.getLogger("arkive.freshness")

# Job types whose runs dump databases (mirrors orchestrator.DATABASE_JOB_TYPES).
DATABASE_JOB_TYPES = {"full", "db_dump", "db_export", "custom"}

# Allowed lateness on top of the longest gap between scheduled runs.
GRACE_MIN_HOURS = 2.0
GRACE_FRACTION = 0.25

_TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _fmt(value: datetime) -> str:
    return value.astimezone(UTC).strftime(_TS_FORMAT)


def schedule_gap_hours(schedule: str, now: datetime | None = None) -> float | None:
    """Longest interval between consecutive runs of a cron schedule, in hours.

    Judged over at least the past week (so uneven schedules such as
    "0 6,18 * * *" or weekdays-only count their longest gap) and at least
    three runs (so sparse schedules — monthly, yearly — still get a gap).
    Returns None for an invalid schedule. Cached per hour: /api/status calls
    this on every dashboard poll.
    """
    now = (now or datetime.now(UTC)).astimezone()
    return _schedule_gap(schedule, now.replace(minute=0, second=0, microsecond=0))


_MAX_SAMPLED_RUNS = 3000


@lru_cache(maxsize=512)
def _schedule_gap(schedule: str, now: datetime) -> float | None:
    try:
        if not croniter.is_valid(schedule):
            return None
        # day_or=False: the scheduler runs a schedule with both day fields set
        # only on days that match both, so the gap is measured the same way.
        fires = [croniter(schedule, now, day_or=False).get_next(datetime)]
        # get_prev excludes its start time; start just after `now` so a run
        # exactly at `now` (likely: `now` is rounded to the hour) is counted.
        it = croniter(schedule, now + timedelta(seconds=1), day_or=False)
        cutoff = now - timedelta(days=8)
        while len(fires) < _MAX_SAMPLED_RUNS:
            fire = it.get_prev(datetime)
            fires.append(fire)
            if len(fires) >= 3 and fire < cutoff:
                break
    except Exception as exc:  # croniter raises assorted errors for impossible dates
        logger.debug("Cannot compute schedule gap for %r: %s", schedule, exc)
        return None
    fires.sort()
    gaps = [(b - a).total_seconds() for a, b in zip(fires, fires[1:])]
    return max(gaps) / 3600 if gaps else None


@lru_cache(maxsize=512)
def unschedulable_reason(schedule: str) -> str | None:
    """Why the scheduler cannot run ``schedule``, or None when it can.

    Earlier releases stored schedules the scheduler refuses (``0 3 L * *``) or
    that never come up (``0 0 30 2 *``); such a job is never run. Cached: the
    answer depends on the expression alone, and /api/status asks on every
    dashboard poll.
    """
    return schedule_problem(schedule)


def threshold_hours_for(schedule: str, override_hours: int = 0, now: datetime | None = None) -> float | None:
    """Hours a job may go without a good run before it is stale."""
    if override_hours and override_hours > 0:
        return float(override_hours)
    gap = schedule_gap_hours(schedule, now)
    if gap is None:
        return None
    return round(gap + max(GRACE_MIN_HOURS, gap * GRACE_FRACTION), 2)


# A target row is "partial" when restic exited 3: the snapshot was written but
# some files were unreadable. That snapshot still protects the rest.
_GOOD_RUN_SQL = """
    SELECT jr.started_at
    FROM job_runs jr
    WHERE jr.job_id = :job_id
      AND (
        jr.status = 'success'
        OR (
          jr.status = 'partial'
          AND EXISTS (SELECT 1 FROM job_run_targets t
                      WHERE t.run_id = jr.id AND t.status IN ('success', 'partial'))
          AND (
            :needs_databases = 0
            OR jr.databases_dumped > 0
            OR (jr.databases_discovered = 0
                AND jr.discovery_ok IS NOT 0
                AND NOT EXISTS (SELECT 1 FROM job_runs p
                                WHERE p.job_id = jr.job_id AND p.databases_dumped > 0))
          )
        )
      )
    ORDER BY jr.started_at DESC
    LIMIT 1
"""

_LAST_FINISHED_SQL = """
    SELECT id, status, started_at
    FROM job_runs
    WHERE job_id = ? AND status IN ('success', 'partial', 'failed')
    ORDER BY started_at DESC
    LIMIT 1
"""


async def evaluate_freshness(db: aiosqlite.Connection, now: datetime | None = None) -> dict:
    """Assess every enabled job.

    Returns ``{"stale", "healthy", "checked_at", "stale_jobs", "jobs"}``.
    ``healthy`` is True when at least one job is enabled, nothing is stale and
    no job's latest finished run was bad — the condition for sending the
    heartbeat.
    """
    now = now or datetime.now(UTC)
    result = {"stale": False, "healthy": True, "checked_at": _fmt(now), "stale_jobs": [], "jobs": []}
    try:
        cursor = await db.execute(
            "SELECT id, name, type, schedule, include_databases, created_at "
            "FROM backup_jobs WHERE enabled = 1 ORDER BY name"
        )
        jobs = await cursor.fetchall()
    except (sqlite3.OperationalError, aiosqlite.OperationalError):
        result["healthy"] = False
        return result

    override = await get_int_setting(db, "stale_backup_hours", minimum=0)

    for job_id, name, job_type, schedule, include_databases, created_at in jobs:
        needs_databases = 1 if (include_databases and job_type in DATABASE_JOB_TYPES) else 0
        threshold = threshold_hours_for(schedule, override, now)

        cursor = await db.execute(_GOOD_RUN_SQL, {"job_id": job_id, "needs_databases": needs_databases})
        row = await cursor.fetchone()
        last_good_at = row[0] if row else None

        cursor = await db.execute(_LAST_FINISHED_SQL, (job_id,))
        last_run = await cursor.fetchone()
        last_status = last_run[1] if last_run else None
        # The latest finished run is bad when it failed, or was partial without
        # meeting the good-run bar (its start is newer than the last good one).
        last_run_bad = bool(last_run) and (last_status == "failed" or (last_run[2] or "") > (last_good_at or ""))

        reference = _parse_ts(last_good_at) or _parse_ts(created_at)
        age_hours = (now - reference).total_seconds() / 3600 if reference else None
        overdue = threshold is not None and age_hours is not None and age_hours > threshold
        # A job the scheduler cannot run never produces a backup. Say so now:
        # its threshold is either missing or as long as the gap croniter reads
        # into the expression (over a month for "0 3 L * *").
        problem = unschedulable_reason(schedule)
        stale = overdue or problem is not None

        entry = {
            "job_id": job_id,
            "job_name": name,
            "job_type": job_type,
            "schedule": schedule,
            "last_good_at": last_good_at,
            "last_status": last_status,
            "threshold_hours": threshold,
            "age_hours": round(age_hours, 2) if age_hours is not None else None,
            "stale": stale,
            "schedule_problem": problem,
            "last_run_bad": last_run_bad,
        }
        result["jobs"].append(entry)
        if stale:
            result["stale_jobs"].append(
                {
                    "job_id": job_id,
                    "job_name": name,
                    "job_type": job_type,
                    "last_good_at": last_good_at,
                    "threshold_hours": threshold,
                    "overdue_hours": round(age_hours - threshold, 2) if overdue else None,
                    "schedule": schedule,
                    "schedule_problem": problem,
                }
            )
        if stale or last_run_bad:
            result["healthy"] = False

    result["stale"] = bool(result["stale_jobs"])
    if not jobs:
        # Nothing is being backed up: never tell the heartbeat monitor all is well.
        result["healthy"] = False
    return result


def describe_stale_job(job: dict) -> str:
    """One-line human description, used for notifications and activity."""
    problem = job.get("schedule_problem")
    if problem:
        schedule = job.get("schedule") or ""
        return (
            f"{job['job_name']} is not running: the scheduler cannot run its schedule "
            f"'{schedule}' ({problem}). Edit the job and give it another schedule."
        )
    threshold = job.get("threshold_hours")
    window = f"{threshold:g} h" if isinstance(threshold, (int, float)) else "its schedule"
    artifact = "export" if job.get("job_type") == "db_export" else "backup"
    if job.get("last_good_at"):
        return f"{job['job_name']} has not produced a good {artifact} since {job['last_good_at']} (expected within {window})."
    return f"{job['job_name']} has never produced a good {artifact} (expected within {window})."


HEARTBEAT_TIMEOUT_SECONDS = 10


async def ping_heartbeat(url: str, timeout: float = HEARTBEAT_TIMEOUT_SECONDS) -> dict:
    """GET a dead man's switch URL (Uptime Kuma push monitor, healthchecks.io).

    Returns ``{"ok", "status_code", "error"}``; never raises.
    """
    import httpx

    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            response = await client.get(url, headers={"User-Agent": "Arkive heartbeat"})
        ok = 200 <= response.status_code < 300
        return {"ok": ok, "status_code": response.status_code, "error": None if ok else f"HTTP {response.status_code}"}
    except httpx.HTTPError as exc:
        return {"ok": False, "status_code": None, "error": f"{type(exc).__name__}: {exc}"[:300]}
