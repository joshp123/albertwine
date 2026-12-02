#!/usr/bin/env python3
"""Mitra (mitra.nl) wine catalogue & promo collector.

Fetches Mitra's public Umbraco AsyncContentSurface listing endpoint across:
  - Wijn (categoryId discovered from /categorieen/wijn, default 1255)
  - Fortified wines under Aperitieven (Port, Sherry, Vermouth; categoryId 1242)

Prices include BTW (21% Dutch retail). Captures regular prices, active promo
prices, OP=OP badges, Hamersma scores, taste profiles, and stock status.
"""

from __future__ import annotations

import argparse
import gzip
import html as html_mod
import http.cookiejar
import json
import os
import re
import sys
import urllib.parse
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
    parse_multibuy_mechanic,
    parse_volume_ml,
    save_store_snapshot,
    start_sync_run,
    strip_private_fields,
    summarize_records,
)

DEFAULT_STORES_DB = os.environ.get(
    "STORES_DB", str(Path(os.environ.get("ALBERTWINE_DATA", "data")) / ".cache" / "stores.sqlite")
)

MITRA_BASE = "https://www.mitra.nl"
MITRA_WIJN_URL = f"{MITRA_BASE}/categorieen/wijn"
MITRA_APERITIEVEN_URL = f"{MITRA_BASE}/categorieen/aperitieven"
MITRA_ASYNC_URL = f"{MITRA_BASE}/umbraco/surface/AsyncContentSurface/Index"

SECTIONS_PAYLOAD = json.dumps(
    [
        {"View": "ArticleList", "Section": "articlelist_container"},
        {"View": "Productcount", "Section": "articlelist_productcount"},
        {"View": "Pager", "Section": "articlelist_pager"},
    ]
).encode("utf-8")


def _open_url(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 25,
) -> str:
    hdrs = {
        "User-Agent": USER_AGENT,
        "Accept-Language": "nl-NL,nl;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip",
    }
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=data, headers=hdrs)
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip" or raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return raw.decode("utf-8", errors="replace")


def init_mitra_session(url: str) -> tuple[urllib.request.OpenerDirector, str, str]:
    """Open category page to establish anti-forgery cookie + token + categoryId."""
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    page_html = _open_url(opener, url)
    m_tok = re.search(r'name="__RequestVerificationToken"[^>]*value="([^"]+)"', page_html)
    m_cat = re.search(r'value="(\d+)"[^>]*id="__CategoryId"', page_html)
    if not (m_tok and m_cat):
        raise RuntimeError(f"Could not extract CSRF token or __CategoryId from {url}")
    return opener, m_tok.group(1), m_cat.group(1)


def parse_euro(val: str | None) -> float | None:
    if not val:
        return None
    s = val.replace("€", "").replace(" ", "").replace(",", ".").strip()
    m = re.search(r"(\d+(?:\.\d{1,2})?)", s)
    return round(float(m.group(1)), 2) if m else None


