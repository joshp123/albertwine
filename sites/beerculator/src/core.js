/**
 * Pure domain core for Beerculator (multi-store, NL + UK).
 * Zero DOM dependencies: additive drink tabs (Beer, Cider & radler, 0.0),
 * multi-select style checkboxes (with Fruit & pastry opt-in),
 * country-aware store registries & currency (€ for NL, £ for UK),
 * two-week true-frontier Bonus pricing (matching Albert Wine),
 * pure Pareto 0.15★ best-value band, matching-pack cross-store comparison,
 * sorting, and aisle lookup.
 */

import {
  loadSavedCookie,
  makeListingKey,
  makeListingUrlKey,
  persistSavedCookie,
  resolveExactSavedListing,
} from "../shared/saved.js";

export const BAND_EPS = 0.15;
export const SAVED_BEER_COOKIE_PREFIX = "bc_saved_";

export const BEER_TABS = [
  { id: "beer", label: "Beer", dotClass: "tab-dot-beer" },
  { id: "cider_radler", label: "Cider & radler", dotClass: "tab-dot-cider" },
  { id: "na", label: "0.0", dotClass: "tab-dot-na" },
];

export const DEFAULT_TAB_IDS = ["beer"];

export const STORE_GROUPS = [
  { id: "supermarket", label: "Supermarkets", defaultOn: true },
  { id: "wholesale", label: "Wholesale", defaultOn: false },
  { id: "specialist", label: "Specialists", defaultOn: false },
];

export const STORES_BY_COUNTRY = {
  nl: [
    { id: "ah", group: "supermarket", label: "Albert Heijn", shortLabel: "AH" },
    { id: "jumbo", group: "supermarket", label: "Jumbo", shortLabel: "Jumbo" },
    { id: "dirk", group: "supermarket", label: "Dirk", shortLabel: "Dirk" },
    { id: "picnic", group: "supermarket", label: "Picnic", shortLabel: "Picnic" },
    { id: "lidl", group: "supermarket", label: "Lidl", shortLabel: "Lidl" },
    { id: "aldi", group: "supermarket", label: "Aldi", shortLabel: "Aldi" },
    { id: "hanos", group: "wholesale", label: "HANOS", shortLabel: "HANOS" },
    { id: "sligro", group: "wholesale", label: "Sligro", shortLabel: "Sligro" },
    { id: "drankdozijn", group: "specialist", label: "Drankdozijn", shortLabel: "Drankdozijn" },
    { id: "beerrepublic", group: "specialist", label: "BeerRepublic", shortLabel: "BeerRepublic" },
  ],
  gb: [
    { id: "tesco_uk", group: "supermarket", label: "Tesco", shortLabel: "Tesco" },
    { id: "sainsburys_uk", group: "supermarket", label: "Sainsbury's", shortLabel: "Sainsbury's" },
    { id: "asda_uk", group: "supermarket", label: "Asda", shortLabel: "Asda" },
    { id: "waitrose_uk", group: "supermarket", label: "Waitrose", shortLabel: "Waitrose" },
    { id: "ms_uk", group: "supermarket", label: "M&S Foodhall", shortLabel: "M&S" },
    { id: "ocado_uk", group: "supermarket", label: "Ocado", shortLabel: "Ocado" },
    { id: "aldi_uk", group: "supermarket", label: "Aldi UK", shortLabel: "Aldi" },
    { id: "lidl_uk", group: "supermarket", label: "Lidl UK", shortLabel: "Lidl" },
  ],
};

export const STORES = [...STORES_BY_COUNTRY.nl, ...STORES_BY_COUNTRY.gb];
export const ALL_STORE_IDS = STORES.map((s) => s.id);
const KNOWN_STORE_SET = new Set(ALL_STORE_IDS);
export const DEFAULT_STORE_IDS = STORES_BY_COUNTRY.nl
  .filter((s) => s.group === "supermarket")
  .map((s) => s.id);
const STORE_MAP = new Map(STORES.map((s) => [s.id, s]));

export function getPackListingKey(pk) {
  if (!pk) return null;
  return makeListingKey(pk.store || "ah", pk.sku);
}

export function loadPersistedSavedBeers(cookieTarget = typeof document !== "undefined" ? document : null) {
  return loadSavedCookie({
    prefix: SAVED_BEER_COOKIE_PREFIX,
    knownStores: KNOWN_STORE_SET,
    safeUrl: safeHttpUrl,
    cookieTarget,
  });
}

export function persistSavedBeers(savedMap, cookieTarget = typeof document !== "undefined" ? document : null) {
  persistSavedCookie(savedMap, {
    prefix: SAVED_BEER_COOKIE_PREFIX,
    cookieTarget,
  });
}

let cachedIndexBeersRef = null;
let cachedBeerIndex = null;

export function getBeerCatalogIndex(allBeers) {
  if (cachedBeerIndex && cachedIndexBeersRef === allBeers) {
    return cachedBeerIndex;
  }
  const byListingId = new Map();
  const byStoreUrl = new Map();
  for (const b of allBeers || []) {
    for (const pk of b.packs || []) {
      if (isTapKegPack(pk)) continue;
      const store = pk.store || "ah";
      const lid = makeListingKey(store, pk.sku);
      if (lid && !byListingId.has(lid)) {
        byListingId.set(lid, { beer: b, pack: pk });
      }
      const urlKey = makeListingUrlKey(store, pk.url || pk.ah_url);
      if (urlKey && !byStoreUrl.has(urlKey)) {
        byStoreUrl.set(urlKey, { beer: b, pack: pk });
      }
    }
  }
  cachedIndexBeersRef = allBeers;
  cachedBeerIndex = { byListingId, byStoreUrl };
  return cachedBeerIndex;
}

