"""record_sighting() 的行為測試：模糊比對、去重、無場次丟棄、主目標流程。"""
from __future__ import annotations

from app import db, services

from .conftest import seed_basic_catalog


def test_record_sighting_no_active_run_returns_none(conn):
    seed_basic_catalog(conn)
    result = services.record_sighting(
        conn, raw_name="女公爵", price=107500, is_requested=False, source="ocr", is_primary=False
    )
    assert result is None
    # 沒有場次時，也不應該留下任何 sighting
    assert db.list_all_sightings(conn) == []


def test_record_sighting_fuzzy_match_secondary(conn):
    catalog = seed_basic_catalog(conn)
    db.create_run(conn, started_at="2026-07-25T10:00:00")

    # OCR 誤差：多一個空白、少一個字，仍要能模糊比對到「女公爵」
    result = services.record_sighting(
        conn, raw_name="女公 爵", price=107500, is_requested=False, source="ocr", is_primary=False
    )
    assert result is not None
    assert result["item_id"] == catalog["item_duchess"]["id"]
    assert result["item_name"] == "女公爵"
    assert result["price"] == 107500
    assert result["location_name"] == "B1F-A"

    rows = db.list_all_sightings(conn)
    assert len(rows) == 1


def test_record_sighting_unmatched_keeps_raw_text(conn):
    seed_basic_catalog(conn)
    db.create_run(conn, started_at="2026-07-25T10:00:00")

    result = services.record_sighting(
        conn, raw_name="完全沒聽過的名字ＸＹＺ", price=9999, is_requested=False, source="ocr", is_primary=False
    )
    assert result is not None
    assert result["item_id"] is None
    assert result["raw_text"] == "完全沒聽過的名字ＸＹＺ"

    rows = db.list_all_sightings(conn)
    assert len(rows) == 1
    assert rows[0]["item_id"] is None


def test_record_sighting_dedup_updates_existing_within_run(conn):
    catalog = seed_basic_catalog(conn)
    db.create_run(conn, started_at="2026-07-25T10:00:00")

    first = services.record_sighting(
        conn, raw_name="女公爵", price=100000, is_requested=False, source="ocr", is_primary=False
    )
    second = services.record_sighting(
        conn, raw_name="女公爵", price=107500, is_requested=True, source="ocr", is_primary=False
    )

    assert first["uid"] == second["uid"]  # 同一筆被更新，uid 不變
    assert second["price"] == 107500
    assert second["is_requested"] is True

    rows = db.list_sightings_by_run(conn, db.get_active_run(conn)["id"])
    assert len(rows) == 1
    assert rows[0]["item_id"] == catalog["item_duchess"]["id"]


def test_record_sighting_dedup_is_per_run(conn):
    seed_basic_catalog(conn)
    run1 = db.create_run(conn, started_at="2026-07-25T10:00:00")
    services.record_sighting(conn, raw_name="女公爵", price=1, is_requested=False, source="ocr", is_primary=False)
    db.end_run(conn, run1["id"], "2026-07-25T11:00:00")

    db.create_run(conn, started_at="2026-07-25T12:00:00")
    services.record_sighting(conn, raw_name="女公爵", price=2, is_requested=False, source="ocr", is_primary=False)

    # 兩個不同場次，各自一筆，不互相去重
    assert len(db.list_all_sightings(conn)) == 2


def test_record_sighting_primary_matched(conn):
    catalog = seed_basic_catalog(conn)
    run = db.create_run(conn, started_at="2026-07-25T10:00:00")

    result = services.record_sighting(
        conn, raw_name="最後的 放縱", price=0, is_requested=False, source="ocr", is_primary=True
    )
    assert result["type"] == "primary"
    assert result["matched"] is True
    assert result["primary_name"] == "最後的放縱"

    updated_run = db.get_run(conn, run["id"])
    assert updated_run["primary_name"] == "最後的放縱"
    # 主目標不建立 sighting
    assert db.list_all_sightings(conn) == []


def test_record_sighting_primary_unmatched_uses_raw_text(conn):
    seed_basic_catalog(conn)
    run = db.create_run(conn, started_at="2026-07-25T10:00:00")

    result = services.record_sighting(
        conn, raw_name="一個從沒見過的主目標名稱", price=0, is_requested=False, source="ocr", is_primary=True
    )
    assert result["matched"] is False
    assert result["primary_name"] == "一個從沒見過的主目標名稱"

    updated_run = db.get_run(conn, run["id"])
    assert updated_run["primary_name"] == "一個從沒見過的主目標名稱"


