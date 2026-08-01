"""核心業務邏輯：record_sighting() 及其輔助的模糊比對、資料組裝、
統計、匯出/匯入。OCR 管線與手動輸入（API）都呼叫這裡的 ``record_sighting``，
確保兩種來源的行為完全一致。
"""
from __future__ import annotations

import difflib
import logging
import sqlite3
import threading
import uuid
from datetime import datetime
from typing import Any, Optional

import zhconv

from app import db

logger = logging.getLogger(__name__)

# 基準門檻（H7）：舊值 0.7 太寬鬆，實測會把「裝飾藝術風格戒指」誤配到
# 「古董戒指」(0.75)、「拜占庭圓耳環」誤配「拜占庭方耳環」(0.833)、
# 「生育女神像（金）」「（銀）」互配 (0.875) 等明顯是不同展品的情況。
# 0.88 是實測後「擋掉全部已知錯配案例、同時仍放行合法 OCR 漏字案例
# （例如「最後的放」漏尾字比對到「最後的放縱」≈0.89）」的臨界值。
FUZZY_THRESHOLD = 0.88

# 展品名稱本身很短（正規化後 <= 這個長度）時，字元組合空間小，隨機也容易
# 湊出偏高的相似度，門檻再拉高一點以策安全。
SHORT_NAME_LEN = 4
SHORT_NAME_THRESHOLD = 0.92

# 第一名與第二名分數差距小於這個值時，視為「太模糊、有另一個幾乎一樣像的
# 候選」，不放行自動比對，交給使用者手動指派。
MATCH_MARGIN_MIN = 0.1

# 命中分數低於這個值（但仍 >= 門檻）時，標記 needs_review（H7 (c)），
# 提示使用者這筆自動比對「待確認」。
REVIEW_SCORE_MAX = 0.9


# 增補（MEDIUM-2，Opus 5 review 第五輪）：needs_review 一個布林旗標原本承載
# 四種完全不同的語意（低分命中／價格為 0／前綴命中／手動指派的位置被清除），
# API 沒把「是哪一種」傳出來，前端只能用 if-else 猜（見 MEDIUM-1 實測到的
# 捏造理由「手動指派的位置已不在候選池內，已清除」出現在從未手動指派過的
# 紀錄上）。改成後端算好 review_reason 存 DB 並隨 sighting 回傳，前端只負責
# 顯示對應文案，不再自己猜。四種理由裡如果同時成立多種，取「對使用者最有
# 診斷價值」的一種顯示（見 record_sighting 的判斷順序）。
REVIEW_REASON_LOW_SCORE = "low_score"
REVIEW_REASON_ZERO_PRICE = "zero_price"
REVIEW_REASON_PREFIX_MATCH = "prefix_match"
REVIEW_REASON_LOCATION_CLEARED = "location_cleared"


# 增補（更換 OCR 引擎，RapidOCR 尾字截斷 fallback）：實測 RapidOCR 最主要的
# 名稱失敗模式是「吃掉展品名稱最後的生僻字」——看到我~~嗎~~、螳螂捕~~蟬~~、
# 古董手~~鐲~~、生育女~~神像（金）~~。這些殘缺片段的 SequenceMatcher 相似度
# 常常掉到 0.88/0.92 門檻之下（截斷比例越高、殘留字數越短，分數掉得越快），
# 分數比對會直接判未命中，即使人眼一看就知道「這就是同一個展品被截斷」。
#
# 唯一前綴規則：OCR 正規化後的名稱（長度 >= PREFIX_MATCH_MIN_LEN）是
# candidates 中**恰好一個**展品名稱的前綴，視為命中。「唯一」是安全性關鍵、
# 絕對不可省略——H7 擋下的錯配案例本質上就是「兩個不同展品前幾個字相同、
# 尾字不同」（拜占庭圓耳環／拜占庭方耳環、生育女神像（金）／（銀）……），
# 如果只看「是不是某個展品的前綴」而不要求唯一，這些錯配會被前綴規則重新
# 放行，等於推翻 H7 已經驗證過的門檻設計。要求恰好一個候選符合，前綴規則
# 才只能救「殘缺到已經不成語意、但仍能唯一指向來源展品」的截斷，天生就對
# 「換成另一個真實存在的同類展品」免疫（那種情況一定有 >= 2 個候選共享
# 前綴，或者候選本身長度不足以構成前綴關係）。
#
# ⚠ 這條規則目前是**閒置的次要防線**，不是承載命中的關鍵機制。
#
# 當初導入時（rec 模型還是 ch_PP-OCRv4）救回 4/7 已知截斷漏配——因為 v4 的
# 內嵌字典只有 6623 字，缺「嗎蟬鐲」等繁體字，模型吐不出那個字就整段截斷。
# 換成 PP-OCRv6（字典 18708 字，繁體齊全）之後，那些案例全部直接以
# score=1.000 命中，**這條規則在 30 筆端到端樣本裡觸發 0 次**
# （見 SPEC 檔尾增補章節與 scripts/test_ocr_images.py 印出的觸發次數）。
#
# 保留而不刪除的理由：它是純 fallback（分數比對失敗才試）、有唯一性 +
# 缺字上限雙重限制、強制標 needs_review，風險極低；而未來若再換模型、或
# 遇到別種截斷情境，它仍是有用的防線。但**維護者要知道它現在沒有在生效**，
# 不要誤以為改動它會影響目前的命中率——現行覆蓋只剩
# tests/test_fuzzy_match.py 的合成案例。
#
# 導入時的驗證仍然成立：H7 當初擋掉的 5 個錯配案例**一個都沒有**被這個規則
# 重新放行，前綴模稜兩可（清單同時有「拜占庭圓耳環」「拜占庭方耳環」，
# OCR 給「拜占庭」）也正確拒絕。
#
# 為什麼分數比對優先、前綴是失敗才試的 fallback（見 fuzzy_match_item_detailed）：
# 分數比對（門檻 + margin）是既有、涵蓋面更廣、經過完整測試驗證的機制——
# 對「殘留字數夠多」的合法截斷（例如「最後的放」截到「最後的放縱」≈0.89）
# 分數比對本身就放得過，不需要前綴規則介入；前綴規則只在「殘缺到分數比對
# 也放棄」時補位，兩者不重疊處理同一批案例，職責分工清楚，也維持既有測試
# （test_fuzzy_match.py）行為完全不變。
PREFIX_MATCH_MIN_LEN = 3

# HIGH-1（Opus 5 review 第五輪）：唯一前綴規則原本沒有「被截掉的尾字數」
# 上限，SPEC 原本的安全論證「要求恰好一個候選 -> 對換成另一個真實存在的
# 同類展品免疫」只在**同族展品全都已經在使用者清單裡**時成立——而清單是
# 手動維護的，「只建了同族其中一個」是使用初期的常態。實測：清單只有
# 「裝飾藝術風格戒指」、畫面其實是「裝飾藝術風格耳環」時，'裝飾藝術風'／
# '裝飾藝術'／'裝飾藝' 這些覆蓋率低到 38% 的片段全部會錯配到「戒指」；
# 3 字片段（'科卡爾'、'金黃土'）也會配到任意長度的展品（覆蓋率 25%~33%）。
# 錯配不只是「多一筆待確認」——needs_review 只是提示，不會排除在
# stats_items 的統計外，錯配的 item_id 會把價格算進**錯誤展品**的
# min/avg/max/CP 值。
#
# 修法：在唯一性判定「之後」，多加一個「候選名稱長度 - 片段長度」
# （＝被截掉的尾字數）不可超過這個上限的檢查。順序關鍵——必須先判斷唯一性、
# 再套用這個上限，不能反過來：如果先用「missing <= 上限」過濾掉不符合的
# 候選、再判斷剩下的是不是唯一，會製造偽唯一（例如清單同時有「科卡爾戒指」
# 「科卡爾寶石項圈（丹泉石）」「施法的科卡爾彩蛋」時，先過濾掉缺字太多的
# candidate 可能只剩一個，反而錯誤地判定「科卡爾」這個沒有辨識力的片段
# 唯一命中）。上限訂為 2 的依據（導入當時的實測，現已不再觸發，見上方說明）：
# 當時能救回的 3 個真實截斷案例（看到我嗎、螳螂捕蟬、古董手鐲）缺字都只有
# 1 個字，上限 2 完全保留；同時「科卡爾」「金黃土」「裝飾藝術風」「裝飾藝術」
# 這類低覆蓋率片段（缺字都遠超過 2）全部正確被拒絕。這些案例現在由
# tests/test_fuzzy_match.py 的合成清單守住。
PREFIX_MAX_MISSING_CHARS = 2


# ---------------------------------------------------------------------------
# 文字正規化 / 模糊比對
# ---------------------------------------------------------------------------

