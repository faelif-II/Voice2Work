/* ==========================================================================
   Voice2Work AI — Frontend Controller
   Crextio Warm Bento + 3D AI Voice Orb + Realism Review & Rearrangement
   ========================================================================== */

const PIXELS_PER_HOUR = 56;
const GAUGE_CIRCUMFERENCE = 2 * Math.PI * 72; // r=72 -> 452.39

const CATEGORY_ICONS = {
  work: "💻",
  study: "📚",
  meeting: "🤝",
  health: "🏃",
  errand: "🛒",
  break: "☕",
  personal: "✨",
};

const state = {
  today: "",
  tomorrow: "",
  activeDate: "",
  settings: { wake_time: "08:00", sleep_time: "22:00", buffer_minutes: 10 },
  events: [],
  availableMinutes: 0,
  scheduledMinutes: 0,
  totalAwakeMinutes: 840,
  freeSlots: [],
  geminiServerConfigured: false,
  geminiModel: "gemini-2.5-flash",
  geminiUserKey: sessionStorage.getItem("v2w_gemini_key") || "",
  planFromOverride: localStorage.getItem("v2w_plan_from") || "",
  engineMode: localStorage.getItem("v2w_engine_mode") || "gemini",
  calendarView: localStorage.getItem("v2w_calendar_view") || "day",
  rangeEventsByDate: {},
  review: null,
  deferredTomorrow: [],
  selectedCancelIds: new Set(),
  recorder: null,
};

const $ = (id) => document.getElementById(id);

/* ---------- Helpers ---------- */

function esc(str) {
  return String(str ?? "").replace(/[&<>"']/g, (m) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[m]));
}

function parseTimeToMinutes(str) {
  const [h, m] = String(str || "00:00").split(":").map(Number);
  return (h || 0) * 60 + (m || 0);
}

function minutesToTime(total) {
  const clamped = Math.max(0, Math.min(23 * 60 + 59, Math.round(total)));
  const h = String(Math.floor(clamped / 60)).padStart(2, "0");
  const m = String(clamped % 60).padStart(2, "0");
  return `${h}:${m}`;
}

function formatDuration(minutes) {
  const m = Math.max(0, Math.round(minutes || 0));
  const h = Math.floor(m / 60);
  const rem = m % 60;
  if (h && rem) return `${h}h ${rem}m`;
  if (h) return `${h}h`;
  return `${rem}m`;
}

function formatHoursShort(minutes) {
  const h = (Math.max(0, minutes || 0) / 60);
  if (h === 0) return "0h";
  return Number.isInteger(h) ? `${h}h` : `${h.toFixed(1)}h`;
}

function shiftIsoDate(iso, deltaDays) {
  const [y, m, d] = iso.split("-").map(Number);
  const dt = new Date(y, m - 1, d + deltaDays);
  const yy = dt.getFullYear();
  const mm = String(dt.getMonth() + 1).padStart(2, "0");
  const dd = String(dt.getDate()).padStart(2, "0");
  return `${yy}-${mm}-${dd}`;
}

function formatReadableDate(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  const dt = new Date(y, m - 1, d);
  const label = dt.toLocaleDateString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
  });
  if (iso === state.today) return `Today · ${label}`;
  if (iso === state.tomorrow) return `Tomorrow · ${label}`;
  return label;
}

function shortDayWord(iso = state.activeDate) {
  if (iso === state.today) return "Today";
  if (iso === state.tomorrow) return "Tomorrow";
  return iso;
}

function showToast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => el.classList.add("hidden"), 3400);
}

async function api(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || data.error || `Request failed (${res.status})`);
  }
  return data;
}

/* ---------- Light / Dark Mode Toggle ---------- */

function applyTheme(theme) {
  const t = theme === "dark" ? "dark" : "light";
  document.documentElement.setAttribute("data-theme", t);
  localStorage.setItem("v2w_theme", t);
  $("theme-icon").textContent = t === "dark" ? "☀️" : "🌙";
  $("theme-label").textContent = t === "dark" ? "Light Mode" : "Dark Mode";
}

function initTheme() {
  const saved = localStorage.getItem("v2w_theme");
  const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  applyTheme(saved || (prefersDark ? "dark" : "light"));

  $("theme-toggle-btn").addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme");
    applyTheme(current === "dark" ? "light" : "dark");
  });

  initViewMode();
}

/* ---------- Web View vs Phone View Switcher ---------- */

function setPhoneTab(tabName) {
  const valid = ["voice", "calendar", "stats"].includes(tabName) ? tabName : "voice";
  document.body.setAttribute("data-active-phone-tab", valid);
  document.querySelectorAll(".phone-tab-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === valid);
  });
}

function applyViewMode(mode) {
  const isPhone = mode === "phone";
  document.body.classList.toggle("phone-view", isPhone);
  localStorage.setItem("v2w_view_mode", isPhone ? "phone" : "web");
  $("view-web-btn")?.classList.toggle("active", !isPhone);
  $("view-phone-btn")?.classList.toggle("active", isPhone);
  $("phone-bottom-nav")?.classList.toggle("hidden", !isPhone);
  if (isPhone && !document.body.getAttribute("data-active-phone-tab")) {
    setPhoneTab("voice");
  }
}

function initViewMode() {
  const saved = localStorage.getItem("v2w_view_mode") || "web";
  setPhoneTab("voice");
  applyViewMode(saved);

  $("view-web-btn")?.addEventListener("click", () => {
    applyViewMode("web");
    showToast("🖥️ Switched to Web View");
  });
  $("view-phone-btn")?.addEventListener("click", () => {
    applyViewMode("phone");
    showToast("📱 Switched to Phone View");
  });

  document.querySelectorAll(".phone-tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => setPhoneTab(btn.dataset.tab));
  });
}

function updateAiStatusChip() {
  const chip = $("ai-status-chip");
  const txt = $("ai-status-text");
  const active = state.geminiServerConfigured || Boolean(state.geminiUserKey.trim());
  if (active) {
    chip.classList.add("gemini");
    txt.textContent = `Gemini AI Ready (${state.geminiModel})`;
  } else {
    chip.classList.remove("gemini");
    txt.textContent = "Offline Smart Mode · Add API Key";
  }
}

/* ---------- Initialization ---------- */

async function init() {
  initTheme();
  bindNavigation();
  bindWakeSleepControls();
  bindVoiceOrbAndPlanner();
  bindEventModal();
  bindSettingsModal();
  bindReviewModal();

  try {
    const health = await api("/api/health");
    state.today = health.today;
    state.tomorrow = health.tomorrow;
    state.activeDate = health.today;
    state.geminiServerConfigured = !!health.gemini_configured;
    state.geminiModel = health.gemini_model || "gemini-2.5-flash";
    if (health.settings) state.settings = health.settings;

    updateAiStatusChip();
    syncSettingsInputs();
    await loadDay(state.activeDate);
  } catch (err) {
    showToast(`Could not connect to backend: ${err.message}`);
  }
}

/* ---------- Day / Week / Month Navigation ---------- */

function shiftMonthIso(isoDate, deltaMonths) {
  const [y, m, d] = isoDate.split("-").map(Number);
  const dt = new Date(y, m - 1 + deltaMonths, 1);
  const lastDay = new Date(dt.getFullYear(), dt.getMonth() + 1, 0).getDate();
  const clamped = Math.min(d, lastDay);
  const res = new Date(dt.getFullYear(), dt.getMonth(), clamped);
  return `${res.getFullYear()}-${String(res.getMonth() + 1).padStart(2, "0")}-${String(res.getDate()).padStart(2, "0")}`;
}

function getWeekRange(isoDate) {
  const [y, m, d] = isoDate.split("-").map(Number);
  const dt = new Date(y, m - 1, d);
  const dow = (dt.getDay() + 6) % 7; // Mon=0..Sun=6
  const start = shiftIsoDate(isoDate, -dow);
  const end = shiftIsoDate(start, 6);
  return { start, end };
}

function getMonthGridRange(isoDate) {
  const [y, m] = isoDate.split("-").map(Number);
  const firstIso = `${y}-${String(m).padStart(2, "0")}-01`;
  const firstDate = new Date(y, m - 1, 1);
  const startOffset = (firstDate.getDay() + 6) % 7; // Mon=0..Sun=6
  const gridStart = shiftIsoDate(firstIso, -startOffset);
  const gridEnd = shiftIsoDate(gridStart, 41); // 6 weeks = 42 cells
  return { start: gridStart, end: gridEnd, year: y, month: m };
}

