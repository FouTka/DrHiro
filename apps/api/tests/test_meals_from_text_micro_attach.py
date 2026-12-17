"""Regression: /meals/from-text must attach micro_food_id at creation.

Before the fix the from-text path resolved macros but left micro_food_id NULL,
so /intake/day showed null micros until a separate match call ran. This test
seeds a known food, logs it from text, confirms it, and reads /intake/day
without calling any match endpoint.
"""
from __future__ import annotations

from tests.conftest import auth_headers

from drhiro_api.models import DataSource, Food, FoodNutrient, MealItem, Nutrient


def _seed_liver(db):
    ds = DataSource(source_key="usda", source_label="USDA")
    db.add(ds)
    db.flush()
    ids = {}
    for code, label in (("vitamin_a", "Vitamin A"), ("vitamin_b12", "Vitamin B12"),
                       ("folate", "Folate")):
        n = Nutrient(nutrient_code=code, nutrient_label=label, unit="mcg")
        db.add(n)
        db.flush()
        ids[code] = n.id
    food = Food(data_source_id=ds.id, external_id="TEST-LIVER-100",
                display_name="Chicken, liver, all classes, raw")
    db.add(food)
    db.flush()
    for code, amount in (("vitamin_a", 3300.0), ("vitamin_b12", 16.6), ("folate", 588.0)):
        db.add(FoodNutrient(food_id=food.id, nutrient_id=ids[code], amount_per_100g=amount))
    db.commit()
    return food


def test_from_text_attaches_micro_food_and_intake_shows_micros(client, db, user_a):
    food = _seed_liver(db)

    r = client.post(
        "/api/v1/meals/from-text",
        json={"eaten_at": "2026-08-01T12:00:00+02:00", "meal_type": "meal",
              "items": [{"display_name": "Chicken, liver, all classes, raw", "grams": 100}]},
        headers=auth_headers(user_a),
    )
    assert r.status_code == 200, r.text
    meal = r.json()
    assert meal["status"] == "needs_review"

    item = (db.query(MealItem).filter(MealItem.meal_id == meal["id"]).one())
    assert item.micro_food_id is not None, "from-text did not attach micro_food_id"
    assert str(item.micro_food_id) == str(food.id)

    c = client.post(f"/api/v1/meals/{meal['id']}/confirm", headers=auth_headers(user_a))
    assert c.status_code == 200, c.text

    # No match endpoint called between create and this read.
    d = client.get("/api/v1/intake/day?date=2026-08-01", headers=auth_headers(user_a)).json()
    by_code = {n["code"]: n for n in d["nutrients"]}
    day = by_code["vitamin_a"]["days"][0]
    assert day["total"] is not None and abs(day["total"] - 3300.0) < 1.0, day
    assert abs(by_code["vitamin_b12"]["days"][0]["total"] - 16.6) < 0.1
    assert abs(by_code["folate"]["days"][0]["total"] - 588.0) < 1.0