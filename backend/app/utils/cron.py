"""Cron expressions -> APScheduler triggers, with cron's day-of-week numbering.

APScheduler 3 numbers weekdays from Monday = 0, and ``CronTrigger.from_crontab``
passes the day-of-week field through unchanged, so ``"0 7 * * 0"`` fires on
Mondays and ``"0 2 * * 1-5"`` on Tuesday-Saturday. Everything else in Arkive
(the UI, cron previews, the freshness watchdog) reads expressions the standard
way, with 0 or 7 = Sunday. Always build triggers through ``crontab_trigger``.

The trigger is also the only authority on when a schedule runs. croniter accepts
expressions APScheduler cannot express (``L``, ``#``, a range that wraps such as
``23-3``), reads an expression in whatever zone it is handed, and fires when
*either* day field matches where APScheduler wants both. So a schedule is
checked with ``schedule_problem`` before it is stored, and the run times shown
to the user come from ``next_fire_times``.
"""

from datetime import UTC, datetime, timedelta

from apscheduler.triggers.cron import CronTrigger
from croniter import croniter

_DAY_NAMES = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")


def crontab_trigger(expr: str, timezone=None) -> CronTrigger:
    """A CronTrigger for a 5-field crontab expression with standard weekday numbers.

    Raises ValueError for an invalid expression or one APScheduler can't express
    (the ``#`` nth-weekday syntax). Note: when both day-of-month and day-of-week
    are restricted, cron fires when *either* matches but APScheduler requires
    both. The schedules Arkive creates never combine the two; a typed one can,
    and it then runs only on days that match both.
    """
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError(f"Wrong number of fields; got {len(fields)}, expected 5")
    minute, hour, day, month, day_of_week = fields
    return CronTrigger(
        minute=minute,
        hour=hour,
        day=day,
        month=month,
        day_of_week=_day_of_week(day_of_week),
        timezone=timezone,
    )


def _day_of_week(field: str) -> str:
    if field in ("*", "?"):
        return "*"
    try:
        expanded, nth_weekday = croniter.expand(f"* * * * {field}")
    except Exception as exc:  # croniter raises several error types
        raise ValueError(f"Invalid day-of-week field {field!r}: {exc}") from exc
    if nth_weekday:
        raise ValueError(f"Unsupported day-of-week field {field!r} (nth-weekday syntax)")
    days = expanded[4]
    if days == ["*"]:
        return "*"
    return ",".join(_DAY_NAMES[int(d) % 7] for d in sorted({int(d) % 7 for d in days}))


def schedule_problem(expr: str) -> str | None:
    """Why the scheduler cannot run ``expr``, or None when it can.

    A schedule that croniter accepts can still be one the scheduler refuses, or
    one that never comes up (``0 0 30 2 *``). A job stored with such a schedule
    is never run, so every place that stores a schedule asks here first.
    """
    try:
        trigger = crontab_trigger(expr)
    except ValueError as exc:
        return str(exc)
    if trigger.get_next_fire_time(None, datetime.now(UTC)) is None:
        return "it never runs: no date matches it"
    return None


def next_fire_times(expr: str, count: int = 1, now: datetime | None = None, timezone=None) -> list[datetime]:
    """The next ``count`` times the scheduler runs ``expr``, oldest first.

    Built from the same trigger the scheduler uses, in the scheduler's time
    zone (the container's) unless ``timezone`` is given. Raises ValueError for
    an expression ``crontab_trigger`` refuses; returns fewer than ``count``
    entries when the schedule runs out.
    """
    trigger = crontab_trigger(expr, timezone=timezone)
    cursor = now or datetime.now(UTC)
    fires: list[datetime] = []
    while len(fires) < count:
        fire = trigger.get_next_fire_time(None, cursor)
        if fire is None:
            break
        fires.append(fire)
        # Cron's resolution is a minute; one second past a run is before the next.
        cursor = fire + timedelta(seconds=1)
    return fires
