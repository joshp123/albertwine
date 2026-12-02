/**
 * Pure domain core for Albert Wine (zero DOM dependencies, zero raw colours).
 *
 * Single source of truth for:
 * - Eligibility & volume validation (375 ml to 1500 ml + 3 L box wines)
 * - Active & upcoming Bonus date resolution (enforcing bonus_end_date)
 * - Filter-BEFORE-grouping deduplication by Vivino wine ID + exact volume
 *   (preserving ah_sku across AH / Gall & Gall overlaps)
 * - Top-picks Pareto value band (0.15★ below frontier, 3.5★ rating floor)
 * - Consistent top-picks band rule across All, Bonus (this week), and Bonus (next week)
 * - Clamped supermarket X-axis (€100 default, expanding on All / extra stores)
 * - Data-derived Y-axis rating bounds
 * - Accent-folded search
 */

export const BAND_EPS = 0.15;
export const MIN_REVIEWS = 100;
export const MIN_TOP_PICK_RATING = 3.5;
export const MIN_CHART_Y_RATING = 2.8;
export const LOG_MIN_PRICE = 2.5;
export const SUPERMARKET_AXIS_CAP = 100;
export const ALL_STORES_AXIS_CAP = 500;

export const STORE_GROUPS = [
  { id: "supermarket", label: "Supermarkets", defaultOn: true },
  { id: "wholesale", label: "Wholesale", defaultOn: false },
  { id: "specialist", label: "Specialists", defaultOn: false },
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
  // Wholesale (opt-in)
  { id: "hanos", group: "wholesale", shortLabel: "HANOS", label: "HANOS", buyLabel: "HANOS ↗", priority: 12 },
  // Specialists (opt-in)
  { id: "valkwijn", group: "specialist", shortLabel: "Valk Wijn", label: "Valk Wijn", buyLabel: "Valk Wijn ↗", priority: 13 },
  { id: "colaris", group: "specialist", shortLabel: "Colaris", label: "Colaris", buyLabel: "Colaris ↗", priority: 14 },
  { id: "okhuysen", group: "specialist", shortLabel: "Okhuysen", label: "Okhuysen", buyLabel: "Okhuysen ↗", priority: 15 },
  { id: "mitra", group: "specialist", shortLabel: "Mitra", label: "Mitra", buyLabel: "Mitra ↗", priority: 16 },
  { id: "dirckiii", group: "specialist", shortLabel: "DirckIII", label: "DirckIII", buyLabel: "DirckIII ↗", priority: 17 },
  { id: "wijnbeurs", group: "specialist", shortLabel: "Wijnbeurs", label: "Wijnbeurs", buyLabel: "Wijnbeurs ↗", priority: 18 },
  { id: "wijnvoordeel", group: "specialist", shortLabel: "Wijnvoordeel", label: "Wijnvoordeel", buyLabel: "Wijnvoordeel ↗", priority: 19 },
  { id: "bovino", group: "specialist", shortLabel: "Bovino", label: "Bovino", buyLabel: "Bovino ↗", priority: 20 },
];

export const STORE_MAP = Object.fromEntries(STORES.map((s) => [s.id, s]));
export const ALL_STORE_IDS = STORES.map((s) => s.id);
export const DEFAULT_STORE_IDS = STORES.filter((s) => s.group === "supermarket").map((s) => s.id);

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

// Plain-English style labels accepted by Josh.
// Uses explicit `w.style_id` from frontier-model classification when present,
// falling back to Vivino taste scores only when `style_id` is absent.
function matchStyle(w, id, fallbackFn) {
  if (typeof w.style_id === "string" && w.style_id.length > 0) {
    return w.style_id === id;
  }
  return fallbackFn(w);
}

