"""路徑解析與設定檔（settings.json / preset.json）讀寫。

路徑解析規則：
- 若程式被 PyInstaller 打包成 exe（``sys.frozen`` 為 True），基準目錄為 exe 所在目錄。
- 否則（開發模式，直接跑 Python）基準目錄為專案根目錄（本檔案的上一層的上一層）。

``data/`` 資料夾與 exe（或專案根目錄）放在一起，方便使用者整包複製備份。

測試（tests/）不應碰到真正的 ``data/`` 目錄，因此所有需要路徑的函式都接受
可選的 ``base_dir`` 參數以便覆寫；未提供時才使用上述預設規則。
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, Optional

from app import db as db_module

logger = logging.getLogger(__name__)


def get_base_dir() -> Path:
    """回傳基準目錄：PyInstaller exe 所在目錄，或開發模式下的專案根目錄。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    # app/config.py -> app/ -> 專案根目錄
    return Path(__file__).resolve().parent.parent


def get_bundle_dir() -> Path:
    """增補（更換 OCR rec 模型為 PP-OCRv6）：回傳**唯讀打包資產**
    （``app/static``、``models/`` 等隨程式一起分發、使用者不會修改的檔案）
    的基準目錄——刻意跟 ``get_base_dir()`` 分開，兩者在 PyInstaller frozen
    模式下指向完全不同的地方：

    - ``get_base_dir()``：使用者資料（``data/``、``settings.json``、
      ``preset.json``）的基準目錄，frozen 模式下是**exe 所在目錄**，讓
      使用者能整包複製備份、也能在 exe 旁邊看到 ``data/``。
    - ``get_bundle_dir()``（這個函式）：程式本身唯讀資產的基準目錄，frozen
      模式下是 PyInstaller onefile **執行期解壓縮的暫存目錄**
      （``sys._MEIPASS``）——跟 ``app/api.py`` 的
      ``STATIC_DIR = Path(__file__).resolve().parent / "static"`` 是同一種
      路徑慣例（``app/`` 底下的模組在 frozen 模式下 ``__file__`` 會指向
      ``sys._MEIPASS/app/...``），這裡回傳的是「專案根目錄」那一層本身
      （``sys._MEIPASS``），呼叫端自己接上 ``"models"`` 等相對路徑。

    如果兩者搞混——例如把 ``models/PP-OCRv6_rec_small.onnx`` 這種唯讀資產
    放到 ``get_base_dir()`` 算出來的路徑（exe 旁邊）——使用者複製 exe 到別的
    機器就會少一個檔案（不像 ``data/`` 是程式自己建立/寫入的），OCR 引擎
    初始化會直接失敗。

    ``sys.frozen`` 為 True 但意外沒有 ``_MEIPASS``（理論上不會發生，onefile
    模式下 PyInstaller 一定會設定）時，防禦性 fallback 到 exe 目錄，避免
    完全掛掉。
    """
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    # app/config.py -> app/ -> 專案根目錄（開發模式下跟 get_base_dir() 相同）
    return Path(__file__).resolve().parent.parent


def get_models_dir() -> Path:
    """OCR 模型等唯讀資產目錄（``models/``），見 ``get_bundle_dir()`` 的說明。"""
    return get_bundle_dir() / "models"


def get_data_dir(base_dir: Optional[Path] = None) -> Path:
    base = base_dir if base_dir is not None else get_base_dir()
    return base / "data"


def get_db_path(base_dir: Optional[Path] = None) -> Path:
    return get_data_dir(base_dir) / "heist.db"


def get_settings_path(base_dir: Optional[Path] = None) -> Path:
    return get_data_dir(base_dir) / "settings.json"


def get_preset_path(base_dir: Optional[Path] = None) -> Path:
    base = base_dir if base_dir is not None else get_base_dir()
    return base / "preset.json"


def get_log_path(base_dir: Optional[Path] = None) -> Path:
    return get_data_dir(base_dir) / "app.log"


def get_lock_path(base_dir: Optional[Path] = None) -> Path:
    return get_data_dir(base_dir) / ".instance.lock"


def get_shots_dir(base_dir: Optional[Path] = None) -> Path:
    """增補（截圖佐證）：每筆 OCR 偵察紀錄的小截圖存放位置
    ``data/shots/<sighting_uid>.jpg``。跟 ``data/heist.db`` 一樣沿用 exe 旁 /
    專案根旁的 base_dir 規則，整包複製即備份。"""
    return get_data_dir(base_dir) / "shots"


