"""截圖佐證檔案管理：``data/shots/<sighting_uid>.jpg`` 的存/刪/統計/清理。

刻意跟 ``app/services.py``（業務邏輯）分開：這個模組只處理「檔案系統層面」
的截圖存取，不知道 sighting/run 的業務語意——呼叫端（``app/api.py``）負責在
對的時機呼叫這裡的函式，並把 DB 的 ``sightings.has_shot`` 欄位同步好。

任何檔案系統操作失敗（磁碟滿、權限不足、壞掉的 base64）都只記 log 警告、
回傳 False/空結果，絕不丟例外——截圖只是「輔助佐證」，絕不能讓它的失敗
連累到偵察紀錄本身的建立/更新。
"""
from __future__ import annotations

import base64
import binascii
import io
import logging
import time
import uuid as uuid_module
from pathlib import Path
from typing import Any, Optional

from app import config

logger = logging.getLogger(__name__)

# MEDIUM-1：save_shot_b64 的第二道上限（decode 後的實際 bytes 數）——
# app/models.py 的 SightingOcrIn.shot_b64 已經在 API 邊界用 max_length 擋掉
# 過大的 base64 字串（回 422），這裡再設一道防線：即使有其他呼叫端繞過
# pydantic 驗證直接呼叫這個函式，也不會把異常巨大的資料寫進磁碟。
# 2MB 對「正常裁圖只有 5~8KB」來說已經非常寬鬆。
MAX_DECODED_BYTES = 2_000_000


