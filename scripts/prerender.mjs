#!/usr/bin/env node
/**
 * Build-time static prerenderer for Albert Wine and Beerculator.
 * Imports the exact domain core + shared HTML builders used in the browser
 * so initial HTML paints the default view immediately with zero JS blocking.
 *
 * Usage:
 *   node scripts/prerender.mjs --site wine [--data-dir sites/albertwine/data]
 *   node scripts/prerender.mjs --site beer [--data-dir sites/beerculator/data]
 */

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  buildChartLegendHtml,
  buildDesktopRowInnerHtml,
  buildHeartBtnHtml,
  buildMobileCardInnerHtml,
  escapeHtml,
  formatReviewsShort,
  safeHttpUrl,
} from "../sites/shared/render.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..");

const reviewsText = (n) => `${formatReviewsShort(n)} reviews`;

function parseArgs(argv) {
  let site = null;
  let dataDir = null;
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--site") site = argv[++i];
    else if (argv[i] === "--data-dir") dataDir = argv[++i];
  }
  if (site !== "wine" && site !== "beer") {
    throw new Error("Usage: prerender.mjs --site <wine|beer> [--data-dir <dir>]");
  }
  return { site, dataDir };
}

function readJson(filePath) {
  return JSON.parse(fs.readFileSync(filePath, "utf8"));
}

function formatShortWeekday(isoDate) {
  if (!isoDate) return "";
  const d = new Date(`${isoDate}T12:00:00Z`);
  if (Number.isNaN(d.getTime())) return isoDate;
  return d.toLocaleDateString("en-GB", { weekday: "short" });
}

