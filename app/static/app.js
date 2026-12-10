/* NotebookLM 簡報拆解與物件動畫微調工作台 — Interactive Studio Frontend */
(() => {
  "use strict";

  const state = {
    project: null,
    currentPage: 1,
    mode: localStorage.getItem("nb_ppt_mode") || "zero_api", // "zero_api" | "api"
    apiKey: localStorage.getItem("nb_ppt_api_key") || "",
    tool: "select", // "select" | "draw_text" | "draw_object"
    bgView: "original", // "original" | "clean"
    showTextPreview: true,
    showObjectLayers: true,
    selectedItem: null, // { type: "text" | "object", id: string }
    dragOffsets: {}, // { `${page}_${objId}`: { dxPct, dyPct } }
    cacheBust: Date.now(),
    promptsData: null,
    saveTimer: null,
    watchTimer: null,
  };

  // DOM helpers
  const $ = (id) => document.getElementById(id);

  function showToast(msg, variant = "info", duration = 3600) {
    const box = $("toastContainer");
    const el = document.createElement("div");
    el.className = `toast ${variant}`;
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 0.25s ease";
      setTimeout(() => el.remove(), 260);
    }, duration);
  }

  function setLoading(active, text = "正在處理中，請稍候...") {
    $("loadingText").textContent = text;
    $("loadingOverlay").classList.toggle("hidden", !active);
  }

  async function apiFetch(url, options = {}) {
    const resp = await fetch(url, options);
    const contentType = resp.headers.get("content-type") || "";
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      if (contentType.includes("application/json")) {
        const j = await resp.json().catch(() => ({}));
        detail = j.detail || j.message || detail;
      } else {
        detail = (await resp.text().catch(() => detail)) || detail;
      }
      throw new Error(detail);
    }
    if (contentType.includes("application/json")) {
      return resp.json();
    }
    return resp;
  }

  function fileUrl(relPath) {
    if (!relPath) return "";
    const encoded = relPath.split("/").map(encodeURIComponent).join("/");
    return `/api/files/${encoded}?v=${state.cacheBust}`;
  }

  function getCurrentSlide() {
    if (!state.project || !state.project.slides) return null;
    return state.project.slides.find((s) => s.page === state.currentPage) || state.project.slides[0] || null;
  }

  function updateModeUI() {
    const isApi = state.mode === "api";
    $("modeZeroApiBtn").classList.toggle("active", !isApi);
    $("modeApiBtn").classList.toggle("active", isApi);
    $("zeroApiSection").classList.toggle("hidden", isApi);
    $("apiAutoSection").classList.toggle("hidden", !isApi);

    const hasKey = Boolean(state.apiKey && state.apiKey.trim());
    $("apiKeyDot").classList.toggle("connected", hasKey);
  }

  function setTool(tool) {
    state.tool = tool;
    document.querySelectorAll(".tool-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tool === tool);
    });
    const board = $("slideBoard");
    board.classList.toggle("tool-draw", tool !== "select");

    const hints = {
      select: "💡 選取模式：點選框線可調整屬性（按 Delete 移除、Esc 取消選取）；可直接拖曳已抽離的透明物件測試動畫手感！",
      draw_text: "✏️ 框選改字模式：在畫布上按住滑鼠左鍵拖曳，框出想修改或擦除的文字區域。",
      draw_object: "🧩 框選抽離物件模式：在畫布上按住滑鼠左鍵拖曳，框出想變成透明動畫圖層的插圖。",
    };
    $("toolHintText").textContent = hints[tool] || hints.select;
  }

  function switchRightTab(tab) {
    const isEdit = tab === "edit";
    $("tabEditBtn").classList.toggle("active", isEdit);
    $("tabExecuteBtn").classList.toggle("active", !isEdit);
    $("panelEdit").classList.toggle("hidden", !isEdit);
    $("panelExecute").classList.toggle("hidden", isEdit);
    if (!isEdit && state.project) {
      refreshPrompts();
    }
  }

  // Pages with unsaved edits. Tracking every dirty page (not just "the current one") prevents losing
  // an edit when the teacher switches pages within the debounce window.
  const dirtyPages = new Set();

  function putSlide(slide, keepalive = false) {
    return apiFetch(`/api/slides/${slide.page}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(slide),
      keepalive,
    });
  }

  async function flushDirtySlides(keepalive = false) {
    if (state.saveTimer) {
      clearTimeout(state.saveTimer);
      state.saveTimer = null;
    }
    const pages = [...dirtyPages];
    dirtyPages.clear();
    for (const page of pages) {
      const slide = state.project?.slides?.find((s) => s.page === page);
      if (!slide) continue;
      try {
        await putSlide(slide, keepalive);
      } catch (err) {
        dirtyPages.add(page); // retry on the next save
        throw err;
      }
    }
  }

  function scheduleSaveCurrentSlide() {
    const slide = getCurrentSlide();
    if (!slide) return;
    dirtyPages.add(slide.page);
    if (state.saveTimer) clearTimeout(state.saveTimer);
    state.saveTimer = setTimeout(async () => {
      state.saveTimer = null;
      try {
        await flushDirtySlides();
        if (!$("panelExecute").classList.contains("hidden")) {
          refreshPrompts();
        }
      } catch (err) {
        showToast(`儲存失敗：${err.message}`, "error");
      }
    }, 220);
  }

  async function saveCurrentSlideNow() {
    const slide = getCurrentSlide();
    if (!slide) return;
    dirtyPages.add(slide.page);
    await flushDirtySlides();
  }

  /* ==================== RENDERING ==================== */

  function renderAll() {
    updateModeUI();
    const hasProj = Boolean(state.project && state.project.slides && state.project.slides.length);

    $("projectTitleBadge").textContent = hasProj ? state.project.title : "尚未載入簡報";
    $("exportPptxBtn").disabled = !hasProj;
    $("exportMoreBtn").disabled = !hasProj;
    $("exportZipBtn").disabled = !hasProj;
    $("scanSlideBtn").disabled = !hasProj;
    $("downloadOrigBtn").disabled = !hasProj;
    $("downloadGuideBtn").disabled = !hasProj;
    $("downloadMaskBtn").disabled = !hasProj;
    $("simulateReturnBtn").disabled = !hasProj;
    $("scanWatchInBtn").disabled = !hasProj;
    $("runApiAutoBtn").disabled = !hasProj;

    $("welcomeCard").classList.toggle("hidden", hasProj);
    $("slideBoard").classList.toggle("hidden", !hasProj);

    renderThumbnails();
    if (!hasProj) return;

    const slide = getCurrentSlide();
    if (!slide) return;

    // Dynamically adjust canvas aspect ratio (supports 16:9, A4 portrait, A4 landscape, custom images!)
    const ar = (slide.width_px || 2560) / Math.max(1, slide.height_px || 1440);
    $("slideBoard").style.setProperty("--board-ar", ar.toFixed(4));

    const hasCleanBg = Boolean(slide.clean_bg_img);
    $("viewCleanBgBtn").disabled = !hasCleanBg;
    $("clearCleanBgBtn").classList.toggle("hidden", !hasCleanBg);
    if (!hasCleanBg && state.bgView === "clean") {
      state.bgView = "original";
    }
    $("viewOrigBgBtn").classList.toggle("active", state.bgView === "original");
    $("viewCleanBgBtn").classList.toggle("active", state.bgView === "clean");

    const hasReadyLayers = slide.extracted_objects.some((o) => o.selected && o.alpha_png);
    $("playAnimBtn").disabled = !hasReadyLayers;
    $("resetPosBtn").disabled = !hasReadyLayers;

    const docLabelMap = {
      slides_16_9: "16:9 簡報",
      a4_portrait: "A4 直式",
      a4_landscape: "A4 橫式",
      custom: "自訂比例",
    };
    const docTag = docLabelMap[state.project.doc_type] || "16:9";
    const textModeTag = slide.has_native_text ? "原生文字層" : "掃描/圖片文字";
    $("canvasMetaText").textContent = `第 ${slide.page} 頁 ｜ ${slide.width_px || 2560}×${slide.height_px || 1440} px ｜ ${docTag} (${textModeTag})`;

    renderCanvas(slide);
    renderRightInspector(slide);
    renderUploadTargets(slide);
  }

  function renderThumbnails() {
    const list = $("thumbnailList");
    if (!state.project || !state.project.slides.length) {
      $("slideCountBadge").textContent = "0 頁";
      list.innerHTML = `<div class="empty-thumb-hint">請上傳 NotebookLM 匯出的 PDF，<br />或點擊上方按鈕載入內建教學範例。</div>`;
      return;
    }

    $("slideCountBadge").textContent = `${state.project.slides.length} 頁`;
    list.innerHTML = "";

    state.project.slides.forEach((slide) => {
      const card = document.createElement("div");
      card.className = `thumb-card ${slide.page === state.currentPage ? "active" : ""}`;
      card.dataset.page = String(slide.page);

      const readyCount = slide.extracted_objects.filter((o) => o.selected && o.alpha_png).length;
      const selectedObjCount = slide.extracted_objects.filter((o) => o.selected).length;

      const pills = [];
      if (slide.text_edits.length) {
        pills.push(`<span class="mini-pill blue">✏️ ${slide.text_edits.length} 改字</span>`);
      }
      if (selectedObjCount) {
        pills.push(`<span class="mini-pill emerald">🧩 ${selectedObjCount} 物件</span>`);
      }
      if (slide.clean_bg_img) {
        pills.push(`<span class="mini-pill amber">✅ 底圖淨化</span>`);
      }
      if (readyCount) {
        pills.push(`<span class="mini-pill emerald">🎬 ${readyCount} 圖層</span>`);
      }
      if (!pills.length) {
        pills.push(`<span class="mini-pill">尚未標記</span>`);
      }

      const thumbSrc = fileUrl(slide.clean_bg_img || slide.original_img);
      card.innerHTML = `
        <div class="thumb-img-wrap">
          <img src="${thumbSrc}" alt="第 ${slide.page} 頁縮圖" loading="lazy" />
          <span class="thumb-page-num">第 ${slide.page} 頁</span>
        </div>
        <div class="thumb-meta">${pills.join("")}</div>
      `;

      card.addEventListener("click", () => {
        state.currentPage = slide.page;
        state.selectedItem = null;
        state.bgView = slide.clean_bg_img ? "clean" : "original";
        renderAll();
        if (!$("panelExecute").classList.contains("hidden")) {
          refreshPrompts();
        }
      });

      list.appendChild(card);
    });
  }

  function bboxToPctStyle(bbox) {
    const [ymin, xmin, ymax, xmax] = bbox;
    return {
      top: `${(ymin / 10).toFixed(3)}%`,
      left: `${(xmin / 10).toFixed(3)}%`,
      height: `${Math.max(0.5, (ymax - ymin) / 10).toFixed(3)}%`,
      width: `${Math.max(0.5, (xmax - xmin) / 10).toFixed(3)}%`,
    };
  }

  function renderCanvas(slide) {
    const imgSrc = state.bgView === "clean" && slide.clean_bg_img ? slide.clean_bg_img : slide.original_img;
    $("slideBaseImg").src = fileUrl(imgSrc);

    // 1. Draggable Extracted Transparent Object Layers
    const layersEl = $("extractedLayersContainer");
    layersEl.innerHTML = "";
    if (state.showObjectLayers) {
      slide.extracted_objects.forEach((obj) => {
        if (!obj.selected || !obj.alpha_png) return;
        const pos = bboxToPctStyle(obj.bbox_1000);
        const key = `${slide.page}_${obj.id}`;
        const offset = state.dragOffsets[key] || { dxPct: 0, dyPct: 0 };

        const div = document.createElement("div");
        div.className = "draggable-layer";
        div.dataset.objectId = obj.id;
        div.title = `拖曳移動「${obj.label}」測試動畫手感`;
        div.style.top = `calc(${pos.top} + ${offset.dyPct}%)`;
        div.style.left = `calc(${pos.left} + ${offset.dxPct}%)`;
        div.style.width = pos.width;
        div.style.height = pos.height;

        const img = document.createElement("img");
        img.src = fileUrl(obj.alpha_png);
        img.alt = obj.label;
        div.appendChild(img);

        bindLayerDrag(div, slide.page, obj);
        layersEl.appendChild(div);
      });
    }

    // 2. Live WYSIWYG Text Preview Overlay
    const textPrevEl = $("textPreviewContainer");
    textPrevEl.innerHTML = "";
    if (state.showTextPreview) {
      const boardHeight = $("slideBoard").clientHeight || 480;
      const pageHeightPt = (slide.height_in || 7.5) * 72;
      const ptToPxScale = boardHeight / Math.max(100, pageHeightPt);

      slide.text_edits.forEach((te) => {
        const showOnClean = state.bgView === "clean" && Boolean(slide.clean_bg_img);
        const mode = te.edit_mode || (te.erase_only ? "erase_only" : "overlay");
        // When Gemini already rendered this text seamlessly onto clean_bg_img, don't cover it with computer-font preview!
        if (mode === "gemini_render" && showOnClean) {
          return;
        }
        if (te.erase_only || mode === "erase_only") {
          if (!showOnClean) {
            const pos = bboxToPctStyle(te.bbox_1000);
            const blank = document.createElement("div");
            blank.className = "text-preview-item with-mask-bg";
            blank.style.top = pos.top;
            blank.style.left = pos.left;
            blank.style.width = pos.width;
            blank.style.height = pos.height;
            blank.style.background = "rgba(251, 250, 246, 0.94)";
            textPrevEl.appendChild(blank);
          }
          return;
        }
        const changed = (te.new_text || "").trim() !== (te.old_text || "").trim();
        if (!changed && !showOnClean) return;

        const pos = bboxToPctStyle(te.bbox_1000);
        const div = document.createElement("div");
        div.className = `text-preview-item ${showOnClean ? "" : "with-mask-bg"}`;
        div.style.top = pos.top;
        div.style.left = pos.left;
        div.style.width = pos.width;
        div.style.height = pos.height;
        div.style.color = te.color_hex || "#0F172A";
        div.style.fontWeight = te.bold ? "700" : "400";
        div.style.textAlign = te.align || "left";
        div.style.fontFamily =
          te.font_family === "DFKai-SB"
            ? '"DFKai-SB", "BiauKai", "標楷體", serif'
            : '"Microsoft JhengHei", "PingFang TC", sans-serif';
        div.style.fontSize = `${Math.max(10, Math.round((te.font_pt || 24) * ptToPxScale))}px`;
        div.textContent = te.new_text;
        textPrevEl.appendChild(div);
      });
    }

    // 3. Bounding Boxes Overlay
    const boxesEl = $("boxesOverlay");
    boxesEl.innerHTML = "";

    slide.text_edits.forEach((te) => {
      const pos = bboxToPctStyle(te.bbox_1000);
      const isSelected = state.selectedItem?.type === "text" && state.selectedItem?.id === te.id;
      const mode = te.edit_mode || (te.erase_only ? "erase_only" : "overlay");
      const modeCls = mode === "gemini_render" ? "mode-gemini" : mode === "erase_only" ? "mode-erase" : "";
      const box = document.createElement("div");
      box.className = `bbox-item type-text ${modeCls} ${isSelected ? "selected" : ""}`;
      box.style.top = pos.top;
      box.style.left = pos.left;
      box.style.width = pos.width;
      box.style.height = pos.height;
      box.dataset.type = "text";
      box.dataset.id = te.id;

      const labelText =
        mode === "gemini_render"
          ? `🎨 AI改字 ${te.id}`
          : mode === "erase_only"
            ? `🧹 留白 ${te.id}`
            : `改字 ${te.id}`;
      box.innerHTML = `<span class="bbox-tag">${escapeHtml(labelText)}</span>`;
      box.addEventListener("click", (e) => {
        if (state.tool !== "select") return;
        e.stopPropagation();
        state.selectedItem = { type: "text", id: te.id };
        switchRightTab("edit");
        renderAll();
      });
      boxesEl.appendChild(box);
    });

    slide.extracted_objects.forEach((obj) => {
      const pos = bboxToPctStyle(obj.bbox_1000);
      const isSelected = state.selectedItem?.type === "object" && state.selectedItem?.id === obj.id;
      const hasLayer = Boolean(obj.selected && obj.alpha_png && state.showObjectLayers);
      const box = document.createElement("div");
      box.className = `bbox-item type-object ${isSelected ? "selected" : ""} ${hasLayer ? "has-layer" : ""}`;
      box.style.top = pos.top;
      box.style.left = pos.left;
      box.style.width = pos.width;
      box.style.height = pos.height;
      box.dataset.type = "object";
      box.dataset.id = obj.id;

      const badgePrefix = obj.alpha_png ? "✅" : obj.selected ? "🧩" : "○";
      box.innerHTML = `<span class="bbox-tag">${badgePrefix} ${escapeHtml(obj.label)}</span>`;
      box.addEventListener("click", (e) => {
        if (state.tool !== "select") return;
        e.stopPropagation();
        state.selectedItem = { type: "object", id: obj.id };
        switchRightTab("edit");
        renderAll();
      });
      boxesEl.appendChild(box);
    });
  }

  function bindLayerDrag(el, page, obj) {
    el.addEventListener("pointerdown", (e) => {
      if (state.tool !== "select") return;
      e.stopPropagation();
      e.preventDefault();

      state.selectedItem = { type: "object", id: obj.id };
      renderRightInspector(getCurrentSlide());

      const boardRect = $("slideBoard").getBoundingClientRect();
      const startX = e.clientX;
      const startY = e.clientY;
      const key = `${page}_${obj.id}`;
      const initOff = state.dragOffsets[key] || { dxPct: 0, dyPct: 0 };
      const pos = bboxToPctStyle(obj.bbox_1000);

      el.classList.add("dragging");
      el.setPointerCapture(e.pointerId);

      const onMove = (ev) => {
        const dxPct = initOff.dxPct + ((ev.clientX - startX) / boardRect.width) * 100;
        const dyPct = initOff.dyPct + ((ev.clientY - startY) / boardRect.height) * 100;
        state.dragOffsets[key] = { dxPct, dyPct };
        el.style.left = `calc(${pos.left} + ${dxPct.toFixed(2)}%)`;
        el.style.top = `calc(${pos.top} + ${dyPct.toFixed(2)}%)`;
      };

      const onUp = () => {
        el.classList.remove("dragging");
        el.removeEventListener("pointermove", onMove);
        el.removeEventListener("pointerup", onUp);
      };

      el.addEventListener("pointermove", onMove);
      el.addEventListener("pointerup", onUp);
    });
  }

  function renderRightInspector(slide) {
    if (!slide) return;

    // 1. Selected Property Form
    const sel = state.selectedItem;
    const textObj = sel?.type === "text" ? slide.text_edits.find((t) => t.id === sel.id) : null;
    const extObj = sel?.type === "object" ? slide.extracted_objects.find((o) => o.id === sel.id) : null;

    $("noSelectionBox").classList.toggle("hidden", Boolean(textObj || extObj));
    $("textEditForm").classList.toggle("hidden", !textObj);
    $("objectEditForm").classList.toggle("hidden", !extObj);

    if (textObj) {
      const mode = textObj.edit_mode || (textObj.erase_only ? "erase_only" : "overlay");
      $("selectedBadge").textContent = `文字區 ${textObj.id}`;
      $("selectedBadge").className =
        mode === "gemini_render" ? "badge badge-purple" : mode === "erase_only" ? "badge badge-red" : "badge badge-blue";
      $("inputNewText").value = textObj.new_text || "";
      $("inputEraseOnly").checked = mode === "erase_only";
      $("newTextRow").classList.toggle("hidden", mode === "erase_only");
      document.querySelectorAll(".edit-mode-btn").forEach((b) => {
        b.classList.toggle("active", b.dataset.editMode === mode);
      });
      const modeHints = {
        overlay: "擦除原字後，由軟體疊加真正可編輯的微軟正黑體／標楷體文字方塊（適合 PPT 內文與動畫）。",
        gemini_render:
          "🎨 交由 Gemini Nano Banana 3.0 直接看原圖無縫重繪！完美沿用原藝術字／漸層／描邊／掃描質感與前後文排版，回傳底圖後絕不重複疊字。",
        erase_only: "🧹 將此框內原文字徹底擦除並補齊原背景／紙張顆粒，保持空白不補字。",
      };
      $("editModeHint").textContent = modeHints[mode] || modeHints.overlay;
      $("inputFontFamily").value = textObj.font_family === "DFKai-SB" ? "DFKai-SB" : "Microsoft JhengHei";
      $("inputFontPt").value = String(textObj.font_pt || 24);
      const hex = normalizeHex(textObj.color_hex || "#0F172A");
      $("inputColorHex").value = hex;
      $("inputColorPicker").value = hex;
      if ($("colorSwatchPreview")) $("colorSwatchPreview").style.background = hex;
      $("inputAlign").value = textObj.align || "left";
      $("inputBold").checked = Boolean(textObj.bold);
    } else if (extObj) {
      $("selectedBadge").textContent = `物件 ${extObj.id}`;
      $("selectedBadge").className = "badge badge-emerald";
      $("inputObjLabel").value = extObj.label || "";
      $("inputObjSelected").checked = Boolean(extObj.selected);

      const statusBox = $("objAssetStatusBox");
      if (extObj.alpha_png) {
        const rescueLabelMap = {
          true_alpha: "真透明 Alpha 通道",
          rescued_checkerboard: "已救援假棋盤格 → 真透明",
          rescued_white: "已救援白底 → 真透明",
          rescued_solid_bg: "已救援純色底 → 真透明",
        };
        const statusTxt = rescueLabelMap[extObj.alpha_status] || extObj.alpha_status || "已去背";
        statusBox.innerHTML = `
          <div class="asset-preview-row">
            <div class="checker-thumb"><img src="${fileUrl(extObj.alpha_png)}" alt="${escapeHtml(extObj.label)}" /></div>
            <div>
              <div><strong>✅ 已就緒（可在畫布拖曳測試）</strong></div>
              <div>透明檢測：${escapeHtml(statusTxt)}</div>
              <div>緊密座標：<code>[${extObj.bbox_1000.join(", ")}]</code></div>
            </div>
          </div>
          <div class="btn-row-2">
            <a class="btn btn-outline btn-xs" href="${fileUrl(extObj.alpha_png)}" target="_blank">🔍 檢視透明 PNG</a>
            ${extObj.vector_svg ? `<a class="btn btn-outline btn-xs" href="${fileUrl(extObj.vector_svg)}" target="_blank">📐 檢視彩色 SVG</a>` : ""}
          </div>
          <button id="clearSingleObjAssetBtn" class="btn btn-danger-ghost btn-xs btn-block" type="button">
            ✕ 清除此物件已回傳圖層（不匯出此圖層）
          </button>
        `;
        const clrBtn = $("clearSingleObjAssetBtn");
        if (clrBtn) {
          clrBtn.addEventListener("click", () => {
            extObj.alpha_png = null;
            extObj.vector_svg = null;
            extObj.raw_cutout_img = null;
            extObj.alpha_status = null;
            scheduleSaveCurrentSlide();
            renderAll();
            showToast(`已清除物件「${extObj.label}」的圖層。`, "info", 2000);
          });
        }
      } else {
        statusBox.innerHTML = `
          <div>⏳ 尚未抽離圖層（座標：<code>[${extObj.bbox_1000.join(", ")}]</code>）</div>
          <div>請切換至「🚀 拆解執行與回傳」分頁，執行全自動拆解或回傳去背圖。</div>
        `;
      }
    } else {
      $("selectedBadge").textContent = "未選取";
      $("selectedBadge").className = "badge badge-muted";
    }

    // 2. Proactive Object Checklist
    const objListEl = $("proactiveObjectList");
    $("objCountBadge").textContent = `${slide.extracted_objects.length} 個`;
    $("clearAllObjectsBtn").classList.toggle("hidden", slide.extracted_objects.length === 0);
    if (!slide.extracted_objects.length) {
      objListEl.innerHTML = `<div class="empty-card-msg">尚未偵測到物件，請點擊「AI 智慧掃描」或「手動框選抽離物件」。</div>`;
    } else {
      objListEl.innerHTML = "";
      slide.extracted_objects.forEach((obj) => {
        const isSel = sel?.type === "object" && sel?.id === obj.id;
        const row = document.createElement("div");
        row.className = `check-row ${isSel ? "obj-active" : ""}`;

        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = Boolean(obj.selected);
        cb.title = "勾選抽離為透明動畫物件";
        cb.addEventListener("change", () => {
          obj.selected = cb.checked;
          scheduleSaveCurrentSlide();
          renderAll();
        });

        const nameInput = document.createElement("input");
        nameInput.type = "text";
        nameInput.className = "obj-name-input";
        nameInput.value = obj.label;
        nameInput.addEventListener("focus", () => {
          state.selectedItem = { type: "object", id: obj.id };
          renderCanvas(slide);
        });
        nameInput.addEventListener("input", () => {
          obj.label = nameInput.value;
          if ($("inputObjLabel") && state.selectedItem?.id === obj.id) {
            $("inputObjLabel").value = obj.label;
          }
          scheduleSaveCurrentSlide();
          renderCanvas(slide);
        });

        const pill = document.createElement("span");
        pill.className = obj.alpha_png ? "badge badge-emerald" : "badge badge-amber";
        pill.textContent = obj.alpha_png ? "已就緒" : "待抽離";
        pill.style.cursor = "pointer";
        pill.addEventListener("click", () => {
          state.selectedItem = { type: "object", id: obj.id };
          renderAll();
        });

        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "btn-remove-row";
        cancelBtn.textContent = "取消";
        cancelBtn.title = "取消並移除此物件（不進入待抽離狀態）";
        cancelBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          slide.extracted_objects = slide.extracted_objects.filter((o) => o.id !== obj.id);
          if (state.selectedItem?.type === "object" && state.selectedItem?.id === obj.id) {
            state.selectedItem = null;
          }
          scheduleSaveCurrentSlide();
          renderAll();
          showToast(`已取消移除物件「${obj.label}」`, "info", 2000);
        });

        row.appendChild(cb);
        row.appendChild(nameInput);
        row.appendChild(pill);
        row.appendChild(cancelBtn);
        objListEl.appendChild(row);
      });
    }

    // 3. Text Edits Summary List
    const textListEl = $("textEditList");
    $("textCountBadge").textContent = `${slide.text_edits.length} 個`;
    $("clearAllTextsBtn").classList.toggle("hidden", slide.text_edits.length === 0);
    if (!slide.text_edits.length) {
      textListEl.innerHTML = `<div class="empty-card-msg">尚未標記文字修改區，可使用「手動框選改字」拉框新增。</div>`;
    } else {
      textListEl.innerHTML = "";
      slide.text_edits.forEach((te) => {
        const isSel = sel?.type === "text" && sel?.id === te.id;
        const row = document.createElement("div");
        row.className = `check-row ${isSel ? "active" : ""}`;
        const fontLabel = te.font_family === "DFKai-SB" ? "標楷體" : "正黑體";
        const mode = te.edit_mode || (te.erase_only ? "erase_only" : "overlay");
        const modeTag =
          mode === "gemini_render"
            ? '<span class="badge badge-purple">🎨AI改字</span>'
            : mode === "erase_only"
              ? '<span class="badge badge-red">🧹留白</span>'
              : `<span class="badge badge-blue">${escapeHtml(te.id)}</span>`;
        row.innerHTML = `
          ${modeTag}
          <div class="text-row-content">
            <div class="text-row-title">${mode === "erase_only" ? "🧹 僅刪除變成空白" : escapeHtml(te.new_text || "(未輸入新文字)")}</div>
            <div class="text-row-sub">原字：${escapeHtml(te.old_text || "手動框選區域")} ｜ ${mode === "gemini_render" ? "Gemini 無縫融合" : `${fontLabel} ${te.font_pt}pt`}</div>
          </div>
          <button class="btn-remove-row" type="button" title="取消此文字修改框">取消</button>
        `;
        row.querySelector(".text-row-content").addEventListener("click", () => {
          state.selectedItem = { type: "text", id: te.id };
          renderAll();
        });
        row.querySelector(".btn-remove-row").addEventListener("click", (e) => {
          e.stopPropagation();
          slide.text_edits = slide.text_edits.filter((t) => t.id !== te.id);
          if (state.selectedItem?.type === "text" && state.selectedItem?.id === te.id) {
            state.selectedItem = null;
          }
          scheduleSaveCurrentSlide();
          renderAll();
          showToast(`已取消文字區 ${te.id}`, "info", 1800);
        });
        textListEl.appendChild(row);
      });
    }
  }

  function renderUploadTargets(slide) {
    const sel = $("uploadTargetSelect");
    const prevVal = sel.value || "auto_batch";
    sel.innerHTML = `
      <option value="auto_batch">✨ 自動智慧辨識全部圖層（推薦：多圖層一次全選拖入！）</option>
      <option value="gemini_edited_page">🎨 Gemini 無縫改字成品（已畫好新字，自動關閉重複疊字！）</option>
      <option value="clean_bg">🖼️ 純淨無字底圖（留待軟體疊加可編輯文字框）</option>
    `;
    slide.extracted_objects.forEach((obj) => {
      const opt = document.createElement("option");
      opt.value = `object:${obj.id}`;
      opt.textContent = `🧩 強制指定為：物件 ${obj.id}（${obj.label}）`;
      sel.appendChild(opt);
    });
    if ([...sel.options].some((o) => o.value === prevVal)) {
      sel.value = prevVal;
    } else {
      sel.value = "auto_batch";
    }
  }

  function buildPromptCardEl(step, isHero = false) {
    const card = document.createElement("div");
    card.className = `prompt-card ${isHero ? "prompt-hero" : ""}`;
    const guideHtml =
      step.upload_hint || step.return_hint
        ? `<div class="prompt-human-guide">
            ${step.upload_hint ? `<div>📎 ${escapeHtml(step.upload_hint)}</div>` : ""}
            ${step.return_hint ? `<div>💾 ${escapeHtml(step.return_hint)}</div>` : ""}
          </div>`
        : "";
    card.innerHTML = `
      <div class="prompt-card-head">
        <strong>${escapeHtml(step.title)}</strong>
        <button class="btn ${isHero ? "btn-accent" : "btn-outline"} btn-xs copy-prompt-btn" type="button">📋 複製提示詞</button>
      </div>
      ${guideHtml}
      <div class="prompt-box-label">👇 點右上方按鈕直接複製以下純淨提示詞貼給 Gemini：</div>
      <pre class="prompt-pre">${escapeHtml(step.prompt)}</pre>
    `;
    const copyBtn = card.querySelector(".copy-prompt-btn");
    copyBtn.addEventListener("click", async () => {
      try {
        await copyTextSafe(step.prompt);
        copyBtn.textContent = "✅ 已複製！";
        if (step.step_id === "seamless_text_edit") {
          // Auto-switch dropzone target so returning Gemini's rewritten image NEVER double-draws text!
          $("uploadTargetSelect").value = "gemini_edited_page";
          showToast("已複製無縫改字提示詞！下方回傳目標已自動切為「🎨 Gemini 無縫改字成品（不重複疊字）」。", "success", 3800);
        } else {
          showToast(`已複製純淨 Gemini 提示詞！`, "success", 2200);
        }
        setTimeout(() => (copyBtn.textContent = "📋 複製提示詞"), 2000);
      } catch {
        showToast("瀏覽器阻擋自動複製，請手動選取文字複製。", "error");
      }
    });
    return card;
  }

  async function refreshPrompts() {
    const slide = getCurrentSlide();
    if (!slide) return;
    try {
      await saveCurrentSlideNow();
      const data = await apiFetch(`/api/slides/${slide.page}/prompts`);
      state.promptsData = data;
      const box = $("promptsContainer");
      box.innerHTML = "";

      const primaryStep = data.steps.find((s) => s.primary) || data.steps[0];
      const fallbackSteps = data.steps.filter((s) => s !== primaryStep);

      if (primaryStep) {
        box.appendChild(buildPromptCardEl(primaryStep, true));
      }

      if (fallbackSteps.length) {
        const details = document.createElement("details");
        details.className = "fallback-prompts-details";
        details.innerHTML = `<summary>🔧 備用：若只需單獨重抽底圖或某一個物件，點此展開（共 ${fallbackSteps.length} 項）</summary>`;
        const inner = document.createElement("div");
        inner.className = "fallback-prompts-body";
        fallbackSteps.forEach((step) => inner.appendChild(buildPromptCardEl(step, false)));
        details.appendChild(inner);
        box.appendChild(details);
      }
    } catch (err) {
      showToast(`提示詞產生失敗：${err.message}`, "error");
    }
  }

  async function copyTextSafe(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      return;
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function normalizeHex(hex) {
    const m = String(hex || "").trim().match(/^#?([0-9a-fA-F]{6})$/);
    return m ? `#${m[1].toUpperCase()}` : "#0F172A";
  }

  /* ==================== DRAWING BBOXES ON CANVAS ==================== */

  function setupCanvasDrawing() {
    const board = $("slideBoard");
    const marquee = $("drawMarquee");
    let drawing = false;
    let startX = 0;
    let startY = 0;
    let rect = null;

    board.addEventListener("pointerdown", (e) => {
      if (state.tool === "select") {
        // Click empty board clears selection
        if (e.target === board || e.target === $("boxesOverlay")) {
          state.selectedItem = null;
          renderAll();
        }
        return;
      }
      if (e.button !== 0) return;

      rect = board.getBoundingClientRect();
      startX = Math.max(0, Math.min(rect.width, e.clientX - rect.left));
      startY = Math.max(0, Math.min(rect.height, e.clientY - rect.top));
      drawing = true;

      marquee.classList.remove("hidden");
      marquee.classList.toggle("mode-object", state.tool === "draw_object");
      marquee.style.left = `${startX}px`;
      marquee.style.top = `${startY}px`;
      marquee.style.width = "0px";
      marquee.style.height = "0px";
      board.setPointerCapture(e.pointerId);
    });

    board.addEventListener("pointermove", (e) => {
      if (!drawing || !rect) return;
      const curX = Math.max(0, Math.min(rect.width, e.clientX - rect.left));
      const curY = Math.max(0, Math.min(rect.height, e.clientY - rect.top));
      const x1 = Math.min(startX, curX);
      const y1 = Math.min(startY, curY);
      const w = Math.abs(curX - startX);
      const h = Math.abs(curY - startY);
      marquee.style.left = `${x1}px`;
      marquee.style.top = `${y1}px`;
      marquee.style.width = `${w}px`;
      marquee.style.height = `${h}px`;
    });

    board.addEventListener("pointerup", (e) => {
      if (!drawing || !rect) return;
      drawing = false;
      marquee.classList.add("hidden");

      const curX = Math.max(0, Math.min(rect.width, e.clientX - rect.left));
      const curY = Math.max(0, Math.min(rect.height, e.clientY - rect.top));
      const x1 = Math.min(startX, curX);
      const y1 = Math.min(startY, curY);
      const x2 = Math.max(startX, curX);
      const y2 = Math.max(startY, curY);

      if (x2 - x1 < 12 || y2 - y1 < 12) return;

      const bbox = [
        Math.round((y1 / rect.height) * 1000),
        Math.round((x1 / rect.width) * 1000),
        Math.round((y2 / rect.height) * 1000),
        Math.round((x2 / rect.width) * 1000),
      ];

      const slide = getCurrentSlide();
      if (!slide) return;

      if (state.tool === "draw_text") {
        const nextNum = slide.text_edits.length + 1;
        const tsTail = Date.now().toString().slice(-3);
        const newId = `t${nextNum}_${tsTail}`;
        const newItem = {
          id: newId,
          bbox_1000: bbox,
          old_text: "正在辨識框內原文字與字體...",
          new_text: "",
          erase_only: false,
          font_family: "Microsoft JhengHei",
          font_pt: 24,
          bold: false,
          color_hex: "#0F172A",
          align: "left",
        };
        slide.text_edits.push(newItem);
        state.selectedItem = { type: "text", id: newId };
        setTool("select");
        switchRightTab("edit");
        renderAll();
        showToast("已框選文字區，正在自動辨識原文字、字體與多格式列...", "info", 2200);

        // Auto-extract original text, font family (標楷體/正黑體), and auto-split multi-format lines!
        const pageNum = slide.page;
        const isApi = state.mode === "api" && Boolean(state.apiKey.trim());
        apiFetch(`/api/slides/${pageNum}/extract-region-text`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            bbox_1000: bbox,
            mode: isApi ? "api" : "zero_api",
            api_key: isApi ? state.apiKey.trim() : null,
            auto_split: true,
          }),
        })
          .then((res) => {
            const curSlide = state.project?.slides?.find((s) => s.page === pageNum);
            if (!curSlide) return;
            const idx = curSlide.text_edits.findIndex((t) => t.id === newId);
            if (idx === -1) return;

            const segs = Array.isArray(res.segments) ? res.segments : [];
            if (segs.length > 1) {
              // Automatically split into multiple independent TextEdits with distinct styles!
              const splitEdits = segs.map((seg, i) => ({
                id: `${newId}_${i + 1}`,
                bbox_1000: seg.bbox_1000,
                old_text: seg.text,
                new_text: seg.text,
                erase_only: false,
                font_family: seg.font_family === "DFKai-SB" ? "DFKai-SB" : "Microsoft JhengHei",
                font_pt: seg.font_pt || 20,
                bold: Boolean(seg.bold),
                color_hex: seg.color_hex || "#0F172A",
                align: seg.align || "left",
              }));
              curSlide.text_edits.splice(idx, 1, ...splitEdits);
              state.selectedItem = { type: "text", id: splitEdits[0].id };
              scheduleSaveCurrentSlide();
              renderAll();
              showToast(
                `✨ 偵測到 ${splitEdits.length} 種不同格式（字體／大小／顏色），已自動分割為 ${splitEdits.length} 個獨立文字框！`,
                "success",
                4500
              );
              return;
            }

            const target = curSlide.text_edits[idx];
            const seg = segs[0];
            const detected = (seg?.text || res.text || "").trim();
            target.old_text = detected || "手動框選文字區";
            if (!target.new_text) {
              target.new_text = detected || "";
            }
            // Keep the teacher's manually drawn bbox intact (never shrink a manual box to a partial OCR sub-box!)
            target.font_family =
              (seg?.font_family || res.font_family) === "DFKai-SB" ? "DFKai-SB" : "Microsoft JhengHei";
            if (seg?.font_pt || res.font_pt) target.font_pt = seg?.font_pt || res.font_pt;
            if (seg?.color_hex || res.color_hex) target.color_hex = seg?.color_hex || res.color_hex;
            if (seg?.bold !== undefined) target.bold = Boolean(seg.bold);
            scheduleSaveCurrentSlide();
            renderAll();
            if (detected) {
              const fontZh = target.font_family === "DFKai-SB" ? "標楷體" : "微軟正黑體";
              const preview = detected.replace(/\n/g, " ").slice(0, 20);
              showToast(`已自動帶出原文字（偵測字體：${fontZh}）：「${preview}」`, "success", 3600);
            } else {
              showToast("此框內未偵測到文字，請直接在右側輸入新文字（或勾選刪除變空白）。", "info", 2800);
            }
          })
          .catch(() => {
            newItem.old_text = "手動框選文字區";
            scheduleSaveCurrentSlide();
            renderAll();
          });
        return;
      } else if (state.tool === "draw_object") {
        const nextNum = slide.extracted_objects.length + 1;
        const newId = `obj${nextNum}_${Date.now().toString().slice(-3)}`;
        slide.extracted_objects.push({
          id: newId,
          label: `手動抽離物件 ${nextNum}`,
          selected: true,
          is_full_canvas_layer: false,
          bbox_1000: bbox,
          raw_cutout_img: null,
          alpha_png: null,
          vector_svg: null,
          alpha_status: null,
        });
        state.selectedItem = { type: "object", id: newId };
        showToast("已新增手動抽離物件框！可在右側命名為中文圖層名。", "success");
      }

      setTool("select");
      switchRightTab("edit");
      scheduleSaveCurrentSlide();
      renderAll();
    });
  }

  /* ==================== ACTIONS ==================== */

  async function loadDemoProject() {
    setLoading(true, "正在產生並拆解「光合作用教學 3 頁 PDF」（2560px 高畫質）...");
    try {
      const data = await apiFetch("/api/project/demo", { method: "POST" });
      state.project = data.project;
      state.currentPage = 1;
      state.selectedItem = null;
      state.dragOffsets = {};
      state.bgView = "original";
      state.cacheBust = Date.now();
      renderAll();
      showToast(data.message || "已載入範例簡報！", "success");
    } catch (err) {
      showToast(`載入範例失敗：${err.message}`, "error");
    } finally {
      setLoading(false);
    }
  }

  async function loadDemoA4Project() {
    setLoading(true, "正在產生並載入「A4 直式掃描考卷範例」（標楷體＋微軟正黑體＋表格）...");
    try {
      const data = await apiFetch("/api/project/demo-a4", { method: "POST" });
      state.project = data.project;
      state.currentPage = 1;
      state.selectedItem = null;
      state.dragOffsets = {};
      state.bgView = "original";
      state.cacheBust = Date.now();
      renderAll();
      showToast(data.message || "已載入 A4 掃描考卷範例！", "success", 4500);
    } catch (err) {
      showToast(`載入 A4 範例失敗：${err.message}`, "error");
    } finally {
      setLoading(false);
    }
  }

  async function uploadPdfFile(file) {
    if (!file) return;
    setLoading(true, `正在高畫質解析「${file.name}」（支援 PDF / PPT / 圖片 / A4）...`);
    try {
      const fd = new FormData();
      fd.append("file", file);
      const data = await apiFetch("/api/project/upload", { method: "POST", body: fd });
      state.project = data.project;
      state.currentPage = 1;
      state.selectedItem = null;
      state.dragOffsets = {};
      state.bgView = "original";
      state.cacheBust = Date.now();
      renderAll();
      showToast(data.message || "檔案匯入成功！", "success");
    } catch (err) {
      showToast(`檔案上傳失敗：${err.message}`, "error");
    } finally {
      setLoading(false);
    }
  }

  async function scanCurrentSlide() {
    const slide = getCurrentSlide();
    if (!slide) return;
    const isApi = state.mode === "api" && Boolean(state.apiKey.trim());
    setLoading(
      true,
      isApi ? "正在呼叫 gemini-3.8-flash 智慧掃描文字與插圖座標..." : "正在執行本機智慧區塊掃描..."
    );
    try {
      const data = await apiFetch(`/api/slides/${slide.page}/scan`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          mode: isApi ? "api" : "zero_api",
          api_key: isApi ? state.apiKey.trim() : null,
        }),
      });
      state.project = data.project;
      state.cacheBust = Date.now();
      renderAll();
      const srcLabel =
        data.source === "gemini-3.8-flash"
          ? "Gemini 3.8 Flash AI 掃描完成"
          : "本機智慧掃描完成（填入金鑰可啟用 Gemini 3.8 Flash）";
      showToast(
        `${srcLabel}：找到 ${data.slide.text_edits.length} 個文字區、${data.slide.extracted_objects.length} 個插圖物件！`,
        "success"
      );
    } catch (err) {
      showToast(`掃描失敗：${err.message}`, "error");
    } finally {
      setLoading(false);
    }
  }

  async function handleLayerFilesUpload(fileList) {
    const slide = getCurrentSlide();
    const files = Array.from(fileList || []).filter((f) => f && f.size > 0);
    if (!slide || !files.length) return;

    const targetVal = $("uploadTargetSelect").value;
    const useBatch = (targetVal === "auto_batch" || files.length > 1) && targetVal !== "gemini_edited_page";

    setLoading(
      true,
      useBatch
        ? `正在一次智慧辨識並處理 ${files.length} 張圖層（分辨底圖／空間對位／真透明救援＋SVG）...`
        : `正在處理回傳圖層「${files[0].name}」...`
    );

    try {
      await saveCurrentSlideNow();
      let data;
      if (useBatch) {
        const fd = new FormData();
        files.forEach((f) => fd.append("files", f));
        data = await apiFetch(`/api/slides/${slide.page}/upload-layers-batch`, {
          method: "POST",
          body: fd,
        });
      } else {
        const fd = new FormData();
        fd.append("file", files[0]);
        if (targetVal === "gemini_edited_page") {
          fd.append("target_type", "gemini_edited_page");
        } else if (targetVal === "clean_bg") {
          fd.append("target_type", "clean_bg");
        } else if (targetVal.startsWith("object:")) {
          fd.append("target_type", "object");
          fd.append("object_id", targetVal.slice("object:".length));
        }
        data = await apiFetch(`/api/slides/${slide.page}/upload-layer`, {
          method: "POST",
          body: fd,
        });
      }

      state.project = data.project;
      state.cacheBust = Date.now();
      if (getCurrentSlide()?.clean_bg_img) {
        state.bgView = "clean";
      }
      renderAll();
      showToast(data.message || "圖層回傳成功！", "success", 5200);
    } catch (err) {
      showToast(`圖層回傳失敗：${err.message}`, "error");
    } finally {
      setLoading(false);
    }
  }

  async function simulateReturnCurrentSlide() {
    const slide = getCurrentSlide();
    if (!slide) return;
    const fakeChecker = $("simCheckerboardCheck").checked;
    setLoading(true, "正在執行乾淨底圖合成、真透明救援、緊密裁切與彩色 SVG 向量化...");
    try {
      await saveCurrentSlideNow();
      const data = await apiFetch(`/api/slides/${slide.page}/simulate-return`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          target: "all",
          simulate_fake_checkerboard: fakeChecker,
        }),
      });
      state.project = data.project;
      state.cacheBust = Date.now();
      state.bgView = "clean";
      state.dragOffsets = {};
      renderAll();
      showToast(data.message || "模擬回傳完成！現在可在畫布上直接拖曳透明物件！", "success", 4500);
    } catch (err) {
      showToast(`處理失敗：${err.message}`, "error");
    } finally {
      setLoading(false);
    }
  }

  async function runApiAutoProcess() {
    const slide = getCurrentSlide();
    if (!slide) return;
    const key = (state.apiKey || "").trim();
    if (!key) {
      showToast("請先點擊頂部「🔑 金鑰設定」輸入 Gemini API Key。", "error");
      openSettingsModal();
      return;
    }
    const strategy = document.querySelector('input[name="apiStrategy"]:checked')?.value || "mask_and_cutout";
    const includeSvg = $("apiIncludeSvgLayering").checked;

    setLoading(true, "正在呼叫 gemini-nano-banana-3 (v1beta) 執行高畫質圖層拆解（最多 360 秒）...");
    try {
      await saveCurrentSlideNow();
      const data = await apiFetch(`/api/slides/${slide.page}/auto-process`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          api_key: key,
          strategy,
          include_svg_layering: includeSvg,
        }),
      });
      state.project = data.project;
      state.cacheBust = Date.now();
      if (getCurrentSlide()?.clean_bg_img) {
        state.bgView = "clean";
      }
      renderAll();
      showToast(data.message || "API 全自動拆解完成！", "success", 5000);
    } catch (err) {
      showToast(`API 執行失敗：${err.message}`, "error", 5500);
    } finally {
      setLoading(false);
    }
  }

  async function scanWatchIn(silent = false) {
    if (!state.project) return;
    try {
      const data = await apiFetch(`/api/watch-in/scan?page=${state.currentPage || 1}`, { method: "POST" });
      if (data.count > 0) {
        state.project = data.project;
        state.cacheBust = Date.now();
        if (getCurrentSlide()?.clean_bg_img) {
          state.bgView = "clean";
        }
        renderAll();
        const details = data.ingested.map((x) => x.detail).join("；");
        showToast(`📂 watch_in 自動收件 ${data.count} 檔：${details}`, "success", 5000);
      } else if (!silent) {
        showToast("workspace/watch_in 目前沒有新的圖片檔案。", "info", 2200);
      }
    } catch (err) {
      if (!silent) showToast(`掃描 watch_in 失敗：${err.message}`, "error");
    }
  }

  async function triggerDownload(url, fallbackName) {
    try {
      await saveCurrentSlideNow();
      setLoading(true, "正在組裝匯出檔案...");
      const resp = await fetch(url);
      if (!resp.ok) {
        const j = await resp.json().catch(() => ({}));
        throw new Error(j.detail || `HTTP ${resp.status}`);
      }
      const blob = await resp.blob();
      const cd = resp.headers.get("content-disposition") || "";
      let filename = fallbackName;
      const m = cd.match(/filename\*=UTF-8''([^;]+)/i);
      if (m) filename = decodeURIComponent(m[1]);

      const a = document.createElement("a");
      const objUrl = URL.createObjectURL(blob);
      a.href = objUrl;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(objUrl), 2000);
      showToast(`已開始下載「${filename}」！`, "success");
    } catch (err) {
      showToast(`匯出下載失敗：${err.message}`, "error");
    } finally {
      setLoading(false);
    }
  }

  function openSettingsModal() {
    $("apiKeyInput").value = state.apiKey || "";
    $("settingsModal").classList.remove("hidden");
  }

  function closeSettingsModal() {
    $("settingsModal").classList.add("hidden");
  }

  /* ==================== EVENT WIRING ==================== */

  function bindEvents() {
    // Mode switcher
    document.querySelectorAll(".mode-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.mode = btn.dataset.mode;
        localStorage.setItem("nb_ppt_mode", state.mode);
        updateModeUI();
        switchRightTab("execute");
        showToast(
          state.mode === "api" ? "已切換為「API 全自動模式」" : "已切換為「零 API 網頁協作模式（免金鑰）」",
          "info",
          2000
        );
      });
    });

    // Settings modal
    $("openSettingsBtn").addEventListener("click", openSettingsModal);
    $("closeSettingsBtn").addEventListener("click", closeSettingsModal);
    $("settingsModal").addEventListener("click", (e) => {
      if (e.target === $("settingsModal")) closeSettingsModal();
    });
    $("saveSettingsBtn").addEventListener("click", () => {
      state.apiKey = $("apiKeyInput").value.trim();
      localStorage.setItem("nb_ppt_api_key", state.apiKey);
      updateModeUI();
      closeSettingsModal();
      showToast(state.apiKey ? "API 金鑰已儲存！" : "已清空 API 金鑰。", "success");
    });
    $("clearApiKeyBtn").addEventListener("click", () => {
      $("apiKeyInput").value = "";
      state.apiKey = "";
      localStorage.removeItem("nb_ppt_api_key");
      updateModeUI();
      showToast("已清除 API 金鑰。", "info");
    });

    // Demo & Universal file upload (PDF / PPT / Image)
    $("loadDemoBtn").addEventListener("click", loadDemoProject);
    $("welcomeDemoBtn").addEventListener("click", loadDemoProject);
    $("loadDemoA4Btn").addEventListener("click", loadDemoA4Project);
    $("welcomeDemoA4Btn").addEventListener("click", loadDemoA4Project);
    $("pdfFileInput").addEventListener("change", (e) => {
      const file = e.target.files?.[0];
      if (file) uploadPdfFile(file);
      e.target.value = "";
    });

    // Canvas toolbar
    $("scanSlideBtn").addEventListener("click", scanCurrentSlide);
    document.querySelectorAll(".tool-btn").forEach((btn) => {
      btn.addEventListener("click", () => setTool(btn.dataset.tool));
    });

    $("viewOrigBgBtn").addEventListener("click", () => {
      state.bgView = "original";
      renderAll();
    });
    $("viewCleanBgBtn").addEventListener("click", () => {
      if (getCurrentSlide()?.clean_bg_img) {
        state.bgView = "clean";
        renderAll();
      }
    });
    $("clearCleanBgBtn").addEventListener("click", () => {
      const slide = getCurrentSlide();
      if (!slide || !slide.clean_bg_img) return;
      slide.clean_bg_img = null;
      state.bgView = "original";
      scheduleSaveCurrentSlide();
      renderAll();
      showToast("已清除本頁回傳底圖，恢復使用原圖！", "info", 2400);
    });

    $("toggleTextPreview").addEventListener("change", (e) => {
      state.showTextPreview = e.target.checked;
      renderAll();
    });
    $("toggleObjectLayers").addEventListener("change", (e) => {
      state.showObjectLayers = e.target.checked;
      renderAll();
    });

    $("playAnimBtn").addEventListener("click", () => {
      document.querySelectorAll(".draggable-layer").forEach((el, idx) => {
        el.classList.remove("anim-play");
        void el.offsetWidth;
        el.style.animationDelay = `${idx * 0.18}s`;
        el.classList.add("anim-play");
      });
      showToast("🎬 正在試播獨立透明物件動畫手感！", "info", 2200);
    });

    $("resetPosBtn").addEventListener("click", () => {
      const slide = getCurrentSlide();
      if (!slide) return;
      slide.extracted_objects.forEach((o) => {
        delete state.dragOffsets[`${slide.page}_${o.id}`];
      });
      renderCanvas(slide);
      showToast("已將所有透明物件歸回精準原始座標！", "info", 1800);
    });

    // Right panel tabs
    $("tabEditBtn").addEventListener("click", () => switchRightTab("edit"));
    $("tabExecuteBtn").addEventListener("click", () => switchRightTab("execute"));

    // Property editor inputs: Text
    const updateSelectedText = (mutator) => {
      const slide = getCurrentSlide();
      if (!slide || state.selectedItem?.type !== "text") return;
      const te = slide.text_edits.find((t) => t.id === state.selectedItem.id);
      if (!te) return;
      mutator(te);
      scheduleSaveCurrentSlide();
      renderCanvas(slide);
      // Update summary list without stealing input focus
      const listItems = $("textEditList").querySelectorAll(".check-row");
      const idx = slide.text_edits.indexOf(te);
      if (listItems[idx]) {
        const titleEl = listItems[idx].querySelector(".text-row-title");
        if (titleEl) {
          titleEl.textContent = te.erase_only ? "🧹 僅擦除原文字" : te.new_text || "(未輸入新文字)";
        }
      }
    };

    $("inputNewText").addEventListener("input", (e) => updateSelectedText((te) => (te.new_text = e.target.value)));
    document.querySelectorAll(".edit-mode-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextMode = btn.dataset.editMode;
        updateSelectedText((te) => {
          te.edit_mode = nextMode;
          te.erase_only = nextMode === "erase_only";
        });
        renderAll();
      });
    });
    $("inputEraseOnly").addEventListener("change", (e) => {
      updateSelectedText((te) => {
        te.erase_only = e.target.checked;
        te.edit_mode = e.target.checked ? "erase_only" : "overlay";
      });
      renderAll();
    });
    $("inputFontFamily").addEventListener("change", (e) => {
      updateSelectedText((te) => (te.font_family = e.target.value));
    });
    $("inputFontPt").addEventListener("input", (e) => {
      const v = Math.max(8, Math.min(96, parseInt(e.target.value, 10) || 24));
      updateSelectedText((te) => (te.font_pt = v));
    });
    $("inputColorPicker").addEventListener("input", (e) => {
      applyPickedColor(normalizeHex(e.target.value));
    });
    $("inputColorHex").addEventListener("input", (e) => {
      if (/^#[0-9a-fA-F]{6}$/.test(e.target.value.trim())) {
        applyPickedColor(normalizeHex(e.target.value), false);
      }
    });
    $("colorSwatchTrigger").addEventListener("click", () => {
      openWinColorPalette($("inputColorHex").value || "#0F172A");
    });

    function applyPickedColor(hex, updateHexInput = true) {
      const clean = normalizeHex(hex);
      if (updateHexInput) $("inputColorHex").value = clean;
      $("inputColorPicker").value = clean;
      if ($("colorSwatchPreview")) $("colorSwatchPreview").style.background = clean;
      updateSelectedText((te) => (te.color_hex = clean));
    }

    setupWinColorPalette(applyPickedColor);
    $("inputAlign").addEventListener("change", (e) => updateSelectedText((te) => (te.align = e.target.value)));
    $("inputBold").addEventListener("change", (e) => updateSelectedText((te) => (te.bold = e.target.checked)));

    $("deleteSelectedTextBtn").addEventListener("click", () => {
      const slide = getCurrentSlide();
      if (!slide || state.selectedItem?.type !== "text") return;
      slide.text_edits = slide.text_edits.filter((t) => t.id !== state.selectedItem.id);
      state.selectedItem = null;
      scheduleSaveCurrentSlide();
      renderAll();
      showToast("已刪除文字修改區。", "info");
    });

    // Property editor inputs: Object
    $("inputObjLabel").addEventListener("input", (e) => {
      const slide = getCurrentSlide();
      if (!slide || state.selectedItem?.type !== "object") return;
      const obj = slide.extracted_objects.find((o) => o.id === state.selectedItem.id);
      if (!obj) return;
      obj.label = e.target.value;
      scheduleSaveCurrentSlide();
      renderCanvas(slide);
      renderUploadTargets(slide);
    });
    $("inputObjSelected").addEventListener("change", (e) => {
      const slide = getCurrentSlide();
      if (!slide || state.selectedItem?.type !== "object") return;
      const obj = slide.extracted_objects.find((o) => o.id === state.selectedItem.id);
      if (!obj) return;
      obj.selected = e.target.checked;
      scheduleSaveCurrentSlide();
      renderAll();
    });
    $("deleteSelectedObjBtn").addEventListener("click", () => {
      const slide = getCurrentSlide();
      if (!slide || state.selectedItem?.type !== "object") return;
      slide.extracted_objects = slide.extracted_objects.filter((o) => o.id !== state.selectedItem.id);
      state.selectedItem = null;
      scheduleSaveCurrentSlide();
      renderAll();
      showToast("已刪除物件抽離框。", "info");
    });

    // Clear all objects & clear all texts buttons
    $("clearAllObjectsBtn").addEventListener("click", () => {
      const slide = getCurrentSlide();
      if (!slide || !slide.extracted_objects.length) return;
      slide.extracted_objects = [];
      if (state.selectedItem?.type === "object") {
        state.selectedItem = null;
      }
      scheduleSaveCurrentSlide();
      renderAll();
      showToast("已全部取消本頁待抽離物件！", "info", 2400);
    });

    $("clearAllTextsBtn").addEventListener("click", () => {
      const slide = getCurrentSlide();
      if (!slide || !slide.text_edits.length) return;
      slide.text_edits = [];
      if (state.selectedItem?.type === "text") {
        state.selectedItem = null;
      }
      scheduleSaveCurrentSlide();
      renderAll();
      showToast("已全部取消本頁文字修改清單！", "info", 2400);
    });

    // Mode B controls
    $("refreshPromptsBtn").addEventListener("click", refreshPrompts);
    $("downloadOrigBtn").addEventListener("click", () => {
      const s = getCurrentSlide();
      if (s) triggerDownload(`/api/slides/${s.page}/original-image`, `第${s.page}頁_原圖.png`);
    });
    $("downloadGuideBtn").addEventListener("click", () => {
      const s = getCurrentSlide();
      if (s) triggerDownload(`/api/slides/${s.page}/annotated-guide`, `第${s.page}頁_標註輔助圖.png`);
    });
    $("downloadMaskBtn").addEventListener("click", () => {
      const s = getCurrentSlide();
      if (s) triggerDownload(`/api/slides/${s.page}/hard-mask`, `第${s.page}頁_黑白硬遮罩.png`);
    });

    // Drag & Drop Layer Return Zone
    const dz = $("layerDropzone");
    const lInput = $("layerFileInput");
    dz.addEventListener("click", () => lInput.click());
    dz.addEventListener("dragover", (e) => {
      e.preventDefault();
      dz.classList.add("dragover");
    });
    dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
    dz.addEventListener("drop", (e) => {
      e.preventDefault();
      dz.classList.remove("dragover");
      if (e.dataTransfer?.files?.length) {
        handleLayerFilesUpload(e.dataTransfer.files);
      }
    });
    lInput.addEventListener("change", (e) => {
      if (e.target.files?.length) {
        handleLayerFilesUpload(e.target.files);
      }
      e.target.value = "";
    });

    $("simulateReturnBtn").addEventListener("click", simulateReturnCurrentSlide);
    $("scanWatchInBtn").addEventListener("click", () => scanWatchIn(false));

    // Mode A execute
    $("runApiAutoBtn").addEventListener("click", runApiAutoProcess);

    // Exports & Dropdown menu
    const exportMenu = $("exportMenu");
    $("exportMoreBtn").addEventListener("click", (e) => {
      e.stopPropagation();
      exportMenu.classList.toggle("hidden");
    });
    document.addEventListener("click", () => exportMenu.classList.add("hidden"));

    $("exportPptxBtn").addEventListener("click", () => {
      triggerDownload("/api/export/pptx", "圖文拆剪師_分層動畫簡報.pptx");
    });
    $("exportPdfBtn").addEventListener("click", () => {
      exportMenu.classList.add("hidden");
      triggerDownload("/api/export/pdf?scan_blend=true", "無縫修改版.pdf");
    });
    $("exportMergedPngBtn").addEventListener("click", () => {
      exportMenu.classList.add("hidden");
      const page = state.currentPage || 1;
      const isScanDoc = state.project?.doc_type?.startsWith("a4") || false;
      triggerDownload(`/api/export/merged-image?page=${page}&scan_blend=${isScanDoc}`, `第${page}頁_合併輸出.png`);
    });
    $("exportMergedAllBtn").addEventListener("click", () => {
      exportMenu.classList.add("hidden");
      const isScanDoc = state.project?.doc_type?.startsWith("a4") || false;
      triggerDownload(`/api/export/merged-image?all_pages=true&scan_blend=${isScanDoc}`, "全部合併圖檔.zip");
    });
    $("exportZipBtn").addEventListener("click", () => {
      exportMenu.classList.add("hidden");
      triggerDownload("/api/export/assets-zip", "圖文拆剪師_PNG_SVG素材包.zip");
    });

    // Window resize recalculates WYSIWYG text preview scale
    window.addEventListener("resize", () => {
      const s = getCurrentSlide();
      if (s) renderCanvas(s);
    });

    setupCanvasDrawing();
  }

  /* ==================== CLASSIC WINDOWS COLOR PALETTE ==================== */

  const WIN_BASIC_48_COLORS = [
    "#FF8080", "#FFFF80", "#80FF80", "#00FF80", "#80FFFF", "#0080FF", "#FF80C0", "#FF80FF",
    "#FF0000", "#FFFF00", "#80FF00", "#00FF40", "#00FFFF", "#0080C0", "#8080C0", "#FF00FF",
    "#804040", "#FF8040", "#00FF00", "#008080", "#004080", "#8080FF", "#800040", "#FF0080",
    "#800000", "#FF8000", "#008000", "#008040", "#0000FF", "#0000A0", "#800080", "#8000FF",
    "#400000", "#804000", "#004000", "#004040", "#000080", "#000040", "#400040", "#400080",
    "#000000", "#334155", "#64748B", "#808080", "#94A3B8", "#C0C0C0", "#E2E8F0", "#FFFFFF",
  ];

  let winColorApplyFn = null;
  let winColorState = { h: 215, s: 0.64, v: 0.16, hex: "#0F172A" };
  let winRecentColors = JSON.parse(localStorage.getItem("nb_recent_colors") || "null") || [
    "#0F172A", "#B91C1C", "#059669", "#1D4ED8", "#70AD47", "#D97706", "#7C3AED", "#FFFFFF",
  ];

  function hexToRgbObj(hex) {
    const c = normalizeHex(hex).slice(1);
    return {
      r: parseInt(c.slice(0, 2), 16),
      g: parseInt(c.slice(2, 4), 16),
      b: parseInt(c.slice(4, 6), 16),
    };
  }

  function rgbToHexStr(r, g, b) {
    const clamp = (n) => Math.max(0, Math.min(255, Math.round(n)));
    return (
      "#" +
      [clamp(r), clamp(g), clamp(b)]
        .map((v) => v.toString(16).padStart(2, "0").toUpperCase())
        .join("")
    );
  }

  function rgbToHsv(r, g, b) {
    r /= 255; g /= 255; b /= 255;
    const max = Math.max(r, g, b), min = Math.min(r, g, b);
    const d = max - min;
    let h = 0;
    if (d !== 0) {
      if (max === r) h = 60 * (((g - b) / d) % 6);
      else if (max === g) h = 60 * ((b - r) / d + 2);
      else h = 60 * ((r - g) / d + 4);
    }
    if (h < 0) h += 360;
    const s = max === 0 ? 0 : d / max;
    return { h, s, v: max };
  }

  function hsvToRgb(h, s, v) {
    const c = v * s;
    const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
    const m = v - c;
    let r = 0, g = 0, b = 0;
    if (h < 60) [r, g, b] = [c, x, 0];
    else if (h < 120) [r, g, b] = [x, c, 0];
    else if (h < 180) [r, g, b] = [0, c, x];
    else if (h < 240) [r, g, b] = [0, x, c];
    else if (h < 300) [r, g, b] = [x, 0, c];
    else [r, g, b] = [c, 0, x];
    return {
      r: Math.round((r + m) * 255),
      g: Math.round((g + m) * 255),
      b: Math.round((b + m) * 255),
    };
  }

  function drawSvCanvas(hue) {
    const canvas = $("winSvCanvas");
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const h = canvas.height;
    const pure = hsvToRgb(hue, 1, 1);
    ctx.fillStyle = rgbToHexStr(pure.r, pure.g, pure.b);
    ctx.fillRect(0, 0, w, h);

    const whiteGrad = ctx.createLinearGradient(0, 0, w, 0);
    whiteGrad.addColorStop(0, "rgba(255,255,255,1)");
    whiteGrad.addColorStop(1, "rgba(255,255,255,0)");
    ctx.fillStyle = whiteGrad;
    ctx.fillRect(0, 0, w, h);

    const blackGrad = ctx.createLinearGradient(0, 0, 0, h);
    blackGrad.addColorStop(0, "rgba(0,0,0,0)");
    blackGrad.addColorStop(1, "rgba(0,0,0,1)");
    ctx.fillStyle = blackGrad;
    ctx.fillRect(0, 0, w, h);
  }

  function syncWinColorUI(applyLive = true) {
    const { h, s, v } = winColorState;
    const rgb = hsvToRgb(h, s, v);
    const hex = rgbToHexStr(rgb.r, rgb.g, rgb.b);
    winColorState.hex = hex;

    drawSvCanvas(h);
    $("winHueSlider").value = String(Math.round(h));
    $("winSvCursor").style.left = `${(s * 100).toFixed(1)}%`;
    $("winSvCursor").style.top = `${((1 - v) * 100).toFixed(1)}%`;
    $("winColorLiveSwatch").style.background = hex;
    $("winColorHexReadout").textContent = hex;
    $("winRgbR").value = String(rgb.r);
    $("winRgbG").value = String(rgb.g);
    $("winRgbB").value = String(rgb.b);

    document.querySelectorAll("#winBasicSwatches .win-swatch, #winRecentSwatches .win-swatch").forEach((b) => {
      b.classList.toggle("active", b.dataset.color === hex);
    });

    if (applyLive && winColorApplyFn) {
      winColorApplyFn(hex);
    }
  }

  function pushRecentColor(hex) {
    const clean = normalizeHex(hex);
    winRecentColors = [clean, ...winRecentColors.filter((c) => c !== clean)].slice(0, 8);
    localStorage.setItem("nb_recent_colors", JSON.stringify(winRecentColors));
    renderWinRecentSwatches();
  }

  function renderWinRecentSwatches() {
    const box = $("winRecentSwatches");
    if (!box) return;
    box.innerHTML = "";
    winRecentColors.forEach((col) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "win-swatch";
      b.dataset.color = col;
      b.style.background = col;
      b.title = col;
      b.addEventListener("click", () => {
        const rgb = hexToRgbObj(col);
        const hsv = rgbToHsv(rgb.r, rgb.g, rgb.b);
        winColorState = { ...hsv, hex: col };
        syncWinColorUI(true);
      });
      box.appendChild(b);
    });
  }

  function openWinColorPalette(initialHex) {
    const hex = normalizeHex(initialHex || "#0F172A");
    const rgb = hexToRgbObj(hex);
    const hsv = rgbToHsv(rgb.r, rgb.g, rgb.b);
    winColorState = { ...hsv, hex };
    renderWinRecentSwatches();
    syncWinColorUI(false);
    $("winColorModal").classList.remove("hidden");
  }

  function closeWinColorPalette() {
    pushRecentColor(winColorState.hex);
    $("winColorModal").classList.add("hidden");
  }

  function startCanvasEyedropper() {
    // Prefer native browser EyeDropper API when available; fall back to sampling directly from the slide image!
    if (window.EyeDropper) {
      const ed = new window.EyeDropper();
      ed.open()
        .then((res) => {
          if (res?.sRGBHex) {
            const hex = normalizeHex(res.sRGBHex);
            const rgb = hexToRgbObj(hex);
            winColorState = { ...rgbToHsv(rgb.r, rgb.g, rgb.b), hex };
            syncWinColorUI(true);
            pushRecentColor(hex);
            showToast(`💧 已吸取顏色 ${hex}`, "success", 2000);
          }
        })
        .catch(() => {});
      return;
    }

    // Fallback: click anywhere on the slide image to sample its exact RGB pixel!
    $("winColorModal").classList.add("hidden");
    const board = $("slideBoard");
    const imgEl = $("slideBaseImg");
    board.classList.add("eyedropper-active");
    showToast("💧 請直接點擊中央畫布上的任意文字或顏色吸取色碼（按 Esc 取消）", "info", 4000);

    const cleanup = () => {
      board.classList.remove("eyedropper-active");
      board.removeEventListener("click", onPick, true);
      window.removeEventListener("keydown", onEsc);
    };
    const onEsc = (ev) => {
      if (ev.key === "Escape") cleanup();
    };
    const onPick = (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      cleanup();
      try {
        const rect = board.getBoundingClientRect();
        const rx = (ev.clientX - rect.left) / rect.width;
        const ry = (ev.clientY - rect.top) / rect.height;
        const off = document.createElement("canvas");
        off.width = imgEl.naturalWidth || 1000;
        off.height = imgEl.naturalHeight || 562;
        const ctx = off.getContext("2d");
        ctx.drawImage(imgEl, 0, 0, off.width, off.height);
        const px = ctx.getImageData(
          Math.max(0, Math.min(off.width - 1, Math.round(rx * off.width))),
          Math.max(0, Math.min(off.height - 1, Math.round(ry * off.height))),
          1,
          1
        ).data;
        const hex = rgbToHexStr(px[0], px[1], px[2]);
        winColorState = { ...rgbToHsv(px[0], px[1], px[2]), hex };
        syncWinColorUI(true);
        pushRecentColor(hex);
        showToast(`💧 已從畫布吸取顏色 ${hex}`, "success", 2200);
      } catch {
        showToast("無法從畫布取樣顏色，請改用調色盤選色。", "error");
      }
    };
    board.addEventListener("click", onPick, true);
    window.addEventListener("keydown", onEsc);
  }

  function setupWinColorPalette(applyFn) {
    winColorApplyFn = applyFn;

    // Populate 48 classic Windows swatches
    const grid = $("winBasicSwatches");
    if (grid) {
      grid.innerHTML = "";
      WIN_BASIC_48_COLORS.forEach((col) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "win-swatch";
        b.dataset.color = col;
        b.style.background = col;
        b.title = col;
        b.addEventListener("click", () => {
          const rgb = hexToRgbObj(col);
          winColorState = { ...rgbToHsv(rgb.r, rgb.g, rgb.b), hex: col };
          syncWinColorUI(true);
        });
        grid.appendChild(b);
      });
    }

    // 2D SV spectrum drag
    const svWrap = $("winSvCanvas")?.parentElement;
    if (svWrap) {
      const updateFromEvent = (e) => {
        const r = svWrap.getBoundingClientRect();
        const s = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
        const v = Math.max(0, Math.min(1, 1 - (e.clientY - r.top) / r.height));
        winColorState.s = s;
        winColorState.v = v;
        syncWinColorUI(true);
      };
      let draggingSv = false;
      svWrap.addEventListener("pointerdown", (e) => {
        draggingSv = true;
        svWrap.setPointerCapture(e.pointerId);
        updateFromEvent(e);
      });
      svWrap.addEventListener("pointermove", (e) => {
        if (draggingSv) updateFromEvent(e);
      });
      svWrap.addEventListener("pointerup", () => (draggingSv = false));
    }

    $("winHueSlider")?.addEventListener("input", (e) => {
      winColorState.h = parseFloat(e.target.value) || 0;
      syncWinColorUI(true);
    });

    ["winRgbR", "winRgbG", "winRgbB"].forEach((id) => {
      $(id)?.addEventListener("input", () => {
        const r = parseInt($("winRgbR").value, 10) || 0;
        const g = parseInt($("winRgbG").value, 10) || 0;
        const b = parseInt($("winRgbB").value, 10) || 0;
        winColorState = { ...rgbToHsv(r, g, b), hex: rgbToHexStr(r, g, b) };
        syncWinColorUI(true);
      });
    });

    $("winEyedropperBtn")?.addEventListener("click", startCanvasEyedropper);
    $("winSystemPickerBtn")?.addEventListener("click", () => {
      $("inputColorPicker").value = winColorState.hex;
      $("inputColorPicker").click();
    });
    $("closeWinColorBtn")?.addEventListener("click", closeWinColorPalette);
    $("confirmWinColorBtn")?.addEventListener("click", closeWinColorPalette);
    $("winColorModal")?.addEventListener("click", (e) => {
      if (e.target === $("winColorModal")) closeWinColorPalette();
    });
  }

  /* ==================== INIT ==================== */

  function bindKeyboardShortcuts() {
    window.addEventListener("keydown", (e) => {
      const tag = (e.target?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select" || e.target?.isContentEditable) return;
      const modalOpen = ["winColorModal", "settingsModal"].some((mid) => $(mid) && !$(mid).classList.contains("hidden"));
      if (modalOpen) return;
      const slide = getCurrentSlide();
      if (!slide) return;

      if (e.key === "Escape") {
        if (state.tool !== "select") setTool("select");
        if (state.selectedItem) {
          state.selectedItem = null;
          renderAll();
        }
        return;
      }
      if ((e.key === "Delete" || e.key === "Backspace") && state.selectedItem) {
        e.preventDefault();
        const { type, id } = state.selectedItem;
        if (type === "text") {
          slide.text_edits = slide.text_edits.filter((t) => t.id !== id);
          showToast(`已移除文字區 ${id}`, "info", 1800);
        } else {
          slide.extracted_objects = slide.extracted_objects.filter((o) => o.id !== id);
          showToast(`已移除物件 ${id}`, "info", 1800);
        }
        state.selectedItem = null;
        scheduleSaveCurrentSlide();
        renderAll();
      }
    });

    // Don't lose the last edit if the tab is closed within the save debounce window
    window.addEventListener("pagehide", () => {
      if (dirtyPages.size) flushDirtySlides(true).catch(() => {});
    });
  }

  async function init() {
    bindEvents();
    bindKeyboardShortcuts();
    updateModeUI();
    try {
      const data = await apiFetch("/api/project");
      if (data.project) {
        state.project = data.project;
        state.currentPage = data.project.slides?.[0]?.page || 1;
        state.bgView = getCurrentSlide()?.clean_bg_img ? "clean" : "original";
      }
    } catch {
      // Fresh start
    }
    renderAll();

    // Gentle watch_in auto-poller every 5s when enabled
    state.watchTimer = setInterval(() => {
      if ($("autoWatchToggle")?.checked && state.project) {
        scanWatchIn(true);
      }
    }, 5000);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
