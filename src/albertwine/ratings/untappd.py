"""Untappd public Algolia search, strict candidate retrieval, and batch rating refresh."""

from __future__ import annotations

import concurrent.futures
import json
import re
import sys
import urllib.parse
import urllib.request
from collections.abc import Iterable
from typing import Any

from albertwine.ratings import fetch_algolia_objects

# Public client-side read-only search credentials embedded in untappd.com's frontend.
APP_ID = "9WBO4RQ3HO"
API_KEY = "1d347324d67ec472bb7132c66aead485"
MULTI_URL = f"https://{APP_ID.lower()}-dsn.algolia.net/1/indexes/*/queries"

# Shorten searches without changing the product text sent to the model.
_PACKAGING_RE = re.compile(
    r"\b(?:"
    r"\d+\s*[x×]\s*\d+(?:[.,]\d+)?\s*(?:ml|cl|ltr|litre|liter|l)?|"
    r"\d+(?:[.,]\d+)?\s*(?:ml|cl|ltr|litre|liter|l)|"
    r"\d+\s*[-–]?\s*(?:pack|pk|krat|stuks|blikken|flesjes|flessen|cans?|bottles?|btls?|pints?)|"
    r"uit\s*\d+\s*pk|"
    r"(?:six|four|eight|ten|twelve)[ -]?pack|"
    r"cans?|bottles?|btls?|multipack|krat|fles|flesje|blik|blikje|draaidop|beugel|case|box|abv|alc|vol|"
    r"speciaalbier|abdijbier|trappistenbier|bier|beer|bi[eè]re|cerveza|drinks?|lager\s+beer"
    r")\b",
    re.I,
)
_ABV_PCT_RE = re.compile(r"(?<!\d)(\d{1,2}(?:[.,]\d+)?)\s*%")
_AF_TITLE_RE = re.compile(
    r"(?<![0-9.,])0(?:[.,][0-5]0*)?\s*%|\b0[.,]0\b|\balcohol[\s-]*(?:vrij|free)\b|"
    r"\bnon[\s-]*alc(?:oholic)?\b|\balkoholfrei\b|\blow[\s-]*alcohol\b",
    re.I,
)
_AF_QUERY_STRIP_RE = re.compile(
    r"(?<![0-9.,])0(?:[.,]0+)?\s*%|\b(?:alcohol[\s-]*(?:vrij|free)|non[\s-]*alc(?:oholic)?|alkoholfrei|low[\s-]*alcohol|zero|0[.,]0)\b",
    re.I,
)


def is_alcohol_free_listing(listing: dict[str, Any]) -> bool:
    """Return True when structured fields or explicit title markers indicate <=0.55% / alcohol-free."""
    abv = listing.get("abv")
    if bool(listing.get("is_alcohol_free")) or (abv is not None and float(abv) <= 0.55):
        return True
    return bool(_AF_TITLE_RE.search(str(listing.get("title") or "")))


def build_beer_search_queries(listing: dict[str, Any], *, is_gb: bool = False) -> list[str]:
    """Build concise, strict Untappd Algolia queries without style-word stripping or allOptional noise."""
    raw_title = re.sub(r"(\d),(\d)", r"\1.\2", str(listing.get("title") or ""))
    brand = re.sub(r"[^\w\s.'&+-]", " ", str(listing.get("brand") or "")).strip()
    brand = re.sub(r"\s+", " ", brand)
    abv = listing.get("abv")
    is_af = is_alcohol_free_listing(listing)

    core = _ABV_PCT_RE.sub(" ", raw_title)
    core = _PACKAGING_RE.sub(" ", core)
    core = re.sub(r"[^\w\s.'&+-]", " ", core)
    core = re.sub(r"\s+", " ", core).strip()

    def _with_brand(text: str) -> str:
        t = re.sub(r"\s+", " ", text).strip()
        if not t:
            return brand
        if brand and brand.lower() not in t.lower():
            return f"{brand} {t}"
        return t

    base_no_af = re.sub(r"\s+", " ", _AF_QUERY_STRIP_RE.sub(" ", core)).strip()
    base_words = base_no_af.split()

    # The retailer's brand can be the parent company. Also search the name
    # alone, keeping longer variant names ahead of short brewery searches.
    queries = [core, _with_brand(core)]
    for n in (4, 3, 2):
        if len(base_words) > n:
            queries.append(" ".join(base_words[:n]))
    if is_af and base_no_af:
        strength = _ABV_PCT_RE.search(raw_title)
        if strength or abv is not None:
            percentage = float(strength[1]) if strength else float(abv)
            queries.append(_with_brand(f"{base_no_af} {percentage}"))
        queries.append(_with_brand(base_no_af))
    if is_gb and base_words:
        short = _with_brand(" ".join(base_words[:2]))
        queries.append(f"{short} UK")
        if abv is not None and float(abv) > 0.55:
            abv_str = f"{float(abv):g}"
            queries.append(f"{brand or base_words[0]} {abv_str}")
    queries.append(brand)

    out: list[str] = []
    seen: set[str] = set()
    for q in queries:
        qn = re.sub(r"\s+", " ", q).strip()
        key = qn.lower()
        if len(qn) >= 2 and key not in seen:
            seen.add(key)
            out.append(qn)
    return out


