/**
 * UI controller for Beerculator (NL + UK) wired to sites/shared/base.css,
 * sites/shared/chart.js, and sites/shared/render.js.
 * Keeps additive drink tabs, multi-select styles, €/unit & £/unit mode, and ?uk=1 country switch,
 * while rendering 1:1 with Albert Wine through the shared typed components.
 */

import {
  BEER_TABS,
  DEFAULT_TAB_IDS,
  STORE_GROUPS,
  STYLE_DEFS,
  clearSavedBeersForCountry,
  computeSavedBeerSummary,
  computeViewModel,
  findBetterAlternative,
  formatShortWeekday,
  getAllStyleKeysForTabs,
  getAxisMeta,
  getCurrencySymbol,
  getDefaultStoreIds,
  getDefaultStyleKeys,
  getDefaultStyleKeysForTabs,
  getPackListingKey,
  getStoreMeta,
  getStoresForCountry,
  getStyleMeta,
  isPackSaved,
  isSavedBeerCheaperNow,
  loadPersistedSavedBeers,
  persistSavedBeers,
  resolvePackPricing,
  safeHttpUrl,
  searchAllBeers,
  styleKey,
  toggleSavedBeerPack,
} from "./core.js";
import { createBandChart } from "../shared/chart.js";
import { formatFacetTriggerValue, renderFacetPanel } from "../shared/picker.js";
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

const STORES_STORAGE_PREFIX = "beerculator.stores.v1";
const UK_FLAG_STORAGE_KEY = "beerculator.uk_flag.v1";

function storageKeyForCountry(country) {
  return country === "nl" ? STORES_STORAGE_PREFIX : `${STORES_STORAGE_PREFIX}.${country}`;
}

function loadSavedStores(country = "nl") {
  const countryStoreIds = getStoresForCountry(country).map((s) => s.id);
  const defaults = getDefaultStoreIds(country);
  try {
    const raw = window.localStorage.getItem(storageKeyForCountry(country));
    if (!raw) return new Set(defaults);
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return new Set(defaults);
    const valid = parsed.filter((id) => countryStoreIds.includes(id));
    return valid.length ? new Set(valid) : new Set(defaults);
  } catch {
    return new Set(defaults);
  }
}

function saveStores(country, storeSet) {
  try {
    window.localStorage.setItem(storageKeyForCountry(country), JSON.stringify([...storeSet]));
  } catch {
    // Ignore storage quota / private-mode errors
  }
}

function resolveInitialCountryAndFlag() {
  try {
    const params = new URLSearchParams(window.location.search);
    if (params.get("uk") === "1") {
      window.localStorage.setItem(UK_FLAG_STORAGE_KEY, "1");
      return { ukEnabled: true, country: "gb" };
    }
    if (params.get("uk") === "0") {
      window.localStorage.removeItem(UK_FLAG_STORAGE_KEY);
      return { ukEnabled: false, country: "nl" };
    }
    const ukEnabled = window.localStorage.getItem(UK_FLAG_STORAGE_KEY) === "1";
    const cParam = params.get("country");
    const country = ukEnabled && cParam === "gb" ? "gb" : "nl";
    return { ukEnabled, country };
  } catch {
    return { ukEnabled: false, country: "nl" };
  }
}

const initCfg = resolveInitialCountryAndFlag();
const initMeta = getAxisMeta("ppl", initCfg.country);
const state = {
  country: initCfg.country,
  ukEnabled: initCfg.ukEnabled,
  tabs: new Set(DEFAULT_TAB_IDS),
  axis: "ppl",
  selectedStyles: getDefaultStyleKeys(),
  selectedCountries: new Set(),
  stores: loadSavedStores(initCfg.country),
  availableStoreIds: [],
  storePickerCleared: false,
  bonusMode: "current",
  minPrice: initMeta.defaultMin,
  maxPrice: initMeta.defaultMax,
  sortBy: "rating",
  hoveredListingKey: null,
  selectedListingKey: null,
  selectedBeer: null,
  savedDrawerOpen: false,
  confirmingClearSaved: false,
  mobileSearchOpen: false,
  savedBeers: loadPersistedSavedBeers(),
};

// "No limit": the right edge of the chart moves when shops are added, so it can't stand for that.
const NO_MAX_PRICE = 99;

// Dutch supermarkets come first, so the page can draw while the larger file downloads. Fetching
// both at once would share a phone's bandwidth and show the first beer about 0.4 s later.
const CATALOGUE_URLS = {
  nl: ["./data/beers-supermarkets.json", "./data/beers-extra.json"],
  gb: ["./data/gb/beers.json"],
};

let allBeers = [];
let catalogueLoaded = false;
let catalogueFailed = false;
let latestBeerLoad = 0;
let countryNotice = "";
let lastVm = null;
let chart = null;
let editingHandleWhich = null;
let countrySearch = "";
let countryExpanded = false;

const $ = (id) => document.getElementById(id);
const reviewsText = (n) => `${formatReviewsShort(n)} reviews`;

