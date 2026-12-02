/**
 * Interactive source page viewer with aligned SVG bounding-box overlays,
 * zoom/pan controls, and element inspection.
 */

const SVG_NS = "http://www.w3.org/2000/svg";

export class DocumentViewer {
  constructor({ onElementSelect }) {
    this.onElementSelect = onElementSelect;
    this.runId = null;
    this.docElements = null;
    this.hasSourcePages = false;
    this.pages = [];
    this.elementsByPage = new Map();
    this.currentPage = 1;
    this.scale = 1.0;
    this.fitMode = "width";
    this.naturalWidth = 0;
    this.naturalHeight = 0;
    this.overlayFilter = "all";
    this.lowConfThreshold = 0.80;
    this.citedElementIds = new Set();
    this.selectedElementId = null;
    this._pendingScrollIds = null;

    this.stageEl = document.getElementById("viewer-stage");
    this.emptyEl = document.getElementById("viewer-empty");
    this.wrapEl = document.getElementById("page-canvas-wrap");
    this.imgEl = document.getElementById("page-image");
    this.svgEl = document.getElementById("bbox-svg");
    this.pageSelectEl = document.getElementById("page-select");
    this.badgesEl = document.getElementById("page-badges");
    this.zoomReadoutEl = document.getElementById("zoom-readout");
    this.filterEl = document.getElementById("overlay-filter");
    this.inspectorEl = document.getElementById("element-inspector");
    this.prevBtn = document.getElementById("btn-prev-page");
    this.nextBtn = document.getElementById("btn-next-page");

    this._bindEvents();
  }

  _bindEvents() {
    this.prevBtn.addEventListener("click", () => this.stepPage(-1));
    this.nextBtn.addEventListener("click", () => this.stepPage(1));
    this.pageSelectEl.addEventListener("change", () => {
      const pno = Number(this.pageSelectEl.value);
      if (pno) this.loadPage(pno);
    });
    this.filterEl.addEventListener("change", () => {
      this.overlayFilter = this.filterEl.value;
      this.renderOverlays();
    });

    document.getElementById("btn-zoom-in").addEventListener("click", () => {
      this.fitMode = "manual";
      this.setScale(this.scale * 1.2);
    });
    document.getElementById("btn-zoom-out").addEventListener("click", () => {
      this.fitMode = "manual";
      this.setScale(this.scale / 1.2);
    });
    document.getElementById("btn-fit-width").addEventListener("click", () => {
      this.fitMode = "width";
      this.applyFit();
    });
    document.getElementById("btn-fit-page").addEventListener("click", () => {
      this.fitMode = "page";
      this.applyFit();
    });

    this.imgEl.addEventListener("load", () => {
      this.naturalWidth = this.imgEl.naturalWidth || 800;
      this.naturalHeight = this.imgEl.naturalHeight || 1100;
      this.wrapEl.hidden = false;
      this.emptyEl.hidden = true;
      if (this.fitMode !== "manual") {
        this.applyFit();
      } else {
        this.setScale(this.scale);
      }
      this.renderOverlays();
      if (this._pendingScrollIds) {
        const ids = this._pendingScrollIds;
        this._pendingScrollIds = null;
        this._scrollToElements(ids);
      }
    });

    this.imgEl.addEventListener("error", () => {
      this.wrapEl.hidden = true;
      this.emptyEl.hidden = false;
      this.emptyEl.textContent = "Source page image is unavailable for this run.";
    });

    // Wheel zoom (Ctrl+wheel or wheel on canvas)
    this.stageEl.addEventListener(
      "wheel",
      (ev) => {
        if (!this.naturalWidth || this.wrapEl.hidden) return;
        if (ev.ctrlKey || ev.metaKey) {
          ev.preventDefault();
          this.fitMode = "manual";
          const factor = ev.deltaY < 0 ? 1.12 : 1 / 1.12;
          this.setScale(this.scale * factor);
        }
      },
      { passive: false }
    );

    // Drag-to-pan on stage
    let panning = false;
    let startX = 0;
    let startY = 0;
    let startScrollLeft = 0;
    let startScrollTop = 0;

    this.stageEl.addEventListener("pointerdown", (ev) => {
      if (ev.button !== 0) return;
      if (ev.target && ev.target.closest && ev.target.closest(".bbox-rect")) return;
      panning = true;
      startX = ev.clientX;
      startY = ev.clientY;
      startScrollLeft = this.stageEl.scrollLeft;
      startScrollTop = this.stageEl.scrollTop;
      this.stageEl.classList.add("is-panning");
      this.stageEl.setPointerCapture(ev.pointerId);
    });

    this.stageEl.addEventListener("pointermove", (ev) => {
      if (!panning) return;
      this.stageEl.scrollLeft = startScrollLeft - (ev.clientX - startX);
      this.stageEl.scrollTop = startScrollTop - (ev.clientY - startY);
    });

    const stopPan = (ev) => {
      if (!panning) return;
      panning = false;
      this.stageEl.classList.remove("is-panning");
      if (this.stageEl.hasPointerCapture(ev.pointerId)) {
        this.stageEl.releasePointerCapture(ev.pointerId);
      }
    };
    this.stageEl.addEventListener("pointerup", stopPan);
    this.stageEl.addEventListener("pointercancel", stopPan);
  }

