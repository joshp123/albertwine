/**
 * Shared interactive log-price SVG + HiDPI Canvas band chart
 * for Albert Wine and Beerculator.
 *
 * Strictly zero raw colour / px literals: every colour and typographic token
 * is read via getComputedStyle() from sites/shared/base.css and the site's
 * styles/tokens.css (--accent falls back to --wine).
 *
 * Strictly zero domain filter/band logic: reads `vm.listedKeys`,
 * `vm.inBandKeys`, `vm.frontier`, `vm.axisMinPrice`, `vm.axisMaxPrice`,
 * `vm.axisClamped`, `vm.axisMinRating`, `vm.axisMinClamped`, and
 * `vm.axisMaxRating` directly from the site's view model.
 */

const SVG_NS = "http://www.w3.org/2000/svg";

// Centered version of the UI heart icon (bounding box approx -8.5..8.5 x -7.65..7.65)
const HEART_PATH_D =
  "M0 7.65l-1.25-1.14C-5.7 2.47-8.5-.07-8.5-3.17-8.5-5.71-6.52-7.65-4-7.65c1.42 0 2.78.66 3.68 1.7L0-5.55l.32-.4C1.22-6.99 2.58-7.65 4-7.65c2.52 0 4.5 1.94 4.5 4.48 0 3.1-2.8 5.64-7.25 9.68L0 7.65z";

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function formatReviewsShort(n) {
  if (n == null) return "";
  if (n >= 10000) return `${Math.round(n / 1000)}k`;
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return `${n}`;
}

function el(tag, attrs = {}, text = "") {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== undefined && v !== null) node.setAttribute(k, String(v));
  }
  if (text) node.textContent = text;
  return node;
}

function readThemeTokens() {
  const rootStyle = getComputedStyle(document.documentElement);
  const bodyStyle = getComputedStyle(document.body);
  const get = (name) =>
    bodyStyle.getPropertyValue(name).trim() || rootStyle.getPropertyValue(name).trim();
  return {
    fontSans: get("--font-sans"),
    textXs: parseFloat(get("--text-xs")) || 12,
    radiusSm: parseFloat(get("--radius-sm")) || 4,
    accent: get("--accent") || get("--wine"),
    accentInk: get("--accent-ink") || get("--wine-ink"),
    bonus: get("--bonus"),
    bonusInk: get("--bonus-ink"),
    cardBg: get("--bg-surface"),
    subtleBg: get("--bg-subtle"),
    ink: get("--ink"),
    inkMuted: get("--ink-muted"),
    handle: get("--handle"),
    dotBelow: get("--dot-below"),
    grid: get("--grid"),
    axisLine: get("--axis-line") || get("--line-strong"),
    axisText: get("--axis-text") || get("--ink-secondary"),
    windowFill: get("--chart-window-fill"),
  };
}

/** Deterministic FNV-1a hash returning two independent floats in [-1, 1] per item key. */
function deterministicJitter(key) {
  const str = String(key);
  let h1 = 2166136261 >>> 0;
  for (let i = 0; i < str.length; i += 1) {
    h1 ^= str.charCodeAt(i);
    h1 = Math.imul(h1, 16777619) >>> 0;
  }
  let h2 = Math.imul(h1 ^ 0x9e3779b9, 2246822519) >>> 0;
  h2 ^= h2 >>> 15;
  const u1 = ((h1 & 0xffff) / 32767.5) - 1;
  const u2 = ((h2 & 0xffff) / 32767.5) - 1;
  return [u1, u2];
}

function defaultFormatPrice(val, currency) {
  return `${currency}${val.toFixed(2)}`;
}

function defaultFormatHandleLabel(val, currency, vm) {
  const maxP = vm?.axisMaxPrice ?? 100;
  if (maxP <= 5) return `${currency}${val.toFixed(2)}`;
  return `${currency}${val % 1 === 0 ? val : val.toFixed(1)}`;
}

function defaultFormatTickLabel(val, currency, { isEdgeCap, vm }) {
  const maxP = vm?.axisMaxPrice ?? 100;
  const formatted =
    maxP <= 5 ? val.toFixed(2) : val % 1 === 0 ? String(val) : val.toFixed(1);
  return isEdgeCap ? `${currency}${formatted}+` : `${currency}${formatted}`;
}

function defaultSnapPrice(raw, vm) {
  const maxP = vm?.axisMaxPrice ?? 100;
  if (maxP <= 5) return Math.round(raw * 20) / 20;
  return raw < 10 ? Math.round(raw * 2) / 2 : Math.round(raw);
}

function defaultCandidateTicks(vm, isMobile) {
  const maxP = vm.axisMaxPrice;
  if (isMobile) return [3, 5, 8, 15, 30, 100, 250, 500];
  return maxP > 100
    ? [3, 5, 8, 15, 30, 50, 100, 250, 500]
    : [3, 5, 8, 12, 15, 30, 50, 100];
}

function defaultIsOffer(item) {
  return Boolean(item.price_was_eur || item.is_multibuy || item.is_next_week_preview);
}

/**
 * Create a shared band chart instance.
 *
 * @param {object} config
 * @param {SVGSVGElement} config.svg
 * @param {HTMLCanvasElement|null} [config.canvas]
 * @param {HTMLElement} config.tooltip
 * @param {(min: number|null, max: number|null) => void} config.onWindowLive
 * @param {(key: string|null) => void} config.onHoverKey
 * @param {(key: string) => void} config.onSelectKey
 * @param {(items: object[]) => void} [config.onSelectCluster]
 * @param {(which: "min"|"max", box: {left:number,top:number,width:number,height:number}) => void} [config.onEditHandlePill]
 * @param {object} [config.options]
 * @param {string} [config.options.currency="€"] Fallback currency when vm.currency is absent
 * @param {string|((vm: object) => string)} [config.options.yAxisLabel="Vivino rating ★"]
 * @param {{singular: string, plural: string}} [config.options.itemNoun={singular:"wine",plural:"wines"}]
 * @param {number} [config.options.bandEps=0.15]
 * @param {(item: object) => boolean} [config.options.isOffer]
 * @param {(item: object) => number} [config.options.getPrice]
 * @param {(item: object) => number} [config.options.getRating]
 * @param {(item: object) => string} [config.options.getKey]
 * @param {(f: object) => number} [config.options.getFrontierPrice]
 * @param {(f: object) => number} [config.options.getFrontierRating]
 * @param {(state: object) => string|null} [config.options.getDetailKey]
 * @param {(state: object) => {min:number|null,max:number|null}} [config.options.getPriceWindow]
 * @param {(state: object) => string} [config.options.getBonusMode]
 * @param {(val: number, currency: string, vm: object) => string} [config.options.formatPrice]
 * @param {(val: number, currency: string, vm: object) => string} [config.options.formatHandleLabel]
 * @param {(val: number, currency: string, ctx: {isEdgeCap:boolean,vm:object}) => string} [config.options.formatTickLabel]
 * @param {(currency: string, minP: number, vm: object) => string} [config.options.formatMinUnboundedLabel]
 * @param {(currency: string, maxP: number, axisClamped: boolean, vm: object) => string} [config.options.formatMaxUnboundedLabel]
 * @param {(raw: number, vm: object) => number} [config.options.snapPrice]
 * @param {number|((vm: object) => number)} [config.options.minGap]
 * @param {(vm: object, isMobile: boolean) => number[]} [config.options.getCandidateTicks]
 * @param {(vm: object, isMobile: boolean) => number[]} [config.options.getYTicks]
 * @param {(item: object) => string} [config.options.formatStoreShort]
 * @param {(storeId: string) => string} [config.options.getStoreShortLabel]
 * @param {(cluster: object, ctx: object) => string} [config.options.formatClusterTooltip]
 * @param {(entry: object, ctx: object) => string} [config.options.formatLowerTooltip]
 */
