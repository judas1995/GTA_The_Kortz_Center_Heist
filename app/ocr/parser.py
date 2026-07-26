"""純函式解析模組：把 OCR 結果（行 + word bounding box）轉成通知列表。

不依賴 winsdk / mss，只依賴 dataclass 與（可選的）PIL Image 做顏色取樣，
所以可以完全用手工 fixture 做單元測試，不需要真的跑一次 OCR。

輸入資料模型（``OcrLine`` / ``OcrWord``）刻意設計得很簡單：
- ``OcrWord``：一個 OCR 詞（Windows OCR 對中文通常一字一詞），
  帶像素座標 x/y/w/h（相對於送進 OCR 的那張裁切圖）。
- ``OcrLine``：一行文字，``text`` 是該行所有 word 依序串接（不含任何
  分隔空白），``words`` 是對應的 word 列表。

解析規則見 SPEC.md §3.2、以及交接需求裡的「解析規則（parser.py）」。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

try:  # Pillow 是既有 requirements 的一部分（新增），這裡只用到型別/像素存取
    from PIL import Image
except ImportError:  # pragma: no cover - 理論上不會發生，requirements 已包含 pillow
    Image = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# 資料模型
# ---------------------------------------------------------------------------

@dataclass
class OcrWord:
    """一個 OCR 詞：文字 + 在來源圖片上的像素座標（左上角 x,y + 寬高 w,h）。"""

    text: str
    x: float
    y: float
    w: float
    h: float


@dataclass
class OcrLine:
    """一行 OCR 文字：``text`` 為該行所有 word 依序串接（不含空白）。"""

    text: str
    words: list[OcrWord] = field(default_factory=list)


@dataclass
class OcrResult:
    """OCR 整體輸出：多行文字（依畫面由上到下排序）。"""

    lines: list[OcrLine] = field(default_factory=list)

    @property
    def full_text(self) -> str:
        return "\n".join(line.text for line in self.lines)


@dataclass
class ParsedNotification:
    name: str
    price: Optional[int]
    is_primary: bool
    is_requested: bool
    # 增補（截圖佐證）：這則通知在送進 OCR 的裁切圖上的像素範圍（涵蓋錨點行 +
    # 名稱續行 + 價格行的所有 word），供 watcher 從原始裁切圖裁出這筆通知
    # 各自的小截圖存證。沒有任何 word（理論上不會發生，防禦性處理）時為 None。
    bbox: Optional[dict[str, float]] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "price": self.price,
            "is_primary": self.is_primary,
            "is_requested": self.is_requested,
            "bbox": self.bbox,
        }


# ---------------------------------------------------------------------------
# 錨點 / 價格行偵測（寬鬆比對，容忍 OCR 誤字）
# ---------------------------------------------------------------------------

# 「主要目標」/「次要目標」錨點：允許中間插入 0~2 個雜訊字元（OCR 誤字/雜訊），
# 也允許「要」被漏辨識（例如「次目標」）。不要求比對「您偵察了」四字本身
# ——那四個字經常有錯字，我們只需要辨識出「（主|次）...目...標」這個關鍵片段
# 就足以判斷這是不是一則偵察通知，以及是主要還是次要目標。
#
# 增補（換 RapidOCR 引擎）：RapidOCR 用簡體中文模型，實測會把「標」直接
# 輸出成簡體「标」（見 app/services.py normalize_text 上方的簡繁換算說明），
# 這裡的錨點本身也要跟著容忍簡體變體，否則整條通知在進入模糊比對之前就先
# 被 parser 丟棄了。
_ANCHOR_RE = re.compile(r"(?P<kind>主|次).{0,2}目.{0,2}[標标]")

# 低解析度救援（實戰回報：720p 完全記不到東西）。螢幕越小，HUD 文字的像素
# 高度越小（1440p 約 26px、720p 只剩約 13px），Windows OCR 會開始整字漏辨識
# ——實測 720p 最常漏掉的正是錨點結尾的「標」字（讀成「您債察了次要目：古手」），
# 上面那個一定要有「標」的正則因此完全比不到，整條通知被丟掉。
#
# 放寬成「有（主|次）…目，且同一行另外看得到『您偵察了』的痕跡」：
# 「偵察」兩字同樣常被誤判（債/貞/偵 × 察/蔡/查），所以只要求其中任一字元
# 命中即可。單獨的「次要目」不會觸發（例如遊戲其他 HUD 文字裡的「次要目的」），
# 必須搭配偵察前綴，誤判風險很低。
#
# 增補（換 RapidOCR 引擎）：實測 RapidOCR 會把「偵」讀成形近的「值」（例如
# 「您值察了次要目標：」），也可能輸出「偵」的正式簡體字「侦」——兩者都加進
# 容忍字集，跟既有的 Windows OCR 誤字容忍（債/貞/禎/楨）並列，不特別區分
# 「OCR 誤讀」與「簡繁差異」，反正都是同一件事：這個字元不可靠，只要有像
# 是「偵」的東西出現就承認前綴成立。
_ANCHOR_LOOSE_RE = re.compile(r"(?P<kind>主|次).{0,2}目")
_RECON_PREFIX_RE = re.compile(r"[偵債貞禎楨值侦][察蔡查詧]|您[偵債貞值侦]|[偵債貞值侦]察")


def _match_anchor(text: str):
    """比對通知錨點：優先用嚴格版；比不到時才在「同一行有偵察前綴」的前提下
    放寬（低解析度下「標」字常被整個漏掉，見上方說明）。"""
    match = _ANCHOR_RE.search(text)
    if match is not None:
        return match
    if _RECON_PREFIX_RE.search(text):
        return _ANCHOR_LOOSE_RE.search(text)
    return None

# 價格行：一行裡同時出現「價」或「值」其中一字，以及至少一段連續數字。
# 不要求「元」一定要辨識正確（有時最後一字會被裁掉/誤判），只用「價/值 + 數字」
# 就足以判斷這是價格行，數字本身用「行內所有數字字元」重組，天然容忍
# OCR 在數字間插入空白或逗號（千分位）。
_PRICE_HINT_RE = re.compile(r"[價值]")
_DIGITS_RE = re.compile(r"\d")

# 名稱延續行的雜訊過濾：至少要包含一個中日韓表意文字，才會被當成名稱延續行
# （避免把小地圖上的數字、圖示旁的雜訊文字誤接到名稱後面）。
_HAS_CJK_RE = re.compile(r"[㐀-鿿豈-﫿]")

# 錨點文字之後、名稱正式開始之前的純標點/空白（容忍全形/半形冒號、句號等
# OCR 常見誤判的分隔符號）。
_LEADING_PUNCT_RE = re.compile(r"^[\s:：.。,，·・、']+")


def _is_price_line(text: str) -> bool:
    return bool(_PRICE_HINT_RE.search(text)) and bool(_DIGITS_RE.search(text))


def _extract_price(text: str) -> Optional[int]:
    digits = "".join(_DIGITS_RE.findall(text))
    if not digits:
        return None
    try:
        return int(digits)
    except ValueError:  # pragma: no cover - digits 全為 \d，理論上不會失敗
        return None


def _looks_like_name_fragment(text: str) -> bool:
    """判斷一行文字是否「像」是名稱延續行（而不是小地圖等雜訊）。"""
    if not text.strip():
        return False
    if _is_price_line(text):
        return False
    if _match_anchor(text):
        return False
    return bool(_HAS_CJK_RE.search(text))


def _char_offset_to_word_index(words: list[OcrWord], offset: int) -> int:
    """把字元偏移量（在 ``''.join(w.text for w in words)`` 座標系裡）換算成
    word 的索引：回傳第一個「起始位置 >= offset」的 word index。"""
    pos = 0
    for i, w in enumerate(words):
        if pos >= offset:
            return i
        pos += len(w.text)
    return len(words)


def _strip_leading_punct_words(words: list[OcrWord]) -> list[OcrWord]:
    out = list(words)
    while out:
        joined = out[0].text
        if _LEADING_PUNCT_RE.match(joined) and len(joined.strip(":：.。,，·・、' \t")) == 0:
            out = out[1:]
            continue
        break
    return out


# ---------------------------------------------------------------------------
# 黃色（買家指定貨物）偵測
# ---------------------------------------------------------------------------

# 依 example_5.jpg 的「銘記永生（紫水晶）」實測校調：
# 金黃色字樣本 (R,G,B) 大致落在 R:190~225 / G:170~205 / B:115~140，
# 白色字樣本則幾乎是灰階（R≈G≈B，彼此差距 <10）。
# 用「R 與 B 的差距」「G 與 B 的差距」判斷即可穩定分辨，不需要卡絕對亮度
# （因為截圖亮度、壓縮雜訊都可能讓白字整體偏暗或偏亮）。
GOLD_R_MINUS_B_MIN = 30
GOLD_G_MINUS_B_MIN = 15


def _is_gold_rgb(rgb: tuple[int, int, int]) -> bool:
    r, g, b = rgb
    return (r - b) >= GOLD_R_MINUS_B_MIN and (g - b) >= GOLD_G_MINUS_B_MIN


def _sample_word_rgb(image: "Image.Image", word: OcrWord) -> Optional[tuple[int, int, int]]:
    """在一個 word 的中心點附近取樣，回傳「該 patch 內最亮的幾個像素」的平均色。

    只取最亮的像素（字的筆畫/填色）而不是整個 patch 的平均，是因為 patch 內
    大部分像素其實是背景（半透明黑底），直接平均會被背景拉向灰黑色，
    稀釋掉金黃色的訊號。
    """
    if image is None:
        return None
    cx = int(word.x + word.w / 2)
    cy = int(word.y + word.h / 2)
    half = 3
    left = max(0, cx - half)
    top = max(0, cy - half)
    right = min(image.width, cx + half + 1)
    bottom = min(image.height, cy + half + 1)
    if right <= left or bottom <= top:
        return None
    patch = image.crop((left, top, right, bottom)).convert("RGB")
    pixels = list(patch.getdata())
    if not pixels:
        return None
    pixels.sort(key=lambda p: sum(p), reverse=True)
    top_n = pixels[: min(5, len(pixels))]
    r = sum(p[0] for p in top_n) // len(top_n)
    g = sum(p[1] for p in top_n) // len(top_n)
    b = sum(p[2] for p in top_n) // len(top_n)
    return (r, g, b)


def _classify_requested(image: Optional["Image.Image"], words: list[OcrWord]) -> bool:
    if image is None or not words:
        return False
    samples = []
    for w in words:
        rgb = _sample_word_rgb(image, w)
        if rgb is not None:
            samples.append(rgb)
    if not samples:
        return False
    gold_votes = sum(1 for rgb in samples if _is_gold_rgb(rgb))
    # 多數決：容忍個別字因為邊緣消鋸齒/裁切誤差而取樣失準。
    # L5：門檻改成 >= 60%（嚴格多數），避免「剛好一半金一半白」的平手
    # 情況被算成買家指定（舊版 ``* 2 >= len`` 在平手時也會判定為 True）。
    return gold_votes >= 0.6 * len(samples)


# ---------------------------------------------------------------------------
# 名稱合理性檢查（M10：擋掉 HUD 雜訊 / 小地圖文字被誤當成展品名稱）
# ---------------------------------------------------------------------------

# 名稱裡至少要出現這麼多個中日韓表意文字，才有可能是真正的展品名稱。
# 只要 1 個就夠：遊戲裡確實存在單字展品名（例如「滾！」），而錨點行
# （「您偵察了次要目標：」）本身已經是很強的訊號，純數字/斜線的 HUD 雜訊
# 另外由 _PURE_DIGIT_RE 擋掉。
_MIN_NAME_CJK_CHARS = 1

# 名稱整段只由數字、斜線、空白組成（例如小地圖座標「12/34」）時視為雜訊。
_PURE_DIGIT_RE = re.compile(r"^[\d/／\s]+$")


def _looks_like_valid_name(name: str) -> bool:
    if not name:
        return False
    if _PURE_DIGIT_RE.match(name):
        return False
    cjk_count = len(_HAS_CJK_RE.findall(name))
    return cjk_count >= _MIN_NAME_CJK_CHARS


# ---------------------------------------------------------------------------
# bbox（增補：截圖佐證——每則通知在裁切圖上的像素範圍）
# ---------------------------------------------------------------------------

def _bbox_from_words(words: list[OcrWord]) -> Optional[dict[str, float]]:
    """算出涵蓋所有 word 的緊密外框（不含任何 padding——padding 由裁圖端
    ``app/ocr/watcher.py`` 依需要另外加），格式 ``{left, top, right, bottom}``。"""
    if not words:
        return None
    left = min(w.x for w in words)
    top = min(w.y for w in words)
    right = max(w.x + w.w for w in words)
    bottom = max(w.y + w.h for w in words)
    return {"left": left, "top": top, "right": right, "bottom": bottom}


# MEDIUM-7：續行（名稱延續行或價格行）必須跟目前區塊「最後一行」在垂直
# 方向上相鄰，才允許併入 bbox_words——沒有這個限制的話，只要中間夾著一行
# 也「看起來像」名稱延續行（有 CJK 字元、不是價格行）的雜訊（例如畫面左下
# 小地圖上的中文街名/字幕），就會被整段吃進 bbox，讓裁出來的截圖暴衝到涵蓋
# 完全不相干的畫面區域。倍率抓 1.5 倍行高：真正的名稱換行/價格行在實測畫面
# 上跟前一行的間距通常遠小於一個行高，1.5 倍足夠寬鬆到不會誤傷合法續行，
# 又能擋掉相隔數百像素的雜訊。
_MAX_LINE_GAP_RATIO = 1.5


def _line_vspan(words: list[OcrWord]) -> tuple[float, float]:
    """回傳一組 word 的垂直範圍 (top, bottom)。"""
    return (min(w.y for w in words), max(w.y + w.h for w in words))


def _is_vertically_adjacent(current: dict[str, Any], words: list[OcrWord]) -> bool:
    """判斷 ``words``（下一個候選續行）是否跟目前區塊最後一行的位置足夠接近，
    值得併入同一則通知。``current`` 必須帶有 ``last_top``/``last_bottom``
    （區塊的錨點行、或目前為止最後一次被接受的續行的垂直範圍）。"""
    if not words:
        return False
    last_top = current.get("last_top")
    last_bottom = current.get("last_bottom")
    if last_top is None or last_bottom is None:
        return True  # 防禦性 fallback：理論上 anchor 行一定會設定這兩個值
    last_height = last_bottom - last_top
    if last_height <= 0:
        return True  # 防禦性 fallback：異常的行高資料，不因此誤擋合法續行
    line_top = min(w.y for w in words)
    return (line_top - last_bottom) <= _MAX_LINE_GAP_RATIO * last_height


# ---------------------------------------------------------------------------
# 主解析函式
# ---------------------------------------------------------------------------

def parse_notifications(
    result: OcrResult, image: Optional["Image.Image"] = None
) -> list[dict[str, Any]]:
    """把一次 OCR 結果解析成通知列表。

    ``image``：產生這次 OCR 結果的原始（裁切後）截圖，用於黃色偵測的像素
    取樣；純邏輯測試（fixture 沒有真的圖片）時可省略，此時 ``is_requested``
    一律為 ``False``。

    回傳：``[{name, price, is_primary, is_requested, bbox}, ...]``，依畫面出現
    順序（由上到下）排列。``bbox`` 是這則通知在（送進本函式的）裁切圖上的
    緊密像素外框 ``{left, top, right, bottom}``（涵蓋錨點行＋名稱續行＋
    價格行的所有 word），供 watcher 裁出這筆通知各自的小截圖存證；理論上
    只要 ``name`` 非空就一定有 word、bbox 不會是 None。
    """
    lines = sorted(
        result.lines,
        key=lambda line: (line.words[0].y if line.words else 0.0),
    )

    notifications: list[ParsedNotification] = []
    current: Optional[dict[str, Any]] = None  # kind, name_parts, price, color_words

    def finalize() -> None:
        nonlocal current
        if current is None:
            return
        name = "".join(current["name_parts"]).strip()
        if name and _looks_like_valid_name(name):
            is_requested = _classify_requested(image, current["color_words"])
            notifications.append(
                ParsedNotification(
                    name=name,
                    price=current["price"],
                    is_primary=(current["kind"] == "primary"),
                    is_requested=is_requested,
                    bbox=_bbox_from_words(current["bbox_words"]),
                )
            )
        current = None

    for line in lines:
        text = line.text

        anchor_match = _match_anchor(text)
        if anchor_match:
            finalize()
            kind = "primary" if anchor_match.group("kind") == "主" else "secondary"
            word_idx = _char_offset_to_word_index(line.words, anchor_match.end())
            remaining_words = _strip_leading_punct_words(line.words[word_idx:])
            name_part = "".join(w.text for w in remaining_words)
            anchor_top, anchor_bottom = _line_vspan(line.words) if line.words else (0.0, 0.0)
            current = {
                "kind": kind,
                "name_parts": [name_part] if name_part else [],
                "price": None,
                "color_words": list(remaining_words),
                # 增補（截圖佐證）：bbox 涵蓋「整個錨點行」（含「您偵察了…目標：」
                # 本身），不只是名稱部分——這樣裁出來的小圖才會完整包含這行
                # 通知，而不是只框住名稱那幾個字。
                "bbox_words": list(line.words),
                # MEDIUM-7：記錄「目前為止最後一行」的垂直範圍，供後續續行/
                # 價格行判斷是否跟這一行足夠接近（見 _is_vertically_adjacent）。
                "last_top": anchor_top,
                "last_bottom": anchor_bottom,
            }
            continue

        if (
            current is not None
            and current["price"] is None
            and _is_price_line(text)
            and _is_vertically_adjacent(current, line.words)
        ):
            current["price"] = _extract_price(text)
            current["bbox_words"].extend(line.words)
            if line.words:
                current["last_top"], current["last_bottom"] = _line_vspan(line.words)
            continue

        if (
            current is not None
            and current["price"] is None
            and _looks_like_name_fragment(text)
            and _is_vertically_adjacent(current, line.words)
        ):
            current["name_parts"].append(text)
            current["color_words"].extend(line.words)
            current["bbox_words"].extend(line.words)
            if line.words:
                current["last_top"], current["last_bottom"] = _line_vspan(line.words)
            continue

        # 其他情況（區塊尚未開始、區塊已因價格行結束、或雜訊行跟目前區塊
        # 距離太遠）：視為雜訊，忽略（雜訊行不會被併入 bbox_words，不會把
        # 小地圖等雜訊也框進截圖裡）。

    finalize()
    return [n.to_dict() for n in notifications]
