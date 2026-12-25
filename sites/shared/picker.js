/**
 * Shared multi-select facet picker renderer (Country, Grape, etc.) for Albert Wine and Beerculator.
 * Reuses the `.store-dropdown-panel` / `.store-dd-*` design system from `sites/shared/base.css`.
 */

export function foldSearchText(value) {
  return String(value || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

export function formatFacetTriggerValue(selectedSet, { plural, anyLabel = "Any" }) {
  const size = selectedSet ? selectedSet.size : 0;
  if (size === 0) return anyLabel;
  if (size === 1) return [...selectedSet][0];
  return `${size} ${plural}`;
}

export function formatCountryRegionTriggerValue(
  selectedCountries,
  selectedRegions,
  { anyLabel = "Any" } = {}
) {
  const cCount = selectedCountries ? selectedCountries.size : 0;
  const rCount = selectedRegions ? selectedRegions.size : 0;
  if (cCount === 0 && rCount === 0) return anyLabel;
  if (cCount === 1 && rCount === 0) return [...selectedCountries][0];
  if (cCount > 1 && rCount === 0) return `${cCount} countries`;
  if (cCount === 0 && rCount === 1) {
    const raw = [...selectedRegions][0];
    const idx = raw.indexOf("::");
    if (idx > 0) return `${raw.slice(0, idx)} › ${raw.slice(idx + 2)}`;
    return raw;
  }
  if (cCount === 0 && rCount > 1) {
    const countries = new Set();
    for (const rk of selectedRegions) {
      const idx = rk.indexOf("::");
      if (idx > 0) countries.add(rk.slice(0, idx));
    }
    if (countries.size === 1) return `${[...countries][0]} (${rCount})`;
    return `${rCount} regions`;
  }
  return `${cCount + rCount} selected`;
}

function findByFocusKey(root, key) {
  if (!root || !key) return null;
  for (const node of root.querySelectorAll("[data-focus-key]")) {
    if (node.dataset.focusKey === key && !node.hidden && !node.disabled) {
      return node;
    }
  }
  return null;
}

function capturePanelFocus(panel) {
  const prevBody = panel.querySelector(".store-dd-body");
  const prevScroll = prevBody ? prevBody.scrollTop : 0;
  const activeEl = document.activeElement;
  const inPanel = Boolean(activeEl && panel.contains(activeEl));
  const focusKey = inPanel ? activeEl.dataset?.focusKey || null : null;
  const fallbackFocusKey = inPanel ? activeEl.dataset?.focusFallback || null : null;
  const isSearch = focusKey === "search";
  const selStart = isSearch ? activeEl.selectionStart : null;
  const selEnd = isSearch ? activeEl.selectionEnd : null;
  return { prevScroll, focusKey, fallbackFocusKey, isSearch, selStart, selEnd };
}

function restorePanelFocus(panel, body, snap) {
  body.scrollTop = snap.prevScroll;
  if (!snap.focusKey) return;
  const target =
    findByFocusKey(panel, snap.focusKey) ||
    findByFocusKey(panel, snap.fallbackFocusKey);
  if (!target) return;
  target.focus({ preventScroll: true });
  if (snap.isSearch && snap.selStart != null && snap.selEnd != null) {
    try {
      target.setSelectionRange(snap.selStart, snap.selEnd);
    } catch {
      // Ignore selection errors on unsupported input types
    }
  }
}

/**
 * Render a multi-select facet dropdown / mobile bottom sheet into `panel`.
 * Preserves search input caret, keyboard focus on checkboxes/buttons, and scroll position.
 */
export function renderFacetPanel(
  panel,
  {
    title,
    groupTitle,
    anyLabel,
    searchPlaceholder = null,
    options, // Array<{ value: string, count: number }>
    selected, // Set<string>
    searchQuery = "",
    expanded = false,
    initialLimit = 12,
    isMobile = false,
    onSearchChange = null,
    onToggleExpanded = null,
    onToggleValue,
    onSelectOnly,
    onReset,
    onDone,
  }
) {
  const snap = capturePanelFocus(panel);

  panel.textContent = "";

  const isAny = !selected || selected.size === 0;
  const sheetHead = el("div", "store-dd-sheet-head");
  sheetHead.appendChild(el("span", "store-dd-sheet-title", title));
  const headActions = el("div", "sheet-head-actions");
  if (isMobile) {
    const resetBtn = el("button", "sheet-reset-btn", "Reset");
    resetBtn.type = "button";
    resetBtn.disabled = isAny;
    resetBtn.dataset.focusKey = "reset";
    resetBtn.dataset.focusFallback = "done";
    resetBtn.addEventListener("click", () => onReset());
    headActions.appendChild(resetBtn);
  }
  const doneBtn = el("button", "sheet-done-btn", "Done");
  doneBtn.type = "button";
  doneBtn.dataset.focusKey = "done";
  doneBtn.addEventListener("click", () => onDone());
  headActions.appendChild(doneBtn);
  sheetHead.appendChild(headActions);
  panel.appendChild(sheetHead);

  if (!isMobile) {
    const presetsRow = el("div", "store-dd-presets facet-presets-two");
    const anyBtn = el("button", `store-dd-preset-btn${isAny ? " is-active" : ""}`, anyLabel);
    anyBtn.type = "button";
    anyBtn.dataset.focusKey = "any";
    anyBtn.addEventListener("click", () => onReset());

    const clearBtn = el("button", "store-dd-preset-btn", "Clear");
    clearBtn.type = "button";
    clearBtn.disabled = isAny;
    clearBtn.dataset.focusKey = "clear";
    clearBtn.dataset.focusFallback = "any";
    clearBtn.addEventListener("click", () => onReset());

    presetsRow.append(anyBtn, clearBtn);
    panel.appendChild(presetsRow);
  }

  let searchInput = null;
  if (searchPlaceholder && onSearchChange) {
    const searchWrap = el("div", "facet-search-wrap");
    searchInput = document.createElement("input");
    searchInput.type = "search";
    searchInput.className = "facet-search-input";
    searchInput.placeholder = searchPlaceholder;
    searchInput.setAttribute("aria-label", searchPlaceholder);
    searchInput.autocomplete = "off";
    searchInput.value = searchQuery;
    searchInput.dataset.focusKey = "search";
    searchInput.addEventListener("input", (e) => onSearchChange(e.target.value));
    searchWrap.appendChild(searchInput);
    panel.appendChild(searchWrap);
  }

  const body = el("div", "store-dd-body");
  const section = el("div", "store-dd-group");
  if (!isMobile) {
    const head = el("div", "store-dd-group-head");
    head.appendChild(el("span", "store-dd-group-title", groupTitle));
    section.appendChild(head);
  }

  const qFold = foldSearchText(searchQuery).trim();
  const filtered = qFold
    ? options.filter((opt) => foldSearchText(opt.value).includes(qFold))
    : options;

  let visible = filtered;
  let hiddenCount = 0;
  if (!qFold && !expanded && filtered.length > initialLimit + 2) {
    const topSlice = filtered.slice(0, initialLimit);
    const topSet = new Set(topSlice.map((o) => o.value));
    const extraChecked = filtered.filter((o) => !topSet.has(o.value) && selected.has(o.value));
    visible = [...extraChecked, ...topSlice];
    hiddenCount = filtered.length - visible.length;
  }

  const list = el("div", "store-dd-list");
  if (!visible.length) {
    list.appendChild(el("div", "facet-empty", qFold ? `No matches for "${searchQuery.trim()}".` : "None available."));
  } else {
    for (const opt of visible) {
      const checked = selected.has(opt.value);
      const row = el("div", `store-dd-opt${checked ? " is-checked" : ""}`);

      const checkLabel = el("label", "store-dd-check");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = checked;
      cb.dataset.focusKey = `opt:${opt.value}`;
      cb.addEventListener("change", () => onToggleValue(opt.value, cb.checked));
      checkLabel.append(cb, el("span", "store-dd-name", opt.value));

      if (!isMobile) {
        const onlyBtn = el("button", "store-dd-only", "Only");
        onlyBtn.type = "button";
        onlyBtn.hidden = checked && selected.size === 1;
        onlyBtn.dataset.focusKey = `only:${opt.value}`;
        onlyBtn.dataset.focusFallback = `opt:${opt.value}`;
        onlyBtn.setAttribute("aria-label", `Select only ${opt.value}`);
        onlyBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          onSelectOnly(opt.value);
        });
        row.append(
          checkLabel,
          onlyBtn,
          el("span", "store-dd-count", (opt.count || 0).toLocaleString("en-US"))
        );
      } else {
        row.append(
          checkLabel,
          el("span", "store-dd-count", (opt.count || 0).toLocaleString("en-US"))
        );
      }
      list.appendChild(row);
    }
  }

  section.appendChild(list);

  if (!qFold && onToggleExpanded && (hiddenCount > 0 || (expanded && filtered.length > initialLimit))) {
    const moreRow = el("div", "facet-more-row");
    const moreBtn = el(
      "button",
      "store-dd-group-toggle",
      expanded ? "Show fewer" : `Show all ${filtered.length}`
    );
    moreBtn.type = "button";
    moreBtn.dataset.focusKey = "more-items";
    moreBtn.addEventListener("click", () => onToggleExpanded(!expanded));
    moreRow.appendChild(moreBtn);
    section.appendChild(moreRow);
  }

  body.appendChild(section);
  panel.appendChild(body);
  restorePanelFocus(panel, body, snap);
}

