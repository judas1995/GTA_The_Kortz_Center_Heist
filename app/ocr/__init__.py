"""OCR 管線：截圖（capture）→ 辨識（engine）→ 解析（parser）→ 輪詢送出（watcher）。

給整合工程師（main.py）用的對外介面都重新匯出在這裡：

    from app.ocr import is_ocr_available, start_watcher, stop_watcher

- ``is_ocr_available(engine_name=None) -> tuple[bool, str]``：啟動時檢查
  目前選用的 OCR 引擎是否可用；回傳 ``(False, 中文說明)`` 時可直接把說明
  顯示給使用者。增補（更換 OCR 主引擎）：預設引擎是 RapidOCR，不需要語言
  套件；``engine_name="windows"`` 時才需要檢查繁體中文 Windows OCR 語言
  套件（見 ``app/ocr/engine_windows.py``，現在是備援路徑）。
- ``start_watcher(port, base_dir=None)`` / ``stop_watcher(timeout=5.0)``：
  背景輪詢迴圈的啟動/停止（見 ``app/ocr/watcher.py`` docstring）。
"""
from __future__ import annotations

from app.ocr.engine import (
    DEFAULT_ENGINE,
    VALID_ENGINES,
    is_ocr_available,
    recognize,
    recognize_async,
    resolution_warning,
)
from app.ocr.parser import OcrLine, OcrResult, OcrWord, parse_notifications
from app.ocr.watcher import (
    is_watcher_paused,
    pause_watcher,
    resume_watcher,
    start_watcher,
    stop_watcher,
)

__all__ = [
    "is_ocr_available",
    "recognize",
    "recognize_async",
    # L5（Opus 5 review 第五輪）：resolution_warning 原本沒有從
    # app.ocr.engine 重新匯出到這裡（雖然 app/api.py 直接 import
    # app.ocr.engine 繞過了這個問題，所以功能上一直能動，但這個套件
    # 對外介面的文件——見模組頂端 docstring——理應完整）。
    "resolution_warning",
    "DEFAULT_ENGINE",
    "VALID_ENGINES",
    "OcrLine",
    "OcrResult",
    "OcrWord",
    "parse_notifications",
    "start_watcher",
    "stop_watcher",
    "pause_watcher",
    "resume_watcher",
    "is_watcher_paused",
]
