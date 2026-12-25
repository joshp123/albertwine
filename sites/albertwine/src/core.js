/**
 * Pure domain core for Albert Wine (zero DOM dependencies, zero raw colours).
 *
 * Single source of truth for:
 * - Eligibility & volume validation (375 ml to 1500 ml + 2-3 L box wines)
 * - Active & upcoming Bonus date resolution (enforcing bonus_end_date)
 * - Filter-BEFORE-grouping deduplication by Vivino wine ID + exact volume
 * - Top-picks Pareto value band (0.15★ below frontier, 3.5★ rating floor)
 * - Consistent top-picks band rule across All, Bonus (this week), and Bonus (next week)
 * - Clamped supermarket X-axis (€100 default, expanding on All / extra stores)
 * - Data-derived Y-axis rating bounds
 * - Accent-folded search
 */

import { foldSearchText } from "../shared/picker.js";
import { makeListingKey, makeListingUrlKey, resolveExactSavedListing } from "../shared/saved.js";

export const BAND_EPS = 0.15;
export const MIN_REVIEWS = 100;
export const MIN_TOP_PICK_RATING = 3.5;
export const MIN_CHART_Y_RATING = 2.8;
export const LOG_MIN_PRICE = 2.5;
export const SUPERMARKET_AXIS_CAP = 100;
export const ALL_STORES_AXIS_CAP = 500;

export const STORE_GROUPS = [
  { id: "supermarket", label: "Supermarkets" },
  { id: "wholesale", label: "Wholesale" },
  { id: "specialist", label: "Specialists" },
];

export const STORES = [
  // Supermarkets (default ON)
  { id: "ah", group: "supermarket", shortLabel: "AH", label: "Albert Heijn", buyLabel: "AH ↗", priority: 1 },
  { id: "gall", group: "supermarket", shortLabel: "Gall", label: "Gall & Gall", buyLabel: "Gall ↗", priority: 2 },
  { id: "jumbo", group: "supermarket", shortLabel: "Jumbo", label: "Jumbo", buyLabel: "Jumbo ↗", priority: 3 },
  { id: "picnic", group: "supermarket", shortLabel: "Picnic", label: "Picnic", buyLabel: "Picnic app ↗", priority: 4 },
  { id: "plus", group: "supermarket", shortLabel: "PLUS", label: "PLUS", buyLabel: "PLUS ↗", priority: 5 },
  { id: "dirk", group: "supermarket", shortLabel: "Dirk", label: "Dirk", buyLabel: "Dirk ↗", priority: 6 },
  { id: "hoogvliet", group: "supermarket", shortLabel: "Hoogvliet", label: "Hoogvliet", buyLabel: "Hoogvliet ↗", priority: 7 },
  { id: "dekamarkt", group: "supermarket", shortLabel: "DekaMarkt", label: "DekaMarkt", buyLabel: "DekaMarkt ↗", priority: 8 },
  { id: "vomar", group: "supermarket", shortLabel: "Vomar", label: "Vomar", buyLabel: "Vomar ↗", priority: 9 },
  { id: "aldi", group: "supermarket", shortLabel: "Aldi", label: "Aldi", buyLabel: "Aldi ↗", priority: 10 },
  { id: "lidl", group: "supermarket", shortLabel: "Lidl", label: "Lidl", buyLabel: "Lidl ↗", priority: 11 },
  { id: "hema", group: "supermarket", shortLabel: "HEMA", label: "HEMA", buyLabel: "HEMA ↗", priority: 12 },
  // Wholesale (opt-in)
  { id: "hanos", group: "wholesale", shortLabel: "HANOS", label: "HANOS", buyLabel: "HANOS ↗", priority: 13 },
  { id: "makro", group: "wholesale", shortLabel: "Makro", label: "Makro", buyLabel: "Makro ↗", priority: 14 },
  // Specialists (opt-in)
  { id: "valkwijn", group: "specialist", shortLabel: "Valk Wijn", label: "Valk Wijn", buyLabel: "Valk Wijn ↗", priority: 15 },
  { id: "colaris", group: "specialist", shortLabel: "Colaris", label: "Colaris", buyLabel: "Colaris ↗", priority: 16 },
  { id: "okhuysen", group: "specialist", shortLabel: "Okhuysen", label: "Okhuysen", buyLabel: "Okhuysen ↗", priority: 17 },
  { id: "mitra", group: "specialist", shortLabel: "Mitra", label: "Mitra", buyLabel: "Mitra ↗", priority: 18 },
  { id: "dirckiii", group: "specialist", shortLabel: "DirckIII", label: "DirckIII", buyLabel: "DirckIII ↗", priority: 19 },
  { id: "wijnbeurs", group: "specialist", shortLabel: "Wijnbeurs", label: "Wijnbeurs", buyLabel: "Wijnbeurs ↗", priority: 20 },
  { id: "wijnvoordeel", group: "specialist", shortLabel: "Wijnvoordeel", label: "Wijnvoordeel", buyLabel: "Wijnvoordeel ↗", priority: 21 },
  { id: "bovino", group: "specialist", shortLabel: "Bovino", label: "Bovino", buyLabel: "Bovino ↗", priority: 22 },
];

export const STORE_MAP = Object.fromEntries(STORES.map((s) => [s.id, s]));
export const ALL_STORE_IDS = STORES.map((s) => s.id);

export const WINE_TYPES = [
  { id: "red", label: "Red", plural: "reds", dotClass: "tab-dot-red" },
  { id: "white", label: "White", plural: "whites", dotClass: "tab-dot-white" },
  { id: "rose", label: "Rosé", plural: "rosés", dotClass: "tab-dot-rose" },
  { id: "sparkling", label: "Sparkling", plural: "sparkling wines", dotClass: "tab-dot-sparkling" },
];

