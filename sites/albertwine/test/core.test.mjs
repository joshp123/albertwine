import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  ALL_STORES_AXIS_CAP,
  MIN_TOP_PICK_RATING,
  PRICE_PRESETS,
  STYLE_FILTERS,
  SUPERMARKET_AXIS_CAP,
  canAddToAhBasket,
  clearSavedSummaryCache,
  clearViewModelCache,
  computeSavedSummary,
  computeViewModel,
  deduplicateByVivino,
  formatStore,
  getBottleStyle,
  getCachedSavedSummary,
  getCachedViewModel,
  getDisplayStoreMeta,
  getListingKey,
  getSavedTillPrice,
  isChartEligible,
  isSavedWineCheaperNow,
  isValidVolume,
  isWineSaved,
  makeRegionKey,
  parseRegionKey,
  resolveActivePricing,
  searchAllWines,
} from "../src/core.js";
import {
  createInitialState,
  loadPersistedSaved,
  loadPersistedStores,
  persistSavedWines,
  persistSelectedStores,
  reduce,
} from "../src/state.js";
import { buildChartLegendHtml } from "../../shared/render.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const DATA_DIR = path.join(__dirname, "..", "data");

function makeWine(overrides = {}) {
  return {
    sku: "test:1",
    title: "Test Rioja Reserva",
    store: "ah",
    wine_type: "red",
    volume_ml: 750,
    is_standard_75cl: true,
    is_multipack: false,
    match_status: "matched",
    vivino_wine_id: 90001,
    rating: 4.1,
    ratings_count: 1500,
    price_eur: 9.99,
    regular_price_eur: 9.99,
    taste: { is_dry: true, tannin: 2.5, intensity: 3.5 },
    ...overrides,
  };
}

function makeStateWithWines(wines, overrides = {}) {
  let st = createInitialState();
  st = reduce(st, { type: "CATALOG_MERGED", wines, superLoaded: true });
  return { ...st, ...overrides };
}

test("This week's Bonus picks cheapest shop per wine across regular and active Bonus prices", () => {
  const jumboRegular = makeWine({
    sku: "jumbo:10",
    store: "jumbo",
    vivino_wine_id: 555,
    price_eur: 8.99,
    regular_price_eur: 8.99,
    rating: 4.2,
  });
  const ahBonusCheaper = makeWine({
    sku: 1001,
    ah_sku: 1001,
    store: "ah",
    vivino_wine_id: 555,
    price_eur: 7.49,
    regular_price_eur: 11.99,
    promo_price_eur: 7.49,
    is_offer: true,
    bonus_start_date: "2026-11-23",
    bonus_end_date: "2026-11-29",
    rating: 4.2,
  });

  let st = makeStateWithWines([jumboRegular, ahBonusCheaper]);
  st = reduce(st, { type: "SET_PRICE_PRESET", presetId: "all" });

  // This week: AH Bonus €7.49 beats Jumbo €8.99
  const vmThis = computeViewModel(st, "2026-11-28");
  assert.equal(vmThis.tableRows.length, 1);
  assert.equal(vmThis.tableRows[0].store, "ah");
  assert.equal(vmThis.tableRows[0].price_eur, 7.49);
  assert.equal(vmThis.tableRows[0].is_offer, true);

  // Next week: AH promo expires Sun 29 Nov -> reverts to €11.99 so Jumbo €8.99 wins
  st = reduce(st, { type: "SET_BONUS_MODE", bonusMode: "next_week" });
  const vmNext = computeViewModel(st, "2026-11-28");
  assert.equal(vmNext.tableRows.length, 1);
  assert.equal(vmNext.tableRows[0].store, "jumbo");
  assert.equal(vmNext.tableRows[0].price_eur, 8.99);
  assert.equal(vmNext.tableRows[0].is_offer, false);
});

test("Enforces promo end dates (bonus_end_date and upcoming_bonus.end_date)", () => {
  const cecchi = makeWine({
    sku: 62515,
    ah_sku: 62515,
    title: "Cecchi Chianti",
    price_eur: 6.49,
    regular_price_eur: 6.49,
    upcoming_bonus: {
      price_eur: 4.87,
      start_date: "2026-11-30",
      end_date: "2026-12-06",
      online_only: false,
      discount_desc: "25% korting",
    },
  });

  // Before promo starts -> regular price in All, promo price in next_week
  const beforeAll = resolveActivePricing(cecchi, "2026-11-28", "all");
  assert.equal(beforeAll.price_eur, 6.49);
  assert.equal(beforeAll.is_offer, false);
  assert.equal(beforeAll.upcoming_bonus.price_eur, 4.87);

  const beforeNext = resolveActivePricing(cecchi, "2026-11-28", "next_week");
  assert.equal(beforeNext.price_eur, 4.87);
  assert.equal(beforeNext.is_next_week_preview, true);

  // During active window -> active Bonus offer
  const during = resolveActivePricing(cecchi, "2026-12-02", "all");
  assert.equal(during.price_eur, 4.87);
  assert.equal(during.is_offer, true);
  assert.equal(during.upcoming_bonus, null);

  // After bonus_end_date -> expired, MUST revert to regular €6.49 in BOTH all and next_week
  const afterAll = resolveActivePricing(cecchi, "2026-12-07", "all");
  assert.equal(afterAll.price_eur, 6.49);
  assert.equal(afterAll.is_offer, false);
  assert.equal(afterAll.upcoming_bonus, null);

  const afterNext = resolveActivePricing(cecchi, "2026-12-07", "next_week");
  assert.equal(afterNext.price_eur, 6.49);
  assert.equal(afterNext.is_next_week_preview, false);
});

test("Next week's Bonus uses the true next-week market frontier (never recommends worse wine just because it is on sale)", () => {
  const everydayWinner = makeWine({
    sku: "dirk:1",
    store: "dirk",
    vivino_wine_id: 101,
    price_eur: 7.99,
    regular_price_eur: 7.99,
    rating: 4.3,
  });
  const weakNextWeek = makeWine({
    sku: 201,
    ah_sku: 201,
    store: "ah",
    vivino_wine_id: 202,
    price_eur: 7.49,
    regular_price_eur: 7.49,
    rating: 3.3,
    upcoming_bonus: {
      price_eur: 5.49,
      start_date: "2026-11-30",
      end_date: "2026-12-06",
    },
  });
  const beatenNextWeek = makeWine({
    sku: 202,
    ah_sku: 202,
    store: "ah",
    vivino_wine_id: 203,
    price_eur: 8.49,
    regular_price_eur: 8.49,
    rating: 3.7,
    upcoming_bonus: {
      price_eur: 6.49,
      start_date: "2026-11-30",
      end_date: "2026-12-06",
    },
  });
  const strongNextWeek = makeWine({
    sku: 203,
    ah_sku: 203,
    store: "gall",
    vivino_wine_id: 204,
    price_eur: 7.99,
    regular_price_eur: 7.99,
    rating: 4.1,
    upcoming_bonus: {
      price_eur: 5.99,
      start_date: "2026-11-30",
      end_date: "2026-12-13",
    },
  });
  const nonDropNextWeek = makeWine({
    sku: "aldi:nd",
    store: "aldi",
    vivino_wine_id: 206,
    price_eur: 6.99,
    regular_price_eur: 6.99,
    rating: 3.8,
    upcoming_bonus: {
      price_eur: 6.99,
      start_date: "2026-11-30",
      end_date: "2026-12-06",
    },
  });

  let st = makeStateWithWines([
    everydayWinner,
    weakNextWeek,
    beatenNextWeek,
    strongNextWeek,
    nonDropNextWeek,
  ]);
  st = reduce(st, { type: "SET_PRICE_PRESET", presetId: "all" });
  st = reduce(st, { type: "SET_BONUS_MODE", bonusMode: "next_week" });

  const vm = computeViewModel(st, "2026-11-28");
  const skus = vm.tableRows.map((r) => r.sku);
  assert.deepEqual(skus, ["dirk:1", 203]);
  assert.equal(vm.listedKeys.has("ah:201"), false, "3.3★ below 3.5★ floor is excluded");
  assert.equal(vm.listedKeys.has("ah:202"), false, "3.7★ at €6.49 beaten by 4.1★ at €5.99 is excluded");
  assert.equal(vm.listedKeys.has("dirk:dirk:1"), true, "everyday 4.3★ winner remains on true next-week frontier");
  assert.equal(vm.listedKeys.has("gall:203"), true, "4.1★ next-week Bonus at €5.99 earns a spot on the frontier");
  assert.equal(vm.tableRows.find((r) => r.sku === 203).is_next_week_preview, true);
});

