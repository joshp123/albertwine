# /// script
# dependencies = ["curl-cffi"]
# ///
"""Collect M&S UK beer & cider catalogue over HTTP with curl_cffi (no browser required).

Selects the Southbank Place (SE1 7ND, store id 919) Foodhall via the `MS_FOOD_STORE`
cookie, fetches category listings concurrently via `/food/_data/api/fetch-plp`, and
reuses static PDP metadata (ABV, origin, brewer) from delta history for unchanged SKUs
while fetching PDPs concurrently for any new or changed SKUs.
"""
from __future__ import annotations

import concurrent.futures
import json
import re
import threading
import time
from typing import Any
from urllib.parse import quote, urlencode, urljoin

from curl_cffi import requests as cffi_requests

from albertwine.stores.common import select_refresh_skus
from albertwine.stores.gb.catalogue import first_match, money, normalized, parser_for, write_snapshot

STORE = "ms_uk"
BASE = "https://www.marksandspencer.com"
AISLE = f"{BASE}/food/l/drinks/alcoholic-drinks"
IMAGE = "https://assets.digitalcontent.marksandspencer.app/image/upload/w_420,q_auto,f_auto/"
POSTCODE = "SE1 7ND"
FOODHALL = "SOUTHBANK PLACE"
STORE_ID = "919"
STORE_COOKIE_VAL = quote(json.dumps({"id": STORE_ID, "name": FOODHALL}, separators=(",", ":")))
HEADERS = {"Accept-Language": "en-GB,en;q=0.9"}

NEXT_DATA_RE = re.compile(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)

# The product text omits these pack labels. Tie them to the exact image asset
# so a replacement pack falls back to the live page data.
PACK_LABELS = {
    "dc25ad04bc6424e4e19377627199f8c1.jpg": ("4x330ml", 5.3, None, "Vocation Brewery"),
    "88d0760bd5594ee2d83b1aa25f1e0166.jpg": ("4x330ml", 4.9, "Bavaria, Germany", "ABK Brewery"),
    "1e1bc3c480e3bb1d6b34c4f4ecd4451e.jpg": ("4x330ml", 4.8, None, None),
    "0995a9761d34c1426165bc9def93a3d1.jpg": ("4x330ml", 4.5, None, None),
    "f62dcf676d8f70a01aaa4fc4358443a9.jpg": ("6x330ml", None, None, None),
    "f4bbb0d10ce711a06b6957cdf186cd9f.jpg": ("4x440ml", 5.0, "Brabant", "Haacht Brewery"),
    "3592f04d38c5eeb9db9cb42d43e3f172.jpg": ("4x330ml", None, None, "Rye River Brewing Co."),
}
PLACE = r"(?-i:[A-Z])[\w'-]*(?: (?-i:[A-Z])[\w'-]*)*"


def _make_session() -> cffi_requests.Session:
    sess = cffi_requests.Session(impersonate="chrome131")
    sess.cookies.set("MS_FOOD_STORE", STORE_COOKIE_VAL, domain="www.marksandspencer.com")
    return sess


def _extract_view_model(url: str, html: str) -> dict[str, Any]:
    m = NEXT_DATA_RE.search(html)
    if not m:
        raise RuntimeError(f"{url}: missing __NEXT_DATA__ payload")
    vm = (json.loads(m.group(1)).get("props") or {}).get("pageProps", {}).get("viewModel")
    if not isinstance(vm, dict):
        raise RuntimeError(f"{url}: missing viewModel in __NEXT_DATA__")
    return vm


def product_details(product: dict[str, Any], description: str) -> tuple[str, float | None, str | None, str | None]:
    abv = first_match(
        r"\b(\d+(?:\.\d+)?)\s*%\s*(?:a\.?b\.?v\.?|alcohol|(?:ipa|lager|cider|beer|stout)\b)",
        description,
    ) or first_match(r"\b(?:abv|alcohol by volume)\s*:?\s*(\d+(?:\.\d+)?)\s*%", description)
    origin = first_match(
        rf"\b(?:brewed|produced|made)(?: by)? in (?:the (?:heart of )?)?({PLACE}(?:, {PLACE}(?=[.;]|$))?)",
        description,
    )
    if origin == "UK":
        origin = "United Kingdom"
    if not origin and "Spanish-brewed" in description:
        origin = "Spain"
    brewer = first_match(
        r"\bin collaboration with (?:[\w -]+-based Brewery, )?"
        r"((?-i:[A-Z])[^,.;]+)",
        description,
    ) or first_match(
        r"\b(?:brewed(?: in [^,.;]+)? by|at the award-winning) "
        r"(?:(?:the esteemed|the masters at) )?((?-i:[A-Z])[^,.;]+?)(?= in |[,.;]|$)",
        description,
    )
    size = product.get("weight") or ""
    pack = PACK_LABELS.get(product.get("imageUrl") or "")
    if pack:
        size, pack_abv, pack_origin, pack_brewer = pack
        abv = abv or pack_abv
        origin = origin or pack_origin
        brewer = pack_brewer or brewer
    return size, float(abv) if abv is not None else None, origin, brewer