export const STYLE_FILTERS = {
  red: [
    {
      id: "all",
      label: "All reds",
      description: "All red wines.",
      match: () => true,
    },
    {
      id: "smooth",
      label: "Smooth & easy",
      description: "Dry red wine with low bitterness and soft tannins (Merlot, Malbec, Carménère).",
      match: (w) =>
        matchStyle(
          w,
          "smooth",
          (x) => x.taste?.is_dry !== false && x.taste?.tannin != null && x.taste.tannin < 3.1
        ),
    },
    {
      id: "bold",
      label: "Bold & dry",
      description: "Dry, heavier red wine with firm grip for rich food (Cabernet, Bordeaux).",
      match: (w) =>
        matchStyle(
          w,
          "bold",
          (x) => x.taste?.is_dry !== false && x.taste?.tannin != null && x.taste.tannin >= 3.1
        ),
    },
    {
      id: "sweet",
      label: "Rich & fruity",
      description: "Sweeter, fruit-forward red wine with little bitterness (Primitivo, Appassimento).",
      match: (w) => matchStyle(w, "sweet", (x) => x.taste?.is_dry === false),
    },
  ],
  white: [
    {
      id: "all",
      label: "All whites",
      description: "All white wines.",
      match: () => true,
    },
    {
      id: "crisp",
      label: "Crisp & dry",
      description: "Dry, light white wine with fresh acidity (Pinot Grigio, Sauvignon Blanc).",
      match: (w) =>
        matchStyle(
          w,
          "crisp",
          (x) => x.taste?.is_dry !== false && x.taste?.intensity != null && x.taste.intensity < 3.2
        ),
    },
    {
      id: "rich",
      label: "Full & rich",
      description: "Dry, fuller white wine, often oak-aged (oaked Chardonnay, Chenin Blanc).",
      match: (w) =>
        matchStyle(
          w,
          "rich",
          (x) => x.taste?.is_dry !== false && x.taste?.intensity != null && x.taste.intensity >= 3.2
        ),
    },
    {
      id: "sweet",
      label: "Off-dry & sweet",
      description: "Sweeter white wine with stronger fruit taste (Viognier, sweeter Riesling).",
      match: (w) => matchStyle(w, "sweet", (x) => x.taste?.is_dry === false),
    },
  ],
  rose: [
    {
      id: "all",
      label: "All rosés",
      description: "All rosé wines.",
      match: () => true,
    },
    {
      id: "dry",
      label: "Dry",
      description: "Light, dry rosé with no sweetness.",
      match: (w) => matchStyle(w, "dry", (x) => x.taste?.is_dry === true),
    },
    {
      id: "sweet",
      label: "Sweet",
      description: "Sweeter rosé with berry fruit.",
      match: (w) => matchStyle(w, "sweet", (x) => x.taste?.is_dry === false),
    },
  ],
  sparkling: [
    {
      id: "all",
      label: "All sparkling",
      description: "All sparkling wines.",
      match: () => true,
    },
    {
      id: "dry",
      label: "Dry",
      description: "Dry sparkling wine (Cava, Crémant, Prosecco Brut, Champagne).",
      match: (w) =>
        matchStyle(
          w,
          "dry",
          (x) =>
            x.taste?.is_dry === true ||
            (x.taste?.is_dry == null && /\b(brut|extra\s*brut|sec|nature)\b/i.test(x.title || ""))
        ),
    },
    {
      id: "sweet",
      label: "Sweet",
      description: "Sweet sparkling wine (Moscato d'Asti).",
      match: (w) => matchStyle(w, "sweet", (x) => x.taste?.is_dry === false),
    },
  ],
};

