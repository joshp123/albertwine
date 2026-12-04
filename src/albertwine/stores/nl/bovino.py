#!/usr/bin/env python3
"""Bovino (bovino.nl) public wine catalogue & promo collector.

Uses Bovino's public Tweakwise Navigator JSON API (instance key dynamically
discovered from bovino.nl, falling back to the current key `349bc231`) to pull
all active wines across:
  - Rood (`tn_cid=4`), Wit (`tn_cid=5`), Rosé (`tn_cid=6`)
  - Mousserend, Versterkt (Port/Sherry/Madeira/Vermouth), Dessert, Alcoholvrij,
    and Stil (`tn_fk_kenmerken_wijntype_value`)
while automatically excluding non-wine accessories (Riedel/Spiegelau glassware,
corkscrews, aroma kits, snacks, gift cards, mineral water).

VAT (BTW) & pricing notes:
  - Bovino is a Dutch consumer webshop; all prices are incl. BTW (confirmed in
    bovino.nl's FAQ and Algemene Voorwaarden).
  - Prices are per bottle unless the title indicates a multi-bottle pack
    (e.g. `2 x 0.75L`, `5 x 0.2L`, `Bovino Wijnbox - 6 flessen`), which is
    flagged with `is_multipack = true` and `is_standard_75cl = false`.
  - Single bottles packaged in a wooden box/giftbox (`in houten kist - 0.75L`,
    `in giftbox - 1.5L`) are NOT multipacks; their single-bottle volume is
    parsed directly from the title.
  - Out-of-stock wines are marked via Tweakwise's `prijsopaanvraag == "True"`,
    `hide_cart_button == "Ja"`, or `(Tijdelijk uitverkocht)` in the title.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

from albertwine.stores.common import (  # noqa: E402
    atomic_write_json,
    connect_store_db,
    detect_alcohol_free,
    finish_sync_run,
    http_request,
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

BOVINO_BASE = "https://www.bovino.nl"
BOVINO_WIJN_URL = f"{BOVINO_BASE}/wijn"
TWEAKWISE_NAV_BASE = "https://gateway.tweakwisenavigator.net/navigation"
FALLBACK_INSTANCE_KEY = "349bc231"

# Tweakwise category IDs for exact color classification
CID_ROOT = 1
CID_RED = 4
CID_WHITE = 5
CID_ROSE = 6

WIJNTYPE_VALUES = [
    "Stil",
    "Mousserend",
    "Versterkt",
    "Dessert",
    "Alcoholvrij",
    "Versterkt Mousserend",
]

NON_WINE_TITLE_RE = re.compile(
    r"\b(wijnglas|wijnglazen|waterglazen|glazen\s*-\s*\d|kurkentrekker|coravin|"
    r"wenskaart|chips|zeezout|ijsemmer|stopper|porttang|le\s+nez\s+du|"
    r"relatiegeschenken\s+doos|wijnkist\s+met\s+eigen|marie\s+stella\s+maris|"
    r"rosé\s+pet|cocktailored)\b",
    re.IGNORECASE,
)


def discover_instance_key() -> str:
    """Discover Bovino's Tweakwise instance key from bovino.nl/wijn HTML."""
    try:
        html = http_request(BOVINO_WIJN_URL, timeout=20).decode("utf-8", errors="replace")
        m = re.search(r"tweakwisenavigator\.(?:net|com)/js/([a-f0-9]{8})/tweakwise\.js", html)
        if m:
            return m.group(1)
    except Exception:
        pass
    return FALLBACK_INSTANCE_KEY


def tw_fetch_page(
    instance_key: str,
    params: dict[str, Any],
    *,
    delay: float = 0.0,
) -> dict[str, Any]:
    if delay > 0:
        time.sleep(delay)
    qs = urllib.parse.urlencode(params)
    url = f"{TWEAKWISE_NAV_BASE}/{instance_key}?{qs}"
    raw = http_request(
        url,
        headers={
            "Accept": "application/json",
            "Origin": BOVINO_BASE,
            "Referer": f"{BOVINO_BASE}/",
        },
        timeout=30,
    )
    return json.loads(raw.decode("utf-8"))


