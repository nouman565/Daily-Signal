const STORAGE_KEYS = {
  theme: "ds_theme",
  prefs: "ds_prefs_v1",
  readIds: "ds_read_ids_v1",
  savedStories: "ds_saved_stories_v1",
  briefHidden: "ds_brief_hidden",
};

const state = {
  edition: null,
  activeGroup: "all", // all | main | beat | saved
  activeSector: "all",
  searchQuery: "",
  prefs: loadPrefs(),
  readIds: new Set(loadJson(STORAGE_KEYS.readIds, [])),
  savedStories: loadJson(STORAGE_KEYS.savedStories, {}),
  briefHidden: localStorage.getItem(STORAGE_KEYS.briefHidden) === "true",
};

function loadJson(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : fallback;
  } catch {
    return fallback;
  }
}

function loadPrefs() {
  return loadJson(STORAGE_KEYS.prefs, {
    disabledSectors: [],
    watchKeywords: ["pakistan", "ai", "startup", "fintech"],
    muteKeywords: [],
  });
}

function savePrefs() {
  localStorage.setItem(STORAGE_KEYS.prefs, JSON.stringify(state.prefs));
}

function saveReadIds() {
  localStorage.setItem(STORAGE_KEYS.readIds, JSON.stringify([...state.readIds]));
}

function saveBookmarks() {
  localStorage.setItem(STORAGE_KEYS.savedStories, JSON.stringify(state.savedStories));
}

function applyTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  const icon = document.getElementById("themeIcon");
  if (icon) icon.textContent = theme === "dark" ? "☀️" : "🌙";
  localStorage.setItem(STORAGE_KEYS.theme, theme);
}

function initTheme() {
  const saved = localStorage.getItem(STORAGE_KEYS.theme);
  const preferred = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  applyTheme(saved || preferred);
}

function formatRelativeTime(isoString) {
  const ts = Date.parse(isoString);
  if (Number.isNaN(ts)) return "";
  const diffMin = Math.max(1, Math.floor((Date.now() - ts) / 60000));
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;
  return `${Math.floor(diffHr / 24)}d ago`;
}

function escapeHtml(str) {
  const div = document.createElement("div");
  div.textContent = str || "";
  return div.innerHTML;
}

function matchesKeywords(story, keywords) {
  if (!keywords.length) return false;
  const haystack = `${story.title} ${story.summary} ${story.source}`.toLowerCase();
  return keywords.some((kw) => kw && haystack.includes(kw.toLowerCase()));
}

function getVisibleStories() {
  if (!state.edition) return [];
  const disabled = new Set(state.prefs.disabledSectors || []);
  const mutes = state.prefs.muteKeywords || [];
  const query = state.searchQuery.trim().toLowerCase();

  let list =
    state.activeGroup === "saved"
      ? Object.values(state.savedStories)
      : state.edition.stories.filter((s) => !disabled.has(s.sectionId));

  if (state.activeGroup === "main" || state.activeGroup === "beat") {
    const allowedSections = new Set(
      state.edition.sections.filter((sec) => sec.group === state.activeGroup).map((sec) => sec.id)
    );
    list = list.filter((s) => allowedSections.has(s.sectionId));
  }

  if (state.activeSector !== "all") {
    list = list.filter((s) => s.sectionId === state.activeSector);
  }

  if (mutes.length && state.activeGroup !== "saved") {
    list = list.filter((s) => !matchesKeywords(s, mutes));
  }

  if (query) {
    list = list.filter((s) => {
      const text = `${s.title} ${s.summary} ${s.source}`.toLowerCase();
      return text.includes(query);
    });
  }

  return list;
}

function renderMasthead() {
  const meta = document.getElementById("editionMeta");
  const savedCount = document.getElementById("savedCount");
  if (state.edition) {
    meta.textContent = `${state.edition.dateLabel} · ${state.edition.editionPeriod} (${state.edition.timeLabel})`;
  }
  savedCount.textContent = String(Object.keys(state.savedStories).length);
}

function renderProgress() {
  if (!state.edition) return;
  const disabled = new Set(state.prefs.disabledSectors || []);
  const activeStories = state.edition.stories.filter((s) => !disabled.has(s.sectionId));
  const total = activeStories.length;
  const readCount = activeStories.filter((s) => state.readIds.has(s.id)).length;
  const pct = total > 0 ? Math.round((readCount / total) * 100) : 0;

  document.getElementById("progressFill").style.width = `${pct}%`;
  document.getElementById("progressLabel").textContent = `${readCount} / ${total} read`;
}

function renderSectorPills() {
  const container = document.getElementById("sectorPills");
  if (!state.edition) return;
  const disabled = new Set(state.prefs.disabledSectors || []);

  const sections = state.edition.sections.filter((sec) => {
    if (disabled.has(sec.id)) return false;
    if (state.activeGroup === "main" || state.activeGroup === "beat") {
      return sec.group === state.activeGroup;
    }
    return true;
  });

  const pills = [
    `<button class="pill-btn ${state.activeSector === "all" ? "active" : ""}" data-sector="all">All Sectors</button>`,
    ...sections.map(
      (sec) =>
        `<button class="pill-btn ${state.activeSector === sec.id ? "active" : ""}" data-sector="${sec.id}">${escapeHtml(sec.label)}</button>`
    ),
  ];

  container.innerHTML = pills.join("");
}

