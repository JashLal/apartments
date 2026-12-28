(() => {
  "use strict";

  const FORM_STATUSES = new Set(["interested", "uninterested"]);
  const DECISION_STATUSES = new Set(["pending", "interested", "uninterested"]);
  const STATUS_LABELS = {
    pending: "Pending",
    interested: "Interested",
    "in progress": "In progress",
    unavailable: "Unavailable",
    uninterested: "Uninterested",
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
    "Building amenities", "Posting ID", "New this run (Y/N)", "Possible repost",
    "Scam warning signs", "Missing info", "Notes",
  ];
  const DETAIL_LABELS = {
    "Laundry (in-unit / on-site / none)": "Laundry",
    "New this run (Y/N)": "New this run",
    "Sq ft": "Square footage",
  };
  // Timestamp-valued fields are displayed in the selected timezone (ET by
  // default). Date-only values (legacy rows) show just the date.
  const TIMESTAMP_FIELDS = new Set(["Date posted", "Date updated", "Date Scraped"]);
  const TIMEZONES = {
    "America/New_York": "ET",
    "America/Los_Angeles": "PT",
  };
  const DEFAULT_TIMEZONE = "America/New_York";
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
    emailRequest: 0,
    emails: [],
    emailSending: false,
    replyToEmailId: null,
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
    tierFilter: document.getElementById("tier-filter"),
    neighborhoodFilter: document.getElementById("neighborhood-filter"),
    baseMin: document.getElementById("base-min-filter"),
    baseMax: document.getElementById("base-max-filter"),
    totalMin: document.getElementById("total-min-filter"),
    totalMax: document.getElementById("total-max-filter"),
    sort: document.getElementById("sort-select"),
    timezone: document.getElementById("timezone-select"),
    selectionPanel: document.querySelector(".selection-panel"),
    selectionCount: document.getElementById("selection-count"),
    selectionHelp: document.getElementById("selection-help"),
    submit: document.getElementById("submit-button"),
    discard: document.getElementById("discard-button"),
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
    dialogSubmit: document.getElementById("dialog-submit"),
    emailSection: document.getElementById("email-section"),
    emailFrom: document.getElementById("email-from-address"),
    emailThread: document.getElementById("email-thread"),
    emailCompose: document.getElementById("email-compose"),
    emailTo: document.getElementById("email-to"),
    emailSubject: document.getElementById("email-subject"),
    emailBody: document.getElementById("email-body"),
    emailComposeReset: document.getElementById("email-compose-reset"),
    emailSend: document.getElementById("email-send-button"),
    toast: document.getElementById("toast"),
    toastMessage: document.getElementById("toast-message"),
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
      dateAdded: parseIsoDate(raw["Date added"]),
      datePosted: parseTimestamp(raw["Date posted"]),
      dateUpdated: parseTimestamp(raw["Date updated"]),
      dateScraped: parseTimestamp(raw["Date Scraped"]),
      availability: null,
      savedStatus,
      draftStatus: savedStatus,
    };
  }

  function applyData(payload) {
    if (!payload || !Array.isArray(payload.listings)) {
      throw new Error("The server returned an invalid listings response.");
    }
    state.listings = payload.listings.map(normalizeListing);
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
    replaceOptions(elements.neighborhoodFilter, neighborhoods, "All neighborhoods");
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

  function inputNumber(input) {
    if (input.value === "") return null;
    const value = Number(input.value);
    return Number.isFinite(value) ? Math.max(0, value) : null;
  }

  function selectedStatuses() {
    const selected = [...elements.statusFilter.querySelectorAll('input[name="status-filter"]:checked')]
      .map((input) => input.value);
    if (!selected.length || selected.includes("all")) return new Set();
    return new Set(selected);
  }

  function updateStatusFilter(changedInput = null) {
    const inputs = [...elements.statusFilter.querySelectorAll('input[name="status-filter"]')];
    const all = inputs.find((input) => input.value === "all");
    if (changedInput) {
      if (changedInput.value === "all" && changedInput.checked) {
        inputs.forEach((input) => { if (input !== all) input.checked = false; });
      } else if (changedInput.value !== "all" && changedInput.checked) {
        all.checked = false;
      }
    }
    const chosen = inputs.filter((input) => input.value !== "all" && input.checked);
    if (!chosen.length) all.checked = true;
    elements.statusFilterSummary.textContent = all.checked
      ? "All statuses"
      : chosen.length === 1
        ? statusLabel(chosen[0].value)
        : `${chosen.length} statuses`;
  }

  function currentFilters() {
    return {
      query: elements.search.value.trim().toLowerCase(),
      statuses: selectedStatuses(),
      tier: elements.tierFilter.value,
      neighborhood: elements.neighborhoodFilter.value,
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
      if (filters.tier !== "all" && display(listing.raw.Tier) !== filters.tier) return false;
      if (
        filters.neighborhood !== "all"
        && display(listing.raw.Neighborhood) !== filters.neighborhood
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
    const canChangeStatus = DECISION_STATUSES.has(listing.savedStatus);
    const canEdit = canChangeStatus && listing.selectable && !state.saving;
    const draft = FORM_STATUSES.has(listing.draftStatus) ? listing.draftStatus : "";
    const displayedStatus = draft || listing.savedStatus;
    const placeholder = select.querySelector('option[value=""]');
    placeholder.textContent = listing.savedStatus === "pending" ? "Choose…" : statusLabel(listing.savedStatus);
    select.value = displayedStatus === "pending" ? "" : displayedStatus;
    styleStatus(select, displayedStatus, "status-select");
    select.disabled = !canEdit;

    const wrapper = select.closest(".status-select-wrapper");
    if (!canChangeStatus) {
      wrapper.title = "Status must be pending, interested, or uninterested to change interest.";
      select.setAttribute("aria-label", `Interest decision for ${listing.title}. Current status is locked.`);
    } else {
      wrapper.title = state.saving ? "Saving status decisions…" : "Choose Interested or Uninterested";
      select.setAttribute("aria-label", `Interest decision for ${listing.title}`);
    }
  }

  function createRow(listing) {
    const fragment = elements.rowTemplate.content.cloneNode(true);
    const row = fragment.querySelector("tr");
    row.dataset.id = listing.id;
    row.classList.toggle("is-interested", listing.savedStatus === "interested");
    row.classList.toggle("has-pending", listing.draftStatus !== listing.savedStatus);

    configureStatusSelect(fragment.querySelector('[data-action="status"]'), listing);
    setStatusBadge(fragment.querySelector('[data-cell="status"] .status-pill'), listing.savedStatus);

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
    const url = safeExternalUrl(listing.raw["Direct URL"]);
    if (url) {
      link.href = url;
      link.setAttribute("aria-label", `Open ${listing.title} on Craigslist`);
    } else {
      link.hidden = true;
    }
    return fragment;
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
        && DECISION_STATUSES.has(listing.savedStatus)
        && FORM_STATUSES.has(listing.draftStatus)
        && listing.savedStatus !== listing.draftStatus
      ))
      .map((listing) => ({ postingId: listing.id, status: listing.draftStatus }));
  }

  function plural(count, singular, pluralForm = `${singular}s`) {
    return count === 1 ? singular : pluralForm;
  }

  function renderSelection() {
    const pending = pendingChanges();
    const interestedCount = state.listings.filter((listing) => listing.savedStatus === "interested").length;
    elements.selectionCount.textContent = `${interestedCount} interested`;
    elements.selectionPanel.classList.toggle("has-pending", pending.length > 0);
    if (state.saving) {
      elements.selectionHelp.textContent = "Saving your status decisions to MySQL…";
    } else if (pending.length) {
      elements.selectionHelp.textContent = `${pending.length} unsaved ${plural(pending.length, "decision")} · ${interestedCount} currently interested`;
    } else if (interestedCount) {
      elements.selectionHelp.textContent = "Your status decisions are saved in MySQL.";
    } else {
      elements.selectionHelp.textContent = "Choose Interested or Uninterested for pending or previously decided listings.";
    }

    elements.submit.disabled = state.saving || !pending.length;
    elements.submit.querySelector("span").textContent = state.saving ? "Saving…" : "Submit decisions";
    elements.discard.disabled = state.saving || !pending.length;
    elements.dialogSubmit.disabled = state.saving || !pending.length;
    elements.dialogSubmit.textContent = state.saving ? "Saving…" : "Submit decisions";
  }

  function renderAll() {
    renderListings();
    renderSelection();
    if (elements.dialog.open && state.activeId) renderDialog(state.activeId);
  }

  function updateDraft(postingId, status) {
    if (state.saving) return;
    const listing = state.listings.find((item) => item.id === postingId);
    if (!listing || !listing.selectable || !DECISION_STATUSES.has(listing.savedStatus)) return;
    listing.draftStatus = FORM_STATUSES.has(status) ? status : "pending";
    renderAll();
  }

  function resetFilters() {
    elements.filterForm.reset();
    updateStatusFilter();
    renderListings();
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

  async function loadListings(confirmDiscard = false) {
    if (state.loading || state.saving) return;
    if (
      confirmDiscard && pendingChanges().length
      && !window.confirm("Refresh from MySQL and discard your unsaved status decisions?")
    ) return;

    state.loading = true;
    elements.refresh.classList.add("is-loading");
    elements.refresh.disabled = true;
    elements.errorMessage.hidden = true;
    if (!state.loaded) elements.loadingMessage.hidden = false;

    try {
      const response = await fetch("/api/listings", { cache: "no-store" });
      const payload = await responseJson(response);
      applyData(payload);
      elements.loadingMessage.hidden = true;
      elements.errorMessage.hidden = true;
      renderAll();
    } catch (error) {
      elements.loadingMessage.hidden = true;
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

  async function saveDecisions() {
    const changes = pendingChanges();
    if (!changes.length || state.saving) return;
    state.saving = true;
    renderAll();
    let successMessage = "";
    let errorMessage = "";

    try {
      const response = await fetch("/api/status", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ changes }),
      });
      const payload = await responseJson(response);
      applyData(payload);
      successMessage = `${changes.length} ${plural(changes.length, "decision")} saved to MySQL.`;
    } catch (error) {
      errorMessage = error.message;
    } finally {
      state.saving = false;
      renderAll();
    }

    if (successMessage) showToast(successMessage);
    if (errorMessage) showToast(`Couldn’t save decisions: ${errorMessage}`, true);
  }

  function showToast(message, isError = false) {
    window.clearTimeout(toastTimer);
    elements.toastMessage.textContent = message;
    elements.toast.classList.toggle("is-error", isError);
    elements.toast.hidden = false;
    toastTimer = window.setTimeout(() => { elements.toast.hidden = true; }, isError ? 7000 : 4200);
  }

  async function loadEmailConfig() {
    try {
      const response = await fetch("/api/email/config", { cache: "no-store" });
      state.emailConfig = await responseJson(response);
    } catch (_error) {
      state.emailConfig = { gmailConfigured: false };
    }
    if (elements.dialog.open && state.activeId) renderEmailSection(state.activeId);
  }

  function emailEnabled() {
    return Boolean(state.emailConfig && state.emailConfig.gmailConfigured);
  }

  async function loadEmails(postingId) {
    const request = ++state.emailRequest;
    try {
      const response = await fetch(
        `/api/emails?postingId=${encodeURIComponent(postingId)}`,
        { cache: "no-store" },
      );
      const payload = await responseJson(response);
      if (request !== state.emailRequest || state.activeId !== postingId) return;
      state.emails = payload.emails || [];
      renderEmails();
    } catch (error) {
      if (request !== state.emailRequest) return;
      state.emails = [];
      renderEmails();
      showToast(`Couldn’t load the email thread: ${error.message}`, true);
    }
  }

  function renderEmails() {
    const fragment = document.createDocumentFragment();
    if (!state.emails.length) {
      const empty = document.createElement("p");
      empty.className = "email-empty";
      empty.textContent = "No emails yet for this listing.";
      fragment.append(empty);
    } else {
      state.emails.forEach((email) => fragment.append(createEmailCard(email)));
    }
    elements.emailThread.replaceChildren(fragment);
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
    participants.textContent = email.direction === "outbound"
      ? `to ${text(email.to) || "unknown"}`
      : `from ${text(email.from) || "unknown"}`;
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
      reply.addEventListener("click", () => startReply(email));
      card.append(reply);
    }
    return card;
  }

  function startReply(email) {
    state.replyToEmailId = email.id;
    elements.emailTo.value = text(email.from);
    elements.emailSubject.value = "Re: " + text(email.subject).replace(/^\s*(re|fw|fwd)\s*:\s*/i, "");
    elements.emailBody.value = "";
    updateComposeUi();
    elements.emailCompose.scrollIntoView({ block: "nearest", behavior: "smooth" });
    elements.emailBody.focus();
  }

  function resetCompose() {
    state.replyToEmailId = null;
    elements.emailCompose.reset();
    updateComposeUi();
  }

  function updateComposeUi() {
    const sending = state.emailSending;
    elements.emailSend.disabled = sending || !elements.emailTo.value.trim();
    elements.emailSend.querySelector("span").textContent = sending ? "Sending…" : "Send email";
    elements.emailComposeReset.disabled = sending;
  }

  async function sendEmail() {
    if (state.emailSending || !state.activeId) return;
    const postingId = state.activeId;
    const payload = {
      postingId,
      to: elements.emailTo.value.trim(),
      subject: elements.emailSubject.value.trim(),
      body: elements.emailBody.value,
    };
    if (state.replyToEmailId) payload.replyToEmailId = state.replyToEmailId;
    state.emailSending = true;
    updateComposeUi();
    let successMessage = "";
    let errorMessage = "";
    try {
      const response = await fetch("/api/email/send", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      await responseJson(response);
      successMessage = `Email sent to ${payload.to}.`;
      resetCompose();
    } catch (error) {
      errorMessage = error.message;
    } finally {
      state.emailSending = false;
      updateComposeUi();
    }
    if (successMessage) showToast(successMessage);
    if (errorMessage) showToast(`Couldn’t send the email: ${errorMessage}`, true);
    loadEmails(postingId);
  }

  function renderEmailSection(postingId) {
    const enabled = emailEnabled();
    elements.emailSection.hidden = !enabled;
    if (!enabled) return;
    elements.emailFrom.textContent = state.emailConfig.fromAddress
      ? `Sends from ${state.emailConfig.fromAddress}`
      : "";
    state.emails = [];
    renderEmails();
    resetCompose();
    loadEmails(postingId);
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
    renderEmailSection(postingId);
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
      elements.dialogLink.href = url;
      elements.dialogLink.setAttribute("aria-label", `Open ${listing.title} on Craigslist`);
    } else {
      elements.dialogLink.removeAttribute("href");
    }
  }

  elements.filterForm.addEventListener("submit", (event) => event.preventDefault());
  elements.filterForm.addEventListener("input", (event) => {
    if (event.target.name === "status-filter") updateStatusFilter(event.target);
    renderListings();
  });
  elements.filterForm.addEventListener("change", renderListings);
  elements.sort.addEventListener("change", renderListings);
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
  elements.refresh.addEventListener("click", () => loadListings(true));
  elements.retry.addEventListener("click", () => loadListings());
  elements.submit.addEventListener("click", saveDecisions);
  elements.dialogSubmit.addEventListener("click", saveDecisions);
  elements.discard.addEventListener("click", () => {
    state.listings.forEach((listing) => { listing.draftStatus = listing.savedStatus; });
    renderAll();
  });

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
    if (event.target.closest("a, button, input, label, select")) return;
    openListing(row.dataset.id);
  });

  elements.dialogStatus.addEventListener("change", () => {
    if (state.activeId) updateDraft(state.activeId, elements.dialogStatus.value);
  });
  elements.dialogClose.addEventListener("click", () => elements.dialog.close());
  elements.emailCompose.addEventListener("submit", (event) => {
    event.preventDefault();
    sendEmail();
  });
  elements.emailCompose.addEventListener("input", updateComposeUi);
  elements.emailComposeReset.addEventListener("click", resetCompose);
  elements.dialog.addEventListener("click", (event) => {
    if (event.target === elements.dialog) elements.dialog.close();
  });
  elements.dialog.addEventListener("close", () => {
    document.body.classList.remove("dialog-open");
    state.activeId = null;
  });

  document.addEventListener("click", (event) => {
    if (!elements.statusFilter.contains(event.target)) elements.statusFilter.open = false;
  });

  window.addEventListener("beforeunload", (event) => {
    if (!pendingChanges().length) return;
    event.preventDefault();
    event.returnValue = "";
  });

  state.timezone = loadTimezone();
  elements.timezone.value = state.timezone;
  updateStatusFilter();
  renderSelection();
  loadEmailConfig();
  loadListings();
})();