function setCalendarView(view) {
  const valid = ["day", "week", "month"].includes(view) ? view : "day";
  state.calendarView = valid;
  localStorage.setItem("v2w_calendar_view", valid);

  $("nav-cal-day")?.classList.toggle("active", valid === "day");
  $("nav-cal-week")?.classList.toggle("active", valid === "week");
  $("nav-cal-month")?.classList.toggle("active", valid === "month");

  $("timeline-scroll")?.classList.toggle("hidden", valid !== "day");
  $("week-view-grid")?.classList.toggle("hidden", valid !== "week");
  $("month-view-wrap")?.classList.toggle("hidden", valid !== "month");

  renderActiveCalendarView();
}

function buildGoogleCalendarUrl(ev, isoDate) {
  const ymd = String(isoDate || state.activeDate).replace(/-/g, "");
  const st = String(ev.start_time || "09:00").replace(":", "") + "00";
  const et = String(ev.end_time || "10:00").replace(":", "") + "00";
  const params = new URLSearchParams({
    action: "TEMPLATE",
    text: ev.title || "Scheduled Event",
    dates: `${ymd}T${st}/${ymd}T${et}`,
    details: ev.notes ? `${ev.notes} (Planned with Voice2Work AI)` : "Planned with Voice2Work AI",
  });
  return `https://calendar.google.com/calendar/render?${params.toString()}`;
}

window.openEventInGoogleCalendar = function(id) {
  const ev = state.events.find((e) => e.id === id);
  if (!ev) return;
  window.open(buildGoogleCalendarUrl(ev, state.activeDate), "_blank", "noopener,noreferrer");
};

function bindNavigation() {
  // Export (.ics) dropdown menu
  const expBtn = $("export-menu-btn");
  const expMenu = $("export-dropdown");
  expBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    expMenu?.classList.toggle("hidden");
  });
  document.addEventListener("click", () => expMenu?.classList.add("hidden"));

  $("export-day-ics-btn")?.addEventListener("click", () => {
    expMenu?.classList.add("hidden");
    const url = `/api/events/export.ics?scope=day&date=${encodeURIComponent(state.activeDate)}`;
    window.location.href = url;
    showToast(`📥 Downloading ${state.activeDate}.ics — import into Google Calendar!`);
  });

  $("export-all-ics-btn")?.addEventListener("click", () => {
    expMenu?.classList.add("hidden");
    window.location.href = "/api/events/export.ics?scope=all";
    showToast("📦 Downloading full calendar (.ics) — ready for Google Calendar!");
  });

  const switchView = (v) => {
    setCalendarView(v);
    if (document.body.classList.contains("phone-view")) {
      setPhoneTab("calendar");
    }
  };
  $("nav-cal-day")?.addEventListener("click", () => switchView("day"));
  $("nav-cal-week")?.addEventListener("click", () => switchView("week"));
  $("nav-cal-month")?.addEventListener("click", () => switchView("month"));
  $("jump-today-btn")?.addEventListener("click", () => loadDay(state.today));

  $("prev-day-btn").addEventListener("click", () => {
    if (state.calendarView === "week") {
      loadDay(shiftIsoDate(state.activeDate, -7));
    } else if (state.calendarView === "month") {
      loadDay(shiftMonthIso(state.activeDate, -1));
    } else {
      loadDay(shiftIsoDate(state.activeDate, -1));
    }
  });

  $("next-day-btn").addEventListener("click", () => {
    if (state.calendarView === "week") {
      loadDay(shiftIsoDate(state.activeDate, 7));
    } else if (state.calendarView === "month") {
      loadDay(shiftMonthIso(state.activeDate, 1));
    } else {
      loadDay(shiftIsoDate(state.activeDate, 1));
    }
  });

  $("date-picker").addEventListener("change", (e) => {
    if (e.target.value) loadDay(e.target.value);
  });

  $("reset-demo-btn").addEventListener("click", async () => {
    try {
      await api(`/api/events/reset?date=${encodeURIComponent(state.activeDate)}`, { method: "POST" });
      await loadDay(state.activeDate);
      showToast(`Reset ${shortDayWord()} to demo schedule`);
    } catch (err) {
      showToast(err.message);
    }
  });

  $("clear-day-btn").addEventListener("click", async () => {
    if (!confirm(`Clear all events for ${formatReadableDate(state.activeDate)}?`)) return;
    try {
      await api(`/api/events/clear?date=${encodeURIComponent(state.activeDate)}`, { method: "POST" });
      await loadDay(state.activeDate);
      showToast(`Cleared ${shortDayWord()}'s calendar`);
    } catch (err) {
      showToast(err.message);
    }
  });
}

async function loadDay(isoDate) {
  state.activeDate = isoDate;
  $("date-picker").value = isoDate;
  $("orb-heading").textContent = `What's your plan for ${shortDayWord(isoDate)}?`;

  const qs = state.planFromOverride
    ? `&plan_from=${encodeURIComponent(state.planFromOverride)}`
    : "";
  const data = await api(`/api/events?date=${encodeURIComponent(isoDate)}${qs}`);

  state.events = data.events || [];
  state.settings = data.settings || state.settings;
  state.availableMinutes = data.available_minutes || 0;
  state.scheduledMinutes = data.scheduled_minutes || 0;
  state.totalAwakeMinutes = data.total_awake_minutes || 840;
  state.freeSlots = data.free_slots || [];

  syncSettingsInputs();
  renderMetricsAndGauge();
  renderObsidianChecklist();
  setCalendarView(state.calendarView);
}

async function renderActiveCalendarView() {
  const iso = state.activeDate;
  if (!iso) return;

  if (state.calendarView === "day") {
    $("timeline-heading").textContent = `📅 ${formatReadableDate(iso)}`;
    renderTimeline();
    return;
  }

  if (state.calendarView === "week") {
    const { start, end } = getWeekRange(iso);
    const sFmt = new Date(start + "T00:00:00").toLocaleDateString(undefined, { month: "short", day: "numeric" });
    const eFmt = new Date(end + "T00:00:00").toLocaleDateString(undefined, { month: "short", day: "numeric" });
    $("timeline-heading").textContent = `📅 Week of ${sFmt} – ${eFmt}`;

    const rangeData = await api(`/api/events/range?start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}`);
    state.rangeEventsByDate = rangeData.events_by_date || {};
    renderWeekView(start);
    return;
  }

  if (state.calendarView === "month") {
    const { start, end, year, month } = getMonthGridRange(iso);
    const monthLabel = new Date(year, month - 1, 1).toLocaleDateString(undefined, { month: "long", year: "numeric" });
    $("timeline-heading").textContent = `📅 ${monthLabel}`;

    const rangeData = await api(`/api/events/range?start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}`);
    state.rangeEventsByDate = rangeData.events_by_date || {};
    renderMonthView(start, month);
  }
}

window.openDayFromOverview = async function(isoDate) {
  state.calendarView = "day";
  localStorage.setItem("v2w_calendar_view", "day");
  await loadDay(isoDate);
};

function renderWeekView(weekStartIso) {
  const grid = $("week-view-grid");
  if (!grid) return;
  const dows = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  let html = "";

  for (let i = 0; i < 7; i++) {
    const iso = shiftIsoDate(weekStartIso, i);
    const dayNum = Number(iso.split("-")[2]);
    const evs = state.rangeEventsByDate[iso] || [];
    const isToday = iso === state.today;
    const isActive = iso === state.activeDate;

    const cards = evs.length
      ? evs.map((ev) => `
          <div
            class="week-event-chip ${ev.source === "ai" ? "source-ai" : ""} ${ev.completed ? "completed" : ""}"
            onclick="openDayFromOverview('${esc(iso)}')"
            title="${esc(ev.title)} (${esc(ev.start_time)}–${esc(ev.end_time)})"
          >
            <span class="week-event-time">${esc(ev.start_time)}</span>
            <span class="week-event-title">${esc(ev.title)}</span>
          </div>
        `).join("")
      : `<div class="week-empty-hint">Free</div>`;

    html += `
      <div class="week-col ${isToday ? "is-today" : ""} ${isActive ? "is-active" : ""}">
        <div class="week-col-head" onclick="openDayFromOverview('${esc(iso)}')" title="Open Day View">
          <span class="week-col-dow">${dows[i]}</span>
          <span class="week-col-num">${dayNum}</span>
        </div>
        ${cards}
      </div>
    `;
  }
  grid.innerHTML = html;
}