// Plain numeric presets only (zero occasion labels)
export const PRICE_PRESETS = [
  { id: "under8", label: "Under €8", min: null, max: 8 },
  { id: "8to15", label: "€8–€15", min: 8, max: 15 },
  { id: "15to30", label: "€15–€30", min: 15, max: 30 },
  { id: "all", label: "All", min: null, max: null },
];

// `id` is the style_id the exporter writes.
export const STYLE_FILTERS = {
  red: [
    {
      id: "all",
      label: "All reds",
      description: "All red wines.",
    },
    {
      id: "smooth",
      label: "Smooth & easy",
      description: "Dry red wine with low bitterness and soft tannins (Merlot, Malbec, Carménère).",
    },
    {
      id: "bold",
      label: "Bold & dry",
      description: "Dry, heavier red wine with firm grip for rich food (Cabernet, Bordeaux).",
    },
    {
      id: "sweet",
      label: "Rich & fruity",
      description: "Sweeter, fruit-forward red wine with little bitterness (Primitivo, Appassimento).",
    },
  ],
  white: [
    {
      id: "all",
      label: "All whites",
      description: "All white wines.",
    },
    {
      id: "crisp",
      label: "Crisp & dry",
      description: "Dry, light white wine with fresh acidity (Pinot Grigio, Sauvignon Blanc).",
    },
    {
      id: "rich",
      label: "Full & rich",
      description: "Dry, fuller white wine, often oak-aged (oaked Chardonnay, Chenin Blanc).",
    },
    {
      id: "sweet",
      label: "Off-dry & sweet",
      description: "Sweeter white wine with stronger fruit taste (Viognier, sweeter Riesling).",
    },
  ],
  rose: [
    {
      id: "all",
      label: "All rosés",
      description: "All rosé wines.",
    },
    {
      id: "dry",
      label: "Dry",
      description: "Light, dry rosé with no sweetness.",
    },
    {
      id: "sweet",
      label: "Sweet",
      description: "Sweeter rosé with berry fruit.",
    },
  ],
  sparkling: [
    {
      id: "all",
      label: "All sparkling",
      description: "All sparkling wines.",
    },
    {
      id: "dry",
      label: "Dry",
      description: "Dry sparkling wine (Cava, Crémant, Prosecco Brut, Champagne).",
    },
    {
      id: "sweet",
      label: "Sweet",
      description: "Sweet sparkling wine (Moscato d'Asti).",
    },
  ],
};

export function matchesStyle(w, styleId) {
  return styleId === "all" || w.style_id === styleId;
}

/** A half bottle to a magnum, or a box wine. The exporter counts wines by the same rule. */
export function isValidVolume(w) {
  return (w.volume_ml >= 375 && w.volume_ml <= 1500) || w.is_box;
}

export function formatVolume(ml, isBox = false) {
  if (ml < 1000) return `${Math.round(ml)} ml`;
  return `${Number((ml / 1000).toFixed(2))} L${isBox ? " box" : ""}`;
}

export function isChartEligible(w) {
  return isValidVolume(w) && w.ratings_count >= MIN_REVIEWS && w.price_eur > 0;
}

export function getBottleStyle(w) {
  const def = STYLE_FILTERS[w.wine_type]?.find((d) => d.id === w.style_id);
  return { label: w.style_label || "—", description: w.taste_note || def?.description || null };
}

export function makeRegionKey(country, region) {
  const c = String(country || "").trim();
  const r = String(region || "").trim();
  if (!c || !r || c.toLowerCase() === r.toLowerCase()) return null;
  return `${c}::${r}`;
}

export function parseRegionKey(key) {
  const str = String(key || "");
  const idx = str.indexOf("::");
  if (idx <= 0) return null;
  const country = str.slice(0, idx).trim();
  const region = str.slice(idx + 2).trim();
  if (!country || !region) return null;
  return { country, region };
}

export function matchesWineLocation(w, selectedCountries, selectedRegions) {
  const hasCountries = Boolean(selectedCountries && selectedCountries.size > 0);
  const hasRegions = Boolean(selectedRegions && selectedRegions.size > 0);
  if (!hasCountries && !hasRegions) return true;
  if (hasCountries && w.country && selectedCountries.has(w.country)) return true;
  if (hasRegions && w.country && w.region) {
    const rk = makeRegionKey(w.country, w.region);
    if (rk && selectedRegions.has(rk)) return true;
  }
  return false;
}

export function matchesWineGrape(w, selectedGrapes) {
  if (!selectedGrapes || selectedGrapes.size === 0) return true;
  return selectedGrapes.has(w.main_grape);
}

export function getOriginParts(w) {
  const loc = [w.region, w.country].filter(Boolean);
  const uniqueLoc = loc.filter((v, i) => i === 0 || v !== loc[i - 1]);
  const grape = w.main_grape || w.grapes?.[0] || "";
  return {
    location: uniqueLoc.join(", "),
    grape,
  };
}

export function getStoreMeta(storeId) {
  return STORE_MAP[storeId];
}

/** The shop as shown: some have a branch with its own prices. */
export function getDisplayStoreMeta(w) {
  const shop = getStoreMeta(w.store);
  if (!w.price_branch) return shop;
  const label = `${shop.label} ${w.price_branch}`;
  return { ...shop, label, shortLabel: label };
}

export function canAddToAhBasket(w) {
  return Boolean(w.ah_sku) && !w.is_next_week_preview;
}

export function formatStore(w) {
  return getDisplayStoreMeta(w).label;
}

export function formatStoreShort(w) {
  return getDisplayStoreMeta(w).shortLabel;
}

