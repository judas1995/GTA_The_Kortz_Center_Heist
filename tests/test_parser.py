"""app/ocr/parser.py 的純邏輯測試：全部用手工 fixture 組出 OcrResult，
不需要真的跑 Windows OCR，也不需要 winsdk。

fixture 的 word 切分方式刻意模仿實際 Windows OCR 對繁中文字的行為
（實測結果：中文字/標點各自一個 word，連續數字合併成一個 word），
見 ``_make_line`` 內的 ``_TOKEN_RE``。
"""
from __future__ import annotations

import re

from PIL import Image

from app.ocr.parser import OcrLine, OcrResult, OcrWord, parse_notifications

_TOKEN_RE = re.compile(r"\d+|.")


def _make_line(text: str, y: float, x0: float = 124.0, char_w: float = 20.0, gap: float = 2.0) -> OcrLine:
    """把一行文字轉成 OcrLine，數字連續字元合併成一個 word，其餘每字一個 word。"""
    words: list[OcrWord] = []
    x = x0
    for tok in _TOKEN_RE.findall(text):
        w = char_w if len(tok) == 1 else char_w * len(tok) * 0.6
        words.append(OcrWord(text=tok, x=x, y=y, w=w, h=char_w))
        x += w + gap
    return OcrLine(text=text, words=words)


def _result(*lines: OcrLine) -> OcrResult:
    return OcrResult(lines=list(lines))


def _bbox_of(*lines: OcrLine) -> dict:
    """算出這些行（各行的所有 word）合起來的緊密外框——用來組出測試的期望值，
    獨立於 ``app/ocr/parser.py`` 的實作（只是單純的 min/max 幾何計算，跟
    production code 用的是同一個「顯而易見」的定義，不是在偷懶重用實作）。"""
    words = [w for line in lines for w in line.words]
    left = min(w.x for w in words)
    top = min(w.y for w in words)
    right = max(w.x + w.w for w in words)
    bottom = max(w.y + w.h for w in words)
    return {"left": left, "top": top, "right": right, "bottom": bottom}


# ---------------------------------------------------------------------------
# 基本情境：單一次要目標，名稱不換行
# ---------------------------------------------------------------------------

def test_single_secondary_no_wrap():
    line1 = _make_line("您偵察了次要目標:女公爵", y=0)
    line2 = _make_line("價值:107500元", y=30)
    result = _result(line1, line2)
    out = parse_notifications(result)
    assert out == [
        {
            "name": "女公爵", "price": 107500, "is_primary": False, "is_requested": False,
            "bbox": _bbox_of(line1, line2),
        }
    ]


# ---------------------------------------------------------------------------
# 名稱換行拼接
# ---------------------------------------------------------------------------

def test_secondary_name_wraps_to_next_line():
    line1 = _make_line("您偵察了次要目標:裝飾用科", y=0)
    line2 = _make_line("卡爾彩蛋", y=30)
    line3 = _make_line("價值:54000元", y=60)
    result = _result(line1, line2, line3)
    out = parse_notifications(result)
    assert out == [
        {
            "name": "裝飾用科卡爾彩蛋", "price": 54000, "is_primary": False, "is_requested": False,
            "bbox": _bbox_of(line1, line2, line3),
        }
    ]


def test_secondary_name_entirely_on_next_line_when_anchor_colon_misread_as_period():
    """實測 Windows OCR 有時會把「：」誤判成「.」，且名稱完全放不進錨點那一行時
    整個名稱只會出現在下一行（錨點行只剩「您偵察了次要目標.」）。"""
    line1 = _make_line("您偵察了次要目標.", y=0)
    line2 = _make_line("拜占庭圓耳環", y=30)
    line3 = _make_line("價值:33000元", y=60)
    result = _result(line1, line2, line3)
    out = parse_notifications(result)
    assert out == [
        {
            "name": "拜占庭圓耳環", "price": 33000, "is_primary": False, "is_requested": False,
            "bbox": _bbox_of(line1, line2, line3),
        }
    ]


# ---------------------------------------------------------------------------
# 多條堆疊（最多實測 3 條）
# ---------------------------------------------------------------------------

