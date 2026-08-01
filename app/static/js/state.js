// state.js — 全域快取狀態 + 簡易 pub/sub，供各分頁模組共用。
(function (global) {
  "use strict";

  const listeners = {};
  // 同一時間可能有多個 catalog refresh 在飛（初始載入、WS catalog、手動
  // CRUD 後的同步）。保留最新一次請求，且本地剛確認的 item 不可被較早的
  // GET 回應蓋回去。
  let itemsRefreshPromise = null;
  let itemsRefreshDirty = false;
  let itemsEpoch = 0;
  const pendingItemEdits = new Map();
  const pendingCatalogDirtyIds = new Set();
  // 點位資格同樣會被地圖與統計頁同時編輯。採用與 item catalog 相同的
  // single-flight + epoch 規則，避免較早的 locations GET 蓋掉剛存好的門鎖
  // ／切割器設定，並讓跨入口控制項可共用 pending lock。
  let locationsRefreshPromise = null;
  let locationsRefreshDirty = false;
  let locationsEpoch = 0;
  const pendingLocationEdits = new Map();
  const pendingLocationCatalogDirtyIds = new Set();
  let activeRunRefreshPromise = null;
  let activeRunRefreshDirty = false;
  let activeRunEpoch = 0;

  function publishActiveRun(nextRun) {
    activeRunEpoch += 1;
    state.activeRun = nextRun;
    emit("activeRun", state.activeRun);
    return state.activeRun;
  }

  function on(event, fn) {
    (listeners[event] = listeners[event] || []).push(fn);
    return () => {
      listeners[event] = (listeners[event] || []).filter((f) => f !== fn);
    };
  }

  function emit(event, payload) {
    (listeners[event] || []).forEach((fn) => {
      try { fn(payload); } catch (e) { console.error("[state] listener error", event, e); }
    });
  }

  function hasPendingItemEdit(itemId) {
    return (pendingItemEdits.get(itemId) || 0) > 0;
  }

  function hasPendingLocationEdit(locationId) {
    return (pendingLocationEdits.get(locationId) || 0) > 0;
  }

  function reconcileLocationsInPlace(nextLocations, respectPending) {
    const currentById = new Map(state.locations.map((location) => [location.id, location]));
    const nextIds = new Set();
    const reconciled = (nextLocations || []).map((incoming) => {
      nextIds.add(incoming.id);
      const current = currentById.get(incoming.id);
      if (respectPending && current && hasPendingLocationEdit(incoming.id)) {
        pendingLocationCatalogDirtyIds.add(incoming.id);
        return current;
      }
      if (!current) return incoming;
      Object.keys(current).forEach((key) => {
        if (!Object.prototype.hasOwnProperty.call(incoming, key)) delete current[key];
      });
      Object.assign(current, incoming);
      return current;
    });
    state.locations.forEach((current) => {
      if (!nextIds.has(current.id) && respectPending && hasPendingLocationEdit(current.id)) {
        pendingLocationCatalogDirtyIds.add(current.id);
        reconciled.push(current);
      }
    });
    state.locations.splice(0, state.locations.length, ...reconciled);
    return state.locations;
  }

  function reconcileItemsInPlace(nextItems, respectPending) {
    const currentById = new Map(state.items.map((item) => [item.id, item]));
    const nextIds = new Set();
    const reconciled = (nextItems || []).map((incoming) => {
      nextIds.add(incoming.id);
      const current = currentById.get(incoming.id);
      // 編輯旗標的 PUT 尚未完成時，catalog 可能拿到 PUT 前的舊快照；保留
      // 現有物件與值，等 PUT 成功的 server truth 再寫入。
      if (respectPending && current && hasPendingItemEdit(incoming.id)) {
        pendingCatalogDirtyIds.add(incoming.id);
        return current;
      }
      if (!current) return incoming;
      Object.keys(current).forEach((key) => {
        if (!Object.prototype.hasOwnProperty.call(incoming, key)) delete current[key];
      });
      Object.assign(current, incoming);
      return current;
    });

    // refresh 的結果裡找不到某筆 item 時視為刪除；但 pending item 先保留，
    // 避免舊 GET 在 PUT 尚未回來時把正在編輯的物件移除。
    state.items.forEach((current) => {
      if (!nextIds.has(current.id) && respectPending && hasPendingItemEdit(current.id)) {
        pendingCatalogDirtyIds.add(current.id);
        reconciled.push(current);
      }
    });
    state.items.splice(0, state.items.length, ...reconciled);
    return state.items;
  }

  const state = {
    locations: [],
    items: [],
    activeRun: null,
    settings: null,
    currentFloor: "B1F",

    on,
    emit,

    // All callers that replace the active-run snapshot go through this small
    // generation counter.  A refresh already in flight can then detect that
    // a WS/local update won the race and retry instead of restoring stale data.
    setActiveRun(nextRun) {
      return publishActiveRun(nextRun);
    },

    // 增補（共用輪換池）：一個展品可以同時屬於多個點位的輪換池
    // （item.location_ids 是陣列），取代原本「隸屬單一點位」的
    // item.location_id ===比較——共用池的展品會同時出現在每個成員點位的
    // 側欄清單裡，這是共用池的正確行為，不是重複。
    itemsByLocation(locationId) {
      return state.items.filter((it) => (it.location_ids || []).includes(locationId));
    },
    locationById(id) {
      return state.locations.find((l) => l.id === id) || null;
    },
    upsertLocation(incoming) {
      const current = state.locationById(incoming.id);
      const location = current ? Object.assign(current, incoming) : incoming;
      if (!current) state.locations.push(location);
      locationsEpoch += 1;
      emit("locations", state.locations);
      return location;
    },
    removeLocation(locationId) {
      const index = state.locations.findIndex((location) => location.id === locationId);
      if (index < 0) return null;
      const removed = state.locations.splice(index, 1)[0];
      locationsEpoch += 1;
      emit("locations", state.locations);
      return removed;
    },
    itemById(id) {
      return state.items.find((it) => it.id === id) || null;
    },

    // 供 UI 在已確認的 POST/PUT 回應到達時使用。相同 id 一律 Object.assign
    // 到既有物件，讓地圖裡同一展品的多列與其他持有 item 參照的 UI 不會斷線。
    upsertItem(incoming) {
      const current = state.itemById(incoming.id);
      const item = current ? Object.assign(current, incoming) : incoming;
      if (!current) state.items.push(item);
      itemsEpoch += 1;
      emit("items", state.items);
      return item;
    },
    removeItem(itemId) {
      const index = state.items.findIndex((item) => item.id === itemId);
      if (index < 0) return null;
      const removed = state.items.splice(index, 1)[0];
      itemsEpoch += 1;
      emit("items", state.items);
      return removed;
    },
    itemIsPending(itemId) {
      return hasPendingItemEdit(itemId);
    },
    // 小型 UI lock：只影響 catalog reconcile，不改 API payload。
    setItemPending(itemId, pending) {
      const count = pendingItemEdits.get(itemId) || 0;
      const wasPending = count > 0;
      if (pending) pendingItemEdits.set(itemId, count + 1);
      else if (count <= 1) pendingItemEdits.delete(itemId);
      else pendingItemEdits.set(itemId, count - 1);
      const isPending = hasPendingItemEdit(itemId);
      if (wasPending !== isPending) emit("itemPending", { itemId, pending: isPending });
      if (wasPending && !isPending && pendingCatalogDirtyIds.delete(itemId)) {
        state.refreshItems().catch((e) => {
          console.error("[state] pending 展品解鎖後重新整理失敗", e);
        });
      }
    },

    locationIsPending(locationId) {
      return hasPendingLocationEdit(locationId);
    },
    setLocationPending(locationId, pending) {
      const count = pendingLocationEdits.get(locationId) || 0;
      const wasPending = count > 0;
      if (pending) pendingLocationEdits.set(locationId, count + 1);
      else if (count <= 1) pendingLocationEdits.delete(locationId);
      else pendingLocationEdits.set(locationId, count - 1);
      const isPending = hasPendingLocationEdit(locationId);
      if (wasPending !== isPending) emit("locationPending", { locationId, pending: isPending });
      if (wasPending && !isPending && pendingLocationCatalogDirtyIds.delete(locationId)) {
        state.refreshLocations().catch((e) => {
          console.error("[state] pending 點位解鎖後重新整理失敗", e);
        });
      }
    },

    async refreshLocations() {
      if (locationsRefreshPromise) {
        locationsRefreshDirty = true;
        return locationsRefreshPromise;
      }
      let resolveOwner;
      let rejectOwner;
      const owner = new Promise((resolve, reject) => {
        resolveOwner = resolve;
        rejectOwner = reject;
      });
      locationsRefreshPromise = owner;
      (async () => {
        try {
          do {
            locationsRefreshDirty = false;
            const epochAtStart = locationsEpoch;
            const incoming = await App.api.listLocations();
            if (epochAtStart !== locationsEpoch) {
              locationsRefreshDirty = true;
              continue;
            }
            reconcileLocationsInPlace(incoming, true);
            locationsEpoch += 1;
            emit("locations", state.locations);
          } while (locationsRefreshDirty);
          if (locationsRefreshPromise === owner) locationsRefreshPromise = null;
          resolveOwner(state.locations);
        } catch (e) {
          if (locationsRefreshPromise === owner) locationsRefreshPromise = null;
          rejectOwner(e);
        }
      })();
      return owner;
    },
    async refreshItems() {
      // catalog burst 共用一條 single-flight；新要求只把 dirty 打開，現有工作
      // 完成後再補抓一次。若 GET 飛行期間有 POST/PUT upsert（epoch 改變），
      // 該回應可能同時含其他 item 的新資料，不能單純丟棄後永遠不補抓，因此
      // 也在同一個迴圈立即 rerun。全程最多一個 listItems request 在飛。
      if (itemsRefreshPromise) {
        itemsRefreshDirty = true;
        return itemsRefreshPromise;
      }
      let resolveOwner;
      let rejectOwner;
      const owner = new Promise((resolve, reject) => {
        resolveOwner = resolve;
        rejectOwner = reject;
      });
      itemsRefreshPromise = owner;
      (async () => {
        try {
          do {
            itemsRefreshDirty = false;
            const epochAtStart = itemsEpoch;
            const incoming = await App.api.listItems();
            if (epochAtStart !== itemsEpoch) {
              itemsRefreshDirty = true;
              continue;
            }
            reconcileItemsInPlace(incoming, true);
            itemsEpoch += 1;
            emit("items", state.items);
          } while (itemsRefreshDirty);
          // 必須在 owner promise settle 前清除。items listener 排入的 microtask
          // 可能剛好在本輪最後一次 emit 後解鎖 pending item；它應該能建立新
          // refresh，而不是黏到已完成迴圈、即將 fulfilled 的舊 promise 上。
          if (itemsRefreshPromise === owner) itemsRefreshPromise = null;
          resolveOwner(state.items);
        } catch (e) {
          if (itemsRefreshPromise === owner) itemsRefreshPromise = null;
          rejectOwner(e);
        }
      })();
      return owner;
    },
    async refreshActiveRun() {
      if (activeRunRefreshPromise) {
        activeRunRefreshDirty = true;
        return activeRunRefreshPromise;
      }
      let resolveOwner;
      let rejectOwner;
      const owner = new Promise((resolve, reject) => {
        resolveOwner = resolve;
        rejectOwner = reject;
      });
      activeRunRefreshPromise = owner;
      (async () => {
        try {
          let refreshed = state.activeRun;
          do {
            activeRunRefreshDirty = false;
            const epochAtStart = activeRunEpoch;
            const stub = await App.api.getActiveRun();
            const detail = stub ? await App.api.getRun(stub.id) : null;
            if (epochAtStart !== activeRunEpoch) {
              // A WS sighting or local PUT landed while the GET was in flight.
              // Fetch again so that the final snapshot is newer than both.
              activeRunRefreshDirty = true;
              continue;
            }
            refreshed = publishActiveRun(detail);
          } while (activeRunRefreshDirty);
          if (activeRunRefreshPromise === owner) activeRunRefreshPromise = null;
          resolveOwner(refreshed);
        } catch (e) {
          if (activeRunRefreshPromise === owner) activeRunRefreshPromise = null;
          rejectOwner(e);
        }
      })();
      return owner;
    },
    async refreshSettings() {
      state.settings = await App.api.getSettings();
      emit("settings", state.settings);
      return state.settings;
    },
  };

  // ---------------------------------------------------------------------
  // WebSocket 事件 -> 更新 state.activeRun（單一資料來源，map.js / runs.js
  // 只需監聽 "activeRun" / "sightingLive" 即可，不必各自處理 ws 訊息格式）
  // ---------------------------------------------------------------------

  on("ws:sighting", (data) => {
    if (!state.activeRun || data.run_id !== state.activeRun.id) return;
    activeRunEpoch += 1;
    const list = state.activeRun.sightings || (state.activeRun.sightings = []);
    const idx = list.findIndex((s) => s.uid === data.uid);
    if (idx >= 0) list[idx] = data; else list.push(data);
    state.activeRun.sighting_count = list.length;
    state.activeRun.total_value = list.reduce((sum, s) => sum + (s.price || 0), 0);
    emit("activeRun", state.activeRun);
    emit("sightingLive", data);
  });

  // M-5：展品清單變動（刪除／改名／改占比，見 map.js / stats.js）時，
  // state.activeRun.sightings 裡快照存的 item_name / item_bag_pct（在後端
  // sighting_to_view() 組裝當下寫死進去，不是活的 item 參照）要跟著同步——
  // 否則展品被刪除後，場次頁偵察紀錄表格仍然顯示已刪除展品的名稱/占比，
  // 而不是後端實際的「未比對」狀態（item_id=NULL，見
  // test_delete_item_with_existing_sightings_preserves_history）。
  //
  // 增補（共用輪換池）：位置（location_id/location_name/location_floor）
  // 現在是 sighting 自己的欄位，不再由 item 反推——展品被刪除後，這筆
  // sighting「曾經在這個位置看到過什麼」的事實不變，只是展品變成未比對，
  // 所以這裡不再清空位置欄位。candidate_location_ids（決定下拉選單能選
  // 哪些點位）則要跟著 item.location_ids 的最新值同步。
  on("items", () => {
    if (!state.activeRun || !state.activeRun.sightings) return;
    let changed = false;
    state.activeRun.sightings.forEach((s) => {
      if (s.item_id === null || s.item_id === undefined) {
        if (s.item_requires_two_players !== null || s.item_requires_cutter !== null) {
          s.item_requires_two_players = null;
          s.item_requires_cutter = null;
          changed = true;
        }
        return;
      }
      const item = state.itemById(s.item_id);
      if (!item) {
        s.item_id = null;
        s.item_name = null;
        s.item_bag_pct = null;
        s.item_requires_two_players = null;
        s.item_requires_cutter = null;
        s.candidate_location_ids = [];
        changed = true;
      } else if (
        item.name !== s.item_name
        || item.bag_pct !== s.item_bag_pct
        || JSON.stringify((item.location_ids || []).slice().sort()) !== JSON.stringify((s.candidate_location_ids || []).slice().sort())
      ) {
        s.item_name = item.name;
        s.item_bag_pct = item.bag_pct;
        s.candidate_location_ids = (item.location_ids || []).slice();
        changed = true;
      }
    });
    if (changed) {
      emit("activeRun", state.activeRun);
      // Effective eligibility is location-derived on the server.  Refresh the
      // run view after a pool/item deletion so active rows do not retain the
      // old item-level flags while another tab edits the catalogue.
      if (typeof state.refreshActiveRun === "function"
        && App.api && typeof App.api.getActiveRun === "function"
        && typeof App.api.getRun === "function") {
        state.refreshActiveRun().catch((e) => console.error("[state] active run refresh after item catalog change failed", e));
      }
    }
  });

  on("ws:primary", (data) => {
    if (!state.activeRun || data.run_id !== state.activeRun.id) return;
    // 主目標名稱變動會連帶改變「同名歷史平均」；重抓完整 detail，不能只
    // 在本地改 primary_name 而留下 price_comparison 與收益畫面過期。
    state.refreshActiveRun().catch((e) => {
      console.error("[state] 主目標更新後重新整理場次失敗", e);
    });
  });

  // REVIEW-4 L6：點位/展品 CRUD（新增/改名/改池/刪除）本來完全沒有 WS
  // 廣播——另一個開著的分頁 state.locations/state.items 停在舊快照，候選
  // 下拉 fallback 成看不懂的 `#id`、地圖標記留著已經刪除的點位。後端在
  // 相關 endpoint 廣播一個輕量的 {"type":"catalog"} 事件（見
  // app/api.py），這裡收到就整包重抓 locations + items，讓
  // map.js/runs.js/stats.js 監聽的 "locations"/"items" 事件自然把畫面
  // 同步過去（不需要整頁重整）。
  on("ws:catalog", () => {
    Promise.all([state.refreshLocations(), state.refreshItems(), state.refreshActiveRun()]).catch((e) => {
      console.error("[state] catalog 事件重新整理失敗", e);
    });
  });

  global.App = global.App || {};
  global.App.state = state;
})(window);
