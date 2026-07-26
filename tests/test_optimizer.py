"""optimizer.optimize() 測試：強制品必拿、塞不下回報、多背包、最佳化優於貪婪。"""
from __future__ import annotations

from app.optimizer import optimize


def _sighting(uid, name, price, bag_pct, is_requested=False):
    return {"uid": uid, "name": name, "price": price, "bag_pct": bag_pct, "is_requested": is_requested}


def test_forced_item_is_always_selected():
    sightings = [
        _sighting("1", "指定品", 50000, 30.0, is_requested=True),
        _sighting("2", "其他品", 10000, 50.0),
    ]
    result = optimize(sightings, players=1)
    selected_uids = {s["item"]["uid"] for s in result["selected"]}
    assert "1" in selected_uids
    assert result["requested_unfit"] == []


def test_forced_item_that_does_not_fit_is_reported_unfit():
    sightings = [
        _sighting("1", "太大件的指定品", 999999, 150.0, is_requested=True),  # 超過單一背包 100 容量
        _sighting("2", "普通品", 10000, 20.0),
    ]
    result = optimize(sightings, players=1)
    unfit_uids = {s["uid"] for s in result["requested_unfit"]}
    assert "1" in unfit_uids
    # 塞不下的強制品不應該出現在 selected，也不計入 total_value
    selected_uids = {s["item"]["uid"] for s in result["selected"]}
    assert "1" not in selected_uids


def test_multi_bag_capacity():
    # 兩個背包各 100 容量，兩件各 90，只能各佔一個背包
    sightings = [
        _sighting("1", "A", 100, 90.0, is_requested=True),
        _sighting("2", "B", 100, 90.0, is_requested=True),
    ]
    result = optimize(sightings, players=2)
    assert result["requested_unfit"] == []
    assert len(result["capacity_used_per_bag"]) == 2
    bags_used = {s["bag"] for s in result["selected"]}
    assert bags_used == {0, 1}


def test_exhaustive_search_beats_greedy_density():
    # A: bag_pct=60 price=100 (density 1.667, 貪婪會先選)
    # B, C: bag_pct=50 price=80 各一件 (density 1.6)
    # 容量 100：A 單獨=100；B+C=160 才是真正最佳解，貪婪密度會被 A 卡死選錯
    sightings = [
        _sighting("A", "A", 100, 60.0),
        _sighting("B", "B", 80, 50.0),
        _sighting("C", "C", 80, 50.0),
    ]
    result = optimize(sightings, players=1)
    assert result["total_value"] == 160
    selected_names = {s["item"]["uid"] for s in result["selected"]}
    assert selected_names == {"B", "C"}


def test_skipped_items_reported_when_capacity_full():
    sightings = [
        _sighting("1", "A", 100, 100.0),
        _sighting("2", "B", 50, 100.0),
    ]
    result = optimize(sightings, players=1)
    # 只能塞一件（容量剛好 100），總價高的 A 應該被選中，B 被 skip
    assert result["total_value"] == 100
    skipped_uids = {s["uid"] for s in result["skipped"]}
    assert "2" in skipped_uids


def test_capacity_used_per_bag_reflects_selection():
    sightings = [_sighting("1", "A", 100, 40.0, is_requested=True)]
    result = optimize(sightings, players=1)
    assert result["capacity_used_per_bag"] == [40.0]
