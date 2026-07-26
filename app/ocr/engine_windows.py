"""winsdk 包裝：用 Windows.Media.Ocr（繁體中文）辨識一張 PIL Image。

增補（更換 OCR 主引擎為 RapidOCR）：這個模組**不再是預設引擎**，改為
``app/ocr/engine_rapid.py`` 讀不到可用 onnxruntime、或使用者在設定頁手動
切回「Windows 內建 OCR」時的**備援路徑**——保留完整的多倍率／二值化救援／
正規化倍率邏輯（一行都沒刪），因為有些機器（太舊的 CPU 沒有 AVX 指令集）
onnxruntime 可能根本起不來，這時候這個模組是唯一還能動的 OCR。對外介面與
呼叫端的用法完全沒變，只是現在由 ``app/ocr/engine.py`` 的 dispatcher 依
settings 的 ``ocr_engine`` 欄位決定要不要呼叫這裡。

對外只暴露：
- ``is_ocr_available() -> tuple[bool, str]``：啟動時檢查用。
- ``recognize(image) -> OcrResult``：同步介面（scripts / 測試用）。
- ``recognize_async(image) -> OcrResult``：async 介面（watcher 的事件迴圈用，
  避免在已經在跑的 event loop 裡呼叫 ``asyncio.run`` 出錯）。

``OcrWord`` / ``OcrLine`` / ``OcrResult`` 三個資料類別定義在 ``app.ocr.parser``
（parser 是純邏輯模組，不依賴 winsdk），這裡直接重新匯出方便使用。

winsdk 只在 Windows 上可用，所以所有 ``import winsdk...`` 都刻意寫在函式內部
（lazy import）：模組本身在非 Windows 或沒裝 winsdk 的環境下依然可以被 import
（例如跑 ``tests/test_parser.py`` 時不需要 winsdk），只有真的呼叫
``is_ocr_available()`` / ``recognize()`` 時才會需要 winsdk。
"""
from __future__ import annotations

import asyncio
import io
import logging
import threading
import re
from typing import Optional

from PIL import Image

from app.ocr.parser import OcrLine, OcrResult, OcrWord

logger = logging.getLogger(__name__)

__all__ = [
    "OcrWord",
    "OcrLine",
    "OcrResult",
    "is_ocr_available",
    "recognize",
    "recognize_async",
    # L5（Opus 5 review 第五輪）：resolution_warning 原本沒被列在 __all__
    # 裡（雖然靠 app/ocr/engine.py 用 getattr 式的屬性存取仍然能動，但
    # `from app.ocr.engine_windows import *` 或工具檢查 __all__ 完整性時
    # 會被誤以為這不是對外介面的一部分）。
    "resolution_warning",
]

# 依序嘗試的語言標籤：zh-Hant 在本機（Win10 中文環境）已驗證可直接
# ``try_create_from_language`` 成功；zh-TW / zh-Hant-TW 是常見的等價寫法，
# 留著當保險（不同 Windows 版本對語言標籤的正規化行為可能略有差異）。
CANDIDATE_LANGUAGE_TAGS = ("zh-Hant", "zh-TW", "zh-Hant-TW")

# 送進 Windows OCR 前先把裁切圖放大：遊戲通知文字字級偏小，放大後辨識率
# 明顯提升（見 scripts/test_ocr_images.py 的驗證結果）。
#
# **倍率必須跟著解析度走，不能寫死**（實戰回報：720p 完全記不到東西）。
# GTA 的 HUD 文字高度與螢幕解析度成正比：2560x1440 約 26px、1280x720 只剩
# 約 13px，遠低於 Windows OCR 的辨識下限。原本固定 1x/2x 是在 1440p 上調出來
# 的，換到 720p 等於整組倍率少了一級——實測 8 張樣本圖在 720p 是 0/8 全滅
# （1080p 8/8、1440p 8/8）。
#
# 修法：先把裁切圖**正規化**到固定的工作高度（= 1440p + 預設區域時的裁切
# 高度），再在正規化後的基礎上套用原本的「試兩種倍率、取字數多的」啟發式。
# 這樣不論螢幕是 720p 還是 4K，Windows OCR 看到的字都是同樣大小，
# 送進 OCR 的影像尺寸（以及運算成本）也維持固定，不會因為高解析度而變慢。
NORMALIZE_TARGET_HEIGHT = 748

