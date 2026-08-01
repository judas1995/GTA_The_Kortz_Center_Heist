// runs.js — 場次分頁：開場/結束、主目標與人數/備註欄位、偵察紀錄表格、
// 背包最佳化建議卡片。
(function (global) {
  "use strict";

  const { ui, state } = App;

  // H6：原本每次 activeRun 更新（包含 OCR 進帳造成的 ws:sighting 事件）都會
  // 把整個分頁 innerHTML 清空重建，備註/主目標欄位打字打到一半會被打斷、
  // 手動新增表單跟背包建議結果也會被清掉。改成：同一個場次只在第一次
  // （或場次切換時）整頁重建，之後只增量更新「統計數字」（主目標/人數/
  // 備註輸入框、件數/總值標頭），其餘欄位在使用者沒有聚焦時才同步新值。
  //
  // 增補（第二輪需求 #2，第二輪 review H-1/H-2/M-1/M-2 修正）：偵察紀錄表格
  // 本身也是「就地更新」——但第一版做法（各自的 upsert/replace 各管各的）
  // 缺少一個統一的 DOM ↔ state reconcile，導致：
  //   - WS 重連 / refreshActiveRun() 拿回新 sightings 陣列後，表格不會跟著
  //     增刪列（H-1）；
  //   - 統計頁刪掉同一場次的某筆紀錄後，場次頁留著操作即 404 的幽靈列（H-2）；
  //   - 兩個並發的欄位編輯，較早送出、較晚回應的那次會 replaceWith 到一個
  //     早就被換掉、detached 的舊 <tr> 上，靜默 no-op（M-1）；
  //   - WS/OCR 進帳整列替換掉使用者正在輸入的那一列，打斷輸入（M-2）。
  //
  // 修法：唯一負責同步「表格 DOM ↔ state.activeRun.sightings」的地方是
  // updateActiveRun() 呼叫的 reconcileSightingsTable()——以 uid 為 key 比對
  // desired（state）與現有 DOM 列，插入缺的、移除多的、替換有差異的；含
  // document.activeElement 的列跳過本次內容更新（延到下次 reconcile 或使用者
  // blur 後）。其餘所有路徑（新增、刪除、編輯、OCR live 進帳）一律只需要
  // 「改 state + emit("activeRun")」，表格本身完全交給這個 reconcile，不會
  // 再有第二條各自為政的 DOM 更新路徑。
  let renderedRunId = null;
  let refs = null;
  // 偵察紀錄排序是畫面狀態，不寫回 sighting / DB。場次頁與統計歷史各自
  // 持有一份 state（歷史那份由 stats.js 傳入），所以切換頁籤、重新抓取
  // active run，甚至重建這張表時都不會把使用者選的排序洗掉。
  const activeSightingSort = { key: null, direction: 0 };

  function init() {
    state.on("activeRun", render);
    state.on("sightingLive", handleSightingLive);
    // 展品資格是方案 API 讀取的即時主檔事實；主檔變更後不必重建整頁，
    // 只合併成一次四方案重算即可。
    state.on("items", () => {
      if (refs && refs.planComparisonWidget) refs.planComparisonWidget.recalculate();
    });
    state.on("locations", () => {
      if (refs && refs.planComparisonWidget) refs.planComparisonWidget.recalculate();
    });
  }

  function render() {
    const container = document.getElementById("run-content");
    if (!state.activeRun) {
      if (refs && refs.planComparisonWidget) refs.planComparisonWidget.destroy();
      renderedRunId = null;
      refs = null;
      container.innerHTML = "";
      container.appendChild(renderNoRun());
      return;
    }
    if (state.activeRun.id !== renderedRunId) {
      if (refs && refs.planComparisonWidget) refs.planComparisonWidget.destroy();
      container.innerHTML = "";
      refs = {};
      container.appendChild(renderActiveRun(state.activeRun, refs));
      renderedRunId = state.activeRun.id;
    } else {
      updateActiveRun(state.activeRun, refs);
    }
  }

  function renderNoRun() {
    return ui.el("div", { class: "card big-cta" }, [
      ui.el("button", {
        class: "btn btn-primary btn-big",
        onclick: async (ev) => {
          ev.target.disabled = true;
          try {
            await App.api.createRun({ players: 1, note: "" });
            await state.refreshActiveRun();
            ui.toast("已開新場次", "success");
          } catch (e) {
            if (e.status === 409) {
              ui.toast("已有進行中的場次", "error");
              await state.refreshActiveRun();
            } else {
              ui.toast("開場失敗：" + e.message, "error");
            }
          } finally {
            ev.target.disabled = false;
          }
        },
      }, ["開新場次"]),
      ui.el("div", { class: "sub" }, ["目前沒有進行中的場次"]),
    ]);
  }

  async function saveActiveRunFields(fields) {
    const current = state.activeRun;
    if (!current) return null;
    try {
      // 後端回傳完整 detail（包含重新計算的平均比較），直接取代快照，避免
      // 前端只改單一欄位後留下其他衍生值過期。
      const updated = await App.api.updateRun(current.id, fields);
      if (!state.activeRun || state.activeRun.id !== current.id) return updated;
      if (typeof state.setActiveRun === "function") state.setActiveRun(updated);
      else {
        state.activeRun = updated;
        state.emit("activeRun", state.activeRun);
      }
      return updated;
    } catch (e) {
      ui.toast("儲存失敗：" + e.message, "error");
      return null;
    }
  }

  function setValueIfNotFocused(input, value) {
    if (document.activeElement === input) return; // 使用者正在打字，不要蓋掉
    const str = String(value);
    if (input.value !== str) input.value = str;
  }

  function normalizePlayers(value, fallback) {
    const parsed = parseInt(value, 10);
    const fallbackValue = parseInt(fallback, 10);
    const validFallback = Number.isFinite(fallbackValue)
      ? Math.max(1, Math.min(4, fallbackValue))
      : 1;
    return Number.isFinite(parsed) ? Math.max(1, Math.min(4, parsed)) : validFallback;
  }

  function normalizePlayersInput(input, fallback) {
    const normalized = normalizePlayers(input.value, fallback);
    input.value = String(normalized);
    return normalized;
  }

  function statsText(run) {
    return `已記錄 ${run.sighting_count || 0} 件，總值 $${ui.fmtMoney(run.total_value || 0)}`;
  }

  function updatePriceComparison(el, comparison) {
    el.className = "price-comparison";
    if (!comparison) {
      el.textContent = "";
      el.style.display = "none";
      el.removeAttribute("title");
      return;
    }
    let pct = Math.round(comparison.percent || 0);
    if (Object.is(pct, -0)) pct = 0;
    el.style.display = "";
    el.classList.add(pct > 0 ? "positive" : (pct < 0 ? "negative" : "neutral"));
    const sign = pct > 0 ? "+" : "";
    el.textContent = `較過往平均 ${sign}${pct}%（${comparison.sample_count} 筆）`;
    el.title = `過往平均 $${ui.fmtMoney(Math.round(comparison.average))}`;
  }

  function priceComparisonEl(comparison) {
    const el = ui.el("div", { class: "price-comparison" });
    updatePriceComparison(el, comparison);
    return el;
  }

  function cutterModeOptions(selected) {
    const options = [
      ["", "未設定（舊場次待確認）"],
      ["free_mission", "做任務取得（免費）"],
      ["purchased", "直接購買"],
      ["not_acquired", "不取得"],
    ];
    return options.map(([value, label]) => {
      const option = ui.el("option", { value }, [label]);
      if ((selected || "") === value) option.setAttribute("selected", "selected");
      return option;
    });
  }

  function renderRunFieldsCard(run, opts) {
    opts = opts || {};
    let current = run;

    const primaryNameInput = ui.el("input", { type: "text", value: run.primary_name || "" });
    const primaryPriceInput = ui.el("input", { type: "number", min: "0", value: run.primary_price || 0 });
    const primaryComparison = priceComparisonEl(run.primary_price_comparison);
    const primaryBonusCb = ui.el("input", { type: "checkbox" });
    primaryBonusCb.checked = !!run.primary_bonus_4x;
    const primaryEffective = ui.el("div", { class: "text-gold economics-value" });
    const playersInput = ui.el("input", {
      type: "number", min: "1", max: "4", step: "1", value: normalizePlayers(run.players, 1),
    });
    const noteInput = ui.el("input", { type: "text", value: run.note || "" });

    const cutterSelect = ui.el("select", {}, cutterModeOptions(run.cutter_mode));
    const cutterCostInput = ui.el("input", { type: "number", min: "0", value: run.cutter_cost || 0 });
    const cutterPending = ui.el("div", { class: "warn-inline" });

    const postalEnabledCb = ui.el("input", { type: "checkbox" });
    postalEnabledCb.checked = !!run.postal_van_enabled;
    const postalPriceInput = ui.el("input", { type: "number", min: "0", value: run.postal_van_price || 0 });
    const postalComparison = priceComparisonEl(run.postal_van_price_comparison);
    const postalStatus = ui.el("span", { class: "badge" });
    const postalConfirmBtn = ui.el("button", { class: "btn btn-secondary", type: "button" }, ["確認實際金額"]);

    async function persist(fields) {
      let updated;
      if (opts.save) {
        updated = await opts.save(fields);
      } else {
        try {
          updated = await App.api.updateRun(current.id, fields);
        } catch (e) {
          ui.toast("儲存失敗：" + e.message, "error");
          return null;
        }
      }
      if (!updated) return null;
      current = updated;
      sync(updated);
      if (opts.onUpdated) opts.onUpdated(updated);
      return updated;
    }

    // Capture the value at input time. Another immediate control change can cause
    // sync() before the debounce fires; reading input.value later would then save
    // the older server value over what the user just typed.
    const savePrimaryName = ui.debounce(
      (value) => persist({ primary_name: value.trim() }), 500
    );
    const savePrimaryPrice = ui.debounce(
      (value) => persist({ primary_price: parseInt(value, 10) || 0 }), 500
    );
    primaryNameInput.addEventListener("input", (ev) => savePrimaryName(ev.target.value));
    primaryPriceInput.addEventListener("input", (ev) => savePrimaryPrice(ev.target.value));
    primaryBonusCb.addEventListener("change", () => persist({ primary_bonus_4x: primaryBonusCb.checked }));
    const savePlayers = ui.debounce(
      (value) => persist({ players: value }), 500
    );
    const saveNote = ui.debounce((value) => persist({ note: value }), 500);
    const normalizeAndSavePlayers = () => {
      const normalized = normalizePlayersInput(playersInput, current.players);
      return savePlayers(normalized);
    };
    // 不在 input 階段送出：0/5/小數/空值仍在編輯時若先被 clamp 後送出，
    // 畫面會暫時保留原字串，造成「看到 5、實際已存 4」。change/blur 時先
    // 同步 DOM，再以同一個值送出；debounce 會合併同一次離焦的兩個事件。
    playersInput.addEventListener("change", normalizeAndSavePlayers);
    playersInput.addEventListener("blur", normalizeAndSavePlayers);
    noteInput.addEventListener("input", (ev) => saveNote(ev.target.value));

    cutterSelect.addEventListener("change", () => {
      if (!cutterSelect.value) {
        cutterSelect.value = current.cutter_mode || "";
        return;
      }
      persist({ cutter_mode: cutterSelect.value });
    });
    const saveCutterCost = ui.debounce(
      (value) => persist({ cutter_cost: parseInt(value, 10) || 0 }), 500
    );
    cutterCostInput.addEventListener("input", (ev) => saveCutterCost(ev.target.value));

    postalEnabledCb.addEventListener("change", async () => {
      if (!postalEnabledCb.checked && current.postal_van_price_confirmed) {
        const ok = ui.confirmDialog("郵局車金額已確認，取消勾選會把它從本場最佳化與收益移除。確定取消？");
        if (!ok) {
          postalEnabledCb.checked = true;
          return;
        }
      }
      await persist({ postal_van_enabled: postalEnabledCb.checked });
    });
    const savePostalPrice = ui.debounce(
      (value) => persist({ postal_van_price: parseInt(value, 10) || 0 }), 500
    );
    postalPriceInput.addEventListener("input", (ev) => savePostalPrice(ev.target.value));
    postalConfirmBtn.addEventListener("click", () => persist({
      postal_van_price: parseInt(postalPriceInput.value, 10) || 0,
      postal_van_price_confirmed: true,
    }));

    function sync(updated) {
      current = updated;
      setValueIfNotFocused(primaryNameInput, updated.primary_name || "");
      setValueIfNotFocused(primaryPriceInput, updated.primary_price || 0);
      primaryBonusCb.checked = !!updated.primary_bonus_4x;
      primaryEffective.textContent = `計入收益：$${ui.fmtMoney(updated.primary_effective_price || 0)}`;
      updatePriceComparison(primaryComparison, updated.primary_price_comparison);
      setValueIfNotFocused(playersInput, normalizePlayers(updated.players, 1));
      setValueIfNotFocused(noteInput, updated.note || "");

      cutterSelect.value = updated.cutter_mode || "";
      setValueIfNotFocused(cutterCostInput, updated.cutter_cost || 0);
      cutterCostInput.disabled = updated.cutter_mode !== "purchased";
      cutterPending.textContent = updated.cutter_mode == null ? "⚠ 切割器方式待確認；目前不扣成本，需切割器物品暫列入候選。" : "";
      cutterPending.style.display = updated.cutter_mode == null ? "" : "none";

      postalEnabledCb.checked = !!updated.postal_van_enabled;
      setValueIfNotFocused(postalPriceInput, updated.postal_van_price || 0);
      postalPriceInput.disabled = !updated.postal_van_enabled;
      postalConfirmBtn.disabled = !updated.postal_van_enabled || !!updated.postal_van_price_confirmed;
      postalConfirmBtn.textContent = updated.postal_van_price_confirmed ? "已確認實際金額" : "確認實際金額";
      postalStatus.className = "badge " + (updated.postal_van_price_confirmed ? "badge-good" : "");
      postalStatus.textContent = updated.postal_van_price_confirmed ? "實際" : "暫估";
      postalStatus.style.display = updated.postal_van_enabled ? "" : "none";
      updatePriceComparison(postalComparison, updated.postal_van_price_comparison);
    }

    const card = ui.el("div", { class: "card" }, [
      ui.el("div", { class: "run-fields economics-fields" }, [
        ui.el("label", { class: "field" }, ["主目標名稱", primaryNameInput]),
        ui.el("label", { class: "field" }, ["主目標基本價格", primaryPriceInput, primaryComparison]),
        ui.el("label", { class: "field checkbox-field" }, ["本週首次（主目標 ×4）", primaryBonusCb]),
        ui.el("div", { class: "field" }, ["主目標計入金額", primaryEffective]),
        ui.el("label", { class: "field" }, ["人數 N", playersInput]),
        ui.el("label", { class: "field" }, ["切割器取得方式", cutterSelect, cutterPending]),
        ui.el("label", { class: "field" }, ["切割器購買成本（本場快照）", cutterCostInput]),
        ui.el("label", { class: "field wide" }, ["備註", noteInput]),
        ui.el("label", { class: "field checkbox-field" }, ["包含郵局車（30%）", postalEnabledCb]),
        ui.el("label", { class: "field" }, ["郵局車金額", postalPriceInput, postalComparison]),
        ui.el("div", { class: "field postal-confirm-field" }, ["郵局車狀態", ui.el("div", {}, [postalStatus, postalConfirmBtn])]),
      ]),
    ]);
    sync(run);
    if (opts.out) opts.out.runFieldsUpdate = sync;
    return card;
  }

  function renderActiveRun(run, out) {
    const wrap = ui.el("div", {});

    const headerStats = ui.el("div", { class: "text-dim" }, [statsText(run)]);
    out.headerStats = headerStats;

    let ocrPaused = false;
    const ocrToggleBtn = ui.el("button", { class: "btn btn-secondary", disabled: "disabled" }, ["讀取 OCR 狀態…"]);
    async function refreshOcrButton() {
      try {
        const status = await App.api.getOcrControl();
        ocrPaused = !!status.paused;
        ocrToggleBtn.disabled = false;
        ocrToggleBtn.className = "btn " + (ocrPaused ? "btn-primary" : "btn-secondary");
        ocrToggleBtn.textContent = ocrPaused ? "▶ 恢復 OCR" : "⏸ 暫停 OCR";
      } catch (e) {
        ocrToggleBtn.textContent = "OCR 狀態讀取失敗";
      }
    }
    ocrToggleBtn.addEventListener("click", async () => {
      ocrToggleBtn.disabled = true;
      try {
        const status = ocrPaused ? await App.api.resumeOcr() : await App.api.pauseOcr();
        ocrPaused = !!status.paused;
        ui.toast(ocrPaused ? "OCR 已暫停，不再擷取螢幕" : "OCR 已恢復", "success");
      } catch (e) {
        ui.toast("切換 OCR 失敗：" + e.message, "error");
      }
      await refreshOcrButton();
    });
    refreshOcrButton();

    // 標頭
    wrap.appendChild(ui.el("div", { class: "card run-header" }, [
      ui.el("div", {}, [
        ui.el("div", {}, ["開始時間：" + ui.fmtTime(run.started_at)]),
        headerStats,
      ]),
      ui.el("div", { class: "run-header-actions" }, [
        ocrToggleBtn,
        ui.el("button", {
          class: "btn btn-danger",
          onclick: async () => {
            const current = state.activeRun;
            const priceEmpty = !current.primary_price;
            if (priceEmpty) {
              const ok = ui.confirmDialog("主目標金額尚未填寫，仍要結束嗎？未填將記為 0");
              if (!ok) return;
            }
            try {
              await App.api.endRun(current.id);
              await state.refreshActiveRun();
              ui.toast("場次已結束", "success");
            } catch (e) {
              ui.toast("結束場次失敗：" + e.message, "error");
            }
          },
        }, ["結束場次"]),
      ]),
    ]));

    wrap.appendChild(renderRunFieldsCard(run, {
      out,
      save: saveActiveRunFields,
    }));

    // 偵察紀錄
    wrap.appendChild(ui.el("h2", { class: "section-title" }, ["偵察紀錄"]));
    wrap.appendChild(renderSightingsCard(run, out));

    // 四種人數一次比較；場次欄位中的「人數 N」仍是唯一實際人數輸入。
    wrap.appendChild(ui.el("h2", { class: "section-title" }, ["1–4 人方案比較與背包拿法"]));
    const planComparisonWidget = renderPlanComparisonWidget(run.id);
    out.planComparisonWidget = planComparisonWidget;
    wrap.appendChild(planComparisonWidget);

    return wrap;
  }

  function updateActiveRun(run, out) {
    if (!out) return;
    out.headerStats.textContent = statsText(run);
    if (out.runFieldsUpdate) out.runFieldsUpdate(run);
    const count = run.sightings ? run.sightings.length : 0;
    out.sightingsCount.textContent = `共 ${count} 筆`;

    // H-1 / H-2（核心修法）：這是唯一負責同步「偵察紀錄表格 DOM ↔
    // state.activeRun.sightings」的地方——每次 updateActiveRun 都重新
    // reconcile 一次。涵蓋所有會走到這裡的路徑：WS 重連後的
    // refreshActiveRun()、統計頁刪改同一場次的紀錄、OCR/手動即時進帳、
    // 手動新增表單送出。表格本身不會再有第二條各自為政的 DOM 更新路徑，
    // 幽靈列/缺列自然消失。
    reconcileSightingsTable(out.tableWrap, run.sightings, makeSightingOpts());
    if (out.planComparisonWidget) out.planComparisonWidget.recalculate();
  }

  // ---------------- 偵察紀錄表格（也給統計頁場次明細重用） ----------------

  function secondaryItemOptions(selectedId) {
    const opts = [ui.el("option", { value: "" }, ["（未指派）"])];
    state.items.filter((it) => it.type === "secondary").forEach((it) => {
      const o = ui.el("option", { value: String(it.id) }, [it.name]);
      if (it.id === selectedId) o.setAttribute("selected", "selected");
      opts.push(o);
    });
    return opts;
  }

  // 增補（第二輪 #1）：CP 值 = 該筆紀錄的 price ÷ 該展品 bag_pct（純前端算，
  // 資料已經在 payload 裡）。未比對到展品或 bag_pct 是 0/null/undefined 一律
  // 顯示「—」。
  function sightingCpValue(s) {
    // 0 占比沒有可比較的 CP；字串／NaN／Infinity 也不是合法數值，排序時
    // 會和其他缺值一樣固定排在最後。
    if (typeof s.price !== "number" || !Number.isFinite(s.price)
      || typeof s.item_bag_pct !== "number" || !Number.isFinite(s.item_bag_pct)
      || s.item_bag_pct === 0) return null;
    const cp = s.price / s.item_bag_pct;
    return Number.isFinite(cp) ? cp : null;
  }

  function cpCellText(s) {
    const cp = sightingCpValue(s);
    // L-1：跟展品總表（stats.js）共用同一個格式化函式，不要兩邊各自一套。
    return cp === null ? "—" : ui.fmtInt(cp);
  }

  // 增補（截圖佐證）：偵察紀錄表格的「佐證」欄——有截圖顯示小相機圖示
  // （滑鼠移上去浮動預覽、點擊放大檢視），沒有（手動新增的紀錄、或設定
  // 關閉截圖時的 OCR 紀錄）顯示淡色「—」，不顯示破圖。這個 <td> 是場次頁
  // 與統計頁場次歷史明細共用（同一個 buildSightingRow），一次到位。
  function buildShotCell(s) {
    if (!s.has_shot) {
      return ui.el("td", {}, [ui.el("span", { class: "text-dim" }, ["—"])]);
    }
    const src = App.api.sightingShotUrl(s.uid);
    const btn = ui.el("button", {
      class: "btn-icon shot-thumb",
      title: "滑鼠移上預覽，點擊放大檢視截圖",
      onclick: () => ui.openImageModal(src),
    }, ["📷"]);
    ui.attachShotHoverPreview(btn, src);
    return ui.el("td", {}, [btn]);
  }

  // H-1/H-2/M-1/M-2 reconcile 用：判斷兩筆 sighting 資料是否「值得換掉這一
  // 列」的關鍵欄位快照。存在 tr.dataset.sig 上，reconcile 時比對字串即可，
  // 不必逐欄位比對。
  // 增補（共用輪換池與位置推定）：納入 location_id / location_presumed /
  // candidate_location_ids——位置解析可能在背景（其他 sighting 的異動）
  // 觸發重算，這一列本身沒有被使用者直接編輯也要能反映新的位置狀態。
  // REVIEW-4：再納入 location_source / location_conflict（M5/M6）。
  // MEDIUM-1/2：納入 needs_review / review_reason——雖然目前四種
  // review_reason 的變動都會同時碰到上面某個既有欄位（間接觸發重繪），
  // 直接把這兩個欄位也納入訊號比較安全、不必依賴這個巧合。
  function sightingSignature(s) {
    return [
      s.price, s.item_id, s.item_name, s.raw_text, s.item_bag_pct,
      s.eligibility_requires_two_players, s.eligibility_requires_cutter,
      s.location_requires_two_players, s.location_requires_cutter,
      s.eligibility_source, s.location_eligibility_unresolved,
      s.is_requested, s.recorded_at, s.has_shot, s.source,
      s.location_id, s.location_name, s.location_floor,
      s.location_presumed, s.location_source, s.location_conflict,
      s.needs_review, s.review_reason,
      s.price_comparison && s.price_comparison.percent,
      s.price_comparison && s.price_comparison.sample_count,
      s.price_comparison && s.price_comparison.average,
      (s.candidate_location_ids || []).join(","),
    ].join("|");
  }

  // ---------------- 位置：待指派／推定／確定 ----------------

  // 增補（共用輪換池與位置推定）：待指派、推定都能用下拉手動改，下拉只列
  // 這個展品自己的候選點位（candidate_location_ids，來自後端
  // sighting_to_view），不是全部點位清單。
  // REVIEW-4 M5：確定狀態也要能改，所以下拉一律出現，不再對「確定」特判
  // 成純文字——用小鎖圖示 + 樣式（見 buildLocationCell）跟推定/待指派區隔。
  function locationCandidateOptions(candidateIds, selectedId) {
    const opts = [ui.el("option", { value: "" }, ["（待指派）"])];
    (candidateIds || []).forEach((locId) => {
      const loc = state.locationById(locId);
      const label = loc ? `${loc.name}（${loc.floor}）` : `#${locId}`;
      const o = ui.el("option", { value: String(locId) }, [label]);
      if (locId === selectedId) o.setAttribute("selected", "selected");
      opts.push(o);
    });
    return opts;
  }

  // 找「對調」的另一筆紀錄——位置不同，且雙方都能佔到對方目前的位置
  // （互相在對方的候選清單裡）。典型情境：A1/B1 共用同一組候選池，兩件都
  // 被推定分配，彼此的候選清單完全相同，一定互相符合。
  // REVIEW-4 M5：不再要求雙方都是「推定」——確定的位置也該能透過對調鈕
  // 重新指派（跟直接用下拉改一樣，都是使用者明確意志），只要位置合法、
  // 互相在對方候選清單裡就能對調。
  function findSwapPartner(sighting, sightings) {
    if (sighting.location_id == null) return null;
    return (sightings || []).find((other) => (
      other.uid !== sighting.uid
      && other.location_id != null
      && other.location_id !== sighting.location_id
      && (other.candidate_location_ids || []).includes(sighting.location_id)
      && (sighting.candidate_location_ids || []).includes(other.location_id)
    )) || null;
  }

  // REVIEW-4 H3 (b)：對調兩筆位置改用單一原子端點（POST
  // /api/sightings/{uid}/swap-location），同一個交易內完成——舊做法是連續
  // 兩次 PUT，第一次成功、第二次失敗（網路中斷/關頁面/500）會留下兩筆
  // 指向同一個位置、卻都符合各自「鎖定」定義的壞狀態，沒有機制事後修正。
  async function swapPresumedLocations(a, b) {
    const result = await App.api.swapSightingLocation(a.uid, b.uid);
    return [result.a, result.b];
  }

  // 位置徽章：確定（🔒，manual 來源額外標「使用者指派」；derived 來源標
  // 「自動判定」）／推定（? 虛線）／衝突（⚠ 位置衝突，M6 獨立於
  // needs_review）／待指派。
  function locationStatusBadge(s) {
    if (s.location_conflict) {
      return ui.el("span", {
        class: "badge badge-pending", style: "color:#e05252;",
        title: "這個輪換池目前的候選展品/點位數量兜不起來（例如同池被 OCR 記到超過候選點位數的展品），本筆位置暫時留空，需要人工複核。",
      }, ["⚠ 位置衝突"]);
    }
    if (s.location_id == null) {
      return ui.el("span", { class: "badge badge-pending" }, ["待指派"]);
    }
    if (s.location_presumed) {
      return ui.el("span", {
        class: "badge badge-pending", style: "color:#e8b73b;",
        title: "位置為推定，可能與另一點位對調——共用輪換池數量剛好打平時的自動分配，僅供參考",
      }, ["? 推定"]);
    }
    const isManual = s.location_source === "manual";
    return ui.el("span", {
      class: "badge badge-good",
      title: isManual ? "使用者手動指派/對調的結果" : "系統自動判定（唯一候選或排除法），可重新指派",
    }, [isManual ? "🔒 確定" : "✓ 確定"]);
  }

  // 位置欄：一律顯示候選下拉（M5：確定的位置也能重新指派）＋狀態徽章＋
  // （若找得到合法對象）對調鈕。沒有展品或候選池是空的才退化成淡色「—」。
  function buildLocationCell(s, opts, replaceRow) {
    const candidates = s.candidate_location_ids || [];
    if (!s.item_id || candidates.length === 0) {
      return ui.el("td", {}, [ui.el("span", { class: "text-dim" }, ["—"])]);
    }

    const select = ui.el("select", {}, locationCandidateOptions(candidates, s.location_id));
    select.addEventListener("change", async () => {
      const val = select.value ? parseInt(select.value, 10) : null;
      try {
        const updated = await App.api.updateSighting(s.uid, { location_id: val });
        replaceRow(updated);
      } catch (e) {
        // H3 (a)：這裡最常見的失敗原因是該位置本場次已被別筆佔用（409），
        // 後端訊息已經指出是哪一筆，直接顯示給使用者看。
        ui.toast("指派位置失敗：" + e.message, "error");
        select.value = s.location_id ? String(s.location_id) : "";
      }
    });

    const children = [select, locationStatusBadge(s)];
    const allSightings = (opts.getSightings && opts.getSightings()) || [];
    const partner = findSwapPartner(s, allSightings);
    if (partner) {
      const swapBtn = ui.el("button", {
        class: "btn-icon",
        title: "與「" + (partner.item_name || partner.raw_text || "另一筆") + "」對調位置",
        onclick: async () => {
          swapBtn.disabled = true;
          try {
            const [updatedThis, updatedPartner] = await swapPresumedLocations(s, partner);
            replaceRow(updatedThis);
            opts.onRowUpdated && opts.onRowUpdated(updatedPartner);
          } catch (e) {
            ui.toast("對調失敗：" + e.message, "error");
            swapBtn.disabled = false;
          }
        },
      }, ["⇄"]);
      children.push(swapBtn);
    }
    return ui.el("td", { class: "location-cell" }, children);
  }

  // 偵察紀錄的 11 個「資料欄」都能排序；最後的操作欄刻意不放在這個清單。
  // key 不是 payload 欄位名稱時（例如 location / item / cp），由
  // sightingSortValue() 集中處理，避免畫面文字與排序規則各自演化。
  const SIGHTING_SORT_COLUMNS = [
    { key: "recorded_at", label: "時間", kind: "date" },
    { key: "location", label: "點位", kind: "text" },
    { key: "item", label: "展品", kind: "text" },
    { key: "requires_two_players", label: "雙人", kind: "boolean" },
    { key: "requires_cutter", label: "切割器", kind: "boolean" },
    { key: "price", label: "價格", kind: "number" },
    { key: "item_bag_pct", label: "占比", kind: "number" },
    { key: "cp", label: "CP", kind: "number" },
    { key: "is_requested", label: "指定", kind: "boolean" },
    { key: "has_shot", label: "佐證", kind: "boolean" },
    { key: "source", label: "來源", kind: "text" },
  ];
  const sightingTextCollator = new Intl.Collator("zh-Hant", {
    numeric: true,
    sensitivity: "base",
  });

  function createSightingSortState() {
    return { key: null, direction: 0 };
  }

  function sightingSortIndicator(sortState, key) {
    if (sortState.key !== key || !sortState.direction) return "";
    return sortState.direction > 0 ? " ▲" : " ▼";
  }

  function sightingSortAria(sortState, key) {
    if (sortState.key !== key || !sortState.direction) return "none";
    return sortState.direction > 0 ? "ascending" : "descending";
  }

  function sightingSortDescription(sortState, key) {
    if (sortState.key !== key || !sortState.direction) return "原始順序";
    return sortState.direction > 0 ? "升冪" : "降冪";
  }

  function advanceSightingSort(sortState, key) {
    if (sortState.key !== key) {
      sortState.key = key;
      sortState.direction = 1;
    } else if (sortState.direction === 0) {
      sortState.direction = 1;
    } else if (sortState.direction > 0) {
      sortState.direction = -1;
    } else {
      sortState.key = null;
      sortState.direction = 0;
    }
    return sortState;
  }

  function nonEmptySightingText(value) {
    return typeof value === "string" && value.trim() ? value : null;
  }

  function sightingLocationLabel(s) {
    const name = nonEmptySightingText(s.location_name);
    const floor = nonEmptySightingText(s.location_floor);
    if (name) return floor ? `${name}（${floor}）` : name;
    const location = typeof state.locationById === "function"
      ? state.locationById(s.location_id) : null;
    if (!location) return null;
    const fallbackName = nonEmptySightingText(location.name);
    if (!fallbackName) return null;
    const fallbackFloor = nonEmptySightingText(location.floor);
    return fallbackFloor ? `${fallbackName}（${fallbackFloor}）` : fallbackName;
  }

  function sightingItemLabel(s) {
    return nonEmptySightingText(s.item_name) || nonEmptySightingText(s.raw_text);
  }

  function hasOwn(object, key) {
    return Object.prototype.hasOwnProperty.call(object || {}, key);
  }

  function currentLocationEligibility(s) {
    const getLocation = typeof state.locationById === "function"
      ? (id) => state.locationById(id)
      : (id) => (state.locations || []).find((location) => location.id === id) || null;
    const resolve = (locations, source) => {
      if (!locations.length) return null;
      const consensus = (field) => {
        const first = !!locations[0][field];
        return locations.every((location) => !!location[field] === first) ? first : null;
      };
      const requiresTwoPlayers = consensus("requires_two_players");
      const requiresCutter = consensus("requires_cutter");
      const unresolved = requiresTwoPlayers === null || requiresCutter === null;
      return {
        ...s,
        eligibility_requires_two_players: requiresTwoPlayers,
        eligibility_requires_cutter: requiresCutter,
        eligibility_source: source === "candidate_consensus" && unresolved
          ? "mixed_candidates" : source,
        location_eligibility_unresolved: unresolved,
      };
    };

    const locationId = Number(s.location_id);
    if (Number.isInteger(locationId)) {
      const location = getLocation(locationId);
      if (location) return resolve([location], "location");
    }

    // candidate_location_ids in a history payload is a fetch-time snapshot.
    // Once the item pool or a location is edited, use the current item master
    // instead; otherwise an expanded history table can display a deleted
    // point's old rule until the whole run is refetched.
    const currentItem = typeof state.itemById === "function"
      ? state.itemById(s.item_id) : null;
    const hasItemId = s.item_id !== null && s.item_id !== undefined;
    const candidateSource = currentItem && Array.isArray(currentItem.location_ids)
      ? currentItem.location_ids
      // A pre-v10/history fixture may not carry item_id.  Keep its candidate
      // snapshot as a compatibility fallback; once an item is resolvable, the
      // current catalog above is always authoritative.
      : (hasItemId ? [] : (Array.isArray(s.candidate_location_ids) ? s.candidate_location_ids : []));
    const candidateIds = [...new Set(candidateSource
      .map((id) => Number(id)).filter(Number.isInteger))];
    if (candidateIds.length) {
      const candidates = candidateIds.map(getLocation);
      if (candidates.every(Boolean)) return resolve(candidates, "candidate_consensus");
    }
    return null;
  }

  // v10 資格由位置解析。點位 catalog 已在本機時，展開中的歷史明細也能直接
  // 重算，毋須以舊的展品旗標覆寫它。只有對接尚未升級的後端 payload（完全
  // 沒有 v10 effective 欄位）才讀舊欄位，讓前端部署先後不一致時仍能顯示。
  function sightingWithCurrentEligibility(s) {
    const fromLocations = currentLocationEligibility(s);
    if (fromLocations) return fromLocations;
    const currentItem = typeof state.itemById === "function"
      ? state.itemById(s.item_id) : null;
    if (currentItem && Array.isArray(currentItem.location_ids) && !currentItem.location_ids.length) {
      // The live item still exists but its candidate pool is now empty.  Keep
      // the deprecated item flags only as the explicit no-location fallback;
      // never retain the fetch-time v10 effective fields.
      return {
        ...s,
        candidate_location_ids: [],
        eligibility_requires_two_players: !!currentItem.requires_two_players,
        eligibility_requires_cutter: !!currentItem.requires_cutter,
        eligibility_source: "legacy_item",
        location_eligibility_unresolved: false,
      };
    }
    // The item was present in the fetched history but has since been removed
    // from the live catalog.  Do not keep its stale effective flags alive in
    // the expanded history table; there is no current location authority.
    if (typeof state.itemById === "function"
      && s.item_id !== null && s.item_id !== undefined
      && !currentItem) {
      return {
        ...s,
        candidate_location_ids: [],
        eligibility_requires_two_players: null,
        eligibility_requires_cutter: null,
        eligibility_source: "unmatched",
        location_eligibility_unresolved: false,
      };
    }
    if (!hasOwn(s, "eligibility_requires_two_players")
      && !hasOwn(s, "eligibility_requires_cutter")) {
      // Pre-v10 payloads did not carry effective eligibility.  If there is no
      // resolvable point policy, retain their old live-master behaviour so an
      // already-open history table still follows an item edit.  This branch is
      // deliberately after currentLocationEligibility(): known/candidate
      // locations always remain authoritative in v10.
      const currentItem = typeof state.itemById === "function" && s.item_id !== null && s.item_id !== undefined
        ? state.itemById(s.item_id)
        : null;
      const legacyFlag = (field) => {
        if (currentItem && typeof currentItem[field] === "boolean") return currentItem[field];
        const sightingField = `item_${field}`;
        return typeof s[sightingField] === "boolean" ? s[sightingField] : null;
      };
      return {
        ...s,
        eligibility_requires_two_players: legacyFlag("requires_two_players"),
        eligibility_requires_cutter: legacyFlag("requires_cutter"),
        location_eligibility_unresolved: false,
      };
    }
    return s;
  }

  function finiteSightingNumber(value) {
    return typeof value === "number" && Number.isFinite(value) ? value : null;
  }

  function sightingSortValue(s, column) {
    switch (column.key) {
      case "recorded_at": {
        const text = nonEmptySightingText(s.recorded_at);
        const value = text ? Date.parse(text) : NaN;
        return Number.isFinite(value) ? value : null;
      }
      case "location":
        return sightingLocationLabel(s);
      case "item":
        return sightingItemLabel(s);
      case "requires_two_players":
        return typeof s.eligibility_requires_two_players === "boolean" ? s.eligibility_requires_two_players : null;
      case "requires_cutter":
        return typeof s.eligibility_requires_cutter === "boolean" ? s.eligibility_requires_cutter : null;
      case "price":
      case "item_bag_pct":
        return finiteSightingNumber(s[column.key]);
      case "cp":
        return sightingCpValue(s);
      case "is_requested":
      case "has_shot":
        return typeof s[column.key] === "boolean" ? s[column.key] : null;
      case "source":
        return nonEmptySightingText(s.source);
      default:
        return null;
    }
  }

  function compareSightingSortValues(a, b, column) {
    if (column.kind === "text") return sightingTextCollator.compare(a, b);
    // boolean 在 JS 中可安全轉 0/1：false < true；數字／時間直接相減。
    return Number(a) - Number(b);
  }

  // 原始順序是既有程式的 sightings.slice().reverse()（新到舊）。decorated
  // index 是最後一道穩定性保證：相等值與缺值不會因瀏覽器 sort 實作而跳列。
  function sortedSightings(sightings, sortState) {
    const original = (Array.isArray(sightings) ? sightings : []).slice().reverse();
    if (!sortState || !sortState.key || !sortState.direction) {
      return original.map(sightingWithCurrentEligibility);
    }
    const column = SIGHTING_SORT_COLUMNS.find((candidate) => candidate.key === sortState.key);
    if (!column) return original.map(sightingWithCurrentEligibility);
    return original.map((source, originalIndex) => {
      const sighting = sightingWithCurrentEligibility(source);
      return { sighting, originalIndex, value: sightingSortValue(sighting, column) };
    }).sort((a, b) => {
      const aMissing = a.value === null;
      const bMissing = b.value === null;
      // 缺值不論升冪／降冪都在最後；false 與 0 的 value 都不是 null。
      if (aMissing || bMissing) {
        if (aMissing && bMissing) return a.originalIndex - b.originalIndex;
        return aMissing ? 1 : -1;
      }
      const comparison = compareSightingSortValues(a.value, b.value, column);
      if (comparison === 0) return a.originalIndex - b.originalIndex;
      return comparison * sortState.direction;
    }).map((entry) => entry.sighting);
  }

  function sightingRequirementCell(value, unresolved) {
    const text = value === true ? "是" : (value === false ? "否" : (unresolved ? "待判定" : "—"));
    return ui.el("td", {
      class: "sighting-requirement" + (unresolved ? " text-bad" : ""),
      title: unresolved ? "候選點位的資格規則不一致；請先手動指派實際位置。" : "",
    }, [text]);
  }

  function tableFromSightingContainer(container) {
    if (!container) return null;
    if (container.tagName === "TABLE" || container.tag === "table") return container;
    return typeof container.querySelector === "function" ? container.querySelector("table") : null;
  }

  function buildSightingSortHeader(table) {
    const refs = {};
    const headerCells = SIGHTING_SORT_COLUMNS.map((column) => {
      const button = ui.el("button", {
        type: "button",
        class: "sighting-sort-button",
        title: `以${column.label}排序（原始 → 升冪 → 降冪 → 原始）`,
        onclick: () => {
          advanceSightingSort(table._sightingSortState, column.key);
          // 表頭按鈕本身不 replace：鍵盤按 Enter／Space 觸發 click 後，焦點
          // 仍留在同一個按鈕，使用者可連續完成三段式切換。
          syncSightingSortHeader(table);
          reconcileSightingsTableElement(
            table,
            table._sightingLatestSightings,
            table._sightingOpts,
          );
        },
      }, [column.label]);
      const th = ui.el("th", {
        class: "sighting-sort-header",
        scope: "col",
      }, [button]);
      refs[column.key] = { th, button, column };
      return th;
    });
    headerCells.push(ui.el("th", {
      class: "sighting-actions-header",
      scope: "col",
    }, ["操作"]));
    table._sightingSortHeaderRefs = refs;
    return ui.el("thead", {}, [ui.el("tr", {}, headerCells)]);
  }

  function syncSightingSortHeader(table) {
    const sortState = table._sightingSortState;
    const fingerprint = `${sortState.key || ""}|${sortState.direction || 0}`;
    const existing = table.querySelector("thead");
    if (!existing || !table._sightingSortHeaderRefs) {
      const next = buildSightingSortHeader(table);
      if (existing) existing.replaceWith(next); else table.insertBefore(next, table.firstChild || null);
      // 新建 header 沒有沿用舊 DOM；即使 sort state 沒變，也必須補齊文字、
      // class 與 aria-* 屬性。
      table._sightingSortHeaderFingerprint = null;
    }
    if (table._sightingSortHeaderFingerprint === fingerprint) return;

    SIGHTING_SORT_COLUMNS.forEach((column) => {
      const ref = table._sightingSortHeaderRefs[column.key];
      const active = sortState.key === column.key && !!sortState.direction;
      ref.th.className = "sighting-sort-header" + (active ? " sort-active" : "");
      ref.th.setAttribute("aria-sort", sightingSortAria(sortState, column.key));
      ref.button.className = "sighting-sort-button" + (active ? " sort-active" : "");
      ref.button.setAttribute(
        "aria-label",
        `以${column.label}排序，目前${sightingSortDescription(sortState, column.key)}`,
      );
      ref.button.textContent = column.label + sightingSortIndicator(sortState, column.key);
    });
    table._sightingSortHeaderFingerprint = fingerprint;
  }

  function rememberSightingTableState(table, sightings, opts) {
    const nextOpts = opts || table._sightingOpts || {};
    table._sightingOpts = nextOpts;
    table._sightingLatestSightings = Array.isArray(sightings) ? sightings : [];
    table._sightingSortState = nextOpts.sortState || table._sightingSortState || createSightingSortState();
  }

  function deferFocusedSightingRestore(tr, table) {
    if (tr._sightingFocusoutRestore) return;
    const listener = () => {
      // addEventListener({ once:true }) 是瀏覽器行為；額外做 identity guard，
      // 讓測試用的極簡 DOM（可能忽略 once option）也不會累積重複 restore。
      if (tr._sightingFocusoutRestore !== listener) return;
      tr._sightingFocusoutRestore = null;
      Promise.resolve().then(() => {
        if (!table || !table._sightingLatestSightings) return;
        reconcileSightingsTableElement(table, table._sightingLatestSightings, table._sightingOpts);
      });
    };
    tr._sightingFocusoutRestore = listener;
    tr.addEventListener("focusout", listener, { once: true });
  }

  function reconcileSightingsTableElement(table, sightings, opts) {
    if (!table) return;
    rememberSightingTableState(table, sightings, opts);
    syncSightingSortHeader(table);
    const tbody = table.querySelector("tbody");
    if (!tbody) return;
    const effectiveOpts = table._sightingOpts;
    const ordered = sortedSightings(table._sightingLatestSightings, table._sightingSortState);
    const byUid = new Map(ordered.map((s) => [s.uid, s]));

    Array.from(tbody.querySelectorAll("tr[data-uid]")).forEach((tr) => {
      if (!byUid.has(tr.dataset.uid)) tr.remove();
    });

    ordered.forEach((s, i) => {
      let tr = tbody.querySelector(`tr[data-uid="${CSS.escape(s.uid)}"]`);
      const focused = tr && tr.contains(document.activeElement);
      if (!tr) {
        tr = buildSightingRow(s, effectiveOpts, tbody);
      } else if (!focused && tr.dataset.sig !== sightingSignature(s)) {
        const newTr = buildSightingRow(s, effectiveOpts, tbody);
        tr.replaceWith(newTr);
        tr = newTr;
      }
      if (focused || tr.contains(document.activeElement)) {
        // 不能在使用者輸入時 replace / 搬動該列；失焦後用目前最新資料與
        // sort state 補一次 reconcile，避免它永遠留在排序前的位置。
        deferFocusedSightingRestore(tr, table);
        return;
      }
      const refNode = tbody.children[i];
      if (refNode !== tr) tbody.insertBefore(tr, refNode || null);
    });
  }

  function buildSightingsTable(sightings, opts) {
    opts = opts || {};
    const table = ui.el("table", {});
    rememberSightingTableState(table, sightings, opts);
    syncSightingSortHeader(table);
    table.appendChild(ui.el("tbody", {}));
    reconcileSightingsTableElement(table, sightings, opts);
    return table;
  }

  // 增補（第二輪 review H-1/H-2/M-1/M-2）：共用 reconcile。以 uid 為 key
  // 比對 desired（state 目前活著的 sightings）跟 DOM 現有的 <tr> 集合。排序
  // 僅搬動既有 DOM 節點，永不改寫傳入的 sightings 陣列／物件。
  function reconcileSightingsTable(tableWrap, sightings, opts) {
    reconcileSightingsTableElement(tableFromSightingContainer(tableWrap), sightings, opts);
  }

  function buildSightingRow(s, opts, ownerTbody) {
    opts = opts || {};
    let tr; // 下面組好後賦值；事件處理常式只在使用者互動後才會呼叫，屆時已賦值

    function replaceRow(updated) {
      const newTr = buildSightingRow(updated, opts, ownerTbody);
      if (tr.isConnected) {
        tr.replaceWith(newTr);
      } else if (ownerTbody) {
        // M-1：同一列並發編輯（例如改完價格緊接著勾指定）——較早送出、
        // 較晚回應的那次呼叫，閉包裡的 tr 這時可能已經被較晚送出、較早回應
        // 的那次呼叫換掉、從文件中 detach 了。對一個已經 detached 的節點呼叫
        // replaceWith 是靜默 no-op，較新那次的更新就會憑空消失。改成：找不到
        // 舊 tr 還在文件裡時，改以 uid 在目前 DOM（同一個 tbody 內，不查整個
        // document——場次頁跟統計頁展開明細可能同時存在兩份同 uid 的表格）
        // 重新定位；連 uid 都找不到（列已被刪除）就放棄，不要憑空插回一列
        // 已經不存在的資料。
        const current = ownerTbody.querySelector(`tr[data-uid="${CSS.escape(updated.uid)}"]`);
        if (current) {
          current.replaceWith(newTr);
        } else {
          return;
        }
      } else {
        return;
      }
      tr = newTr;
      opts.onRowUpdated && opts.onRowUpdated(updated);
    }

    const itemSelect = ui.el("select", {}, secondaryItemOptions(s.item_id));
    itemSelect.addEventListener("change", async () => {
      const val = itemSelect.value ? parseInt(itemSelect.value, 10) : null;
      try {
        const updated = await App.api.updateSighting(s.uid, { item_id: val });
        replaceRow(updated);
      } catch (e) {
        ui.toast("指派展品失敗：" + e.message, "error");
        itemSelect.value = s.item_id ? String(s.item_id) : "";
      }
    });

    const priceInput = ui.el("input", { type: "number", value: s.price });
    priceInput.addEventListener("change", ui.debounce(async () => {
      try {
        const updated = await App.api.updateSighting(s.uid, { price: parseInt(priceInput.value, 10) || 0 });
        replaceRow(updated);
      } catch (e) {
        ui.toast("更新價格失敗：" + e.message, "error");
      }
    }, 400));
    const priceCell = ui.el("div", { class: "price-cell" }, [
      priceInput,
      priceComparisonEl(s.price_comparison),
    ]);

    const requestedCheckbox = ui.el("input", { type: "checkbox" });
    requestedCheckbox.checked = !!s.is_requested;
    requestedCheckbox.addEventListener("change", async () => {
      try {
        const updated = await App.api.updateSighting(s.uid, { is_requested: requestedCheckbox.checked });
        replaceRow(updated);
      } catch (e) {
        ui.toast("更新指定狀態失敗：" + e.message, "error");
        requestedCheckbox.checked = !!s.is_requested;
      }
    });

    const deleteBtn = ui.el("button", {
      class: "btn-icon", title: "刪除紀錄",
      onclick: async () => {
        // 偵察紀錄刪除不需確認：OCR 誤記是日常操作，逐筆確認太干擾。
        // （場次/展品/點位層級的刪除仍保留確認。）
        // M-4：先鎖住按鈕再送出請求——避免使用者在 API 回應之前
        // 又點了一次，送出第二個 DELETE（該筆已經被刪，第二次會拿到 404
        // 錯誤 toast）。
        deleteBtn.disabled = true;
        try {
          await App.api.deleteSighting(s.uid);
          // 增補 #2：就地淡出＋移除這一個 <tr>，不重繪整張表。
          tr.classList.add("row-fade-out");
          setTimeout(() => {
            tr.remove();
            opts.onRowDeleted && opts.onRowDeleted(s);
          }, 220);
        } catch (e) {
          ui.toast("刪除失敗：" + e.message, "error");
          deleteBtn.disabled = false;
        }
      },
    }, ["🗑"]);

    // H7 (a)：raw_text 現在一律保留（就算命中了也存原始 OCR 文字），
    // 讓錯配可以回溯；needs_review 額外標「待確認」提醒使用者複核這筆
    // 紀錄。
    //
    // MEDIUM-1（Opus 5 review 第五輪）：這裡原本用 if-else **猜**是哪一種
    // 理由，實測猜錯——前綴命中的紀錄一定有 item_id，且共用池位置尚未收斂
    // 時 location_id 就是 NULL、candidate_location_ids 非空，這正好符合
    // 「位置分支」的猜測條件，於是對一筆使用者從未手動指派過的紀錄，顯示
    // 出「手動指派的位置已不在候選池內，已清除」這種捏造的理由。
    // MEDIUM-2 修法：理由改由後端算好、隨 sighting 存與回傳
    // （``review_reason``，見 app/services.py 的 REVIEW_REASON_* 常數），
    // 前端只負責對應文案，不再自己猜；位置衝突仍用獨立的
    // location_conflict 徽章（見 buildLocationCell 的 locationStatusBadge），
    // 不會跟這裡的 needs_review 混在一起。
    const REVIEW_REASON_LABELS = {
      low_score: "低信心度自動比對",
      zero_price: "價格為 0，可能 OCR 沒讀到",
      prefix_match: "名稱疑似被 OCR 截斷（唯一前綴比對命中），請核對原文",
      location_cleared: "手動指派的位置已不在候選池內，已清除",
    };
    const nameCellChildren = [itemSelect];
    if (s.raw_text) {
      nameCellChildren.push(
        ui.el("div", { class: "text-dim", style: "font-size:11px;" }, ["原文：" + s.raw_text])
      );
    }
    if (s.needs_review) {
      // 舊資料庫升級前的紀錄可能沒有 review_reason（見 db.py v7 migration
      // 的說明：無法可靠回推是哪一種，寧可留白也不猜），這裡退回通用文案。
      const reason = REVIEW_REASON_LABELS[s.review_reason] || "待確認，請複核這筆紀錄";
      nameCellChildren.push(
        ui.el("div", { class: "badge", style: "font-size:11px; color:#e8b73b;" }, [`⚠ 待確認（${reason}）`])
      );
    }
    const nameCell = ui.el("div", {}, nameCellChildren);

    tr = ui.el("tr", { "data-uid": s.uid }, [
      ui.el("td", {}, [ui.fmtTime(s.recorded_at)]),
      buildLocationCell(s, opts, replaceRow),
      ui.el("td", {}, [nameCell]),
      sightingRequirementCell(s.eligibility_requires_two_players, s.location_eligibility_unresolved),
      sightingRequirementCell(s.eligibility_requires_cutter, s.location_eligibility_unresolved),
      ui.el("td", {}, [priceCell]),
      ui.el("td", {}, [s.item_bag_pct !== null && s.item_bag_pct !== undefined ? s.item_bag_pct + "%" : "-"]),
      ui.el("td", { class: "mono" }, [cpCellText(s)]),
      ui.el("td", {}, [requestedCheckbox]),
      buildShotCell(s),
      ui.el("td", {}, [ui.el("span", { class: "badge" + (s.source === "ocr" ? " badge-good" : "") }, [s.source === "ocr" ? "OCR" : "手動"])]),
      ui.el("td", {}, [deleteBtn]),
    ]);
    tr.dataset.sig = sightingSignature(s);
    if (s.is_requested) tr.style.background = "rgba(232,183,59,.06)";
    return tr;
  }

  // 增補 #2：偵察紀錄的「刪除／編輯」在場次頁（進行中場次）都只需要同步
  // state.activeRun 的彙總數字（件數/總值），再靠既有的 "activeRun" 事件
  // 讓標頭文字、地圖標記、表格本身（reconcileSightingsTable）等其他監聽者
  // 自然跟上——完全不必重新整個 GET 一次 /api/runs/{id}。
  function makeSightingOpts() {
    return {
      sortState: activeSightingSort,
      // 增補（共用輪換池與位置推定）：找對調夥伴要看「同一場次目前所有
      // sighting」，不是只看這一列自己——場次頁的資料來源就是
      // state.activeRun.sightings。
      getSightings: () => (state.activeRun && state.activeRun.sightings) || [],
      onRowDeleted: (deleted) => {
        if (!state.activeRun || !state.activeRun.sightings) return;
        state.activeRun.sightings = state.activeRun.sightings.filter((x) => x.uid !== deleted.uid);
        state.activeRun.sighting_count = state.activeRun.sightings.length;
        state.activeRun.total_value = state.activeRun.sightings.reduce((sum, x) => sum + (x.price || 0), 0);
        state.emit("activeRun", state.activeRun);
      },
      onRowUpdated: (updated) => {
        if (!state.activeRun || !state.activeRun.sightings) return;
        const idx = state.activeRun.sightings.findIndex((x) => x.uid === updated.uid);
        if (idx >= 0) state.activeRun.sightings[idx] = updated;
        state.activeRun.total_value = state.activeRun.sightings.reduce((sum, x) => sum + (x.price || 0), 0);
        state.emit("activeRun", state.activeRun);
      },
    };
  }

  function renderSightingsCard(run, out) {
    const card = ui.el("div", { class: "card" });
    const countSpan = ui.el("span", { class: "text-dim" }, [`共 ${run.sightings ? run.sightings.length : 0} 筆`]);
    const toolbar = ui.el("div", { class: "sightings-toolbar" }, [
      countSpan,
      ui.el("button", { class: "btn btn-secondary", onclick: () => toggleAddForm(card, run, out) }, ["手動新增"]),
    ]);
    card.appendChild(toolbar);

    const addFormBox = ui.el("div", { id: "manual-add-box" });
    card.appendChild(addFormBox);

    const tableWrap = ui.el("div", { class: "table-wrap" }, [
      buildSightingsTable(run.sightings, makeSightingOpts()),
    ]);
    card.appendChild(tableWrap);

    if (out) {
      out.sightingsCount = countSpan;
      out.tableWrap = tableWrap;
      out.addFormBox = addFormBox;
    }
    return card;
  }

  function toggleAddForm(card, run, out) {
    const box = card.querySelector("#manual-add-box");
    if (box.childElementCount) { box.innerHTML = ""; return; }
    box.innerHTML = "";

    const select = ui.el("select", {}, secondaryItemOptions(null));
    const rawInput = ui.el("input", { type: "text", placeholder: "或填入原文（未比對到展品時）" });
    const priceInput = ui.el("input", { type: "number", placeholder: "價格", value: "0" });
    const requestedCb = ui.el("input", { type: "checkbox" });

    box.appendChild(ui.el("div", { class: "popover", style: "position:static; display:block; margin-bottom:10px;" }, [
      ui.el("h3", {}, ["手動新增偵察紀錄"]),
      ui.el("div", { class: "row" }, [ui.el("label", { class: "field", style: "flex:1;" }, ["選擇展品", select])]),
      ui.el("div", { class: "row" }, [ui.el("label", { class: "field", style: "flex:1;" }, ["原文（若未選展品）", rawInput])]),
      ui.el("div", { class: "row" }, [
        ui.el("label", { class: "field" }, ["價格", priceInput]),
        ui.el("label", { class: "field" }, ["買家指定", requestedCb]),
      ]),
      ui.el("div", { class: "actions" }, [
        ui.el("button", { class: "btn", onclick: () => { box.innerHTML = ""; } }, ["取消"]),
        ui.el("button", {
          class: "btn btn-primary",
          onclick: async () => {
            try {
              const created = await App.api.createSighting({
                run_id: run.id,
                item_id: select.value ? parseInt(select.value, 10) : null,
                raw_text: rawInput.value.trim(),
                price: parseInt(priceInput.value, 10) || 0,
                is_requested: requestedCb.checked,
              });
              // 增補 #2（H-1/H-2 修過後簡化）：只需要改 state + emit，表格本身
              // 交給 updateActiveRun() 的 reconcileSightingsTable 插入這一列，
              // 不必再自己額外呼叫一次 upsert——避免兩條路徑同時動同一列。
              if (state.activeRun) {
                state.activeRun.sightings = state.activeRun.sightings || [];
                state.activeRun.sightings.push(created);
                state.activeRun.sighting_count = state.activeRun.sightings.length;
                state.activeRun.total_value = state.activeRun.sightings.reduce((sum, x) => sum + (x.price || 0), 0);
                state.emit("activeRun", state.activeRun);
              }
              box.innerHTML = "";
              ui.toast("已新增紀錄", "success");
            } catch (e) {
              ui.toast("新增失敗：" + e.message, "error");
            }
          },
        }, ["新增"]),
      ]),
    ]));
  }

  function flashRow(sighting) {
    // L9：uid 是 UUID，理論上不含特殊字元，但直接字串內插進 CSS selector
    // 仍是壞習慣（若 uid 含引號會讓 selector 語法錯誤甚至可被利用）；
    // 用 CSS.escape 讓它一律是安全的 attribute selector 值。
    const tr = document.querySelector(`tr[data-uid="${CSS.escape(sighting.uid)}"]`);
    if (!tr) return;
    tr.classList.remove("flash-row");
    void tr.offsetWidth; // 強制 reflow 讓動畫可以重新觸發
    tr.classList.add("flash-row");
  }

  // 增補 #2（H-1/H-2 修過後簡化）：state.js 的 ws:sighting handler 一定是
  // 先 emit "activeRun"、再 emit "sightingLive"（見 state.js）。也就是說
  // 這筆資料的插入/更新，在 handleSightingLive 執行的當下，已經透過稍早那次
  // "activeRun" 事件觸發的 updateActiveRun() → reconcileSightingsTable()
  // 處理完了——這裡只需要補一個 flash 動畫，提醒使用者「這筆剛剛有異動」。
  function handleSightingLive(sighting) {
    if (!refs || !refs.tableWrap || !state.activeRun) return;
    if (sighting.run_id !== state.activeRun.id) return;
    flashRow(sighting);
  }

  // ---------------- 1–4 人方案比較 ----------------

  // 進行中場次與歷史場次使用同一個比較元件。
  // 它固定顯示 1–4 人，不新增第二個人數輸入欄。
  // 實際人數仍以場次收益資料卡的「人數 N」為準。
  // 目前改成一次取得四種人數的方案，不會改動場次實際人數。
  //
  // 每個元件保存自己的展開覆寫與請求序號。
  // 場次內容或展品主檔異動會合併成一次重算。
  // 手動展開／收合狀態跨背景重算保留。
  // 收合歷史列、切換場次或結束進行中場次時會使元件失效。
  // 主動重算也會取消尚未送出的 debounce timer。
  // 所有金額都只讀四方案 API 的 canonical 欄位。
  // active 與 history 不共用 instance，因而不會互相污染展開狀態。
  // 每個 detail control 都有由 serial 產生的唯一 ID。
  // 重新 render 後會將展開按鈕焦點還給相同的人數列。
  // 載入、更新失敗與上次成功結果都在元件內清楚呈現。
  //
  // 每個 active/history widget 均持有自己的 serial，避免同時存在的兩張表的
  // 展開控制與 late response 互相覆寫。
  let planComparisonSerial = 0;
  const PLAN_PLAYERS = [1, 2, 3, 4];

  function isPlanPlayers(value) {
    return Number.isInteger(value) && value >= 1 && value <= 4;
  }

  function planMoneyText(value, options) {
    options = options || {};
    if (typeof value !== "number" || !Number.isFinite(value)) return "—";
    const amount = ui.fmtMoney(Math.abs(value));
    if (options.cutter && value > 0) return `−$${amount}`;
    return value < 0 ? `−$${amount}` : `$${amount}`;
  }

  function planPercentText(value) {
    return typeof value === "number" && Number.isFinite(value) ? `${ui.fmtNum(value, 1)}%` : "—";
  }

  function warningReasons(warning) {
    return Array.isArray(warning && warning.reasons)
      ? warning.reasons.map(eligibilityReasonLabel).join("、")
      : "";
  }

  function planItemText(item) {
    if (!item || typeof item !== "object") return "資料不完整";
    return `${item.name || "未命名物品"}　${planMoneyText(item.price)}（${planPercentText(item.bag_pct)}）`
      + (item.estimated ? "［暫估］" : "")
      + (item.is_requested ? "［買家指定］" : "");
  }

  function assertPlanPayload(payload, runId) {
    if (!payload || typeof payload !== "object" || payload.run_id !== runId) {
      throw new Error("方案資料與目前場次不一致");
    }
    if (!Array.isArray(payload.plans)) throw new Error("方案資料缺少四人數方案");
    const byPlayers = new Map();
    payload.plans.forEach((plan) => {
      if (!plan || typeof plan !== "object" || !isPlanPlayers(plan.players) || byPlayers.has(plan.players)) {
        throw new Error("方案資料的人數欄位不正確");
      }
      byPlayers.set(plan.players, plan);
    });
    if (byPlayers.size !== PLAN_PLAYERS.length || PLAN_PLAYERS.some((players) => !byPlayers.has(players))) {
      throw new Error("方案資料必須完整包含 1–4 人");
    }
    if (payload.actual_players !== null && payload.actual_players !== undefined && !isPlanPlayers(payload.actual_players)) {
      throw new Error("方案資料的實際人數不正確");
    }
    if (payload.recommended_players !== null && payload.recommended_players !== undefined
      && !isPlanPlayers(payload.recommended_players)) {
      throw new Error("方案資料的推薦人數不正確");
    }
    return byPlayers;
  }

  function eligibilityReasonLabel(reason) {
    const labels = {
      requires_two_players: "需要至少兩名玩家",
      requires_cutter: "需要切割器",
      requires_two_players_unresolved: "是否需要雙人尚未判定（請先指派實際位置）",
      requires_cutter_unresolved: "是否需要切割器尚未判定（請先指派實際位置）",
      location_eligibility_unresolved: "候選點位資格尚未完整判定",
      capacity_unfit: "背包容量不足",
      cutter_mode_pending: "切割器取得方式待確認",
      postal_van_price_unconfirmed: "郵局車價格尚未確認",
      unsupported_legacy_actual_players: "歷史場次人數不支援",
      approximate_plan: "包含近似計算方案",
    };
    return labels[reason] || String(reason || "未知原因");
  }

  function planWarningText(warning) {
    const safeWarning = warning && typeof warning === "object" ? warning : {};
    const reasons = warningReasons(safeWarning);
    const item = safeWarning.item_name ? `「${safeWarning.item_name}」` : "";
    switch (safeWarning.code) {
      case "requested_item_ineligible":
        return `⚠ 買家指定品${item}不符合資格：${reasons}。`;
      case "location_eligibility_unresolved":
        return `⚠ ${item || "此展品"}的候選點位資格尚未完整判定，已依本方案需求保守排除；請在偵察紀錄中指派實際位置（${reasons || "資格未判定"}）。`;
      case "requested_item_unfit":
        return `⚠ 買家指定品${item}裝不下：${reasons}。`;
      case "cutter_mode_pending":
        return "⚠ 切割器取得方式待確認：暫不扣房主成本，需切割器物品暫列入候選。";
      case "postal_van_price_unconfirmed":
        return `⚠ ${item || "郵局車"}價格尚未確認，已以暫估金額納入。`;
      case "unsupported_legacy_actual_players":
        return "⚠ 本場記錄的人數不在 1–4 範圍，未標示實際人數。";
      case "recommendation_uses_approximate_plans": {
        const players = Array.isArray(safeWarning.value) ? safeWarning.value.join("、") : "部分";
        return `⚠ 推薦比較含近似解方案：${players} 人。`;
      }
      default:
        return `⚠ ${safeWarning.code || "方案警告"}${reasons ? `：${reasons}` : ""}`;
    }
  }

  function planDetailList(title, values, formatter, className) {
    const rows = Array.isArray(values) ? values : [];
    const box = ui.el("div", { class: className || "plan-detail-list" }, [ui.el("h4", {}, [title])]);
    if (!rows.length) {
      box.appendChild(ui.el("div", { class: "text-dim" }, ["沒有資料"]));
      return box;
    }
    box.appendChild(ui.el("ul", {}, rows.map((value) => ui.el("li", {}, [formatter(value)]))));
    return box;
  }

  function renderPlanDetail(plan, players) {
    const detail = ui.el("div", { class: "plan-detail-body" });
    const exact = plan.solve_status === "exact";
    const approximate = plan.solve_status === "approximate";
    detail.appendChild(ui.el("div", { class: approximate ? "warn-box plan-solve-note" : "text-dim plan-solve-note" }, [
      approximate ? "近似解：精確計算逾時。" : (exact ? "精確解：已證明最優。" : "解題狀態資料不完整。"),
      plan.solve_note ? ` ${plan.solve_note}` : "",
    ]));

    const selected = Array.isArray(plan.selected) ? plan.selected : null;
    const capacities = Array.isArray(plan.capacity_used_per_bag) ? plan.capacity_used_per_bag : null;
    const skipped = Array.isArray(plan.skipped) ? plan.skipped : null;
    const excludedItems = Array.isArray(plan.excluded_items) ? plan.excluded_items : null;
    const warnings = Array.isArray(plan.warnings) ? plan.warnings : null;
    if (!selected || !capacities || !skipped || !excludedItems || !warnings) {
      detail.appendChild(ui.el("div", { class: "warn-box" }, ["⚠ 方案明細資料不完整；金額比較仍可參考。"]));
    }

    const bags = ui.el("div", { class: "plan-bag-grid" });
    for (let bag = 0; bag < players; bag += 1) {
      const items = selected ? selected.filter((entry) => entry && entry.bag === bag) : [];
      const used = capacities && typeof capacities[bag] === "number" && Number.isFinite(capacities[bag])
        ? capacities[bag] : null;
      const list = items.length
        ? ui.el("ul", {}, items.map((entry) => ui.el("li", {}, [planItemText(entry.item)])))
        : ui.el("div", { class: "text-dim" }, ["沒有選入物品"]);
      const fill = used === null ? 0 : Math.max(0, Math.min(100, used));
      bags.appendChild(ui.el("div", { class: "bag-card" }, [
        ui.el("h4", {}, [`背包 ${bag + 1}`]),
        list,
        ui.el("div", { class: "capacity-bar" }, [ui.el("div", { style: `width:${fill}%;` })]),
        ui.el("div", { class: "text-dim plan-capacity" }, [`容量使用率：${used === null ? "—" : ui.fmtNum(used, 1) + "%"}`]),
      ]));
    }
    detail.appendChild(bags);

    if (skipped && skipped.length) {
      detail.appendChild(planDetailList("未選入（容量不足或非最佳組合）", skipped, planItemText));
    }
    if (excludedItems && excludedItems.length) {
      detail.appendChild(planDetailList("因資格無法取得", excludedItems, (entry) => {
        const item = entry && entry.item;
        const reasons = warningReasons(entry);
        return `${planItemText(item)}（${reasons || "資格不符"}）`;
      }, "plan-detail-list plan-excluded-list"));
    }
    if (warnings) {
      warnings.forEach((warning) => {
        detail.appendChild(ui.el("div", { class: "warn-box" }, [planWarningText(warning)]));
      });
    }
    return detail;
  }

  function renderPlanComparisonWidget(runId) {
    const serial = ++planComparisonSerial;
    const card = ui.el("div", {
      class: "card plan-comparison-widget", "data-run-id": String(runId), "data-plan-widget": String(serial),
    });
    const calculateBtn = ui.el("button", { class: "btn btn-primary", type: "button" }, ["重新計算"]);
    const status = ui.el("div", { class: "text-dim plan-comparison-status", role: "status", "aria-live": "polite" });
    const resultBox = ui.el("div", { class: "plan-comparison-result" });
    card.appendChild(ui.el("div", { class: "plan-comparison-toolbar" }, [calculateBtn, status]));
    card.appendChild(resultBox);

    let requestSequence = 0;
    let autoTimer = null;
    let disposed = false;
    let lastSuccessfulPayload = null;
    const expansionOverrides = new Map();

    function setStatus(message, kind) {
      status.className = "plan-comparison-status " + (kind ? `text-${kind}` : "text-dim");
      status.textContent = message;
    }

    function defaultExpandedPlayers(payload) {
      const defaults = new Set();
      if (isPlanPlayers(payload.actual_players)) defaults.add(payload.actual_players);
      if (isPlanPlayers(payload.recommended_players)) defaults.add(payload.recommended_players);
      return defaults;
    }

    function expandedFor(players, defaults) {
      return expansionOverrides.has(players) ? expansionOverrides.get(players) : defaults.has(players);
    }

    function renderPayload(payload) {
      const planByPlayers = assertPlanPayload(payload, runId);
      const focused = document.activeElement;
      const focusedPlayers = focused && focused._planComparisonSerial === serial
        ? focused._planComparisonPlayers : null;
      const defaults = defaultExpandedPlayers(payload);
      const expandButtons = new Map();
      resultBox.innerHTML = "";

      if (Array.isArray(payload.warnings)) {
        payload.warnings.forEach((warning) => {
          resultBox.appendChild(ui.el("div", { class: "warn-box plan-set-warning" }, [planWarningText(warning)]));
        });
      }
      if (payload.recommended_players === null) {
        resultBox.appendChild(ui.el("div", { class: "text-dim plan-no-recommendation" }, [
          "無推薦（所有方案次要總價皆為 $0）。",
        ]));
      }

      const table = ui.el("table", { class: "plan-comparison-table" }, [
        ui.el("thead", {}, [ui.el("tr", {}, [
          "方案人數", "次要總價", "次要每人分紅", "團隊總收益", "整體每人分紅", "切割器房主成本", "房主實收",
        ].map((label) => ui.el("th", {}, [label])))]),
      ]);
      const tbody = ui.el("tbody", {});
      PLAN_PLAYERS.forEach((players) => {
        const plan = planByPlayers.get(players);
        const expanded = expandedFor(players, defaults);
        const detailId = `plan-comparison-${serial}-${players}`;
        const badges = [];
        if (payload.actual_players === players) badges.push(ui.el("span", { class: "badge" }, ["實際人數"]));
        if (payload.recommended_players === players) badges.push(ui.el("span", { class: "badge badge-good" }, ["推薦"]));
        if (plan.solve_status === "exact") badges.push(ui.el("span", { class: "badge" }, ["精確"]));
        else if (plan.solve_status === "approximate") badges.push(ui.el("span", { class: "badge badge-pending" }, ["近似"]));
        else badges.push(ui.el("span", { class: "badge badge-pending" }, ["資料不完整"]));
        if (plan.has_estimates) badges.push(ui.el("span", { class: "badge badge-pending" }, ["含暫估"]));
        const expandAction = expanded ? "收合明細" : "展開明細";
        const expandBtn = ui.el("button", {
          class: "btn btn-secondary plan-expand-toggle", type: "button",
          "aria-expanded": String(expanded), "aria-controls": detailId,
          "aria-label": `${players} 人方案：${expandAction}`, "data-players": String(players),
        }, [expandAction]);
        expandBtn._planComparisonSerial = serial;
        expandBtn._planComparisonPlayers = players;
        expandBtn.addEventListener("click", () => {
          const defaultValue = defaults.has(players);
          const next = !expandedFor(players, defaults);
          if (next === defaultValue) expansionOverrides.delete(players);
          else expansionOverrides.set(players, next);
          renderPayload(payload);
        });
        expandButtons.set(players, expandBtn);
        tbody.appendChild(ui.el("tr", { class: "plan-comparison-row", "data-players": String(players) }, [
          ui.el("td", {}, [ui.el("div", { class: "plan-player-cell" }, [
            ui.el("strong", {}, [`${players} 人`]), expandBtn, ui.el("span", { class: "plan-badges" }, badges),
          ])]),
          ui.el("td", {}, [planMoneyText(plan.secondary_total)]),
          ui.el("td", {}, [planMoneyText(plan.secondary_per_player)]),
          ui.el("td", { class: "text-gold" }, [planMoneyText(plan.team_total)]),
          ui.el("td", { class: "text-gold" }, [planMoneyText(plan.overall_per_player)]),
          ui.el("td", { class: plan.cutter_host_cost > 0 ? "text-bad" : "" }, [planMoneyText(plan.cutter_host_cost, { cutter: true })]),
          ui.el("td", { class: "text-gold" }, [planMoneyText(plan.host_take)]),
        ]));
        const detailRow = ui.el("tr", { class: "plan-comparison-detail", id: detailId, "data-players": String(players) }, [
          ui.el("td", { colspan: "7" }, [renderPlanDetail(plan, players)]),
        ]);
        detailRow.hidden = !expanded;
        tbody.appendChild(detailRow);
      });
      table.appendChild(tbody);
      resultBox.appendChild(ui.el("div", { class: "table-wrap" }, [table]));
      if (focusedPlayers !== null && expandButtons.has(focusedPlayers)) {
        const target = expandButtons.get(focusedPlayers);
        if (typeof target.focus === "function") target.focus();
      }
    }

    function renderInitialError(message) {
      resultBox.innerHTML = "";
      resultBox.appendChild(ui.el("div", { class: "warn-box plan-comparison-error" }, [`計算失敗：${message}`]));
    }

    async function calculateNow() {
      if (disposed) return;
      if (autoTimer !== null) {
        clearTimeout(autoTimer);
        autoTimer = null;
      }
      const sequence = ++requestSequence;
      calculateBtn.disabled = true;
      card.setAttribute("aria-busy", "true");
      setStatus(lastSuccessfulPayload ? "重新計算中…" : "計算四套方案中…");
      try {
        const payload = await App.api.plans(runId);
        if (disposed || sequence !== requestSequence) return;
        assertPlanPayload(payload, runId);
        renderPayload(payload);
        lastSuccessfulPayload = payload;
        setStatus("方案已更新");
      } catch (e) {
        if (disposed || sequence !== requestSequence) return;
        const message = e && e.message ? e.message : String(e || "未知錯誤");
        if (lastSuccessfulPayload) {
          setStatus(`更新失敗，仍顯示上次結果：${message}`, "bad");
        } else {
          renderInitialError(message);
          setStatus(`計算失敗：${message}`, "bad");
        }
      } finally {
        if (!disposed && sequence === requestSequence) {
          calculateBtn.disabled = false;
          card.setAttribute("aria-busy", "false");
        }
      }
    }

    function scheduleRecalculate() {
      if (disposed) return;
      if (autoTimer !== null) clearTimeout(autoTimer);
      autoTimer = setTimeout(() => {
        autoTimer = null;
        calculateNow();
      }, 180);
    }

    function destroy() {
      if (disposed) return;
      disposed = true;
      requestSequence += 1;
      if (autoTimer !== null) clearTimeout(autoTimer);
      autoTimer = null;
      calculateBtn.disabled = true;
      card.setAttribute("aria-busy", "false");
    }

    calculateBtn.addEventListener("click", calculateNow);
    card.recalculate = scheduleRecalculate;
    card.recalculateNow = calculateNow;
    card.destroy = destroy;
    // 只建立一個可取消的初次 timer；沒有輪詢或常駐 background job。
    setStatus("計算四套方案中…");
    calculateBtn.disabled = true;
    card.setAttribute("aria-busy", "true");
    scheduleRecalculate();
    return card;
  }


  global.App = global.App || {};
  App.runs = {
    init, buildSightingsTable, makeSightingOpts, renderPlanComparisonWidget, reconcileSightingsTable,
    renderRunFieldsCard, findSwapPartner, swapPresumedLocations,
    createSightingSortState, advanceSightingSort, sortedSightings,
  };
})(window);
