"""daily_aggregates periodic job (0.12.0 next pass).

The scheduler now runs the health rollup daily at 04:00. These tests pin the
worker job itself: it writes one health-only day for all users, never writes
nutrition/water/weight, and a second run changes zero rows.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from drhiro_api.models import DailyAggregate, Measurement, User
from drhiro_worker.jobs_daily_aggregates import run_daily_aggregates


def _user(db):
    u = User(display_name="Rollup Test User", timezone="Europe/Zagreb")
    db.add(u)
    db.flush()
    db.commit()
    return u


def _meas(db, user, metric, start, end=None, vj=None, rid=None):
    m = Measurement(
        user_id=user.id,
        metric_type=metric,
        start_at=start,
        end_at=end,
        value_json=vj or {},
        source_provider="health_connect",
        source_record_id=rid,
        metadata_json={"source_timezone": "Europe/Zagreb"},
    )
    db.add(m)
    db.flush()
    db.commit()
    return m


def test_periodic_daily_aggregates_job_health_only_and_idempotent(db):
    u = _user(db)
    # Steps: one daily total anchored at Zagreb midnight (= 23:00Z previous day).
    _meas(db, u, "steps",
          datetime(2026, 12, 15, 23, tzinfo=timezone.utc),
          datetime(2026, 12, 16, 23, tzinfo=timezone.utc),
          {"count": 4321}, "steps-day")
    # Out-of-scope metrics must never be rolled up.
    _meas(db, u, "water", datetime(2026, 12, 16, 10, tzinfo=timezone.utc),
          vj={"amount_ml": 500}, rid="water-1")
    _meas(db, u, "weight", datetime(2026, 12, 16, 8, tzinfo=timezone.utc),
          vj={"weight_kg": 80.0}, rid="weight-1")

    day = date(2026, 12, 16)
    first = run_daily_aggregates(day=day)
    assert first["inserted"] >= 1
    assert first["rows"] >= 1

    metrics = {m for m, in db.query(DailyAggregate.metric_type).distinct().all()}
    assert metrics <= {"steps", "sleep", "heart_rate"}, metrics
    assert ("2026-12-16", "steps") in {
        (str(r.local_date), r.metric_type) for r in db.query(DailyAggregate).all()
    }

    second = run_daily_aggregates(day=day)
    assert second["inserted"] == 0
    assert second["updated"] == 0
    assert second["unchanged"] == first["rows"]
    assert second["rows"] == first["rows"]