"""HEMA catalogue paging and the quantities shoppers see at checkout."""

import json
from html import escape

import pytest

from albertwine.stores import collect_store
from albertwine.stores.nl import hema


def page(sku, label, price, price_html="", next_link=""):
    item = {
        "id": sku, "name": "Example brut - 0,75 L", "productTypename": "wijn",
        "subproductTypename": "mousserend", "stockStatus": "IN_STOCK",
        "price": price, "promoLabel": label,
    }
    thumb = {"pid": sku, "href": f"/eten-drinken/wijn/mousserende-wijn/{sku}.html", "src": "bottle.jpg"}
    return f"""
        {next_link}
        <div data-gtmdata="{{&quot;searchResultsProduct&quot;:2}}">
          <div data-gtmproduct="{escape(json.dumps(item))}" data-minquantity="3">
            <img data-thumb="{escape(json.dumps(thumb))}">
            {price_html}
          </div>
        </div>
    """.encode()


def test_hema_collects_shelf_prices_alongside_online_promos(monkeypatch):
    next_url = hema.CATEGORY + "?start=1"
    pages = {
        hema.CATEGORY: page("100", "6=5 | alleen online", "8.99", next_link=f'<link rel="next" href="{next_url}">'),
        next_url: page("101", "korting", "6.74", '<span class="price-info discount-info"><span>8</span>.<sup>99</sup></span>'),
    }
    monkeypatch.setattr(hema, "http_request", pages.__getitem__)
    bulk, reduced = collect_store("hema", "wine")
    assert (bulk["title"], bulk["volume_ml"]) == ("Example brut", 750)
    assert (bulk["price_eur"], bulk["multibuy_effective_unit_eur"]) == (8.99, 7.49)
    assert (bulk["min_qualifying_qty"], bulk["online_min_order_qty"]) == (6, 3)
    assert bulk["promo_eligibility"] == "ONLINE_ONLY"
    assert (reduced["price_eur"], reduced["regular_price_eur"]) == (6.74, 8.99)
    assert reduced["is_offer"] and not reduced["is_multibuy"]


def test_hema_refuses_incomplete_catalogue(monkeypatch):
    monkeypatch.setattr(hema, "http_request", lambda url: page("100", "empty", "7.99"))
    with pytest.raises(ValueError, match="1 of 2"):
        collect_store("hema", "wine")
