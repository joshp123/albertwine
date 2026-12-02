"""Vivino public Algolia search and batch rating refresh (stdlib only).

Uses Vivino's public client-side Algolia search configuration discovered dynamically
from Vivino's web bundle (or overridden via VIVINO_ALGOLIA_APP_ID / VIVINO_ALGOLIA_API_KEY).
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import sys
import urllib.request
from functools import lru_cache
from typing import Any

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)


def _http_get_text(url: str, accept: str = "*/*", timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "ignore")


@lru_cache(maxsize=1)
def discover_algolia_config() -> tuple[str, str, str]:
    """Return `(app_id, api_key, index_name)` for Vivino's public Algolia index."""
    app_id = os.environ.get("VIVINO_ALGOLIA_APP_ID")
    api_key = os.environ.get("VIVINO_ALGOLIA_API_KEY")
    index_name = os.environ.get("VIVINO_ALGOLIA_INDEX", "WINES_prod")
    if app_id and api_key:
        return app_id, api_key, index_name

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


def _normalize_hit(h: dict[str, Any]) -> dict[str, Any]:
    st = h.get("statistics") if isinstance(h.get("statistics"), dict) else {}
    reg = h.get("region") if isinstance(h.get("region"), dict) else {}
    ctry = reg.get("country") if isinstance(reg.get("country"), dict) else {}
    winery = h.get("winery") if isinstance(h.get("winery"), dict) else {}
    rating = st.get("ratings_average")
    return {
        "id": h.get("id"),
        "winery": winery.get("name"),
        "name": h.get("name"),
        "type_id": h.get("type_id"),
        "region": reg.get("name"),
        "country": ctry.get("name"),
        "rating": round(float(rating), 2) if rating is not None else None,
        "ratings_count": int(st.get("ratings_count") or 0),
    }


def search(query: str, *, hits: int = 8) -> list[dict[str, Any]]:
    """Search Vivino's Algolia index for a single query string."""
    if not query or not str(query).strip():
        return []
    app_id, api_key, index_name = discover_algolia_config()
    url = f"https://{app_id.lower()}-dsn.algolia.net/1/indexes/{index_name}/query"
    req = urllib.request.Request(
        url,
        data=json.dumps({"query": str(query).strip(), "hitsPerPage": hits}).encode("utf-8"),
        headers=_headers(app_id, api_key),
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return [_normalize_hit(h) for h in data.get("hits", [])]


def search_batch(queries: list[str], *, hits: int = 8, workers: int = 12) -> dict[str, list[dict[str, Any]]]:
    """Run multiple Vivino search queries concurrently."""
    unique = list(dict.fromkeys(str(q).strip() for q in queries if q and str(q).strip()))
    if not unique:
        return {}
    discover_algolia_config()

    def _safe_search(q: str) -> tuple[str, list[dict[str, Any]]]:
        try:
            return q, search(q, hits=hits)
        except Exception as exc:
            return q, [{"error": str(exc)}]

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        return dict(pool.map(_safe_search, unique))


def fetch_wines_by_ids(
    wine_ids: list[int],
    *,
    batch_size: int = 500,
    workers: int = 4,
) -> dict[int, dict[str, Any]]:
    """Fetch fresh ratings for Vivino wine IDs via Algolia multi-get (`/objects`)."""
    unique_ids = sorted({int(w) for w in wine_ids if w})
    if not unique_ids:
        return {}
    app_id, api_key, index_name = discover_algolia_config()
    url = f"https://{app_id.lower()}-dsn.algolia.net/1/indexes/*/objects"
    hdrs = _headers(app_id, api_key)
    batches = [unique_ids[i : i + batch_size] for i in range(0, len(unique_ids), batch_size)]

    def _fetch_batch(ids: list[int]) -> dict[int, dict[str, Any]]:
        payload = {"requests": [{"indexName": index_name, "objectID": str(wid)} for wid in ids]}
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=hdrs, method="POST")
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        out: dict[int, dict[str, Any]] = {}
        for item in data.get("results") or []:
            if not item or not item.get("id"):
                continue
            norm = _normalize_hit(item)
            out[int(norm["id"])] = norm
        return out

    merged: dict[int, dict[str, Any]] = {}
    if len(batches) == 1 or workers <= 1:
        for b in batches:
            merged.update(_fetch_batch(b))
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            for res in pool.map(_fetch_batch, batches):
                merged.update(res)
    return merged


def main() -> None:
    """CLI helper compatible with pipe-based agent classification."""
    if len(sys.argv) > 1:
        print(json.dumps(search(" ".join(sys.argv[1:])), ensure_ascii=False, indent=2))
        return
    raw = json.load(sys.stdin)
    if isinstance(raw, list):
        print(json.dumps(search_batch([str(q) for q in raw if q]), ensure_ascii=False))
    elif isinstance(raw, dict):
        items = list(raw.items())
        res_by_q = search_batch([str(v) for _, v in items])
        print(json.dumps({k: res_by_q.get(str(v).strip(), []) for k, v in items}, ensure_ascii=False))


if __name__ == "__main__":
    main()
