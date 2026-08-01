"""H5：重新套用 preset.json（即使 DB 已經非空）。"""
from __future__ import annotations

import json

from app import config, db


def _write_preset(base_dir, data):
    path = config.get_preset_path(base_dir)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def test_reapply_preset_updates_existing_and_creates_missing(conn, tmp_path):
    # 本機已經有一些資料（模擬使用者已經用過一陣子）。
    loc = db.create_location(conn, name="B1F-A", floor="B1F", x=0.1, y=0.2)
    db.create_item(conn, name="女公爵", location_ids=[loc["id"]], bag_pct=10.0, type_="secondary")
    # 使用者自建、preset 裡沒有的展品，重新套用不應該被刪除。
    db.create_item(conn, name="使用者自建展品", bag_pct=99.0, type_="secondary")

    _write_preset(tmp_path, {
        "locations": [{"name": "B1F-A", "floor": "B1F", "x": 0.15, "y": 0.25}],
        "items": [
            {"name": "女公爵", "location": "B1F-A", "bag_pct": 20.0, "type": "secondary"},  # 占比修正
            {"name": "古董手鐲", "location": "B1F-A", "bag_pct": 8.0, "type": "secondary"},  # 新展品
        ],
    })

    result = config.reapply_preset(conn, tmp_path)
    assert result["locations_updated"] == 1
    assert result["locations_created"] == 0
    assert result["items_updated"] == 1
    assert result["items_created"] == 1

    updated_loc = db.get_location_by_name(conn, "B1F-A")
    assert updated_loc["x"] == 0.15

    duchess = db.get_item_by_name(conn, "女公爵")
    assert duchess["bag_pct"] == 20.0

    bangle = db.get_item_by_name(conn, "古董手鐲")
    assert bangle is not None
    # 增補（共用輪換池）：preset.json 這裡刻意仍用舊的單數 "location" key
    # （相容性測試），reapply_preset 要能繼續讀，轉成新的多對多 location_ids。
    assert bangle["location_ids"] == [loc["id"]]

    # 使用者自建展品沒有被刪除。
    assert db.get_item_by_name(conn, "使用者自建展品") is not None


def test_reapply_preset_does_not_touch_runs_or_sightings(conn, tmp_path):
    from app import services

    loc = db.create_location(conn, name="B1F-A", floor="B1F", x=0.1, y=0.2)
    db.create_item(conn, name="女公爵", location_ids=[loc["id"]], bag_pct=10.0, type_="secondary")
    db.create_run(conn, started_at="2026-07-25T09:00:00")
    services.record_sighting(conn, raw_name="女公爵", price=107500, is_requested=False, source="manual", is_primary=False)

    _write_preset(tmp_path, {
        "locations": [{"name": "B1F-A", "floor": "B1F", "x": 0.5, "y": 0.5}],
        "items": [{"name": "女公爵", "location": "B1F-A", "bag_pct": 33.0, "type": "secondary"}],
    })

    config.reapply_preset(conn, tmp_path)

    assert len(db.list_runs(conn)) == 1
    sightings = db.list_all_sightings(conn)
    assert len(sightings) == 1
    assert sightings[0]["price"] == 107500  # 完全沒被動到


def test_reapply_preset_returns_none_when_no_preset_file(conn, tmp_path):
    assert config.reapply_preset(conn, tmp_path) is None


def test_reapply_preset_endpoint(tmp_path):
    from fastapi.testclient import TestClient

    from app.api import create_app

    _write_preset(tmp_path, {
        "locations": [{"name": "金庫", "floor": "VAULT", "x": None, "y": None}],
        "items": [{"name": "淫蕩鞦韆六九號", "location": "金庫", "bag_pct": 15.0, "type": "secondary"}],
    })

    app = create_app(base_dir=tmp_path)
    with TestClient(app) as client:
        # 第一次啟動時 DB 是空的，lifespan 已經自動套用過一次 preset。
        resp = client.get("/api/items")
        assert len(resp.json()) == 1

        # 手動改動一個欄位，模擬「主揪修正占比後重發 preset」的情境。
        _write_preset(tmp_path, {
            "locations": [{"name": "金庫", "floor": "VAULT", "x": None, "y": None}],
            "items": [{"name": "淫蕩鞦韆六九號", "location": "金庫", "bag_pct": 18.0, "type": "secondary"}],
        })
        resp = client.post("/api/preset/reapply")
        assert resp.status_code == 200
        body = resp.json()
        assert body["items_updated"] == 1

        items = client.get("/api/items").json()
        assert items[0]["bag_pct"] == 18.0


def test_reapply_preset_endpoint_404_without_preset(tmp_path):
    from fastapi.testclient import TestClient

    from app.api import create_app

    app = create_app(base_dir=tmp_path)
    with TestClient(app) as client:
        resp = client.post("/api/preset/reapply")
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# 增補（共用輪換池）：preset.json 新格式 locations: [...]（複數），示範共用池
# ---------------------------------------------------------------------------