function renderMonthView(gridStartIso, activeMonth) {
  const grid = $("month-view-grid");
  if (!grid) return;
  let html = "";

  for (let i = 0; i < 42; i++) {
    const iso = shiftIsoDate(gridStartIso, i);
    const [_, mStr, dStr] = iso.split("-");
    const isOtherMonth = Number(mStr) !== activeMonth;
    const isToday = iso === state.today;
    const isActive = iso === state.activeDate;
    const evs = state.rangeEventsByDate[iso] || [];

    const pills = evs.slice(0, 2).map((ev) => `
      <div class="month-pill ${ev.source === "ai" ? "source-ai" : ""}" title="${esc(ev.title)}">
        ${esc(ev.start_time)} ${esc(ev.title)}
      </div>
    `).join("");
    const extra = evs.length > 2 ? `<div class="month-more">+${evs.length - 2} more</div>` : "";

    html += `
      <div
        class="month-cell ${isOtherMonth ? "other-month" : ""} ${isToday ? "is-today" : ""} ${isActive ? "is-active" : ""}"
        onclick="openDayFromOverview('${esc(iso)}')"
      >
        <div class="month-cell-num">${Number(dStr)}</div>
        ${pills}
        ${extra}
      </div>
    `;
  }
  grid.innerHTML = html;
}

/* ---------- Wake-Up & Sleep Controls ---------- */

function syncSettingsInputs() {
  const wake = state.settings.wake_time || "08:00";
  const sleep = state.settings.sleep_time || "22:00";
  const buf = String(state.settings.buffer_minutes ?? 10);

  $("quick-wake-time").value = wake;
  $("quick-sleep-time").value = sleep;
  $("quick-buffer-select").value = buf;
  $("alloc-window-text").textContent = `${wake} – ${sleep}`;

  $("modal-wake-time").value = wake;
  $("modal-sleep-time").value = sleep;
  $("modal-buffer").value = buf;
  $("gemini-key-input").value = state.geminiUserKey;
  $("plan-from-override").value = state.planFromOverride;
}

function bindWakeSleepControls() {
  async function saveQuickWakeSleep() {
    const wake_time = $("quick-wake-time").value;
    const sleep_time = $("quick-sleep-time").value;
    const buffer_minutes = Number($("quick-buffer-select").value);
    try {
      state.settings = await api("/api/settings", {
        method: "PUT",
        body: JSON.stringify({ wake_time, sleep_time, buffer_minutes }),
      });
      await loadDay(state.activeDate);
      showToast(`Saved awake hours: ${wake_time} – ${sleep_time}`);
    } catch (err) {
      showToast(err.message);
      syncSettingsInputs();
    }
  }

  $("quick-wake-time").addEventListener("change", saveQuickWakeSleep);
  $("quick-sleep-time").addEventListener("change", saveQuickWakeSleep);
  $("quick-buffer-select").addEventListener("change", saveQuickWakeSleep);
}

/* ---------- Hero Metrics, Allocation Bar & Radial Tick Gauge ---------- */

function renderMetricsAndGauge() {
  const totalAwake = Math.max(1, state.totalAwakeMinutes);
  const manualMin = state.events
    .filter((e) => e.source !== "ai")
    .reduce((acc, e) => acc + (e.duration_minutes || 0), 0);
  const aiMin = state.events
    .filter((e) => e.source === "ai")
    .reduce((acc, e) => acc + (e.duration_minutes || 0), 0);
  const doneCount = state.events.filter((e) => e.completed).length;
  const totalCount = state.events.length;

  const manualPct = Math.min(100, Math.round((manualMin / totalAwake) * 100));
  const aiPct = Math.min(100 - manualPct, Math.round((aiMin / totalAwake) * 100));
  const bookedPct = Math.min(100, Math.round((state.scheduledMinutes / totalAwake) * 100));

  // Hero segmented allocation pills
  const segManual = $("alloc-manual");
  const segAi = $("alloc-ai");
  const segFree = $("alloc-free");

  segManual.style.width = `${Math.max(manualPct, 12)}%`;
  segManual.textContent = `${manualPct}%`;
  segAi.style.width = `${Math.max(aiPct, 10)}%`;
  segAi.textContent = `${aiPct}%`;
  segFree.textContent = `${formatDuration(state.availableMinutes)} free`;

  // Hero KPI numbers
  $("kpi-scheduled").textContent = formatHoursShort(state.scheduledMinutes);
  $("kpi-free").textContent = formatHoursShort(state.availableMinutes);
  $("kpi-done").textContent = `${doneCount}/${totalCount}`;

  // Radial Capacity Gauge
  const arc = $("gauge-arc");
  const offset = GAUGE_CIRCUMFERENCE * (1 - bookedPct / 100);
  arc.style.strokeDashoffset = String(offset);

  const badge = $("capacity-badge");
  if (bookedPct >= 88) {
    arc.style.stroke = "var(--danger)";
    badge.textContent = "Packed";
  } else if (bookedPct >= 62) {
    arc.style.stroke = "var(--accent)";
    badge.textContent = "Focused";
  } else {
    arc.style.stroke = "var(--emerald)";
    badge.textContent = "Balanced";
  }

  $("gauge-pct").textContent = `${bookedPct}%`;
  $("gauge-sub").textContent = `Booked ${shortDayWord().toLowerCase()}`;
  $("gauge-window").textContent = formatDuration(totalAwake);
  $("gauge-slots").textContent = `${state.freeSlots.length} open`;
}

/* ---------- Visual Hourly Day Timeline ---------- */