function isMobileViewport() {
  return window.matchMedia("(max-width: 720px)").matches;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function showStylePopover(anchorEl, text) {
  const pop = $("style-popover");
  if (!pop || !text) return;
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
  const pop = $("style-popover");
  if (pop) pop.hidden = true;
}

function formatShortDate(isoDate) {
  if (!isoDate) return "";
  const d = new Date(`${isoDate}T12:00:00Z`);
  if (Number.isNaN(d.getTime())) return isoDate;
  return d.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" });
}

function formatRangePhrase(vm) {
  const curMax = Math.min(state.maxPrice, vm.maxDom);
  const unboundedMin = state.minPrice <= vm.minDom + 0.02;
  const unboundedMax = curMax >= vm.maxDom - 0.08 || state.maxPrice >= 90;
  if (unboundedMin && unboundedMax) return "all prices";
  if (unboundedMin) return `under ${vm.meta.fmt(curMax)}${vm.meta.suffix}`;
  if (unboundedMax) return `${vm.meta.fmt(state.minPrice)}+`;
  return `${vm.meta.fmt(state.minPrice)}–${vm.meta.fmt(curMax)}${vm.meta.suffix}`;
}

const DROPDOWN_IDS = {
  style: { panel: "style-dropdown-panel", btn: "style-dropdown-btn" },
  country: { panel: "country-dropdown-panel", btn: "country-dropdown-btn" },
  store: { panel: "store-dropdown-panel", btn: "store-dropdown-btn" },
};

function syncScrim() {
  const anyDropdownOpen = Object.values(DROPDOWN_IDS).some(({ panel }) => !$(panel).hidden);
  const anySheet =
    !$("detail-drawer").hidden ||
    state.savedDrawerOpen ||
    !$("cluster-sheet-panel").hidden ||
    (isMobileViewport() && anyDropdownOpen);
  $("sheet-scrim").hidden = !anySheet;
  document.body.classList.toggle("is-sheet-open", anySheet || state.mobileSearchOpen);
}

function setDropdownOpen(which, open) {
  if (open && state.savedDrawerOpen) {
    state.savedDrawerOpen = false;
    state.confirmingClearSaved = false;
    $("saved-drawer").hidden = true;
    renderSavedNavButtons(lastVm ? computeSavedBeerSummary(allBeers, state, lastVm.todayNl) : { totalCount: 0, cheaperNowCount: 0 });
  }
  // Closing drops an unfinished "Clear" and the country search, so draw the panel afresh.
  if (open && lastVm && which === "store") renderStoreDropdown(lastVm);
  if (open && lastVm && which === "country") renderCountryDropdown(lastVm);
  for (const [key, ids] of Object.entries(DROPDOWN_IDS)) {
    const isTarget = key === which;
    const nextOpen = isTarget ? open : false;
    $(ids.panel).hidden = !nextOpen;
    $(ids.btn).setAttribute("aria-expanded", String(nextOpen));
    if (!nextOpen && key === "store") state.storePickerCleared = false;
    if (!nextOpen && key === "country") countrySearch = "";
  }
  syncScrim();
}

function closeAllOverlays({ restoreFocus = false } = {}) {
  let openKey = null;
  for (const [key, ids] of Object.entries(DROPDOWN_IDS)) {
    if (!$(ids.panel).hidden) openKey = key;
    $(ids.panel).hidden = true;
    $(ids.btn).setAttribute("aria-expanded", "false");
  }
  state.storePickerCleared = false;
  countrySearch = "";
  $("cluster-sheet-panel").hidden = true;
  hideStylePopover();
  if (state.savedDrawerOpen) {
    state.savedDrawerOpen = false;
    state.confirmingClearSaved = false;
    $("saved-drawer").hidden = true;
    if (lastVm) renderSavedNavButtons(computeSavedBeerSummary(allBeers, state, lastVm.todayNl));
  }
  if (!$("detail-drawer").hidden) {
    $("detail-drawer").hidden = true;
    state.selectedListingKey = null;
    state.selectedBeer = null;
    if (lastVm) chart?.updateVisuals(state, lastVm);
    syncUrlFromState();
  }
  cancelInlineHandleEdit();
  syncScrim();
  if (restoreFocus && openKey) {
    $(DROPDOWN_IDS[openKey].btn).focus();
  }
}

function ensureAtLeastOneActiveStyle() {
  const activeKeys = getAllStyleKeysForTabs(state.tabs);
  if (!activeKeys.some((k) => state.selectedStyles.has(k))) {
    for (const k of getDefaultStyleKeysForTabs(state.tabs)) {
      state.selectedStyles.add(k);
    }
  }
}

/* ============================================================
   Inline handle pill editor on chart X-axis
   ============================================================ */
function openInlineHandleEdit(which, box) {
  const input = $("handle-inline-input");
  if (!input || !lastVm) return;
  editingHandleWhich = which;
  const curVal = which === "min" ? state.minPrice : Math.min(state.maxPrice, lastVm.maxDom);
  input.step = lastVm.meta.step;
  input.value = curVal.toFixed(2);
  input.dataset.openedValue = input.value;
  input.style.left = `${Math.max(4, Math.round(box.left - 4))}px`;
  input.style.top = `${Math.round(box.top - 2)}px`;
  input.style.width = `${Math.max(58, Math.round(box.width + 6))}px`;
  input.hidden = false;
  input.focus();
  input.select();
}

function commitInlineHandleEdit() {
  const input = $("handle-inline-input");
  if (!editingHandleWhich || !input || input.hidden || !lastVm) return;
  const which = editingHandleWhich;
  editingHandleWhich = null;
  const str = input.value.trim();
  input.hidden = true;
  if (str === input.dataset.openedValue) return;
  const num = str === "" ? null : Number(str);
  if (num !== null && !Number.isFinite(num)) return;

  if (which === "min") {
    state.minPrice =
      num === null || num <= lastVm.minDom
        ? lastVm.minDom
        : Math.min(Math.min(state.maxPrice, lastVm.maxDom) - lastVm.meta.minGap, num);
  } else {
    state.maxPrice =
      num === null || num >= lastVm.maxDom
        ? NO_MAX_PRICE
        : Math.max(state.minPrice + lastVm.meta.minGap, num);
  }
  render({ rebuildChart: false });
}

function cancelInlineHandleEdit() {
  const input = $("handle-inline-input");
  editingHandleWhich = null;
  if (input) input.hidden = true;
}

/* ============================================================
   Header: Country switch + Drink tabs
   ============================================================ */
function renderCountrySwitch() {
  document.body.dataset.market = state.country;
  document.body.classList.toggle("has-uk-switch", Boolean(state.ukEnabled));
  for (const id of ["country-switch", "country-switch-mobile"]) {
    const wrap = $(id);
    if (!wrap) continue;
    wrap.hidden = !state.ukEnabled;
    for (const btn of wrap.querySelectorAll(".country-btn")) {
      const active = btn.dataset.country === state.country;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    }
  }
  document.title =
    state.country === "gb"
      ? "Beerculator UK: UK supermarket beers rated on Untappd"
      : "Beerculator: Dutch supermarket beers rated on Untappd";
}

function renderTypeNav(vm) {
  const nav = $("type-nav");
  if (!nav.dataset.hydrated) {
    nav.innerHTML = "";
    nav.dataset.hydrated = "1";
    for (const t of BEER_TABS) {
      const btn = el("button", "type-btn");
      btn.type = "button";
      btn.dataset.beerTab = t.id;
      const labelRow = el("span", "tab-label-row");
      labelRow.append(el("span", `tab-dot ${t.dotClass}`), el("span", "", t.label));
      btn.append(labelRow, el("span", "type-count", "0"));
      btn.addEventListener("click", () => {
        if (state.tabs.has(t.id)) {
          if (state.tabs.size <= 1) return;
          state.tabs.delete(t.id);
        } else {
          state.tabs.add(t.id);
          const tabKeys = (STYLE_DEFS[t.id] || []).map((d) => styleKey(t.id, d.id));
          if (!tabKeys.some((k) => state.selectedStyles.has(k))) {
            for (const d of STYLE_DEFS[t.id] || []) {
              if (d.defaultOn) state.selectedStyles.add(styleKey(t.id, d.id));
            }
          }
        }
        ensureAtLeastOneActiveStyle();
        if (state.tabs.has("na") && state.axis === "ppu") {
          state.axis = "ppl";
          const nm = getAxisMeta("ppl", state.country);
          state.minPrice = nm.defaultMin;
          state.maxPrice = nm.defaultMax;
        }
        render({ rebuildChart: true });
      });
      nav.appendChild(btn);
    }
  }

  for (const btn of nav.querySelectorAll(".type-btn")) {
    const id = btn.dataset.beerTab;
    const active = state.tabs.has(id);
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
    const cntEl = btn.querySelector(".type-count");
    if (cntEl) cntEl.textContent = (vm.tabCounts[id] || 0).toLocaleString("en-US");
  }
}

/* ============================================================
   Style, Country & Shop dropdowns
   ============================================================ */
function formatStyleTriggerState() {
  const activeAll = getAllStyleKeysForTabs(state.tabs);
  const activeDef = getDefaultStyleKeysForTabs(state.tabs);
  const checked = activeAll.filter((k) => state.selectedStyles.has(k));
  const isExactDefault =
    checked.length === activeDef.length && activeDef.every((k) => state.selectedStyles.has(k));
  const isAll = checked.length === activeAll.length && activeAll.length > 0;

  if (isExactDefault && state.tabs.has("beer") && !state.selectedStyles.has("beer:fruit_pastry")) {
    return { label: "Classic", isSet: false };
  }
  if (isAll) {
    return { label: "All", isSet: !isExactDefault };
  }
  if (checked.length === 1) {
    const [tid, sid] = checked[0].split(":");
    const def = (STYLE_DEFS[tid] || []).find((d) => d.id === sid);
    return { label: def ? def.label : sid, isSet: !isExactDefault };
  }
  return { label: `${checked.length} styles`, isSet: !isExactDefault };
}

function renderStyleDropdown(vm) {
  const trig = formatStyleTriggerState();
  $("style-dropdown-value").textContent = trig.label;
  $("style-dropdown-btn").classList.toggle("is-set", trig.isSet);

  const panel = $("style-dropdown-panel");
  const prevScroll = panel.querySelector(".store-dd-body")?.scrollTop || 0;
  panel.textContent = "";

  const sheetHead = el("div", "store-dd-sheet-head");
  sheetHead.appendChild(el("span", "store-dd-sheet-title", "Choose styles"));
  const doneBtn = el("button", "sheet-done-btn", "Done");
  doneBtn.type = "button";
  doneBtn.addEventListener("click", () => closeAllOverlays({ restoreFocus: true }));
  sheetHead.appendChild(doneBtn);
  panel.appendChild(sheetHead);

  const activeAllKeys = getAllStyleKeysForTabs(state.tabs);
  const activeDefKeys = getDefaultStyleKeysForTabs(state.tabs);
  const checkedKeys = activeAllKeys.filter((k) => state.selectedStyles.has(k));
  const isExactClassic =
    checkedKeys.length === activeDefKeys.length && activeDefKeys.every((k) => state.selectedStyles.has(k));
  const isExactAll = activeAllKeys.length > 0 && checkedKeys.length === activeAllKeys.length;

  const presetsRow = el("div", "store-dd-presets");
  const classicBtn = el(
    "button",
    `store-dd-preset-btn${isExactClassic && !isExactAll ? " is-active" : ""}`,
    "Classic styles"
  );
  classicBtn.type = "button";
  classicBtn.addEventListener("click", () => {
    for (const k of getAllStyleKeysForTabs(state.tabs)) state.selectedStyles.delete(k);
    for (const k of getDefaultStyleKeysForTabs(state.tabs)) state.selectedStyles.add(k);
    render({ rebuildChart: true });
  });
  const allBtn = el("button", `store-dd-preset-btn${isExactAll ? " is-active" : ""}`, "All styles");
  allBtn.type = "button";
  allBtn.addEventListener("click", () => {
    for (const k of getAllStyleKeysForTabs(state.tabs)) state.selectedStyles.add(k);
    render({ rebuildChart: true });
  });
  presetsRow.append(classicBtn, allBtn);
  panel.appendChild(presetsRow);

  const body = el("div", "store-dd-body");
  const activeTabList = BEER_TABS.filter((t) => state.tabs.has(t.id));
  const multiTab = activeTabList.length > 1;

  for (const t of activeTabList) {
    const defs = STYLE_DEFS[t.id] || [];
    const classicDefs = defs.filter((d) => d.group !== "hype");
    const hypeDefs = defs.filter((d) => d.group === "hype");

    const appendSection = (title, sectionDefs, showHeader) => {
      if (!sectionDefs.length) return;
      const section = el("div", "store-dd-group");
      if (showHeader) {
        const head = el("div", "store-dd-group-head");
        const secKeys = sectionDefs.map((d) => styleKey(t.id, d.id));
        const allOn = secKeys.every((k) => state.selectedStyles.has(k));
        head.appendChild(el("span", "store-dd-group-title", title));
        const toggleBtn = el("button", "store-dd-group-toggle", allOn ? "None" : "All");
        toggleBtn.type = "button";
        toggleBtn.addEventListener("click", () => {
          if (allOn) {
            const remaining = activeAllKeys.filter(
              (k) => state.selectedStyles.has(k) && !secKeys.includes(k)
            );
            if (!remaining.length) return;
            for (const k of secKeys) state.selectedStyles.delete(k);
          } else {
            for (const k of secKeys) state.selectedStyles.add(k);
          }
          render({ rebuildChart: true });
        });
        head.appendChild(toggleBtn);
        section.appendChild(head);
      }

      const list = el("div", "store-dd-list");
      for (const def of sectionDefs) {
        const key = styleKey(t.id, def.id);
        const checked = state.selectedStyles.has(key);
        const count = vm.styleCounts[key] || 0;
        const row = el("label", `style-dd-opt${checked ? " is-checked" : ""}`);
        row.dataset.styleKey = key;

        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = checked;
        cb.addEventListener("change", () => {
          if (cb.checked) {
            state.selectedStyles.add(key);
          } else {
            const checkedActive = activeAllKeys.filter((k) => state.selectedStyles.has(k));
            if (checkedActive.length <= 1) {
              cb.checked = true;
              return;
            }
            state.selectedStyles.delete(key);
          }
          render({ rebuildChart: true });
        });

        const left = el("div", "style-dd-text");
        left.appendChild(el("div", "style-dd-name", def.label));
        if (def.description) left.appendChild(el("div", "style-dd-desc", def.description));
        row.append(cb, left, el("span", "store-dd-count", count));
        list.appendChild(row);
      }
      section.appendChild(list);
      body.appendChild(section);
    };

    appendSection(multiTab ? t.label : "Classic beer styles", classicDefs, multiTab || hypeDefs.length > 0);
    if (hypeDefs.length) appendSection("Fruit & pastry", hypeDefs, true);
  }

  panel.appendChild(body);
  body.scrollTop = prevScroll;
}

function renderCountryDropdown(vm) {
  const isSet = state.selectedCountries.size > 0;
  $("country-dropdown-value").textContent = formatFacetTriggerValue(state.selectedCountries, {
    plural: "countries",
  });
  const btn = $("country-dropdown-btn");
  btn.classList.toggle("is-set", isSet);
  btn.classList.toggle("is-any", !isSet);

  const panel = $("country-dropdown-panel");
  renderFacetPanel(panel, {
    title: "Choose country",
    groupTitle: "Country",
    anyLabel: "Any country",
    searchPlaceholder: vm.countryOptions.length > 15 ? "Search country..." : null,
    options: vm.countryOptions,
    selected: state.selectedCountries,
    searchQuery: countrySearch,
    expanded: countryExpanded,
    initialLimit: 12,
    isMobile: isMobileViewport(),
    onSearchChange: (q) => {
      countrySearch = q;
      renderCountryDropdown(lastVm || vm);
    },
    onToggleExpanded: (next) => {
      countryExpanded = next;
      renderCountryDropdown(lastVm || vm);
    },
    onToggleValue: (ctry, checked) => {
      if (checked) state.selectedCountries.add(ctry);
      else state.selectedCountries.delete(ctry);
      render({ rebuildChart: true });
    },
    onSelectOnly: (ctry) => {
      state.selectedCountries = new Set([ctry]);
      render({ rebuildChart: true });
    },
    onReset: () => {
      if (state.selectedCountries.size === 0) return;
      state.selectedCountries = new Set();
      render({ rebuildChart: true });
    },
    onDone: () => closeAllOverlays({ restoreFocus: true }),
  });
}

function formatShopTriggerLabel(availableStores) {
  const availableIds = availableStores.map((s) => s.id);
  const activeAvail = availableIds.filter((id) => state.stores.has(id));
  if (!activeAvail.length) return "Choose shops";
  if (activeAvail.length === availableIds.length && availableIds.length > 0) return "All shops";

  const groupIds = (gid) => availableStores.filter((s) => s.group === gid).map((s) => s.id);
  const superIds = groupIds("supermarket");
  const wholesaleIds = groupIds("wholesale");
  const specialistIds = groupIds("specialist");
  const full = (ids) => ids.length > 0 && ids.every((id) => state.stores.has(id));
  const any = (ids) => ids.some((id) => state.stores.has(id));

  const hasSuper = full(superIds);
  const hasWholesale = full(wholesaleIds);
  const hasSpecialists = full(specialistIds);
  const onlyFullGroups =
    (!any(superIds) || hasSuper) &&
    (!any(wholesaleIds) || hasWholesale) &&
    (!any(specialistIds) || hasSpecialists);

  if (onlyFullGroups) {
    if (hasSuper && !hasWholesale && !hasSpecialists) return "Supermarkets";
    if (!hasSuper && hasWholesale && !hasSpecialists) return "Wholesale";
    if (!hasSuper && !hasWholesale && hasSpecialists) return "Specialists";
    if (hasSuper && hasWholesale && !hasSpecialists) return "Supermarkets + wholesale";
    if (hasSuper && !hasWholesale && hasSpecialists) return "Supermarkets + specialists";
    if (!hasSuper && hasWholesale && hasSpecialists) return "Wholesale + specialists";
  }

  if (activeAvail.length === 1) return getStoreMeta(activeAvail[0]).label;
  return `${activeAvail.length} shops`;
}

function renderStoreDropdown(vm) {
  const panel = $("store-dropdown-panel");
  const availableStores = vm.availableStores;
  const availableIds = availableStores.map((s) => s.id);
  const prevScroll = panel.querySelector(".store-dd-body")?.scrollTop || 0;

  const isCleared = Boolean(state.storePickerCleared);
  const superIds = availableStores.filter((s) => s.group === "supermarket").map((s) => s.id);
  const isExactSupers =
    !isCleared &&
    superIds.length > 0 &&
    state.stores.size === superIds.length &&
    superIds.every((id) => state.stores.has(id));
  $("store-dropdown-value").textContent = formatShopTriggerLabel(availableStores);
  $("store-dropdown-btn").classList.toggle("is-set", availableIds.length > 0 && !isExactSupers);
  panel.textContent = "";

  const sheetHead = el("div", "store-dd-sheet-head");
  sheetHead.appendChild(el("span", "store-dd-sheet-title", "Choose shops"));
  const doneBtn = el("button", "sheet-done-btn", "Done");
  doneBtn.type = "button";
  doneBtn.disabled = isCleared;
  doneBtn.addEventListener("click", () => closeAllOverlays({ restoreFocus: true }));
  sheetHead.appendChild(doneBtn);
  panel.appendChild(sheetHead);

  const isExactAll = !isCleared && availableIds.length > 0 && state.stores.size === availableIds.length;

  const presetsRow = el("div", "store-dd-presets");
  const superBtn = el("button", `store-dd-preset-btn${isExactSupers ? " is-active" : ""}`, "Supermarkets");
  superBtn.type = "button";
  superBtn.addEventListener("click", () => {
    state.storePickerCleared = false;
    state.stores = new Set(superIds);
    saveStores(state.country, state.stores);
    render({ rebuildChart: true });
  });
  const allBtn = el("button", `store-dd-preset-btn${isExactAll ? " is-active" : ""}`, "All shops");
  allBtn.type = "button";
  allBtn.addEventListener("click", () => {
    state.storePickerCleared = false;
    state.stores = new Set(availableIds);
    saveStores(state.country, state.stores);
    render({ rebuildChart: true });
  });
  const clearBtn = el("button", `store-dd-preset-btn${isCleared ? " is-active" : ""}`, "Clear");
  clearBtn.type = "button";
  clearBtn.addEventListener("click", () => {
    state.storePickerCleared = true;
    renderStoreDropdown(vm);
  });
  presetsRow.append(superBtn, allBtn, clearBtn);
  panel.appendChild(presetsRow);

  if (isCleared) {
    panel.appendChild(el("div", "store-dd-hint", "Select at least one shop"));
  }

  const body = el("div", "store-dd-body");
  for (const grp of STORE_GROUPS) {
    const grpStores = availableStores.filter((s) => s.group === grp.id);
    if (!grpStores.length) continue;

    const section = el("div", "store-dd-group");
    const head = el("div", "store-dd-group-head");
    const grpAllOn = !isCleared && grpStores.every((s) => state.stores.has(s.id));
    head.appendChild(el("span", "store-dd-group-title", grp.label));

    const toggleBtn = el("button", "store-dd-group-toggle", grpAllOn ? "None" : "All");
    toggleBtn.type = "button";
    toggleBtn.addEventListener("click", () => {
      if (isCleared) {
        state.storePickerCleared = false;
        state.stores = new Set(grpStores.map((s) => s.id));
      } else if (grpAllOn) {
        const remaining = [...state.stores].filter((id) => !grpStores.some((s) => s.id === id));
        if (!remaining.length) return;
        state.stores = new Set(remaining);
      } else {
        for (const s of grpStores) state.stores.add(s.id);
      }
      saveStores(state.country, state.stores);
      render({ rebuildChart: true });
    });
    head.appendChild(toggleBtn);
    section.appendChild(head);

    const list = el("div", "store-dd-list");
    for (const s of grpStores) {
      const checked = !isCleared && state.stores.has(s.id);
      const isLastChecked = checked && state.stores.size <= 1;
      const cnt = vm.storeCounts[s.id] || 0;
      const row = el("div", `store-dd-opt${checked ? " is-checked" : ""}`);
      row.dataset.storeId = s.id;

      const checkLabel = el("label", "store-dd-check");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = checked;
      cb.disabled = isLastChecked;
      cb.addEventListener("change", () => {
        if (isCleared) {
          state.storePickerCleared = false;
          state.stores = new Set([s.id]);
        } else if (cb.checked) {
          state.stores.add(s.id);
        } else {
          if (state.stores.size <= 1) {
            cb.checked = true;
            return;
          }
          state.stores.delete(s.id);
        }
        saveStores(state.country, state.stores);
        render({ rebuildChart: true });
      });

      checkLabel.append(cb, el("span", "store-dd-name", s.label));

      const onlyBtn = el("button", "store-dd-only", "Only");
      onlyBtn.type = "button";
      onlyBtn.hidden = isLastChecked;
      onlyBtn.setAttribute("aria-label", `Select only ${s.label}`);
      onlyBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        state.storePickerCleared = false;
        state.stores = new Set([s.id]);
        saveStores(state.country, state.stores);
        render({ rebuildChart: true });
      });

      row.append(checkLabel, onlyBtn, el("span", "store-dd-count", cnt.toLocaleString("en-US")));
      list.appendChild(row);
    }
    section.appendChild(list);
    body.appendChild(section);
  }
  panel.appendChild(body);

  const footText =
    state.country === "gb"
      ? `${allBeers.length.toLocaleString("en-US")} rated beers across UK supermarkets`
      : `${allBeers.length.toLocaleString("en-US")} rated beers across supermarkets, wholesale & specialists`;
  panel.appendChild(el("div", "store-dd-foot", footText));
  body.scrollTop = prevScroll;
}