export function foldText(value) {
  return String(value || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

export function isCocktail(w) {
  return /\b(bellini|hugo|spritz|sangria|glühwein|gluhwein|kookwijn|fust|keykeg)\b/i.test(w.title || "");
}

function isCollectorLargeBottle(w) {
  const hay = `${w.title || ""} ${w.size || ""}`;
  return /\b(jeroboam|j[eé]roboam|methuselah|salmanazar|double\s*magnum|dubbele\s*magnum|gift\s*box|black\s*box|collection\s*case|wooden|kist|cadeau|cadeauverpakking|geschenk|owc)\b/i.test(
    hay
  );
}

export function isBoxContainer(w) {
  if (isCollectorLargeBottle(w)) return false;
  const hay = `${w.title || ""} ${w.size || ""}`;
  if (/\b(bag[\s-]*in[\s-]*box|bib|wijntap|wijnt|tap|schenkpak|wijnbox|doos|box)\b/i.test(hay)) {
    return true;
  }
  // Everyday supermarket 2L–3L cartons/taps often omit "bag in box" in title (e.g. "AH Los Molinos Rood 3 l")
  const ml = w.volume_ml;
  const price = w.regular_price_eur ?? w.price_eur ?? 0;
  return typeof ml === "number" && ml >= 2000 && ml <= 3000 && price > 0 && price <= 45;
}

export function isValidVolume(w) {
  if (w.is_standard_75cl) return true;
  const ml = w.volume_ml;
  if (typeof ml !== "number") return false;
  if (ml >= 375 && ml <= 1500) return true;
  if (ml > 1500 && ml <= 3000 && isBoxContainer(w)) return true;
  return false;
}

export function formatVolume(ml, isBox = false, fallbackSize = "") {
  if (typeof ml === "number" && ml > 0) {
    if (ml >= 1000) {
      const l = ml / 1000;
      const lStr = Number.isInteger(l) ? `${l} L` : `${Number(l.toFixed(2))} L`;
      return isBox ? `${lStr} box` : lStr;
    }
    return `${Math.round(ml)} ml`;
  }
  return fallbackSize ? String(fallbackSize).replace(/(\d),(\d)/g, "$1.$2") : "750 ml";
}

export function formatSizeBadge(w) {
  if (w.is_standard_75cl) return "";
  return formatVolume(w.volume_ml, isBoxContainer(w), w.size);
}

export function isChartEligible(w) {
  return (
    w.match_status === "matched" &&
    !w.is_multipack &&
    isValidVolume(w) &&
    w.rating !== null &&
    w.rating !== undefined &&
    (w.ratings_count || 0) >= MIN_REVIEWS &&
    !isCocktail(w) &&
    typeof w.price_eur === "number" &&
    w.price_eur > 0
  );
}

export function getBottleStyle(w) {
  const defs = STYLE_FILTERS[w.wine_type] || STYLE_FILTERS.red;
  if (w.style_id || w.style_label) {
    const def = w.style_id ? defs.find((d) => d.id === w.style_id) : null;
    return {
      id: w.style_id || def?.id || "custom",
      label: w.style_label || def?.label || "—",
      description: w.taste_note || def?.description || null,
    };
  }
  for (const def of defs) {
    if (def.id !== "all" && def.match(w)) {
      return {
        id: def.id,
        label: def.label,
        description: w.taste_note || def.description,
      };
    }
  }
  return { id: "unknown", label: "—", description: w.taste_note || null };
}

export function getWineMainGrape(w) {
  if (typeof w.main_grape === "string" && w.main_grape.length > 0) {
    return w.main_grape;
  }
  if (Array.isArray(w.grapes) && w.grapes.length === 1 && w.grapes[0]) {
    return w.grapes[0];
  }
  return null;
}

export function matchesWineCountry(w, selectedCountries) {
  if (!selectedCountries || selectedCountries.size === 0) return true;
  return Boolean(w.country && selectedCountries.has(w.country));
}

export function matchesWineGrape(w, selectedGrapes) {
  if (!selectedGrapes || selectedGrapes.size === 0) return true;
  const mg = getWineMainGrape(w);
  return Boolean(mg && selectedGrapes.has(mg));
}

export function getOriginParts(w) {
  const loc = [w.region, w.country].filter(Boolean);
  const uniqueLoc = loc.filter((v, i) => i === 0 || v !== loc[i - 1]);
  const grape = getWineMainGrape(w) || (Array.isArray(w.grapes) && w.grapes.length ? w.grapes[0] : "");
  return {
    location: uniqueLoc.join(", "),
    grape,
  };
}

export function formatOrigin(w) {
  const { location, grape } = getOriginParts(w);
  if (location && grape) return `${location}, ${grape}`;
  return location || grape || "";
}

export function getStoreMeta(storeId) {
  return STORE_MAP[storeId] || STORE_MAP.ah;
}

export function formatStore(w) {
  return getStoreMeta(w.store).label;
}

export function formatStoreShort(w) {
  return getStoreMeta(w.store).shortLabel;
}

export function formatReviews(n) {
  if (n == null) return "";
  if (n >= 10000) return `${Math.round(n / 1000)}k reviews`;
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k reviews`;
  return `${n} reviews`;
}

export function formatReviewsShort(n) {
  if (n == null) return "";
  if (n >= 10000) return `${Math.round(n / 1000)}k`;
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return `${n}`;
}

export function getWineTypeMeta(id) {
  return WINE_TYPES.find((t) => t.id === id) || WINE_TYPES[0];
}

export function getAmsterdamToday() {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Europe/Amsterdam",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
}

/**
 * Re-evaluate offer start/end dates dynamically in Europe/Amsterdam time.
 * Enforces BOTH `bonus_start_date` and `bonus_end_date` (as well as
 * `upcoming_bonus.start_date` and `upcoming_bonus.end_date`) so expired
 * discounts or stale preview snapshots never apply.
 */
export function getNextWeekMonday(todayNl = getAmsterdamToday()) {
  const [y, m, d] = String(todayNl).split("-").map(Number);
  const dt = new Date(Date.UTC(y, (m || 1) - 1, d || 1));
  const dow = dt.getUTCDay(); // 0=Sun, 1=Mon ... 6=Sat
  const daysToMon = dow === 0 ? 1 : 8 - dow;
  dt.setUTCDate(dt.getUTCDate() + daysToMon);
  return dt.toISOString().slice(0, 10);
}

export function resolveActivePricing(w, todayNl = getAmsterdamToday(), bonusMode = "current") {
  const regular =
    w.regular_price_eur ??
    (w.price_was_eur && w.price_was_eur > w.price_eur ? w.price_was_eur : w.price_eur);
  const promo =
    w.promo_price_eur ??
    (w.price_was_eur && w.price_was_eur > w.price_eur ? w.price_eur : w.card_price_eur ?? null);
  const start = w.bonus_start_date || null;
  const end = w.bonus_end_date || null;
  const elig = (w.promo_eligibility || "").toUpperCase();
  const minQty = w.min_qualifying_qty || 1;
  const isCardOnly =
    elig === "GALL_CARD" || elig === "CARD_ONLY" || (w.card_price_eur != null && !w.is_offer);
  const isOnlineOnly = elig === "ONLINE_ONLY" || Boolean(w.is_online_only_offer);

  const isFuture = Boolean(start && start > todayNl);
  const isExpired = Boolean(end && end < todayNl);
  const isActive = !isFuture && !isExpired;
  const hasDrop = promo != null && regular != null && promo < regular - 0.001;

  let price_eur = regular;
  let price_was_eur = null;
  let card_price_eur = null;
  let is_offer = false;
  let is_online_only_offer = false;
  let upcoming_bonus = w.upcoming_bonus ? { ...w.upcoming_bonus } : null;
  let is_next_week_preview = false;
  let multibuy_desc = null;
  let multibuy_effective_unit_eur = null;

  // Discard expired upcoming_bonus snapshots immediately
  if (upcoming_bonus && upcoming_bonus.end_date && upcoming_bonus.end_date < todayNl) {
    upcoming_bonus = null;
  }

  if (isFuture && !isExpired) {
    if (hasDrop && !isCardOnly && minQty <= 1) {
      upcoming_bonus = {
        price_eur: promo,
        start_date: start,
        end_date: end,
        online_only: isOnlineOnly,
        discount_desc: w.discount_desc || null,
      };
    }
  } else if (isActive) {
    if (isCardOnly) {
      if (hasDrop) card_price_eur = promo;
    } else if (minQty > 1 || w.is_multibuy || w.multibuy_desc) {
      multibuy_desc = w.multibuy_desc || w.discount_desc || null;
      multibuy_effective_unit_eur = w.multibuy_effective_unit_eur ?? null;
    } else if (hasDrop) {
      price_eur = promo;
      price_was_eur = regular;
      is_offer = true;
      is_online_only_offer = isOnlineOnly;
    }
  }

  // Promote upcoming_bonus to active offer ONLY if today is within [start_date, end_date]
  if (upcoming_bonus && upcoming_bonus.start_date && upcoming_bonus.start_date <= todayNl) {
    const upExpired = Boolean(upcoming_bonus.end_date && upcoming_bonus.end_date < todayNl);
    if (!upExpired && !is_offer && regular != null && upcoming_bonus.price_eur < regular - 0.001) {
      price_eur = upcoming_bonus.price_eur;
      price_was_eur = regular;
      is_offer = true;
      is_online_only_offer = Boolean(upcoming_bonus.online_only);
    }
    upcoming_bonus = null;
  }

  if (bonusMode === "next_week") {
    const nextMonday = getNextWeekMonday(todayNl);
    if (upcoming_bonus && regular != null && upcoming_bonus.price_eur < regular - 0.001) {
      price_eur = upcoming_bonus.price_eur;
      price_was_eur = regular;
      is_offer = false;
      is_next_week_preview = true;
      is_online_only_offer = Boolean(upcoming_bonus.online_only);
      multibuy_desc = null;
      multibuy_effective_unit_eur = null;
    } else if (!(is_offer && end && end >= nextMonday)) {
      // Revert this week's unconfirmed/expiring promo back to regular shelf price for next week
      price_eur = regular;
      price_was_eur = null;
      is_offer = false;
      is_online_only_offer = false;
      multibuy_desc = null;
      multibuy_effective_unit_eur = null;
    }
  }

  const is_multibuy = Boolean(multibuy_desc);
  const has_this_week_deal = is_offer || is_multibuy;

  const volMl = w.volume_ml;
  const isNonStd = !w.is_standard_75cl && typeof volMl === "number" && volMl > 0;
  const normFactor = isNonStd ? 750 / volMl : 1;
  const norm = (v) => (v == null ? null : Math.round(v * normFactor * 100) / 100);

  const checkout_price_eur = price_eur;
  const checkout_price_was_eur = price_was_eur;
  const normalized_price_eur = norm(price_eur);
  const normalized_was_eur = norm(price_was_eur);
  const normalized_card_eur = norm(card_price_eur);
  const normalized_upcoming = upcoming_bonus
    ? {
        ...upcoming_bonus,
        checkout_price_eur: upcoming_bonus.price_eur,
        price_eur: norm(upcoming_bonus.price_eur),
      }
    : null;

  return {
    ...w,
    price_eur: normalized_price_eur,
    checkout_price_eur,
    regular_price_eur: norm(regular),
    checkout_regular_price_eur: regular,
    price_was_eur: normalized_was_eur,
    checkout_price_was_eur,
    card_price_eur: normalized_card_eur,
    is_non_standard_size: isNonStd,
    size_badge: formatSizeBadge(w),
    is_offer,
    is_online_only_offer,
    is_multibuy,
    multibuy_desc,
    multibuy_effective_unit_eur: norm(multibuy_effective_unit_eur),
    upcoming_bonus: normalized_upcoming,
    is_next_week_preview,
    has_this_week_deal,
    buy_url: w.product_url || w.ah_url || null,
  };
}

export function getWineGroupKey(w) {
  if (!w.vivino_wine_id) return null;
  const volKey = w.is_standard_75cl ? 750 : w.volume_ml || "alt";
  return `${w.wine_type}:${w.vivino_wine_id}:${volKey}`;
}

/**
 * Deduplicate listings sharing a Vivino wine ID and exact bottle volume.
 * - Merges AH-sold Gall & Gall SKUs and gall.nl SKUs into a single row while
 *   preserving `ah_sku` whenever available at the winning price.
 * - Preserves `otherStores` for cross-store price comparison.
 */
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
    // Step 1: Collapse duplicates within the same store (especially Gall via AH vs gall.nl)
    const perStore = new Map();
    for (const item of group) {
      const prev = perStore.get(item.store);
      if (!prev) {
        perStore.set(item.store, item);
        continue;
      }
      const priceDiff = item.price_eur - prev.price_eur;
      if (priceDiff < -0.005) {
        perStore.set(item.store, item);
      } else if (Math.abs(priceDiff) <= 0.005) {
        // Same store, same price: prefer offer, then ah_sku, and preserve ah_sku from either
        const pickItem =
          (item.is_offer && !prev.is_offer) ||
          (item.is_offer === prev.is_offer && Boolean(item.ah_sku) && !prev.ah_sku);
        const chosen = pickItem ? { ...item } : { ...prev };
        if (!chosen.ah_sku) {
          chosen.ah_sku = item.ah_sku || prev.ah_sku || null;
        }
        perStore.set(item.store, chosen);
      }
    }

    // Step 2: Order distinct stores by cheapest price, in-store before online-only, then store priority
    const sorted = [...perStore.values()].sort(
      (a, b) =>
        a.price_eur - b.price_eur ||
        (a.is_online_only_offer ? 1 : 0) - (b.is_online_only_offer ? 1 : 0) ||
        getStoreMeta(a.store).priority - getStoreMeta(b.store).priority
    );

    const winner = { ...sorted[0] };
    // Preserve ah_sku if another AH/Gall entry in this group has the same winning price
    if (!winner.ah_sku) {
      const samePriceAh = sorted.find(
        (o) => o.ah_sku && Math.abs(o.price_eur - winner.price_eur) <= 0.005
      );
      if (samePriceAh) {
        winner.ah_sku = samePriceAh.ah_sku;
      }
    }

    const others = sorted.slice(1).map((o) => ({
      sku: o.sku,
      ah_sku: o.ah_sku,
      store: o.store,
      price_eur: o.price_eur,
      checkout_price_eur: o.checkout_price_eur,
      is_offer: o.is_offer,
      is_multibuy: o.is_multibuy,
      multibuy_desc: o.multibuy_desc,
      buy_url: o.buy_url,
      app_only: o.app_only,
    }));
    out.push({ ...winner, otherStores: others });
  }
  return out;
}

function matchesBonus(w, bonusMode) {
  if (bonusMode === "this_week") return Boolean(w.has_this_week_deal);
  if (bonusMode === "next_week") return Boolean(w.is_next_week_preview);
  return true;
}

// Single-entry memoized cache keyed by filter + data version + date
let vmCacheKey = "";
let vmCacheValue = null;

export function getViewModelCacheKey(state, todayNl = getAmsterdamToday()) {
  const storesKey = [...state.selectedStores].sort().join(",");
  const countriesKey = [...(state.selectedCountries || [])].sort().join(",");
  const grapesKey = [...(state.selectedGrapes || [])].sort().join(",");
  return [
    state.catalog.version,
    todayNl,
    state.wineType,
    state.styleId,
    state.bonusMode,
    state.priceWindow.min ?? "null",
    state.priceWindow.max ?? "null",
    state.priceWindow.presetId,
    state.sortBy,
    storesKey,
    countriesKey,
    grapesKey,
  ].join("|");
}

export function getCachedViewModel(state, todayNl = getAmsterdamToday()) {
  const key = getViewModelCacheKey(state, todayNl);
  if (key === vmCacheKey && vmCacheValue) return vmCacheValue;
  const vm = computeViewModel(state, todayNl);
  vmCacheKey = key;
  vmCacheValue = vm;
  return vm;
}

export function clearViewModelCache() {
  vmCacheKey = "";
  vmCacheValue = null;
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

export function computeViewModel(state, todayNl = getAmsterdamToday()) {
  const allWines = state.catalog.wines;
  const bonusMode = state.bonusMode || "all";
  const selectedStores = state.selectedStores;
  const selectedCountries = state.selectedCountries || new Set();
  const selectedGrapes = state.selectedGrapes || new Set();

  const hasExtraStores = [...selectedStores].some((id) => getStoreMeta(id).group !== "supermarket");
  const resolvedAll = allWines.map((w) => resolveActivePricing(w, todayNl, bonusMode));

  const styleDefs = STYLE_FILTERS[state.wineType] || STYLE_FILTERS.red;
  const activeStyleDef = styleDefs.find((d) => d.id === state.styleId) || styleDefs[0];

  // Deduplicated counts per store for the active wine type + active flavour/country/grape filters
  const storeCounts = Object.fromEntries(ALL_STORE_IDS.map((id) => [id, 0]));
  const storeSeenKeys = Object.fromEntries(ALL_STORE_IDS.map((id) => [id, new Set()]));
  for (const w of resolvedAll) {
    if (!isChartEligible(w)) continue;
    if (w.wine_type !== state.wineType) continue;
    if (!activeStyleDef.match(w)) continue;
    if (!matchesWineCountry(w, selectedCountries)) continue;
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

  // Tab counts reflect selected shops + country + grape (not per-type flavour or price)
  const countsByType = { red: 0, white: 0, rose: 0, sparkling: 0 };
  for (const w of dedupedAllTypes) {
    if (!matchesWineCountry(w, selectedCountries) || !matchesWineGrape(w, selectedGrapes)) continue;
    if (countsByType[w.wine_type] !== undefined) countsByType[w.wine_type] += 1;
  }

  const typePool = dedupedAllTypes.filter((w) => w.wine_type === state.wineType);

  // Faceted Flavour counts: scoped by type + shops + country + grape
  const stylePool = typePool.filter(
    (w) => matchesWineCountry(w, selectedCountries) && matchesWineGrape(w, selectedGrapes)
  );
  const styleCounts = {};
  for (const def of styleDefs) {
    styleCounts[def.id] = stylePool.filter((w) => def.match(w)).length;
  }

  // Faceted Country counts: scoped by type + shops + flavour + grape (excluding country itself)
  const countryCounts = {};
  for (const w of typePool) {
    if (!activeStyleDef.match(w) || !matchesWineGrape(w, selectedGrapes)) continue;
    if (w.country) countryCounts[w.country] = (countryCounts[w.country] || 0) + 1;
  }
  const countryOptions = buildSortedFacetOptions(countryCounts, selectedCountries);

  // Faceted Grape counts: scoped by type + shops + flavour + country (excluding grape itself)
  const grapeCounts = {};
  for (const w of typePool) {
    if (!activeStyleDef.match(w) || !matchesWineCountry(w, selectedCountries)) continue;
    const mg = getWineMainGrape(w);
    if (mg) grapeCounts[mg] = (grapeCounts[mg] || 0) + 1;
  }
  const grapeOptions = buildSortedFacetOptions(grapeCounts, selectedGrapes);

  // Single true market universe for the selected week (never lower the Pareto frontier)
  const universe = typePool
    .filter(
      (w) =>
        activeStyleDef.match(w) &&
        matchesWineCountry(w, selectedCountries) &&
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

  // Count available this-week / next-week deals (filter before grouping)
  const rawThisWeek = storeScoped.filter(
    (w) =>
      w.wine_type === state.wineType &&
      activeStyleDef.match(w) &&
      matchesWineCountry(w, selectedCountries) &&
      matchesWineGrape(w, selectedGrapes) &&
      w.has_this_week_deal
  );
  const rawNextWeek = storeScoped.filter(
    (w) =>
      w.wine_type === state.wineType &&
      activeStyleDef.match(w) &&
      matchesWineCountry(w, selectedCountries) &&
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
  const dealCounts = {
    this_week: deduplicateByVivino(rawThisWeek).length,
    next_week: deduplicateByVivino(rawNextWeek).length,
  };

  const stackSeen = new Map();
  const points = universe.map((w) => {
    const top = frontierAt(w.price_eur);
    const gap = +(Math.max(0, top - w.rating)).toFixed(2);
    const inBand = w.rating >= MIN_TOP_PICK_RATING && top > 0 && gap <= BAND_EPS + 1e-9;

    // Budget classification uses the exact same 750 ml-normalized price plotted on the X-axis,
    // so no bottle plotted inside [min, max] is ever drawn as an "Outside budget" hollow ring.
    const inPriceWindow =
      (isUnboundedMin || w.price_eur >= effMin - 1e-9) &&
      (isUnboundedMax || w.price_eur <= effMax + 1e-9);

    const inSelection = inBand && inPriceWindow;

    const bucketKey = `${Math.round(w.price_eur * 4)}_${w.rating.toFixed(1)}`;
    const stackIndex = stackSeen.get(bucketKey) || 0;
    stackSeen.set(bucketKey, stackIndex + 1);

    return {
      ...w,
      frontierRating: top,
      gap,
      inBand,
      inPriceWindow,
      matchesDeal: true,
      inSelection,
      stackIndex,
      styleInfo: getBottleStyle(w),
    };
  });

  const sortBy = state.sortBy || "rating";
  const tableRows = points
    .filter((p) => p.inSelection)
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
  const listedKeys = new Set(tableRows.map((r) => String(r.sku)));
  const inBandKeys = new Set(bandPoints.map((r) => String(r.sku)));
  const inBudgetTotal = points.filter((p) => p.inPriceWindow).length;
  const listedBonusCount = tableRows.filter(
    (r) => Boolean(r.price_was_eur || r.is_multibuy || r.is_next_week_preview)
  ).length;
  const outsideBudgetBandCount = bandPoints.filter((p) => !listedKeys.has(String(p.sku))).length;
  const lowerRatedCount = points.length - bandPoints.length;

  let dominatedBy = null;
  if (!tableRows.length && frontier.length && !isUnboundedMin) {
    const cheaperWinners = frontier.filter((f) => f.price_eur < effMin - 1e-9);
    if (cheaperWinners.length) {
      dominatedBy = cheaperWinners[cheaperWinners.length - 1];
    }
  }

  return {
    countsByType,
    storeCounts,
    dealCounts,
    nextWeekStartDate,
    styleDefs,
    styleCounts,
    activeStyleDef,
    countryCounts,
    countryOptions,
    grapeCounts,
    grapeOptions,
    universe: points,
    frontier,
    frontierAt,
    bandPoints,
    listedKeys,
    inBandKeys,
    inBudgetTotal,
    listedBonusCount,
    outsideBudgetBandCount,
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
  const cheaperBetter = vm.bandPoints
    .filter(
      (b) =>
        String(b.sku) !== String(bottle.sku) &&
        b.price_eur <= bottle.price_eur + 0.01 &&
        b.rating > bottle.rating
    )
    .sort((a, b) => b.rating - a.rating || a.price_eur - b.price_eur);
  if (cheaperBetter.length) return cheaperBetter[0];

  const cheaperSame = vm.bandPoints
    .filter(
      (b) =>
        String(b.sku) !== String(bottle.sku) &&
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
  const q = foldText(query).trim();
  if (q.length < 2) return [];
  const terms = q.split(/\s+/).filter(Boolean);
  const scored = [];
  for (const w of allWines) {
    const hay = foldText(
      `${w.title} ${w.vivino_name || ""} ${w.winery || ""} ${w.region || ""} ${w.country || ""} ${getStoreMeta(w.store).label} ${(w.grapes || []).join(" ")}`
    );
    if (!terms.every((t) => hay.includes(t))) continue;
    const titleHit = foldText(w.title).includes(q) ? 3 : 0;
    const storeHit = selectedStores && selectedStores.has(w.store) ? 2 : 0;
    const matchedBonus = w.match_status === "matched" ? 1 : 0;
    scored.push({ w, score: titleHit + storeHit + matchedBonus, votes: w.ratings_count || 0 });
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
    const key = `${w.store}:${w.vivino_wine_id || foldText(w.title).trim()}:${w.volume_ml || ""}`;
    if (seen.has(key)) continue;
    seen.add(key);
    deduped.push(w);
    if (deduped.length >= 20) break;
  }
  return deduped;
}
