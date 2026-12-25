"""Lidl NL wines.

Lidl has no online wine catalogue, so this combines two public sources:
  1. De Grote Hamersma (degrotehamersma.nl), a wine guide: the wines it reviewed at Lidl, at the
     price on the day of the review.
  2. Lidl's weekly flyers (endpoints.leaflets.schwarz): the wines in the PDFs, with this week's
     prices and Lidl Plus offers.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import html as html_lib
import io
import json
import multiprocessing
import os
import re
import sys
import unicodedata
import urllib.error
import urllib.parse
from datetime import date
from pathlib import Path
from typing import Any

from albertwine.export_common import atomic_write_json
from albertwine.stores.common import (
    amsterdam_today,
    amsterdam_today_date,
    detect_alcohol_free,
    get_http_session,
    http_request,
    infer_wine_type,
    parse_iso_date,
    parse_volume_ml,
)


HAMERSMA_BASE = "https://www.degrotehamersma.nl"
LIDL_FOLDERS_URL = "https://www.lidl.nl/c/service-contact-folders/s10008124"
SCHWARZ_FLYER_API = "https://endpoints.leaflets.schwarz/v4/flyer"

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
    r"marinade|portsaus|bakkerij|oliebol\w*"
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


# ---------------------------------------------------------------------------
# De Grote Hamersma
# ---------------------------------------------------------------------------


def discover_hamersma_urls() -> list[tuple[str, bool]]:
    """Return (detail page, is in the alcohol-free section) for every wine reviewed at Lidl."""

    def fetch_page(section: str, page: int) -> str:
        url = f"{HAMERSMA_BASE}/{section}/?_sfm_search_salespoints=Lidl&_sf_sort_order=date+desc&sf_paged={page}"
        return http_request(url).decode("utf-8", errors="replace")

    found: dict[str, bool] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        for section, path, is_af in (("wijn", "wijn", False), ("alcoholvrij", "alcoholvrij/wijn", True)):
            link_re = re.compile(rf'href="({re.escape(HAMERSMA_BASE)}/{path}/[a-z-]+/\d+/[^"?#/]+)/?"')
            first = fetch_page(section, 1)
            last = max((int(n) for n in re.findall(r"sf_paged=(\d+)", first)), default=1)
            rest = pool.map(lambda page, section=section: fetch_page(section, page), range(2, last + 1))
            for body in (first, *rest):
                for url in link_re.findall(body):
                    found.setdefault(f"{url}/", is_af)
    return sorted(found.items())


def parse_hamersma_detail(url: str, html: str, *, is_af_section: bool = False) -> dict[str, Any] | None:
    """Parse one review page. Returns None when it has no price at Lidl."""
    m_id = re.search(r"/(\d+)/[^/]+/?$", url)
    if not m_id:
        return None
    post_id = m_id.group(1)

    m_name = re.search(r'<h3 class="winebyslug__name">(.*?)</h3>', html, re.S)
    m_labels = re.search(r'<h5 class="winebyslug__labels">(.*?)</h5>', html, re.S)
    producer = _strip_tags(m_name.group(1)) if m_name else ""
    labels_raw = _strip_tags(m_labels.group(1)) if m_labels else ""

    # Drop the vintage, as in "Giro Primitivo Puglia IGP 2025"
    cuvee = labels_raw
    m_vint = re.search(r"\b(19[89]\d|20[0-3]\d)\s*$", cuvee)
    if m_vint:
        cuvee = cuvee[: m_vint.start()].strip(" -–,")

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

    # Tasting note
    m_desc = re.search(r'<div class="winebyslug__left--description">(.*?)</div>', html, re.S)
    tasting_note = _strip_tags(m_desc.group(1)) if m_desc else None

    # Image URL
    m_img = re.search(r'<img[^>]*class="winebyslug__left--img"[^>]*src="([^"]+)"', html, re.S)
    image_url = m_img.group(1).strip() if m_img else None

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

    # Grapes and ABV
    grapes: list[str] = []
    abv: float | None = None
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

    price_eur: float | None = None
    m_sp = re.search(r'<table class="table wineinfo__salepoints--table">(.*?)</table>', html, re.S)
    if m_sp:
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m_sp.group(1), re.S):
            tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
            if len(tds) < 2 or "lidl" not in _strip_tags(tds[0]).lower():
                continue
            m_p = re.search(r"(\d+(?:[.,]\d{1,2})?)", _strip_tags(tds[1]))
            if m_p and float(m_p.group(1).replace(",", ".")) > 0:
                price_eur = round(float(m_p.group(1).replace(",", ".")), 2)
    if price_eur is None:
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

    return {
        "store": "lidl",
        "sku": f"dgh-{post_id}",
        "title": title,
        "brand": producer if producer.lower() != "lidl" else None,
        "category": f"Wijn / {badges[0]}" if badges else "Wijn",
        "wine_type": wtype,
        "is_alcohol_free": is_af,
        "is_multipack": is_multipack,
        "size": size_str,
        "volume_ml": vol_ml,
        "in_stock": True,
        "price_eur": price_eur,
        "regular_price_eur": price_eur,
        "is_offer": False,
        "is_multibuy": False,
        "min_qualifying_qty": 1,
        "abv": abv,
        "country": country,
        "region": region,
        "grape": ", ".join(grapes) or None,
        "image_url": image_url,
        "product_url": url,
    }


def fetch_hamersma_catalogue(cached_records: dict[str, dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Return every wine reviewed at Lidl. A known review isn't read again unless a flyer changed its
    price since, so a price the guide itself updates for a new vintage is missed."""
    cached_records = cached_records or {}
    records: list[dict[str, Any]] = []
    to_fetch: list[tuple[str, bool, bool]] = []
    for url, is_af in discover_hamersma_urls():
        prev = cached_records.get(f"dgh-{url.rstrip('/').split('/')[-2]}")
        if prev and prev.get("price_eur") and not any(prev.get(k) for k in ("is_offer", "upcoming_bonus", "discount_desc")):
            records.append(dict(prev))
        else:
            to_fetch.append((url, is_af, prev is not None))

    def fetch(task: tuple[str, bool, bool]) -> dict[str, Any] | None:
        url, is_af, known = task
        try:
            html = http_request(url).decode("utf-8", errors="replace")
        except Exception as exc:
            if known:  # leaving it out would record the wine as delisted
                raise
            print(f"  [hamersma-err] {url}: {exc}", file=sys.stderr)
            return None
        return parse_hamersma_detail(url, html, is_af_section=is_af)

    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        records.extend(rec for rec in pool.map(fetch, to_fetch) if rec)
    return sorted(records, key=lambda rec: rec["sku"], reverse=True)