/* ============================================================
   Legend, Summary, Presets & Bonus Controls
   ============================================================ */
function renderLegendAndSummary(vm) {
  const legend = $("chart-legend");

  const topCnt = vm.tableRows.length;
  const offerCnt = vm.tableRows.filter((p) => p.bp.is_bonus || p.bp.is_next_week_preview).length;
  const lowCnt = Math.max(0, vm.points.length - vm.bandPoints.length);

  let savedInViewCount = 0;
  let savedCheaperInViewCount = 0;
  if (state.savedBeers.size > 0) {
    for (const p of vm.universe) {
      if (isPackSaved(p.bp, state.savedBeers, allBeers)) {
        savedInViewCount += 1;
        if (isSavedBeerCheaperNow(p.bp, state.savedBeers, allBeers)) {
          savedCheaperInViewCount += 1;
        }
      }
    }
  }

  legend.innerHTML = buildChartLegendHtml({
    topCount: topCnt,
    offerCount: offerCnt,
    offerLabel: state.country === "gb" ? "Offer" : "Bonus",
    notBestValueCount: lowCnt,
    savedCount: savedInViewCount,
    savedCheaperCount: savedCheaperInViewCount,
    savedCheaperLabel: vm.bonusMode === "next_week" ? "Cheaper next week" : "Cheaper now",
  });

  const summaryEl = $("chart-summary");
  summaryEl.textContent = "";
  const inRangeTotal = vm.points.filter((p) => p.inPriceWindow).length;
  const rangeTxt = formatRangePhrase(vm);

  const topStat = el("span", "summary-stat");
  topStat.append(el("strong", "", topCnt.toLocaleString("en-US")), document.createTextNode(" top picks"));
  summaryEl.appendChild(topStat);

  if (rangeTxt !== "all prices") {
    const rangeStat = el("span", "summary-stat");
    rangeStat.append(
      el("strong", "", inRangeTotal.toLocaleString("en-US")),
      document.createTextNode(` ${rangeTxt}`)
    );
    summaryEl.appendChild(rangeStat);
  }

  const availableIds = vm.availableStores.map((s) => s.id);
  const superIds = vm.availableStores.filter((s) => s.group === "supermarket").map((s) => s.id);
  const allShopsSelected = availableIds.length > 0 && state.stores.size === availableIds.length;
  const exactSupersSelected =
    superIds.length > 0 &&
    state.stores.size === superIds.length &&
    superIds.every((id) => state.stores.has(id));
  const hasExtraShops = availableIds.length > superIds.length;

  if (hasExtraShops && exactSupersSelected && vm.totalAllShopsInTabs > vm.universe.length) {
    const allLink = el(
      "button",
      "chart-scale-link",
      `Include wholesale & specialists (${vm.totalAllShopsInTabs.toLocaleString("en-US")})`
    );
    allLink.type = "button";
    allLink.addEventListener("click", () => {
      state.stores = new Set(availableIds);
      saveStores(state.country, state.stores);
      render({ rebuildChart: true });
    });
    summaryEl.appendChild(allLink);
  } else if (hasExtraShops && allShopsSelected) {
    const superLink = el("button", "chart-scale-link", "Supermarkets only");
    superLink.type = "button";
    superLink.addEventListener("click", () => {
      state.stores = new Set(superIds);
      saveStores(state.country, state.stores);
      render({ rebuildChart: true });
    });
    summaryEl.appendChild(superLink);
  }

  if (vm.canUsePpu) {
    const axLink = el("button", "chart-scale-link", vm.meta.switchLabel);
    axLink.type = "button";
    axLink.addEventListener("click", () => {
      if (state.tabs.has("na")) return;
      state.axis = state.axis === "ppl" ? "ppu" : "ppl";
      const nm = getAxisMeta(state.axis, state.country);
      state.minPrice = nm.defaultMin;
      state.maxPrice = nm.defaultMax;
      render({ rebuildChart: true });
    });
    summaryEl.appendChild(axLink);
  }

  const mc = $("mobile-list-count");
  if (mc) {
    mc.textContent = "";
    const s1 = el("span", "m-count-stat");
    s1.append(el("strong", "", topCnt.toLocaleString("en-US")), document.createTextNode(" top picks"));
    mc.appendChild(s1);
    if (rangeTxt !== "all prices") {
      const s2 = el("span", "m-count-stat");
      s2.append(el("strong", "", inRangeTotal.toLocaleString("en-US")), document.createTextNode(` ${rangeTxt}`));
      mc.appendChild(s2);
    }
  }
}

