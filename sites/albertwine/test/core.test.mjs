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
  clearViewModelCache,
  computeViewModel,
  deduplicateByVivino,
  getBottleStyle,
  getCachedViewModel,
  isChartEligible,
  isValidVolume,
  resolveActivePricing,
  searchAllWines,
} from "../src/core.js";
import {
  createInitialState,
  loadPersistedStores,
  persistSelectedStores,
  reduce,
} from "../src/state.js";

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
    promo_price_eur: 4.87,
    bonus_start_date: "2026-11-30",
    bonus_end_date: "2026-12-06",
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
  assert.equal(vm.listedKeys.has("201"), false, "3.3★ below 3.5★ floor is excluded");
  assert.equal(vm.listedKeys.has("202"), false, "3.7★ at €6.49 beaten by 4.1★ at €5.99 is excluded");
  assert.equal(vm.listedKeys.has("dirk:1"), true, "everyday 4.3★ winner remains on true next-week frontier");
  assert.equal(vm.listedKeys.has("203"), true, "4.1★ next-week Bonus at €5.99 earns a spot on the frontier");
  assert.equal(vm.tableRows.find((r) => r.sku === 203).is_next_week_preview, true);
  assert.equal(vm.dealCounts.next_week, 3, "non-drop upcoming_bonus excluded from dealCounts.next_week");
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

  assert.equal(isValidVolume(ahBox), true);
  assert.equal(isChartEligible(ahBox), true);
  assert.equal(isValidVolume(gallBib), true);
  assert.equal(isValidVolume(jeroboam), false);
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
    assert.ok(vm1.listedKeys.has(String(r.sku)));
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