export function resolveSavedBeerPack(key, meta, allBeers) {
  return resolveExactSavedListing(key, meta, getBeerCatalogIndex(allBeers));
}

let savedLookupMapRef = null;
let savedLookupBeersRef = null;
let savedLookupCache = null;

function getSavedPackLookup(savedMap, allBeers) {
  if (savedLookupCache && savedLookupMapRef === savedMap && savedLookupBeersRef === allBeers) {
    return savedLookupCache;
  }
  const lookup = new Map();
  if (savedMap && savedMap.size > 0) {
    for (const [key, meta] of savedMap.entries()) {
      lookup.set(key, key);
      const resolved = resolveSavedBeerPack(key, meta, allBeers);
      if (resolved) {
        const rlid = getPackListingKey(resolved.pack);
        if (rlid && !lookup.has(rlid)) lookup.set(rlid, key);
      }
    }
  }
  savedLookupMapRef = savedMap;
  savedLookupBeersRef = allBeers;
  savedLookupCache = lookup;
  return savedLookupCache;
}

export function findSavedKeyForPack(pk, savedMap, allBeers = null) {
  if (!pk || !savedMap || savedMap.size === 0) return null;
  const lid = getPackListingKey(pk);
  if (lid && savedMap.has(lid)) return lid;
  if (allBeers && lid) {
    const lookup = getSavedPackLookup(savedMap, allBeers);
    if (lookup.has(lid)) return lookup.get(lid);
  }
  return null;
}

export function isPackSaved(pk, savedMap, allBeers = null) {
  return Boolean(findSavedKeyForPack(pk, savedMap, allBeers));
}

/**
 * Shared "cheaper today" rule for Beerculator drawer, header chip, chart hearts, and legend:
 * true when the saved pack is on an active single-pack promotion (Bonus / UK Offer) OR
 * priced below what was saved. UK loyalty card-only prices do NOT qualify.
 */
export function isSavedBeerCheaperNow(pk, savedMap, allBeers = null) {
  if (!pk) return false;
  const currentShelf = typeof pk.price_eur === "number" && pk.price_eur > 0 ? pk.price_eur : null;
  const wasShelf = typeof pk.price_was_eur === "number" && pk.price_was_eur > 0 ? pk.price_was_eur : null;
  if (wasShelf != null && currentShelf != null && currentShelf < wasShelf - 0.005) {
    return true;
  }
  const key = findSavedKeyForPack(pk, savedMap, allBeers);
  if (!key) return false;
  const meta = savedMap.get(key);
  const savedPrice =
    typeof meta?.saved_price_eur === "number" && meta.saved_price_eur > 0
      ? meta.saved_price_eur
      : null;
  return savedPrice != null && currentShelf != null && currentShelf < savedPrice - 0.005;
}

export function toggleSavedBeerPack(
  savedMap,
  { key: explicitKey = null, beer = null, pack = null, allBeers = null, todayIso = null, country = "nl" }
) {
  const next = new Map(savedMap || []);
  const existingKey =
    (explicitKey && next.has(explicitKey) ? explicitKey : null) ||
    (pack ? findSavedKeyForPack(pack, next, allBeers) : null);
  if (existingKey) {
    next.delete(existingKey);
    return next;
  }
  if (!pack) return next;
  const key = explicitKey || getPackListingKey(pack);
  if (!key) return next;
  const dateStr = todayIso || getAmsterdamToday(country);
  // Always record today's actual shelf price for this shop and SKU, whichever week is previewed
  const index = allBeers ? getBeerCatalogIndex(allBeers) : null;
  const rawEntry = index?.byListingId?.get(key) || null;
  const rawBeer = rawEntry?.beer || beer;
  const rawPack = rawEntry?.pack || pack;
  const resolvedToday = resolvePackPricing(rawPack, rawBeer?.abv ?? null, dateStr, {
    bonusMode: "current",
  });
  const shelfPrice =
    typeof resolvedToday?.price_eur === "number" && resolvedToday.price_eur > 0
      ? resolvedToday.price_eur
      : typeof pack.price_eur === "number" && pack.price_eur > 0
        ? pack.price_eur
        : null;
  next.set(key, {
    key,
    store: rawPack.store || "ah",
    sku: String(rawPack.sku),
    title: rawBeer?.display_name || "",
    pack_label: rawPack.pack_label || "",
    product_url: safeHttpUrl(rawPack.url || rawPack.ah_url),
    saved_price_eur: shelfPrice,
    saved_at: dateStr,
  });
  return next;
}

export function clearSavedBeersForCountry(savedMap, country = "nl") {
  const countryStoreSet = new Set(getStoresForCountry(country).map((s) => s.id));
  const next = new Map();
  for (const [k, meta] of (savedMap || new Map()).entries()) {
    if (!countryStoreSet.has(meta?.store)) {
      next.set(k, meta);
    }
  }
  return next;
}