test("Rating floor (>= 3.5★): a 2.6★ cheapest bottle is never marked a top pick", () => {
  const cheapBad = makeWine({
    sku: "aldi:1",
    store: "aldi",
    vivino_wine_id: 301,
    price_eur: 2.99,
    regular_price_eur: 2.99,
    rating: 2.6,
  });
  const goodBottle = makeWine({
    sku: "ah:1",
    store: "ah",
    vivino_wine_id: 302,
    price_eur: 5.99,
    regular_price_eur: 5.99,
    rating: 4.0,
  });

  let st = makeStateWithWines([cheapBad, goodBottle]);
  st = reduce(st, { type: "SET_PRICE_PRESET", presetId: "all" });
  const vm = computeViewModel(st, "2026-11-28");

  assert.equal(vm.frontier.some((f) => f.rating < MIN_TOP_PICK_RATING), false);
  assert.equal(vm.tableRows.some((r) => r.rating < MIN_TOP_PICK_RATING), false);
  assert.equal(vm.tableRows.length, 1);
  assert.equal(vm.tableRows[0].sku, "ah:1");
  assert.equal(vm.minTopPickRating, MIN_TOP_PICK_RATING);
  const cheapPoint = vm.universe.find((p) => p.sku === "aldi:1");
  assert.equal(cheapPoint.inBand, false);
  assert.equal(cheapPoint.frontierRating, 0);
  // Y-axis clamps cleanly at 2.8★ with axisMinClamped=true for rare <2.8★ outliers
  assert.equal(vm.axisMinRating, 2.8);
  assert.equal(vm.axisMinClamped, true);
});

test("Deduplicates Gall & Gall (AH-sold + gall.nl) preserving ah_sku and keeps distinct volumes separate", () => {
  const gallViaAh = makeWine({
    sku: 69279,
    ah_sku: 69279,
    store: "gall",
    vivino_wine_id: 777,
    price_eur: 29.99,
    regular_price_eur: 29.99,
    volume_ml: 750,
    is_standard_75cl: true,
  });
  const gallSite = makeWine({
    sku: "gall:282049",
    ah_sku: null,
    store: "gall",
    vivino_wine_id: 777,
    price_eur: 29.99,
    regular_price_eur: 29.99,
    volume_ml: 750,
    is_standard_75cl: true,
  });
  const halfBottle = makeWine({
    sku: "gall:half",
    store: "gall",
    vivino_wine_id: 777,
    price_eur: 16.0,
    regular_price_eur: 16.0,
    volume_ml: 375,
    is_standard_75cl: false,
  });
  const magnum = makeWine({
    sku: "gall:mag",
    store: "gall",
    vivino_wine_id: 777,
    price_eur: 62.0,
    regular_price_eur: 62.0,
    volume_ml: 1500,
    is_standard_75cl: false,
  });

  const merged = deduplicateByVivino([gallSite, gallViaAh, halfBottle, magnum]);
  assert.equal(merged.length, 3, "750ml Gall pair merges to 1, while 375ml and 1500ml stay distinct");
  const std = merged.find((w) => w.volume_ml === 750);
  assert.equal(std.ah_sku, 69279);
});

test("Keeps 3 L box wines while excluding 3 L collector Jeroboams", () => {
  const ahBox = makeWine({
    title: "AH Los Molinos Rood",
    size: "3 l",
    volume_ml: 3000,
    is_standard_75cl: false,
    price_eur: 10.99,
    regular_price_eur: 10.99,
  });
  const gallBib = makeWine({
    title: "Mucho Mas Bag in Box",
    size: "3 l",
    volume_ml: 3000,
    is_standard_75cl: false,
    price_eur: 24.49,
    regular_price_eur: 24.49,
  });
  const jeroboam = makeWine({
    title: "Moët & Chandon Impérial Brut Jeroboam",
    size: "300CL",
    volume_ml: 3000,
    is_standard_75cl: false,
    price_eur: 400.0,
    regular_price_eur: 400.0,
  });

  assert.equal(isChartEligible(resolveActivePricing(ahBox)), true);
  assert.equal(resolveActivePricing(ahBox).size_badge, "3 L box");
  assert.equal(isValidVolume(resolveActivePricing(gallBib)), true);
  assert.equal(isValidVolume(resolveActivePricing(jeroboam)), false);
});

test("State machine: localStorage persistence, non-empty store invariant, AH-only basket, retryable extra fetch", () => {
  // Mock localStorage
  const bag = new Map();
  const mockStorage = {
    getItem: (k) => bag.get(k) ?? null,
    setItem: (k, v) => bag.set(k, v),
  };

  persistSelectedStores(new Set(["ah", "hanos"]), mockStorage);
  const restored = loadPersistedStores(mockStorage);
  assert.deepEqual(restored, ["ah", "hanos"]);

  let st = createInitialState(restored);
  st = reduce(st, {
    type: "CATALOG_MERGED",
    wines: [
      makeWine({ sku: 1, ah_sku: 1, store: "ah" }),
      makeWine({ sku: "hanos:1", store: "hanos", price_eur: 12 }),
    ],
    superLoaded: true,
  });
  assert.equal(st.selectedStores.has("hanos"), true);

  // Cannot uncheck last store
  st = reduce(st, { type: "TOGGLE_STORE", storeId: "hanos", checked: false });
  assert.equal(st.selectedStores.size, 1);
  st = reduce(st, { type: "TOGGLE_STORE", storeId: "ah", checked: false });
  assert.equal(st.selectedStores.size, 1);
  assert.equal(st.selectedStores.has("ah"), true);

  // Failed extra fetch stays retryable (extraLoaded remains false)
  st = reduce(st, { type: "EXTRA_LOAD_STATE", status: "error", error: "HTTP 503" });
  assert.equal(st.catalog.extraLoaded, false);
  assert.equal(st.catalog.extraStatus, "error");

  // Basket is AH-only and rejects next-week previews
  const nextWeekAh = { ah_sku: 1, title: "Next week", price_eur: 5.0, is_next_week_preview: true };
  st = reduce(st, { type: "TOGGLE_BASKET", wine: nextWeekAh });
  assert.equal(st.basket.size, 0);

  const nonAh = { sku: "jumbo:1", ah_sku: null, title: "Jumbo", price_eur: 5.0 };
  st = reduce(st, { type: "TOGGLE_BASKET", wine: nonAh });
  assert.equal(st.basket.size, 0);

  const todayAh = { ah_sku: 1, title: "Today AH", checkout_price_eur: 6.99, is_next_week_preview: false };
  st = reduce(st, { type: "TOGGLE_BASKET", wine: todayAh });
  assert.equal(st.basket.size, 1);
});

