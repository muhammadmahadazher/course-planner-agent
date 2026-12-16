(() => {
  const CAT_COLORS = {
    gemini_llm: "#7c3aed",
    document: "#2563eb",
    calendar: "#059669",
    planning: "#d97706",
  };
  const CAT_LABELS = {
    gemini_llm: "Gemini LLM API",
    document: "Document Tools",
    calendar: "Calendar API",
    planning: "Planning & Export",
  };

  const state = {
    sessionId: null,
    files: [],
    isRunning: false,
    turns: 0,
    totalCalls: 0,
    conflicts: 0,
    eventsCreated: 0,
    emailReminders: 0,
    wordConverted: false,
    convertedPdfFileId: null,
    icsDownloadUrl: null,
    graphScope: "run", // 'run' or 'session'
    runAnalytics: null,
    sessionAnalytics: null,
  };

  const $ = (id) => document.getElementById(id);

  const apiKeyInput = $("apiKeyInput");
  const toggleKeyBtn = $("toggleKeyBtn");
  const envKeyBadge = $("envKeyBadge");
  const modelSelect = $("modelSelect");
  const topAuthBox = $("topAuthBox");
  const topUserEmail = $("topUserEmail");
  const topSignOutBtn = $("topSignOutBtn");

  const calendarBadge = $("calendarBadge");
  const signedOutActions = $("signedOutActions");
  const signedInActions = $("signedInActions");
  const signedInEmail = $("signedInEmail");
  const signOutBtn = $("signOutBtn");
  const oauthStatusHint = $("oauthStatusHint");

  const dropZone = $("dropZone");
  const fileInput = $("fileInput");
  const selectedFilesList = $("selectedFilesList");

  const oneMinToggle = $("oneMinToggle");
  const calendarModeSelect = $("calendarModeSelect");
  const promptInput = $("promptInput");
  const runAgentBtn = $("runAgentBtn");
  const newSessionBtn = $("newSessionBtn");
  const runSpinner = $("runSpinner");

  const traceList = $("traceList");
  const summaryContent = $("summaryContent");
  const exportBar = $("exportBar");
  const icsDownloadBtn = $("icsDownloadBtn");
  const convertedPdfBtn = $("convertedPdfBtn");

  const scopeRunBtn = $("scopeRunBtn");
  const scopeSessionBtn = $("scopeSessionBtn");
  const resetGraphBtn = $("resetGraphBtn");

  const calendarMetaInfo = $("calendarMetaInfo");
  const calendarEventsList = $("calendarEventsList");
  const refreshCalBtn = $("refreshCalBtn");
  const injectConflictBtn = $("injectConflictBtn");
  const clearAgentEventsBtn = $("clearAgentEventsBtn");

  const savedKey = sessionStorage.getItem("course_planner_gemini_key");
  if (savedKey) apiKeyInput.value = savedKey;
  apiKeyInput.addEventListener("input", () => {
    sessionStorage.setItem("course_planner_gemini_key", apiKeyInput.value.trim());
  });

  toggleKeyBtn.addEventListener("click", () => {
    const hidden = apiKeyInput.type === "password";
    apiKeyInput.type = hidden ? "text" : "password";
    toggleKeyBtn.textContent = hidden ? "Hide" : "Show";
  });

  function switchTab(tabId) {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabId));
    document.querySelectorAll(".tab-pane").forEach((p) => p.classList.toggle("active", p.id === tabId));
    if (tabId === "calendarTab") refreshCalendarEvents();
    if (tabId === "graphTab") renderGraphs();
  }
  document.querySelectorAll(".tab-btn").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderMarkdown(md) {
    if (!md) return "";
    const lines = md.replace(/\r\n/g, "\n").split("\n");
    let html = "";
    let inList = false;
    let inTable = false;

    const fmt = (s) =>
      esc(s)
        .replace(/&lt;br\s*\/?&gt;/gi, "<br>")
        .replace(/`([^`]+)`/g, "<code>$1</code>")
        .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
        .replace(/\*([^*]+)\*/g, "<em>$1</em>")
        .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+|\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');

    const close = () => {
      if (inList) { html += "</ul>"; inList = false; }
      if (inTable) { html += "</tbody></table>"; inTable = false; }
    };

    for (const raw of lines) {
      const line = raw.trim();
      if (!line) { close(); continue; }
      if (line.startsWith("|") && line.endsWith("|")) {
        if (inList) { html += "</ul>"; inList = false; }
        const cells = line.slice(1, -1).split("|").map((c) => c.trim());
        if (cells.every((c) => /^:?-{2,}:?$/.test(c))) continue;
        if (!inTable) {
          inTable = true;
          html += "<table><thead><tr>" + cells.map((c) => `<th>${fmt(c)}</th>`).join("") + "</tr></thead><tbody>";
        } else {
          html += "<tr>" + cells.map((c) => `<td>${fmt(c)}</td>`).join("") + "</tr>";
        }
        continue;
      } else if (inTable) {
        html += "</tbody></table>";
        inTable = false;
      }
      if (line.startsWith("### ")) { close(); html += `<h3>${fmt(line.slice(4))}</h3>`; continue; }
      if (line.startsWith("## ")) { close(); html += `<h2>${fmt(line.slice(3))}</h2>`; continue; }
      if (line.startsWith("# ")) { close(); html += `<h1>${fmt(line.slice(2))}</h1>`; continue; }
      if (/^[-*•]\s+/.test(line)) {
        if (!inList) { html += "<ul>"; inList = true; }
        html += `<li>${fmt(line.replace(/^[-*•]\s+/, ""))}</li>`;
        continue;
      }
      close();
      html += `<p>${fmt(line)}</p>`;
    }
    close();
    return html;
  }

  function updateStats() {
    $("mTurns").textContent = String(state.turns);
    $("mTotalCalls").textContent = String(state.totalCalls);
    $("mWordPdf").textContent = state.wordConverted ? "Yes" : "No";
    $("mConflicts").textContent = String(state.conflicts);
    $("mEvents").textContent = String(state.eventsCreated);
    $("mEmails").textContent = String(state.emailReminders);
  }

  function resetRunStats() {
    state.turns = 0;
    state.totalCalls = 0;
    state.conflicts = 0;
    state.eventsCreated = 0;
    state.emailReminders = 0;
    state.wordConverted = false;
    state.convertedPdfFileId = null;
    state.icsDownloadUrl = null;
    state.runAnalytics = null;
    updateStats();
    exportBar.classList.add("hidden");
    icsDownloadBtn.classList.add("hidden");
    convertedPdfBtn.classList.add("hidden");
    renderGraphs();
  }

  // ------------------------------------------------------------------
  // Live SVG Call Distribution & Per-Tool Graphs
  // ------------------------------------------------------------------
  function getActiveAnalytics() {
    if (state.graphScope === "run" && state.runAnalytics) return state.runAnalytics;
    if (state.sessionAnalytics) return state.sessionAnalytics;
    return {
      total_calls: 0,
      gemini_llm_calls: 0,
      gemini_tokens: { prompt: 0, output: 0, total: 0 },
      category_distribution: { gemini_llm: 0, document: 0, calendar: 0, planning: 0 },
      per_tool_stats: [],
      recent_calls: [],
    };
  }

  function renderGraphs() {
    const a = getActiveAnalytics();
    const dist = a.category_distribution || { gemini_llm: 0, document: 0, calendar: 0, planning: 0 };
    const total = Object.values(dist).reduce((acc, v) => acc + Number(v || 0), 0);

    $("gTotalCalls").textContent = String(total);
    $("gLlmCalls").textContent = String(dist.gemini_llm || 0);
    $("gCalCalls").textContent = String(dist.calendar || 0);
    $("gDocPlanCalls").textContent = String((dist.document || 0) + (dist.planning || 0));

    const tok = a.gemini_tokens || { prompt: 0, output: 0, total: 0 };
    $("graphTokenSummary").textContent = `Gemini Tokens: ${tok.total.toLocaleString()} (in: ${tok.prompt.toLocaleString()}, out: ${tok.output.toLocaleString()})`;

    // 1. Render SVG Donut Chart
    const svg = $("donutSvg");
    const r = 64;
    const cx = 90;
    const cy = 90;
    const circ = 2 * Math.PI * r;
    const keys = ["gemini_llm", "document", "calendar", "planning"];

    if (total === 0) {
      svg.innerHTML = `
        <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="#e2e8f0" stroke-width="24"></circle>
        <text x="${cx}" y="${cy - 3}" text-anchor="middle" font-size="20" font-weight="700" fill="#64748b">0</text>
        <text x="${cx}" y="${cy + 14}" text-anchor="middle" font-size="11" fill="#94a3b8">calls</text>
      `;
    } else {
      let offset = 0;
      let arcs = "";
      for (const k of keys) {
        const val = Number(dist[k] || 0);
        if (val <= 0) continue;
        const frac = val / total;
        const dash = frac * circ;
        arcs += `<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${CAT_COLORS[k]}" stroke-width="24"
          stroke-dasharray="${dash.toFixed(2)} ${(circ - dash).toFixed(2)}"
          stroke-dashoffset="${(-offset).toFixed(2)}"
          transform="rotate(-90 ${cx} ${cy})"></circle>`;
        offset += dash;
      }
      svg.innerHTML = `
        ${arcs}
        <text x="${cx}" y="${cy - 3}" text-anchor="middle" font-size="22" font-weight="700" fill="#0f172a">${total}</text>
        <text x="${cx}" y="${cy + 15}" text-anchor="middle" font-size="11" fill="#64748b">total calls</text>
      `;
    }

    // 2. Category Legend
    $("categoryLegend").innerHTML = keys
      .map((k) => {
        const val = Number(dist[k] || 0);
        const pct = total > 0 ? Math.round((val / total) * 100) : 0;
        return `
          <div class="legend-row">
            <span class="legend-left">
              <span class="legend-dot" style="background:${CAT_COLORS[k]}"></span>
              <span>${CAT_LABELS[k]}</span>
            </span>
            <strong>${val} <span class="hint">(${pct}%)</span></strong>
          </div>
        `;
      })
      .join("");

    // 3. Per-Tool Horizontal Bars
    const stats = a.per_tool_stats || [];
    const barsEl = $("toolBarsList");
    if (!stats.length && !(dist.gemini_llm > 0)) {
      barsEl.innerHTML = `<p class="empty" style="padding:18px 0;">Run the agent to see live API &amp; tool distribution.</p>`;
    } else {
      const combined = [];
      if ((dist.gemini_llm || 0) > 0) {
        combined.push({ tool: "gemini.generate_content", category: "gemini_llm", count: dist.gemini_llm, avg_ms: null });
      }
      for (const s of stats) combined.push(s);
      const maxCount = Math.max(1, ...combined.map((x) => x.count));

      barsEl.innerHTML = combined
        .map((item) => {
          const pct = Math.max(8, Math.round((item.count / maxCount) * 100));
          const color = CAT_COLORS[item.category] || "#2563eb";
          const lat = item.avg_ms != null ? ` • avg ${item.avg_ms}ms` : "";
          return `
            <div class="bar-row">
              <div class="bar-meta">
                <span class="bar-name">${esc(item.tool)}</span>
                <span><strong>${item.count}</strong><span class="hint">${lat}</span></span>
              </div>
              <div class="bar-track">
                <div class="bar-fill" style="width:${pct}%;background:${color}"></div>
              </div>
            </div>
          `;
        })
        .join("");
    }

    // 4. Chronological Execution Sequence Strip
    const seq = a.recent_calls || [];
    const seqEl = $("sequenceStrip");
    if (!seq.length) {
      seqEl.innerHTML = `<span class="hint">Waiting for agent calls...</span>`;
    } else {
      seqEl.innerHTML = seq
        .map((c, idx) => {
          const label = c.kind === "gemini_llm" ? `T${c.turn} LLM` : `${c.name}`;
          return `<span class="seq-pill seq-${esc(c.category)}" title="${esc(c.name)} (${c.duration_ms}ms)">${idx + 1}. ${esc(label)}</span>`;
        })
        .join("");
    }
  }

  scopeRunBtn.addEventListener("click", () => {
    state.graphScope = "run";
    scopeRunBtn.className = "btn btn-primary btn-sm";
    scopeSessionBtn.className = "btn btn-light btn-sm";
    renderGraphs();
  });
  scopeSessionBtn.addEventListener("click", () => {
    state.graphScope = "session";
    scopeSessionBtn.className = "btn btn-primary btn-sm";
    scopeRunBtn.className = "btn btn-light btn-sm";
    renderGraphs();
  });
  resetGraphBtn.addEventListener("click", async () => {
    const res = await fetch("/api/analytics/reset", { method: "POST" });
    const data = await res.json();
    state.runAnalytics = null;
    state.sessionAnalytics = data.session || null;
    renderGraphs();
  });

  // ------------------------------------------------------------------
  // Google Auth Status & Real Sign Out
  // ------------------------------------------------------------------
  function renderCalStatus(cal) {
    if (!cal) return;
    if (cal.google_connected) {
      calendarBadge.className = "pill pill-google";
      calendarBadge.textContent = `Connected`;
      signedOutActions.classList.add("hidden");
      signedInActions.classList.remove("hidden");
      signedInEmail.textContent = cal.user_email || "Google Account";
      topAuthBox.classList.remove("hidden");
      topUserEmail.textContent = cal.user_email || "Google Connected";
      oauthStatusHint.textContent =
        calendarModeSelect.value === "sandbox"
          ? "Local Sandbox is selected above. Switch back to Google Calendar anytime, or Sign Out."
          : `Live sync active (${cal.timezone}). Events & email reminders go straight to your Google account.`;
    } else {
      calendarBadge.className = "pill pill-sandbox";
      calendarBadge.textContent = cal.google_configured ? "Signed Out" : "Sandbox Mode";
      signedOutActions.classList.remove("hidden");
      signedInActions.classList.add("hidden");
      topAuthBox.classList.add("hidden");
      oauthStatusHint.textContent = cal.google_configured
        ? "Click Sign in with Google Calendar to approve access on Google's permission page."
        : "Using Local Sandbox. Add Google OAuth credentials in .env or project root for 1-click Google Sign-In.";
    }
  }

  async function performSignOut() {
    if (!confirm("Sign out of your Google Calendar account and revoke the local session token?")) return;
    try {
      const res = await fetch("/auth/google/signout", { method: "POST" });
      const data = await res.json();
      if (!data.ok) alert(data.error || "Sign out failed.");
    } catch (err) {
      alert(`Sign out error: ${err.message}`);
    }
    await loadHealth();
    await refreshCalendarEvents();
  }

  signOutBtn.addEventListener("click", performSignOut);
  topSignOutBtn.addEventListener("click", performSignOut);

  async function loadHealth() {
    try {
      const res = await fetch("/api/health");
      const data = await res.json();
      envKeyBadge.textContent = data.has_env_api_key
        ? "Using GEMINI_API_KEY from .env (you can override in the top bar)."
        : "Paste your Google AI Studio API key in the top bar before running.";
      renderCalStatus(data.calendar);
      if (data.analytics) {
        state.sessionAnalytics = data.analytics;
        renderGraphs();
      }
    } catch {
      calendarBadge.textContent = "Offline";
    }
  }

  // ------------------------------------------------------------------
  // Calendar Display
  // ------------------------------------------------------------------
  function fmtMins(m) {
    const n = Number(m);
    if (n === 0) return "0m";
    if (n < 60) return `${n}m`;
    if (n < 1440) return `${(n / 60).toFixed(n % 60 === 0 ? 0 : 1)}h`;
    return `${(n / 1440).toFixed(n % 1440 === 0 ? 0 : 1)}d`;
  }

  function fmtRange(sIso, eIso) {
    try {
      const s = new Date(sIso);
      const e = new Date(eIso);
      const same = s.toDateString() === e.toDateString();
      return `${s.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "medium" })} → ${
        same ? e.toLocaleTimeString(undefined, { timeStyle: "medium" }) : e.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "medium" })
      }`;
    } catch {
      return `${sIso} → ${eIso}`;
    }
  }

  async function refreshCalendarEvents() {
    const mode = calendarModeSelect.value;
    try {
      const [sRes, eRes] = await Promise.all([
        fetch(`/api/calendar/status?mode=${encodeURIComponent(mode)}`),
        fetch(`/api/calendar/events?mode=${encodeURIComponent(mode)}`),
      ]);
      const status = await sRes.json();
      const data = await eRes.json();
      renderCalStatus(status);

      if (!data.ok) {
        calendarMetaInfo.textContent = data.error || "Failed to load events.";
        return;
      }

      calendarMetaInfo.textContent = `${data.mode === "google_calendar" ? "Google Calendar" : "Sandbox"} • ${data.user_email || ""} • ${data.timezone} (${data.count} events)`;
      const events = data.events || [];
      if (!events.length) {
        calendarEventsList.innerHTML = `<p class="empty">No scheduled events yet.</p>`;
        return;
      }

      calendarEventsList.innerHTML = events
        .map((ev) => {
          const rems = (ev.reminders || [])
            .map((r) => `<span class="rem-chip ${r.method === "popup" ? "rem-popup" : ""}">${r.method === "email" ? "Email" : "Popup"} ${fmtMins(r.minutes)} before</span>`)
            .join("");
          const link = ev.html_link
            ? `<a href="${esc(ev.html_link)}" target="_blank" rel="noopener" class="hint">Open in Google &nearr;</a>`
            : `<span class="hint">${ev.source === "course_planner_ai_agent" ? "Agent" : "Existing"}</span>`;
          return `
            <div class="event-card event-type-${esc((ev.event_type || "other").toLowerCase())}">
              <div class="event-top">
                <div>
                  <h3 class="event-title">${esc(ev.title)}</h3>
                  <div class="event-time">${esc(fmtRange(ev.start_iso, ev.end_iso))}</div>
                </div>
                ${link}
              </div>
              ${ev.description ? `<div class="event-desc">${esc(ev.description)}</div>` : ""}
              ${rems ? `<div class="row-gap">${rems}</div>` : ""}
            </div>
          `;
        })
        .join("");
    } catch (err) {
      calendarMetaInfo.textContent = err.message;
    }
  }

  // ------------------------------------------------------------------
  // Multi-File Upload & Quick Demos
  // ------------------------------------------------------------------
  function renderSelectedFiles() {
    if (!state.files.length) {
      selectedFilesList.classList.add("hidden");
      selectedFilesList.innerHTML = "";
      return;
    }
    selectedFilesList.classList.remove("hidden");
    selectedFilesList.innerHTML = state.files
      .map((item) => {
        const pf = item.preflight || {};
        let badgeCls = "badge-err";
        let badgeTxt = pf.error_code || "INVALID";
        if (pf.is_valid) {
          if (pf.requires_pdf_conversion) {
            badgeCls = "badge-warn";
            badgeTxt = "WORD -> PDF";
          } else {
            badgeCls = "badge-ok";
            badgeTxt = "VALID PDF";
          }
        }
        return `
          <div class="file-chip">
            <div style="min-width:0;">
              <strong style="display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(item.original_filename)}</strong>
              <div class="hint">${(item.size_bytes / 1024).toFixed(1)} KB</div>
            </div>
            <div class="row-gap" style="flex-shrink:0;">
              <span class="badge ${badgeCls}">${esc(badgeTxt)}</span>
              <button type="button" class="btn btn-light btn-sm remove-file-btn" data-fid="${esc(item.file_id)}">&times;</button>
            </div>
          </div>
        `;
      })
      .join("");

    selectedFilesList.querySelectorAll(".remove-file-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.files = state.files.filter((f) => f.file_id !== btn.dataset.fid);
        renderSelectedFiles();
      });
    });
  }

  async function uploadFiles(fileList) {
    for (const file of Array.from(fileList)) {
      const fd = new FormData();
      fd.append("file", file);
      const res = await fetch("/api/files/upload", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) {
        alert(data.detail || `Upload failed for ${file.name}`);
        continue;
      }
      state.files.push({
        file_id: data.file.file_id,
        original_filename: data.file.original_filename,
        size_bytes: data.file.size_bytes,
        preflight: data.preflight_check,
      });
    }
    fileInput.value = "";
    renderSelectedFiles();
  }

  dropZone.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", () => fileInput.files?.length && uploadFiles(fileInput.files));
  dropZone.addEventListener("dragover", (e) => { e.preventDefault(); dropZone.classList.add("drag-over"); });
  dropZone.addEventListener("dragleave", () => dropZone.classList.remove("drag-over"));
  dropZone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropZone.classList.remove("drag-over");
    if (e.dataTransfer?.files?.length) uploadFiles(e.dataTransfer.files);
  });

  document.querySelectorAll(".chip-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const names = (btn.dataset.demos || "").split(",").map((s) => s.trim()).filter(Boolean);
      const loaded = [];
      for (const name of names) {
        const res = await fetch(`/api/demos/load/${encodeURIComponent(name)}`, { method: "POST" });
        const data = await res.json();
        if (!res.ok) return alert(data.detail || `Failed to load ${name}`);
        loaded.push({
          file_id: data.file.file_id,
          original_filename: data.file.original_filename,
          size_bytes: data.file.size_bytes,
          preflight: data.preflight_check,
        });
      }
      state.files = loaded;
      renderSelectedFiles();
      oneMinToggle.checked = btn.dataset.onemin === "true";
    });
  });

  // ------------------------------------------------------------------
  // Live Agent Streaming & Trace
  // ------------------------------------------------------------------
  function summarizeResult(name, res) {
    if (!res || typeof res !== "object") return String(res ?? "");
    if (res.ok === false || res.is_valid === false) return `${res.error_code || "ERROR"}: ${res.error || "Failed"}`;
    if (name === "inspect_uploaded_file") return `Valid ${String(res.detected_format || "").toUpperCase()} (${res.size_bytes} bytes).`;
    if (name === "convert_word_to_pdf") return res.already_pdf ? "Already PDF." : `Converted to ${res.converted_pdf_filename} (${res.converter_used}).`;
    if (name === "extract_pdf_text") return `Extracted ${res.character_count} chars and ${res.tables_found} table(s).`;
    if (name === "list_calendar_events") return `Read ${res.count} existing event(s).`;
    if (name === "analyze_schedule_and_conflicts") return res.summary || "Checked schedule.";
    if (name === "create_calendar_events_batch") return `Scheduled ${res.created_count} event(s) on ${res.mode} (skipped ${res.skipped_duplicate_count} dupes).`;
    if (name === "export_schedule_ics") return `Exported ${res.event_count} event(s) to ${res.filename}.`;
    return res.message || JSON.stringify(res).slice(0, 180);
  }

  function appendTrace(ev) {
    if (ev.analytics) {
      if (ev.analytics.run) state.runAnalytics = ev.analytics.run;
      if (ev.analytics.session) state.sessionAnalytics = ev.analytics.session;
      state.totalCalls = state.runAnalytics ? state.runAnalytics.total_calls : state.totalCalls;
      renderGraphs();
    }

    const isErr = ev.kind === "tool_result" && ev.content && (ev.content.ok === false || ev.content.is_valid === false);
    const el = document.createElement("div");
    el.className = `trace-item trace-${ev.kind}${isErr ? " is-error" : ""}`;

    let tagClass = "tag-call", tagLabel = ev.kind, text = "", jsonObj = null;
    if (ev.kind === "thought") {
      tagClass = "tag-thought"; tagLabel = "REASONING"; text = String(ev.content || "");
    } else if (ev.kind === "tool_call") {
      tagClass = "tag-call"; tagLabel = "TOOL CALL";
      text = `Calling ${ev.tool_name}(...)`; jsonObj = ev.tool_args || {};
    } else if (ev.kind === "tool_result") {
      tagClass = isErr ? "tag-err" : "tag-result"; tagLabel = isErr ? "REJECTED / ERROR" : "TOOL RESULT";
      text = summarizeResult(ev.tool_name, ev.content); jsonObj = ev.content;
      if (ev.tool_name === "convert_word_to_pdf" && ev.content?.converted_pdf_file_id) {
        state.wordConverted = true; state.convertedPdfFileId = ev.content.converted_pdf_file_id;
      }
      if (ev.tool_name === "analyze_schedule_and_conflicts" && ev.content) {
        state.conflicts = Math.max(state.conflicts, (ev.content.conflicts_with_existing_calendar || []).length + (ev.content.internal_overlaps || []).length);
      }
      if (ev.tool_name === "create_calendar_events_batch" && ev.content?.created_events) {
        state.eventsCreated += ev.content.created_count || 0;
        for (const item of ev.content.created_events) {
          state.emailReminders += (item.reminders || []).filter((r) => r.method === "email").length;
        }
      }
      if (ev.tool_name === "export_schedule_ics" && ev.content?.download_url) {
        state.icsDownloadUrl = ev.content.download_url;
      }
    } else if (ev.kind === "error") {
      tagClass = "tag-err"; tagLabel = "ERROR"; text = String(ev.content || "");
    } else if (ev.kind === "final_response") {
      tagClass = "tag-final"; tagLabel = "DONE"; text = "Final schedule report ready in the Final Plan tab.";
    }

    if (ev.turn && ev.turn > state.turns) state.turns = ev.turn;
    updateStats();

    el.innerHTML = `
      <div class="trace-head">
        <span class="trace-tag ${tagClass}">${tagLabel}</span>
        ${ev.tool_name ? `<span class="trace-tool">${esc(ev.tool_name)}</span>` : ""}
        <span class="trace-meta">Turn ${ev.turn ?? 0}${ev.duration_ms != null ? " • " + ev.duration_ms + "ms" : ""}</span>
      </div>
      <div class="trace-text">${esc(text)}</div>
      ${jsonObj ? `<details><summary>Details</summary><pre>${esc(JSON.stringify(jsonObj, null, 2))}</pre></details>` : ""}
    `;
    traceList.appendChild(el);
  }

  async function runAgent() {
    if (state.isRunning) return;
    const fids = state.files.map((f) => f.file_id);
    if (!fids.length && !promptInput.value.trim()) {
      return alert("Provide Input 1 (upload one or more course files or click a Quick Demo) or type a follow-up request.");
    }
    state.isRunning = true;
    runAgentBtn.disabled = true;
    runSpinner.classList.remove("hidden");
    resetRunStats();
    traceList.innerHTML = "";
    summaryContent.innerHTML = `<p class="empty">Running...</p>`;

    try {
      const resp = await fetch("/api/agent/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          session_id: state.sessionId,
          file_ids: fids,
          user_message: promptInput.value.trim(),
          gemini_api_key: apiKeyInput.value.trim() || null,
          model: modelSelect.value,
          calendar_mode: calendarModeSelect.value,
          test_1min_mode: oneMinToggle.checked,
        }),
      });
      if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status}`);

      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) !== -1) {
          const block = buf.slice(0, idx).trim();
          buf = buf.slice(idx + 2);
          if (!block || block.startsWith(":")) continue;
          let evName = "message", dataLines = [];
          for (const line of block.split("\n")) {
            if (line.startsWith("event:")) evName = line.slice(6).trim();
            else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
          }
          if (!dataLines.length) continue;
          const payload = JSON.parse(dataLines.join("\n"));
          if (evName === "trace") appendTrace(payload);
          else if (evName === "complete") finishRun(payload);
        }
      }
    } catch (err) {
      appendTrace({ turn: 0, kind: "error", content: err.message });
    } finally {
      state.isRunning = false;
      runAgentBtn.disabled = false;
      runSpinner.classList.add("hidden");
    }
  }

  function finishRun(res) {
    if (res.session_id) state.sessionId = res.session_id;
    const t = res.telemetry || {};
    if (t.reasoning_turns != null) state.turns = t.reasoning_turns;
    if (t.word_converted_to_pdf != null) state.wordConverted = Boolean(t.word_converted_to_pdf);
    if (t.conflicts_detected != null) state.conflicts = t.conflicts_detected;
    if (t.events_created != null) state.eventsCreated = t.events_created;
    if (t.email_reminders_configured != null) state.emailReminders = t.email_reminders_configured;
    if (t.ics_download_url) state.icsDownloadUrl = t.ics_download_url;
    if (t.converted_pdf_file_id) state.convertedPdfFileId = t.converted_pdf_file_id;
    if (res.analytics) {
      if (res.analytics.run) state.runAnalytics = res.analytics.run;
      if (res.analytics.session) state.sessionAnalytics = res.analytics.session;
      state.totalCalls = state.runAnalytics ? state.runAnalytics.total_calls : state.totalCalls;
    }
    updateStats();
    renderGraphs();

    summaryContent.innerHTML = renderMarkdown(res.final_response || res.error || "Done.");
    if (state.icsDownloadUrl || state.convertedPdfFileId) {
      exportBar.classList.remove("hidden");
      if (state.icsDownloadUrl) { icsDownloadBtn.href = state.icsDownloadUrl; icsDownloadBtn.classList.remove("hidden"); }
      if (state.convertedPdfFileId) { convertedPdfBtn.href = `/api/files/${state.convertedPdfFileId}/download`; convertedPdfBtn.classList.remove("hidden"); }
    }
    promptInput.value = "";
    refreshCalendarEvents();
  }

  runAgentBtn.addEventListener("click", runAgent);
  newSessionBtn.addEventListener("click", async () => {
    if (state.sessionId) await fetch(`/api/agent/session/reset?session_id=${encodeURIComponent(state.sessionId)}`, { method: "POST" });
    state.sessionId = null;
    state.files = [];
    renderSelectedFiles();
    resetRunStats();
    traceList.innerHTML = `<p class="empty">Session reset.</p>`;
    summaryContent.innerHTML = `<p class="empty">Run the agent to see the new plan.</p>`;
  });

  refreshCalBtn.addEventListener("click", refreshCalendarEvents);
  calendarModeSelect.addEventListener("change", refreshCalendarEvents);

  injectConflictBtn.addEventListener("click", async () => {
    const res = await fetch("/api/calendar/sandbox/inject-conflict", { method: "POST" });
    const data = await res.json();
    if (data.ok) {
      await refreshCalendarEvents();
      alert(`Added busy conflict in Sandbox (${fmtRange(data.event.start_iso, data.event.end_iso)}). Run the 1-Min Demo now to watch the agent avoid it!`);
    }
  });

  clearAgentEventsBtn.addEventListener("click", async () => {
    if (!confirm("Clear all Course Planner Agent events from the active calendar?")) return;
    const res = await fetch(`/api/calendar/clear-agent-events?mode=${encodeURIComponent(calendarModeSelect.value)}`, { method: "POST" });
    const data = await res.json();
    alert(data.ok ? `Removed ${data.deleted_count} event(s).` : data.error);
    refreshCalendarEvents();
  });

  loadHealth();
  refreshCalendarEvents();
  renderGraphs();
})();