export function computeSavedBeerSummary(
  allBeers,
  state,
  todayIso = getAmsterdamToday(state.country || "nl")
) {
  const savedMap = state.savedBeers;
  const country = state.country || "nl";
  const countryStoreSet = new Set(getStoresForCountry(country).map((s) => s.id));
  if (!savedMap || savedMap.size === 0) {
    return { items: [], totalCount: 0, cheaperNowCount: 0 };
  }

  const selectedStores = state.stores || new Set();
  const DEAL_RANK = {
    cheaper_now: 0,
    bonus_next: 1,
    multibuy: 2,
    card_only: 3,
    regular: 4,
    other_shop: 5,
    missing: 6,
  };

  const items = [];
  let cheaperNowCount = 0;

  for (const [key, meta] of savedMap.entries()) {
    if (!meta?.store || !countryStoreSet.has(meta.store)) continue;
    const hit = resolveSavedBeerPack(key, meta, allBeers);
    const beer = hit?.beer || null;
    const rawPack = hit?.pack || null;
    const pkNow = rawPack
      ? resolvePackPricing(rawPack, beer?.abv ?? null, todayIso, { bonusMode: "current" })
      : null;
    const pkNext =
      rawPack && country !== "gb"
        ? resolvePackPricing(rawPack, beer?.abv ?? null, todayIso, { bonusMode: "next_week" })
        : null;

    const inSelectedStores = Boolean(pkNow && selectedStores.has(pkNow.store));

    let dealKind = "missing";
    let pctOff = 0;
    let priceDrop = null;
    let hasOfferNow = false;
    let hasNextWeekBonus = false;

    if (pkNow && inSelectedStores) {
      const currentShelf = pkNow.price_eur;
      const savedPrice =
        typeof meta?.saved_price_eur === "number" && meta.saved_price_eur > 0
          ? meta.saved_price_eur
          : null;

      if (savedPrice != null && typeof currentShelf === "number" && currentShelf < savedPrice - 0.005) {
        priceDrop = {
          fromPrice: savedPrice,
          toPrice: currentShelf,
          savedAt: meta.saved_at || null,
          deltaEur: +(savedPrice - currentShelf).toFixed(2),
          pctOff: Math.round((1 - currentShelf / savedPrice) * 100),
        };
      }

      hasOfferNow = Boolean(
        pkNow.price_was_eur != null && currentShelf < pkNow.price_was_eur - 0.005
      );
      hasNextWeekBonus = Boolean(
        pkNext &&
          pkNext.price_was_eur != null &&
          pkNext.price_eur < pkNext.price_was_eur - 0.005
      );
      const hasMultibuy = Boolean(pkNow.multibuy?.discount_desc);
      const hasCardDeal = Boolean(
        pkNow.card_price_eur != null &&
          pkNow.card_price_eur < currentShelf - 0.005 &&
          pkNow.card_label
      );

      if (priceDrop || hasOfferNow) {
        dealKind = "cheaper_now";
        pctOff = priceDrop
          ? priceDrop.pctOff
          : Math.round((1 - currentShelf / pkNow.price_was_eur) * 100);
        cheaperNowCount += 1;
      } else if (hasNextWeekBonus) {
        dealKind = "bonus_next";
        pctOff = Math.round((1 - pkNext.price_eur / pkNext.price_was_eur) * 100);
      } else if (hasMultibuy) {
        dealKind = "multibuy";
      } else if (hasCardDeal) {
        dealKind = "card_only";
      } else {
        dealKind = "regular";
      }
    } else if (pkNow) {
      dealKind = "other_shop";
    }

    items.push({
      key,
      meta,
      beer,
      pack: pkNow,
      inSelectedStores,
      dealKind,
      pctOff,
      priceDrop,
      hasOfferNow,
      hasNextWeekBonus,
    });
  }

  items.sort((a, b) => {
    const rankDiff = (DEAL_RANK[a.dealKind] ?? 9) - (DEAL_RANK[b.dealKind] ?? 9);
    if (rankDiff !== 0) return rankDiff;
    if (a.dealKind === "cheaper_now" || a.dealKind === "bonus_next") {
      if (b.pctOff !== a.pctOff) return b.pctOff - a.pctOff;
    }
    const rDiff = (b.beer?.rating || 0) - (a.beer?.rating || 0);
    if (rDiff !== 0) return rDiff;
    return (a.pack?.price_eur || 999) - (b.pack?.price_eur || 999);
  });

  return {
    items,
    totalCount: items.length,
    cheaperNowCount,
  };
}

export function getStoresForCountry(country = "nl") {
  return STORES_BY_COUNTRY[country] || STORES_BY_COUNTRY.nl;
}

export function getDefaultStoreIds(country = "nl") {
  return getStoresForCountry(country)
    .filter((s) => s.group === "supermarket")
    .map((s) => s.id);
}

export function getCurrencySymbol(country = "nl") {
  return country === "gb" ? "£" : "€";
}

export function getStoreMeta(id) {
  return (
    STORE_MAP.get(id) || {
      id: id || "ah",
      group: "supermarket",
      label: id || "AH",
      shortLabel: id || "AH",
    }
  );
}

