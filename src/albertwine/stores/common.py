"""HTTP, volume, promotion and date parsing shared by the store collectors."""

from __future__ import annotations

import io
import json
import math
import os
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

try:
    from curl_cffi import requests as _cffi_requests  # type: ignore[import-not-found]
except Exception:
    _cffi_requests = None

_HTTP_TLS = threading.local()


def get_http_session(*, fresh: bool = False, impersonate: str = "chrome131") -> Any | None:
    """Return a thread-local pooled curl_cffi Session (HTTP/2 + keep-alive), or None if unavailable."""
    if _cffi_requests is None:
        return None
    if fresh:
        return _cffi_requests.Session(impersonate=impersonate)
    sess = getattr(_HTTP_TLS, "session", None)
    if sess is None:
        sess = _cffi_requests.Session(impersonate=impersonate)
        _HTTP_TLS.session = sess
    return sess


def select_refresh_skus(
    incomplete_skus: list[str],
    complete_skus: list[str],
    *,
    day: str | None = None,
    incomplete_budget: int = 25,
    revalidate_period_days: int = 14,
    revalidate_budget: int = 20,
) -> set[str]:
    """Deterministically pick cached SKUs to retry (incomplete) or revalidate (complete) on `day`.

    - Retries up to `incomplete_budget` incomplete SKUs, rotating daily across the backlog.
    - Revalidates a `1 / revalidate_period_days` slice of complete SKUs (up to `revalidate_budget`)
      so detail-page changes under the same SKU (ABV, origin, PDP stock) are caught over time.
    - Pure function of `(day, skus)` so same-day reruns pick the exact same SKUs (idempotent).
    """
    day_str = day or amsterdam_today()
    day_ord = date.fromisoformat(day_str).toordinal()
    chosen: set[str] = set()

    inc = sorted(dict.fromkeys(incomplete_skus))
    if inc and incomplete_budget > 0:
        if len(inc) <= incomplete_budget:
            chosen.update(inc)
        else:
            offset = (day_ord * incomplete_budget) % len(inc)
            for i in range(incomplete_budget):
                chosen.add(inc[(offset + i) % len(inc)])

    comp = sorted(dict.fromkeys(complete_skus))
    if comp and revalidate_budget > 0 and revalidate_period_days > 0:
        per_day = min(revalidate_budget, max(1, math.ceil(len(comp) / revalidate_period_days)))
        if len(comp) <= per_day:
            chosen.update(comp)
        else:
            offset = (day_ord * per_day) % len(comp)
            for i in range(per_day):
                chosen.add(comp[(offset + i) % len(comp)])

    return chosen

AMSTERDAM_TZ = ZoneInfo("Europe/Amsterdam")

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)

DUTCH_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mrt": 3,
    "mar": 3,
    "apr": 4,
    "mei": 5,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "okt": 10,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def amsterdam_today() -> str:
    return datetime.now(AMSTERDAM_TZ).strftime("%Y-%m-%d")


def amsterdam_today_date() -> date:
    return datetime.now(AMSTERDAM_TZ).date()


