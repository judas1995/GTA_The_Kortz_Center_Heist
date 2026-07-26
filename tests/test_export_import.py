"""匯出 / 匯入 round-trip：以 sighting uid 去重合併。"""
from __future__ import annotations

from app import db, services

from .conftest import seed_basic_catalog


def test_export_contains_runs_and_sightings(conn):
    seed_basic_catalog(conn)
    run = db.create_run(conn, started_at="2026-07-25T09:00:00", players=2, note="test run")
    services.record_sighting(conn, raw_name="女公爵", price=107500, is_requested=True, source="manual", is_primary=False)
    db.end_run(conn, run["id"], "2026-07-25T10:00:00")

    payload = services.export_data(conn)
    # REVIEW-4 L5：schema_version 3 開始額外帶 needs_review / has_shot；
    # MEDIUM-2（第五輪）schema_version 4 開始額外帶 review_reason。
    assert payload["schema_version"] == 4
    assert len(payload["runs"]) == 1
    exported_run = payload["runs"][0]
    assert exported_run["note"] == "test run"
    assert exported_run["uid"]  # M8：每個 run 都有跨機合併用的 uid
    assert len(exported_run["sightings"]) == 1
    assert exported_run["sightings"][0]["price"] == 107500
    assert exported_run["sightings"][0]["item_name"] == "女公爵"  # C1
    assert exported_run["sightings"][0]["needs_review"] is False
    assert exported_run["sightings"][0]["has_shot"] is False
    assert exported_run["sightings"][0]["review_reason"] is None


def test_import_into_fresh_db_recreates_run_and_sightings(conn, tmp_path):
    seed_basic_catalog(conn)
    run = db.create_run(conn, started_at="2026-07-25T09:00:00", players=1, note="source run")
    services.record_sighting(conn, raw_name="古董手鐲", price=33000, is_requested=False, source="manual", is_primary=False)
    db.end_run(conn, run["id"], "2026-07-25T10:00:00")
    payload = services.export_data(conn)

    fresh_conn = db.get_connection(tmp_path / "fresh.db")
    seed_basic_catalog(fresh_conn)  # 目的機也要有相同展品目錄，item_id 才對得上
    stats = services.import_data(fresh_conn, payload)

    assert stats["runs_created"] == 1
    assert stats["sightings_created"] == 1

    imported_runs = db.list_runs(fresh_conn)
    assert len(imported_runs) == 1
    sightings = db.list_sightings_by_run(fresh_conn, imported_runs[0]["id"])
    assert len(sightings) == 1
    assert sightings[0]["price"] == 33000
    fresh_conn.close()


def test_export_import_round_trips_review_reason(conn, tmp_path):
    """MEDIUM-2：review_reason（例如 "zero_price"）要能跨機 round-trip，
    不像 has_shot 需要以本機檔案系統驗證，這個欄位直接照單全收。"""
    seed_basic_catalog(conn)
    run = db.create_run(conn, started_at="2026-07-25T09:00:00", players=1, note="source run")
    services.record_sighting(conn, raw_name="女公爵", price=0, is_requested=False, source="manual", is_primary=False)
    db.end_run(conn, run["id"], "2026-07-25T10:00:00")
    payload = services.export_data(conn)
    assert payload["runs"][0]["sightings"][0]["review_reason"] == "zero_price"

    fresh_conn = db.get_connection(tmp_path / "fresh.db")
    seed_basic_catalog(fresh_conn)
    services.import_data(fresh_conn, payload)
    imported_run = db.list_runs(fresh_conn)[0]
    imported_sighting = db.list_sightings_by_run(fresh_conn, imported_run["id"])[0]
    assert imported_sighting["review_reason"] == "zero_price"
    fresh_conn.close()


