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
  let catalogRevision = 0;
  let locationRevision = 0;
  let activateGeneration = 0;
  let cachedLocationStats = [];
  let locationSectionEl = null;
  const locationEditorRefs = {};

  let expandedRunId = null;
  let expandedRunDetail = null;
  let expandedPlanComparisonWidget = null;
  let expandRequest = null;
  let expandRequestToken = 0;
  let runRowRefs = {}; // run_id -> { tr, countCell, totalCell }
  // 統計歷史的明細表與進行中場次各有獨立排序記憶；activate()/收合/換場
  // 都不重設，讓使用者回來後仍看到同一個排序選擇。
  const historySightingSort = { key: null, direction: 0 };

  function scheduleExpandedPlanRecalculate() {
    if (expandedPlanComparisonWidget) expandedPlanComparisonWidget.recalculate();
  }

  function destroyExpandedPlanComparisonWidget() {
    if (expandedPlanComparisonWidget) expandedPlanComparisonWidget.destroy();
    expandedPlanComparisonWidget = null;
  }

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
    state.on("items", handleItemsCatalog);
    state.on("locations", handleLocationsCatalog);
    state.on("itemPending", handleItemPending);
    state.on("locationPending", handleLocationPending);
  }

  async function activate() {
    const generation = ++activateGeneration;
    const revisionAtStart = catalogRevision;
    const locationRevisionAtStart = locationRevision;
    const container = document.getElementById("stats-content");
    // 任何先前展開的 detail GET 都不能在新一輪 activate 後插回舊 DOM。
    // 先使它失效並清空 row refs，後續回應還會再檢查 generation + node identity。
    invalidateExpandRequest();
    destroyExpandedPlanComparisonWidget();
    expandedRunId = null;
    expandedRunDetail = null;
    runRowRefs = {};
    container.innerHTML = "載入中…";
    try {
      const [itemStats, locStats, runs] = await Promise.all([
        App.api.statsItems(),
        App.api.statsLocations(),
        App.api.listRuns(),
      ]);
      if (generation !== activateGeneration) return;
      cachedItemStats = (itemStats || []).map(normalizeItemStatsRow);
      cachedLocationStats = normalizeLocationStats(locStats);
      itemsEditMode = false;
      container.innerHTML = "";
      container.appendChild(ui.el("h2", { class: "section-title" }, ["展品總表 / CP 值排名"]));
      itemsSectionEl = renderItemsSection();
      container.appendChild(itemsSectionEl);
      container.appendChild(ui.el("h2", { class: "section-title" }, ["點位輪換統計"]));
      locationSectionEl = renderLocationCards(cachedLocationStats);
      container.appendChild(locationSectionEl);
      container.appendChild(ui.el("h2", { class: "section-title" }, ["場次歷史"]));
      container.appendChild(renderRunsTable(runs));
      // 載入 API 的等待期間可能已收到較新的 item master event。API 快照仍
      // 提供統計數字，但 master 欄位／新增刪除必須再以最新 state.items 校正。
      if (catalogRevision !== revisionAtStart) reconcileItemsCatalog(state.items);
      if (locationRevision !== locationRevisionAtStart) handleLocationsCatalog(state.locations);
    } catch (e) {
      if (generation !== activateGeneration) return;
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
    { key: "location_eligibility_text", label: "點位資格" },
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

  function itemRequirementInputs(initial) {
    const twoPlayers = ui.el("input", { type: "checkbox", "aria-label": "雙人才能搶" });
    const cutter = ui.el("input", { type: "checkbox", "aria-label": "需要切割器" });
    twoPlayers.checked = !!(initial && initial.requires_two_players);
    cutter.checked = !!(initial && initial.requires_cutter);
    const twoPlayersLabel = ui.el("label", { class: "item-requirement" }, [twoPlayers, "雙人才能搶"]);
    const cutterLabel = ui.el("label", { class: "item-requirement" }, [cutter, "需要切割器"]);
    return {
      twoPlayers,
      cutter,
      twoPlayersLabel,
      cutterLabel,
      el: ui.el("div", { class: "item-requirements item-requirements-compact", role: "group", "aria-label": "展品資格" }, [
        twoPlayersLabel,
        cutterLabel,
      ]),
    };
  }

  function locationNamesFor(locationIds) {
    return (locationIds || []).map((id) => (state.locationById(id) || {}).name).filter(Boolean);
  }

  function locationEligibilityFor(locationIds) {
    return (locationIds || []).map((id) => state.locationById(id)).filter(Boolean).map((location) => ({
      location_id: location.id,
      name: location.name,
      requires_two_players: !!location.requires_two_players,
      requires_cutter: !!location.requires_cutter,
    }));
  }

  function locationEligibilityText(entries) {
    const values = entries || [];
    if (!values.length) return "未分配（沿用舊版展品規則）";
    return values.map((entry) => {
      const rules = [];
      if (entry.requires_two_players) rules.push("雙人");
      if (entry.requires_cutter) rules.push("切割器");
      return `${entry.name}：${rules.length ? rules.join("＋") : "無限制"}`;
    }).join("、");
  }

  function normalizeItemStatsRow(row) {
    const normalized = { ...(row || {}) };
    normalized.location_ids = Array.isArray(normalized.location_ids) ? normalized.location_ids : [];
    normalized.location_eligibility = Array.isArray(normalized.location_eligibility)
      ? normalized.location_eligibility : locationEligibilityFor(normalized.location_ids);
    if (!Array.isArray(normalized.location_names)) {
      normalized.location_names = normalized.location_eligibility.map((entry) => entry.name).filter(Boolean);
    }
    normalized.location_eligibility_text = normalized.location_eligibility_text
      || locationEligibilityText(normalized.location_eligibility);
    return normalized;
  }

  function normalizeLocationStats(rows) {
    return (rows || []).map((row) => ({
      ...(row || {}),
      location_id: row.location_id,
      items: Array.isArray(row.items) ? row.items : [],
      requires_two_players: !!row.requires_two_players,
      requires_cutter: !!row.requires_cutter,
    }));
  }

  function recalculateCp(row) {
    const bagPct = row.bag_pct;
    row.cp_value = (row.price_avg !== null && bagPct) ? row.price_avg / bagPct : null;
    row.cp_min = (row.price_min !== null && bagPct) ? row.price_min / bagPct : null;
    row.cp_max = (row.price_max !== null && bagPct) ? row.price_max / bagPct : null;
  }

  function applyItemMasterToRow(row, item) {
    Object.assign(row, {
      name: item.name,
      location_ids: item.location_ids || [],
      location_names: locationNamesFor(item.location_ids),
      location_eligibility: locationEligibilityFor(item.location_ids),
      bag_pct: item.bag_pct,
      type: item.type,
    });
    row.location_eligibility_text = locationEligibilityText(row.location_eligibility);
    recalculateCp(row);
  }

  function zeroStatsRow(item) {
    const row = {
      item_id: item.id,
      sighting_count: 0,
      requested_count: 0,
      price_min: null,
      price_avg: null,
      price_max: null,
      cp_value: null,
      cp_min: null,
      cp_max: null,
    };
    applyItemMasterToRow(row, item);
    return row;
  }

  function handleItemsCatalog(items) {
    catalogRevision += 1;
    reconcileItemsCatalog(items);
    // 歷史場次的明細是展開時抓到的快照；排序／顯示用的資格旗標卻是
    // item master 即時事實。runs.js 會以不變的 view 套入最新旗標，這裡只
    // 需重跑同一張表的 reconcile，就能保留 row/focus 並依現有排序重排。
    reconcileExpandedSightingTable();
    scheduleExpandedPlanRecalculate();
    refreshLocationItemPools();
  }

  function handleLocationsCatalog(locations) {
    locationRevision += 1;
    // Item rows show a per-location summary.  Location CRUD changes that
    // summary even though the item master itself did not change.
    cachedItemStats.forEach((row) => {
      const item = state.itemById(row.item_id);
      if (!item) return;
      applyItemMasterToRow(row, item);
      const ref = itemRowRefs[row.item_id];
      if (ref && ref.controller) ref.controller.sync(row);
    });
    restoreReadOnlyItemSort();
    const previous = new Map(cachedLocationStats.map((row) => [row.location_id, row]));
    cachedLocationStats = normalizeLocationStats(locations || []).map((location) => {
      const prior = previous.get(location.id) || {};
      return {
        ...prior,
        location_id: location.id,
        name: location.name,
        floor: location.floor,
        requires_two_players: !!location.requires_two_players,
        requires_cutter: !!location.requires_cutter,
        items: Array.isArray(prior.items) ? prior.items : [],
      };
    });
    refreshLocationItemPools();
    if (locationSectionEl && locationSectionEl.parentNode) {
      const fresh = renderLocationCards(cachedLocationStats);
      locationSectionEl.replaceWith(fresh);
      locationSectionEl = fresh;
    }
    Object.keys(locationEditorRefs).forEach((locationId) => {
      const controller = locationEditorRefs[locationId];
      const location = state.locationById(Number(locationId));
      if (controller && location) controller.sync(location);
    });
    reconcileExpandedSightingTable();
    scheduleExpandedPlanRecalculate();
  }

  function refreshLocationItemPools() {
    if (!cachedLocationStats.length) return;
    const oldCounts = new Map();
    cachedLocationStats.forEach((location) => {
      (location.items || []).forEach((item) => oldCounts.set(`${location.location_id}:${item.item_id}`, item.sighting_count));
    });
    cachedLocationStats.forEach((location) => {
      location.items = state.itemsByLocation ? state.itemsByLocation(location.location_id).map((item) => ({
        item_id: item.id,
        name: item.name,
        sighting_count: oldCounts.get(`${location.location_id}:${item.id}`) || 0,
      })) : (location.items || []);
    });
  }

  function restoreReadOnlyItemSort() {
    if (itemsEditMode || !itemsTbodyEl) return;
    // appendChild(existingNode) 只搬動節點，不重建；依目前表頭 sort 規則恢復
    // 正確次序，同時保留 row identity（以及任何仍在列內的焦點）。
    sortedItemStats().forEach((row) => {
      const ref = itemRowRefs[row.item_id];
      if (ref) itemsTbodyEl.appendChild(ref.tr);
    });
  }

  function reconcileItemsCatalog(items) {
    if (!itemsTbodyEl) return;
    const byId = new Map((items || []).map((item) => [item.id, item]));
    cachedItemStats.slice().forEach((row) => {
      const item = byId.get(row.item_id);
      if (!item || item.type !== "secondary") {
        removeItemRow(row.item_id);
        return;
      }
      applyItemMasterToRow(row, item);
      const ref = itemRowRefs[row.item_id];
      if (ref && ref.controller) ref.controller.sync(row);
    });

    const knownIds = new Set(cachedItemStats.map((row) => row.item_id));
    (items || []).forEach((item) => {
      if (item.type !== "secondary" || knownIds.has(item.id)) return;
      const row = zeroStatsRow(item);
      cachedItemStats.push(row);
      knownIds.add(item.id);
      itemsTbodyEl.appendChild(itemStatRow(row));
    });
    restoreReadOnlyItemSort();
  }

  function handleItemPending({ itemId, pending }) {
    const ref = itemRowRefs[itemId];
    if (ref && ref.controller && ref.controller.setPending) {
      ref.controller.setPending(pending);
    }
    if (pending) return;
    const item = state.itemById(itemId);
    const row = cachedItemStats.find((candidate) => candidate.item_id === itemId);
    if (!item || !row || item.type !== "secondary") return;
    applyItemMasterToRow(row, item);
    const currentRef = itemRowRefs[itemId];
    if (currentRef && currentRef.controller) currentRef.controller.sync(row);
    // pending 期間 catalog reconcile 刻意保留舊旗標，因此那次排序也是依舊值；
    // 解鎖套入 PUT server truth 後必須再恢復目前 read-only 的旗標排序。
    restoreReadOnlyItemSort();
  }

  function handleLocationPending({ locationId, pending }) {
    const controller = locationEditorRefs[locationId];
    if (!controller) return;
    controller.setPending(pending);
    if (!pending) {
      const location = state.locationById(locationId);
      if (location) controller.sync(location);
    }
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
    const controller = tr._itemController || null;
    if (controller && controller.setPending) controller.setPending(state.itemIsPending(row.item_id));
    itemRowRefs[row.item_id] = { tr, row, controller };
    return tr;
  }

  function itemStatRowReadOnly(row) {
    const nameCell = ui.el("td", {}, [row.name]);
    const locationCell = ui.el("td", {}, [(row.location_names || []).length ? row.location_names.join("、") : "-"]);
    const bagCell = ui.el("td", {}, [ui.fmtNum(row.bag_pct, 1)]);
    const eligibilityCell = ui.el("td", {}, [row.location_eligibility_text]);
    const cpCell = ui.el("td", {}, [cpCellContent(row)]);
    const tr = ui.el("tr", { "data-item-id": String(row.item_id) }, [
      nameCell,
      locationCell,
      bagCell,
      eligibilityCell,
      ui.el("td", {}, [String(row.sighting_count)]),
      ui.el("td", {}, [String(row.requested_count)]),
      ui.el("td", {}, [row.price_min !== null ? "$" + ui.fmtMoney(row.price_min) : "-"]),
      ui.el("td", {}, [row.price_avg !== null ? "$" + ui.fmtMoney(Math.round(row.price_avg)) : "-"]),
      ui.el("td", {}, [row.price_max !== null ? "$" + ui.fmtMoney(row.price_max) : "-"]),
      cpCell,
    ]);
    tr._itemController = {
      sync(source) {
        nameCell.textContent = source.name;
        locationCell.textContent = (source.location_names || []).length ? source.location_names.join("、") : "-";
        bagCell.textContent = ui.fmtNum(source.bag_pct, 1);
        eligibilityCell.textContent = source.location_eligibility_text;
        cpCell.innerHTML = "";
        cpCell.appendChild(cpCellContent(source));
      },
    };
    return tr;
  }

  function itemStatRowEditable(row) {
    const nameInput = ui.el("input", { type: "text", value: row.name });
    const locationSelect = locationMultiSelectFor(row.location_ids);
    const bagInput = ui.el("input", { type: "number", step: "0.1", min: "0", max: "100", value: row.bag_pct });
    const typeSelect = ui.el("select", {}, itemTypeOptions("secondary"));

    async function saveField(fields, revert) {
      try {
        const updated = await App.api.updateItem(row.item_id, fields);
        // 直接採用這次 PUT 的 server truth；不要再補一個 GET，避免 catalog
        // burst 的舊回應覆蓋剛完成的修改。
        applyItemUpdate(row, state.upsertItem(updated));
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
          state.removeItem(row.item_id);
          removeItemRow(row.item_id);
          ui.toast("已刪除展品：" + row.name, "success");
        } catch (e) {
          ui.toast("刪除失敗：" + e.message, "error");
          deleteBtn.disabled = false;
        }
      },
    }, ["🗑"]);

    const eligibilityCell = ui.el("td", {}, [row.location_eligibility_text]);
    const cpCell = ui.el("td", {}, [cpCellContent(row)]);
    const tr = ui.el("tr", { "data-item-id": String(row.item_id) }, [
      ui.el("td", {}, [nameInput]),
      ui.el("td", {}, [locationSelect]),
      ui.el("td", {}, [bagInput]),
      eligibilityCell,
      ui.el("td", {}, [String(row.sighting_count)]),
      ui.el("td", {}, [String(row.requested_count)]),
      ui.el("td", {}, [row.price_min !== null ? "$" + ui.fmtMoney(row.price_min) : "-"]),
      ui.el("td", {}, [row.price_avg !== null ? "$" + ui.fmtMoney(Math.round(row.price_avg)) : "-"]),
      ui.el("td", {}, [row.price_max !== null ? "$" + ui.fmtMoney(row.price_max) : "-"]),
      cpCell,
      ui.el("td", {}, [typeSelect, deleteBtn]),
    ]);
    tr._itemController = {
      sync(source) {
        if (document.activeElement !== nameInput) nameInput.value = source.name;
        if (document.activeElement !== bagInput) bagInput.value = source.bag_pct;
        const locationInputs = Array.from(locationSelect.querySelectorAll("input[type=checkbox]"));
        if (!locationInputs.includes(document.activeElement)) {
          locationInputs.forEach((cb) => {
            cb.checked = (source.location_ids || []).includes(parseInt(cb.dataset.locId, 10));
          });
        }
        eligibilityCell.textContent = source.location_eligibility_text;
        cpCell.innerHTML = "";
        cpCell.appendChild(cpCellContent(source));
      },
    };
    return tr;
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
    applyItemMasterToRow(row, updated);
    // bag_pct 可能剛被改掉——CP 系列（min/avg/max）是「價格 ÷ bag_pct」，跟
    // 這次編輯直接相關，必須用新的 bag_pct 重算；出現次數/價格 min·avg·max
    // 本身維持原值不重抓（跟 stats_items() 後端算法保持一致：bag_pct 無效
    // 時一律 None）。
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
    let submitting = false;
    const addBtn = ui.el("button", {
      class: "btn btn-primary",
      onclick: async () => {
        if (submitting) return;
        const name = nameInput.value.trim();
        if (!name) { ui.toast("請輸入展品名稱", "error"); return; }
        const locationInputs = Array.from(locationSelect.querySelectorAll("input[type=checkbox]"));
        const draft = {
          name,
          location_ids: readLocationMultiSelect(locationSelect),
          bag_pct: parseFloat(bagInput.value) || 0,
          type: typeSelect.value,
        };
        submitting = true;
        [nameInput, bagInput, typeSelect, addBtn]
          .concat(locationInputs).forEach((control) => { control.disabled = true; });
        try {
          const created = await App.api.createItem(draft);
          state.upsertItem(created);
          nameInput.value = "";
          bagInput.value = "0";
          locationInputs.forEach((cb) => { cb.checked = false; });
          typeSelect.value = "secondary";
          ui.toast("已新增展品：" + created.name, "success");
        } catch (e) {
          if (e.status === 409) ui.toast(`名稱「${name}」已經被使用`, "error");
          else ui.toast("新增失敗：" + e.message, "error");
        } finally {
          submitting = false;
          [nameInput, bagInput, typeSelect, addBtn]
            .concat(locationInputs).forEach((control) => { control.disabled = false; });
        }
      },
    }, ["新增展品"]);
    return ui.el("div", { class: "item-row" }, [nameInput, locationSelect, bagInput, typeSelect, addBtn]);
  }

  // =========================================================================
  // 點位輪換統計
  // =========================================================================

  function locationEligibilityEditor(loc) {
    const twoPlayers = ui.el("input", { type: "checkbox", "aria-label": `${loc.name} 雙人才能搶` });
    const cutter = ui.el("input", { type: "checkbox", "aria-label": `${loc.name} 需要切割器` });
    twoPlayers.checked = !!loc.requires_two_players;
    cutter.checked = !!loc.requires_cutter;
    let saving = false;
    const isPending = () => typeof state.locationIsPending === "function"
      && state.locationIsPending(loc.location_id);
    function sync(source) {
      if (!source || saving || isPending()) return;
      twoPlayers.checked = !!source.requires_two_players;
      cutter.checked = !!source.requires_cutter;
    }
    function setPending(pending) {
      twoPlayers.disabled = !!pending;
      cutter.disabled = !!pending;
    }
    async function save() {
      if (saving || isPending()) {
        if (!saving) sync(state.locationById(loc.location_id) || loc);
        return;
      }
      const current = state.locationById(loc.location_id) || loc;
      const previous = {
        requires_two_players: !!current.requires_two_players,
        requires_cutter: !!current.requires_cutter,
      };
      const fields = {
        requires_two_players: !!twoPlayers.checked,
        requires_cutter: !!cutter.checked,
      };
      if (fields.requires_two_players === previous.requires_two_players
        && fields.requires_cutter === previous.requires_cutter) return;
      saving = true;
      if (typeof state.setLocationPending === "function") state.setLocationPending(loc.location_id, true);
      setPending(true);
      try {
        // Persist first.  Refreshing the active run is a separate, best-effort
        // operation: a transient GET failure must not report a successful PUT
        // as failed or restore the user's draft over server truth.
        let updated;
        try {
          updated = await App.api.updateLocation(loc.location_id, fields);
          Object.assign(loc, updated);
          state.upsertLocation(updated);
        } catch (e) {
          twoPlayers.checked = previous.requires_two_players;
          cutter.checked = previous.requires_cutter;
          ui.toast("更新點位資格失敗：" + e.message, "error");
          return;
        }
        try {
          await state.refreshActiveRun();
        } catch (e) {
          console.warn("[stats] active run refresh after location update failed", e);
          ui.toast("點位已更新，但進行中場次同步失敗：" + e.message, "warning");
        }
      } catch (e) {
        twoPlayers.checked = previous.requires_two_players;
        cutter.checked = previous.requires_cutter;
        ui.toast("更新點位資格失敗：" + e.message, "error");
      } finally {
        saving = false;
        if (typeof state.setLocationPending === "function") state.setLocationPending(loc.location_id, false);
        setPending(false);
        sync(state.locationById(loc.location_id) || loc);
      }
    }
    twoPlayers.addEventListener("change", save);
    cutter.addEventListener("change", save);
    const controller = { sync, setPending };
    locationEditorRefs[loc.location_id] = controller;
    setPending(isPending());
    return ui.el("div", { class: "item-requirements item-requirements-compact", role: "group", "aria-label": `${loc.name} 點位資格` }, [
      ui.el("label", { class: "item-requirement" }, [twoPlayers, "雙人才能搶"]),
      ui.el("label", { class: "item-requirement" }, [cutter, "需要切割器"]),
    ]);
  }

  function renderLocationCards(locStats) {
    const wrap = ui.el("div", { class: "loc-cards" });
    Object.keys(locationEditorRefs).forEach((key) => { delete locationEditorRefs[key]; });
    (locStats || []).forEach((loc) => {
      wrap.appendChild(ui.el("div", { class: "loc-card" }, [
        ui.el("h4", {}, [`${loc.name}（${loc.floor}）`]),
        locationEligibilityEditor(loc),
        ui.el("ul", {}, (loc.items || []).length
          ? loc.items.map((it) => ui.el("li", {}, [`${it.name}：${it.sighting_count} 次`]))
          : [ui.el("li", { class: "text-dim" }, ["尚無展品紀錄"])]),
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
    reconcileExpandedSightingTable();
    updateRunRowCells(expandedRunId, expandedRunDetail);
    scheduleExpandedPlanRecalculate();
  }

  function reconcileExpandedSightingTable() {
    if (expandedRunId === null || !expandedRunDetail || !App.runs) return;
    const detailTr = document.querySelector(`tr.run-detail-row[data-run-id="${expandedRunId}"]`);
    if (!detailTr) return;
    const tableWrap = detailTr.querySelector(".run-detail-sightings-table");
    if (!tableWrap) return;
    App.runs.reconcileSightingsTable(
      tableWrap,
      expandedRunDetail.sightings || [],
      makeRunDetailSightingOpts({ id: expandedRunId }),
    );
  }

  // 這個場次的明細表格用的 opts：更新/刪除都只動這一列，並同步（a）本地
  // expandedRunDetail 快取＋外層 run 列的件數/總價儲存格，（b）如果這個場次
  // 剛好也是目前進行中的場次，順便呼叫 runs.js 那份 opts 讓場次頁 / 地圖
  // 也同步——避免同一筆資料在兩個分頁看到不一致的數字。
  function makeRunDetailSightingOpts(run) {
    const activeOpts = App.runs.makeSightingOpts();
    return {
      sortState: historySightingSort,
      // 增補（共用輪換池與位置推定）：對調夥伴要在「這個展開明細場次目前
      // 的所有 sighting」裡找，不是進行中場次的 state.activeRun。
      getSightings: () => (expandedRunDetail && expandedRunDetail.id === run.id ? expandedRunDetail.sightings : []) || [],
      onRowDeleted: (deleted) => {
        if (expandedRunDetail && expandedRunDetail.id === run.id) {
          expandedRunDetail.sightings = (expandedRunDetail.sightings || []).filter((x) => x.uid !== deleted.uid);
        }
        updateRunRowCells(run.id, expandedRunDetail);
        scheduleExpandedPlanRecalculate();
        reconcileExpandedSightingTable();
        if (state.activeRun && state.activeRun.id === run.id) activeOpts.onRowDeleted(deleted);
      },
      onRowUpdated: (updated) => {
        if (expandedRunDetail && expandedRunDetail.id === run.id) {
          const list = expandedRunDetail.sightings || [];
          const idx = list.findIndex((x) => x.uid === updated.uid);
          if (idx >= 0) list[idx] = updated;
        }
        updateRunRowCells(run.id, expandedRunDetail);
        scheduleExpandedPlanRecalculate();
        reconcileExpandedSightingTable();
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
    if (expandRequest && expandRequest.runId === runId) invalidateExpandRequest();
    const ref = runRowRefs[runId];
    if (ref) { ref.tr.remove(); delete runRowRefs[runId]; }
    const detailTr = document.querySelector(`tr.run-detail-row[data-run-id="${runId}"]`);
    if (detailTr) detailTr.remove();
    if (expandedRunId === runId) {
      destroyExpandedPlanComparisonWidget();
      expandedRunId = null;
      expandedRunDetail = null;
    }
  }

  function invalidateExpandRequest() {
    expandRequestToken += 1;
    expandRequest = null;
  }

  function isCurrentExpandRequest(request) {
    return expandRequest === request
      && request.token === expandRequestToken
      && request.generation === activateGeneration;
  }

  function isCurrentExpandRow(request) {
    const ref = runRowRefs[request.runId];
    if (!ref || ref.tr !== request.row) return false;
    // isConnected 在瀏覽器必定存在；保留 undefined fallback 讓簡單測試 DOM
    // 也能驗證「目前 runRowRefs 的同一個節點」這個更重要的條件。
    return request.row.isConnected === undefined || request.row.isConnected;
  }

  function closeExpandedRun() {
    if (expandedRunId !== null) {
      const detailTr = document.querySelector(`tr.run-detail-row[data-run-id="${expandedRunId}"]`);
      if (detailTr) detailTr.remove();
    }
    destroyExpandedPlanComparisonWidget();
    expandedRunId = null;
    expandedRunDetail = null;
  }

  async function toggleExpand(run) {
    const ref = runRowRefs[run.id];
    if (!ref) return;

    // 同一列在 detail GET 飛行期間被快速連點時，第二次不會再送 request；
    // 也不把它解讀成取消，第一個請求成功後仍會正常展開。
    if (expandRequest
      && expandRequest.runId === run.id
      && expandRequest.generation === activateGeneration
      && expandRequest.row === ref.tr) {
      return expandRequest.promise;
    }
    // 切到另一列時，舊的 deferred 回應只能自行結束，不可插入 detail row。
    if (expandRequest) invalidateExpandRequest();

    if (expandedRunId === run.id) {
      closeExpandedRun();
      return;
    }

    if (expandedRunId !== null) closeExpandedRun();

    const request = {
      runId: run.id,
      row: ref.tr,
      generation: activateGeneration,
      token: ++expandRequestToken,
      promise: null,
    };
    const load = (async () => {
      let detail;
      try {
        detail = await App.api.getRun(run.id);
      } catch (e) {
        if (isCurrentExpandRequest(request)) ui.toast("載入明細失敗：" + e.message, "error");
        return;
      }
      // await 期間可能已 activate、刪除場次、改點另一列或重建歷史表格。
      // 所有情況都只丟棄舊回應，不能讓它在 detached row 後面生成幽靈明細。
      if (!isCurrentExpandRequest(request) || !isCurrentExpandRow(request)) return;
      expandedRunId = run.id;
      expandedRunDetail = detail;
      ref.tr.after(buildRunDetailRow(run, detail));
    })();
    request.promise = load;
    expandRequest = request;
    try {
      await load;
    } finally {
      if (expandRequest === request) expandRequest = null;
    }
  }

  function buildRunDetailRow(run, detail) {
    const table = App.runs.buildSightingsTable(detail.sightings, makeRunDetailSightingOpts(run));
    const planComparisonWidget = App.runs.renderPlanComparisonWidget(run.id);
    expandedPlanComparisonWidget = planComparisonWidget;
    const fieldsCard = App.runs.renderRunFieldsCard(detail, {
      onUpdated: (updated) => {
        expandedRunDetail = updated;
        updateRunRowCells(run.id, updated);
        scheduleExpandedPlanRecalculate();
        if (state.activeRun && state.activeRun.id === run.id) {
          if (typeof state.setActiveRun === "function") state.setActiveRun(updated);
          else {
            state.activeRun = updated;
            state.emit("activeRun", state.activeRun);
          }
        }
      },
    });
    const body = ui.el("div", {}, [
      ui.el("h2", { class: "section-title" }, ["場次收益資料（可事後修正）"]),
      fieldsCard,
      ui.el("div", { class: "table-wrap run-detail-sightings-table" }, [table]),
      ui.el("h2", { class: "section-title" }, ["1–4 人方案比較與背包拿法"]),
      planComparisonWidget,
    ]);
    return ui.el("tr", { class: "run-detail-row", "data-run-id": String(run.id) }, [
      ui.el("td", { colspan: "8" }, [body]),
    ]);
  }

  global.App = global.App || {};
  App.stats = { init, activate };
})(window);
