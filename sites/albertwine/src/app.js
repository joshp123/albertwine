/**
 * Thin UI controller for Albert Wine driven by:
 * - explicit finite state machine (`state.js`)
 * - cached single-source-of-truth domain model (`core.js`)
 * - HiDPI Canvas + SVG band chart (`chart.js`)
 */

import {
  LOG_MIN_PRICE,
  PRICE_PRESETS,
  STORE_GROUPS,
  STORES,
  WINE_TYPES,
  canAddToAhBasket,
  findBetterAlternative,
  formatStore,
  formatStoreShort,
  formatVolume,
  getCachedSavedSummary,
  getCachedViewModel,
  getDisplayStoreMeta,
  getListingKey,
  getOriginParts,
  getStoreMeta,
  isSavedWineCheaperNow,
  isValidVolume,
  isWineSaved,
  parseRegionKey,
  resolveActivePricing,
  searchAllWines,
} from "./core.js";
import {
  createInitialState,
  getChartStructureKey,
  loadPersistedSaved,
  loadPersistedStores,
  needsExtraStores,
  persistSavedWines,
  persistSelectedStores,
  reduce,
  safeHttpUrl,
} from "./state.js";
import { createBandChart } from "../shared/chart.js";
import {
  formatCountryRegionTriggerValue,
  formatFacetTriggerValue,
  renderFacetPanel,
  renderTreeFacetPanel,
} from "../shared/picker.js";
import {
  buildChartLegendHtml,
  buildClusterItemInnerHtml,
  buildDesktopRowInnerHtml,
  buildDrawerKvHtml,
  buildHeartBtnHtml,
  buildMobileCardInnerHtml,
  buildOriginMetaHtml,
  buildSavedDrawerItemInnerHtml,
  buildSearchItemInnerHtml,
  escapeHtml,
  formatReviewsShort,
  getBottlePlaceholder,
  renderBetterAlt,
} from "../shared/render.js";

const $ = (id) => document.getElementById(id);
const reviewsText = (n) => `${formatReviewsShort(n)} reviews`;

let appState = createInitialState(loadPersistedStores(), loadPersistedSaved());
let lastSavedSummary = null;
let lastVm = null;
let lastListedBasket = null;
let lastChartKey = "";
let lastStoreDomKey = "";
const ALL_EXTRA_BUCKETS = ["red", "white", "rose", "sparkling", "other"];
const loadedExtraBuckets = new Set();
const extraBucketPromises = new Map();
let supermarketsFailed = false;
let chart = null;
let currentHoverKey = null;
let lastTriggerEl = null;
let activeClusterBottles = null;
let editingHandleWhich = null;
let countrySearch = "";
let countryExpanded = false;
const expandedCountries = new Set();
const expandedCountryRegions = new Set();
let grapeSearch = "";
let grapeExpanded = false;
let confirmingClearSaved = false;

function wineOriginParts(w) {
  const { location, grape } = getOriginParts(w);
  const parts = [];
  if (location) parts.push({ text: location });
  if (grape) parts.push({ text: grape, className: "origin-grape" });
  return parts;
}

function closeTransientPopovers() {
  activeClusterBottles = null;
  cancelInlineHandleEdit();
}

function dispatch(action) {
  const prevStores = appState.selectedStores;
  const prevSaved = appState.savedWines;
  const next = reduce(appState, action);
  if (next === appState) return;
  appState = next;
  // Loading wines also sets the shops. Only a choice the visitor made is worth remembering.
  if (action.type !== "CATALOG_MERGED" && appState.selectedStores !== prevStores) {
    persistSelectedStores(appState.selectedStores);
  }
  if (appState.savedWines !== prevSaved) {
    persistSavedWines(appState.savedWines);
    confirmingClearSaved = false;
  }
  if (!appState.savedDrawerOpen) {
    confirmingClearSaved = false;
  }
  render();
}

function setHoverKey(nextKey) {
  const normalized = nextKey ? String(nextKey) : null;
  if (normalized === currentHoverKey) return;
  if (currentHoverKey) {
    const prevRow = $("wine-tbody")?.querySelector(`tr[data-sku="${CSS.escape(currentHoverKey)}"]`);
    if (prevRow) prevRow.classList.remove("is-highlighted");
  }
  currentHoverKey = normalized;
  if (currentHoverKey) {
    const nextRow = $("wine-tbody")?.querySelector(`tr[data-sku="${CSS.escape(currentHoverKey)}"]`);
    if (nextRow) nextRow.classList.add("is-highlighted");
  }
  chart?.setHoveredKey(currentHoverKey);
}

async function fetchJson(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

async function fetchExtraBucket(bucket) {
  if (loadedExtraBuckets.has(bucket)) return;
  let promise = extraBucketPromises.get(bucket);
  if (!promise) {
    promise = fetchJson(`./data/wines-extra-${bucket}.json`)
      .then((data) => {
        extraBucketPromises.delete(bucket);
        loadedExtraBuckets.add(bucket);
        const allLoaded = ALL_EXTRA_BUCKETS.every((b) => loadedExtraBuckets.has(b));
        dispatch({
          type: "CATALOG_MERGED",
          wines: data.wines || [],
          extraLoaded: allLoaded,
          extraStatus: extraBucketPromises.size > 0 ? "loading" : "loaded",
          extraError: null,
        });
        renderDesktopSearchResults();
        renderMobileSearchResults();
      })
      .catch((err) => {
        extraBucketPromises.delete(bucket);
        throw err;
      });
    extraBucketPromises.set(bucket, promise);
  }
  await promise;
}

async function ensureExtraWinesLoaded({ all = false, wineType = appState.wineType } = {}) {
  const targets = all ? ALL_EXTRA_BUCKETS : [ALL_EXTRA_BUCKETS.includes(wineType) ? wineType : "other"];
  const missing = targets.filter((b) => !loadedExtraBuckets.has(b));
  if (!missing.length) return;
  dispatch({ type: "EXTRA_LOAD_STATE", status: "loading", error: null });
  try {
    await Promise.all(missing.map(fetchExtraBucket));
  } catch (err) {
    dispatch({
      type: "EXTRA_LOAD_STATE",
      status: "error",
      error: `Could not load wholesale and specialist shops (${err.message || "network error"}).`,
    });
  }
}

async function loadSupermarketWines() {
  supermarketsFailed = false;
  try {
    const { wines } = await fetchJson("./data/wines-supermarkets.json");
    dispatch({ type: "CATALOG_MERGED", wines, superLoaded: true });
  } catch (err) {
    console.error(err);
    supermarketsFailed = true;
    render();
  }
}

function formatPriceRange(vm) {
  if (vm.isUnboundedMin && vm.isUnboundedMax) return "all prices";
  const euros = (v) => `€${Number.isInteger(v) ? v : v.toFixed(2)}`;
  if (vm.isUnboundedMin) return `under ${euros(vm.effMax)}`;
  if (vm.isUnboundedMax) return `${euros(vm.effMin)}+`;
  return `${euros(vm.effMin)}–${euros(vm.effMax)}`;
}

function formatShortDate(isoDate) {
  if (!isoDate) return "";
  const d = new Date(`${isoDate}T12:00:00Z`);
  if (Number.isNaN(d.getTime())) return isoDate;
  return d.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" });
}

function formatShortWeekday(isoDate) {
  if (!isoDate) return "";
  const d = new Date(`${isoDate}T12:00:00Z`);
  if (Number.isNaN(d.getTime())) return isoDate;
  return d.toLocaleDateString("en-GB", { weekday: "short" });
}

function showStylePopover(anchorEl, text) {
  const pop = $("style-popover");
  if (!text) return;
  pop.textContent = text;
  pop.hidden = false;
  const r = anchorEl.getBoundingClientRect();
  const pw = pop.offsetWidth || 280;
  const left = Math.max(12, Math.min(window.innerWidth - pw - 12, r.left));
  const top =
    r.bottom + 8 + pop.offsetHeight > window.innerHeight ? r.top - pop.offsetHeight - 8 : r.bottom + 8;
  pop.style.left = `${left}px`;
  pop.style.top = `${top}px`;
}

function hideStylePopover() {
  $("style-popover").hidden = true;
}

function isMobileViewport() {
  return window.matchMedia("(max-width: 720px)").matches;
}

/* ============================================================
   Option 1: Inline handle pill editor
   ============================================================ */
function openInlineHandleEdit(which, box) {
  const input = $("handle-inline-input");
  if (!input || !lastVm) return;
  editingHandleWhich = which;
  const curVal =
    which === "min"
      ? appState.priceWindow.min == null
        ? 0
        : appState.priceWindow.min
      : appState.priceWindow.max == null
        ? Math.round(lastVm.axisMaxPrice)
        : appState.priceWindow.max;
  input.value = String(curVal);
  input.dataset.openedValue = input.value;
  input.style.left = `${Math.max(4, Math.round(box.left - 4))}px`;
  input.style.top = `${Math.round(box.top - 2)}px`;
  input.style.width = `${Math.max(52, Math.round(box.width))}px`;
  input.hidden = false;
  input.focus();
  input.select();
}

function commitInlineHandleEdit() {
  const input = $("handle-inline-input");
  if (!editingHandleWhich || !input || input.hidden) return;
  const which = editingHandleWhich;
  editingHandleWhich = null;
  const str = input.value.trim();
  input.hidden = true;
  if (str === input.dataset.openedValue) return;
  const maxCap = lastVm?.maxUniversePrice || 100;
  const num = str === "" ? null : Number(str);
  if (num !== null && !Number.isFinite(num)) return;

  if (which === "min") {
    const nextMin = num === null || num <= LOG_MIN_PRICE + 0.4 ? null : Math.min(maxCap - 1, num);
    dispatch({
      type: "SET_PRICE_CUSTOM",
      min: nextMin,
      max: appState.priceWindow.max,
      changedWhich: "min",
    });
  } else {
    const nextMax = num === null || num >= maxCap - 0.5 ? null : Math.max(LOG_MIN_PRICE + 1, num);
    dispatch({
      type: "SET_PRICE_CUSTOM",
      min: appState.priceWindow.min,
      max: nextMax,
      changedWhich: "max",
    });
  }
}

function cancelInlineHandleEdit() {
  const input = $("handle-inline-input");
  editingHandleWhich = null;
  if (input) input.hidden = true;
}

/* ============================================================
   Topbar wine-type tabs (with live counts on desktop & mobile)
   ============================================================ */
function renderTypeNav(vm) {
  const nav = $("type-nav");
  if (!nav.dataset.hydrated) {
    nav.innerHTML = "";
    nav.dataset.hydrated = "1";
    for (const t of WINE_TYPES) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "type-btn";
      btn.dataset.wineType = t.id;
      btn.setAttribute("role", "tab");
      btn.innerHTML = `<span class="tab-label-row"><span class="tab-dot ${t.dotClass}"></span><span>${escapeHtml(t.label)}</span></span><span class="type-count">0</span>`;
      btn.addEventListener("click", () => {
        dispatch({ type: "SET_WINE_TYPE", wineType: t.id });
        if (needsExtraStores(appState.selectedStores)) {
          ensureExtraWinesLoaded({ wineType: t.id });
        }
      });
      nav.appendChild(btn);
    }
  }

  const summarySuperTotals = appState.catalog.summary?.supermarket_type_totals || null;
  const summaryAllTotals = appState.catalog.summary?.all_shops_type_totals || null;
  const availableIds = appState.catalog.availableStores;
  const superAvail = STORES.filter((s) => s.group === "supermarket" && availableIds.includes(s.id)).map(
    (s) => s.id
  );
  const noFacets =
    appState.selectedCountries.size === 0 &&
    appState.selectedRegions.size === 0 &&
    appState.selectedGrapes.size === 0;
  const allShops = availableIds.length > 0 && appState.selectedStores.size === availableIds.length;
  const withExtraStores = needsExtraStores(appState.selectedStores);
  const exactDefaultSupers =
    !appState.catalog.superLoaded &&
    noFacets &&
    summarySuperTotals &&
    superAvail.length > 0 &&
    appState.selectedStores.size === superAvail.length &&
    superAvail.every((id) => appState.selectedStores.has(id));

  for (const btn of nav.querySelectorAll(".type-btn")) {
    const id = btn.dataset.wineType;
    const isAct = appState.wineType === id;
    btn.classList.toggle("active", isAct);
    btn.setAttribute("aria-selected", String(isAct));
    const cntEl = btn.querySelector(".type-count");
    let displayCnt = vm.countsByType[id] || 0;
    if (exactDefaultSupers) {
      displayCnt = summarySuperTotals[id] ?? displayCnt;
    } else if (withExtraStores && !loadedExtraBuckets.has(id)) {
      // This tab's wholesale and specialist wines download when it's opened, so
      // counting what's here would show the supermarkets alone.
      displayCnt = allShops && noFacets ? summaryAllTotals?.[id] : null;
    }
    if (cntEl) cntEl.textContent = displayCnt?.toLocaleString("en-US") ?? "";
  }
}

