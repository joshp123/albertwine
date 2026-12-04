#!/usr/bin/env python3
"""Collect PLUS's public wine aisle via its OutSystems product-list JSON API.

Auto-discovers the active OutSystems `moduleVersion`, `PLP_Content*` endpoint path,
and `apiVersion` from `plus.nl/moduleservices/moduleversioninfo` and `moduleinfo`,
then fetches all pages of `/producten/wijn-aperitieven` concurrently over HTTP
(no browser required). --cards accepts previously captured JSONL product arrays.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
from pathlib import Path
from typing import Any

from albertwine.stores.common import (
    atomic_write_json,
    detect_alcohol_free,
    http_request,
    infer_wine_type,
    parse_multibuy_mechanic,
    parse_volume_ml,
    summarize_records,
)

BASE = "https://www.plus.nl"
URL = BASE + "/producten/wijn-aperitieven"
CATEGORY_SLUG = "wijn-aperitieven"
ANON_CSRF_TOKEN = "T6C+9iB49TLra4jEsMeSckDMNhQ="
DATA_ACTION_NAME = "DataActionGetProductListAndCategoryInfo"


def _discover_outsystems_api() -> tuple[str, str, str]:
    """Return `(module_version, endpoint_path, api_version)` from PLUS's live bundle."""
    mv_raw = http_request(f"{BASE}/moduleservices/moduleversioninfo", timeout=15)
    mv = str(json.loads(mv_raw.decode("utf-8"))["versionToken"])

    man_raw = http_request(f"{BASE}/moduleservices/moduleinfo?{mv}", timeout=15)
    url_versions: dict[str, str] = (json.loads(man_raw.decode("utf-8")).get("manifest") or {}).get("urlVersions") or {}

    # Prefer PLP_Content_Accessibility (current) or PLP_Content (legacy)
    candidates = sorted(
        (u for u in url_versions if "PLP_Content" in u and u.endswith(".mvc.js")),
        key=lambda u: (0 if "Accessibility" in u else 1, u),
    )
    pattern = re.compile(
        rf'callDataAction\(\s*"{DATA_ACTION_NAME}"\s*,\s*"([^"]+)"\s*,\s*"([^"]+)"'
    )
    for js_path in candidates:
        ver_q = url_versions.get(js_path, "")
        js_txt = http_request(f"{BASE}{js_path}{ver_q}", timeout=20).decode("utf-8", errors="replace")
        m = pattern.search(js_txt)
        if m:
            return mv, m.group(1).lstrip("/"), m.group(2)

    raise RuntimeError(f"Could not discover PLUS {DATA_ACTION_NAME} endpoint/apiVersion from moduleinfo")


def _fetch_page(
    mv: str,
    endpoint: str,
    av: str,
    page_num: int,
) -> dict[str, Any]:
    payload = {
        "versionInfo": {"moduleVersion": mv, "apiVersion": av},
        "viewName": "MainFlow.ProductListPage",
        "screenData": {
            "variables": {
                "LocalCategoryID": 0,
                "LocalCategoryName": "",
                "LocalCategoryParentId": 0,
                "LocalCategoryTitle": "",
                "ProductList_All": {"List": []},
                "PageNumber": page_num,
                "CategorySlug": CATEGORY_SLUG,
                "_categorySlugInDataFetchStatus": 1,
                "URLPageNumber": page_num,
                "_uRLPageNumberInDataFetchStatus": 1,
            }
        },
    }
    raw = http_request(
        f"{BASE}/{endpoint}",
        data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
        headers={
            "Content-Type": "application/json; charset=UTF-8",
            "Accept": "application/json",
            "X-CSRFToken": ANON_CSRF_TOKEN,
            "Referer": URL,
            "Origin": BASE,
        },
        timeout=25,
    )
    body = json.loads(raw.decode("utf-8"))
    data = body.get("data")
    if not isinstance(data, dict) or not data:
        raise RuntimeError(f"PLUS OutSystems API returned empty data on page {page_num}")
    return data


def _unwrap_item(raw: dict[str, Any]) -> dict[str, Any]:
    inner = raw.get("PLP_Str")
    return inner if isinstance(inner, dict) else raw


def collect(*, workers: int = 12) -> list[dict[str, Any]]:
    mv, endpoint, av = _discover_outsystems_api()
    first = _fetch_page(mv, endpoint, av, 1)
    total_pages = int(first.get("TotalPages") or 1)
    total_items = int(first.get("TotalNumberItems") or 0)
    if total_items <= 0:
        raise RuntimeError("PLUS returned zero items on page 1")

    by_sku: dict[str, dict[str, Any]] = {}

    def _ingest(page_data: dict[str, Any]) -> None:
        pl = page_data.get("ProductList") or {}
        for entry in pl.get("List") or []:
            item = _unwrap_item(entry)
            sku = str(item.get("SKU") or "").strip()
            if sku and sku not in by_sku:
                by_sku[sku] = item

    _ingest(first)

    if total_pages > 1:
        pages = list(range(2, total_pages + 1))
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(workers, len(pages)))) as pool:
            futs = {pool.submit(_fetch_page, mv, endpoint, av, p): p for p in pages}
            page_results: dict[int, dict[str, Any]] = {}
            for fut in concurrent.futures.as_completed(futs):
                page_results[futs[fut]] = fut.result()
        for p in sorted(page_results):
            _ingest(page_results[p])

    items = list(by_sku.values())
    if len(items) < max(1, int(total_items * 0.95)):
        raise ValueError(f"Expected ~{total_items} unique aisle products, received {len(items)}")
    return items