def tw_fetch_all(
    instance_key: str,
    base_params: dict[str, Any],
    *,
    page_size: int = 1000,
    workers: int = 4,
    delay: float = 0.03,
) -> tuple[int, list[dict[str, Any]]]:
    """Fetch all pages for a Tweakwise navigation query."""
    p1_params = {**base_params, "tn_ps": page_size, "tn_p": 1, "format": "json"}
    first = tw_fetch_page(instance_key, p1_params, delay=delay)
    props = first.get("properties") or {}
    total = int(props.get("nrofitems") or 0)
    nrofpages = int(props.get("nrofpages") or 1)
    items = list(first.get("items") or [])
    if nrofpages <= 1:
        return total, items

    pages = list(range(2, nrofpages + 1))
    if workers <= 1:
        for p in pages:
            d = tw_fetch_page(
                instance_key,
                {**base_params, "tn_ps": page_size, "tn_p": p, "format": "json"},
                delay=delay,
            )
            items.extend(d.get("items") or [])
        return total, items

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {
            ex.submit(
                tw_fetch_page,
                instance_key,
                {**base_params, "tn_ps": page_size, "tn_p": p, "format": "json"},
                delay=delay,
            ): p
            for p in pages
        }
        by_page: dict[int, list[dict[str, Any]]] = {}
        for fut in concurrent.futures.as_completed(futs):
            p = futs[fut]
            by_page[p] = list((fut.result() or {}).get("items") or [])
        for p in sorted(by_page):
            items.extend(by_page[p])
    return total, items


