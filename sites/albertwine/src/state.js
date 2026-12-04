/**
 * Explicit finite state machine and pure reducer for Albert Wine.
 *
 * Enforced invariants:
 * - `selectedStores` is ALWAYS a non-empty subset of `catalog.availableStores`
 *   and persists across reloads via localStorage.
 * - `bonusMode` is an explicit 2-way week enum: `"current" | "next_week"`.
 * - `priceWindow` uses `{ min, max, presetId }` with `null` for unbounded ends.
 * - Modals/overlays (`storeSheetOpen`, `styleSheetOpen`, `searchOverlay.open`,
 *   `detailBottleKey`) are mutually exclusive via explicit transitions.
 * - `basket` is AH-only and NEVER admits next-week preview prices.
 * - Failed extra-stores fetch stays retryable (`extraStatus: "error"`).
 */

import {
  ALL_STORE_IDS,
  PRICE_PRESETS,
  STORES,
  canAddToAhBasket,
  findSavedKeyForWine,
  getAmsterdamToday,
  getListingKey,
  getListingUrlKey,
  getSavedTillPrice,
  getStoreMeta,
  makeRegionKey,
  parseRegionKey,
  resolveActivePricing,
} from "./core.js";

const STORAGE_KEY_STORES = "albertwine_selected_stores_v1";
const SAVED_COOKIE_PREFIX = "aw_saved_";
const SAVED_COOKIE_CHUNK_LEN = 3500;
const SAVED_COOKIE_MAX_AGE_SEC = 400 * 24 * 60 * 60; // 400 days
const SAVED_COOKIE_ATTRS = `Path=/; Max-Age=${SAVED_COOKIE_MAX_AGE_SEC}; SameSite=Lax; Secure`;
const SAVED_COOKIE_EXPIRE_ATTRS = "Path=/; Max-Age=0; SameSite=Lax; Secure";
const SAVED_COOKIE_NAME_RE = /^aw_saved_(\d+)$/;

const HTML_ESCAPE_MAP = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