export function getAmsterdamToday() {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Europe/Amsterdam",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
}

export function getNextWeekMonday(todayNl = getAmsterdamToday()) {
  const [y, m, d] = String(todayNl).split("-").map(Number);
  const dt = new Date(Date.UTC(y, (m || 1) - 1, d || 1));
  const dow = dt.getUTCDay(); // 0=Sun, 1=Mon ... 6=Sat
  const daysToMon = dow === 0 ? 1 : 8 - dow;
  dt.setUTCDate(dt.getUTCDate() + daysToMon);
  return dt.toISOString().slice(0, 10);
}

/**
 * What a listing costs on `todayNl`, or next week when `bonusMode` is "next_week".
 *
 * Offers are checked against their dates again here, because the page can be open after midnight,
 * before the morning's build. Prices are per 750 ml; the `checkout_` fields are what the bottle costs.
 */
export function resolveActivePricing(w, todayNl = getAmsterdamToday(), bonusMode = "current") {
  const regular = w.regular_price_eur;
  let end = w.bonus_end_date || null;
  let upcoming = w.upcoming_bonus || null;
  if (upcoming?.end_date && upcoming.end_date < todayNl) upcoming = null;

  let price_eur = regular;
  let price_was_eur = null;
  let card_price_eur = null;
  let is_online_only_offer = false;
  let is_next_week_preview = false;
  let multibuy_desc = null;
  let multibuy_effective_unit_eur = null;

  const startOffer = (price, onlineOnly) => {
    price_eur = price;
    price_was_eur = regular;
    is_online_only_offer = Boolean(onlineOnly);
  };
  const dropMultibuy = () => {
    multibuy_desc = null;
    multibuy_effective_unit_eur = null;
  };

  if (!end || end >= todayNl) {
    card_price_eur = w.card_price_eur ?? null;
    if (w.is_multibuy) {
      multibuy_desc = w.multibuy_desc;
      multibuy_effective_unit_eur = w.multibuy_effective_unit_eur ?? null;
      is_online_only_offer = Boolean(w.is_online_only_offer);
    }
    if (w.promo_price_eur != null) startOffer(w.promo_price_eur, w.is_online_only_offer);
  }

  // Next week's offer starts on Monday at midnight, some hours before the site is rebuilt.
  if (upcoming && upcoming.start_date <= todayNl) {
    if (price_was_eur == null && upcoming.price_eur < regular - 0.001) {
      startOffer(upcoming.price_eur, upcoming.online_only);
      end = upcoming.end_date;
    }
    upcoming = null;
  }

  if (bonusMode === "next_week") {
    const nextMonday = getNextWeekMonday(todayNl);
    if (upcoming && upcoming.price_eur < regular - 0.001) {
      startOffer(upcoming.price_eur, upcoming.online_only);
      dropMultibuy();
      is_next_week_preview = true;
    } else if (!end || end < nextMonday) {
      price_eur = regular;
      price_was_eur = null;
      is_online_only_offer = false;
      dropMultibuy();
    }
    if (end && end < nextMonday) card_price_eur = null;
  }

  const norm = (v) =>
    v == null ? null : w.is_standard_75cl ? v : Math.round(v * (750 / w.volume_ml) * 100) / 100;
  const is_box = w.volume_ml >= 2000 && w.volume_ml <= 3000 && regular <= 45;

  return {
    ...w,
    price_eur: norm(price_eur),
    checkout_price_eur: price_eur,
    regular_price_eur: norm(regular),
    price_was_eur: norm(price_was_eur),
    checkout_price_was_eur: price_was_eur,
    card_price_eur: norm(card_price_eur),
    checkout_card_price_eur: card_price_eur,
    is_non_standard_size: !w.is_standard_75cl,
    is_box,
    size_badge: w.is_standard_75cl ? "" : formatVolume(w.volume_ml, is_box),
    is_offer: price_was_eur != null && !is_next_week_preview,
    is_online_only_offer,
    is_multibuy: Boolean(multibuy_desc),
    multibuy_desc,
    multibuy_effective_unit_eur: norm(multibuy_effective_unit_eur),
    checkout_multibuy_effective_unit_eur: multibuy_effective_unit_eur,
    upcoming_bonus: upcoming && {
      ...upcoming,
      checkout_price_eur: upcoming.price_eur,
      price_eur: norm(upcoming.price_eur),
    },
    is_next_week_preview,
    buy_url: w.product_url || null,
  };
}

export function getListingKey(w) {
  if (!w) return null;
  return makeListingKey(w.store, w.sku);
}

export function getWineGroupKey(w) {
  if (!w.vivino_wine_id) return null;
  const volKey = w.is_standard_75cl ? 750 : w.volume_ml || "alt";
  return `${w.wine_type}:${w.vivino_wine_id}:${volKey}`;
}

export function getListingUrlKey(store, url) {
  return makeListingUrlKey(store, url);
}

export function getSavedTillPrice(w) {
  if (!w) return null;
  if (typeof w.checkout_price_eur === "number" && w.checkout_price_eur > 0) {
    return w.checkout_price_eur;
  }
  if (typeof w.price_eur === "number" && w.price_eur > 0) {
    return w.price_eur;
  }
  return null;
}

// Cached resolved listingId -> savedKey lookup so chart/table heart checks stay O(1)
let savedMatchMapRef = null;
let savedMatchCatVer = -1;
let savedMatchCatRef = null;
let savedMatchCache = null;

