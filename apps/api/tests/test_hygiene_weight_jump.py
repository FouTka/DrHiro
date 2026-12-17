"""Regression: weight jumps >5% within 7 days get a quality flag, not dropped."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from tests.conftest import auth_headers, link_device

from drhiro_api.models import Measurement


def _weights(db, user):
    return (
        db.query(Measurement)
        .filter(Measurement.user_id == user.id, Measurement.metric_type == "weight")
        .order_by(Measurement.start_at)
        .all()
    )


def test_manual_weight_jump_flagged_and_retained(client, db, user_a):
    t0 = datetime(2026, 8, 1, 7, 0, tzinfo=timezone.utc)
    r1 = client.post(
        "/api/v1/ingest/manual/weight",
        json={"weight_kg": 80.0, "measured_at": t0.isoformat()},
        headers=auth_headers(user_a),
    )
    assert r1.status_code == 200, r1.text
    r2 = client.post(
        "/api/v1/ingest/manual/weight",
        json={"weight_kg": 86.0, "measured_at": (t0 + timedelta(days=2)).isoformat()},
        headers=auth_headers(user_a),
    )
    assert r2.status_code == 200, r2.text

    db.expire_all()
    rows = _weights(db, user_a)
    assert len(rows) == 2
    assert rows[0].metadata_json is None or "quality_flag" not in (rows[0].metadata_json or {})
    assert rows[1].value_json["weight_kg"] == 86.0
    assert rows[1].metadata_json["quality_flag"] == "weight_jump_gt_5pct_7d"
    assert rows[1].metadata_json["quality_detail"]["prior_weight_kg"] == 80.0


def test_weight_jump_over_7_days_not_flagged(client, db, user_a):
    t0 = datetime(2026, 8, 1, 7, 0, tzinfo=timezone.utc)
    for kg, dt in ((80.0, t0), (90.0, t0 + timedelta(days=8))):
        r = client.post(
            "/api/v1/ingest/manual/weight",
            json={"weight_kg": kg, "measured_at": dt.isoformat()},
            headers=auth_headers(user_a),
        )
        assert r.status_code == 200, r.text
    db.expire_all()
    rows = _weights(db, user_a)
    assert "quality_flag" not in (rows[1].metadata_json or {})


def test_small_weight_change_not_flagged(client, db, user_a):
    t0 = datetime(2026, 8, 1, 7, 0, tzinfo=timezone.utc)
    for kg, dt in ((80.0, t0), (83.0, t0 + timedelta(days=2))):
        r = client.post(
            "/api/v1/ingest/manual/weight",
            json={"weight_kg": kg, "measured_at": dt.isoformat()},
            headers=auth_headers(user_a),
        )
        assert r.status_code == 200, r.text
    db.expire_all()
    rows = _weights(db, user_a)
    assert "quality_flag" not in (rows[1].metadata_json or {})


def test_health_connect_weight_jump_flagged(client, db, user_a):
    inst = link_device(db, user_a)
    records = []
    for i, (kg, dt) in enumerate((
        (80.0, "2026-08-01T07:00:00Z"),
        (86.0, "2026-08-03T07:00:00Z"),
    )):
        records.append({
            "source_record_id": f"weight-{i}",
            "record_type": "WeightRecord",
            "start_at": dt,
            "end_at": dt,
            "source_timezone": "Europe/Zagreb",
            "values": {"weight_kg": kg},
            "device": {"model": "TestPhone"},
        })
    r = client.post(
        "/api/v1/ingest/health-connect/batch",
        json={"installation_id": inst, "batch_id": "weight-jump-batch-1", "records": records},
        headers=auth_headers(user_a),
    )
    assert r.status_code == 200, r.text
    assert r.json()["accepted"] == 2

    db.expire_all()
    rows = _weights(db, user_a)
    assert len(rows) == 2
    assert rows[1].value_json["weight_kg"] == 86.0
    assert rows[1].metadata_json["quality_flag"] == "weight_jump_gt_5pct_7d"
    assert rows[1].metadata_json["source_timezone"] == "Europe/Zagreb"
