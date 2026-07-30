// state.js — 全域快取狀態 + 簡易 pub/sub，供各分頁模組共用。
(function (global) {
  "use strict";

  const listeners = {};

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

  const state = {
    locations: [],
    items: [],
    activeRun: null,
    settings: null,
    currentFloor: "B1F",

    on,
    emit,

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
    itemById(id) {
      return state.items.find((it) => it.id === id) || null;
    },

    async refreshLocations() {
      state.locations = await App.api.listLocations();
      emit("locations", state.locations);
      return state.locations;
    },
    async refreshItems() {
      state.items = await App.api.listItems();
      emit("items", state.items);
      return state.items;
    },
    async refreshActiveRun() {
      const stub = await App.api.getActiveRun();
      state.activeRun = stub ? await App.api.getRun(stub.id) : null;
      emit("activeRun", state.activeRun);
      return state.activeRun;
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
      if (s.item_id === null || s.item_id === undefined) return;
      const item = state.itemById(s.item_id);
      if (!item) {
        s.item_id = null;
        s.item_name = null;
        s.item_bag_pct = null;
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
    if (changed) emit("activeRun", state.activeRun);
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
    Promise.all([state.refreshLocations(), state.refreshItems()]).catch((e) => {
      console.error("[state] catalog 事件重新整理失敗", e);
    });
  });

  global.App = global.App || {};
  global.App.state = state;
})(window);
