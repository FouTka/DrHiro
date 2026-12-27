"""Regression: soft-deleted measurements are invisible to the data-points API."""
from __future__ import annotations

from datetime import datetime, timezone

from tests.conftest import auth_headers

from drhiro_api.models import Measurement


def _meas(db, user, *, deleted: bool, rid: str):
    m = Measurement(
        user_id=user.id,
        metric_type="weight",
        start_at=datetime(2026, 8, 1, 7, 0, tzinfo=timezone.utc),
        end_at=datetime(2026, 8, 1, 7, 0, tzinfo=timezone.utc),
        value_json={"weight_kg": 80.0},
        unit="kg",
        source_provider="test",
        source_record_id=rid,
        recording_method="manual",
        deleted_at=datetime(2026, 8, 2, 0, 0, tzinfo=timezone.utc) if deleted else None,
    )
    db.add(m)
    db.commit()
    db.refresh(m)
    return m


def test_soft_deleted_measurement_hidden_from_list_and_by_id(client, db, user_a):
    live = _meas(db, user_a, deleted=False, rid="live-1")
    gone = _meas(db, user_a, deleted=True, rid="gone-1")

    r = client.get("/api/v1/data-points?metric_type=weight", headers=auth_headers(user_a))
    assert r.status_code == 200, r.text
    ids = [it["id"] for it in r.json()["items"]]
    assert str(live.id) in ids
    assert str(gone.id) not in ids
    assert r.json()["count"] == 1

    # By-id lookup (PATCH/DELETE use _get_measurement) must 404 on soft-deleted.
    r = client.patch(
        f"/api/v1/data-points/{gone.id}",
        json={"value": {"weight_kg": 99.0}},
        headers=auth_headers(user_a),
    )
    assert r.status_code == 404
    r = client.delete(f"/api/v1/data-points/{gone.id}", headers=auth_headers(user_a))
    assert r.status_code == 404

    # The live row is still addressable.
    r = client.patch(
        f"/api/v1/data-points/{live.id}",
        json={"value": {"weight_kg": 81.0}},
        headers=auth_headers(user_a),
    )
    assert r.status_code == 200, r.text