def http_request(
    url: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 25,
    max_retries: int = 5,
    use_pool: bool = True,
) -> bytes:
    req_headers = {
        "User-Agent": USER_AGENT,
        "Accept-Language": "nl-NL,nl;q=0.9,en;q=0.8",
    }
    if headers:
        req_headers.update(headers)

    sess = get_http_session() if use_pool else None
    if sess is not None:
        method = "POST" if data is not None else "GET"
        for attempt in range(max_retries):
            try:
                resp = sess.request(
                    method,
                    url,
                    data=data,
                    headers=req_headers,
                    timeout=timeout,
                )
                code = int(resp.status_code)
                if 200 <= code < 300:
                    return bytes(resp.content)
                if code in (429, 500, 502, 503, 504) and attempt < max_retries - 1:
                    ra = resp.headers.get("Retry-After")
                    base = float(ra) if (ra and str(ra).isdigit()) else min(60.0, 1.5 * (2**attempt))
                    sleep_s = base + random.uniform(0.2, 1.0)
                    print(f"  [retry-{code}] {url[:90]} -> sleeping {sleep_s:.1f}s", file=sys.stderr, flush=True)
                    time.sleep(sleep_s)
                    continue
                raise urllib.error.HTTPError(
                    url,
                    code,
                    f"HTTP {code}",
                    resp.headers,  # type: ignore[arg-type]
                    io.BytesIO(bytes(resp.content)),
                )
            except urllib.error.HTTPError:
                raise
            except Exception as e:
                if attempt < max_retries - 1:
                    sleep_s = min(30.0, 1.5 * (2**attempt)) + random.uniform(0.2, 1.0)
                    print(f"  [retry-net] {e} on {url[:90]} -> sleeping {sleep_s:.1f}s", file=sys.stderr, flush=True)
                    time.sleep(sleep_s)
                    continue
                raise
        raise RuntimeError(f"Exhausted retries for {url}")

    for attempt in range(max_retries):
        req = urllib.request.Request(url, data=data, headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < max_retries - 1:
                ra = e.headers.get("Retry-After") if e.headers else None
                base = float(ra) if (ra and ra.isdigit()) else min(60.0, 2.0 * (2**attempt))
                sleep_s = base + random.uniform(0.3, 1.5)
                print(f"  [retry-{e.code}] {url[:90]} -> sleeping {sleep_s:.1f}s", file=sys.stderr, flush=True)
                time.sleep(sleep_s)
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < max_retries - 1:
                sleep_s = 2.0 * (2**attempt) + random.uniform(0.3, 1.5)
                print(f"  [retry-net] {e} on {url[:90]} -> sleeping {sleep_s:.1f}s", file=sys.stderr, flush=True)
                time.sleep(sleep_s)
                continue
            raise
    raise RuntimeError(f"Exhausted retries for {url}")


def parse_volume_ml(unit_size: str | None, title: str | None = None) -> tuple[int | None, bool]:
    """Return (total_volume_ml, is_multipack) from packaging/unit size, falling back to title."""
    combined_lower = f"{unit_size or ''} {title or ''}".lower()
    has_multi_bottles = bool(re.search(r"\b([2-9]|\d{2,})\s*(?:flessen|flesjes|pack)\b", combined_lower))
    for raw in (unit_size, title):
        if not raw:
            continue
        s = re.sub(r"(\d)\s*[.,]\s*(\d)", r"\1.\2", raw.lower().strip())
        m_pack = re.search(r"(\d+)\s*x\s*([0-9]+(?:\.[0-9]+)?)\s*(ml|cl|l|liter)\b", s)
        if m_pack:
            cnt = int(m_pack.group(1))
            val = float(m_pack.group(2))
            unit = m_pack.group(3)
            mult = 1.0 if unit == "ml" else (10.0 if unit == "cl" else 1000.0)
            return int(round(cnt * val * mult)), cnt > 1 or has_multi_bottles
        m_single = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(ml|cl|l|liter)\b", s)
        if m_single:
            val = float(m_single.group(1))
            unit = m_single.group(2)
            mult = 1.0 if unit == "ml" else (10.0 if unit == "cl" else 1000.0)
            ml = int(round(val * mult))
            if ml == 75000:
                ml = 750
            return ml, has_multi_bottles
    return None, has_multi_bottles


def parse_dutch_day_month(day: int | None, month_short: str | None, ref: date | None = None) -> str | None:
    """Resolve Dutch day + short month ('nov', 'dec', 'jan', 'mrt') to YYYY-MM-DD."""
    if not day or not month_short:
        return None
    m_key = month_short.strip().lower().rstrip(".")[:3]
    month = DUTCH_MONTHS.get(m_key)
    if not month:
        return None
    today = ref or amsterdam_today_date()
    year = today.year
    # Handle year rollover around Dec <-> Jan (within +/- 180 days of today)
    candidates = []
    for y in (year - 1, year, year + 1):
        try:
            d = date(y, month, int(day))
            candidates.append((abs((d - today).days), d))
        except ValueError:
            continue
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0])
    return candidates[0][1].isoformat()


