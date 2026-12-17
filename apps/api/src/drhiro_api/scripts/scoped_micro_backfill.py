"""Scoped micro backfill for unmatched confirmed meal items (0.12.0 next pass).

Links ONLY items with micro_food_id IS NULL in CONFIRMED meals. Never touches
an existing match (no blind re-match, no downgrade).

Classification first: rows that are logging debris (bracketed UTC timestamps,
heartbeat polls, "already included/in ...", "for breakfast", "Change the steak
weight") are excluded and reported, not matched.

Resolution per distinct display_name:
  1. explicit mapping (verified local `foods` row or USDA FDC id) — used when the
     matcher is blocked by annotation parentheticals or has no local row;
  2. the existing matcher (match_item_to_food) when it scores >= 0.85 or the
     candidate's base name equals the item name;
  3. otherwise unresolved (reported, never guessed).

Provenance: FDC rows are recorded through the existing food_micro_backfill
audit (source='usda_search'); local rows keep their own source. No web values
are imported by this script.

Usage:
    python -m drhiro_api.scripts.scoped_micro_backfill --dry-run
    python -m drhiro_api.scripts.scoped_micro_backfill --apply
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from collections import Counter, defaultdict

from drhiro_api.db import SessionLocal
from drhiro_api.models import Food, Meal, MealItem
from drhiro_api.services import food_micros as fm
from drhiro_api.services.intake_match import match_item_to_food

# --- debris: non-food annotations, never a food -------------------------------
DEBRIS_PATTERNS = [
    r"\[\w{3} \d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC\]",  # bracketed UTC timestamp
    r"heartbeat poll",
    r"already included",
    r"already in",                 # same annotation, e.g. "Beef (already in pho bowl)"
    r"\bfor breakfast\b",
    r"change the steak weight",
]

# display_name -> ("local", food id) | ("fdc", fdc id). Every entry was checked
# against the local catalogue / USDA FDC before use; nothing is guessed.
MAPPING: dict[str, tuple[str, str | None]] = {
    "KEFIR": ("local", None),  # resolved by the matcher (exact)
    "pickled onion": ("local", None),
    "sušena vratina": ("local", None),
    "tuna, canned in oil": ("local", "51e6edc9-7534-475f-a29b-ad8548eb46b1"),
    "Low-fat cheese (photo label, HR 885 EU)": ("local", "72e348f5-1468-4b00-9d39-9db18711a186"),
    "CORN ON THE COB": ("fdc", "2059118"),
    "Coke Light, zero-calorie cola": ("fdc", "663274"),
    "Bread, White, 1.5 Slices 60 G": ("fdc", "2707598"),
    "Pecorino": ("fdc", "362372"),
    "Red wine (150 ml)": ("fdc", "2710688"),
    "Port wine (50 ml)": ("fdc", "2710692"),
    "Beef, tenderloin, steak, separable lean only, trimmed to 1/8\" fat, select, raw (carpaccio proxy)": ("fdc", "2727573"),
    "Sticky sesame chicken (user estimate)": ("fdc", "2706444"),
    "Gran Cereale integralni keksi s čokoladom": ("fdc", "2708107"),
    "Ferrero Raffaello (1 candy, ~13 g, manufacturer nutrition)": ("fdc", "2041155"),
    "triple cooked chips": ("fdc", "2630426"),
    "Beer, lager 4.8% (5 × 500 ml)": ("fdc", "2710616"),
    "beer (lager, 500 ml)": ("fdc", "2710616"),
    "lager 500ml": ("fdc", "2710616"),
    "Gavrilovic tea pate": ("fdc", "2023782"),
    # The item itself names the stand-in; earlier passes already use this
    # entry for the same annotation, so keep it consistent.
    "burek sa sirom (stand-in: BEEF BUREK PIE entry)": ("local", "f45428d0-c7bd-46d0-9438-bf24371f0a1c"),
    "Beeren Muesli": ("fdc", "1142666"),
    "Yoghurt, Vindija (photo label)": ("fdc", "1852472"),
}


def is_debris(name: str) -> bool:
    n = (name or "").lower()
    return any(re.search(p, n, re.I) for p in DEBRIS_PATTERNS)


def _fdc_food(db, fdc_id: str) -> Food:
    """Create/reuse the USDA food row for an FDC id and upsert its micros."""
    from drhiro_api.models import DataSource
    import httpx

    ds = db.query(DataSource).filter(DataSource.source_key == "usda").first()
    if ds is None:
        ds = DataSource(source_key="usda", source_label="USDA")
        db.add(ds)
        db.flush()
    food = (db.query(Food).filter(Food.data_source_id == ds.id,
                                 Food.external_id == str(fdc_id)).first())
    if food is not None:
        return food
    r = httpx.post(
        "https://api.nal.usda.gov/fdc/v1/foods",
        params={"api_key": os.environ["USDA_API_KEY"]} if os.environ.get("USDA_API_KEY") else {},
        json={"fdcIds": [int(fdc_id)]},
        timeout=30,
    )
    r.raise_for_status()
    payload = r.json()[0]
    food = Food(data_source_id=ds.id, external_id=str(fdc_id),
                display_name=payload.get("description") or f"FDC {fdc_id}")
    db.add(food)
    db.flush()
    raw = {n["nutrient"]["id"]: n.get("amount")
           for n in payload.get("foodNutrients", []) if "amount" in n}
    found = fm._upsert(db, food.id, fm._values_from_raw(raw), fm._nutrient_map(db))
    fm._record(db, food, "usda_search", "done", found, None)
    return food


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="commit the links (default: dry run)")
    args = ap.parse_args()

    db = SessionLocal()
    try:
        items = (db.query(MealItem).join(Meal, Meal.id == MealItem.meal_id)
                 .filter(Meal.status == "confirmed", MealItem.micro_food_id.is_(None))
                 .order_by(MealItem.display_name).all())
        by_name: dict[str, list[MealItem]] = defaultdict(list)
        for it in items:
            by_name[it.display_name].append(it)

        linked: list[tuple[str, str, int]] = []
        unresolved: list[tuple[str, int, str]] = []
        debris: list[tuple[str, int]] = []

        for name in sorted(by_name):
            rows = by_name[name]
            if is_debris(name):
                debris.append((name, len(rows)))
                continue
            target = MAPPING.get(name)
            if target is not None and target[1] is not None:
                kind, ref = target
                assert ref is not None
                food = _fdc_food(db, ref) if kind == "fdc" else db.get(Food, ref)
                if food is None:
                    unresolved.append((name, len(rows), f"mapping target missing: {kind}:{ref}"))
                    continue
                for it in rows:
                    it.micro_food_id = food.id
                    it.micro_match_confidence = 1.0 if kind == "local" else 0.95
                linked.append((name, food.display_name, len(rows)))
                continue
            if target is not None and target[1] is None:
                food, score = match_item_to_food(db, name)
                if food is not None and (score >= 0.85
                        or food.display_name.split(" (")[0].strip().lower() == name.lower()):
                    for it in rows:
                        it.micro_food_id = food.id
                        it.micro_match_confidence = round(score, 4)
                    linked.append((name, food.display_name, len(rows)))
                    continue
                unresolved.append((name, len(rows), "matcher score too low"))
                continue
            # not in the mapping: try the matcher, same acceptance rule
            food, score = match_item_to_food(db, name)
            if food is not None and (score >= 0.85
                    or food.display_name.split(" (")[0].strip().lower() == name.lower()):
                for it in rows:
                    it.micro_food_id = food.id
                    it.micro_match_confidence = round(score, 4)
                linked.append((name, food.display_name, len(rows)))
            else:
                unresolved.append((name, len(rows), "no reasonable match"))

        print(f"items={len(items)} names={len(by_name)} linked_names={len(linked)} "
              f"unresolved_names={len(unresolved)} debris_names={len(debris)}")
        print("\nLINKED")
        for name, food_name, n in sorted(linked):
            print(f"  {n}\t{name}\t=> {food_name}")
        print("\nUNRESOLVED")
        for name, n, why in sorted(unresolved):
            print(f"  {n}\t{name}\t[{why}]")
        print("\nDEBRIS (excluded)")
        for name, n in sorted(debris):
            print(f"  {n}\t{name}")

        if args.apply:
            db.commit()
            print(f"\nAPPLIED: linked items={sum(n for _, _, n in linked)} "
                  f"unresolved_items={sum(n for _, n, _ in unresolved)} "
                  f"debris_items={sum(n for _, n in debris)}")
        else:
            db.rollback()
            print("\nDRY RUN — nothing written (re-run with --apply)")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())