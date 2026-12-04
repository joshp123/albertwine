#!/usr/bin/env python3
"""Unified multi-store Dutch beer catalogue & promo collector.

Collects active beer & cider catalogues from:
  - dirk          (Dirk van den Broek GraphQL webGroup 49 + dept 5 offers)
  - jumbo         (Jumbo GraphQL bier-en-wijn/bier/)
  - picnic        (Picnic Storefront API L2 beer categories 33897..33900)
  - lidl          (Lidl NL JSON search API category 10096268)
  - aldi          (Aldi NL Next.js Algolia state for categoryIDs:bier)
  - beerrepublic  (BeerRepublic public Shopify JSON + cached product ABV/volume)
  - drankdozijn   (Drankdozijn Nuxt SSR /groep/bier pages)

Persists current snapshots and strictly append-only price/promo observations into
a dedicated WAL SQLite database (`beer_stores.sqlite`) so beer syncs never collide
with `albertwine`'s `stores.sqlite`.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from albertwine.stores.common import (  # noqa: E402
    amsterdam_today,
    atomic_write_json,
    detect_alcohol_free,
    http_request,
    parse_dutch_day_month,
    parse_iso_date,
    parse_multibuy_mechanic,
    utcnow,
)
from albertwine.stores.nl.dirk import (  # noqa: E402
    PRODUCT_ASSORTMENT_FIELDS as DIRK_PRODUCT_FIELDS,
    SECTION_OFFER_FIELDS as DIRK_SECTION_OFFER_FIELDS,
    build_dirk_image_url,
    dirk_graphql,
    discover_dirk_config,
    effective_offer_dates as dirk_effective_dates,
    extract_offer_sign as dirk_extract_offer_sign,
    index_upcoming_section_offers as dirk_index_upcoming_offers,
    next_dirk_week_date,
    select_product_offer as dirk_select_product_offer,
)
from albertwine.stores.nl.jumbo import (  # noqa: E402
    JUMBO_WEB_BASE,
    crawl_category as jumbo_crawl_category,
    extract_promo_info as jumbo_extract_promo,
)
from albertwine.stores.nl.hanos import (  # noqa: E402
    build_hanos_product_url,
    ex_to_incl_btw as hanos_ex_to_incl_btw,
    extract_hanos_brand,
    extract_hanos_image,
    extract_hanos_pricing,
    fetch_algolia_filter as hanos_fetch_algolia_filter,
    fetch_all_prices as hanos_fetch_all_prices,
)
from albertwine.stores.nl.picnic import (  # noqa: E402
    api_get as picnic_api_get,
    extract_cards as picnic_extract_cards,
    load_token as picnic_load_token,
    parse_card as picnic_parse_card,
)

DEFAULT_BEER_DB = os.environ.get(
    "BEER_STORES_DB", str(Path(os.environ.get("ALBERTWINE_DATA", "data")) / ".cache" / "beer_stores.sqlite")
)

ALL_STORES = ("dirk", "jumbo", "picnic", "lidl", "aldi", "hanos", "beerrepublic", "drankdozijn")

HANOS_BEER_FACETS: list[tuple[str, str]] = [
    ("Alcoholvrij & -arm", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Alcoholvrij en -arm bier|001011001001"),
    ("Cider", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Ciders|001011001006"),
    ("Overige bieren", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Overige bieren|001011001005"),
    ("Pils", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Pils|001011001003"),
    ("Radler", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Radler|001011001002"),
    ("Amber", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Speciaalbier|001011001004 > Amber bier|001011001004001"),
    ("Blond", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Speciaalbier|001011001004 > Blond bier|001011001004002"),
    ("Bokbier", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Speciaalbier|001011001004 > Bokbier|001011001004003"),
    ("Bruin", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Speciaalbier|001011001004 > Bruin bier|001011001004004"),
    ("Dubbel", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Speciaalbier|001011001004 > Dubbel bier|001011001004005"),
    ("IPA", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Speciaalbier|001011001004 > IPA bier|001011001004007"),
    ("Kriek & fruit", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Speciaalbier|001011001004 > Kriek bier en fruit bier|001011001004008"),
    ("Lambiek & Geuze", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Speciaalbier|001011001004 > Lambiek bier en Geuze bier|001011001004009"),
    ("Pale Ale", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Speciaalbier|001011001004 > Pale Ale|001011001004010"),
    ("Porter", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Speciaalbier|001011001004 > Porter bier|001011001004011"),
    ("Quadrupel", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Speciaalbier|001011001004 > Quadrupel bier|001011001004012"),
    ("Saison", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Speciaalbier|001011001004 > Saison bier|001011001004013"),
    ("Stout", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Speciaalbier|001011001004 > Stout bier|001011001004014"),
    ("Trappist", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Speciaalbier|001011001004 > Trappistenbier|001011001004015"),
    ("Tripel", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Speciaalbier|001011001004 > Tripel bier|001011001004016"),
    ("Weizen", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Speciaalbier|001011001004 > Weizenbier|001011001004017"),
    ("Witbier", "Assortiment|001 > Dranken|001011 > Bieren|001011001 > Speciaalbier|001011001004 > Witbier|001011001004018"),
]

DIRK_BIER_WEBGROUP_ID = 49
DIRK_BIER_SUBGROUPS: dict[int, str] = {
    261: "Alcoholvrij bier",
    263: "Pilsener",
    264: "Radler",
    265: "Zwaar",
    266: "Blond",
    267: "Dubbel",
    268: "Tripel",
    269: "Amber",
    270: "Weizen/wit",
    271: "Mexicaans",
    272: "Cider/fruitbier",
    273: "Seizoensbier",
    274: "IPA",
    275: "Overig speciaalbier",
}

PICNIC_BEER_CATEGORIES: list[tuple[str, str, str]] = [
    ("pils", "33897", "Pilsener"),
    ("speciaal", "33898", "Speciaalbier"),
    ("radler_mix", "33899", "Radler, cider & mix"),
    ("non_alcoholic", "33900", "Alcoholvrij bier"),
]

BEER_SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 60000;

CREATE TABLE IF NOT EXISTS beer_sync_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    store TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    items_seen INTEGER NOT NULL DEFAULT 0,
    observations_added INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT,
    error TEXT
);

CREATE TABLE IF NOT EXISTS beer_store_products (
    store TEXT NOT NULL,
    sku TEXT NOT NULL,
    title TEXT NOT NULL,
    brand TEXT,
    category TEXT,
    subcategories_json TEXT,
    style_hint TEXT,
    is_alcohol_free INTEGER NOT NULL DEFAULT 0,
    pack_count INTEGER NOT NULL DEFAULT 1,
    unit_ml INTEGER,
    volume_l REAL,
    size TEXT,
    abv REAL,
    in_stock INTEGER NOT NULL DEFAULT 1,
    availability TEXT,
    price_eur REAL NOT NULL,
    regular_price_eur REAL NOT NULL,
    promo_price_eur REAL,
    price_was_eur REAL,
    eur_per_litre REAL,
    is_offer INTEGER NOT NULL DEFAULT 0,
    is_online_only INTEGER NOT NULL DEFAULT 0,
    is_multibuy INTEGER NOT NULL DEFAULT 0,
    min_qualifying_qty INTEGER NOT NULL DEFAULT 1,
    multibuy_desc TEXT,
    multibuy_effective_unit_eur REAL,
    discount_desc TEXT,
    bonus_start_date TEXT,
    bonus_end_date TEXT,
    upcoming_bonus_json TEXT,
    ean TEXT,
    image_url TEXT,
    product_url TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    raw_json TEXT,
    PRIMARY KEY (store, sku)
);

CREATE INDEX IF NOT EXISTS idx_bsp_store_active ON beer_store_products(store, active, in_stock);

CREATE TABLE IF NOT EXISTS beer_price_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER REFERENCES beer_sync_runs(id),
    store TEXT NOT NULL,
    sku TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    in_stock INTEGER NOT NULL DEFAULT 1,
    price_eur REAL NOT NULL,
    regular_price_eur REAL NOT NULL,
    promo_price_eur REAL,
    is_offer INTEGER NOT NULL DEFAULT 0,
    is_multibuy INTEGER NOT NULL DEFAULT 0,
    min_qualifying_qty INTEGER NOT NULL DEFAULT 1,
    multibuy_desc TEXT,
    multibuy_effective_unit_eur REAL,
    discount_desc TEXT,
    bonus_start_date TEXT,
    bonus_end_date TEXT,
    upcoming_bonus_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_bpo_store_sku_time
    ON beer_price_observations(store, sku, id DESC);
"""


