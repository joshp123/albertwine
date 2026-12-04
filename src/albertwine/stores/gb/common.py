"""Snapshot normalization and browser runner shared by the UK grocery collectors."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
import json
import math
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
import threading
from typing import Iterator

_XVFB_LOCK = threading.Lock()
_XVFB_IN_USE: set[int] = set()


@contextmanager
def xvfb_display() -> Iterator[int]:
    """Reserve a free Xvfb display number so concurrent Chrome collectors never race on `xvfb-run -a`."""
    base = 100 + (os.getpid() % 400)
    chosen: int | None = None
    with _XVFB_LOCK:
        for offset in range(500):
            cand = base + offset
            if cand in _XVFB_IN_USE:
                continue
            if Path(f"/tmp/.X{cand}-lock").exists() or Path(f"/tmp/.X11-unix/X{cand}").exists():
                continue
            _XVFB_IN_USE.add(cand)
            chosen = cand
            break
    if chosen is None:
        raise RuntimeError("No free Xvfb display number available")
    try:
        yield chosen
    finally:
        with _XVFB_LOCK:
            _XVFB_IN_USE.discard(chosen)


MEASURE = r"(\d+(?:[.,]\d+)?)\s*(ml|cl|litres?|liters?|ltr|l)\b"
PACK_BY_UNIT = re.compile(r"(?<![\d.])(\d+)\s*[x×]\s*" + MEASURE, re.I)
UNIT_MEASURE = re.compile(MEASURE, re.I)
PACK_COUNT = re.compile(r"\b(?:pack of\s+(\d+)|(\d+)\s*(?:pack|cans|bottles)\b|x\s*(\d+)\b)", re.I)
ABV = re.compile(r"(?<![\d.])(\d{1,2}(?:[.,]\d+)?)\s*%\s*(?:a\.?b\.?v\.?)?", re.I)
ALCOHOL_FREE = re.compile(r"\b(?:alcohol[ -]free|zero[ -]alcohol|non[ -]alcoholic|no alcohol)\b|\b0[.,]0\b", re.I)


def single_pack_price(text, fallback):
    match = re.fullmatch(
        r"\s*£(\d+(?:\.\d+)?)\s+(?:(?:Save \d+(?:/\d+|%)|Half Price)\s+)?Clubcard Price\s*",
        text, re.I,
    )
    return float(match[1]) if match else fallback


def millilitres(amount, unit):
    scale = {"ml": 1, "cl": 10}.get(unit.lower(), 1000)
    return round(Decimal(amount.replace(",", ".")) * scale)


def pack(title, shelf_price, unit_price, unit):
    # Multipack expressions may appear anywhere in the title (e.g. “Stella 18 x 440ml Artois”).
    match = PACK_BY_UNIT.search(title)
    if match:
        count, amount, measure = match.groups()
        count, ml = int(count), millilitres(amount, measure)
        return count, ml or None, count * ml / 1000 if ml else None

    count_match = PACK_COUNT.search(title)
    count = int(next(group for group in count_match.groups() if group)) if count_match else 1
    amounts = list(UNIT_MEASURE.finditer(title))
    if len(amounts) == 1:
        ml = millilitres(*amounts[0].groups())
        if ml and shelf_price and unit_price and unit in {"litre", "ltr"}:
            if count > 1 and ml >= 1000 and ml % count == 0:
                # Some titles give case volume. Use the shelf £/L to distinguish the two forms.
                if abs(shelf_price / (ml / 1000) - unit_price) < 0.011:
                    ml //= count
            elif not count_match:
                possible = [n for n in range(1, 49)
                            if abs(shelf_price / (ml * n / 1000) - unit_price) < 0.011]
                if len(possible) == 1:
                    count = possible[0]
        return count, ml or None, count * ml / 1000 if ml else None

    # A missing measure remains unknown unless shelf price and rounded £/L uniquely
    # identify a standard package size. Never store the raw price ratio as a volume.
    if shelf_price and unit_price and unit in {"litre", "ltr"} and not amounts:
        sizes = (200, 250, 275, 300, 330, 355, 375, 400, 440, 500, 550, 568, 600, 620,
                 650, 660, 700, 750, 1000, 1500, 2000)
        possible = [ml for ml in sizes if abs(shelf_price / (ml * count / 1000) - unit_price) < 0.0051]
        if len(possible) == 1:
            ml = possible[0]
            return count, ml, count * ml / 1000
    return count, None, None


def normalize(store, p, current, regular, was, descriptions):
    if current is None or regular is None or not all(math.isfinite(x) and x > 0 for x in (current, regular)):
        raise ValueError(f"Invalid GBP price for {store} {p['id']}: {current}, {regular}")
    title = p["title"]
    count, ml, volume = pack(title, p.get("price"), p.get("unitPrice"), p.get("unit"))
    abv_match = ABV.search(title)
    abv = float(abv_match[1].replace(",", ".")) if abv_match else None
    category = p.get("category") or "Beer & Cider"
    alcohol_free = abv == 0 or bool(ALCOHOL_FREE.search(title)) or category.lower() == "no alcohol"
    if abv is None and re.search(r"(?<!\d)0[.,]0\b", title):
        abv = 0.0
    return {
        "store": store, "sku": str(p["id"]), "title": title,
        "brand": p.get("brand") or "", "category": category,
        "is_alcohol_free": alcohol_free, "pack_count": count, "unit_ml": ml, "volume_l": volume,
        "size": (f"{count}×{ml}ml" if count > 1 else f"{ml}ml") if ml else "",
        "abv": abv, "origin": p.get("origin"), "brewer": p.get("brewer"),
        "in_stock": p["inStock"] is True, "price_gbp": float(current), "regular_price_gbp": float(regular),
        "price_was_gbp": float(was) if was is not None else None,
        "gbp_per_litre": round(current / volume, 2) if volume else None,
        "is_offer": bool(descriptions), "discount_desc": ", ".join(dict.fromkeys(descriptions)) or None,
        "image_url": p.get("image"), "product_url": p.get("url"),
    }


def browser_data(url, collect, cdp, channel):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        if cdp:
            browser = playwright.chromium.connect_over_cdp(cdp)
            context = browser.contexts[0]
        else:
            browser = playwright.chromium.launch(channel=channel)
            context = browser.new_context()
        page = context.new_page()
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=30000)
            if response is None or not response.ok:
                status = response.status if response is not None else "No response"
                raise RuntimeError(f"{status} {url}: {page.title()}")
            return page.evaluate(collect, {"url": url})
        finally:
            page.close()
            if not cdp:
                browser.close()


def normalize_sources(store, sources, convert):
    meta = {
        "sources": [], "excluded_non_drinks": [], "excluded_unpriced": [], "marketplace_skus": [],
        "price_basis": "One pack, including an available single-pack loyalty price. Multi-buys are descriptive.",
        "availability_scope": "Anonymous online catalogue without a selected delivery postcode.",
    }
    beers = {}
    for source in sources:
        items = [p for page in source["pages"] for p in page]
        unique = {p["id"] for p in items}
        meta["sources"].append({
            "url": source["url"], "listed_total": source["total"],
            "pages": len(source["pages"]), "rows": len(items), "unique_skus": len(unique),
        })
        min_expected = max(1, int(source["total"] * 0.95))
        if len(unique) < min_expected:
            raise ValueError(f"{source['url']} lists {source['total']} items, retrieved {len(unique)} distinct SKUs")
        for p in items:
            if p["id"] in beers:
                continue
            if p.get("price") is None or p["price"] <= 0:
                meta["excluded_unpriced"].append({"sku": p["id"], "title": p["title"]})
                continue
            title = p["title"]
            equipment = re.search(r"\b(?:beer dispenser|beer carrier box|beer socks)\b", title, re.I)
            device = re.search(r"\bnitrosurge device\b", title, re.I) and not UNIT_MEASURE.search(title)
            other_food = re.search(r"\b(?:honey mead|flapjacks)\b", title, re.I)
            if equipment or device or other_food:
                meta["excluded_non_drinks"].append({"sku": p["id"], "title": p["title"]})
                continue
            item = convert(p)
            beers[p["id"]] = item
            if p.get("marketplace"):
                meta["marketplace_skus"].append(item["sku"])
    if not beers:
        raise ValueError(f"{store} returned no priced beer or cider")
    return list(beers.values()), meta


def run(store, url, collect, convert):
    parser = argparse.ArgumentParser(description=f"Save a {store} beer and cider snapshot.")
    browser = parser.add_mutually_exclusive_group()
    browser.add_argument("--browser-js", action="store_true", help="Print the expression for an open retailer tab.")
    browser.add_argument("--input", type=Path, help="Normalize collected JSON. Use - for stdin.")
    browser.add_argument("--cdp", help="Connect to an existing Chromium browser via its CDP URL.")
    parser.add_argument("--channel", default="chrome", help="Playwright browser channel (default: chrome).")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / f"{store}.json")
    args = parser.parse_args()
    if args.browser_js:
        print(f"({collect})({json.dumps({'url': url})})")
        return
    if args.input == Path("-"):
        sources = json.load(sys.stdin)
    elif args.input:
        sources = json.loads(args.input.read_text())
    else:
        sources = browser_data(url, collect, args.cdp, args.channel)

    beers, meta = normalize_sources(store, sources, convert)
    snapshot = {
        "store": store, "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "meta": meta, "beers": beers,
    }
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.output.parent, delete=False) as temp:
        temp_path = Path(temp.name)
        try:
            json.dump(snapshot, temp, ensure_ascii=False, allow_nan=False, indent=2)
            temp.write("\n")
            temp.flush()
            temp_path.replace(args.output)
        finally:
            temp_path.unlink(missing_ok=True)
    print(f"{store}: {len(beers)} SKUs written to {args.output}")
