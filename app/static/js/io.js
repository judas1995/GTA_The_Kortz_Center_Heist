// io.js — 匯出/匯入分頁：匯出場次+紀錄為 JSON 檔下載；匯入 JSON 檔並顯示合併結果。
(function (global) {
  "use strict";

  const { ui } = App;

  function init() {}

  function activate() {
    const container = document.getElementById("io-content");
    container.innerHTML = "";
    container.appendChild(render());
  }

  function todayStr() {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}`;
  }

  function render() {
    const resultBox = ui.el("div", { class: "import-result" });

    const fileInput = ui.el("input", { type: "file", accept: "application/json,.json" });

    const wrap = ui.el("div", { class: "io-row" }, [
      ui.el("div", { class: "card io-card" }, [
        ui.el("h2", { class: "section-title", style: "margin-top:0;" }, ["匯出"]),
        ui.el("div", { class: "text-dim", style: "margin-bottom:10px;" }, ["匯出所有場次與偵察紀錄為 JSON 檔（不含點位/展品基礎設定）"]),
        ui.el("button", {
          class: "btn btn-primary",
          onclick: async () => {
            try {
              const data = await App.api.exportData();
              const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
              const url = URL.createObjectURL(blob);
              const a = document.createElement("a");
              a.href = url;
              a.download = `heist_export_${todayStr()}.json`;
              document.body.appendChild(a);
              a.click();
              a.remove();
              URL.revokeObjectURL(url);
              ui.toast("已匯出", "success");
            } catch (e) {
              ui.toast("匯出失敗：" + e.message, "error");
            }
          },
        }, ["匯出 JSON"]),
      ]),
      ui.el("div", { class: "card io-card" }, [
        ui.el("h2", { class: "section-title", style: "margin-top:0;" }, ["匯入"]),
        ui.el("div", { class: "text-dim", style: "margin-bottom:10px;" }, ["選擇他人匯出的 JSON 檔，以 UID 去重合併進本機資料"]),
        fileInput,
        ui.el("div", { style: "margin-top:10px;" }, [
          ui.el("button", {
            class: "btn btn-primary",
            onclick: async () => {
              const file = fileInput.files && fileInput.files[0];
              if (!file) { ui.toast("請先選擇檔案", "error"); return; }
              try {
                const text = await file.text();
                const payload = JSON.parse(text);
                const result = await App.api.importData(payload);
                resultBox.textContent =
                  `新增場次：${result.runs_created}　沿用既有場次：${result.runs_matched}\n` +
                  `新增紀錄：${result.sightings_created}　略過重複紀錄：${result.sightings_skipped}`;
                ui.toast("匯入完成", "success");
              } catch (e) {
                resultBox.textContent = "";
                ui.toast("匯入失敗：" + e.message, "error");
              }
            },
          }, ["匯入"]),
        ]),
        resultBox,
      ]),
    ]);
    return wrap;
  }

  global.App = global.App || {};
  App.io = { init, activate };
})(window);