def connect_beer_db(db_path: str) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=60.0)
    conn.row_factory = sqlite3.Row
    conn.executescript(BEER_SCHEMA_SQL)
    return conn


def _unit_to_ml(val: float, unit: str) -> int:
    mult = 1.0 if unit == "ml" else (10.0 if unit == "cl" else 1000.0)
    return int(round(val * mult))


def parse_beer_pack(size: str | None, title: str | None = None) -> tuple[int, int | None, float | None]:
    """Return (pack_count, unit_ml, total_volume_l) for Dutch & craft beer packaging.

    Explicit multipack patterns (3-factor like '4 x 6 x 330 ml' then 2-factor
    like '6x355ml') are checked across BOTH size and title before falling back
    to single volumes, so a unit-size field like '355 ml' cannot shadow a
    multipack count in the product title.
    """
    candidates = [raw.lower().replace(",", ".").strip() for raw in (size, title) if raw]
    if not candidates:
        return 1, None, None

    # Pass 1: 3-factor multipack ("4 x 6 x 330 ml", "6X4X33CL", "8x3x33cl")
    for s in candidates:
        m3 = re.search(r"\b(\d+)\s*[x×]\s*(\d+)\s*[x×]\s*([0-9]+(?:\.[0-9]+)?)\s*(ml|cl|l|liter)\b", s)
        if m3:
            c1, c2 = int(m3.group(1)), int(m3.group(2))
            unit_ml = _unit_to_ml(float(m3.group(3)), m3.group(4))
            cnt = c1 * c2
            if 1 <= cnt <= 96 and unit_ml > 0:
                return cnt, unit_ml, round(cnt * unit_ml / 1000.0, 4)

    # Pass 2: 2-factor multipack ("24 x 300 ml", "6x33cl", "12 x 0.25 l", "4x440ml")
    for s in candidates:
        m_pack = re.search(r"\b(\d+)\s*[x×]\s*([0-9]+(?:\.[0-9]+)?)\s*(ml|cl|l|liter)\b", s)
        if m_pack:
            cnt = int(m_pack.group(1))
            unit_ml = _unit_to_ml(float(m_pack.group(2)), m_pack.group(3))
            if 1 <= cnt <= 96 and unit_ml > 0:
                return cnt, unit_ml, round(cnt * unit_ml / 1000.0, 4)

    # Pass 3: Single volume across size/title (guard against sub-150ml subtitle typos like '75 ml' vs '750 ml')
    combined = " ".join(candidates)
    best_single: int | None = None
    for s in candidates:
        m_single = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(ml|cl|l|liter)\b", s)
        if not m_single:
            continue
        ml = _unit_to_ml(float(m_single.group(1)), m_single.group(2))
        if ml <= 0:
            continue
        if best_single is None:
            best_single = ml
            if ml >= 150:
                break
        elif best_single < 150 and ml >= 150:
            best_single = ml
            break

    if best_single is not None:
        # Check if title/size specifies pack count like "6-pack", "sixpack", or "4 pack"
        m_cnt = re.search(r"\b(\d+)\s*[-]?\s*(?:pack|stuks|flesjes|blikken|flessen)\b", combined)
        word_cnt = 6 if "sixpack" in combined else (4 if "fourpack" in combined else (12 if "twelvepack" in combined else 0))
        cnt = int(m_cnt.group(1)) if m_cnt else word_cnt
        if 2 <= cnt <= 36:
            if best_single <= 750:
                return cnt, best_single, round(cnt * best_single / 1000.0, 4)
            cand_uml = int(round(best_single / cnt))
            if 200 <= cand_uml <= 660 and abs(cand_uml * cnt - best_single) <= max(20, cnt * 2):
                return cnt, cand_uml, round(cnt * cand_uml / 1000.0, 4)
        return 1, best_single, round(best_single / 1000.0, 4)

    return 1, None, None


def extract_abv_from_text(*texts: str | None) -> float | None:
    for t in texts:
        if not t:
            continue
        m = re.search(r"\b(\d{1,2}(?:[.,]\d)?)\s*%", t)
        if m:
            val = float(m.group(1).replace(",", "."))
            if 0.0 <= val <= 20.0:
                return val
    return None


def make_pack_label(pack_count: int, unit_ml: int | None, raw_size: str | None) -> str:
    if pack_count > 1 and unit_ml:
        return f"{pack_count} × {unit_ml} ml"
    if unit_ml:
        return f"{unit_ml} ml" if unit_ml < 2000 else f"{unit_ml / 1000:.1f} L"
    return (raw_size or "").strip()


def is_non_beer_noise(title: str, category: str = "") -> bool:
    tl = (title or "").lower()
    cl = (category or "").lower()
    if any(k in tl for k in ("bierglas", "glas ", "glazen", "cadeaupakket", "bierpakket", "proefpakket", "giftpack", "giftbox", "tasting box", "adventskalender", "opener", "flesopener", "t-shirt", "hoodie", "pet ", "koeltas", "kratkrat", "statiegeld", "brewery pack", "mystery box", "sampler", "bundle", "mixpack", "mix pack")):
        return True
    if any(k in tl for k in ("chardonnay", "prosecco", "merlot", "cabernet", "sauvignon blanc", "pinot grigio", "rosé wijn", "rode wijn", "witte wijn", "advocaat", "amaretto", "bailey")):
        return True
    if "pack" in cl and "case" in cl:
        return True
    return False


# ---- 1. Dirk van den Broek --------------------------------------------------

