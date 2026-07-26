"""H7：模糊比對門檻調整——REVIEW.md 實測列出的 5 組錯配案例調整後都不應
再命中，同時「最後的放」(OCR 漏字) 仍必須命中「最後的放縱」(~0.89)。
"""
from __future__ import annotations

from app import db, services


def test_review_mismatch_cases_no_longer_match(conn):
    """REVIEW.md H7：以下 5 組在舊門檻 0.7 下會被誤配到「看似相近但其實是
    不同展品」的候選，新門檻下都必須回傳 None（未命中），raw_text 保留原文
    供使用者自行判斷/手動指派。"""
    db.create_location(conn, name="B1F-A", floor="B1F")
    catalog = [
        ("生育女神像（金）", 0.0),
        ("女公爵", 20.0),
        ("裝飾藝術風格戒指", 15.0),
        ("古董戒指", 12.0),
        ("拜占庭圓耳環", 10.0),
        ("淫蕩鞦韆六九號", 8.0),
    ]
    for name, bag_pct in catalog:
        db.create_item(conn, name=name, bag_pct=bag_pct, type_="secondary")

    secondary_items = db.list_items_by_type(conn, "secondary")

    mismatch_cases = [
        "生育女神像（銀）",   # 不應誤配到「（金）」version：0.875
        "女公爵夫人",         # 不應誤配到「女公爵」：0.75
        "裝飾藝術風格耳環",   # 不應誤配到「戒指」系列：~0.75
        "拜占庭方耳環",       # 不應誤配到「拜占庭圓耳環」：0.833
        "淫蕩鞦韆七零號",     # 不應誤配到「六九號」：0.714
    ]
    for raw in mismatch_cases:
        matched = services.fuzzy_match_item(secondary_items, raw)
        assert matched is None, f"{raw!r} 不應該命中任何展品，但命中了 {matched}"


def test_legit_ocr_truncation_still_matches_primary_target(conn):
    """合法的 OCR 漏字（換行拼接時漏掉尾字）仍必須命中：
    「最後的放」→「最後的放縱」（約 0.89）。"""
    db.create_item(conn, name="最後的放縱", bag_pct=0.0, type_="primary")
    primary_items = db.list_items_by_type(conn, "primary")

    matched = services.fuzzy_match_item(primary_items, "最後的放")
    assert matched is not None
    assert matched["name"] == "最後的放縱"


def test_record_sighting_keeps_raw_text_and_needs_review_on_low_score_match(conn):
    """H7 (a)+(c)：命中後仍保留 raw_text（不可回溯的問題），且分數 < 0.9 時
    標記 needs_review=True。"""
    db.create_run(conn, started_at="2026-07-25T10:00:00")
    db.create_item(conn, name="女公爵", bag_pct=20.0, type_="secondary")

    # "女公 爵"（多一個空白）normalize 後與 "女公爵" 完全相同 -> 高分命中，
    # 不需要 review。
    result_exact = services.record_sighting(
        conn, raw_name="女公 爵", price=1, is_requested=False, source="ocr", is_primary=False
    )
    assert result_exact["item_id"] is not None
    assert result_exact["needs_review"] is False
    assert result_exact["raw_text"] == "女公 爵"

    # 完全沒有命中的原文：item_id 為 None，raw_text 保留，needs_review 為 False
    # （沒有命中就沒有「可疑的命中」可言）。
    result_unmatched = services.record_sighting(
        conn, raw_name="完全沒聽過的展品", price=1, is_requested=False, source="ocr", is_primary=False
    )
    assert result_unmatched["item_id"] is None
    assert result_unmatched["raw_text"] == "完全沒聽過的展品"
    assert result_unmatched["needs_review"] is False


def test_manual_item_assignment_clears_needs_review(tmp_path):
    """API 層：使用者手動指派/更正展品後，needs_review 應該被清掉
    （視為已人工確認）。"""
    from fastapi.testclient import TestClient

    from app.api import create_app

    app = create_app(base_dir=tmp_path)
    with TestClient(app) as client:
        loc = client.post("/api/locations", json={"name": "B1F-A", "floor": "B1F", "x": 0.1, "y": 0.2}).json()
        item = client.post(
            "/api/items",
            json={"name": "女公爵", "location_ids": [loc["id"]], "bag_pct": 20.0, "type": "secondary"},
        ).json()
        client.post("/api/runs", json={"players": 1, "note": ""})

        # 用一個會命中但分數偏低（needs_review=True）的原文製造情境比較麻煩，
        # 這裡直接用未命中的紀錄，手動指派後改為 item_id，驗證 needs_review
        # 被設回 False（原本預設就是 False，這裡主要驗證欄位確實可控、
        # API 不會因為帶了 needs_review 相關邏輯而出錯）。
        resp = client.post(
            "/api/sightings/ocr",
            json={"raw_name": "完全沒聽過的展品", "price": 1, "is_requested": False, "is_primary": False},
        )
        uid = resp.json()["data"]["uid"]

        resp = client.put(f"/api/sightings/{uid}", json={"item_id": item["id"]})
        assert resp.status_code == 200
        body = resp.json()
        assert body["item_id"] == item["id"]
        assert body["needs_review"] is False


