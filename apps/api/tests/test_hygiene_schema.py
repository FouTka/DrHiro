"""Regression: API meal output must not expose retired salt_g/sugar_g keys."""
from __future__ import annotations

from datetime import datetime, timezone

from tests.conftest import auth_headers

from drhiro_api.models import Meal, MealItem


def test_meal_output_drops_salt_and_sugar_keys(client, db, user_a):
    meal = Meal(
        user_id=user_a.id,
        eaten_at=datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc),
        meal_type="meal",
        status="confirmed",
        input_method="text",
        confidence=1.0,
    )
    db.add(meal)
    db.flush()
    item = MealItem(
        meal_id=meal.id,
        display_name="Legacy row",
        quantity=1.0,
        grams=100.0,
        nutrients_json={
            "kcal": 100.0,
            "protein_g": 5.0,
            "carbs_g": 10.0,
            "fat_g": 2.0,
            "fiber_g": 1.0,
            "sodium_mg": 200.0,
            "salt_g": None,
            "sugar_g": None,
            "sources": ["test"],
        },
        source="manual",
        confidence=1.0,
    )
    db.add(item)
    db.commit()

    r = client.get(f"/api/v1/meals/{meal.id}", headers=auth_headers(user_a))
    assert r.status_code == 200, r.text
    nutrients = r.json()["items"][0]["nutrients_json"]
    assert "salt_g" not in nutrients
    assert "sugar_g" not in nutrients
    assert nutrients["sodium_mg"] == 200.0


def test_custom_nutrition_patch_does_not_write_salt_or_sugar(client, db, user_a):
    meal = Meal(
        user_id=user_a.id,
        eaten_at=datetime(2026, 8, 1, 13, 0, tzinfo=timezone.utc),
        meal_type="meal",
        status="needs_review",
        input_method="text",
        confidence=0.7,
    )
    db.add(meal)
    db.flush()
    item = MealItem(
        meal_id=meal.id,
        display_name="Custom food",
        quantity=1.0,
        grams=100.0,
        nutrients_json={},
        source="manual",
        confidence=0.7,
    )
    db.add(item)
    db.commit()

    r = client.patch(
        f"/api/v1/meals/{meal.id}/items/{item.id}",
        json={
            "kcal_per_100g": 250.0,
            "protein_per_100g": 10.0,
            "sugar_per_100g": 5.0,
            "salt_g_per_100g": 1.2,
        },
        headers=auth_headers(user_a),
    )
    assert r.status_code == 200, r.text
    nutrients = r.json()["items"][0]["nutrients_json"]
    assert nutrients["kcal"] == 250.0
    assert "salt_g" not in nutrients
    assert "sugar_g" not in nutrients

    db.expire_all()
    stored = db.get(MealItem, item.id).nutrients_json
    assert "salt_g" not in stored
    assert "sugar_g" not in stored
