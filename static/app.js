const state = {
  mode: "taste_and_discovery",
  lane: "all",
  customSeeds: [],
  obscurity: 55,
  momentum: 55,
  era: "any",
  vocal: "any",
  items: [],
  currentIndex: -1,
  crateSubView: "bands",
  likedBands: [],
  crateItems: [],
  profile: null,
  onboarding: {
    favorites: [],
    disliked: [],
    starterGenres: [],
    activeGenreIdx: 0,
  },
};

const audio = document.getElementById("audio-el");
const IS_APPLE_CLIENT = /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent || "");

function resolveAppleLink(url) {
  const raw = String(url || "");
  if (!raw) return "#";
  if (!IS_APPLE_CLIENT && raw.startsWith("music://")) {
    return "https://" + raw.slice("music://".length);
  }
  return raw;
}

function fmtTime(sec) {
  if (!sec || isNaN(sec)) return "0:00";
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${s < 10 ? "0" : ""}${s}`;
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function normalizeKeyLocal(name) {
  return String(name || "")
    .toLowerCase()
    .replace(/^the\s+/, "")
    .replace(/&/g, " and ")
    .replace(/[^\w\s]/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

async function apiJson(path, options) {
  let res;
  try {
    res = await fetch(path, options);
  } catch (_) {
    throw new Error("Can't reach CrateEngine. Is it still running on your computer?");
  }
  let data = null;
  try {
    data = await res.json();
  } catch (_) {}
  if (!res.ok || !data) throw new Error((data && data.error) || `CrateEngine returned an error (${res.status}).`);
  return data;
}

function postJson(path, body) {
  return apiJson(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

let errorToastTimer = null;
function showErrorToast(msg) {
  const toast = document.getElementById("error-toast");
  toast.textContent = msg;
  toast.classList.remove("hidden");
  clearTimeout(errorToastTimer);
  errorToastTimer = setTimeout(() => toast.classList.add("hidden"), 7000);
}

// Take a handled card off the screen. The list may have changed while the server was answering,
// so find the card by the song itself, never by the position it had when it was clicked.
function removeItemAndAdvance(item) {
  const idx = state.items.indexOf(item);
  if (idx < 0) return;
  const wasPlaying = idx === state.currentIndex;
  state.items.splice(idx, 1);
  if (wasPlaying) {
    state.currentIndex = -1;
    if (idx < state.items.length) {
      renderCards();
      playIndex(idx);
      return;
    }
    stopAllPlayback();
  } else if (idx < state.currentIndex) {
    state.currentIndex--;
  }
  renderCards();
}

function trackUiEvent(category, action, source = "ui", detail = "") {
  fetch("/api/ui_event", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ category, action, source, detail }),
  }).catch(() => {});
}

document.addEventListener("click", (e) => {
  const appleLink = e.target.closest(".apple-btn");
  if (appleLink && appleLink.tagName === "A" && !appleLink.classList.contains("disabled")) {
    const src = appleLink.id === "deck-apple" ? "deck" : "card";
    trackUiEvent("handoff", "open_apple_music", src);
    return;
  }
  const spLink = e.target.closest(".spotify-btn");
  if (spLink && spLink.tagName === "A" && !spLink.classList.contains("disabled")) {
    const src = spLink.id === "deck-spotify" ? "deck" : "card";
    trackUiEvent("handoff", "open_spotify", src);
    return;
  }
  const ytmLink = e.target.closest(".ytm-btn");
  if (ytmLink && ytmLink.tagName === "A" && !ytmLink.classList.contains("disabled")) {
    const src = ytmLink.id === "deck-ytm" ? "deck" : "card";
    trackUiEvent("handoff", "open_ytm", src);
    return;
  }
  if (e.target.closest("#btn-export-csv, #btn-export-m3u, #btn-push-apple")) {
    trackUiEvent("handoff", "export_playlist", "control", e.target.id);
  }
});

// -------------------- INITIALIZATION --------------------
async function init() {
  bindTabs();
  bindControls();
  bindPlayer();
  bindCrateExports();
  bindNetworkModal();
  bindOnboardingStudio();
  startListenStopwatchTicker();

  await loadOnboardingStatus();
  await loadProfile();
  await loadCrate();

  if (state.profile && state.profile.needs_onboarding) {
    switchToTab("setup");
    renderEmptyOnboardingPrompt();
  } else {
    await fetchRecommendations(false);
  }
}

function renderEmptyOnboardingPrompt() {
  const grid = document.getElementById("cards-grid");
  if (!grid) return;
  grid.innerHTML = `
    <div class="stat-card" style="grid-column:1/-1;text-align:center;padding:42px 24px;">
      <h3>🚀 Ready to Set Up Your Musical Taste</h3>
      <p class="hint" style="margin:8px auto 16px;max-width:540px;">
        Pick 5–15 favorite artists across any genre or connect your Apple Music, Spotify, or YouTube Music history in <b>➕ Setup &amp; Sources</b> to spin your first crate.
      </p>
      <button class="btn-primary" id="btn-jump-setup">Open Setup &amp; Sources →</button>
    </div>`;
  const btn = document.getElementById("btn-jump-setup");
  if (btn) btn.addEventListener("click", () => switchToTab("setup"));
}

function bindTabs() {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".nav-tab").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-view").forEach((v) => v.classList.remove("active"));
      btn.classList.add("active");
      const tab = btn.dataset.tab;
      document.getElementById(`tab-${tab}`).classList.add("active");
      if (tab === "crate") loadCrate();
      if (tab === "dna") loadProfile();
      if (tab === "analytics") loadAnalytics();
      if (tab === "setup") loadOnboardingStatus();
    });
  });

  const refreshAnalyticsBtn = document.getElementById("btn-refresh-analytics");
  if (refreshAnalyticsBtn) {
    refreshAnalyticsBtn.addEventListener("click", () => loadAnalytics());
  }

  document.querySelectorAll(".subview-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".subview-pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.crateSubView = btn.dataset.subview;
      document.getElementById("liked-bands-grid").classList.toggle("hidden", state.crateSubView !== "bands");
      document.getElementById("crate-list").classList.toggle("hidden", state.crateSubView !== "tracks");
    });
  });
}

function switchToTab(tabName) {
  const btn = document.querySelector(`.nav-tab[data-tab="${tabName}"]`);
  if (btn) btn.click();
}

// -------------------- ONBOARDING & STREAMING SOURCES STUDIO --------------------
function showSetupToast(msg, isError = false) {
  const toast = document.getElementById("setup-toast");
  if (!toast) return;
  toast.textContent = msg;
  toast.style.borderColor = isError ? "rgba(239,68,68,0.55)" : "rgba(16,185,129,0.45)";
  toast.style.background = isError ? "rgba(239,68,68,0.16)" : "rgba(16,185,129,0.16)";
  toast.style.color = isError ? "#fecaca" : "#a7f3d0";
  toast.classList.remove("hidden");
}

async function loadOnboardingStatus() {
  const res = await fetch("/api/onboarding/status");
  const data = await res.json();

  state.onboarding.favorites = (data.manual_seeds && data.manual_seeds.favorites) || [];
  state.onboarding.disliked = (data.manual_seeds && data.manual_seeds.disliked) || [];
  state.onboarding.starterGenres = data.starter_genres || [];

  const pill = document.getElementById("setup-current-pill");
  if (pill) {
    pill.textContent =
      data.db_artists > 0
        ? `✅ ${data.db_artists.toLocaleString()} artists & ${data.db_tracks.toLocaleString()} tracks active`
        : "New profile — add artists or import below";
  }

  const src = data.sources || {};
  const amBadge = document.getElementById("badge-am-status");
  if (amBadge) {
    amBadge.textContent = src.apple_music_tracks > 0 ? `✓ ${src.apple_music_tracks.toLocaleString()} tracks` : "Not imported";
  }
  const spBadge = document.getElementById("badge-sp-status");
  if (spBadge) {
    const parts = [];
    if (src.spotify_history_files > 0) parts.push(`${src.spotify_history_files} history file(s)`);
    if (src.spotify_playlists > 0) parts.push(`${src.spotify_playlists} playlist(s)`);
    spBadge.textContent = parts.length ? `✓ ${parts.join(" · ")}` : "Not imported";
  }
  const ytBadge = document.getElementById("badge-yt-status");
  if (ytBadge) {
    const parts = [];
    if (src.youtube_watch_history) parts.push("watch history");
    if (src.youtube_playlist_csvs > 0) parts.push(`${src.youtube_playlist_csvs} playlist CSV(s)`);
    ytBadge.textContent = parts.length ? `✓ ${parts.join(" + ")}` : "Not imported";
  }

  const macBtn = document.getElementById("btn-import-apple-local");
  if (macBtn && !data.is_macos) {
    macBtn.disabled = true;
    macBtn.textContent = " Local Music.app (macOS Only — Use Library.xml Below on PC)";
    macBtn.style.opacity = "0.5";
  }

  renderStarterShelf();
  renderOnboardingTrays();
}

function addOnboardingArtist(item, isFavorite = true) {
  const disp = (item.display_name || item.name || "").trim();
  const ak = item.artist_key || normalizeKeyLocal(disp);
  if (!disp || !ak) return;

  state.onboarding.favorites = state.onboarding.favorites.filter((x) => (x.artist_key || normalizeKeyLocal(x.display_name)) !== ak);
  state.onboarding.disliked = state.onboarding.disliked.filter((x) => (x.artist_key || normalizeKeyLocal(x.display_name)) !== ak);

  const entry = {
    artist_key: ak,
    display_name: disp,
    deezer_id: item.deezer_id || 0,
    nb_fan: item.nb_fan || 0,
    picture_url: item.picture_url || "",
    genre: item.genre || "",
  };
  if (isFavorite) {
    state.onboarding.favorites.push(entry);
  } else {
    state.onboarding.disliked.push(entry);
  }
  renderStarterShelf();
  renderOnboardingTrays();
}

function removeOnboardingArtist(ak) {
  state.onboarding.favorites = state.onboarding.favorites.filter((x) => (x.artist_key || normalizeKeyLocal(x.display_name)) !== ak);
  state.onboarding.disliked = state.onboarding.disliked.filter((x) => (x.artist_key || normalizeKeyLocal(x.display_name)) !== ak);
  renderStarterShelf();
  renderOnboardingTrays();
}

function renderStarterShelf() {
  const tabsEl = document.getElementById("starter-genre-tabs");
  const listEl = document.getElementById("starter-genre-artists");
  const genres = state.onboarding.starterGenres || [];
  if (!tabsEl || !listEl || !genres.length) return;

  const favKeys = new Set(state.onboarding.favorites.map((x) => x.artist_key || normalizeKeyLocal(x.display_name)));
  const disKeys = new Set(state.onboarding.disliked.map((x) => x.artist_key || normalizeKeyLocal(x.display_name)));

  tabsEl.innerHTML = genres
    .map(
      (g, idx) =>
        `<button type="button" class="mode-pill ${idx === state.onboarding.activeGenreIdx ? "active" : ""}" data-gidx="${idx}">${escapeHtml(g.genre)}</button>`
    )
    .join("");

  tabsEl.querySelectorAll("[data-gidx]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.onboarding.activeGenreIdx = parseInt(btn.dataset.gidx, 10);
      renderStarterShelf();
    });
  });

  const activeGroup = genres[state.onboarding.activeGenreIdx] || genres[0];
  listEl.innerHTML = (activeGroup.artists || [])
    .map((name) => {
      const ak = normalizeKeyLocal(name);
      const isFav = favKeys.has(ak);
      const isDis = disKeys.has(ak);
      const cls = isFav ? "is-fav" : isDis ? "is-dis" : "";
      return `
        <div class="starter-artist-pill ${cls}">
          <span>${escapeHtml(name)}</span>
          <button type="button" class="starter-mini-btn" data-fav="${escapeHtml(name)}" title="Add as Favorite">${isFav ? "✓ Liked" : "+ Like"}</button>
          <button type="button" class="starter-mini-btn" data-dis="${escapeHtml(name)}" title="Mark to Avoid">${isDis ? "✕ Avoided" : "✕"}</button>
        </div>`;
    })
    .join("");

  listEl.querySelectorAll("[data-fav]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const name = btn.dataset.fav;
      const ak = normalizeKeyLocal(name);
      if (favKeys.has(ak)) removeOnboardingArtist(ak);
      else addOnboardingArtist({ display_name: name, genre: activeGroup.genre }, true);
    });
  });

  listEl.querySelectorAll("[data-dis]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const name = btn.dataset.dis;
      const ak = normalizeKeyLocal(name);
      if (disKeys.has(ak)) removeOnboardingArtist(ak);
      else addOnboardingArtist({ display_name: name, genre: activeGroup.genre }, false);
    });
  });
}

function renderOnboardingTrays() {
  const favEl = document.getElementById("fav-seeds-tray");
  const disEl = document.getElementById("dis-seeds-tray");
  const favCnt = document.getElementById("fav-seeds-count");
  const disCnt = document.getElementById("dis-seeds-count");
  if (!favEl || !disEl) return;

  favCnt.textContent = String(state.onboarding.favorites.length);
  disCnt.textContent = String(state.onboarding.disliked.length);

  favEl.innerHTML = state.onboarding.favorites.length
    ? state.onboarding.favorites
        .map((f) => {
          const ak = f.artist_key || normalizeKeyLocal(f.display_name);
          return `<span class="seed-chip">${escapeHtml(f.display_name)} <button type="button" data-rm="${escapeHtml(ak)}">×</button></span>`;
        })
        .join("")
    : `<span class="hint">Search or tap artists above to add favorites…</span>`;

  disEl.innerHTML = state.onboarding.disliked.length
    ? state.onboarding.disliked
        .map((d) => {
          const ak = d.artist_key || normalizeKeyLocal(d.display_name);
          return `<span class="seed-chip disliked-chip">${escapeHtml(d.display_name)} <button type="button" data-rm="${escapeHtml(ak)}">×</button></span>`;
        })
        .join("")
    : `<span class="hint">Optional — add artists you never want recommended…</span>`;

  document.querySelectorAll("#fav-seeds-tray [data-rm], #dis-seeds-tray [data-rm]").forEach((btn) => {
    btn.addEventListener("click", () => removeOnboardingArtist(btn.dataset.rm));
  });
}

function bindOnboardingStudio() {
  const searchInput = document.getElementById("onboard-artist-input");
  const dropdown = document.getElementById("onboard-artist-dropdown");
  let timer = null;

  if (searchInput && dropdown) {
    searchInput.addEventListener("input", () => {
      clearTimeout(timer);
      const q = searchInput.value.trim();
      if (q.length < 2) {
        dropdown.classList.add("hidden");
        return;
      }
      timer = setTimeout(async () => {
        const res = await fetch(`/api/catalog/artists?q=${encodeURIComponent(q)}`);
        const data = await res.json();
        dropdown.innerHTML = "";
        (data.results || []).forEach((item) => {
          const row = document.createElement("div");
          row.className = "seed-option";
          const fans = item.nb_fan ? `${(item.nb_fan / 1000).toFixed(item.nb_fan >= 10000 ? 0 : 1)}K fans` : "";
          row.innerHTML = `
            <div style="display:flex;align-items:center;gap:9px;min-width:0;">
              ${item.picture_url ? `<img src="${escapeHtml(item.picture_url)}" alt="" style="width:28px;height:28px;border-radius:50%;object-fit:cover;" />` : ""}
              <span style="font-weight:600;">${escapeHtml(item.display_name)}</span>
              <span class="hint">${escapeHtml(fans)}</span>
            </div>
            <div style="display:flex;gap:6px;">
              <button type="button" class="act-btn btn-add-fav" style="color:#6ee7b7;border-color:rgba(16,185,129,0.4);">👍 Like</button>
              <button type="button" class="act-btn btn-add-dis" style="color:#fca5a5;border-color:rgba(239,68,68,0.4);">🚫 Avoid</button>
            </div>
          `;
          row.querySelector(".btn-add-fav").addEventListener("click", (ev) => {
            ev.stopPropagation();
            addOnboardingArtist(item, true);
            searchInput.value = "";
            dropdown.classList.add("hidden");
          });
          row.querySelector(".btn-add-dis").addEventListener("click", (ev) => {
            ev.stopPropagation();
            addOnboardingArtist(item, false);
            searchInput.value = "";
            dropdown.classList.add("hidden");
          });
          row.addEventListener("click", () => {
            addOnboardingArtist(item, true);
            searchInput.value = "";
            dropdown.classList.add("hidden");
          });
          dropdown.appendChild(row);
        });
        dropdown.classList.remove("hidden");
      }, 180);
    });

    searchInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && searchInput.value.trim()) {
        e.preventDefault();
        addOnboardingArtist({ display_name: searchInput.value.trim() }, true);
        searchInput.value = "";
        dropdown.classList.add("hidden");
      }
    });
  }

  const saveSeedsBtn = document.getElementById("btn-save-manual-seeds");
  if (saveSeedsBtn) {
    saveSeedsBtn.addEventListener("click", async () => {
      if (state.onboarding.favorites.length === 0 && (!state.profile || state.profile.needs_onboarding)) {
        showSetupToast("Add at least 3–5 favorite artists first (or import a streaming file below)!", true);
        return;
      }
      saveSeedsBtn.disabled = true;
      const origTxt = saveSeedsBtn.textContent;
      saveSeedsBtn.textContent = "⏳ Clustering Your Custom Sonic Lanes & Waveform Graph…";
      showSetupToast("Building your unified taste graph and auto-clustering Sonic Lanes…");
      try {
        const res = await fetch("/api/onboarding/manual_seeds", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            favorites: state.onboarding.favorites,
            disliked: state.onboarding.disliked,
            rebuild: true,
          }),
        });
        const data = await res.json();
        if (data.ok) {
          await loadOnboardingStatus();
          await loadProfile();
          showSetupToast(`✅ Taste Engine ready (${data.stats.unique_artists} artists across ${Object.keys(data.stats.lanes || {}).length} custom Sonic Lanes)!`);
          state.lane = "all";
          switchToTab("discover");
          await fetchRecommendations(true);
        } else {
          showSetupToast(data.error || "Could not build your Taste Engine.", true);
        }
      } finally {
        saveSeedsBtn.disabled = false;
        saveSeedsBtn.textContent = origTxt;
      }
    });
  }

  // Mac 1-Click Local Apple Music
  const macBtn = document.getElementById("btn-import-apple-local");
  if (macBtn) {
    macBtn.addEventListener("click", async () => {
      macBtn.disabled = true;
      const orig = macBtn.textContent;
      macBtn.textContent = "⏳ Reading macOS Music.app (click Allow if prompted)…";
      showSetupToast("Reading your local Apple Music library & playlists via macOS Music.app…");
      try {
        const res = await fetch("/api/onboarding/apple_local", { method: "POST" });
        const data = await res.json();
        if (!data.ok) {
          showSetupToast(data.error || "Could not read Apple Music.", true);
        } else {
          await loadOnboardingStatus();
          await loadProfile();
          showSetupToast(
            `✅ Imported ${data.tracks_imported.toLocaleString()} Apple Music tracks & ${data.playlists_imported} playlists! Auto-built your Sonic Lanes.`
          );
        }
      } finally {
        macBtn.disabled = false;
        macBtn.textContent = orig;
      }
    });
  }

  // Instant Public Spotify Playlist URL
  const spPlBtn = document.getElementById("btn-import-sp-playlist");
  const spPlInput = document.getElementById("input-spotify-playlist");
  if (spPlBtn && spPlInput) {
    spPlBtn.addEventListener("click", async () => {
      const url = spPlInput.value.trim();
      if (!url) return;
      spPlBtn.disabled = true;
      spPlBtn.textContent = "⏳…";
      try {
        const res = await fetch("/api/onboarding/spotify_playlist", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url }),
        });
        const data = await res.json();
        if (!data.ok) {
          showSetupToast(data.error || "Could not import Spotify playlist.", true);
        } else {
          spPlInput.value = "";
          await loadOnboardingStatus();
          await loadProfile();
          showSetupToast(`✅ Imported Spotify playlist "${data.playlist_name}" (${data.tracks_imported} tracks) & updated your Sonic Lanes!`);
        }
      } finally {
        spPlBtn.disabled = false;
        spPlBtn.textContent = "+ Import";
      }
    });
  }

  // Drag-and-Drop & File Pickers for Apple XML, Spotify, and YouTube Takeout
  bindFileDropzone("drop-apple-xml", "file-apple-xml", "apple_xml");
  bindFileDropzone("drop-spotify", "file-spotify", "spotify");
  bindFileDropzone("drop-youtube", "file-youtube", "youtube");
}

function bindFileDropzone(dropId, inputId, sourceKey) {
  const zone = document.getElementById(dropId);
  const input = document.getElementById(inputId);
  if (!zone || !input) return;

  const uploadFiles = async (fileList) => {
    if (!fileList || !fileList.length) return;
    for (const file of fileList) {
      showSetupToast(`⏳ Importing ${file.name} (${(file.size / (1024 * 1024)).toFixed(1)} MB) & rebuilding Sonic Lanes…`);
      try {
        const buf = await file.arrayBuffer();
        const res = await fetch(
          `/api/onboarding/upload?source=${encodeURIComponent(sourceKey)}&filename=${encodeURIComponent(file.name)}`,
          {
            method: "POST",
            headers: { "Content-Type": "application/octet-stream" },
            body: buf,
          }
        );
        const data = await res.json();
        if (!data.ok) {
          showSetupToast(data.error || `Failed to import ${file.name}`, true);
          return;
        }
        const st = data.stats;
        let playlistNote = "";
        if (data.playlist_csvs) {
          playlistNote = ` Playlists: ${st.youtube_playlist_rows.toLocaleString()} of ${st.youtube_playlist_videos.toLocaleString()} videos recognized as songs.`;
          if (st.youtube_playlist_lookups_pending) {
            playlistNote += ` ${st.youtube_playlist_lookups_pending.toLocaleString()} titles couldn't be looked up yet; import the file again later to finish.`;
          }
        }
        showSetupToast(
          `✅ Imported ${file.name}!${playlistNote} Active Taste Brain: ${data.stats.unique_artists.toLocaleString()} artists & ${data.stats.unique_tracks.toLocaleString()} tracks.`
        );
      } catch (err) {
        showSetupToast(`Upload error on ${file.name}: ${err}`, true);
        return;
      }
    }
    await loadOnboardingStatus();
    await loadProfile();
  };

  input.addEventListener("change", () => {
    if (input.files && input.files.length) uploadFiles(input.files);
  });

  zone.addEventListener("dragover", (e) => {
    e.preventDefault();
    zone.classList.add("dragover");
  });
  zone.addEventListener("dragleave", () => zone.classList.remove("dragover"));
  zone.addEventListener("drop", (e) => {
    e.preventDefault();
    zone.classList.remove("dragover");
    if (e.dataTransfer && e.dataTransfer.files) uploadFiles(e.dataTransfer.files);
  });
}

