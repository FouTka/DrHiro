"""Regression: soft-deleted activities are invisible to API reads, charts and rollups."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from tests.conftest import auth_headers

from drhiro_api.models import Activity
from drhiro_api.services.series import daily_series


def _activity(db, user, *, day: date, kcal: float, title: str, deleted: bool):
    a = Activity(
        user_id=user.id,
        activity_date=day,
        title=title,
        calories_burned=kcal,
        deleted_at=datetime(2026, 8, 2, 0, 0, tzinfo=timezone.utc) if deleted else None,
    )
    db.add(a)
    db.commit()
    db.refresh(a)
    return a


def test_soft_deleted_activity_hidden_from_activities_date_and_days(client, db, user_a):
    day = datetime.now(timezone.utc).date() - timedelta(days=1)
    live = _activity(db, user_a, day=day, kcal=200.0, title="Live", deleted=False)
    gone = _activity(db, user_a, day=day, kcal=123.0, title="Gone", deleted=True)

    # ?date= view
    r = client.get(f"/api/v1/activities?date={day.isoformat()}", headers=auth_headers(user_a))
    assert r.status_code == 200, r.text
    body = r.json()
    ids = [it["id"] for it in body["items"]]
    assert str(live.id) in ids
    assert str(gone.id) not in ids
    assert body["total_burned"] == 200.0

    # ?days= view
    r = client.get("/api/v1/activities?days=30", headers=auth_headers(user_a))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["days"].get(day.isoformat()) == 200.0
    assert body["total_burned"] == 200.0
    assert body["sessions_by_day"].get(day.isoformat()) == 1


def test_soft_deleted_activity_hidden_from_activity_kcal_logged_series(db, user_a):
    day = date(2026, 8, 1)
    _activity(db, user_a, day=day, kcal=200.0, title="Live", deleted=False)
    _activity(db, user_a, day=day, kcal=123.0, title="Gone", deleted=True)

    out = daily_series(db, user_a, "activity_kcal_logged", day, day)
    assert len(out) == 1
    assert out[0].value == 200.0
    assert out[0].n == 1


def test_soft_deleted_activity_hidden_from_energy_balance(client, db, user_a):
    day = (datetime.now(timezone.utc).date() - timedelta(days=1))
    _activity(db, user_a, day=day, kcal=200.0, title="Live", deleted=False)
    _activity(db, user_a, day=day, kcal=123.0, title="Gone", deleted=True)

    r = client.get("/api/v1/energy-balance?days=30", headers=auth_headers(user_a))
    assert r.status_code == 200, r.text
    pts = {p["date"]: p for p in r.json()["points"]}
    assert pts[day.isoformat()]["sport_kcal"] == 200.0