def ensure_shots_dir(base_dir: Optional[Path] = None) -> Path:
    shots_dir = get_shots_dir(base_dir)
    shots_dir.mkdir(parents=True, exist_ok=True)
    return shots_dir


DEFAULT_SETTINGS: dict[str, Any] = {
    # OCR 工程師以 7 張實圖驗證的建議值：涵蓋堆疊通知（最多疊 3 條）與
    # 被字幕/其他 HUD 元素推高的提示框，比舊值（y=0.55 起）更靠上、更高。
    "ocr_region": {"x": 0.0, "y": 0.45, "w": 0.24, "h": 0.52},
    "sound_enabled": True,
    "poll_interval": 0.75,
    # M7：監看螢幕（mss 慣例 1=主螢幕）。多螢幕玩家可在設定頁下拉選擇。
    "monitor_index": 1,
    # 增補（截圖佐證）：預設開啟——每筆 OCR 偵察紀錄額外存一張小截圖佐證，
    # 供使用者事後人眼複核 OCR 有沒有記錯。關閉後 watcher 不裁圖、不上傳，
    # 純粹省磁碟空間，不影響偵察紀錄本身的建立。
    "save_screenshots": True,
    # 增補（更換 OCR 引擎）："rapidocr"（預設，內建中文模型、不需要語言包，
    # 對放大輸出的低解析度畫面辨識效果遠優於 Windows OCR）或 "windows"
    # （Windows.Media.Ocr 備援，需要繁體中文語言包；某些機器 onnxruntime
    # 起不來時可以切回這個）。合法值見 ``app.ocr.engine.VALID_ENGINES``，
    # ``app.models.Settings.ocr_engine`` 用 pattern 驗證，不合法值 PUT 時
    # 直接 422。
    "ocr_engine": "rapidocr",
    # 每場建立時保存快照；之後改設定不回溯修改歷史收益。
    "cutter_purchase_cost": 70000,
    "postal_van_default_price": 120000,
}


def ensure_data_dir(base_dir: Optional[Path] = None) -> Path:
    """建立 ``data/`` 資料夾；若因權限不足等原因失敗，附上友善的中文說明
    （M12：原本的 OSError/PermissionError 會讓整個工具啟動時噴一段英文
      traceback 就死掉，使用者完全看不懂發生什麼事）。"""
    data_dir = get_data_dir(base_dir)
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RuntimeError(
            f"無法建立資料夾 {data_dir}（{exc}）。\n"
            "常見原因：本工具被放在需要系統管理員權限才能寫入的資料夾"
            "（例如 C:\\Program Files\\），或路徑內含防毒軟體鎖定的檔案。\n"
            "請把整個資料夾移到例如「文件」或桌面等一般使用者有寫入權限的位置後再試一次。"
        ) from exc
    return data_dir


def load_settings(base_dir: Optional[Path] = None) -> dict[str, Any]:
    """讀取 settings.json；不存在則以預設值建立後回傳。

    L1：若檔案存在但內容損毀（JSON 壞掉 / 讀取失敗），不再靜默永遠退回
    預設值——把壞檔改名成 ``.bak`` 保留現場，寫入一份新的預設 settings.json，
    並記一筆警告 log，讓使用者知道設定被重置了、也保留壞檔可以事後檢查。
    """
    ensure_data_dir(base_dir)
    settings_path = get_settings_path(base_dir)
    if not settings_path.exists():
        save_settings(DEFAULT_SETTINGS, base_dir)
        return dict(DEFAULT_SETTINGS)
    try:
        with settings_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("settings.json 內容不是一個 JSON 物件")
    except (json.JSONDecodeError, OSError, ValueError) as exc:
        logger.warning("settings.json 損毀（%s），改名備份並重建預設設定", exc)
        backup_path = settings_path.with_suffix(settings_path.suffix + ".bak")
        try:
            settings_path.replace(backup_path)
        except OSError:
            logger.exception("備份損毀的 settings.json 失敗")
        data = {}
        save_settings(DEFAULT_SETTINGS, base_dir)

    merged = dict(DEFAULT_SETTINGS)
    merged.update(data or {})
    # ocr_region 是巢狀物件：深層合併，避免使用者的 settings.json 裡只存了
    # 部分欄位（例如舊版只有 x/y/w/h 沒有其他欄位）時，整包被覆蓋成只剩那幾個
    # key，遺失其餘預設欄位（M9）。
    region = dict(DEFAULT_SETTINGS["ocr_region"])
    region.update((data or {}).get("ocr_region") or {})
    merged["ocr_region"] = region
    return merged