// -------------------- PROFILE & TASTE / SONIC DNA --------------------
async function loadProfile() {
  const res = await fetch("/api/profile");
  const data = await res.json();
  state.profile = data;

  const s = data.summary;
  if (data.needs_onboarding) {
    document.getElementById("dna-summary-line").textContent =
      "Welcome! Pick favorite artists or import Apple Music, Spotify, or YouTube Music in ➕ Setup & Sources.";
  } else {
    document.getElementById("dna-summary-line").textContent =
      `${s.total_artists.toLocaleString()} artists & ${s.total_tracks.toLocaleString()} tracks unified · ` +
      `${data.lanes.length} custom Sonic Lanes · ${s.analyzed_audio_tracks} songs waveform-profiled`;
  }
  document.getElementById("crate-badge").textContent = `${s.liked_bands_count}`;

  const lanePills = document.getElementById("lane-pills");
  lanePills.innerHTML = `<button class="lane-pill ${state.lane === "all" ? "active" : ""}" data-lane="all" style="--lane-color:#f59e0b">All Lanes · Smart Mix</button>`;
  data.lanes.forEach((lane) => {
    const btn = document.createElement("button");
    btn.className = `lane-pill ${state.lane === lane.id ? "active" : ""}`;
    btn.dataset.lane = lane.id;
    btn.style.setProperty("--lane-color", lane.color);
    btn.textContent = lane.name;
    lanePills.appendChild(btn);
  });

  lanePills.querySelectorAll(".lane-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      lanePills.querySelectorAll(".lane-pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.lane = btn.dataset.lane;
      trackUiEvent("steering", "switch_lane", "control", state.lane);
      state.customSeeds = [];
      renderSeedChips();
      fetchRecommendations(true);
    });
  });

  renderDnaTab(data);
}

function renderDnaTab(data) {
  const s = data.summary;
  document.getElementById("dna-stats-cards").innerHTML = `
    <div class="stat-card"><div class="stat-val">${s.total_artists.toLocaleString()}</div><div class="stat-lbl">Unified Known Artists</div></div>
    <div class="stat-card"><div class="stat-val">${s.total_tracks.toLocaleString()}</div><div class="stat-lbl">Unified Known Tracks</div></div>
    <div class="stat-card"><div class="stat-val">${s.analyzed_audio_tracks.toLocaleString()}</div><div class="stat-lbl">30s Waveforms Analyzed (STFT/HPSS DSP)</div></div>
    <div class="stat-card"><div class="stat-val">${s.liked_bands_count}</div><div class="stat-lbl">Liked Discovery Artists Training Profile</div></div>
  `;

  const sd = (data.sonic_dna && data.sonic_dna.averages) || {};
  const sonicPanel = document.getElementById("sonic-dna-bars");
  if (sonicPanel) {
    const meters = [
      { label: "🎤 Vocal Smoothness (Clean/Smooth vs Raw/Harsh)", val: sd.vocal_clean_score || 50, suffix: "/100" },
      { label: "🎵 Melodic & Harmonic Richness", val: sd.melodic_score || 50, suffix: "/100" },
      { label: "✨ Vocal & Lead Register Brightness", val: sd.vocal_brightness || 50, suffix: "/100" },
      { label: "🥁 Steady Groove Pocket", val: sd.groove_score || 50, suffix: "/100" },
      { label: "🔨 Sonic Punch & Heaviness", val: sd.riff_heaviness || 50, suffix: "/100" },
      { label: "🎭 Arrangement Dynamic Contrast", val: sd.dynamic_drama || 50, suffix: "/100" },
    ];
    sonicPanel.innerHTML = meters
      .map(
        (m) => `
        <div class="dna-meter">
          <div class="dna-meter-top"><span>${m.label}</span><span>${m.val}${m.suffix}</span></div>
          <div class="dna-bar-bg"><div class="dna-bar-fill" style="width:${Math.min(100, Math.max(4, m.val))}%"></div></div>
        </div>`
      )
      .join("");
  }

  const momEl = document.getElementById("momentum-chips");
  momEl.innerHTML = "";
  data.momentum_artists.forEach((a) => {
    const chip = document.createElement("button");
    chip.className = "dna-artist-chip";
    chip.textContent = `${a.display_name} · ${a.momentum}`;
    chip.title = "Click to discover artists similar to " + a.display_name;
    chip.addEventListener("click", () => addSeedAndSpin(a.display_name));
    momEl.appendChild(chip);
  });

  const lanesGrid = document.getElementById("dna-lanes-grid");
  lanesGrid.innerHTML = "";
  data.lanes.forEach((lane) => {
    const card = document.createElement("div");
    card.className = "dna-lane-card";
    card.style.setProperty("--lane-color", lane.color);
    const artistsHtml = lane.top_artists
      .map(
        (a) =>
          `<button class="dna-artist-chip" data-seed="${escapeHtml(a.display_name)}" title="Spotify: ${a.sp_plays} · Apple: ${a.am_plays} · YTM: ${a.yt_plays}">${escapeHtml(a.display_name)}</button>`
      )
      .join("");
    card.innerHTML = `
      <div class="dna-lane-head">
        <div>
          <h3>${escapeHtml(lane.name)}</h3>
          <p class="hint">${escapeHtml(lane.subtitle)} · ${lane.artist_count} artists</p>
        </div>
        <div style="display:flex;gap:6px;">
          <button class="act-btn btn-rename-lane" title="Rename this Sonic Lane">✎ Rename</button>
          <button class="btn-secondary btn-explore-lane" data-lane="${lane.id}">Explore →</button>
        </div>
      </div>
      <div class="artist-chip-cloud">${artistsHtml}</div>
    `;
    card.querySelector(".btn-explore-lane").addEventListener("click", () => {
      switchToTab("discover");
      const pill = document.querySelector(`.lane-pill[data-lane="${lane.id}"]`);
      if (pill) pill.click();
    });
    card.querySelector(".btn-rename-lane").addEventListener("click", async () => {
      const nextName = window.prompt("Rename Sonic Lane:", lane.name);
      if (nextName && nextName.trim()) {
        await fetch("/api/lanes/rename", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ lane_id: lane.id, name: nextName.trim() }),
        });
        await loadProfile();
      }
    });
    card.querySelectorAll("[data-seed]").forEach((b) => {
      b.addEventListener("click", () => addSeedAndSpin(b.dataset.seed));
    });
    lanesGrid.appendChild(card);
  });

  const rejEl = document.getElementById("rejected-chips");
  rejEl.innerHTML = data.rejected_artists.length
    ? data.rejected_artists
        .map(
          (r) =>
            `<span class="dna-artist-chip">${escapeHtml(r.display_name)} (${r.sp_plays} plays / ${r.sp_skips + r.am_skips} skips)</span>`
        )
        .join("")
    : `<span class="hint">No suppressed or high-skip artists yet.</span>`;
}

function addSeedAndSpin(artistName) {
  if (!state.customSeeds.includes(artistName)) {
    state.customSeeds = [...state.customSeeds.slice(-3), artistName];
  }
  renderSeedChips();
  switchToTab("discover");
  fetchRecommendations(true);
}

