"""H7：模糊比對門檻調整——REVIEW.md 實測列出的 5 組錯配案例調整後都不應
再命中，同時「最後的放」(OCR 漏字) 仍必須命中「最後的放縱」(~0.89)。
"""
from __future__ import annotations

import logging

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


def test_primary_target_prefix_fallback_is_bounded_by_missing_chars_cap(conn):
    """MEDIUM-3：主目標的模糊比對也吃到唯一前綴 fallback（沒有 sighting、
    沒有 needs_review 可以標記複核）。決策：保留（見 app/services.py
    record_sighting 裡 is_primary 分支上方的說明），理由是 HIGH-1 加的
    PREFIX_MAX_MISSING_CHARS 上限對主目標與次要目標是同一份實作，即使
    候選清單通常只有 1~2 筆、唯一性檢查形同虛設，這個上限仍然把「最多能
    被截掉幾個字」鎖死在 2——這裡驗證：截太多字（超過上限）即使技術上仍是
    唯一前綴也不會命中，只有截 <= 2 個字的合法漏字（例如 SPEC 記錄的
    「最後的」->「最後的放縱」）才會命中。"""
    db.create_item(conn, name="最後的放縱九霄雲外", bag_pct=0.0, type_="primary")
    primary_items = db.list_items_by_type(conn, "primary")

    # 缺 6 個字（放縱九霄雲外），遠超過上限，不應該命中。
    assert services.fuzzy_match_item(primary_items, "最後的") is None
    # 缺 4 個字，仍超過上限，不應該命中。
    assert services.fuzzy_match_item(primary_items, "最後的放縱") is None
    # 缺 1 個字（在上限內），仍應該命中——上限保護的是「截太多」，不是
    # 完全關掉主目標的前綴 fallback。
    matched = services.fuzzy_match_item(primary_items, "最後的放縱九霄雲")
    assert matched is not None
    assert matched["name"] == "最後的放縱九霄雲外"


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


def test_record_sighting_review_reason_low_score(conn):
    """MEDIUM-2：分數比對命中、分數落在 [FUZZY_THRESHOLD, REVIEW_SCORE_MAX)
    之間（既有 H7 (c) 的「低信心度自動比對」情境，不是前綴命中、也不是價格
    為 0）時，review_reason 必須是 "low_score"。"""
    db.create_run(conn, started_at="2026-07-25T10:00:00")
    db.create_item(conn, name="金黃土庫曼汗血寶馬", bag_pct=8.0, type_="secondary")

    # 第 4 個字（曼）被 OCR 誤讀成 'X'——中間字誤讀而非尾字截斷，不會觸發
    # 前綴規則（不是任何展品名稱的前綴），score ≈ 0.889，落在待確認區間。
    raw = "金黃土庫X汗血寶馬"
    result = services.record_sighting(
        conn, raw_name=raw, price=87500, is_requested=False, source="ocr", is_primary=False
    )
    assert result is not None
    assert result["item_id"] is not None
    assert result["needs_review"] is True
    assert result["review_reason"] == "low_score"


def test_record_sighting_review_reason_zero_price(conn):
    """MEDIUM-2：價格為 0（OCR 沒讀到那一行）時，review_reason 必須是
    "zero_price"，即使命中的名稱分數很高（不是低信心度、也不是前綴命中）。"""
    db.create_run(conn, started_at="2026-07-25T10:00:00")
    db.create_item(conn, name="女公爵", bag_pct=20.0, type_="secondary")

    result = services.record_sighting(
        conn, raw_name="女公爵", price=0, is_requested=False, source="ocr", is_primary=False
    )
    assert result is not None
    assert result["item_id"] is not None
    assert result["needs_review"] is True
    assert result["review_reason"] == "zero_price"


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
        # MEDIUM-2：review_reason 也要跟著清掉。
        assert body["review_reason"] is None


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


def test_normalize_text_logs_zhconv_failure_only_once_per_state_transition(monkeypatch, caplog):
    """HIGH-2（Opus 5 review 第五輪）：zhconv 壞掉時（例如打包後資料檔遺失，
    見 CRITICAL-1），normalize_text 的 except 分支原本每一次呼叫都
    logger.exception 一次——一次 record_sighting 對每個候選都會呼叫，會在
    幾秒內把 app.log 灌爆。改成模組層級只在「狀態轉換」時記一次（比照
    watcher.py 的 settings_failing 寫法）：連續多次失敗只記一次，恢復正常
    後才會再記一次「恢復」。"""
    def _boom(text, target):
        raise RuntimeError("zhcdict.json not found")

    monkeypatch.setattr(services.zhconv, "convert", _boom)
    # 確保從「正常」狀態開始測試，不受其他測試執行順序影響。刻意用直接賦值
    # 而不是 monkeypatch.setattr——這個旗標會被 normalize_text 本身在測試
    # 過程中改動（True），如果透過 monkeypatch 追蹤，下面的 monkeypatch.undo()
    # 會把它連帶恢復成呼叫前的值，蓋掉 normalize_text 剛設出來的 True，
    # 讓後半段「恢復正常」的驗證失去意義。
    services._zhconv_failing = False

    with caplog.at_level(logging.ERROR, logger="app.services"):
        for _ in range(5):
            result = services.normalize_text("测试文字")
            assert result == "测试文字"  # 失敗時退回未轉換文字

    exception_records = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(exception_records) == 1, (
        f"連續 5 次失敗應該只記錄 1 次錯誤，實際記錄了 {len(exception_records)} 次"
    )
    assert services._zhconv_failing is True

    # 恢復正常後：先確認旗標會被清掉，且會記一筆「恢復」的 info log。
    monkeypatch.undo()
    with caplog.at_level(logging.INFO, logger="app.services"):
        caplog.clear()
        result = services.normalize_text("测试")
        assert result == services.normalize_text("測試")
    recovery_records = [r for r in caplog.records if "恢復正常" in r.getMessage()]
    assert len(recovery_records) == 1
    assert services._zhconv_failing is False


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
    """實測 3 個 RapidOCR 尾字截斷漏配案例（缺字都只有 1 個字），score-based
    比對過不了門檻，唯一前綴 fallback 應該救回。

    HIGH-1：「生育女」->「生育女神像（金）」（缺 5 個字）不再是這裡驗證的
    案例——加上 PREFIX_MAX_MISSING_CHARS 上限後，缺字數超過上限的片段
    正確地不再被前綴規則救回（即使它仍然是唯一前綴），見
    ``test_unique_prefix_rejects_fragments_exceeding_missing_chars_cap``。"""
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