async function prerenderWine(dataDir) {
  const core = await import("../sites/albertwine/src/core.js");
  const stateMod = await import("../sites/albertwine/src/state.js");

  const summary = readJson(path.join(dataDir, "summary.json"));
  const frontier = readJson(path.join(dataDir, "wines-frontier.json")).wines || [];
  const superPath = path.join(dataDir, "wines-supermarkets.json");
  const superRest = fs.existsSync(superPath) ? readJson(superPath).wines || [] : [];

  let st = stateMod.createInitialState(null, new Map());
  st = stateMod.reduce(st, {
    type: "CATALOG_MERGED",
    wines: frontier,
    summary,
  });
  if (superRest.length || fs.existsSync(superPath)) {
    st = stateMod.reduce(st, {
      type: "CATALOG_MERGED",
      wines: superRest,
      superLoaded: true,
    });
  }
  const vm = core.getCachedViewModel(st);

  const typeNavHtml = core.WINE_TYPES.map((t) => {
    const isAct = st.wineType === t.id;
    const cnt = summary?.supermarket_type_totals?.[t.id] ?? vm.countsByType[t.id] ?? 0;
    return (
      `<button type="button" class="type-btn${isAct ? " active" : ""}" data-wine-type="${t.id}" ` +
      `role="tab" aria-selected="${isAct}">` +
      `<span class="tab-label-row"><span class="tab-dot ${t.dotClass}"></span><span>${escapeHtml(t.label)}</span></span>` +
      `<span class="type-count">${cnt.toLocaleString("en-US")}</span>` +
      `</button>`
    );
  }).join("");

  const legendHtml = buildChartLegendHtml({
    topCount: vm.tableRows.length,
    offerCount: vm.listedBonusCount,
    offerLabel: "Bonus",
    notBestValueCount: vm.lowerRatedCount,
  });

  const euros = (v) => `€${Number.isInteger(v) ? v : v.toFixed(2)}`;
  const rangeTxt =
    vm.isUnboundedMin && vm.isUnboundedMax
      ? "all prices"
      : vm.isUnboundedMin
        ? `under ${euros(vm.effMax)}`
        : vm.isUnboundedMax
          ? `${euros(vm.effMin)}+`
          : `${euros(vm.effMin)}–${euros(vm.effMax)}`;
  const nTop = vm.tableRows.length;
  const nBudget = vm.inBudgetTotal.toLocaleString("en-US");
  const totalAllShops = summary?.total_distinct_rated || 0;

  const summaryHtml =
    `<span class="summary-stat"><strong>${nTop}</strong> top picks</span>` +
    (vm.isUnboundedMin && vm.isUnboundedMax
      ? ""
      : `<span class="summary-stat"><strong>${nBudget}</strong> ${escapeHtml(rangeTxt)}</span>`) +
    `<button type="button" class="chart-scale-link">Include wholesale &amp; specialists (${totalAllShops.toLocaleString("en-US")})</button>`;

  const mobileCountHtml =
    `<span class="m-count-stat"><strong>${nTop}</strong> top picks</span>` +
    (vm.isUnboundedMin && vm.isUnboundedMax
      ? ""
      : `<span class="m-count-stat"><strong>${nBudget}</strong> ${escapeHtml(rangeTxt)}</span>`);

  const presetHtml = core.PRICE_PRESETS.map((p) => {
    const isAct = p.id === st.priceWindow.presetId;
    return `<button type="button" class="seg-btn${isAct ? " active" : ""}" data-preset-id="${p.id}" aria-pressed="${isAct}">${escapeHtml(p.label)}</button>`;
  }).join("");

  function wineOriginParts(w) {
    const { location, grape } = core.getOriginParts(w);
    const parts = [];
    if (location) parts.push({ text: location });
    if (grape) parts.push({ text: grape, className: "origin-grape" });
    return parts;
  }

  function winePriceModel(w) {
    const price = w.price_eur;
    const promoWas = w.price_was_eur ?? null;
    const cardPrice = w.card_price_eur ?? null;
    const multibuyEff = w.multibuy_effective_unit_eur ?? null;
    const upcomingPrice = w.upcoming_bonus ? w.upcoming_bonus.price_eur : null;
    const pct = promoWas ? Math.round((1 - price / promoWas) * 100) : null;
    const cardTag =
      !promoWas && !w.is_multibuy && cardPrice
        ? w.promo_eligibility === "GALL_CARD"
          ? w.store === "ah"
            ? `€${cardPrice.toFixed(2)} online at AH with linked Gall & Gall Premium card`
            : `€${cardPrice.toFixed(2)} with Gall & Gall Premium card`
          : `€${cardPrice.toFixed(2)} with loyalty card`
        : null;
    return {
      currency: "€",
      price,
      priceWas: promoWas,
      unitSuffix: w.is_non_standard_size ? "/750 ml" : "",
      pillText: pct != null ? `Bonus −${pct}%` : null,
      extraNote: promoWas && w.is_online_only_offer ? "Online only" : null,
      multibuyDesc: w.multibuy_desc,
      multibuyEffNote:
        !promoWas &&
        w.is_multibuy &&
        multibuyEff &&
        !String(w.multibuy_desc || "").includes("€")
          ? `€${multibuyEff.toFixed(2)} each`
          : null,
      cardTag,
      subNote:
        !promoWas && !w.is_multibuy && !cardPrice && w.upcoming_bonus && upcomingPrice != null
          ? `From ${formatShortWeekday(w.upcoming_bonus.start_date)} €${upcomingPrice.toFixed(2)}`
          : null,
      sizeNote: w.is_non_standard_size
        ? `€${w.checkout_price_eur.toFixed(2)} for ${w.size_badge}`
        : null,
    };
  }

  function buyCellHtml(w, { tableSlots = false } = {}) {
    const sm = core.getDisplayStoreMeta(w);
    const href = safeHttpUrl(w.buy_url);
    const isHamersma = Boolean(href && href.includes("degrotehamersma.nl"));
    const label = isHamersma ? "Hamersma review ↗" : sm.buyLabel;
    const link = href
      ? `<a class="buy-link${isHamersma ? " buy-link-muted" : ""}" href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)}</a>`
      : `<span class="cell-muted">${escapeHtml(sm.shortLabel)}</span>`;
    const savedKey = core.getListingKey(w);
    const heart = savedKey ? buildHeartBtnHtml({ saved: false, savedKey, title: w.title }) : "";
    const canBasket = core.canAddToAhBasket(w);
    const basketSlot = canBasket
      ? `<button type="button" class="basket-add-btn" data-ah-sku="${w.ah_sku}" aria-label="Add to AH basket" title="Add to AH basket">+</button>`
      : tableSlots
        ? `<span class="basket-slot-spacer" aria-hidden="true"></span>`
        : "";
    return `<div class="buy-cell${tableSlots ? " buy-cell-slots" : ""}">${link}${basketSlot}${heart}</div>`;
  }

  const desktopRows = [];
  const mobileCards = [];
  for (const w of vm.tableRows) {
    const originParts = wineOriginParts(w);
    const sm = core.getDisplayStoreMeta(w);
    const detailKey = core.getListingKey(w);
    const priceModel = winePriceModel(w);
    const otherStores = (w.otherStores || []).map((o) => ({
      shortLabel: core.getDisplayStoreMeta(o).shortLabel,
      price: o.price_eur,
    }));

    desktopRows.push(
      `<tr data-sku="${escapeHtml(detailKey)}">${buildDesktopRowInnerHtml({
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
        buyHtml: buyCellHtml(w, { tableSlots: true }),
      })}</tr>`
    );

    mobileCards.push(
      `<article class="m-row" data-sku="${escapeHtml(detailKey)}">${buildMobileCardInnerHtml({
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
        buyHtml: buyCellHtml(w),
      })}</article>`
    );
  }

  return {
    rowCount: vm.tableRows.length,
    slots: {
      "type-nav": typeNavHtml,
      "chart-legend": legendHtml,
      "chart-summary": summaryHtml,
      "preset-group": presetHtml,
      "mobile-list-count": mobileCountHtml,
      "wine-tbody": desktopRows.join(""),
      "mobile-list": mobileCards.join(""),
    },
  };
}

