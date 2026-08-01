"""SQLite schema 與 CRUD。

刻意不用 ORM：直接使用內建 ``sqlite3``。所有函式的第一個參數是既有的
``sqlite3.Connection``（呼叫端負責開關連線），方便測試以獨立的
記憶體 / tmp 路徑資料庫呼叫同一套函式。

回傳值一律是 ``dict``（或 ``dict`` 的 ``list``），不外洩 ``sqlite3.Row``。

Schema 版本管理（M4/M8）：用 ``PRAGMA user_version`` 記錄目前套用到哪個版本，
``_MIGRATIONS`` 是一份「版本號 -> 升級函式」的 dispatch table。``init_db()``
在每次「建立新連線時執行一次」（見 ``get_connection`` / M5 的討論——per-request
連線改呼叫不會重跑 schema 的 ``open_connection``），依序把目前版本升到
``SCHEMA_VERSION``，對全新資料庫與既有舊資料庫都是同一套路徑：
全新資料庫从 user_version=0 開始，一樣會「升級」過全部版本，等同直接建到最新。
"""
from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path
from typing import Any, Optional, Union

PathLike = Union[str, Path]

# ---------------------------------------------------------------------------
# schema（版本 1 的基礎形狀；之後的欄位變動一律透過 _MIGRATIONS 的 ALTER TABLE
# 處理，不直接改這裡——這樣舊資料庫開啟時才有「從 user_version=0/1 升級」的
# 路徑可以套用，而不是被 CREATE TABLE IF NOT EXISTS 靜默略過。）
# ---------------------------------------------------------------------------

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS locations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    floor TEXT NOT NULL CHECK (floor IN ('B1F', '2F', 'VAULT')),
    x REAL NULL,
    y REAL NULL,
    show_on_map INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    -- 增補（共用輪換池）：這個欄位是 v4 以前「展品隸屬單一點位」的舊事實
    -- 來源，v5 之後**不再讀取也不再寫入**（見模組頂端與 _migrate_v5 的
    -- 說明）——展品↔點位現在是多對多，唯一事實來源是 item_locations 表。
    -- 保留欄位只是因為 SQLite 不方便 DROP COLUMN + 既有資料庫的相容性，
    -- 刻意不刪除，避免舊備份還原時因為欄位消失而出錯；程式碼一律忽略它。
    -- L3：因此這裡也不再建 idx_items_location 索引（v6 migration 會把既有
    -- 資料庫上殘留的那個索引一併 DROP 掉，見 _migrate_v6_location_source）。
    location_id INTEGER NULL REFERENCES locations(id),
    bag_pct REAL NOT NULL DEFAULT 0,
    type TEXT NOT NULL CHECK (type IN ('secondary', 'primary')) DEFAULT 'secondary'
);

-- 增補（共用輪換池）：展品 ↔ 點位的多對多關係——同一個展品可以屬於多個
-- 點位的輪換池（例如 A1、B1 共用同一組候選展品）；同一個點位每場只會
-- 出現其中一件。這張表是「這個展品可能出現在哪些點位」的唯一事實來源，
-- 取代 items.location_id 這個舊的單一外鍵。
CREATE TABLE IF NOT EXISTS item_locations (
    item_id INTEGER NOT NULL REFERENCES items(id),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    PRIMARY KEY (item_id, location_id)
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    ended_at TEXT NULL,
    primary_name TEXT NULL,
    primary_price INTEGER NOT NULL DEFAULT 0,
    players INTEGER NOT NULL DEFAULT 1,
    note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sightings (
    uid TEXT PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    item_id INTEGER NULL REFERENCES items(id),
    raw_text TEXT NOT NULL DEFAULT '',
    price INTEGER NOT NULL DEFAULT 0,
    is_requested INTEGER NOT NULL DEFAULT 0,
    recorded_at TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('ocr', 'manual')) DEFAULT 'manual'
);

CREATE INDEX IF NOT EXISTS idx_item_locations_item ON item_locations(item_id);
CREATE INDEX IF NOT EXISTS idx_item_locations_location ON item_locations(location_id);
CREATE INDEX IF NOT EXISTS idx_sightings_run ON sightings(run_id);
CREATE INDEX IF NOT EXISTS idx_sightings_item ON sightings(item_id);

-- Internal markers for migrations whose DDL can be partially pre-applied.
CREATE TABLE IF NOT EXISTS schema_migration_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _migrate_v2_add_run_uid(conn: sqlite3.Connection) -> None:
    """v1 -> v2：runs 表加 ``uid`` 欄位（跨機合併的場次識別碼，見 M8），
    為既有 rows 補一個新 uuid4，並建立唯一索引。"""
    if "uid" not in _column_names(conn, "runs"):
        conn.execute("ALTER TABLE runs ADD COLUMN uid TEXT")
    rows = conn.execute("SELECT id FROM runs WHERE uid IS NULL OR uid = ''").fetchall()
    for row in rows:
        conn.execute("UPDATE runs SET uid = ? WHERE id = ?", (str(uuid.uuid4()), row["id"]))
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_runs_uid ON runs(uid)")


def _migrate_v3_add_sighting_needs_review(conn: sqlite3.Connection) -> None:
    """v2 -> v3：sightings 表加 ``needs_review`` 欄位（H7：模糊比對分數偏低時
    標記「待確認」，供使用者事後複核）。"""
    if "needs_review" not in _column_names(conn, "sightings"):
        conn.execute("ALTER TABLE sightings ADD COLUMN needs_review INTEGER NOT NULL DEFAULT 0")