def _algolia_headers() -> dict[str, str]:
    return {
        "X-Algolia-Application-Id": APP_ID,
        "X-Algolia-API-Key": API_KEY,
        "Content-Type": "application/json",
    }


def _search_chunk(chunk: list[str], *, hits: int) -> list[list[dict[str, Any]]] | None:
    reqs = [
        {"indexName": "beer", "params": urllib.parse.urlencode({"query": q, "hitsPerPage": hits})}
        for q in chunk
    ]
    req = urllib.request.Request(
        MULTI_URL,
        data=json.dumps({"requests": reqs}).encode("utf-8"),
        headers=_algolia_headers(),
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            results = json.load(resp)["results"]
        if len(results) != len(chunk):
            raise ValueError("Incomplete search response")
        return [r["hits"] for r in results]
    except Exception as exc:
        print(f"[untappd] search chunk ({len(chunk)} queries) failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return None


def search_batch(queries: list[str], *, hits: int = 8) -> dict[str, list[dict[str, Any]]]:
    """Run strict Untappd Algolia beer searches concurrently. Failed queries are omitted from the result."""
    unique = list(dict.fromkeys(str(q).strip() for q in queries if q and str(q).strip()))
    if not unique:
        return {}
    chunks = [unique[i : i + 40] for i in range(0, len(unique), 40)]

    def _run(chunk: list[str]) -> list[list[dict[str, Any]]] | None:
        return _search_chunk(chunk, hits=hits)

    out: dict[str, list[dict[str, Any]]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        for chunk, found in zip(chunks, pool.map(_run, chunks)):
            if found is None:
                continue
            for q, q_hits in zip(chunk, found):
                out[q] = q_hits
    return out


def normalize_untappd_hit(h: dict[str, Any]) -> dict[str, Any]:
    rating = h.get("rating_score")
    brewery_id = h.get("brewery_id")
    country = h.get("brewery_country") or h.get("country")
    out: dict[str, Any] = {
        "bid": int(h["bid"]),
        "beer_name": h.get("beer_name") or "",
        "brewery_name": h.get("brewery_name") or "",
        "type_name": h.get("type_name") or "",
        "beer_abv": round(float(h["beer_abv"]), 2) if h.get("beer_abv") is not None else None,
        "beer_ibu": int(round(float(h["beer_ibu"]))) if h.get("beer_ibu") else None,
        "is_non_alcoholic": bool(h.get("is_non_alcoholic")),
        "rating": round(float(rating), 2) if rating is not None else None,
        "ratings_count": int(h.get("rating_count") or 0),
        "beer_slug": h.get("beer_slug"),
        "beer_label": h.get("beer_label_hd") or h.get("beer_label"),
    }
    if brewery_id is not None and str(brewery_id).isdigit():
        out["brewery_id"] = int(brewery_id)
    if isinstance(country, str) and country.strip():
        out["country"] = country.strip()
    return out


def _add_missing_countries(beers: Iterable[dict[str, Any]]) -> None:
    """Fill in the brewery's country, which the beer index often leaves out."""
    missing = [b for b in beers if b.get("brewery_id") and not b.get("country")]
    breweries = fetch_algolia_objects(
        APP_ID, _algolia_headers(), "brewery", [b["brewery_id"] for b in missing], ["brewery_id", "brewery_country"]
    )
    countries = {int(b["brewery_id"]): (b.get("brewery_country") or "").strip() for b in breweries if b.get("brewery_id")}
    for beer in missing:
        if country := countries.get(int(beer["brewery_id"])):
            beer["country"] = country


def fetch_beers_by_ids(bids: list[int]) -> dict[int, dict[str, Any]]:
    """Fetch fresh Untappd beer metadata + ratings (and brewery country) by BID via Algolia `/objects`."""
    items = fetch_algolia_objects(APP_ID, _algolia_headers(), "beer", bids)
    beers = {int(item["bid"]): normalize_untappd_hit(item) for item in items if item.get("bid")}
    _add_missing_countries(beers.values())
    return beers
