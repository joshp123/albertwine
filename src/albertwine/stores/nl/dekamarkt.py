#!/usr/bin/env python3
"""DekaMarkt (dekamarkt.nl) wine catalogue & promo collector.

Parses DekaMarkt's Nuxt 3 SSR __NUXT_DATA__ payload from:
  - /producten/dranken-sap-koffie-thee/wijn (full wine assortment)
  - /producten/dranken-sap-koffie-thee/aperitieven-mixen (filtered to Port, Sherry, Vermouth)

Prices include BTW (21% Dutch retail). Captures regular prices, active offer
prices, textPriceSign multibuy mechanics, taste logos, brands, and packaging.
"""

from __future__ import annotations

import argparse
import gzip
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

DEKA_BASE = "https://www.dekamarkt.nl"
DEKA_WIJN_URL = f"{DEKA_BASE}/producten/dranken-sap-koffie-thee/wijn"
DEKA_APER_URL = f"{DEKA_BASE}/producten/dranken-sap-koffie-thee/aperitieven-mixen"

FORTIFIED_KEYWORDS = ("port", "sherry", "vermouth", "martini ", "cinzano", "noilly prat", "madeira")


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


def _resolve_devalue(arr: list[Any], val: Any, depth: int = 0) -> Any:
    """Resolve Nuxt 3 devalue container references without dereferencing already-resolved primitive ints."""
    if depth > 8:
        return val
    if isinstance(val, list):
        if len(val) == 2 and isinstance(val[0], str) and val[0] in ("Reactive", "ShallowReactive", "Ref", "ShallowRef"):
            target = arr[val[1]] if type(val[1]) is int and 0 <= val[1] < len(arr) else val[1]
            return _resolve_devalue(arr, target, depth + 1)
        if len(val) == 1 and val[0] in ("Set", "EmptyShallowRef", "EmptyRef"):
            return []
        out = []
        for x in val:
            target = arr[x] if type(x) is int and 0 <= x < len(arr) else x
            out.append(_resolve_devalue(arr, target, depth + 1) if isinstance(target, (list, dict)) else target)
        return out
    if isinstance(val, dict):
        out_d: dict[str, Any] = {}
        for k, v in val.items():
            target = arr[v] if type(v) is int and 0 <= v < len(arr) else v
            out_d[k] = _resolve_devalue(arr, target, depth + 1) if isinstance(target, (list, dict)) else target
        return out_d
    return val


def extract_nuxt_products(page_html: str) -> list[dict[str, Any]]:
    m = re.search(r'<script[^>]+id="__NUXT_DATA__"[^>]*>(.*?)</script>', page_html, re.S)
    if not m:
        raise RuntimeError("Could not find __NUXT_DATA__ script on DekaMarkt page")
    arr = json.loads(m.group(1))
    prods: list[dict[str, Any]] = []
    for node in arr:
        if isinstance(node, dict) and "productId" in node and "headerText" in node and "price" in node:
            resolved = _resolve_devalue(arr, node)
            if isinstance(resolved, dict) and resolved.get("productId"):
                prods.append(resolved)
    return prods


def clean_sign(sign: str | None) -> str | None:
    if not sign:
        return None
    s = re.sub(r"\s+", " ", sign).replace("_", " ").strip()
    return s or None