def parse_mitra_cards(
    article_html: str,
    *,
    base_category: str,
    extra_subcat: str | None = None,
) -> list[dict[str, Any]]:
    cards = re.split(r'(?=<div class="product\b)', article_html)
    out: list[dict[str, Any]] = []

    for card in cards:
        if 'class="product' not in card:
            continue

        # Product URL & slug
        m_href = re.search(r'<a\s+href="(/product/[^"]+)"', card)
        if not m_href:
            continue
        rel_url = html_mod.unescape(m_href.group(1)).strip()
        product_url = MITRA_BASE + rel_url

        # SKU from hidden ItemID input (fallback to slug)
        m_id = re.search(r'name="ItemID"[^>]*value="([^"]+)"', card)
        sku = m_id.group(1).strip() if m_id else rel_url.rsplit("/", 1)[-1]

        # Brand (<h2>) and product subtitle + size (<h3>)
        m_h2 = re.search(r"<h2[^>]*>(.*?)</h2>", card, re.S)
        m_h3 = re.search(r"<h3[^>]*>(.*?)</h3>", card, re.S)
        brand_raw = re.sub(r"\s+", " ", html_mod.unescape(re.sub(r"<[^>]+>", "", m_h2.group(1)))).strip() if m_h2 else ""
        sub_raw = re.sub(r"\s+", " ", html_mod.unescape(re.sub(r"<[^>]+>", "", m_h3.group(1)))).strip() if m_h3 else ""

        # Split subtitle on "|" to separate name and bottle size ("Cabernet Sauvignon | 75 CL", "40 Yrs Old | 75 CL | Port")
        size: str | None = None
        name_part = sub_raw
        if "|" in sub_raw:
            parts = [p.strip() for p in sub_raw.split("|") if p.strip()]
            kept: list[str] = []
            for part in parts:
                if size is None and re.fullmatch(r"(?:\d+\s*x\s*)?\d+(?:[.,]\d+)?\s*(?:ml|cl|l|liter)", part, re.I):
                    size = part
                else:
                    kept.append(part)
            name_part = " | ".join(kept) if kept else sub_raw

        if brand_raw and name_part and brand_raw.lower() not in name_part.lower():
            title = f"{brand_raw} {name_part}".strip()
        else:
            title = (name_part or brand_raw).strip()
        if not title:
            continue
        brand = brand_raw or None

        # Exclude non-wine accessories/gift cards
        low_title = title.lower()
        if any(k in low_title for k in ("cadeaukaart", "cadeaubon", "wijnglas", "kurkentrekker", "wijnkoeler")):
            continue

        # Image URL
        m_img = re.search(r'<a[^>]*class="image"[^>]*>.*?<img[^>]+src="([^"]+)"', card, re.S)
        image_url = None
        if m_img:
            src = html_mod.unescape(m_img.group(1)).strip()
            image_url = src if src.startswith("http") else (MITRA_BASE + src)

        # Price block: Mitra renders regular price in <p class="price"> and promos in a second
        # <p class="price discounted [discounted-price]"> element right after it.
        price_ps = re.findall(r'<p class="(price[^"]*)"[^>]*>(.*?)</p>', card, re.S)
        main_price_html = ""
        disc_price_cls = ""
        disc_price_text = ""
        for p_cls, p_body in price_ps:
            if "discounted" in p_cls:
                disc_price_cls = p_cls
                disc_price_text = re.sub(r"\s+", " ", html_mod.unescape(re.sub(r"<[^>]+>", " ", p_body))).strip()
            elif not main_price_html:
                main_price_html = p_body

        in_stock = "not-available" not in main_price_html and "niet op voorraad" not in main_price_html.lower()
        store_only = "store-only" in main_price_html or "alleen in de winkel" in main_price_html.lower()
        if not in_stock:
            availability = "OUT_OF_STOCK"
        elif store_only:
            availability = "IN_STORE_ONLY"
        else:
            availability = "AVAILABLE"

        m_def = re.search(r'<span class="default"[^>]*>(.*?)</span>', main_price_html, re.S | re.I)
        regular_price = parse_euro(re.sub(r"<[^>]+>", "", m_def.group(1))) if m_def else None
        if not regular_price or regular_price <= 0:
            nums = [parse_euro(x) for x in re.findall(r"\d+[.,]\d{2}", main_price_html)]
            nums = [x for x in nums if x is not None and x > 0]
            regular_price = nums[0] if nums else None
        if not regular_price or regular_price <= 0:
            continue

        price_eur = regular_price
        promo_price_eur = None
        price_was_eur = None
        is_offer = False
        is_mb = False
        min_qty = 1
        multibuy_desc = None
        eff_unit = None
        discount_desc = None

        if disc_price_text:
            if "discounted-price" in disc_price_cls:
                # Single-bottle promo, e.g. "9.59 20% korting" or "8.99 Wijn van de maand" or "11.99"
                m_dp = re.match(r"^\s*€?\s*(\d+[.,]\d{2})\s*(.*)$", disc_price_text)
                if m_dp:
                    promo_p = parse_euro(m_dp.group(1))
                    promo_label = m_dp.group(2).strip()
                    if promo_p and 0 < promo_p < regular_price:
                        price_eur = promo_p
                        promo_price_eur = promo_p
                        price_was_eur = regular_price
                        is_offer = True
                        discount_desc = promo_label or f"€{regular_price - promo_p:.2f} korting"
            else:
                # Multibuy promo, e.g. "2 voor 14.00" or "Per doos 33,-"
                mb_flag, mb_qty, mb_eff = parse_multibuy_mechanic(disc_price_text, regular_price)
                if not mb_flag:
                    m_doos = re.search(r"per\s+doos\s+€?\s*(\d+(?:[.,](?:\d{2}|-))?)", disc_price_text, re.I)
                    if m_doos:
                        case_val = parse_euro(m_doos.group(1).replace(",-", ".00").replace(".-", ".00"))
                        if case_val and case_val > 0:
                            mb_flag, mb_qty, mb_eff = True, 6, round(case_val / 6.0, 2)
                if mb_flag:
                    is_mb = True
                    min_qty = mb_qty
                    eff_unit = mb_eff
                    multibuy_desc = disc_price_text
                    discount_desc = disc_price_text
                else:
                    discount_desc = disc_price_text

        # Tags / badges (OP=OP, Hamersma, taste profile)
        m_tags = re.search(r'<div class="tags">(.*?)</div>\s*<a\s+href=', card, re.S)
        tags_html = m_tags.group(1) if m_tags else ""
        badges = [
            html_mod.unescape(x).strip()
            for x in re.findall(r'(?:alt|title)="([^"]+)"', tags_html)
            if x.strip()
        ]
        badges = list(dict.fromkeys(badges))

        if not discount_desc:
            for b in badges:
                if any(k in b.lower() for k in ("op=op", "actie", "korting", "voordeel")):
                    discount_desc = b
                    break

        # Subcategories & wine type
        subcats: list[str] = []
        if extra_subcat:
            subcats.append(extra_subcat)
        for b in badges:
            if b not in subcats:
                subcats.append(b)

        category = f"{base_category} / {extra_subcat}" if extra_subcat else base_category
        vol_ml, is_multipack = parse_volume_ml(size, title)
        is_standard_75cl = bool(vol_ml is not None and 700 <= vol_ml <= 760 and not is_multipack)
        price_per_75cl = round(price_eur * 750.0 / vol_ml, 2) if vol_ml else None
        is_af = detect_alcohol_free(title, subcats)
        wtype = infer_wine_type(category, subcats, title)

        out.append(
            {
                "store": "mitra",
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
                "is_multibuy": is_mb,
                "min_qualifying_qty": min_qty if is_mb else 1,
                "multibuy_desc": multibuy_desc,
                "multibuy_effective_unit_eur": eff_unit if is_mb else None,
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
                    "brand": brand,
                    "sub_raw": sub_raw,
                    "badges": badges,
                    "price_html": re.sub(r"\s+", " ", main_price_html).strip(),
                    "disc_price_text": disc_price_text or None,
                },
            }
        )

    return out


