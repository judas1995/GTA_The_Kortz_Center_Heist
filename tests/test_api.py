"""API 層基本 smoke test：用獨立 tmp_path 建構 app，不碰真正的 data/。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.api import create_app


def make_client(tmp_path):
    app = create_app(base_dir=tmp_path)
    return TestClient(app)


def test_locations_and_items_crud(tmp_path):
    client = make_client(tmp_path)
    with client:
        resp = client.post("/api/locations", json={"name": "B1F-A", "floor": "B1F", "x": 0.1, "y": 0.2})
        assert resp.status_code == 201
        loc = resp.json()

        resp = client.post("/api/items", json={"name": "女公爵", "location_ids": [loc["id"]], "bag_pct": 20.0, "type": "secondary"})
        assert resp.status_code == 201
        item = resp.json()

        resp = client.get("/api/items")
        assert resp.status_code == 200
        assert len(resp.json()) == 1

        resp = client.delete(f"/api/locations/{loc['id']}")
        assert resp.status_code == 204

        resp = client.get(f"/api/items")
        assert resp.json()[0]["location_ids"] == []


def test_run_lifecycle_and_ocr_sighting(tmp_path):
    client = make_client(tmp_path)
    with client:
        client.post("/api/locations", json={"name": "B1F-A", "floor": "B1F", "x": 0.1, "y": 0.2})
        loc = client.get("/api/locations").json()[0]
        client.post("/api/items", json={"name": "女公爵", "location_ids": [loc["id"]], "bag_pct": 20.0, "type": "secondary"})

        resp = client.post("/api/runs", json={"players": 2, "note": "test"})
        assert resp.status_code == 201
        run = resp.json()

        # 開場中再開一次應該 409
        resp = client.post("/api/runs", json={"players": 1})
        assert resp.status_code == 409

        resp = client.post("/api/sightings/ocr", json={"raw_name": "女公爵", "price": 107500, "is_requested": True, "is_primary": False})
        assert resp.status_code == 200
        body = resp.json()
        assert body["recorded"] is True
        assert body["data"]["item_name"] == "女公爵"

        resp = client.get(f"/api/runs/{run['id']}")
        detail = resp.json()
        assert detail["sighting_count"] == 1
        assert detail["total_value"] == 107500

        resp = client.get(f"/api/optimizer/{run['id']}")
        opt = resp.json()
        assert opt["total_value"] == 107500

        resp = client.post(f"/api/runs/{run['id']}/end")
        assert resp.status_code == 200
        assert resp.json()["ended_at"] is not None

        resp = client.get("/api/export")
        assert resp.status_code == 200
        assert len(resp.json()["runs"]) == 1


def test_settings_roundtrip(tmp_path):
    client = make_client(tmp_path)
    with client:
        resp = client.get("/api/settings")
        assert resp.status_code == 200
        assert "ocr_region" in resp.json()

        resp = client.put("/api/settings", json={"ocr_region": {"x": 0.0, "y": 0.5, "w": 0.3, "h": 0.3}, "sound_enabled": False, "poll_interval": 1.0})
        assert resp.status_code == 200
        resp = client.get("/api/settings")
        assert resp.json()["sound_enabled"] is False


def test_ocr_sighting_discarded_without_active_run(tmp_path):
    client = make_client(tmp_path)
    with client:
        resp = client.post("/api/sightings/ocr", json={"raw_name": "任何東西", "price": 1, "is_requested": False, "is_primary": False})
        assert resp.status_code == 200
        assert resp.json()["recorded"] is False


def test_new_run_snapshots_economics_settings_and_defaults_to_purchased_cutter(tmp_path):
    client = make_client(tmp_path)
    with client:
        saved = client.put(
            "/api/settings",
            json={
                "cutter_purchase_cost": 70000,
                "postal_van_default_price": 120000,
            },
        )
        assert saved.status_code == 200

        run = client.post("/api/runs", json={"players": 2}).json()
        assert run["cutter_mode"] == "purchased"
        assert run["cutter_cost"] == 70000
        assert run["postal_van_enabled"] is False
        assert run["postal_van_price"] == 120000
        assert run["postal_van_price_confirmed"] is False
        assert run["primary_bonus_4x"] is False

        # 全域設定之後改掉，不得回溯改動這一場的快照。
        client.put(
            "/api/settings",
            json={
                "cutter_purchase_cost": 80000,
                "postal_van_default_price": 130000,
            },
        )
        unchanged = client.get(f"/api/runs/{run['id']}").json()
        assert unchanged["cutter_cost"] == 70000
        assert unchanged["postal_van_price"] == 120000


def test_optimizer_includes_primary_bonus_cutter_cost_postal_van_and_per_player(tmp_path):
    client = make_client(tmp_path)
    with client:
        cutter_loc = client.post(
                "/api/locations",
                json={"name": "B1F-A", "floor": "B1F", "requires_cutter": True},
        ).json()
        ordinary_loc = client.post(
            "/api/locations",
            json={"name": "B1F-B", "floor": "B1F"},
        ).json()
        thirty = client.post(
            "/api/items",
            json={
                "name": "一般 30% 物品",
                "location_ids": [cutter_loc["id"]],
                "bag_pct": 30,
                "type": "secondary",
            },
        ).json()
        seventy = client.post(
            "/api/items",
            json={
                "name": "一般 70% 物品",
                "location_ids": [ordinary_loc["id"]],
                "bag_pct": 70,
                "type": "secondary",
            },
        ).json()
        run = client.post("/api/runs", json={"players": 2}).json()
        client.post(
            "/api/sightings",
            json={"run_id": run["id"], "item_id": thirty["id"], "price": 130000},
        )
        client.post(
            "/api/sightings",
            json={"run_id": run["id"], "item_id": seventy["id"], "price": 200000},
        )
        client.put(
            f"/api/runs/{run['id']}",
            json={
                "primary_name": "測試主目標",
                "primary_price": 100000,
                "primary_bonus_4x": True,
                "postal_van_enabled": True,
                "postal_van_price": 150000,
            },
        )

        purchased = client.get(f"/api/optimizer/{run['id']}").json()
        # 2 個背包可把 30 + 70 + 郵局車 30 全帶走。
        assert purchased["secondary_value"] == 480000
        assert purchased["primary_value"] == 400000
        assert purchased["gross_value"] == 880000
        assert purchased["cutter_cost"] == 70000
        assert purchased["secondary_per_player"] == 240000
        assert purchased["per_player_value"] == 440000
        assert purchased["host_take"] == 370000
        assert "net_value" not in purchased
        assert purchased["has_estimates"] is True

        client.put(
            f"/api/runs/{run['id']}",
            json={"players": 1, "cutter_mode": "not_acquired"},
        )
        no_cutter = client.get(f"/api/optimizer/{run['id']}").json()
        selected_names = {row["item"]["name"] for row in no_cutter["selected"]}
        assert selected_names == {"郵局車", "一般 70% 物品"}
        assert [row["name"] for row in no_cutter["excluded_cutter_items"]] == ["一般 30% 物品"]
        assert no_cutter["cutter_cost"] == 0
        assert no_cutter["per_player_value"] == 750000


def test_price_comparison_uses_other_ended_runs_and_excludes_unconfirmed_postal(tmp_path):
    client = make_client(tmp_path)
    with client:
        item = client.post(
            "/api/items",
            json={"name": "女公爵", "bag_pct": 20, "type": "secondary"},
        ).json()

        for price in (100000, 200000):
            run = client.post("/api/runs", json={"players": 1}).json()
            client.put(
                f"/api/runs/{run['id']}",
                json={
                    "primary_name": "最後的放縱",
                    "primary_price": price,
                    "postal_van_enabled": True,
                    "postal_van_price": price,
                    "postal_van_price_confirmed": True,
                },
            )
            client.post(
                "/api/sightings",
                json={"run_id": run["id"], "item_id": item["id"], "price": price},
            )
            client.post(f"/api/runs/{run['id']}/end")

        current = client.post("/api/runs", json={"players": 1}).json()
        client.put(
            f"/api/runs/{current['id']}",
            json={
                "primary_name": "最後的放縱",
                "primary_price": 180000,
                "postal_van_enabled": True,
                "postal_van_price": 120000,
            },
        )
        client.post(
            "/api/sightings",
            json={"run_id": current["id"], "item_id": item["id"], "price": 180000},
        )
        detail = client.get(f"/api/runs/{current['id']}").json()

        item_cmp = detail["sightings"][0]["price_comparison"]
        assert item_cmp["sample_count"] == 2
        assert item_cmp["average"] == 150000
        assert round(item_cmp["percent"]) == 20

        primary_cmp = detail["primary_price_comparison"]
        assert primary_cmp["sample_count"] == 2
        assert primary_cmp["average"] == 150000
        assert round(primary_cmp["percent"]) == 20

        # 暫估郵局車不顯示比較；明確確認後才使用兩筆已結束樣本。
        assert detail["postal_van_price_comparison"] is None
        confirmed = client.put(
            f"/api/runs/{current['id']}",
            json={"postal_van_price_confirmed": True},
        ).json()
        postal_cmp = confirmed["postal_van_price_comparison"]
        assert postal_cmp["sample_count"] == 2
        assert postal_cmp["average"] == 150000
        assert round(postal_cmp["percent"]) == -20

        # 確認按鈕和輸入框的 debounce 可能相鄰送出相同價格；同值不得
        # 取消確認，只有真的改價才要回到暫估。
        same_price = client.put(
            f"/api/runs/{current['id']}",
            json={"postal_van_price": 120000},
        ).json()
        assert same_price["postal_van_price_confirmed"] is True
        changed_price = client.put(
            f"/api/runs/{current['id']}",
            json={"postal_van_price": 125000},
        ).json()
        assert changed_price["postal_van_price_confirmed"] is False


def test_ocr_pause_resume_and_run_lifecycle(tmp_path):
    client = make_client(tmp_path)
    with client:
        assert client.get("/api/ocr/control").json()["paused"] is True
        run = client.post("/api/runs", json={"players": 1}).json()
        assert client.get("/api/ocr/control").json() == {
            "paused": False,
            "active_run_id": run["id"],
        }

        assert client.post("/api/ocr/pause").json()["paused"] is True
        blocked = client.post(
            "/api/sightings/ocr",
            json={
                "raw_name": "暫停時不該記錄",
                "price": 123,
                "is_requested": False,
                "is_primary": False,
            },
        ).json()
        assert blocked == {"recorded": False, "reason": "ocr paused"}

        assert client.post("/api/ocr/resume").json()["paused"] is False
        recorded = client.post(
            "/api/sightings/ocr",
            json={
                "raw_name": "恢復後可以記錄",
                "price": 456,
                "is_requested": False,
                "is_primary": False,
            },
        ).json()
        assert recorded["recorded"] is True

        client.post(f"/api/runs/{run['id']}/end")
        assert client.get("/api/ocr/control").json()["paused"] is True


def test_app_startup_automatically_ends_old_active_run(tmp_path):
    from app import db

    conn = db.get_connection(tmp_path / "data" / "heist.db")
    old = db.create_run(
        conn,
        started_at="2026-07-30T20:00:00",
        cutter_mode="purchased",
        cutter_cost=70000,
    )
    conn.close()

    client = make_client(tmp_path)
    with client:
        assert client.get("/api/runs/active").json() is None
        ended = client.get(f"/api/runs/{old['id']}").json()
        assert ended["ended_at"] is not None
        assert client.get("/api/ocr/control").json()["paused"] is True


def test_calibration_screenshot(tmp_path, monkeypatch):
    """不實際擷取真實螢幕（避免 CI/無顯示器環境不穩定），改用假圖驗證回傳格式。

    L11：回應改成原始 PNG bytes（不再包 base64 JSON），前端改用 blob URL。
    """
    import io

    from PIL import Image

    from app import api as api_module

    fake_image = Image.new("RGB", (37, 21), color=(1, 2, 3))
    monkeypatch.setattr(api_module.ocr_capture, "capture_full_monitor", lambda *a, **kw: fake_image)

    client = make_client(tmp_path)
    with client:
        resp = client.get("/api/calibration/screenshot")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/png"
        decoded = Image.open(io.BytesIO(resp.content))
        assert decoded.size == (37, 21)


def test_calibration_screenshot_capture_failure(tmp_path, monkeypatch):
    from app import api as api_module

    def boom(*a, **kw):
        raise RuntimeError("no monitor")

    monkeypatch.setattr(api_module.ocr_capture, "capture_full_monitor", boom)

    client = make_client(tmp_path)
    with client:
        resp = client.get("/api/calibration/screenshot")
        assert resp.status_code == 500


def test_calibration_test_endpoint_mocked(tmp_path, monkeypatch):
    """H4：POST /api/calibration/test 在無 OCR 環境（測試中）要能被 mock。
    驗證回應包含裁切圖、full_text、以及 parse_notifications 的結果。"""
    import re

    from PIL import Image

    from app import api as api_module
    from app.ocr.parser import OcrLine, OcrResult, OcrWord

    fake_image = Image.new("RGB", (100, 50), color=(10, 20, 30))
    monkeypatch.setattr(api_module.ocr_capture, "capture_region", lambda *a, **kw: fake_image)

    def _make_line(text, y):
        # 與 tests/test_parser.py 的 _make_line 相同邏輯：word 拆分要能還原
        # 出完整的 line.text，否則 parser 的字元偏移量換算會對不上。
        words = []
        x = 0.0
        for tok in re.findall(r"\d+|.", text):
            w = 20.0 if len(tok) == 1 else 20.0 * len(tok) * 0.6
            words.append(OcrWord(text=tok, x=x, y=y, w=w, h=20.0))
            x += w + 2.0
        return OcrLine(text=text, words=words)

    line1 = _make_line("您偵察了次要目標:女公爵", y=0)
    line2 = _make_line("價值:107500元", y=30)

    async def fake_recognize_async(image, **kwargs):
        return OcrResult(lines=[line1, line2])

    monkeypatch.setattr(api_module.ocr_engine, "recognize_async", fake_recognize_async)

    client = make_client(tmp_path)
    with client:
        resp = client.post("/api/calibration/test")
        assert resp.status_code == 200
        body = resp.json()
        assert isinstance(body["image_base64"], str) and len(body["image_base64"]) > 0
        assert "女公爵" in body["full_text"]
        all_words = line1.words + line2.words
        assert body["notifications"] == [
            {
                "name": "女公爵", "price": 107500, "is_primary": False, "is_requested": False,
                "bbox": {
                    "left": min(w.x for w in all_words),
                    "top": min(w.y for w in all_words),
                    "right": max(w.x + w.w for w in all_words),
                    "bottom": max(w.y + w.h for w in all_words),
                },
            }
        ]


def test_calibration_test_endpoint_ocr_failure(tmp_path, monkeypatch):
    from PIL import Image

    from app import api as api_module

    fake_image = Image.new("RGB", (10, 10))
    monkeypatch.setattr(api_module.ocr_capture, "capture_region", lambda *a, **kw: fake_image)

    async def boom(image, **kwargs):
        raise RuntimeError("OCR 引擎不可用")

    monkeypatch.setattr(api_module.ocr_engine, "recognize_async", boom)

    client = make_client(tmp_path)
    with client:
        resp = client.post("/api/calibration/test")
        assert resp.status_code == 500


def test_list_monitors_endpoint(tmp_path, monkeypatch):
    """M7：列出可用螢幕給設定頁下拉選單。"""
    from app import api as api_module

    monkeypatch.setattr(
        api_module.ocr_capture,
        "list_monitors",
        lambda: [{"index": 1, "left": 0, "top": 0, "width": 2560, "height": 1440}],
    )
    client = make_client(tmp_path)
    with client:
        resp = client.get("/api/monitors")
        assert resp.status_code == 200
        assert resp.json() == [{"index": 1, "left": 0, "top": 0, "width": 2560, "height": 1440}]


def test_delete_item_with_existing_sightings_preserves_history(tmp_path):
    """H3：刪除已有偵察紀錄的展品，不應該讓 FK 約束炸出 500——既有紀錄要
    被保留（item_id 清成 NULL、raw_text 補回展品名稱），只是展品本身被刪除。"""
    client = make_client(tmp_path)
    with client:
        loc = client.post("/api/locations", json={"name": "B1F-A", "floor": "B1F", "x": 0.1, "y": 0.2}).json()
        item = client.post(
            "/api/items",
            json={"name": "女公爵", "location_ids": [loc["id"]], "bag_pct": 20.0, "type": "secondary"},
        ).json()
        run = client.post("/api/runs", json={"players": 1, "note": ""}).json()
        client.post(
            "/api/sightings/ocr",
            json={"raw_name": "女公爵", "price": 107500, "is_requested": False, "is_primary": False},
        )

        resp = client.delete(f"/api/items/{item['id']}")
        assert resp.status_code == 204

        detail = client.get(f"/api/runs/{run['id']}").json()
        assert detail["sighting_count"] == 1  # 紀錄還在
        sighting = detail["sightings"][0]
        assert sighting["item_id"] is None
        assert sighting["raw_text"] == "女公爵"  # 保留展品名稱供事後辨識


def test_end_run_twice_returns_409_and_does_not_overwrite_ended_at(tmp_path):
    """L13：已結束的場次再呼叫一次 end_run，不應該悄悄把 ended_at 覆寫成新時間。"""
    client = make_client(tmp_path)
    with client:
        run = client.post("/api/runs", json={"players": 1, "note": ""}).json()
        resp1 = client.post(f"/api/runs/{run['id']}/end")
        assert resp1.status_code == 200
        first_ended_at = resp1.json()["ended_at"]

        resp2 = client.post(f"/api/runs/{run['id']}/end")
        assert resp2.status_code == 409

        detail = client.get(f"/api/runs/{run['id']}").json()
        assert detail["ended_at"] == first_ended_at


def test_rename_item_to_existing_name_returns_409(tmp_path):
    """M11：改名撞到既有名稱時回 409（可讀訊息），不是 500。"""
    client = make_client(tmp_path)
    with client:
        client.post("/api/items", json={"name": "女公爵", "bag_pct": 20.0, "type": "secondary"})
        item_b = client.post("/api/items", json={"name": "古董手鐲", "bag_pct": 10.0, "type": "secondary"}).json()

        resp = client.put(f"/api/items/{item_b['id']}", json={"name": "女公爵"})
        assert resp.status_code == 409
        assert "detail" in resp.json()

        # 改回自己原本的名字（沒有變化）不應該被當成衝突。
        resp2 = client.put(f"/api/items/{item_b['id']}", json={"name": "古董手鐲"})
        assert resp2.status_code == 200


def test_rename_location_to_existing_name_returns_409(tmp_path):
    client = make_client(tmp_path)
    with client:
        client.post("/api/locations", json={"name": "B1F-A", "floor": "B1F"})
        loc_b = client.post("/api/locations", json={"name": "B1F-B", "floor": "B1F"}).json()

        resp = client.put(f"/api/locations/{loc_b['id']}", json={"name": "B1F-A"})
        assert resp.status_code == 409


def test_run_create_players_out_of_bounds_rejected(tmp_path):
    """L3：players 應有上下界，超出範圍回 422 而不是靜默存下不合理的值。"""
    client = make_client(tmp_path)
    with client:
        resp = client.post("/api/runs", json={"players": 0, "note": ""})
        assert resp.status_code == 422
        resp2 = client.post("/api/runs", json={"players": 99, "note": ""})
        assert resp2.status_code == 422


def test_run_create_players_non_numeric_rejected(tmp_path):
    """L-6（第二輪 review）：players 送非數字（例如使用者手動打的字串）也應
    該回 422，而不是被 Pydantic/FastAPI 以外的路徑意外接受。"""
    client = make_client(tmp_path)
    with client:
        resp = client.post("/api/runs", json={"players": "abc", "note": ""})
        assert resp.status_code == 422

        run = client.post("/api/runs", json={"players": 1, "note": ""}).json()
        resp2 = client.put(f"/api/runs/{run['id']}", json={"players": "abc"})
        assert resp2.status_code == 422

        resp3 = client.get(f"/api/optimizer/{run['id']}?players=abc")
        assert resp3.status_code == 422


def test_item_bag_pct_out_of_bounds_rejected(tmp_path):
    """L-5（第二輪 review）：bag_pct 是背包容量占比，語意上不該小於 0 或
    大於 100——編輯模式的輸入框原本沒有下界，可以打入 -5 讓 CP 值變負、
    optimizer 容量計算跟著錯亂。建立與更新兩個入口都要擋。"""
    client = make_client(tmp_path)
    with client:
        resp = client.post("/api/items", json={"name": "負占比展品", "bag_pct": -5.0, "type": "secondary"})
        assert resp.status_code == 422
        resp2 = client.post("/api/items", json={"name": "超額占比展品", "bag_pct": 150.0, "type": "secondary"})
        assert resp2.status_code == 422

        item = client.post("/api/items", json={"name": "女公爵", "bag_pct": 20.0, "type": "secondary"}).json()
        resp3 = client.put(f"/api/items/{item['id']}", json={"bag_pct": -1.0})
        assert resp3.status_code == 422
        resp4 = client.put(f"/api/items/{item['id']}", json={"bag_pct": 100.5})
        assert resp4.status_code == 422

        # 邊界值 0 / 100 本身應該合法（不是排除性區間）。
        resp5 = client.put(f"/api/items/{item['id']}", json={"bag_pct": 0.0})
        assert resp5.status_code == 200
        resp6 = client.put(f"/api/items/{item['id']}", json={"bag_pct": 100.0})
        assert resp6.status_code == 200


def test_sighting_update_allows_recorded_at(tmp_path):
    """L6：SightingUpdate 應該開放 recorded_at 可編輯（SPEC §4：所有欄位皆可
    手動編輯）。"""
    client = make_client(tmp_path)
    with client:
        client.post("/api/runs", json={"players": 1, "note": ""})
        resp = client.post(
            "/api/sightings/ocr",
            json={"raw_name": "任何東西", "price": 1, "is_requested": False, "is_primary": False},
        )
        # 沒有目錄可比對，item_id 會是 None，但仍會建立一筆紀錄。
        assert resp.json()["recorded"] is True
        uid = resp.json()["data"]["uid"]

        resp2 = client.put(f"/api/sightings/{uid}", json={"recorded_at": "2026-01-01T00:00:00"})
        assert resp2.status_code == 200
        assert resp2.json()["recorded_at"] == "2026-01-01T00:00:00"


def test_settings_boundary_validation(tmp_path):
    """M9：settings 的伺服端邊界檢查——poll_interval / ocr_region 超出範圍應
    回 422，不是被靜默接受。"""
    client = make_client(tmp_path)
    with client:
        resp = client.put("/api/settings", json={"poll_interval": 0.01})
        assert resp.status_code == 422

        resp2 = client.put("/api/settings", json={"ocr_region": {"x": 1.5, "y": 0, "w": 0.2, "h": 0.2}})
        assert resp2.status_code == 422


def test_websocket_connects_without_origin_header(tmp_path):
    client = make_client(tmp_path)
    with client:
        with client.websocket_connect("/ws"):
            pass  # 沒有丟例外就算成功連上


def test_websocket_rejects_cross_origin(tmp_path):
    """L10：帶著不相干的 Origin 連進來的 WS 應該被拒絕，避免其他網頁背景
    偷偷監聽本機資料。"""
    import pytest
    from starlette.websockets import WebSocketDisconnect

    client = make_client(tmp_path)
    with client:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws", headers={"origin": "http://evil.example.com"}):
                pass


def test_optimizer_players_query_override_is_what_if_only(tmp_path):
    """增補（第二輪 #3）：?players=N 覆蓋計算用人數，但不可以寫回 run.players
    （純 what-if），拿掉 query 時仍照 run 原本的人數計算。"""
    client = make_client(tmp_path)
    with client:
        loc1 = client.post("/api/locations", json={"name": "B1F-A", "floor": "B1F", "x": 0.1, "y": 0.2}).json()
        loc2 = client.post("/api/locations", json={"name": "B1F-B", "floor": "B1F", "x": 0.2, "y": 0.3}).json()
        client.post("/api/items", json={"name": "女公爵", "location_ids": [loc1["id"]], "bag_pct": 90.0, "type": "secondary"})
        client.post("/api/items", json={"name": "古董手鐲", "location_ids": [loc2["id"]], "bag_pct": 90.0, "type": "secondary"})

        run = client.post("/api/runs", json={"players": 1, "note": ""}).json()
        client.post("/api/sightings/ocr", json={"raw_name": "女公爵", "price": 100, "is_requested": False, "is_primary": False})
        client.post("/api/sightings/ocr", json={"raw_name": "古董手鐲", "price": 100, "is_requested": False, "is_primary": False})
        client.post(f"/api/runs/{run['id']}/end")

        # 兩件各佔 90% 容量，1 個背包只能塞下 1 件。
        resp1 = client.get(f"/api/optimizer/{run['id']}")
        assert resp1.json()["total_value"] == 100

        # 用 players=2 what-if：兩個背包應該可以兩件都塞下。
        resp2 = client.get(f"/api/optimizer/{run['id']}?players=2")
        assert resp2.json()["total_value"] == 200

        # run.players 完全沒被 what-if 呼叫改掉。
        detail = client.get(f"/api/runs/{run['id']}").json()
        assert detail["players"] == 1

        # 超出範圍應該 422。
        resp3 = client.get(f"/api/optimizer/{run['id']}?players=9")
        assert resp3.status_code == 422


def test_stats_items_includes_cp_min_and_max(tmp_path):
    """增補（第二輪 #5）：GET /api/stats/items 除了既有 cp_value（平均價格 ÷
    占比）外，加 cp_min/cp_max（分別用最低/最高價格 ÷ 占比）。"""
    client = make_client(tmp_path)
    with client:
        loc = client.post("/api/locations", json={"name": "B1F-A", "floor": "B1F", "x": 0.1, "y": 0.2}).json()
        client.post("/api/items", json={"name": "女公爵", "location_ids": [loc["id"]], "bag_pct": 20.0, "type": "secondary"})
        client.post("/api/items", json={"name": "無占比展品", "bag_pct": 0.0, "type": "secondary"})

        run = client.post("/api/runs", json={"players": 1, "note": ""}).json()
        client.post("/api/sightings/ocr", json={"raw_name": "女公爵", "price": 100000, "is_requested": False, "is_primary": False})
        client.post("/api/sightings/ocr", json={"raw_name": "無占比展品", "price": 50000, "is_requested": False, "is_primary": False})
        # 已有進行中場次，先結束上一場才能開新場次記第二筆價格樣本。
        client.post(f"/api/runs/{run['id']}/end")
        client.post("/api/runs", json={"players": 1, "note": ""})
        client.post("/api/sightings/ocr", json={"raw_name": "女公爵", "price": 120000, "is_requested": False, "is_primary": False})

        stats = {row["name"]: row for row in client.get("/api/stats/items").json()}
        duchess = stats["女公爵"]
        assert duchess["price_min"] == 100000
        assert duchess["price_max"] == 120000
        assert duchess["cp_min"] == 100000 / 20.0
        assert duchess["cp_max"] == 120000 / 20.0
        assert duchess["cp_value"] == (100000 + 120000) / 2 / 20.0

        # bag_pct=0（無效占比）即使有價格樣本，cp 系列欄位仍一律 None。
        no_bag = stats["無占比展品"]
        assert no_bag["price_min"] == 50000
        assert no_bag["cp_value"] is None
        assert no_bag["cp_min"] is None
        assert no_bag["cp_max"] is None


def test_stats_items_single_sample_cp_min_avg_max_all_equal(tmp_path):
    """L-6（第二輪 review）：只有一筆價格樣本時，min/avg/max 理當是同一個
    數字，cp_min == cp_value == cp_max 也應該相等（不是三個各自獨立算出來、
    剛好數值相同——這裡直接驗證三者確實一致，防止之後改動算法時不小心讓
    單樣本情境出現浮點誤差或欄位錯置）。"""
    client = make_client(tmp_path)
    with client:
        loc = client.post("/api/locations", json={"name": "B1F-A", "floor": "B1F", "x": 0.1, "y": 0.2}).json()
        client.post("/api/items", json={"name": "女公爵", "location_ids": [loc["id"]], "bag_pct": 25.0, "type": "secondary"})
        client.post("/api/runs", json={"players": 1, "note": ""})
        client.post("/api/sightings/ocr", json={"raw_name": "女公爵", "price": 100000, "is_requested": False, "is_primary": False})

        row = next(r for r in client.get("/api/stats/items").json() if r["name"] == "女公爵")
        assert row["price_min"] == row["price_avg"] == row["price_max"] == 100000
        assert row["cp_min"] == row["cp_value"] == row["cp_max"] == 100000 / 25.0


def test_stats_items_zero_price_sighting_excluded_from_price_aggregates(tmp_path):
    """L-6（第二輪 review）：price=0 目前的行為——services.stats_items() 只把
    ``price > 0`` 的樣本納入 min/avg/max（0 通常代表「OCR 抓到但價格還沒讀出
    來 / 尚未填」，不是一個真實的成交價），這裡把現行行為釘成迴歸測試：
    - 只有一筆 price=0 的樣本時，price_min/avg/max/cp 系列全部是 None
      （出現次數 sighting_count 仍然計入這一筆，因為那是「有沒有看到」的
      統計，跟「賣多少錢」的統計是分開的兩件事）。
    - 之後如果補進一筆非 0 價格，0 那筆依然不影響 min/avg/max。"""
    client = make_client(tmp_path)
    with client:
        loc = client.post("/api/locations", json={"name": "B1F-A", "floor": "B1F", "x": 0.1, "y": 0.2}).json()
        client.post("/api/items", json={"name": "女公爵", "location_ids": [loc["id"]], "bag_pct": 25.0, "type": "secondary"})

        run = client.post("/api/runs", json={"players": 1, "note": ""}).json()
        client.post("/api/sightings/ocr", json={"raw_name": "女公爵", "price": 0, "is_requested": False, "is_primary": False})

        row = next(r for r in client.get("/api/stats/items").json() if r["name"] == "女公爵")
        assert row["sighting_count"] == 1
        assert row["price_min"] is None
        assert row["price_avg"] is None
        assert row["price_max"] is None
        assert row["cp_value"] is None

        # 場內去重是依「同點位」，同一個點位再記一筆非 0 價格會更新同一筆
        # sighting（見 services.record_sighting），先結束這場、開新場次才能
        # 累積第二筆獨立的價格樣本。
        client.post(f"/api/runs/{run['id']}/end")
        client.post("/api/runs", json={"players": 1, "note": ""})
        client.post("/api/sightings/ocr", json={"raw_name": "女公爵", "price": 80000, "is_requested": False, "is_primary": False})

        row2 = next(r for r in client.get("/api/stats/items").json() if r["name"] == "女公爵")
        assert row2["sighting_count"] == 2
        assert row2["price_min"] == row2["price_avg"] == row2["price_max"] == 80000


def _fake_jpeg_b64(color=(200, 50, 50)) -> str:
    """組一張小張真實可解碼的 JPEG，base64 編碼——模擬 watcher 送出的
    ``shot_b64``（不是隨便的假字串，這樣測試也順便驗證後端真的把它當
    JPEG bytes 寫進磁碟，而不是原封不動存一段亂碼）。"""
    import base64
    import io

    from PIL import Image

    img = Image.new("RGB", (12, 8), color=color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("ascii")


# ---------------------------------------------------------------------------
# 增補（截圖佐證）
# ---------------------------------------------------------------------------

def test_ocr_sighting_with_shot_b64_saves_file_and_sets_has_shot(tmp_path):
    """POST /api/sightings/ocr 帶 shot_b64 時，應該把截圖存成
    data/shots/<uid>.jpg，且回傳的 sighting has_shot=True。"""
    client = make_client(tmp_path)
    with client:
        client.post("/api/runs", json={"players": 1, "note": ""})
        resp = client.post(
            "/api/sightings/ocr",
            json={
                "raw_name": "任何東西", "price": 100, "is_requested": False,
                "is_primary": False, "shot_b64": _fake_jpeg_b64(),
            },
        )
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["has_shot"] is True
        uid = data["uid"]

        shot_path = tmp_path / "data" / "shots" / f"{uid}.jpg"
        assert shot_path.is_file()
        assert shot_path.stat().st_size > 0

        # 列表 API 也要看得到 has_shot（前端靠這個欄位決定要不要顯示相機圖示）。
        run_id = client.get("/api/runs/active").json()["id"]
        detail = client.get(f"/api/runs/{run_id}").json()
        assert detail["sightings"][0]["has_shot"] is True


def test_ocr_sighting_without_shot_b64_has_shot_false(tmp_path):
    """沒有帶 shot_b64（例如設定關閉截圖時的 watcher）：has_shot 應該是 False，
    且不應該產生任何截圖檔案。"""
    client = make_client(tmp_path)
    with client:
        client.post("/api/runs", json={"players": 1, "note": ""})
        resp = client.post(
            "/api/sightings/ocr",
            json={"raw_name": "任何東西", "price": 100, "is_requested": False, "is_primary": False},
        )
        data = resp.json()["data"]
        assert data["has_shot"] is False
        assert not (tmp_path / "data" / "shots").exists() or not list((tmp_path / "data" / "shots").glob("*.jpg"))


def test_manual_sighting_has_shot_false():
    """手動新增的紀錄沒有截圖：has_shot 應該是 False，前端顯示淡色「—」。"""
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as td:
        client = make_client(Path(td))
        with client:
            run = client.post("/api/runs", json={"players": 1, "note": ""}).json()
            resp = client.post(
                "/api/sightings",
                json={"run_id": run["id"], "raw_text": "手動輸入", "price": 500, "is_requested": False},
            )
            assert resp.status_code == 201
            assert resp.json()["has_shot"] is False


def test_get_sighting_shot_returns_404_when_missing(tmp_path):
    """沒有截圖（或 sighting 根本不存在）時，GET .../shot 應回 404。"""
    client = make_client(tmp_path)
    with client:
        client.post("/api/runs", json={"players": 1, "note": ""})
        resp = client.post(
            "/api/sightings/ocr",
            json={"raw_name": "任何東西", "price": 1, "is_requested": False, "is_primary": False},
        )
        uid = resp.json()["data"]["uid"]

        # 這筆紀錄存在，但沒有截圖（沒帶 shot_b64）。
        shot_resp = client.get(f"/api/sightings/{uid}/shot")
        assert shot_resp.status_code == 404

        # 完全不存在的 uid（合法格式但查無此紀錄）也是 404。
        import uuid

        shot_resp2 = client.get(f"/api/sightings/{uuid.uuid4()}/shot")
        assert shot_resp2.status_code == 404


def test_get_sighting_shot_returns_jpeg_bytes_when_present(tmp_path):
    client = make_client(tmp_path)
    with client:
        client.post("/api/runs", json={"players": 1, "note": ""})
        resp = client.post(
            "/api/sightings/ocr",
            json={
                "raw_name": "任何東西", "price": 1, "is_requested": False,
                "is_primary": False, "shot_b64": _fake_jpeg_b64(),
            },
        )
        uid = resp.json()["data"]["uid"]

        shot_resp = client.get(f"/api/sightings/{uid}/shot")
        assert shot_resp.status_code == 200
        assert shot_resp.headers["content-type"] == "image/jpeg"
        assert len(shot_resp.content) > 0

        from PIL import Image
        import io

        decoded = Image.open(io.BytesIO(shot_resp.content))
        assert decoded.size == (12, 8)


def test_get_sighting_shot_rejects_invalid_uid_format(tmp_path):
    """H：uid 必須先驗證為合法 UUID 格式才能組檔案路徑，防止路徑穿越
    （例如試圖用 ../ 跳出 data/shots/ 目錄讀取任意檔案）。不合法格式一律
    當成「沒有這張截圖」回 404，不是 400/500（不額外洩漏格式檢查的細節）。"""
    client = make_client(tmp_path)
    with client:
        for bad_uid in ["../../heist", "not-a-uuid", "..%2F..%2Fheist.db", "1234"]:
            resp = client.get(f"/api/sightings/{bad_uid}/shot")
            assert resp.status_code == 404, bad_uid


def test_delete_sighting_deletes_shot_file(tmp_path):
    client = make_client(tmp_path)
    with client:
        client.post("/api/runs", json={"players": 1, "note": ""})
        resp = client.post(
            "/api/sightings/ocr",
            json={
                "raw_name": "任何東西", "price": 1, "is_requested": False,
                "is_primary": False, "shot_b64": _fake_jpeg_b64(),
            },
        )
        uid = resp.json()["data"]["uid"]
        shot_path = tmp_path / "data" / "shots" / f"{uid}.jpg"
        assert shot_path.is_file()

        del_resp = client.delete(f"/api/sightings/{uid}")
        assert del_resp.status_code == 204
        assert not shot_path.exists()


def test_delete_run_deletes_all_shot_files(tmp_path):
    client = make_client(tmp_path)
    with client:
        loc1 = client.post("/api/locations", json={"name": "B1F-A", "floor": "B1F", "x": 0.1, "y": 0.2}).json()
        loc2 = client.post("/api/locations", json={"name": "B1F-B", "floor": "B1F", "x": 0.2, "y": 0.3}).json()
        client.post("/api/items", json={"name": "女公爵", "location_ids": [loc1["id"]], "bag_pct": 20.0, "type": "secondary"})
        client.post("/api/items", json={"name": "古董手鐲", "location_ids": [loc2["id"]], "bag_pct": 10.0, "type": "secondary"})

        run = client.post("/api/runs", json={"players": 1, "note": ""}).json()
        r1 = client.post(
            "/api/sightings/ocr",
            json={"raw_name": "女公爵", "price": 1, "is_requested": False, "is_primary": False, "shot_b64": _fake_jpeg_b64()},
        ).json()["data"]
        r2 = client.post(
            "/api/sightings/ocr",
            json={"raw_name": "古董手鐲", "price": 1, "is_requested": False, "is_primary": False, "shot_b64": _fake_jpeg_b64()},
        ).json()["data"]

        shots_dir = tmp_path / "data" / "shots"
        assert (shots_dir / f"{r1['uid']}.jpg").is_file()
        assert (shots_dir / f"{r2['uid']}.jpg").is_file()

        del_resp = client.delete(f"/api/runs/{run['id']}")
        assert del_resp.status_code == 204
        assert not (shots_dir / f"{r1['uid']}.jpg").exists()
        assert not (shots_dir / f"{r2['uid']}.jpg").exists()


def test_ocr_sighting_dedup_overwrite_replaces_shot_file(tmp_path):
    """場內去重更新既有紀錄時（同點位再次命中），截圖也要一併覆蓋成最新的
    ——同一個 uid，檔案內容應該變成第二次的截圖，不是保留第一次的舊圖。"""
    client = make_client(tmp_path)
    with client:
        loc = client.post("/api/locations", json={"name": "B1F-A", "floor": "B1F", "x": 0.1, "y": 0.2}).json()
        client.post("/api/items", json={"name": "女公爵", "location_ids": [loc["id"]], "bag_pct": 20.0, "type": "secondary"})
        client.post("/api/runs", json={"players": 1, "note": ""})

        first = client.post(
            "/api/sightings/ocr",
            json={"raw_name": "女公爵", "price": 100, "is_requested": False, "is_primary": False, "shot_b64": _fake_jpeg_b64((10, 10, 10))},
        ).json()["data"]
        shot_path = tmp_path / "data" / "shots" / f"{first['uid']}.jpg"
        first_bytes = shot_path.read_bytes()

        second = client.post(
            "/api/sightings/ocr",
            json={"raw_name": "女公爵", "price": 200, "is_requested": False, "is_primary": False, "shot_b64": _fake_jpeg_b64((250, 250, 250))},
        ).json()["data"]
        assert second["uid"] == first["uid"]  # 同一筆被更新
        second_bytes = shot_path.read_bytes()
        assert second_bytes != first_bytes  # 檔案內容真的被換成新的


def test_ocr_sighting_shot_b64_ignored_when_save_screenshots_disabled(tmp_path):
    """設定關閉截圖時，即使 body 帶了 shot_b64（例如舊 watcher 進程還沒重讀
    設定），後端也不應該存檔或標記 has_shot。"""
    client = make_client(tmp_path)
    with client:
        client.put("/api/settings", json={"save_screenshots": False})
        client.post("/api/runs", json={"players": 1, "note": ""})
        resp = client.post(
            "/api/sightings/ocr",
            json={
                "raw_name": "任何東西", "price": 1, "is_requested": False,
                "is_primary": False, "shot_b64": _fake_jpeg_b64(),
            },
        )
        data = resp.json()["data"]
        assert data["has_shot"] is False
        assert not (tmp_path / "data" / "shots" / f"{data['uid']}.jpg").exists()


def test_shots_stats_endpoint(tmp_path):
    client = make_client(tmp_path)
    with client:
        resp = client.get("/api/shots/stats")
        assert resp.status_code == 200
        assert resp.json() == {"count": 0, "total_bytes": 0}

        client.post("/api/runs", json={"players": 1, "note": ""})
        client.post(
            "/api/sightings/ocr",
            json={"raw_name": "任何東西", "price": 1, "is_requested": False, "is_primary": False, "shot_b64": _fake_jpeg_b64()},
        )
        resp2 = client.get("/api/shots/stats")
        body = resp2.json()
        assert body["count"] == 1
        assert body["total_bytes"] > 0


def test_shots_cleanup_deletes_old_files_and_syncs_has_shot(tmp_path):
    """POST /api/shots/cleanup?days=N：刪除「檔案 mtime 早於 N 天前」的截圖，
    回傳刪除數量與釋放空間，並把對應 sighting 的 has_shot 同步改回 False。"""
    import os
    import time

    client = make_client(tmp_path)
    with client:
        client.post("/api/runs", json={"players": 1, "note": ""})
        resp = client.post(
            "/api/sightings/ocr",
            json={"raw_name": "舊的", "price": 1, "is_requested": False, "is_primary": False, "shot_b64": _fake_jpeg_b64()},
        )
        uid = resp.json()["data"]["uid"]
        shot_path = tmp_path / "data" / "shots" / f"{uid}.jpg"
        assert shot_path.is_file()

        # 把檔案的最後修改時間改成 40 天前，模擬「舊截圖」。
        old_time = time.time() - 40 * 86400
        os.utime(shot_path, (old_time, old_time))

        # days=90：還沒到清理門檻，不應該被刪。
        resp_keep = client.post("/api/shots/cleanup?days=90")
        assert resp_keep.status_code == 200
        assert resp_keep.json()["deleted_count"] == 0
        assert shot_path.is_file()

        # days=30：早於門檻，應該被刪，且 has_shot 同步改回 False。
        resp_clean = client.post("/api/shots/cleanup?days=30")
        assert resp_clean.status_code == 200
        body = resp_clean.json()
        assert body["deleted_count"] == 1
        assert body["freed_bytes"] > 0
        assert not shot_path.exists()

        run_id = client.get("/api/runs/active").json()["id"]
        detail = client.get(f"/api/runs/{run_id}").json()
        assert detail["sightings"][0]["has_shot"] is False


def test_shots_cleanup_rejects_negative_days(tmp_path):
    client = make_client(tmp_path)
    with client:
        resp = client.post("/api/shots/cleanup?days=-1")
        assert resp.status_code == 422


def test_settings_save_screenshots_roundtrip(tmp_path):
    """設定頁新增 save_screenshots 開關（預設開），可讀寫。"""
    client = make_client(tmp_path)
    with client:
        resp = client.get("/api/settings")
        assert resp.json()["save_screenshots"] is True

        resp2 = client.put(
            "/api/settings",
            json={"ocr_region": {"x": 0.0, "y": 0.5, "w": 0.3, "h": 0.3}, "save_screenshots": False},
        )
        assert resp2.status_code == 200
        assert resp2.json()["save_screenshots"] is False

        resp3 = client.get("/api/settings")
        assert resp3.json()["save_screenshots"] is False


def test_settings_ocr_engine_roundtrip_and_validation(tmp_path):
    """增補（更換 OCR 引擎）：ocr_engine 預設值可切換、不合法值一律 422
    （沿用既有 Settings pydantic 驗證機制）。預設引擎依分支而異
    （main=rapidocr、win-ocr-only=windows），因此對照常數而非寫死字串。"""
    from app import config as config_module

    client = make_client(tmp_path)
    with client:
        resp = client.get("/api/settings")
        # 預設引擎依分支而異（main=rapidocr、win-ocr-only=windows），
        # 對照 config 的預設值而不是寫死字串。
        assert resp.json()["ocr_engine"] == config_module.DEFAULT_SETTINGS["ocr_engine"]

        resp2 = client.put(
            "/api/settings",
            json={"ocr_region": {"x": 0.0, "y": 0.5, "w": 0.3, "h": 0.3}, "ocr_engine": "windows"},
        )
        assert resp2.status_code == 200
        assert resp2.json()["ocr_engine"] == "windows"

        resp3 = client.get("/api/settings")
        assert resp3.json()["ocr_engine"] == "windows"

        resp4 = client.put(
            "/api/settings",
            json={"ocr_region": {"x": 0.0, "y": 0.5, "w": 0.3, "h": 0.3}, "ocr_engine": "tesseract"},
        )
        assert resp4.status_code == 422


def test_settings_ocr_region_partial_override_deep_merges_with_defaults(tmp_path):
    """M9：settings.json 只存了部分 ocr_region 欄位時，load_settings 應該
    深層合併，不遺失其餘預設欄位（原本的淺層 dict.update 會整包覆蓋）。"""
    from app import config as config_module

    config_module.save_settings({"ocr_region": {"x": 0.1}}, tmp_path)
    loaded = config_module.load_settings(tmp_path)
    assert loaded["ocr_region"]["x"] == 0.1
    assert loaded["ocr_region"]["y"] == config_module.DEFAULT_SETTINGS["ocr_region"]["y"]
    assert loaded["ocr_region"]["w"] == config_module.DEFAULT_SETTINGS["ocr_region"]["w"]


# ---------------------------------------------------------------------------
# Opus 5 REVIEW-3.md 修復回歸測試
# ---------------------------------------------------------------------------

def test_ocr_sighting_dedup_update_without_new_shot_clears_stale_shot(tmp_path):
    """HIGH-1 回歸：場內去重更新既有紀錄時，若這次沒有成功寫入新截圖
    （沒帶 shot_b64／截圖開關關閉／存檔失敗），必須刪除舊截圖檔並把
    has_shot 改回 False——絕不能讓佐證顯示跟目前資料兜不起來的舊圖。
    複現 review 的三步驟：第 1 次帶圖建立、第 2 次去重更新但不帶圖、
    第 3 次關閉 save_screenshots 後再更新一次。"""
    client = make_client(tmp_path)
    with client:
        client.post("/api/runs", json={"players": 1, "note": ""})

        # 第 1 次：price=100，帶截圖 -> has_shot True，存成圖 A。
        resp1 = client.post(
            "/api/sightings/ocr",
            json={
                "raw_name": "女公爵", "price": 100, "is_requested": False,
                "is_primary": False, "shot_b64": _fake_jpeg_b64((10, 10, 10)),
            },
        )
        data1 = resp1.json()["data"]
        uid = data1["uid"]
        assert data1["has_shot"] is True
        shot_path = tmp_path / "data" / "shots" / f"{uid}.jpg"
        assert shot_path.is_file()

        # 第 2 次：同名稱再次命中（場內去重，同一個 uid），price=999，這次
        # 「沒有」帶 shot_b64（模擬裁圖失敗/watcher 跳過這一格）——舊圖(圖A)
        # 必須被刪除，has_shot 必須回到 False，不能讓使用者看到「999」配著
        # 「100」的截圖。
        resp2 = client.post(
            "/api/sightings/ocr",
            json={"raw_name": "女公爵", "price": 999, "is_requested": False, "is_primary": False},
        )
        data2 = resp2.json()["data"]
        assert data2["uid"] == uid  # 同一筆被更新，uid 不變
        assert data2["price"] == 999
        assert data2["has_shot"] is False
        assert not shot_path.exists()

        # 列表 API 也要反映同樣的狀態，不是只有這次回應裡的欄位對。
        run_id = client.get("/api/runs/active").json()["id"]
        detail = client.get(f"/api/runs/{run_id}").json()
        assert detail["sightings"][0]["has_shot"] is False

        # 第 3 次：關閉 save_screenshots 後再次命中，即使 body 還帶著
        # shot_b64（模擬設定切換前後有殘留的舊 watcher 行為），也不應該
        # 存檔或恢復 has_shot。
        client.put("/api/settings", json={"save_screenshots": False})
        resp3 = client.post(
            "/api/sightings/ocr",
            json={
                "raw_name": "女公爵", "price": 777, "is_requested": False,
                "is_primary": False, "shot_b64": _fake_jpeg_b64((250, 250, 250)),
            },
        )
        data3 = resp3.json()["data"]
        assert data3["uid"] == uid
        assert data3["price"] == 777
        assert data3["has_shot"] is False
        assert not shot_path.exists()


def test_ocr_sighting_dedup_update_with_successful_new_shot_still_works(tmp_path):
    """HIGH-1 回歸的另一面：去重更新「這次確實成功存了新圖」時，has_shot
    應該維持 True、檔案內容確實是新的一張（既有 test_ocr_sighting_dedup_
    overwrite_replaces_shot_file 已經覆蓋，這裡額外用回傳的 deduped 概念
    確認正常路徑沒有被 HIGH-1 修法誤傷）。"""
    client = make_client(tmp_path)
    with client:
        client.post("/api/runs", json={"players": 1, "note": ""})
        client.post(
            "/api/sightings/ocr",
            json={"raw_name": "女公爵", "price": 100, "is_requested": False, "is_primary": False, "shot_b64": _fake_jpeg_b64((10, 10, 10))},
        )
        resp2 = client.post(
            "/api/sightings/ocr",
            json={"raw_name": "女公爵", "price": 200, "is_requested": False, "is_primary": False, "shot_b64": _fake_jpeg_b64((250, 250, 250))},
        )
        data2 = resp2.json()["data"]
        assert data2["has_shot"] is True
        assert (tmp_path / "data" / "shots" / f"{data2['uid']}.jpg").is_file()


def test_ocr_sighting_shot_processing_unexpected_exception_does_not_fail_request(tmp_path, monkeypatch):
    """MEDIUM-2 回歸：截圖處理管線任何非預期例外（不只 shots.py 內部吃掉的
    OSError/binascii.Error）都不該讓已經 commit 成功的偵察紀錄跟著回 500——
    DB 已寫入的結果照常回傳，WebSocket 廣播照常執行（watcher 才會判定這次
    記錄成功，進而播放提示音）。用 MemoryError 模擬「非預期例外」。"""
    import app.api as api_module

    def _boom(*_args, **_kwargs):
        raise MemoryError("模擬記憶體不足")

    monkeypatch.setattr(api_module.shots_module, "save_shot_b64", _boom)

    client = make_client(tmp_path)
    with client:
        client.post("/api/runs", json={"players": 1, "note": ""})
        with client.websocket_connect("/ws") as ws:
            resp = client.post(
                "/api/sightings/ocr",
                json={
                    "raw_name": "女公爵", "price": 100, "is_requested": False,
                    "is_primary": False, "shot_b64": _fake_jpeg_b64(),
                },
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["recorded"] is True
            data = body["data"]
            assert data["has_shot"] is False  # 存檔炸開，has_shot 不能謊報 True

            message = ws.receive_json()
            assert message["type"] == "sighting"
            assert message["data"]["uid"] == data["uid"]

        # DB 已經確實寫入這筆紀錄，不因為截圖處理炸開而消失。
        run_id = client.get("/api/runs/active").json()["id"]
        detail = client.get(f"/api/runs/{run_id}").json()
        assert len(detail["sightings"]) == 1
        assert detail["sightings"][0]["price"] == 100


def test_ocr_sighting_shot_b64_over_size_limit_rejected_with_422(tmp_path):
    """MEDIUM-1：shot_b64 超過上限應該回 422，且完全不落到磁碟——正常裁圖
    只有 5~8KB，這裡送一個遠超合理範圍的 base64 字串（不需要是合法圖片，
    驗證的重點是「大小」這一關要先擋下來）。"""
    client = make_client(tmp_path)
    with client:
        client.post("/api/runs", json={"players": 1, "note": ""})
        oversized = "A" * 2_000_001
        resp = client.post(
            "/api/sightings/ocr",
            json={
                "raw_name": "任何東西", "price": 1, "is_requested": False,
                "is_primary": False, "shot_b64": oversized,
            },
        )
        assert resp.status_code == 422
        shots_dir = tmp_path / "data" / "shots"
        assert not shots_dir.exists() or not list(shots_dir.glob("*"))


def test_save_shot_b64_rejects_oversized_decoded_payload_directly(tmp_path):
    """MEDIUM-1 defense-in-depth：即使繞過 pydantic 的 max_length（直接呼叫
    app/shots.py 的函式），解碼後大小超過 MAX_DECODED_BYTES 也要被擋下來，
    不寫入磁碟。"""
    import base64

    from app import shots as shots_module

    huge_b64 = base64.b64encode(b"\x00" * (shots_module.MAX_DECODED_BYTES + 1)).decode("ascii")
    uid = "12345678-1234-5678-1234-567812345678"
    ok = shots_module.save_shot_b64(uid, huge_b64, tmp_path)
    assert ok is False
    assert not (tmp_path / "data" / "shots" / f"{uid}.jpg").exists()


def test_save_shot_b64_rejects_non_image_data(tmp_path):
    """L-2：合法 base64 但內容不是圖片時，不應該被存成 .jpg。"""
    import base64

    from app import shots as shots_module

    not_an_image = base64.b64encode(b"this is definitely not a jpeg").decode("ascii")
    uid = "22345678-1234-5678-1234-567812345678"
    ok = shots_module.save_shot_b64(uid, not_an_image, tmp_path)
    assert ok is False
    assert not (tmp_path / "data" / "shots" / f"{uid}.jpg").exists()


def test_get_sighting_shot_response_has_nosniff_header(tmp_path):
    """L-2：回應截圖時附上 X-Content-Type-Options: nosniff，避免瀏覽器對
    內容做 MIME sniffing。"""
    client = make_client(tmp_path)
    with client:
        client.post("/api/runs", json={"players": 1, "note": ""})
        resp = client.post(
            "/api/sightings/ocr",
            json={
                "raw_name": "任何東西", "price": 1, "is_requested": False,
                "is_primary": False, "shot_b64": _fake_jpeg_b64(),
            },
        )
        uid = resp.json()["data"]["uid"]
        shot_resp = client.get(f"/api/sightings/{uid}/shot")
        assert shot_resp.status_code == 200
        assert shot_resp.headers["x-content-type-options"] == "nosniff"


def test_shots_cleanup_rejects_zero_days(tmp_path):
    """MEDIUM-3：days=0 依字面意義會把所有截圖（含剛存的）全部清光，改成
    ge=1 直接擋在 API 邊界，回 422 而不是悄悄清光所有截圖。"""
    client = make_client(tmp_path)
    with client:
        resp = client.post("/api/shots/cleanup?days=0")
        assert resp.status_code == 422


def test_shots_cleanup_rejects_huge_days_instead_of_500(tmp_path):
    """MEDIUM-4：極大天數（例如 400 位數字串）原本會讓
    ``cutoff = time.time() - days * 86400`` 丟 OverflowError -> 500；
    加上 le=36500 後應該在驗證層直接回 422。"""
    client = make_client(tmp_path)
    with client:
        huge = "9" * 400
        resp = client.post(f"/api/shots/cleanup?days={huge}")
        assert resp.status_code == 422

        resp2 = client.post("/api/shots/cleanup?days=36501")
        assert resp2.status_code == 422

        # 邊界值本身仍然合法（不因為加了上限就連帶擋掉合理輸入）。
        resp3 = client.post("/api/shots/cleanup?days=36500")
        assert resp3.status_code == 200
        resp4 = client.post("/api/shots/cleanup?days=1")
        assert resp4.status_code == 200


def test_shots_cleanup_broadcasts_sighting_update_over_websocket(tmp_path):
    """L-4：cleanup 之前只同步 DB、沒有 WS 廣播，已經開著的頁面（例如正在
    進行中的場次頁）在使用者手動清理截圖之後，畫面仍然顯示📷直到重整。
    現在應該廣播跟 OCR 記錄同一種 {"type": "sighting", ...} 事件，讓前端
    既有的 reconcile 路徑自動把這一列的佐證欄換成「—」。"""
    import os
    import time

    client = make_client(tmp_path)
    with client:
        client.post("/api/runs", json={"players": 1, "note": ""})
        resp = client.post(
            "/api/sightings/ocr",
            json={"raw_name": "任何東西", "price": 1, "is_requested": False, "is_primary": False, "shot_b64": _fake_jpeg_b64()},
        )
        uid = resp.json()["data"]["uid"]
        shot_path = tmp_path / "data" / "shots" / f"{uid}.jpg"
        old_time = time.time() - 40 * 86400
        os.utime(shot_path, (old_time, old_time))

        with client.websocket_connect("/ws") as ws:
            cleanup_resp = client.post("/api/shots/cleanup?days=30")
            assert cleanup_resp.status_code == 200
            assert cleanup_resp.json()["deleted_count"] == 1

            message = ws.receive_json()
            assert message["type"] == "sighting"
            assert message["data"]["uid"] == uid
            assert message["data"]["has_shot"] is False


def test_static_mount_survives_windows_drive_letter_path(tmp_path):
    """L-7：Windows 下若請求路徑帶了跟 static 目錄不同的磁碟機代號，
    Starlette 內部 os.path.commonpath 原本會丟 ValueError 讓整個請求變成
    500；改用 _SafeStaticFiles 後應該退化成一般的「找不到」，回應
    404（或至少不是 500），不噴一段沒接住的例外。"""
    client = make_client(tmp_path)
    with client:
        # 挑一個現實中大機率不存在、且跟目前工作磁碟機代號不同的磁碟機
        # 代號組出路徑，觸發 os.path.commonpath 的跨磁碟機情境。
        for candidate_drive in ("Z", "Y", "X", "W"):
            resp = client.get(f"/{candidate_drive}:/Windows/win.ini")
            assert resp.status_code != 500



# ---------------------------------------------------------------------------
# 實戰回報修正：漏讀價格 -> 標記待確認；佐證截圖裁切範圍放寬
# ---------------------------------------------------------------------------

def test_ocr_sighting_with_zero_price_is_flagged_needs_review(tmp_path):
    """實戰回報：出現一筆「0 元」——次要目標的價格行 OCR 沒讀到時，watcher
    會把 None 轉成 0 送過來，這種紀錄以前會靜靜混在清單裡（看起來就像那件
    東西真的不值錢）。現在一律標成 needs_review，讓使用者一眼看到「待確認」，
    再配合放寬後的佐證截圖（通常拍得到漏讀的那行價格）手動改回來。"""
    client = make_client(tmp_path)
    with client:
        client.post("/api/runs", json={"players": 1, "note": ""})
        client.post("/api/items", json={"name": "女公爵", "bag_pct": 20})

        zero = client.post(
            "/api/sightings/ocr",
            json={"raw_name": "女公爵", "price": 0, "is_requested": False, "is_primary": False},
        ).json()["data"]
        assert zero["price"] == 0
        assert zero["needs_review"] is True
        # MEDIUM-2：review_reason 明確標成 "zero_price"，不是猜出來的理由。
        assert zero["review_reason"] == "zero_price"

        # 之後同一則通知讀到價格了（去重更新同一筆）-> 待確認自動解除。
        fixed = client.post(
            "/api/sightings/ocr",
            json={"raw_name": "女公爵", "price": 107500, "is_requested": False, "is_primary": False},
        ).json()["data"]
        assert fixed["uid"] == zero["uid"]
        assert fixed["price"] == 107500
        assert fixed["needs_review"] is False
        assert fixed["review_reason"] is None


# ---------------------------------------------------------------------------
# HIGH-3（Opus 5 review 第五輪）：/api/ocr/status——設定頁需要即時知道目前
# 選用引擎是否可用，取代原本只能盯主控台視窗的方式。
# ---------------------------------------------------------------------------

def test_ocr_status_reports_current_engine_and_availability(tmp_path):
    from app import config as config_module

    client = make_client(tmp_path)
    with client:
        resp = client.get("/api/ocr/status")
        assert resp.status_code == 200
        body = resp.json()
        # 預設引擎依分支而異，見上。
        assert body["engine"] == config_module.DEFAULT_SETTINGS["ocr_engine"]
        assert isinstance(body["available"], bool)
        assert isinstance(body["message"], str) and body["message"]


def test_ocr_status_reflects_saved_engine_setting(tmp_path):
    client = make_client(tmp_path)
    with client:
        client.put(
            "/api/settings",
            json={
                "ocr_region": {"x": 0, "y": 0.45, "w": 0.24, "h": 0.52},
                "sound_enabled": True,
                "poll_interval": 0.75,
                "monitor_index": 1,
                "save_screenshots": True,
                "ocr_engine": "windows",
            },
        )
        resp = client.get("/api/ocr/status")
        assert resp.status_code == 200
        assert resp.json()["engine"] == "windows"


# ---------------------------------------------------------------------------
# v9：展品資格旗標與 1–4 人 API／前端契約
# ---------------------------------------------------------------------------

def test_item_eligibility_flags_are_dynamic_json_booleans_and_not_exported(tmp_path):
    client = make_client(tmp_path)
    with client:
        created = client.post(
            "/api/items",
            json={
                "name": "需雙人展品",
                "bag_pct": 20,
                "requires_two_players": True,
                "requires_cutter": False,
            },
        )
        assert created.status_code == 201
        item = created.json()
        assert item["requires_two_players"] is True
        assert item["requires_cutter"] is False
        assert "location_id" not in item

        listed = client.get("/api/items").json()
        assert listed == [item]

        # Partial PUT 只改有帶的旗標，另一欄維持原值。
        updated = client.put(
            f"/api/items/{item['id']}", json={"requires_cutter": True}
        )
        assert updated.status_code == 200
        assert updated.json()["requires_two_players"] is True
        assert updated.json()["requires_cutter"] is True

        run = client.post("/api/runs", json={"players": 2}).json()
        matched = client.post(
            "/api/sightings",
            json={"run_id": run["id"], "item_id": item["id"], "price": 100},
        ).json()
        unmatched = client.post(
            "/api/sightings",
            json={"run_id": run["id"], "raw_text": "未知展品", "price": 50},
        ).json()
        assert matched["item_requires_two_players"] is True
        assert matched["item_requires_cutter"] is True
        assert unmatched["item_requires_two_players"] is None
        assert unmatched["item_requires_cutter"] is None

        stats = client.get("/api/stats/items").json()
        assert stats[0]["requires_two_players"] is True
        assert stats[0]["requires_cutter"] is True

        # 主檔變更後，既有 sighting 的 view 跟著改，證明兩個欄位不是快照。
        client.put(f"/api/items/{item['id']}", json={"requires_two_players": False})
        detail = client.get(f"/api/runs/{run['id']}").json()
        detail_matched = next(s for s in detail["sightings"] if s["uid"] == matched["uid"])
        assert detail_matched["item_requires_two_players"] is False
        assert detail_matched["item_requires_cutter"] is True

        exported = client.get("/api/export").json()
        exported_sighting = exported["runs"][0]["sightings"][0]
        assert "item_requires_two_players" not in exported_sighting
        assert "item_requires_cutter" not in exported_sighting
        assert exported["schema_version"] == 5


def test_run_and_optimizer_player_inputs_accept_only_one_through_four(tmp_path):
    client = make_client(tmp_path)
    with client:
        # 建立入口接受 1–4；為了繼續測下一個值，每次都結束前一場。
        for players in range(1, 5):
            created = client.post("/api/runs", json={"players": players})
            assert created.status_code == 201
            run = created.json()
            assert run["players"] == players
            assert client.post(f"/api/runs/{run['id']}/end").status_code == 200

        run = client.post("/api/runs", json={"players": 1}).json()
        for players in range(1, 5):
            updated = client.put(f"/api/runs/{run['id']}", json={"players": players})
            assert updated.status_code == 200
            assert updated.json()["players"] == players

            optimized = client.get(f"/api/optimizer/{run['id']}", params={"players": players})
            assert optimized.status_code == 200
            assert optimized.json()["players"] == players

        for invalid in (0, 5, 8):
            assert client.post("/api/runs", json={"players": invalid}).status_code == 422
            assert client.put(f"/api/runs/{run['id']}", json={"players": invalid}).status_code == 422
            assert client.get(
                f"/api/optimizer/{run['id']}", params={"players": invalid}
            ).status_code == 422


def test_run_player_body_types_are_strict_and_query_behavior_is_explicit(tmp_path):
    client = make_client(tmp_path)
    with client:
        # Body 是 JSON 型別化資料：bool、字串、float、null 都不是 strict int。
        for value in (True, "2", 2.0, None):
            assert client.post("/api/runs", json={"players": value}).status_code == 422

        # 欄位可省略（RunCreate 使用預設 1；RunUpdate 維持原值）。
        run = client.post("/api/runs", json={}).json()
        assert run["players"] == 1
        assert client.put(f"/api/runs/{run['id']}", json={"note": "ok"}).status_code == 200

        for value in (True, "2", 2.0, None):
            assert client.put(
                f"/api/runs/{run['id']}", json={"players": value}
            ).status_code == 422

        # HTTP query 僅接受 wire format "1"/"2"/"3"/"4"；不得把小數
        # 字串或其他類型文字悄悄轉成整數。省略時沿用 run.players。
        omitted = client.get(f"/api/optimizer/{run['id']}")
        assert omitted.status_code == 200
        assert omitted.json()["players"] == run["players"]

        for value in ("1", "2", "3", "4"):
            response = client.get(
                f"/api/optimizer/{run['id']}", params={"players": value}
            )
            assert response.status_code == 200
            assert response.json()["players"] == int(value)

        for value in ("0", "5", "8", "2.0", "4.00", "true", "null", ""):
            assert client.get(
                f"/api/optimizer/{run['id']}", params={"players": value}
            ).status_code == 422


def test_item_update_eligibility_flags_may_be_omitted_but_not_null(tmp_path):
    client = make_client(tmp_path)
    with client:
        item = client.post(
            "/api/items",
            json={
                "name": "旗標驗證",
                "requires_two_players": True,
                "requires_cutter": True,
            },
        ).json()

        omitted = client.put(f"/api/items/{item['id']}", json={"bag_pct": 25})
        assert omitted.status_code == 200
        assert omitted.json()["requires_two_players"] is True
        assert omitted.json()["requires_cutter"] is True

        for flag in ("requires_two_players", "requires_cutter"):
            response = client.put(f"/api/items/{item['id']}", json={flag: None})
            assert response.status_code == 422
        unchanged = client.get("/api/items").json()[0]
        assert unchanged["requires_two_players"] is True
        assert unchanged["requires_cutter"] is True


def test_old_export_players_five_and_eight_round_trip_without_item_flags(tmp_path):
    client = make_client(tmp_path)
    payload = {
        "schema_version": 5,
        "runs": [
            {
                "id": players,
                "uid": f"legacy-players-{players}",
                "started_at": f"2026-07-{players:02d}T10:00:00",
                "ended_at": f"2026-07-{players:02d}T11:00:00",
                "players": players,
                "sightings": [],
            }
            for players in (5, 8)
        ],
    }
    with client:
        imported = client.post("/api/import", json=payload)
        assert imported.status_code == 200

        exported = client.get("/api/export").json()
        by_uid = {run["uid"]: run for run in exported["runs"]}
        assert by_uid["legacy-players-5"]["players"] == 5
        assert by_uid["legacy-players-8"]["players"] == 8
        for run in by_uid.values():
            assert "requires_two_players" not in run
            assert "requires_cutter" not in run


def test_runs_js_normalizes_dom_before_sending_player_values():
    import subprocess
    import textwrap
    from pathlib import Path

    runs_js = Path(__file__).resolve().parents[1] / "app" / "static" / "js" / "runs.js"
    script = textwrap.dedent(
        r"""
        const assert = require("assert");
        const fs = require("fs");
        const vm = require("vm");

        class Element {
          constructor(tag, attrs, children) {
            this.tag = tag;
            this.children = [];
            this.listeners = {};
            this.style = {};
            this.className = "";
            this.innerHTML = "";
            this.textContent = "";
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
            for (const [key, value] of Object.entries(attrs || {})) {
              if (key === "class") this.className = value;
              else this[key] = value;
            }
            for (const child of children || []) this.appendChild(child);
          }
          appendChild(child) { this.children.push(child); return child; }
          addEventListener(type, listener) {
            (this.listeners[type] ||= []).push(listener);
          }
          async dispatch(type) {
            for (const listener of this.listeners[type] || []) {
              await listener({ target: this });
            }
          }
          setAttribute(name, value) { this[name] = String(value); }
          removeAttribute(name) { delete this[name]; }
        }

        function el(tag, attrs, children) { return new Element(tag, attrs, children); }
        function walk(root) {
          const out = [root];
          for (const child of root.children || []) {
            if (child && typeof child === "object") out.push(...walk(child));
          }
          return out;
        }
        function playersInput(root) {
          return walk(root).find((node) =>
            node.tag === "input" && node.type === "number" && node.min === "1" && node.max === "4"
          );
        }
        function run(players = 3) {
          return {
            id: 1, players, note: "", primary_name: "", primary_price: 0,
            primary_bonus_4x: false, primary_effective_price: 0,
            primary_price_comparison: null, cutter_mode: "purchased", cutter_cost: 0,
            postal_van_enabled: false, postal_van_price: 0,
            postal_van_price_confirmed: false, postal_van_price_comparison: null,
          };
        }

        const context = {
          console,
          document: { activeElement: null, getElementById: () => null },
          setTimeout: () => 0,
          clearTimeout: () => {},
          App: {
            ui: {
              el,
              debounce: (fn) => (...args) => fn(...args),
              fmtMoney: String,
              fmtNum: String,
              toast: () => {},
              confirmDialog: () => true,
            },
            state: { activeRun: null, on: () => {}, emit: () => {} },
            api: {},
          },
        };
        context.window = context;
        vm.createContext(context);
        vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), context);

        const cases = [
          ["0", 1, "change"],
          ["5", 4, "change"],
          ["8", 4, "change"],
          ["2.9", 2, "change"],
          ["", 3, "blur"],
        ];

        (async () => {
          for (const [raw, expected, eventType] of cases) {
            let sent = null;
            const initial = run(3);
            const card = context.App.runs.renderRunFieldsCard(initial, {
              save: async (fields) => {
                sent = fields.players;
                return { ...initial, ...fields };
              },
            });
            const input = playersInput(card);
            assert(input, "run players input missing");
            assert.strictEqual(input.step, "1");
            input.value = raw;
            await input.dispatch(eventType);
            assert.strictEqual(input.value, String(expected));
            assert.strictEqual(sent, expected);
          }

        })().catch((error) => {
          console.error(error);
          process.exitCode = 1;
        });
        """
    )
    completed = subprocess.run(
        ["node", "--max-old-space-size=64", "-e", script, str(runs_js)],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout


def test_optimizer_api_uses_injected_timeout_and_keeps_timeout_out_of_http_query(tmp_path, monkeypatch):
    """timeout 是 app construction 的注入值，不是使用者可透過 query 改寫的 API。"""
    from app import optimizer as optimizer_module

    observed_timeouts = []
    original_optimize = optimizer_module.optimize

    def recording_optimize(sightings, players, *, timeout_seconds):
        observed_timeouts.append(timeout_seconds)
        return original_optimize(sightings, players, timeout_seconds=timeout_seconds)

    monkeypatch.setattr(optimizer_module, "optimize", recording_optimize)
    app = create_app(base_dir=tmp_path, optimizer_timeout_seconds=0)
    client = TestClient(app)
    with client:
        run = client.post("/api/runs", json={"players": 1}).json()
        # 即使有人嘗試把 timeout 塞進 HTTP query，也只能使用 create_app 注入的值。
        response = client.get(f"/api/optimizer/{run['id']}?timeout_seconds=999")

    assert response.status_code == 200
    assert observed_timeouts == [0]
    assert response.json()["approximate"] is True
    assert "精確計算逾時" in response.json()["note"]


def test_optimizer_api_default_timeout_is_one_second_and_reports_exact_result(tmp_path, monkeypatch):
    from app import optimizer as optimizer_module

    observed_timeouts = []
    original_optimize = optimizer_module.optimize

    def recording_optimize(sightings, players, *, timeout_seconds):
        observed_timeouts.append(timeout_seconds)
        return original_optimize(sightings, players, timeout_seconds=timeout_seconds)

    monkeypatch.setattr(optimizer_module, "optimize", recording_optimize)
    app = create_app(base_dir=tmp_path)
    client = TestClient(app)
    with client:
        run = client.post("/api/runs", json={"players": 1}).json()
        response = client.get(f"/api/optimizer/{run['id']}")

    assert response.status_code == 200
    assert observed_timeouts == [1.0]
    assert response.json()["approximate"] is False
    assert "精確" in response.json()["note"]


def test_sighting_price_inputs_reject_negative_values_at_every_api_boundary(tmp_path):
    client = make_client(tmp_path)
    with client:
        run = client.post("/api/runs", json={"players": 1}).json()

        created = client.post(
            "/api/sightings",
            json={"run_id": run["id"], "raw_text": "合法", "price": 1},
        ).json()

        assert client.post(
            "/api/sightings",
            json={"run_id": run["id"], "raw_text": "負價", "price": -1},
        ).status_code == 422
        assert client.put(
            f"/api/sightings/{created['uid']}", json={"price": -1}
        ).status_code == 422
        assert client.post(
            "/api/sightings/ocr",
            json={"raw_name": "負價 OCR", "price": -1, "is_requested": False, "is_primary": False},
        ).status_code == 422


def test_optimizer_requires_explicit_what_if_players_for_legacy_imported_run(tmp_path):
    """匯入可保留舊的 5 人場次；最佳化不可偷偷改成 4 人或 1 人。"""
    client = make_client(tmp_path)
    payload = {
        "schema_version": 5,
        "runs": [{
            "id": 5,
            "uid": "legacy-five-player-run",
            "started_at": "2026-07-05T10:00:00",
            "ended_at": "2026-07-05T11:00:00",
            "players": 5,
            "sightings": [],
        }],
    }
    with client:
        assert client.post("/api/import", json=payload).status_code == 200
        legacy = next(
            run for run in client.get("/api/export").json()["runs"]
            if run["uid"] == "legacy-five-player-run"
        )

        omitted = client.get(f"/api/optimizer/{legacy['id']}")
        explicit = client.get(f"/api/optimizer/{legacy['id']}?players=1")
        plan_set = client.get(f"/api/plans/{legacy['id']}")
        unchanged = client.get(f"/api/runs/{legacy['id']}")

    assert omitted.status_code == 422
    assert "players=1" in omitted.json()["detail"]
    assert explicit.status_code == 200
    assert explicit.json()["players"] == 1
    assert plan_set.status_code == 200
    assert plan_set.json()["actual_players"] is None
    assert plan_set.json()["warnings"][0]["code"] == "unsupported_legacy_actual_players"
    assert [plan["players"] for plan in plan_set.json()["plans"]] == [1, 2, 3, 4]
    assert unchanged.json()["players"] == 5


def test_imported_negative_prices_remain_optimizer_compatible_for_exact_and_fallback(tmp_path):
    """新寫入拒絕負價，但 ExportSighting 必須能保留舊資料並安全最佳化。"""
    client = TestClient(create_app(base_dir=tmp_path))
    payload = {
        "schema_version": 5,
        "runs": [{
            "id": 1,
            "uid": "legacy-negative-price-run",
            "started_at": "2026-07-10T10:00:00",
            "ended_at": "2026-07-10T11:00:00",
            "players": 1,
            "sightings": [
                {
                    "uid": "positive-legacy", "run_id": 1,
                    "item_name": "匯入測試展品", "price": 100,
                    "recorded_at": "2026-07-10T10:01:00",
                },
                {
                    "uid": "negative-legacy", "run_id": 1,
                    "item_name": "匯入測試展品", "price": -50,
                    "recorded_at": "2026-07-10T10:02:00",
                },
            ],
        }],
    }
    with client:
        assert client.post(
            "/api/items", json={"name": "匯入測試展品", "bag_pct": 20}
        ).status_code == 201
        assert client.post("/api/import", json=payload).status_code == 200
        run = next(
            value for value in client.get("/api/export").json()["runs"]
            if value["uid"] == "legacy-negative-price-run"
        )
        exact = client.get(f"/api/optimizer/{run['id']}")

    assert exact.status_code == 200
    assert exact.json()["approximate"] is False
    assert [row["item"]["uid"] for row in exact.json()["selected"]] == ["positive-legacy"]
    assert [item["uid"] for item in exact.json()["skipped"]] == ["negative-legacy"]

    fallback_client = TestClient(create_app(base_dir=tmp_path, optimizer_timeout_seconds=0))
    with fallback_client:
        fallback = fallback_client.get(f"/api/optimizer/{run['id']}")

    assert fallback.status_code == 200
    assert fallback.json()["approximate"] is True
    assert [row["item"]["uid"] for row in fallback.json()["selected"]] == ["positive-legacy"]
    assert [item["uid"] for item in fallback.json()["skipped"]] == ["negative-legacy"]


def test_postal_van_uid_uses_deterministic_suffix_when_imported_sighting_uses_base(tmp_path):
    """一個合法的歷史 sighting 也可能叫 postal-van:<run_id>，不可讓 API 500。"""
    client = make_client(tmp_path)
    payload = {
        "schema_version": 5,
        "runs": [{
            "id": 1,
            "uid": "postal-uid-collision-run",
            "started_at": "2026-07-11T10:00:00",
            "ended_at": "2026-07-11T11:00:00",
            "players": 1,
            "postal_van_enabled": True,
            "postal_van_price": 25,
            "postal_van_price_confirmed": True,
            "sightings": [{
                "uid": "postal-van:1", "run_id": 1,
                "item_name": "撞名匯入展品", "price": 100,
                "recorded_at": "2026-07-11T10:01:00",
            }],
        }],
    }
    with client:
        assert client.post(
            "/api/items", json={"name": "撞名匯入展品", "bag_pct": 50}
        ).status_code == 201
        assert client.post("/api/import", json=payload).status_code == 200
        run = next(
            value for value in client.get("/api/export").json()["runs"]
            if value["uid"] == "postal-uid-collision-run"
        )
        first = client.get(f"/api/optimizer/{run['id']}")
        second = client.get(f"/api/optimizer/{run['id']}")
        plan_set = client.get(f"/api/plans/{run['id']}")

    assert run["id"] == 1
    assert first.status_code == second.status_code == 200
    first_selected = [(row["item"]["uid"], row["bag"]) for row in first.json()["selected"]]
    second_selected = [(row["item"]["uid"], row["bag"]) for row in second.json()["selected"]]
    assert first_selected == second_selected == [
        ("postal-van:1", 0),
        ("postal-van:1:2", 0),
    ]
    assert plan_set.status_code == 200
    postal_uids = {
        next(row["item"]["uid"] for row in plan["selected"] if row["item"]["kind"] == "postal_van")
        for plan in plan_set.json()["plans"]
    }
    assert postal_uids == {"postal-van:1:2"}


def test_plans_api_returns_four_snapshot_plans_and_legacy_aliases(tmp_path):
    client = make_client(tmp_path)
    with client:
        two_player = client.post(
            "/api/items",
            json={"name": "雙人貨", "bag_pct": 10, "requires_two_players": True},
        ).json()
        cutter = client.post(
            "/api/items",
            json={"name": "切割貨", "bag_pct": 30, "requires_cutter": True},
        ).json()
        ordinary_thirty = client.post(
            "/api/items",
            json={"name": "普通 30%", "bag_pct": 30},
        ).json()
        run = client.post("/api/runs", json={"players": 2}).json()
        for item, price, requested in (
            (two_player, 70, True),
            (cutter, 60, True),
            (ordinary_thirty, 50, False),
        ):
            assert client.post(
                "/api/sightings",
                json={"run_id": run["id"], "item_id": item["id"], "price": price, "is_requested": requested},
            ).status_code == 201
        assert client.put(
            f"/api/runs/{run['id']}",
            json={
                "primary_price": 100,
                "primary_bonus_4x": True,
                "cutter_mode": "not_acquired",
                "postal_van_enabled": True,
                "postal_van_price": 120,
                "postal_van_price_confirmed": False,
            },
        ).status_code == 200

        plan_set = client.get(f"/api/plans/{run['id']}")
        legacy = client.get(f"/api/optimizer/{run['id']}?players=1")

    assert plan_set.status_code == legacy.status_code == 200
    payload = plan_set.json()
    assert payload["run_id"] == run["id"]
    assert payload["actual_players"] == 2
    assert payload["effective_primary"] == 400
    assert payload["cutter_mode"] == "not_acquired"
    assert [plan["players"] for plan in payload["plans"]] == [1, 2, 3, 4]

    one_player = payload["plans"][0]
    assert all("item" in entry for entry in one_player["excluded_items"])
    assert {entry["item"]["name"]: entry["reasons"] for entry in one_player["excluded_items"]} == {
        "雙人貨": ["requires_two_players"],
        "切割貨": ["requires_cutter"],
    }
    assert {row["item"]["name"] for row in one_player["selected"]} == {"普通 30%", "郵局車"}
    assert one_player["has_estimates"] is True
    assert {warning["code"] for warning in one_player["warnings"]} == {
        "requested_item_ineligible", "postal_van_price_unconfirmed",
    }
    postal_uids = {
        next(row["item"]["uid"] for row in plan["selected"] if row["item"]["kind"] == "postal_van")
        for plan in payload["plans"]
    }
    assert len(postal_uids) == 1

    legacy_payload = legacy.json()
    assert legacy_payload["secondary_value"] == legacy_payload["secondary_total"]
    assert legacy_payload["primary_value"] == legacy_payload["effective_primary"]
    assert legacy_payload["gross_value"] == legacy_payload["team_total"]
    assert legacy_payload["cutter_cost"] == legacy_payload["cutter_host_cost"] == 0
    assert legacy_payload["per_player_value"] == legacy_payload["overall_per_player"]
    assert legacy_payload["approximate"] is False
    assert legacy_payload["note"] == legacy_payload["solve_note"]
    assert [item["name"] for item in legacy_payload["excluded_cutter_items"]] == ["切割貨"]
    assert "net_value" not in legacy_payload


def test_plans_api_reads_current_item_eligibility_flags_not_sighting_snapshots(tmp_path):
    client = make_client(tmp_path)
    with client:
        item = client.post(
            "/api/items", json={"name": "動態旗標", "bag_pct": 20, "requires_cutter": True}
        ).json()
        run = client.post("/api/runs", json={"players": 1}).json()
        client.post(
            "/api/sightings",
            json={"run_id": run["id"], "item_id": item["id"], "price": 100, "is_requested": True},
        )
        client.put(f"/api/runs/{run['id']}", json={"cutter_mode": "not_acquired"})
        excluded = client.get(f"/api/plans/{run['id']}").json()["plans"][0]
        client.put(f"/api/items/{item['id']}", json={"requires_cutter": False})
        allowed = client.get(f"/api/plans/{run['id']}").json()["plans"][0]

    assert excluded["excluded_items"][0]["reasons"] == ["requires_cutter"]
    assert excluded["warnings"][0]["code"] == "requested_item_ineligible"
    assert [row["item"]["name"] for row in allowed["selected"]] == ["動態旗標"]
    assert allowed["excluded_items"] == []


# ---------------------------------------------------------------------------
# v10：資格跟隨點位，而非展品主檔
# ---------------------------------------------------------------------------

def test_location_eligibility_is_api_boolean_and_known_sighting_ignores_legacy_item_flags(tmp_path):
    client = make_client(tmp_path)
    with client:
        location = client.post(
            "/api/locations",
            json={
                "name": "雙人展櫃", "floor": "B1F",
                "requires_two_players": True, "requires_cutter": False,
            },
        )
        assert location.status_code == 201
        location = location.json()
        assert location["requires_two_players"] is True
        assert location["requires_cutter"] is False

        item = client.post(
            "/api/items",
            json={
                "name": "同一件可在不同點位", "bag_pct": 20,
                "location_ids": [location["id"]],
                # Kept solely as a legacy field; it must not override the
                # known location's rules.
                "requires_two_players": False, "requires_cutter": True,
            },
        ).json()
        run = client.post("/api/runs", json={"players": 1}).json()
        sighting = client.post(
            "/api/sightings",
            json={"run_id": run["id"], "item_id": item["id"], "price": 100, "is_requested": True},
        ).json()

        assert sighting["location_id"] == location["id"]
        assert sighting["eligibility_source"] == "location"
        assert sighting["eligibility_requires_two_players"] is True
        assert sighting["eligibility_requires_cutter"] is False
        # Raw retained fields are intentionally distinguishable from effective
        # location facts, so old clients cannot accidentally become authority.
        assert sighting["item_requires_two_players"] is False
        assert sighting["item_requires_cutter"] is True

        client.put(f"/api/runs/{run['id']}", json={"cutter_mode": "not_acquired"})
        excluded = client.get(f"/api/plans/{run['id']}").json()["plans"][0]
        assert excluded["excluded_items"][0]["reasons"] == ["requires_two_players"]

        # Changing the legacy item flags cannot make a known display case legal.
        client.put(
            f"/api/items/{item['id']}",
            json={"requires_two_players": False, "requires_cutter": False},
        )
        still_excluded = client.get(f"/api/plans/{run['id']}").json()["plans"][0]
        assert still_excluded["excluded_items"][0]["reasons"] == ["requires_two_players"]

        # The location is the live authority and immediately changes the plan.
        changed = client.put(
            f"/api/locations/{location['id']}",
            json={"requires_two_players": False, "requires_cutter": False},
        )
        assert changed.status_code == 200
        assert changed.json()["requires_two_players"] is False
        allowed = client.get(f"/api/plans/{run['id']}").json()["plans"][0]
        assert [entry["item"]["name"] for entry in allowed["selected"]] == ["同一件可在不同點位"]


def test_mixed_candidate_location_rules_are_unresolved_and_conservatively_excluded(tmp_path):
    client = make_client(tmp_path)
    with client:
        two_player = client.post(
            "/api/locations",
            json={"name": "A 雙人", "floor": "B1F", "requires_two_players": True},
        ).json()
        cutter = client.post(
            "/api/locations",
            json={"name": "B 切割", "floor": "B1F", "requires_cutter": True},
        ).json()
        item = client.post(
            "/api/items",
            json={
                "name": "共用池未知位置", "bag_pct": 20,
                "location_ids": [two_player["id"], cutter["id"]],
            },
        ).json()
        run = client.post("/api/runs", json={"players": 2}).json()
        client.put(f"/api/runs/{run['id']}", json={"cutter_mode": "purchased"})
        sighting = client.post(
            "/api/sightings",
            json={"run_id": run["id"], "item_id": item["id"], "price": 100, "is_requested": True},
        ).json()

        assert sighting["location_id"] is None
        assert sighting["eligibility_source"] == "mixed_candidates"
        assert sighting["eligibility_requires_two_players"] is None
        assert sighting["eligibility_requires_cutter"] is None
        assert sighting["location_eligibility_unresolved"] is True

        # With two players and a purchased cutter, neither unknown rule can
        # affect this plan, so the mixed candidate remains selectable and its
        # nullable eligibility fields stay None.
        resolved_for_plan = client.get(f"/api/plans/{run['id']}").json()["plans"][1]
        assert resolved_for_plan["excluded_items"] == []
        assert [entry["item"]["name"] for entry in resolved_for_plan["selected"]] == ["共用池未知位置"]
        assert resolved_for_plan["selected"][0]["item"]["requires_two_players"] is None
        assert resolved_for_plan["selected"][0]["item"]["requires_cutter"] is None

        # The same unresolved sighting is conservatively excluded only in the
        # plans where each unknown rule could matter.
        one_player = client.get(f"/api/optimizer/{run['id']}?players=1").json()
        assert one_player["excluded_items"][0]["reasons"] == ["requires_two_players_unresolved"]
        one_warning = next(w for w in one_player["warnings"] if w["code"] == "location_eligibility_unresolved")
        assert one_warning["reasons"] == ["requires_two_players_unresolved"]
        no_cutter = client.put(f"/api/runs/{run['id']}", json={"cutter_mode": "not_acquired"})
        assert no_cutter.status_code == 200
        no_cutter_plan = client.get(f"/api/optimizer/{run['id']}?players=2").json()
        assert no_cutter_plan["excluded_items"][0]["reasons"] == ["requires_cutter_unresolved"]
        client.put(f"/api/runs/{run['id']}", json={"cutter_mode": "purchased"})

        # Assigning the actual point resolves the ambiguity and uses its rules.
        assigned = client.put(
            f"/api/sightings/{sighting['uid']}", json={"location_id": cutter["id"]}
        ).json()
        assert assigned["eligibility_source"] == "location"
        assert assigned["eligibility_requires_two_players"] is False
        assert assigned["eligibility_requires_cutter"] is True
        resolved_plan = client.get(f"/api/plans/{run['id']}").json()["plans"][1]
        assert [entry["item"]["name"] for entry in resolved_plan["selected"]] == ["共用池未知位置"]


def test_no_candidate_location_uses_deprecated_item_flags_as_legacy_fallback(tmp_path):
    client = make_client(tmp_path)
    with client:
        item = client.post(
            "/api/items",
            json={"name": "無點位舊資料", "bag_pct": 20, "requires_cutter": True},
        ).json()
        run = client.post("/api/runs", json={"players": 1}).json()
        client.put(f"/api/runs/{run['id']}", json={"cutter_mode": "not_acquired"})
        sighting = client.post(
            "/api/sightings",
            json={"run_id": run["id"], "item_id": item["id"], "price": 100},
        ).json()
        assert sighting["candidate_location_ids"] == []
        assert sighting["eligibility_source"] == "legacy_item"
        assert sighting["eligibility_requires_cutter"] is True
        plan = client.get(f"/api/plans/{run['id']}").json()["plans"][0]
        assert plan["excluded_items"][0]["reasons"] == ["requires_cutter"]


def test_location_eligibility_update_may_be_omitted_but_not_null(tmp_path):
    client = make_client(tmp_path)
    with client:
        location = client.post(
            "/api/locations",
            json={"name": "驗證點位", "floor": "B1F", "requires_two_players": True},
        ).json()
        untouched = client.put(f"/api/locations/{location['id']}", json={"name": "驗證點位二"})
        assert untouched.status_code == 200
        assert untouched.json()["requires_two_players"] is True
        for field in ("requires_two_players", "requires_cutter"):
            assert client.put(f"/api/locations/{location['id']}", json={field: None}).status_code == 422
