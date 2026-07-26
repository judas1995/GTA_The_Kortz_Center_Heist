"""RapidOCR（onnxruntime + PaddleOCR 中文模型）包裝：辨識一張 PIL Image。

增補（更換 OCR 主引擎）：這是**預設**的 OCR 引擎，取代原本的
``app/ocr/engine_windows.py``（Windows.Media.Ocr，現在是備援）。

換引擎的原因（實測數據，見 SPEC.md 檔尾「增補（更換 OCR 引擎）」）：使用者
實戰回報 720p 記不到東西，追查後根因是「遊戲用 720p 算圖、放大輸出到
1440p」，中文細筆畫被插值糊掉——這不是靠 Windows OCR 的多倍率/二值化救援
能解的，8 張真實 720p 截圖 Windows OCR 價格幾乎全錯，RapidOCR 全對。

增補（更換 rec 模型為 PP-OCRv6_rec_small）：RapidOCR 套件內建的 rec 模型是
``ch_PP-OCRv4_rec``，內嵌字典只有 6623 字——「滾、鐲、圓、項、蕩、鞦、韆、
嗎、蟬」這些常出現在展品名稱裡的繁體字**不在字典裡**，模型物理上就吐不出
這個字，遇到就直接截斷整段名稱（這正是先前一直漏配「淫蕩鞦韆六九號」
「看到我嗎」「螳螂捕蟬」「古董手鐲」等案例的根因，不是解析度或前處理參數
能調的問題）。改用 ``models/PP-OCRv6_rec_small.onnx``（字典 18708 字，繁體
字全收），實測端到端展品命中率從 25/30 提升到 29/30（見 SPEC.md 增補章節
「PP-OCRv6」小節的完整對照數據），且推論反而更快（0.65s -> 0.53s，small
版比 v4 的模型更輕量）。**det（偵測）模型維持 RapidOCR 內建的預設
``ch_PP-OCRv4_det``**——已實測過換成 PP-OCRv6 的 det_small 命中率反而略降
（29/30 -> 28/30），只換 rec 模型是實測後的最佳組合。模型檔案直接放進
``models/`` 隨 repo 分發（``app/config.get_models_dir()`` 解析路徑，開發
模式與 PyInstaller frozen 模式都適用），不是執行期下載。

跟 ``engine_windows.py`` 的兩個關鍵差異：

1. **不需要語言包**：RapidOCR 把中文辨識模型（ONNX 格式）直接打包在
   ``rapidocr_onnxruntime`` 這個 pip 套件裡，不依賴作業系統的語言與地區
   設定，``is_ocr_available()`` 只需要確認 onnxruntime 能不能在這台機器上
   建立推論 session（極少數太舊、沒有 AVX 指令集的 CPU 可能失敗）。
2. **座標形狀不同**：Windows OCR 回傳「每個字各自的 bounding box」；
   RapidOCR 回傳「每一行文字一個四點多邊形 + 整行文字」，沒有逐字座標。
   ``parser.py`` 既有的黃色偵測 / 佐證截圖 bbox / 名稱切出三個功能都是照著
   「word 有自己的 x/y/w/h」這個假設寫的，為了不用改 parser 一行邏輯，這裡
   把每一行的四點框**依字元數等分**成一串合成的 ``OcrWord``（見
   ``_line_to_ocr_line``）——中日韓文字本身近似等寬，這個近似在實測（黃色
   偵測、裁圖 bbox、名稱切出，見交付報告）下完全夠用；等分不改變行的
   最外框（第一個字的左緣＝整行左緣、最後一個字的右緣＝整行右緣、
   上下緣對所有字都相同＝整行的上下緣），所以 bbox 計算的結果與逐字量測
   完全一致，只有黃色偵測的取樣點位置是近似值。

RapidOCR 本身的推論是同步、CPU 密集的呼叫（實測單次 0.3~0.7s，依機器而
定），``recognize_async`` 用 ``run_in_executor`` 丟到 threadpool 執行，
避免佔住呼叫端的 event loop（watcher 有自己專屬的 event loop，但
``app/api.py`` 的「測試 OCR」端點跟 uvicorn 共用主 event loop，同步呼叫
0.3~0.7s 會讓其他請求全部卡住）。

RapidOCR 實例只初始化一次並重用（實測 init ~0.5s），用 lock 序列化實際的
推論呼叫——onnxruntime 的 session.run 本身通常可以並行呼叫，但這裡只有
「watcher 背景執行緒」與「使用者手動點『測試 OCR』」兩個呼叫端，幾乎不會
真的同時發生，用一把鎖把「共用同一個底層 session」這件事的正確性直接鎖死，
比依賴 onnxruntime 文件保證的執行緒安全細節更省心。
"""
from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path
from typing import Optional