export const STYLE_DEFS = {
  beer: [
    { id: "pils_lager", label: "Pils & lager", description: "Pilsners, helles, export, Mexican & dark lagers.", defaultOn: true },
    { id: "blond", label: "Blond & golden", description: "Belgian blond, saison, golden ale, bitter, kölsch & amber ale.", defaultOn: true },
    { id: "tripel_strong", label: "Tripel & strong", description: "Tripels, Belgian strong golden ales & bière brut.", defaultOn: true },
    { id: "dubbel_quad", label: "Dubbel & quad", description: "Dark abbey ales, quadrupels, barleywines & strong ales.", defaultOn: true },
    { id: "ipa", label: "IPA & pale ale", description: "West Coast, hazy/NEIPA, double/triple IPA & pale ales.", defaultOn: true },
    { id: "wit_weizen", label: "Wit & weizen", description: "Witbier, hefeweizen, dunkelweizen & wheat ales.", defaultOn: true },
    { id: "bock_stout", label: "Bock & stout", description: "Bocks, doppelbocks, stouts & porters (excluding pastry).", defaultOn: true },
    { id: "lambic_wild", label: "Lambic & wild", description: "Traditional gueuze, kriek, oud bruin, Flanders red & wild ales.", defaultOn: true },
    { id: "strong_lager", label: "Strong lager", description: "High-ABV strong lager cans (8.6, Kanon).", defaultOn: true },
    { id: "other_beer", label: "Other styles", description: "Spiced, smoked, honey, historical & specialty grain beers.", defaultOn: true },
    { id: "fruit_pastry", label: "Fruit & pastry", description: "Smoothie & fruited sours, pastry stouts, milkshake IPAs & fruit beers.", defaultOn: false, group: "hype" },
  ],
  cider_radler: [
    { id: "cider", label: "Cider & perry", description: "Dry, sweet, traditional & fruit ciders and perries.", defaultOn: true },
    { id: "radler_shandy", label: "Radler & flavoured", description: "Radlers, shandies & tequila-flavoured beers (Desperados).", defaultOn: true },
  ],
  na: [
    { id: "pils_lager", label: "0.0 Pils & lager", description: "Alcohol-free pilsners and lagers.", defaultOn: true },
    { id: "blond_dark", label: "0.0 Blond & dark", description: "Alcohol-free blonds, dubbels, tripels & stouts.", defaultOn: true },
    { id: "ipa", label: "0.0 IPA & pale ale", description: "Alcohol-free hoppy IPAs and pale ales.", defaultOn: true },
    { id: "wit_weizen", label: "0.0 Wit & weizen", description: "Alcohol-free wheat beers and weizens.", defaultOn: true },
    { id: "radler_fruit", label: "0.0 Radler & cider", description: "0.0 radlers, fruit beers & ciders.", defaultOn: true },
  ],
};

const STYLE_MAP = new Map();
for (const [tabId, defs] of Object.entries(STYLE_DEFS)) {
  for (const def of defs) {
    STYLE_MAP.set(`${tabId}:${def.id}`, def);
  }
}

export function styleKey(tabId, styleId) {
  return `${tabId}:${styleId}`;
}

export function getStyleMeta(tabId, styleId) {
  return STYLE_MAP.get(styleKey(tabId, styleId)) || { id: styleId, label: "—", description: "" };
}

export function getDefaultStyleKeys() {
  const keys = new Set();
  for (const [tabId, defs] of Object.entries(STYLE_DEFS)) {
    for (const def of defs) {
      if (def.defaultOn) keys.add(styleKey(tabId, def.id));
    }
  }
  return keys;
}

export function getAllStyleKeysForTabs(tabs) {
  const keys = [];
  for (const t of BEER_TABS) {
    if (!tabs.has(t.id)) continue;
    for (const def of STYLE_DEFS[t.id] || []) {
      keys.push(styleKey(t.id, def.id));
    }
  }
  return keys;
}

export function getDefaultStyleKeysForTabs(tabs) {
  const keys = [];
  for (const t of BEER_TABS) {
    if (!tabs.has(t.id)) continue;
    for (const def of STYLE_DEFS[t.id] || []) {
      if (def.defaultOn) keys.push(styleKey(t.id, def.id));
    }
  }
  return keys;
}

export function getPrimaryTab(tabs) {
  if (tabs.has("beer")) return "beer";
  if (tabs.has("cider_radler")) return "cider_radler";
  return "na";
}

export function getAxisMeta(axis, country = "nl") {
  const sym = getCurrencySymbol(country);
  if (axis === "ppu") {
    return {
      id: "ppu",
      symbol: sym,
      title: "Price per unit of alcohol",
      definition:
        country === "gb"
          ? "1 unit = 10 ml of pure alcohol (half a pint of 4% beer)"
          : "1 unit = 10 ml of pure alcohol (200 ml of 5% pils)",
      switchLabel: `Back to ${sym}/L`,
      drawerColLabel: "Per unit",
      suffix: "/unit",
      minDom: 0.2,
      maxDomCap: 3.5,
      defaultMin: 0.2,
      defaultMax: 1.0,
      ticks: [0.25, 0.4, 0.6, 1.0, 1.5, 2.5],
      presets: [
        { id: "low", label: `Under ${sym}0.50`, min: 0.2, max: 0.5 },
        { id: "mid", label: `${sym}0.50–${sym}1`, min: 0.5, max: 1.0 },
        { id: "high", label: `${sym}1+`, min: 1.0, max: 99 },
        { id: "all", label: "All", min: 0.2, max: 99 },
      ],
      fmt: (v) => `${sym}${v.toFixed(2)}`,
      fmtHandle: (v) => `${sym}${v.toFixed(2)}/unit`,
      snap: (v) => Math.round(v * 20) / 20,
      minGap: 0.08,
      step: "0.05",
    };
  }
  const midMax = country === "gb" ? 7.0 : 8.0;
  return {
    id: "ppl",
    symbol: sym,
    title: "Price per litre",
    definition: "",
    switchLabel: `Compare ${sym}/unit`,
    drawerColLabel: "Per litre",
    suffix: "/L",
    minDom: 1.0,
    maxDomCap: 35.0,
    defaultMin: 1.0,
    defaultMax: midMax,
    ticks: [1.5, 2.5, 4, 6, 10, 16, 25],
    presets: [
      { id: "low", label: `Under ${sym}3`, min: 1.0, max: 3.0 },
      { id: "mid", label: `${sym}3–${sym}${midMax}`, min: 3.0, max: midMax },
      { id: "high", label: `${sym}${midMax}+`, min: midMax, max: 99 },
      { id: "all", label: "All", min: 1.0, max: 99 },
    ],
    fmt: (v) => `${sym}${v.toFixed(2)}`,
    fmtHandle: (v) => `${sym}${v.toFixed(2)}/L`,
    snap: (v) => Math.round(v * 4) / 4,
    minGap: 0.4,
    step: "0.5",
  };
}

