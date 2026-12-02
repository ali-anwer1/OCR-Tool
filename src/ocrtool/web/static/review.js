/**
 * Tabbed Human-in-the-Loop template review panel with inline editing,
 * bidirectional bbox sync, keyboard shortcuts, and audited Excel/CSV export.
 */

const ACTIVE_STATUSES = new Set(["queued", "preprocessing", "extracting", "running_template"]);

export class ReviewPanel {
  constructor({ onRowFocus, onRunTemplate, onAfterExport, onTemplateChange, showToast }) {
    this.onRowFocus = onRowFocus;
    this.onRunTemplate = onRunTemplate;
    this.onAfterExport = onAfterExport;
    this.onTemplateChange = onTemplateChange;
    this.showToast = showToast;

    this.rootEl = document.getElementById("review-root");
    this.runId = null;
    this.job = null;
    this.hasElements = false;
    this.health = null;
    this.activeTemplate = "compliance_matrix";
    this.templateData = null;
    this.filterMode = "all";
    this.focusedRowIndex = null;
    this.editingRowIndex = null;
    this.matchedElementId = null;
    this.isActiveTab = true;
    this._loadToken = 0;

    this._bindKeyboardShortcuts();
  }

  _bindKeyboardShortcuts() {
    document.addEventListener("keydown", (ev) => {
      if (!this.isActiveTab || !this.templateData) return;
      const openDialog = document.querySelector("dialog[open]");
      if (openDialog) return;

      const activeTag = document.activeElement?.tagName || "";
      const isTyping = activeTag === "INPUT" || activeTag === "TEXTAREA" || activeTag === "SELECT";

      if (ev.key === "Escape") {
        if (this.editingRowIndex !== null) {
          ev.preventDefault();
          this.editingRowIndex = null;
          this.render();
        }
        return;
      }

      if (isTyping || ev.ctrlKey || ev.metaKey || ev.altKey) return;

      const visible = this._filteredRecords();
      if (!visible.length) return;

      if (ev.key === "j" || ev.key === "k") {
        ev.preventDefault();
        const curIdx = visible.findIndex((r) => r.row_index === this.focusedRowIndex);
        let nextIdx = 0;
        if (curIdx >= 0) {
          nextIdx =
            ev.key === "j"
              ? Math.min(visible.length - 1, curIdx + 1)
              : Math.max(0, curIdx - 1);
        }
        this.focusRow(visible[nextIdx].row_index, { scroll: true });
      } else if (ev.key === "a" && this.focusedRowIndex !== null) {
        ev.preventDefault();
        this.patchReview(this.focusedRowIndex, { review_status: "approved" });
      } else if (ev.key === "r" && this.focusedRowIndex !== null) {
        ev.preventDefault();
        this.patchReview(this.focusedRowIndex, { review_status: "rejected" });
      } else if (ev.key === "e" && this.focusedRowIndex !== null) {
        ev.preventDefault();
        this.editingRowIndex =
          this.editingRowIndex === this.focusedRowIndex ? null : this.focusedRowIndex;
        this.render();
      }
    });
  }

  setHealth(health) {
    this.health = health;
  }

  async setRun(runId, job, { hasElements = false } = {}) {
    this.runId = runId;
    this.job = job;
    this.hasElements = Boolean(hasElements);
    this.focusedRowIndex = null;
    this.editingRowIndex = null;
    this.matchedElementId = null;

    const ran = job?.templates_run || [];
    if (ran.length && !ran.includes(this.activeTemplate)) {
      this.activeTemplate = ran[0];
    }
    await this.loadActiveTemplate();
  }

  _syncRunButtonState(btn) {
    if (!btn) return;
    const ranSet = new Set(this.job?.templates_run || []);
    btn.textContent = ranSet.has(this.activeTemplate) ? "Re-run Template" : "Run Template";
    const isBusy = ACTIVE_STATUSES.has(this.job?.status);
    const elementsReady = this.hasElements || this.job?.status === "done" || ranSet.size > 0;
    const ollamaOk = Boolean(this.health?.ollama_ok);
    if (isBusy) {
      btn.disabled = true;
      btn.title = "A job is currently running on this document";
    } else if (!elementsReady) {
      btn.disabled = true;
      btn.title = "Wait for OCR extraction to finish first";
    } else if (!ollamaOk) {
      btn.disabled = true;
      btn.title = "Ollama is offline on 127.0.0.1:11434";
    } else {
      btn.disabled = false;
      btn.title = "";
    }
  }

