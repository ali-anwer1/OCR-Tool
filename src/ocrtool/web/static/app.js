/**
 * Top-level controller for the offline ocrtool FastAPI workbench.
 */

import { ReviewPanel } from "/static/review.js";
import { DocumentViewer } from "/static/viewer.js";

const ACTIVE_STATUSES = new Set(["queued", "preprocessing", "extracting", "running_template"]);

class WorkbenchApp {
  constructor() {
    this.health = null;
    this.runs = [];
    this.activeRunId = null;
    this.activeRunPayload = null;
    this.docElements = null;
    this.pollTimer = null;
    this._healthTimer = null;
    this._loadToken = 0;
    this.lowConfThreshold = 0.80;
    this.activeMdTarget = "document";

    this.runSelectEl = document.getElementById("run-select");
    this.modelsPillEl = document.getElementById("models-pill");
    this.ollamaPillEl = document.getElementById("ollama-pill");
    this.progressBannerEl = document.getElementById("progress-banner");
    this.progressStatusEl = document.getElementById("progress-status");
    this.progressMsgEl = document.getElementById("progress-message");
    this.progressFillEl = document.getElementById("progress-bar-fill");

    this.runsDrawerEl = document.getElementById("runs-drawer");
    this.runsDrawerListEl = document.getElementById("runs-drawer-list");
    this.uploadDialogEl = document.getElementById("upload-dialog");
    this.uploadFormEl = document.getElementById("upload-form");
    this.uploadFileEl = document.getElementById("upload-file");
    this.uploadErrorEl = document.getElementById("upload-error");
    this.settingsDialogEl = document.getElementById("settings-dialog");
    this.settingsFormEl = document.getElementById("settings-form");
    this.settingsFeedbackEl = document.getElementById("settings-feedback");
    this.settings = {
      text_model: "qwen3.5:4b",
      vision_model: "qwen3.5:2b",
      default_mode: "document",
      phone_port: 8766,
      phone_session_minutes: 15,
      failed_models: {},
    };
    this.phoneDialogEl = document.getElementById("phone-dialog");
    this.phoneSession = null;
    this._phonePollTimer = null;
    this._phoneTickTimer = null;
    this._knownPhoneRunIds = new Set();
    this.toastEl = document.getElementById("toast");
    this._toastTimer = null;

    this.viewer = new DocumentViewer({
      onElementSelect: (el) => {
        this.review.highlightByElementId(el.id);
      },
    });

    this.review = new ReviewPanel({
      onRowFocus: (pageNo, elementIds) => {
        this.viewer.focusElements(pageNo, elementIds);
      },
      onRunTemplate: (tplName) => this.triggerTemplate(tplName),
      onAfterExport: async () => {
        if (!this.activeRunId) return;
        const runId = this.activeRunId;
        const resp = await fetch(`/api/runs/${encodeURIComponent(runId)}`);
        if (!resp.ok || this.activeRunId !== runId) return;
        const payload = await resp.json();
        if (this.activeRunId !== runId) return;
        this.activeRunPayload = payload;
        this._renderDownloads(payload.artifacts);
      },
      onTemplateChange: () => {
        if (this.activeRunPayload?.artifacts) {
          this._renderDownloads(this.activeRunPayload.artifacts);
        }
      },
      showToast: (msg) => this.showToast(msg),
    });

    this._bindTabs();
    this._bindUploadDialog();
    this._bindSettingsDialog();
    this._bindPhoneDialog();
    this._bindElementsTab();
    this._bindReportsTab();
    this._bindTopBar();
  }