export function getAmsterdamToday(country = "nl") {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: country === "gb" ? "Europe/London" : "Europe/Amsterdam",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
}

export function getNextWeekMonday(todayIso) {
  const [y, m, d] = todayIso.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  const dow = dt.getUTCDay(); // 0=Sun, 1=Mon, ...
  const daysUntilMon = dow === 0 ? 1 : 8 - dow;
  dt.setUTCDate(dt.getUTCDate() + daysUntilMon);
  return dt.toISOString().slice(0, 10);
}

export function safeHttpUrl(raw) {
  if (!raw || typeof raw !== "string") return null;
  try {
    const u = new URL(raw);
    return u.protocol === "https:" || u.protocol === "http:" ? u.href : null;
  } catch {
    return null;
  }
}

const TAP_KEG_URL_RE = /\b(tapvat|biervat|partyvat|partytap|vaatje|vaatjes|fust|keykeg|perfect[-_ ]?draft|blade|mini[-_ ]?keg|lager[-_ ]?kegs|beer[-_ ]?kegs?|torp|draught[-_ ]?master)\b/i;

export function isTapKegPack(pk) {
  if (!pk) return false;
  const url = String(pk.url || pk.ah_url || "");
  if (TAP_KEG_URL_RE.test(url)) return true;
  const pc = Number(pk.pack_count || 1);
  const uml = Number(pk.unit_ml || 0);
  if (pc === 1 && uml >= 4000) return true;
  return false;
}

export function samePackSize(a, b) {
  if (!a || !b) return false;
  const pcA = Number(a.pack_count || 1);
  const pcB = Number(b.pack_count || 1);
  if (pcA !== pcB) return false;
  if (a.unit_ml && b.unit_ml) return Number(a.unit_ml) === Number(b.unit_ml);
  return Math.abs(Number(a.volume_l || 0) - Number(b.volume_l || 0)) <= 0.015;
}

function detectLoyaltyLabel(discountDesc) {
  const dd = String(discountDesc || "");
  if (/clubcard/i.test(dd)) return "Clubcard";
  if (/nectar/i.test(dd)) return "Nectar";
  if (/lidl\s+plus/i.test(dd)) return "Lidl Plus";
  return null;
}

export function resolvePackPricing(pk, abv, todayIso = getAmsterdamToday(), { bonusMode = "current" } = {}) {
  const reg = pk.regular_price_eur ?? (pk.price_was_eur || pk.price_eur);
  const curStart = pk.bonus_start_date || null;
  const curEnd = pk.bonus_end_date || null;
  const curInverted = Boolean(curStart && curEnd && curEnd < curStart);
  const curNotStarted = !curInverted && Boolean(curStart && curStart > todayIso);
  const curExpired = !curInverted && Boolean(curEnd && curEnd < todayIso);

  let eur = pk.price_eur;
  let was = pk.price_was_eur;
  let isBonus = Boolean(pk.is_bonus);
  let cardPriceEur = pk.card_price_eur ?? null;
  let cardLabel = pk.card_label || null;
  let multibuy = pk.multibuy || null;
  let upcoming = pk.upcoming_bonus || null;
  let isNextWeekPreview = false;

  // Follow Wine: UK loyalty card prices (Clubcard / Nectar / Lidl Plus) stay a note underneath shelf price
  if (cardPriceEur == null) {
    const inferredCard = detectLoyaltyLabel(pk.discount_desc);
    if (inferredCard && eur < reg - 0.001) {
      cardPriceEur = eur;
      cardLabel = inferredCard;
      eur = reg;
      was = null;
      isBonus = false;
    }
  }

  if ((curNotStarted || curExpired) && isBonus) {
    eur = reg;
    was = null;
    isBonus = false;
  }

  // Drop malformed inverted upcoming promos (e.g. start_date > end_date)
  if (upcoming && upcoming.start_date && upcoming.end_date && upcoming.end_date < upcoming.start_date) {
    upcoming = null;
  }

  if (upcoming && upcoming.price_eur) {
    const upStart = upcoming.start_date || null;
    const upEnd = upcoming.end_date || null;
    const upStarted = Boolean(upStart && upStart <= todayIso);
    const upExpired = Boolean(upEnd && upEnd < todayIso);
    if (upStarted && !upExpired && (upcoming.min_qty || 1) <= 1) {
      eur = upcoming.price_eur;
      was = reg > eur ? reg : null;
      isBonus = Boolean(was);
      upcoming = null;
    } else if (upExpired) {
      upcoming = null;
    }
  }

  if (bonusMode === "next_week") {
    const nextMonday = getNextWeekMonday(todayIso);
    if (
      upcoming &&
      upcoming.start_date &&
      upcoming.start_date > todayIso &&
      (upcoming.min_qty || 1) <= 1 &&
      upcoming.price_eur < reg - 0.001
    ) {
      eur = upcoming.price_eur;
      was = reg;
      isBonus = false;
      isNextWeekPreview = true;
      multibuy = null;
    } else if (!(isBonus && curEnd && curEnd >= nextMonday)) {
      eur = reg;
      was = null;
      isBonus = false;
      multibuy = null;
    }
  }

  const vol = pk.volume_l || 0;
  const units = vol > 0 && abv != null && abv > 0.55 ? vol * abv : 0;
  const toPpl = (v) => (v != null && vol > 0 ? +(v / vol).toFixed(2) : null);
  const toPpu = (v) => (v != null && units > 0 ? +(v / units).toFixed(3) : null);

  return {
    ...pk,
    store: pk.store || "ah",
    url: safeHttpUrl(pk.url || pk.ah_url),
    price_eur: eur,
    regular_price_eur: reg,
    price_was_eur: was,
    card_price_eur: cardPriceEur,
    card_label: cardLabel,
    is_bonus: isBonus,
    is_next_week_preview: isNextWeekPreview,
    is_next_week_offer: isNextWeekPreview,
    multibuy,
    upcoming_bonus: upcoming,
    eur_per_litre: toPpl(eur),
    eur_per_unit: toPpu(eur),
    was_per_litre: toPpl(was),
    was_per_unit: toPpu(was),
    card_per_litre: toPpl(cardPriceEur),
    card_per_unit: toPpu(cardPriceEur),
    upcoming_per_litre: upcoming ? toPpl(upcoming.price_eur) : null,
    upcoming_per_unit: upcoming ? toPpu(upcoming.price_eur) : null,
  };
}