test("Store picker Clear + tick 1 store, Clear + dismiss restores previous, and SELECT_ONLY_STORE", () => {
  let st = createInitialState();
  st = reduce(st, {
    type: "CATALOG_MERGED",
    wines: [
      makeWine({ sku: 1, ah_sku: 1, store: "ah" }),
      makeWine({ sku: "dirk:1", store: "dirk", price_eur: 7.99 }),
      makeWine({ sku: "hanos:1", store: "hanos", price_eur: 14.99 }),
    ],
    superLoaded: true,
  });
  st = reduce(st, { type: "SET_STORE_SHEET_OPEN", open: true });
  assert.deepEqual([...st.selectedStores].sort(), ["ah", "dirk"]);

  // Clear -> cancel/dismiss restores previous valid selectedStores
  st = reduce(st, { type: "CLEAR_STORE_PICKER" });
  assert.equal(st.storePickerCleared, true);
  assert.deepEqual([...st.selectedStores].sort(), ["ah", "dirk"]);
  st = reduce(st, { type: "SET_STORE_SHEET_OPEN", open: false });
  assert.equal(st.storePickerCleared, false);
  assert.deepEqual([...st.selectedStores].sort(), ["ah", "dirk"]);

  // Clear -> tick 1 store switches directly to ONLY that store
  st = reduce(st, { type: "SET_STORE_SHEET_OPEN", open: true });
  st = reduce(st, { type: "CLEAR_STORE_PICKER" });
  st = reduce(st, { type: "TOGGLE_STORE", storeId: "dirk", checked: true });
  assert.equal(st.storePickerCleared, false);
  assert.deepEqual([...st.selectedStores], ["dirk"]);

  // SELECT_ONLY_STORE switches immediately to a single retailer (e.g. HANOS)
  st = reduce(st, { type: "SELECT_ONLY_STORE", storeId: "hanos" });
  assert.equal(st.storePickerCleared, false);
  assert.deepEqual([...st.selectedStores], ["hanos"]);
});

test("Accent-folding search and taste_note support", () => {
  const wines = [
    makeWine({
      sku: "ah:ch",
      title: "Château Lamothe-Bergeron Haut-Médoc",
      grapes: ["Cabernet Sauvignon"],
      taste_note: "Blackcurrant, cedar, smooth finish.",
    }),
    makeWine({
      sku: "ah:ca",
      title: "Santa Rita 120 Carménère",
      grapes: ["Carménère"],
    }),
  ];

  const hits1 = searchAllWines(wines, "chateau");
  assert.equal(hits1.length, 1);
  assert.equal(hits1[0].sku, "ah:ch");

  const hits2 = searchAllWines(wines, "carmenere");
  assert.equal(hits2.length, 1);
  assert.equal(hits2[0].sku, "ah:ca");

  const styleInfo = getBottleStyle(wines[0]);
  assert.equal(styleInfo.label, "Smooth & easy");
  assert.equal(styleInfo.description, "Blackcurrant, cedar, smooth finish.");

  // Style labels match Josh's accepted plain labels
  assert.deepEqual(
    STYLE_FILTERS.red.map((s) => s.label),
    ["All reds", "Smooth & easy", "Bold & dry", "Rich & fruity"]
  );
  assert.deepEqual(
    STYLE_FILTERS.white.map((s) => s.label),
    ["All whites", "Crisp & dry", "Full & rich", "Off-dry & sweet"]
  );
  assert.deepEqual(
    PRICE_PRESETS.map((p) => p.label),
    ["Under €8", "€8–€15", "€15–€30", "All"]
  );

  // Explicit style_id / style_label from frontier-model dataset overrides missing Vivino taste
  const aiClassified = makeWine({
    sku: "ah:ai1",
    taste: null,
    style_id: "bold",
    style_label: "Bold & dry",
    taste_note: "Structured dark fruit with firm oak tannin.",
  });
  const aiStyle = getBottleStyle(aiClassified);
  assert.equal(aiStyle.id, "bold");
  assert.equal(aiStyle.label, "Bold & dry");
  assert.equal(aiStyle.description, "Structured dark fruit with firm oak tannin.");
  const boldFilter = STYLE_FILTERS.red.find((s) => s.id === "bold");
  const smoothFilter = STYLE_FILTERS.red.find((s) => s.id === "smooth");
  assert.equal(boldFilter.match(aiClassified), true);
  assert.equal(smoothFilter.match(aiClassified), false);
});

test("Real supermarket catalogue: non-empty presets, clamped €100 axis, cache hit, and 1:1 listedKeys", () => {
  const frontierJson = JSON.parse(fs.readFileSync(path.join(DATA_DIR, "wines-frontier.json"), "utf8"));
  const superJson = JSON.parse(fs.readFileSync(path.join(DATA_DIR, "wines-supermarkets.json"), "utf8"));
  const summary = JSON.parse(fs.readFileSync(path.join(DATA_DIR, "summary.json"), "utf8"));

  let st = createInitialState();
  st = reduce(st, { type: "CATALOG_MERGED", wines: frontierJson.wines, summary, superLoaded: false });
  st = reduce(st, { type: "CATALOG_MERGED", wines: superJson.wines, superLoaded: true });

  clearViewModelCache();
  const vm1 = getCachedViewModel(st, "2026-11-28");
  const vm2 = getCachedViewModel(st, "2026-11-28");
  assert.equal(vm1, vm2, "getCachedViewModel returns cached instance when filters/version unchanged");

  // Default supermarket axis is clamped at €100
  assert.equal(vm1.axisMaxPrice, SUPERMARKET_AXIS_CAP);
  assert.equal(vm1.axisClamped, true);
  // Y-axis clamps cleanly at 2.8★ with ≤2.8 bottom tick for rare <2.8★ outliers
  assert.equal(vm1.axisMinRating, 2.8);
  assert.equal(vm1.axisMinClamped, true);
  // 1:1 listedKeys match tableRows
  assert.equal(vm1.listedKeys.size, vm1.tableRows.length);
  for (const r of vm1.tableRows) {
    assert.ok(r.rating >= MIN_TOP_PICK_RATING);
    assert.ok(vm1.listedKeys.has(getListingKey(r)));
  }

  // Every price preset is non-empty for Red on real supermarket data
  for (const preset of PRICE_PRESETS) {
    const stPreset = reduce(st, { type: "SET_PRICE_PRESET", presetId: preset.id });
    const vmP = computeViewModel(stPreset, "2026-11-28");
    assert.ok(vmP.tableRows.length > 0, `Preset ${preset.label} should be non-empty on real red data`);
    if (preset.id === "all") {
      assert.ok(vmP.axisMaxPrice > SUPERMARKET_AXIS_CAP, "All preset expands axis past €100");
      assert.ok(vmP.axisMaxPrice <= ALL_STORES_AXIS_CAP, "All preset caps collector outliers at €500+");
      assert.equal(vmP.axisClamped, vmP.maxUniversePrice > ALL_STORES_AXIS_CAP);
    }
  }

  // All-stores mode clamps extreme collector outliers (e.g. €27k HANOS bottle) at €500+
  let stExtra = makeStateWithWines([
    makeWine({ sku: "ah:normal", store: "ah", vivino_wine_id: 90001, price_eur: 7.99, regular_price_eur: 7.99, rating: 4.1 }),
    makeWine({ sku: "hanos:collector", store: "hanos", vivino_wine_id: 90002, price_eur: 27000, regular_price_eur: 27000, rating: 4.8 }),
  ]);
  stExtra = reduce(stExtra, { type: "SELECT_ALL_STORES" });
  const vmExtra = computeViewModel(stExtra, "2026-11-28");
  assert.equal(vmExtra.axisMaxPrice, ALL_STORES_AXIS_CAP);
  assert.equal(vmExtra.axisClamped, true);
});

