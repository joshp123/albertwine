"""Pack, price and category parsing shared by the M&S and Waitrose collectors."""

import re


def first_match(pattern, text):
    match = re.search(pattern, text, re.I)
    return match.group(1).strip() if match else None


def money(text):
    value = first_match(r"£\s*([0-9]+(?:\.[0-9]+)?)", text or "")
    return float(value) if value else None


NUMBER = r"\d+(?:[.,]\d+)?"
UNIT = r"m[lℓ]|cl|lit(?:re|er)s?|[lℓ]"
MEASURE = rf"({NUMBER})\s*({UNIT})\b"
WORD_COUNTS = dict(zip(
    "two three four five six seven eight nine ten eleven twelve".split(), range(2, 13)
))


def pack_size(size, title, description=""):
    """Retailers can give either the total or one serving in their size field."""
    for source in (size, title, description):
        match = re.search(rf"\b(\d+)\s*[x×]\s*{MEASURE}", source, re.I)
        if match:
            count, amount, unit = match.groups()
            ml = millilitres(amount, unit)
            return int(count), ml, int(count) * ml / 1000

    count = first_match(
        r"\b(\d+)\s*[- ]?\s*(?:packs?|cans?|bottles?)\b",
        title,
    )
    if not count:
        count = first_match(r"\b(?:pack of|contains|case of)\s+(\d+)\b", description)
    word_count = first_match(
        rf"\b({'|'.join(WORD_COUNTS)})[- ]pack\b", description
    )
    count = int(count) if count else WORD_COUNTS.get((word_count or "").lower(), 1)

    match = re.search(MEASURE, size or title, re.I)
    if not match:
        return count, None, None
    amount, unit = match.groups()
    ml = millilitres(amount, unit)
    if not ml:
        return count, None, None
    if count == 1 and ml >= 1000:
        leading_count = first_match(r"^([2-9]|1\d)\s+(?=[A-Z])", title)
        count = int(leading_count) if leading_count else count
    if count > 1 and ml >= 1000:
        return count, ml // count if ml % count == 0 else None, ml / 1000
    return count, ml, count * ml / 1000


def millilitres(amount, unit):
    factor = {"m": 1, "c": 10, "l": 1000}.get(unit.lower()[0], 1000)
    return round(float(amount.replace(",", ".")) * factor)


def category_for(title, category):
    if category == "cider" or re.search(r"\bcider\b", title, re.I):
        return "cider"
    for label, pattern in [
        ("stout", r"\bstout\b"), ("porter", r"\bporter\b"),
        ("lager", r"\b(?:lager|pils(?:ner|ener)?|helles)\b"),
        ("ale", r"\b(?:ale|ipa|bitter)\b"),
    ]:
        if re.search(pattern, title, re.I):
            return label
    return "beer"


def normalized(*, store, sku, title, brand, category, size, abv, origin, brewer,
               in_stock, price, regular, was, offer, image, url, description="",
               alcohol_free=False):
    count, ml, litres = pack_size(size, title, description)
    title_abv = first_match(r"\b(\d+(?:\.\d+)?)\s*%", title)
    if abv is None and title_abv is not None:
        abv = float(title_abv)
    alcohol_free = alcohol_free or (abv is not None and abv <= 0.5) or bool(
        re.search(r"\b(?:alcohol[- ]free|non[- ]alcoholic|0\.0)\b", title, re.I)
    )
    return {
        "store": store, "sku": sku, "title": title, "brand": brand,
        "category": category_for(title, category), "is_alcohol_free": alcohol_free,
        "pack_count": count, "unit_ml": ml, "volume_l": litres, "size": size,
        "abv": abv, "origin": origin, "brewer": brewer, "in_stock": in_stock,
        "price_gbp": price, "regular_price_gbp": regular, "price_was_gbp": was,
        "gbp_per_litre": round(price / litres, 2) if litres and price is not None else None,
        "is_offer": bool(offer or was), "discount_desc": offer,
        "image_url": image, "product_url": url,
    }