def parse_iso_date(val: str | None) -> str | None:
    """Extract YYYY-MM-DD from an ISO timestamp or date string."""
    if not val:
        return None
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", val.strip())
    return m.group(1) if m else None


def parse_multibuy_mechanic(
    desc: str | None,
    regular_price_eur: float | None,
    volume_discounts: list[dict[str, Any]] | None = None,
) -> tuple[bool, int, float | None]:
    """Parse Dutch multi-buy mechanics.

    Returns (is_multibuy, min_qualifying_qty, effective_unit_price_eur).
    """
    if volume_discounts:
        tiers = [
            t for t in volume_discounts
            if isinstance(t, dict) and (t.get("volume") or 0) > 1 and t.get("discount") is not None
        ]
        if tiers:
            tiers.sort(key=lambda t: int(t["volume"]))
            best = tiers[0]
            qty = int(best["volume"])
            disc = float(best["discount"])
            # Jumbo volumeDiscounts.discount can be percentage or cents; keep conservative if ambiguous
            eff = None
            if regular_price_eur is not None and 0 < disc < 100:
                eff = round(regular_price_eur * (1.0 - disc / 100.0), 2)
            return True, qty, eff

    if not desc:
        return False, 1, None
    s = desc.strip().lower().replace(",", ".")

    # "6=5" means six units for the price of five.
    m = re.search(r"\b(\d+)\s*=\s*(\d+)\b", s)
    if m:
        qty, paid = map(int, m.groups())
        if 0 < paid < qty:
            return True, qty, round(regular_price_eur * paid / qty, 2) if regular_price_eur else None

    # "1+1 gratis", "2+1 gratis", "3+1 gratis", "2 + 1 gratis"
    m = re.search(r"\b(\d+)\s*\+\s*(\d+)\s*gratis\b", s)
    if m:
        buy, free = int(m.group(1)), int(m.group(2))
        total = buy + free
        if total > 1:
            eff = round(regular_price_eur * buy / total, 2) if regular_price_eur else None
            return True, total, eff

    # "2e halve prijs"
    if "2e halve prijs" in s or "2de halve prijs" in s:
        eff = round(regular_price_eur * 0.75, 2) if regular_price_eur else None
        return True, 2, eff

    # "2e 50% korting" / "2e voor 50%" / "2e met 50% korting"
    m = re.search(r"\b2e\s+(?:met\s+)?(\d+)%\s*korting\b", s)
    if m:
        pct = float(m.group(1))
        eff = round(regular_price_eur * (2.0 - pct / 100.0) / 2.0, 2) if regular_price_eur else None
        return True, 2, eff

    # "2 voor €10" / "2 voor 10.00" / "2 voor 10.-" / "3 voor 15"
    m = re.search(r"\b(\d+)\s+voor\s+€?\s*(\d+(?:\.\d{1,2})?)", s)
    if m:
        qty = int(m.group(1))
        bundle_price = float(m.group(2))
        if qty > 1 and bundle_price > 0:
            return True, qty, round(bundle_price / qty, 2)

    # "bij 2 stuks" / "vanaf 2 stuks" / "per 6 flessen"
    m = re.search(r"\b(?:bij|vanaf|per)\s+(\d+)\s+(?:stuks|flessen)\b", s)
    if m:
        qty = int(m.group(1))
        if qty > 1:
            return True, qty, None

    return False, 1, None


_ZERO_PCT_RE = re.compile(r"(?<![0-9.,])0(?:[.,]0)?\s*%")
_ZERO_ZERO_RE = re.compile(r"(?<![0-9.,])0[.,]0(?![0-9])")


