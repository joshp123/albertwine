"""Collect Tesco category data in a browser and write a normalized snapshot."""

from albertwine.stores.gb.common import run, normalize, single_pack_price

STORE = "tesco_uk"
URL = "https://www.tesco.com/shop/en-GB/browse/groceries-and-essentials/drinks/beer-and-cider"
COLLECT = r"""async ({url}) => {
    function parseDoc(doc, page, baseUrl) {
        const data = doc.querySelector('script[type="application/discover+json"]');
        if (!data) return null;
        const cache = JSON.parse(data.text)['mfe-orchestrator'].props.apolloCache;
        const entry = Object.entries(cache.ROOT_QUERY).find(([key]) => key.startsWith('category('));
        if (!entry) return null;
        const listing = entry[1];
        if (listing.info.page !== page || !Array.isArray(listing.results) || listing.results.length === 0)
            return null;
        const links = new Map([...doc.querySelectorAll('a[href*="/products/"]')].map(a => {
            const href = new URL(a.getAttribute('href'), baseUrl);
            return [href.pathname.split('/').pop(), href.href];
        }));
        const products = listing.results.map(({node}) => {
            const p = node && cache[node.__ref];
            if (!p) return null;
            return {
                id: p.id, title: p.title, category: p.shelfName, brand: p.brandName,
                price: p.price?.actual, unitPrice: p.price?.unitPrice, unit: p.price?.unitOfMeasure,
                inStock: p.isForSale === true && p.status === 'AvailableForSale',
                image: p.defaultImageUrl, url: links.get(p.id), marketplace: !!p.seller,
                offers: p.promotions?.map(ref => {
                    const offer = cache[ref.__ref] ?? ref;
                    return {text: offer.description, unit: offer.unitSellingInfo,
                            before: offer.price?.beforeDiscount, after: offer.price?.afterDiscount};
                }) ?? []
            };
        }).filter(Boolean);
        return {info: listing.info, products};
    }
    async function read(page, count) {
        const target = new URL(url);
        target.search = new URLSearchParams({page, count, sortBy: 'relevance'});
        const response = await fetch(target, {signal: AbortSignal.timeout(30000)});
        const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
        const parsed = response.ok ? parseDoc(doc, page, url) : null;
        if (!parsed) throw Error(
            `${response.status} ${target}: ${doc.title} ${doc.body.textContent.replace(/\s+/g, ' ').trim().slice(0, 500)}`
        );
        return parsed;
    }
    // Reuse already-hydrated page 1 from the initial tab when Chrome opened count>=48 directly
    let first = null;
    try {
        if (typeof document !== 'undefined') {
            const tabFirst = parseDoc(document, 1, url);
            if (tabFirst && (tabFirst.info.pageSize || 0) >= 48) first = tabFirst;
        }
    } catch {}
    if (!first) {
        for (const cnt of [96, 48, 24]) {
            try {
                first = await read(1, cnt);
                break;
            } catch (err) {
                if (cnt === 24) throw err;
            }
        }
    }
    const pageSize = first.info.pageSize || 96;
    const totalPages = Math.ceil(first.info.total / pageSize);
    const byPage = new Map([[1, first.products]]);
    const remaining = [];
    for (let p = 2; p <= totalPages; p++) remaining.push(p);

    // Polite small concurrency (3); immediately stop parallel dispatch on the first throttle/failure
    const pause = ms => new Promise(r => setTimeout(r, ms));
    let cursor = 0;
    let throttled = false;
    const retryPages = [];
    const fetchAndStore = async p => {
        const res = await read(p, pageSize);
        if (Math.abs(res.info.total - first.info.total) > 25)
            throw Error(`Tesco listing total drifted (${first.info.total} -> ${res.info.total})`);
        byPage.set(p, res.products);
    };
    const worker = async () => {
        while (!throttled && cursor < remaining.length) {
            const p = remaining[cursor++];
            try {
                await fetchAndStore(p);
            } catch {
                throttled = true;
                retryPages.push(p);
                return;
            }
        }
    };
    await Promise.all(Array.from({length: Math.min(3, remaining.length)}, worker));
    if (throttled) {
        await pause(1200);
        const serialQueue = [
            ...new Set([...retryPages, ...remaining.slice(cursor)]),
        ].filter(p => !byPage.has(p)).sort((a, b) => a - b);
        for (const p of serialQueue) {
            await pause(400);
            try {
                await fetchAndStore(p);
            } catch {
                await pause(2000);
                await fetchAndStore(p);
            }
        }
    }
    const pages = [];
    for (let p = 1; p <= totalPages; p++) pages.push(byPage.get(p));
    return [{url, total: first.info.total, pages}];
}"""


def convert(p):
    offers = [offer for offer in p["offers"] if offer.get("text")]
    current = regular = p.get("price")
    was = None
    for offer in offers:
        text = offer["text"]
        if "clubcard price" in text.lower():
            current = single_pack_price(text, current)
        elif offer.get("before") and offer.get("after") == regular:
            was = offer["before"]
            regular = was
    return normalize(STORE, p, current, regular, was, [offer["text"] for offer in offers])


if __name__ == "__main__":
    run(STORE, URL, COLLECT, convert)
