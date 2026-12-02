"""Collect Sainsbury's category data in a browser and write a normalized snapshot."""

from albertwine.stores.gb.common import run, normalize

STORE = "sainsburys_uk"
URL = "https://www.sainsburys.co.uk/groceries/browse/beer-wine-and-spirits/beer/c:1019285"
COLLECT = r"""async ({url}) => {
    const base = new URL('../', url).href;
    const paths = [
        'beer/c:1019285',
        'cider/c:1019270',
        'low-and-no-alcohol/low-and-no-alcohol-beer/c:1057812',
        'low-and-no-alcohol/low-and-no-alcohol-cider/c:1057815',
    ];
    function impressions(value) {
        if (!value || typeof value !== 'object') return null;
        if (value.eventName === 'productImpressions' && value.page?.startsWith('web:groceries:'))
            return value;
        for (const nested of Object.values(value)) {
            const match = impressions(nested);
            if (match) return match;
        }
        return null;
    }
    async function read(path, page) {
        const target = base + path + (page === 1 ? '' : '/opt/page:' + page);
        const response = await fetch(target, {signal: AbortSignal.timeout(30000)});
        const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
        const prefix = 'self.__next_f.push(';
        const flight = [...doc.scripts].filter(s => s.text.startsWith(prefix + '[1,'))
            .map(s => JSON.parse(s.text.slice(prefix.length, -1))[1]).join('');
        const lines = flight.split('\n');
        const record = lines.find(line => line.includes('"eventName":"productImpressions"')
            && line.includes('"page":"web:groceries:'));
        if (!response.ok || !record) throw Error(
            `${response.status} ${target}: ${doc.title} ${doc.body.textContent.replace(/\s+/g, ' ').trim().slice(0, 500)}`
        );
        const event = impressions(JSON.parse(record.slice(record.indexOf(':') + 1)));
        const total = Number(flight.match(/"data_productList_numberOfProducts":(\d+)/)?.[1]);
        if (Number(event.pageNumber) !== page || !total || !event.products.length)
            throw Error(`Invalid Sainsbury's listing at ${target}`);
        const promoted = lines.filter(line => line.includes('"product":{"sainId"')
            && line.includes('"carouselKey"'))
            .map(line => JSON.parse(line.slice(line.indexOf(':') + 1))[3].product);
        const products = [...event.products, ...promoted].map(p => ({
            id: p.product_uid, title: p.name, category: p.categories?.[0]?.name,
            brand: p.brand?.name ?? p.brand_name, price: p.retail_price?.price,
            unitPrice: p.unit_price?.price, unit: p.unit_price?.measure,
            inStock: p.is_available, image: p.image,
            url: new URL(p.full_url.replace(/^:\/\//, 'https://')
                .replace('/gol-ui/product/', '/groceries/product/'), url).href,
            offers: p.promotions?.map(o => ({
                text: o.strap_line, original: o.original_price,
                nectar: o.is_nectar, group: o.promo_group
            })) ?? [],
        }));
        const next = doc.querySelector('[data-testid="pagination-button-next"]');
        return {total, products, next: !!next && next.getAttribute('aria-disabled') !== 'true'};
    }
    const catalogs = [];
    for (const path of paths) {
        const first = await read(path, 1);
        const pages = [first.products];
        let more = first.next;
        for (let page = 2; more; page++) {
            const result = await read(path, page);
            if (result.total !== first.total || page > first.total)
                throw Error(`Invalid pagination for ${path}`);
            pages.push(result.products);
            more = result.next;
        }
        catalogs.push({url: base + path, total: first.total, pages});
    }
    return catalogs;
}"""


def convert(p):
    offers = p["offers"]
    current = regular = p.get("price")
    was = None
    descriptions = []
    for offer in offers:
        description = offer.get("text")
        original = offer.get("original")
        single = offer.get("group") == "simple"
        if single and original is not None and current is not None and original > current:
            regular = original
            if offer.get("nectar"):
                if not description or description.startswith("Buy 1 for"):
                    description = f"£{current:.2f} Nectar Price"
            else:
                was = original
        if description:
            descriptions.append(description)
    return normalize(STORE, p, current, regular, was, descriptions)


if __name__ == "__main__":
    run(STORE, URL, COLLECT, convert)
