"""Regression: bulk weight importers apply jump + plausibility quality flags."""
from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime, timezone

from tests.conftest import auth_headers

from drhiro_api.models import Measurement
from drhiro_api.services.mifitness_import import run_import

JUMP = "weight_jump_gt_5pct_7d"
IMPLAUSIBLE = "implausible_weight"


def _weights(db, user):
    return (
        db.query(Measurement)
        .filter(Measurement.user_id == user.id, Measurement.metric_type == "weight")
        .order_by(Measurement.start_at)
        .all()
    )


def _xiaomi_upload(client, user, rows, filename="BODY_20261217.csv"):
    csv_text = "date,weight\n" + "\n".join(rows) + "\n"
    return client.post(
        "/api/v1/import/xiaomi-csv",
        files={"file": (filename, io.BytesIO(csv_text.encode()), "text/csv")},
        headers=auth_headers(user),
    )


def _mifit_zip(rows):
    raw_header = "Uid,Sid,Key,Time,Value,UpdateTime\n"
    lines = []
    for i, (iso, kg) in enumerate(rows):
        ts = int(datetime.fromisoformat(iso).replace(tzinfo=timezone.utc).timestamp())
        val = json.dumps({"weight": kg}).replace('"', '""')
        lines.append(f'u1,sid{i},weight,{ts},"{val}",{ts}')
    raw = raw_header + "\n".join(lines) + "\n"
    daily = "Uid,Sid,Tag,Key,Time,Value,UpdateTime\n"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("u1_hlth_center_fitness_data.csv", raw)
        zf.writestr("u1_hlth_center_aggregated_fitness_data.csv", daily)
    return buf.getvalue()


def _mifit_import(db, user, rows):
    return run_import(
        db,
        user=user,
        source=_mifit_zip(rows),
        password="",
        dry_run=False,
        import_filename="test.zip",
    )


# ── Xiaomi CSV importer ─────────────────────────────────────────────────────

def test_xiaomi_weight_spike_and_drop_flagged(client, db, user_a):
    r = _xiaomi_upload(client, user_a, [
        "2026-08-01 07:00:00,80.0",   # baseline
        "2026-08-02 07:00:00,80.5",   # +0.6% clean
        "2026-08-03 07:00:00,86.0",   # +6.8% spike -> flagged
        "2026-08-04 07:00:00,75.0",   # -12.8% drop  -> flagged
    ])
    assert r.status_code == 200, r.text
    assert r.json()["accepted"] == 4
    db.expire_all()
    rows = _weights(db, user_a)
    assert len(rows) == 4
    assert "quality_flag" not in (rows[0].metadata_json or {})
    assert "quality_flag" not in (rows[1].metadata_json or {})
    assert rows[2].metadata_json["quality_flag"] == JUMP
    assert rows[2].value_json["weight_kg"] == 86.0  # kept, not dropped
    assert rows[3].metadata_json["quality_flag"] == JUMP


def test_xiaomi_clean_weight_series_unflagged(client, db, user_a):
    r = _xiaomi_upload(client, user_a, [
        "2026-08-01 07:00:00,80.0",
        "2026-08-02 07:00:00,80.5",
        "2026-08-03 07:00:00,81.0",
    ])
    assert r.status_code == 200, r.text
    db.expire_all()
    rows = _weights(db, user_a)
    assert len(rows) == 3
    assert all("quality_flag" not in (m.metadata_json or {}) for m in rows)


def test_xiaomi_implausible_row_does_not_poison_baseline(client, db, user_a):
    r = _xiaomi_upload(client, user_a, [
        "2026-08-01 07:00:00,80.0",
        "2026-08-02 07:00:00,999.0",  # implausible: flagged, NOT baseline
        "2026-08-03 07:00:00,80.6",   # must compare against 80.0 -> unflagged
    ])
    assert r.status_code == 200, r.text
    db.expire_all()
    rows = _weights(db, user_a)
    assert len(rows) == 3
    assert "quality_flag" not in (rows[0].metadata_json or {})
    assert rows[1].metadata_json["quality_flag"] == IMPLAUSIBLE
    assert rows[1].value_json["weight_kg"] == 999.0  # kept, flagged
    assert "quality_flag" not in (rows[2].metadata_json or {})


def test_xiaomi_zero_weight_implausible(client, db, user_a):
    r = _xiaomi_upload(client, user_a, [
        "2026-08-01 07:00:00,0",
        "2026-08-02 07:00:00,80.0",
    ])
    assert r.status_code == 200, r.text
    db.expire_all()
    rows = _weights(db, user_a)
    assert rows[0].metadata_json["quality_flag"] == IMPLAUSIBLE
    assert "quality_flag" not in (rows[1].metadata_json or {})


# ── Mi Fitness importer ──────────────────────────────────────────────────────

def test_mifitness_weight_spike_and_drop_flagged(db, user_a):
    report = _mifit_import(db, user_a, [
        ("2026-08-01T07:00:00", 80.0),
        ("2026-08-02T07:00:00", 80.5),
        ("2026-08-03T07:00:00", 86.0),
        ("2026-08-04T07:00:00", 75.0),
    ])
    assert report["raw"]["inserted"] == 4
    db.expire_all()
    rows = _weights(db, user_a)
    assert len(rows) == 4
    assert "quality_flag" not in (rows[0].metadata_json or {})
    assert "quality_flag" not in (rows[1].metadata_json or {})
    assert rows[2].metadata_json["quality_flag"] == JUMP
    assert rows[3].metadata_json["quality_flag"] == JUMP


def test_mifitness_weight_out_of_order_rows_chronological(db, user_a):
    # File order is NOT chronological; the importer must sort.
    report = _mifit_import(db, user_a, [
        ("2026-08-03T07:00:00", 86.0),  # spike, but sent first
        ("2026-08-01T07:00:00", 80.0),  # baseline
        ("2026-08-02T07:00:00", 80.5),  # clean
    ])
    assert report["raw"]["inserted"] == 3
    db.expire_all()
    rows = _weights(db, user_a)
    assert [r.value_json["weight_kg"] for r in rows] == [80.0, 80.5, 86.0]
    assert "quality_flag" not in (rows[0].metadata_json or {})
    assert "quality_flag" not in (rows[1].metadata_json or {})
    assert rows[2].metadata_json["quality_flag"] == JUMP


def test_mifitness_clean_series_unflagged(db, user_a):
    _mifit_import(db, user_a, [
        ("2026-08-01T07:00:00", 80.0),
        ("2026-08-02T07:00:00", 80.5),
        ("2026-08-03T07:00:00", 81.0),
    ])
    db.expire_all()
    rows = _weights(db, user_a)
    assert len(rows) == 3
    assert all("quality_flag" not in (m.metadata_json or {}) for m in rows)


def test_mifitness_implausible_row_does_not_poison_baseline(db, user_a):
    _mifit_import(db, user_a, [
        ("2026-08-01T07:00:00", 80.0),
        ("2026-08-02T07:00:00", 999.0),
        ("2026-08-03T07:00:00", 80.6),
    ])
    db.expire_all()
    rows = _weights(db, user_a)
    assert len(rows) == 3
    assert "quality_flag" not in (rows[0].metadata_json or {})
    assert rows[1].metadata_json["quality_flag"] == IMPLAUSIBLE
    assert "quality_flag" not in (rows[2].metadata_json or {})
    assert rows[2].value_json["weight_kg"] == 80.6