/* ============================================================
   Unified Filter Pickers: Flavour, Country, Grape
   ============================================================ */
function renderFlavourPicker(vm) {
  const isSet = appState.styleId !== "all";
  const btn = $("flavour-dropdown-btn");
  const valEl = $("flavour-dropdown-value");
  const panel = $("flavour-dropdown-panel");
  const isOpen = appState.openDropdown === "flavour";

  valEl.textContent = isSet ? vm.activeStyleDef.label : "Any";
  btn.classList.toggle("is-set", isSet);
  btn.classList.toggle("is-any", !isSet);
  btn.setAttribute("aria-expanded", String(isOpen));

  panel.hidden = !isOpen;
  panel.setAttribute("aria-modal", String(isOpen && isMobileViewport()));
  if (!isOpen) return;

  panel.textContent = "";
  const sheetHead = document.createElement("div");
  sheetHead.className = "store-dd-sheet-head";
  sheetHead.innerHTML = `<span class="store-dd-sheet-title">Choose flavour</span>`;
  const doneBtn = document.createElement("button");
  doneBtn.type = "button";
  doneBtn.className = "sheet-done-btn";
  doneBtn.textContent = "Done";
  doneBtn.addEventListener("click", () => closeActiveModalAndRestoreFocus());
  sheetHead.appendChild(doneBtn);
  panel.appendChild(sheetHead);

  const body = document.createElement("div");
  body.className = "store-dd-body";
  const section = document.createElement("div");
  section.className = "store-dd-group";
  const head = document.createElement("div");
  head.className = "store-dd-group-head";
  head.innerHTML = `<span class="store-dd-group-title">Flavour</span>`;
  section.appendChild(head);

  const list = document.createElement("div");
  list.className = "store-dd-list";
  for (const def of vm.styleDefs) {
    const optBtn = document.createElement("button");
    optBtn.type = "button";
    const active = appState.styleId === def.id;
    optBtn.className = `flavour-opt${active ? " is-active" : ""}`;
    const labelText = def.id === "all" ? "Any" : def.label;
    optBtn.innerHTML = `
      <div class="flavour-opt-top">
        <span>${escapeHtml(labelText)}</span>
        <span class="store-dd-count">${(vm.styleCounts[def.id] || 0).toLocaleString("en-US")}</span>
      </div>
      <div class="flavour-opt-desc">${escapeHtml(def.description)}</div>
    `;
    optBtn.addEventListener("click", () => {
      dispatch({ type: "SET_STYLE", styleId: def.id });
    });
    list.appendChild(optBtn);
  }
  section.appendChild(list);
  body.appendChild(section);
  panel.appendChild(body);
}

function renderCountryPicker(vm) {
  const isSet = appState.selectedCountries.size > 0 || appState.selectedRegions.size > 0;
  const btn = $("country-dropdown-btn");
  const valEl = $("country-dropdown-value");
  const panel = $("country-dropdown-panel");
  const isOpen = appState.openDropdown === "country";

  valEl.textContent = formatCountryRegionTriggerValue(
    appState.selectedCountries,
    appState.selectedRegions
  );
  btn.classList.toggle("is-set", isSet);
  btn.classList.toggle("is-any", !isSet);
  btn.setAttribute("aria-expanded", String(isOpen));

  panel.hidden = !isOpen;
  panel.setAttribute("aria-modal", String(isOpen && isMobileViewport()));
  if (!isOpen) return;

  renderTreeFacetPanel(panel, {
    title: "Country & region",
    groupTitle: "Country & region",
    searchPlaceholder: "Search country or region...",
    options: vm.countryOptions,
    selectedCountries: appState.selectedCountries,
    selectedRegions: appState.selectedRegions,
    searchQuery: countrySearch,
    expanded: countryExpanded,
    expandedCountries,
    expandedRegionLists: expandedCountryRegions,
    initialLimit: 12,
    regionLimit: 8,
    isMobile: isMobileViewport(),
    onSearchChange: (q) => {
      countrySearch = q;
      renderCountryPicker(lastVm || vm);
    },
    onToggleExpanded: (next) => {
      countryExpanded = next;
      renderCountryPicker(lastVm || vm);
    },
    onToggleCountryExpand: (country) => {
      if (expandedCountries.has(country)) expandedCountries.delete(country);
      else expandedCountries.add(country);
      renderCountryPicker(lastVm || vm);
    },
    onToggleCountryRegionsExpanded: (country) => {
      if (expandedCountryRegions.has(country)) expandedCountryRegions.delete(country);
      else expandedCountryRegions.add(country);
      renderCountryPicker(lastVm || vm);
    },
    onToggleCountry: (country, checked) => dispatch({ type: "TOGGLE_COUNTRY", country, checked }),
    onToggleRegion: (country, region, checked, siblingRegions) =>
      dispatch({ type: "TOGGLE_REGION", country, region, checked, siblingRegions }),
    onReset: () => dispatch({ type: "RESET_COUNTRIES" }),
    onDone: () => closeActiveModalAndRestoreFocus(),
  });
}

function renderGrapePicker(vm) {
  const isSet = appState.selectedGrapes.size > 0;
  const btn = $("grape-dropdown-btn");
  const valEl = $("grape-dropdown-value");
  const panel = $("grape-dropdown-panel");
  const isOpen = appState.openDropdown === "grape";

  valEl.textContent = formatFacetTriggerValue(appState.selectedGrapes, { plural: "grapes" });
  btn.classList.toggle("is-set", isSet);
  btn.classList.toggle("is-any", !isSet);
  btn.setAttribute("aria-expanded", String(isOpen));

  panel.hidden = !isOpen;
  panel.setAttribute("aria-modal", String(isOpen && isMobileViewport()));
  if (!isOpen) return;

  renderFacetPanel(panel, {
    title: "Choose grape",
    groupTitle: "Grape",
    anyLabel: "Any grape",
    searchPlaceholder: "Search grape...",
    options: vm.grapeOptions,
    selected: appState.selectedGrapes,
    searchQuery: grapeSearch,
    expanded: grapeExpanded,
    initialLimit: 12,
    isMobile: isMobileViewport(),
    onSearchChange: (q) => {
      grapeSearch = q;
      renderGrapePicker(lastVm || vm);
    },
    onToggleExpanded: (next) => {
      grapeExpanded = next;
      renderGrapePicker(lastVm || vm);
    },
    onToggleValue: (grape, checked) => dispatch({ type: "TOGGLE_GRAPE", grape, checked }),
    onSelectOnly: (grape) => dispatch({ type: "SELECT_ONLY_GRAPE", grape }),
    onReset: () => dispatch({ type: "RESET_GRAPES" }),
    onDone: () => closeActiveModalAndRestoreFocus(),
  });
}

/* ============================================================
   Shop picker (stable DOM rows — never resets scrollTop!)
   ============================================================ */
function formatShopTriggerLabel(availableIds) {
  const sel = appState.selectedStores;
  const activeAvail = availableIds.filter((id) => sel.has(id));
  if (!activeAvail.length) return "Choose shops";
  if (availableIds.length > 0 && activeAvail.length === availableIds.length) {
    return "All shops";
  }

  const groupIds = (groupId) =>
    STORES.filter((s) => s.group === groupId && availableIds.includes(s.id)).map((s) => s.id);
  const superIds = groupIds("supermarket");
  const wholesaleIds = groupIds("wholesale");
  const specialistIds = groupIds("specialist");

  const fullGroup = (ids) => ids.length > 0 && ids.every((id) => sel.has(id));
  const anyGroup = (ids) => ids.some((id) => sel.has(id));

  const hasSuper = fullGroup(superIds);
  const hasWholesale = fullGroup(wholesaleIds);
  const hasSpecialists = fullGroup(specialistIds);
  const onlyFullGroups =
    (!anyGroup(superIds) || hasSuper) &&
    (!anyGroup(wholesaleIds) || hasWholesale) &&
    (!anyGroup(specialistIds) || hasSpecialists);

  if (onlyFullGroups) {
    if (hasSuper && !hasWholesale && !hasSpecialists) return "Supermarkets";
    if (!hasSuper && hasWholesale && !hasSpecialists) return "Wholesale";
    if (!hasSuper && !hasWholesale && hasSpecialists) return "Specialists";
    if (hasSuper && hasWholesale && !hasSpecialists) return "Supermarkets + wholesale";
    if (hasSuper && !hasWholesale && hasSpecialists) return "Supermarkets + specialists";
    if (!hasSuper && hasWholesale && hasSpecialists) return "Wholesale + specialists";
  }

  if (activeAvail.length === 1) {
    return getStoreMeta(activeAvail[0]).label;
  }
  return `${activeAvail.length} shops`;
}

