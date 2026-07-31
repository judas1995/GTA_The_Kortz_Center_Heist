"""optimizer.optimize() 測試：強制品必拿、塞不下回報、多背包、最佳化優於貪婪。"""
from __future__ import annotations

import time

import pytest

import app.optimizer as optimizer_module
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


def _snapshot(result):
    """只取 API 穩定契約欄位，驗證輸入亂序不會影響 bags 或選擇。"""
    return {
        "selected": [(row["item"]["uid"], row["bag"]) for row in result["selected"]],
        "skipped": [item["uid"] for item in result["skipped"]],
        "requested_unfit": [item["uid"] for item in result["requested_unfit"]],
        "total_value": result["total_value"],
        "capacity_used_per_bag": result["capacity_used_per_bag"],
        "approximate": result["approximate"],
    }


def test_exact_single_bag_solution_is_marked_proven_optimal():
    sightings = [
        _sighting("large", "大件", 100, 60),
        _sighting("left", "左", 80, 50),
        _sighting("right", "右", 80, 50),
    ]

    result = optimize(sightings, players=1)

    assert result["approximate"] is False
    assert "精確" in result["note"] and "最優" in result["note"]
    assert result["total_value"] == 160
    assert [row["item"]["uid"] for row in result["selected"]] == ["left", "right"]


def test_more_than_eighteen_items_still_attempts_exact_solve():
    # 舊版以 >18 件直接聲稱「近似」。這個容易驗證的 19 件案例應仍完整走
    # 精確求解，而不是因為件數本身降級。
    sightings = [
        _sighting(f"item-{index:02d}", f"展品 {index}", index, 100)
        for index in range(19)
    ]

    result = optimize(sightings, players=1)

    assert result["approximate"] is False
    assert result["total_value"] == 18
    assert [row["item"]["uid"] for row in result["selected"]] == ["item-18"]


def test_exact_multi_bag_solver_beats_requested_ffd_counterexample():
    # 兩個 100% 背包。FFD 會依序放成 60 / 50 / 30 / 20 / 20，最後一件
    # 20% 塞不下；精確分袋則能放成 (60+20+20) 與 (50+30+20)，全數帶走。
    sightings = [
        _sighting("20-a", "20-a", 1, 20, True),
        _sighting("20-b", "20-b", 1, 20, True),
        _sighting("20-c", "20-c", 1, 20, True),
        _sighting("30", "30", 1, 30, True),
        _sighting("50", "50", 1, 50, True),
        _sighting("60", "60", 1, 60, True),
    ]

    result = optimize(sightings, players=2)

    assert result["approximate"] is False
    assert {row["item"]["uid"] for row in result["selected"]} == {
        "20-a", "20-b", "20-c", "30", "50", "60",
    }
    assert result["requested_unfit"] == []
    assert result["capacity_used_per_bag"] == [100.0, 100.0]


def test_requested_impossible_uses_exact_maximum_and_reports_only_unselected_requested():
    sightings = [
        _sighting("requested-low", "低價指定", 10, 60, True),
        _sighting("requested-high", "高價指定", 100, 60, True),
        _sighting("optional", "可選", 5, 40),
    ]

    result = optimize(sightings, players=1)

    selected_uids = {row["item"]["uid"] for row in result["selected"]}
    assert selected_uids == {"requested-high", "optional"}
    assert [item["uid"] for item in result["requested_unfit"]] == ["requested-low"]
    assert result["skipped"] == []


def test_exact_result_is_deterministic_when_requested_input_is_reordered():
    sightings = [
        _sighting("req-60", "指定 60", 50, 60, True),
        _sighting("req-40", "指定 40", 20, 40, True),
        _sighting("req-50", "指定 50", 40, 50, True),
        _sighting("req-20", "指定 20", 30, 20, True),
        _sighting("opt-a", "可選 A", 80, 40),
        _sighting("opt-b", "可選 B", 70, 30),
    ]

    normal = optimize(sightings, players=2)
    shuffled = optimize(list(reversed(sightings)), players=2)

    assert _snapshot(normal) == _snapshot(shuffled)


def test_decimal_capacity_and_zero_weight_are_handled_exactly():
    sightings = [
        _sighting("decimal-a", "小數 A", 10, 33.3),
        _sighting("decimal-b", "小數 B", 10, 33.3),
        _sighting("decimal-c", "小數 C", 10, 33.4),
        _sighting("zero", "零重量", 50, 0),
    ]

    result = optimize(sightings, players=1)

    assert result["approximate"] is False
    assert {row["item"]["uid"] for row in result["selected"]} == {
        "decimal-a", "decimal-b", "decimal-c", "zero",
    }
    assert result["total_value"] == 80
    assert result["capacity_used_per_bag"] == [100.0]