function renderExecutiveBrief() {
  const box = document.getElementById("executiveBriefBox");
  const grid = document.getElementById("executiveBriefGrid");
  const toggleBtn = document.getElementById("toggleBriefBtn");

  const shouldShow =
    state.edition &&
    state.activeGroup === "all" &&
    state.activeSector === "all" &&
    !state.searchQuery.trim() &&
    Array.isArray(state.edition.executiveBrief) &&
    state.edition.executiveBrief.length > 0;

  box.hidden = !shouldShow;
  if (!shouldShow) return;

  grid.hidden = state.briefHidden;
  toggleBtn.textContent = state.briefHidden ? "Show" : "Hide";

  grid.innerHTML = state.edition.executiveBrief
    .map(
      (item) => `
      <article class="brief-item">
        <span class="brief-tag">${escapeHtml(item.tag)}</span>
        <h3 class="brief-headline">${escapeHtml(item.headline)}</h3>
        <p class="brief-detail">${escapeHtml(item.detail)}</p>
      </article>
    `
    )
    .join("");
}

function renderSpotlight() {
  const box = document.getElementById("spotlightBox");
  const sp = state.edition?.spotlight;
  const shouldShow =
    sp &&
    (state.activeGroup === "all" || state.activeGroup === "beat") &&
    state.activeSector === "all" &&
    !state.searchQuery.trim();

  box.hidden = !shouldShow;
  if (!shouldShow) return;

  const matchedStory = state.edition.stories.find((s) => s.id === sp.storyId);
  const url = sp.url || matchedStory?.url || "#";

  document.getElementById("spotlightTitle").textContent = sp.title || "";
  document.getElementById("spotlightWhat").textContent = sp.whatItIs || "";
  document.getElementById("spotlightWhy").textContent = sp.whyItMatters || "";
  const link = document.getElementById("spotlightLink");
  link.href = url;
  link.hidden = url === "#";
}

function renderStoryCard(story, sectionLabel) {
  const isRead = state.readIds.has(story.id);
  const isSaved = Boolean(state.savedStories[story.id]);
  const isWatchlist = matchesKeywords(story, state.prefs.watchKeywords || []);
  const coverageCount = Array.isArray(story.coveredBy) ? story.coveredBy.length : 1;

  return `
    <article class="story-card ${isRead ? "is-read" : ""} ${isWatchlist ? "is-watchlist" : ""}" data-id="${story.id}">
      <div class="card-meta-top">
        <span class="sector-tag">${escapeHtml(sectionLabel)}</span>
        ${isWatchlist ? `<span class="watchlist-tag">★ Watchlist</span>` : ""}
        <span class="time-label">${formatRelativeTime(story.publishedAt)}</span>
      </div>
      <h3 class="story-headline">${escapeHtml(story.title)}</h3>
      <p class="story-summary">${escapeHtml(story.summary)}</p>
      <div class="card-footer">
        <div class="source-info">
          <span>${escapeHtml(story.source)}</span>
          ${coverageCount > 1 ? `<span class="multi-source-pill">Covered by ${coverageCount} sources</span>` : ""}
        </div>
        <div class="card-actions">
          <button class="action-btn ${isSaved ? "active" : ""}" data-action="save" data-id="${story.id}">
            ${isSaved ? "★ Saved" : "☆ Save"}
          </button>
          <button class="action-btn ${isRead ? "active" : ""}" data-action="read" data-id="${story.id}">
            ${isRead ? "✓ Read" : "Mark read"}
          </button>
          <a class="read-link" href="${escapeHtml(story.url)}" target="_blank" rel="noopener noreferrer">Full article ↗</a>
        </div>
      </div>
    </article>
  `;
}

function renderFeed() {
  const container = document.getElementById("feedContainer");
  if (!state.edition) return;

  const stories = getVisibleStories();
  if (!stories.length) {
    container.innerHTML = `<div class="empty-state">No stories match your current filter. Try switching tabs or adjusting your search/settings.</div>`;
    return;
  }

  const sectionMap = Object.fromEntries(state.edition.sections.map((s) => [s.id, s]));

  // Group by section when viewing All/Main/Beat without a single sector filter
  if (state.activeSector === "all" && state.activeGroup !== "saved" && !state.searchQuery.trim()) {
    const grouped = new Map();
    for (const story of stories) {
      if (!grouped.has(story.sectionId)) grouped.set(story.sectionId, []);
      grouped.get(story.sectionId).push(story);
    }

    container.innerHTML = [...grouped.entries()]
      .map(([secId, items]) => {
        const sec = sectionMap[secId] || { label: secId, description: "" };
        return `
          <div class="section-block">
            <div class="section-heading">
              <h2>${escapeHtml(sec.label)}</h2>
              <span>${escapeHtml(sec.description)}</span>
            </div>
            ${items.map((s) => renderStoryCard(s, sec.label)).join("")}
          </div>
        `;
      })
      .join("");
    return;
  }

  container.innerHTML = `
    <div class="section-block">
      ${stories
        .map((s) => renderStoryCard(s, sectionMap[s.sectionId]?.label || s.sectionId))
        .join("")}
    </div>
  `;
}