def normalize_text(s: str) -> str:
    """去除所有空白（含全形空白）、全形字元轉半形、簡體轉繁體，供模糊比對使用。

    增補（換 OCR 引擎為 RapidOCR）：RapidOCR 用的中文辨識模型是簡體
    （PaddleOCR ch_PP-OCRv4），實測即使畫面上顯示的明明是繁體字，OCR 仍會
    輸出大量簡體字：裝飾->装饰、銘->铭、圓->圆、滾->滚、藍->蓝、項->项、
    鳳->凤、鐲->镯、標->标、實->实……使用者的展品清單是手動輸入的繁體，
    如果不做簡繁正規化，``_similarity`` 比對出來的相似度會系統性偏低，
    模糊比對幾乎全滅（不是誤配，是「完全比不到」）。

    這裡在既有的全形/半形轉換之後，多做一步「統一轉繁體」（zhconv 的
    ``zh-hant``）：不論輸入本來是簡體（RapidOCR）還是繁體（Windows OCR、
    使用者手動輸入、展品清單本身），正規化後都會落在同一個繁體形式上，
    兩邊才比得起來。

    選 ``zhconv`` 而不是 ``OpenCC``：``zhconv`` 是純 Python + 一份內建
    簡繁對照表（無編譯依賴，安裝後 <1MB），對 PyInstaller 打包友善；
    ``OpenCC`` 的 Python binding 需要編譯好的原生擴充套件，體積大上不少、
    也多一個「在使用者機器上能不能正常載入」的風險，對這個專案「小巧單檔
    exe」的目標來說不划算。對已經是繁體的文字轉換是冪等的（見
    ``scripts/test_ocr_images.py`` 的驗證），不會意外破壞 Windows OCR 既有
    輸出或使用者手動輸入的繁體名稱。

    轉換失敗（理論上不會發生，zhconv 對任意字串都應該安全——但打包成 exe
    後如果 zhconv 的資料檔沒被正確收進去，見 build.spec 的 CRITICAL-1 說明，
    就會在這裡整批失敗）時退回未轉換的文字，不讓正規化本身變成比對失敗、
    甚至請求出錯的來源。

    HIGH-2（Opus 5 review 第五輪）：這個 except 分支曾經每一次呼叫都
    ``logger.exception``——一次 record_sighting 對每個候選都會呼叫一次
    normalize_text，zhconv 一旦壞掉，app.log 會在幾秒內被同一份 traceback
    灌爆，蓋掉其他真正有用的訊息，且完全沒有任何「使用者可見」的訊號告訴
    使用者「簡繁換算掛了」——只會看到「OCR 明明讀對了卻都不比對」，無從
    診斷。改成模組層級只在「狀態轉換」時記一次（比照 ``watcher.py`` 的
    ``settings_failing`` 寫法：第一次失敗記一次、之後每次呼叫都不再重複記，
    直到恢復正常才記一次「恢復」），吵鬧地壞掉一次，而不是每次都吵或完全
    不吵。啟動時的 smoke test（見 ``main.py`` 的 ``check_zhconv``）是這個
    問題真正的「使用者可見訊號」來源。
    """
    if not s:
        return ""
    converted_chars = []
    for ch in s:
        code = ord(ch)
        if code == 0x3000:  # 全形空白 -> 半形空白
            code = 0x20
        elif 0xFF01 <= code <= 0xFF5E:  # 全形 ASCII -> 半形
            code -= 0xFEE0
        converted_chars.append(chr(code))
    converted = "".join(converted_chars)
    stripped = "".join(converted.split())
    global _zhconv_failing
    try:
        result = zhconv.convert(stripped, "zh-hant")
    except Exception:  # noqa: BLE001 - 正規化本身絕不能變成比對失敗的源頭
        with _ZHCONV_STATE_LOCK:
            if not _zhconv_failing:
                logger.exception(
                    "zhconv 簡繁轉換失敗（輸入：%r），退回未轉換文字——"
                    "之後同類錯誤不會逐次重複記錄，見 HIGH-2 說明",
                    stripped,
                )
                _zhconv_failing = True
        return stripped
    if _zhconv_failing:
        with _ZHCONV_STATE_LOCK:
            if _zhconv_failing:
                logger.info("zhconv 簡繁轉換恢復正常")
                _zhconv_failing = False
    return result


# HIGH-2：normalize_text 的「同類錯誤只在狀態轉換時記一次」旗標（模組層級，
# 跨執行緒共用——OCR watcher 執行緒與 uvicorn 的 request threadpool 都會呼叫
# normalize_text，鎖只保護旗標本身的讀寫，不序列化 normalize_text 本身）。
_zhconv_failing = False
_ZHCONV_STATE_LOCK = threading.Lock()


def _similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


def _required_threshold(candidate_name: str) -> float:
    length = len(normalize_text(candidate_name))
    return SHORT_NAME_THRESHOLD if length <= SHORT_NAME_LEN else FUZZY_THRESHOLD


def _scored_candidates(
    candidates: list[dict[str, Any]], raw_name: str
) -> list[tuple[float, dict[str, Any]]]:
    target = normalize_text(raw_name)
    if not target:
        return []
    scored = [(_similarity(target, normalize_text(c["name"])), c) for c in candidates]
    scored.sort(key=lambda t: t[0], reverse=True)
    return scored


def _unique_prefix_match(
    candidates: list[dict[str, Any]], raw_name: str
) -> Optional[dict[str, Any]]:
    """唯一前綴 fallback（見 ``PREFIX_MATCH_MIN_LEN`` / ``PREFIX_MAX_MISSING_CHARS``
    上方大段說明）：``raw_name`` 正規化後是 ``candidates`` 裡**恰好一個**
    展品名稱的前綴、且被截掉的尾字數不超過 ``PREFIX_MAX_MISSING_CHARS`` 才算
    命中。長度門檻擋掉「兩個字以下」這種隨便一個展品開頭都可能符合、幾乎
    沒有辨識力的極短片段；「唯一」是安全性關鍵，任何時候都不可省略——
    兩個以上候選同時符合前綴就是模稜兩可，回傳 None，交給分數比對的結果
    （通常也是 None）或使用者手動指派。

    HIGH-1：順序關鍵——**先**判斷唯一性，**再**套用缺字上限，不可反過來
    （見 ``PREFIX_MAX_MISSING_CHARS`` 上方說明的「偽唯一」陷阱）。"""
    target = normalize_text(raw_name)
    if len(target) < PREFIX_MATCH_MIN_LEN:
        return None
    hits = [c for c in candidates if normalize_text(c["name"]).startswith(target)]
    if len(hits) != 1:
        return None
    hit = hits[0]
    missing = len(normalize_text(hit["name"])) - len(target)
    if missing > PREFIX_MAX_MISSING_CHARS:
        return None
    return hit


def fuzzy_match_item(
    candidates: list[dict[str, Any]], raw_name: str, threshold: Optional[float] = None
) -> Optional[dict[str, Any]]:
    """在 candidates（items list）中找出與 raw_name 正規化後相似度最高者。

    低於門檻、或與第二名分數差距太小（太模糊）一律視為未命中，回傳 None。
    ``threshold``：明確指定時覆蓋長度感知的預設門檻（主要給測試使用）。
    """
    item, _score, _via_prefix = fuzzy_match_item_detailed(candidates, raw_name, threshold=threshold)
    return item


def fuzzy_match_item_detailed(
    candidates: list[dict[str, Any]], raw_name: str, threshold: Optional[float] = None
) -> tuple[Optional[dict[str, Any]], float, bool]:
    """同 ``fuzzy_match_item``，但同時回傳最高分數（不論是否命中）與
    「這次命中是不是透過唯一前綴規則」，供 ``record_sighting`` 判斷
    needs_review 用。

    順序：分數比對（既有門檻 + margin 機制）優先；只有分數比對判定未命中
    時才嘗試唯一前綴 fallback（理由見 ``PREFIX_MATCH_MIN_LEN`` 上方的大段
    說明）。回傳的第三個值 ``via_prefix``：分數比對命中一律是 False；
    前綴規則命中一律是 True——名稱本身確實不完整（截斷），呼叫端據此強制
    標記 needs_review，不看分數（見 record_sighting）。"""
    scored = _scored_candidates(candidates, raw_name)
    if not scored:
        return None, 0.0, False
    best_score, best_item = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else 0.0
    required = threshold if threshold is not None else _required_threshold(best_item["name"])
    score_matched = best_score >= required and not (
        second_score > 0 and (best_score - second_score) < MATCH_MARGIN_MIN
    )
    if score_matched:
        return best_item, best_score, False

    prefix_item = _unique_prefix_match(candidates, raw_name)
    if prefix_item is not None:
        prefix_score = _similarity(normalize_text(raw_name), normalize_text(prefix_item["name"]))
        return prefix_item, prefix_score, True

    return None, best_score, False


# ---------------------------------------------------------------------------
# sighting 組裝（給 API / WS 用的完整 view）
# ---------------------------------------------------------------------------