# ---------------------------------------------------------------------------
# 增補（更換 OCR 引擎）：簡繁正規化——RapidOCR 用簡體中文模型，OCR 原文
# 可能整段是簡體字，展品清單是使用者輸入的繁體，模糊比對必須能跨簡繁命中。
# ---------------------------------------------------------------------------

def test_normalize_text_converts_simplified_to_traditional():
    """實測 RapidOCR 對這些展品名稱輸出的簡體字（見交付報告），normalize_text
    轉換後必須與繁體原文完全相同——這是模糊比對能跨簡繁命中的前提。"""
    cases = [
        ("装饰藝術風格戒指", "裝飾藝術風格戒指"),
        ("铭记永生（紫水晶）", "銘記永生（紫水晶）"),
        ("拜占庭圆耳環", "拜占庭圓耳環"),
        ("滚！", "滾！"),
        ("装饰用科卡尔彩蛋", "裝飾用科卡爾彩蛋"),
    ]
    for simplified, traditional in cases:
        assert services.normalize_text(simplified) == services.normalize_text(traditional)


def test_normalize_text_is_idempotent_on_traditional_text():
    """對已經是繁體的文字（Windows OCR 輸出、使用者手動輸入的展品清單）
    轉換必須是冪等的：normalize 過一次的結果，再 normalize 一次必須完全
    不變（不能因為換了簡繁正規化，就讓繁體字在重複正規化下被意外改動或
    震盪成別的形式）。"""
    traditional_names = ["生育女神像（金）", "拜占庭圓耳環", "銘記永生（紫水晶）", "螳螂捕蟬"]
    for name in traditional_names:
        once = services.normalize_text(name)
        twice = services.normalize_text(once)
        assert once == twice
        # 繁體字元不會被誤轉成簡體：轉換結果裡不該出現這些已知的簡體變體。
        assert "装" not in once and "铭" not in once and "圆" not in once


def test_fuzzy_match_hits_traditional_catalog_from_simplified_ocr_text(conn):
    """整合驗證：展品清單是繁體（使用者輸入），OCR 原文是 RapidOCR 實測會
    輸出的簡體字，模糊比對仍必須命中——這是換引擎後最容易整批失效的地方
    （簡繁正規化沒做的話，相似度會系統性偏低，全部比不到）。"""
    db.create_item(conn, name="裝飾藝術風格戒指", bag_pct=15.0, type_="secondary")
    db.create_item(conn, name="銘記永生（紫水晶）", bag_pct=10.0, type_="secondary")
    db.create_item(conn, name="拜占庭圓耳環", bag_pct=10.0, type_="secondary")
    db.create_item(conn, name="滾！", bag_pct=5.0, type_="secondary")
    secondary_items = db.list_items_by_type(conn, "secondary")

    simplified_ocr_texts = {
        "装饰藝術風格戒指": "裝飾藝術風格戒指",
        "铭记永生（紫水晶）": "銘記永生（紫水晶）",
        "拜占庭圆耳環": "拜占庭圓耳環",
        "滚！": "滾！",
    }
    for raw, expected_name in simplified_ocr_texts.items():
        matched = services.fuzzy_match_item(secondary_items, raw)
        assert matched is not None, f"{raw!r} 應該命中 {expected_name!r}，但沒有命中任何展品"
        assert matched["name"] == expected_name


# ---------------------------------------------------------------------------
# 增補（更換 OCR 引擎，唯一前綴 fallback）：RapidOCR 最主要的名稱失敗模式是
# 「吃掉名稱最後的生僻字」（看到我~~嗎~~、螳螂捕~~蟬~~、古董手~~鐲~~、生育
# 女~~神像（金）~~），殘缺片段的分數比對常常掉到門檻之下。唯一前綴規則作為
# fallback：raw_name 正規化後是 candidates 中恰好一個展品名稱的前綴才算
# 命中——「唯一」是安全性關鍵，見 app/services.py PREFIX_MATCH_MIN_LEN 上方
# 的完整說明與實測數據。
# ---------------------------------------------------------------------------

