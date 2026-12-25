/**
 * Shared typed DOM/HTML builders for Albert Wine and Beerculator.
 * Owns bottle thumbnails, normalized price blocks, shop cells, desktop table rows,
 * mobile cards, cluster sheet items, search items, and drawer KV / alternative rows.
 * Single-field typed inputs make mixed-field labels and separator slop impossible by construction.
 */

export const BOTTLE_SILHOUETTE_SVG =
  '<svg class="bottle-silhouette" viewBox="0 0 28 48" aria-hidden="true">' +
  '<path d="M12 2h4v8l4 6v28a2 2 0 0 1-2 2h-8a2 2 0 0 1-2-2V16l4-6V2z" fill="currentColor" />' +
  "</svg>";

export const BEER_BOTTLE_SILHOUETTE_SVG =
  '<svg class="bottle-silhouette" viewBox="0 0 28 48" aria-hidden="true">' +
  '<path d="M11 4h6v2h-1v7l4 6v23a2 2 0 0 1-2 2h-8a2 2 0 0 1-2-2V19l4-6V6h-1V4z" fill="currentColor" />' +
  "</svg>";

export const HEART_ICON_SVG =
  '<svg class="heart-icon" viewBox="0 0 20 20" width="14" height="14" aria-hidden="true">' +
  '<path d="M10 17.2l-1.25-1.14C4.3 12.02 1.5 9.48 1.5 6.38 1.5 3.84 3.48 1.9 6 1.9c1.42 0 2.78.66 3.68 1.7L10 4l.32-.4C11.22 2.56 12.58 1.9 14 1.9c2.52 0 4.5 1.94 4.5 4.48 0 3.1-2.8 5.64-7.25 9.68L10 17.2z" />' +
  "</svg>";

export function buildHeartBtnHtml({
  saved = false,
  savedKey = "",
  title = "",
  itemNoun = "wine",
  withLabel = false,
}) {
  const actLabel = saved ? `Remove ${title || itemNoun} from saved` : `Save ${title || itemNoun}`;
  const textSpan = withLabel ? `<span>${saved ? "Saved" : "Save"}</span>` : "";
  return `<button type="button" class="heart-btn${saved ? " is-saved" : ""}${withLabel ? " heart-btn-labeled" : ""}" data-saved-key="${escapeHtml(savedKey)}" aria-pressed="${saved ? "true" : "false"}" aria-label="${escapeHtml(actLabel)}" title="${escapeHtml(saved ? "Saved (click to remove)" : `Save ${itemNoun}`)}">${HEART_ICON_SVG}${textSpan}</button>`;
}

export function buildChartLegendHtml({
  topCount = 0,
  offerCount = 0,
  offerLabel = "Bonus",
  notBestValueCount = 0,
  savedCount = 0,
  savedCheaperCount = 0,
  savedCheaperLabel = "Cheaper now",
}) {
  const fmt = (n) => (n || 0).toLocaleString("en-US");
  const items = [
    `<span class="lg-item lg-desktop-only"><span class="lg-band"></span><span>Best value</span></span>`,
    `<span class="lg-item"><span class="lg-dot-solid"></span><span>Top pick <strong class="lg-num lg-desktop-only">${fmt(topCount)}</strong></span></span>`,
    `<span class="lg-item"><span class="lg-dot-bonus"></span><span>${escapeHtml(offerLabel)} <strong class="lg-num lg-desktop-only">${fmt(offerCount)}</strong></span></span>`,
    `<span class="lg-item"><span class="lg-dot-below"></span><span>Not best value <strong class="lg-num lg-desktop-only">${fmt(notBestValueCount)}</strong></span></span>`,
  ];
  if (savedCount > 0) {
    items.push(
      `<span class="lg-item"><span class="lg-heart" aria-hidden="true">${HEART_ICON_SVG}</span><span>Saved <strong class="lg-num lg-desktop-only">${fmt(savedCount)}</strong></span></span>`
    );
    if (savedCheaperCount > 0) {
      items.push(
        `<span class="lg-item lg-desktop-only"><span class="lg-heart lg-heart-bonus" aria-hidden="true">${HEART_ICON_SVG}</span><span>${escapeHtml(savedCheaperLabel)} <strong class="lg-num">${fmt(savedCheaperCount)}</strong></span></span>`
      );
    }
  }
  return items.join("");
}

export function formatReviewsShort(n) {
  if (n >= 1000000) return `${(n / 1000000).toFixed(1)}M`;
  if (n >= 10000) return `${Math.round(n / 1000)}k`;
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return `${n}`;
}

const cachedPlaceholderUris = {};

export function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