def test_three_stacked_secondary_notifications():
    line1 = _make_line("您偵察了次要目標:古董手鐲", y=0)
    line2 = _make_line("價值:33000元", y=30)
    line3 = _make_line("您偵察了次要目標:裝飾藝術", y=60)
    line4 = _make_line("風格戒指", y=90)
    line5 = _make_line("價值:34000元", y=120)
    line6 = _make_line("您偵察了次要目標:古董戒指", y=150)
    line7 = _make_line("價值:31000元", y=180)
    result = _result(line1, line2, line3, line4, line5, line6, line7)
    out = parse_notifications(result)
    assert out == [
        {
            "name": "古董手鐲", "price": 33000, "is_primary": False, "is_requested": False,
            "bbox": _bbox_of(line1, line2),
        },
        {
            "name": "裝飾藝術風格戒指", "price": 34000, "is_primary": False, "is_requested": False,
            "bbox": _bbox_of(line3, line4, line5),
        },
        {
            "name": "古董戒指", "price": 31000, "is_primary": False, "is_requested": False,
            "bbox": _bbox_of(line6, line7),
        },
    ]


# ---------------------------------------------------------------------------
# 主要目標：沒有價值行，名稱可能換行
# ---------------------------------------------------------------------------

def test_primary_target_has_no_price_and_name_may_wrap():
    line1 = _make_line("您偵察了次要目標:螳螂捕蟬", y=0)
    line2 = _make_line("價值:92500元", y=30)
    line3 = _make_line("您偵察了主要目標:最後的放", y=60)
    line4 = _make_line("縱", y=90)
    result = _result(line1, line2, line3, line4)
    out = parse_notifications(result)
    assert out == [
        {
            "name": "螳螂捕蟬", "price": 92500, "is_primary": False, "is_requested": False,
            "bbox": _bbox_of(line1, line2),
        },
        {
            "name": "最後的放縱", "price": None, "is_primary": True, "is_requested": False,
            "bbox": _bbox_of(line3, line4),
        },
    ]


def test_lone_primary_target_no_secondary():
    line1 = _make_line("您偵察了主要目標:最後的放縱", y=0)
    result = _result(line1)
    out = parse_notifications(result)
    assert out == [
        {
            "name": "最後的放縱", "price": None, "is_primary": True, "is_requested": False,
            "bbox": _bbox_of(line1),
        }
    ]


# ---------------------------------------------------------------------------
# 容錯：「您偵察了」四字誤判 / 錨點中間夾雜雜訊字元 / 冒號誤判
# ---------------------------------------------------------------------------

def test_anchor_tolerates_typo_in_recon_prefix():
    # 「您偵察了」被 OCR 成錯字（您偵蔡3），但「次要目標」本身清楚可辨。
    line1 = _make_line("您偵蔡3次要目標:看到我嗎", y=0)
    line2 = _make_line("價值:120000元", y=30)
    result = _result(line1, line2)
    out = parse_notifications(result)
    assert out == [
        {
            "name": "看到我嗎", "price": 120000, "is_primary": False, "is_requested": False,
            "bbox": _bbox_of(line1, line2),
        }
    ]


def test_anchor_tolerates_noise_char_between_type_and_keyword():
    # 「次要」與「目標」之間夾了一個雜訊字元。
    result = _result(
        _make_line("您偵察了次要X目標:女公爵", y=0),
        _make_line("價值:107500元", y=30),
    )
    out = parse_notifications(result)
    assert out[0]["name"] == "女公爵"
    assert out[0]["price"] == 107500


# ---------------------------------------------------------------------------
# 價格：容忍插入空白 / 逗號千分位
# ---------------------------------------------------------------------------

def test_price_tolerates_inserted_spaces_and_commas():
    result = _result(
        _make_line("您偵察了次要目標:女公爵", y=0),
        _make_line("價值: 52 000 元", y=30),
    )
    out = parse_notifications(result)
    assert out[0]["price"] == 52000

    result2 = _result(
        _make_line("您偵察了次要目標:女公爵", y=0),
        _make_line("價值:52,000元", y=30),
    )
    out2 = parse_notifications(result2)
    assert out2[0]["price"] == 52000


# ---------------------------------------------------------------------------
# 雜訊行（例如小地圖數字）不應被誤當成名稱延續
# ---------------------------------------------------------------------------

def test_noise_line_between_anchor_and_price_is_ignored():
    line1 = _make_line("您偵察了次要目標:女公爵", y=0)
    noise = _make_line("23", y=15)  # 小地圖上的雜訊數字，混進裁切區域
    line2 = _make_line("價值:107500元", y=30)
    result = _result(line1, noise, line2)
    out = parse_notifications(result)
    assert out == [
        {
            "name": "女公爵", "price": 107500, "is_primary": False, "is_requested": False,
            # 雜訊行不應該被併入 bbox（不然截圖會多裁到小地圖雜訊那一塊）。
            "bbox": _bbox_of(line1, line2),
        }
    ]