function buildStorePanelDom(panel, availableStores) {
  panel.innerHTML = "";

  const sheetHead = document.createElement("div");
  sheetHead.className = "store-dd-sheet-head";
  sheetHead.innerHTML = `<span class="store-dd-sheet-title">Choose shops</span>`;
  const doneBtn = document.createElement("button");
  doneBtn.type = "button";
  doneBtn.className = "sheet-done-btn";
  doneBtn.id = "store-dd-done-btn";
  doneBtn.textContent = "Done";
  doneBtn.addEventListener("click", () => dispatch({ type: "SET_STORE_SHEET_OPEN", open: false }));
  sheetHead.appendChild(doneBtn);
  panel.appendChild(sheetHead);

  const presetsRow = document.createElement("div");
  presetsRow.className = "store-dd-presets";
  const superBtn = document.createElement("button");
  superBtn.type = "button";
  superBtn.className = "store-dd-preset-btn";
  superBtn.id = "store-dd-preset-super";
  superBtn.textContent = "Supermarkets";
  superBtn.addEventListener("click", () => dispatch({ type: "SELECT_SUPERMARKETS" }));

  const allBtn = document.createElement("button");
  allBtn.type = "button";
  allBtn.className = "store-dd-preset-btn";
  allBtn.id = "store-dd-preset-all";
  allBtn.textContent = "All shops";
  allBtn.addEventListener("click", async () => {
    dispatch({ type: "SELECT_ALL_STORES" });
    await ensureExtraWinesLoaded();
  });

  const clearBtn = document.createElement("button");
  clearBtn.type = "button";
  clearBtn.className = "store-dd-preset-btn";
  clearBtn.id = "store-dd-clear-btn";
  clearBtn.textContent = "Clear";
  clearBtn.addEventListener("click", () => dispatch({ type: "CLEAR_STORE_PICKER" }));

  presetsRow.append(superBtn, allBtn, clearBtn);
  panel.appendChild(presetsRow);

  const hintBar = document.createElement("div");
  hintBar.className = "store-dd-hint";
  hintBar.id = "store-dd-hint";
  hintBar.textContent = "Select at least one shop";
  hintBar.hidden = true;
  panel.appendChild(hintBar);

  const statusBar = document.createElement("div");
  statusBar.className = "store-dd-status";
  statusBar.id = "store-dd-status";
  statusBar.hidden = true;
  panel.appendChild(statusBar);

  const body = document.createElement("div");
  body.className = "store-dd-body";

  for (const grp of STORE_GROUPS) {
    const grpStores = availableStores.filter((s) => s.group === grp.id);
    if (!grpStores.length) continue;

    const section = document.createElement("div");
    section.className = "store-dd-group";
    section.dataset.groupId = grp.id;

    const head = document.createElement("div");
    head.className = "store-dd-group-head";
    head.innerHTML = `<span class="store-dd-group-title">${escapeHtml(grp.label)}</span>`;
    const toggleBtn = document.createElement("button");
    toggleBtn.type = "button";
    toggleBtn.className = "store-dd-group-toggle";
    toggleBtn.dataset.groupToggle = grp.id;
    toggleBtn.addEventListener("click", async () => {
      dispatch({ type: "TOGGLE_STORE_GROUP", groupId: grp.id });
      if (needsExtraStores(appState.selectedStores)) {
        await ensureExtraWinesLoaded();
      }
    });
    head.appendChild(toggleBtn);
    section.appendChild(head);

    const list = document.createElement("div");
    list.className = "store-dd-list";
    for (const s of grpStores) {
      const row = document.createElement("div");
      row.className = "store-dd-opt";
      row.dataset.storeId = s.id;
      row.innerHTML = `
        <label class="store-dd-check">
          <input type="checkbox" />
          <span class="store-dd-name">${escapeHtml(s.label)}</span>
        </label>
        <button type="button" class="store-dd-only" aria-label="Select only ${escapeHtml(s.label)}">Only</button>
        <span class="store-dd-count">0</span>
      `;
      const cb = row.querySelector("input");
      cb.addEventListener("change", async () => {
        dispatch({ type: "TOGGLE_STORE", storeId: s.id, checked: cb.checked });
        if (cb.checked && s.group !== "supermarket") {
          await ensureExtraWinesLoaded();
        }
      });
      const onlyBtn = row.querySelector(".store-dd-only");
      onlyBtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        dispatch({ type: "SELECT_ONLY_STORE", storeId: s.id });
        if (s.group !== "supermarket") {
          await ensureExtraWinesLoaded();
        }
      });
      list.appendChild(row);
    }
    section.appendChild(list);
    body.appendChild(section);
  }
  panel.appendChild(body);

  const foot = document.createElement("div");
  foot.className = "store-dd-foot";
  foot.id = "store-dd-foot";
  panel.appendChild(foot);
}

function renderStorePicker(vm) {
  const panel = $("store-dropdown-panel");
  const availableIds = appState.catalog.availableStores;
  const availableStores = STORES.filter((s) => availableIds.includes(s.id));
  const summary = appState.catalog.summary;

  const scopeLabel = formatShopTriggerLabel(availableIds);
  const superAvailIds = availableStores.filter((s) => s.group === "supermarket").map((s) => s.id);
  const isCleared = Boolean(appState.storePickerCleared);
  const isExactSupers =
    !isCleared &&
    superAvailIds.length > 0 &&
    appState.selectedStores.size === superAvailIds.length &&
    superAvailIds.every((id) => appState.selectedStores.has(id));
  const storeBtn = $("store-dropdown-btn");
  $("store-dropdown-value").textContent = scopeLabel;
  storeBtn.classList.toggle("is-set", availableIds.length > 0 && !isExactSupers);
  storeBtn.setAttribute("aria-expanded", String(appState.storeSheetOpen));

  const domKey = availableIds.join(",");
  if (domKey !== lastStoreDomKey) {
    lastStoreDomKey = domKey;
    buildStorePanelDom(panel, availableStores);
  }

  panel.hidden = !appState.storeSheetOpen;
  panel.setAttribute("aria-modal", String(appState.storeSheetOpen && isMobileViewport()));

  const errBanner = $("extra-error-banner");
  const extraStatus = appState.catalog.extraStatus;
  const extraFailed = extraStatus === "error" && needsExtraStores(appState.selectedStores);
  errBanner.hidden = !supermarketsFailed && !extraFailed;
  $("extra-error-text").textContent = supermarketsFailed
    ? "Could not load all supermarket wines."
    : appState.catalog.extraError;

  const statusBar = $("store-dd-status");
  if (statusBar) {
    if (extraStatus === "loading") {
      statusBar.hidden = false;
      statusBar.innerHTML = `<span>Loading wholesale &amp; specialist shops...</span>`;
    } else if (extraStatus === "error") {
      statusBar.hidden = false;
      statusBar.innerHTML = `<span>Failed to load extra shops.</span>`;
      const retryBtn = document.createElement("button");
      retryBtn.type = "button";
      retryBtn.className = "btn-quiet";
      retryBtn.textContent = "Retry";
      retryBtn.addEventListener("click", () => ensureExtraWinesLoaded());
      statusBar.appendChild(retryBtn);
    } else {
      statusBar.hidden = true;
      statusBar.innerHTML = "";
    }
  }

  const hintBar = $("store-dd-hint");
  if (hintBar) hintBar.hidden = !isCleared;
  const doneBtn = $("store-dd-done-btn");
  if (doneBtn) doneBtn.disabled = isCleared;

  const isExactAll =
    !isCleared && availableIds.length > 0 && appState.selectedStores.size === availableIds.length;
  $("store-dd-preset-super")?.classList.toggle("is-active", isExactSupers);
  $("store-dd-preset-all")?.classList.toggle("is-active", isExactAll);
  $("store-dd-clear-btn")?.classList.toggle("is-active", isCleared);

  const hasContentFilters =
    appState.styleId !== "all" ||
    appState.selectedCountries.size > 0 ||
    appState.selectedRegions.size > 0 ||
    appState.selectedGrapes.size > 0;
  const allCountsForType = summary?.store_eligible_counts?.[appState.wineType] || {};

  for (const grp of STORE_GROUPS) {
    const grpStores = availableStores.filter((s) => s.group === grp.id);
    if (!grpStores.length) continue;
    const toggleBtn = panel.querySelector(`[data-group-toggle="${grp.id}"]`);
    if (!toggleBtn) continue;
    const grpAllOn = !isCleared && grpStores.every((s) => appState.selectedStores.has(s.id));
    toggleBtn.hidden = false;
    toggleBtn.textContent = grpAllOn ? "None" : "All";
  }

  for (const s of availableStores) {
    const row = panel.querySelector(`.store-dd-opt[data-store-id="${s.id}"]`);
    if (!row) continue;
    const checked = !isCleared && appState.selectedStores.has(s.id);
    const isLastChecked = checked && appState.selectedStores.size <= 1;
    const isLoadedForStore =
      s.group === "supermarket" ? appState.catalog.superLoaded : loadedExtraBuckets.has(appState.wineType);
    const cnt =
      isLoadedForStore || hasContentFilters ? vm.storeCounts[s.id] : (allCountsForType[s.id] ?? 0);

    row.classList.toggle("is-checked", checked);
    const cb = row.querySelector("input");
    if (cb) {
      cb.checked = checked;
      cb.disabled = isLastChecked;
    }
    const onlyBtn = row.querySelector(".store-dd-only");
    if (onlyBtn) onlyBtn.hidden = isLastChecked;
    const cntEl = row.querySelector(".store-dd-count");
    if (cntEl) cntEl.textContent = cnt.toLocaleString("en-US");
  }

  const foot = $("store-dd-foot");
  if (foot && summary?.total_distinct_rated) {
    foot.textContent = `${summary.total_distinct_rated.toLocaleString("en-US")} rated wines across supermarkets, wholesale & specialists`;
  }
}

/* ============================================================
   Chart legend (with live counts) + clean separated summary
   ============================================================ */
