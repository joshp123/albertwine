import assert from "node:assert/strict";
import test from "node:test";

import {
  clearSavedBeersForCountry,
  computeSavedBeerSummary,
  computeViewModel,
  getDefaultStoreIds,
  getDefaultStyleKeys,
  getPackListingKey,
  isPackSaved,
  isSavedBeerCheaperNow,
  loadPersistedSavedBeers,
  persistSavedBeers,
  resolvePackPricing,
  toggleSavedBeerPack,
} from "../src/core.js";
import { buildChartLegendHtml } from "../../shared/render.js";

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

function makeBeer(overrides = {}) {
  return {
    bid: 1001,
    display_name: "Test Pilsner",
    brewery: "Test Brewery",
    country: "Netherlands",
    tab: "beer",
    style: "Pilsner",
    style_group: "pils_lager",
    abv: 5.0,
    rating: 3.45,
    ratings_count: 15000,
    packs: [],
    ...overrides,
  };
}

function makeState(overrides = {}) {
  const country = overrides.country || "nl";
  return {
    country,
    tabs: new Set(["beer"]),
    axis: "ppl",
    selectedStyles: getDefaultStyleKeys(),
    selectedCountries: new Set(),
    stores: new Set(getDefaultStoreIds(country)),
    bonusMode: "current",
    minPrice: 1.0,
    maxPrice: 8.0,
    sortBy: "rating",
    savedBeers: new Map(),
    ...overrides,
  };
}

