"""search_food online gate (0.12.0-t).

The DuckDuckGo page lookup is SLOW (hard-capped at 20 s) so it must NOT run on
every weak local search. It runs only when explicitly requested
(`online=true`) or when local + USDA returned nothing at all. When it runs it
returns the values read from the top result page: kcal per 100 g, kcal per
serving and the `unit_label` that names the unit.
"""

from __future__ import annotations

import uuid

import drhiro_api.routers.openclaw_tools as ot
from drhiro_api.models import DataSource, Food, FoodNutrient, Nutrient
from drhiro_api.security import create_service_token
from tests.conftest import make_user


def tool_headers(telegram_id: str) -> dict:
    return {"X-Service-Token": create_service_token(), "X-Telegram-Id": str(telegram_id)}


def _local_food(db, name="Cream, fluid, heavy whipping", kcal=340, ext="9001"):
    usda = db.query(DataSource).filter(DataSource.source_key == "usda").first()
    if usda is None:
        usda = DataSource(source_key="usda", source_label="USDA")
        db.add(usda)
        db.flush()
    n = db.query(Nutrient).filter(Nutrient.nutrient_code == "energy").first()
    if n is None:
        n = Nutrient(nutrient_code="energy", nutrient_label="energy", unit="kcal")
        db.add(n)
        db.flush()
    f = Food(id=uuid.uuid4(), data_source_id=usda.id, external_id=ext,
             display_name=name, is_generic=True, is_liquid=False)
    db.add(f)
    db.flush()
    db.add(FoodNutrient(food_id=f.id, nutrient_id=n.id, amount_per_100g=kcal))
    db.commit()
    return f


DDG_CANDIDATE = {
    "external_id": "ddg:mcflurry-triple-treat",
    "display_name": "McFlurry® Triple Treat",
    "kcal_per_100g": 213.0,
    "protein_g_per_100g": 3.7,
    "carbs_g_per_100g": 31.0,
    "fat_g_per_100g": 8.1,
    "fiber_g_per_100g": None,
    "sodium_mg_per_100g": None,
    "kcal_per_serving": 397.0,
    "serving_label": "portion",
    "unit_label": "397 kcal per portion · 213 kcal/100 g",
    "source_url": "https://www.mcdonalds.it/prodotto/mcflurry-triple-treat",
    "source": "duckduckgo",
}


def test_online_false_does_not_call_ddg_when_local_hits_exist(client, db, monkeypatch):
    make_user(db, "OnlineGate", telegram_id="5501")
    _local_food(db)
    calls = {"n": 0}

    def fake_ddg(query, limit):
        calls["n"] += 1
        return [DDG_CANDIDATE]

    monkeypatch.setattr(ot, "_ddg_online_candidates", fake_ddg)
    monkeypatch.setattr(ot, "_usda_online_candidates", lambda q, limit: [])
    r = client.post("/api/v1/tools/search_food", json={"query": "cream"},
                    headers=tool_headers("5501"))
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["candidates"], data
    assert data["ddg_lookup"] is False
    assert calls["n"] == 0, "DDG must not fire on a plain local search with candidates"


def test_online_true_runs_ddg_and_returns_kcal_plus_unit_label(client, db, monkeypatch):
    make_user(db, "OnlineFlag", telegram_id="5502")
    calls = []

    def fake_ddg(query, limit):
        calls.append(query)
        return [dict(DDG_CANDIDATE)]

    monkeypatch.setattr(ot, "_ddg_online_candidates", fake_ddg)
    monkeypatch.setattr(ot, "_usda_online_candidates", lambda q, limit: [])
    r = client.post(
        "/api/v1/tools/search_food",
        json={"query": "McFlurry Triple Treat nutrition per 100g", "online": True},
        headers=tool_headers("5502"),
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert calls == ["McFlurry Triple Treat nutrition per 100g"]
    assert data["ddg_lookup"] is True
    ddg = [c for c in data["candidates"] if c.get("source") == "duckduckgo"]
    assert len(ddg) == 1
    c = ddg[0]
    assert c["kcal_per_100g"] == 213.0
    assert c["kcal_per_serving"] == 397.0
    assert c["unit_label"] == "397 kcal per portion · 213 kcal/100 g"
    assert c["display_name"] == "McFlurry® Triple Treat"


def test_ddg_lookup_also_runs_when_local_and_usda_are_empty(client, db, monkeypatch):
    make_user(db, "OnlineEmpty", telegram_id="5503")
    calls = {"n": 0}

    def fake_ddg(query, limit):
        calls["n"] += 1
        return [dict(DDG_CANDIDATE)]

    monkeypatch.setattr(ot, "_ddg_online_candidates", fake_ddg)
    monkeypatch.setattr(ot, "_usda_online_candidates", lambda q, limit: [])
    r = client.post("/api/v1/tools/search_food", json={"query": "McFlurry Triple Treat"},
                    headers=tool_headers("5503"))
    assert r.status_code == 200, r.text
    assert calls["n"] == 1
    assert r.json()["data"]["ddg_lookup"] is True


def test_ddg_online_candidates_fails_open_on_timeout(monkeypatch):
    import urllib.request

    def boom(*args, **kwargs):
        raise TimeoutError("ddg budget exhausted")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    assert ot._ddg_online_candidates("McFlurry Triple Treat", 5) == []


def test_ddg_online_candidates_maps_service_payload(monkeypatch):
    import json
    import urllib.request

    payload = {"candidates": [{
        "display_name": "McFlurry® Triple Treat",
        "kcal_per_100g": 213.0,
        "protein_g_per_100g": 3.7,
        "carbs_g_per_100g": 31.0,
        "fat_g_per_100g": 8.1,
        "kcal_per_serving": 397.0,
        "serving_label": "portion",
        "unit_label": "397 kcal per portion · 213 kcal/100 g",
        "source_url": "https://www.mcdonalds.it/x",
        "source": "duckduckgo",
    }]}

    class Resp:
        def read(self):
            return json.dumps(payload).encode()

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: Resp())
    out = ot._ddg_online_candidates("McFlurry Triple Treat", 5)
    assert len(out) == 1
    c = out[0]
    assert c["external_id"] == "ddg:mcflurry-triple-treat"
    assert c["kcal_per_100g"] == 213.0
    assert c["kcal_per_serving"] == 397.0
    assert c["unit_label"] == "397 kcal per portion · 213 kcal/100 g"
    assert c["source"] == "duckduckgo"
