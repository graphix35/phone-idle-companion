/* ==========================================================================
   Pikachu Exclusive Localhost Desk Dashboard — Frontend Logic
   Zero external dependencies • Tuned for mobile touchscreens
   ========================================================================== */

(() => {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";
  const REAL_SLIDE_COUNT = 3;
  const TAP_DEBOUNCE_MS = 180;
  const WEATHER_POLL_MS = 10 * 60 * 1000;
  const SPARK_MAX_POINTS = 32;

  // DOM helpers
  const $ = (id) => document.getElementById(id);

  // Core shell elements
  const gateEl = $("fullscreen-gate");
  const enterFsBtn = $("enter-fullscreen-btn");
  const gateHint = $("gate-hint");
  const dashboardEl = $("dashboard");
  const exitFsBtn = $("exit-fs-btn");
  const connPill = $("conn-pill");
  const toastEl = $("toast");

  // Wake lock & live wallpaper video elements
  const wakeCanvas = $("wake-canvas");
  const wakeVideo = $("wake-video");
  const wallpaperVideo = $("wallpaper-video");

  function ensureWallpaperPlaying() {
    if (!wallpaperVideo) return;
    try {
      wallpaperVideo.muted = true;
      const p = wallpaperVideo.play();
      if (p && typeof p.catch === "function") p.catch(() => {});
    } catch (_) {
      // ignore autoplay block until user taps Enter Fullscreen
    }
  }

  if (wallpaperVideo) {
    wallpaperVideo.addEventListener("error", () => {
      setVisible(wallpaperVideo, false);
    });
    // Fallback loop guard in case a mobile decoder stops at ended
    wallpaperVideo.addEventListener("ended", () => {
      wallpaperVideo.currentTime = 0;
      ensureWallpaperPlaying();
    });
  }

  // Carousel elements
  const viewportEl = $("carousel-viewport");
  const trackEl = $("carousel-track");
  const navPrevBtn = $("nav-prev");
  const navNextBtn = $("nav-next");
  const dotBtns = Array.from(document.querySelectorAll(".dot-btn"));

  // Public UI configuration loaded from /api/config
  let uiConfig = {
    device_name: "MY PC",
    cpu_label: "CPU",
    gpu_label: "GPU",
    memory_label: "RAM",
    storage_label: "SSD",
    net_label: "WI-FI / NET",
    stats_cards: ["cpu", "gpu", "ram", "ssd", "net"],
    cpu_temp_source: "auto",
    spotify_mode: "web",
    browser_type: "zen",
    browser_name: "Zen Browser",
    weather_location: "",
    weather_configured: false,
  };

  // State
  let wakeLockSentinel = null;
  let fallbackWakeTimer = null;
  let fallbackWakeStream = null;
  let toastTimer = null;
  let lastTapAt = new WeakMap();

  // Carousel state: track indices are [0=clone3, 1=real1, 2=real2, 3=real3, 4=clone1]
  let cloneOfClock = null;
  let cloneOfMedia = null;
  let currentTrackIndex = 1;
  let isTransitioning = false;
  let transitionFallbackTimer = null;
  let dragState = null;

  // Sparkline ring buffers
  const hist = {
    cpu: new Array(SPARK_MAX_POINTS).fill(0),
    gpu: new Array(SPARK_MAX_POINTS).fill(0),
    ram: new Array(SPARK_MAX_POINTS).fill(0),
    ssdR: new Array(SPARK_MAX_POINTS).fill(0),
    ssdW: new Array(SPARK_MAX_POINTS).fill(0),
    netD: new Array(SPARK_MAX_POINTS).fill(0),
    netU: new Array(SPARK_MAX_POINTS).fill(0),
  };

  // Media state
  let mediaState = {
    has_session: false,
    status: "none",
    position_sec: 0,
    duration_sec: 0,
    can_seek: false,
    artwork_hash: "",
    fetched_at_ms: Date.now(),
  };
  let displayedArtHash = "";
  let isSeeking = false;
  let seekPreviewRatio = 0;
  let lastTitleKey = "";
  let launchingUntilMs = 0;
  let optimisticPlayUntilMs = 0;
  let optimisticPlaying = false;

  // Volume control state
  let volState = { level: 50, muted: false };
  let isAdjustingVol = false;
  let optimisticVolUntilMs = 0;
  let lastVolPostAtMs = 0;

  // Pikachu liquid-wave album visualizer state
  let vizCanvas = null;
  let vizCtx = null;
  let vizRafId = 0;
  let vizPhase = 0;
  let vizPeakTarget = 0;
  let vizLeftTarget = 0;
  let vizRightTarget = 0;
  let vizPeakSmooth = 0;
  let vizLeftSmooth = 0;
  let vizRightSmooth = 0;
  let vizEnergySmooth = 0.08;
  let vizWs = null;
  let vizWsRetryTimer = null;
  let vizLastFrameMs = 0;

  // Works identically on BOTH HTMLElement and SVGElement (svg.hidden does NOT toggle attribute!)
  function setVisible(el, visible) {
    if (!el) return;
    if (visible) {
      el.removeAttribute("hidden");
    } else {
      el.setAttribute("hidden", "");
    }
  }

  // Polling backoff state
  let statsTimer = null;
  let mediaTimer = null;
  let weatherTimer = null;
  let statsBackoffMs = 1000;
  let mediaBackoffMs = 1000;
  let connFailures = 0;

  // ------------------------------------------------------------------------
  // Utilities: Debounce, Toast, Formatters
  // ------------------------------------------------------------------------

  function allowTap(el, minGapMs = TAP_DEBOUNCE_MS) {
    const now = performance.now();
    const prev = lastTapAt.get(el) || 0;
    if (now - prev < minGapMs) return false;
    lastTapAt.set(el, now);
    return true;
  }

  function flashButton(btn) {
    btn.classList.remove("is-flash", "is-tapped");
    void btn.offsetWidth;
    btn.classList.add("is-flash");
    setTimeout(() => btn.classList.remove("is-flash"), 220);
  }

  function showToast(msg, durationMs = 2200) {
    if (!msg) return;
    toastEl.textContent = msg;
    toastEl.classList.add("is-open");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.remove("is-open"), durationMs);
  }

  function formatMMSS(sec) {
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    const mins = Math.floor(s / 60);
    const rem = s % 60;
    return `${mins}:${String(rem).padStart(2, "0")}`;
  }

  function formatDiskSpeed(mbPerSec) {
    const v = Math.max(0, Number(mbPerSec) || 0);
    if (v >= 1024) return `${(v / 1024).toFixed(2)} GB/s`;
    if (v >= 1) return `${v.toFixed(v >= 100 ? 0 : 1)} MB/s`;
    const kb = v * 1024;
    if (kb >= 1) return `${kb.toFixed(kb >= 100 ? 0 : 1)} KB/s`;
    return "0.0 MB/s";
  }

  function formatNetSpeed(bps) {
    const b = Math.max(0, Number(bps) || 0);
    if (b >= 800_000_000) return `${(b / 8_000_000).toFixed(1)} MB/s`;
    if (b >= 1_000_000) return `${(b / 1_000_000).toFixed(b >= 100_000_000 ? 0 : 1)} Mbps`;
    if (b >= 1_000) return `${(b / 1_000).toFixed(b >= 100_000 ? 0 : 1)} Kbps`;
    return `${Math.round(b)} bps`;
  }

  function createSvgEl(tag, attrs = {}) {
    const el = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      el.setAttribute(k, String(v));
    }
    return el;
  }

  // ------------------------------------------------------------------------
  // HARD REQUIREMENT #1: Fullscreen Gate + Orientation Lock + Wake Lock
  // ------------------------------------------------------------------------

  function isFullscreenActive() {
    return Boolean(document.fullscreenElement || document.webkitFullscreenElement);
  }

  async function acquireWakeLock() {
    // 1. Native Screen Wake Lock API (available on HTTPS or localhost / ADB reverse)
    if ("wakeLock" in navigator && typeof navigator.wakeLock.request === "function") {
      try {
        if (wakeLockSentinel) return;
        wakeLockSentinel = await navigator.wakeLock.request("screen");
        wakeLockSentinel.addEventListener("release", () => {
          wakeLockSentinel = null;
        });
        stopFallbackWake();
        return;
      } catch (_) {
        wakeLockSentinel = null;
      }
    }
    // 2. Fallback hidden muted looping canvas/video keep-awake (for plain LAN HTTP)
    startFallbackWake();
  }

  function releaseWakeLock() {
    if (wakeLockSentinel) {
      try {
        wakeLockSentinel.release();
      } catch (_) {
        // ignore
      }
      wakeLockSentinel = null;
    }
    stopFallbackWake();
  }

  function startFallbackWake() {
    if (fallbackWakeTimer) return;
    try {
      const ctx = wakeCanvas.getContext("2d");
      let toggle = false;
      const drawTick = () => {
        if (!ctx) return;
        toggle = !toggle;
        ctx.fillStyle = toggle ? "#161008" : "#171109";
        ctx.fillRect(0, 0, 2, 2);
      };
      drawTick();
      if (typeof wakeCanvas.captureStream === "function") {
        fallbackWakeStream = wakeCanvas.captureStream(1);
        wakeVideo.srcObject = fallbackWakeStream;
        wakeVideo.muted = true;
        wakeVideo.play().catch(() => {});
      }
      fallbackWakeTimer = setInterval(drawTick, 15000);
    } catch (_) {
      // ignore if unsupported
    }
  }

  function stopFallbackWake() {
    if (fallbackWakeTimer) {
      clearInterval(fallbackWakeTimer);
      fallbackWakeTimer = null;
    }
    try {
      wakeVideo.pause();
      wakeVideo.srcObject = null;
    } catch (_) {
      // ignore
    }
    if (fallbackWakeStream) {
      try {
        fallbackWakeStream.getTracks().forEach((t) => t.stop());
      } catch (_) {
        // ignore
      }
      fallbackWakeStream = null;
    }
  }

  function syncFullscreenUI() {
    const active = isFullscreenActive();
    if (active) {
      gateEl.hidden = true;
      dashboardEl.classList.add("is-visible");
      dashboardEl.setAttribute("aria-hidden", "false");
      dashboardEl.removeAttribute("inert");
      gateHint.textContent = "";
      acquireWakeLock();
      // Recenter active slide cleanly after layout becomes visible
      applyTrackTransform(currentTrackIndex, 0, false);
      checkTitleMarquee();
      syncClones();
    } else {
      dashboardEl.classList.remove("is-visible");
      dashboardEl.setAttribute("aria-hidden", "true");
      dashboardEl.setAttribute("inert", "");
      gateEl.hidden = false;
      releaseWakeLock();
    }
  }

  async function enterFullscreen() {
    const root = document.documentElement;
    try {
      if (root.requestFullscreen) {
        await root.requestFullscreen({ navigationUI: "hide" });
      } else if (root.webkitRequestFullscreen) {
        root.webkitRequestFullscreen();
      } else {
        gateHint.textContent = "Fullscreen API not supported in this browser.";
        return;
      }
    } catch (err) {
      gateHint.textContent = "Tap again to enter fullscreen mode.";
      return;
    }

    // Best-effort landscape orientation lock
    try {
      if (screen.orientation && typeof screen.orientation.lock === "function") {
        await screen.orientation.lock("landscape");
      }
    } catch (_) {
      // Expected to fail gracefully on desktop browsers or unlocked webviews
    }

    await acquireWakeLock();
    ensureWallpaperPlaying();
    syncFullscreenUI();
  }

  async function exitFullscreen() {
    try {
      if (document.exitFullscreen) {
        await document.exitFullscreen();
      } else if (document.webkitExitFullscreen) {
        document.webkitExitFullscreen();
      }
    } catch (_) {
      // ignore
    }
    syncFullscreenUI();
  }

  enterFsBtn.addEventListener("click", () => {
    if (!allowTap(enterFsBtn, 250)) return;
    enterFsBtn.classList.add("is-tapped");
    setTimeout(() => enterFsBtn.classList.remove("is-tapped"), 180);
    enterFullscreen();
  });

  exitFsBtn.addEventListener("click", () => {
    if (!allowTap(exitFsBtn, 250)) return;
    exitFullscreen();
  });

  document.addEventListener("fullscreenchange", syncFullscreenUI);
  document.addEventListener("webkitfullscreenchange", syncFullscreenUI);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      ensureWallpaperPlaying();
      if (isFullscreenActive()) {
        acquireWakeLock();
      }
    }
  });

  // ------------------------------------------------------------------------
  // Infinite 3-Screen Carousel ([3', 1, 2, 3, 1'])
  // ------------------------------------------------------------------------

  function stripIds(node) {
    if (node.id) {
      node.removeAttribute("id");
    }
    node.querySelectorAll("[id]").forEach((el) => el.removeAttribute("id"));
    node.setAttribute("aria-hidden", "true");
    return node;
  }

  function setupCarouselClones() {
    const realSlides = Array.from(trackEl.querySelectorAll(".slide"));
    if (realSlides.length !== REAL_SLIDE_COUNT) return;

    const firstClone = stripIds(realSlides[0].cloneNode(true));
    const lastClone = stripIds(realSlides[REAL_SLIDE_COUNT - 1].cloneNode(true));
    firstClone.dataset.clone = "first";
    lastClone.dataset.clone = "last";

    trackEl.insertBefore(lastClone, realSlides[0]);
    trackEl.appendChild(firstClone);

    cloneOfClock = firstClone;
    cloneOfMedia = lastClone;

    currentTrackIndex = 1; // Screen 1 default
    applyTrackTransform(currentTrackIndex, 0, false);
    updatePaginationDots();
  }

  function syncClones() {
    const realSlides = trackEl.querySelectorAll(".slide:not([data-clone])");
    if (realSlides.length !== REAL_SLIDE_COUNT) return;
    if (cloneOfClock) {
      cloneOfClock.innerHTML = realSlides[0].innerHTML;
      stripIds(cloneOfClock);
    }
    if (cloneOfMedia) {
      cloneOfMedia.innerHTML = realSlides[2].innerHTML;
      stripIds(cloneOfMedia);
    }
  }

  function logicalIndexFromTrack(trackIdx) {
    if (trackIdx === 0) return REAL_SLIDE_COUNT - 1;
    if (trackIdx === REAL_SLIDE_COUNT + 1) return 0;
    return trackIdx - 1;
  }

  function updatePaginationDots() {
    const active = logicalIndexFromTrack(currentTrackIndex);
    dotBtns.forEach((btn, idx) => {
      btn.classList.toggle("is-active", idx === active);
    });
  }

  function applyTrackTransform(trackIdx, dragOffsetPx = 0, animate = false) {
    trackEl.classList.toggle("is-animating", animate);
    const width = viewportEl.clientWidth || window.innerWidth;
    const x = -trackIdx * width + dragOffsetPx;
    trackEl.style.transform = `translate3d(${x}px, 0, 0)`;
  }

  function finalizeEdgeSnap() {
    clearTimeout(transitionFallbackTimer);
    isTransitioning = false;
    if (currentTrackIndex === 0) {
      currentTrackIndex = REAL_SLIDE_COUNT;
      applyTrackTransform(currentTrackIndex, 0, false);
    } else if (currentTrackIndex === REAL_SLIDE_COUNT + 1) {
      currentTrackIndex = 1;
      applyTrackTransform(currentTrackIndex, 0, false);
    }
    updatePaginationDots();
    if (logicalIndexFromTrack(currentTrackIndex) === 2) {
      checkTitleMarquee();
    }
  }

  function goToTrackIndex(targetIdx) {
    if (targetIdx < 0 || targetIdx > REAL_SLIDE_COUNT + 1) return;
    // Mirror real clock/media content into clone right before edge glide
    if (targetIdx === 0 || targetIdx === REAL_SLIDE_COUNT + 1) {
      syncClones();
    }
    isTransitioning = true;
    currentTrackIndex = targetIdx;
    updatePaginationDots();
    applyTrackTransform(currentTrackIndex, 0, true);
    clearTimeout(transitionFallbackTimer);
    transitionFallbackTimer = setTimeout(finalizeEdgeSnap, 420);
  }

  function stepSlide(delta) {
    if (isTransitioning) return;
    const next = currentTrackIndex + delta;
    if (next < 0 || next > REAL_SLIDE_COUNT + 1) return;
    goToTrackIndex(next);
  }

  trackEl.addEventListener("transitionend", (e) => {
    if (e.target !== trackEl || e.propertyName !== "transform") return;
    finalizeEdgeSnap();
  });

  // Forgiving pointer/touch swipe handlers tuned for weak/replaced touchscreen
  viewportEl.addEventListener("pointerdown", (e) => {
    if (!isFullscreenActive()) return;
    if (e.target.closest('[data-no-swipe="true"]')) return;
    if (e.pointerType === "mouse" && e.button !== 0) return;

    if (isTransitioning) finalizeEdgeSnap();
    syncClones();

    dragState = {
      pointerId: e.pointerId,
      startX: e.clientX,
      startY: e.clientY,
      startTime: performance.now(),
      dx: 0,
      locked: null, // 'h' | 'v' | null
    };
  });

  viewportEl.addEventListener("pointermove", (e) => {
    if (!dragState || e.pointerId !== dragState.pointerId) return;
    const dx = e.clientX - dragState.startX;
    const dy = e.clientY - dragState.startY;

    if (!dragState.locked) {
      if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
      dragState.locked = Math.abs(dx) >= Math.abs(dy) * 0.9 ? "h" : "v";
    }

    if (dragState.locked === "h") {
      dragState.dx = dx;
      applyTrackTransform(currentTrackIndex, dx, false);
    }
  });

  function finishDrag(e) {
    if (!dragState || (e && e.pointerId !== dragState.pointerId)) return;
    const st = dragState;
    dragState = null;

    if (st.locked !== "h") return;
    const width = viewportEl.clientWidth || window.innerWidth;
    const dt = Math.max(16, performance.now() - st.startTime);
    const velocity = st.dx / dt; // px/ms
    const threshold = Math.max(40, width * 0.08);

    if (st.dx <= -threshold || (velocity < -0.35 && st.dx < -20)) {
      goToTrackIndex(currentTrackIndex + 1);
    } else if (st.dx >= threshold || (velocity > 0.35 && st.dx > 20)) {
      goToTrackIndex(currentTrackIndex - 1);
    } else {
      isTransitioning = true;
      applyTrackTransform(currentTrackIndex, 0, true);
      clearTimeout(transitionFallbackTimer);
      transitionFallbackTimer = setTimeout(finalizeEdgeSnap, 380);
    }
  }

  viewportEl.addEventListener("pointerup", finishDrag);
  viewportEl.addEventListener("pointercancel", finishDrag);

  // Backup navigation controls
  navPrevBtn.addEventListener("click", () => {
    if (!allowTap(navPrevBtn)) return;
    stepSlide(-1);
  });

  navNextBtn.addEventListener("click", () => {
    if (!allowTap(navNextBtn)) return;
    stepSlide(1);
  });

  dotBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      if (!allowTap(btn)) return;
      const targetLogical = Number(btn.dataset.goto);
      if (Number.isNaN(targetLogical)) return;
      goToTrackIndex(targetLogical + 1);
    });
  });

  window.addEventListener("resize", () => {
    applyTrackTransform(currentTrackIndex, 0, false);
    checkTitleMarquee();
  });

  window.addEventListener("keydown", (e) => {
    if (!isFullscreenActive()) return;
    if (e.key === "ArrowLeft") stepSlide(-1);
    if (e.key === "ArrowRight") stepSlide(1);
  });

  // ------------------------------------------------------------------------
  // Screen 1: Analog Clock + Pure Local SVG 7-Segment Digital Clock
  // ------------------------------------------------------------------------

  const SEG_MAP = {
    "0": [1, 1, 1, 1, 1, 1, 0],
    "1": [0, 1, 1, 0, 0, 0, 0],
    "2": [1, 1, 0, 1, 1, 0, 1],
    "3": [1, 1, 1, 1, 0, 0, 1],
    "4": [0, 1, 1, 0, 0, 1, 1],
    "5": [1, 0, 1, 1, 0, 1, 1],
    "6": [1, 0, 1, 1, 1, 1, 1],
    "7": [1, 1, 1, 0, 0, 0, 0],
    "8": [1, 1, 1, 1, 1, 1, 1],
    "9": [1, 1, 1, 1, 0, 1, 1],
  };

  // Clean bevelled 7-segment polygon geometry inside a 56x100 digit box
  const SEG_POLYS = [
    "10,4 46,4 41,11 15,11",     // A (top)
    "48,7 53,12 51,46 45,48 42,43 44,12", // B (top-right)
    "45,52 51,54 49,88 43,93 40,87 42,56", // C (bottom-right)
    "11,89 41,89 44,96 6,96",    // D (bottom)
    "5,54 11,52 14,56 12,87 6,93 3,88", // E (bottom-left)
    "8,7 14,12 12,43 9,48 3,46 5,12",   // F (top-left)
    "12,46 42,46 46,50 41,54 11,54 7,50", // G (middle)
  ];

  const segDigitNodes = [];
  let segColonNodes = [];

  function buildAnalogTicks() {
    const group = $("analog-ticks");
    group.innerHTML = "";
    for (let i = 0; i < 12; i++) {
      const deg = i * 30;
      const isMajor = i % 3 === 0;
      const tickG = createSvgEl("g", { transform: `rotate(${deg} 120 120)` });
      // Crisp hollow-bar / double-line radial ticks matching minimalist clock aesthetic
      const yTop = isMajor ? 18 : 21;
      const h = isMajor ? 22 : 17;
      const w = isMajor ? 7.5 : 5.5;
      tickG.appendChild(
        createSvgEl("rect", {
          x: 120 - w / 2,
          y: yTop,
          width: w,
          height: h,
          rx: 1.5,
          fill: "none",
          stroke: "#FFF8E7",
          "stroke-width": isMajor ? 2.1 : 1.7,
          opacity: isMajor ? 0.98 : 0.85,
        })
      );
      group.appendChild(tickG);
    }
  }

  function buildSevenSegmentClock() {
    const svg = $("seg-clock-svg");
    svg.innerHTML = "";
    // Layout: H H : M M  (smaller bottom-aligned S S)
    const specs = [
      { x: 4, y: 10, scale: 1.02, sec: false },   // H1
      { x: 70, y: 10, scale: 1.02, sec: false },  // H2
      // Colon at x=138
      { x: 160, y: 10, scale: 1.02, sec: false }, // M1
      { x: 226, y: 10, scale: 1.02, sec: false }, // M2
      // Seconds bottom-right baseline
      { x: 306, y: 50, scale: 0.62, sec: true },  // S1
      { x: 350, y: 50, scale: 0.62, sec: true },  // S2
    ];

    // Add colon dots between HH and MM
    const dotTop = createSvgEl("circle", { cx: 144, cy: 40, r: 5.2, class: "seg-on" });
    const dotBot = createSvgEl("circle", { cx: 144, cy: 82, r: 5.2, class: "seg-on" });
    segColonNodes = [dotTop, dotBot];

    // Place viewBox tightly around digits
    svg.setAttribute("viewBox", "0 0 394 118");

    specs.forEach((sp, idx) => {
      const g = createSvgEl("g", {
        transform: `translate(${sp.x}, ${sp.y}) scale(${sp.scale})`,
      });
      const polys = SEG_POLYS.map((pts) => {
        const p = createSvgEl("polygon", {
          points: pts,
          class: "seg-off",
        });
        g.appendChild(p);
        return p;
      });
      segDigitNodes.push({ polys, sec: sp.sec });
      svg.appendChild(g);
      if (idx === 1) {
        svg.appendChild(dotTop);
        svg.appendChild(dotBot);
      }
    });
  }

  function updateClockFace() {
    const now = new Date();
    const h = now.getHours();
    const m = now.getMinutes();
    const s = now.getSeconds();

    // Update analog clock hands
    const hourDeg = ((h % 12) + m / 60 + s / 3600) * 30;
    const minDeg = (m + s / 60) * 6;
    const secDeg = s * 6;
    $("hand-hour").setAttribute("transform", `rotate(${hourDeg.toFixed(2)} 120 120)`);
    $("hand-minute").setAttribute("transform", `rotate(${minDeg.toFixed(2)} 120 120)`);
    $("hand-second").setAttribute("transform", `rotate(${secDeg.toFixed(2)} 120 120)`);

    // Update 7-segment digital clock
    const str = `${String(h).padStart(2, "0")}${String(m).padStart(2, "0")}${String(s).padStart(2, "0")}`;
    for (let i = 0; i < 6; i++) {
      const pattern = SEG_MAP[str[i]] || SEG_MAP["0"];
      const node = segDigitNodes[i];
      if (!node) continue;
      const onClass = node.sec ? "seg-sec-on" : "seg-on";
      for (let seg = 0; seg < 7; seg++) {
        node.polys[seg].setAttribute("class", pattern[seg] ? onClass : "seg-off");
      }
    }

    // Subtle colon pulse on odd seconds
    const colonClass = s % 2 === 0 ? "seg-on" : "seg-on seg-colon-dim";
    segColonNodes.forEach((c) => c.setAttribute("class", colonClass));

    // Format date: e.g. Monday, 01.01.2026
    const dayName = now.toLocaleDateString("en-US", { weekday: "long" });
    const dd = String(now.getDate()).padStart(2, "0");
    const mm = String(now.getMonth() + 1).padStart(2, "0");
    const yyyy = now.getFullYear();
    $("clock-date").textContent = `${dayName}, ${dd}.${mm}.${yyyy}`;
  }

  function startClockTicker() {
    updateClockFace();
    const scheduleNext = () => {
      const delay = 1005 - new Date().getMilliseconds();
      setTimeout(() => {
        updateClockFace();
        scheduleNext();
      }, delay);
    };
    scheduleNext();
  }

  // ------------------------------------------------------------------------
  // Weather Badge (Open-Meteo cached on backend)
  // ------------------------------------------------------------------------

  function weatherSvgForCode(code, isDay) {
    if (code === null || code === undefined) {
      return `<svg viewBox="0 0 32 32"><path d="M9 22h14a5 5 0 0 0 1-9.9A6.5 6.5 0 0 0 11 11a4.5 4.5 0 0 0-2 11z" fill="rgba(255,248,231,0.55)" stroke="#FFD43B" stroke-width="1.4"/></svg>`;
    }
    if (code === 0 || code === 1) {
      if (isDay) {
        return `<svg viewBox="0 0 32 32"><circle cx="16" cy="16" r="6.5" fill="#FFD43B"/><g stroke="#FFA500" stroke-width="2" stroke-linecap="round"><line x1="16" y1="3" x2="16" y2="6.5"/><line x1="16" y1="25.5" x2="16" y2="29"/><line x1="3" y1="16" x2="6.5" y2="16"/><line x1="25.5" y1="16" x2="29" y2="16"/><line x1="6.8" y1="6.8" x2="9.3" y2="9.3"/><line x1="22.7" y1="22.7" x2="25.2" y2="25.2"/><line x1="25.2" y1="6.8" x2="22.7" y2="9.3"/><line x1="9.3" y1="22.7" x2="6.8" y2="25.2"/></g></svg>`;
      }
      return `<svg viewBox="0 0 32 32"><path d="M21 6.5A10 10 0 1 0 25.5 21 8 8 0 0 1 21 6.5z" fill="#FFD43B" stroke="#FFF8E7" stroke-width="1"/></svg>`;
    }
    if (code === 2) {
      return `<svg viewBox="0 0 32 32"><circle cx="11.5" cy="12" r="5" fill="${isDay ? "#FFD43B" : "#FFE899"}"/><path d="M10 23h13a4.5 4.5 0 0 0 .8-8.9A5.8 5.8 0 0 0 12.6 13a4 4 0 0 0-2.6 10z" fill="#FFF8E7" fill-opacity="0.9"/></svg>`;
    }
    if (code === 3 || code === 45 || code === 48) {
      return `<svg viewBox="0 0 32 32"><path d="M8 23h16a5 5 0 0 0 .8-9.9 6.2 6.2 0 0 0-12-1.2A4.5 4.5 0 0 0 8 23z" fill="#FFF8E7" fill-opacity="0.82"/></svg>`;
    }
    if (code >= 95) {
      return `<svg viewBox="0 0 32 32"><path d="M7.5 19h17a4.5 4.5 0 0 0 .7-8.9 6 6 0 0 0-11.6-1A4.2 4.2 0 0 0 7.5 19z" fill="#FFE0A0" fill-opacity="0.85"/><path d="M16.5 18l-4 7h3.5l-1 5 5-7.5h-3.6z" fill="#FFD43B"/></svg>`;
    }
    // Drizzle / rain / showers
    return `<svg viewBox="0 0 32 32"><path d="M7.5 18.5h17a4.4 4.4 0 0 0 .7-8.7 5.8 5.8 0 0 0-11.4-.9A4.1 4.1 0 0 0 7.5 18.5z" fill="#FFF8E7" fill-opacity="0.86"/><g stroke="#FFD43B" stroke-width="2" stroke-linecap="round"><line x1="11" y1="22" x2="9.5" y2="26.5"/><line x1="16.5" y1="22" x2="15" y2="26.5"/><line x1="22" y1="22" x2="20.5" y2="26.5"/></g></svg>`;
  }

  async function pollWeather() {
    try {
      const resp = await fetch("/api/weather", { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const w = await resp.json();
      $("weather-icon").innerHTML = weatherSvgForCode(w.weather_code, w.is_day);
      $("weather-temp").textContent =
        w.temp_c !== null && w.temp_c !== undefined ? `${Math.round(w.temp_c)}°C` : "--°C";
      $("weather-loc").textContent = w.location || uiConfig.weather_location || "Local Weather";

      const parts = [];
      if (w.condition) parts.push(w.condition);
      if (w.feels_like_c !== null && w.feels_like_c !== undefined) {
        parts.push(`Feels ${Math.round(w.feels_like_c)}°`);
      }
      if (w.humidity_pct !== null && w.humidity_pct !== undefined) {
        parts.push(`${w.humidity_pct}% RH`);
      }
      $("weather-sub").textContent = parts.join(" • ") || "Local weather";
      $("weather-stale").hidden = !w.stale;
    } catch (_) {
      $("weather-stale").hidden = false;
    } finally {
      clearTimeout(weatherTimer);
      weatherTimer = setTimeout(pollWeather, WEATHER_POLL_MS);
    }
  }

  // ------------------------------------------------------------------------
  // Phone Battery Badge (navigator.getBattery)
  // ------------------------------------------------------------------------

  async function initBattery() {
    if (typeof navigator.getBattery !== "function") return;
    const badge = $("battery-badge");
    const text = $("battery-text");
    try {
      const bat = await navigator.getBattery();
      const render = () => {
        const pct = Math.round((bat.level || 0) * 100);
        text.textContent = bat.charging ? `${pct}% • Charging` : `${pct}%`;
        badge.classList.toggle("is-low", !bat.charging && pct <= 20);
        badge.hidden = false;
      };
      render();
      bat.addEventListener("levelchange", render);
      bat.addEventListener("chargingchange", render);
    } catch (_) {
      badge.hidden = true;
    }
  }

  // ------------------------------------------------------------------------
  // Screen 2: Hardware Stats, Radial Arc Gauges, Rolling Sparklines
  // ------------------------------------------------------------------------

  const arcLengths = new Map();

  function setArcGauge(pathId, cardId, tempC, pctValue) {
    const path = $(pathId);
    const card = $(cardId);
    if (!path || !card) return;
    if (!arcLengths.has(pathId)) {
      arcLengths.set(pathId, path.getTotalLength());
      const len = arcLengths.get(pathId);
      path.style.strokeDasharray = `${len}`;
    }
    const len = arcLengths.get(pathId);
    // Drive arc fill from temp (30..100°C mapped smoothly) or load % if temp unavailable
    let ratio = 0;
    if (tempC !== null && tempC !== undefined) {
      ratio = Math.max(0.04, Math.min(1, (tempC - 25) / 72));
    } else if (pctValue !== null && pctValue !== undefined) {
      ratio = Math.max(0.02, Math.min(1, pctValue / 100));
    }
    path.style.strokeDashoffset = `${len * (1 - ratio)}`;

    card.classList.remove("is-warm", "is-hot");
    if (tempC !== null && tempC !== undefined) {
      if (tempC > 88) {
        card.classList.add("is-hot");
      } else if (tempC >= 75) {
        card.classList.add("is-warm");
      }
    }
  }

  function pushHist(arr, val) {
    arr.push(Number(val) || 0);
    if (arr.length > SPARK_MAX_POINTS) arr.shift();
  }

  function drawSparkline(svgId, seriesList, minFloor = 10, fillPrimary = true) {
    const svg = $(svgId);
    if (!svg) return;
    const vb = (svg.getAttribute("viewBox") || "0 0 120 24").split(" ").map(Number);
    const W = vb[2] || 120;
    const H = vb[3] || 24;
    const padY = 2;

    let maxVal = minFloor;
    for (const s of seriesList) {
      for (const v of s.data) {
        if (v > maxVal) maxVal = v;
      }
    }
    maxVal *= 1.08;

    let html = "";
    seriesList.forEach((s, sIdx) => {
      const n = s.data.length;
      if (n < 2) return;
      const pts = s.data.map((v, i) => {
        const x = (i / (n - 1)) * W;
        const y = H - padY - (Math.max(0, v) / maxVal) * (H - padY * 2);
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      });
      if (fillPrimary && sIdx === 0) {
        const area = `M0,${H} L${pts.join(" L")} L${W},${H} Z`;
        html += `<path d="${area}" fill="${s.fill || "rgba(255,212,59,0.16)"}" />`;
      }
      html += `<polyline points="${pts.join(" ")}" fill="none" stroke="${s.stroke}" stroke-width="${s.width || 1.8}" stroke-linecap="round" stroke-linejoin="round" />`;
    });
    svg.innerHTML = html;
  }

  function renderStats(d) {
    // CPU
    const cpuTemp = d.cpu?.temp_c;
    const cpuLoad = Number(d.cpu?.load_pct ?? 0);
    const cpuName = d.cpu?.name || uiConfig.cpu_label || "CPU";
    const cpuLabelEl = $("cpu-label");
    if (cpuLabelEl) {
      cpuLabelEl.textContent = cpuName && cpuName.toUpperCase() !== "CPU"
        ? `CPU • ${cpuName.toUpperCase()}`
        : "CPU";
    }
    $("cpu-temp").textContent = cpuTemp !== null && cpuTemp !== undefined ? `${Math.round(cpuTemp)}°C` : "--°C";
    $("cpu-load").textContent = `${Math.round(cpuLoad)}% load`;
    $("cpu-temp-hint").hidden =
      (cpuTemp !== null && cpuTemp !== undefined) ||
      uiConfig.cpu_temp_source === "none" ||
      !(uiConfig.stats_cards || []).includes("cpu");
    const srcMap = { amd_igpu: "iGPU", lhm: "LHM", lhm_wmi: "LHM", ohm_wmi: "OHM", acpi: "ACPI", none: "LIVE" };
    $("cpu-source-badge").textContent = srcMap[d.cpu?.temp_source] || "LIVE";
    setArcGauge("cpu-arc", "cpu-card", cpuTemp, cpuLoad);
    pushHist(hist.cpu, cpuLoad);
    drawSparkline("cpu-spark", [
      { data: hist.cpu, stroke: "#FFD43B", fill: "rgba(255,212,59,0.18)", width: 1.7 },
    ], 100);

    // GPU
    const gpuTemp = d.gpu?.temp_c;
    const gpuLoad = Number(d.gpu?.load_pct ?? 0);
    const gpuName = d.gpu?.name || uiConfig.gpu_label || "GPU";
    const vramTotalMb = Number(d.gpu?.vram_total_mb || 0);
    const vramBadgeEl = $("gpu-vram-badge");
    $("gpu-label").textContent = gpuName && gpuName.toUpperCase() !== "GPU"
      ? `GPU • ${gpuName}`
      : "GPU";
    if (vramBadgeEl) {
      if (vramTotalMb > 0) {
        const vramUsedG = ((d.gpu?.vram_used_mb || 0) / 1024).toFixed(1);
        const vramTotalG = (vramTotalMb / 1024).toFixed(1);
        vramBadgeEl.textContent = `${vramUsedG} / ${vramTotalG}G`;
        vramBadgeEl.hidden = false;
      } else {
        vramBadgeEl.hidden = true;
      }
    }
    $("gpu-temp").textContent = gpuTemp !== null && gpuTemp !== undefined ? `${Math.round(gpuTemp)}°C` : "--°C";
    $("gpu-load").textContent = `${Math.round(gpuLoad)}% load`;
    setArcGauge("gpu-arc", "gpu-card", gpuTemp, gpuLoad);
    pushHist(hist.gpu, gpuLoad);
    drawSparkline("gpu-spark", [
      { data: hist.gpu, stroke: "#FFA500", fill: "rgba(255,165,0,0.18)", width: 1.7 },
    ], 100);

    // RAM
    const ramUsed = Number(d.ram?.used_gb ?? 0);
    const ramTotal = Number(d.ram?.total_gb ?? 16);
    const ramPct = Number(d.ram?.percent ?? 0);
    $("ram-used").textContent = ramUsed.toFixed(1);
    $("ram-total").textContent = `/ ${ramTotal.toFixed(1)} GB`;
    $("ram-pct").textContent = `${Math.round(ramPct)}%`;
    $("ram-free").textContent = `${Math.max(0, ramTotal - ramUsed).toFixed(1)} GB free`;
    $("ram-bar").style.width = `${Math.max(2, Math.min(100, ramPct))}%`;
    pushHist(hist.ram, ramPct);
    drawSparkline("ram-spark", [
      { data: hist.ram, stroke: "#FFD43B", fill: "rgba(255,193,7,0.20)", width: 1.9 },
    ], 100);

    // SSD R/W
    const ssdR = Number(d.ssd?.read_mb_s ?? 0);
    const ssdW = Number(d.ssd?.write_mb_s ?? 0);
    $("ssd-read").textContent = formatDiskSpeed(ssdR);
    $("ssd-write").textContent = formatDiskSpeed(ssdW);
    pushHist(hist.ssdR, ssdR);
    pushHist(hist.ssdW, ssdW);
    const ssdPeak = Math.max(50, ...hist.ssdR, ...hist.ssdW);
    $("ssd-read-bar").style.width = `${Math.max(2, Math.min(100, (ssdR / ssdPeak) * 100))}%`;
    $("ssd-write-bar").style.width = `${Math.max(2, Math.min(100, (ssdW / ssdPeak) * 100))}%`;
    drawSparkline("ssd-spark", [
      { data: hist.ssdR, stroke: "#FFD43B", fill: "rgba(255,212,59,0.16)", width: 1.8 },
      { data: hist.ssdW, stroke: "#FF7A00", width: 1.7 },
    ], 10);

    // Wi-Fi Down/Up
    const downBps = Number(d.net?.down_bps ?? 0);
    const upBps = Number(d.net?.up_bps ?? 0);
    $("net-iface").textContent = d.net?.interface || "Wi-Fi";
    $("net-down").textContent = formatNetSpeed(downBps);
    $("net-up").textContent = formatNetSpeed(upBps);
    pushHist(hist.netD, downBps / 1_000_000); // Mbps for spark scale
    pushHist(hist.netU, upBps / 1_000_000);
    const netPeak = Math.max(2, ...hist.netD, ...hist.netU);
    $("net-down-bar").style.width = `${Math.max(2, Math.min(100, ((downBps / 1_000_000) / netPeak) * 100))}%`;
    $("net-up-bar").style.width = `${Math.max(2, Math.min(100, ((upBps / 1_000_000) / netPeak) * 100))}%`;
    drawSparkline("net-spark", [
      { data: hist.netD, stroke: "#FFD43B", fill: "rgba(255,212,59,0.16)", width: 1.8 },
      { data: hist.netU, stroke: "#FF7A00", width: 1.7 },
    ], 1);
  }

  function noteConnOk() {
    connFailures = 0;
    statsBackoffMs = 1000;
    connPill.hidden = true;
  }

  function noteConnFail() {
    connFailures += 1;
    if (connFailures >= 2) {
      connPill.hidden = false;
    }
    statsBackoffMs = Math.min(10000, Math.round(statsBackoffMs * 1.5));
  }

  async function pollStats() {
    try {
      const resp = await fetch("/api/stats", { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      renderStats(data);
      noteConnOk();
    } catch (_) {
      noteConnFail();
    } finally {
      clearTimeout(statsTimer);
      statsTimer = setTimeout(pollStats, statsBackoffMs);
    }
  }

  // ------------------------------------------------------------------------
  // Screen 3: Spotify (Zen Browser) Controller
  // ------------------------------------------------------------------------

  function checkTitleMarquee() {
    const wrap = $("title-wrap");
    const titleEl = $("media-title");
    if (!wrap || !titleEl) return;
    titleEl.classList.remove("is-marquee");
    titleEl.style.removeProperty("--marquee-shift");
    titleEl.style.removeProperty("--marquee-dur");
    requestAnimationFrame(() => {
      const overflow = titleEl.scrollWidth - wrap.clientWidth;
      if (overflow > 12) {
        const dur = Math.max(8, Math.min(22, overflow / 18 + 6));
        titleEl.style.setProperty("--marquee-shift", `${overflow + 18}px`);
        titleEl.style.setProperty("--marquee-dur", `${dur.toFixed(1)}s`);
        titleEl.classList.add("is-marquee");
      }
    });
  }

  function getInterpolatedPosition() {
    if (isSeeking && mediaState.duration_sec > 0) {
      return seekPreviewRatio * mediaState.duration_sec;
    }
    let pos = Number(mediaState.position_sec) || 0;
    if (mediaState.status === "playing") {
      const elapsed = Math.max(0, (Date.now() - mediaState.fetched_at_ms) / 1000);
      pos += elapsed;
    }
    if (mediaState.duration_sec > 0) {
      pos = Math.min(mediaState.duration_sec, pos);
    }
    return Math.max(0, pos);
  }

  function renderSeekBar() {
    const dur = Number(mediaState.duration_sec) || 0;
    const pos = getInterpolatedPosition();
    const pct = dur > 0 ? Math.max(0, Math.min(100, (pos / dur) * 100)) : 0;
    $("seek-fill").style.width = `${pct}%`;
    $("seek-thumb").style.left = `${pct}%`;
    $("media-pos").textContent = formatMMSS(pos);
    $("media-dur").textContent = formatMMSS(dur);
  }

  function renderMedia(d) {
    mediaState = {
      ...d,
      fetched_at_ms: Date.now(),
    };

    const activeEl = $("media-active");
    const emptyEl = $("media-empty");

    if (!d.has_session) {
      activeEl.hidden = true;
      emptyEl.hidden = false;
      displayedArtHash = "";
      if (Date.now() > launchingUntilMs) {
        $("empty-status").textContent =
          uiConfig.spotify_mode === "app"
            ? "Tap below to launch the Spotify app and take control here"
            : "Tap below to launch Spotify Web and take control here";
        $("launch-spotify-btn").disabled = false;
      }
      return;
    }

    // Active session detected -> switch cleanly to State A
    launchingUntilMs = 0;
    $("launch-spotify-btn").disabled = false;
    setVisible(activeEl, true);
    setVisible(emptyEl, false);

    // Honor brief optimistic play/pause toggle so an in-flight poll doesn't flicker back
    let isPlaying = d.status === "playing";
    if (Date.now() < optimisticPlayUntilMs) {
      isPlaying = optimisticPlaying;
      mediaState.status = isPlaying ? "playing" : "paused";
    }

    const sourceLabel = d.source
      ? `${d.source} • Windows Media`
      : "Windows Media";
    $("media-source-badge").textContent = sourceLabel;
    $("media-status-dot").classList.toggle("is-paused", !isPlaying);

    // Title & Artist
    const titleKey = `${d.title}|${d.artist}`;
    if (titleKey !== lastTitleKey) {
      lastTitleKey = titleKey;
      $("media-title").textContent = d.title || "Untitled";
      $("media-artist").textContent = d.artist || d.album || "";
      checkTitleMarquee();
    }

    // Album art vs Spinning Pikachu vinyl (use setVisible so SVGElement hides properly!)
    const artImg = $("media-art-img");
    const vinyl = $("media-vinyl");
    if (d.has_artwork && d.artwork_hash) {
      if (displayedArtHash !== d.artwork_hash) {
        displayedArtHash = d.artwork_hash;
        artImg.src = `/api/media/artwork?h=${encodeURIComponent(d.artwork_hash)}`;
      }
      setVisible(artImg, true);
      setVisible(vinyl, false);
      vinyl.classList.remove("is-spinning");
    } else {
      displayedArtHash = "";
      artImg.removeAttribute("src");
      setVisible(artImg, false);
      setVisible(vinyl, true);
      vinyl.classList.toggle("is-spinning", isPlaying);
    }

    // Play / Pause icon swap (SVGElement requires setAttribute/removeAttribute("hidden")!)
    setVisible($("icon-play"), !isPlaying);
    setVisible($("icon-pause"), isPlaying);

    // Sync Windows master volume slider (unless user is actively dragging)
    if (d.volume && d.volume.level !== null && d.volume.level !== undefined) {
      if (!isAdjustingVol && Date.now() >= optimisticVolUntilMs) {
        volState.level = Math.max(0, Math.min(100, Math.round(d.volume.level)));
        volState.muted = Boolean(d.volume.muted);
        renderVolumeUI();
      }
    }

    renderSeekBar();
  }

  function renderVolumeUI() {
    const lvl = Math.max(0, Math.min(100, Math.round(volState.level)));
    const muted = Boolean(volState.muted) || lvl === 0;
    const bar = $("vol-bar");
    const fill = $("vol-fill");
    const thumb = $("vol-thumb");
    const pct = $("vol-pct");
    if (!bar || !fill || !thumb || !pct) return;

    fill.style.width = `${lvl}%`;
    thumb.style.left = `${lvl}%`;
    bar.classList.toggle("is-muted", muted);
    bar.setAttribute("aria-valuenow", String(lvl));
    pct.textContent = volState.muted ? "MUTE" : `${lvl}%`;

    setVisible($("vol-icon-muted"), muted);
    setVisible($("vol-icon-low"), !muted && lvl < 50);
    setVisible($("vol-icon-high"), !muted && lvl >= 50);
  }

  async function postVolume(payload) {
    try {
      const resp = await fetch("/api/volume", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const res = await resp.json();
      if (!res.ok) {
        showToast(res.message || "Volume unavailable");
      }
    } catch (_) {
      showToast("Laptop disconnected");
    }
  }

  $("media-art-img").addEventListener("error", () => {
    displayedArtHash = "";
    setVisible($("media-art-img"), false);
    setVisible($("media-vinyl"), true);
    $("media-vinyl").classList.toggle("is-spinning", mediaState.status === "playing");
  });

  async function pollMedia() {
    try {
      const resp = await fetch("/api/media", { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      mediaBackoffMs = 1000;
      renderMedia(data);
    } catch (_) {
      mediaBackoffMs = Math.min(10000, Math.round(mediaBackoffMs * 1.5));
    } finally {
      clearTimeout(mediaTimer);
      mediaTimer = setTimeout(pollMedia, mediaBackoffMs);
    }
  }

  async function sendMediaAction(action, extra = {}) {
    try {
      const resp = await fetch("/api/media/control", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, ...extra }),
      });
      const res = await resp.json();
      if (!res.ok) {
        showToast(res.message || "Action not supported");
      } else if (action === "seek_back" || action === "seek_forward" || action === "seek_to") {
        if (typeof res.position_sec === "number") {
          mediaState.position_sec = res.position_sec;
          mediaState.fetched_at_ms = Date.now();
          renderSeekBar();
        }
      }
      // Quick refresh after control
      setTimeout(pollMedia, 220);
    } catch (_) {
      showToast("Laptop disconnected");
    }
  }

  // Bind all 5 oversized transport buttons with 180ms debounce
  document.querySelectorAll(".ctrl-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (!allowTap(btn, TAP_DEBOUNCE_MS)) return;
      flashButton(btn);
      const action = btn.dataset.action;
      if (!action) return;
      // Optimistic icon toggle for snappy feel
      if (action === "play_pause") {
        const willPlay = mediaState.status !== "playing";
        optimisticPlaying = willPlay;
        optimisticPlayUntilMs = Date.now() + 900;
        mediaState.status = willPlay ? "playing" : "paused";
        setVisible($("icon-play"), !willPlay);
        setVisible($("icon-pause"), willPlay);
        $("media-status-dot").classList.toggle("is-paused", !willPlay);
        $("media-vinyl").classList.toggle("is-spinning", willPlay);
      }
      sendMediaAction(action);
    });
  });

  // Seek progress bar dragging (ignores carousel swipe)
  const seekBar = $("seek-bar");
  function seekRatioFromEvent(e) {
    const rect = seekBar.getBoundingClientRect();
    if (rect.width <= 0) return 0;
    return Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
  }

  seekBar.addEventListener("pointerdown", (e) => {
    e.stopPropagation();
    if (!mediaState.has_session || !mediaState.duration_sec) return;
    isSeeking = true;
    seekBar.classList.add("is-dragging");
    seekPreviewRatio = seekRatioFromEvent(e);
    renderSeekBar();
    try {
      seekBar.setPointerCapture(e.pointerId);
    } catch (_) {
      // ignore
    }
  });

  seekBar.addEventListener("pointermove", (e) => {
    if (!isSeeking) return;
    e.stopPropagation();
    seekPreviewRatio = seekRatioFromEvent(e);
    renderSeekBar();
  });

  function endSeek(e) {
    if (!isSeeking) return;
    e.stopPropagation();
    isSeeking = false;
    seekBar.classList.remove("is-dragging");
    const targetSec = seekPreviewRatio * (mediaState.duration_sec || 0);
    if (!mediaState.can_seek) {
      showToast("Seek not supported for this track");
      renderSeekBar();
      return;
    }
    sendMediaAction("seek_to", { position_sec: targetSec });
  }

  seekBar.addEventListener("pointerup", endSeek);
  seekBar.addEventListener("pointercancel", () => {
    isSeeking = false;
    seekBar.classList.remove("is-dragging");
    renderSeekBar();
  });

  // Touch-friendly Volume Slider (throttled live updates, ignores carousel swipe)
  const volBar = $("vol-bar");
  const volMuteBtn = $("vol-mute-btn");

  function volLevelFromEvent(e) {
    const rect = volBar.getBoundingClientRect();
    if (rect.width <= 0) return volState.level;
    return Math.round(Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width)) * 100);
  }

  volBar.addEventListener("pointerdown", (e) => {
    e.stopPropagation();
    isAdjustingVol = true;
    volBar.classList.add("is-dragging");
    const lvl = volLevelFromEvent(e);
    volState.level = lvl;
    if (lvl > 0) volState.muted = false;
    renderVolumeUI();
    try {
      volBar.setPointerCapture(e.pointerId);
    } catch (_) {
      // ignore
    }
    lastVolPostAtMs = performance.now();
    postVolume(lvl > 0 ? { level: lvl, muted: false } : { level: 0 });
  });

  volBar.addEventListener("pointermove", (e) => {
    if (!isAdjustingVol) return;
    e.stopPropagation();
    const lvl = volLevelFromEvent(e);
    volState.level = lvl;
    if (lvl > 0) volState.muted = false;
    renderVolumeUI();
    const now = performance.now();
    if (now - lastVolPostAtMs >= 65) {
      lastVolPostAtMs = now;
      postVolume(lvl > 0 ? { level: lvl, muted: false } : { level: 0 });
    }
  });

  function endVolDrag(e) {
    if (!isAdjustingVol) return;
    e.stopPropagation();
    isAdjustingVol = false;
    volBar.classList.remove("is-dragging");
    const lvl = volLevelFromEvent(e);
    volState.level = lvl;
    if (lvl > 0) volState.muted = false;
    optimisticVolUntilMs = Date.now() + 800;
    renderVolumeUI();
    postVolume(lvl > 0 ? { level: lvl, muted: false } : { level: 0 });
  }

  volBar.addEventListener("pointerup", endVolDrag);
  volBar.addEventListener("pointercancel", () => {
    isAdjustingVol = false;
    volBar.classList.remove("is-dragging");
    renderVolumeUI();
  });

  volMuteBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    if (!allowTap(volMuteBtn, TAP_DEBOUNCE_MS)) return;
    const nextMuted = !volState.muted;
    volState.muted = nextMuted;
    optimisticVolUntilMs = Date.now() + 800;
    renderVolumeUI();
    postVolume({ muted: nextMuted });
  });

  // Launch Spotify Web on Zen Browser button (State B)
  const launchBtn = $("launch-spotify-btn");
  launchBtn.addEventListener("click", async () => {
    if (!allowTap(launchBtn, 400)) return;
    flashButton(launchBtn);
    launchBtn.disabled = true;
    launchingUntilMs = Date.now() + 12000;
    const isApp = uiConfig.spotify_mode === "app";
    const browserName = uiConfig.browser_name || "Browser";
    const launchingText = isApp
      ? "Launching Spotify app…"
      : `Launching Spotify on ${browserName}…`;
    $("empty-status").textContent = launchingText;
    try {
      const resp = await fetch("/api/media/launch", { method: "POST" });
      const res = await resp.json();
      $("empty-status").textContent = res.message || launchingText;
      showToast(res.message || "Launching Spotify…");
      setTimeout(pollMedia, 1500);
    } catch (_) {
      launchingUntilMs = 0;
      launchBtn.disabled = false;
      $("empty-status").textContent = "Could not reach laptop server — retrying…";
      showToast("Laptop disconnected");
    }
  });

  // Local 1-second progress interpolation tick
  setInterval(() => {
    if (mediaState.has_session && mediaState.status === "playing" && !isSeeking) {
      renderSeekBar();
    }
  }, 500);

  // ------------------------------------------------------------------------
  // Pikachu Yellowish-Orange Liquid-Wave Album Visualizer (/ws/audio)
  // ------------------------------------------------------------------------

  function connectAudioWs() {
    if (vizWs && (vizWs.readyState === WebSocket.OPEN || vizWs.readyState === WebSocket.CONNECTING)) {
      return;
    }
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${window.location.host}/ws/audio`;
    try {
      const ws = new WebSocket(url);
      vizWs = ws;
      ws.onmessage = (evt) => {
        try {
          const msg = JSON.parse(evt.data);
          vizPeakTarget = Math.max(0, Math.min(1, Number(msg.p) || 0));
          vizLeftTarget = Math.max(0, Math.min(1, Number(msg.l) || vizPeakTarget));
          vizRightTarget = Math.max(0, Math.min(1, Number(msg.r) || vizPeakTarget));
        } catch (_) {
          // ignore malformed frame
        }
      };
      ws.onclose = () => {
        vizWs = null;
        clearTimeout(vizWsRetryTimer);
        vizWsRetryTimer = setTimeout(connectAudioWs, 2500);
      };
      ws.onerror = () => {
        try { ws.close(); } catch (_) {}
      };
    } catch (_) {
      clearTimeout(vizWsRetryTimer);
      vizWsRetryTimer = setTimeout(connectAudioWs, 3500);
    }
  }

  // Generate closed smooth rounded-rectangle point + outward normal for parameter t in [0, 1)
  function roundedRectPoint(t, halfW, halfH, radius) {
    const r = Math.min(radius, halfW, halfH);
    const sw = (halfW - r) * 2;
    const sh = (halfH - r) * 2;
    const arc = 0.5 * Math.PI * r;
    const perim = 2 * sw + 2 * sh + 4 * arc;
    let d = ((t % 1) + 1) % 1 * perim;

    // Start at top-center moving clockwise: top -> TR -> right -> BR -> bottom -> BL -> left -> TL
    const topHalf = sw * 0.5;
    if (d < topHalf) {
      return { x: d, y: -halfH, nx: 0, ny: -1, edge: "top" };
    }
    d -= topHalf;
    if (d < arc) {
      const a = -Math.PI / 2 + d / r;
      const nx = Math.cos(a), ny = Math.sin(a);
      return { x: (halfW - r) + nx * r, y: -(halfH - r) + ny * r, nx, ny, edge: "top" };
    }
    d -= arc;
    if (d < sh) {
      return { x: halfW, y: -(halfH - r) + d, nx: 1, ny: 0, edge: "right" };
    }
    d -= sh;
    if (d < arc) {
      const a = d / r;
      const nx = Math.cos(a), ny = Math.sin(a);
      return { x: (halfW - r) + nx * r, y: (halfH - r) + ny * r, nx, ny, edge: "right" };
    }
    d -= arc;
    if (d < sw) {
      return { x: (halfW - r) - d, y: halfH, nx: 0, ny: 1, edge: "bottom" };
    }
    d -= sw;
    if (d < arc) {
      const a = Math.PI / 2 + d / r;
      const nx = Math.cos(a), ny = Math.sin(a);
      return { x: -(halfW - r) + nx * r, y: (halfH - r) + ny * r, nx, ny, edge: "bottom" };
    }
    d -= arc;
    if (d < sh) {
      return { x: -halfW, y: (halfH - r) - d, nx: -1, ny: 0, edge: "left" };
    }
    d -= sh;
    if (d < arc) {
      const a = Math.PI + d / r;
      const nx = Math.cos(a), ny = Math.sin(a);
      return { x: -(halfW - r) + nx * r, y: -(halfH - r) + ny * r, nx, ny, edge: "left" };
    }
    d -= arc;
    return { x: -(halfW - r) + d, y: -halfH, nx: 0, ny: -1, edge: "top" };
  }

  function traceAuraLayer(ctx, cx, cy, halfSize, cornerR, baseExpand, amp, phaseOffset, freqScale, lrBias) {
    const N = 96;
    const pts = [];
    for (let i = 0; i < N; i++) {
      const t = i / N;
      const ang = t * Math.PI * 2;
      const base = roundedRectPoint(t, halfSize, halfSize, cornerR);

      // Weight sides & top higher, bottom softer (matching reference aura silhouette)
      let edgeWeight = 1.0;
      if (base.ny < -0.55) edgeWeight = 1.24;
      else if (Math.abs(base.nx) > 0.55) edgeWeight = 1.12;
      else if (base.ny > 0.55) edgeWeight = 0.72;

      // Stereo left/right boost
      const stereo = base.nx < -0.2 ? lrBias.l : base.nx > 0.2 ? lrBias.r : 0.5 * (lrBias.l + lrBias.r);

      const wave =
        0.48 * Math.sin(ang * 3 * freqScale + phaseOffset) +
        0.30 * Math.cos(ang * 5 * freqScale - phaseOffset * 1.35) +
        0.22 * Math.sin(ang * 8 * freqScale + phaseOffset * 2.1 + 1.2);

      const crest = Math.max(-0.28, wave * 0.65 + 0.52);
      const disp = baseExpand + amp * edgeWeight * (0.45 + 0.55 * stereo) * crest;
      pts.push({
        x: cx + base.x + base.nx * disp,
        y: cy + base.y + base.ny * disp,
      });
    }

    ctx.beginPath();
    // Smooth closed quadratic spline through midpoints
    const last = pts[N - 1];
    const first = pts[0];
    ctx.moveTo((last.x + first.x) * 0.5, (last.y + first.y) * 0.5);
    for (let i = 0; i < N; i++) {
      const p0 = pts[i];
      const p1 = pts[(i + 1) % N];
      ctx.quadraticCurveTo(p0.x, p0.y, (p0.x + p1.x) * 0.5, (p0.y + p1.y) * 0.5);
    }
    ctx.closePath();
  }

  function renderVisualizerFrame(nowMs) {
    vizRafId = requestAnimationFrame(renderVisualizerFrame);

    // Save battery/CPU when not viewing Screen 3 in fullscreen
    if (!vizCanvas || !vizCtx || !isFullscreenActive() || !mediaState.has_session) {
      return;
    }
    if (logicalIndexFromTrack(currentTrackIndex) !== 2 && !isTransitioning && !dragState) {
      return;
    }

    const dt = Math.min(0.05, Math.max(0.008, (nowMs - (vizLastFrameMs || nowMs)) / 1000));
    vizLastFrameMs = nowMs;

    const isPlaying = mediaState.status === "playing";

    // Fast attack, silky release on live stereo audio peaks
    const attack = 1 - Math.exp(-18 * dt);
    const release = 1 - Math.exp(-5.5 * dt);
    vizPeakSmooth += (vizPeakTarget - vizPeakSmooth) * (vizPeakTarget > vizPeakSmooth ? attack : release);
    vizLeftSmooth += (vizLeftTarget - vizLeftSmooth) * (vizLeftTarget > vizLeftSmooth ? attack : release);
    vizRightSmooth += (vizRightTarget - vizRightSmooth) * (vizRightTarget > vizRightSmooth ? attack : release);

    // Blend subtle organic motion when playing (so quiet sections still glow gracefully)
    const targetEnergy = isPlaying
      ? Math.max(0.34, Math.min(1.0, 0.28 + vizPeakSmooth * 1.15))
      : 0.08;
    vizEnergySmooth += (targetEnergy - vizEnergySmooth) * (1 - Math.exp(-5.0 * dt));

    vizPhase += dt * (isPlaying ? 1.85 + vizPeakSmooth * 2.4 : 0.48);

    // Sync canvas backing resolution cleanly to rendered stage size
    const stage = vizCanvas.parentElement;
    const frame = $("media-art-frame");
    if (!stage || !frame) return;
    const dpr = Math.min(1.5, window.devicePixelRatio || 1);
    const sw = Math.round(stage.clientWidth * dpr);
    const sh = Math.round(stage.clientHeight * dpr);
    if (sw < 10 || sh < 10) return;
    if (vizCanvas.width !== sw || vizCanvas.height !== sh) {
      vizCanvas.width = sw;
      vizCanvas.height = sh;
    }

    const ctx = vizCtx;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, sw, sh);

    const cx = sw * 0.5;
    const cy = sh * 0.5;
    const halfSize = (frame.offsetWidth * 0.5) * dpr;
    const cornerR = 20 * dpr;
    const maxExpand = Math.max(12 * dpr, (sw * 0.5) - halfSize - 3 * dpr);

    // Slowly rotating Pikachu gradient angle (Electric Gold -> Warm Amber -> Sunset Orange)
    const gAng = vizPhase * 0.42;
    const gx = Math.cos(gAng) * (halfSize + maxExpand);
    const gy = Math.sin(gAng) * (halfSize + maxExpand);

    const lrBias = {
      l: isPlaying ? Math.max(0.42, Math.min(1.15, 0.42 + vizLeftSmooth * 0.95)) : 0.35,
      r: isPlaying ? Math.max(0.42, Math.min(1.15, 0.42 + vizRightSmooth * 0.95)) : 0.35,
    };

    // Layer 1: Wide soft ambient Sunset Orange halo
    const gradOuter = ctx.createLinearGradient(cx - gx, cy - gy, cx + gx, cy + gy);
    gradOuter.addColorStop(0.0, "rgba(255, 122, 0, 0.48)");
    gradOuter.addColorStop(0.45, "rgba(255, 165, 0, 0.58)");
    gradOuter.addColorStop(0.75, "rgba(255, 212, 59, 0.52)");
    gradOuter.addColorStop(1.0, "rgba(255, 106, 0, 0.44)");

    ctx.save();
    if ("filter" in ctx) {
      ctx.filter = `blur(${Math.round(7 * dpr)}px)`;
    }
    traceAuraLayer(
      ctx, cx, cy, halfSize, cornerR,
      maxExpand * (0.20 + 0.16 * vizEnergySmooth),
      maxExpand * 0.56 * vizEnergySmooth,
      vizPhase * 0.82,
      1.0,
      lrBias
    );
    ctx.fillStyle = gradOuter;
    ctx.fill();
    ctx.restore();

    // Layer 2: Translucent liquid Amber body wave
    const gradMid = ctx.createLinearGradient(cx - gx, cy + gy, cx + gx, cy - gy);
    gradMid.addColorStop(0.0, "rgba(255, 140, 0, 0.72)");
    gradMid.addColorStop(0.35, "rgba(255, 212, 59, 0.82)");
    gradMid.addColorStop(0.70, "rgba(255, 165, 0, 0.76)");
    gradMid.addColorStop(1.0, "rgba(255, 122, 0, 0.68)");

    traceAuraLayer(
      ctx, cx, cy, halfSize, cornerR,
      maxExpand * (0.12 + 0.10 * vizEnergySmooth),
      maxExpand * 0.46 * vizEnergySmooth,
      -vizPhase * 1.15 + 1.8,
      1.0,
      lrBias
    );
    ctx.fillStyle = gradMid;
    ctx.fill();

    // Layer 3: Crisp glowing Electric Gold -> Warm Cream outer crest ribbon
    const gradRim = ctx.createLinearGradient(cx - gx, cy - gy, cx + gx, cy + gy);
    gradRim.addColorStop(0.0, "#FFF4B8");
    gradRim.addColorStop(0.28, "#FFD43B");
    gradRim.addColorStop(0.65, "#FFA500");
    gradRim.addColorStop(1.0, "#FF7A00");

    traceAuraLayer(
      ctx, cx, cy, halfSize, cornerR,
      maxExpand * (0.09 + 0.08 * vizEnergySmooth),
      maxExpand * 0.36 * vizEnergySmooth,
      vizPhase * 1.45 + 0.6,
      1.0,
      lrBias
    );
    ctx.strokeStyle = gradRim;
    ctx.lineWidth = Math.max(2 * dpr, 2.4 * dpr * (0.75 + 0.35 * vizEnergySmooth));
    ctx.stroke();

    // Layer 4: Secondary bright counter-wave crest for liquid-depth shimmer
    traceAuraLayer(
      ctx, cx, cy, halfSize, cornerR,
      maxExpand * (0.06 + 0.06 * vizEnergySmooth),
      maxExpand * 0.28 * vizEnergySmooth,
      -vizPhase * 1.68 + 3.1,
      1.0,
      lrBias
    );
    ctx.strokeStyle = "rgba(255, 244, 184, 0.72)";
    ctx.lineWidth = Math.max(1.2 * dpr, 1.5 * dpr);
    ctx.stroke();
  }

  function startVisualizer() {
    vizCanvas = $("media-viz-canvas");
    if (!vizCanvas || !vizCanvas.getContext) return;
    vizCtx = vizCanvas.getContext("2d");
    connectAudioWs();
    if (!vizRafId) {
      vizRafId = requestAnimationFrame(renderVisualizerFrame);
    }
  }

  // ------------------------------------------------------------------------
  // Initialization
  // ------------------------------------------------------------------------

  function applyUiConfig(cfg) {
    uiConfig = { ...uiConfig, ...(cfg || {}) };
    const titleEl = $("stats-title");
    if (titleEl) {
      titleEl.textContent = `${(uiConfig.device_name || "MY PC").toUpperCase()} • LIVE`;
    }
    const cpuLabelEl = $("cpu-label");
    if (cpuLabelEl && uiConfig.cpu_label) {
      cpuLabelEl.textContent = uiConfig.cpu_label.toUpperCase() !== "CPU"
        ? `CPU • ${uiConfig.cpu_label.toUpperCase()}`
        : "CPU";
    }
    const gpuLabelEl = $("gpu-label");
    if (gpuLabelEl && uiConfig.gpu_label) {
      gpuLabelEl.textContent = uiConfig.gpu_label.toUpperCase() !== "GPU"
        ? `GPU • ${uiConfig.gpu_label}`
        : "GPU";
    }
    const ramLabelEl = $("ram-label");
    if (ramLabelEl) {
      ramLabelEl.textContent = `MEMORY • ${(uiConfig.memory_label || "RAM").toUpperCase()}`;
    }
    const ssdLabelEl = $("ssd-label");
    if (ssdLabelEl) {
      ssdLabelEl.textContent = `${(uiConfig.storage_label || "SSD").toUpperCase()} • READ / WRITE`;
    }
    const netLabelEl = $("net-label");
    if (netLabelEl) {
      netLabelEl.textContent = `${(uiConfig.net_label || "WI-FI / NET").toUpperCase()} • DOWN / UP`;
    }

    // Apply selected Screen 2 component cards and reflow rows cleanly
    const enabled = new Set(
      Array.isArray(uiConfig.stats_cards) && uiConfig.stats_cards.length
        ? uiConfig.stats_cards.map((c) => String(c).toLowerCase())
        : ["cpu", "gpu", "ram", "ssd", "net"]
    );
    const cardIds = {
      cpu: "cpu-card",
      gpu: "gpu-card",
      ram: "ram-card",
      ssd: "ssd-card",
      net: "net-card",
    };
    for (const [key, id] of Object.entries(cardIds)) {
      const el = $(id);
      if (el) el.hidden = !enabled.has(key);
    }
    const topCount = ["cpu", "gpu", "ram"].filter((k) => enabled.has(k)).length;
    const botCount = ["ssd", "net"].filter((k) => enabled.has(k)).length;
    const rowTop = $("stats-row-top");
    const rowBot = $("stats-row-bottom");
    if (rowTop) {
      rowTop.hidden = topCount === 0;
      rowTop.style.gridTemplateColumns = topCount > 0 ? `repeat(${topCount}, minmax(0, 1fr))` : "";
    }
    if (rowBot) {
      rowBot.hidden = botCount === 0;
      rowBot.style.gridTemplateColumns = botCount > 0 ? `repeat(${botCount}, minmax(0, 1fr))` : "";
    }
    if (!enabled.has("cpu") || uiConfig.cpu_temp_source === "none") {
      const hintEl = $("cpu-temp-hint");
      if (hintEl) hintEl.hidden = true;
    }

    const weatherLocEl = $("weather-loc");
    if (weatherLocEl && uiConfig.weather_location) {
      weatherLocEl.textContent = uiConfig.weather_location;
    }
    const isApp = uiConfig.spotify_mode === "app";
    const browserName = uiConfig.browser_name || "Browser";
    const emptyTitleEl = $("empty-title");
    if (emptyTitleEl) {
      emptyTitleEl.textContent = isApp
        ? "No Music Playing on Spotify"
        : `No Music Playing on ${browserName}`;
    }
    const emptyStatusEl = $("empty-status");
    if (emptyStatusEl && Date.now() > launchingUntilMs) {
      emptyStatusEl.textContent = isApp
        ? "Tap below to launch the Spotify app and take control here"
        : "Tap below to launch Spotify Web and take control here";
    }
    const launchLabelEl = $("launch-spotify-label");
    if (launchLabelEl) {
      launchLabelEl.textContent = isApp
        ? "Launch Spotify App"
        : `Launch Spotify Web on ${browserName}`;
    }
    syncClones();
  }

  async function loadConfig() {
    try {
      const resp = await fetch("/api/config", { cache: "no-store" });
      if (!resp.ok) return;
      const cfg = await resp.json();
      applyUiConfig(cfg);
    } catch (_) {
      // Keep generic defaults
    }
  }

  function init() {
    buildAnalogTicks();
    buildSevenSegmentClock();
    setupCarouselClones();
    startClockTicker();
    initBattery();
    syncFullscreenUI();

    // Load display config and start data polling so Screens 1/2/3 are warm
    ensureWallpaperPlaying();
    startVisualizer();
    loadConfig();
    pollWeather();
    pollStats();
    pollMedia();
  }

  init();
})();