function getSavedMatchLookup(savedMap, catalog) {
  const wines = catalog?.wines || [];
  const version = catalog?.version ?? -1;
  if (
    savedMatchCache &&
    savedMatchMapRef === savedMap &&
    savedMatchCatVer === version &&
    savedMatchCatRef === wines
  ) {
    return savedMatchCache;
  }
  const listingToSavedKey = new Map();
  if (savedMap && savedMap.size > 0) {
    for (const [key, meta] of savedMap.entries()) {
      listingToSavedKey.set(key, key);
      const resolved = resolveExactSavedListing(key, meta, catalog);
      if (resolved) {
        const rlid = getListingKey(resolved);
        if (rlid && !listingToSavedKey.has(rlid)) {
          listingToSavedKey.set(rlid, key);
        }
      }
    }
  }
  savedMatchMapRef = savedMap;
  savedMatchCatVer = version;
  savedMatchCatRef = wines;
  savedMatchCache = listingToSavedKey;
  return savedMatchCache;
}

export function findSavedKeyForWine(w, savedMap, catalog = null) {
  if (!w || !savedMap || savedMap.size === 0) return null;
  const lid = getListingKey(w);
  if (lid && savedMap.has(lid)) return lid;
  if (catalog && lid) {
    const lookup = getSavedMatchLookup(savedMap, catalog);
    if (lookup.has(lid)) return lookup.get(lid);
  }
  return null;
}

export function isWineSaved(w, savedMap, catalog = null) {
  return Boolean(findSavedKeyForWine(w, savedMap, catalog));
}

/**
 * Shared "cheaper today" rule for the Saved drawer top group, header chip,
 * chart heart colour, and chart legend: true when the saved listing is either
 * on an active single-bottle promotion or priced below what was saved.
 */
export function isSavedWineCheaperNow(w, savedMap, catalog = null) {
  if (!w) return false;
  const currentTill = getSavedTillPrice(w);
  const wasTill = w.checkout_price_was_eur ?? w.price_was_eur ?? null;
  if (wasTill != null && currentTill != null && currentTill < wasTill - 0.001) {
    return true;
  }
  const key = findSavedKeyForWine(w, savedMap, catalog);
  if (!key) return false;
  const meta = savedMap.get(key);
  const savedPrice =
    typeof meta?.saved_price_eur === "number" && meta.saved_price_eur > 0
      ? meta.saved_price_eur
      : null;
  return savedPrice != null && currentTill != null && currentTill < savedPrice - 0.005;
}

export function computeSavedSummary(state, todayNl = getAmsterdamToday()) {
  const savedMap = state.savedWines;
  if (!savedMap || savedMap.size === 0) {
    return {
      items: [],
      totalCount: 0,
      cheaperNowCount: 0,
    };
  }

  const selectedStores = state.selectedStores || new Set();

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
    const raw = resolveExactSavedListing(key, meta, state.catalog);
    const wNow = raw ? resolveActivePricing(raw, todayNl, "current") : null;
    const wNext = raw ? resolveActivePricing(raw, todayNl, "next_week") : null;

    const inSelectedStores = Boolean(wNow && selectedStores.has(wNow.store));

    let dealKind = "missing";
    let pctOff = 0;
    let priceDrop = null;

    if (wNow && inSelectedStores) {
      const currentTill = wNow.checkout_price_eur;
      const savedPrice =
        typeof meta?.saved_price_eur === "number" && meta.saved_price_eur > 0
          ? meta.saved_price_eur
          : null;

      // 1. Real price drop: strictly this saved listing's till price below what was saved
      if (savedPrice != null && typeof currentTill === "number" && currentTill < savedPrice - 0.005) {
        const dropPct = Math.round((1 - currentTill / savedPrice) * 100);
        priceDrop = {
          fromPrice: savedPrice,
          pctOff: dropPct,
        };
      }

      // 2. Retailer promo state on this saved listing today (anchored to today, never next week)
      const hasBonusNow = Boolean(
        wNow.checkout_price_was_eur != null && currentTill < wNow.checkout_price_was_eur - 0.001
      );
      const hasNextWeekBonus = Boolean(
        wNext &&
          wNext.checkout_price_was_eur != null &&
          wNext.checkout_price_eur < wNext.checkout_price_was_eur - 0.001
      );
      const hasMultibuy = Boolean(wNow.is_multibuy && wNow.multibuy_desc);
      const hasCardDeal = Boolean(
        wNow.checkout_card_price_eur != null && wNow.checkout_card_price_eur < currentTill - 0.001
      );

      if (priceDrop || hasBonusNow) {
        dealKind = "cheaper_now";
        pctOff = priceDrop
          ? priceDrop.pctOff
          : Math.round((1 - currentTill / wNow.checkout_price_was_eur) * 100);
        cheaperNowCount += 1;
      } else if (hasNextWeekBonus) {
        dealKind = "bonus_next";
        pctOff = Math.round((1 - wNext.checkout_price_eur / wNext.checkout_price_was_eur) * 100);
      } else if (hasMultibuy) {
        dealKind = "multibuy";
      } else if (hasCardDeal) {
        dealKind = "card_only";
      } else {
        dealKind = "regular";
      }
    } else if (wNow) {
      dealKind = "other_shop";
    }

    items.push({
      key,
      meta,
      wine: wNow,
      inSelectedStores,
      dealKind,
      pctOff,
      priceDrop,
    });
  }

  items.sort((a, b) => {
    const rankDiff = (DEAL_RANK[a.dealKind] ?? 9) - (DEAL_RANK[b.dealKind] ?? 9);
    if (rankDiff !== 0) return rankDiff;
    if (a.dealKind === "cheaper_now" || a.dealKind === "bonus_next") {
      if (b.pctOff !== a.pctOff) return b.pctOff - a.pctOff;
    }
    const rDiff = (b.wine?.rating || 0) - (a.wine?.rating || 0);
    if (rDiff !== 0) return rDiff;
    return (a.wine?.checkout_price_eur || 999) - (b.wine?.checkout_price_eur || 999);
  });

  return {
    items,
    totalCount: items.length,
    cheaperNowCount,
  };
}

