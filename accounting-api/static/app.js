(() => {
  "use strict";

  const I18N = window.I18N;
  const ICONS = window.ICONS;
  const t = (key, vars) => I18N.t(key, vars);
  const ico = (name, cls = "ico") => ICONS.svg(name, cls);

  const CAT_COLORS = ["#38bdf8", "#a855f7", "#34d399", "#fbbf24", "#f472b6", "#60a5fa", "#fb7185", "#2dd4bf"];

  const state = {
    user: null,
    csrfToken: "",
    meta: null,
    stats: null,
    docs: [],
    batches: [],
    runs: [],
    statusFilter: "all",
    clientFilter: "",
    searchQuery: "",
    tab: "dash",
    editingCell: null,
    modalDocId: null,
    prevSnap: new Map(),
    validateTimer: null,
    pollTimer: null,
    settingsCache: null,
    customersCache: [],
    ollamaModels: [],
    usersCache: [],
    sysStatusCache: null,
    llmRules: [],
    ruleCatFilter: "all",
    ruleScopeFilter: "",
    promptPreviewOpen: false,
  };

  const TAB_TITLE_KEYS = {
    dash: "title_dash",
    batches: "title_batches",
    config: "title_config",
    "ai-rules": "title_ai_rules",
    users: "title_users",
    system: "title_system",
  };

  const STATUS_META = {
    enqueuing:    { key: "status_queued",       cls: "s-queued",       spin: true },
    queued:       { key: "status_queued",       cls: "s-queued",       spin: true },
    processing:   { key: "status_processing",   cls: "s-processing",   spin: true },
    ready:        { key: "status_ready",        cls: "s-ready" },
    needs_review: { key: "status_needs_review", cls: "s-needs_review" },
    failed:       { key: "status_failed",       cls: "s-failed" },
    approved:     { key: "status_approved",     cls: "s-approved" },
    exported:     { key: "status_exported",     cls: "s-exported" },
    rejected:     { key: "status_rejected",     cls: "s-rejected" },
  };

  const FILTER_CHIPS = [
    ["all",          "chip_all",          ""],
    ["needs_review", "chip_needs_review", "dot-red"],
    ["ready",        "chip_ready",        "dot-green"],
    ["approved",     "chip_approved",     "dot-emerald"],
    ["exported",     "chip_exported",     "dot-purple"],
    ["failed",       "chip_failed",       "dot-amber"],
    ["rejected",     "chip_rejected",     "dot-muted"],
  ];

  const FIELD_LABEL_KEYS = {
    client: "fld_client",
    doc_type: "fld_doc_type",
    vendor_name: "fld_vendor_name",
    vendor_tax_id: "fld_vendor_tax_id",
    customer_name: "fld_customer_name",
    customer_tax_id: "fld_customer_tax_id",
    invoice_number: "fld_invoice_number",
    invoice_date: "fld_invoice_date",
    allocation_number: "fld_allocation_number",
    amount_before_vat: "fld_net",
    vat_amount: "fld_vat",
    total: "fld_total",
    currency: "fld_currency",
    expense_category: "fld_expense_category",
    description: "fld_description",
  };

  const AUDIT_ACTION_KEYS = {
    received: "audit_received",
    extracted: "audit_extracted",
    edited: "audit_edited",
    approved: "audit_approved",
    rejected: "audit_rejected",
    reverted: "audit_reverted",
    reopened: "audit_reopened",
    exported: "audit_exported",
    batch_reversed: "audit_batch_reversed",
    learned: "audit_learned",
    failed: "audit_failed",
    alert_sent: "audit_alert_sent",
    uploaded: "audit_uploaded",
    settings_updated: "audit_settings_updated",
    customers_synced: "audit_customers_synced",
    login_success: "audit_login_success",
    password_changed: "audit_password_changed",
    llm_rule_created: "audit_llm_rule_created",
    llm_rule_updated: "audit_llm_rule_updated",
    llm_rule_deleted: "audit_llm_rule_deleted",
    llm_rules_restored: "audit_llm_rules_restored",
    llm_rules_imported: "audit_llm_rules_imported",
    ingested_email: "audit_ingested_email",
    ingested_whatsapp: "audit_ingested_whatsapp",
    ingested_api: "audit_ingested_api",
  };

  const RULE_CAT_KEYS = {
    all: "rules_cat_all",
    doc_type: "rules_cat_doc_type",
    vendor: "rules_cat_vendor",
    customer: "rules_cat_customer",
    amounts: "rules_cat_amounts",
    dates: "rules_cat_dates",
    general: "rules_cat_general",
  };

  const RULE_SCOPE_KEYS = {
    both: "rules_scope_both",
    text: "rules_scope_text",
    vision: "rules_scope_vision",
  };

  const $ = (sel, root = document) => root.querySelector(sel);
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c]));
  const fmtMoney = (v) => (typeof v === "number" && !Number.isNaN(v)) ? v.toLocaleString(I18N.locale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " ₪" : "—";
  const fmtNum = (v) => (typeof v === "number" && !Number.isNaN(v)) ? v.toLocaleString(I18N.locale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : "—";
  const fmtTs = (s) => s ? String(s).replace("T", " ").slice(0, 16) : "";

  function fieldLabel(k) {
    if (k === "currency") return I18N.getLang() === "en" ? "Currency" : "מטבע";
    const dk = FIELD_LABEL_KEYS[k];
    return dk ? t(dk) : k;
  }

  function auditLabel(action) {
    const dk = AUDIT_ACTION_KEYS[action];
    return dk ? t(dk) : action;
  }

  async function api(url, opts = {}) {
    const method = (opts.method || "GET").toUpperCase();
    const headers = { ...(opts.headers || {}) };
    if (!(opts.body instanceof FormData) && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    if (!["GET", "HEAD", "OPTIONS"].includes(method) && state.csrfToken) {
      headers["X-CSRF-Token"] = state.csrfToken;
    }
    const res = await fetch(url, { ...opts, method, headers, credentials: "same-origin" });
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch { data = text; }
    if (!res.ok) {
      if (res.status === 401 && url !== "/api/auth/login" && url !== "/api/auth/me") {
        showLogin(t("session_expired"));
      }
      const msg = (data && (data.detail?.detail || data.detail)) || `HTTP ${res.status}`;
      const err = new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  function toast(msg, kind = "") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    $("#toasts").appendChild(el);
    setTimeout(() => el.remove(), 4500);
  }

  function vatRateFor(dateStr) {
    const rates = (state.meta && state.meta.vat_rates) || [{ from: "2025-01-01", rate: 0.18 }];
    let chosen = rates[0].rate;
    const sorted = [...rates].sort((a, b) => a.from.localeCompare(b.from));
    for (const r of sorted) {
      if (!dateStr || r.from <= dateStr) chosen = r.rate;
    }
    return chosen;
  }

  function isDeductible(docType) {
    const list = (state.meta && state.meta.vat_deductible_types) || ["tax_invoice", "tax_invoice_receipt", "credit_note"];
    return list.includes(docType);
  }

  function catName(key) {
    const raw = (state.meta && state.meta.categories && state.meta.categories[key]?.name) || key;
    return I18N.categoryLabel(key, raw);
  }

  function docTypeName(key) {
    const raw = (state.meta && state.meta.document_types && state.meta.document_types[key]) || key;
    return I18N.docTypeLabel(key, raw);
  }

  // ------------------------------------------------------------------ theme & language sync
  function syncThemeAndLangUi(rerender = true) {
    const lang = I18N.getLang();
    const theme = I18N.getTheme();
    document.querySelectorAll("[data-lang-btn]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.langBtn === lang);
    });
    document.querySelectorAll("[data-theme-toggle]").forEach((btn) => {
      btn.setAttribute("aria-pressed", theme === "dark" ? "true" : "false");
    });

    I18N.applyStatic(document);
    updatePageTitle();
    renderUserBadge();

    if (!rerender || !state.user || state.user.must_change_password) return;
    applyMetaToDom();
    renderFormatChecks();
    renderKpis();
    renderChips();
    renderCatBars();
    renderTable();
    renderBatches();
    if (state.tab === "config" && state.settingsCache) renderConfigPage(state.settingsCache, state.customersCache);
    if (state.tab === "ai-rules") {
      renderRuleChips();
      renderRules();
      if (state.promptPreviewOpen) loadPromptPreview();
    }
    if (state.tab === "users" && state.usersCache.length) renderUsersTable(state.usersCache);
    if (state.tab === "system" && state.sysStatusCache) renderSystemPage(state.sysStatusCache);
    if (state.modalDocId) openModal(state.modalDocId);
  }

  let globalControlsBound = false;
  function bindGlobalControls() {
    if (globalControlsBound) return;
    globalControlsBound = true;
    document.querySelectorAll("[data-theme-toggle]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const next = I18N.getTheme() === "dark" ? "light" : "dark";
        I18N.setTheme(next);
        syncThemeAndLangUi(false);
      });
    });
    document.querySelectorAll("[data-lang-btn]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const next = btn.dataset.langBtn;
        if (next === I18N.getLang()) return;
        I18N.setLang(next);
        syncThemeAndLangUi(true);
      });
    });
  }

  function updatePageTitle() {
    const key = TAB_TITLE_KEYS[state.tab] || "title_dash";
    const el = $("#pageTitle");
    if (el) el.textContent = t(key);
  }

  function renderUserBadge() {
    if (!state.user) return;
    const roleLbl = state.user.role === "admin" ? t("role_admin") : t("role_bookkeeper");
    $("#userBadge").innerHTML = `${ico("user", "ico ico-sm")}<span>${esc(state.user.display_name)} (${esc(roleLbl)})</span>`;
  }

  function closeMobileSidebar() {
    $("#sidebar")?.classList.remove("open");
    $("#sidebarBackdrop")?.classList.add("hidden");
  }

  // ------------------------------------------------------------------ auth & session
  function showLogin(errMsg = "") {
    if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = null; }
    state.user = null;
    state.csrfToken = "";
    closeMobileSidebar();
    $("#appView").classList.add("hidden");
    $("#loginView").classList.remove("hidden");
    syncThemeAndLangUi(false);
    const errEl = $("#loginErr");
    if (errMsg) {
      errEl.textContent = errMsg;
      errEl.classList.remove("hidden");
    } else {
      errEl.classList.add("hidden");
    }
    $("#loginUser").focus();
  }

  async function enterApp(authData) {
    state.user = authData.user;
    state.csrfToken = authData.csrf_token;
    $("#loginView").classList.add("hidden");
    $("#appView").classList.remove("hidden");
    document.querySelectorAll(".admin-only").forEach((el) => {
      el.classList.toggle("hidden", state.user.role !== "admin");
    });
    syncThemeAndLangUi(false);
    if (state.user.must_change_password) {
      openChangePasswordModal(true);
      return;
    }
    await bootDashboard();
  }

  function openChangePasswordModal(forced) {
    $("#modalRoot").innerHTML = `
      <div class="modal-bg" id="pwOverlay">
        <div class="dialog">
          <h3>${ico("key", "ico ico-accent")}<span>${esc(forced ? t("pw_forced_title") : t("pw_title"))}</span></h3>
          <p class="muted mt-0">${esc(forced ? t("pw_forced_desc") : t("pw_desc"))}</p>
          <div id="pwErr" class="login-err hidden"></div>
          <form id="pwForm">
            <div class="field mb-16"><label>${esc(t("pw_cur"))}</label><input type="password" name="cur" required autocomplete="current-password"></div>
            <div class="field mb-16"><label>${esc(t("pw_new"))}</label><input type="password" name="nw" required minlength="8" autocomplete="new-password"></div>
            <div class="field mb-16"><label>${esc(t("pw_confirm"))}</label><input type="password" name="cf" required minlength="8" autocomplete="new-password"></div>
            <div class="flex-end">
              ${forced ? `<button type="button" class="btn" id="pwLogout">${esc(t("btn_logout"))}</button>` : `<button type="button" class="btn" id="pwCancel">${esc(t("cancel"))}</button>`}
              <button type="submit" class="btn primary">${esc(t("pw_save"))}</button>
            </div>
          </form>
        </div>
      </div>`;
    if ($("#pwCancel")) $("#pwCancel").addEventListener("click", () => { $("#modalRoot").innerHTML = ""; });
    if ($("#pwLogout")) $("#pwLogout").addEventListener("click", doLogout);
    $("#pwForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const f = e.target;
      const errEl = $("#pwErr");
      errEl.classList.add("hidden");
      if (f.nw.value !== f.cf.value) {
        errEl.textContent = t("pw_mismatch");
        errEl.classList.remove("hidden");
        return;
      }
      try {
        const res = await api("/api/auth/change-password", {
          method: "POST",
          body: JSON.stringify({ current_password: f.cur.value, new_password: f.nw.value }),
        });
        state.csrfToken = res.csrf_token;
        state.user.must_change_password = false;
        $("#modalRoot").innerHTML = "";
        toast(t("pw_changed_ok"), "ok");
        if (forced) await bootDashboard();
      } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove("hidden");
      }
    });
  }

  async function doLogout() {
    try { await api("/api/auth/logout", { method: "POST", body: JSON.stringify({}) }); } catch {}
    $("#modalRoot").innerHTML = "";
    showLogin();
  }

  // ------------------------------------------------------------------ navigation & init
  let navBound = false;
  function bindEventsOnce() {
    if (navBound) return;
    navBound = true;
    document.querySelectorAll(".sidebar-nav .nav-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        switchTab(btn.dataset.tab);
        closeMobileSidebar();
      });
    });
    $("#btnMenuToggle")?.addEventListener("click", () => {
      $("#sidebar").classList.toggle("open");
      $("#sidebarBackdrop").classList.toggle("hidden", !$("#sidebar").classList.contains("open"));
    });
    $("#sidebarBackdrop")?.addEventListener("click", closeMobileSidebar);

    $("#docSearch")?.addEventListener("input", (e) => {
      state.searchQuery = (e.target.value || "").trim().toLowerCase();
      renderTable();
    });
    $("#clientFilter").addEventListener("change", (e) => {
      state.clientFilter = e.target.value;
      refreshAll();
    });
    $("#btnApproveAll").addEventListener("click", approveAllValid);
    $("#btnDirectImportDash").addEventListener("click", directImportApproved);
    $("#btnDirectImportTab").addEventListener("click", directImportApproved);
    $("#btnBatch").addEventListener("click", () => switchTab("batches"));
    $("#btnSummary").addEventListener("click", sendSummaryNow);
    $("#btnCreateBatch").addEventListener("click", createBatch);
    $("#btnChangePw").addEventListener("click", () => openChangePasswordModal(false));
    $("#btnLogout").addEventListener("click", doLogout);
    $("#btnSaveSettings").addEventListener("click", () => saveConfigPage(false));
    $("#btnDownloadDiag").addEventListener("click", downloadDiagnostics);
    $("#btnRefreshSys").addEventListener("click", loadSystemPage);
    $("#createUserForm").addEventListener("submit", createUserSubmit);
    $("#btnNewRule").addEventListener("click", () => openRuleModal(null));
    $("#btnExportRules").addEventListener("click", exportRulesJson);
    $("#btnImportRules").addEventListener("click", openImportRulesModal);
    $("#btnRestoreDefaultRules").addEventListener("click", openRestoreDefaultsModal);
    $("#btnPreviewPrompt").addEventListener("click", togglePromptPreview);
    $("#btnClosePreview").addEventListener("click", () => {
      state.promptPreviewOpen = false;
      $("#promptPreviewPanel").classList.add("hidden");
    });
    $("#previewModeSelect").addEventListener("change", loadPromptPreview);
    $("#ruleScopeFilter").addEventListener("change", (e) => {
      state.ruleScopeFilter = e.target.value;
      renderRules();
    });
    initUploadDropzone();
    window.addEventListener("hashchange", checkHashOpen);
  }

  function switchTab(tab) {
    state.tab = tab;
    document.querySelectorAll(".sidebar-nav .nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    ["dash", "batches", "ai-rules", "config", "users", "system"].forEach((tKey) => {
      const sec = $(`#tab-${tKey}`);
      if (sec) sec.classList.toggle("hidden", tKey !== tab);
    });
    updatePageTitle();
    if (tab === "batches") renderBatches();
    if (tab === "ai-rules") loadRulesPage();
    if (tab === "config") loadConfigPage();
    if (tab === "users") loadUsersPage();
    if (tab === "system") loadSystemPage();
  }

  async function bootDashboard() {
    bindEventsOnce();
    await loadMeta();
    await refreshAll();
    checkHashOpen();
    if (state.pollTimer) clearInterval(state.pollTimer);
    state.pollTimer = setInterval(() => {
      if (state.user && !state.user.must_change_password) refreshAll();
    }, 3000);
  }

  function renderFormatChecks() {
    const fc = $("#formatChecks");
    if (!fc || !state.meta) return;
    const prevChecked = new Set([...fc.querySelectorAll("input[name='expfmt']:checked")].map((i) => i.value));
    const hasPrev = fc.dataset.init === "1";
    const def = state.meta.default_export_format || "hashavshevet";
    const entries = Object.entries(state.meta.export_formats || {});
    fc.innerHTML = entries.map(([k, name]) => {
      const chk = hasPrev ? prevChecked.has(k) : (k === def || entries.length <= 2);
      const lbl = I18N.exportFormatLabel(k, name);
      return `<label><input type="checkbox" name="expfmt" value="${esc(k)}" ${chk ? "checked" : ""}> ${esc(lbl)}</label>`;
    }).join("");
    fc.dataset.init = "1";
  }

  async function loadMeta() {
    state.meta = await api("/api/meta");
    applyMetaToDom();
    renderFormatChecks();
  }

  function applyMetaToDom() {
    const m = state.meta;
    if (!m) return;
    $("#officeName").textContent = m.office_name || "";
    $("#modelBadge").innerHTML = `${ico("shield-check", "ico ico-sm")}<span>${esc(t("local_badge_model", { model: m.model || "gemma3:4b" }))}</span>`;

    const sel = $("#clientFilter");
    const prev = state.clientFilter;
    sel.innerHTML = `<option value="">${esc(t("all_clients"))}</option>` +
      m.clients.map((c) => `<option value="${esc(c)}">${esc(I18N.clientLabel(c))}</option>`).join("");
    sel.value = prev;

    const upSel = $("#uploadClient");
    const upPrev = upSel.value || "__auto__";
    upSel.innerHTML = `<option value="__auto__">${esc(t("upload_auto_detect"))}</option>` +
      m.clients.map((c) => `<option value="${esc(c)}">${esc(I18N.clientLabel(c))}</option>`).join("");
    upSel.value = upPrev;

    $("#vendorList").innerHTML = (m.vendors || [])
      .filter((v) => v.name)
      .map((v) => `<option value="${esc(v.name)}">${esc(v.tax_id || "")}</option>`)
      .join("");

    const integ = m.integration || { provider: "file" };
    const hasConn = integ.provider && integ.provider !== "file";
    $("#btnDirectImportDash").classList.toggle("hidden", !hasConn);
    $("#directImportPanel").classList.toggle("hidden", !hasConn);
    if (hasConn) {
      $("#btnDirectImportDash").innerHTML = `${ico("send", "ico ico-sm")}<span>${esc(t("btn_direct_import_to", { name: integ.display_name }))}</span>`;
      $("#connNameLbl").textContent = integ.display_name;
    }
  }

  async function refreshAll() {
    try {
      const qs = state.clientFilter ? `?client=${encodeURIComponent(state.clientFilter)}` : "";
      const [meta, stats, docs, batches, runs] = await Promise.all([
        api("/api/meta"),
        api(`/api/stats${qs}`),
        api(`/api/documents${qs}`),
        api("/api/batches"),
        api("/api/integrations/runs"),
      ]);
      state.meta = meta;
      state.stats = stats;
      state.docs = docs;
      state.batches = batches;
      state.runs = runs;
      applyMetaToDom();

      renderKpis();
      renderChips();
      renderCatBars();
      if (!state.editingCell) renderTable();
      renderBatches();

      const nextSnap = new Map();
      for (const d of docs) nextSnap.set(d.id, d.status);
      state.prevSnap = nextSnap;
    } catch (err) {
      console.error("refresh failed", err);
    }
  }

  // ------------------------------------------------------------------ Upload Dropzone (Item 10)
  function initUploadDropzone() {
    const dz = $("#dropzone");
    const inp = $("#uploadInput");
    dz.addEventListener("click", () => inp.click());
    dz.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); inp.click(); } });
    dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("drag"); });
    dz.addEventListener("dragleave", () => dz.classList.remove("drag"));
    dz.addEventListener("drop", (e) => {
      e.preventDefault();
      dz.classList.remove("drag");
      if (e.dataTransfer?.files?.length) uploadFiles(e.dataTransfer.files);
    });
    inp.addEventListener("change", () => {
      if (inp.files?.length) uploadFiles(inp.files);
      inp.value = "";
    });
  }

  function uploadFiles(fileList) {
    const files = [...fileList];
    const client = $("#uploadClient").value || "__auto__";
    const list = $("#uploadList");
    for (const file of files) {
      const item = document.createElement("div");
      item.className = "up-item";
      item.innerHTML = `<span>${esc(file.name)}</span><div class="up-bar"><div class="up-fill"></div></div><span class="up-st">0%</span>`;
      list.prepend(item);
      const fill = $(".up-fill", item);
      const st = $(".up-st", item);

      const fd = new FormData();
      fd.append("client", client);
      fd.append("files", file);

      const xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/upload", true);
      xhr.withCredentials = true;
      if (state.csrfToken) xhr.setRequestHeader("X-CSRF-Token", state.csrfToken);
      xhr.upload.onprogress = (ev) => {
        if (ev.lengthComputable) {
          const pct = Math.round((ev.loaded / ev.total) * 100);
          fill.style.width = pct + "%";
          st.textContent = pct + "%";
        }
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          fill.style.width = "100%";
          st.innerHTML = `${ico("check", "ico ico-sm ico-green")} ${esc(t("upload_done_short"))}`;
          toast(t("upload_ok_toast", { name: file.name }), "ok");
          refreshAll();
          setTimeout(() => item.remove(), 5000);
        } else {
          let msg = t("upload_err_prefix", { status: xhr.status });
          try { msg = JSON.parse(xhr.responseText).detail || msg; } catch {}
          st.innerHTML = ico("x-circle", "ico ico-sm ico-red");
          toast(`${file.name}: ${msg}`, "err");
        }
      };
      xhr.onerror = () => { st.innerHTML = ico("x-circle", "ico ico-sm ico-red"); toast(t("upload_net_err", { name: file.name }), "err"); };
      xhr.send(fd);
    }
  }

  // ------------------------------------------------------------------ rendering dashboard
  function renderKpis() {
    const s = state.stats;
    if (!s) return;
    const reviewTotal = (s.needs_review || 0) + (s.failed || 0);
    const doneTotal = (s.approved || 0) + (s.exported || 0);
    const totalDocs = Math.max(1, s.total_docs || 0);
    const readyOrDonePct = Math.round(((s.ready || 0) + doneTotal) / totalDocs * 100);

    const miniBarsSvg = `<svg class="kpi-spark" viewBox="0 0 120 26" preserveAspectRatio="none">
      <rect x="4" y="14" width="10" height="12" rx="3" fill="#38bdf8" opacity="0.55"/>
      <rect x="20" y="9" width="10" height="17" rx="3" fill="#38bdf8" opacity="0.7"/>
      <rect x="36" y="4" width="10" height="22" rx="3" fill="#38bdf8"/>
      <rect x="52" y="11" width="10" height="15" rx="3" fill="#38bdf8" opacity="0.65"/>
      <rect x="68" y="6" width="10" height="20" rx="3" fill="#38bdf8" opacity="0.85"/>
      <rect x="84" y="13" width="10" height="13" rx="3" fill="#38bdf8" opacity="0.6"/>
      <rect x="100" y="2" width="10" height="24" rx="3" fill="#38bdf8"/>
    </svg>`;

    const sparkSvg = `<svg class="kpi-spark" viewBox="0 0 120 26" preserveAspectRatio="none">
      <path d="M2 22 C 20 18, 32 10, 48 14 C 64 18, 76 6, 94 9 C 106 11, 114 4, 118 3" fill="none" stroke="#34d399" stroke-width="2.2" stroke-linecap="round"/>
    </svg>`;

    const cards = [
      {
        label: t("kpi_total_docs"),
        value: s.total_docs,
        sub: s.avg_seconds ? t("kpi_avg_sec", { sec: s.avg_seconds }) : t("kpi_waiting"),
        badge: "AI",
      },
      {
        label: t("kpi_total_exp"),
        value: fmtMoney(s.total_amount),
        sub: t("kpi_clients_n", { n: Object.keys(s.by_client || {}).length }),
        badge: "₪",
      },
      {
        label: t("kpi_input_vat"),
        value: fmtMoney(s.input_vat),
        sub: t("kpi_vat_sub"),
        vis: miniBarsSvg,
      },
      {
        label: t("kpi_review"),
        value: reviewTotal,
        sub: s.money_at_risk > 0 ? t("kpi_risk", { amt: fmtMoney(s.money_at_risk) }) : t("kpi_no_risk"),
        cls: reviewTotal > 0 ? "red" : "green",
        badge: reviewTotal > 0 ? "!" : "OK",
      },
      {
        label: t("kpi_hours"),
        value: t("kpi_hours_val", { h: s.hours_saved.toFixed(1) }),
        sub: t("kpi_hours_sub", { min: s.minutes_per_invoice }),
        cls: "amber",
        vis: sparkSvg,
      },
      {
        label: t("kpi_done"),
        value: doneTotal,
        sub: t("kpi_done_sub", { ready: s.ready || 0 }),
        cls: "green",
        pct: readyOrDonePct,
      },
    ];

    $("#kpis").innerHTML = cards.map((c) => `
      <div class="kpi ${c.cls || ""}">
        <div class="kpi-top">
          <div class="label">${esc(c.label)}</div>
          ${c.badge ? `<span class="badge">${esc(c.badge)}</span>` : ""}
        </div>
        <div class="value">${esc(c.value)}</div>
        <div class="sub">${esc(c.sub)}</div>
        ${c.vis ? `<div class="kpi-vis">${c.vis}</div>` : ""}
        ${typeof c.pct === "number" ? `<div class="kpi-vis"><div class="kpi-track"><div class="kpi-fill" data-kpi-pct="${c.pct}"></div></div></div>` : ""}
      </div>`).join("");

    $("#kpis").querySelectorAll("[data-kpi-pct]").forEach((el) => {
      el.style.width = `${Math.max(4, Number(el.dataset.kpiPct) || 0)}%`;
    });
  }

  function renderChips() {
    const s = state.stats || {};
    const counts = {
      all: s.total_docs || 0, needs_review: s.needs_review || 0, ready: s.ready || 0,
      approved: s.approved || 0, exported: s.exported || 0, failed: s.failed || 0, rejected: s.rejected || 0,
    };
    $("#statusChips").innerHTML = FILTER_CHIPS.map(([key, tKey, dotCls]) => `
      <button type="button" class="chip ${state.statusFilter === key ? "active" : ""}" data-status="${key}">
        ${dotCls ? `<span class="chip-dot ${dotCls}"></span>` : ""}${esc(t(tKey))}<span class="n">${counts[key] ?? 0}</span>
      </button>`).join("");
    $("#statusChips").querySelectorAll(".chip").forEach((b) => {
      b.addEventListener("click", () => {
        state.statusFilter = b.dataset.status;
        renderChips();
        renderTable();
      });
    });

    $("#btnApproveAll").disabled = (s.ready || 0) === 0;
    $("#btnApproveAll").innerHTML = `${ico("check-circle", "ico ico-sm")}<span>${esc(t("btn_approve_all", { n: s.ready || 0 }))}</span>`;
    $("#btnBatch").innerHTML = `${ico("package", "ico ico-sm")}<span>${esc(t("btn_create_batch", { n: s.approved || 0 }))}</span>`;
    $("#btnDirectImportDash").disabled = (s.approved || 0) === 0;
    $("#btnDirectImportTab").disabled = (s.approved || 0) === 0;
    if (state.meta?.integration?.provider && state.meta.integration.provider !== "file") {
      $("#btnDirectImportDash").innerHTML = `${ico("send", "ico ico-sm")}<span>${esc(t("btn_direct_import_to", { name: state.meta.integration.display_name }))}</span>`;
    }
  }

  function renderCatBars() {
    const entries = Object.entries((state.stats && state.stats.by_category) || {}).sort((a, b) => b[1] - a[1]);
    const container = $("#catBars");
    const donut = $("#catDonut");
    if (!entries.length) {
      donut.innerHTML = "";
      donut.classList.add("hidden");
      container.innerHTML = `<div class="muted fs-13">${esc(t("cat_empty"))}</div>`;
      return;
    }

    donut.classList.remove("hidden");
    const sumAll = entries.reduce((acc, [, v]) => acc + v, 0) || 1;
    const max = entries[0][1] || 1;
    const radius = 44;
    const circ = 2 * Math.PI * radius;
    let offset = 0;

    const circles = entries.slice(0, 6).map(([, val], idx) => {
      const seg = (val / sumAll) * circ;
      const color = CAT_COLORS[idx % CAT_COLORS.length];
      const cHtml = `<circle cx="62" cy="62" r="${radius}" fill="none" stroke="${color}" stroke-width="14" stroke-dasharray="${seg.toFixed(2)} ${(circ - seg).toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}"/>`;
      offset += seg;
      return cHtml;
    }).join("");

    donut.innerHTML = `
      <svg viewBox="0 0 124 124" aria-hidden="true">
        <circle cx="62" cy="62" r="${radius}" fill="none" stroke="rgba(139,146,169,0.16)" stroke-width="14"/>
        ${circles}
      </svg>
      <div class="cat-donut-center">
        <span>${esc(t("cat_total_lbl"))}</span>
        <b>${esc(fmtMoney(sumAll))}</b>
      </div>`;

    container.innerHTML = entries.slice(0, 6).map(([name, val], idx) => {
      const pct = Math.max(4, Math.round(val / max * 100));
      const color = CAT_COLORS[idx % CAT_COLORS.length];
      const disp = I18N.categoryLabel(name, name);
      return `<div class="bar">
        <div class="t"><span><i class="dot" data-color="${color}"></i>${esc(disp)}</span><b>${fmtMoney(val)}</b></div>
        <div class="track"><div class="fill" data-pct="${pct}" data-color="${color}"></div></div>
      </div>`;
    }).join("");

    container.querySelectorAll(".dot").forEach((el) => { el.style.backgroundColor = el.dataset.color; });
    container.querySelectorAll(".fill").forEach((el) => {
      el.style.width = el.dataset.pct + "%";
      el.style.backgroundColor = el.dataset.color;
    });
  }

  function renderTable() {
    const q = state.searchQuery;
    const docs = state.docs.filter((d) => {
      if (state.statusFilter !== "all" && d.status !== state.statusFilter) return false;
      if (q) {
        const f = d.fields || {};
        const hay = [
          d.id, d.client, d.matched_customer_name, d.original_filename,
          f.vendor_name, f.vendor_tax_id, f.customer_name, f.invoice_number, f.description,
        ].map((x) => String(x || "").toLowerCase()).join(" ");
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    $("#emptyState").classList.toggle("hidden", docs.length > 0);
    $("#emptyStateText").textContent = state.docs.length > 0 ? t("empty_filtered") : t("empty_docs");
    const tbody = $("#docRows");

    tbody.innerHTML = docs.map((d) => {
      const f = d.fields || {};
      const ai = d.ai_fields || {};
      const edited = new Set(d.edited_fields || []);
      const auto = new Set(d.auto_fields || []);
      const errFields = new Set((d.issues || []).filter((i) => i.severity === "error" && i.field).map((i) => i.field));
      const editable = d.status === "ready" || d.status === "needs_review";
      const isNew = state.prevSnap.size > 0 && (state.prevSnap.get(d.id) !== d.status);

      const cell = (field, display, extraCls = "") => {
        const cls = [extraCls];
        if (editable) cls.push("editable");
        if (edited.has(field)) cls.push("edited");
        else if (auto.has(field)) cls.push("auto");
        if (errFields.has(field)) cls.push("bad");
        const title = edited.has(field) ? t("tip_edited", { val: ai[field] ?? t("empty_val") }) :
                      auto.has(field) ? t("tip_auto") :
                      editable ? t("tip_dblclick") : "";
        return `<td class="${cls.join(" ")}" data-id="${d.id}" data-field="${field}" title="${esc(title)}">${display}</td>`;
      };

      const sm = STATUS_META[d.status] || { key: d.status, cls: "" };
      const smLabel = sm.key ? t(sm.key) : d.status;
      const statusHtml = `<span class="status ${sm.cls}">${sm.spin ? '<span class="spinner"></span>' : ""}${esc(smLabel)}</span>` +
        (d.external_doc_id ? `<br><span class="ext-tag">${ico("check", "ico ico-xs")}${esc(d.external_doc_id)}</span>` : "");

      const issues = d.issues || [];
      let issuesHtml = "";
      if (issues.length) {
        issuesHtml = issues.slice(0, 2).map((i) => {
          const msg = I18N.translateIssue(i, f);
          return `<span class="issue-pill ${i.severity === "warning" ? "warn" : ""}" title="${esc(msg)}">${esc(msg)}</span>`;
        }).join("");
        if (issues.length > 2) {
          issuesHtml += `<button type="button" class="more-issues" data-open="${d.id}">${esc(t("more_issues", { n: issues.length - 2 }))}</button>`;
        }
      } else if (d.error) {
        issuesHtml = `<span class="issue-pill">${esc(d.error)}</span>`;
      } else if (d.reject_reason) {
        issuesHtml = `<span class="issue-pill warn">${esc(t("reject_reason_prefix", { reason: d.reject_reason }))}</span>`;
      }

      const clientCell = `${esc(I18N.clientLabel(d.client))}` +
        (d.matched_customer_name ? `<br><span class="cust-tag" title="${esc(t("match_title", { method: d.customer_match_method || "", pct: Math.round((d.customer_match_confidence || 0) * 100) }))}">${ico("link", "ico ico-xs")}${esc(d.matched_customer_name)}</span>` : "");

      const actionBtn = editable
        ? `<button type="button" class="btn small primary" data-open="${d.id}">${esc(t("btn_review_approve"))}</button>`
        : `<button type="button" class="btn small" data-open="${d.id}">${esc(t("btn_view"))}</button>`;

      return `<tr class="${isNew ? "new" : ""}" data-doc="${d.id}">
        <td>${d.id}</td>
        <td>${clientCell}</td>
        ${cell("vendor_name", `${esc(f.vendor_name || "—")}<br><span class="file">${esc(d.original_filename)}</span>`)}
        ${cell("invoice_date", esc(f.invoice_date || "—"), "num")}
        ${cell("invoice_number", esc(f.invoice_number || "—"), "num")}
        <td>${esc(docTypeName(f.doc_type))}</td>
        ${cell("amount_before_vat", fmtNum(f.amount_before_vat), "num")}
        ${cell("vat_amount", fmtNum(f.vat_amount), "num")}
        ${cell("total", `<b>${fmtNum(f.total)}</b>`, "num")}
        ${cell("expense_category", esc(f.expense_category ? catName(f.expense_category) : "—"))}
        <td>${statusHtml}</td>
        <td class="issues-cell">${issuesHtml}</td>
        <td>${actionBtn}</td>
      </tr>`;
    }).join("");

    tbody.querySelectorAll("[data-open]").forEach((b) => {
      b.addEventListener("click", () => openModal(Number(b.dataset.open)));
    });
    tbody.querySelectorAll("td.editable").forEach((td) => {
      td.addEventListener("dblclick", () => startInlineEdit(td));
    });
  }

  // ------------------------------------------------------------------ inline table edit
  function startInlineEdit(td) {
    const docId = Number(td.dataset.id);
    const field = td.dataset.field;
    const doc = state.docs.find((d) => d.id === docId);
    if (!doc || state.editingCell) return;
    state.editingCell = { docId, field };

    const curVal = (doc.fields || {})[field] ?? "";
    let input;
    if (field === "expense_category") {
      input = document.createElement("select");
      input.innerHTML = Object.entries(state.meta.categories).map(([k, v]) =>
        `<option value="${esc(k)}" ${k === curVal ? "selected" : ""}>${esc(v.account)} — ${esc(I18N.categoryLabel(k, v.name))}</option>`).join("");
    } else {
      input = document.createElement("input");
      input.type = field === "invoice_date" ? "date" :
                   ["amount_before_vat", "vat_amount", "total"].includes(field) ? "number" : "text";
      if (input.type === "number") input.step = "0.01";
      if (field === "vendor_name") input.setAttribute("list", "vendorList");
      input.value = curVal;
    }

    td.innerHTML = "";
    td.appendChild(input);
    input.focus();
    if (input.select) input.select();

    let done = false;
    const finish = async (save) => {
      if (done) return;
      done = true;
      state.editingCell = null;
      if (!save) { renderTable(); return; }
      const val = input.value;
      if (String(val) === String(curVal ?? "")) { renderTable(); return; }
      try {
        await api(`/api/documents/${docId}`, { method: "PATCH", body: JSON.stringify({ fields: { [field]: val } }) });
        toast(t("inline_saved"), "ok");
        await refreshAll();
      } catch (err) {
        toast(err.message, "err");
        renderTable();
      }
    };

    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); finish(true); }
      if (e.key === "Escape") { e.preventDefault(); finish(false); }
    });
    input.addEventListener("blur", () => finish(true));
    if (input.tagName === "SELECT") input.addEventListener("change", () => finish(true));
  }

  // ------------------------------------------------------------------ review modal
  async function openModal(docId) {
    state.modalDocId = docId;
    const [doc, audit] = await Promise.all([
      api(`/api/documents/${docId}`),
      api(`/api/documents/${docId}/audit`),
    ]);
    renderModal(doc, audit);
  }

  function closeModal() {
    state.modalDocId = null;
    $("#modalRoot").innerHTML = "";
    if (location.hash.startsWith("#doc/")) {
      history.replaceState(null, "", location.pathname);
    }
  }

  function renderModal(doc, audit) {
    const f = doc.fields || {};
    const ai = doc.ai_fields || {};
    const edited = new Set(doc.edited_fields || []);
    const auto = new Set(doc.auto_fields || []);
    const editable = doc.status === "ready" || doc.status === "needs_review";
    const sm = STATUS_META[doc.status] || { key: doc.status, cls: "" };
    const isImg = /\.(jpg|jpeg|png|webp|bmp|tif|tiff)$/i.test(doc.stored_filename || doc.original_filename || "");

    const clientOpts = [...new Set([...(state.meta?.clients || []), doc.client])].map((c) =>
      `<option value="${esc(c)}" ${c === doc.client ? "selected" : ""}>${esc(I18N.clientLabel(c))}</option>`).join("");
    const docTypeOpts = Object.entries(state.meta?.document_types || {}).map(([k, v]) =>
      `<option value="${esc(k)}" ${k === f.doc_type ? "selected" : ""}>${esc(I18N.docTypeLabel(k, v))}</option>`).join("");
    const catOpts = Object.entries(state.meta?.categories || {}).map(([k, v]) =>
      `<option value="${esc(k)}" ${k === f.expense_category ? "selected" : ""}>${esc(v.account)} — ${esc(I18N.categoryLabel(k, v.name))}</option>`).join("");

    const fld = (key, labelKey, html, full = false) => {
      const cls = ["field"];
      if (full) cls.push("full");
      if (edited.has(key)) cls.push("edited");
      else if (auto.has(key)) cls.push("auto");
      const title = edited.has(key) ? t("tip_edited", { val: ai[key] ?? t("empty_val") }) : "";
      return `<div class="${cls.join(" ")}" data-ffield="${key}" title="${esc(title)}"><label>${esc(t(labelKey))}</label>${html}</div>`;
    };

    const dis = editable ? "" : "disabled";
    const viewerHtml = isImg
      ? `<img src="/api/documents/${doc.id}/file" alt="${esc(doc.original_filename)}">`
      : `<iframe src="/api/documents/${doc.id}/file"></iframe>`;

    const auditHtml = (audit || []).map((a) => {
      let extra = "";
      if (a.action === "edited" && a.details) {
        extra = Object.entries(a.details).map(([k, ch]) =>
          `${fieldLabel(k)}: "${ch.from ?? t("empty_val")}" → "${ch.to ?? t("empty_val")}"`).join(" · ");
      } else if (a.action === "learned" && a.details) {
        extra = `${a.details.vendor || ""} → ${catName(a.details.category)}`;
      } else if (a.action === "exported" && a.details) {
        extra = a.details.batch || a.details.external_doc_id || "";
      } else if (a.action === "rejected" && a.details?.reason) {
        extra = a.details.reason;
      } else if (a.action === "failed" && a.details?.error) {
        extra = a.details.error;
      }
      return `<li><span class="who">${esc(auditLabel(a.action))}</span> · ${esc(a.actor)}
        <span class="when">(${esc(fmtTs(a.ts))})</span>${extra ? `<div class="chg">${esc(extra)}</div>` : ""}</li>`;
    }).join("");

    let footerBtns = "";
    const nextArrow = I18N.getLang() === "en" ? ico("arrow-right", "ico ico-sm") : ico("arrow-left", "ico ico-sm");
    if (editable) {
      footerBtns = `
        <button type="button" class="btn green" id="mApprove">${ico("check-circle", "ico ico-sm")}<span>${esc(t("m_save_approve"))}</span></button>
        <button type="button" class="btn primary" id="mSaveNext"><span>${esc(t("m_save_next"))}</span>${nextArrow}</button>
        <button type="button" class="btn" id="mSave">${ico("save", "ico ico-sm")}<span>${esc(t("m_save"))}</span></button>
        <button type="button" class="btn" id="mRevert">${ico("rotate-ccw", "ico ico-sm")}<span>${esc(t("m_revert"))}</span></button>
        <button type="button" class="btn red" id="mReject">${ico("x-circle", "ico ico-sm")}<span>${esc(t("m_reject"))}</span></button>`;
    } else if (doc.status === "approved" || doc.status === "rejected") {
      footerBtns = `<button type="button" class="btn" id="mReopen">${ico("unlock", "ico ico-sm")}<span>${esc(t("m_reopen"))}</span></button>`;
    } else if (doc.status === "exported") {
      const lockMsg = doc.external_doc_id
        ? t("m_locked_ext", { id: doc.external_doc_id })
        : t("m_locked_batch", { batch: doc.batch_id });
      footerBtns = `<span class="muted flex-gap">${ico("lock", "ico ico-sm ico-accent")}<span>${esc(lockMsg)}</span></span>`;
    } else if (doc.status === "failed") {
      footerBtns = `<button type="button" class="btn red" id="mReject">${ico("x-circle", "ico ico-sm")}<span>${esc(t("m_move_rejected"))}</span></button>`;
    }

    $("#modalRoot").innerHTML = `
      <div class="modal-bg" id="modalBg">
        <div class="modal">
          <div class="modal-h">
            <h3>${esc(t("modal_doc_title", { id: doc.id, name: doc.original_filename }))}</h3>
            <span class="status ${sm.cls}" id="mStatus">${esc(sm.key ? t(sm.key) : doc.status)}</span>
            <button type="button" class="x" id="mClose" title="${esc(t("close"))}">&times;</button>
          </div>
          <div class="modal-b">
            <div class="review-form">
              <div id="mIssues"></div>
              <form id="mForm" class="fields">
                ${fld("client", "fld_client", `<select name="client" ${dis}>${clientOpts}</select>`)}
                ${fld("doc_type", "fld_doc_type", `<select name="doc_type" ${dis}>${docTypeOpts}</select>`)}
                ${fld("vendor_name", "fld_vendor_name", `<input name="vendor_name" list="vendorList" value="${esc(f.vendor_name ?? "")}" ${dis}>`, true)}
                ${fld("vendor_tax_id", "fld_vendor_tax_id", `<input name="vendor_tax_id" class="ltr" value="${esc(f.vendor_tax_id ?? "")}" ${dis}>`)}
                ${fld("customer_name", "fld_customer_name", `<input name="customer_name" value="${esc(f.customer_name ?? "")}" ${dis}>`)}
                ${fld("customer_tax_id", "fld_customer_tax_id", `<input name="customer_tax_id" class="ltr" value="${esc(f.customer_tax_id ?? "")}" ${dis}>`)}
                ${fld("invoice_number", "fld_invoice_number", `<input name="invoice_number" class="ltr" value="${esc(f.invoice_number ?? "")}" ${dis}>`)}
                ${fld("invoice_date", "fld_invoice_date", `<input type="date" name="invoice_date" class="ltr" value="${esc(f.invoice_date ?? "")}" ${dis}>`)}
                ${fld("allocation_number", "fld_allocation_number", `<input name="allocation_number" class="ltr" value="${esc(f.allocation_number ?? "")}" placeholder="${esc(t("fld_allocation_ph"))}" ${dis}>`)}
                ${fld("expense_category", "fld_expense_category", `<select name="expense_category" ${dis}>${catOpts}</select>`)}
                ${fld("amount_before_vat", "fld_net", `<input type="number" step="0.01" name="amount_before_vat" class="ltr" value="${esc(f.amount_before_vat ?? "")}" ${dis}>`)}
                ${fld("vat_amount", "fld_vat", `<input type="number" step="0.01" name="vat_amount" class="ltr" value="${esc(f.vat_amount ?? "")}" ${dis}>`)}
                ${fld("total", "fld_total", `<input type="number" step="0.01" name="total" class="ltr" value="${esc(f.total ?? "")}" ${dis}>`)}
                ${editable ? `<div class="calc-hint"><span>${esc(t("calc_hint"))}</span>
                  <button type="button" class="btn small" id="mRecalc">${ico("calculator", "ico ico-sm")}<span>${esc(t("btn_recalc"))}</span></button></div>` : ""}
                ${fld("description", "fld_description", `<input name="description" value="${esc(f.description ?? "")}" ${dis}>`, true)}
              </form>
              <div class="meta-line">
                ${esc(t("meta_mode"))} <b>${esc(doc.mode === "vision" ? t("meta_mode_vision") : (doc.mode === "ocr" ? t("meta_mode_ocr") : t("meta_mode_text")))}</b>
                ${doc.processing_seconds ? ` · ${esc(t("meta_proc_sec"))} <b>${doc.processing_seconds} ${esc(t("meta_sec_unit"))}</b>` : ""}
                ${doc.matched_customer_name ? `<br>${esc(t("meta_matched_cust"))} <b>${esc(doc.matched_customer_name)}</b> (${esc(doc.customer_match_method)}, ${Math.round((doc.customer_match_confidence || 0) * 100)}%)` : ""}
                ${doc.stored_filename ? `<br>${esc(t("meta_filed"))} <code>${esc(doc.stored_filename)}</code>` : ""}
              </div>
              <div class="section-t">${esc(t("audit_title"))}</div>
              <ul class="timeline">${auditHtml || `<li>${esc(t("audit_empty"))}</li>`}</ul>
            </div>
            <div class="viewer">${viewerHtml}</div>
          </div>
          <div class="modal-f">
            ${footerBtns}
            <div class="ms-auto"><button type="button" class="btn" id="mClose2">${esc(t("close"))}</button></div>
          </div>
        </div>
      </div>`;

    updateModalIssues(doc.issues || [], doc.status, doc.error, f);
    $("#mForm").addEventListener("submit", (e) => e.preventDefault());
    $("#mClose").addEventListener("click", closeModal);
    $("#mClose2").addEventListener("click", closeModal);
    $("#modalBg").addEventListener("click", (e) => { if (e.target.id === "modalBg") closeModal(); });

    if (editable) {
      const form = $("#mForm");
      form.elements.total.addEventListener("input", () => {
        const val = parseFloat(form.elements.total.value);
        if (!Number.isNaN(val)) {
          if (isDeductible(form.elements.doc_type.value)) {
            const r = vatRateFor(form.elements.invoice_date.value);
            const net = Math.round((val / (1 + r)) * 100) / 100;
            form.elements.amount_before_vat.value = net.toFixed(2);
            form.elements.vat_amount.value = (val - net).toFixed(2);
          } else {
            form.elements.amount_before_vat.value = val.toFixed(2);
            form.elements.vat_amount.value = "0.00";
          }
        }
        scheduleLiveValidate(doc.id);
      });

      form.elements.amount_before_vat.addEventListener("input", () => {
        const net = parseFloat(form.elements.amount_before_vat.value);
        if (!Number.isNaN(net)) {
          if (isDeductible(form.elements.doc_type.value)) {
            const r = vatRateFor(form.elements.invoice_date.value);
            const vat = Math.round(net * r * 100) / 100;
            form.elements.vat_amount.value = vat.toFixed(2);
            form.elements.total.value = (net + vat).toFixed(2);
          } else {
            form.elements.vat_amount.value = "0.00";
            form.elements.total.value = net.toFixed(2);
          }
        }
        scheduleLiveValidate(doc.id);
      });

      $("#mRecalc").addEventListener("click", () => {
        const net = parseFloat(form.elements.amount_before_vat.value);
        const tot = parseFloat(form.elements.total.value);
        if (!Number.isNaN(net)) form.elements.amount_before_vat.dispatchEvent(new Event("input"));
        else if (!Number.isNaN(tot)) form.elements.total.dispatchEvent(new Event("input"));
      });

      form.querySelectorAll("input, select").forEach((el) => {
        if (el.name !== "total" && el.name !== "amount_before_vat") {
          el.addEventListener("input", () => scheduleLiveValidate(doc.id));
          el.addEventListener("change", () => scheduleLiveValidate(doc.id));
        }
      });

      $("#mSave").addEventListener("click", async () => {
        const { client, fields } = readForm();
        const saved = await api(`/api/documents/${doc.id}`, { method: "PATCH", body: JSON.stringify({ client, fields }) });
        toast(t("m_saved_toast"), "ok");
        await refreshAll();
        openModal(saved.id);
      });

      $("#mApprove").addEventListener("click", () => doApprove(doc.id, false));
      $("#mSaveNext").addEventListener("click", () => doApprove(doc.id, true));
      $("#mRevert").addEventListener("click", async () => {
        await api(`/api/documents/${doc.id}/revert`, { method: "POST", body: JSON.stringify({}) });
        toast(t("m_reverted_toast"));
        await refreshAll();
        openModal(doc.id);
      });
    }

    if ($("#mReject")) $("#mReject").addEventListener("click", () => openRejectDialog(doc.id));
    if ($("#mReopen")) {
      $("#mReopen").addEventListener("click", async () => {
        await api(`/api/documents/${doc.id}/reopen`, { method: "POST", body: JSON.stringify({}) });
        toast(t("m_reopened_toast"), "ok");
        await refreshAll();
        openModal(doc.id);
      });
    }
  }

  function readForm() {
    const form = $("#mForm");
    const fields = {};
    for (const el of form.elements) {
      if (!el.name || el.name === "client") continue;
      fields[el.name] = el.value;
    }
    return { client: form.elements.client.value, fields };
  }

  function scheduleLiveValidate(docId) {
    clearTimeout(state.validateTimer);
    state.validateTimer = setTimeout(async () => {
      const { fields } = readForm();
      try {
        const res = await api("/api/validate", { method: "POST", body: JSON.stringify({ doc_id: docId, fields }) });
        updateModalIssues(res.issues, res.status, "", fields);
      } catch {}
    }, 220);
  }

  function updateModalIssues(issues, status, errorText = "", fields = {}) {
    const errs = (issues || []).filter((i) => i.severity === "error");
    const warns = (issues || []).filter((i) => i.severity === "warning");
    const box = $("#mIssues");
    if (errs.length || warns.length) {
      const items = [...errs, ...warns].map((i) => `<li class="${i.severity}">${esc(I18N.translateIssue(i, fields))}</li>`).join("");
      box.innerHTML = `<div class="issue-box ${errs.length ? "err" : "ok"}">
        <b>${ico("alert-triangle", "ico ico-sm")}<span>${esc(errs.length ? t("issues_found", { n: errs.length }) : t("issues_warnings_only"))}</span></b>
        <ul>${items}</ul></div>`;
    } else if (errorText) {
      box.innerHTML = `<div class="issue-box err"><b>${ico("x-circle", "ico ico-sm")}<span>${esc(t("issues_read_err"))}</span></b><ul><li>${esc(errorText)}</li></ul></div>`;
    } else {
      box.innerHTML = `<div class="issue-box ok">${ico("check-circle", "ico ico-sm ico-green")}<span>${esc(t("issues_all_ok"))}</span></div>`;
    }

    const errF = new Set(errs.map((i) => i.field).filter(Boolean));
    const warnF = new Set(warns.map((i) => i.field).filter(Boolean));
    document.querySelectorAll("[data-ffield]").forEach((div) => {
      const k = div.dataset.ffield;
      div.classList.toggle("bad", errF.has(k));
      div.classList.toggle("warnf", !errF.has(k) && warnF.has(k));
    });

    const badge = $("#mStatus");
    if (badge && status && STATUS_META[status]) {
      badge.className = `status ${STATUS_META[status].cls}`;
      badge.textContent = t(STATUS_META[status].key);
    }
  }

  async function doApprove(docId, goNext) {
    const { client, fields } = readForm();
    try {
      await api(`/api/documents/${docId}/approve`, { method: "POST", body: JSON.stringify({ client, fields, force: false }) });
    } catch (err) {
      if (err.status === 409 && err.data && err.data.issues) {
        const msgs = err.data.issues.map((i) => `• ${I18N.translateIssue(i, fields)}`).join("\n");
        if (!confirm(t("confirm_force_approve", { msgs }))) return;
        await api(`/api/documents/${docId}/approve`, { method: "POST", body: JSON.stringify({ client, fields, force: true }) });
      } else {
        toast(err.message, "err");
        return;
      }
    }
    toast(t("m_approved_toast", { id: docId }), "ok");
    await refreshAll();
    if (goNext) {
      const next = state.docs.find((d) => d.id !== docId && d.status === "needs_review") ||
                   state.docs.find((d) => d.id !== docId && d.status === "ready");
      if (next) return openModal(next.id);
      toast(t("m_no_more_docs"), "ok");
    }
    closeModal();
  }

  function openRejectDialog(docId) {
    const wrap = document.createElement("div");
    wrap.className = "modal-bg";
    wrap.id = "rejectOverlay";
    wrap.innerHTML = `
      <div class="dialog">
        <h3>${ico("x-circle", "ico ico-red")}<span>${esc(t("reject_title", { id: docId }))}</span></h3>
        <p class="muted mt-0">${esc(t("reject_desc"))}</p>
        <textarea id="rejectReason" placeholder="${esc(t("reject_ph"))}"></textarea>
        <div class="flex-end">
          <button type="button" class="btn" id="rCancel">${esc(t("cancel"))}</button>
          <button type="button" class="btn red" id="rConfirm">${ico("x-circle", "ico ico-sm")}<span>${esc(t("reject_confirm"))}</span></button>
        </div>
      </div>`;
    $("#modalRoot").appendChild(wrap);
    $("#rejectReason").focus();
    $("#rCancel").addEventListener("click", () => wrap.remove());
    $("#rConfirm").addEventListener("click", async () => {
      const reason = $("#rejectReason").value.trim();
      await api(`/api/documents/${docId}/reject`, { method: "POST", body: JSON.stringify({ reason }) });
      wrap.remove();
      toast(t("reject_toast", { id: docId }));
      await refreshAll();
      closeModal();
    });
  }

  // ------------------------------------------------------------------ bulk, batches & direct import
  async function approveAllValid() {
    try {
      const res = await api("/api/approve-all-valid", { method: "POST", body: JSON.stringify({ client: state.clientFilter || null }) });
      toast(t("approve_all_toast", { n: res.approved }) +
            (res.remaining_review ? t("approve_all_rem", { n: res.remaining_review }) : ""), "ok");
      await refreshAll();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function directImportApproved() {
    try {
      const res = await api("/api/integrations/import", {
        method: "POST",
        body: JSON.stringify({ client: state.clientFilter || null }),
      });
      toast(t("direct_import_toast", { imp: res.imported, tot: res.total, name: res.display_name }), res.imported > 0 ? "ok" : "err");
      await refreshAll();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function sendSummaryNow() {
    $("#btnSummary").disabled = true;
    try {
      const res = await api("/api/summary/send", { method: "POST", body: JSON.stringify({}) });
      toast(t("summary_sent_toast", { subj: res.subject }), "ok");
    } catch (err) {
      toast(err.message, "err");
    } finally {
      $("#btnSummary").disabled = false;
    }
  }

  function renderBatches() {
    const approvedReady = state.docs.filter((d) => d.status === "approved").length;
    $("#approvedCount").textContent = t("batches_approved_wait", { n: approvedReady });
    $("#btnCreateBatch").disabled = approvedReady === 0;

    const tbody = $("#batchRows");
    if (!state.batches.length) {
      tbody.innerHTML = `<tr><td colspan="9" class="center-pad">${esc(t("batches_empty"))}</td></tr>`;
    } else {
      tbody.innerHTML = state.batches.map((b) => {
        const links = (b.files || []).map((name) =>
          `<a class="dl" href="/api/batches/${encodeURIComponent(b.id)}/files/${encodeURIComponent(name)}">${ico("download", "ico ico-xs")}<span>${esc(name)}</span></a>`).join("");
        const st = b.status === "reversed"
          ? `<span class="status s-rejected">${esc(t("batch_st_reversed"))}</span>`
          : `<span class="status s-approved">${esc(t("batch_st_exported"))}</span>`;
        const rev = b.status === "exported"
          ? `<button type="button" class="btn small red" data-rev="${esc(b.id)}">${ico("rotate-ccw", "ico ico-xs")}<span>${esc(t("batch_rev_btn"))}</span></button>` : "";
        return `<tr>
          <td><b>${esc(b.id)}</b></td><td>${esc(fmtTs(b.created_at))}</td><td>${esc(b.created_by || "")}</td>
          <td>${esc(b.client ? I18N.clientLabel(b.client) : t("all_clients"))}</td><td>${b.doc_count}</td><td class="num"><b>${fmtMoney(b.total)}</b></td>
          <td>${st}</td><td>${links}</td><td>${rev}</td>
        </tr>`;
      }).join("");
      tbody.querySelectorAll("button[data-rev]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const id = btn.dataset.rev;
          if (!confirm(t("batch_rev_confirm", { id }))) return;
          await api(`/api/batches/${encodeURIComponent(id)}/reverse`, { method: "POST", body: JSON.stringify({}) });
          toast(t("batch_rev_toast", { id }));
          await refreshAll();
        });
      });
    }

    const rbody = $("#runRows");
    if (!state.runs.length) {
      rbody.innerHTML = `<tr><td colspan="7" class="center-pad">${esc(t("runs_empty"))}</td></tr>`;
    } else {
      rbody.innerHTML = state.runs.map((r) => `<tr>
        <td>${r.id}</td><td>${esc(fmtTs(r.created_at))}</td><td>${esc(r.provider)}</td>
        <td>${esc(r.action === "sync_customers" ? t("runs_act_sync") : t("runs_act_import"))}</td>
        <td>${esc(r.actor)}</td><td><span class="status ${r.status === "success" ? "s-ready" : "s-needs_review"}">${esc(r.status)}</span></td>
        <td>${r.count}</td>
      </tr>`).join("");
    }
  }

  async function createBatch() {
    const formats = [...document.querySelectorAll("input[name='expfmt']:checked")].map((i) => i.value);
    if (!formats.length) { toast(t("batch_pick_fmt"), "err"); return; }
    try {
      const res = await api("/api/batches", { method: "POST", body: JSON.stringify({ formats, client: state.clientFilter || null }) });
      toast(t("batch_created_toast", { id: res.batch_id, n: res.doc_count }), "ok");
      await refreshAll();
      if (res.files && res.files.length) {
        const a = document.createElement("a");
        a.href = `/api/batches/${encodeURIComponent(res.batch_id)}/files/${encodeURIComponent(res.files[0])}`;
        a.download = res.files[0];
        document.body.appendChild(a);
        a.click();
        a.remove();
      }
    } catch (err) {
      toast(err.message, "err");
    }
  }

  // ------------------------------------------------------------------ Configuration Page
  async function loadConfigPage() {
    try {
      const [cfgData, olInfo, custs] = await Promise.all([
        api("/api/settings"),
        api("/api/ollama/models"),
        api("/api/customers"),
      ]);
      state.settingsCache = cfgData;
      state.ollamaModels = olInfo.models || [];
      state.customersCache = custs || [];
      renderConfigPage(cfgData, state.customersCache);
    } catch (err) {
      toast(err.message, "err");
    }
  }

  function renderConfigPage(c, custs) {
    const o = c.ollama || {};
    const vat = c.vat || {};
    const alloc = c.allocation || {};
    const integ = c.integration || {};
    const email = c.email || {};
    const ch = c.channels || {};
    const emIn = ch.email_ingest || {};
    const wa = ch.whatsapp || {};
    const stor = c.storage || {};
    const acc = c.accounts || {};
    const roi = c.roi || {};
    const waWebhookUrl = `${window.location.origin}/api/webhooks/whatsapp`;

    const modelNames = [...new Set([o.model, ...state.ollamaModels.map((m) => m.name)].filter(Boolean))];
    const modelOpts = modelNames.map((m) => {
      const found = state.ollamaModels.find((x) => x.name === m);
      return `<option value="${esc(m)}" ${m === o.model ? "selected" : ""}>${esc(m)}${found ? ` (${found.size_gb} GB)` : ""}</option>`;
    }).join("");
    const visionOpts = `<option value="">${esc(t("cfg_same_model"))}</option>` + modelNames.map((m) =>
      `<option value="${esc(m)}" ${m === o.vision_model ? "selected" : ""}>${esc(m)}</option>`).join("");

    const vatRows = (vat.rates || []).map((r) => `
      <tr>
        <td><input type="date" class="cfg-vat-from" value="${esc(r.from)}"></td>
        <td><input type="number" step="0.01" class="cfg-vat-rate" value="${esc(r.rate)}"></td>
        <td><button type="button" class="btn small red cfg-del-row">${ico("x", "ico ico-xs")}</button></td>
      </tr>`).join("");

    const allocRows = (alloc.thresholds || []).map((th) => `
      <tr>
        <td><input type="date" class="cfg-alloc-from" value="${esc(th.from)}"></td>
        <td><input type="number" step="1" class="cfg-alloc-amt" value="${esc(th.amount)}"></td>
        <td><button type="button" class="btn small red cfg-del-row">${ico("x", "ico ico-xs")}</button></td>
      </tr>`).join("");

    const catRows = Object.entries(c.categories || {}).map(([k, v]) => `
      <tr>
        <td><input class="cfg-cat-key" value="${esc(k)}"></td>
        <td><input class="cfg-cat-name" value="${esc(v.name)}"></td>
        <td><input class="cfg-cat-acc" value="${esc(v.account)}"></td>
        <td><button type="button" class="btn small red cfg-del-row">${ico("x", "ico ico-xs")}</button></td>
      </tr>`).join("");

    const dedSet = new Set(c.vat_deductible_types || []);
    const dedChecks = Object.entries(c.document_types || {}).map(([k, label]) => `
      <label class="fs-13 flex-gap"><input type="checkbox" class="cfg-ded" value="${esc(k)}" ${dedSet.has(k) ? "checked" : ""}> ${esc(I18N.docTypeLabel(k, label))}</label>`).join(" ");

    const custPreview = custs.length
      ? custs.map((cu) => `<tr><td>${esc(cu.external_id)}</td><td>${esc(cu.name)}</td><td>${esc(cu.tax_id || "—")}</td><td>${esc(cu.account_key || "—")}</td></tr>`).join("")
      : `<tr><td colspan="4" class="muted">${esc(t("cfg_cust_empty"))}</td></tr>`;

    $("#configContainer").innerHTML = `
      <div class="panel">
        <div class="panel-h">${ico("cpu", "ico ico-accent")}<h3>${esc(t("cfg_ollama_title"))}</h3></div>
        <div class="panel-b fields">
          <div class="field full"><label>${esc(t("cfg_model_main"))}</label>
            <div class="flex-gap">
              <select id="cfgModel" class="grow">${modelOpts}</select>
              <button type="button" class="btn small" id="btnTestOllama">${ico("flask", "ico ico-sm")}<span>${esc(t("cfg_test_model"))}</span></button>
            </div>
          </div>
          <div class="field full"><label>${esc(t("cfg_model_vision"))}</label><select id="cfgVisionModel">${visionOpts}</select></div>
          <div class="field"><label>${esc(t("cfg_num_ctx"))}</label><input type="number" id="cfgNumCtx" value="${esc(o.num_ctx ?? 4096)}"></div>
          <div class="field"><label>${esc(t("cfg_temp"))}</label><input type="number" step="0.05" id="cfgTemp" value="${esc(o.temperature ?? 0.1)}"></div>
          <div class="field"><label>${esc(t("cfg_keep_alive"))}</label><input id="cfgKeepAlive" value="${esc(o.keep_alive || "30m")}"></div>
          <div class="field"><label>${esc(t("cfg_roi_min"))}</label><input type="number" id="cfgRoiMin" value="${esc(roi.minutes_saved_per_invoice ?? 3)}"></div>
        </div>
      </div>

      <div class="panel">
        <div class="panel-h">${ico("percent", "ico ico-accent")}<h3>${esc(t("cfg_vat_title"))}</h3></div>
        <div class="panel-b">
          <div class="section-t mt-0">${esc(t("cfg_vat_sub"))}</div>
          <table class="mini-table" id="vatTable"><thead><tr><th>${esc(t("cfg_from_date"))}</th><th>${esc(t("cfg_rate_col"))}</th><th></th></tr></thead><tbody>${vatRows}</tbody></table>
          <button type="button" class="btn small mb-16" id="btnAddVat">${ico("plus", "ico ico-sm")}<span>${esc(t("cfg_add_vat"))}</span></button>

          <div class="section-t">${esc(t("cfg_alloc_sub"))}</div>
          <table class="mini-table" id="allocTable"><thead><tr><th>${esc(t("cfg_from_date"))}</th><th>${esc(t("cfg_thr_col"))}</th><th></th></tr></thead><tbody>${allocRows}</tbody></table>
          <button type="button" class="btn small mb-16" id="btnAddAlloc">${ico("plus", "ico ico-sm")}<span>${esc(t("cfg_add_alloc"))}</span></button>

          <div class="fields">
            <div class="field"><label>${esc(t("cfg_tol"))}</label><input type="number" step="0.1" id="cfgTol" value="${esc(vat.tolerance_ils ?? 1.0)}"></div>
            <div class="field"><label>${esc(t("cfg_office"))}</label><input id="cfgOffice" value="${esc(c.office_name || "")}"></div>
            <div class="field full"><label>${esc(t("cfg_ded_types"))}</label><div class="flex-gap">${dedChecks}</div></div>
          </div>
        </div>
      </div>

      <div class="panel">
        <div class="panel-h">${ico("plug", "ico ico-accent")}<h3>${esc(t("cfg_conn_title"))}</h3></div>
        <div class="panel-b">
          <div class="fields mb-16">
            <div class="field full"><label>${esc(t("cfg_provider"))}</label>
              <select id="cfgProvider">
                <option value="file" ${integ.provider === "file" ? "selected" : ""}>${esc(t("cfg_prov_file"))}</option>
                <option value="simulator" ${integ.provider === "simulator" ? "selected" : ""}>${esc(t("cfg_prov_sim"))}</option>
                <option value="rivhit" ${integ.provider === "rivhit" ? "selected" : ""}>${esc(t("cfg_prov_rivhit"))}</option>
                <option value="hashavshevet" ${integ.provider === "hashavshevet" ? "selected" : ""}>${esc(t("cfg_prov_hashav"))}</option>
              </select>
            </div>
            <div class="field full" id="grpSim"><label>${esc(t("cfg_sim_target"))}</label>
              <select id="cfgSimTarget">
                <option value="rivhit" ${integ.simulator_target === "rivhit" ? "selected" : ""}>${esc(t("cfg_sim_rivhit"))}</option>
                <option value="hashavshevet" ${integ.simulator_target === "hashavshevet" ? "selected" : ""}>${esc(t("cfg_sim_hashav"))}</option>
              </select>
            </div>
            <div class="field full" id="grpRivhit"><label>${esc(t("cfg_rivhit_token"))}</label>
              <input type="password" id="cfgRivhitToken" value="${esc(integ.rivhit_api_token || "")}" placeholder="${esc(integ.has_rivhit_api_token ? t("cfg_saved_secret_ph") : t("cfg_paste_token_ph"))}">
            </div>
            <div class="field" id="grpWiz1"><label>WizCloud URL</label><input id="cfgWizUrl" value="${esc(integ.wizcloud_url || "https://api.wizcloud.co.il")}"></div>
            <div class="field" id="grpWiz2"><label>WizCloud DB Name</label><input id="cfgWizDb" value="${esc(integ.wizcloud_db_name || "")}"></div>
            <div class="field full" id="grpWiz3"><label>${esc(t("cfg_wiz_key"))}</label>
              <input type="password" id="cfgWizKey" value="${esc(integ.wizcloud_private_key || "")}" placeholder="${esc(integ.has_wizcloud_private_key ? t("cfg_saved_secret_ph") : "Private Key")}">
            </div>
          </div>
          <div class="flex-gap mb-16">
            <button type="button" class="btn" id="btnTestConn">${ico("plug", "ico ico-sm")}<span>${esc(t("cfg_test_conn"))}</span></button>
            <button type="button" class="btn primary" id="btnSyncCust">${ico("refresh", "ico ico-sm")}<span>${esc(t("cfg_sync_cust"))}</span></button>
          </div>
          <div class="section-t">${esc(t("cfg_cust_sub", { n: custs.length }))}</div>
          <table class="mini-table"><thead><tr><th>${esc(t("cfg_cust_id"))}</th><th>${esc(t("cfg_cust_name"))}</th><th>${esc(t("cfg_cust_tax"))}</th><th>${esc(t("cfg_cust_acc"))}</th></tr></thead><tbody>${custPreview}</tbody></table>
        </div>
      </div>

      <div class="panel">
        <div class="panel-h">${ico("mail", "ico ico-accent")}<h3>${esc(t("cfg_email_title"))}</h3></div>
        <div class="panel-b">
          <div class="fields mb-16">
            <div class="field"><label>${esc(t("cfg_smtp_host"))}</label><input id="cfgSmtpHost" value="${esc(email.smtp_host || "")}"></div>
            <div class="field"><label>${esc(t("cfg_smtp_port"))}</label><input type="number" id="cfgSmtpPort" value="${esc(email.smtp_port ?? 1025)}"></div>
            <div class="field"><label>${esc(t("cfg_smtp_user"))}</label><input id="cfgSmtpUser" value="${esc(email.smtp_user || "")}"></div>
            <div class="field"><label>${esc(t("cfg_smtp_pass"))}</label><input type="password" id="cfgSmtpPass" value="${esc(email.smtp_password || "")}"></div>
            <div class="field full"><label>${esc(t("cfg_to_addr"))}</label><input id="cfgTo" value="${esc((email.to_addresses || []).join(", "))}"></div>
            <div class="field"><label class="flex-gap fs-13"><input type="checkbox" id="cfgEmailTls" ${email.use_tls ? "checked" : ""}> ${esc(t("cfg_starttls"))}</label></div>
            <div class="field"><label class="flex-gap fs-13"><input type="checkbox" id="cfgInstantAlert" ${email.instant_alerts ? "checked" : ""}> ${esc(t("cfg_instant_alert"))}</label></div>
            <div class="field"><label>${esc(t("cfg_acc_vat"))}</label><input id="cfgAccVat" value="${esc(acc.input_vat || "1510")}"></div>
            <div class="field"><label>${esc(t("cfg_acc_vbase"))}</label><input type="number" id="cfgAccVbase" value="${esc(acc.vendor_base ?? 40000)}"></div>
          </div>
          <button type="button" class="btn mb-16" id="btnTestEmail">${ico("mail", "ico ico-sm")}<span>${esc(t("cfg_test_email"))}</span></button>

          <div class="section-t">${esc(t("cfg_cats_sub"))}</div>
          <table class="mini-table" id="catTable"><thead><tr><th>${esc(t("cfg_cat_key"))}</th><th>${esc(t("cfg_cat_name"))}</th><th>${esc(t("cfg_cat_acc"))}</th><th></th></tr></thead><tbody>${catRows}</tbody></table>
          <button type="button" class="btn small" id="btnAddCat">${ico("plus", "ico ico-sm")}<span>${esc(t("cfg_add_cat"))}</span></button>
        </div>
      </div>

      <div class="panel">
        <div class="panel-h">${ico("inbox", "ico ico-accent")}<h3>${esc(t("cfg_email_in_title"))}</h3></div>
        <div class="panel-b">
          <div class="fields mb-16">
            <div class="field full"><label class="flex-gap fs-13"><input type="checkbox" id="cfgEmailInEnabled" ${emIn.enabled ? "checked" : ""}> ${esc(t("cfg_email_in_enable"))}</label></div>
            <div class="field full"><label>${esc(t("cfg_email_in_proto"))}</label>
              <select id="cfgEmailInProto">
                <option value="imap" ${(emIn.protocol || "imap") === "imap" ? "selected" : ""}>${esc(t("cfg_email_in_proto_imap"))}</option>
                <option value="graph" ${emIn.protocol === "graph" ? "selected" : ""}>${esc(t("cfg_email_in_proto_graph"))}</option>
              </select>
            </div>

            <div class="field" id="grpImap1"><label>${esc(t("cfg_imap_host"))}</label><input class="ltr" id="cfgImapHost" value="${esc(emIn.imap_host || "")}" placeholder="imap.gmail.com"></div>
            <div class="field" id="grpImap2"><label>${esc(t("cfg_imap_port"))}</label><input type="number" id="cfgImapPort" value="${esc(emIn.imap_port ?? 993)}"></div>
            <div class="field" id="grpImap3"><label>${esc(t("cfg_imap_user"))}</label><input class="ltr" id="cfgImapUser" value="${esc(emIn.imap_user || "")}" placeholder="invoices@office.co.il"></div>
            <div class="field" id="grpImap4"><label>${esc(t("cfg_imap_pass"))}</label><input type="password" id="cfgImapPass" value="${esc(emIn.imap_password || "")}" placeholder="${esc(emIn.has_imap_password ? t("cfg_saved_secret_ph") : "••••••••")}"></div>
            <div class="field" id="grpImap5"><label>${esc(t("cfg_imap_mailbox"))}</label><input class="ltr" id="cfgImapMailbox" value="${esc(emIn.imap_mailbox || "INBOX")}"></div>
            <div class="field" id="grpImap6"><label class="flex-gap fs-13"><input type="checkbox" id="cfgImapSsl" ${emIn.imap_use_ssl !== false ? "checked" : ""}> ${esc(t("cfg_imap_ssl"))}</label></div>

            <div class="field" id="grpGraph1"><label>${esc(t("cfg_graph_tenant"))}</label><input class="ltr" id="cfgGraphTenant" value="${esc(emIn.graph_tenant_id || "")}"></div>
            <div class="field" id="grpGraph2"><label>${esc(t("cfg_graph_client"))}</label><input class="ltr" id="cfgGraphClient" value="${esc(emIn.graph_client_id || "")}"></div>
            <div class="field" id="grpGraph3"><label>${esc(t("cfg_graph_secret"))}</label><input type="password" id="cfgGraphSecret" value="${esc(emIn.graph_client_secret || "")}" placeholder="${esc(emIn.has_graph_client_secret ? t("cfg_saved_secret_ph") : "Client Secret")}"></div>
            <div class="field" id="grpGraph4"><label>${esc(t("cfg_graph_mailbox"))}</label><input class="ltr" id="cfgGraphMailbox" value="${esc(emIn.graph_mailbox || "")}" placeholder="invoices@company.com"></div>

            <div class="field"><label>${esc(t("cfg_email_in_interval"))}</label><input type="number" min="1" max="1440" id="cfgEmailInInterval" value="${esc(emIn.poll_interval_minutes ?? 5)}"></div>
            <div class="field"><label>${esc(t("cfg_ch_default_client"))}</label><input id="cfgEmailInDefaultClient" value="${esc(emIn.default_client || "")}" placeholder="${esc(t("cfg_ch_default_client_ph"))}"></div>
            <div class="field full"><label>${esc(t("cfg_email_in_allowed"))}</label><input class="ltr" id="cfgEmailInAllowed" value="${esc((emIn.allowed_senders || []).join(", "))}" placeholder="${esc(t("cfg_email_in_allowed_ph"))}"></div>
            <div class="field full"><label class="flex-gap fs-13"><input type="checkbox" id="cfgEmailInMarkRead" ${emIn.mark_as_read !== false ? "checked" : ""}> ${esc(t("cfg_email_in_mark_read"))}</label></div>
          </div>
          <div class="flex-gap">
            <button type="button" class="btn" id="btnTestEmailIngest">${ico("plug", "ico ico-sm")}<span>${esc(t("cfg_email_in_test"))}</span></button>
            <button type="button" class="btn primary" id="btnPollEmailNow">${ico("inbox", "ico ico-sm")}<span>${esc(t("cfg_email_in_poll"))}</span></button>
          </div>
        </div>
      </div>

      <div class="panel">
        <div class="panel-h">${ico("message-circle", "ico ico-accent")}<h3>${esc(t("cfg_wa_title"))}</h3></div>
        <div class="panel-b">
          <div class="fields mb-16">
            <div class="field full"><label class="flex-gap fs-13"><input type="checkbox" id="cfgWaEnabled" ${wa.enabled ? "checked" : ""}> ${esc(t("cfg_wa_enable"))}</label></div>
            <div class="field full"><label>${esc(t("cfg_wa_provider"))}</label>
              <select id="cfgWaProvider">
                <option value="meta_cloud" ${(wa.provider || "meta_cloud") === "meta_cloud" ? "selected" : ""}>${esc(t("cfg_wa_prov_meta"))}</option>
                <option value="twilio" ${wa.provider === "twilio" ? "selected" : ""}>${esc(t("cfg_wa_prov_twilio"))}</option>
                <option value="evolution" ${wa.provider === "evolution" ? "selected" : ""}>${esc(t("cfg_wa_prov_evo"))}</option>
                <option value="custom_webhook" ${wa.provider === "custom_webhook" ? "selected" : ""}>${esc(t("cfg_wa_prov_custom"))}</option>
              </select>
            </div>

            <div class="field" id="grpWaPhoneId"><label>${esc(t("cfg_wa_phone_id"))}</label><input class="ltr" id="cfgWaPhoneId" value="${esc(wa.phone_number_id || "")}"></div>
            <div class="field" id="grpWaTwilioSid"><label>${esc(t("cfg_wa_twilio_sid"))}</label><input class="ltr" id="cfgWaTwilioSid" value="${esc(wa.twilio_account_sid || "")}"></div>
            <div class="field full" id="grpWaBaseUrl"><label>${esc(t("cfg_wa_base_url"))}</label><input class="ltr" id="cfgWaBaseUrl" value="${esc(wa.api_base_url || "")}" placeholder="https://evolution.office.local"></div>
            <div class="field full" id="grpWaToken"><label>${esc(t("cfg_wa_token"))}</label><input type="password" id="cfgWaToken" value="${esc(wa.access_token || "")}" placeholder="${esc(wa.has_access_token ? t("cfg_saved_secret_ph") : "Token / API Key")}"></div>

            <div class="field full"><label>${esc(t("cfg_wa_secret"))}</label>
              <div class="flex-gap">
                <input type="password" class="grow ltr" id="cfgWaSecret" value="${esc(wa.webhook_secret || "")}" placeholder="${esc(wa.has_webhook_secret ? t("cfg_saved_secret_ph") : "Webhook Secret (X-Webhook-Secret / Verify Token)")}">
                <button type="button" class="btn small" id="btnGenWaSecret">${ico("key", "ico ico-xs")}<span>${esc(t("cfg_wa_gen_secret"))}</span></button>
              </div>
            </div>

            <div class="field"><label>${esc(t("cfg_wa_allowed"))}</label><input class="ltr" id="cfgWaAllowed" value="${esc((wa.allowed_numbers || []).join(", "))}" placeholder="${esc(t("cfg_wa_allowed_ph"))}"></div>
            <div class="field"><label>${esc(t("cfg_ch_default_client"))}</label><input id="cfgWaDefaultClient" value="${esc(wa.default_client || "")}" placeholder="${esc(t("cfg_ch_default_client_ph"))}"></div>

            <div class="field full"><label>${esc(t("cfg_wa_webhook_url"))}</label>
              <div class="flex-gap">
                <input type="text" readonly class="grow readonly-url" id="cfgWaWebhookUrl" value="${esc(waWebhookUrl)}">
                <button type="button" class="btn small" id="btnCopyWaUrl">${ico("copy", "ico ico-xs")}<span>${esc(t("cfg_wa_copy_url"))}</span></button>
              </div>
              <span class="muted fs-12">${esc(t("cfg_wa_n8n_hint"))}</span>
            </div>
          </div>
          <div class="flex-gap">
            <button type="button" class="btn" id="btnTestWhatsapp">${ico("plug", "ico ico-sm")}<span>${esc(t("cfg_wa_test"))}</span></button>
          </div>
        </div>
      </div>

      <div class="panel span-2">
        <div class="panel-h">${ico("hard-drive", "ico ico-accent")}<h3>${esc(t("cfg_stor_title"))}</h3></div>
        <div class="panel-b">
          <p class="mt-0 muted fs-13">${esc(t("cfg_stor_desc"))}</p>
          <div class="fields mb-16">
            <div class="field full"><label>${esc(t("cfg_stor_backend"))}</label>
              <select id="cfgStorBackend">
                <option value="local" ${(stor.backend || "local") === "local" ? "selected" : ""}>${esc(t("cfg_stor_local"))}</option>
                <option value="s3" ${stor.backend === "s3" ? "selected" : ""}>${esc(t("cfg_stor_s3"))}</option>
              </select>
            </div>
            <div class="field"><label class="flex-gap fs-13"><input type="checkbox" id="cfgStorImmutable" ${stor.immutable_approved !== false ? "checked" : ""}> ${esc(t("cfg_stor_immutable"))}</label></div>
            <div class="field"><label class="flex-gap fs-13"><input type="checkbox" id="cfgStorCleanInbox" ${stor.cleanup_empty_inbox_dirs !== false ? "checked" : ""}> ${esc(t("cfg_stor_clean_inbox"))}</label></div>

            <div class="field"><label>${esc(t("cfg_stor_appr_years"))}</label><input type="number" min="1" max="25" id="cfgStorApprYrs" value="${esc(stor.retention_approved_years ?? 7)}"></div>
            <div class="field"><label>${esc(t("cfg_stor_rej_days"))}</label><input type="number" min="0" max="3650" id="cfgStorRejDays" value="${esc(stor.retention_rejected_days ?? 90)}"></div>
            <div class="field"><label>${esc(t("cfg_stor_fail_days"))}</label><input type="number" min="0" max="3650" id="cfgStorFailDays" value="${esc(stor.retention_failed_days ?? 30)}"></div>
            <div class="field"><label>${esc(t("cfg_stor_proc_hrs"))}</label><input type="number" min="1" max="720" id="cfgStorProcHrs" value="${esc(stor.retention_processing_hours ?? 24)}"></div>

            <div class="field" id="grpS3_1"><label>${esc(t("cfg_stor_s3_ep"))}</label><input class="ltr" id="cfgStorS3Ep" value="${esc(stor.s3_endpoint_url || "")}" placeholder="https://s3.eu-west-1.amazonaws.com"></div>
            <div class="field" id="grpS3_2"><label>${esc(t("cfg_stor_s3_reg"))}</label><input class="ltr" id="cfgStorS3Reg" value="${esc(stor.s3_region || "eu-west-1")}"></div>
            <div class="field" id="grpS3_3"><label>${esc(t("cfg_stor_s3_bkt"))}</label><input class="ltr" id="cfgStorS3Bkt" value="${esc(stor.s3_bucket || "")}" placeholder="autoart-invoices-archive"></div>
            <div class="field" id="grpS3_4"><label>${esc(t("cfg_stor_s3_pfx"))}</label><input class="ltr" id="cfgStorS3Pfx" value="${esc(stor.s3_prefix || "invoices")}"></div>
            <div class="field" id="grpS3_5"><label>${esc(t("cfg_stor_s3_ak"))}</label><input class="ltr" id="cfgStorS3Ak" value="${esc(stor.s3_access_key_id || "")}"></div>
            <div class="field" id="grpS3_6"><label>${esc(t("cfg_stor_s3_sk"))}</label><input type="password" id="cfgStorS3Sk" value="${esc(stor.s3_secret_access_key || "")}" placeholder="${esc(stor.has_s3_secret_access_key ? t("cfg_saved_secret_ph") : "Secret Key")}"></div>
            <div class="field full" id="grpS3_7"><label class="flex-gap fs-13"><input type="checkbox" id="cfgStorS3Ps" ${stor.s3_path_style !== false ? "checked" : ""}> ${esc(t("cfg_stor_s3_ps"))}</label></div>
          </div>
          <div class="flex-gap">
            <button type="button" class="btn" id="btnTestStorage">${ico("plug", "ico ico-sm")}<span>${esc(t("cfg_stor_test"))}</span></button>
            <button type="button" class="btn" id="btnVerifyStorage">${ico("shield-check", "ico ico-sm")}<span>${esc(t("cfg_stor_verify"))}</span></button>
            <button type="button" class="btn primary" id="btnRunRetention">${ico("trash", "ico ico-sm")}<span>${esc(t("cfg_stor_ret_run"))}</span></button>
          </div>
        </div>
      </div>`;

    const toggleProviderFields = () => {
      const p = $("#cfgProvider").value;
      $("#grpSim").classList.toggle("hidden", p !== "simulator");
      $("#grpRivhit").classList.toggle("hidden", p !== "rivhit");
      ["#grpWiz1", "#grpWiz2", "#grpWiz3"].forEach((sel) => $(sel).classList.toggle("hidden", p !== "hashavshevet"));
    };
    $("#cfgProvider").addEventListener("change", toggleProviderFields);
    toggleProviderFields();

    const toggleEmailIngestFields = () => {
      const proto = $("#cfgEmailInProto").value;
      ["#grpImap1", "#grpImap2", "#grpImap3", "#grpImap4", "#grpImap5", "#grpImap6"].forEach((sel) =>
        $(sel).classList.toggle("hidden", proto !== "imap"));
      ["#grpGraph1", "#grpGraph2", "#grpGraph3", "#grpGraph4"].forEach((sel) =>
        $(sel).classList.toggle("hidden", proto !== "graph"));
    };
    $("#cfgEmailInProto").addEventListener("change", toggleEmailIngestFields);
    toggleEmailIngestFields();

    const toggleWhatsappFields = () => {
      const p = $("#cfgWaProvider").value;
      $("#grpWaPhoneId").classList.toggle("hidden", p !== "meta_cloud");
      $("#grpWaTwilioSid").classList.toggle("hidden", p !== "twilio");
      $("#grpWaBaseUrl").classList.toggle("hidden", p !== "evolution" && p !== "custom_webhook");
      $("#grpWaToken").classList.toggle("hidden", p === "custom_webhook");
    };
    $("#cfgWaProvider").addEventListener("change", toggleWhatsappFields);
    toggleWhatsappFields();

    const toggleStorageFields = () => {
      const s3 = $("#cfgStorBackend").value === "s3";
      ["#grpS3_1", "#grpS3_2", "#grpS3_3", "#grpS3_4", "#grpS3_5", "#grpS3_6", "#grpS3_7"].forEach((sel) =>
        $(sel).classList.toggle("hidden", !s3));
    };
    $("#cfgStorBackend").addEventListener("change", toggleStorageFields);
    toggleStorageFields();

    $("#configContainer").onclick = (e) => {
      const delBtn = e.target.closest(".cfg-del-row");
      if (delBtn) delBtn.closest("tr").remove();
    };
    $("#btnAddVat").addEventListener("click", () => {
      $("#vatTable tbody").insertAdjacentHTML("beforeend", `<tr><td><input type="date" class="cfg-vat-from" value="2026-01-01"></td><td><input type="number" step="0.01" class="cfg-vat-rate" value="0.18"></td><td><button type="button" class="btn small red cfg-del-row">${ico("x", "ico ico-xs")}</button></td></tr>`);
    });
    $("#btnAddAlloc").addEventListener("click", () => {
      $("#allocTable tbody").insertAdjacentHTML("beforeend", `<tr><td><input type="date" class="cfg-alloc-from" value="2027-01-01"></td><td><input type="number" step="1" class="cfg-alloc-amt" value="5000"></td><td><button type="button" class="btn small red cfg-del-row">${ico("x", "ico ico-xs")}</button></td></tr>`);
    });
    $("#btnAddCat").addEventListener("click", () => {
      $("#catTable tbody").insertAdjacentHTML("beforeend", `<tr><td><input class="cfg-cat-key" placeholder="key"></td><td><input class="cfg-cat-name" placeholder="${esc(t("cfg_cat_name_ph"))}"></td><td><input class="cfg-cat-acc" placeholder="6990"></td><td><button type="button" class="btn small red cfg-del-row">${ico("x", "ico ico-xs")}</button></td></tr>`);
    });

    $("#btnTestOllama").addEventListener("click", async () => {
      const btn = $("#btnTestOllama");
      btn.disabled = true;
      try {
        const res = await api("/api/ollama/test", { method: "POST", body: JSON.stringify({ model: $("#cfgModel").value }) });
        toast(t("cfg_model_reply", { model: res.model, sec: res.seconds, reply: res.reply }), "ok");
      } catch (err) { toast(err.message, "err"); }
      finally { btn.disabled = false; }
    });

    $("#btnTestEmail").addEventListener("click", async () => {
      try {
        const res = await api("/api/settings/test-email", { method: "POST", body: JSON.stringify({}) });
        toast(res.message, "ok");
      } catch (err) { toast(err.message, "err"); }
    });

    $("#btnTestConn").addEventListener("click", async () => {
      try {
        const res = await api("/api/integrations/test", { method: "POST", body: JSON.stringify(readIntegrationPatch()) });
        toast(res.message, "ok");
      } catch (err) { toast(err.message, "err"); }
    });

    $("#btnSyncCust").addEventListener("click", async () => {
      try {
        await saveConfigPage(true);
        const res = await api("/api/integrations/sync-customers", { method: "POST", body: JSON.stringify({}) });
        toast(t("cfg_synced_ok", { n: res.count }), "ok");
        await loadConfigPage();
        await refreshAll();
      } catch (err) { toast(err.message, "err"); }
    });

    $("#btnTestEmailIngest").addEventListener("click", async () => {
      const btn = $("#btnTestEmailIngest");
      btn.disabled = true;
      try {
        const res = await api("/api/channels/email/test", { method: "POST", body: JSON.stringify(readEmailIngestPatch()) });
        toast(res.message, "ok");
      } catch (err) { toast(err.message, "err"); }
      finally { btn.disabled = false; }
    });

    $("#btnPollEmailNow").addEventListener("click", async () => {
      const btn = $("#btnPollEmailNow");
      btn.disabled = true;
      try {
        await saveConfigPage(true);
        const res = await api("/api/channels/email/poll", { method: "POST", body: JSON.stringify({}) });
        if (res.ingested_count > 0) {
          toast(t("cfg_email_in_polled_ok", { n: res.ingested_count, m: res.processed_emails || 0 }), "ok");
          await refreshAll();
        } else {
          toast(t("cfg_email_in_polled_none"), "ok");
        }
      } catch (err) { toast(err.message, "err"); }
      finally { btn.disabled = false; }
    });

    $("#btnGenWaSecret").addEventListener("click", () => {
      const arr = new Uint8Array(16);
      window.crypto.getRandomValues(arr);
      $("#cfgWaSecret").value = [...arr].map((b) => b.toString(16).padStart(2, "0")).join("");
      $("#cfgWaSecret").type = "text";
      toast(t("cfg_wa_secret_gen_ok"), "ok");
    });

    $("#btnCopyWaUrl").addEventListener("click", async () => {
      const urlVal = $("#cfgWaWebhookUrl").value;
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(urlVal);
        } else {
          $("#cfgWaWebhookUrl").select();
          document.execCommand("copy");
        }
        toast(t("cfg_wa_copied"), "ok");
      } catch (err) { toast(err.message, "err"); }
    });

    $("#btnTestWhatsapp").addEventListener("click", async () => {
      const btn = $("#btnTestWhatsapp");
      btn.disabled = true;
      try {
        const res = await api("/api/channels/whatsapp/test", { method: "POST", body: JSON.stringify(readWhatsappPatch()) });
        toast(res.message, "ok");
      } catch (err) { toast(err.message, "err"); }
      finally { btn.disabled = false; }
    });

    $("#btnTestStorage").addEventListener("click", async () => {
      const btn = $("#btnTestStorage");
      btn.disabled = true;
      try {
        const res = await api("/api/storage/test", { method: "POST", body: JSON.stringify(readStoragePatch()) });
        toast(res.message, "ok");
      } catch (err) { toast(err.message, "err"); }
      finally { btn.disabled = false; }
    });

    $("#btnVerifyStorage").addEventListener("click", async () => {
      const btn = $("#btnVerifyStorage");
      btn.disabled = true;
      try {
        const res = await api("/api/storage/verify", { method: "POST", body: JSON.stringify({}) });
        if (res.ok) {
          toast(t("cfg_stor_verify_ok", { ok: res.verified_ok, checked: res.checked }), "ok");
        } else {
          toast(t("cfg_stor_verify_warn", {
            ok: res.verified_ok,
            checked: res.checked,
            miss: res.missing_count,
            corr: res.corrupted_count,
          }), "err");
        }
      } catch (err) { toast(err.message, "err"); }
      finally { btn.disabled = false; }
    });

    $("#btnRunRetention").addEventListener("click", async () => {
      if (!confirm(t("cfg_stor_ret_confirm"))) return;
      const btn = $("#btnRunRetention");
      btn.disabled = true;
      try {
        await saveConfigPage(true);
        const res = await api("/api/storage/retention/run", { method: "POST", body: JSON.stringify({}) });
        toast(t("cfg_stor_ret_ok", {
          rej: res.purged_rejected,
          fail: res.purged_failed,
          orph: res.cleaned_orphans,
          dirs: res.cleaned_empty_dirs,
          mb: res.mb_freed,
        }), "ok");
        await refreshAll();
      } catch (err) { toast(err.message, "err"); }
      finally { btn.disabled = false; }
    });
  }

  function readStoragePatch() {
    return {
      backend: $("#cfgStorBackend").value,
      immutable_approved: $("#cfgStorImmutable").checked,
      cleanup_empty_inbox_dirs: $("#cfgStorCleanInbox").checked,
      retention_approved_years: parseInt($("#cfgStorApprYrs").value, 10) || 7,
      retention_rejected_days: parseInt($("#cfgStorRejDays").value, 10) || 0,
      retention_failed_days: parseInt($("#cfgStorFailDays").value, 10) || 0,
      retention_processing_hours: parseInt($("#cfgStorProcHrs").value, 10) || 24,
      s3_endpoint_url: $("#cfgStorS3Ep").value.trim(),
      s3_region: $("#cfgStorS3Reg").value.trim() || "eu-west-1",
      s3_bucket: $("#cfgStorS3Bkt").value.trim(),
      s3_prefix: $("#cfgStorS3Pfx").value.trim() || "invoices",
      s3_access_key_id: $("#cfgStorS3Ak").value.trim(),
      s3_secret_access_key: $("#cfgStorS3Sk").value,
      s3_path_style: $("#cfgStorS3Ps").checked,
    };
  }

  function readEmailIngestPatch() {
    return {
      enabled: $("#cfgEmailInEnabled").checked,
      protocol: $("#cfgEmailInProto").value,
      imap_host: $("#cfgImapHost").value.trim(),
      imap_port: parseInt($("#cfgImapPort").value, 10) || 993,
      imap_use_ssl: $("#cfgImapSsl").checked,
      imap_user: $("#cfgImapUser").value.trim(),
      imap_password: $("#cfgImapPass").value,
      imap_mailbox: $("#cfgImapMailbox").value.trim() || "INBOX",
      graph_tenant_id: $("#cfgGraphTenant").value.trim(),
      graph_client_id: $("#cfgGraphClient").value.trim(),
      graph_client_secret: $("#cfgGraphSecret").value,
      graph_mailbox: $("#cfgGraphMailbox").value.trim(),
      poll_interval_minutes: parseInt($("#cfgEmailInInterval").value, 10) || 5,
      mark_as_read: $("#cfgEmailInMarkRead").checked,
      allowed_senders: $("#cfgEmailInAllowed").value.split(",").map((s) => s.trim()).filter(Boolean),
      default_client: $("#cfgEmailInDefaultClient").value.trim(),
    };
  }

  function readWhatsappPatch() {
    return {
      enabled: $("#cfgWaEnabled").checked,
      provider: $("#cfgWaProvider").value,
      phone_number_id: $("#cfgWaPhoneId").value.trim(),
      twilio_account_sid: $("#cfgWaTwilioSid").value.trim(),
      api_base_url: $("#cfgWaBaseUrl").value.trim(),
      access_token: $("#cfgWaToken").value,
      webhook_secret: $("#cfgWaSecret").value.trim(),
      allowed_numbers: $("#cfgWaAllowed").value.split(",").map((s) => s.trim()).filter(Boolean),
      default_client: $("#cfgWaDefaultClient").value.trim(),
    };
  }

  function readIntegrationPatch() {
    return {
      provider: $("#cfgProvider").value,
      simulator_target: $("#cfgSimTarget").value,
      rivhit_api_token: $("#cfgRivhitToken").value,
      wizcloud_url: $("#cfgWizUrl").value.trim(),
      wizcloud_db_name: $("#cfgWizDb").value.trim(),
      wizcloud_private_key: $("#cfgWizKey").value,
    };
  }

  async function saveConfigPage(silent = false) {
    const rates = [...document.querySelectorAll("#vatTable tbody tr")].map((tr) => ({
      from: $(".cfg-vat-from", tr).value,
      rate: parseFloat($(".cfg-vat-rate", tr).value),
    })).filter((r) => r.from && !Number.isNaN(r.rate));

    const thresholds = [...document.querySelectorAll("#allocTable tbody tr")].map((tr) => ({
      from: $(".cfg-alloc-from", tr).value,
      amount: parseFloat($(".cfg-alloc-amt", tr).value),
    })).filter((th) => th.from && !Number.isNaN(th.amount));

    const categories = {};
    document.querySelectorAll("#catTable tbody tr").forEach((tr) => {
      const k = $(".cfg-cat-key", tr).value.trim();
      const name = $(".cfg-cat-name", tr).value.trim();
      const account = $(".cfg-cat-acc", tr).value.trim();
      if (k && name && account) categories[k] = { name, account };
    });

    const patch = {
      office_name: $("#cfgOffice").value.trim(),
      ollama: {
        model: $("#cfgModel").value,
        vision_model: $("#cfgVisionModel").value,
        num_ctx: parseInt($("#cfgNumCtx").value, 10) || 4096,
        temperature: parseFloat($("#cfgTemp").value),
        keep_alive: $("#cfgKeepAlive").value.trim() || "30m",
      },
      vat: { rates, tolerance_ils: parseFloat($("#cfgTol").value) || 1.0 },
      allocation: { thresholds },
      vat_deductible_types: [...document.querySelectorAll(".cfg-ded:checked")].map((c) => c.value),
      roi: { minutes_saved_per_invoice: parseInt($("#cfgRoiMin").value, 10) || 3 },
      integration: readIntegrationPatch(),
      email: {
        smtp_host: $("#cfgSmtpHost").value.trim(),
        smtp_port: parseInt($("#cfgSmtpPort").value, 10) || 1025,
        smtp_user: $("#cfgSmtpUser").value.trim(),
        smtp_password: $("#cfgSmtpPass").value,
        to_addresses: $("#cfgTo").value.split(",").map((s) => s.trim()).filter(Boolean),
        use_tls: $("#cfgEmailTls").checked,
        instant_alerts: $("#cfgInstantAlert").checked,
      },
      channels: {
        email_ingest: readEmailIngestPatch(),
        whatsapp: readWhatsappPatch(),
      },
      storage: readStoragePatch(),
      accounts: {
        input_vat: $("#cfgAccVat").value.trim() || "1510",
        vendor_base: parseInt($("#cfgAccVbase").value, 10) || 40000,
      },
      categories,
    };
    await api("/api/settings", { method: "PUT", body: JSON.stringify(patch) });
    if (!silent) {
      toast(t("cfg_saved_toast"), "ok");
      await refreshAll();
    }
  }

  // ------------------------------------------------------------------ Users Page
  async function loadUsersPage() {
    state.usersCache = await api("/api/users");
    renderUsersTable(state.usersCache);
  }

  function renderUsersTable(users) {
    $("#userRows").innerHTML = users.map((u) => `
      <tr>
        <td><b>${esc(u.username)}</b></td>
        <td>${esc(u.display_name)}</td>
        <td>${esc(u.role === "admin" ? t("role_admin_full") : t("role_bookkeeper"))}</td>
        <td><span class="status ${u.is_active ? "s-ready" : "s-rejected"}">${esc(u.is_active ? t("users_active") : t("users_inactive"))}</span></td>
        <td>${esc(u.must_change_password ? t("users_mustpw_yes") : t("users_mustpw_no"))}</td>
        <td>${esc(fmtTs(u.last_login_at) || t("users_never"))}</td>
        <td class="flex-gap">
          <button type="button" class="btn small" data-toggle-u="${u.id}" data-active="${u.is_active ? "1" : "0"}">${esc(u.is_active ? t("users_disable") : t("users_enable"))}</button>
          <button type="button" class="btn small" data-reset-u="${u.id}">${esc(t("users_reset_pw"))}</button>
        </td>
      </tr>`).join("");
    $("#userRows").querySelectorAll("[data-toggle-u]").forEach((b) => {
      b.addEventListener("click", async () => {
        await api(`/api/users/${b.dataset.toggleU}`, { method: "PATCH", body: JSON.stringify({ is_active: b.dataset.active !== "1" }) });
        toast(t("users_status_ok"), "ok");
        loadUsersPage();
      });
    });
    $("#userRows").querySelectorAll("[data-reset-u]").forEach((b) => {
      b.addEventListener("click", async () => {
        const pw = prompt(t("users_reset_prompt"));
        if (!pw || pw.length < 8) return;
        await api(`/api/users/${b.dataset.resetU}`, { method: "PATCH", body: JSON.stringify({ reset_password: pw }) });
        toast(t("users_reset_ok"), "ok");
        loadUsersPage();
      });
    });
  }

  async function createUserSubmit(e) {
    e.preventDefault();
    const f = e.target;
    try {
      await api("/api/users", {
        method: "POST",
        body: JSON.stringify({
          username: f.username.value.trim(),
          display_name: f.display_name.value.trim(),
          password: f.password.value,
          role: f.role.value,
          must_change_password: true,
        }),
      });
      f.reset();
      toast(t("users_created_ok"), "ok");
      loadUsersPage();
    } catch (err) { toast(err.message, "err"); }
  }

  // ------------------------------------------------------------------ AI Rules (Admin)
  async function loadRulesPage() {
    try {
      const data = await api("/api/llm-rules");
      state.llmRules = data.rules || [];
      renderRuleChips();
      renderRules();
      if (state.promptPreviewOpen) await loadPromptPreview();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  function renderRuleChips() {
    const counts = { all: state.llmRules.length };
    state.llmRules.forEach((r) => {
      counts[r.category] = (counts[r.category] || 0) + 1;
    });
    const order = ["all", "doc_type", "vendor", "customer", "amounts", "dates", "general"];
    $("#ruleCatChips").innerHTML = order.map((cat) => `
      <button type="button" class="chip ${state.ruleCatFilter === cat ? "active" : ""}" data-rule-cat="${cat}">
        ${esc(t(RULE_CAT_KEYS[cat] || cat))} <span class="n">${counts[cat] || 0}</span>
      </button>`).join("");
    $("#ruleCatChips").querySelectorAll("[data-rule-cat]").forEach((b) => {
      b.addEventListener("click", () => {
        state.ruleCatFilter = b.dataset.ruleCat;
        renderRuleChips();
        renderRules();
      });
    });
  }

  function renderRules() {
    const filtered = state.llmRules.filter((r) => {
      if (state.ruleCatFilter !== "all" && r.category !== state.ruleCatFilter) return false;
      if (state.ruleScopeFilter && r.applies_to !== state.ruleScopeFilter) return false;
      return true;
    });
    const tbody = $("#ruleRows");
    if (!filtered.length) {
      tbody.innerHTML = `<tr><td colspan="8" class="center-pad">${esc(t("rules_empty"))}</td></tr>`;
      return;
    }
    tbody.innerHTML = filtered.map((r) => `
      <tr>
        <td><b>${esc(r.priority)}</b></td>
        <td>
          <b>${esc(r.name)}</b>
          ${r.is_system ? `<span class="sys-badge">${esc(t("rules_sys_badge"))}</span>` : ""}
        </td>
        <td>${esc(t(RULE_CAT_KEYS[r.category] || r.category))}</td>
        <td>${esc(t(RULE_SCOPE_KEYS[r.applies_to] || r.applies_to))}</td>
        <td class="rule-inst">${esc(r.instruction)}</td>
        <td>
          <input type="checkbox" data-toggle-rule="${r.id}" ${r.enabled ? "checked" : ""} aria-label="Toggle rule">
        </td>
        <td class="fs-13 muted">${esc(r.updated_by || "system")}<br>${esc(fmtTs(r.updated_at))}</td>
        <td>
          <div class="flex-gap">
            <button type="button" class="btn small" data-edit-rule="${r.id}">${ico("edit", "ico ico-xs")}<span>${esc(t("rules_edit_btn"))}</span></button>
            <button type="button" class="btn small red" data-del-rule="${r.id}">${ico("trash", "ico ico-xs")}<span>${esc(t("rules_del_btn"))}</span></button>
          </div>
        </td>
      </tr>`).join("");

    tbody.querySelectorAll("[data-toggle-rule]").forEach((cb) => {
      cb.addEventListener("change", async () => {
        const id = Number(cb.dataset.toggleRule);
        try {
          await api(`/api/llm-rules/${id}`, {
            method: "PATCH",
            body: JSON.stringify({ enabled: cb.checked }),
          });
          toast(cb.checked ? t("rules_enabled_toast") : t("rules_disabled_toast"), "ok");
          await loadRulesPage();
        } catch (err) {
          cb.checked = !cb.checked;
          toast(err.message, "err");
        }
      });
    });

    tbody.querySelectorAll("[data-edit-rule]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const rule = state.llmRules.find((x) => x.id === Number(btn.dataset.editRule));
        if (rule) openRuleModal(rule);
      });
    });

    tbody.querySelectorAll("[data-del-rule]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = Number(btn.dataset.delRule);
        const rule = state.llmRules.find((x) => x.id === id);
        if (!confirm(t("rules_del_confirm", { name: rule?.name || id }))) return;
        try {
          await api(`/api/llm-rules/${id}`, { method: "DELETE" });
          toast(t("rules_del_toast"), "ok");
          await loadRulesPage();
        } catch (err) {
          toast(err.message, "err");
        }
      });
    });
  }

  function openRuleModal(rule) {
    const isEdit = Boolean(rule);
    const wrap = document.createElement("div");
    wrap.className = "modal-bg";
    const catOpts = ["doc_type", "vendor", "customer", "amounts", "dates", "general"]
      .map((c) => `<option value="${c}" ${(rule?.category || "general") === c ? "selected" : ""}>${esc(t(RULE_CAT_KEYS[c]))}</option>`)
      .join("");
    const scopeOpts = ["both", "text", "vision"]
      .map((s) => `<option value="${s}" ${(rule?.applies_to || "both") === s ? "selected" : ""}>${esc(t(RULE_SCOPE_KEYS[s]))}</option>`)
      .join("");
    wrap.innerHTML = `
      <div class="dialog wide">
        <h3>${ico("sparkles", "ico ico-accent")}<span>${esc(isEdit ? t("rules_modal_edit", { id: rule.id }) : t("rules_modal_new"))}</span></h3>
        <form id="ruleModalForm">
          <div class="field">
            <label for="rfName">${esc(t("rules_f_name"))}</label>
            <input id="rfName" name="name" maxlength="120" required value="${esc(rule?.name || "")}" placeholder="${esc(t("rules_f_name_ph"))}">
          </div>
          <div class="grid-2">
            <div class="field">
              <label for="rfCat">${esc(t("rules_f_cat"))}</label>
              <select id="rfCat" name="category">${catOpts}</select>
            </div>
            <div class="field">
              <label for="rfScope">${esc(t("rules_f_scope"))}</label>
              <select id="rfScope" name="applies_to">${scopeOpts}</select>
            </div>
          </div>
          <div class="grid-2">
            <div class="field">
              <label for="rfPrio">${esc(t("rules_f_prio"))}</label>
              <input id="rfPrio" name="priority" type="number" min="0" max="9999" required value="${esc(rule?.priority ?? 100)}">
            </div>
            <div class="field">
              <label for="rfEnabled">${esc(t("rules_f_status"))}</label>
              <label class="flex-gap fs-13"><input id="rfEnabled" name="enabled" type="checkbox" ${rule?.enabled !== false ? "checked" : ""}> ${esc(t("rules_f_active_chk"))}</label>
            </div>
          </div>
          <div class="field">
            <label for="rfInst">${esc(t("rules_f_inst"))}</label>
            <textarea id="rfInst" name="instruction" class="tall" maxlength="2000" required placeholder="Extract ...">${esc(rule?.instruction || "")}</textarea>
          </div>
          <div class="flex-end">
            <button type="button" class="btn" id="rfCancel">${esc(t("cancel"))}</button>
            <button type="submit" class="btn primary">${isEdit ? ico("save", "ico ico-sm") : ico("plus", "ico ico-sm")}<span>${esc(isEdit ? t("rules_btn_save") : t("rules_btn_create"))}</span></button>
          </div>
        </form>
      </div>`;
    $("#modalRoot").appendChild(wrap);
    $("#rfName").focus();
    $("#rfCancel").addEventListener("click", () => wrap.remove());
    wrap.addEventListener("click", (e) => { if (e.target === wrap) wrap.remove(); });
    $("#ruleModalForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = {
        name: $("#rfName").value.trim(),
        category: $("#rfCat").value,
        applies_to: $("#rfScope").value,
        priority: parseInt($("#rfPrio").value, 10),
        enabled: $("#rfEnabled").checked,
        instruction: $("#rfInst").value.trim(),
      };
      try {
        if (isEdit) {
          await api(`/api/llm-rules/${rule.id}`, { method: "PATCH", body: JSON.stringify(payload) });
          toast(t("rules_updated_toast"), "ok");
        } else {
          await api("/api/llm-rules", { method: "POST", body: JSON.stringify(payload) });
          toast(t("rules_created_toast"), "ok");
        }
        wrap.remove();
        await loadRulesPage();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  }

  function exportRulesJson() {
    const a = document.createElement("a");
    a.href = "/api/llm-rules/export";
    document.body.appendChild(a);
    a.click();
    a.remove();
    toast(t("rules_export_toast"), "ok");
  }

  function openImportRulesModal() {
    const wrap = document.createElement("div");
    wrap.className = "modal-bg";
    wrap.innerHTML = `
      <div class="dialog wide">
        <h3>${ico("upload-cloud", "ico ico-accent")}<span>${esc(t("rules_imp_title"))}</span></h3>
        <div class="field">
          <label for="ruleImportFile">${esc(t("rules_imp_file"))}</label>
          <input id="ruleImportFile" type="file" accept=".json,application/json">
        </div>
        <div class="field">
          <label for="ruleImportJson">${esc(t("rules_imp_json"))}</label>
          <textarea id="ruleImportJson" class="tall ltr" placeholder='{"rules": [{"name": "...", "category": "general", "applies_to": "both", "priority": 70, "enabled": true, "instruction": "..."}]}'></textarea>
        </div>
        <div class="field">
          <label>${esc(t("rules_imp_mode"))}</label>
          <div class="flex-gap">
            <label class="fs-13"><input type="radio" name="impMode" value="merge" checked> <b>${esc(t("rules_imp_merge"))}</b>${esc(t("rules_imp_merge_desc"))}</label>
            <label class="fs-13"><input type="radio" name="impMode" value="replace"> <b>${esc(t("rules_imp_replace"))}</b>${esc(t("rules_imp_replace_desc"))}</label>
          </div>
        </div>
        <div id="impReplaceWarn" class="warn-box hidden">${ico("alert-triangle", "ico ico-sm ico-amber")}<span>${esc(t("rules_imp_warn"))}</span></div>
        <div class="flex-end">
          <button type="button" class="btn" id="riCancel">${esc(t("cancel"))}</button>
          <button type="button" class="btn primary" id="riSubmit">${ico("upload-cloud", "ico ico-sm")}<span>${esc(t("rules_imp_btn"))}</span></button>
        </div>
      </div>`;
    $("#modalRoot").appendChild(wrap);
    $("#riCancel").addEventListener("click", () => wrap.remove());
    wrap.addEventListener("click", (e) => { if (e.target === wrap) wrap.remove(); });
    wrap.querySelectorAll('input[name="impMode"]').forEach((r) => {
      r.addEventListener("change", () => {
        $("#impReplaceWarn").classList.toggle("hidden", r.value !== "replace" || !r.checked);
      });
    });
    $("#ruleImportFile").addEventListener("change", async (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      $("#ruleImportJson").value = await file.text();
    });
    $("#riSubmit").addEventListener("click", async () => {
      const raw = $("#ruleImportJson").value.trim();
      if (!raw) return toast(t("rules_imp_need_input"), "err");
      let parsed;
      try {
        parsed = JSON.parse(raw);
      } catch {
        return toast(t("rules_imp_bad_json"), "err");
      }
      const rulesArr = Array.isArray(parsed) ? parsed : parsed?.rules;
      if (!Array.isArray(rulesArr) || !rulesArr.length) {
        return toast(t("rules_imp_need_arr"), "err");
      }
      const mode = wrap.querySelector('input[name="impMode"]:checked')?.value || "merge";
      try {
        const res = await api("/api/llm-rules/import", {
          method: "POST",
          body: JSON.stringify({ mode, rules: rulesArr }),
        });
        wrap.remove();
        toast(t("rules_imp_done", { mode: res.mode, added: res.added, updated: res.updated, total: res.total }), "ok");
        await loadRulesPage();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  }

  function openRestoreDefaultsModal() {
    const wrap = document.createElement("div");
    wrap.className = "modal-bg";
    wrap.innerHTML = `
      <div class="dialog">
        <h3>${ico("rotate-ccw", "ico ico-accent")}<span>${esc(t("rules_rst_title"))}</span></h3>
        <p class="mt-0 muted">${esc(t("rules_rst_desc"))}</p>
        <div class="field">
          <label class="fs-13"><input type="radio" name="rstMode" value="merge" checked> ${esc(t("rules_rst_merge"))}</label>
        </div>
        <div class="field">
          <label class="fs-13"><input type="radio" name="rstMode" value="replace"> ${esc(t("rules_rst_replace"))}</label>
        </div>
        <div class="flex-end">
          <button type="button" class="btn" id="rstCancel">${esc(t("cancel"))}</button>
          <button type="button" class="btn primary" id="rstConfirm">${ico("rotate-ccw", "ico ico-sm")}<span>${esc(t("rules_rst_btn"))}</span></button>
        </div>
      </div>`;
    $("#modalRoot").appendChild(wrap);
    $("#rstCancel").addEventListener("click", () => wrap.remove());
    wrap.addEventListener("click", (e) => { if (e.target === wrap) wrap.remove(); });
    $("#rstConfirm").addEventListener("click", async () => {
      const replace = wrap.querySelector('input[name="rstMode"]:checked')?.value === "replace";
      try {
        const res = await api("/api/llm-rules/restore-defaults", {
          method: "POST",
          body: JSON.stringify({ replace }),
        });
        wrap.remove();
        toast(t("rules_rst_done", { inserted: res.inserted, total: res.total }), "ok");
        await loadRulesPage();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  }

  async function togglePromptPreview() {
    state.promptPreviewOpen = !state.promptPreviewOpen;
    $("#promptPreviewPanel").classList.toggle("hidden", !state.promptPreviewOpen);
    if (state.promptPreviewOpen) await loadPromptPreview();
  }

  async function loadPromptPreview() {
    const mode = $("#previewModeSelect").value || "text";
    try {
      const res = await api(`/api/llm-rules/preview?mode=${encodeURIComponent(mode)}`);
      const text = res.vision_user_prompt
        ? `${res.system_prompt}\n\n--- VISION USER PROMPT ---\n${res.vision_user_prompt}`
        : res.system_prompt;
      $("#promptPreviewText").textContent = text;
      $("#previewRuleCount").textContent = t("rules_prev_count", { n: res.active_rule_count });
    } catch (err) {
      toast(err.message, "err");
    }
  }

  // ------------------------------------------------------------------ System & Diagnostics
  async function loadSystemPage() {
    state.sysStatusCache = await api("/api/diagnostics/status");
    renderSystemPage(state.sysStatusCache);
  }

  function renderSystemPage(st) {
    const h = st.host || {};
    const bks = st.backups || [];
    const dbBks = bks.filter((b) => b.type !== "archive");
    const archBks = bks.filter((b) => b.type === "archive");
    const bkLine = dbBks.length
      ? t("sys_backups_latest", { name: dbBks[0].filename, kb: dbBks[0].size_kb, ts: fmtTs(dbBks[0].created_at) })
      : t("sys_backups_none");
    const archBkLine = archBks.length
      ? ` · ${t("sys_archive_backup_latest", { name: archBks[0].filename, kb: archBks[0].size_kb })}`
      : "";
    const stor = st.storage || {};
    const storLine = stor.backend
      ? `<br><b>${esc(t("sys_storage_lbl"))}</b> ${esc(t("sys_storage_val", {
          backend: stor.backend.toUpperCase(),
          files: stor.archive_files ?? 0,
          mb: stor.archive_mb ?? 0,
          free: stor.disk?.free_gb ?? "?",
          inbox: stor.inbox_files ?? 0,
        }))}${stor.inbox_stuck_files ? ` · <span class="badge-err">${esc(t("sys_inbox_stuck_warn", { n: stor.inbox_stuck_files }))}</span>` : ""}`
      : "";
    const gpuModels = st.ollama?.running_models || [];
    const gpuLine = gpuModels.length
      ? gpuModels.map((gm) => t("sys_gpu_val", { m: gm.name, pct: gm.gpu_pct ?? 0, vram: gm.vram_gb ?? 0, sz: gm.size_gb ?? 0 })).join(" | ")
      : t("sys_gpu_idle");
    const qTotal = (st.queue_depth?.queued ?? 0) + (st.queue_depth?.processing ?? 0);
    $("#sysVersions").innerHTML = `
      <b>${esc(t("sys_host_lbl"))}</b> ${esc(h.windows_caption || "Windows")} (Build ${esc(h.windows_build || "?")}) · ${esc(h.wsl_ubuntu || "WSL")} · CPU: ${esc(h.cpu || "")} (${esc(h.ram_gb || "?")} GB RAM)<br>
      <b>${esc(t("sys_comp_lbl"))}</b> Docker ${esc(st.docker_version || "?")} · PostgreSQL: ${esc((st.postgres_version || "").split(" on ")[0])} · n8n ${esc(st.n8n_version || "?")} · Ollama ${esc(st.ollama?.version || "?")} · Python ${esc(st.python_version || "?")} · ${esc(gpuLine)}<br>
      <b>${esc(t("sys_scale_lbl"))}</b> ${esc(t("sys_replicas_val", { n: st.api_replicas ?? 1, w: st.worker_replicas ?? 0, q: qTotal }))} · ${esc(bkLine)}${esc(archBkLine)}${storLine}
    `;
    $("#sysContainers").innerHTML = (st.containers || []).map((c) => `
      <div class="sys-card">
        <div class="name"><span>${esc(c.name)}</span>
          <span class="status ${c.state === "running" ? "s-ready" : "s-needs_review"}">${esc(c.health || c.state)}</span>
        </div>
        <div class="meta"><b>Image:</b> ${esc(c.image)}<br><b>Status:</b> ${esc(c.status)}</div>
      </div>`).join("");
  }

  function downloadDiagnostics() {
    const hours = $("#diagHours").value || "24";
    const a = document.createElement("a");
    a.href = `/api/diagnostics/bundle?hours=${encodeURIComponent(hours)}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    toast(t("sys_download_toast"), "ok");
  }

  function checkHashOpen() {
    const m = location.hash.match(/^#doc\/(\d+)$/);
    if (m && state.user && !state.user.must_change_password) openModal(Number(m[1]));
  }

  // ------------------------------------------------------------------ boot
  (async () => {
    ICONS.hydrate(document);
    bindGlobalControls();
    syncThemeAndLangUi(false);

    $("#loginForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      $("#loginErr").classList.add("hidden");
      try {
        const res = await api("/api/auth/login", {
          method: "POST",
          body: JSON.stringify({ username: $("#loginUser").value, password: $("#loginPass").value }),
        });
        $("#loginPass").value = "";
        await enterApp(res);
      } catch (err) {
        $("#loginErr").textContent = err.message;
        $("#loginErr").classList.remove("hidden");
      }
    });

    try {
      const me = await api("/api/auth/me");
      await enterApp(me);
    } catch {
      showLogin();
    }
  })();
})();