function renderPresetsAndOfferControls(vm) {
  const wrap = $("preset-group");
  wrap.textContent = "";
  const curMax = Math.min(state.maxPrice, vm.maxDom);
  for (const p of vm.meta.presets) {
    const pMax = p.max >= 90 ? vm.maxDom : p.max;
    const isAct = Math.abs(state.minPrice - p.min) < 0.04 && Math.abs(curMax - pMax) < 0.08;
    const btn = el("button", `seg-btn${isAct ? " active" : ""}`, p.label);
    btn.type = "button";
    btn.setAttribute("aria-pressed", String(isAct));
    btn.addEventListener("click", () => {
      state.minPrice = p.min;
      state.maxPrice = p.max;
      render({ rebuildChart: false });
    });
    wrap.appendChild(btn);
  }

  const bonusGroup = $("bonus-group");
  if (bonusGroup) {
    bonusGroup.hidden = state.country === "gb";
    for (const btn of bonusGroup.querySelectorAll(".seg-btn")) {
      const active = btn.dataset.bonus === vm.bonusMode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    }
  }

  const nwBanner = $("next-week-banner");
  if (vm.bonusMode === "next_week") {
    const fromTxt = vm.nextWeekStart ? ` from ${formatShortDate(vm.nextWeekStart)}` : "";
    $("next-week-banner-text").textContent =
      `Previewing next week's Bonus prices${fromTxt}.`;
    nwBanner.hidden = false;
  } else {
    nwBanner.hidden = true;
  }
}

/* ============================================================
   Typed row/price models (rendered via sites/shared/render.js)
   ============================================================ */
/** The price of a coming offer, or its own words when that price needs several packs. */
function upcomingOffer(up, priceText) {
  return up.min_qty > 1 && up.discount_desc ? up.discount_desc : priceText;
}

function beerOriginParts(b) {
  const parts = [];
  if (b.brewery) parts.push({ text: b.brewery });
  if (b.abv != null) parts.push({ text: `${b.abv.toFixed(1)}%`, className: "origin-grape" });
  return parts;
}

function beerPriceModel(p, vm) {
  const { bp } = p;
  const sym = vm.symbol;
  const suffix = vm.meta.suffix;
  const cardMetric = vm.ax === "ppu" ? bp.card_per_unit : bp.card_per_litre;
  const upcomingMetric = vm.ax === "ppu" ? bp.upcoming_per_unit : bp.upcoming_per_litre;
  const hasWas = p.xWas != null && p.xWas > p.x + 0.005;
  const pct = hasWas ? Math.round((1 - p.x / p.xWas) * 100) : null;
  const offerWord = state.country === "gb" ? "Offer" : "Bonus";

  let pillText = null;
  if (hasWas) {
    pillText = pct >= 5 ? `${offerWord} −${pct}%` : offerWord;
  }

  const extraNote =
    hasWas && bp.is_next_week_preview && bp.upcoming_bonus?.start_date
      ? `From ${formatShortWeekday(bp.upcoming_bonus.start_date)}`
      : hasWas && bp.is_online_only
        ? "Online only"
        : null;

  let subNote = null;
  if (!hasWas && !bp.multibuy) {
    if (cardMetric != null && bp.card_label) {
      subNote = `${sym}${cardMetric.toFixed(2)}${suffix} with ${bp.card_label}`;
    } else if (upcomingMetric != null && bp.upcoming_bonus?.start_date) {
      subNote = `From ${formatShortWeekday(bp.upcoming_bonus.start_date)} ${upcomingOffer(bp.upcoming_bonus, `${sym}${upcomingMetric.toFixed(2)}${suffix}`)}`;
    }
  }

  return {
    currency: sym,
    price: p.x,
    priceWas: hasWas ? p.xWas : null,
    unitSuffix: suffix,
    pillText,
    extraNote,
    multibuyDesc: !hasWas && bp.multibuy?.discount_desc ? bp.multibuy.discount_desc : null,
    multibuyEffNote: null,
    subNote,
    sizeNote: bp.pack_label ? `${sym}${bp.price_eur.toFixed(2)} for ${bp.pack_label}` : null,
  };
}

function beerOtherStores(p) {
  return (p.otherStores || []).map((o) => ({
    shortLabel: getStoreMeta(o.store).shortLabel,
    price: o.price_eur,
  }));
}

function beerBuyHtml(bp, beer = null, { includeHeart = true, tableSlots = false } = {}) {
  const sm = getStoreMeta(bp.store);
  const href = safeHttpUrl(bp.url);
  const link = href
    ? `<a class="buy-link" href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(sm.shortLabel)} ↗</a>`
    : `<span class="cell-muted">${escapeHtml(sm.shortLabel)}</span>`;
  const savedKey = getPackListingKey(bp);
  const saved = isPackSaved(bp, state.savedBeers, allBeers);
  const heart =
    includeHeart && savedKey
      ? buildHeartBtnHtml({
          saved,
          savedKey,
          title: beer?.display_name || "",
          itemNoun: "beer",
        })
      : "";
  return `<div class="buy-cell${tableSlots ? " buy-cell-two-slots" : ""}">${link}${heart}</div>`;
}

function toggleSavedPack({ key = null, beer = null, pack = null }) {
  state.savedBeers = toggleSavedBeerPack(state.savedBeers, {
    key,
    beer,
    pack,
    allBeers,
    todayIso: lastVm?.todayNl,
    country: state.country,
  });
  persistSavedBeers(state.savedBeers);
  state.confirmingClearSaved = false;
  render({ rebuildChart: true });
  if (!$("detail-drawer").hidden && state.selectedBeer && lastVm) {
    openDrawer(state.selectedBeer, lastVm, { focusListingKey: state.selectedListingKey });
  }
}

/* ============================================================
   Table & Mobile Cards
   ============================================================ */