// -------------------- CONTROLS & AUTOCOMPLETE --------------------
function bindControls() {
  document.querySelectorAll(".mode-pill[data-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".mode-pill[data-mode]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.mode = btn.dataset.mode;
      trackUiEvent("steering", "switch_mode", "control", state.mode);
      fetchRecommendations(true);
    });
  });

  const obsSlider = document.getElementById("obscurity-slider");
  const obsLabel = document.getElementById("obscurity-label");
  obsSlider.addEventListener("input", () => {
    const v = parseInt(obsSlider.value, 10);
    state.obscurity = v;
    let tier = "Cult Sweet Spot";
    if (v < 30) tier = "Established Acts";
    else if (v < 50) tier = "Mid-Tier & Cult";
    else if (v >= 78) tier = "Deep Underground (2-Hop)";
    obsLabel.textContent = `${tier} (${v})`;
  });
  obsSlider.addEventListener("change", () => {
    trackUiEvent("steering", "adjust_dial", "control", `obscurity=${state.obscurity}`);
    fetchRecommendations(true);
  });

  const momSlider = document.getElementById("momentum-slider");
  const momLabel = document.getElementById("momentum-label");
  momSlider.addEventListener("input", () => {
    const v = parseInt(momSlider.value, 10);
    state.momentum = v;
    let lbl = "Balanced";
    if (v <= 25) lbl = "All-Time Core";
    else if (v >= 75) lbl = "Recent Momentum";
    momLabel.textContent = `${lbl} (${v}%)`;
  });
  momSlider.addEventListener("change", () => {
    trackUiEvent("steering", "adjust_dial", "control", `momentum=${state.momentum}`);
    fetchRecommendations(true);
  });

  document.getElementById("vocal-select").addEventListener("change", (e) => {
    state.vocal = e.target.value;
    trackUiEvent("steering", "adjust_dial", "control", `vocal=${state.vocal}`);
    fetchRecommendations(true);
  });

  document.getElementById("era-select").addEventListener("change", (e) => {
    state.era = e.target.value;
    trackUiEvent("steering", "adjust_dial", "control", `era=${state.era}`);
    fetchRecommendations(true);
  });

  document.getElementById("btn-spin").addEventListener("click", () => {
    trackUiEvent("steering", "spin_crate", "control");
    fetchRecommendations(true);
  });

  document.getElementById("btn-radio").addEventListener("click", () => {
    unlockMobileAudioGesture();
    trackUiEvent("playback", "auto_radio", "control");
    document.getElementById("chk-autoplay").checked = true;
    if (state.items.length > 0) {
      playIndex(0);
    }
  });

  const seedInput = document.getElementById("seed-input");
  const dropdown = document.getElementById("seed-dropdown");
  let debounceTimer = null;

  seedInput.addEventListener("input", () => {
    clearTimeout(debounceTimer);
    const q = seedInput.value.trim();
    if (q.length < 2) {
      dropdown.classList.add("hidden");
      return;
    }
    debounceTimer = setTimeout(async () => {
      const res = await fetch(`/api/artists/search?q=${encodeURIComponent(q)}`);
      const data = await res.json();
      dropdown.innerHTML = "";
      (data.results || []).forEach((item) => {
        const row = document.createElement("div");
        row.className = "seed-option";
        const rightHint = item.external ? "Catalog" : `${item.plays || 0} plays`;
        row.innerHTML = `<span>${escapeHtml(item.display_name)}</span><span class="hint">${escapeHtml(rightHint)}</span>`;
        row.addEventListener("click", () => {
          addSeedChip(item.display_name);
          seedInput.value = "";
          dropdown.classList.add("hidden");
        });
        dropdown.appendChild(row);
      });
      const customRow = document.createElement("div");
      customRow.className = "seed-option";
      customRow.innerHTML = `<span>Use "${escapeHtml(q)}" as external artist seed</span><span class="hint">Live lookup</span>`;
      customRow.addEventListener("click", () => {
        addSeedChip(q);
        seedInput.value = "";
        dropdown.classList.add("hidden");
      });
      dropdown.appendChild(customRow);
      dropdown.classList.remove("hidden");
    }, 160);
  });

  seedInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && seedInput.value.trim()) {
      e.preventDefault();
      addSeedChip(seedInput.value.trim());
      seedInput.value = "";
      dropdown.classList.add("hidden");
    }
  });

  document.addEventListener("click", (e) => {
    if (!e.target.closest(".seed-input-wrap")) {
      document.querySelectorAll(".seed-dropdown").forEach((d) => d.classList.add("hidden"));
    }
  });
}

function addSeedChip(name) {
  if (!state.customSeeds.includes(name)) {
    trackUiEvent("steering", "custom_seed", "control", name);
    state.customSeeds = [...state.customSeeds.slice(-3), name];
    renderSeedChips();
    fetchRecommendations(true);
  }
}

function renderSeedChips() {
  const wrap = document.getElementById("seed-chips");
  wrap.innerHTML = "";
  state.customSeeds.forEach((name) => {
    const chip = document.createElement("span");
    chip.className = "seed-chip";
    chip.innerHTML = `${escapeHtml(name)} <button title="Remove seed">×</button>`;
    chip.querySelector("button").addEventListener("click", () => {
      state.customSeeds = state.customSeeds.filter((s) => s !== name);
      renderSeedChips();
      fetchRecommendations(true);
    });
    wrap.appendChild(chip);
  });
}

// -------------------- FETCH & RENDER RECOMMENDATIONS --------------------
async function fetchRecommendations(useRefresh = false) {
  const statusEl = document.getElementById("results-status");
  const gridEl = document.getElementById("cards-grid");
  statusEl.classList.remove("hidden");
  gridEl.style.opacity = "0.45";

  const params = new URLSearchParams({
    mode: state.mode,
    lane: state.lane,
    obscurity: String(state.obscurity),
    momentum: String(state.momentum),
    era: state.era,
    vocal: state.vocal,
    limit: "24",
  });
  if (state.customSeeds.length > 0) {
    params.set("seeds", state.customSeeds.join(","));
  }
  if (useRefresh) {
    params.set("refresh", String(Math.floor(Math.random() * 999999)));
  }

  try {
    const data = await apiJson(`/api/recommend?${params.toString()}`);
    if (data.needs_onboarding) {
      renderEmptyOnboardingPrompt();
      return;
    }
    state.items = data.items || [];
    state.currentIndex = -1;
    renderActiveSeeds(data.active_seeds || []);
    renderCards();
    prefetchUpcomingYt(-1);
  } catch (err) {
    showErrorToast(`Couldn't load a new crate. ${err.message}`);
  } finally {
    statusEl.classList.add("hidden");
    gridEl.style.opacity = "1";
  }
}

function renderActiveSeeds(seeds) {
  const bar = document.getElementById("active-seeds-bar");
  if (state.customSeeds.length > 0) {
    const chips = state.customSeeds.map((name) => `<span class="seed-chip">${escapeHtml(name)}</span>`).join(" ");
    bar.innerHTML = `
      <div class="custom-seed-alert">
        <span>🎯 <b>Custom Seed Lock Active:</b> Showing recommendations anchored ONLY to ${chips}</span>
        <button id="btn-clear-seeds" class="act-btn" style="border-color:#f59e0b;color:#fde68a;">✕ Clear Custom Seed &amp; Return to Full Taste</button>
      </div>`;
    document.getElementById("btn-clear-seeds").addEventListener("click", () => {
      state.customSeeds = [];
      renderSeedChips();
      fetchRecommendations(true);
    });
    return;
  }
  if (!seeds.length) {
    bar.innerHTML = "";
    return;
  }
  const tags = seeds
    .map(
      (s) =>
        `<span class="active-seed-tag" data-seed="${escapeHtml(s.name)}" title="Click to lock onto ${escapeHtml(s.name)} (${escapeHtml(s.stat)})">${escapeHtml(s.name)}</span>`
    )
    .join("");
  bar.innerHTML = `<span>Active Taste Anchors:</span> ${tags}`;
  bar.querySelectorAll("[data-seed]").forEach((el) => {
    el.addEventListener("click", () => addSeedChip(el.dataset.seed));
  });
}

function renderCards() {
  const grid = document.getElementById("cards-grid");
  grid.innerHTML = "";

  if (state.items.length === 0) {
    grid.innerHTML = `<div class="stat-card" style="grid-column:1/-1;text-align:center;padding:36px;">
      <h3>No tracks matched that filter combination</h3>
      <p class="hint" style="margin-top:6px;">Try broadening the Release Era or Vocal filter, or spin a fresh crate.</p>
    </div>`;
    return;
  }

  state.items.forEach((item, idx) => {
    const card = document.createElement("article");
    card.className = `track-card ${idx === state.currentIndex ? "playing" : ""}`;
    card.dataset.index = idx;

    const yrGenre = [item.release_year || "", item.genre || ""].filter(Boolean).join(" · ");
    const albumLine = [item.album_name || "", yrGenre].filter(Boolean).join(" — ");

    const seedsHtml = (item.seed_breakdown || [])
      .map(
        (s) =>
          `<span class="why-seed-pill" data-seed="${escapeHtml(s.name)}" title="${escapeHtml(s.stat)}">+ ${escapeHtml(s.name)}</span>`
      )
      .join("");

    let sonicStripHtml = "";
    const st = item.sonic_traits;
    if (st) {
      sonicStripHtml = `
        <div class="sonic-strip">
          <span class="sonic-tag vocal" title="Vocal smoothness: ${st.vocal_clean_score}/100 · Brightness: ${st.vocal_brightness}/100">🎤 ${escapeHtml(st.vocal_label)}</span>
          <span class="sonic-tag melody" title="Melodic pitch richness: ${st.melodic_score}/100">🎵 ${escapeHtml(st.melody_label)}</span>
          <span class="sonic-tag" title="Estimated Tempo &amp; Groove">🥁 ${st.tempo_bpm} BPM</span>
          ${st.sonic_match_pct ? `<span class="sonic-tag" title="24-D Audio Waveform Similarity">🔊 ${st.sonic_match_pct}% Sonic</span>` : ""}
        </div>`;
    }

    const appleHref = resolveAppleLink(item.apple_url);
    const spHref = item.spotify_url || `https://open.spotify.com/search/${encodeURIComponent(item.artist_name + " " + item.track_name)}`;

    card.innerHTML = `
      <div class="card-top">
        <div class="art-wrap" data-play="${idx}">
          <img src="${escapeHtml(item.artwork_url)}" alt="${escapeHtml(item.album_name)}" loading="lazy" />
          <div class="art-play-overlay">${idx === state.currentIndex && !isDeckPaused() ? "⏸" : "▶"}</div>
        </div>
        <div class="card-info">
          <div class="card-badges">
            <span class="match-badge">${item.match_pct}% Fit</span>
            <span class="fam-badge ${item.is_familiar ? "" : "new-disc"}">${escapeHtml(item.familiarity_label || (item.is_familiar ? "Familiar" : "New Discovery"))}</span>
            <span class="fan-badge">${escapeHtml(item.fan_badge)}</span>
          </div>
          <div class="card-title" data-play="${idx}" title="${escapeHtml(item.track_name)}">${escapeHtml(item.track_name)}</div>
          <div class="card-artist" data-play="${idx}" title="Click to play">${escapeHtml(item.artist_name)}</div>
          <div class="card-album" title="${escapeHtml(albumLine)}">${escapeHtml(albumLine)}</div>
        </div>
      </div>

      ${sonicStripHtml}

      <div class="why-box">
        <div>${escapeHtml(item.why_text)}</div>
        <div class="why-seeds">${seedsHtml}</div>
      </div>

      <div class="card-actions">
        <div class="vote-group">
          <div class="split-like-group">
            <button class="act-btn btn-like split-left" title="One-click Thumbs Up (L)">👍 Like</button>
            <button class="act-btn btn-like-reasons split-right" title="Optional: tag what stood out">+▾</button>
          </div>
          <button class="act-btn btn-crate" title="Star to Crate">★</button>
          <button class="act-btn btn-swap" title="Swap Song — try another track by this artist with zero penalty (S)">🔄</button>
          <button class="act-btn btn-pass" title="Pass — click to choose reason">👎 ▾</button>
        </div>
        <div class="open-group">
          <a href="${escapeHtml(appleHref)}" ${IS_APPLE_CLIENT ? "" : 'target="_blank" rel="noopener"'} class="platform-btn apple-btn" title="Open in Apple Music"></a>
          <a href="${escapeHtml(spHref)}" target="_blank" rel="noopener" class="platform-btn spotify-btn" title="Open in Spotify">SP</a>
          <a href="${escapeHtml(item.ytm_url)}" target="_blank" rel="noopener" class="platform-btn ytm-btn" title="Open in YouTube Music">▶ YTM</a>
        </div>
      </div>
    `;

    card.querySelectorAll("[data-play]").forEach((el) => {
      el.addEventListener("click", () => {
        unlockMobileAudioGesture();
        trackUiEvent("playback", "play_preview", "card", item.artist_key);
        togglePlayIndex(idx);
      });
    });
    card.querySelectorAll("[data-seed]").forEach((el) => {
      el.addEventListener("click", () => addSeedChip(el.dataset.seed));
    });

    card.querySelector(".btn-like").addEventListener("click", () => submitVote(idx, 1, card, "card"));
    card.querySelector(".btn-like-reasons").addEventListener("click", (ev) => {
      ev.stopPropagation();
      openLikeMenu(ev.currentTarget, idx, card, "card");
    });
    card.querySelector(".btn-crate").addEventListener("click", () => submitVote(idx, 2, card, "card"));
    card.querySelector(".btn-swap").addEventListener("click", () => swapTrackAtIndex(idx, card, "card"));
    card.querySelector(".btn-pass").addEventListener("click", (ev) => {
      ev.stopPropagation();
      openDislikeMenu(ev.currentTarget, idx, card, "card");
    });

    grid.appendChild(card);
  });
}

// -------------------- VOTING, ZERO-PENALTY SWAP & LIKED HUB --------------------
async function swapTrackAtIndex(idx, cardEl = null, uiSource = "card") {
  const item = state.items[idx];
  if (!item || item._swapping) return;
  item._swapping = true;

  const swapBtn = cardEl ? cardEl.querySelector(".btn-swap") : null;
  if (swapBtn) {
    swapBtn.textContent = "⏳";
    swapBtn.disabled = true;
  }

  const listenTelemetry = buildListenTelemetryForItem(item);

  try {
    const data = await postJson("/api/swap_track", {
      ...item,
      is_familiar: item.is_familiar ? 1 : 0,
      ...listenTelemetry,
      _ui_source: uiSource,
    });

    const nowIdx = state.items.indexOf(item);
    if (nowIdx < 0) return;
    if (data.replacement) {
      state.items[nowIdx] = data.replacement;
      renderCards();
      const newCard = document.querySelector(`.track-card[data-index="${nowIdx}"]`);
      if (newCard) newCard.classList.add("swapped-flash");
      if (nowIdx === state.currentIndex) {
        playIndex(nowIdx);
      } else {
        resolveYtForItem(data.replacement);
      }
    } else {
      removeItemAndAdvance(item);
    }
  } catch (err) {
    showErrorToast(`Couldn't swap ${item.artist_name}. ${err.message}`);
    renderCards();
  } finally {
    item._swapping = false;
  }
}

