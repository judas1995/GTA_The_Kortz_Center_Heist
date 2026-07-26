// main.js — 分頁切換 + 啟動時載入初始資料。
(function () {
  "use strict";

  const { state, ui } = App;

  const activators = {
    map: () => {},
    run: () => {},
    stats: () => App.stats.activate(),
    settings: () => App.settings.activate(),
    io: () => App.io.activate(),
  };

  function switchTab(tab) {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === "panel-" + tab));
    const fn = activators[tab];
    if (fn) fn();
  }

  function initTabs() {
    document.getElementById("tab-nav").addEventListener("click", (ev) => {
      const btn = ev.target.closest(".tab-btn");
      if (!btn) return;
      switchTab(btn.dataset.tab);
    });
  }

  async function boot() {
    initTabs();
    App.map.init();
    App.runs.init();
    App.stats.init();
    App.settings.init();
    App.io.init();

    try {
      await Promise.all([
        state.refreshLocations(),
        state.refreshItems(),
        state.refreshActiveRun(),
        state.refreshSettings(),
      ]);
    } catch (e) {
      ui.toast("初始資料載入失敗：" + e.message, "error");
    }
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