def _migrate_v4_add_sighting_has_shot(conn: sqlite3.Connection) -> None:
    """v3 -> v4：sightings 表加 ``has_shot`` 欄位（增補：截圖佐證——是否有對應
    的 ``data/shots/<uid>.jpg`` 檔案）。用 DB 欄位而不是每次請求都查檔案系統，
    是因為列表 API 一次要回幾十筆，逐筆做檔案 IO 太昂貴；欄位由呼叫端
    （app/api.py）在實際寫入/刪除截圖檔成功時同步維護，不是自動從檔案系統
    推導出來的，所以既有資料庫升級時一律預設 0（既有紀錄本來就沒有截圖）。"""
    if "has_shot" not in _column_names(conn, "sightings"):
        conn.execute("ALTER TABLE sightings ADD COLUMN has_shot INTEGER NOT NULL DEFAULT 0")


def _migrate_v5_item_location_pools(conn: sqlite3.Connection) -> None:
    """v4 -> v5（增補：共用輪換池與位置推定）。

    背景：原設計假設「展品隸屬單一點位 → 名稱可反推位置」；實戰回報不同
    點位可以共用同一組輪換候選展品（例如 A1、B1 的候選展品都是同一組
    四件，每場各自出一件、且不重複），名稱不再能唯一反推位置，因此改成
    展品 ↔ 點位多對多（``item_locations``，唯一事實來源），並讓每一筆
    sighting 自己帶一個可為 NULL 的 ``location_id``（見
    ``services.resolve_run_locations`` 的位置解析策略）。

    升級步驟：
    1. ``item_locations`` 表已經由上面的 ``SCHEMA_SQL``（``CREATE TABLE IF
       NOT EXISTS``）建立——這是全新的表，即使是舊資料庫也會在
       ``init_db()`` 一開始的 ``executescript`` 就建好，不需要在這裡再建。
    2. ``sightings`` 新增 ``location_id``（可為 NULL）與
       ``location_presumed``（0/1，預設 0＝確定）兩個欄位。
    3. 回填 ``item_locations``：既有 ``items.location_id``（舊的單一外鍵，
       升級前的唯一事實）逐筆轉成一筆「這個展品屬於這個點位」的成員關係。
       用 ``INSERT OR IGNORE`` 讓這一步在意外重跑時仍然安全（PRIMARY KEY
       (item_id, location_id) 天然去重）。
    4. 回填既有 ``sightings`` 的 ``location_id``：用「當時」的
       item → location（同樣是舊的單一外鍵）反推，全部視為**確定**
       （``location_presumed = 0``）——這些都是升級前使用者已經看過、
       已經確定下來的資料，不是新策略「推定」出來的，不該顯示成推定。

    之後 ``items.location_id`` 這個舊欄位保留但**不再讀取、不再寫入**
    （見 ``SCHEMA_SQL`` 裡 items 表定義上的註解），避免兩個互相矛盾的
    事實來源同時存在——展品的點位歸屬一律查 ``item_locations``。
    """
    if "location_id" not in _column_names(conn, "sightings"):
        conn.execute("ALTER TABLE sightings ADD COLUMN location_id INTEGER NULL REFERENCES locations(id)")
    if "location_presumed" not in _column_names(conn, "sightings"):
        conn.execute("ALTER TABLE sightings ADD COLUMN location_presumed INTEGER NOT NULL DEFAULT 0")

    legacy_item_locations = conn.execute(
        "SELECT id, location_id FROM items WHERE location_id IS NOT NULL"
    ).fetchall()
    for row in legacy_item_locations:
        conn.execute(
            "INSERT OR IGNORE INTO item_locations (item_id, location_id) VALUES (?, ?)",
            (row["id"], row["location_id"]),
        )

    legacy_sighting_locations = conn.execute(
        "SELECT s.uid AS uid, i.location_id AS item_location_id "
        "FROM sightings s JOIN items i ON i.id = s.item_id "
        "WHERE s.item_id IS NOT NULL AND s.location_id IS NULL AND i.location_id IS NOT NULL"
    ).fetchall()
    for row in legacy_sighting_locations:
        conn.execute(
            "UPDATE sightings SET location_id = ?, location_presumed = 0 WHERE uid = ?",
            (row["item_location_id"], row["uid"]),
        )