from PIL import Image

from app import config
from app.ocr.parser import OcrLine, OcrResult, OcrWord

logger = logging.getLogger(__name__)

# 增補（更換 rec 模型為 PP-OCRv6）：模型檔名，實際路徑由 config.get_models_dir()
# 解析（開發模式指向專案根目錄的 models/，frozen 模式指向
# sys._MEIPASS/models，見 build.spec 的 datas 設定與其 assert）。只換 rec、
# det 沿用 rapidocr_onnxruntime 套件內建的 ch_PP-OCRv4_det（見模組頂端說明：
# 實測換 det 也換成 v6 命中率反而略降）。
_REC_MODEL_FILENAME = "PP-OCRv6_rec_small.onnx"


def _rec_model_path() -> Path:
    return config.get_models_dir() / _REC_MODEL_FILENAME


__all__ = [
    "OcrWord",
    "OcrLine",
    "OcrResult",
    "is_ocr_available",
    "rec_dict_size",
    "recognize",
    "recognize_async",
    "resolution_warning",
]

# 極小的擷取區域（例如使用者在校準頁框錯、只框到幾個像素）— RapidOCR 自己
# 的偵測模型設定 min_height=30，比這個更矮的圖幾乎不可能偵測到任何文字。
# 這跟 Windows OCR 的 resolution_warning（720p 就會全滅）語意完全不同：
# 實測 RapidOCR 在真實 720p（甚至把裁切圖再等比縮小一半，模擬螢幕原生
# 720p）都能正確讀出名稱與價格（見交付報告），不需要因為解析度低就警告
# 使用者。這裡只保留一個「明顯不合理」的下限，防呆用。
_MIN_USABLE_HEIGHT = 60

_ENGINE = None
# L1（Opus 5 review 第五輪）：原本只有一把鎖，同時當「初始化鎖」與「推論
# 序列化鎖」兩種用途——實測沒有死鎖（兩者不會巢狀互相等待），但會讓
# 「測試 OCR」在 watcher 背景執行緒連續輪詢時被迫等一次完整推論（實測延遲
# 0.42~0.75s）。拆成兩把鎖：_INIT_LOCK 只在建立/快取引擎實例時短暫持有，
# _INFER_LOCK 只在真正呼叫 onnxruntime 推論時持有，兩者職責分離、互不
# 影響（初始化只會發生一次，之後每次呼叫都只需要拿 _INFER_LOCK）。
_INIT_LOCK = threading.Lock()
_INFER_LOCK = threading.Lock()

# L2：建立失敗時快取住失敗結果——沒有這個快取，每次呼叫 is_ocr_available()
# 或 recognize() 都會重新嘗試 _create_engine()（重新 import + 建立 onnxruntime
# session），對「這台機器就是不支援」的情況（太舊、沒有 AVX）這是白工，
# 且會讓每次呼叫的延遲跟著初始化失敗的成本一起放大。快取失敗的例外本身，
# 之後直接重新丟出，不再重試建立。
_ENGINE_INIT_ERROR: Optional[Exception] = None

