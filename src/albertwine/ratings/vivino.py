"""Vivino public Algolia search and batch rating refresh.

The search key is Vivino's own public one, read from its web bundle.
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import sys
import urllib.request
from functools import lru_cache
from typing import Any

from albertwine.ratings import fetch_algolia_objects

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)

ISO_COUNTRY_NAMES: dict[str, str] = {
    "al": "Albania",
    "am": "Armenia",
    "ar": "Argentina",
    "at": "Austria",
    "au": "Australia",
    "az": "Azerbaijan",
    "ba": "Bosnia & Herzegovina",
    "be": "Belgium",
    "bg": "Bulgaria",
    "bo": "Bolivia",
    "br": "Brazil",
    "ca": "Canada",
    "ch": "Switzerland",
    "cl": "Chile",
    "cn": "China",
    "co": "Colombia",
    "cy": "Cyprus",
    "cz": "Czechia",
    "de": "Germany",
    "dk": "Denmark",
    "dz": "Algeria",
    "ec": "Ecuador",
    "ee": "Estonia",
    "eg": "Egypt",
    "es": "Spain",
    "et": "Ethiopia",
    "fi": "Finland",
    "fr": "France",
    "gb": "United Kingdom",
    "ge": "Georgia",
    "gr": "Greece",
    "hr": "Croatia",
    "hu": "Hungary",
    "ie": "Ireland",
    "il": "Israel",
    "in": "India",
    "it": "Italy",
    "jo": "Jordan",
    "jp": "Japan",
    "kr": "South Korea",
    "kz": "Kazakhstan",
    "lb": "Lebanon",
    "li": "Liechtenstein",
    "lt": "Lithuania",
    "lu": "Luxembourg",
    "lv": "Latvia",
    "ma": "Morocco",
    "md": "Moldova",
    "me": "Montenegro",
    "mk": "North Macedonia",
    "mt": "Malta",
    "mx": "Mexico",
    "nl": "Netherlands",
    "no": "Norway",
    "nz": "New Zealand",
    "pe": "Peru",
    "pl": "Poland",
    "ps": "Palestinian Territories",
    "pt": "Portugal",
    "py": "Paraguay",
    "ro": "Romania",
    "rs": "Serbia",
    "ru": "Russia",
    "se": "Sweden",
    "si": "Slovenia",
    "sk": "Slovakia",
    "sm": "San Marino",
    "sy": "Syria",
    "th": "Thailand",
    "tn": "Tunisia",
    "tr": "Türkiye",
    "tw": "Taiwan",
    "ua": "Ukraine",
    "us": "United States",
    "uy": "Uruguay",
    "uz": "Uzbekistan",
    "ve": "Venezuela",
    "vn": "Vietnam",
    "xk": "Kosovo",
    "za": "South Africa",
    "zw": "Zimbabwe",
}

GRAPE_DISPLAY_NAMES: dict[str, str] = {
    "Pinot Gris": "Pinot Gris/Grigio",
}


def iso_country_name(val: Any) -> str | None:
    """Resolve a Vivino region.country (2-letter ISO code string or dict) to an English country name."""
    if isinstance(val, dict):
        name = val.get("name")
        if name:
            return str(name).strip()
        val = val.get("code")
    if not isinstance(val, str):
        return None
    s = val.strip()
    if not s:
        return None
    if len(s) == 2 and s.isalpha():
        return ISO_COUNTRY_NAMES.get(s.lower(), s.upper())
    return s


@lru_cache(maxsize=1)
def fetch_grapes_catalog() -> dict[int, str]:
    """Fetch Vivino's grape list and fold synonyms to their parent grape's display name."""
    raw_text = _http_get_text("https://api.vivino.com/grapes", accept="application/json", timeout=30)
    raw = json.loads(raw_text)
    if not isinstance(raw, list):
        raise RuntimeError("Unexpected response from api.vivino.com/grapes")
    by_id: dict[int, dict[str, Any]] = {}
    for g in raw:
        if isinstance(g, dict) and g.get("id") is not None and g.get("name"):
            by_id[int(g["id"])] = g

    resolved: dict[int, str] = {}
    for gid, g in by_id.items():
        cur = g
        seen: set[int] = set()
        while cur.get("parent_grape_id") and int(cur["parent_grape_id"]) in by_id:
            cid = int(cur["id"])
            if cid in seen:
                break
            seen.add(cid)
            cur = by_id[int(cur["parent_grape_id"])]
        name = str(cur["name"]).strip()
        resolved[gid] = GRAPE_DISPLAY_NAMES.get(name, name)
    return resolved


def _http_get_text(url: str, accept: str = "*/*", timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "ignore")


@lru_cache(maxsize=1)
def discover_algolia_config() -> tuple[str, str, str]:
    """Return `(app_id, api_key, index_name)` for Vivino's public Algolia index."""
    page = _http_get_text("https://www.vivino.com/explore", accept="text/html")
    m_nav = re.search(r'src="(/packs/navigation-[a-f0-9]+\.js)"', page)
    if not m_nav:
        raise RuntimeError("Could not locate Vivino navigation bundle")
    js = _http_get_text("https://www.vivino.com" + m_nav.group(1))
    m_cfg = re.search(r'e\.default\("([A-Z0-9]+)","([a-f0-9]+)"\).*?initIndex\("([^"]+)"\)', js)
    if not m_cfg:
        raise RuntimeError("Could not extract public search index config from Vivino bundle")
    return m_cfg.group(1), m_cfg.group(2), m_cfg.group(3)


