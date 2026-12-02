"""Scrape Ocado's public grocery catalogue in Chromium.

Run with: uv run --with playwright python ocado_uk.py
"""
from albertwine.stores.gb.asda_ocado_common import main, visit

ROOT = "https://www.ocado.com/categories/beer-wine-spirits"
CATEGORIES = {
    "beer": ROOT + "/beer/964da0b4-6d94-4958-8442-1aa908da8167",
    "cider": ROOT + "/cider/76df5c85-fd00-4e2c-b750-1722857e7ca4",
    "low-alcohol": ROOT + "/low-alcohol-alcohol-free/c0dcd96b-d76c-4d0c-91ae-8554278daee2",
}

LIST = r"""
async () => {
    const pause = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));
    const state = () => {
        const main = document.querySelector('main');
        let fiber = main?.[Object.keys(main).find(key => key.startsWith('__reactFiber'))];
        for (; fiber; fiber = fiber.return) {
            const store = fiber.memoizedProps?.store;
            if (store?.getState) return store.getState().data.products;
        }
    };
    const groupsOf = products => products?.catalogue.data?.productGroups;
    let products;
    for (let step = 0; step < 80; step++) {
        if (/verify that you.re not a robot|verify you are human/i.test(document.body.innerText))
            throw new Error(document.title + ': ' + document.body.innerText.slice(0,300));
        products = state();
        if (groupsOf(products)) break;
        await pause(250);
    }
    if (!groupsOf(products)) throw new Error('Product catalogue missing at ' + location.href);
    let complete = false;
    for (let step = 0; step < 180; step++) {
        const listing = products.catalogue.data;
        if (!listing.nextPageToken && groupsOf(products).every(
            group => group.products.every(id => products.productEntities[id])
        )) {
            complete = true;
            break;
        }
        window.scrollTo(0, document.body.scrollHeight);
        await pause(400);
        products = state();
    }
    if (!complete) throw new Error('Catalogue pagination did not finish at ' + location.href);
    const listing = products.catalogue.data;
    const groupProducts = [...new Set(listing.productGroups.flatMap(group => group.products))];
    const rows = [];
    for (const id of groupProducts) {
        const product = products.productEntities[id];
        const path = product.categoryPath || [];
        if (path.includes('Fizzy Drinks') || !path.slice(1).some(x => /\bbeer\b|lager|\bale\b|stout|porter|\bcider\b/i.test(x)) ||
            /equipment|glassware/i.test(product.name) || !product.price?.current?.amount) continue;
        if (path.some(x => /equipment/i.test(x)) && !product.size?.value?.match(/\d\s*(?:ml|cl|l)\b/i)) continue;
        const price = product.price;
        rows.push({
            sku: product.retailerProductId, title: product.name, brand: product.brand,
            category: path.slice(1).join(' / '), size: product.size?.value,
            price: price.current.amount, previous: price.original?.amount,
            retailer_per_litre: price.unit?.label?.endsWith('.per.litre') ? price.unit.current?.amount : null,
            in_stock: product.available === true,
            offer: [...new Set((product.offers || (product.offer ? [product.offer] : []))
                .map(offer => offer.description).filter(Boolean))].join(' / '),
            image: product.image?.src,
            url: location.origin + '/products/beer/' + product.retailerProductId,
        });
    }
    return {rows, listed: groupProducts.length, reported: listing.currentCategory?.productCount};
}
"""

DETAIL = r"""
async rows => {
    const result = {};
    let cursor = 0;
    let blocked;
    let failures = 0;
    const pause = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));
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
                    await pause(1500 * (attempt + 1));
                }
                if (blocked) break;
                if (!response.ok) {
                    // Edge rate limits hit single product pages; only a run of them means a real block.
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
            await pause(200 + Math.random() * 150);
        }
    };
    await Promise.all(Array.from({length: 3}, worker));
    if (blocked) throw new Error(blocked);
    return result;
}
"""


def scrape(page):
    rows = {}
    counts = {}
    for name, url in CATEGORIES.items():
        visit(page, url)
        data = page.evaluate(LIST)
        counts[name] = {"listed": data["listed"], "reported": data.get("reported"), "kept": len(data["rows"])}
        for row in data["rows"]:
            rows.setdefault(row["sku"], row)
    details = page.evaluate(DETAIL, list(rows.values()))
    for sku, row in rows.items():
        row["details"] = details[sku]
    meta = {"catalogues": counts, "details_retrieved": sum("error" not in d for d in details.values())}
    return {"meta": meta, "rows": list(rows.values())}


if __name__ == "__main__":
    main("ocado_uk", scrape)