def parse_item_attrs(item: dict[str, Any]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for a in item.get("attributes") or []:
        name = a.get("name")
        vals = a.get("values") or []
        if name and vals:
            out[name] = [str(v).strip() for v in vals if str(v).strip()]
    return out


def parse_float(raw: str | float | int | None) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    s = str(raw).strip().replace("€", "").replace(" ", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def parse_bovino_volume(title: str, labels: list[str]) -> tuple[str | None, int | None, bool]:
    """Extract (size_display, volume_ml, is_multipack) from Bovino title & labels."""
    norm = re.sub(r"\bltr\b", "l", title, flags=re.IGNORECASE)
    # 1. Explicit pack like "2 x 0.75L", "5 x 0.05L", "6 x 0.75L"
    m_pack = re.search(
        r"(\d+)\s*x\s*([0-9]+(?:[.,][0-9]+)?)\s*(ml|cl|l|liter)\b", norm, re.IGNORECASE
    )
    if m_pack:
        cnt = int(m_pack.group(1))
        val = float(m_pack.group(2).replace(",", "."))
        unit = m_pack.group(3).lower()
        mult = 1.0 if unit == "ml" else (10.0 if unit == "cl" else 1000.0)
        size_disp = f"{cnt}x{m_pack.group(2)}{m_pack.group(3)}"
        return size_disp, int(round(cnt * val * mult)), cnt > 1

    # 2. Wijnbox / subscription packs like "Bovino Wijnbox - 6 flessen"
    m_box = re.search(r"\b(\d+)\s+flessen\b", norm, re.IGNORECASE)
    if m_box:
        cnt = int(m_box.group(1))
        if cnt > 1:
            return f"{cnt} flessen", cnt * 750, True

    # 3. Standard single-bottle volume in title ("- 0.75L", "- 1.5L", "- 0.375L", "- 3L")
    m_single = re.search(
        r"([0-9]+(?:[.,][0-9]+)?)\s*(ml|cl|l|liter)\b", norm, re.IGNORECASE
    )
    if m_single:
        val = float(m_single.group(1).replace(",", "."))
        unit = m_single.group(2).lower()
        mult = 1.0 if unit == "ml" else (10.0 if unit == "cl" else 1000.0)
        vol_ml = int(round(val * mult))
        size_disp = f"{m_single.group(1)}{m_single.group(2)}"
        is_mp = bool(
            re.search(r"\b(proefassortiment|duo\s+vintage|pakket|wijnbox)\b", norm, re.IGNORECASE)
        )
        return size_disp, vol_ml, is_mp

    # 4. Fallback to labels (e.g. "0.2 liter Klein Flesje")
    for lbl in labels:
        vol_ml, is_mp = parse_volume_ml(lbl)
        if vol_ml:
            return lbl, vol_ml, is_mp

    is_mp = bool(
        re.search(r"\b(proefassortiment|pakket|wijnbox|abonnement)\b", norm, re.IGNORECASE)
    )
    return None, None, is_mp


def parse_bovino_vintage(year_vals: list[str] | None, title: str) -> str | None:
    for raw in year_vals or []:
        s = raw.strip()
        if re.fullmatch(r"(19|20)\d{2}", s):
            return s
        if s.lower() in ("non vintage", "nv", "n.v.", "non-vintage"):
            return "NV"
    m = re.search(r"-\s*((?:19[5-9]\d|20[0-3]\d))\b", title)
    if m:
        return m.group(1)
    return None


def clean_bovino_title(title: str) -> tuple[str, bool]:
    """Strip '(Tijdelijk uitverkocht)' suffix and return (clean_title, marked_oos)."""
    oos = bool(re.search(r"\(tijdelijk\s+uitverkocht\)", title, re.IGNORECASE))
    cleaned = re.sub(r"\s*\(tijdelijk\s+uitverkocht\)\s*", " ", title, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned, oos


def fetch_bovino_wines(
    *,
    include_fortified: bool = True,
    page_size: int = 1000,
    workers: int = 12,
    delay: float = 0.0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    # Try the known Tweakwise instance key directly first; only scrape bovino.nl/wijn
    # HTML (which can stall on IPv6-only routes) if the gateway rejects the cached key.
    instance_key = FALLBACK_INSTANCE_KEY
    queries: list[tuple[str, str, dict[str, Any]]] = [
        ("wijntype", wt, {"tn_cid": CID_ROOT, "tn_fk_kenmerken_wijntype_value": wt})
        for wt in WIJNTYPE_VALUES
    ] + [
        ("color", lbl, {"tn_cid": cid})
        for cid, lbl in ((CID_RED, "red"), (CID_WHITE, "white"), (CID_ROSE, "rose"))
    ]

    def _run_first_pages(key: str) -> list[dict[str, Any]]:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(queries))) as ex:
            return list(
                ex.map(
                    lambda q: tw_fetch_page(
                        key,
                        {**q[2], "tn_ps": page_size, "tn_p": 1, "format": "json"},
                        delay=delay,
                    ),
                    queries,
                )
            )

    try:
        first_pages = _run_first_pages(instance_key)
    except Exception:
        discovered = discover_instance_key()
        if discovered == instance_key:
            raise
        instance_key = discovered
        first_pages = _run_first_pages(instance_key)

    # Fetch all remaining pages (2..nrofpages) across all 9 queries concurrently
    extra_tasks: list[tuple[int, int, dict[str, Any]]] = []
    pages_by_query: dict[int, dict[int, list[dict[str, Any]]]] = {}
    totals_by_query: dict[int, int] = {}

    for idx, ((_kind, _label, base_params), first) in enumerate(zip(queries, first_pages)):
        props = first.get("properties") or {}
        totals_by_query[idx] = int(props.get("nrofitems") or 0)
        nrofpages = int(props.get("nrofpages") or 1)
        pages_by_query[idx] = {1: list(first.get("items") or [])}
        for p in range(2, nrofpages + 1):
            extra_tasks.append((idx, p, {**base_params, "tn_ps": page_size, "tn_p": p, "format": "json"}))

    if extra_tasks:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(extra_tasks))) as ex:
            futs = {
                ex.submit(tw_fetch_page, instance_key, params, delay=delay): (idx, p)
                for idx, p, params in extra_tasks
            }
            for fut in concurrent.futures.as_completed(futs):
                idx, p = futs[fut]
                pages_by_query[idx][p] = list((fut.result() or {}).get("items") or [])

    items_by_id: dict[str, dict[str, Any]] = {}
    wijntypes_by_id: dict[str, list[str]] = {}
    reported_by_wijntype: dict[str, int] = {}
    color_by_id: dict[str, str] = {}
    reported_by_color: dict[str, int] = {}

    for idx, (kind, label, _base_params) in enumerate(queries):
        batch = [it for p in sorted(pages_by_query[idx]) for it in pages_by_query[idx][p]]
        if kind == "wijntype":
            reported_by_wijntype[label] = totals_by_query[idx]
            for it in batch:
                itemno = str(it.get("itemno") or "").strip()
                if not itemno:
                    continue
                if itemno not in items_by_id:
                    items_by_id[itemno] = it
                lst = wijntypes_by_id.setdefault(itemno, [])
                if label not in lst:
                    lst.append(label)
        else:
            reported_by_color[label] = totals_by_query[idx]
            for it in batch:
                itemno = str(it.get("itemno") or "").strip()
                if not itemno:
                    continue
                if itemno not in items_by_id:
                    items_by_id[itemno] = it
                if itemno not in color_by_id:
                    color_by_id[itemno] = label

    records: list[dict[str, Any]] = []
    skipped_non_wine = 0
    skipped_fortified = 0
    skipped_no_price = 0

    for itemno in sorted(items_by_id, key=lambda x: (len(x), x)):
        it = items_by_id[itemno]
        raw_title = (it.get("title") or "").strip()
        if not raw_title:
            continue
        title, title_oos = clean_bovino_title(raw_title)
        if NON_WINE_TITLE_RE.search(title):
            skipped_non_wine += 1
            continue

        attrs = parse_item_attrs(it)
        labels = attrs.get("ae-product-labels") or []
        wt_list = wijntypes_by_id.get(itemno, [])
        color_hint = color_by_id.get(itemno)

        # Pricing (Tweakwise `price` is regular price; `sale_price` is promo price if on offer)
        reg_price = parse_float(it.get("price"))
        sale_price = parse_float((attrs.get("sale_price") or [None])[0])
        studio_orig = parse_float((attrs.get("studio_price_original") or [None])[0])
        studio_cur = parse_float((attrs.get("studio_price") or [None])[0])

        if reg_price is None or reg_price <= 0:
            if studio_cur is not None and studio_cur > 0:
                reg_price = studio_cur
            else:
                skipped_no_price += 1
                continue

        regular_price = round(
            max(reg_price, studio_orig) if (studio_orig and studio_orig > reg_price) else reg_price,
            2,
        )
        has_sale = (
            sale_price is not None
            and sale_price > 0
            and round(sale_price, 2) < regular_price
        )
        if has_sale and sale_price is not None:
            price_eur = round(sale_price, 2)
            promo_price = price_eur
            price_was = regular_price
            is_offer = True
            pct_off = round((1.0 - promo_price / regular_price) * 100)
            discount_desc = f"{pct_off}% korting" if pct_off > 0 else "Aanbieding"
        else:
            price_eur = regular_price
            promo_price = None
            price_was = None
            is_offer = False
            discount_desc = None

        # Wine type classification
        wt_lower = {w.lower() for w in wt_list}
        is_af = (
            "alcoholvrij" in wt_lower
            or any(lbl.lower() == "alcoholvrij" for lbl in labels)
            or detect_alcohol_free(title, wt_list)
        )

        if "versterkt" in wt_lower or "versterkt mousserend" in wt_lower:
            wtype = "fortified"
        elif "mousserend" in wt_lower:
            wtype = "sparkling"
        elif color_hint in ("red", "white", "rose"):
            wtype = color_hint
        else:
            wtype = infer_wine_type("Wijn", wt_list, title)

        if not include_fortified and wtype == "fortified":
            skipped_fortified += 1
            continue

        # Stock / availability (Bovino encodes OOS via prijsopaanvraag=True, hide_cart_button=Ja, or title suffix)
        poa = any(v.lower() == "true" for v in attrs.get("prijsopaanvraag") or [])
        hide_cart = any(v.lower() in ("ja", "true", "1") for v in attrs.get("hide_cart_button") or [])
        coming_soon = any("wordt verwacht" in lbl.lower() for lbl in labels)
        in_stock = not (title_oos or poa or hide_cart or coming_soon)
        if coming_soon:
            availability = "COMING_SOON"
        elif in_stock:
            availability = "AVAILABLE"
        else:
            availability = "OUT_OF_STOCK"

        # Volume & multipack
        size_disp, vol_ml, is_mp = parse_bovino_volume(title, labels)
        is_standard_75cl = bool(
            vol_ml is not None and 700 <= vol_ml <= 760 and not is_mp
        )
        price_per_75cl = (
            round(price_eur * 750.0 / vol_ml, 2) if (vol_ml and vol_ml > 0) else None
        )

        # Metadata
        brand = (it.get("brand") or "").strip() or None
        country = (attrs.get("country") or [None])[0]
        vintage = parse_bovino_vintage(attrs.get("year"), title)
        subs = list(wt_list)
        if color_hint:
            color_nl = {"red": "Rood", "white": "Wit", "rose": "Rosé"}[color_hint]
            if color_nl not in subs:
                subs.append(color_nl)
        category = f"Wijn / {subs[0]}" if subs else "Wijn"

        url = (it.get("url") or "").strip()
        if url.startswith("/"):
            url = BOVINO_BASE + url
        elif not url:
            link = (attrs.get("link") or [""])[0]
            url = (BOVINO_BASE + link) if link.startswith("/") else f"{BOVINO_BASE}/a{itemno}"

        image_url = (it.get("image") or "").strip() or None
        if image_url and image_url.endswith("?tw"):
            image_url = image_url[:-3]

        records.append(
            {
                "store": "bovino",
                "sku": itemno,
                "title": title,
                "brand": brand,
                "producer": brand,
                "category": category,
                "subcategories": subs,
                "wine_type": wtype,
                "is_alcohol_free": is_af,
                "is_multipack": is_mp,
                "size": size_disp,
                "volume_ml": vol_ml,
                "is_standard_75cl": is_standard_75cl,
                "in_stock": in_stock,
                "availability": availability,
                "price_eur": price_eur,
                "regular_price_eur": regular_price,
                "promo_price_eur": promo_price,
                "price_was_eur": price_was,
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
                "origin": country,
                "country": country,
                "region": None,
                "grape": None,
                "vintage": vintage,
                "labels": labels,
                "delivery_desc": (attrs.get("levertijd") or [None])[0],
                "image_url": image_url,
                "product_url": url,
                "_raw": {
                    "item": it,
                    "wijntypes": wt_list,
                    "color_hint": color_hint,
                },
            }
        )

    meta = {
        "include_fortified": include_fortified,
        "tweakwise_instance_key": instance_key,
        "vat_policy": "prices incl. BTW (Dutch consumer webshop, confirmed in bovino.nl FAQ & terms)",
        "reported_by_wijntype": reported_by_wijntype,
        "reported_by_color": reported_by_color,
        "skipped_non_wine": skipped_non_wine,
        "skipped_fortified": skipped_fortified,
        "skipped_no_price": skipped_no_price,
    }
    return records, meta


