"""M4/M8：PRAGMA user_version migration —— 舊 schema DB（user_version=0、
runs 表沒有 uid 欄位）開啟時要自動升級，且既有資料完好無缺。"""
from __future__ import annotations

import sqlite3

from app import db

OLD_SCHEMA_SQL = """
CREATE TABLE locations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    floor TEXT NOT NULL CHECK (floor IN ('B1F', '2F', 'VAULT')),
    x REAL NULL,
    y REAL NULL,
    show_on_map INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    location_id INTEGER NULL REFERENCES locations(id),
    bag_pct REAL NOT NULL DEFAULT 0,
    type TEXT NOT NULL CHECK (type IN ('secondary', 'primary')) DEFAULT 'secondary'
);

CREATE TABLE runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    ended_at TEXT NULL,
    primary_name TEXT NULL,
    primary_price INTEGER NOT NULL DEFAULT 0,
    players INTEGER NOT NULL DEFAULT 1,
    note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE sightings (
    uid TEXT PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    item_id INTEGER NULL REFERENCES items(id),
    raw_text TEXT NOT NULL DEFAULT '',
    price INTEGER NOT NULL DEFAULT 0,
    is_requested INTEGER NOT NULL DEFAULT 0,
    recorded_at TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('ocr', 'manual')) DEFAULT 'manual'
);
"""


def _make_legacy_db(path) -> sqlite3.Connection:
    """建立一份「升級前」的舊資料庫：user_version=0，runs 沒有 uid 欄位，
    sightings 沒有 needs_review 欄位，且已經有真實資料（模擬既有使用者）。"""
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(OLD_SCHEMA_SQL)
    conn.execute(
        "INSERT INTO locations (name, floor, x, y) VALUES ('B1F-A', 'B1F', 0.1, 0.2)"
    )
    conn.execute(
        "INSERT INTO items (name, location_id, bag_pct, type) VALUES ('女公爵', 1, 20.0, 'secondary')"
    )
    conn.execute(
        "INSERT INTO runs (started_at, primary_name, players, note) VALUES ('2026-07-01T10:00:00', '舊資料場次', 2, '備份測試')"
    )
    conn.execute(
        """INSERT INTO sightings (uid, run_id, item_id, raw_text, price, is_requested, recorded_at, source)
           VALUES ('old-uid-1', 1, 1, '', 107500, 1, '2026-07-01T10:05:00', 'manual')"""
    )
    conn.commit()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
    conn.close()
    return path


def test_legacy_db_is_upgraded_on_open_and_data_is_intact(tmp_path):
    db_path = tmp_path / "legacy.db"
    _make_legacy_db(db_path)

    conn = db.get_connection(db_path)
    try:
        # user_version 升到最新，且是「升級」而不是重建（資料還在）。
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION

        locations = db.list_locations(conn)
        assert len(locations) == 1
        assert locations[0]["name"] == "B1F-A"

        items = db.list_items(conn)
        assert len(items) == 1
        assert items[0]["name"] == "女公爵"

        runs = db.list_runs(conn)
        assert len(runs) == 1
        assert runs[0]["note"] == "備份測試"
        # M8：既有 run 補上了一個新 uid（不是 NULL/空字串），且彼此不同。
        assert runs[0]["uid"]
        # v8：舊場次無法推回當時的切割器取得方式，必須保守地維持未設定，
        # 不能擅自套用新場次的 $70,000 購買預設。
        assert runs[0]["cutter_mode"] is None
        assert runs[0]["cutter_cost"] == 0
        assert runs[0]["primary_bonus_4x"] == 0
        assert runs[0]["postal_van_enabled"] == 0

        sightings = db.list_all_sightings(conn)
        assert len(sightings) == 1
        assert sightings[0]["uid"] == "old-uid-1"
        assert sightings[0]["price"] == 107500
        # M4：sightings 新欄位 needs_review 有預設值，不是升級失敗的 NULL。
        assert sightings[0]["needs_review"] == 0
    finally:
        conn.close()


def test_legacy_db_run_uid_is_unique_and_usable_for_lookup(tmp_path):
    db_path = tmp_path / "legacy2.db"
    _make_legacy_db(db_path)

    conn = db.get_connection(db_path)
    try:
        run = db.list_runs(conn)[0]
        found = db.get_run_by_uid(conn, run["uid"])
        assert found is not None
        assert found["id"] == run["id"]
    finally:
        conn.close()