def test_load_preset_new_plural_locations_format_shared_pool(conn, tmp_path):
    """preset.json 的新格式：``locations: [名稱, ...]``（複數）取代舊的單數
    ``location``，一個展品可以同時屬於多個點位（示範 A1/B1 共用池）。"""
    _write_preset(tmp_path, {
        "locations": [
            {"name": "A1", "floor": "B1F", "x": 0.3, "y": 0.4},
            {"name": "B1", "floor": "B1F", "x": 0.5, "y": 0.4},
        ],
        "items": [
            {"name": "展品一", "locations": ["A1", "B1"], "bag_pct": 10.0, "type": "secondary"},
            {"name": "展品二", "locations": ["A1", "B1"], "bag_pct": 10.0, "type": "secondary"},
            {"name": "只在A1的展品", "locations": ["A1"], "bag_pct": 5.0, "type": "secondary"},
        ],
    })

    config.load_preset(conn, tmp_path)

    loc_a = db.get_location_by_name(conn, "A1")
    loc_b = db.get_location_by_name(conn, "B1")

    item1 = db.get_item_by_name(conn, "展品一")
    assert sorted(item1["location_ids"]) == sorted([loc_a["id"], loc_b["id"]])

    only_a1 = db.get_item_by_name(conn, "只在A1的展品")
    assert only_a1["location_ids"] == [loc_a["id"]]


def test_reapply_preset_new_plural_format_updates_shared_pool(conn, tmp_path):
    """H5 重新套用也要支援新格式，且能把一個展品的輪換池從單一點位擴充成
    多個點位（占比修正之外，主揪也可能事後才發現某個池其實是共用池）。"""
    loc_a = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.1)
    loc_b = db.create_location(conn, name="B1", floor="B1F", x=0.2, y=0.1)
    db.create_item(conn, name="展品一", location_ids=[loc_a["id"]], bag_pct=10.0, type_="secondary")

    _write_preset(tmp_path, {
        "locations": [
            {"name": "A1", "floor": "B1F", "x": 0.1, "y": 0.1},
            {"name": "B1", "floor": "B1F", "x": 0.2, "y": 0.1},
        ],
        "items": [
            {"name": "展品一", "locations": ["A1", "B1"], "bag_pct": 10.0, "type": "secondary"},
        ],
    })

    result = config.reapply_preset(conn, tmp_path)
    assert result["items_updated"] == 1

    updated = db.get_item_by_name(conn, "展品一")
    assert sorted(updated["location_ids"]) == sorted([loc_a["id"], loc_b["id"]])


# ---------------------------------------------------------------------------
# Fable 5 最終驗證追加：舊格式 preset 的單數 location 只合併、不覆寫
# ---------------------------------------------------------------------------

def test_reapply_legacy_singular_location_merges_and_never_removes(conn, tmp_path):
    """舊格式的 ``location``（單數）在結構上沒有能力表達「一個展品同時屬於
    多個點位的輪換池」，因此不能被讀成「這個池就只有這一個點位」。

    真實情境：使用者手上還放著本輪之前分發的舊格式 preset.json，升級後自己
    在 UI 建好共用池，一按「重新套用 preset」就會被收斂回單一位置——那是靜默
    的資料破壞。舊格式一律當成「至少屬於這個點位」以合併方式套用。
    """
    a1 = db.create_location(conn, name="A1", floor="2F", x=0.5, y=0.5)
    b1 = db.create_location(conn, name="B1", floor="2F", x=0.6, y=0.5)
    # 使用者自己把「甲」同時放進 A1 與 B1 的輪換池。
    item = db.create_item(conn, name="甲", location_ids=[a1["id"], b1["id"]], bag_pct=10.0)

    _write_preset(tmp_path, {
        "locations": [
            {"name": "A1", "floor": "2F", "x": 0.5, "y": 0.5},
            {"name": "B1", "floor": "2F", "x": 0.6, "y": 0.5},
        ],
        "items": [{"name": "甲", "location": "A1", "bag_pct": 10.0}],  # 舊格式：單數
    })
    config.reapply_preset(conn, tmp_path)

    pool = sorted(db.get_item_location_ids(conn, item["id"]))
    assert pool == sorted([a1["id"], b1["id"]]), "舊格式 reapply 不可移除使用者自建的池成員"


def test_reapply_new_format_locations_array_is_exhaustive(conn, tmp_path):
    """相對地，新格式的 ``locations`` 陣列是完整宣告——主揪就是靠它把修正過的
    輪換池推給大家，所以覆寫（含移除）才是預期行為。"""
    a1 = db.create_location(conn, name="A1", floor="2F", x=0.5, y=0.5)
    b1 = db.create_location(conn, name="B1", floor="2F", x=0.6, y=0.5)
    item = db.create_item(conn, name="甲", location_ids=[a1["id"], b1["id"]], bag_pct=10.0)

    _write_preset(tmp_path, {
        "locations": [
            {"name": "A1", "floor": "2F", "x": 0.5, "y": 0.5},
            {"name": "B1", "floor": "2F", "x": 0.6, "y": 0.5},
        ],
        "items": [{"name": "甲", "locations": ["A1"], "bag_pct": 10.0}],  # 新格式：陣列
    })
    config.reapply_preset(conn, tmp_path)

    assert db.get_item_location_ids(conn, item["id"]) == [a1["id"]],         "新格式的 locations 陣列是完整宣告，應覆寫成 preset 指定的池"