def main() -> None:
    p = argparse.ArgumentParser(description="Sync Bovino (bovino.nl) wine catalogue")
    p.add_argument(
        "--db",
        default=DEFAULT_STORES_DB,
        help="SQLite DB path (empty to skip DB write)",
    )
    p.add_argument(
        "--no-db",
        action="store_true",
        help="Skip writing to SQLite DB (emit JSON/summary only)",
    )
    p.add_argument("--json-out", help="Optional path to write clean normalized JSON")
    p.add_argument(
        "--no-fortified",
        action="store_true",
        help="Skip Versterkt (Port/Sherry/Madeira/Vermouth) wines",
    )
    p.add_argument("--page-size", type=int, default=1000, help="Tweakwise page size (max 1000)")
    p.add_argument("--workers", type=int, default=4, help="Concurrent page fetch workers")
    p.add_argument("--delay", type=float, default=0.03, help="Per-request delay (seconds)")
    args = p.parse_args()

    use_db = bool(args.db) and not args.no_db
    conn = connect_store_db(args.db) if use_db else None
    run_id = start_sync_run(conn, "bovino") if conn else None
    try:
        records, meta = fetch_bovino_wines(
            include_fortified=not args.no_fortified,
            page_size=min(max(args.page_size, 1), 1000),
            workers=max(args.workers, 1),
            delay=args.delay,
        )
        obs_added = 0
        if conn and run_id is not None:
            obs_added = save_store_snapshot(
                conn, run_id=run_id, store="bovino", records=records
            )
            finish_sync_run(conn, run_id, "ok", len(records), obs_added, meta=meta)

        summary = summarize_records("bovino", records)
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
