// map.js — 地圖分頁：底圖切換、點位標記、編輯模式（新增/拖曳/側欄編輯）、
// 金庫/主目標池側欄。
(function (global) {
  "use strict";

  const { ui, state } = App;

  const MAP_IMAGES = { B1F: "/maps/B1F.png", "2F": "/maps/2F.jpg" };

  let editMode = false;
  let dragState = null; // {locId, moved, startX, startY}
  // 一個點位可能同時在地圖側欄與金庫側欄可見。以 id 登記資格控制項，讓
  // catalog 更新或另一個入口的儲存回應都能同步既有 DOM，而不打斷輸入焦點。
  const locationFlagEditors = new Map();

  function init() {
    document.querySelectorAll(".floor-btn").forEach((btn) => {
      btn.addEventListener("click", () => setFloor(btn.dataset.floor));
    });

    const editToggle = document.getElementById("map-edit-toggle");
    editToggle.addEventListener("change", () => {
      editMode = editToggle.checked;
      document.getElementById("map-stage").classList.toggle("edit-mode", editMode);
      document.getElementById("map-hint").textContent = editMode
        ? "編輯模式：點擊空白處新增點位，拖曳標記調整位置，點擊標記編輯／管理展品"
        : "";
      closePopover();
      renderMarkers();
    });

    document.getElementById("vault-panel-btn").addEventListener("click", openVaultSidebar);

    const stage = document.getElementById("map-stage");
    stage.addEventListener("click", onStageClick);

    document.getElementById("sidebar-close").addEventListener("click", closeSidebar);
    document.getElementById("sidebar-overlay").addEventListener("click", closeSidebar);

    state.on("locations", () => {
      renderMarkers();
      syncLocationFlagEditors();
    });
    state.on("items", () => {
      renderMarkers();
      syncItemRowsFromCatalog();
    });
    state.on("locationPending", ({ locationId, pending }) => {
      setLocationFlagEditorsPending(locationId, pending);
    });
    state.on("activeRun", renderMarkers);

    setFloor("B1F");
  }

  function setFloor(floor) {
    state.currentFloor = floor;
    document.querySelectorAll(".floor-btn").forEach((b) => b.classList.toggle("active", b.dataset.floor === floor));
    document.getElementById("map-image").src = MAP_IMAGES[floor];
    closePopover();
    renderMarkers();
  }

  function syncItemRowsFromCatalog() {
    const liveIds = new Set(state.items.map((item) => item.id));
    document.querySelectorAll(".item-row[data-item-id]").forEach((row) => {
      if (!liveIds.has(Number(row.dataset.itemId))) row.remove();
    });
  }

  function matchedSightingsFor(locationId) {
    const run = state.activeRun;
    if (!run || !run.sightings) return [];
    return run.sightings.filter((s) => s.location_id === locationId);
  }

  // L-3：原本每次呼叫（包含掛在 "activeRun" 事件上、OCR 每筆進帳都會觸發
  // 一次）都是 innerHTML = "" 整層清空重建。拖曳中如果剛好有 OCR 進帳，會把
  // 使用者手上正在拖的那個標記節點整個換掉——滑鼠鬆開前抓著的 DOM 節點消失，
  // 拖曳視覺瞬間中斷。改成增量 diff：
  //   - 拖曳進行中（dragState.moved）直接跳過整次重繪——放開滑鼠後 onUp 會
  //     呼叫 refreshLocations() 觸發一次完整同步，資料不會遺失；
  //   - 非拖曳中：只移除不再需要的標記、只新建缺少的標記，其餘既有標記就地
  //     更新位置/樣式/文字，不重建節點（拖曳開始前的短暫重繪也不會把節點
  //     整個換掉）。
  function renderMarkers() {
    if (dragState && dragState.moved) return;

    const layer = document.getElementById("map-markers");
    const locs = state.locations.filter(
      (l) => l.floor === state.currentFloor && l.show_on_map && l.x !== null && l.y !== null && l.x !== undefined && l.y !== undefined
    );
    const desiredIds = new Set(locs.map((l) => l.id));

    Array.from(layer.querySelectorAll(".marker[data-loc-id]")).forEach((el) => {
      if (!desiredIds.has(Number(el.dataset.locId))) el.remove();
    });

    locs.forEach((loc) => {
      const matched = matchedSightingsFor(loc.id);
      const requested = matched.some((s) => s.is_requested);
      // 增補（共用輪換池與位置推定）：推定的指派要有明顯但不干擾的標示——
      // 虛線框＋角標「?」（見 style.css 的 .marker.presumed），label 文字
      // 也加上「?」字樣＋完整的 title tooltip 說明「可能對調」，滑鼠移過去
      // 就能看懂，不用先點進編輯模式才知道這是猜的。
      const presumed = matched.some((s) => s.location_presumed);
      let labelText = loc.name;
      let titleText = loc.name;
      if (matched.length) {
        labelText += "：" + matched.map((s) => `${s.item_name}${s.location_presumed ? "?" : ""} $${ui.fmtMoney(s.price)}`).join("、");
        if (presumed) {
          titleText = loc.name + "\n位置為推定，可能與另一個共用輪換池的點位對調——請至場次頁的偵察紀錄表格核對／一鍵對調。";
        }
      }

      let marker = layer.querySelector(`.marker[data-loc-id="${loc.id}"]`);
      if (!marker) {
        marker = ui.el("div", { "data-loc-id": String(loc.id) }, [
          ui.el("div", { class: "marker-dot" }),
          ui.el("div", { class: "marker-label" }, [labelText]),
        ]);
        marker.addEventListener("pointerdown", (ev) => startDrag(ev, loc, marker));
        marker.addEventListener("click", (ev) => {
          ev.stopPropagation();
          if (dragState && dragState.moved) return; // 剛拖曳完，不觸發點擊
          if (editMode) openLocationSidebar(loc.id);
        });
        layer.appendChild(marker);
      }

      marker.className = "marker"
        + (matched.length ? " active-sighting" : "")
        + (requested ? " requested" : "")
        + (presumed ? " presumed" : "");
      marker.style.left = `${loc.x * 100}%`;
      marker.style.top = `${loc.y * 100}%`;
      marker.title = titleText;
      const label = marker.querySelector(".marker-label");
      if (label && label.textContent !== labelText) label.textContent = labelText;
    });
  }

  // H8：位移超過這個門檻（螢幕像素）才算「拖曳」，避免點擊標記時滑鼠
  // 抖動 1~2px 就被誤判成移動點位，導致幾乎每次點擊都變成移動。
  const DRAG_THRESHOLD_PX = 4;

  function startDrag(ev, loc, markerEl) {
    if (!editMode) return;
    ev.preventDefault();
    const stage = document.getElementById("map-stage");
    const startClientX = ev.clientX;
    const startClientY = ev.clientY;
    dragState = { locId: loc.id, moved: false, markerEl };

    function onMove(e) {
      const dx = e.clientX - startClientX;
      const dy = e.clientY - startClientY;
      if (!dragState.moved && Math.hypot(dx, dy) < DRAG_THRESHOLD_PX) {
        return; // 還沒超過位移門檻，先不視為拖曳
      }
      if (!dragState.moved) {
        dragState.moved = true;
        markerEl.classList.add("dragging");
      }
      const rect = stage.getBoundingClientRect();
      let x = (e.clientX - rect.left) / rect.width;
      let y = (e.clientY - rect.top) / rect.height;
      x = Math.min(1, Math.max(0, x));
      y = Math.min(1, Math.max(0, y));
      dragState.x = x;
      dragState.y = y;
      markerEl.style.left = x * 100 + "%";
      markerEl.style.top = y * 100 + "%";
    }
    function onUp() {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      markerEl.classList.remove("dragging");
      if (dragState.moved) {
        App.api.updateLocation(loc.id, { x: dragState.x, y: dragState.y })
          .then(() => state.refreshLocations())
          .catch((e) => ui.toast("更新點位位置失敗：" + e.message, "error"));
      } else {
        // 位移沒超過門檻：視為點擊，位置完全沒變，不需要還原也不呼叫 API。
      }
      setTimeout(() => { dragState = null; }, 0);
    }
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  }

  function onStageClick(ev) {
    if (!editMode) return;
    if (ev.target.closest(".marker")) return; // 標記自己處理
    const stage = document.getElementById("map-stage");
    const rect = stage.getBoundingClientRect();
    const x = (ev.clientX - rect.left) / rect.width;
    const y = (ev.clientY - rect.top) / rect.height;
    openCreatePopover(ev.clientX, ev.clientY, x, y);
  }

  // ---------------- 新增點位 popover ----------------

  function closePopover() {
    const pop = document.getElementById("map-popover");
    pop.classList.remove("open");
    pop.innerHTML = "";
  }

  function openCreatePopover(clientX, clientY, relX, relY) {
    const pop = document.getElementById("map-popover");
    pop.innerHTML = "";
    pop.style.left = clientX + 8 + "px";
    pop.style.top = clientY + 8 + "px";

    const nameInput = ui.el("input", { type: "text", placeholder: "點位名稱" });
    const floorSelect = ui.el("select", {}, [
      ui.el("option", { value: "B1F" }, ["B1F"]),
      ui.el("option", { value: "2F" }, ["2F"]),
    ]);
    floorSelect.value = state.currentFloor;

    const form = ui.el("div", {}, [
      ui.el("h3", {}, ["新增點位"]),
      ui.el("div", { class: "row" }, [nameInput]),
      ui.el("div", { class: "row" }, [floorSelect]),
      ui.el("div", { class: "actions" }, [
        ui.el("button", { class: "btn", onclick: closePopover }, ["取消"]),
        ui.el("button", {
          class: "btn btn-primary",
          onclick: async () => {
            const name = nameInput.value.trim();
            if (!name) { ui.toast("請輸入點位名稱", "error"); return; }
            try {
              await App.api.createLocation({ name, floor: floorSelect.value, x: relX, y: relY, show_on_map: true });
              await state.refreshLocations();
              closePopover();
              ui.toast("已新增點位：" + name, "success");
            } catch (e) {
              ui.toast("新增失敗：" + e.message, "error");
            }
          },
        }, ["新增"]),
      ]),
    ]);
    pop.appendChild(form);
    pop.classList.add("open");
    nameInput.focus();
  }

  // ---------------- 側欄：單一點位編輯 ----------------

  function openSidebar(title) {
    document.getElementById("sidebar-title").textContent = title;
    document.getElementById("sidebar-overlay").classList.add("open");
    document.getElementById("sidebar").classList.add("open");
  }
  function closeSidebar() {
    document.getElementById("sidebar-overlay").classList.remove("open");
    document.getElementById("sidebar").classList.remove("open");
  }

  // 增補（第二輪 #2）：展品刪除／改名／改占比一律「就地」處理——不再靠
  // await state.refreshItems()（整包重新 GET /api/items）+ opts.onDeleted()
  // 把整個側欄 body 重新渲染一次；改成直接操作 state.items 陣列與這一列自己
  // 的 DOM 節點，其餘列、其餘欄位（例如同一個側欄裡的點位名稱輸入框）完全
  // 不受影響。
  // 增補（共用輪換池）：所屬點位改成可複選——逐項打勾的清單（比窄側欄裡
  // 塞一個 <select multiple> 好操作），選項含所有點位（含 VAULT）。
  function locationCheckList(selectedIds) {
    const wrap = ui.el("div", { class: "loc-checklist" });
    state.locations.forEach((loc) => {
      const cb = ui.el("input", { type: "checkbox" });
      cb.checked = (selectedIds || []).includes(loc.id);
      cb.dataset.locId = String(loc.id);
      wrap.appendChild(ui.el("label", { class: "loc-check-item" }, [cb, `${loc.name}（${loc.floor}）`]));
    });
    return wrap;
  }

  function readLocationCheckList(wrap) {
    return Array.from(wrap.querySelectorAll("input[type=checkbox]"))
      .filter((cb) => cb.checked)
      .map((cb) => parseInt(cb.dataset.locId, 10));
  }

  function registerLocationFlagEditor(locationId, controller) {
    const editors = locationFlagEditors.get(locationId) || new Set();
    editors.add(controller);
    locationFlagEditors.set(locationId, editors);
    controller.setPending(state.locationIsPending(locationId));
    return () => {
      editors.delete(controller);
      // 側欄重建會先 clear registry，再為同 id 建立一個全新的 Set。舊列的
      // 非同步操作稍後 settle 時只能清自己的舊 Set，不可誤刪新側欄的 registry。
      if (!editors.size && locationFlagEditors.get(locationId) === editors) locationFlagEditors.delete(locationId);
    };
  }

  function syncLocationFlagEditors() {
    locationFlagEditors.forEach((editors, locationId) => {
      const location = state.locationById(locationId);
      editors.forEach((controller) => controller.sync(location));
    });
  }

  function setLocationFlagEditorsPending(locationId, pending) {
    const editors = locationFlagEditors.get(locationId);
    if (!editors) return;
    const location = state.locationById(locationId);
    editors.forEach((controller) => {
      controller.setPending(pending);
      if (!pending && location) controller.sync(location);
    });
  }

  function clearLocationFlagEditors() {
    locationFlagEditors.clear();
  }

  function itemRow(item, opts) {
    opts = opts || {};
    let row; // 下面組好後賦值，事件處理常式透過閉包引用（使用者互動時一定已賦值）

    const nameInput = ui.el("input", { type: "text", value: item.name });
    const bagInput = ui.el("input", { type: "number", step: "0.1", value: item.bag_pct });
    const saveName = ui.debounce(() => {
      const v = nameInput.value.trim();
      if (!v || v === item.name) return;
      App.api.updateItem(item.id, { name: v })
        .then((updated) => { item.name = updated.name; })
        .catch((e) => { ui.toast("更新展品名稱失敗：" + e.message, "error"); nameInput.value = item.name; });
    }, 500);
    const saveBag = ui.debounce(() => {
      const v = parseFloat(bagInput.value);
      if (Number.isNaN(v)) return;
      App.api.updateItem(item.id, { bag_pct: v })
        .then((updated) => { item.bag_pct = updated.bag_pct; })
        .catch((e) => { ui.toast("更新占比失敗：" + e.message, "error"); bagInput.value = item.bag_pct; });
    }, 500);
    nameInput.addEventListener("input", saveName);
    bagInput.addEventListener("input", saveBag);

    const children = [nameInput];
    if (opts.showBagPct !== false) {
      children.push(bagInput, ui.el("span", { class: "text-dim" }, ["%"]));
    }

    // 增補（共用輪換池）：主要目標不參與地圖/輪換池，不顯示點位複選；
    // 次要展品可以同時勾選多個點位——例如把同一件展品同時勾給 A1、B1，
    // 就是「共用輪換池」的建立方式。
    if (opts.showLocationSelect !== false) {
      const locList = locationCheckList(item.location_ids || []);
      locList.addEventListener("change", () => {
        const ids = readLocationCheckList(locList);
        App.api.updateItem(item.id, { location_ids: ids })
          .then((updated) => {
            item.location_ids = updated.location_ids;
            // 讓其他分頁（場次頁偵察紀錄的候選下拉、地圖標記）同步這個展品
            // 最新的輪換池成員關係。
            state.emit("items", state.items);
            if (opts.currentLocationId != null && !ids.includes(opts.currentLocationId)) {
              // 這個展品已經從「目前這個側欄所屬的點位」的輪換池移除了，
              // 這一列不再屬於這份清單，就地移除（不影響其他列）。
              row.remove();
              const locName = (state.locationById(opts.currentLocationId) || {}).name || "";
              ui.toast(`「${item.name}」已從「${locName}」的輪換池移除`, "success");
            }
          })
          .catch((e) => {
            ui.toast("更新所屬點位失敗：" + e.message, "error");
            Array.from(locList.querySelectorAll("input[type=checkbox]")).forEach((cb) => {
              cb.checked = (item.location_ids || []).includes(parseInt(cb.dataset.locId, 10));
            });
          });
      });
      children.push(locList);
    }

    children.push(ui.el("button", {
      class: "btn-icon", title: "刪除展品",
      onclick: async () => {
        if (!ui.confirmDialog(`確定刪除展品「${item.name}」？`)) return;
        try {
          await App.api.deleteItem(item.id);
          // removeItem 同時推進 item epoch，讓刪除前已飛出的 catalog GET
          // 不可能在稍後回來時把這筆展品復活。
          state.removeItem(item.id);
          // A shared-pool item is rendered once under every candidate point.
          // Remove every live row for the id, not only the row whose button was
          // clicked, so a local delete cannot leave an operation-ready ghost.
          document.querySelectorAll(`.item-row[data-item-id="${item.id}"]`)
            .forEach((candidate) => candidate.remove());
          ui.toast("已刪除展品：" + item.name, "success");
        } catch (e) {
          ui.toast("刪除失敗：" + e.message, "error");
        }
      },
    }, ["🗑"]));
    row = ui.el("div", { class: "item-row", "data-item-id": String(item.id) }, children);
    return row;
  }

  function addItemForm(opts) {
    const nameInput = ui.el("input", { type: "text", placeholder: "新展品名稱" });
    const bagInput = ui.el("input", { type: "number", step: "0.1", value: "0", placeholder: "占比%" });
    let submitting = false;
    const children = [nameInput];
    if (opts.showBagPct !== false) children.push(bagInput);
    const addBtn = ui.el("button", {
      class: "btn btn-primary",
      onclick: async () => {
        if (submitting) return;
        const name = nameInput.value.trim();
        if (!name) { ui.toast("請輸入展品名稱", "error"); return; }
        const draft = {
          name,
          // 增補（共用輪換池）：建立時先給這個側欄所屬的單一點位（若有），
          // 之後可以在這一列自己的複選清單裡再加入其他共用點位。
          location_ids: opts.locationId !== undefined && opts.locationId !== null ? [opts.locationId] : [],
          bag_pct: opts.showBagPct !== false ? (parseFloat(bagInput.value) || 0) : 0,
          type: opts.type || "secondary",
        };
        submitting = true;
        nameInput.disabled = true;
        bagInput.disabled = true;
        addBtn.disabled = true;
        try {
          const created = await App.api.createItem(draft);
          // 就地插入：直接把新展品塞進 state.items 與這個列表容器，不整包重抓。
          const current = state.upsertItem(created);
          if (opts.onAdded) opts.onAdded(current);
          nameInput.value = "";
          bagInput.value = "0";
          ui.toast("已新增展品：" + name, "success");
        } catch (e) {
          if (e.status === 409) ui.toast(`名稱「${name}」已經被使用`, "error");
          else ui.toast("新增失敗：" + e.message, "error");
        } finally {
          submitting = false;
          nameInput.disabled = false;
          bagInput.disabled = false;
          addBtn.disabled = false;
        }
      },
    }, ["新增"]);
    children.push(addBtn);
    return ui.el("div", { class: "item-row" }, children);
  }

  // v10：門鎖／展櫃資格是點位資料。這個控制項放在點位側欄，讓同一輪換池
  // 的每件展品自然共用正確規則；不再在個別展品列上放會互相矛盾的 checkbox。
  function locationRequirementEditor(location) {
    const twoPlayers = ui.el("input", { type: "checkbox", "aria-label": "此點位雙人才能搶" });
    const cutter = ui.el("input", { type: "checkbox", "aria-label": "此點位需要切割器" });
    twoPlayers.checked = !!location.requires_two_players;
    cutter.checked = !!location.requires_cutter;
    let saving = false;

    function sync(source) {
      if (!source || state.locationIsPending(location.id)) return;
      twoPlayers.checked = !!source.requires_two_players;
      cutter.checked = !!source.requires_cutter;
    }
    function setPending(value) {
      twoPlayers.disabled = value;
      cutter.disabled = value;
    }
    async function save() {
      if (saving || state.locationIsPending(location.id)) {
        if (!saving) sync(location);
        return;
      }
      const previous = {
        requires_two_players: !!location.requires_two_players,
        requires_cutter: !!location.requires_cutter,
      };
      const fields = {
        requires_two_players: !!twoPlayers.checked,
        requires_cutter: !!cutter.checked,
      };
      if (fields.requires_two_players === previous.requires_two_players
        && fields.requires_cutter === previous.requires_cutter) return;
      saving = true;
      state.setLocationPending(location.id, true);
      try {
        // The PUT is the persistence boundary.  A follow-up active-run refresh
        // is best effort: it can fail independently (for example while the
        // OCR process is restarting) and must not roll back a change already
        // accepted by the server.
        let updated;
        try {
          updated = await App.api.updateLocation(location.id, fields);
          const current = state.upsertLocation(updated);
          twoPlayers.checked = !!current.requires_two_players;
          cutter.checked = !!current.requires_cutter;
        } catch (e) {
          sync(previous);
          ui.toast("更新點位資格失敗：" + e.message, "error");
          return;
        }
        try {
          // The browser that initiated the change may receive its WS catalog
          // echo later. Refresh now so plans and active sighting badges update
          // immediately even if the socket is temporarily reconnecting.
          await state.refreshActiveRun();
        } catch (e) {
          console.warn("[map] active run refresh after location update failed", e);
          ui.toast("點位已更新，但進行中場次同步失敗：" + e.message, "warning");
        }
      } catch (e) {
        // Keep the outer guard for unexpected errors in the save callback;
        // persistence failures are handled above so they can rollback only
        // the draft while refresh failures retain server truth.
        sync(previous);
        ui.toast("更新點位資格失敗：" + e.message, "error");
      } finally {
        saving = false;
        state.setLocationPending(location.id, false);
      }
    }
    twoPlayers.addEventListener("change", save);
    cutter.addEventListener("change", save);
    const controller = { sync, setPending };
    registerLocationFlagEditor(location.id, controller);
    return ui.el("div", { class: "item-requirements", role: "group", "aria-label": "點位取得資格" }, [
      ui.el("label", { class: "item-requirement" }, [twoPlayers, "雙人才能搶"]),
      ui.el("label", { class: "item-requirement" }, [cutter, "需要切割器"]),
    ]);
  }

  function openLocationSidebar(locationId) {
    const loc = state.locationById(locationId);
    if (!loc) return;
    openSidebar("編輯點位");
    renderLocationSidebarBody(locationId);
  }

  function renderLocationSidebarBody(locationId) {
    const loc = state.locationById(locationId);
    const body = document.getElementById("sidebar-body");
    clearLocationFlagEditors();
    body.innerHTML = "";
    if (!loc) { closeSidebar(); return; }

    const nameInput = ui.el("input", { type: "text", value: loc.name });
    nameInput.addEventListener("input", ui.debounce(() => {
      const v = nameInput.value.trim();
      if (!v || v === loc.name) return;
      App.api.updateLocation(loc.id, { name: v }).then(() => state.refreshLocations())
        .catch((e) => ui.toast("更新失敗：" + e.message, "error"));
    }, 500));

    const floorSelect = ui.el("select", {}, [
      ui.el("option", { value: "B1F" }, ["B1F"]),
      ui.el("option", { value: "2F" }, ["2F"]),
    ]);
    floorSelect.value = loc.floor;
    floorSelect.addEventListener("change", () => {
      App.api.updateLocation(loc.id, { floor: floorSelect.value }).then(() => {
        state.refreshLocations();
        renderMarkers();
      }).catch((e) => ui.toast("更新失敗：" + e.message, "error"));
    });

    body.appendChild(ui.el("div", { class: "field-group" }, [
      ui.el("label", {}, ["點位名稱"]), nameInput,
    ]));
    body.appendChild(ui.el("div", { class: "field-group" }, [
      ui.el("label", {}, ["樓層"]), floorSelect,
    ]));
    body.appendChild(ui.el("div", { class: "field-group" }, [
      ui.el("label", {}, ["此展品位置的取得資格"]),
      locationRequirementEditor(loc),
      ui.el("div", { class: "text-dim", style: "font-size:11px;" }, [
        "規則跟著點位；同一輪換池內的展品都套用這裡的設定。",
      ]),
    ]));
    body.appendChild(ui.el("button", {
      class: "btn btn-danger",
      onclick: async () => {
        if (!ui.confirmDialog(`確定刪除點位「${loc.name}」？其下展品會變成未歸屬點位。`)) return;
        try {
          await App.api.deleteLocation(loc.id);
          // 增補 #2：就地更新本地狀態（對應後端 delete_location 的行為：這個
          // 點位刪除、底下展品 location_id 清成 null），不用整包重新 GET
          // locations/items——側欄本來就會關閉，只需要讓地圖標記層同步。
          const locIdx = state.locations.findIndex((l) => l.id === loc.id);
          if (locIdx >= 0) state.locations.splice(locIdx, 1);
          // 增補（共用輪換池）：展品所屬點位是陣列（location_ids），對應
          // 後端 db.delete_location 的行為——把這個點位從所有展品的輪換池
          // 成員關係裡移除，不是清成單一 null。
          state.items.forEach((it) => {
            if ((it.location_ids || []).includes(loc.id)) {
              it.location_ids = it.location_ids.filter((id) => id !== loc.id);
            }
          });
          state.emit("locations", state.locations);
          state.emit("items", state.items);
          closeSidebar();
          ui.toast("已刪除點位：" + loc.name, "success");
        } catch (e) {
          ui.toast("刪除失敗：" + e.message, "error");
        }
      },
    }, ["刪除此點位"]));

    body.appendChild(ui.el("hr", { class: "hr" }));
    body.appendChild(ui.el("div", { class: "section-title" }, ["展品清單（可複選多個點位＝共用輪換池）"]));

    const list = ui.el("div", {});
    state.itemsByLocation(loc.id).forEach((it) => {
      list.appendChild(itemRow(it, { currentLocationId: loc.id }));
    });
    body.appendChild(list);
    body.appendChild(addItemForm({
      locationId: loc.id,
      onAdded: (created) => list.appendChild(itemRow(created, { currentLocationId: loc.id })),
    }));
  }

  // ---------------- 側欄：金庫 / 主目標池 ----------------

  function openVaultSidebar() {
    openSidebar("金庫 / 主目標池");
    renderVaultSidebarBody();
  }

  // L-4：抽成獨立函式——新增金庫點位時只需要呼叫這個函式一次、把回傳的
  // header/itemsBox appendChild 進 vaultList，不必再呼叫整個
  // renderVaultSidebarBody() 重繪整個側欄（那樣會打斷使用者同時在其他金庫
  // 點位名稱輸入框打字，或正在填的「新展品」表單）。
  function buildVaultLocationBlock(loc) {
    const nameInput = ui.el("input", { type: "text", value: loc.name });
    nameInput.addEventListener("input", ui.debounce(() => {
      const v = nameInput.value.trim();
      if (!v || v === loc.name) return;
      App.api.updateLocation(loc.id, { name: v }).then(() => state.refreshLocations())
        .catch((e) => ui.toast("更新失敗：" + e.message, "error"));
    }, 500));
    const delBtn = ui.el("button", {
      class: "btn-icon", title: "刪除金庫點位",
      onclick: async () => {
        if (!ui.confirmDialog(`確定刪除「${loc.name}」？`)) return;
        delBtn.disabled = true;
        // M-6：這個刪除按鈕原本完全沒有 try/catch，失敗（例如網路中斷）
        // 會讓例外直接丟出去、沒有任何提示，使用者只會看到按鈕卡住沒反應；
        // 也沒有 emit，其他分頁（場次頁展品下拉、地圖標記）看不到這個點位
        // 跟底下展品已經變動。補上 try/catch + toast + emit，跟同檔案裡
        // 「一般點位刪除」（openLocationSidebar 裡那個）行為一致。
        try {
          await App.api.deleteLocation(loc.id);
          const locIdx = state.locations.findIndex((l) => l.id === loc.id);
          if (locIdx >= 0) state.locations.splice(locIdx, 1);
          // 增補（共用輪換池）：見 renderLocationSidebarBody 的同一段說明。
          state.items.forEach((it) => {
            if ((it.location_ids || []).includes(loc.id)) {
              it.location_ids = it.location_ids.filter((id) => id !== loc.id);
            }
          });
          state.emit("locations", state.locations);
          state.emit("items", state.items);
          header.remove();
          itemsBox.remove();
          ui.toast("已刪除：" + loc.name, "success");
        } catch (e) {
          ui.toast("刪除失敗：" + e.message, "error");
          delBtn.disabled = false;
        }
      },
    }, ["🗑"]);
    const header = ui.el("div", { class: "item-row" }, [nameInput, locationRequirementEditor(loc), delBtn]);

    const itemsBox = ui.el("div", { style: "margin-left:12px; margin-bottom:10px;" });
    state.itemsByLocation(loc.id).forEach((it) => {
      itemsBox.appendChild(itemRow(it, { currentLocationId: loc.id }));
    });
    itemsBox.appendChild(addItemForm({
      locationId: loc.id,
      onAdded: (created) => itemsBox.insertBefore(itemRow(created, { currentLocationId: loc.id }), itemsBox.lastChild),
    }));

    return { header, itemsBox };
  }

  function renderVaultSidebarBody() {
    const body = document.getElementById("sidebar-body");
    clearLocationFlagEditors();
    body.innerHTML = "";

    body.appendChild(ui.el("div", { class: "section-title" }, ["金庫點位"]));
    const vaultLocs = state.locations.filter((l) => l.floor === "VAULT");
    const vaultList = ui.el("div", {});
    vaultLocs.forEach((loc) => {
      const { header, itemsBox } = buildVaultLocationBlock(loc);
      vaultList.appendChild(header);
      vaultList.appendChild(itemsBox);
    });
    body.appendChild(vaultList);

    const newVaultName = ui.el("input", { type: "text", placeholder: "新金庫點位名稱" });
    body.appendChild(ui.el("div", { class: "item-row" }, [
      newVaultName,
      ui.el("button", {
        class: "btn btn-primary",
        onclick: async () => {
          const name = newVaultName.value.trim();
          if (!name) { ui.toast("請輸入名稱", "error"); return; }
          try {
            const created = await App.api.createLocation({ name, floor: "VAULT", x: null, y: null, show_on_map: false });
            state.locations.push(created);
            // L-4：就地插入這個新金庫點位的區塊，不整個側欄重繪。
            const { header, itemsBox } = buildVaultLocationBlock(created);
            vaultList.appendChild(header);
            vaultList.appendChild(itemsBox);
            newVaultName.value = "";
            ui.toast("已新增金庫點位：" + name, "success");
          } catch (e) {
            ui.toast("新增失敗：" + e.message, "error");
          }
        },
      }, ["新增金庫點位"]),
    ]));

    body.appendChild(ui.el("hr", { class: "hr" }));
    body.appendChild(ui.el("div", { class: "section-title" }, ["主要目標清單（不佔背包、不上地圖）"]));
    const primaryItems = state.items.filter((it) => it.type === "primary");
    const primaryList = ui.el("div", {});
    primaryItems.forEach((it) => {
      // 主要目標：不佔背包、不上地圖，也不參與輪換池，不顯示點位複選。
      primaryList.appendChild(itemRow(it, { showBagPct: false, showLocationSelect: false }));
    });
    body.appendChild(primaryList);
    body.appendChild(addItemForm({
      locationId: null,
      type: "primary",
      showBagPct: false,
      onAdded: (created) => primaryList.appendChild(itemRow(created, { showBagPct: false, showLocationSelect: false })),
    }));
  }

  global.App = global.App || {};
  App.map = { init };
})(window);
