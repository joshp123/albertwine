"""Makro NL's anonymous branch catalogue. Quote the cheapest in-stock branch
for the smallest available pack, with Amsterdam first when prices tie.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable, Iterable, Iterator
from urllib.error import HTTPError
from urllib.parse import urlencode

from albertwine.stores.common import AMSTERDAM_TZ, http_request, parse_volume_ml, select_refresh_skus

BASE = "https://producten.makro.nl"
CENT = Decimal("0.01")
# Makro assigns a merchandise group even when an article has no web category.
GROUP_TYPES = {
    "RODE WIJN": "red", "WITTE WIJN": "white", "ROSÉ WIJN": "rose",
    "MOUSSEREND WIT": "sparkling", "MOUSSEREND ROOD": "sparkling",
    "MOUSSEREND ROSÉ": "sparkling", "OVERIG MOUSSEREND": "sparkling",
    "VERSTERKTE WIJN": "fortified", "VERMOUTH": "fortified",
    "OVERIGE WIJN": "other", "ALCOHOLVRIJE WIJN": "other",
}


def _fetch(path: str, **params: Any) -> bytes:
    url = f"{BASE}/{path}"
    if params:
        url += "?" + urlencode(params, doseq=True)
    try:
        return http_request(url, max_retries=1)
    except HTTPError as exc:
        if exc.code < 500:
            raise
        time.sleep(5)
        return http_request(url, max_retries=1)


def _get(path: str, **params: Any) -> dict[str, Any]:
    return json.loads(_fetch(path, **params))


# Bound both live requests and queued work. On throttling, stop issuing requests
# and let the CLI retain the last successful snapshot.
WORKERS = 6
BATCH_SIZE = 40  # Maximum accepted by the public detail endpoint.


def _parallel(jobs: Iterable[Any], fetch: Callable[..., Any]) -> Iterator[Any]:
    jobs = iter(jobs)
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        pending = set()
        while True:
            while len(pending) < WORKERS:
                job = next(jobs, None)
                if job is None:
                    break
                pending.add(pool.submit(fetch, *job))
            if not pending:
                return
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                yield future.result()


def _catalogue(stores: str) -> dict[str, set[str]]:
    """One search across the branches returns the union and each SKU's stores.
    Search caps each query at 3,000 hits. Reconcile all pages with the root total.
    """
    def page(prefix: str, number: int) -> tuple[str, dict]:
        data = _get("searchdiscover/articlesearch/search", storeId=stores, country="NL",
                    language="nl-NL", query=prefix + "*", rows=1000, page=number)
        return prefix, data

    result = {}
    counts = {}
    jobs = [("", 1)]
    while jobs:
        more = []
        for prefix, data in _parallel(jobs, page):
            pages = data["totalPages"]
            if data["page"] == 1:
                counts[prefix] = data["amount"]
                if pages > 3:
                    if len(prefix) >= 16:
                        raise ValueError(f"Makro search did not narrow for {prefix}")
                    more.extend(((prefix or "BTY-X") + digit, 1) for digit in "0123456789")
                    continue
                more.extend((prefix, p) for p in range(2, pages + 1))
            for sku in data["resultIds"]:
                listed = set(data["results"][sku]["stores"])
                if not listed or not sku.startswith(prefix) or sku in result:
                    raise ValueError(f"Inconsistent Makro search for {sku}")
                result[sku] = listed
        jobs = more
    if not result or any(sum(s.startswith(p) for s in result) != n for p, n in counts.items()):
        raise ValueError("Incomplete Makro catalogue")
    return result


def _wine_category(variant: dict[str, Any]) -> dict[str, Any]:
    return next((category for category in variant["categories"] if any(
        level["id"] in {"wine", "portSherryAndVermouth", "wineNonAlcohol"}
        for level in category["levels"]
    )), {})


def _offer(price: dict[str, Any]) -> dict[str, Any]:
    """Keep quantity discounts separate from the price of one sale unit."""
    labels = price.get("promotionLabels") or {}
    was = price.get("grossStrikeThrough")
    result = {"is_offer": bool(was), "price_was_eur": was,
              "regular_price_eur": was or price["finalPrice"]}
    period = labels.get("promotion") or {}
    for deal in (price.get("dnrInfo") or {}).values():
        tiers = []
        if deal["logic"] == "QD" and deal.get("type") == "002":
            tiers = sorted((int(float(q)), float(v["value"])) for q, v in deal["levels"].items())
        match = re.match(r"(\d+)\s*=\s*(\d+)\b", deal["name"]) if deal["logic"] == "ML" else None
        if tiers:
            qty, pct = tiers[0]
            # Makro displays the discounted net unit price rounded to cents.
            net = Decimal(str(price["netPrice"])) * (1 - Decimal(str(pct)) / 100)
            effective = net.quantize(CENT, rounding=ROUND_HALF_UP) * (1 + Decimal(str(price["vatPercent"])))
            desc = ", ".join(f"{n}+ units: {off:g}% off" for n, off in tiers)
        elif match:
            qty, pay = map(int, match.groups())
            effective = Decimal(str(price["finalPrice"])) * pay / qty
            desc = f"Buy {qty}, pay for {pay}"
        else:
            one_unit = (deal.get("levels") or {}).get("1.00") or {}
            if deal["logic"] == "LD" and deal.get("type") == "002" and one_unit.get("value"):
                result["discount_desc"] = f'{float(one_unit["value"]):g}% off'
            else:
                result["discount_desc"] = deal["name"]
            continue
        if "KIES EN MIX" in deal["name"].upper():
            desc += " (mix and match)"
        result.update(is_offer=True, is_multibuy=True, min_qualifying_qty=qty, multibuy_desc=desc,
                      discount_desc=desc, multibuy_effective_unit_eur=float(effective.quantize(CENT, rounding=ROUND_HALF_UP)))
        period = deal
        break
    for field in ("start", "end"):
        if period.get(field):
            day = datetime.fromisoformat(period[field].replace("Z", "+00:00")).astimezone(AMSTERDAM_TZ)
            # Makro uses year 2949 for permanent bulk pricing.
            if day.year < 2900:
                result[f"bonus_{field}_date"] = day.date().isoformat()
    return result


def _listing(
    variant: dict[str, Any], bundle: dict[str, Any], price: dict[str, Any], city: str,
) -> dict[str, Any]:
    ids = bundle["bundleId"]
    count = int(bundle["bundleSize"])
    title = bundle["description"]
    content = (bundle.get("contentData") or {}).get("netContentVolume") or {}
    volume, multi = parse_volume_ml(None, title)
    if content.get("uom") == "ML" and content.get("value"):
        volume = round(content["value"] * count)
    elif volume and count > 1 and not multi:
        volume *= count
    size = f"{volume} ml" if volume else None
    if volume and count > 1:
        size = f"{count} x {volume // count} ml"
    if count == 1 and not multi:
        title = re.sub(r"\s+\d+(?:[.,]\d+)?\s*(?:ml|cl|l)\s*$", "", title, flags=re.I)
    category = _wine_category(variant)
    group = variant["group"]["mainGroupName"]
    levels = category.get("levels", [])
    path = [level["id"] for level in levels]
    wine_type = next((x for x in path if x in {"red", "white", "rose", "sparkling"}),
                     GROUP_TYPES.get(group, "other"))
    if "portSherryAndVermouth" in path:
        wine_type = "fortified"
    country = levels[4]["displayName"] if "wine" in path and len(levels) > 4 else None
    gtins = bundle.get("gtins") or []
    return {
        "store": "makro", "sku": ids["bettyVariantId"], "title": title,
        "brand": (bundle.get("brandInfo") or {}).get("displayBrandName") or bundle.get("brandName"),
        "category": category.get("name") or group, "wine_type": wine_type,
        "country": country if country != "Overig" else None,
        "is_alcohol_free": "wineNonAlcohol" in path or group == "ALCOHOLVRIJE WIJN", "is_multipack": count > 1 or multi,
        "size": size, "volume_ml": volume, "in_stock": True, "price_branch": city,
        "price_eur": price["finalPrice"], **_offer(price),
        "ean": gtins[0]["number"] if gtins else None, "image_url": bundle.get("imageUrl"),
        "product_url": f"{BASE}/shop/pv/{ids['articleNumber']}/{ids['variantNumber']}/{ids['bundleNumber']}",
    }


# The public API supports field projection. Price and stock calls don't need
# descriptions, packaging images, supplier details or the rest of the PDP.
TAXONOMY = ["variants.group.mainGroupName", "variants.categories.levels.id"]
PACK_FIELDS = [*TAXONOMY, "variants.bundles.bundleSize"]
PRICE = "variants.bundles.stores.sellingPriceInfo."
PRICE_FIELDS = [PRICE + field for field in ("valid", "currency", "finalPrice")]
QUOTE_FIELDS = [*PRICE_FIELDS, "variants.bundles.availability", "variants.bundles.bundleSize"]
IDENTITY_FIELDS = [
    "variants.categories", "variants.group.mainGroupName",
    *("variants.bundles." + field for field in (
        "bundleId", "bundleSize", "description", "contentData.netContentVolume",
        "brandInfo.displayBrandName", "brandName", "gtins", "imageUrl",
    )),
]
OFFER_FIELDS = [*PRICE_FIELDS, "variants.bundles.availability", *(PRICE + field for field in (
        "netPrice", "vatPercent", "grossStrikeThrough", "dnrInfo", "promotionLabels",
    ))]


def _batches(ids: Iterable[str]) -> Iterator[list[str]]:
    ordered = sorted(ids)
    for i in range(0, len(ordered), BATCH_SIZE):
        yield ordered[i:i + BATCH_SIZE]


def _variants(stores: str, ids: list[str], fields: list[str], *, prices: bool = False) -> dict:
    options = {"failOnError": "price"} if prices else {"noPrices": "true"}
    data = _get("evaluate.article.v1/betty-variants", storeIds=stores, ids=ids,
                country="NL", locale="nl-NL", attribute=fields, **options)
    variants = {article + number: variant for article, record in data["result"].items()
                for number, variant in record["variants"].items()}
    if set(ids) != variants.keys():
        raise ValueError("Incomplete Makro product details")
    return variants


def _available(bundle: dict) -> bool:
    status = bundle["availability"]
    if status not in {"AVAILABLE", "LIMITED", "UNAVAILABLE"}:
        raise ValueError(f"Unknown Makro stock status {status!r}")
    return status != "UNAVAILABLE"


def _price(bundle: dict, branch: str) -> dict | None:
    price = bundle["stores"][branch]["sellingPriceInfo"]
    if not price or not price["valid"] or price["currency"] != "EUR" or not price["finalPrice"]:
        return None
    return price


def _quotes(branch: str, ids: list[str]) -> tuple[str, dict]:
    return branch, _variants(branch, ids, QUOTE_FIELDS, prices=True)


def _offers(branch: str, ids: list[str]) -> tuple[str, dict]:
    data = _get("evaluate.article.v1/betty-bundles", storeIds=branch, ids=ids,
                country="NL", locale="nl-NL", attribute=OFFER_FIELDS, failOnError="price")
    bundles = {}
    for article, record in data["result"].items():
        for variant_no, variant in record["variants"].items():
            for pack_no, pack in variant["bundles"].items():
                sku = article + variant_no
                if not _available(pack):
                    raise ValueError(f"Makro stock changed during collection for {sku}")
                price = _price(pack, branch)
                if not price:
                    raise ValueError(f"Missing Makro shelf price for {sku} in {branch}")
                if not {"dnrInfo", "promotionLabels", "grossStrikeThrough"} <= price.keys():
                    raise ValueError(f"Incomplete Makro offer terms for {sku} in {branch}")
                bundles[sku + pack_no] = (sku, pack_no, price)
    if bundles.keys() != set(ids):
        raise ValueError(f"Incomplete Makro offers for {branch}")
    return branch, bundles


def _is_wine(variant: dict) -> bool:
    return variant["group"]["mainGroupName"] in GROUP_TYPES or bool(_wine_category(variant))


def _pack_sizes(bundles: dict) -> dict[str, int]:
    return {number: int(pack["bundleSize"]) for number, pack in bundles.items()}


def _branch_batches(by_branch: dict) -> Iterator[tuple[str, list[str]]]:
    for branch in sorted(by_branch):
        for batch in _batches(by_branch[branch]):
            yield branch, batch


def _branches() -> dict:
    branches = _get("cia/content/sitecore/storeinformation/NL/nl-NL")["storeInformationMap"]
    # Independent list used by the site's store picker. A partial directory
    # would otherwise produce a perfectly valid search total for fewer stores.
    script = _fetch("cia/content/sitecore/storeIdMappingWithOnlineVisibility/NL/nl-NL").decode()
    _, _, data = script.partition("window.exploreOnlineVisibleStores=")
    visible, _ = json.JSONDecoder().raw_decode(data)
    if not visible or set(visible) != branches.keys():
        raise ValueError("Incomplete Makro branch directory")
    return branches


def fetch_makro_wines(*, use_cache: bool = True, daily_refresh: bool = True) -> list[dict[str, Any]]:
    branches = _branches()
    stores = ",".join(sorted(branches))
    catalogue = _catalogue(stores)
    cache_dir = Path(os.environ.get("ALBERTWINE_CACHE_DIR") or Path.home() / ".cache/albertwine")
    path = cache_dir / "makro-products-v1.json"
    try:
        cached = json.loads(path.read_text()) if use_cache else {}
    except (FileNotFoundError, ValueError):
        cached = {}
    identity = {sku: cached[sku] for sku in catalogue if sku in cached}
    # Revalidate a rotating batch of non-wines. Every wine's taxonomy and
    # every new product are checked on each run.
    missing = catalogue.keys() - identity.keys()
    if daily_refresh:
        non_wines = [sku for sku, wine in identity.items() if wine is None]
        missing.update(select_refresh_skus([], non_wines, revalidate_budget=len(non_wines)))
    for part in _parallel(((stores, batch, TAXONOMY) for batch in _batches(missing)), _variants):
        identity.update((sku, {} if _is_wine(v) else None) for sku, v in part.items())

    # Multi-store detail is reliable for product identity. For stock it can
    # report AVAILABLE where the branch PDP says UNAVAILABLE, and it prices
    # only the first store. Check each listed branch's own stock and shelf price.
    candidates = {branch: [] for branch in branches}
    wines = [sku for sku, wine in identity.items() if wine is not None]
    refresh = select_refresh_skus([], wines, revalidate_budget=len(wines)) if daily_refresh else set()
    packs = {}
    for part in _parallel(((stores, batch, PACK_FIELDS) for batch in _batches(wines)), _variants):
        for sku, variant in part.items():
            if not _is_wine(variant):
                identity[sku] = None
                refresh.discard(sku)
                continue
            packs[sku] = _pack_sizes(variant["bundles"])
            if not packs[sku]:
                raise ValueError(f"Missing Makro packs for {sku}")
            known = identity[sku].get("bundles", {})
            if _pack_sizes(known) != packs[sku]:
                refresh.add(sku)
            for branch in catalogue[sku]:
                candidates[branch].append(sku)

    for part in _parallel(((stores, batch, IDENTITY_FIELDS) for batch in _batches(refresh)), _variants):
        for sku, variant in part.items():
            if _pack_sizes(variant["bundles"]) != packs[sku]:
                raise ValueError(f"Incomplete Makro pack details for {sku}")
            identity[sku] = variant

    best = {}
    for branch, variants in _parallel(_branch_batches(candidates), _quotes):
        for sku, variant in variants.items():
            if _pack_sizes(variant["bundles"]) != packs[sku]:
                raise ValueError(f"Incomplete Makro pack quotes for {sku} in {branch}")
            for number, bundle in variant["bundles"].items():
                if _available(bundle):
                    price = _price(bundle, branch)
                    if not price:
                        print(f"  [makro] no shelf price for {sku} in {branch}", file=sys.stderr)
                        continue
                    rank = (int(bundle["bundleSize"]), price["finalPrice"], branch, sku + number)
                    if sku not in best or rank < best[sku]:
                        best[sku] = rank

    winners = {branch: [] for branch in branches}
    for _, _, branch, key in best.values():
        winners[branch].append(key)
    listings = {}
    for branch, bundles in _parallel(_branch_batches(winners), _offers):
        for sku, number, price in bundles.values():
            if price["finalPrice"] != best[sku][1]:
                raise ValueError(f"Makro shelf price changed during collection for {sku}")
            variant = identity[sku]
            listings[sku] = _listing(variant, variant["bundles"][number], price, branches[branch]["city"])
    if not listings:
        raise ValueError("Makro returned no priced, available wines")
    if identity != cached:
        cache_dir.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=cache_dir) as tmp:
            staged = Path(tmp) / path.name
            staged.write_text(json.dumps(identity, separators=(",", ":")))
            staged.replace(path)
    return [listings[sku] for sku in sorted(listings)]