const DISLIKE_REASON_OPTIONS = [
  { key: "general", label: "👎 Quick Pass (General)", shortcut: "1" },
  { key: "weak_clean_vocal", label: "🎤 Vocalist / Voice / Delivery", shortcut: "2" },
  { key: "harsh_vocals", label: "👹 Too Harsh / Abrasive Vocals", shortcut: "3" },
  { key: "no_melody", label: "🎵 Weak Hook / No Memorable Melody", shortcut: "4" },
  { key: "too_slow", label: "🐢 Too Slow / Low Energy", shortcut: "5" },
  { key: "too_chaotic", label: "⚡ Too Chaotic / Overly Busy", shortcut: "6" },
  { key: "too_bluesy", label: "🪕 Too Acoustic / Rootsy / Traditional", shortcut: "7" },
  { key: "too_pop", label: "🍬 Too Pop / Soft / Commercial", shortcut: "8" },
  { key: "bad_production", label: "📻 Bad Mix / Muddy Production", shortcut: "9" },
  { key: "wrong_genre", label: "🧭 Wrong Vibe for This Lane", shortcut: "0" },
];

const LIKE_REASON_OPTIONS = [
  { key: "vocals", label: "🎤 Vocals / Flow" },
  { key: "melody_hooks", label: "🎵 Melody or hooks" },
  { key: "groove_rhythm", label: "🥁 Groove / beat" },
  { key: "guitar_riffs", label: "🎸 Instrumentation / riffs" },
  { key: "guitar_solos", label: "⚡ Lead / solo work" },
  { key: "heaviness", label: "🔨 Punch / bass / heaviness" },
  { key: "atmosphere", label: "🌫️ Atmosphere & mood" },
  { key: "songwriting", label: "🎼 Songwriting / lyrics" },
  { key: "production", label: "🎛️ Production & mix" },
  { key: "overall_sound", label: "🔥 Overall sound" },
];

let activeDislikeContext = null;
let activeLikeContext = null;

function closeDislikeMenu() {
  const menu = document.getElementById("dislike-menu");
  if (menu) menu.classList.add("hidden");
  activeDislikeContext = null;
}

function closeLikeMenu() {
  const menu = document.getElementById("like-menu");
  if (menu) menu.classList.add("hidden");
  activeLikeContext = null;
}

function openLikeMenu(anchorEl, idx, cardEl = null, uiSource = "card") {
  const menu = document.getElementById("like-menu");
  const item = state.items[idx];
  if (!menu || !item) return;

  closeDislikeMenu();
  if (activeLikeContext && activeLikeContext.anchorEl === anchorEl && !menu.classList.contains("hidden")) {
    closeLikeMenu();
    return;
  }

  const selectedSet = new Set();
  activeLikeContext = { anchorEl, idx, cardEl, uiSource, selectedSet };

  const pillsHtml = LIKE_REASON_OPTIONS.map(
    (opt) => `<button type="button" class="like-reason-pill" data-lreason="${opt.key}">${escapeHtml(opt.label)}</button>`
  ).join("");

  menu.innerHTML = `
    <div class="dislike-menu-hdr" style="color:#a7f3d0;">
      <span>What stood out on ${escapeHtml(item.artist_name)}?</span>
      <span>Optional</span>
    </div>
    <div class="like-check-grid">${pillsHtml}</div>
    <div style="display:flex;gap:6px;">
      <button type="button" class="like-menu-submit" id="btn-confirm-like">👍 Save Like</button>
      <button type="button" class="act-btn" id="btn-confirm-star" title="Save with priority ★ Star" style="padding:8px 10px;border-color:rgba(245,158,11,0.45);color:#fcd34d;">★</button>
    </div>
  `;

  menu.querySelectorAll(".like-reason-pill").forEach((pill) => {
    pill.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const rk = pill.dataset.lreason;
      if (selectedSet.has(rk)) {
        selectedSet.delete(rk);
        pill.classList.remove("selected");
      } else {
        selectedSet.add(rk);
        pill.classList.add("selected");
      }
      const btn = menu.querySelector("#btn-confirm-like");
      if (btn) btn.textContent = selectedSet.size > 0 ? `👍 Save Like (${selectedSet.size})` : "👍 Save Like";
    });
  });

  menu.querySelector("#btn-confirm-like").addEventListener("click", (ev) => {
    ev.stopPropagation();
    const chosen = Array.from(selectedSet);
    closeLikeMenu();
    submitVote(idx, 1, cardEl, uiSource, "", chosen);
  });

  menu.querySelector("#btn-confirm-star").addEventListener("click", (ev) => {
    ev.stopPropagation();
    const chosen = Array.from(selectedSet);
    closeLikeMenu();
    submitVote(idx, 2, cardEl, uiSource, "", chosen);
  });

  menu.classList.remove("hidden");
  const rect = anchorEl.getBoundingClientRect();
  const menuH = menu.offsetHeight || 270;
  const menuW = 306;
  let left = Math.min(window.innerWidth - menuW - 12, Math.max(12, rect.left - menuW / 2 + rect.width / 2));
  let top = rect.bottom + 6;
  if (top + menuH > window.innerHeight - 12) top = Math.max(12, rect.top - menuH - 6);
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
}

function openDislikeMenu(anchorEl, idx, cardEl = null, uiSource = "card") {
  const menu = document.getElementById("dislike-menu");
  const item = state.items[idx];
  if (!menu || !item) return;

  closeLikeMenu();
  if (activeDislikeContext && activeDislikeContext.anchorEl === anchorEl && !menu.classList.contains("hidden")) {
    closeDislikeMenu();
    return;
  }

  activeDislikeContext = { anchorEl, idx, cardEl, uiSource };

  const optsHtml = DISLIKE_REASON_OPTIONS.map(
    (opt) => `
      <button class="dislike-opt" data-reason="${opt.key}">
        <span>${escapeHtml(opt.label)}</span>
        <span class="key-hint">[${opt.shortcut}]</span>
      </button>`
  ).join("");

  menu.innerHTML = `
    <div class="dislike-menu-hdr">
      <span>Why pass on ${escapeHtml(item.artist_name)}?</span>
      <span>1–0 / Esc</span>
    </div>
    ${optsHtml}
  `;

  menu.querySelectorAll(".dislike-opt").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const rk = btn.dataset.reason;
      closeDislikeMenu();
      submitVote(idx, -1, cardEl, uiSource, rk);
    });
  });

  menu.classList.remove("hidden");
  const rect = anchorEl.getBoundingClientRect();
  const menuH = menu.offsetHeight || 340;
  const menuW = 286;
  let left = Math.min(window.innerWidth - menuW - 12, Math.max(12, rect.left - menuW / 2 + rect.width / 2));
  let top = rect.bottom + 6;
  if (top + menuH > window.innerHeight - 12) top = Math.max(12, rect.top - menuH - 6);
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
}

document.addEventListener("click", (ev) => {
  if (activeDislikeContext && !ev.target.closest("#dislike-menu") && !ev.target.closest(".btn-pass, #deck-pass")) {
    closeDislikeMenu();
  }
  if (activeLikeContext && !ev.target.closest("#like-menu") && !ev.target.closest(".btn-like-reasons, #deck-like-reasons")) {
    closeLikeMenu();
  }
});

async function submitVote(idx, vote, cardEl = null, uiSource = "card", dislikeReason = "", likeReasons = []) {
  const item = state.items[idx];
  if (!item || item._voting) return;
  item._voting = true;
  closeDislikeMenu();
  closeLikeMenu();

  const isArtistBlock = vote === -2;
  if (cardEl && vote >= 1) {
    cardEl.classList.add("saved-flash");
  }

  const listenTelemetry = buildListenTelemetryForItem(item);

  const flash = new Promise((r) => setTimeout(r, vote >= 1 && cardEl ? 240 : 0));
  try {
    const data = await postJson("/api/feedback", {
      entity_type: isArtistBlock ? "artist" : "track",
      entity_key: isArtistBlock ? item.artist_key : item.track_id,
      artist_key: item.artist_key,
      artist_name: item.artist_name,
      track_name: item.track_name,
      album_name: item.album_name,
      preview_url: item.preview_url,
      artwork_url: item.artwork_url,
      apple_url: item.apple_url,
      ytm_url: item.ytm_url,
      lane_id: item.lane || state.lane,
      why_text: item.why_text || "",
      fan_badge: item.fan_badge || "",
      match_pct: item.match_pct || 0,
      convergence_count: item.convergence_count || 0,
      mode: item.mode || state.mode,
      dislike_reason: dislikeReason,
      like_reasons: likeReasons,
      is_familiar: item.is_familiar ? 1 : 0,
      ...listenTelemetry,
      _ui_source: uiSource,
      vote: vote,
    });
    document.getElementById("crate-badge").textContent = `${data.liked_bands_count}`;
    await flash;
    removeItemAndAdvance(item);
  } catch (err) {
    showErrorToast(`Your vote on ${item.artist_name} wasn't saved. ${err.message}`);
    renderCards();
  } finally {
    item._voting = false;
  }
}

async function loadCrate() {
  const res = await fetch("/api/crate");
  const data = await res.json();
  state.likedBands = data.bands || [];
  state.crateItems = data.saved || [];
  document.getElementById("crate-badge").textContent = `${data.liked_bands_count || 0}`;

  document.getElementById("btn-view-bands").textContent = `🎸 Artists to Review (${state.likedBands.length})`;
  document.getElementById("btn-view-tracks").textContent = `🎵 Track List (${state.crateItems.length})`;

  renderLikedBandsGrid();
  renderCrateTrackList();
}

function renderLikedBandsGrid() {
  const grid = document.getElementById("liked-bands-grid");
  if (state.likedBands.length === 0) {
    grid.innerHTML = `<div class="stat-card" style="grid-column:1/-1;text-align:center;padding:34px;">
      <h3>No Liked Artists saved yet</h3>
      <p class="hint" style="margin-top:6px;">Hit <b>👍 Like</b> or <b>★</b> on any discovery card — the artist moves here for album review.</p>
    </div>`;
    return;
  }

  grid.innerHTML = "";
  state.likedBands.forEach((band) => {
    const card = document.createElement("div");
    card.className = "liked-band-card";

    const sonicBadges = [
      band.vocal_label ? `<span class="sonic-tag vocal">🎤 ${escapeHtml(band.vocal_label)}</span>` : "",
      band.melody_label ? `<span class="sonic-tag melody">🎵 ${escapeHtml(band.melody_label)}</span>` : "",
      band.tempo_bpm ? `<span class="sonic-tag">🥁 ${band.tempo_bpm} BPM</span>` : "",
    ]
      .filter(Boolean)
      .join("");

    const tracksHtml = (band.tracks || [])
      .map(
        (t, tIdx) => `
        <div class="liked-mini-track">
          <span style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">
            ${t.vote === 2 ? "★" : "👍"} <b>${escapeHtml(t.track_name)}</b> ${t.album_name ? `<span class="hint">· ${escapeHtml(t.album_name)}</span>` : ""}
          </span>
          <button class="act-btn btn-play-mini" data-tidx="${tIdx}">▶ Play</button>
        </div>`
      )
      .join("");

    card.innerHTML = `
      <div class="liked-band-top">
        <img src="${escapeHtml(band.artwork_url)}" alt="${escapeHtml(band.artist_name)}" />
        <div style="flex:1;min-width:0;">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <h3 style="font-size:16px;">${escapeHtml(band.artist_name)}</h3>
            <span class="fan-badge">${escapeHtml(band.fan_badge)}</span>
          </div>
          ${band.why_text ? `<div class="hint" style="margin-top:3px;">${escapeHtml(band.why_text)}</div>` : ""}
          ${sonicBadges ? `<div style="display:flex;gap:5px;flex-wrap:wrap;margin-top:6px;">${sonicBadges}</div>` : ""}
        </div>
      </div>

      <div class="liked-band-tracks">${tracksHtml}</div>

      <div class="card-actions" style="padding:8px 0 0;background:none;">
        <button class="act-btn btn-seed-band" title="Use this artist as a seed">🎯 More Like This</button>
        <div class="open-group">
          <a href="${escapeHtml(resolveAppleLink(band.apple_artist_url))}" ${IS_APPLE_CLIENT ? "" : 'target="_blank" rel="noopener"'} class="platform-btn apple-btn"> Music</a>
          <a href="${escapeHtml(band.spotify_artist_url)}" target="_blank" rel="noopener" class="platform-btn spotify-btn">Spotify</a>
          <a href="${escapeHtml(band.ytm_artist_url)}" target="_blank" rel="noopener" class="platform-btn ytm-btn">▶ YTM</a>
          <button class="act-btn btn-remove-band" title="Remove artist">✕</button>
        </div>
      </div>
    `;

    card.querySelectorAll(".btn-play-mini").forEach((b) => {
      const tr = band.tracks[parseInt(b.dataset.tidx, 10)];
      b.addEventListener("click", () => {
        unlockMobileAudioGesture();
        playStandaloneItem(tr);
      });
    });

    card.querySelector(".btn-seed-band").addEventListener("click", () => addSeedAndSpin(band.artist_name));
    card.querySelector(".btn-remove-band").addEventListener("click", async () => {
      await fetch("/api/feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ artist_key: band.artist_key, vote: "delete_band" }),
      });
      loadCrate();
    });

    grid.appendChild(card);
  });
}

function renderCrateTrackList() {
  const list = document.getElementById("crate-list");
  if (state.crateItems.length === 0) {
    list.innerHTML = `<div class="stat-card" style="text-align:center;padding:34px;"><h3>No liked tracks yet</h3></div>`;
    return;
  }
  list.innerHTML = "";
  state.crateItems.forEach((item) => {
    const row = document.createElement("div");
    row.className = "crate-row";
    row.innerHTML = `
      <div class="crate-row-left">
        <img src="${escapeHtml(item.artwork_url)}" alt="" />
        <div>
          <div style="font-weight:700;font-size:14px;">${escapeHtml(item.track_name)} ${item.vote === 2 ? "★" : "👍"}</div>
          <div class="hint">${escapeHtml(item.artist_name)} ${item.album_name ? "· " + escapeHtml(item.album_name) : ""}</div>
        </div>
      </div>
      <div class="open-group">
        <button class="act-btn btn-preview-crate">▶ Play</button>
        <a href="${escapeHtml(resolveAppleLink(item.apple_url))}" ${IS_APPLE_CLIENT ? "" : 'target="_blank" rel="noopener"'} class="platform-btn apple-btn"></a>
        <a href="${escapeHtml(item.spotify_url)}" target="_blank" rel="noopener" class="platform-btn spotify-btn">Spotify</a>
        <a href="${escapeHtml(item.ytm_url)}" target="_blank" rel="noopener" class="platform-btn ytm-btn">▶ YTM</a>
        <button class="act-btn btn-remove-crate" title="Remove track">✕</button>
      </div>
    `;
    row.querySelector(".btn-preview-crate").addEventListener("click", () => {
      unlockMobileAudioGesture();
      playStandaloneItem(item);
    });
    row.querySelector("img").addEventListener("click", () => {
      unlockMobileAudioGesture();
      playStandaloneItem(item);
    });
    row.querySelector(".btn-remove-crate").addEventListener("click", async () => {
      await fetch("/api/feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ entity_type: item.entity_type, entity_key: item.entity_key, vote: "delete" }),
      });
      loadCrate();
    });
    list.appendChild(row);
  });
}