_INSTALL_HINT = (
    "RapidOCR（onnxruntime）引擎初始化失敗，這台機器的 CPU 可能不支援 "
    "onnxruntime 需要的指令集（例如較舊機型缺少 AVX），或是 PP-OCRv6 模型檔"
    "（models/PP-OCRv6_rec_small.onnx）遺失/未正確打包。"
    "可以到「設定」頁把 OCR 引擎切換為「Windows 內建 OCR」（需要繁體中文"
    "語言包）當作備援，或確認 rapidocr-onnxruntime / onnxruntime 是否正確安裝。"
)


def _create_engine():
    """實際建立 RapidOCR 實例（會用到 onnxruntime），失敗時丟出例外。

    明確傳 ``rec_model_path`` 指向 PP-OCRv6_rec_small.onnx，取代套件內建的
    ``ch_PP-OCRv4_rec``（見模組頂端「更換 rec 模型」說明）。刻意**不**在這裡
    做「找不到就退回套件內建模型」這種 fallback——找不到就是打包/安裝有
    問題，應該讓 ``is_ocr_available()`` 明確回報失敗，而不是靜默換一顆字典
    小很多的模型、讓人以為換模型生效了但其實命中率沒有真的提升（build.spec
    另外用 assert 在打包階段就擋掉「模型沒收進 exe」這種情況）。
    """
    from rapidocr_onnxruntime import RapidOCR

    model_path = _rec_model_path()
    if not model_path.exists():
        raise FileNotFoundError(
            f"找不到 PP-OCRv6 rec 模型檔案：{model_path}。"
            "開發模式下應該在專案根目錄的 models/PP-OCRv6_rec_small.onnx；"
            "打包成 exe 時應該由 build.spec 的 datas 收進去（見其中的 assert，"
            "收不到會讓 build 直接失敗，不會打出一份用回舊模型的 exe）。"
        )
    return RapidOCR(rec_model_path=str(model_path))


def _get_engine():
    global _ENGINE, _ENGINE_INIT_ERROR
    if _ENGINE is not None:
        return _ENGINE
    if _ENGINE_INIT_ERROR is not None:
        raise _ENGINE_INIT_ERROR
    with _INIT_LOCK:
        if _ENGINE is None and _ENGINE_INIT_ERROR is None:
            try:
                _ENGINE = _create_engine()
            except Exception as exc:  # noqa: BLE001 - L2：快取失敗結果，見上方說明
                _ENGINE_INIT_ERROR = exc
    if _ENGINE is not None:
        return _ENGINE
    raise _ENGINE_INIT_ERROR  # type: ignore[misc]


def rec_dict_size() -> Optional[int]:
    """診斷用：回傳目前已初始化引擎的 rec 字典字數（含 ``blank``/空白兩個
    特殊 token）。這是打包驗收時「exe 裡實際載入的是哪一顆 rec 模型」最直接
    的訊號——``models/PP-OCRv6_rec_small.onnx`` 的字典是 18710（18708 字 +
    blank + 空白），RapidOCR 套件內建、換引擎前用的 ``ch_PP-OCRv4_rec`` 只有
    6625（6623 字 + blank + 空白），差距夠大，比對照 onnx 檔案大小更可靠
    （onnx 檔案可能被 PyInstaller 額外處理過）。引擎尚未成功初始化，或版本
    更新後底層物件結構改變導致存取失敗（純診斷用途，不該影響主流程）時
    回傳 ``None``。"""
    if _ENGINE is None:
        return None
    try:
        return len(_ENGINE.text_rec.postprocess_op.character)
    except Exception:  # noqa: BLE001 - 純診斷用途
        return None