def _migrate_v6_location_source_and_conflict(conn: sqlite3.Connection) -> None:
    """v5 -> v6（Opus 5 review 第四輪，REVIEW-4.md H1/H2/H3/M1/M2/M6/L3）。

    背景：REVIEW-4 指出 v5 的 ``resolve_run_locations`` 與手動指派完全沒有
    維護「一個點位一場只能被佔用一次」這條全域不變量（SPEC 領域規則 2）。
    重構後 ``resolve_run_locations`` 改用二分圖最大匹配，每次呼叫都把所有
    「非使用者手動指派」的 sighting 一起重新解出一組全域一致的指派——
    不再需要一個持久化的「鎖定」狀態，這自然修掉 M1（錯誤的排除法結論
    被永久鎖定：現在每次都是全新重算，不會有「上次推錯、這次仍然錯」的
    問題）。這個新演算法需要分辨兩種完全不同的「這個位置是誰決定的」：

    - ``location_source = 'manual'``：使用者明確指派/對調的結果——這是
      唯一會被 ``resolve_run_locations`` 當作固定佔用（不會被重算覆寫、
      但會被其他歧義解析時排除）的來源。
    - ``location_source = 'derived'``：``resolve_run_locations`` 自己算出來
      的（不論標記成確定還是推定）——每次重算都會整個重新推導，不是
      持久化的「鎖定」。
    - ``location_source IS NULL``：``location_id`` 也是 NULL（待指派/
      無法決定），或是這筆 sighting 未比對到展品（``item_id IS NULL``，
      這種歷史紀錄的位置完全不受這裡管轄，見 services.py 說明）。

    另外新增 ``location_conflict``（獨立於既有的 ``needs_review``，見
    M6）：專門表達「這個點位輪換池目前的展品數量超過可用點位數，或是
    同一個位置被兩筆以上『固定』佔用」這種**位置衝突**；跟 ``needs_review``
    （模糊比對信心度低、價格 0 等『這筆資料本身有疑慮』的語意）完全分開,
    resolve 每次都會重新計算並可以把它改回 False（M6：衝突消失後要能
    回復），不像 ``needs_review`` 只會被加上、不會被自動清除。

    升級步驟：
    1. ``sightings`` 新增 ``location_source``（TEXT，可為 NULL）與
       ``location_conflict``（0/1，預設 0）兩個欄位。
    2. 回填既有資料的 ``location_source``：
       - ``location_id IS NOT NULL AND location_presumed = 0``（v5 認定的
         「確定」——不論當初是使用者手動指派、唯一候選、還是排除法推出來
         的，v5 一律「鎖定」不再重算）一律回填成 ``'manual'``——這對既有
         資料是保守且安全的選擇：v5 本來就把這些全部當成不會被覆寫的鎖定
         值，回填成 ``manual`` 完全維持既有行為（不會讓舊資料因為升級而
         突然被重新推導/改動），新產生的資料則會依照新演算法正確分辨
         manual/derived。
       - ``location_id IS NOT NULL AND location_presumed = 1``（推定）回填
         成 ``'derived'``——推定本來就是演算法算出來的，讓新版重算可以
         在有更多資訊時重新推導/修正它。
       - ``location_id IS NULL``：``location_source`` 維持 NULL。
    3. ``location_conflict`` 一律預設 0——既有資料庫升級當下不會主動觸發
       重算（``resolve_run_locations`` 由呼叫端在下一次寫入/API 呼叫時才會
       執行），沒有衝突訊號可以回填，維持 0 是安全的起始狀態。
    4. L3：``idx_items_location``（``items.location_id`` 這個 v4 之前的舊
       單一外鍵欄位的索引）是死索引——這個欄位 v5 之後就不再讀寫，
       ``SCHEMA_SQL`` 也已經不再建立這個索引，這裡把既有資料庫上殘留的
       索引一併 DROP 掉。
    """
    if "location_source" not in _column_names(conn, "sightings"):
        conn.execute("ALTER TABLE sightings ADD COLUMN location_source TEXT NULL")
        conn.execute(
            "UPDATE sightings SET location_source = 'manual' "
            "WHERE location_id IS NOT NULL AND location_presumed = 0"
        )
        conn.execute(
            "UPDATE sightings SET location_source = 'derived' "
            "WHERE location_id IS NOT NULL AND location_presumed = 1"
        )
    if "location_conflict" not in _column_names(conn, "sightings"):
        conn.execute("ALTER TABLE sightings ADD COLUMN location_conflict INTEGER NOT NULL DEFAULT 0")
    conn.execute("DROP INDEX IF EXISTS idx_items_location")


def _migrate_v7_add_sighting_review_reason(conn: sqlite3.Connection) -> None:
    """v6 -> v7（Opus 5 review 第五輪，REVIEW-5.md MEDIUM-1/MEDIUM-2）。

    背景：``sightings.needs_review`` 是單一布林旗標，但實際承載四種完全
    不同的語意（低分命中／價格為 0／唯一前綴命中／手動指派的位置後來不再
    是候選點位之一），API 沒有把「是哪一種」傳出來，前端只能用 if-else
    猜——實測猜錯：前綴命中的紀錄（一定有 item_id、location_id 未收斂前為
    NULL）被前端誤判成「手動指派的位置已不在候選池內，已清除」，對一筆
    使用者從未手動指派過的紀錄捏造了理由。

    修法：新增 ``review_reason``（TEXT，可為 NULL，見
    ``app/services.py`` 的 ``REVIEW_REASON_*`` 常數：``"low_score"`` /
    ``"zero_price"`` / ``"prefix_match"`` / ``"location_cleared"``），由
    ``record_sighting`` / ``resolve_run_locations`` 明確算出並寫入，前端
    直接顯示對應文案，不再自己猜。

    既有（升級前）資料庫的既有 ``needs_review=1`` 紀錄**不回填**
    ``review_reason``（維持 NULL）——這批舊資料的 needs_review 可能是低分
    命中、價格 0、或 M2 的位置被清除任何一種，沒有辦法從現有欄位可靠地
    回推是哪一種，寧可誠實地留白（前端顯示通用「待確認」文案），也不要
    用猜測的方式回填一個可能是錯的具體理由——這正是這次要修的問題本身，
    回填錯的理由沒有意義。"""
    if "review_reason" not in _column_names(conn, "sightings"):
        conn.execute("ALTER TABLE sightings ADD COLUMN review_reason TEXT NULL")


def _migrate_v8_run_economics(conn: sqlite3.Connection) -> None:
    """v7 -> v8：每場收益計算需要保存當時的選項與設定快照。

    ``cutter_mode`` 對既有場次刻意維持 NULL，代表「未設定」：舊資料沒有
    足夠資訊判斷當時是免費取得、直接購買或完全沒拿切割器，不能在升級時
    擅自扣掉成本。新場次由 API 用設定頁的預設值建立為 ``purchased``。

    郵局車不是一般展品目錄的一部分（沒有地圖點位、OCR 去重或輪換池語意），
    因此保存成 run 的唯一特殊收益欄位；最佳化時再合成一個 30% 候選物品。
    """
    columns = _column_names(conn, "runs")
    if "primary_bonus_4x" not in columns:
        conn.execute("ALTER TABLE runs ADD COLUMN primary_bonus_4x INTEGER NOT NULL DEFAULT 0")
    if "cutter_mode" not in columns:
        conn.execute("ALTER TABLE runs ADD COLUMN cutter_mode TEXT NULL")
    if "cutter_cost" not in columns:
        conn.execute("ALTER TABLE runs ADD COLUMN cutter_cost INTEGER NOT NULL DEFAULT 0")
    if "postal_van_enabled" not in columns:
        conn.execute("ALTER TABLE runs ADD COLUMN postal_van_enabled INTEGER NOT NULL DEFAULT 0")
    if "postal_van_price" not in columns:
        conn.execute("ALTER TABLE runs ADD COLUMN postal_van_price INTEGER NOT NULL DEFAULT 120000")
    if "postal_van_price_confirmed" not in columns:
        conn.execute(
            "ALTER TABLE runs ADD COLUMN postal_van_price_confirmed INTEGER NOT NULL DEFAULT 0"
        )


