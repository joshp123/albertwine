"""Scrape Asda's public grocery catalogue in Chromium.

Run with: uv run --with playwright python asda_uk.py
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from albertwine.stores.gb.asda_ocado_common import main, normalize_capture, visit

ROOT = "https://www.asda.com/groceries/beer-wine-spirits"
BEER = ROOT + "/beer-lager-ales"
CATEGORIES = {
    "all-beer": BEER + "/view-all-beer-lager-ales",
    **{name: BEER + "/" + name for name in (
        "lager-beers", "world-beer", "craft-beer-ale", "bitter", "stout",
        "porter", "gluten-free-beer", "flavoured-fruity-beers", "no-low-alcohol-beer",
        "beer-gift-sets",
    )},
    "cider": ROOT + "/cider",
    "beer-search": "https://www.asda.com/groceries/search/beer",
    "cider-search": "https://www.asda.com/groceries/search/cider",
}

LIST = r"""
async () => {
    const pause = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));
    const readPage = () => {
        const rows = [...document.querySelectorAll('[data-locator=txt-product-name]')];
        for (const row of rows) {
            let fiber = row[Object.keys(row).find(key => key.startsWith('__reactFiber'))];
            for (; fiber; fiber = fiber.return) {
                const products = fiber.memoizedProps?.products;
                if (Array.isArray(products) && products[0]?.CIN) return products;
            }
        }
        return [];
    };
    const check = () => {
        if (/attention required|just a moment|access denied|verify.{0,20}human/i.test(document.title))
            throw new Error(document.title + ': ' + document.body.innerText.slice(0,300));
    };
    const slug = value => value.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
    const compact = raw => {
        const brand = raw.BRAND || '';
        const title = raw.NAME.toLowerCase().startsWith(brand.toLowerCase()) ? raw.NAME : brand + ' ' + raw.NAME;
        const taxonomy = raw.PRIMARY_TAXONOMY || {};
        const price = raw.PRICES?.EN;
        if (!price?.PRICE || !raw.IS_BWS || !/beer|lager|ale|stout|porter|bitter|cider/i.test(
            [taxonomy.DEPT_NAME, taxonomy.AISLE_NAME, taxonomy.SHELF_NAME].join(' '))) return null;
        const category = taxonomy.SHELF_NAME || taxonomy.AISLE_NAME || taxonomy.DEPT_NAME;
        if (/nitrosurge.{0,8}device\s*-\s*easy to use/i.test(title)) return null;
        return {
            sku: raw.CIN, title: title.trim(), brand, category, size: raw.PACK_SIZE,
            price: price.PRICE, previous: price.WASPRICE,
            retailer_per_litre: /\/LT$/i.test(price.PRICEPERUOMFORMATTED) ? price.PRICEPERUOM : null,
            in_stock: Object.values(raw.STOCK || {}).some(quantity => quantity > 0),
            offer: [...(price.OFFER && price.OFFER !== 'List' ? [price.OFFER] : []),
                ...(raw.PROMOS?.EN || []).map(promo => promo.NAME)].filter(Boolean).join(' / '),
            image: raw.IMAGE_ID ? 'https://asdagroceries.scene7.com/is/image/asdagroceries/' + raw.IMAGE_ID + '?$PDPImageProd$' : null,
            url: location.origin + '/groceries/product/' + slug(category) + '/' + slug(title) + '/' + raw.CIN
        };
    };
    let products = [];
    for (let step = 0; step < 80 && !products.length; step++) {
        check();
        products = readPage();
        if (!products.length) await pause(250);
    }
    if (!products.length) {
        if (/no (?:products|results)|couldn.t find/i.test(document.body.innerText)) return {rows: [], listed: 0, reported: 0};
        throw new Error('No product grid at ' + location.href);
    }
    const seen = new Map();
    let reported = null;
    for (;;) {
        check();
        const range = document.querySelector('[data-testid=txt-pagination]');
        reported = Number(range?.textContent.match(/items of\s*(\d+)/i)?.[1]) || reported;
        for (const product of products) seen.set(product.CIN, product);
        const next = document.querySelector('[data-testid=btn-pagination-next]');
        if (!next || next.disabled) break;
        const old = products.map(product => product.CIN).join(',');
        next.click();
        for (let step = 0; step < 100; step++) {
            check();
            await pause(160);
            products = readPage();
            if (products.length && products.map(product => product.CIN).join(',') !== old) break;
        }
        if (!products.length || products.map(product => product.CIN).join(',') === old)
            throw new Error('Pagination did not advance at ' + location.href);
    }
    return {rows: [...seen.values()].map(compact).filter(Boolean), listed: seen.size, reported};
}
"""

DETAIL = r"""
async rows => {
    const results = {};
    let cursor = 0;
    let blocked;
    const worker = async () => {
        while (!blocked && cursor < rows.length) {
            const row = rows[cursor++];
            try {
                const response = await fetch(row.url);
                const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
                if ([403, 429, 503].includes(response.status) ||
                    /attention required|just a moment|access denied|verify.{0,20}human/i.test(doc.title)) {
                    blocked = 'HTTP ' + response.status + ' ' + doc.title;
                    break;
                }
                if (!response.ok) {
                    results[row.sku] = {error: response.status};
                    continue;
                }
                const product = JSON.parse(doc.querySelector('#mobify-data').text)
                    .__PRELOADED_STATE__.pageProps.pageData.initialProduct;
                if (!product) {
                    results[row.sku] = {error: 'Missing product details'};
                    continue;
                }
                const data = JSON.parse(product.c_BRANDBANK_JSON || '{}');
                const origin = (data.country || []).find(entry => /origin/i.test(entry.nameValue));
                const brewed = [data.manufacturersAddress, data.provenanceStatement, data.companyAddress]
                    .filter(Boolean).join('\n');
                const brewMatch = brewed.match(/brewed by\s*:?\s*([^,\n]+)/i);
                results[row.sku] = {
                    origin: origin?.lookupValue || origin?.text,
                    abv: data.generalAlcoholData?.find(field => /alcohol by volume/i.test(field.nameValue))?.text,
                    brewer: brewMatch?.[1]?.trim(),
                    image: doc.querySelector('meta[property="og:image"]')?.content,
                    url: doc.querySelector('link[rel=canonical]')?.href || product.originalUrl || response.url,
                };
            } catch (error) {
                results[row.sku] = {error: String(error)};
            }
            await new Promise(resolve => setTimeout(resolve, 150));
        }
    };
    await Promise.all(Array.from({length: 3}, worker));
    return {results, blocked: blocked || null};
}
"""


def scrape(page):
    rows = {}
    counts = {}
    for name, url in CATEGORIES.items():
        visit(page, url)
        data = page.evaluate(LIST)
        counts[name] = {"listed": data["listed"], "reported": data["reported"], "kept": len(data["rows"])}
        rows.update((row["sku"], row) for row in data["rows"])
    result = page.evaluate(DETAIL, list(rows.values()))
    details = result["results"]
    for sku, row in rows.items():
        row["details"] = details.get(sku, {})
    meta = {"catalogues": counts, "details_retrieved": sum("error" not in d for d in details.values())}
    if result["blocked"]:
        meta["detail_blocker"] = result["blocked"]
    return {"meta": meta, "rows": list(rows.values())}


def collect() -> list[dict]:
    """Collect normalized Asda UK beers (uses xvfb-run + headed Chromium on Linux)."""
    xvfb_run = os.environ.get("XVFB_RUN", "").strip()
    chromium_bin = os.environ.get("CHROMIUM_BIN", "").strip()
    if xvfb_run or (sys.platform.startswith("linux") and not os.environ.get("DISPLAY")):
        xvfb_cmd = xvfb_run or "xvfb-run"
        with tempfile.TemporaryDirectory(prefix="asda-uk-") as tmpdir:
            out_path = Path(tmpdir) / "asda_uk.json"
            cmd = [
                xvfb_cmd,
                "-a",
                "-s",
                "-screen 0 1366x900x24",
                sys.executable,
                "-m",
                "albertwine.stores.gb.asda",
                "--headed",
                "--output",
                str(out_path),
            ]
            if chromium_bin:
                cmd.extend(["--executable-path", chromium_bin])
            subprocess.run(cmd, check=True)
            data = json.loads(out_path.read_text(encoding="utf-8"))
            return list(data.get("beers") or [])

    from playwright.sync_api import sync_playwright

    launch_kwargs: dict = {"headless": True}
    if chromium_bin:
        launch_kwargs["executable_path"] = chromium_bin
    with sync_playwright() as playwright, playwright.chromium.launch(**launch_kwargs) as browser:
        capture = scrape(browser.new_page(viewport={"width": 1280, "height": 800}))
    beers, _ = normalize_capture("asda_uk", capture)
    return beers


if __name__ == "__main__":
    main("asda_uk", scrape)