def test_reimporting_same_payload_is_deduped_by_uid(conn):
    seed_basic_catalog(conn)
    run = db.create_run(conn, started_at="2026-07-25T09:00:00", players=1, note="dedup run")
    services.record_sighting(conn, raw_name="女公爵", price=107500, is_requested=False, source="manual", is_primary=False)
    db.end_run(conn, run["id"], "2026-07-25T10:00:00")
    payload = services.export_data(conn)

    # 匯入自己剛匯出的資料：run 用 started_at+note 比對到既有場次，
    # sighting 的 uid 早已存在，應該全部被跳過，不產生重複紀錄。
    stats = services.import_data(conn, payload)

    assert stats["runs_created"] == 0
    assert stats["runs_matched"] == 1
    assert stats["sightings_created"] == 0
    assert stats["sightings_skipped"] == 1

    all_sightings = db.list_all_sightings(conn)
    assert len(all_sightings) == 1  # 沒有變成兩筆


def test_import_merges_multiple_sources_without_duplicating(conn, tmp_path):
    # 模擬：兩個朋友各自匯出一份 JSON，主要使用者依序匯入到自己的 DB。
    seed_basic_catalog(conn)

    friend_conn = db.get_connection(tmp_path / "friend.db")
    seed_basic_catalog(friend_conn)
    friend_run = db.create_run(friend_conn, started_at="2026-07-25T09:00:00", players=1, note="friend run")
    services.record_sighting(friend_conn, raw_name="淫蕩鞦韆六九號", price=80000, is_requested=False, source="manual", is_primary=False)
    db.end_run(friend_conn, friend_run["id"], "2026-07-25T10:00:00")
    friend_payload = services.export_data(friend_conn)
    friend_conn.close()

    stats1 = services.import_data(conn, friend_payload)
    assert stats1["sightings_created"] == 1
    stats2 = services.import_data(conn, friend_payload)  # 重複匯入同一份
    assert stats2["sightings_created"] == 0
    assert stats2["sightings_skipped"] == 1

    all_sightings = db.list_all_sightings(conn)
    assert len(all_sightings) == 1


# ---------------------------------------------------------------------------
# C1：item_id 不能跨機沿用
# ---------------------------------------------------------------------------

def test_import_resolves_item_by_name_not_by_foreign_item_id(conn, tmp_path):
    """C1 核心案例：來源機的「女公爵」item_id 剛好是 2；目的機的 item_id=2
    是完全不同的展品（古董手鐲）。匯入必須用名稱在本機重新解析，絕對不能
    把紀錄靜默掛到目的機 id=2 的古董手鐲上。"""
    source_conn = db.get_connection(tmp_path / "source.db")
    # 刻意讓「女公爵」在來源機上是 id=2（先建一個佔位展品）。
    db.create_item(source_conn, name="佔位展品", bag_pct=0.0, type_="secondary")
    duchess_source = db.create_item(source_conn, name="女公爵", bag_pct=20.0, type_="secondary")
    assert duchess_source["id"] == 2

    run = db.create_run(source_conn, started_at="2026-07-25T09:00:00", note="source run")
    services.record_sighting(source_conn, raw_name="女公爵", price=107500, is_requested=False, source="manual", is_primary=False)
    db.end_run(source_conn, run["id"], "2026-07-25T10:00:00")
    payload = services.export_data(source_conn)
    source_conn.close()

    # 目的機：id=2 是完全不同的展品。
    seed_basic_catalog(conn)  # 內含「女公爵」「古董手鐲」等，id 分配不同
    bangle = db.get_item_by_name(conn, "古董手鐲")

    stats = services.import_data(conn, payload)
    assert stats["sightings_created"] == 1

    imported_run = db.list_runs(conn)[0]
    sightings = db.list_sightings_by_run(conn, imported_run["id"])
    assert len(sightings) == 1
    duchess_local = db.get_item_by_name(conn, "女公爵")
    assert sightings[0]["item_id"] == duchess_local["id"]
    assert sightings[0]["item_id"] != bangle["id"]  # 沒有被誤掛到古董手鐲


