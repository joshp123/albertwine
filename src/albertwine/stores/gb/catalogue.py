"""Shared browser reads and normalization for the UK catalogue scrapers."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re


def next_data(page, url):
    response = page.goto(url, wait_until="domcontentloaded")
    body = page.locator("body").inner_text()
    check_response(url, response.status, body)
    return page.locator("#__NEXT_DATA__").evaluate(
        "(el) => JSON.parse(el.textContent).props.pageProps"
    )


def check_response(url, status, body):
    for line in body.splitlines()[:35]:
        if re.search(r"verify (?:that )?you(?:'re| are) (?:a )?(?:human|not a robot)|complete the captcha|checking if you are human", line, re.I):
            raise RuntimeError(f"{url}: HTTP {status}: {line.strip()[:240]}")
    if status != 200:
        raise RuntimeError(f"{url}: HTTP {status}: {body.strip()[:240]}")


def fetch(page, url, options=None, detail_key=None):
    status, body = page.evaluate(
        """async ([url, options, detailKey]) => {
            const response = await window.fetch(url, {...options, signal: AbortSignal.timeout(30_000)});
            const text = await response.text();
            if (!detailKey || !response.ok) return [response.status, text];
            const doc = new DOMParser().parseFromString(text, 'text/html');
            const next = doc.querySelector('#__NEXT_DATA__');
            if (!next) return [response.status, doc.body.innerText || doc.body.textContent];
            const product = JSON.parse(next.textContent).props.pageProps[detailKey];
            return [response.status, JSON.stringify({
                product, canonical: doc.querySelector('link[rel=canonical]')?.href
            })];
        }""",
        [url, options, detail_key],
    )
    check_response(url, status, body)
    return json.loads(body)


def first_match(pattern, text):
    match = re.search(pattern, text, re.I)
    return match.group(1).strip() if match else None


def money(text):
    value = first_match(r"£\s*([0-9]+(?:\.[0-9]+)?)", text or "")
    return float(value) if value else None


NUMBER = r"\d+(?:[.,]\d+)?"
UNIT = r"m[lℓ]|cl|lit(?:re|er)s?|[lℓ]"
MEASURE = rf"({NUMBER})\s*({UNIT})\b"
WORD_COUNTS = dict(zip(
    "two three four five six seven eight nine ten eleven twelve".split(), range(2, 13)
))


def pack_size(size, title, description=""):
    """Retailers can give either the total or one serving in their size field."""
    for source in (size, title, description):
        match = re.search(rf"\b(\d+)\s*[x×]\s*{MEASURE}", source, re.I)
        if match:
            count, amount, unit = match.groups()
            ml = millilitres(amount, unit)
            return int(count), ml, int(count) * ml / 1000

    count = first_match(
        r"\b(\d+)\s*[- ]?\s*(?:packs?|cans?|bottles?)\b",
        title,
    )
    if not count:
        count = first_match(r"\b(?:pack of|contains|case of)\s+(\d+)\b", description)
    word_count = first_match(
        rf"\b({'|'.join(WORD_COUNTS)})[- ]pack\b", description
    )
    count = int(count) if count else WORD_COUNTS.get((word_count or "").lower(), 1)

    match = re.search(MEASURE, size or title, re.I)
    if not match:
        return count, None, None
    amount, unit = match.groups()
    ml = millilitres(amount, unit)
    if not ml:
        return count, None, None
    if count == 1 and ml >= 1000:
        leading_count = first_match(r"^([2-9]|1\d)\s+(?=[A-Z])", title)
        count = int(leading_count) if leading_count else count
    if count > 1 and ml >= 1000:
        return count, ml // count if ml % count == 0 else None, ml / 1000
    return count, ml, count * ml / 1000


def millilitres(amount, unit):
    factor = {"m": 1, "c": 10, "l": 1000}.get(unit.lower()[0], 1000)
    return round(float(amount.replace(",", ".")) * factor)


def category_for(title, category):
    if category == "cider" or re.search(r"\bcider\b", title, re.I):
        return "cider"
    for label, pattern in [
        ("stout", r"\bstout\b"), ("porter", r"\bporter\b"),
        ("lager", r"\b(?:lager|pils(?:ner|ener)?|helles)\b"),
        ("ale", r"\b(?:ale|ipa|bitter)\b"),
    ]:
        if re.search(pattern, title, re.I):
            return label
    return "beer"


def normalized(*, store, sku, title, brand, category, size, abv, origin, brewer,
               in_stock, price, regular, was, offer, image, url, description="",
               alcohol_free=False):
    count, ml, litres = pack_size(size, title, description)
    title_abv = first_match(r"\b(\d+(?:\.\d+)?)\s*%", title)
    if abv is None and title_abv is not None:
        abv = float(title_abv)
    alcohol_free = alcohol_free or (abv is not None and abv <= 0.5) or bool(
        re.search(r"\b(?:alcohol[- ]free|non[- ]alcoholic|0\.0)\b", title, re.I)
    )
    return {
        "store": store, "sku": sku, "title": title, "brand": brand,
        "category": category_for(title, category), "is_alcohol_free": alcohol_free,
        "pack_count": count, "unit_ml": ml, "volume_l": litres, "size": size,
        "abv": abv, "origin": origin, "brewer": brewer, "in_stock": in_stock,
        "price_gbp": price, "regular_price_gbp": regular, "price_was_gbp": was,
        "gbp_per_litre": round(price / litres, 2) if litres and price is not None else None,
        "is_offer": bool(offer or was), "discount_desc": offer,
        "image_url": image, "product_url": url,
    }


def parser_for(store):
    parser = argparse.ArgumentParser(description=f"Snapshot the live {store} catalogue.")
    parser.add_argument("--output", type=Path,
                        default=Path(__file__).resolve().parents[1] / f"{store}.json")
    return parser


def write_snapshot(path, store, meta, beers):
    if not beers or len({row["sku"] for row in beers}) != len(beers):
        raise ValueError("Snapshot must have priced items with unique SKUs")
    if any(row["price_gbp"] is None or row["regular_price_gbp"] is None for row in beers):
        raise ValueError("Priced items must have a current and regular price")
    data = {"store": store, "fetched_at": datetime.now(timezone.utc).isoformat(),
            "meta": meta, "beers": beers}
    scratch = path.with_suffix(".tmp")
    scratch.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    scratch.replace(path)
    print(f"{store}: wrote {len(beers)} priced products to {path}", flush=True)