export function safeHttpUrl(raw) {
  if (!raw || typeof raw !== "string") return null;
  try {
    const u = new URL(raw);
    return u.protocol === "https:" || u.protocol === "http:" ? u.href : null;
  } catch {
    return null;
  }
}

export function getBottlePlaceholder(variant = "wine") {
  if (cachedPlaceholderUris[variant]) return cachedPlaceholderUris[variant];
  const fill =
    getComputedStyle(document.documentElement).getPropertyValue("--bottle-placeholder").trim() ||
    "currentColor";
  const path =
    variant === "beer"
      ? "M11 4h6v2h-1v7l4 6v23a2 2 0 0 1-2 2h-8a2 2 0 0 1-2-2V19l4-6V6h-1V4z"
      : "M12 2h4v8l4 6v28a2 2 0 0 1-2 2h-8a2 2 0 0 1-2-2V16l4-6V2z";
  cachedPlaceholderUris[variant] =
    "data:image/svg+xml," +
    encodeURIComponent(
      `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 28 48"><path d="${path}" fill="${fill}"/></svg>`
    );
  return cachedPlaceholderUris[variant];
}

export function bottleImgHtml(url, variant = "wine") {
  const silhouette = variant === "beer" ? BEER_BOTTLE_SILHOUETTE_SVG : BOTTLE_SILHOUETTE_SVG;
  const safe = safeHttpUrl(url);
  if (!safe) {
    return `<span class="bottle-thumb">${silhouette}</span>`;
  }
  return (
    `<span class="bottle-thumb">` +
    silhouette +
    `<img class="bottle-img" src="${escapeHtml(safe)}" alt="" loading="lazy" referrerpolicy="no-referrer" ` +
    `onload="if(this.naturalWidth>1){if(this.naturalWidth/this.naturalHeight>1.05)this.classList.add('is-wide');this.classList.add('is-loaded');if(this.previousElementSibling)this.previousElementSibling.remove();}" ` +
    `onerror="this.remove();" />` +
    `</span>`
  );
}

export function buildOriginMetaHtml(parts) {
  const out = [];
  for (const part of (parts || []).slice(0, 2)) {
    if (!part || !part.text) continue;
    const cls = part.className ? ` class="${escapeHtml(part.className)}"` : "";
    out.push(`<span${cls}>${escapeHtml(part.text)}</span>`);
  }
  return out.join("");
}

/**
 * Shared normalized price block for both desktop table cells and compact mobile cards.
 * Each piece (headline price, offer pill, loyalty/upcoming note, checkout pack note)
 * renders in its own dedicated element, never concatenated onto one mixed line.
 */
export function buildPriceHtml(model, compact = false) {
  const cur = model.currency || "€";
  const unitSuffix = model.unitSuffix
    ? `<span class="per-unit">${escapeHtml(model.unitSuffix)}</span>`
    : "";
  const sizeNote = model.sizeNote
    ? compact
      ? `<span class="m-card-note">${escapeHtml(model.sizeNote)}</span>`
      : `<div class="price-note">${escapeHtml(model.sizeNote)}</div>`
    : "";

  if (model.priceWas != null) {
    const pill = model.pillText ? `<span class="bonus-pill">${escapeHtml(model.pillText)}</span>` : "";
    const mbTag = model.multibuyDesc
      ? `<span class="neutral-tag">${escapeHtml(model.multibuyDesc)}</span>`
      : "";
    const extraNote = model.extraNote || "";
    if (compact) {
      return `
        <span class="price-was">${escapeHtml(cur)}${model.priceWas.toFixed(2)}${unitSuffix}</span>
        <span class="price-main">${escapeHtml(cur)}${model.price.toFixed(2)}${unitSuffix}</span>
        ${pill}
        ${mbTag}
        ${extraNote ? `<span class="m-card-note">${escapeHtml(extraNote)}</span>` : ""}
        ${sizeNote}
      `;
    }
    return `
      <div class="price-line">
        <span class="price-was">${escapeHtml(cur)}${model.priceWas.toFixed(2)}${unitSuffix}</span>
        <span class="price-main">${escapeHtml(cur)}${model.price.toFixed(2)}${unitSuffix}</span>
      </div>
      <div class="price-sub">${pill}${mbTag}${extraNote ? `<span>${escapeHtml(extraNote)}</span>` : ""}</div>
      ${sizeNote}
    `;
  }

  if (model.multibuyDesc) {
    const tag = `<span class="neutral-tag">${escapeHtml(model.multibuyDesc)}</span>`;
    const effNote = model.multibuyEffNote || "";
    if (compact) {
      return `
        <span class="price-main">${escapeHtml(cur)}${model.price.toFixed(2)}${unitSuffix}</span>
        ${tag}
        ${effNote ? `<span class="m-card-note">${escapeHtml(effNote)}</span>` : ""}
        ${sizeNote}
      `;
    }
    return `
      <div class="price-line"><span class="price-main">${escapeHtml(cur)}${model.price.toFixed(2)}${unitSuffix}</span></div>
      <div class="price-sub">${tag}</div>
      ${effNote ? `<div class="price-note">${escapeHtml(effNote)}</div>` : ""}
      ${sizeNote}
    `;
  }

  if (model.cardTag) {
    const tag = `<span class="neutral-tag">${escapeHtml(model.cardTag)}</span>`;
    if (compact) {
      return `
        <span class="price-main">${escapeHtml(cur)}${model.price.toFixed(2)}${unitSuffix}</span>
        ${tag}
        ${sizeNote}
      `;
    }
    return `
      <div class="price-line"><span class="price-main">${escapeHtml(cur)}${model.price.toFixed(2)}${unitSuffix}</span></div>
      <div class="price-sub">${tag}</div>
      ${sizeNote}
    `;
  }

  const pill = model.pillText ? `<span class="bonus-pill">${escapeHtml(model.pillText)}</span>` : "";
  const subNote = model.subNote || "";
  if (compact) {
    return `
      <span class="price-main">${escapeHtml(cur)}${model.price.toFixed(2)}${unitSuffix}</span>
      ${pill}
      ${subNote ? `<span class="m-card-note">${escapeHtml(subNote)}</span>` : ""}
      ${sizeNote}
    `;
  }
  return `
    <div class="price-line"><span class="price-main">${escapeHtml(cur)}${model.price.toFixed(2)}${unitSuffix}</span></div>
    ${pill ? `<div class="price-sub">${pill}</div>` : ""}
    ${subNote ? `<div class="price-note">${escapeHtml(subNote)}</div>` : ""}
    ${sizeNote}
  `;
}

