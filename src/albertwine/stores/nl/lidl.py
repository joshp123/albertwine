#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pypdf>=4.0"]
# ///
"""Lidl NL wine catalogue & live digital leaflet collector (plus shared De Grote Hamersma parser).

Combines two public, no-login data sources for Lidl NL:
  1. De Grote Hamersma (https://www.degrotehamersma.nl/wijn/?_sfm_search_salespoints=Lidl
     and /alcoholvrij/?_sfm_search_salespoints=Lidl):
     shelf prices, vintages, grapes, regions, ABV, tasting dates, tasting notes,
     and Harold Hamersma scores (including Sterwijn picks).
  2. Schwarz Digital Leaflets API (https://www.lidl.nl/c/service-contact-folders/s10008124
     -> https://endpoints.leaflets.schwarz/v4/flyer?flyer_identifier=<slug>
     -> selectable PDF text layer on assets.leaflets.schwarz):
     live weekly, weekend, and seasonal (e.g. Deluxe Kerst) wine listings with exact
     shelf prices, Lidl Plus promo prices, discount percentages, and validity dates.

Cross-platform PDF extraction cascade (Linux + macOS):
  1. Python `pypdf` (in-process, exact (x, y) coordinates via visitor_text)
  2. `pdftotext -bbox-layout` (poppler-utils on Linux/macOS, exact (x, y) bounding boxes)
  3. `uv run --with pypdf` helper subprocess (when invoked with bare python3)

Also supports `--store aldi` (delegating to `aldi_sync.py`) for convenience.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import html as html_lib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import date, datetime
from pathlib import Path
from typing import Any

from albertwine.stores.common import (  # noqa: E402
    amsterdam_today,
    amsterdam_today_date,
    atomic_write_json,
    connect_store_db,
    detect_alcohol_free,
    finish_sync_run,
    http_request,
    infer_wine_type,
    parse_iso_date,
    parse_volume_ml,
    save_store_snapshot,
    start_sync_run,
    strip_private_fields,
    summarize_records,
)

DEFAULT_STORES_DB = os.environ.get(
    "STORES_DB", str(Path(os.environ.get("ALBERTWINE_DATA", "data")) / ".cache" / "stores.sqlite")
)

HAMERSMA_BASE = "https://www.degrotehamersma.nl"
LIDL_FOLDERS_URL = "https://www.lidl.nl/c/service-contact-folders/s10008124"
SCHWARZ_FLYER_API = "https://endpoints.leaflets.schwarz/v4/flyer"

DUTCH_FULL_MONTHS: dict[str, int] = {
    "januari": 1,
    "februari": 2,
    "maart": 3,
    "april": 4,
    "mei": 5,
    "juni": 6,
    "juli": 7,
    "augustus": 8,
    "september": 9,
    "oktober": 10,
    "november": 11,
    "december": 12,
}

SCORE_LABELS: dict[float, str] = {
    7.0: "7",
    7.25: "7+",
    7.5: "7,5",
    7.75: "8-",
    8.0: "8",
    8.25: "8+",
    8.5: "8,5",
    8.75: "9-",
    9.0: "9",
    9.25: "9+",
    9.5: "9,5",
    9.75: "10-",
    10.0: "10",
}

WINE_KEYWORD_RE = re.compile(
    r"\b("
    r"wijn|wijnen|rode wijn|witte wijn|rosé|rose wijn|"
    r"prosecco|cava|champagne|spumante|frizzante|cr[eé]mant|semi\s*secco|mousserend|brut|"
    r"chardonnay|merlot|sauvignon|cabernet|pinot|primitivo|shiraz|syrah|malbec|"
    r"riesling|verdejo|viognier|chenin|fiano|pecorino|vermentino|gr[uü]ner|moscato|muscat|"
    r"tempranillo|garnacha|grenache|sangiovese|nebbiolo|barbera|montepulciano|monastrell|"
    r"rioja|chianti|bordeaux|bourgogne|chablis|sancerre|ch[aâ]teauneuf|c[oô]tes\s+du\s+rh[oô]ne|"
    r"sauternes|brunello|barolo|barbaresco|amarone|valpolicella|ripasso|beaujolais|"
    r"m[eé]doc|saint-[eé]milion|elzas|elsass|puglia|treviso|venezie|"
    r"port|sherry|vermouth|madeira|marsala|gl[uü]hwein|bisschopswijn|"
    r"allini|freixenet|filolama|ambleside|wilhelm\s+holt|giulio\s+pasotti|fantini\s+giro"
    r")\b",
    re.IGNORECASE,
)

NON_WINE_BLOCK_RE = re.compile(
    r"\b("
    r"bier|likeur|cremelikeur|baileys|aperitivo|bitterol|limoncello|amaretto|"
    r"whisky|whiskey|vodka|gin\b|rum\b|cognac|brandy|jenever|"
    r"jam\b|salami|coppa|fuet|worsten|biefstuk|porchetta|beenham|zalm|kaas|"
    r"ragout|pastei|pat[eé]|tartaar|saladeschotel|soep|azijn|mosterd|saus|"
    r"adventkalender|chocolade|taartje|tiramisu|stol|ijstaart|mochi|mayonaise|frites|"
    r"orangina|magnum|hak\b|hertog\s+jan|rookworst|worstletter|kalfsrolletjes|lamskoteletten|"
    r"marinade|portsaus"
    r")\b",
    re.IGNORECASE,
)

BOTTLE_VOL_RE = re.compile(
    r"\b(0[,.]75\s*l|750\s*ml|75\s*cl|0[,.]5\s*l|500\s*ml|50\s*cl|"
    r"0[,.]375\s*l|375\s*ml|37[,.]5\s*cl|1[,.]5\s*l|1500\s*ml|1(?:[,.]0)?\s*l|1000\s*ml)\b",
    re.IGNORECASE,
)

PRICE_TOKEN_RE = re.compile(r"\b(\d{1,2})\s*\.\s*(\d{2})\b")

MATCH_STOPWORDS = {
    "lidl",
    "aldi",
    "deluxe",
    "wijn",
    "rood",
    "wit",
    "rode",
    "witte",
    "doc",
    "dop",
    "igp",
    "igt",
    "aop",
    "aoc",
    "bio",
    "biologisch",
    "biologische",
    "organic",
    "premium",
    "premieum",
    "de",
    "du",
    "des",
    "la",
    "le",
    "les",
    "della",
    "delle",
    "del",
    "di",
    "van",
    "en",
    "met",
}


def _strip_tags(raw: str | None) -> str:
    if not raw:
        return ""
    text = re.sub(r"<[^>]+>", " ", raw)
    text = html_lib.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_match_text(text: str | None) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFKD", text)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.lower()
    # Common Dutch/German/French spelling variants seen in Lidl flyers vs Hamersma
    s = s.replace("elsass", "alsace").replace("elzas", "alsace").replace("premieum", "premium")
    s = s.replace("chateauneuf-du-pape", "chateauneuf du pape")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def match_tokens(text: str | None) -> set[str]:
    toks = set(normalize_match_text(text).split())
    return {t for t in toks if len(t) >= 2 and t not in MATCH_STOPWORDS and not re.fullmatch(r"\d+", t)}


def slugify(text: str) -> str:
    s = normalize_match_text(text)
    return re.sub(r"\s+", "-", s).strip("-")[:80] or "unknown"


def parse_dutch_full_date(text: str | None) -> str | None:
    """Parse 'Geproefd op 4 november 2026' -> '2026-11-04'."""
    if not text:
        return None
    m = re.search(r"(\d{1,2})\s+([a-zA-Z]+)\s+(\d{4})", text)
    if not m:
        return None
    day = int(m.group(1))
    month = DUTCH_FULL_MONTHS.get(m.group(2).lower())
    year = int(m.group(3))
    if not month:
        return None
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def parse_hamersma_score_code(code: str | None) -> tuple[float | None, str | None, bool]:
    """Convert Hamersma SVG code like '851' -> (8.5, '8,5 ★', True), '825' -> (8.25, '8+', False)."""
    if not code or not code.isdigit():
        return None, None, False
    val = int(code)
    if val < 500 or val > 1001:
        return None, None, False
    is_ster = (val % 25) == 1
    base = val - 1 if is_ster else val
    score = round(base / 100.0, 2)
    label = SCORE_LABELS.get(score, f"{score:g}".replace(".", ","))
    if is_ster:
        label = f"{label} ★"
    return score, label, is_ster


def parse_hamersma_text_score(text: str | None) -> tuple[float | None, str | None, bool]:
    """Parse textual Hamersma score like '8-', '8+', '8,5', '9- ster', '8.5'."""
    if not text:
        return None, None, False
    s = text.strip().lower().replace(".", ",")
    is_ster = "ster" in s or "★" in s or "*" in s
    m = re.search(r"(\d{1,2})(?:,(\d))?\s*([+-])?", s)
    if not m:
        return None, None, False
    whole = int(m.group(1))
    dec = m.group(2)
    sign = m.group(3)
    if dec:
        score = float(f"{whole}.{dec}")
    elif sign == "+":
        score = whole + 0.25
    elif sign == "-":
        score = whole - 0.25
    else:
        score = float(whole)
    if not (5.0 <= score <= 10.0):
        return None, None, False
    score = round(score, 2)
    label = SCORE_LABELS.get(score, f"{score:g}".replace(".", ","))
    if is_ster:
        label = f"{label} ★"
    return score, label, is_ster


# ---------------------------------------------------------------------------
# De Grote Hamersma scraper (reused by both Lidl and Aldi sync scripts)
# ---------------------------------------------------------------------------


def _parse_hamersma_listing_cards(html: str, link_pat: str, is_af: bool) -> dict[str, dict[str, Any]]:
    """Extract (title, regular_price_eur) stubs from De Grote Hamersma listing cards."""
    stubs: dict[str, dict[str, Any]] = {}
    chunks = html.split("wine__simple wine__card")
    for ch in chunks[1:]:
        m_link = re.search(link_pat, ch)
        if not m_link:
            continue
        url = m_link.group(1)
        norm = url if url.endswith("/") else url + "/"
        m_name = re.search(r'<h6 class="wine__simple--name"[^>]*>(.*?)</h6>', ch, re.S)
        m_prod = re.search(r'<div class="wine__simple--producer"[^>]*>(.*?)</div>', ch, re.S)
        m_price = re.search(r'<h6 class="wine__simple--price"[^>]*>.*?€\s*([0-9]+(?:[.,][0-9]+)?)', ch, re.S)
        name = re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", m_name.group(1)))).strip() if m_name else ""
        prod = re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", m_prod.group(1)))).strip() if m_prod else ""
        # Strip trailing vintage year from producer line to match parse_hamersma_detail title composition
        prod_clean = re.sub(r"\s+(?:19|20)\d{2}\s*$", "", prod).strip()
        title = name
        if prod_clean and prod_clean.lower() not in name.lower():
            title = f"{prod_clean} {name}".strip()
        price_eur: float | None = None
        if m_price:
            try:
                price_eur = round(float(m_price.group(1).replace(",", ".")), 2)
            except ValueError:
                price_eur = None
        color_seg = ""
        m_col = re.search(r"/(?:alcoholvrij/)?wijn/([a-z-]+)/\d+/", norm)
        if m_col:
            color_seg = m_col.group(1).lower()
        if "mousserend" in color_seg:
            wtype = "sparkling"
        elif "rose" in color_seg:
            wtype = "rose"
        elif "wit" in color_seg:
            wtype = "white"
        elif "rood" in color_seg:
            wtype = "red"
        else:
            wtype = "other"
        stubs[norm] = {
            "url": norm,
            "is_af": is_af,
            "is_alcohol_free": bool(is_af or detect_alcohol_free(title, [])),
            "wine_type": wtype,
            "title": title,
            "regular_price_eur": price_eur,
        }
    return stubs


def discover_hamersma_cards(
    salespoint: str,
    include_alcohol_free: bool = True,
    *,
    workers: int = 12,
) -> list[dict[str, Any]]:
    """Return listing-card stubs `{url, is_af, title, regular_price_eur}` for a salespoint."""
    found: dict[str, dict[str, Any]] = {}
    sections: list[tuple[str, str, bool]] = [
        ("wijn", r'href="(https://www\.degrotehamersma\.nl/wijn/[a-z-]+/\d+/[^"?#/]+/?)"', False),
    ]
    if include_alcohol_free:
        sections.append(
            (
                "alcoholvrij",
                r'href="(https://www\.degrotehamersma\.nl/alcoholvrij/wijn/[a-z-]+/\d+/[^"?#/]+/?)"',
                True,
            )
        )

    sp_q = urllib.parse.quote(salespoint)

    def _fetch_sec_page(section: str, page: int, is_af: bool) -> str | None:
        url = (
            f"{HAMERSMA_BASE}/{section}/"
            f"?_sfm_search_salespoints={sp_q}&_sf_sort_order=date+desc&sf_paged={page}"
        )
        try:
            return http_request(url, timeout=25).decode("utf-8", errors="replace")
        except Exception as exc:
            if page == 1 and is_af:
                print(f"  [hamersma] /{section} unavailable for {salespoint}: {exc}", file=sys.stderr)
                return None
            raise

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(sections)) as ex:
        first_bodies = list(ex.map(lambda s: _fetch_sec_page(s[0], 1, s[2]), sections))

    extra_tasks: list[tuple[str, str, bool, int]] = []
    for (section, link_pat, is_af), body1 in zip(sections, first_bodies):
        if not body1:
            continue
        card_stubs = _parse_hamersma_listing_cards(body1, link_pat, is_af)
        for u, st in card_stubs.items():
            found.setdefault(u, st)
        links1 = set(re.findall(link_pat, body1))
        for lk in sorted(links1):
            norm = lk if lk.endswith("/") else lk + "/"
            found.setdefault(norm, {"url": norm, "is_af": is_af, "title": "", "regular_price_eur": None})
        if not links1:
            continue
        page_nums = [int(x) for x in re.findall(r"sf_paged=(\d+)", body1)]
        max_page = max(page_nums) if page_nums else 1
        for p in range(2, max_page + 1):
            extra_tasks.append((section, link_pat, is_af, p))

    if extra_tasks:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(workers, len(extra_tasks)))) as ex:
            futs = {
                ex.submit(_fetch_sec_page, sec, p, is_af): (link_pat, is_af)
                for sec, link_pat, is_af, p in extra_tasks
            }
            for fut in concurrent.futures.as_completed(futs):
                link_pat, is_af = futs[fut]
                body = fut.result()
                if not body:
                    continue
                for u, st in _parse_hamersma_listing_cards(body, link_pat, is_af).items():
                    found.setdefault(u, st)
                for lk in sorted(set(re.findall(link_pat, body))):
                    norm = lk if lk.endswith("/") else lk + "/"
                    found.setdefault(norm, {"url": norm, "is_af": is_af, "title": "", "regular_price_eur": None})

    return [found[u] for u in sorted(found)]


def discover_hamersma_urls(
    salespoint: str,
    include_alcohol_free: bool = True,
    *,
    workers: int = 12,
) -> list[tuple[str, bool]]:
    """Return list of (detail_url, is_alcohol_free_section) for a Hamersma salespoint."""
    cards = discover_hamersma_cards(salespoint, include_alcohol_free=include_alcohol_free, workers=workers)
    return [(c["url"], bool(c["is_af"])) for c in cards]


def parse_hamersma_detail(
    url: str,
    html: str,
    *,
    store_key: str,
    salespoint_name: str,
    is_af_section: bool = False,
) -> dict[str, Any] | None:
    """Parse one De Grote Hamersma wine detail page into a normalized store record."""
    m_id = re.search(r"/(\d+)/[^/]+/?$", url)
    if not m_id:
        return None
    post_id = m_id.group(1)

    m_name = re.search(r'<h3 class="winebyslug__name">(.*?)</h3>', html, re.S)
    m_labels = re.search(r'<h5 class="winebyslug__labels">(.*?)</h5>', html, re.S)
    producer = _strip_tags(m_name.group(1)) if m_name else ""
    labels_raw = _strip_tags(m_labels.group(1)) if m_labels else ""

    # Extract trailing vintage year (e.g. "Giro Primitivo Puglia IGP 2025")
    vintage: int | None = None
    cuvee = labels_raw
    m_vint = re.search(r"\b(19[89]\d|20[0-3]\d)\s*$", cuvee)
    if m_vint:
        vintage = int(m_vint.group(1))
        cuvee = cuvee[: m_vint.start()].strip(" -–,")
    else:
        # Also check wineinfo__img <p>2025</p>
        m_img_v = re.search(r'class="wineinfo__img".*?<p>\s*(19[89]\d|20[0-3]\d)\s*</p>', html, re.S)
        if m_img_v:
            vintage = int(m_img_v.group(1))

    # Build clean title without duplicating producer name
    if producer and cuvee:
        if normalize_match_text(cuvee).startswith(normalize_match_text(producer)):
            title = cuvee
        else:
            title = f"{producer} {cuvee}"
    else:
        title = producer or cuvee
    if not title:
        m_og = re.search(r'<meta property="og:title" content="([^"]+)"', html)
        if m_og:
            title = html_lib.unescape(m_og.group(1)).replace(" - De Grote Hamersma", "").strip()
    if not title:
        return None

    # Tasting date
    m_date = re.search(r'<div class="winebyslug__left--date">(.*?)</div>', html, re.S)
    tasted_date = parse_dutch_full_date(_strip_tags(m_date.group(1))) if m_date else None
    if not tasted_date:
        m_pub = re.search(r'property="article:published_time"\s+content="([^"]+)"', html)
        tasted_date = parse_iso_date(m_pub.group(1)) if m_pub else None

    # Tasting note
    m_desc = re.search(r'<div class="winebyslug__left--description">(.*?)</div>', html, re.S)
    tasting_note = _strip_tags(m_desc.group(1)) if m_desc else None

    # Image URL
    m_img = re.search(r'<img[^>]*class="winebyslug__left--img"[^>]*src="([^"]+)"', html, re.S)
    image_url = m_img.group(1).strip() if m_img else None

    # Score (SVG filename e.g. cijfers/851.svg)
    m_score = re.search(r'cijfers/(\d{3,4})\.svg', html)
    hamersma_score, hamersma_score_label, hamersma_sterwijn = parse_hamersma_score_code(
        m_score.group(1) if m_score else None
    )

    # Color / type badges
    m_badge = re.search(r'<div class="wineinfo__badge">(.*?)</div>', html, re.S)
    badges = [_strip_tags(b) for b in re.findall(r"<span[^>]*>(.*?)</span>", m_badge.group(1), re.S)] if m_badge else []
    badges = [b for b in badges if b]

    # Country & region
    country: str | None = None
    region: str | None = None
    m_ctry = re.search(r'<div class="wineinfo__country">(.*?)</div>', html, re.S)
    if m_ctry:
        ctry_block = m_ctry.group(1)
        m_flag = re.search(r'title="([^"]+)"\s+class="flag"', ctry_block)
        flag_country = html_lib.unescape(m_flag.group(1)).strip() if m_flag else None
        spans = [_strip_tags(sp) for sp in re.findall(r"<span(?![^>]*class=\"flag\")[^>]*>(.*?)</span>", ctry_block, re.S)]
        spans = [sp for sp in spans if sp]
        if len(spans) >= 2:
            if spans[0].lower() != spans[-1].lower():
                region = spans[0]
            country = spans[-1]
        elif len(spans) == 1:
            country = spans[0]
        if not country and flag_country:
            country = flag_country

    origin = f"{country} / {region}" if (country and region) else (country or region)

    # Grapes, ABV, taste profile, and producer link from wineinfo__labels
    grapes: list[str] = []
    abv: float | None = None
    taste_profile: str | None = None
    m_wl = re.search(r'<div class="wineinfo__labels">(.*?)</div>\s*(?:<div class="wineinfo__|</div>)', html, re.S)
    wl_html = m_wl.group(1) if m_wl else ""
    if not wl_html:
        idx_wl = html.find('<div class="wineinfo__labels">')
        if idx_wl >= 0:
            end_wl = html.find('<div class="wineinfo__salepoints">', idx_wl)
            wl_html = html[idx_wl : end_wl if end_wl > idx_wl else idx_wl + 1500]

    for g in re.findall(r'href="https://www\.degrotehamersma\.nl/druif/[^"]+"><span[^>]*>(.*?)</span>', wl_html, re.S):
        g_clean = _strip_tags(g).rstrip("> ").strip()
        if g_clean and g_clean not in grapes:
            grapes.append(g_clean)

    for b_txt in re.findall(r'<div class="badge[^"]*">(.*?)</div>', wl_html, re.S):
        bt = _strip_tags(b_txt)
        m_abv = re.match(r"^(\d+(?:[,.]\d+)?)\s*%$", bt)
        if m_abv:
            abv = float(m_abv.group(1).replace(",", "."))
        elif bt and not taste_profile:
            taste_profile = bt

    # Volume (alcoholvrij table often has 'Inhoud<br/><strong>75cl</strong>'; otherwise inspect text)
    size_str: str | None = None
    m_inhoud = re.search(r"Inhoud\s*<br\s*/?>\s*<strong>([^<]+)</strong>", html, re.I)
    if m_inhoud:
        size_str = _strip_tags(m_inhoud.group(1))
    vol_ml, is_multipack = parse_volume_ml(size_str, title)
    if vol_ml is None and tasting_note:
        # Check explicit non-standard bottle mentions in tasting note (e.g. "halve fles", "37,5 cl", "50 cl", "literfles")
        m_nv = re.search(r"\b(37[,.]5\s*cl|375\s*ml|50\s*cl|500\s*ml|0[,.]5\s*l|1[,.]5\s*l|150\s*cl|3\s*l(?:iter)?)\b", tasting_note, re.I)
        if m_nv:
            vol_ml, is_multipack = parse_volume_ml(m_nv.group(1))
            size_str = m_nv.group(1)
    if vol_ml is None:
        # Standard still/sparkling wine bottle on Hamersma is 75cl unless specified otherwise
        vol_ml = 750
        size_str = "0,75 l"
        is_multipack = False

    # Salespoints & exact price for this store
    salespoints: list[dict[str, Any]] = []
    price_eur: float | None = None
    m_sp = re.search(r'<table class="table wineinfo__salepoints--table">(.*?)</table>', html, re.S)
    if m_sp:
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m_sp.group(1), re.S):
            tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
            if len(tds) < 2:
                continue
            sp_label = _strip_tags(tds[0])
            pr_label = _strip_tags(tds[1])
            if sp_label.lower() == "te koop bij":
                continue
            m_p = re.search(r"(\d+(?:[.,]\d{1,2})?)", pr_label)
            p_val = round(float(m_p.group(1).replace(",", ".")), 2) if m_p else None
            if sp_label:
                salespoints.append({"retailer": sp_label, "price_eur": p_val})
            if p_val and salespoint_name.lower() in sp_label.lower():
                price_eur = p_val
        if price_eur is None:
            for sp in salespoints:
                if sp.get("price_eur"):
                    price_eur = sp["price_eur"]
                    break

    if price_eur is None or price_eur <= 0:
        return None

    # Classify wine type
    is_af = is_af_section or detect_alcohol_free(title, badges) or (abv is not None and abv <= 0.5)
    url_color = ""
    m_uc = re.search(r"/(?:alcoholvrij/)?wijn/([a-z-]+)/\d+/", url)
    if m_uc:
        url_color = m_uc.group(1)

    badge_lower = " ".join(badges).lower()
    if any(k in badge_lower for k in ("mousserend", "bubbels", "champagne")) or "mousserend" in url_color:
        wtype = "sparkling"
    elif any(k in badge_lower for k in ("port", "sherry", "vermouth", "madeira")):
        wtype = "fortified"
    elif "rosé" in badge_lower or "rose" in badge_lower or url_color == "rose":
        wtype = "rose"
    elif "wit" in badge_lower or url_color == "wit":
        wtype = "white"
    elif "rood" in badge_lower or url_color == "rood":
        wtype = "red"
    else:
        wtype = infer_wine_type(None, badges, title)
    # Catch fortified wines listed under Rood/Wit on Hamersma (e.g. Port/Sherry/Vermouth)
    if wtype in ("red", "white", "other") and re.search(r"\b(port|sherry|vermouth|madeira|marsala|tawny|ruby\s+port|lbv)\b", title, re.I):
        if not re.search(r"\b(portug|oport|santo|port\s+illo|portillo)\b", title, re.I):
            wtype = "fortified"

    # Re-check sparkling titles listed under Wit/Rosé without Mousserend badge
    if wtype in ("white", "rose", "red") and re.search(
        r"\b(prosecco|cava|champagne|spumante|frizzante|cr[eé]mant|blanquette|franciacorta|sekt|sparkling)\b",
        title,
        re.I,
    ):
        wtype = "sparkling"

    subcategories = list(badges)
    if is_af and "Alcoholvrije wijn" not in subcategories:
        subcategories.append("Alcoholvrije wijn")
    if hamersma_sterwijn:
        subcategories.append("Hamersma Sterwijn")

    category = f"Wijn / {badges[0]}" if badges else "Wijn"
    is_standard_75cl = bool(vol_ml is not None and 700 <= vol_ml <= 760 and not is_multipack)
    price_per_75cl = round(price_eur * 750.0 / vol_ml, 2) if vol_ml else None
    price_per_liter = round(price_eur * 1000.0 / vol_ml, 2) if vol_ml else None
    brand = producer if (producer and producer.lower() not in (store_key, salespoint_name.lower())) else None

    return {
        "store": store_key,
        "sku": f"dgh-{post_id}",
        "title": title,
        "brand": brand,
        "category": category,
        "subcategories": subcategories,
        "wine_type": wtype,
        "is_alcohol_free": is_af,
        "is_multipack": is_multipack,
        "size": size_str,
        "volume_ml": vol_ml,
        "is_standard_75cl": is_standard_75cl,
        "in_stock": True,
        "availability": "HAMERSMA_CATALOGUE",
        "price_eur": price_eur,
        "regular_price_eur": price_eur,
        "promo_price_eur": None,
        "price_was_eur": None,
        "price_per_75cl_eur": price_per_75cl,
        "price_per_liter_eur": price_per_liter,
        "is_offer": False,
        "is_multibuy": False,
        "min_qualifying_qty": 1,
        "multibuy_desc": None,
        "multibuy_effective_unit_eur": None,
        "discount_desc": None,
        "bonus_start_date": None,
        "bonus_end_date": None,
        "bonus_period_desc": None,
        "upcoming_bonus": None,
        "ean": None,
        "abv": abv,
        "origin": origin,
        "country": country,
        "region": region,
        "vintage": vintage,
        "grapes": grapes,
        "taste_profile": taste_profile,
        "hamersma_score": hamersma_score,
        "hamersma_score_label": hamersma_score_label,
        "hamersma_sterwijn": hamersma_sterwijn,
        "tasted_date": tasted_date,
        "hamersma_url": url,
        "tasting_note": tasting_note,
        "source": "hamersma",
        "image_url": image_url,
        "product_url": url,
        "_raw": {
            "hamersma_post_id": post_id,
            "hamersma_url": url,
            "salespoints": salespoints,
        },
    }


def fetch_hamersma_catalogue(
    salespoint_name: str,
    *,
    store_key: str,
    workers: int = 16,
    delay: float = 0.0,
    include_alcohol_free: bool = True,
    cached_records: dict[str, dict[str, Any]] | None = None,
    url_pairs: list[tuple[str, bool]] | None = None,
    skip_urls: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch and parse all De Grote Hamersma wines for a Dutch retailer (e.g. 'Lidl', 'Aldi').

    When `cached_records` is supplied, immutable historical Hamersma review pages
    (`dgh-<post_id>`) that are already in the delta store without an active/upcoming
    leaflet promo overlay are reused directly, fetching detail HTML only for new
    reviews or previously promo-overlaid items.
    """
    if url_pairs is None:
        url_pairs = discover_hamersma_urls(salespoint_name, include_alcohol_free=include_alcohol_free)
    records: list[dict[str, Any]] = []
    skipped_no_price = 0
    errors = 0
    reused = 0
    to_fetch: list[tuple[str, bool]] = []

    for u, is_af in url_pairs:
        if skip_urls and u in skip_urls:
            reused += 1
            continue
        if cached_records:
            m_id = re.search(r"/(\d+)/[^/]+/?$", u)
            sku = f"dgh-{m_id.group(1)}" if m_id else None
            prev = cached_records.get(sku) if sku else None
            if (
                prev is not None
                and prev.get("price_eur") is not None
                and prev.get("regular_price_eur") is not None
                and not prev.get("is_offer")
                and not prev.get("upcoming_bonus")
                and not prev.get("discount_desc")
            ):
                rec = dict(prev)
                rec.setdefault("store", store_key)
                rec.setdefault("in_stock", True)
                rec.setdefault("is_offer", False)
                rec.setdefault("is_multibuy", False)
                rec.setdefault("min_qualifying_qty", 1)
                rec.setdefault("is_alcohol_free", False)
                rec.setdefault("is_multipack", False)
                rec.setdefault("source", "hamersma")
                rec.setdefault("availability", "HAMERSMA_CATALOGUE")
                rec.setdefault("subcategories", [])
                records.append(rec)
                reused += 1
                continue
        to_fetch.append((u, is_af))

    def _worker(pair: tuple[str, bool]) -> dict[str, Any] | None:
        u, is_af = pair
        if delay > 0:
            time.sleep(delay)
        raw_html = http_request(u, timeout=25).decode("utf-8", errors="replace")
        return parse_hamersma_detail(
            u,
            raw_html,
            store_key=store_key,
            salespoint_name=salespoint_name,
            is_af_section=is_af,
        )

    if to_fetch:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(workers, len(to_fetch)))) as pool:
            futs = {pool.submit(_worker, pair): pair for pair in to_fetch}
            for fut in concurrent.futures.as_completed(futs):
                pair = futs[fut]
                try:
                    rec = fut.result()
                    if rec is None:
                        skipped_no_price += 1
                    else:
                        records.append(rec)
                except Exception as exc:
                    errors += 1
                    print(f"  [hamersma-err] {pair[0]}: {exc}", file=sys.stderr)

    records.sort(key=lambda r: (r.get("tasted_date") or "", r["sku"]), reverse=True)
    meta = {
        "salespoint": salespoint_name,
        "discovered_urls": len(url_pairs),
        "reused_cached": reused,
        "fetched_detail_pages": len(to_fetch),
        "parsed_records": len(records),
        "skipped_no_price": skipped_no_price,
        "errors": errors,
    }
    return records, meta


