"""Collect Asda UK's public beer & cider catalogue via its public Algolia index + curl_cffi PDPs.

Asda's storefront React grid is backed directly by its public `ASDA_PRODUCTS` Algolia
index (credentials embedded in `#mobify-data.__CONFIG__.app.algolia`). Querying Algolia
directly returns every beer & cider listing with exact shelf prices, was-prices, promos,
and stock in <1s without launching a browser. Static PDP metadata (`abv`, `origin`,
`brewer`, canonical URL, og:image) is reused from delta history for unchanged SKUs and
fetched concurrently over `curl_cffi` for new or changed SKUs.
"""
from __future__ import annotations

import concurrent.futures
import json
import re
import threading
import urllib.parse
from datetime import datetime, timezone
from typing import Any

from curl_cffi import requests as cffi_requests

from albertwine.stores.common import select_refresh_skus
from albertwine.stores.gb.asda_ocado_common import main, normalize_capture

ASDA_ORIGIN = "https://www.asda.com"
ASDA_DEFAULT_STORE_ID = "4565"
ALGOLIA_FALLBACK_APP_ID = "8I6WSKCCNV"
ALGOLIA_FALLBACK_API_KEY = "03e4272048dd17f771da37b57ff8a75e"
ALGOLIA_INDEX = "ASDA_PRODUCTS"