def normalize_uid(value: Any) -> Optional[str]:
    """把任何「uuid.UUID 認得的格式」正規化成標準的小寫連字號形式
    （例如 ``xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx``）；格式不合法回傳 None。

    L-1：``uuid.UUID()`` 本身對輸入很寬容（接受大寫、不帶連字號、
    ``{...}``、``urn:uuid:...`` 等各種等價寫法），若直接拿使用者傳進來的
    原始字串組檔案路徑，同一筆截圖會對應到好幾個不同的 URL/路徑
    （在 Windows 這種檔案系統大小寫不敏感的環境下更明顯：大寫 uid 一樣能
    讀到同一個檔案）。一律正規化後再組路徑，確保同一筆資料只有一個
    canonical 路徑。
    """
    try:
        return str(uuid_module.UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        return None


def is_valid_uid(value: Any) -> bool:
    """檢查是否為合法 UUID 格式。

    任何要用 ``uid`` 組檔案路徑的地方，都必須先過這一關——sighting 的 uid
    一律是後端自己產生的 UUID4，過濾掉不合法格式（例如帶 ``../`` 的字串）
    可以防止路徑穿越攻擊，即使呼叫端目前傳進來的值理論上都合法，這裡仍
    當作最後一道防線。
    """
    return normalize_uid(value) is not None


def shot_path(uid: str, base_dir: Optional[Path] = None) -> Path:
    # L-1：一律用正規化後的 canonical uid 組路徑；理論上呼叫端都已經先過
    # ``is_valid_uid`` 這一關，正規化必定成功——``normalized is None`` 只是
    # 防禦性 fallback（不應該發生，發生的話维持原本行為，不額外破壞相容性）。
    normalized = normalize_uid(uid)
    safe_uid = normalized if normalized is not None else uid
    return config.get_shots_dir(base_dir) / f"{safe_uid}.jpg"


def has_shot_file(uid: str, base_dir: Optional[Path] = None) -> bool:
    if not is_valid_uid(uid):
        return False
    return shot_path(uid, base_dir).is_file()


def save_shot_b64(uid: str, shot_b64: str, base_dir: Optional[Path] = None) -> bool:
    """把 base64 編碼的 JPEG bytes 存成 ``data/shots/<uid>.jpg``。

    成功回傳 True；任何失敗（uid 格式不合法、壞的 base64、磁碟滿、權限
    不足）只記警告並回傳 False，呼叫端不應該讓這個回傳值影響偵察紀錄本身
    是否建立成功。同一個 uid 重複呼叫會覆蓋舊檔（場內去重更新既有紀錄時，
    截圖也要一併覆蓋成最新的——見 SPEC 增補）。
    """
    if not is_valid_uid(uid):
        logger.warning("save_shot_b64：uid 格式不合法，略過存檔")
        return False
    try:
        data = base64.b64decode(shot_b64, validate=True)
    except (binascii.Error, ValueError):
        logger.warning("save_shot_b64：base64 解碼失敗，略過存檔（uid=%s）", uid)
        return False
    if not data:
        return False
    # MEDIUM-1：decode 後再檢查一次大小上限（見模組層 MAX_DECODED_BYTES 註解）。
    if len(data) > MAX_DECODED_BYTES:
        logger.warning(
            "save_shot_b64：解碼後大小 %d bytes 超過上限 %d，略過存檔（uid=%s）",
            len(data), MAX_DECODED_BYTES, uid,
        )
        return False
    # L-2：合法 base64 不代表內容真的是圖片——存檔前先用 PIL 驗證，避免把
    # 任意二進位資料存成 .jpg 並在之後以 image/jpeg 回傳給瀏覽器（沒有
    # nosniff 的話，某些情境下瀏覽器可能會依內容猜測、以非預期方式解讀）。
    try:
        from PIL import Image

        Image.open(io.BytesIO(data)).verify()
    except Exception:  # noqa: BLE001 - 任何驗證失敗都視為「不是合法圖片」
        logger.warning("save_shot_b64：資料不是合法圖片，略過存檔（uid=%s）", uid)
        return False
    tmp_path: Optional[Path] = None
    try:
        config.ensure_shots_dir(base_dir)
        path = shot_path(uid, base_dir)
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        with tmp_path.open("wb") as f:
            f.write(data)
        tmp_path.replace(path)
        return True
    except OSError:
        logger.warning("save_shot_b64：寫入截圖檔失敗（uid=%s）", uid, exc_info=True)
        # L-3：寫入中途失敗（例如磁碟滿在 replace 前就掛了）可能留下
        # ``<uid>.jpg.tmp``——stats()/cleanup() 只 glob ``*.jpg``，這種殘留檔
        # 永遠不會被清掉。失敗時順手清掉，不讓垃圾檔案累積。
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                logger.warning("save_shot_b64：清理暫存檔失敗（%s）", tmp_path, exc_info=True)
        return False


def delete_shot(uid: str, base_dir: Optional[Path] = None) -> bool:
    """刪除一筆截圖檔（若存在）。回傳是否真的刪除了檔案；失敗只記警告。"""
    if not is_valid_uid(uid):
        return False
    path = shot_path(uid, base_dir)
    try:
        if path.exists():
            path.unlink()
            return True
        return False
    except OSError:
        logger.warning("delete_shot：刪除截圖檔失敗（uid=%s）", uid, exc_info=True)
        return False


def delete_shots(uids: list[str], base_dir: Optional[Path] = None) -> int:
    """批次刪除（給刪除場次用：場次底下所有 sighting 的截圖一併清掉）。"""
    return sum(1 for uid in uids if delete_shot(uid, base_dir))


def stats(base_dir: Optional[Path] = None) -> dict[str, Any]:
    """截圖張數 + 總佔用 bytes（給設定頁顯示）。"""
    shots_dir = config.get_shots_dir(base_dir)
    if not shots_dir.exists():
        return {"count": 0, "total_bytes": 0}
    count = 0
    total_bytes = 0
    for p in shots_dir.glob("*.jpg"):
        try:
            total_bytes += p.stat().st_size
            count += 1
        except OSError:
            continue
    return {"count": count, "total_bytes": total_bytes}


def cleanup(days: int, base_dir: Optional[Path] = None) -> dict[str, Any]:
    """刪除「檔案最後修改時間」早於 ``days`` 天前的截圖檔（手動觸發，不自動跑）。

    這是使用者知情下的主動選擇：截圖預設永久保留，但使用者可以自行決定
    「N 天前的舊截圖不需要了」來釋放磁碟空間——即使對應的 sighting 紀錄
    仍然存在也會刪（畫面上會變回顯示「—」，統計數字本身不受影響）。回傳
    被刪除的 uid 清單，讓呼叫端（app/api.py）同步把這些 sighting 的
    ``has_shot`` 欄位改回 False，避免 DB 說有圖、實際檔案卻已經不在的不一致。
    """
    shots_dir = config.get_shots_dir(base_dir)
    if not shots_dir.exists():
        return {"deleted_uids": [], "freed_bytes": 0}
    cutoff = time.time() - days * 86400
    deleted_uids: list[str] = []
    freed_bytes = 0
    for p in shots_dir.glob("*.jpg"):
        try:
            stat = p.stat()
            if stat.st_mtime >= cutoff:
                continue
            size = stat.st_size
            p.unlink()
            deleted_uids.append(p.stem)
            freed_bytes += size
        except OSError:
            logger.warning("cleanup：刪除截圖檔失敗（%s）", p, exc_info=True)
            continue
    return {"deleted_uids": deleted_uids, "freed_bytes": freed_bytes}
