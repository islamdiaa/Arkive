"""Authentication and setup API routes."""

import json
import logging
import os
import sqlite3
import time
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from app.core.dependencies import (
    _enforce_session_origin,
    _is_locked_out,
    _is_missing_table_error,
    _track_failed_attempt,
    clear_rate_limit,
    client_ip,
    get_cloud_manager,
    get_db,
    get_scheduler,
    require_auth,
)
from app.core.platform import Platform
from app.core.security import (
    BROWSER_SESSION_COOKIE,
    BROWSER_SESSION_TTL,
    encrypt_config,
    encrypt_value,
    generate_api_key,
    generate_browser_session,
    generate_sse_token,
    hash_api_key,
    verify_api_key,
    verify_browser_session,
)
from app.models.settings import SetupCompleteRequest
from app.utils.cron_validation import validate_cron_expression

logger = logging.getLogger("arkive.api.auth")

router = APIRouter(prefix="/auth", tags=["auth"])

# Simple in-memory rate limiter for the setup endpoint (unauthenticated surface)
_setup_attempts: dict[str, list[float]] = defaultdict(list)
SETUP_RATE_LIMIT = 5  # max attempts per window
SETUP_RATE_WINDOW = 900  # 15 minutes in seconds
_MAX_TRACKED_IPS = 10_000  # cap to prevent memory exhaustion from distributed attacks


class LoginRequest(BaseModel):
    api_key: str = ""


def _reset_setup_rate_limit() -> None:
    """Clear all setup rate-limit state. Used by test fixtures between app instances."""
    _setup_attempts.clear()


def _check_setup_rate_limit(request: Request) -> None:
    """Rate-limit setup attempts per IP. Raises 429 when exceeded."""
    ip = client_ip(request)
    now = time.time()
    window_start = now - SETUP_RATE_WINDOW

    # Prune timestamps outside the current window
    _setup_attempts[ip] = [ts for ts in _setup_attempts[ip] if ts > window_start]

    # Remove empty entries to prevent unbounded dict growth
    if not _setup_attempts[ip]:
        del _setup_attempts[ip]
    elif len(_setup_attempts[ip]) >= SETUP_RATE_LIMIT:
        raise HTTPException(status_code=429, detail="Too many setup attempts. Try again later.")

    # Evict oldest entries if we exceed the IP cap (DoS protection)
    if len(_setup_attempts) >= _MAX_TRACKED_IPS:
        oldest_ip = min(_setup_attempts, key=lambda ip: _setup_attempts[ip][0])
        del _setup_attempts[oldest_ip]

    _setup_attempts[ip].append(now)


def _default_setup_directories(request: Request) -> list[tuple[str, str]]:
    """Return first-boot default watched directories for the current platform."""
    platform = getattr(getattr(request.app, "state", None), "platform", None)
    platform_value = platform.value if hasattr(platform, "value") else str(platform or "")
    if platform_value != Platform.UNRAID.value:
        return []

    defaults: list[tuple[str, str]] = []
    appdata_path = Path("/mnt/user/appdata")
    if appdata_path.is_dir():
        defaults.append((str(appdata_path), "Appdata"))
    return defaults


def _set_browser_session(response: Response, request: Request, api_key_hash: str) -> None:
    response.set_cookie(
        BROWSER_SESSION_COOKIE,
        generate_browser_session(api_key_hash),
        max_age=BROWSER_SESSION_TTL,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        path="/",
    )


def _clear_browser_session(response: Response, request: Request) -> None:
    response.delete_cookie(
        BROWSER_SESSION_COOKIE,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        path="/",
    )