function renderTableAndMobile(vm) {
  const tbody = $("beer-tbody");
  const mlist = $("mobile-list");
  const tableEl = $("beer-table");
  const empty = $("empty-state");

  tbody.textContent = "";
  mlist.textContent = "";

  for (const id of ["sort-rating", "mobile-sort-rating"]) {
    const btn = $(id);
    if (!btn) continue;
    btn.classList.toggle("is-active", state.sortBy === "rating");
    btn.textContent = state.sortBy === "rating" ? "Untappd ↓" : "Untappd";
  }
  for (const id of ["sort-price", "mobile-sort-price"]) {
    const btn = $(id);
    if (!btn) continue;
    btn.classList.toggle("is-active", state.sortBy === "price");
    btn.textContent = state.sortBy === "price" ? "Price ↑" : "Price";
  }

  if (!vm.tableRows.length) {
    tableEl.hidden = true;
    mlist.hidden = true;
    empty.hidden = false;
    const rangeTxt = formatRangePhrase(vm);
    const resetBtn = $("reset-range-btn");
    resetBtn.hidden = Boolean(countryNotice);
    if (countryNotice) {
      $("empty-msg").textContent = countryNotice;
    } else if (!vm.points.length && state.selectedCountries.size > 0) {
      $("empty-msg").textContent = "No beers match these filters.";
      resetBtn.dataset.action = "clear_filters";
      resetBtn.textContent = "Clear filters";
    } else if (vm.dominatedBy) {
      const dom = vm.dominatedBy;
      $("empty-msg").textContent =
        `No beer (${rangeTxt}) beats ${dom.b.display_name} (${getStoreMeta(dom.bp.store).label}, ${dom.y.toFixed(2)}★ at ${vm.meta.fmt(dom.x)}${vm.meta.suffix}).`;
      resetBtn.dataset.action = "all_prices";
      resetBtn.textContent = "Show all prices";
    } else {
      $("empty-msg").textContent = `No top picks in this price range (${rangeTxt}).`;
      resetBtn.dataset.action = "all_prices";
      resetBtn.textContent = "Show all prices";
    }
    return;
  }

  tableEl.hidden = false;
  mlist.hidden = false;
  empty.hidden = true;

  for (const p of vm.tableRows) {
    const { b, bp, styleInfo } = p;
    const sm = getStoreMeta(bp.store);
    const lKey = p.listingKey;
    const hlClass =
      state.selectedListingKey === lKey
        ? "is-selected"
        : state.hoveredListingKey === lKey
          ? "is-highlighted"
          : "";
    const originParts = beerOriginParts(b);
    const priceModel = beerPriceModel(p, vm);
    const otherStores = beerOtherStores(p);
    const desktopBuyHtml = beerBuyHtml(bp, b, { includeHeart: true, tableSlots: true });
    const mobileBuyHtml = beerBuyHtml(bp, b, { includeHeart: true, tableSlots: false });

    const tr = el("tr", hlClass);
    tr.dataset.listingKey = lKey;
    tr.innerHTML = buildDesktopRowInnerHtml({
      imageUrl: b.image_url,
      bottleVariant: "beer",
      title: b.display_name,
      originParts,
      styleLabel: styleInfo.label,
      styleHasHint: Boolean(styleInfo.description),
      storeLabel: sm.label,
      otherStores,
      currency: vm.symbol,
      unitSuffix: vm.meta.suffix,
      ratingText: b.rating.toFixed(2),
      reviewsText: reviewsText(b.ratings_count),
      priceModel,
      buyHtml: desktopBuyHtml,
    });

    const styleEl = tr.querySelector(".style-hint");
    if (styleEl && styleInfo.description) {
      styleEl.addEventListener("pointerenter", (e) => {
        if (e.pointerType !== "touch") showStylePopover(styleEl, styleInfo.description);
      });
      styleEl.addEventListener("pointerleave", hideStylePopover);
      styleEl.addEventListener("focus", () => showStylePopover(styleEl, styleInfo.description));
      styleEl.addEventListener("blur", hideStylePopover);
      styleEl.addEventListener("click", (e) => {
        e.stopPropagation();
        showStylePopover(styleEl, styleInfo.description);
      });
    }
    tr.querySelector(".buy-link")?.addEventListener("click", (e) => e.stopPropagation());
    tr.querySelector(".heart-btn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleSavedPack({ beer: b, pack: bp });
    });
    tr.addEventListener("pointerenter", (ev) => {
      if (ev.pointerType === "mouse") setHoveredListingKey(lKey);
    });
    tr.addEventListener("pointerleave", (ev) => {
      if (ev.pointerType === "mouse") setHoveredListingKey(null);
    });
    tr.addEventListener("click", () => openDrawer(b, vm, { focusListingKey: lKey }));
    tbody.appendChild(tr);

    const mr = el("article", `m-row${hlClass ? ` ${hlClass}` : ""}`);
    mr.dataset.listingKey = lKey;
    mr.innerHTML = buildMobileCardInnerHtml({
      imageUrl: b.image_url,
      bottleVariant: "beer",
      title: b.display_name,
      originParts,
      styleLabel: styleInfo.label,
      storeLabel: sm.label,
      otherStores,
      currency: vm.symbol,
      unitSuffix: vm.meta.suffix,
      ratingText: b.rating.toFixed(2),
      reviewsShortText: reviewsText(b.ratings_count),
      priceModel,
      buyHtml: mobileBuyHtml,
    });
    mr.querySelector(".buy-link")?.addEventListener("click", (e) => e.stopPropagation());
    mr.querySelector(".heart-btn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleSavedPack({ beer: b, pack: bp });
    });
    mr.addEventListener("click", () => openDrawer(b, vm, { focusListingKey: lKey }));
    mlist.appendChild(mr);
  }
}

/* ============================================================
   Cluster sheet & Beer detail drawer
   ============================================================ */
function openClusterSheet(items) {
  if (!items || !items.length || !lastVm) return;
  if (items.length === 1) {
    openDrawer(items[0].b, lastVm, { focusListingKey: items[0].listingKey });
    return;
  }
  const lead = items[0];
  const offerWord = state.country === "gb" ? "Offer" : "Bonus";
  const samePrice = items.every((pt) => Math.abs(pt.x - lead.x) <= 0.05);
  const sameRating = items.every((pt) => pt.y.toFixed(2) === lead.y.toFixed(2));
  $("cluster-sheet-title").textContent =
    samePrice && sameRating
      ? `${items.length} beers at ${lastVm.meta.fmt(lead.x)}${lastVm.meta.suffix} (${lead.y.toFixed(2)}★)`
      : `${items.length} beers near ${lastVm.meta.fmt(lead.x)}${lastVm.meta.suffix}`;
  const list = $("cluster-sheet-list");
  list.textContent = "";
  for (const pt of items) {
    const sm = getStoreMeta(pt.bp.store);
    const btn = el("button", "cluster-item");
    btn.type = "button";
    const hasWas = pt.xWas != null && pt.xWas > pt.x + 0.005;
    const pct = hasWas ? Math.round((1 - pt.x / pt.xWas) * 100) : null;
    const pillText = hasWas ? (pct >= 5 ? `${offerWord} −${pct}%` : offerWord) : null;
    btn.innerHTML = buildClusterItemInnerHtml({
      imageUrl: pt.b.image_url,
      bottleVariant: "beer",
      title: pt.b.display_name,
      storeLabel: sm.label,
      ratingSummary: `${pt.y.toFixed(2)}★ (${formatReviewsShort(pt.b.ratings_count)})`,
      priceText: `${lastVm.meta.fmt(pt.x)}${lastVm.meta.suffix}`,
      pillText,
      saved: isPackSaved(pt.bp, state.savedBeers, allBeers),
    });
    btn.addEventListener("click", () => {
      $("cluster-sheet-panel").hidden = true;
      openDrawer(pt.b, lastVm, { focusListingKey: pt.listingKey });
    });
    list.appendChild(btn);
  }
  $("cluster-sheet-panel").hidden = false;
  syncScrim();
}

function buildDrawerPriceText(best, ax) {
  const sym = getCurrencySymbol(state.country);
  const suffix = getAxisMeta(ax, state.country).suffix;
  const metricKey = ax === "ppu" ? "eur_per_unit" : "eur_per_litre";
  const wasMetricKey = ax === "ppu" ? "was_per_unit" : "was_per_litre";
  const cardMetricKey = ax === "ppu" ? "card_per_unit" : "card_per_litre";
  const upMetricKey = ax === "ppu" ? "upcoming_per_unit" : "upcoming_per_litre";
  const offerWord = state.country === "gb" ? "Offer" : "Bonus";

  const x = best[metricKey];
  if (x == null) return "—";
  const xWas = best[wasMetricKey];
  const xCard = best[cardMetricKey];
  const xUp = best[upMetricKey];
  const packSuffix = best.pack_label ? ` (${sym}${best.price_eur.toFixed(2)} for ${best.pack_label})` : "";

  if (best.is_next_week_preview && xWas && best.upcoming_bonus?.start_date) {
    return `${sym}${x.toFixed(2)}${suffix} ${offerWord} from ${formatShortWeekday(best.upcoming_bonus.start_date)} (regular ${sym}${xWas.toFixed(2)}${suffix})${packSuffix}`;
  }
  if (xWas && xWas > x + 0.005) {
    const online = best.is_online_only ? ", online only" : "";
    return `${sym}${x.toFixed(2)}${suffix} ${offerWord} (was ${sym}${xWas.toFixed(2)}${suffix}${online})${packSuffix}`;
  }
  if (best.multibuy?.discount_desc) {
    return `${sym}${x.toFixed(2)}${suffix} (${best.multibuy.discount_desc})${packSuffix}`;
  }
  if (xCard && best.card_label) {
    return `${sym}${x.toFixed(2)}${suffix} (${sym}${xCard.toFixed(2)}${suffix} with ${best.card_label})${packSuffix}`;
  }
  if (xUp && best.upcoming_bonus?.start_date) {
    return `${sym}${x.toFixed(2)}${suffix} (${upcomingOffer(best.upcoming_bonus, `${sym}${xUp.toFixed(2)}${suffix}`)} from ${formatShortWeekday(best.upcoming_bonus.start_date)})${packSuffix}`;
  }
  return `${sym}${x.toFixed(2)}${suffix}${packSuffix}`;
}

