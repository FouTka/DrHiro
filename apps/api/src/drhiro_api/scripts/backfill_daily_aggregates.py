#!/usr/bin/env python3
"""Backfill daily_aggregates from measurements for a date range.

Usage:
    DRHIRO_DATABASE_URL=... python -m drhiro_api.scripts.backfill_daily_aggregates \
        --start 2026-10-02 --end 2026-12-17
"""
from __future__ import annotations

import argparse
from datetime import date

from drhiro_api.db import SessionLocal
from drhiro_api.services.daily_aggregates import backfill_daily_aggregates


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", required=True, help="YYYY-MM-DD")
    ap.add_argument("--end", required=True, help="YYYY-MM-DD")
    args = ap.parse_args()
    db = SessionLocal()
    try:
        report = backfill_daily_aggregates(
            db, date.fromisoformat(args.start), date.fromisoformat(args.end)
        )
        print(report)
    finally:
        db.close()


if __name__ == "__main__":
    main()