function bindCrateExports() {
  document.getElementById("btn-export-csv").addEventListener("click", () => {
    const items = state.crateItems.length ? state.crateItems : state.items;
    if (!items.length) return;
    const rows = [["Title", "Artist", "Album", "Apple Music URL", "Spotify URL", "YouTube Music URL"]];
    items.forEach((t) => {
      rows.push([
        t.track_name || "",
        t.artist_name || "",
        t.album_name || "",
        (t.apple_url || "").replace("music://", "https://"),
        t.spotify_url || "",
        t.ytm_url || "",
      ]);
    });
    const csvContent = rows.map((r) => r.map((v) => `"${String(v).replace(/"/g, '""')}"`).join(",")).join("\n");
    downloadBlob(csvContent, "crateengine_liked.csv", "text/csv;charset=utf-8;");
  });

  document.getElementById("btn-export-m3u").addEventListener("click", () => {
    const items = state.crateItems.length ? state.crateItems : state.items;
    if (!items.length) return;
    const lines = ["#EXTM3U"];
    items.forEach((t) => {
      lines.push(`#EXTINF:30,${t.artist_name} - ${t.track_name}`);
      lines.push(t.preview_url || t.ytm_url || "");
    });
    downloadBlob(lines.join("\n"), "crateengine_liked.m3u8", "audio/x-mpegurl;charset=utf-8;");
  });

  document.getElementById("btn-push-apple").addEventListener("click", async () => {
    const items = state.crateItems.length ? state.crateItems : state.items;
    if (!items.length) return;
    const toast = document.getElementById("export-toast");
    toast.textContent = "Exporting playlist CSV…";
    toast.classList.remove("hidden");
    const res = await fetch("/api/export/apple_music", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tracks: items }),
    });
    const data = await res.json();
    toast.textContent =
      `Saved ${data.total_tracks} tracks to ${data.csv_path}` +
      (data.added_to_music_app > 0 ? ` and synced ${data.added_to_music_app} library matches into macOS Music.app!` : "!");
  });
}