export function createBandChart({
  svg,
  canvas,
  tooltip,
  onWindowLive,
  onHoverKey,
  onSelectKey,
  onSelectCluster,
  onEditHandlePill,
  options = {},
}) {
  const opts = {
    currency: options.currency ?? "€",
    yAxisLabel: options.yAxisLabel ?? "Vivino rating ★",
    itemNoun: options.itemNoun ?? { singular: "wine", plural: "wines" },
    bandEps: options.bandEps ?? 0.15,
    isOffer: options.isOffer ?? defaultIsOffer,
    isSaved: options.isSaved ?? null,
    isSavedBonus:
      options.isSavedBonus ??
      ((w) => Boolean(w.price_was_eur != null && w.price_eur < w.price_was_eur - 0.001)),
    getPrice: options.getPrice ?? ((w) => w.price_eur),
    getRating: options.getRating ?? ((w) => w.rating),
    getKey: options.getKey ?? ((w) => String(w.sku)),
    getFrontierPrice: options.getFrontierPrice ?? ((f) => f.price_eur ?? f.x),
    getFrontierRating: options.getFrontierRating ?? ((f) => f.rating ?? f.y),
    getDetailKey:
      options.getDetailKey ?? ((state) => state?.detailBottleKey ?? state?.detailKey ?? null),
    getPriceWindow:
      options.getPriceWindow ?? ((state) => state?.priceWindow || { min: null, max: null }),
    getBonusMode: options.getBonusMode ?? ((state) => state?.bonusMode || "all"),
    formatPrice: options.formatPrice ?? defaultFormatPrice,
    formatHandleLabel: options.formatHandleLabel ?? defaultFormatHandleLabel,
    formatTickLabel: options.formatTickLabel ?? defaultFormatTickLabel,
    formatMinUnboundedLabel:
      options.formatMinUnboundedLabel ?? ((currency) => `${currency}0`),
    formatMaxUnboundedLabel: options.formatMaxUnboundedLabel ?? null,
    snapPrice: options.snapPrice ?? defaultSnapPrice,
    minGap: options.minGap ?? ((vm) => (vm?.axisMaxPrice <= 5 ? 0.08 : 1)),
    getCandidateTicks: options.getCandidateTicks ?? defaultCandidateTicks,
    getYTicks: options.getYTicks ?? null,
    formatStoreShort: options.formatStoreShort ?? ((w) => w.store_short || w.store || ""),
    getStoreShortLabel: options.getStoreShortLabel ?? ((id) => String(id || "")),
    formatClusterTooltip: options.formatClusterTooltip ?? null,
    formatLowerTooltip: options.formatLowerTooltip ?? null,
  };

  let ctx = null;
  let hoveredKey = null;

  function resolveCurrency(vm) {
    return vm?.currency || opts.currency || "€";
  }

  function resolveMinGap(vm) {
    if (typeof opts.minGap === "function") return opts.minGap(vm);
    return Number(opts.minGap) || 1;
  }

  function resolveYAxisLabel(vm) {
    return typeof opts.yAxisLabel === "function" ? opts.yAxisLabel(vm) : opts.yAxisLabel;
  }

  function buildForegroundMarks(vm, xOf, dotY, pad, W, plotBottomY) {
    const rawItems = [];
    const seenKeys = new Set();

    for (const w of vm.bandPoints) {
      const skuStr = opts.getKey(w);
      if (seenKeys.has(skuStr)) continue;
      seenKeys.add(skuStr);
      const isSaved = Boolean(opts.isSaved && opts.isSaved(w));
      const isListed = vm.listedKeys.has(skuStr);
      const isBonus = isSaved ? opts.isSavedBonus(w) : opts.isOffer(w);
      rawItems.push({
        w,
        skuStr,
        rawCx: xOf(opts.getPrice(w)),
        rawCy: dotY(w),
        inBand: true,
        isListed,
        isSaved,
        isBonus,
      });
    }

    if (opts.isSaved) {
      for (const w of vm.universe) {
        const skuStr = opts.getKey(w);
        if (seenKeys.has(skuStr)) continue;
        if (!opts.isSaved(w)) continue;
        seenKeys.add(skuStr);
        rawItems.push({
          w,
          skuStr,
          rawCx: xOf(opts.getPrice(w)),
          rawCy: dotY(w),
          inBand: false,
          isListed: vm.listedKeys.has(skuStr),
          isSaved: true,
          isBonus: opts.isSavedBonus(w),
        });
      }
    }

    // Group marks that land on essentially the same pixel so each bottle remains visibly distinct
    const buckets = new Map();
    for (const item of rawItems) {
      const bk = `${Math.round(item.rawCx / 2)}_${Math.round(item.rawCy / 2)}`;
      if (!buckets.has(bk)) buckets.set(bk, []);
      buckets.get(bk).push(item);
    }

    for (const group of buckets.values()) {
      group.sort(
        (a, b) =>
          (a.isSaved ? 1 : 0) - (b.isSaved ? 1 : 0) ||
          (a.isBonus ? 1 : 0) - (b.isBonus ? 1 : 0) ||
          opts.getRating(b.w) - opts.getRating(a.w) ||
          opts.getPrice(a.w) - opts.getPrice(b.w) ||
          a.skuStr.localeCompare(b.skuStr)
      );
      if (group.length === 1) {
        group[0].cx = group[0].rawCx;
        group[0].cy = group[0].rawCy;
      } else if (group.length === 2) {
        const offsets = [-2.2, 2.2];
        for (let i = 0; i < 2; i += 1) {
          group[i].cx = Math.max(pad.left + 4, Math.min(W - pad.right - 4, group[i].rawCx + offsets[i]));
          group[i].cy = group[i].rawCy;
        }
      } else {
        const rad = Math.min(3.4, 2.1 + group.length * 0.22);
        for (let i = 0; i < group.length; i += 1) {
          const angle = -Math.PI / 2 + (i * Math.PI * 2) / group.length;
          group[i].cx = Math.max(
            pad.left + 4,
            Math.min(W - pad.right - 4, group[i].rawCx + Math.cos(angle) * rad)
          );
          group[i].cy = Math.max(
            pad.top + 4,
            Math.min(plotBottomY, group[i].rawCy + Math.sin(angle) * rad)
          );
        }
      }
    }

    return rawItems;
  }

  function findSpotItems(target, allMarks, spotPx) {
    const r2 = spotPx * spotPx;
    const hits = [];
    for (let i = 0; i < allMarks.length; i += 1) {
      const m = allMarks[i];
      const dx = m.rawCx - target.rawCx;
      const dy = m.rawCy - target.rawCy;
      if (dx * dx + dy * dy <= r2) {
        hits.push(m);
      }
    }
    hits.sort(
      (a, b) =>
        (b.isSaved ? 1 : 0) - (a.isSaved ? 1 : 0) ||
        (b.isListed ? 1 : 0) - (a.isListed ? 1 : 0) ||
        (b.isBonus ? 1 : 0) - (a.isBonus ? 1 : 0) ||
        opts.getRating(b.w) - opts.getRating(a.w) ||
        opts.getPrice(a.w) - opts.getPrice(b.w) ||
        a.skuStr.localeCompare(b.skuStr)
    );
    return hits.length ? hits : [target];
  }

  function hideTooltip() {
    tooltip.hidden = true;
  }

  function buildTooltipHelpers() {
    const vm = ctx?.currentVm;
    const state = ctx?.currentState;
    const currency = resolveCurrency(vm);
    return {
      vm,
      state,
      currency,
      bonusMode: opts.getBonusMode(state),
      itemNoun: opts.itemNoun,
      escapeHtml,
      formatReviewsShort,
      formatPrice: (v) => opts.formatPrice(v, currency, vm),
      formatStoreShort: opts.formatStoreShort,
      getStoreShortLabel: opts.getStoreShortLabel,
      getPrice: opts.getPrice,
      getRating: opts.getRating,
      isOffer: opts.isOffer,
    };
  }

  function formatGapNote(w, h) {
    const { itemNoun, vm } = h;
    const ratingDecimals = opts.ratingDecimals ?? 1;
    const frontierVal = w.frontierRating ?? w.top ?? 0;
    const ratingVal = opts.getRating(w);
    const minTopPick = vm?.minTopPickRating ?? null;
    const bandEps = vm?.bandEps ?? opts.bandEps;
    const belowFloorNote =
      minTopPick != null &&
      ratingVal < minTopPick &&
      (frontierVal <= 0 || w.gap <= bandEps + 1e-9);
    return belowFloorNote
      ? `Below ${minTopPick.toFixed(1)}★ top-pick minimum`
      : frontierVal <= 0
        ? `Lower rated ${itemNoun.singular}`
        : `${w.gap.toFixed(ratingDecimals)}★ below best ${itemNoun.singular} at this price (${frontierVal.toFixed(ratingDecimals)}★)`;
  }

  function defaultSpotTooltipHtml(spot, h) {
    const { items } = spot;
    const { currency, bonusMode, itemNoun, vm } = h;
    const ratingDecimals = opts.ratingDecimals ?? 1;
    const getTitle = opts.getTitle || ((w) => w.title);
    const getRatingsCount = opts.getRatingsCount || ((w) => w.ratings_count);
    const getPriceWas = opts.getPriceWas || ((w) => w.price_was_eur);
    const getOtherStores = opts.getOtherStores || ((w) => w.otherStores);
    const isNextWeekPreview = opts.isNextWeekPreview || ((w) => Boolean(w.is_next_week_preview));
    const getMultibuyDesc = opts.getMultibuyDesc || ((w) => w.multibuy_desc);
    const offerWord = opts.getOfferWord ? opts.getOfferWord(vm) : "Bonus";

    if (items.length === 1) {
      const it = items[0];
      const w = it.w;
      const others = getOtherStores(w);
      const otherLine =
        others && others.length
          ? `<div class="tt-meta">Also at ${escapeHtml(
              others
                .map(
                  (o) =>
                    `${opts.getStoreShortLabel(o.store)} ${opts.formatPrice(o.price_eur, currency, vm)}`
                )
                .join(", ")
            )}</div>`
          : "";
      const wasVal = getPriceWas(w);
      const mbDesc = getMultibuyDesc(w);
      let status;
      if (isNextWeekPreview(w) && wasVal != null) {
        status = `Next week's ${offerWord} (regular ${opts.formatPrice(wasVal, currency, vm)})`;
      } else if (wasVal != null) {
        status = `${offerWord} deal (was ${opts.formatPrice(wasVal, currency, vm)})`;
      } else if (!it.inBand) {
        status = formatGapNote(w, h);
      } else if (it.isListed) {
        status = mbDesc ? `Multi-buy: ${mbDesc}` : "Top pick for this price";
      } else if (!w.inPriceWindow) {
        status = "Top pick (outside your price filter)";
      } else if (bonusMode === "this_week") {
        status = "Top pick (regular price)";
      } else {
        status = `Top pick (no next-week ${offerWord})`;
      }
      const priceVal = opts.getPrice(w);
      const priceStr = w.is_non_standard_size
        ? `${opts.formatPrice(priceVal, currency, vm)}/750 ml (${opts.formatPrice(w.checkout_price_eur, currency, vm)} for ${w.size_badge})`
        : opts.formatPrice(priceVal, currency, vm);
      const savedTag = it.isSaved ? `<span class="tt-saved">Saved</span>` : "";
      return `
        <div class="tt-title">${escapeHtml(getTitle(w))}</div>
        <div class="tt-meta meta-row">
          <span>${escapeHtml(opts.formatStoreShort(w))}</span>
          <span>${escapeHtml(priceStr)}</span>
          <span>${opts.getRating(w).toFixed(ratingDecimals)}★ (${escapeHtml(formatReviewsShort(getRatingsCount(w)))})</span>
          ${savedTag}
        </div>
        ${otherLine}
        <div class="tt-meta">${escapeHtml(status)}</div>
      `;
    }

    const lead = items[0].w;
    const leadPrice = opts.getPrice(lead);
    const leadRatingStr = opts.getRating(lead).toFixed(ratingDecimals);
    const samePrice = items.every((it) => Math.abs(opts.getPrice(it.w) - leadPrice) <= 0.05);
    const sameRating = items.every(
      (it) => opts.getRating(it.w).toFixed(ratingDecimals) === leadRatingStr
    );
    const headerHtml =
      samePrice && sameRating
        ? `<span>${items.length} ${escapeHtml(itemNoun.plural)}</span><span>${escapeHtml(opts.formatPrice(leadPrice, currency, vm))}</span><span>${leadRatingStr}★</span>`
        : `<span>${items.length} ${escapeHtml(itemNoun.plural)} at this spot</span>`;

    const maxShown = 6;
    const previewLines = items
      .slice(0, maxShown)
      .map((it) => {
        const ratingSpan = sameRating
          ? ""
          : `<span>${opts.getRating(it.w).toFixed(ratingDecimals)}★</span>`;
        const savedSpan = it.isSaved ? `<span class="tt-saved">Saved</span>` : "";
        const bonusSpan = it.isBonus ? `<span class="tt-bonus">${escapeHtml(offerWord)}</span>` : "";
        return `
          <div class="tt-spot-item">
            <div class="tt-spot-name">${escapeHtml(getTitle(it.w))}</div>
            <div class="tt-meta meta-row">
              <span>${escapeHtml(opts.formatStoreShort(it.w))}</span>
              <span>${escapeHtml(opts.formatPrice(opts.getPrice(it.w), currency, vm))}</span>
              ${ratingSpan}
              ${savedSpan}
              ${bonusSpan}
            </div>
          </div>
        `;
      })
      .join("");
    const moreLine =
      items.length > maxShown ? `<div class="tt-meta">+${items.length - maxShown} more</div>` : "";
    const pickHint = onSelectCluster
      ? `<div class="tt-hint">Click to pick a ${escapeHtml(itemNoun.singular)}</div>`
      : "";
    return `
      <div class="tt-title meta-row">${headerHtml}</div>
      <div class="tt-spot-list">${previewLines}</div>
      ${moreLine}
      ${pickHint}
    `;
  }

  function defaultLowerTooltipHtml(pt, h) {
    const { w } = pt;
    const { currency, vm } = h;
    const ratingDecimals = opts.ratingDecimals ?? 1;
    const getTitle = opts.getTitle || ((x) => x.title);
    const getRatingsCount = opts.getRatingsCount || ((x) => x.ratings_count);
    const ratingVal = opts.getRating(w);
    const priceVal = opts.getPrice(w);
    const priceStr = w.is_non_standard_size
      ? `${opts.formatPrice(priceVal, currency, vm)}/750 ml (${opts.formatPrice(w.checkout_price_eur, currency, vm)} for ${w.size_badge})`
      : opts.formatPrice(priceVal, currency, vm);
    const gapLine = formatGapNote(w, h);
    return `
      <div class="tt-title">${escapeHtml(getTitle(w))}</div>
      <div class="tt-meta meta-row">
        <span>${escapeHtml(opts.formatStoreShort(w))}</span>
        <span>${escapeHtml(priceStr)}</span>
        <span>${ratingVal.toFixed(ratingDecimals)}★ (${escapeHtml(formatReviewsShort(getRatingsCount(w)))})</span>
      </div>
      <div class="tt-meta">${escapeHtml(gapLine)}</div>
    `;
  }

  function positionTooltip(cx, cy) {
    const { W, H } = ctx;
    const tw = tooltip.offsetWidth || 260;
    const th = tooltip.offsetHeight || 76;
    let left = cx + 14;
    if (left + tw > W - 8) {
      left = Math.max(8, cx - tw - 14);
    }
    let top = cy - th - 10;
    if (top < 4) {
      top = Math.min(Math.max(4, H - th - 4), cy + 14);
    }
    tooltip.style.left = `${Math.round(left)}px`;
    tooltip.style.top = `${Math.round(top)}px`;
  }

  function showSpotTooltip(spot) {
    const helpers = buildTooltipHelpers();
    tooltip.innerHTML = opts.formatClusterTooltip
      ? opts.formatClusterTooltip(spot, helpers)
      : defaultSpotTooltipHtml(spot, helpers);
    tooltip.hidden = false;
    positionTooltip(spot.cx, spot.cy);
  }

  function showLowerTooltip(pt) {
    const helpers = buildTooltipHelpers();
    tooltip.innerHTML = opts.formatLowerTooltip
      ? opts.formatLowerTooltip(pt, helpers)
      : defaultLowerTooltipHtml(pt, helpers);
    tooltip.hidden = false;
    positionTooltip(pt.cx, pt.cy);
  }

  function drawLowerCloudCanvas() {
    if (!ctx || !canvas) return;
    const { W, H, tokens, isMobile, lowerPoints } = ctx;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(W * dpr);
    canvas.height = Math.round(H * dpr);
    canvas.style.width = `${W}px`;
    canvas.style.height = `${H}px`;

    const c = canvas.getContext("2d");
    if (!c) return;
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    c.clearRect(0, 0, W, H);

    // Translucent unstroked circles: overlapping clusters naturally darken into a clean density cloud
    const r = isMobile ? 1.7 : 2.1;
    c.fillStyle = tokens.inkMuted;
    c.globalAlpha = lowerPoints.length > 3000 ? 0.24 : 0.34;

    const twoPi = Math.PI * 2;
    for (let i = 0; i < lowerPoints.length; i += 1) {
      const pt = lowerPoints[i];
      if (opts.isSaved && opts.isSaved(pt.w)) continue;
      c.beginPath();
      c.arc(pt.cx, pt.cy, r, 0, twoPi);
      c.fill();
    }
    c.globalAlpha = 1;
  }

  function styleMark(entry, state) {
    const { shape, item } = entry;
    const { tokens, isMobile } = ctx;
    const detailKey = opts.getDetailKey(state);
    const isSelected = Boolean(detailKey && detailKey === item.skuStr);
    const isHovered = Boolean(hoveredKey && hoveredKey === item.skuStr);

    if (item.isSaved) {
      const baseScale = isMobile ? 0.62 : 0.72;
      const scale = isHovered || isSelected ? baseScale * 1.24 : baseScale;
      const fill = item.isBonus ? tokens.bonus : tokens.accent;
      const stroke = isHovered || isSelected ? tokens.handle : tokens.cardBg;
      const strokeW = isHovered || isSelected ? 2.1 : 1.6;
      shape.setAttribute(
        "transform",
        `translate(${item.cx.toFixed(1)}, ${item.cy.toFixed(1)}) scale(${scale.toFixed(3)})`
      );
      shape.setAttribute("fill", fill);
      shape.setAttribute("stroke", stroke);
      shape.setAttribute("stroke-width", String(strokeW));
      shape.setAttribute("opacity", "1");
      return;
    }

    let r = item.isBonus ? (isMobile ? 4.0 : 4.8) : isMobile ? 3.6 : 4.4;
    const fill = item.isBonus ? tokens.bonus : tokens.accent;
    let stroke = tokens.cardBg;
    let strokeW = 1.4;
    let opacity = item.isListed ? 1 : 0.42;

    if (isHovered || isSelected) {
      r += 1.8;
      stroke = tokens.handle;
      strokeW = 2;
      opacity = 1;
    }

    shape.setAttribute("r", String(r));
    shape.setAttribute("fill", fill);
    shape.setAttribute("stroke", stroke);
    shape.setAttribute("stroke-width", String(strokeW));
    shape.setAttribute("opacity", String(opacity));
  }

  function rebuildMarks(state, vm) {
    const { layers, xOf, dotY, isMobile, pad, W, plotBottomY } = ctx;
    layers.hollow.innerHTML = "";
    layers.top.innerHTML = "";
    layers.bonus.innerHTML = "";
    layers.saved.innerHTML = "";

    const marks = buildForegroundMarks(vm, xOf, dotY, pad, W, plotBottomY);
    const spotPx = isMobile ? 9 : 7;
    const bandMap = new Map();

    const mountMark = (item, targetLayer) => {
      const g = el("g", {
        class: item.isSaved ? "chart-dot chart-dot-saved" : "chart-dot",
        "data-listed": String(item.isListed),
        "data-saved": String(item.isSaved),
        "data-sku": item.skuStr,
      });

      const hit = el("circle", {
        cx: item.cx.toFixed(1),
        cy: item.cy.toFixed(1),
        r: isMobile ? 10 : 8,
        fill: "transparent",
      });
      g.appendChild(hit);

      let shape;
      if (item.isSaved) {
        shape = el("path", {
          d: HEART_PATH_D,
          "vector-effect": "non-scaling-stroke",
          "stroke-linejoin": "round",
          "stroke-linecap": "round",
          "pointer-events": "none",
        });
      } else {
        shape = el("circle", {
          cx: item.cx.toFixed(1),
          cy: item.cy.toFixed(1),
          r: 4,
          "pointer-events": "none",
        });
      }
      g.appendChild(shape);

      const entry = { g, shape, item };
      styleMark(entry, state);

      g.addEventListener("pointerenter", (e) => {
        if (e.pointerType === "touch") return;
        const spotItems = findSpotItems(item, marks, spotPx);
        showSpotTooltip({
          cx: item.cx,
          cy: item.cy,
          isListed: item.isListed,
          hasBonus: spotItems.some((it) => it.isBonus),
          items: spotItems,
        });
        onHoverKey(item.skuStr);
      });
      g.addEventListener("pointerleave", () => {
        tooltip.hidden = true;
        onHoverKey(null);
      });
      g.addEventListener("click", (e) => {
        e.stopPropagation();
        tooltip.hidden = true;
        const spotItems = findSpotItems(item, marks, spotPx);
        if (spotItems.length > 1 && onSelectCluster) {
          onSelectCluster(spotItems.map((it) => it.w));
        } else {
          onSelectKey(spotItems[0].skuStr);
        }
      });

      targetLayer.appendChild(g);
      bandMap.set(item.skuStr, entry);
    };

    const hollowItems = [];
    const topItems = [];
    const bonusItems = [];
    const savedRegularItems = [];
    const savedBonusItems = [];

    for (const item of marks) {
      if (item.isSaved) {
        if (item.isBonus) savedBonusItems.push(item);
        else savedRegularItems.push(item);
      } else if (!item.isListed) {
        hollowItems.push(item);
      } else if (item.isBonus) {
        bonusItems.push(item);
      } else {
        topItems.push(item);
      }
    }

    for (const item of hollowItems) mountMark(item, layers.hollow);
    for (const item of topItems) mountMark(item, layers.top);
    for (const item of bonusItems) mountMark(item, layers.bonus);
    for (const item of savedRegularItems) mountMark(item, layers.saved);
    for (const item of savedBonusItems) mountMark(item, layers.saved);

    ctx.bandMap = bandMap;
  }

  function updateHandlePill(handle, x, text) {
    handle.label.textContent = text;
    if (!text) {
      if (handle.pillBg) handle.pillBg.setAttribute("opacity", "0");
      if (handle.pillLine) handle.pillLine.setAttribute("opacity", "0");
      return;
    }
    const charW = 7.0;
    const pillW = Math.max(30, text.length * charW + 12);
    if (handle.pillBg) {
      handle.pillBg.setAttribute("x", (x - pillW / 2).toFixed(1));
      handle.pillBg.setAttribute("width", pillW.toFixed(1));
      handle.pillBg.setAttribute("opacity", "1");
    }
    if (handle.pillLine) {
      const lineW = Math.max(14, text.length * charW - 2);
      handle.pillLine.setAttribute("x1", (x - lineW / 2).toFixed(1));
      handle.pillLine.setAttribute("x2", (x + lineW / 2).toFixed(1));
      handle.pillLine.setAttribute("opacity", "0.55");
    }
    handle.label.setAttribute("x", x.toFixed(1));
    handle.label.setAttribute("text-anchor", "middle");
  }

  function applyWindowAndDots(state, vm) {
    if (!ctx) return;
    const {
      minP,
      maxP,
      W,
      pad,
      xOf,
      wxMinEl,
      wxMaxEl,
      winRect,
      rangeBar,
      handleMin,
      handleMax,
      tickNodes,
    } = ctx;

    const currency = resolveCurrency(vm);
    const minGap = resolveMinGap(vm);
    const priceWindow = opts.getPriceWindow(state);

    const rawMin = priceWindow.min == null ? minP : priceWindow.min;
    const rawMax = priceWindow.max == null ? maxP : priceWindow.max;
    const minClamped = Math.max(minP, Math.min(maxP - minGap, rawMin));
    const maxClamped = Math.max(minClamped + minGap, Math.min(maxP, rawMax));
    const wx1 = xOf(minClamped);
    const wx2 = xOf(maxClamped);

    winRect.setAttribute("x", wx1.toFixed(1));
    winRect.setAttribute("width", Math.max(2, wx2 - wx1).toFixed(1));

    wxMinEl.setAttribute("x1", wx1.toFixed(1));
    wxMinEl.setAttribute("x2", wx1.toFixed(1));
    wxMaxEl.setAttribute("x1", wx2.toFixed(1));
    wxMaxEl.setAttribute("x2", wx2.toFixed(1));

    rangeBar.setAttribute("x1", wx1.toFixed(1));
    rangeBar.setAttribute("x2", wx2.toFixed(1));

    handleMin.hit.setAttribute("cx", wx1.toFixed(1));
    handleMin.rect.setAttribute("x", (wx1 - 5).toFixed(1));

    handleMax.hit.setAttribute("cx", wx2.toFixed(1));
    handleMax.rect.setAttribute("x", (wx2 - 5).toFixed(1));

    const minText =
      priceWindow.min == null
        ? opts.formatMinUnboundedLabel(currency, minP, vm)
        : opts.formatHandleLabel(minClamped, currency, vm);
    const maxText =
      priceWindow.max == null
        ? opts.formatMaxUnboundedLabel
          ? opts.formatMaxUnboundedLabel(currency, maxP, vm.axisClamped, vm)
          : vm.axisClamped
            ? opts.formatTickLabel(maxP, currency, { isEdgeCap: true, vm })
            : "All"
        : opts.formatHandleLabel(maxClamped, currency, vm);

    const pillMinX = Math.max(pad.left + 16, wx1);
    let pillMaxX = Math.min(W - pad.right - 18, wx2);
    if (minText && maxText && pillMaxX - pillMinX < 44) {
      pillMaxX = Math.min(W - pad.right - 18, pillMinX + 44);
    }

    updateHandlePill(handleMin, pillMinX, minText);
    updateHandlePill(handleMax, pillMaxX, maxText);

    const tickClear = 34;
    for (const tk of tickNodes) {
      const nearMin = Boolean(minText) && Math.abs(tk.x - pillMinX) < tickClear;
      const nearMax = Boolean(maxText) && Math.abs(tk.x - pillMaxX) < tickClear;
      tk.textNode.setAttribute("opacity", nearMin || nearMax ? "0" : "1");
    }

    ctx.currentState = state;
    ctx.currentVm = vm;
    if (opts.isSaved) drawLowerCloudCanvas();
    rebuildMarks(state, vm);
  }

  function setHoveredKey(nextKey) {
    if (!ctx) {
      hoveredKey = nextKey ? String(nextKey) : null;
      return;
    }
    const prevKey = hoveredKey;
    hoveredKey = nextKey ? String(nextKey) : null;
    if (prevKey === hoveredKey) return;

    if (prevKey && ctx.bandMap?.has(prevKey)) {
      styleMark(ctx.bandMap.get(prevKey), ctx.currentState);
    }
    if (hoveredKey && ctx.bandMap?.has(hoveredKey)) {
      styleMark(ctx.bandMap.get(hoveredKey), ctx.currentState);
    }
  }

  function renderFull(vm, state) {
    const tokens = readThemeTokens();
    const currency = resolveCurrency(vm);
    const bandEps = vm.bandEps ?? opts.bandEps;
    const minGap = resolveMinGap(vm);
    const minEdgeSnap = minGap < 1 ? minGap * 0.25 : 0.1;
    const maxEdgeSnap = minGap < 1 ? minGap * 0.5 : 0.5;

    const containerWidth = Math.max(300, Math.round(svg.parentElement.clientWidth || 960));
    const isMobile = containerWidth < 560;
    const W = containerWidth;
    const H = isMobile ? 204 : 270;
    const pad = isMobile
      ? { top: 8, right: 8, bottom: 28, left: 38 }
      : { top: 12, right: 18, bottom: 32, left: 54 };
    const sliderGap = 12;

    const minP = vm.axisMinPrice;
    const maxP = vm.axisMaxPrice;
    const minR = vm.axisMinRating;
    const maxR = vm.axisMaxRating;

    const axisY = H - pad.bottom;
    const plotBottomY = axisY - sliderGap;
    const plotW = W - pad.left - pad.right;
    const plotH = plotBottomY - pad.top;

    const logMin = Math.log(minP);
    const logMax = Math.log(maxP);
    const clampP = (p) => Math.max(minP, Math.min(maxP, p));
    const xOf = (p) => pad.left + ((Math.log(clampP(p)) - logMin) / (logMax - logMin)) * plotW;
    const pOfX = (x) => {
      const t = Math.max(0, Math.min(1, (x - pad.left) / plotW));
      const raw = Math.exp(logMin + t * (logMax - logMin));
      return opts.snapPrice(raw, vm);
    };
    const yOf = (r) =>
      pad.top + ((maxR - Math.max(minR, Math.min(maxR, r))) / Math.max(0.2, maxR - minR)) * plotH;

    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.setAttribute("height", String(H));
    svg.innerHTML = "";

    const defs = el("defs");
    const pat = el("pattern", {
      id: "bandHatch",
      width: 8,
      height: 8,
      patternUnits: "userSpaceOnUse",
      patternTransform: "rotate(45)",
    });
    pat.appendChild(
      el("line", {
        x1: 0,
        y1: 0,
        x2: 0,
        y2: 8,
        stroke: tokens.accent,
        "stroke-width": 1.6,
        "stroke-opacity": 0.28,
      })
    );
    defs.appendChild(pat);
    svg.appendChild(defs);

    const winRect = el("rect", {
      x: pad.left,
      y: pad.top,
      width: plotW,
      height: axisY - pad.top,
      fill: tokens.windowFill,
      "pointer-events": "none",
    });
    svg.appendChild(winRect);

    const wxMinEl = el("line", {
      x1: pad.left,
      y1: pad.top,
      x2: pad.left,
      y2: axisY,
      stroke: tokens.handle,
      opacity: "0.35",
      "stroke-width": 1,
      "stroke-dasharray": "3,3",
      "pointer-events": "none",
    });
    const wxMaxEl = el("line", {
      x1: W - pad.right,
      y1: pad.top,
      x2: W - pad.right,
      y2: axisY,
      stroke: tokens.handle,
      opacity: "0.35",
      "stroke-width": 1,
      "stroke-dasharray": "3,3",
      "pointer-events": "none",
    });
    svg.appendChild(wxMinEl);
    svg.appendChild(wxMaxEl);

    // Data-derived Y-axis ticks
    let yTicks;
    if (opts.getYTicks) {
      yTicks = opts.getYTicks(vm, isMobile);
    } else {
      const spanR = maxR - minR;
      const stepR = isMobile || spanR > 2.05 ? 0.4 : 0.2;
      yTicks = [];
      for (let r = minR; r <= maxR + 1e-6; r += stepR) {
        yTicks.push(Math.round(r * 10) / 10);
      }
    }

    const yTickFont = isMobile ? Math.max(9.5, tokens.textXs - 2) : tokens.textXs;
    const yTickOffset = isMobile ? 4 : 7;

    for (const r of yTicks) {
      const y = yOf(r);
      const isBottomClamped = vm.axisMinClamped && Math.abs(r - minR) < 1e-6;
      const tickLabel = isBottomClamped ? `≤${r.toFixed(1)}` : r.toFixed(1);
      svg.appendChild(
        el("line", {
          x1: pad.left,
          y1: y,
          x2: W - pad.right,
          y2: y,
          stroke: tokens.grid,
          "stroke-width": 1,
          "pointer-events": "none",
        })
      );
      svg.appendChild(
        el(
          "text",
          {
            x: pad.left - yTickOffset,
            y: y + (isMobile ? 3.5 : 4),
            fill: tokens.axisText,
            "font-family": tokens.fontSans,
            "font-size": yTickFont,
            "text-anchor": "end",
            "pointer-events": "none",
          },
          tickLabel
        )
      );
    }

    const yLabelX = isMobile ? 6 : 11;
    const yLabelY = (pad.top + plotBottomY) / 2;
    svg.appendChild(
      el(
        "text",
        {
          x: yLabelX,
          y: yLabelY,
          transform: `rotate(-90, ${yLabelX}, ${yLabelY})`,
          fill: tokens.axisText,
          "font-family": tokens.fontSans,
          "font-size": yTickFont,
          "font-weight": 600,
          "text-anchor": "middle",
          "dominant-baseline": "central",
          "pointer-events": "none",
        },
        resolveYAxisLabel(vm)
      )
    );

    const candidateTicks = opts.getCandidateTicks(vm, isMobile);
    const edgeClearPx = isMobile ? 46 : 42;
    const xTicks = candidateTicks.filter((p) => {
      if (p < minP * 1.02) return false;
      if (p > maxP * 0.96) return false;
      if (vm.axisClamped && xOf(maxP) - xOf(p) < edgeClearPx) return false;
      return true;
    });
    if (vm.axisClamped) xTicks.push(maxP);

    svg.appendChild(
      el("line", {
        x1: pad.left,
        y1: axisY,
        x2: W - pad.right,
        y2: axisY,
        stroke: tokens.axisLine,
        "stroke-width": 1.2,
      })
    );

    const tickNodes = [];
    const tickY = axisY + 20;
    for (const p of xTicks) {
      const isEdgeCap = vm.axisClamped && p === maxP;
      const x = xOf(p);
      svg.appendChild(
        el("line", {
          x1: x,
          y1: axisY,
          x2: x,
          y2: axisY + 4,
          stroke: tokens.axisLine,
          "stroke-width": 1,
        })
      );
      const textNode = el(
        "text",
        {
          x,
          y: tickY,
          fill: tokens.axisText,
          "font-family": tokens.fontSans,
          "font-size": tokens.textXs,
          "text-anchor": isEdgeCap ? "end" : "middle",
          "pointer-events": "none",
        },
        opts.formatTickLabel(p, currency, { isEdgeCap, vm })
      );
      svg.appendChild(textNode);
      tickNodes.push({ p, x, textNode });
    }

    // Strictly monotonic step frontier + clean axis-aligned band rectangles
    if (vm.frontier.length) {
      const bandGroup = el("g", { "pointer-events": "none" });
      const lineParts = [];
      for (let i = 0; i < vm.frontier.length; i += 1) {
        const f = vm.frontier[i];
        const fPrice = opts.getFrontierPrice(f);
        const fRating = opts.getFrontierRating(f);
        const x1 = xOf(fPrice);
        const x2 =
          i + 1 < vm.frontier.length
            ? xOf(opts.getFrontierPrice(vm.frontier[i + 1]))
            : W - pad.right;
        const yTop = yOf(fRating);
        const bandFloor = vm.minTopPickRating != null ? Math.max(minR, vm.minTopPickRating) : minR;
        const yBot = yOf(Math.max(bandFloor, fRating - bandEps));

        if (x2 > x1 + 0.2) {
          bandGroup.appendChild(
            el("rect", {
              x: x1.toFixed(1),
              y: yTop.toFixed(1),
              width: (x2 - x1).toFixed(1),
              height: Math.max(1, yBot - yTop).toFixed(1),
              fill: "url(#bandHatch)",
            })
          );
        }

        if (i === 0) {
          lineParts.push(`M ${x1.toFixed(1)} ${yTop.toFixed(1)}`);
        } else {
          const prevY = yOf(opts.getFrontierRating(vm.frontier[i - 1]));
          lineParts.push(`L ${x1.toFixed(1)} ${prevY.toFixed(1)}`);
          lineParts.push(`L ${x1.toFixed(1)} ${yTop.toFixed(1)}`);
        }
        if (i === vm.frontier.length - 1 && x2 > x1 + 0.2) {
          lineParts.push(`L ${x2.toFixed(1)} ${yTop.toFixed(1)}`);
        }
      }
      svg.appendChild(bandGroup);
      svg.appendChild(
        el("path", {
          d: lineParts.join(" "),
          fill: "none",
          stroke: tokens.accent,
          "stroke-width": 2.2,
          "stroke-linejoin": "round",
          "stroke-linecap": "round",
          "pointer-events": "none",
        })
      );
    }

    // Precompute deterministic beeswarm coordinates for lower-rated background cloud
    const priceTieCounts = new Map();
    for (const w of vm.universe) {
      const key = opts.getKey(w);
      if (vm.inBandKeys.has(key)) continue;
      const pk = Math.round(opts.getPrice(w) * 100);
      priceTieCounts.set(pk, (priceTieCounts.get(pk) || 0) + 1);
    }

    const lowerPoints = [];
    for (const w of vm.universe) {
      const skuStr = opts.getKey(w);
      if (vm.inBandKeys.has(skuStr)) continue;
      const [hx, hy] = deterministicJitter(skuStr);
      const priceVal = opts.getPrice(w);
      const ratingVal = opts.getRating(w);
      const hasPriceTie = (priceTieCounts.get(Math.round(priceVal * 100)) || 0) > 1;
      const baseX = xOf(priceVal);
      const cx = Math.max(
        pad.left + 2,
        Math.min(W - pad.right - 2, baseX + (hasPriceTie ? hx * 1.5 : 0))
      );
      const jitteredRating = ratingVal < minR ? minR : ratingVal + hy * 0.04;
      const cy = Math.max(pad.top + 3, Math.min(plotBottomY, yOf(jitteredRating)));
      lowerPoints.push({ w, skuStr, cx, cy });
    }

    // Interactive plot brushing + canvas lower-dot hover/click hit-test
    const findNearestLower = (xLocal, yLocal) => {
      let best = null;
      let bestD2 = 36; // 6px radius
      for (let i = 0; i < lowerPoints.length; i += 1) {
        const pt = lowerPoints[i];
        if (opts.isSaved && opts.isSaved(pt.w)) continue;
        const dx = pt.cx - xLocal;
        const dy = pt.cy - yLocal;
        const d2 = dx * dx + dy * dy;
        if (d2 < bestD2) {
          bestD2 = d2;
          best = pt;
        }
      }
      return best;
    };

    const brushArea = el("rect", {
      x: pad.left,
      y: pad.top,
      width: plotW,
      height: plotH,
      fill: "transparent",
      class: "plot-brush",
    });
    brushArea.addEventListener("pointermove", (ev) => {
      if (ev.pointerType === "touch" || ev.buttons !== 0) return;
      const rect = svg.getBoundingClientRect();
      const xLocal = ((ev.clientX - rect.left) / rect.width) * W;
      const yLocal = ((ev.clientY - rect.top) / rect.height) * H;
      const hit = findNearestLower(xLocal, yLocal);
      if (hit) {
        showLowerTooltip(hit);
      } else {
        tooltip.hidden = true;
      }
    });
    brushArea.addEventListener("pointerleave", () => {
      tooltip.hidden = true;
    });
    // On touchscreens a click follows pointerup. Open details on that click so
    // it cannot land on the newly opened drawer's backdrop and close it again.
    let tappedPoint = null;
    brushArea.addEventListener("click", () => {
      if (!tappedPoint) return;
      const key = tappedPoint.skuStr;
      tappedPoint = null;
      tooltip.hidden = true;
      onSelectKey(key);
    });
    brushArea.addEventListener("pointerdown", (ev) => {
      tappedPoint = null;
      if (ev.button !== 0) return;
      if (ev.pointerType === "mouse") ev.preventDefault();
      const rect = svg.getBoundingClientRect();
      const xStart = ((ev.clientX - rect.left) / rect.width) * W;
      const yStart = ((ev.clientY - rect.top) / rect.height) * H;
      const pAnchor = pOfX(xStart);
      let moved = false;

      const onMove = (mEv) => {
        const xCurr = ((mEv.clientX - rect.left) / rect.width) * W;
        if (!moved && Math.abs(xCurr - xStart) < 6) return;
        moved = true;
        tooltip.hidden = true;
        const pCurr = pOfX(xCurr);
        const nextMin = Math.max(minP, Math.min(pAnchor, pCurr));
        const nextMax = Math.min(maxP, Math.max(nextMin + minGap, Math.max(pAnchor, pCurr)));
        onWindowLive(nextMin, nextMax);
      };
      const onUp = (upEv) => {
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        window.removeEventListener("pointercancel", onUp);
        if (!moved && upEv.type === "pointerup") {
          tappedPoint = findNearestLower(xStart, yStart);
        }
      };
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
      window.addEventListener("pointercancel", onUp);
    });
    svg.appendChild(brushArea);

    const dotY = (w) => {
      const ratingVal = opts.getRating(w);
      if (ratingVal < minR) return plotBottomY;
      return Math.max(pad.top + 4, Math.min(plotBottomY, yOf(ratingVal)));
    };

    // Strict 4-layer SVG mark groups on top of the canvas cloud (saved hearts always on top)
    const layers = {
      hollow: el("g", { class: "layer-hollow" }),
      top: el("g", { class: "layer-top" }),
      bonus: el("g", { class: "layer-bonus" }),
      saved: el("g", { class: "layer-saved" }),
    };
    svg.appendChild(layers.hollow);
    svg.appendChild(layers.top);
    svg.appendChild(layers.bonus);
    svg.appendChild(layers.saved);

    // Range bar and drag handles along X-axis
    const rangeBar = el("line", {
      x1: pad.left,
      y1: axisY,
      x2: W - pad.right,
      y2: axisY,
      stroke: tokens.handle,
      "stroke-width": 3,
      "stroke-linecap": "round",
    });
    svg.appendChild(rangeBar);

    const makeHandle = (which) => {
      const g = el("g", { class: "axis-handle", "data-handle": which });
      const hit = el("circle", { cx: pad.left, cy: axisY, r: 18, fill: "transparent" });
      const rect = el("rect", {
        x: pad.left - 5,
        y: axisY - 8,
        width: 10,
        height: 16,
        rx: tokens.radiusSm,
        fill: tokens.handle,
        stroke: tokens.cardBg,
        "stroke-width": 1.5,
      });

      const pillGroup = el("g", {
        class: "handle-pill-btn",
        "data-pill": which,
      });
      const pillBg = el("rect", {
        x: pad.left - 16,
        y: axisY + 9,
        width: 32,
        height: 19,
        rx: tokens.radiusSm,
        fill: tokens.subtleBg,
        stroke: tokens.axisLine,
        "stroke-width": 1,
        opacity: "1",
      });
      const label = el("text", {
        x: pad.left,
        y: tickY,
        fill: tokens.handle,
        "font-family": tokens.fontSans,
        "font-size": tokens.textXs,
        "font-weight": 700,
        "text-anchor": "middle",
      });
      const pillLine = el("line", {
        x1: pad.left - 8,
        y1: axisY + 25,
        x2: pad.left + 8,
        y2: axisY + 25,
        stroke: tokens.handle,
        "stroke-width": 1,
        "stroke-dasharray": "2,2",
        opacity: "0.55",
        "pointer-events": "none",
      });
      pillGroup.appendChild(pillBg);
      pillGroup.appendChild(label);
      pillGroup.appendChild(pillLine);

      if (onEditHandlePill) {
        pillGroup.addEventListener("pointerdown", (ev) => ev.stopPropagation());
        pillGroup.addEventListener("click", (ev) => {
          ev.stopPropagation();
          const pillRect = pillBg.getBoundingClientRect();
          const stageRect = svg.parentElement.getBoundingClientRect();
          onEditHandlePill(which, {
            left: pillRect.left - stageRect.left,
            top: pillRect.top - stageRect.top,
            width: Math.max(46, pillRect.width + 8),
            height: pillRect.height + 2,
          });
        });
      }

      g.appendChild(hit);
      g.appendChild(rect);
      g.appendChild(pillGroup);

      const startDrag = (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const svgRect = svg.getBoundingClientRect();
        const onMove = (mEv) => {
          const xLocal = ((mEv.clientX - svgRect.left) / svgRect.width) * W;
          const nextP = pOfX(xLocal);
          const pw = opts.getPriceWindow(ctx.currentState);
          const curMin = pw.min == null ? minP : pw.min;
          const curMax = pw.max == null ? maxP : pw.max;
          if (which === "min") {
            const clamped = Math.max(minP, Math.min(nextP, Math.max(minP, curMax - minGap)));
            if (clamped !== curMin) {
              onWindowLive(clamped <= minP + minEdgeSnap ? null : clamped, pw.max);
            }
          } else {
            const clamped = Math.min(maxP, Math.max(nextP, Math.min(maxP, curMin + minGap)));
            if (clamped !== curMax) {
              onWindowLive(pw.min, clamped >= maxP - maxEdgeSnap ? null : clamped);
            }
          }
        };
        const onUp = () => {
          window.removeEventListener("pointermove", onMove);
          window.removeEventListener("pointerup", onUp);
          window.removeEventListener("pointercancel", onUp);
        };
        window.addEventListener("pointermove", onMove);
        window.addEventListener("pointerup", onUp);
        window.addEventListener("pointercancel", onUp);
      };

      hit.addEventListener("pointerdown", startDrag);
      rect.addEventListener("pointerdown", startDrag);

      svg.appendChild(g);
      return { g, hit, rect, pillBg, pillLine, label };
    };

    const handleMin = makeHandle("min");
    const handleMax = makeHandle("max");

    ctx = {
      W,
      H,
      pad,
      plotBottomY,
      tokens,
      minP,
      maxP,
      xOf,
      dotY,
      wxMinEl,
      wxMaxEl,
      winRect,
      rangeBar,
      handleMin,
      handleMax,
      tickNodes,
      layers,
      lowerPoints,
      bandMap: new Map(),
      isMobile,
      currentState: state,
      currentVm: vm,
    };

    drawLowerCloudCanvas();
    applyWindowAndDots(state, vm);
  }

  function updateVisuals(state, vm) {
    if (!ctx) return;
    applyWindowAndDots(state, vm);
  }

  return { renderFull, updateVisuals, setHoveredKey, hideTooltip };
}
