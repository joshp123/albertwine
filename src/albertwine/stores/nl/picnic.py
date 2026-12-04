#!/usr/bin/env python3
"""Pull the Dutch wine catalogue from Picnic's storefront API.

Reads a verified Picnic auth token JSON file (`{"authKey": "..."}`) from
--token-file or $PICNIC_TOKEN_FILE and fetches all
wine subcategories under L1 "Wijn & bubbels" (category 33826).

Persists into the shared append-only stores.sqlite via stores/common.py and/or
writes normalized JSON aligned with dirk_sync.py and jumbo_sync.py.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from albertwine.stores.common import (  # noqa: E402
    atomic_write_json,
    connect_store_db,
    finish_sync_run,
    save_store_snapshot,
    start_sync_run,
    strip_private_fields,
    summarize_records,
)

BASE_URL = "https://storefront-prod.nl.picnicinternational.com/api/15"
IMAGE_CDN = "https://storefront-prod.nl.picnicinternational.com/static/images/{image_id}/medium.png"
APP_HEADERS = {
    "Content-Type": "application/json; charset=UTF-8",
    "User-Agent": "okhttp/4.9.0",
    "x-picnic-agent": "30100;1.206.1-#15408",
}

WINE_L2_CATEGORIES: list[tuple[str, str, str]] = [
    ("red", "33828", "Rode wijn"),
    ("white", "33827", "Witte wijn"),
    ("rose", "33868", "Rosé"),
    ("sparkling", "33869", "Mousserende wijn"),
    ("fortified", "33870", "Port"),
    ("non_alcoholic", "33983", "Alcoholvrije wijn"),
]

_VAN_VOOR_RE = re.compile(
    r"van,\s*(\d+)\s*€\s*(\d+)\s*cent,\s*voor,\s*(\d+)\s*€\s*(\d+)\s*cent",
    re.IGNORECASE,
)
_VOL_ML_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(ml|cl|l|liter)\b", re.IGNORECASE)
_MULTIPACK_RE = re.compile(r"(\d+)\s*[x×]\s*(\d+(?:[.,]\d+)?)\s*(ml|cl|l|liter)\b", re.IGNORECASE)
_MULTIBUY_PATTERNS = [
    re.compile(r"\b(\d+)\s*voor\s*€?\s*(\d+(?:[.,]\d+)?)", re.IGNORECASE),
    re.compile(r"\b2e\s*=?\s*(\d+)%\s*korting\b", re.IGNORECASE),
    re.compile(r"\b2e\s+halve\s+prijs\b", re.IGNORECASE),
    re.compile(r"\b(\d+)\s*\+\s*(\d+)\s*gratis\b", re.IGNORECASE),
    re.compile(r"\bbij\s+(\d+)\b", re.IGNORECASE),
]


def load_token(token_file: Path) -> str:
    raw = token_file.read_text(encoding="utf-8").strip()
    if raw.startswith("{"):
        data = json.loads(raw)
        tok = data.get("authKey") or data.get("token") or ""
    else:
        tok = raw
    if not tok:
        raise RuntimeError(f"No authKey found in {token_file}")
    return tok


def api_get(path: str, token: str) -> dict[str, Any]:
    try:
        _, payload, _ = token.split(".")
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        device_id = claims["pc:did"]
        if not isinstance(device_id, str) or not device_id:
            raise ValueError
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise RuntimeError("Picnic session has no valid device ID") from None
    headers = {**APP_HEADERS, "x-picnic-auth": token, "x-picnic-did": device_id}
    req = urllib.request.Request(BASE_URL + path, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"Picnic HTTP {exc.code} on {path}: {body}") from exc


def parse_volume_ml(unit_quantity: str, title: str) -> tuple[int | None, bool, bool]:
    """Return (volume_ml, is_standard_75cl, is_multipack)."""
    text = f"{unit_quantity} {title}".strip()
    m_pack = _MULTIPACK_RE.search(text)
    if m_pack:
        count = int(m_pack.group(1))
        val = float(m_pack.group(2).replace(",", "."))
        unit = m_pack.group(3).lower()
        per = val * (1000 if unit in ("l", "liter") else 10 if unit == "cl" else 1)
        return int(round(count * per)), False, count > 1

    m = _VOL_ML_RE.search(unit_quantity) or _VOL_ML_RE.search(title)
    if m:
        val = float(m.group(1).replace(",", "."))
        unit = m.group(2).lower()
        ml = int(round(val * (1000 if unit in ("l", "liter") else 10 if unit == "cl" else 1)))
        is_75 = (700 <= ml <= 760) and ("doos" not in text.lower()) and ("bag" not in text.lower())
        return ml, is_75, False

    lower = text.lower()
    if any(k in lower for k in ("doos", "bag-in-box", "blik", "mini", "piccolo", "magnum")):
        return None, False, False
    return 750, True, False


def parse_multibuy(promo_text: str, single_price: float) -> tuple[int, float | None]:
    if not promo_text:
        return 1, None
    m = re.search(r"\b(\d+)\s*voor\s*€?\s*(\d+(?:[.,]\d+)?)", promo_text, re.IGNORECASE)
    if m:
        qty = int(m.group(1))
        total = float(m.group(2).replace(",", "."))
        if qty >= 2 and total > 0:
            return qty, round(total / qty, 2)
    m = re.search(r"\b2e\s*=?\s*(\d+)%\s*korting\b", promo_text, re.IGNORECASE)
    if m:
        pct = int(m.group(1))
        return 2, round(single_price * (2 - pct / 100.0) / 2.0, 2)
    if re.search(r"\b2e\s+halve\s+prijs\b", promo_text, re.IGNORECASE):
        return 2, round(single_price * 0.75, 2)
    m = re.search(r"\b(\d+)\s*\+\s*(\d+)\s*gratis\b", promo_text, re.IGNORECASE)
    if m:
        buy, free = int(m.group(1)), int(m.group(2))
        if buy + free >= 2:
            return buy + free, round(single_price * buy / (buy + free), 2)
    return 1, None


def extract_cards(tree: Any) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if (
                node.get("type") == "PML"
                and isinstance(node.get("id"), str)
                and node["id"].startswith("selling-unit-")
            ):
                cards.append(node)
                return
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for x in node:
                walk(x)

    walk(tree)
    return cards


def parse_card(card: dict[str, Any], wine_type: str, subcat_label: str) -> dict[str, Any] | None:
    selling_units: list[dict[str, Any]] = []
    markdowns: list[str] = []
    labels: list[str] = []

    def ext(node: Any) -> None:
        if isinstance(node, dict):
            if "sellingUnit" in node and isinstance(node["sellingUnit"], dict):
                selling_units.append(node["sellingUnit"])
            if "markdown" in node and isinstance(node["markdown"], str):
                markdowns.append(node["markdown"])
            if "accessibilityLabel" in node and isinstance(node["accessibilityLabel"], str):
                labels.append(node["accessibilityLabel"])
            for v in node.values():
                ext(v)
        elif isinstance(node, list):
            for x in node:
                ext(x)

    ext(card)
    if not selling_units:
        return None

    su = selling_units[0]
    sku = str(su.get("id") or "").strip()
    title = str(su.get("name") or "").strip()
    display_cents = su.get("display_price")
    if not sku or not title or not isinstance(display_cents, int) or display_cents <= 0:
        return None

    price_eur = round(display_cents / 100.0, 2)
    unit_qty = str(su.get("unit_quantity") or "").strip()
    image_id = str(su.get("image_id") or "").strip()
    image_url = IMAGE_CDN.format(image_id=image_id) if image_id else ""

    clean_md = [re.sub(r"#\([^)]+\)", "", m).replace("\xa0", " ").strip() for m in markdowns]
    a11y = labels[0] if labels else ""

    brand = ""
    m_brand = re.search(r",\s*van\s+([^,]+?),", a11y)
    if m_brand and not re.match(r"^\d+\s*€", m_brand.group(1).strip()):
        brand = m_brand.group(1).strip()

    regular_price_eur = price_eur
    promo_price_eur: float | None = None
    price_was_eur: float | None = None
    is_offer = False
    m_vv = _VAN_VOOR_RE.search(a11y)
    if m_vv:
        was = round(int(m_vv.group(1)) + int(m_vv.group(2)) / 100.0, 2)
        now = round(int(m_vv.group(3)) + int(m_vv.group(4)) / 100.0, 2)
        if was > now > 0:
            regular_price_eur = was
            promo_price_eur = now
            price_was_eur = was
            price_eur = now
            is_offer = True

    discount_desc = ""
    multibuy_desc = ""
    for txt in clean_md:
        if any(p.search(txt) for p in _MULTIBUY_PATTERNS):
            multibuy_desc = txt
        elif re.search(r"(\d+%\s*korting|^nu\s*€|\bkorting\b|\bactie\b|\bop=op\b)", txt, re.IGNORECASE):
            if not discount_desc:
                discount_desc = txt

    min_qty, multibuy_eff = parse_multibuy(multibuy_desc, regular_price_eur)
    is_multibuy = bool(multibuy_desc and min_qty >= 2)
    if is_offer and not discount_desc and regular_price_eur > price_eur:
        pct = int(round((1 - price_eur / regular_price_eur) * 100))
        discount_desc = f"{pct}% korting" if pct >= 5 else "Aanbieding"

    is_alcohol_free = (
        wine_type == "non_alcoholic"
        or "0.0%" in title
        or "0,0%" in title
        or "alcoholvrij" in title.lower()
    )
    eff_type = "other" if wine_type == "non_alcoholic" else wine_type

    vol_ml, is_75, is_mp = parse_volume_ml(unit_qty, title)
    price_per_75 = round(price_eur * 750.0 / vol_ml, 2) if (vol_ml and vol_ml > 0) else price_eur

    return {
        "store": "picnic",
        "sku": sku,
        "title": title,
        "brand": brand or None,
        "category": f"Wijn & bubbels / {subcat_label}",
        "subcategories": [subcat_label],
        "wine_type": eff_type,
        "is_alcohol_free": is_alcohol_free,
        "is_multipack": is_mp,
        "size": unit_qty if _VOL_ML_RE.search(unit_qty) else (f"{vol_ml} ml" if vol_ml else unit_qty),
        "volume_ml": vol_ml,
        "is_standard_75cl": is_75,
        "in_stock": True,
        "availability": "app_only",
        "price_eur": price_eur,
        "regular_price_eur": regular_price_eur,
        "promo_price_eur": promo_price_eur,
        "price_was_eur": price_was_eur,
        "price_per_75cl_eur": price_per_75,
        "is_offer": is_offer,
        "is_multibuy": is_multibuy,
        "min_qualifying_qty": min_qty,
        "multibuy_desc": multibuy_desc or None,
        "multibuy_effective_unit_eur": multibuy_eff,
        "discount_desc": discount_desc or None,
        "bonus_start_date": None,
        "bonus_end_date": None,
        "bonus_period_desc": None,
        "upcoming_bonus": None,
        "ean": None,
        "abv": None,
        "origin": None,
        "image_url": image_url,
        "product_url": f"https://picnic.app/nl/link/store/product?id={sku}",
        "_raw": su,
    }


def fetch_picnic_wines(token: str, delay_s: float = 0.25) -> list[dict[str, Any]]:
    by_sku: dict[str, dict[str, Any]] = {}
    for wine_type, cat_id, subcat_label in WINE_L2_CATEGORIES:
        tree = api_get(f"/pages/L2-category-page-root?category_id={cat_id}", token)
        for card in extract_cards(tree):
            item = parse_card(card, wine_type, subcat_label)
            if not item:
                continue
            existing = by_sku.get(item["sku"])
            if existing is None:
                by_sku[item["sku"]] = item
            elif wine_type == "non_alcoholic":
                existing["is_alcohol_free"] = True
                if subcat_label not in existing["subcategories"]:
                    existing["subcategories"].append(subcat_label)
        if delay_s > 0:
            time.sleep(delay_s)
    return sorted(by_sku.values(), key=lambda x: (x["wine_type"], x["price_eur"], x["title"]))


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync Picnic NL wine catalogue")
    parser.add_argument(
        "--token-file",
        default=os.environ.get("PICNIC_TOKEN_FILE", ""),
        help="Path to Picnic token JSON file (or set PICNIC_TOKEN_FILE)",
    )
    parser.add_argument("--db", default="", help="Optional stores.sqlite path")
    parser.add_argument("--json-out", "--out", dest="json_out", default="", help="Output JSON path")
    parser.add_argument("--delay", type=float, default=0.25, help="Delay between category fetches")
    args = parser.parse_args()

    token = load_token(Path(args.token_file).expanduser())
    records = fetch_picnic_wines(token, delay_s=args.delay)

    obs_added = 0
    if args.db:
        conn = connect_store_db(args.db)
        run_id = start_sync_run(conn, "picnic", {"categories": len(WINE_L2_CATEGORIES)})
        try:
            obs_added = save_store_snapshot(conn, run_id=run_id, store="picnic", records=records)
            finish_sync_run(conn, run_id, "ok", len(records), obs_added)
        except Exception as exc:
            finish_sync_run(conn, run_id, "error", len(records), obs_added, error=str(exc))
            raise
        finally:
            conn.close()

    clean_records = strip_private_fields(records)
    summary = summarize_records("picnic", clean_records)
    summary["observations_added"] = obs_added

    if args.json_out:
        atomic_write_json(Path(args.json_out), {"summary": summary, "wines": clean_records})

    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