async def _session_payload(request: Request, db: aiosqlite.Connection) -> dict[str, object]:
    try:
        cursor = await db.execute("SELECT value FROM settings WHERE key = 'api_key_hash'")
        row = await cursor.fetchone()
    except (sqlite3.OperationalError, aiosqlite.OperationalError) as exc:
        if _is_missing_table_error(exc):
            return {"setup_required": True, "authenticated": False}
        # A transient DB error must not send the UI into the setup wizard.
        raise HTTPException(status_code=503, detail="Database temporarily unavailable") from exc
    if not row:
        return {"setup_required": True, "authenticated": False}

    try:
        cursor = await db.execute("SELECT value FROM settings WHERE key = 'setup_completed_at'")
        ts_row = await cursor.fetchone()
    except (sqlite3.OperationalError, aiosqlite.OperationalError):
        ts_row = None
    session_token = request.cookies.get(BROWSER_SESSION_COOKIE, "")
    payload: dict[str, object] = {
        "setup_required": False,
        "authenticated": verify_browser_session(session_token, row[0]),
    }
    if ts_row:
        payload["setup_completed_at"] = ts_row[0]
    return payload


@router.post("/setup", status_code=201)
async def complete_setup(
    request: Request,
    response: Response,
    body: SetupCompleteRequest,
    db: aiosqlite.Connection = Depends(get_db),
    scheduler=Depends(get_scheduler),
    cloud_manager=Depends(get_cloud_manager),
):
    """Complete initial setup — generates API key, stores encryption password, creates default jobs."""
    # Rate-limit FIRST — before any other check so attackers can't probe indefinitely
    _check_setup_rate_limit(request)

    # Check if already set up
    cursor = await db.execute("SELECT value FROM settings WHERE key = 'api_key_hash'")
    if await cursor.fetchone():
        raise HTTPException(409, "Setup already completed")
    if not body.encryption_password:
        raise HTTPException(422, "encryption_password is required")

    schedules = body.schedules or {}
    if body.export_only:
        if body.storage or body.target_ids or body.directory_ids or body.directories:
            raise HTTPException(422, "Export-only setup does not accept storage targets or directories")
        jobs = [
            (str(uuid.uuid4())[:8], "Database Export", "db_export", schedules.get("db_export", body.db_dump_schedule)),
        ]
    else:
        jobs = [
            (str(uuid.uuid4())[:8], "DB Dumps", "db_dump", schedules.get("db_dump", body.db_dump_schedule)),
            (str(uuid.uuid4())[:8], "Full Backup", "full", schedules.get("cloud_sync", body.cloud_sync_schedule)),
            (str(uuid.uuid4())[:8], "Flash Backup", "flash", schedules.get("flash", body.flash_schedule)),
        ]
    for _, _, _, schedule in jobs:
        validate_cron_expression(schedule)

    # Generate API key
    api_key = generate_api_key()
    api_key_hash = hash_api_key(api_key)
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Extract web_url from request (M4) — auto-detect from request base_url
    web_url = str(request.base_url).rstrip("/")

    # Claim setup atomically: of two concurrent requests that both passed the
    # check above, the second one's insert fails instead of replacing the key.
    try:
        await db.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) VALUES ('api_key_hash', ?, 0, ?)",
            (api_key_hash, now),
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "Setup already completed") from exc

    # Store settings
    settings = [
        ("api_key", encrypt_value(api_key), 1),
        ("encryption_password", encrypt_value(body.encryption_password), 1),
        ("setup_completed", "true", 0),
        ("setup_completed_at", now, 0),
        ("web_url", web_url, 0),
    ]
    for key, value, encrypted in settings:
        await db.execute(
            "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, ?, ?)",
            (key, value, encrypted, now),
        )

    # Create default backup jobs
    target_ids = list(body.target_ids or [])
    directory_ids = list(body.directory_ids or [])
    target_errors: list[str] = []

    created_target: dict | None = None
    if not target_ids and body.storage:
        from app.api.targets import (
            VALID_TYPES,
            _normalize_config,
            _sanitize_name,
            _validate_local_path,
            _validate_provider_config,
            _validate_remote_storage,
        )

        storage = dict(body.storage)
        storage_type = str(storage.get("type", "")).strip()
        storage_name = _sanitize_name(str(storage.get("name") or f"{storage_type.title()} Target"))
        storage_config = _normalize_config({k: v for k, v in storage.items() if k not in {"type", "name"}})

        if storage_type not in VALID_TYPES:
            target_errors.append(f"Unsupported storage type: {storage_type or '(none)'}")
        elif not storage_name:
            target_errors.append("Storage target name is invalid")
        else:
            errors = _validate_provider_config(storage_type, storage_config)
            errors.extend(_validate_remote_storage(cloud_manager, storage_type, storage_config))
            if storage_type == "local":
                errors.extend(_validate_local_path(storage_config))
            target_errors.extend(errors)
            if not errors:
                target_id = str(uuid.uuid4())[:8]
                encrypted_config = encrypt_config(
                    storage_config, str(Path(os.environ.get("ARKIVE_CONFIG_DIR", "/config")))
                )
                await db.execute(
                    """INSERT INTO storage_targets
                       (id, name, type, enabled, config, status, created_at, updated_at)
                       VALUES (?, ?, ?, 1, ?, 'unknown', ?, ?)""",
                    (target_id, storage_name, storage_type, encrypted_config, now, now),
                )
                target_ids.append(target_id)
                created_target = {"id": target_id, "type": storage_type, "config": storage_config}

    candidate_directories = list(body.directories or [])
    if not body.export_only and not directory_ids and not candidate_directories:
        candidate_directories = [path for path, _label in _default_setup_directories(request)]

    if not directory_ids and candidate_directories:
        default_labels = {path: label for path, label in _default_setup_directories(request)}
        for index, directory in enumerate(candidate_directories, start=1):
            path = Path(directory)
            if not path.is_absolute():
                continue
            label = default_labels.get(str(path)) or path.name or f"Directory {index}"
            dir_id = str(uuid.uuid4())[:8]
            await db.execute(
                """INSERT INTO watched_directories
                   (id, path, label, exclude_patterns, enabled, created_at)
                   VALUES (?, ?, ?, '[]', 1, ?)""",
                (dir_id, str(path), label, now),
            )
            directory_ids.append(dir_id)

    jobs_created = []
    for job_id, name, job_type, schedule in jobs:
        # Cloud Sync gets target_ids, all jobs get directory_ids
        job_targets = target_ids if job_type == "full" else []
        job_dirs = directory_ids if directory_ids else candidate_directories
        await db.execute(
            """INSERT INTO backup_jobs (id, name, type, schedule, targets, directories, include_flash)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                job_id,
                name,
                job_type,
                schedule,
                json.dumps(job_targets),
                json.dumps(job_dirs),
                int(job_type != "db_export"),
            ),
        )
        jobs_created.append(
            {
                "id": job_id,
                "name": name,
                "type": job_type,
                "schedule": schedule,
                "targets": job_targets,
                "directories": list(job_dirs),
            }
        )

    await db.commit()

    # Clear rate limit state for this IP to prevent post-setup lockout
    if request.client:
        clear_rate_limit(client_ip(request))

    # Write the rclone remote for a cloud target so the first backup can use it.
    if created_target is not None and created_target["type"] != "local" and cloud_manager is not None:
        try:
            await cloud_manager.write_target_config(created_target)
        except Exception as exc:
            target_errors.append(f"Target saved, but rclone config could not be written: {exc}")

    # Save API key to file for CLI access (mode 0o600 — owner read/write only)
    api_key_path = Path(os.environ.get("ARKIVE_CONFIG_DIR", "/config")) / ".api_key"
    fd = os.open(str(api_key_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, api_key.encode())
    finally:
        os.close(fd)

    # Register jobs with scheduler
    if scheduler is not None:
        for job_id, _name, _job_type, schedule in jobs:
            if hasattr(scheduler, "reschedule_job"):
                await scheduler.reschedule_job(job_id, schedule)
            elif hasattr(scheduler, "add_job"):
                await scheduler.add_job({"id": job_id, "schedule": schedule, "enabled": True})

    # Trigger first backup if requested (M5)
    first_backup_triggered = False
    if body.run_first_backup and scheduler is not None:
        try:
            first_type = "db_export" if body.export_only else "full"
            first_job = next(j for j in jobs_created if j["type"] == first_type)
            if hasattr(scheduler, "trigger_job"):
                await scheduler.trigger_job(first_job["id"])
                first_backup_triggered = True
        except Exception as e:
            # Non-fatal: the first backup runs on the next schedule instead.
            logger.warning("Could not start the first backup after setup: %s", e)

    _set_browser_session(response, request, api_key_hash)

    return {
        "api_key": api_key,
        "message": "Setup complete. Save this API key — it will not be shown again.",
        "first_backup_triggered": first_backup_triggered,
        "target_created": bool(target_ids),
        "target_errors": target_errors,
        "jobs_created": len(jobs_created),
        "setup_completed_at": now,
        "web_url": web_url,
    }


@router.get("/session")
async def get_session(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """Check setup status and return session info."""
    return await _session_payload(request, db)


@router.post("/login")
async def login(
    request: Request,
    response: Response,
    body: LoginRequest,
    db: aiosqlite.Connection = Depends(get_db),
):
    """Create a browser session from a valid API key."""
    ip = client_ip(request)

    cursor = await db.execute("SELECT value FROM settings WHERE key = 'api_key_hash'")
    row = await cursor.fetchone()
    if not row:
        raise HTTPException(status_code=409, detail="Setup required before login.")

    if not body.api_key or not verify_api_key(body.api_key, row[0]):
        # Lockout is only enforced on the failure path, so a valid key from a
        # shared IP (NAT / reverse proxy) still works during someone else's lockout.
        if _is_locked_out(ip):
            raise HTTPException(status_code=429, detail="Too many failed attempts. Try again later.")
        _track_failed_attempt(ip)
        raise HTTPException(status_code=401, detail="Invalid API key")

    clear_rate_limit(ip)
    _set_browser_session(response, request, row[0])
    payload = await _session_payload(request, db)
    payload["authenticated"] = True
    return payload


@router.post("/logout")
async def logout(request: Request, response: Response):
    """Clear the browser session cookie."""
    if request.cookies.get(BROWSER_SESSION_COOKIE):
        _enforce_session_origin(request)
    _clear_browser_session(response, request)
    return {"authenticated": False, "message": "Logged out"}


@router.post("/rotate-key")
@router.post("/regenerate")
async def rotate_api_key(
    request: Request,
    response: Response,
    _auth=Depends(require_auth),
    db: aiosqlite.Connection = Depends(get_db),
):
    """Generate a new API key (requires current auth)."""
    # This endpoint requires auth via the dependency
    api_key = generate_api_key()
    api_key_hash = hash_api_key(api_key)
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    await db.execute(
        "UPDATE settings SET value = ?, updated_at = ? WHERE key = 'api_key_hash'",
        (api_key_hash, now),
    )
    await db.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 1, ?)",
        ("api_key", encrypt_value(api_key), now),
    )
    await db.commit()

    # Update .api_key file for CLI access (mode 0o600 — owner read/write only)
    api_key_path = Path(os.environ.get("ARKIVE_CONFIG_DIR", "/config")) / ".api_key"
    fd = os.open(str(api_key_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, api_key.encode())
    finally:
        os.close(fd)

    _set_browser_session(response, request, api_key_hash)

    return {
        "api_key": api_key,
        "message": "API key rotated. Save this key — it won't be shown again.",
    }


@router.post("/sse-token", status_code=200)
async def issue_sse_token(_auth=Depends(require_auth)):
    """Issue a short-lived (60s) single-use token for SSE connections."""
    try:
        token = generate_sse_token()
    except ValueError:
        raise HTTPException(status_code=429, detail="Too many outstanding SSE tokens")
    return {"token": token, "expires_in": 60}