def _migrate_v9_item_eligibility_flags(conn: sqlite3.Connection) -> None:
    """v8 -> v9：展品主檔新增組隊與切割器資格旗標。

    這兩個欄位刻意只存在於 ``items`` 主檔，不寫進 sightings 快照：使用者
    更正展品規則後，進行中與歷史清單都應反映最新主檔。SQLite 對既有列套用
    ``NOT NULL DEFAULT 0``，因此既有展品一律安全地維持 false；每欄先檢查，
    讓 migration 在意外重跑時仍是冪等的。
    """
    columns = _column_names(conn, "items")
    if "requires_two_players" not in columns:
        conn.execute(
            "ALTER TABLE items ADD COLUMN requires_two_players INTEGER NOT NULL DEFAULT 0"
        )
    if "requires_cutter" not in columns:
        conn.execute(
            "ALTER TABLE items ADD COLUMN requires_cutter INTEGER NOT NULL DEFAULT 0"
        )


def _migrate_v10_location_eligibility_flags(conn: sqlite3.Connection) -> None:
    """v9 -> v10：資格規則的權威由展品移到點位。

    「是否需要兩人」及「是否需要切割器」取決於實際展品所在的點位，而不是
    展品名稱。``items`` 上的 v9 欄位刻意保留：沒有任何候選點位的舊展品仍可
    用它們當 legacy fallback，也不會讓舊版 API/預設檔立即失效；但只要
    sighting 已知（或能從輪換池推定）點位，規則一律讀 ``locations``。

    既有資料沒有足夠資訊把同一展品的兩種規則拆回各個點位，因此採保守回填：
    每個點位的每一欄取其 item_locations 輪換池中舊 item 欄位的 OR。這保證
    升級後不會把原本受限制的任何舊展品錯放成可取得；使用者可再依實際門鎖/
    展櫃位置逐點修正。
    """
    conn.execute(
        """CREATE TABLE IF NOT EXISTS schema_migration_state (
               key TEXT PRIMARY KEY,
               value TEXT NOT NULL
           )"""
    )
    columns = _column_names(conn, "locations")
    needs_two_players_backfill = "requires_two_players" not in columns
    needs_cutter_backfill = "requires_cutter" not in columns
    if needs_two_players_backfill:
        conn.execute(
            "ALTER TABLE locations ADD COLUMN requires_two_players INTEGER NOT NULL DEFAULT 0"
        )
    if needs_cutter_backfill:
        conn.execute(
            "ALTER TABLE locations ADD COLUMN requires_cutter INTEGER NOT NULL DEFAULT 0"
        )

    # A deployment can have partially applied the v10 DDL before its
    # user_version was advanced (for example, one column already exists with
    # the default zero).  Column existence is therefore not a sufficient
    # completion marker.  Run the conservative OR exactly once, then record a
    # durable marker so an accidental later rerun cannot overwrite a user's
    # point-level false correction.
    marker = conn.execute(
        "SELECT value FROM schema_migration_state WHERE key = 'v10_location_eligibility_backfill'"
    ).fetchone()
    if marker is not None:
        return

    # MAX(existing, legacy_pool_OR) preserves a pre-created true value while
    # recovering restrictions from old item-level flags.  EXISTS rather than
    # SUM keeps this correct for empty pools and old SQLite versions.
    conn.execute(
        """UPDATE locations
           SET requires_two_players = MAX(
                 COALESCE(requires_two_players, 0),
                 CASE WHEN EXISTS (
                     SELECT 1
                     FROM item_locations il
                     JOIN items i ON i.id = il.item_id
                     WHERE il.location_id = locations.id
                       AND COALESCE(i.requires_two_players, 0) != 0
                 ) THEN 1 ELSE 0 END
               )"""
    )
    conn.execute(
        """UPDATE locations
           SET requires_cutter = MAX(
                 COALESCE(requires_cutter, 0),
                 CASE WHEN EXISTS (
                     SELECT 1
                     FROM item_locations il
                     JOIN items i ON i.id = il.item_id
                     WHERE il.location_id = locations.id
                       AND COALESCE(i.requires_cutter, 0) != 0
                 ) THEN 1 ELSE 0 END
               )"""
    )
    conn.execute(
        """INSERT INTO schema_migration_state(key, value)
           VALUES ('v10_location_eligibility_backfill', 'complete')"""
    )


# 版本號 -> 升級函式。升級到版本 N 的函式負責把資料庫從「版本 N-1 的形狀」
# 改成「版本 N 的形狀」。
_MIGRATIONS = {
    2: _migrate_v2_add_run_uid,
    3: _migrate_v3_add_sighting_needs_review,
    4: _migrate_v4_add_sighting_has_shot,
    5: _migrate_v5_item_location_pools,
    6: _migrate_v6_location_source_and_conflict,
    7: _migrate_v7_add_sighting_review_reason,
    8: _migrate_v8_run_economics,
    9: _migrate_v9_item_eligibility_flags,
    10: _migrate_v10_location_eligibility_flags,
}

SCHEMA_VERSION = 10


