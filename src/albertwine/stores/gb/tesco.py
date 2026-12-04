"""Collect Tesco category data in a browser and write a normalized snapshot."""

from albertwine.stores.gb.common import run, normalize, single_pack_price

STORE = "tesco_uk"
URL = "https://www.tesco.com/shop/en-GB/browse/groceries-and-essentials/drinks/beer-and-cider"
COLLECT = r"""async ({url}) => {
    async function read(page, count) {
        const target = new URL(url);
        target.search = new URLSearchParams({page, count, sortBy: 'relevance'});
        const response = await fetch(target, {signal: AbortSignal.timeout(30000)});
        const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
        const data = doc.querySelector('script[type="application/discover+json"]');
        if (!response.ok || !data) throw Error(
            `${response.status} ${target}: ${doc.title} ${doc.body.textContent.replace(/\s+/g, ' ').trim().slice(0, 500)}`
        );
        const cache = JSON.parse(data.text)['mfe-orchestrator'].props.apolloCache;
        const listing = Object.entries(cache.ROOT_QUERY).find(([key]) => key.startsWith('category('))[1];
        if (listing.info.page !== page || !Array.isArray(listing.results) || listing.results.length === 0)
            throw Error(`Invalid Tesco listing on page ${page}`);
        const links = new Map([...doc.querySelectorAll('a[href*="/products/"]')].map(a => {
            const href = new URL(a.getAttribute('href'), url);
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
    let count = 48;
    let first;
    try {
        first = await read(1, count);
    } catch {
        count = 24;
        first = await read(1, count);
    }
    const pageSize = first.info.pageSize || count;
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