# 正規化倍率的上下限。上限避免使用者用校準頁框出很小的區域時，倍率暴衝成
# 十幾倍（影像面積是平方成長，會拖垮輪詢）；下限允許 4K 這類高解析度**縮小**
# 到參考尺寸——文字本來就夠大，縮小反而省時間。
NORMALIZE_FACTOR_MIN = 0.5
NORMALIZE_FACTOR_MAX = 4.0

# 在正規化後的基礎上額外再放大一級（沿用原本「1x 與 2x 取字數多者」的做法：
# 有些字放大後才辨識得出來，有些字反而在小尺寸才讀得到）。
UPSCALE_FACTOR = 2

# 低對比畫面的救援策略（實測 example_6.jpg：通知框疊在明亮白牆前，框底色被
# 襯亮、白字對比度極低，1x/2x 都只讀得出殘缺數字）。只有在「畫面上明顯有東西
# （數字或「價/值」字樣）卻讀不到錨點」時才會啟動，正常畫面與沒有通知的閒置
# 畫面完全不受影響（實測閒置畫格 OCR 回傳 0 字，不會誤觸發）。
#
# 兩段式，由便宜到昂貴：
#   1. 二值化後再跑一次 2x —— 把半透明框底壓黑、白字留白，實測 ~0.12s
#      （比原圖還快，因為二值圖 OCR 省事）。
#   2. 仍讀不到錨點才放大到 3x —— 實測 ~0.5~0.8s，是最後手段。
CONTRAST_BINARIZE_THRESHOLD = 170
ESCALATE_UPSCALE_FACTOR = 3

# 與 parser 的錨點判斷保持一致（這裡只用來決定「要不要再試一次」，
# 真正的解析仍由 parser 負責）。
_ANCHOR_HINT_RE = re.compile(r"(主|次).{0,2}目.{0,2}標")
# 數字或「價/值」＝畫面上有東西，只是沒讀出錨點。
_CONTENT_HINT_RE = re.compile(r"[\d價值]")

_ENGINE = None  # 快取住的 OcrEngine 實例（跨呼叫重用，避免重複初始化）
_ENGINE_LABEL: Optional[str] = None

# WinRT 的 OcrEngine 不能被多個執行緒同時使用——實測（三個執行緒各辨識 4 次）
# 會有三分之一的呼叫丟 OSError [WinError -2147467260]「操作已中止」。
#
# 這在「背景監看 watcher（自己的執行緒＋自己的 event loop）」與「API 端點
# （uvicorn 的 event loop）」同時要 OCR 時就是常態：校準頁按下「測試 OCR」
# 大約一半機率回 500。REVIEW-5 把「_get_engine 沒有鎖」列為 LOW-3、判斷
# 「備援路徑、影響很小」而延後——但同一輪的 HIGH-3 修法把 watcher 改成
# 無條件啟動之後，並行使用就從例外變成常態，這個判斷因此失效。
#
# _INIT_LOCK：保護「建立並快取引擎」這段（double-checked locking），
#             避免兩個執行緒同時初始化、或讀到 label 還沒寫好的中間狀態。
# _INFER_LOCK：序列化「整段辨識」。注意它是 threading.Lock 而不是
#             asyncio.Lock——兩個呼叫端分屬**不同的 event loop**
#             （watcher 自己起一個），asyncio.Lock 只在單一 loop 內有效，
#             擋不住跨 loop 的並行。
_INIT_LOCK = threading.Lock()
_INFER_LOCK = threading.Lock()