def test_record_sighting_dedup_is_by_item_not_location(conn):
    """增補（共用輪換池）：場內去重規則已改成「以 item 去重」（取代原本
    M1 的「同點位去重」）——位置現在可能未知或推定，不能再拿位置當去重
    鍵。同一個輪換池這次偵察到「不同展品」時，它們是兩件不同的東西，
    各自要有一筆獨立的紀錄，不能被合併成一筆（那樣會遺失其中一件的資料，
    比重複記錄更嚴重）。"""
    loc_a = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.2)
    loc_b = db.create_location(conn, name="B1", floor="B1F", x=0.3, y=0.2)
    item_a = db.create_item(
        conn, name="展品甲", location_ids=[loc_a["id"], loc_b["id"]], bag_pct=10.0, type_="secondary"
    )
    item_b = db.create_item(
        conn, name="展品乙", location_ids=[loc_a["id"], loc_b["id"]], bag_pct=12.0, type_="secondary"
    )
    db.create_run(conn, started_at="2026-07-25T10:00:00")

    first = services.record_sighting(
        conn, raw_name="展品甲", price=10000, is_requested=False, source="ocr", is_primary=False
    )
    second = services.record_sighting(
        conn, raw_name="展品乙", price=20000, is_requested=False, source="ocr", is_primary=False
    )

    # 反向測試（不會把兩個不同點位的不同展品合併成一筆）：兩個不同展品，
    # 各自要有自己的 uid、各自的紀錄，不能因為共用同一個輪換池就被去重
    # 合併掉其中一筆。
    assert first["uid"] != second["uid"]
    rows = db.list_all_sightings(conn)
    assert len(rows) == 2
    item_ids = {r["item_id"] for r in rows}
    assert item_ids == {item_a["id"], item_b["id"]}

    # 同一個展品再次命中：這才是去重更新既有紀錄（uid 不變）。
    third = services.record_sighting(
        conn, raw_name="展品甲", price=15000, is_requested=True, source="ocr", is_primary=False
    )
    assert third["uid"] == first["uid"]
    assert third["price"] == 15000
    assert len(db.list_all_sightings(conn)) == 2


def test_record_sighting_dedup_by_item_when_no_location(conn):
    """展品沒有所屬點位（不屬於任何輪換池）時，一樣以 item_id 去重——位置
    解析對這種展品是 no-op（pool 為空，位置永遠是 None）。"""
    seed_basic_catalog(conn)
    db.create_run(conn, started_at="2026-07-25T10:00:00")
    orphan = db.create_item(conn, name="無點位展品", location_ids=None, bag_pct=5.0, type_="secondary")

    first = services.record_sighting(
        conn, raw_name="無點位展品", price=100, is_requested=False, source="ocr", is_primary=False
    )
    second = services.record_sighting(
        conn, raw_name="無點位展品", price=200, is_requested=False, source="ocr", is_primary=False
    )
    assert first["uid"] == second["uid"]
    assert second["price"] == 200
    assert second["item_id"] == orphan["id"]
    assert second["location_id"] is None


def test_record_sighting_unmatched_dedup_by_normalized_raw_text(conn):
    """M10：未比對到展品的 OCR 誤讀，同場次內用 normalize 後的 raw_text 去重，
    避免同一句雜訊重複產生多筆待手動指派的紀錄。"""
    seed_basic_catalog(conn)
    db.create_run(conn, started_at="2026-07-25T10:00:00")

    first = services.record_sighting(
        conn, raw_name="從未見過的展品ＸＹＺ", price=100, is_requested=False, source="ocr", is_primary=False
    )
    # 第二次 OCR 讀到同一句話但全形/半形、空白略有差異（normalize 後相同）。
    second = services.record_sighting(
        conn, raw_name="從未見過的展品XYZ", price=200, is_requested=True, source="ocr", is_primary=False
    )

    assert first["uid"] == second["uid"]
    assert second["price"] == 200
    assert second["is_requested"] is True
    assert len(db.list_all_sightings(conn)) == 1


def test_record_sighting_manual_source(conn):
    seed_basic_catalog(conn)
    db.create_run(conn, started_at="2026-07-25T10:00:00")
    result = services.record_sighting(
        conn, raw_name="古董手鐲", price=33000, is_requested=False, source="manual", is_primary=False
    )
    assert result["source"] == "manual"
