"""OCR 引擎 dispatcher：依 ``ocr_engine`` 設定值在 RapidOCR（預設）與
Windows 內建 OCR（備援）之間切換，呼叫端（``app/ocr/watcher.py``、
``app/api.py``、``main.py``、``scripts/test_ocr_images.py``）一律呼叫這個
模組的函式，不直接碰 ``engine_rapid`` / ``engine_windows``。

增補（更換 OCR 主引擎）：原本這個檔案本身就是 Windows.Media.Ocr 的包裝，
現在拆成三個模組：

- ``engine_rapid.py``：RapidOCR（onnxruntime + PaddleOCR 中文模型），
  **預設**引擎，不需要語言包，且對放大輸出的低解析度畫面（720p 算圖放大到
  1440p 輸出）辨識效果遠優於 Windows OCR（見 SPEC.md 增補章節的實測數據）。
- ``engine_windows.py``：原本的 Windows.Media.Ocr 實作（多倍率／二值化
  救援／正規化倍率邏輯完全保留），現在是**備援**——某些機器（太舊、沒有
  AVX 指令集的 CPU）onnxruntime 可能起不來，這時候使用者可以在設定頁切回
  這個引擎（需要繁體中文 Windows OCR 語言包）。
- ``engine.py``（這個檔案）：純粹依 ``engine_name`` 參數轉發呼叫，不含任何
  OCR 邏輯本身。

``engine_name`` 的決定權在呼叫端：跟現有 ``ocr_region``/``monitor_index``
一樣的慣例（呼叫端自己 ``config.load_settings()`` 讀出目前設定值，再把
需要的欄位當參數傳下來），這裡不會偷偷去讀 settings.json——維持
``app/ocr`` 這個套件內部各模組單純、好單獨測試的特性。``engine_name`` 為
``None`` 或不合法值時一律退回 ``DEFAULT_ENGINE``（"rapidocr"）。
"""
from __future__ import annotations

import asyncio
from typing import Optional

from PIL import Image

from app.ocr import engine_rapid, engine_windows
from app.ocr.parser import OcrLine, OcrResult, OcrWord

__all__ = [
    "OcrWord",
    "OcrLine",
    "OcrResult",
    "DEFAULT_ENGINE",
    "VALID_ENGINES",
    "is_ocr_available",
    "recognize",
    "recognize_async",
    "resolution_warning",
]

DEFAULT_ENGINE = "rapidocr"
VALID_ENGINES = ("rapidocr", "windows")


def _resolve_engine(engine_name: Optional[str]) -> str:
    if engine_name in VALID_ENGINES:
        return engine_name
    return DEFAULT_ENGINE


def _backend(engine_name: Optional[str]):
    return engine_windows if _resolve_engine(engine_name) == "windows" else engine_rapid


def is_ocr_available(engine_name: Optional[str] = None) -> tuple[bool, str]:
    """啟動時檢查目前選用的引擎是否可用：回傳 (可用與否, 說明訊息)。"""
    return _backend(engine_name).is_ocr_available()


async def recognize_async(image: Image.Image, engine_name: Optional[str] = None) -> OcrResult:
    """對一張 PIL Image 執行 OCR（async，可在既有 event loop 裡直接 await）。

    ``engine_name``：``"rapidocr"``（預設，不傳也是這個）或 ``"windows"``；
    呼叫端應傳入目前 settings 的 ``ocr_engine`` 值。
    """
    return await _backend(engine_name).recognize_async(image)


def recognize(image: Image.Image, engine_name: Optional[str] = None) -> OcrResult:
    """同步介面（給 scripts / 測試用）。"""
    backend = _backend(engine_name)
    if hasattr(backend, "recognize"):
        return backend.recognize(image)
    return asyncio.run(backend.recognize_async(image))  # pragma: no cover - 保底


def resolution_warning(image: Image.Image, engine_name: Optional[str] = None) -> Optional[str]:
    """裁切圖是否太小、值得提醒使用者。兩個引擎的門檻語意不同（見
    ``engine_rapid.resolution_warning`` / ``engine_windows.resolution_warning``
    各自的說明），依目前選用的引擎轉發。"""
    return _backend(engine_name).resolution_warning(image)