test("Country and main_grape faceted filters update tab counts, cross-counts, and exclude minor blend grapes", () => {
  const bordeaux = makeWine({
    sku: "ah:bdx",
    store: "ah",
    wine_type: "red",
    vivino_wine_id: 80001,
    country: "France",
    grapes: ["Cabernet Sauvignon", "Merlot", "Petit Verdot"],
    main_grape: "Cabernet Sauvignon",
    rating: 4.1,
    price_eur: 7.49,
    regular_price_eur: 7.49,
  });
  const primitivo = makeWine({
    sku: "dirk:prim",
    store: "dirk",
    wine_type: "red",
    vivino_wine_id: 80002,
    country: "Italy",
    grapes: ["Primitivo"],
    main_grape: "Primitivo",
    rating: 4.2,
    price_eur: 6.99,
    regular_price_eur: 6.99,
  });
  const pinotGrigio = makeWine({
    sku: "ah:pg",
    store: "ah",
    wine_type: "white",
    vivino_wine_id: 80003,
    country: "Italy",
    grapes: ["Pinot Gris/Grigio"],
    main_grape: "Pinot Gris/Grigio",
    rating: 3.9,
    price_eur: 5.99,
    regular_price_eur: 5.99,
  });

  let st = makeStateWithWines([bordeaux, primitivo, pinotGrigio]);
  st = reduce(st, { type: "SET_PRICE_PRESET", presetId: "all" });

  // Unfiltered: both red bottles in universe, Italy has 1 red & 1 white
  const vmAll = computeViewModel(st, "2026-12-03");
  assert.equal(vmAll.countsByType.red, 2);
  assert.equal(vmAll.countsByType.white, 1);
  assert.equal(vmAll.grapeCounts["Petit Verdot"], undefined, "minor blend grape is not counted as main_grape");
  assert.equal(vmAll.grapeCounts["Cabernet Sauvignon"], 1);
  assert.equal(vmAll.grapeCounts["Primitivo"], 1);

  // Filter Country = Italy: tab counts reflect Italy (1 red, 1 white),
  // Grape counts reflect Italy only (Primitivo=1), Country options still show France=1
  st = reduce(st, { type: "SELECT_ONLY_COUNTRY", country: "Italy" });
  const vmItaly = computeViewModel(st, "2026-12-03");
  assert.equal(vmItaly.countsByType.red, 1);
  assert.equal(vmItaly.countsByType.white, 1);
  assert.equal(vmItaly.universe.length, 1);
  assert.equal(vmItaly.universe[0].sku, "dirk:prim");
  assert.equal(vmItaly.countryCounts.France, 1, "Country facet excludes itself for multi-select");
  assert.equal(vmItaly.countryCounts.Italy, 1);
  assert.equal(vmItaly.grapeCounts.Primitivo, 1);
  assert.equal(vmItaly.grapeCounts["Cabernet Sauvignon"], undefined);

  // Add France (multi-select): both reds appear again
  st = reduce(st, { type: "TOGGLE_COUNTRY", country: "France", checked: true });
  const vmBoth = computeViewModel(st, "2026-12-03");
  assert.equal(vmBoth.universe.length, 2);

  // Filter Grape = Cabernet Sauvignon: only Bordeaux matches; Clear resets content filters
  st = reduce(st, { type: "SELECT_ONLY_GRAPE", grape: "Cabernet Sauvignon" });
  const vmCab = computeViewModel(st, "2026-12-03");
  assert.equal(vmCab.universe.length, 1);
  assert.equal(vmCab.universe[0].sku, "ah:bdx");

  st = reduce(st, { type: "CLEAR_CONTENT_FILTERS" });
  assert.equal(st.selectedCountries.size, 0);
  assert.equal(st.selectedGrapes.size, 0);
  assert.equal(st.styleId, "all");
});

test("Saved wines track exact shop+SKU till price, separate Bonus from drops, and respect selected Shops", () => {
  const ahBonus = makeWine({
    sku: 101,
    ah_sku: 101,
    store: "ah",
    vivino_wine_id: 91001,
    price_eur: 11.99,
    regular_price_eur: 15.99,
    promo_price_eur: 11.99,
    is_offer: true,
    bonus_start_date: "2026-11-30",
    bonus_end_date: "2026-12-06",
    rating: 4.1,
  });
  const gallSameRegular = makeWine({
    sku: 201,
    store: "gall",
    vivino_wine_id: 91001,
    price_eur: 16.99,
    regular_price_eur: 16.99,
    rating: 4.1,
  });
  const gallMultibuy = makeWine({
    sku: 202,
    store: "gall",
    vivino_wine_id: 91002,
    price_eur: 7.99,
    regular_price_eur: 7.99,
    is_multibuy: true,
    min_qualifying_qty: 2,
    multibuy_desc: "2e halve prijs",
    rating: 4.0,
  });
  const ahNextWeek = makeWine({
    sku: 103,
    ah_sku: 103,
    store: "ah",
    vivino_wine_id: 91003,
    price_eur: 9.99,
    regular_price_eur: 9.99,
    upcoming_bonus: {
      price_eur: 7.49,
      start_date: "2026-12-07",
      end_date: "2026-12-13",
    },
    rating: 4.0,
  });

  let st = makeStateWithWines([ahBonus, gallSameRegular, gallMultibuy, ahNextWeek]);
  // Save while on Bonus at €11.99 -> stores exact listing key "ah:101" and till price €11.99
  st = reduce(st, { type: "TOGGLE_SAVED", wine: ahBonus, todayNl: "2026-12-03" });
  const k1 = getListingKey(ahBonus);
  assert.equal(k1, "ah:101");
  assert.equal(st.savedWines.get(k1).saved_price_eur, 11.99);
  assert.equal(getSavedTillPrice(ahBonus), 11.99);

  st = reduce(st, { type: "TOGGLE_SAVED", wine: gallMultibuy, todayNl: "2026-12-03" });
  st = reduce(st, { type: "TOGGLE_SAVED", wine: ahNextWeek, todayNl: "2026-12-03" });

  // Active Bonus (€11.99 vs €15.99 regular) belongs in cheaper_now; next week & multibuy stay in Saved
  const sum = computeSavedSummary(st, "2026-12-03");
  assert.equal(sum.totalCount, 3);
  assert.equal(sum.cheaperNowCount, 1);
  assert.equal(sum.items[0].dealKind, "cheaper_now");
  assert.equal(sum.items[0].priceDrop, null);
  assert.equal(sum.items[0].hasBonusNow, true);
  assert.equal(sum.items[1].dealKind, "bonus_next");
  assert.equal(sum.items[2].dealKind, "multibuy");

  // Switching chart to next week must NOT turn next week's deal into an active header deal
  const stNext = reduce(st, { type: "SET_BONUS_MODE", bonusMode: "next_week" });
  const sumNext = computeSavedSummary(stNext, "2026-12-03");
  assert.equal(sumNext.cheaperNowCount, 1);
  assert.equal(sumNext.items.filter((i) => i.dealKind === "bonus_next").length, 1);

  // Narrowing Shops to Gall only moves AH wines into other_shop
  st = reduce(st, { type: "SELECT_ONLY_STORE", storeId: "gall" });
  const sumGall = computeSavedSummary(st, "2026-12-03");
  assert.equal(sumGall.cheaperNowCount, 0);
  assert.equal(sumGall.items.filter((i) => i.dealKind === "multibuy").length, 1);
  assert.equal(sumGall.items.find((i) => i.key === "ah:103").dealKind, "other_shop");
});

