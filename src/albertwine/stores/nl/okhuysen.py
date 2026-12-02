#!/usr/bin/env python3
"""Okhuysen (okhuysen.nl) wine catalogue & promo collector.

Paginates Okhuysen's public SSR catalogue (/wijn?page=1..N, ~60 wines/page).
Extracts structured product cards (SKU, title with vintage, producer/domain,
bottle volume, colour badge, regular vs discounted price incl. BTW, status
badges such as Voorverkoop / Uitverkocht, image URL, product URL) and enriches
category/brand from the page's GA4 item payload.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import gzip
import html as html_mod
import json
import os
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any

from albertwine.stores.common import (
    USER_AGENT,
    atomic_write_json,
    connect_store_db,
    detect_alcohol_free,
    finish_sync_run,
    infer_wine_type,
    parse_volume_ml,
    save_store_snapshot,
    start_sync_run,
    strip_private_fields,
    summarize_records,
)

DEFAULT_STORES_DB = os.environ.get(
    "STORES_DB", str(Path(os.environ.get("ALBERTWINE_DATA", "data")) / ".cache" / "stores.sqlite")
)

OKHUYSEN_BASE = "https://okhuysen.nl"
OKHUYSEN_WIJN_URL = f"{OKHUYSEN_BASE}/wijn"

TYPE_CLASS_MAP = {
    "red": "red",
    "white": "white",
    "rose": "rose",
    "sparkling": "sparkling",
    "bubbles": "sparkling",
    "dessert": "other",
    "fortified": "fortified",
    "port": "fortified",
}


def _fetch_html(url: str, timeout: int = 25) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Language": "nl-NL,nl;q=0.9,en;q=0.8",
            "Accept-Encoding": "gzip",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip" or raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return raw.decode("utf-8", errors="replace")


def parse_ga4_items(page_html: str) -> dict[str, dict[str, Any]]:
    """Extract GA4 ecommerce items keyed by item_id (SKU) from Livewire snapshot or inline JS."""
    out: dict[str, dict[str, Any]] = {}
    unescaped = html_mod.unescape(page_html)
    # Match escaped or unescaped JSON item objects containing item_id
    for m in re.finditer(
        r'\{\\?"item_id\\?":\\?"(\d+)\\?",\\?"item_name\\?":\\?"(.*?)\\?",\\?"item_brand\\?":\\?"(.*?)\\?",\\?"item_category\\?":\\?"(.*?)\\?",\\?"price\\?":([0-9.]+),\\?"discount\\?":([0-9.]+)',
        unescaped,
    ):
        sku = m.group(1)
        try:
            name = json.loads(f'"{m.group(2)}"')
            brand = json.loads(f'"{m.group(3)}"')
            cat = json.loads(f'"{m.group(4)}"')
        except Exception:
            name, brand, cat = m.group(2), m.group(3), m.group(4)
        out[sku] = {
            "item_id": sku,
            "item_name": name,
            "item_brand": brand,
            "item_category": cat,
            "price": float(m.group(5)),
            "discount": float(m.group(6)),
        }
    return out


def parse_okhuysen_page(page_html: str) -> tuple[list[dict[str, Any]], int]:
    ga4_by_sku = parse_ga4_items(page_html)
    clean = re.sub(r'wire:snapshot="[^"]*"', "", page_html)

    # Detect max pages from "van 24" pagination label
    max_pages = 1
    m_max = re.search(r"\bvan\s+(\d+)\b", clean, re.I)
    if m_max:
        max_pages = max(1, int(m_max.group(1)))

    # Split into individual product cards by wire:key="product-card-column_<SKU>"
    chunks = re.split(r'(?=wire:key="product-card-column_\d+")', clean)
    records: list[dict[str, Any]] = []

    for chunk in chunks:
        m_sku = re.match(r'wire:key="product-card-column_(\d+)"', chunk)
        if not m_sku:
            continue
        sku = m_sku.group(1)
        ga4 = ga4_by_sku.get(sku) or {}

        # Truncate chunk at pagination nav if last card on page
        nav_pos = chunk.find("<nav")
        if nav_pos != -1:
            chunk = chunk[:nav_pos]

        # Product URL
        m_url = re.search(r'<a\s+href="(https://okhuysen\.nl/product/[^"]+)"', chunk)
        product_url = html_mod.unescape(m_url.group(1)).strip() if m_url else None

        # Image URL
        m_img = re.search(r'<img\s+src="([^"]+)"', chunk)
        image_url = html_mod.unescape(m_img.group(1)).strip() if m_img else None

        # Title (<h4> includes vintage, e.g. "2022 Les Charmes - Chinon rouge")
        m_h4 = re.search(r"<h4[^>]*>(.*?)</h4>", chunk, re.S)
        title = (
            re.sub(r"\s+", " ", html_mod.unescape(re.sub(r"<[^>]+>", "", m_h4.group(1)))).strip()
            if m_h4
            else (ga4.get("item_name") or "").strip()
        )
        if not title:
            continue

        # Domain / Producer link
        m_dom = re.search(r'<a[^>]+href="https://okhuysen\.nl/wijn\?domain[^"]*"[^>]*>(.*?)</a>', chunk, re.S)
        brand = (
            re.sub(r"\s+", " ", html_mod.unescape(re.sub(r"<[^>]+>", "", m_dom.group(1)))).strip()
            if m_dom
            else (ga4.get("item_brand") or "").strip()
        ) or None

        # Bottle size & unit label ("0.75l" in text-description, or non-standard
        # "1.5l"/"0.375l"/"0.5l"/"0.7l"/"3l" inside <div class="badge-wine-capacity">)
        desc_ps = [
            re.sub(r"\s+", " ", html_mod.unescape(re.sub(r"<[^>]+>", "", p))).strip()
            for p in re.findall(r'<p class="text-description"[^>]*>(.*?)</p>', chunk, re.S)
        ]
        size: str | None = None
        price_unit_desc: str | None = None
        for dp in desc_ps:
            if re.search(r"\b\d+(?:[.,]\d+)?\s*(?:ml|cl|l|liter)\b", dp, re.I):
                size = dp
            elif dp.lower().startswith("per "):
                price_unit_desc = dp
        if size is None:
            m_cap = re.search(
                r'class="badge-wine-capacity".*?<p[^>]*>(.*?)</p>',
                chunk,
                re.S,
            )
            if m_cap:
                cap_txt = re.sub(r"\s+", " ", html_mod.unescape(re.sub(r"<[^>]+>", "", m_cap.group(1)))).strip()
                if re.search(r"\b\d+(?:[.,]\d+)?\s*(?:ml|cl|l|liter)\b", cap_txt, re.I):
                    size = cap_txt

        # Status badges (Voorverkoop, Uitverkocht, Niet op voorraad, etc.)
        status_badges = [
            re.sub(r"\s+", " ", html_mod.unescape(re.sub(r"<[^>]+>", "", b))).strip()
            for b in re.findall(r'<span class="status-badge[^"]*"[^>]*>(.*?)</span>', chunk, re.S)
        ]
        status_badges = [b for b in status_badges if b]
        low_status = " ".join(status_badges).lower()
        in_stock = not any(k in low_status for k in ("uitverkocht", "niet op voorraad", "tijdelijk uitverkocht"))
        if not in_stock:
            availability = "OUT_OF_STOCK"
        elif "voorverkoop" in low_status or "intekening" in low_status:
            availability = "PRESALE"
        else:
            availability = "AVAILABLE"

        # Price parsing from HTML card
        m_num = re.search(r'<span class="price__numbers"[^>]*>\s*(\d+)\s*</span>', chunk)
        m_dec = re.search(r'<span class="price__decimals"[^>]*>\s*(\d+)\s*</span>', chunk)
        m_norm = re.search(r'<span class="price__normal"[^>]*>\s*([0-9.,]+)\s*</span>', chunk)

        price_eur: float | None = None
        if m_num:
            dec_s = m_dec.group(1) if m_dec else "00"
            price_eur = round(float(f"{m_num.group(1)}.{dec_s}"), 2)
        elif ga4.get("price"):
            price_eur = round(float(ga4["price"]), 2)

        if not price_eur or price_eur <= 0:
            continue

        regular_price = price_eur
        if m_norm:
            norm_val = round(float(m_norm.group(1).replace(",", ".")), 2)
            if norm_val > price_eur:
                regular_price = norm_val
        elif ga4.get("discount") and float(ga4["discount"]) > 0:
            cand_reg = round(price_eur + float(ga4["discount"]), 2)
            if cand_reg > price_eur:
                regular_price = cand_reg

        is_offer = regular_price > price_eur
        promo_price_eur = price_eur if is_offer else None
        price_was_eur = regular_price if is_offer else None
        discount_desc = None
        if is_offer:
            off_eur = round(regular_price - price_eur, 2)
            pct = round(100.0 * off_eur / regular_price)
            prefix = f"{status_badges[0]}: " if status_badges else ""
            discount_desc = f"{prefix}-{pct}% (€{off_eur:.2f} korting)"

        # Check if price_unit_desc indicates multi-bottle unit (e.g. "per 6 flessen" / "per doos van 6")
        unit_bottles = 1
        if price_unit_desc:
            m_b = re.search(r"per\s+(?:doos\s+van\s+)?(\d+)\s+flessen", price_unit_desc, re.I)
            if m_b:
                unit_bottles = int(m_b.group(1))

        vol_ml, is_multipack = parse_volume_ml(size, title)
        if unit_bottles > 1 and vol_ml:
            vol_ml = vol_ml * unit_bottles
            is_multipack = True
            size = f"{unit_bottles} x {size}" if size else f"{unit_bottles} flessen"
        elif price_unit_desc and ("pakket" in low_status or "proefdoos" in title.lower() or "wijnpakket" in title.lower()):
            is_multipack = True

        is_standard_75cl = bool(vol_ml is not None and 720 <= vol_ml <= 760 and not is_multipack)
        price_per_75cl = round(price_eur * 750.0 / vol_ml, 2) if vol_ml else None

        # Category & wine_type from CSS badge + GA4 item_category
        m_type = re.search(r"product-card__type--([a-z0-9_-]+)", chunk)
        type_css = m_type.group(1).lower() if m_type else ""
        ga4_cat = (ga4.get("item_category") or "").strip() or None
        subcats: list[str] = []
        if ga4_cat:
            subcats.append(ga4_cat)
        for sb in status_badges:
            if sb not in subcats:
                subcats.append(sb)
        category = f"Wijn / {ga4_cat}" if ga4_cat else "Wijn"

        is_af = detect_alcohol_free(title, subcats)
        wtype = infer_wine_type(category, subcats, title)
        if wtype == "other" and type_css in TYPE_CLASS_MAP:
            wtype = TYPE_CLASS_MAP[type_css]

        records.append(
            {
                "store": "okhuysen",
                "sku": sku,
                "title": title,
                "brand": brand,
                "category": category,
                "subcategories": subcats,
                "wine_type": wtype,
                "is_alcohol_free": is_af,
                "is_multipack": is_multipack,
                "size": size,
                "volume_ml": vol_ml,
                "is_standard_75cl": is_standard_75cl,
                "in_stock": in_stock,
                "availability": availability,
                "price_eur": price_eur,
                "regular_price_eur": regular_price,
                "promo_price_eur": promo_price_eur,
                "price_was_eur": price_was_eur,
                "price_per_75cl_eur": price_per_75cl,
                "is_offer": is_offer,
                "is_multibuy": False,
                "min_qualifying_qty": 1,
                "multibuy_desc": None,
                "multibuy_effective_unit_eur": None,
                "discount_desc": discount_desc,
                "bonus_start_date": None,
                "bonus_end_date": None,
                "bonus_period_desc": None,
                "upcoming_bonus": None,
                "ean": None,
                "abv": None,
                "origin": None,
                "image_url": image_url,
                "product_url": product_url,
                "_raw": {
                    "sku": sku,
                    "type_css": type_css,
                    "price_unit_desc": price_unit_desc,
                    "status_badges": status_badges,
                    "ga4": ga4,
                },
            }
        )

    return records, max_pages


def fetch_okhuysen_wines(max_workers: int = 6) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    p1_html = _fetch_html(f"{OKHUYSEN_WIJN_URL}?page=1")
    p1_records, total_pages = parse_okhuysen_page(p1_html)

    records_by_sku: dict[str, dict[str, Any]] = {r["sku"]: r for r in p1_records}

    if total_pages > 1:
        def fetch_one(page_num: int) -> list[dict[str, Any]]:
            h = _fetch_html(f"{OKHUYSEN_WIJN_URL}?page={page_num}")
            recs, _ = parse_okhuysen_page(h)
            return recs

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
            for batch in ex.map(fetch_one, range(2, total_pages + 1)):
                for r in batch:
                    records_by_sku[r["sku"]] = r

    records = [records_by_sku[k] for k in sorted(records_by_sku)]
    meta = {
        "base_url": OKHUYSEN_WIJN_URL,
        "pages_fetched": total_pages,
    }
    return records, meta


def main() -> None:
    p = argparse.ArgumentParser(description="Sync Okhuysen Dutch wine catalogue & promos")
    p.add_argument("--db", default=DEFAULT_STORES_DB, help="SQLite DB path (empty to skip DB write)")
    p.add_argument("--json-out", help="Optional path to write clean normalized JSON")
    p.add_argument("--workers", type=int, default=6, help="Concurrent page fetches (default: 6)")
    args = p.parse_args()

    conn = connect_store_db(args.db) if args.db else None
    run_id = start_sync_run(conn, "okhuysen") if conn else None
    try:
        records, meta = fetch_okhuysen_wines(max_workers=args.workers)
        obs_added = 0
        if conn and run_id is not None:
            obs_added = save_store_snapshot(conn, run_id=run_id, store="okhuysen", records=records)
            finish_sync_run(conn, run_id, "ok", len(records), obs_added, meta=meta)

        summary = summarize_records("okhuysen", records)
        summary["observations_added"] = obs_added
        summary["meta"] = meta

        if args.json_out:
            atomic_write_json(
                Path(args.json_out),
                {
                    "summary": summary,
                    "wines": strip_private_fields(records),
                },
            )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    except Exception as e:
        if conn and run_id is not None:
            finish_sync_run(conn, run_id, "error", 0, 0, error=str(e))
        print(f"ERROR: {e}", file=sys.stderr)
        raise
    finally:
        if conn:
            conn.close()


if __name__ == "__main__":
    main()