def _normalize_from_parts(
    product: dict[str, Any],
    category: str,
    *,
    size: str,
    abv: float | None,
    origin: str | None,
    brewer: str | None,
    description: str = "",
) -> dict[str, Any]:
    url = urljoin(BASE, product["seoUrl"])
    prices = re.findall(r"£\s*(\d+(?:\.\d+)?)", product.get("price") or "")
    if len(prices) > 1:
        raise ValueError(f"Unexpected M&S price for {product['id']}: {product['price']}")
    price = money(product.get("price"))
    stock = (product.get("stockLevelIndicator") or {}).get("trackingValue")
    offer = ", ".join(
        label.get("text", "")
        for label in product.get("labels") or []
        if isinstance(label, dict) and label.get("text")
    ) or None
    return normalized(
        store=STORE,
        sku=product["id"],
        title=product["title"],
        brand=product.get("brand") or "M&S",
        category=category,
        size=size,
        abv=abv,
        origin=origin,
        brewer=brewer,
        in_stock=stock in {"in_stock", "low_stock"},
        price=price,
        regular=price,
        was=None,
        offer=offer,
        image=urljoin(IMAGE, product["imageUrl"]) if product.get("imageUrl") else None,
        url=url,
        description=description,
    )


def collect(
    *,
    executable_path: str | None = None,
    channel: str | None = None,
    cached_records: dict[str, dict[str, Any]] | None = None,
    workers: int = 2,
    daily_refresh: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, int], dict[str, tuple[dict[str, Any], str]], list[dict[str, Any]]]:
    del executable_path, channel  # no browser needed
    tls = threading.local()

    def _sess() -> cffi_requests.Session:
        s = getattr(tls, "s", None)
        if s is None:
            s = _make_session()
            tls.s = s
        return s

    cat_specs = [
        ("beer", "beer"),
        ("cider", "cider"),
        ("beer", "beer/no-and-low-alcohol-beer"),
    ]

    def _fetch_cat_id(path: str) -> tuple[str, str]:
        url = f"{AISLE}/{path}"
        r = _sess().get(url, headers=HEADERS, timeout=25)
        if r.status_code != 200:
            raise RuntimeError(f"M&S HTTP {r.status_code} on {url}")
        vm = _extract_view_model(url, r.text)
        cid = vm.get("categoryId") or (vm.get("product") or {}).get("categoryId")
        if not cid:
            raise RuntimeError(f"M&S missing categoryId on {url}")
        return path, str(cid)

    def _fetch_plp_page(cid: str, page_num: int) -> dict[str, Any]:
        query = urlencode({"categoryId": cid, "page": page_num})
        url = f"{BASE}/food/_data/api/fetch-plp?{query}"
        r = _sess().get(url, headers=HEADERS, timeout=25)
        if r.status_code != 200:
            raise RuntimeError(f"M&S HTTP {r.status_code} on {url}")
        return r.json()

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(cat_specs)) as pool:
        cat_ids = dict(pool.map(lambda c: _fetch_cat_id(c[1]), cat_specs))

    # Fetch page 1 of all categories concurrently, then remaining pages concurrently
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(cat_specs)) as pool:
        first_pages = dict(
            zip(
                (p for _, p in cat_specs),
                pool.map(lambda c: _fetch_plp_page(cat_ids[c[1]], 1), cat_specs),
            )
        )

    extra_tasks: list[tuple[str, str, int]] = []
    pages_by_path: dict[str, list[dict[str, Any]]] = {}
    for _cat, path in cat_specs:
        d1 = first_pages[path]
        pages_by_path[path] = [d1]
        tp = int((d1.get("pagination") or {}).get("totalPages") or 1)
        for pg in range(2, tp + 1):
            extra_tasks.append((path, cat_ids[path], pg))

    if extra_tasks:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(extra_tasks))) as pool:
            futs = {pool.submit(_fetch_plp_page, cid, pg): (path, pg) for path, cid, pg in extra_tasks}
            extra_by_path: dict[str, dict[int, dict[str, Any]]] = {}
            for fut in concurrent.futures.as_completed(futs):
                path, pg = futs[fut]
                extra_by_path.setdefault(path, {})[pg] = fut.result()
            for path, pmap in extra_by_path.items():
                for pg in sorted(pmap):
                    pages_by_path[path].append(pmap[pg])

    categories: dict[str, int] = {}
    unique: dict[str, tuple[dict[str, Any], str]] = {}
    for category, path in cat_specs:
        products: dict[str, dict[str, Any]] = {}
        total = 0
        for data in pages_by_path[path]:
            total = int((data.get("pagination") or {}).get("totalItems") or total)
            for group in (data.get("productLists") or {}).values():
                for product in group:
                    products[product["id"]] = product
        if len(products) != total:
            raise RuntimeError(f"{path}: found {len(products)} of {total} products")
        categories[path] = total
        for sku, product in products.items():
            if sku not in unique or (not unique[sku][0].get("price") and product.get("price")):
                unique[sku] = (product, category)

    if not any(product.get("price") for product, _ in unique.values()):
        raise RuntimeError(f"M&S returned no shelf prices for {FOODHALL}")

    # Determine which SKUs can reuse static PDP metadata vs need live PDP fetch
    mandatory_pdp: list[tuple[str, dict[str, Any], str]] = []
    cached_rows: dict[str, dict[str, Any]] = {}
    incomplete_cached: list[str] = []
    complete_cached: list[str] = []
    rows_by_sku: dict[str, dict[str, Any]] = {}

    for sku, (product, category) in unique.items():
        plp_weight = product.get("weight") or ""
        pack_override = PACK_LABELS.get(product.get("imageUrl") or "")
        expected_size = pack_override[0] if pack_override else plp_weight
        stock = (product.get("stockLevelIndicator") or {}).get("trackingValue")
        # Unpriced or out-of-stock SKUs are excluded from the live catalogue; avoid wasting
        # ~47 Akamai-rate-limited PDP fetches on them every run.
        if not product.get("price") or stock not in {"in_stock", "low_stock"}:
            rows_by_sku[sku] = _normalize_from_parts(
                product,
                category,
                size=expected_size,
                abv=pack_override[1] if pack_override else None,
                origin=pack_override[2] if pack_override else None,
                brewer=pack_override[3] if pack_override else None,
            )
            continue
        prev = cached_records.get(sku) if cached_records else None
        if (
            prev is not None
            and prev.get("title") == product.get("title")
            and (prev.get("size") or "") == expected_size
            and prev.get("unit_ml") is not None
        ):
            size = prev.get("size") or expected_size
            abv = prev.get("abv")
            origin = prev.get("origin")
            brewer = prev.get("brewer")
            row = _normalize_from_parts(
                product,
                category,
                size=size,
                abv=abv,
                origin=origin,
                brewer=brewer,
            )
            # Preserve exact description-derived pack_count / unit_ml / volume_l if weight omitted pack count
            if row.get("pack_count") != prev.get("pack_count") or row.get("unit_ml") != prev.get("unit_ml"):
                row["pack_count"] = prev["pack_count"]
                row["unit_ml"] = prev["unit_ml"]
                row["volume_l"] = prev.get("volume_l")
                if row.get("volume_l") and row.get("price_gbp") is not None:
                    row["gbp_per_litre"] = round(row["price_gbp"] / row["volume_l"], 2)
            cached_rows[sku] = row
            rows_by_sku[sku] = row
            if abv is None or not origin:
                incomplete_cached.append(sku)
            else:
                complete_cached.append(sku)
        else:
            mandatory_pdp.append((sku, product, category))

    refresh_skus = (
        select_refresh_skus(
            incomplete_cached,
            complete_cached,
            incomplete_budget=8,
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
            raise RuntimeError(f"M&S PDP fetch aborted after throttle for {sku}")
        time.sleep(0.15)
        if throttled.is_set():
            if sku in cached_rows:
                return sku, cached_rows[sku]
            raise RuntimeError(f"M&S PDP fetch aborted after throttle for {sku}")
        url = urljoin(BASE, product["seoUrl"])
        try:
            r = _sess().get(url, headers=HEADERS, timeout=25)
            if r.status_code in (403, 429, 503):
                throttled.set()
                if sku in cached_rows:
                    return sku, cached_rows[sku]
                raise RuntimeError(f"M&S PDP HTTP {r.status_code} on {url}")
            if r.status_code != 200:
                raise RuntimeError(f"M&S PDP HTTP {r.status_code} on {url}")
            detail = _extract_view_model(url, r.text)
        except Exception:
            if sku in cached_rows:
                throttled.set()
                return sku, cached_rows[sku]
            raise
        description = " ".join(filter(None, (detail.get("description"), detail.get("descriptionExpanded"))))
        size, abv, origin, brewer = product_details(product, description)
        return sku, _normalize_from_parts(
            product,
            category,
            size=size,
            abv=abv,
            origin=origin,
            brewer=brewer,
            description=description,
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
                        first_err = RuntimeError(f"M&S PDP fetch aborted after throttle for {sku}")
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

    beers: list[dict[str, Any]] = []
    unpriced: list[dict[str, Any]] = []
    for sku in unique:
        row = rows_by_sku[sku]
        (beers if row["price_gbp"] is not None else unpriced).append(row)
    return beers, categories, unique, unpriced


def main() -> None:
    parser = parser_for(STORE)
    parser.add_argument("--channel", help="Ignored (HTTP collector)")
    parser.add_argument("--executable-path", help="Ignored (HTTP collector)")
    args = parser.parse_args()
    beers, categories, unique, unpriced = collect(
        executable_path=args.executable_path,
        channel=args.channel,
    )
    write_snapshot(
        args.output,
        STORE,
        {
            "store_name": FOODHALL,
            "store_postcode": POSTCODE,
            "category_counts": categories,
            "catalogue_count": len(unique),
            "unpriced_count": len(unpriced),
            "unpriced_products": unpriced,
        },
        beers,
    )


if __name__ == "__main__":
    main()
