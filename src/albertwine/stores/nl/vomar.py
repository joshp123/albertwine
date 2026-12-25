"""Vomar Voordeelmarkt (vomar.nl) wine catalogue collector.

Fetches Vomar's SSR category page /producten/bier-wijn-sterke-drank/wijnen-port-sherry-s
which renders the full wine, port, sherry, and vermouth assortment in one request.
Filters out non-wine ready-to-drink spirit mixes/cocktails (e.g. Bacardi & Cola,
Jack Daniel's & Cola, Breezer, Stelz, Aperol, Limoncello).

Prices include BTW (21% Dutch retail).
"""

from __future__ import annotations

import gzip
import html as html_mod
import re
import urllib.request
from typing import Any

from albertwine.stores.common import (
    USER_AGENT,
    detect_alcohol_free,
    infer_wine_type,
    parse_volume_ml,
)


VOMAR_BASE = "https://www.vomar.nl"
VOMAR_WIJN_URL = f"{VOMAR_BASE}/producten/bier-wijn-sterke-drank/wijnen-port-sherry-s"

# Non-wine spirit premixes/liqueurs/hard seltzers Vomar groups into the same aisle
NON_WINE_PATTERNS = (
    r"\bbacardi\b",
    r"\bjack daniel",
    r"\bgordon'?s\b",
    r"\bsmirnoff\b",
    r"\bmalibu\b",
    r"\bflugel\b",
    r"\bflügel\b",
    r"\bbreezer\b",
    r"\bstelz\b",
    r"\bsonnema\b",
    r"\bberenburg\b",
    r"\baperol\b",
    r"\bcampari\b",
    r"\blimoncello",
    r"\bamaretto\b",
    r"\bwhiskey cocktail\b",
    r"\bwhisky\b",
    r"\bgin\b",
    r"\bvodka\b",
    r"\brum\b",
    r"\bsir james\b",
    r"\bcocktail\b",
    r"\bpornstar\b",
    r"\bmojito\b",
    r"\bpiña colada\b",
    r"\bpina colada\b",
    r"\bpasoa\b",
    r"\bpassoa\b",
    r"\bsafari\b",
    r"\bpisang\b",
    r"\bstrohrum\b",
    r"\bhard seltzer\b",
    r"\bcrodino\b",
    r"\badvocaat\b",
    r"\bde kuyper\b",
    r"\bsex on the beach\b",
    r"\bpassionfruit martini\b",
)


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


def is_non_wine_item(title: str) -> bool:
    low = title.lower()
    return any(re.search(pat, low) for pat in NON_WINE_PATTERNS)


def fetch_vomar_wines() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    page_html = _fetch_html(VOMAR_WIJN_URL)
    cards = re.findall(r'<div class="col-md-4 product"[^>]*>(.*?)</a></div>', page_html, re.S)

    records_by_sku: dict[str, dict[str, Any]] = {}
    skipped_non_wine = 0

    for card in cards:
        m_href = re.search(r'<a\s+href="(/producten/[^"]+)"', card)
        if not m_href:
            continue
        rel_url = html_mod.unescape(m_href.group(1)).strip()
        sku = rel_url.rstrip("/").rsplit("/", 1)[-1]
        product_url = VOMAR_BASE + rel_url

        m_title = re.search(r'<p class="description"[^>]*>(.*?)</p>', card, re.S)
        if not m_title:
            continue
        title = re.sub(r"\s+", " ", html_mod.unescape(re.sub(r"<[^>]+>", "", m_title.group(1)))).strip()
        if not title:
            continue

        if is_non_wine_item(title):
            skipped_non_wine += 1
            continue

        m_size = re.search(r"</p>\s*<span[^>]*>(.*?)</span>", card, re.S)
        size = (
            re.sub(r"\s+", " ", html_mod.unescape(re.sub(r"<[^>]+>", "", m_size.group(1)))).strip()
            if m_size
            else None
        ) or None

        m_large = re.search(r'<span class="large"[^>]*>(.*?)</span>', card, re.S)
        m_small = re.search(r'<span class="small"[^>]*>(.*?)</span>', card, re.S)
        if not m_large:
            continue
        large_digits = re.sub(r"[^0-9]", "", m_large.group(1))
        small_digits = re.sub(r"[^0-9]", "", m_small.group(1)) if m_small else "00"
        if not large_digits:
            continue
        price_eur = round(float(f"{large_digits}.{small_digits or '00'}"), 2)
        if price_eur <= 0:
            continue

        # Image URL
        m_img = re.search(r'<img[^>]+src="([^"]+)"[^>]*class="product-image"', card)
        if not m_img:
            m_img = re.search(r'<img[^>]+class="product-image"[^>]*src="([^"]+)"', card)
        image_url = html_mod.unescape(m_img.group(1)).strip() if m_img else None

        # Labels (e.g. BIO, NIX18)
        subcats: list[str] = []
        m_labels = re.search(r'<div class="labels"[^>]*>(.*?)</div>', card, re.S)
        if m_labels:
            for alt in re.findall(r'alt="([^"]+)"', m_labels.group(1)):
                al = html_mod.unescape(alt).strip()
                if al and al not in subcats:
                    subcats.append(al)

        vol_ml, is_multipack = parse_volume_ml(size, title)
        is_standard_75cl = bool(vol_ml is not None and 700 <= vol_ml <= 760 and not is_multipack)
        price_per_75cl = round(price_eur * 750.0 / vol_ml, 2) if vol_ml else None
        is_af = detect_alcohol_free(title, subcats)
        wtype = infer_wine_type("Wijn", subcats, title)

        records_by_sku[sku] = {
            "store": "vomar",
            "sku": sku,
            "title": title,
            "brand": None,
            "category": "Wijnen, port & sherry's",
            "subcategories": subcats,
            "wine_type": wtype,
            "is_alcohol_free": is_af,
            "is_multipack": is_multipack,
            "size": size,
            "volume_ml": vol_ml,
            "is_standard_75cl": is_standard_75cl,
            "in_stock": True,
            "availability": "AVAILABLE",
            "price_eur": price_eur,
            "regular_price_eur": price_eur,
            "promo_price_eur": None,
            "price_was_eur": None,
            "price_per_75cl_eur": price_per_75cl,
            "is_offer": False,
            "is_multibuy": False,
            "min_qualifying_qty": 1,
            "multibuy_desc": None,
            "multibuy_effective_unit_eur": None,
            "discount_desc": None,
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
                "title": title,
                "size": size,
                "labels": subcats,
            },
        }

    records = [records_by_sku[k] for k in sorted(records_by_sku)]
    meta = {
        "source_url": VOMAR_WIJN_URL,
        "total_cards_on_page": len(cards),
        "skipped_non_wine": skipped_non_wine,
    }
    return records, meta