  _resetInspector() {
    const notes = this.docElements?.engine?.notes || [];
    if (notes.length > 0) {
      this.inspectorEl.innerHTML = "";
      const noteDiv = document.createElement("div");
      noteDiv.className = "alert-banner alert-warn";
      noteDiv.textContent = notes.join(" ");
      this.inspectorEl.appendChild(noteDiv);
      return;
    }
    this.inspectorEl.innerHTML =
      '<span class="inspector-placeholder">Click any bounding box on the page to inspect its OCR text, confidence, and coordinates.</span>';
  }

  clear() {
    this.runId = null;
    this.docElements = null;
    this.pages = [];
    this.elementsByPage.clear();
    this.citedElementIds.clear();
    this.selectedElementId = null;
    this.wrapEl.hidden = true;
    this.emptyEl.hidden = false;
    this.emptyEl.textContent = "Select a run or upload a PNG, JPG, or PDF document to inspect extracted regions.";
    this.pageSelectEl.innerHTML = "";
    this.badgesEl.innerHTML = "";
    this.svgEl.innerHTML = "";
    this._resetInspector();
  }

  setRun(runId, docElements, hasSourcePages) {
    this.runId = runId;
    this.docElements = docElements;
    this.hasSourcePages = Boolean(hasSourcePages);
    this.pages = docElements?.pages || [];
    this.elementsByPage = new Map();
    for (const el of docElements?.elements || []) {
      const arr = this.elementsByPage.get(el.page) || [];
      arr.push(el);
      this.elementsByPage.set(el.page, arr);
    }

    this.citedElementIds.clear();
    this.selectedElementId = null;
    this.fitMode = "width";
    this._resetInspector();

    this.pageSelectEl.innerHTML = "";
    for (const pg of this.pages) {
      const opt = document.createElement("option");
      opt.value = String(pg.page);
      opt.textContent = `Page ${pg.page}`;
      this.pageSelectEl.appendChild(opt);
    }

    if (this.pages.length > 0) {
      this.loadPage(this.pages[0].page);
    } else {
      this.wrapEl.hidden = true;
      this.emptyEl.hidden = false;
      this.emptyEl.textContent = "No extracted pages available yet.";
    }
  }

  updateElements(docElements, hasSourcePages) {
    this.docElements = docElements;
    this.hasSourcePages = Boolean(hasSourcePages);
    this.pages = docElements?.pages || [];
    this.elementsByPage = new Map();
    for (const el of docElements?.elements || []) {
      const arr = this.elementsByPage.get(el.page) || [];
      arr.push(el);
      this.elementsByPage.set(el.page, arr);
    }
    const idx = this.pages.findIndex((p) => p.page === this.currentPage);
    if (idx >= 0) {
      this._renderPageBadges(this.pages[idx]);
    }
    this.renderOverlays();
  }

  stepPage(delta) {
    if (!this.pages.length) return;
    const idx = this.pages.findIndex((p) => p.page === this.currentPage);
    const nextIdx = Math.max(0, Math.min(this.pages.length - 1, idx + delta));
    if (nextIdx !== idx) {
      this.loadPage(this.pages[nextIdx].page);
    }
  }

  loadPage(pageNo) {
    if (!this.runId || !this.pages.length) return;
    this.currentPage = pageNo;
    this.pageSelectEl.value = String(pageNo);

    const idx = this.pages.findIndex((p) => p.page === pageNo);
    this.prevBtn.disabled = idx <= 0;
    this.nextBtn.disabled = idx < 0 || idx >= this.pages.length - 1;

    this._renderPageBadges(this.pages[idx]);

    if (!this.hasSourcePages) {
      this.wrapEl.hidden = true;
      this.emptyEl.hidden = false;
      this.emptyEl.textContent =
        "Original source file was not found on disk; page raster preview unavailable.";
      return;
    }

    const url = `/api/runs/${encodeURIComponent(this.runId)}/pages/${pageNo}.png`;
    if (this.imgEl.getAttribute("src") === url && this.naturalWidth > 0) {
      this.renderOverlays();
      if (this._pendingScrollIds) {
        const ids = this._pendingScrollIds;
        this._pendingScrollIds = null;
        this._scrollToElements(ids);
      }
      return;
    }
    this.imgEl.src = url;
  }

