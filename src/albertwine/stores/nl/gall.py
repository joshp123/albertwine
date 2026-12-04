#!/usr/bin/env python3
"""Collect Gall & Gall's public wine pages directly over HTTP with pooled concurrency.

Fetches `/wijn/`, `/mousserende-wijn/`, and `/port-sherry/` with larger SFCC page
sizes (`sz=48`) in parallel (no browser required) and extracts the exact `.ptile`
product card payloads. The optional --cards input parses previously captured JSONL.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from albertwine.stores.common import (
    atomic_write_json,
    detect_alcohol_free,
    http_request,
    infer_wine_type,
    parse_multibuy_mechanic,
    parse_volume_ml,
    summarize_records,
)

BASE = "https://www.gall.nl"
PATHS = ("/wijn/", "/mousserende-wijn/", "/port-sherry/")
VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)


class _GallPageParser(HTMLParser):
    """Exact HTML equivalent of Gall & Gall's `.ptile[data-product]` DOM extractor."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[dict[str, Any]] = []
        self._in_card = False
        self._card_depth = 0
        self._card: dict[str, Any] | None = None
        self._capture_stack: list[tuple[str, int, list[str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        is_void = tag in VOID_TAGS
        if not self._in_card:
            if tag != "div" or not attrs:
                return
            cls_raw = ""
            data_prod = None
            for k, v in attrs:
                if k == "class" and v:
                    cls_raw = v
                elif k == "data-product" and v:
                    data_prod = v
            if data_prod and "ptile" in cls_raw.split():
                self._in_card = True
                self._card_depth = 1
                self._card = {
                    "product": json.loads(data_prod),
                    "href": None,
                    "image": None,
                    "aria": None,
                    "premium": None,
                    "country": None,
                    "availability": None,
                    "labels": [],
                }
            return

        if not is_void:
            self._card_depth += 1

        if not attrs or tag in ("svg", "use", "path", "figure", "picture", "source", "br", "hr"):
            return

        cls_raw = ""
        href = None
        src = None
        itemprop = None
        aria = None
        for k, v in attrs:
            if k == "class" and v:
                cls_raw = v
            elif k == "href":
                href = v
            elif k == "src":
                src = v
            elif k == "itemprop":
                itemprop = v
            elif k == "aria-label":
                aria = v

        card = self._card
        assert card is not None

        if tag == "img":
            if itemprop == "image" and card["image"] is None:
                card["image"] = src
            return

        if not cls_raw:
            return
        cls_tokens = cls_raw.split()

        if tag == "a" and "ptile_link" in cls_tokens and card["href"] is None:
            card["href"] = href
        if "ptile_price" in cls_tokens and card["aria"] is None:
            card["aria"] = aria
        if "ptile_loyalty-card" in cls_tokens and card["premium"] is None:
            card["premium"] = aria

        if not is_void:
            if "ptile_country" in cls_tokens and card["country"] is None:
                self._capture_stack.append(("country", self._card_depth, []))
            if "ptile-availability" in cls_tokens and card["availability"] is None:
                self._capture_stack.append(("availability", self._card_depth, []))
            if "promo" in cls_raw or "sticker" in cls_raw:
                self._capture_stack.append(("label", self._card_depth, []))

    def handle_data(self, data: str) -> None:
        if self._in_card and self._capture_stack:
            for _kind, _depth, buf in self._capture_stack:
                buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if not self._in_card or tag in VOID_TAGS:
            return
        card = self._card
        assert card is not None

        while self._capture_stack and self._capture_stack[-1][1] == self._card_depth:
            kind, _depth, buf = self._capture_stack.pop()
            text = "".join(buf)
            if kind == "country":
                card["country"] = text
            elif kind == "availability":
                card["availability"] = text.strip()
            elif kind == "label":
                cleaned = text.strip()
                if cleaned:
                    card["labels"].append(cleaned)

        self._card_depth -= 1
        if self._card_depth <= 0:
            self.cards.append(card)
            self._in_card = False
            self._card = None
            self._capture_stack.clear()


def _fetch_chunk(path: str, start: int, page_size: int) -> tuple[list[dict[str, Any]], int]:
    url = f"{BASE}{path}?start={start}&sz={page_size}"
    html = http_request(url, timeout=25).decode("utf-8", errors="replace")
    m_tot = re.search(r"([\d.]+)\s+producten", html, re.I)
    total = int(m_tot.group(1).replace(".", "")) if m_tot else 0
    # Slice away header/nav/filter-sidebar and footer before running HTMLParser
    s_idx = html.find('<!-- dwMarker="product"')
    if s_idx == -1:
        p_idx = html.find('data-product="')
        s_idx = max(0, html.rfind("<div", 0, p_idx)) if p_idx != -1 else 0
    e_idx = html.find("<footer", s_idx)
    grid_html = html[s_idx:e_idx] if e_idx != -1 else html[s_idx:]
    parser = _GallPageParser()
    parser.feed(grid_html)
    if not parser.cards or not total:
        raise RuntimeError(f"No catalogue on {url}; possible challenge")
    return parser.cards, total


def collect(*, page_size: int = 48, workers: int = 16) -> list[dict[str, Any]]:
    # Fetch page 0 of all three categories concurrently to learn each category's exact total
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(PATHS)) as pool:
        first_by_path = dict(
            zip(PATHS, pool.map(lambda p: _fetch_chunk(p, 0, page_size), PATHS))
        )

    tasks: list[tuple[str, int]] = []
    cards_by_path: dict[str, dict[int, list[dict[str, Any]]]] = {}
    totals: dict[str, int] = {}

    for path in PATHS:
        cards, total = first_by_path[path]
        totals[path] = total
        cards_by_path[path] = {0: cards}
        for start in range(page_size, total, page_size):
            tasks.append((path, start))

    if tasks:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(workers, len(tasks)))) as pool:
            futs = {
                pool.submit(_fetch_chunk, path, start, page_size): (path, start)
                for path, start in tasks
            }
            for fut in concurrent.futures.as_completed(futs):
                path, start = futs[fut]
                cards, _ = fut.result()
                cards_by_path[path][start] = cards

    result: list[dict[str, Any]] = []
    for path in PATHS:
        ordered = [c for st in sorted(cards_by_path[path]) for c in cards_by_path[path][st]]
        if len(ordered) != totals[path]:
            raise ValueError(f"{path}: expected {totals[path]} products, received {len(ordered)}")
        result.extend(ordered)
    return result


def normalize(card: dict[str, Any]) -> dict[str, Any]:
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


def collect_normalized() -> list[dict[str, Any]]:
    cards = collect()
    records = {}
    for card in cards:
        record = normalize(card)
        records[record["sku"]] = record
    if not records:
        raise ValueError("Empty Gall & Gall catalogue")
    return list(records.values())


def main() -> None:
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