# ---------------------------------------------------------------------------
# Flyers
# ---------------------------------------------------------------------------

Span = tuple[float, float, float, str]  # x, y, font size, text


def extract_pdf_spans(pdf_bytes: bytes, page_nums: list[int]) -> dict[int, list[Span]]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf_bytes))
    out: dict[int, list[Span]] = {}
    for pno in page_nums:
        if pno > len(reader.pages):
            continue
        spans = out[pno] = []

        def visitor(text: str, cm: Any, tm: Any, font_dict: Any, font_size: float, spans: list[Span] = spans) -> None:
            t = text.replace("\x07", " ").strip()
            if t:
                fs = float(font_size) * max(abs(float(tm[0])), abs(float(tm[3])), 1.0)
                spans.append((round(float(tm[4]), 1), round(float(tm[5]), 1), round(fs, 1), t))

        reader.pages[pno - 1].extract_text(visitor_text=visitor)
    return out


def discover_lidl_flyer_slugs() -> list[str]:
    """Extract active Lidl NL flyer slugs from the public folders page."""
    raw = http_request(LIDL_FOLDERS_URL).decode("utf-8", errors="replace")
    slugs = sorted(set(re.findall(r"/folders/([a-z0-9][a-z0-9-]+)/", urllib.parse.unquote(raw), re.I)))
    if not slugs:
        raise RuntimeError("No flyers found on Lidl's folder page")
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
    flyer_start: str | None,
    flyer_end: str | None,
    page_num: int,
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
                "size": size_str,
                "volume_ml": vol_ml or 750,
                "is_multipack": is_multipack,
                "price_eur": price_eur,
                "regular_price_eur": regular_price,
                "promo_price_eur": price_eur if has_discount else None,
                "is_lidl_plus": pinfo["is_lidl_plus"],
                "discount_desc": pinfo["discount_desc"] if has_discount else None,
                "flyer_slug": flyer_slug,
                "page": page_num,
                "start_date": item_start,
                "end_date": flyer_end,
                "page_image_url": page_image_url,
            }
        )
    return items