def sighting_location_eligibility(
    conn: sqlite3.Connection,
    sighting: dict[str, Any],
    item: dict[str, Any],
) -> dict[str, Any]:
    """Resolve the two pickup rules from a sighting's *location*.

    v10 deliberately does not copy either rule into a sighting.  Correcting a
    door/display-case rule must immediately affect both active and historical
    plans.  The resolution order is deliberately narrow and auditable:

    1. a known ``sighting.location_id`` reads that location directly;
    2. an unassigned sighting with candidate locations may use a flag only when
       every candidate agrees; any mixed flag is ``None``/unresolved;
    3. a no-candidate legacy item falls back to its retained v9 item columns.

    Mixed candidate rules are never guessed.  The plan layer excludes that
    sighting until a user assigns a location and emits a machine-readable
    ``location_eligibility_unresolved`` warning.
    """
    candidate_location_ids = db.get_item_location_ids(conn, item["id"])
    location_id = sighting.get("location_id")
    if location_id is not None:
        location = db.get_location(conn, location_id)
        if location is not None:
            return {
                "requires_two_players": bool(location["requires_two_players"]),
                "requires_cutter": bool(location["requires_cutter"]),
                "source": "location",
                "unresolved": False,
                "candidate_location_ids": candidate_location_ids,
                "location_requires_two_players": bool(location["requires_two_players"]),
                "location_requires_cutter": bool(location["requires_cutter"]),
            }

    if candidate_location_ids:
        candidates = [
            location
            for lid in candidate_location_ids
            if (location := db.get_location(conn, lid)) is not None
        ]
        # item_locations has FK protection, but treating an unexpectedly stale
        # relation as unresolved is safer than silently treating it as open.
        if len(candidates) == len(candidate_location_ids):
            def consensus(field: str) -> bool | None:
                values = {bool(location[field]) for location in candidates}
                return values.pop() if len(values) == 1 else None

            two_players = consensus("requires_two_players")
            cutter = consensus("requires_cutter")
            return {
                "requires_two_players": two_players,
                "requires_cutter": cutter,
                "source": "candidate_consensus"
                if two_players is not None and cutter is not None
                else "mixed_candidates",
                "unresolved": two_players is None or cutter is None,
                "candidate_location_ids": candidate_location_ids,
                "location_requires_two_players": None,
                "location_requires_cutter": None,
            }

        return {
            "requires_two_players": None,
            "requires_cutter": None,
            "source": "candidate_unavailable",
            "unresolved": True,
            "candidate_location_ids": candidate_location_ids,
            "location_requires_two_players": None,
            "location_requires_cutter": None,
        }

    # Backward compatibility only: a legacy catalogue entry with no possible
    # location cannot be moved to the new authority without inventing a point.
    return {
        "requires_two_players": bool(item.get("requires_two_players")),
        "requires_cutter": bool(item.get("requires_cutter")),
        "source": "legacy_item",
        "unresolved": False,
        "candidate_location_ids": [],
        "location_requires_two_players": None,
        "location_requires_cutter": None,
    }

def sighting_to_view(conn: sqlite3.Connection, sighting: dict[str, Any]) -> dict[str, Any]:
    """把一筆 sighting 補上 item 名稱與 location 資訊，回傳給前端使用的完整 dict。

    增補（共用輪換池與位置推定）：位置資訊現在直接來自 sighting 自己的
    ``location_id`` / ``location_presumed`` 欄位——展品可能同時屬於多個
    點位的輪換池，item 不再能唯一反推位置（見模組頂端 record_sighting 的
    說明與 ``resolve_run_locations``）。額外附上
    ``candidate_location_ids``：這個展品所屬的所有輪換池點位 id，供前端
    「手動指派/對調」的下拉選單只列出合法候選、不必再多打一次 API。"""
    view = dict(sighting)
    view["is_requested"] = bool(sighting["is_requested"])
    view["needs_review"] = bool(sighting.get("needs_review", 0))
    # MEDIUM-2：needs_review 是哪一種理由（見模組頂端 REVIEW_REASON_* 常數），
    # 前端不再需要自己猜（見 MEDIUM-1）。既有（升級前）資料庫的舊
    # needs_review=True 紀錄沒有回填 review_reason（無法可靠回推是哪一種，
    # 見 db.py v7 migration 的說明），這裡維持 None，前端顯示通用文案。
    view["review_reason"] = sighting.get("review_reason")
    # 增補（截圖佐證）：has_shot 直接讀 DB 欄位（由 app/api.py 在實際寫入/
    # 刪除截圖檔成功時同步維護），不對每一筆做檔案系統 IO——列表 API 一次
    # 要回幾十筆，逐筆 stat() 檔案太昂貴。
    view["has_shot"] = bool(sighting.get("has_shot", 0))
    view["location_presumed"] = bool(sighting.get("location_presumed", 0))
    # REVIEW-4：location_source（'manual'/'derived'/None）讓前端能分辨這個
    # 位置是使用者親自指派的、還是 resolve_run_locations 算出來的（M5 重新
    # 指派 UI、SPEC 增補的位置來源語意）；location_conflict 是跟 needs_review
    # 完全獨立的「位置衝突」訊號（M6），前端要用不同文案分開顯示。
    view["location_source"] = sighting.get("location_source")
    view["location_conflict"] = bool(sighting.get("location_conflict", 0))

    item = db.get_item(conn, sighting["item_id"]) if sighting.get("item_id") is not None else None
    if item is not None:
        view["item_name"] = item["name"]
        view["item_bag_pct"] = item["bag_pct"]
        # The raw item flags remain visible for old integrations only.  New
        # UI/plans use the effective location eligibility below.
        view["item_requires_two_players"] = item["requires_two_players"]
        view["item_requires_cutter"] = item["requires_cutter"]
        eligibility = sighting_location_eligibility(conn, sighting, item)
        view["candidate_location_ids"] = eligibility["candidate_location_ids"]
        view["eligibility_requires_two_players"] = eligibility["requires_two_players"]
        view["eligibility_requires_cutter"] = eligibility["requires_cutter"]
        view["location_requires_two_players"] = eligibility["location_requires_two_players"]
        view["location_requires_cutter"] = eligibility["location_requires_cutter"]
        view["eligibility_source"] = eligibility["source"]
        view["location_eligibility_unresolved"] = eligibility["unresolved"]
        view["price_comparison"] = item_price_comparison(
            conn,
            item_id=item["id"],
            price=sighting["price"],
            exclude_run_id=sighting["run_id"],
        )
    else:
        view["item_name"] = None
        view["item_bag_pct"] = None
        view["item_requires_two_players"] = None
        view["item_requires_cutter"] = None
        view["candidate_location_ids"] = []
        view["eligibility_requires_two_players"] = None
        view["eligibility_requires_cutter"] = None
        view["location_requires_two_players"] = None
        view["location_requires_cutter"] = None
        view["eligibility_source"] = "unmatched"
        view["location_eligibility_unresolved"] = False
        view["price_comparison"] = None

    location = (
        db.get_location(conn, sighting["location_id"]) if sighting.get("location_id") is not None else None
    )
    view["location_id"] = location["id"] if location else None
    view["location_name"] = location["name"] if location else None
    view["location_floor"] = location["floor"] if location else None
    return view


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# resolve_run_locations — 增補（共用輪換池與位置推定）：位置解析策略
# ---------------------------------------------------------------------------
#
# 背景（SPEC §4 已改寫）：原設計假設「展品隸屬單一點位 → 名稱可反推位置」；
# 實戰回報不同點位可以共用同一組輪換候選展品（例如 A1、B1 的候選都是同一組
# 四件，每場各自出一件、且不重複；也有「部分重疊」的池），名稱不再能唯一
# 反推位置。展品↔點位改成多對多（item_locations，見 db.py），每筆 sighting
# 自己帶一個可為 NULL 的 location_id + location_presumed。
#
# REVIEW-4（第四輪）H1/H2/H3/M1/M2/M6 重構：舊版實作（v5）用「唯一候選直接
# 指派 -> 排除法 fixed point -> 只處理候選集合完全相同的分組」這條手工流水線，
# 三個地方都沒有真正維護「一個點位一場只能被佔用一次」這條全域不變量
# （SPEC 領域規則 2）——唯一候選分支不檢查是否已被佔走（H1）、推定分配的
# 分組之間不互相保留位置（H2）、且排除法的「鎖定」定義（location_id 有值
# 且非推定）把「使用者手動指派」跟「演算法自己推出來的確定」混為一談，
# 讓錯誤的排除法結論被永久鎖定、無法隨新資訊修正（M1）。
#
# 新設計：對「所有非使用者手動指派」的 sighting，一次用二分圖最大匹配
# （Kuhn 演算法）+ 完美匹配唯一性檢查重新解出一組全域一致的指派——不再有
# 「鎖定」這個持久化狀態，每次呼叫都是全新重算，這樣「錯誤結論被永久鎖定」
# 這件事在結構上就不可能發生（M1 自然解決）；同時二分圖最大匹配本身就是
# 「一個位置最多配一筆」這條不變量的正確數學模型，H1/H2 這種「同一位置被
# 兩筆同時宣告確定/推定」的情況在演算法上就不可能發生。L2（Hall 定理案例：
# X{A1,B1}、Y{A1,B1}、Z{A1,B1,C1} -> Z 必為 C1）也是這個通用作法的直接推論，
# 不需要另外特判。
#
# 只有一種來源會被當成「固定佔用、這次重算不會覆寫」：``location_source
# == 'manual'``（使用者透過 PUT 手動指派或 POST swap-location 明確指定的
# 結果，或匯入時來源機器已經是「確定」的資料）。其餘所有還沒決定、或是
# 上一次由這個函式自己推導出來的（不論當時標的是確定還是推定）一律視為
# 「可重新解析」，每次呼叫都整個重新推導——這正是排除法能跨多次呼叫持續
# 生效的機制基礎（新的一筆 sighting 進來時，之前推導出來的其他 sighting
# 會被拿來一起重新求解，而不是被當成既定事實排除在外）。
#
# ``location_conflict``（獨立於 ``needs_review``，見 M6）：表達「這個連通
# 元件裡的 sighting 數量超過目前可用的候選點位數」或「同一個位置被兩筆以上
# 固定佔用（資料已經壞掉）」——跟 needs_review 既有的「模糊比對信心度低 /
# 價格為 0」語意完全無關，每次重算都會重新計算，衝突消失時會自動清成
# False（M6：不像 needs_review 只加不減）。
#
# ``needs_review``：這裡只新增一種情況——使用者手動指派的位置後來不再是
# 該展品目前的候選點位之一（池被編輯掉了，含池被清空，見 M2）——沿用既有
# 「只加不清」的保守原則，讓使用者自己編輯這筆紀錄來清除。


def _pool_of(conn: sqlite3.Connection, item_id: int, cache: dict[int, tuple[int, ...]]) -> tuple[int, ...]:
    if item_id not in cache:
        cache[item_id] = tuple(db.get_item_location_ids(conn, item_id))
    return cache[item_id]


