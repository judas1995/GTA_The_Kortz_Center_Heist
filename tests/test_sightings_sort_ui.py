"""Node MiniDOM regressions for active/history sighting-table sorting."""

from pathlib import Path
import subprocess
import textwrap


def test_sighting_sort_matrix_lifecycle_and_history_scope(tmp_path):
    root = Path(__file__).resolve().parents[1]
    runs_js = root / "app" / "static" / "js" / "runs.js"
    stats_js = root / "app" / "static" / "js" / "stats.js"
    script = textwrap.dedent(
        r"""
        const assert = require("assert");
        const fs = require("fs");
        const vm = require("vm");

        function classes(node) {
          return String(node.className || "").split(/\s+/).filter(Boolean);
        }
        function descendants(root) {
          const out = [];
          for (const child of root.children || []) {
            if (child && child.nodeType === 1) out.push(child, ...descendants(child));
          }
          return out;
        }
        function attr(node, name) {
          return node && node.attributes && Object.prototype.hasOwnProperty.call(node.attributes, name)
            ? node.attributes[name] : undefined;
        }
        function matches(node, selector) {
          if (!node || node.nodeType !== 1) return false;
          let rest = selector.trim();
          const attribute = rest.match(/\[([^\]=]+)(?:=["']?([^\]"']+)["']?)?\]/);
          if (attribute) {
            rest = rest.replace(attribute[0], "");
            const actual = attr(node, attribute[1]);
            if (actual === undefined || (attribute[2] !== undefined && String(actual) !== attribute[2])) return false;
          }
          const classMatch = rest.match(/\.([\w-]+)/);
          if (classMatch) {
            if (!classes(node).includes(classMatch[1])) return false;
            rest = rest.replace(classMatch[0], "");
          }
          if (rest.startsWith("#")) return node.id === rest.slice(1);
          return !rest || node.tag === rest.toLowerCase();
        }

        class TextNode {
          constructor(text) { this.nodeType = 3; this.textContent = String(text); this.parentNode = null; }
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
            this.dataset = {};
            this.className = "";
            this.value = "";
            this.checked = false;
            this.disabled = false;
            this._text = "";
            this.classList = {
              add: (...names) => { this.className = [...new Set([...classes(this), ...names])].join(" "); },
              remove: (...names) => {
                const remove = new Set(names);
                this.className = classes(this).filter((name) => !remove.has(name)).join(" ");
              },
              contains: (name) => classes(this).includes(name),
            };
          }
          setAttribute(name, value) {
            const text = String(value);
            this.attributes[name] = text;
            if (name === "class") this.className = text;
            else if (name === "id") { this.id = text; this.ownerDocument.ids.set(text, this); }
            else if (name.startsWith("data-")) {
              this.dataset[name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = text;
            } else if (name === "checked") this.checked = true;
            else this[name] = text;
          }
          getAttribute(name) { return attr(this, name) ?? null; }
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
          after(node) {
            if (!this.parentNode) return;
            const parent = this.parentNode;
            const index = parent.children.indexOf(this);
            parent.insertBefore(node, parent.children[index + 1] || null);
          }
          addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener); }
          async dispatch(type, extra) {
            const event = {
              target: this,
              currentTarget: this,
              preventDefault() {},
              stopPropagation() {},
              ...(extra || {}),
            };
            for (const listener of this.listeners[type] || []) await listener(event);
            // 原生 <button> 會把 Enter／Space 的鍵盤啟用轉成 click；MiniDOM
            // 明確模擬這個行為，驗證排序按鈕不因表頭更新而掉焦點。
            if (type === "keydown" && this.tag === "button" && (event.key === "Enter" || event.key === " ")) {
              await this.dispatch("click", { detail: 0, keyboard: true });
            }
          }
          querySelectorAll(selector) { return descendants(this).filter((node) => matches(node, selector)); }
          querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
          contains(other) {
            if (this === other) return true;
            return descendants(this).includes(other);
          }
          focus() { this.ownerDocument.activeElement = this; }
          get firstChild() { return this.children[0] || null; }
          get childElementCount() { return this.children.filter((child) => child.nodeType === 1).length; }
          get isConnected() {
            let cursor = this;
            while (cursor.parentNode) cursor = cursor.parentNode;
            return cursor === this.ownerDocument.body;
          }
          get textContent() { return this._text + this.children.map((child) => child.textContent || "").join(""); }
          set textContent(value) { this._text = String(value); this.children = []; }
          get innerHTML() { return this._html || ""; }
          set innerHTML(value) { this._html = String(value); this._text = ""; this.children = []; }
        }

        class MiniDocument {
          constructor() {
            this.ids = new Map();
            this.body = this.createElement("body");
            this.activeElement = null;
          }
          createElement(tag) { return new Element(tag, this); }
          createTextNode(text) { return new TextNode(text); }
          getElementById(id) { return this.ids.get(id) || null; }
          querySelectorAll(selector) { return descendants(this.body).filter((node) => matches(node, selector)); }
          querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
          addEventListener() {}
        }

        const document = new MiniDocument();
        const statsContent = document.createElement("div");
        statsContent.setAttribute("id", "stats-content");
        document.body.appendChild(statsContent);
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
            if (child !== null && child !== undefined) node.appendChild(
              typeof child === "string" || typeof child === "number" ? document.createTextNode(child) : child
            );
          }
          return node;
        }
        function findAll(root, predicate) { return descendants(root).filter(predicate); }
        function first(root, predicate) {
          const value = findAll(root, predicate)[0];
          assert(value, "expected matching node");
          return value;
        }
        function buttonFor(root, label) {
          return first(root, (node) => node.tag === "button" && node.textContent.startsWith(label));
        }
        function rowIds(table) {
          return table.querySelectorAll("tbody")[0].querySelectorAll("tr[data-uid]").map((row) => row.dataset.uid);
        }
        function nextTick() { return Promise.resolve().then(() => Promise.resolve()); }
        function deferred() {
          let resolve;
          let reject;
          const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
          return { promise, resolve, reject };
        }
        const queuedGetRun = [];
        let getRunCalls = 0;

        const listeners = {};
        const state = {
          locations: [],
          items: [
            { id: 1, name: "item2", bag_pct: 10, requires_two_players: false, requires_cutter: true, type: "secondary", location_ids: [] },
            { id: 2, name: "item10", bag_pct: 20, requires_two_players: true, requires_cutter: false, type: "secondary", location_ids: [] },
            { id: 3, name: "item20", bag_pct: 25, requires_two_players: true, requires_cutter: true, type: "secondary", location_ids: [] },
          ],
          activeRun: null,
          on(event, listener) { (listeners[event] ||= []).push(listener); },
          emit(event, payload) { for (const listener of listeners[event] || []) listener(payload); },
          itemById(id) { return this.items.find((item) => item.id === id) || null; },
          locationById(id) { return this.locations.find((location) => location.id === id) || null; },
          itemIsPending() { return false; },
          setItemPending() {},
          upsertItem(item) {
            const old = this.itemById(item.id);
            if (old) Object.assign(old, item); else this.items.push(item);
            this.emit("items", this.items);
            return old || item;
          },
          removeItem(id) {
            const index = this.items.findIndex((item) => item.id === id);
            return index >= 0 ? this.items.splice(index, 1)[0] : null;
          },
        };
        const detailRows = [
          { uid: "a", run_id: 7, recorded_at: "2026-01-01T10:00:00", location_name: "A2", location_floor: "B1F", item_id: 1, item_name: "item2", raw_text: "raw-a", item_bag_pct: 10, item_requires_two_players: false, item_requires_cutter: true, price: 0, is_requested: false, has_shot: false, source: "manual", candidate_location_ids: [] },
          { uid: "b", run_id: 7, recorded_at: "2026-01-02T10:00:00", location_name: "A10", location_floor: "B1F", item_id: 2, item_name: "item10", raw_text: "raw-b", item_bag_pct: 20, item_requires_two_players: true, item_requires_cutter: false, price: 100, is_requested: true, has_shot: true, source: "ocr", candidate_location_ids: [] },
          { uid: "c", run_id: 7, recorded_at: "2026-01-03T10:00:00", location_name: "B1", location_floor: "2F", item_id: 3, item_name: "", raw_text: "item20", item_bag_pct: 25, item_requires_two_players: true, item_requires_cutter: true, price: 200, is_requested: false, has_shot: false, source: "manual", candidate_location_ids: [] },
          { uid: "missing", run_id: 7, recorded_at: "not-a-date", location_name: "", location_floor: "", item_id: null, item_name: "", raw_text: "", item_bag_pct: null, item_requires_two_players: null, item_requires_cutter: null, price: NaN, is_requested: null, has_shot: null, source: "", candidate_location_ids: [] },
        ];
        function runDetail() {
          return {
            id: 7, started_at: "2026-01-03T10:00:00", players: 2,
            primary_name: "", primary_price: 0, primary_bonus_4x: false,
            primary_effective_price: 0, note: "", cutter_mode: "free_mission",
            cutter_cost: 0, postal_van_enabled: false, postal_van_price: 0,
            postal_van_price_confirmed: false, sightings: detailRows,
          };
        }
        const immutableInputOrder = detailRows.map((row) => row.uid).join(",");
        const immutableSnapshots = detailRows.map((row) => ({ ...row }));
        const context = {
          console,
          document,
          CSS: { escape: (value) => String(value) },
          setTimeout: () => 0,
          clearTimeout: () => {},
          App: {
            state,
            api: {
              sightingShotUrl: (uid) => `/shot/${uid}`,
              optimize: async () => ({
                secondary_total: 0, secondary_per_player: 0, effective_primary: 0, team_total: 0,
                overall_per_player: 0, cutter_host_cost: 0, host_take: 0, selected: [], skipped: [],
                excluded_items: [], warnings: [], capacity_used_per_bag: [], has_estimates: false,
              }),
              statsItems: async () => [],
              statsLocations: async () => [],
              listRuns: async () => [{ id: 7, started_at: "2026-01-03T10:00:00", primary_name: "", primary_price: 0, sighting_count: 4, total_value: 300, players: 2, note: "" }],
              getRun: () => {
                getRunCalls += 1;
                const next = queuedGetRun.shift();
                return next ? next.promise : Promise.resolve(runDetail());
              },
              updateRun: async (_id, fields) => ({ id: 7, players: 2, primary_name: "", primary_price: 0, primary_bonus_4x: false, primary_effective_price: 0, note: "", cutter_mode: "free_mission", cutter_cost: 0, postal_van_enabled: false, postal_van_price: 0, postal_van_price_confirmed: false, sightings: detailRows, ...fields }),
            },
            ui: {
              el,
              debounce: (fn) => fn,
              fmtMoney: (value) => String(value),
              fmtNum: (value) => String(value),
              fmtInt: (value) => String(value),
              fmtTime: (value) => String(value),
              toast: () => {},
              confirmDialog: () => true,
              attachShotHoverPreview: () => {},
              openImageModal: () => {},
            },
          },
        };
        context.window = context;
        vm.createContext(context);
        const [runsPath, statsPath] = process.argv.slice(-2);
        vm.runInContext(fs.readFileSync(runsPath, "utf8"), context);
        vm.runInContext(fs.readFileSync(statsPath, "utf8"), context);

        (async () => {
          const expectedAscending = {
            recorded_at: "a,b,c,missing",
            location: "a,b,c,missing",
            item: "a,b,c,missing",
            requires_two_players: "a,c,b,missing",
            requires_cutter: "b,c,a,missing",
            price: "a,b,c,missing",
            item_bag_pct: "a,b,c,missing",
            cp: "a,b,c,missing",
            is_requested: "c,a,b,missing",
            has_shot: "c,a,b,missing",
            source: "c,a,b,missing",
          };
          const expectedDescending = {
            recorded_at: "c,b,a,missing",
            location: "c,b,a,missing",
            item: "c,b,a,missing",
            requires_two_players: "c,b,a,missing",
            requires_cutter: "c,a,b,missing",
            price: "c,b,a,missing",
            item_bag_pct: "c,b,a,missing",
            cp: "c,b,a,missing",
            is_requested: "b,c,a,missing",
            has_shot: "b,c,a,missing",
            source: "b,c,a,missing",
          };
          for (const key of Object.keys(expectedAscending)) {
            const sort = { key, direction: 1 };
            assert.strictEqual(context.App.runs.sortedSightings(detailRows, sort).map((row) => row.uid).join(","), expectedAscending[key], `${key} ascending`);
            sort.direction = -1;
            assert.strictEqual(context.App.runs.sortedSightings(detailRows, sort).map((row) => row.uid).join(","), expectedDescending[key], `${key} descending`);
          }
          assert.strictEqual(context.App.runs.sortedSightings(detailRows, { key: null, direction: 0 }).map((row) => row.uid).join(","), "missing,c,b,a", "original is existing reverse order");
          assert.strictEqual(detailRows.map((row) => row.uid).join(","), immutableInputOrder, "sort does not mutate input array");
          for (let index = 0; index < detailRows.length; index += 1) assert.deepStrictEqual(detailRows[index], immutableSnapshots[index], "sort does not mutate input objects");

          // Active table: all 11 data headers are accessible buttons, operation is not sortable,
          // and the cycle is original -> ascending -> descending -> original.
          const activeTable = context.App.runs.buildSightingsTable(detailRows, context.App.runs.makeSightingOpts());
          document.body.appendChild(activeTable);
          const headers = activeTable.querySelectorAll("th");
          assert.strictEqual(headers.length, 12, "11 sortable data columns plus operation column");
          assert.strictEqual(activeTable.querySelectorAll("button").filter((node) => classes(node).includes("sighting-sort-button")).length, 11);
          assert.strictEqual(headers[11].textContent, "操作");
          assert.strictEqual(headers[11].getAttribute("aria-sort"), null, "operation has no sort semantics");
          assert(headers.slice(0, 11).every((header) => header.getAttribute("aria-sort") === "none"));

          const priceSortButton = buttonFor(activeTable, "價格");
          priceSortButton.focus();
          await priceSortButton.dispatch("keydown", { key: "Enter" });
          assert.strictEqual(document.activeElement === priceSortButton, true, "header keeps keyboard focus after ascending");
          assert.strictEqual(buttonFor(activeTable, "價格") === priceSortButton, true, "header button is updated in place");
          assert.strictEqual(rowIds(activeTable).join(","), "a,b,c,missing");
          assert.strictEqual(first(activeTable, (node) => node.tag === "th" && node.textContent.startsWith("價格")).getAttribute("aria-sort"), "ascending");
          await priceSortButton.dispatch("keydown", { key: " " });
          assert.strictEqual(document.activeElement === priceSortButton, true, "header keeps keyboard focus after descending");
          assert.strictEqual(rowIds(activeTable).join(","), "c,b,a,missing");
          await priceSortButton.dispatch("click");
          assert.strictEqual(document.activeElement === priceSortButton, true, "header keeps focus through original-order reset");
          assert.strictEqual(rowIds(activeTable).join(","), "missing,c,b,a");
          await buttonFor(activeTable, "來源").dispatch("click");
          assert.strictEqual(rowIds(activeTable).join(","), "c,a,b,missing", "switching columns always starts ascending");
          const activeAfterRefetch = context.App.runs.buildSightingsTable(detailRows, context.App.runs.makeSightingOpts());
          document.body.appendChild(activeAfterRefetch);
          assert.strictEqual(first(activeAfterRefetch, (node) => node.tag === "th" && node.textContent.startsWith("來源")).getAttribute("aria-sort"), "ascending", "active sort survives table rebuild/refetch");
          assert.strictEqual(rowIds(activeAfterRefetch).join(","), "c,a,b,missing");
          activeAfterRefetch.remove();

          // A focused row is neither replaced nor moved by an incoming live update; one
          // focusout then restores the latest sorted order and applies the latest value.
          await buttonFor(activeTable, "價格").dispatch("click");
          const bBeforeFocus = first(activeTable, (node) => node.tag === "tr" && node.dataset.uid === "b");
          const bPriceInput = first(bBeforeFocus, (node) => node.tag === "input" && node.type === "number");
          bPriceInput.focus();
          const newerRows = detailRows.map((row) => row.uid === "b" ? { ...row, price: -5, raw_text: "updated-b" } : row);
          context.App.runs.reconcileSightingsTable(activeTable, newerRows, context.App.runs.makeSightingOpts());
          assert.strictEqual(document.activeElement === bPriceInput, true, "reconcile preserves active input focus");
          assert.strictEqual(first(activeTable, (node) => node.tag === "tr" && node.dataset.uid === "b") === bBeforeFocus, true, "focused row is not replaced");
          document.activeElement = null;
          await bBeforeFocus.dispatch("focusout");
          await nextTick();
          assert.strictEqual(rowIds(activeTable).join(","), "b,a,c,missing", "focusout restores the current sort");
          assert.strictEqual(first(activeTable, (node) => node.tag === "tr" && node.dataset.uid === "b") !== bBeforeFocus, true, "stale focused row is replaced after focusout");

          // Two simultaneous tables can contain the same uid without sharing sort state.
          const historyState = { key: "source", direction: 1 };
          const isolatedHistory = context.App.runs.buildSightingsTable(detailRows, { sortState: historyState });
          document.body.appendChild(isolatedHistory);
          assert.strictEqual(rowIds(isolatedHistory).join(","), "c,a,b,missing");
          assert.strictEqual(rowIds(activeTable).join(","), "b,a,c,missing", "history sort does not leak into active table");
          await buttonFor(isolatedHistory, "來源").dispatch("click");
          assert.strictEqual(rowIds(isolatedHistory).join(","), "b,c,a,missing");
          assert.strictEqual(rowIds(activeTable).join(","), "b,a,c,missing", "same uid rows remain table-scoped");

          // Actual stats history wiring has its own persistent state across close/reopen,
          // and catalog flag truth re-applies the active flag sort without mutating detailRows.
          context.App.stats.init();
          await context.App.stats.activate();
          const runRow = first(statsContent, (node) => node.tag === "tr" && classes(node).includes("run-row"));
          await runRow.dispatch("click");
          let historyTable = first(statsContent, (node) => node.tag === "table" && !!node.parentNode && classes(node.parentNode).includes("run-detail-sightings-table"));
          await buttonFor(historyTable, "雙人").dispatch("click");
          assert.strictEqual(rowIds(historyTable).join(","), "a,c,b,missing");
          state.items[0].requires_two_players = true;
          state.emit("items", state.items);
          assert.strictEqual(rowIds(historyTable).join(","), "c,b,a,missing", "flag truth change re-applies history sort");
          assert.strictEqual(detailRows[0].item_requires_two_players, false, "history view does not mutate API detail object");
          await runRow.dispatch("click");
          await runRow.dispatch("click");
          historyTable = first(statsContent, (node) => node.tag === "table" && !!node.parentNode && classes(node.parentNode).includes("run-detail-sightings-table"));
          assert.strictEqual(first(historyTable, (node) => node.tag === "th" && node.textContent.startsWith("雙人")).getAttribute("aria-sort"), "ascending", "history state survives DOM rebuild");
          assert.strictEqual(rowIds(historyTable).join(","), "c,b,a,missing");

          // Detail loading is single-flight per current row. A rapid double click must
          // issue one GET and yield one table; an old deferred response after activate()
          // must not append a ghost detail behind a detached row.
          const historyTables = () => findAll(statsContent, (node) => node.tag === "table"
            && !!node.parentNode && classes(node.parentNode).includes("run-detail-sightings-table"));
          await runRow.dispatch("click");
          assert.strictEqual(historyTables().length, 0, "close current history detail before race probes");
          const callsBeforeDoubleClick = getRunCalls;
          const doubleClickLoad = deferred();
          queuedGetRun.push(doubleClickLoad);
          const firstExpand = runRow.dispatch("click");
          const secondExpand = runRow.dispatch("click");
          assert.strictEqual(getRunCalls, callsBeforeDoubleClick + 1, "rapid same-row clicks share one GET");
          doubleClickLoad.resolve(runDetail());
          await Promise.all([firstExpand, secondExpand]);
          assert.strictEqual(historyTables().length, 1, "single-flight response inserts exactly one detail table");
          assert.strictEqual(new Set(rowIds(historyTables()[0])).size, 4, "same uid is never duplicated in the detail table");
          await runRow.dispatch("click");

          const staleLoad = deferred();
          queuedGetRun.push(staleLoad);
          const staleExpand = runRow.dispatch("click");
          const callsBeforeActivate = getRunCalls;
          await context.App.stats.activate();
          const refreshedRunRow = first(statsContent, (node) => node.tag === "tr" && classes(node).includes("run-row"));
          staleLoad.resolve(runDetail());
          await staleExpand;
          assert.strictEqual(historyTables().length, 0, "old activate generation cannot append a ghost detail");
          await refreshedRunRow.dispatch("click");
          assert.strictEqual(getRunCalls, callsBeforeActivate + 1, "first click after stale response performs a normal new GET");
          assert.strictEqual(historyTables().length, 1, "fresh row expands normally after stale response");
          assert.strictEqual(new Set(rowIds(historyTables()[0])).size, 4, "fresh expansion still has one row per uid");
        })().catch((error) => {
          console.error(error);
          process.exitCode = 1;
        });
        """
    )
    script_file = tmp_path / "sightings_sort_ui_contract.js"
    script_file.write_text(script, encoding="utf-8")
    completed = subprocess.run(
        ["node", "--max-old-space-size=64", str(script_file), str(runs_js), str(stats_js)],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