  setJobStatus(job, { hasElements } = {}) {
    this.job = job;
    if (hasElements !== undefined) {
      this.hasElements = Boolean(hasElements);
    }
    const btn = this.rootEl.querySelector("#btn-run-template");
    this._syncRunButtonState(btn);
  }

  async onRunFinished(job, { hasElements = false } = {}) {
    this.job = job;
    this.hasElements = Boolean(hasElements);
    if (!this.runId) {
      this.render();
      return;
    }

    const token = ++this._loadToken;
    const targetRun = this.runId;
    const targetTpl = this.activeTemplate;

    const prevRecs = this.templateData?.records || [];
    const prevFocusedFp =
      prevRecs.find((r) => r.row_index === this.focusedRowIndex)?.fingerprint || null;

    let draft = null;
    if (this.editingRowIndex !== null) {
      const editRec = prevRecs.find((r) => r.row_index === this.editingRowIndex);
      const card = this.rootEl.querySelector("#review-detail-card");
      if (card) {
        const fields = {};
        for (const inp of card.querySelectorAll("input[data-field-key]")) {
          fields[inp.dataset.fieldKey] = inp.value;
        }
        const noteEl = card.querySelector("#reviewer-note-input");
        const activeEl = document.activeElement;
        let activeKey = null;
        let activeId = null;
        let selStart = null;
        let selEnd = null;
        if (activeEl && card.contains(activeEl) && activeEl.tagName === "INPUT") {
          activeKey = activeEl.dataset?.fieldKey || null;
          activeId = activeEl.id || null;
          selStart = activeEl.selectionStart;
          selEnd = activeEl.selectionEnd;
        }
        draft = {
          rowIndex: this.editingRowIndex,
          fingerprint: editRec?.fingerprint || null,
          fields,
          note: noteEl ? noteEl.value : null,
          activeKey,
          activeId,
          selStart,
          selEnd,
        };
      }
    }

    let nextData = null;
    const ranSet = new Set(job?.templates_run || []);
    if (ranSet.has(targetTpl)) {
      try {
        const resp = await fetch(
          `/api/runs/${encodeURIComponent(targetRun)}/templates/${encodeURIComponent(targetTpl)}`
        );
        if (resp.ok) {
          nextData = await resp.json();
        }
      } catch {
        nextData = null;
      }
    }

    if (token !== this._loadToken || this.runId !== targetRun || this.activeTemplate !== targetTpl) {
      return;
    }

    this.templateData = nextData;
    const recs = nextData?.records || [];
    if (prevFocusedFp) {
      const match = recs.find((r) => r.fingerprint === prevFocusedFp);
      this.focusedRowIndex = match
        ? match.row_index
        : recs.some((r) => r.row_index === this.focusedRowIndex)
          ? this.focusedRowIndex
          : recs[0]?.row_index ?? null;
    } else if (recs.length && !recs.some((r) => r.row_index === this.focusedRowIndex)) {
      this.focusedRowIndex = recs[0].row_index;
    }

    let matchedDraftRow = null;
    if (draft) {
      const editMatch = draft.fingerprint
        ? recs.find((r) => r.fingerprint === draft.fingerprint)
        : recs.find((r) => r.row_index === draft.rowIndex);
      if (editMatch) {
        this.editingRowIndex = editMatch.row_index;
        matchedDraftRow = editMatch.row_index;
      } else {
        this.editingRowIndex = null;
      }
    }

    this.render();

    if (draft && matchedDraftRow !== null) {
      const card = this.rootEl.querySelector("#review-detail-card");
      if (card) {
        for (const [k, v] of Object.entries(draft.fields)) {
          const inp = card.querySelector(`input[data-field-key="${CSS.escape(k)}"]`);
          if (inp) inp.value = v;
        }
        const noteEl = card.querySelector("#reviewer-note-input");
        if (noteEl && draft.note !== null) {
          noteEl.value = draft.note;
        }
        let targetInp = null;
        if (draft.activeKey) {
          targetInp = card.querySelector(`input[data-field-key="${CSS.escape(draft.activeKey)}"]`);
        } else if (draft.activeId) {
          targetInp = card.querySelector(`#${CSS.escape(draft.activeId)}`);
        }
        if (targetInp) {
          targetInp.focus();
          if (draft.selStart !== null && draft.selEnd !== null) {
            try {
              targetInp.setSelectionRange(draft.selStart, draft.selEnd);
            } catch {
              // ignore non-selectable input types
            }
          }
        }
      }
    }
  }

