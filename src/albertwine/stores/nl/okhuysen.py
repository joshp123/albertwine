"""Okhuysen (okhuysen.nl) wine catalogue & promo collector.

Paginates Okhuysen's public SSR catalogue (/wijn?page=1..N, ~60 wines/page).
Extracts structured product cards (SKU, title with vintage, producer/domain,
bottle volume, colour badge, regular vs discounted price incl. BTW, status
badges such as Voorverkoop / Uitverkocht, image URL, product URL) and enriches
category/brand from the page's GA4 item payload.
"""

from __future__ import annotations

import concurrent.futures
import html as html_mod
import json
import re
from typing import Any

from albertwine.stores.common import (
    detect_alcohol_free,
    http_request,
    infer_wine_type,
    parse_volume_ml,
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
                "wine_type": wtype,
                "is_alcohol_free": is_af,
                "is_multipack": is_multipack,
                "size": size,
                "volume_ml": vol_ml,
                "in_stock": in_stock,
                "price_eur": price_eur,
                "regular_price_eur": regular_price,
                "price_was_eur": price_was_eur,
                "is_offer": is_offer,
                "is_multibuy": False,
                "min_qualifying_qty": 1,
                "discount_desc": discount_desc,
                "image_url": image_url,
                "product_url": product_url,
            }
        )

    return records, max_pages


def fetch_okhuysen_wines() -> list[dict[str, Any]]:
    p1_html = http_request(f"{OKHUYSEN_WIJN_URL}?page=1").decode("utf-8", errors="replace")
    p1_records, total_pages = parse_okhuysen_page(p1_html)

    records_by_sku: dict[str, dict[str, Any]] = {r["sku"]: r for r in p1_records}

    if total_pages > 1:
        def fetch_one(page_num: int) -> list[dict[str, Any]]:
            h = http_request(f"{OKHUYSEN_WIJN_URL}?page={page_num}").decode("utf-8", errors="replace")
            recs, _ = parse_okhuysen_page(h)
            return recs

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            for batch in ex.map(fetch_one, range(2, total_pages + 1)):
                for r in batch:
                    records_by_sku[r["sku"]] = r

    return [records_by_sku[k] for k in sorted(records_by_sku)]
