# /// script
# dependencies = ["playwright"]
# ///
"""Run with uv run waitrose_uk.py. Requires Playwright WebKit."""

import json
import os
import re
import sys

from playwright.sync_api import sync_playwright

from albertwine.stores.gb.catalogue import fetch, first_match, money, next_data, normalized, parser_for, write_snapshot

STORE = "waitrose_uk"
BASE = "https://www.waitrose.com"
AISLE = f"{BASE}/ecom/shop/browse/groceries/beer_wine_and_spirits"
BROWSE = f"{BASE}/api/content-prod/v2/cms/publish/productcontent/browse/-1?clientType=WEB_APP"
PAGE_SIZE = 48
NON_DRINK_SKUS = {"415470"}  # Guinness NitroSurge pouring device


def listing(page, url):
    category = url.rsplit("/", 1)[-1]
    props = next_data(page, url)
    products = {}
    start = 0
    expected = props["response"]["totalMatches"]
    while start < expected:
        result = fetch(page, BROWSE, {
            "method": "POST",
            "headers": {
                "Authorization": "Bearer unauthenticated",
                "breadcrumb": "wtr-website-browse",
                "Content-Type": "application/json",
            },
            "body": json.dumps({"customerSearchRequest": {"queryParams": {
                "category": props["category"], "size": PAGE_SIZE, "start": start,
                "sortBy": "MOST_POPULAR",
            }}}),
        })
        count = result["productsInResultset"]
        if not count or result["totalMatches"] != expected:
            raise RuntimeError(f"Waitrose {category} changed during pagination at offset {start}")
        for component in result["componentsAndProducts"]:
            product = component.get("searchProduct")
            if product and not product.get("sponsored"):
                products[product["lineNumber"]] = product
        start += count
    if len(products) != expected:
        raise RuntimeError(f"{category}: found {len(products)} of {expected} products")
    print(f"{category}: {expected} catalogue products", flush=True)
    return products


def normalize_product(page, product, category):
    url = f"{BASE}/ecom/products/product/{product['id']}"
    result = fetch(page, url, detail_key="product")
    detail = result["product"]
    contents = detail.get("contents") or {}
    description = contents.get("marketingDescBop") or ""
    address = detail.get("manufacturersAddress") or ""
    origin = next((
        entry["value"] for entry in (contents.get("origins") or [])
        if entry.get("value") and re.search(r"country of origin|brewed in|produced in", entry["name"], re.I)
    ), None)
    if not origin:
        origin = first_match(r"\bbrewed in ((?:[\w -]+, )?(?:England|Scotland|Wales|Ireland|United Kingdom|Italy|Germany|Belgium|Netherlands|Spain|France|Poland|United States|Mexico|Australia|Czech Republic))(?=[.,;–]|$)", description)
    brewer = first_match(r"\bbrewed(?:\s+and\s+\w+)?\s+by\s*:?\s*([^,\n]+)", address)
    abv = (detail.get("alcoholDetails") or {}).get("percentByVolume")
    price = money(product.get("displayPrice"))
    promotions = product.get("promotions") or []
    was = next((money(p["wasDisplayPrice"]) for p in promotions if p.get("wasDisplayPrice")), None)
    regular = was if was is not None else product["currentSaleUnitPrice"]["price"]["amount"]
    labels = [p["promotionDescription"] for p in promotions if p.get("promotionDescription")]
    return normalized(
        store=STORE, sku=product["lineNumber"], title=product["name"], brand=product.get("brand") or "",
        category=category, size=product.get("size") or "",
        abv=float(abv) if abv is not None else None, origin=origin, brewer=brewer,
        in_stock=bool(price is not None and not product.get("markedForDelete") and not
                      (product.get("outOfStock") or detail.get("outOfStock"))),
        price=price, regular=float(regular), was=was,
        offer=", ".join(dict.fromkeys(labels)) or None, image=product.get("thumbnail"),
        url=result.get("canonical") or url,
        alcohol_free=any(t.get("name") == "No alcohol" for t in product.get("productTags", [])),
    )


def collect(*, browser_name=None):
    chosen = (
        browser_name
        or os.environ.get("WAITROSE_BROWSER", "").strip()
        or ("firefox" if (sys.platform.startswith("linux") or os.environ.get("PLAYWRIGHT_BROWSERS_PATH")) else "webkit")
    )
    with sync_playwright() as playwright:
        engine = playwright.firefox if chosen == "firefox" else playwright.webkit
        with engine.launch() as browser:
            page = browser.new_page()
            counts = {}
            unique = {}
            for category, path in [
                ("beer", "beer"), ("cider", "cider"),
                ("beer", "beer/low_and_alcohol_free_beer"),
            ]:
                products = listing(page, f"{AISLE}/{path}")
                counts[path] = len(products)
                for sku, product in products.items():
                    unique.setdefault(sku, (product, category))
            beers = [normalize_product(page, product, category)
                     for sku, (product, category) in unique.items() if sku not in NON_DRINK_SKUS]
    return beers, counts, unique


def main():
    parser = parser_for(STORE)
    parser.add_argument("--browser", choices=("webkit", "firefox"), default="webkit")
    args = parser.parse_args()
    beers, counts, unique = collect(browser_name=args.browser)
    write_snapshot(args.output, STORE, {
        "category_counts": counts,
        "inventory_scope": "Waitrose.com online grocery listings without a postcode or booked slot",
        "catalogue_count": len(unique),
        "excluded_non_drink_skus": sorted(NON_DRINK_SKUS.intersection(unique)),
    }, beers)


if __name__ == "__main__":
    main()