def fetch_dekamarkt_wines(include_fortified: bool = True) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    wijn_prods = extract_nuxt_products(_fetch_html(DEKA_WIJN_URL))
    by_pid: dict[str, dict[str, Any]] = {}
    for p in wijn_prods:
        pid = str(p.get("productId") or "").strip()
        if pid:
            by_pid[pid] = p

    fortified_added = 0
    if include_fortified:
        try:
            aper_prods = extract_nuxt_products(_fetch_html(DEKA_APER_URL))
            for p in aper_prods:
                title_l = (p.get("headerText") or "").lower()
                if any(k in title_l for k in FORTIFIED_KEYWORDS) and not any(
                    ex in title_l for ex in ("cocktail", "sir james", "passionfruit", "espresso")
                ):
                    pid = str(p.get("productId") or "").strip()
                    if pid and pid not in by_pid:
                        by_pid[pid] = p
                        fortified_added += 1
        except Exception as e:
            print(f"  [warn] DekaMarkt aperitieven-mixen fetch skipped: {e}", file=sys.stderr)

    records: list[dict[str, Any]] = []
    for pid in sorted(by_pid):
        p = by_pid[pid]
        title = re.sub(r"\s+", " ", (p.get("headerText") or "")).strip()
        if not title:
            continue
        brand = (p.get("brand") or "").strip() or None
        packaging = (p.get("packaging") or "").strip() or None
        webgroup = (p.get("webgroup") or "Wijn").strip()

        price_block = p.get("price") if isinstance(p.get("price"), dict) else {}
        norm_raw = price_block.get("normalPrice")
        offer_raw = price_block.get("offerPrice")
        show_raw = price_block.get("priceToShow")

        normal_price = float(norm_raw) if isinstance(norm_raw, (int, float)) else 0.0
        offer_price = float(offer_raw) if isinstance(offer_raw, (int, float)) else 0.0
        show_price = float(show_raw) if isinstance(show_raw, (int, float)) else 0.0
        if normal_price <= 0 and show_price <= 0 and offer_price <= 0:
            continue

        regular_price = round(normal_price if normal_price > 0 else (show_price or offer_price), 2)
        sign = clean_sign(price_block.get("textPriceSign") if isinstance(price_block.get("textPriceSign"), str) else None)
        is_offer_flag = bool(price_block.get("isOffer"))

        is_mb, min_qty, eff_unit = parse_multibuy_mechanic(sign, regular_price)
        has_drop = offer_price > 0 and offer_price < regular_price

        price_eur = regular_price
        promo_price_eur = None
        price_was_eur = None
        is_offer = False
        multibuy_desc = None
        discount_desc = None

        if is_offer_flag or has_drop or is_mb:
            if is_mb:
                multibuy_desc = sign
                discount_desc = sign
            elif has_drop:
                price_eur = round(offer_price, 2)
                promo_price_eur = price_eur
                price_was_eur = regular_price
                is_offer = True
                discount_desc = sign or "ACTIE"

        logos = p.get("logos") if isinstance(p.get("logos"), list) else []
        subcats: list[str] = []
        for lg in logos:
            if isinstance(lg, dict):
                desc = (lg.get("description") or "").strip()
                if desc and desc not in subcats:
                    subcats.append(desc)

        category = f"{webgroup} / {subcats[0]}" if subcats else webgroup
        vol_ml, is_multipack = parse_volume_ml(packaging, title)
        # Guard against DekaMarkt CMS typos like "750 liter" meaning "750 ml"
        if vol_ml is not None and vol_ml >= 100_000 and vol_ml % 1000 == 0:
            vol_ml = vol_ml // 1000
        is_standard_75cl = bool(vol_ml is not None and 700 <= vol_ml <= 760 and not is_multipack)
        price_per_75cl = round(price_eur * 750.0 / vol_ml, 2) if vol_ml else None
        is_af = detect_alcohol_free(title, subcats)
        wtype = infer_wine_type(webgroup, subcats, title)

        rel_url = (p.get("url") or "").strip()
        product_url = (
            rel_url
            if rel_url.startswith("http")
            else (DEKA_BASE + rel_url if rel_url.startswith("/") else None)
        )
        img = (p.get("image") or "").strip() or None

        records.append(
            {
                "store": "dekamarkt",
                "sku": str(pid),
                "title": title,
                "brand": brand,
                "category": category,
                "subcategories": subcats,
                "wine_type": wtype,
                "is_alcohol_free": is_af,
                "is_multipack": is_multipack,
                "size": packaging,
                "volume_ml": vol_ml,
                "is_standard_75cl": is_standard_75cl,
                "in_stock": True,
                "availability": "AVAILABLE",
                "price_eur": price_eur,
                "regular_price_eur": regular_price,
                "promo_price_eur": promo_price_eur,
                "price_was_eur": price_was_eur,
                "price_per_75cl_eur": price_per_75cl,
                "is_offer": is_offer,
                "is_multibuy": bool(multibuy_desc),
                "min_qualifying_qty": min_qty if multibuy_desc else 1,
                "multibuy_desc": multibuy_desc,
                "multibuy_effective_unit_eur": eff_unit if multibuy_desc else None,
                "discount_desc": discount_desc,
                "bonus_start_date": None,
                "bonus_end_date": None,
                "bonus_period_desc": None,
                "upcoming_bonus": None,
                "ean": None,
                "abv": None,
                "origin": None,
                "image_url": img,
                "product_url": product_url,
                "_raw": p,
            }
        )

    meta = {
        "wijn_url": DEKA_WIJN_URL,
        "wijn_count": len(wijn_prods),
        "fortified_added": fortified_added,
        "include_fortified": include_fortified,
    }
    return records, meta


def main() -> None:
    p = argparse.ArgumentParser(description="Sync DekaMarkt Dutch wine catalogue & promos")
    p.add_argument("--db", default=DEFAULT_STORES_DB, help="SQLite DB path (empty to skip DB write)")
    p.add_argument("--json-out", help="Optional path to write clean normalized JSON")
    p.add_argument("--no-fortified", action="store_true", help="Skip Port/Sherry/Vermouth from aperitieven-mixen")
    args = p.parse_args()

    conn = connect_store_db(args.db) if args.db else None
    run_id = start_sync_run(conn, "dekamarkt") if conn else None
    try:
        records, meta = fetch_dekamarkt_wines(include_fortified=not args.no_fortified)
        obs_added = 0
        if conn and run_id is not None:
            obs_added = save_store_snapshot(conn, run_id=run_id, store="dekamarkt", records=records)
            finish_sync_run(conn, run_id, "ok", len(records), obs_added, meta=meta)

        summary = summarize_records("dekamarkt", records)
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