test("NL & UK saved beers track exact pack, separate UK loyalty cards as card-only, and never substitute packs", () => {
  const nlBeersDay1 = [
    makeBeer({
      bid: 101,
      display_name: "Hertog Jan Pilsener",
      packs: [
        {
          store: "ah",
          sku: "210145",
          pack_label: "24 × 300 ml",
          pack_count: 24,
          unit_ml: 300,
          volume_l: 7.2,
          price_eur: 19.99,
          regular_price_eur: 19.99,
          url: "https://www.ah.nl/producten/product/wi210145",
          upcoming_bonus: {
            price_eur: 14.99,
            start_date: "2026-12-07",
            end_date: "2026-12-13",
            min_qty: 1,
          },
        },
        {
          store: "jumbo",
          sku: "99001",
          pack_label: "6 × 300 ml",
          pack_count: 6,
          unit_ml: 300,
          volume_l: 1.8,
          price_eur: 6.49,
          regular_price_eur: 6.49,
          url: "https://www.jumbo.com/producten/hertog-jan-6-pack-99001",
        },
      ],
    }),
    makeBeer({
      bid: 102,
      display_name: "Heineken",
      packs: [
        {
          store: "picnic",
          sku: "picnic:s1045913",
          pack_label: "6 × 500 ml",
          pack_count: 6,
          unit_ml: 500,
          volume_l: 3.0,
          price_eur: 8.79,
          regular_price_eur: 8.79,
          multibuy: { effective_eur: 6.59, min_qty: 2, discount_desc: "2e halve prijs" },
          url: "https://picnic.app/nl/link/store/product?id=s1045913",
        },
      ],
    }),
    makeBeer({
      bid: 103,
      display_name: "Brouwers Pilsener",
      packs: [
        {
          store: "ah",
          sku: "601598",
          pack_label: "750 ml",
          pack_count: 1,
          unit_ml: 750,
          volume_l: 0.75,
          price_eur: 2.99,
          regular_price_eur: 3.99,
          price_was_eur: 3.99,
          is_bonus: true,
          bonus_start_date: "2026-11-30",
          bonus_end_date: "2026-12-06",
          url: "https://www.ah.nl/producten/product/wi601598",
        },
      ],
    }),
  ];

  const ukBeers = [
    makeBeer({
      bid: 201,
      display_name: "Cruzcampo Sevilla",
      country: "Spain",
      packs: [
        {
          store: "tesco_uk",
          sku: "390101038",
          pack_label: "15 × 440 ml",
          pack_count: 15,
          unit_ml: 440,
          volume_l: 6.6,
          price_eur: 17.0,
          regular_price_eur: 17.0,
          card_price_eur: 14.0,
          card_label: "Clubcard",
          discount_desc: "£14.00 Clubcard Price",
          url: "https://www.tesco.com/groceries/en-GB/products/390101038",
        },
        {
          store: "asda_uk",
          sku: "9221259",
          pack_label: "18 × 440 ml",
          pack_count: 18,
          unit_ml: 440,
          volume_l: 7.92,
          price_eur: 10.0,
          regular_price_eur: 14.0,
          price_was_eur: 14.0,
          is_bonus: true,
          discount_desc: "Rollback",
          url: "https://www.asda.com/groceries/product/9221259",
        },
      ],
    }),
  ];

  let saved = new Map();
  // Saving AH Hertog Jan while previewing next_week (€14.99) MUST still record today's shelf price (€19.99)
  const ahNextPreview = resolvePackPricing(nlBeersDay1[0].packs[0], 5.0, "2026-12-04", {
    bonusMode: "next_week",
  });
  assert.equal(ahNextPreview.price_eur, 14.99);
  saved = toggleSavedBeerPack(saved, {
    beer: nlBeersDay1[0],
    pack: ahNextPreview,
    allBeers: nlBeersDay1,
    todayIso: "2026-12-04",
    country: "nl",
  });
  assert.equal(saved.get("ah:210145").saved_price_eur, 19.99);

  // Also save non-representative Jumbo 6-pack, Picnic Heineken, AH Brouwers Bonus, plus both UK packs
  saved = toggleSavedBeerPack(saved, {
    beer: nlBeersDay1[0],
    pack: nlBeersDay1[0].packs[1],
    allBeers: nlBeersDay1,
    todayIso: "2026-12-04",
    country: "nl",
  });
  saved = toggleSavedBeerPack(saved, {
    beer: nlBeersDay1[1],
    pack: nlBeersDay1[1].packs[0],
    allBeers: nlBeersDay1,
    todayIso: "2026-12-04",
    country: "nl",
  });
  saved = toggleSavedBeerPack(saved, {
    beer: nlBeersDay1[2],
    pack: nlBeersDay1[2].packs[0],
    allBeers: nlBeersDay1,
    todayIso: "2026-12-04",
    country: "nl",
  });
  saved = toggleSavedBeerPack(saved, {
    beer: ukBeers[0],
    pack: ukBeers[0].packs[0],
    allBeers: ukBeers,
    todayIso: "2026-12-04",
    country: "gb",
  });
  saved = toggleSavedBeerPack(saved, {
    beer: ukBeers[0],
    pack: ukBeers[0].packs[1],
    allBeers: ukBeers,
    todayIso: "2026-12-04",
    country: "gb",
  });

  // Persist to bc_saved_* cookie jar and reload
  const jar = createMockCookieJar();
  persistSavedBeers(saved, jar);
  assert.match(jar.writes[0], /^bc_saved_0=[A-Za-z0-9_-]+; Path=\/; Max-Age=34560000; SameSite=Lax; Secure$/);
  const reloaded = loadPersistedSavedBeers(jar);
  assert.equal(reloaded.size, 6);
  assert.equal(reloaded.get("tesco_uk:390101038").pack_label, "15 × 440 ml");

  // Day 2 NL: Jumbo 6-pack delisted (must NOT substitute AH 24-pack!), Picnic SKU renumbered with price drop
  const nlBeersDay2 = [
    makeBeer({ ...nlBeersDay1[0], packs: [nlBeersDay1[0].packs[0]] }),
    makeBeer({
      ...nlBeersDay1[1],
      packs: [
        {
          ...nlBeersDay1[1].packs[0],
          sku: "s1045913",
          price_eur: 7.99,
          regular_price_eur: 7.99,
        },
      ],
    }),
    nlBeersDay1[2],
  ];

  // NL view sees ONLY NL saved beers (4), with 2 cheaper now (AH Brouwers Bonus + Picnic drop via URL!)
  const nlState = makeState({ country: "nl", savedBeers: reloaded });
  const nlSum = computeSavedBeerSummary(nlBeersDay2, nlState, "2026-12-04");
  assert.equal(nlSum.totalCount, 4);
  assert.equal(nlSum.cheaperNowCount, 2);
  assert.equal(nlSum.items.find((i) => i.key === "jumbo:99001").dealKind, "missing");
  assert.equal(nlSum.items.find((i) => i.key === "jumbo:99001").pack, null);
  const picnicHit = nlSum.items.find((i) => i.key === "picnic:picnic:s1045913");
  assert.equal(picnicHit.dealKind, "cheaper_now");
  assert.equal(picnicHit.priceDrop.fromPrice, 8.79);
  assert.equal(picnicHit.priceDrop.toPrice, 7.99);
  assert.equal(nlSum.items.find((i) => i.key === "ah:210145").dealKind, "bonus_next");

  // UK view sees ONLY UK saved beers (2): Asda Offer is cheaper_now; Tesco Clubcard stays card_only!
  const ukState = makeState({ country: "gb", savedBeers: reloaded });
  const ukSum = computeSavedBeerSummary(ukBeers, ukState, "2026-12-04");
  assert.equal(ukSum.totalCount, 2);
  assert.equal(ukSum.cheaperNowCount, 1);
  const asdaItem = ukSum.items.find((i) => i.key === "asda_uk:9221259");
  const tescoItem = ukSum.items.find((i) => i.key === "tesco_uk:390101038");
  assert.equal(asdaItem.dealKind, "cheaper_now");
  assert.equal(tescoItem.dealKind, "card_only");
  assert.equal(isSavedBeerCheaperNow(tescoItem.pack, reloaded, ukBeers), false);
  assert.equal(isSavedBeerCheaperNow(asdaItem.pack, reloaded, ukBeers), true);

  // Per-listing chart hearts: both Asda (representative) and Tesco (non-representative) appear in vm.universe
  const ukVm = computeViewModel(ukBeers, ukState);
  const tescoPt = ukVm.universe.find((p) => p.listingKey === "tesco_uk:390101038");
  const asdaPt = ukVm.universe.find((p) => p.listingKey === "asda_uk:9221259");
  assert.ok(asdaPt && !asdaPt.isSavedExtra);
  assert.ok(tescoPt && tescoPt.isSavedExtra, "Non-representative saved UK pack gets its own chart heart");
  assert.equal(isPackSaved(tescoPt.bp, reloaded, ukBeers), true);
  assert.equal(getPackListingKey(tescoPt.bp), "tesco_uk:390101038");

  // Clearing UK saved beers leaves NL saved beers untouched
  const afterClearUk = clearSavedBeersForCountry(reloaded, "gb");
  assert.equal(afterClearUk.size, 4);
  assert.equal(afterClearUk.has("tesco_uk:390101038"), false);
  assert.equal(afterClearUk.has("ah:210145"), true);
});

