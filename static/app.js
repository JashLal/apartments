(() => {
  "use strict";

  const STATUS_OPTIONS = ["pending", "interested", "in progress", "unavailable", "uninterested"];
  const ALL_STATUSES = new Set(STATUS_OPTIONS);
  const STATUS_LABELS = {
    pending: "Pending",
    interested: "Interested",
    "in progress": "In progress",
    unavailable: "Unavailable",
    uninterested: "Uninterested",
  };
  const SOURCES = { craigslist: "Craigslist", zillow: "Zillow" };
  const SOURCE_ICONS = {
    craigslist: "/favicons/craigslist.ico",
    zillow: "/favicons/zillow.png",
  };
  const MISSING_VALUES = new Set(["", "not listed", "n/a", "na", "unknown", "tbd", "-", "—"]);
  const MONTHS = {
    jan: 1, january: 1, feb: 2, february: 2, mar: 3, march: 3,
    apr: 4, april: 4, may: 5, jun: 6, june: 6, jul: 7, july: 7,
    aug: 8, august: 8, sep: 9, sept: 9, september: 9, oct: 10,
    october: 10, nov: 11, november: 11, dec: 12, december: 12,
  };
  const DETAIL_ORDER = [
    "Address", "Unit number", "Neighborhood", "Tier", "Neighborhood confidence",
    "Base rent", "Total monthly rent", "Extra fees", "Deposit",
    "Availability date", "Date added", "Date posted", "Date updated", "Date Scraped",
    "Bedrooms", "Bathrooms",
    "Sq ft", "Lease terms", "Laundry (in-unit / on-site / none)", "Pet policy",
    "Building amenities", "Contact email", "Source", "Posting ID", "New this run (Y/N)", "Possible repost",
    "Scam warning signs", "Missing info", "Notes",
  ];
  const DETAIL_LABELS = {
    "Laundry (in-unit / on-site / none)": "Laundry",
    "New this run (Y/N)": "New this run",
    "Sq ft": "Square footage",
  };
  // Timestamp-valued fields are displayed in the selected timezone (ET by
  // default). Date-only values (legacy rows) show just the date.
  const TIMESTAMP_FIELDS = new Set(["Date added", "Date posted", "Date updated", "Date Scraped"]);
  const TIMEZONES = {
    "America/New_York": "ET",
    "America/Los_Angeles": "PT",
  };
  const DEFAULT_TIMEZONE = "America/New_York";
  // Quick-send confirmation defaults (editable in the dialog before sending).
  const DEFAULT_OUTREACH_CC = "nguyen.jenie@gmail.com";
  const DEFAULT_OUTREACH_BODY = "intentionally left empty";
  // Filter selections persist in a cookie so a refresh keeps your view.
  const FILTER_COOKIE_NAME = "apartment-filters";
  const FILTER_COOKIE_MAX_AGE = 60 * 60 * 24 * 365;
  const WIDE_DETAILS = new Set([
    "Building amenities", "Possible repost", "Scam warning signs", "Missing info", "Notes",
  ]);

  const state = {
    listings: [],
    visibleListings: [],
    activeId: null,
    loaded: false,
    loading: false,
    saving: false,
    lastModified: null,
    timezone: DEFAULT_TIMEZONE,
    emailConfig: null,
    outreachSent: new Set(),
    outreachRequest: 0,
    outreachEmails: [],
    outreachId: null,
    quickSendId: null,
    quickSendReplyTo: null,
    quickSendSending: false,
    authenticated: false,
    savedFilters: null,
  };

  const elements = {
    body: document.getElementById("listings-body"),
    rowTemplate: document.getElementById("listing-row-template"),
    tableShell: document.getElementById("table-shell"),
    tableFooter: document.getElementById("table-footer"),
    emptyState: document.getElementById("empty-state"),
    loadingMessage: document.getElementById("loading-message"),
    errorMessage: document.getElementById("error-message"),
    errorDetail: document.getElementById("error-detail"),
    resultCount: document.getElementById("result-count"),
    databaseUpdated: document.getElementById("database-updated"),
    filterForm: document.getElementById("filter-form"),
    search: document.getElementById("search-filter"),
    statusFilter: document.getElementById("status-filter"),
    statusFilterSummary: document.getElementById("status-filter-summary"),
    sourceFilter: document.getElementById("source-filter"),
    sourceFilterSummary: document.getElementById("source-filter-summary"),
    tierFilter: document.getElementById("tier-filter"),
    neighborhoodFilter: document.getElementById("neighborhood-filter"),
    neighborhoodFilterSummary: document.getElementById("neighborhood-filter-summary"),
    neighborhoodFilterOptions: document.getElementById("neighborhood-filter-options"),
    baseMin: document.getElementById("base-min-filter"),
    baseMax: document.getElementById("base-max-filter"),
    totalMin: document.getElementById("total-min-filter"),
    totalMax: document.getElementById("total-max-filter"),
    sort: document.getElementById("sort-select"),
    timezone: document.getElementById("timezone-select"),
    selectionPanel: document.querySelector(".selection-panel"),
    selectionCount: document.getElementById("selection-count"),
    selectionHelp: document.getElementById("selection-help"),
    refresh: document.getElementById("refresh-button"),
    reset: document.getElementById("reset-button"),
    emptyReset: document.getElementById("empty-reset-button"),
    retry: document.getElementById("retry-button"),
    dialog: document.getElementById("listing-dialog"),
    dialogClose: document.getElementById("dialog-close"),
    dialogTitle: document.getElementById("dialog-title"),
    dialogLocation: document.getElementById("dialog-location"),
    dialogBadge: document.getElementById("dialog-badge"),
    dialogPrice: document.getElementById("dialog-price"),
    dialogPriceCaption: document.getElementById("dialog-price-caption"),
    dialogStatus: document.getElementById("dialog-status"),
    dialogDetails: document.getElementById("dialog-details"),
    dialogLink: document.getElementById("dialog-link"),
    dialogLinkLabel: document.getElementById("dialog-link-label"),
    quickSendDialog: document.getElementById("quick-send-dialog"),
    quickSendClose: document.getElementById("quick-send-close"),
    quickSendTitle: document.getElementById("quick-send-title"),
    quickSendLocation: document.getElementById("quick-send-location"),
    quickSendForm: document.getElementById("quick-send-form"),
    quickSendTo: document.getElementById("quick-send-to"),
    quickSendCc: document.getElementById("quick-send-cc"),
    quickSendSubject: document.getElementById("quick-send-subject"),
    quickSendBody: document.getElementById("quick-send-body"),
    quickSendCancel: document.getElementById("quick-send-cancel"),
    quickSendSubmit: document.getElementById("quick-send-submit"),
    outreachDialog: document.getElementById("outreach-dialog"),
    outreachClose: document.getElementById("outreach-close"),
    outreachCloseFooter: document.getElementById("outreach-close-footer"),
    outreachTitle: document.getElementById("outreach-dialog-title"),
    outreachLocation: document.getElementById("outreach-dialog-location"),
    outreachBadge: document.getElementById("outreach-dialog-badge"),
    outreachThread: document.getElementById("outreach-thread"),
    outreachSyncNote: document.getElementById("outreach-sync-note"),
    toast: document.getElementById("toast"),
    toastMessage: document.getElementById("toast-message"),
    loginView: document.getElementById("login-view"),
    loginForm: document.getElementById("login-form"),
    loginUsername: document.getElementById("login-username"),
    loginPassword: document.getElementById("login-password"),
    loginError: document.getElementById("login-error"),
    loginSubmit: document.getElementById("login-submit"),
    logoutButton: document.getElementById("logout-button"),
  };

  let toastTimer;

  function text(value) {
    return value === null || value === undefined ? "" : String(value).trim();
  }

  function normalizeStatus(value) {
    const normalized = text(value).toLowerCase().replace(/[-_]/g, " ").replace(/\s+/g, " ");
    return normalized || "pending";
  }

  function statusLabel(status) {
    const normalized = normalizeStatus(status);
    return STATUS_LABELS[normalized] || normalized.replace(/\b\w/g, (letter) => letter.toUpperCase());
  }

  function statusClass(status) {
    return `status-${normalizeStatus(status).replace(/[^a-z0-9]+/g, "-")}`;
  }

  function normalizeSource(value) {
    const normalized = text(value).trim().toLowerCase();
    return SOURCES[normalized] ? normalized : "craigslist";
  }

  function sourceLabel(source) {
    return SOURCES[source] || text(source) || "Craigslist";
  }

  function styleStatus(element, status, baseClass) {
    element.className = `${baseClass} ${statusClass(status)}`;
  }

  function setStatusBadge(element, status) {
    styleStatus(element, status, "status-pill");
    element.textContent = statusLabel(status);
  }

  function isMissing(value) {
    return MISSING_VALUES.has(text(value).toLowerCase());
  }

  function display(value) {
    return isMissing(value) ? "—" : text(value);
  }

  function numericValue(value) {
    if (isMissing(value)) return null;
    const cleaned = text(value).replace(/[$,\s]/g, "");
    const number = Number(cleaned);
    return Number.isFinite(number) ? number : null;
  }

  function validUtcDate(year, month, day) {
    const timestamp = Date.UTC(year, month - 1, day);
    const date = new Date(timestamp);
    if (
      date.getUTCFullYear() !== year
      || date.getUTCMonth() !== month - 1
      || date.getUTCDate() !== day
    ) return null;
    return timestamp;
  }

  function parseIsoDate(value) {
    const match = text(value).match(/^(\d{4})-(\d{1,2})-(\d{1,2})(?:$|T)/);
    if (!match) return null;
    return validUtcDate(Number(match[1]), Number(match[2]), Number(match[3]));
  }

  // Full ISO timestamps parse to their real instant; legacy date-only values
  // fall back to UTC midnight of that date. Unparseable values return null.
  function parseTimestamp(value) {
    const raw = text(value);
    if (!raw) return null;
    if (!/^\d{4}-\d{2}-\d{2}T/.test(raw)) return parseIsoDate(raw);
    const epoch = Date.parse(raw);
    return Number.isNaN(epoch) ? null : epoch;
  }

  function loadTimezone() {
    try {
      const stored = window.localStorage.getItem("apartment-timezone");
      if (stored && TIMEZONES[stored]) return stored;
    } catch (_error) {
      // Ignore unavailable storage (e.g. blocked cookies).
    }
    return DEFAULT_TIMEZONE;
  }

  // Format a UTC ISO timestamp (or legacy date-only value) in the selected
  // timezone. Returns null when the value can't be parsed.
  function formatTimestamp(value) {
    const raw = text(value);
    const epoch = parseTimestamp(raw);
    if (epoch === null) return null;
    const options = { month: "short", day: "numeric", year: "numeric", timeZone: state.timezone };
    if (!/^\d{4}-\d{2}-\d{2}T/.test(raw)) {
      return new Intl.DateTimeFormat("en-US", options).format(epoch);
    }
    const withTime = { ...options, hour: "numeric", minute: "2-digit" };
    return `${new Intl.DateTimeFormat("en-US", withTime).format(epoch)} ${TIMEZONES[state.timezone]}`;
  }

  function nearestMonthDay(month, day, reference) {
    const referenceYear = new Date(reference).getUTCFullYear();
    const candidates = [referenceYear - 1, referenceYear, referenceYear + 1]
      .map((year) => validUtcDate(Number(year), month, day))
      .filter((value) => value !== null);
    if (!candidates.length) return null;
    return candidates.reduce((nearest, candidate) => (
      Math.abs(candidate - reference) < Math.abs(nearest - reference) ? candidate : nearest
    ));
  }

  // Availability is free text in the source CSV. Parse common formats without
  // changing what the user sees; unparseable/missing values always sort last.
  function parseAvailability(value, reference) {
    const original = text(value);
    const normalized = original.toLowerCase().replace(/\s+/g, " ");
    if (MISSING_VALUES.has(normalized)) return null;
    if (/^(now|available now|today|immediate|immediately|asap)$/.test(normalized)) {
      return reference;
    }

    const iso = parseIsoDate(original);
    if (iso !== null) return iso;

    let match = original.match(/^(\d{1,2})\/(\d{1,2})\/(\d{2}|\d{4})$/);
    if (match) {
      let year = Number(match[3]);
      if (match[3].length === 2) year += 2000;
      return validUtcDate(year, Number(match[1]), Number(match[2]));
    }

    match = original.match(/^(\d{1,2})\/(\d{1,2})$/);
    if (match) return nearestMonthDay(Number(match[1]), Number(match[2]), reference);

    match = original.match(/^(\d{1,2})\/(\d{4})$/);
    if (match) return validUtcDate(Number(match[2]), Number(match[1]), 1);

    match = original.match(/^([a-zA-Z]+)\.?\s+(\d{1,2})(?:,?\s+(\d{4}))?$/);
    if (match && MONTHS[match[1].toLowerCase()]) {
      const month = MONTHS[match[1].toLowerCase()];
      const day = Number(match[2]);
      return match[3]
        ? validUtcDate(Number(match[3]), month, day)
        : nearestMonthDay(month, day, reference);
    }

    match = original.match(/^(\d{1,2})\s+([a-zA-Z]+)\.?(?:,?\s+(\d{4}))?$/);
    if (match && MONTHS[match[2].toLowerCase()]) {
      const month = MONTHS[match[2].toLowerCase()];
      const day = Number(match[1]);
      return match[3]
        ? validUtcDate(Number(match[3]), month, day)
        : nearestMonthDay(month, day, reference);
    }

    return null;
  }

  function normalizeListing(row, index) {
    const raw = {};
    Object.keys(row || {}).forEach((key) => { raw[key] = text(row[key]); });
    const postingId = text(raw["Posting ID"]);
    const savedStatus = normalizeStatus(raw.Status);
    return {
      raw,
      id: postingId || `row-${index + 1}`,
      selectable: Boolean(postingId),
      title: text(raw.Title) || "Untitled listing",
      neighborhood: text(raw.Neighborhood),
      baseRent: numericValue(raw["Base rent"]),
      totalRent: numericValue(raw["Total monthly rent"]),
      sqft: numericValue(raw["Sq ft"]),
      dateAdded: parseTimestamp(raw["Date added"]),
      datePosted: parseTimestamp(raw["Date posted"]),
      dateUpdated: parseTimestamp(raw["Date updated"]),
      availability: null,
      source: normalizeSource(raw.Source),
      savedStatus,
      draftStatus: savedStatus,
    };
  }

  function applyData(payload) {
    if (!payload || !Array.isArray(payload.listings)) {
      throw new Error("The server returned an invalid listings response.");
    }
    const pendingDrafts = new Map(state.listings
      .filter((listing) => listing.selectable && listing.draftStatus !== listing.savedStatus)
      .map((listing) => [listing.id, listing.draftStatus]));
    state.listings = payload.listings.map(normalizeListing);
    state.listings.forEach((listing) => {
      const draft = pendingDrafts.get(listing.id);
      if (draft !== undefined && draft !== listing.savedStatus) listing.draftStatus = draft;
    });
    const addedDates = state.listings
      .map((listing) => listing.dateAdded)
      .filter((value) => value !== null);
    const reference = addedDates.length ? Math.max(...addedDates) : Date.now();
    state.listings.forEach((listing) => {
      listing.availability = parseAvailability(listing.raw["Availability date"], reference);
    });
    state.lastModified = payload.lastModified || null;
    state.loaded = true;
    populateFilterOptions();
  }

  function populateFilterOptions() {
    const tiers = [...new Set(state.listings.map((listing) => display(listing.raw.Tier)))];
    const neighborhoods = [...new Set(state.listings.map((listing) => display(listing.raw.Neighborhood)))];
    const tierRank = (value) => {
      const match = value.match(/^Tier\s+(\d+)$/i);
      if (match) return Number(match[1]);
      if (value === "Unranked") return 90;
      if (value === "Excluded") return 100;
      if (value === "—") return 110;
      return 50;
    };
    tiers.sort((a, b) => tierRank(a) - tierRank(b) || a.localeCompare(b));
    neighborhoods.sort((a, b) => {
      if (a === "—") return 1;
      if (b === "—") return -1;
      return a.localeCompare(b);
    });
    replaceOptions(elements.tierFilter, tiers, "All tiers");
    replaceCheckboxOptions(
      elements.neighborhoodFilterOptions, "neighborhood-filter", neighborhoods, "All neighborhoods",
    );
    applySavedDynamicFilters();
    updateNeighborhoodFilter();
  }

  function replaceOptions(select, values, allLabel) {
    const previous = select.value || "all";
    select.replaceChildren();
    const allOption = document.createElement("option");
    allOption.value = "all";
    allOption.textContent = allLabel;
    select.append(allOption);
    values.forEach((value) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = value;
      select.append(option);
    });
    select.value = values.includes(previous) ? previous : "all";
  }

  function replaceCheckboxOptions(fieldset, name, values, allLabel) {
    const previous = [...fieldset.querySelectorAll(`input[name="${name}"]:checked`)]
      .map((input) => input.value)
      .filter((value) => value !== "all");
    const legend = fieldset.querySelector("legend");
    fieldset.replaceChildren();
    if (legend) fieldset.append(legend);

    const makeOption = (value, label, isDefault = false) => {
      const wrapper = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.name = name;
      input.value = value;
      input.defaultChecked = isDefault;
      input.checked = isDefault;
      const labelText = document.createElement("span");
      labelText.textContent = label;
      wrapper.append(input, labelText);
      return wrapper;
    };

    fieldset.append(makeOption("all", allLabel, true));
    values.forEach((value) => fieldset.append(makeOption(value, value)));
    setCheckboxFilter(fieldset, name, previous);
  }

  function inputNumber(input) {
    if (input.value === "") return null;
    const value = Number(input.value);
    return Number.isFinite(value) ? Math.max(0, value) : null;
  }

  function selectedCheckboxValues(container, name) {
    const selected = [...container.querySelectorAll(`input[name="${name}"]:checked`)]
      .map((input) => input.value);
    if (!selected.length || selected.includes("all")) return new Set();
    return new Set(selected);
  }

  function syncCheckboxFilter(
    container, name, summary, allLabel, pluralNoun, formatSingle, changedInput = null,
  ) {
    const inputs = [...container.querySelectorAll(`input[name="${name}"]`)];
    const all = inputs.find((input) => input.value === "all");
    if (!all) return;
    if (changedInput) {
      if (changedInput.value === "all" && changedInput.checked) {
        inputs.forEach((input) => { if (input !== all) input.checked = false; });
      } else if (changedInput.value !== "all" && changedInput.checked) {
        all.checked = false;
      }
    }
    const chosen = inputs.filter((input) => input.value !== "all" && input.checked);
    if (!chosen.length) all.checked = true;
    summary.textContent = all.checked
      ? allLabel
      : chosen.length === 1
        ? formatSingle(chosen[0].value)
        : `${chosen.length} ${pluralNoun}`;
    summary.title = all.checked
      ? ""
      : chosen.map((input) => formatSingle(input.value)).join(", ");
  }

  function selectedStatuses() {
    return selectedCheckboxValues(elements.statusFilter, "status-filter");
  }

  function updateStatusFilter(changedInput = null) {
    syncCheckboxFilter(
      elements.statusFilter, "status-filter", elements.statusFilterSummary,
      "All statuses", "statuses", statusLabel, changedInput,
    );
  }

  function selectedSources() {
    return selectedCheckboxValues(elements.sourceFilter, "source-filter");
  }

  function updateSourceFilter(changedInput = null) {
    syncCheckboxFilter(
      elements.sourceFilter, "source-filter", elements.sourceFilterSummary,
      "All sources", "sources", sourceLabel, changedInput,
    );
  }

  function selectedNeighborhoods() {
    return selectedCheckboxValues(elements.neighborhoodFilter, "neighborhood-filter");
  }

  function updateNeighborhoodFilter(changedInput = null) {
    syncCheckboxFilter(
      elements.neighborhoodFilter, "neighborhood-filter", elements.neighborhoodFilterSummary,
      "All neighborhoods", "neighborhoods", (value) => value, changedInput,
    );
  }

  function currentFilters() {
    return {
      query: elements.search.value.trim().toLowerCase(),
      statuses: selectedStatuses(),
      sources: selectedSources(),
      tier: elements.tierFilter.value,
      neighborhoods: selectedNeighborhoods(),
      baseMin: inputNumber(elements.baseMin),
      baseMax: inputNumber(elements.baseMax),
      totalMin: inputNumber(elements.totalMin),
      totalMax: inputNumber(elements.totalMax),
    };
  }

  function inRange(value, minimum, maximum) {
    if (minimum === null && maximum === null) return true;
    if (value === null) return false;
    return (minimum === null || value >= minimum) && (maximum === null || value <= maximum);
  }

  function filteredListings() {
    const filters = currentFilters();
    return state.listings.filter((listing) => {
      if (filters.query) {
        const haystack = [
          listing.title, listing.raw.Address, listing.raw.Neighborhood, listing.raw["Posting ID"],
        ].join(" ").toLowerCase();
        if (!haystack.includes(filters.query)) return false;
      }
      if (filters.statuses.size && !filters.statuses.has(listing.savedStatus)) return false;
      if (filters.sources.size && !filters.sources.has(listing.source)) return false;
      if (filters.tier !== "all" && display(listing.raw.Tier) !== filters.tier) return false;
      if (
        filters.neighborhoods.size
        && !filters.neighborhoods.has(display(listing.raw.Neighborhood))
      ) return false;
      return inRange(listing.baseRent, filters.baseMin, filters.baseMax)
        && inRange(listing.totalRent, filters.totalMin, filters.totalMax);
    });
  }

  function sortListings(listings) {
    const [key, directionName] = elements.sort.value.split(":");
    const direction = directionName === "desc" ? -1 : 1;
    return listings.sort((a, b) => {
      const aValue = a[key];
      const bValue = b[key];
      if (aValue === null && bValue !== null) return 1;
      if (aValue !== null && bValue === null) return -1;
      if (aValue !== null && bValue !== null && aValue !== bValue) {
        return (aValue - bValue) * direction;
      }
      return a.title.localeCompare(b.title) || a.id.localeCompare(b.id);
    });
  }

  const moneyFormatter = new Intl.NumberFormat("en-US", {
    style: "currency", currency: "USD", maximumFractionDigits: 0,
  });
  const numberFormatter = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });

  function formatMoney(value) {
    return value === null ? "—" : moneyFormatter.format(value);
  }

  function formatLayout(raw) {
    const bedrooms = numericValue(raw.Bedrooms);
    const bathrooms = numericValue(raw.Bathrooms);
    if (bedrooms === null && bathrooms === null) return "—";
    const bedLabel = bedrooms === null ? "" : bedrooms === 0 ? "Studio" : `${bedrooms}BR`;
    const bathLabel = bathrooms === null ? "" : `${bathrooms}BA`;
    if (bedLabel === "Studio" && bathLabel) return `Studio · ${bathLabel}`;
    return `${bedLabel}${bathLabel}` || "—";
  }

  function laundryText(value) {
    if (isMissing(value)) return "—";
    return text(value).replace(/\s*\(per posting text\)/i, "");
  }

  function safeExternalUrl(value) {
    try {
      const url = new URL(text(value));
      return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
    } catch (_error) {
      return null;
    }
  }

  function configureStatusSelect(select, listing) {
    const canEdit = listing.selectable && !state.saving;
    select.value = listing.draftStatus;
    styleStatus(select, listing.draftStatus, "status-select");
    select.disabled = !canEdit;

    const wrapper = select.closest(".status-select-wrapper");
    if (!listing.selectable) {
      wrapper.title = "This listing has no posting ID, so its status can't be saved.";
      select.setAttribute("aria-label", `Status for ${listing.title} is locked.`);
    } else {
      wrapper.title = state.saving ? "Saving status decisions…" : "Choose a status";
      select.setAttribute("aria-label", `Status for ${listing.title}`);
    }
  }

  function createRow(listing) {
    const fragment = elements.rowTemplate.content.cloneNode(true);
    const row = fragment.querySelector("tr");
    row.dataset.id = listing.id;
    row.classList.toggle("is-interested", listing.savedStatus === "interested");
    row.classList.toggle("has-pending", listing.draftStatus !== listing.savedStatus);

    configureStatusSelect(fragment.querySelector('[data-action="status"]'), listing);

    const titleButton = fragment.querySelector('[data-action="details"]');
    titleButton.textContent = listing.title;
    titleButton.title = listing.title;
    titleButton.setAttribute("aria-label", `View details for ${listing.title}`);

    fragment.querySelector('[data-cell="neighborhood"]').textContent = display(listing.neighborhood);
    fragment.querySelector('[data-cell="layout"]').textContent = formatLayout(listing.raw);
    const laundry = fragment.querySelector('[data-cell="laundry"]');
    laundry.textContent = laundryText(listing.raw["Laundry (in-unit / on-site / none)"]);
    laundry.title = display(listing.raw["Laundry (in-unit / on-site / none)"]);

    const totalOrBase = listing.totalRent !== null ? listing.totalRent : listing.baseRent;
    fragment.querySelector('[data-cell="rent"]').textContent = totalOrBase === null
      ? "—" : `${formatMoney(totalOrBase)}/mo`;
    fragment.querySelector('[data-cell="base-rent"]').textContent = listing.baseRent === null
      ? "" : `Base ${formatMoney(listing.baseRent)}`;

    const lease = fragment.querySelector('[data-cell="lease"]');
    lease.textContent = display(listing.raw["Lease terms"]);
    lease.title = display(listing.raw["Lease terms"]);
    fragment.querySelector('[data-cell="sqft"]').textContent = listing.sqft === null
      ? "—" : `${numberFormatter.format(listing.sqft)} ft²`;

    const link = fragment.querySelector('[data-cell="link"]');
    const favicon = fragment.querySelector('[data-cell="source-favicon"]');
    const url = safeExternalUrl(listing.raw["Direct URL"]);
    const linkLabel = `Open on ${sourceLabel(listing.source)}`;
    favicon.src = SOURCE_ICONS[listing.source] || SOURCE_ICONS.craigslist;
    fragment.querySelector('[data-cell="link-label"]').textContent = linkLabel;
    if (url) {
      link.href = url;
      link.title = linkLabel;
      link.setAttribute("aria-label", `${linkLabel}: ${listing.title}`);
    } else {
      link.hidden = true;
    }

    configureOutreachCells(fragment, listing);
    return fragment;
  }

  function configureOutreachCells(fragment, listing) {
    const sent = state.outreachSent.has(listing.id);
    const outreachCell = fragment.querySelector('[data-cell="outreach"]');
    outreachCell.replaceChildren(...createOutreachContents(listing, sent));

    const sendButton = fragment.querySelector('[data-action="quick-send"]');
    sendButton.setAttribute("aria-label", `Quick send outreach for ${listing.title}`);
    if (sent) {
      sendButton.disabled = true;
      sendButton.textContent = "Sent";
      sendButton.title = "Outreach has already been sent for this listing.";
    } else if (!emailEnabled()) {
      sendButton.disabled = true;
      sendButton.title = "Gmail outreach is not configured.";
    } else {
      sendButton.title = "Quick send an outreach email to this listing's contact.";
    }
  }

  function createOutreachContents(listing, sent) {
    if (!sent) {
      const none = document.createElement("span");
      none.className = "outreach-none";
      none.textContent = "Not sent";
      return [none];
    }
    const pill = document.createElement("span");
    pill.className = "outreach-sent-pill";
    pill.textContent = "Sent";
    const view = document.createElement("button");
    view.type = "button";
    view.className = "text-button view-outreach-button";
    view.dataset.action = "view-outreach";
    view.textContent = "View outreach";
    view.setAttribute("aria-label", `View the outreach thread for ${listing.title}`);
    return [pill, view];
  }

  function renderListings() {
    if (!state.loaded) return;
    state.visibleListings = sortListings(filteredListings());
    const fragment = document.createDocumentFragment();
    state.visibleListings.forEach((listing) => fragment.append(createRow(listing)));
    elements.body.replaceChildren(fragment);

    const count = state.visibleListings.length;
    const total = state.listings.length;
    elements.resultCount.textContent = `${count} of ${total} listing${total === 1 ? "" : "s"}`;
    elements.tableShell.hidden = count === 0;
    elements.emptyState.hidden = count !== 0;
    elements.tableFooter.hidden = count === 0;
    if (state.lastModified) {
      elements.databaseUpdated.textContent = formatTimestamp(state.lastModified) !== null
        ? `Database updated ${formatTimestamp(state.lastModified)}` : "";
    } else {
      elements.databaseUpdated.textContent = "";
    }
  }

  function pendingChanges() {
    return state.listings
      .filter((listing) => (
        listing.selectable
        && ALL_STATUSES.has(listing.draftStatus)
        && listing.savedStatus !== listing.draftStatus
      ))
      .map((listing) => ({ postingId: listing.id, status: listing.draftStatus }));
  }

  function renderSelection() {
    const interestedCount = state.listings.filter((listing) => listing.savedStatus === "interested").length;
    elements.selectionCount.textContent = `${interestedCount} interested`;
    elements.selectionPanel.classList.toggle("has-pending", state.saving);
    if (state.saving) {
      elements.selectionHelp.textContent = "Saving your status change to MySQL…";
    } else {
      elements.selectionHelp.textContent = "Status changes save to MySQL automatically.";
    }
  }

  function renderAll() {
    renderListings();
    renderSelection();
    if (elements.dialog.open && state.activeId) renderDialog(state.activeId);
  }

  function updateDraft(postingId, status) {
    const listing = state.listings.find((item) => item.id === postingId);
    if (!listing || !listing.selectable) return;
    const normalized = normalizeStatus(status);
    if (!ALL_STATUSES.has(normalized)) return;
    if (listing.draftStatus === normalized) return;
    listing.draftStatus = normalized;
    renderAll();
    saveStatusChanges();
  }

  function resetFilters() {
    elements.filterForm.reset();
    elements.statusFilter.open = false;
    elements.sourceFilter.open = false;
    elements.neighborhoodFilter.open = false;
    updateStatusFilter();
    updateSourceFilter();
    updateNeighborhoodFilter();
    clearFilterCookie();
    renderListings();
  }

  // -- filter persistence (cookies) ---------------------------------------

  function readCookie(name) {
    const prefix = `${name}=`;
    const parts = document.cookie ? document.cookie.split(";") : [];
    for (const part of parts) {
      const trimmed = part.trim();
      if (!trimmed.startsWith(prefix)) continue;
      try {
        return JSON.parse(decodeURIComponent(trimmed.slice(prefix.length)));
      } catch (_error) {
        return null;
      }
    }
    return null;
  }

  function writeCookie(name, value) {
    document.cookie = (
      `${name}=${encodeURIComponent(JSON.stringify(value))}`
      + `; path=/; max-age=${FILTER_COOKIE_MAX_AGE}; samesite=lax`
    );
  }

  function clearFilterCookie() {
    document.cookie = `${FILTER_COOKIE_NAME}=; path=/; max-age=0; samesite=lax`;
  }

  function saveFilters() {
    const statuses = [...elements.statusFilter.querySelectorAll('input[name="status-filter"]:checked')]
      .map((input) => input.value);
    const sources = [...elements.sourceFilter.querySelectorAll('input[name="source-filter"]:checked')]
      .map((input) => input.value);
    const neighborhoods = [...elements.neighborhoodFilter.querySelectorAll('input[name="neighborhood-filter"]:checked')]
      .map((input) => input.value);
    writeCookie(FILTER_COOKIE_NAME, {
      query: elements.search.value,
      statuses,
      sources,
      tier: elements.tierFilter.value,
      neighborhoods,
      baseMin: elements.baseMin.value,
      baseMax: elements.baseMax.value,
      totalMin: elements.totalMin.value,
      totalMax: elements.totalMax.value,
      sort: elements.sort.value,
    });
  }

  function setCheckboxFilter(container, name, savedValues) {
    const inputs = [...container.querySelectorAll(`input[name="${name}"]`)];
    const chosen = new Set((savedValues || []).filter((value) => (
      inputs.some((input) => input.value === value && input.value !== "all")
    )));
    inputs.forEach((input) => {
      input.checked = chosen.size ? chosen.has(input.value) : input.value === "all";
    });
  }

  // Restore filter selections saved in the cookie. Tier and neighborhood
  // wait for their options to be built from the listings (see
  // populateFilterOptions); everything else applies immediately.
  function restoreFilters() {
    const saved = readCookie(FILTER_COOKIE_NAME);
    if (!saved || typeof saved !== "object") return;
    state.savedFilters = saved;

    if (typeof saved.query === "string") elements.search.value = saved.query;
    setCheckboxFilter(elements.statusFilter, "status-filter", saved.statuses);
    setCheckboxFilter(elements.sourceFilter, "source-filter", saved.sources);
    ["baseMin", "baseMax", "totalMin", "totalMax"].forEach((key) => {
      if (typeof saved[key] === "string") {
        const input = { baseMin: elements.baseMin, baseMax: elements.baseMax,
          totalMin: elements.totalMin, totalMax: elements.totalMax }[key];
        input.value = saved[key];
      }
    });
    const sortOption = [...elements.sort.options].find((option) => option.value === saved.sort);
    if (sortOption) elements.sort.value = saved.sort;
  }

  function applySavedDynamicFilters() {
    const saved = state.savedFilters;
    if (!saved) return;
    if (typeof saved.tier === "string" && saved.tier !== "all") {
      if ([...elements.tierFilter.options].some((option) => option.value === saved.tier)) {
        elements.tierFilter.value = saved.tier;
      }
    }
    const savedNeighborhoods = Array.isArray(saved.neighborhoods)
      ? saved.neighborhoods
      : typeof saved.neighborhood === "string" && saved.neighborhood !== "all"
        ? [saved.neighborhood]
        : null;
    if (savedNeighborhoods) {
      setCheckboxFilter(elements.neighborhoodFilter, "neighborhood-filter", savedNeighborhoods);
    }
    state.savedFilters = null;
  }

  // -- authentication ----------------------------------------------------

  class UnauthorizedError extends Error {}

  function showLogin() {
    state.authenticated = false;
    elements.loginView.hidden = false;
    elements.logoutButton.hidden = true;
    if (!elements.loginUsername.value) elements.loginUsername.focus();
    else elements.loginPassword.focus();
  }

  function showApp() {
    state.authenticated = true;
    elements.loginView.hidden = true;
    elements.logoutButton.hidden = false;
  }

  async function requestJson(url, options = {}) {
    const response = await fetch(url, { cache: "no-store", ...options });
    if (response.status === 401) {
      showLogin();
      throw new UnauthorizedError("Sign in to continue.");
    }
    return responseJson(response);
  }

  async function submitLogin(event) {
    event.preventDefault();
    const username = elements.loginUsername.value.trim();
    const password = elements.loginPassword.value;
    if (!username || !password) {
      elements.loginError.textContent = "Enter a username and password.";
      elements.loginError.hidden = false;
      return;
    }
    elements.loginError.hidden = true;
    elements.loginSubmit.disabled = true;
    try {
      await requestJson("/api/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      });
      showApp();
      elements.loginForm.reset();
      loadEmailConfig();
      loadOutreachStatus();
      loadListings();
    } catch (error) {
      if (error instanceof UnauthorizedError) return;
      elements.loginError.textContent = error.message || "Sign in failed.";
      elements.loginError.hidden = false;
    } finally {
      elements.loginSubmit.disabled = false;
    }
  }

  async function logout() {
    try {
      await requestJson("/api/logout", { method: "POST" });
    } catch (_error) {
      // The session is gone either way; fall through to the login view.
    }
    showLogin();
  }

  async function responseJson(response) {
    let payload;
    try {
      payload = await response.json();
    } catch (_error) {
      throw new Error(`The server returned an invalid response (${response.status}).`);
    }
    if (!response.ok) throw new Error(payload.error || `Request failed (${response.status}).`);
    return payload;
  }

  async function loadListings() {
    if (state.loading || state.saving) return;

    state.loading = true;
    elements.refresh.classList.add("is-loading");
    elements.refresh.disabled = true;
    elements.errorMessage.hidden = true;
    if (!state.loaded) elements.loadingMessage.hidden = false;

    try {
      const payload = await requestJson("/api/listings");
      applyData(payload);
      elements.loadingMessage.hidden = true;
      elements.errorMessage.hidden = true;
      renderAll();
      loadOutreachStatus();
    } catch (error) {
      elements.loadingMessage.hidden = true;
      if (error instanceof UnauthorizedError) return;
      if (!state.loaded) {
        elements.tableShell.hidden = true;
        elements.tableFooter.hidden = true;
        elements.emptyState.hidden = true;
        elements.errorDetail.textContent = error.message;
        elements.errorMessage.hidden = false;
        elements.resultCount.textContent = "Listings unavailable";
      } else {
        showToast(error.message, true);
      }
    } finally {
      state.loading = false;
      elements.refresh.classList.remove("is-loading");
      elements.refresh.disabled = false;
    }
  }

  async function saveStatusChanges() {
    if (state.saving) return; // The in-flight save picks up any new drafts when it loops.
    state.saving = true;
    renderAll();
    let errorMessage = "";

    try {
      while (true) {
        const changes = pendingChanges();
        if (!changes.length) break;
        try {
          const payload = await requestJson("/api/status", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ changes }),
          });
          applyData(payload);
          showToast("Status saved to MySQL.");
        } catch (error) {
          if (error instanceof UnauthorizedError) return;
          errorMessage = error.message;
          state.listings.forEach((listing) => { listing.draftStatus = listing.savedStatus; });
          break;
        }
      }
    } finally {
      state.saving = false;
      renderAll();
    }

    if (errorMessage) showToast(`Couldn’t save status change: ${errorMessage}`, true);
  }

  function showToast(message, isError = false) {
    window.clearTimeout(toastTimer);
    elements.toastMessage.textContent = message;
    elements.toast.classList.toggle("is-error", isError);
    elements.toast.hidden = false;
    toastTimer = window.setTimeout(() => { elements.toast.hidden = true; }, isError ? 7000 : 4200);
  }

  function syncDialogOpenClass() {
    const anyOpen = [
      elements.dialog, elements.quickSendDialog, elements.outreachDialog,
    ].some((dialog) => dialog.open);
    document.body.classList.toggle("dialog-open", anyOpen);
  }

  async function loadEmailConfig() {
    try {
      state.emailConfig = await requestJson("/api/email/config");
    } catch (error) {
      if (error instanceof UnauthorizedError) return;
      state.emailConfig = { gmailConfigured: false };
    }
    renderListings();
  }

  function emailEnabled() {
    return Boolean(state.emailConfig && state.emailConfig.gmailConfigured);
  }

  async function loadOutreachStatus() {
    try {
      const payload = await requestJson("/api/emails/outreach");
      state.outreachSent = new Set(payload.postingIds || []);
    } catch (error) {
      if (error instanceof UnauthorizedError) return;
      state.outreachSent = new Set();
    }
    renderListings();
  }

  function createEmailCard(email) {
    const card = document.createElement("article");
    card.className = `email-message email-${email.direction}`;

    const meta = document.createElement("div");
    meta.className = "email-meta";
    const pill = document.createElement("span");
    pill.className = `email-direction email-direction-${email.direction}`;
    pill.textContent = email.direction === "outbound" ? "Sent" : "Received";
    meta.append(pill);

    const participants = document.createElement("span");
    participants.className = "email-participants";
    if (email.direction === "outbound") {
      const cc = text(email.cc);
      participants.textContent = cc
        ? `to ${text(email.to) || "unknown"} · cc ${cc}`
        : `to ${text(email.to) || "unknown"}`;
    } else {
      participants.textContent = `from ${text(email.from) || "unknown"}`;
    }
    meta.append(participants);

    const date = document.createElement("time");
    const formatted = formatTimestamp(email.date);
    if (formatted !== null) date.textContent = formatted;
    meta.append(date);
    card.append(meta);

    const subject = document.createElement("p");
    subject.className = "email-subject";
    subject.textContent = text(email.subject) || "(no subject)";
    card.append(subject);

    const body = document.createElement("pre");
    body.className = "email-body";
    body.textContent = text(email.body) || "(empty message)";
    card.append(body);

    if (email.direction === "inbound") {
      const reply = document.createElement("button");
      reply.type = "button";
      reply.className = "text-button email-reply-button";
      reply.textContent = "Reply";
      reply.addEventListener("click", () => openQuickSend(email.postingId, email));
      card.append(reply);
    }
    return card;
  }

  function openListing(postingId) {
    const listing = state.listings.find((item) => item.id === postingId);
    if (!listing) return;
    state.activeId = postingId;
    renderDialog(postingId);
    if (!elements.dialog.open) {
      elements.dialog.showModal();
      document.body.classList.add("dialog-open");
    }
  }

  // -- quick send (confirmation dialog) ------------------------------------

  function openQuickSend(postingId, replyEmail = null) {
    const listing = state.listings.find((item) => item.id === postingId);
    if (!listing) return;
    if (!replyEmail && state.outreachSent.has(postingId)) return;
    state.quickSendId = postingId;
    state.quickSendReplyTo = replyEmail ? replyEmail.id : null;
    elements.quickSendTitle.textContent = replyEmail
      ? `Reply — ${listing.title}`
      : listing.title;
    const location = [listing.raw.Neighborhood, listing.raw.Address]
      .filter((value) => !isMissing(value));
    elements.quickSendLocation.textContent = location.length
      ? location.join(" · ") : "Location not listed";

    if (replyEmail) {
      elements.quickSendTo.value = text(replyEmail.from);
      elements.quickSendSubject.value = "Re: " + text(replyEmail.subject)
        .replace(/^\s*(re|fw|fwd)\s*:\s*/i, "");
      elements.quickSendBody.value = "";
      elements.quickSendBody.placeholder = "Leave blank to send the default reply";
    } else {
      elements.quickSendTo.value = text(listing.raw["Contact email"]);
      elements.quickSendSubject.value = listing.title
        ? `Apartment inquiry — ${listing.title}` : "Apartment inquiry";
      elements.quickSendBody.value = DEFAULT_OUTREACH_BODY;
      elements.quickSendBody.placeholder = "Leave blank to send the default outreach message";
    }
    elements.quickSendCc.value = DEFAULT_OUTREACH_CC;

    updateQuickSendUi();
    if (!elements.quickSendDialog.open) {
      elements.quickSendDialog.showModal();
      document.body.classList.add("dialog-open");
    }
    elements.quickSendTo.focus();
  }

  function closeQuickSend() {
    if (state.quickSendSending) return;
    elements.quickSendDialog.close();
  }

  function updateQuickSendUi() {
    const sending = state.quickSendSending;
    elements.quickSendForm
      .querySelectorAll("input, textarea, button")
      .forEach((control) => {
        if (control === elements.quickSendSubmit) return;
        control.disabled = sending;
      });
    elements.quickSendSubmit.disabled = sending || !elements.quickSendTo.value.trim();
    elements.quickSendSubmit.querySelector("span").textContent = sending
      ? "Sending…" : "Send email";
  }

  async function sendQuickEmail() {
    if (state.quickSendSending || !state.quickSendId) return;
    const postingId = state.quickSendId;
    const payload = {
      postingId,
      to: elements.quickSendTo.value.trim(),
      cc: elements.quickSendCc.value.trim(),
      subject: elements.quickSendSubject.value.trim(),
      body: elements.quickSendBody.value,
    };
    if (state.quickSendReplyTo) payload.replyToEmailId = state.quickSendReplyTo;
    state.quickSendSending = true;
    updateQuickSendUi();
    let successMessage = "";
    let errorMessage = "";
    try {
      await requestJson("/api/email/send", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      successMessage = `Email sent to ${payload.to}.`;
    } catch (error) {
      if (error instanceof UnauthorizedError) return;
      errorMessage = error.message;
    } finally {
      state.quickSendSending = false;
      updateQuickSendUi();
    }
    if (successMessage) {
      state.outreachSent.add(postingId);
      const listing = state.listings.find((item) => item.id === postingId);
      if (listing) {
        listing.savedStatus = "in progress";
        listing.draftStatus = "in progress";
      }
      elements.quickSendDialog.close();
      renderAll();
      if (state.outreachId === postingId) loadOutreachEmails(postingId);
      showToast(successMessage);
    }
    if (errorMessage) showToast(`Couldn’t send the email: ${errorMessage}`, true);
  }

  // -- outreach thread modal ------------------------------------------------

  function openOutreach(postingId) {
    const listing = state.listings.find((item) => item.id === postingId);
    if (!listing) return;
    state.outreachId = postingId;
    elements.outreachTitle.textContent = listing.title;
    const location = [listing.raw.Neighborhood, listing.raw.Address]
      .filter((value) => !isMissing(value));
    elements.outreachLocation.textContent = location.length
      ? location.join(" · ") : "Location not listed";
    setStatusBadge(elements.outreachBadge, listing.savedStatus);
    const lastSync = state.emailConfig && formatTimestamp(state.emailConfig.lastSyncAt);
    elements.outreachSyncNote.textContent = lastSync
      ? `Last reply check: ${lastSync}` : "";
    state.outreachEmails = [];
    renderOutreachThread();
    if (!elements.outreachDialog.open) {
      elements.outreachDialog.showModal();
      document.body.classList.add("dialog-open");
    }
    loadOutreachEmails(postingId);
  }

  async function loadOutreachEmails(postingId) {
    const request = ++state.outreachRequest;
    try {
      const payload = await requestJson(
        `/api/emails?postingId=${encodeURIComponent(postingId)}`,
      );
      if (request !== state.outreachRequest || state.outreachId !== postingId) return;
      state.outreachEmails = payload.emails || [];
      renderOutreachThread();
    } catch (error) {
      if (request !== state.outreachRequest || error instanceof UnauthorizedError) return;
      state.outreachEmails = [];
      renderOutreachThread();
      showToast(`Couldn’t load the outreach thread: ${error.message}`, true);
    }
  }

  function renderOutreachThread() {
    const fragment = document.createDocumentFragment();
    if (!state.outreachEmails.length) {
      const empty = document.createElement("p");
      empty.className = "email-empty";
      empty.textContent = "No emails yet for this listing.";
      fragment.append(empty);
    } else {
      state.outreachEmails.forEach((email) => fragment.append(createEmailCard(email)));
    }
    elements.outreachThread.replaceChildren(fragment);
  }

  function renderDialog(postingId) {
    const listing = state.listings.find((item) => item.id === postingId);
    if (!listing) {
      elements.dialog.close();
      return;
    }
    elements.dialogTitle.textContent = listing.title;
    const location = [listing.raw.Neighborhood, listing.raw.Address]
      .filter((value) => !isMissing(value));
    elements.dialogLocation.textContent = location.length ? location.join(" · ") : "Location not listed";
    setStatusBadge(elements.dialogBadge, listing.savedStatus);

    const totalOrBase = listing.totalRent !== null ? listing.totalRent : listing.baseRent;
    elements.dialogPrice.textContent = totalOrBase === null ? "Price not listed" : `${formatMoney(totalOrBase)}/mo`;
    elements.dialogPriceCaption.textContent = listing.totalRent !== null
      ? "total monthly rent" : "base monthly rent";
    configureStatusSelect(elements.dialogStatus, listing);

    const knownFields = new Set(DETAIL_ORDER);
    const extraFields = Object.keys(listing.raw).filter((key) => (
      !knownFields.has(key) && !["Title", "Status", "Interested", "Direct URL"].includes(key)
    ));
    const fields = DETAIL_ORDER.filter((key) => (
      Object.prototype.hasOwnProperty.call(listing.raw, key)
    )).concat(extraFields);
    const fragment = document.createDocumentFragment();
    fields.forEach((key) => {
      const container = document.createElement("div");
      container.className = "detail-item";
      if (WIDE_DETAILS.has(key)) container.classList.add("detail-wide");
      const term = document.createElement("dt");
      term.textContent = DETAIL_LABELS[key] || key;
      const description = document.createElement("dd");
      let shown = text(listing.raw[key]) || "—";
      if (key === "Source") {
        shown = sourceLabel(normalizeSource(listing.raw[key]));
      }
      if (TIMESTAMP_FIELDS.has(key)) {
        const formatted = formatTimestamp(listing.raw[key]);
        if (formatted !== null) shown = formatted;
      }
      description.textContent = shown;
      container.append(term, description);
      fragment.append(container);
    });
    elements.dialogDetails.replaceChildren(fragment);

    const url = safeExternalUrl(listing.raw["Direct URL"]);
    elements.dialogLink.hidden = !url;
    if (url) {
      const linkLabel = `Open on ${sourceLabel(listing.source)}`;
      elements.dialogLink.href = url;
      elements.dialogLinkLabel.textContent = linkLabel;
      elements.dialogLink.setAttribute("aria-label", `${linkLabel}: ${listing.title}`);
    } else {
      elements.dialogLink.removeAttribute("href");
    }
  }

  elements.filterForm.addEventListener("submit", (event) => event.preventDefault());
  elements.filterForm.addEventListener("input", (event) => {
    if (event.target.name === "status-filter") updateStatusFilter(event.target);
    if (event.target.name === "source-filter") updateSourceFilter(event.target);
    if (event.target.name === "neighborhood-filter") updateNeighborhoodFilter(event.target);
    saveFilters();
    renderListings();
  });
  elements.filterForm.addEventListener("change", () => {
    saveFilters();
    renderListings();
  });
  elements.sort.addEventListener("change", () => {
    saveFilters();
    renderListings();
  });
  elements.timezone.addEventListener("change", () => {
    state.timezone = TIMEZONES[elements.timezone.value] ? elements.timezone.value : DEFAULT_TIMEZONE;
    try {
      window.localStorage.setItem("apartment-timezone", state.timezone);
    } catch (_error) {
      // Ignore unavailable storage.
    }
    renderAll();
  });
  elements.reset.addEventListener("click", resetFilters);
  elements.emptyReset.addEventListener("click", resetFilters);
  elements.refresh.addEventListener("click", () => loadListings());
  elements.retry.addEventListener("click", () => loadListings());

  elements.body.addEventListener("change", (event) => {
    const select = event.target.closest('select[data-action="status"]');
    if (!select) return;
    const row = select.closest("tr[data-id]");
    if (row) updateDraft(row.dataset.id, select.value);
  });

  elements.body.addEventListener("click", (event) => {
    const row = event.target.closest("tr[data-id]");
    if (!row) return;
    if (event.target.closest('[data-action="details"]')) {
      openListing(row.dataset.id);
      return;
    }
    if (event.target.closest('[data-action="quick-send"]')) {
      openQuickSend(row.dataset.id);
      return;
    }
    if (event.target.closest('[data-action="view-outreach"]')) {
      openOutreach(row.dataset.id);
      return;
    }
    if (event.target.closest("a, button, input, label, select")) return;
    openListing(row.dataset.id);
  });

  elements.dialogStatus.addEventListener("change", () => {
    if (state.activeId) updateDraft(state.activeId, elements.dialogStatus.value);
  });
  elements.dialogClose.addEventListener("click", () => elements.dialog.close());

  elements.quickSendForm.addEventListener("submit", (event) => {
    event.preventDefault();
    sendQuickEmail();
  });
  elements.quickSendForm.addEventListener("input", updateQuickSendUi);
  elements.quickSendClose.addEventListener("click", closeQuickSend);
  elements.quickSendCancel.addEventListener("click", closeQuickSend);
  elements.quickSendDialog.addEventListener("click", (event) => {
    if (event.target === elements.quickSendDialog) closeQuickSend();
  });
  elements.quickSendDialog.addEventListener("close", () => {
    state.quickSendId = null;
    state.quickSendReplyTo = null;
    state.quickSendSending = false;
    elements.quickSendForm.reset();
    syncDialogOpenClass();
  });

  elements.outreachClose.addEventListener("click", () => elements.outreachDialog.close());
  elements.outreachCloseFooter.addEventListener("click", () => elements.outreachDialog.close());
  elements.outreachDialog.addEventListener("click", (event) => {
    if (event.target === elements.outreachDialog) elements.outreachDialog.close();
  });
  elements.outreachDialog.addEventListener("close", () => {
    state.outreachId = null;
    state.outreachRequest += 1;
    state.outreachEmails = [];
    syncDialogOpenClass();
  });

  elements.dialog.addEventListener("click", (event) => {
    if (event.target === elements.dialog) elements.dialog.close();
  });
  elements.dialog.addEventListener("close", () => {
    state.activeId = null;
    syncDialogOpenClass();
  });

  document.addEventListener("click", (event) => {
    if (!elements.statusFilter.contains(event.target)) elements.statusFilter.open = false;
    if (!elements.sourceFilter.contains(event.target)) elements.sourceFilter.open = false;
    if (!elements.neighborhoodFilter.contains(event.target)) elements.neighborhoodFilter.open = false;
  });

  elements.loginForm.addEventListener("submit", submitLogin);
  elements.logoutButton.addEventListener("click", () => { logout(); });

  state.timezone = loadTimezone();
  elements.timezone.value = state.timezone;
  restoreFilters();
  updateStatusFilter();
  updateSourceFilter();
  updateNeighborhoodFilter();
  renderSelection();
  loadEmailConfig();
  loadListings();
})();
