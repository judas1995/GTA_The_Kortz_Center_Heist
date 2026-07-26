// ui.js — 共用 UI 小工具：toast、debounce、格式化、簡單 DOM helper。
(function (global) {
  "use strict";

  function toast(message, kind) {
    const stack = document.getElementById("toast-stack");
    if (!stack) return;
    const el = document.createElement("div");
    el.className = "toast" + (kind ? " " + kind : "");
    el.textContent = message;
    stack.appendChild(el);
    setTimeout(() => {
      el.style.transition = "opacity .3s ease";
      el.style.opacity = "0";
      setTimeout(() => el.remove(), 300);
    }, 3200);
  }

  function debounce(fn, wait) {
    let t = null;
    return function (...args) {
      clearTimeout(t);
      t = setTimeout(() => fn.apply(this, args), wait);
    };
  }

  function fmtMoney(n) {
    if (n === null || n === undefined || n === "") return "-";
    const num = Number(n);
    if (Number.isNaN(num)) return "-";
    return num.toLocaleString("zh-Hant-TW");
  }

  function fmtNum(n, digits) {
    if (n === null || n === undefined) return "-";
    const num = Number(n);
    if (Number.isNaN(num)) return "-";
    return num.toFixed(digits === undefined ? 2 : digits);
  }

  // L-1：CP 值在偵察紀錄表（runs.js）跟展品總表（stats.js）本來各用一套
  // 格式（前者 toLocaleString 有千分位、後者 fmtNum 無千分位），統一成同一個
  // 共用格式化函式：四捨五入成整數 + 千分位。
  function fmtInt(n) {
    if (n === null || n === undefined) return "-";
    const num = Number(n);
    if (Number.isNaN(num)) return "-";
    return Math.round(num).toLocaleString("zh-Hant-TW");
  }

  function fmtTime(iso) {
    if (!iso) return "-";
    // "2026-07-25T12:34:56" -> "07-25 12:34:56"
    const m = String(iso).match(/(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})/);
    if (!m) return iso;
    return `${m[2]}-${m[3]} ${m[4]}:${m[5]}:${m[6]}`;
  }

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    attrs = attrs || {};
    Object.keys(attrs).forEach((k) => {
      if (k === "class") node.className = attrs[k];
      else if (k === "html") node.innerHTML = attrs[k];
      else if (k === "text") node.textContent = attrs[k];
      else if (k.startsWith("on") && typeof attrs[k] === "function") node.addEventListener(k.slice(2), attrs[k]);
      else if (attrs[k] !== undefined && attrs[k] !== null) node.setAttribute(k, attrs[k]);
    });
    (children || []).forEach((c) => {
      if (c === null || c === undefined) return;
      node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    });
    return node;
  }

  function confirmDialog(message) {
    return window.confirm(message);
  }

  // 增補（截圖佐證）：張數/位元組數轉成人類可讀的 KB/MB，供設定頁顯示
  // 截圖佔用空間。
  function fmtBytes(n) {
    if (n === null || n === undefined) return "-";
    const num = Number(n);
    if (Number.isNaN(num)) return "-";
    if (num < 1024) return num + " B";
    if (num < 1024 * 1024) return (num / 1024).toFixed(1) + " KB";
    return (num / (1024 * 1024)).toFixed(1) + " MB";
  }

  // 增補（截圖佐證）：偵察紀錄表格「佐證」欄共用——滑鼠移到相機圖示上時
  // 顯示浮動預覽圖，滑開就收掉。用 fixed 定位掛在 document.body，不受
  // 表格 overflow-x:auto 裁切影響。圖片載入失敗（例如截圖檔案事後被
  // 清理掉了）就整個收掉浮動框，不留一個破圖 icon。
  //
  // MEDIUM-5（孤兒浮動框）：預覽節點記在 module 層「單一 slot」，不是
  // per-trigger 的 closure 變數——原本每個 trigger 各自的 remove() 只掛
  // mouseleave/blur，但 blur 對從未 focus 過的按鈕（滑鼠 hover 不會觸發
  // focus）永遠不會觸發；一旦 trigger 被 reconcile 就地替換整列（OCR 對
  // 同一列去重更新是日常情境），舊按鈕從文件中消失，殘留的預覽框就永遠
  // 關不掉、且 CSS pointer-events:none 讓它連點都點不掉。改成：
  //   1. 全域只會存在一個活著的預覽框（每次 show 都先清掉前一個）；
  //   2. 顯示期間定時檢查 triggerEl.isConnected，一旦這個按鈕被移出文件
  //      （reconcile 換掉整列）就自動收掉，不必等 mouseleave/blur。
  let _activeShotPreview = null;
  let _activeShotPreviewTrigger = null;
  let _activeShotPreviewWatchdog = null;

  function _removeActiveShotPreview() {
    if (_activeShotPreviewWatchdog) {
      clearInterval(_activeShotPreviewWatchdog);
      _activeShotPreviewWatchdog = null;
    }
    if (_activeShotPreview) {
      _activeShotPreview.remove();
      _activeShotPreview = null;
    }
    _activeShotPreviewTrigger = null;
    // 保底：萬一有任何不是透過這個函式建立的殘留節點（理論上不會發生），
    // 用 class 選擇器再掃一次確保乾淨，連續 hover 多列也不會累積孤兒。
    document.querySelectorAll(".shot-hover-preview").forEach((node) => node.remove());
  }

  function attachShotHoverPreview(triggerEl, src) {
    function show() {
      _removeActiveShotPreview();
      const preview = document.createElement("div");
      preview.className = "shot-hover-preview";
      const img = document.createElement("img");
      img.alt = "截圖預覽";
      img.addEventListener("error", () => {
        if (_activeShotPreview === preview) _removeActiveShotPreview();
      });
      preview.appendChild(img);
      document.body.appendChild(preview);
      _activeShotPreview = preview;
      _activeShotPreviewTrigger = triggerEl;
      img.src = src; // 掛進 DOM、bind 好 error handler 之後才設 src 觸發載入

      const rect = triggerEl.getBoundingClientRect();

      // 先用 CSS 的 max-width 當估計值粗略定位（圖片還沒載入，量不到實際尺寸）。
      const place = (pw, ph) => {
        let left = rect.right + 8;
        if (left + pw > window.innerWidth) left = rect.left - pw - 8; // 放不下就翻到左邊
        left = Math.max(4, Math.min(left, window.innerWidth - pw - 4)); // 兩側都夾住
        preview.style.left = left + "px";
        const maxTop = window.innerHeight - ph - 4;
        preview.style.top = Math.max(4, ph ? Math.min(rect.top - 10, maxTop) : rect.top - 10) + "px";
      };
      place(560, 0); // 560 = CSS max-width；高度未知，先只定位橫向與頂端

      // 圖片載入後才知道實際尺寸，四邊重新夾一次：佐證圖是整條擷取寬度
      // （約 614px，顯示上限 560px），比原本的小圖大得多，右緣與下緣都很容易
      // 溢出視窗——尤其是表格靠右/靠下的列。
      img.addEventListener("load", () => {
        if (_activeShotPreview !== preview) return; // 已經被收掉/換掉
        place(preview.offsetWidth, preview.offsetHeight);
      });

      // MEDIUM-5：reconcile 就地替換整列時，觸發元素會被移出文件但不會
      // 觸發 mouseleave/blur——定時檢查是否還在文件中，不在了就自動收掉。
      _activeShotPreviewWatchdog = setInterval(() => {
        if (!triggerEl.isConnected) _removeActiveShotPreview();
      }, 300);
    }
    function hide() {
      if (_activeShotPreviewTrigger === triggerEl) _removeActiveShotPreview();
    }
    triggerEl.addEventListener("mouseenter", show);
    triggerEl.addEventListener("mouseleave", hide);
    triggerEl.addEventListener("blur", hide);
  }

  // 增補（截圖佐證）：點擊小相機圖示放大檢視。簡潔的全螢幕 overlay，
  // 點背景或按 Esc 或按右上角 ✕ 都可以關閉；圖片載入失敗時顯示文字說明
  // 而不是破圖。
  //
  // L-5（焦點管理）：加上 role="dialog"/aria-modal、開啟時把焦點移進
  // modal（預設放到關閉鈕）、Tab/Shift+Tab 在 modal 內的可聚焦元素之間
  // 循環（不讓 Tab 跑出去操作背景內容）、關閉時把焦點還原到開啟前使用者
  // 原本聚焦的元素（通常是觸發放大的那個相機圖示按鈕）。
  function openImageModal(src) {
    const previouslyFocused = document.activeElement;
    const overlay = el("div", { class: "img-modal-overlay" });
    const img = el("img", { class: "img-modal-img", src, alt: "截圖" });
    const errBox = el("div", { class: "text-dim", style: "padding:20px;" }, ["截圖載入失敗（檔案可能已被清理）"]);
    errBox.style.display = "none";
    img.addEventListener("error", () => {
      img.style.display = "none";
      errBox.style.display = "block";
    });
    const closeBtn = el("button", { class: "btn-icon img-modal-close", title: "關閉" }, ["✕"]);
    const box = el("div", {
      class: "img-modal-box",
      role: "dialog",
      "aria-modal": "true",
      "aria-label": "截圖放大檢視",
    }, [closeBtn, img, errBox]);
    overlay.appendChild(box);

    function close() {
      overlay.remove();
      document.removeEventListener("keydown", onKey);
      if (previouslyFocused && typeof previouslyFocused.focus === "function") {
        previouslyFocused.focus();
      }
    }
    function focusableElements() {
      return Array.from(box.querySelectorAll('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'))
        .filter((node) => !node.disabled && node.style.display !== "none");
    }
    function onKey(ev) {
      if (ev.key === "Escape") { close(); return; }
      if (ev.key !== "Tab") return;
      const focusables = focusableElements();
      if (!focusables.length) { ev.preventDefault(); return; }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (ev.shiftKey && document.activeElement === first) {
        ev.preventDefault();
        last.focus();
      } else if (!ev.shiftKey && document.activeElement === last) {
        ev.preventDefault();
        first.focus();
      }
    }
    overlay.addEventListener("click", (ev) => { if (ev.target === overlay) close(); });
    closeBtn.addEventListener("click", close);
    document.addEventListener("keydown", onKey);
    document.body.appendChild(overlay);
    closeBtn.focus();
  }

  global.App = global.App || {};
  global.App.ui = {
    toast, debounce, fmtMoney, fmtNum, fmtInt, fmtTime, fmtBytes, el, confirmDialog,
    attachShotHoverPreview, openImageModal,
  };
})(window);
