/* MediaDrop Frontend Application — Zero-build Vanilla JS (Netlify Drop Ready) */
(() => {
  "use strict";

  const STORAGE_KEYS = {
    API_URL: "mediadrop_api_url",
    THEME: "mediadrop_theme",
    HISTORY: "mediadrop_history",
    COOKIES_BROWSER: "mediadrop_cookies_browser",
  };

  const DEFAULT_VIDEO_QUALITIES = [
    { id: "best", label: "Best Available", badge: "AUTO", filesize_label: "" },
    { id: "2160", label: "2160p", badge: "4K", filesize_label: "" },
    { id: "1440", label: "1440p", badge: "2K", filesize_label: "" },
    { id: "1080", label: "1080p", badge: "HD", filesize_label: "" },
    { id: "720", label: "720p", badge: "HD", filesize_label: "" },
    { id: "480", label: "480p", badge: "SD", filesize_label: "" },
    { id: "360", label: "360p", badge: "SD", filesize_label: "" },
  ];

  const DEFAULT_AUDIO_BITRATES = [
    { id: "320", label: "320 kbps", badge: "STUDIO" },
    { id: "256", label: "256 kbps", badge: "HIGH" },
    { id: "192", label: "192 kbps", badge: "RECOMMENDED" },
    { id: "128", label: "128 kbps", badge: "STANDARD" },
    { id: "96", label: "96 kbps", badge: "COMPACT" },
  ];

  const OFFLINE_BROWSER_FORMATS = [
    { id: "png", label: "PNG", ext: "png", mime: "image/png", category: "Popular", lossy: false, supports_alpha: true, description: "Lossless with full transparency (Offline Browser)" },
    { id: "jpg", label: "JPG / JPEG", ext: "jpg", mime: "image/jpeg", category: "Popular", lossy: true, supports_alpha: false, description: "Universal compressed photo format (Offline Browser)" },
    { id: "webp", label: "WebP", ext: "webp", mime: "image/webp", category: "Popular", lossy: true, supports_alpha: true, description: "Modern web format with smaller file sizes (Offline Browser)" },
    { id: "bmp", label: "BMP", ext: "bmp", mime: "image/bmp", category: "Print & Design", lossy: false, supports_alpha: false, description: "Uncompressed Windows bitmap (Offline Browser)" },
    { id: "ico", label: "ICO (Favicon)", ext: "ico", mime: "image/x-icon", category: "Icons & Docs", lossy: false, supports_alpha: true, description: "Windows & browser favicon up to 256×256 (Offline Browser)" },
    { id: "svg", label: "SVG", ext: "svg", mime: "image/svg+xml", category: "Icons & Docs", lossy: false, supports_alpha: true, description: "Scalable Vector Graphics container (Offline Browser)" },
  ];

  const QUICK_FORMAT_IDS = ["png", "jpg", "webp", "avif", "gif", "ico", "pdf", "svg"];

  // ---------------------------------------------------------------------------
  // Application State
  // ---------------------------------------------------------------------------
  const state = {
    activeTab: "video", // "video" | "audio" | "image"
    apiBase: "",
    backendOnline: false,
    serverlessMode: false,
    allowBrowserCookies: false,
    engineInfo: null,

    // Platform Auth / Cookies (opt-in)
    cookiesBrowser: "",
    cookiesTxt: "",
    cookiesFilename: "",

    // Video / Audio
    inspectedMedia: null,
    videoQualities: [...DEFAULT_VIDEO_QUALITIES],
    selectedVideoQuality: "best",
    selectedAudioBitrate: "192",
    activeJobId: null,
    pollTimer: null,

    // Image
    imageSourceMode: "url", // "url" | "file"
    availableFormats: [...OFFLINE_BROWSER_FORMATS],
    selectedImageFormat: "png",
    extractedImages: [],
    selectedImageUrls: new Set(),
    localFiles: [],

    // History
    history: [],
  };

  // ---------------------------------------------------------------------------
  // DOM Helpers
  // ---------------------------------------------------------------------------
  const $ = (id) => document.getElementById(id);

  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "";
    const units = ["B", "KB", "MB", "GB"];
    let val = Number(bytes);
    for (const u of units) {
      if (val < 1024 || u === units[units.length - 1]) {
        return `${val.toFixed(val >= 100 || u === "B" ? 0 : 1)} ${u}`;
      }
      val /= 1024;
    }
    return `${val.toFixed(1)} GB`;
  }

  function formatNumber(n) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return "";
    return new Intl.NumberFormat().format(Number(n));
  }

  function apiUrl(path) {
    return `${state.apiBase}${path}`;
  }

  function normalizeBaseUrl(raw) {
    return (raw || "").trim().replace(/\/+$/, "");
  }

  function showToast(message, type = "info") {
    const container = $("toast-container");
    if (!container) return;
    const colors = {
      success: "border-emerald-500/40 bg-emerald-950/90 text-emerald-100",
      error: "border-rose-500/40 bg-rose-950/90 text-rose-100",
      warning: "border-amber-500/40 bg-amber-950/90 text-amber-100",
      info: "border-indigo-500/40 bg-slate-900/95 text-slate-100",
    };
    const toast = document.createElement("div");
    toast.className = `pointer-events-auto rounded-2xl border px-4 py-3 text-xs sm:text-sm font-medium shadow-xl backdrop-blur-md animate-fade-up flex items-start gap-2.5 ${colors[type] || colors.info}`;

    const textEl = document.createElement("span");
    textEl.className = "flex-1 leading-snug";
    textEl.textContent = message;

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "opacity-70 hover:opacity-100 text-xs font-bold pl-1";
    closeBtn.textContent = "✕";
    closeBtn.addEventListener("click", () => toast.remove());

    toast.append(textEl, closeBtn);
    container.appendChild(toast);

    setTimeout(() => {
      toast.style.opacity = "0";
      toast.style.transition = "opacity 0.25s ease";
      setTimeout(() => toast.remove(), 260);
    }, type === "error" ? 6000 : 3800);
  }

  function triggerBlobDownload(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 15000);
  }

  function triggerUrlDownload(href, filename) {
    const a = document.createElement("a");
    a.href = href;
    if (filename) a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  function parseFilenameFromHeaders(headers, fallback) {
    const xName = headers.get("X-File-Name");
    if (xName) {
      try {
        return decodeURIComponent(xName);
      } catch {
        return xName;
      }
    }
    const cd = headers.get("Content-Disposition") || "";
    const utf8Match = cd.match(/filename\*=UTF-8''([^;\n]+)/i);
    if (utf8Match) {
      try {
        return decodeURIComponent(utf8Match[1]);
      } catch {
        return utf8Match[1];
      }
    }
    const asciiMatch = cd.match(/filename="([^"]+)"/i);
    if (asciiMatch) return asciiMatch[1];
    return fallback;
  }

  function stripExt(name) {
    return (name || "image").replace(/\.[a-z0-9]{1,6}$/i, "") || "image";
  }

  // ---------------------------------------------------------------------------
  // Theme Handling
  // ---------------------------------------------------------------------------
  function initTheme() {
    const saved = localStorage.getItem(STORAGE_KEYS.THEME);
    const useDark = saved ? saved === "dark" : true;
    document.documentElement.classList.toggle("dark", useDark);

    $("theme-toggle-btn").addEventListener("click", () => {
      const isDark = document.documentElement.classList.toggle("dark");
      localStorage.setItem(STORAGE_KEYS.THEME, isDark ? "dark" : "light");
    });
  }

  // ---------------------------------------------------------------------------
  // API Configuration & Health Checking
  // ---------------------------------------------------------------------------
  function resolveInitialApiBase() {
    const params = new URLSearchParams(window.location.search);
    const fromQuery = params.get("api");
    if (fromQuery) {
      const cleaned = normalizeBaseUrl(fromQuery);
      localStorage.setItem(STORAGE_KEYS.API_URL, cleaned);
      return cleaned;
    }
    const fromStorage = localStorage.getItem(STORAGE_KEYS.API_URL);
    if (fromStorage !== null && fromStorage !== "") {
      return normalizeBaseUrl(fromStorage);
    }
    const fromConfig = window.MEDIADROP_CONFIG && window.MEDIADROP_CONFIG.API_BASE_URL;
    if (fromConfig) {
      return normalizeBaseUrl(fromConfig);
    }
    return "";
  }

  async function probeBackend(baseUrl) {
    const target = `${normalizeBaseUrl(baseUrl)}/api/health`;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 6000);
    try {
      const resp = await fetch(target, { signal: controller.signal });
      clearTimeout(timer);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (data && data.status === "ok") return data;
      throw new Error("Invalid health payload");
    } catch (err) {
      clearTimeout(timer);
      throw err;
    }
  }

  async function checkBackendHealth() {
    const dot = $("backend-status-dot");
    const label = $("backend-status-label");
    dot.className = "w-2 h-2 rounded-full bg-amber-400 animate-pulse";
    label.textContent = "Connecting...";

    try {
      const data = await probeBackend(state.apiBase);
      state.backendOnline = true;
      state.serverlessMode = Boolean(data.serverless);
      state.allowBrowserCookies = Boolean(data.allow_browser_cookies);
      state.engineInfo = data.engine || null;
      if (Array.isArray(data.image_formats) && data.image_formats.length > 0) {
        state.availableFormats = data.image_formats;
      }

      dot.className = "w-2 h-2 rounded-full bg-emerald-400";
      const ver = data.engine?.yt_dlp_version ? `yt-dlp ${data.engine.yt_dlp_version}` : "Connected";
      label.textContent = state.serverlessMode ? `Vercel Serverless · ${ver}` : `Backend Online · ${ver}`;
      $("offline-banner").classList.add("hidden");

      const badge = $("image-engine-mode-badge");
      badge.textContent = `Python Engine · ${state.availableFormats.length} Formats Ready`;
      badge.className =
        "inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-[11px] font-mono font-medium bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border border-emerald-500/20 w-fit";
    } catch {
      state.backendOnline = false;
      state.serverlessMode = false;
      state.allowBrowserCookies = false;
      state.engineInfo = null;
      state.availableFormats = [...OFFLINE_BROWSER_FORMATS];

      dot.className = "w-2 h-2 rounded-full bg-amber-400";
      label.textContent = "Backend Offline · Setup";
      $("offline-banner").classList.remove("hidden");

      const badge = $("image-engine-mode-badge");
      badge.textContent = `Browser Offline Mode · ${OFFLINE_BROWSER_FORMATS.length} Local Formats`;
      badge.className =
        "inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-[11px] font-mono font-medium bg-amber-500/10 text-amber-700 dark:text-amber-300 border border-amber-500/25 w-fit";
    }

    syncAuthUi();
    renderFormatControls();
  }

  function initBackendModal() {
    const modal = $("backend-modal");
    const input = $("backend-url-input");
    const resultEl = $("backend-test-result");

    const openModal = () => {
      input.value = state.apiBase;
      resultEl.classList.add("hidden");
      modal.classList.remove("hidden");
      input.focus();
    };

    const closeModal = () => modal.classList.add("hidden");

    $("backend-status-btn").addEventListener("click", openModal);
    $("offline-banner-connect-btn").addEventListener("click", openModal);
    $("backend-modal-close").addEventListener("click", closeModal);
    modal.addEventListener("click", (e) => {
      if (e.target === modal) closeModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !modal.classList.contains("hidden")) closeModal();
    });

    $("backend-test-btn").addEventListener("click", async () => {
      const candidate = normalizeBaseUrl(input.value);
      resultEl.className = "rounded-xl p-3 text-xs font-mono bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300";
      resultEl.textContent = "Testing connection...";
      resultEl.classList.remove("hidden");
      try {
        const data = await probeBackend(candidate);
        resultEl.className = "rounded-xl p-3 text-xs font-mono bg-emerald-500/15 border border-emerald-500/30 text-emerald-700 dark:text-emerald-300";
        resultEl.textContent = `✓ Connected! yt-dlp ${data.engine?.yt_dlp_version || "?"} · FFmpeg ${data.engine?.ffmpeg_available ? "OK" : "Missing"} · ${data.image_format_count || 0} image formats`;
      } catch (err) {
        resultEl.className = "rounded-xl p-3 text-xs font-mono bg-rose-500/15 border border-rose-500/30 text-rose-700 dark:text-rose-300";
        resultEl.textContent = `✕ Could not reach ${candidate || "same-origin"}/api/health (${err.message}). Make sure your Python server is running and HTTPS/CORS is enabled.`;
      }
    });

    $("backend-save-btn").addEventListener("click", async () => {
      const val = normalizeBaseUrl(input.value);
      state.apiBase = val;
      if (val) {
        localStorage.setItem(STORAGE_KEYS.API_URL, val);
      } else {
        localStorage.removeItem(STORAGE_KEYS.API_URL);
      }
      closeModal();
      await checkBackendHealth();
      if (state.backendOnline) {
        showToast("Connected to Python yt-dlp backend!", "success");
      } else {
        showToast("Saved URL, but backend did not respond yet.", "warning");
      }
    });

    $("backend-reset-btn").addEventListener("click", async () => {
      localStorage.removeItem(STORAGE_KEYS.API_URL);
      state.apiBase = normalizeBaseUrl(window.MEDIADROP_CONFIG?.API_BASE_URL || "");
      input.value = state.apiBase;
      resultEl.classList.add("hidden");
      await checkBackendHealth();
      showToast("Reset backend URL to automatic detection.", "info");
    });
  }

  // ---------------------------------------------------------------------------
  // Tab Switching
  // ---------------------------------------------------------------------------
  function setActiveTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      const isSelected = btn.dataset.tab === tab;
      btn.setAttribute("aria-selected", String(isSelected));
      btn.className = isSelected
        ? "tab-btn tab-active flex items-center justify-center gap-2 py-3 px-3 rounded-2xl text-xs sm:text-sm font-semibold transition-all"
        : "tab-btn tab-inactive flex items-center justify-center gap-2 py-3 px-3 rounded-2xl text-xs sm:text-sm font-semibold transition-all";
    });

    const isMediaTab = tab === "video" || tab === "audio";
    $("media-shared-section").classList.toggle("hidden", !isMediaTab);
    $("panel-video").classList.toggle("hidden", tab !== "video");
    $("panel-audio").classList.toggle("hidden", tab !== "audio");
    $("panel-image").classList.toggle("hidden", tab !== "image");
    if (!isMediaTab) {
      $("job-progress-card").classList.add("hidden");
    } else if (state.activeJobId) {
      $("job-progress-card").classList.remove("hidden");
    }
  }

  function initTabs() {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => setActiveTab(btn.dataset.tab));
    });
    setActiveTab("video");
  }

  // ---------------------------------------------------------------------------
  // Video & Audio Quality Selectors
  // ---------------------------------------------------------------------------
  function renderVideoQualities() {
    const grid = $("video-quality-grid");
    grid.innerHTML = "";
    state.videoQualities.forEach((q) => {
      const active = state.selectedVideoQuality === q.id;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = active
        ? "p-3 rounded-2xl border-2 border-indigo-500 bg-indigo-500/10 text-left transition-all shadow-sm"
        : "p-3 rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-surface-950/70 hover:border-indigo-400/70 text-left transition-all";

      const topRow = document.createElement("div");
      topRow.className = "flex items-center justify-between gap-1";

      const lbl = document.createElement("span");
      lbl.className = "text-xs sm:text-sm font-bold text-slate-900 dark:text-white";
      lbl.textContent = q.label;

      const badge = document.createElement("span");
      badge.className = active
        ? "px-1.5 py-0.5 rounded text-[10px] font-mono font-bold bg-indigo-500 text-white"
        : "px-1.5 py-0.5 rounded text-[10px] font-mono font-semibold bg-slate-100 dark:bg-slate-800 text-slate-500 dark:text-slate-400";
      badge.textContent = q.badge || "MP4";

      topRow.append(lbl, badge);
      btn.appendChild(topRow);

      if (q.filesize_label) {
        const sz = document.createElement("div");
        sz.className = "mt-1 text-[11px] font-mono text-slate-500 dark:text-slate-400";
        sz.textContent = `~${q.filesize_label}`;
        btn.appendChild(sz);
      }

      btn.addEventListener("click", () => {
        state.selectedVideoQuality = q.id;
        renderVideoQualities();
      });
      grid.appendChild(btn);
    });
  }

  function renderAudioBitrates() {
    const grid = $("audio-bitrate-grid");
    grid.innerHTML = "";
    DEFAULT_AUDIO_BITRATES.forEach((b) => {
      const active = state.selectedAudioBitrate === b.id;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = active
        ? "p-3 rounded-2xl border-2 border-emerald-500 bg-emerald-500/10 text-left transition-all shadow-sm"
        : "p-3 rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-surface-950/70 hover:border-emerald-400/70 text-left transition-all";

      const lbl = document.createElement("div");
      lbl.className = "text-xs sm:text-sm font-bold text-slate-900 dark:text-white";
      lbl.textContent = b.label;

      const badge = document.createElement("div");
      badge.className = active
        ? "mt-1 text-[10px] font-mono font-bold text-emerald-600 dark:text-emerald-300"
        : "mt-1 text-[10px] font-mono text-slate-400";
      badge.textContent = b.badge;

      btn.append(lbl, badge);
      btn.addEventListener("click", () => {
        state.selectedAudioBitrate = b.id;
        renderAudioBitrates();
      });
      grid.appendChild(btn);
    });
  }

  // ---------------------------------------------------------------------------
  // Media Inspection & Download (MP4 / MP3 via yt-dlp)
  // ---------------------------------------------------------------------------
  function ensureBackendConnected() {
    if (!state.backendOnline) {
      showToast("Connect your Python yt-dlp backend first to download videos/audio.", "warning");
      $("backend-modal").classList.remove("hidden");
      return false;
    }
    return true;
  }

  function getAuthPayload() {
    const out = {};
    if (state.cookiesTxt) {
      out.cookies_txt = state.cookiesTxt;
    } else if (state.cookiesBrowser && state.allowBrowserCookies) {
      out.cookies_from_browser = state.cookiesBrowser;
    }
    return out;
  }

  function syncAuthUi() {
    const sel = $("auth-browser-select");
    const hint = $("auth-browser-hint");
    const fileStatus = $("auth-cookies-status");
    const toggleLabel = $("auth-toggle-label");
    const clearBtn = $("auth-clear-btn");

    if (sel) {
      sel.disabled = !state.allowBrowserCookies;
      sel.value = state.allowBrowserCookies ? state.cookiesBrowser : "";
      if (!state.allowBrowserCookies) {
        hint.textContent = "Only available when running backend locally; upload cookies.txt on cloud hosts.";
      } else {
        hint.textContent = "Pick the browser where you are signed into YouTube / Instagram / X.";
      }
    }

    if (fileStatus) {
      if (state.cookiesTxt) {
        fileStatus.textContent = `Loaded: ${state.cookiesFilename || "cookies.txt"}`;
        fileStatus.className = "text-[10px] font-mono font-semibold text-emerald-600 dark:text-emerald-400";
      } else {
        fileStatus.textContent = "Not loaded";
        fileStatus.className = "text-[10px] font-mono text-slate-400";
      }
    }

    const activeBrowser = state.allowBrowserCookies ? state.cookiesBrowser : "";
    const hasAuth = Boolean(state.cookiesTxt || activeBrowser);
    if (clearBtn) clearBtn.classList.toggle("hidden", !hasAuth);

    if (toggleLabel) {
      if (state.cookiesTxt) {
        toggleLabel.textContent = `Auth: ${state.cookiesFilename || "cookies.txt"}`;
      } else if (activeBrowser) {
        const pretty = activeBrowser.charAt(0).toUpperCase() + activeBrowser.slice(1);
        toggleLabel.textContent = `Auth: ${pretty} cookies`;
      } else {
        toggleLabel.textContent = "Platform Cookies / Auth";
      }
    }
  }

  function initAuthControls() {
    const savedBrowser = localStorage.getItem(STORAGE_KEYS.COOKIES_BROWSER) || "";
    state.cookiesBrowser = savedBrowser;

    $("auth-toggle-btn").addEventListener("click", () => {
      $("auth-panel").classList.toggle("hidden");
    });

    $("auth-browser-select").addEventListener("change", (e) => {
      state.cookiesBrowser = e.target.value;
      if (state.cookiesBrowser) {
        localStorage.setItem(STORAGE_KEYS.COOKIES_BROWSER, state.cookiesBrowser);
        showToast(`Using ${state.cookiesBrowser} browser cookies for yt-dlp.`, "info");
      } else {
        localStorage.removeItem(STORAGE_KEYS.COOKIES_BROWSER);
      }
      syncAuthUi();
    });

    $("auth-cookies-file").addEventListener("change", async (e) => {
      const file = e.target.files && e.target.files[0];
      if (!file) return;
      if (file.size > 512 * 1024) {
        showToast("cookies.txt file is too large (max 512 KB).", "error");
        e.target.value = "";
        return;
      }
      try {
        state.cookiesTxt = await file.text();
        state.cookiesFilename = file.name;
        syncAuthUi();
        showToast(`Loaded ${file.name} for this session.`, "success");
      } catch {
        showToast("Could not read cookies.txt file.", "error");
      }
    });

    $("auth-clear-btn").addEventListener("click", () => {
      state.cookiesBrowser = "";
      state.cookiesTxt = "";
      state.cookiesFilename = "";
      localStorage.removeItem(STORAGE_KEYS.COOKIES_BROWSER);
      $("auth-cookies-file").value = "";
      syncAuthUi();
      showToast("Cleared platform cookies.", "info");
    });

    $("job-auth-action-btn").addEventListener("click", () => {
      $("auth-panel").classList.remove("hidden");
      $("auth-panel").scrollIntoView({ behavior: "smooth", block: "center" });
    });

    syncAuthUi();
  }

  async function inspectMedia() {
    const url = $("media-url-input").value.trim();
    if (!url) {
      showToast("Paste a YouTube, Instagram, X, Facebook, or video URL first.", "warning");
      $("media-url-input").focus();
      return;
    }
    if (!ensureBackendConnected()) return;

    const btn = $("media-inspect-btn");
    const origHtml = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = `<span class="w-4 h-4 rounded-full border-2 border-current border-t-transparent animate-spin"></span><span>Inspecting...</span>`;

    try {
      const resp = await fetch(apiUrl("/api/inspect"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url, ...getAuthPayload() }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);

      state.inspectedMedia = data;
      renderMediaPreview(data);

      if (Array.isArray(data.video_qualities) && data.video_qualities.length > 0) {
        state.videoQualities = data.video_qualities;
        if (!state.videoQualities.some((q) => q.id === state.selectedVideoQuality)) {
          state.selectedVideoQuality = "best";
        }
        renderVideoQualities();
      }
      showToast(`Loaded "${data.title}" (${data.platform})`, "success");
    } catch (err) {
      showToast(err.message || "Could not inspect this URL.", "error");
    } finally {
      btn.disabled = false;
      btn.innerHTML = origHtml;
    }
  }

  function renderMediaPreview(info) {
    const card = $("media-preview-card");
    const thumb = $("preview-thumb");
    if (info.thumbnail) {
      thumb.src = apiUrl(`/api/images/proxy?url=${encodeURIComponent(info.thumbnail)}`);
      thumb.onerror = () => {
        thumb.onerror = null;
        thumb.src = info.thumbnail;
      };
    } else {
      thumb.removeAttribute("src");
    }

    const durEl = $("preview-duration");
    if (info.duration_string) {
      durEl.textContent = info.duration_string;
      durEl.classList.remove("hidden");
    } else {
      durEl.classList.add("hidden");
    }

    $("preview-platform").textContent = info.platform || "Media";
    $("preview-title").textContent = info.title || "Untitled Media";
    $("preview-uploader").textContent = info.uploader ? `by ${info.uploader}` : "";
    $("preview-views").textContent = info.view_count ? `${formatNumber(info.view_count)} views` : "";
    $("preview-audio-info").textContent = info.source_audio_kbps ? `Source audio ~${info.source_audio_kbps} kbps` : "";

    $("preview-grab-thumb-btn").classList.toggle("hidden", !info.thumbnail);
    card.classList.remove("hidden");
  }

  function clearJobPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function renderJobProgress(job) {
    const card = $("job-progress-card");
    card.classList.remove("hidden");
    $("job-stage-text").textContent = job.stage_text || "Processing...";
    $("job-title-text").textContent = job.title || job.url || "";
    const pct = Math.max(0, Math.min(100, Number(job.progress || 0)));
    $("job-percent-text").textContent = `${pct.toFixed(0)}%`;
    $("job-progress-bar").style.width = `${Math.max(4, pct)}%`;
    $("job-speed-text").textContent = job.speed ? `Speed: ${job.speed}` : "";
    $("job-eta-text").textContent = job.eta ? `ETA: ${job.eta}` : "";

    const spinner = $("job-spinner");
    const doneActions = $("job-done-actions");
    const authActionBtn = $("job-auth-action-btn");

    if (job.status === "completed") {
      spinner.className = "mt-0.5 w-4 h-4 rounded-full bg-emerald-500 text-white flex items-center justify-center text-[10px] font-bold shrink-0";
      spinner.textContent = "✓";
      $("job-progress-bar").classList.remove("progress-sheen");
      $("job-size-text").textContent = formatBytes(job.file_size);
      const dlHref = apiUrl(`/api/jobs/${job.job_id}/file`);
      const saveBtn = $("job-save-again-btn");
      saveBtn.href = dlHref;
      saveBtn.download = job.filename || "";
      doneActions.classList.remove("hidden");
      authActionBtn.classList.add("hidden");
    } else if (job.status === "error") {
      spinner.className = "mt-0.5 w-4 h-4 rounded-full bg-rose-500 text-white flex items-center justify-center text-[10px] font-bold shrink-0";
      spinner.textContent = "!";
      $("job-progress-bar").classList.remove("progress-sheen");
      const errText = job.error || "Download failed";
      $("job-stage-text").textContent = errText;
      doneActions.classList.add("hidden");
      const isAuthErr = /cookie|sign-in|sign in|login|bot/i.test(errText);
      authActionBtn.classList.toggle("hidden", !isAuthErr);
    } else {
      spinner.className = "mt-0.5 w-4 h-4 rounded-full border-2 border-indigo-500 border-t-transparent animate-spin shrink-0";
      spinner.textContent = "";
      $("job-progress-bar").classList.add("progress-sheen");
      doneActions.classList.add("hidden");
      authActionBtn.classList.add("hidden");
    }
  }

  async function runServerlessMediaDownload(mode, payload, btn) {
    const endpoint = mode === "video" ? "/api/stream/video" : "/api/stream/audio";
    const ext = mode === "video" ? "mp4" : "mp3";
    state.activeJobId = "serverless";
    renderJobProgress({
      job_id: "serverless",
      status: "downloading",
      progress: 35,
      stage_text: `Fetching & converting ${ext.toUpperCase()} on Vercel Serverless (may take 10–45s)...`,
      title: state.inspectedMedia?.title || payload.url,
      url: payload.url,
    });

    try {
      const resp = await fetch(apiUrl(endpoint), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!resp.ok) {
        const errData = await resp.json().catch(() => ({}));
        throw new Error(errData.error || `HTTP ${resp.status}`);
      }

      renderJobProgress({
        job_id: "serverless",
        status: "processing",
        progress: 85,
        stage_text: `Receiving streamed ${ext.toUpperCase()} file...`,
        title: state.inspectedMedia?.title || payload.url,
        url: payload.url,
      });

      const blob = await resp.blob();
      const filename = parseFilenameFromHeaders(resp.headers, `download.${ext}`);
      const platform = resp.headers.get("X-Media-Platform") || state.inspectedMedia?.platform || "Web";
      const blobUrl = URL.createObjectURL(blob);

      renderJobProgress({
        job_id: "serverless",
        status: "completed",
        progress: 100,
        stage_text: "Ready to download!",
        title: filename,
        url: payload.url,
        filename,
        file_size: blob.size,
      });
      const saveBtn = $("job-save-again-btn");
      saveBtn.href = blobUrl;
      saveBtn.download = filename;

      triggerUrlDownload(blobUrl, filename);
      addHistoryItem({
        kind: ext.toUpperCase(),
        title: filename,
        meta: `${platform} · ${formatBytes(blob.size)}`,
        url: payload.url,
        tab: mode,
      });
      showToast(`Download ready: ${filename}`, "success");
    } catch (err) {
      renderJobProgress({
        job_id: "serverless",
        status: "error",
        progress: 0,
        error: err.message || "Download failed.",
        url: payload.url,
      });
      showToast(err.message || "Download failed.", "error");
    } finally {
      btn.disabled = false;
    }
  }

  async function startMediaJob(mode) {
    const url = $("media-url-input").value.trim();
    if (!url) {
      showToast("Please paste a valid media URL first.", "warning");
      $("media-url-input").focus();
      return;
    }
    if (!ensureBackendConnected()) return;

    const btn = mode === "video" ? $("video-download-btn") : $("audio-download-btn");
    btn.disabled = true;
    clearJobPolling();

    const payload =
      mode === "video"
        ? {
            url,
            quality: state.selectedVideoQuality,
            compat_h264: $("video-compat-h264").checked,
            start_time: $("video-trim-start").value.trim() || null,
            end_time: $("video-trim-end").value.trim() || null,
            ...getAuthPayload(),
          }
        : {
            url,
            bitrate: state.selectedAudioBitrate,
            embed_thumbnail: $("audio-embed-thumb").checked,
            embed_metadata: $("audio-embed-meta").checked,
            start_time: $("audio-trim-start").value.trim() || null,
            end_time: $("audio-trim-end").value.trim() || null,
            ...getAuthPayload(),
          };

    if (state.serverlessMode) {
      await runServerlessMediaDownload(mode, payload, btn);
      return;
    }

    try {
      const endpoint = mode === "video" ? "/api/download/video" : "/api/download/audio";

      const resp = await fetch(apiUrl(endpoint), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);

      const job = data.job;
      state.activeJobId = job.job_id;
      renderJobProgress(job);

      state.pollTimer = setInterval(async () => {
        try {
          const stResp = await fetch(apiUrl(`/api/jobs/${job.job_id}`));
          const stData = await stResp.json();
          if (!stResp.ok) throw new Error(stData.error || `HTTP ${stResp.status}`);
          const current = stData.job;
          renderJobProgress(current);

          if (current.status === "completed") {
            clearJobPolling();
            btn.disabled = false;
            const fileUrl = apiUrl(`/api/jobs/${current.job_id}/file`);
            triggerUrlDownload(fileUrl, current.filename);
            addHistoryItem({
              kind: mode === "video" ? "MP4" : "MP3",
              title: current.filename || current.title,
              meta: `${current.platform || "Web"} · ${formatBytes(current.file_size)}`,
              url: current.url,
              tab: mode,
            });
            showToast(`Download ready: ${current.filename}`, "success");
          } else if (current.status === "error") {
            clearJobPolling();
            btn.disabled = false;
            showToast(current.error || "Download failed.", "error");
          }
        } catch (pollErr) {
          clearJobPolling();
          btn.disabled = false;
          showToast(pollErr.message || "Lost connection while polling download status.", "error");
        }
      }, 650);
    } catch (err) {
      btn.disabled = false;
      showToast(err.message || "Could not start download.", "error");
    }
  }

  function initMediaControls() {
    const input = $("media-url-input");
    const clearBtn = $("media-clear-btn");

    const syncClearBtn = () => {
      clearBtn.classList.toggle("hidden", !input.value.trim());
    };

    input.addEventListener("input", syncClearBtn);
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        inspectMedia();
      }
    });

    clearBtn.addEventListener("click", () => {
      input.value = "";
      state.inspectedMedia = null;
      state.videoQualities = [...DEFAULT_VIDEO_QUALITIES];
      $("media-preview-card").classList.add("hidden");
      renderVideoQualities();
      syncClearBtn();
      input.focus();
    });

    $("media-paste-btn").addEventListener("click", async () => {
      try {
        const text = await navigator.clipboard.readText();
        if (text) {
          input.value = text.trim();
          syncClearBtn();
          if (state.backendOnline) inspectMedia();
        }
      } catch {
        showToast("Clipboard access blocked — press Ctrl+V / Cmd+V to paste.", "info");
        input.focus();
      }
    });

    $("media-inspect-btn").addEventListener("click", inspectMedia);
    $("video-download-btn").addEventListener("click", () => startMediaJob("video"));
    $("audio-download-btn").addEventListener("click", () => startMediaJob("audio"));

    $("preview-grab-thumb-btn").addEventListener("click", () => {
      const thumb = state.inspectedMedia?.thumbnail;
      if (!thumb) return;
      setActiveTab("image");
      setImageSourceMode("url");
      $("image-url-input").value = thumb;
      fetchImagesFromUrl();
    });
  }

  // ---------------------------------------------------------------------------
  // Image Downloader & Any-Format Converter
  // ---------------------------------------------------------------------------
  function setImageSourceMode(mode) {
    state.imageSourceMode = mode;
    const isUrl = mode === "url";
    $("img-url-panel").classList.toggle("hidden", !isUrl);
    $("img-file-panel").classList.toggle("hidden", isUrl);

    $("img-src-url-btn").className = isUrl
      ? "tab-active px-4 py-2 rounded-lg text-xs font-semibold transition-all"
      : "tab-inactive px-4 py-2 rounded-lg text-xs font-semibold transition-all";
    $("img-src-file-btn").className = !isUrl
      ? "tab-active px-4 py-2 rounded-lg text-xs font-semibold transition-all"
      : "tab-inactive px-4 py-2 rounded-lg text-xs font-semibold transition-all";

    updateImageConvertButtonLabel();
  }

  function renderFormatControls() {
    const formats = state.availableFormats;
    if (!formats.some((f) => f.id === state.selectedImageFormat)) {
      state.selectedImageFormat = formats[0]?.id || "png";
    }

    // 1. Quick Chips
    const chips = $("quick-format-chips");
    chips.innerHTML = "";
    QUICK_FORMAT_IDS.forEach((fid) => {
      const spec = formats.find((f) => f.id === fid);
      if (!spec) return;
      const active = state.selectedImageFormat === spec.id;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = active
        ? "px-3 py-1.5 rounded-xl text-xs font-mono font-bold bg-indigo-600 text-white shadow-sm shadow-indigo-500/30 transition-all"
        : "px-3 py-1.5 rounded-xl text-xs font-mono font-semibold bg-white dark:bg-surface-900 border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-300 hover:border-indigo-400 transition-all";
      btn.textContent = spec.id.toUpperCase();
      btn.addEventListener("click", () => {
        state.selectedImageFormat = spec.id;
        renderFormatControls();
      });
      chips.appendChild(btn);
    });

    // 2. Grouped Select Dropdown
    const select = $("image-format-select");
    select.innerHTML = "";
    const categories = new Map();
    formats.forEach((f) => {
      const cat = f.category || "Other";
      if (!categories.has(cat)) categories.set(cat, []);
      categories.get(cat).push(f);
    });

    for (const [cat, list] of categories.entries()) {
      const group = document.createElement("optgroup");
      group.label = cat;
      list.forEach((f) => {
        const opt = document.createElement("option");
        opt.value = f.id;
        opt.textContent = `${f.label} (.${f.ext})`;
        if (f.id === state.selectedImageFormat) opt.selected = true;
        group.appendChild(opt);
      });
      select.appendChild(group);
    }

    const currentSpec = formats.find((f) => f.id === state.selectedImageFormat);
    $("image-format-desc").textContent = currentSpec ? currentSpec.description : "";

    const qWrap = $("image-quality-wrap");
    if (currentSpec && !currentSpec.lossy) {
      qWrap.classList.add("opacity-55");
    } else {
      qWrap.classList.remove("opacity-55");
    }

    updateImageConvertButtonLabel();
  }

  function updateImageConvertButtonLabel() {
    const ext = state.selectedImageFormat.toUpperCase();
    const labelEl = $("image-convert-btn-label");
    if (state.imageSourceMode === "url") {
      const count = state.selectedImageUrls.size;
      if (count > 1) {
        labelEl.textContent = `Convert ${count} Images to ${ext} & Download ZIP`;
      } else {
        labelEl.textContent = `Download & Convert to ${ext}`;
      }
    } else {
      const count = state.localFiles.length;
      if (count > 1) {
        labelEl.textContent = `Convert ${count} Local Images to ${ext}`;
      } else {
        labelEl.textContent = `Convert Local Image to ${ext}`;
      }
    }
  }

  async function fetchImagesFromUrl() {
    const url = $("image-url-input").value.trim();
    if (!url) {
      showToast("Paste an image URL or webpage link first.", "warning");
      $("image-url-input").focus();
      return;
    }
    if (!ensureBackendConnected()) return;

    const btn = $("image-fetch-btn");
    const orig = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = `<span class="w-4 h-4 rounded-full border-2 border-current border-t-transparent animate-spin"></span><span>Scanning...</span>`;

    try {
      const resp = await fetch(apiUrl("/api/images/extract"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);

      state.extractedImages = data.images || [];
      state.selectedImageUrls.clear();
      if (state.extractedImages.length > 0) {
        state.selectedImageUrls.add(state.extractedImages[0].url);
      }
      renderImageGallery();
      showToast(`Found ${state.extractedImages.length} image${state.extractedImages.length === 1 ? "" : "s"}!`, "success");
    } catch (err) {
      showToast(err.message || "Could not extract images from that URL.", "error");
    } finally {
      btn.disabled = false;
      btn.innerHTML = orig;
    }
  }

  function renderImageGallery() {
    const section = $("image-gallery-section");
    const grid = $("image-gallery-grid");
    grid.innerHTML = "";

    if (!state.extractedImages.length) {
      section.classList.add("hidden");
      updateImageConvertButtonLabel();
      return;
    }

    section.classList.remove("hidden");
    $("image-gallery-count").textContent = `${state.extractedImages.length} image${state.extractedImages.length === 1 ? "" : "s"} found · ${state.selectedImageUrls.size} selected`;

    state.extractedImages.forEach((imgItem) => {
      const isSelected = state.selectedImageUrls.has(imgItem.url);
      const card = document.createElement("button");
      card.type = "button";
      card.className = isSelected
        ? "group relative rounded-2xl overflow-hidden border-2 border-cyan-500 bg-white dark:bg-surface-950 text-left shadow-md transition-all"
        : "group relative rounded-2xl overflow-hidden border border-slate-200 dark:border-slate-800 bg-white dark:bg-surface-950 hover:border-cyan-400 text-left transition-all";

      const thumbWrap = document.createElement("div");
      thumbWrap.className = "relative aspect-square checkerboard overflow-hidden";

      const img = document.createElement("img");
      img.loading = "lazy";
      img.alt = imgItem.label || "Extracted image";
      img.className = "w-full h-full object-contain group-hover:scale-105 transition-transform duration-200";
      img.src = apiUrl(`/api/images/proxy?url=${encodeURIComponent(imgItem.url)}`);
      img.onerror = () => {
        img.onerror = null;
        img.src = imgItem.url;
      };
      thumbWrap.appendChild(img);

      // Selection indicator badge
      const check = document.createElement("div");
      check.className = isSelected
        ? "absolute top-2 right-2 w-6 h-6 rounded-full bg-cyan-500 text-slate-950 flex items-center justify-center text-xs font-extrabold shadow"
        : "absolute top-2 right-2 w-6 h-6 rounded-full bg-black/50 text-white/70 border border-white/40 flex items-center justify-center text-xs";
      check.textContent = isSelected ? "✓" : "";
      thumbWrap.appendChild(check);

      if (imgItem.source) {
        const srcTag = document.createElement("span");
        srcTag.className = "absolute bottom-1.5 left-1.5 px-1.5 py-0.5 rounded text-[10px] font-mono uppercase bg-black/75 text-white";
        srcTag.textContent = imgItem.source;
        thumbWrap.appendChild(srcTag);
      }

      const meta = document.createElement("div");
      meta.className = "p-2 text-[11px] truncate";
      const dimText = imgItem.width && imgItem.height ? `${imgItem.width}×${imgItem.height}` : "";
      meta.textContent = dimText ? `${dimText} · ${imgItem.label || ""}` : (imgItem.label || "Image");
      meta.className += " text-slate-600 dark:text-slate-300 font-medium";

      card.append(thumbWrap, meta);
      card.addEventListener("click", () => {
        if (state.selectedImageUrls.has(imgItem.url)) {
          state.selectedImageUrls.delete(imgItem.url);
        } else {
          state.selectedImageUrls.add(imgItem.url);
        }
        renderImageGallery();
      });
      grid.appendChild(card);
    });

    updateImageConvertButtonLabel();
  }

  function renderLocalFilesPreview() {
    const container = $("local-files-preview");
    container.innerHTML = "";
    if (!state.localFiles.length) {
      container.classList.add("hidden");
      updateImageConvertButtonLabel();
      return;
    }

    container.classList.remove("hidden");
    state.localFiles.forEach((file, idx) => {
      const card = document.createElement("div");
      card.className = "relative rounded-2xl overflow-hidden border border-slate-200 dark:border-slate-800 bg-white dark:bg-surface-950";

      const thumbWrap = document.createElement("div");
      thumbWrap.className = "relative aspect-square checkerboard overflow-hidden flex items-center justify-center";

      const previewUrl = URL.createObjectURL(file);
      const img = document.createElement("img");
      img.src = previewUrl;
      img.alt = file.name;
      img.className = "w-full h-full object-contain";
      img.onload = () => URL.revokeObjectURL(previewUrl);
      thumbWrap.appendChild(img);

      const rmBtn = document.createElement("button");
      rmBtn.type = "button";
      rmBtn.title = "Remove file";
      rmBtn.className = "absolute top-2 right-2 w-6 h-6 rounded-full bg-black/70 hover:bg-rose-600 text-white text-xs font-bold flex items-center justify-center transition-colors";
      rmBtn.textContent = "✕";
      rmBtn.addEventListener("click", () => {
        state.localFiles.splice(idx, 1);
        renderLocalFilesPreview();
      });
      thumbWrap.appendChild(rmBtn);

      const meta = document.createElement("div");
      meta.className = "p-2";
      const nameEl = document.createElement("div");
      nameEl.className = "text-[11px] font-semibold text-slate-800 dark:text-slate-200 truncate";
      nameEl.textContent = file.name;
      const szEl = document.createElement("div");
      szEl.className = "text-[10px] font-mono text-slate-500";
      szEl.textContent = formatBytes(file.size);
      meta.append(nameEl, szEl);

      card.append(thumbWrap, meta);
      container.appendChild(card);
    });

    updateImageConvertButtonLabel();
  }

  function getImageConversionOptions() {
    const wRaw = $("image-resize-width").value.trim();
    const hRaw = $("image-resize-height").value.trim();
    return {
      format: state.selectedImageFormat,
      quality: Number($("image-quality-range").value || 92),
      width: wRaw ? Math.max(1, Number(wRaw)) : null,
      height: hRaw ? Math.max(1, Number(hRaw)) : null,
      keep_aspect: $("image-keep-aspect").checked,
      bg_color: $("image-bg-color").value || "#ffffff",
      strip_metadata: $("image-strip-meta").checked,
    };
  }

  async function handleImageConvert() {
    const opts = getImageConversionOptions();
    const btn = $("image-convert-btn");
    const resultBanner = $("image-result-banner");
    resultBanner.classList.add("hidden");

    btn.disabled = true;
    const origLabel = $("image-convert-btn-label").textContent;
    $("image-convert-btn-label").textContent = "Converting...";

    try {
      if (state.imageSourceMode === "url") {
        if (!ensureBackendConnected()) return;

        let targetUrls = Array.from(state.selectedImageUrls);
        if (targetUrls.length === 0) {
          const directInput = $("image-url-input").value.trim();
          if (!directInput) {
            showToast("Paste an image URL or click Fetch Images first.", "warning");
            return;
          }
          targetUrls = [directInput];
        }

        if (targetUrls.length === 1) {
          const resp = await fetch(apiUrl("/api/images/download"), {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ url: targetUrls[0], ...opts }),
          });
          if (!resp.ok) {
            const errData = await resp.json().catch(() => ({}));
            throw new Error(errData.error || `HTTP ${resp.status}`);
          }
          const blob = await resp.blob();
          const filename = parseFilenameFromHeaders(resp.headers, `image.${opts.format}`);
          let infoText = `Saved ${filename} (${formatBytes(blob.size)})`;
          const infoHdr = resp.headers.get("X-Image-Info");
          if (infoHdr) {
            try {
              const info = JSON.parse(infoHdr);
              const dims = info.width && info.height ? ` · ${info.width}×${info.height}` : "";
              infoText = `Converted ${info.source_format || "IMG"} → ${opts.format.toUpperCase()}${dims} · ${formatBytes(blob.size)}`;
            } catch {}
          }
          triggerBlobDownload(blob, filename);
          $("image-result-text").textContent = infoText;
          resultBanner.classList.remove("hidden");
          addHistoryItem({
            kind: opts.format.toUpperCase(),
            title: filename,
            meta: infoText,
            url: targetUrls[0],
            tab: "image",
          });
          showToast(infoText, "success");
        } else {
          // Batch ZIP download
          const resp = await fetch(apiUrl("/api/images/batch"), {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ urls: targetUrls, ...opts }),
          });
          if (!resp.ok) {
            const errData = await resp.json().catch(() => ({}));
            throw new Error(errData.error || `HTTP ${resp.status}`);
          }
          const blob = await resp.blob();
          const filename = parseFilenameFromHeaders(resp.headers, `mediadrop_images_${opts.format}.zip`);
          const count = resp.headers.get("X-Batch-Count") || targetUrls.length;
          const summary = `Converted ${count} images to ${opts.format.toUpperCase()} (${formatBytes(blob.size)})`;
          triggerBlobDownload(blob, filename);
          $("image-result-text").textContent = summary;
          resultBanner.classList.remove("hidden");
          addHistoryItem({
            kind: `${opts.format.toUpperCase()} ZIP`,
            title: filename,
            meta: summary,
            url: $("image-url-input").value.trim(),
            tab: "image",
          });
          showToast(summary, "success");
        }
      } else {
        // Local files mode
        if (!state.localFiles.length) {
          showToast("Drop or select at least one local image file first.", "warning");
          return;
        }

        let convertedCount = 0;
        let lastSummary = "";
        for (const file of state.localFiles) {
          if (state.backendOnline) {
            const fd = new FormData();
            fd.append("file", file);
            fd.append("format", opts.format);
            fd.append("quality", String(opts.quality));
            if (opts.width) fd.append("width", String(opts.width));
            if (opts.height) fd.append("height", String(opts.height));
            fd.append("keep_aspect", String(opts.keep_aspect));
            fd.append("bg_color", opts.bg_color);
            fd.append("strip_metadata", String(opts.strip_metadata));

            const resp = await fetch(apiUrl("/api/images/convert"), {
              method: "POST",
              body: fd,
            });
            if (!resp.ok) {
              const errData = await resp.json().catch(() => ({}));
              throw new Error(errData.error || `Failed converting ${file.name}`);
            }
            const blob = await resp.blob();
            const filename = parseFilenameFromHeaders(resp.headers, `${stripExt(file.name)}.${opts.format}`);
            triggerBlobDownload(blob, filename);
            convertedCount++;
            lastSummary = `Converted ${file.name} → ${filename} (${formatBytes(blob.size)})`;
            addHistoryItem({
              kind: opts.format.toUpperCase(),
              title: filename,
              meta: `Local file · ${formatBytes(blob.size)}`,
              url: "",
              tab: "image",
            });
          } else {
            // Pure client-side browser conversion (works standalone on Netlify Drop!)
            const { blob, filename, width, height } = await convertImageInBrowser(file, opts);
            triggerBlobDownload(blob, filename);
            convertedCount++;
            lastSummary = `Offline converted ${file.name} → ${filename} (${width}×${height} · ${formatBytes(blob.size)})`;
            addHistoryItem({
              kind: opts.format.toUpperCase(),
              title: filename,
              meta: `Browser Offline · ${formatBytes(blob.size)}`,
              url: "",
              tab: "image",
            });
          }
        }

        const msg = convertedCount > 1 ? `Converted ${convertedCount} local images to ${opts.format.toUpperCase()}!` : lastSummary;
        $("image-result-text").textContent = msg;
        resultBanner.classList.remove("hidden");
        showToast(msg, "success");
      }
    } catch (err) {
      showToast(err.message || "Image conversion failed.", "error");
    } finally {
      btn.disabled = false;
      $("image-convert-btn-label").textContent = origLabel;
      updateImageConvertButtonLabel();
    }
  }

  // ---------------------------------------------------------------------------
  // Pure Client-Side Browser Image Converter (Offline Netlify Drop Support!)
  // Supports: PNG, JPG, WebP, BMP (custom encoder), ICO (PNG-in-ICO), SVG
  // ---------------------------------------------------------------------------
  function loadFileAsImage(file) {
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => {
        URL.revokeObjectURL(url);
        resolve(img);
      };
      img.onerror = () => {
        URL.revokeObjectURL(url);
        reject(new Error(`Browser could not decode "${file.name}". Connect the Python backend for RAW/PSD/AVIF/JXL/TIFF decoding.`));
      };
      img.src = url;
    });
  }

  function computeTargetSize(origW, origH, reqW, reqH, keepAspect) {
    if (!reqW && !reqH) return { w: origW, h: origH };
    if (keepAspect) {
      if (reqW && reqH) {
        const ratio = Math.min(reqW / origW, reqH / origH);
        return { w: Math.max(1, Math.round(origW * ratio)), h: Math.max(1, Math.round(origH * ratio)) };
      }
      if (reqW) {
        const ratio = reqW / origW;
        return { w: reqW, h: Math.max(1, Math.round(origH * ratio)) };
      }
      const ratio = reqH / origH;
      return { w: Math.max(1, Math.round(origW * ratio)), h: reqH };
    }
    return { w: reqW || origW, h: reqH || origH };
  }

  function encodeBmpFromImageData(imageData) {
    const { width, height, data } = imageData;
    const rowSize = Math.floor((24 * width + 31) / 32) * 4;
    const pixelArraySize = rowSize * height;
    const fileSize = 54 + pixelArraySize;
    const buf = new ArrayBuffer(fileSize);
    const dv = new DataView(buf);
    const bytes = new Uint8Array(buf);

    // BITMAPFILEHEADER
    dv.setUint8(0, 0x42); // 'B'
    dv.setUint8(1, 0x4d); // 'M'
    dv.setUint32(2, fileSize, true);
    dv.setUint32(10, 54, true);

    // BITMAPINFOHEADER
    dv.setUint32(14, 40, true);
    dv.setInt32(18, width, true);
    dv.setInt32(22, height, true); // bottom-up
    dv.setUint16(26, 1, true);
    dv.setUint16(28, 24, true);
    dv.setUint32(34, pixelArraySize, true);

    let offset = 54;
    for (let y = height - 1; y >= 0; y--) {
      let p = offset;
      for (let x = 0; x < width; x++) {
        const idx = (y * width + x) * 4;
        bytes[p++] = data[idx + 2]; // B
        bytes[p++] = data[idx + 1]; // G
        bytes[p++] = data[idx];     // R
      }
      offset += rowSize;
    }
    return new Blob([buf], { type: "image/bmp" });
  }

  function encodeIcoFromPngBytes(pngUint8, w, h) {
    const header = new ArrayBuffer(22);
    const dv = new DataView(header);
    dv.setUint16(0, 0, true); // reserved
    dv.setUint16(2, 1, true); // type = ICO
    dv.setUint16(4, 1, true); // count = 1
    dv.setUint8(6, w >= 256 ? 0 : w);
    dv.setUint8(7, h >= 256 ? 0 : h);
    dv.setUint8(8, 0);
    dv.setUint8(9, 0);
    dv.setUint16(10, 1, true);  // color planes
    dv.setUint16(12, 32, true); // bpp
    dv.setUint32(14, pngUint8.length, true);
    dv.setUint32(18, 22, true); // image data offset
    return new Blob([header, pngUint8], { type: "image/x-icon" });
  }

  async function convertImageInBrowser(file, opts) {
    const img = await loadFileAsImage(file);
    let { w, h } = computeTargetSize(img.naturalWidth || img.width, img.naturalHeight || img.height, opts.width, opts.height, opts.keep_aspect);

    if (opts.format === "ico" && (w > 256 || h > 256)) {
      const ratio = Math.min(256 / w, 256 / h);
      w = Math.max(1, Math.round(w * ratio));
      h = Math.max(1, Math.round(h * ratio));
    }

    const canvas = document.createElement("canvas");
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext("2d");

    if (opts.format === "jpg" || opts.format === "bmp") {
      ctx.fillStyle = opts.bg_color || "#ffffff";
      ctx.fillRect(0, 0, w, h);
    }
    ctx.drawImage(img, 0, 0, w, h);

    const filename = `${stripExt(file.name)}.${opts.format}`;
    const q = Math.max(0.01, Math.min(1, opts.quality / 100));

    if (opts.format === "bmp") {
      const imageData = ctx.getImageData(0, 0, w, h);
      return { blob: encodeBmpFromImageData(imageData), filename, width: w, height: h };
    }

    if (opts.format === "ico") {
      const pngBlob = await new Promise((res) => canvas.toBlob(res, "image/png"));
      const pngBytes = new Uint8Array(await pngBlob.arrayBuffer());
      return { blob: encodeIcoFromPngBytes(pngBytes, w, h), filename, width: w, height: h };
    }

    if (opts.format === "svg") {
      const dataUrl = canvas.toDataURL("image/png");
      const svg = `<?xml version="1.0" encoding="UTF-8"?>\n<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}">\n  <image href="${dataUrl}" width="${w}" height="${h}"/>\n</svg>\n`;
      return { blob: new Blob([svg], { type: "image/svg+xml" }), filename, width: w, height: h };
    }

    const mimeMap = { png: "image/png", jpg: "image/jpeg", webp: "image/webp" };
    const mime = mimeMap[opts.format];
    if (!mime) {
      throw new Error(`Format "${opts.format.toUpperCase()}" requires the Python backend to be connected.`);
    }

    const blob = await new Promise((resolve, reject) => {
      canvas.toBlob(
        (b) => (b ? resolve(b) : reject(new Error("Browser failed to encode this image format."))),
        mime,
        opts.format === "png" ? undefined : q
      );
    });
    return { blob, filename, width: w, height: h };
  }

  function initImageControls() {
    $("img-src-url-btn").addEventListener("click", () => setImageSourceMode("url"));
    $("img-src-file-btn").addEventListener("click", () => setImageSourceMode("file"));
    setImageSourceMode("url");

    $("image-paste-btn").addEventListener("click", async () => {
      try {
        const text = await navigator.clipboard.readText();
        if (text) {
          $("image-url-input").value = text.trim();
          if (state.backendOnline) fetchImagesFromUrl();
        }
      } catch {
        showToast("Press Ctrl+V / Cmd+V to paste into the input.", "info");
        $("image-url-input").focus();
      }
    });

    $("image-url-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        fetchImagesFromUrl();
      }
    });
    $("image-fetch-btn").addEventListener("click", fetchImagesFromUrl);

    $("image-select-all-btn").addEventListener("click", () => {
      state.extractedImages.forEach((im) => state.selectedImageUrls.add(im.url));
      renderImageGallery();
    });

    $("image-clear-selection-btn").addEventListener("click", () => {
      state.selectedImageUrls.clear();
      renderImageGallery();
    });

    // Dropzone & File input
    const dropzone = $("image-dropzone");
    const fileInput = $("image-file-input");

    dropzone.addEventListener("click", () => fileInput.click());
    fileInput.addEventListener("change", () => {
      if (fileInput.files && fileInput.files.length) {
        state.localFiles = [...state.localFiles, ...Array.from(fileInput.files)].slice(0, 20);
        fileInput.value = "";
        renderLocalFilesPreview();
      }
    });

    ["dragenter", "dragover"].forEach((evt) => {
      dropzone.addEventListener(evt, (e) => {
        e.preventDefault();
        dropzone.classList.add("dropzone-active");
      });
    });
    ["dragleave", "drop"].forEach((evt) => {
      dropzone.addEventListener(evt, (e) => {
        e.preventDefault();
        dropzone.classList.remove("dropzone-active");
      });
    });
    dropzone.addEventListener("drop", (e) => {
      const files = Array.from(e.dataTransfer?.files || []);
      if (files.length) {
        state.localFiles = [...state.localFiles, ...files].slice(0, 20);
        renderLocalFilesPreview();
      }
    });

    // Format dropdown, quality slider, color picker
    $("image-format-select").addEventListener("change", (e) => {
      state.selectedImageFormat = e.target.value;
      renderFormatControls();
    });

    $("image-quality-range").addEventListener("input", (e) => {
      $("image-quality-value").textContent = `${e.target.value}%`;
    });

    $("image-bg-color").addEventListener("input", (e) => {
      $("image-bg-hex").textContent = e.target.value.toUpperCase();
    });

    $("image-convert-btn").addEventListener("click", handleImageConvert);
  }

  // ---------------------------------------------------------------------------
  // Recent Downloads History
  // ---------------------------------------------------------------------------
  function loadHistory() {
    try {
      const raw = localStorage.getItem(STORAGE_KEYS.HISTORY);
      state.history = raw ? JSON.parse(raw) : [];
    } catch {
      state.history = [];
    }
    renderHistory();
  }

  function addHistoryItem(item) {
    state.history.unshift({
      ...item,
      time: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
    });
    state.history = state.history.slice(0, 12);
    try {
      localStorage.setItem(STORAGE_KEYS.HISTORY, JSON.stringify(state.history));
    } catch {}
    renderHistory();
  }

  function renderHistory() {
    const section = $("history-section");
    const list = $("history-list");
    list.innerHTML = "";
    if (!state.history.length) {
      section.classList.add("hidden");
      return;
    }

    section.classList.remove("hidden");
    state.history.forEach((item) => {
      const card = document.createElement("div");
      card.className = "rounded-2xl border border-slate-200/80 dark:border-slate-800/80 bg-white/80 dark:bg-surface-900/70 px-4 py-3 flex items-center justify-between gap-3";

      const left = document.createElement("div");
      left.className = "flex items-center gap-3 min-w-0";

      const badge = document.createElement("span");
      const badgeColor =
        item.kind === "MP4"
          ? "bg-indigo-500/15 text-indigo-600 dark:text-indigo-300"
          : item.kind === "MP3"
          ? "bg-emerald-500/15 text-emerald-600 dark:text-emerald-300"
          : "bg-cyan-500/15 text-cyan-600 dark:text-cyan-300";
      badge.className = `px-2 py-1 rounded-lg text-[10px] font-mono font-bold shrink-0 ${badgeColor}`;
      badge.textContent = item.kind || "FILE";

      const textWrap = document.createElement("div");
      textWrap.className = "min-w-0";
      const titleEl = document.createElement("div");
      titleEl.className = "text-xs font-semibold text-slate-800 dark:text-slate-100 truncate";
      titleEl.textContent = item.title || "Download";
      const metaEl = document.createElement("div");
      metaEl.className = "text-[11px] text-slate-500 dark:text-slate-400 truncate";
      metaEl.textContent = `${item.meta || ""}${item.time ? ` · ${item.time}` : ""}`;
      textWrap.append(titleEl, metaEl);

      left.append(badge, textWrap);
      card.appendChild(left);

      if (item.url) {
        const reuseBtn = document.createElement("button");
        reuseBtn.type = "button";
        reuseBtn.className = "shrink-0 px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-slate-100 dark:bg-slate-800 hover:bg-indigo-500/15 hover:text-indigo-500 transition-colors";
        reuseBtn.textContent = "Reload";
        reuseBtn.addEventListener("click", () => {
          setActiveTab(item.tab || "video");
          if (item.tab === "image") {
            setImageSourceMode("url");
            $("image-url-input").value = item.url;
          } else {
            $("media-url-input").value = item.url;
            $("media-clear-btn").classList.remove("hidden");
          }
          window.scrollTo({ top: 0, behavior: "smooth" });
        });
        card.appendChild(reuseBtn);
      }

      list.appendChild(card);
    });
  }

  function initHistory() {
    loadHistory();
    $("history-clear-btn").addEventListener("click", () => {
      state.history = [];
      localStorage.removeItem(STORAGE_KEYS.HISTORY);
      renderHistory();
    });
  }

  // ---------------------------------------------------------------------------
  // Bootstrap
  // ---------------------------------------------------------------------------
  async function init() {
    state.apiBase = resolveInitialApiBase();
    initTheme();
    initTabs();
    renderVideoQualities();
    renderAudioBitrates();
    renderFormatControls();
    initMediaControls();
    initAuthControls();
    initImageControls();
    initBackendModal();
    initHistory();
    await checkBackendHealth();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
