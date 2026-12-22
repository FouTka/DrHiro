"""Utility-endpoint routing for the drHiro helper LLM calls.

The three short helper calls (food sanity check, Croatian food translation,
correction-rule extraction) pass ``utility=True`` and must hit the small local
utility model when it is configured; everything else keeps the main LLM.
"""

from __future__ import annotations

import pytest

from drhiro_api.config import get_settings
from drhiro_api.services import llm_client


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_utility_endpoint_selected(monkeypatch):
    monkeypatch.setenv("DRHIRO_LLM_API_URL", "http://main/v1")
    monkeypatch.setenv("DRHIRO_LLM_API_KEY", "k-main")
    monkeypatch.setenv("DRHIRO_LLM_MODEL", "main-model")
    monkeypatch.setenv("DRHIRO_UTILITY_LLM_API_URL", "http://utility/v1")
    monkeypatch.setenv("DRHIRO_UTILITY_LLM_API_KEY", "")
    monkeypatch.setenv("DRHIRO_UTILITY_LLM_MODEL", "qwen3-1.7b")

    assert llm_client._endpoint(True) == ("http://utility/v1", "k-main", "qwen3-1.7b")
    assert llm_client._endpoint(False) == ("http://main/v1", "k-main", "main-model")


def test_utility_key_overrides_and_falls_back(monkeypatch):
    monkeypatch.setenv("DRHIRO_LLM_API_URL", "http://main/v1")
    monkeypatch.setenv("DRHIRO_LLM_API_KEY", "k-main")
    monkeypatch.setenv("DRHIRO_LLM_MODEL", "main-model")
    monkeypatch.setenv("DRHIRO_UTILITY_LLM_API_URL", "http://utility/v1")
    monkeypatch.setenv("DRHIRO_UTILITY_LLM_API_KEY", "k-util")
    monkeypatch.setenv("DRHIRO_UTILITY_LLM_MODEL", "")

    # explicit utility key wins, empty utility model falls back to the main one
    assert llm_client._endpoint(True) == ("http://utility/v1", "k-util", "main-model")


def test_utility_falls_back_to_main_when_unset(monkeypatch):
    monkeypatch.setenv("DRHIRO_LLM_API_URL", "http://main/v1")
    monkeypatch.setenv("DRHIRO_LLM_API_KEY", "k-main")
    monkeypatch.setenv("DRHIRO_LLM_MODEL", "main-model")
    monkeypatch.setenv("DRHIRO_UTILITY_LLM_API_URL", "")

    assert llm_client._endpoint(True) == ("http://main/v1", "k-main", "main-model")