function renderTimeline() {
  const grid = $("timeline-grid");
  const wakeMin = parseTimeToMinutes(state.settings.wake_time || "08:00");
  const sleepMin = parseTimeToMinutes(state.settings.sleep_time || "22:00");

  // Compute display range from 1h before wake (min 0) to 1h after sleep (max 23)
  let startHour = Math.max(0, Math.floor(wakeMin / 60) - 1);
  let endHour = Math.min(24, Math.ceil(sleepMin / 60) + 1);

  // Expand if an event sits outside wake..sleep
  state.events.forEach((ev) => {
    startHour = Math.min(startHour, Math.floor(parseTimeToMinutes(ev.start_time) / 60));
    endHour = Math.max(endHour, Math.ceil(parseTimeToMinutes(ev.end_time) / 60));
  });
  if (endHour <= startHour) endHour = Math.min(24, startHour + 12);

  const totalHours = endHour - startHour;
  grid.style.height = `${totalHours * PIXELS_PER_HOUR}px`;

  let rowsHtml = "";
  for (let h = startHour; h < endHour; h++) {
    const rowMin = h * 60;
    const isOutside = rowMin < wakeMin || rowMin >= sleepMin;
    const hh = String(h).padStart(2, "0");
    const nextHh = String(Math.min(23, h + 1)).padStart(2, "0");
    rowsHtml += `
      <div
        class="hour-row timeline-hour-row ${isOutside ? "outside-window" : ""}"
        onclick="openQuickAddAtHour('${hh}:00', '${nextHh}:00')"
        title="Click to add an event at ${hh}:00"
      >
        <span class="hour-label">${hh}:00</span>
      </div>
    `;
  }

  // Current time indicator line when viewing Today
  let nowLineHtml = "";
  let scrollTargetPx = null;
  if (state.activeDate === state.today) {
    const now = new Date();
    const nowMin = now.getHours() * 60 + now.getMinutes();
    if (nowMin >= startHour * 60 && nowMin <= endHour * 60) {
      const topPx = ((nowMin - startHour * 60) / 60) * PIXELS_PER_HOUR;
      nowLineHtml = `<div class="now-line" style="top:${topPx}px;" title="Current time"></div>`;
      scrollTargetPx = Math.max(0, topPx - PIXELS_PER_HOUR * 1.5);
    }
  }

  // Compute side-by-side columns for overlapping events so nothing gets hidden underneath
  const sortedEvs = [...state.events].sort(
    (a, b) => parseTimeToMinutes(a.start_time) - parseTimeToMinutes(b.start_time) ||
              parseTimeToMinutes(b.end_time) - parseTimeToMinutes(a.end_time)
  );
  const layoutMap = new Map(); // id -> { col, totalCols }
  let cluster = [];
  let clusterEnd = -1;

  function flushCluster(items) {
    if (!items.length) return;
    const colEnds = [];
    const placed = [];
    for (const ev of items) {
      const s = parseTimeToMinutes(ev.start_time);
      const e = parseTimeToMinutes(ev.end_time);
      let colIdx = colEnds.findIndex((endMin) => endMin <= s);
      if (colIdx === -1) {
        colIdx = colEnds.length;
        colEnds.push(e);
      } else {
        colEnds[colIdx] = e;
      }
      placed.push({ id: ev.id, col: colIdx });
    }
    const total = Math.max(1, colEnds.length);
    for (const p of placed) {
      layoutMap.set(p.id, { col: p.col, totalCols: total });
    }
  }

  for (const ev of sortedEvs) {
    const s = parseTimeToMinutes(ev.start_time);
    const e = parseTimeToMinutes(ev.end_time);
    if (cluster.length && s >= clusterEnd) {
      flushCluster(cluster);
      cluster = [];
      clusterEnd = -1;
    }
    cluster.push(ev);
    clusterEnd = Math.max(clusterEnd, e);
  }
  flushCluster(cluster);

  // Event blocks
  const recentSet = state.justAddedIds || new Set();
  const blocksHtml = state.events.map((ev) => {
    const sMin = parseTimeToMinutes(ev.start_time);
    const eMin = parseTimeToMinutes(ev.end_time);
    const topPx = Math.max(0, ((sMin - startHour * 60) / 60) * PIXELS_PER_HOUR);
    const heightPx = Math.max(38, ((eMin - sMin) / 60) * PIXELS_PER_HOUR - 4);
    const cat = ev.category || "personal";
    const icon = CATEGORY_ICONS[cat] || "✨";
    const isNew = recentSet.has(ev.id);
    const { col = 0, totalCols = 1 } = layoutMap.get(ev.id) || {};
    const colStyle =
      totalCols > 1
        ? `left: calc(${(col * 100) / totalCols}% + 2px); right: auto; width: calc(${100 / totalCols}% - 6px);`
        : "";

    return `
      <div
        class="cal-block event-block cat-${esc(cat)} ${ev.completed ? "completed" : ""} ${isNew ? "just-added" : ""}"
        style="top:${topPx + 2}px; height:${heightPx}px; ${colStyle}"
        onclick="openEditEventModal('${esc(ev.id)}')"
      >
        <div class="cal-block-main">
          <div class="cal-block-title">
            <span>${icon}</span>
            <span>${esc(ev.title)}</span>
            ${ev.source === "ai" ? `<span class="ai-pill-tag">✨ AI</span>` : ""}
          </div>
          <div class="cal-block-meta">
            ${esc(ev.start_time)} – ${esc(ev.end_time)} · ${formatDuration(ev.duration_minutes)}
            ${ev.notes ? ` · ${esc(ev.notes)}` : ""}
          </div>
        </div>
        <div class="cal-block-actions" onclick="event.stopPropagation()">
          <button
            class="mini-icon-btn"
            type="button"
            title="Add to Google Calendar"
            onclick="openEventInGoogleCalendar('${esc(ev.id)}')"
          >📆</button>
          <button
            class="mini-icon-btn"
            type="button"
            title="${ev.completed ? "Mark incomplete" : "Mark done"}"
            onclick="toggleEventComplete('${esc(ev.id)}', ${!ev.completed})"
          >${ev.completed ? "↩" : "✓"}</button>
          <button
            class="mini-icon-btn"
            type="button"
            title="Delete event"
            onclick="quickDeleteEvent('${esc(ev.id)}')"
          >✕</button>
        </div>
      </div>
    `;
  }).join("");

  grid.innerHTML = `${rowsHtml}${nowLineHtml}<div class="events-layer">${blocksHtml}</div>`;

  // Smoothly scroll to current time once on initial Today view
  if (scrollTargetPx !== null && !state._didAutoScrollToday) {
    state._didAutoScrollToday = true;
    const scroller = $("timeline-scroll");
    if (scroller) scroller.scrollTo({ top: scrollTargetPx, behavior: "smooth" });
  }
}

window.openQuickAddAtHour = function(startHHMM, endHHMM) {
  openAddEventModal();
  $("event-start-input").value = startHHMM;
  $("event-end-input").value = endHHMM;
  $("event-title-input").focus();
};

/* ---------- Signature Obsidian Checklist Card ---------- */

function renderObsidianChecklist() {
  const list = $("checklist-items");
  const doneCount = state.events.filter((e) => e.completed).length;
  $("checklist-counter").textContent = `${doneCount}/${state.events.length}`;

  if (!state.events.length) {
    list.innerHTML = `
      <div style="font-size:13px; color:var(--obsidian-muted); padding:10px 0;">
        No tasks yet for ${shortDayWord()}. Speak to the AI orb above or add one manually!
      </div>
    `;
    return;
  }

  list.innerHTML = state.events.map((ev) => {
    const icon = CATEGORY_ICONS[ev.category] || "✨";
    return `
      <div class="check-row ${ev.completed ? "done" : ""}" onclick="toggleEventComplete('${esc(ev.id)}', ${!ev.completed})">
        <div class="check-icon-box">${icon}</div>
        <div class="check-info">
          <strong>${esc(ev.title)}</strong>
          <small>${esc(ev.start_time)} – ${esc(ev.end_time)} · ${formatDuration(ev.duration_minutes)}</small>
        </div>
        <div class="check-circle">${ev.completed ? "✓" : ""}</div>
      </div>
    `;
  }).join("");
}

window.toggleEventComplete = async function(id, completed) {
  try {
    await api(`/api/events/${encodeURIComponent(id)}`, {
      method: "PUT",
      body: JSON.stringify({ date: state.activeDate, completed }),
    });
    await loadDay(state.activeDate);
  } catch (err) {
    showToast(err.message);
  }
};

window.quickDeleteEvent = async function(id) {
  try {
    await api(`/api/events/${encodeURIComponent(id)}?date=${encodeURIComponent(state.activeDate)}`, {
      method: "DELETE",
    });
    await loadDay(state.activeDate);
    showToast("Event removed");
  } catch (err) {
    showToast(err.message);
  }
};

/* ---------- 3D Voice Orb + Gemini Audio + AI Planner ---------- */

function setOrbVisualState(mode, statusMsg) {
  const orb = $("orb-mic-btn");
  const recPill = $("composer-mic-btn");
  const icon = $("orb-icon");

  orb.classList.remove("recording", "thinking");
  recPill.classList.remove("active-rec");

  if (mode === "recording") {
    orb.classList.add("recording");
    recPill.classList.add("active-rec");
    recPill.textContent = "⏹ Stop";
    icon.textContent = "⏹️";
  } else if (mode === "thinking") {
    orb.classList.add("thinking");
    recPill.textContent = "🎤 Record";
    icon.textContent = "✨";
  } else {
    recPill.textContent = "🎤 Record";
    icon.textContent = "🎙️";
  }

  if (statusMsg) $("orb-status").textContent = statusMsg;
}

