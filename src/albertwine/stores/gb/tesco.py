"""Collect Tesco category data in a browser and write a normalized snapshot."""

from albertwine.stores.gb.common import run, normalize, single_pack_price

STORE = "tesco_uk"
URL = "https://www.tesco.com/shop/en-GB/browse/groceries-and-essentials/drinks/beer-and-cider"
COLLECT = r"""async ({url}) => {
    async function read(page) {
        const target = new URL(url);
        target.search = new URLSearchParams({page, count: 24, sortBy: 'relevance'});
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
    const first = await read(1);
    const pages = [first.products];
    for (let page = 2; page <= Math.ceil(first.info.total / first.info.pageSize); page++) {
        const result = await read(page);
        if (Math.abs(result.info.total - first.info.total) > 25)
            throw Error(`Tesco listing total drifted (${first.info.total} -> ${result.info.total})`);
        pages.push(result.products);
    }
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