  async selectTemplate(tplName) {
    this.activeTemplate = tplName;
    this.focusedRowIndex = null;
    this.editingRowIndex = null;
    await this.loadActiveTemplate();
    if (typeof this.onTemplateChange === "function") {
      this.onTemplateChange(tplName);
    }
  }

  async loadActiveTemplate() {
    const token = ++this._loadToken;
    const targetRun = this.runId;
    const targetTpl = this.activeTemplate;
    this.templateData = null;
    const ranSet = new Set(this.job?.templates_run || []);
    if (!targetRun || !ranSet.has(targetTpl)) {
      this.render();
      return;
    }
    let loaded = null;
    try {
      const resp = await fetch(
        `/api/runs/${encodeURIComponent(targetRun)}/templates/${encodeURIComponent(targetTpl)}`
      );
      if (resp.ok) {
        loaded = await resp.json();
      }
    } catch {
      loaded = null;
    }
    if (token !== this._loadToken || this.runId !== targetRun || this.activeTemplate !== targetTpl) {
      return;
    }
    this.templateData = loaded;
    const recs = this.templateData?.records || [];
    if (recs.length && !recs.some((r) => r.row_index === this.focusedRowIndex)) {
      this.focusedRowIndex = recs[0].row_index;
    }
    this.render();
  }

  _filteredRecords() {
    const recs = this.templateData?.records || [];
    return recs.filter((rec) => {
      switch (this.filterMode) {
        case "needs_review":
          return (
            rec.review_status === "pending" &&
            (rec.status !== "verified" || rec.low_confidence_warning)
          );
        case "mismatched":
          return rec.status !== "verified";
        case "low_conf":
          return Boolean(rec.low_confidence_warning);
        case "approved":
          return rec.review_status === "approved" || rec.review_status === "edited";
        case "all":
        default:
          return true;
      }
    });
  }

  focusRow(rowIndex, { scroll = false } = {}) {
    this.focusedRowIndex = rowIndex;
    const rec = (this.templateData?.records || []).find((r) => r.row_index === rowIndex);
    this.render();

    if (scroll) {
      const rowEl = this.rootEl.querySelector(`tr[data-row-index="${rowIndex}"]`);
      rowEl?.scrollIntoView({ block: "nearest" });
    }

    if (rec && typeof this.onRowFocus === "function") {
      const firstPage = rec.pages && rec.pages.length ? rec.pages[0] : null;
      this.onRowFocus(firstPage, rec.source_element_ids || []);
    }
  }

  highlightByElementId(elementId) {
    this.matchedElementId = elementId;
    const recs = this.templateData?.records || [];
    const match = recs.find((r) => (r.source_element_ids || []).includes(elementId));
    if (match) {
      this.filterMode = "all";
      this.focusedRowIndex = match.row_index;
    }
    this.render();
    if (match) {
      const rowEl = this.rootEl.querySelector(`tr[data-row-index="${match.row_index}"]`);
      rowEl?.scrollIntoView({ block: "nearest" });
    }
  }

