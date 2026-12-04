/**
 * Shared first-party chunked cookie storage and exact-listing lookup helpers
 * for Albert Wine (`aw_saved_*`) and Beerculator (`bc_saved_*`).
 */

export const SAVED_COOKIE_CHUNK_LEN = 3500;
export const SAVED_COOKIE_MAX_AGE_SEC = 400 * 24 * 60 * 60; // 400 days
const SAVED_COOKIE_ATTRS = `Path=/; Max-Age=${SAVED_COOKIE_MAX_AGE_SEC}; SameSite=Lax; Secure`;
const SAVED_COOKIE_EXPIRE_ATTRS = "Path=/; Max-Age=0; SameSite=Lax; Secure";
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

export function makeListingKey(store, sku) {
  if (sku == null) return null;
  const s = String(sku).trim();
  if (!s) return null;
  return store ? `${store}:${s}` : s;
}

export function makeListingUrlKey(store, url) {
  if (!store || !url) return null;
  const clean = String(url).trim();
  return clean ? `${store}|${clean}` : null;
}

function defaultSafeHttpUrl(url) {
  if (!url || typeof url !== "string") return null;
  try {
    const parsed = new URL(url);
    if (parsed.protocol === "https:" || parsed.protocol === "http:") {
      return parsed.href;
    }
  } catch {
    return null;
  }
  return null;
}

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

function readCookieChunks(cookieStr, prefix) {
  const chunks = new Map();
  if (!cookieStr || typeof cookieStr !== "string") return chunks;
  for (const part of cookieStr.split(";")) {
    const eq = part.indexOf("=");
    if (eq <= 0) continue;
    const name = part.slice(0, eq).trim();
    if (!name.startsWith(prefix)) continue;
    const suffix = name.slice(prefix.length);
    if (!/^\d+$/.test(suffix)) continue;
    const idx = Number(suffix);
    const val = part.slice(eq + 1).trim();
    if (Number.isInteger(idx) && idx >= 0 && val) {
      chunks.set(idx, val);
    }
  }
  return chunks;
}

/**
 * Load saved listings from chunked first-party cookies (`<prefix>0`, `<prefix>1`, ...).
 */
export function loadSavedCookie({
  prefix,
  knownStores,
  safeUrl = defaultSafeHttpUrl,
  cookieTarget = typeof document !== "undefined" ? document : null,
}) {
  const out = new Map();
  if (!prefix || !cookieTarget || typeof cookieTarget.cookie !== "string") return out;
  try {
    const chunks = readCookieChunks(cookieTarget.cookie, prefix);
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
      if (knownStores && !knownStores.has(store)) continue;
      if (!store || !sku) continue;
      const priceNum = Number(row[2]);
      const savedPrice =
        Number.isFinite(priceNum) && priceNum > 0 ? Math.round(priceNum * 100) / 100 : null;
      const savedAt = typeof row[3] === "string" && ISO_DATE_RE.test(row[3]) ? row[3] : null;
      const title = typeof row[4] === "string" ? row[4].slice(0, 200) : "";
      const productUrl = typeof row[5] === "string" ? safeUrl(row[5]) : null;
      const packLabel = typeof row[6] === "string" ? row[6].slice(0, 40) : "";
      const key = makeListingKey(store, sku);
      const entry = {
        key,
        store,
        sku,
        saved_price_eur: savedPrice,
        saved_at: savedAt,
        title,
        product_url: productUrl,
      };
      if (packLabel) entry.pack_label = packLabel;
      out.set(key, entry);
    }
  } catch {
    return out;
  }
  return out;
}

/**
 * Persist saved listings into chunked first-party cookies (`<prefix>0`, `<prefix>1`, ...),
 * expiring any stale higher-index chunks when the list shrinks or clears.
 */
export function persistSavedCookie(
  savedMap,
  { prefix, cookieTarget = typeof document !== "undefined" ? document : null }
) {
  if (!prefix || !cookieTarget || !savedMap) return;
  try {
    const existing = readCookieChunks(cookieTarget.cookie || "", prefix);
    const rows = [];
    for (const meta of savedMap.values()) {
      if (!meta?.store || meta?.sku == null) continue;
      const row = [
        meta.store,
        String(meta.sku),
        typeof meta.saved_price_eur === "number" && meta.saved_price_eur > 0
          ? Math.round(meta.saved_price_eur * 100) / 100
          : null,
        meta.saved_at || null,
        meta.title || "",
        meta.product_url || null,
      ];
      if (meta.pack_label) row.push(meta.pack_label);
      rows.push(row);
    }
    const chunks = [];
    if (rows.length > 0) {
      const encoded = toBase64Url(JSON.stringify(rows));
      for (let i = 0; i < encoded.length; i += SAVED_COOKIE_CHUNK_LEN) {
        chunks.push(encoded.slice(i, i + SAVED_COOKIE_CHUNK_LEN));
      }
    }
    for (let i = 0; i < chunks.length; i += 1) {
      cookieTarget.cookie = `${prefix}${i}=${chunks[i]}; ${SAVED_COOKIE_ATTRS}`;
    }
    for (const oldIdx of existing.keys()) {
      if (oldIdx >= chunks.length) {
        cookieTarget.cookie = `${prefix}${oldIdx}=; ${SAVED_COOKIE_EXPIRE_ATTRS}`;
      }
    }
  } catch {
    // Ignore restricted cookie contexts
  }
}

/**
 * Exact-listing resolver with zero substitution:
 * 1. Exact shop + SKU in index.byListingId
 * 2. Exact shop + stable retailer URL in index.byStoreUrl (e.g. Picnic SKU renumbering)
 * Otherwise returns null (no longer listed at that shop).
 */
export function resolveExactSavedListing(key, meta, index) {
  if (!index) return null;
  const store = meta?.store || null;
  const sku = meta?.sku != null ? String(meta.sku) : null;
  const lid = store && sku ? makeListingKey(store, sku) : key;
  if (lid && index.byListingId?.has(lid)) {
    return index.byListingId.get(lid);
  }
  const urlKey = makeListingUrlKey(store, meta?.product_url);
  if (urlKey && index.byStoreUrl?.has(urlKey)) {
    return index.byStoreUrl.get(urlKey);
  }
  return null;
}