LEAFLET_CACHE_VERSION = 3  # raise it when the parsing above changes


def _leaflet_cache_path(pdf_url: str) -> Path:
    base = Path(os.environ.get("ALBERTWINE_CACHE_DIR") or Path.home() / ".cache" / "albertwine")
    return base / "lidl_leaflets" / f"{hashlib.sha256(pdf_url.encode()).hexdigest()[:24]}.json"


def _pdf_version(url: str) -> str | None:
    """Return what the server says identifies this version of the PDF, or None when it doesn't say."""
    resp = get_http_session().head(url, timeout=10)
    return (resp.headers.get("ETag") or resp.headers.get("Last-Modified")) if resp.status_code == 200 else None


def fetch_flyer_wines(slug: str) -> list[dict[str, Any]]:
    """Return the wines in one flyer. The PDFs are tens of MB, so the result is cached until one changes."""
    try:
        payload = json.loads(http_request(f"{SCHWARZ_FLYER_API}?flyer_identifier={urllib.parse.quote(slug)}"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:  # the folder page links to more than flyers
            print(f"  [lidl] {slug} is not a flyer", file=sys.stderr)
            return []
        raise
    flyer = payload.get("flyer") or {}
    pdf_url = flyer.get("pdfUrl")
    # startDate is the day the flyer went online, some days before its offers start.
    start = parse_iso_date(flyer.get("offerStartDate") or flyer.get("startDate"))
    end = parse_iso_date(flyer.get("offerEndDate") or flyer.get("endDate"))

    images: dict[int, str | None] = {}
    for page in flyer.get("pages") or []:
        words = page.get("keyWords") or ""
        if WINE_KEYWORD_RE.search(" ".join(words) if isinstance(words, list) else str(words)):
            images[int(page["number"])] = page.get("image") or page.get("thumbnail")
    if not pdf_url or not images:
        return []

    cache = _leaflet_cache_path(pdf_url)
    key = [LEAFLET_CACHE_VERSION, _pdf_version(pdf_url), list(images), start, end]
    if key[1] and cache.exists():
        cached = json.loads(cache.read_text(encoding="utf-8"))
        if cached.get("key") == key:
            return cached["items"]

    pdf = http_request(pdf_url, timeout=60)
    # pypdf is slow Python: in a process of its own it doesn't hold up the other shops.
    with concurrent.futures.ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as pool:
        spans_by_page = pool.submit(extract_pdf_spans, pdf, list(images)).result(timeout=120)
    items = [
        item
        for page, spans in spans_by_page.items()
        for item in parse_lidl_leaflet_page(
            spans, flyer_slug=slug, flyer_start=start, flyer_end=end, page_num=page, page_image_url=images[page]
        )
    ]
    atomic_write_json(cache, {"key": key, "items": items})
    return items


def fetch_lidl_leaflet_wines(today_nl: str) -> list[dict[str, Any]]:
    """Return one entry per wine from all current flyers, preferring the one with a promotion."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        found = [item for items in pool.map(fetch_flyer_wines, discover_lidl_flyer_slugs()) for item in items]
    found = [item for item in found if not item["end_date"] or item["end_date"] >= today_nl]
    found.sort(key=lambda item: item["start_date"] or "")

    by_wine: dict[tuple[str, int], dict[str, Any]] = {}
    for item in found:
        # Sorted words, so that "Elzas Pinot gris" and "Pinot gris Elsass" are one wine
        wine = (" ".join(sorted(match_tokens(item["title"]))), item["volume_ml"])
        on_sale = not item["start_date"] or item["start_date"] <= today_nl
        kept = by_wine.get(wine)
        if kept is None:
            by_wine[wine] = {**item, "on_sale": on_sale}
        elif item["promo_price_eur"] is not None and kept["promo_price_eur"] is None:
            by_wine[wine] = {**item, "on_sale": on_sale or kept["on_sale"]}
    return list(by_wine.values())


# ---------------------------------------------------------------------------
# Merging the two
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
    ht_ext.update(match_tokens(h_rec.get("grape")))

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
        return round(0.55 * cov_l + 0.30 * cov_h + price_bonus, 4)

    # Allow BIO Prosecco Spumante (tokens {'prosecco', 'spumante'}) -> Allini Organic Prosecco Bio extra dry
    if "prosecco" in l_norm and "prosecco" in h_norm and any(k in l_norm for k in ("bio", "organic")) and any(
        k in h_norm for k in ("bio", "organic")
    ):
        if abs(leaflet_item["regular_price_eur"] - h_rec["regular_price_eur"]) <= 1.5:
            return 0.85

    return 0.0


def _apply_leaflet_to_record(rec: dict[str, Any], lf: dict[str, Any], today_nl: str) -> None:
    """Put the flyer's price, promotion and bottle size on a record."""
    if lf["volume_ml"] != rec["volume_ml"]:
        rec["volume_ml"] = lf["volume_ml"]
        rec["size"] = lf["size"]
    regular, promo = lf["regular_price_eur"], lf["promo_price_eur"]
    rec["price_eur"] = rec["regular_price_eur"] = regular
    if promo is None:
        return
    label = lf["discount_desc"] or "Lidl Actie"
    if not lf["start_date"] or lf["start_date"] <= today_nl:
        rec["price_eur"] = promo
        rec["price_was_eur"] = regular
        rec["is_offer"] = True
        rec["discount_desc"] = label
        rec["bonus_start_date"] = lf["start_date"]
        rec["bonus_end_date"] = lf["end_date"]
        if lf["is_lidl_plus"]:
            rec["promo_eligibility"] = "CARD_ONLY"
    elif not lf["is_lidl_plus"]:  # the site shows an upcoming price as one for everybody
        rec["upcoming_bonus"] = {
            "price_eur": promo,
            "start_date": lf["start_date"],
            "end_date": lf["end_date"],
            "discount_desc": label,
        }


def _build_leaflet_only_record(lf: dict[str, Any], today_nl: str) -> dict[str, Any]:
    title = lf["title"]
    wtype = infer_wine_type(None, [], title)
    if wtype == "other" and re.search(r"\b(freixenet|semi\s*secco|secco|spumante|frizzante|prosecco|cava|champagne)\b", title, re.I):
        wtype = "sparkling"
    elif wtype == "other" and re.search(r"\b(sauternes|chablis|pinot gris|elzas|chardonnay|fiano)\b", title, re.I):
        wtype = "white"
    elif wtype == "other" and re.search(r"\b(barolo|chianti|amarone|primitivo|shiraz|chateauneuf|rhone)\b", title, re.I):
        wtype = "red"

    rec: dict[str, Any] = {
        "store": "lidl",
        "sku": f"leaflet-{slugify(title)}-{lf['volume_ml']}",
        "title": title,
        "brand": "Deluxe" if title.lower().startswith("deluxe ") else None,
        "category": "Wijn / Folder",
        "wine_type": wtype,
        "is_alcohol_free": detect_alcohol_free(title),
        "is_multipack": lf["is_multipack"],
        "size": lf["size"],
        "volume_ml": lf["volume_ml"],
        "in_stock": True,
        "is_offer": False,
        "is_multibuy": False,
        "min_qualifying_qty": 1,
        "image_url": lf["page_image_url"],
        "product_url": f"https://www.lidl.nl/l/nl/folders/{lf['flyer_slug']}/view/flyer/page/{lf['page']}",
    }
    _apply_leaflet_to_record(rec, lf, today_nl)
    return rec


def fetch_lidl_wines(cached_records: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    today_nl = amsterdam_today()
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        reviewed = pool.submit(fetch_hamersma_catalogue, cached_records)
        in_flyers = pool.submit(fetch_lidl_leaflet_wines, today_nl)
        records, leaflet_items = reviewed.result(), in_flyers.result()

    # Give each flyer wine to the review it matches best. The rest get a record of their own.
    unmatched = {rec["sku"]: rec for rec in records}
    for lf in leaflet_items:
        if not lf["on_sale"] and lf["promo_price_eur"] is None:
            continue
        score, sku = max(((_score_lidl_match(lf, rec), sku) for sku, rec in unmatched.items()), key=lambda t: t[0], default=(0.0, ""))
        if score >= 0.70:
            _apply_leaflet_to_record(unmatched.pop(sku), lf, today_nl)
        elif lf["on_sale"]:
            records.append(_build_leaflet_only_record(lf, today_nl))
    return records
