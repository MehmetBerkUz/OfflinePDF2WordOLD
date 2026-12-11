/**
 * %100 Çevrimdışı PDF -> Word (.docx) Dönüştürücü İstemcisi
 * Sıfır CDN, sıfır harici kütüphane — saf Vanilla JavaScript.
 */
(() => {
  "use strict";

  const state = {
    taskId: null,
    files: [],
    summary: null,
    health: null,
    eventSource: null,
    pendingLockedQueue: [],
    activeLockedFile: null,
    userOverrodeMode: false,
    isUploading: false,
  };

  const views = {
    upload: document.getElementById("viewUpload"),
    workspace: document.getElementById("viewWorkspace"),
    processing: document.getElementById("viewProcessing"),
    download: document.getElementById("viewDownload"),
  };

  const els = {
    toastContainer: document.getElementById("toastContainer"),
    dropZone: document.getElementById("dropZone"),
    fileInput: document.getElementById("fileInput"),
    btnSelectFiles: document.getElementById("btnSelectFiles"),
    maxSizeLabel: document.getElementById("maxSizeLabel"),

    queueCount: document.getElementById("queueCount"),
    queueMetaText: document.getElementById("queueMetaText"),
    fileGrid: document.getElementById("fileGrid"),
    btnAddMore: document.getElementById("btnAddMore"),
    btnResetQueue: document.getElementById("btnResetQueue"),

    preAnalysisAlert: document.getElementById("preAnalysisAlert"),
    preAnalysisAlertText: document.getElementById("preAnalysisAlertText"),
    tesseractNotice: document.getElementById("tesseractNotice"),
    tesseractNoticeText: document.getElementById("tesseractNoticeText"),
    cardTesseract: document.getElementById("cardTesseract"),
    radioTesseract: document.getElementById("radioTesseract"),
    cardRapidOCR: document.getElementById("cardRapidOCR"),
    radioRapidOCR: document.getElementById("radioRapidOCR"),
    ocrLangGroup: document.getElementById("ocrLangGroup"),
    ocrLangSelect: document.getElementById("ocrLangSelect"),
    btnConvert: document.getElementById("btnConvert"),

    procFileLabel: document.getElementById("procFileLabel"),
    progressBarWrap: document.getElementById("progressBarWrap"),
    progressFill: document.getElementById("progressFill"),
    procStageMessage: document.getElementById("procStageMessage"),
    procPercent: document.getElementById("procPercent"),
    btnCancel: document.getElementById("btnCancel"),

    downloadSubtitle: document.getElementById("downloadSubtitle"),
    btnDownloadFile: document.getElementById("btnDownloadFile"),
    btnDownloadLabel: document.getElementById("btnDownloadLabel"),
    statTotalPages: document.getElementById("statTotalPages"),
    statDigitalOcr: document.getElementById("statDigitalOcr"),
    statTablesFigures: document.getElementById("statTablesFigures"),
    statElapsed: document.getElementById("statElapsed"),
    resultMetaDetails: document.getElementById("resultMetaDetails"),
    resultWarnings: document.getElementById("resultWarnings"),
    btnCleanTempNow: document.getElementById("btnCleanTempNow"),
    btnStartNew: document.getElementById("btnStartNew"),

    passwordModal: document.getElementById("passwordModal"),
    pwFilename: document.getElementById("pwFilename"),
    passwordForm: document.getElementById("passwordForm"),
    pdfPasswordInput: document.getElementById("pdfPasswordInput"),
    btnTogglePwVis: document.getElementById("btnTogglePwVis"),
    pwErrorText: document.getElementById("pwErrorText"),
    btnCancelPassword: document.getElementById("btnCancelPassword"),
    btnSubmitPassword: document.getElementById("btnSubmitPassword"),
  };

  function showView(name) {
    Object.entries(views).forEach(([key, section]) => {
      section.classList.toggle("active", key === name);
    });
  }

  function showToast(message, type = "info") {
    const node = document.createElement("div");
    node.className = `toast ${type === "error" ? "toast-error" : type === "success" ? "toast-success" : ""}`;
    node.textContent = message;
    els.toastContainer.appendChild(node);
    setTimeout(() => {
      node.remove();
    }, 4500);
  }

  function formatBytes(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function getSelectedMode() {
    const checked = document.querySelector('input[name="conversionMode"]:checked');
    return checked ? checked.value : "no_ocr";
  }

  function setSelectedMode(modeValue) {
    const target = document.querySelector(`input[name="conversionMode"][value="${modeValue}"]`);
    if (target && !target.disabled) {
      target.checked = true;
    }
    syncModeUI();
  }

  function getSelectedFlowMode() {
    const checked = document.querySelector('input[name="flowMode"]:checked');
    return checked ? checked.value : "flowing";
  }

  function syncModeUI() {
    const mode = getSelectedMode();
    document.querySelectorAll(".radio-card").forEach((card) => {
      const cardMode = card.getAttribute("data-mode-card");
      card.classList.toggle("selected", cardMode === mode);
    });
    const usesOcr = mode !== "no_ocr";
    els.ocrLangGroup.classList.toggle("hidden", !usesOcr);
  }

  async function loadHealth() {
    try {
      const res = await fetch("/api/health");
      if (!res.ok) throw new Error("Sunucu sağlık yanıtı alınamadı.");
      const data = await res.json();
      state.health = data;
      els.maxSizeLabel.textContent = String(data.max_file_size_mb || 200);

      const tessAvailable = Boolean(data.ocr?.tesseract?.available);
      const rapidAvailable = Boolean(data.ocr?.rapidocr?.available);

      if (!tessAvailable) {
        els.radioTesseract.disabled = true;
        els.cardTesseract.classList.add("disabled");
        els.tesseractNotice.classList.remove("hidden");
        if (rapidAvailable) {
          els.tesseractNoticeText.textContent =
            "Bu bilgisayarda Tesseract OCR bulunamadı. Gömülü ONNX (RapidOCR) motoru otomatik olarak etkinleştirildi.";
          setSelectedMode("local_ocr_fast");
        } else {
          els.tesseractNoticeText.textContent =
            "Yerel OCR motoru bulunamadı. Yalnızca dijital metin dönüştürme modu kullanılabilir.";
          els.radioRapidOCR.disabled = true;
          els.cardRapidOCR.classList.add("disabled");
          setSelectedMode("no_ocr");
        }
      } else {
        els.tesseractNotice.classList.add("hidden");
        const langs = data.ocr.tesseract.languages || [];
        if (langs.length > 0 && !langs.includes("tur")) {
          els.tesseractNotice.classList.remove("hidden");
          els.tesseractNoticeText.textContent =
            "Tesseract kurulu ancak Türkçe (tur.traineddata) paketi eksik; mevcut dil paketleriyle çalışılacaktır.";
        }
        setSelectedMode("local_ocr_accurate");
      }
    } catch (err) {
      showToast("Yerel sunucu bağlantısı kurulamadı. Uygulamayı yeniden başlatmayı deneyin.", "error");
    }
  }

  async function ensureTaskStarted() {
    if (state.taskId) return state.taskId;
    const res = await fetch("/api/tasks/start", { method: "POST" });
    if (!res.ok) throw new Error("Yeni görev oturumu başlatılamadı.");
    const data = await res.json();
    state.taskId = data.task_id;
    return state.taskId;
  }

  async function handleFileSelection(fileList) {
    if (!fileList || fileList.length === 0 || state.isUploading) return;

    const pdfFiles = Array.from(fileList).filter((f) => {
      const lower = f.name.toLowerCase();
      return lower.endsWith(".pdf") || f.type === "application/pdf";
    });

    if (pdfFiles.length === 0) {
      showToast("Lütfen yalnızca geçerli PDF (.pdf) dosyaları seçin.", "error");
      return;
    }

    state.isUploading = true;
    els.btnSelectFiles.disabled = true;
    els.btnAddMore.disabled = true;

    try {
      const taskId = await ensureTaskStarted();
      const formData = new FormData();
      pdfFiles.forEach((file) => formData.append("files", file));

      const res = await fetch(`/api/tasks/${taskId}/upload`, {
        method: "POST",
        body: formData,
      });

      const payload = await res.json().catch(() => ({}));

      if (res.status === 423) {
        if (Array.isArray(payload.uploaded)) {
          mergeUploadedFiles(payload.uploaded);
        }
        if (payload.summary) {
          state.summary = payload.summary;
        }
        renderWorkspace();
        showView("workspace");
        if (Array.isArray(payload.locked_files) && payload.locked_files.length > 0) {
          enqueueLockedFiles(payload.locked_files);
        }
        return;
      }

      if (!res.ok) {
        throw new Error(payload.detail || "PDF yükleme sırasında hata oluştu.");
      }

      mergeUploadedFiles(payload.uploaded || []);
      state.summary = payload.summary || null;
      renderWorkspace();
      showView("workspace");

      if (Array.isArray(payload.locked_files) && payload.locked_files.length > 0) {
        enqueueLockedFiles(payload.locked_files);
      }
    } catch (err) {
      showToast(err.message || "Dosyalar yüklenemedi.", "error");
    } finally {
      state.isUploading = false;
      els.btnSelectFiles.disabled = false;
      els.btnAddMore.disabled = false;
      els.fileInput.value = "";
    }
  }

  function mergeUploadedFiles(newFiles) {
    newFiles.forEach((f) => {
      const idx = state.files.findIndex((existing) => existing.file_id === f.file_id);
      if (idx >= 0) {
        state.files[idx] = f;
      } else {
        state.files.push(f);
      }
    });
  }

  function renderWorkspace() {
    els.queueCount.textContent = String(state.files.length);

    if (state.files.length === 0) {
      showView("upload");
      return;
    }

    const totalPages = state.summary ? state.summary.total_pages : 0;
    els.queueMetaText.textContent = `Toplam ${state.files.length} PDF dosyası, ${totalPages} sayfa hazır.`;

    els.fileGrid.innerHTML = "";
    state.files.forEach((file) => {
      const card = document.createElement("div");
      card.className = `file-card ${file.needs_password ? "is-locked" : ""}`;

      const removeBtn = document.createElement("button");
      removeBtn.type = "button";
      removeBtn.className = "file-remove-btn";
      removeBtn.title = "Bu dosyayı kuyruktan kaldır";
      removeBtn.setAttribute("aria-label", `${file.filename} dosyasını kaldır`);
      removeBtn.innerHTML =
        '<svg viewBox="0 0 20 20" width="14" height="14" fill="none"><path d="M5 5l10 10M15 5L5 15" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>';
      removeBtn.addEventListener("click", () => removeFile(file.file_id));
      card.appendChild(removeBtn);

      const thumbWrap = document.createElement("div");
      thumbWrap.className = "thumb-wrap";
      if (file.needs_password) {
        thumbWrap.innerHTML = `
          <div class="thumb-locked-state">
            <svg viewBox="0 0 24 24" width="32" height="32" fill="none">
              <rect x="5" y="11" width="14" height="10" rx="2" stroke="currentColor" stroke-width="2"/>
              <path d="M8 11V7a4 4 0 1 1 8 0v4" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>
            </svg>
            <span>Parola Korumalı PDF</span>
          </div>`;
      } else if (file.thumbnail_url) {
        const img = document.createElement("img");
        img.src = `${file.thumbnail_url}?t=${Date.now()}`;
        img.alt = `${file.filename} ilk sayfa önizlemesi`;
        thumbWrap.appendChild(img);
      }
      card.appendChild(thumbWrap);

      const nameEl = document.createElement("div");
      nameEl.className = "file-name";
      nameEl.title = file.filename;
      nameEl.textContent = file.filename;
      card.appendChild(nameEl);

      const metaRow = document.createElement("div");
      metaRow.className = "file-meta-row";
      metaRow.innerHTML = `<span>${file.needs_password ? "Kilitli" : `${file.page_count} sayfa`}</span><span>${formatBytes(file.size_bytes)}</span>`;
      card.appendChild(metaRow);

      const flags = document.createElement("div");
      flags.className = "file-flags";

      if (file.needs_password) {
        const unlockBtn = document.createElement("button");
        unlockBtn.type = "button";
        unlockBtn.className = "flag flag-locked";
        unlockBtn.textContent = "Kilidi Aç";
        unlockBtn.addEventListener("click", () => {
          enqueueLockedFiles([{ file_id: file.file_id, filename: file.filename }]);
        });
        flags.appendChild(unlockBtn);
      } else {
        if (file.scanned_pages && file.scanned_pages.length > 0) {
          const fl = document.createElement("span");
          fl.className = "flag flag-ocr";
          fl.textContent = `${file.scanned_pages.length} Taranmış`;
          flags.appendChild(fl);
        }
        if (file.broken_encoding_pages && file.broken_encoding_pages.length > 0) {
          const fl = document.createElement("span");
          fl.className = "flag flag-broken";
          fl.textContent = `${file.broken_encoding_pages.length} Bozuk Font`;
          flags.appendChild(fl);
        }
        if (
          (!file.scanned_pages || file.scanned_pages.length === 0) &&
          (!file.broken_encoding_pages || file.broken_encoding_pages.length === 0)
        ) {
          const fl = document.createElement("span");
          fl.className = "flag flag-digital";
          fl.textContent = "Temiz Dijital";
          flags.appendChild(fl);
        }
      }
      card.appendChild(flags);
      els.fileGrid.appendChild(card);
    });

    updatePreAnalysisBannerAndRecommendation();
  }

  function updatePreAnalysisBannerAndRecommendation() {
    const s = state.summary;
    if (!s) {
      els.preAnalysisAlert.classList.add("hidden");
      return;
    }

    const alerts = [];
    if (s.total_scanned_pages > 0) {
      alerts.push(`${s.total_scanned_pages} adet taranmış (görsel tabanlı) sayfa tespit edildi.`);
    }
    if (s.total_broken_encoding_pages > 0) {
      alerts.push(`${s.total_broken_encoding_pages} sayfada bozuk font kodlaması algılandı; bu sayfalar otomatik olarak OCR hattından geçirilecektir.`);
    }

    if (alerts.length > 0) {
      els.preAnalysisAlert.classList.remove("hidden");
      els.preAnalysisAlertText.textContent = `${alerts.join(" ")} En iyi düzenlenebilirlik için Yerel OCR modunun açık kalması önerilir.`;
    } else {
      els.preAnalysisAlert.classList.add("hidden");
    }

    if (!state.userOverrodeMode) {
      const tessAvailable = Boolean(state.health?.ocr?.tesseract?.available);
      const rapidAvailable = Boolean(state.health?.ocr?.rapidocr?.available);
      if (s.any_needs_ocr) {
        if (tessAvailable) {
          setSelectedMode("local_ocr_accurate");
        } else if (rapidAvailable) {
          setSelectedMode("local_ocr_fast");
        }
      } else {
        setSelectedMode("no_ocr");
      }
    }
  }

  async function removeFile(fileId) {
    if (!state.taskId) return;
    try {
      const res = await fetch(`/api/tasks/${state.taskId}/files/${fileId}`, {
        method: "DELETE",
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || "Dosya kaldırılamadı.");
      }
      const data = await res.json();
      state.files = state.files.filter((f) => f.file_id !== fileId);
      state.summary = data.summary;
      renderWorkspace();
    } catch (err) {
      showToast(err.message || "Dosya kaldırılırken hata oluştu.", "error");
    }
  }

  function enqueueLockedFiles(list) {
    list.forEach((item) => {
      if (!state.pendingLockedQueue.some((q) => q.file_id === item.file_id)) {
        state.pendingLockedQueue.push(item);
      }
    });
    if (!state.activeLockedFile) {
      openNextPasswordModal();
    }
  }

  function openNextPasswordModal() {
    if (state.pendingLockedQueue.length === 0) {
      state.activeLockedFile = null;
      els.passwordModal.classList.add("hidden");
      return;
    }
    const next = state.pendingLockedQueue.shift();
    state.activeLockedFile = next;
    els.pwFilename.textContent = next.filename;
    els.pdfPasswordInput.value = "";
    els.pdfPasswordInput.type = "password";
    els.pwErrorText.textContent = "";
    els.pwErrorText.classList.add("hidden");
    els.passwordModal.classList.remove("hidden");
    setTimeout(() => els.pdfPasswordInput.focus(), 50);
  }

  async function handlePasswordSubmit(ev) {
    ev.preventDefault();
    if (!state.activeLockedFile || !state.taskId) return;

    const password = els.pdfPasswordInput.value;
    if (!password) return;

    els.btnSubmitPassword.disabled = true;
    els.pwErrorText.classList.add("hidden");

    try {
      const res = await fetch(`/api/tasks/${state.taskId}/unlock`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          file_id: state.activeLockedFile.file_id,
          password,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.status === 423 || !res.ok) {
        els.pwErrorText.textContent = data.detail || "Parola hatalı, lütfen tekrar deneyin.";
        els.pwErrorText.classList.remove("hidden");
        els.pdfPasswordInput.select();
        return;
      }

      mergeUploadedFiles([data.file]);
      state.summary = data.summary;
      renderWorkspace();
      showToast(`'${data.file.filename}' kilidi açıldı.`, "success");
      state.activeLockedFile = null;
      openNextPasswordModal();
    } catch (err) {
      els.pwErrorText.textContent = "Parola doğrulanırken yerel bağlantı hatası oluştu.";
      els.pwErrorText.classList.remove("hidden");
    } finally {
      els.btnSubmitPassword.disabled = false;
    }
  }

  async function handleCancelLockedFile() {
    const locked = state.activeLockedFile;
    state.activeLockedFile = null;
    if (locked) {
      await removeFile(locked.file_id);
    }
    openNextPasswordModal();
  }

  async function startConversion() {
    if (!state.taskId || state.files.length === 0) return;

    const stillLocked = state.files.filter((f) => f.needs_password);
    if (stillLocked.length > 0) {
      enqueueLockedFiles(stillLocked.map((f) => ({ file_id: f.file_id, filename: f.filename })));
      return;
    }

    const body = {
      mode: getSelectedMode(),
      flow_mode: getSelectedFlowMode(),
      ocr_lang: els.ocrLangSelect.value || "tur+eng",
    };

    els.btnConvert.disabled = true;
    try {
      const res = await fetch(`/api/tasks/${state.taskId}/process`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const payload = await res.json().catch(() => ({}));

      if (res.status === 423) {
        if (payload.file_id) {
          enqueueLockedFiles([{ file_id: payload.file_id, filename: payload.filename || "Şifreli PDF" }]);
        }
        showToast(payload.detail || "Şifreli PDF parolası gereklidir.", "error");
        return;
      }

      if (!res.ok) {
        throw new Error(payload.detail || "Dönüştürme başlatılamadı.");
      }

      updateProgressUI({
        percent: 2,
        file_index: 1,
        total_files: state.files.length,
        filename: state.files[0].filename,
        message: "Dönüştürme motoru hazırlanıyor...",
      });
      els.btnCancel.disabled = false;
      showView("processing");
      connectSSE(state.taskId);
    } catch (err) {
      showToast(err.message || "Dönüştürme başlatılamadı.", "error");
    } finally {
      els.btnConvert.disabled = false;
    }
  }

  function closeSSE() {
    if (state.eventSource) {
      state.eventSource.close();
      state.eventSource = null;
    }
  }

  function connectSSE(taskId) {
    closeSSE();
    const es = new EventSource(`/api/tasks/${taskId}/events`);
    state.eventSource = es;

    es.addEventListener("progress", (ev) => {
      try {
        const data = JSON.parse(ev.data);
        updateProgressUI(data);
      } catch (_) {}
    });

    es.addEventListener("completed", (ev) => {
      closeSSE();
      try {
        const summary = JSON.parse(ev.data);
        renderDownloadSummary(summary);
        showView("download");
      } catch (_) {
        showToast("Dönüştürme özeti okunamadı.", "error");
        showView("workspace");
      }
    });

    es.addEventListener("cancelled", (ev) => {
      closeSSE();
      let msg = "Dönüştürme iptal edildi.";
      try {
        msg = JSON.parse(ev.data).message || msg;
      } catch (_) {}
      showToast(msg, "info");
      showView("workspace");
    });

    es.addEventListener("error", (ev) => {
      if (ev.data) {
        closeSSE();
        let msg = "Dönüştürme sırasında hata oluştu.";
        try {
          msg = JSON.parse(ev.data).message || msg;
        } catch (_) {}
        showToast(msg, "error");
        showView("workspace");
      }
    });
  }

  function updateProgressUI(data) {
    const pct = Math.max(0, Math.min(100, Math.round(data.percent || 0)));
    els.progressFill.style.width = `${pct}%`;
    els.progressBarWrap.setAttribute("aria-valuenow", String(pct));
    els.procPercent.textContent = `${pct}%`;
    els.procStageMessage.textContent = data.message || "İşleniyor...";
    if (data.filename) {
      const prefix = data.total_files > 1 ? `[${data.file_index}/${data.total_files}] ` : "";
      els.procFileLabel.textContent = `${prefix}${data.filename}`;
    }
  }

  async function cancelConversion() {
    if (!state.taskId) return;
    els.btnCancel.disabled = true;
    els.procStageMessage.textContent = "Dönüştürme güvenli şekilde durduruluyor...";
    try {
      await fetch(`/api/tasks/${state.taskId}/cancel`, { method: "POST" });
    } catch (_) {
      showToast("İptal isteği gönderilemedi.", "error");
    }
  }

  function renderDownloadSummary(summary) {
    els.btnDownloadFile.href = summary.download_url;
    els.btnDownloadFile.setAttribute("download", summary.download_filename);
    els.btnDownloadLabel.textContent = summary.is_zip
      ? `Tümünü İndir (${summary.total_files} Dosya • .zip)`
      : `Word Dosyasını İndir (${summary.download_filename})`;

    els.downloadSubtitle.textContent = summary.is_zip
      ? `${summary.total_files} PDF belgesi başarıyla dönüştürüldü ve ZIP arşivinde paketlendi.`
      : `"${summary.download_filename}" düzenlenebilir OOXML (.docx) biçiminde hazır.`;

    els.statTotalPages.textContent = String(summary.total_pages);
    els.statDigitalOcr.textContent = `${summary.digital_pages} / ${summary.ocr_pages}`;
    els.statTablesFigures.textContent = `${summary.tables_detected} / ${summary.figures_detected}`;
    els.statElapsed.textContent = `${summary.elapsed_seconds} sn`;

    const details = [];
    if (summary.ocr_engines_used && summary.ocr_engines_used.length > 0) {
      const names = summary.ocr_engines_used.map((e) => (e === "tesseract" ? "Tesseract" : "RapidOCR (ONNX)"));
      details.push(`Kullanılan OCR Motoru: ${names.join(", ")}`);
    } else {
      details.push("Dönüştürme Türü: Doğrudan Dijital Vektör");
    }
    if (summary.headers_footers_extracted) {
      details.push("Üstbilgi / Altbilgi & Sayfa No otomatik ayrıştırıldı");
    }
    els.resultMetaDetails.textContent = details.join("  •  ");

    if (summary.warnings && summary.warnings.length > 0) {
      els.resultWarnings.classList.remove("hidden");
      els.resultWarnings.textContent = summary.warnings.join(" ");
    } else {
      els.resultWarnings.classList.add("hidden");
    }

    els.btnCleanTempNow.disabled = false;
  }

  async function cleanTempFilesNow(resetToStart = false) {
    const tid = state.taskId;
    closeSSE();
    if (tid) {
      try {
        const res = await fetch(`/api/tasks/${tid}`, { method: "DELETE" });
        const data = await res.json().catch(() => ({}));
        showToast(data.message || "Geçici dosyalar diskten temizlendi.", "success");
      } catch (_) {
        showToast("Geçici dosyalar temizlenirken hata oluştu.", "error");
      }
    }

    state.taskId = null;
    state.files = [];
    state.summary = null;
    state.pendingLockedQueue = [];
    state.activeLockedFile = null;
    state.userOverrodeMode = false;

    if (resetToStart) {
      showView("upload");
    } else {
      els.btnCleanTempNow.disabled = true;
      els.btnDownloadFile.classList.add("hidden");
      els.downloadSubtitle.textContent = "Tüm geçici dosyalar diskten kalıcı olarak temizlendi.";
    }
  }

  function startNewSession() {
    els.btnDownloadFile.classList.remove("hidden");
    cleanTempFilesNow(true);
  }

  function bindEvents() {
    els.btnSelectFiles.addEventListener("click", (e) => {
      e.stopPropagation();
      els.fileInput.click();
    });

    els.dropZone.addEventListener("click", () => els.fileInput.click());
    els.dropZone.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        els.fileInput.click();
      }
    });

    ["dragenter", "dragover"].forEach((evt) => {
      els.dropZone.addEventListener(evt, (e) => {
        e.preventDefault();
        els.dropZone.classList.add("drag-over");
      });
    });

    ["dragleave", "drop"].forEach((evt) => {
      els.dropZone.addEventListener(evt, (e) => {
        e.preventDefault();
        els.dropZone.classList.remove("drag-over");
      });
    });

    els.dropZone.addEventListener("drop", (e) => {
      handleFileSelection(e.dataTransfer?.files);
    });

    window.addEventListener("dragover", (e) => e.preventDefault());
    window.addEventListener("drop", (e) => {
      e.preventDefault();
      if (views.workspace.classList.contains("active") && e.dataTransfer?.files?.length) {
        handleFileSelection(e.dataTransfer.files);
      }
    });

    els.fileInput.addEventListener("change", (e) => {
      handleFileSelection(e.target.files);
    });

    els.btnAddMore.addEventListener("click", () => els.fileInput.click());
    els.btnResetQueue.addEventListener("click", () => cleanTempFilesNow(true));

    document.querySelectorAll('input[name="conversionMode"]').forEach((radio) => {
      radio.addEventListener("change", () => {
        state.userOverrodeMode = true;
        syncModeUI();
      });
    });

    els.btnConvert.addEventListener("click", startConversion);
    els.btnCancel.addEventListener("click", cancelConversion);

    els.btnCleanTempNow.addEventListener("click", () => cleanTempFilesNow(false));
    els.btnStartNew.addEventListener("click", startNewSession);

    els.passwordForm.addEventListener("submit", handlePasswordSubmit);
    els.btnCancelPassword.addEventListener("click", handleCancelLockedFile);
    els.btnTogglePwVis.addEventListener("click", () => {
      const inp = els.pdfPasswordInput;
      inp.type = inp.type === "password" ? "text" : "password";
    });
  }

  bindEvents();
  loadHealth();
})();