// Single-entry memoised cache for computeSavedSummary
let savedSumCacheKey = "";
let savedSumMapRef = null;
let savedSumValue = null;

export function getCachedSavedSummary(state, todayNl = getAmsterdamToday()) {
  const storesKey = [...(state.selectedStores || [])].sort().join(",");
  const cacheKey = `${state.catalog.version}|${todayNl}|${storesKey}`;
  if (savedSumValue && savedSumCacheKey === cacheKey && savedSumMapRef === state.savedWines) {
    return savedSumValue;
  }
  const value = computeSavedSummary(state, todayNl);
  savedSumCacheKey = cacheKey;
  savedSumMapRef = state.savedWines;
  savedSumValue = value;
  return value;
}

/** One row per wine and bottle size: the cheapest shop, with the others in `otherStores`. */
export function deduplicateByVivino(rows) {
  const byKey = new Map();
  const passthrough = [];

  for (const w of rows) {
    const key = getWineGroupKey(w);
    if (!key) {
      passthrough.push({ ...w, otherStores: [] });
      continue;
    }
    if (!byKey.has(key)) byKey.set(key, []);
    byKey.get(key).push(w);
  }

  const out = [...passthrough];
  for (const group of byKey.values()) {
    if (group.length === 1) {
      out.push({ ...group[0], otherStores: [] });
      continue;
    }
    // Step 1: one listing per shop, the cheapest, or the one on offer at the same price
    const perStore = new Map();
    for (const item of group) {
      const prev = perStore.get(item.store);
      const priceDiff = prev ? item.price_eur - prev.price_eur : -Infinity;
      if (priceDiff < -0.005 || (priceDiff <= 0.005 && item.is_offer && !prev.is_offer)) {
        perStore.set(item.store, item);
      }
    }

    // Step 2: Order distinct stores by cheapest single-bottle price, then active offer,
    // in-store before online-only, multibuy (best unit price), card deal, and store priority.
    const sorted = [...perStore.values()].sort((a, b) => {
      const pDiff = a.price_eur - b.price_eur;
      if (Math.abs(pDiff) > 0.005) return pDiff;
      const aOffer = a.is_offer || a.is_next_week_preview ? 1 : 0;
      const bOffer = b.is_offer || b.is_next_week_preview ? 1 : 0;
      if (bOffer !== aOffer) return bOffer - aOffer;
      const onlineDiff = (a.is_online_only_offer ? 1 : 0) - (b.is_online_only_offer ? 1 : 0);
      if (onlineDiff !== 0) return onlineDiff;
      const aMb = a.is_multibuy ? 1 : 0;
      const bMb = b.is_multibuy ? 1 : 0;
      if (bMb !== aMb) return bMb - aMb;
      if (aMb && bMb) {
        const aEff = a.multibuy_effective_unit_eur ?? a.price_eur;
        const bEff = b.multibuy_effective_unit_eur ?? b.price_eur;
        if (Math.abs(aEff - bEff) > 0.005) return aEff - bEff;
      }
      const aCard = a.card_price_eur != null ? 1 : 0;
      const bCard = b.card_price_eur != null ? 1 : 0;
      if (bCard !== aCard) return bCard - aCard;
      return getStoreMeta(a.store).priority - getStoreMeta(b.store).priority;
    });

    out.push({ ...sorted[0], otherStores: sorted.slice(1) });
  }
  return out;
}

// Single-entry memoized caches: the market by filters + data version + date, and the full view
// model by those plus price window, sort, and saved wines
let marketCacheKey = "";
let marketCacheValue = null;
let vmCacheKey = "";
let vmCacheValue = null;

function getMarketCacheKey(state, todayNl) {
  const storesKey = [...state.selectedStores].sort().join(",");
  const countriesKey = [...(state.selectedCountries || [])].sort().join(",");
  const regionsKey = [...(state.selectedRegions || [])].sort().join(",");
  const grapesKey = [...(state.selectedGrapes || [])].sort().join(",");
  return [
    state.catalog.version,
    todayNl,
    state.wineType,
    state.styleId,
    state.bonusMode,
    storesKey,
    countriesKey,
    regionsKey,
    grapesKey,
  ].join("|");
}

export function getViewModelCacheKey(state, todayNl = getAmsterdamToday()) {
  const savedKey =
    state.savedWines && state.savedWines.size > 0
      ? [...state.savedWines.keys()].sort().join(",")
      : "";
  return [
    getMarketCacheKey(state, todayNl),
    state.priceWindow.min ?? "null",
    state.priceWindow.max ?? "null",
    state.priceWindow.presetId,
    state.sortBy,
    savedKey,
  ].join("|");
}

export function getCachedViewModel(state, todayNl = getAmsterdamToday()) {
  const key = getViewModelCacheKey(state, todayNl);
  if (key === vmCacheKey && vmCacheValue) return vmCacheValue;
  const marketKey = getMarketCacheKey(state, todayNl);
  if (marketKey !== marketCacheKey || !marketCacheValue) {
    marketCacheValue = computeMarket(state, todayNl);
    marketCacheKey = marketKey;
  }
  const vm = computeViewModel(state, todayNl, marketCacheValue);
  vmCacheKey = key;
  vmCacheValue = vm;
  return vm;
}