def _connect(db_path: PathLike) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False：每個連線只在單一 request 生命週期內使用，
    # 但 FastAPI 對 async endpoint 可能在事件迴圈執行緒建立連線、
    # 於 threadpool 執行緒使用（反之亦然），故需放寬同執行緒限制。
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_connection(db_path: PathLike) -> sqlite3.Connection:
    """開啟一個 sqlite3 連線並套用建議 pragma，回傳前保證 schema 已存在且是最新版本。

    這個函式會執行完整的 schema 建立 + migration，因此比較「重」，只應該在
    每個 process 對某個 db 檔案的第一次連線時呼叫一次（見 ``app/api.py`` 的
    lifespan）。同一個 db 檔案之後每個 request 的連線請改用 ``open_connection``
    （M5：避免每個 request 都重跑一次 DDL/migration）。測試與腳本沒有「lifespan
    只跑一次」的場景，統一呼叫這個函式即可，反覆呼叫是安全的（都是 idempotent）。
    """
    conn = _connect(db_path)
    init_db(conn)
    return conn


def open_connection(db_path: PathLike) -> sqlite3.Connection:
    """開啟一個 sqlite3 連線，*不*重跑 schema/migration（假設呼叫端已經在
    這個 process 對同一個 db 檔案呼叫過一次 ``get_connection``）。

    給 API 每個 request 的 ``Depends(get_conn)`` 用（M5）。
    """
    return _connect(db_path)


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    current_version = conn.execute("PRAGMA user_version").fetchone()[0]
    for version in range(current_version + 1, SCHEMA_VERSION + 1):
        migrate = _MIGRATIONS.get(version)
        if migrate is not None:
            migrate(conn)
        conn.execute(f"PRAGMA user_version = {version}")
        conn.commit()


def _row(row: Optional[sqlite3.Row]) -> Optional[dict[str, Any]]:
    return dict(row) if row is not None else None