function openDrawer(b, vm, { focusListingKey = null } = {}) {
  if (state.savedDrawerOpen) {
    state.savedDrawerOpen = false;
    state.confirmingClearSaved = false;
    $("saved-drawer").hidden = true;
    renderSavedNavButtons(computeSavedBeerSummary(allBeers, state, vm.todayNl));
  }
  state.selectedBeer = b;
  // An alcohol-free beer has no price per unit of alcohol.
  const ax = b.tab === "na" ? "ppl" : vm.ax;
  const meta = getAxisMeta(ax, vm.country);
  const metricKey = ax === "ppu" ? "eur_per_unit" : "eur_per_litre";
  const sym = vm.symbol;
  const offerWord = state.country === "gb" ? "Offer" : "Bonus";

  const allResolved = b.packs
    .map((pk) => resolvePackPricing(pk, b.abv, vm.todayNl, { bonusMode: vm.bonusMode }))
    .filter((pk) => pk[metricKey] != null && pk[metricKey] > 0)
    .sort((a, c) => a[metricKey] - c[metricKey] || a.price_eur - c.price_eur);

  const activeResolved = allResolved.filter((pk) => state.stores.has(pk.store));
  const otherResolved = allResolved.filter((pk) => !state.stores.has(pk.store));
  const displayPacks = [...activeResolved, ...otherResolved];
  const focusedPack = focusListingKey
    ? allResolved.find((pk) => getPackListingKey(pk) === focusListingKey) || null
    : null;
  const best =
    focusedPack ||
    activeResolved[0] ||
    allResolved[0] ||
    resolvePackPricing(b.packs[0], b.abv, vm.todayNl, { bonusMode: vm.bonusMode });
  const bestKey = getPackListingKey(best);
  state.selectedListingKey = bestKey;
  const pt = vm.universe.find((x) => x.listingKey === bestKey) || null;
  const bestStore = getStoreMeta(best.store);
  const styleInfo = getStyleMeta(b.tab, b.style_group);

  const placeholder = getBottlePlaceholder("beer");
  const img = $("drawer-img");
  img.referrerPolicy = "no-referrer";
  img.onerror = () => {
    img.onerror = null;
    img.src = placeholder;
  };
  img.src = safeHttpUrl(b.image_url) || placeholder;
  img.alt = "";
  $("drawer-title").textContent = b.display_name;

  const subEl = $("drawer-sub");
  subEl.innerHTML = buildOriginMetaHtml([
    b.brewery ? { text: b.brewery } : null,
    styleInfo.label && styleInfo.label !== "—" ? { text: styleInfo.label, className: "origin-grape" } : null,
  ]);

  let valueNote = "Not plotted on chart";
  let altBeer = null;
  if (pt) {
    if (pt.inBand) {
      valueNote = "Top pick for this price";
    } else {
      valueNote = `${pt.gap.toFixed(2)}★ below best beer at ${meta.fmt(pt.x)}${meta.suffix} (${pt.top.toFixed(2)}★)`;
      altBeer = findBetterAlternative(pt, vm);
    }
  } else if (!state.stores.has(best.store)) {
    valueNote = `Sold at ${bestStore.label} (currently unchecked in Shops)`;
  } else if (state.selectedCountries.size > 0 && (!b.country || !state.selectedCountries.has(b.country))) {
    valueNote = "Hidden by active filters";
  }

  renderBetterAlt(
    $("drawer-alt"),
    altBeer
      ? {
          isCheaper: altBeer.x < pt.x,
          title: altBeer.b.display_name,
          storeShort: getStoreMeta(altBeer.bp.store).shortLabel,
          priceText: `${meta.fmt(altBeer.x)}${meta.suffix}`,
          ratingText: `${altBeer.y.toFixed(2)}★`,
          onOpen: () => openDrawer(altBeer.b, vm),
        }
      : null
  );

  const kvRows = [
    ["Untappd", `${b.rating.toFixed(2)}★ (${reviewsText(b.ratings_count)})`],
    ["Price", buildDrawerPriceText(best, ax)],
    ["Value", valueNote],
    ["Shop", bestStore.label],
  ];
  if (pt?.otherStores?.length) {
    kvRows.push([
      "Also at",
      pt.otherStores.map((o) => `${getStoreMeta(o.store).label} ${sym}${o.price_eur.toFixed(2)}`).join(", "),
    ]);
  }
  if (best.pack_label) kvRows.push(["Pack size", best.pack_label]);
  if (b.country) kvRows.push(["Country", b.country]);
  if (b.abv != null) kvRows.push(["ABV", `${b.abv.toFixed(1)}%`]);
  if (b.ibu) kvRows.push(["IBU", String(b.ibu)]);
  $("drawer-kv").innerHTML = buildDrawerKvHtml(kvRows);

  $("drawer-packs-heading").textContent = "All packs across shops";
  $("drawer-col-metric").textContent = meta.drawerColLabel;

  const tbody = $("drawer-packs");
  tbody.textContent = "";

  for (const pk of displayPacks) {
    const sm = getStoreMeta(pk.store);
    const pkKey = getPackListingKey(pk);
    const isFeatured = pkKey === bestKey;
    const isUnselected = !state.stores.has(pk.store);
    const tr = el("tr", `${isFeatured ? "is-best" : ""}${isUnselected ? " is-other-store" : ""}`.trim());
    if (pkKey) tr.dataset.listingKey = pkKey;

    const tdShop = document.createElement("td");
    if (pk.url) {
      const a = el("a", "buy-link", sm.label);
      a.href = pk.url;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      tdShop.appendChild(a);
    } else {
      tdShop.textContent = sm.label;
    }

    const tdPack = el("td", "", pk.pack_label || "—");

    const tdShelf = el("td", "num");
    const shelfLine = el("div", "price-line");
    if (pk.price_was_eur && pk.price_was_eur > pk.price_eur + 0.005) {
      shelfLine.appendChild(el("span", "price-was", `${sym}${pk.price_was_eur.toFixed(2)}`));
    }
    shelfLine.appendChild(el("span", "", `${sym}${pk.price_eur.toFixed(2)}`));
    tdShelf.appendChild(shelfLine);

    if (pk.price_was_eur && pk.price_was_eur > pk.price_eur + 0.005) {
      const pct = Math.round((1 - pk.price_eur / pk.price_was_eur) * 100);
      const sub = el("div", "price-sub");
      sub.appendChild(el("span", "bonus-pill", pct >= 5 ? `${offerWord} −${pct}%` : offerWord));
      tdShelf.appendChild(sub);
    } else if (pk.card_price_eur && pk.card_label) {
      tdShelf.appendChild(el("div", "price-note", `${sym}${pk.card_price_eur.toFixed(2)} with ${pk.card_label}`));
    } else if (pk.upcoming_bonus?.price_eur && pk.upcoming_bonus?.start_date) {
      tdShelf.appendChild(
        el(
          "div",
          "price-note",
          `${upcomingOffer(pk.upcoming_bonus, `${sym}${pk.upcoming_bonus.price_eur.toFixed(2)}`)} from ${formatShortWeekday(pk.upcoming_bonus.start_date)}`
        )
      );
    } else if (pk.multibuy?.discount_desc) {
      const sub = el("div", "price-sub");
      sub.appendChild(el("span", "neutral-tag", pk.multibuy.discount_desc));
      tdShelf.appendChild(sub);
    }

    const tdMetric = el("td", "num", `${meta.fmt(pk[metricKey])}${meta.suffix}`);
    const tdSave = el("td", "num pack-save-cell");
    if (pkKey) {
      const saved = isPackSaved(pk, state.savedBeers, allBeers);
      const labelTitle = pk.pack_label
        ? `${b.display_name} (${sm.label}, ${pk.pack_label})`
        : `${b.display_name} (${sm.label})`;
      tdSave.innerHTML = buildHeartBtnHtml({
        saved,
        savedKey: pkKey,
        title: labelTitle,
        itemNoun: "beer",
      });
      tdSave.querySelector(".heart-btn")?.addEventListener("click", (e) => {
        e.stopPropagation();
        toggleSavedPack({ beer: b, pack: pk });
      });
    }
    tr.append(tdShop, tdPack, tdShelf, tdMetric, tdSave);
    tbody.appendChild(tr);
  }

  const buyLink = $("drawer-ah-link");
  buyLink.href = best.url || "#";
  buyLink.textContent = `Open on ${bestStore.label} ↗`;
  buyLink.hidden = !best.url;

  const utLink = $("drawer-ut-link");
  const safeUt = safeHttpUrl(b.untappd_url);
  utLink.href = safeUt || "#";
  utLink.hidden = !safeUt;

  const saveBtn = $("drawer-save-btn");
  const saveLabel = $("drawer-save-label");
  const isSaved = isPackSaved(best, state.savedBeers, allBeers);
  if (saveBtn && bestKey) {
    saveBtn.hidden = false;
    saveBtn.classList.toggle("is-saved", isSaved);
    saveBtn.setAttribute("aria-pressed", String(isSaved));
    if (saveLabel) saveLabel.textContent = isSaved ? "Saved" : "Save";
    saveBtn.onclick = () => toggleSavedPack({ beer: b, pack: best });
  } else if (saveBtn) {
    saveBtn.hidden = true;
    saveBtn.onclick = null;
  }

  $("detail-drawer").hidden = false;
  syncScrim();
  chart?.updateVisuals(state, vm);
  syncUrlFromState();
}

/* ============================================================
   Saved beers header button & slide-over drawer / bottom sheet
   ============================================================ */
function renderSavedNavButtons(savedSummary) {
  const total = savedSummary.totalCount;
  const cheaperNow = savedSummary.cheaperNowCount;
  const isOpen = state.savedDrawerOpen;

  const ariaSummary =
    total === 0
      ? "Saved beers"
      : cheaperNow > 0
        ? `${total} saved beers, ${cheaperNow} cheaper now`
        : `${total} saved beers`;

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
}

function beerDrawerPriceModel(item, country) {
  const pk = item.pack;
  const sym = getCurrencySymbol(country);
  const offerWord = country === "gb" ? "Offer" : "Bonus";
  const hasPerLitre = pk.eur_per_litre != null && pk.eur_per_litre > 0;
  const price = hasPerLitre ? pk.eur_per_litre : pk.price_eur;
  const unitSuffix = hasPerLitre ? "/L" : "";
  const promoWas =
    hasPerLitre && pk.was_per_litre != null && pk.was_per_litre > price + 0.005
      ? pk.was_per_litre
      : !hasPerLitre && pk.price_was_eur != null && pk.price_was_eur > price + 0.005
        ? pk.price_was_eur
        : null;
  const dropFrom =
    item.priceDrop && hasPerLitre && pk.volume_l > 0
      ? +(item.priceDrop.fromPrice / pk.volume_l).toFixed(2)
      : item.priceDrop
        ? item.priceDrop.fromPrice
        : null;
  const priceWas = dropFrom != null && dropFrom > price + 0.005 ? dropFrom : promoWas;
  const pct = promoWas != null ? Math.round((1 - price / promoWas) * 100) : null;
  const pillText =
    promoWas != null ? (pct >= 5 ? `${offerWord} −${pct}%` : offerWord) : null;
  const cardMetric = hasPerLitre ? pk.card_per_litre : pk.card_price_eur;
  const cardTag =
    dropFrom == null &&
    promoWas == null &&
    !pk.multibuy?.discount_desc &&
    cardMetric != null &&
    cardMetric < price - 0.005 &&
    pk.card_label
      ? `${sym}${cardMetric.toFixed(2)}${unitSuffix} ${pk.card_label}`
      : null;
  const upMetric = hasPerLitre ? pk.upcoming_per_litre : pk.upcoming_bonus?.price_eur;
  const subNote =
    dropFrom == null &&
    promoWas == null &&
    !pk.multibuy?.discount_desc &&
    !cardTag &&
    upMetric != null &&
    pk.upcoming_bonus?.start_date
      ? `From ${formatShortWeekday(pk.upcoming_bonus.start_date)} ${upcomingOffer(pk.upcoming_bonus, `${sym}${upMetric.toFixed(2)}${unitSuffix}`)}`
      : null;

  return {
    currency: sym,
    price,
    priceWas,
    unitSuffix,
    pillText,
    extraNote: null,
    multibuyDesc: promoWas == null && pk.multibuy?.discount_desc ? pk.multibuy.discount_desc : null,
    multibuyEffNote: null,
    cardTag,
    subNote,
    sizeNote:
      hasPerLitre && pk.pack_label ? `${sym}${pk.price_eur.toFixed(2)} for ${pk.pack_label}` : null,
  };
}