function bindVoiceOrbAndPlanner() {
  state.recorder = new VoiceToTextRecorder({
    onTranscriptUpdate: ({ fullText }) => {
      $("transcript-input").value = fullText;
    },
    onStateChange: (isRecording) => {
      const eq = $("recording-eq");
      const timerEl = $("recording-timer");
      if (isRecording) {
        setOrbVisualState("recording", "Listening… tap the orb (or press Space) to finish & plan.");
        eq?.classList.remove("hidden");
        const started = Date.now();
        if (timerEl) timerEl.textContent = "0:00";
        clearInterval(state._recTimer);
        state._recTimer = setInterval(() => {
          const s = Math.floor((Date.now() - started) / 1000);
          const mins = Math.floor(s / 60);
          const secs = String(s % 60).padStart(2, "0");
          if (timerEl) timerEl.textContent = `${mins}:${secs}`;
        }, 500);
      } else {
        clearInterval(state._recTimer);
        eq?.classList.add("hidden");
        setOrbVisualState("idle");
      }
    },
    onAudioReady: async (audioBlob, previewText) => {
      const useOffline = state.engineMode === "offline";
      setOrbVisualState(
        "thinking",
        useOffline
          ? "Transcribing locally with Whisper & running Offline Smart Engine…"
          : "Sending voice to Gemini AI for transcription, tone & realism check…"
      );
      const loader = startProcessingOverlay({
        title: useOffline ? "Running Offline Voice Pipeline…" : "Processing your voice note…",
        stages: useOffline
          ? [
              "Transcribing locally with faster-whisper…",
              "Running offline NLP & timetable scheduler…",
            ]
          : [
              "Uploading & transcribing your voice…",
              "Detecting mood, energy & intent…",
              "Checking timetable & slotting tasks…",
            ],
        onForceOffline: !useOffline && previewText
          ? async () => {
              stopProcessingOverlay();
              $("transcript-input").value = previewText;
              await triggerGeneratePlan({ forceOffline: true });
            }
          : null,
      });
      try {
        const result = await state.recorder.transcribeAudioBlob(audioBlob, {
          filename: "voice_plan.webm",
          geminiApiKey: useOffline ? null : (state.geminiUserKey || null),
          modelSize: "base",
          autoPlan: true,
          targetDate: state.activeDate,
          planFromOverride: state.planFromOverride || null,
          forceOffline: useOffline,
        });
        if (loader.aborted) return;
        stopProcessingOverlay();
        if (result.transcript) $("transcript-input").value = result.transcript;
        setOrbVisualState("idle", `Transcribed via ${result.engine}${result.warning ? ` (${result.warning})` : ""}`);
        if (result.plan) {
          openReviewModal(result.plan);
        }
      } catch (err) {
        if (loader.aborted) return;
        stopProcessingOverlay();
        setOrbVisualState("idle", `Voice model note: ${err.message} — planning from live text.`);
        if (previewText) {
          $("transcript-input").value = previewText;
          await triggerGeneratePlan({ forceOffline: true });
        }
      }
    },
    onError: (msg) => {
      setOrbVisualState("idle", msg);
    },
  });

  $("orb-mic-btn").addEventListener("click", () => state.recorder.toggle());
  $("composer-mic-btn").addEventListener("click", () => state.recorder.toggle());

  // Pre-recorded audio upload
  $("upload-audio-btn").addEventListener("click", () => $("audio-file-input").click());
  $("audio-file-input").addEventListener("change", async () => {
    const file = $("audio-file-input").files[0];
    if (!file) return;
    const useOffline = state.engineMode === "offline";
    setOrbVisualState("thinking", useOffline ? `Transcribing ${file.name} locally…` : `Transcribing ${file.name} with Gemini Audio…`);
    startProcessingOverlay({
      title: `Transcribing ${file.name}…`,
      stages: useOffline
        ? ["Running local faster-whisper…", "Fitting tasks with offline logic…"]
        : [
            "Analyzing audio & vocal tone…",
            "Extracting actionable tasks…",
            "Checking timetable & realism…",
          ],
    });
    try {
      const result = await state.recorder.transcribeAudioBlob(file, {
        filename: file.name,
        geminiApiKey: useOffline ? null : (state.geminiUserKey || null),
        modelSize: "base",
        autoPlan: true,
        targetDate: state.activeDate,
        planFromOverride: state.planFromOverride || null,
        forceOffline: useOffline,
      });
      stopProcessingOverlay();
      $("transcript-input").value = result.transcript || "";
      setOrbVisualState("idle", `Transcribed ${file.name} via ${result.engine}`);
      if (result.plan) openReviewModal(result.plan);
    } catch (err) {
      stopProcessingOverlay();
      setOrbVisualState("idle", `Audio error: ${err.message}`);
    } finally {
      $("audio-file-input").value = "";
    }
  });

  // Hackathon Demo Prompt Chips
  $("demo-tired-btn").addEventListener("click", () => {
    $("transcript-input").value =
      "Ugh yesterday was really exhausting, today I still need to do my homework for math and physics and email Prof Tan before 5pm.";
    triggerGeneratePlan();
  });

  $("demo-realistic-btn").addEventListener("click", () => {
    $("transcript-input").value =
      "I need to finish the hackathon pitch slides for 1.5 hours, hit the gym for 1 hour, and grab groceries for 30 minutes.";
    triggerGeneratePlan();
  });

  $("demo-cancel-gym-btn")?.addEventListener("click", () => {
    $("transcript-input").value =
      "I'm exhausted, cancel the whole schedule today and only put a gym session for 1 hour.";
    triggerGeneratePlan();
  });

  $("demo-overbooked-btn").addEventListener("click", () => {
    $("transcript-input").value =
      "I want to build the entire backend for 4 hours, design the UI for 3 hours, study calculus for 3 hours, shoot a demo video for 2 hours, hit the gym for 1.5 hours, and buy groceries before 6pm.";
    triggerGeneratePlan();
  });

  $("clear-transcript-btn")?.addEventListener("click", () => {
    $("transcript-input").value = "";
    $("transcript-input").focus();
  });

  // Keyboard shortcuts: Ctrl/Cmd+Enter to plan, Esc to close modals, Space to toggle mic
  $("transcript-input").addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      triggerGeneratePlan();
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      ["review-modal", "event-modal", "settings-modal"].forEach((id) => {
        $(id)?.classList.add("hidden");
      });
      return;
    }
    if (e.code === "Space" && !e.repeat) {
      const tag = (document.activeElement?.tagName || "").toLowerCase();
      if (tag !== "input" && tag !== "textarea" && tag !== "select" && tag !== "button") {
        e.preventDefault();
        state.recorder?.toggle();
      }
    }
  });

  // Engine mode switcher (Gemini Flash API vs Offline Logic)
  function syncEngineModeUI() {
    const isOffline = state.engineMode === "offline";
    $("mode-gemini-btn")?.classList.toggle("active", !isOffline);
    $("mode-offline-btn")?.classList.toggle("active", isOffline);
    $("orb-status").textContent = isOffline
      ? "Offline Logic Mode — instant local NLP & timetable planning (no API calls)."
      : "Gemini Flash Mode — cloud voice transcription, tone sensing & AI realism check.";
  }

  $("mode-gemini-btn")?.addEventListener("click", () => {
    state.engineMode = "gemini";
    localStorage.setItem("v2w_engine_mode", "gemini");
    syncEngineModeUI();
    showToast("✨ Switched to Gemini Flash API mode");
  });

  $("mode-offline-btn")?.addEventListener("click", () => {
    state.engineMode = "offline";
    localStorage.setItem("v2w_engine_mode", "offline");
    syncEngineModeUI();
    showToast("⚡ Switched to Fast Offline Logic mode");
  });

  syncEngineModeUI();

  $("generate-plan-btn").addEventListener("click", () => triggerGeneratePlan());
}

let _processingTimer = null;
let _activeLoader = null;

function startProcessingOverlay({ title, stages = [], onForceOffline = null } = {}) {
  stopProcessingOverlay();
  const overlay = $("processing-overlay");
  const titleEl = $("processing-title");
  const stageEl = $("processing-stage");
  const barEl = $("processing-bar");
  const timerEl = $("processing-timer");
  const offlineBtn = $("processing-offline-btn");

  const token = { aborted: false };
  _activeLoader = token;

  titleEl.textContent = title || "Processing your plan…";
  stageEl.textContent = stages[0] || "Analyzing your request…";
  barEl.style.width = "14%";
  timerEl.textContent = "0s elapsed";

  if (onForceOffline) {
    offlineBtn.classList.add("hidden");
    offlineBtn.onclick = () => {
      token.aborted = true;
      onForceOffline();
    };
  } else {
    offlineBtn.classList.add("hidden");
    offlineBtn.onclick = null;
  }

  overlay.classList.remove("hidden");
  const startedAt = Date.now();

  _processingTimer = setInterval(() => {
    const elapsedSec = Math.floor((Date.now() - startedAt) / 1000);
    timerEl.textContent = `${elapsedSec}s elapsed`;
    const pct = Math.min(92, 14 + elapsedSec * 7);
    barEl.style.width = `${pct}%`;

    if (stages.length > 1) {
      const idx = Math.min(stages.length - 1, Math.floor(elapsedSec / 3));
      stageEl.textContent = stages[idx];
    }
    if (elapsedSec >= 4 && onForceOffline) {
      offlineBtn.classList.remove("hidden");
    }
  }, 500);

  return token;
}