# ---------------------------------------------------------------------------
# Cross-platform PDF span extractor (pypdf -> pdftotext -bbox-layout -> uv pypdf)
# ---------------------------------------------------------------------------

_UV_PYPDF_EXTRACTOR = r"""
import json, sys
from pypdf import PdfReader

pdf_path = sys.argv[1]
pages_arg = sys.argv[2]
reader = PdfReader(pdf_path)
if pages_arg == "all":
    page_nums = list(range(1, len(reader.pages) + 1))
else:
    page_nums = [int(x) for x in pages_arg.split(",") if x.strip()]

out = {"num_pages": len(reader.pages), "pages": {}}
for pno in page_nums:
    if not (1 <= pno <= len(reader.pages)):
        continue
    pg = reader.pages[pno - 1]
    spans = []
    def visitor(text, cm, tm, font_dict, font_size):
        t = text.replace("\x07", " ").strip()
        if not t:
            return
        x = round(float(tm[4]), 1)
        y = round(float(tm[5]), 1)
        fs = round(float(font_size) * max(abs(float(tm[0])), abs(float(tm[3])), 1.0), 1)
        spans.append([x, y, fs, t])
    pg.extract_text(visitor_text=visitor)
    out["pages"][str(pno)] = {
        "width": round(float(pg.mediabox.width), 1),
        "height": round(float(pg.mediabox.height), 1),
        "spans": spans,
    }
print(json.dumps(out, ensure_ascii=False))
"""