def _headers(app_id: str, api_key: str) -> dict[str, str]:
    return {
        "X-Algolia-Application-Id": app_id,
        "X-Algolia-API-Key": api_key,
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        "Referer": "https://www.vivino.com/",
    }


def _normalize_hit(h: dict[str, Any], grape_catalog: dict[int, str]) -> dict[str, Any]:
    st = h.get("statistics") if isinstance(h.get("statistics"), dict) else {}
    reg = h.get("region") if isinstance(h.get("region"), dict) else {}
    winery = h.get("winery") if isinstance(h.get("winery"), dict) else {}
    rating = st.get("ratings_average")
    raw_grapes = h.get("grapes") if isinstance(h.get("grapes"), list) else []
    grape_ids: list[int] = []
    for g in raw_grapes:
        if isinstance(g, dict) and g.get("id") is not None:
            grape_ids.append(int(g["id"]))
        elif isinstance(g, int):
            grape_ids.append(g)
        elif isinstance(g, str) and g.isdigit():
            grape_ids.append(int(g))
    grapes = list(dict.fromkeys(grape_catalog[g] for g in grape_ids if g in grape_catalog))
    out: dict[str, Any] = {
        "id": h.get("id"),
        "winery": winery.get("name"),
        "name": h.get("name"),
        "type_id": h.get("type_id"),
        "region": reg.get("name"),
        "country": iso_country_name(reg.get("country")),
        "rating": round(float(rating), 2) if rating is not None else None,
        "ratings_count": int(st.get("ratings_count") or 0),
    }
    if grapes:
        out["grapes"] = grapes
    return out


def _search(query: str, hits: int) -> list[dict[str, Any]]:
    app_id, api_key, index_name = discover_algolia_config()
    req = urllib.request.Request(
        f"https://{app_id.lower()}-dsn.algolia.net/1/indexes/{index_name}/query",
        data=json.dumps({"query": query, "hitsPerPage": hits}).encode("utf-8"),
        headers=_headers(app_id, api_key),
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return [_normalize_hit(h, fetch_grapes_catalog()) for h in data.get("hits", [])]


def search_batch(queries: list[str], *, hits: int) -> dict[str, list[dict[str, Any]]]:
    """Run multiple Vivino search queries concurrently. A query that fails is left out of the result."""
    unique = list(dict.fromkeys(str(q).strip() for q in queries if q and str(q).strip()))
    if not unique:
        return {}
    discover_algolia_config()
    fetch_grapes_catalog()

    def _safe_search(q: str) -> list[dict[str, Any]] | None:
        try:
            return _search(q, hits)
        except Exception as exc:
            print(f"[vivino] search {q!r} failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        return {q: found for q, found in zip(unique, pool.map(_safe_search, unique)) if found is not None}


def fetch_wines_by_ids(wine_ids: list[int]) -> dict[int, dict[str, Any]]:
    """Fetch fresh ratings, country, region, and canonical grapes for Vivino wine IDs via Algolia."""
    if not wine_ids:
        return {}
    app_id, api_key, index_name = discover_algolia_config()
    grape_catalog = fetch_grapes_catalog()
    items = fetch_algolia_objects(app_id, _headers(app_id, api_key), index_name, wine_ids)
    return {int(item["id"]): _normalize_hit(item, grape_catalog) for item in items if item.get("id")}
