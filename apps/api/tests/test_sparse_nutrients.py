"""Sparse / lower-bound-only nutrients: iodine, chromium, molybdenum, biotin.

The four are flagged so the app does not report false deficiencies when the
catalogue is thin, while real measured values are still returned and never
suppressed.
"""
from __future__ import annotations

from tests.conftest import auth_headers

from drhiro_api.models import DataSource, Food, FoodNutrient, Meal, MealItem, Nutrient
from drhiro_nutrition.micros import NUTRIENT_CATALOGUE

SPARSE_CODES = {"iodine", "chromium", "molybdenum", "biotin"}


def _seed_iodine_food(db):
    ds = DataSource(source_key="usda", source_label="USDA")
    db.add(ds)
    db.flush()
    n = Nutrient(nutrient_code="iodine", nutrient_label="Iodine", unit="mcg")
    db.add(n)
    db.flush()
    food = Food(data_source_id=ds.id, external_id="TEST-IODINE-100",
                display_name="Iodine test food")
    db.add(food)
    db.flush()
    db.add(FoodNutrient(food_id=food.id, nutrient_id=n.id, amount_per_100g=100.0))
    db.commit()
    return food


def test_catalogue_flags_only_the_four_sparse_codes():
    sparse = {c.code for c in NUTRIENT_CATALOGUE if c.sparse}
    assert sparse == SPARSE_CODES
    for c in NUTRIENT_CATALOGUE:
        assert c.sparse is (c.code in SPARSE_CODES)


def test_intake_endpoints_expose_sparse_flag_and_keep_real_values(client, db, user_a):
    food = _seed_iodine_food(db)
    meal = Meal(user_id=user_a.id, eaten_at=__import__("datetime").datetime(2026, 8, 1, 12),
                meal_type="meal", status="confirmed", input_method="test")
    db.add(meal)
    db.flush()
    db.add(MealItem(meal_id=meal.id, display_name="Iodine test food", grams=100.0,
                    micro_food_id=food.id, nutrients_json={}))
    db.commit()

    codes = client.get("/api/v1/intake/nutrients", headers=auth_headers(user_a)).json()["codes"]
    by_code = {c["code"]: c for c in codes}
    for code in SPARSE_CODES:
        assert by_code[code]["sparse"] is True, code
    for c in codes:
        if c["code"] not in SPARSE_CODES:
            assert c["sparse"] is False, c["code"]

    d = client.get("/api/v1/intake/day?date=2026-08-01", headers=auth_headers(user_a)).json()
    by_code = {n["code"]: n for n in d["nutrients"]}
    for code in SPARSE_CODES:
        assert by_code[code]["sparse"] is True, code
        assert by_code[code]["data_quality"] == "sparse_lower_bound", code
    for code, n in by_code.items():
        if code not in SPARSE_CODES:
            assert n["sparse"] is False, code
            assert n["data_quality"] is None, code

    # The real iodine value is still present (not suppressed by the flag).
    iodine = by_code["iodine"]["days"][0]
    assert iodine["total"] == 100.0, iodine
    assert iodine["status"] in ("ok", "partial"), iodine