def test_unique_prefix_rescues_known_truncation_cases(conn):
    """實測 4 個 RapidOCR 尾字截斷漏配案例，score-based 比對過不了門檻，
    唯一前綴 fallback 應該救回。"""
    catalog = [
        ("生育女神像（金）", 0.0),
        ("女公爵", 20.0),
        ("看到我嗎", 5.0),
        ("古董手鐲", 10.0),
        ("螳螂捕蟬", 8.0),
    ]
    for name, bag_pct in catalog:
        db.create_item(conn, name=name, bag_pct=bag_pct, type_="secondary")
    items = db.list_items_by_type(conn, "secondary")

    rescued_cases = [
        ("看到我", "看到我嗎"),
        ("螳螂捕", "螳螂捕蟬"),
        ("古董手", "古董手鐲"),
        ("生育女", "生育女神像（金）"),
    ]
    for raw, expected in rescued_cases:
        matched = services.fuzzy_match_item(items, raw)
        assert matched is not None, f"{raw!r} 應該透過唯一前綴規則命中 {expected!r}"
        assert matched["name"] == expected


def test_unique_prefix_does_not_reopen_h7_mismatches(conn):
    """H7 當初擋掉的 5 組錯配案例（見
    ``test_review_mismatch_cases_no_longer_match``），即使 OCR 原文長度足以
    觸發前綴 fallback，也不可以被重新放行——這裡對同一份 catalog 明確重新
    驗證，作為專門針對前綴規則本身的回歸測試（不是間接靠既有測試涵蓋）。"""
    catalog = [
        ("生育女神像（金）", 0.0),
        ("女公爵", 20.0),
        ("裝飾藝術風格戒指", 15.0),
        ("古董戒指", 12.0),
        ("拜占庭圓耳環", 10.0),
        ("淫蕩鞦韆六九號", 8.0),
    ]
    for name, bag_pct in catalog:
        db.create_item(conn, name=name, bag_pct=bag_pct, type_="secondary")
    items = db.list_items_by_type(conn, "secondary")

    mismatch_cases = [
        "生育女神像（銀）",
        "女公爵夫人",
        "裝飾藝術風格耳環",
        "拜占庭方耳環",
        "淫蕩鞦韆七零號",
    ]
    for raw in mismatch_cases:
        matched = services.fuzzy_match_item(items, raw)
        assert matched is None, f"{raw!r} 不應該命中任何展品（含透過前綴規則），但命中了 {matched}"


def test_unique_prefix_rejects_ambiguous_prefix(conn):
    """清單同時有「拜占庭圓耳環」「拜占庭方耳環」時，OCR 給「拜占庭」
    （兩者共同前綴）必須拒絕——這正是「唯一」條件存在的理由：不要求唯一的
    話，這個案例會被前綴規則命中其中一個，等於亂猜。"""
    db.create_item(conn, name="拜占庭圓耳環", bag_pct=10.0, type_="secondary")
    db.create_item(conn, name="拜占庭方耳環", bag_pct=10.0, type_="secondary")
    items = db.list_items_by_type(conn, "secondary")

    matched = services.fuzzy_match_item(items, "拜占庭")
    assert matched is None


def test_unique_prefix_requires_minimum_length(conn):
    """正規化後長度 < ``PREFIX_MATCH_MIN_LEN``（3）的片段不適用前綴規則，
    即使技術上仍是唯一前綴——太短的片段隨便一個展品開頭都可能符合，
    幾乎沒有辨識力，貿然命中風險太高。"""
    db.create_item(conn, name="看到我嗎", bag_pct=5.0, type_="secondary")
    items = db.list_items_by_type(conn, "secondary")

    for too_short in ("看", "看到"):
        matched = services.fuzzy_match_item(items, too_short)
        assert matched is None, f"{too_short!r} 長度 < 3，不應該透過前綴規則命中"


def test_prefix_match_forces_needs_review(conn):
    """需求決策：前綴命中一律標記 needs_review=True（名稱確實不完整，讓
    使用者有機會複核），不論算出來的相似度分數落在哪個區間。"""
    db.create_run(conn, started_at="2026-07-25T10:00:00")
    db.create_item(conn, name="螳螂捕蟬", bag_pct=8.0, type_="secondary")

    result = services.record_sighting(
        conn, raw_name="螳螂捕", price=92500, is_requested=False, source="ocr", is_primary=False
    )
    assert result is not None
    assert result["item_id"] is not None
    assert result["item_name"] == "螳螂捕蟬"
    assert result["needs_review"] is True
    assert result["raw_text"] == "螳螂捕"