def _bipartite_max_matching(adjacency: dict[str, list[int]]) -> dict[str, int]:
    """Kuhn 演算法（augmenting path）求一組最大匹配。``adjacency`` 是
    sighting uid -> 候選位置 id 清單（呼叫端負責讓 dict 的 key 順序與每個
    候選清單本身都已經是穩定排序過的，這裡不重新排序——匹配過程完全
    依賴輸入順序決定「多組最大匹配裡挑哪一組」，順序穩定才能保證
    resolve_run_locations 重複呼叫時結果可重現（M1））。

    回傳一組 uid -> location_id 的對應（不保證是唯一的最大匹配，只保證
    大小是最大的；同一份輸入多次呼叫結果一定相同）。"""
    location_to_uid: dict[int, str] = {}

    def try_assign(uid: str, visited: set[int]) -> bool:
        for loc in adjacency[uid]:
            if loc in visited:
                continue
            visited.add(loc)
            occupant = location_to_uid.get(loc)
            if occupant is None or try_assign(occupant, visited):
                location_to_uid[loc] = uid
                return True
        return False

    for uid in adjacency:
        try_assign(uid, set())

    return {uid: loc for loc, uid in location_to_uid.items()}


def _forced_location_for(adjacency: dict[str, list[int]], uid: str) -> Optional[int]:
    """在『這個連通元件已經確認存在涵蓋所有 sighting 的完美匹配』的前提下，
    判斷 ``uid`` 是否在**每一組**這樣的完美匹配裡都拿到同一個位置——是的話
    回傳那個位置（可以標記「確定」）；有超過一種可能（不同完美匹配之間會
    變動）回傳 None（只能標記「推定」）。

    做法：對 ``uid`` 的每個候選位置 ``loc``，暫時把 uid 和 loc 都從圖中拿掉
    （包含把 loc 從其他所有 sighting 的候選清單裡濾掉），檢查剩下的圖是否
    仍有涵蓋「除 uid 外所有 sighting」的完美匹配——若是，``loc`` 就是 uid
    的一個可行選項。可行選項只有一個時，uid 被迫只能是那個位置（forced）。

    規模很小（一場最多數十筆、每個共用池的連通元件通常只有個位數到十幾筆），
    這裡對每個 uid 的每個候選都重新跑一次最大匹配，總成本 O(n^2 ~ n^3)，
    完全跑得動（REVIEW-4 已實測 40 筆重算 0.1s 等級）。"""
    candidates = adjacency[uid]
    reduced_base = {k: v for k, v in adjacency.items() if k != uid}
    target_size = len(reduced_base)
    feasible: list[int] = []
    for loc in candidates:
        reduced = {k: [l for l in v if l != loc] for k, v in reduced_base.items()}
        matching = _bipartite_max_matching(reduced)
        if len(matching) == target_size:
            feasible.append(loc)
            if len(feasible) > 1:
                return None
    return feasible[0] if len(feasible) == 1 else None


def _connected_components(adjacency: dict[str, list[int]]) -> list[tuple[list[str], list[int]]]:
    """把 sighting-位置的二分圖依連通性分組（每一組互相獨立，可以分開求解）。
    回傳的 ``comp_uids`` 保留 ``adjacency`` 原本的 key 順序（穩定、可重現）。"""
    location_to_uids: dict[int, list[str]] = {}
    for uid, locs in adjacency.items():
        for loc in locs:
            location_to_uids.setdefault(loc, []).append(uid)

    visited: set[str] = set()
    components: list[tuple[list[str], list[int]]] = []
    for start in adjacency:
        if start in visited:
            continue
        member_set: set[str] = {start}
        comp_locs: set[int] = set()
        stack = [start]
        visited.add(start)
        while stack:
            uid = stack.pop()
            for loc in adjacency[uid]:
                comp_locs.add(loc)
                for other in location_to_uids.get(loc, []):
                    if other not in visited:
                        visited.add(other)
                        member_set.add(other)
                        stack.append(other)
        comp_uids = [uid for uid in adjacency if uid in member_set]
        components.append((comp_uids, sorted(comp_locs)))
    return components