def detect_alcohol_free(title: str | None, subcategories: list[str] | None = None) -> bool:
    for sc in subcategories or []:
        sl = sc.lower()
        if "alcoholvrij" in sl or _ZERO_ZERO_RE.search(sl) or _ZERO_PCT_RE.search(sl):
            return True
    t = (title or "").lower()
    if any(tok in t for tok in ("alcoholvrij", "alcohol-vrij", "alcohol free", "simply 0")):
        return True
    if _ZERO_PCT_RE.search(t) or _ZERO_ZERO_RE.search(t):
        return True
    return False


def infer_wine_type(
    category: str | None,
    subcategories: list[str] | None,
    title: str | None,
) -> str:
    """Classify wine into: red, white, rose, sparkling, fortified, other."""
    subs = " ".join(subcategories or []).lower()
    cat = (category or "").lower()
    t = (title or "").lower()
    combined_cat = f"{cat} {subs}"

    if any(k in combined_cat for k in ("port", "sherry", "vermouth", "madeira")):
        return "fortified"
    if any(k in combined_cat for k in ("bubbels", "mousserend", "champagne", "cava", "prosecco", "spumante", "sparkling", "hugo")):
        return "sparkling"
    if any(k in combined_cat for k in ("rosé", "rose")):
        return "rose"
    if "witte wijn" in combined_cat:
        return "white"
    if "rode wijn" in combined_cat:
        return "red"

    # Fallback on title keywords (essential for alcohol-free wines & Dirk's mixed subgroups)
    if any(k in t for k in ("cocktail", "pornstar", "sangria", "glühwein", "gluhwein", "bisschopswijn")):
        return "other"
    if any(k in t for k in ("port ", " port", "sherry", "vermouth", "madeira", "marsala")):
        return "fortified"
    if any(k in t for k in ("champagne", "prosecco", "cava", "spumante", "frizzante", "cremant", "crémant", "sparkling", "brut", "bubbel", "mousserend", "lambrusco", "hugo", "spritz")):
        return "sparkling"
    if any(k in t for k in ("rosé", "rose", "blush", "pink")):
        return "rose"
    if any(k in t for k in ("cabernet sauvignon", "cabernet franc", "cabernet ")):
        return "red"
    if any(
        k in t
        for k in (
            " wit",
            "wit ",
            "witte",
            "blanc",
            "bianco",
            "blanco",
            "chardonnay",
            "sauvignon",
            "pinot grigio",
            "pinot gris",
            "pinot blanc",
            "riesling",
            "viognier",
            "verdejo",
            "chenin",
            "moscato",
            "muscat",
            "grüner",
            "gruner",
            "vermentino",
            "verdicchio",
            "gewürz",
            "gewurz",
            "vinho verde",
            "chablis",
            "sancerre",
            "albarino",
            "albariño",
            "colombard",
            "soave",
            "lugana",
            "pecorino",
            "trebbiano",
            "garganega",
            "macabeo",
            "sémillon",
            "semillon",
        )
    ):
        return "white"
    if any(
        k in t
        for k in (
            " rood",
            "rood ",
            "rode",
            "rouge",
            "rosso",
            "tinto",
            "merlot",
            "cabernet",
            "shiraz",
            "syrah",
            "malbec",
            "primitivo",
            "tempranillo",
            "rioja",
            "pinot noir",
            "sangiovese",
            "chianti",
            "montepulciano",
            "bordeaux",
            "cotes du rhone",
            "côtes du rhône",
            "barolo",
            "barbaresco",
            "valpolicella",
            "amarone",
            "ripasso",
            "zinfandel",
            "grenache",
            "garnacha",
            "carménère",
            "carmenere",
            "pinotage",
            "nebbiolo",
            "barbera",
            "nero d'avola",
            "appassimento",
            "corvina",
            "bobal",
            "monastrell",
            "touriga",
            "beaujolais",
            "bourgogne",
            "medoc",
            "médoc",
            "saint-emilion",
            "saint-émilion",
            "chateauneuf",
            "châteauneuf",
            "reserva",
            "crianza",
        )
    ):
        return "red"
    return "other"


def atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