test("Country -> Region tree filter supports Spain > Rioja, whole country, mixed selection, and excludes region==country", () => {
  const riojaRed = makeWine({
    sku: "ah:rioja",
    store: "ah",
    wine_type: "red",
    vivino_wine_id: 92001,
    country: "Spain",
    region: "Rioja",
    main_grape: "Tempranillo",
    rating: 4.1,
    price_eur: 7.49,
    regular_price_eur: 7.49,
  });
  const riberaRed = makeWine({
    sku: "gall:ribera",
    store: "gall",
    wine_type: "red",
    vivino_wine_id: 92002,
    country: "Spain",
    region: "Ribera del Duero",
    main_grape: "Tempranillo",
    rating: 4.2,
    price_eur: 11.99,
    regular_price_eur: 11.99,
  });
  const riojaWhite = makeWine({
    sku: "ah:rioja-w",
    store: "ah",
    wine_type: "white",
    vivino_wine_id: 92003,
    country: "Spain",
    region: "Rioja",
    main_grape: "Viura",
    rating: 3.9,
    price_eur: 6.99,
    regular_price_eur: 6.99,
  });
  const baroloRed = makeWine({
    sku: "ah:barolo",
    store: "ah",
    wine_type: "red",
    vivino_wine_id: 92004,
    country: "Italy",
    region: "Barolo",
    main_grape: "Nebbiolo",
    rating: 4.3,
    price_eur: 19.99,
    regular_price_eur: 19.99,
  });
  const moldovaSame = makeWine({
    sku: "dirk:md",
    store: "dirk",
    wine_type: "red",
    vivino_wine_id: 92005,
    country: "Moldova",
    region: "Moldova",
    main_grape: "Merlot",
    rating: 3.8,
    price_eur: 5.49,
    regular_price_eur: 5.49,
  });

  assert.equal(makeRegionKey("Spain", "Rioja"), "Spain::Rioja");
  assert.equal(makeRegionKey("Moldova", "Moldova"), null);
  assert.deepEqual(parseRegionKey("Spain::Rioja"), { country: "Spain", region: "Rioja" });

  let st = makeStateWithWines([riojaRed, riberaRed, riojaWhite, baroloRed, moldovaSame]);
  st = reduce(st, { type: "SET_PRICE_PRESET", presetId: "all" });

  const vmAll = computeViewModel(st, "2026-12-04");
  const spainOpt = vmAll.countryOptions.find((o) => o.value === "Spain");
  assert.equal(spainOpt.count, 2);
  assert.deepEqual(
    spainOpt.regions.map((r) => r.value),
    ["Ribera del Duero", "Rioja"]
  );
  const moldovaOpt = vmAll.countryOptions.find((o) => o.value === "Moldova");
  assert.equal(moldovaOpt.regions.length, 0, "region === country is omitted as a child node");

  // Select Spain > Rioja only
  st = reduce(st, { type: "TOGGLE_REGION", country: "Spain", region: "Rioja", checked: true });
  const vmRioja = computeViewModel(st, "2026-12-04");
  assert.equal(vmRioja.universe.length, 1);
  assert.equal(vmRioja.universe[0].sku, "ah:rioja");
  assert.equal(vmRioja.countsByType.red, 1);
  assert.equal(vmRioja.countsByType.white, 1);
  assert.equal(vmRioja.grapeCounts.Tempranillo, 1);
  assert.equal(vmRioja.grapeCounts.Nebbiolo, undefined);
  assert.equal(vmRioja.countryCounts.Italy, 1, "Country tree facet remains unfiltered by location");

  // Mix Spain > Rioja + whole Italy
  st = reduce(st, { type: "TOGGLE_COUNTRY", country: "Italy", checked: true });
  const vmMixed = computeViewModel(st, "2026-12-04");
  assert.deepEqual(
    vmMixed.universe.map((w) => w.sku).sort(),
    ["ah:barolo", "ah:rioja"]
  );

  // Checking whole Spain subsumes Spain::Rioja cleanly
  st = reduce(st, { type: "TOGGLE_COUNTRY", country: "Spain", checked: true });
  assert.equal(st.selectedCountries.has("Spain"), true);
  assert.equal(st.selectedRegions.has("Spain::Rioja"), false);
  const vmWhole = computeViewModel(st, "2026-12-04");
  assert.equal(vmWhole.universe.length, 3);

  // Unchecking Rioja while whole Spain is checked switches Spain to remaining sibling regions
  st = reduce(st, {
    type: "TOGGLE_REGION",
    country: "Spain",
    region: "Rioja",
    checked: false,
    siblingRegions: ["Rioja", "Ribera del Duero"],
  });
  assert.equal(st.selectedCountries.has("Spain"), false);
  assert.equal(st.selectedRegions.has("Spain::Ribera del Duero"), true);
  assert.equal(st.selectedRegions.has("Spain::Rioja"), false);

  // SELECT_ONLY_REGION clears countries & other regions
  st = reduce(st, { type: "SELECT_ONLY_REGION", country: "Spain", region: "Rioja" });
  assert.equal(st.selectedCountries.size, 0);
  assert.deepEqual([...st.selectedRegions], ["Spain::Rioja"]);

  // RESET_COUNTRIES clears both
  st = reduce(st, { type: "RESET_COUNTRIES" });
  assert.equal(st.selectedCountries.size, 0);
  assert.equal(st.selectedRegions.size, 0);
});

test("Display shop, link label, and AH basket button always match the winning deal URL", () => {
  const gallNlDeal = makeWine({
    sku: 143553,
    ah_sku: 468846,
    store: "gall",
    buy_url: "https://www.gall.nl/faustino-i-gran-reserva-rood-75cl-143553.html",
    price_eur: 14.99,
  });
  const gallViaAhDeal = makeWine({
    sku: 123563,
    ah_sku: 123563,
    store: "gall",
    buy_url: "https://www.ah.nl/producten/product/wi123563",
    price_eur: 8.36,
  });

  assert.equal(formatStore(gallNlDeal), "Gall & Gall");
  assert.equal(getDisplayStoreMeta(gallNlDeal).buyLabel, "Gall ↗");
  assert.equal(canAddToAhBasket(gallNlDeal), false);

  assert.equal(formatStore(gallViaAhDeal), "Albert Heijn");
  assert.equal(getDisplayStoreMeta(gallViaAhDeal).buyLabel, "AH ↗");
  assert.equal(canAddToAhBasket(gallViaAhDeal), true);

  let st = createInitialState();
  st = reduce(st, { type: "TOGGLE_BASKET", wine: gallNlDeal });
  assert.equal(st.basket.size, 0, "gall.nl deal must not be admitted to AH basket");
  st = reduce(st, { type: "TOGGLE_BASKET", wine: gallViaAhDeal });
  assert.equal(st.basket.size, 1, "ah.nl deal is admitted to AH basket");
});

test("Cross-store SKU collisions are not dropped and single-bottle ties preserve multibuy deals", () => {
  const dekaMultibuy = makeWine({
    sku: 6553,
    store: "dekamarkt",
    title: "I Am Cabernet Sauvignon",
    vivino_wine_id: 2141114,
    price_eur: 5.29,
    regular_price_eur: 5.29,
    is_multibuy: true,
    min_qualifying_qty: 2,
    multibuy_desc: "2 voor 7,99",
    multibuy_effective_unit_eur: 4.0,
    rating: 3.7,
  });
  const dirkSameSku = makeWine({
    sku: 6553,
    store: "dirk",
    title: "I Am Cabernet Sauvignon",
    vivino_wine_id: 2141114,
    price_eur: 5.29,
    regular_price_eur: 5.29,
    rating: 3.7,
  });
  const hoogvlietSamePrice = makeWine({
    sku: 716905000,
    store: "hoogvliet",
    title: "I Am Cabernet Sauvignon",
    vivino_wine_id: 2141114,
    price_eur: 5.29,
    regular_price_eur: 5.29,
    rating: 3.7,
  });

  let st = makeStateWithWines([dirkSameSku, hoogvlietSamePrice, dekaMultibuy]);
  assert.equal(st.catalog.wines.length, 3, "Dirk and DekaMarkt sharing SKU 6553 must both load");
  st = reduce(st, { type: "SET_PRICE_PRESET", presetId: "all" });
  const vm = computeViewModel(st, "2026-12-04");
  assert.equal(vm.universe.length, 1);
  assert.equal(vm.universe[0].store, "dekamarkt");
  assert.equal(vm.universe[0].is_multibuy, true);
  assert.equal(vm.universe[0].multibuy_desc, "2 voor 7,99");
});