def _extract_pdf_spans_inprocess_pypdf(
    pdf_bytes: bytes, page_nums: list[int] | None
) -> dict[int, dict[str, Any]] | None:
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]
    except ImportError:
        return None
    reader = PdfReader(io.BytesIO(pdf_bytes))
    targets = page_nums if page_nums is not None else list(range(1, len(reader.pages) + 1))
    out: dict[int, dict[str, Any]] = {}
    for pno in targets:
        if not (1 <= pno <= len(reader.pages)):
            continue
        pg = reader.pages[pno - 1]
        spans: list[tuple[float, float, float, str]] = []

        def visitor(text: str, cm: Any, tm: Any, font_dict: Any, font_size: float) -> None:
            t = text.replace("\x07", " ").strip()
            if not t:
                return
            x = round(float(tm[4]), 1)
            y = round(float(tm[5]), 1)
            fs = round(float(font_size) * max(abs(float(tm[0])), abs(float(tm[3])), 1.0), 1)
            spans.append((x, y, fs, t))

        pg.extract_text(visitor_text=visitor)
        out[pno] = {
            "width": round(float(pg.mediabox.width), 1),
            "height": round(float(pg.mediabox.height), 1),
            "spans": spans,
        }
    return out


_XML_ILLEGAL_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x84\x86-\x9f]")