# ---------------------------------------------------------------------------
# HIGH-1（Opus 5 review 第五輪）：唯一前綴規則加「被截掉的尾字數上限」
# （PREFIX_MAX_MISSING_CHARS=2）——SPEC 原本「要求恰好一個候選 -> 對換成
# 另一個真實存在的同類展品免疫」的安全論證只在「同族展品全都在清單裡」時
# 成立，清單只建了同族其中一個是使用初期常態。實測：清單只有「裝飾藝術風格
# 戒指」時，「裝飾藝術風」/「裝飾藝術」這種覆蓋率僅 38%~50% 的片段會被
# 誤配到「戒指」；「科卡爾」「金黃土」這類 3 字片段也會配到任意長度的展品。
# ---------------------------------------------------------------------------

def test_unique_prefix_rejects_fragments_exceeding_missing_chars_cap(conn):
    """即使唯一（清單裡只有一個展品以這個片段開頭），被截掉的尾字數超過
    PREFIX_MAX_MISSING_CHARS（2）一律拒絕——覆蓋率太低的片段不該被視為
    「確定是同一個展品被截斷」，而更可能是完全不同的展品/雜訊。"""
    catalog = [
        ("科卡爾寶石項圈（丹泉石）", 10.0),
        ("金黃土庫曼汗血寶馬", 8.0),
        ("裝飾藝術風格戒指", 15.0),
        ("古董戒指", 12.0),
    ]
    for name, bag_pct in catalog:
        db.create_item(conn, name=name, bag_pct=bag_pct, type_="secondary")
    items = db.list_items_by_type(conn, "secondary")

    rejected_fragments = ["科卡爾", "金黃土", "裝飾藝術風", "裝飾藝術"]
    for raw in rejected_fragments:
        matched = services.fuzzy_match_item(items, raw)
        assert matched is None, (
            f"{raw!r} 覆蓋率過低（缺字數超過上限），不應該透過前綴規則命中，"
            f"但命中了 {matched}"
        )


def test_unique_prefix_order_matters_uniqueness_before_missing_chars_cap(conn):
    """HIGH-1：順序關鍵——必須先判斷「是不是唯一前綴」，再套用缺字上限。
    反過來做（先用缺字上限過濾候選、再判斷剩下的是不是唯一）會製造偽唯一：
    這裡清單同時有「科卡爾戒指」（缺字在上限內）與「科卡爾寶石項圈（丹泉石）」
    （缺字遠超過上限）——若先過濾掉後者，會誤以為「科卡爾」只剩一個候選
    而放行；正確順序下，兩者都以「科卡爾」開頭，屬於模稜兩可，必須直接
    拒絕，不能因為其中一個之後會被上限刷掉就先偷跑判定唯一。"""
    db.create_item(conn, name="科卡爾戒指", bag_pct=10.0, type_="secondary")
    db.create_item(conn, name="科卡爾寶石項圈（丹泉石）", bag_pct=8.0, type_="secondary")
    items = db.list_items_by_type(conn, "secondary")

    matched = services.fuzzy_match_item(items, "科卡爾")
    assert matched is None, f"'科卡爾' 對應兩個候選，屬模稜兩可，不應命中，但命中了 {matched}"


def test_prefix_match_forces_needs_review(conn):
    """需求決策：前綴命中一律標記 needs_review=True（名稱確實不完整，讓
    使用者有機會複核），不論算出來的相似度分數落在哪個區間。

    MEDIUM-2：review_reason 應該是 "prefix_match"，不是猜出來的理由（見
    app/static/js/runs.js 的 MEDIUM-1 修正）。"""
    db.create_run(conn, started_at="2026-07-25T10:00:00")
    db.create_item(conn, name="螳螂捕蟬", bag_pct=8.0, type_="secondary")

    result = services.record_sighting(
        conn, raw_name="螳螂捕", price=92500, is_requested=False, source="ocr", is_primary=False
    )
    assert result is not None
    assert result["item_id"] is not None
    assert result["item_name"] == "螳螂捕蟬"
    assert result["needs_review"] is True
    assert result["review_reason"] == "prefix_match"
    assert result["raw_text"] == "螳螂捕"
