"""輪詢主迴圈：截圖 → OCR → 解析 → 跨畫格去重 → 裁截圖佐證 → POST 後端 → 提示音。

對外介面（給整合工程師從 ``main.py`` 呼叫）：

- ``start_watcher(port, base_dir=None)``：啟動背景輪詢（獨立執行緒 + 專屬
  asyncio event loop，不需要呼叫端本身在跑 event loop，也不會佔用/干擾
  uvicorn 的 event loop）。重複呼叫是安全的（已在跑就略過並記 log）。
- ``stop_watcher(timeout=5.0)``：停止背景輪詢，等待執行緒收尾（exe 關閉時可呼叫，
  非必要——daemon thread 會隨行程結束自動終止）。

OCR / 截圖任一環節失敗都只記 log 並跳過這一畫格，不會讓迴圈掛掉。
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import threading
import time
from pathlib import Path
from typing import Any, Optional

import httpx
from PIL import Image

from app import config
from app.ocr import capture, engine
from app.ocr.parser import parse_notifications

logger = logging.getLogger(__name__)

__all__ = [
    "start_watcher",
    "stop_watcher",
    "pause_watcher",
    "resume_watcher",
    "is_watcher_paused",
]

# 通知持續可見期間只送一次；消失後要冷卻這麼多秒，才允許同一 key
# （name, price）再次送出，避免畫面閃爍/OCR 抖動造成重複記錄。
DEDUP_COOLDOWN_SECONDS = 8.0

# 增補（截圖佐證 / 放寬裁切範圍）：**不要**只裁 OCR 實際讀到的文字框。
#
# 實戰回報：有一筆被記成「0 元」（價格行 OCR 沒讀到），而佐證截圖也只有
# 小小一條——因為 bbox 是照「OCR 讀到的 word」算出來的，OCR 沒讀到的那行字
# 自然不在框內。結果最需要人眼複核的那一筆，佐證圖反而失去證據能力。
#
# 因此改成：
#   - 橫向一律取整條擷取寬度（通知框靠左對齊，右側可能有 OCR 漏掉的數字）。
#   - 縱向以偵測到的文字範圍為中心，上下各留 SHOT_CROP_VPAD_RATIO 的餘裕
#     （相對於擷取圖高度，才能跨解析度等比縮放），足以涵蓋整行漏讀的文字。
#   - 連 bbox 都沒有時，寧可存整張擷取圖，也不要沒有佐證。
# 代價是堆疊通知時會帶到上下鄰居的一部分，但自己那則會完整、置中呈現，
# 鄰居則是被切掉的——肉眼分得出來，而「看得到漏讀的字」重要得多。
SHOT_CROP_VPAD_RATIO = 0.075
SHOT_CROP_MIN_VPAD = 24

# JPEG 壓縮品質：85 是「肉眼複核夠用、檔案不會太大」的常見折衷值。
SHOT_JPEG_QUALITY = 85

# mss 慣例：monitor index 0 = 所有螢幕合併、1 = 主螢幕。實際監看哪一個螢幕
# 改由 settings 的 monitor_index 決定（M7：多螢幕玩家可在設定頁選擇），這裡
# 只保留一個找不到設定值時的預設。
DEFAULT_MONITOR_INDEX = 1

# 停止旗標的輪詢細緻度：sleep 拆成這麼小的區塊，讓 stop_watcher() 呼叫後
# 最多這麼多秒就能真正結束執行緒，而不用等到下一次完整 poll_interval。
_STOP_POLL_GRANULARITY = 0.2


class _WatcherState:
    thread: Optional[threading.Thread] = None
    stop_flag: Optional[threading.Event] = None


_state = _WatcherState()
_state_lock = threading.Lock()
# 預設暫停：只有 API 成功建立新場次後才恢復。這同時保證程式剛啟動、
# 尚未開場時不會浪費 CPU 擷取/辨識螢幕。
_pause_flag = threading.Event()
_pause_flag.set()


def pause_watcher() -> None:
    """暫停擷取與辨識；不終止背景執行緒，之後可以立即恢復。"""
    _pause_flag.set()


def resume_watcher() -> None:
    """恢復擷取與辨識。呼叫端應先確認已有進行中場次。"""
    _pause_flag.clear()


def is_watcher_paused() -> bool:
    return _pause_flag.is_set()


def _dedup_key(notification: dict[str, Any]) -> tuple[str, Optional[int]]:
    return (notification["name"], notification["price"])


def _play_sound_blocking() -> None:
    try:
        import winsound

        winsound.MessageBeep(winsound.MB_ICONASTERISK)
    except Exception:  # noqa: BLE001 - 提示音失敗不該影響主流程
        logger.exception("播放提示音失敗")


async def _play_sound_async() -> None:
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, _play_sound_blocking)


async def _post_sighting(
    client: httpx.AsyncClient, port: int, body: dict[str, Any]
) -> Optional[dict[str, Any]]:
    url = f"http://127.0.0.1:{port}/api/sightings/ocr"
    try:
        resp = await client.post(url, json=body, timeout=5.0)
        resp.raise_for_status()
        return resp.json()
    except Exception:  # noqa: BLE001 - 後端暫時連不上也不該讓迴圈掛掉
        logger.exception("POST %s 失敗", url)
        return None


def _crop_shot_b64(image: Optional["Image.Image"], bbox: Optional[dict[str, Any]]) -> Optional[str]:
    """從 ``image``（送進 OCR 的那張擷取圖）裁出這則通知的佐證截圖。

    裁切範圍**刻意大於** parser 回傳的 bbox（OCR 實際讀到的文字外框）：
    橫向取整條寬度、縱向上下各留一段餘裕，這樣即使某一行（最常見是價格行）
    整行漏讀、不在 bbox 內，那行字仍會出現在佐證圖上，使用者才有辦法用肉眼
    看出「這筆記成 0 元是 OCR 漏讀，實際是 120000」。理由詳見上方
    SHOT_CROP_VPAD_RATIO 的註解。

    任何一步失敗（沒有 image、座標算出來範圍無效、PIL 例外）都只記 log 並
    回傳 None——截圖是輔助佐證，裁圖/編碼失敗絕不能讓這則通知本身的記錄
    跟著失敗。
    """
    if image is None:
        return None
    try:
        vpad = max(SHOT_CROP_MIN_VPAD, int(image.height * SHOT_CROP_VPAD_RATIO))
        if bbox:
            top = max(0, int(bbox["top"]) - vpad)
            bottom = min(image.height, int(bbox["bottom"]) + vpad)
        else:
            # 沒有 bbox（理論上不會發生）時整張留著：寧可圖大一點，也不要沒佐證。
            top, bottom = 0, image.height
        # 橫向一律整條：通知框靠左對齊，右側可能有 OCR 沒讀到的數字。
        left, right = 0, image.width
        if right <= left or bottom <= top:
            return None
        cropped = image.crop((left, top, right, bottom)).convert("RGB")
        buf = io.BytesIO()
        cropped.save(buf, format="JPEG", quality=SHOT_JPEG_QUALITY)
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:  # noqa: BLE001 - 裁圖/編碼失敗不該讓這筆通知記錄跟著失敗
        logger.exception("裁切截圖佐證失敗")
        return None


async def _sleep_interruptible(seconds: float, stop_flag: threading.Event) -> None:
    remaining = seconds
    while remaining > 0 and not stop_flag.is_set():
        step = min(_STOP_POLL_GRANULARITY, remaining)
        await asyncio.sleep(step)
        remaining -= step


async def _watch_loop(port: int, base_dir: Optional[Path], stop_flag: threading.Event) -> None:
    # key=(name, price) -> {"last_seen": 單調時鐘秒數, "visible": 這一畫格是否還看得到}
    cache: dict[tuple[str, Optional[int]], dict[str, Any]] = {}

    # M6：同類錯誤只在「狀態轉換」時記一次 log（第一次發生 / 從失敗恢復正常），
    # 不要每一畫格都噴一次同樣的 traceback（螢幕暫時鎖定/遊戲載入畫面時很容易
    # 連續失敗幾十次，全部記錄只會把 app.log 灌爆、蓋掉真正有用的訊息）。
    settings_failing = False
    capture_failing = False
    ocr_failing = False

    async with httpx.AsyncClient() as client:
        while not stop_flag.is_set():
            if _pause_flag.is_set():
                # 暫停期間清掉畫面去重快取；恢復時若通知仍在畫面上，應把它
                # 當成新的可記錄通知，而不是被暫停前的 visible 狀態吞掉。
                cache.clear()
                await _sleep_interruptible(_STOP_POLL_GRANULARITY, stop_flag)
                continue

            loop_start = time.monotonic()

            try:
                settings = config.load_settings(base_dir)
                if settings_failing:
                    logger.info("讀取 settings 恢復正常")
                    settings_failing = False
            except Exception:  # noqa: BLE001
                if not settings_failing:
                    logger.exception("讀取 settings 失敗，使用預設值")
                    settings_failing = True
                settings = dict(config.DEFAULT_SETTINGS)

            region = settings.get("ocr_region", config.DEFAULT_SETTINGS["ocr_region"])
            poll_interval = float(settings.get("poll_interval", config.DEFAULT_SETTINGS["poll_interval"]))
            sound_enabled = bool(settings.get("sound_enabled", config.DEFAULT_SETTINGS["sound_enabled"]))
            monitor_index = int(settings.get("monitor_index", DEFAULT_MONITOR_INDEX))
            save_screenshots = bool(settings.get("save_screenshots", config.DEFAULT_SETTINGS["save_screenshots"]))
            ocr_engine_name = settings.get("ocr_engine", config.DEFAULT_SETTINGS["ocr_engine"])

            image = None
            try:
                image = capture.capture_region(region, monitor_index=monitor_index)
                if capture_failing:
                    logger.info("OCR 截圖恢復正常")
                    capture_failing = False
            except Exception:  # noqa: BLE001
                if not capture_failing:
                    logger.exception("OCR 截圖失敗")
                    capture_failing = True

            notifications: list[dict[str, Any]] = []
            if image is not None:
                try:
                    ocr_result = await engine.recognize_async(image, engine_name=ocr_engine_name)
                    notifications = parse_notifications(ocr_result, image)
                    if ocr_failing:
                        logger.info("OCR 辨識恢復正常")
                        ocr_failing = False
                except Exception:  # noqa: BLE001
                    if not ocr_failing:
                        logger.exception("OCR 辨識或解析失敗")
                        ocr_failing = True

            now = time.monotonic()
            seen_keys: set[tuple[str, Optional[int]]] = set()

            # pause 可能在截圖或 OCR 正執行時被按下；在任何 POST 前再檢查一次，
            # 避免「畫面已顯示暫停」後仍晚到一筆辨識結果。
            if _pause_flag.is_set():
                cache.clear()
                continue

            for notif in notifications:
                key = _dedup_key(notif)
                seen_keys.add(key)
                entry = cache.get(key)

                should_send = entry is None or (
                    not entry.get("visible", False)
                    and (now - entry["last_seen"]) >= DEDUP_COOLDOWN_SECONDS
                )
                cache[key] = {"last_seen": now, "visible": True}

                if not should_send:
                    continue

                # 增補（截圖佐證）：主要目標沒有對應的 sighting（不建立紀錄，
                # 見 services.record_sighting），裁圖也是白工，跳過。設定
                # 關閉時完全不裁圖、不編碼，省 CPU。
                shot_b64 = None
                if save_screenshots and not notif["is_primary"]:
                    shot_b64 = _crop_shot_b64(image, notif.get("bbox"))

                body = {
                    "raw_name": notif["name"],
                    "price": notif["price"] if notif["price"] is not None else 0,
                    "is_requested": bool(notif["is_requested"]),
                    "is_primary": bool(notif["is_primary"]),
                    "shot_b64": shot_b64,
                }
                if _pause_flag.is_set():
                    cache.clear()
                    break
                try:
                    result = await _post_sighting(client, port, body)
                except Exception:  # noqa: BLE001
                    result = None
                if result and result.get("recorded") and sound_enabled:
                    try:
                        await _play_sound_async()
                    except Exception:  # noqa: BLE001
                        logger.exception("播放提示音時發生例外")

            # 這一畫格看不到、但上一畫格還看得到的 key：標記為消失，開始倒數冷卻。
            for key, entry in cache.items():
                if key not in seen_keys and entry.get("visible", False):
                    cache[key] = {"last_seen": now, "visible": False}

            # 清掉冷卻很久沒再出現的舊 key，避免長時間執行下 cache 無限增長。
            stale_cutoff = now - DEDUP_COOLDOWN_SECONDS * 4
            stale_keys = [
                key
                for key, entry in cache.items()
                if not entry.get("visible", False) and entry["last_seen"] < stale_cutoff
            ]
            for key in stale_keys:
                del cache[key]

            elapsed = time.monotonic() - loop_start
            await _sleep_interruptible(max(0.0, poll_interval - elapsed), stop_flag)


def _thread_main(port: int, base_dir: Optional[Path], stop_flag: threading.Event) -> None:
    try:
        asyncio.run(_watch_loop(port, base_dir, stop_flag))
    except Exception:  # noqa: BLE001 - 執行緒最外層兜底，避免整個 thread 無聲死掉
        logger.exception("OCR watcher 執行緒異常結束")


def start_watcher(port: int, base_dir: Optional[Path] = None) -> None:
    """啟動背景輪詢迴圈（獨立 daemon thread，內含自己的 asyncio event loop）。

    ``port``：後端 FastAPI 監聽的 port（用於組出 ``/api/sightings/ocr`` URL）。
    ``base_dir``：可選，同 ``app/config.py`` 的 base_dir 覆寫（主要給測試用；
    正式執行時不傳，會用 exe / 專案根目錄的預設規則）。

    重複呼叫是安全的：若已經有一個 watcher 在跑，會記一筆 warning 並直接
    return，不會啟動第二個迴圈。
    """
    with _state_lock:
        if _state.thread is not None and _state.thread.is_alive():
            logger.warning("start_watcher 被重複呼叫，已有一個 OCR watcher 在執行，略過")
            return
        stop_flag = threading.Event()
        thread = threading.Thread(
            target=_thread_main,
            args=(port, base_dir, stop_flag),
            name="ocr-watcher",
            daemon=True,
        )
        _state.stop_flag = stop_flag
        _state.thread = thread
        thread.start()


def stop_watcher(timeout: float = 5.0) -> None:
    """停止背景輪詢迴圈，等待執行緒收尾（最多等 ``timeout`` 秒）。"""
    with _state_lock:
        stop_flag = _state.stop_flag
        thread = _state.thread

    if stop_flag is not None:
        stop_flag.set()
    if thread is not None:
        thread.join(timeout=timeout)

    with _state_lock:
        _state.thread = None
        _state.stop_flag = None
    _pause_flag.set()