_INSTALL_HINT = (
    "找不到可用的繁體中文 Windows OCR 語言套件。"
    "請至「設定 > 時間與語言 > 語言與地區」，新增或編輯「中文（繁體，台灣）」，"
    "並確認勾選了「，OCR」選用功能已安裝，然後重新啟動本工具。"
)


def _create_engine():
    """實際建立 OcrEngine（會用到 winsdk），失敗時丟出例外，訊息可直接顯示給使用者。"""
    from winsdk.windows.globalization import Language
    from winsdk.windows.media.ocr import OcrEngine

    last_error: Optional[Exception] = None
    for tag in CANDIDATE_LANGUAGE_TAGS:
        try:
            lang = Language(tag)
        except Exception as exc:  # noqa: BLE001 - 語言標籤本身無效就跳過
            last_error = exc
            continue
        try:
            if not OcrEngine.is_language_supported(lang):
                continue
            engine = OcrEngine.try_create_from_language(lang)
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            continue
        if engine is not None:
            return engine, lang.language_tag

    try:
        engine = OcrEngine.try_create_from_user_profile_languages()
    except Exception as exc:  # noqa: BLE001
        last_error = exc
        engine = None
    if engine is not None:
        return engine, "user-profile-languages"

    detail = f"（詳細錯誤：{last_error}）" if last_error else ""
    raise RuntimeError(_INSTALL_HINT + detail)


def _get_engine():
    global _ENGINE, _ENGINE_LABEL
    if _ENGINE is not None:
        return _ENGINE
    with _INIT_LOCK:
        # double-checked：可能在等鎖的期間已經被別的執行緒建好了。
        if _ENGINE is not None:
            return _ENGINE
        engine, label = _create_engine()
        _ENGINE_LABEL = label
        _ENGINE = engine  # 最後才發佈，確保看得到 _ENGINE 就一定看得到 label
        return _ENGINE


def is_ocr_available() -> tuple[bool, str]:
    """啟動時檢查：回傳 (可用與否, 說明訊息)。

    可用時訊息帶出實際命中的語言標籤，方便除錯；不可用時訊息是可以直接
    顯示給使用者看的中文安裝指引。
    """
    try:
        _get_engine()
        return True, f"OCR 引擎就緒（語言：{_ENGINE_LABEL}）"
    except Exception as exc:  # noqa: BLE001 - 任何初始化失敗都視為「不可用」
        return False, str(exc)


async def _pil_to_software_bitmap(image: Image.Image):
    from winsdk.windows.graphics.imaging import BitmapDecoder
    from winsdk.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="PNG")
    data = buf.getvalue()

    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream.get_output_stream_at(0))
    writer.write_bytes(bytearray(data))
    await writer.store_async()
    await writer.flush_async()
    stream.seek(0)

    decoder = await BitmapDecoder.create_async(stream)
    software_bitmap = await decoder.get_software_bitmap_async()
    return software_bitmap


async def _recognize_at_scale(ocr_engine, image: Image.Image, scale: float) -> OcrResult:
    # scale 允許是小數（見 _normalize_factor）：實際縮放後的整數尺寸跟要求的
    # 倍率會有捨入誤差，因此座標換算一律用「實際尺寸 / 原尺寸」推回去，
    # 而不是直接除以 scale——否則放大倍率越高、誤差越大，黃色偵測的取樣點
    # 與裁圖 bbox 都會跟著偏掉。
    if abs(scale - 1.0) < 1e-9:
        working = image
        eff_x = eff_y = 1.0
    else:
        new_w = max(1, round(image.width * scale))
        new_h = max(1, round(image.height * scale))
        working = image.resize((new_w, new_h), Image.LANCZOS)
        eff_x = new_w / image.width
        eff_y = new_h / image.height

    bitmap = await _pil_to_software_bitmap(working)
    ocr_result = await ocr_engine.recognize_async(bitmap)

    lines: list[OcrLine] = []
    for line in ocr_result.lines:
        words: list[OcrWord] = []
        for w in line.words:
            rect = w.bounding_rect
            words.append(
                OcrWord(
                    text=w.text,
                    x=float(rect.x) / eff_x,
                    y=float(rect.y) / eff_y,
                    w=float(rect.width) / eff_x,
                    h=float(rect.height) / eff_y,
                )
            )
        text = "".join(w.text for w in words)
        lines.append(OcrLine(text=text, words=words))

    # 依 word 的 y 座標由上到下排序，確保堆疊的多條通知順序穩定
    # （Windows OCR 一般本來就會依閱讀順序回傳，這裡是保險）。
    lines.sort(key=lambda l: (l.words[0].y if l.words else 0.0))
    return OcrResult(lines=lines)