test("Full saved-wine journey: no substitution, next-week save baseline, per-listing chart hearts, SKU collision, Picnic URL backup restore, and multibuy+drop", () => {
  const day1Wines = [
    makeWine({
      sku: 485187,
      store: "gall",
      title: "Faustino I Gran Reserva Mythical Vintage 1970",
      wine_type: "red",
      vivino_wine_id: 2061837,
      price_eur: 319.0,
      regular_price_eur: 319.0,
      product_url: "https://www.gall.nl/faustino-1970-485187.html",
      rating: 4.1,
    }),
    makeWine({
      sku: 143553,
      store: "gall",
      title: "Faustino I Gran Reserva",
      wine_type: "red",
      vivino_wine_id: 2061837,
      price_eur: 14.99,
      regular_price_eur: 19.99,
      promo_price_eur: 14.99,
      is_offer: true,
      bonus_start_date: "2026-11-30",
      bonus_end_date: "2026-12-06",
      product_url: "https://www.gall.nl/faustino-143553.html",
      rating: 4.1,
    }),
    makeWine({
      sku: 468846,
      ah_sku: 468846,
      store: "ah",
      title: "Faustino I",
      wine_type: "red",
      vivino_wine_id: 2061837,
      price_eur: 19.99,
      regular_price_eur: 19.99,
      product_url: "https://www.ah.nl/producten/product/wi468846",
      rating: 4.1,
    }),
    makeWine({
      sku: 455377,
      store: "gall",
      title: "Château Haut Bages Libéral",
      wine_type: "red",
      vivino_wine_id: 79269,
      price_eur: 59.0,
      regular_price_eur: 59.0,
      product_url: "https://www.gall.nl/ch%C3%A2teau-haut-bages-liberal-rood-75cl-455377.html",
      rating: 4.1,
    }),
    makeWine({
      sku: 438057,
      store: "gall",
      title: "Château Haut Bages Libéral",
      wine_type: "red",
      vivino_wine_id: 79269,
      price_eur: 65.0,
      regular_price_eur: 65.0,
      product_url: "https://www.gall.nl/ch%C3%A2teau-haut-bages-liberal-rood-75cl-438057.html",
      rating: 4.1,
    }),
    makeWine({
      sku: 163112,
      store: "gall",
      title: "Canti Prosecco Rosé",
      wine_type: "sparkling",
      vivino_wine_id: 9029378,
      price_eur: 7.99,
      regular_price_eur: 10.65,
      promo_price_eur: 7.99,
      is_offer: true,
      bonus_start_date: "2026-11-30",
      bonus_end_date: "2026-12-06",
      product_url: "https://www.gall.nl/canti-rose-163112.html",
      rating: 3.7,
    }),
    makeWine({
      sku: "692268FLS",
      store: "jumbo",
      title: "Martini Bianco 750ML",
      wine_type: "fortified",
      vivino_wine_id: 81971,
      price_eur: 10.29,
      regular_price_eur: 10.29,
      product_url: "https://www.jumbo.com/producten/martini-bianco-692268FLS",
      rating: 3.9,
    }),
    makeWine({
      sku: "625949000",
      store: "hoogvliet",
      title: "Martini Bianco",
      wine_type: "fortified",
      vivino_wine_id: 81971,
      price_eur: 8.99,
      regular_price_eur: 8.99,
      rating: 3.9,
    }),
    makeWine({
      sku: "dgh-274504",
      store: "lidl",
      title: "Chevalier de Dragon Sauternes",
      wine_type: "dessert",
      volume_ml: 500,
      is_standard_75cl: false,
      vivino_wine_id: 10813996,
      price_eur: 12.99,
      regular_price_eur: 12.99,
      product_url: "https://www.degrotehamersma.nl/wijn/wit/274504/chevalier-de-dragon-sauternes/",
      rating: 3.5,
    }),
    makeWine({
      sku: "picnic:s1011432",
      store: "picnic",
      title: "Contedor Vino Spumante Gran Cuvée Brut Rosé",
      wine_type: "sparkling",
      vivino_wine_id: 88001,
      price_eur: 5.99,
      regular_price_eur: 5.99,
      product_url: "https://picnic.app/nl/link/store/product?id=s1011432",
      rating: 3.6,
    }),
    makeWine({
      sku: 124230,
      store: "dekamarkt",
      title: "I Heart Pinot Grigio",
      wine_type: "white",
      match_status: "unmatched",
      vivino_wine_id: null,
      rating: null,
      ratings_count: 0,
      price_eur: 5.49,
      regular_price_eur: 5.49,
    }),
    makeWine({
      sku: 106275,
      store: "gall",
      title: "Château Nenin",
      wine_type: "red",
      vivino_wine_id: 77001,
      price_eur: 79.0,
      regular_price_eur: 79.0,
      rating: 4.1,
    }),
    makeWine({
      sku: 106275,
      ah_sku: 106275,
      store: "ah",
      title: "Undurraga Carménère",
      wine_type: "red",
      vivino_wine_id: 10734,
      price_eur: 5.29,
      regular_price_eur: 5.29,
      rating: 3.6,
    }),
    makeWine({
      sku: "9200310",
      store: "hanos",
      title: "Vallebelbo Moscato d'Asti",
      wine_type: "sparkling",
      vivino_wine_id: 88009,
      price_eur: 8.23,
      regular_price_eur: 8.23,
      is_multibuy: true,
      min_qualifying_qty: 6,
      multibuy_desc: "vanaf 6 stuks €5.45/st",
      multibuy_effective_unit_eur: 5.45,
      rating: 3.9,
    }),
  ];

  // Step 1: Save on Day 1 (2 Dec), including HANOS (all stores) and non-representative listings
  let st = makeStateWithWines(day1Wines);
  st = reduce(st, { type: "SELECT_ALL_STORES" });
  st = reduce(st, { type: "TOGGLE_SAVED", wine: day1Wines[0], todayNl: "2026-12-02" }); // Gall Faustino 1970 (€319)
  st = reduce(st, { type: "TOGGLE_SAVED", wine: day1Wines[2], todayNl: "2026-12-02" }); // AH Faustino I (€19.99)
  st = reduce(st, { type: "TOGGLE_SAVED", wine: day1Wines[3], todayNl: "2026-12-02" }); // Gall Haut Bages 455377 (€59)
  st = reduce(st, { type: "TOGGLE_SAVED", wine: day1Wines[6], todayNl: "2026-12-02" }); // Jumbo Martini (€10.29)
  st = reduce(st, { type: "TOGGLE_SAVED", wine: day1Wines[8], todayNl: "2026-12-02" }); // Lidl 500 ml Sauternes (€12.99)
  st = reduce(st, { type: "TOGGLE_SAVED", wine: day1Wines[9], todayNl: "2026-12-02" }); // Picnic Contedor (€5.99)
  st = reduce(st, { type: "TOGGLE_SAVED", wine: day1Wines[10], todayNl: "2026-12-02" }); // DekaMarkt unmatched
  st = reduce(st, { type: "TOGGLE_SAVED", wine: day1Wines[11], todayNl: "2026-12-02" }); // Gall Château Nenin (106275)
  st = reduce(st, { type: "TOGGLE_SAVED", wine: day1Wines[13], todayNl: "2026-12-02" }); // HANOS Vallebelbo (€8.23)

  // Saving Canti while the chart is in NEXT WEEK preview (where Canti reverts to €10.65)
  // MUST still record today's actual till price (€7.99), never inventing a saved-price drop!
  const cantiNextWeekRow = resolveActivePricing(day1Wines[5], "2026-12-02", "next_week");
  assert.equal(cantiNextWeekRow.checkout_price_eur, 10.65);
  st = reduce(st, { type: "SET_BONUS_MODE", bonusMode: "next_week" });
  st = reduce(st, { type: "TOGGLE_SAVED", wine: cantiNextWeekRow, todayNl: "2026-12-02" });
  assert.equal(st.savedWines.get("gall:163112").saved_price_eur, 7.99);
  st = reduce(st, { type: "SET_BONUS_MODE", bonusMode: "current" });
  const day1Sum = computeSavedSummary(st, "2026-12-02");
  // Canti is on Bonus today (€7.99 vs €10.65) so it belongs in Cheaper now, with no fake saved-price drop
  assert.equal(day1Sum.cheaperNowCount, 1);
  const day1Canti = day1Sum.items.find((i) => i.key === "gall:163112");
  assert.equal(day1Canti.dealKind, "cheaper_now");
  assert.equal(day1Canti.priceDrop, null);
  assert.equal(day1Canti.hasBonusNow, true);

  // Each chart-eligible saved listing gets its OWN chart heart at its OWN price
  const stAll = reduce(st, { type: "SET_PRICE_PRESET", presetId: "all" });
  const vmChart = computeViewModel(stAll, "2026-12-02");
  const ahFaustinoPt = vmChart.universe.find((u) => getListingKey(u) === "ah:468846");
  const gallFaustinoPt = vmChart.universe.find((u) => getListingKey(u) === "gall:143553");
  const f1970Pt = vmChart.universe.find((u) => getListingKey(u) === "gall:485187");
  assert.ok(ahFaustinoPt, "AH €19.99 Faustino gets its own point in vm.universe");
  assert.equal(ahFaustinoPt.price_eur, 19.99);
  assert.equal(isWineSaved(ahFaustinoPt, st.savedWines, st.catalog), true);
  assert.equal(isWineSaved(gallFaustinoPt, st.savedWines, st.catalog), false, "Gall €14.99 Faustino is NOT marked saved");
  assert.ok(f1970Pt, "Gall €319 Faustino 1970 gets its own heart point in vm.universe");
  assert.equal(f1970Pt.price_eur, 319.0);
  assert.equal(isWineSaved(f1970Pt, st.savedWines, st.catalog), true);
  // Shared SKU 106275 collision: only Gall Château Nenin is saved, not AH Undurraga
  assert.equal(isWineSaved(day1Wines[11], st.savedWines, st.catalog), true);
  assert.equal(isWineSaved(day1Wines[12], st.savedWines, st.catalog), false);

  // Persist Day 1 saved list into first-party cookie jar (store, SKU, till price, date, title, product_url)
  const cookieJar = createMockCookieJar();
  persistSavedWines(st.savedWines, cookieJar);
  assert.ok(cookieJar.writes.length >= 1);
  assert.match(cookieJar.writes[0], /^aw_saved_0=[A-Za-z0-9_-]+; Path=\/; Max-Age=34560000; SameSite=Lax; Secure$/);

  // Step 2: Load Day 2 catalogue (4 Dec):
  // - Gall Haut Bages 455377 (€59) disappears; 438057 (€65) remains -> MUST NOT substitute!
  // - Canti rises €7.99 -> €8.49 (still on Bonus vs €10.65) -> stays out of cheaper_now
  // - Jumbo Martini drops €10.29 -> €9.99
  // - Lidl Sauternes drops €12.99 -> €9.99 (till price)
  // - Picnic Contedor changes SKU from "picnic:s1011432" to "s1011432" with SAME product_url and drops €5.99 -> €5.10
  // - HANOS Vallebelbo drops €8.23 -> €7.57 while keeping 6-pack multibuy
  // - DekaMarkt I Heart Pinot Grigio gains Vivino match
  const day2Wines = [
    day1Wines[0],
    day1Wines[1],
    day1Wines[2],
    // day1Wines[3] (gall:455377) is GONE! Only gall:438057 remains:
    day1Wines[4],
    makeWine({ ...day1Wines[5], price_eur: 8.49, promo_price_eur: 8.49 }),
    makeWine({ ...day1Wines[6], price_eur: 9.99, regular_price_eur: 9.99 }),
    day1Wines[7],
    makeWine({ ...day1Wines[8], price_eur: 9.99, regular_price_eur: 9.99 }),
    makeWine({
      ...day1Wines[9],
      sku: "s1011432",
      price_eur: 5.1,
      promo_price_eur: 5.1,
      regular_price_eur: 5.99,
      is_offer: true,
      bonus_start_date: "2026-12-03",
      bonus_end_date: "2026-12-09",
    }),
    makeWine({ ...day1Wines[10], match_status: "matched", vivino_wine_id: 2415832, rating: 3.6, ratings_count: 5200 }),
    day1Wines[11],
    day1Wines[12],
    makeWine({ ...day1Wines[13], price_eur: 7.57, regular_price_eur: 7.57 }),
  ];

  // Reload saved list from cookie jar on Day 2
  clearSavedSummaryCache();
  const reloadedSaved = loadPersistedSaved(cookieJar);
  assert.equal(reloadedSaved.size, st.savedWines.size);
  let stDay2 = createInitialState(null, reloadedSaved);
  stDay2 = reduce(stDay2, { type: "CATALOG_MERGED", wines: day2Wines, superLoaded: true, extraLoaded: true });
  stDay2 = reduce(stDay2, { type: "SELECT_ALL_STORES" });

  const sumDay2 = getCachedSavedSummary(stDay2, "2026-12-04");
  assert.equal(getCachedSavedSummary(stDay2, "2026-12-04"), sumDay2, "memoised cache hit");

  // Haut Bages 455377 vanished -> MUST be missing (no substitution to €65 438057!)
  const hautBages = sumDay2.items.find((i) => i.key === "gall:455377");
  assert.equal(hautBages.dealKind, "missing");
  assert.equal(hautBages.wine, null);
  assert.equal(hautBages.meta.title, "Château Haut Bages Libéral");

  // 5 cheaper today: 4 saved-price drops (Jumbo Martini, Lidl Sauternes, Picnic Contedor via URL, HANOS Vallebelbo)
  // + Canti still on Bonus today (€8.49 vs €10.65 regular, though priceDrop is null since €8.49 > €7.99 saved)
  assert.equal(sumDay2.cheaperNowCount, 5);
  const martiniItem = sumDay2.items.find((i) => i.key === "jumbo:692268FLS");
  assert.equal(martiniItem.dealKind, "cheaper_now");
  assert.equal(martiniItem.priceDrop.fromPrice, 10.29);
  assert.equal(martiniItem.priceDrop.toPrice, 9.99);
  assert.equal(isSavedWineCheaperNow(martiniItem.wine, stDay2.savedWines, stDay2.catalog), true);

  const f1970Item = sumDay2.items.find((i) => i.key === "gall:485187");
  assert.equal(f1970Item.dealKind, "regular");
  assert.equal(isSavedWineCheaperNow(f1970Item.wine, stDay2.savedWines, stDay2.catalog), false);

  const picnicItem = sumDay2.items.find((i) => i.key === "picnic:picnic:s1011432");
  assert.equal(picnicItem.dealKind, "cheaper_now");
  assert.equal(picnicItem.wine.sku, "s1011432");
  assert.equal(picnicItem.priceDrop.fromPrice, 5.99);
  assert.equal(picnicItem.priceDrop.toPrice, 5.1);

  const hanosItem = sumDay2.items.find((i) => i.key === "hanos:9200310");
  assert.equal(hanosItem.dealKind, "cheaper_now");
  assert.equal(hanosItem.priceDrop.fromPrice, 8.23);
  assert.equal(hanosItem.priceDrop.toPrice, 7.57);
  assert.equal(hanosItem.wine.is_multibuy, true);
  assert.equal(hanosItem.wine.multibuy_desc, "vanaf 6 stuks €5.45/st");

  // Canti is on Bonus today (€8.49 vs €10.65 regular) -> cheaper_now via Bonus, with priceDrop === null
  const cantiDay2 = sumDay2.items.find((i) => i.key === "gall:163112");
  assert.equal(cantiDay2.dealKind, "cheaper_now");
  assert.equal(cantiDay2.hasBonusNow, true);
  assert.equal(cantiDay2.priceDrop, null);
  assert.equal(isSavedWineCheaperNow(cantiDay2.wine, stDay2.savedWines, stDay2.catalog), true);
  assert.equal(
    sumDay2.items.filter((i) => i.dealKind === "cheaper_now").length,
    sumDay2.cheaperNowCount,
    "Header cheaper count matches Cheaper now section 1:1"
  );
});

