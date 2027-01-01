"""Restore drill API: history, details and on-demand runs."""

import json
import logging
import sqlite3
import tempfile
from pathlib import Path

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.core.dependencies import get_db, require_auth
from app.services.external_restic import ExternalResticProvider, ExternalResticSettings, discover_profiles, load_profile
from app.services.external_snapshot import scratch_root
from app.services.restore_drill import DrillAlreadyRunningError
from app.services.snapshot_provider import DrillRepositoryError
from app.utils.redact import redact_credentials

logger = logging.getLogger("arkive.drills")

router = APIRouter(
    prefix="/drills",
    tags=["drills"],
    dependencies=[Depends(require_auth)],
)

_DRILL_COLUMNS = (
    "id",
    "trigger",
    "status",
    "target_id",
    "target_name",
    "snapshot_id",
    "provider",
    "repository_id",
    "source",
    "export_path",
    "snapshot_at",
    "export_run",
    "export_at",
    "started_at",
    "completed_at",
    "duration_seconds",
    "databases_tested",
    "databases_passed",
    "databases_failed",
    "error_message",
)
_RESULT_COLUMNS = (
    "container_name",
    "db_type",
    "db_name",
    "dump_file",
    "dump_size_bytes",
    "status",
    "detail",
    "duration_seconds",
)
_SELECT_DRILLS = """
    SELECT d.id, d.trigger, d.status, d.target_id, t.name AS target_name, d.snapshot_id,
           d.provider, d.repository_id, d.source, d.export_path, d.snapshot_at, d.export_run, d.export_at,
           d.started_at, d.completed_at, d.duration_seconds, d.databases_tested,
           d.databases_passed, d.databases_failed, d.error_message, d.locations
    FROM restore_drills d
    LEFT JOIN storage_targets t ON t.id = d.target_id
"""


def _drill_dict(row) -> dict:
    item = {key: row[key] for key in _DRILL_COLUMNS}
    if item["error_message"]:
        item["error_message"] = redact_credentials(item["error_message"])
    if item["provider"] == "external_restic":
        try:
            selector = json.loads(item["source"] or "[]")
        except ValueError:
            selector = []
        if isinstance(selector, list) and len(selector) == 4:
            item["source_tag"], item["source_host"] = selector[2:]
    locations = json.loads(row["locations"])
    if locations:
        for location in locations:
            if location.get("error_message"):
                location["error_message"] = redact_credentials(location["error_message"])
            for result in location.get("results", []):
                if result.get("detail"):
                    result["detail"] = redact_credentials(result["detail"])
        item["locations"] = locations
    return item


@router.get("")
async def list_drills(
    limit: int = Query(20, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: aiosqlite.Connection = Depends(get_db),
):
    """Drill history, newest first."""
    try:
        cursor = await db.execute(
            _SELECT_DRILLS + " ORDER BY d.started_at DESC, d.rowid DESC LIMIT ? OFFSET ?",
            (limit, offset),
        )
        rows = await cursor.fetchall()
        cursor = await db.execute("SELECT COUNT(*) FROM restore_drills")
        count = await cursor.fetchone()
        total = count[0] if count else 0
    except (sqlite3.OperationalError, aiosqlite.OperationalError):
        return {"items": [], "total": 0}
    return {"items": [_drill_dict(row) for row in rows], "total": total}


@router.get("/external-restic-profiles")
async def external_restic_profiles():
    """Expose only the operator's public names for mounted profiles."""
    return {"profiles": [{"key": profile.key, "label": profile.label} for profile in discover_profiles()]}


@router.get("/{drill_id}")
async def get_drill(drill_id: str, db: aiosqlite.Connection = Depends(get_db)):
    """One drill with its per-database results."""
    try:
        cursor = await db.execute(_SELECT_DRILLS + " WHERE d.id = ?", (drill_id,))
        row = await cursor.fetchone()
    except (sqlite3.OperationalError, aiosqlite.OperationalError):
        row = None
    if row is None:
        raise HTTPException(status_code=404, detail="Restore drill not found")
    drill = _drill_dict(row)
    cursor = await db.execute(
        "SELECT " + ", ".join(_RESULT_COLUMNS) + " FROM restore_drill_results "  # nosec B608 - constant columns
        "WHERE drill_id = ? ORDER BY id",
        (drill_id,),
    )
    drill["results"] = [{key: r[key] for key in _RESULT_COLUMNS} for r in await cursor.fetchall()]
    return drill


@router.post("/test-external-restic")
async def test_external_restic(proposed: dict):
    """Check each proposed recovery point without downloading any database."""
    if proposed.keys() - ExternalResticSettings.model_fields.keys():
        raise HTTPException(422, "Unexpected external Restic settings")
    try:
        settings = ExternalResticSettings.model_validate(proposed)
    except ValueError:
        raise HTTPException(422, "Invalid external Restic settings") from None

    profiles = {}
    for key in settings.locations:
        try:
            profiles[key] = load_profile(key)
        except DrillRepositoryError:
            continue
    if len({profile.repository for profile in profiles.values()}) != len(profiles):
        raise HTTPException(422, "Select profiles pointing to distinct repository locations")

    locations = []
    root = scratch_root()
    for key in settings.locations:
        profile = profiles.get(key)
        provider = None
        error = None
        try:
            if profile is None:
                raise DrillRepositoryError("External Restic profile is missing or invalid")
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=root) as scratch:
                provider = ExternalResticProvider(settings, profile, Path(scratch))
                snapshot = await provider.select_snapshot()
                await provider.list_files(snapshot)
        except DrillRepositoryError as exc:
            error = redact_credentials(str(exc))
        except OSError:
            raise HTTPException(422, "External Restic scratch storage unavailable") from None
        locations.append(
            {
                "location_key": key,
                "target_name": profile.label if profile else key,
                "status": "failed" if error is not None else "passed",
                "error_message": error,
                "snapshot_id": provider.snapshot_id if provider else None,
                "snapshot_at": provider.snapshot_at if provider else None,
                "export_run": provider.export_run if provider else None,
                "export_at": provider.export_at if provider else None,
            }
        )
    return {"locations": locations}


@router.post("/run", status_code=202)
async def run_drill(request: Request):
    """Start a drill now in the background."""
    engine = getattr(request.app.state, "restore_drill", None)
    if engine is None or getattr(engine, "docker_client", None) is None:
        raise HTTPException(
            status_code=503,
            detail="Restore drills are unavailable: Docker or the backup engine is not configured",
        )
    if engine.is_running():
        raise HTTPException(status_code=409, detail="A restore drill is already running")
    try:
        drill_id = await engine.start_drill(trigger="manual")
    except DrillAlreadyRunningError:
        raise HTTPException(status_code=409, detail="A restore drill is already running")
    return {"drill_id": drill_id, "status": "running"}
