"""daily_aggregates backfill tests: semantics, shape, idempotency, scope.

Synthetic fixtures only. Verifies steps (dedup + midpoint day), sleep (wake
day + overlap dedup), heart_rate (avg/min/max) and that running the backfill
twice changes nothing. Nutrition/water/weight are never rolled up.
"""
from __future__ import annotations

from datetime import datetime, timezone

from drhiro_api.models import DailyAggregate, Measurement, User
from drhiro_api.services.daily_aggregates import backfill_daily_aggregates


def _user(db):
    u = User(display_name="Test User", timezone="Europe/Zagreb")
    db.add(u); db.flush(); db.commit()
    return u


def _meas(db, user, metric, start, end=None, vj=None, provider="health_connect", rid=None):
    m = Measurement(
        user_id=user.id, metric_type=metric, start_at=start, end_at=end,
        value_json=vj or {}, source_provider=provider,
        source_record_id=rid or f"m-{metric}-{start.isoformat()}",
        metadata_json={"source_timezone": "Europe/Zagreb"},
    )
    db.add(m); db.flush(); db.commit()
    return m


def test_backfill_steps_sleep_hr_shapes_and_idempotency(db):
    from datetime import date
    u = _user(db)
    # Steps: one daily total anchored at Zagreb midnight (=23:00Z prev day)
    _meas(db, u, "steps",
          datetime(2026, 12, 15, 23, tzinfo=timezone.utc),
          datetime(2026, 12, 16, 23, tzinfo=timezone.utc),
          {"count": 4321}, rid="steps-daily-2026-12-16")
    # Sleep: overlapping night session + stage sub-record for the same night
    _meas(db, u, "sleep",
          datetime(2026, 12, 15, 22, 30, tzinfo=timezone.utc),
          datetime(2026, 12, 16, 5, 30, tzinfo=timezone.utc),
          {"duration_min": 420}, rid="sleep-main")
    _meas(db, u, "sleep",
          datetime(2026, 12, 15, 22, 30, tzinfo=timezone.utc),
          datetime(2026, 12, 16, 0, 30, tzinfo=timezone.utc),
          {"duration_min": 120}, rid="sleep-stage")
    # Heart rate: two samples on the same local day
    _meas(db, u, "heart_rate", datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc),
          vj={"bpm": 60}, rid="hr-1")
    _meas(db, u, "heart_rate", datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
          vj={"bpm": 80}, rid="hr-2")
    # Out-of-scope metrics must never be rolled up
    _meas(db, u, "water", datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
          vj={"amount_ml": 500})
    _meas(db, u, "weight", datetime(2026, 12, 16, 8, 0, tzinfo=timezone.utc),
          vj={"weight_kg": 80.0})

    start, end = date(2026, 12, 15), date(2026, 12, 17)
    r1 = backfill_daily_aggregates(db, start, end)
    assert r1["inserted"] == 3 and r1["updated"] == 0 and r1["unchanged"] == 0

    rows = {(r.local_date, r.metric_type): r for r in db.query(DailyAggregate).all()}
    assert set(rows) == {
        ("2026-12-16", "steps"), ("2026-12-16", "sleep"), ("2026-12-16", "heart_rate")
    }
    steps = rows[("2026-12-16", "steps")]
    assert steps.value_json == {"steps": 4321}
    assert steps.source_provider == "health_connect"
    assert steps.source_count == 1
    assert steps.source_record_id == "agg:health_connect:steps:2026-12-16"

    sleep = rows[("2026-12-16", "sleep")]
    assert sleep.value_json == {"duration_min": 420}
    assert sleep.source_count == 2

    hr = rows[("2026-12-16", "heart_rate")]
    assert hr.value_json["avg_bpm"] == 70
    assert hr.value_json["min_bpm"] == 60 and hr.value_json["max_bpm"] == 80
    assert hr.source_count == 2

    snapshot = {
        k: (r.id, r.value_json, r.source_count, r.source_provider,
            r.source_record_id, r.computed_at, r.updated_at)
        for k, r in rows.items()
    }
    # Second run: identical counts and row checksum (no updates).
    r2 = backfill_daily_aggregates(db, start, end)
    assert r2 == {"inserted": 0, "updated": 0, "unchanged": 3, "rows": 3}
    db.expire_all()
    after = {
        (r.local_date, r.metric_type): (r.id, r.value_json, r.source_count,
                                        r.source_provider, r.source_record_id,
                                        r.computed_at, r.updated_at)
        for r in db.query(DailyAggregate).all()
    }
    assert after == snapshot
