"""測試共用 fixtures。全部使用 tmp_path，絕不碰真正的 data/ 目錄。"""
from __future__ import annotations

import sqlite3

import pytest

from app import db


@pytest.fixture
def conn(tmp_path) -> sqlite3.Connection:
    connection = db.get_connection(tmp_path / "test.db")
    yield connection
    connection.close()


def seed_basic_catalog(connection: sqlite3.Connection):
    """建立測試常用的點位/展品基礎資料，回傳 dict 方便取用 id。"""
    loc_b1f = db.create_location(connection, name="B1F-A", floor="B1F", x=0.1, y=0.2)
    loc_vault = db.create_location(connection, name="金庫", floor="VAULT", show_on_map=False)

    item_duchess = db.create_item(connection, name="女公爵", location_ids=[loc_b1f["id"]], bag_pct=20.0, type_="secondary")
    item_bangle = db.create_item(connection, name="古董手鐲", location_ids=[loc_b1f["id"]], bag_pct=10.0, type_="secondary")
    item_swing = db.create_item(connection, name="淫蕩鞦韆六九號", location_ids=[loc_vault["id"]], bag_pct=15.0, type_="secondary")
    item_primary = db.create_item(connection, name="最後的放縱", location_ids=None, bag_pct=0.0, type_="primary")

    return {
        "loc_b1f": loc_b1f,
        "loc_vault": loc_vault,
        "item_duchess": item_duchess,
        "item_bangle": item_bangle,
        "item_swing": item_swing,
        "item_primary": item_primary,
    }