function renderLegendAndSummary(vm) {
  const legend = $("chart-legend");

  let savedInViewCount = 0;
  let savedCheaperInViewCount = 0;
  if (appState.savedWines.size > 0) {
    for (const w of vm.universe) {
      if (isWineSaved(w, appState.savedWines, appState.catalog)) {
        savedInViewCount += 1;
        if (isSavedWineCheaperNow(w, appState.savedWines, appState.catalog)) {
          savedCheaperInViewCount += 1;
        }
      }
    }
  }

  legend.innerHTML = buildChartLegendHtml({
    topCount: vm.tableRows.length,
    offerCount: vm.listedBonusCount,
    offerLabel: "Bonus",
    notBestValueCount: vm.lowerRatedCount,
    savedCount: savedInViewCount,
    savedCheaperCount: savedCheaperInViewCount,
    savedCheaperLabel: appState.bonusMode === "next_week" ? "Cheaper next week" : "Cheaper now",
  });

  const availableIds = appState.catalog.availableStores;
  const allShopsSelected =
    availableIds.length > 0 && appState.selectedStores.size === availableIds.length;
  const superAvailIds = STORES.filter(
    (s) => s.group === "supermarket" && availableIds.includes(s.id)
  ).map((s) => s.id);
  const exactSupersSelected =
    superAvailIds.length > 0 &&
    appState.selectedStores.size === superAvailIds.length &&
    superAvailIds.every((id) => appState.selectedStores.has(id));
  const totalAllShops = appState.catalog.summary?.total_distinct_rated || 0;
  const rangeTxt = formatPriceRange(vm);

  const summaryEl = $("chart-summary");
  summaryEl.innerHTML = "";
  const nTop = vm.tableRows.length;
  const nBudget = vm.inBudgetTotal.toLocaleString("en-US");

  const topSpan = document.createElement("span");
  topSpan.className = "summary-stat";
  topSpan.innerHTML = `<strong>${nTop}</strong> top picks`;
  summaryEl.appendChild(topSpan);

  if (!(vm.isUnboundedMin && vm.isUnboundedMax)) {
    const budgetSpan = document.createElement("span");
    budgetSpan.className = "summary-stat";
    budgetSpan.innerHTML = `<strong>${nBudget}</strong> ${escapeHtml(rangeTxt)}`;
    summaryEl.appendChild(budgetSpan);
  }

  const scopeLink = document.createElement("button");
  scopeLink.type = "button";
  scopeLink.className = "chart-scale-link";
  if (allShopsSelected) {
    scopeLink.textContent = "Supermarkets only";
    scopeLink.addEventListener("click", () => dispatch({ type: "SELECT_SUPERMARKETS" }));
  } else {
    const label = exactSupersSelected ? "Include wholesale & specialists" : "All shops";
    scopeLink.textContent = `${label} (${totalAllShops.toLocaleString("en-US")})`;
    scopeLink.addEventListener("click", async () => {
      dispatch({ type: "SELECT_ALL_STORES" });
      await ensureExtraWinesLoaded();
    });
  }
  summaryEl.appendChild(scopeLink);

  // Mobile list header count (separate flex items, zero middots)
  $("mobile-list-count").innerHTML =
    `<span class="m-count-stat"><strong>${nTop}</strong> top picks</span>` +
    (vm.isUnboundedMin && vm.isUnboundedMax
      ? ""
      : `<span class="m-count-stat"><strong>${nBudget}</strong> ${escapeHtml(rangeTxt)}</span>`);
}

/* ============================================================
   Price & Bonus Controls
   ============================================================ */
function renderPriceAndBonusControls(vm) {
  const wrap = $("preset-group");
  const activeId = appState.priceWindow.presetId;

  if (!wrap.dataset.hydrated || wrap.children.length !== PRICE_PRESETS.length) {
    wrap.innerHTML = "";
    wrap.dataset.hydrated = "1";
    for (const p of PRICE_PRESETS) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "seg-btn";
      btn.dataset.presetId = p.id;
      btn.textContent = p.label;
      btn.addEventListener("click", () => {
        dispatch({ type: "SET_PRICE_PRESET", presetId: p.id });
      });
      wrap.appendChild(btn);
    }
  }

  for (const btn of wrap.querySelectorAll(".seg-btn")) {
    const isAct = btn.dataset.presetId === activeId;
    btn.classList.toggle("active", isAct);
    btn.setAttribute("aria-pressed", String(isAct));
  }

  for (const btn of document.querySelectorAll("#bonus-group .seg-btn")) {
    const isAct = btn.dataset.bonus === appState.bonusMode;
    btn.classList.toggle("active", isAct);
    btn.setAttribute("aria-pressed", String(isAct));
  }

  const previewBanner = $("next-week-banner");
  if (appState.bonusMode === "next_week") {
    const startLabel = vm.nextWeekStartDate ? ` from ${formatShortDate(vm.nextWeekStartDate)}` : "";
    $("next-week-banner-text").textContent =
      `Previewing next week's Bonus prices${startLabel}.`;
    previewBanner.hidden = false;
  } else {
    previewBanner.hidden = true;
  }
}

function renderSortHeaders() {
  for (const id of ["sort-rating", "mobile-sort-rating"]) {
    const el = $(id);
    if (!el) continue;
    el.classList.toggle("is-active", appState.sortBy === "rating");
    el.textContent = appState.sortBy === "rating" ? "Vivino ↓" : "Vivino";
  }
  for (const id of ["sort-price", "mobile-sort-price"]) {
    const el = $(id);
    if (!el) continue;
    el.classList.toggle("is-active", appState.sortBy === "price");
    el.textContent = appState.sortBy === "price" ? "Price ↑" : "Price";
  }
}

/* ============================================================
   Typed row/price model builders (rendered by sites/shared/render.js)
   ============================================================ */
function formatCardOfferNote(w, cardPrice) {
  if (w?.promo_eligibility === "GALL_CARD") {
    return w.store === "ah"
      ? `€${cardPrice.toFixed(2)} online at AH with linked Gall & Gall Premium card`
      : `€${cardPrice.toFixed(2)} with Gall & Gall Premium card`;
  }
  return `€${cardPrice.toFixed(2)} with loyalty card`;
}

function formatCardOfferBadge(w, cardPrice) {
  if (w?.promo_eligibility === "GALL_CARD") {
    return `€${cardPrice.toFixed(2)} Gall card`;
  }
  return `€${cardPrice.toFixed(2)} card`;
}

function winePriceModel(
  w,
  { useCheckoutPrice = false, dropFromPrice = null, compactDrawer = false } = {}
) {
  const price = useCheckoutPrice ? (w.checkout_price_eur ?? w.price_eur) : w.price_eur;
  const promoWas = useCheckoutPrice ? (w.checkout_price_was_eur ?? null) : (w.price_was_eur ?? null);
  const priceWas = dropFromPrice != null ? dropFromPrice : promoWas;
  const cardPrice = useCheckoutPrice
    ? (w.checkout_card_price_eur ?? null)
    : (w.card_price_eur ?? null);
  const multibuyEff = useCheckoutPrice
    ? (w.checkout_multibuy_effective_unit_eur ?? null)
    : (w.multibuy_effective_unit_eur ?? null);
  const upcomingPrice = w.upcoming_bonus
    ? useCheckoutPrice
      ? (w.upcoming_bonus.checkout_price_eur ?? w.upcoming_bonus.price_eur)
      : w.upcoming_bonus.price_eur
    : null;
  const pct = promoWas ? Math.round((1 - price / promoWas) * 100) : null;
  const sizeNote =
    !compactDrawer && w.is_non_standard_size
      ? useCheckoutPrice
        ? `${w.size_badge} (€${w.price_eur.toFixed(2)}/750 ml)`
        : `€${w.checkout_price_eur.toFixed(2)} for ${w.size_badge}`
      : null;

  return {
    currency: "€",
    price,
    priceWas,
    unitSuffix: !useCheckoutPrice && w.is_non_standard_size ? "/750 ml" : "",
    pillText: pct != null ? `Bonus −${pct}%` : null,
    extraNote: compactDrawer
      ? null
      : promoWas && w.is_next_week_preview && w.upcoming_bonus?.start_date
        ? `From ${formatShortWeekday(w.upcoming_bonus.start_date)}`
        : promoWas && w.is_online_only_offer
          ? "Online only"
          : null,
    multibuyDesc: w.multibuy_desc,
    multibuyEffNote:
      !compactDrawer &&
      !promoWas &&
      w.is_multibuy &&
      multibuyEff &&
      !String(w.multibuy_desc || "").includes("€")
        ? `€${multibuyEff.toFixed(2)} each`
        : null,
    cardTag:
      dropFromPrice == null && !promoWas && !w.is_multibuy && cardPrice
        ? compactDrawer
          ? formatCardOfferBadge(w, cardPrice)
          : formatCardOfferNote(w, cardPrice)
        : null,
    subNote:
      dropFromPrice == null &&
      !promoWas &&
      !w.is_multibuy &&
      !cardPrice &&
      w.upcoming_bonus &&
      upcomingPrice != null
        ? `From ${formatShortWeekday(w.upcoming_bonus.start_date)} €${upcomingPrice.toFixed(2)}`
        : null,
    sizeNote,
  };
}

function wineOtherStores(w) {
  return (w.otherStores || []).map((o) => ({
    shortLabel: getDisplayStoreMeta(o).shortLabel,
    price: o.price_eur,
  }));
}

function buyCellHtml(w, { includeHeart = true, includeBasket = true, tableSlots = false } = {}) {
  const sm = getDisplayStoreMeta(w);
  const href = safeHttpUrl(w.buy_url);
  const isHamersma = Boolean(href && href.includes("degrotehamersma.nl"));
  const label = isHamersma ? "Hamersma review ↗" : sm.buyLabel;
  const link = href
    ? `<a class="buy-link${isHamersma ? " buy-link-muted" : ""}" href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)}</a>`
    : `<span class="cell-muted">${escapeHtml(sm.shortLabel)}</span>`;
  const savedKey = getListingKey(w);
  const isSaved = isWineSaved(w, appState.savedWines, appState.catalog);
  const heart = includeHeart && savedKey
    ? buildHeartBtnHtml({ saved: isSaved, savedKey, title: w.title })
    : "";
  const canBasket = includeBasket && canAddToAhBasket(w);
  const inBasket = canBasket && appState.basket.has(w.ah_sku);
  const basketSlot = canBasket
    ? `<button type="button" class="basket-add-btn${inBasket ? " in-basket" : ""}" data-ah-sku="${w.ah_sku}" aria-label="${inBasket ? "Remove from AH basket" : "Add to AH basket"}" title="${inBasket ? "Remove from AH basket" : "Add to AH basket"}">${inBasket ? "✓" : "+"}</button>`
    : tableSlots
      ? `<span class="basket-slot-spacer" aria-hidden="true"></span>`
      : "";
  return `<div class="buy-cell${tableSlots ? " buy-cell-slots" : ""}">${link}${basketSlot}${heart}</div>`;
}

/* ============================================================
   Table & Mobile Cards
   ============================================================ */
