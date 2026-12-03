# /// script
# dependencies = ["playwright"]
# ///
"""Run with uv run ms_uk.py. Requires Playwright Chromium or --channel chrome."""

import os
import re
from urllib.parse import urlencode, urljoin

from playwright.sync_api import sync_playwright

from albertwine.stores.gb.catalogue import fetch, first_match, money, next_data, normalized, parser_for, write_snapshot

STORE = "ms_uk"
BASE = "https://www.marksandspencer.com"
AISLE = f"{BASE}/food/l/drinks/alcoholic-drinks"
IMAGE = "https://assets.digitalcontent.marksandspencer.app/image/upload/w_420,q_auto,f_auto/"
POSTCODE = "SE1 7ND"
FOODHALL = "SOUTHBANK PLACE"

# The product text omits these pack labels. Tie them to the exact image asset
# so a replacement pack falls back to the live page data.
PACK_LABELS = {
    "dc25ad04bc6424e4e19377627199f8c1.jpg": ("4x330ml", 5.3, None, "Vocation Brewery"),
    "88d0760bd5594ee2d83b1aa25f1e0166.jpg": ("4x330ml", 4.9, "Bavaria, Germany", "ABK Brewery"),
    "1e1bc3c480e3bb1d6b34c4f4ecd4451e.jpg": ("4x330ml", 4.8, None, None),
    "0995a9761d34c1426165bc9def93a3d1.jpg": ("4x330ml", 4.5, None, None),
    "f62dcf676d8f70a01aaa4fc4358443a9.jpg": ("6x330ml", None, None, None),
    "f4bbb0d10ce711a06b6957cdf186cd9f.jpg": ("4x440ml", 5.0, "Brabant", "Haacht Brewery"),
    "3592f04d38c5eeb9db9cb42d43e3f172.jpg": ("4x330ml", None, None, "Rye River Brewing Co."),
}
PLACE = r"(?-i:[A-Z])[\w'-]*(?: (?-i:[A-Z])[\w'-]*)*"


def product_details(product, description):
    abv = first_match(
        r"\b(\d+(?:\.\d+)?)\s*%\s*(?:a\.?b\.?v\.?|alcohol|(?:ipa|lager|cider|beer|stout)\b)",
        description,
    ) or first_match(r"\b(?:abv|alcohol by volume)\s*:?\s*(\d+(?:\.\d+)?)\s*%", description)
    origin = first_match(
        rf"\b(?:brewed|produced|made)(?: by)? in (?:the (?:heart of )?)?({PLACE}(?:, {PLACE}(?=[.;]|$))?)",
        description,
    )
    if origin == "UK":
        origin = "United Kingdom"
    if not origin and "Spanish-brewed" in description:
        origin = "Spain"
    brewer = first_match(
        r"\bin collaboration with (?:[\w -]+-based Brewery, )?"
        r"((?-i:[A-Z])[^,.;]+)", description,
    ) or first_match(
        r"\b(?:brewed(?: in [^,.;]+)? by|at the award-winning) "
        r"(?:(?:the esteemed|the masters at) )?((?-i:[A-Z])[^,.;]+?)(?= in |[,.;]|$)",
        description,
    )
    size = product.get("weight") or ""
    pack = PACK_LABELS.get(product["imageUrl"])
    if pack:
        size, pack_abv, pack_origin, pack_brewer = pack
        abv = abv or pack_abv
        origin = origin or pack_origin
        brewer = pack_brewer or brewer
    return size, float(abv) if abv is not None else None, origin, brewer



def select_store(page):
    next_data(page, f"{AISLE}/beer")
    for name in ("Reject all", "Reject all cookies", "Accept all cookies"):
        button = page.get_by_role("button", name=name, exact=True)
        if button.is_visible():
            button.click()
            break
    page.get_by_role("button", name="Select your store").click()
    location = page.locator("#searchTextInput")
    location.fill(POSTCODE)
    location.press("Enter")
    page.get_by_text(FOODHALL, exact=False).last.wait_for()
    page.get_by_role("button", name="Select Store", exact=True).click()
    page.get_by_text(FOODHALL, exact=True).first.wait_for()
    page.get_by_text(re.compile(r"^£\d+\.\d{2}$")).first.wait_for()