def resolution_warning(image: Image.Image) -> Optional[str]:
    """裁切圖太小（＝遊戲解析度偏低）時回傳一句可以直接顯示給使用者的警告。

    實測（把 2560x1440 樣本圖等比縮到 1280x720 再跑完整管線）：1440p 與
    1080p 都能 8/8 正確解析，720p 則是**每一筆價格都讀錯**
    （52000→5208、107500→10758、33000→30…），名稱也殘缺到模糊比對過不了。
    這不是靠放大倍率能救的——13px 高的中文字本身就低於 Windows OCR 的
    可靠辨識下限。與其安靜地把錯誤價格寫進統計，不如明講。
    """
    if image.height >= NORMALIZE_TARGET_HEIGHT * 0.7:  # 約 1080p 以上
        return None
    return (
        "擷取區域偏小（{}x{} 像素），代表遊戲解析度偏低，OCR 很可能讀錯價格與名稱"
        "（實測 720p 的價格幾乎全錯）。建議把遊戲解析度調到 1080p 以上再做調查，"
        "或把記錄下來的每一筆都用佐證截圖人工核對。".format(image.width, image.height)
    )


def _normalize_factor(image: Image.Image) -> float:
    """把裁切圖正規化到 NORMALIZE_TARGET_HEIGHT 所需的倍率（夾在上下限內）。

    以「高度」為基準而不是寬度：通知是一行行往上堆疊的，決定辨識成敗的是
    **文字的像素高度**，而它跟裁切區高度成正比（區域是比例座標）。
    """
    if image.height <= 0:
        return 1.0
    factor = NORMALIZE_TARGET_HEIGHT / image.height
    return min(NORMALIZE_FACTOR_MAX, max(NORMALIZE_FACTOR_MIN, factor))


def _total_chars(result: OcrResult) -> int:
    return sum(len(line.text) for line in result.lines)


def _has_anchor(result: OcrResult) -> bool:
    """這次辨識結果裡有沒有「（主|次）…目…標」這種通知開頭。"""
    return any(_ANCHOR_HINT_RE.search(line.text) for line in result.lines)


def _has_content(result: OcrResult) -> bool:
    """畫面上看起來「有東西」（數字或價/值字樣）——用來區分「真的沒通知」
    與「有通知但沒讀好」。"""
    return any(_CONTENT_HINT_RE.search(line.text) for line in result.lines)


def _binarize(image: Image.Image, threshold: int) -> Image.Image:
    """灰階 + 硬閾值：把半透明通知框的底色壓成黑、白/金色文字留成白。

    幾何尺寸不變，所以 word 座標仍可直接對應原始裁切圖（parser 的黃色偵測
    是從原圖取樣，不受這裡影響）。
    """
    return image.convert("L").point(lambda p: 255 if p >= threshold else 0).convert("RGB")