TAXONOMY_KEEP_RE = re.compile(r"beer|lager|ale|stout|porter|bitter|cider", re.I)
NITROSURGE_RE = re.compile(r"nitrosurge.{0,8}device\s*-\s*easy to use", re.I)
MOBIFY_RE = re.compile(r'<script[^>]*id="mobify-data"[^>]*>(.*?)</script>', re.S)
OG_IMAGE_RE = re.compile(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', re.I)
CANONICAL_RE = re.compile(r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\']([^"\']+)["\']', re.I)


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def _discover_algolia_creds(sess: cffi_requests.Session) -> tuple[str, str, str]:
    r = sess.get(
        f"{ASDA_ORIGIN}/groceries/beer-wine-spirits/beer-lager-ales/view-all-beer-lager-ales",
        headers={"Accept-Language": "en-GB,en;q=0.9"},
        timeout=20,
    )
    m = MOBIFY_RE.search(r.text)
    if not m:
        raise RuntimeError("Could not extract Asda #mobify-data config")
    cfg = json.loads(m.group(1)).get("__CONFIG__", {}).get("app", {}).get("algolia", {})
    app_id = cfg.get("appId")
    api_key = cfg.get("searchAPIKey")
    index_name = cfg.get("productsIndex") or ALGOLIA_INDEX
    if not app_id or not api_key:
        raise RuntimeError("Asda #mobify-data missing algolia credentials")
    return str(app_id), str(api_key), str(index_name)


def _algolia_query(
    sess: cffi_requests.Session,
    app_id: str,
    api_key: str,
    index_name: str,
    params: dict[str, Any],
) -> dict[str, Any]:
    url = f"https://{app_id.lower()}-dsn.algolia.net/1/indexes/{index_name}/query"
    r = sess.post(
        url,
        headers={
            "X-Algolia-Application-Id": app_id,
            "X-Algolia-API-Key": api_key,
            "Content-Type": "application/json",
        },
        json={"params": urllib.parse.urlencode(params)},
        timeout=20,
    )
    if r.status_code != 200:
        raise RuntimeError(f"Asda Algolia HTTP {r.status_code}: {r.text[:200]}")
    return r.json()


def _algolia_multi_query(
    sess: cffi_requests.Session,
    app_id: str,
    api_key: str,
    index_name: str,
    param_list: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    url = f"https://{app_id.lower()}-dsn.algolia.net/1/indexes/*/queries"
    reqs = [{"indexName": index_name, "params": urllib.parse.urlencode(p)} for p in param_list]
    r = sess.post(
        url,
        headers={
            "X-Algolia-Application-Id": app_id,
            "X-Algolia-API-Key": api_key,
            "Content-Type": "application/json",
        },
        json={"requests": reqs},
        timeout=25,
    )
    if r.status_code != 200:
        raise RuntimeError(f"Asda Algolia multi HTTP {r.status_code}: {r.text[:200]}")
    return list(r.json().get("results") or [])


def _compact_hit(raw: dict[str, Any]) -> dict[str, Any] | None:
    if raw.get("DISPLAY_ONLINE") is False:
        return None
    cin = str(raw.get("CIN") or "").strip()
    name = str(raw.get("NAME") or "").strip()
    if not cin or not name:
        return None
    brand = str(raw.get("BRAND") or "").strip()
    title = name if name.lower().startswith(brand.lower()) else f"{brand} {name}".strip()
    taxonomy = raw.get("PRIMARY_TAXONOMY") or {}
    tax_str = " ".join(
        str(taxonomy.get(k) or "") for k in ("DEPT_NAME", "AISLE_NAME", "SHELF_NAME")
    )
    price = (raw.get("PRICES") or {}).get("EN") or {}
    if not price.get("PRICE") or not raw.get("IS_BWS") or not TAXONOMY_KEEP_RE.search(tax_str):
        return None
    category = taxonomy.get("SHELF_NAME") or taxonomy.get("AISLE_NAME") or taxonomy.get("DEPT_NAME") or ""
    if NITROSURGE_RE.search(title):
        return None
    ppu_fmt = str(price.get("PRICEPERUOMFORMATTED") or "")
    retailer_per_litre = price.get("PRICEPERUOM") if re.search(r"/LT$", ppu_fmt, re.I) else None
    stock_map = raw.get("STOCK") or {}
    in_stock = (stock_map.get(ASDA_DEFAULT_STORE_ID) or 0) > 0 if isinstance(stock_map, dict) else False
    offer_parts: list[str] = []
    if price.get("OFFER") and price["OFFER"] != "List":
        offer_parts.append(str(price["OFFER"]))
    for promo in (raw.get("PROMOS") or {}).get("EN") or []:
        if isinstance(promo, dict) and promo.get("NAME"):
            offer_parts.append(str(promo["NAME"]))
    image_id = raw.get("IMAGE_ID")
    image = f"https://asdagroceries.scene7.com/is/image/asdagroceries/{image_id}?$PDPImageProd$" if image_id else None
    return {
        "sku": cin,
        "title": title,
        "brand": brand,
        "category": category,
        "size": raw.get("PACK_SIZE") or "",
        "price": price["PRICE"],
        "previous": price.get("WASPRICE"),
        "retailer_per_litre": retailer_per_litre,
        "in_stock": in_stock,
        "offer": " / ".join(offer_parts),
        "image": image,
        "url": f"{ASDA_ORIGIN}/groceries/product/{_slug(category)}/{_slug(title)}/{cin}",
    }


def _fetch_pdp_detail(sess: cffi_requests.Session, url: str) -> dict[str, Any]:
    r = sess.get(url, headers={"Accept-Language": "en-GB,en;q=0.9"}, timeout=20)
    if r.status_code != 200:
        return {"error": r.status_code}
    html = r.text
    m = MOBIFY_RE.search(html)
    if not m:
        return {"error": "Missing #mobify-data"}
    try:
        product = json.loads(m.group(1))["__PRELOADED_STATE__"]["pageProps"]["pageData"]["initialProduct"]
    except Exception:
        return {"error": "Missing product details"}
    if not product:
        return {"error": "Missing product details"}
    data = json.loads(product.get("c_BRANDBANK_JSON") or "{}")
    origin = next(
        (entry for entry in (data.get("country") or []) if re.search(r"origin", str(entry.get("nameValue") or ""), re.I)),
        None,
    )
    brewed = "\n".join(
        str(x)
        for x in (data.get("manufacturersAddress"), data.get("provenanceStatement"), data.get("companyAddress"))
        if x
    )
    m_brew = re.search(r"brewed by\s*:?\s*([^,\n]+)", brewed, re.I)
    abv_entry = next(
        (
            f
            for f in (data.get("generalAlcoholData") or [])
            if re.search(r"alcohol by volume", str(f.get("nameValue") or ""), re.I)
        ),
        None,
    )
    m_img = OG_IMAGE_RE.search(html)
    m_canon = CANONICAL_RE.search(html)
    return {
        "origin": (origin.get("lookupValue") or origin.get("text")) if origin else None,
        "abv": abv_entry.get("text") if abv_entry else None,
        "brewer": m_brew.group(1).strip() if m_brew else None,
        "image": m_img.group(1) if m_img else None,
        "url": (m_canon.group(1) if m_canon else None) or product.get("originalUrl") or str(r.url),
    }


def _collect_capture(
    *,
    cached_records: dict[str, dict[str, Any]] | None = None,
    workers: int = 4,
    daily_refresh: bool = True,
) -> dict[str, Any]:
    """Collect raw Asda UK capture dict via Algolia + polite curl_cffi PDP enrichment."""
    sess = cffi_requests.Session(impersonate="chrome131")
    app_id, api_key, index_name = ALGOLIA_FALLBACK_APP_ID, ALGOLIA_FALLBACK_API_KEY, ALGOLIA_INDEX

    # 1. Discover all beer & cider aisles under IS_BWS:true
    facet_params = {
        "query": "",
        "hitsPerPage": 0,
        "facets": json.dumps(["PRIMARY_TAXONOMY.AISLE_NAME"]),
        "facetFilters": json.dumps(["IS_BWS:true"]),
    }
    try:
        facet_resp = _algolia_query(sess, app_id, api_key, index_name, facet_params)
    except Exception:
        app_id, api_key, index_name = _discover_algolia_creds(sess)
        facet_resp = _algolia_query(sess, app_id, api_key, index_name, facet_params)

    aisles = (facet_resp.get("facets") or {}).get("PRIMARY_TAXONOMY.AISLE_NAME") or {}
    beer_aisles = sorted(a for a in aisles if TAXONOMY_KEEP_RE.search(a))

    # 2. Fetch every beer/cider aisle plus explicit beer & cider searches in ONE multi-query request
    queries: list[dict[str, Any]] = [
        {
            "query": "",
            "hitsPerPage": 1000,
            "facetFilters": json.dumps(["IS_BWS:true", f"PRIMARY_TAXONOMY.AISLE_NAME:{aisle}"]),
        }
        for aisle in beer_aisles
    ]
    queries.append({"query": "beer", "hitsPerPage": 1000, "facetFilters": json.dumps(["IS_BWS:true"])})
    queries.append({"query": "cider", "hitsPerPage": 1000, "facetFilters": json.dumps(["IS_BWS:true"])})

    results = _algolia_multi_query(sess, app_id, api_key, index_name, queries)
    rows_by_sku: dict[str, dict[str, Any]] = {}
    counts: dict[str, dict[str, Any]] = {}

    labels = beer_aisles + ["beer-search", "cider-search"]
    for lbl, res in zip(labels, results):
        hits = res.get("hits") or []
        kept = 0
        for h in hits:
            comp = _compact_hit(h)
            if comp is not None:
                kept += 1
                rows_by_sku[comp["sku"]] = comp
        counts[lbl] = {"listed": len(hits), "reported": res.get("nbHits"), "kept": kept}

    # 3. Reuse static PDP metadata for complete unchanged SKUs; fetch PDPs for new/changed SKUs,
    #    bounded incomplete retries, and a deterministic daily revalidation slice.
    mandatory_pdp: list[dict[str, Any]] = []
    cached_details: dict[str, dict[str, Any]] = {}
    incomplete_cached: list[str] = []
    complete_cached: list[str] = []

    for sku, row in rows_by_sku.items():
        if not row["in_stock"]:
            row["details"] = {}
            continue
        prev = cached_records.get(sku) if cached_records else None
        if (
            prev is not None
            and prev.get("title") == row["title"]
            and (prev.get("size") or "") == (row.get("size") or "")
        ):
            det = {
                "origin": prev.get("origin"),
                "abv": prev.get("abv"),
                "brewer": prev.get("brewer"),
                "image": prev.get("image_url"),
                "url": prev.get("product_url"),
            }
            cached_details[sku] = det
            row["details"] = det
            if prev.get("abv") is None or not prev.get("origin"):
                incomplete_cached.append(sku)
            else:
                complete_cached.append(sku)
        else:
            mandatory_pdp.append(row)

    refresh_skus = (
        select_refresh_skus(
            incomplete_cached,
            complete_cached,
            incomplete_budget=10,
            revalidate_period_days=14,
            revalidate_budget=10,
        )
        if (cached_records and daily_refresh)
        else set()
    )
    need_pdp = mandatory_pdp + [rows_by_sku[s] for s in sorted(refresh_skus)]

    if need_pdp:
        tls = threading.local()
        throttled = threading.Event()

        def _pdp_sess() -> cffi_requests.Session:
            s = getattr(tls, "s", None)
            if s is None:
                s = cffi_requests.Session(impersonate="chrome131")
                tls.s = s
            return s

        def _worker(row: dict[str, Any]) -> tuple[str, dict[str, Any]]:
            sku = row["sku"]
            if throttled.is_set():
                return sku, cached_details[sku] if sku in cached_details else {"error": "throttled"}
            try:
                det = _fetch_pdp_detail(_pdp_sess(), row["url"])
            except Exception as exc:
                det = {"error": str(exc)}
            err = det.get("error")
            if err in (403, 429, 503):
                throttled.set()
            if err is not None and sku in cached_details:
                # Never clobber known cached metadata on transient PDP errors/429s
                return sku, cached_details[sku]
            if sku in cached_details and err is None:
                prev_det = cached_details[sku]
                return sku, {
                    "origin": det.get("origin") or prev_det.get("origin"),
                    "abv": det.get("abv") if det.get("abv") is not None else prev_det.get("abv"),
                    "brewer": det.get("brewer") or prev_det.get("brewer"),
                    "image": det.get("image") or prev_det.get("image"),
                    "url": det.get("url") or prev_det.get("url"),
                }
            return sku, det

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(workers, len(need_pdp)))) as pool:
            futs = {pool.submit(_worker, row): row["sku"] for row in need_pdp}
            for fut in concurrent.futures.as_completed(futs):
                sku = futs[fut]
                if fut.cancelled():
                    rows_by_sku[sku]["details"] = cached_details[sku] if sku in cached_details else {"error": "throttled"}
                    continue
                res_sku, det = fut.result()
                rows_by_sku[res_sku]["details"] = det
                if throttled.is_set():
                    for pending in futs:
                        pending.cancel()

    return {
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "meta": {
            "catalogues": counts,
            "details_fetched": len(need_pdp),
            "details_reused": sum(1 for r in rows_by_sku.values() if r["in_stock"]) - len(need_pdp),
        },
        "rows": list(rows_by_sku.values()),
    }


def collect(
    *,
    cached_records: dict[str, dict[str, Any]] | None = None,
    workers: int = 4,
    daily_refresh: bool = True,
) -> list[dict[str, Any]]:
    """Collect normalized Asda UK beers via Algolia + polite curl_cffi PDP enrichment."""
    capture = _collect_capture(cached_records=cached_records, workers=workers, daily_refresh=daily_refresh)
    beers, _ = normalize_capture("asda_uk", capture)
    return beers


def scrape(_page: Any = None) -> dict[str, Any]:
    """Return raw Asda capture dict for `asda_ocado_common.main` / `save`."""
    return _collect_capture()


if __name__ == "__main__":
    main("asda_uk", scrape)
