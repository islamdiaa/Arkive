"""A stored schedule is one the scheduler can run, and shown run times are the scheduler's.

croniter accepts expressions APScheduler cannot express, reads an expression in
the zone it is handed, and fires when either day field matches. A job saved
with such a schedule was listed with a next run and never ran.
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from croniter import croniter
from fastapi import HTTPException

from app.services.freshness import _schedule_gap
from app.utils.cron import crontab_trigger, next_fire_times, schedule_problem
from app.utils.cron_validation import validate_cron_expression

NEW_YORK = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)

# croniter 7 calls every one of these valid.
UNSCHEDULABLE = [
    "0 3 L * *",  # last day of the month
    "0 7 * * 5#3",  # third Friday
    "0 23-3 * * *",  # a range that wraps
    "0 23-3/2 * * *",
    "0 0 30 2 *",  # 30 February: the trigger builds and never fires
]

SCHEDULABLE = [
    "0 7 * * *",
    "0 */6 * * *",
    "0 */12 * * *",
    "0 3 * * 0",
    "0 3,15 * * *",
    "0 2 * * 1-5",
    "0 4 * * 7",
    "0 3 1 * *",
    "0 3 1-7 * 0",
    "*/15 * * * *",
]

BOTH_DAY_FIELDS = ["0 3 1,15 * 1", "0 0 */5 * 1-5", "0 3 */2 * 1-5", "0 3 1-7 * 0"]


class TestScheduleProblem:
    @pytest.mark.parametrize("expr", UNSCHEDULABLE)
    def test_names_what_the_scheduler_refuses(self, expr):
        assert croniter.is_valid(expr), "the case only matters while croniter accepts it"
        assert schedule_problem(expr)

    @pytest.mark.parametrize("expr", SCHEDULABLE)
    def test_none_for_a_schedule_that_runs(self, expr):
        assert schedule_problem(expr) is None

    @pytest.mark.parametrize("expr", UNSCHEDULABLE)
    def test_save_is_refused(self, expr):
        with pytest.raises(HTTPException) as caught:
            validate_cron_expression(expr)
        assert caught.value.status_code == 422
        assert "Unsupported cron expression" in caught.value.detail

    @pytest.mark.parametrize("expr", SCHEDULABLE)
    def test_save_is_accepted(self, expr):
        assert validate_cron_expression(f"  {expr} ") == expr


class TestNextFireTimes:
    def test_runs_in_the_schedulers_zone(self):
        # 03:00 in New York is 08:00 UTC in December; croniter fed a UTC "now" said 03:00 UTC.
        fires = next_fire_times("0 3 * * *", count=3, now=NOW, timezone=NEW_YORK)
        assert [f.astimezone(UTC).strftime("%d %H:%M") for f in fires] == ["20 08:00", "21 08:00", "22 08:00"]

    def test_times_advance(self):
        fires = next_fire_times("0 6,18 * * *", count=4, now=NOW, timezone=UTC)
        assert [f.strftime("%d %H") for f in fires] == ["19 18", "20 06", "20 18", "21 06"]

    @pytest.mark.parametrize("expr", BOTH_DAY_FIELDS)
    def test_both_day_fields_must_match(self, expr):
        trigger = crontab_trigger(expr, timezone=UTC)
        fires = next_fire_times(expr, count=6, now=NOW, timezone=UTC)
        assert len(fires) == 6
        # The same instants the scheduler's trigger gives, one after the other.
        cursor = NOW
        for fire in fires:
            assert fire == trigger.get_next_fire_time(None, cursor)
            cursor = fire.replace(second=1)

    def test_first_sunday_of_the_month(self):
        fires = next_fire_times("0 3 1-7 * 0", count=5, now=NOW, timezone=UTC)
        assert all(f.strftime("%A") == "Sunday" and f.day <= 7 for f in fires)

    def test_unsupported_expression_raises(self):
        with pytest.raises(ValueError):
            next_fire_times("0 3 L * *")

    def test_never_firing_schedule_is_empty(self):
        assert next_fire_times("0 0 30 2 *", count=3, now=NOW, timezone=UTC) == []


class TestFreshnessGapFollowsTheScheduler:
    @pytest.mark.parametrize("expr", BOTH_DAY_FIELDS)
    def test_gap_is_measured_between_runs_the_scheduler_makes(self, expr):
        now = NOW.replace(minute=0, second=0, microsecond=0)
        gap = _schedule_gap(expr, now)
        fires = next_fire_times(expr, count=40, now=now, timezone=UTC)
        real = max((b - a).total_seconds() for a, b in zip(fires, fires[1:])) / 3600
        either = [croniter(expr, now).get_next(datetime)]
        it = croniter(expr, now)
        for _ in range(40):
            either.append(it.get_next(datetime))
        either_gap = max((b - a).total_seconds() for a, b in zip(either, either[1:])) / 3600
        # Reading the day fields as "either" gives runs the scheduler never makes
        # and so a shorter gap: the job would be called stale while on schedule.
        assert either_gap < real
        assert gap is not None and gap > either_gap

    @pytest.mark.parametrize(
        "expr,hours", [("0 7 * * *", 24), ("0 6,18 * * *", 12), ("0 3 * * 0", 168), ("0 2 * * 1-5", 72)]
    )
    def test_ordinary_schedules_keep_their_gap(self, expr, hours):
        assert _schedule_gap(expr, NOW.replace(minute=0, second=0, microsecond=0)) == hours