function renderTableAndMobile(vm) {
  const tbody = $("wine-tbody");
  const mlist = $("mobile-list");
  const empty = $("empty-state");
  const tableEl = $("wine-table");

  tbody.innerHTML = "";
  mlist.innerHTML = "";

  if (!vm.tableRows.length) {
    tableEl.hidden = true;
    mlist.hidden = true;
    empty.hidden = false;
    const rangeTxt = formatPriceRange(vm);
    const resetBtn = $("reset-range-btn");
    const hasContentFilters =
      appState.styleId !== "all" ||
      appState.selectedCountries.size > 0 ||
      appState.selectedRegions.size > 0 ||
      appState.selectedGrapes.size > 0;
    if (!vm.universe.length && hasContentFilters) {
      resetBtn.dataset.action = "clear_filters";
      $("empty-msg").textContent =
        `No ${WINE_TYPES.find((t) => t.id === appState.wineType).plural} match these filters.`;
      resetBtn.textContent = "Clear filters";
    } else if (vm.dominatedBy) {
      resetBtn.dataset.action = "all_prices";
      $("empty-msg").textContent =
        `No bottle (${rangeTxt}) beats ${vm.dominatedBy.title} (${formatStore(vm.dominatedBy)}, ${vm.dominatedBy.rating.toFixed(1)}★ at €${vm.dominatedBy.price_eur.toFixed(2)}).`;
      resetBtn.textContent = "Show all prices";
    } else {
      resetBtn.dataset.action = "all_prices";
      $("empty-msg").textContent = `No top picks in this price range (${rangeTxt}).`;
      resetBtn.textContent = "Show all prices";
    }
    return;
  }

  tableEl.hidden = false;
  mlist.hidden = false;
  empty.hidden = true;

  for (const w of vm.tableRows) {
    const originParts = wineOriginParts(w);
    const sm = getDisplayStoreMeta(w);
    const detailKey = getListingKey(w);
    const priceModel = winePriceModel(w);
    const otherStores = wineOtherStores(w);
    const desktopBuyHtml = buyCellHtml(w, { tableSlots: true });
    const mobileBuyHtml = buyCellHtml(w);

    const tr = document.createElement("tr");
    if (currentHoverKey === detailKey) tr.classList.add("is-highlighted");
    tr.dataset.sku = detailKey;
    tr.innerHTML = buildDesktopRowInnerHtml({
      imageUrl: w.image_url,
      title: w.title,
      originParts,
      styleLabel: w.styleInfo.label,
      styleHasHint: Boolean(w.styleInfo.description),
      storeLabel: sm.label,
      otherStores,
      currency: "€",
      ratingText: w.rating.toFixed(1),
      reviewsText: reviewsText(w.ratings_count),
      priceModel,
      buyHtml: desktopBuyHtml,
    });

    const styleEl = tr.querySelector(".style-hint");
    if (styleEl && w.styleInfo.description) {
      styleEl.addEventListener("pointerenter", (e) => {
        if (e.pointerType !== "touch") showStylePopover(styleEl, w.styleInfo.description);
      });
      styleEl.addEventListener("pointerleave", hideStylePopover);
      styleEl.addEventListener("focus", () => showStylePopover(styleEl, w.styleInfo.description));
      styleEl.addEventListener("blur", hideStylePopover);
      styleEl.addEventListener("click", (e) => {
        e.stopPropagation();
        showStylePopover(styleEl, w.styleInfo.description);
      });
    }
    tr.querySelector(".buy-link")?.addEventListener("click", (e) => e.stopPropagation());
    tr.querySelector(".basket-add-btn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      dispatch({ type: "TOGGLE_BASKET", wine: w });
    });
    tr.querySelector(".heart-btn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      dispatch({ type: "TOGGLE_SAVED", wine: w });
    });
    tr.addEventListener("pointerenter", () => setHoverKey(detailKey));
    tr.addEventListener("pointerleave", () => setHoverKey(null));
    tr.addEventListener("click", () => openDetail(detailKey, tr));
    tbody.appendChild(tr);

    const mr = document.createElement("article");
    mr.className = "m-row";
    mr.dataset.sku = detailKey;
    mr.innerHTML = buildMobileCardInnerHtml({
      imageUrl: w.image_url,
      title: w.title,
      originParts,
      styleLabel: w.styleInfo.label,
      storeLabel: sm.label,
      otherStores,
      currency: "€",
      ratingText: w.rating.toFixed(1),
      reviewsShortText: reviewsText(w.ratings_count),
      priceModel,
      buyHtml: mobileBuyHtml,
    });
    mr.querySelector(".buy-link")?.addEventListener("click", (e) => e.stopPropagation());
    mr.querySelector(".basket-add-btn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      dispatch({ type: "TOGGLE_BASKET", wine: w });
    });
    mr.querySelector(".heart-btn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      dispatch({ type: "TOGGLE_SAVED", wine: w });
    });
    mr.addEventListener("click", () => openDetail(detailKey, mr));
    mlist.appendChild(mr);
  }
}

/* ============================================================
   Cluster Picker Sheet (for tapping multi-bottle chart markers)
   ============================================================ */
function openClusterSheet(bottles) {
  closeTransientPopovers();
  activeClusterBottles = bottles;
  render();
  requestAnimationFrame(() => $("cluster-sheet-close")?.focus());
}

function renderClusterSheet() {
  const panel = $("cluster-sheet-panel");
  if (!activeClusterBottles || !activeClusterBottles.length) {
    panel.hidden = true;
    return;
  }
  const lead = activeClusterBottles[0];
  const samePrice = activeClusterBottles.every(
    (b) => Math.abs(b.price_eur - lead.price_eur) <= 0.05
  );
  const sameRating = activeClusterBottles.every(
    (b) => b.rating.toFixed(1) === lead.rating.toFixed(1)
  );
  $("cluster-sheet-title").textContent =
    samePrice && sameRating
      ? `${activeClusterBottles.length} wines at €${lead.price_eur.toFixed(2)} (${lead.rating.toFixed(1)}★)`
      : `${activeClusterBottles.length} wines near €${lead.price_eur.toFixed(2)}`;
  const list = $("cluster-sheet-list");
  list.innerHTML = "";
  for (const w of activeClusterBottles) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "cluster-item";
    const pillText = w.price_was_eur
      ? `Bonus −${Math.round((1 - w.price_eur / w.price_was_eur) * 100)}%`
      : null;
    const isSaved = isWineSaved(w, appState.savedWines, appState.catalog);
    btn.innerHTML = buildClusterItemInnerHtml({
      imageUrl: w.image_url,
      title: w.title,
      storeLabel: formatStore(w),
      ratingSummary: `${w.rating.toFixed(1)}★ (${formatReviewsShort(w.ratings_count)})`,
      priceText: `€${w.price_eur.toFixed(2)}`,
      pillText,
      saved: isSaved,
    });
    btn.addEventListener("click", () => {
      activeClusterBottles = null;
      openDetail(getListingKey(w));
    });
    list.appendChild(btn);
  }
  panel.hidden = false;
}

/* ============================================================
   AH Basket Dock
   ============================================================ */
function renderBasketDock() {
  const dock = $("basket-dock");
  let totalQty = 0;
  let totalEur = 0;
  const params = [];
  for (const item of appState.basket.values()) {
    totalQty += item.qty;
    totalEur += item.price_eur * item.qty;
    params.push(`p=${item.sku}:${item.qty}`);
  }
  if (totalQty === 0) {
    dock.hidden = true;
    document.body.classList.remove("has-basket-dock");
    return;
  }
  dock.hidden = false;
  document.body.classList.add("has-basket-dock");
  $("basket-count-label").textContent = `${totalQty} AH ${totalQty === 1 ? "bottle" : "bottles"}`;
  $("basket-total-label").textContent = `€${totalEur.toFixed(2)}`;
  const goLink = $("basket-go-link");
  goLink.href = `https://www.ah.nl/mijnlijst/add-multiple?${params.join("&")}`;
  goLink.textContent = `Add ${totalQty === 1 ? "to" : `all ${totalQty} to`} AH basket ↗`;
}

/* ============================================================
   Search (Desktop dropdown + Mobile full-screen overlay)
   ============================================================ */
function buildSearchItemsDom(container, query, onPick) {
  const trimmed = (query || "").trim();
  if (trimmed.length < 2) {
    container.innerHTML = "";
    return { count: 0, shown: false };
  }
  const hits = searchAllWines(appState.catalog.wines, trimmed, appState.selectedStores);
  container.innerHTML = "";
  if (!hits.length) {
    const empty = document.createElement("div");
    empty.className = "search-empty";
    empty.textContent = `No bottles found for "${trimmed}".`;
    container.appendChild(empty);
    return { count: 0, shown: true };
  }
  for (const rawW of hits) {
    const w = resolveActivePricing(rawW, undefined, appState.bonusMode);
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "search-item";
    const ratingTxt = `${w.rating.toFixed(1)}★ (${formatReviewsShort(w.ratings_count)})`;
    const priceDisplay = w.is_non_standard_size
      ? `€${w.checkout_price_eur.toFixed(2)} (€${w.price_eur.toFixed(2)}/750 ml)`
      : `€${w.price_eur.toFixed(2)}`;
    btn.innerHTML = buildSearchItemInnerHtml({
      title: w.title,
      primaryMeta: formatStore(w),
      secondaryMeta: formatVolume(w.volume_ml, w.is_box),
      priceText: priceDisplay,
      ratingText: ratingTxt,
    });
    btn.addEventListener("click", () => onPick(rawW));
    container.appendChild(btn);
  }
  return { count: hits.length, shown: true };
}

function renderDesktopSearchResults() {
  const input = $("desktop-search");
  const clearBtn = $("desktop-search-clear");
  const box = $("desktop-search-results");
  if (!input || !box) return;
  const q = input.value;
  clearBtn.hidden = !q;

  if (q.trim().length < 2) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }

  const listWrap = document.createElement("div");
  const { count } = buildSearchItemsDom(listWrap, q, (rawW) => {
    box.hidden = true;
    input.blur();
    openDetail(getListingKey(rawW), input);
  });

  box.innerHTML = "";
  const meta = document.createElement("div");
  meta.className = "search-meta-bar";
  meta.textContent = count === 0 ? "No bottles found" : `${count} ${count === 1 ? "result" : "results"}`;
  box.append(meta, listWrap);
  box.hidden = false;
}

function renderMobileSearchResults() {
  const overlay = $("search-overlay");
  const input = $("mobile-search-input");
  const clearBtn = $("mobile-search-clear");
  const meta = $("mobile-search-meta");
  const list = $("mobile-search-results");
  const mobileBtn = $("mobile-search-btn");

  overlay.hidden = !appState.searchOverlay.open;
  mobileBtn.setAttribute("aria-expanded", String(appState.searchOverlay.open));
  if (!appState.searchOverlay.open) return;

  if (document.activeElement !== input) {
    input.value = appState.searchOverlay.query;
  }
  const q = appState.searchOverlay.query;
  clearBtn.hidden = !q;

  if (q.trim().length < 2) {
    meta.textContent = "Type at least 2 characters to search across all shops";
    list.innerHTML = "";
    return;
  }

  const { count } = buildSearchItemsDom(list, q, (rawW) => {
    input.blur();
    openDetail(getListingKey(rawW), mobileBtn);
  });
  meta.textContent = count === 0 ? "No bottles found" : `${count} ${count === 1 ? "result" : "results"}`;
}

/* ============================================================
   Bottle detail drawer / bottom sheet
   ============================================================ */
function openDetail(skuKey, triggerEl = null) {
  if (triggerEl) lastTriggerEl = triggerEl;
  closeTransientPopovers();
  dispatch({ type: "OPEN_DETAIL", key: skuKey });
  requestAnimationFrame(() => $("drawer-close")?.focus());
}

function closeActiveModalAndRestoreFocus() {
  closeTransientPopovers();
  dispatch({ type: "CLOSE_ALL_SHEETS" });
  render();
  if (lastTriggerEl && typeof lastTriggerEl.focus === "function") {
    lastTriggerEl.focus();
  }
  lastTriggerEl = null;
}

