"""Regression: null-amount water/drink rows contribute zero and are not counted."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from tests.conftest import auth_headers

from drhiro_api.models import Measurement
from drhiro_api.routers.dashboard import _measurements_since
from drhiro_api.services.series import daily_series


def _water(db, user, *, ml, category, when, rid):
    db.add(
        Measurement(
            user_id=user.id,
            metric_type="water",
            start_at=when,
            end_at=when,
            value_json={"amount_ml": ml, "category": category},
            unit="ml",
            source_provider="test",
            source_record_id=rid,
            recording_method="manual",
        )
    )
    db.commit()


def test_null_amount_water_row_excluded_from_aggregates(client, db, user_a):
    now = datetime.now(timezone.utc)
    _water(db, user_a, ml=None, category="coffee", when=now, rid="null-water-1")
    _water(db, user_a, ml=250.0, category="water", when=now, rid="real-water-1")

    # Raw store still holds both rows (no DB writes / deletes).
    assert db.query(Measurement).filter(
        Measurement.user_id == user_a.id, Measurement.metric_type == "water"
    ).count() == 2

    # _measurements_since excludes the null row (no phantom water_last / counts).
    rows = _measurements_since(db, user_a.id, 30)
    water_rows = [r for r in rows if r["metric_type"] == "water"]
    assert len(water_rows) == 1
    assert water_rows[0]["value_json"]["amount_ml"] == 250.0

    # Dashboard today aggregates count only the real row.
    r = client.get("/api/v1/dashboard/today", headers=auth_headers(user_a))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["water_ml_today"] == 250.0
    assert body["liquids_today"]["total_ml"] == 250.0
    assert body["liquids_today"]["coffee"] == 0

    # daily_series water_ml counts only the real row.
    today = now.astimezone().date()
    sv = daily_series(db, user_a, "water_ml", today - timedelta(days=1), today + timedelta(days=1))
    assert sum(d.value or 0 for d in sv) == 250.0

    # Liquids bucketed endpoint counts only the real row.
    r = client.get("/api/v1/trends/liquids?granularity=day", headers=auth_headers(user_a))
    assert r.status_code == 200, r.text
    total = sum((p.get("total_ml") or 0) for p in r.json()["points"])
    assert total == 250.0