def test_lines_outside_any_block_are_ignored():
    line1 = _make_line("您偵察了次要目標:女公爵", y=0)
    line2 = _make_line("價值:107500元", y=30)
    result = _result(
        _make_line("雜訊文字在最前面", y=-30),
        line1,
        line2,
        _make_line("N", y=60),  # 小地圖羅盤符號
    )
    out = parse_notifications(result)
    assert out == [
        {
            "name": "女公爵", "price": 107500, "is_primary": False, "is_requested": False,
            "bbox": _bbox_of(line1, line2),
        }
    ]


def test_single_cjk_char_name_is_accepted():
    # 實際遊戲裡存在只有一個中文字的展品名（「滾！」，見 example_6.jpg）。
    # 名稱合理性檢查曾要求至少 2 個 CJK 字元，會把這種名稱整條丟掉。
    line1 = _make_line("您偵察了次要目標:滾!", y=0)
    line2 = _make_line("價值:120000元", y=30)
    result = _result(line1, line2)
    out = parse_notifications(result)
    assert out == [
        {
            "name": "滾!", "price": 120000, "is_primary": False, "is_requested": False,
            "bbox": _bbox_of(line1, line2),
        }
    ]


def test_pure_digit_name_is_still_rejected():
    # 放寬到 1 個 CJK 字元之後，純數字/斜線的 HUD 雜訊仍必須被擋掉。
    result = _result(
        _make_line("您偵察了次要目標:3/5", y=0),
        _make_line("價值:120000元", y=30),
    )
    assert parse_notifications(result) == []


def test_lines_are_reordered_by_y_regardless_of_input_order():
    # 刻意把行的輸入順序打亂，parser 應該依 y 座標重新排序後再解析。
    price_line = _make_line("價值:107500元", y=30)
    anchor_line = _make_line("您偵察了次要目標:女公爵", y=0)
    result = _result(price_line, anchor_line)
    out = parse_notifications(result)
    assert out == [
        {
            "name": "女公爵", "price": 107500, "is_primary": False, "is_requested": False,
            "bbox": _bbox_of(anchor_line, price_line),
        }
    ]


# ---------------------------------------------------------------------------
# 黃色（買家指定貨物）偵測：用合成圖片測試像素取樣邏輯
# ---------------------------------------------------------------------------

GOLD_RGB = (210, 190, 125)
WHITE_RGB = (225, 225, 222)
BG_RGB = (40, 40, 45)


def _make_synthetic_image(word_colors: dict[tuple[int, int], tuple[int, int, int]]) -> Image.Image:
    """建立一張背景為深色、指定座標附近塗上指定顏色小方塊的合成圖片。"""
    img = Image.new("RGB", (400, 100), BG_RGB)
    px = img.load()
    for (cx, cy), color in word_colors.items():
        for dx in range(-4, 5):
            for dy in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < img.width and 0 <= y < img.height:
                    px[x, y] = color
    return img


def test_requested_true_when_name_words_are_gold():
    line1 = _make_line("您偵察了次要目標:銘記永生", y=0, x0=0, char_w=20, gap=0)
    line2 = _make_line("價值:87500元", y=30, x0=0, char_w=20, gap=0)
    result = _result(line1, line2)

    # 找出「銘記永生」四個字的 word（在 line1 的最後 4 個 word）
    name_words = line1.words[-4:]
    colors = {(int(w.x + w.w / 2), int(w.y + w.h / 2)): GOLD_RGB for w in name_words}
    img = _make_synthetic_image(colors)

    out = parse_notifications(result, image=img)
    assert out == [
        {
            "name": "銘記永生", "price": 87500, "is_primary": False, "is_requested": True,
            "bbox": _bbox_of(line1, line2),
        }
    ]


def test_requested_false_when_name_words_are_white():
    line1 = _make_line("您偵察了次要目標:女公爵", y=0, x0=0, char_w=20, gap=0)
    line2 = _make_line("價值:107500元", y=30, x0=0, char_w=20, gap=0)
    result = _result(line1, line2)

    name_words = line1.words[-2:]
    colors = {(int(w.x + w.w / 2), int(w.y + w.h / 2)): WHITE_RGB for w in name_words}
    img = _make_synthetic_image(colors)

    out = parse_notifications(result, image=img)
    assert out == [
        {
            "name": "女公爵", "price": 107500, "is_primary": False, "is_requested": False,
            "bbox": _bbox_of(line1, line2),
        }
    ]


def test_requested_defaults_false_without_image():
    result = _result(
        _make_line("您偵察了次要目標:女公爵", y=0),
        _make_line("價值:107500元", y=30),
    )
    out = parse_notifications(result, image=None)
    assert out[0]["is_requested"] is False


