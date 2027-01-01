"""Database management API routes."""

import json

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from app.core.activity import log_activity
from app.core.dependencies import get_db, get_db_dumper, require_auth
from app.services.database_health import StaleDumpError, accept_current_size, database_health
from app.services.db_exclusions import excluded_identities, identity, set_excluded
from app.services.lock_manager import BackupLockManager

router = APIRouter(prefix="/databases", tags=["databases"], dependencies=[Depends(require_auth)])


@router.get("")
async def list_databases(
    limit: int = Query(default=50, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    db: aiosqlite.Connection = Depends(get_db),
):
    """List all discovered databases across containers."""
    cursor = await db.execute("SELECT name, databases FROM discovered_containers")
    rows = await cursor.fetchall()
    all_dbs = []
    for row in rows:
        try:
            dbs = json.loads(row["databases"]) if row["databases"] else []
        except (json.JSONDecodeError, TypeError):
            dbs = []
        for d in dbs:
            if isinstance(d, dict):
                d["container_name"] = d.get("container_name", row["name"])
                all_dbs.append(d)

    excluded = await excluded_identities(db)
    for d in all_dbs:
        d["key"] = identity(d)
        d["excluded"] = d["key"] in excluded

    total = len(all_dbs)
    paginated = all_dbs[offset : offset + limit]
    return {
        "items": paginated,
        "databases": paginated,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + limit < total,
    }


@router.get("/health")
async def get_database_health(db: aiosqlite.Connection = Depends(get_db)):
    """Backup health of every discovered database.

    Per database: last successful dump, dump size and its trend over recent
    runs, the last restore-drill result, and "restorable as of" (the newest
    dump that a snapshot holds). See services/database_health.py.
    """
    return await database_health(db)


class AcceptSize(BaseModel):
    key: str
    run_id: str | None = None


@router.post("/health/accept-size")
async def accept_database_size(body: AcceptSize, db: aiosqlite.Connection = Depends(get_db)):
    """Accept a database's current dump size as its new normal.

    Dumps before the newest successful one stop counting towards the size
    baseline, so a deliberate shrink (data purged on purpose) no longer makes
    runs partial.
    """
    try:
        accepted = await accept_current_size(db, body.key, body.run_id)
    except StaleDumpError as exc:
        raise HTTPException(409, "The dump changed. Review the latest size before accepting it.") from exc
    if accepted is None:
        raise HTTPException(404, "No successful dump of that database is recorded")
    await log_activity(
        db,
        "database",
        "size_accepted",
        f"{accepted['container_name']}/{accepted['db_name']}: current dump size accepted as the new baseline",
        {"key": body.key, **accepted},
    )
    return {"key": body.key, "accepted_from": accepted["accepted_from"]}


class ExclusionUpdate(BaseModel):
    container_name: str
    db_type: str
    db_name: str
    host_path: str | None = None
    excluded: bool


@router.put("/exclusions")
async def update_exclusion(body: ExclusionUpdate, db: aiosqlite.Connection = Depends(get_db)):
    """Exclude a discovered database from backups, or include it again."""
    cursor = await db.execute("SELECT databases FROM discovered_containers WHERE name = ?", (body.container_name,))
    row = await cursor.fetchone()
    known = json.loads(row["databases"]) if row and row["databases"] else []
    target = body.model_dump(exclude={"excluded"})
    if not any(isinstance(d, dict) and identity(d) == identity(target) for d in known):
        raise HTTPException(404, f"Database {body.db_name} not found in {body.container_name}")

    entries = await set_excluded(db, target, body.excluded)
    label = f"{body.container_name}/{body.db_name}"
    await log_activity(
        db,
        "database",
        "excluded" if body.excluded else "included",
        f"{label} {'excluded from' if body.excluded else 'included in'} backups",
        target,
    )
    return {"excluded": body.excluded, "database": target, "exclusions": entries}


@router.post("/{container_name}/{db_name}/dump")
async def dump_database(
    container_name: str,
    db_name: str,
    request: Request,
    verify_integrity: bool = True,
    db: aiosqlite.Connection = Depends(get_db),
    db_dumper=Depends(get_db_dumper),
):
    """Dump a specific database on-demand."""
    # Find the database info
    cursor = await db.execute(
        "SELECT databases FROM discovered_containers WHERE name = ?",
        (container_name,),
    )
    row = await cursor.fetchone()
    if not row:
        raise HTTPException(404, f"Container {container_name} not found")

    dbs = json.loads(row["databases"]) if row["databases"] else []
    target_db = None
    for d in dbs:
        if isinstance(d, dict) and d.get("db_name") == db_name:
            target_db = d
            break

    if not target_db:
        raise HTTPException(404, f"Database {db_name} not found in {container_name}")

    # A dump writes into the shared dump directory; running it while a backup
    # is dumping, pruning and uploading that directory races its cleanup.
    lock_manager = getattr(getattr(request.app.state, "orchestrator", None), "lock_manager", None)
    if not isinstance(lock_manager, BackupLockManager):
        lock_manager = None
    if lock_manager is not None and not lock_manager.acquire_backup_lock(f"manual-dump-{container_name}"):
        raise HTTPException(409, "A backup or restore is running; try the dump again when it finishes")
    try:
        result = await db_dumper.dump_single(
            container_name=container_name,
            db_name=db_name,
            db_type=target_db.get("db_type", ""),
            host_path=target_db.get("host_path"),
            verify_integrity=verify_integrity,
        )
    finally:
        if lock_manager is not None:
            lock_manager.release_backup_lock()

    return {
        "container_name": result.container_name,
        "db_name": result.db_name,
        "db_type": result.db_type,
        "dump_size_bytes": result.dump_size_bytes,
        "integrity_check": result.integrity_check,
        "dump_path": result.dump_path,
        "duration_seconds": result.duration_seconds,
        "status": result.status,
        "error": result.error,
    }