  async patchReview(rowIndex, payload) {
    if (!this.runId) return;
    const resp = await fetch(
      `/api/runs/${encodeURIComponent(this.runId)}/templates/${encodeURIComponent(
        this.activeTemplate
      )}/records/${rowIndex}`,
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }
    );
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      this.showToast(err.detail || "Failed to save review update");
      return;
    }
    this.templateData = await resp.json();
    this.editingRowIndex = null;
    this.render();
    this.showToast(`Saved row #${rowIndex}`);
  }

  async exportReviewed() {
    if (!this.runId) return;
    const resp = await fetch(
      `/api/runs/${encodeURIComponent(this.runId)}/templates/${encodeURIComponent(
        this.activeTemplate
      )}/export-reviewed`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      }
    );
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      this.showToast(err.detail || "Failed to export reviewed workbook");
      return;
    }
    const data = await resp.json();
    this.showToast(`Exported ${data.files?.xlsx || "reviewed spreadsheet"}`);
    if (typeof this.onAfterExport === "function") {
      await this.onAfterExport(data);
    }
  }

  render() {
    this.rootEl.innerHTML = "";
    if (!this.runId) {
      const p = document.createElement("p");
      p.className = "muted-meta";
      p.textContent = "Select or upload a document run to review extracted template records.";
      this.rootEl.appendChild(p);
      return;
    }

    // 1. Template Switcher Bar
    const tplBar = document.createElement("div");
    tplBar.className = "template-bar";

    const pillGroup = document.createElement("div");
    pillGroup.className = "pill-group";
    const templates = this.health?.templates || [
      { name: "compliance_matrix", display_name: "Compliance Matrix" },
      { name: "invoice", display_name: "Invoice" },
      { name: "asset_label", display_name: "Asset Label" },
      { name: "form", display_name: "Form Fields" },
    ];
    const ranSet = new Set(this.job?.templates_run || []);

    for (const tpl of templates) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `pill-btn${tpl.name === this.activeTemplate ? " active" : ""}`;
      btn.textContent = ranSet.has(tpl.name) ? `${tpl.display_name} ✓` : tpl.display_name;
      btn.addEventListener("click", () => this.selectTemplate(tpl.name));
      pillGroup.appendChild(btn);
    }
    tplBar.appendChild(pillGroup);

    const runControls = document.createElement("div");
    runControls.className = "toolbar-group";

    const runBtn = document.createElement("button");
    runBtn.type = "button";
    runBtn.id = "btn-run-template";
    runBtn.className = "btn btn-primary";
    const ollamaOk = Boolean(this.health?.ollama_ok);
    this._syncRunButtonState(runBtn);
    runBtn.addEventListener("click", () => {
      if (ranSet.has(this.activeTemplate)) {
        const sum = this.templateData?.summary || {};
        const reviewedCount =
          (sum.approved || 0) +
          (sum.edited || 0) +
          (sum.rejected || 0) +
          (this.templateData?.orphaned_reviews?.length || 0);
        if (reviewedCount > 0) {
          const ok = window.confirm(
            `Re-running "${this.activeTemplate}" will keep matching review decisions by content fingerprint and move unmatched ones to Orphaned Reviews. Continue?`
          );
          if (!ok) return;
        }
      }
      if (typeof this.onRunTemplate === "function") {
        this.onRunTemplate(this.activeTemplate);
      }
    });
    runControls.appendChild(runBtn);

    if (this.templateData) {
      const exportBtn = document.createElement("button");
      exportBtn.type = "button";
      exportBtn.id = "btn-export-reviewed";
      exportBtn.className = "btn btn-success";
      exportBtn.textContent = "Export Reviewed";
      exportBtn.addEventListener("click", () => this.exportReviewed());
      runControls.appendChild(exportBtn);
    }

    tplBar.appendChild(runControls);
    this.rootEl.appendChild(tplBar);

    // 2. Empty Template State
    if (!this.templateData) {
      const emptyBox = document.createElement("div");
      emptyBox.className = "review-detail-card";
      const msg = document.createElement("p");
      msg.textContent = ollamaOk
        ? `Template "${this.activeTemplate}" has not been run yet on this document. Click "Run Template" above to extract structured records.`
        : `Template "${this.activeTemplate}" has not been run yet. Start Ollama on 127.0.0.1:11434 to run LLM extraction, or inspect OCR elements in the Elements tab.`;
      emptyBox.appendChild(msg);
      this.rootEl.appendChild(emptyBox);
      return;
    }

    if (this.templateData.incomplete) {
      const warn = document.createElement("div");
      warn.className = "alert-banner alert-danger";
      warn.textContent =
        "INCOMPLETE RUN: One or more LLM chunks failed; results reflect partial extraction.";
      this.rootEl.appendChild(warn);
    }

    const orphaned = this.templateData.orphaned_reviews || [];
    if (orphaned.length > 0) {
      const n = orphaned.length;
      const orpBanner = document.createElement("div");
      orpBanner.id = "orphaned-reviews-banner";
      orpBanner.className = "alert-banner alert-warn";
      const summaryLine = document.createElement("div");
      summaryLine.textContent = `${n} earlier review decision${n === 1 ? "" : "s"} no longer match${
        n === 1 ? "es" : ""
      } any row.`;
      orpBanner.appendChild(summaryLine);

      const details = document.createElement("details");
      details.className = "orphan-details";
      const sumEl = document.createElement("summary");
      sumEl.textContent = "Show unmatched review decisions";
      details.appendChild(sumEl);
      const ul = document.createElement("ul");
      for (const rev of orphaned) {
        const li = document.createElement("li");
        const origStr = Object.entries(rev.original_fields || {})
          .map(([k, v]) => `${k}=${v ?? ""}`)
          .join(", ");
        const editStr = Object.entries(rev.edited_fields || {})
          .map(([k, v]) => `${k}->${v ?? ""}`)
          .join(", ");
        const parts = [`Prev row #${rev.row_index}`, `status=${rev.review_status}`];
        if (origStr) parts.push(`orig=(${origStr})`);
        if (editStr) parts.push(`edits=(${editStr})`);
        if (rev.reviewer_note) parts.push(`note="${rev.reviewer_note}"`);
        li.textContent = parts.join(" · ");
        ul.appendChild(li);
      }
      details.appendChild(ul);
      orpBanner.appendChild(details);
      this.rootEl.appendChild(orpBanner);
    }

    // 3. KPI Summary Strip
    const sum = this.templateData.summary || {};
    const kpiStrip = document.createElement("div");
    kpiStrip.className = "kpi-strip";
    const kpis = [
      ["Total", sum.total ?? (this.templateData.records || []).length],
      ["Verified", sum.verified ?? 0],
      ["Mismatched", sum.unsupported_or_mismatched ?? 0],
      ["Low Conf", sum.low_confidence_warnings ?? 0],
      ["Approved", sum.approved ?? 0],
      ["Edited", sum.edited ?? 0],
    ];
    for (const [lbl, val] of kpis) {
      const card = document.createElement("div");
      card.className = "kpi-card";
      card.innerHTML = `<div class="kpi-label"></div><div class="kpi-val"></div>`;
      card.querySelector(".kpi-label").textContent = lbl;
      card.querySelector(".kpi-val").textContent = String(val);
      kpiStrip.appendChild(card);
    }
    this.rootEl.appendChild(kpiStrip);

    // 4. Filter Pills + Shortcut Hint
    const toolbar = document.createElement("div");
    toolbar.className = "review-toolbar";
    const filterGroup = document.createElement("div");
    filterGroup.className = "pill-group";
    const filters = [
      ["all", "All"],
      ["needs_review", "Needs Review"],
      ["mismatched", "Mismatched"],
      ["low_conf", "Low Conf"],
      ["approved", "Approved / Edited"],
    ];
    for (const [key, lbl] of filters) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `pill-btn${this.filterMode === key ? " active" : ""}`;
      btn.textContent = lbl;
      btn.addEventListener("click", () => {
        this.filterMode = key;
        this.render();
      });
      filterGroup.appendChild(btn);
    }
    toolbar.appendChild(filterGroup);

    const hint = document.createElement("span");
    hint.className = "shortcut-hint";
    hint.textContent = "j/k: row · a: approve · e: edit · r: reject · Esc: cancel";
    toolbar.appendChild(hint);
    this.rootEl.appendChild(toolbar);

    // 5. Review Records Table
    const cols = this.templateData.columns || [];
    const displayCols = cols.slice(0, 4);
    const visible = this._filteredRecords();

    const wrap = document.createElement("div");
    wrap.className = "table-wrapper";
    wrap.tabIndex = 0;
    wrap.setAttribute("role", "region");
    wrap.setAttribute("aria-label", `${this.templateData.display_name} Records`);

    const tbl = document.createElement("table");
    tbl.className = "data-table";
    const thead = document.createElement("thead");
    const hdrRow = document.createElement("tr");
    for (const lbl of ["#", ...displayCols.map((c) => c.label), "Validation", "Review", "Conf", "Quick"]) {
      const th = document.createElement("th");
      th.textContent = lbl;
      hdrRow.appendChild(th);
    }
    thead.appendChild(hdrRow);
    tbl.appendChild(thead);

    const tbody = document.createElement("tbody");
    for (const rec of visible) {
      const tr = document.createElement("tr");
      tr.dataset.rowIndex = String(rec.row_index);
      if (rec.row_index === this.focusedRowIndex) tr.classList.add("is-focused");
      if (this.matchedElementId && (rec.source_element_ids || []).includes(this.matchedElementId)) {
        tr.classList.add("is-element-match");
      }

      tr.addEventListener("click", () => this.focusRow(rec.row_index));

      const tdIdx = document.createElement("td");
      tdIdx.textContent = String(rec.row_index);
      tr.appendChild(tdIdx);

      for (const col of displayCols) {
        const td = document.createElement("td");
        const val = rec.fields?.[col.key];
        td.textContent = val === null || val === undefined ? "" : String(val);
        tr.appendChild(td);
      }

      const tdVal = document.createElement("td");
      const valBadge = document.createElement("span");
      const valCls =
        rec.status !== "verified"
          ? "badge-red"
          : rec.low_confidence_warning
            ? "badge-amber"
            : "badge-green";
      valBadge.className = `badge ${valCls}`;
      valBadge.textContent = rec.status;
      tdVal.appendChild(valBadge);
      tr.appendChild(tdVal);

      const tdRev = document.createElement("td");
      const revBadge = document.createElement("span");
      const revCls =
        rec.review_status === "approved" || rec.review_status === "edited"
          ? "badge-green"
          : rec.review_status === "rejected"
            ? "badge-red"
            : "badge-amber";
      revBadge.className = `badge ${revCls}`;
      revBadge.textContent = rec.review_status;
      tdRev.appendChild(revBadge);
      tr.appendChild(tdRev);

      const tdConf = document.createElement("td");
      tdConf.textContent =
        rec.min_ocr_confidence !== null && rec.min_ocr_confidence !== undefined
          ? rec.min_ocr_confidence.toFixed(2)
          : "N/A";
      tr.appendChild(tdConf);

      const tdActions = document.createElement("td");
      const actGrp = document.createElement("div");
      actGrp.className = "toolbar-group";

      const appBtn = document.createElement("button");
      appBtn.type = "button";
      appBtn.className = "btn btn-xs btn-success";
      appBtn.textContent = "✓";
      appBtn.title = "Approve row (a)";
      appBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        this.focusedRowIndex = rec.row_index;
        this.patchReview(rec.row_index, { review_status: "approved" });
      });

      const rejBtn = document.createElement("button");
      rejBtn.type = "button";
      rejBtn.className = "btn btn-xs btn-danger";
      rejBtn.textContent = "✕";
      rejBtn.title = "Reject row (r)";
      rejBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        this.focusedRowIndex = rec.row_index;
        this.patchReview(rec.row_index, { review_status: "rejected" });
      });

      actGrp.appendChild(appBtn);
      actGrp.appendChild(rejBtn);
      tdActions.appendChild(actGrp);
      tr.appendChild(tdActions);

      tbody.appendChild(tr);
    }

    tbl.appendChild(tbody);
    wrap.appendChild(tbl);
    this.rootEl.appendChild(wrap);

    // 6. Focused Row Detail / Inline Editor Card
    const focused = (this.templateData.records || []).find(
      (r) => r.row_index === this.focusedRowIndex
    );
    if (focused) {
      this._renderDetailCard(focused, cols);
    }
  }

  _renderDetailCard(rec, cols) {
    const card = document.createElement("div");
    card.className = "review-detail-card";
    card.id = "review-detail-card";

    const header = document.createElement("div");
    header.className = "detail-header";
    const title = document.createElement("strong");
    title.textContent = `Row #${rec.row_index} — Cited: ${(rec.source_element_ids || []).join(", ") || "NONE"}`;
    header.appendChild(title);

    const btnRow = document.createElement("div");
    btnRow.className = "toolbar-group";

    const isEditing = this.editingRowIndex === rec.row_index;
    const editToggle = document.createElement("button");
    editToggle.type = "button";
    editToggle.id = "btn-edit-row";
    editToggle.className = "btn btn-xs btn-secondary";
    editToggle.textContent = isEditing ? "Cancel Edit" : "Edit";
    editToggle.addEventListener("click", () => {
      this.editingRowIndex = isEditing ? null : rec.row_index;
      this.render();
    });
    btnRow.appendChild(editToggle);

    const approveBtn = document.createElement("button");
    approveBtn.type = "button";
    approveBtn.id = "btn-approve-row";
    approveBtn.className = "btn btn-xs btn-success";
    approveBtn.textContent = "Approve";
    approveBtn.addEventListener("click", () =>
      this.patchReview(rec.row_index, { review_status: "approved" })
    );
    btnRow.appendChild(approveBtn);

    const rejectBtn = document.createElement("button");
    rejectBtn.type = "button";
    rejectBtn.id = "btn-reject-row";
    rejectBtn.className = "btn btn-xs btn-danger";
    rejectBtn.textContent = "Reject";
    rejectBtn.addEventListener("click", () =>
      this.patchReview(rec.row_index, { review_status: "rejected" })
    );
    btnRow.appendChild(rejectBtn);

    const resetBtn = document.createElement("button");
    resetBtn.type = "button";
    resetBtn.id = "btn-reset-row";
    resetBtn.className = "btn btn-xs btn-secondary";
    resetBtn.textContent = "Reset";
    resetBtn.addEventListener("click", () => this.patchReview(rec.row_index, { reset: true }));
    btnRow.appendChild(resetBtn);

    header.appendChild(btnRow);
    card.appendChild(header);

    // Fields Grid (editable inputs when isEditing, read-only summary otherwise)
    const fieldsGrid = document.createElement("div");
    fieldsGrid.className = "detail-fields-grid";
    const fieldInputs = new Map();

    for (const col of cols) {
      const lbl = document.createElement("label");
      lbl.className = "detail-field-label";
      const lblText = document.createElement("span");
      lblText.textContent = col.label;
      lbl.appendChild(lblText);

      const inp = document.createElement("input");
      inp.type = "text";
      inp.dataset.fieldKey = col.key;
      const val = rec.fields?.[col.key];
      inp.value = val === null || val === undefined ? "" : String(val);
      inp.disabled = !isEditing;
      fieldInputs.set(col.key, inp);
      lbl.appendChild(inp);
      fieldsGrid.appendChild(lbl);
    }
    card.appendChild(fieldsGrid);

    // Reviewer note + Save Edit row
    const noteRow = document.createElement("div");
    noteRow.className = "detail-header";
    const noteInput = document.createElement("input");
    noteInput.type = "text";
    noteInput.id = "reviewer-note-input";
    noteInput.placeholder = "Reviewer note (optional)…";
    noteInput.value = rec.reviewer_note || "";
    noteInput.style.flex = "1";
    noteInput.style.padding = "4px 6px";
    noteInput.style.border = "1px solid var(--border)";
    noteInput.style.borderRadius = "4px";
    noteRow.appendChild(noteInput);

    const saveBtn = document.createElement("button");
    saveBtn.type = "button";
    saveBtn.id = "btn-save-review";
    saveBtn.className = "btn btn-xs btn-primary";
    saveBtn.textContent = isEditing ? "Save Edit" : "Save Note";
    saveBtn.addEventListener("click", () => {
      const editedFields = {};
      if (isEditing) {
        for (const [k, inp] of fieldInputs.entries()) {
          editedFields[k] = inp.value;
        }
      }
      this.patchReview(rec.row_index, {
        ...(isEditing ? { edited_fields: editedFields } : {}),
        reviewer_note: noteInput.value,
      });
    });
    noteRow.appendChild(saveBtn);
    card.appendChild(noteRow);

    // Validation Issues
    if (rec.issues && rec.issues.length) {
      const iss = document.createElement("div");
      iss.className = "alert-banner alert-danger";
      iss.textContent = `Issues: ${rec.issues.join("; ")}`;
      card.appendChild(iss);
    }

    // Cited Texts
    const citedEntries = Object.entries(rec.cited_texts || {});
    if (citedEntries.length) {
      const citedBox = document.createElement("div");
      citedBox.className = "cited-box";
      citedBox.textContent = citedEntries.map(([eid, txt]) => `[${eid}] ${txt}`).join(" | ");
      card.appendChild(citedBox);
    }

    // Verification Crop Preview
    if (rec.crop_file && this.runId) {
      const img = document.createElement("img");
      img.className = "crop-preview";
      img.alt = `Verification crop for row ${rec.row_index}`;
      img.src = `/api/runs/${encodeURIComponent(this.runId)}/files/${rec.crop_file}`;
      card.appendChild(img);
    }

    this.rootEl.appendChild(card);
  }
}
