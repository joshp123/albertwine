"""Turn one Sainsbury's product into a normalized listing."""

from albertwine.stores.gb.common import normalize

STORE = "sainsburys_uk"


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