def fetch_mitra_listing(
    opener: urllib.request.OpenerDirector,
    token: str,
    referer: str,
    params: dict[str, str],
    *,
    base_category: str,
    extra_subcat: str | None = None,
    page_size: int = 100,
) -> tuple[list[dict[str, Any]], int]:
    hdrs = {
        "Content-Type": "application/json; charset=utf-8",
        "X-Requested-With": "XMLHttpRequest",
        "RequestVerificationToken": token,
        "Referer": referer,
    }
    all_items: list[dict[str, Any]] = []
    expected_total = 0
    page_idx = 0

    while True:
        q = dict(params)
        q["PageIndex"] = str(page_idx)
        q["PageSize"] = str(page_size)
        q["orderby"] = "name"
        q["orderdesc"] = "0"
        url = f"{MITRA_ASYNC_URL}?{urllib.parse.urlencode(q)}"
        resp_text = _open_url(opener, url, data=SECTIONS_PAYLOAD, headers=hdrs)
        payload = json.loads(resp_text)
        sections = payload.get("sections") or {}

        if page_idx == 0:
            m_cnt = re.search(r"(\d+)", sections.get("articlelist_productcount") or "")
            expected_total = int(m_cnt.group(1)) if m_cnt else 0

        batch = parse_mitra_cards(
            sections.get("articlelist_container") or "",
            base_category=base_category,
            extra_subcat=extra_subcat,
        )
        if not batch:
            break
        all_items.extend(batch)

        pager_html = sections.get("articlelist_pager") or ""
        page_nums = [int(x) for x in re.findall(r'data-page="(\d+)"', pager_html)]
        max_page = max(page_nums) if page_nums else 0
        if page_idx >= max_page:
            break
        page_idx += 1

    return all_items, expected_total