def fetch_dirk_beers(store_id: int | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    gateway, api_key, default_store_id = discover_dirk_config()
    sid = store_id if store_id is not None else default_store_id
    today_nl = amsterdam_today()
    next_week_iso = next_dirk_week_date(today_nl)

    parts = [
        f"bier: listWebGroupProducts(webGroupId: {DIRK_BIER_WEBGROUP_ID}) {{ productAssortment(storeId: {sid}) {{ {DIRK_PRODUCT_FIELDS} }} }}"
    ]
    for wsg_id in DIRK_BIER_SUBGROUPS:
        parts.append(
            f"wsg_{wsg_id}: listWebSubGroupProducts(webSubGroupId: {wsg_id}) {{ productAssortment(storeId: {sid}) {{ productId }} }}"
        )
    parts.append(f'next_offers: offersBySection(date: "{next_week_iso}") {{ {DIRK_SECTION_OFFER_FIELDS} }}')
    data = dirk_graphql(gateway, api_key, "{\n" + "\n".join(parts) + "\n}")

    subgroups_by_pid: dict[int, list[str]] = {}
    for wsg_id, label in DIRK_BIER_SUBGROUPS.items():
        for item in (data.get(f"wsg_{wsg_id}") or {}).get("productAssortment") or []:
            if item and item.get("productId") is not None:
                pid = int(item["productId"])
                lst = subgroups_by_pid.setdefault(pid, [])
                if label not in lst:
                    lst.append(label)

    products_by_pid: dict[int, dict[str, Any]] = {}
    for item in (data.get("bier") or {}).get("productAssortment") or []:
        if item and item.get("productId") is not None:
            products_by_pid[int(item["productId"])] = item

    upcoming_by_pid, upcoming_offers_count = dirk_index_upcoming_offers(
        data.get("next_offers"), today_nl
    )
    records: list[dict[str, Any]] = []
    for pid in sorted(products_by_pid):
        item = products_by_pid[pid]
        pi = item.get("productInformation") or {}
        title = (pi.get("headerText") or "").strip()
        if not title or is_non_beer_noise(title):
            continue
        brand = (pi.get("brand") or "").strip() or None
        packaging = (pi.get("packaging") or "").strip() or None
        subs = subgroups_by_pid.get(pid, [])
        category = f"Bier / {subs[0]}" if subs else "Bier"

        normal_price = float(item.get("normalPrice") or 0)
        raw_offer_price = float(item.get("offerPrice") or 0)
        if normal_price <= 0 and raw_offer_price <= 0:
            continue
        regular_price = round(normal_price if normal_price > 0 else raw_offer_price, 2)
        has_drop = raw_offer_price > 0 and raw_offer_price < regular_price

        po = dirk_select_product_offer(item, today_nl)
        sign = dirk_extract_offer_sign(po)
        start_d, end_d = dirk_effective_dates(po, item.get("startDate"), item.get("endDate"))
        is_future = bool(start_d and start_d > today_nl)
        is_expired = bool(end_d and end_d < today_nl)
        is_active = not is_future and not is_expired
        is_mb, min_qty, eff_unit = parse_multibuy_mechanic(sign, regular_price)

        price_eur = regular_price
        promo_price_eur = None
        price_was_eur = None
        is_offer = False
        multibuy_desc = None
        discount_desc = None
        bonus_start = None
        bonus_end = None
        upcoming = upcoming_by_pid.get(pid)

        if has_drop:
            if is_future:
                upcoming = {
                    "price_eur": round(raw_offer_price, 2),
                    "start_date": start_d,
                    "end_date": end_d,
                    "discount_desc": sign or "ACTIE",
                    "is_multibuy": is_mb,
                    "min_qualifying_qty": min_qty,
                    "multibuy_effective_unit_eur": eff_unit,
                }
            elif is_active:
                bonus_start = start_d
                bonus_end = end_d
                if is_mb:
                    multibuy_desc = sign
                    discount_desc = sign
                else:
                    price_eur = round(raw_offer_price, 2)
                    promo_price_eur = price_eur
                    price_was_eur = regular_price
                    is_offer = True
                    discount_desc = sign or "ACTIE"

        pc, uml, vol_l = parse_beer_pack(packaging, title)
        eur_per_l = round(price_eur / vol_l, 2) if (vol_l and vol_l > 0) else None
        slug = urllib.parse.quote(title.lower(), safe="")

        records.append(
            {
                "store": "dirk",
                "sku": str(pid),
                "title": title,
                "brand": brand,
                "category": category,
                "subcategories": subs,
                "style_hint": subs[0] if subs else None,
                "is_alcohol_free": detect_alcohol_free(title, subs),
                "pack_count": pc,
                "unit_ml": uml,
                "volume_l": vol_l,
                "size": make_pack_label(pc, uml, packaging),
                "abv": extract_abv_from_text(title, pi.get("subText")),
                "in_stock": True,
                "availability": "AVAILABLE",
                "price_eur": price_eur,
                "regular_price_eur": regular_price,
                "promo_price_eur": promo_price_eur,
                "price_was_eur": price_was_eur,
                "eur_per_litre": eur_per_l,
                "is_offer": is_offer,
                "is_online_only": False,
                "is_multibuy": bool(multibuy_desc),
                "min_qualifying_qty": min_qty if multibuy_desc else 1,
                "multibuy_desc": multibuy_desc,
                "multibuy_effective_unit_eur": eff_unit if multibuy_desc else None,
                "discount_desc": discount_desc,
                "bonus_start_date": bonus_start,
                "bonus_end_date": bonus_end,
                "upcoming_bonus": upcoming,
                "ean": None,
                "image_url": build_dirk_image_url(pi.get("image")),
                "product_url": f"https://www.dirk.nl/boodschappen/dranken-sap-koffie-thee/bier/{slug}/{pid}",
                "_raw": item,
            }
        )

    return records, {
        "store_id": sid,
        "count": len(records),
        "next_week_query_date": next_week_iso,
        "upcoming_offers_count": upcoming_offers_count,
    }


# ---- 2. Jumbo ---------------------------------------------------------------

def fetch_jumbo_beers(delay: float = 0.04) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    reported, prods = jumbo_crawl_category("bier-en-wijn/bier/", delay=delay)
    today_nl = amsterdam_today()
    records: list[dict[str, Any]] = []

    for p in prods:
        sku = str(p["sku"])
        title = (p.get("title") or "").strip()
        if not title or is_non_beer_noise(title):
            continue
        price_block = p.get("price") or {}
        if price_block.get("price") is None:
            continue
        regular_price = round(int(price_block["price"]) / 100.0, 2)
        if regular_price <= 0:
            continue

        promo = jumbo_extract_promo(p, regular_price, today_nl)
        price_eur = promo["price_eur"]
        size = (p.get("subtitle") or "").strip() or None
        pc, uml, vol_l = parse_beer_pack(size, title)
        eur_per_l = round(price_eur / vol_l, 2) if (vol_l and vol_l > 0) else None

        avail_block = p.get("availability") or {}
        avail_code = avail_block.get("availability") or ("AVAILABLE" if avail_block.get("isAvailable", True) else "UNAVAILABLE")
        in_stock = bool(avail_block.get("isAvailable", avail_code == "AVAILABLE"))

        link = p.get("link") or ""
        product_url = (JUMBO_WEB_BASE + link) if link.startswith("/") else (link or None)
        brand = (p.get("brand") or "").strip() or None

        records.append(
            {
                "store": "jumbo",
                "sku": sku,
                "title": title,
                "brand": brand,
                "category": "Bier en wijn / Bier",
                "subcategories": [],
                "style_hint": None,
                "is_alcohol_free": detect_alcohol_free(title, None),
                "pack_count": pc,
                "unit_ml": uml,
                "volume_l": vol_l,
                "size": make_pack_label(pc, uml, size),
                "abv": extract_abv_from_text(title),
                "in_stock": in_stock,
                "availability": avail_code,
                "price_eur": price_eur,
                "regular_price_eur": regular_price,
                "promo_price_eur": promo["promo_price_eur"],
                "price_was_eur": promo["price_was_eur"],
                "eur_per_litre": eur_per_l,
                "is_offer": promo["is_offer"],
                "is_online_only": False,
                "is_multibuy": promo["is_multibuy"],
                "min_qualifying_qty": promo["min_qualifying_qty"],
                "multibuy_desc": promo["multibuy_desc"],
                "multibuy_effective_unit_eur": promo["multibuy_effective_unit_eur"],
                "discount_desc": promo["discount_desc"],
                "bonus_start_date": promo["bonus_start_date"],
                "bonus_end_date": promo["bonus_end_date"],
                "upcoming_bonus": promo["upcoming_bonus"],
                "ean": None,
                "image_url": p.get("image"),
                "product_url": product_url,
                "_raw": p,
            }
        )

    return records, {"reported_total": reported, "count": len(records)}


# ---- 3. Picnic --------------------------------------------------------------

def fetch_picnic_beers(token: str, delay_s: float = 0.25) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    by_sku: dict[str, dict[str, Any]] = {}
    for hint, cat_id, label in PICNIC_BEER_CATEGORIES:
        tree = picnic_api_get(f"/pages/L2-category-page-root?category_id={cat_id}", token)
        for card in picnic_extract_cards(tree):
            item = picnic_parse_card(card, hint, label)
            if not item or is_non_beer_noise(item["title"]):
                continue
            sku = item["sku"]
            raw_unit = str((item.get("_raw") or {}).get("unit_quantity") or item.get("size") or "")
            pc, uml, vol_l = parse_beer_pack(raw_unit, item["title"])
            eur_per_l = round(item["price_eur"] / vol_l, 2) if (vol_l and vol_l > 0) else None
            is_af = (hint == "non_alcoholic") or detect_alcohol_free(item["title"], [label])

            if sku in by_sku:
                if is_af:
                    by_sku[sku]["is_alcohol_free"] = True
                if label not in by_sku[sku]["subcategories"]:
                    by_sku[sku]["subcategories"].append(label)
                continue

            by_sku[sku] = {
                "store": "picnic",
                "sku": sku,
                "title": item["title"],
                "brand": item.get("brand"),
                "category": f"Bier / {label}",
                "subcategories": [label],
                "style_hint": label,
                "is_alcohol_free": is_af,
                "pack_count": pc,
                "unit_ml": uml,
                "volume_l": vol_l,
                "size": make_pack_label(pc, uml, raw_unit),
                "abv": extract_abv_from_text(item["title"]),
                "in_stock": True,
                "availability": "app_only",
                "price_eur": item["price_eur"],
                "regular_price_eur": item["regular_price_eur"],
                "promo_price_eur": item.get("promo_price_eur"),
                "price_was_eur": item.get("price_was_eur"),
                "eur_per_litre": eur_per_l,
                "is_offer": bool(item.get("is_offer")),
                "is_online_only": True,
                "is_multibuy": bool(item.get("is_multibuy")),
                "min_qualifying_qty": int(item.get("min_qualifying_qty") or 1),
                "multibuy_desc": item.get("multibuy_desc"),
                "multibuy_effective_unit_eur": item.get("multibuy_effective_unit_eur"),
                "discount_desc": item.get("discount_desc"),
                "bonus_start_date": None,
                "bonus_end_date": None,
                "upcoming_bonus": None,
                "ean": None,
                "image_url": item.get("image_url"),
                "product_url": item.get("product_url"),
                "_raw": item.get("_raw"),
            }
        if delay_s > 0:
            time.sleep(delay_s)

    records = sorted(by_sku.values(), key=lambda r: (r["title"].lower(), r["sku"]))
    return records, {"count": len(records)}


# ---- 4. Lidl NL -------------------------------------------------------------

def fetch_lidl_beers() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    raw = http_request(
        "https://www.lidl.nl/q/api/search?assortment=NL&locale=nl_NL&version=v2.0.0&category.id=10096268&offset=0&fetchsize=120",
        headers={"Accept": "application/mindshift.search+json;version=2"},
    )
    payload = json.loads(raw.decode("utf-8"))
    records: list[dict[str, Any]] = []
    for it in payload.get("items") or []:
        gb = (it.get("gridbox") or {}).get("data") or {}
        title = (gb.get("fullTitle") or gb.get("title") or "").strip()
        if not title or is_non_beer_noise(title):
            continue
        pblock = gb.get("price") or {}
        price_val = pblock.get("price")
        if price_val is None or float(price_val) <= 0:
            continue
        price_eur = round(float(price_val), 2)
        old_val = pblock.get("oldPrice")
        old_eur = round(float(old_val), 2) if (old_val and float(old_val) > price_eur) else None
        regular_eur = old_eur or price_eur
        is_offer = old_eur is not None

        pkg_text = ((pblock.get("packaging") or {}).get("text") or "").strip()
        pc, uml, vol_l = parse_beer_pack(pkg_text, title)
        eur_per_l = round(price_eur / vol_l, 2) if (vol_l and vol_l > 0) else None

        brand_obj = gb.get("brand") or {}
        brand = (brand_obj.get("name") if isinstance(brand_obj, dict) else brand_obj) or None
        imgs = gb.get("imageList") or []
        img = imgs[0] if imgs else gb.get("image")
        canon = gb.get("canonicalUrl") or gb.get("canonicalPath") or ""
        product_url = ("https://www.lidl.nl" + canon) if canon.startswith("/") else (canon or None)
        sku = str(gb.get("productId") or gb.get("erpNumber") or canon.rsplit("/", 1)[-1])

        records.append(
            {
                "store": "lidl",
                "sku": sku,
                "title": title,
                "brand": brand,
                "category": "Bier",
                "subcategories": [],
                "style_hint": None,
                "is_alcohol_free": detect_alcohol_free(title, None),
                "pack_count": pc,
                "unit_ml": uml,
                "volume_l": vol_l,
                "size": make_pack_label(pc, uml, pkg_text),
                "abv": extract_abv_from_text(title),
                "in_stock": True,
                "availability": "AVAILABLE",
                "price_eur": price_eur,
                "regular_price_eur": regular_eur,
                "promo_price_eur": price_eur if is_offer else None,
                "price_was_eur": old_eur,
                "eur_per_litre": eur_per_l,
                "is_offer": is_offer,
                "is_online_only": False,
                "is_multibuy": False,
                "min_qualifying_qty": 1,
                "multibuy_desc": None,
                "multibuy_effective_unit_eur": None,
                "discount_desc": (pblock.get("discount") or {}).get("discountText") if isinstance(pblock.get("discount"), dict) else None,
                "bonus_start_date": None,
                "bonus_end_date": None,
                "upcoming_bonus": None,
                "ean": None,
                "image_url": img,
                "product_url": product_url,
                "_raw": gb,
            }
        )
    return records, {"num_found": payload.get("numFound"), "count": len(records)}


# ---- 5. Aldi NL -------------------------------------------------------------

def fetch_aldi_beers() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    html = http_request("https://www.aldi.nl/producten/bier-en-likeuren/bier.html").decode("utf-8", "replace")
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        raise RuntimeError("Could not locate __NEXT_DATA__ on aldi.nl/producten/bier-en-likeuren/bier.html")
    nd = json.loads(m.group(1))
    ir = nd["props"]["pageProps"]["algoliaState"]["initialResults"]
    hits = next(iter(ir.values()))["results"][0]["hits"]

    records: list[dict[str, Any]] = []
    for h in hits:
        sku = str(h.get("objectID") or "").strip()
        name = (h.get("name") or "").strip()
        brand = (h.get("brandName") or "").strip() or None
        if not sku or not name:
            continue
        title = f"{brand} {name}".strip() if (brand and brand.lower() not in name.lower()) else name
        if is_non_beer_noise(title):
            continue
        cp = h.get("currentPrice") or {}
        pval = cp.get("priceValue")
        if pval is None or float(pval) <= 0:
            continue
        price_eur = round(float(pval), 2)
        was_val = cp.get("strikePriceValue") or cp.get("wasPriceValue")
        was_eur = round(float(was_val), 2) if (was_val and float(was_val) > price_eur) else None
        regular_eur = was_eur or price_eur
        is_offer = was_eur is not None

        unit = (h.get("salesUnit") or "").strip() or None
        pc, uml, vol_l = parse_beer_pack(unit, title)
        eur_per_l = round(price_eur / vol_l, 2) if (vol_l and vol_l > 0) else None

        img = None
        for a in h.get("assets") or []:
            if isinstance(a, dict) and a.get("type") == "primary" and a.get("url"):
                img = a["url"]
                break
        slug = h.get("productSlug") or ""
        product_url = f"https://www.aldi.nl/product/{slug}.html" if slug else "https://www.aldi.nl/producten/bier-en-likeuren/bier.html"

        records.append(
            {
                "store": "aldi",
                "sku": sku,
                "title": title,
                "brand": brand,
                "category": "Bier",
                "subcategories": h.get("categoryIDs") or [],
                "style_hint": None,
                "is_alcohol_free": detect_alcohol_free(title, None),
                "pack_count": pc,
                "unit_ml": uml,
                "volume_l": vol_l,
                "size": make_pack_label(pc, uml, unit),
                "abv": extract_abv_from_text(title, h.get("shortDescription")),
                "in_stock": bool(h.get("isAvailable", True)),
                "availability": "AVAILABLE" if h.get("isAvailable", True) else "UNAVAILABLE",
                "price_eur": price_eur,
                "regular_price_eur": regular_eur,
                "promo_price_eur": price_eur if is_offer else None,
                "price_was_eur": was_eur,
                "eur_per_litre": eur_per_l,
                "is_offer": is_offer,
                "is_online_only": False,
                "is_multibuy": False,
                "min_qualifying_qty": 1,
                "multibuy_desc": None,
                "multibuy_effective_unit_eur": None,
                "discount_desc": None,
                "bonus_start_date": None,
                "bonus_end_date": None,
                "upcoming_bonus": None,
                "ean": None,
                "image_url": img,
                "product_url": product_url,
                "_raw": h,
            }
        )
    return records, {"total_hits": len(hits), "priced_count": len(records)}


# ---- 6. BeerRepublic (NL Craft Specialist) ----------------------------------

_BR_META_RE = re.compile(
    r'class="product-meta__text rte"[^>]*>.*?(\d+(?:[.,]\d+)?)\s*%\s*\|\s*(\d+(?:[.,]\d+)?)\s*(ml|cl|l)\b',
    re.I | re.S,
)


def _fetch_br_meta(handle: str) -> tuple[float | None, int | None]:
    try:
        html = http_request(f"https://beerrepublic.eu/products/{handle}", timeout=12, max_retries=2).decode("utf-8", "replace")
        m = _BR_META_RE.search(html)
        if m:
            abv = float(m.group(1).replace(",", "."))
            val = float(m.group(2).replace(",", "."))
            unit = m.group(3).lower()
            ml = int(round(val * (1.0 if unit == "ml" else (10.0 if unit == "cl" else 1000.0))))
            return abv, ml
        # Fallback: look inside product-meta__text rte for ml/cl alone
        m2 = re.search(r'class="product-meta__text rte"[^>]*>(.*?)</div>', html, re.S)
        if m2:
            txt = re.sub(r"<[^>]+>", " ", m2.group(1))
            abv = extract_abv_from_text(txt)
            _, uml, _ = parse_beer_pack(txt)
            return abv, uml
    except Exception:
        pass
    return None, None


def fetch_beerrepublic_beers(
    cached_meta: dict[str, tuple[float | None, int | None]] | None = None,
    max_workers: int = 4,
    enrich_delay: float = 0.08,
    enrich_limit: int = 0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    cached = cached_meta or {}
    prods: list[dict[str, Any]] = []

    def _fetch_shopify_page(pg: int) -> list[dict[str, Any]]:
        raw = http_request(f"https://beerrepublic.eu/products.json?limit=250&page={pg}")
        return list(json.loads(raw.decode("utf-8")).get("products") or [])

    # Fetch Shopify pages in parallel batches of 6 until a short/empty page is seen
    batch_size = 6
    for start in range(1, 20, batch_size):
        pages = list(range(start, min(20, start + batch_size)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(pages)) as ex:
            results = list(ex.map(_fetch_shopify_page, pages))
        done = False
        for batch in results:
            if not batch:
                done = True
                break
            prods.extend(batch)
            if len(batch) < 250:
                done = True
                break
        if done:
            break

    candidates: list[dict[str, Any]] = []
    to_enrich: list[tuple[str, str]] = []

    for p in prods:
        sku = str(p["id"])
        ptype = (p.get("product_type") or "").strip()
        vendor = (p.get("vendor") or "").strip()
        raw_title = (p.get("title") or "").strip()
        if not raw_title or is_non_beer_noise(raw_title, ptype):
            continue
        if ptype.lower() in ("packs & cases", "merchandise", "glassware", "gift cards", "snacks", "other", "books", ""):
            continue
        variants = p.get("variants") or []
        if not variants:
            continue
        v = next((x for x in variants if x.get("available")), variants[0])
        if not v.get("available"):
            continue
        price_eur = round(float(v.get("price") or 0), 2)
        if price_eur <= 0:
            continue
        cmp_raw = v.get("compare_at_price")
        was_eur = round(float(cmp_raw), 2) if (cmp_raw and float(cmp_raw) > price_eur) else None
        regular_eur = was_eur or price_eur
        is_offer = was_eur is not None

        handle = p.get("handle") or ""
        tags = p.get("tags") or []
        title = f"{vendor} {raw_title}".strip() if (vendor and vendor.lower() not in raw_title.lower()) else raw_title
        img = (p.get("images") or [{}])[0].get("src")

        candidates.append(
            {
                "sku": sku,
                "handle": handle,
                "vendor": vendor or None,
                "raw_title": raw_title,
                "title": title,
                "ptype": ptype,
                "tags": tags,
                "price_eur": price_eur,
                "regular_eur": regular_eur,
                "was_eur": was_eur,
                "is_offer": is_offer,
                "image_url": img,
                "product_url": f"https://beerrepublic.eu/products/{handle}" if handle else "https://beerrepublic.eu/",
                "_raw": p,
            }
        )
        if sku not in cached:
            if handle:
                to_enrich.append((sku, handle))

    enriched: dict[str, tuple[float | None, int | None]] = dict(cached)
    if enrich_limit > 0:
        to_enrich = to_enrich[:enrich_limit]
    if to_enrich and enrich_delay >= 0:
        print(f"  [beerrepublic] politely fetching volume/ABV for {len(to_enrich)} uncached singles...", file=sys.stderr, flush=True)

        def _enrich_one(pair: tuple[str, str]) -> tuple[str, float | None, int | None]:
            sku, handle = pair
            if enrich_delay > 0:
                time.sleep(enrich_delay)
            abv, uml = _fetch_br_meta(handle)
            return sku, abv, uml

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(to_enrich)))) as ex:
            for sku, abv, uml in ex.map(_enrich_one, to_enrich):
                prev_abv, prev_uml = enriched.get(sku, (None, None))
                enriched[sku] = (abv if abv is not None else prev_abv, uml if uml is not None else prev_uml)

    records: list[dict[str, Any]] = []
    for c in candidates:
        sku = c["sku"]
        abv, uml = enriched.get(sku, (None, None))
        pc = 1
        if uml is None:
            pc, uml, vol_l = parse_beer_pack(c["raw_title"])
        else:
            vol_l = round(uml / 1000.0, 4)
        eur_per_l = round(c["price_eur"] / vol_l, 2) if (vol_l and vol_l > 0) else None
        is_af = (abv is not None and abv <= 0.55) or detect_alcohol_free(c["title"], [c["ptype"]])

        records.append(
            {
                "store": "beerrepublic",
                "sku": sku,
                "title": c["title"],
                "brand": c["vendor"],
                "category": f"BeerRepublic / {c['ptype']}",
                "subcategories": [c["ptype"]],
                "style_hint": c["ptype"],
                "is_alcohol_free": is_af,
                "pack_count": pc,
                "unit_ml": uml,
                "volume_l": vol_l,
                "size": make_pack_label(pc, uml, ""),
                "abv": abv,
                "in_stock": True,
                "availability": "AVAILABLE",
                "price_eur": c["price_eur"],
                "regular_price_eur": c["regular_eur"],
                "promo_price_eur": c["price_eur"] if c["is_offer"] else None,
                "price_was_eur": c["was_eur"],
                "eur_per_litre": eur_per_l,
                "is_offer": c["is_offer"],
                "is_online_only": True,
                "is_multibuy": False,
                "min_qualifying_qty": 1,
                "multibuy_desc": None,
                "multibuy_effective_unit_eur": None,
                "discount_desc": f"−{round((1 - c['price_eur']/c['was_eur'])*100)}%" if c["was_eur"] else None,
                "bonus_start_date": None,
                "bonus_end_date": None,
                "upcoming_bonus": None,
                "ean": None,
                "image_url": c["image_url"],
                "product_url": c["product_url"],
                "_raw": c["_raw"],
            }
        )

    with_vol = sum(1 for r in records if r["volume_l"])
    return records, {"total_shopify_products": len(prods), "in_stock_singles": len(records), "with_volume": with_vol, "newly_enriched": len(to_enrich)}