def save_settings(settings: dict[str, Any], base_dir: Optional[Path] = None) -> None:
    """寫入 settings.json。L2：先寫暫存檔再 ``os.replace``（同一個檔案系統上
    是原子操作），避免寫到一半當機/斷電留下半份壞掉的 JSON。"""
    ensure_data_dir(base_dir)
    settings_path = get_settings_path(base_dir)
    merged = dict(DEFAULT_SETTINGS)
    merged.update(settings or {})
    tmp_path = settings_path.with_suffix(settings_path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, settings_path)


def load_preset_file(base_dir: Optional[Path] = None) -> Optional[dict[str, Any]]:
    """讀取 preset.json（若存在），不存在回傳 None。不做任何 DB 操作。"""
    preset_path = get_preset_path(base_dir)
    if not preset_path.exists():
        return None
    try:
        with preset_path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def _preset_item_location_names(item: dict[str, Any]) -> Optional[list[str]]:
    """增補（共用輪換池）：preset.json 的展品所屬點位從單數 ``location``
    改成複數 ``locations: [名稱, ...]``（一個展品可以同時屬於多個點位的
    輪換池）。**舊格式要能繼續讀**——``location`` 是單一名稱或 ``null``，
    這裡統一轉成名稱清單，讓呼叫端不必分兩套邏輯處理。兩個 key 都有帶時
    ``locations`` 優先（新格式），忽略舊的 ``location``。

    REVIEW-4 M4（破壞性缺陷，已修正）：這裡原本兩個 key 都沒有時回傳
    ``[]``，``reapply_preset`` 因此會把「preset 沒提到這個展品的點位」
    誤當成「preset 說是空的」，整批覆寫掉使用者在 UI 自建的共用池——本輪
    之前分發出去的所有 preset.json 都是舊格式（很多既有欄位這裡本來就沒有
    `location`/`locations`），使用者第一次 reapply 就會被抹掉自建的輪換池。
    改回傳 ``Optional[list[str]]``：兩個 key 都不存在時回傳 ``None``，呼叫端
    （``load_preset``/``reapply_preset``）看到 ``None`` 就不傳 ``location_ids``
    給 ``update_item``（維持該展品原有的輪換池不變）；只有 preset 明確帶了
    `location`/`locations`（即使是空陣列或 `null`，也就是「preset 明確說是
    空的」）才會真的覆寫成空池。"""
    if "locations" in item:
        names = item.get("locations") or []
        return [n for n in names if n]
    if "location" in item:
        legacy_name = item.get("location")
        return [legacy_name] if legacy_name else []
    return None


def _preset_item_locations_are_exhaustive(item: dict[str, Any]) -> bool:
    """preset 對這個展品的輪換池宣告，是否可以視為「完整清單」（可以覆寫）？

    只有**新格式**的 ``locations: [...]`` 算數。舊格式的單數 ``location``
    在結構上根本沒有能力表達「一個展品同時屬於多個點位的輪換池」，把它讀成
    「這個池就只有這一個點位」是過度解讀——實務上的後果是：使用者手上還放著
    本輪之前分發的舊格式 preset.json，升級後自己在 UI 建好共用池，一按
    「重新套用 preset」就會被收斂回單一位置，靜默毀掉他們的成果。

    因此舊格式一律當成「這個展品**至少**屬於這個點位」，以合併（不移除既有
    成員）的方式套用；新格式的陣列才是完整宣告，覆寫才是使用者要的行為
    （主揪就是靠它把修正過的池推給大家）。
    """
    return "locations" in item


def _legacy_item_eligibility(item: dict[str, Any]) -> dict[str, bool]:
    """Read v9 item-level flags for compatibility with old preset files.

    v10 makes the display location authoritative.  Old preset files may still
    carry the two item keys, so callers normalize a true legacy flag into every
    candidate location (conservative OR) instead of silently leaving the rule
    stranded on the deprecated item row.
    """
    return {
        flag: bool(item.get(flag, False))
        for flag in ("requires_two_players", "requires_cutter")
    }


def _apply_legacy_flags_to_locations(
    conn: sqlite3.Connection,
    location_ids: list[int],
    item: dict[str, Any],
) -> bool:
    """OR old item-level restrictions into each referenced location.

    Returns whether at least one legacy flag was present and true.  Explicit
    location flags can only be strengthened by this compatibility path; they
    are never cleared by an old preset.
    """
    legacy = _legacy_item_eligibility(item)
    if not any(legacy.values()):
        return False
    for location_id in location_ids:
        location = db_module.get_location(conn, location_id)
        if location is None:
            continue
        fields = {
            flag: bool(location.get(flag, False) or legacy[flag])
            for flag in legacy
        }
        if any(fields[flag] != bool(location.get(flag, False)) for flag in fields):
            db_module.update_location(conn, location_id, **fields)
    return True