function stopProcessingOverlay() {
  if (_processingTimer) {
    clearInterval(_processingTimer);
    _processingTimer = null;
  }
  const barEl = $("processing-bar");
  if (barEl) barEl.style.width = "100%";
  const overlay = $("processing-overlay");
  if (overlay) overlay.classList.add("hidden");
}

async function triggerGeneratePlan({ forceOffline = null } = {}) {
  if (state.recorder && state.recorder.isRecording) {
    state.recorder.stop();
    return;
  }
  const useOffline = forceOffline !== null ? forceOffline : state.engineMode === "offline";
  const transcript = $("transcript-input").value.trim();
  if (!transcript) {
    showToast("Tap the orb to speak or type your plan first.");
    return;
  }

  $("generate-plan-btn").disabled = true;
  setOrbVisualState(
    "thinking",
    useOffline
      ? `Running fast offline logic for ${shortDayWord()}…`
      : `Gemini AI is evaluating realism against ${shortDayWord()}'s free slots…`
  );

  const controller = new AbortController();
  let timedOutToOffline = false;
  const timeoutId = !useOffline
    ? setTimeout(() => {
        timedOutToOffline = true;
        controller.abort();
      }, 22000)
    : null;

  const loader = startProcessingOverlay({
    title: useOffline ? "Running Fast Offline Logic…" : "Planning with Gemini Flash…",
    stages: useOffline
      ? ["Extracting tasks & intent locally…", "Fitting into your timetable…"]
      : [
          "Understanding your intent & mood…",
          "Checking existing timetable & free slots…",
          "Validating realistic schedule & buffers…",
          "Still waiting on Gemini — will switch to offline mode if slow…",
        ],
    onForceOffline: !useOffline
      ? () => {
          timedOutToOffline = true;
          controller.abort();
        }
      : null,
  });

  try {
    const res = await fetch("/api/plan/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: controller.signal,
      body: JSON.stringify({
        transcript,
        target_date: state.activeDate,
        gemini_api_key: useOffline ? null : (state.geminiUserKey || null),
        plan_from_override: state.planFromOverride || null,
        force_offline: useOffline,
      }),
    });
    const plan = await res.json();
    if (!res.ok) throw new Error(plan.detail || "Could not generate plan");

    if (timeoutId) clearTimeout(timeoutId);
    stopProcessingOverlay();
    setOrbVisualState(
      "idle",
      plan.engine === "gemini"
        ? `Analyzed with Gemini (${plan.model})`
        : plan.fallback_reason || "Analyzed with offline smart planner"
    );
    openReviewModal(plan);
  } catch (err) {
    if (timeoutId) clearTimeout(timeoutId);
    stopProcessingOverlay();
    const isNetworkErr =
      err?.name === "AbortError" ||
      /failed to fetch|networkerror|load failed/i.test(String(err?.message || ""));
    if ((timedOutToOffline || isNetworkErr) && !useOffline) {
      state.engineMode = "offline";
      localStorage.setItem("v2w_engine_mode", "offline");
      $("mode-gemini-btn")?.classList.remove("active");
      $("mode-offline-btn")?.classList.add("active");
      showToast("⚡ Connection issue / timeout — automatically switched to Offline Logic!");
      $("generate-plan-btn").disabled = false;
      return triggerGeneratePlan({ forceOffline: true });
    }
    setOrbVisualState("idle", `Error: ${err.message}`);
    showToast(err.message);
  } finally {
    $("generate-plan-btn").disabled = false;
  }
}

/* ---------- AI Realism Review & Rearrangement Modal ---------- */

function bindReviewModal() {
  const close = () => $("review-modal").classList.add("hidden");
  $("close-review-btn").addEventListener("click", close);
  $("cancel-review-btn").addEventListener("click", close);
  $("review-backdrop").addEventListener("click", close);

  $("review-swap-engine-btn")?.addEventListener("click", async () => {
    if (!state.review) return;
    const nextMode = state.review.engine === "gemini" ? "offline" : "gemini";
    state.engineMode = nextMode;
    localStorage.setItem("v2w_engine_mode", nextMode);
    $("mode-gemini-btn")?.classList.toggle("active", nextMode === "gemini");
    $("mode-offline-btn")?.classList.toggle("active", nextMode === "offline");
    $("review-modal").classList.add("hidden");
    showToast(nextMode === "offline" ? "⚡ Re-running in Offline Logic mode…" : "✨ Re-running with Gemini Flash…");
    await triggerGeneratePlan({ forceOffline: nextMode === "offline" });
  });

  $("autofit-btn").addEventListener("click", async () => {
    if (!state.review) return;
    try {
      const res = await api("/api/plan/autofit", {
        method: "POST",
        body: JSON.stringify({
          target_date: state.review.target_date,
          tasks: state.review.tasks,
          mood_analysis: state.review.mood_analysis,
          plan_from_override: state.planFromOverride || null,
          cancel_event_ids: Array.from(state.selectedCancelIds || []),
          settings_override: state.review.suggested_settings || null,
        }),
      });
      state.review = { ...state.review, ...res };
      renderReviewModal();
      showToast(res.is_realistic ? "✨ Auto-fitted cleanly into free slots!" : "Packed what fits — trim or defer overflow tasks.");
    } catch (err) {
      showToast(err.message);
    }
  });

  $("commit-plan-btn").addEventListener("click", async () => {
    if (!state.review) return;
    const tasks = state.review.tasks || [];
    const deferred = state.deferredTomorrow || [];
    const cancelIds = Array.from(state.selectedCancelIds || []);
    if (!tasks.length && !deferred.length && !cancelIds.length) {
      showToast("No changes to apply.");
      return;
    }

    try {
      const res = await api("/api/plan/commit", {
        method: "POST",
        body: JSON.stringify({
          target_date: state.review.target_date,
          tasks,
          deferred_tomorrow: deferred,
          cancel_event_ids: cancelIds,
          settings_override: state.review.suggested_settings || null,
          force: false,
          plan_from_override: state.planFromOverride || null,
        }),
      });
      $("review-modal").classList.add("hidden");
      $("transcript-input").value = "";
      state.review = null;
      state.deferredTomorrow = [];
      state.selectedCancelIds = new Set();
      state.justAddedIds = new Set((res.added_events || []).map((e) => e.id));
      await loadDay(state.activeDate);
      setTimeout(() => { state.justAddedIds = new Set(); }, 2500);
      if (document.body.classList.contains("phone-view")) {
        setPhoneTab("calendar");
      }

      const parts = [];
      if (res.settings_updated) parts.push("updated wake/sleep hours");
      if (res.cancelled_count) parts.push(`cancelled ${res.cancelled_count} event(s)`);
      if (res.added_count) parts.push(`added ${res.added_count} to ${shortDayWord(res.committed_date)}`);
      if (res.deferred_count) parts.push(`scheduled ${res.deferred_count} on Tomorrow`);
      showToast(`🎉 Done — ${parts.join(" & ")}!`);
    } catch (err) {
      showToast(err.message);
    }
  });
}

function openReviewModal(plan) {
  state.review = plan;
  state.deferredTomorrow = [];
  state.selectedCancelIds = new Set((plan.events_to_cancel || []).map((e) => e.id));
  renderReviewModal();
  $("review-modal").classList.remove("hidden");
}

async function revalidateReview() {
  if (!state.review) return;
  try {
    const res = await api("/api/plan/validate", {
      method: "POST",
      body: JSON.stringify({
        target_date: state.review.target_date,
        tasks: state.review.tasks,
        mood_analysis: state.review.mood_analysis,
        plan_from_override: state.planFromOverride || null,
        cancel_event_ids: Array.from(state.selectedCancelIds || []),
        settings_override: state.review.suggested_settings || null,
      }),
    });
    state.review = { ...state.review, ...res };
    renderReviewModal();
  } catch (err) {
    showToast(err.message);
  }
}

