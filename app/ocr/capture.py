"""用 mss 依「螢幕比例座標」截取畫面指定區域，回傳 PIL Image。

比例座標格式（與 ``app/config.py`` 的 ``ocr_region`` / ``app/models.py`` 的
``OcrRegion`` 一致）：``{"x": 0~1, "y": 0~1, "w": 0~1, "h": 0~1}``，皆相對於
螢幕（或指定 monitor）的寬高。
"""
from __future__ import annotations

import threading
from typing import Any

import mss
from PIL import Image

# L12：mss.mss() 每次呼叫都會重新列舉顯示器、建立底層擷取物件，輪詢迴圈每秒
# 呼叫好幾次時是不必要的浪費。mss 的 sct 物件不是執行緒安全的，所以用
# thread-local 快取——同一條執行緒重複呼叫時重用同一個 sct 實例，不同執行緒
# （例如 watcher 的背景執行緒 vs API request 的 threadpool 執行緒）仍各自持有
#自己的實例，不會共用底層 handle。
_thread_local = threading.local()


def _get_sct() -> mss.mss:
    sct = getattr(_thread_local, "sct", None)
    if sct is None:
        sct = mss.mss()
        _thread_local.sct = sct
    return sct


def list_monitors() -> list[dict[str, Any]]:
    """列出可用的螢幕（M7：多螢幕玩家選擇要監看哪一個）。

    mss 慣例：index 0 是「所有螢幕合併」的虛擬區域，不是實體螢幕，這裡略過；
    回傳從 1 開始的實體螢幕清單。
    """
    sct = _get_sct()
    monitors = sct.monitors
    result = []
    for idx in range(1, len(monitors)):
        mon = monitors[idx]
        result.append({
            "index": idx,
            "left": mon["left"],
            "top": mon["top"],
            "width": mon["width"],
            "height": mon["height"],
        })
    return result


def capture_region(region: dict[str, Any], monitor_index: int = 1) -> Image.Image:
    """截取 ``monitor_index`` 號螢幕（mss 慣例：0 = 所有螢幕合併、1 = 主螢幕、
    2.. = 其他螢幕）裡，比例座標 ``region`` 指定的區域，回傳 RGB 的 PIL Image。

    座標會被 clamp 到螢幕範圍內，寬高至少為 1px，避免比例設定有誤時
    直接丟例外中斷輪詢迴圈。
    """
    sct = _get_sct()
    monitors = sct.monitors
    idx = monitor_index if 0 <= monitor_index < len(monitors) else 1
    mon = monitors[idx]

    x = min(max(region.get("x", 0.0), 0.0), 1.0)
    y = min(max(region.get("y", 0.0), 0.0), 1.0)
    w = min(max(region.get("w", 0.0), 0.0), 1.0 - x)
    h = min(max(region.get("h", 0.0), 0.0), 1.0 - y)

    left = mon["left"] + int(x * mon["width"])
    top = mon["top"] + int(y * mon["height"])
    width = max(1, int(w * mon["width"]))
    height = max(1, int(h * mon["height"]))

    box = {"left": left, "top": top, "width": width, "height": height}
    shot = sct.grab(box)
    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def capture_full_monitor(monitor_index: int = 1) -> Image.Image:
    """截取整個 ``monitor_index`` 號螢幕（預設主螢幕），回傳 RGB 的 PIL Image。

    給校準頁「重新框選」用：抓一張全螢幕截圖後，前端在上面框選 OCR 擷取
    區域，再換算成比例座標存回 ``ocr_region``。
    """
    sct = _get_sct()
    monitors = sct.monitors
    idx = monitor_index if 0 <= monitor_index < len(monitors) else 1
    mon = monitors[idx]
    shot = sct.grab(mon)
    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