def is_ocr_available() -> tuple[bool, str]:
    """啟動時檢查：回傳 (可用與否, 說明訊息)。

    成功時的訊息附上 rec 字典字數（見 ``rec_dict_size()``）：這個數字在
    「PP-OCRv6（18710)」與「套件內建 v4（6625）」之間差距夠大，讓使用者/
    打包驗收都能不靠看程式碼就確認目前實際載入的是哪一顆 rec 模型
    （``GET /api/ocr/status`` 會把這則訊息原樣回傳）。"""
    try:
        _get_engine()
        dict_size = rec_dict_size()
        dict_note = f"，rec 字典 {dict_size} 字" if dict_size is not None else ""
        return True, f"OCR 引擎就緒（RapidOCR / onnxruntime，PP-OCRv6 rec 模型{dict_note}，不需要語言包）"
    except Exception as exc:  # noqa: BLE001 - 任何初始化失敗都視為「不可用」
        return False, f"{_INSTALL_HINT}（詳細錯誤：{exc}）"


def resolution_warning(image: Image.Image) -> Optional[str]:
    """RapidOCR 對低解析度擷取圖的容忍度遠高於 Windows OCR（見模組頂端說明），
    這裡只防呆「明顯框錯、幾乎不可能有文字」的極端情況，不是「解析度偏低」
    警告。"""
    if image.height >= _MIN_USABLE_HEIGHT and image.width >= _MIN_USABLE_HEIGHT:
        return None
    return (
        "擷取區域過小（{}x{} 像素），可能是校準頁框選範圍有誤，"
        "OCR 幾乎不可能讀到任何文字。請重新框選 OCR 擷取區域。".format(
            image.width, image.height
        )
    )


def _line_to_ocr_line(box: list[list[float]], text: str) -> Optional[OcrLine]:
    """把 RapidOCR 一行的四點多邊形 + 文字，轉成 parser 既有邏輯需要的
    ``OcrLine``（依字元數等分出合成的逐字 ``OcrWord``）。

    ``box``：``[[x0,y0],[x1,y1],[x2,y2],[x3,y3]]``（PaddleOCR 慣例：左上→
    右上→右下→左下），實測遊戲畫面文字是水平的，這裡不處理旋轉，一律取
    四點的外接矩形（``min``/``max``），對水平文字等同精確值。

    空字串（理論上不會發生，防禦性處理）回傳 None，呼叫端略過。
    """
    if not text:
        return None
    xs = [p[0] for p in box]
    ys = [p[1] for p in box]
    left, right = min(xs), max(xs)
    top, bottom = min(ys), max(ys)
    height = max(0.0, bottom - top)
    width = max(0.0, right - left)
    n = len(text)
    char_w = width / n if n else 0.0

    words: list[OcrWord] = []
    for i, ch in enumerate(text):
        words.append(
            OcrWord(text=ch, x=left + i * char_w, y=top, w=char_w, h=height)
        )
    return OcrLine(text=text, words=words)


def _recognize_sync(image: Image.Image) -> OcrResult:
    import numpy as np

    ocr = _get_engine()
    arr = np.array(image.convert("RGB"))

    with _INFER_LOCK:
        raw_result, _elapse = ocr(arr)

    lines: list[OcrLine] = []
    if raw_result:
        for box, text, _score in raw_result:
            line = _line_to_ocr_line(box, text)
            if line is not None:
                lines.append(line)

    # 依 word 的 y 座標由上到下排序，確保堆疊的多條通知順序穩定（RapidOCR
    # 一般也是依閱讀順序回傳，這裡是保險，與 engine_windows.py 的做法一致）。
    lines.sort(key=lambda l: (l.words[0].y if l.words else 0.0))
    return OcrResult(lines=lines)


async def recognize_async(image: Image.Image) -> OcrResult:
    """對一張 PIL Image 執行 OCR（async，丟到 threadpool 執行避免卡住呼叫端
    的 event loop——RapidOCR 推論是同步、CPU 密集的呼叫）。"""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _recognize_sync, image)


def recognize(image: Image.Image) -> OcrResult:
    """同步介面（給 scripts/test_ocr_images.py、一般腳本使用）。"""
    return _recognize_sync(image)