# ---------------------------------------------------------------------------
# v9：展品資格旗標 preset 相容語意
# ---------------------------------------------------------------------------

def test_load_preset_item_eligibility_flags_default_independently(conn, tmp_path):
    _write_preset(tmp_path, {
        "locations": [],
        "items": [
            {"name": "兩欄都缺", "bag_pct": 10.0},
            {"name": "只帶雙人", "bag_pct": 10.0, "requires_two_players": True},
            {"name": "只帶切割器", "bag_pct": 10.0, "requires_cutter": True},
        ],
    })

    config.load_preset(conn, tmp_path)

    assert db.get_item_by_name(conn, "兩欄都缺")["requires_two_players"] is False
    assert db.get_item_by_name(conn, "兩欄都缺")["requires_cutter"] is False
    assert db.get_item_by_name(conn, "只帶雙人")["requires_two_players"] is True
    assert db.get_item_by_name(conn, "只帶雙人")["requires_cutter"] is False
    assert db.get_item_by_name(conn, "只帶切割器")["requires_two_players"] is False
    assert db.get_item_by_name(conn, "只帶切割器")["requires_cutter"] is True


def test_load_preset_legacy_item_flags_are_orred_into_candidate_locations(conn, tmp_path):
    _write_preset(tmp_path, {
        "locations": [
            {"name": "A1", "floor": "B1F"},
            {"name": "B1", "floor": "B1F", "requires_cutter": True},
        ],
        "items": [{
            "name": "舊格式展品",
            "locations": ["A1", "B1"],
            "bag_pct": 10.0,
            "requires_two_players": True,
            "requires_cutter": True,
        }],
    })
    config.load_preset(conn, tmp_path)
    a1 = db.get_location_by_name(conn, "A1")
    b1 = db.get_location_by_name(conn, "B1")
    assert a1["requires_two_players"] is True
    assert a1["requires_cutter"] is True
    assert b1["requires_two_players"] is True
    assert b1["requires_cutter"] is True


def test_reapply_preset_ignores_deprecated_item_eligibility_flags(conn, tmp_path):
    db.create_item(
        conn,
        name="既有展品",
        requires_two_players=True,
        requires_cutter=True,
    )

    # 兩個 key 都缺：既有主檔設定完全保留。
    _write_preset(tmp_path, {"locations": [], "items": [{"name": "既有展品"}]})
    config.reapply_preset(conn, tmp_path)
    existing = db.get_item_by_name(conn, "既有展品")
    assert existing["requires_two_players"] is True
    assert existing["requires_cutter"] is True

    # 舊 preset 欄位不得再修改既有 item master；同時回報棄用欄位。
    _write_preset(tmp_path, {
        "locations": [],
        "items": [{"name": "既有展品", "requires_two_players": False}],
    })
    result = config.reapply_preset(conn, tmp_path)
    existing = db.get_item_by_name(conn, "既有展品")
    assert existing["requires_two_players"] is True
    assert existing["requires_cutter"] is True
    assert result["deprecated_item_flag_count"] == 1
    assert result["deprecated_item_flags_ignored"] == 1
    assert result["warnings"][0]["code"] == "deprecated_item_eligibility_flags"

    # reapply 對新 item 也忽略舊欄位；只有空 DB 初次 load 才做 legacy OR。
    _write_preset(tmp_path, {
        "locations": [],
        "items": [
            {"name": "既有展品", "requires_cutter": False},
            {"name": "新展品", "requires_cutter": True},
        ],
    })
    config.reapply_preset(conn, tmp_path)
    existing = db.get_item_by_name(conn, "既有展品")
    created = db.get_item_by_name(conn, "新展品")
    assert existing["requires_two_players"] is True
    assert existing["requires_cutter"] is True
    assert created["requires_two_players"] is False
    assert created["requires_cutter"] is False


def test_reapply_legacy_item_flags_do_not_update_existing_candidate_locations(conn, tmp_path):
    a1 = db.create_location(conn, name="A1", floor="B1F")
    item = db.create_item(conn, name="既有池展品", location_ids=[a1["id"]], bag_pct=10.0,
                          requires_two_players=False, requires_cutter=False)
    _write_preset(tmp_path, {
        "locations": [{"name": "A1", "floor": "B1F"}],
        "items": [{"name": "既有池展品", "locations": ["A1"],
                   "requires_two_players": True, "requires_cutter": True}],
    })
    result = config.reapply_preset(conn, tmp_path)
    updated_item = db.get_item(conn, item["id"])
    updated_location = db.get_location(conn, a1["id"])
    assert updated_item["requires_two_players"] is False
    assert updated_item["requires_cutter"] is False
    assert updated_location["requires_two_players"] is False
    assert updated_location["requires_cutter"] is False
    assert result["deprecated_item_flag_count"] == 2