function renderDetailDrawer(vm) {
  const drawer = $("detail-drawer");
  if (!appState.detailBottleKey) {
    drawer.hidden = true;
    return;
  }
  chart?.hideTooltip();

  const vmPoint = vm.universe.find((u) => getListingKey(u) === appState.detailBottleKey);
  const rawBase = appState.catalog.byListingId?.get(appState.detailBottleKey);
  const w = vmPoint || (rawBase ? resolveActivePricing(rawBase, undefined, appState.bonusMode) : null);
  if (!w) {
    drawer.hidden = true;
    return;
  }

  const placeholder = getBottlePlaceholder();
  const dImg = $("drawer-img");
  dImg.referrerPolicy = "no-referrer";
  dImg.onerror = () => {
    dImg.onerror = null;
    dImg.src = placeholder;
  };
  dImg.src = safeHttpUrl(w.image_url) || placeholder;
  dImg.alt = "";
  $("drawer-title").textContent = w.title;
  const subEl = $("drawer-sub");
  subEl.classList.add("meta-row");
  subEl.innerHTML = buildOriginMetaHtml(wineOriginParts(w));

  let valueNote = "";
  let altBottle = null;
  if (vmPoint) {
    if (vmPoint.inBand) {
      valueNote = "Top pick for this price";
    } else if (
      vm.minTopPickRating != null &&
      w.rating < vm.minTopPickRating &&
      (vmPoint.frontierRating <= 0 || vmPoint.gap <= 0.15 + 1e-9)
    ) {
      valueNote = `Below ${vm.minTopPickRating.toFixed(1)}★ top-pick minimum`;
      altBottle = findBetterAlternative(vmPoint, vm);
    } else {
      valueNote = `${vmPoint.gap.toFixed(1)}★ below best wine at €${w.price_eur.toFixed(2)} (${vmPoint.frontierRating.toFixed(1)}★)`;
      altBottle = findBetterAlternative(vmPoint, vm);
    }
  } else if (!isValidVolume(w)) {
    valueNote = "Not plotted (outside 375 ml to 3 L box range)";
  } else if (w.ratings_count < 100) {
    valueNote = "Not plotted (under 100 Vivino reviews)";
  } else if (!appState.selectedStores.has(w.store)) {
    valueNote = `Sold at ${formatStore(w)} (currently unchecked in Shops)`;
  } else if (
    appState.styleId !== "all" ||
    appState.selectedCountries.size > 0 ||
    appState.selectedRegions.size > 0 ||
    appState.selectedGrapes.size > 0
  ) {
    valueNote = "Hidden by active filters";
  } else {
    valueNote = "Not plotted on chart";
  }

  renderBetterAlt(
    $("drawer-alt"),
    altBottle
      ? {
          isCheaper: altBottle.price_eur < vmPoint.price_eur,
          title: altBottle.title,
          storeShort: getDisplayStoreMeta(altBottle).shortLabel,
          priceText: `€${altBottle.price_eur.toFixed(2)}`,
          ratingText: `${altBottle.rating.toFixed(1)}★`,
          onOpen: () => dispatch({ type: "OPEN_DETAIL", key: getListingKey(altBottle) }),
        }
      : null
  );

  const tillPrice = w.checkout_price_eur ?? w.price_eur;
  const tillWas = w.checkout_price_was_eur ?? w.price_was_eur;
  const tillCard = w.checkout_card_price_eur ?? w.card_price_eur;
  const tillMbEff = w.checkout_multibuy_effective_unit_eur ?? w.multibuy_effective_unit_eur;
  const tillUp = w.upcoming_bonus
    ? (w.upcoming_bonus.checkout_price_eur ?? w.upcoming_bonus.price_eur)
    : null;
  const per750Note = w.is_non_standard_size
    ? ` for ${w.size_badge} (€${w.price_eur.toFixed(2)}/750 ml)`
    : "";
  const bonusEndNote =
    tillWas && !w.is_next_week_preview && w.bonus_end_date
      ? `, until ${formatShortDate(w.bonus_end_date)}`
      : "";
  const priceNote =
    (w.is_next_week_preview && tillWas && w.upcoming_bonus
      ? `€${tillPrice.toFixed(2)} Bonus from ${formatShortWeekday(w.upcoming_bonus.start_date)} (regular €${tillWas.toFixed(2)})`
      : tillWas
        ? w.is_online_only_offer
          ? `€${tillPrice.toFixed(2)} Bonus (was €${tillWas.toFixed(2)}, online only${bonusEndNote})`
          : `€${tillPrice.toFixed(2)} Bonus (was €${tillWas.toFixed(2)}${bonusEndNote})`
        : w.is_multibuy && w.multibuy_desc
          ? `€${tillPrice.toFixed(2)} single (${w.multibuy_desc}${tillMbEff && !String(w.multibuy_desc).includes("€") ? `, €${tillMbEff.toFixed(2)} each` : ""})`
          : tillCard
            ? `€${tillPrice.toFixed(2)} (${formatCardOfferNote(w, tillCard)})`
            : w.upcoming_bonus && tillUp != null
              ? `€${tillPrice.toFixed(2)} (€${tillUp.toFixed(2)} from ${formatShortWeekday(w.upcoming_bonus.start_date)})`
              : `€${tillPrice.toFixed(2)}`) + per750Note;

  const cleanSize = formatVolume(w.volume_ml, w.is_box);
  const kvRows = [
    ["Vivino rating", `${w.rating.toFixed(1)}★ (${reviewsText(w.ratings_count)})`],
    ["Price", priceNote],
    ["Value", valueNote],
    ["Shop", formatStore(w)],
  ];
  if (w.store === "makro") kvRows.push(["In-store shopping", "Makro card required"]);
  if (w.online_min_order_qty > 1) {
    kvRows.push(["Online order", `Minimum quantity ${w.online_min_order_qty}`]);
  }
  kvRows.push(["Bottle size", cleanSize]);
  if (w.taste_note) kvRows.push(["Taste note", w.taste_note]);
  if (w.vivino_name && w.vivino_name.toLowerCase() !== (w.title || "").toLowerCase()) {
    kvRows.push(["Vivino name", w.vivino_name]);
  }
  if (Array.isArray(w.grapes) && w.grapes.length) {
    kvRows.push(["Grapes", w.grapes.join(", ")]);
  }

  $("drawer-kv").innerHTML = buildDrawerKvHtml(kvRows);

  const otherWrap = $("drawer-other-stores");
  const otherBody = $("drawer-other-stores-body");
  if (otherWrap && otherBody) {
    if (w.otherStores && w.otherStores.length) {
      otherWrap.hidden = false;
      otherBody.textContent = "";
      for (const o of w.otherStores) {
        const oKey = getListingKey(o);
        const oSm = getDisplayStoreMeta(o);
        const oBuy = safeHttpUrl(o.buy_url);
        const oIsHamersma = Boolean(oBuy && oBuy.includes("degrotehamersma.nl"));
        const tr = document.createElement("tr");
        if (oKey) tr.dataset.listingKey = oKey;

        const tdShop = document.createElement("td");
        if (oBuy) {
          const a = document.createElement("a");
          a.className = `buy-link${oIsHamersma ? " buy-link-muted" : ""}`;
          a.href = oBuy;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          a.textContent = oIsHamersma ? `${oSm.label} (Hamersma)` : oSm.label;
          tdShop.appendChild(a);
        } else {
          tdShop.textContent = oSm.label;
        }

        const p = o.checkout_price_eur ?? o.price_eur;
        const was = o.checkout_price_was_eur ?? o.price_was_eur;
        const cp = o.checkout_card_price_eur ?? o.card_price_eur;
        const up = o.upcoming_bonus
          ? (o.upcoming_bonus.checkout_price_eur ?? o.upcoming_bonus.price_eur)
          : null;

        const tdPrice = document.createElement("td");
        tdPrice.className = "num";
        const priceLine = document.createElement("div");
        priceLine.className = "price-line";
        if (was && was > p + 0.005) {
          const sWas = document.createElement("span");
          sWas.className = "price-was";
          sWas.textContent = `€${was.toFixed(2)}`;
          priceLine.appendChild(sWas);
        }
        const sCur = document.createElement("span");
        sCur.textContent = `€${p.toFixed(2)}`;
        priceLine.appendChild(sCur);
        tdPrice.appendChild(priceLine);

        if (was && was > p + 0.005) {
          const pct = Math.round((1 - p / was) * 100);
          const sub = document.createElement("div");
          sub.className = "price-sub";
          const pill = document.createElement("span");
          pill.className = "bonus-pill";
          pill.textContent = pct >= 5 ? `Bonus −${pct}%` : "Bonus";
          sub.appendChild(pill);
          tdPrice.appendChild(sub);
          if (o.is_next_week_preview && o.upcoming_bonus?.start_date) {
            const note = document.createElement("div");
            note.className = "price-note";
            note.textContent = `From ${formatShortWeekday(o.upcoming_bonus.start_date)}`;
            tdPrice.appendChild(note);
          }
        } else if (o.is_multibuy && o.multibuy_desc) {
          const sub = document.createElement("div");
          sub.className = "price-sub";
          const tag = document.createElement("span");
          tag.className = "neutral-tag";
          tag.textContent = o.multibuy_desc;
          sub.appendChild(tag);
          tdPrice.appendChild(sub);
        } else if (cp) {
          const note = document.createElement("div");
          note.className = "price-note";
          note.textContent = formatCardOfferBadge(o, cp);
          tdPrice.appendChild(note);
        } else if (up != null && o.upcoming_bonus?.start_date) {
          const note = document.createElement("div");
          note.className = "price-note";
          note.textContent = `€${up.toFixed(2)} from ${formatShortWeekday(o.upcoming_bonus.start_date)}`;
          tdPrice.appendChild(note);
        }

        const tdSave = document.createElement("td");
        tdSave.className = "num pack-save-cell";
        if (oKey) {
          tdSave.innerHTML = buildHeartBtnHtml({
            saved: isWineSaved(o, appState.savedWines, appState.catalog),
            savedKey: oKey,
            title: `${o.title || w.title} (${oSm.label})`,
            itemNoun: "wine",
          });
          tdSave.querySelector(".heart-btn")?.addEventListener("click", (e) => {
            e.stopPropagation();
            dispatch({ type: "TOGGLE_SAVED", wine: o });
          });
        }

        tr.append(tdShop, tdPrice, tdSave);
        otherBody.appendChild(tr);
      }
    } else {
      otherWrap.hidden = true;
      otherBody.textContent = "";
    }
  }

  const basketBtn = $("drawer-basket-btn");
  if (canAddToAhBasket(w)) {
    const inBasket = appState.basket.has(w.ah_sku);
    basketBtn.hidden = false;
    basketBtn.classList.toggle("in-basket", inBasket);
    basketBtn.textContent = inBasket ? "✓ In AH basket (remove)" : "+ Add to AH basket";
    basketBtn.onclick = () => dispatch({ type: "TOGGLE_BASKET", wine: w });
  } else {
    basketBtn.hidden = true;
    basketBtn.onclick = null;
  }

  const buyLink = $("drawer-buy-link");
  const sm = getDisplayStoreMeta(w);
  const safeBuy = safeHttpUrl(w.buy_url);
  const isHamersma = Boolean(safeBuy && safeBuy.includes("degrotehamersma.nl"));
  buyLink.href = safeBuy || "#";
  buyLink.textContent = isHamersma
    ? "Read review on Hamersma ↗"
    : `Open on ${sm.label} ↗`;
  buyLink.hidden = !safeBuy;

  const vivLink = $("drawer-vivino-link");
  vivLink.href = `https://www.vivino.com/w/${w.vivino_wine_id}`;

  const saveBtn = $("drawer-save-btn");
  const saveLabel = $("drawer-save-label");
  const savedKey = getListingKey(w);
  const isSaved = isWineSaved(w, appState.savedWines, appState.catalog);
  if (saveBtn && savedKey) {
    saveBtn.hidden = false;
    saveBtn.classList.toggle("is-saved", isSaved);
    saveBtn.setAttribute("aria-pressed", String(isSaved));
    if (saveLabel) saveLabel.textContent = isSaved ? "Saved" : "Save";
    saveBtn.onclick = () => dispatch({ type: "TOGGLE_SAVED", wine: w });
  } else if (saveBtn) {
    saveBtn.hidden = true;
    saveBtn.onclick = null;
  }

  drawer.hidden = false;
}

