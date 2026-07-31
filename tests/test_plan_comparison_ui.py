"""UI contract coverage for the shared 1–4 player plan-comparison widget.

The harness deliberately uses a tiny in-process DOM instead of a browser/npm
runtime.  It writes the JavaScript to pytest's temporary directory so Windows
does not receive a huge ``node -e`` command line, and caps Node's old-space heap
at 64 MB with a subprocess timeout.
"""

from __future__ import annotations

import json
import subprocess
import textwrap
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app


def _real_plan_payload(tmp_path: Path) -> dict:
    """Create one API-owned plan-set fixture for the JavaScript bridge."""

    app = create_app(base_dir=tmp_path / "api", optimizer_timeout_seconds=0)
    client = TestClient(app)
    with client:
        two_player = client.post(
            "/api/items",
            json={"name": "雙人指定貨", "bag_pct": 10, "requires_two_players": True},
        ).json()
        cutter = client.post(
            "/api/items",
            json={"name": "切割器指定貨", "bag_pct": 30, "requires_cutter": True},
        ).json()
        ordinary = client.post(
            "/api/items",
            json={"name": "普通 30% 貨", "bag_pct": 30},
        ).json()
        run = client.post("/api/runs", json={"players": 2}).json()
        for item, price, requested in (
            (two_player, 70, True),
            (cutter, 60, True),
            (ordinary, 50, False),
        ):
            response = client.post(
                "/api/sightings",
                json={
                    "run_id": run["id"],
                    "item_id": item["id"],
                    "price": price,
                    "is_requested": requested,
                },
            )
            assert response.status_code == 201
        response = client.put(
            f"/api/runs/{run['id']}",
            json={
                "primary_price": 100,
                "primary_bonus_4x": True,
                "cutter_mode": "not_acquired",
                "postal_van_enabled": True,
                "postal_van_price": 120,
                "postal_van_price_confirmed": False,
            },
        )
        assert response.status_code == 200
        response = client.get(f"/api/plans/{run['id']}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["run_id"] == run["id"]
    assert payload["actual_players"] == 2
    assert payload["recommended_players"] == 1
    assert payload["effective_primary"] == 400
    assert [plan["players"] for plan in payload["plans"]] == [1, 2, 3, 4]
    assert all(plan["solve_status"] == "approximate" for plan in payload["plans"])
    return payload


def test_plan_comparison_widget_contract_and_lifecycle(tmp_path: Path):
    repo = Path(__file__).resolve().parents[1]
    runs_js = repo / "app" / "static" / "js" / "runs.js"
    stats_js = repo / "app" / "static" / "js" / "stats.js"
    style_css = repo / "app" / "static" / "style.css"

    # field-inline is shared by settings.js; removing the obsolete comparison
    # toolbar must not remove this common layout contract.
    style_source = style_css.read_text(encoding="utf-8")
    assert ".field-inline {" in style_source
    assert ".field-inline input {" in style_source
    real_payload_path = tmp_path / "real_plans_api_payload.json"
    real_payload_path.write_text(
        json.dumps(_real_plan_payload(tmp_path), ensure_ascii=False), encoding="utf-8"
    )

    script = textwrap.dedent(
        r"""
        const assert = require("assert");
        const fs = require("fs");
        const vm = require("vm");

        class TextNode {
          constructor(text) { this.text = String(text); }
        }

        class Element {
          constructor(tag) {
            this.tag = tag;
            this.children = [];
            this.listeners = {};
            this.attrs = {};
            this.className = "";
            this.style = {};
            this.textContent = "";
            this.disabled = false;
            this.hidden = false;
          }
          appendChild(child) { this.children.push(child); return child; }
          setAttribute(name, value) {
            const text = String(value);
            this.attrs[name] = text;
            if (name === "class") this.className = text;
            else this[name] = text;
          }
          removeAttribute(name) { delete this.attrs[name]; delete this[name]; }
          addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener); }
          async dispatch(type) {
            for (const listener of this.listeners[type] || []) {
              await listener({ target: this, preventDefault() {}, stopPropagation() {} });
            }
          }
          focus() { document.activeElement = this; }
          get innerHTML() { return this._innerHTML || ""; }
          set innerHTML(value) {
            this._innerHTML = String(value);
            if (value === "") this.children = [];
          }
        }

        const document = {
          activeElement: null,
          createElement: (tag) => new Element(tag),
          createTextNode: (text) => new TextNode(text),
          getElementById: () => null,
        };

        function el(tag, attrs, children) {
          const node = new Element(tag);
          for (const [key, value] of Object.entries(attrs || {})) {
            if (key === "class") node.className = value;
            else if (key === "html") node.innerHTML = value;
            else if (key === "text") node.textContent = value;
            else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
            else if (value !== undefined && value !== null) node.setAttribute(key, value);
          }
          for (const child of children || []) {
            if (child === null || child === undefined) continue;
            node.appendChild(typeof child === "string" ? new TextNode(child) : child);
          }
          return node;
        }

        function walk(node) {
          if (!node || typeof node !== "object") return [];
          const out = [node];
          for (const child of node.children || []) out.push(...walk(child));
          return out;
        }
        function textOf(node) {
          if (node instanceof TextNode) return node.text;
          if (!node || typeof node !== "object") return "";
          return (node.textContent || "") + (node.children || []).map(textOf).join("");
        }
        function classNodes(root, name) {
          return walk(root).filter((node) => node.className && node.className.split(/\s+/).includes(name));
        }
        function detailByPlayers(root, players) {
          return classNodes(root, "plan-comparison-detail").find((node) => node["data-players"] === String(players));
        }
        function buttonByPlayers(root, players) {
          return walk(root).find((node) => node.tag === "button" && node["data-players"] === String(players));
        }
        function rowByPlayers(root, players) {
          return classNodes(root, "plan-comparison-row").find((node) => node["data-players"] === String(players));
        }
        function money(value, cutter) {
          const amount = `$${Number(Math.abs(value)).toLocaleString("en-US")}`;
          return value < 0 || (cutter && value > 0) ? `−${amount}` : amount;
        }
        function assertCanonicalRow(root, plan) {
          const row = rowByPlayers(root, plan.players);
          assert(row, `missing ${plan.players}-player row`);
          assert.deepStrictEqual(row.children.slice(1).map(textOf), [
            money(plan.secondary_total),
            money(plan.secondary_per_player),
            money(plan.team_total),
            money(plan.overall_per_player),
            money(plan.cutter_host_cost, true),
            money(plan.host_take),
          ], `${plan.players}-player row must use all six canonical fields in order`);
        }
        function selectedItem(plan, name) {
          return (plan.selected || []).find((entry) => entry && entry.item && entry.item.name === name);
        }
        function excludedItem(plan, name) {
          return (plan.excluded_items || []).find((entry) => entry && entry.item && entry.item.name === name);
        }

        let nextTimer = 1;
        const timers = new Map();
        function setTimeoutShim(callback) {
          const id = nextTimer++;
          timers.set(id, callback);
          return id;
        }
        function clearTimeoutShim(id) { timers.delete(id); }
        async function settle() {
          await Promise.resolve();
          await Promise.resolve();
          await Promise.resolve();
        }
        async function flushTimers() {
          let safety = 30;
          while (timers.size) {
            assert(safety-- > 0, "timer loop leaked");
            const pending = [...timers.entries()];
            timers.clear();
            for (const [, callback] of pending) callback();
            await settle();
          }
        }
        function deferred() {
          let resolve;
          let reject;
          const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
          return { promise, resolve, reject };
        }

        function item(name, price, bagPct, options = {}) {
          return {
            uid: options.uid || name,
            name,
            price,
            bag_pct: bagPct,
            estimated: !!options.estimated,
            is_requested: !!options.requested,
            kind: options.kind || "sighting",
            requires_two_players: !!options.requiresTwo,
            requires_cutter: !!options.requiresCutter,
          };
        }
        function plan(players, overrides = {}) {
          const secondary = players * 111;
          return {
            players,
            secondary_total: secondary,
            secondary_per_player: Math.floor(secondary / players),
            effective_primary: 400,
            team_total: 400 + secondary,
            overall_per_player: Math.floor((400 + secondary) / players),
            cutter_host_cost: players === 2 ? 70 : 0,
            host_take: players === 4 ? -5 : Math.floor((400 + secondary) / players) - (players === 2 ? 70 : 0),
            has_estimates: players === 3,
            solve_status: players === 4 ? "approximate" : "exact",
            solve_note: players === 4 ? "精確計算逾時，保留可行解。" : "已證明最佳。",
            selected: [{ bag: 0, item: item(`選入${players}`, secondary, 30, { estimated: players === 3, requested: players === 2 }) }],
            skipped: [item(`未選入${players}`, 9, 20)],
            excluded_items: [{
              item: item(`排除${players}`, 8, 10, { requested: players === 1, requiresTwo: true }),
              reasons: ["requires_two_players"],
            }],
            warnings: players === 1 ? [{
              code: "requested_item_ineligible", item_name: "排除1", reasons: ["requires_two_players"],
            }] : [],
            capacity_used_per_bag: Array.from({ length: players }, (_, index) => index === 0 ? 30 : 0),
            // Deliberately contradictory old names: product code must never read them.
            secondary_value: 999999,
            gross_value: 999999,
            cutter_cost: 999999,
            per_player_value: 999999,
            ...overrides,
          };
        }
        function payload(runId, options = {}) {
          const byPlayer = options.byPlayer || {};
          return {
            run_id: runId,
            actual_players: options.actual === undefined ? 2 : options.actual,
            recommended_players: options.recommended === undefined ? 3 : options.recommended,
            warnings: options.warnings === undefined ? [{
              code: "recommendation_uses_approximate_plans", value: [4], reasons: ["approximate_plan"],
            }] : options.warnings,
            plans: [1, 2, 3, 4].map((players) => plan(players, byPlayer[players] || {})),
          };
        }

        let planCalls = [];
        let planHandler = async (runId) => payload(runId);
        const context = {
          console,
          document,
          setTimeout: setTimeoutShim,
          clearTimeout: clearTimeoutShim,
          App: {
            ui: {
              el,
              fmtMoney: (value) => Number(value).toLocaleString("en-US"),
              fmtNum: (value, digits) => Number(value).toFixed(digits === undefined ? 2 : digits),
              fmtInt: String,
              debounce: (fn) => fn,
              toast: () => {},
              confirmDialog: () => true,
            },
            state: { activeRun: null, on: () => {}, emit: () => {} },
            api: {
              plans: async (runId) => {
                planCalls.push(runId);
                return planHandler(runId);
              },
              optimize: () => { throw new Error("legacy single-plan endpoint must not be called"); },
            },
          },
        };
        context.window = context;
        vm.createContext(context);
        vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), context);
        const realPayload = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));

        async function render(runId, nextPayload) {
          planHandler = async (id) => nextPayload || payload(id);
          const widget = context.App.runs.renderPlanComparisonWidget(runId);
          await flushTimers();
          await settle();
          return widget;
        }

        (async () => {
          const first = payload(10, {
            actual: 2,
            recommended: 3,
            byPlayer: {
              1: { secondary_total: 101, secondary_per_player: 101, team_total: 501, overall_per_player: 501, host_take: 501 },
              2: { secondary_total: 202, secondary_per_player: 101, team_total: 602, overall_per_player: 301, cutter_host_cost: 70, host_take: 231 },
              3: { secondary_total: 303, secondary_per_player: 101, team_total: 703, overall_per_player: 234, host_take: 234, has_estimates: true },
              4: { secondary_total: 404, secondary_per_player: 101, team_total: 804, overall_per_player: 201, host_take: -5 },
            },
          });
          const active = await render(10, first);
          const activeText = textOf(active);
          assert.deepStrictEqual(classNodes(active, "plan-comparison-row").map((row) => row["data-players"]), ["1", "2", "3", "4"]);
          assert.strictEqual(walk(active).filter((node) => node.tag === "input" && node.type === "number").length, 0);
          assert(!activeText.includes("淨收益"), activeText);
          assert(!activeText.includes("999,999"), activeText);
          first.plans.forEach((plan) => assertCanonicalRow(active, plan));
          for (const expected of ["實際人數", "推薦", "精確", "近似", "含暫估"]) {
            assert(activeText.includes(expected), `missing ${expected}: ${activeText}`);
          }
          assert.strictEqual(detailByPlayers(active, 1).hidden, true);
          assert.strictEqual(detailByPlayers(active, 2).hidden, false);
          assert.strictEqual(detailByPlayers(active, 3).hidden, false);
          assert.strictEqual(detailByPlayers(active, 4).hidden, true);
          for (const players of [1, 2, 3, 4]) {
            const action = detailByPlayers(active, players).hidden ? "展開明細" : "收合明細";
            assert.strictEqual(buttonByPlayers(active, players)["aria-label"], `${players} 人方案：${action}`);
          }
          assert(activeText.includes("沒有選入物品"), activeText);
          assert(activeText.includes("未選入（容量不足或非最佳組合）"), activeText);
          assert(activeText.includes("因資格無法取得"), activeText);
          assert(activeText.includes("推薦比較含近似解方案：4 人"), activeText);

          // A real API payload crosses the Python/JSON/Node boundary without
          // copying solver rules into this harness.  Its exact displayed cells
          // make field swaps and retired aliases observable immediately.
          assert.strictEqual(realPayload.actual_players, 2);
          assert.strictEqual(realPayload.recommended_players, 1);
          assert.strictEqual(realPayload.effective_primary, 400);
          assert.deepStrictEqual(realPayload.plans.map((plan) => plan.players), [1, 2, 3, 4]);
          assert(realPayload.plans.every((plan) => plan.solve_status === "approximate"));
          assert(!realPayload.plans.some((plan) => ["net_value", "secondary_value", "gross_value", "cutter_cost", "per_player_value"].some((key) => Object.hasOwn(plan, key))));
          const realOne = realPayload.plans.find((plan) => plan.players === 1);
          const realTwo = realPayload.plans.find((plan) => plan.players === 2);
          const ordinary = selectedItem(realOne, "普通 30% 貨");
          const postal = selectedItem(realOne, "郵局車");
          const twoPlayerExcluded = excludedItem(realOne, "雙人指定貨");
          const cutterExcluded = excludedItem(realOne, "切割器指定貨");
          assert(ordinary, "ordinary 30% item must remain selectable without a cutter");
          assert.strictEqual(ordinary.item.bag_pct, 30);
          assert.strictEqual(ordinary.item.requires_cutter, false);
          assert.strictEqual(ordinary.item.requires_two_players, false);
          assert(postal, "postal van must be selected in this fixture");
          assert.strictEqual(postal.item.kind, "postal_van");
          assert.strictEqual(postal.item.bag_pct, 30);
          assert.strictEqual(postal.item.estimated, true);
          assert.deepStrictEqual(twoPlayerExcluded.reasons, ["requires_two_players"]);
          assert.deepStrictEqual(cutterExcluded.reasons, ["requires_cutter"]);
          assert(selectedItem(realTwo, "雙人指定貨"), "two-player item becomes eligible at two players");
          assert(realOne.warnings.some((warning) => warning.code === "requested_item_ineligible" && warning.item_name === "雙人指定貨"));
          assert(realOne.warnings.some((warning) => warning.code === "requested_item_ineligible" && warning.item_name === "切割器指定貨"));
          assert(realOne.warnings.some((warning) => warning.code === "postal_van_price_unconfirmed"));
          assert(realPayload.warnings.some((warning) => warning.code === "recommendation_uses_approximate_plans"));

          const realCallsBefore = planCalls.length;
          planHandler = async (runId) => {
            assert.strictEqual(runId, realPayload.run_id);
            return realPayload;
          };
          const realWidget = context.App.runs.renderPlanComparisonWidget(realPayload.run_id);
          await flushTimers();
          await settle();
          assert.strictEqual(planCalls.length, realCallsBefore + 1, "real plan set loads once");
          assert.deepStrictEqual(classNodes(realWidget, "plan-comparison-row").map((row) => row["data-players"]), ["1", "2", "3", "4"]);
          realPayload.plans.forEach((plan) => assertCanonicalRow(realWidget, plan));
          assert.strictEqual(detailByPlayers(realWidget, 1).hidden, false, "recommended detail expands by default");
          assert.strictEqual(detailByPlayers(realWidget, 2).hidden, false, "actual-player detail expands by default");
          assert.strictEqual(detailByPlayers(realWidget, 3).hidden, true);
          assert.strictEqual(detailByPlayers(realWidget, 4).hidden, true);
          const realText = textOf(realWidget);
          assert(!realText.includes("淨收益"));
          assert(realText.includes("推薦"));
          assert(realText.includes("實際人數"));
          assert(realText.includes("近似"));
          assert(realText.includes("含暫估"));
          assert(realText.includes("推薦比較含近似解方案"));
          const realOneText = textOf(detailByPlayers(realWidget, 1));
          const realTwoText = textOf(detailByPlayers(realWidget, 2));
          assert(realOneText.includes("普通 30% 貨"));
          assert(realOneText.includes("郵局車"));
          assert(realOneText.includes("價格尚未確認"));
          assert(realOneText.includes("雙人指定貨"));
          assert(realOneText.includes("切割器指定貨"));
          assert(realOneText.includes("需要至少兩名玩家"));
          assert(realOneText.includes("需要切割器"));
          assert(realTwoText.includes("雙人指定貨"));

          const history = await render(11, payload(11, { actual: 1, recommended: 1, warnings: [] }));
          const activeIds = classNodes(active, "plan-comparison-detail").map((node) => node.id);
          const historyIds = classNodes(history, "plan-comparison-detail").map((node) => node.id);
          assert.strictEqual(new Set(activeIds.concat(historyIds)).size, 8, "active/history detail ids must be unique");
          assert.strictEqual(detailByPlayers(history, 1).hidden, false);
          assert.strictEqual(detailByPlayers(history, 2).hidden, true);

          const expandFour = buttonByPlayers(active, 4);
          await expandFour.dispatch("click");
          assert.strictEqual(detailByPlayers(active, 4).hidden, false);
          assert.strictEqual(buttonByPlayers(active, 4)["aria-label"], "4 人方案：收合明細");
          const focusButton = buttonByPlayers(active, 4);
          focusButton.focus();
          const refreshed = payload(10, { actual: 2, recommended: 3, byPlayer: { 4: { secondary_total: 4444 } } });
          planHandler = async () => refreshed;
          await active.recalculateNow();
          assert.strictEqual(detailByPlayers(active, 4).hidden, false, "manual expansion survives recalc");
          assert.strictEqual(document.activeElement && document.activeElement._planComparisonPlayers, 4, "focus returns to same player control");
          assert(textOf(active).includes("$4,444"));

          const allZero = await render(12, payload(12, {
            actual: 2,
            recommended: null,
            warnings: [],
            byPlayer: {
              1: { secondary_total: 0 }, 2: { secondary_total: 0 }, 3: { secondary_total: 0 }, 4: { secondary_total: 0 },
            },
          }));
          assert.strictEqual(detailByPlayers(allZero, 2).hidden, false);
          assert.strictEqual(detailByPlayers(allZero, 1).hidden, true);
          assert(textOf(allZero).includes("無推薦（所有方案次要總價皆為 $0）"));
          const legacyActual = await render(13, payload(13, { actual: null, recommended: 3, warnings: [] }));
          assert.strictEqual(detailByPlayers(legacyActual, 3).hidden, false);
          assert.strictEqual(detailByPlayers(legacyActual, 1).hidden, true);

          const initialFailure = new Error("initial failed");
          planHandler = async () => { throw initialFailure; };
          const failing = context.App.runs.renderPlanComparisonWidget(14);
          assert.strictEqual(failing.disabled, false);
          assert.strictEqual(failing["aria-busy"], "true");
          await flushTimers();
          await settle();
          assert(textOf(failing).includes("計算失敗：initial failed"));

          const lastGood = await render(15, payload(15, { actual: 1, recommended: 1, warnings: [], byPlayer: { 1: { secondary_total: 1515 } } }));
          planHandler = async () => { throw new Error("refresh failed"); };
          await lastGood.recalculateNow();
          assert(textOf(lastGood).includes("$1,515"), "refresh failure keeps last-good comparison");
          assert(textOf(lastGood).includes("更新失敗，仍顯示上次結果：refresh failed"));

          const earlier = deferred();
          const later = deferred();
          let deferredCalls = 0;
          planHandler = async () => (++deferredCalls === 1 ? earlier.promise : later.promise);
          const racing = context.App.runs.renderPlanComparisonWidget(16);
          await flushTimers();
          const newerRequest = racing.recalculateNow();
          later.resolve(payload(16, { actual: 1, recommended: 1, warnings: [], byPlayer: { 1: { secondary_total: 1602 } } }));
          await newerRequest;
          earlier.resolve(payload(16, { actual: 1, recommended: 1, warnings: [], byPlayer: { 1: { secondary_total: 1601 } } }));
          await settle();
          assert(textOf(racing).includes("$1,602"));
          assert(!textOf(racing).includes("$1,601"), "late response must not overwrite newest result");

          const abandoned = deferred();
          planHandler = async () => abandoned.promise;
          const disposed = context.App.runs.renderPlanComparisonWidget(17);
          await flushTimers();
          disposed.destroy();
          abandoned.resolve(payload(17, { actual: 1, recommended: 1, warnings: [], byPlayer: { 1: { secondary_total: 1717 } } }));
          await settle();
          assert(!textOf(disposed).includes("$1,717"), "destroyed widget ignores late response");

          const debounceWidget = await render(18, payload(18, { actual: 1, recommended: 1, warnings: [] }));
          const callsBefore = planCalls.length;
          debounceWidget.recalculate();
          debounceWidget.recalculate();
          debounceWidget.recalculate();
          assert.strictEqual(timers.size, 1, "auto events coalesce into one timer");
          planHandler = async () => payload(18, { actual: 1, recommended: 1, warnings: [] });
          await debounceWidget.recalculateNow();
          assert.strictEqual(timers.size, 0, "manual recalc cancels pending auto timer");
          assert.strictEqual(planCalls.length, callsBefore + 1);

          const invalid = await render(19, { ...payload(99), run_id: 99 });
          assert(textOf(invalid).includes("方案資料與目前場次不一致"));
          assert(planCalls.length > 0, "plans endpoint was used");
        })().catch((error) => {
          console.error(error && error.stack || error);
          process.exitCode = 1;
        });
        """
    )
    script_file = tmp_path / "plan_comparison_ui.js"
    script_file.write_text(script, encoding="utf-8")
    completed = subprocess.run(
        ["node", "--max-old-space-size=64", str(script_file), str(runs_js), str(real_payload_path)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout


def test_stats_plan_comparison_wiring_uses_real_lifecycle(tmp_path: Path):
    """Exercise stats.js with a deliberately small DOM and the real comparison widget."""

    repo = Path(__file__).resolve().parents[1]
    runs_js = repo / "app" / "static" / "js" / "runs.js"
    stats_js = repo / "app" / "static" / "js" / "stats.js"
    script = textwrap.dedent(
        r"""
        const assert = require("assert");
        const fs = require("fs");
        const vm = require("vm");

        class TextNode {
          constructor(text) { this.text = String(text); this.parentNode = null; this._connected = false; }
          get isConnected() { return this._connected; }
        }
        function setConnected(node, value) {
          if (!node || typeof node !== "object") return;
          node._connected = value;
          for (const child of node.children || []) setConnected(child, value);
        }
        class Element {
          constructor(tag) {
            this.tag = tag;
            this.children = [];
            this.listeners = {};
            this.attrs = {};
            this.dataset = {};
            this.className = "";
            this.style = {};
            this.parentNode = null;
            this._connected = false;
            this._textContent = "";
            this.disabled = false;
            this.hidden = false;
            this.classList = {
              add: (...names) => {
                const current = new Set(this.className.split(/\s+/).filter(Boolean));
                names.forEach((name) => current.add(name));
                this.className = [...current].join(" ");
              },
              remove: (...names) => {
                const removed = new Set(names);
                this.className = this.className.split(/\s+/).filter((name) => !removed.has(name)).join(" ");
              },
            };
          }
          get isConnected() { return this._connected; }
          get childElementCount() { return this.children.filter((child) => child instanceof Element).length; }
          get textContent() { return this._textContent; }
          set textContent(value) { this._textContent = String(value); this.children = []; }
          appendChild(child) {
            if (child.parentNode) child.parentNode.removeChild(child);
            this.children.push(child);
            child.parentNode = this;
            setConnected(child, this.isConnected);
            return child;
          }
          removeChild(child) {
            const index = this.children.indexOf(child);
            if (index >= 0) this.children.splice(index, 1);
            child.parentNode = null;
            setConnected(child, false);
            return child;
          }
          remove() { if (this.parentNode) this.parentNode.removeChild(this); }
          replaceWith(next) {
            if (!this.parentNode) return;
            const parent = this.parentNode;
            const index = parent.children.indexOf(this);
            if (index < 0) return;
            if (next.parentNode) next.parentNode.removeChild(next);
            parent.children[index] = next;
            next.parentNode = parent;
            setConnected(next, parent.isConnected);
            this.parentNode = null;
            setConnected(this, false);
          }
          after(next) {
            if (!this.parentNode) return;
            const parent = this.parentNode;
            const index = parent.children.indexOf(this);
            if (next.parentNode) next.parentNode.removeChild(next);
            parent.children.splice(index + 1, 0, next);
            next.parentNode = parent;
            setConnected(next, parent.isConnected);
          }
          setAttribute(name, value) {
            const text = String(value);
            this.attrs[name] = text;
            if (name === "class") this.className = text;
            else if (name === "id") { this.id = text; document._byId.set(text, this); }
            else {
              this[name] = text;
              if (name.startsWith("data-")) {
                const dataKey = name.slice(5).replace(/-([a-z])/g, (_, char) => char.toUpperCase());
                this.dataset[dataKey] = text;
              }
            }
          }
          removeAttribute(name) { delete this.attrs[name]; delete this[name]; }
          addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener); }
          async dispatch(type) {
            for (const listener of this.listeners[type] || []) {
              await listener({ target: this, preventDefault() {}, stopPropagation() {} });
            }
          }
          focus() { document.activeElement = this; }
          get innerHTML() { return this._innerHTML || ""; }
          set innerHTML(value) {
            this._innerHTML = String(value);
            this._textContent = value === "" ? "" : String(value);
            for (const child of this.children) { child.parentNode = null; setConnected(child, false); }
            this.children = [];
          }
          querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
          querySelectorAll(selector) { return walk(this).slice(1).filter((node) => matches(node, selector)); }
        }

        const document = {
          activeElement: null,
          _byId: new Map(),
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          createTextNode: (text) => new TextNode(text),
          getElementById(id) { return this._byId.get(id) || null; },
          querySelector(selector) { return walk(this.body).find((node) => matches(node, selector)) || null; },
          querySelectorAll(selector) { return walk(this.body).filter((node) => matches(node, selector)); },
        };
        setConnected(document.body, true);

        function walk(node) {
          if (!node || typeof node !== "object") return [];
          const out = [node];
          for (const child of node.children || []) out.push(...walk(child));
          return out;
        }
        function matches(node, selector) {
          if (!(node instanceof Element)) return false;
          const tag = selector.match(/^[a-zA-Z]+/);
          if (tag && node.tag !== tag[0]) return false;
          for (const found of selector.matchAll(/\.([\w-]+)/g)) {
            if (!node.className.split(/\s+/).includes(found[1])) return false;
          }
          for (const found of selector.matchAll(/\[([^=\]]+)(?:=["']?([^\]"']+)["']?)?\]/g)) {
            const actual = node[found[1]] === undefined ? node.attrs[found[1]] : node[found[1]];
            if (actual === undefined) return false;
            if (found[2] !== undefined && String(actual) !== found[2]) return false;
          }
          return true;
        }
        function textOf(node) {
          if (node instanceof TextNode) return node.text;
          if (!node || typeof node !== "object") return "";
          return (node.textContent || "") + (node.children || []).map(textOf).join("");
        }
        function classNodes(root, name) {
          return walk(root).filter((node) => node.className && node.className.split(/\s+/).includes(name));
        }
        function detailByPlayers(root, players) {
          return classNodes(root, "plan-comparison-detail").find((node) => node.dataset.players === String(players));
        }
        function buttonByPlayers(root, players) {
          return walk(root).find((node) => node.tag === "button" && node.dataset.players === String(players));
        }

        function el(tag, attrs, children) {
          const node = new Element(tag);
          for (const [key, value] of Object.entries(attrs || {})) {
            if (key === "class") node.className = value;
            else if (key === "html") node.innerHTML = value;
            else if (key === "text") node.textContent = value;
            else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
            else if (value !== undefined && value !== null) node.setAttribute(key, value);
          }
          for (const child of children || []) {
            if (child === null || child === undefined) continue;
            node.appendChild(typeof child === "string" ? new TextNode(child) : child);
          }
          return node;
        }

        let nextTimer = 1;
        const timers = new Map();
        function setTimeoutShim(callback) { const id = nextTimer++; timers.set(id, callback); return id; }
        function clearTimeoutShim(id) { timers.delete(id); }
        async function settle() { await Promise.resolve(); await Promise.resolve(); await Promise.resolve(); }
        async function flushTimers() {
          let safety = 30;
          while (timers.size) {
            assert(safety-- > 0, "timer loop leaked");
            const pending = [...timers.values()];
            timers.clear();
            pending.forEach((callback) => callback());
            await settle();
          }
        }
        function deferred() {
          let resolve;
          let reject;
          const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
          return { promise, resolve, reject };
        }

        function item(name, price) {
          return { uid: name, name, price, bag_pct: 20, estimated: false, is_requested: false, kind: "sighting" };
        }
        function plan(players) {
          return {
            players, secondary_total: players * 100, secondary_per_player: 100,
            effective_primary: 400, team_total: 400 + players * 100,
            overall_per_player: Math.floor((400 + players * 100) / players),
            cutter_host_cost: 0, host_take: Math.floor((400 + players * 100) / players),
            has_estimates: false, solve_status: "exact", solve_note: "history fixture",
            selected: [{ bag: 0, item: item(`歷史選入${players}`, players * 100) }],
            skipped: [], excluded_items: [], warnings: [], capacity_used_per_bag: Array(players).fill(20),
          };
        }
        function payload(runId, secondaryTotalMarker = null) {
          const result = {
            run_id: runId, actual_players: 2, recommended_players: 2, warnings: [], plans: [1, 2, 3, 4].map(plan),
          };
          if (secondaryTotalMarker !== null) result.plans[0].secondary_total = secondaryTotalMarker;
          return result;
        }

        const events = {};
        const state = {
          activeRun: null,
          items: [],
          locations: [],
          on(event, listener) { (events[event] ||= []).push(listener); },
          emit(event, value) { (events[event] || []).forEach((listener) => listener(value)); },
          itemIsPending: () => false,
          itemById: () => null,
          locationById: () => null,
        };
        const summary = {
          id: 41, started_at: "2026-07-31T12:00:00", primary_name: null, primary_price: 0,
          primary_bonus_4x: false, sighting_count: 0, total_value: 0, players: 2, note: "",
        };
        const detail = { ...summary, sightings: [], primary_effective_price: 0, cutter_mode: "purchased", cutter_cost: 0 };
        let plansCalls = [];
        let plansHandler = async (runId) => payload(runId);
        let historySightingOpts = null;
        let historyFieldUpdated = null;
        const context = {
          console,
          document,
          setTimeout: setTimeoutShim,
          clearTimeout: clearTimeoutShim,
          App: {
            ui: {
              el,
              fmtMoney: (value) => Number(value).toLocaleString("en-US"),
              fmtNum: (value, digits) => Number(value).toFixed(digits === undefined ? 2 : digits),
              fmtInt: String,
              fmtTime: (value) => value,
              debounce: (fn) => fn,
              toast: () => {},
              confirmDialog: () => true,
            },
            state,
            api: {
              plans: async (runId) => { plansCalls.push(runId); return plansHandler(runId); },
              statsItems: async () => [],
              statsLocations: async () => [],
              listRuns: async () => [summary],
              getRun: async () => ({ ...detail, sightings: [] }),
              deleteRun: async () => null,
            },
          },
        };
        context.window = context;
        vm.createContext(context);
        vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), context);

        // The stats test is about lifecycle wiring.  Stub the unrelated sighting
        // editor and field-card surface while retaining the real comparison widget.
        context.App.runs.buildSightingsTable = (_sightings, opts) => {
          historySightingOpts = opts;
          return el("table", { class: "stub-sightings" }, []);
        };
        context.App.runs.reconcileSightingsTable = () => {};
        context.App.runs.makeSightingOpts = () => ({ onRowDeleted: () => {}, onRowUpdated: () => {} });
        context.App.runs.renderRunFieldsCard = (_detail, opts) => {
          historyFieldUpdated = opts.onUpdated;
          return el("div", { class: "stub-fields" }, []);
        };
        vm.runInContext(fs.readFileSync(process.argv[3], "utf8"), context);

        (async () => {
          const statsContainer = el("div", { id: "stats-content" }, []);
          document.body.appendChild(statsContainer);
          const activeWidget = context.App.runs.renderPlanComparisonWidget(40);
          document.body.appendChild(activeWidget);
          await flushTimers();

          context.App.stats.init();
          await context.App.stats.activate();
          const row = classNodes(statsContainer, "run-row")[0];
          assert(row, "stats activate renders history row");
          await row.dispatch("click");
          await flushTimers();
          const historyWidget = classNodes(statsContainer, "plan-comparison-widget")[0];
          assert(historyWidget, "history expansion creates real comparison widget");
          assert(plansCalls.includes(41), "history widget uses App.api.plans");
          const ids = classNodes(activeWidget, "plan-comparison-detail").map((node) => node.id)
            .concat(classNodes(historyWidget, "plan-comparison-detail").map((node) => node.id));
          assert.strictEqual(new Set(ids).size, 8, "active/history state has independent detail ids");
          assert.strictEqual(detailByPlayers(activeWidget, 1).hidden, true);
          assert.strictEqual(detailByPlayers(historyWidget, 1).hidden, true);
          await buttonByPlayers(activeWidget, 1).dispatch("click");
          assert.strictEqual(detailByPlayers(activeWidget, 1).hidden, false);
          assert.strictEqual(detailByPlayers(historyWidget, 1).hidden, true, "active expansion does not affect history state");

          async function expectAutoRecalculate(trigger, label) {
            const before = plansCalls.filter((runId) => runId === 41).length;
            trigger();
            assert.strictEqual(timers.size, 1, `${label} schedules one debounced recalculation`);
            await flushTimers();
            assert.strictEqual(plansCalls.filter((runId) => runId === 41).length, before + 1, `${label} calls plans`);
          }
          await expectAutoRecalculate(() => historyFieldUpdated({ ...detail, sightings: [] }), "field update");
          await expectAutoRecalculate(() => historySightingOpts.onRowUpdated({ uid: "history-update", price: 1 }), "sighting update");
          await expectAutoRecalculate(() => historySightingOpts.onRowDeleted({ uid: "history-delete", price: 1 }), "sighting delete");
          state.activeRun = { id: 41, sightings: [] };
          await expectAutoRecalculate(() => (events.sightingLive || []).forEach((listener) => listener({ run_id: 41 })), "live sighting");
          state.activeRun = null;
          await expectAutoRecalculate(() => (events.items || []).forEach((listener) => listener([])), "catalog update");

          // Keep the detached widget references: if either lifecycle path stops
          // calling destroy(), its late response renders this unique marker here.
          const collapseLate = deferred();
          const collapseMarker = "$4,100";
          plansHandler = async (runId) => runId === 41 ? collapseLate.promise : payload(runId);
          const pendingCollapse = historyWidget.recalculateNow();
          await settle();
          await row.dispatch("click");
          assert(!textOf(historyWidget).includes(collapseMarker), "collapse marker is absent before the late response");
          collapseLate.resolve(payload(41, 4100));
          await pendingCollapse;
          await settle();
          assert.strictEqual(classNodes(statsContainer, "plan-comparison-widget").length, 0, "collapse destroys history widget");
          assert(!textOf(historyWidget).includes(collapseMarker), "collapsed widget ignores a late response after destroy");

          plansHandler = async (runId) => payload(runId);
          await row.dispatch("click");
          await flushTimers();
          const reopenedWidget = classNodes(statsContainer, "plan-comparison-widget")[0];
          const activateLate = deferred();
          const activateMarker = "$4,200";
          plansHandler = async (runId) => runId === 41 ? activateLate.promise : payload(runId);
          const pendingActivate = reopenedWidget.recalculateNow();
          await settle();
          await context.App.stats.activate();
          assert(!textOf(reopenedWidget).includes(activateMarker), "activate marker is absent before the late response");
          activateLate.resolve(payload(41, 4200));
          await pendingActivate;
          await settle();
          assert.strictEqual(classNodes(statsContainer, "plan-comparison-widget").length, 0, "activate destroys stale history widget");
          assert(!textOf(reopenedWidget).includes(activateMarker), "activate-destroyed widget ignores a late response");
        })().catch((error) => {
          console.error(error && error.stack || error);
          process.exitCode = 1;
        });
        """
    )
    script_file = tmp_path / "plan_comparison_stats_wiring.js"
    script_file.write_text(script, encoding="utf-8")
    completed = subprocess.run(
        ["node", "--max-old-space-size=64", str(script_file), str(runs_js), str(stats_js)],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