# ---------------------------------------------------------------------------
# bbox（增補：截圖佐證）—— 用手算的座標釘住定義本身，不只是跟 _bbox_of 對照
# ---------------------------------------------------------------------------

def test_bbox_is_tight_rectangle_covering_anchor_and_price_lines():
    line1 = _make_line("您偵察了次要目標:女公爵", y=100, x0=124.0, char_w=20.0, gap=2.0)
    line2 = _make_line("價值:107500元", y=130, x0=124.0, char_w=20.0, gap=2.0)
    result = _result(line1, line2)
    out = parse_notifications(result)
    bbox = out[0]["bbox"]

    all_words = line1.words + line2.words
    assert bbox == {
        "left": min(w.x for w in all_words),
        "top": min(w.y for w in all_words),
        "right": max(w.x + w.w for w in all_words),
        "bottom": max(w.y + w.h for w in all_words),
    }
    # top/bottom 精確等於錨點行的 y、價格行的 y+h（char_w=20），沒有被任何
    # 不存在的雜訊行意外拉高/拉低。
    assert bbox["top"] == 100
    assert bbox["bottom"] == 130 + 20.0


def test_bbox_excludes_noise_line_pixels():
    """雜訊行（例如小地圖數字）即使夾在錨點行跟價格行之間，也不應該被算進
    bbox——否則裁出來的截圖會多包含小地圖的一角。"""
    line1 = _make_line("您偵察了次要目標:女公爵", y=0)
    noise = _make_line("999999", y=500)  # y 座標刻意拉得很遠，若被誤算進 bbox 會很明顯
    line2 = _make_line("價值:107500元", y=30)
    result = _result(line1, noise, line2)
    out = parse_notifications(result)
    bbox = out[0]["bbox"]
    assert bbox["bottom"] < 500  # 雜訊行的 y=500 完全沒有污染 bbox


def test_bbox_none_impossible_when_name_present_but_defensive_helper_handles_empty():
    """防禦性測試：_bbox_from_words 對空 word 列表要回傳 None（正常解析路徑
    不會走到這裡，因為只要有 name 就一定有 word，但這裡直接測這個小函式的
    邊界行為）。"""
    from app.ocr.parser import _bbox_from_words

    assert _bbox_from_words([]) is None


# ---------------------------------------------------------------------------
# MEDIUM-7：續行必須跟區塊最後一行垂直相鄰才併入 bbox（避免遠距離雜訊行
# 讓裁圖暴衝到不相干的畫面區域，例如左下小地圖上的中文街名/字幕）
# ---------------------------------------------------------------------------

def test_distant_cjk_noise_between_anchor_and_price_is_not_merged_into_bbox():
    """複現 review 的合成情境：錨點 y=100 / 有 CJK 字元但完全無關的雜訊行
    y=600（例如小地圖街名字幕）/ 價格 y=700。雜訊行本身會通過舊版
    ``_looks_like_name_fragment`` 的粗略判斷（有 CJK、不是價格行），但跟
    錨點的垂直距離遠超過合理行高，不應該被併入名稱或 bbox；價格行本身
    距離錨點也一樣遠，同樣不該被當成這則通知的價格行——寧可 price 是
    None（未比對到，等使用者手動補），也不能讓 bbox 暴衝到涵蓋 600 多
    px 的不相干畫面。"""
    line1 = _make_line("您偵察了次要目標:女公爵", y=100)
    noise = _make_line("小地圖上的街道字幕", y=600)
    line2 = _make_line("價值:107500元", y=700)
    result = _result(line1, noise, line2)
    out = parse_notifications(result)

    assert len(out) == 1
    notif = out[0]
    assert notif["name"] == "女公爵"  # 雜訊沒有被併入名稱
    assert notif["price"] is None  # 價格行離錨點太遠，不算同一則通知的價格
    bbox = notif["bbox"]
    assert bbox["top"] == 100
    assert bbox["bottom"] < 200  # 沒有暴衝到 600/700


def test_normal_continuation_line_still_merged_into_bbox():
    """回歸：正常的名稱續行（緊接在錨點行下一行的距離）必須繼續被併入
    bbox/名稱——新增的垂直鄰接檢查不能誤傷合法的換行案例。"""
    line1 = _make_line("您偵察了次要目標:裝飾用科", y=0)
    line2 = _make_line("卡爾彩蛋", y=30)
    line3 = _make_line("價值:54000元", y=60)
    result = _result(line1, line2, line3)
    out = parse_notifications(result)

    assert len(out) == 1
    assert out[0]["name"] == "裝飾用科卡爾彩蛋"
    assert out[0]["price"] == 54000
    all_words = line1.words + line2.words + line3.words
    assert out[0]["bbox"] == {
        "left": min(w.x for w in all_words),
        "top": min(w.y for w in all_words),
        "right": max(w.x + w.w for w in all_words),
        "bottom": max(w.y + w.h for w in all_words),
    }


