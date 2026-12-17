"""Regression: _recompute_totals keeps sodium_mg and sources."""
from __future__ import annotations

from datetime import datetime, timezone

from drhiro_api.models import Meal, MealItem
from drhiro_api.routers.meals import _recompute_totals, _totals_to_json
from drhiro_nutrition.catalog import NutrientTotals


def _meal(db, user, items):
    meal = Meal(
        user_id=user.id,
        eaten_at=datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc),
        meal_type="meal",
        status="confirmed",
        input_method="text",
        confidence=1.0,
    )
    db.add(meal)
    db.flush()
    for idx, (nutrients, source) in enumerate(items):
        db.add(
            MealItem(
                meal_id=meal.id,
                display_name=f"item-{idx}",
                quantity=1.0,
                grams=100.0,
                nutrients_json=nutrients,
                source=source,
                confidence=1.0,
            )
        )
    db.commit()
    db.refresh(meal)
    return meal


def test_recompute_totals_preserves_sodium_and_sources(db, user_a):
    meal = _meal(db, user_a, [
        ({"kcal": 100.0, "protein_g": 5.0, "carbs_g": 10.0, "fat_g": 2.0,
          "fiber_g": 1.0, "sodium_mg": 100.0, "sources": ["a", "b"]}, "a"),
        ({"kcal": 200.0, "protein_g": 10.0, "carbs_g": 20.0, "fat_g": 4.0,
          "fiber_g": 2.0, "sodium_mg": 250.5, "sources": ["b", "c"]}, "b"),
    ])
    totals = _recompute_totals(meal)
    assert totals["sodium_mg"] == 350.5
    assert totals["sources"] == ["a", "b", "c"]
    assert totals["kcal"] == 300.0
    assert totals["estimated"] is False


def test_recompute_totals_sodium_none_when_no_item_has_it(db, user_a):
    meal = _meal(db, user_a, [
        ({"kcal": 100.0, "protein_g": 5.0, "carbs_g": 10.0, "fat_g": 2.0,
          "fiber_g": 1.0, "sources": ["a"]}, "a"),
    ])
    totals = _recompute_totals(meal)
    assert totals["sodium_mg"] is None
    assert totals["sources"] == ["a"]


def test_recompute_keys_match_totals_to_json(db, user_a):
    meal = _meal(db, user_a, [
        ({"kcal": 1.0, "sodium_mg": 1.0, "sources": []}, "x"),
    ])
    totals = _recompute_totals(meal)
    expected_keys = set(_totals_to_json(NutrientTotals())) | {"estimated"}
    assert set(totals) == expected_keys