def load_preset(
    conn: sqlite3.Connection, base_dir: Optional[Path] = None
) -> Optional[dict[str, Any]]:
    """啟動時匯入 preset.json 的基礎設定（點位 + 展品）。

    只有在 DB 完全是空的（沒有任何 location 也沒有任何 item）且
    preset.json 存在時才會匯入，避免覆蓋使用者已經建置好的資料。
    回傳實際套用的 preset dict；沒有套用（DB 非空或找不到檔案）回傳 None。

    若要在既有資料庫上重新套用/更新 preset（例如主揪修正了占比），請用
    ``reapply_preset``（H5）。
    """
    if db_module.list_locations(conn) or db_module.list_items(conn):
        return None
    preset = load_preset_file(base_dir)
    if preset is None:
        return None

    name_to_location_id: dict[str, int] = {}
    for loc in preset.get("locations", []):
        floor = loc.get("floor", "VAULT")
        default_show = floor != "VAULT"
        created = db_module.create_location(
            conn,
            name=loc["name"],
            floor=floor,
            x=loc.get("x"),
            y=loc.get("y"),
            show_on_map=loc.get("show_on_map", default_show),
            requires_two_players=loc.get("requires_two_players", False),
            requires_cutter=loc.get("requires_cutter", False),
        )
        name_to_location_id[loc["name"]] = created["id"]

    for item in preset.get("items", []):
        # load_preset 只在 DB 完全空的時候才會執行（見上面的 guard），這裡
        # 建立的一律是全新展品，沒有既有輪換池需要保留——``None``（preset
        # 兩個 key 都沒帶）在這個情境下等同於「空池」。
        loc_names = _preset_item_location_names(item) or []
        location_ids = [name_to_location_id[n] for n in loc_names if n in name_to_location_id]
        # v9 舊 preset 把資格放在 item；在 v10 仍須把限制帶到每個候選
        # 展品位置，否則 location authority 會把它錯當成無限制。
        _apply_legacy_flags_to_locations(conn, location_ids, item)
        db_module.create_item(
            conn,
            name=item["name"],
            location_ids=location_ids,
            bag_pct=item.get("bag_pct", 0.0),
            type_=item.get("type", "secondary"),
            requires_two_players=item.get("requires_two_players", False),
            requires_cutter=item.get("requires_cutter", False),
        )

    return preset


