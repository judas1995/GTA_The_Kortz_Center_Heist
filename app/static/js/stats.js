// stats.js — 統計分頁：展品總表（可排序/可編輯）、點位輪換統計、
// 場次歷史（可展開明細、含 what-if 背包建議）。
(function (global) {
  "use strict";

  const { ui, state } = App;

  let itemsSort = { col: "name", dir: 1 };
  let cachedItemStats = [];
  let itemsEditMode = false;
  let itemRowRefs = {}; // item_id -> { tr, row }
  let itemsTbodyEl = null;
  let itemsSectionEl = null; // 目前掛在畫面上的展品總表 card，供編輯模式切換整段替換

  let expandedRunId = null;
  let expandedRunDetail = null;
  let expandedOptimizerRecalculate = null;
  let runRowRefs = {}; // run_id -> { tr, countCell, totalCell }

  function init() {
    // L-7：統計頁本身雖然沒有即時性要求（切換到此分頁時由 main.js 呼叫
    // activate() 重新載入），但如果使用者展開的場次明細剛好就是「目前進行中
    // 的場次」，OCR/手動即時進帳不會自動反映到這個展開的表格——它走的是
    // 跟 runs.js 完全不同的 render 路徑（updateActiveRun 只 reconcile 場次頁
    // 自己的表格），導致展開中的明細留著舊快照，外層件數/總價也不會動。
    // 這裡額外訂閱同一個 "sightingLive" 事件：state.js 保證它一定晚於同一筆
    // 資料的 "activeRun" 事件送出（見 state.js ws:sighting handler），此時
    // state.activeRun.sightings 已經是最新的，可以直接拿來 reconcile。
    state.on("sightingLive", handleLiveSightingForExpandedRun);
  }

  async function activate() {
    const container = document.getElementById("stats-content");
    container.innerHTML = "載入中…";
    try {
      const [itemStats, locStats, runs] = await Promise.all([
        App.api.statsItems(),
        App.api.statsLocations(),
        App.api.listRuns(),
      ]);
      cachedItemStats = itemStats;
      itemsEditMode = false;
      expandedRunId = null;
      expandedRunDetail = null;
      expandedOptimizerRecalculate = null;
      runRowRefs = {};

      container.innerHTML = "";
      container.appendChild(ui.el("h2", { class: "section-title" }, ["展品總表 / CP 值排名"]));
      itemsSectionEl = renderItemsSection();
      container.appendChild(itemsSectionEl);
      container.appendChild(ui.el("h2", { class: "section-title" }, ["點位輪換統計"]));
      container.appendChild(renderLocationCards(locStats));
      container.appendChild(ui.el("h2", { class: "section-title" }, ["場次歷史"]));
      container.appendChild(renderRunsTable(runs));
    } catch (e) {
      container.innerHTML = "";
      container.appendChild(ui.el("div", { class: "text-bad" }, ["載入統計失敗：" + e.message]));
    }
  }

  // =========================================================================
  // 展品總表（可排序 + 增補 #4 編輯模式 + 增補 #5 CP min/avg/max）
  // =========================================================================

  const ITEM_COLS = [
    { key: "name", label: "名稱" },
    // 增補（共用輪換池）：一個展品現在可能同時屬於多個點位，欄位改成
    // location_names（複數陣列），排序時用逗號合併字串比較。
    { key: "location_names", label: "點位" },
    { key: "bag_pct", label: "占比%" },
    { key: "sighting_count", label: "出現次數" },
    { key: "requested_count", label: "指定次數" },
    { key: "price_min", label: "最低" },
    { key: "price_avg", label: "平均" },
    { key: "price_max", label: "最高" },
    { key: "cp_value", label: "CP值" },
  ];

  function sortedItemStats() {
    const rows = cachedItemStats.slice();
    rows.sort((a, b) => {
      // 增補 #5：CP 排序以平均值（cp_value）為準，min/max 只是顯示用的輔助範圍。
      const av = a[itemsSort.col];
      const bv = b[itemsSort.col];
      if (av === null || av === undefined) return 1;
      if (bv === null || bv === undefined) return -1;
      if (Array.isArray(av)) return av.join("、").localeCompare(Array.isArray(bv) ? bv.join("、") : "") * itemsSort.dir;
      if (typeof av === "string") return av.localeCompare(bv) * itemsSort.dir;
      return (av - bv) * itemsSort.dir;
    });
    return rows;
  }

  // 增補 #5：CP 值呈現選擇——單一欄顯示平均值，範圍（min~max）用小字附註在
  // 下方並附上 title tooltip。理由：三欄（min/avg/max）會讓本來就很寬的表格
  // 更擁擠，尤其現在編輯模式又要塞下拉選單/輸入框；一欄 + 小字附註兼顧
  // 「一眼看到平均」與「需要時看得到範圍」，也不用額外加橫向捲動。
  function cpCellContent(row) {
    if (row.cp_value === null || row.cp_value === undefined) {
      return ui.el("span", {}, ["-"]);
    }
    const hasRange = row.cp_min !== null && row.cp_min !== undefined && row.cp_max !== null && row.cp_max !== undefined;
    // L-1：跟偵察紀錄表（runs.js 的 cpCellText）統一用 ui.fmtInt——原本這裡
    // 用 fmtNum（無千分位），偵察紀錄表用 toLocaleString（有千分位），兩邊
    // 顯示格式對不上。
    const rangeText = hasRange ? `${ui.fmtInt(row.cp_min)} ~ ${ui.fmtInt(row.cp_max)}` : null;
    const children = [
      ui.el("div", { title: rangeText ? `範圍（min~max）：${rangeText}` : "" }, [ui.fmtInt(row.cp_value)]),
    ];
    if (rangeText) {
      children.push(ui.el("div", { class: "text-dim", style: "font-size:10px;" }, [rangeText]));
    }
    return ui.el("div", {}, children);
  }

  // REVIEW-4 L1：所屬點位改成 checkbox 清單（跟地圖側欄的 locationCheckList
  // 一致），取代原本的 <select multiple>。原生 select multiple 不按 Ctrl
  // 直接點一個選項會清掉其他所有選取、且 change 立即整批 PUT 存檔——一次
  // 誤點就靜默把展品從其他點位的池移除。checkbox 每個選項各自獨立勾選，
  // 沒有這個風險。
  function locationMultiSelectFor(selectedIds) {
    const wrap = ui.el("div", { class: "loc-checklist loc-checklist-compact" });
    state.locations.forEach((loc) => {
      const cb = ui.el("input", { type: "checkbox" });
      cb.checked = (selectedIds || []).includes(loc.id);
      cb.dataset.locId = String(loc.id);
      wrap.appendChild(ui.el("label", { class: "loc-check-item" }, [cb, `${loc.name}（${loc.floor}）`]));
    });
    return wrap;
  }

  function readLocationMultiSelect(wrap) {
    return Array.from(wrap.querySelectorAll("input[type=checkbox]"))
      .filter((cb) => cb.checked)
      .map((cb) => parseInt(cb.dataset.locId, 10));
  }

  function itemTypeOptions(selectedType) {
    return ["secondary", "primary"].map((v) => {
      const o = ui.el("option", { value: v }, [v === "secondary" ? "次要" : "主要"]);
      if (v === selectedType) o.setAttribute("selected", "selected");
      return o;
    });
  }

  function renderItemsSection() {
    const wrap = ui.el("div", { class: "card" });
    const toolbar = ui.el("div", { class: "sightings-toolbar" }, [
      ui.el("span", { class: "text-dim" }, [
        itemsEditMode ? "編輯模式：可直接修改名稱/點位/占比/類型、刪除或新增展品（排序已停用）" : "",
      ]),
      ui.el("button", {
        class: "btn " + (itemsEditMode ? "btn-primary" : "btn-secondary"),
        onclick: () => {
          itemsEditMode = !itemsEditMode;
          const fresh = renderItemsSection();
          itemsSectionEl.replaceWith(fresh);
          itemsSectionEl = fresh;
        },
      }, [itemsEditMode ? "完成編輯" : "編輯模式"]),
    ]);
    wrap.appendChild(toolbar);
    if (itemsEditMode) wrap.appendChild(addItemStatForm());
    wrap.appendChild(ui.el("div", { class: "table-wrap" }, [renderItemsTableEl()]));
    return wrap;
  }

  function renderItemsTableEl() {
    const table = ui.el("table", {});
    const headerCells = ITEM_COLS.map((c) => ui.el("th", {
      class: itemsSort.col === c.key ? "sort-active" : "",
      style: itemsEditMode ? "cursor:not-allowed; opacity:.5;" : "",
      onclick: () => {
        // 增補 #4：編輯模式與排序功能擇一——編輯中每列都是輸入框，若允許排序
        // 觸發整表重建，使用者打到一半的欄位會被打斷。選擇「編輯中停用排序」
        // （而不是「排序時保留輸入狀態」），因為編輯本來就需要對照真實資料
        // 順序（例如依點位分組看展品），排序停用不影響編輯操作本身。
        if (itemsEditMode) return;
        if (itemsSort.col === c.key) itemsSort.dir *= -1; else { itemsSort.col = c.key; itemsSort.dir = 1; }
        const fresh = renderItemsSection();
        itemsSectionEl.replaceWith(fresh);
        itemsSectionEl = fresh;
      },
    }, [c.label + (itemsSort.col === c.key ? (itemsSort.dir === 1 ? " ▲" : " ▼") : "")]));
    if (itemsEditMode) headerCells.push(ui.el("th", {}, [""]));
    table.appendChild(ui.el("thead", {}, [ui.el("tr", {}, headerCells)]));

    const tbody = ui.el("tbody", {});
    itemRowRefs = {};
    sortedItemStats().forEach((row) => tbody.appendChild(itemStatRow(row)));
    table.appendChild(tbody);
    itemsTbodyEl = tbody;
    return table;
  }

  function itemStatRow(row) {
    const tr = itemsEditMode ? itemStatRowEditable(row) : itemStatRowReadOnly(row);
    itemRowRefs[row.item_id] = { tr, row };
    return tr;
  }

  function itemStatRowReadOnly(row) {
    return ui.el("tr", { "data-item-id": String(row.item_id) }, [
      ui.el("td", {}, [row.name]),
      ui.el("td", {}, [(row.location_names || []).length ? row.location_names.join("、") : "-"]),
      ui.el("td", {}, [ui.fmtNum(row.bag_pct, 1)]),
      ui.el("td", {}, [String(row.sighting_count)]),
      ui.el("td", {}, [String(row.requested_count)]),
      ui.el("td", {}, [row.price_min !== null ? "$" + ui.fmtMoney(row.price_min) : "-"]),
      ui.el("td", {}, [row.price_avg !== null ? "$" + ui.fmtMoney(Math.round(row.price_avg)) : "-"]),
      ui.el("td", {}, [row.price_max !== null ? "$" + ui.fmtMoney(row.price_max) : "-"]),
      ui.el("td", {}, [cpCellContent(row)]),
    ]);
  }

  function itemStatRowEditable(row) {
    const nameInput = ui.el("input", { type: "text", value: row.name });
    const locationSelect = locationMultiSelectFor(row.location_ids);
    const bagInput = ui.el("input", { type: "number", step: "0.1", min: "0", max: "100", value: row.bag_pct });
    const typeSelect = ui.el("select", {}, itemTypeOptions("secondary"));

    async function saveField(fields, revert) {
      try {
        const updated = await App.api.updateItem(row.item_id, fields);
        await state.refreshItems(); // 保持全域 state.items 同步（場次頁展品下拉、地圖都靠它）
        applyItemUpdate(row, updated);
      } catch (e) {
        if (e.status === 409) {
          ui.toast(`名稱「${fields.name}」已經被使用`, "error");
        } else {
          ui.toast("更新失敗：" + e.message, "error");
        }
        revert && revert();
      }
    }

    nameInput.addEventListener("change", () => {
      const v = nameInput.value.trim();
      if (!v || v === row.name) { nameInput.value = row.name; return; }
      saveField({ name: v }, () => { nameInput.value = row.name; });
    });
    // checkbox 的 change 事件會冒泡到外層 wrapper，這裡監聽整個清單容器
    // 即可，不需要逐一綁在每個 checkbox 上。
    locationSelect.addEventListener("change", () => {
      // M-3：所屬點位是編輯模式裡唯一沒有 revert 的欄位——name/bag_pct/type
      // 失敗都會還原輸入，這裡失敗前卻讓下拉停在使用者選的新值，跟後端實際
      // 儲存的資料不一致。補上跟其他欄位一致的 revert。
      // 增補（共用輪換池）：改成可複選，一次送整批 location_ids。
      const prevIds = (row.location_ids || []).slice();
      const ids = readLocationMultiSelect(locationSelect);
      saveField({ location_ids: ids }, () => {
        Array.from(locationSelect.querySelectorAll("input[type=checkbox]")).forEach((cb) => {
          cb.checked = prevIds.includes(parseInt(cb.dataset.locId, 10));
        });
      });
    });
    bagInput.addEventListener("change", () => {
      const v = parseFloat(bagInput.value);
      if (Number.isNaN(v)) { bagInput.value = row.bag_pct; return; }
      saveField({ bag_pct: v }, () => { bagInput.value = row.bag_pct; });
    });
    typeSelect.addEventListener("change", () => {
      const label = typeSelect.value === "primary" ? "主要目標" : "次要目標";
      if (!ui.confirmDialog(`確定把「${row.name}」改成${label}？`)) {
        typeSelect.value = "secondary";
        return;
      }
      saveField({ type: typeSelect.value }, () => { typeSelect.value = "secondary"; });
    });

    const deleteBtn = ui.el("button", {
      class: "btn-icon", title: "刪除展品",
      onclick: async () => {
        const msg = row.sighting_count > 0
          ? `「${row.name}」已有 ${row.sighting_count} 筆紀錄，刪除後這些紀錄會轉為「未比對」（保留原始文字，不會消失）。確定刪除這個展品？`
          : `確定刪除展品「${row.name}」？`;
        if (!ui.confirmDialog(msg)) return;
        deleteBtn.disabled = true; // M-4：統計頁刪除鈕同樣加 in-flight 鎖，避免連點觸發第二次刪除
        try {
          await App.api.deleteItem(row.item_id);
          await state.refreshItems();
          removeItemRow(row.item_id);
          ui.toast("已刪除展品：" + row.name, "success");
        } catch (e) {
          ui.toast("刪除失敗：" + e.message, "error");
          deleteBtn.disabled = false;
        }
      },
    }, ["🗑"]);

    return ui.el("tr", { "data-item-id": String(row.item_id) }, [
      ui.el("td", {}, [nameInput]),
      ui.el("td", {}, [locationSelect]),
      ui.el("td", {}, [bagInput]),
      ui.el("td", {}, [String(row.sighting_count)]),
      ui.el("td", {}, [String(row.requested_count)]),
      ui.el("td", {}, [row.price_min !== null ? "$" + ui.fmtMoney(row.price_min) : "-"]),
      ui.el("td", {}, [row.price_avg !== null ? "$" + ui.fmtMoney(Math.round(row.price_avg)) : "-"]),
      ui.el("td", {}, [row.price_max !== null ? "$" + ui.fmtMoney(row.price_max) : "-"]),
      ui.el("td", {}, [cpCellContent(row)]),
      ui.el("td", {}, [typeSelect, deleteBtn]),
    ]);
  }

  // 增補 #4：編輯成功後只換掉這一列（統計數字欄——出現次數/價格 min·avg·max/
  // CP——維持原值，不重抓 stats_items），不整頁重繪。
  function applyItemUpdate(row, updated) {
    if (updated.type === "primary") {
      // 改成主要目標：不再屬於「展品總表（次要）」，就地移除這一列。
      removeItemRow(row.item_id);
      ui.toast(`「${updated.name}」已改為主要目標，從展品總表移除`, "success");
      return;
    }
    Object.assign(row, {
      name: updated.name,
      location_ids: updated.location_ids || [],
      location_names: (updated.location_ids || []).map((id) => (state.locationById(id) || {}).name).filter(Boolean),
      bag_pct: updated.bag_pct,
    });
    // bag_pct 可能剛被改掉——CP 系列（min/avg/max）是「價格 ÷ bag_pct」，跟
    // 這次編輯直接相關，必須用新的 bag_pct 重算；出現次數/價格 min·avg·max
    // 本身維持原值不重抓（跟 stats_items() 後端算法保持一致：bag_pct 無效
    // 時一律 None）。
    const bagPct = row.bag_pct;
    row.cp_value = (row.price_avg !== null && bagPct) ? row.price_avg / bagPct : null;
    row.cp_min = (row.price_min !== null && bagPct) ? row.price_min / bagPct : null;
    row.cp_max = (row.price_max !== null && bagPct) ? row.price_max / bagPct : null;
    const ref = itemRowRefs[row.item_id];
    if (ref) {
      const newTr = itemStatRow(row);
      ref.tr.replaceWith(newTr);
    }
    ui.toast("已更新：" + updated.name, "success");
  }

  function removeItemRow(itemId) {
    const ref = itemRowRefs[itemId];
    if (ref) { ref.tr.remove(); delete itemRowRefs[itemId]; }
    cachedItemStats = cachedItemStats.filter((r) => r.item_id !== itemId);
  }

  function addItemStatForm() {
    const nameInput = ui.el("input", { type: "text", placeholder: "展品名稱" });
    const locationSelect = locationMultiSelectFor([]);
    const bagInput = ui.el("input", { type: "number", step: "0.1", min: "0", max: "100", placeholder: "占比%", value: "0" });
    const typeSelect = ui.el("select", {}, itemTypeOptions("secondary"));
    const addBtn = ui.el("button", {
      class: "btn btn-primary",
      onclick: async () => {
        const name = nameInput.value.trim();
        if (!name) { ui.toast("請輸入展品名稱", "error"); return; }
        try {
          const locationIds = readLocationMultiSelect(locationSelect);
          const created = await App.api.createItem({
            name,
            location_ids: locationIds,
            bag_pct: parseFloat(bagInput.value) || 0,
            type: typeSelect.value,
          });
          await state.refreshItems();
          if (created.type === "secondary" && itemsTbodyEl) {
            const newRow = {
              item_id: created.id,
              name: created.name,
              location_ids: created.location_ids || [],
              location_names: (created.location_ids || []).map((id) => (state.locationById(id) || {}).name).filter(Boolean),
              bag_pct: created.bag_pct,
              sighting_count: 0,
              requested_count: 0,
              price_min: null,
              price_avg: null,
              price_max: null,
              cp_value: null,
              cp_min: null,
              cp_max: null,
            };
            cachedItemStats.push(newRow);
            itemsTbodyEl.appendChild(itemStatRow(newRow));
          }
          nameInput.value = "";
          bagInput.value = "0";
          ui.toast("已新增展品：" + created.name, "success");
        } catch (e) {
          if (e.status === 409) ui.toast(`名稱「${name}」已經被使用`, "error");
          else ui.toast("新增失敗：" + e.message, "error");
        }
      },
    }, ["新增展品"]);
    return ui.el("div", { class: "item-row" }, [nameInput, locationSelect, bagInput, typeSelect, addBtn]);
  }

  // =========================================================================
  // 點位輪換統計
  // =========================================================================

  function renderLocationCards(locStats) {
    const wrap = ui.el("div", { class: "loc-cards" });
    locStats.filter((l) => l.items.length).forEach((loc) => {
      wrap.appendChild(ui.el("div", { class: "loc-card" }, [
        ui.el("h4", {}, [`${loc.name}（${loc.floor}）`]),
        ui.el("ul", {}, loc.items.map((it) => ui.el("li", {}, [`${it.name}：${it.sighting_count} 次`]))),
      ]));
    });
    if (!wrap.childElementCount) wrap.appendChild(ui.el("div", { class: "text-dim" }, ["尚無資料"]));
    return wrap;
  }

  // =========================================================================
  // 場次歷史（增補 #2：刪場次就地移除該列；增補 #3：展開明細加背包建議 what-if）
  // =========================================================================

  function statsOf(detail) {
    const sightings = detail.sightings || [];
    return {
      count: sightings.length,
      total: sightings.reduce((sum, s) => sum + (s.price || 0), 0),
    };
  }

  function updateRunRowCells(runId, detail) {
    const ref = runRowRefs[runId];
    if (!ref || !detail) return;
    const { count, total } = statsOf(detail);
    ref.countCell.textContent = String(count);
    ref.totalCell.textContent = "$" + ui.fmtMoney(total);
    ref.primaryNameCell.textContent = detail.primary_name || "-";
    ref.primaryPriceCell.textContent = detail.primary_price
      ? "$" + ui.fmtMoney(detail.primary_price) + (detail.primary_bonus_4x ? " ×4" : "")
      : "-";
    ref.playersCell.textContent = String(detail.players || 1);
    ref.noteCell.textContent = detail.note || "-";
  }

  // L-7：目前展開明細的場次剛好是進行中的場次時，OCR/手動即時進帳要能
  // 反映到這個展開的表格，並同步外層件數/總價儲存格——否則使用者在統計頁
  // 展開進行中場次看明細時，畫面會停在展開當下的舊快照。
  function handleLiveSightingForExpandedRun(sighting) {
    if (expandedRunId === null || !expandedRunDetail) return;
    if (!state.activeRun || state.activeRun.id !== expandedRunId) return;
    if (sighting.run_id !== expandedRunId) return;
    // state.js 的 ws:sighting handler 保證先 emit "activeRun" 才 emit
    // "sightingLive"，此時 state.activeRun.sightings 已經是最新的，直接拿來
    // 當這個展開明細的資料來源即可。
    expandedRunDetail.sightings = state.activeRun.sightings;
    const detailTr = document.querySelector(`tr.run-detail-row[data-run-id="${expandedRunId}"]`);
    if (!detailTr) return;
    const tableWrap = detailTr.querySelector(".table-wrap");
    if (tableWrap) {
      App.runs.reconcileSightingsTable(tableWrap, expandedRunDetail.sightings, makeRunDetailSightingOpts({ id: expandedRunId }));
    }
    updateRunRowCells(expandedRunId, expandedRunDetail);
  }

  // 這個場次的明細表格用的 opts：更新/刪除都只動這一列，並同步（a）本地
  // expandedRunDetail 快取＋外層 run 列的件數/總價儲存格，（b）如果這個場次
  // 剛好也是目前進行中的場次，順便呼叫 runs.js 那份 opts 讓場次頁 / 地圖
  // 也同步——避免同一筆資料在兩個分頁看到不一致的數字。
  function makeRunDetailSightingOpts(run) {
    const activeOpts = App.runs.makeSightingOpts();
    return {
      // 增補（共用輪換池與位置推定）：對調夥伴要在「這個展開明細場次目前
      // 的所有 sighting」裡找，不是進行中場次的 state.activeRun。
      getSightings: () => (expandedRunDetail && expandedRunDetail.id === run.id ? expandedRunDetail.sightings : []) || [],
      onRowDeleted: (deleted) => {
        if (expandedRunDetail && expandedRunDetail.id === run.id) {
          expandedRunDetail.sightings = (expandedRunDetail.sightings || []).filter((x) => x.uid !== deleted.uid);
        }
        updateRunRowCells(run.id, expandedRunDetail);
        if (expandedOptimizerRecalculate) expandedOptimizerRecalculate();
        if (state.activeRun && state.activeRun.id === run.id) activeOpts.onRowDeleted(deleted);
      },
      onRowUpdated: (updated) => {
        if (expandedRunDetail && expandedRunDetail.id === run.id) {
          const list = expandedRunDetail.sightings || [];
          const idx = list.findIndex((x) => x.uid === updated.uid);
          if (idx >= 0) list[idx] = updated;
        }
        updateRunRowCells(run.id, expandedRunDetail);
        if (expandedOptimizerRecalculate) expandedOptimizerRecalculate();
        if (state.activeRun && state.activeRun.id === run.id) activeOpts.onRowUpdated(updated);
      },
    };
  }

  function renderRunsTable(runs) {
    const table = ui.el("table", {}, [
      ui.el("thead", {}, [
        ui.el("tr", {}, ["日期", "主目標", "金額", "件數", "總價", "人數", "備註", ""].map((h) => ui.el("th", {}, [h]))),
      ]),
    ]);
    const tbody = ui.el("tbody", {});
    runRowRefs = {};
    runs.forEach((run) => tbody.appendChild(runRow(run)));
    table.appendChild(tbody);
    return ui.el("div", { class: "table-wrap card" }, [table]);
  }

  function runRow(run) {
    const countCell = ui.el("td", {}, [String(run.sighting_count)]);
    const totalCell = ui.el("td", {}, ["$" + ui.fmtMoney(run.total_value)]);
    const primaryNameCell = ui.el("td", {}, [run.primary_name || "-"]);
    const primaryPriceCell = ui.el("td", {}, [
      run.primary_price ? "$" + ui.fmtMoney(run.primary_price) + (run.primary_bonus_4x ? " ×4" : "") : "-",
    ]);
    const playersCell = ui.el("td", {}, [String(run.players)]);
    const noteCell = ui.el("td", {}, [run.note || "-"]);
    const tr = ui.el("tr", { class: "run-row", "data-run-id": String(run.id) }, [
      ui.el("td", {}, [ui.fmtTime(run.started_at)]),
      primaryNameCell,
      primaryPriceCell,
      countCell,
      totalCell,
      playersCell,
      noteCell,
      ui.el("td", {}, [
        (() => {
          const delBtn = ui.el("button", {
            class: "btn-icon", title: "刪除場次",
            onclick: async (ev) => {
              ev.stopPropagation();
              if (!ui.confirmDialog("確定刪除此場次與其所有紀錄？此動作無法復原。")) return;
              delBtn.disabled = true; // M-4：統計頁刪除鈕同樣加 in-flight 鎖
              try {
                const wasActive = !!(state.activeRun && state.activeRun.id === run.id);
                await App.api.deleteRun(run.id);
                ui.toast("已刪除場次", "success");
                // 增補 #2：就地移除這一列（含展開的明細），不整頁重繪 / 不重抓其他資料。
                removeRunRow(run.id);
                // M-7：從統計頁刪掉的剛好是目前進行中的場次——state.activeRun
                // 原本不會被清掉，場次頁會留著一個對應到已刪除場次的畫面
                // （之後任何操作都會 404）。刪除成功後偵測到這個狀況就重新
                // 整個拉一次 active run（這時後端已經沒有進行中的場次，
                // 會拿回 null，場次頁自然顯示「開新場次」畫面）。
                if (wasActive) await state.refreshActiveRun();
              } catch (e) {
                ui.toast("刪除失敗：" + e.message, "error");
                delBtn.disabled = false;
              }
            },
          }, ["🗑"]);
          return delBtn;
        })(),
      ]),
    ]);
    tr.addEventListener("click", () => toggleExpand(run));
    runRowRefs[run.id] = {
      tr, countCell, totalCell, primaryNameCell, primaryPriceCell, playersCell, noteCell,
    };
    return tr;
  }

  function removeRunRow(runId) {
    const ref = runRowRefs[runId];
    if (ref) { ref.tr.remove(); delete runRowRefs[runId]; }
    const detailTr = document.querySelector(`tr.run-detail-row[data-run-id="${runId}"]`);
    if (detailTr) detailTr.remove();
    if (expandedRunId === runId) {
      expandedRunId = null;
      expandedRunDetail = null;
      expandedOptimizerRecalculate = null;
    }
  }

  async function toggleExpand(run) {
    const ref = runRowRefs[run.id];
    if (!ref) return;

    if (expandedRunId === run.id) {
      const detailTr = document.querySelector(`tr.run-detail-row[data-run-id="${run.id}"]`);
      if (detailTr) detailTr.remove();
      expandedRunId = null;
      expandedRunDetail = null;
      expandedOptimizerRecalculate = null;
      return;
    }

    if (expandedRunId !== null) {
      const prevTr = document.querySelector(`tr.run-detail-row[data-run-id="${expandedRunId}"]`);
      if (prevTr) prevTr.remove();
      expandedRunId = null;
      expandedRunDetail = null;
      expandedOptimizerRecalculate = null;
    }

    let detail;
    try {
      detail = await App.api.getRun(run.id);
    } catch (e) {
      ui.toast("載入明細失敗：" + e.message, "error");
      return;
    }
    expandedRunId = run.id;
    expandedRunDetail = detail;
    ref.tr.after(buildRunDetailRow(run, detail));
  }

  function buildRunDetailRow(run, detail) {
    const table = App.runs.buildSightingsTable(detail.sightings, makeRunDetailSightingOpts(run));
    const optimizerWidget = App.runs.renderOptimizerWidget(run.id, detail.players || run.players || 1);
    expandedOptimizerRecalculate = optimizerWidget.recalculate;
    const fieldsCard = App.runs.renderRunFieldsCard(detail, {
      onUpdated: (updated) => {
        expandedRunDetail = updated;
        updateRunRowCells(run.id, updated);
        if (optimizerWidget.setPlayers) optimizerWidget.setPlayers(updated.players);
        if (expandedOptimizerRecalculate) expandedOptimizerRecalculate();
        if (state.activeRun && state.activeRun.id === run.id) {
          state.activeRun = updated;
          state.emit("activeRun", state.activeRun);
        }
      },
    });
    const body = ui.el("div", {}, [
      ui.el("h2", { class: "section-title" }, ["場次收益資料（可事後修正）"]),
      fieldsCard,
      ui.el("div", { class: "table-wrap" }, [table]),
      ui.el("h2", { class: "section-title" }, ["背包建議（可切換人數重新計算，不影響本場次記錄的人數）"]),
      optimizerWidget,
    ]);
    return ui.el("tr", { class: "run-detail-row", "data-run-id": String(run.id) }, [
      ui.el("td", { colspan: "8" }, [body]),
    ]);
  }

  global.App = global.App || {};
  App.stats = { init, activate };
})(window);