function createMockCookieJar() {
  const store = new Map();
  const writes = [];
  return {
    writes,
    store,
    get cookie() {
      return [...store.entries()].map(([k, v]) => `${k}=${v}`).join("; ");
    },
    set cookie(header) {
      writes.push(header);
      const parts = header.split(";").map((p) => p.trim());
      const [first, ...attrs] = parts;
      const eq = first.indexOf("=");
      if (eq <= 0) return;
      const name = first.slice(0, eq);
      const val = first.slice(eq + 1);
      const maxAgeAttr = attrs.find((a) => /^max-age=/i.test(a));
      const maxAge = maxAgeAttr ? Number(maxAgeAttr.split("=")[1]) : null;
      if (maxAge === 0 || val === "") {
        store.delete(name);
      } else {
        store.set(name, val);
      }
    },
  };
}

test("First-party chunked cookie storage splits large saved lists without dropping and expires stale chunks", () => {
  const jar = createMockCookieJar();
  const bigMap = new Map();
  for (let i = 0; i < 65; i += 1) {
    const sku = `sku-${100000 + i}`;
    const key = `ah:${sku}`;
    bigMap.set(key, {
      key,
      store: "ah",
      sku,
      saved_price_eur: +(6.99 + (i % 15)).toFixed(2),
      saved_at: "2026-12-04",
      title: `Château Example Grand Cru Réserve #${i}`,
      product_url: `https://www.ah.nl/producten/product/wi${100000 + i}/chateau-example-grand-cru-${i}`,
    });
  }

  persistSavedWines(bigMap, jar);
  assert.ok(jar.store.size >= 3, `Expected >= 3 cookie chunks for 65 saved wines, got ${jar.store.size}`);
  for (const [name, val] of jar.store.entries()) {
    assert.match(name, /^aw_saved_\d+$/);
    assert.ok(val.length <= 3500, `Chunk ${name} exceeded 3500 chars (${val.length})`);
  }
  for (const w of jar.writes) {
    assert.ok(w.includes("Path=/; Max-Age=34560000; SameSite=Lax; Secure"));
  }

  const loaded = loadPersistedSaved(jar);
  assert.equal(loaded.size, 65, "Every single one of 65 saved wines round-trips across chunks");
  assert.equal(loaded.get("ah:sku-100064").title, "Château Example Grand Cru Réserve #64");
  assert.equal(
    loaded.get("ah:sku-100064").product_url,
    "https://www.ah.nl/producten/product/wi100064/chateau-example-grand-cru-64"
  );

  // Shrink to 1 wine -> higher-index chunks must be expired so reload returns exactly 1
  const single = new Map([["ah:sku-100000", bigMap.get("ah:sku-100000")]]);
  persistSavedWines(single, jar);
  assert.equal(jar.store.size, 1);
  assert.equal(jar.store.has("aw_saved_0"), true);
  assert.equal(jar.store.has("aw_saved_1"), false);
  const loadedSingle = loadPersistedSaved(jar);
  assert.equal(loadedSingle.size, 1);
  assert.equal(loadedSingle.get("ah:sku-100000").saved_price_eur, 6.99);

  // Clear all -> expires aw_saved_0
  persistSavedWines(new Map(), jar);
  assert.equal(jar.store.size, 0);
  assert.equal(loadPersistedSaved(jar).size, 0);
});