def test_import_v1_legacy_payload_never_trusts_foreign_item_id(conn):
    """C1：v1 舊格式（沒有 item_name 欄位，只有來源機的 item_id）匯入時，
    絕對不能沿用那個 item_id（本機可能沒有這個 id，或這個 id 對應到別的
    展品）；一律 item_id=NULL，並盡量保留可辨識的說明文字。"""
    seed_basic_catalog(conn)
    legacy_payload = {
        "schema_version": 1,
        "runs": [
            {
                "id": 1,
                "started_at": "2026-07-25T09:00:00",
                "ended_at": "2026-07-25T10:00:00",
                "primary_name": None,
                "primary_price": 0,
                "players": 1,
                "note": "legacy run",
                "sightings": [
                    {
                        "uid": "legacy-uid-1",
                        "run_id": 999,
                        "item_id": 9999,  # 本機根本沒有這個 id
                        "raw_text": "",
                        "price": 33000,
                        "is_requested": False,
                        "recorded_at": "2026-07-25T09:05:00",
                        "source": "manual",
                    }
                ],
            }
        ],
    }

    stats = services.import_data(conn, legacy_payload)
    assert stats["sightings_created"] == 1

    sightings = db.list_all_sightings(conn)
    assert len(sightings) == 1
    assert sightings[0]["item_id"] is None  # 沒有被誤掛到本機隨便一個 id=9999（不存在）或撞名
    assert "9999" in sightings[0]["raw_text"]  # 保留可追溯的說明


# ---------------------------------------------------------------------------
# H1：匯入交易邊界 —— 中途失敗整批回滾
# ---------------------------------------------------------------------------

def test_import_rolls_back_entirely_on_failure(conn, monkeypatch):
    """H1：匯入中途發生例外時（模擬 DB 層在第二筆 sighting 炸掉），前面已經
    建立的 run / sighting 都必須回滾，不留下半套資料的孤兒場次。"""
    seed_basic_catalog(conn)

    payload = {
        "schema_version": 2,
        "runs": [
            {
                "id": 1,
                "uid": "run-uid-fail",
                "started_at": "2026-07-25T09:00:00",
                "ended_at": None,
                "primary_name": None,
                "primary_price": 0,
                "players": 1,
                "note": "會失敗的匯入",
                "sightings": [
                    {
                        "uid": "s-1",
                        "run_id": 1,
                        "item_id": None,
                        "item_name": "女公爵",
                        "raw_text": "",
                        "price": 100,
                        "is_requested": False,
                        "recorded_at": "2026-07-25T09:01:00",
                        "source": "manual",
                    },
                    {
                        "uid": "s-2",
                        "run_id": 1,
                        "item_id": None,
                        "item_name": "古董手鐲",
                        "raw_text": "",
                        "price": 200,
                        "is_requested": False,
                        "recorded_at": "2026-07-25T09:02:00",
                        "source": "manual",
                    },
                ],
            }
        ],
    }

    original_create_sighting = db.create_sighting
    call_count = {"n": 0}

    def flaky_create_sighting(*args, **kwargs):
        call_count["n"] += 1
        if call_count["n"] == 2:
            raise RuntimeError("模擬第二筆 sighting 寫入失敗")
        return original_create_sighting(*args, **kwargs)

    monkeypatch.setattr(db, "create_sighting", flaky_create_sighting)

    import pytest

    with pytest.raises(RuntimeError):
        services.import_data(conn, payload)

    # 整批回滾：run 沒有被建立、sighting 也沒有半筆殘留。
    assert db.list_runs(conn) == []
    assert db.list_all_sightings(conn) == []


# ---------------------------------------------------------------------------
# H2：payload 驗證
# ---------------------------------------------------------------------------