def resolve_run_locations(conn: sqlite3.Connection, run_id: int, commit: bool = True) -> list[dict[str, Any]]:
    """在整個場次範圍內重新計算尚有位置歧義的 sighting 該指派到哪個點位。

    只會真的寫入「有變動」的 sighting（用最終要設定的欄位跟目前 DB 值比較，
    相同就不寫、也不會出現在回傳清單裡）。回傳「這次呼叫實際異動過」的
    sighting view 清單（含它自己或其他被連帶影響的 sighting），呼叫端
    負責決定要不要 WebSocket 廣播這些變動。

    ``commit=False``：REVIEW-4 M3（匯入觸發重算）需要把這個函式的寫入
    併入呼叫端自己的交易（例如 import_data 的單一交易），這裡的每一筆
    ``db.update_sighting`` 都不能提前 commit，否則會破壞外層交易「全部
    成功或全部回滾」的原子性。預設仍是 True，維持既有呼叫端（API 各
    endpoint）「呼叫完就已經確定寫入」的行為不變。

    演算法分兩個階段：

    Phase B（逐步排除法，統一處理「唯一候選」與「排除到只剩一個」——
    這兩者本質相同，都是「目前剩餘候選只有一個」，不需要分開特判）：
    反覆掃描所有還沒解決的 sighting，找出目前剩餘候選（扣掉已鎖定/已確定
    的位置）只剩一個的——如果這個位置只有**一筆** sighting 指向它，直接
    確定並鎖定；如果**同時有兩筆以上** sighting 都剩這唯一一個候選（M1 的
    核心情境：SOLO 只屬 A1、P1/P2 都屬 {A1,B1}，SOLO 確定佔走 A1 後，
    P1/P2 同時剩下唯一候選 B1，兩者互搶——不能像舊版那樣挑一個宣告確定，
    必須兩個都標記衝突），全部標記 location_conflict，位置留空——不鎖定
    這個位置（沒有人真的拿到它，其他仍在解析中的展品如果剛好也把它列為
    候選之一，後面 Phase C 依然可以合法使用它）。反覆做到不再有新的
    確定/衝突產生（fixed point）。

    Phase C（剩餘的用二分圖最大匹配 + 完美匹配唯一性檢查）：Phase B 收斂
    後仍然模稜兩可的（每個都至少有 2 個剩餘候選、且沒有任何一個候選是
    「只有它一個在搶」的情況）依連通元件分組，每個元件內：候選點位數比
    展品多 -> 資訊不足、留白；存在涵蓋全部展品的完美匹配 -> 對每筆判斷
    是否在**每一組**完美匹配裡都拿到同一個位置（確定，L2 的 Hall 定理
    案例）或會因為完美匹配的選擇不同而變動（推定，可能對調）；不存在
    這樣的完美匹配 -> 整個元件標記 location_conflict（無法排除是哪幾筆
    有問題）。
    """
    sightings = db.list_sightings_by_run(conn, run_id)
    by_uid = {s["uid"]: s for s in sightings}
    pool_cache: dict[int, tuple[int, ...]] = {}

    changes: dict[str, dict[str, Any]] = {}

    def _set(uid: str, **fields: Any) -> None:
        prev = changes.get(uid, {})
        prev.update(fields)
        changes[uid] = prev

    # ---- 第一步：分出「固定佔用」（fixed）與「可重新解析」（unresolved）。
    # fixed：
    #   - location_source == 'manual'：使用者明確指派/對調的結果。
    #   - item_id is None：未比對到展品的歷史紀錄——resolve_run_locations
    #     完全不管轄這種 sighting 的位置（見模組頂端說明），但如果它剛好
    #     還留著一個位置值，這個位置在本場次仍然算被佔用，不能被下面的
    #     matching 演算法配給別的展品（否則就會出現同一位置兩筆的情況）。
    fixed_by_location: dict[int, list[str]] = {}
    unresolved_pools: dict[str, tuple[int, ...]] = {}

    for s in sightings:
        item_id = s["item_id"]
        if item_id is None:
            if s["location_id"] is not None:
                fixed_by_location.setdefault(s["location_id"], []).append(s["uid"])
            continue

        pool = _pool_of(conn, item_id, pool_cache)

        if s.get("location_source") == "manual" and s["location_id"] is not None:
            if s["location_id"] not in pool:
                # M2：使用者手動指派的位置已經不在這個展品目前的候選池
                # 內了（池被編輯過，含池整個被清空）——不能讓 UI 顯示一個
                # 連候選清單都選不到的「確定」位置。清除並標記待覆核，
                # 交回下面重新解析（可能因為唯一候選/排除法立刻又確定）。
                # MEDIUM-2：review_reason 明確標成 location_cleared（見模組
                # 頂端 REVIEW_REASON_* 常數），前端才有辦法顯示正確理由，
                # 不再靠 if-else 猜（MEDIUM-1 修的就是這個猜錯的案例）。
                _set(
                    s["uid"], location_id=None, location_presumed=False,
                    location_source=None, needs_review=True,
                    review_reason=REVIEW_REASON_LOCATION_CLEARED,
                )
            else:
                fixed_by_location.setdefault(s["location_id"], []).append(s["uid"])
            continue

        if len(pool) == 0:
            if s["location_id"] is not None or s["location_presumed"] or s.get("location_conflict") or s.get("location_source"):
                _set(
                    s["uid"], location_id=None, location_presumed=False,
                    location_source=None, location_conflict=False,
                )
            continue

        unresolved_pools[s["uid"]] = pool

    # ---- 保底（H3 (c)）：同一個位置被兩筆以上「固定」佔用——資料已經壞了
    # （理論上 API 層的佔用檢查會擋掉，但舊資料/匯入合併等路徑仍可能出現）。
    # 不動 location_id（manual 是使用者意志、未比對的歷史事實都不該被自動
    # 清掉），只標記 location_conflict 讓使用者看得見；沒有重複的固定佔用
    # 一律確保 location_conflict 是 False（M6：可以回復）。
    duplicated_fixed_uids: set[str] = set()
    for uids in fixed_by_location.values():
        if len(uids) > 1:
            duplicated_fixed_uids.update(uids)
    for uids in fixed_by_location.values():
        for uid in uids:
            should_conflict = uid in duplicated_fixed_uids
            if bool(by_uid[uid].get("location_conflict")) != should_conflict:
                _set(uid, location_conflict=should_conflict)

    locked_locations = set(fixed_by_location.keys())

    # ---- Phase B：逐步排除法（統一「唯一候選」與「排除到只剩一個」，並
    # 正確處理多筆同時搶同一個剩餘候選的情況，見上方函式說明與 M1）。
    pending: set[str] = set(unresolved_pools.keys())
    settled_confirmed: dict[str, int] = {}
    settled_conflict: set[str] = set()

    progress = True
    while progress:
        progress = False
        ordered_pending = sorted(pending, key=lambda u: (by_uid[u]["recorded_at"], u))
        singleton_groups: dict[int, list[str]] = {}
        zero_remaining: list[str] = []
        for uid in ordered_pending:
            remaining = [loc for loc in unresolved_pools[uid] if loc not in locked_locations]
            if len(remaining) == 0:
                zero_remaining.append(uid)
            elif len(remaining) == 1:
                singleton_groups.setdefault(remaining[0], []).append(uid)

        for uid in zero_remaining:
            settled_conflict.add(uid)
            pending.discard(uid)
            progress = True

        for loc, uids_at_loc in singleton_groups.items():
            if len(uids_at_loc) == 1:
                uid = uids_at_loc[0]
                settled_confirmed[uid] = loc
                locked_locations.add(loc)
                pending.discard(uid)
                progress = True
            else:
                # 多筆同時剩下唯一同一個候選：無法分辨誰才是真的——舊版
                # 這裡會挑排序中「先出現」的那筆宣告確定（M1 的臭蟲），
                # 新版全部標記衝突，不猜測，也不鎖定這個位置（沒有人真的
                # 拿到它，其他展品若也把它列為候選之一，Phase C 仍可使用）。
                for uid in uids_at_loc:
                    settled_conflict.add(uid)
                    pending.discard(uid)
                progress = True

    for uid, loc in settled_confirmed.items():
        s = by_uid[uid]
        if (
            s["location_id"] != loc
            or bool(s["location_presumed"])
            or s.get("location_source") != "derived"
            or s.get("location_conflict")
        ):
            _set(uid, location_id=loc, location_presumed=False, location_source="derived", location_conflict=False)

    for uid in settled_conflict:
        s = by_uid[uid]
        fields = {
            "location_id": None, "location_presumed": False,
            "location_source": None, "location_conflict": True,
        }
        if any(s.get(k) != v for k, v in fields.items()):
            _set(uid, **fields)

    # ---- Phase C：Phase B 收斂後仍模稜兩可的（每筆都至少 2 個剩餘候選）
    # 依連通元件分組，用二分圖最大匹配 + 完美匹配唯一性檢查解析。
    adjacency: dict[str, list[int]] = {}
    for uid in sorted(pending, key=lambda u: (by_uid[u]["recorded_at"], u)):
        adjacency[uid] = sorted(loc for loc in unresolved_pools[uid] if loc not in locked_locations)

    for comp_uids, comp_locs in _connected_components(adjacency):
        n_s, n_l = len(comp_uids), len(comp_locs)

        if n_l > n_s:
            # 候選點位比展品多：資訊不足以判斷該給誰哪個位置，保守地留白
            # （待指派），不冒然猜測，也不是「衝突」。
            for uid in comp_uids:
                s = by_uid[uid]
                if s["location_id"] is not None or s["location_presumed"] or s.get("location_conflict") or s.get("location_source"):
                    _set(
                        uid, location_id=None, location_presumed=False,
                        location_source=None, location_conflict=False,
                    )
            continue

        comp_adjacency = {uid: adjacency[uid] for uid in comp_uids}
        full_matching = _bipartite_max_matching(comp_adjacency)

        if len(full_matching) < n_s:
            # 沒有辦法讓這個元件裡每一筆都拿到位置：整個元件標記
            # location_conflict，位置留空——不猜測是哪幾筆有問題（H1/H2）。
            for uid in comp_uids:
                s = by_uid[uid]
                fields = {
                    "location_id": None, "location_presumed": False,
                    "location_source": None, "location_conflict": True,
                }
                if any(s.get(k) != v for k, v in fields.items()):
                    _set(uid, **fields)
            continue

        # 完美匹配存在：對每一筆判斷是否「每一組完美匹配都拿到同一個位置」
        # （確定，L2 的 Hall 定理案例）；否則用這一組已經算出來的 full_matching
        # 指派（推定，可能與元件內其他推定互相對調）。
        for uid in comp_uids:
            s = by_uid[uid]
            forced = _forced_location_for(comp_adjacency, uid)
            if forced is not None:
                loc, presumed = forced, False
            else:
                loc, presumed = full_matching[uid], True
            if (
                s["location_id"] != loc
                or bool(s["location_presumed"]) != presumed
                or s.get("location_source") != "derived"
                or s.get("location_conflict")
            ):
                _set(
                    uid, location_id=loc, location_presumed=presumed,
                    location_source="derived", location_conflict=False,
                )

    updated_views: list[dict[str, Any]] = []
    for uid, fields in changes.items():
        row = db.get_sighting(conn, uid)
        if row is None:
            continue
        if all(row.get(k) == v for k, v in fields.items()):
            continue
        updated = db.update_sighting(conn, uid, commit=commit, **fields)
        updated_views.append(sighting_to_view(conn, updated))  # type: ignore[arg-type]
    return updated_views



# ---------------------------------------------------------------------------
# record_sighting — OCR 与手動輸入共用的核心邏輯
# ---------------------------------------------------------------------------