function renderSavedNavAndDrawer(vm) {
  const savedSummary = computeSavedBeerSummary(allBeers, state, vm.todayNl);
  renderSavedNavButtons(savedSummary);

  const drawer = $("saved-drawer");
  if (!drawer) return;
  if (!state.savedDrawerOpen) {
    drawer.hidden = true;
    return;
  }

  const bodyEl = $("saved-drawer-body");
  bodyEl.innerHTML = "";
  const total = savedSummary.totalCount;

  if (total === 0) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.innerHTML = "<p>Tap the heart on any beer to save it.</p>";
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

  const sym = getCurrencySymbol(state.country);

  for (const sec of sections) {
    if (!sec.items.length) continue;
    const secEl = document.createElement("section");
    const headingText = sec.showCount ? `${sec.title} (${sec.items.length})` : sec.title;
    secEl.innerHTML = `<div class="saved-group-head"><span class="saved-group-title${sec.isBonus ? " is-bonus" : ""}">${escapeHtml(headingText)}</span></div>`;
    for (const item of sec.items) {
      const b = item.beer;
      const pk = item.pack;
      const row = document.createElement("article");
      row.className = "saved-item";
      const title = b?.display_name || item.meta?.title || item.key;
      const priceModel =
        pk && item.inSelectedStores ? beerDrawerPriceModel(item, state.country) : null;
      const missingShop = item.meta?.store ? getStoreMeta(item.meta.store) : null;
      const statusNote =
        !item.inSelectedStores && pk
          ? `${sym}${(pk.eur_per_litre ?? pk.price_eur).toFixed(2)}${pk.eur_per_litre ? "/L" : ""} at ${getStoreMeta(pk.store).label} (unchecked in Shops)`
          : !pk
            ? missingShop
              ? catalogueLoaded
                ? `No longer listed at ${missingShop.label}`
                : `Not loaded yet (${missingShop.label})`
              : "No longer listed"
            : "";
      const heartHtml = buildHeartBtnHtml({
        saved: true,
        savedKey: item.key,
        title,
        itemNoun: "beer",
      });
      const buyHtml =
        pk && item.inSelectedStores
          ? beerBuyHtml(pk, b, { includeHeart: true, tableSlots: false })
          : `<div class="buy-cell">${heartHtml}</div>`;

      row.innerHTML = buildSavedDrawerItemInnerHtml({
        imageUrl: b?.image_url || null,
        bottleVariant: "beer",
        title,
        priceModel,
        buyHtml,
        statusNote,
      });

      row.querySelector(".buy-link")?.addEventListener("click", (e) => e.stopPropagation());
      row.querySelector(".heart-btn")?.addEventListener("click", (e) => {
        e.stopPropagation();
        toggleSavedPack({ key: item.key, beer: b, pack: pk });
      });
      if (b && pk) {
        row.addEventListener("click", () =>
          openDrawer(b, vm, { focusListingKey: getPackListingKey(pk) })
        );
      }
      secEl.appendChild(row);
    }
    bodyEl.appendChild(secEl);
  }

  const removeRow = document.createElement("div");
  removeRow.className = "saved-remove-row";
  if (!state.confirmingClearSaved) {
    const removeBtn = document.createElement("button");
    removeBtn.type = "button";
    removeBtn.className = "saved-remove-link";
    removeBtn.id = "saved-clear-btn";
    removeBtn.textContent = "Remove all";
    removeBtn.addEventListener("click", () => {
      state.confirmingClearSaved = true;
      renderSavedNavAndDrawer(lastVm || vm);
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
      state.confirmingClearSaved = false;
      state.savedBeers = clearSavedBeersForCountry(state.savedBeers, state.country);
      persistSavedBeers(state.savedBeers);
      render({ rebuildChart: true });
    });
    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "btn-quiet";
    cancelBtn.id = "saved-clear-cancel";
    cancelBtn.textContent = "Cancel";
    cancelBtn.addEventListener("click", () => {
      state.confirmingClearSaved = false;
      renderSavedNavAndDrawer(lastVm || vm);
    });
    removeRow.append(label, yesBtn, cancelBtn);
  }
  bodyEl.appendChild(removeRow);

  drawer.hidden = false;
}

/* ============================================================
   Desktop & Mobile Search
   ============================================================ */
function renderSearchList(container, query, onPick) {
  const q = query.trim();
  container.textContent = "";
  if (q.length < 2) return false;
  const hits = searchAllBeers(allBeers, q, state.stores, lastVm?.todayNl, state.bonusMode);
  if (!hits.length) {
    container.appendChild(el("div", "search-empty", `No beers matched "${q}".`));
    return true;
  }
  const ax = state.tabs.has("na") ? "ppl" : state.axis;
  const meta = getAxisMeta(ax, state.country);
  const sym = getCurrencySymbol(state.country);

  for (const hit of hits) {
    const { b, bp } = hit;
    const sm = getStoreMeta(bp.store);
    const useAx = b.tab === "na" ? "eur_per_litre" : ax === "ppu" ? "eur_per_unit" : "eur_per_litre";
    const suf = b.tab === "na" ? "/L" : meta.suffix;
    const val = bp?.[useAx];

    const btn = el("button", "search-item");
    btn.type = "button";
    btn.innerHTML = buildSearchItemInnerHtml({
      title: b.display_name,
      primaryMeta: sm.label,
      secondaryMeta: bp?.pack_label || "",
      priceText: val != null ? `${sym}${val.toFixed(2)}${suf}` : "—",
      ratingText: `${b.rating.toFixed(2)}★ (${formatReviewsShort(b.ratings_count)})`,
    });
    btn.addEventListener("click", () => onPick(b));
    container.appendChild(btn);
  }
  return true;
}

function setMobileSearchOpen(open) {
  state.mobileSearchOpen = open;
  $("search-overlay").hidden = !open;
  $("mobile-search-btn").setAttribute("aria-expanded", String(open));
  if (open) {
    $("mobile-search-input").focus();
  }
  syncScrim();
}

/* ============================================================
   Render & Events
   ============================================================ */
function setHoveredListingKey(nextKey) {
  const normalized = nextKey ? String(nextKey) : null;
  if (state.hoveredListingKey === normalized) return;
  state.hoveredListingKey = normalized;
  for (const row of document.querySelectorAll("#beer-tbody tr")) {
    row.classList.toggle("is-highlighted", row.dataset.listingKey === normalized);
  }
  chart?.setHoveredKey(normalized);
}

let pendingDeepLinkBeerKey = null;

function syncUrlFromState() {
  if (typeof history === "undefined" || !history.replaceState) return;
  try {
    const params = new URLSearchParams();
    if (state.country === "gb") params.set("uk", "1");
    const tabList = [...state.tabs].sort();
    if (tabList.length !== 1 || tabList[0] !== "beer") {
      params.set("tab", tabList.join(","));
    }
    if (state.bonusMode === "next_week" && state.country === "nl") params.set("bonus", "next");
    if (state.axis === "ppu" && !state.tabs.has("na")) params.set("axis", "ppu");
    const activeBeer = state.selectedListingKey || pendingDeepLinkBeerKey;
    if (activeBeer) params.set("beer", activeBeer);
    const qs = params.toString();
    const nextUrl = `${window.location.pathname}${qs ? `?${qs}` : ""}${window.location.hash}`;
    const curUrl = `${window.location.pathname}${window.location.search}${window.location.hash}`;
    if (nextUrl !== curUrl) history.replaceState(null, "", nextUrl);
  } catch {
    // Ignore restricted history APIs
  }
}

function render({ rebuildChart = true } = {}) {
  const vm = computeViewModel(allBeers, state);
  lastVm = vm;
  document.body.dataset.beerTab = vm.primaryTab;

  renderCountrySwitch();
  renderCatalogueBanner();
  renderSavedNavAndDrawer(vm);
  if (rebuildChart) {
    renderTypeNav(vm);
    renderStyleDropdown(vm);
    renderCountryDropdown(vm);
    renderStoreDropdown(vm);
  }
  renderLegendAndSummary(vm);
  renderPresetsAndOfferControls(vm);

  const defEl = $("axis-def");
  if (defEl) {
    defEl.textContent = vm.meta.definition;
    defEl.hidden = !vm.meta.definition;
  }

  if (rebuildChart) chart.renderFull(vm, state);
  else chart.updateVisuals(state, vm);

  renderTableAndMobile(vm);
  syncUrlFromState();
}

function refreshOpenSearch() {
  if (state.mobileSearchOpen) $("mobile-search-input").dispatchEvent(new Event("input"));
  if (!$("desktop-search-results").hidden) $("desktop-search").dispatchEvent(new Event("input"));
}

async function loadCountryData(country) {
  state.country = country;
  state.stores = loadSavedStores(country);
  state.selectedCountries = new Set();
  countrySearch = "";
  countryExpanded = false;
  state.storePickerCleared = false;
  state.savedDrawerOpen = false;
  state.confirmingClearSaved = false;
  state.selectedListingKey = null;
  state.selectedBeer = null;
  $("saved-drawer").hidden = true;
  $("detail-drawer").hidden = true;
  state.bonusMode = "current";
  countryNotice = "";
  const nm = getAxisMeta(state.tabs.has("na") ? "ppl" : state.axis, country);
  state.minPrice = nm.defaultMin;
  state.maxPrice = nm.defaultMax;

  await loadBeers(country);
}

function isAnyOtherShopSelected() {
  return [...state.stores].some((id) => getStoreMeta(id).group !== "supermarket");
}