export function formatAlsoAtText(otherStores, currency = "€", unitSuffix = "") {
  if (!otherStores || !otherStores.length) return "";
  return `also at ${otherStores
    .map((o) => `${o.shortLabel} ${currency}${o.price.toFixed(2)}${unitSuffix}`)
    .join(", ")}`;
}

export function buildStoreCellHtml({ storeLabel, otherStores, currency = "€", unitSuffix = "" }) {
  const alsoTxt = formatAlsoAtText(otherStores, currency, unitSuffix);
  const also = alsoTxt ? `<div class="store-also">${escapeHtml(alsoTxt)}</div>` : "";
  return `<div class="store-cell-main">${escapeHtml(storeLabel)}</div>${also}`;
}

export function buildDesktopRowInnerHtml({
  imageUrl,
  bottleVariant = "wine",
  title,
  originParts,
  styleLabel,
  styleHasHint,
  storeLabel,
  otherStores,
  currency = "€",
  unitSuffix = "",
  ratingText,
  reviewsText,
  priceModel,
  buyHtml,
}) {
  const originHtml = buildOriginMetaHtml(originParts);
  const styleCellHtml =
    styleLabel && styleLabel !== "—"
      ? styleHasHint
        ? `<span class="style-hint" tabindex="0">${escapeHtml(styleLabel)}</span>`
        : `<span>${escapeHtml(styleLabel)}</span>`
      : `<span class="cell-muted">—</span>`;
  return `
    <td>
      <div class="wine-id">
        ${bottleImgHtml(imageUrl, bottleVariant)}
        <div>
          <div class="wine-name">${escapeHtml(title)}</div>
          <div class="wine-origin meta-row">${originHtml}</div>
        </div>
      </div>
    </td>
    <td>${styleCellHtml}</td>
    <td>${buildStoreCellHtml({ storeLabel, otherStores, currency, unitSuffix })}</td>
    <td class="num">
      <div class="rating-main">${escapeHtml(ratingText)}<span class="rating-star">★</span></div>
      <div class="rating-sub">${escapeHtml(reviewsText)}</div>
    </td>
    <td class="num">${buildPriceHtml(priceModel, false)}</td>
    <td class="num">${buyHtml}</td>
  `;
}

