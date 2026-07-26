// ws.js — 與後端 WebSocket /ws 連線，自動重連，廣播訊息轉發到 state event bus。
(function (global) {
  "use strict";

  let socket = null;
  let retryDelay = 1000;
  let manualClose = false;

  function setStatus(online) {
    const box = document.getElementById("conn-status");
    if (!box) return;
    box.classList.toggle("online", online);
    box.querySelector(".label").textContent = online ? "已連線" : "連線中…";
  }

  function connect() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${location.host}/ws`;
    try {
      socket = new WebSocket(url);
    } catch (e) {
      scheduleReconnect();
      return;
    }

    socket.addEventListener("open", () => {
      retryDelay = 1000;
      setStatus(true);
      // M2：斷線重連期間可能錯過了 broadcast（例如另一個視窗/朋友端動了
      // 點位設定，或本機 OCR watcher 在斷線這段時間記錄了新紀錄但沒有人
      // 收到），重新連上後主動重拉一次目前狀態，避免畫面停留在舊資料。
      if (global.App && App.state) {
        Promise.all([
          App.state.refreshLocations(),
          App.state.refreshItems(),
          App.state.refreshActiveRun(),
        ]).catch((e) => console.error("[ws] 重連後重新整理狀態失敗", e));
      }
    });

    socket.addEventListener("message", (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (!msg || !msg.type) return;
      App.state.emit("ws:" + msg.type, msg.data);
    });

    socket.addEventListener("close", () => {
      setStatus(false);
      if (!manualClose) scheduleReconnect();
    });

    socket.addEventListener("error", () => {
      try { socket.close(); } catch (e) { /* noop */ }
    });
  }

  function scheduleReconnect() {
    setTimeout(connect, retryDelay);
    retryDelay = Math.min(retryDelay * 1.6, 15000);
  }

  global.App = global.App || {};
  global.App.ws = { connect };

  connect();
})(window);
