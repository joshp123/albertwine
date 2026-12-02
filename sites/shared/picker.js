/**
 * Shared multi-select facet picker renderer (Country, Grape, etc.) for Albert Wine and Beerculator.
 * Reuses the `.store-dropdown-panel` / `.store-dd-*` design system from `sites/shared/base.css`.
 */

function foldSearchText(value) {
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

/**
 * Render a multi-select facet dropdown / mobile bottom sheet into `panel`.
 * Preserves search input focus/caret and scroll position across updates.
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
    onSearchChange = null,
    onToggleExpanded = null,
    onToggleValue,
    onSelectOnly,
    onReset,
    onDone,
  }
) {
  const prevBody = panel.querySelector(".store-dd-body");
  const prevScroll = prevBody ? prevBody.scrollTop : 0;
  const prevSearch = panel.querySelector(".facet-search-input");
  const hadSearchFocus = Boolean(prevSearch && document.activeElement === prevSearch);
  const selStart = hadSearchFocus ? prevSearch.selectionStart : null;
  const selEnd = hadSearchFocus ? prevSearch.selectionEnd : null;

  panel.textContent = "";

  const sheetHead = el("div", "store-dd-sheet-head");
  sheetHead.appendChild(el("span", "store-dd-sheet-title", title));
  const doneBtn = el("button", "sheet-done-btn", "Done");
  doneBtn.type = "button";
  doneBtn.addEventListener("click", () => onDone());
  sheetHead.appendChild(doneBtn);
  panel.appendChild(sheetHead);

  const isAny = !selected || selected.size === 0;
  const presetsRow = el("div", "store-dd-presets facet-presets-two");
  const anyBtn = el("button", `store-dd-preset-btn${isAny ? " is-active" : ""}`, anyLabel);
  anyBtn.type = "button";
  anyBtn.addEventListener("click", () => onReset());

  const clearBtn = el("button", "store-dd-preset-btn", "Clear");
  clearBtn.type = "button";
  clearBtn.disabled = isAny;
  clearBtn.addEventListener("click", () => onReset());

  presetsRow.append(anyBtn, clearBtn);
  panel.appendChild(presetsRow);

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
    searchInput.addEventListener("input", (e) => onSearchChange(e.target.value));
    searchWrap.appendChild(searchInput);
    panel.appendChild(searchWrap);
  }

  const body = el("div", "store-dd-body");
  const section = el("div", "store-dd-group");
  const head = el("div", "store-dd-group-head");
  head.appendChild(el("span", "store-dd-group-title", groupTitle));
  section.appendChild(head);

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
      cb.addEventListener("change", () => onToggleValue(opt.value, cb.checked));
      checkLabel.append(cb, el("span", "store-dd-name", opt.value));

      const onlyBtn = el("button", "store-dd-only", "Only");
      onlyBtn.type = "button";
      onlyBtn.hidden = checked && selected.size === 1;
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
    moreBtn.addEventListener("click", () => onToggleExpanded(!expanded));
    moreRow.appendChild(moreBtn);
    section.appendChild(moreRow);
  }

  body.appendChild(section);
  panel.appendChild(body);
  body.scrollTop = prevScroll;

  if (hadSearchFocus && searchInput) {
    searchInput.focus();
    if (selStart != null && selEnd != null) {
      try {
        searchInput.setSelectionRange(selStart, selEnd);
      } catch {
        // Ignore selection errors on unsupported input types
      }
    }
  }
}