def record_sighting(
    conn: sqlite3.Connection,
    raw_name: str,
    price: int,
    is_requested: bool,
    source: str,
    is_primary: bool,
) -> Optional[dict[str, Any]]:
    """記錄一次偵察（次要目標）或設定主目標名稱（主目標）。

    行為：
    1. 沒有進行中的場次（``runs.ended_at IS NULL``）→ 直接丟棄，回傳 ``None``。
       這是刻意設計：OCR 在使用者尚未手動開場時，畫面上的偵察提示不該被記錄。
    2. ``is_primary=True``：與 ``items(type='primary')`` 模糊比對，把場次的
       ``primary_name`` 設為命中名稱（沒命中則直接用 OCR 原文）；不建立
       sighting，回傳一個 ``{"type": "primary", ...}`` 事件 dict。
    3. 次要目標：與 ``items(type='secondary')`` 模糊比對。
       - 命中 → ``item_id`` 設為該 item id；分數 < 0.9 時 ``needs_review=True``
         （H7 (c)：低分命中標「待確認」，仍保留原始 OCR 文字於 ``raw_text``
         供事後核對，不因為命中就丟棄——避免錯配不可回溯）。
       - 未命中 → ``item_id=None``，把 OCR 原文存進 ``raw_text`` 供使用者事後
         手動指派。
    4. 場內去重——**改為以 item 去重**（取代原本 M1 的「同點位去重」）：
       - 命中 → 同一場次、同一個展品已有紀錄 → 更新該筆（price /
         is_requested / raw_text / needs_review / recorded_at 都更新，
         uid 保留不變）。
       - 未命中（item_id 為 None）：用 normalize 後的 raw_text 在本場次內去重
         （M10），避免同一個目錄沒收錄的 OCR 誤讀重複產生一堆待手動指派的
         紀錄。
       取捨說明：位置現在可能未知或推定（見 resolve_run_locations），不再能
       唯一對應到單一展品——同一個點位的輪換池這次偵察到不同展品時，
       它們是兩件不同的東西，各自需要一筆獨立的紀錄；若繼續沿用舊的
       「同點位只留最新一筆」（M1），會把兩個不同點位的兩件不同展品誤判成
       「同一筆點位紀錄被更新」，直接靜默丟掉其中一筆——這是比「重複」更
       嚴重的資料遺失。規則 3（同一場次同一展品最多出現一次）保證了
       「以 item 去重」在新模型下仍然安全、不會漏記。
    5. 位置解析（增補：共用輪換池）：寫入/更新這筆 sighting 之後，呼叫
       ``resolve_run_locations`` 在整場範圍內重新解析——這可能同時影響同一
       場次其他 sighting 的位置（例如這一筆讓某個輪換池的排除法收斂）。
       回傳的 view 裡的 ``related_updates`` 是「這次連帶被改動、但不是這筆
       自己」的其他 sighting view，供呼叫端（app/api.py）一併廣播。
    6. 回傳組裝好的完整 sighting view（含 item 名稱與地點資訊）。
    """
    active_run = db.get_active_run(conn)
    if active_run is None:
        return None

    if is_primary:
        # MEDIUM-3（Opus 5 review 第五輪）：主目標的模糊比對也會吃到唯一前綴
        # fallback（例如「最後的」截到「最後的放縱」，score=0.750，經由前綴
        # 命中）——這裡沒有 sighting、沒有 needs_review 可以標記複核，命中後
        # 直接靜默改寫 run.primary_name。決策：**保留**（不特別關掉主目標的
        # 前綴 fallback），理由記在 SPEC.md「增補（更換 OCR 引擎）」段落：
        # HIGH-1 加上的 PREFIX_MAX_MISSING_CHARS 上限對主目標與次要目標是
        # 同一份實作（fuzzy_match_item 內部呼叫的就是同一支
        # _unique_prefix_match），主目標候選清單通常只有 1~2 筆這件事沒有
        # 讓風險失控——上限已經把「最多能被截掉幾個字」鎖死在 2，就算候選
        # 清單只有一筆，也不可能出現「3 字片段配對到 10 幾字展品」這種
        # 誇張錯配；唯一犧牲的是「沒有複核提示」這件事本身，跟 SPEC 既有
        # 「主目標.jpg 漏字」的已知取捨性質相同（使用者可從 UI 上的主目標
        # 名稱直接看到最終結果，發現不對可以手動更正，不像次要目標藏在
        # 一長串列表裡不容易注意到）。
        primary_candidates = db.list_items_by_type(conn, "primary")
        matched = fuzzy_match_item(primary_candidates, raw_name)
        final_name = matched["name"] if matched is not None else raw_name
        db.update_run(conn, active_run["id"], primary_name=final_name)
        return {
            "type": "primary",
            "run_id": active_run["id"],
            "primary_name": final_name,
            "matched": matched is not None,
        }

    secondary_candidates = db.list_items_by_type(conn, "secondary")
    matched, score, matched_via_prefix = fuzzy_match_item_detailed(secondary_candidates, raw_name)
    item_id = matched["id"] if matched is not None else None
    # 比對分數偏低 → 待確認（H7 (c)）。
    # 增補（更換 OCR 引擎，唯一前綴 fallback）：透過前綴規則命中的一律強制
    # needs_review=True，不看分數門檻——這種命中的原文本來就是「名稱被截斷
    # 到不完整」，不論算出來的相似度剛好落在哪個區間，都應該提示使用者
    # 複核（raw_text 仍保留截斷前的 OCR 原文，複核時看得到真正讀到什麼）。
    # 另外：次要目標一定有價格，價格是 0 代表 OCR 沒讀到那一行（watcher 會
    # 把 None 轉成 0 送過來），這種紀錄同樣要標成待確認，否則會有一筆「0 元」
    # 靜靜混在清單裡，使用者以為那件東西真的不值錢。佐證截圖現在會帶到
    # bbox 以外的範圍，通常看得到漏讀的那行價格，可以直接手動改回來。
    #
    # MEDIUM-1 + MEDIUM-2（Opus 5 review 第五輪）：needs_review 這個布林旗標
    # 原本承載三種語意（前綴命中／低分命中／價格為 0），加上
    # resolve_run_locations 那邊的第四種（手動指派的位置被清除，見下方），
    # API 回應完全沒有「是哪一種」的痕跡——前端只能用 if-else 猜，猜錯就會
    # 出現「手動指派的位置已不在候選池內，已清除」這種對從未手動指派過的
    # 紀錄捏造出來的理由（見 app/static/js/runs.js 的 MEDIUM-1 修正）。這裡
    # 明確算出 review_reason 存進 DB 並隨 sighting 回傳；三種理由若同時成立，
    # 依「對使用者最有診斷價值」排序只取一個（前綴命中代表名稱本身確定
    # 不完整，最值得優先顯示；其次是價格 0——這代表 OCR 那一行整行沒讀到；
    # 分數偏低但至少讀到完整價格/名稱，相對最不緊急）。
    review_reason: Optional[str] = None
    if matched_via_prefix:
        review_reason = REVIEW_REASON_PREFIX_MATCH
    elif price <= 0:
        review_reason = REVIEW_REASON_ZERO_PRICE
    elif matched is not None and score < REVIEW_SCORE_MAX:
        review_reason = REVIEW_REASON_LOW_SCORE
    needs_review = review_reason is not None

    existing = None
    if item_id is not None:
        existing = db.find_sighting_by_run_item(conn, active_run["id"], item_id)
    else:
        normalized_raw = normalize_text(raw_name)
        existing = db.find_unmatched_sighting_by_normalized_raw(
            conn, active_run["id"], normalized_raw, normalize_text
        )

    if existing is not None:
        updated = db.update_sighting(
            conn,
            existing["uid"],
            item_id=item_id,
            raw_text=raw_name,
            price=price,
            is_requested=is_requested,
            needs_review=needs_review,
            review_reason=review_reason,
            recorded_at=now_iso(),
        )
        uid = existing["uid"]
        deduped = True
    else:
        uid = str(uuid.uuid4())
        db.create_sighting(
            conn,
            uid=uid,
            run_id=active_run["id"],
            recorded_at=now_iso(),
            item_id=item_id,
            raw_text=raw_name,
            price=price,
            is_requested=is_requested,
            source=source,
            needs_review=needs_review,
            review_reason=review_reason,
        )
        deduped = False

    changed_views = resolve_run_locations(conn, active_run["id"])
    view = sighting_to_view(conn, db.get_sighting(conn, uid))  # type: ignore[arg-type]
    # HIGH-1：告訴呼叫端（app/api.py）這是「去重更新既有紀錄」而不是
    # 新建——api 層要靠這個旗標判斷：這次呼叫如果沒有成功寫入一張新的
    # 截圖，就必須把舊截圖（屬於上一次不同的 price/時間）刪掉、
    # has_shot 打回 False，絕不能讓佐證繼續指向過期資料。
    view["deduped"] = deduped
    # 增補（共用輪換池）：這次位置重算連帶影響到的「其他」sighting（不含
    # 自己，自己的最新狀態已經包含在上面的 view 裡）。
    view["related_updates"] = [v for v in changed_views if v["uid"] != uid]
    return view


# ---------------------------------------------------------------------------
# 統計
# ---------------------------------------------------------------------------

def _price_comparison(price: int, historical_prices: list[int]) -> Optional[dict[str, Any]]:
    """把目前價格與一組有效歷史樣本比較。

    百分比保留完整浮點精度給前端四捨五入顯示；平均值與樣本數也一起回傳，
    讓 UI 可在 tooltip 呈現真正基準，不必重做計算。
    """
    valid = [int(value) for value in historical_prices if value and value > 0]
    if price <= 0 or not valid:
        return None
    average = sum(valid) / len(valid)
    return {
        "percent": ((price - average) / average) * 100.0,
        "sample_count": len(valid),
        "average": average,
    }


def item_price_comparison(
    conn: sqlite3.Connection, item_id: int, price: int, exclude_run_id: int
) -> Optional[dict[str, Any]]:
    rows = conn.execute(
        """SELECT s.price
           FROM sightings s
           JOIN runs r ON r.id = s.run_id
           WHERE s.item_id = ?
             AND s.run_id <> ?
             AND s.price > 0
             AND r.ended_at IS NOT NULL""",
        (item_id, exclude_run_id),
    ).fetchall()
    return _price_comparison(price, [row["price"] for row in rows])


def primary_price_comparison(
    conn: sqlite3.Connection, run: dict[str, Any]
) -> Optional[dict[str, Any]]:
    name = (run.get("primary_name") or "").strip()
    price = int(run.get("primary_price") or 0)
    if not name or price <= 0:
        return None
    rows = conn.execute(
        """SELECT primary_price
           FROM runs
           WHERE id <> ?
             AND ended_at IS NOT NULL
             AND primary_name = ?
             AND primary_price > 0""",
        (run["id"], name),
    ).fetchall()
    # primary_price 永遠保存「基本價格」；每週首次的 4 倍只在收益時計入，
    # 因此活動場次不會污染主目標的一般價格平均。
    return _price_comparison(price, [row["primary_price"] for row in rows])


def postal_van_price_comparison(
    conn: sqlite3.Connection, run: dict[str, Any]
) -> Optional[dict[str, Any]]:
    if not run.get("postal_van_enabled") or not run.get("postal_van_price_confirmed"):
        return None
    price = int(run.get("postal_van_price") or 0)
    rows = conn.execute(
        """SELECT postal_van_price
           FROM runs
           WHERE id <> ?
             AND ended_at IS NOT NULL
             AND postal_van_enabled = 1
             AND postal_van_price_confirmed = 1
             AND postal_van_price > 0""",
        (run["id"],),
    ).fetchall()
    return _price_comparison(price, [row["postal_van_price"] for row in rows])


def run_economics_fields(conn: sqlite3.Connection, run: dict[str, Any]) -> dict[str, Any]:
    """組裝 run 共用的布林、價格比較與主目標有效金額欄位。"""
    primary_bonus = bool(run.get("primary_bonus_4x", 0))
    return {
        "primary_bonus_4x": primary_bonus,
        "postal_van_enabled": bool(run.get("postal_van_enabled", 0)),
        "postal_van_price_confirmed": bool(run.get("postal_van_price_confirmed", 0)),
        "primary_effective_price": int(run.get("primary_price") or 0) * (4 if primary_bonus else 1),
        "primary_price_comparison": primary_price_comparison(conn, run),
        "postal_van_price_comparison": postal_van_price_comparison(conn, run),
        "cutter_pending": run.get("cutter_mode") is None,
    }