def _rows(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# locations
# ---------------------------------------------------------------------------

def list_locations(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    cur = conn.execute("SELECT * FROM locations ORDER BY id")
    return [_location_to_view(location) for location in _rows(cur.fetchall())]


def get_location(conn: sqlite3.Connection, location_id: int) -> Optional[dict[str, Any]]:
    cur = conn.execute("SELECT * FROM locations WHERE id = ?", (location_id,))
    location = _row(cur.fetchone())
    return _location_to_view(location) if location is not None else None


def get_location_by_name(conn: sqlite3.Connection, name: str) -> Optional[dict[str, Any]]:
    cur = conn.execute("SELECT * FROM locations WHERE name = ?", (name,))
    location = _row(cur.fetchone())
    return _location_to_view(location) if location is not None else None


def _location_to_view(location: dict[str, Any]) -> dict[str, Any]:
    """Normalize SQLite integer booleans at the API/consumer boundary."""
    location["show_on_map"] = bool(location.get("show_on_map", 0))
    location["requires_two_players"] = bool(location.get("requires_two_players", 0))
    location["requires_cutter"] = bool(location.get("requires_cutter", 0))
    return location


def create_location(
    conn: sqlite3.Connection,
    name: str,
    floor: str,
    x: Optional[float] = None,
    y: Optional[float] = None,
    show_on_map: bool = True,
    requires_two_players: bool = False,
    requires_cutter: bool = False,
    commit: bool = True,
) -> dict[str, Any]:
    cur = conn.execute(
        """INSERT INTO locations
           (name, floor, x, y, show_on_map, requires_two_players, requires_cutter)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            name, floor, x, y, 1 if show_on_map else 0,
            1 if requires_two_players else 0,
            1 if requires_cutter else 0,
        ),
    )
    if commit:
        conn.commit()
    return get_location(conn, cur.lastrowid)  # type: ignore[return-value]


def update_location(
    conn: sqlite3.Connection, location_id: int, commit: bool = True, **fields: Any
) -> Optional[dict[str, Any]]:
    allowed = {
        "name", "floor", "x", "y", "show_on_map",
        "requires_two_players", "requires_cutter",
    }
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return get_location(conn, location_id)
    for bool_field in ("show_on_map", "requires_two_players", "requires_cutter"):
        if bool_field in updates:
            updates[bool_field] = 1 if updates[bool_field] else 0
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    values = list(updates.values()) + [location_id]
    conn.execute(f"UPDATE locations SET {set_clause} WHERE id = ?", values)
    if commit:
        conn.commit()
    return get_location(conn, location_id)


def delete_location(conn: sqlite3.Connection, location_id: int) -> bool:
    # 增補（共用輪換池）：先清掉這個點位在 item_locations 的所有成員關係
    # （否則 FK 約束會擋掉下面的 DELETE FROM locations），再把這個場次裡
    # 已經指向這個點位的 sighting.location_id 清成 NULL（同一個理由——
    # sightings.location_id 也有 REFERENCES locations(id)）。歷史 sighting
    # 本身（item_id/price 等）完全不受影響，只是「位置」這個維度變成未知，
    # 使用者可以事後重新手動指派。
    conn.execute("DELETE FROM item_locations WHERE location_id = ?", (location_id,))
    conn.execute(
        "UPDATE sightings SET location_id = NULL, location_presumed = 0 WHERE location_id = ?",
        (location_id,),
    )
    cur = conn.execute("DELETE FROM locations WHERE id = ?", (location_id,))
    conn.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# items ↔ locations（共用輪換池：多對多，唯一事實來源）
# ---------------------------------------------------------------------------

def get_item_location_ids(conn: sqlite3.Connection, item_id: int) -> list[int]:
    """回傳這個展品目前所屬的所有點位 id（輪換池成員），依 id 排序以確保
    穩定、可重現的順序（供 services.resolve_run_locations 的推定分配用）。"""
    cur = conn.execute(
        "SELECT location_id FROM item_locations WHERE item_id = ? ORDER BY location_id", (item_id,)
    )
    return [row["location_id"] for row in cur.fetchall()]


def _item_location_ids_map(conn: sqlite3.Connection) -> dict[int, list[int]]:
    """一次查出所有 item -> [location_id,...] 的對應，供 list_items()/
    stats 等需要批次組裝的呼叫端使用，避免每個展品各自查一次 N+1。"""
    cur = conn.execute("SELECT item_id, location_id FROM item_locations ORDER BY item_id, location_id")
    out: dict[int, list[int]] = {}
    for row in cur.fetchall():
        out.setdefault(row["item_id"], []).append(row["location_id"])
    return out


def list_items_for_location(conn: sqlite3.Connection, location_id: int) -> list[dict[str, Any]]:
    """這個點位的輪換池成員（哪些展品可能出現在這個點位）。"""
    cur = conn.execute(
        """SELECT i.* FROM items i
           JOIN item_locations il ON il.item_id = i.id
           WHERE il.location_id = ?
           ORDER BY i.id""",
        (location_id,),
    )
    items = _rows(cur.fetchall())
    loc_map = _item_location_ids_map(conn)
    for it in items:
        it["location_ids"] = loc_map.get(it["id"], [])
        _item_to_view(it)
    return items


def set_item_locations(
    conn: sqlite3.Connection, item_id: int, location_ids: list[int], commit: bool = True
) -> list[int]:
    """整批覆寫這個展品的輪換池成員關係（先清空再重建），呼叫端負責確保
    ``location_ids`` 裡的每個 id 都是合法存在的點位（API 層驗證）。"""
    conn.execute("DELETE FROM item_locations WHERE item_id = ?", (item_id,))
    seen: set[int] = set()
    for loc_id in location_ids or []:
        if loc_id in seen:
            continue
        seen.add(loc_id)
        conn.execute(
            "INSERT INTO item_locations (item_id, location_id) VALUES (?, ?)", (item_id, loc_id)
        )
    if commit:
        conn.commit()
    return get_item_location_ids(conn, item_id)


# ---------------------------------------------------------------------------
# items
# ---------------------------------------------------------------------------

def _item_to_view(item: dict[str, Any]) -> dict[str, Any]:
    """L3：``items.location_id`` 是 v4 之前「展品隸屬單一點位」的舊事實
    來源，v5 之後不再讀取也不再寫入（見 ``item_locations`` 表），但值仍
    留在資料庫欄位裡（永遠是升級當下回填 ``item_locations`` 前的舊值，
    之後完全不會再被寫入，也就不會反映展品目前真正的輪換池）。回傳給
    前端的展品 dict 卻仍然帶著這個 key，前端/呼叫端如果誤讀就會拿到一個
    停用、可能過期的值。展品的所屬點位一律看 ``location_ids``（複數，
    來自 item_locations），這裡把這個死欄位從回傳的 dict 中拿掉。"""
    item.pop("location_id", None)
    item["requires_two_players"] = bool(item.get("requires_two_players", 0))
    item["requires_cutter"] = bool(item.get("requires_cutter", 0))
    return item


def list_items(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    cur = conn.execute("SELECT * FROM items ORDER BY id")
    items = _rows(cur.fetchall())
    loc_map = _item_location_ids_map(conn)
    for it in items:
        it["location_ids"] = loc_map.get(it["id"], [])
        _item_to_view(it)
    return items


def get_item(conn: sqlite3.Connection, item_id: int) -> Optional[dict[str, Any]]:
    cur = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,))
    row = _row(cur.fetchone())
    if row is not None:
        row["location_ids"] = get_item_location_ids(conn, item_id)
        _item_to_view(row)
    return row


def get_item_by_name(conn: sqlite3.Connection, name: str) -> Optional[dict[str, Any]]:
    cur = conn.execute("SELECT * FROM items WHERE name = ?", (name,))
    row = _row(cur.fetchone())
    if row is not None:
        row["location_ids"] = get_item_location_ids(conn, row["id"])
        _item_to_view(row)
    return row


def create_item(
    conn: sqlite3.Connection,
    name: str,
    location_ids: Optional[list[int]] = None,
    bag_pct: float = 0.0,
    type_: str = "secondary",
    requires_two_players: bool = False,
    requires_cutter: bool = False,
    commit: bool = True,
) -> dict[str, Any]:
    # 增補（共用輪換池）：items.location_id 這個舊欄位不再寫入（一律留
    # NULL），展品所屬的點位只透過 item_locations 這張 join table 表達，
    # 一個展品可以一次屬於多個（或 0 個）點位的輪換池。
    cur = conn.execute(
        """INSERT INTO items
           (name, bag_pct, type, requires_two_players, requires_cutter)
           VALUES (?, ?, ?, ?, ?)""",
        (name, bag_pct, type_, 1 if requires_two_players else 0, 1 if requires_cutter else 0),
    )
    item_id = cur.lastrowid
    if location_ids:
        set_item_locations(conn, item_id, location_ids, commit=False)  # type: ignore[arg-type]
    if commit:
        conn.commit()
    return get_item(conn, item_id)  # type: ignore[return-value]


def update_item(
    conn: sqlite3.Connection, item_id: int, commit: bool = True, **fields: Any
) -> Optional[dict[str, Any]]:
    # 增補（共用輪換池）：location_ids（list）取代舊的單一 location_id——
    # 有帶這個 key 就整批覆寫這個展品的輪換池成員關係（見
    # set_item_locations），跟 name/bag_pct/type 這些純欄位更新分開處理。
    # 用 sentinel 分辨「呼叫端根本沒帶 location_ids」跟「呼叫端故意傳
    # location_ids=[]（清空輪換池）」——後者不能被 `is not None` 誤判成
    # 前者以外的情況而跳過更新（None 才代表沒帶；[] 是合法的「清空」）。
    _UNSET = object()
    location_ids = fields.pop("location_ids", _UNSET)
    allowed = {"name", "bag_pct", "type", "requires_two_players", "requires_cutter"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    for bool_field in ("requires_two_players", "requires_cutter"):
        if bool_field in updates:
            updates[bool_field] = 1 if updates[bool_field] else 0
    if updates:
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        values = list(updates.values()) + [item_id]
        conn.execute(f"UPDATE items SET {set_clause} WHERE id = ?", values)
    if location_ids is not _UNSET:
        set_item_locations(conn, item_id, location_ids or [], commit=False)
    if commit:
        conn.commit()
    return get_item(conn, item_id)


def delete_item(conn: sqlite3.Connection, item_id: int) -> bool:
    """刪除展品。若有偵察紀錄掛在這個展品下，先把那些紀錄的 ``item_id`` 清成
    NULL、``raw_text`` 補回展品名稱，保留歷史樣本（H3）；否則 FK 約束會讓
    DELETE 直接丟 IntegrityError -> 500。增補（共用輪換池）：同時清掉
    item_locations 裡這個展品的所有成員關係（否則 FK 約束一樣會擋 DELETE）；
    sighting 本身的 location_id 不動——那筆紀錄「曾經在這個位置看到過
    什麼」的事實不因為展品目錄被刪除而改變，只是 item_id 變成未比對。"""
    item = get_item(conn, item_id)
    if item is None:
        return False
    conn.execute("DELETE FROM item_locations WHERE item_id = ?", (item_id,))
    conn.execute(
        "UPDATE sightings SET item_id = NULL, raw_text = ? WHERE item_id = ?",
        (item["name"], item_id),
    )
    cur = conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
    conn.commit()
    return cur.rowcount > 0


def list_items_by_type(conn: sqlite3.Connection, type_: str) -> list[dict[str, Any]]:
    cur = conn.execute("SELECT * FROM items WHERE type = ? ORDER BY id", (type_,))
    items = _rows(cur.fetchall())
    loc_map = _item_location_ids_map(conn)
    for it in items:
        it["location_ids"] = loc_map.get(it["id"], [])
        _item_to_view(it)
    return items


# ---------------------------------------------------------------------------
# runs
# ---------------------------------------------------------------------------

def list_runs(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    cur = conn.execute("SELECT * FROM runs ORDER BY id DESC")
    return _rows(cur.fetchall())


def get_run(conn: sqlite3.Connection, run_id: int) -> Optional[dict[str, Any]]:
    cur = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,))
    return _row(cur.fetchone())


def get_run_by_uid(conn: sqlite3.Connection, uid: str) -> Optional[dict[str, Any]]:
    cur = conn.execute("SELECT * FROM runs WHERE uid = ?", (uid,))
    return _row(cur.fetchone())


def get_active_run(conn: sqlite3.Connection) -> Optional[dict[str, Any]]:
    cur = conn.execute(
        "SELECT * FROM runs WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1"
    )
    return _row(cur.fetchone())


def create_run(
    conn: sqlite3.Connection,
    started_at: str,
    players: int = 1,
    note: str = "",
    uid: Optional[str] = None,
    primary_bonus_4x: bool = False,
    cutter_mode: Optional[str] = None,
    cutter_cost: int = 0,
    postal_van_enabled: bool = False,
    postal_van_price: int = 120000,
    postal_van_price_confirmed: bool = False,
    commit: bool = True,
) -> dict[str, Any]:
    run_uid = uid or str(uuid.uuid4())
    cur = conn.execute(
        """INSERT INTO runs
           (started_at, players, note, uid, primary_bonus_4x, cutter_mode,
            cutter_cost, postal_van_enabled, postal_van_price,
            postal_van_price_confirmed)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            started_at,
            players,
            note,
            run_uid,
            1 if primary_bonus_4x else 0,
            cutter_mode,
            cutter_cost,
            1 if postal_van_enabled else 0,
            postal_van_price,
            1 if postal_van_price_confirmed else 0,
        ),
    )
    if commit:
        conn.commit()
    return get_run(conn, cur.lastrowid)  # type: ignore[return-value]


def end_run(
    conn: sqlite3.Connection, run_id: int, ended_at: str, commit: bool = True
) -> Optional[dict[str, Any]]:
    conn.execute("UPDATE runs SET ended_at = ? WHERE id = ?", (ended_at, run_id))
    if commit:
        conn.commit()
    return get_run(conn, run_id)


def end_all_active_runs(
    conn: sqlite3.Connection, ended_at: str, commit: bool = True
) -> int:
    """結束資料庫裡所有未結束場次，回傳受影響筆數。

    正常 UI 只允許一個 active run，但舊版/手動資料可能留下多筆；程式重啟
    時依產品規則全部視為已結束，不能只關最新一筆。
    """
    cur = conn.execute(
        "UPDATE runs SET ended_at = ? WHERE ended_at IS NULL",
        (ended_at,),
    )
    if commit:
        conn.commit()
    return cur.rowcount


def update_run(
    conn: sqlite3.Connection, run_id: int, commit: bool = True, **fields: Any
) -> Optional[dict[str, Any]]:
    allowed = {
        "primary_name",
        "primary_price",
        "primary_bonus_4x",
        "players",
        "note",
        "started_at",
        "ended_at",
        "cutter_mode",
        "cutter_cost",
        "postal_van_enabled",
        "postal_van_price",
        "postal_van_price_confirmed",
    }
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return get_run(conn, run_id)
    for bool_field in (
        "primary_bonus_4x",
        "postal_van_enabled",
        "postal_van_price_confirmed",
    ):
        if bool_field in updates:
            updates[bool_field] = 1 if updates[bool_field] else 0
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    values = list(updates.values()) + [run_id]
    conn.execute(f"UPDATE runs SET {set_clause} WHERE id = ?", values)
    if commit:
        conn.commit()
    return get_run(conn, run_id)


def delete_run(conn: sqlite3.Connection, run_id: int) -> bool:
    conn.execute("DELETE FROM sightings WHERE run_id = ?", (run_id,))
    cur = conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))
    conn.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# sightings