function downloadBlob(content, filename, mime) {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

// -------------------- HYBRID FULL-SONG YOUTUBE + PREVIEW AUDIO DECK --------------------
const playerDeck = {
  backend: "yt",
  clipMode: "full",
  ytReady: false,
  ytPlayer: null,
  ytPlaying: false,
  ytTimer: null,
  clipStartSec: 0,
  clipEndSec: Infinity,
  activeItem: null,
  activeFallbacks: [],
  playSeq: 0,
  touchAudioUnlocked: false,
};

function unlockMobileAudioGesture() {
  if (playerDeck.touchAudioUnlocked) return;
  playerDeck.touchAudioUnlocked = true;
  try {
    if (audio.paused && !audio.src) {
      audio.muted = true;
      audio.src = "data:audio/wav;base64,UklGRigAAABXQVZFZm10IBIAAAABAAEARKwAAIhYAQACABAAAABkYXRhAgAAAAEA";
      const p = audio.play();
      if (p && p.then) {
        p.then(() => {
          audio.pause();
          audio.muted = false;
          audio.removeAttribute("src");
        }).catch(() => {
          audio.muted = false;
        });
      } else {
        audio.muted = false;
      }
    }
  } catch (_) {
    audio.muted = false;
  }
}

const listenStatsByTrack = new Map();
let listenTickerHandle = null;
let lastStopwatchTickMs = 0;

function getTrackTelemetryKey(item) {
  if (!item) return "";
  return String(item.track_id || item.entity_key || `${item.artist_key || ""}::${item.track_name || ""}`);
}

function clipModeToPlaybackMode(clipMode, backend) {
  if (backend === "audio" || clipMode === "30_apple" || clipMode === "60_start") return "timed_clip";
  if (clipMode === "full") return "full_song";
  return "intro_skipped";
}

function getOrCreateListenEntry(item) {
  const key = getTrackTelemetryKey(item);
  if (!key) return null;
  if (!listenStatsByTrack.has(key)) {
    listenStatsByTrack.set(key, {
      listenedSec: 0,
      trackDurationSec: Number(item.duration_sec || 0),
      playbackSource: "unplayed",
      playbackMode: "unplayed",
      usedVocalJump: 0,
    });
  }
  const entry = listenStatsByTrack.get(key);
  if (!entry.trackDurationSec && item.duration_sec) entry.trackDurationSec = Number(item.duration_sec);
  return entry;
}

function startListenStopwatchTicker() {
  if (listenTickerHandle) clearInterval(listenTickerHandle);
  lastStopwatchTickMs = performance.now();
  listenTickerHandle = setInterval(() => {
    const now = performance.now();
    const dtSec = Math.min(0.6, Math.max(0, (now - lastStopwatchTickMs) / 1000));
    lastStopwatchTickMs = now;
    const item = playerDeck.activeItem;
    if (!item || dtSec <= 0) return;

    const ytActivelyPlaying = playerDeck.backend === "yt" && playerDeck.ytReady && playerDeck.ytPlaying;
    const audioActivelyPlaying = playerDeck.backend === "audio" && !audio.paused && !audio.ended && audio.readyState >= 2;
    if (!ytActivelyPlaying && !audioActivelyPlaying) return;

    const entry = getOrCreateListenEntry(item);
    if (!entry) return;
    entry.listenedSec += dtSec;

    if (ytActivelyPlaying) {
      entry.playbackSource = "youtube";
      entry.playbackMode = clipModeToPlaybackMode(playerDeck.clipMode, "yt");
      const ytDur = (playerDeck.ytPlayer && playerDeck.ytPlayer.getDuration && playerDeck.ytPlayer.getDuration()) || 0;
      if (ytDur > 0) entry.trackDurationSec = Math.round(ytDur);
    } else if (audioActivelyPlaying) {
      if (entry.playbackSource !== "youtube") entry.playbackSource = "apple_preview";
      entry.playbackMode = "timed_clip";
      if (!entry.trackDurationSec) entry.trackDurationSec = Math.round(item.duration_sec || audio.duration || 30);
    }
  }, 200);
}

function buildListenTelemetryForItem(item) {
  const entry = getOrCreateListenEntry(item);
  const listenedSec = entry ? Number(entry.listenedSec.toFixed(2)) : 0;
  const fullDur = Math.round((entry && entry.trackDurationSec) || (item && item.duration_sec) || 0);
  const listenPct = fullDur > 0 && listenedSec > 0 ? Number(Math.min(100, (100 * listenedSec) / fullDur).toFixed(1)) : 0;
  const playbackSource = listenedSec > 0 && entry && entry.playbackSource !== "unplayed" ? entry.playbackSource : "unplayed";
  const playbackMode =
    listenedSec > 0 && entry && entry.playbackMode !== "unplayed"
      ? entry.playbackMode
      : clipModeToPlaybackMode(playerDeck.clipMode, playerDeck.backend);
  const usedVocalJump = entry && entry.usedVocalJump ? 1 : 0;

  return {
    listened_sec: listenedSec,
    track_duration_sec: fullDur,
    listen_pct: listenPct,
    playback_source: playbackSource,
    playback_mode: playbackMode,
    used_vocal_jump: usedVocalJump,
  };
}

window.onYouTubeIframeAPIReady = function () {
  if (playerDeck.ytPlayer) return;
  playerDeck.ytPlayer = new YT.Player("yt-player-slot", {
    width: "56",
    height: "56",
    playerVars: {
      autoplay: 0,
      controls: 0,
      disablekb: 1,
      fs: 0,
      modestbranding: 1,
      rel: 0,
      playsinline: 1,
      origin: window.location.origin,
    },
    events: {
      onReady: () => {
        playerDeck.ytReady = true;
      },
      onStateChange: onYtStateChange,
      onError: onYtError,
    },
  });
};

if (window.YT && window.YT.Player && !playerDeck.ytPlayer) {
  window.onYouTubeIframeAPIReady();
}

function isDeckPaused() {
  if (playerDeck.backend === "yt" && playerDeck.ytReady) return !playerDeck.ytPlaying;
  return audio.paused;
}

function stopAllPlayback() {
  audio.pause();
  if (playerDeck.ytReady && playerDeck.ytPlayer && playerDeck.ytPlayer.pauseVideo) {
    try {
      playerDeck.ytPlayer.pauseVideo();
    } catch (_) {}
  }
  playerDeck.ytPlaying = false;
  clearInterval(playerDeck.ytTimer);
  updatePlayUI();
}

function computeSmartWindow(durationSec, clipMode) {
  const dur = durationSec && durationSec > 60 ? durationSec : 240;
  if (clipMode === "full") return { start: 0, end: Infinity };
  if (clipMode === "60_start") return { start: 0, end: Math.min(dur, 60) };
  const winLen = clipMode === "90_skip" ? 90 : 60;
  let start = 25;
  if (dur >= 360) start = 52;
  else if (dur >= 240) start = 36;
  else if (dur >= 165) start = 24;
  else start = 12;
  if (start + winLen > dur - 5) start = Math.max(0, dur - winLen - 4);
  return { start, end: start + winLen };
}

async function resolveYtForItem(item) {
  if (item.yt_video_id) {
    return {
      video_id: item.yt_video_id,
      fallback_ids: item.yt_fallbacks || [],
      duration_sec: item.duration_sec || 240,
      ytm_url: `https://music.youtube.com/watch?v=${item.yt_video_id}`,
    };
  }
  try {
    const res = await fetch(
      `/api/yt_resolve?artist=${encodeURIComponent(item.artist_name)}&track=${encodeURIComponent(item.track_name)}`
    );
    const info = await res.json();
    if (info.video_id) {
      item.yt_video_id = info.video_id;
      item.yt_fallbacks = info.fallback_ids || [];
      if (info.duration_sec) item.duration_sec = info.duration_sec;
      if (info.ytm_url) item.ytm_url = info.ytm_url;
    }
    return info;
  } catch (_) {
    return { video_id: "" };
  }
}

function prefetchUpcomingYt(fromIdx) {
  const span = fromIdx < 0 ? 6 : 3;
  for (let offset = 1; offset <= span; offset++) {
    const target = state.items[fromIdx + offset];
    if (target && !target.yt_video_id && !target._prefetching) {
      target._prefetching = true;
      resolveYtForItem(target).finally(() => {
        target._prefetching = false;
      });
    }
  }
}

function onYtStateChange(ev) {
  if (ev.data === 1) {
    playerDeck.ytPlaying = true;
    startYtProgressTimer();
    updatePlayUI();
  } else if (ev.data === 5) {
    try {
      playerDeck.ytPlayer.playVideo();
    } catch (_) {}
  } else if (ev.data === 2) {
    playerDeck.ytPlaying = false;
    updatePlayUI();
  } else if (ev.data === 0) {
    playerDeck.ytPlaying = false;
    clearInterval(playerDeck.ytTimer);
    handleClipFinished();
  }
}

function onYtError() {
  if (playerDeck.activeFallbacks && playerDeck.activeFallbacks.length > 0) {
    const nextVid = playerDeck.activeFallbacks.shift();
    try {
      playerDeck.ytPlayer.loadVideoById({ videoId: nextVid, startSeconds: playerDeck.clipStartSec });
      return;
    } catch (_) {}
  }
  if (playerDeck.activeItem) {
    playViaAppleAudio(playerDeck.activeItem, state.currentIndex, false);
  }
}

function startYtProgressTimer() {
  clearInterval(playerDeck.ytTimer);
  const seekBar = document.getElementById("seek-bar");
  playerDeck.ytTimer = setInterval(() => {
    if (playerDeck.backend !== "yt" || !playerDeck.ytPlayer || !playerDeck.ytPlayer.getCurrentTime) return;
    const cur = playerDeck.ytPlayer.getCurrentTime() || 0;
    const totalDur = playerDeck.ytPlayer.getDuration() || (playerDeck.activeItem && playerDeck.activeItem.duration_sec) || 240;
    seekBar.max = totalDur;
    seekBar.value = cur;
    document.getElementById("time-cur").textContent = fmtTime(cur);
    const endTag = isFinite(playerDeck.clipEndSec) ? ` (→${fmtTime(Math.min(totalDur, playerDeck.clipEndSec))})` : "";
    document.getElementById("time-dur").textContent = `${fmtTime(totalDur)}${endTag}`;

    if (playerDeck.ytPlaying && isFinite(playerDeck.clipEndSec) && cur >= playerDeck.clipEndSec) {
      playerDeck.ytPlayer.pauseVideo();
      playerDeck.ytPlaying = false;
      clearInterval(playerDeck.ytTimer);
      handleClipFinished();
    }
  }, 250);
}

function handleClipFinished() {
  if (document.getElementById("chk-autoplay").checked && state.currentIndex >= 0 && state.currentIndex + 1 < state.items.length) {
    playIndex(state.currentIndex + 1);
  } else {
    updatePlayUI();
  }
}

function togglePlayIndex(idx) {
  if (idx === state.currentIndex) toggleCurrentPlayPause();
  else playIndex(idx);
}

function toggleCurrentPlayPause() {
  if (playerDeck.backend === "yt" && playerDeck.ytReady && playerDeck.ytPlayer) {
    if (playerDeck.ytPlaying) {
      playerDeck.ytPlayer.pauseVideo();
      playerDeck.ytPlaying = false;
    } else {
      playerDeck.ytPlayer.playVideo();
      playerDeck.ytPlaying = true;
    }
  } else {
    if (audio.paused) audio.play().catch(() => {});
    else audio.pause();
  }
  updatePlayUI();
}

async function playIndex(idx) {
  if (idx < 0 || idx >= state.items.length) return;
  const seq = ++playerDeck.playSeq;
  state.currentIndex = idx;
  const item = state.items[idx];
  playerDeck.activeItem = item;
  stopAllPlayback();
  updateDeckMeta(item);
  renderCards();
  prefetchUpcomingYt(idx);
  await startItemPlayback(item, idx, seq);
}

async function playStandaloneItem(item) {
  const seq = ++playerDeck.playSeq;
  state.currentIndex = -1;
  playerDeck.activeItem = item;
  stopAllPlayback();
  updateDeckMeta(item);
  await startItemPlayback(item, -1, seq);
}

async function startItemPlayback(item, idx, seq) {
  const ytWrap = document.getElementById("yt-wrap");
  const artEl = document.getElementById("player-art");

  if (playerDeck.clipMode !== "30_apple" && playerDeck.ytReady && playerDeck.ytPlayer) {
    if (item.yt_video_id) {
      playerDeck.backend = "yt";
      playerDeck.activeFallbacks = [...(item.yt_fallbacks || [])];
      const win = computeSmartWindow(item.duration_sec, playerDeck.clipMode);
      playerDeck.clipStartSec = win.start;
      playerDeck.clipEndSec = win.end;
      ytWrap.classList.remove("hidden");
      artEl.classList.add("hidden");
      updateDeckMeta(item);
      playerDeck.ytPlayer.loadVideoById({ videoId: item.yt_video_id, startSeconds: win.start });
      return;
    }

    const loadLabel = playerDeck.clipMode === "full" ? "full song" : "audio clip";
    document.getElementById("player-artist").textContent = `Loading ${loadLabel} for ${item.artist_name}…`;
    const ytInfo = await resolveYtForItem(item);
    if (seq !== playerDeck.playSeq) return;

    if (ytInfo && ytInfo.video_id) {
      playerDeck.backend = "yt";
      playerDeck.activeFallbacks = [...(ytInfo.fallback_ids || [])];
      const win = computeSmartWindow(ytInfo.duration_sec || item.duration_sec, playerDeck.clipMode);
      playerDeck.clipStartSec = win.start;
      playerDeck.clipEndSec = win.end;
      ytWrap.classList.remove("hidden");
      artEl.classList.add("hidden");
      updateDeckMeta(item);
      playerDeck.ytPlayer.loadVideoById({ videoId: ytInfo.video_id, startSeconds: win.start });
      return;
    }
  }

  ytWrap.classList.add("hidden");
  if (item.artwork_url) artEl.classList.remove("hidden");
  await playViaAppleAudio(item, idx, false);
}

async function playViaAppleAudio(item, idx, retried = false) {
  playerDeck.backend = "audio";
  document.getElementById("yt-wrap").classList.add("hidden");
  if (item.artwork_url) document.getElementById("player-art").classList.remove("hidden");
  updateDeckMeta(item);

  let url = item.preview_url;
  if (!url) {
    const r = await fetch(`/api/preview?artist=${encodeURIComponent(item.artist_name)}&track=${encodeURIComponent(item.track_name)}`);
    const fresh = await r.json();
    if (fresh.preview_url) {
      url = fresh.preview_url;
      item.preview_url = url;
    }
  }

  audio.onerror = async () => {
    if (!retried) {
      const r = await fetch(`/api/preview?artist=${encodeURIComponent(item.artist_name)}&track=${encodeURIComponent(item.track_name)}`);
      const fresh = await r.json();
      if (fresh.preview_url) {
        item.preview_url = fresh.preview_url;
        audio.onerror = null;
        audio.src = fresh.preview_url;
        audio.play().catch(() => {});
        return;
      }
    }
    if (idx >= 0) handleClipFinished();
  };

  if (!url) {
    showErrorToast(`No audio found for "${item.track_name}" by ${item.artist_name}.`);
    updatePlayUI();
    // Keep hands-free listening going, unless something else was picked in the meantime
    const seq = playerDeck.playSeq;
    setTimeout(() => {
      if (idx >= 0 && seq === playerDeck.playSeq) handleClipFinished();
    }, 2500);
    return;
  }
  audio.src = url;
  try {
    await audio.play();
  } catch (_) {}
  updatePlayUI();
}

function jumpForwardSeconds(deltaSec = 25) {
  if (playerDeck.activeItem) {
    const entry = getOrCreateListenEntry(playerDeck.activeItem);
    if (entry) entry.usedVocalJump = 1;
  }
  if (playerDeck.backend === "yt" && playerDeck.ytReady && playerDeck.ytPlayer && playerDeck.ytPlayer.getCurrentTime) {
    const cur = playerDeck.ytPlayer.getCurrentTime() || 0;
    const dur = playerDeck.ytPlayer.getDuration() || 240;
    const target = Math.min(dur - 4, cur + deltaSec);
    if (isFinite(playerDeck.clipEndSec)) playerDeck.clipEndSec = Math.max(playerDeck.clipEndSec, target + 45);
    playerDeck.ytPlayer.seekTo(target, true);
    if (!playerDeck.ytPlaying) playerDeck.ytPlayer.playVideo();
  } else if (!audio.paused || audio.src) {
    audio.currentTime = Math.min((audio.duration || 30) - 2, (audio.currentTime || 0) + 10);
  }
}

function updateDeckMeta(item) {
  const art = document.getElementById("player-art");
  if (item.artwork_url) {
    art.src = item.artwork_url;
    if (playerDeck.backend !== "yt") art.classList.remove("hidden");
  }
  document.getElementById("player-title").textContent = item.track_name;
  document.getElementById("player-artist").textContent =
    `${item.artist_name}${item.album_name ? " · " + item.album_name : ""}${item.why_text ? " — " + item.why_text : ""}`;

  const appleBtn = document.getElementById("deck-apple");
  const spBtn = document.getElementById("deck-spotify");
  const ytmBtn = document.getElementById("deck-ytm");
  appleBtn.href = resolveAppleLink(item.apple_url);
  if (!IS_APPLE_CLIENT) appleBtn.target = "_blank";
  if (spBtn) {
    spBtn.href = item.spotify_url || `https://open.spotify.com/search/${encodeURIComponent(item.artist_name + " " + item.track_name)}`;
    spBtn.classList.remove("disabled");
  }
  ytmBtn.href = item.ytm_url || "#";
  appleBtn.classList.remove("disabled");
  ytmBtn.classList.remove("disabled");
}

function updatePlayUI() {
  const paused = isDeckPaused();
  document.getElementById("btn-play-pause").textContent = paused ? "▶" : "⏸";
  document.querySelectorAll(".track-card").forEach((card) => {
    const idx = parseInt(card.dataset.index, 10);
    const overlay = card.querySelector(".art-play-overlay");
    if (idx === state.currentIndex) {
      card.classList.add("playing");
      if (overlay) overlay.textContent = paused ? "▶" : "⏸";
    } else {
      card.classList.remove("playing");
      if (overlay) overlay.textContent = "▶";
    }
  });
}

function bindPlayer() {
  const playBtn = document.getElementById("btn-play-pause");
  const prevBtn = document.getElementById("btn-prev");
  const nextBtn = document.getElementById("btn-next");
  const jumpBtn = document.getElementById("btn-jump25");
  const clipSelect = document.getElementById("clip-mode-select");
  const seekBar = document.getElementById("seek-bar");

  playBtn.addEventListener("click", (ev) => {
    unlockMobileAudioGesture();
    trackUiEvent("playback", "play_preview", ev.isTrusted ? "deck" : "keyboard");
    if (state.currentIndex === -1 && !playerDeck.activeItem && state.items.length > 0) playIndex(0);
    else toggleCurrentPlayPause();
  });

  prevBtn.addEventListener("click", (ev) => {
    unlockMobileAudioGesture();
    trackUiEvent("playback", "next_prev_track", ev.isTrusted ? "deck" : "keyboard", "prev");
    if (state.currentIndex > 0) playIndex(state.currentIndex - 1);
  });

  nextBtn.addEventListener("click", (ev) => {
    unlockMobileAudioGesture();
    trackUiEvent("playback", "next_prev_track", ev.isTrusted ? "deck" : "keyboard", "next");
    if (state.currentIndex + 1 < state.items.length) playIndex(state.currentIndex + 1);
  });

  if (jumpBtn) {
    jumpBtn.addEventListener("click", () => {
      trackUiEvent("playback", "jump_25s", "deck");
      jumpForwardSeconds(25);
    });
  }

  if (clipSelect) {
    clipSelect.addEventListener("change", () => {
      playerDeck.clipMode = clipSelect.value;
      trackUiEvent("playback", "clip_mode_change", "deck", playerDeck.clipMode);
      if (state.currentIndex >= 0) playIndex(state.currentIndex);
      else if (playerDeck.activeItem) playStandaloneItem(playerDeck.activeItem);
    });
  }

  audio.addEventListener("play", updatePlayUI);
  audio.addEventListener("pause", updatePlayUI);
  audio.addEventListener("timeupdate", () => {
    if (playerDeck.backend !== "audio") return;
    const cur = audio.currentTime || 0;
    const dur = audio.duration || 30;
    seekBar.max = dur;
    seekBar.value = cur;
    document.getElementById("time-cur").textContent = fmtTime(cur);
    document.getElementById("time-dur").textContent = fmtTime(dur);
  });

  seekBar.addEventListener("input", () => {
    const val = parseFloat(seekBar.value);
    if (playerDeck.backend === "yt" && playerDeck.ytReady && playerDeck.ytPlayer && playerDeck.ytPlayer.seekTo) {
      if (isFinite(playerDeck.clipEndSec)) playerDeck.clipEndSec = Math.max(playerDeck.clipEndSec, val + 50);
      playerDeck.ytPlayer.seekTo(val, true);
    } else {
      audio.currentTime = val;
    }
  });

  audio.addEventListener("ended", () => {
    if (playerDeck.backend === "audio") handleClipFinished();
  });

  document.getElementById("deck-like").addEventListener("click", () => {
    if (state.currentIndex >= 0) submitVote(state.currentIndex, 1, null, "deck");
  });
  const deckLikeReasons = document.getElementById("deck-like-reasons");
  if (deckLikeReasons) {
    deckLikeReasons.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (state.currentIndex >= 0) {
        const card = document.querySelector(`.track-card[data-index="${state.currentIndex}"]`);
        openLikeMenu(ev.currentTarget, state.currentIndex, card, "deck");
      }
    });
  }
  const deckSwap = document.getElementById("deck-swap");
  if (deckSwap) {
    deckSwap.addEventListener("click", () => {
      if (state.currentIndex >= 0) {
        const card = document.querySelector(`.track-card[data-index="${state.currentIndex}"]`);
        swapTrackAtIndex(state.currentIndex, card, "deck");
      }
    });
  }
  document.getElementById("deck-crate").addEventListener("click", () => {
    if (state.currentIndex >= 0) submitVote(state.currentIndex, 2, null, "deck");
  });
  document.getElementById("deck-pass").addEventListener("click", (ev) => {
    ev.stopPropagation();
    if (state.currentIndex >= 0) {
      const card = document.querySelector(`.track-card[data-index="${state.currentIndex}"]`);
      openDislikeMenu(ev.currentTarget, state.currentIndex, card, "deck");
    }
  });

  document.addEventListener("keydown", (e) => {
    if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) return;
    if (activeLikeContext) {
      if (e.key === "Escape") {
        e.preventDefault();
        closeLikeMenu();
        return;
      }
      if (e.key === "Enter") {
        e.preventDefault();
        const ctx = activeLikeContext;
        const chosen = Array.from(ctx.selectedSet || []);
        closeLikeMenu();
        submitVote(ctx.idx, 1, ctx.cardEl, "keyboard", "", chosen);
        return;
      }
    }
    if (activeDislikeContext) {
      if (e.key === "Escape") {
        e.preventDefault();
        closeDislikeMenu();
        return;
      }
      const matchedOpt = DISLIKE_REASON_OPTIONS.find((o) => o.shortcut === e.key);
      if (matchedOpt) {
        e.preventDefault();
        const ctx = activeDislikeContext;
        closeDislikeMenu();
        submitVote(ctx.idx, -1, ctx.cardEl, "keyboard", matchedOpt.key);
        return;
      }
    }
    if (e.code === "Space") {
      e.preventDefault();
      playBtn.click();
    } else if (e.code === "ArrowRight") {
      e.preventDefault();
      nextBtn.click();
    } else if (e.code === "ArrowLeft") {
      e.preventDefault();
      prevBtn.click();
    } else if (e.key === "j" || e.key === "J") {
      e.preventDefault();
      trackUiEvent("playback", "jump_25s", "keyboard");
      jumpForwardSeconds(25);
    } else if (e.key === "s" || e.key === "S") {
      e.preventDefault();
      if (state.currentIndex >= 0) {
        const card = document.querySelector(`.track-card[data-index="${state.currentIndex}"]`);
        swapTrackAtIndex(state.currentIndex, card, "keyboard");
      }
    } else if (e.key === "l" || e.key === "L") {
      if (state.currentIndex >= 0) submitVote(state.currentIndex, 1, null, "keyboard");
    } else if (e.key === "c" || e.key === "C") {
      if (state.currentIndex >= 0) submitVote(state.currentIndex, 2, null, "keyboard");
    } else if (e.key === "x" || e.key === "X") {
      if (state.currentIndex >= 0) submitVote(state.currentIndex, -1, null, "keyboard");
    }
  });
}

function bindNetworkModal() {
  const openBtn = document.getElementById("btn-open-network");
  const closeBtn = document.getElementById("btn-close-network");
  const modal = document.getElementById("network-modal");
  const bodyEl = document.getElementById("network-modal-body");
  if (!openBtn || !modal || !bodyEl) return;

  const close = () => modal.classList.add("hidden");
  closeBtn.addEventListener("click", close);
  modal.addEventListener("click", (ev) => {
    if (ev.target === modal) close();
  });

  const urlRow = (u) => `
    <div class="net-url-row">
      <code>${escapeHtml(u)}</code>
      <button type="button" class="act-btn btn-copy-url" data-url="${escapeHtml(u)}">Copy</button>
    </div>`;

  const render = (info) => {
    if (info.paired_device) {
      bodyEl.innerHTML = `<p class="hint">This device is paired. To turn access off or pair another device, use this button on the computer running CrateEngine.</p>`;
      return;
    }
    if (!info.enabled) {
      bodyEl.innerHTML = `
        <p class="hint" style="margin-bottom:14px;line-height:1.5;">
          CrateEngine is private to this computer right now. Turn on access to get a QR code for your iPad or phone.
          Only devices that scan it can get in.
        </p>
        <button type="button" class="btn-primary" data-wifi="on">Turn on iPad access</button>`;
      return;
    }
    bodyEl.innerHTML = `
      <div class="network-modal-split">
        <div class="network-qr-box">
          ${info.qr_svg || ""}
          <div class="hint" style="margin-top:6px;text-align:center;">Scan once with each iPad or phone</div>
        </div>
        <div class="network-urls-col">
          <div class="subchart-title" style="margin-top:0;">Or open this address</div>
          ${(info.ip_urls || []).map(urlRow).join("") || `<p class="hint">Make sure Wi-Fi or Ethernet is connected.</p>`}
          ${urlRow(info.bonjour_url)}
          <p class="hint" style="line-height:1.45;">These addresses contain your access code, so share them only with people you want to let in.</p>
          <div class="dislike-stat-card" style="margin-top:14px;">
            <div style="font-size:12.5px;font-weight:700;color:#fde68a;">💡 iPad / iPhone Full-Screen App Tip</div>
            <div class="hint" style="line-height:1.45;">
              Once open in Safari, tap <b>Share (↑) → Add to Home Screen</b> for a custom icon and full-screen view synced live with this computer.
            </div>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:14px;">
            <button type="button" class="act-btn" data-wifi="off">Turn off access</button>
            <button type="button" class="act-btn" data-wifi="new" title="Every device has to scan the new QR code">New code (signs out all devices)</button>
          </div>
        </div>
      </div>`;
  };

  bodyEl.addEventListener("click", async (ev) => {
    const copyBtn = ev.target.closest(".btn-copy-url");
    if (copyBtn) {
      try {
        await navigator.clipboard.writeText(copyBtn.dataset.url);
        copyBtn.textContent = "Copied ✓";
        setTimeout(() => (copyBtn.textContent = "Copy"), 1600);
      } catch (_) {}
      return;
    }
    const wifiBtn = ev.target.closest("[data-wifi]");
    if (!wifiBtn) return;
    wifiBtn.disabled = true;
    try {
      render(await postJson("/api/wifi_access", { enabled: wifiBtn.dataset.wifi !== "off", new_code: wifiBtn.dataset.wifi === "new" }));
    } catch (err) {
      showErrorToast(err.message);
      wifiBtn.disabled = false;
    }
  });

  openBtn.addEventListener("click", async () => {
    modal.classList.remove("hidden");
    try {
      render(await apiJson("/api/network_info"));
    } catch (err) {
      bodyEl.innerHTML = `<p class="hint">${escapeHtml(err.message)}</p>`;
    }
  });
}