# ---- 6b. HANOS (Wholesale, 100% public Algolia + OCC prices incl. BTW) ------

def parse_hanos_beer_pack(hit: dict[str, Any]) -> tuple[int, int | None, float | None, bool]:
    """Return (pack_count, unit_ml, total_volume_l, is_horeca_keg)."""
    title = (hit.get("name") or "").strip()
    norm_title = re.sub(r"\bltr\b", "l", title, flags=re.I)
    pu = (hit.get("priceUnit") or "").strip().lower()
    cu = (hit.get("contentUnit") or "").strip().lower()
    num_raw = str(hit.get("numberContentUnits") or "").strip().replace(",", ".")
    try:
        num_units = float(num_raw) if num_raw else 0.0
    except ValueError:
        num_units = 0.0

    is_keg = any(k in f"{pu} {title.lower()}" for k in ("fust", "keg", "tapvat", "vaatje", "perfectdraft", "tankbier", "blade", "david", "keykeg"))

    # Case/crate/tray sold per N fles/blik/stuks/pak (e.g. "per krat 24 fles", "per tray 4 pak" + "SIXPACK 50CL")
    if cu in ("fles", "blik", "stuks", "pak"):
        cnt = max(1, int(round(num_units))) if num_units > 0 else 1
        t_pc, t_uml, t_vol = parse_beer_pack(None, norm_title)
        if cu == "pak":
            if t_uml:
                total_cnt = cnt * t_pc
                return total_cnt, t_uml, round(total_cnt * t_uml / 1000.0, 4), is_keg
            return cnt, None, None, is_keg
        if t_uml:
            if t_pc == 1:
                return cnt, t_uml, round(cnt * t_uml / 1000.0, 4), is_keg
            if t_pc == cnt or (t_pc > 1 and cnt == 1):
                return t_pc, t_uml, round(t_pc * t_uml / 1000.0, 4), is_keg
            if cnt > t_pc and cnt % t_pc == 0:
                return cnt, t_uml, round(cnt * t_uml / 1000.0, 4), is_keg
            return t_pc, t_uml, t_vol, is_keg
        return cnt, None, None, is_keg

    if cu in ("centiliter", "milliliter", "liter") and num_units > 0:
        mult = 10.0 if cu == "centiliter" else (1.0 if cu == "milliliter" else 1000.0)
        total_ml = int(round(num_units * mult))
        vol_l = round(total_ml / 1000.0, 4)
        if vol_l >= 4.0:
            is_keg = True
        return 1, total_ml, vol_l, is_keg

    norm_pu = pu.replace("centiliter", "cl").replace("milliliter", "ml").replace("liter", "l")
    pc, uml, vol_l = parse_beer_pack(norm_pu, norm_title)
    if vol_l and vol_l >= 4.0 and pc == 1:
        is_keg = True
    return pc, uml, vol_l, is_keg