async def _recognize_impl(image: Image.Image) -> OcrResult:
    """對一張 PIL Image 執行 OCR（async，可在既有 event loop 裡直接 await）。

    實測遊戲截圖的通知文字字級偏小（原始像素高度約 20px），Windows OCR
    偶爾會整字漏辨識——但漏的字、漏字的方向（原始尺寸 vs 放大後）並不固定：
    有些字放大 ``UPSCALE_FACTOR`` 倍後才辨識得出來，有些字反而在原始尺寸
    才辨識得出來、放大後整行消失。因此這裡兩種都跑一次，取「辨識出的總字數
    比較多」的那組結果（字數相同則優先採用放大後的結果）：這是一個簡單但
    實測有效的啟發式，多數情況下字數更多代表漏字更少。

    回傳的 word 座標一律對應「原始（未放大）裁切圖」的像素座標，跟 ``image``
    參數本身的座標系一致，呼叫端（parser 的顏色取樣）不需要處理縮放細節。

    代價：這會讓一次辨識變成兩次 OCR 呼叫（大約 2 倍時間），但因為裁切區域
    本來就很小，實測仍遠低於預設的 poll_interval（見交付報告的計時數據）。

    另外，當上面兩次都「看得到數字/價值字樣、卻讀不到通知錨點」時，代表這
    很可能是低對比畫面（通知框疊在明亮場景前），會再依序嘗試二值化 2x、
    3x 兩種救援（見 CONTRAST_BINARIZE_THRESHOLD 的說明）。這兩步只在該情況
    下才跑，正常畫面與沒有通知的閒置畫面維持原本的兩次呼叫成本。
    """
    ocr_engine = _get_engine()

    # 先算出「把這張裁切圖正規化到參考工作尺寸」的倍率，之後所有倍率都以它
    # 為基準——1440p 的預設區域正好是 1.0（行為與調校當時完全一致），720p
    # 會是 2.0，4K 則會縮小到 0.5。
    base = _normalize_factor(image)

    result_1x = await _recognize_at_scale(ocr_engine, image, base)
    if UPSCALE_FACTOR == 1:
        return result_1x

    result_upscaled = await _recognize_at_scale(ocr_engine, image, base * UPSCALE_FACTOR)

    best = result_upscaled if _total_chars(result_upscaled) >= _total_chars(result_1x) else result_1x

    # 讀得到內容卻讀不到錨點 → 低對比救援。字數嚴格變多才採用救援結果，
    # 平手時保留原圖的辨識結果（原圖的誤字通常比二值化後少）。
    if not _has_anchor(best) and _has_content(best):
        binarized = _binarize(image, CONTRAST_BINARIZE_THRESHOLD)
        result_bin = await _recognize_at_scale(ocr_engine, binarized, base * UPSCALE_FACTOR)
        if _total_chars(result_bin) > _total_chars(best):
            best = result_bin

        if not _has_anchor(best):
            result_big = await _recognize_at_scale(
                ocr_engine, image, base * ESCALATE_UPSCALE_FACTOR
            )
            if _total_chars(result_big) > _total_chars(best):
                best = result_big

    return best


def _recognize_locked(image: Image.Image) -> OcrResult:
    """在呼叫端的執行緒上「序列化地」跑完整段辨識。

    每次都用 ``asyncio.run`` 起一個全新的 event loop：WinRT 的 async 操作
    綁在建立它的 loop 上，共用 loop 反而容易出事，而這裡本來就被 _INFER_LOCK
    序列化，起一個短命 loop 的成本相對於 OCR 本身可忽略。
    """
    with _INFER_LOCK:
        return asyncio.run(_recognize_impl(image))


def recognize(image: Image.Image) -> OcrResult:
    """同步介面（給 scripts/test_ocr_images.py、一般腳本使用）。"""
    return _recognize_locked(image)


async def recognize_async(image: Image.Image) -> OcrResult:
    """async 介面：把整段辨識丟到 worker thread。

    不能直接在 coroutine 裡 ``with _INFER_LOCK``——那會在等鎖時卡住整個
    event loop（uvicorn 的 loop 一卡，所有 API 請求跟著停）。丟到
    executor 讓阻塞發生在 worker thread 上，事件迴圈保持可用。
    """
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _recognize_locked, image)