  _renderPageBadges(pageInfo) {
    this.badgesEl.innerHTML = "";
    if (!pageInfo) return;

    const addBadge = (text, cls) => {
      const span = document.createElement("span");
      span.className = `badge ${cls}`;
      span.textContent = text;
      this.badgesEl.appendChild(span);
    };

    if (pageInfo.rotation_deg && pageInfo.rotation_deg !== 0) {
      addBadge(`Rot ${pageInfo.rotation_deg}°`, "badge-info");
    }
    if (Math.abs(pageInfo.skew_angle_deg || 0) >= 0.05) {
      const sign = pageInfo.skew_angle_deg >= 0 ? "+" : "";
      addBadge(`Skew ${sign}${pageInfo.skew_angle_deg.toFixed(2)}°`, "badge-neutral");
    }
    if ((pageInfo.low_confidence_count || 0) > 0) {
      addBadge(`Low Conf: ${pageInfo.low_confidence_count}`, "badge-amber");
    }
    if (pageInfo.has_handwriting) {
      addBadge("Handwriting", "badge-red");
    }
    if (pageInfo.page_ocr_score !== null && pageInfo.page_ocr_score !== undefined) {
      addBadge(`Score ${pageInfo.page_ocr_score.toFixed(2)}`, "badge-neutral");
    }
  }

  applyFit() {
    if (!this.naturalWidth || !this.naturalHeight) return;
    const availW = Math.max(200, this.stageEl.clientWidth - 40);
    const availH = Math.max(200, this.stageEl.clientHeight - 40);
    if (this.fitMode === "page") {
      const s = Math.min(availW / this.naturalWidth, availH / this.naturalHeight);
      this.setScale(s);
    } else {
      const s = availW / this.naturalWidth;
      this.setScale(s);
    }
  }

  setScale(nextScale) {
    const clamped = Math.max(0.2, Math.min(3.5, nextScale));
    this.scale = clamped;
    if (this.naturalWidth > 0 && this.naturalHeight > 0) {
      this.wrapEl.style.width = `${Math.round(this.naturalWidth * clamped)}px`;
      this.wrapEl.style.height = `${Math.round(this.naturalHeight * clamped)}px`;
    }
    this.zoomReadoutEl.textContent = `${Math.round(clamped * 100)}%`;
  }

  setLowConfThreshold(threshold) {
    const num = Number(threshold);
    if (Number.isFinite(num) && num >= 0 && num <= 1) {
      this.lowConfThreshold = num;
      this.renderOverlays();
    }
  }

  _elementVisible(el) {
    switch (this.overlayFilter) {
      case "none":
        return false;
      case "low_conf":
        return (
          el.ocr_confidence !== null &&
          el.ocr_confidence !== undefined &&
          el.ocr_confidence < this.lowConfThreshold
        );
      case "cited":
        return this.citedElementIds.has(el.id) || el.id === this.selectedElementId;
      case "tables":
        return el.type === "table_cell";
      case "handwriting":
        return Boolean(el.is_handwritten || el.type === "handwritten_text");
      case "all":
      default:
        return true;
    }
  }

  renderOverlays() {
    this.svgEl.innerHTML = "";
    const pageEls = this.elementsByPage.get(this.currentPage) || [];
    for (const el of pageEls) {
      if (!this._elementVisible(el)) continue;
      const norm = el?.bbox?.norm;
      if (!norm || norm.length !== 4) continue;
      const [nx0, ny0, nx1, ny1] = norm;
      const rect = document.createElementNS(SVG_NS, "rect");
      rect.setAttribute("x", String(nx0 * 1000));
      rect.setAttribute("y", String(ny0 * 1000));
      rect.setAttribute("width", String(Math.max(2, (nx1 - nx0) * 1000)));
      rect.setAttribute("height", String(Math.max(2, (ny1 - ny0) * 1000)));
      rect.dataset.elementId = el.id;

      const classes = ["bbox-rect"];
      if (
        el.ocr_confidence !== null &&
        el.ocr_confidence !== undefined &&
        el.ocr_confidence < this.lowConfThreshold
      ) {
        classes.push("is-low-conf");
      }
      if (el.is_handwritten || el.type === "handwritten_text") {
        classes.push("is-handwriting");
      }
      if (this.citedElementIds.has(el.id)) {
        classes.push("is-cited");
      }
      if (this.selectedElementId === el.id) {
        classes.push("is-selected");
      }
      rect.setAttribute("class", classes.join(" "));

      const title = document.createElementNS(SVG_NS, "title");
      const confStr =
        el.ocr_confidence !== null && el.ocr_confidence !== undefined
          ? el.ocr_confidence.toFixed(3)
          : "N/A";
      title.textContent = `[${el.id}] ${el.type} (conf=${confStr}): ${el.text.slice(0, 80)}`;
      rect.appendChild(title);

      rect.addEventListener("click", (ev) => {
        ev.stopPropagation();
        this.selectElement(el, { notify: true });
      });

      this.svgEl.appendChild(rect);
    }
  }

