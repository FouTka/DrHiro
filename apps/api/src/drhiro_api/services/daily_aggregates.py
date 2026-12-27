"""Daily health rollups derived from measurements (daily_aggregates backfill).

`daily_aggregates` was only ever written by the Mi Fitness CSV importer
(`services/mifitness_import.py`); the dashboard/trends read measurements live
via `services/series.py`. This module builds idempotent daily rows from the
same measurement rows using the SAME day-attribution and dedup semantics:

- steps: interval-midpoint day in the row's source timezone, `_dedup_steps`
- sleep: wake-up day, `_dedup_sleep` (deep/light stage rows overlap)
- heart_rate: local calendar day in the source timezone; avg/min/max of bpm

Only health metrics are rolled up — nutrition, water and weight stay live
queries and are never written here.

Idempotency: deterministic source_record_id (`agg:<provider>:<metric>:<day>`)
and INSERT .. ON CONFLICT (user_id, local_date, metric_type) DO UPDATE with a
`IS DISTINCT FROM` guard, so a second run changes zero rows (same counts and
checksums, including updated_at).
"""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

from drhiro_api.models import Measurement, User
from drhiro_api.services.day_boundary import (
    local_calendar_date,
    measurement_day,
    sleep_day,
    source_tz_of,
)
from drhiro_api.services.series import _dedup_sleep, _dedup_steps

ROLLUP_METRICS = ("steps", "sleep", "heart_rate")


def _rec(m: Measurement) -> dict:
    return {
        "start_at": m.start_at,
        "end_at": m.end_at or m.start_at,
        "value_json": m.value_json or {},
        "source_provider": m.source_provider,
        "metadata_json": m.metadata_json,
    }


def _dominant_provider(recs: list[dict]) -> str | None:
    counts: dict[str, int] = {}
    for r in recs:
        sp = r.get("source_provider") or "unknown"
        counts[sp] = counts.get(sp, 0) + 1
    return max(counts, key=lambda k: counts[k]) if counts else None


def _num_out(v: float):
    return int(v) if float(v).is_integer() else round(float(v), 1)


def _build_rows(user: User, start: date, end: date, rows: list[Measurement]) -> list[dict]:
    """Return daily_aggregates row dicts for one user in [start, end]."""
    out: list[dict] = []
    tz = user.timezone
    by_metric: dict[str, dict[date, list[dict]]] = {m: {} for m in ROLLUP_METRICS}
    hr_vals: dict[date, list[float]] = {}

    for m in rows:
        rec = _rec(m)
        if m.metric_type == "steps":
            d = measurement_day(rec, tz)
            if d is not None and start <= d <= end:
                by_metric["steps"].setdefault(d, []).append(rec)
        elif m.metric_type == "sleep":
            d = sleep_day(rec, tz)
            if d is not None and start <= d <= end:
                by_metric["sleep"].setdefault(d, []).append(rec)
        elif m.metric_type == "heart_rate":
            d = local_calendar_date(m.start_at, source_tz_of(m.metadata_json, tz))
            if d is not None and start <= d <= end:
                by_metric["heart_rate"].setdefault(d, []).append(rec)
                vj = m.value_json or {}
                v = None
                for k in ("bpm", "heart_rate", "value"):
                    if vj.get(k) is not None:
                        v = float(vj[k])
                        break
                if v is not None:
                    hr_vals.setdefault(d, []).append(v)

    for d, recs in sorted(by_metric["steps"].items()):
        provider = _dominant_provider(recs)
        out.append({
            "local_date": d.isoformat(), "metric_type": "steps",
            "value_json": {"steps": int(_dedup_steps(recs))},
            "source_count": len(recs), "source_provider": provider,
            "source_record_id": f"agg:{provider}:steps:{d.isoformat()}",
        })
    for d, recs in sorted(by_metric["sleep"].items()):
        provider = _dominant_provider(recs)
        out.append({
            "local_date": d.isoformat(), "metric_type": "sleep",
            "value_json": {"duration_min": int(_dedup_sleep(recs))},
            "source_count": len(recs), "source_provider": provider,
            "source_record_id": f"agg:{provider}:sleep:{d.isoformat()}",
        })
    for d, recs in sorted(by_metric["heart_rate"].items()):
        vals = hr_vals.get(d, [])
        if not vals:
            continue
        provider = _dominant_provider(recs)
        out.append({
            "local_date": d.isoformat(), "metric_type": "heart_rate",
            "value_json": {
                "avg_bpm": _num_out(sum(vals) / len(vals)),
                "min_bpm": _num_out(min(vals)),
                "max_bpm": _num_out(max(vals)),
                "zones": {"warm_up": 0, "fat_burning": 0, "aerobic": 0,
                          "anaerobic": 0, "extreme": 0},
                "abnormal_count": 0,
            },
            "source_count": len(recs), "source_provider": provider,
            "source_record_id": f"agg:{provider}:heart_rate:{d.isoformat()}",
        })
    return out