def fetch_hanos_beers() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    hits_by_code: dict[str, dict[str, Any]] = {}
    hint_by_code: dict[str, str] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(HANOS_BEER_FACETS))) as ex:
        facet_results = list(
            ex.map(lambda lf: (lf[0], hanos_fetch_algolia_filter([f"allCategoryNamesAndCodes:{lf[1]}"])[1]), HANOS_BEER_FACETS)
        )
    for label, hits in facet_results:
        for h in hits:
            code = str(h.get("code") or "").strip()
            if code and code not in hits_by_code:
                hits_by_code[code] = h
                hint_by_code[code] = label

    all_codes = sorted(hits_by_code)
    prices_by_code = hanos_fetch_all_prices(all_codes, batch_size=50, workers=10, delay=0.0)
    today_nl = amsterdam_today()
    records: list[dict[str, Any]] = []
    skipped_keg = 0
    skipped_no_price = 0

    for code in all_codes:
        hit = hits_by_code[code]
        title = (hit.get("name") or "").strip()
        if not title or is_non_beer_noise(title):
            continue
        pc, uml, vol_l, is_keg = parse_hanos_beer_pack(hit)
        if is_keg:
            skipped_keg += 1
            continue
        price_item = prices_by_code.get(code)
        if not price_item:
            skipped_no_price += 1
            continue

        label = hint_by_code[code]
        abv = extract_abv_from_text(title)
        # Dutch VAT law: 9% BTW applies strictly to alcohol-free beer (<=0.5% ABV);
        # low-alcohol beers above 0.5% ABV in HANOS's "Alcoholvrij & -arm" facet are 21% BTW.
        is_af_title = detect_alcohol_free(title, None)
        is_af = (abv is not None and abv <= 0.5) or (abv is None and (label == "Alcoholvrij & -arm" or is_af_title))
        vat_rate = 0.09 if is_af else 0.21
        pricing = extract_hanos_pricing(price_item, vat_rate, today_nl)
        if not pricing:
            skipped_no_price += 1
            continue

        price_eur = pricing["price_eur"]
        eur_per_l = round(price_eur / vol_l, 2) if (vol_l and vol_l > 0) else None
        non_orderable = bool(price_item.get("nonOrderableProduct"))
        brand = extract_hanos_brand(hit)
        pu_clean = re.sub(r"^per\s+", "", (hit.get("priceUnit") or "").strip(), flags=re.I)

        records.append(
            {
                "store": "hanos",
                "sku": code,
                "title": title,
                "brand": brand,
                "category": f"HANOS / {label}",
                "subcategories": [label],
                "style_hint": label,
                "is_alcohol_free": is_af,
                "pack_count": pc,
                "unit_ml": uml,
                "volume_l": vol_l,
                "size": make_pack_label(pc, uml, pu_clean),
                "abv": abv,
                "in_stock": not non_orderable,
                "availability": "UNAVAILABLE" if non_orderable else "AVAILABLE",
                "price_eur": price_eur,
                "regular_price_eur": pricing["regular_price_eur"],
                "promo_price_eur": pricing["promo_price_eur"],
                "price_was_eur": pricing["price_was_eur"],
                "eur_per_litre": eur_per_l,
                "is_offer": pricing["is_offer"],
                "is_online_only": False,
                "is_multibuy": pricing["is_multibuy"],
                "min_qualifying_qty": pricing["min_qualifying_qty"],
                "multibuy_desc": pricing["multibuy_desc"],
                "multibuy_effective_unit_eur": pricing["multibuy_effective_unit_eur"],
                "discount_desc": pricing["discount_desc"],
                "bonus_start_date": pricing["bonus_start_date"],
                "bonus_end_date": pricing["bonus_end_date"],
                "upcoming_bonus": pricing["upcoming_bonus"],
                "ean": None,
                "image_url": extract_hanos_image(hit),
                "product_url": build_hanos_product_url(hit, code),
                "_raw": {"algolia": hit, "price": price_item, "vat_rate": vat_rate},
            }
        )

    return records, {
        "algolia_codes": len(all_codes),
        "prices_returned": len(prices_by_code),
        "count": len(records),
        "skipped_kegs": skipped_keg,
        "skipped_no_price": skipped_no_price,
    }