  selectElement(el, { notify = false } = {}) {
    if (!el) return;
    this.selectedElementId = el.id;
    this._renderInspector(el);
    if (el.page !== this.currentPage) {
      this._pendingScrollIds = [el.id];
      this.loadPage(el.page);
    } else {
      this.renderOverlays();
      this._scrollToElements([el.id]);
    }
    if (notify && typeof this.onElementSelect === "function") {
      this.onElementSelect(el);
    }
  }

  focusElements(pageNo, elementIds) {
    this.citedElementIds = new Set(elementIds || []);
    const targetPage = pageNo || this.currentPage;
    if (targetPage && targetPage !== this.currentPage) {
      this._pendingScrollIds = elementIds || [];
      this.loadPage(targetPage);
    } else {
      this.renderOverlays();
      if (elementIds && elementIds.length) {
        this._scrollToElements(elementIds);
      }
    }

    if (elementIds && elementIds.length) {
      const firstEl = (this.docElements?.elements || []).find((e) => e.id === elementIds[0]);
      if (firstEl) {
        this._renderInspector(firstEl);
      }
    }
  }

  _scrollToElements(elementIds) {
    if (!elementIds || !elementIds.length || this.wrapEl.hidden) return;
    const pageEls = this.elementsByPage.get(this.currentPage) || [];
    const target = pageEls.find((e) => elementIds.includes(e.id));
    if (!target || !target.bbox?.norm) return;

    const [nx0, ny0, nx1, ny1] = target.bbox.norm;
    const cx = ((nx0 + nx1) / 2) * this.wrapEl.clientWidth;
    const cy = ((ny0 + ny1) / 2) * this.wrapEl.clientHeight;
    this.stageEl.scrollTo({
      left: Math.max(0, cx - this.stageEl.clientWidth / 2),
      top: Math.max(0, cy - this.stageEl.clientHeight / 2),
      behavior: "smooth",
    });
  }

  _renderInspector(el) {
    this.inspectorEl.innerHTML = "";
    const grid = document.createElement("div");
    grid.className = "inspector-grid";

    const addPair = (label, val, badgeCls = "") => {
      const span = document.createElement("span");
      const strong = document.createElement("strong");
      strong.textContent = `${label}: `;
      span.appendChild(strong);
      if (badgeCls) {
        const b = document.createElement("span");
        b.className = `badge ${badgeCls}`;
        b.textContent = val;
        span.appendChild(b);
      } else {
        span.appendChild(document.createTextNode(val));
      }
      grid.appendChild(span);
    };

    addPair("ID", el.id, "badge-info");
    addPair("Type", el.type);
    const confStr =
      el.ocr_confidence !== null && el.ocr_confidence !== undefined
        ? el.ocr_confidence.toFixed(3)
        : "N/A";
    const confCls =
      el.ocr_confidence !== null && el.ocr_confidence < this.lowConfThreshold
        ? "badge-amber"
        : "badge-green";
    addPair("OCR Conf", confStr, confCls);
    addPair("Source", `${el.text_source} (${el.confidence_source})`);
    if (el.vlm_rejected) {
      addPair("Guard", "VLM rejected (using OCR)", "badge-amber");
    }
    if (el.table) {
      const hdrs = [
        el.table.row_header ? `row="${el.table.row_header}"` : null,
        el.table.column_header ? `col="${el.table.column_header}"` : null,
      ]
        .filter(Boolean)
        .join(", ");
      addPair("Table", hdrs || `r${el.table.row}c${el.table.col}`);
    }

    this.inspectorEl.appendChild(grid);
    const textBox = document.createElement("div");
    textBox.className = "inspector-text";
    textBox.textContent = el.text;
    this.inspectorEl.appendChild(textBox);
    if (el.ocr_text !== null && el.ocr_text !== undefined && el.ocr_text !== el.text) {
      const crossBox = document.createElement("div");
      crossBox.className = "muted-meta";
      crossBox.textContent = `OCR cross-check: ${el.ocr_text}`;
      this.inspectorEl.appendChild(crossBox);
    }
  }
}