export function formatReviews(n) {
  if (n == null) return "";
  if (n >= 1000000) return `${(n / 1000000).toFixed(1)}M reviews`;
  if (n >= 10000) return `${Math.round(n / 1000)}k reviews`;
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k reviews`;
  return `${n} reviews`;
}

export function formatReviewsShort(n) {
  if (n == null) return "";
  if (n >= 1000000) return `${(n / 1000000).toFixed(1)}M`;
  if (n >= 10000) return `${Math.round(n / 1000)}k`;
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return `${n}`;
}

export function formatShortWeekday(isoDate) {
  if (!isoDate) return "";
  const d = new Date(`${isoDate}T12:00:00Z`);
  if (Number.isNaN(d.getTime())) return isoDate;
  return d.toLocaleDateString("en-GB", { weekday: "short" });
}

export function getTabMeta(id) {
  return BEER_TABS.find((t) => t.id === id) || BEER_TABS[0];
}

export function matchesBeerCountry(b, selectedCountries) {
  if (!selectedCountries || selectedCountries.size === 0) return true;
  return Boolean(b.country && selectedCountries.has(b.country));
}

export function computeViewModel(allBeers, state) {
  const country = state.country || "nl";
  const countryStores = getStoresForCountry(country);
  const activeTabs = state.tabs;
  const primaryTab = getPrimaryTab(activeTabs);
  const canUsePpu = !activeTabs.has("na");
  const ax = canUsePpu ? state.axis : "ppl";
  const meta = getAxisMeta(ax, country);
  const todayNl = getAmsterdamToday(country);
  const activeStores = state.stores;
  const selectedCountries = state.selectedCountries || new Set();
  const bonusMode = country === "gb" ? "current" : state.bonusMode || "current";

  const availableStoresSet = new Set();
  for (const b of allBeers) {
    for (const pk of b.packs || []) {
      if (isTapKegPack(pk)) continue;
      availableStoresSet.add(pk.store || "ah");
    }
  }
  const availableStores = countryStores.filter((s) => availableStoresSet.has(s.id));

  const tabCounts = { beer: 0, cider_radler: 0, na: 0 };
  const storeCounts = {};
  for (const s of countryStores) storeCounts[s.id] = 0;

  let nextWeekCount = 0;
  let nextWeekStart = null;
  let totalAllShopsInTabs = 0;

  for (const b of allBeers) {
    const validPacks = (b.packs || []).filter((pk) => !isTapKegPack(pk));
    if (!validPacks.length) continue;
    const storesInBeer = new Set(validPacks.map((pk) => pk.store || "ah"));
    const matchesStore = [...storesInBeer].some((st) => activeStores.has(st));
    const matchesOrigin = matchesBeerCountry(b, selectedCountries);
    if (matchesStore && matchesOrigin && tabCounts[b.tab] !== undefined) tabCounts[b.tab] += 1;
    if (activeTabs.has(b.tab)) {
      const styleOk = state.selectedStyles.has(styleKey(b.tab, b.style_group));
      if (styleOk && matchesOrigin) {
        totalAllShopsInTabs += 1;
        for (const st of storesInBeer) {
          if (storeCounts[st] !== undefined) storeCounts[st] += 1;
        }
      }
      if (matchesStore && styleOk && matchesOrigin) {
        for (const pk of validPacks) {
          if (!activeStores.has(pk.store || "ah")) continue;
          const up = pk.upcoming_bonus;
          if (
            up &&
            up.start_date &&
            up.start_date > todayNl &&
            !(up.end_date && up.end_date < up.start_date) &&
            up.price_eur
          ) {
            nextWeekCount += 1;
            if (!nextWeekStart || up.start_date < nextWeekStart) nextWeekStart = up.start_date;
            break;
          }
        }
      }
    }
  }

  const tabPool = allBeers.filter(
    (b) =>
      activeTabs.has(b.tab) &&
      (b.packs || []).some((pk) => !isTapKegPack(pk) && activeStores.has(pk.store || "ah"))
  );

  // Faceted style counts: scoped by active tabs + shops + selected countries
  const styleCounts = {};
  for (const t of BEER_TABS) {
    if (!activeTabs.has(t.id)) continue;
    for (const def of STYLE_DEFS[t.id] || []) {
      styleCounts[styleKey(t.id, def.id)] = 0;
    }
  }
  for (const b of tabPool) {
    if (!matchesBeerCountry(b, selectedCountries)) continue;
    const k = styleKey(b.tab, b.style_group);
    if (styleCounts[k] !== undefined) styleCounts[k] += 1;
  }

  // Faceted country counts: scoped by active tabs + shops + selected styles (excluding country itself)
  const countryCounts = {};
  for (const b of tabPool) {
    if (!state.selectedStyles.has(styleKey(b.tab, b.style_group))) continue;
    if (b.country) countryCounts[b.country] = (countryCounts[b.country] || 0) + 1;
  }
  for (const c of selectedCountries) {
    if (countryCounts[c] === undefined) countryCounts[c] = 0;
  }
  const countryOptions = Object.entries(countryCounts)
    .map(([value, count]) => ({ value, count }))
    .sort((a, b) => b.count - a.count || a.value.localeCompare(b.value));

  const metricKey = ax === "ppu" ? "eur_per_unit" : "eur_per_litre";
  const wasMetricKey = ax === "ppu" ? "was_per_unit" : "was_per_litre";
  const savedBeers = state.savedBeers || null;
  const universeRaw = [];
  const savedExtraRaw = [];

  for (const b of tabPool) {
    if (!state.selectedStyles.has(styleKey(b.tab, b.style_group))) continue;
    if (!matchesBeerCountry(b, selectedCountries)) continue;
    const resolvedPacks = (b.packs || [])
      .filter((pk) => !isTapKegPack(pk) && activeStores.has(pk.store || "ah"))
      .map((pk) => resolvePackPricing(pk, b.abv, todayNl, { bonusMode }))
      .filter((pk) => pk[metricKey] != null && pk[metricKey] > 0);
    if (!resolvedPacks.length) continue;

    resolvedPacks.sort((a, c) => a[metricKey] - c[metricKey] || a.price_eur - c.price_eur);
    const bp = resolvedPacks[0];
    const bpKey = getPackListingKey(bp);

    // Compare matching pack sizes only across other selected stores (no +N cap, identical to Wine)
    const otherByStore = new Map();
    for (const pk of resolvedPacks) {
      if (pk.store === bp.store) continue;
      if (!samePackSize(pk, bp)) continue;
      const val = pk[metricKey];
      if (val == null || val <= 0) continue;
      const prev = otherByStore.get(pk.store);
      if (!prev || val < prev.price_eur) {
        otherByStore.set(pk.store, {
          store: pk.store,
          price_eur: val,
          checkout_price_eur: pk.price_eur,
        });
      }
    }
    const otherStores = [...otherByStore.values()].sort((a, c) => a.price_eur - c.price_eur);
    const storeSet = new Set(resolvedPacks.map((pk) => pk.store));
    const styleInfo = getStyleMeta(b.tab, b.style_group);
    universeRaw.push({
      b,
      bp,
      listingKey: bpKey,
      resolvedPacks,
      otherStores,
      storeCount: storeSet.size,
      x: bp[metricKey],
      xWas: bp[wasMetricKey],
      y: b.rating,
      styleInfo,
      isSavedExtra: false,
    });

    // Plot each non-representative saved pack as its own chart heart at its own price
    if (savedBeers && savedBeers.size > 0) {
      for (const pk of resolvedPacks) {
        const pkKey = getPackListingKey(pk);
        if (!pkKey || pkKey === bpKey) continue;
        if (!isPackSaved(pk, savedBeers, allBeers)) continue;
        savedExtraRaw.push({
          b,
          bp: pk,
          listingKey: pkKey,
          resolvedPacks,
          otherStores: [],
          storeCount: storeSet.size,
          x: pk[metricKey],
          xWas: pk[wasMetricKey],
          y: b.rating,
          styleInfo,
          isSavedExtra: true,
        });
      }
    }
  }

  universeRaw.sort(
    (a, c) => a.x - c.x || c.y - a.y || (c.b.ratings_count || 0) - (a.b.ratings_count || 0)
  );

  // Pure Pareto frontier (no invented dominance cut)
  const frontier = [];
  let maxR = -Infinity;
  for (const pt of universeRaw) {
    if (pt.y > maxR) {
      frontier.push(pt);
      maxR = pt.y;
    }
  }
  const frontierAt = (x) => {
    let best = 0;
    for (const f of frontier) {
      if (f.x <= x) best = f.y;
      else break;
    }
    return best;
  };

  const maxX = universeRaw.length ? Math.max(...universeRaw.map((p) => p.x)) : meta.maxDomCap;
  const maxDom = Math.min(meta.maxDomCap, Math.max(meta.defaultMax * 1.15, Math.ceil(maxX * 1.08)));
  const minDom = meta.minDom;

  const isUnboundedMax = state.maxPrice >= maxDom - 0.1 || state.maxPrice >= 90;
  const stackKeyCount = new Map();
  const points = universeRaw.map((pt) => {
    const top = frontierAt(pt.x);
    const gap = +Math.max(0, top - pt.y).toFixed(2);
    const inBand = top > 0 && gap <= BAND_EPS + 1e-9;
    const inPriceWindow =
      pt.x >= state.minPrice - 1e-9 && (isUnboundedMax || pt.x <= state.maxPrice + 1e-9);
    const inSelection = inBand && inPriceWindow;
    const sk = `${Math.round(pt.x * 10)}_${Math.round(pt.y * 20)}`;
    const stackIndex = stackKeyCount.get(sk) || 0;
    stackKeyCount.set(sk, stackIndex + 1);
    return {
      ...pt,
      top,
      frontierRating: top,
      gap,
      inBand,
      inPriceWindow,
      inSelection,
      stackIndex,
    };
  });

  const extraSavedPoints = savedExtraRaw.map((pt) => {
    const top = frontierAt(pt.x);
    const gap = +Math.max(0, top - pt.y).toFixed(2);
    return {
      ...pt,
      top,
      frontierRating: top,
      gap,
      inBand: false,
      inPriceWindow:
        pt.x >= state.minPrice - 1e-9 && (isUnboundedMax || pt.x <= state.maxPrice + 1e-9),
      inSelection: false,
      stackIndex: 0,
    };
  });

  const chartUniverse = extraSavedPoints.length ? [...points, ...extraSavedPoints] : points;

  const tableRows = points.filter((p) => p.inSelection);
  if (state.sortBy === "price") {
    tableRows.sort((a, c) => a.x - c.x || c.y - a.y);
  } else {
    tableRows.sort(
      (a, c) => c.y - a.y || a.x - c.x || (c.b.ratings_count || 0) - (a.b.ratings_count || 0)
    );
  }

  let dominatedBy = null;
  if (!tableRows.length && frontier.length) {
    const maxBudget = isUnboundedMax ? maxDom : state.maxPrice;
    const cheaper = frontier.filter((f) => f.x < state.minPrice);
    if (cheaper.length) dominatedBy = cheaper[cheaper.length - 1];
    else {
      const belowMax = frontier.filter((f) => f.x <= maxBudget);
      if (belowMax.length) dominatedBy = belowMax[belowMax.length - 1];
    }
  }

  const storeSelectionCounts = {};
  const storeBestInWindow = new Map();
  for (const p of tableRows) {
    const sid = p.bp.store;
    storeSelectionCounts[sid] = (storeSelectionCounts[sid] || 0) + 1;
    const prev = storeBestInWindow.get(sid);
    if (!prev || p.y > prev.y || (p.y === prev.y && p.x < prev.x)) {
      storeBestInWindow.set(sid, p);
    }
  }

  const maxRatingSeen = points.length ? Math.max(...points.map((p) => p.y)) : 4.1;
  const onlyNa = state.tabs && state.tabs.size === 1 && state.tabs.has("na");
  const axisMinRating = onlyNa ? 2.2 : 2.6;
  const axisMaxRating = Math.max(4.2, Math.ceil((maxRatingSeen + 0.08) * 10) / 10);
  const axisMinClamped = points.some((p) => p.y < axisMinRating);
  const axisClamped = maxX > maxDom;

  const bandPoints = points.filter((p) => p.inBand);
  const inBandKeys = new Set(bandPoints.map((p) => p.listingKey));
  const listedKeys = new Set(tableRows.map((p) => p.listingKey));

  return {
    country,
    countryStores,
    currency: meta.symbol,
    symbol: meta.symbol,
    ax,
    canUsePpu,
    primaryTab,
    meta,
    bonusMode,
    todayNl,
    minDom,
    maxDom,
    axisMinPrice: minDom,
    axisMaxPrice: maxDom,
    maxUniversePrice: maxDom,
    axisClamped,
    axisMinRating,
    axisMinClamped,
    axisMaxRating,
    bandEps: BAND_EPS,
    availableStores,
    totalAllShopsInTabs,
    tabCounts,
    storeCounts,
    styleCounts,
    countryCounts,
    countryOptions,
    nextWeekCount,
    nextWeekStart,
    universe: chartUniverse,
    bandPoints,
    inBandKeys,
    listedKeys,
    points,
    frontier,
    tableRows,
    dominatedBy,
    storeSelectionCounts,
    storeBestInWindow,
  };
}

export function findBetterAlternative(targetPt, vm) {
  const candidates = vm.points.filter(
    (p) => p.inBand && p.b.bid !== targetPt.b.bid && p.x <= targetPt.x * 1.05 && p.y > targetPt.y
  );
  if (!candidates.length) return null;
  candidates.sort((a, c) => c.y - a.y || a.x - c.x);
  return candidates[0];
}

export function searchAllBeers(
  allBeers,
  query,
  activeStores = null,
  todayNl = getAmsterdamToday(),
  bonusMode = "current"
) {
  const q = query.trim().toLowerCase();
  if (q.length < 2) return [];
  const terms = q.split(/\s+/).filter(Boolean);
  const scored = [];
  for (const b of allBeers) {
    const validPacks = (b.packs || []).filter((pk) => !isTapKegPack(pk));
    if (!validPacks.length) continue;
    const styleLabel = getStyleMeta(b.tab, b.style_group).label;
    const hay = `${b.display_name} ${b.brewery} ${b.country || ""} ${b.style} ${styleLabel}`.toLowerCase();
    if (!terms.every((t) => hay.includes(t))) continue;
    const inActive = activeStores
      ? validPacks.some((pk) => activeStores.has(pk.store || "ah"))
      : true;
    let score = (inActive ? 1000 : 0) + (b.ratings_count || 0) / 10000;
    if (b.display_name.toLowerCase().startsWith(q)) score += 100;
    const resolvedPacks = validPacks
      .map((pk) => resolvePackPricing(pk, b.abv, todayNl, { bonusMode }))
      .filter((pk) => pk.eur_per_litre != null && pk.eur_per_litre > 0);
    const activePacks = activeStores
      ? resolvedPacks.filter((pk) => activeStores.has(pk.store))
      : resolvedPacks;
    const pool = activePacks.length ? activePacks : resolvedPacks;
    pool.sort((a, c) => a.eur_per_litre - c.eur_per_litre || a.price_eur - c.price_eur);
    scored.push({ b, score, bp: pool[0] || null, inActive });
  }
  scored.sort((a, c) => c.score - a.score);
  return scored.slice(0, 8);
}