def reapply_preset(
    conn: sqlite3.Connection, base_dir: Optional[Path] = None
) -> Optional[dict[str, Any]]:
    """H5：重新套用 preset.json，即使 DB 已經非空。

    以「名稱」為 key 做 upsert：
    - preset 裡的點位/展品，本機已有同名的 → 更新可調整欄位（點位的
      floor/x/y/show_on_map；展品的 location_id/bag_pct/type）。
    - 本機沒有的 → 新增。
    - 不會刪除使用者自建、preset 裡沒有的點位/展品；不會動 runs/sightings。
    - REVIEW-4 M4：展品的所屬點位（``locations``/舊格式 ``location``）若
      preset 這個展品項目**兩個 key 都沒帶**（``_preset_item_location_names``
      回傳 ``None``），視為「preset 沒有講這個展品的池」，維持本機既有的
      輪換池不變（不傳 ``location_ids`` 給 ``update_item``）——舊格式
      preset.json（本輪之前分發出去的全部都是）很多展品項目根本沒有這兩個
      key，舊行為會把「沒講」誤當成「說是空的」而整批清空使用者自建的池，
      這是本輪修掉的一個破壞性缺陷。preset 明確帶了這兩個 key 之一（即使
      值是空陣列/``null``，也就是「明確說是空的」）才會真的覆寫。

    回傳 None 代表找不到 preset.json；否則回傳一份套用統計。
    """
    preset = load_preset_file(base_dir)
    if preset is None:
        return None

    locations_created = 0
    locations_updated = 0
    items_created = 0
    items_updated = 0
    deprecated_item_flag_count = 0
    deprecated_item_names: list[str] = []

    name_to_location_id: dict[str, int] = {}
    for loc in preset.get("locations", []):
        floor = loc.get("floor", "VAULT")
        default_show = floor != "VAULT"
        existing = db_module.get_location_by_name(conn, loc["name"])
        if existing is not None:
            location_fields: dict[str, Any] = {
                "floor": floor,
                "x": loc.get("x"),
                "y": loc.get("y"),
                "show_on_map": loc.get("show_on_map", default_show),
            }
            # A legacy preset has no location-level eligibility.  On reapply,
            # absence must preserve a user's point-by-point corrections rather
            # than silently reset them to false.
            for flag in ("requires_two_players", "requires_cutter"):
                if flag in loc:
                    location_fields[flag] = loc[flag]
            db_module.update_location(conn, existing["id"], **location_fields)
            name_to_location_id[loc["name"]] = existing["id"]
            locations_updated += 1
        else:
            created = db_module.create_location(
                conn,
                name=loc["name"],
                floor=floor,
                x=loc.get("x"),
                y=loc.get("y"),
                show_on_map=loc.get("show_on_map", default_show),
                requires_two_players=loc.get("requires_two_players", False),
                requires_cutter=loc.get("requires_cutter", False),
            )
            name_to_location_id[loc["name"]] = created["id"]
            locations_created += 1

    for item in preset.get("items", []):
        loc_names = _preset_item_location_names(item)
        location_ids: Optional[list[int]] = None
        if loc_names is not None:
            location_ids = []
            for loc_name in loc_names:
                location_id = name_to_location_id.get(loc_name)
                if location_id is None:
                    existing_loc = db_module.get_location_by_name(conn, loc_name)
                    location_id = existing_loc["id"] if existing_loc else None
                if location_id is not None:
                    location_ids.append(location_id)
        existing_item = db_module.get_item_by_name(conn, item["name"])
        legacy_flags_present = [
            flag for flag in ("requires_two_players", "requires_cutter") if flag in item
        ]
        if legacy_flags_present:
            deprecated_item_flag_count += len(legacy_flags_present)
            deprecated_item_names.append(str(item.get("name", "")))
        if existing_item is not None:
            update_fields: dict[str, Any] = {
                "bag_pct": item.get("bag_pct", 0.0),
                "type": item.get("type", "secondary"),
            }
            # v9 item-level eligibility keys are intentionally ignored on
            # reapply.  They are deprecated in v10; only explicit location
            # entries may change point-level authority.
            # M4：preset 沒帶 locations/location 這個 key 時 location_ids 是
            # None——不傳這個 key 給 update_item，維持既有輪換池成員不變
            # （db.update_item 用 sentinel 分辨「沒帶」跟「帶了空清單」，見
            # app/db.py 的說明）。
            #
            # 有帶的時候還要再分兩種（見 _preset_item_locations_are_exhaustive）：
            # 新格式 locations 陣列是完整宣告 -> 覆寫；舊格式單數 location
            # 沒有能力表達多點位 -> 合併，只補不刪，不毀掉使用者自建的共用池。
            if location_ids is not None:
                if _preset_item_locations_are_exhaustive(item):
                    update_fields["location_ids"] = location_ids
                else:
                    merged = list(db_module.get_item_location_ids(conn, existing_item["id"]))
                    for lid in location_ids:
                        if lid not in merged:
                            merged.append(lid)
                    update_fields["location_ids"] = merged
            db_module.update_item(conn, existing_item["id"], **update_fields)
            items_updated += 1
        else:
            db_module.create_item(
                conn,
                name=item["name"],
                # 全新展品沒有既有輪換池需要保留，None 在這裡等同於空池。
                location_ids=location_ids or [],
                bag_pct=item.get("bag_pct", 0.0),
                type_=item.get("type", "secondary"),
                # Reapply is not the empty-DB compatibility path: deprecated
                # item flags are ignored even for newly created rows.
                requires_two_players=False,
                requires_cutter=False,
            )
            items_created += 1

    warnings: list[dict[str, Any]] = []
    if deprecated_item_flag_count:
        warnings.append({
            "code": "deprecated_item_eligibility_flags",
            "count": deprecated_item_flag_count,
            "item_names": sorted(set(name for name in deprecated_item_names if name)),
            "message": "preset 的展品資格欄位已棄用；reapply 已忽略，未修改展品或點位資格。",
        })
    return {
        "locations_created": locations_created,
        "locations_updated": locations_updated,
        "items_created": items_created,
        "items_updated": items_updated,
        "deprecated_item_flag_count": deprecated_item_flag_count,
        "deprecated_item_flags_ignored": deprecated_item_flag_count,
        "warnings": warnings,
    }