async function prerenderBeer(dataDir) {
  const core = await import("../sites/beerculator/src/core.js");

  const payload = readJson(path.join(dataDir, "beers-supermarkets.json"));
  const beers = payload.beers || [];
  const initMeta = core.getAxisMeta("ppl", "nl");
  const defaultStores = core.getDefaultStoreIds("nl");
  const st = {
    country: "nl",
    ukEnabled: false,
    tabs: new Set(core.DEFAULT_TAB_IDS),
    axis: "ppl",
    selectedStyles: core.getDefaultStyleKeys(),
    selectedCountries: new Set(),
    stores: new Set(defaultStores),
    availableStoreIds: payload.stores || defaultStores,
    bonusMode: "current",
    minPrice: initMeta.defaultMin,
    maxPrice: initMeta.defaultMax,
    sortBy: "rating",
  };
  const vm = core.computeViewModel(beers, st);

  const typeNavHtml = core.BEER_TABS.map((t) => {
    const active = st.tabs.has(t.id);
    const cnt = (vm.tabCounts[t.id] || 0).toLocaleString("en-US");
    return (
      `<button type="button" class="type-btn${active ? " active" : ""}" data-beer-tab="${t.id}" ` +
      `aria-pressed="${active}">` +
      `<span class="tab-label-row"><span class="tab-dot ${t.dotClass}"></span><span>${escapeHtml(t.label)}</span></span>` +
      `<span class="type-count">${cnt}</span>` +
      `</button>`
    );
  }).join("");

  const topCnt = vm.tableRows.length;
  const offerCnt = vm.tableRows.filter((p) => p.bp.is_bonus || p.bp.is_next_week_preview).length;
  const lowCnt = Math.max(0, vm.points.length - vm.bandPoints.length);
  const legendHtml = buildChartLegendHtml({
    topCount: topCnt,
    offerCount: offerCnt,
    offerLabel: "Bonus",
    notBestValueCount: lowCnt,
  });

  const curMax = Math.min(st.maxPrice, vm.maxDom);
  const unboundedMin = st.minPrice <= vm.minDom + 0.02;
  const unboundedMax = curMax >= vm.maxDom - 0.08 || st.maxPrice >= 90;
  const rangeTxt =
    unboundedMin && unboundedMax
      ? "all prices"
      : unboundedMin
        ? `under ${vm.meta.fmt(curMax)}${vm.meta.suffix}`
        : unboundedMax
          ? `${vm.meta.fmt(st.minPrice)}+`
          : `${vm.meta.fmt(st.minPrice)}–${vm.meta.fmt(curMax)}${vm.meta.suffix}`;
  const inRangeTotal = vm.points.filter((p) => p.inPriceWindow).length;

  const summaryHtml =
    `<span class="summary-stat"><strong>${topCnt.toLocaleString("en-US")}</strong> top picks</span>` +
    (rangeTxt === "all prices"
      ? ""
      : `<span class="summary-stat"><strong>${inRangeTotal.toLocaleString("en-US")}</strong> ${escapeHtml(rangeTxt)}</span>`) +
    (vm.canUsePpu
      ? `<button type="button" class="chart-scale-link">${escapeHtml(vm.meta.switchLabel)}</button>`
      : "");

  const mobileCountHtml =
    `<span class="m-count-stat"><strong>${topCnt.toLocaleString("en-US")}</strong> top picks</span>` +
    (rangeTxt === "all prices"
      ? ""
      : `<span class="m-count-stat"><strong>${inRangeTotal.toLocaleString("en-US")}</strong> ${escapeHtml(rangeTxt)}</span>`);

  const presetHtml = vm.meta.presets
    .map((p) => {
      const pMax = p.max >= 90 ? vm.maxDom : p.max;
      const isAct = Math.abs(st.minPrice - p.min) < 0.04 && Math.abs(curMax - pMax) < 0.08;
      return `<button type="button" class="seg-btn${isAct ? " active" : ""}" aria-pressed="${isAct}">${escapeHtml(p.label)}</button>`;
    })
    .join("");

  function beerOriginParts(b) {
    const parts = [];
    if (b.brewery) parts.push({ text: b.brewery });
    if (b.abv != null) parts.push({ text: `${b.abv.toFixed(1)}%`, className: "origin-grape" });
    return parts;
  }

  function upcomingOffer(up, priceText) {
    return up.min_qty > 1 && up.discount_desc ? up.discount_desc : priceText;
  }

  function beerPriceModel(p) {
    const { bp } = p;
    const sym = vm.symbol;
    const suffix = vm.meta.suffix;
    const cardMetric = bp.card_per_litre;
    const upcomingMetric = bp.upcoming_per_litre;
    const hasWas = p.xWas != null && p.xWas > p.x + 0.005;
    const pct = hasWas ? Math.round((1 - p.x / p.xWas) * 100) : null;
    const pillText = hasWas ? (pct >= 5 ? `Bonus −${pct}%` : "Bonus") : null;
    const extraNote = hasWas && bp.is_online_only ? "Online only" : null;
    let subNote = null;
    if (!hasWas && !bp.multibuy) {
      if (cardMetric != null && bp.card_label) {
        subNote = `${sym}${cardMetric.toFixed(2)}${suffix} with ${bp.card_label}`;
      } else if (upcomingMetric != null && bp.upcoming_bonus?.start_date) {
        subNote = `From ${core.formatShortWeekday(bp.upcoming_bonus.start_date)} ${upcomingOffer(bp.upcoming_bonus, `${sym}${upcomingMetric.toFixed(2)}${suffix}`)}`;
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

  function beerBuyHtml(bp, beer, { tableSlots = false } = {}) {
    const sm = core.getStoreMeta(bp.store);
    const href = safeHttpUrl(bp.url);
    const link = href
      ? `<a class="buy-link" href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(sm.shortLabel)} ↗</a>`
      : `<span class="cell-muted">${escapeHtml(sm.shortLabel)}</span>`;
    const savedKey = core.getPackListingKey(bp);
    const heart = savedKey
      ? buildHeartBtnHtml({ saved: false, savedKey, title: beer?.display_name || "", itemNoun: "beer" })
      : "";
    return `<div class="buy-cell${tableSlots ? " buy-cell-two-slots" : ""}">${link}${heart}</div>`;
  }

  const desktopRows = [];
  const mobileCards = [];
  for (const p of vm.tableRows) {
    const { b, bp, styleInfo } = p;
    const sm = core.getStoreMeta(bp.store);
    const originParts = beerOriginParts(b);
    const priceModel = beerPriceModel(p);
    const otherStores = (p.otherStores || []).map((o) => ({
      shortLabel: core.getStoreMeta(o.store).shortLabel,
      price: o.price_eur,
    }));

    desktopRows.push(
      `<tr data-listing-key="${escapeHtml(p.listingKey)}">${buildDesktopRowInnerHtml({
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
        buyHtml: beerBuyHtml(bp, b, { tableSlots: true }),
      })}</tr>`
    );

    mobileCards.push(
      `<article class="m-row" data-listing-key="${escapeHtml(p.listingKey)}">${buildMobileCardInnerHtml({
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
        buyHtml: beerBuyHtml(bp, b),
      })}</article>`
    );
  }

  return {
    rowCount: vm.tableRows.length,
    slots: {
      "type-nav": typeNavHtml,
      "chart-legend": legendHtml,
      "chart-summary": summaryHtml,
      "preset-group": presetHtml,
      "mobile-list-count": mobileCountHtml,
      "beer-tbody": desktopRows.join(""),
      "mobile-list": mobileCards.join(""),
    },
  };
}

const { site, dataDir } = parseArgs(process.argv.slice(2));
const resolvedDataDir = dataDir
  ? path.resolve(dataDir)
  : path.join(REPO_ROOT, "sites", site === "wine" ? "albertwine" : "beerculator", "data");

const out = site === "wine" ? await prerenderWine(resolvedDataDir) : await prerenderBeer(resolvedDataDir);
process.stdout.write(JSON.stringify(out));
