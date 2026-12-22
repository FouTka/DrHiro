"""Worker job: daily health rollups into `daily_aggregates` (spec §2.4).

`daily_aggregates` had no scheduled writer — only the Mi Fitness CSV importer
inserted rows — while the dashboard/trends read measurements live through
services.series.py. This periodic job fills that gap with the idempotent,
health-only rollup in services.daily_aggregates.backfill_daily_aggregates.

Scope guard: only steps / sleep / heart_rate are rolled up. Nutrition, water
and weight are never written here; they stay live queries.
"""
from __future__ import annotations

import logging
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from drhiro_api.db import SessionLocal
from drhiro_api.services.daily_aggregates import backfill_daily_aggregates

log = logging.getLogger(__name__)


def _today_local() -> date:
    tz = ZoneInfo(os.environ.get("DRHIRO_SYSTEM_TZ", "Europe/Zagreb"))
    return datetime.now(tz).date()


LOOKBACK_DAYS = 7


def run_daily_aggregates(user_id=None, day: date | None = None) -> dict:
    """Roll up the last LOOKBACK_DAYS local calendar days (default window).

    A single `day` restricts the run to that day. The rolling window exists
    because Health Connect syncs arrive mid-morning: a 04:00 run only sees
    days that synced by then, and without a lookback a late-synced day would
    never be rolled up.

    All users, or a single `user_id`. Idempotent: the service upserts by
    (user_id, local_date, metric_type) with an IS DISTINCT FROM guard, so a
    second run reports zero inserted/updated.
    """
    if day is not None:
        start = end = day
    else:
        end = _today_local()
        start = end - timedelta(days=LOOKBACK_DAYS - 1)
    db = SessionLocal()
    try:
        report = backfill_daily_aggregates(db, start, end, user_id=user_id)
        log.info("daily_aggregates %s..%s -> %s", start, end, report)
        return report
    finally:
        db.close()