_UPSERT = text(
    """
    INSERT INTO daily_aggregates
        (id, user_id, local_date, metric_type, value_json, coverage_score,
         source_count, computed_at, created_at, updated_at,
         source_provider, source_record_id)
    VALUES
        (:id, :user_id, :local_date, :metric_type, CAST(:value_json AS json), NULL,
         :source_count, now(), now(), now(),
         :source_provider, :source_record_id)
    ON CONFLICT (user_id, local_date, metric_type) DO UPDATE SET
        value_json = EXCLUDED.value_json,
        coverage_score = EXCLUDED.coverage_score,
        source_count = EXCLUDED.source_count,
        computed_at = now(),
        updated_at = now(),
        source_provider = EXCLUDED.source_provider,
        source_record_id = EXCLUDED.source_record_id
    WHERE daily_aggregates.value_json::text IS DISTINCT FROM EXCLUDED.value_json::text
       OR daily_aggregates.coverage_score IS DISTINCT FROM EXCLUDED.coverage_score
       OR daily_aggregates.source_count IS DISTINCT FROM EXCLUDED.source_count
       OR daily_aggregates.source_provider IS DISTINCT FROM EXCLUDED.source_provider
       OR daily_aggregates.source_record_id IS DISTINCT FROM EXCLUDED.source_record_id
    RETURNING (xmax = 0) AS inserted
    """
)


def backfill_daily_aggregates(
    db: Session,
    start: date,
    end: date,
    user_id: uuid.UUID | None = None,
) -> dict:
    """Idempotent upsert of derived daily rollups for [start, end].

    Returns {"inserted": n, "updated": n, "unchanged": n, "rows": n}.
    """
    q_users = db.query(User)
    if user_id is not None:
        q_users = q_users.filter(User.id == user_id)
    users = q_users.all()

    # Widen the SQL window: source-timezone attribution can pull a row whose
    # start_at sits a couple of days before local midnight of `start`.
    start_dt = datetime.combine(start, datetime.min.time(), tzinfo=timezone.utc) - timedelta(days=2)
    end_dt = datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc) + timedelta(days=2)
    report = {"inserted": 0, "updated": 0, "unchanged": 0, "rows": 0}

    for user in users:
        # Respect the soft-delete column only when the schema has it (same
        # guard as services.series).
        from drhiro_api.services.series import _guard_soft_deleted
        q = (db.query(Measurement)
             .filter(Measurement.user_id == user.id,
                     Measurement.metric_type.in_(ROLLUP_METRICS),
                     Measurement.start_at >= start_dt,
                     Measurement.start_at < end_dt))
        q = _guard_soft_deleted(q, db)
        rows = q.order_by(Measurement.start_at.asc()).all()
        built = _build_rows(user, start, end, rows)
        for r in built:
            res = db.execute(_UPSERT, {
                "id": uuid.uuid4(),
                "user_id": user.id,
                "local_date": r["local_date"],
                "metric_type": r["metric_type"],
                "value_json": json.dumps(r["value_json"], sort_keys=True),
                "source_count": r["source_count"],
                "source_provider": r["source_provider"],
                "source_record_id": r["source_record_id"],
            }).fetchone()
            if res is None:
                report["unchanged"] += 1
            elif res[0]:
                report["inserted"] += 1
            else:
                report["updated"] += 1
        report["rows"] += len(built)
    db.commit()
    return report
