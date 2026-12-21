"""Cron expression validation utility."""

from croniter import croniter
from fastapi import HTTPException

from app.utils.cron import schedule_problem


def validate_cron_expression(expression: str) -> str:
    """Validate a cron expression and return the cleaned version.

    Raises HTTPException(422) if the expression is invalid, or if it is one the
    scheduler cannot run (see ``app.utils.cron.schedule_problem``).
    """
    stripped = expression.strip()
    parts = stripped.split()
    if len(parts) != 5:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid cron expression: expected 5 fields, got {len(parts)}",
        )
    try:
        croniter(stripped)
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=422, detail=f"Invalid cron expression: {exc}")
    problem = schedule_problem(stripped)
    if problem:
        raise HTTPException(status_code=422, detail=f"Unsupported cron expression: {problem}")
    return stripped
