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

import { PRICE_PRESETS, STORES, getStoreMeta } from "./core.js";

const STORAGE_KEY_STORES = "albertwine_selected_stores_v1";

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

export function createInitialState(persistedStores = null) {
  const initialSaved = Array.isArray(persistedStores) && persistedStores.length ? persistedStores : null;
  return {
    catalog: {
      wines: [],
      bySku: new Map(),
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
    detailBottleKey: null,
    basket: new Map(), // ah_sku (number) -> { sku, title, price_eur, qty }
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
      const nextBySku = new Map(state.catalog.bySku);
      const nextWines = [...state.catalog.wines];
      let added = 0;
      for (const w of incoming) {
        const key = String(w.sku);
        if (nextBySku.has(key)) continue;
        nextBySku.set(key, w);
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
          bySku: nextBySku,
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
      const next = new Set(state.selectedCountries);
      if (action.checked) next.add(val);
      else next.delete(val);
      return { ...state, selectedCountries: next };
    }

    case "SELECT_ONLY_COUNTRY": {
      const val = String(action.country || "").trim();
      if (!val) return state;
      return { ...state, selectedCountries: new Set([val]) };
    }

    case "RESET_COUNTRIES": {
      if (state.selectedCountries.size === 0) return state;
      return { ...state, selectedCountries: new Set() };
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
        state.selectedGrapes.size === 0
      ) {
        return state;
      }
      return {
        ...state,
        styleId: "all",
        selectedCountries: new Set(),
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
      // Strictly AH-only; NEVER admit next-week preview prices into today's AH basket
      if (!w || !w.ah_sku || w.is_next_week_preview) return state;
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

    default:
      return state;
  }
}

export function getChartStructureKey(state, vm) {
  const storesKey = [...state.selectedStores].sort().join(",");
  const countriesKey = [...(state.selectedCountries || [])].sort().join(",");
  const grapesKey = [...(state.selectedGrapes || [])].sort().join(",");
  return [
    state.wineType,
    state.styleId,
    state.bonusMode,
    storesKey,
    countriesKey,
    grapesKey,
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