function renderAll() {
  renderMasthead();
  renderProgress();
  renderSectorPills();
  renderExecutiveBrief();
  renderSpotlight();
  renderFeed();
}

function openSettings() {
  const modal = document.getElementById("settingsModal");
  const toggles = document.getElementById("sectorToggles");
  const disabled = new Set(state.prefs.disabledSectors || []);

  toggles.innerHTML = state.edition.sections
    .map(
      (sec) => `
      <label class="toggle-item">
        <input type="checkbox" value="${sec.id}" ${!disabled.has(sec.id) ? "checked" : ""} />
        <span>${escapeHtml(sec.label)}</span>
      </label>
    `
    )
    .join("");

  document.getElementById("watchKeywordsInput").value = (state.prefs.watchKeywords || []).join(", ");
  document.getElementById("muteKeywordsInput").value = (state.prefs.muteKeywords || []).join(", ");
  modal.hidden = false;
}

function closeSettings() {
  document.getElementById("settingsModal").hidden = true;
}

function parseCsvKeywords(str) {
  return str
    .split(",")
    .map((s) => s.trim().toLowerCase())
    .filter(Boolean);
}

function bindEvents() {
  document.getElementById("themeToggleBtn").addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme");
    applyTheme(current === "dark" ? "light" : "dark");
  });

  document.getElementById("searchInput").addEventListener("input", (e) => {
    state.searchQuery = e.target.value;
    renderExecutiveBrief();
    renderSpotlight();
    renderFeed();
  });

  document.querySelector(".group-tabs").addEventListener("click", (e) => {
    const btn = e.target.closest(".tab-btn");
    if (!btn) return;
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.activeGroup = btn.dataset.group;
    state.activeSector = "all";
    renderAll();
  });

  document.getElementById("sectorPills").addEventListener("click", (e) => {
    const pill = e.target.closest(".pill-btn");
    if (!pill) return;
    state.activeSector = pill.dataset.sector;
    renderAll();
  });

  document.getElementById("toggleBriefBtn").addEventListener("click", () => {
    state.briefHidden = !state.briefHidden;
    localStorage.setItem(STORAGE_KEYS.briefHidden, String(state.briefHidden));
    renderExecutiveBrief();
  });

  document.getElementById("feedContainer").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-action]");
    if (!btn) return;
    const { action, id } = btn.dataset;

    if (action === "read") {
      if (state.readIds.has(id)) state.readIds.delete(id);
      else state.readIds.add(id);
      saveReadIds();
      renderProgress();
      renderFeed();
    } else if (action === "save") {
      if (state.savedStories[id]) {
        delete state.savedStories[id];
      } else {
        const story = state.edition.stories.find((s) => s.id === id);
        if (story) state.savedStories[id] = story;
      }
      saveBookmarks();
      renderMasthead();
      renderFeed();
    }
  });

  document.getElementById("settingsBtn").addEventListener("click", openSettings);
  document.getElementById("closeSettingsBtn").addEventListener("click", closeSettings);
  document.getElementById("settingsModal").addEventListener("click", (e) => {
    if (e.target.id === "settingsModal") closeSettings();
  });

  document.getElementById("saveSettingsBtn").addEventListener("click", () => {
    const checkboxes = document.querySelectorAll("#sectorToggles input[type='checkbox']");
    const disabled = [];
    checkboxes.forEach((cb) => {
      if (!cb.checked) disabled.push(cb.value);
    });
    state.prefs = {
      disabledSectors: disabled,
      watchKeywords: parseCsvKeywords(document.getElementById("watchKeywordsInput").value),
      muteKeywords: parseCsvKeywords(document.getElementById("muteKeywordsInput").value),
    };
    savePrefs();
    closeSettings();
    renderAll();
  });

  document.getElementById("clearReadBtn").addEventListener("click", () => {
    state.readIds.clear();
    saveReadIds();
    renderProgress();
    renderFeed();
  });
}

async function init() {
  initTheme();
  bindEvents();

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("./sw.js").catch(() => {});
  }

  try {
    const res = await fetch(`./data/edition.json?t=${Date.now()}`, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    state.edition = await res.json();
    // Prune readIds from previous editions while keeping all Saved stories intact
    const currentIds = new Set(state.edition.stories.map((s) => s.id));
    state.readIds = new Set([...state.readIds].filter((id) => currentIds.has(id)));
    saveReadIds();
    document.getElementById("footerInfo").textContent =
      `Edition mode: ${state.edition.summarizerMode} · Zero-noise PWA`;
    renderAll();
  } catch (err) {
    document.getElementById("feedContainer").innerHTML = `
      <div class="empty-state">
        Could not load today's edition (${escapeHtml(err.message)}).
        Run <code>python scripts/fetch_news.py</code> to generate <code>data/edition.json</code>.
      </div>
    `;
  }
}

init();