document.addEventListener("DOMContentLoaded", init);

// ==================== ANALYTICS & ENGINE LAB RENDERER ====================
async function loadAnalytics() {
  const kpiEl = document.getElementById("analytics-kpis");
  if (!kpiEl) return;
  const res = await fetch("/api/analytics");
  const data = await res.json();
  const eh = data.engine_health || {};
  const ti = data.taste_insights || {};

  const am = eh.approval_metrics || {};
  const ov = am.overall || { approval_pct: eh.overall_hit_rate || 0, likes: eh.likes_total || 0, passes: eh.passes_total || 0 };
  const fam = am.familiar || { approval_pct: null, likes: 0, passes: 0, total: 0 };
  const unfam = am.unfamiliar || { approval_pct: null, likes: 0, passes: 0, total: 0 };

  const delta = eh.trend_delta || 0;
  const deltaSign = delta >= 0 ? `+${delta}%` : `${delta}%`;
  const deltaCls = delta >= 0 ? "trend-up" : "trend-down";

  const multiConv = (eh.convergence_calibration || []).find((x) => x.tier.startsWith("3+")) || {};
  const singleConv = (eh.convergence_calibration || []).find((x) => x.tier.startsWith("1 ")) || {};
  const convLift =
    multiConv.hit_rate && singleConv.hit_rate
      ? `${(multiConv.hit_rate - singleConv.hit_rate >= 0 ? "+" : "") + (multiConv.hit_rate - singleConv.hit_rate).toFixed(1)}%`
      : "—";

  const famDisp = fam.approval_pct !== null && fam.approval_pct !== undefined ? `${fam.approval_pct}%` : "—";
  const unfamDisp = unfam.approval_pct !== null && unfam.approval_pct !== undefined ? `${unfam.approval_pct}%` : "—";

  kpiEl.innerHTML = `
    <div class="stat-card">
      <div class="stat-val">${ov.approval_pct}%</div>
      <div class="stat-lbl">Overall Approval Rate — Taste Model (${ov.likes} 👍 / ${ov.passes} 👎)</div>
    </div>
    <div class="stat-card">
      <div class="stat-val" style="color:#fcd34d;">${famDisp}</div>
      <div class="stat-lbl">Familiar Music Approval (${fam.total > 0 ? `${fam.likes} 👍 / ${fam.passes} 👎` : "Rate familiar picks in Taste Map mode"})</div>
    </div>
    <div class="stat-card">
      <div class="stat-val" style="color:#93c5fd;">${unfamDisp}</div>
      <div class="stat-lbl">Unfamiliar Music Approval — Discovery (${unfam.likes} 👍 / ${unfam.passes} 👎)</div>
    </div>
    <div class="stat-card">
      <div class="stat-val ${deltaCls}">${eh.recent_hit_rate || 0}% <span style="font-size:15px;">(${deltaSign})</span></div>
      <div class="stat-lbl">Latest 25 vs. First 25 (${eh.early_hit_rate || 0}%) · 3+ Seed Lift ${convLift}</div>
    </div>
  `;

  const famNoteEl = document.getElementById("familiarity-note");
  if (famNoteEl) famNoteEl.textContent = am.methodology_note || "";

  renderLearningCurveSvg(eh.learning_curve || []);
  renderUiTelemetry(eh.ui_telemetry || {});
  renderListeningTelemetry(eh.listening_telemetry || {});
  renderLikeReasons(eh.like_reasons || [], eh.tagged_likes_total || 0);
  renderDislikeReasons(eh.dislike_reasons || []);

  renderWinRateBars(
    "chart-lane-winrate",
    (eh.lane_performance || []).map((l) => ({
      label: l.name,
      hit_rate: l.hit_rate,
      likes: l.likes,
      passes: l.passes,
      total: l.total,
      color: l.color,
    }))
  );

  renderWinRateBars(
    "chart-obscurity-lift",
    (eh.obscurity_calibration || []).map((o) => ({
      label: o.tier,
      hit_rate: o.hit_rate,
      likes: o.likes,
      passes: o.passes,
      total: o.total,
      color: "#10b981",
    }))
  );

  renderWinRateBars(
    "chart-convergence-lift",
    (eh.convergence_calibration || []).map((c) => ({
      label: c.tier,
      hit_rate: c.hit_rate,
      likes: c.likes,
      passes: c.passes,
      total: c.total,
      color: "#f59e0b",
    }))
  );

  renderAcousticRadarSvg(eh.acoustic_comparison || []);
  renderPlatformTimelineSvg(ti.timeline || []);
  renderShareBars("chart-taste-share", ti.taste_lanes || []);
  renderHourClockSvg(ti.hours_clock || []);
  renderOverlapBars("chart-platform-overlap", ti.platform_overlap || []);
  renderLoyaltyLists(ti.loyal_artists || [], ti.high_skip_artists || []);
  renderRecentRunsTable(eh.recent_runs || []);
}

function renderLearningCurveSvg(series) {
  const el = document.getElementById("chart-learning-curve");
  if (!series.length) {
    el.innerHTML = `<p class="hint" style="padding:20px 0;">Rate a few recommendations with 👍 or 👎 to plot your live learning curve.</p>`;
    return;
  }
  const W = 920, H = 240, padL = 44, padR = 20, padT = 18, padB = 34;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const n = series.length;
  const xAt = (i) => padL + (n === 1 ? plotW / 2 : (i / (n - 1)) * plotW);
  const yAt = (pct) => padT + plotH - (Math.max(0, Math.min(100, pct)) / 100) * plotH;

  const rollPts = series.map((d, i) => `${xAt(i).toFixed(1)},${yAt(d.rolling_hit_pct).toFixed(1)}`).join(" ");
  const cumPts = series.map((d, i) => `${xAt(i).toFixed(1)},${yAt(d.cumulative_hit_pct).toFixed(1)}`).join(" ");
  const areaPts = `${xAt(0).toFixed(1)},${(padT + plotH).toFixed(1)} ${rollPts} ${xAt(n - 1).toFixed(1)},${(padT + plotH).toFixed(1)}`;

  const gridLines = [0, 25, 50, 75, 100]
    .map((pct) => {
      const y = yAt(pct).toFixed(1);
      const dash = pct === 50 ? 'stroke-dasharray="5,5" stroke="rgba(255,255,255,0.22)"' : 'stroke="rgba(255,255,255,0.07)"';
      return `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" ${dash} />
              <text x="${padL - 8}" y="${Number(y) + 4}" text-anchor="end" fill="#9ca3af" font-size="11">${pct}%</text>`;
    })
    .join("");

  const voteDots = series
    .map((d, i) => {
      const cx = xAt(i).toFixed(1);
      const cy = yAt(d.rolling_hit_pct).toFixed(1);
      const col = d.vote ? "#10b981" : "#ef4444";
      const tickY = padT + plotH + 10;
      const tip = `#${d.index}: ${d.vote ? "👍" : "👎"} ${d.artist} — ${d.track} | Rolling 15: ${d.rolling_hit_pct}% | Cumulative: ${d.cumulative_hit_pct}%`;
      return `
        <circle cx="${cx}" cy="${tickY}" r="2.6" fill="${col}" opacity="0.85"><title>${escapeHtml(tip)}</title></circle>
        <circle cx="${cx}" cy="${cy}" r="3.2" fill="${col}" stroke="#0b0d12" stroke-width="1"><title>${escapeHtml(tip)}</title></circle>
      `;
    })
    .join("");

  el.innerHTML = `
    <svg viewBox="0 0 ${W} ${H}">
      <defs>
        <linearGradient id="rollGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#10b981" stop-opacity="0.32" />
          <stop offset="100%" stop-color="#10b981" stop-opacity="0.02" />
        </linearGradient>
      </defs>
      ${gridLines}
      <polygon points="${areaPts}" fill="url(#rollGrad)" />
      <polyline points="${cumPts}" fill="none" stroke="#f59e0b" stroke-width="2" stroke-dasharray="4,3" />
      <polyline points="${rollPts}" fill="none" stroke="#10b981" stroke-width="2.6" />
      ${voteDots}
      <text x="${padL}" y="${H - 4}" fill="#9ca3af" font-size="11">Rating #1</text>
      <text x="${W - padR}" y="${H - 4}" text-anchor="end" fill="#9ca3af" font-size="11">Rating #${n} (Latest)</text>
    </svg>`;
}

function renderWinRateBars(containerId, rows) {
  const el = document.getElementById(containerId);
  if (!el) return;
  el.innerHTML = rows
    .map((r) => {
      const hasVotes = r.total > 0 && r.hit_rate !== null;
      const pct = hasVotes ? r.hit_rate : 0;
      const rightText = hasVotes ? `${pct}% (${r.likes}👍 / ${r.passes}👎)` : "No ratings yet";
      return `
        <div class="hbar-row">
          <div class="hbar-top">
            <span>${escapeHtml(r.label)}</span>
            <span style="color:${hasVotes ? "#e2e8f0" : "#6b7280"}">${rightText}</span>
          </div>
          <div class="hbar-track">
            <div class="hbar-fill" style="width:${pct}%;background:${r.color || "#10b981"}"></div>
          </div>
        </div>`;
    })
    .join("");
}

function renderAcousticRadarSvg(traits) {
  const svgBox = document.getElementById("chart-acoustic-radar");
  const listBox = document.getElementById("table-acoustic-deltas");
  if (!svgBox || !traits.length) return;
  const size = 270, cx = size / 2, cy = size / 2, R = 92, N = traits.length;
  const pt = (idx, val100) => {
    const ang = -Math.PI / 2 + (idx * 2 * Math.PI) / N;
    const r = (Math.max(0, Math.min(100, val100)) / 100) * R;
    return [cx + r * Math.cos(ang), cy + r * Math.sin(ang)];
  };
  const rings = [25, 50, 75, 100]
    .map((lvl) => `<polygon points="${traits.map((_, i) => pt(i, lvl).map((v) => v.toFixed(1)).join(",")).join(" ")}" fill="none" stroke="rgba(255,255,255,0.09)" stroke-width="1" />`)
    .join("");
  const axes = traits
    .map((t, i) => {
      const [x, y] = pt(i, 100);
      const [lx, ly] = pt(i, 122);
      return `<line x1="${cx}" y1="${cy}" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}" stroke="rgba(255,255,255,0.12)" />
              <text x="${lx.toFixed(1)}" y="${(ly + 3).toFixed(1)}" text-anchor="middle" fill="#cbd5e1" font-size="10.5" font-weight="600">${escapeHtml(t.label.split(" ")[0])}</text>`;
    })
    .join("");
  const likedPoly = traits.map((t, i) => pt(i, t.liked_avg).map((v) => v.toFixed(1)).join(",")).join(" ");
  const passedPoly = traits.map((t, i) => pt(i, t.passed_avg).map((v) => v.toFixed(1)).join(",")).join(" ");

  svgBox.innerHTML = `
    <svg viewBox="0 0 ${size} ${size}">
      ${rings}${axes}
      <polygon points="${passedPoly}" fill="rgba(239,68,68,0.16)" stroke="#ef4444" stroke-width="2" />
      <polygon points="${likedPoly}" fill="rgba(16,185,129,0.24)" stroke="#10b981" stroke-width="2.4" />
    </svg>
    <div class="chart-legend" style="justify-content:center;margin-top:4px;">
      <span><i class="dot" style="background:#10b981"></i> 👍 Liked Avg</span>
      <span><i class="dot" style="background:#ef4444"></i> 👎 Passed Avg</span>
    </div>`;

  listBox.innerHTML = traits
    .map((t) => {
      const sign = t.delta >= 0 ? `+${t.delta}` : `${t.delta}`;
      const cls = Math.abs(t.delta) < 1.5 ? "" : t.delta > 0 ? "delta-pos" : "delta-neg";
      return `<div class="delta-row"><div><div style="font-weight:600;">${escapeHtml(t.label)}</div><div class="hint">${t.liked_avg} 👍 vs ${t.passed_avg} 👎</div></div><span class="${cls}">${sign}</span></div>`;
    })
    .join("");
}

