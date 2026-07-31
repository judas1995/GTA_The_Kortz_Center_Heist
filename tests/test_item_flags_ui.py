"""Node DOM regressions for the item eligibility flags UI/state flow."""

from pathlib import Path
import subprocess
import textwrap


def test_item_flags_ui_state_map_and_stats_contract(tmp_path):
    root = Path(__file__).resolve().parents[1]
    state_js = root / "app" / "static" / "js" / "state.js"
    map_js = root / "app" / "static" / "js" / "map.js"
    stats_js = root / "app" / "static" / "js" / "stats.js"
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
        const [statePath, mapPath, statsPath] = process.argv.slice(-3);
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

          // state.js: same-id reconcile keeps identity, flags are dynamic view fields,
          // and the source/persisted sighting payload is not mutated with them.
          const persistedSighting = { uid: "s-1", item_id: 1, raw_text: "原始" };
          const liveSighting = { ...persistedSighting, item_name: "舊名", item_bag_pct: 10,
            candidate_location_ids: [], item_requires_two_players: false, item_requires_cutter: false };
          const oldItem = { id: 1, name: "舊名", bag_pct: 10, location_ids: [], requires_two_players: false, requires_cutter: false };
          state.items = [oldItem];
          state.activeRun = { id: 8, sightings: [liveSighting] };
          const merged = state.upsertItem({ ...oldItem, requires_two_players: true, requires_cutter: true });
          assert.strictEqual(merged, oldItem, "same id must retain the item object");
          assert.strictEqual(liveSighting.item_requires_two_players, true);
          assert.strictEqual(liveSighting.item_requires_cutter, true);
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

          // map.js: two visible rows for one shared-pool item stay in sync; create and
          // edit bodies always contain both flags, including defaults and atomic failure.
          const mapItem = { id: 1, name: "共用展品", bag_pct: 10, location_ids: [11, 12], type: "secondary", requires_two_players: false, requires_cutter: false };
          const localDeleteMapItem = { id: 90, name: "本地刪除雙列", bag_pct: 10, location_ids: [11, 12], type: "secondary", requires_two_players: false, requires_cutter: false };
          const externalDeleteMapItem = { id: 91, name: "外部刪除雙列", bag_pct: 10, location_ids: [11, 12], type: "secondary", requires_two_players: false, requires_cutter: false };
          state.items = [mapItem, localDeleteMapItem, externalDeleteMapItem];
          state.locations = [
            { id: 11, name: "金庫 A", floor: "VAULT", x: null, y: null, show_on_map: false },
            { id: 12, name: "金庫 B", floor: "VAULT", x: null, y: null, show_on_map: false },
          ];
          vm.runInContext(fs.readFileSync(mapPath, "utf8"), context);
          context.App.map.init();
          await document.getElementById("vault-panel-btn").dispatch("click");
          const sidebar = document.getElementById("sidebar-body");
          const flagRows = findAll(sidebar, (node) => classNames(node).includes("item-row") && flagsIn(node).length === 2);
          const itemRowsNamed = (name) => flagRows.filter((row) => findAll(row, (node) => node.tag === "input" && node.type === "text" && node.value === name).length);
          const existingRows = itemRowsNamed(mapItem.name);
          const addRows = flagRows.filter((row) => findAll(row, (node) => node.placeholder === "新展品名稱").length);
          assert.strictEqual(existingRows.length, 2, "shared item should render in both vault rows");
          const [mapTwo, mapCutter] = flagsIn(existingRows[0]);
          const [otherMapTwo, otherMapCutter] = flagsIn(existingRows[1]);
          assert.strictEqual(mapTwo.checked, false);
          assert.strictEqual(mapCutter.checked, false);
          const mapBodies = [];
          const mapUpdate = deferred();
          context.App.api.updateItem = (_id, body) => { mapBodies.push(body); return mapUpdate.promise; };
          mapTwo.checked = true;
          const mapSaving = mapTwo.dispatch("change");
          assert.strictEqual(mapTwo.disabled, true);
          assert.strictEqual(mapCutter.disabled, true);
          assert.strictEqual(otherMapTwo.disabled, true, "global pending locks the other map row");
          assert.strictEqual(otherMapCutter.disabled, true, "global pending locks the other map row");
          state.emit("items", state.items); // old catalog/state event while the editor is pending
          assert.strictEqual(mapTwo.checked, true, "pending map editor must retain the user choice");
          mapUpdate.resolve({ ...mapItem, requires_two_players: true, requires_cutter: true });
          await mapSaving;
          assertFlagPayload(mapBodies[0], true, false);
          assert.strictEqual(mapTwo.checked, true);
          assert.strictEqual(mapCutter.checked, true, "server truth updates the initiating row");
          assert.strictEqual(otherMapTwo.checked, true);
          assert.strictEqual(otherMapCutter.checked, true, "server truth updates the other shared-pool row");
          assert.strictEqual(otherMapTwo.disabled, false);
          assert.strictEqual(otherMapCutter.disabled, false);
          context.App.api.updateItem = async (_id, body) => { mapBodies.push(body); throw new Error("offline"); };
          mapCutter.checked = false;
          await mapCutter.dispatch("change");
          assertFlagPayload(mapBodies[1], true, false);
          assert.strictEqual(mapTwo.checked, true, "failed map update reverts both values atomically");
          assert.strictEqual(mapCutter.checked, true);

          const localDeleteRows = itemRowsNamed(localDeleteMapItem.name);
          assert.strictEqual(localDeleteRows.length, 2);
          context.App.api.deleteItem = async () => {};
          const localDeleteButton = findAll(localDeleteRows[0], (node) => node.tag === "button" && node.title === "刪除展品")[0];
          await localDeleteButton.dispatch("click");
          assert(localDeleteRows.every((row) => !row.isConnected), "local delete removes every shared-pool row for the id");
          assert.strictEqual(state.itemById(90), null);

          const externalDeleteRows = itemRowsNamed(externalDeleteMapItem.name);
          assert.strictEqual(externalDeleteRows.length, 2);
          context.App.api.listItems = async () => state.items.filter((item) => item.id !== 91).map((item) => ({ ...item }));
          await state.refreshItems();
          assert(externalDeleteRows.every((row) => !row.isConnected), "external catalog delete removes every shared-pool row for the id");
          assert.strictEqual(state.itemById(91), null);

          const addRow = addRows[0];
          const [newMapTwo, newMapCutter] = flagsIn(addRow);
          assert.strictEqual(newMapTwo.checked, false, "new map item defaults to unchecked");
          assert.strictEqual(newMapCutter.checked, false, "new map item defaults to unchecked");
          const mapName = findAll(addRow, (node) => node.placeholder === "新展品名稱")[0];
          const mapAddButton = findAll(addRow, (node) => node.tag === "button" && node.textContent === "新增")[0];
          const mapCreateBodies = [];
          const mapCreate = deferred();
          context.App.api.createItem = (body) => { mapCreateBodies.push(body); return mapCreate.promise; };
          mapName.value = "地圖新增";
          newMapTwo.checked = true;
          newMapCutter.checked = true;
          const firstMapCreate = mapAddButton.dispatch("click");
          const duplicateMapCreate = mapAddButton.dispatch("click");
          assert.strictEqual(mapCreateBodies.length, 1, "map double click sends one POST");
          assert.strictEqual(mapName.disabled, true);
          assert.strictEqual(newMapTwo.disabled, true);
          assert.strictEqual(newMapCutter.disabled, true);
          assert.strictEqual(mapAddButton.disabled, true);
          mapCreate.resolve({ ...mapCreateBodies[0], id: 2 });
          await Promise.all([firstMapCreate, duplicateMapCreate]);
          assert.strictEqual(mapCreateBodies[0].requires_two_players, true);
          assert.strictEqual(mapCreateBodies[0].requires_cutter, true);
          assert.strictEqual(newMapTwo.checked, false, "successful map create resets flags");
          assert.strictEqual(newMapCutter.checked, false, "successful map create resets flags");
          assert.strictEqual(mapName.disabled, false);
          assert.strictEqual(mapAddButton.disabled, false);

          context.App.api.createItem = async (body) => { mapCreateBodies.push(body); throw new Error("offline"); };
          mapName.value = "地圖失敗草稿";
          newMapTwo.checked = false;
          newMapCutter.checked = true;
          await mapAddButton.dispatch("click");
          assert.strictEqual(mapName.value, "地圖失敗草稿", "failed map create retains draft");
          assert.strictEqual(newMapTwo.checked, false);
          assert.strictEqual(newMapCutter.checked, true);
          assert.strictEqual(mapAddButton.disabled, false);

          // stats.js: overlapping activations and catalog events cannot let an old
          // stats snapshot overwrite newer item-master truth.
          const statsItem = state.upsertItem({ ...mapItem, name: "B item", location_ids: [], requires_two_players: true, requires_cutter: false });
          const secondStatsItem = state.upsertItem({ ...state.itemById(2), name: "A item" });
          const statsRow = {
            item_id: 1, name: "B item", location_ids: [], location_names: [], bag_pct: 10,
            requires_two_players: true, requires_cutter: false, sighting_count: 0, requested_count: 0,
            price_min: null, price_avg: null, price_max: null, cp_value: null, cp_min: null, cp_max: null,
          };
          const statsRow2 = {
            item_id: 2, name: "A item", location_ids: [11], location_names: ["北翼"], bag_pct: 20,
            requires_two_players: true, requires_cutter: true, sighting_count: 0, requested_count: 0,
            price_min: null, price_avg: null, price_max: null, cp_value: null, cp_min: null, cp_max: null,
          };
          const statsItemLoads = [];
          context.App.api.statsItems = () => new Promise((resolve) => statsItemLoads.push(resolve));
          context.App.api.statsLocations = async () => [];
          context.App.api.listRuns = async () => [];
          vm.runInContext(fs.readFileSync(statsPath, "utf8"), context);
          context.App.stats.init();
          const staleActivation = context.App.stats.activate();
          const currentActivation = context.App.stats.activate();
          state.upsertItem({ ...statsItem, name: "C during load", requires_two_players: false, requires_cutter: true });
          statsItemLoads[1]([statsRow, statsRow2]);
          await currentActivation;
          let readonly = findAll(document.getElementById("stats-content"), (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "1")[0];
          let readonlyCells = elementChildren(readonly);
          assert.strictEqual(readonlyCells[0].textContent, "C during load", "catalog event during load wins over stats snapshot");
          assert.strictEqual(readonlyCells[3].textContent, "否");
          assert.strictEqual(readonlyCells[4].textContent, "是");
          statsItemLoads[0]([{ ...statsRow, name: "old activation", requires_two_players: true, requires_cutter: false }, statsRow2]);
          await staleActivation;
          readonlyCells = elementChildren(readonly);
          assert.strictEqual(readonlyCells[0].textContent, "C during load", "older activation cannot overwrite the current render");
          assert.strictEqual(readonlyCells[3].textContent, "否");
          assert.strictEqual(readonlyCells[4].textContent, "是");

          // Read-only catalog updates mutate/move existing rows to preserve node
          // identity while keeping the active name/flag sort order coherent.
          state.upsertItem({ ...state.itemById(1), name: "D sync", requires_two_players: true, requires_cutter: false });
          const readonlyAfterCatalog = findAll(document.getElementById("stats-content"), (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "1")[0];
          assertSameNode(readonlyAfterCatalog, readonly, "read-only catalog sync keeps the row node");
          readonlyCells = elementChildren(readonly);
          assert.strictEqual(readonlyCells[0].textContent, "D sync");
          assert.strictEqual(readonlyCells[3].textContent, "是");
          assert.strictEqual(readonlyCells[4].textContent, "否");

          const statsRoot = document.getElementById("stats-content");
          const renderedItemIds = () => findAll(statsRoot, (node) => node.tag === "tr" && attrValue(node, "data-item-id") !== undefined)
            .map((node) => Number(attrValue(node, "data-item-id")));
          const expectedNameIds = () => state.items.filter((item) => item.type === "secondary")
            .slice().sort((a, b) => a.name.localeCompare(b.name)).map((item) => item.id);
          state.upsertItem({ id: 70, name: "C item", bag_pct: 30, location_ids: [], type: "secondary", requires_two_players: false, requires_cutter: true });
          assert.strictEqual(renderedItemIds().join(","), expectedNameIds().join(","), "new catalog row is inserted in name sort order");

          const flagHeader = findAll(statsRoot, (node) => node.tag === "th" && node.textContent.startsWith("雙人才能搶"))[0];
          await flagHeader.dispatch("click");
          assert(findAll(statsRoot, (node) => node.tag === "th" && node.textContent === "雙人才能搶 ▲").length, "active flag header remains consistent");
          const flagsAreSorted = () => renderedItemIds().map((id) => Number(!!state.itemById(id).requires_two_players)).join("");
          assert.strictEqual(flagsAreSorted(), "011", "flag sort initially orders false before true");
          readonly = findAll(statsRoot, (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "1")[0];
          state.upsertItem({ ...state.itemById(1), requires_two_players: false, requires_cutter: true });
          assertSameNode(findAll(statsRoot, (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "1")[0], readonly, "flag-sort reconciliation moves rather than rebuilds a row");
          assert.strictEqual(flagsAreSorted(), "001", "changed flag reorders existing rows");
          state.upsertItem({ id: 71, name: "E item", bag_pct: 15, location_ids: [], type: "secondary", requires_two_players: false, requires_cutter: false });
          assert(findAll(statsRoot, (node) => attrValue(node, "data-item-id") === "71").length, "new flag-sorted row is rendered");
          assert.strictEqual(flagsAreSorted(), "0001", "new row follows the active flag sort");

          const readonlyBeforePendingSort = findAll(statsRoot, (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "1")[0];
          const pendingSortUpdate = deferred();
          context.App.api.updateItem = () => pendingSortUpdate.promise;
          mapTwo.checked = true;
          const pendingSortSave = mapTwo.dispatch("change");
          pendingSortUpdate.resolve({ ...state.itemById(1), requires_two_players: true, requires_cutter: true });
          await pendingSortSave;
          assertSameNode(findAll(statsRoot, (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "1")[0], readonlyBeforePendingSort, "pending settle keeps the read-only row node");
          assert.strictEqual(flagsAreSorted(), "0011", "pending server truth restores the active flag sort");
          assert.strictEqual(elementChildren(readonlyBeforePendingSort)[3].textContent, "是");
          state.upsertItem({ ...state.itemById(1), requires_two_players: false, requires_cutter: true });
          assert.strictEqual(flagsAreSorted(), "0001");

          const editButton = findAll(document.getElementById("stats-content"), (node) => node.tag === "button" && node.textContent === "編輯模式")[0];
          await editButton.dispatch("click");
          let editable = findAll(document.getElementById("stats-content"), (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "1")[0];
          let [statsTwo, statsCutter] = flagsIn(editable);
          const statsBodies = [];
          const statsUpdate = deferred();
          context.App.api.updateItem = (_id, body) => { statsBodies.push(body); return statsUpdate.promise; };
          statsTwo.checked = true;
          statsTwo.focus();
          const statsSaving = statsTwo.dispatch("change");
          assert.strictEqual(statsTwo.disabled, true);
          assert.strictEqual(statsCutter.disabled, true);
          assert.strictEqual(mapTwo.disabled, true, "stats pending locks map row one");
          assert.strictEqual(otherMapTwo.disabled, true, "stats pending locks map row two");
          state.emit("items", state.items);
          assert.strictEqual(statsTwo.checked, true, "pending stats draft survives old catalog event");
          statsUpdate.resolve({ ...statsItem, requires_two_players: true, requires_cutter: false });
          await statsSaving;
          assertFlagPayload(statsBodies[0], true, true);
          assert.strictEqual(state.itemById(1).requires_cutter, false, "stats PUT uses server truth globally");
          assert.strictEqual(editable.isConnected, true, "flag success keeps the stats row connected");
          assert.strictEqual(statsTwo.isConnected, true, "flag success keeps the focused checkbox connected");
          assertSameNode(document.activeElement, statsTwo, "flag success restores checkbox focus");
          assert.strictEqual(mapCutter.checked, false, "settle syncs server truth back to map");
          editable = findAll(document.getElementById("stats-content"), (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "1")[0];
          [statsTwo, statsCutter] = flagsIn(editable);
          context.App.api.updateItem = async (_id, body) => { statsBodies.push(body); throw new Error("offline"); };
          statsCutter.checked = true;
          await statsCutter.dispatch("change");
          assertFlagPayload(statsBodies[1], true, true);
          assert.strictEqual(statsTwo.checked, true, "failed stats update reverts both values atomically");
          assert.strictEqual(statsCutter.checked, false);

          // The reverse direction uses the same lock: a map edit disables stats and
          // stats receives the map server truth in-place when pending settles.
          const mapAfterStatsUpdate = deferred();
          context.App.api.updateItem = (_id, body) => { mapBodies.push(body); return mapAfterStatsUpdate.promise; };
          mapCutter.checked = true;
          const mapSavingWithStatsOpen = mapCutter.dispatch("change");
          assert.strictEqual(statsTwo.disabled, true, "map pending locks stats checkbox one");
          assert.strictEqual(statsCutter.disabled, true, "map pending locks stats checkbox two");
          mapAfterStatsUpdate.resolve({ ...state.itemById(1), requires_two_players: false, requires_cutter: true });
          await mapSavingWithStatsOpen;
          assert.strictEqual(statsTwo.checked, false);
          assert.strictEqual(statsCutter.checked, true);
          assertSameNode(findAll(document.getElementById("stats-content"), (node) => node.tag === "tr" && attrValue(node, "data-item-id") === "1")[0], editable);

          // External item master changes update the active editor in place. A new
          // secondary gets a zero-stat row; primary/deleted items are removed.
          statsCutter.focus();
          state.upsertItem({ ...state.itemById(1), name: "跨入口即時", bag_pct: 25, requires_two_players: true, requires_cutter: false });
          const editableName = findAll(editable, (node) => node.tag === "input" && node.type === "text")[0];
          assert.strictEqual(editableName.value, "跨入口即時");
          assertSameNode(document.activeElement, statsCutter, "external catalog sync preserves checkbox focus");
          assert.strictEqual(statsCutter.isConnected, true);
          const externalItem = state.upsertItem({ id: 77, name: "外部新增", bag_pct: 30, location_ids: [], type: "secondary", requires_two_players: false, requires_cutter: true });
          assert(findAll(document.getElementById("stats-content"), (node) => attrValue(node, "data-item-id") === "77").length, "external secondary gets zero-stat row");
          state.upsertItem({ ...externalItem, type: "primary" });
          assert.strictEqual(findAll(document.getElementById("stats-content"), (node) => attrValue(node, "data-item-id") === "77").length, 0, "primary item is removed");
          state.upsertItem({ id: 78, name: "待刪除", bag_pct: 10, location_ids: [], type: "secondary", requires_two_players: false, requires_cutter: false });
          state.removeItem(78);
          assert.strictEqual(findAll(document.getElementById("stats-content"), (node) => attrValue(node, "data-item-id") === "78").length, 0, "deleted item is removed");

          const statsAdd = findAll(document.getElementById("stats-content"), (node) => classNames(node).includes("item-row") && findAll(node, (child) => child.placeholder === "展品名稱").length)[0];
          const [newStatsTwo, newStatsCutter] = flagsIn(statsAdd);
          assert.strictEqual(newStatsTwo.checked, false, "new stats item defaults to unchecked");
          assert.strictEqual(newStatsCutter.checked, false, "new stats item defaults to unchecked");
          const statsName = findAll(statsAdd, (node) => node.placeholder === "展品名稱")[0];
          const statsAddButton = findAll(statsAdd, (node) => node.tag === "button" && node.textContent === "新增展品")[0];
          const statsCreateBodies = [];
          const statsCreate = deferred();
          context.App.api.createItem = (body) => { statsCreateBodies.push(body); return statsCreate.promise; };
          statsName.value = "統計新增";
          newStatsTwo.checked = true;
          newStatsCutter.checked = false;
          const firstStatsCreate = statsAddButton.dispatch("click");
          const duplicateStatsCreate = statsAddButton.dispatch("click");
          assert.strictEqual(statsCreateBodies.length, 1, "stats double click sends one POST");
          assert.strictEqual(statsName.disabled, true);
          assert.strictEqual(newStatsTwo.disabled, true);
          assert.strictEqual(newStatsCutter.disabled, true);
          assert.strictEqual(statsAddButton.disabled, true);
          statsCreate.resolve({ ...statsCreateBodies[0], id: 6 });
          await Promise.all([firstStatsCreate, duplicateStatsCreate]);
          assert.strictEqual(statsCreateBodies[0].requires_two_players, true);
          assert.strictEqual(statsCreateBodies[0].requires_cutter, false);
          assert.strictEqual(newStatsTwo.checked, false, "successful stats create resets flags");
          assert.strictEqual(newStatsCutter.checked, false, "successful stats create resets flags");
          assert.strictEqual(statsName.disabled, false);
          assert.strictEqual(statsAddButton.disabled, false);

          context.App.api.createItem = async (body) => { statsCreateBodies.push(body); return { ...body, id: 79 }; };
          statsName.value = "統計預設旗標";
          await statsAddButton.dispatch("click");
          assert.strictEqual(statsCreateBodies[1].requires_two_players, false);
          assert.strictEqual(statsCreateBodies[1].requires_cutter, false);

          context.App.api.createItem = async (body) => { statsCreateBodies.push(body); throw new Error("offline"); };
          statsName.value = "統計失敗草稿";
          newStatsTwo.checked = true;
          newStatsCutter.checked = true;
          await statsAddButton.dispatch("click");
          assert.strictEqual(statsName.value, "統計失敗草稿", "failed stats create retains draft");
          assert.strictEqual(newStatsTwo.checked, true);
          assert.strictEqual(newStatsCutter.checked, true);
          assert.strictEqual(statsAddButton.disabled, false);

          // Reopening the map rebuilds rows from item master truth, including flags.
          await document.getElementById("vault-panel-btn").dispatch("click");
          const reopenedCreatedRow = findAll(document.getElementById("sidebar-body"), (node) => classNames(node).includes("item-row")
            && findAll(node, (child) => child.tag === "input" && child.value === "A item").length)[0];
          const reopenedFlags = flagsIn(reopenedCreatedRow);
          assert.strictEqual(reopenedFlags[0].checked, true);
          assert.strictEqual(reopenedFlags[1].checked, true);

          // A row operation can settle after the sidebar has rebuilt and registered
          // a new Set for the same item id. Its stale unregister closure must not
          // delete that new registry.
          const registryRaceItem = state.upsertItem({ id: 92, name: "registry race", bag_pct: 10, location_ids: [11, 12], type: "secondary", requires_two_players: false, requires_cutter: false });
          await document.getElementById("vault-panel-btn").dispatch("click");
          const mapRowsNamed = (name) => findAll(document.getElementById("sidebar-body"), (node) => classNames(node).includes("item-row")
            && findAll(node, (child) => child.tag === "input" && child.type === "text" && child.value === name).length);
          const staleRegistryRows = mapRowsNamed(registryRaceItem.name);
          assert.strictEqual(staleRegistryRows.length, 2);
          const staleLocationList = findAll(staleRegistryRows[0], (node) => classNames(node).includes("loc-checklist"))[0];
          const staleLocationChecks = findAll(staleLocationList, (node) => node.tag === "input" && node.type === "checkbox");
          staleLocationChecks.find((node) => node.dataset.locId === "11").checked = false;
          const staleLocationUpdate = deferred();
          context.App.api.updateItem = (itemId, body) => {
            assert.strictEqual(itemId, 92);
            assert.strictEqual(body.location_ids.join(","), "12");
            return staleLocationUpdate.promise;
          };
          await staleLocationList.dispatch("change");
          await document.getElementById("vault-panel-btn").dispatch("click");
          const rebuiltRegistryRows = mapRowsNamed(registryRaceItem.name);
          assert.strictEqual(rebuiltRegistryRows.length, 2);
          const rebuiltRegistryFlags = rebuiltRegistryRows.map((row) => flagsIn(row));
          staleLocationUpdate.resolve({ ...registryRaceItem, location_ids: [12] });
          for (let turn = 0; turn < 5 && registryRaceItem.location_ids.length !== 1; turn += 1) {
            await new Promise((resolve) => setImmediate(resolve));
          }
          assert.strictEqual(registryRaceItem.location_ids.join(","), "12");

          state.setItemPending(92, true);
          assert(rebuiltRegistryFlags.every((flags) => flags.every((input) => input.disabled)), "rebuilt controls retain global pending registration");
          state.setItemPending(92, false);
          assert(rebuiltRegistryFlags.every((flags) => flags.every((input) => !input.disabled)));
          state.upsertItem({ ...registryRaceItem, requires_two_players: true, requires_cutter: true });
          assert(rebuiltRegistryFlags.every((flags) => flags.every((input) => input.checked)), "rebuilt controls still receive server truth");
          context.App.api.listItems = async () => state.items.filter((item) => item.id !== 92).map((item) => ({ ...item }));
          await state.refreshItems();
          assert(rebuiltRegistryRows.every((row) => !row.isConnected), "external delete still cleans every rebuilt row");

          const addFlagCombos = mapCreateBodies.concat(statsCreateBodies)
            .map((body) => `${body.requires_two_players}:${body.requires_cutter}`);
          assert(addFlagCombos.includes("true:true"));
          assert(addFlagCombos.includes("false:true"));
          assert(addFlagCombos.includes("true:false"));
          assert(addFlagCombos.includes("false:false"));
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
        ["node", "--max-old-space-size=64", str(script_file), str(state_js), str(map_js), str(stats_js)],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