# ---------------------------------------------------------------------------

def list_sightings_by_run(conn: sqlite3.Connection, run_id: int) -> list[dict[str, Any]]:
    # M1：recorded_at 只有秒精度，同秒多筆時 SQLite 不保證排序穩定（``ORDER
    # BY recorded_at`` 單一鍵在值相同時的相對順序未定義）。加上 ``uid`` 當
    # tie-breaker——uid 是建立時就固定的 UUID 字串，讓同秒的多筆紀錄之間
    # 有一個穩定、可重現的順序，供 services.resolve_run_locations 的排除法/
    # 推定分配依賴這個順序時不會因為 SQLite 內部實作細節而每次跑出不同結果。
    cur = conn.execute(
        "SELECT * FROM sightings WHERE run_id = ? ORDER BY recorded_at, uid", (run_id,)
    )
    return _rows(cur.fetchall())


def get_sighting(conn: sqlite3.Connection, uid: str) -> Optional[dict[str, Any]]:
    cur = conn.execute("SELECT * FROM sightings WHERE uid = ?", (uid,))
    return _row(cur.fetchone())


def find_sighting_by_run_item(
    conn: sqlite3.Connection, run_id: int, item_id: int
) -> Optional[dict[str, Any]]:
    cur = conn.execute(
        "SELECT * FROM sightings WHERE run_id = ? AND item_id = ?", (run_id, item_id)
    )
    return _row(cur.fetchone())