def test_zero_weight_positive_items_use_canonical_lexicographically_smallest_split():
    # 兩件都零重量、三個背包。只依 remaining 做 symmetry pruning 時會把兩件
    # 都塞進同一包；正確的 canonical bag tie-break 應選 (a)、(b)、空包。
    sightings = [
        _sighting("a", "零重 A", 10, 0),
        _sighting("b", "零重 B", 10, 0),
    ]

    normal = optimize(sightings, players=3)
    shuffled = optimize(list(reversed(sightings)), players=3)

    assert _snapshot(normal) == _snapshot(shuffled)
    assert [(row["item"]["uid"], row["bag"]) for row in normal["selected"]] == [
        ("a", 0), ("b", 1),
    ]
    assert normal["capacity_used_per_bag"] == [0.0, 0.0, 0.0]


def test_exact_objective_allows_zero_price_zero_weight_uid_tie_break_but_fallback_skips_it():
    # Reviewer reproducer：在 requested count、總價與容量都一樣時，加入
    # optional-zero 會讓 selected UID tuple 從 (optional-positive, requested-zero)
    # 變成字典序更小的 (optional-positive, optional-zero, requested-zero)。
    sightings = [
        _sighting("requested-zero", "指定零價", 0, 0, True),
        _sighting("optional-zero", "可選零價", 0, 0),
        _sighting("optional-positive", "可選正價", 10, 0),
    ]

    exact = optimize(sightings, players=1)
    fallback = optimize(sightings, players=1, timeout_seconds=0)

    assert [row["item"]["uid"] for row in exact["selected"]] == [
        "optional-positive", "optional-zero", "requested-zero",
    ]
    assert exact["skipped"] == []
    assert [row["item"]["uid"] for row in fallback["selected"]] == [
        "optional-positive", "requested-zero",
    ]
    assert [item["uid"] for item in fallback["skipped"]] == ["optional-zero"]


def test_optimizer_rejects_invalid_players_prices_and_normalized_duplicate_uids():
    valid = [_sighting("one", "一", 1, 1)]
    for players in (True, False, 1.0, "1", 0, 5):
        with pytest.raises((TypeError, ValueError), match="players"):
            optimize(valid, players=players)

    for price in (True, 1.5, float("inf"), "1"):
        with pytest.raises(TypeError, match="price"):
            optimize([_sighting("one", "一", price, 1)], players=1)

    # 讀舊匯出時可能存在負價；它是合法 int，exact objective 自然把非指定
    # 負價排除，而指定負價仍必須以 requested-count 優先保留。
    legacy_negative = optimize(
        [
            _sighting("negative-optional", "舊負價可選", -1, 10),
            _sighting("negative-requested", "舊負價指定", -2, 10, True),
        ],
        players=1,
    )
    assert [row["item"]["uid"] for row in legacy_negative["selected"]] == [
        "negative-requested"
    ]
    assert [item["uid"] for item in legacy_negative["skipped"]] == [
        "negative-optional"
    ]

    duplicate = [
        _sighting("same", "一", 1, 1),
        _sighting("same", "二", 2, 1),
    ]
    for ordering in (duplicate, list(reversed(duplicate))):
        with pytest.raises(ValueError, match="唯一"):
            optimize(ordering, players=1)

    with pytest.raises(ValueError, match="唯一"):
        optimize(
            [_sighting(1, "數字 UID", 1, 1), _sighting("1", "字串 UID", 2, 1)],
            players=1,
        )


def test_timeout_zero_immediately_returns_feasible_marked_fallback():
    sightings = [
        _sighting("requested", "指定", 100, 60, True),
        *[_sighting(f"optional-{index}", f"可選 {index}", 100 - index, 10) for index in range(30)],
    ]

    started = time.perf_counter()
    result = optimize(sightings, players=2, timeout_seconds=0)
    elapsed = time.perf_counter() - started

    assert elapsed < 2
    assert result["approximate"] is True
    assert "逾時" in result["note"] and "近似" in result["note"]
    assert "requested" in {row["item"]["uid"] for row in result["selected"]}
    assert all(used <= 100.0 for used in result["capacity_used_per_bag"])


def test_non_timeout_errors_and_invalid_timeout_are_not_converted_to_fallback(monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("unexpected solver failure")

    monkeypatch.setattr(optimizer_module, "_solve_exact", boom)
    with pytest.raises(RuntimeError, match="unexpected solver failure"):
        optimize([_sighting("one", "一", 1, 1)], players=1)

    with pytest.raises(ValueError, match="timeout_seconds"):
        optimize([], players=1, timeout_seconds=-0.01)
    with pytest.raises(TypeError, match="timeout_seconds"):
        optimize([], players=1, timeout_seconds="not-a-number")