function buildSortedFacetOptions(countsMap, selectedSet) {
  const seen = new Set(Object.keys(countsMap));
  if (selectedSet) {
    for (const v of selectedSet) {
      if (!seen.has(v)) {
        countsMap[v] = 0;
        seen.add(v);
      }
    }
  }
  return Object.entries(countsMap)
    .map(([value, count]) => ({ value, count }))
    .sort((a, b) => b.count - a.count || a.value.localeCompare(b.value));
}

/**
 * Everything the filters decide on their own: priced and deduplicated wines, facet counts, and
 * the frontier. Dragging the price handles or sorting reuses it.
 */
function computeMarket(state, todayNl) {
  const allWines = state.catalog.wines;
  const bonusMode = state.bonusMode;
  const selectedStores = state.selectedStores;
  const selectedCountries = state.selectedCountries || new Set();
  const selectedRegions = state.selectedRegions || new Set();
  const selectedGrapes = state.selectedGrapes || new Set();

  const resolvedAll = allWines.map((w) => resolveActivePricing(w, todayNl, bonusMode));

  const styleDefs = STYLE_FILTERS[state.wineType] || STYLE_FILTERS.red;
  const activeStyleDef = styleDefs.find((d) => d.id === state.styleId) || styleDefs[0];

  // Deduplicated counts per store for the active wine type + active flavour/country/region/grape filters
  const storeCounts = Object.fromEntries(ALL_STORE_IDS.map((id) => [id, 0]));
  const storeSeenKeys = Object.fromEntries(ALL_STORE_IDS.map((id) => [id, new Set()]));
  for (const w of resolvedAll) {
    if (!isChartEligible(w)) continue;
    if (w.wine_type !== state.wineType) continue;
    if (!matchesStyle(w, activeStyleDef.id)) continue;
    if (!matchesWineLocation(w, selectedCountries, selectedRegions)) continue;
    if (!matchesWineGrape(w, selectedGrapes)) continue;
    if (storeCounts[w.store] === undefined) continue;
    const dedupKey = getWineGroupKey(w) || String(w.sku);
    if (!storeSeenKeys[w.store].has(dedupKey)) {
      storeSeenKeys[w.store].add(dedupKey);
      storeCounts[w.store] += 1;
    }
  }

  const storeScoped = resolvedAll.filter((w) => isChartEligible(w) && selectedStores.has(w.store));
  const dedupedAllTypes = deduplicateByVivino(storeScoped);

  // Tab counts reflect selected shops + country/region + grape (not per-type flavour or price)
  const countsByType = { red: 0, white: 0, rose: 0, sparkling: 0 };
  for (const w of dedupedAllTypes) {
    if (
      !matchesWineLocation(w, selectedCountries, selectedRegions) ||
      !matchesWineGrape(w, selectedGrapes)
    ) {
      continue;
    }
    if (countsByType[w.wine_type] !== undefined) countsByType[w.wine_type] += 1;
  }

  const typePool = dedupedAllTypes.filter((w) => w.wine_type === state.wineType);

  // Faceted Flavour counts: scoped by type + shops + country/region + grape
  const stylePool = typePool.filter(
    (w) =>
      matchesWineLocation(w, selectedCountries, selectedRegions) &&
      matchesWineGrape(w, selectedGrapes)
  );
  const styleCounts = {};
  for (const def of styleDefs) {
    styleCounts[def.id] = stylePool.filter((w) => matchesStyle(w, def.id)).length;
  }

  // Faceted Country & Region counts: scoped by type + shops + flavour + grape (excluding location itself)
  const countryCounts = {};
  const regionCountsByCountry = {};
  for (const w of typePool) {
    if (!matchesStyle(w, activeStyleDef.id) || !matchesWineGrape(w, selectedGrapes)) continue;
    if (!w.country) continue;
    countryCounts[w.country] = (countryCounts[w.country] || 0) + 1;
    const rk = makeRegionKey(w.country, w.region);
    if (rk) {
      if (!regionCountsByCountry[w.country]) regionCountsByCountry[w.country] = {};
      regionCountsByCountry[w.country][w.region] =
        (regionCountsByCountry[w.country][w.region] || 0) + 1;
    }
  }
  const ensureCountries = new Set(selectedCountries);
  for (const rk of selectedRegions) {
    const parsed = parseRegionKey(rk);
    if (!parsed) continue;
    ensureCountries.add(parsed.country);
    if (!regionCountsByCountry[parsed.country]) regionCountsByCountry[parsed.country] = {};
    if (regionCountsByCountry[parsed.country][parsed.region] === undefined) {
      regionCountsByCountry[parsed.country][parsed.region] = 0;
    }
  }
  const countryOptions = buildSortedFacetOptions(countryCounts, ensureCountries).map((opt) => {
    const regMap = regionCountsByCountry[opt.value] || {};
    const regions = Object.entries(regMap)
      .map(([regName, count]) => ({
        value: regName,
        key: makeRegionKey(opt.value, regName),
        count,
      }))
      .sort((a, b) => b.count - a.count || a.value.localeCompare(b.value));
    return { ...opt, regions };
  });

  // Faceted Grape counts: scoped by type + shops + flavour + country/region (excluding grape itself)
  const grapeCounts = {};
  for (const w of typePool) {
    if (!matchesStyle(w, activeStyleDef.id) || !matchesWineLocation(w, selectedCountries, selectedRegions)) {
      continue;
    }
    const mg = w.main_grape;
    if (mg) grapeCounts[mg] = (grapeCounts[mg] || 0) + 1;
  }
  const grapeOptions = buildSortedFacetOptions(grapeCounts, selectedGrapes);

  // Single true market universe for the selected week (never lower the Pareto frontier)
  const universe = typePool
    .filter(
      (w) =>
        matchesStyle(w, activeStyleDef.id) &&
        matchesWineLocation(w, selectedCountries, selectedRegions) &&
        matchesWineGrape(w, selectedGrapes)
    )
    .sort(
      (a, b) =>
        a.price_eur - b.price_eur ||
        b.rating - a.rating ||
        (b.ratings_count || 0) - (a.ratings_count || 0)
    );

  // Compute Pareto frontier with >= 3.5★ rating floor
  const frontier = [];
  let maxR = -Infinity;
  for (const w of universe) {
    if (w.rating < MIN_TOP_PICK_RATING) continue;
    if (w.rating > maxR) {
      frontier.push(w);
      maxR = w.rating;
    }
  }

  const frontierAt = (p) => {
    let best = 0;
    for (const f of frontier) {
      if (f.price_eur <= p) best = f.rating;
      else break;
    }
    return best;
  };

  const rawNextWeek = storeScoped.filter(
    (w) =>
      w.wine_type === state.wineType &&
      matchesStyle(w, activeStyleDef.id) &&
      matchesWineLocation(w, selectedCountries, selectedRegions) &&
      matchesWineGrape(w, selectedGrapes) &&
      Boolean(
        w.upcoming_bonus &&
          w.regular_price_eur != null &&
          w.upcoming_bonus.price_eur < w.regular_price_eur - 0.001
      )
  );
  let nextWeekStartDate = null;
  for (const w of rawNextWeek) {
    const sd = w.upcoming_bonus?.start_date;
    if (sd && (!nextWeekStartDate || sd < nextWeekStartDate)) {
      nextWeekStartDate = sd;
    }
  }

  return {
    countsByType,
    storeCounts,
    nextWeekStartDate,
    styleDefs,
    styleCounts,
    activeStyleDef,
    countryOptions,
    grapeOptions,
    universe,
    frontier,
    frontierAt,
  };
}