def listing(page, category, category_id):
    products = {}
    number = 1
    while True:
        query = urlencode({"categoryId": category_id, "page": number})
        data = fetch(page, f"{BASE}/food/_data/api/fetch-plp?{query}")
        pagination = data["pagination"]
        for group in data["productLists"].values():
            for product in group:
                products[product["id"]] = product
        if number >= pagination["totalPages"]:
            break
        number += 1
    total = pagination["totalItems"]
    if len(products) != total:
        raise RuntimeError(f"{category}: found {len(products)} of {total} products")
    print(f"{category}: {total} catalogue products", flush=True)
    return products, total


def normalize_product(page, product, category):
    url = urljoin(BASE, product["seoUrl"])
    result = fetch(page, url, detail_key="viewModel")
    detail = result["product"]
    description = " ".join(filter(None, (detail.get("description"), detail.get("descriptionExpanded"))))
    size, abv, origin, brewer = product_details(product, description)
    prices = re.findall(r"£\s*(\d+(?:\.\d+)?)", product.get("price") or "")
    if len(prices) > 1:
        raise ValueError(f"Unexpected M&S price for {product['id']}: {product['price']}")
    price = money(product.get("price"))
    stock = (product.get("stockLevelIndicator") or {}).get("trackingValue")
    offer = ", ".join(label.get("text", "") for label in product["labels"] if isinstance(label, dict) and label.get("text")) or None
    return normalized(
        store=STORE, sku=product["id"], title=product["title"],
        brand=product["brand"] or "M&S", category=category, size=size, abv=abv, origin=origin, brewer=brewer,
        in_stock=stock in {"in_stock", "low_stock"}, price=price, regular=price,
        was=None, offer=offer, image=urljoin(IMAGE, product["imageUrl"]) if product["imageUrl"] else None,
        url=url, description=description,
    )


def collect(*, executable_path=None, channel=None):
    launch_kwargs = {}
    exe = executable_path or os.environ.get("CHROMIUM_BIN", "").strip()
    if exe:
        launch_kwargs["executable_path"] = exe
    elif channel:
        launch_kwargs["channel"] = channel
    with sync_playwright() as playwright, playwright.chromium.launch(**launch_kwargs) as browser:
        page = browser.new_page()
        select_store(page)
        categories = {}
        unique = {}
        for category, path in [
            ("beer", "beer"), ("cider", "cider"),
            ("beer", "beer/no-and-low-alcohol-beer"),
        ]:
            url = f"{AISLE}/{path}"
            category_id = fetch(page, url, detail_key="viewModel")["product"]["categoryId"]
            products, categories[path] = listing(page, path, category_id)
            for sku, product in products.items():
                if sku not in unique or (not unique[sku][0]["price"] and product["price"]):
                    unique[sku] = product, category
        if not any(product["price"] for product, _ in unique.values()):
            raise RuntimeError(f"M&S returned no shelf prices for {FOODHALL}")

        beers, unpriced = [], []
        for product, category in unique.values():
            row = normalize_product(page, product, category)
            (beers if row["price_gbp"] is not None else unpriced).append(row)
    return beers, categories, unique, unpriced


def main():
    parser = parser_for(STORE)
    parser.add_argument("--channel", help="Browser channel, e.g. chrome")
    parser.add_argument("--executable-path", help="Path to Chromium/Chrome executable")
    args = parser.parse_args()
    beers, categories, unique, unpriced = collect(
        executable_path=args.executable_path,
        channel=args.channel,
    )
    write_snapshot(args.output, STORE, {
        "store_name": FOODHALL, "store_postcode": POSTCODE,
        "category_counts": categories, "catalogue_count": len(unique),
        "unpriced_count": len(unpriced),
        "unpriced_products": unpriced,
    }, beers)


if __name__ == "__main__":
    main()