def is_wine(item: dict[str, Any]) -> bool:
    if re.search(r'\bcrodino\b', item["Name"], re.I):
        return False
    cats = [x["Name"].lower() for x in (item.get("Categories") or {}).get("List", [])]
    if any(x in ("rode wijn", "witte wijn", "rosé", "mousserend", "alcoholvrije wijn",
                 "kerst port", "kerst witte wijn", "kerst rode wijn", "kerst mousserende wijn",
                 "alcoholvrije kerst", "pasen alcoholvrije wijn", "port", "vermouth") for x in cats):
        return True
    if cats and cats != ["wijn, aperitieven", "slijterij"]:
        return False
    return bool(re.search(r'\b(port|sherry|vermouth|amarone|garnacha|spumante|cava|offley|lillet)\b', item["Name"], re.I))


def normalize(p: dict[str, Any]) -> dict[str, Any]:
    title = p["Name"].strip()
    cats = [c["Name"] for c in (p.get("Categories") or {}).get("List", [])]
    size = (p.get("Product_Subtitle") or "").removeprefix("Per ")
    volume, pack = parse_volume_ml(size, title)
    pack = pack or ("doos" in (p.get("Slug") or "") and bool(volume and volume > 1500))
    regular = float(p["OriginalPrice"])
    new = float(p.get("NewPrice") or 0)
    price = new if new > 0 else regular
    desc = p.get("PromotionLabel") or p.get("PromotionBasedLabel") or None
    multi, qty, effective = parse_multibuy_mechanic(desc, regular)
    offer = new > 0 and new < regular and not multi
    date = lambda k: p.get(k) if p.get(k) and p[k] != "1900-01-01" else None
    wine_type = "fortified" if re.search(r'\b(offley|lillet)\b', title, re.I) else infer_wine_type("Wijn", cats, title)
    offline_only = bool(p.get("IsOfflineSaleOnly"))
    available_online = bool(p.get("IsAvailable")) and not offline_only
    return {"store": "plus", "sku": p["SKU"], "title": title, "brand": p.get("Brand") or None,
            "category": "Wijn", "subcategories": cats, "wine_type": wine_type,
            "is_alcohol_free": detect_alcohol_free(title, cats), "is_multipack": pack, "size": size or None,
            "volume_ml": volume, "is_standard_75cl": bool(volume and 700 <= volume <= 760 and not pack),
            "in_stock": available_online, "availability": "OFFLINE_ONLY" if offline_only else ("AVAILABLE" if available_online else "UNAVAILABLE"),
            "price_eur": price, "regular_price_eur": regular, "promo_price_eur": price if offer else None,
            "price_was_eur": regular if offer else None,
            "price_per_75cl_eur": round(price * 750 / volume, 2) if volume else None,
            "is_offer": offer, "is_multibuy": multi, "min_qualifying_qty": qty,
            "multibuy_desc": desc if multi else None, "multibuy_effective_unit_eur": effective,
            "discount_desc": desc, "bonus_start_date": date("PromotionStartDate"),
            "bonus_end_date": date("PromotionEndDate"), "bonus_period_desc": None,
            "upcoming_bonus": None, "ean": p.get("EAN") or None, "abv": None, "origin": None,
            "image_url": p.get("ImageURL") or None, "product_url": BASE + "/product/" + p["Slug"],
            "offline_sale_only": offline_only,
            "data_source": "product_card" if p.get("_dom_only") else "product_list"}


def collect_normalized() -> list[dict[str, Any]]:
    items = collect()
    wines = [normalize(item) for item in items if is_wine(item) and not item.get("CitrusAdId")]
    if not wines:
        raise ValueError("Empty PLUS wine catalogue")
    return wines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json-out", required=True)
    parser.add_argument("--cards", help="JSONL arrays captured from the public aisle")
    args = parser.parse_args()
    if args.cards:
        with open(args.cards, encoding="utf-8") as f:
            items = [_unwrap_item(item) for line in f for item in json.loads(line)]
    else:
        items = collect()
    wines = [normalize(item) for item in items if is_wine(item) and not item.get("CitrusAdId")]
    if not wines or len({x["sku"] for x in wines}) != len(wines):
        raise ValueError("Empty or duplicate wine catalogue")
    summary = summarize_records("plus", wines)
    summary.update(source_url=URL, aisle_products=len(items),
                   dom_only_records=sum(bool(x.get("_dom_only")) for x in items if is_wine(x)))
    atomic_write_json(Path(args.json_out), {"summary": summary, "wines": wines})
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