/* ============================================================
   Saved wines topbar button & slide-over drawer / bottom sheet
   ============================================================ */
function renderSavedNavAndDrawer(savedSummary) {
  const total = savedSummary.totalCount;
  const cheaperNow = savedSummary.cheaperNowCount;
  const isOpen = appState.savedDrawerOpen;

  const ariaSummary =
    total === 0
      ? "Saved wines"
      : cheaperNow > 0
        ? `${total} saved wines, ${cheaperNow} cheaper now`
        : `${total} saved wines`;

  const dBtn = $("saved-nav-btn-desktop");
  const dLabel = $("saved-nav-label-desktop");
  const dCount = $("saved-nav-count-desktop");
  const dDeal = $("saved-nav-deal-desktop");
  if (dBtn) {
    dBtn.classList.toggle("has-saved", total > 0);
    dBtn.classList.toggle("is-active", isOpen);
    dBtn.setAttribute("aria-expanded", String(isOpen));
    dBtn.setAttribute("aria-label", ariaSummary);
    if (dLabel) dLabel.hidden = total > 0;
    if (dCount) {
      dCount.hidden = total === 0;
      dCount.textContent = `${total} saved`;
    }
    if (dDeal) {
      dDeal.hidden = cheaperNow === 0;
      dDeal.textContent = `${cheaperNow} cheaper`;
    }
  }

  const mBtn = $("saved-nav-btn-mobile");
  const mLabel = $("saved-nav-label-mobile");
  const mCount = $("saved-nav-count-mobile");
  const mDeal = $("saved-nav-deal-mobile");
  if (mBtn) {
    mBtn.classList.toggle("has-saved", total > 0);
    mBtn.classList.toggle("is-active", isOpen);
    mBtn.setAttribute("aria-expanded", String(isOpen));
    mBtn.setAttribute("aria-label", ariaSummary);
    if (mLabel) mLabel.hidden = total > 0;
    if (mCount) {
      mCount.hidden = total === 0;
      mCount.textContent = cheaperNow > 0 ? `${total}` : `${total} saved`;
    }
    if (mDeal) {
      mDeal.hidden = cheaperNow === 0;
      mDeal.textContent = `${cheaperNow} cheaper`;
    }
  }

  const drawer = $("saved-drawer");
  if (!drawer) return;
  if (!isOpen) {
    drawer.hidden = true;
    return;
  }

  const bodyEl = $("saved-drawer-body");
  bodyEl.innerHTML = "";

  if (total === 0) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.innerHTML = "<p>Tap the heart on any wine to save it.</p>";
    bodyEl.appendChild(empty);
    drawer.hidden = false;
    return;
  }

  const sections = [
    {
      title: "Cheaper now",
      showCount: true,
      isBonus: true,
      items: savedSummary.items.filter((it) => it.dealKind === "cheaper_now"),
    },
    {
      title: "Saved",
      showCount: false,
      isBonus: false,
      items: savedSummary.items.filter((it) => it.dealKind !== "cheaper_now"),
    },
  ];

  for (const sec of sections) {
    if (!sec.items.length) continue;
    const secEl = document.createElement("section");
    const headingText = sec.showCount ? `${sec.title} (${sec.items.length})` : sec.title;
    secEl.innerHTML = `<div class="saved-group-head"><span class="saved-group-title${sec.isBonus ? " is-bonus" : ""}">${escapeHtml(headingText)}</span></div>`;
    for (const item of sec.items) {
      const w = item.wine;
      const row = document.createElement("article");
      row.className = "saved-item";
      const title = w?.title || item.meta?.title || item.key;
      const sizeLabel = w?.is_non_standard_size && w.size_badge ? w.size_badge : "";
      const priceModel =
        w && item.inSelectedStores
          ? winePriceModel(w, {
              useCheckoutPrice: true,
              dropFromPrice: item.priceDrop ? item.priceDrop.fromPrice : null,
              compactDrawer: true,
            })
          : null;
      const missingShop = item.meta?.store ? getStoreMeta(item.meta.store) : null;
      const missingShopLoaded =
        !missingShop ||
        (missingShop.group === "supermarket" ? appState.catalog.superLoaded : appState.catalog.extraLoaded);
      const statusNote =
        !item.inSelectedStores && w
          ? `€${(w.checkout_price_eur ?? w.price_eur).toFixed(2)} at ${formatStore(w)} (unchecked in Shops)`
          : !w
            ? missingShop
              ? missingShopLoaded
                ? `No longer listed at ${missingShop.label}`
                : `Not loaded yet (${missingShop.label})`
              : "No longer listed"
            : "";
      const heartHtml = buildHeartBtnHtml({ saved: true, savedKey: item.key, title });
      const buyHtml =
        w && item.inSelectedStores
          ? buyCellHtml(w, { includeHeart: true, includeBasket: true })
          : `<div class="buy-cell">${heartHtml}</div>`;

      row.innerHTML = buildSavedDrawerItemInnerHtml({
        imageUrl: w?.image_url || null,
        title,
        sizeLabel,
        priceModel,
        buyHtml,
        statusNote,
      });

      row.querySelector(".buy-link")?.addEventListener("click", (e) => e.stopPropagation());
      row.querySelector(".basket-add-btn")?.addEventListener("click", (e) => {
        e.stopPropagation();
        if (w) dispatch({ type: "TOGGLE_BASKET", wine: w });
      });
      row.querySelector(".heart-btn")?.addEventListener("click", (e) => {
        e.stopPropagation();
        dispatch({ type: "TOGGLE_SAVED", key: item.key, wine: w });
      });
      if (w) {
        row.addEventListener("click", () => openDetail(getListingKey(w), row));
      }
      secEl.appendChild(row);
    }
    bodyEl.appendChild(secEl);
  }

  const removeRow = document.createElement("div");
  removeRow.className = "saved-remove-row";
  if (!confirmingClearSaved) {
    const removeBtn = document.createElement("button");
    removeBtn.type = "button";
    removeBtn.className = "saved-remove-link";
    removeBtn.id = "saved-clear-btn";
    removeBtn.textContent = "Remove all";
    removeBtn.addEventListener("click", () => {
      confirmingClearSaved = true;
      renderSavedNavAndDrawer(lastSavedSummary || getCachedSavedSummary(appState));
    });
    removeRow.appendChild(removeBtn);
  } else {
    const label = document.createElement("span");
    label.className = "saved-confirm-label";
    label.textContent = `Remove all ${total} saved?`;
    const yesBtn = document.createElement("button");
    yesBtn.type = "button";
    yesBtn.className = "btn-quiet btn-danger-quiet";
    yesBtn.id = "saved-clear-yes";
    yesBtn.textContent = "Remove all";
    yesBtn.addEventListener("click", () => {
      confirmingClearSaved = false;
      dispatch({ type: "CLEAR_SAVED" });
    });
    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "btn-quiet";
    cancelBtn.id = "saved-clear-cancel";
    cancelBtn.textContent = "Cancel";
    cancelBtn.addEventListener("click", () => {
      confirmingClearSaved = false;
      renderSavedNavAndDrawer(lastSavedSummary || getCachedSavedSummary(appState));
    });
    removeRow.append(label, yesBtn, cancelBtn);
  }
  bodyEl.appendChild(removeRow);

  drawer.hidden = false;
}

/* ============================================================
   Shared scrim & body scroll lock
   ============================================================ */
function renderBackdropAndScrollLock() {
  const showScrim =
    Boolean(appState.detailBottleKey) ||
    Boolean(appState.savedDrawerOpen) ||
    Boolean(activeClusterBottles && activeClusterBottles.length) ||
    (Boolean(appState.openDropdown) && isMobileViewport());
  const lockScroll = showScrim || appState.searchOverlay.open;
  $("sheet-scrim").hidden = !showScrim;
  document.body.classList.toggle("is-sheet-open", lockScroll);
}

let pendingDeepLinkWineKey = null;

function syncUrlFromState() {
  if (typeof history === "undefined" || !history.replaceState) return;
  try {
    const params = new URLSearchParams();
    if (appState.wineType && appState.wineType !== "red") params.set("type", appState.wineType);
    if (appState.bonusMode === "next_week") params.set("bonus", "next");
    if (appState.priceWindow.presetId && appState.priceWindow.presetId !== "under8") {
      params.set("price", appState.priceWindow.presetId);
    }
    const availableIds = appState.catalog.availableStores;
    if (availableIds.length > 0 && appState.selectedStores.size === availableIds.length) {
      params.set("shops", "all");
    }
    const activeWine = appState.detailBottleKey || pendingDeepLinkWineKey;
    if (activeWine) params.set("wine", activeWine);
    const qs = params.toString();
    const nextUrl = `${window.location.pathname}${qs ? `?${qs}` : ""}${window.location.hash}`;
    const curUrl = `${window.location.pathname}${window.location.search}${window.location.hash}`;
    if (nextUrl !== curUrl) history.replaceState(null, "", nextUrl);
  } catch {
    // Ignore restricted history APIs
  }
}

/* ============================================================
   Main render pass
   ============================================================ */
function render() {
  document.body.dataset.wineType = appState.wineType;
  const vm = getCachedViewModel(appState);
  const listIsCurrent = vm === lastVm && appState.basket === lastListedBasket;
  lastVm = vm;
  lastListedBasket = appState.basket;
  lastSavedSummary = getCachedSavedSummary(appState);

  renderTypeNav(vm);
  renderSavedNavAndDrawer(lastSavedSummary);
  renderFlavourPicker(vm);
  renderCountryPicker(vm);
  renderGrapePicker(vm);
  renderStorePicker(vm);
  renderPriceAndBonusControls(vm);
  renderSortHeaders();
  renderLegendAndSummary(vm);

  const chartKey = getChartStructureKey(appState, vm);
  if (chartKey !== lastChartKey) {
    lastChartKey = chartKey;
    chart.renderFull(vm, appState);
  } else {
    chart.updateVisuals(appState, vm);
  }

  if (!listIsCurrent) renderTableAndMobile(vm);
  for (const row of document.querySelectorAll("#wine-tbody tr, .m-row")) {
    row.classList.toggle("is-selected", row.dataset.sku === appState.detailBottleKey);
  }
  renderBasketDock();
  renderDetailDrawer(vm);
  renderClusterSheet();
  renderMobileSearchResults();
  renderBackdropAndScrollLock();
  syncUrlFromState();
}

