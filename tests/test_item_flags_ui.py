"""Node DOM regressions for the item eligibility flags UI/state flow."""

from pathlib import Path
import subprocess
import textwrap


def test_item_flags_ui_state_map_and_stats_contract(tmp_path):
    root = Path(__file__).resolve().parents[1]
    state_js = root / "app" / "static" / "js" / "state.js"
    map_js = root / "app" / "static" / "js" / "map.js"
    stats_js = root / "app" / "static" / "js" / "stats.js"
    runs_js = root / "app" / "static" / "js" / "runs.js"
    script = textwrap.dedent(
        r"""
        const assert = require("assert");
        const fs = require("fs");
        const vm = require("vm");

        class TextNode {
          constructor(text) { this.nodeType = 3; this._text = String(text); this.parentNode = null; }
          get textContent() { return this._text; }
          set textContent(value) { this._text = String(value); }
          remove() { if (this.parentNode) this.parentNode.removeChild(this); }
        }

        function classNames(node) { return String(node.className || "").split(/\s+/).filter(Boolean); }
        function attrValue(node, name) {
          if (node.attributes && Object.prototype.hasOwnProperty.call(node.attributes, name)) return node.attributes[name];
          return undefined;
        }
        function matches(node, selector) {
          if (!node || node.nodeType !== 1) return false;
          let rest = selector;
          const attrMatch = rest.match(/\[([^\]=]+)(?:=["']?([^\]"']+)["']?)?\]/);
          if (attrMatch) {
            rest = rest.replace(attrMatch[0], "");
            const value = attrValue(node, attrMatch[1]);
            if (value === undefined || (attrMatch[2] !== undefined && String(value) !== attrMatch[2])) return false;
          }
          const classMatch = rest.match(/\.([\w-]+)/);
          if (classMatch) {
            if (!classNames(node).includes(classMatch[1])) return false;
            rest = rest.replace(classMatch[0], "");
          }
          if (rest.startsWith("#")) return node.id === rest.slice(1);
          return !rest || node.tag === rest.toLowerCase();
        }
        function descendants(root) {
          const out = [];
          for (const child of root.children || []) {
            if (child && child.nodeType === 1) {
              out.push(child, ...descendants(child));
            }
          }
          return out;
        }
        function elementChildren(node) { return (node.children || []).filter((child) => child && child.nodeType === 1); }
        function findAll(root, predicate) { return descendants(root).filter(predicate); }
        function flagsIn(root) {
          return findAll(root, (node) => node.tag === "input" && attrValue(node, "aria-label"));
        }

        class Element {
          constructor(tag, document) {
            this.nodeType = 1;
            this.tag = tag.toLowerCase();
            this.ownerDocument = document;
            this.attributes = {};
            this.children = [];
            this.parentNode = null;
            this.listeners = {};
            this.style = {};
            this.className = "";
            this.dataset = {};
            this.disabled = false;
            this.checked = false;
            this.value = "";
            this._text = "";
            this.classList = {
              add: (...names) => { this.className = [...new Set([...classNames(this), ...names])].join(" "); },
              remove: (...names) => { const removed = new Set(names); this.className = classNames(this).filter((name) => !removed.has(name)).join(" "); },
              toggle: (name, force) => {
                const has = classNames(this).includes(name);
                const shouldAdd = force === undefined ? !has : !!force;
                if (shouldAdd) this.classList.add(name); else this.classList.remove(name);
                return shouldAdd;
              },
              contains: (name) => classNames(this).includes(name),
            };
          }
          setAttribute(name, value) {
            const text = String(value);
            this.attributes[name] = text;
            if (name === "class") this.className = text;
            else if (name === "id") { this.id = text; this.ownerDocument.ids.set(text, this); }
            else if (name.startsWith("data-")) {
              const key = name.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
              this.dataset[key] = text;
            } else if (name === "checked") this.checked = true;
            else this[name] = text;
          }
          getAttribute(name) { return attrValue(this, name) ?? null; }
          removeAttribute(name) { delete this.attributes[name]; }
          appendChild(child) {
            if (child.parentNode) child.parentNode.removeChild(child);
            child.parentNode = this;
            this.children.push(child);
            return child;
          }
          insertBefore(child, reference) {
            if (!reference) return this.appendChild(child);
            if (child.parentNode) child.parentNode.removeChild(child);
            const index = this.children.indexOf(reference);
            child.parentNode = this;
            this.children.splice(index < 0 ? this.children.length : index, 0, child);
            return child;
          }
          removeChild(child) {
            const index = this.children.indexOf(child);
            if (index >= 0) { this.children.splice(index, 1); child.parentNode = null; }
            return child;
          }
          remove() { if (this.parentNode) this.parentNode.removeChild(this); }
          replaceWith(node) {
            if (!this.parentNode) return;
            const parent = this.parentNode;
            const index = parent.children.indexOf(this);
            if (node.parentNode) node.parentNode.removeChild(node);
            parent.children[index] = node;
            node.parentNode = parent;
            this.parentNode = null;
          }
          addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener); }
          async dispatch(type, event) {
            const supplied = event || {};
            const ev = {
              target: this,
              currentTarget: this,
              preventDefault() {},
              stopPropagation() {},
              ...supplied,
            };
            for (const listener of this.listeners[type] || []) await listener(ev);
          }
          querySelectorAll(selector) { return descendants(this).filter((node) => matches(node, selector)); }
          querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
          closest(selector) {
            let current = this;
            while (current) { if (matches(current, selector)) return current; current = current.parentNode; }
            return null;
          }
          focus() { this.ownerDocument.activeElement = this; }
          getBoundingClientRect() { return { left: 0, top: 0, right: 100, bottom: 100, width: 100, height: 100 }; }
          get childElementCount() { return elementChildren(this).length; }
          get lastChild() { return this.children[this.children.length - 1] || null; }
          get isConnected() {
            let current = this;
            while (current.parentNode) current = current.parentNode;
            return current === this.ownerDocument.body;
          }
          get textContent() { return this._text + this.children.map((child) => child.textContent || "").join(""); }
          set textContent(value) {
            this.children.forEach((child) => { child.parentNode = null; });
            this._text = String(value);
            this.children = [];
          }
          get innerHTML() { return this._html || ""; }
          set innerHTML(value) {
            this.children.forEach((child) => { child.parentNode = null; });
            this._html = String(value);
            this._text = "";
            this.children = [];
          }
        }

        class MiniDocument {
          constructor() { this.ids = new Map(); this.body = this.createElement("body"); this.activeElement = null; }
          createElement(tag) { return new Element(tag, this); }
          createTextNode(text) { return new TextNode(text); }
          getElementById(id) { return this.ids.get(id) || null; }
          querySelectorAll(selector) { return descendants(this.body).filter((node) => matches(node, selector)); }
          addEventListener() {}
        }
        const document = new MiniDocument();
        function mount(tag, id, attrs) {
          const el = document.createElement(tag);
          if (id) el.setAttribute("id", id);
          for (const [name, value] of Object.entries(attrs || {})) el.setAttribute(name, value);
          document.body.appendChild(el);
          return el;
        }
        const mapStage = mount("div", "map-stage");
        mount("div", "map-markers");
        mount("img", "map-image");
        mount("input", "map-edit-toggle", { type: "checkbox" });
        mount("span", "map-hint");
        mount("button", "vault-panel-btn");
        mount("button", "sidebar-close");
        mount("div", "sidebar-overlay");
        mount("div", "sidebar");
        mount("h2", "sidebar-title");
        mount("div", "sidebar-body");
        mount("div", "map-popover");
        mount("button", null, { class: "floor-btn", "data-floor": "B1F" });
        mount("button", null, { class: "floor-btn", "data-floor": "2F" });
        mount("div", "stats-content");

        const toasts = [];
        function el(tag, attrs, children) {
          const node = document.createElement(tag);
          for (const [key, value] of Object.entries(attrs || {})) {
            if (key === "class") node.className = value;
            else if (key === "html") node.innerHTML = value;
            else if (key === "text") node.textContent = value;
            else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
            else if (value !== undefined && value !== null) node.setAttribute(key, value);
          }
          for (const child of children || []) {
            if (child !== null && child !== undefined) node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
          }
          return node;
        }
        const context = {
          console,
          document,
          setTimeout: () => 0,
          clearTimeout: () => {},
          App: {
            api: {},
            ui: {
              el,
              debounce: (fn) => fn,
              toast: (message, kind) => toasts.push({ message, kind }),
              confirmDialog: () => true,
              fmtMoney: (value) => String(value),
              fmtNum: (value) => String(value),
              fmtInt: (value) => String(value),
              fmtTime: (value) => String(value),
            },
          },
        };
        context.window = context;
        vm.createContext(context);
        const [statePath, mapPath, statsPath, runsPath] = process.argv.slice(-4);
        vm.runInContext(fs.readFileSync(statePath, "utf8"), context);

        function deferred() {
          let resolve, reject;
          const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
          return { promise, resolve, reject };
        }
        function assertFlagPayload(body, twoPlayers, cutter) {
          assert.strictEqual(Object.keys(body).sort().join(","), "requires_cutter,requires_two_players");
          assert.strictEqual(body.requires_two_players, twoPlayers);
          assert.strictEqual(body.requires_cutter, cutter);
        }
        // MiniDOM nodes form parent/child cycles.  Compare their identity as a
        // boolean so a failed assertion never asks Node to pretty-print the
        // whole cyclic tree (which can consume a large amount of memory).
        function assertSameNode(actual, expected, message) {
          assert.strictEqual(actual === expected, true, message);
        }

        (async () => {
          const { state } = context.App;

          // state.js: same-id reconcile keeps identity.  v10 keeps item flags as
          // deprecated master data; active eligibility is location-derived and is
          // not overwritten merely because an item row changed.
          const persistedSighting = { uid: "s-1", item_id: 1, raw_text: "原始" };
          const liveSighting = { ...persistedSighting, item_name: "舊名", item_bag_pct: 10,
            candidate_location_ids: [], item_requires_two_players: false, item_requires_cutter: false };
          const oldItem = { id: 1, name: "舊名", bag_pct: 10, location_ids: [], requires_two_players: false, requires_cutter: false };
          state.items = [oldItem];
          state.activeRun = { id: 8, sightings: [liveSighting] };
          const merged = state.upsertItem({ ...oldItem, requires_two_players: true, requires_cutter: true });
          assert.strictEqual(merged, oldItem, "same id must retain the item object");
          assert.strictEqual(liveSighting.item_requires_two_players, false);
          assert.strictEqual(liveSighting.item_requires_cutter, false);
          assert.strictEqual(Object.hasOwn(persistedSighting, "item_requires_two_players"), false, "dynamic flags stay out of persisted sighting payloads");
          state.items.splice(0);
          state.emit("items", state.items);
          assert.strictEqual(liveSighting.item_id, null);
          assert.strictEqual(liveSighting.item_requires_two_players, null);
          assert.strictEqual(liveSighting.item_requires_cutter, null);

          const raceItem = { id: 1, name: "A old", bag_pct: 10, location_ids: [], type: "secondary", requires_two_players: false, requires_cutter: false };
          const otherRaceItem = { id: 2, name: "B old", bag_pct: 20, location_ids: [], type: "secondary", requires_two_players: false, requires_cutter: false };
          state.items = [raceItem, otherRaceItem];
          state.activeRun = null;
          const gets = [];
          context.App.api.listItems = () => new Promise((resolve) => gets.push(resolve));
          const catalog = state.refreshItems();
          // A 的 PUT 在 GET 飛行時完成；第一個 GET 雖含 B 的更新，A 卻是舊值。
          state.upsertItem({ ...raceItem, name: "A saved", requires_two_players: true });
          gets[0]([
            { ...raceItem, name: "A stale", requires_two_players: false },
            { ...otherRaceItem, name: "B from first GET", requires_cutter: true },
          ]);
          for (let turn = 0; turn < 5 && gets.length < 2; turn += 1) {
            await new Promise((resolve) => setImmediate(resolve));
          }
          assert.strictEqual(gets.length, 2, "epoch mismatch must schedule one follow-up GET");
          gets[1]([
            { ...raceItem, name: "A saved", requires_two_players: true },
            { ...otherRaceItem, name: "B fresh", requires_cutter: true },
          ]);
          await catalog;
          assert.strictEqual(state.itemById(1), raceItem, "refresh must reconcile in place");
          assert.strictEqual(state.itemById(2), otherRaceItem, "other items also retain identity");
          assert.strictEqual(raceItem.name, "A saved", "old GET cannot overwrite the saved item");
          assert.strictEqual(otherRaceItem.name, "B fresh", "rerun must retain another item's catalog update");

          const pendingEvents = [];
          state.on("itemPending", (event) => pendingEvents.push(`${event.itemId}:${event.pending}`));
          state.setItemPending(1, true);
          state.setItemPending(1, true);
          assert.strictEqual(state.itemIsPending(1), true);
          state.setItemPending(1, false);
          context.App.api.listItems = async () => [];
          const pendingGet = state.refreshItems();
          await pendingGet;
          assert.strictEqual(raceItem.requires_two_players, true, "pending edit is not overwritten by catalog snapshot");
          state.setItemPending(1, false);
          assert.strictEqual(state.itemIsPending(1), false);
          assert.strictEqual(pendingEvents.join(","), "1:true,1:false", "pending event only fires on 0/1 transitions");
          for (let turn = 0; turn < 5 && state.itemById(1); turn += 1) {
            await new Promise((resolve) => setImmediate(resolve));
          }
          assert.strictEqual(state.itemById(1), null, "unlock refetch removes a catalog-deleted pending ghost");

          const externallyUpdated = state.upsertItem({ id: 3, name: "external old", bag_pct: 10, location_ids: [], type: "secondary", requires_two_players: false, requires_cutter: false });
          context.App.api.listItems = async () => [{ ...externallyUpdated, name: "external new", requires_cutter: true }];
          state.setItemPending(3, true);
          await state.refreshItems();
          assert.strictEqual(externallyUpdated.name, "external old", "pending row keeps local truth during catalog GET");
          state.setItemPending(3, false);
          for (let turn = 0; turn < 5 && externallyUpdated.name !== "external new"; turn += 1) {
            await new Promise((resolve) => setImmediate(resolve));
          }
          assert.strictEqual(externallyUpdated.name, "external new", "unlock refetch applies external catalog update");
          assert.strictEqual(externallyUpdated.requires_cutter, true);

          const deleteRaceItem = state.upsertItem({ id: 4, name: "delete race", bag_pct: 10, location_ids: [], type: "secondary", requires_two_players: false, requires_cutter: false });
          const deleteGets = [];
          context.App.api.listItems = () => new Promise((resolve) => deleteGets.push(resolve));
          const preDeleteCatalog = state.refreshItems();
          state.removeItem(4);
          deleteGets[0]([{ ...externallyUpdated }, { ...deleteRaceItem }]);
          for (let turn = 0; turn < 5 && deleteGets.length < 2; turn += 1) {
            await new Promise((resolve) => setImmediate(resolve));
          }
          assert.strictEqual(deleteGets.length, 2, "local remove invalidates the pre-delete GET");
          deleteGets[1]([{ ...externallyUpdated }]);
          await preDeleteCatalog;
          assert.strictEqual(state.itemById(4), null, "stale pre-delete response cannot resurrect item");

          // An items listener can unlock a skipped pending row in a microtask queued
          // by the owner's final emit. The fulfilled single-flight must already have
          // released ownership so that unlock starts a real follow-up GET.
          const microtaskItem = state.upsertItem({ id: 5, name: "microtask old", bag_pct: 10, location_ids: [], type: "secondary", requires_two_players: false, requires_cutter: false });
          const microtaskGets = [];
          context.App.api.listItems = () => new Promise((resolve) => microtaskGets.push(resolve));
          let queueUnlock = true;
          const stopMicrotaskProbe = state.on("items", () => {
            if (!queueUnlock || !state.itemIsPending(5)) return;
            queueUnlock = false;
            queueMicrotask(() => state.setItemPending(5, false));
          });
          state.setItemPending(5, true);
          const microtaskCatalog = state.refreshItems();
          microtaskGets[0]([{ ...externallyUpdated }, { ...microtaskItem, name: "microtask skipped" }]);
          await microtaskCatalog;
          for (let turn = 0; turn < 5 && microtaskGets.length < 2; turn += 1) {
            await new Promise((resolve) => setImmediate(resolve));
          }
          assert.strictEqual(microtaskGets.length, 2, "microtask unlock starts a new GET after the fulfilled owner releases");
          microtaskGets[1]([{ ...externallyUpdated }, { ...microtaskItem, name: "microtask fresh", requires_cutter: true }]);
          for (let turn = 0; turn < 5 && microtaskItem.name !== "microtask fresh"; turn += 1) {
            await new Promise((resolve) => setImmediate(resolve));
          }
          stopMicrotaskProbe();
          assert.strictEqual(microtaskItem.name, "microtask fresh");
          assert.strictEqual(microtaskItem.requires_cutter, true);

          // v10：共用展品仍會在每個點位列顯示，但資格控制項只屬於點位。
          const mapItem = {
            id: 1, name: "共用展品", bag_pct: 10, location_ids: [11, 12],
            type: "secondary", requires_two_players: true, requires_cutter: true,
          };
          const localDeleteItem = {
            id: 90, name: "本地刪除雙列", bag_pct: 10, location_ids: [11, 12],
            type: "secondary", requires_two_players: false, requires_cutter: false,
          };
          const externalDeleteItem = {
            id: 91, name: "外部刪除雙列", bag_pct: 10, location_ids: [11, 12],
            type: "secondary", requires_two_players: false, requires_cutter: false,
          };
          const locationA = {
            id: 11, name: "金庫 A", floor: "VAULT", x: null, y: null, show_on_map: false,
            requires_two_players: false, requires_cutter: false,
          };
          const locationB = {
            id: 12, name: "金庫 B", floor: "VAULT", x: null, y: null, show_on_map: false,
            requires_two_players: false, requires_cutter: false,
          };
          state.items = [mapItem, localDeleteItem, externalDeleteItem];
          state.locations = [locationA, locationB];
          state.activeRun = { id: 8, sightings: [] };
          context.App.api.getActiveRun = async () => ({ id: 8 });
          context.App.api.getRun = async () => state.activeRun;
          context.App.api.listLocations = async () => state.locations.map((location) => ({ ...location }));

          vm.runInContext(fs.readFileSync(mapPath, "utf8"), context);
          context.App.map.init();
          await document.getElementById("vault-panel-btn").dispatch("click");
          const sidebar = document.getElementById("sidebar-body");
          const pointGroups = findAll(sidebar, (node) => attrValue(node, "aria-label") === "點位取得資格");
          assert.strictEqual(pointGroups.length, 2, "each vault point owns one eligibility editor");
          assert.strictEqual(state.itemsByLocation(11).filter((item) => item.id === mapItem.id).length, 1);
          assert.strictEqual(state.itemsByLocation(12).filter((item) => item.id === mapItem.id).length, 1);
          const mapAddRows = findAll(sidebar, (node) => classNames(node).includes("item-row")
            && elementChildren(node).some((child) => child.placeholder === "新展品名稱"));
          assert(mapAddRows.length >= 2);
          assert(mapAddRows.every((row) => flagsIn(row).length === 0), "new item forms omit location-owned flags");

          const [mapTwo, mapCutter] = flagsIn(pointGroups[0]);
          const mapBodies = [];
          const mapUpdate = deferred();
          context.App.api.updateLocation = (_id, body) => { mapBodies.push(body); return mapUpdate.promise; };
          mapTwo.checked = true;
          const mapSaving = mapTwo.dispatch("change");
          assert.strictEqual(mapTwo.disabled, true);
          assert.strictEqual(mapCutter.disabled, true);
          state.emit("locations", state.locations);
          assert.strictEqual(mapTwo.checked, true, "pending point draft survives a catalog event");
          mapUpdate.resolve({ ...locationA, requires_two_players: true, requires_cutter: false });
          await mapSaving;
          assertFlagPayload(mapBodies[0], true, false);
          assert.strictEqual(state.locationById(11).requires_two_players, true);
          assert.strictEqual(mapTwo.checked, true);
          assert.strictEqual(mapCutter.checked, false);

          // A successful location PUT must remain visible even when the
          // best-effort active-run refresh fails afterwards.
          const getActiveRunBeforeMapRefreshFailure = context.App.api.getActiveRun;
          context.App.api.updateLocation = async (_id, body) => {
            mapBodies.push(body);
            return { ...state.locationById(11), ...body };
          };
          context.App.api.getActiveRun = async () => { throw new Error("active run unavailable"); };
          mapCutter.checked = true;
          await mapCutter.dispatch("change");
          assertFlagPayload(mapBodies[1], true, true);
          assert.strictEqual(state.locationById(11).requires_cutter, true);
          assert.strictEqual(mapCutter.checked, true, "refresh failure keeps persisted map draft");
          assert(toasts.some((toast) => toast.kind === "warning" && toast.message.includes("同步失敗")));
          context.App.api.getActiveRun = getActiveRunBeforeMapRefreshFailure;

              context.App.api.updateLocation = async (_id, body) => {
                mapBodies.push(body);
                throw new Error("offline");
              };
              mapCutter.checked = false;
              await mapCutter.dispatch("change");
              assertFlagPayload(mapBodies[2], true, false);
              assert.strictEqual(mapTwo.checked, true, "failed point update restores both values atomically");
              assert.strictEqual(mapCutter.checked, true);

          // Shared-pool row operations still cover both point rows after the
          // eligibility controls moved from item to location.
          const rowsNamed = (name) => findAll(sidebar, (node) => classNames(node).includes("item-row")
            && findAll(node, (child) => child.tag === "input" && child.type === "text" && child.value === name).length);
          const localDeleteRows = rowsNamed(localDeleteItem.name);
          assert.strictEqual(localDeleteRows.length, 2, "shared item still renders in both point rows");
          context.App.api.deleteItem = async () => {};
          const localDeleteButton = findAll(localDeleteRows[0], (node) => node.tag === "button" && node.title === "刪除展品")[0];
          await localDeleteButton.dispatch("click");
          assert(localDeleteRows.every((row) => !row.isConnected), "local delete removes both shared rows");
          assert.strictEqual(state.itemById(90), null);

          const externalDeleteRows = rowsNamed(externalDeleteItem.name);
          assert.strictEqual(externalDeleteRows.length, 2);
          context.App.api.listItems = async () => state.items.filter((item) => item.id !== 91).map((item) => ({ ...item }));
          await state.refreshItems();
          assert(externalDeleteRows.every((row) => !row.isConnected), "catalog deletion removes both shared rows");
          assert.strictEqual(state.itemById(91), null);

          // A double click on a shared-point add form must still issue one POST;
          // the form no longer carries item-level eligibility controls.
          const mapAdd = mapAddRows[0];
          const mapName = findAll(mapAdd, (node) => node.placeholder === "新展品名稱")[0];
          const mapAddButton = findAll(mapAdd, (node) => node.tag === "button" && node.textContent === "新增")[0];
          const mapCreateBodies = [];
          const mapCreate = deferred();
          context.App.api.createItem = (body) => { mapCreateBodies.push(body); return mapCreate.promise; };
          mapName.value = "地圖新增";
          const firstMapCreate = mapAddButton.dispatch("click");
          const duplicateMapCreate = mapAddButton.dispatch("click");
          assert.strictEqual(mapCreateBodies.length, 1, "map double click sends one POST");
          assert.strictEqual(mapAddButton.disabled, true);
          mapCreate.resolve({ ...mapCreateBodies[0], id: 50 });
          await Promise.all([firstMapCreate, duplicateMapCreate]);
          assert.strictEqual(Object.hasOwn(mapCreateBodies[0], "requires_two_players"), false);
          assert.strictEqual(Object.hasOwn(mapCreateBodies[0], "requires_cutter"), false);
          context.App.api.createItem = async () => { throw new Error("offline"); };
          mapName.value = "地圖失敗保留";
          await mapAddButton.dispatch("click");
          assert.strictEqual(mapName.value, "地圖失敗保留", "map create failure retains the draft input");

          // A location GET that started before a confirmed PUT cannot overwrite it.
          const currentA = state.locationById(11);
          const staleA = { ...currentA };
          const locationGets = [];
          context.App.api.listLocations = () => new Promise((resolve) => locationGets.push(resolve));
          const locationCatalog = state.refreshLocations();
          state.upsertLocation({ ...currentA, requires_two_players: false, requires_cutter: true });
          locationGets[0]([staleA, { ...locationB }]);
          for (let turn = 0; turn < 5 && locationGets.length < 2; turn += 1) {
            await new Promise((resolve) => setImmediate(resolve));
          }
          assert.strictEqual(locationGets.length, 2, "location epoch mismatch schedules one follow-up GET");
          locationGets[1](state.locations.map((location) => ({ ...location })));
          await locationCatalog;
          assert.strictEqual(state.locationById(11), currentA, "location refresh reconciles in place");
          assert.strictEqual(currentA.requires_two_players, false);
          assert.strictEqual(currentA.requires_cutter, true);

          // 統計頁以點位摘要呈現資格；同一個原子 payload 也由點位卡片送出。
          context.App.api.statsItems = async () => [{
            item_id: 1, name: "共用展品", location_ids: [11, 12], location_names: ["金庫 A", "金庫 B"],
            location_eligibility: [
              { location_id: 11, name: "金庫 A", requires_two_players: false, requires_cutter: true },
              { location_id: 12, name: "金庫 B", requires_two_players: false, requires_cutter: false },
            ],
            bag_pct: 10, sighting_count: 0, requested_count: 0,
            price_min: null, price_avg: null, price_max: null, cp_value: null, cp_min: null, cp_max: null,
          }];
          context.App.api.statsLocations = async () => state.locations.map((location) => ({
            location_id: location.id, name: location.name, floor: location.floor,
            requires_two_players: location.requires_two_players, requires_cutter: location.requires_cutter,
            items: location.id === 11 ? [{ name: "共用展品", sighting_count: 0 }] : [],
          }));
          context.App.api.listRuns = async () => [];
          vm.runInContext(fs.readFileSync(statsPath, "utf8"), context);
          context.App.stats.init();
          await context.App.stats.activate();
          const statsRoot = document.getElementById("stats-content");
          assert(findAll(statsRoot, (node) => node.tag === "th" && node.textContent.startsWith("點位資格")).length === 1);
          const initialStatsRow = findAll(statsRoot, (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "1")[0];
          assert(elementChildren(initialStatsRow)[3].textContent.includes("金庫 A"), "initial stats response is normalized with location eligibility text");

          // A location catalog event during activate must invalidate the
          // location snapshot too.  The response that started first (or the
          // response that resolves first) cannot restore stale point flags.
          const locationLoads = [];
          context.App.api.statsLocations = () => new Promise((resolve) => locationLoads.push(resolve));
          const staleLocationActivation = context.App.stats.activate();
          const currentLocationActivation = context.App.stats.activate();
          for (let turn = 0; turn < 5 && locationLoads.length < 2; turn += 1) {
            await new Promise((resolve) => setImmediate(resolve));
          }
          assert.strictEqual(locationLoads.length, 2, "overlapping activate calls issue two location snapshots");
          state.upsertLocation({ ...state.locationById(11), requires_cutter: false });
          const staleLocationStats = state.locations.map((location) => ({
            location_id: location.id, name: location.name, floor: location.floor,
            requires_two_players: location.id === 11 ? true : !!location.requires_two_players,
            requires_cutter: location.id === 11 ? true : !!location.requires_cutter,
            items: [],
          }));
          locationLoads[1](staleLocationStats);
          await currentLocationActivation;
          const locationGroupsAfterCurrent = findAll(statsRoot, (node) => attrValue(node, "role") === "group");
          const [, currentLocationCutter] = flagsIn(locationGroupsAfterCurrent[0]);
          assert.strictEqual(currentLocationCutter.checked, false, "location event reconciles current flags after activate");
          locationLoads[0](staleLocationStats);
          await staleLocationActivation;
          const locationGroupsAfterStale = findAll(statsRoot, (node) => attrValue(node, "role") === "group");
          const [, afterStaleLocationCutter] = flagsIn(locationGroupsAfterStale[0]);
          assert.strictEqual(afterStaleLocationCutter.checked, false, "stale location response cannot overwrite current flags");
          context.App.api.statsLocations = async () => state.locations.map((location) => ({
            location_id: location.id, name: location.name, floor: location.floor,
            requires_two_players: location.requires_two_players, requires_cutter: location.requires_cutter,
            items: location.id === 11 ? [{ name: "共用展品", sighting_count: 0 }] : [],
          }));

          // Overlapping stats activations keep the newest response and retain
          // the existing row node when the catalog changes during loading.
          const statsLoads = [];
          context.App.api.statsItems = () => new Promise((resolve) => statsLoads.push(resolve));
          const staleActivation = context.App.stats.activate();
          const currentActivation = context.App.stats.activate();
          for (let turn = 0; turn < 5 && statsLoads.length < 2; turn += 1) {
            await new Promise((resolve) => setImmediate(resolve));
          }
          assert.strictEqual(statsLoads.length, 2, "overlapping activate calls issue two snapshots");
          state.upsertItem({ ...mapItem, name: "最新展品", location_ids: [11, 12] });
          statsLoads[1]([{
            item_id: 1, name: "舊快照", location_ids: [11, 12],
            location_eligibility: [
              { location_id: 11, name: "金庫 A", requires_two_players: false, requires_cutter: true },
              { location_id: 12, name: "金庫 B", requires_two_players: false, requires_cutter: false },
            ], bag_pct: 10, sighting_count: 0, requested_count: 0,
            price_min: null, price_avg: null, price_max: null,
            cp_value: null, cp_min: null, cp_max: null,
          }]);
          await currentActivation;
          const currentStatsRoot = document.getElementById("stats-content");
          const currentStatsRow = findAll(currentStatsRoot, (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "1")[0];
          assert.strictEqual(elementChildren(currentStatsRow)[0].textContent, "最新展品", "catalog event wins over stats response");
          statsLoads[0]([{ item_id: 1, name: "最舊快照", location_ids: [], location_eligibility: [], bag_pct: 10,
            sighting_count: 0, requested_count: 0, price_min: null, price_avg: null, price_max: null,
            cp_value: null, cp_min: null, cp_max: null }]);
          await staleActivation;
          const afterStaleStatsRow = findAll(document.getElementById("stats-content"), (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "1")[0];
          assertSameNode(afterStaleStatsRow, currentStatsRow, "stale activation preserves row identity");
          assert.strictEqual(elementChildren(afterStaleStatsRow)[0].textContent, "最新展品");

          const statsGroups = findAll(statsRoot, (node) => attrValue(node, "role") === "group");
          assert.strictEqual(statsGroups.length, 2, "each location card exposes its eligibility editor");
          const statsGroup = statsGroups[0];
          const [statsTwo, statsCutter] = flagsIn(statsGroup);
          const statsBodies = [];
              context.App.api.updateLocation = async (id, body) => {
                statsBodies.push(body);
                return { ...state.locationById(id), ...body };
              };
              statsCutter.checked = true;
              statsTwo.checked = true;
          await statsTwo.dispatch("change");
          assertFlagPayload(statsBodies[0], true, true);
          assert.strictEqual(state.locationById(11).requires_two_players, true);
          assert.strictEqual(state.locationById(11).requires_cutter, true);

          // The two UI entry points share one location pending lock.  A stats
          // save disables the map editor and an in-flight catalog event cannot
          // replace its draft or let a stale whole-object PUT through.
          const crossEditorUpdate = deferred();
          context.App.api.updateLocation = (_id, body) => {
            statsBodies.push(body);
            return crossEditorUpdate.promise;
          };
          statsCutter.checked = false;
          const crossEditorSave = statsCutter.dispatch("change");
          assert.strictEqual(mapTwo.disabled, true, "stats pending locks map two-player control");
          assert.strictEqual(mapCutter.disabled, true, "stats pending locks map cutter control");
          state.emit("locations", state.locations);
          assert.strictEqual(statsCutter.checked, false, "stats draft survives catalog event");
          const getActiveRunBeforeStatsRefreshFailure = context.App.api.getActiveRun;
          context.App.api.getActiveRun = async () => { throw new Error("active run unavailable"); };
          crossEditorUpdate.resolve({ ...state.locationById(11), requires_two_players: true, requires_cutter: false });
          await crossEditorSave;
          assertFlagPayload(statsBodies[1], true, false);
          assert.strictEqual(state.locationById(11).requires_cutter, false);
          assert.strictEqual(mapCutter.checked, false, "map control receives stats server truth");
          assert(toasts.some((toast) => toast.kind === "warning" && toast.message.includes("同步失敗")));
          context.App.api.getActiveRun = getActiveRunBeforeStatsRefreshFailure;

          // Read-only catalog reconciliation keeps the existing row node and
          // restores sorting by the live point-eligibility text.
          state.upsertItem({ id: 92, name: "排序用展品", bag_pct: 10, location_ids: [12], type: "secondary", requires_two_players: false, requires_cutter: false });
          const eligibilityHeader = findAll(statsRoot, (node) => node.tag === "th" && node.textContent.startsWith("點位資格"))[0];
          await eligibilityHeader.dispatch("click");
          const readOnlyRow = findAll(statsRoot, (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "1")[0];
          const sortedIdsBeforeCatalog = findAll(statsRoot, (node) => node.tag === "tr")
            .slice(1).map((row) => attrValue(row, "data-item-id"));
          assert(sortedIdsBeforeCatalog.indexOf("1") < sortedIdsBeforeCatalog.indexOf("92"));
          state.upsertLocation({ ...state.locationById(11), requires_cutter: false });
          const afterCatalogRow = findAll(statsRoot, (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "1")[0];
          assertSameNode(afterCatalogRow, readOnlyRow, "catalog update preserves read-only row identity");
          const sortedIdsAfterCatalog = findAll(statsRoot, (node) => node.tag === "tr")
            .slice(1).map((row) => attrValue(row, "data-item-id"));
          assert(sortedIdsAfterCatalog.indexOf("1") < sortedIdsAfterCatalog.indexOf("92"), "active point-eligibility sort survives catalog update");

          const editButton = findAll(statsRoot, (node) => node.tag === "button" && node.textContent === "編輯模式")[0];
          await editButton.dispatch("click");
          const statsAdd = findAll(statsRoot, (node) => classNames(node).includes("item-row")
            && elementChildren(node).some((child) => child.placeholder === "展品名稱"))[0];
          assert.strictEqual(flagsIn(statsAdd).length, 0, "stats item form omits point-owned flags");
          const statsName = findAll(statsAdd, (node) => node.placeholder === "展品名稱")[0];
          const statsType = findAll(statsAdd, (node) => node.tag === "select")[0];
          statsType.value = "secondary";
              const statsAddButton = findAll(statsAdd, (node) => node.tag === "button" && node.textContent === "新增展品")[0];
              const statsCreateBodies = [];
              const statsCreate = deferred();
              context.App.api.createItem = (body) => {
                statsCreateBodies.push(body);
                return statsCreate.promise;
              };
              statsName.value = "統計雙擊";
              const firstStatsCreate = statsAddButton.dispatch("click");
              const duplicateStatsCreate = statsAddButton.dispatch("click");
              assert.strictEqual(statsCreateBodies.length, 1, "stats double click sends one POST");
              assert.strictEqual(statsAddButton.disabled, true);
              statsCreate.resolve({ ...statsCreateBodies[0], id: 51 });
              await Promise.all([firstStatsCreate, duplicateStatsCreate]);
              assert.strictEqual(Object.hasOwn(statsCreateBodies[0], "requires_two_players"), false);
              assert.strictEqual(Object.hasOwn(statsCreateBodies[0], "requires_cutter"), false);
              const secondaryRow = findAll(statsRoot, (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "51")[0];
              assert(secondaryRow, "external secondary item appears in stats table");
              assert.strictEqual(elementChildren(secondaryRow)[4].textContent, "0", "new secondary row starts with zero stats");
              context.App.api.createItem = async () => { throw new Error("offline"); };
              statsName.value = "統計失敗保留";
              await statsAddButton.dispatch("click");
              assert.strictEqual(statsName.value, "統計失敗保留", "stats create failure retains the draft input");

              // A live secondary row can be promoted to primary or deleted
              // without a full stats reload.
              state.upsertItem({ ...state.itemById(51), type: "primary" });
              assert.strictEqual(state.itemById(51).type, "primary");
              assert.strictEqual(findAll(statsRoot, (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "51").length, 0, "primary conversion removes stats row");
              context.App.api.createItem = async (body) => ({ ...body, id: 52 });
              statsName.value = "統計刪除";
              await statsAddButton.dispatch("click");
              const deletableStatsRow = findAll(statsRoot, (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "52")[0];
              assert(deletableStatsRow);
              context.App.api.deleteItem = async () => {};
              const statsDeleteButton = findAll(deletableStatsRow, (node) => node.tag === "button" && node.title === "刪除展品")[0];
              await statsDeleteButton.dispatch("click");
              assert.strictEqual(findAll(statsRoot, (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "52").length, 0, "external delete removes stats row");

              // In edit mode, a catalog echo must update an unfocused input but
              // never overwrite text the user is actively editing.
              const editRowOne = findAll(statsRoot, (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "1")[0];
              const editNameOne = findAll(editRowOne, (node) => node.tag === "input" && node.type === "text")[0];
              editNameOne.focus();
              editNameOne.value = "使用者草稿";
              state.upsertItem({ ...state.itemById(1), name: "外部同步名稱" });
              assert.strictEqual(editNameOne.value, "使用者草稿", "focused edit input keeps the local draft");
              document.activeElement = null;
              state.upsertItem({ ...state.itemById(1), name: "外部同步名稱 2" });
              assert.strictEqual(editNameOne.value, "外部同步名稱 2", "unfocused edit input follows catalog truth");

              // 場次明細排序／顯示使用有效點位資格：已知位置取該點位，候選點位混合
          // 則標為待判定，絕不回頭套用展品的 legacy flags。
          vm.runInContext(fs.readFileSync(runsPath, "utf8"), context);
          state.upsertLocation({ ...locationA, requires_two_players: true, requires_cutter: true });
          state.upsertLocation({ ...locationB, requires_two_players: false, requires_cutter: false });
          const knownLocation = {
            uid: "known", location_id: 11, candidate_location_ids: [11, 12],
            item_requires_two_players: false, item_requires_cutter: false,
            eligibility_requires_two_players: false, eligibility_requires_cutter: false,
            location_eligibility_unresolved: false,
          };
          const mixedCandidates = {
            uid: "mixed", location_id: null, candidate_location_ids: [11, 12],
            item_requires_two_players: false, item_requires_cutter: false,
            eligibility_requires_two_players: false, eligibility_requires_cutter: false,
            location_eligibility_unresolved: false,
          };
          const effectiveRows = context.App.runs.sortedSightings(
            [knownLocation, mixedCandidates], { key: null, direction: 0 },
          );
          const knownEffective = effectiveRows.find((row) => row.uid === "known");
          const mixedEffective = effectiveRows.find((row) => row.uid === "mixed");
          assert.strictEqual(knownEffective.eligibility_requires_two_players, true);
          assert.strictEqual(knownEffective.eligibility_requires_cutter, true);
          assert.strictEqual(mixedEffective.eligibility_requires_two_players, null);
          assert.strictEqual(mixedEffective.eligibility_requires_cutter, null);
          assert.strictEqual(mixedEffective.location_eligibility_unresolved, true);

          // A history row with a real item_id must follow the live item pool,
          // not stale fetch-time candidate/effective fields.  An empty current
          // pool is the only explicit legacy-item fallback.
          const liveMixed = { ...mixedCandidates, item_id: 1 };
          const liveMixedEffective = context.App.runs.sortedSightings(
            [liveMixed], { key: null, direction: 0 },
          )[0];
          assert.strictEqual(liveMixedEffective.eligibility_source, "mixed_candidates");
          assert.strictEqual(liveMixedEffective.eligibility_requires_two_players, null);
          const currentItemBeforeLegacy = state.itemById(1);
          state.upsertItem({ ...currentItemBeforeLegacy, location_ids: [], requires_two_players: true, requires_cutter: true });
          const legacyEffective = context.App.runs.sortedSightings(
            [{ ...liveMixed, eligibility_requires_two_players: false, eligibility_requires_cutter: false }],
            { key: null, direction: 0 },
          )[0];
          assert.strictEqual(legacyEffective.eligibility_source, "legacy_item");
          assert.strictEqual(legacyEffective.eligibility_requires_two_players, true);
          assert.strictEqual(legacyEffective.eligibility_requires_cutter, true);
          assert(toasts.some((toast) => toast.kind === "error"), "failures should surface a toast");
        })().catch((error) => {
          console.error(error);
          process.exitCode = 1;
        });
        """
    )
    script_file = tmp_path / "item_flags_ui_contract.js"
    script_file.write_text(script, encoding="utf-8")
    completed = subprocess.run(
        ["node", "--max-old-space-size=64", str(script_file), str(state_js), str(map_js), str(stats_js), str(runs_js)],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