def _extract_pdf_spans_subprocess_pypdf(
    pdf_bytes: bytes, page_nums: list[int] | None
) -> dict[int, dict[str, Any]] | None:
    """Run pypdf in a child process so parallel PDF parsing never holds the collector's GIL."""
    try:
        import pypdf  # noqa: F401
    except ImportError:
        return None
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
        tf.write(pdf_bytes)
        tmp_path = tf.name
    try:
        pages_arg = "all" if page_nums is None else ",".join(str(p) for p in page_nums)
        proc = subprocess.run(
            [sys.executable, "-c", _UV_PYPDF_EXTRACTOR, tmp_path, pages_arg],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        data = json.loads(proc.stdout)
        out: dict[int, dict[str, Any]] = {}
        for k, v in data.get("pages", {}).items():
            out[int(k)] = {
                "width": v["width"],
                "height": v["height"],
                "spans": [(s[0], s[1], s[2], s[3]) for s in v["spans"]],
            }
        return out
    except Exception:
        return None
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _extract_pdf_spans_pdftotext_bbox(
    pdf_bytes: bytes, page_nums: list[int] | None
) -> dict[int, dict[str, Any]] | None:
    pdftotext = shutil.which("pdftotext")
    if not pdftotext:
        return None
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
        tf.write(pdf_bytes)
        tmp_path = tf.name
    try:
        out: dict[int, dict[str, Any]] = {}
        proc = subprocess.run(
            [pdftotext, "-bbox-layout", tmp_path, "-"],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        # Strip XML 1.0 illegal control chars (Lidl PDF footnotes emit literal BEL \x07)
        root = ET.fromstring(_XML_ILLEGAL_CTRL_RE.sub(" ", proc.stdout))
        # Strip XML namespace
        def tag_name(el: ET.Element) -> str:
            return el.tag.split("}", 1)[-1]

        pages = [el for el in root.iter() if tag_name(el) == "page"]
        target_set = set(page_nums) if page_nums is not None else None
        for idx, pg_el in enumerate(pages, 1):
            if target_set is not None and idx not in target_set:
                continue
            pw = float(pg_el.attrib.get("width", "500"))
            ph = float(pg_el.attrib.get("height", "750"))
            spans: list[tuple[float, float, float, str]] = []
            for line_el in pg_el.iter():
                if tag_name(line_el) != "line":
                    continue
                words = [w for w in line_el if tag_name(w) == "word" and (w.text or "").strip()]
                if not words:
                    continue
                # Split words on large horizontal gaps (> 22pt) so adjacent columns stay separate
                groups: list[list[ET.Element]] = [[words[0]]]
                for w in words[1:]:
                    prev = groups[-1][-1]
                    gap = float(w.attrib["xMin"]) - float(prev.attrib["xMax"])
                    if gap > 22.0:
                        groups.append([w])
                    else:
                        groups[-1].append(w)
                for grp in groups:
                    x0 = float(grp[0].attrib["xMin"])
                    y_min = min(float(w.attrib["yMin"]) for w in grp)
                    y_max = max(float(w.attrib["yMax"]) for w in grp)
                    # Convert top-down y to PDF bottom-up y for uniform geometry with pypdf
                    y_pdf = round(ph - y_max, 1)
                    # Calibrate poppler glyph bbox height (ascender+descender ~1.19x PDF em size) to pypdf font size
                    fs = round(max(6.0, (y_max - y_min) * 0.84), 1)
                    txt = " ".join((w.text or "").strip() for w in grp).strip()
                    if txt:
                        spans.append((round(x0, 1), y_pdf, fs, txt))
            out[idx] = {"width": round(pw, 1), "height": round(ph, 1), "spans": spans}
        return out
    except Exception as exc:
        print(f"  [pdftotext-bbox] fallback failed: {exc}", file=sys.stderr)
        return None
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _extract_pdf_spans_uv_pypdf(
    pdf_bytes: bytes, page_nums: list[int] | None
) -> dict[int, dict[str, Any]] | None:
    uv_bin = shutil.which("uv")
    if not uv_bin:
        return None
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
        tf.write(pdf_bytes)
        tmp_path = tf.name
    try:
        pages_arg = "all" if page_nums is None else ",".join(str(p) for p in page_nums)
        proc = subprocess.run(
            [uv_bin, "run", "--quiet", "--with", "pypdf", "python3", "-c", _UV_PYPDF_EXTRACTOR, tmp_path, pages_arg],
            capture_output=True,
            text=True,
            check=True,
            timeout=120,
        )
        data = json.loads(proc.stdout)
        out: dict[int, dict[str, Any]] = {}
        for k, v in data.get("pages", {}).items():
            out[int(k)] = {
                "width": v["width"],
                "height": v["height"],
                "spans": [(s[0], s[1], s[2], s[3]) for s in v["spans"]],
            }
        return out
    except Exception as exc:
        print(f"  [uv-pypdf] fallback failed: {exc}", file=sys.stderr)
        return None
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def extract_pdf_spans(pdf_bytes: bytes, page_nums: list[int] | None = None) -> tuple[dict[int, dict[str, Any]], str]:
    """Extract (x, y, font_size, text) spans for selected PDF pages across Linux & macOS.

    Runs `pypdf` in a child process first so parallel flyer parsing releases Python's GIL
    while keeping exact PDF font-size geometry, falling back to in-process `pypdf`,
    sanitized `pdftotext -bbox-layout`, and `uv pypdf`.
    """
    res = _extract_pdf_spans_subprocess_pypdf(pdf_bytes, page_nums)
    if res is not None:
        return res, "pypdf-subproc"
    res = _extract_pdf_spans_inprocess_pypdf(pdf_bytes, page_nums)
    if res is not None:
        return res, "pypdf"
    res = _extract_pdf_spans_pdftotext_bbox(pdf_bytes, page_nums)
    if res is not None:
        return res, "pdftotext-bbox"
    res = _extract_pdf_spans_uv_pypdf(pdf_bytes, page_nums)
    if res is not None:
        return res, "uv-pypdf"
    raise RuntimeError(
        "No PDF text extractor available. Install `pypdf` (e.g. `uv run stores/lidl_sync.py`) "
        "or `poppler-utils` (`pdftotext`)."
    )


# ---------------------------------------------------------------------------
# Schwarz Digital Leaflets (Lidl NL) parser
# ---------------------------------------------------------------------------


def discover_lidl_flyer_slugs() -> list[str]:
    """Extract active Lidl NL flyer slugs from the public folders page."""
    raw = http_request(LIDL_FOLDERS_URL, timeout=25).decode("utf-8", errors="replace")
    unesc = urllib.parse.unquote(raw)
    slugs = sorted(set(re.findall(r"/folders/([a-z0-9][a-z0-9-]+)/", unesc, re.I)))
    return slugs


def _resolve_day_month_in_window(day: int, month: int, ref_start: str | None, ref_end: str | None) -> str | None:
    """Resolve DD.MM against flyer window (handles Dec -> Jan rollover)."""
    anchor = None
    for s in (ref_end, ref_start):
        if s:
            try:
                anchor = date.fromisoformat(s)
                break
            except ValueError:
                pass
    if anchor is None:
        anchor = amsterdam_today_date()
    cands: list[tuple[int, date]] = []
    for y in (anchor.year - 1, anchor.year, anchor.year + 1):
        try:
            d = date(y, month, day)
            cands.append((abs((d - anchor).days), d))
        except ValueError:
            continue
    if not cands:
        return None
    cands.sort(key=lambda x: x[0])
    return cands[0][1].isoformat()


def _parse_page_validity_start(
    spans: list[tuple[float, float, float, str]],
    flyer_start: str | None,
    flyer_end: str | None,
) -> str | None:
    """Extract page banner date like 'Vanaf donderdag 26.11' or 'Vanaf maandag 30.11'."""
    for _x, y, fs, txt in spans:
        if y < 680 and fs < 14:
            continue
        m = re.search(r"vanaf\s+[a-z]+\s+(\d{1,2})\.(\d{1,2})\b", txt, re.I)
        if m:
            return _resolve_day_month_in_window(int(m.group(1)), int(m.group(2)), flyer_start, flyer_end)
    return None


def _group_spans_into_lines(spans: list[tuple[float, float, float, str]]) -> list[dict[str, Any]]:
    """Merge horizontal word fragments on the same baseline into lines."""
    # Separate body/label spans (fs <= 25) from giant price spans (fs >= 34)
    body_spans = [s for s in spans if s[2] < 30.0 and s[0] >= 0.0]
    body_spans.sort(key=lambda s: (-s[1], s[0]))

    lines: list[dict[str, Any]] = []
    for x, y, fs, txt in body_spans:
        merged = False
        for ln in lines:
            if abs(ln["y"] - y) <= 2.5 and abs(ln["fs"] - fs) <= 3.0:
                # Only join horizontally adjacent words in the same column (allow slight negative overlap
                # when proportional font width estimate slightly overshoots narrow digits like '0,75' + 'l')
                if x >= ln["x"] - 2.0 and -12.0 <= x - ln["x_end"] <= 48.0:
                    ln["text"] = f"{ln['text']} {txt}".strip()
                    ln["x_end"] = max(ln["x_end"], x + len(txt) * fs * 0.48)
                    merged = True
                    break
        if not merged:
            lines.append(
                {
                    "x": x,
                    "x_end": x + len(txt) * fs * 0.48,
                    "y": y,
                    "fs": fs,
                    "text": txt,
                }
            )
    return lines


def _group_lines_into_blocks(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group stacked product lines (same left x, vertical spacing 6..18pt) into product blocks."""
    cand = [ln for ln in lines if 7.0 <= ln["fs"] <= 13.5]
    # Sort top-to-bottom within roughly matching columns
    cand.sort(key=lambda ln: (round(ln["x"] / 6.0), -ln["y"]))
    blocks: list[dict[str, Any]] = []
    used = [False] * len(cand)

    # Sort all candidate lines top-to-bottom, left-to-right for clean greedy stacking
    cand.sort(key=lambda ln: (-ln["y"], ln["x"]))
    for i, ln in enumerate(cand):
        if used[i]:
            continue
        used[i] = True
        grp = [ln]
        cur_y = ln["y"]
        base_x = ln["x"]
        # Extend downward with lines at same left edge
        for j in range(i + 1, len(cand)):
            if used[j]:
                continue
            nxt = cand[j]
            dy = cur_y - nxt["y"]
            if abs(nxt["x"] - base_x) <= 5.5 and 5.0 <= dy <= 18.0:
                # Don't merge a new brand header (fs >= 9.5) below a smaller description/volume line (fs <= 8.5)
                if grp[-1]["fs"] <= 8.5 and nxt["fs"] >= 9.5:
                    continue
                used[j] = True
                grp.append(nxt)
                cur_y = nxt["y"]
        full_text = " ".join(g["text"] for g in grp)
        # Rejoin soft-hyphenated words like "Chardonnay- Fiano" or "Bospadden- stoelen"
        full_text = re.sub(r"-\s+", "-", full_text)
        title_lines = [g["text"] for g in grp if g["fs"] >= 9.2]
        sub_lines = [g["text"] for g in grp if g["fs"] < 9.2]
        title_joined = re.sub(r"-\s+", "-", " ".join(title_lines))
        blocks.append(
            {
                "x": base_x,
                "y_top": max(g["y"] for g in grp),
                "y_bottom": min(g["y"] for g in grp),
                "lines": grp,
                "title_text": re.sub(r"\s+", " ", title_joined).strip(),
                "sub_text": re.sub(r"\s+", " ", " ".join(sub_lines)).strip(),
                "full_text": re.sub(r"\s+", " ", full_text).strip(),
            }
        )
    return blocks


def _extract_price_entries(spans: list[tuple[float, float, float, str]]) -> list[dict[str, Any]]:
    """Extract large price callouts (fs >= 35) and attach Lidl Plus / % / strike-through regular price."""
    entries: list[dict[str, Any]] = []
    for x, y, fs, txt in spans:
        if fs < 34.0 or x < 0.0:
            continue
        # Ignore percentage headlines like '41%' or 'Actie -25%'
        if "%" in txt and not PRICE_TOKEN_RE.search(txt):
            continue
        prices = [round(float(f"{m.group(1)}.{m.group(2)}"), 2) for m in PRICE_TOKEN_RE.finditer(txt)]
        if not prices:
            continue
        # Skip per-100g meat/cheese prices like '1.39*'
        if "*" in txt and all(p < 4.0 for p in prices):
            continue
        entries.append(
            {
                "x": x,
                "y": y,
                "fs": fs,
                "prices": prices,
                "raw": txt,
                "is_lidl_plus": False,
                "discount_pct": None,
                "regular_price_eur": None,
                "discount_label": None,
            }
        )

    # Attach Lidl Plus badge, percentage, and strike-through regular price to single-price entries
    for ent in entries:
        if len(ent["prices"]) != 1:
            continue
        px, py = ent["x"], ent["y"]
        main_p = ent["prices"][0]
        reg_candidates: list[float] = []
        for sx, sy, sfs, stxt in spans:
            if sfs >= 34.0:
                continue
            dx = sx - px
            dy = sy - py
            if -18.0 <= dx <= 95.0 and 10.0 <= dy <= 115.0:
                low = stxt.lower()
                if "lidl plus" in low:
                    ent["is_lidl_plus"] = True
                m_pct = re.search(r"(-\d{1,2}%)", stxt)
                if m_pct and ent["discount_pct"] is None:
                    ent["discount_pct"] = m_pct.group(1)
                if "actie" in low and ent["discount_label"] is None:
                    ent["discount_label"] = "Actie"
                # Strike-through regular price sits to the right/above main price (fs 9..18)
                if 35.0 <= dx <= 95.0 and 15.0 <= dy <= 60.0 and 8.5 <= sfs <= 18.0:
                    for m_rp in PRICE_TOKEN_RE.finditer(stxt):
                        rp = round(float(f"{m_rp.group(1)}.{m_rp.group(2)}"), 2)
                        if rp > main_p:
                            reg_candidates.append(rp)
        if reg_candidates:
            ent["regular_price_eur"] = max(reg_candidates)
        if ent["is_lidl_plus"] and ent["discount_pct"]:
            ent["discount_label"] = f"Met Lidl Plus {ent['discount_pct']}"
        elif ent["is_lidl_plus"]:
            ent["discount_label"] = "Met Lidl Plus"
        elif ent["discount_pct"]:
            ent["discount_label"] = ent["discount_pct"]

    return entries


def _match_blocks_to_prices(
    blocks: list[dict[str, Any]],
    price_entries: list[dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    """Map block index -> resolved price dict using exact PDF geometry."""
    assigned: dict[int, dict[str, Any]] = {}

    # 1. Handle multi-price spans first (e.g. '6.99 5.99 6.99' or '4.49 6.99' coalesced on one row)
    for ent in price_entries:
        if len(ent["prices"]) <= 1:
            continue
        px, py = ent["x"], ent["y"]
        n = len(ent["prices"])
        # Find product blocks in the same horizontal row (either just above py, or aligned at py)
        row_cands: list[tuple[float, int]] = []
        for idx, blk in enumerate(blocks):
            dy = blk["y_bottom"] - py
            if -12.0 <= dy <= 65.0:
                # Must be at or right of (px - 120) so we pick the right-hand group when py starts mid-page
                if blk["x"] >= px - 120.0:
                    row_cands.append((blk["x"], idx))
        row_cands.sort(key=lambda t: t[0])
        # If there are more blocks on the row than prices, select the N blocks whose first block
        # is closest to px (either aligned below or right-adjacent)
        if len(row_cands) >= n:
            best_slice = None
            best_err = 1e9
            for start in range(len(row_cands) - n + 1):
                first_x = row_cands[start][0]
                # Price can be directly under first block (first_x ~= px) or ~70-110pt right of first block
                err = min(abs(first_x - px), abs((first_x + 95.0) - px))
                if err < best_err:
                    best_err = err
                    best_slice = row_cands[start : start + n]
            if best_slice and best_err <= 60.0:
                for (_bx, b_idx), p_val in zip(best_slice, ent["prices"]):
                    assigned[b_idx] = {
                        "price_eur": p_val,
                        "regular_price_eur": p_val,
                        "is_lidl_plus": False,
                        "discount_desc": None,
                    }

    # 2. Match single-price entries to blocks via Pattern A (below) or Pattern B (to the right)
    single_entries = [e for e in price_entries if len(e["prices"]) == 1]
    for b_idx, blk in enumerate(blocks):
        if b_idx in assigned:
            continue
        bx = blk["x"]
        by = blk["y_bottom"]
        best_ent = None
        best_score = 1e9
        for ent in single_entries:
            px, py = ent["x"], ent["y"]
            dx = px - bx
            dy = by - py  # positive when price is below block
            # Pattern A: price directly below block (weekly flyers)
            if -25.0 <= dx <= 35.0 and 15.0 <= dy <= 95.0:
                score = abs(dx) * 2.0 + dy * 0.5
                if score < best_score:
                    best_score = score
                    best_ent = ent
            # Pattern B: price to the right of block on same bottom baseline (weekend deals / Kerst guide)
            elif 35.0 <= dx <= 155.0 and -16.0 <= dy <= 20.0:
                score = abs(dy) * 3.0 + dx * 0.5
                if score < best_score:
                    best_score = score
                    best_ent = ent
        if best_ent is not None:
            p_val = best_ent["prices"][0]
            reg_p = best_ent["regular_price_eur"] or p_val
            assigned[b_idx] = {
                "price_eur": p_val,
                "regular_price_eur": reg_p,
                "is_lidl_plus": bool(best_ent["is_lidl_plus"]),
                "discount_desc": best_ent["discount_label"],
            }
    return assigned


def parse_lidl_leaflet_page(
    spans: list[tuple[float, float, float, str]],
    *,
    flyer_slug: str,
    flyer_title: str,
    flyer_start: str | None,
    flyer_end: str | None,
    page_num: int,
    pdf_url: str | None,
    page_image_url: str | None,
) -> list[dict[str, Any]]:
    """Extract all wine items with verified prices & promo dates from one Lidl flyer page."""
    lines = _group_spans_into_lines(spans)
    blocks = _group_lines_into_blocks(lines)
    price_entries = _extract_price_entries(spans)
    price_map = _match_blocks_to_prices(blocks, price_entries)
    page_start = _parse_page_validity_start(spans, flyer_start, flyer_end) or flyer_start

    items: list[dict[str, Any]] = []
    for idx, blk in enumerate(blocks):
        full_txt = blk["full_text"]
        if not BOTTLE_VOL_RE.search(full_txt):
            continue
        if NON_WINE_BLOCK_RE.search(full_txt):
            continue
        if not WINE_KEYWORD_RE.search(full_txt):
            continue
        pinfo = price_map.get(idx)
        if not pinfo:
            continue

        # Clean title (remove trailing volume / availability line if present)
        raw_title = blk["title_text"] or full_txt
        raw_title = re.sub(r"\s+", " ", raw_title).strip(" .,-")
        # Fix minor Lidl flyer typo
        clean_title = re.sub(r"\bPremieum\b", "Premium", raw_title)
        vol_match = BOTTLE_VOL_RE.search(full_txt)
        size_str = vol_match.group(1) if vol_match else "0,75 l"
        vol_ml, is_multipack = parse_volume_ml(size_str, full_txt)

        # Check item-level "Verkrijgbaar vanaf 10 dec." / "10.12"
        item_start = page_start
        m_avail = re.search(r"verkrijgbaar\s+vanaf\s+(\d{1,2})\.(\d{1,2})\b", full_txt, re.I)
        if m_avail:
            item_start = _resolve_day_month_in_window(int(m_avail.group(1)), int(m_avail.group(2)), flyer_start, flyer_end) or item_start

        price_eur = pinfo["price_eur"]
        regular_price = pinfo["regular_price_eur"]
        has_discount = regular_price > price_eur

        items.append(
            {
                "title": clean_title,
                "raw_title": raw_title,
                "size": size_str,
                "volume_ml": vol_ml or 750,
                "is_multipack": is_multipack,
                "price_eur": price_eur,
                "regular_price_eur": regular_price,
                "promo_price_eur": price_eur if has_discount else None,
                "is_lidl_plus": pinfo["is_lidl_plus"],
                "discount_desc": pinfo["discount_desc"] if has_discount else None,
                "flyer_slug": flyer_slug,
                "flyer_title": flyer_title,
                "page": page_num,
                "start_date": item_start,
                "end_date": flyer_end,
                "pdf_url": pdf_url,
                "page_image_url": page_image_url,
            }
        )
    return items


LEAFLET_CACHE_VERSION = 2


def _leaflet_cache_dir() -> Path:
    base = os.environ.get("ALBERTWINE_CACHE_DIR", "").strip()
    if base:
        return Path(base) / "lidl_leaflets"
    return Path.home() / ".cache" / "albertwine" / "lidl_leaflets"


def _head_validators(url: str, timeout: int = 10) -> tuple[str | None, str | None, str | None]:
    """Return (etag, last_modified, content_length) from a lightweight HEAD request."""
    try:
        from albertwine.stores.common import get_http_session

        sess = get_http_session()
        if sess is not None:
            r = sess.head(url, timeout=timeout)
            if r.status_code == 200:
                h = {k.lower(): v for k, v in r.headers.items()}
                return h.get("etag"), h.get("last-modified"), h.get("content-length")
    except Exception:
        pass
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) == 200:
                return resp.headers.get("ETag"), resp.headers.get("Last-Modified"), resp.headers.get("Content-Length")
    except Exception:
        pass
    return None, None, None


def _read_cached_leaflet_entry(
    pdf_url: str,
    *,
    cand_pages: list[int],
    slug: str,
    title: str,
    start_d: str | None,
    end_d: str | None,
    page_img_by_no: dict[int, str],
) -> dict[str, Any] | None:
    url_hash = hashlib.sha256(pdf_url.encode("utf-8")).hexdigest()[:24]
    path = _leaflet_cache_dir() / f"{url_hash}.json"
    if not path.exists():
        return None
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if (
        cached.get("version") == LEAFLET_CACHE_VERSION
        and cached.get("pdf_url") == pdf_url
        and cached.get("cand_pages") == cand_pages
        and cached.get("slug") == slug
        and cached.get("title") == title
        and cached.get("start_date") == start_d
        and cached.get("end_date") == end_d
        and cached.get("page_img_by_no") == {str(k): v for k, v in page_img_by_no.items()}
        and isinstance(cached.get("items"), list)
    ):
        return cached
    return None


def _save_cached_leaflet(
    pdf_url: str,
    content_sha256: str,
    *,
    cand_pages: list[int],
    slug: str,
    title: str,
    start_d: str | None,
    end_d: str | None,
    page_img_by_no: dict[int, str],
    items: list[dict[str, Any]],
    etag: str | None = None,
    last_modified: str | None = None,
    content_length: str | None = None,
) -> None:
    try:
        cdir = _leaflet_cache_dir()
        cdir.mkdir(parents=True, exist_ok=True)
        url_hash = hashlib.sha256(pdf_url.encode("utf-8")).hexdigest()[:24]
        path = cdir / f"{url_hash}.json"
        atomic_write_json(
            path,
            {
                "version": LEAFLET_CACHE_VERSION,
                "pdf_url": pdf_url,
                "content_sha256": content_sha256,
                "etag": etag,
                "last_modified": last_modified,
                "content_length": content_length,
                "cand_pages": cand_pages,
                "slug": slug,
                "title": title,
                "start_date": start_d,
                "end_date": end_d,
                "page_img_by_no": {str(k): v for k, v in page_img_by_no.items()},
                "items": items,
            },
        )
    except Exception:
        pass


def _process_one_lidl_flyer(slug: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str | None]:
    api_url = f"{SCHWARZ_FLYER_API}?flyer_identifier={urllib.parse.quote(slug)}"
    try:
        payload = json.loads(http_request(api_url, timeout=25).decode("utf-8"))
    except Exception as exc:
        print(f"  [lidl-flyer-err] {slug}: {exc}", file=sys.stderr)
        return None, [], None

    fl = payload.get("flyer") or {}
    pdf_url = fl.get("pdfUrl")
    start_d = parse_iso_date(fl.get("startDate"))
    end_d = parse_iso_date(fl.get("endDate"))
    title = fl.get("title") or slug
    pages = fl.get("pages") or []

    cand_pages: list[int] = []
    page_img_by_no: dict[int, str] = {}
    for pg in pages:
        pno = int(pg.get("number") or 0)
        if pno <= 0:
            continue
        if pg.get("image"):
            page_img_by_no[pno] = pg["image"]
        elif pg.get("thumbnail"):
            page_img_by_no[pno] = pg["thumbnail"]
        kws = pg.get("keyWords")
        kw_str = " ".join(kws) if isinstance(kws, list) else str(kws or "")
        if WINE_KEYWORD_RE.search(kw_str):
            cand_pages.append(pno)

    flyer_info = {
        "slug": slug,
        "title": title,
        "start_date": start_d,
        "end_date": end_d,
        "total_pages": len(pages),
        "candidate_wine_pages": cand_pages,
        "wines_extracted": 0,
    }
    if not pdf_url or not cand_pages:
        return flyer_info, [], None

    try:
        cached_entry = _read_cached_leaflet_entry(
            pdf_url,
            cand_pages=cand_pages,
            slug=slug,
            title=title,
            start_d=start_d,
            end_d=end_d,
            page_img_by_no=page_img_by_no,
        )
        etag, last_mod, content_len = _head_validators(pdf_url)
        if cached_entry is not None:
            cached_etag = cached_entry.get("etag")
            if etag or cached_etag:
                # When an ETag exists on either side, require an exact ETag match;
                # never fall back to Last-Modified/Content-Length after an ETag change.
                head_ok = bool(etag and cached_etag == etag)
            else:
                head_ok = bool(
                    last_mod
                    and content_len
                    and cached_entry.get("last_modified") == last_mod
                    and cached_entry.get("content_length") == content_len
                )
            if head_ok:
                flyer_info["wines_extracted"] = len(cached_entry["items"])
                flyer_info["pdf_cache_hit"] = True
                return flyer_info, cached_entry["items"], "cache"

        pdf_bytes = http_request(pdf_url, timeout=60)
        content_sha256 = hashlib.sha256(pdf_bytes).hexdigest()
        if cached_entry is not None and cached_entry.get("content_sha256") == content_sha256:
            if etag or last_mod or content_len:
                _save_cached_leaflet(
                    pdf_url,
                    content_sha256,
                    cand_pages=cand_pages,
                    slug=slug,
                    title=title,
                    start_d=start_d,
                    end_d=end_d,
                    page_img_by_no=page_img_by_no,
                    items=cached_entry["items"],
                    etag=etag,
                    last_modified=last_mod,
                    content_length=content_len or str(len(pdf_bytes)),
                )
            flyer_info["wines_extracted"] = len(cached_entry["items"])
            flyer_info["pdf_cache_hit"] = True
            return flyer_info, cached_entry["items"], "cache"
        extracted, used = extract_pdf_spans(pdf_bytes, cand_pages)
    except Exception as exc:
        print(f"  [lidl-pdf-err] {slug}: {exc}", file=sys.stderr)
        return flyer_info, [], None

    items: list[dict[str, Any]] = []
    for pno in cand_pages:
        pg_data = extracted.get(pno)
        if not pg_data:
            continue
        pg_wines = parse_lidl_leaflet_page(
            pg_data["spans"],
            flyer_slug=slug,
            flyer_title=title,
            flyer_start=start_d,
            flyer_end=end_d,
            page_num=pno,
            pdf_url=pdf_url,
            page_image_url=page_img_by_no.get(pno),
        )
        items.extend(pg_wines)
        flyer_info["wines_extracted"] += len(pg_wines)
    _save_cached_leaflet(
        pdf_url,
        content_sha256,
        cand_pages=cand_pages,
        slug=slug,
        title=title,
        start_d=start_d,
        end_d=end_d,
        page_img_by_no=page_img_by_no,
        items=items,
        etag=etag,
        last_modified=last_mod,
        content_length=content_len or str(len(pdf_bytes)),
    )
    return flyer_info, items, used


def fetch_lidl_leaflet_wines() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Discover all active Lidl NL flyers and extract every live/upcoming wine SKU concurrently."""
    slugs = discover_lidl_flyer_slugs()
    raw_items: list[dict[str, Any]] = []
    flyer_summaries: list[dict[str, Any]] = []
    extractor_used: str | None = None

    if slugs:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(slugs))) as pool:
            for flyer_info, items, used in pool.map(_process_one_lidl_flyer, slugs):
                if flyer_info is not None:
                    flyer_summaries.append(flyer_info)
                raw_items.extend(items)
                if used:
                    extractor_used = used

    # Deduplicate identical wine entries appearing across main weekly flyer + weekenddeals flyer + Kerst guide
    deduped: list[dict[str, Any]] = []
    by_key: dict[tuple[str, int], dict[str, Any]] = {}
    for item in raw_items:
        # Canonicalize title so "Elzas Pinot gris" and "Pinot gris Elsass" merge cleanly
        toks = sorted(match_tokens(item["title"]))
        key = (" ".join(toks), item["volume_ml"])
        appearance = {
            "flyer_slug": item["flyer_slug"],
            "flyer_title": item["flyer_title"],
            "page": item["page"],
            "start_date": item["start_date"],
            "end_date": item["end_date"],
            "price_eur": item["price_eur"],
            "regular_price_eur": item["regular_price_eur"],
            "promo_price_eur": item["promo_price_eur"],
            "is_lidl_plus": item["is_lidl_plus"],
            "discount_desc": item["discount_desc"],
            "raw_title": item["raw_title"],
        }
        if key not in by_key:
            merged = dict(item)
            merged["appearances"] = [appearance]
            by_key[key] = merged
            deduped.append(merged)
        else:
            existing = by_key[key]
            # Avoid exact duplicate appearance (same slug & page)
            if not any(
                a["flyer_slug"] == appearance["flyer_slug"] and a["page"] == appearance["page"]
                for a in existing["appearances"]
            ):
                existing["appearances"].append(appearance)
            # Prefer non-weekenddeals / promo-carrying / active entry as primary display
            ex_is_wknd = "weekend" in existing["flyer_slug"]
            it_is_wknd = "weekend" in item["flyer_slug"]
            prefer_new = (
                (item["promo_price_eur"] is not None and existing["promo_price_eur"] is None)
                or (ex_is_wknd and not it_is_wknd and item["promo_price_eur"] == existing["promo_price_eur"])
            )
            if prefer_new:
                apps = existing["appearances"]
                existing.update(item)
                existing["appearances"] = apps

    meta = {
        "flyers_discovered": len(slugs),
        "pdf_extractor": extractor_used,
        "raw_wine_extractions": len(raw_items),
        "unique_leaflet_wines": len(deduped),
        "flyers": flyer_summaries,
    }
    return deduped, meta


# ---------------------------------------------------------------------------
# Matching & merging Lidl Hamersma + Live Leaflets
# ---------------------------------------------------------------------------


def _score_lidl_match(leaflet_item: dict[str, Any], h_rec: dict[str, Any]) -> float:
    """Compute conservative match score between a Lidl leaflet entry and a Hamersma wine."""
    lt = match_tokens(leaflet_item["title"])
    ht = match_tokens(h_rec["title"])
    if not lt or not ht:
        return 0.0

    # Guard wine_type compatibility (e.g. white Pinot Grigio must not match Pinot Grigio Rosé)
    l_wtype = infer_wine_type(None, [], leaflet_item["title"])
    if l_wtype != "other" and h_rec.get("wine_type") not in (None, "other") and l_wtype != h_rec["wine_type"]:
        return 0.0

    # Include region/grapes in Hamersma searchable tokens (e.g. leaflet "Elzas Pinot gris"
    # matches Hamersma "Pinot Gris" with region "Alsace"; "Chianti classico riserva" matches region)
    ht_ext = set(ht)
    if h_rec.get("region"):
        ht_ext.update(match_tokens(h_rec["region"]))
    for g in h_rec.get("grapes") or []:
        ht_ext.update(match_tokens(g))

    l_norm = normalize_match_text(leaflet_item["title"])
    h_norm = normalize_match_text(h_rec["title"])
    h_full = f"{h_norm} {normalize_match_text(h_rec.get('region'))}".strip()

    # Guard against mixing sparkling styles (Frizzante vs Spumante / Extra Dry) or Bio vs non-Bio
    if "prosecco" in l_norm and "prosecco" in h_norm:
        if ("frizzante" in l_norm) != ("frizzante" in h_norm):
            return 0.0
        l_bio = any(k in l_norm for k in ("bio", "organic"))
        h_bio = any(k in h_norm for k in ("bio", "organic"))
        if l_bio != h_bio:
            return 0.0
        if ("treviso" in l_norm) != ("treviso" in h_norm):
            return 0.0
        if ("rose" in l_norm) != ("rose" in h_norm):
            return 0.0
    if ("riserva" in l_norm or "reserva" in l_norm) and not ("riserva" in h_full or "reserva" in h_full):
        return 0.0
    if ("limestone" in l_norm) != ("limestone" in h_norm) and "chardonnay" in l_norm:
        return 0.0
    if ("villages" in l_norm) != ("villages" in h_full) and "rhone" in l_norm:
        return 0.0

    # Exact normalized title match
    if l_norm == h_norm:
        return 1.0

    inter_title = lt & ht
    inter_ext = lt & ht_ext
    if not inter_title:
        return 0.0

    cov_l = len(inter_ext) / len(lt)
    cov_h = len(inter_title) / len(ht)

    # Single-word generic leaflet titles like "Chablis" or "Sauternes AOP"
    if len(lt) == 1:
        tok = next(iter(lt))
        if tok in ht and abs(leaflet_item["regular_price_eur"] - h_rec["regular_price_eur"]) <= max(
            3.5, 0.35 * h_rec["regular_price_eur"]
        ):
            return 0.82
        return 0.0

    # Require strong coverage of the leaflet tokens AND at least 2 matching tokens
    if cov_l >= 0.75 and len(inter_ext) >= 2:
        price_diff = abs(leaflet_item["regular_price_eur"] - h_rec["regular_price_eur"])
        if price_diff > max(4.0, 0.35 * max(leaflet_item["regular_price_eur"], h_rec["regular_price_eur"])):
            return 0.0
        price_bonus = 0.12 if price_diff <= 0.50 else (0.06 if price_diff <= 1.50 else 0.0)
        recency_bonus = 0.04 if (h_rec.get("tasted_date") or "") >= "2026-01-01" else 0.0
        return round(0.55 * cov_l + 0.30 * cov_h + price_bonus + recency_bonus, 4)

    # Allow BIO Prosecco Spumante (tokens {'prosecco', 'spumante'}) -> Allini Organic Prosecco Bio extra dry
    if "prosecco" in l_norm and "prosecco" in h_norm and any(k in l_norm for k in ("bio", "organic")) and any(
        k in h_norm for k in ("bio", "organic")
    ):
        if abs(leaflet_item["regular_price_eur"] - h_rec["regular_price_eur"]) <= 1.5:
            return 0.85

    return 0.0


def _apply_leaflet_to_record(rec: dict[str, Any], lf: dict[str, Any], today_nl: str) -> None:
    """Apply live/upcoming Lidl leaflet price, promo window, and metadata to a record."""
    rec["in_current_leaflet"] = True
    rec["source"] = "hamersma+leaflet" if rec.get("source") == "hamersma" else "leaflet"
    rec["availability"] = "IN_LEAFLET"
    rec["leaflet"] = {
        "flyer_slug": lf["flyer_slug"],
        "flyer_title": lf["flyer_title"],
        "page": lf["page"],
        "start_date": lf["start_date"],
        "end_date": lf["end_date"],
        "regular_price_eur": lf["regular_price_eur"],
        "promo_price_eur": lf["promo_price_eur"],
        "is_lidl_plus": lf["is_lidl_plus"],
        "discount_desc": lf["discount_desc"],
        "raw_title": lf["raw_title"],
        "pdf_url": lf["pdf_url"],
        "page_image_url": lf["page_image_url"],
        "appearances": lf.get("appearances") or [],
    }

    # Update volume if leaflet specifies exact non-standard bottle (e.g. Sauternes 500 ml)
    if lf.get("volume_ml") and lf["volume_ml"] != rec.get("volume_ml"):
        rec["volume_ml"] = lf["volume_ml"]
        rec["size"] = lf["size"]
        rec["is_standard_75cl"] = bool(700 <= lf["volume_ml"] <= 760 and not rec.get("is_multipack"))

    reg_p = lf["regular_price_eur"]
    promo_p = lf["promo_price_eur"]
    start_d = lf["start_date"]
    end_d = lf["end_date"]

    is_future = bool(start_d and start_d > today_nl)
    is_expired = bool(end_d and end_d < today_nl)
    is_active = not is_future and not is_expired

    rec["regular_price_eur"] = reg_p
    if promo_p is not None and promo_p < reg_p:
        if is_active:
            rec["price_eur"] = promo_p
            rec["promo_price_eur"] = promo_p
            rec["price_was_eur"] = reg_p
            rec["is_offer"] = True
            rec["discount_desc"] = lf["discount_desc"] or "Lidl Actie"
            rec["bonus_start_date"] = start_d
            rec["bonus_end_date"] = end_d
            if start_d and end_d:
                rec["bonus_period_desc"] = f"{start_d} t/m {end_d}"
        elif is_future:
            rec["price_eur"] = reg_p
            rec["upcoming_bonus"] = {
                "price_eur": promo_p,
                "start_date": start_d,
                "end_date": end_d,
                "discount_desc": lf["discount_desc"] or "Lidl Actie",
                "is_lidl_plus": lf["is_lidl_plus"],
                "is_multibuy": False,
                "min_qualifying_qty": 1,
                "multibuy_effective_unit_eur": None,
            }
        else:
            rec["price_eur"] = reg_p
    else:
        # Featured in leaflet at regular shelf price
        rec["price_eur"] = reg_p

    vol = rec.get("volume_ml")
    rec["price_per_75cl_eur"] = round(rec["price_eur"] * 750.0 / vol, 2) if vol else None
    rec["price_per_liter_eur"] = round(rec["price_eur"] * 1000.0 / vol, 2) if vol else None


def _build_leaflet_only_record(lf: dict[str, Any], today_nl: str) -> dict[str, Any]:
    title = lf["title"]
    vol_ml = lf["volume_ml"] or 750
    is_af = detect_alcohol_free(title, [])
    wtype = infer_wine_type(None, [], title)
    if wtype == "other" and re.search(r"\b(freixenet|semi\s*secco|secco|spumante|frizzante|prosecco|cava|champagne)\b", title, re.I):
        wtype = "sparkling"
    elif wtype == "other" and re.search(r"\b(sauternes|chablis|pinot gris|elzas|chardonnay|fiano)\b", title, re.I):
        wtype = "white"
    elif wtype == "other" and re.search(r"\b(barolo|chianti|amarone|primitivo|shiraz|chateauneuf|rhone)\b", title, re.I):
        wtype = "red"

    rec: dict[str, Any] = {
        "store": "lidl",
        "sku": f"leaflet-{slugify(title)}-{vol_ml}",
        "title": title,
        "brand": "Deluxe" if title.lower().startswith("deluxe ") else None,
        "category": "Wijn / Folder",
        "subcategories": ["Folder"],
        "wine_type": wtype,
        "is_alcohol_free": is_af,
        "is_multipack": lf.get("is_multipack", False),
        "size": lf["size"],
        "volume_ml": vol_ml,
        "is_standard_75cl": bool(700 <= vol_ml <= 760 and not lf.get("is_multipack")),
        "in_stock": True,
        "availability": "IN_LEAFLET",
        "price_eur": lf["regular_price_eur"],
        "regular_price_eur": lf["regular_price_eur"],
        "promo_price_eur": None,
        "price_was_eur": None,
        "price_per_75cl_eur": round(lf["regular_price_eur"] * 750.0 / vol_ml, 2),
        "price_per_liter_eur": round(lf["regular_price_eur"] * 1000.0 / vol_ml, 2),
        "is_offer": False,
        "is_multibuy": False,
        "min_qualifying_qty": 1,
        "multibuy_desc": None,
        "multibuy_effective_unit_eur": None,
        "discount_desc": None,
        "bonus_start_date": None,
        "bonus_end_date": None,
        "bonus_period_desc": None,
        "upcoming_bonus": None,
        "ean": None,
        "abv": None,
        "origin": None,
        "country": None,
        "region": None,
        "vintage": None,
        "grapes": [],
        "taste_profile": None,
        "hamersma_score": None,
        "hamersma_score_label": None,
        "hamersma_sterwijn": False,
        "tasted_date": None,
        "hamersma_url": None,
        "tasting_note": None,
        "source": "leaflet",
        "in_current_leaflet": True,
        "leaflet": None,
        "image_url": lf.get("page_image_url"),
        "product_url": f"https://www.lidl.nl/l/nl/folders/{lf['flyer_slug']}/view/flyer/page/{lf['page']}",
        "_raw": {"leaflet": lf},
    }
    _apply_leaflet_to_record(rec, lf, today_nl)
    return rec


def fetch_lidl_wines(
    *,
    workers: int = 16,
    delay: float = 0.0,
    skip_leaflets: bool = False,
    skip_hamersma: bool = False,
    cached_records: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch complete Lidl NL wine catalogue (De Grote Hamersma + Schwarz Digital Leaflets)."""
    today_nl = amsterdam_today()
    hamersma_records: list[dict[str, Any]] = []
    hamersma_meta: dict[str, Any] = {"skipped": skip_hamersma}
    leaflet_items: list[dict[str, Any]] = []
    leaflet_meta: dict[str, Any] = {"skipped": skip_leaflets}

    if not skip_hamersma and not skip_leaflets:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_ham = pool.submit(
                fetch_hamersma_catalogue,
                "Lidl",
                store_key="lidl",
                workers=workers,
                delay=delay,
                include_alcohol_free=True,
                cached_records=cached_records,
            )
            f_lf = pool.submit(fetch_lidl_leaflet_wines)
            hamersma_records, hamersma_meta = f_ham.result()
            leaflet_items, leaflet_meta = f_lf.result()
    else:
        if not skip_hamersma:
            hamersma_records, hamersma_meta = fetch_hamersma_catalogue(
                "Lidl",
                store_key="lidl",
                workers=workers,
                delay=delay,
                include_alcohol_free=True,
                cached_records=cached_records,
            )
        if not skip_leaflets:
            leaflet_items, leaflet_meta = fetch_lidl_leaflet_wines()

    for rec in hamersma_records:
        rec["in_current_leaflet"] = False
        rec["leaflet"] = None

    # Merge leaflet wines into Hamersma records (one-to-one greedy by best match score)
    matched_hamersma_skus: set[str] = set()
    leaflet_matched_count = 0
    leaflet_only_records: list[dict[str, Any]] = []

    for lf in leaflet_items:
        best_rec = None
        best_score = 0.0
        for rec in hamersma_records:
            if rec["sku"] in matched_hamersma_skus:
                continue
            sc = _score_lidl_match(lf, rec)
            if sc > best_score:
                best_score = sc
                best_rec = rec
        if best_rec is not None and best_score >= 0.70:
            matched_hamersma_skus.add(best_rec["sku"])
            _apply_leaflet_to_record(best_rec, lf, today_nl)
            if isinstance(best_rec.get("_raw"), dict):
                best_rec["_raw"]["leaflet_match_score"] = best_score
                best_rec["_raw"]["leaflet"] = lf
            leaflet_matched_count += 1
        else:
            leaflet_only_records.append(_build_leaflet_only_record(lf, today_nl))

    merged = hamersma_records + leaflet_only_records
    # Sort: active offers first, then in_current_leaflet, then Hamersma score desc, then tasted_date desc
    merged.sort(
        key=lambda r: (
            1 if r.get("is_offer") else 0,
            1 if r.get("upcoming_bonus") else 0,
            1 if r.get("in_current_leaflet") else 0,
            r.get("hamersma_score") or 0.0,
            r.get("tasted_date") or "",
        ),
        reverse=True,
    )

    meta = {
        "hamersma": hamersma_meta,
        "leaflets": leaflet_meta,
        "counts": {
            "hamersma_wines": len(hamersma_records),
            "leaflet_unique_wines": len(leaflet_items),
            "leaflet_matched_to_hamersma": leaflet_matched_count,
            "leaflet_only_wines": len(leaflet_only_records),
            "merged_total_wines": len(merged),
            "in_current_leaflet_total": sum(1 for r in merged if r.get("in_current_leaflet")),
        },
    }
    return merged, meta


def main() -> None:
    p = argparse.ArgumentParser(description="Sync Lidl NL (or Aldi NL) wine catalogue & promos")
    p.add_argument("--store", choices=["lidl", "aldi"], default="lidl", help="Target store (default: lidl)")
    p.add_argument("--db", default=DEFAULT_STORES_DB, help="SQLite DB path (empty to skip DB write)")
    p.add_argument("--json-out", help="Optional path to write clean normalized JSON")
    p.add_argument("--workers", type=int, default=8, help="Concurrent workers for Hamersma detail pages")
    p.add_argument("--delay", type=float, default=0.05, help="Per-request polite delay in seconds")
    p.add_argument("--skip-leaflets", action="store_true", help="Lidl only: skip Schwarz digital leaflets")
    p.add_argument("--skip-hamersma", action="store_true", help="Skip De Grote Hamersma scraping")
    args = p.parse_args()

    store = args.store
    conn = connect_store_db(args.db) if args.db else None
    run_id = start_sync_run(conn, store) if conn else None
    try:
        if store == "aldi":
            from aldi_sync import fetch_aldi_wines  # noqa: E402

            records, meta = fetch_aldi_wines(
                workers=args.workers,
                delay=args.delay,
                skip_hamersma=args.skip_hamersma,
            )
        else:
            records, meta = fetch_lidl_wines(
                workers=args.workers,
                delay=args.delay,
                skip_leaflets=args.skip_leaflets,
                skip_hamersma=args.skip_hamersma,
            )

        obs_added = 0
        if conn and run_id is not None:
            obs_added = save_store_snapshot(conn, run_id=run_id, store=store, records=records)
            finish_sync_run(conn, run_id, "ok", len(records), obs_added, meta=meta)

        summary = summarize_records(store, records)
        summary["observations_added"] = obs_added
        summary["meta"] = meta

        if args.json_out:
            atomic_write_json(
                Path(args.json_out),
                {
                    "summary": summary,
                    "wines": strip_private_fields(records),
                },
            )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    except Exception as exc:
        if conn and run_id is not None:
            finish_sync_run(conn, run_id, "error", 0, 0, error=str(exc))
        print(f"ERROR: {exc}", file=sys.stderr)
        raise
    finally:
        if conn:
            conn.close()


if __name__ == "__main__":
    main()