def find_sighting_by_run_location(
    conn: sqlite3.Connection, run_id: int, location_id: int
) -> Optional[dict[str, Any]]:
    """找出這個場次裡目前指派在 ``location_id`` 這個點位的 sighting（用
    sighting 自己的 ``location_id`` 欄位，不再透過 item 反推——一個點位的
    候選展品現在可能來自共用池，item 不再能唯一決定位置）。

    REVIEW-4 H3：這裡原本沒有任何呼叫端（REVIEW-4 L4 一度建議直接刪除）。
    修 H3（手動指派/對調前檢查該點位本場次是否已被別筆佔用）時發現這正是
    需要的查詢——``app/api.py`` 的 ``PUT /api/sightings/{uid}`` 與
    ``POST /api/sightings/{uid}/swap-location`` 都用它檢查衝突，因此保留、
    不刪除。"""
    cur = conn.execute(
        "SELECT * FROM sightings WHERE run_id = ? AND location_id = ?", (run_id, location_id)
    )
    return _row(cur.fetchone())


def find_unmatched_sighting_by_normalized_raw(
    conn: sqlite3.Connection, run_id: int, normalized_raw_text: str, normalize_fn
) -> Optional[dict[str, Any]]:
    """M10：同場次裡，未比對到展品（item_id IS NULL）的 sighting，用 normalize
    後的 raw_text 去重，避免同一個沒被目錄涵蓋的 OCR 誤讀重複產生多筆待手動
    指派的紀錄。"""
    for s in list_sightings_by_run(conn, run_id):
        if s["item_id"] is None and normalize_fn(s["raw_text"]) == normalized_raw_text:
            return s
    return None


def create_sighting(
    conn: sqlite3.Connection,
    uid: str,
    run_id: int,
    recorded_at: str,
    item_id: Optional[int] = None,
    raw_text: str = "",
    price: int = 0,
    is_requested: bool = False,
    source: str = "manual",
    needs_review: bool = False,
    has_shot: bool = False,
    location_id: Optional[int] = None,
    location_presumed: bool = False,
    location_source: Optional[str] = None,
    location_conflict: bool = False,
    review_reason: Optional[str] = None,
    commit: bool = True,
) -> dict[str, Any]:
    conn.execute(
        """INSERT INTO sightings
           (uid, run_id, item_id, raw_text, price, is_requested, recorded_at, source, needs_review, has_shot,
            location_id, location_presumed, location_source, location_conflict, review_reason)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            uid,
            run_id,
            item_id,
            raw_text,
            price,
            1 if is_requested else 0,
            recorded_at,
            source,
            1 if needs_review else 0,
            1 if has_shot else 0,
            location_id,
            1 if location_presumed else 0,
            location_source,
            1 if location_conflict else 0,
            review_reason,
        ),
    )
    if commit:
        conn.commit()
    return get_sighting(conn, uid)  # type: ignore[return-value]


def update_sighting(
    conn: sqlite3.Connection, uid: str, commit: bool = True, **fields: Any
) -> Optional[dict[str, Any]]:
    allowed = {
        "item_id",
        "raw_text",
        "price",
        "is_requested",
        "recorded_at",
        "source",
        "needs_review",
        "has_shot",
        "location_id",
        "location_presumed",
        "location_source",
        "location_conflict",
        "review_reason",
    }
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return get_sighting(conn, uid)
    if "is_requested" in updates:
        updates["is_requested"] = 1 if updates["is_requested"] else 0
    if "needs_review" in updates:
        updates["needs_review"] = 1 if updates["needs_review"] else 0
    if "has_shot" in updates:
        updates["has_shot"] = 1 if updates["has_shot"] else 0
    if "location_presumed" in updates:
        updates["location_presumed"] = 1 if updates["location_presumed"] else 0
    if "location_conflict" in updates:
        updates["location_conflict"] = 1 if updates["location_conflict"] else 0
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    values = list(updates.values()) + [uid]
    conn.execute(f"UPDATE sightings SET {set_clause} WHERE uid = ?", values)
    if commit:
        conn.commit()
    return get_sighting(conn, uid)


def delete_sighting(conn: sqlite3.Connection, uid: str) -> bool:
    cur = conn.execute("DELETE FROM sightings WHERE uid = ?", (uid,))
    conn.commit()
    return cur.rowcount > 0


def list_all_sightings(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    cur = conn.execute("SELECT * FROM sightings ORDER BY recorded_at, uid")
    return _rows(cur.fetchall())