async function fetchJson(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

async function loadBeers(country) {
  // Retry and quick country switches can start a load while an older one is still running.
  const thisLoad = ++latestBeerLoad;
  catalogueLoaded = false;
  catalogueFailed = false;
  const beers = [];
  const urls = CATALOGUE_URLS[country];
  try {
    for (const url of urls) {
      const part = await fetchJson(url);
      if (thisLoad !== latestBeerLoad) return;
      beers.push(...part.beers);
      state.availableStoreIds = part.stores;
      catalogueLoaded = url === urls.at(-1);
      if (![...state.stores].some((id) => part.stores.includes(id))) {
        state.stores = new Set(getDefaultStoreIds(country).filter((id) => part.stores.includes(id)));
      }
      // Supermarket beers alone give the wrong top picks when other shops are selected.
      if (!catalogueLoaded && isAnyOtherShopSelected()) continue;
      allBeers = [...beers];
      render({ rebuildChart: true });
      refreshOpenSearch();
    }
  } catch (err) {
    if (thisLoad !== latestBeerLoad) return;
    console.error(err);
    allBeers = beers;
    catalogueFailed = true;
    if (!beers.length) countryNotice = country === "gb" ? "Could not load UK beers." : "Could not load beer catalogue.";
    render({ rebuildChart: true });
  }
}

/** Say so while the list is missing shops, whether they are still downloading or failed to. */
function renderCatalogueBanner() {
  $("catalogue-banner").hidden = !catalogueFailed && (catalogueLoaded || !isAnyOtherShopSelected());
  $("catalogue-banner-text").textContent = catalogueFailed
    ? "Could not load beers from every shop."
    : "Loading beers from the other shops...";
  $("catalogue-retry-btn").hidden = !catalogueFailed;
}

function wireEvents() {
  for (const [key, ids] of Object.entries(DROPDOWN_IDS)) {
    $(ids.btn).addEventListener("click", (e) => {
      e.stopPropagation();
      setDropdownOpen(key, $(ids.panel).hidden);
    });
    $(ids.panel).addEventListener("click", (e) => e.stopPropagation());
  }

  $("catalogue-retry-btn").addEventListener("click", () => {
    countryNotice = "";
    loadBeers(state.country);
  });
  $("sheet-scrim").addEventListener("click", () => closeAllOverlays({ restoreFocus: true }));
  $("drawer-close").addEventListener("click", () => closeAllOverlays());
  $("saved-drawer-close")?.addEventListener("click", () => closeAllOverlays());
  $("cluster-sheet-close").addEventListener("click", () => closeAllOverlays());
  for (const id of ["saved-nav-btn-desktop", "saved-nav-btn-mobile"]) {
    $(id)?.addEventListener("click", () => {
      const nextOpen = !state.savedDrawerOpen;
      closeAllOverlays();
      state.savedDrawerOpen = nextOpen;
      if (lastVm) renderSavedNavAndDrawer(lastVm);
      syncScrim();
      if (state.savedDrawerOpen) {
        requestAnimationFrame(() => $("saved-drawer-close")?.focus());
      }
    });
  }

  for (const btn of document.querySelectorAll(".country-switch .country-btn")) {
    btn.addEventListener("click", () => {
      const next = btn.dataset.country;
      if (next !== state.country) loadCountryData(next);
    });
  }

  for (const btn of document.querySelectorAll("#bonus-group .seg-btn")) {
    btn.addEventListener("click", () => {
      const next = btn.dataset.bonus;
      if (next === state.bonusMode) return;
      state.bonusMode = next;
      render({ rebuildChart: true });
    });
  }

  $("next-week-exit-btn").addEventListener("click", () => {
    state.bonusMode = "current";
    render({ rebuildChart: true });
  });

  for (const id of ["sort-rating", "mobile-sort-rating"]) {
    $(id)?.addEventListener("click", () => {
      state.sortBy = "rating";
      render({ rebuildChart: false });
    });
  }
  for (const id of ["sort-price", "mobile-sort-price"]) {
    $(id)?.addEventListener("click", () => {
      state.sortBy = "price";
      render({ rebuildChart: false });
    });
  }

  $("reset-range-btn").addEventListener("click", () => {
    if (!lastVm) return;
    if ($("reset-range-btn").dataset.action === "clear_filters") {
      state.selectedCountries = new Set();
      render({ rebuildChart: true });
      return;
    }
    state.minPrice = lastVm.minDom;
    state.maxPrice = NO_MAX_PRICE;
    state.bonusMode = "current";
    render({ rebuildChart: true });
  });

  const handleInput = $("handle-inline-input");
  handleInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      commitInlineHandleEdit();
    } else if (e.key === "Escape") {
      e.preventDefault();
      cancelInlineHandleEdit();
    }
  });
  handleInput.addEventListener("blur", commitInlineHandleEdit);

  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (state.mobileSearchOpen) setMobileSearchOpen(false);
      else closeAllOverlays({ restoreFocus: true });
    }
  });

  document.addEventListener("click", (e) => {
    if (!e.target.closest("#desktop-search-wrap")) $("desktop-search-results").hidden = true;
    if (!e.target.closest(".fx-picker")) {
      const anyOpen = Object.values(DROPDOWN_IDS).some(({ panel }) => !$(panel).hidden);
      if (anyOpen) {
        for (const ids of Object.values(DROPDOWN_IDS)) {
          $(ids.panel).hidden = true;
          $(ids.btn).setAttribute("aria-expanded", "false");
        }
        state.storePickerCleared = false;
        countrySearch = "";
        syncScrim();
      }
    }
    if (!e.target.closest(".style-hint")) hideStylePopover();
  });

  const dInput = $("desktop-search");
  const dClear = $("desktop-search-clear");
  const dBox = $("desktop-search-results");
  dInput.addEventListener("input", () => {
    dClear.hidden = !dInput.value;
    dBox.hidden = !renderSearchList(dBox, dInput.value, (b) => {
      dBox.hidden = true;
      openDrawer(b, lastVm);
    });
  });
  dClear.addEventListener("click", () => {
    dInput.value = "";
    dClear.hidden = true;
    dBox.hidden = true;
    dInput.focus();
  });

  const mInput = $("mobile-search-input");
  const mClear = $("mobile-search-clear");
  const mBox = $("mobile-search-results");
  $("mobile-search-btn").addEventListener("click", () => setMobileSearchOpen(true));
  $("mobile-search-cancel").addEventListener("click", () => setMobileSearchOpen(false));
  mInput.addEventListener("input", () => {
    mClear.hidden = !mInput.value;
    renderSearchList(mBox, mInput.value, (b) => {
      setMobileSearchOpen(false);
      openDrawer(b, lastVm);
    });
  });
  mClear.addEventListener("click", () => {
    mInput.value = "";
    mClear.hidden = true;
    mBox.textContent = "";
    mInput.focus();
  });

  let resizeTimer;
  let drawnWidth = window.innerWidth;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    // Phones also fire this when the address bar slides away, which changes only the height.
    if (window.innerWidth === drawnWidth) return;
    resizeTimer = setTimeout(() => {
      drawnWidth = window.innerWidth;
      render({ rebuildChart: true });
    }, 120);
  });
}

async function init() {
  chart = createBandChart({
    svg: $("band-svg"),
    canvas: $("band-canvas"),
    tooltip: $("chart-tooltip"),
    onWindowLive: (nextMin, nextMax) => {
      if (!lastVm) return;
      state.minPrice = nextMin == null ? lastVm.minDom : nextMin;
      state.maxPrice = nextMax == null || nextMax >= lastVm.maxDom ? NO_MAX_PRICE : nextMax;
      render({ rebuildChart: false });
    },
    onHoverKey: (key) => setHoveredListingKey(key),
    onSelectKey: (key) => {
      if (!lastVm) return;
      const pt = lastVm.universe.find((x) => x.listingKey === String(key));
      if (pt) openDrawer(pt.b, lastVm, { focusListingKey: pt.listingKey });
    },
    onSelectCluster: openClusterSheet,
    onEditHandlePill: openInlineHandleEdit,
    options: {
      yAxisLabel: "Untappd rating ★",
      itemNoun: { singular: "beer", plural: "beers" },
      ratingDecimals: 2,
      getTitle: (p) => p.b.display_name,
      getRatingsCount: (p) => p.b.ratings_count,
      getPrice: (p) => p.x,
      getPriceWas: (p) => (p.xWas != null && p.xWas > p.x + 0.005 ? p.xWas : null),
      getRating: (p) => p.y,
      getFrontierRating: (f) => f.y,
      getOtherStores: (p) => p.otherStores,
      isNextWeekPreview: (p) => Boolean(p.bp.is_next_week_preview),
      getMultibuyDesc: (p) => p.bp.multibuy?.discount_desc || null,
      getOfferWord: (vm) => (vm.country === "gb" ? "Offer" : "Bonus"),
      getKey: (p) => p.listingKey,
      getFrontierPrice: (f) => f.x,
      getDetailKey: (st) => st?.selectedListingKey || null,
      isSaved: (p) => isPackSaved(p.bp, state.savedBeers, allBeers),
      isSavedBonus: (p) => isSavedBeerCheaperNow(p.bp, state.savedBeers, allBeers),
      getPriceWindow: (st) => {
        const minUnbounded = lastVm && st.minPrice <= lastVm.minDom + 0.02;
        const maxUnbounded = lastVm && (st.maxPrice >= lastVm.maxDom - 0.08 || st.maxPrice >= 90);
        return {
          min: minUnbounded ? null : st.minPrice,
          max: maxUnbounded ? null : st.maxPrice,
        };
      },
      isOffer: (p) => Boolean(p.bp.is_bonus || p.bp.is_next_week_preview),
      formatPrice: (val, _cur, vm) => `${vm.meta.fmt(val)}${vm.meta.suffix}`,
      formatHandleLabel: (val, _cur, vm) => vm.meta.fmtHandle(val),
      formatTickLabel: (val, cur, { isEdgeCap, vm }) => {
        const txt = vm.ax === "ppu" ? `${cur}${val.toFixed(2)}` : `${cur}${val % 1 === 0 ? val : val.toFixed(1)}`;
        return isEdgeCap ? `${txt}+` : txt;
      },
      snapPrice: (raw, vm) => vm.meta.snap(raw),
      minGap: (vm) => vm.meta.minGap,
      getCandidateTicks: (vm) => vm.meta.ticks,
      formatStoreShort: (p) => getStoreMeta(p.bp.store).shortLabel,
      getStoreShortLabel: (id) => getStoreMeta(id).shortLabel,
    },
  });
  wireEvents();
  const urlParams = new URLSearchParams(window.location.search);
  const urlTabs = (urlParams.get("tab") || "")
    .split(",")
    .map((s) => s.trim())
    .filter((id) => BEER_TABS.some((t) => t.id === id));
  if (urlTabs.length) {
    state.tabs = new Set(urlTabs);
    state.selectedStyles = new Set(getDefaultStyleKeysForTabs(state.tabs));
  }
  const urlBonus = urlParams.get("bonus");
  const wantNextBonus = (urlBonus === "next" || urlBonus === "next_week") && state.country === "nl";
  if (urlParams.get("axis") === "ppu" && !state.tabs.has("na")) {
    state.axis = "ppu";
    const nm = getAxisMeta("ppu", state.country);
    state.minPrice = nm.defaultMin;
    state.maxPrice = nm.defaultMax;
  }
  pendingDeepLinkBeerKey = urlParams.get("beer") || null;

  await loadCountryData(state.country);
  if (wantNextBonus) {
    state.bonusMode = "next_week";
    render({ rebuildChart: true });
  }
  if (pendingDeepLinkBeerKey && lastVm) {
    const targetKey = pendingDeepLinkBeerKey;
    pendingDeepLinkBeerKey = null;
    let foundBeer = null;
    for (const b of allBeers) {
      if ((b.packs || []).some((pk) => getPackListingKey(pk) === targetKey)) {
        foundBeer = b;
        break;
      }
    }
    if (foundBeer) {
      openDrawer(foundBeer, lastVm, { focusListingKey: targetKey });
    } else {
      syncUrlFromState();
    }
  }
}

init().catch((err) => {
  console.error(err);
  $("empty-state").hidden = false;
  $("empty-msg").textContent = `Could not load beer catalogue: ${err.message}`;
});
