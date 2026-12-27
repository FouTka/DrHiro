#!/usr/bin/env python3
"""ddg_fallback.py — VPS-side DuckDuckGo nutrition fallback, egress via the
home-socks tunnel (127.0.0.1:1080 -> Pi residential).

Searches DuckDuckGo HTML for the query, opens the TOP organic result and
parses the energy / macro values from that page (kcal per 100 g and kcal per
serving when the page states both). A persistent Camoufox browser is reused
across lookups so one lookup fits the hard BUDGET_S (20 s) budget.

CLI:
  python ddg_fallback.py "sušena vratina"      # JSON nutrition candidates
Importable:
  from ddg_fallback import search_nutrition; search_nutrition("...")
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from urllib.parse import quote_plus, unquote, urlparse, parse_qs

PROXY = os.environ.get("HOME_SOCKS_PROXY", "socks5://127.0.0.1:1080")
DDG_URL = "https://html.duckduckgo.com/html/"
BUDGET_S = 20.0

_CTX: dict = {"cm": None, "browser": None, "ctx": None}


def _get_ctx():
    """Lazily start ONE persistent Camoufox browser + proxy context."""
    if _CTX["ctx"] is None:
        from camoufox.sync_api import Camoufox

        cm = Camoufox(headless=True, humanize=True, timeout=60000)
        _CTX["cm"] = cm
        _CTX["browser"] = cm.__enter__()
        _CTX["ctx"] = _CTX["browser"].new_context(proxy={"server": PROXY})
    return _CTX["ctx"]


def _drop_ctx() -> None:
    cm = _CTX.get("cm")
    try:
        if cm is not None:
            cm.__exit__(None, None, None)
    except Exception:
        pass
    _CTX.update({"cm": None, "browser": None, "ctx": None})


def _to_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", html)
    txt = re.sub(r"(?s)<[^>]+>", " | ", html)
    for a, b in (("&nbsp;", " "), ("&amp;", "&"), ("&#039;", "'"), ("&quot;", '"')):
        txt = txt.replace(a, b)
    return re.sub(r"\s+", " ", re.sub(r"(?:\s*\|\s*)+", " | ", txt))


_KCAL = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:\|\s*)?kcal\b", re.I)
_LABEL = re.compile(
    r"per\s+100\s*(?:g|gr|grammi|grams?|ml)\b|/\s*100\s*(?:g|gr|ml)\b|\b100\s*(?:g|gr)\b"
    r"|per\s+porzione|porzione|per\s+serving|per\s+portion|\bserving\b|\bportion\b",
    re.I,
)
_IS100 = re.compile(r"100")
_PROTEIN = re.compile(r"(?:proteine|proteins?|protein|bielan\w*|beljakov\w*)\s*\|\s*(\d+(?:[.,]\d+)?)", re.I)
_FAT = re.compile(r"(?:grassi\s+saturi|grassi|fats?\b|masti|ma[sš]?čobe)\s*\|\s*(\d+(?:[.,]\d+)?)", re.I)
_CARBS = re.compile(r"(?:carboidrati|carbohydrates?|uglji\w*|oglji\w*)\s*\|\s*(\d+(?:[.,]\d+)?)", re.I)


def _num(s: str) -> float:
    return float(s.replace(",", "."))


def _after(seg: str, rx: re.Pattern) -> float | None:
    """First plausible value right after a macro label in a text segment."""
    for m in rx.finditer(seg[:800]):
        v = _num(m.group(1))
        if 0 < v < 200:
            return v
    return None


def parse_nutrition_html(html: str, url: str = "", query: str = "") -> dict | None:
    """Extract name + kcal per 100 g / per serving + macros from an HTML page.

    Handles the common patterns: labelled lines ("Per 100 g: 213 kcal") and
    tabbed product sheets (tab labels listed once, panels in the same order).
    Returns None when no plausible energy value is found.
    """
    text = _to_text(html)
    labels = [("per100" if _IS100.search(m.group(0)) else "serv", m.start()) for m in _LABEL.finditer(text)]
    kvals = []
    for m in _KCAL.finditer(text):
        try:
            v = _num(m.group(1))
        except ValueError:
            continue
        if 1 <= v <= 1500:  # skip the "8400 kJ / 2000 kcal" reference-intake footnotes
            kvals.append((v, m.start()))
    if labels:
        kvals = [k for k in kvals if k[1] > labels[0][1]]
    if not kvals:
        return None

    per100 = perserv = None
    per100_pos = None
    for i, (v, pos) in enumerate(kvals):
        kind = labels[i][0] if i < len(labels) else None
        if kind == "per100" and per100 is None:
            per100, per100_pos = v, pos
        elif kind == "serv" and perserv is None:
            perserv = v
    if per100 is None and perserv is None:
        # No labels at all: assume a lone value is per 100 g (most nutrition pages).
        per100 = kvals[0][0]

    name = ""
    m = re.search(r"(?is)<h1[^>]*>(.*?)</h1>", html)
    if m:
        name = re.sub(r"(?s)<[^>]+>", " ", m.group(1))
    if not name.strip():
        m = re.search(r"(?is)<title[^>]*>(.*?)</title>", html)
        if m:
            name = m.group(1)
    name = re.sub(r"\s+", " ", name).strip()
    if "|" in name:
        name = name.split("|")[0].strip()
    if not name:
        name = query.strip().title()

    parts = []
    if perserv is not None:
        parts.append(f"{perserv:g} kcal per portion")
    if per100 is not None:
        parts.append(f"{per100:g} kcal/100 g")
    unit_label = " · ".join(parts)

    cand = {
        "display_name": name,
        "kcal_per_100g": per100,
        "kcal_per_serving": perserv,
        "serving_label": "portion" if perserv is not None else None,
        "unit_label": unit_label,
        "protein_g_per_100g": None,
        "carbs_g_per_100g": None,
        "fat_g_per_100g": None,
        "source": "duckduckgo",
        "source_url": url or None,
        "confidence": 0.75,
    }
    if per100_pos is not None:
        seg = text[per100_pos:per100_pos + 800]
        cand["protein_g_per_100g"] = _after(seg, _PROTEIN)
        cand["carbs_g_per_100g"] = _after(seg, _CARBS)
        cand["fat_g_per_100g"] = _after(seg, _FAT)
    return cand


def _top_result_url(href: str) -> str:
    """Decode a DuckDuckGo HTML result href (/l/?uddg=...) to the real URL."""
    if "uddg=" in href:
        q = parse_qs(urlparse(href).query)
        u = q.get("uddg", [""])[0]
        if u:
            return unquote(u)
    if href.startswith("//"):
        return "https:" + href
    return href


def search_nutrition(query: str, budget_s: float = BUDGET_S) -> dict:
    """DDG search + top-result page parse, hard-capped at ``budget_s`` seconds.

    Fails open: any timeout / navigation error returns ``{"candidates": []}``.
    """
    t0 = time.monotonic()
    deadline = t0 + budget_s

    def left_ms(cap_ms: int) -> int:
        ms = int((deadline - time.monotonic()) * 1000)
        if ms < 500:
            raise TimeoutError("ddg budget exhausted")
        return min(cap_ms, ms)

    try:
        ctx = _get_ctx()
        page = ctx.new_page()
    except Exception as e:  # browser gone / launch failed
        _drop_ctx()
        return {"candidates": [], "error": f"browser: {e}"}

    try:
        page.goto(DDG_URL + "?q=" + quote_plus(query), wait_until="domcontentloaded", timeout=left_ms(7000))
        body = page.inner_text("body")
        if any(x in body.lower() for x in ("anomaly", "captcha", "blocked")):
            return {"candidates": [], "error": "blocked"}
        hrefs = page.eval_on_selector_all(".result__a", "els => els.slice(0, 5).map(e => e.href)")
        if not hrefs:
            return {"candidates": []}
        url = _top_result_url(hrefs[0])
        # Fetch the result page through the browser context's own HTTP client
        # (same proxy + cookies). page.goto(domcontentloaded) on bot-protected
        # sites can hang for >10 s; the context request returns in <1 s.
        resp = ctx.request.get(url, timeout=left_ms(10000))
        html = resp.text() if resp.ok else ""
        cand = parse_nutrition_html(html, url=url, query=query) if html else None
        if cand is None:
            return {"candidates": [], "source_url": url, "http_status": resp.status}
        return {"candidates": [cand], "elapsed_s": round(time.monotonic() - t0, 1)}
    except TimeoutError:
        return {"candidates": [], "error": "timeout", "elapsed_s": round(time.monotonic() - t0, 1)}
    except Exception as e:
        return {"candidates": [], "error": str(e)[:200], "elapsed_s": round(time.monotonic() - t0, 1)}
    finally:
        try:
            page.close()
        except Exception:
            pass


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: python ddg_fallback.py 'food name'", file=sys.stderr)
        return 1
    q = " ".join(sys.argv[1:])
    print(json.dumps(search_nutrition(q), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
