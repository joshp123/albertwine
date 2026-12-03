#!/usr/bin/env python3
"""Collect PLUS's public wine aisle with a normal Playwright browser.

Requires Python Playwright and Chromium. A browser challenge or incomplete load
stops the run. --cards accepts previously captured JSONL product arrays.
"""
import argparse
import json
import os
import re
from pathlib import Path

from albertwine.stores.common import (atomic_write_json, detect_alcohol_free, infer_wine_type,
                    parse_multibuy_mechanic, parse_volume_ml, summarize_records)

BASE = "https://www.plus.nl"
URL = BASE + "/producten/wijn-aperitieven"
DATA_ACTION = "/ProductLists/PLP_Content/DataActionGetProductListAndCategoryInfo"


def collect():
    from playwright.sync_api import sync_playwright
    captured = []
    launch_kwargs = {"headless": True}
    chromium_bin = os.environ.get("CHROMIUM_BIN", "").strip()
    if chromium_bin:
        launch_kwargs["executable_path"] = chromium_bin
    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kwargs)
        page = browser.new_page()
        def capture(request):
            if DATA_ACTION in request.url and request.post_data:
                body = json.loads(request.post_data)
                items = body["screenData"]["variables"]["ProductList_All"]["List"]
                if len(items) > len(captured):
                    captured[:] = items
        page.on("request", capture)
        try:
            response = page.goto(URL, wait_until="domcontentloaded", timeout=30000)
            if not response or response.status != 200:
                raise RuntimeError("PLUS did not load; possible challenge")
            page.locator('[data-block="ProductList.ProductItem"]').first.wait_for(timeout=30000)
            reject = page.get_by_role("button", name="Weigeren", exact=True)
            if reject.count() and reject.first.is_visible():
                reject.first.click()
            text = page.locator("body").inner_text()
            match = re.search(r'(\d+)\s+producten', text)
            if not match:
                raise ValueError("Could not find the category count")
            total = int(match.group(1))
            previous, stalled = -1, 0
            for _ in range(200):
                page.evaluate("window.scrollTo(0, 300)")
                page.wait_for_timeout(250)
                page.locator('[id$="ObservedContainer_EndOfProductsList"]').scroll_into_view_if_needed()
                page.wait_for_timeout(2500)
                count = page.locator('[product-index]').count()
                if count >= total:
                    break
                stalled = stalled + 1 if count == previous else 0
                if stalled >= 8:
                    raise RuntimeError(f"PLUS loading stalled at {count} of {total}")
                previous = count
            else:
                raise RuntimeError("PLUS loading did not finish")
            # The last request contains all earlier results; the last page itself
            # is read from visible product cards if no later request was sent.
            extras = page.evaluate("""(known) => {
              const ids = new Set(known);
              return [...document.querySelectorAll('[product-index] [data-block="ProductList.ProductItem"]')].map(c => {
                const sku = c.querySelector('[class*=item__]')?.className.match(/item__(\\d+)/)?.[1];
                return {SKU: sku, Name: c.querySelector('h3')?.innerText,
                  Product_Subtitle: c.querySelector('.plp-item-complementary .OSFillParent')?.innerText,
                  Slug: c.closest('a')?.getAttribute('href')?.replace('/product/',''),
                  ImageURL: c.querySelector('img[data-image]')?.src,
                  OriginalPrice: (c.querySelector('.product-header-price-integer')?.innerText||'')+
                    (c.querySelector('.product-header-price-decimals')?.innerText||''),
                  NewPrice: '0', IsAvailable: !!c.querySelector('button[aria-label^="Voeg toe"]'),
                  Categories: {List: []}, _dom_only: true};
              }).filter(x => x.SKU && !ids.has(x.SKU));
            }""", [x["SKU"] for x in captured])
            items = captured + extras
            if len({x["SKU"] for x in items}) != total:
                raise ValueError(f"Expected {total} unique aisle products, received {len(items)}")
            return items
        finally:
            browser.close()