/**
 * Render a 2-level Country -> Region tree picker into `panel`.
 * Shared across desktop dropdown and mobile bottom sheet:
 * - Tapping a country row (checkbox + name + count) toggles the whole country.
 * - A separate chevron button at the right edge expands/collapses its regions.
 * - Indented region checkboxes set the country checkbox to indeterminate when partially selected.
 * - No "All <Country>" row and no per-row "Only" buttons; keeps search, Reset, and Done.
 * Preserves search input caret, keyboard focus on checkboxes/buttons, and scroll position.
 */
export function renderTreeFacetPanel(
  panel,
  {
    title,
    groupTitle,
    searchPlaceholder = "Search country or region...",
    options, // Array<{ value: string, count: number, regions: Array<{ value: string, key: string, count: number }> }>
    selectedCountries, // Set<string>
    selectedRegions, // Set<string>
    searchQuery = "",
    expanded = false,
    expandedCountries, // Set<string>
    expandedRegionLists, // Set<string>
    initialLimit = 12,
    regionLimit = 8,
    isMobile = false,
    onSearchChange = null,
    onToggleExpanded = null,
    onToggleCountryExpand,
    onToggleCountryRegionsExpanded,
    onToggleCountry,
    onToggleRegion,
    onReset,
    onDone,
  }
) {
  const snap = capturePanelFocus(panel);

  panel.textContent = "";

  const isAny =
    (!selectedCountries || selectedCountries.size === 0) &&
    (!selectedRegions || selectedRegions.size === 0);

  const sheetHead = el("div", "store-dd-sheet-head");
  sheetHead.appendChild(el("span", "store-dd-sheet-title", title));
  const headActions = el("div", "sheet-head-actions");
  const resetBtn = el("button", "sheet-reset-btn", "Reset");
  resetBtn.type = "button";
  resetBtn.disabled = isAny;
  resetBtn.dataset.focusKey = "reset";
  resetBtn.dataset.focusFallback = "done";
  resetBtn.addEventListener("click", () => onReset());
  headActions.appendChild(resetBtn);
  const doneBtn = el("button", "sheet-done-btn", "Done");
  doneBtn.type = "button";
  doneBtn.dataset.focusKey = "done";
  doneBtn.addEventListener("click", () => onDone());
  headActions.appendChild(doneBtn);
  sheetHead.appendChild(headActions);
  panel.appendChild(sheetHead);

  let searchInput = null;
  if (searchPlaceholder && onSearchChange) {
    const searchWrap = el("div", "facet-search-wrap");
    searchInput = document.createElement("input");
    searchInput.type = "search";
    searchInput.className = "facet-search-input";
    searchInput.placeholder = searchPlaceholder;
    searchInput.setAttribute("aria-label", searchPlaceholder);
    searchInput.autocomplete = "off";
    searchInput.value = searchQuery;
    searchInput.dataset.focusKey = "search";
    searchInput.addEventListener("input", (e) => onSearchChange(e.target.value));
    searchWrap.appendChild(searchInput);
    panel.appendChild(searchWrap);
  }

  const body = el("div", "store-dd-body");
  const section = el("div", "store-dd-group");
  if (!isMobile) {
    const head = el("div", "store-dd-group-head");
    head.appendChild(el("span", "store-dd-group-title", groupTitle));
    const deskReset = el("button", "store-dd-group-toggle", "Reset");
    deskReset.type = "button";
    deskReset.disabled = isAny;
    deskReset.dataset.focusKey = "reset-desktop";
    deskReset.dataset.focusFallback = "search";
    deskReset.addEventListener("click", () => onReset());
    head.appendChild(deskReset);
    section.appendChild(head);
  }

  const qFold = foldSearchText(searchQuery).trim();
  const matchedEntries = [];
  for (const opt of options) {
    const regions = opt.regions || [];
    if (!qFold) {
      matchedEntries.push({ opt, visibleRegions: regions, forceOpen: false });
      continue;
    }
    const countryHit = foldSearchText(opt.value).includes(qFold);
    const regionHits = regions.filter((r) => foldSearchText(r.value).includes(qFold));
    if (countryHit) {
      matchedEntries.push({
        opt,
        visibleRegions: regionHits.length ? regionHits : regions,
        forceOpen: regionHits.length > 0,
      });
    } else if (regionHits.length) {
      matchedEntries.push({
        opt,
        visibleRegions: regionHits,
        forceOpen: true,
      });
    }
  }

  const hasSelectedInCountry = (opt) => {
    if (selectedCountries.has(opt.value)) return true;
    return (opt.regions || []).some((r) => selectedRegions.has(r.key));
  };

  let visible = matchedEntries;
  let hiddenCount = 0;
  if (!qFold && !expanded && matchedEntries.length > initialLimit + 2) {
    const topSlice = matchedEntries.slice(0, initialLimit);
    const topSet = new Set(topSlice.map((e) => e.opt.value));
    const extraSelected = matchedEntries.filter(
      (e) => !topSet.has(e.opt.value) && hasSelectedInCountry(e.opt)
    );
    visible = [...extraSelected, ...topSlice];
    hiddenCount = matchedEntries.length - visible.length;
  }

  const list = el("div", "facet-tree-list");
  if (!visible.length) {
    list.appendChild(
      el("div", "facet-empty", qFold ? `No matches for "${searchQuery.trim()}".` : "None available.")
    );
  } else {
    for (const entry of visible) {
      const { opt, visibleRegions, forceOpen } = entry;
      const allRegions = opt.regions || [];
      const wholeChecked = selectedCountries.has(opt.value);
      const selectedChildCount = wholeChecked
        ? allRegions.length
        : allRegions.filter((r) => selectedRegions.has(r.key)).length;
      const isPartial = !wholeChecked && selectedChildCount > 0;
      const hasChildren = visibleRegions.length > 0;
      const isOpen = hasChildren && (forceOpen || expandedCountries?.has(opt.value));

      const nodeWrap = el("div", `facet-tree-node${isOpen ? " is-open" : ""}`);
      const row = el(
        "div",
        `facet-tree-row${wholeChecked ? " is-checked" : ""}${isPartial ? " is-partial" : ""}`
      );

      const checkLabel = el("label", "facet-tree-check");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = wholeChecked;
      cb.indeterminate = isPartial;
      cb.dataset.focusKey = `country:${opt.value}`;
      cb.addEventListener("change", () => onToggleCountry(opt.value, cb.checked));
      checkLabel.append(
        cb,
        el("span", "store-dd-name", opt.value),
        el("span", "store-dd-count", (opt.count || 0).toLocaleString("en-US"))
      );
      row.appendChild(checkLabel);

      if (hasChildren) {
        const expBtn = el("button", `facet-expand-btn${isOpen ? " is-open" : ""}`);
        expBtn.type = "button";
        expBtn.dataset.focusKey = `expand:${opt.value}`;
        expBtn.setAttribute("aria-expanded", String(isOpen));
        expBtn.setAttribute(
          "aria-label",
          isOpen ? `Hide regions in ${opt.value}` : `Show regions in ${opt.value}`
        );
        expBtn.innerHTML =
          '<svg viewBox="0 0 12 12" width="14" height="14" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4.2 2.5L7.8 6l-3.6 3.5"/></svg>';
        expBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          onToggleCountryExpand(opt.value);
        });
        row.appendChild(expBtn);
      } else {
        row.appendChild(el("span", "facet-expand-spacer"));
      }

      nodeWrap.appendChild(row);

      if (isOpen) {
        const childrenBox = el("div", "facet-children");
        const regListExpanded = Boolean(expandedRegionLists?.has(opt.value));
        let shownRegions = visibleRegions;
        let hiddenRegions = 0;
        if (!qFold && !regListExpanded && visibleRegions.length > regionLimit + 2) {
          const topRegs = visibleRegions.slice(0, regionLimit);
          const topRegKeys = new Set(topRegs.map((r) => r.key));
          const extraCheckedRegs = visibleRegions.filter(
            (r) => !topRegKeys.has(r.key) && selectedRegions.has(r.key)
          );
          shownRegions = [...extraCheckedRegs, ...topRegs];
          hiddenRegions = visibleRegions.length - shownRegions.length;
        }

        const siblingNames = allRegions.map((r) => r.value);
        for (const reg of shownRegions) {
          const regChecked = wholeChecked || selectedRegions.has(reg.key);
          const rRow = el("div", `facet-tree-row facet-child-row${regChecked ? " is-checked" : ""}`);
          const rLabel = el(
            "label",
            `facet-tree-check facet-child-opt${regChecked ? " is-checked" : ""}`
          );
          const rCb = document.createElement("input");
          rCb.type = "checkbox";
          rCb.checked = regChecked;
          rCb.dataset.focusKey = `region:${reg.key}`;
          rCb.addEventListener("change", () =>
            onToggleRegion(opt.value, reg.value, rCb.checked, siblingNames)
          );
          rLabel.append(
            rCb,
            el("span", "store-dd-name", reg.value),
            el("span", "store-dd-count", (reg.count || 0).toLocaleString("en-US"))
          );
          const spacer = el("span", "facet-expand-spacer");
          spacer.setAttribute("aria-hidden", "true");
          rRow.append(rLabel, spacer);
          childrenBox.appendChild(rRow);
        }

        if (
          !qFold &&
          onToggleCountryRegionsExpanded &&
          (hiddenRegions > 0 || (regListExpanded && visibleRegions.length > regionLimit + 2))
        ) {
          const moreRegRow = el("div", "facet-child-more");
          const moreRegBtn = el(
            "button",
            "store-dd-group-toggle",
            regListExpanded ? "Show fewer regions" : `Show all ${visibleRegions.length} regions`
          );
          moreRegBtn.type = "button";
          moreRegBtn.dataset.focusKey = `more-regions:${opt.value}`;
          moreRegBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            onToggleCountryRegionsExpanded(opt.value);
          });
          moreRegRow.appendChild(moreRegBtn);
          childrenBox.appendChild(moreRegRow);
        }

        nodeWrap.appendChild(childrenBox);
      }

      list.appendChild(nodeWrap);
    }
  }

  section.appendChild(list);

  if (!qFold && onToggleExpanded && (hiddenCount > 0 || (expanded && matchedEntries.length > initialLimit))) {
    const moreRow = el("div", "facet-more-row");
    const moreBtn = el(
      "button",
      "store-dd-group-toggle",
      expanded ? "Show fewer" : `Show all ${matchedEntries.length}`
    );
    moreBtn.type = "button";
    moreBtn.dataset.focusKey = "more-items";
    moreBtn.addEventListener("click", () => onToggleExpanded(!expanded));
    moreRow.appendChild(moreBtn);
    section.appendChild(moreRow);
  }

  body.appendChild(section);
  panel.appendChild(body);
  restorePanelFocus(panel, body, snap);
}