function getActiveModalEl() {
  if (appState.searchOverlay.open) return $("search-overlay");
  if (appState.detailBottleKey) return $("detail-drawer");
  if (appState.savedDrawerOpen) return $("saved-drawer");
  if (activeClusterBottles?.length) return $("cluster-sheet-panel");
  if (appState.openDropdown && isMobileViewport()) {
    const panelIds = {
      flavour: "flavour-dropdown-panel",
      country: "country-dropdown-panel",
      grape: "grape-dropdown-panel",
      store: "store-dropdown-panel",
    };
    return $(panelIds[appState.openDropdown]) || null;
  }
  return null;
}

function handleTabTrap(e) {
  const modal = getActiveModalEl();
  if (!modal) return;
  const focusables = [
    ...modal.querySelectorAll(
      'button:not([disabled]):not([hidden]), a[href]:not([hidden]), input:not([disabled]):not([hidden]), [tabindex]:not([tabindex="-1"])'
    ),
  ].filter((el) => el.offsetParent !== null);
  if (!focusables.length) return;
  const first = focusables[0];
  const last = focusables[focusables.length - 1];
  if (e.shiftKey && document.activeElement === first) {
    e.preventDefault();
    last.focus();
  } else if (!e.shiftKey && document.activeElement === last) {
    e.preventDefault();
    first.focus();
  }
}

/* ============================================================
   Event wiring
   ============================================================ */
function wireEvents() {
  const dropdownBindings = [
    ["flavour", "flavour-dropdown-btn", "flavour-dropdown-panel"],
    ["country", "country-dropdown-btn", "country-dropdown-panel"],
    ["grape", "grape-dropdown-btn", "grape-dropdown-panel"],
    ["store", "store-dropdown-btn", "store-dropdown-panel"],
  ];

  for (const [which, btnId, panelId] of dropdownBindings) {
    $(btnId).addEventListener("click", (e) => {
      e.stopPropagation();
      closeTransientPopovers();
      lastTriggerEl = $(btnId);
      const next = appState.openDropdown === which ? null : which;
      if (next === "country") {
        for (const rk of appState.selectedRegions) {
          const parsed = parseRegionKey(rk);
          if (parsed) expandedCountries.add(parsed.country);
        }
      }
      if (next !== "country") countrySearch = "";
      if (next !== "grape") grapeSearch = "";
      dispatch({ type: "SET_OPEN_DROPDOWN", which: next });
      if (next && isMobileViewport()) {
        requestAnimationFrame(() => $(panelId).querySelector("button, input")?.focus());
      }
    });
    $(panelId).addEventListener("click", (e) => e.stopPropagation());
  }

  $("cluster-sheet-close").addEventListener("click", () => closeActiveModalAndRestoreFocus());
  $("sheet-scrim").addEventListener("click", () => closeActiveModalAndRestoreFocus());
  $("drawer-close").addEventListener("click", () => closeActiveModalAndRestoreFocus());
  $("saved-drawer-close")?.addEventListener("click", () => closeActiveModalAndRestoreFocus());
  for (const id of ["saved-nav-btn-desktop", "saved-nav-btn-mobile"]) {
    $(id)?.addEventListener("click", () => {
      lastTriggerEl = $(id);
      closeTransientPopovers();
      dispatch({ type: "SET_SAVED_DRAWER_OPEN", open: !appState.savedDrawerOpen });
      if (appState.savedDrawerOpen) {
        requestAnimationFrame(() => $("saved-drawer-close")?.focus());
      }
    });
  }
  $("extra-retry-btn").addEventListener("click", () =>
    supermarketsFailed ? loadSupermarketWines() : ensureExtraWinesLoaded()
  );

  // Inline handle pill editor
  const inlineIn = $("handle-inline-input");
  inlineIn.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      commitInlineHandleEdit();
    } else if (e.key === "Escape") {
      e.preventDefault();
      cancelInlineHandleEdit();
    }
  });
  inlineIn.addEventListener("blur", () => commitInlineHandleEdit());

  for (const btn of document.querySelectorAll("#bonus-group .seg-btn")) {
    btn.addEventListener("click", () => {
      dispatch({ type: "SET_BONUS_MODE", bonusMode: btn.dataset.bonus });
    });
  }

  $("next-week-exit-btn").addEventListener("click", () => {
    dispatch({ type: "SET_BONUS_MODE", bonusMode: "current" });
  });

  $("basket-clear-btn").addEventListener("click", () => dispatch({ type: "CLEAR_BASKET" }));

  for (const id of ["sort-rating", "mobile-sort-rating"]) {
    $(id)?.addEventListener("click", () => dispatch({ type: "SET_SORT", sortBy: "rating" }));
  }
  for (const id of ["sort-price", "mobile-sort-price"]) {
    $(id)?.addEventListener("click", () => dispatch({ type: "SET_SORT", sortBy: "price" }));
  }

  $("reset-range-btn").addEventListener("click", () => {
    const act = $("reset-range-btn").dataset.action;
    if (act === "clear_filters") {
      dispatch({ type: "CLEAR_CONTENT_FILTERS" });
    } else {
      dispatch({ type: "SET_PRICE_PRESET", presetId: "all" });
    }
  });

  // Desktop search
  const dInput = $("desktop-search");
  dInput.addEventListener("focus", () => {
    ensureExtraWinesLoaded({ all: true });
    if (dInput.value.trim().length >= 2) renderDesktopSearchResults();
  });
  dInput.addEventListener("input", renderDesktopSearchResults);
  $("desktop-search-clear").addEventListener("click", () => {
    dInput.value = "";
    renderDesktopSearchResults();
    dInput.focus();
  });

  // Mobile full-screen search overlay
  $("mobile-search-btn").addEventListener("click", () => {
    lastTriggerEl = $("mobile-search-btn");
    closeTransientPopovers();
    ensureExtraWinesLoaded({ all: true });
    dispatch({ type: "SET_SEARCH_OVERLAY", open: true });
    requestAnimationFrame(() => $("mobile-search-input")?.focus());
  });
  $("mobile-search-cancel").addEventListener("click", () => {
    $("mobile-search-input").blur();
    dispatch({ type: "SET_SEARCH_OVERLAY", open: false, query: "" });
    lastTriggerEl?.focus?.();
  });
  $("mobile-search-clear").addEventListener("click", () => {
    const mIn = $("mobile-search-input");
    mIn.value = "";
    dispatch({ type: "SET_SEARCH_OVERLAY", query: "" });
    mIn.focus();
  });
  $("mobile-search-input").addEventListener("input", (e) => {
    dispatch({ type: "SET_SEARCH_OVERLAY", query: e.target.value });
  });

  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      hideStylePopover();
      $("desktop-search-results").hidden = true;
      closeActiveModalAndRestoreFocus();
    } else if (e.key === "Tab") {
      handleTabTrap(e);
    }
  });

  window.addEventListener(
    "scroll",
    () => {
      chart?.hideTooltip();
      hideStylePopover();
    },
    { passive: true }
  );

  document.addEventListener("click", (e) => {
    if (!e.target.closest("#desktop-search-wrap")) {
      $("desktop-search-results").hidden = true;
    }
    if (appState.openDropdown && !isMobileViewport() && !e.target.closest(".fx-picker")) {
      countrySearch = "";
      grapeSearch = "";
      dispatch({ type: "SET_OPEN_DROPDOWN", which: null });
    }
    if (!e.target.closest(".style-hint")) {
      hideStylePopover();
    }
  });

  let resizeTimer;
  let drawnWidth = window.innerWidth;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    // Phones also fire this when the address bar slides away, which changes only the height.
    if (window.innerWidth === drawnWidth) return;
    resizeTimer = setTimeout(() => {
      drawnWidth = window.innerWidth;
      lastChartKey = "";
      render();
    }, 120);
  });
}

/* ============================================================
   Bootstrap
   ============================================================ */
async function init() {
  chart = createBandChart({
    svg: $("band-svg"),
    canvas: $("band-canvas"),
    tooltip: $("chart-tooltip"),
    onWindowLive: (nextMin, nextMax) => {
      dispatch({ type: "SET_PRICE_CUSTOM", min: nextMin, max: nextMax });
    },
    onHoverKey: (key) => setHoverKey(key),
    onSelectKey: (key) => openDetail(key),
    onSelectCluster: (bottles) => openClusterSheet(bottles),
    onEditHandlePill: (which, box) => openInlineHandleEdit(which, box),
    options: {
      getKey: (w) => getListingKey(w),
      formatStoreShort,
      getStoreShortLabel: (storeId) => getStoreMeta(storeId).shortLabel,
      isSaved: (w) => isWineSaved(w, appState.savedWines, appState.catalog),
      isSavedBonus: (w) => isSavedWineCheaperNow(w, appState.savedWines, appState.catalog),
    },
  });
  wireEvents();

  const urlParams = new URLSearchParams(window.location.search);
  const urlType = urlParams.get("type");
  const urlBonus = urlParams.get("bonus");
  const urlPrice = urlParams.get("price");
  const urlShops = urlParams.get("shops");
  pendingDeepLinkWineKey = urlParams.get("wine") || null;

  const [{ wines }, summary] = await Promise.all([
    fetchJson("./data/wines-frontier.json"),
    fetchJson("./data/summary.json"),
  ]);
  dispatch({ type: "CATALOG_MERGED", wines, summary });
  if (urlType && WINE_TYPES.some((t) => t.id === urlType)) {
    dispatch({ type: "SET_WINE_TYPE", wineType: urlType });
  }
  if (urlBonus === "next" || urlBonus === "next_week") {
    dispatch({ type: "SET_BONUS_MODE", bonusMode: "next_week" });
  }
  if (urlPrice && PRICE_PRESETS.some((p) => p.id === urlPrice)) {
    dispatch({ type: "SET_PRICE_PRESET", presetId: urlPrice });
  }
  if (urlShops === "all") {
    dispatch({ type: "SELECT_ALL_STORES" });
  }
  if (needsExtraStores(appState.selectedStores)) ensureExtraWinesLoaded();
  await loadSupermarketWines();
  if (pendingDeepLinkWineKey) {
    const key = pendingDeepLinkWineKey;
    pendingDeepLinkWineKey = null;
    if (!appState.catalog.byListingId?.has(key)) {
      await ensureExtraWinesLoaded({ all: true });
    }
    if (appState.catalog.byListingId?.has(key)) {
      dispatch({ type: "OPEN_DETAIL", key });
    } else {
      syncUrlFromState();
    }
  }
}

init().catch((err) => {
  console.error(err);
  $("empty-state").hidden = false;
  $("empty-msg").textContent = `Could not load wine catalogue: ${err.message}`;
  $("reset-range-btn").hidden = true;
});