export function buildMobileCardInnerHtml({
  imageUrl,
  bottleVariant = "wine",
  title,
  originParts,
  styleLabel,
  storeLabel,
  otherStores,
  currency = "€",
  unitSuffix = "",
  ratingText,
  reviewsShortText,
  priceModel,
  buyHtml,
}) {
  const originHtml = buildOriginMetaHtml(originParts);
  const mMetaParts = [];
  if (styleLabel && styleLabel !== "—") {
    mMetaParts.push(`<span class="m-meta-style">${escapeHtml(styleLabel)}</span>`);
  }
  mMetaParts.push(`<span class="m-meta-shop">${escapeHtml(storeLabel)}</span>`);
  const alsoTxt = formatAlsoAtText(otherStores, currency, unitSuffix);
  if (alsoTxt) {
    mMetaParts.push(`<span class="m-meta-also">${escapeHtml(alsoTxt)}</span>`);
  }
  return `
    ${bottleImgHtml(imageUrl, bottleVariant)}
    <div>
      <div class="wine-name">${escapeHtml(title)}</div>
      <div class="wine-origin meta-row">${originHtml}</div>
    </div>
    <div class="m-right">
      <div class="rating-main">${escapeHtml(ratingText)}<span class="rating-star">★</span></div>
      <div class="rating-sub">${escapeHtml(reviewsShortText)}</div>
    </div>
    <div class="m-meta">${mMetaParts.join("")}</div>
    <div class="m-foot">
      <div class="m-price-wrap">${buildPriceHtml(priceModel, true)}</div>
      ${buyHtml}
    </div>
  `;
}

export function buildSavedDrawerItemInnerHtml({
  imageUrl,
  bottleVariant = "wine",
  title,
  sizeLabel = "",
  priceModel,
  buyHtml,
  statusNote = "",
}) {
  const priceBlock = priceModel
    ? `<div class="m-price-wrap">${buildPriceHtml(priceModel, true)}</div>`
    : statusNote
      ? `<div class="saved-item-note">${escapeHtml(statusNote)}</div>`
      : "";
  const sizeLine = sizeLabel
    ? `<div class="wine-origin"><span class="saved-size-label">${escapeHtml(sizeLabel)}</span></div>`
    : "";
  return `
    ${bottleImgHtml(imageUrl, bottleVariant)}
    <div class="saved-item-body">
      <div class="wine-name">${escapeHtml(title)}</div>
      ${sizeLine}
      <div class="saved-item-foot">
        ${priceBlock}
        ${buyHtml}
      </div>
    </div>
  `;
}

export function buildClusterItemInnerHtml({
  imageUrl,
  bottleVariant = "wine",
  title,
  storeLabel,
  ratingSummary,
  priceText,
  pillText,
  saved = false,
}) {
  const badge = pillText ? `<span class="bonus-pill">${escapeHtml(pillText)}</span>` : "";
  const savedTag = saved ? `<span class="cluster-saved-tag">Saved</span>` : "";
  return `
    ${bottleImgHtml(imageUrl, bottleVariant)}
    <div class="cluster-item-main">
      <div class="search-item-title">${escapeHtml(title)}</div>
      <div class="search-item-sub meta-row"><span>${escapeHtml(storeLabel)}</span><span>${escapeHtml(ratingSummary)}</span>${savedTag}</div>
    </div>
    <div class="search-item-right">
      <div>${escapeHtml(priceText)}</div>
      <div>${badge}</div>
    </div>
  `;
}

export function buildSearchItemInnerHtml({
  title,
  primaryMeta,
  secondaryMeta,
  priceText,
  ratingText,
}) {
  const metaSpans = [primaryMeta, secondaryMeta]
    .filter(Boolean)
    .map((part) => `<span>${escapeHtml(part)}</span>`)
    .join("");
  return `
    <div>
      <div class="search-item-title">${escapeHtml(title)}</div>
      <div class="search-item-sub meta-row">${metaSpans}</div>
    </div>
    <div class="search-item-right">
      <div>${escapeHtml(priceText)}</div>
      <div class="search-item-sub">${escapeHtml(ratingText)}</div>
    </div>
  `;
}

export function buildDrawerKvHtml(kvRows) {
  return kvRows
    .map(
      ([k, v]) =>
        `<div class="kv-row"><span class="kv-label">${escapeHtml(k)}</span><span class="kv-val">${escapeHtml(v)}</span></div>`
    )
    .join("");
}

export function renderBetterAlt(container, altSpec) {
  if (!container) return;
  if (!altSpec) {
    container.hidden = true;
    container.innerHTML = "";
    return;
  }
  container.hidden = false;
  container.innerHTML = "";
  container.append(
    document.createTextNode(
      altSpec.isCheaper ? "Better value instead: " : "Higher rated at the same price: "
    )
  );
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "inline-link-btn";
  btn.textContent = `${altSpec.title} (${altSpec.storeShort})`;
  btn.addEventListener("click", altSpec.onOpen);
  container.appendChild(btn);
  container.appendChild(
    document.createTextNode(` (${altSpec.priceText}, ${altSpec.ratingText})`)
  );
}
