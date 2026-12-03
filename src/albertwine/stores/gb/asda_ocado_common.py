"""Normalize Asda and Ocado listing captures and run their Chromium collectors."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

AMOUNT = r"(\d+(?:\.\d+)?)\s*(ml|cl|litres?|lt|l)\b"
MULTIPACK = r"\b(\d+)\s*[x×]\s*" + AMOUNT


def number(value):
    match = re.match(r"^\s*(\d+(?:[.,]\d+)?)", str(value))
    return float(match[1].replace(",", ".")) if match else None


def pack(size, title):
    if re.fullmatch(r"\d+\s*[x×]\s*\d{2,4}", size, re.I):
        size += "ml"

    def ml(amount, unit):
        return round(float(amount) * {"ml": 1, "cl": 10}.get(unit.lower(), 1000))

    for value in (size, title):
        if match := re.search(MULTIPACK, value, re.I):
            return int(match[1]), ml(match[2], match[3])
    for value in (size, title):
        if match := re.search(AMOUNT, value, re.I):
            return 1, ml(match[1], match[2])
    return 1, None


def normalize(store, raw):
    price = number(raw["price"])
    previous = number(raw.get("previous"))
    if price is None or price <= 0:
        raise ValueError(f"Invalid price for {raw['sku']}")
    title = raw["title"]
    category = raw["category"]
    details = raw.get("details") or {}
    size = raw.get("size") or details.get("size") or ""
    count, unit_ml = pack(size, title)
    volume = count * unit_ml / 1000 if unit_ml else None
    if count < 1 or unit_ml == 0:
        raise ValueError(f"Invalid volume for {raw['sku']}")
    abv = number(details.get("abv"))
    if abv is None and (match := re.search(r"\b(\d{1,2}(?:\.\d+)?)\s*%", title)):
        abv = float(match[1])
    elif abv is not None and abv > 100:
        abv = None
    alcohol_free = abv <= 0.5 if abv is not None else bool(re.search(
        r"alcohol[ -]free|non[ -]alcoholic|alkoholfrei|\b0\.0\s*%", title, re.I
    ) or re.search(r"/\s*Alcohol Free$|^No & Low Alcohol Beer$", category, re.I))
    # Multi-buy promotions retain the shelf price of a single pack.
    return {
        "store": store, "sku": str(raw["sku"]), "title": title, "brand": raw.get("brand") or "",
        "category": category, "is_alcohol_free": alcohol_free, "pack_count": count,
        "unit_ml": unit_ml, "volume_l": volume, "size": size, "abv": abv,
        "origin": details.get("origin") or None, "brewer": details.get("brewer") or None,
        "in_stock": raw["in_stock"], "price_gbp": price, "regular_price_gbp": previous or price,
        "price_was_gbp": previous,
        "gbp_per_litre": round(price / volume, 2) if volume else number(raw.get("retailer_per_litre")),
        "is_offer": bool(previous or raw.get("offer")), "discount_desc": raw.get("offer") or None,
        "image_url": details.get("image") or raw.get("image") or None,
        "product_url": details.get("url") or raw.get("url") or None,
    }


def normalize_capture(store, capture):
    unique = {}
    meta = dict(capture["meta"])
    for raw in capture["rows"]:
        if error := raw.get("details", {}).get("error"):
            meta.setdefault("detail_errors", {})[raw["sku"]] = error
        unique[raw["sku"]] = normalize(store, raw)
    if not unique:
        raise RuntimeError(f"{store}: empty catalogue")
    beers = list(unique.values())
    return beers, {**meta, "sku_count": len(beers)}


def save(store, capture, output):
    beers, meta = normalize_capture(store, capture)
    snapshot = {
        "store": store,
        "fetched_at": capture.get("fetched_at") or datetime.now(timezone.utc).isoformat(),
        "meta": meta, "beers": beers,
    }
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(snapshot, file, indent=2, ensure_ascii=False, allow_nan=False)
            file.write("\n")
            file.flush()
            temporary.replace(output)
        finally:
            temporary.unlink(missing_ok=True)
    print(f"{store}: {len(beers)} SKUs → {output}")


def main(store, scrape):
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / f"{store}.json")
    parser.add_argument("--capture", type=Path, help="Normalize a capture collected in a separate Chromium tab.")
    parser.add_argument("--channel", default="chromium", help="Playwright browser channel.")
    parser.add_argument("--executable-path", help="Path to Chromium/Chrome executable.")
    parser.add_argument("--headed", action="store_true", help="Launch headed browser (e.g. under xvfb-run).")
    parser.add_argument("--cdp", help="Connect to an existing Chromium/Chrome browser via CDP URL.")
    args = parser.parse_args()
    if args.capture:
        capture = json.loads(args.capture.read_text())
    else:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            if args.cdp:
                browser = playwright.chromium.connect_over_cdp(args.cdp)
                context = browser.contexts[0]
                page = context.new_page()
                try:
                    capture = scrape(page)
                finally:
                    page.close()
            else:
                launch_kwargs = {"headless": not args.headed}
                if args.executable_path:
                    launch_kwargs["executable_path"] = args.executable_path
                elif args.channel:
                    launch_kwargs["channel"] = args.channel
                if args.headed:
                    launch_kwargs["args"] = ["--disable-blink-features=AutomationControlled", "--no-sandbox"]
                browser = playwright.chromium.launch(**launch_kwargs)
                try:
                    capture = scrape(browser.new_page(viewport={"width": 1280, "height": 800}))
                finally:
                    browser.close()
    save(store, capture, args.output)


def visit(page, url):
    response = page.goto(url, wait_until="domcontentloaded")
    title = page.title()
    if (response is None or response.status >= 400 or response.header_value("x-amzn-waf-action")
            or re.search(r"attention required|just a moment|access denied|verify you", title, re.I)):
        raise RuntimeError(f"{url}: HTTP {response.status if response else 'unknown'} {title}")