export function computeViewModel(
  state,
  todayNl = getAmsterdamToday(),
  market = computeMarket(state, todayNl)
) {
  const { universe, frontier, frontierAt, activeStyleDef } = market;
  const { selectedStores, selectedCountries, selectedRegions, selectedGrapes, bonusMode } = state;
  const hasExtraStores = [...selectedStores].some((id) => getStoreMeta(id).group !== "supermarket");

  const trueMaxPrice = universe.length
    ? Math.max(40, Math.ceil(universe[universe.length - 1].price_eur * 1.08))
    : 50;

  // Clamp default supermarket X-axis to €100+, and expanded/all-stores X-axis to €500+
  // (unless the user explicitly sets a custom max above €500) so €27k collector outliers
  // don't stretch the log axis with empty space on the right.
  const expandAxis =
    hasExtraStores ||
    state.priceWindow.presetId === "all" ||
    (state.priceWindow.max != null && state.priceWindow.max > SUPERMARKET_AXIS_CAP);
  const axisCap = expandAxis
    ? state.priceWindow.max != null && state.priceWindow.max > ALL_STORES_AXIS_CAP
      ? trueMaxPrice
      : ALL_STORES_AXIS_CAP
    : SUPERMARKET_AXIS_CAP;
  const axisMaxPrice = Math.min(trueMaxPrice, axisCap);
  const axisClamped = trueMaxPrice > axisCap;

  // Derive Y-axis bounds from data, clamped at MIN_CHART_Y_RATING (2.8★) so rare <2.8★
  // outliers pin cleanly onto the bottom line instead of squashing the 3.4–4.6★ cloud.
  let minRatingData = 3.2;
  let maxRatingData = 4.4;
  for (const w of universe) {
    if (w.rating < minRatingData) minRatingData = w.rating;
    if (w.rating > maxRatingData) maxRatingData = w.rating;
  }
  const rawFloor = Math.floor((minRatingData - 0.1) * 5) / 5;
  const axisMinRating = Math.max(MIN_CHART_Y_RATING, Math.min(3.0, rawFloor));
  const axisMinClamped = minRatingData < MIN_CHART_Y_RATING;
  const axisMaxRating = Math.min(5.0, Math.ceil((maxRatingData + 0.05) * 5) / 5);

  const effMin = state.priceWindow.min == null ? LOG_MIN_PRICE : state.priceWindow.min;
  const effMax = state.priceWindow.max == null ? trueMaxPrice : state.priceWindow.max;
  const isUnboundedMin = state.priceWindow.min == null;
  const isUnboundedMax = state.priceWindow.max == null || effMax >= trueMaxPrice - 0.5;

  const points = universe.map((w) => {
    const top = frontierAt(w.price_eur);
    const gap = +(Math.max(0, top - w.rating)).toFixed(2);
    const inBand = w.rating >= MIN_TOP_PICK_RATING && top > 0 && gap <= BAND_EPS + 1e-9;

    // Budget classification uses the exact same 750 ml-normalized price plotted on the X-axis,
    // so no bottle plotted inside [min, max] is ever drawn as an "Outside budget" hollow ring.
    const inPriceWindow =
      (isUnboundedMin || w.price_eur >= effMin - 1e-9) &&
      (isUnboundedMax || w.price_eur <= effMax + 1e-9);

    return {
      ...w,
      frontierRating: top,
      gap,
      inBand,
      inPriceWindow,
      styleInfo: getBottleStyle(w),
    };
  });

  const sortBy = state.sortBy || "rating";
  const tableRows = points
    .filter((p) => p.inBand && p.inPriceWindow)
    .sort((a, b) => {
      if (sortBy === "price") {
        return (
          a.price_eur - b.price_eur ||
          b.rating - a.rating ||
          (b.ratings_count || 0) - (a.ratings_count || 0)
        );
      }
      return (
        b.rating - a.rating ||
        a.price_eur - b.price_eur ||
        (b.ratings_count || 0) - (a.ratings_count || 0)
      );
    });

  const bandPoints = points.filter((p) => p.inBand);
  const listedKeys = new Set(tableRows.map((r) => getListingKey(r)));
  const inBandKeys = new Set(bandPoints.map((r) => getListingKey(r)));
  const inBudgetTotal = points.filter((p) => p.inPriceWindow).length;
  const listedBonusCount = tableRows.filter(
    (r) => Boolean(r.price_was_eur || r.is_multibuy || r.is_next_week_preview)
  ).length;
  const lowerRatedCount = points.length - bandPoints.length;

  // Plot every chart-eligible saved listing at its own price even when deduplication
  // chose a different listing (e.g. AH €19.99 Faustino or Gall €319 Faustino 1970).
  const plottedPoints = [...points];
  if (state.savedWines && state.savedWines.size > 0) {
    const plottedKeys = new Set(points.map(getListingKey));
    for (const [key, meta] of state.savedWines.entries()) {
      const raw = resolveExactSavedListing(key, meta, state.catalog);
      if (!raw || !selectedStores.has(raw.store)) continue;
      const lid = getListingKey(raw);
      if (!lid || plottedKeys.has(lid)) continue;
      const resolved = resolveActivePricing(raw, todayNl, bonusMode);
      if (!isChartEligible(resolved) || resolved.wine_type !== state.wineType) continue;
      if (
        !matchesStyle(resolved, activeStyleDef.id) ||
        !matchesWineLocation(resolved, selectedCountries, selectedRegions) ||
        !matchesWineGrape(resolved, selectedGrapes)
      ) {
        continue;
      }
      plottedKeys.add(lid);
      const top = frontierAt(resolved.price_eur);
      const gap = +(Math.max(0, top - resolved.rating)).toFixed(2);
      const inBand = resolved.rating >= MIN_TOP_PICK_RATING && top > 0 && gap <= BAND_EPS + 1e-9;
      const inPriceWindow =
        (isUnboundedMin || resolved.price_eur >= effMin - 1e-9) &&
        (isUnboundedMax || resolved.price_eur <= effMax + 1e-9);
      plottedPoints.push({
        ...resolved,
        otherStores: [],
        frontierRating: top,
        gap,
        inBand,
        inPriceWindow,
        styleInfo: getBottleStyle(resolved),
      });
    }
  }

  let dominatedBy = null;
  if (!tableRows.length && frontier.length && !isUnboundedMin) {
    const cheaperWinners = frontier.filter((f) => f.price_eur < effMin - 1e-9);
    if (cheaperWinners.length) {
      dominatedBy = cheaperWinners[cheaperWinners.length - 1];
    }
  }

  return {
    ...market,
    universe: plottedPoints,
    bandPoints,
    listedKeys,
    inBandKeys,
    inBudgetTotal,
    listedBonusCount,
    lowerRatedCount,
    dominatedBy,
    tableRows,
    maxUniversePrice: trueMaxPrice,
    axisMinPrice: LOG_MIN_PRICE,
    axisMaxPrice,
    axisClamped,
    axisMinRating,
    axisMinClamped,
    axisMaxRating,
    minTopPickRating: MIN_TOP_PICK_RATING,
    effMin,
    effMax,
    isUnboundedMin,
    isUnboundedMax,
  };
}