def stats_items(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """每個 secondary 展品的出現次數 / 被指定次數 / 價格 min·avg·max / 占比 / CP 值。"""
    items = [it for it in db.list_items(conn) if it["type"] == "secondary"]
    all_sightings = db.list_all_sightings(conn)
    by_item: dict[int, list[dict[str, Any]]] = {}
    for s in all_sightings:
        if s["item_id"] is not None:
            by_item.setdefault(s["item_id"], []).append(s)

    result = []
    for item in items:
        rows = by_item.get(item["id"], [])
        count = len(rows)
        requested_count = sum(1 for r in rows if r["is_requested"])
        prices = [r["price"] for r in rows if r["price"] > 0]
        price_min = min(prices) if prices else None
        price_max = max(prices) if prices else None
        price_avg = (sum(prices) / len(prices)) if prices else None
        bag_pct = item["bag_pct"]
        # 增補（第二輪需求 #5）：CP 值加上下限——cp_value 維持既有「平均價格 ÷
        # 占比」語意不變（前端排序/既有呼叫端都依賴這個欄位名稱），另外加
        # cp_min/cp_max（分別用 price_min/price_max ÷ bag_pct），讓使用者一眼
        # 看出這個展品「運氣差/運氣好」時的 CP 值範圍，不只是平均。bag_pct
        # 無效（None 或 0）時三者皆為 None。
        cp_value = (price_avg / bag_pct) if (price_avg is not None and bag_pct) else None
        cp_min = (price_min / bag_pct) if (price_min is not None and bag_pct) else None
        cp_max = (price_max / bag_pct) if (price_max is not None and bag_pct) else None
        # 增補（共用輪換池）：一個展品現在可能同時屬於多個點位的輪換池，
        # 舊的單一 location_id/location_name 不再有意義——改成
        # location_ids/location_names（複數）。前端展品總表用逗號合併顯示。
        location_ids = item.get("location_ids") or []
        locations = [db.get_location(conn, lid) for lid in location_ids]
        location_names = [loc["name"] for loc in locations if loc is not None]
        location_eligibility = [
            {
                "location_id": loc["id"],
                "name": loc["name"],
                "requires_two_players": bool(loc["requires_two_players"]),
                "requires_cutter": bool(loc["requires_cutter"]),
            }
            for loc in locations
            if loc is not None
        ]
        def _location_eligibility_label(entry: dict[str, Any]) -> str:
            rules = [
                label for label, enabled in (
                    ("雙人", entry["requires_two_players"]),
                    ("切割器", entry["requires_cutter"]),
                ) if enabled
            ]
            return f"{entry['name']}：{'＋'.join(rules) if rules else '無限制'}"

        location_eligibility_text = (
            "未分配（沿用舊版展品規則）"
            if not location_eligibility
            else "、".join(_location_eligibility_label(entry) for entry in location_eligibility)
        )
        result.append({
            "item_id": item["id"],
            "name": item["name"],
            "location_ids": location_ids,
            "location_names": location_names,
            # v10 authority.  Legacy item flags remain below solely to avoid
            # breaking old callers; a new UI must render this per-location
            # list rather than presenting a false item-level rule.
            "location_eligibility": location_eligibility,
            "location_eligibility_text": location_eligibility_text,
            "bag_pct": bag_pct,
            "requires_two_players": item["requires_two_players"],
            "requires_cutter": item["requires_cutter"],
            "sighting_count": count,
            "requested_count": requested_count,
            "price_min": price_min,
            "price_avg": price_avg,
            "price_max": price_max,
            "cp_value": cp_value,
            "cp_min": cp_min,
            "cp_max": cp_max,
        })
    return result


def stats_locations(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """每個點位輪換池底下各展品的出現次數分佈。

    增補（共用輪換池）：改用 item_locations（多對多）取得「這個點位輪換池
    有哪些候選展品」，取代原本 items.location_id 的單一歸屬——共用池的
    展品現在會正確地同時出現在好幾個點位卡片底下（例如 A1、B1 共用同一組
    候選時，這四件展品在 A1 跟 B1 的卡片下都會列出來，這正是「共用」的
    事實，不是 bug）。"""
    locations = db.list_locations(conn)
    all_sightings = db.list_all_sightings(conn)
    count_by_item: dict[int, int] = {}
    for s in all_sightings:
        if s["item_id"] is not None:
            count_by_item[s["item_id"]] = count_by_item.get(s["item_id"], 0) + 1

    result = []
    for loc in locations:
        loc_items = db.list_items_for_location(conn, loc["id"])
        item_stats = [
            {
                "item_id": it["id"],
                "name": it["name"],
                "sighting_count": count_by_item.get(it["id"], 0),
            }
            for it in loc_items
        ]
        result.append({
            "location_id": loc["id"],
            "name": loc["name"],
            "floor": loc["floor"],
            "requires_two_players": bool(loc["requires_two_players"]),
            "requires_cutter": bool(loc["requires_cutter"]),
            "items": item_stats,
        })
    return result


# ---------------------------------------------------------------------------
# 場次摘要（給 GET /api/runs 列表用）
# ---------------------------------------------------------------------------

def run_summary(conn: sqlite3.Connection, run: dict[str, Any]) -> dict[str, Any]:
    sightings = db.list_sightings_by_run(conn, run["id"])
    total_value = sum(s["price"] for s in sightings)
    view = dict(run)
    view.update(run_economics_fields(conn, run))
    view["sighting_count"] = len(sightings)
    view["total_value"] = total_value
    return view


def run_detail(conn: sqlite3.Connection, run: dict[str, Any]) -> dict[str, Any]:
    sightings = db.list_sightings_by_run(conn, run["id"])
    view = dict(run)
    view.update(run_economics_fields(conn, run))
    view["sightings"] = [sighting_to_view(conn, s) for s in sightings]
    view["sighting_count"] = len(sightings)
    view["total_value"] = sum(s["price"] for s in sightings)
    return view


# ---------------------------------------------------------------------------
# 匯出 / 匯入
# ---------------------------------------------------------------------------

# v2（C1 + M8）：sighting 額外帶 item_name / location_name（讓匯入端能以名稱
# 在本機重新解析 item_id，而不是沿用來源機器的 AUTOINCREMENT id）；
# run 額外帶 uid（讓匯入端能穩定判斷「同一場次」，見 import_data）。
# v3（REVIEW-4 L5）：sighting 額外帶 needs_review / has_shot——跨機合併統計
# 時，舊格式遺漏這兩個欄位會讓「這筆待複核」「這筆有截圖佐證」的訊號在
# 合併後消失。has_shot 匯入端不會信任這個值（見 import_data 的說明，
# 一律以本機實際檔案系統為準），純粹是「匯出當下這台機器自己看到的狀態」
# 這個事實的 round-trip，方便使用者事後核對來源端的紀錄。
# v4（MEDIUM-2）：額外帶 review_reason（見 REVIEW_REASON_* 常數），
# round-trip「needs_review 是哪一種」這個訊號，跨機合併後不會消失。
# v5：run 額外帶主目標 4 倍、切割器與郵局車的每場快照，讓收益可以完整
# round-trip；舊格式缺少時匯入為保守的「切割器未設定、無郵局車」。
EXPORT_SCHEMA_VERSION = 5


def export_data(conn: sqlite3.Connection) -> dict[str, Any]:
    runs = db.list_runs(conn)
    out_runs = []
    for run in runs:
        sightings = db.list_sightings_by_run(conn, run["id"])
        out_sightings = []
        for s in sightings:
            item = db.get_item(conn, s["item_id"]) if s["item_id"] is not None else None
            # 增補（共用輪換池）：location_name 現在來自 sighting 自己的
            # location_id（不再透過 item 反推——item 可能屬於多個點位，
            # 不再能唯一決定位置），一樣沿用 C1「跨機以名稱解析」的做法。
            location = (
                db.get_location(conn, s["location_id"]) if s.get("location_id") is not None else None
            )
            out_sightings.append({
                "uid": s["uid"],
                "run_id": s["run_id"],
                "item_id": s["item_id"],
                "item_name": item["name"] if item is not None else None,
                "location_name": location["name"] if location is not None else None,
                "location_presumed": bool(s.get("location_presumed", 0)),
                "raw_text": s["raw_text"],
                "price": s["price"],
                "is_requested": bool(s["is_requested"]),
                "recorded_at": s["recorded_at"],
                "source": s["source"],
                # L5：見 EXPORT_SCHEMA_VERSION 上方的說明。
                "needs_review": bool(s.get("needs_review", 0)),
                "has_shot": bool(s.get("has_shot", 0)),
                # v4（MEDIUM-2）：見 EXPORT_SCHEMA_VERSION 上方的說明。
                "review_reason": s.get("review_reason"),
            })
        out_runs.append({
            **{
                k: run[k]
                for k in (
                    "id",
                    "started_at",
                    "ended_at",
                    "primary_name",
                    "primary_price",
                    "players",
                    "note",
                    "cutter_mode",
                    "cutter_cost",
                    "postal_van_price",
                )
            },
            "primary_bonus_4x": bool(run.get("primary_bonus_4x", 0)),
            "postal_van_enabled": bool(run.get("postal_van_enabled", 0)),
            "postal_van_price_confirmed": bool(run.get("postal_van_price_confirmed", 0)),
            "uid": run.get("uid"),
            "sightings": out_sightings,
        })
    return {"schema_version": EXPORT_SCHEMA_VERSION, "runs": out_runs}


def _resolve_import_item(
    conn: sqlite3.Connection, s_in: dict[str, Any]
) -> tuple[Optional[int], str]:
    """C1：匯入的 sighting 絕對不能沿用來源機器的 ``item_id``（各機
    AUTOINCREMENT 序號沒有跨機意義，直接沿用會把紀錄靜默掛到錯誤展品，或在
    本機沒有那個 id 時讓 FK IntegrityError 炸掉整個 import）。

    - 有 ``item_name``（新版匯出格式）：用名稱在本機查，查到就用本機 id；
      查不到就 ``item_id=NULL``，把名稱存進 ``raw_text`` 供使用者手動指派。
    - 沒有 ``item_name``（v1 舊版匯出格式，只有來源機器的 item_id）：
      完全不信任那個 item_id，一律 ``item_id=NULL``；盡量保留可辨識的原文
      （raw_text 有內容就沿用，否則用舊 item_id 組一句提示訊息），讓使用者
      至少知道要手動指派哪一筆，而不是靜默掛錯或讓 import 整批失敗。
    """
    item_name = s_in.get("item_name")
    if item_name:
        item = db.get_item_by_name(conn, item_name)
        if item is not None:
            return item["id"], s_in.get("raw_text") or ""
        return None, item_name

    raw_text = s_in.get("raw_text") or ""
    if not raw_text:
        legacy_item_id = s_in.get("item_id")
        if legacy_item_id is not None:
            raw_text = f"[舊格式匯入，來源 item_id={legacy_item_id}，無法比對名稱，請手動指派]"
    return None, raw_text


def _resolve_import_location(
    conn: sqlite3.Connection, s_in: dict[str, Any], item_id: Optional[int]
) -> tuple[Optional[int], bool, Optional[str]]:
    """增補（共用輪換池）：匯入的 sighting 用 ``location_name`` 在本機重新
    解析（沿用 C1 的做法——匯出格式本來就只帶名稱，不帶來源機器的
    location_id，沒有「跨機 id 沒有共同意義」這個問題，但名稱仍要在本機
    查一次才拿得到本機的 id）。

    若解析到的位置不是這個展品在本機的候選點位之一（兩台機器的
    preset/輪換池設定可能不一致），保守地當作沒有位置——留一筆「展品」與
    「位置」互相矛盾的紀錄，比直接留白更容易誤導使用者。找不到位置時
    ``location_presumed`` 一律 False（待指派本來就無所謂推定與否）。

    回傳第三個值 ``location_source``：REVIEW-4——匯入的位置若沒有找到，
    是 None（沒有位置，來源無意義）；找到且來源機器標記為「推定」則是
    ``'derived'``（本機的 resolve_run_locations 之後可以自由重新推導/
    修正它，見 M1 的設計）；找到且來源機器標記為「確定」則視同 ``'manual'``
    ——這是另一台機器已經看過、確認下來的事實，不該被本機的自動重算
    覆寫掉（跟 v4->v5 遷移把既有確定資料一律回填成 manual 是同一個保守
    原則）。"""
    location_name = s_in.get("location_name")
    if not location_name:
        return None, False, None
    location = db.get_location_by_name(conn, location_name)
    if location is None:
        return None, False, None
    if item_id is not None:
        candidates = db.get_item_location_ids(conn, item_id)
        if location["id"] not in candidates:
            return None, False, None
    presumed = bool(s_in.get("location_presumed", False))
    return location["id"], presumed, ("derived" if presumed else "manual")


def import_data(conn: sqlite3.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    """匯入匯出格式的 JSON，與既有資料合併。

    合併策略：
    - Sighting 用 ``uid`` 去重：uid 已存在於本機 DB → 略過（不覆蓋本機資料，
      避免匯入舊備份把使用者剛編輯過的資料蓋回去）；uid 不存在 → 新增。
      ``item_id`` 一律在本機重新以名稱解析，見 ``_resolve_import_item``（C1）。
    - Run 用 ``uid`` 當作「同一場次」的判斷依據（M8：舊版用
      ``started_at + note`` 比對，同一天、備註都空白的不同人場次會被誤合併）：
        - payload 帶 ``uid`` 且本機已有相同 uid 的場次 → 沿用該場次 id。
        - payload 沒有 ``uid``（v1 舊格式）→ 退回舊的 ``started_at + note``
          比對邏輯，盡量合併，但沿用同一份保守原則。
        - 都比對不到 → 視為新場次，在本機建立一筆新 run；若 payload 有帶
          uid 就沿用同一個 uid（讓之後重複匯入這份檔案時仍能透過 uid 對上，
          而不是每次都建立新場次）。
    - 整個匯入包在單一交易內（H1）：任何一步失敗都整批回滾，不留下半套資料
      （例如「run 已建立、sighting 建立到一半失敗」的孤兒場次）。
    - REVIEW-4 M3：匯入完全不觸發位置重算的話，展品若在本機只有唯一候選
      這種原本一眼就能判斷的位置，匯入後也會永遠停在「待指派」（跨機匯入
      合併看統計正是主要使用情境，位置這個維度整片空白會很明顯）。這裡對
      所有「這次匯入實際寫入過至少一筆 sighting」的 run_id 呼叫一次
      ``resolve_run_locations``，且必須在同一個交易內完成（``commit=False``
      + 這裡統一 commit），否則重算本身的失敗會繞過上面的 rollback，
      破壞「匯入要嘛整批成功、要嘛整批不留痕跡」的保證。
    - 回傳合併結果統計：新增/略過的場次數與 sighting 數。
    """
    runs_in = payload.get("runs", [])

    existing_runs = db.list_runs(conn)
    uid_to_local_run: dict[str, dict[str, Any]] = {
        r["uid"]: r for r in existing_runs if r.get("uid")
    }
    legacy_key_to_local_run_id = {(r["started_at"], r["note"]): r["id"] for r in existing_runs}

    existing_uids = {s["uid"] for s in db.list_all_sightings(conn)}

    runs_created = 0
    runs_matched = 0
    sightings_created = 0
    sightings_skipped = 0
    touched_run_ids: set[int] = set()

    try:
        for run_in in runs_in:
            incoming_uid = run_in.get("uid")
            target_run_id = None

            if incoming_uid and incoming_uid in uid_to_local_run:
                target_run_id = uid_to_local_run[incoming_uid]["id"]
            elif not incoming_uid:
                legacy_key = (run_in.get("started_at"), run_in.get("note", ""))
                target_run_id = legacy_key_to_local_run_id.get(legacy_key)

            if target_run_id is None:
                new_run = db.create_run(
                    conn,
                    started_at=run_in.get("started_at"),
                    players=run_in.get("players", 1),
                    note=run_in.get("note", ""),
                    uid=incoming_uid,
                    primary_bonus_4x=bool(run_in.get("primary_bonus_4x", False)),
                    cutter_mode=run_in.get("cutter_mode"),
                    cutter_cost=int(run_in.get("cutter_cost", 0) or 0),
                    postal_van_enabled=bool(run_in.get("postal_van_enabled", False)),
                    postal_van_price=int(run_in.get("postal_van_price", 120000) or 0),
                    postal_van_price_confirmed=bool(
                        run_in.get("postal_van_price_confirmed", False)
                    ),
                    commit=False,
                )
                target_run_id = new_run["id"]
                if run_in.get("ended_at"):
                    db.end_run(conn, target_run_id, run_in["ended_at"], commit=False)
                update_fields: dict[str, Any] = {}
                if run_in.get("primary_name") is not None:
                    update_fields["primary_name"] = run_in["primary_name"]
                if run_in.get("primary_price") is not None:
                    update_fields["primary_price"] = int(run_in["primary_price"])
                if update_fields:
                    db.update_run(conn, target_run_id, commit=False, **update_fields)
                if incoming_uid:
                    uid_to_local_run[incoming_uid] = db.get_run(conn, target_run_id)
                legacy_key_to_local_run_id[(run_in.get("started_at"), run_in.get("note", ""))] = target_run_id
                runs_created += 1
            else:
                runs_matched += 1

            for s_in in run_in.get("sightings", []):
                uid = s_in["uid"]
                if uid in existing_uids:
                    sightings_skipped += 1
                    continue
                item_id, raw_text = _resolve_import_item(conn, s_in)
                location_id, location_presumed, location_source = _resolve_import_location(conn, s_in, item_id)
                db.create_sighting(
                    conn,
                    uid=uid,
                    run_id=target_run_id,
                    recorded_at=s_in.get("recorded_at", now_iso()),
                    item_id=item_id,
                    raw_text=raw_text,
                    price=int(s_in.get("price", 0) or 0),
                    is_requested=bool(s_in.get("is_requested", False)),
                    source=s_in.get("source", "manual"),
                    needs_review=bool(s_in.get("needs_review", False)),
                    # v4（MEDIUM-2）：review_reason 直接照單全收（不像
                    # has_shot 需要以本機檔案系統驗證，這個欄位純粹是文字
                    # 訊號，沒有跨機安全性疑慮）。
                    review_reason=s_in.get("review_reason"),
                    # L5：has_shot 刻意不從 s_in 讀——匯出格式本來就不含截圖
                    # 檔案本身（見「增補（截圖佐證）」#4：匯出/匯入不含圖片），
                    # 匯入端沒有對應的 data/shots/<uid>.jpg，一律以本機實際
                    # 檔案系統為準（也就是預設 False），不能讓匯入的旗標
                    # 說出「這筆有截圖佐證」這種本機其實不存在的謊。
                    location_id=location_id,
                    location_presumed=location_presumed,
                    location_source=location_source,
                    commit=False,
                )
                existing_uids.add(uid)
                sightings_created += 1
                touched_run_ids.add(target_run_id)

        for run_id in touched_run_ids:
            resolve_run_locations(conn, run_id, commit=False)
    except Exception:
        conn.rollback()
        raise

    conn.commit()

    return {
        "runs_created": runs_created,
        "runs_matched": runs_matched,
        "sightings_created": sightings_created,
        "sightings_skipped": sightings_skipped,
    }
