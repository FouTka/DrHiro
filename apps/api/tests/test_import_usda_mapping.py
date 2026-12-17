"""Regression test: USDA/FDC nutrient id → drHiro nutrient_code mapping.

The 0.12.0 alias corruption came from import_usda.py mapping FDC 1177
(Folate, total) to vitamin_b12 and FDC 1178 (Vitamin B-12) to vitamin_a,
with 1106 (Vitamin A, RAE) missing. The alias codes in `nutrients` are what
/intake reads, so the mapping must agree with NUTRIENT_CATALOGUE.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from drhiro_nutrition.micros import NUTRIENT_CATALOGUE, by_code


def _load_import_usda():
    path = Path(__file__).resolve().parents[1] / "scripts" / "import_usda.py"
    spec = importlib.util.spec_from_file_location("import_usda_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_catalogue_vitamin_fdc_ids_map_to_their_catalogue_codes():
    mod = _load_import_usda()
    # Exact pin: FDC id → catalogue code (no swapped aliases).
    expected = {
        1106: "vitamin_a",      # Vitamin A, RAE (legacy number 320)
        1170: "pantothenic",    # Pantothenic acid (legacy number 410)
        1177: "folate_total",   # Folate, total (legacy number 417)
        1178: "vitamin_b12",    # Vitamin B-12 (legacy number 418)
        1190: "folate",         # Folate, DFE (legacy number 435)
    }
    for fdc_id, code in expected.items():
        assert mod.usda_nutrient_code(fdc_id) == code

    # Every catalogue entry's primary FDC id must map to that entry's code.
    for c in NUTRIENT_CATALOGUE:
        primary = c.fdc_ids[0]
        if primary in mod.USDA_NUTRIENT_MAP:
            assert mod.usda_nutrient_code(primary) == c.code, (
                f"FDC {primary} maps to {mod.usda_nutrient_code(primary)!r}, "
                f"catalogue expects {c.code!r}"
            )

    # Unit sanity: these rows are all micrograms, matching the catalogue.
    assert by_code("vitamin_a").unit == "mcg"
    assert by_code("vitamin_b12").unit == "mcg"
    assert by_code("folate").unit == "mcg"


def test_unmapped_fdc_id_falls_back_to_legacy_number():
    mod = _load_import_usda()
    assert mod.usda_nutrient_code(1177, "417") == "folate_total"
    assert mod.usda_nutrient_code(999999, "123") == "123"
    assert mod.usda_nutrient_code(999999) == "usda_999999"