# ---- 7. Drankdozijn ---------------------------------------------------------

def _nuxt_resolve(arr: list[Any], idx: int, depth: int = 0) -> Any:
    if depth > 6 or not isinstance(idx, int) or idx < 0 or idx >= len(arr):
        return idx
    v = arr[idx]
    if isinstance(v, list):
        if len(v) == 2 and isinstance(v[0], str) and v[0] in ("ShallowReactive", "Reactive", "Ref"):
            return _nuxt_resolve(arr, v[1], depth + 1)
        return [_nuxt_resolve(arr, x, depth + 1) if isinstance(x, int) and 0 <= x < len(arr) else x for x in v[:40]]
    if isinstance(v, dict):
        return {k: (_nuxt_resolve(arr, val, depth + 1) if isinstance(val, int) and 0 <= val < len(arr) else val) for k, val in v.items()}
    return v


def fetch_drankdozijn_beers(max_pages: int = 20) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    by_sku: dict[str, dict[str, Any]] = {}
    pages_fetched = 0

    def _fetch_dd_page(pg: int) -> list[dict[str, Any]] | None:
        url = "https://drankdozijn.nl/groep/bier" if pg == 1 else f"https://drankdozijn.nl/groep/bier?pagina={pg}"
        html = http_request(url).decode("utf-8", "replace")
        m = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
        if not m:
            return None
        darr = json.loads(m.group(1))
        out: list[dict[str, Any]] = []
        for i, v in enumerate(darr):
            if not (isinstance(v, dict) and "alias" in v and "price" in v and "bottleVolume" in v):
                continue
            p = _nuxt_resolve(darr, i)
            if isinstance(p, dict):
                out.append(p)
        return out

    batch_size = 6
    for start in range(1, max_pages + 1, batch_size):
        pages = list(range(start, min(max_pages + 1, start + batch_size)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(pages)) as ex:
            batch_results = list(ex.map(_fetch_dd_page, pages))
        done = False
        for parsed_items in batch_results:
            if parsed_items is None:
                done = True
                break
            page_new = 0
            for p in parsed_items:
                sku = str(p.get("id") or "").strip()
                desc = (p.get("description") or "").strip()
                if not sku or not desc or sku in by_sku or is_non_beer_noise(desc):
                    continue
                page_new += 1
                reg = float(p.get("price") or 0)
                sale = float(p.get("salePrice") or 0)
                if reg <= 0 and sale <= 0:
                    continue
                regular_eur = round(reg if reg > 0 else sale, 2)
                has_sale = 0 < sale < regular_eur
                price_eur = round(sale, 2) if has_sale else regular_eur
                was_eur = regular_eur if has_sale else None

                vol_str = str(p.get("bottleVolume") or "").strip()
                pc, uml, vol_l = parse_beer_pack(vol_str, desc)
                # Handle Drankdozijn crates/boxes like "24x33cl" or "Doos 12x33cl" in alias/description
                if pc == 1:
                    m_box = re.search(r"\b(\d+)\s*x\s*(\d+(?:[.,]\d+)?)\s*(cl|ml|l)\b", f"{desc} {p.get('alias') or ''}".lower())
                    if m_box:
                        pc, uml, vol_l = parse_beer_pack(m_box.group(0))
                eur_per_l = round(price_eur / vol_l, 2) if (vol_l and vol_l > 0) else None
                brand = (p.get("brandDescription") or "").strip() or None
                imgs = p.get("images") or []
                img = f"https://img.drankdozijn.nl/f_auto,q_auto,w_360/{imgs[0]}" if imgs and isinstance(imgs[0], str) else None
                alias = p.get("alias") or ""
                in_stock = (p.get("availability") or "").lower() == "available"

                by_sku[sku] = {
                    "store": "drankdozijn",
                    "sku": sku,
                    "title": desc,
                    "brand": brand,
                    "category": "Drankdozijn / Bier",
                    "subcategories": [],
                    "style_hint": None,
                    "is_alcohol_free": detect_alcohol_free(desc, None),
                    "pack_count": pc,
                    "unit_ml": uml,
                    "volume_l": vol_l,
                    "size": make_pack_label(pc, uml, vol_str),
                    "abv": extract_abv_from_text(desc),
                    "in_stock": in_stock,
                    "availability": str(p.get("availability") or "unknown"),
                    "price_eur": price_eur,
                    "regular_price_eur": regular_eur,
                    "promo_price_eur": price_eur if has_sale else None,
                    "price_was_eur": was_eur,
                    "eur_per_litre": eur_per_l,
                    "is_offer": has_sale,
                    "is_online_only": True,
                    "is_multibuy": False,
                    "min_qualifying_qty": 1,
                    "multibuy_desc": None,
                    "multibuy_effective_unit_eur": None,
                    "discount_desc": (p.get("saleTextOne") or "").strip() or (f"−{round((1 - price_eur/was_eur)*100)}%" if was_eur else None),
                    "bonus_start_date": None,
                    "bonus_end_date": None,
                    "upcoming_bonus": None,
                    "ean": None,
                    "image_url": img,
                    "product_url": f"https://drankdozijn.nl/artikel/{alias}" if alias else "https://drankdozijn.nl/groep/bier",
                    "_raw": p,
                }
            pages_fetched += 1
            if page_new == 0:
                done = True
                break
        if done:
            break

    records = sorted(by_sku.values(), key=lambda r: (r["title"].lower(), r["sku"]))
    return records, {"pages_fetched": pages_fetched, "count": len(records), "in_stock": sum(1 for r in records if r["in_stock"])}


# ---- Persistence ------------------------------------------------------------

def save_beer_snapshot(conn: sqlite3.Connection, *, run_id: int, store: str, records: list[dict[str, Any]]) -> int:
    if not records:
        raise RuntimeError(f"Refusing empty snapshot for store '{store}'")

    seen_skus = {str(rec["sku"]) for rec in records}
    prev_active = int(
        conn.execute(
            "SELECT COUNT(*) FROM beer_store_products WHERE store = ? AND active = 1",
            (store,),
        ).fetchone()[0]
    )
    if prev_active >= 20 and len(seen_skus) < prev_active * 0.5:
        raise RuntimeError(
            f"Refusing snapshot wipe for store '{store}': {len(seen_skus)} SKUs seen vs {prev_active} previously active (<50%)"
        )

    ts = utcnow()
    obs_added = 0

    try:
        for rec in records:
            sku = str(rec["sku"])
            up_json = json.dumps(rec["upcoming_bonus"], ensure_ascii=False, sort_keys=True) if rec.get("upcoming_bonus") else None
            sub_json = json.dumps(rec.get("subcategories") or [], ensure_ascii=False)
            raw_json = json.dumps(rec.get("_raw"), ensure_ascii=False) if rec.get("_raw") is not None else None

            conn.execute(
                """
                INSERT INTO beer_store_products (
                    store, sku, title, brand, category, subcategories_json, style_hint,
                    is_alcohol_free, pack_count, unit_ml, volume_l, size, abv,
                    in_stock, availability, price_eur, regular_price_eur, promo_price_eur,
                    price_was_eur, eur_per_litre, is_offer, is_online_only,
                    is_multibuy, min_qualifying_qty, multibuy_desc, multibuy_effective_unit_eur,
                    discount_desc, bonus_start_date, bonus_end_date, upcoming_bonus_json,
                    ean, image_url, product_url, active, first_seen_at, last_seen_at, raw_json
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, 1, ?, ?, ?
                )
                ON CONFLICT(store, sku) DO UPDATE SET
                    title = excluded.title,
                    brand = excluded.brand,
                    category = excluded.category,
                    subcategories_json = excluded.subcategories_json,
                    style_hint = excluded.style_hint,
                    is_alcohol_free = excluded.is_alcohol_free,
                    pack_count = excluded.pack_count,
                    unit_ml = COALESCE(excluded.unit_ml, beer_store_products.unit_ml),
                    volume_l = COALESCE(excluded.volume_l, beer_store_products.volume_l),
                    size = excluded.size,
                    abv = COALESCE(excluded.abv, beer_store_products.abv),
                    in_stock = excluded.in_stock,
                    availability = excluded.availability,
                    price_eur = excluded.price_eur,
                    regular_price_eur = excluded.regular_price_eur,
                    promo_price_eur = excluded.promo_price_eur,
                    price_was_eur = excluded.price_was_eur,
                    eur_per_litre = excluded.eur_per_litre,
                    is_offer = excluded.is_offer,
                    is_online_only = excluded.is_online_only,
                    is_multibuy = excluded.is_multibuy,
                    min_qualifying_qty = excluded.min_qualifying_qty,
                    multibuy_desc = excluded.multibuy_desc,
                    multibuy_effective_unit_eur = excluded.multibuy_effective_unit_eur,
                    discount_desc = excluded.discount_desc,
                    bonus_start_date = excluded.bonus_start_date,
                    bonus_end_date = excluded.bonus_end_date,
                    upcoming_bonus_json = excluded.upcoming_bonus_json,
                    ean = COALESCE(excluded.ean, beer_store_products.ean),
                    image_url = excluded.image_url,
                    product_url = excluded.product_url,
                    active = 1,
                    last_seen_at = excluded.last_seen_at,
                    raw_json = excluded.raw_json
                """,
                (
                    store, sku, rec["title"], rec.get("brand"), rec.get("category"), sub_json, rec.get("style_hint"),
                    1 if rec.get("is_alcohol_free") else 0, int(rec.get("pack_count") or 1), rec.get("unit_ml"), rec.get("volume_l"),
                    rec.get("size"), rec.get("abv"), 1 if rec.get("in_stock", True) else 0, rec.get("availability"),
                    rec["price_eur"], rec["regular_price_eur"], rec.get("promo_price_eur"), rec.get("price_was_eur"),
                    rec.get("eur_per_litre"), 1 if rec.get("is_offer") else 0, 1 if rec.get("is_online_only") else 0,
                    1 if rec.get("is_multibuy") else 0, int(rec.get("min_qualifying_qty") or 1), rec.get("multibuy_desc"),
                    rec.get("multibuy_effective_unit_eur"), rec.get("discount_desc"), rec.get("bonus_start_date"),
                    rec.get("bonus_end_date"), up_json, rec.get("ean"), rec.get("image_url"), rec.get("product_url"),
                    ts, ts, raw_json,
                ),
            )

            last_obs = conn.execute(
                """
                SELECT in_stock, price_eur, regular_price_eur, promo_price_eur,
                       is_offer, is_multibuy, min_qualifying_qty, multibuy_desc,
                       multibuy_effective_unit_eur, discount_desc,
                       bonus_start_date, bonus_end_date, upcoming_bonus_json
                FROM beer_price_observations
                WHERE store = ? AND sku = ?
                ORDER BY id DESC LIMIT 1
                """,
                (store, sku),
            ).fetchone()

            cur_tuple = (
                1 if rec.get("in_stock", True) else 0,
                rec["price_eur"], rec["regular_price_eur"], rec.get("promo_price_eur"),
                1 if rec.get("is_offer") else 0, 1 if rec.get("is_multibuy") else 0,
                int(rec.get("min_qualifying_qty") or 1), rec.get("multibuy_desc"),
                rec.get("multibuy_effective_unit_eur"), rec.get("discount_desc"),
                rec.get("bonus_start_date"), rec.get("bonus_end_date"), up_json,
            )
            if last_obs is None or tuple(last_obs) != cur_tuple:
                conn.execute(
                    """
                    INSERT INTO beer_price_observations (
                        run_id, store, sku, observed_at,
                        in_stock, price_eur, regular_price_eur, promo_price_eur,
                        is_offer, is_multibuy, min_qualifying_qty, multibuy_desc,
                        multibuy_effective_unit_eur, discount_desc,
                        bonus_start_date, bonus_end_date, upcoming_bonus_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (run_id, store, sku, ts, *cur_tuple),
                )
                obs_added += 1

        placeholders = ",".join("?" for _ in seen_skus)
        conn.execute(
            f"UPDATE beer_store_products SET active = 0 WHERE store = ? AND sku NOT IN ({placeholders})",
            (store, *sorted(seen_skus)),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return obs_added


def load_cached_br_meta(conn: sqlite3.Connection) -> dict[str, tuple[float | None, int | None]]:
    rows = conn.execute(
        "SELECT sku, abv, unit_ml FROM beer_store_products WHERE store = 'beerrepublic' AND unit_ml IS NOT NULL"
    ).fetchall()
    return {str(r["sku"]): (r["abv"], r["unit_ml"]) for r in rows}


def run_store(
    store: str,
    *,
    picnic_token: str | None,
    cached_br: dict[str, tuple[float | None, int | None]],
    br_enrich_delay: float = 0.08,
    br_enrich_limit: int = 0,
) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    if store == "dirk":
        recs, meta = fetch_dirk_beers()
    elif store == "jumbo":
        recs, meta = fetch_jumbo_beers()
    elif store == "picnic":
        if not picnic_token:
            raise RuntimeError("No Picnic token available")
        recs, meta = fetch_picnic_beers(picnic_token)
    elif store == "lidl":
        recs, meta = fetch_lidl_beers()
    elif store == "aldi":
        recs, meta = fetch_aldi_beers()
    elif store == "hanos":
        recs, meta = fetch_hanos_beers()
    elif store == "beerrepublic":
        recs, meta = fetch_beerrepublic_beers(
            cached_meta=cached_br,
            enrich_delay=br_enrich_delay,
            enrich_limit=br_enrich_limit,
        )
    elif store == "drankdozijn":
        recs, meta = fetch_drankdozijn_beers()
    else:
        raise ValueError(f"Unknown store: {store}")
    return store, recs, meta


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=DEFAULT_BEER_DB, help="SQLite DB path for beer_stores.sqlite")
    ap.add_argument("--stores", default=",".join(ALL_STORES), help="Comma-separated store names")
    ap.add_argument("--picnic-token-file", default=os.environ.get("PICNIC_TOKEN_FILE", ""), help="Optional Picnic token JSON file")
    ap.add_argument("--out-dir", default="", help="Optional directory to write per-store clean JSON snapshots")
    ap.add_argument("--br-enrich-delay", type=float, default=0.65, help="Delay between BeerRepublic HTML volume fetches (-1 to skip HTML)")
    ap.add_argument("--br-enrich-limit", type=int, default=0, help="Max uncached BeerRepublic SKUs to enrich per run (0=all)")
    args = ap.parse_args()

    stores = [s.strip().lower() for s in args.stores.split(",") if s.strip()]
    conn = connect_beer_db(args.db)
    cached_br = load_cached_br_meta(conn) if "beerrepublic" in stores else {}

    picnic_token: str | None = None
    if "picnic" in stores:
        if args.picnic_token_file and Path(args.picnic_token_file).expanduser().exists():
            picnic_token = picnic_load_token(Path(args.picnic_token_file).expanduser())
        elif os.environ.get("PICNIC_AUTH_KEY"):
            picnic_token = os.environ["PICNIC_AUTH_KEY"].strip()

    run_ids: dict[str, int] = {}
    for st in stores:
        cur = conn.execute(
            "INSERT INTO beer_sync_runs (store, started_at, status) VALUES (?, ?, 'running')",
            (st, utcnow()),
        )
        run_ids[st] = int(cur.lastrowid)
    conn.commit()

    results: dict[str, dict[str, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(stores)) as pool:
        futs = {
            pool.submit(
                run_store,
                st,
                picnic_token=picnic_token,
                cached_br=cached_br,
                br_enrich_delay=args.br_enrich_delay,
                br_enrich_limit=args.br_enrich_limit,
            ): st
            for st in stores
        }
        for fut in concurrent.futures.as_completed(futs):
            st = futs[fut]
            try:
                _, recs, meta = fut.result()
                obs = save_beer_snapshot(conn, run_id=run_ids[st], store=st, records=recs)
                conn.execute(
                    "UPDATE beer_sync_runs SET finished_at=?, status='ok', items_seen=?, observations_added=?, meta_json=? WHERE id=?",
                    (utcnow(), len(recs), obs, json.dumps(meta, ensure_ascii=False), run_ids[st]),
                )
                conn.commit()
                if args.out_dir:
                    clean = [{k: v for k, v in r.items() if not k.startswith("_")} for r in recs]
                    atomic_write_json(Path(args.out_dir) / f"{st}.json", {"store": st, "meta": meta, "beers": clean})
                results[st] = {
                    "status": "ok",
                    "skus": len(recs),
                    "in_stock": sum(1 for r in recs if r["in_stock"]),
                    "with_volume": sum(1 for r in recs if r["volume_l"]),
                    "offers": sum(1 for r in recs if r["is_offer"]),
                    "multibuys": sum(1 for r in recs if r["is_multibuy"]),
                    "observations_added": obs,
                    "meta": meta,
                }
            except Exception as exc:
                conn.execute(
                    "UPDATE beer_sync_runs SET finished_at=?, status='error', error=? WHERE id=?",
                    (utcnow(), str(exc), run_ids[st]),
                )
                conn.commit()
                results[st] = {"status": "error", "error": str(exc)}
                print(f"ERROR [{st}]: {exc}", file=sys.stderr, flush=True)

    conn.close()
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