def is_wine(item):
    if re.search(r'\bcrodino\b', item["Name"], re.I):
        return False
    cats = [x["Name"].lower() for x in (item.get("Categories") or {}).get("List", [])]
    if any(x in ("rode wijn", "witte wijn", "rosé", "mousserend", "alcoholvrije wijn",
                 "kerst port", "kerst witte wijn", "kerst rode wijn", "kerst mousserende wijn",
                 "alcoholvrije kerst", "pasen alcoholvrije wijn", "port", "vermouth") for x in cats):
        return True
    if cats and cats != ["wijn, aperitieven", "slijterij"]:
        return False
    return bool(re.search(r'\b(port|sherry|vermouth|amarone|garnacha|spumante|cava|offley|lillet)\b', item["Name"], re.I))


def normalize(p):
    title = p["Name"].strip()
    cats = [c["Name"] for c in (p.get("Categories") or {}).get("List", [])]
    size = (p.get("Product_Subtitle") or "").removeprefix("Per ")
    volume, pack = parse_volume_ml(size, title)
    pack = pack or ("doos" in (p.get("Slug") or "") and bool(volume and volume > 1500))
    regular = float(p["OriginalPrice"])
    new = float(p.get("NewPrice") or 0)
    price = new if new > 0 else regular
    desc = p.get("PromotionLabel") or p.get("PromotionBasedLabel") or None
    multi, qty, effective = parse_multibuy_mechanic(desc, regular)
    offer = new > 0 and new < regular and not multi
    date = lambda k: p.get(k) if p.get(k) and p[k] != "1900-01-01" else None
    wine_type = "fortified" if re.search(r'\b(offley|lillet)\b', title, re.I) else infer_wine_type("Wijn", cats, title)
    offline_only = bool(p.get("IsOfflineSaleOnly"))
    available_online = bool(p.get("IsAvailable")) and not offline_only
    return {"store": "plus", "sku": p["SKU"], "title": title, "brand": p.get("Brand") or None,
            "category": "Wijn", "subcategories": cats, "wine_type": wine_type,
            "is_alcohol_free": detect_alcohol_free(title, cats), "is_multipack": pack, "size": size or None,
            "volume_ml": volume, "is_standard_75cl": bool(volume and 700 <= volume <= 760 and not pack),
            "in_stock": available_online, "availability": "OFFLINE_ONLY" if offline_only else ("AVAILABLE" if available_online else "UNAVAILABLE"),
            "price_eur": price, "regular_price_eur": regular, "promo_price_eur": price if offer else None,
            "price_was_eur": regular if offer else None,
            "price_per_75cl_eur": round(price * 750 / volume, 2) if volume else None,
            "is_offer": offer, "is_multibuy": multi, "min_qualifying_qty": qty,
            "multibuy_desc": desc if multi else None, "multibuy_effective_unit_eur": effective,
            "discount_desc": desc, "bonus_start_date": date("PromotionStartDate"),
            "bonus_end_date": date("PromotionEndDate"), "bonus_period_desc": None,
            "upcoming_bonus": None, "ean": p.get("EAN") or None, "abv": None, "origin": None,
            "image_url": p.get("ImageURL") or None, "product_url": BASE + "/product/" + p["Slug"],
            "offline_sale_only": offline_only,
            "data_source": "product_card" if p.get("_dom_only") else "product_list"}


def collect_normalized():
    items = collect()
    wines = [normalize(item) for item in items if is_wine(item) and not item.get("CitrusAdId")]
    if not wines:
        raise ValueError("Empty PLUS wine catalogue")
    return wines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json-out", required=True)
    parser.add_argument("--cards", help="JSONL arrays captured from the public aisle")
    args = parser.parse_args()
    if args.cards:
        with open(args.cards, encoding="utf-8") as f:
            items = [item for line in f for item in json.loads(line)]
    else:
        items = collect()
    wines = [normalize(item) for item in items if is_wine(item) and not item.get("CitrusAdId")]
    if not wines or len({x["sku"] for x in wines}) != len(wines):
        raise ValueError("Empty or duplicate wine catalogue")
    summary = summarize_records("plus", wines)
    summary.update(source_url=URL, aisle_products=len(items),
                   dom_only_records=sum(bool(x.get("_dom_only")) for x in items if is_wine(x)))
    atomic_write_json(Path(args.json_out), {"summary": summary, "wines": wines})
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