window.toggleCancelEvent = async function(evId) {
  if (!state.selectedCancelIds) state.selectedCancelIds = new Set();
  if (state.selectedCancelIds.has(evId)) {
    state.selectedCancelIds.delete(evId);
  } else {
    state.selectedCancelIds.add(evId);
  }
  await revalidateReview();
};

function renderReviewModal() {
  const r = state.review;
  if (!r) return;

  const isRealistic = !!r.is_realistic;
  $("review-engine-badge").textContent =
    r.engine === "gemini" ? `✨ Gemini AI (${r.model})` : "🧪 Offline Smart Planner";
  const swapBtn = $("review-swap-engine-btn");
  if (swapBtn) {
    swapBtn.textContent = r.engine === "gemini" ? "⚡ Swap to Offline Mode" : "✨ Swap to Gemini Flash";
  }
  $("review-date-label").textContent = formatReadableDate(r.target_date);

  const banner = $("realism-banner");
  banner.className = `realism-banner ${isRealistic ? "ok" : "warn"}`;
  $("banner-icon").textContent = isRealistic ? "✅" : (r.tasks.length === 0 ? "🤔" : "⚠️");
  $("banner-heading").textContent = isRealistic
    ? `Realistic! Are you okay with adding this to ${shortDayWord(r.target_date)}?`
    : (r.tasks.length === 0
        ? "No actionable tasks detected yet"
        : "Not realistic yet — please rearrange to fit your awake hours");

  $("banner-summary").textContent = isRealistic
    ? (r.ai_summary || `All ${r.tasks.length} task(s) fit cleanly before your ${state.settings.sleep_time} sleep time.`)
    : (r.ai_summary || r.conflicts?.[0] || "Some tasks overlap or exceed your available time.");

  // Understood Intent Strip
  const intentStrip = $("intent-strip");
  if (r.cleaned_intent) {
    intentStrip.classList.remove("hidden");
    $("intent-text").textContent = r.cleaned_intent;
  } else {
    intentStrip.classList.add("hidden");
  }

  // Auto-Fixed Incomprehensible Words Strip
  const corrStrip = $("corrections-strip");
  if (corrStrip) {
    if (r.word_corrections && r.word_corrections.length) {
      corrStrip.classList.remove("hidden");
      $("corrections-text").textContent = r.word_corrections.join(" · ");
    } else {
      corrStrip.classList.add("hidden");
    }
  }

  // Spoken Wake / Sleep Time Adjustment Strip
  const wsStrip = $("wake-sleep-strip");
  if (wsStrip) {
    const ss = r.suggested_settings || {};
    const wsParts = [];
    if (ss.wake_time) wsParts.push(`Wake up → ${ss.wake_time}`);
    if (ss.sleep_time) wsParts.push(`Sleep → ${ss.sleep_time === "23:59" ? "00:00 (Midnight)" : ss.sleep_time}`);
    if (wsParts.length) {
      wsStrip.classList.remove("hidden");
      $("wake-sleep-text").textContent = `${wsParts.join(" · ")} (auto-applied when you confirm)`;
    } else {
      wsStrip.classList.add("hidden");
    }
  }

  // Mood / Energy strip
  const m = r.mood_analysis || { mood: "neutral", energy_level: "medium", strategy: "" };
  const toneSrc = m.source === "gemini_audio_intonation" ? "🎙️ Vocal Tone" : "💬 Mood";
  $("mood-badge").textContent = `${toneSrc}: ${String(m.mood || "neutral").toUpperCase()} • ${String(m.energy_level || "medium").toUpperCase()} ENERGY`;
  $("mood-strategy").textContent = m.strategy || "Balanced pacing";

  // Capacity Metrics
  $("metric-required").textContent = formatDuration(r.required_minutes);
  $("metric-available").textContent = formatDuration(r.available_minutes);
  const balBox = $("metric-balance-box");
  if (r.overflow_minutes > 0) {
    balBox.className = "metric-box bad";
    $("metric-balance-label").textContent = "Over Capacity";
    $("metric-balance-value").textContent = `+${formatDuration(r.overflow_minutes)}`;
  } else {
    balBox.className = "metric-box good";
    $("metric-balance-label").textContent = "Breathing Room";
    $("metric-balance-value").textContent = formatDuration(r.remaining_after_plan_minutes);
  }

  // Conflicts & AI Suggestions
  const conflictsPanel = $("conflicts-panel");
  if (r.conflicts && r.conflicts.length) {
    conflictsPanel.classList.remove("hidden");
    $("conflicts-list").innerHTML = r.conflicts.map((c) => `<li>${esc(c)}</li>`).join("");
    if (r.suggestions && r.suggestions.length) {
      $("suggestions-box").classList.remove("hidden");
      $("suggestions-list").innerHTML = r.suggestions.map((s) => `<li>${esc(s)}</li>`).join("");
    } else {
      $("suggestions-box").classList.add("hidden");
    }
  } else {
    conflictsPanel.classList.add("hidden");
  }

  // Events to Cancel / Remove from Timetable
  const cancelPanel = $("cancel-events-panel");
  const cancelCandidates = r.events_to_cancel || [];
  const selectedCancelSet = state.selectedCancelIds || new Set();
  if (cancelCandidates.length) {
    cancelPanel.classList.remove("hidden");
    $("cancel-events-count").textContent = String(selectedCancelSet.size);
    $("cancel-events-list").innerHTML = cancelCandidates.map((ev) => {
      const isChecked = selectedCancelSet.has(ev.id);
      return `
        <label class="cancel-event-row ${isChecked ? "checked" : ""}">
          <input type="checkbox" ${isChecked ? "checked" : ""} onchange="toggleCancelEvent('${esc(ev.id)}')" />
          <span class="cancel-event-title">${esc(ev.title)}</span>
          <span class="cancel-event-time">${esc(ev.start_time)} – ${esc(ev.end_time)}</span>
        </label>
      `;
    }).join("");
  } else {
    cancelPanel.classList.add("hidden");
  }

  // Proposed Tasks List with live Rearrange controls
  const list = $("proposed-tasks-list");
  if (!r.tasks.length) {
    list.innerHTML = `<div style="font-size:13px; color:var(--text-muted); padding:10px 0;">All tasks removed or deferred to Tomorrow.</div>`;
  } else {
    list.innerHTML = r.tasks.map((t, idx) => {
      const icon = CATEGORY_ICONS[t.category] || "✨";
      const issueHtml = t.has_conflict && t.issues?.length
        ? `<div class="row-issue-note">⚠️ ${esc(t.issues[0])}</div>`
        : "";
      return `
        <div class="proposed-row ${t.has_conflict ? "conflict" : ""}">
          <div class="proposed-row-top">
            <span>${icon}</span>
            <input
              class="proposed-title-input"
              type="text"
              value="${esc(t.title)}"
              onchange="updateProposedField(${idx}, 'title', this.value)"
            />
            <span class="engine-badge" style="font-size:10px;">${formatDuration(t.duration_minutes)}</span>
          </div>
          <div class="proposed-controls">
            <div class="time-pair">
              <input type="time" value="${esc(t.start_time)}" onchange="updateProposedTime(${idx}, 'start_time', this.value)" />
              <span>–</span>
              <input type="time" value="${esc(t.end_time)}" onchange="updateProposedTime(${idx}, 'end_time', this.value)" />
            </div>
            <div style="display:flex; gap:6px; align-items:center; flex-wrap:wrap;">
              <button class="btn btn-sm" type="button" onclick="nudgeProposedDuration(${idx}, -15)">−15m</button>
              <button class="btn btn-sm" type="button" onclick="nudgeProposedDuration(${idx}, 15)">+15m</button>
              <button class="btn btn-sm" type="button" onclick="deferProposedTask(${idx})">→ Tomorrow</button>
              <button class="btn btn-danger-soft btn-sm" type="button" onclick="removeProposedTask(${idx})" title="Drop task">✕</button>
            </div>
          </div>
          ${issueHtml}
        </div>
      `;
    }).join("");
  }

  // Deferred to Tomorrow Tray
  const tray = $("deferred-tray");
  if (state.deferredTomorrow.length) {
    tray.classList.remove("hidden");
    $("deferred-count").textContent = String(state.deferredTomorrow.length);
    $("deferred-chips").innerHTML = state.deferredTomorrow.map((d, idx) => `
      <span class="deferred-chip">
        ${esc(d.title)} (${formatDuration(d.duration_minutes)})
        <button class="mini-icon-btn" type="button" onclick="restoreDeferredTask(${idx})" title="Bring back">↩</button>
      </span>
    `).join("");
  } else {
    tray.classList.add("hidden");
  }

  // Commit button state
  const commitBtn = $("commit-plan-btn");
  const cancelCount = (state.selectedCancelIds || new Set()).size;
  const canCommit =
    (isRealistic && r.tasks.length > 0) ||
    (r.tasks.length === 0 && (state.deferredTomorrow.length > 0 || cancelCount > 0));
  commitBtn.disabled = !canCommit;
  if (r.tasks.length === 0 && cancelCount > 0) {
    commitBtn.textContent = `🧹 Yes, Cancel ${cancelCount} Event(s) from ${shortDayWord(r.target_date)}`;
  } else if (r.tasks.length === 0 && state.deferredTomorrow.length > 0) {
    commitBtn.textContent = `📅 Schedule ${state.deferredTomorrow.length} Deferred Task(s) on Tomorrow`;
  } else if (isRealistic && cancelCount > 0) {
    commitBtn.textContent = `✅ Yes, Cancel ${cancelCount} & Add ${r.tasks.length} Task(s)`;
  } else if (isRealistic) {
    commitBtn.textContent = `✅ Yes, Add ${r.tasks.length} Task(s) to ${shortDayWord(r.target_date)}`;
  } else {
    commitBtn.textContent = "Rearrange or Auto-Fit Before Adding";
  }
}