# ---------------------------------------------------------------------------
# 低解析度：錨點的「標」字被漏辨識時仍要能解析（實戰回報 720p 完全記不到）
# ---------------------------------------------------------------------------

def test_anchor_tolerates_missing_last_char_when_recon_prefix_present():
    """720p 實測 OCR 會把「您偵察了次要目標：」讀成「您債察了次要目：」——
    結尾的「標」整個被吃掉。嚴格錨點比不到，整條通知就被丟掉（0 筆）。
    只要同一行還看得到「偵察」的痕跡，就放寬成不強制要求「標」。"""
    result = _result(
        _make_line("您債察了次要目:古董手鐲", y=0),
        _make_line("價值:33000元", y=30),
    )
    out = parse_notifications(result)
    assert len(out) == 1
    assert out[0]["name"] == "古董手鐲"
    assert out[0]["price"] == 33000
    assert out[0]["is_primary"] is False


def test_loose_anchor_still_distinguishes_primary_from_secondary():
    result = _result(_make_line("您債察了主要目:最後的放縱", y=0))
    out = parse_notifications(result)
    assert len(out) == 1
    assert out[0]["is_primary"] is True


def test_loose_anchor_requires_recon_prefix_to_avoid_false_positives():
    """沒有「偵察」前綴時不可放寬——避免遊戲其他 HUD 文字（例如任務提示裡的
    「次要目的」）被誤判成一則偵察通知。"""
    result = _result(
        _make_line("次要目的:前往柯茲中心", y=0),
        _make_line("價值:33000元", y=30),
    )
    assert parse_notifications(result) == []


# ---------------------------------------------------------------------------
# 增補（更換 OCR 引擎）：RapidOCR 用簡體中文模型，錨點常見的簡體變體
# （「標」->「标」、「偵」被誤讀成形近的「值」）必須跟既有的 Windows OCR
# 誤字容忍（債/貞/禎/楨）一樣被接受，否則整條通知在進 parser 這關就被丟棄，
# 後面的簡繁模糊比對（app/services.py）完全沒有機會發揮作用。
# ---------------------------------------------------------------------------

def test_anchor_accepts_simplified_biao_character():
    """實測 RapidOCR 有時會把「標」直接輸出成簡體「标」（其餘字元不受影響）。"""
    result = _result(
        _make_line("您偵察了次要目标:女公爵", y=0),
        _make_line("價值:107500元", y=30),
    )
    out = parse_notifications(result)
    assert len(out) == 1
    assert out[0]["name"] == "女公爵"
    assert out[0]["price"] == 107500
    assert out[0]["is_primary"] is False


def test_anchor_accepts_zhen_misread_as_zhi_in_recon_prefix():
    """實測 RapidOCR 會把「偵」讀成形近的「值」（您值察了次要目標：），
    「目標」本身清楚可辨時，嚴格錨點正則其實不需要靠 recon 前綴就能比中
    （它只看「次...目...標」），這裡驗證這個常見的實際輸出整條可以正確解析。"""
    result = _result(
        _make_line("您值察了次要目標:古董戒指", y=0),
        _make_line("價值:31000元", y=30),
    )
    out = parse_notifications(result)
    assert len(out) == 1
    assert out[0]["name"] == "古董戒指"
    assert out[0]["price"] == 31000


def test_loose_anchor_accepts_simplified_zhen_or_zhi_when_biao_missing():
    """低解析度救援情境（「標」整個被吃掉）疊加簡體/誤讀變體：只要同一行
    看得到「偵/值/侦 + 察」的痕跡，就放寬成不強制要求「標」——涵蓋「值察」
    （偵被誤讀成值）與「侦察」（偵的正式簡體）兩種實際可能輸出。"""
    result_zhi = _result(
        _make_line("您值察了次要目:古董手鐲", y=0),
        _make_line("價值:33000元", y=30),
    )
    out_zhi = parse_notifications(result_zhi)
    assert len(out_zhi) == 1
    assert out_zhi[0]["name"] == "古董手鐲"

    result_zhen = _result(
        _make_line("您侦察了次要目:古董手鐲", y=0),
        _make_line("價值:33000元", y=30),
    )
    out_zhen = parse_notifications(result_zhen)
    assert len(out_zhen) == 1
    assert out_zhen[0]["name"] == "古董手鐲"