def test_import_endpoint_rejects_malformed_price_with_422(tmp_path):
    """H2：字串 price 這種型別不合法的 payload，API 層必須用
    models.ExportPayload 擋掉（回 422），不能讓壞資料寫進 INTEGER 欄位、
    之後讓 GET /api/runs 的 sum() 永久 500。"""
    from fastapi.testclient import TestClient

    from app.api import create_app

    app = create_app(base_dir=tmp_path)
    with TestClient(app) as client:
        bad_payload = {
            "schema_version": 2,
            "runs": [
                {
                    "id": 1,
                    "started_at": "2026-07-25T09:00:00",
                    "players": 1,
                    "note": "",
                    "sightings": [
                        {
                            "uid": "bad-1",
                            "run_id": 1,
                            "raw_text": "",
                            "price": "不是數字",
                            "is_requested": False,
                            "recorded_at": "2026-07-25T09:01:00",
                            "source": "manual",
                        }
                    ],
                }
            ],
        }
        resp = client.post("/api/import", json=bad_payload)
        assert resp.status_code == 422

        # 壞 payload 被擋在 API 層，GET /api/runs 完全不受影響（不會永久 500）。
        resp2 = client.get("/api/runs")
        assert resp2.status_code == 200
        assert resp2.json() == []


# ---------------------------------------------------------------------------
# M8：run 用 uid 比對，不再用 (started_at, note) 誤合併不同人的場次
# ---------------------------------------------------------------------------

def test_import_matches_run_by_uid_not_by_started_at_and_note(conn, tmp_path):
    """M8：兩個朋友剛好同一分鐘開場、備註都留空——舊版用 (started_at, note)
    比對會誤判成同一場次，新版用 run uid 比對，各自維持獨立的場次。"""
    friend_a = db.get_connection(tmp_path / "friend_a.db")
    friend_b = db.get_connection(tmp_path / "friend_b.db")
    for c in (friend_a, friend_b):
        seed_basic_catalog(c)

    run_a = db.create_run(friend_a, started_at="2026-07-25T09:00:00", note="")
    services.record_sighting(friend_a, raw_name="女公爵", price=100000, is_requested=False, source="manual", is_primary=False)
    db.end_run(friend_a, run_a["id"], "2026-07-25T10:00:00")
    payload_a = services.export_data(friend_a)

    run_b = db.create_run(friend_b, started_at="2026-07-25T09:00:00", note="")  # 同樣的 started_at + 空 note
    services.record_sighting(friend_b, raw_name="古董手鐲", price=33000, is_requested=False, source="manual", is_primary=False)
    db.end_run(friend_b, run_b["id"], "2026-07-25T10:00:00")
    payload_b = services.export_data(friend_b)
    friend_a.close()
    friend_b.close()

    services.import_data(conn, payload_a)
    stats_b = services.import_data(conn, payload_b)

    # 沒有被誤判成同一場次沿用：兩份匯入都應該各自建立一個新 run。
    assert stats_b["runs_created"] == 1
    assert stats_b["runs_matched"] == 0
    assert len(db.list_runs(conn)) == 2
    assert len(db.list_all_sightings(conn)) == 2


def test_reimporting_same_payload_matches_run_by_uid(conn):
    """M8：重複匯入同一份 payload，run 應該透過 uid 沿用同一場次（而不是
    因為使用者事後改了備註，(started_at, note) 對不上而誤建立新場次）。"""
    seed_basic_catalog(conn)
    run = db.create_run(conn, started_at="2026-07-25T09:00:00", note="原始備註")
    services.record_sighting(conn, raw_name="女公爵", price=107500, is_requested=False, source="manual", is_primary=False)
    db.end_run(conn, run["id"], "2026-07-25T10:00:00")
    payload = services.export_data(conn)

    # 使用者事後修改了本機這場次的備註。
    db.update_run(conn, run["id"], note="使用者事後改的備註")

    stats = services.import_data(conn, payload)
    assert stats["runs_matched"] == 1
    assert stats["runs_created"] == 0
    assert len(db.list_runs(conn)) == 1  # 沒有多出一個新場次
