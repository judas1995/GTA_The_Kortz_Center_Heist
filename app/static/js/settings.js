// settings.js — 設定分頁：OCR 擷取區域（數值 + 視覺化 16:9 示意框）、
// 提示音開關、輪詢間隔、監看螢幕選擇（M7）、重新框選、OCR 測試預覽（H4）、
// 重新套用 preset.json（H5）。
(function (global) {
  "use strict";

  const { ui } = App;

  function init() {}

  async function activate() {
    const container = document.getElementById("settings-content");
    container.innerHTML = "載入中…";
    let settings;
    let monitors = [];
    let ocrStatus = null;
    try {
      settings = await App.api.getSettings();
    } catch (e) {
      container.innerHTML = "";
      container.appendChild(ui.el("div", { class: "text-bad" }, ["載入設定失敗：" + e.message]));
      return;
    }
    try {
      monitors = await App.api.listMonitors();
    } catch (e) {
      monitors = []; // 列不出螢幕清單不該擋住整個設定頁
    }
    try {
      // HIGH-3：即時顯示目前選用引擎是否可用，不必再靠使用者自己盯主控台
      // 視窗的啟動訊息——列不出來（例如太舊的後端版本沒有這個端點）不該
      // 擋住整個設定頁。
      ocrStatus = await App.api.getOcrStatus();
    } catch (e) {
      ocrStatus = null;
    }
    container.innerHTML = "";
    container.appendChild(renderForm(settings, monitors, ocrStatus));
  }

  function renderForm(settings, monitors, ocrStatus) {
    const region = Object.assign({ x: 0, y: 0.45, w: 0.24, h: 0.52 }, settings.ocr_region || {});

    const xInput = ui.el("input", { type: "number", step: "0.01", min: "0", max: "1", value: region.x });
    const yInput = ui.el("input", { type: "number", step: "0.01", min: "0", max: "1", value: region.y });
    const wInput = ui.el("input", { type: "number", step: "0.01", min: "0", max: "1", value: region.w });
    const hInput = ui.el("input", { type: "number", step: "0.01", min: "0", max: "1", value: region.h });

    const visual = ui.el("div", { class: "ocr-visual" });
    const box = ui.el("div", { class: "region-box" });
    visual.appendChild(box);

    function syncVisual() {
      const x = clamp01(parseFloat(xInput.value));
      const y = clamp01(parseFloat(yInput.value));
      const w = clamp01(parseFloat(wInput.value));
      const h = clamp01(parseFloat(hInput.value));
      box.style.left = x * 100 + "%";
      box.style.top = y * 100 + "%";
      box.style.width = w * 100 + "%";
      box.style.height = h * 100 + "%";
    }
    [xInput, yInput, wInput, hInput].forEach((inp) => inp.addEventListener("input", syncVisual));
    syncVisual();

    // 增補（更換 OCR 引擎）：rapidocr（預設，內建中文模型，不需要語言包，
    // 對放大輸出的低解析度畫面辨識效果較好）/ windows（Windows.Media.Ocr，
    // 需要繁體中文語言包，某些機器 onnxruntime 起不來時可切回這個備援）。
    const engineSelect = ui.el("select", {}, [
      ui.el("option", { value: "rapidocr" }, ["RapidOCR（推薦，內建中文模型，免安裝語言包）"]),
      ui.el("option", { value: "windows" }, ["Windows 內建 OCR（備援，需要繁體中文語言包）"]),
    ]);
    engineSelect.value = settings.ocr_engine === "windows" ? "windows" : "rapidocr";

    const soundCb = ui.el("input", { type: "checkbox" });
    soundCb.checked = !!settings.sound_enabled;
    const pollInput = ui.el("input", { type: "number", step: "0.05", min: "0.1", max: "10", value: settings.poll_interval });
    const cutterCostInput = ui.el("input", {
      type: "number", min: "0", step: "1000", value: settings.cutter_purchase_cost || 70000,
    });
    const postalVanDefaultInput = ui.el("input", {
      type: "number", min: "0", step: "1000", value: settings.postal_van_default_price || 120000,
    });

    // M7：多螢幕選擇。列不出來（例如無顯示器環境）就退化成純數字輸入。
    const monitorSelect = ui.el(
      "select",
      {},
      (monitors && monitors.length ? monitors : [{ index: settings.monitor_index || 1 }]).map((m) =>
        ui.el("option", { value: String(m.index) }, [
          m.width ? `螢幕 ${m.index}（${m.width}x${m.height}）` : `螢幕 ${m.index}`,
        ])
      )
    );
    monitorSelect.value = String(settings.monitor_index || 1);

    const recalibBtn = ui.el("button", {
      class: "btn btn-secondary",
      onclick: async () => {
        let shotUrl;
        try {
          shotUrl = await App.api.calibrationScreenshot(parseInt(monitorSelect.value, 10));
        } catch (e) {
          if (e.status === 404) {
            ui.toast("此版本尚未支援，請直接輸入數值", "error");
          } else {
            ui.toast("取得截圖失敗：" + e.message, "error");
          }
          return;
        }
        openCalibrationOverlay(shotUrl, (region) => {
          xInput.value = region.x.toFixed(3);
          yInput.value = region.y.toFixed(3);
          wInput.value = region.w.toFixed(3);
          hInput.value = region.h.toFixed(3);
          syncVisual();
          ui.toast("已套用框選結果，記得按「儲存設定」", "success");
        });
      },
    }, ["重新框選"]);

    const testResultBox = ui.el("div", { id: "ocr-test-result", style: "margin-top:10px;" });
    const testBtn = ui.el("button", {
      class: "btn btn-secondary",
      onclick: async (ev) => {
        ev.target.disabled = true;
        testResultBox.innerHTML = "";
        testResultBox.appendChild(ui.el("div", { class: "text-dim" }, ["測試中…"]));
        try {
          // 直接把表單上*尚未儲存*的框選數值當參數傳給後端，不需要先按
          // 「儲存設定」——「測試 OCR」單純是預覽，不應該有偷偷存檔的
          // 副作用。
          const result = await App.api.calibrationTest({
            monitorIndex: parseInt(monitorSelect.value, 10) || 1,
            x: clamp01(parseFloat(xInput.value)),
            y: clamp01(parseFloat(yInput.value)),
            w: clamp01(parseFloat(wInput.value)),
            h: clamp01(parseFloat(hInput.value)),
          });
          renderOcrTestResult(testResultBox, result);
        } catch (e) {
          testResultBox.innerHTML = "";
          ui.toast("OCR 測試失敗：" + e.message, "error");
        } finally {
          ev.target.disabled = false;
        }
      },
    }, ["測試 OCR"]);

    const saveBtn = ui.el("button", {
      class: "btn btn-primary",
      onclick: async () => {
        const body = {
          ocr_region: {
            x: clamp01(parseFloat(xInput.value)),
            y: clamp01(parseFloat(yInput.value)),
            w: clamp01(parseFloat(wInput.value)),
            h: clamp01(parseFloat(hInput.value)),
          },
          sound_enabled: soundCb.checked,
          poll_interval: parseFloat(pollInput.value) || 0.75,
          monitor_index: parseInt(monitorSelect.value, 10) || 1,
          save_screenshots: saveScreenshotsCb.checked,
          ocr_engine: engineSelect.value,
          cutter_purchase_cost: parseInt(cutterCostInput.value, 10) || 0,
          postal_van_default_price: parseInt(postalVanDefaultInput.value, 10) || 0,
        };
        try {
          await App.api.putSettings(body);
          ui.toast("設定已儲存", "success");
        } catch (e) {
          ui.toast("儲存失敗：" + e.message, "error");
        }
      },
    }, ["儲存設定"]);

    // 增補（截圖佐證）：截圖保存開關（預設開）、目前佔用空間顯示、手動清理。
    const saveScreenshotsCb = ui.el("input", { type: "checkbox" });
    saveScreenshotsCb.checked = settings.save_screenshots !== false;

    const shotsStatsBox = ui.el("div", { class: "text-dim", style: "font-size:12px; margin-bottom:8px;" }, ["載入截圖統計中…"]);
    // MEDIUM-3：days=0 依字面意義會把所有截圖（含剛存的）全部清光，後端已
    // 改成 ge=1 拒絕 0（見 app/api.py），前端輸入下限跟著改成 1，避免使用者
    // 打 0 送出後只得到一個 422 錯誤、卻不知道原因。
    const cleanupDaysInput = ui.el("input", { type: "number", min: "1", step: "1", value: "30", style: "width:70px;" });
    const cleanupBtn = ui.el("button", {
      class: "btn btn-secondary",
      onclick: async () => {
        const days = parseInt(cleanupDaysInput.value, 10);
        if (Number.isNaN(days) || days < 1) {
          ui.toast("請輸入 1 以上的整數天數（清理全部請填一個夠大的天數）", "error");
          return;
        }
        if (!ui.confirmDialog(`確定清理 ${days} 天前的截圖嗎？對應的偵察紀錄本身不會被刪除，只是之後不再顯示截圖預覽。此動作無法復原。`)) return;
        cleanupBtn.disabled = true;
        try {
          const result = await App.api.cleanupShots(days);
          ui.toast(`已清理 ${result.deleted_count} 張截圖，釋放 ${ui.fmtBytes(result.freed_bytes)}`, "success");
          await refreshShotsStats();
        } catch (e) {
          ui.toast("清理失敗：" + e.message, "error");
        } finally {
          cleanupBtn.disabled = false;
        }
      },
    }, ["清理"]);

    async function refreshShotsStats() {
      try {
        const stats = await App.api.shotsStats();
        shotsStatsBox.textContent = `目前共 ${stats.count} 張截圖，佔用 ${ui.fmtBytes(stats.total_bytes)}`;
      } catch (e) {
        shotsStatsBox.textContent = "讀取截圖統計失敗：" + e.message;
      }
    }
    refreshShotsStats();

    const reapplyPresetBtn = ui.el("button", {
      class: "btn btn-secondary",
      onclick: async () => {
        if (!ui.confirmDialog("重新套用 preset.json：會更新同名點位/展品的欄位（例如占比修正），新增 preset 裡有但本機沒有的項目；不會刪除你自己建立的點位/展品，也不會動場次紀錄。確定要套用嗎？")) return;
        try {
          const result = await App.api.reapplyPreset();
          const deprecatedFlags = Number(result.deprecated_item_flag_count || 0);
          ui.toast(
            `已套用 preset：點位新增 ${result.locations_created}／更新 ${result.locations_updated}，` +
            `展品新增 ${result.items_created}／更新 ${result.items_updated}` +
            (deprecatedFlags ? `；已忽略舊版展品資格欄位 ${deprecatedFlags} 個（已轉套用到點位）` : ""),
            "success"
          );
          if (App.state) {
            await Promise.all([App.state.refreshLocations(), App.state.refreshItems()]);
          }
        } catch (e) {
          if (e.status === 404) {
            ui.toast("找不到 preset.json（跟 exe 放在同一個資料夾嗎？）", "error");
          } else {
            ui.toast("套用失敗：" + e.message, "error");
          }
        }
      },
    }, ["重新套用 preset.json"]);

    // HIGH-3：目前選用引擎的即時可用性徽章——main.py 現在無條件啟動
    // watcher（見 launch_after_ready 的說明），watcher 每一圈都會重讀
    // ocr_engine，所以「切換後下一次輪詢即生效」對兩個方向都是真的，這裡
    // 的文案不再需要「請重新啟動本工具」這種但書。
    let ocrStatusBadge;
    if (ocrStatus == null) {
      ocrStatusBadge = ui.el("div", { class: "text-dim", style: "font-size:12px;" }, ["（無法取得目前引擎狀態）"]);
    } else if (ocrStatus.available) {
      ocrStatusBadge = ui.el("div", { class: "badge badge-good", style: "font-size:12px;" }, ["✓ 目前引擎可用：" + ocrStatus.message]);
    } else {
      ocrStatusBadge = ui.el("div", { class: "warn-box", style: "font-size:12px;" }, ["⚠ 目前選用的引擎不可用：" + ocrStatus.message]);
    }

    return ui.el("div", {}, [
      ui.el("h2", { class: "section-title" }, ["OCR 引擎"]),
      ui.el("div", { class: "card" }, [
        ui.el("div", { class: "run-fields", style: "margin-bottom:8px;" }, [
          ui.el("label", { class: "field" }, ["引擎", engineSelect]),
        ]),
        ocrStatusBadge,
        ui.el("div", { class: "text-dim", style: "font-size:12px; line-height:1.6; margin-top:6px;" }, [
          "RapidOCR：預設、推薦。內建中文模型，不需要另外安裝語言包；對遊戲畫面" +
          "常見的「內部用較低解析度算圖、放大輸出」情境辨識效果較好。" +
          "Windows 內建 OCR：作業系統自帶，但需要另外安裝繁體中文語言包" +
          "（見說明文件），且對低解析度畫面辨識效果較差——僅建議在 RapidOCR" +
          "初始化失敗（例如非常舊的 CPU）時當作備援切換。切換後請按「儲存設定」，" +
          "下一次 OCR 輪詢即會套用新引擎，不需要重新啟動本工具。",
        ]),
      ]),
      ui.el("h2", { class: "section-title" }, ["OCR 擷取區域校準"]),
      ui.el("div", { class: "card", style: "display:flex; gap:24px; align-items:flex-start; flex-wrap:wrap;" }, [
        ui.el("div", { class: "settings-grid" }, [
          ui.el("label", { class: "field" }, ["x（左邊界 0~1）", xInput]),
          ui.el("label", { class: "field" }, ["y（上邊界 0~1）", yInput]),
          ui.el("label", { class: "field" }, ["w（寬度 0~1）", wInput]),
          ui.el("label", { class: "field" }, ["h（高度 0~1）", hInput]),
          ui.el("label", { class: "field" }, ["監看螢幕", monitorSelect]),
        ]),
        ui.el("div", {}, [
          ui.el("div", { class: "text-dim", style: "margin-bottom:6px; font-size:12px;" }, ["16:9 示意（藍色框為目前擷取區域）"]),
          visual,
          ui.el("div", { style: "margin-top:8px; display:flex; gap:8px;" }, [recalibBtn, testBtn]),
          testResultBox,
        ]),
      ]),
      ui.el("h2", { class: "section-title" }, ["提示音 / 輪詢"]),
      ui.el("div", { class: "card" }, [
        ui.el("div", { class: "run-fields" }, [
          ui.el("label", { class: "field" }, ["提示音", soundCb]),
          ui.el("label", { class: "field" }, ["輪詢間隔（秒）", pollInput]),
        ]),
      ]),
      ui.el("h2", { class: "section-title" }, ["新場次收益預設"]),
      ui.el("div", { class: "card" }, [
        ui.el("div", { class: "run-fields" }, [
          ui.el("label", { class: "field" }, ["切割器直接購買成本", cutterCostInput]),
          ui.el("label", { class: "field" }, ["郵局車暫估金額", postalVanDefaultInput]),
        ]),
        ui.el("div", { class: "text-dim", style: "font-size:12px; margin-top:8px;" }, [
          "只影響之後建立的新場次；每場開始時會保存自己的快照，歷史資料不會跟著設定變動。",
        ]),
      ]),
      ui.el("h2", { class: "section-title" }, ["截圖佐證"]),
      ui.el("div", { class: "card" }, [
        ui.el("div", { class: "run-fields", style: "margin-bottom:10px;" }, [
          ui.el("label", { class: "field" }, ["保存截圖佐證", saveScreenshotsCb]),
        ]),
        shotsStatsBox,
        ui.el("div", { style: "display:flex; gap:8px; align-items:center;" }, [
          ui.el("label", { class: "field-inline" }, ["清理幾天前的截圖", cleanupDaysInput]),
          cleanupBtn,
        ]),
      ]),
      ui.el("div", { style: "display:flex; gap:8px; align-items:center;" }, [saveBtn, reapplyPresetBtn]),
    ]);
  }

  function renderOcrTestResult(box, result) {
    box.innerHTML = "";
    const img = ui.el("img", {
      src: "data:image/png;base64," + result.image_base64,
      style: "max-width:280px; border:1px solid rgba(255,255,255,.15); border-radius:4px; display:block; margin-bottom:8px;",
    });
    box.appendChild(img);
    // 低解析度警告放在最前面：這是「為什麼記到的東西怪怪的」最常見的原因，
    // 而且使用者自己很難診斷（畫面上看起來一切正常，只是數字讀錯）。
    if (result.resolution_warning) {
      box.appendChild(ui.el("div", { class: "warn-box" }, ["⚠ " + result.resolution_warning]));
    }
    box.appendChild(ui.el("div", { class: "text-dim", style: "font-size:11px;" }, ["OCR 全文："]));
    box.appendChild(ui.el("pre", { style: "white-space:pre-wrap; font-size:12px; margin:2px 0 8px;" }, [result.full_text || "（空）"]));
    box.appendChild(ui.el("div", { class: "text-dim", style: "font-size:11px;" }, ["解析結果："]));
    if (!result.notifications || !result.notifications.length) {
      box.appendChild(ui.el("div", { class: "text-dim" }, ["（沒有解析出任何通知）"]));
    } else {
      box.appendChild(ui.el("ul", {}, result.notifications.map((n) => ui.el("li", {}, [
        `${n.is_primary ? "[主要] " : "[次要] "}${n.name}` +
        (n.price !== null && n.price !== undefined ? `　$${ui.fmtMoney(n.price)}` : "") +
        (n.is_requested ? " 🟡" : ""),
      ]))));
    }
  }

  function clamp01(n) {
    if (Number.isNaN(n)) return 0;
    return Math.min(1, Math.max(0, n));
  }

  // ---------------- 校準截圖框選 overlay ----------------

  function openCalibrationOverlay(shotUrl, onApply) {
    const overlay = ui.el("div", { class: "calib-overlay" });
    const modal = ui.el("div", { class: "calib-modal" });

    const hint = ui.el("div", { class: "text-dim calib-hint" }, [
      "在截圖上拖曳滑鼠框選提示出現的區域（左側、小地圖上方），放開滑鼠套用框選結果。",
    ]);

    const imgWrap = ui.el("div", { class: "calib-img-wrap" });
    const img = ui.el("img", {
      class: "calib-img",
      src: shotUrl,
      draggable: "false",
    });
    const rectEl = ui.el("div", { class: "calib-rect" });
    imgWrap.appendChild(img);
    imgWrap.appendChild(rectEl);

    const actions = ui.el("div", { class: "calib-actions" }, [
      ui.el("button", { class: "btn", onclick: close }, ["取消"]),
    ]);

    modal.appendChild(hint);
    modal.appendChild(imgWrap);
    modal.appendChild(actions);
    overlay.appendChild(modal);
    document.body.appendChild(overlay);

    function detachDragListeners() {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    }
    function close() {
      detachDragListeners();
      overlay.remove();
      URL.revokeObjectURL(shotUrl); // L11：blob URL 用完要釋放，避免累積佔記憶體
    }
    overlay.addEventListener("click", (ev) => {
      if (ev.target === overlay) close();
    });

    let dragging = false;
    let startX = 0;
    let startY = 0;

    function relPos(ev) {
      const rect = imgWrap.getBoundingClientRect();
      const x = clamp01((ev.clientX - rect.left) / rect.width);
      const y = clamp01((ev.clientY - rect.top) / rect.height);
      return { x, y };
    }

    function paintRect(x0, y0, x1, y1) {
      const left = Math.min(x0, x1);
      const top = Math.min(y0, y1);
      const w = Math.abs(x1 - x0);
      const h = Math.abs(y1 - y0);
      rectEl.style.left = left * 100 + "%";
      rectEl.style.top = top * 100 + "%";
      rectEl.style.width = w * 100 + "%";
      rectEl.style.height = h * 100 + "%";
      rectEl.style.display = "block";
      return { x: left, y: top, w, h };
    }

    function onMove(ev) {
      if (!dragging) return;
      const p = relPos(ev);
      paintRect(startX, startY, p.x, p.y);
    }

    function onUp(ev) {
      if (!dragging) return;
      dragging = false;
      const p = relPos(ev);
      const region = paintRect(startX, startY, p.x, p.y);
      detachDragListeners();
      if (region.w < 0.005 || region.h < 0.005) return; // 太小視為誤觸，不套用
      onApply(region);
      close();
    }

    imgWrap.addEventListener("pointerdown", (ev) => {
      ev.preventDefault();
      dragging = true;
      const p = relPos(ev);
      startX = p.x;
      startY = p.y;
      paintRect(startX, startY, startX, startY);
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
    });
  }

  global.App = global.App || {};
  App.settings = { init, activate };
})(window);