export function findBetterAlternative(bottle, vm) {
  if (!bottle || !vm.bandPoints.length) return null;
  const bottleKey = getListingKey(bottle);
  const cheaperBetter = vm.bandPoints
    .filter(
      (b) =>
        getListingKey(b) !== bottleKey &&
        b.price_eur <= bottle.price_eur + 0.01 &&
        b.rating > bottle.rating
    )
    .sort((a, b) => b.rating - a.rating || a.price_eur - b.price_eur);
  if (cheaperBetter.length) return cheaperBetter[0];

  const cheaperSame = vm.bandPoints
    .filter(
      (b) =>
        getListingKey(b) !== bottleKey &&
        b.price_eur < bottle.price_eur &&
        b.rating >= bottle.rating
    )
    .sort((a, b) => a.price_eur - b.price_eur || b.rating - a.rating);
  return cheaperSame[0] || null;
}

/**
 * Accent-folded search across all loaded bottles.
 * Prioritizes currently selected stores without mutating store filters.
 */
export function searchAllWines(allWines, query, selectedStores = null) {
  const q = foldSearchText(query).trim();
  if (q.length < 2) return [];
  const terms = q.split(/\s+/).filter(Boolean);
  const scored = [];
  for (const w of allWines) {
    const hay = foldSearchText(
      `${w.title} ${w.vivino_name || ""} ${w.winery || ""} ${w.region || ""} ${w.country || ""} ${getStoreMeta(w.store).label} ${(w.grapes || []).join(" ")}`
    );
    if (!terms.every((t) => hay.includes(t))) continue;
    const titleHit = foldSearchText(w.title).includes(q) ? 3 : 0;
    const storeHit = selectedStores && selectedStores.has(w.store) ? 2 : 0;
    scored.push({ w, score: titleHit + storeHit, votes: w.ratings_count || 0 });
  }
  scored.sort(
    (a, b) =>
      b.score - a.score ||
      b.votes - a.votes ||
      (a.w.price_eur || 0) - (b.w.price_eur || 0) ||
      (b.w.ah_sku ? 1 : 0) - (a.w.ah_sku ? 1 : 0)
  );
  const deduped = [];
  const seen = new Set();
  for (const item of scored) {
    const w = item.w;
    const key = getListingKey(w);
    if (seen.has(key)) continue;
    seen.add(key);
    deduped.push(w);
    if (deduped.length >= 20) break;
  }
  return deduped;
}