function renderPlatformTimelineSvg(timeline) {
  const el = document.getElementById("chart-platform-timeline");
  if (!el) return;
  if (!timeline.length) {
    el.innerHTML = `<p class="hint" style="padding:18px 0;">Import Spotify, Apple Music, or YouTube history to visualize multi-year listening trends.</p>`;
    return;
  }
  const W = 540, H = 215, padL = 42, padR = 14, padT = 14, padB = 30;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const totals = timeline.map((d) => d.spotify_plays + d.apple_activity + d.youtube_plays);
  const maxTot = Math.max(10, ...totals);
  const barW = Math.min(30, (plotW / timeline.length) * 0.66);

  const bars = timeline
    .map((d, i) => {
      const cx = padL + ((i + 0.5) / timeline.length) * plotW;
      const x = cx - barW / 2;
      const hSp = (d.spotify_plays / maxTot) * plotH;
      const hAm = (d.apple_activity / maxTot) * plotH;
      const hYt = (d.youtube_plays / maxTot) * plotH;
      const ySp = padT + plotH - hSp, yAm = ySp - hAm, yYt = yAm - hYt;
      const tip = `${d.year}: Spotify ${d.spotify_plays} · Apple ${d.apple_activity} · YouTube ${d.youtube_plays}`;
      return `<g><title>${escapeHtml(tip)}</title>
        <rect x="${x.toFixed(1)}" y="${ySp.toFixed(1)}" width="${barW.toFixed(1)}" height="${hSp.toFixed(1)}" fill="#10b981" rx="1.5" />
        <rect x="${x.toFixed(1)}" y="${yAm.toFixed(1)}" width="${barW.toFixed(1)}" height="${hAm.toFixed(1)}" fill="#fa2d48" rx="1.5" />
        <rect x="${x.toFixed(1)}" y="${yYt.toFixed(1)}" width="${barW.toFixed(1)}" height="${hYt.toFixed(1)}" fill="#f59e0b" rx="1.5" />
        <text x="${cx.toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="#9ca3af" font-size="10.5">${d.year.slice(2)}'</text></g>`;
    })
    .join("");

  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}">
    <line x1="${padL}" y1="${padT + plotH}" x2="${W - padR}" y2="${padT + plotH}" stroke="rgba(255,255,255,0.12)" />
    <text x="${padL - 6}" y="${padT + 10}" text-anchor="end" fill="#9ca3af" font-size="10">${maxTot.toLocaleString()}</text>
    <text x="${padL - 6}" y="${padT + plotH}" text-anchor="end" fill="#9ca3af" font-size="10">0</text>
    ${bars}</svg>`;
}

function renderShareBars(containerId, lanes) {
  const el = document.getElementById(containerId);
  if (!el) return;
  const maxPct = Math.max(1, ...lanes.map((l) => l.share_pct));
  el.innerHTML = lanes
    .map(
      (l) => `<div class="hbar-row"><div class="hbar-top"><span>${escapeHtml(l.name)}</span><span>${l.share_pct}% <span class="hint">(${l.artist_count})</span></span></div><div class="hbar-track"><div class="hbar-fill" style="width:${(l.share_pct / maxPct) * 100}%;background:${l.color}"></div></div></div>`
    )
    .join("");
}

function renderHourClockSvg(hours) {
  const el = document.getElementById("chart-hour-clock");
  if (!el || !hours.length) return;
  const W = 380, H = 105, maxH = Math.max(1, ...hours), bw = (W - 20) / 24;
  const bars = hours
    .map((cnt, hr) => {
      const h = (cnt / maxH) * 72, x = 10 + hr * bw + 1.5, y = 82 - h;
      const lbl = hr === 0 ? "12a" : hr === 6 ? "6a" : hr === 12 ? "12p" : hr === 18 ? "6p" : "";
      return `<g><title>${hr}:00 — ${cnt} plays</title><rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${(bw - 3).toFixed(1)}" height="${Math.max(2, h).toFixed(1)}" fill="#3b82f6" rx="2" />${lbl ? `<text x="${(x + bw / 2).toFixed(1)}" y="98" text-anchor="middle" fill="#9ca3af" font-size="10">${lbl}</text>` : ""}</g>`;
    })
    .join("");
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}">${bars}</svg>`;
}

function renderOverlapBars(containerId, items) {
  const el = document.getElementById(containerId);
  if (!el) return;
  const maxC = Math.max(1, ...items.map((x) => x.count));
  el.innerHTML = items
    .slice(0, 5)
    .map(
      (it) => `<div class="hbar-row"><div class="hbar-top"><span>${escapeHtml(it.label)}</span><span>${it.count.toLocaleString()}</span></div><div class="hbar-track"><div class="hbar-fill" style="width:${(it.count / maxC) * 100}%;background:#8b5cf6"></div></div></div>`
    )
    .join("");
}

function renderLoyaltyLists(loyal, skipped) {
  const el = document.getElementById("lists-loyalty-skip");
  if (!el) return;
  const loyalHtml = loyal.length
    ? loyal.slice(0, 5).map((a) => `<div class="delta-row"><span><b>${escapeHtml(a.display_name)}</b> <span class="hint">(${a.sp_plays} plays)</span></span><span class="delta-pos">${a.completion_pct}% kept</span></div>`).join("")
    : `<p class="hint">Import timestamped Spotify history to compute completion rates.</p>`;
  const skipHtml = skipped.length
    ? skipped.slice(0, 4).map((a) => `<div class="delta-row"><span><b>${escapeHtml(a.display_name)}</b> <span class="hint">(${a.sp_skips + a.am_skips} skips)</span></span><span class="delta-neg">${a.skip_pct}% skip</span></div>`).join("")
    : `<p class="hint">No high-skip artists detected.</p>`;
  el.innerHTML = `<div class="subchart-title" style="margin-top:0;">Highest Play-Through Loyalty</div><div class="acoustic-delta-list">${loyalHtml}</div><div class="subchart-title">Highest Skip Rate</div><div class="acoustic-delta-list">${skipHtml}</div>`;
}

function renderRecentRunsTable(runs) {
  const el = document.getElementById("table-recent-runs");
  if (!el) return;
  if (!runs.length) {
    el.innerHTML = `<p class="hint">Spin a crate in Discover to log real-time engine latency &amp; convergence telemetry.</p>`;
    return;
  }
  const rows = runs
    .map(
      (r) => `<tr><td>${escapeHtml(r.created_at.replace("T", " ").replace("Z", ""))}</td><td><b>${escapeHtml(r.mode)}</b></td><td>${escapeHtml(r.lane)}</td><td>${r.obscurity}</td><td>${escapeHtml(r.vocal_pref)}</td><td>${r.returned_count}</td><td>${r.avg_match_pct}%</td><td>${r.avg_convergence} seeds</td><td>${r.latency_ms} ms</td></tr>`
    )
    .join("");
  el.innerHTML = `<table class="runs-table"><thead><tr><th>UTC Time</th><th>Mode</th><th>Sonic Lane</th><th>Underground</th><th>Vocal Profile</th><th>Tracks</th><th>Avg Fit</th><th>Avg Convergence</th><th>Latency</th></tr></thead><tbody>${rows}</tbody></table>`;
}

function renderUiTelemetry(ut) {
  const btnEl = document.getElementById("chart-ui-buttons");
  const srcEl = document.getElementById("chart-ui-sources");
  const hiEl = document.getElementById("ui-effectiveness-cards");
  const badgeEl = document.getElementById("ui-total-clicks-badge");
  if (!btnEl || !srcEl || !hiEl) return;

  const totalClicks = ut.total_clicks || 0;
  if (badgeEl) badgeEl.textContent = `${totalClicks.toLocaleString()} logged clicks`;

  const buttons = [...(ut.buttons || [])].sort((a, b) => b.clicks - a.clicks);
  const maxBtn = Math.max(1, ...buttons.map((b) => b.clicks));
  btnEl.innerHTML = buttons
    .map(
      (b) => `<div class="hbar-row"><div class="hbar-top"><span>${escapeHtml(b.label)}</span><span style="color:${b.clicks > 0 ? "#e2e8f0" : "#6b7280"}">${b.clicks.toLocaleString()} <span class="hint">(${b.share_pct}%)</span></span></div><div class="hbar-track"><div class="hbar-fill" style="width:${(b.clicks / maxBtn) * 100}%;background:${b.color}"></div></div></div>`
    )
    .join("");

  const sources = ut.sources || [];
  const totSrc = Math.max(1, sources.reduce((acc, s) => acc + s.clicks, 0));
  const maxSrc = Math.max(1, ...sources.map((s) => s.clicks));
  srcEl.innerHTML = sources
    .map(
      (s) => `<div class="hbar-row"><div class="hbar-top"><span>${escapeHtml(s.source)}</span><span>${s.clicks.toLocaleString()} <span class="hint">(${((100 * s.clicks) / totSrc).toFixed(1)}%)</span></span></div><div class="hbar-track"><div class="hbar-fill" style="width:${(s.clicks / maxSrc) * 100}%;background:#3b82f6"></div></div></div>`
    )
    .join("");

  const appleClicks = (ut.buttons || []).find((b) => b.action === "open_apple_music")?.clicks || 0;
  const spClicks = (ut.buttons || []).find((b) => b.action === "open_spotify")?.clicks || 0;
  const ytmClicks = (ut.buttons || []).find((b) => b.action === "open_ytm")?.clicks || 0;
  const jumpClicks = (ut.buttons || []).find((b) => b.action === "jump_25s")?.clicks || 0;
  const unusedCount = buttons.filter((b) => b.clicks === 0).length;
  const sd = ut.swap_diagnostics || { tested_bands: 0, rescued_bands: 0, subsequently_disliked_bands: 0, awaiting_eval_bands: 0, rescue_rate_pct: 0, avg_swaps_before_like: 0 };

  hiEl.innerHTML = `
    <div class="delta-row">
      <div><div style="font-weight:600;">🔄 Chronological Swap Rescue Rate</div><div class="hint">Positive rating strictly <i>after</i> a neutral swap (${sd.rescued_bands} of ${sd.tested_bands} swapped artists)</div></div>
      <span class="delta-pos">${sd.rescue_rate_pct}%</span>
    </div>
    <div class="delta-row">
      <div><div style="font-weight:600;">Swapped Artist Outcomes</div><div class="hint">Chronological post-swap breakdown</div></div>
      <span style="font-size:12px;"><b class="delta-pos">${sd.rescued_bands}</b> rescued · <b class="delta-neg">${sd.subsequently_disliked_bands}</b> disliked · <b>${sd.awaiting_eval_bands}</b> awaiting</span>
    </div>
    <div class="delta-row">
      <div><div style="font-weight:600;">Avg Swaps Before Positive Rating</div><div class="hint">Among rescued artists</div></div>
      <span><b>${sd.avg_swaps_before_like}</b> swaps</span>
    </div>
    <div class="delta-row">
      <div><div style="font-weight:600;">Handoffs · +25s Jumps · Untouched Controls</div><div class="hint">Service launches &amp; 0-click buttons</div></div>
      <span style="font-size:12px;"><b>${appleClicks}</b>  · <b>${spClicks}</b> SP · <b>${ytmClicks}</b> YTM · <b>${jumpClicks}</b> jumps · <b>${unusedCount}</b> unused</span>
    </div>`;
}

function renderListeningTelemetry(lt) {
  const wrap = document.getElementById("chart-listening-telemetry");
  const badge = document.getElementById("listen-tracked-badge");
  if (!wrap) return;
  const tracked = lt.tracked_ratings || 0;
  if (badge) badge.textContent = `${tracked} tracked actions`;

  const sources = lt.sources || [];
  const maxSrc = Math.max(1, ...sources.map((s) => s.count));
  const srcBars = sources
    .map((s) => `<div class="hbar-row"><div class="hbar-top"><span>${escapeHtml(s.label)}</span><span>${s.count}</span></div><div class="hbar-track"><div class="hbar-fill" style="width:${(s.count / maxSrc) * 100}%;background:#3b82f6"></div></div></div>`)
    .join("");

  const modes = lt.modes || [];
  const maxMode = Math.max(1, ...modes.map((m) => m.count));
  const modeBars = modes
    .map((m) => `<div class="hbar-row"><div class="hbar-top"><span>${escapeHtml(m.label)}</span><span>${m.count}</span></div><div class="hbar-track"><div class="hbar-fill" style="width:${(m.count / maxMode) * 100}%;background:#8b5cf6"></div></div></div>`)
    .join("");

  wrap.innerHTML = `
    <div class="dislike-stat-card" style="padding:13px 15px;">
      <div class="subchart-title" style="margin-top:0;">Avg Heard Duration Before Decision</div>
      <div class="acoustic-delta-list" style="margin-top:6px;">
        <div class="delta-row"><span>Before <b>👍 Like</b></span><span class="delta-pos">${fmtTime(lt.avg_like_sec || 0)} <span class="hint">(${lt.avg_like_pct || 0}%)</span></span></div>
        <div class="delta-row"><span>Before <b>👎 Pass</b></span><span class="delta-neg">${fmtTime(lt.avg_pass_sec || 0)} <span class="hint">(${lt.avg_pass_pct || 0}%)</span></span></div>
        <div class="delta-row"><span>Before <b>🔄 Swap Song</b></span><span>${fmtTime(lt.avg_swap_sec || 0)} <span class="hint">(${lt.avg_swap_pct || 0}%)</span></span></div>
        <div class="delta-row"><span>Used <b>+25s 🎤 Jump</b></span><span><b>${lt.vocal_jump_count || 0}</b> <span class="hint">(${lt.vocal_jump_pct || 0}%)</span></span></div>
      </div>
      <div class="hint" style="margin-top:8px;font-size:11.5px;">Analytics-only: listening duration never alters rating weight.</div>
    </div>
    <div class="dislike-stat-card" style="padding:13px 15px;"><div class="subchart-title" style="margin-top:0;">Playback Source Split</div><div class="bars-stack" style="margin-top:8px;">${srcBars}</div></div>
    <div class="dislike-stat-card" style="padding:13px 15px;"><div class="subchart-title" style="margin-top:0;">Playback Mode Split</div><div class="bars-stack" style="margin-top:8px;">${modeBars}</div></div>`;
}

function renderLikeReasons(reasons, taggedTotal = 0) {
  const el = document.getElementById("chart-like-reasons");
  if (!el) return;
  const maxC = Math.max(1, ...reasons.map((r) => r.count));
  const noteHtml =
    taggedTotal === 0
      ? `<p class="hint" style="margin-bottom:8px;">Click <b>+▾</b> next to <b>👍 Like</b> to tag what stood out (optional multi-select).</p>`
      : `<p class="hint" style="margin-bottom:8px;">Across <b>${taggedTotal}</b> tagged positive ratings:</p>`;
  el.innerHTML =
    noteHtml +
    reasons
      .map(
        (r) => `<div class="hbar-row"><div class="hbar-top"><span>${escapeHtml(r.label)}</span><span style="color:${r.count > 0 ? "#a7f3d0" : "#6b7280"}">${r.count} <span class="hint">(${r.share_pct}%)</span></span></div><div class="hbar-track"><div class="hbar-fill" style="width:${(r.count / maxC) * 100}%;background:${r.count > 0 ? "#10b981" : "transparent"}"></div></div></div>`
      )
      .join("");
}

function renderDislikeReasons(reasons) {
  const el = document.getElementById("chart-dislike-reasons");
  if (!el) return;
  const maxC = Math.max(1, ...reasons.map((r) => r.count));
  el.innerHTML = reasons
    .map((r) => {
      const multBadge =
        r.active_multiplier !== null && r.active_multiplier !== undefined
          ? `<span class="fan-badge" style="font-size:10.5px;">Active ${r.active_multiplier}x · ${r.trait_approval_pct}% approval</span>`
          : "";
      return `<div class="dislike-stat-card"><div class="hbar-top" style="gap:8px;flex-wrap:wrap;"><span>${escapeHtml(r.label)}</span><span style="display:inline-flex;align-items:center;gap:6px;">${multBadge}<span style="color:${r.count > 0 ? "#fca5a5" : "#6b7280"}">${r.count} <span class="hint">(${r.share_pct}%)</span></span></span></div><div class="hbar-track"><div class="hbar-fill" style="width:${(r.count / maxC) * 100}%;background:${r.count > 0 ? "#ef4444" : "transparent"}"></div></div><div class="hint" style="font-size:11.5px;">${escapeHtml(r.effect)}</div></div>`;
    })
    .join("");
}
