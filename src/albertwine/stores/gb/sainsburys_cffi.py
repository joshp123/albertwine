#!/usr/bin/env python3
"""Collect Sainsbury's UK beer & cider catalogue over HTTP with curl_cffi (no browser needed).

Uses the exact same Next.js flight payload parsing and normalization as sainsburys_uk.py.
Written by AI on 2026.11.29 by model gemini 4 neon.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import random
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urljoin

from curl_cffi import requests

BASE = "https://www.sainsburys.co.uk/groceries/browse/beer-wine-and-spirits/"
PATHS = [
    "beer/c:1019285",
    "cider/c:1019270",
    "low-and-no-alcohol/low-and-no-alcohol-beer/c:1057812",
    "low-and-no-alcohol/low-and-no-alcohol-cider/c:1057815",
]
NEXT_F_RE = re.compile(r'self\.__next_f\.push\(\[1,(".*?")\]\)', re.S)


def find_impressions(value):
    if isinstance(value, dict):
        if value.get("eventName") == "productImpressions" and str(value.get("page") or "").startswith("web:groceries:"):
            return value
        for v in value.values():
            hit = find_impressions(v)
            if hit:
                return hit
    elif isinstance(value, list):
        for v in value:
            hit = find_impressions(v)
            if hit:
                return hit
    return None


def _parse_page_html(target: str, page: int, html: str) -> dict:
    chunks = []
    for m in NEXT_F_RE.finditer(html):
        try:
            chunks.append(json.loads(m.group(1)))
        except json.JSONDecodeError:
            continue
    flight = "".join(chunks)
    lines = flight.split("\n")
    record = next(
        (ln for ln in lines if '"eventName":"productImpressions"' in ln and '"page":"web:groceries:' in ln),
        None,
    )
    if not record:
        raise RuntimeError(f"Missing productImpressions payload at {target}")
    event = find_impressions(json.loads(record.split(":", 1)[1]))
    total_m = re.search(r'"data_productList_numberOfProducts":(\d+)', flight)
    total = int(total_m.group(1)) if total_m else 0
    if not event or int(event.get("pageNumber") or 0) != page or not total or not event.get("products"):
        raise RuntimeError(f"Invalid Sainsbury's listing at {target}")

    promoted = []
    for ln in lines:
        if '"product":{"sainId"' in ln and '"carouselKey"' in ln:
            try:
                parsed = json.loads(ln.split(":", 1)[1])
                if isinstance(parsed, list) and len(parsed) > 3 and isinstance(parsed[3], dict) and parsed[3].get("product"):
                    promoted.append(parsed[3]["product"])
            except Exception:
                pass

    products = []
    for p in [*event["products"], *promoted]:
        raw_url = str(p.get("full_url") or "").replace("://", "https://", 1) if str(p.get("full_url") or "").startswith("://") else str(p.get("full_url") or "")
        raw_url = raw_url.replace("/gol-ui/product/", "/groceries/product/")
        products.append(
            {
                "id": p["product_uid"],
                "title": p["name"],
                "category": (p.get("categories") or [{}])[0].get("name"),
                "brand": (p.get("brand") or {}).get("name") or p.get("brand_name"),
                "price": (p.get("retail_price") or {}).get("price"),
                "unitPrice": (p.get("unit_price") or {}).get("price"),
                "unit": (p.get("unit_price") or {}).get("measure"),
                "inStock": p.get("is_available"),
                "image": p.get("image"),
                "url": urljoin(target, raw_url),
                "offers": [
                    {
                        "text": o.get("strap_line"),
                        "original": o.get("original_price"),
                        "nectar": o.get("is_nectar"),
                        "group": o.get("promo_group"),
                    }
                    for o in (p.get("promotions") or [])
                ],
            }
        )

    next_m = re.search(r'data-testid="pagination-button-next"([^>]*)>', html)
    has_next = bool(next_m and 'aria-disabled="true"' not in next_m.group(1))
    return {"total": total, "products": products, "next": has_next}


def fetch_page(sess: requests.Session, path: str, page: int, *, max_attempts: int = 3) -> dict:
    target = BASE + path + ("" if page == 1 else f"/opt/page:{page}")
    cur_sess = sess
    last_exc: Exception | None = None
    for attempt in range(max_attempts):
        try:
            r = cur_sess.get(target, timeout=30, headers={"Accept-Language": "en-GB,en;q=0.9"})
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code} for {target}")
            return _parse_page_html(target, page, r.text)
        except Exception as exc:
            last_exc = exc
            if attempt + 1 >= max_attempts:
                break
            time.sleep(0.8 * (attempt + 1) + random.uniform(0.1, 0.4))
            cur_sess = requests.Session(impersonate="chrome131")
    assert last_exc is not None
    raise last_exc


def fetch_catalogs(*, workers: int = 4) -> list[dict]:
    tls = threading.local()

    def _sess() -> requests.Session:
        s = getattr(tls, "s", None)
        if s is None:
            s = requests.Session(impersonate="chrome131")
            tls.s = s
        return s

    # Fetch page 1 of all 4 categories concurrently
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(PATHS))) as pool:
        firsts = dict(zip(PATHS, pool.map(lambda p: fetch_page(_sess(), p, 1), PATHS)))

    # Predict exact remaining page numbers from page 1 count and fetch politely in parallel
    extra_tasks: list[tuple[str, int]] = []
    pages_by_path: dict[str, dict[int, dict]] = {}
    for path in PATHS:
        first = firsts[path]
        pages_by_path[path] = {1: first}
        if first["next"]:
            per_page = max(1, len(first["products"]))
            est_pages = max(2, math.ceil(first["total"] / per_page))
            for pg in range(2, est_pages + 1):
                extra_tasks.append((path, pg))

    if extra_tasks:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(workers, len(extra_tasks)))) as pool:
            futs = {pool.submit(fetch_page, _sess(), path, pg): (path, pg) for path, pg in extra_tasks}
            for fut in concurrent.futures.as_completed(futs):
                path, pg = futs[fut]
                res = fut.result()
                if res["total"] != firsts[path]["total"] or pg > firsts[path]["total"]:
                    raise RuntimeError(f"Invalid pagination for {path} at page {pg}")
                pages_by_path[path][pg] = res

    # Follow any tail pages if per-page count varied (e.g. promoted carousels inflating page 1)
    catalogs = []
    for path in PATHS:
        first = firsts[path]
        pmap = pages_by_path[path]
        last_pg = max(pmap)
        while pmap[last_pg]["next"]:
            last_pg += 1
            res = fetch_page(_sess(), path, last_pg)
            if res["total"] != first["total"] or last_pg > first["total"]:
                raise RuntimeError(f"Invalid pagination for {path} at page {last_pg}")
            pmap[last_pg] = res
        pages = [pmap[pg]["products"] for pg in sorted(pmap)]
        catalogs.append({"url": BASE + path, "total": first["total"], "pages": pages})
    return catalogs


def scrape() -> list[dict]:
    from albertwine.stores.gb import common, sainsburys

    catalogs = fetch_catalogs()
    beers, _ = common.normalize_sources(sainsburys.STORE, catalogs, sainsburys.convert)
    return beers


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()

    catalogs = fetch_catalogs()
    sainsburys_py = Path(__file__).resolve().parent / "sainsburys.py"
    proc = subprocess.run(
        [sys.executable, str(sainsburys_py), "--input", "-", "--output", str(args.output)],
        input=json.dumps(catalogs).encode("utf-8"),
        check=True,
    )
    raise SystemExit(proc.returncode)


if __name__ == "__main__":
    main()
