(() => {
  "use strict";

  const STATUS_OPTIONS = ["pending", "interested", "in progress", "unavailable", "uninterested"];
  const ALL_STATUSES = new Set(STATUS_OPTIONS);
  const DEFAULT_REVIEW_STATUSES = ["pending", "interested"];
  const STATUS_LABELS = {
    pending: "Pending",
    interested: "Interested",
    "in progress": "In progress",
    unavailable: "Unavailable",
    uninterested: "Uninterested",
  };
  const STATUS_PRESETS = [
    { key: "active", label: "To review", statuses: DEFAULT_REVIEW_STATUSES },
    { key: "pending", label: "Pending", statuses: ["pending"] },
    { key: "interested", label: "Interested", statuses: ["interested"] },
    { key: "in progress", label: "In progress", statuses: ["in progress"] },
    { key: "all", label: "All", statuses: [] },
  ];
  const SOURCES = { craigslist: "Craigslist", zillow: "Zillow" };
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
    "Availability date", "Date updated", "Date added", "Date posted", "Date Scraped",
    "Bedrooms", "Bathrooms",
    "Sq ft", "Lease terms", "Laundry (in-unit / on-site / none)", "Pet policy",
    "Building amenities", "Contact email", "Source", "Posting ID", "New this run (Y/N)", "Possible repost",
    "Scam warning signs", "Missing info", "Notes",
  ];
  const DETAIL_LABELS = {
    "Date updated": "Posting Last Updated",
    "Date posted": "Posting Date",
    "Date added": "Record Added (Internal)",
    "Date Scraped": "Record Updated (Internal)",
    "Laundry (in-unit / on-site / none)": "Laundry",
    "New this run (Y/N)": "Record Reviewed",
    "Sq ft": "Square footage",
  };
  const TIMESTAMP_FIELDS = new Set(["Date added", "Date posted", "Date updated", "Date Scraped"]);
  const TIMEZONES = {
    "America/New_York": "ET",
    "America/Los_Angeles": "PT",
  };
  const DEFAULT_TIMEZONE = "America/New_York";
  const DEFAULT_OUTREACH_CC = "nguyen.jenie@gmail.com";
  const FILTER_COOKIE_NAME = "apartment-filters";
  const FILTER_COOKIE_MAX_AGE = 60 * 60 * 24 * 365;
  const LAST_OPENED_STORAGE_KEY = "apartments.lastOpenedId";
  const WIDE_DETAILS = new Set([
    "Building amenities", "Possible repost", "Scam warning signs", "Missing info", "Notes",
  ]);

  function readLastOpenedId() {
    try {
      const value = window.sessionStorage.getItem(LAST_OPENED_STORAGE_KEY);
      return value || null;
    } catch (_error) {
      return null;
    }
  }

  function writeLastOpenedId(postingId) {
    try {
      if (postingId) window.sessionStorage.setItem(LAST_OPENED_STORAGE_KEY, postingId);
      else window.sessionStorage.removeItem(LAST_OPENED_STORAGE_KEY);
    } catch (_error) {
      // Ignore storage errors in restricted browsing modes.
    }
  }

  const state = {
    listings: [],
    visibleListings: [],
    activeId: null,
    inspectorId: null,
    lastOpenedId: readLastOpenedId(),
    inspectorTab: "details",
    inspectorReplyTo: null,
    inspectorSending: false,
    inspectorEmails: [],
    inspectorRequest: 0,
    loaded: false,
    loading: false,
    saving: false,
    lastModified: null,
    timezone: DEFAULT_TIMEZONE,
    emailConfig: null,
    outreachSent: new Set(),
    outreachCounts: new Map(),
    outreachRequest: 0,
    outreachEmails: [],
    outreachId: null,
    quickSendId: null,
    quickSendReplyTo: null,
    quickSendSending: false,
    authenticated: false,
    savedFilters: null,
    mobileFiltersOpen: false,
    lastToastUndo: null,
  };

  const elements = {
    body: document.getElementById("listings-body"),
    rowTemplate: document.getElementById("listing-row-template"),
    cardsShell: document.getElementById("cards-shell"),
    cardTemplate: document.getElementById("listing-card-template"),
    tableShell: document.getElementById("table-shell"),
    tableFooter: document.getElementById("table-footer"),
    emptyState: document.getElementById("empty-state"),
    loadingMessage: document.getElementById("loading-message"),
    errorMessage: document.getElementById("error-message"),
    errorDetail: document.getElementById("error-detail"),
    resultCount: document.getElementById("result-count"),
    databaseUpdated: document.getElementById("database-updated"),
    desktopStatusTabs: document.getElementById("desktop-status-tabs"),
    tzButtons: [...document.querySelectorAll("[data-tz-option]")],
    filterPanel: document.getElementById("filter-panel"),
    filterForm: document.getElementById("filter-form"),
    search: document.getElementById("search-filter"),
    statusFilter: document.getElementById("status-filter"),
    statusFilterSummary: document.getElementById("status-filter-summary"),
    sourceFilter: document.getElementById("source-filter"),
    sourceFilterSummary: document.getElementById("source-filter-summary"),
    tierFilter: document.getElementById("tier-filter"),
    neighborhoodFilter: document.getElementById("neighborhood-filter"),
    neighborhoodFilterSummary: document.getElementById("neighborhood-filter-summary"),
    neighborhoodOptionsList: document.getElementById("neighborhood-options-list"),
    neighborhoodSearch: document.getElementById("neighborhood-search"),
    rentFilter: document.getElementById("rent-filter"),
    rentFilterSummary: document.getElementById("rent-filter-summary"),
    rentClearButton: document.getElementById("rent-clear-button"),
    rentDoneButton: document.getElementById("rent-done-button"),
    baseMin: document.getElementById("base-min-filter"),
    baseMax: document.getElementById("base-max-filter"),
    totalMin: document.getElementById("total-min-filter"),
    totalMax: document.getElementById("total-max-filter"),
    sort: document.getElementById("sort-select"),
    desktopChipStrip: document.getElementById("desktop-chip-strip"),
    mobileInterestedCount: document.getElementById("mobile-interested-count"),
    mobileHeaderMeta: document.getElementById("mobile-header-meta"),
    mobileTzButton: document.getElementById("mobile-tz-button"),
    mobileSearch: document.getElementById("mobile-search-filter"),
    mobileFiltersButton: document.getElementById("mobile-filters-button"),
    mobileFilterBadge: document.getElementById("mobile-filter-badge"),
    mobileChipStrip: document.getElementById("mobile-chip-strip"),
    mobileChipFade: document.getElementById("mobile-chip-fade"),
    mobileSheetBackdrop: document.getElementById("mobile-sheet-backdrop"),
    mobileFilterClose: document.getElementById("mobile-filter-close"),
    mobileClearNeighborhoods: document.getElementById("mobile-clear-neighborhoods"),
    mobileApplyFilters: document.getElementById("mobile-apply-filters"),
    refresh: document.getElementById("refresh-button"),
    reset: document.getElementById("reset-button"),
    emptyReset: document.getElementById("empty-reset-button"),
    retry: document.getElementById("retry-button"),
    // Desktop Inspector Drawer
    inspectorDrawer: document.getElementById("inspector-drawer"),
    inspectorTabDetails: document.getElementById("inspector-tab-details"),
    inspectorTabOutreach: document.getElementById("inspector-tab-outreach"),
    inspectorPrev: document.getElementById("inspector-prev"),
    inspectorNext: document.getElementById("inspector-next"),
    inspectorClose: document.getElementById("inspector-close"),
    inspectorDetailsPane: document.getElementById("inspector-details-pane"),
    inspectorOutreachPane: document.getElementById("inspector-outreach-pane"),
    inspectorKicker: document.getElementById("inspector-kicker"),
    inspectorPostingId: document.getElementById("inspector-posting-id"),
    inspectorTitle: document.getElementById("inspector-title"),
    inspectorMapsLink: document.getElementById("inspector-maps-link"),
    inspectorMapsLabel: document.getElementById("inspector-maps-label"),
    inspectorLocationFallback: document.getElementById("inspector-location-fallback"),
    inspectorPrice: document.getElementById("inspector-price"),
    inspectorPriceCaption: document.getElementById("inspector-price-caption"),
    inspectorDeposit: document.getElementById("inspector-deposit"),
    inspectorQuickGrid: document.getElementById("inspector-quick-grid"),
    inspectorDetails: document.getElementById("inspector-details"),
    inspectorThreadWrap: document.getElementById("inspector-thread-wrap"),
    inspectorThreadTitle: document.getElementById("inspector-thread-title"),
    inspectorSyncNote: document.getElementById("inspector-sync-note"),
    inspectorThread: document.getElementById("inspector-thread"),
    inspectorComposeForm: document.getElementById("inspector-compose-form"),
    inspectorComposeNote: document.getElementById("inspector-compose-note"),
    inspectorSendTo: document.getElementById("inspector-send-to"),
    inspectorSendCc: document.getElementById("inspector-send-cc"),
    inspectorSendSubject: document.getElementById("inspector-send-subject"),
    inspectorSendBody: document.getElementById("inspector-send-body"),
    inspectorSendSubmit: document.getElementById("inspector-send-submit"),
    inspectorStatus: document.getElementById("inspector-status"),
    inspectorOutreachBtn: document.getElementById("inspector-outreach-btn"),
    inspectorExtLink: document.getElementById("inspector-ext-link"),
    // Mobile Details Dialog
    dialog: document.getElementById("listing-dialog"),
    dialogClose: document.getElementById("dialog-close"),
    dialogKicker: document.getElementById("dialog-kicker"),
    dialogTitle: document.getElementById("dialog-title"),
    dialogMapsLink: document.getElementById("dialog-maps-link"),
    dialogMapsLabel: document.getElementById("dialog-maps-label"),
    dialogLocation: document.getElementById("dialog-location"),
    dialogBadge: document.getElementById("dialog-badge"),
    dialogPrice: document.getElementById("dialog-price"),
    dialogPriceCaption: document.getElementById("dialog-price-caption"),
    dialogStatus: document.getElementById("dialog-status"),
    dialogMobileStatus: document.getElementById("dialog-mobile-status"),
    dialogOutreachButton: document.getElementById("dialog-outreach-button"),
    dialogDetails: document.getElementById("dialog-details"),
    dialogLink: document.getElementById("dialog-link"),
    dialogLinkLabel: document.getElementById("dialog-link-label"),
    // Quick Send & Outreach Dialogs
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
    toastUndo: document.getElementById("toast-undo"),
    loginView: document.getElementById("login-view"),
    loginForm: document.getElementById("login-form"),
    loginUsername: document.getElementById("login-username"),
    loginPassword: document.getElementById("login-password"),
    loginError: document.getElementById("login-error"),
    loginSubmit: document.getElementById("login-submit"),
    logoutButton: document.getElementById("logout-button"),
  };

  let toastTimer;

  function listingAddressWithUnit(listing) {
    const address = text(listing.raw.Address);
    if (!address || isMissing(address)) return "";
    const unit = text(listing.raw["Unit number"]);
    return unit && !isMissing(unit) ? `${address} — Unit ${unit}` : address;
  }

  function defaultOutreachSubject(listing) {
    const where = listingAddressWithUnit(listing) || listing.title;
    return where ? `Apartment inquiry — ${where}` : "Apartment inquiry";
  }

  function normalizeLeaseTerms(value) {
    if (isMissing(value)) return "12-month";
    return text(value)
      .replace(/\s*(?:lease|terms?|minimum|agreement)\s*$/i, "")
      .replace(/\s+/g, " ")
      .trim() || "12-month";
  }

  function defaultOutreachBody(listing) {
    const address = listingAddressWithUnit(listing) || "[Address]";
    const lease = normalizeLeaseTerms(listing.raw["Lease terms"]);
    return [
      "Hello,",
      "",
      `I’m interested in renting ${address}. I’m looking for a ${lease} lease starting around [Date] for me and my partner, Jenie, as well as her pet Chihuahua, Mocha.`,
      "",
      "For context, I work full-time as a Software Engineer at Block and Jenie works full-time as a Business Analyst at Procentrix. We have good credit scores (766 and 848 respectively) and meet the 3x monthly income requirement. Happy to provide more details on our qualifications if desired.",
      "",
      "I’d love to schedule a tour. I’m available to view the unit on [Day/Time] or [Day/Time]. You can also reach me directly at (240) 515-5092.",
      "",
      "Best,",
      "Jash Lal",
    ].join("\n");
  }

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
      // Ignore unavailable storage.
    }
    return DEFAULT_TIMEZONE;
  }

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

  function formatShortTimestamp(value) {
    const raw = text(value);
    const epoch = parseTimestamp(raw);
    if (epoch === null) return null;
    const options = { month: "short", day: "numeric", timeZone: state.timezone };
    if (!/^\d{4}-\d{2}-\d{2}T/.test(raw)) {
      return new Intl.DateTimeFormat("en-US", options).format(epoch);
    }
    return new Intl.DateTimeFormat("en-US", {
      ...options, hour: "numeric", minute: "2-digit",
    }).format(epoch);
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
    const dateAdded = parseTimestamp(raw["Date added"]);
    const dateUpdated = parseTimestamp(raw["Date updated"]) ?? dateAdded;
    return {
      raw,
      id: postingId || `row-${index + 1}`,
      selectable: Boolean(postingId),
      title: text(raw.Title) || "Untitled listing",
      neighborhood: text(raw.Neighborhood),
      baseRent: numericValue(raw["Base rent"]),
      totalRent: numericValue(raw["Total monthly rent"]),
      sqft: numericValue(raw["Sq ft"]),
      dateAdded,
      datePosted: parseTimestamp(raw["Date posted"]),
      dateUpdated,
      availability: null,
      source: normalizeSource(raw.Source),
      isNew: !text(raw["Seen at"]) && savedStatus === "pending",
      hasContactEmail: !isMissing(raw["Contact email"]),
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
    const neighborhoodCounts = new Map();
    state.listings.forEach((listing) => {
      const hood = display(listing.raw.Neighborhood);
      neighborhoodCounts.set(hood, (neighborhoodCounts.get(hood) || 0) + 1);
    });
    const neighborhoods = [...neighborhoodCounts.keys()];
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
      elements.neighborhoodOptionsList,
      "neighborhood-filter",
      neighborhoods,
      "All neighborhoods",
      neighborhoodCounts,
    );
    applySavedDynamicFilters();
    updateNeighborhoodFilter();
    filterNeighborhoodOptions(elements.neighborhoodSearch ? elements.neighborhoodSearch.value : "");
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

  function replaceCheckboxOptions(container, name, values, allLabel, counts = null) {
    const previous = [...container.querySelectorAll(`input[name="${name}"]:checked`)]
      .map((input) => input.value)
      .filter((value) => value !== "all");
    container.replaceChildren();

    const makeOption = (value, label, isDefault = false) => {
      const wrapper = document.createElement("label");
      if (isDefault) wrapper.className = "filter-all-option";
      const input = document.createElement("input");
      input.type = "checkbox";
      input.name = name;
      input.value = value;
      input.defaultChecked = isDefault;
      input.checked = isDefault;
      const labelText = document.createElement("span");
      labelText.className = "neighborhood-option-text";
      labelText.textContent = label;
      wrapper.append(input, labelText);
      if (!isDefault && counts && counts.has(value)) {
        const countBadge = document.createElement("span");
        countBadge.className = "neighborhood-option-count";
        countBadge.textContent = String(counts.get(value));
        wrapper.append(countBadge);
      }
      return wrapper;
    };

    container.append(makeOption("all", allLabel, true));
    values.forEach((value) => container.append(makeOption(value, value)));
    setCheckboxFilter(container, name, previous);
  }

  function filterNeighborhoodOptions(rawQuery) {
    if (!elements.neighborhoodOptionsList) return;
    const query = text(rawQuery).toLowerCase();
    elements.neighborhoodOptionsList.querySelectorAll("label").forEach((label) => {
      const input = label.querySelector("input");
      if (!input) return;
      if (input.value === "all") {
        label.hidden = Boolean(query);
        return;
      }
      label.hidden = Boolean(query) && !input.value.toLowerCase().includes(query);
    });
  }

  function inputNumber(input) {
    if (!input || input.value === "") return null;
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
    const hasSelection = !all.checked && chosen.length > 0;
    container.classList.toggle("has-selection", hasSelection);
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

  function activeStatusPreset() {
    const chosen = selectedStatuses();
    if (chosen.size === 0) return "all";
    if (chosen.size === 2 && chosen.has("pending") && chosen.has("interested")) return "active";
    if (chosen.size === 1) {
      const only = [...chosen][0];
      if (STATUS_PRESETS.some((preset) => preset.key === only)) return only;
    }
    return null;
  }

  function applyStatusPreset(presetKey) {
    const preset = STATUS_PRESETS.find((p) => p.key === presetKey);
    if (!preset) return;
    setCheckboxFilter(elements.statusFilter, "status-filter", preset.statuses);
    updateStatusFilter();
  }

  function updateStatusFilter(changedInput = null) {
    syncCheckboxFilter(
      elements.statusFilter, "status-filter", elements.statusFilterSummary,
      "All statuses", "statuses", statusLabel, changedInput,
    );
    if (activeStatusPreset() === "active") {
      elements.statusFilterSummary.textContent = "To review";
    }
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
      "Neighborhoods", "neighborhoods", (value) => value, changedInput,
    );
  }

  function updateRentSummary() {
    if (!elements.rentFilter || !elements.rentFilterSummary) return;
    const baseMin = inputNumber(elements.baseMin);
    const baseMax = inputNumber(elements.baseMax);
    const totalMin = inputNumber(elements.totalMin);
    const totalMax = inputNumber(elements.totalMax);
    const hasTotal = totalMin !== null || totalMax !== null;
    const hasBase = baseMin !== null || baseMax !== null;
    const hasAny = hasTotal || hasBase;
    elements.rentFilter.classList.toggle("has-selection", hasAny);
    if (!hasAny) {
      elements.rentFilterSummary.textContent = "Rent";
    } else if (hasTotal && !hasBase) {
      elements.rentFilterSummary.textContent = (
        `${totalMin !== null ? formatMoney(totalMin) : "$0"}–${totalMax !== null ? formatMoney(totalMax) : "Any"}`
      );
    } else if (hasBase && !hasTotal) {
      elements.rentFilterSummary.textContent = (
        `Base ${baseMin !== null ? formatMoney(baseMin) : "$0"}–${baseMax !== null ? formatMoney(baseMax) : "Any"}`
      );
    } else {
      elements.rentFilterSummary.textContent = "Rent (active)";
    }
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
      const aValue = key === "totalRent" ? (a.totalRent ?? a.baseRent) : a[key];
      const bValue = key === "totalRent" ? (b.totalRent ?? b.baseRent) : b[key];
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

  function formatAvailabilityBadge(rawValue) {
    if (isMissing(rawValue)) return "";
    const cleaned = text(rawValue);
    if (/^(now|available now|today|immediate|immediately|asap)$/i.test(cleaned)) {
      return "Avail Now";
    }
    return /^avail/i.test(cleaned) ? cleaned : `Avail ${cleaned}`;
  }

  function safeExternalUrl(value) {
    try {
      const url = new URL(text(value));
      return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
    } catch (_error) {
      return null;
    }
  }

  function googleMapsUrl(address) {
    if (isMissing(address)) return null;
    const cleaned = text(address);
    const query = /san francisco|,\s*ca\b/i.test(cleaned)
      ? cleaned
      : `${cleaned}, San Francisco, CA`;
    return `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(query)}`;
  }

  function configureStatusSelect(select, listing) {
    const canEdit = listing.selectable && !state.saving;
    select.value = listing.draftStatus;
    styleStatus(select, listing.draftStatus, "status-select");
    select.disabled = !canEdit;

    const wrapper = select.closest(".status-select-wrapper");
    if (wrapper) {
      wrapper.title = !listing.selectable
        ? "This listing has no posting ID, so its status can't be saved."
        : state.saving ? "Saving status…" : "Choose a status";
    }
    select.setAttribute(
      "aria-label",
      listing.selectable ? `Status for ${listing.title}` : `Status for ${listing.title} is locked.`,
    );
  }

  function threadButtonLabel(postingId) {
    const count = state.outreachCounts.get(postingId) || 1;
    return `✓ Thread (${count})`;
  }

  function createOutreachActionButton(listing) {
    const sent = state.outreachSent.has(listing.id);
    if (sent) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "thread-pill-button";
      btn.dataset.action = "view-outreach";
      btn.textContent = threadButtonLabel(listing.id);
      btn.setAttribute("aria-label", `View outreach thread for ${listing.title}`);
      return btn;
    }
    const btn = document.createElement("button");
    btn.type = "button";
    btn.dataset.action = "quick-send";
    if (listing.hasContactEmail) {
      btn.className = "button quick-send-button";
      btn.textContent = "Send";
      btn.title = emailEnabled()
        ? "Quick send an outreach email to this listing's contact."
        : emailDisabledReason();
    } else {
      btn.className = "button quick-send-button is-add-email";
      btn.textContent = "+ Email";
      btn.title = emailEnabled()
        ? "No reply email scraped yet — click to paste one and send."
        : emailDisabledReason();
    }
    btn.setAttribute("aria-label", `Outreach for ${listing.title}`);
    if (!emailEnabled()) btn.disabled = true;
    return btn;
  }

  function buildSubmetaFragment(listing) {
    const frag = document.createDocumentFragment();
    const parts = [];
    if (!isMissing(listing.raw.Address)) {
      parts.push({ text: text(listing.raw.Address), isAvail: false });
    }
    const avail = formatAvailabilityBadge(listing.raw["Availability date"]);
    if (avail) {
      parts.push({ text: avail, isAvail: true });
    }
    const updatedStr = formatShortTimestamp(listing.raw["Date updated"] || listing.raw["Date added"]);
    if (updatedStr) {
      parts.push({ text: `Updated ${updatedStr}`, isAvail: false });
    }
    if (!parts.length) {
      frag.append(document.createTextNode("Tap for full listing details"));
      return frag;
    }
    parts.forEach((part, index) => {
      if (index > 0) frag.append(document.createTextNode(" · "));
      if (part.isAvail) {
        const strong = document.createElement("span");
        strong.className = "row-submeta-avail";
        strong.textContent = part.text;
        frag.append(strong);
      } else {
        frag.append(document.createTextNode(part.text));
      }
    });
    return frag;
  }

  function createRow(listing) {
    const fragment = elements.rowTemplate.content.cloneNode(true);
    const row = fragment.querySelector("tr");
    row.dataset.id = listing.id;
    const isLastOpened = state.lastOpenedId === listing.id;
    row.classList.toggle("is-interested", listing.savedStatus === "interested");
    row.classList.toggle("is-last-opened", isLastOpened);
    row.classList.toggle("is-selected", state.inspectorId === listing.id);
    row.classList.toggle("has-pending", listing.draftStatus !== listing.savedStatus);

    configureStatusSelect(fragment.querySelector('[data-action="status"]'), listing);

    const lastOpenedBadge = fragment.querySelector('[data-cell="last-opened-badge"]');
    if (lastOpenedBadge) lastOpenedBadge.hidden = !isLastOpened;

    const newBadge = fragment.querySelector('[data-cell="new-badge"]');
    newBadge.hidden = !listing.isNew;

    const titleButton = fragment.querySelector('[data-action="details"]');
    titleButton.textContent = listing.title;
    titleButton.title = listing.title;
    titleButton.setAttribute("aria-label", `Inspect ${listing.title}`);

    const sourceBadge = fragment.querySelector('[data-cell="source-badge"]');
    sourceBadge.textContent = listing.source === "zillow" ? "Zillow" : "CL";
    sourceBadge.className = `card-source-badge row-source-badge is-${listing.source}`;

    const submetaEl = fragment.querySelector('[data-cell="submeta"]');
    submetaEl.replaceChildren(buildSubmetaFragment(listing));

    fragment.querySelector('[data-cell="neighborhood"]').textContent = display(listing.neighborhood);
    const tierEl = fragment.querySelector('[data-cell="tier"]');
    const tierText = display(listing.raw.Tier);
    tierEl.textContent = tierText;
    tierEl.classList.toggle("is-ranked", /^Tier\s+\d+$/i.test(tierText));

    fragment.querySelector('[data-cell="layout"]').textContent = formatLayout(listing.raw);
    fragment.querySelector('[data-cell="sqft"]').textContent = listing.sqft === null
      ? "—" : `${numberFormatter.format(listing.sqft)} ft²`;

    const laundry = fragment.querySelector('[data-cell="laundry"]');
    laundry.textContent = laundryText(listing.raw["Laundry (in-unit / on-site / none)"]);
    laundry.title = display(listing.raw["Laundry (in-unit / on-site / none)"]);

    const totalOrBase = listing.totalRent !== null ? listing.totalRent : listing.baseRent;
    const rentEl = fragment.querySelector('[data-cell="rent"]');
    if (totalOrBase === null) {
      rentEl.textContent = "—";
    } else {
      rentEl.textContent = formatMoney(totalOrBase);
      const perMo = document.createElement("span");
      perMo.textContent = "/mo";
      rentEl.append(perMo);
    }
    const baseEl = fragment.querySelector('[data-cell="base-rent"]');
    baseEl.textContent = (
      listing.totalRent !== null && listing.baseRent !== null && listing.totalRent !== listing.baseRent
    ) ? `Base ${formatMoney(listing.baseRent)}` : "";

    const outreachCell = fragment.querySelector('[data-cell="outreach-action"]');
    outreachCell.replaceChildren(createOutreachActionButton(listing));

    const link = fragment.querySelector('[data-cell="link"]');
    const url = safeExternalUrl(listing.raw["Direct URL"]);
    const linkLabel = `Open on ${sourceLabel(listing.source)}`;
    fragment.querySelector('[data-cell="link-label"]').textContent = linkLabel;
    if (url) {
      link.href = url;
      link.title = linkLabel;
      link.setAttribute("aria-label", `${linkLabel}: ${listing.title}`);
    } else {
      link.hidden = true;
    }

    return fragment;
  }

  function createCard(listing) {
    const fragment = elements.cardTemplate.content.cloneNode(true);
    const card = fragment.querySelector(".listing-card");
    const isLastOpened = state.lastOpenedId === listing.id;
    card.dataset.id = listing.id;
    card.classList.toggle("is-interested", listing.savedStatus === "interested");
    card.classList.toggle("is-last-opened", isLastOpened);
    card.classList.toggle("has-pending", listing.draftStatus !== listing.savedStatus);

    const totalOrBase = listing.totalRent !== null ? listing.totalRent : listing.baseRent;
    const rentEl = fragment.querySelector('[data-cell="rent"]');
    if (totalOrBase === null) {
      rentEl.textContent = "Price N/A";
    } else {
      rentEl.textContent = formatMoney(totalOrBase);
      const perMo = document.createElement("span");
      perMo.textContent = "/mo";
      rentEl.append(perMo);
    }

    const baseNote = fragment.querySelector('[data-cell="base-note"]');
    baseNote.textContent = (
      listing.totalRent !== null && listing.baseRent !== null && listing.totalRent !== listing.baseRent
    ) ? `(base ${formatMoney(listing.baseRent)})` : "";

    fragment.querySelector('[data-cell="neighborhood"]').textContent = display(listing.neighborhood);
    const tierEl = fragment.querySelector('[data-cell="tier"]');
    const tierText = display(listing.raw.Tier);
    tierEl.textContent = tierText;
    tierEl.classList.toggle("is-ranked", /^Tier\s+\d+$/i.test(tierText));

    const lastOpenedBadge = fragment.querySelector('[data-cell="last-opened-badge"]');
    if (lastOpenedBadge) lastOpenedBadge.hidden = !isLastOpened;
    fragment.querySelector('[data-cell="new-badge"]').hidden = !listing.isNew;

    const sourceBadge = fragment.querySelector('[data-cell="source-badge"]');
    sourceBadge.textContent = listing.source === "zillow" ? "Zillow" : "CL";
    sourceBadge.className = `card-source-badge is-${listing.source}`;

    const detailTrigger = fragment.querySelector('[data-action="details"]');
    detailTrigger.setAttribute("aria-label", `View details for ${listing.title}`);
    fragment.querySelector('[data-cell="title"]').textContent = listing.title;
    fragment.querySelector('[data-cell="submeta"]').replaceChildren(buildSubmetaFragment(listing));

    // Spec pills (Availability is already in the subtitle, so no duplicate Avail pill)
    const specsContainer = fragment.querySelector('[data-cell="specs"]');
    const addSpec = (label, isLayout = false) => {
      if (!label || label === "—") return;
      const pill = document.createElement("span");
      pill.className = isLayout ? "card-spec-pill is-layout" : "card-spec-pill";
      pill.textContent = label;
      specsContainer.append(pill);
    };
    addSpec(formatLayout(listing.raw), true);
    if (listing.sqft !== null) addSpec(`${numberFormatter.format(listing.sqft)} ft²`);
    const laundry = laundryText(listing.raw["Laundry (in-unit / on-site / none)"]);
    if (laundry !== "—") {
      addSpec(/laundry/i.test(laundry) ? laundry : `${laundry} laundry`);
    }

    configureStatusSelect(fragment.querySelector('[data-action="status"]'), listing);

    const outreachSlot = fragment.querySelector('[data-cell="outreach-action"]');
    outreachSlot.replaceChildren(createOutreachActionButton(listing));

    const link = fragment.querySelector('[data-cell="link"]');
    const url = safeExternalUrl(listing.raw["Direct URL"]);
    const linkLabel = `Open on ${sourceLabel(listing.source)}`;
    if (url) {
      link.href = url;
      link.title = linkLabel;
      link.setAttribute("aria-label", `${linkLabel}: ${listing.title}`);
    } else {
      link.hidden = true;
    }

    return fragment;
  }

  function isMobileViewport() {
    return Boolean(window.matchMedia && window.matchMedia("(max-width: 768px)").matches);
  }

  function setSingleCheckboxValue(container, name, targetValue, checked) {
    const input = [...container.querySelectorAll(`input[name="${name}"]`)]
      .find((el) => el.value === targetValue);
    if (!input) return null;
    input.checked = checked;
    return input;
  }

  function activeFilterCategoryCount() {
    const filters = currentFilters();
    let count = 0;
    if (filters.sources.size) count += 1;
    if (filters.neighborhoods.size) count += 1;
    if (filters.tier !== "all") count += 1;
    if (filters.baseMin !== null || filters.baseMax !== null) count += 1;
    if (filters.totalMin !== null || filters.totalMax !== null) count += 1;
    return count;
  }

  function renderDesktopStatusTabs() {
    if (!elements.desktopStatusTabs) return;
    const currentPreset = activeStatusPreset();
    const frag = document.createDocumentFragment();
    const countForPreset = (preset) => {
      if (!preset.statuses.length) return state.listings.length;
      const set = new Set(preset.statuses);
      return state.listings.filter((l) => set.has(l.savedStatus)).length;
    };

    STATUS_PRESETS.forEach((preset) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = currentPreset === preset.key ? "status-tab-btn is-active" : "status-tab-btn";
      const labelSpan = document.createElement("span");
      labelSpan.textContent = preset.label;
      const countSpan = document.createElement("span");
      countSpan.className = "status-tab-count";
      countSpan.textContent = String(countForPreset(preset));
      btn.append(labelSpan, countSpan);
      btn.addEventListener("click", () => {
        applyStatusPreset(preset.key);
        saveFilters();
        renderListings();
      });
      frag.append(btn);
    });
    elements.desktopStatusTabs.replaceChildren(frag);
  }

  function renderDesktopChips() {
    if (!elements.desktopChipStrip) return;
    const filters = currentFilters();
    const frag = document.createDocumentFragment();
    const addChip = (label, onRemove) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "filter-chip";
      const textSpan = document.createElement("span");
      textSpan.textContent = label;
      const closeSpan = document.createElement("span");
      closeSpan.textContent = "✕";
      closeSpan.setAttribute("aria-hidden", "true");
      btn.setAttribute("aria-label", `Remove ${label} filter`);
      btn.append(textSpan, closeSpan);
      btn.addEventListener("click", () => {
        onRemove();
        saveFilters();
        renderListings();
      });
      frag.append(btn);
    };

    filters.neighborhoods.forEach((hood) => {
      addChip(hood, () => {
        const input = setSingleCheckboxValue(
          elements.neighborhoodFilter, "neighborhood-filter", hood, false,
        );
        updateNeighborhoodFilter(input);
      });
    });
    if (filters.tier !== "all") {
      addChip(filters.tier, () => { elements.tierFilter.value = "all"; });
    }
    filters.sources.forEach((src) => {
      addChip(sourceLabel(src), () => {
        const input = setSingleCheckboxValue(elements.sourceFilter, "source-filter", src, false);
        updateSourceFilter(input);
      });
    });
    const hasRent = (
      filters.baseMin !== null || filters.baseMax !== null
      || filters.totalMin !== null || filters.totalMax !== null
    );
    if (hasRent) {
      addChip("Rent filter", () => {
        elements.baseMin.value = "";
        elements.baseMax.value = "";
        elements.totalMin.value = "";
        elements.totalMax.value = "";
        updateRentSummary();
      });
    }

    const hasNonDefault = (
      frag.childNodes.length > 0
      || Boolean(filters.query)
      || activeStatusPreset() !== "active"
    );
    if (frag.childNodes.length > 0 || (hasNonDefault && Boolean(filters.query))) {
      const clearBtn = document.createElement("button");
      clearBtn.type = "button";
      clearBtn.className = "filter-chip-clear";
      clearBtn.textContent = "Clear all";
      clearBtn.addEventListener("click", resetFilters);
      frag.append(clearBtn);
    }

    elements.desktopChipStrip.replaceChildren(frag);
    elements.desktopChipStrip.hidden = elements.desktopChipStrip.childNodes.length === 0;
  }

  function updateMobileChipFade() {
    const strip = elements.mobileChipStrip;
    const fade = elements.mobileChipFade;
    if (!strip || !fade) return;
    const hasMoreRight = strip.scrollLeft + strip.clientWidth < strip.scrollWidth - 4;
    fade.hidden = !hasMoreRight;
  }

  function renderMobileChrome() {
    if (!elements.mobileChipStrip) return;
    if (elements.mobileSearch && document.activeElement !== elements.mobileSearch) {
      elements.mobileSearch.value = elements.search.value;
    }
    if (elements.mobileTzButton) {
      elements.mobileTzButton.textContent = TIMEZONES[state.timezone] || "ET";
    }

    const interestedCount = state.listings.filter((l) => l.savedStatus === "interested").length;
    if (elements.mobileInterestedCount) {
      elements.mobileInterestedCount.textContent = `${interestedCount} interested`;
    }

    const count = state.visibleListings.length;
    const total = state.listings.length;
    if (elements.mobileHeaderMeta) {
      if (!state.loaded) {
        elements.mobileHeaderMeta.textContent = elements.errorMessage.hidden
          ? "Loading listings…" : "Listings unavailable";
      } else {
        elements.mobileHeaderMeta.textContent = (
          `Showing ${count} of ${total} listing${total === 1 ? "" : "s"} · ${TIMEZONES[state.timezone]}`
        );
      }
    }

    const filterCount = activeFilterCategoryCount();
    if (elements.mobileFilterBadge) {
      elements.mobileFilterBadge.textContent = String(filterCount);
      elements.mobileFilterBadge.hidden = filterCount === 0;
    }
    if (elements.mobileApplyFilters) {
      elements.mobileApplyFilters.textContent = (
        `Show ${count} apartment${count === 1 ? "" : "s"}`
      );
    }

    const filters = currentFilters();
    if (elements.mobileClearNeighborhoods) {
      elements.mobileClearNeighborhoods.textContent = filters.neighborhoods.size
        ? `Clear (${filters.neighborhoods.size})`
        : "All selected";
    }

    const strip = elements.mobileChipStrip;
    const frag = document.createDocumentFragment();
    const currentPreset = activeStatusPreset();

    STATUS_PRESETS.forEach((preset) => {
      const isOn = currentPreset === preset.key;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = isOn ? "mobile-chip is-status-on" : "mobile-chip";
      btn.textContent = `${isOn ? "✓ " : ""}${preset.label}`;
      btn.setAttribute("aria-pressed", String(isOn));
      btn.addEventListener("click", () => {
        applyStatusPreset(preset.key);
        saveFilters();
        renderListings();
      });
      frag.append(btn);
    });

    const makeActiveChip = (label, ariaLabel, onRemove) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "mobile-chip is-active-pill";
      const labelSpan = document.createElement("span");
      labelSpan.textContent = label;
      const closeSpan = document.createElement("span");
      closeSpan.textContent = "✕";
      closeSpan.setAttribute("aria-hidden", "true");
      btn.setAttribute("aria-label", ariaLabel);
      btn.append(labelSpan, closeSpan);
      btn.addEventListener("click", () => {
        onRemove();
        saveFilters();
        renderListings();
      });
      return btn;
    };

    if (filters.neighborhoods.size > 0 && filters.neighborhoods.size <= 2) {
      filters.neighborhoods.forEach((hood) => {
        frag.append(makeActiveChip(hood, `Remove ${hood} filter`, () => {
          const input = setSingleCheckboxValue(
            elements.neighborhoodFilter, "neighborhood-filter", hood, false,
          );
          updateNeighborhoodFilter(input);
        }));
      });
    } else if (filters.neighborhoods.size > 2) {
      const split = document.createElement("div");
      split.className = "mobile-chip-split";
      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "split-edit";
      editBtn.textContent = `${filters.neighborhoods.size} neighborhoods`;
      editBtn.addEventListener("click", () => openMobileFilters(true));
      const clearBtn = document.createElement("button");
      clearBtn.type = "button";
      clearBtn.className = "split-clear";
      clearBtn.textContent = "✕";
      clearBtn.setAttribute("aria-label", "Clear neighborhood filters");
      clearBtn.addEventListener("click", () => {
        const allInput = setSingleCheckboxValue(
          elements.neighborhoodFilter, "neighborhood-filter", "all", true,
        );
        updateNeighborhoodFilter(allInput);
        saveFilters();
        renderListings();
      });
      split.append(editBtn, clearBtn);
      frag.append(split);
    }

    if (filters.tier !== "all") {
      frag.append(makeActiveChip(filters.tier, `Remove ${filters.tier} filter`, () => {
        elements.tierFilter.value = "all";
      }));
    }

    filters.sources.forEach((src) => {
      const label = sourceLabel(src);
      frag.append(makeActiveChip(label, `Remove ${label} filter`, () => {
        const input = setSingleCheckboxValue(elements.sourceFilter, "source-filter", src, false);
        updateSourceFilter(input);
      }));
    });

    const hasRent = (
      filters.baseMin !== null || filters.baseMax !== null
      || filters.totalMin !== null || filters.totalMax !== null
    );
    if (hasRent) {
      frag.append(makeActiveChip("Rent range", "Clear rent filters", () => {
        elements.baseMin.value = "";
        elements.baseMax.value = "";
        elements.totalMin.value = "";
        elements.totalMax.value = "";
        updateRentSummary();
      }));
    }

    if (filterCount > 0 || filters.query || currentPreset !== "active") {
      const clearAll = document.createElement("button");
      clearAll.type = "button";
      clearAll.className = "mobile-chip-clear";
      clearAll.textContent = "Clear all";
      clearAll.addEventListener("click", resetFilters);
      frag.append(clearAll);
    }

    strip.replaceChildren(frag);
    if (typeof window.requestAnimationFrame === "function") {
      window.requestAnimationFrame(updateMobileChipFade);
    } else {
      updateMobileChipFade();
    }
  }

  function openMobileFilters(focusNeighborhoods = false) {
    if (!elements.filterPanel) return;
    state.mobileFiltersOpen = true;
    elements.statusFilter.open = true;
    elements.sourceFilter.open = true;
    elements.neighborhoodFilter.open = true;
    if (elements.rentFilter) elements.rentFilter.open = true;
    elements.filterPanel.classList.add("is-mobile-open");
    if (elements.mobileSheetBackdrop) elements.mobileSheetBackdrop.hidden = false;
    if (elements.mobileFiltersButton) {
      elements.mobileFiltersButton.setAttribute("aria-expanded", "true");
    }
    document.body.classList.add("mobile-sheet-open");
    if (focusNeighborhoods && elements.neighborhoodSearch) {
      elements.neighborhoodSearch.focus();
    }
  }

  function closeMobileFilters() {
    if (!elements.filterPanel || !state.mobileFiltersOpen) return;
    state.mobileFiltersOpen = false;
    elements.filterPanel.classList.remove("is-mobile-open");
    if (elements.mobileSheetBackdrop) elements.mobileSheetBackdrop.hidden = true;
    if (elements.mobileFiltersButton) {
      elements.mobileFiltersButton.setAttribute("aria-expanded", "false");
    }
    document.body.classList.remove("mobile-sheet-open");
    if (!isMobileViewport()) {
      elements.statusFilter.open = false;
      elements.sourceFilter.open = false;
      elements.neighborhoodFilter.open = false;
      if (elements.rentFilter) elements.rentFilter.open = false;
    }
  }

  function renderListings() {
    renderDesktopStatusTabs();
    updateRentSummary();
    renderDesktopChips();
    if (!state.loaded) {
      renderMobileChrome();
      return;
    }
    state.visibleListings = sortListings(filteredListings());
    const rowFragment = document.createDocumentFragment();
    const cardFragment = document.createDocumentFragment();
    state.visibleListings.forEach((listing) => {
      rowFragment.append(createRow(listing));
      if (elements.cardTemplate) cardFragment.append(createCard(listing));
    });
    elements.body.replaceChildren(rowFragment);
    if (elements.cardsShell) elements.cardsShell.replaceChildren(cardFragment);

    const count = state.visibleListings.length;
    const total = state.listings.length;
    elements.resultCount.textContent = `${count} of ${total} listing${total === 1 ? "" : "s"}`;
    elements.tableShell.hidden = count === 0;
    if (elements.cardsShell) elements.cardsShell.hidden = count === 0;
    elements.emptyState.hidden = count !== 0;
    elements.tableFooter.hidden = count === 0;
    if (state.lastModified) {
      elements.databaseUpdated.textContent = formatTimestamp(state.lastModified) !== null
        ? `Last synced ${formatTimestamp(state.lastModified)}` : "";
    } else {
      elements.databaseUpdated.textContent = "";
    }
    renderMobileChrome();
    if (state.inspectorId) renderInspector();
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
    renderDesktopStatusTabs();
    const interestedCount = state.listings.filter((l) => l.savedStatus === "interested").length;
    if (elements.mobileInterestedCount) {
      elements.mobileInterestedCount.textContent = `${interestedCount} interested`;
    }
  }

  function renderAll() {
    renderListings();
    renderSelection();
    if (elements.dialog.open && state.activeId) renderDialog(state.activeId);
    if (state.inspectorId) renderInspector();
  }

  function updateDraft(postingId, status, { isUndo = false } = {}) {
    const listing = state.listings.find((item) => item.id === postingId);
    if (!listing || !listing.selectable) return;
    const normalized = normalizeStatus(status);
    if (!ALL_STATUSES.has(normalized)) return;
    if (listing.draftStatus === normalized) return;
    const previousStatus = listing.savedStatus;
    listing.draftStatus = normalized;
    listing.isNew = false;
    if (state.lastOpenedId === postingId && normalized !== "pending") {
      setLastOpened(null);
    }
    renderAll();
    saveStatusChanges({
      label: isUndo ? `Restored to ${statusLabel(normalized)}` : `Marked as ${statusLabel(normalized)}`,
      undoAction: isUndo ? null : () => updateDraft(postingId, previousStatus, { isUndo: true }),
    });
  }

  function resetFilters() {
    elements.filterForm.reset();
    if (elements.mobileSearch) elements.mobileSearch.value = "";
    filterNeighborhoodOptions("");
    applyStatusPreset("active");
    elements.sort.value = "dateUpdated:desc";
    const keepOpenInSheet = state.mobileFiltersOpen && isMobileViewport();
    elements.statusFilter.open = keepOpenInSheet;
    elements.sourceFilter.open = keepOpenInSheet;
    elements.neighborhoodFilter.open = keepOpenInSheet;
    if (elements.rentFilter) elements.rentFilter.open = keepOpenInSheet;
    updateSourceFilter();
    updateNeighborhoodFilter();
    updateRentSummary();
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

  function restoreFilters() {
    const saved = readCookie(FILTER_COOKIE_NAME);
    if (!saved || typeof saved !== "object") return;
    state.savedFilters = saved;

    if (typeof saved.query === "string") elements.search.value = saved.query;
    if (Array.isArray(saved.statuses)) {
      setCheckboxFilter(elements.statusFilter, "status-filter", saved.statuses);
    }
    setCheckboxFilter(elements.sourceFilter, "source-filter", saved.sources);
    ["baseMin", "baseMax", "totalMin", "totalMax"].forEach((key) => {
      if (typeof saved[key] === "string") {
        const input = {
          baseMin: elements.baseMin, baseMax: elements.baseMax,
          totalMin: elements.totalMin, totalMax: elements.totalMax,
        }[key];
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
      // Fall through to login view.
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
        if (elements.cardsShell) elements.cardsShell.hidden = true;
        elements.tableFooter.hidden = true;
        elements.emptyState.hidden = true;
        elements.errorDetail.textContent = error.message;
        elements.errorMessage.hidden = false;
        elements.resultCount.textContent = "Listings unavailable";
        renderMobileChrome();
      } else {
        showToast(error.message, true);
      }
    } finally {
      state.loading = false;
      elements.refresh.classList.remove("is-loading");
      elements.refresh.disabled = false;
    }
  }

  async function saveStatusChanges(feedback = null) {
    if (state.saving) return;
    state.saving = true;
    renderAll();
    let errorMessage = "";
    let didSave = false;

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
          didSave = true;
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

    if (errorMessage) {
      showToast(`Couldn’t save status change: ${errorMessage}`, true);
    } else if (didSave) {
      showToast(
        (feedback && feedback.label) || "Status updated",
        false,
        feedback ? feedback.undoAction : null,
      );
    }
  }

  function showToast(message, isError = false, undoAction = null) {
    window.clearTimeout(toastTimer);
    state.lastToastUndo = typeof undoAction === "function" ? undoAction : null;
    elements.toastMessage.textContent = message;
    elements.toast.classList.toggle("is-error", isError);
    if (elements.toastUndo) {
      elements.toastUndo.hidden = !state.lastToastUndo;
    }
    elements.toast.hidden = false;
    toastTimer = window.setTimeout(() => {
      elements.toast.hidden = true;
      state.lastToastUndo = null;
    }, isError ? 7000 : state.lastToastUndo ? 4800 : 3400);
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

  function sendDisabled() {
    return Boolean(state.emailConfig && state.emailConfig.sendDisabled);
  }

  function emailEnabled() {
    return Boolean(state.emailConfig && state.emailConfig.gmailConfigured)
      && !sendDisabled();
  }

  function emailDisabledReason() {
    return sendDisabled()
      ? "Email sending is disabled on this instance."
      : "Gmail outreach is not configured.";
  }

  async function loadOutreachStatus() {
    try {
      const payload = await requestJson("/api/emails/outreach");
      const ids = payload.postingIds || [];
      state.outreachSent = new Set(ids);
      const counts = payload.counts && typeof payload.counts === "object" ? payload.counts : {};
      state.outreachCounts = new Map(
        ids.map((id) => [id, Number(counts[id]) > 0 ? Number(counts[id]) : 1]),
      );
    } catch (error) {
      if (error instanceof UnauthorizedError) return;
      state.outreachSent = new Set();
      state.outreachCounts = new Map();
    }
    renderListings();
    if (elements.dialog.open && state.activeId) renderDialog(state.activeId);
  }

  function createEmailCard(email, onReply) {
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
      if (!emailEnabled()) {
        reply.disabled = true;
        reply.title = emailDisabledReason();
      }
      reply.addEventListener("click", () => onReply(email));
      card.append(reply);
    }
    return card;
  }

  function buildDetailItems(listing) {
    const knownFields = new Set(DETAIL_ORDER);
    const extraFields = Object.keys(listing.raw).filter((key) => (
      !knownFields.has(key) && !["Title", "Status", "Interested", "Direct URL", "Seen at"].includes(key)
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
      if (key === "New this run (Y/N)") {
        shown = listing.isNew ? "No" : "Yes";
      }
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
    return fragment;
  }

  function setLastOpened(postingId) {
    const nextId = postingId || null;
    if (state.lastOpenedId === nextId) return;
    state.lastOpenedId = nextId;
    writeLastOpenedId(nextId);

    [elements.body, elements.cardsShell].forEach((container) => {
      if (!container) return;
      container.querySelectorAll("[data-id]").forEach((node) => {
        const active = Boolean(nextId) && node.dataset.id === nextId;
        node.classList.toggle("is-last-opened", active);
        const badge = node.querySelector('[data-cell="last-opened-badge"]');
        if (badge) badge.hidden = !active;
      });
    });
  }

  function markListingSeen(postingId, { rerender = false } = {}) {
    const listing = state.listings.find((item) => item.id === postingId);
    if (!listing || !listing.selectable || text(listing.raw["Seen at"])) return;
    listing.isNew = false;
    listing.raw["Seen at"] = new Date().toISOString();

    // Immediately hide any visible "New" badge for this listing
    [elements.body, elements.cardsShell].forEach((container) => {
      if (!container) return;
      container.querySelectorAll("[data-id]").forEach((node) => {
        if (node.dataset.id !== postingId) return;
        const badge = node.querySelector('[data-cell="new-badge"]');
        if (badge) badge.hidden = true;
      });
    });

    if (rerender) renderListings();

    // Persist to MySQL in the background (no toast noise)
    fetch("/api/seen", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ postingId }),
      cache: "no-store",
    }).catch(() => {
      // Ignore transient network errors; next interaction retries.
    });
  }

  // -- Desktop Slide-Over Right Inspector Drawer ---------------------------

  function openInspector(postingId, tab = "details", replyEmail = null) {
    const listing = state.listings.find((item) => item.id === postingId);
    if (!listing) return;
    markListingSeen(postingId);
    const changedListing = state.inspectorId !== postingId;
    state.inspectorId = postingId;
    state.inspectorTab = tab;
    state.inspectorReplyTo = replyEmail ? replyEmail.id : null;
    if (changedListing) state.inspectorEmails = [];

    if (tab === "outreach") {
      if (replyEmail || !state.outreachSent.has(postingId)) {
        prefillInspectorCompose(listing, replyEmail);
      } else {
        loadInspectorEmails(postingId);
      }
    }
    renderListings();
  }

  function closeInspector() {
    if (!state.inspectorId) return;
    state.inspectorId = null;
    state.inspectorReplyTo = null;
    state.inspectorEmails = [];
    state.inspectorRequest += 1;
    if (elements.inspectorDrawer) elements.inspectorDrawer.hidden = true;
    renderListings();
  }

  function stepInspector(delta) {
    if (!state.visibleListings.length) return;
    const idx = state.visibleListings.findIndex((item) => item.id === state.inspectorId);
    const nextIdx = idx === -1
      ? 0
      : Math.max(0, Math.min(state.visibleListings.length - 1, idx + delta));
    openInspector(state.visibleListings[nextIdx].id, "details");
  }

  function prefillInspectorCompose(listing, replyEmail = null) {
    if (!elements.inspectorSendTo) return;
    if (replyEmail) {
      elements.inspectorComposeNote.textContent = `Replying to ${text(replyEmail.from)}.`;
      elements.inspectorSendTo.value = text(replyEmail.from);
      elements.inspectorSendSubject.value = "Re: " + text(replyEmail.subject)
        .replace(/^\s*(re|fw|fwd)\s*:\s*/i, "");
      elements.inspectorSendBody.value = "";
      elements.inspectorSendBody.placeholder = "Leave blank to send the default reply";
    } else {
      elements.inspectorComposeNote.textContent = listing.hasContactEmail
        ? "Confirm and send via Gmail. Sending marks this listing as In progress."
        : "No reply email was scraped — paste the landlord's address from the listing below.";
      elements.inspectorSendTo.value = text(listing.raw["Contact email"]);
      elements.inspectorSendSubject.value = defaultOutreachSubject(listing);
      elements.inspectorSendBody.value = defaultOutreachBody(listing);
      elements.inspectorSendBody.placeholder = "Leave blank to send the default outreach message";
    }
    elements.inspectorSendCc.value = DEFAULT_OUTREACH_CC;
    updateInspectorComposeUi();
  }

  function updateInspectorComposeUi() {
    if (!elements.inspectorComposeForm) return;
    const sending = state.inspectorSending;
    elements.inspectorComposeForm
      .querySelectorAll("input, textarea, button")
      .forEach((control) => {
        if (control === elements.inspectorSendSubmit) return;
        control.disabled = sending;
      });
    elements.inspectorSendSubmit.disabled = (
      sending || !emailEnabled() || !elements.inspectorSendTo.value.trim()
    );
    elements.inspectorSendSubmit.querySelector("span").textContent = sending
      ? "Sending…" : "Send email";
  }

  async function loadInspectorEmails(postingId) {
    const request = ++state.inspectorRequest;
    try {
      const payload = await requestJson(
        `/api/emails?postingId=${encodeURIComponent(postingId)}`,
      );
      if (request !== state.inspectorRequest || state.inspectorId !== postingId) return;
      state.inspectorEmails = payload.emails || [];
      if (state.outreachSent.has(postingId) && state.inspectorEmails.length > 0) {
        state.outreachCounts.set(postingId, state.inspectorEmails.length);
      }
      renderInspector();
    } catch (error) {
      if (request !== state.inspectorRequest || error instanceof UnauthorizedError) return;
      state.inspectorEmails = [];
      renderInspector();
      showToast(`Couldn’t load the outreach thread: ${error.message}`, true);
    }
  }

  async function sendInspectorEmail() {
    if (state.inspectorSending || !state.inspectorId) return;
    const postingId = state.inspectorId;
    const payload = {
      postingId,
      to: elements.inspectorSendTo.value.trim(),
      cc: elements.inspectorSendCc.value.trim(),
      subject: elements.inspectorSendSubject.value.trim(),
      body: elements.inspectorSendBody.value,
    };
    if (state.inspectorReplyTo) payload.replyToEmailId = state.inspectorReplyTo;
    state.inspectorSending = true;
    updateInspectorComposeUi();
    let successMessage = "";
    let errorMessage = "";
    try {
      await requestJson("/api/email/send", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      successMessage = "Email sent · Marked as In progress";
    } catch (error) {
      if (error instanceof UnauthorizedError) return;
      errorMessage = error.message;
    } finally {
      state.inspectorSending = false;
      updateInspectorComposeUi();
    }
    if (successMessage) {
      state.outreachSent.add(postingId);
      state.outreachCounts.set(postingId, (state.outreachCounts.get(postingId) || 0) + 1);
      state.inspectorReplyTo = null;
      const listing = state.listings.find((item) => item.id === postingId);
      if (listing) {
        listing.savedStatus = "in progress";
        listing.draftStatus = "in progress";
      }
      loadInspectorEmails(postingId);
      renderAll();
      showToast(successMessage);
    }
    if (errorMessage) showToast(`Couldn’t send the email: ${errorMessage}`, true);
  }

  function renderInspector() {
    if (!elements.inspectorDrawer) return;
    const listing = state.listings.find((item) => item.id === state.inspectorId);
    if (!listing || isMobileViewport()) {
      elements.inspectorDrawer.hidden = true;
      return;
    }
    elements.inspectorDrawer.hidden = false;

    const isDetails = state.inspectorTab === "details";
    elements.inspectorTabDetails.classList.toggle("is-active", isDetails);
    elements.inspectorTabDetails.setAttribute("aria-selected", String(isDetails));
    elements.inspectorTabOutreach.classList.toggle("is-active", !isDetails);
    elements.inspectorTabOutreach.setAttribute("aria-selected", String(!isDetails));
    elements.inspectorDetailsPane.hidden = !isDetails;
    elements.inspectorOutreachPane.hidden = isDetails;

    elements.inspectorKicker.textContent = (
      `${display(listing.neighborhood)} · ${display(listing.raw.Tier)} · ${sourceLabel(listing.source)}`
    );
    elements.inspectorPostingId.textContent = `#${listing.id}`;
    elements.inspectorTitle.textContent = listing.title;

    const mapsHref = googleMapsUrl(listing.raw.Address);
    if (mapsHref) {
      elements.inspectorMapsLink.href = mapsHref;
      elements.inspectorMapsLabel.textContent = `${text(listing.raw.Address)} · Open in Google Maps`;
      elements.inspectorMapsLink.hidden = false;
      elements.inspectorLocationFallback.hidden = true;
    } else {
      elements.inspectorMapsLink.hidden = true;
      elements.inspectorLocationFallback.textContent = display(listing.neighborhood) !== "—"
        ? display(listing.neighborhood) : "Address not listed";
      elements.inspectorLocationFallback.hidden = false;
    }

    const totalOrBase = listing.totalRent !== null ? listing.totalRent : listing.baseRent;
    elements.inspectorPrice.textContent = totalOrBase === null
      ? "Price not listed" : `${formatMoney(totalOrBase)}/mo`;
    elements.inspectorPriceCaption.textContent = listing.totalRent !== null
      ? "total monthly rent" : "base monthly rent";
    elements.inspectorDeposit.textContent = !isMissing(listing.raw.Deposit)
      ? `Deposit ${text(listing.raw.Deposit)}` : "";

    const quickSpecs = [
      ["Layout", `${formatLayout(listing.raw)}${listing.sqft !== null ? ` · ${numberFormatter.format(listing.sqft)} ft²` : ""}`],
      ["Availability", formatAvailabilityBadge(listing.raw["Availability date"]) || "—"],
      ["Laundry", laundryText(listing.raw["Laundry (in-unit / on-site / none)"])],
      ["Pets", display(listing.raw["Pet policy"])],
    ];
    const quickFrag = document.createDocumentFragment();
    quickSpecs.forEach(([label, val]) => {
      const box = document.createElement("div");
      box.className = "inspector-spec-box";
      const s = document.createElement("span");
      s.textContent = label;
      const st = document.createElement("strong");
      st.textContent = val;
      box.append(s, st);
      quickFrag.append(box);
    });
    elements.inspectorQuickGrid.replaceChildren(quickFrag);
    elements.inspectorDetails.replaceChildren(buildDetailItems(listing));

    // Outreach pane
    const sent = state.outreachSent.has(listing.id);
    const showingCompose = !sent || Boolean(state.inspectorReplyTo);
    elements.inspectorThreadWrap.hidden = showingCompose;
    elements.inspectorComposeForm.hidden = !showingCompose;
    if (!showingCompose) {
      elements.inspectorThreadTitle.textContent = `Gmail Thread (${state.inspectorEmails.length || state.outreachCounts.get(listing.id) || 1})`;
      const lastSync = state.emailConfig && formatTimestamp(state.emailConfig.lastSyncAt);
      elements.inspectorSyncNote.textContent = lastSync ? `Checked ${lastSync}` : "";
      const threadFrag = document.createDocumentFragment();
      if (!state.inspectorEmails.length) {
        const empty = document.createElement("p");
        empty.className = "email-empty";
        empty.textContent = "Loading outreach thread…";
        threadFrag.append(empty);
      } else {
        state.inspectorEmails.forEach((email) => {
          threadFrag.append(createEmailCard(email, (reply) => {
            openInspector(listing.id, "outreach", reply);
          }));
        });
      }
      elements.inspectorThread.replaceChildren(threadFrag);
    } else {
      updateInspectorComposeUi();
    }

    // Inspector footer controls
    configureStatusSelect(elements.inspectorStatus, listing);
    const outBtn = elements.inspectorOutreachBtn;
    outBtn.className = sent
      ? "thread-pill-button inspector-outreach-btn"
      : listing.hasContactEmail
        ? "button quick-send-button inspector-outreach-btn"
        : "button quick-send-button is-add-email inspector-outreach-btn";
    outBtn.textContent = sent
      ? threadButtonLabel(listing.id)
      : listing.hasContactEmail ? "Send" : "+ Email";
    outBtn.disabled = !sent && !emailEnabled();

    const url = safeExternalUrl(listing.raw["Direct URL"]);
    elements.inspectorExtLink.hidden = !url;
    if (url) {
      elements.inspectorExtLink.href = url;
      elements.inspectorExtLink.title = `Open on ${sourceLabel(listing.source)}`;
    }
  }

  // -- Mobile Details, Quick Send & Outreach Dialogs -----------------------

  function openListing(postingId) {
    if (!isMobileViewport()) {
      openInspector(postingId, "details");
      return;
    }
    const listing = state.listings.find((item) => item.id === postingId);
    if (!listing) return;
    markListingSeen(postingId);
    setLastOpened(postingId);
    state.activeId = postingId;
    renderDialog(postingId);
    if (!elements.dialog.open) {
      elements.dialog.showModal();
      document.body.classList.add("dialog-open");
    }
  }

  function openQuickSend(postingId, replyEmail = null) {
    if (!isMobileViewport() && !elements.dialog.open && !elements.outreachDialog.open) {
      openInspector(postingId, "outreach", replyEmail);
      return;
    }
    const listing = state.listings.find((item) => item.id === postingId);
    if (!listing) return;
    if (!replyEmail && state.outreachSent.has(postingId)) return;
    markListingSeen(postingId);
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
      elements.quickSendSubject.value = defaultOutreachSubject(listing);
      elements.quickSendBody.value = defaultOutreachBody(listing);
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
    elements.quickSendSubmit.disabled = sending
      || !emailEnabled() || !elements.quickSendTo.value.trim();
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
      successMessage = "Email sent · Marked as In progress";
    } catch (error) {
      if (error instanceof UnauthorizedError) return;
      errorMessage = error.message;
    } finally {
      state.quickSendSending = false;
      updateQuickSendUi();
    }
    if (successMessage) {
      state.outreachSent.add(postingId);
      state.outreachCounts.set(postingId, (state.outreachCounts.get(postingId) || 0) + 1);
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

  function openOutreach(postingId) {
    if (!isMobileViewport() && !elements.dialog.open) {
      openInspector(postingId, "outreach");
      return;
    }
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
      if (state.outreachSent.has(postingId) && state.outreachEmails.length > 0) {
        state.outreachCounts.set(postingId, state.outreachEmails.length);
        renderListings();
      }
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
      state.outreachEmails.forEach((email) => {
        fragment.append(createEmailCard(email, (reply) => openQuickSend(email.postingId, reply)));
      });
    }
    elements.outreachThread.replaceChildren(fragment);
  }

  function renderDialog(postingId) {
    const listing = state.listings.find((item) => item.id === postingId);
    if (!listing) {
      elements.dialog.close();
      return;
    }
    if (elements.dialogKicker) {
      elements.dialogKicker.textContent = (
        `${display(listing.neighborhood)} · ${display(listing.raw.Tier)} · ${sourceLabel(listing.source)}`
      );
    }
    elements.dialogTitle.textContent = listing.title;

    const mapsHref = googleMapsUrl(listing.raw.Address);
    if (mapsHref && elements.dialogMapsLink) {
      elements.dialogMapsLink.href = mapsHref;
      elements.dialogMapsLabel.textContent = `${text(listing.raw.Address)} · Open in Google Maps`;
      elements.dialogMapsLink.hidden = false;
      elements.dialogLocation.hidden = true;
    } else {
      if (elements.dialogMapsLink) elements.dialogMapsLink.hidden = true;
      elements.dialogLocation.textContent = display(listing.neighborhood) !== "—"
        ? display(listing.neighborhood) : "Location not listed";
      elements.dialogLocation.hidden = false;
    }

    setStatusBadge(elements.dialogBadge, listing.savedStatus);

    const totalOrBase = listing.totalRent !== null ? listing.totalRent : listing.baseRent;
    elements.dialogPrice.textContent = totalOrBase === null
      ? "Price not listed" : `${formatMoney(totalOrBase)}/mo`;
    elements.dialogPriceCaption.textContent = listing.totalRent !== null
      ? "total monthly rent" : "base monthly rent";

    configureStatusSelect(elements.dialogStatus, listing);
    if (elements.dialogMobileStatus) {
      configureStatusSelect(elements.dialogMobileStatus, listing);
    }
    if (elements.dialogOutreachButton) {
      const sent = state.outreachSent.has(listing.id);
      elements.dialogOutreachButton.className = sent
        ? "thread-pill-button dialog-outreach-button"
        : listing.hasContactEmail
          ? "button quick-send-button dialog-outreach-button"
          : "button quick-send-button is-add-email dialog-outreach-button";
      elements.dialogOutreachButton.textContent = sent
        ? threadButtonLabel(listing.id)
        : listing.hasContactEmail ? "Send" : "+ Email";
      elements.dialogOutreachButton.disabled = !sent && !emailEnabled();
    }

    elements.dialogDetails.replaceChildren(buildDetailItems(listing));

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

  function applyTimezone(nextTimezone) {
    state.timezone = TIMEZONES[nextTimezone] ? nextTimezone : DEFAULT_TIMEZONE;
    elements.tzButtons.forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.tzOption === state.timezone);
    });
    try {
      window.localStorage.setItem("apartment-timezone", state.timezone);
    } catch (_error) {
      // Ignore unavailable storage.
    }
    renderAll();
  }

  // -- Event Listeners -----------------------------------------------------

  elements.filterForm.addEventListener("submit", (event) => event.preventDefault());
  elements.filterForm.addEventListener("input", (event) => {
    if (event.target === elements.neighborhoodSearch) {
      filterNeighborhoodOptions(elements.neighborhoodSearch.value);
      return;
    }
    if (event.target.name === "status-filter") updateStatusFilter(event.target);
    if (event.target.name === "source-filter") updateSourceFilter(event.target);
    if (event.target.name === "neighborhood-filter") updateNeighborhoodFilter(event.target);
    saveFilters();
    renderListings();
  });
  elements.filterForm.addEventListener("change", (event) => {
    if (event.target === elements.neighborhoodSearch) return;
    saveFilters();
    renderListings();
  });

  if (elements.rentClearButton) {
    elements.rentClearButton.addEventListener("click", () => {
      elements.baseMin.value = "";
      elements.baseMax.value = "";
      elements.totalMin.value = "";
      elements.totalMax.value = "";
      saveFilters();
      renderListings();
    });
  }
  if (elements.rentDoneButton) {
    elements.rentDoneButton.addEventListener("click", () => {
      if (elements.rentFilter) elements.rentFilter.open = false;
    });
  }

  elements.tzButtons.forEach((btn) => {
    btn.addEventListener("click", () => applyTimezone(btn.dataset.tzOption));
  });
  if (elements.mobileTzButton) {
    elements.mobileTzButton.addEventListener("click", () => {
      applyTimezone(
        state.timezone === "America/New_York" ? "America/Los_Angeles" : "America/New_York",
      );
    });
  }

  if (elements.mobileSearch) {
    elements.mobileSearch.addEventListener("input", () => {
      elements.search.value = elements.mobileSearch.value;
      saveFilters();
      renderListings();
    });
  }
  if (elements.mobileFiltersButton) {
    elements.mobileFiltersButton.addEventListener("click", () => {
      if (state.mobileFiltersOpen) closeMobileFilters();
      else openMobileFilters();
    });
  }
  if (elements.mobileFilterClose) {
    elements.mobileFilterClose.addEventListener("click", closeMobileFilters);
  }
  if (elements.mobileApplyFilters) {
    elements.mobileApplyFilters.addEventListener("click", closeMobileFilters);
  }
  if (elements.mobileSheetBackdrop) {
    elements.mobileSheetBackdrop.addEventListener("click", closeMobileFilters);
  }
  if (elements.mobileClearNeighborhoods) {
    elements.mobileClearNeighborhoods.addEventListener("click", () => {
      const allInput = setSingleCheckboxValue(
        elements.neighborhoodFilter, "neighborhood-filter", "all", true,
      );
      updateNeighborhoodFilter(allInput);
      saveFilters();
      renderListings();
    });
  }
  if (elements.mobileChipStrip) {
    elements.mobileChipStrip.addEventListener("scroll", updateMobileChipFade);
    elements.mobileChipStrip.addEventListener("wheel", (event) => {
      if (Math.abs(event.deltaY) > Math.abs(event.deltaX)) {
        event.preventDefault();
        elements.mobileChipStrip.scrollLeft += event.deltaY;
      }
    }, { passive: false });
  }

  if (window.matchMedia) {
    const mobileQuery = window.matchMedia("(max-width: 768px)");
    const onViewportChange = (event) => {
      if (!event.matches) {
        closeMobileFilters();
        elements.statusFilter.open = false;
        elements.sourceFilter.open = false;
        elements.neighborhoodFilter.open = false;
        if (elements.rentFilter) elements.rentFilter.open = false;
      } else {
        closeInspector();
      }
      updateMobileChipFade();
    };
    if (typeof mobileQuery.addEventListener === "function") {
      mobileQuery.addEventListener("change", onViewportChange);
    }
  }

  elements.reset.addEventListener("click", resetFilters);
  elements.emptyReset.addEventListener("click", resetFilters);
  elements.refresh.addEventListener("click", () => loadListings());
  elements.retry.addEventListener("click", () => loadListings());

  if (elements.toastUndo) {
    elements.toastUndo.addEventListener("click", () => {
      if (state.lastToastUndo) {
        const undo = state.lastToastUndo;
        state.lastToastUndo = null;
        undo();
      }
    });
  }

  function handleListingStatusChange(event, itemSelector) {
    const select = event.target.closest('select[data-action="status"]');
    if (!select) return;
    const item = select.closest(itemSelector);
    if (item) updateDraft(item.dataset.id, select.value);
  }

  function handleListingClick(event, itemSelector, openOnContainerTap) {
    const item = event.target.closest(itemSelector);
    if (!item) return;
    if (event.target.closest('[data-action="details"]')) {
      openListing(item.dataset.id);
      return;
    }
    if (event.target.closest('[data-action="quick-send"]')) {
      openQuickSend(item.dataset.id);
      return;
    }
    if (event.target.closest('[data-action="view-outreach"]')) {
      openOutreach(item.dataset.id);
      return;
    }
    if (event.target.closest('[data-cell="link"]')) {
      markListingSeen(item.dataset.id);
      setLastOpened(item.dataset.id);
      return;
    }
    if (event.target.closest("a, button, input, label, select")) return;
    if (openOnContainerTap) openListing(item.dataset.id);
  }

  elements.body.addEventListener("change", (event) => handleListingStatusChange(event, "tr[data-id]"));
  elements.body.addEventListener("click", (event) => handleListingClick(event, "tr[data-id]", true));
  if (elements.cardsShell) {
    elements.cardsShell.addEventListener("change", (event) => (
      handleListingStatusChange(event, ".listing-card[data-id]")
    ));
    elements.cardsShell.addEventListener("click", (event) => (
      handleListingClick(event, ".listing-card[data-id]", false)
    ));
  }

  // Inspector events
  if (elements.inspectorTabDetails) {
    elements.inspectorTabDetails.addEventListener("click", () => {
      if (state.inspectorId) openInspector(state.inspectorId, "details");
    });
  }
  if (elements.inspectorTabOutreach) {
    elements.inspectorTabOutreach.addEventListener("click", () => {
      if (state.inspectorId) openInspector(state.inspectorId, "outreach");
    });
  }
  if (elements.inspectorPrev) {
    elements.inspectorPrev.addEventListener("click", () => stepInspector(-1));
  }
  if (elements.inspectorNext) {
    elements.inspectorNext.addEventListener("click", () => stepInspector(1));
  }
  if (elements.inspectorClose) {
    elements.inspectorClose.addEventListener("click", closeInspector);
  }
  if (elements.inspectorStatus) {
    elements.inspectorStatus.addEventListener("change", () => {
      if (state.inspectorId) updateDraft(state.inspectorId, elements.inspectorStatus.value);
    });
  }
  if (elements.inspectorOutreachBtn) {
    elements.inspectorOutreachBtn.addEventListener("click", () => {
      if (state.inspectorId) openInspector(state.inspectorId, "outreach");
    });
  }
  if (elements.inspectorExtLink) {
    elements.inspectorExtLink.addEventListener("click", () => {
      if (state.inspectorId) {
        markListingSeen(state.inspectorId);
        setLastOpened(state.inspectorId);
      }
    });
  }
  if (elements.dialogLink) {
    elements.dialogLink.addEventListener("click", () => {
      if (state.activeId) {
        markListingSeen(state.activeId);
        setLastOpened(state.activeId);
      }
    });
  }
  if (elements.inspectorComposeForm) {
    elements.inspectorComposeForm.addEventListener("submit", (event) => {
      event.preventDefault();
      sendInspectorEmail();
    });
    elements.inspectorComposeForm.addEventListener("input", updateInspectorComposeUi);
  }

  // Mobile Dialog events
  elements.dialogStatus.addEventListener("change", () => {
    if (state.activeId) updateDraft(state.activeId, elements.dialogStatus.value);
  });
  if (elements.dialogMobileStatus) {
    elements.dialogMobileStatus.addEventListener("change", () => {
      if (state.activeId) updateDraft(state.activeId, elements.dialogMobileStatus.value);
    });
  }
  if (elements.dialogOutreachButton) {
    elements.dialogOutreachButton.addEventListener("click", () => {
      if (!state.activeId) return;
      if (state.outreachSent.has(state.activeId)) openOutreach(state.activeId);
      else openQuickSend(state.activeId);
    });
  }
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
    if (isMobileViewport()) return;
    if (!elements.statusFilter.contains(event.target)) elements.statusFilter.open = false;
    if (!elements.sourceFilter.contains(event.target)) elements.sourceFilter.open = false;
    if (!elements.neighborhoodFilter.contains(event.target)) elements.neighborhoodFilter.open = false;
    if (elements.rentFilter && !elements.rentFilter.contains(event.target)) {
      elements.rentFilter.open = false;
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      if (state.mobileFiltersOpen) closeMobileFilters();
      else if (state.inspectorId) closeInspector();
    }
  });

  elements.loginForm.addEventListener("submit", submitLogin);
  elements.logoutButton.addEventListener("click", () => { logout(); });

  applyTimezone(loadTimezone());
  restoreFilters();
  updateStatusFilter();
  updateSourceFilter();
  updateNeighborhoodFilter();
  updateRentSummary();
  renderSelection();
  loadEmailConfig();
  loadListings();
})();