test("Chart legend keeps Bonus copy and labels saved cheaper count for next week during preview", () => {
  const html = buildChartLegendHtml({
    topCount: 12,
    offerCount: 3,
    offerLabel: "Bonus",
    notBestValueCount: 40,
    savedCount: 2,
    savedCheaperCount: 1,
    savedCheaperLabel: "Cheaper next week",
  });
  assert.match(html, /Bonus <strong class="lg-num lg-desktop-only">3<\/strong>/);
  assert.match(html, /Cheaper next week <strong class="lg-num">1<\/strong>/);
  assert.doesNotMatch(html, /Cheaper now/);
});

test("HEMA card multibuy keeps its conditions and the single-bottle shelf price", () => {
  const wine = makeWine({
    store: "hema",
    price_eur: 4.99,
    regular_price_eur: 4.99,
    is_multibuy: true,
    min_qualifying_qty: 2,
    promo_eligibility: "CARD_ONLY",
    multibuy_desc: "2 voor 8.49, met je hema pas",
    multibuy_effective_unit_eur: 4.25,
  });
  const price = resolveActivePricing(wine);
  assert.equal(getDisplayStoreMeta(wine).group, "supermarket");
  assert.equal(price.checkout_price_eur, 4.99);
  assert.equal(price.checkout_multibuy_effective_unit_eur, 4.25);
  assert.equal(price.multibuy_desc, wine.multibuy_desc);
});

test("A bottle reduced on its own keeps that price beside a multibuy, and next week keeps only what still runs", () => {
  const wine = makeWine({
    store: "hanos",
    price_eur: 7.2,
    regular_price_eur: 8.17,
    promo_price_eur: 7.2,
    is_multibuy: true,
    multibuy_desc: "vanaf 6 stuks €5.45/st",
    multibuy_effective_unit_eur: 5.45,
  });
  const now = resolveActivePricing(wine, "2026-12-25");
  assert.deepEqual([now.price_eur, now.price_was_eur, now.multibuy_desc], [7.2, 8.17, wine.multibuy_desc]);

  const until = (day) => resolveActivePricing({ ...wine, bonus_end_date: day }, "2026-12-25", "next_week");
  assert.deepEqual([until("2027-01-03").price_eur, until("2027-01-03").is_multibuy], [7.2, true]);
  assert.deepEqual([until("2026-12-27").price_eur, until("2026-12-27").is_multibuy], [8.17, false]);

  const card = { ...makeWine(), card_price_eur: 8.99 };
  assert.equal(resolveActivePricing(card, "2026-12-25", "next_week").card_price_eur, 8.99, "a standing card price");
  assert.equal(resolveActivePricing({ ...card, bonus_end_date: "2026-12-27" }, "2026-12-25", "next_week").card_price_eur, null);
});