window.updateProposedField = function(idx, field, value) {
  if (!state.review?.tasks[idx]) return;
  state.review.tasks[idx][field] = value;
};

window.updateProposedTime = async function(idx, field, value) {
  const t = state.review?.tasks[idx];
  if (!t || !value) return;
  t[field] = value;
  const s = parseTimeToMinutes(t.start_time);
  const e = parseTimeToMinutes(t.end_time);
  if (e > s) {
    t.duration_minutes = e - s;
  } else {
    t.end_time = minutesToTime(s + Math.max(15, t.duration_minutes || 30));
  }
  await revalidateReview();
};

window.nudgeProposedDuration = async function(idx, delta) {
  const t = state.review?.tasks[idx];
  if (!t) return;
  const s = parseTimeToMinutes(t.start_time);
  const newDur = Math.max(15, Math.min(480, (t.duration_minutes || 45) + delta));
  t.duration_minutes = newDur;
  t.end_time = minutesToTime(s + newDur);
  await revalidateReview();
};

window.removeProposedTask = async function(idx) {
  if (!state.review) return;
  state.review.tasks.splice(idx, 1);
  await revalidateReview();
};

window.deferProposedTask = async function(idx) {
  if (!state.review) return;
  const [task] = state.review.tasks.splice(idx, 1);
  if (task) state.deferredTomorrow.push(task);
  await revalidateReview();
};

window.restoreDeferredTask = async function(idx) {
  const [task] = state.deferredTomorrow.splice(idx, 1);
  if (task && state.review) {
    state.review.tasks.push(task);
    await revalidateReview();
  }
};

/* ---------- Manual Add / Edit Event Modal ---------- */

function bindEventModal() {
  const close = () => $("event-modal").classList.add("hidden");
  $("open-manual-btn").addEventListener("click", () => openAddEventModal());
  $("timeline-add-btn").addEventListener("click", () => openAddEventModal());
  $("close-event-btn").addEventListener("click", close);
  $("cancel-event-btn").addEventListener("click", close);
  $("event-backdrop").addEventListener("click", close);

  $("event-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = $("event-id-input").value.trim();
    const payload = {
      title: $("event-title-input").value.trim(),
      date: state.activeDate,
      target_date: $("event-date-input").value,
      start_time: $("event-start-input").value,
      end_time: $("event-end-input").value,
      category: $("event-cat-input").value,
      notes: $("event-notes-input").value.trim(),
    };

    try {
      if (id) {
        await api(`/api/events/${encodeURIComponent(id)}`, {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        showToast("Event updated");
      } else {
        await api("/api/events", {
          method: "POST",
          body: JSON.stringify({ ...payload, date: payload.target_date, source: "manual" }),
        });
        showToast("Event added to calendar");
      }
      close();
      await loadDay(state.activeDate);
    } catch (err) {
      showToast(err.message);
    }
  });

  $("delete-event-btn").addEventListener("click", async () => {
    const id = $("event-id-input").value.trim();
    if (!id) return;
    try {
      await api(`/api/events/${encodeURIComponent(id)}?date=${encodeURIComponent(state.activeDate)}`, {
        method: "DELETE",
      });
      close();
      await loadDay(state.activeDate);
      showToast("Event deleted");
    } catch (err) {
      showToast(err.message);
    }
  });
}

function openAddEventModal() {
  $("event-modal-title").textContent = "Add Manual Event";
  $("event-id-input").value = "";
  $("event-title-input").value = "";
  $("event-date-input").value = state.activeDate;
  $("event-cat-input").value = "personal";
  $("event-start-input").value = state.freeSlots[0]?.start_time || "11:00";
  const defStart = parseTimeToMinutes($("event-start-input").value);
  $("event-end-input").value = minutesToTime(defStart + 60);
  $("event-notes-input").value = "";
  $("delete-event-btn").classList.add("hidden");
  $("event-gcal-btn")?.classList.add("hidden");
  $("event-modal").classList.remove("hidden");
  $("event-title-input").focus();
}

window.openEditEventModal = function(id) {
  const ev = state.events.find((e) => e.id === id);
  if (!ev) return;
  $("event-modal-title").textContent = "Edit / Move Event";
  $("event-id-input").value = ev.id;
  $("event-title-input").value = ev.title;
  $("event-date-input").value = state.activeDate;
  $("event-cat-input").value = ev.category || "personal";
  $("event-start-input").value = ev.start_time;
  $("event-end-input").value = ev.end_time;
  $("event-notes-input").value = ev.notes || "";
  $("delete-event-btn").classList.remove("hidden");
  const gcalBtn = $("event-gcal-btn");
  if (gcalBtn) {
    gcalBtn.classList.remove("hidden");
    gcalBtn.onclick = () => {
      window.open(
        buildGoogleCalendarUrl(
          {
            title: $("event-title-input").value.trim() || ev.title,
            start_time: $("event-start-input").value || ev.start_time,
            end_time: $("event-end-input").value || ev.end_time,
            notes: $("event-notes-input").value.trim(),
          },
          $("event-date-input").value || state.activeDate
        ),
        "_blank",
        "noopener,noreferrer"
      );
    };
  }
  $("event-modal").classList.remove("hidden");
};

/* ---------- Settings Modal ---------- */

function bindSettingsModal() {
  const close = () => $("settings-modal").classList.add("hidden");
  $("open-settings-btn").addEventListener("click", () => {
    syncSettingsInputs();
    $("settings-modal").classList.remove("hidden");
  });
  $("close-settings-btn").addEventListener("click", close);
  $("cancel-settings-btn").addEventListener("click", close);
  $("settings-backdrop").addEventListener("click", close);

  $("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const wake_time = $("modal-wake-time").value;
    const sleep_time = $("modal-sleep-time").value;
    const buffer_minutes = Number($("modal-buffer").value);
    const key = $("gemini-key-input").value.trim();
    const overrideTime = $("plan-from-override").value.trim();

    try {
      state.settings = await api("/api/settings", {
        method: "PUT",
        body: JSON.stringify({ wake_time, sleep_time, buffer_minutes }),
      });
      state.geminiUserKey = key;
      state.planFromOverride = overrideTime;
      if (key) {
        sessionStorage.setItem("v2w_gemini_key", key);
      } else {
        sessionStorage.removeItem("v2w_gemini_key");
      }
      localStorage.removeItem("v2w_gemini_key"); // clear any legacy persistent key
      localStorage.setItem("v2w_plan_from", overrideTime);

      updateAiStatusChip();
      close();
      await loadDay(state.activeDate);
      showToast("Settings saved!");
    } catch (err) {
      showToast(err.message);
    }
  });
}

document.addEventListener("DOMContentLoaded", init);