def test_reopening_already_migrated_db_is_idempotent(tmp_path):
    db_path = tmp_path / "twice.db"
    _make_legacy_db(db_path)

    conn1 = db.get_connection(db_path)
    run_uid_first_open = db.list_runs(conn1)[0]["uid"]
    conn1.close()

    # 第二次開啟（例如程式重啟）不應該再次改動已經升級過的資料/uid。
    conn2 = db.get_connection(db_path)
    try:
        assert conn2.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        run_uid_second_open = db.list_runs(conn2)[0]["uid"]
        assert run_uid_second_open == run_uid_first_open
        assert len(db.list_all_sightings(conn2)) == 1
    finally:
        conn2.close()


def test_fresh_db_reaches_latest_schema_version(tmp_path):
    conn = db.get_connection(tmp_path / "fresh.db")
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(runs)").fetchall()}
        assert "uid" in cols
        assert {
            "primary_bonus_4x",
            "cutter_mode",
            "cutter_cost",
            "postal_van_enabled",
            "postal_van_price",
            "postal_van_price_confirmed",
        }.issubset(cols)
        cols_sightings = {row["name"] for row in conn.execute("PRAGMA table_info(sightings)").fetchall()}
        assert "needs_review" in cols_sightings
        assert "has_shot" in cols_sightings
    finally:
        conn.close()