def fetch_mitra_wines(include_fortified: bool = True) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    opener, token, wijn_cat_id = init_mitra_session(MITRA_WIJN_URL)

    # First fetch colour/type buckets under Wijn for exact wine_type tagging
    type_buckets: dict[str, str] = {}
    for wijn_filter, label in (
        ("Rood", "Rode wijn"),
        ("Wit", "Witte wijn"),
        ("Rosé", "Rosé"),
        ("Mousserend", "Mousserende wijn"),
        ("Alcoholvrij", "Alcoholvrije wijn"),
    ):
        items, _ = fetch_mitra_listing(
            opener,
            token,
            MITRA_WIJN_URL,
            {"categoryId": wijn_cat_id, "Wijntype": wijn_filter},
            base_category="Wijn",
            extra_subcat=label,
        )
        for it in items:
            type_buckets[it["sku"]] = label

    # Full Wijn category sweep (catches any wines without Wijntype filter tag)
    wijn_items, wijn_total = fetch_mitra_listing(
        opener,
        token,
        MITRA_WIJN_URL,
        {"categoryId": wijn_cat_id},
        base_category="Wijn",
    )

    records_by_sku: dict[str, dict[str, Any]] = {}
    for it in wijn_items:
        sku = it["sku"]
        bucket = type_buckets.get(sku)
        if bucket:
            if bucket not in it["subcategories"]:
                it["subcategories"].insert(0, bucket)
            it["category"] = f"Wijn / {bucket}"
            it["is_alcohol_free"] = it["is_alcohol_free"] or (bucket == "Alcoholvrije wijn")
            it["wine_type"] = infer_wine_type(it["category"], it["subcategories"], it["title"])
        records_by_sku[sku] = it

    fort_counts: dict[str, int] = {}
    if include_fortified:
        op_ap, tok_ap, ap_cat_id = init_mitra_session(MITRA_APERITIEVEN_URL)
        for soort in ("Port", "Sherry", "Vermouth"):
            items, cnt = fetch_mitra_listing(
                op_ap,
                tok_ap,
                MITRA_APERITIEVEN_URL,
                {"categoryId": ap_cat_id, "Soort": soort},
                base_category="Aperitieven",
                extra_subcat=soort,
            )
            fort_counts[soort] = cnt
            for it in items:
                if it["sku"] not in records_by_sku:
                    records_by_sku[it["sku"]] = it

    records = [records_by_sku[k] for k in sorted(records_by_sku)]
    meta = {
        "wijn_category_id": wijn_cat_id,
        "wijn_reported_total": wijn_total,
        "fortified_reported_counts": fort_counts,
        "include_fortified": include_fortified,
    }
    return records, meta


def main() -> None:
    p = argparse.ArgumentParser(description="Sync Mitra Dutch wine catalogue & promos")
    p.add_argument("--db", default=DEFAULT_STORES_DB, help="SQLite DB path (empty to skip DB write)")
    p.add_argument("--json-out", help="Optional path to write clean normalized JSON")
    p.add_argument("--no-fortified", action="store_true", help="Skip Port/Sherry/Vermouth under Aperitieven")
    args = p.parse_args()

    conn = connect_store_db(args.db) if args.db else None
    run_id = start_sync_run(conn, "mitra") if conn else None
    try:
        records, meta = fetch_mitra_wines(include_fortified=not args.no_fortified)
        obs_added = 0
        if conn and run_id is not None:
            obs_added = save_store_snapshot(conn, run_id=run_id, store="mitra", records=records)
            finish_sync_run(conn, run_id, "ok", len(records), obs_added, meta=meta)

        summary = summarize_records("mitra", records)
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
