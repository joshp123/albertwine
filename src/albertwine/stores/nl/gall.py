#!/usr/bin/env python3
"""Collect Gall & Gall's public wine pages in a normal Playwright browser.

Requires the Python Playwright package and an installed Chromium browser. Stop if
the site presents a challenge. The optional --cards input is useful for parsing
cards captured from an existing browser session.
"""
import argparse
import json
import os
import re
from pathlib import Path

from albertwine.stores.common import (atomic_write_json, detect_alcohol_free, infer_wine_type,
                    parse_multibuy_mechanic, parse_volume_ml, summarize_records)

BASE = "https://www.gall.nl"
PATHS = ("/wijn/", "/mousserende-wijn/", "/port-sherry/")
EXTRACT = """async (path) => {
  const r = await fetch(path);
  if (!r.ok) throw new Error(`HTTP ${r.status} for ${path}`);
  const d = new DOMParser().parseFromString(await r.text(), 'text/html');
  const cards = [...d.querySelectorAll('.ptile[data-product]')].map(p => ({
    product: JSON.parse(p.dataset.product),
    href: p.querySelector('a.ptile_link')?.getAttribute('href'),
    image: p.querySelector('img[itemprop=image]')?.getAttribute('src'),
    aria: p.querySelector('.ptile_price')?.getAttribute('aria-label'),
    premium: p.querySelector('.ptile_loyalty-card')?.getAttribute('aria-label'),
    country: p.querySelector('.ptile_country')?.textContent,
    availability: p.querySelector('.ptile-availability')?.textContent?.trim(),
    labels: [...p.querySelectorAll('[class*=promo], [class*=sticker]')]
      .map(x => x.textContent.trim()).filter(Boolean)
  }));
  const pages = [...d.querySelectorAll('.pagination_item')]
    .map(e => parseInt(e.textContent.trim(), 10)).filter(Number.isFinite);
  const total = d.body.textContent.match(/([\\d.]+)\\s+producten/i);
  if (!cards.length || !total) throw new Error(`No catalogue on ${path}; possible challenge`);
  return {cards, pages: Math.max(1, ...pages), total: Number(total[1].replaceAll('.', ''))};
}"""


def collect():
    from playwright.sync_api import sync_playwright
    result = []
    launch_kwargs = {"headless": True}
    chromium_bin = os.environ.get("CHROMIUM_BIN", "").strip()
    if chromium_bin:
        launch_kwargs["executable_path"] = chromium_bin
    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kwargs)
        page = browser.new_page()
        try:
            response = page.goto(BASE + "/wijn/", wait_until="domcontentloaded", timeout=30000)
            if not response or response.status != 200 or not page.locator('.ptile[data-product]').count():
                raise RuntimeError("Catalogue did not load; possible anti-bot challenge")
            for path in PATHS:
                first = page.evaluate(EXTRACT, path)
                cards = first["cards"]
                for number in range(1, first["pages"]):
                    cards += page.evaluate(EXTRACT, f"{path}?start={number * 24}")["cards"]
                if len(cards) != first["total"]:
                    raise ValueError(f"{path}: expected {first['total']} products, received {len(cards)}")
                result.extend(cards)
        finally:
            browser.close()
    return result


def normalize(card):
    p = card["product"]
    title, sku = p["name"], str(p["id"])
    cats = p["category"].split("/")
    size = p.get("variant")
    vol, pack = parse_volume_ml(size, title)
    regular = float(p["price"])
    discount = float(p.get("discount") or 0)
    price = round(regular - discount, 2)
    premium_match = re.search(r'€\s*([\d.,]+)', card.get("premium") or "")
    premium = float(premium_match.group(1).replace(",", ".")) if premium_match else None
    labels = card.get("labels") or []
    offer_text = next((x for x in labels if re.search(r'\d\s*(?:\+|voor|e\s)|korting|gratis', x, re.I)), None)
    if offer_text:
        offer_text = re.sub(r'\s+', ' ', offer_text).strip()
    multi, qty, effective = parse_multibuy_mechanic(offer_text, regular)
    availability = card.get("availability") or ""
    return {"store": "gall_full", "sku": sku, "title": title, "brand": p.get("brand"),
            "category": cats[0], "subcategories": cats[1:],
            "wine_type": infer_wine_type(cats[0], cats[1:], title),
            "is_alcohol_free": detect_alcohol_free(title, cats), "is_multipack": pack,
            "size": size, "volume_ml": vol,
            "is_standard_75cl": bool(vol and 700 <= vol <= 760 and not pack),
            "in_stock": availability == "Online op voorraad", "availability": availability or None,
            "price_eur": price, "regular_price_eur": regular,
            "promo_price_eur": price if discount > 0 else None,
            "price_was_eur": regular if discount > 0 else None,
            "premium_price_eur": premium,
            "price_per_75cl_eur": round(price * 750 / vol, 2) if vol else None,
            "is_offer": discount > 0, "is_multibuy": multi, "min_qualifying_qty": qty,
            "multibuy_desc": offer_text if multi else None, "multibuy_effective_unit_eur": effective,
            "discount_desc": offer_text, "bonus_start_date": None, "bonus_end_date": None,
            "bonus_period_desc": None, "upcoming_bonus": None, "ean": None, "abv": None,
            "origin": card.get("country"), "image_url": card.get("image"),
            "product_url": BASE + card["href"]}


def collect_normalized():
    cards = collect()
    records = {}
    for card in cards:
        record = normalize(card)
        records[record["sku"]] = record
    if not records:
        raise ValueError("Empty Gall & Gall catalogue")
    return list(records.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json-out", required=True)
    parser.add_argument("--cards", help="JSONL arrays captured from the public catalogue")
    args = parser.parse_args()
    if args.cards:
        with open(args.cards, encoding="utf-8") as f:
            cards = [card for line in f for card in json.loads(line)]
    else:
        cards = collect()
    records = {}
    for card in cards:
        record = normalize(card)
        if record["sku"] in records and records[record["sku"]] != record:
            raise ValueError(f"Conflicting product data for {record['sku']}")
        records[record["sku"]] = record
    wines = list(records.values())
    if not wines:
        raise ValueError("Empty catalogue")
    summary = summarize_records("gall_full", wines)
    summary["source_urls"] = [BASE + x for x in PATHS]
    summary["premium_prices"] = sum(r["premium_price_eur"] is not None for r in wines)
    atomic_write_json(Path(args.json_out), {"summary": summary, "wines": wines})
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
