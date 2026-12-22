"""Weight data-quality guard.

A single weight reading that jumps more than 5% within 7 days of the previous
non-deleted weight is usually a scale glitch, a typo, or a unit mix-up. The
reading is still real data (never silently dropped), but it gets a quality flag
in ``metadata_json`` so downstream consumers and the user can see it.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

from drhiro_api.models import Measurement

WEIGHT_JUMP_THRESHOLD = 0.05
WEIGHT_JUMP_WINDOW = timedelta(days=7)
WEIGHT_JUMP_FLAG = "weight_jump_gt_5pct_7d"
IMPLAUSIBLE_WEIGHT_FLAG = "implausible_weight"
WEIGHT_MIN_KG = 0.0
WEIGHT_MAX_KG = 400.0


def weight_is_plausible(weight_kg: float | None) -> bool:
    """True when the weight is a physically possible body weight in kg."""
    if weight_kg is None:
        return False
    try:
        w = float(weight_kg)
    except (TypeError, ValueError):
        return False
    return WEIGHT_MIN_KG < w <= WEIGHT_MAX_KG


def apply_implausible_weight_flag(weight_kg: float | None, metadata: dict | None = None) -> dict | None:
    """Flag weight rows <= 0 or > 400 kg. The row is kept, never dropped."""
    md = dict(metadata) if isinstance(metadata, dict) else {}
    if weight_kg is None or weight_is_plausible(weight_kg):
        return md or metadata
    md["quality_flag"] = IMPLAUSIBLE_WEIGHT_FLAG
    md["quality_detail"] = {"weight_kg": weight_kg, "bounds_kg": [WEIGHT_MIN_KG, WEIGHT_MAX_KG]}
    return md


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _soft_delete_filter_available(db: Session) -> bool:
    try:
        from drhiro_api.services.log_intents import schema_capabilities
        return bool(schema_capabilities(db)["ledger_deleted_at"])
    except Exception:
        return False


def apply_weight_jump_flag(
    db: Session,
    user_id: uuid.UUID,
    start_at: datetime,
    weight_kg: float | None,
    metadata: dict | None = None,
) -> dict | None:
    """Return metadata with a quality flag when the new weight jumps >5% in <7d.

    Compares against the latest prior non-deleted weight measurement for the
    same user. Never raises and never mutates the measurement value.
    """
    md = dict(metadata) if isinstance(metadata, dict) else {}
    if weight_kg is None or not weight_is_plausible(weight_kg):
        return md or metadata
    try:
        start_utc = _as_utc(start_at)
        q = db.query(Measurement).filter(
            Measurement.user_id == user_id,
            Measurement.metric_type == "weight",
            Measurement.start_at < start_utc,
        )
        if _soft_delete_filter_available(db):
            q = q.filter(text("measurements.deleted_at IS NULL"))
        # Walk back to the latest PLAUSIBLE prior weight. An implausible row
        # (<=0 or >400kg) must not become the baseline, otherwise the next
        # normal reading would be falsely flagged as a jump.
        prior = None
        prior_weight = None
        for cand in q.order_by(Measurement.start_at.desc()).limit(50).all():
            cw = (cand.value_json or {}).get("weight_kg")
            if not weight_is_plausible(cw):
                continue
            if (cand.metadata_json or {}).get("quality_flag") == IMPLAUSIBLE_WEIGHT_FLAG:
                continue
            prior = cand
            prior_weight = float(cw)  # type: ignore[arg-type]
            break
        if prior is None or prior_weight is None:
            return md or metadata
        gap = start_utc - _as_utc(prior.start_at)
        if gap >= WEIGHT_JUMP_WINDOW:
            return md or metadata
        delta_pct = abs(float(weight_kg) - prior_weight) / prior_weight
        if delta_pct > WEIGHT_JUMP_THRESHOLD:
            md["quality_flag"] = WEIGHT_JUMP_FLAG
            md["quality_detail"] = {
                "prior_weight_kg": prior_weight,
                "prior_measurement_id": str(prior.id),
                "delta_pct": round(delta_pct, 4),
                "gap_hours": round(gap.total_seconds() / 3600.0, 2),
            }
        return md or metadata
    except Exception:
        return md or metadata
