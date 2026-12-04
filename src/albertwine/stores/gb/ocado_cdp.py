#!/usr/bin/env python3
"""Collect the Ocado UK beer & cider catalogue in real Chrome via raw CDP + v6 JSON API.

Ocado's AWS WAF blocks plain HTTP clients, so we open ONE Chrome tab (under Xvfb on
Linux, or `--headless=new` on macOS) to clear the WAF challenge in ~2s, then call
Ocado's own `/api/webproductpagews/v6/product-pages` and `PUT /v6/products` JSON APIs
concurrently across all 3 categories (no DOM scrolling). Static PDP metadata (`abv`,
`origin`, `brewer`, canonical URL, box-contents size) is reused from delta history for
unchanged SKUs and fetched concurrently inside Chrome only for new or changed SKUs.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import websockets

from albertwine.stores.common import select_refresh_skus
from albertwine.stores.gb import asda_ocado_common, common, ocado

CATEGORY_IDS = {
    "beer": "964da0b4-6d94-4958-8442-1aa908da8167",
    "cider": "76df5c85-fd00-4e2c-b750-1722857e7ca4",
    "low-alcohol": "c0dcd96b-d76c-4d0c-91ae-8554278daee2",
}

API_LIST_JS = r"""
async (catIds) => {
    const st = window.__INITIAL_STATE__;
    const csrf = st?.session?.csrf?.token;
    if (!csrf) throw new Error('Missing Ocado CSRF token in __INITIAL_STATE__');
    const hdrs = {
        'X-CSRF-TOKEN': csrf,
        'accept': 'application/json; charset=utf-8',
        'content-type': 'application/json; charset=utf-8',
    };

    const fetchCategory = async (name, catId) => {
        const ids = new Set();
        const ents = {};
        let pageToken = null;
        let reported = null;
        let pages = 0;
        do {
            const qs = new URLSearchParams({
                categoryId: catId,
                tag: 'web',
                maxPageSize: '300',
                maxProductsToDecorate: '300',
                includeAdditionalPageInfo: String(!pageToken),
            });
            if (pageToken) qs.set('pageToken', pageToken);
            const resp = await fetch('/api/webproductpagews/v6/product-pages?' + qs.toString(), {headers: hdrs});
            if (!resp.ok) throw new Error(`Ocado ${name} HTTP ${resp.status}`);
            const data = await resp.json();
            reported = reported
                ?? data.additionalPageInfo?.currentCategory?.productCount
                ?? data.currentCategory?.productCount
                ?? data.metadata?.totalProducts
                ?? data.totalProducts;
            for (const g of data.productGroups || []) {
                for (const p of g.decoratedProducts || []) {
                    if (p?.productId) { ids.add(p.productId); ents[p.productId] = p; }
                }
                for (const id of [...(g.products || []), ...(g.otherProductIds || [])]) {
                    if (typeof id === 'string') ids.add(id);
                    else if (id?.productId) { ids.add(id.productId); ents[id.productId] = id; }
                }
            }
            if (data.entities?.product) {
                for (const p of Object.values(data.entities.product)) {
                    if (p?.productId) ents[p.productId] = p;
                }
            }
            const nextTok = data.metadata?.nextPageToken || data.nextPageToken || null;
            pageToken = (nextTok && nextTok !== pageToken) ? nextTok : null;
            pages++;
        } while (pageToken && pages < 15);
        return {name, reported, ids: [...ids], ents, pages};
    };

    const catResults = await Promise.all(
        Object.entries(catIds).map(([name, catId]) => fetchCategory(name, catId))
    );

    const allEnts = {};
    const allIds = new Set();
    for (const r of catResults) {
        Object.assign(allEnts, r.ents);
        for (const id of r.ids) allIds.add(id);
    }

    const missing = [...allIds].filter(id => !allEnts[id]);
    if (missing.length) {
        const chunks = [];
        for (let i = 0; i < missing.length; i += 300) chunks.push(missing.slice(i, i + 300));
        const putBatches = await Promise.all(chunks.map(async ch => {
            const resp = await fetch('/api/webproductpagews/v6/products', {
                method: 'PUT', headers: hdrs, body: JSON.stringify(ch),
            });
            if (!resp.ok) throw new Error(`Ocado PUT /v6/products HTTP ${resp.status}`);
            return await resp.json();
        }));
        for (const batch of putBatches) {
            const arr = Array.isArray(batch)
                ? batch
                : (batch.products || Object.values(batch.entities?.product || {}));
            for (const p of arr) if (p?.productId) allEnts[p.productId] = p;
        }
    }

    const toRow = product => {
        const path = product.categoryPath || [];
        const sizeVal = product.packSizeDescription || product.size?.value || '';
        const currentAmt = product.promoPrice?.amount ?? product.price?.current?.amount ?? product.price?.amount;
        const origAmt = product.promoPrice?.amount ? product.price?.amount : product.price?.original?.amount;
        if (path.includes('Fizzy Drinks')
            || (path.length > 1 && !path.slice(1).some(x => /\bbeer\b|lager|\bale\b|stout|porter|\bcider\b/i.test(x)))
            || /equipment|glassware/i.test(product.name || '')
            || !currentAmt) return null;
        if (path.some(x => /equipment/i.test(x)) && !sizeVal.match(/\d\s*(?:ml|cl|l)\b/i)) return null;
        const unitObj = product.promoUnitPrice || product.unitPrice || product.price?.unit;
        const unitLabel = unitObj?.unit || unitObj?.label || '';
        const unitAmt = unitObj?.price?.amount ?? unitObj?.current?.amount ?? null;
        const promos = product.promotions || product.offers || (product.offer ? [product.offer] : []);
        return {
            sku: product.retailerProductId,
            title: product.name,
            brand: product.brand,
            category: path.slice(1).join(' / '),
            size: sizeVal,
            price: currentAmt,
            previous: origAmt || null,
            retailer_per_litre: unitLabel.endsWith('.per.litre') ? unitAmt : null,
            in_stock: product.available === true,
            offer: [...new Set(promos.map(offer => offer?.description).filter(Boolean))].join(' / '),
            image: product.image?.src,
            url: location.origin + '/products/beer/' + product.retailerProductId,
        };
    };

    const rowsBySku = {};
    const counts = {};
    for (const r of catResults) {
        let kept = 0;
        for (const id of r.ids) {
            const p = allEnts[id];
            if (!p) continue;
            const row = toRow(p);
            if (!row) continue;
            kept++;
            if (!rowsBySku[row.sku]) rowsBySku[row.sku] = row;
        }
        counts[r.name] = {listed: r.ids.length, reported: r.reported, kept};
    }
    return {counts, rows: Object.values(rowsBySku)};
}
"""

FAST_DETAIL_JS = r"""
async rows => {
    const result = {};
    let cursor = 0;
    let blocked;
    let failures = 0;
    const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
    const worker = async () => {
        while (!blocked && cursor < rows.length) {
            const {sku, url} = rows[cursor++];
            try {
                let response, doc;
                for (let attempt = 0; attempt < 3; attempt++) {
                    response = await fetch(url);
                    doc = new DOMParser().parseFromString(await response.text(), 'text/html');
                    const challenge = response.headers.get('x-amzn-waf-action') ||
                        /verify that you.re not a robot|verify you are human/i.test(doc.body.textContent);
                    if (challenge) {
                        blocked = 'HTTP ' + response.status + ' ' + doc.title;
                        break;
                    }
                    if (![429, 503].includes(response.status)) break;
                    await pause(1000 * (attempt + 1));
                }
                if (blocked) break;
                if (!response.ok) {
                    result[sku] = {error: response.status};
                    if (++failures > 25) blocked = 'HTTP ' + response.status + ' on ' + url;
                    continue;
                }
                failures = 0;
                const fields = Object.fromEntries([...doc.querySelectorAll('main h2')].map(
                    heading => [heading.textContent.trim().toLowerCase(), heading.nextElementSibling?.textContent.trim()]));
                const brewed = [fields.manufacturer, fields['manufacturer address'], fields['brand details']]
                    .filter(Boolean).join('\n');
                const contents = (fields['other information'] || '').match(
                    /Box Contents:\s*([\s\S]*?)(?:Storage:|Distributor:|Full Product Name:|$)/i)?.[1];
                const sizes = [...(contents || '').matchAll(/\b(\d+(?:\.\d+)?\s*(?:ml|cl|l))\b/gi)]
                    .map(match => match[1].replace(/\s/g, '').toLowerCase());
                const size = sizes.length && sizes.every(entry => entry === sizes[0])
                    ? sizes.length + ' x ' + sizes[0] : undefined;
                result[sku] = {
                    url: doc.querySelector('link[rel=canonical]')?.href || response.url,
                    origin: fields['country of origin'], abv: fields['alcohol by volume'], size,
                    brewer: brewed.match(/brewed by\s*:?\s*([^,.\n]+)/i)?.[1]?.trim(),
                };
            } catch (error) {
                result[sku] = {error: String(error)};
                if (++failures > 25) blocked = String(error);
            }
            await pause(40);
        }
    };
    await Promise.all(Array.from({length: Math.min(8, Math.max(1, rows.length))}, worker));
    if (blocked) throw new Error(blocked);
    return result;
}
"""


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def stop(process: subprocess.Popen) -> None:
    """Kill the whole xvfb-run/Chrome tree; terminating the wrapper alone leaves Chrome running."""

    def signal_group(number: int) -> bool:
        try:
            os.killpg(process.pid, number)
            return True
        except ProcessLookupError:
            return False

    signal_group(signal.SIGTERM)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    deadline = time.time() + 10
    while signal_group(0) and time.time() < deadline:
        time.sleep(0.25)
    if signal_group(0):
        signal_group(signal.SIGKILL)


class DevTools:
    def __init__(self, ws: Any) -> None:
        self.socket = ws
        self.calls = 0

    async def call(self, method: str, params: dict | None = None) -> dict:
        self.calls += 1
        await self.socket.send(json.dumps({"id": self.calls, "method": method, "params": params or {}}))
        while True:
            message = json.loads(await self.socket.recv())
            if message.get("id") != self.calls:
                continue
            if "error" in message:
                raise RuntimeError(f"{method}: {message['error']}")
            return message.get("result", {})

    async def evaluate(self, expression: str):
        result = await self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": True,
                "returnByValue": True,
                "timeout": 180000,
            },
        )
        if details := result.get("exceptionDetails"):
            raise RuntimeError(f"page error: {details.get('exception', {}).get('description') or details.get('text')}")
        return result["result"].get("value")


async def collect(
    port: int,
    *,
    cached_records: dict[str, dict[str, Any]] | None = None,
    daily_refresh: bool = True,
    process: subprocess.Popen | None = None,
    stderr_path: Path | None = None,
) -> dict:
    socket_url = None
    deadline = time.time() + 30
    while time.time() < deadline and not socket_url:
        if process is not None and process.poll() is not None:
            tail = ""
            if stderr_path is not None:
                try:
                    tail = stderr_path.read_text(encoding="utf-8", errors="replace").strip()[-500:]
                except OSError:
                    pass
            raise RuntimeError(f"Ocado Chrome/Xvfb exited early (rc={process.returncode}): {tail}")
        try:
            targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2).read())
            page = next((t for t in targets if t.get("type") == "page" and "ocado.com" in (t.get("url") or "")), None)
            socket_url = (page or {}).get("webSocketDebuggerUrl")
        except Exception:
            pass
        if not socket_url:
            await asyncio.sleep(0.2)
    if not socket_url:
        raise RuntimeError("Timed out waiting for the Ocado tab in Chrome")

    async with websockets.connect(socket_url, max_size=200_000_000) as channel:
        devtools = DevTools(channel)
        # Wait for initial WAF clearance + __INITIAL_STATE__ hydration
        ready_deadline = time.time() + 45
        while time.time() < ready_deadline:
            ready = await devtools.evaluate(
                "Boolean(document.readyState === 'complete' && window.__INITIAL_STATE__?.session?.csrf?.token)"
            )
            if ready:
                break
            await asyncio.sleep(0.2)
        else:
            raise RuntimeError("Ocado did not finish initial page load / WAF clearance")

        listing = await devtools.evaluate(f"({API_LIST_JS})({json.dumps(CATEGORY_IDS)})")
        rows: list[dict[str, Any]] = list(listing["rows"])
        counts: dict[str, dict[str, Any]] = listing["counts"]

        mandatory_pdp: list[dict[str, Any]] = []
        cached_details: dict[str, dict[str, Any]] = {}
        incomplete_cached: list[str] = []
        complete_cached: list[str] = []
        row_by_sku: dict[str, dict[str, Any]] = {}
        reused_details = 0
        for row in rows:
            sku = str(row["sku"])
            row_by_sku[sku] = row
            prev = cached_records.get(sku) if cached_records else None
            if (
                row.get("in_stock")
                and prev is not None
                and prev.get("title") == row.get("title")
                and ((row.get("size") or "") == (prev.get("size") or "") or prev.get("unit_ml") is not None)
            ):
                det = {
                    "url": prev.get("product_url"),
                    "origin": prev.get("origin"),
                    "abv": prev.get("abv"),
                    "brewer": prev.get("brewer"),
                    "size": prev.get("size") if not row.get("size") else None,
                }
                row["details"] = det
                cached_details[sku] = det
                reused_details += 1
                if prev.get("abv") is None or not prev.get("origin"):
                    incomplete_cached.append(sku)
                else:
                    complete_cached.append(sku)
            elif row.get("in_stock"):
                mandatory_pdp.append({"sku": sku, "url": row["url"]})
            else:
                row["details"] = {}

        refresh_skus = (
            select_refresh_skus(
                incomplete_cached,
                complete_cached,
                incomplete_budget=15,
                revalidate_period_days=14,
                revalidate_budget=15,
            )
            if (cached_records and daily_refresh)
            else set()
        )
        need_pdp = mandatory_pdp + [{"sku": s, "url": row_by_sku[s]["url"]} for s in sorted(refresh_skus)]

        fetched_details: dict[str, dict[str, Any]] = {}
        if need_pdp:
            fetched_details = await devtools.evaluate(f"({FAST_DETAIL_JS})({json.dumps(need_pdp)})")
            for row in rows:
                sku = str(row["sku"])
                if sku in fetched_details:
                    det = fetched_details[sku]
                    if "error" in det and sku in cached_details:
                        row["details"] = cached_details[sku]
                    elif sku in cached_details:
                        prev_det = cached_details[sku]
                        row["details"] = {
                            "url": det.get("url") or prev_det.get("url"),
                            "origin": det.get("origin") or prev_det.get("origin"),
                            "abv": det.get("abv") if det.get("abv") is not None else prev_det.get("abv"),
                            "brewer": det.get("brewer") or prev_det.get("brewer"),
                            "size": det.get("size") or prev_det.get("size"),
                        }
                    else:
                        row["details"] = det

    return {
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "meta": {
            "catalogues": counts,
            "details_reused": reused_details,
            "details_retrieved": sum("error" not in d for d in fetched_details.values()),
        },
        "rows": rows,
    }


def _resolve_chrome(chrome: str | None) -> str:
    if chrome:
        return chrome
    env_bin = os.environ.get("CHROME_BIN", "").strip()
    if env_bin:
        return env_bin
    mac_chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    if sys.platform == "darwin" and Path(mac_chrome).exists():
        return mac_chrome
    return "google-chrome-stable"


def collect_capture(
    chrome: str | None = None,
    xvfb_run: str | None = None,
    *,
    cached_records: dict[str, dict[str, Any]] | None = None,
    daily_refresh: bool = True,
) -> dict:
    chrome_bin = _resolve_chrome(chrome)
    xvfb_bin = xvfb_run or os.environ.get("XVFB_RUN", "").strip()
    use_xvfb = bool(xvfb_bin) or (sys.platform.startswith("linux") and shutil.which("xvfb-run") is not None)
    port = free_port()
    profile = tempfile.mkdtemp(prefix="ocado-chrome-")
    stderr_path = Path(profile) / "chrome-stderr.log"
    process = None
    stderr_fh = None
    try:
        chrome_args = [
            chrome_bin,
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-gpu-sandbox",
            "--no-sandbox",
            "--window-size=1366,900",
            f"--remote-debugging-port={port}",
            next(iter(ocado.CATEGORIES.values())),
        ]
        stderr_fh = stderr_path.open("w", encoding="utf-8")
        if use_xvfb:
            with common.xvfb_display() as display:
                cmd = [xvfb_bin or "xvfb-run", "-n", str(display), "-s", "-screen 0 1366x900x24", *chrome_args]
                process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=stderr_fh,
                    start_new_session=True,
                )
                return asyncio.run(
                    collect(
                        port,
                        cached_records=cached_records,
                        daily_refresh=daily_refresh,
                        process=process,
                        stderr_path=stderr_path,
                    )
                )
        cmd = [chrome_args[0], "--headless=new", *chrome_args[1:]]
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=stderr_fh,
            start_new_session=True,
        )
        return asyncio.run(
            collect(
                port,
                cached_records=cached_records,
                daily_refresh=daily_refresh,
                process=process,
                stderr_path=stderr_path,
            )
        )
    finally:
        if process is not None:
            stop(process)
        if stderr_fh is not None:
            stderr_fh.close()
        shutil.rmtree(profile, ignore_errors=True)


def scrape(*, cached_records: dict[str, dict[str, Any]] | None = None, daily_refresh: bool = True) -> list[dict]:
    capture = collect_capture(cached_records=cached_records, daily_refresh=daily_refresh)
    beers, _ = asda_ocado_common.normalize_capture("ocado_uk", capture)
    return beers


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", default=None)
    parser.add_argument("--xvfb-run", default=None)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    capture = collect_capture(chrome=args.chrome, xvfb_run=args.xvfb_run)
    asda_ocado_common.save("ocado_uk", capture, args.output)


if __name__ == "__main__":
    main()
