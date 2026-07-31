// api.js — 所有與後端 REST API 溝通的 fetch 包裝。
// 統一錯誤處理：非 2xx 一律 throw ApiError(status, message)。
(function (global) {
  "use strict";

  class ApiError extends Error {
    constructor(status, message) {
      super(message);
      this.status = status;
    }
  }

  // FastAPI 的錯誤 detail 可能是字串，也可能是 422 驗證錯誤的物件陣列
  // （[{loc, msg, type}, ...]）— 統一轉成人類可讀的文字。
  function detailToText(detail) {
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      const parts = detail.map((d) => {
        if (d && typeof d === "object" && d.msg) {
          const field = Array.isArray(d.loc) ? d.loc[d.loc.length - 1] : "";
          return field ? field + "：" + d.msg : d.msg;
        }
        return typeof d === "string" ? d : JSON.stringify(d);
      });
      return parts.join("；");
    }
    if (detail && typeof detail === "object") return JSON.stringify(detail);
    return String(detail);
  }

  async function request(method, url, body) {
    const opts = { method, headers: {} };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    let res;
    try {
      res = await fetch(url, opts);
    } catch (e) {
      throw new ApiError(0, "無法連線到後端（" + url + "）");
    }
    if (res.status === 204) return null;
    let data = null;
    const text = await res.text();
    if (text) {
      try { data = JSON.parse(text); } catch (e) { data = text; }
    }
    if (!res.ok) {
      const msg = (data && data.detail) ? detailToText(data.detail) : (res.status + " " + res.statusText);
      throw new ApiError(res.status, msg);
    }
    return data;
  }

  const api = {
    ApiError,

    // locations
    listLocations: () => request("GET", "/api/locations"),
    createLocation: (body) => request("POST", "/api/locations", body),
    updateLocation: (id, body) => request("PUT", `/api/locations/${id}`, body),
    deleteLocation: (id) => request("DELETE", `/api/locations/${id}`),

    // items
    listItems: () => request("GET", "/api/items"),
    createItem: (body) => request("POST", "/api/items", body),
    updateItem: (id, body) => request("PUT", `/api/items/${id}`, body),
    deleteItem: (id) => request("DELETE", `/api/items/${id}`),

    // runs
    listRuns: () => request("GET", "/api/runs"),
    getActiveRun: () => request("GET", "/api/runs/active"),
    getRun: (id) => request("GET", `/api/runs/${id}`),
    createRun: (body) => request("POST", "/api/runs", body),
    endRun: (id) => request("POST", `/api/runs/${id}/end`),
    updateRun: (id, body) => request("PUT", `/api/runs/${id}`, body),
    deleteRun: (id) => request("DELETE", `/api/runs/${id}`),

    // sightings
    createSighting: (body) => request("POST", "/api/sightings", body),
    updateSighting: (uid, body) => request("PUT", `/api/sightings/${uid}`, body),
    deleteSighting: (uid) => request("DELETE", `/api/sightings/${uid}`),
    // REVIEW-4 H3 (b)：對調兩筆位置改成單一原子端點——同一個交易內完成，
    // 不會再有「兩次獨立 PUT 中途失敗留下壞狀態」的風險（見 runs.js
    // swapPresumedLocations 的說明）。
    swapSightingLocation: (uid, partnerUid) => request("POST", `/api/sightings/${uid}/swap-location`, { partner_uid: partnerUid }),
    // 增補（截圖佐證）：<img>/預覽直接同源 GET 這個 URL 即可，不需要額外
    // 包一層 fetch + blob（跟 calibrationScreenshot 不同——那裡是因為要在
    // 送出前先動態決定 monitor_index query，這裡 uid 是路徑本身就夠了）。
    sightingShotUrl: (uid) => `/api/sightings/${encodeURIComponent(uid)}/shot`,

    // shots（截圖佐證：空間統計 + 手動清理）
    shotsStats: () => request("GET", "/api/shots/stats"),
    cleanupShots: (days) => request("POST", `/api/shots/cleanup?days=${encodeURIComponent(days)}`),

    // stats
    statsItems: () => request("GET", "/api/stats/items"),
    statsLocations: () => request("GET", "/api/stats/locations"),

    // optimizer（增補 #3：players 可覆蓋計算用人數，what-if，不寫回 run）
    optimize: (runId, players) => {
      const qs = players !== undefined && players !== null ? `?players=${encodeURIComponent(players)}` : "";
      return request("GET", `/api/optimizer/${runId}${qs}`);
    },
    plans: (runId) => request("GET", `/api/plans/${runId}`),

    // export / import
    exportData: () => request("GET", "/api/export"),
    importData: (payload) => request("POST", "/api/import", payload),

    // settings
    getSettings: () => request("GET", "/api/settings"),
    putSettings: (body) => request("PUT", "/api/settings", body),

    // preset（H5）
    reapplyPreset: () => request("POST", "/api/preset/reapply"),

    // monitors（M7）
    listMonitors: () => request("GET", "/api/monitors"),

    // HIGH-3：目前選用的 OCR 引擎是否可用的即時訊號，供設定頁顯示。
    getOcrStatus: () => request("GET", "/api/ocr/status"),
    getOcrControl: () => request("GET", "/api/ocr/control"),
    pauseOcr: () => request("POST", "/api/ocr/pause"),
    resumeOcr: () => request("POST", "/api/ocr/resume"),

    // calibration
    // L11：後端回傳原始 PNG bytes（不再是 base64 JSON），這裡包裝成一個
    // blob URL 給 <img src>/框選 overlay 直接使用；呼叫端負責在用完後
    // URL.revokeObjectURL() 釋放。
    calibrationScreenshot: async (monitorIndex) => {
      const qs = monitorIndex !== undefined ? `?monitor_index=${encodeURIComponent(monitorIndex)}` : "";
      const url = `/api/calibration/screenshot${qs}`;
      let res;
      try {
        res = await fetch(url);
      } catch (e) {
        throw new ApiError(0, "無法連線到後端（" + url + "）");
      }
      if (!res.ok) {
        let msg = res.status + " " + res.statusText;
        try {
          const data = await res.json();
          if (data && data.detail) msg = detailToText(data.detail);
        } catch (e) { /* 不是 JSON 錯誤內容，用預設訊息 */ }
        throw new ApiError(res.status, msg);
      }
      const blob = await res.blob();
      return URL.createObjectURL(blob);
    },

    // H4：OCR 測試預覽。params 可帶 {monitorIndex, x, y, w, h}，不帶的欄位
    // 後端會退回目前已儲存的 settings（不需要先存檔才能預覽）。
    calibrationTest: (params) => {
      params = params || {};
      const qparts = [];
      if (params.monitorIndex !== undefined) qparts.push(`monitor_index=${encodeURIComponent(params.monitorIndex)}`);
      ["x", "y", "w", "h"].forEach((k) => {
        if (params[k] !== undefined) qparts.push(`${k}=${encodeURIComponent(params[k])}`);
      });
      const qs = qparts.length ? `?${qparts.join("&")}` : "";
      return request("POST", `/api/calibration/test${qs}`);
    },
  };

  global.App = global.App || {};
  global.App.api = api;
})(window);