  _attachDialogLightDismiss(dialog) {
    if (!dialog || "closedBy" in HTMLDialogElement.prototype) return;
    let pressedOutside = false;
    const isOutside = (e) => {
      const r = dialog.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    dialog.addEventListener("pointerdown", (e) => {
      pressedOutside = isOutside(e);
    });
    dialog.addEventListener("pointerup", (e) => {
      if (pressedOutside && isOutside(e)) dialog.close();
    });
  }

  showToast(message, { actionLabel = null, onAction = null } = {}) {
    this.toastEl.innerHTML = "";
    const msgSpan = document.createElement("span");
    msgSpan.textContent = message;
    this.toastEl.appendChild(msgSpan);
    if (actionLabel && typeof onAction === "function") {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-xs btn-primary";
      btn.textContent = actionLabel;
      btn.addEventListener("click", () => {
        this.toastEl.hidden = true;
        onAction();
      });
      this.toastEl.appendChild(btn);
    }
    this.toastEl.hidden = false;
    if (this._toastTimer) clearTimeout(this._toastTimer);
    this._toastTimer = setTimeout(() => {
      this.toastEl.hidden = true;
    }, actionLabel ? 6500 : 3200);
  }

  _bindTopBar() {
    this.runSelectEl.addEventListener("change", () => {
      const id = this.runSelectEl.value;
      if (id) this.loadRun(id);
    });

    document.getElementById("btn-runs-drawer").addEventListener("click", () => {
      this.runsDrawerEl.hidden = !this.runsDrawerEl.hidden;
    });
    document.getElementById("btn-close-drawer").addEventListener("click", () => {
      this.runsDrawerEl.hidden = true;
    });
  }

  _bindTabs() {
    const tabButtons = Array.from(document.querySelectorAll('.pane-tabs [role="tab"]'));
    const panels = {
      review: document.getElementById("tab-panel-review"),
      elements: document.getElementById("tab-panel-elements"),
      reports: document.getElementById("tab-panel-reports"),
    };

    const activateTab = (tabName) => {
      for (const btn of tabButtons) {
        const selected = btn.dataset.tab === tabName;
        btn.setAttribute("aria-selected", selected ? "true" : "false");
        btn.tabIndex = selected ? 0 : -1;
      }
      for (const [key, panel] of Object.entries(panels)) {
        panel.hidden = key !== tabName;
      }
      this.review.isActiveTab = tabName === "review";
      if (tabName === "reports" && this.activeRunId) {
        this.loadMarkdown(this.activeMdTarget);
      }
    };

    tabButtons.forEach((btn, idx) => {
      btn.addEventListener("click", () => activateTab(btn.dataset.tab));
      btn.addEventListener("keydown", (ev) => {
        if (ev.key === "ArrowRight" || ev.key === "ArrowLeft") {
          ev.preventDefault();
          const next =
            ev.key === "ArrowRight"
              ? (idx + 1) % tabButtons.length
              : (idx - 1 + tabButtons.length) % tabButtons.length;
          tabButtons[next].focus();
          activateTab(tabButtons[next].dataset.tab);
        }
      });
    });
  }

  _bindUploadDialog() {
    const dialog = this.uploadDialogEl;
    const dropzone = document.getElementById("dropzone");
    const fileNameEl = document.getElementById("selected-file-name");

    this._attachDialogLightDismiss(dialog);

    document.getElementById("btn-open-upload").addEventListener("click", () => {
      this.uploadErrorEl.hidden = true;
      const defaultMode = this.settings?.default_mode || "document";
      const modeRadio = this.uploadFormEl.querySelector(
        `input[name="mode"][value="${CSS.escape(defaultMode)}"]`
      );
      if (modeRadio) modeRadio.checked = true;
      dialog.showModal();
    });
    document.getElementById("btn-close-upload").addEventListener("click", () => dialog.close());
    document.getElementById("btn-cancel-upload").addEventListener("click", () => dialog.close());
    document.getElementById("btn-browse-file").addEventListener("click", () => {
      this.uploadFileEl.click();
    });

    const updateSelectedFile = () => {
      const f = this.uploadFileEl.files?.[0];
      fileNameEl.textContent = f ? `${f.name} (${Math.round(f.size / 1024)} KB)` : "No file selected";
    };

    this.uploadFileEl.addEventListener("change", updateSelectedFile);

    dropzone.addEventListener("dragover", (ev) => {
      ev.preventDefault();
      dropzone.classList.add("is-dragover");
    });
    dropzone.addEventListener("dragleave", () => dropzone.classList.remove("is-dragover"));
    dropzone.addEventListener("drop", (ev) => {
      ev.preventDefault();
      dropzone.classList.remove("is-dragover");
      if (ev.dataTransfer?.files?.length) {
        this.uploadFileEl.files = ev.dataTransfer.files;
        updateSelectedFile();
      }
    });

    this.uploadFormEl.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      this.uploadErrorEl.hidden = true;
      const file = this.uploadFileEl.files?.[0];
      if (!file) {
        this.uploadErrorEl.textContent = "Please choose a PNG, JPG, or PDF file.";
        this.uploadErrorEl.hidden = false;
        return;
      }

      const selectedMode =
        this.uploadFormEl.querySelector('input[name="mode"]:checked')?.value ||
        this.settings?.default_mode ||
        "document";
      const fd = new FormData();
      fd.append("file", file);
      fd.append("mode", selectedMode);
      fd.append("preprocess", this.uploadFormEl.elements.preprocess.checked ? "true" : "false");
      fd.append("force_ocr", this.uploadFormEl.elements.force_ocr.checked ? "true" : "false");
      fd.append("crops", this.uploadFormEl.elements.crops.checked ? "true" : "false");
      fd.append("pages", this.uploadFormEl.elements.pages.value.trim());
      fd.append("table_mode", this.uploadFormEl.elements.table_mode.value);
      fd.append("dpi", this.uploadFormEl.elements.dpi.value || "250");
      fd.append("template", this.uploadFormEl.elements.template.value);
      fd.append("think", this.uploadFormEl.elements.think.checked ? "true" : "false");

      const submitBtn = document.getElementById("btn-submit-upload");
      submitBtn.disabled = true;
      try {
        const resp = await fetch("/api/runs", { method: "POST", body: fd });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          throw new Error(err.detail || `Upload failed (${resp.status})`);
        }
        const job = await resp.json();
        dialog.close();
        this.uploadFormEl.reset();
        this.uploadFormEl.elements.preprocess.checked = true;
        fileNameEl.textContent = "No file selected";
        await this.refreshRuns(job.run_id);
        this.showToast(`Queued ${job.source_file}`);
      } catch (err) {
        this.uploadErrorEl.textContent = err.message;
        this.uploadErrorEl.hidden = false;
      } finally {
        submitBtn.disabled = false;
      }
    });
  }

  _bindSettingsDialog() {
    const dialog = this.settingsDialogEl;
    this._attachDialogLightDismiss(dialog);

    document.getElementById("btn-open-settings").addEventListener("click", async () => {
      this.settingsFeedbackEl.hidden = true;
      await this.loadSettings();
      this._populateSettingsSelects();
      dialog.showModal();
    });
    document.getElementById("btn-close-settings").addEventListener("click", () => dialog.close());
    document.getElementById("btn-cancel-settings").addEventListener("click", () => dialog.close());

    this.settingsFormEl.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      this.settingsFeedbackEl.hidden = true;
      const saveBtn = document.getElementById("btn-save-settings");
      saveBtn.disabled = true;
      try {
        const payload = {
          text_model: document.getElementById("settings-text-model").value,
          vision_model: document.getElementById("settings-vision-model").value,
          default_mode: document.getElementById("settings-default-mode").value,
          phone_port: Number(document.getElementById("settings-phone-port").value || 8766),
          phone_session_minutes: Number(document.getElementById("settings-phone-minutes").value || 15),
        };
        const resp = await fetch("/api/settings", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          throw new Error(data.detail || `Failed to save settings (${resp.status})`);
        }
        this.settings = {
          text_model: data.text_model,
          vision_model: data.vision_model,
          default_mode: data.default_mode,
          phone_port: data.phone_port ?? 8766,
          phone_session_minutes: data.phone_session_minutes ?? 15,
          failed_models: data.failed_models || {},
        };
        await this.loadHealth();
        if (data.warning) {
          this.settingsFeedbackEl.className = "alert-banner alert-warn";
          this.settingsFeedbackEl.textContent = data.warning;
          this.settingsFeedbackEl.hidden = false;
          this.showToast("Settings saved (Ollama offline)");
        } else {
          dialog.close();
          this.showToast("Settings saved");
        }
      } catch (err) {
        this.settingsFeedbackEl.className = "alert-banner alert-danger";
        this.settingsFeedbackEl.textContent = err.message;
        this.settingsFeedbackEl.hidden = false;
      } finally {
        saveBtn.disabled = false;
      }
    });
  }

  _populateSettingsSelects() {
    const textSel = document.getElementById("settings-text-model");
    const visionSel = document.getElementById("settings-vision-model");
    const modeSel = document.getElementById("settings-default-mode");

    const infoList = this.health?.ollama_model_info || [];
    const failed = { ...(this.settings?.failed_models || {}), ...(this.health?.failed_models || {}) };

    const formatOptionLabel = (info) => {
      const sizeStr = info.parameter_size ? ` (${info.parameter_size})` : "";
      const failStr = failed[info.name] ? " (failed to load last time)" : "";
      return `${info.name}${sizeStr}${failStr}`;
    };

    const hasCap = (info, cap) =>
      Array.isArray(info.capabilities) && info.capabilities.map((c) => String(c).toLowerCase()).includes(cap);

    const textCandidates = infoList.filter((m) => hasCap(m, "completion"));
    const visionCandidates = infoList.filter((m) => hasCap(m, "vision") && hasCap(m, "completion"));

    const fillSelect = (sel, items, currentVal) => {
      sel.innerHTML = "";
      const seen = new Set();
      for (const item of items) {
        seen.add(item.name);
        const opt = document.createElement("option");
        opt.value = item.name;
        opt.textContent = formatOptionLabel(item);
        sel.appendChild(opt);
      }
      if (currentVal && !seen.has(currentVal)) {
        const opt = document.createElement("option");
        opt.value = currentVal;
        const failStr = failed[currentVal] ? " (failed to load last time)" : "";
        opt.textContent = `${currentVal}${failStr}`;
        sel.appendChild(opt);
      }
      if (currentVal) sel.value = currentVal;
    };

    fillSelect(textSel, textCandidates, this.settings?.text_model || "qwen3.5:4b");
    fillSelect(visionSel, visionCandidates, this.settings?.vision_model || "qwen3.5:2b");
    modeSel.value = this.settings?.default_mode || "document";
    document.getElementById("settings-phone-port").value = String(this.settings?.phone_port || 8766);
    document.getElementById("settings-phone-minutes").value = String(
      this.settings?.phone_session_minutes || 15
    );
  }

  _bindPhoneDialog() {
    const dialog = this.phoneDialogEl;
    if (!dialog) return;
    this._attachDialogLightDismiss(dialog);

    const errEl = document.getElementById("phone-error");
    const modeSel = document.getElementById("phone-mode-select");
    const minSel = document.getElementById("phone-minutes-select");
    const netSel = document.getElementById("phone-network-select");

    const startOrRotate = async () => {
      errEl.hidden = true;
      try {
        const resp = await fetch("/api/phone/session", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            mode: modeSel.value || "photo",
            minutes: Number(minSel.value || 15),
            ip: netSel.value || null,
          }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) throw new Error(data.detail || "Could not start phone session");
        this._knownPhoneRunIds = new Set((data.uploads || []).map((u) => u.run_id));
        this._applyPhoneSession(data);
        this._ensurePhonePolling();
      } catch (err) {
        errEl.textContent = err.message;
        errEl.hidden = false;
      }
    };

    document.getElementById("btn-open-phone").addEventListener("click", async () => {
      errEl.hidden = true;
      minSel.value = String(this.settings?.phone_session_minutes || 15);
      dialog.showModal();
      const resp = await fetch("/api/phone/session").catch(() => null);
      const cur = resp && resp.ok ? await resp.json() : null;
      if (cur && cur.active) {
        modeSel.value = cur.mode || "photo";
        minSel.value = String(cur.minutes || 15);
        this._applyPhoneSession(cur);
        this._ensurePhonePolling();
      } else {
        modeSel.value = "photo";
        await startOrRotate();
      }
    });

    document.getElementById("btn-close-phone").addEventListener("click", () => dialog.close());
    document.getElementById("btn-phone-new").addEventListener("click", startOrRotate);
    modeSel.addEventListener("change", () => {
      if (this.phoneSession?.active) startOrRotate();
    });
    minSel.addEventListener("change", () => {
      if (this.phoneSession?.active) startOrRotate();
    });
    netSel.addEventListener("change", async () => {
      if (!this.phoneSession?.active) return;
      const ip = encodeURIComponent(netSel.value);
      const resp = await fetch(`/api/phone/session?ip=${ip}`).catch(() => null);
      if (resp && resp.ok) {
        this._applyPhoneSession(await resp.json());
      }
    });

    document.getElementById("btn-phone-stop").addEventListener("click", async () => {
      await fetch("/api/phone/session", { method: "DELETE" }).catch(() => null);
      this._stopPhonePolling();
      this._applyPhoneSession({ active: false, lan_ips: [], uploads: [] });
      dialog.close();
      this.showToast("Phone upload session stopped");
    });

    document.getElementById("btn-copy-phone-url").addEventListener("click", async () => {
      const urlInput = document.getElementById("phone-url-input");
      if (!urlInput.value) return;
      try {
        await navigator.clipboard.writeText(urlInput.value);
        this.showToast("Link copied");
      } catch {
        urlInput.select();
        document.execCommand("copy");
        this.showToast("Link selected");
      }
    });
  }

  _applyPhoneSession(data) {
    this.phoneSession = data;
    const qrPanel = document.getElementById("phone-qr-panel");
    const qrWrap = document.getElementById("phone-qr-wrap");
    const urlInput = document.getElementById("phone-url-input");
    const netWrap = document.getElementById("phone-network-wrap");
    const netSel = document.getElementById("phone-network-select");
    const countdownEl = document.getElementById("phone-countdown");
    const uploadsEl = document.getElementById("phone-uploads-list");

    const ips = data?.lan_ips || [];
    netSel.innerHTML = "";
    for (const ip of ips) {
      const opt = document.createElement("option");
      opt.value = ip;
      opt.textContent = ip;
      netSel.appendChild(opt);
    }
    if (data?.selected_ip) netSel.value = data.selected_ip;
    netWrap.hidden = ips.length <= 1;

    if (!data?.active) {
      qrPanel.hidden = true;
      qrWrap.innerHTML = "";
      urlInput.value = "";
      countdownEl.textContent = "";
    } else {
      qrPanel.hidden = false;
      qrWrap.innerHTML = "";
      if (data.qr_svg) {
        const doc = new DOMParser().parseFromString(data.qr_svg, "image/svg+xml");
        if (doc.documentElement && doc.documentElement.tagName.toLowerCase() === "svg") {
          qrWrap.appendChild(document.importNode(doc.documentElement, true));
        }
      }
      urlInput.value = data.url || "";
      const rem = Math.max(0, Number(data.remaining_sec || 0));
      const m = Math.floor(rem / 60);
      const s = rem % 60;
      countdownEl.textContent = `Expires in ${m}m ${s < 10 ? "0" : ""}${s}s · ${data.uploads_used || 0}/${data.max_uploads || 20} uploads`;
    }

    uploadsEl.innerHTML = "";
    const uploads = data?.uploads || [];
    if (!uploads.length) {
      const empty = document.createElement("span");
      empty.className = "muted-meta";
      empty.textContent = "Waiting for uploads from your phone…";
      uploadsEl.appendChild(empty);
    } else {
      for (const u of uploads) {
        const row = document.createElement("div");
        row.className = "phone-upload-row";
        const info = document.createElement("span");
        info.textContent = `${u.filename} (${u.status})`;
        const openBtn = document.createElement("button");
        openBtn.type = "button";
        openBtn.className = "btn btn-xs btn-primary";
        openBtn.textContent = "Open";
        openBtn.addEventListener("click", () => {
          this.phoneDialogEl.close();
          this.loadRun(u.run_id);
        });
        row.appendChild(info);
        row.appendChild(openBtn);
        uploadsEl.appendChild(row);
      }
    }
  }

  _ensurePhonePolling() {
    if (!this._phonePollTimer) {
      this._phonePollTimer = setInterval(() => this._pollPhoneSession(), 3000);
    }
    if (!this._phoneTickTimer) {
      this._phoneTickTimer = setInterval(() => {
        if (!this.phoneSession?.active) return;
        this.phoneSession.remaining_sec = Math.max(0, Number(this.phoneSession.remaining_sec || 0) - 1);
        const rem = this.phoneSession.remaining_sec;
        const m = Math.floor(rem / 60);
        const s = rem % 60;
        const countdownEl = document.getElementById("phone-countdown");
        if (countdownEl) {
          countdownEl.textContent = `Expires in ${m}m ${s < 10 ? "0" : ""}${s}s · ${this.phoneSession.uploads_used || 0}/${this.phoneSession.max_uploads || 20} uploads`;
        }
        if (rem <= 0) this._pollPhoneSession();
      }, 1000);
    }
  }

  _stopPhonePolling() {
    if (this._phonePollTimer) {
      clearInterval(this._phonePollTimer);
      this._phonePollTimer = null;
    }
    if (this._phoneTickTimer) {
      clearInterval(this._phoneTickTimer);
      this._phoneTickTimer = null;
    }
  }

  async _pollPhoneSession() {
    try {
      const resp = await fetch("/api/phone/session");
      if (!resp.ok) return;
      const data = await resp.json();
      if (!data.active) {
        this._stopPhonePolling();
        this._applyPhoneSession(data);
        return;
      }
      const newUploads = [];
      for (const u of data.uploads || []) {
        if (!this._knownPhoneRunIds.has(u.run_id)) {
          this._knownPhoneRunIds.add(u.run_id);
          newUploads.push(u);
        }
      }
      this._applyPhoneSession(data);
      if (newUploads.length > 0) {
        const latest = newUploads[newUploads.length - 1];
        await this.refreshRuns();
        this.showToast("New photo from phone", {
          actionLabel: "Open",
          onAction: () => this.loadRun(latest.run_id),
        });
      }
    } catch {
      // ignore transient poll error
    }
  }

  async loadSettings() {
    try {
      const resp = await fetch("/api/settings");
      if (resp.ok) {
        this.settings = await resp.json();
      }
    } catch {
      // keep existing settings fallback
    }
  }

  _bindElementsTab() {
    const rerender = () => this._renderElementsTable();
    document.getElementById("el-search").addEventListener("input", rerender);
    document.getElementById("el-filter-page").addEventListener("change", rerender);
    document.getElementById("el-filter-type").addEventListener("change", rerender);
    document.getElementById("el-filter-lowconf").addEventListener("change", rerender);
    document.getElementById("el-filter-hw").addEventListener("change", rerender);
  }

  _bindReportsTab() {
    const docBtn = document.getElementById("btn-md-doc");
    const repBtn = document.getElementById("btn-md-report");
    docBtn.addEventListener("click", () => {
      this.activeMdTarget = "document";
      docBtn.classList.add("active");
      repBtn.classList.remove("active");
      this.loadMarkdown("document");
    });
    repBtn.addEventListener("click", () => {
      const tpl = this.review.activeTemplate || "compliance_matrix";
      this.activeMdTarget = `${tpl}_report`;
      repBtn.classList.add("active");
      docBtn.classList.remove("active");
      this.loadMarkdown(this.activeMdTarget);
    });
  }

  async init() {
    await Promise.all([this.loadSettings(), this.loadHealth()]);
    await this.refreshRuns();
    const psResp = await fetch("/api/phone/session").catch(() => null);
    if (psResp && psResp.ok) {
      const ps = await psResp.json();
      if (ps.active) {
        this._knownPhoneRunIds = new Set((ps.uploads || []).map((u) => u.run_id));
        this._applyPhoneSession(ps);
        this._ensurePhonePolling();
      }
    }
  }

  async loadHealth() {
    if (this._healthTimer) {
      clearTimeout(this._healthTimer);
      this._healthTimer = null;
    }
    try {
      const resp = await fetch("/api/health");
      this.health = await resp.json();
      const threshold = Number(this.health.low_conf_threshold ?? 0.80);
      this.lowConfThreshold = Number.isFinite(threshold) ? threshold : 0.80;
      this.viewer.setLowConfThreshold(this.lowConfThreshold);
      this.review.setHealth(this.health);

      const thLabel = this.lowConfThreshold.toFixed(2);
      const optLow = document.getElementById("opt-overlay-lowconf");
      if (optLow) optLow.textContent = `Low Conf (< ${thLabel})`;
      const lblLow = document.getElementById("lbl-filter-lowconf");
      if (lblLow) lblLow.textContent = `Low Conf (< ${thLabel})`;

      const warmup = this.health.warmup || {};
      if (!this.health.models_ok) {
        this.modelsPillEl.className = "status-pill status-err";
        this.modelsPillEl.textContent = "Models: Missing";
      } else if (warmup.ocr === "loading") {
        this.modelsPillEl.className = "status-pill status-warn";
        this.modelsPillEl.textContent = "Models: Loading models\u2026";
      } else if (warmup.ocr === "failed") {
        this.modelsPillEl.className = "status-pill status-err";
        this.modelsPillEl.textContent = "Models: Load failed";
      } else {
        this.modelsPillEl.className = "status-pill status-ok";
        this.modelsPillEl.textContent = "Models: Ready";
      }

      if (warmup.ocr === "loading" || warmup.vision_model === "loading") {
        this._healthTimer = setTimeout(() => this.loadHealth(), 1500);
      }

      if (this.health.ollama_ok) {
        this.ollamaPillEl.className = "status-pill status-ok";
        const count = (this.health.ollama_models || []).length;
        this.ollamaPillEl.textContent = `Ollama: Online (${count} model${count === 1 ? "" : "s"})`;
      } else {
        this.ollamaPillEl.className = "status-pill status-warn";
        this.ollamaPillEl.textContent = "Ollama: Offline (OCR-only)";
      }

      const tplSelect = document.getElementById("upload-template-select");
      tplSelect.innerHTML = '<option value="">OCR extraction only</option>';
      for (const tpl of this.health.templates || []) {
        const opt = document.createElement("option");
        opt.value = tpl.name;
        opt.textContent = tpl.display_name;
        tplSelect.appendChild(opt);
      }

      this._updateProgressBanner(this.activeRunPayload?.job);
    } catch {
      this.modelsPillEl.className = "status-pill status-err";
      this.modelsPillEl.textContent = "Server unreachable";
    }
  }

  async refreshRuns(selectRunId = null) {
    const resp = await fetch("/api/runs");
    const data = await resp.json();
    this.runs = data.runs || [];

    this.runSelectEl.innerHTML = "";
    this.runsDrawerListEl.innerHTML = "";

    if (!this.runs.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "No runs yet — upload a document";
      this.runSelectEl.appendChild(opt);
      this.viewer.clear();
      await this.review.setRun(null, null);
      return;
    }

    for (const r of this.runs) {
      const opt = document.createElement("option");
      opt.value = r.run_id;
      opt.textContent = `${r.source_file} [${r.status}]${r.is_external ? " (open)" : ""}`;
      this.runSelectEl.appendChild(opt);

      const card = document.createElement("button");
      card.type = "button";
      card.dataset.runId = r.run_id;
      card.className = `run-card${r.run_id === this.activeRunId ? " active" : ""}`;
      const title = document.createElement("div");
      title.innerHTML = "<strong></strong>";
      title.querySelector("strong").textContent = r.source_file;
      const meta = document.createElement("div");
      meta.className = "muted-meta";
      const localTs = r.created_at ? new Date(r.created_at).toLocaleString() : "";
      meta.textContent = `${r.run_id} · ${r.status} · ${r.page_count}p / ${r.element_count} el${localTs ? ` · ${localTs}` : ""}`;
      card.appendChild(title);
      card.appendChild(meta);
      card.addEventListener("click", () => {
        this.runsDrawerEl.hidden = true;
        this.loadRun(r.run_id);
      });
      this.runsDrawerListEl.appendChild(card);
    }

    const targetId =
      selectRunId ||
      (this.activeRunId && this.runs.some((r) => r.run_id === this.activeRunId)
        ? this.activeRunId
        : null) ||
      data.default_run_id ||
      this.runs[0].run_id;

    this.runSelectEl.value = targetId;
    await this.loadRun(targetId);
  }

  _syncRunOptionLabel(job) {
    if (!job || !job.run_id) return;
    const label = `${job.source_file} [${job.status}]${job.is_external ? " (open)" : ""}`;
    for (const opt of Array.from(this.runSelectEl.options)) {
      if (opt.value === job.run_id) {
        opt.textContent = label;
        break;
      }
    }
    const existing = this.runs.find((r) => r.run_id === job.run_id);
    if (existing) {
      existing.status = job.status;
      existing.source_file = job.source_file;
      existing.templates_run = job.templates_run;
    }
    const card = this.runsDrawerListEl.querySelector(`button[data-run-id="${CSS.escape(job.run_id)}"]`);
    if (card) {
      const strong = card.querySelector("strong");
      if (strong) strong.textContent = job.source_file;
      const meta = card.querySelector(".muted-meta");
      if (meta && existing) {
        meta.textContent = `${job.run_id} · ${job.status} · ${existing.page_count ?? 0}p / ${existing.element_count ?? 0} el`;
      }
    }
  }

  async _refreshElementsForRun(runId, token, payload, { preserveView = false } = {}) {
    if (payload.artifacts?.elements) {
      const elResp = await fetch(`/api/runs/${encodeURIComponent(runId)}/elements`);
      if (token !== this._loadToken || this.activeRunId !== runId) return;
      if (elResp.ok) {
        const docElements = await elResp.json();
        if (token !== this._loadToken || this.activeRunId !== runId) return;
        this.docElements = docElements;
        if (preserveView && this.viewer.runId === runId && this.viewer.pages.length > 0) {
          this.viewer.updateElements(this.docElements, payload.artifacts.has_source_pages);
        } else {
          this.viewer.setRun(runId, this.docElements, payload.artifacts.has_source_pages);
        }
        this._populateElementFilters();
        this._renderElementsTable();
      }
    } else if (!preserveView) {
      this.docElements = null;
      this.viewer.clear();
      this._renderElementsTable();
    }
  }

  async loadRun(runId, { preserveSelection = false } = {}) {
    if (this.pollTimer) {
      clearTimeout(this.pollTimer);
      this.pollTimer = null;
    }
    const token = ++this._loadToken;
    this.activeRunId = runId;
    this.runSelectEl.value = runId;

    const resp = await fetch(`/api/runs/${encodeURIComponent(runId)}`);
    if (token !== this._loadToken || this.activeRunId !== runId) return;
    if (!resp.ok) {
      this.showToast("Failed to load run");
      return;
    }
    const payload = await resp.json();
    if (token !== this._loadToken || this.activeRunId !== runId) return;

    this.activeRunPayload = payload;
    this._updateProgressBanner(payload.job);
    this._syncRunOptionLabel(payload.job);

    await this._refreshElementsForRun(runId, token, payload, { preserveView: preserveSelection });
    if (token !== this._loadToken || this.activeRunId !== runId) return;

    const hasElements = Boolean(payload.artifacts?.elements);
    if (preserveSelection) {
      await this.review.onRunFinished(payload.job, { hasElements });
    } else {
      await this.review.setRun(runId, payload.job, { hasElements });
    }
    if (token !== this._loadToken || this.activeRunId !== runId) return;

    this._renderDownloads(payload.artifacts);

    if (ACTIVE_STATUSES.has(payload.job.status)) {
      this.pollTimer = setTimeout(() => this.pollRunStatus(runId, token), 750);
    }
  }

  async pollRunStatus(runId, token) {
    if (token !== this._loadToken || this.activeRunId !== runId) return;
    let payload;
    try {
      const resp = await fetch(`/api/runs/${encodeURIComponent(runId)}`);
      if (token !== this._loadToken || this.activeRunId !== runId) return;
      if (!resp.ok) {
        this.pollTimer = setTimeout(() => this.pollRunStatus(runId, token), 1500);
        return;
      }
      payload = await resp.json();
    } catch {
      if (token === this._loadToken && this.activeRunId === runId) {
        this.pollTimer = setTimeout(() => this.pollRunStatus(runId, token), 1500);
      }
      return;
    }
    if (token !== this._loadToken || this.activeRunId !== runId) return;

    this.activeRunPayload = payload;
    this._updateProgressBanner(payload.job);
    this._syncRunOptionLabel(payload.job);
    const hasElements = Boolean(payload.artifacts?.elements);
    this.review.setJobStatus(payload.job, { hasElements });

    if (ACTIVE_STATUSES.has(payload.job.status)) {
      this.pollTimer = setTimeout(() => this.pollRunStatus(runId, token), 750);
      return;
    }

    // Status transitioned to done or failed: refresh elements/template once without losing focus/edit
    this.pollTimer = null;
    await this._refreshElementsForRun(runId, token, payload, { preserveView: true });
    if (token !== this._loadToken || this.activeRunId !== runId) return;
    await this.review.onRunFinished(payload.job, { hasElements });
    if (token !== this._loadToken || this.activeRunId !== runId) return;
    this._renderDownloads(payload.artifacts);
  }

  _updateProgressBanner(job) {
    const warmingUp = this.health?.warmup?.ocr === "loading";
    if (job && (ACTIVE_STATUSES.has(job.status) || job.status === "failed")) {
      this.progressBannerEl.hidden = false;
      this.progressBannerEl.classList.toggle("is-failed", job.status === "failed");
      this.progressStatusEl.textContent = job.status.toUpperCase();
      this.progressMsgEl.textContent =
        warmingUp && ACTIVE_STATUSES.has(job.status)
          ? "Preparing models (first run only)\u2026"
          : job.stage_message || job.error || "";
      const total = job.progress?.total || 0;
      const cur = job.progress?.current || 0;
      const pct =
        job.status === "failed"
          ? 100
          : total > 0
            ? Math.max(10, Math.min(100, Math.round((cur / total) * 100)))
            : 35;
      this.progressFillEl.style.width = `${pct}%`;
    } else if (warmingUp) {
      this.progressBannerEl.hidden = false;
      this.progressBannerEl.classList.remove("is-failed");
      this.progressStatusEl.textContent = "WARMING UP";
      this.progressMsgEl.textContent = "Preparing models (first run only)\u2026";
      this.progressFillEl.style.width = "35%";
    } else {
      this.progressBannerEl.hidden = true;
    }
  }

  async triggerTemplate(tplName) {
    if (!this.activeRunId) return;
    const targetRunId = this.activeRunId;
    const opts = this.activeRunPayload?.job?.options || {};
    const resp = await fetch(
      `/api/runs/${encodeURIComponent(targetRunId)}/templates/${encodeURIComponent(tplName)}`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          think: Boolean(opts.think),
          crops: Boolean(opts.crops),
          low_conf_threshold: this.lowConfThreshold,
        }),
      }
    );
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      this.showToast(err.detail || "Failed to queue template");
      return;
    }
    const job = await resp.json();
    if (this.activeRunId !== targetRunId) return;
    this.showToast(`Queued template: ${tplName}`);
    if (this.activeRunPayload) {
      this.activeRunPayload.job = job;
    }
    this._updateProgressBanner(job);
    this._syncRunOptionLabel(job);
    this.review.setJobStatus(job);
    if (this.pollTimer) {
      clearTimeout(this.pollTimer);
    }
    const token = this._loadToken;
    this.pollTimer = setTimeout(() => this.pollRunStatus(targetRunId, token), 750);
  }

  _populateElementFilters() {
    const pageSel = document.getElementById("el-filter-page");
    const typeSel = document.getElementById("el-filter-type");
    pageSel.innerHTML = '<option value="all">All Pages</option>';
    typeSel.innerHTML = '<option value="all">All Types</option>';
    if (!this.docElements) return;

    for (const pg of this.docElements.pages || []) {
      const opt = document.createElement("option");
      opt.value = String(pg.page);
      opt.textContent = `Page ${pg.page}`;
      pageSel.appendChild(opt);
    }

    const types = Array.from(new Set((this.docElements.elements || []).map((e) => e.type))).sort();
    for (const t of types) {
      const opt = document.createElement("option");
      opt.value = t;
      opt.textContent = t;
      typeSel.appendChild(opt);
    }
  }

  _renderElementsTable() {
    const tbody = document.getElementById("elements-tbody");
    const countEl = document.getElementById("elements-count");
    tbody.innerHTML = "";
    const elements = this.docElements?.elements || [];

    const query = document.getElementById("el-search").value.trim().toLowerCase();
    const pageFilter = document.getElementById("el-filter-page").value;
    const typeFilter = document.getElementById("el-filter-type").value;
    const lowConfOnly = document.getElementById("el-filter-lowconf").checked;
    const hwOnly = document.getElementById("el-filter-hw").checked;

    const filtered = elements.filter((el) => {
      if (pageFilter !== "all" && String(el.page) !== pageFilter) return false;
      if (typeFilter !== "all" && el.type !== typeFilter) return false;
      if (lowConfOnly && !(el.ocr_confidence !== null && el.ocr_confidence < this.lowConfThreshold)) return false;
      if (hwOnly && !(el.is_handwritten || el.type === "handwritten_text")) return false;
      if (
        query &&
        !el.id.toLowerCase().includes(query) &&
        !el.text.toLowerCase().includes(query)
      ) {
        return false;
      }
      return true;
    });

    countEl.textContent = `${filtered.length} of ${elements.length} elements`;

    for (const el of filtered) {
      const tr = document.createElement("tr");
      tr.addEventListener("click", () => {
        this.viewer.selectElement(el, { notify: false });
      });

      const confStr =
        el.ocr_confidence !== null && el.ocr_confidence !== undefined
          ? el.ocr_confidence.toFixed(3)
          : "N/A";

      for (const val of [el.id, String(el.page), el.type, confStr, el.text_source, el.text]) {
        const td = document.createElement("td");
        td.textContent = val;
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
  }

  _renderDownloads(artifacts) {
    const panel = document.getElementById("downloads-panel");
    panel.innerHTML = "";
    if (!this.activeRunId || !artifacts) return;

    const addLink = (label, relPath, primary = false) => {
      const a = document.createElement("a");
      a.className = `btn btn-xs ${primary ? "btn-primary" : "btn-secondary"}`;
      a.href = `/api/runs/${encodeURIComponent(this.activeRunId)}/files/${relPath}`;
      a.download = relPath.split("/").pop();
      a.textContent = label;
      panel.appendChild(a);
    };

    const tpl = this.review.activeTemplate;
    const tplFiles = artifacts.templates?.[tpl] || {};
    if (tplFiles.reviewed_xlsx) addLink(`Reviewed Excel (${tpl})`, tplFiles.reviewed_xlsx, true);
    if (tplFiles.reviewed_csv) addLink(`Reviewed CSV (${tpl})`, tplFiles.reviewed_csv);
    if (tplFiles.xlsx) addLink(`Raw Excel (${tpl})`, tplFiles.xlsx);
    if (tplFiles.csv) addLink(`Raw CSV (${tpl})`, tplFiles.csv);
    if (artifacts.docx) addLink("Word (.docx)", artifacts.docx);
    if (artifacts.markdown) addLink("Markdown (.md)", artifacts.markdown);
    if (artifacts.elements) addLink("elements.json", artifacts.elements);
  }

  async loadMarkdown(docName) {
    const previewEl = document.getElementById("markdown-preview");
    const bannerEl = document.getElementById("incomplete-banner");
    bannerEl.hidden = true;
    if (!this.activeRunId) return;
    const targetRunId = this.activeRunId;

    const resp = await fetch(
      `/api/runs/${encodeURIComponent(targetRunId)}/markdown/${encodeURIComponent(docName)}`
    );
    if (this.activeRunId !== targetRunId) return;
    if (!resp.ok) {
      previewEl.innerHTML = '<p class="muted-meta">Markdown document not available yet.</p>';
      return;
    }
    const data = await resp.json();
    if (this.activeRunId !== targetRunId) return;
    bannerEl.hidden = !data.incomplete;
    // Server renders via markdown-it-py with html=False (raw HTML escaped)
    previewEl.innerHTML = data.html;
  }
}

window.addEventListener("DOMContentLoaded", () => {
  const app = new WorkbenchApp();
  app.init();
});
