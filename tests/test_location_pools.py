"""增補（共用輪換池與位置推定）：展品 ↔ 點位多對多、以及
``services.resolve_run_locations`` 的四步位置解析策略。

背景：原設計假設「展品隸屬單一點位 → 名稱可反推位置」；實戰回報不同點位
可以共用同一組輪換候選展品（例如 A1、B1 的候選展品都是同一組四件，每場
各自出一件、且不重複；也有「部分重疊」的池），名稱不再能唯一反推位置。
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app import db, services
from app.api import create_app


# ---------------------------------------------------------------------------
# db 層：展品 ↔ 點位多對多 CRUD
# ---------------------------------------------------------------------------

def test_item_can_belong_to_multiple_locations(conn):
    loc_a = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.1)
    loc_b = db.create_location(conn, name="B1", floor="B1F", x=0.2, y=0.1)

    item = db.create_item(conn, name="展品一", location_ids=[loc_a["id"], loc_b["id"]], bag_pct=10.0, type_="secondary")
    assert sorted(item["location_ids"]) == sorted([loc_a["id"], loc_b["id"]])

    fetched = db.get_item(conn, item["id"])
    assert sorted(fetched["location_ids"]) == sorted([loc_a["id"], loc_b["id"]])

    listed = {it["id"]: it for it in db.list_items(conn)}
    assert sorted(listed[item["id"]]["location_ids"]) == sorted([loc_a["id"], loc_b["id"]])


def test_set_item_locations_replaces_membership(conn):
    loc_a = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.1)
    loc_b = db.create_location(conn, name="B1", floor="B1F", x=0.2, y=0.1)
    loc_c = db.create_location(conn, name="C1", floor="B1F", x=0.3, y=0.1)
    item = db.create_item(conn, name="展品一", location_ids=[loc_a["id"], loc_b["id"]], bag_pct=10.0)

    db.update_item(conn, item["id"], location_ids=[loc_c["id"]])
    assert db.get_item(conn, item["id"])["location_ids"] == [loc_c["id"]]

    # 帶空清單 = 明確清空輪換池成員關係。
    db.update_item(conn, item["id"], location_ids=[])
    assert db.get_item(conn, item["id"])["location_ids"] == []

    # 不帶 location_ids 這個 key = 維持原狀不變。
    db.update_item(conn, item["id"], location_ids=[loc_a["id"]])
    db.update_item(conn, item["id"], bag_pct=99.0)
    assert db.get_item(conn, item["id"])["location_ids"] == [loc_a["id"]]


def test_list_items_for_location_returns_shared_pool_members(conn):
    loc_a = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.1)
    loc_b = db.create_location(conn, name="B1", floor="B1F", x=0.2, y=0.1)
    item1 = db.create_item(conn, name="展品一", location_ids=[loc_a["id"], loc_b["id"]], bag_pct=10.0)
    item2 = db.create_item(conn, name="展品二", location_ids=[loc_a["id"], loc_b["id"]], bag_pct=10.0)
    item3 = db.create_item(conn, name="展品三（只在A1）", location_ids=[loc_a["id"]], bag_pct=10.0)

    a1_members = {it["id"] for it in db.list_items_for_location(conn, loc_a["id"])}
    b1_members = {it["id"] for it in db.list_items_for_location(conn, loc_b["id"])}
    assert a1_members == {item1["id"], item2["id"], item3["id"]}
    assert b1_members == {item1["id"], item2["id"]}


def test_delete_location_clears_item_pool_membership_and_sighting_location(conn):
    loc_a = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.1)
    item = db.create_item(conn, name="展品一", location_ids=[loc_a["id"]], bag_pct=10.0)
    db.create_run(conn, started_at="2026-07-25T10:00:00")
    services.record_sighting(conn, raw_name="展品一", price=1000, is_requested=False, source="ocr", is_primary=False)

    sighting = db.list_all_sightings(conn)[0]
    assert sighting["location_id"] == loc_a["id"]

    assert db.delete_location(conn, loc_a["id"]) is True
    assert db.get_item(conn, item["id"])["location_ids"] == []
    reloaded = db.get_sighting(conn, sighting["uid"])
    assert reloaded["location_id"] is None
    assert reloaded["location_presumed"] == 0


def test_delete_item_removes_pool_membership_without_fk_error(conn):
    loc_a = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.1)
    item = db.create_item(conn, name="展品一", location_ids=[loc_a["id"]], bag_pct=10.0)
    assert db.delete_item(conn, item["id"]) is True
    assert db.list_items_for_location(conn, loc_a["id"]) == []


# ---------------------------------------------------------------------------
# resolve_run_locations：四步位置解析策略
# ---------------------------------------------------------------------------

def _make_shared_pool(conn, names, location_names, bag_pct=10.0):
    """建立 ``location_names`` 這些點位，並讓 ``names`` 這些展品全部共用同一個
    輪換池（候選集合完全相同）。回傳 (locations dict, items dict)。"""
    locs = {n: db.create_location(conn, name=n, floor="B1F", x=0.1, y=0.1) for n in location_names}
    loc_ids = [locs[n]["id"] for n in location_names]
    items = {n: db.create_item(conn, name=n, location_ids=loc_ids, bag_pct=bag_pct) for n in names}
    return locs, items


def test_unique_candidate_assigns_directly(conn):
    """唯一候選：展品只屬於一個點位 -> 直接指派，視為確定。"""
    loc = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.1)
    db.create_item(conn, name="展品一", location_ids=[loc["id"]], bag_pct=10.0)
    db.create_run(conn, started_at="2026-07-25T10:00:00")

    result = services.record_sighting(conn, raw_name="展品一", price=1000, is_requested=False, source="ocr", is_primary=False)
    assert result["location_id"] == loc["id"]
    assert result["location_presumed"] is False
    assert result["needs_review"] is False


def test_exclusion_resolves_partially_overlapping_pools(conn):
    """排除法（部分重疊）：A1={展品1,展品2,展品3}、B1={展品3,展品4,展品5}
    （展品3 同時屬於兩個池）。先看到展品1（只屬於 A1，唯一候選，直接確定），
    A1 因此被佔走；再看到展品3（候選 {A1,B1}）就能靠排除法確定為 B1
    （A1 已經被佔走），不需要用到推定分配。"""
    loc_a = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.1)
    loc_b = db.create_location(conn, name="B1", floor="B1F", x=0.2, y=0.1)
    item1 = db.create_item(conn, name="展品1", location_ids=[loc_a["id"]], bag_pct=10.0)
    item3 = db.create_item(conn, name="展品3", location_ids=[loc_a["id"], loc_b["id"]], bag_pct=10.0)
    db.create_item(conn, name="展品4", location_ids=[loc_b["id"]], bag_pct=10.0)
    db.create_run(conn, started_at="2026-07-25T10:00:00")

    services.record_sighting(conn, raw_name="展品1", price=1000, is_requested=False, source="ocr", is_primary=False)
    result3 = services.record_sighting(conn, raw_name="展品3", price=2000, is_requested=False, source="ocr", is_primary=False)

    assert result3["location_id"] == loc_b["id"]
    assert result3["location_presumed"] is False  # 排除法推出的唯一解，視為確定
    assert result3["needs_review"] is False

    s1 = db.find_sighting_by_run_item(conn, db.get_active_run(conn)["id"], item1["id"])
    assert s1["location_id"] == loc_a["id"]
    assert s1["location_presumed"] == 0


def test_presumed_assignment_for_identical_pool_is_stable_and_reproducible(conn):
    """推定分配：A1、B1 共用同一組候選池 {展品1,展品2,展品3,展品4}，這場只
    看到展品1、展品2（都還是歧義：兩者都可能在 A1 或 B1），數量剛好等於剩餘
    候選點位數 -> 各自分配一個位置、標記推定；多次呼叫 resolve（例如再新增
    一筆別的展品觸發重算）結果必須穩定不跳動。"""
    _locs, _items = _make_shared_pool(conn, ["展品1", "展品2", "展品3", "展品4"], ["A1", "B1"])
    db.create_run(conn, started_at="2026-07-25T10:00:00")

    r1 = services.record_sighting(conn, raw_name="展品1", price=1000, is_requested=False, source="ocr", is_primary=False)
    # 增補：r1 是「只看到展品1」那個當下的回傳值（此時候選點位數量比展品數
    # 多，屬於「仍無法分配」，位置留空）——只有等到展品2 也出現、群組大小
    # 才會跟候選點位數量打平，觸發推定分配。因此不能拿 r1 這個當下已經過期
    # 的快照斷言，要在展品2 也記錄下去之後，重新查一次展品1 最新的狀態。
    r2 = services.record_sighting(conn, raw_name="展品2", price=2000, is_requested=False, source="ocr", is_primary=False)
    s1 = services.sighting_to_view(conn, db.get_sighting(conn, r1["uid"]))  # type: ignore[arg-type]

    assert s1["location_presumed"] is True
    assert r2["location_presumed"] is True
    assert s1["location_id"] != r2["location_id"]
    assert {s1["location_id"], r2["location_id"]} == {_locs["A1"]["id"], _locs["B1"]["id"]}

    # 穩定可重現：再重算一次（模擬另一筆與此無關的紀錄觸發的重算），
    # 已經推定的兩筆位置不應該跳動、對調。
    run_id = db.get_active_run(conn)["id"]
    services.resolve_run_locations(conn, run_id)
    s1_again = db.get_sighting(conn, r1["uid"])
    s2_again = db.get_sighting(conn, r2["uid"])
    assert s1_again["location_id"] == s1["location_id"]
    assert s2_again["location_id"] == r2["location_id"]


def test_presumed_assignment_can_be_swapped_manually(conn):
    """使用者拍板：推定的位置可能對調，前端用兩次 PUT 完成一鍵對調。"""
    locs, _items = _make_shared_pool(conn, ["展品1", "展品2"], ["A1", "B1"])
    db.create_run(conn, started_at="2026-07-25T10:00:00")
    r1 = services.record_sighting(conn, raw_name="展品1", price=1000, is_requested=False, source="ocr", is_primary=False)
    r2 = services.record_sighting(conn, raw_name="展品2", price=2000, is_requested=False, source="ocr", is_primary=False)
    # r1 是「只看到展品1」當下的快照（那時位置留空），要在展品2 也記錄之後
    # 重新查一次才是最終的推定結果（見上一個測試的說明）。
    s1 = db.get_sighting(conn, r1["uid"])
    assert s1["location_presumed"] == 1 and r2["location_presumed"] is True

    other_loc = r2["location_id"]
    my_loc = s1["location_id"]

    updated1 = db.update_sighting(conn, r1["uid"], location_id=other_loc, location_presumed=False)
    updated2 = db.update_sighting(conn, r2["uid"], location_id=my_loc, location_presumed=False)
    assert updated1["location_id"] == other_loc
    assert updated2["location_id"] == my_loc
    assert updated1["location_presumed"] == 0
    assert updated2["location_presumed"] == 0


def test_cannot_resolve_leaves_location_blank(conn):
    """仍無法分配（候選點位數 > 展品數，資訊不足）：位置留空，不猜測、
    也不標 needs_review（跟「超量」不同，這是「不夠的資訊」而不是「衝突」）。"""
    loc_a = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.1)
    loc_b = db.create_location(conn, name="B1", floor="B1F", x=0.2, y=0.1)
    loc_c = db.create_location(conn, name="C1", floor="B1F", x=0.3, y=0.1)
    db.create_item(conn, name="展品一", location_ids=[loc_a["id"], loc_b["id"], loc_c["id"]], bag_pct=10.0)
    db.create_run(conn, started_at="2026-07-25T10:00:00")

    result = services.record_sighting(conn, raw_name="展品一", price=1000, is_requested=False, source="ocr", is_primary=False)
    assert result["location_id"] is None
    assert result["location_presumed"] is False
    assert result["needs_review"] is False


def test_overquota_pool_sightings_marks_location_conflict(conn):
    """超量 -> location_conflict：同一輪換池的候選點位只有 2 個，卻同時偵察到
    3 件不同展品（幾乎必然是 OCR 把同池的另一件誤判成別的展品）——多出來的
    那些應該標 location_conflict、位置留空，不能靜靜吞掉。

    REVIEW-4 M6：位置衝突改用獨立的 ``location_conflict`` 欄位，不再複用
    ``needs_review``（``needs_review`` 前端固定顯示「低信心度自動比對」，
    對這種比對分數其實很高、純粹是位置衝突的紀錄是誤導）。"""
    locs, _items = _make_shared_pool(conn, ["展品1", "展品2", "展品3"], ["A1", "B1"])
    db.create_run(conn, started_at="2026-07-25T10:00:00")

    r1 = services.record_sighting(conn, raw_name="展品1", price=1000, is_requested=False, source="ocr", is_primary=False)
    r2 = services.record_sighting(conn, raw_name="展品2", price=2000, is_requested=False, source="ocr", is_primary=False)
    r3 = services.record_sighting(conn, raw_name="展品3", price=3000, is_requested=False, source="ocr", is_primary=False)

    all_results = [
        db.get_sighting(conn, r1["uid"]),
        db.get_sighting(conn, r2["uid"]),
        db.get_sighting(conn, r3["uid"]),
    ]
    assert all(r["location_conflict"] == 1 for r in all_results)
    assert all(r["location_id"] is None for r in all_results)
    # needs_review 語意完全不同（模糊比對信心度低/價格為 0），這裡不該被
    # 位置衝突牽連。
    assert all(r["needs_review"] == 0 for r in all_results)


# ---------------------------------------------------------------------------
# 手動指派驗證候選（API 層）
# ---------------------------------------------------------------------------

def make_client(tmp_path):
    app = create_app(base_dir=tmp_path)
    return TestClient(app)


def test_manual_assign_location_rejects_non_candidate(tmp_path):
    client = make_client(tmp_path)
    with client:
        loc_a = client.post("/api/locations", json={"name": "A1", "floor": "B1F", "x": 0.1, "y": 0.1}).json()
        loc_x = client.post("/api/locations", json={"name": "X1", "floor": "B1F", "x": 0.5, "y": 0.5}).json()
        client.post("/api/items", json={"name": "展品一", "location_ids": [loc_a["id"]], "bag_pct": 10.0, "type": "secondary"})
        client.post("/api/runs", json={"players": 1, "note": ""})
        resp = client.post(
            "/api/sightings/ocr",
            json={"raw_name": "展品一", "price": 1000, "is_requested": False, "is_primary": False},
        )
        uid = resp.json()["data"]["uid"]

        bad = client.put(f"/api/sightings/{uid}", json={"location_id": loc_x["id"]})
        assert bad.status_code == 409

        ok = client.put(f"/api/sightings/{uid}", json={"location_id": loc_a["id"]})
        assert ok.status_code == 200
        assert ok.json()["location_id"] == loc_a["id"]
        assert ok.json()["location_presumed"] is False


def test_manual_assign_location_without_item_rejected(tmp_path):
    client = make_client(tmp_path)
    with client:
        loc_a = client.post("/api/locations", json={"name": "A1", "floor": "B1F", "x": 0.1, "y": 0.1}).json()
        client.post("/api/runs", json={"players": 1, "note": ""})
        resp = client.post(
            "/api/sightings/ocr",
            json={"raw_name": "從沒見過的名字", "price": 1000, "is_requested": False, "is_primary": False},
        )
        uid = resp.json()["data"]["uid"]
        assert resp.json()["data"]["item_id"] is None

        bad = client.put(f"/api/sightings/{uid}", json={"location_id": loc_a["id"]})
        assert bad.status_code == 400


def test_manual_assign_location_null_resets_to_pending(tmp_path):
    client = make_client(tmp_path)
    with client:
        loc_a = client.post("/api/locations", json={"name": "A1", "floor": "B1F", "x": 0.1, "y": 0.1}).json()
        client.post("/api/items", json={"name": "展品一", "location_ids": [loc_a["id"]], "bag_pct": 10.0, "type": "secondary"})
        client.post("/api/runs", json={"players": 1, "note": ""})
        resp = client.post(
            "/api/sightings/ocr",
            json={"raw_name": "展品一", "price": 1000, "is_requested": False, "is_primary": False},
        )
        uid = resp.json()["data"]["uid"]
        assert resp.json()["data"]["location_id"] == loc_a["id"]

        cleared = client.put(f"/api/sightings/{uid}", json={"location_id": None})
        assert cleared.status_code == 200
        # 唯一候選：resolve_run_locations 重算後立刻又指派回同一個位置
        # （這是預期行為——只有一個候選點位，清空後馬上又被重新確定）。
        assert cleared.json()["location_id"] == loc_a["id"]


def test_item_update_location_ids_triggers_reresolve_for_active_run(tmp_path):
    """更新展品的輪換池成員關係（例如編輯模式改所屬點位）也要讓進行中場次
    重新解析——例如把某個造成衝突的候選點位移除掉之後，其他歧義可能因此
    變得可以判斷。"""
    client = make_client(tmp_path)
    with client:
        loc_a = client.post("/api/locations", json={"name": "A1", "floor": "B1F", "x": 0.1, "y": 0.1}).json()
        loc_b = client.post("/api/locations", json={"name": "B1", "floor": "B1F", "x": 0.2, "y": 0.1}).json()
        item1 = client.post(
            "/api/items",
            json={"name": "展品1", "location_ids": [loc_a["id"], loc_b["id"]], "bag_pct": 10.0, "type": "secondary"},
        ).json()
        client.post(
            "/api/items",
            json={"name": "展品2", "location_ids": [loc_a["id"], loc_b["id"]], "bag_pct": 10.0, "type": "secondary"},
        )
        client.post("/api/runs", json={"players": 1, "note": ""})
        client.post("/api/sightings/ocr", json={"raw_name": "展品1", "price": 1000, "is_requested": False, "is_primary": False})
        client.post("/api/sightings/ocr", json={"raw_name": "展品2", "price": 2000, "is_requested": False, "is_primary": False})

        # 把展品1 的輪換池收斂成只剩 A1（唯一候選）。
        resp = client.put(f"/api/items/{item1['id']}", json={"location_ids": [loc_a["id"]]})
        assert resp.status_code == 200

        run = client.get("/api/runs/active").json()
        detail = client.get(f"/api/runs/{run['id']}").json()
        by_name = {s["item_name"]: s for s in detail["sightings"]}
        assert by_name["展品1"]["location_id"] == loc_a["id"]
        assert by_name["展品1"]["location_presumed"] is False
        assert by_name["展品2"]["location_id"] == loc_b["id"]
        assert by_name["展品2"]["location_presumed"] is False


# ---------------------------------------------------------------------------
# 展品 CRUD（多對多）：API 層
# ---------------------------------------------------------------------------

def test_item_crud_with_multiple_location_ids(tmp_path):
    client = make_client(tmp_path)
    with client:
        loc_a = client.post("/api/locations", json={"name": "A1", "floor": "B1F", "x": 0.1, "y": 0.1}).json()
        loc_b = client.post("/api/locations", json={"name": "B1", "floor": "B1F", "x": 0.2, "y": 0.1}).json()

        created = client.post(
            "/api/items",
            json={"name": "展品一", "location_ids": [loc_a["id"], loc_b["id"]], "bag_pct": 10.0, "type": "secondary"},
        ).json()
        assert sorted(created["location_ids"]) == sorted([loc_a["id"], loc_b["id"]])

        updated = client.put(f"/api/items/{created['id']}", json={"location_ids": [loc_a["id"]]}).json()
        assert updated["location_ids"] == [loc_a["id"]]

        listed = client.get("/api/items").json()
        assert listed[0]["location_ids"] == [loc_a["id"]]


def test_create_item_rejects_unknown_location_id(tmp_path):
    client = make_client(tmp_path)
    with client:
        resp = client.post(
            "/api/items", json={"name": "展品一", "location_ids": [9999], "bag_pct": 10.0, "type": "secondary"}
        )
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# stats：location_names（複數）
# ---------------------------------------------------------------------------

def test_stats_items_reports_location_names_plural(conn):
    locs, _items = _make_shared_pool(conn, ["展品1"], ["A1", "B1"])
    rows = services.stats_items(conn)
    row = next(r for r in rows if r["name"] == "展品1")
    assert sorted(row["location_names"]) == sorted(["A1", "B1"])
    assert sorted(row["location_ids"]) == sorted([locs["A1"]["id"], locs["B1"]["id"]])


def test_stats_locations_lists_shared_pool_under_both_locations(conn):
    _locs, items = _make_shared_pool(conn, ["展品1", "展品2"], ["A1", "B1"])
    rows = {r["name"]: r for r in services.stats_locations(conn)}
    a1_item_ids = {it["item_id"] for it in rows["A1"]["items"]}
    b1_item_ids = {it["item_id"] for it in rows["B1"]["items"]}
    assert a1_item_ids == {items["展品1"]["id"], items["展品2"]["id"]}
    assert b1_item_ids == {items["展品1"]["id"], items["展品2"]["id"]}


# ---------------------------------------------------------------------------
# export/import：sighting 的 location_name 跨機以名稱解析
# ---------------------------------------------------------------------------

def test_export_sighting_includes_location_name_and_presumed_flag(conn):
    loc = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.1)
    db.create_item(conn, name="展品一", location_ids=[loc["id"]], bag_pct=10.0)
    db.create_run(conn, started_at="2026-07-25T09:00:00")
    services.record_sighting(conn, raw_name="展品一", price=1000, is_requested=False, source="manual", is_primary=False)

    payload = services.export_data(conn)
    s = payload["runs"][0]["sightings"][0]
    assert s["location_name"] == "A1"
    assert s["location_presumed"] is False


def test_import_resolves_location_by_name_cross_machine(conn, tmp_path):
    """C1 的做法延伸到位置：來源機的 location_id 對目的機沒有共同意義，
    匯入時一律用 ``location_name`` 在本機重新查詢、驗證確實是這個展品在
    本機的候選點位之一，才寫入 sighting.location_id。"""
    source_conn = db.get_connection(tmp_path / "source.db")
    # 來源機的點位/展品 id 分配刻意跟目的機不同（先建一些佔位資料）。
    db.create_location(source_conn, name="佔位點位", floor="B1F", x=0.9, y=0.9)
    loc_source = db.create_location(source_conn, name="A1", floor="B1F", x=0.1, y=0.1)
    db.create_item(source_conn, name="展品一", location_ids=[loc_source["id"]], bag_pct=10.0)
    db.create_run(source_conn, started_at="2026-07-25T09:00:00")
    services.record_sighting(source_conn, raw_name="展品一", price=1000, is_requested=False, source="manual", is_primary=False)
    payload = services.export_data(source_conn)
    source_conn.close()

    # 目的機：同名點位、同名展品，但 AUTOINCREMENT id 分配不同。
    loc_dest = db.create_location(conn, name="A1", floor="B1F", x=0.2, y=0.2)
    db.create_item(conn, name="展品一", location_ids=[loc_dest["id"]], bag_pct=10.0)
    assert loc_dest["id"] != loc_source["id"]

    stats = services.import_data(conn, payload)
    assert stats["sightings_created"] == 1

    imported_run = db.list_runs(conn)[0]
    sighting = db.list_sightings_by_run(conn, imported_run["id"])[0]
    assert sighting["location_id"] == loc_dest["id"]


def test_import_location_not_in_local_candidate_pool_falls_back_to_none(conn, tmp_path):
    """兩台機器的 preset/輪換池設定不一致時（來源機的展品屬於這個點位，
    本機的同名展品卻不屬於這個點位），保守地不寫入位置，避免留下一筆
    「位置」與「輪換池」互相矛盾的紀錄。"""
    source_conn = db.get_connection(tmp_path / "source2.db")
    loc_source = db.create_location(source_conn, name="A1", floor="B1F", x=0.1, y=0.1)
    db.create_item(source_conn, name="展品一", location_ids=[loc_source["id"]], bag_pct=10.0)
    db.create_run(source_conn, started_at="2026-07-25T09:00:00")
    services.record_sighting(source_conn, raw_name="展品一", price=1000, is_requested=False, source="manual", is_primary=False)
    payload = services.export_data(source_conn)
    source_conn.close()

    # 本機的「展品一」根本沒有被分配到任何點位（跟來源機不一致）。
    db.create_location(conn, name="A1", floor="B1F", x=0.2, y=0.2)
    db.create_item(conn, name="展品一", location_ids=[], bag_pct=10.0)

    services.import_data(conn, payload)
    imported_run = db.list_runs(conn)[0]
    sighting = db.list_sightings_by_run(conn, imported_run["id"])[0]
    assert sighting["location_id"] is None


def test_import_legacy_payload_without_location_presumed_field_defaults_false(conn):
    """舊格式（沒有 location_presumed 欄位）匯入應該安全地預設為 False，
    不因為缺欄位而丟例外。"""
    legacy_payload = {
        "schema_version": 1,
        "runs": [
            {
                "id": 1,
                "started_at": "2026-07-25T09:00:00",
                "ended_at": None,
                "primary_name": None,
                "primary_price": 0,
                "players": 1,
                "note": "",
                "sightings": [
                    {
                        "uid": "legacy-loc-1",
                        "run_id": 1,
                        "item_name": None,
                        "location_name": None,
                        "raw_text": "舊格式紀錄",
                        "price": 100,
                        "is_requested": False,
                        "recorded_at": "2026-07-25T09:05:00",
                        "source": "manual",
                    }
                ],
            }
        ],
    }
    stats = services.import_data(conn, legacy_payload)
    assert stats["sightings_created"] == 1
    sighting = db.list_all_sightings(conn)[0]
    assert sighting["location_id"] is None
    assert sighting["location_presumed"] == 0


# ---------------------------------------------------------------------------
# REVIEW-4（第四輪）H1/H2/H3/M1/M2/M3/M4/L2：共用位置佔用表重構
# ---------------------------------------------------------------------------

def test_h1_single_candidate_overquota_marks_conflict_not_both_confirmed(conn):
    """H1：3 件展品都只屬於同一個點位（唯一候選），同場記到其中 2 件——
    舊版 Pass 0 對 len(pool)==1 直接寫入確定、不檢查佔用，兩筆會同時被
    「確定」指派到同一個點位。新版必須偵測到衝突，兩筆都留白 + 標記
    location_conflict，不能有兩筆同時指向同一個位置。"""
    loc_a = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.1)
    db.create_item(conn, name="展品甲", location_ids=[loc_a["id"]], bag_pct=10.0)
    db.create_item(conn, name="展品乙", location_ids=[loc_a["id"]], bag_pct=10.0)
    db.create_item(conn, name="展品丙", location_ids=[loc_a["id"]], bag_pct=10.0)
    db.create_run(conn, started_at="2026-07-25T10:00:00")

    r1 = services.record_sighting(conn, raw_name="展品甲", price=1000, is_requested=False, source="ocr", is_primary=False)
    r2 = services.record_sighting(conn, raw_name="展品乙", price=2000, is_requested=False, source="ocr", is_primary=False)

    s1 = db.get_sighting(conn, r1["uid"])
    s2 = db.get_sighting(conn, r2["uid"])
    # 不變量：一個點位一場只能被一筆佔用——兩筆不可能同時是 A1。
    assert not (s1["location_id"] == loc_a["id"] and s2["location_id"] == loc_a["id"])
    assert s1["location_id"] is None and s2["location_id"] is None
    assert s1["location_conflict"] == 1 and s2["location_conflict"] == 1


def test_h2_partially_overlapping_pools_cross_group_conflict(conn):
    """H2：X1,X2 池={A1,B1}；Y1,Y2 池={B1,C1}（部分重疊，經由 B1 連通）。
    4 件展品只有 3 個候選點位（A1,B1,C1），不可行——舊版分組互不知情，會把
    B1 同時配給 X 組跟 Y 組其中一筆，出現自相矛盾的重複推定。新版整個連通
    元件一起用最大匹配判斷,偵測到無法讓全部 4 筆都拿到位置,四筆一起標記
    location_conflict、留白,不會出現重複佔用。"""
    loc_a = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.1)
    loc_b = db.create_location(conn, name="B1", floor="B1F", x=0.2, y=0.1)
    loc_c = db.create_location(conn, name="C1", floor="B1F", x=0.3, y=0.1)
    db.create_item(conn, name="X1", location_ids=[loc_a["id"], loc_b["id"]], bag_pct=10.0)
    db.create_item(conn, name="X2", location_ids=[loc_a["id"], loc_b["id"]], bag_pct=10.0)
    db.create_item(conn, name="Y1", location_ids=[loc_b["id"], loc_c["id"]], bag_pct=10.0)
    db.create_item(conn, name="Y2", location_ids=[loc_b["id"], loc_c["id"]], bag_pct=10.0)
    db.create_run(conn, started_at="2026-07-25T10:00:00")

    for name in ["X1", "X2", "Y1", "Y2"]:
        services.record_sighting(conn, raw_name=name, price=1000, is_requested=False, source="ocr", is_primary=False)

    rows = {r["item_id"]: r for r in db.list_all_sightings(conn)}
    location_ids = [r["location_id"] for r in rows.values()]
    non_null = [loc for loc in location_ids if loc is not None]
    # 不變量：不可以有重複的位置（不論是否全部都失敗）。
    assert len(non_null) == len(set(non_null))
    # 4 件展品、3 個位置，不可行：全部應該留白 + 標記衝突。
    assert all(r["location_id"] is None for r in rows.values())
    assert all(r["location_conflict"] == 1 for r in rows.values())


def test_l2_hall_theorem_case_forced_sighting_is_confirmed(conn):
    """L2：X{A1,B1}、Y{A1,B1}、Z{A1,B1,C1}——依 Hall 定理，Z 在每一組完美
    匹配裡都必然拿到 C1（X、Y 只能在 A1/B1 之間互換），舊版「只處理候選
    集合完全相同的分組」會把 Z 留白（Z 的候選集合跟 X/Y 不同，不會被分到
    同一組）。新版最大匹配 + 唯一性檢查應該正確判斷 Z 為確定，X/Y 仍是
    推定（可能互換）。"""
    loc_a = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.1)
    loc_b = db.create_location(conn, name="B1", floor="B1F", x=0.2, y=0.1)
    loc_c = db.create_location(conn, name="C1", floor="B1F", x=0.3, y=0.1)
    db.create_item(conn, name="X", location_ids=[loc_a["id"], loc_b["id"]], bag_pct=10.0)
    db.create_item(conn, name="Y", location_ids=[loc_a["id"], loc_b["id"]], bag_pct=10.0)
    db.create_item(conn, name="Z", location_ids=[loc_a["id"], loc_b["id"], loc_c["id"]], bag_pct=10.0)
    db.create_run(conn, started_at="2026-07-25T10:00:00")

    for name in ["X", "Y", "Z"]:
        services.record_sighting(conn, raw_name=name, price=1000, is_requested=False, source="ocr", is_primary=False)

    by_name = {}
    for r in db.list_all_sightings(conn):
        item = db.get_item(conn, r["item_id"])
        by_name[item["name"]] = r

    assert by_name["Z"]["location_id"] == loc_c["id"]
    assert by_name["Z"]["location_presumed"] == 0
    assert by_name["Z"]["location_conflict"] == 0
    assert by_name["X"]["location_presumed"] == 1
    assert by_name["Y"]["location_presumed"] == 1
    assert {by_name["X"]["location_id"], by_name["Y"]["location_id"]} == {loc_a["id"], loc_b["id"]}


def test_m1_same_second_tie_break_is_stable_by_uid(conn):
    """M1：SOLO 只屬 A1；P1、P2 都屬 {A1,B1}；三筆記錄時間完全相同（同秒）。
    排除法應該用 (recorded_at, uid) 當 tie-breaker 得到穩定結果，而不是
    依賴 SQLite 對同值排序不保證的順序。多次重算（呼叫 resolve_run_locations）
    不應該讓已經推導出的結果換來換去。"""
    loc_a = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.1)
    loc_b = db.create_location(conn, name="B1", floor="B1F", x=0.2, y=0.1)
    db.create_item(conn, name="SOLO", location_ids=[loc_a["id"]], bag_pct=10.0)
    db.create_item(conn, name="P1", location_ids=[loc_a["id"], loc_b["id"]], bag_pct=10.0)
    db.create_item(conn, name="P2", location_ids=[loc_a["id"], loc_b["id"]], bag_pct=10.0)
    run = db.create_run(conn, started_at="2026-07-25T10:00:00")

    same_ts = "2026-07-25T10:00:05"
    solo_item = db.get_item_by_name(conn, "SOLO")
    p1_item = db.get_item_by_name(conn, "P1")
    p2_item = db.get_item_by_name(conn, "P2")
    db.create_sighting(conn, uid="uid-solo", run_id=run["id"], recorded_at=same_ts, item_id=solo_item["id"], price=1)
    db.create_sighting(conn, uid="uid-p1", run_id=run["id"], recorded_at=same_ts, item_id=p1_item["id"], price=2)
    db.create_sighting(conn, uid="uid-p2", run_id=run["id"], recorded_at=same_ts, item_id=p2_item["id"], price=3)

    services.resolve_run_locations(conn, run["id"])
    first_solo = db.get_sighting(conn, "uid-solo")
    first_p1 = db.get_sighting(conn, "uid-p1")
    first_p2 = db.get_sighting(conn, "uid-p2")
    assert first_solo["location_id"] == loc_a["id"]
    # SOLO 佔走 A1 之後，P1/P2 只剩 B1 可搶——排除法應該判定衝突（兩筆搶
    # 同一個剩餘位置），而不是隨機選一筆宣告確定。
    assert first_p1["location_conflict"] == 1
    assert first_p2["location_conflict"] == 1

    # 重複呼叫多次，結果必須完全穩定（不會因為呼叫順序/字典迭代而跳動）。
    for _ in range(3):
        services.resolve_run_locations(conn, run["id"])
        again_solo = db.get_sighting(conn, "uid-solo")
        again_p1 = db.get_sighting(conn, "uid-p1")
        again_p2 = db.get_sighting(conn, "uid-p2")
        assert again_solo["location_id"] == first_solo["location_id"]
        assert again_p1["location_id"] == first_p1["location_id"] == None
        assert again_p2["location_id"] == first_p2["location_id"] == None


def test_m1_list_sightings_by_run_orders_same_second_by_uid(conn):
    """M1：recorded_at 只有秒精度，list_sightings_by_run 加了 ``, uid``
    tie-breaker 之後，同秒的多筆紀錄排序結果應該穩定可重現（用 uid 字母序
    排序，不依賴 SQLite 內部實作細節）。"""
    run = db.create_run(conn, started_at="2026-07-25T10:00:00")
    same_ts = "2026-07-25T10:00:05"
    db.create_sighting(conn, uid="uid-zzz", run_id=run["id"], recorded_at=same_ts, price=1)
    db.create_sighting(conn, uid="uid-aaa", run_id=run["id"], recorded_at=same_ts, price=2)
    rows = db.list_sightings_by_run(conn, run["id"])
    assert [r["uid"] for r in rows] == ["uid-aaa", "uid-zzz"]


def test_m2_manual_location_invalidated_when_pool_edited_out(conn):
    """M2：sighting 手動指派在 C1，之後池被編輯成只剩 {A1,B1}（C1 被移除）
    ——重算後應該清除這筆的位置並標記 needs_review，不能讓 UI 顯示一個
    候選下拉裡根本選不到的「確定」位置。"""
    loc_a = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.1)
    loc_b = db.create_location(conn, name="B1", floor="B1F", x=0.2, y=0.1)
    loc_c = db.create_location(conn, name="C1", floor="B1F", x=0.3, y=0.1)
    item = db.create_item(conn, name="展品W", location_ids=[loc_a["id"], loc_b["id"], loc_c["id"]], bag_pct=10.0)
    run = db.create_run(conn, started_at="2026-07-25T10:00:00")
    db.create_sighting(
        conn, uid="uid-w", run_id=run["id"], recorded_at="2026-07-25T10:00:00",
        item_id=item["id"], price=1000, location_id=loc_c["id"], location_presumed=False,
        location_source="manual",
    )

    db.update_item(conn, item["id"], location_ids=[loc_a["id"], loc_b["id"]])
    services.resolve_run_locations(conn, run["id"])

    reloaded = db.get_sighting(conn, "uid-w")
    assert reloaded["location_id"] is None
    assert reloaded["location_source"] is None
    assert reloaded["needs_review"] == 1


def test_m2_manual_location_invalidated_when_pool_emptied(conn):
    """M2：池被整個清空時同樣要清除失效的手動指派。"""
    loc_a = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.1)
    item = db.create_item(conn, name="展品W", location_ids=[loc_a["id"]], bag_pct=10.0)
    run = db.create_run(conn, started_at="2026-07-25T10:00:00")
    db.create_sighting(
        conn, uid="uid-w", run_id=run["id"], recorded_at="2026-07-25T10:00:00",
        item_id=item["id"], price=1000, location_id=loc_a["id"], location_presumed=False,
        location_source="manual",
    )

    db.update_item(conn, item["id"], location_ids=[])
    services.resolve_run_locations(conn, run["id"])

    reloaded = db.get_sighting(conn, "uid-w")
    assert reloaded["location_id"] is None
    assert reloaded["needs_review"] == 1


def test_m3_import_triggers_location_resolution(conn, tmp_path):
    """M3：匯入完全不觸發位置重算的話，目標機展品池只有唯一候選也會停在
    NULL——匯入之後應該自動解析出位置（不需要使用者再手動點一下才觸發）。"""
    source_conn = db.get_connection(tmp_path / "source_m3.db")
    loc_source = db.create_location(source_conn, name="A1", floor="B1F", x=0.1, y=0.1)
    db.create_item(source_conn, name="展品一", location_ids=[loc_source["id"]], bag_pct=10.0)
    db.create_run(source_conn, started_at="2026-07-25T09:00:00")
    services.record_sighting(source_conn, raw_name="展品一", price=1000, is_requested=False, source="manual", is_primary=False)
    payload = services.export_data(source_conn)
    source_conn.close()

    # 目的機：同名點位/展品，唯一候選也是 A1（本機從未看過這筆紀錄，
    # 匯入前這個展品在本機池裡的位置從未被解析過）。
    loc_dest = db.create_location(conn, name="A1", floor="B1F", x=0.2, y=0.2)
    db.create_item(conn, name="展品一", location_ids=[loc_dest["id"]], bag_pct=10.0)

    stats = services.import_data(conn, payload)
    assert stats["sightings_created"] == 1

    imported_run = db.list_runs(conn)[0]
    sighting = db.list_sightings_by_run(conn, imported_run["id"])[0]
    assert sighting["location_id"] == loc_dest["id"]


def test_m4_reapply_missing_location_keys_does_not_touch_user_pool(conn, tmp_path):
    """M4：preset.json 的展品項目完全沒有 ``location``/``locations`` 這兩個
    key（舊格式很常見——本輪之前分發出去的所有 preset.json 都是這種格式），
    reapply 不應該把這解讀成「清空輪換池」，必須維持使用者在 UI 自建的池
    不變。"""
    from app import config

    loc_a = db.create_location(conn, name="A1", floor="B1F", x=0.1, y=0.1)
    loc_b = db.create_location(conn, name="B1", floor="B1F", x=0.2, y=0.1)
    item = db.create_item(conn, name="女公爵", location_ids=[loc_a["id"], loc_b["id"]], bag_pct=10.0)

    preset_path = config.get_preset_path(tmp_path)
    preset_path.write_text(
        '{"locations": [{"name": "A1", "floor": "B1F"}, {"name": "B1", "floor": "B1F"}], '
        '"items": [{"name": "女公爵", "bag_pct": 25.0, "type": "secondary"}]}',
        encoding="utf-8",
    )

    result = config.reapply_preset(conn, tmp_path)
    assert result["items_updated"] == 1

    updated = db.get_item(conn, item["id"])
    # 占比有更新（preset 明確帶了 bag_pct），但輪換池成員完全沒被動到。
    assert updated["bag_pct"] == 25.0
    assert sorted(updated["location_ids"]) == sorted([loc_a["id"], loc_b["id"]])


# ---------------------------------------------------------------------------
# H3：手動指派佔用衝突 409、原子對調端點
# ---------------------------------------------------------------------------

def test_h3_manual_assign_rejects_location_already_occupied_this_run(tmp_path):
    """H3 (a)：X 已經確定在 A1，PUT sighting Y（候選池含 A1、B1）帶
    location_id=A1 應該被擋下（409），並在訊息中指出是哪一筆佔用的——
    不能像舊版一樣讓兩筆同時指向同一個位置、都顯示成「確定」。"""
    client = make_client(tmp_path)
    with client:
        loc_a = client.post("/api/locations", json={"name": "A1", "floor": "B1F", "x": 0.1, "y": 0.1}).json()
        loc_b = client.post("/api/locations", json={"name": "B1", "floor": "B1F", "x": 0.2, "y": 0.1}).json()
        # 展品X 只屬於 A1（唯一候選，OCR 後直接確定），展品Y 候選是 {A1,B1}
        # 但目前只有 X 這一筆出現，不會觸發推定分配（避免測試依賴 matching
        # 的內部分配細節）——這裡要驗證的是佔用檢查本身，不是分配策略。
        client.post("/api/items", json={"name": "展品X", "location_ids": [loc_a["id"]], "bag_pct": 10.0, "type": "secondary"})
        client.post("/api/items", json={"name": "展品Y", "location_ids": [loc_a["id"], loc_b["id"]], "bag_pct": 10.0, "type": "secondary"})
        client.post("/api/runs", json={"players": 1, "note": ""})
        x_uid = client.post(
            "/api/sightings/ocr", json={"raw_name": "展品X", "price": 1000, "is_requested": False, "is_primary": False}
        ).json()["data"]["uid"]
        y_uid = client.post(
            "/api/sightings/ocr", json={"raw_name": "展品Y", "price": 2000, "is_requested": False, "is_primary": False}
        ).json()["data"]["uid"]

        run_id = client.get("/api/runs/active").json()["id"]
        detail = client.get(f"/api/runs/{run_id}").json()
        by_name = {s["item_name"]: s for s in detail["sightings"]}
        # X 唯一候選 A1，OCR 後應該已經自動確定在 A1；Y 有兩個候選、資訊
        # 不足（n_l(1 剩餘) < n_s？其實 A1 已被 X 佔走，Y 剩 B1 單一候選，
        # 排除法應該也把 Y 確定在 B1）。
        assert by_name["展品X"]["location_id"] == loc_a["id"]

        # Y 想改指派到 A1——已被 X 佔用，應該 409，且不是靜默通過。
        conflict = client.put(f"/api/sightings/{y_uid}", json={"location_id": loc_a["id"]})
        assert conflict.status_code == 409
        assert "展品X" in conflict.json()["detail"] or "佔用" in conflict.json()["detail"]


def test_h3_atomic_swap_endpoint(tmp_path):
    """H3 (b)：對調兩筆推定/確定的位置改用單一原子端點——一次呼叫完成，
    不再需要前端連續打兩次 PUT（那樣中途失敗會留下壞狀態）。"""
    client = make_client(tmp_path)
    with client:
        loc_a = client.post("/api/locations", json={"name": "A1", "floor": "B1F", "x": 0.1, "y": 0.1}).json()
        loc_b = client.post("/api/locations", json={"name": "B1", "floor": "B1F", "x": 0.2, "y": 0.1}).json()
        client.post("/api/items", json={"name": "展品1", "location_ids": [loc_a["id"], loc_b["id"]], "bag_pct": 10.0, "type": "secondary"})
        client.post("/api/items", json={"name": "展品2", "location_ids": [loc_a["id"], loc_b["id"]], "bag_pct": 10.0, "type": "secondary"})
        client.post("/api/runs", json={"players": 1, "note": ""})
        uid1 = client.post(
            "/api/sightings/ocr", json={"raw_name": "展品1", "price": 1000, "is_requested": False, "is_primary": False}
        ).json()["data"]["uid"]
        uid2 = client.post(
            "/api/sightings/ocr", json={"raw_name": "展品2", "price": 2000, "is_requested": False, "is_primary": False}
        ).json()["data"]["uid"]

        run_id = client.get("/api/runs/active").json()["id"]
        before = {s["uid"]: s for s in client.get(f"/api/runs/{run_id}").json()["sightings"]}
        loc1_before, loc2_before = before[uid1]["location_id"], before[uid2]["location_id"]
        assert {loc1_before, loc2_before} == {loc_a["id"], loc_b["id"]}  # 推定分配

        resp = client.post(f"/api/sightings/{uid1}/swap-location", json={"partner_uid": uid2})
        assert resp.status_code == 200
        body = resp.json()
        assert body["a"]["location_id"] == loc2_before
        assert body["b"]["location_id"] == loc1_before
        # 對調後視為使用者明確意志：確定、來源 manual。
        assert body["a"]["location_presumed"] is False
        assert body["a"]["location_source"] == "manual"
        assert body["b"]["location_presumed"] is False
        assert body["b"]["location_source"] == "manual"


def test_h3_atomic_swap_rejects_non_candidate_pair(tmp_path):
    """對調的目標位置必須也是對方展品的候選點位之一，否則 409（不能對調出
    一個「位置」與「展品輪換池」互相矛盾的紀錄）。"""
    client = make_client(tmp_path)
    with client:
        loc_a = client.post("/api/locations", json={"name": "A1", "floor": "B1F", "x": 0.1, "y": 0.1}).json()
        loc_x = client.post("/api/locations", json={"name": "X1", "floor": "B1F", "x": 0.5, "y": 0.5}).json()
        client.post("/api/items", json={"name": "展品A", "location_ids": [loc_a["id"]], "bag_pct": 10.0, "type": "secondary"})
        client.post("/api/items", json={"name": "展品X", "location_ids": [loc_x["id"]], "bag_pct": 10.0, "type": "secondary"})
        client.post("/api/runs", json={"players": 1, "note": ""})
        uid_a = client.post(
            "/api/sightings/ocr", json={"raw_name": "展品A", "price": 1000, "is_requested": False, "is_primary": False}
        ).json()["data"]["uid"]
        uid_x = client.post(
            "/api/sightings/ocr", json={"raw_name": "展品X", "price": 1000, "is_requested": False, "is_primary": False}
        ).json()["data"]["uid"]

        resp = client.post(f"/api/sightings/{uid_a}/swap-location", json={"partner_uid": uid_x})
        assert resp.status_code == 409


# ---------------------------------------------------------------------------
# L6：點位/展品異動的 catalog WebSocket 廣播
# ---------------------------------------------------------------------------

def test_l6_location_create_broadcasts_catalog_event(tmp_path):
    client = make_client(tmp_path)
    with client:
        with client.websocket_connect("/ws") as ws:
            client.post("/api/locations", json={"name": "A1", "floor": "B1F", "x": 0.1, "y": 0.1})
            msg = ws.receive_json()
            assert msg["type"] == "catalog"


def test_l6_item_update_broadcasts_catalog_event(tmp_path):
    client = make_client(tmp_path)
    with client:
        loc_a = client.post("/api/locations", json={"name": "A1", "floor": "B1F", "x": 0.1, "y": 0.1}).json()
        item = client.post(
            "/api/items", json={"name": "展品一", "location_ids": [loc_a["id"]], "bag_pct": 10.0, "type": "secondary"}
        ).json()
        with client.websocket_connect("/ws") as ws:
            client.put(f"/api/items/{item['id']}", json={"bag_pct": 20.0})
            msg = ws.receive_json()
            assert msg["type"] == "catalog"


# ---------------------------------------------------------------------------
# L3：已停用的 items.location_id 不應該出現在 API 回傳的展品 dict 裡
# ---------------------------------------------------------------------------

def test_l3_deprecated_item_location_id_key_absent_from_api_response(tmp_path):
    client = make_client(tmp_path)
    with client:
        client.post("/api/locations", json={"name": "A1", "floor": "B1F", "x": 0.1, "y": 0.1})
        created = client.post(
            "/api/items", json={"name": "展品一", "location_ids": [1], "bag_pct": 10.0, "type": "secondary"}
        ).json()
        assert "location_id" not in created
        listed = client.get("/api/items").json()
        assert "location_id" not in listed[0]