export function escapeHtml(value) {
  if (value == null) return "";
  return String(value).replace(/[&<>"']/g, (ch) => HTML_ESCAPE_MAP[ch]);
}

export function safeHttpUrl(url) {
  if (!url || typeof url !== "string") return null;
  try {
    const origin =
      typeof window !== "undefined" && window.location ? window.location.origin : "https://albertwine.jjpcodes.com";
    const parsed = new URL(url, origin);
    if (parsed.protocol === "https:" || parsed.protocol === "http:") {
      return parsed.href;
    }
  } catch {
    return null;
  }
  return null;
}

export function loadPersistedStores(storage = typeof localStorage !== "undefined" ? localStorage : null) {
  if (!storage) return null;
  try {
    const raw = storage.getItem(STORAGE_KEY_STORES);
    if (!raw) return null;
    const arr = JSON.parse(raw);
    if (!Array.isArray(arr) || !arr.length) return null;
    return arr.filter((id) => typeof id === "string");
  } catch {
    return null;
  }
}

export function persistSelectedStores(storeSet, storage = typeof localStorage !== "undefined" ? localStorage : null) {
  if (!storage || !storeSet || storeSet.size === 0) return;
  try {
    storage.setItem(STORAGE_KEY_STORES, JSON.stringify([...storeSet]));
  } catch {
    // Ignore private-mode storage quota errors
  }
}

const KNOWN_STORE_SET = new Set(ALL_STORE_IDS);
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

function toBase64Url(str) {
  const bytes = new TextEncoder().encode(str);
  let bin = "";
  for (let i = 0; i < bytes.length; i += 1) bin += String.fromCharCode(bytes[i]);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function fromBase64Url(b64) {
  const pad = b64.length % 4 === 0 ? "" : "=".repeat(4 - (b64.length % 4));
  const bin = atob(b64.replace(/-/g, "+").replace(/_/g, "/") + pad);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
  return new TextDecoder().decode(bytes);
}

function readSavedCookieChunks(cookieStr) {
  const chunks = new Map();
  if (!cookieStr || typeof cookieStr !== "string") return chunks;
  for (const part of cookieStr.split(";")) {
    const eq = part.indexOf("=");
    if (eq <= 0) continue;
    const name = part.slice(0, eq).trim();
    const match = SAVED_COOKIE_NAME_RE.exec(name);
    if (!match) continue;
    const idx = Number(match[1]);
    const val = part.slice(eq + 1).trim();
    if (Number.isInteger(idx) && idx >= 0 && val) {
      chunks.set(idx, val);
    }
  }
  return chunks;
}

export function loadPersistedSaved(cookieTarget = typeof document !== "undefined" ? document : null) {
  const out = new Map();
  if (!cookieTarget || typeof cookieTarget.cookie !== "string") return out;
  try {
    const chunks = readSavedCookieChunks(cookieTarget.cookie);
    if (!chunks.size) return out;
    const maxIdx = Math.max(...chunks.keys());
    let encoded = "";
    for (let i = 0; i <= maxIdx; i += 1) {
      const part = chunks.get(i);
      if (!part) return out;
      encoded += part;
    }
    const parsed = JSON.parse(fromBase64Url(encoded));
    if (!Array.isArray(parsed)) return out;
    for (const row of parsed) {
      if (!Array.isArray(row) || row.length < 2) continue;
      const store = typeof row[0] === "string" ? row[0].trim() : "";
      const sku = row[1] != null ? String(row[1]).trim() : "";
      if (!KNOWN_STORE_SET.has(store) || !sku) continue;
      const priceNum = Number(row[2]);
      const savedPrice =
        Number.isFinite(priceNum) && priceNum > 0 ? Math.round(priceNum * 100) / 100 : null;
      const savedAt = typeof row[3] === "string" && ISO_DATE_RE.test(row[3]) ? row[3] : null;
      const title = typeof row[4] === "string" ? row[4].slice(0, 200) : "";
      const productUrl = typeof row[5] === "string" ? safeHttpUrl(row[5]) : null;
      const key = `${store}:${sku}`;
      out.set(key, {
        key,
        store,
        sku,
        saved_price_eur: savedPrice,
        saved_at: savedAt,
        title,
        product_url: productUrl,
      });
    }
  } catch {
    return out;
  }
  return out;
}

export function persistSavedWines(savedMap, cookieTarget = typeof document !== "undefined" ? document : null) {
  if (!cookieTarget || !savedMap) return;
  try {
    const existing = readSavedCookieChunks(cookieTarget.cookie || "");
    const rows = [];
    for (const meta of savedMap.values()) {
      if (!meta?.store || meta?.sku == null) continue;
      rows.push([
        meta.store,
        String(meta.sku),
        typeof meta.saved_price_eur === "number" && meta.saved_price_eur > 0
          ? Math.round(meta.saved_price_eur * 100) / 100
          : null,
        meta.saved_at || null,
        meta.title || "",
        meta.product_url || null,
      ]);
    }
    const chunks = [];
    if (rows.length > 0) {
      const encoded = toBase64Url(JSON.stringify(rows));
      for (let i = 0; i < encoded.length; i += SAVED_COOKIE_CHUNK_LEN) {
        chunks.push(encoded.slice(i, i + SAVED_COOKIE_CHUNK_LEN));
      }
    }
    for (let i = 0; i < chunks.length; i += 1) {
      cookieTarget.cookie = `${SAVED_COOKIE_PREFIX}${i}=${chunks[i]}; ${SAVED_COOKIE_ATTRS}`;
    }
    for (const oldIdx of existing.keys()) {
      if (oldIdx >= chunks.length) {
        cookieTarget.cookie = `${SAVED_COOKIE_PREFIX}${oldIdx}=; ${SAVED_COOKIE_EXPIRE_ATTRS}`;
      }
    }
  } catch {
    // Ignore restricted cookie contexts
  }
}

export function createInitialState(persistedStores = null, persistedSaved = null) {
  const initialSaved = Array.isArray(persistedStores) && persistedStores.length ? persistedStores : null;
  const initialSavedWines = persistedSaved instanceof Map ? new Map(persistedSaved) : new Map();
  return {
    catalog: {
      wines: [],
      byListingId: new Map(),
      byStoreUrl: new Map(),
      summary: null,
      version: 0,
      superLoaded: false,
      extraLoaded: false,
      extraStatus: "idle", // "idle" | "loading" | "loaded" | "error"
      extraError: null,
      availableStores: [],
    },
    wineType: "red",
    styleId: "all",
    selectedCountries: new Set(),
    selectedRegions: new Set(),
    selectedGrapes: new Set(),
    selectedStores: new Set(initialSaved || []),
    hasPersistedStores: Boolean(initialSaved),
    priceWindow: {
      min: null,
      max: 8,
      presetId: "under8",
    },
    bonusMode: "current", // "current" | "next_week"
    sortBy: "rating", // "rating" | "price"
    searchOverlay: {
      open: false,
      query: "",
    },
    openDropdown: null, // null | "flavour" | "country" | "grape" | "store"
    storeSheetOpen: false,
    storePickerCleared: false,
    styleSheetOpen: false,
    savedDrawerOpen: false,
    detailBottleKey: null,
    basket: new Map(), // ah_sku (number) -> { sku, title, price_eur, qty }
    savedWines: initialSavedWines,
  };
}

function computeAvailableStores(wines, summary) {
  const present = new Set();
  for (const w of wines) {
    if (w.store) present.add(w.store);
  }
  if (summary && summary.by_store) {
    for (const [sid, count] of Object.entries(summary.by_store)) {
      if (count > 0) present.add(sid);
    }
  }
  return STORES.filter((s) => present.has(s.id)).map((s) => s.id);
}

function defaultSelectedStores(availableStores) {
  const supers = availableStores.filter((id) => getStoreMeta(id).group === "supermarket");
  return new Set(supers.length ? supers : availableStores);
}

function enforceStoreInvariant(nextSelected, availableStores) {
  if (!availableStores.length) return new Set();
  const availSet = new Set(availableStores);
  const valid = [...nextSelected].filter((id) => availSet.has(id));
  if (valid.length > 0) return new Set(valid);
  return defaultSelectedStores(availableStores);
}

export function reduce(state, action) {
  switch (action.type) {
    case "CATALOG_MERGED": {
      const incoming = action.wines || [];
      const nextByListingId = new Map(state.catalog.byListingId || []);
      const nextByStoreUrl = new Map(state.catalog.byStoreUrl || []);
      const nextWines = [...state.catalog.wines];
      let added = 0;
      for (const w of incoming) {
        const lid = getListingKey(w);
        if (!lid || nextByListingId.has(lid)) continue;
        nextByListingId.set(lid, w);
        const urlKey = getListingUrlKey(w.store, w.product_url || w.ah_url);
        if (urlKey && !nextByStoreUrl.has(urlKey)) nextByStoreUrl.set(urlKey, w);
        nextWines.push(w);
        added += 1;
      }
      const nextSummary = action.summary !== undefined ? action.summary : state.catalog.summary;
      const nextSuperLoaded =
        action.superLoaded !== undefined ? action.superLoaded : state.catalog.superLoaded;
      const nextExtraLoaded =
        action.extraLoaded !== undefined ? action.extraLoaded : state.catalog.extraLoaded;
      const nextExtraStatus =
        action.extraStatus !== undefined
          ? action.extraStatus
          : nextExtraLoaded
            ? "loaded"
            : state.catalog.extraStatus;
      const nextExtraError =
        action.extraError !== undefined
          ? action.extraError
          : nextExtraLoaded
            ? null
            : state.catalog.extraError;

      const availableStores = computeAvailableStores(nextWines, nextSummary);
      const wasEmpty = state.selectedStores.size === 0;
      const nextSelected = wasEmpty
        ? defaultSelectedStores(availableStores)
        : enforceStoreInvariant(state.selectedStores, availableStores);

      return {
        ...state,
        catalog: {
          wines: nextWines,
          byListingId: nextByListingId,
          byStoreUrl: nextByStoreUrl,
          summary: nextSummary,
          version: state.catalog.version + (added > 0 || action.summary !== undefined ? 1 : 0),
          superLoaded: nextSuperLoaded,
          extraLoaded: nextExtraLoaded,
          extraStatus: nextExtraStatus,
          extraError: nextExtraError,
          availableStores,
        },
        selectedStores: nextSelected,
      };
    }

    case "EXTRA_LOAD_STATE": {
      return {
        ...state,
        catalog: {
          ...state.catalog,
          extraStatus: action.status,
          extraError: action.error ?? null,
          // Never mark extraLoaded=true on error so it stays retryable
          extraLoaded: action.status === "loaded" ? true : state.catalog.extraLoaded,
        },
      };
    }

    case "SET_WINE_TYPE": {
      if (state.wineType === action.wineType) return state;
      return {
        ...state,
        wineType: action.wineType,
        styleId: "all",
        openDropdown: state.openDropdown === "flavour" ? null : state.openDropdown,
        styleSheetOpen: false,
      };
    }

    case "SET_STYLE": {
      if (state.styleId === action.styleId && !state.styleSheetOpen && state.openDropdown !== "flavour") {
        return state;
      }
      return {
        ...state,
        styleId: action.styleId,
        openDropdown: state.openDropdown === "flavour" ? null : state.openDropdown,
        styleSheetOpen: false,
      };
    }

    case "TOGGLE_COUNTRY": {
      const val = String(action.country || "").trim();
      if (!val) return state;
      const nextCountries = new Set(state.selectedCountries);
      const nextRegions = new Set(state.selectedRegions);
      for (const rk of state.selectedRegions) {
        if (parseRegionKey(rk)?.country === val) nextRegions.delete(rk);
      }
      if (action.checked) nextCountries.add(val);
      else nextCountries.delete(val);
      return { ...state, selectedCountries: nextCountries, selectedRegions: nextRegions };
    }

    case "SELECT_ONLY_COUNTRY": {
      const val = String(action.country || "").trim();
      if (!val) return state;
      return { ...state, selectedCountries: new Set([val]), selectedRegions: new Set() };
    }

    case "TOGGLE_REGION": {
      const country = String(action.country || "").trim();
      const region = String(action.region || "").trim();
      const rk = makeRegionKey(country, region);
      if (!rk) return state;
      if (state.selectedCountries.has(country)) {
        if (action.checked) return state;
        const nextCountries = new Set(state.selectedCountries);
        nextCountries.delete(country);
        const nextRegions = new Set(state.selectedRegions);
        const siblings = Array.isArray(action.siblingRegions) ? action.siblingRegions : [];
        for (const sib of siblings) {
          const sibKey = makeRegionKey(country, sib);
          if (sibKey && sibKey !== rk) nextRegions.add(sibKey);
        }
        return { ...state, selectedCountries: nextCountries, selectedRegions: nextRegions };
      }
      const nextRegions = new Set(state.selectedRegions);
      if (action.checked) nextRegions.add(rk);
      else nextRegions.delete(rk);
      return { ...state, selectedRegions: nextRegions };
    }

    case "SELECT_ONLY_REGION": {
      const rk = makeRegionKey(action.country, action.region);
      if (!rk) return state;
      return { ...state, selectedCountries: new Set(), selectedRegions: new Set([rk]) };
    }

    case "RESET_COUNTRIES": {
      if (state.selectedCountries.size === 0 && state.selectedRegions.size === 0) return state;
      return { ...state, selectedCountries: new Set(), selectedRegions: new Set() };
    }

    case "TOGGLE_GRAPE": {
      const val = String(action.grape || "").trim();
      if (!val) return state;
      const next = new Set(state.selectedGrapes);
      if (action.checked) next.add(val);
      else next.delete(val);
      return { ...state, selectedGrapes: next };
    }

    case "SELECT_ONLY_GRAPE": {
      const val = String(action.grape || "").trim();
      if (!val) return state;
      return { ...state, selectedGrapes: new Set([val]) };
    }

    case "RESET_GRAPES": {
      if (state.selectedGrapes.size === 0) return state;
      return { ...state, selectedGrapes: new Set() };
    }

    case "CLEAR_CONTENT_FILTERS": {
      if (
        state.styleId === "all" &&
        state.selectedCountries.size === 0 &&
        state.selectedRegions.size === 0 &&
        state.selectedGrapes.size === 0
      ) {
        return state;
      }
      return {
        ...state,
        styleId: "all",
        selectedCountries: new Set(),
        selectedRegions: new Set(),
        selectedGrapes: new Set(),
      };
    }

    case "TOGGLE_STORE": {
      const sid = action.storeId;
      if (!state.catalog.availableStores.includes(sid)) return state;
      if (state.storePickerCleared) {
        if (!action.checked) return state;
        return {
          ...state,
          selectedStores: new Set([sid]),
          storePickerCleared: false,
        };
      }
      const next = new Set(state.selectedStores);
      if (action.checked) {
        next.add(sid);
      } else {
        if (next.size <= 1 && next.has(sid)) return state;
        next.delete(sid);
      }
      return {
        ...state,
        selectedStores: enforceStoreInvariant(next, state.catalog.availableStores),
      };
    }

    case "CLEAR_STORE_PICKER": {
      if (state.storePickerCleared) return state;
      return {
        ...state,
        storePickerCleared: true,
      };
    }

    case "SELECT_ONLY_STORE": {
      const sid = action.storeId;
      if (!state.catalog.availableStores.includes(sid)) return state;
      return {
        ...state,
        selectedStores: new Set([sid]),
        storePickerCleared: false,
      };
    }

    case "TOGGLE_STORE_GROUP": {
      const grpIds = state.catalog.availableStores.filter(
        (id) => getStoreMeta(id).group === action.groupId
      );
      if (!grpIds.length) return state;
      if (state.storePickerCleared) {
        return {
          ...state,
          selectedStores: new Set(grpIds),
          storePickerCleared: false,
        };
      }
      const allOn = grpIds.every((id) => state.selectedStores.has(id));
      const next = new Set(state.selectedStores);
      if (allOn) {
        const remaining = [...next].filter((id) => !grpIds.includes(id));
        if (remaining.length === 0) {
          return { ...state, storePickerCleared: true };
        }
        return { ...state, selectedStores: new Set(remaining) };
      }
      for (const id of grpIds) next.add(id);
      return { ...state, selectedStores: next };
    }

    case "SELECT_SUPERMARKETS": {
      return {
        ...state,
        selectedStores: defaultSelectedStores(state.catalog.availableStores),
        storePickerCleared: false,
      };
    }

    case "SELECT_ALL_STORES": {
      return {
        ...state,
        selectedStores: new Set(state.catalog.availableStores),
        storePickerCleared: false,
      };
    }

    case "SET_PRICE_PRESET": {
      const preset = PRICE_PRESETS.find((p) => p.id === action.presetId);
      if (!preset) return state;
      return {
        ...state,
        priceWindow: { min: preset.min, max: preset.max, presetId: preset.id },
      };
    }

    case "SET_PRICE_CUSTOM": {
      let min = action.min;
      let max = action.max;
      if (min != null && max != null && min >= max) {
        if (action.changedWhich === "max") {
          min = Math.max(0, Math.floor(max - 1));
        } else {
          max = Math.ceil(min + 1);
        }
      }
      return {
        ...state,
        priceWindow: { min, max, presetId: "custom" },
      };
    }

    case "SET_BONUS_MODE": {
      const raw = action.bonusMode;
      const nextMode = raw === "next_week" ? "next_week" : raw === "current" || raw === "all" || raw === "this_week" ? "current" : null;
      if (!nextMode || state.bonusMode === nextMode) return state;
      return {
        ...state,
        bonusMode: nextMode,
      };
    }

    case "SET_SORT": {
      if (state.sortBy === action.sortBy) return state;
      return { ...state, sortBy: action.sortBy };
    }

    case "SET_OPEN_DROPDOWN": {
      const which = action.which || null;
      if (state.openDropdown === which && !state.storePickerCleared) return state;
      return {
        ...state,
        openDropdown: which,
        storeSheetOpen: which === "store",
        storePickerCleared: which === "store" ? state.storePickerCleared : false,
        styleSheetOpen: which === "flavour",
        savedDrawerOpen: which ? false : state.savedDrawerOpen,
        searchOverlay: which ? { ...state.searchOverlay, open: false } : state.searchOverlay,
        detailBottleKey: which ? null : state.detailBottleKey,
      };
    }

    case "SET_STORE_SHEET_OPEN": {
      const open = Boolean(action.open);
      if (state.storeSheetOpen === open && !state.storePickerCleared) return state;
      return {
        ...state,
        openDropdown: open ? "store" : state.openDropdown === "store" ? null : state.openDropdown,
        storeSheetOpen: open,
        // Dismissing while cleared restores the previous valid selectedStores automatically
        storePickerCleared: open ? state.storePickerCleared : false,
        styleSheetOpen: open ? false : state.styleSheetOpen,
        savedDrawerOpen: open ? false : state.savedDrawerOpen,
        searchOverlay: open ? { ...state.searchOverlay, open: false } : state.searchOverlay,
        detailBottleKey: open ? null : state.detailBottleKey,
      };
    }

    case "SET_STYLE_SHEET_OPEN": {
      const open = Boolean(action.open);
      if (state.styleSheetOpen === open) return state;
      return {
        ...state,
        openDropdown: open ? "flavour" : state.openDropdown === "flavour" ? null : state.openDropdown,
        styleSheetOpen: open,
        storeSheetOpen: open ? false : state.storeSheetOpen,
        storePickerCleared: open ? false : state.storePickerCleared,
        savedDrawerOpen: open ? false : state.savedDrawerOpen,
        searchOverlay: open ? { ...state.searchOverlay, open: false } : state.searchOverlay,
        detailBottleKey: open ? null : state.detailBottleKey,
      };
    }

    case "SET_SAVED_DRAWER_OPEN": {
      const open = Boolean(action.open);
      if (state.savedDrawerOpen === open) return state;
      return {
        ...state,
        savedDrawerOpen: open,
        openDropdown: open ? null : state.openDropdown,
        storeSheetOpen: open ? false : state.storeSheetOpen,
        storePickerCleared: open ? false : state.storePickerCleared,
        styleSheetOpen: open ? false : state.styleSheetOpen,
        searchOverlay: open ? { ...state.searchOverlay, open: false } : state.searchOverlay,
        detailBottleKey: open ? null : state.detailBottleKey,
      };
    }

    case "SET_SEARCH_OVERLAY": {
      const open = action.open !== undefined ? Boolean(action.open) : state.searchOverlay.open;
      const query = action.query !== undefined ? String(action.query) : state.searchOverlay.query;
      return {
        ...state,
        searchOverlay: { open, query },
        openDropdown: open ? null : state.openDropdown,
        storeSheetOpen: open ? false : state.storeSheetOpen,
        storePickerCleared: open ? false : state.storePickerCleared,
        styleSheetOpen: open ? false : state.styleSheetOpen,
        savedDrawerOpen: open ? false : state.savedDrawerOpen,
        detailBottleKey: open ? null : state.detailBottleKey,
      };
    }

    case "OPEN_DETAIL": {
      const key = action.key != null ? String(action.key) : null;
      return {
        ...state,
        detailBottleKey: key,
        openDropdown: null,
        storeSheetOpen: false,
        storePickerCleared: false,
        styleSheetOpen: false,
        savedDrawerOpen: false,
        searchOverlay: { ...state.searchOverlay, open: false },
      };
    }

    case "CLOSE_DETAIL": {
      if (state.detailBottleKey === null) return state;
      return { ...state, detailBottleKey: null };
    }

    case "CLOSE_ALL_SHEETS": {
      if (
        !state.openDropdown &&
        !state.storeSheetOpen &&
        !state.storePickerCleared &&
        !state.styleSheetOpen &&
        !state.savedDrawerOpen &&
        !state.searchOverlay.open &&
        state.detailBottleKey === null
      ) {
        return state;
      }
      return {
        ...state,
        openDropdown: null,
        storeSheetOpen: false,
        storePickerCleared: false,
        styleSheetOpen: false,
        savedDrawerOpen: false,
        searchOverlay: { ...state.searchOverlay, open: false },
        detailBottleKey: null,
      };
    }

    case "RESET_PRICE_AND_BONUS": {
      return {
        ...state,
        priceWindow: { min: null, max: null, presetId: "all" },
        bonusMode: "all",
      };
    }

    case "TOGGLE_BASKET": {
      const w = action.wine;
      // Strictly AH-only; NEVER admit non-AH deals or next-week preview prices into today's AH basket
      if (!canAddToAhBasket(w)) return state;
      const nextBasket = new Map(state.basket);
      if (nextBasket.has(w.ah_sku)) {
        nextBasket.delete(w.ah_sku);
      } else {
        nextBasket.set(w.ah_sku, {
          sku: w.ah_sku,
          title: w.title,
          price_eur: w.checkout_price_eur ?? w.price_eur,
          qty: 1,
        });
      }
      return { ...state, basket: nextBasket };
    }

    case "CLEAR_BASKET": {
      if (state.basket.size === 0) return state;
      return { ...state, basket: new Map() };
    }

    case "TOGGLE_SAVED": {
      const w = action.wine;
      const existingKey =
        (action.key && state.savedWines.has(action.key) ? action.key : null) ||
        (w ? findSavedKeyForWine(w, state.savedWines, state.catalog) : null);
      if (existingKey) {
        const next = new Map(state.savedWines);
        next.delete(existingKey);
        return { ...state, savedWines: next };
      }
      const key = action.key || getListingKey(w);
      if (!key) return state;
      const todayNl = action.todayNl || getAmsterdamToday();
      // Always record today's till price for this shop and SKU, whichever week the chart is showing
      const raw = state.catalog.byListingId?.get(key) || w;
      const resolvedToday = raw ? resolveActivePricing(raw, todayNl, "current") : null;
      const next = new Map(state.savedWines);
      next.set(key, {
        key,
        store: raw?.store || w?.store || null,
        sku: raw?.sku != null ? String(raw.sku) : w?.sku != null ? String(w.sku) : null,
        title: raw?.title || w?.title || "",
        wine_type: raw?.wine_type || w?.wine_type || null,
        product_url: raw?.product_url || raw?.ah_url || w?.buy_url || null,
        saved_price_eur: getSavedTillPrice(resolvedToday || w),
        saved_at: todayNl,
      });
      return { ...state, savedWines: next };
    }

    case "CLEAR_SAVED": {
      if (state.savedWines.size === 0) return state;
      return { ...state, savedWines: new Map() };
    }

    default:
      return state;
  }
}

export function getChartStructureKey(state, vm) {
  const storesKey = [...state.selectedStores].sort().join(",");
  const countriesKey = [...(state.selectedCountries || [])].sort().join(",");
  const regionsKey = [...(state.selectedRegions || [])].sort().join(",");
  const grapesKey = [...(state.selectedGrapes || [])].sort().join(",");
  const savedKey =
    state.savedWines && state.savedWines.size > 0
      ? [...state.savedWines.keys()].sort().join(",")
      : "";
  return [
    state.wineType,
    state.styleId,
    state.bonusMode,
    storesKey,
    countriesKey,
    regionsKey,
    grapesKey,
    savedKey,
    state.catalog.version,
    vm.axisMaxPrice,
    vm.axisClamped ? "c" : "u",
    vm.axisMinRating,
    vm.axisMinClamped ? "mc" : "mu",
    vm.axisMaxRating,
  ].join("|");
}

export function needsExtraStores(storeSet) {
  for (const id of storeSet) {
    if (getStoreMeta(id).group !== "supermarket") return true;
  }
  return false;
}