def test_legacy_db_upgrade_adds_has_shot_column_defaulting_zero(tmp_path):
    """增補（截圖佐證）v3 -> v4：既有（升級前）資料庫的既有 sighting 本來就
    沒有截圖，升級後 ``has_shot`` 應該預設為 0，不是升級失敗留下的 NULL。"""
    db_path = tmp_path / "legacy3.db"
    _make_legacy_db(db_path)

    conn = db.get_connection(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        sightings = db.list_all_sightings(conn)
        assert len(sightings) == 1
        assert sightings[0]["has_shot"] == 0
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 增補（共用輪換池與位置推定）v4 -> v5：item_locations 回填 + sightings 新欄位
# ---------------------------------------------------------------------------

def _make_v4_db(path) -> None:
    """建立一份「v4（截圖佐證之後、共用輪換池之前）」的舊資料庫：
    items.location_id 是舊的單一外鍵，sightings 沒有 location_id/
    location_presumed 欄位，但已經有真實資料（模擬既有使用者）。"""
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(OLD_SCHEMA_SQL)
    conn.execute("ALTER TABLE sightings ADD COLUMN needs_review INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE sightings ADD COLUMN has_shot INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE runs ADD COLUMN uid TEXT")
    conn.execute("UPDATE runs SET uid = 'legacy-run-uid'")
    conn.execute("CREATE UNIQUE INDEX idx_runs_uid ON runs(uid)")

    conn.execute("INSERT INTO locations (name, floor, x, y) VALUES ('B1F-A', 'B1F', 0.1, 0.2)")
    conn.execute("INSERT INTO locations (name, floor, x, y) VALUES ('B1F-B', 'B1F', 0.3, 0.2)")
    # 女公爵隸屬 B1F-A（舊的單一外鍵）；古董手鐲沒有點位。
    conn.execute(
        "INSERT INTO items (name, location_id, bag_pct, type) VALUES ('女公爵', 1, 20.0, 'secondary')"
    )
    conn.execute(
        "INSERT INTO items (name, location_id, bag_pct, type) VALUES ('古董手鐲', NULL, 10.0, 'secondary')"
    )
    conn.execute(
        "INSERT INTO runs (started_at, primary_name, players, note, uid) "
        "VALUES ('2026-07-01T10:00:00', '舊資料場次', 2, '備份測試', 'legacy-run-uid')"
    )
    conn.execute(
        """INSERT INTO sightings (uid, run_id, item_id, raw_text, price, is_requested, recorded_at, source, needs_review, has_shot)
           VALUES ('old-uid-1', 1, 1, '', 107500, 1, '2026-07-01T10:05:00', 'manual', 0, 0)"""
    )
    conn.execute(
        """INSERT INTO sightings (uid, run_id, item_id, raw_text, price, is_requested, recorded_at, source, needs_review, has_shot)
           VALUES ('old-uid-2', 1, 2, '', 33000, 0, '2026-07-01T10:06:00', 'manual', 0, 0)"""
    )
    conn.commit()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
    conn.close()


def test_v4_to_v5_backfills_item_locations_from_legacy_column(tmp_path):
    """既有 items.location_id（舊單一外鍵）應該回填成 item_locations 的一筆
    成員關係；沒有點位的展品（item_id=2）不應該產生任何 item_locations 列。"""
    db_path = tmp_path / "v4_to_v5.db"
    _make_v4_db(db_path)

    conn = db.get_connection(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        duchess = db.get_item_by_name(conn, "女公爵")
        loc_a = db.get_location_by_name(conn, "B1F-A")
        assert duchess["location_ids"] == [loc_a["id"]]

        bangle = db.get_item_by_name(conn, "古董手鐲")
        assert bangle["location_ids"] == []
    finally:
        conn.close()


def test_v4_to_v5_backfills_sighting_location_as_confirmed(tmp_path):
    """既有 sighting 依升級前的 item -> location（舊單一外鍵）反推出
    location_id，一律視為**確定**（location_presumed=False）——這些是升級前
    使用者已經看過的資料，不是新策略「推定」出來的，不該顯示成推定。"""
    db_path = tmp_path / "v4_to_v5_sightings.db"
    _make_v4_db(db_path)

    conn = db.get_connection(db_path)
    try:
        s1 = db.get_sighting(conn, "old-uid-1")
        loc_a = db.get_location_by_name(conn, "B1F-A")
        assert s1["location_id"] == loc_a["id"]
        assert s1["location_presumed"] == 0

        # 沒有點位的展品：sighting 的位置維持 NULL，不是升級失敗留下的錯值。
        s2 = db.get_sighting(conn, "old-uid-2")
        assert s2["location_id"] is None
        assert s2["location_presumed"] == 0
    finally:
        conn.close()


def test_v4_to_v5_migration_is_idempotent_on_reopen(tmp_path):
    """重複啟動（同一個 db 檔案第二次開啟）不應該重跑回填、也不應該把
    item_locations 疊出重複列或把資料弄壞。"""
    db_path = tmp_path / "v4_to_v5_twice.db"
    _make_v4_db(db_path)

    conn1 = db.get_connection(db_path)
    duchess_first = db.get_item_by_name(conn1, "女公爵")
    conn1.close()

    conn2 = db.get_connection(db_path)
    try:
        assert conn2.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        duchess_second = db.get_item_by_name(conn2, "女公爵")
        assert duchess_second["location_ids"] == duchess_first["location_ids"]
        # PRIMARY KEY (item_id, location_id) 天然去重：不會因為重複 init_db
        # 而疊出兩筆一模一樣的 item_locations 列。
        rows = conn2.execute("SELECT COUNT(*) AS n FROM item_locations").fetchone()
        assert rows["n"] == 1
    finally:
        conn2.close()


# ---------------------------------------------------------------------------
# REVIEW-4（第四輪）v5 -> v6：location_source / location_conflict 回填
# ---------------------------------------------------------------------------

def _make_v5_db(path) -> None:
    """建立一份「v5（共用輪換池與位置推定剛上線、H1~H3/M1/M2/M6 修復之前）」
    的舊資料庫：sightings 有 location_id/location_presumed，但沒有
    location_source/location_conflict 欄位；已有真實資料，涵蓋「確定」與
    「推定」兩種既有狀態，模擬既有使用者已經用過一陣子共用池功能。"""
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(OLD_SCHEMA_SQL)
    conn.execute("ALTER TABLE sightings ADD COLUMN needs_review INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE sightings ADD COLUMN has_shot INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE runs ADD COLUMN uid TEXT")
    conn.execute("UPDATE runs SET uid = 'legacy-run-uid'")
    conn.execute("CREATE UNIQUE INDEX idx_runs_uid ON runs(uid)")
    conn.execute("ALTER TABLE sightings ADD COLUMN location_id INTEGER NULL REFERENCES locations(id)")
    conn.execute("ALTER TABLE sightings ADD COLUMN location_presumed INTEGER NOT NULL DEFAULT 0")

    conn.execute(
        "CREATE TABLE item_locations (item_id INTEGER NOT NULL, location_id INTEGER NOT NULL, "
        "PRIMARY KEY (item_id, location_id))"
    )
    conn.execute("INSERT INTO locations (name, floor, x, y) VALUES ('A1', 'B1F', 0.1, 0.2)")
    conn.execute("INSERT INTO locations (name, floor, x, y) VALUES ('B1', 'B1F', 0.3, 0.2)")
    conn.execute("INSERT INTO items (name, bag_pct, type) VALUES ('女公爵', 20.0, 'secondary')")
    conn.execute("INSERT INTO items (name, bag_pct, type) VALUES ('古董手鐲', 10.0, 'secondary')")
    conn.execute("INSERT INTO item_locations (item_id, location_id) VALUES (1, 1)")
    conn.execute("INSERT INTO item_locations (item_id, location_id) VALUES (2, 1)")
    conn.execute("INSERT INTO item_locations (item_id, location_id) VALUES (2, 2)")
    conn.execute(
        "INSERT INTO runs (started_at, primary_name, players, note, uid) "
        "VALUES ('2026-07-01T10:00:00', '舊資料場次', 2, '備份測試', 'legacy-run-uid')"
    )
    # 女公爵：唯一候選 A1，v5 認定為「確定」（location_presumed=0）。
    conn.execute(
        """INSERT INTO sightings
           (uid, run_id, item_id, raw_text, price, is_requested, recorded_at, source,
            needs_review, has_shot, location_id, location_presumed)
           VALUES ('old-uid-confirmed', 1, 1, '', 107500, 1, '2026-07-01T10:05:00', 'manual', 0, 0, 1, 0)"""
    )
    # 古董手鐲：v5 的推定分配結果（location_presumed=1）。
    conn.execute(
        """INSERT INTO sightings
           (uid, run_id, item_id, raw_text, price, is_requested, recorded_at, source,
            needs_review, has_shot, location_id, location_presumed)
           VALUES ('old-uid-presumed', 1, 2, '', 33000, 0, '2026-07-01T10:06:00', 'manual', 0, 0, 2, 1)"""
    )
    conn.commit()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
    conn.close()


def test_v5_to_v6_backfills_location_source_from_presumed_flag(tmp_path):
    """既有「確定」（location_presumed=0）的資料一律回填成 manual——這對
    既有資料是保守且安全的選擇：v5 本來就把這些當成不會被覆寫的鎖定值，
    回填成 manual 完全維持既有行為，不會讓舊資料因為升級而突然被重新
    推導/改動。既有「推定」（location_presumed=1）回填成 derived，讓新版
    重算可以在有更多資訊時修正它。"""
    db_path = tmp_path / "v5_to_v6.db"
    _make_v5_db(db_path)

    conn = db.get_connection(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        confirmed = db.get_sighting(conn, "old-uid-confirmed")
        assert confirmed["location_source"] == "manual"
        assert confirmed["location_conflict"] == 0

        presumed = db.get_sighting(conn, "old-uid-presumed")
        assert presumed["location_source"] == "derived"
        assert presumed["location_conflict"] == 0
    finally:
        conn.close()


def test_v5_to_v6_migration_is_idempotent_on_reopen(tmp_path):
    db_path = tmp_path / "v5_to_v6_twice.db"
    _make_v5_db(db_path)

    conn1 = db.get_connection(db_path)
    conn1.close()

    conn2 = db.get_connection(db_path)
    try:
        assert conn2.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        confirmed = db.get_sighting(conn2, "old-uid-confirmed")
        assert confirmed["location_source"] == "manual"
        presumed = db.get_sighting(conn2, "old-uid-presumed")
        assert presumed["location_source"] == "derived"
    finally:
        conn2.close()


def test_v6_drops_dead_items_location_id_index(tmp_path):
    """L3：idx_items_location 是死索引（items.location_id 早在 v5 就不再
    讀寫），v6 升級時應該把既有資料庫上殘留的這個索引 DROP 掉。既有資料庫
    可能是在「SCHEMA_SQL 還會建立這個索引」的舊版程式碼下建立的，這裡手動
    模擬那個殘留狀態（目前的 SCHEMA_SQL 已經不再建立它，見 app/db.py）。"""
    db_path = tmp_path / "v6_drop_index.db"
    _make_v4_db(db_path)
    raw_conn = sqlite3.connect(str(db_path))
    raw_conn.execute("CREATE INDEX idx_items_location ON items(location_id)")
    raw_conn.commit()
    raw_conn.close()

    conn = db.get_connection(db_path)
    try:
        indexes = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
        }
        assert "idx_items_location" not in indexes
    finally:
        conn.close()


def test_fresh_db_v6_schema_has_location_source_and_conflict_columns(tmp_path):
    conn = db.get_connection(tmp_path / "fresh_v6.db")
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(sightings)").fetchall()}
        assert "location_source" in cols
        assert "location_conflict" in cols
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Opus 5 review 第五輪（MEDIUM-1/MEDIUM-2）v6 -> v7：review_reason 新欄位
# ---------------------------------------------------------------------------

def _make_v6_db(path) -> None:
    """建立一份「v6（REVIEW-4 修復完成，review_reason 上線之前）」的舊資料
    庫：sightings 有 location_source/location_conflict，但沒有
    review_reason 欄位；有一筆既有的 needs_review=1 紀錄（模擬既有使用者
    已經有一些「待確認」的紀錄，但那是升級前的資料，沒有 review_reason
    可以回推）。"""
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(OLD_SCHEMA_SQL)
    conn.execute("ALTER TABLE sightings ADD COLUMN needs_review INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE sightings ADD COLUMN has_shot INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE runs ADD COLUMN uid TEXT")
    conn.execute("UPDATE runs SET uid = 'legacy-run-uid'")
    conn.execute("CREATE UNIQUE INDEX idx_runs_uid ON runs(uid)")
    conn.execute("ALTER TABLE sightings ADD COLUMN location_id INTEGER NULL REFERENCES locations(id)")
    conn.execute("ALTER TABLE sightings ADD COLUMN location_presumed INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE sightings ADD COLUMN location_source TEXT NULL")
    conn.execute("ALTER TABLE sightings ADD COLUMN location_conflict INTEGER NOT NULL DEFAULT 0")

    conn.execute(
        "CREATE TABLE item_locations (item_id INTEGER NOT NULL, location_id INTEGER NOT NULL, "
        "PRIMARY KEY (item_id, location_id))"
    )
    conn.execute("INSERT INTO locations (name, floor, x, y) VALUES ('A1', 'B1F', 0.1, 0.2)")
    conn.execute("INSERT INTO items (name, bag_pct, type) VALUES ('女公爵', 20.0, 'secondary')")
    conn.execute("INSERT INTO item_locations (item_id, location_id) VALUES (1, 1)")
    conn.execute(
        "INSERT INTO runs (started_at, primary_name, players, note, uid) "
        "VALUES ('2026-07-01T10:00:00', '舊資料場次', 2, '備份測試', 'legacy-run-uid')"
    )
    # 既有的一筆「待確認」紀錄——升級前沒有 review_reason 這個概念。
    conn.execute(
        """INSERT INTO sightings
           (uid, run_id, item_id, raw_text, price, is_requested, recorded_at, source,
            needs_review, has_shot, location_id, location_presumed, location_source, location_conflict)
           VALUES ('old-uid-needs-review', 1, 1, '', 0, 0, '2026-07-01T10:05:00', 'ocr', 1, 0, 1, 0, 'manual', 0)"""
    )
    conn.commit()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
    conn.close()


def test_v6_to_v7_adds_review_reason_column_without_guessing_existing_data(tmp_path):
    """MEDIUM-2：既有（升級前）needs_review=1 的紀錄沒有辦法可靠回推是哪一種
    理由（低分命中／價格 0／前綴命中／位置被清除都可能），升級時 review_reason
    應該維持 NULL，不做猜測性的回填——寧可前端顯示通用「待確認」文案，也
    不要用可能是錯的具體理由。"""
    db_path = tmp_path / "v6_to_v7.db"
    _make_v6_db(db_path)

    conn = db.get_connection(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(sightings)").fetchall()}
        assert "review_reason" in cols

        s = db.get_sighting(conn, "old-uid-needs-review")
        assert s["needs_review"] == 1
        assert s["review_reason"] is None
    finally:
        conn.close()


def test_v6_to_v7_migration_is_idempotent_on_reopen(tmp_path):
    db_path = tmp_path / "v6_to_v7_twice.db"
    _make_v6_db(db_path)

    conn1 = db.get_connection(db_path)
    conn1.close()

    conn2 = db.get_connection(db_path)
    try:
        assert conn2.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        s = db.get_sighting(conn2, "old-uid-needs-review")
        assert s["review_reason"] is None
    finally:
        conn2.close()


def test_fresh_db_v7_schema_has_review_reason_column(tmp_path):
    conn = db.get_connection(tmp_path / "fresh_v7.db")
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(sightings)").fetchall()}
        assert "review_reason" in cols
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# v9：展品組隊／切割器資格主檔欄位
# ---------------------------------------------------------------------------

def _make_v8_db(path) -> None:
    """建立一份 v8 DB：所有舊 migration 都已完成，只有 v9 兩個 item 欄位不存在。"""
    _make_v6_db(path)
    conn = sqlite3.connect(str(path))
    conn.execute("ALTER TABLE sightings ADD COLUMN review_reason TEXT NULL")
    conn.execute("ALTER TABLE runs ADD COLUMN primary_bonus_4x INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE runs ADD COLUMN cutter_mode TEXT NULL")
    conn.execute("ALTER TABLE runs ADD COLUMN cutter_cost INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE runs ADD COLUMN postal_van_enabled INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE runs ADD COLUMN postal_van_price INTEGER NOT NULL DEFAULT 120000")
    conn.execute(
        "ALTER TABLE runs ADD COLUMN postal_van_price_confirmed INTEGER NOT NULL DEFAULT 0"
    )
    conn.execute("PRAGMA user_version = 8")
    conn.commit()
    conn.close()


def test_v8_to_v10_adds_legacy_item_and_location_eligibility_flags_as_false_json_booleans(tmp_path):
    db_path = tmp_path / "v8_to_v10.db"
    _make_v8_db(db_path)

    conn = db.get_connection(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        columns = {
            row["name"]: row for row in conn.execute("PRAGMA table_info(items)").fetchall()
        }
        for name in ("requires_two_players", "requires_cutter"):
            assert columns[name]["notnull"] == 1
            assert str(columns[name]["dflt_value"]) == "0"

        location_columns = {
            row["name"]: row for row in conn.execute("PRAGMA table_info(locations)").fetchall()
        }
        for name in ("requires_two_players", "requires_cutter"):
            assert location_columns[name]["notnull"] == 1
            assert str(location_columns[name]["dflt_value"]) == "0"

        item = db.get_item_by_name(conn, "女公爵")
        assert item is not None
        assert item["requires_two_players"] is False
        assert item["requires_cutter"] is False
        assert "location_id" not in item

        # 每個公開 item 讀取路徑都要移除 legacy location_id 並回傳 JSON bool。
        location_id = item["location_ids"][0]
        location = db.get_location(conn, location_id)
        assert location["requires_two_players"] is False
        assert location["requires_cutter"] is False
        item_views = [
            db.list_items(conn)[0],
            db.get_item(conn, item["id"]),
            db.get_item_by_name(conn, "女公爵"),
            db.list_items_by_type(conn, "secondary")[0],
            db.list_items_for_location(conn, location_id)[0],
        ]
        for view in item_views:
            assert view is not None
            assert view["requires_two_players"] is False
            assert view["requires_cutter"] is False
            assert "location_id" not in view

        updated = db.update_item(conn, item["id"], requires_two_players=True)
        assert updated["requires_two_players"] is True
        assert updated["requires_cutter"] is False
    finally:
        conn.close()

    # 已升級的 DB 重開不可把使用者後續調整過的旗標重設成 false。
    reopened = db.get_connection(db_path)
    try:
        item = db.get_item_by_name(reopened, "女公爵")
        assert item["requires_two_players"] is True
        assert item["requires_cutter"] is False
    finally:
        reopened.close()


def test_fresh_v10_db_creates_location_and_legacy_item_flags_defaulting_false(tmp_path):
    conn = db.get_connection(tmp_path / "fresh_v10.db")
    try:
        item = db.create_item(conn, name="新展品")
        location = db.create_location(conn, name="新點位", floor="B1F")
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        assert item["requires_two_players"] is False
        assert item["requires_cutter"] is False
        assert location["requires_two_players"] is False
        assert location["requires_cutter"] is False
    finally:
        conn.close()


def test_v9_to_v10_migration_tolerates_one_existing_item_flag_and_backfills_location_on_rerun(tmp_path):
    db_path = tmp_path / "partial_v9.db"
    _make_v8_db(db_path)
    raw = sqlite3.connect(str(db_path))
    raw.execute(
        "ALTER TABLE items ADD COLUMN requires_two_players INTEGER NOT NULL DEFAULT 0"
    )
    raw.execute("UPDATE items SET requires_two_players = 1 WHERE name = '女公爵'")
    raw.commit()
    raw.close()

    conn = db.get_connection(db_path)
    try:
        item = db.get_item_by_name(conn, "女公爵")
        assert item["requires_two_players"] is True
        assert item["requires_cutter"] is False
        loc = db.get_location(conn, item["location_ids"][0])
        assert loc["requires_two_players"] is True
        assert loc["requires_cutter"] is False
        columns = [
            row["name"] for row in conn.execute("PRAGMA table_info(items)").fetchall()
        ]
        assert columns.count("requires_two_players") == 1
        assert columns.count("requires_cutter") == 1

        # 模擬 migration 因版本標記遺失而意外重跑：兩欄都已存在時仍不得
        # duplicate-column，也不能把既有 true 重設成預設值。
        conn.execute("PRAGMA user_version = 8")
        conn.commit()
    finally:
        conn.close()

    reopened = db.get_connection(db_path)
    try:
        assert reopened.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        item = db.get_item_by_name(reopened, "女公爵")
        assert item["requires_two_players"] is True
        assert item["requires_cutter"] is False
        loc = db.get_location(reopened, item["location_ids"][0])
        assert loc["requires_two_players"] is True
        assert loc["requires_cutter"] is False
    finally:
        reopened.close()


def test_v9_to_v10_backfills_each_location_with_or_of_legacy_item_flags(tmp_path):
    """Migration must be conservative: no old restricted item becomes allowed.

    The two legacy flags can come from different items in the same rotation
    pool, so each location column is independently ORed across that pool.
    """
    db_path = tmp_path / "v9_to_v10_or.db"
    _make_v8_db(db_path)
    raw = sqlite3.connect(str(db_path))
    raw.execute("ALTER TABLE items ADD COLUMN requires_two_players INTEGER NOT NULL DEFAULT 0")
    raw.execute("ALTER TABLE items ADD COLUMN requires_cutter INTEGER NOT NULL DEFAULT 0")
    raw.execute("UPDATE items SET requires_two_players = 1 WHERE name = '女公爵'")
    raw.execute(
        "INSERT INTO items (name, bag_pct, type, requires_cutter) VALUES ('需切割器舊貨', 30, 'secondary', 1)"
    )
    raw.execute("INSERT INTO item_locations (item_id, location_id) VALUES (2, 1)")
    raw.execute("PRAGMA user_version = 9")
    raw.commit()
    raw.close()

    conn = db.get_connection(db_path)
    try:
        location = db.get_location(conn, 1)
        assert location["requires_two_players"] is True
        assert location["requires_cutter"] is True
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    finally:
        conn.close()


def test_v10_partial_location_columns_are_backfilled_once_and_marker_preserves_later_false_edit(tmp_path):
    """Pre-created v10 columns do not imply that the conservative backfill ran.

    The first open must still recover restrictions from v9 item flags.  Once
    that pass is complete, an accidental user_version rollback must not OR the
    legacy flags over a deliberate point-level false correction.
    """
    db_path = tmp_path / "v10_partial_location_columns.db"
    _make_v8_db(db_path)
    raw = sqlite3.connect(str(db_path))
    raw.execute("ALTER TABLE items ADD COLUMN requires_two_players INTEGER NOT NULL DEFAULT 0")
    raw.execute("ALTER TABLE items ADD COLUMN requires_cutter INTEGER NOT NULL DEFAULT 0")
    raw.execute("UPDATE items SET requires_two_players = 1, requires_cutter = 1 WHERE name = '女公爵'")
    # Simulate a crash after adding only one v10 location column.
    raw.execute("ALTER TABLE locations ADD COLUMN requires_two_players INTEGER NOT NULL DEFAULT 0")
    raw.execute("PRAGMA user_version = 9")
    raw.commit()
    raw.close()

    conn = db.get_connection(db_path)
    try:
        location = db.get_location(conn, 1)
        assert location["requires_two_players"] is True
        assert location["requires_cutter"] is True
        assert conn.execute("SELECT value FROM schema_migration_state WHERE key = 'v10_location_eligibility_backfill'").fetchone()[0] == "complete"
        # A later point-level correction is allowed to turn both restrictions
        # off; the marker prevents a forced v10 rerun from resurrecting them.
        conn.execute("UPDATE locations SET requires_two_players = 0, requires_cutter = 0 WHERE id = 1")
        conn.execute("PRAGMA user_version = 8")
        conn.commit()
    finally:
        conn.close()

    reopened = db.get_connection(db_path)
    try:
        location = db.get_location(reopened, 1)
        assert location["requires_two_players"] is False
        assert location["requires_cutter"] is False
    finally:
        reopened.close()