test("Beerculator bc_saved_* cookie chunks split 65 saved packs without dropping and expire stale chunks", () => {
  const jar = createMockCookieJar();
  const big = new Map();
  for (let i = 0; i < 65; i += 1) {
    const sku = `b${200000 + i}`;
    const key = `ah:${sku}`;
    big.set(key, {
      key,
      store: "ah",
      sku,
      saved_price_eur: +(2.49 + (i % 10)).toFixed(2),
      saved_at: "2026-12-04",
      title: `Craft Double IPA Batch #${i}`,
      pack_label: "4 × 330 ml",
      product_url: `https://www.ah.nl/producten/product/wi${200000 + i}`,
    });
  }
  persistSavedBeers(big, jar);
  assert.ok(jar.store.size >= 3, `Expected >= 3 chunks, got ${jar.store.size}`);
  for (const [name, val] of jar.store.entries()) {
    assert.match(name, /^bc_saved_\d+$/);
    assert.ok(val.length <= 3500);
  }
  const loaded = loadPersistedSavedBeers(jar);
  assert.equal(loaded.size, 65);
  assert.equal(loaded.get("ah:b200064").pack_label, "4 × 330 ml");

  persistSavedBeers(new Map(), jar);
  assert.equal(jar.store.size, 0);
  assert.equal(loadPersistedSavedBeers(jar).size, 0);
});

test("buildChartLegendHtml uses Bonus for NL, Offer for UK, and next-week label during preview", () => {
  const todayHtml = buildChartLegendHtml({
    topCount: 10,
    offerCount: 2,
    notBestValueCount: 30,
    savedCount: 1,
    savedCheaperCount: 1,
  });
  assert.match(todayHtml, /Bonus <strong class="lg-num lg-desktop-only">2<\/strong>/);
  assert.match(todayHtml, /Cheaper now <strong class="lg-num">1<\/strong>/);

  const ukHtml = buildChartLegendHtml({
    topCount: 10,
    offerCount: 4,
    offerLabel: "Offer",
    notBestValueCount: 30,
  });
  assert.match(ukHtml, /Offer <strong class="lg-num lg-desktop-only">4<\/strong>/);
  assert.doesNotMatch(ukHtml, /Bonus/);

  const nextWeekHtml = buildChartLegendHtml({
    topCount: 10,
    offerCount: 2,
    notBestValueCount: 30,
    savedCount: 1,
    savedCheaperCount: 1,
    savedCheaperLabel: "Cheaper next week",
  });
  assert.match(nextWeekHtml, /Cheaper next week <strong class="lg-num">1<\/strong>/);
  assert.doesNotMatch(nextWeekHtml, /Cheaper now/);
});
