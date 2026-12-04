# /// script
# dependencies = ["curl-cffi"]
# ///
"""Collect Waitrose UK beer & cider catalogue over HTTP with curl_cffi (no browser required).

Discovers Waitrose's browse category IDs from `__NEXT_DATA__`, paginates the public
`/productcontent/browse/-1` JSON API with `size=100` concurrently, and reuses static
PDP metadata (ABV, origin, brewer, canonical URL) from delta history for unchanged
SKUs while fetching PDPs concurrently for new or changed SKUs.
"""
from __future__ import annotations

import concurrent.futures
import json
import re
import threading
import time
from typing import Any

from curl_cffi import requests as cffi_requests

from albertwine.stores.common import select_refresh_skus
from albertwine.stores.gb.catalogue import first_match, money, normalized, parser_for, write_snapshot

STORE = "waitrose_uk"
BASE = "https://www.waitrose.com"
AISLE = f"{BASE}/ecom/shop/browse/groceries/beer_wine_and_spirits"
BROWSE = f"{BASE}/api/content-prod/v2/cms/publish/productcontent/browse/-1?clientType=WEB_APP"
PAGE_SIZE = 100
NON_DRINK_SKUS = {"415470"}  # Guinness NitroSurge pouring device
NEXT_DATA_RE = re.compile(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
CANONICAL_RE = re.compile(r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\']([^"\']+)["\']', re.I)
HEADERS = {"Accept-Language": "en-GB,en;q=0.9"}
BROWSE_HEADERS = {
    "Authorization": "Bearer unauthenticated",
    "breadcrumb": "wtr-website-browse",
    "Content-Type": "application/json",
    "Accept": "application/json",
    "Accept-Language": "en-GB,en;q=0.9",
}


def _extract_next_props(url: str, html: str) -> dict[str, Any]:
    m = NEXT_DATA_RE.search(html)
    if not m:
        raise RuntimeError(f"{url}: missing __NEXT_DATA__ payload")
    return json.loads(m.group(1))["props"]["pageProps"]


def _normalize_from_parts(
    product: dict[str, Any],
    category: str,
    *,
    abv: float | None,
    origin: str | None,
    brewer: str | None,
    url: str,
    detail_oos: bool = False,
) -> dict[str, Any]:
    price = money(product.get("displayPrice"))
    promotions = product.get("promotions") or []
    was = next((money(p["wasDisplayPrice"]) for p in promotions if p.get("wasDisplayPrice")), None)
    regular = was if was is not None else product["currentSaleUnitPrice"]["price"]["amount"]
    labels = [p["promotionDescription"] for p in promotions if p.get("promotionDescription")]
    return normalized(
        store=STORE,
        sku=product["lineNumber"],
        title=product["name"],
        brand=product.get("brand") or "",
        category=category,
        size=product.get("size") or "",
        abv=abv,
        origin=origin,
        brewer=brewer,
        in_stock=bool(
            price is not None
            and not product.get("markedForDelete")
            and not (product.get("outOfStock") or detail_oos)
        ),
        price=price,
        regular=float(regular),
        was=was,
        offer=", ".join(dict.fromkeys(labels)) or None,
        image=product.get("thumbnail"),
        url=url,
        alcohol_free=any(t.get("name") == "No alcohol" for t in product.get("productTags", [])),
    )


def collect(
    *,
    browser_name: str | None = None,
    cached_records: dict[str, dict[str, Any]] | None = None,
    workers: int = 2,
    daily_refresh: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, int], dict[str, tuple[dict[str, Any], str]]]:
    del browser_name  # no browser needed
    tls = threading.local()

    def _sess() -> cffi_requests.Session:
        s = getattr(tls, "s", None)
        if s is None:
            s = cffi_requests.Session(impersonate="chrome131")
            tls.s = s
        return s

    cat_specs = [
        ("beer", "beer"),
        ("cider", "cider"),
        ("beer", "beer/low_and_alcohol_free_beer"),
    ]

    def _discover_cat(path: str) -> tuple[str, str, int]:
        url = f"{AISLE}/{path}"
        r = _sess().get(url, headers=HEADERS, timeout=25)
        if r.status_code != 200:
            raise RuntimeError(f"Waitrose HTTP {r.status_code} on {url}")
        props = _extract_next_props(url, r.text)
        return path, str(props["category"]), int(props["response"]["totalMatches"])

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(cat_specs)) as pool:
        discovered = dict(
            (path, (cat_id, expected))
            for path, cat_id, expected in pool.map(lambda c: _discover_cat(c[1]), cat_specs)
        )

    browse_tasks: list[tuple[str, str, int, int]] = []
    for _cat, path in cat_specs:
        cat_id, expected = discovered[path]
        for start in range(0, expected, PAGE_SIZE):
            browse_tasks.append((path, cat_id, start, expected))

    def _browse_page(task: tuple[str, str, int, int]) -> tuple[str, int, dict[str, Any]]:
        path, cat_id, start, _expected = task
        last_err: str | None = None
        for attempt in range(3):
            r = _sess().post(
                BROWSE,
                headers=BROWSE_HEADERS,
                json={
                    "customerSearchRequest": {
                        "queryParams": {
                            "category": cat_id,
                            "size": PAGE_SIZE,
                            "start": start,
                            "sortBy": "MOST_POPULAR",
                        }
                    }
                },
                timeout=25,
            )
            if r.status_code == 200:
                payload = r.json()
                if payload.get("productsInResultset"):
                    return path, start, payload
                last_err = f"Waitrose {path} empty page at offset {start}"
            else:
                last_err = f"Waitrose browse HTTP {r.status_code} for {path} start={start}"
            if attempt < 2:
                time.sleep(0.8 * (attempt + 1))
        raise RuntimeError(last_err or f"Waitrose browse failed for {path} start={start}")

    by_path_start: dict[str, dict[int, dict[str, Any]]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(4, len(browse_tasks)))) as pool:
        for path, start, result in pool.map(_browse_page, browse_tasks):
            by_path_start.setdefault(path, {})[start] = result

    counts: dict[str, int] = {}
    unique: dict[str, tuple[dict[str, Any], str]] = {}
    for category, path in cat_specs:
        _cat_id, expected = discovered[path]
        products: dict[str, dict[str, Any]] = {}
        for start in sorted(by_path_start.get(path) or {}):
            result = by_path_start[path][start]
            if not result.get("productsInResultset"):
                raise RuntimeError(f"Waitrose {path} empty page at offset {start}")
            for component in result.get("componentsAndProducts") or []:
                product = component.get("searchProduct")
                if product and not product.get("sponsored"):
                    products[product["lineNumber"]] = product
        if len(products) < expected - 5:
            raise RuntimeError(f"{path}: found {len(products)} of {expected} products")
        counts[path] = len(products)
        for sku, product in products.items():
            unique.setdefault(sku, (product, category))

    mandatory_pdp: list[tuple[str, dict[str, Any], str]] = []
    cached_rows: dict[str, dict[str, Any]] = {}
    incomplete_cached: list[str] = []
    complete_cached: list[str] = []
    rows_by_sku: dict[str, dict[str, Any]] = {}

    for sku, (product, category) in unique.items():
        if sku in NON_DRINK_SKUS:
            continue
        prev = cached_records.get(sku) if cached_records else None
        if (
            prev is not None
            and prev.get("title") == product.get("name")
            and (prev.get("size") or "") == (product.get("size") or "")
        ):
            fallback_url = f"{BASE}/ecom/products/product/{product['id']}"
            prev_url = prev.get("product_url") or fallback_url
            cached_row = _normalize_from_parts(
                product,
                category,
                abv=prev.get("abv"),
                origin=prev.get("origin"),
                brewer=prev.get("brewer"),
                url=prev_url,
                detail_oos=False,
            )
            cached_rows[sku] = cached_row
            rows_by_sku[sku] = cached_row
            if (
                prev.get("abv") is None
                or not prev.get("origin")
                or "/ecom/products/product/" in prev_url
            ):
                incomplete_cached.append(sku)
            else:
                complete_cached.append(sku)
        else:
            mandatory_pdp.append((sku, product, category))

    refresh_skus = (
        select_refresh_skus(
            incomplete_cached,
            complete_cached,
            incomplete_budget=6,
            revalidate_period_days=14,
            revalidate_budget=8,
        )
        if (cached_records and daily_refresh)
        else set()
    )
    need_pdp = mandatory_pdp + [(sku, unique[sku][0], unique[sku][1]) for sku in sorted(refresh_skus)]
    throttled = threading.Event()

    def _fetch_pdp(item: tuple[str, dict[str, Any], str]) -> tuple[str, dict[str, Any]]:
        sku, product, category = item
        if throttled.is_set():
            if sku in cached_rows:
                return sku, cached_rows[sku]
            raise RuntimeError(f"Waitrose PDP fetch aborted after throttle for {sku}")
        time.sleep(0.15)
        if throttled.is_set():
            if sku in cached_rows:
                return sku, cached_rows[sku]
            raise RuntimeError(f"Waitrose PDP fetch aborted after throttle for {sku}")
        url = f"{BASE}/ecom/products/product/{product['id']}"
        try:
            r = _sess().get(url, headers=HEADERS, timeout=25)
            if r.status_code in (403, 429, 503):
                throttled.set()
                if sku in cached_rows:
                    return sku, cached_rows[sku]
                raise RuntimeError(f"Waitrose PDP HTTP {r.status_code} on {url}")
            if r.status_code != 200:
                raise RuntimeError(f"Waitrose PDP HTTP {r.status_code} on {url}")
            props = _extract_next_props(url, r.text)
        except Exception:
            if sku in cached_rows:
                throttled.set()
                return sku, cached_rows[sku]
            raise
        detail = props["product"]
        canon_m = CANONICAL_RE.search(r.text)
        canonical = canon_m.group(1) if canon_m else url
        contents = detail.get("contents") or {}
        description = contents.get("marketingDescBop") or ""
        address = detail.get("manufacturersAddress") or ""
        origin = next(
            (
                entry["value"]
                for entry in (contents.get("origins") or [])
                if entry.get("value") and re.search(r"country of origin|brewed in|produced in", entry["name"], re.I)
            ),
            None,
        )
        if not origin:
            origin = first_match(
                r"\bbrewed in ((?:[\w -]+, )?(?:England|Scotland|Wales|Ireland|United Kingdom|Italy|Germany|Belgium|Netherlands|Spain|France|Poland|United States|Mexico|Australia|Czech Republic))(?=[.,;–]|$)",
                description,
            )
        brewer = first_match(r"\bbrewed(?:\s+and\s+\w+)?\s+by\s*:?\s*([^,\n]+)", address)
        abv_raw = (detail.get("alcoholDetails") or {}).get("percentByVolume")
        abv = float(abv_raw) if abv_raw is not None else None
        return sku, _normalize_from_parts(
            product,
            category,
            abv=abv,
            origin=origin,
            brewer=brewer,
            url=canonical,
            detail_oos=bool(detail.get("outOfStock")),
        )

    if need_pdp:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(workers, len(need_pdp)))) as pool:
            futs = {pool.submit(_fetch_pdp, item): item[0] for item in need_pdp}
            first_err: Exception | None = None
            for fut in concurrent.futures.as_completed(futs):
                sku = futs[fut]
                if fut.cancelled():
                    if sku in cached_rows:
                        rows_by_sku[sku] = cached_rows[sku]
                    elif first_err is None:
                        first_err = RuntimeError(f"Waitrose PDP fetch aborted after throttle for {sku}")
                    continue
                try:
                    res_sku, row = fut.result()
                    rows_by_sku[res_sku] = row
                except Exception as exc:
                    if first_err is None:
                        first_err = exc
                if throttled.is_set():
                    for pending in futs:
                        pending.cancel()
            if first_err is not None:
                raise first_err

    beers = [rows_by_sku[sku] for sku in unique if sku not in NON_DRINK_SKUS]
    return beers, counts, unique


def main() -> None:
    parser = parser_for(STORE)
    parser.add_argument("--browser", choices=("webkit", "firefox"), default="webkit")
    args = parser.parse_args()
    beers, counts, unique = collect(browser_name=args.browser)
    write_snapshot(
        args.output,
        STORE,
        {
            "category_counts": counts,
            "inventory_scope": "Waitrose.com online grocery listings without a postcode or booked slot",
            "catalogue_count": len(unique),
            "excluded_non_drink_skus": sorted(NON_DRINK_SKUS.intersection(unique)),
        },
        beers,
    )


if __name__ == "__main__":
    main()
