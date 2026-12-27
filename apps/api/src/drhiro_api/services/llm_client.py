"""Minimal OpenAI-compatible chat client (httpx, no SDK dependency).

Used by background jobs to extract reusable food-resolution rules when a user
corrects a meal item. Async core + sync wrapper because RQ workers run sync.

Two endpoints are supported:
  * main LLM    (DRHIRO_LLM_API_URL)    — the big local model chain
  * utility LLM (DRHIRO_UTILITY_LLM_API_URL) — small local model for the short
    helper calls (food sanity check, Croatian translation, rule extraction) so
    they never interrupt the main chain's prefix cache. When unset, the utility
    calls fall back to the main LLM.
"""

from __future__ import annotations

import logging

import httpx

from drhiro_api.config import get_settings

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 60.0


def _endpoint(utility: bool = False) -> tuple[str, str, str]:
    """Return (api_url, api_key, model) for the utility or main LLM."""
    s = get_settings()
    if utility and s.utility_llm_api_url:
        return (
            s.utility_llm_api_url,
            s.utility_llm_api_key or s.llm_api_key,
            s.utility_llm_model or s.llm_model,
        )
    return s.llm_api_url, s.llm_api_key, s.llm_model


async def chat_complete(
    messages: list[dict],
    temperature: float = 0.1,
    timeout: float = DEFAULT_TIMEOUT_S,
    utility: bool = False,
) -> str:
    """POST /chat/completions and return the assistant message content."""
    api_url, api_key, model = _endpoint(utility)
    if not api_key and not (utility and get_settings().utility_llm_api_url):
        raise RuntimeError("DRHIRO_LLM_API_KEY is not configured")
    url = api_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
    }
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(url, json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    return data["choices"][0]["message"]["content"]


def chat_complete_sync(
    messages: list[dict],
    temperature: float = 0.1,
    timeout: float = DEFAULT_TIMEOUT_S,
    utility: bool = False,
) -> str:
    """Sync wrapper for RQ workers / other non-async contexts."""
    import asyncio

    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            # Nested loop (rare): run in a fresh one on a worker thread.
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(1) as pool:
                return pool.submit(
                    asyncio.run, chat_complete(messages, temperature, timeout, utility)
                ).result()
        return loop.run_until_complete(
            chat_complete(messages, temperature, timeout, utility)
        )
    except RuntimeError:
        return asyncio.run(chat_complete(messages, temperature, timeout, utility))
