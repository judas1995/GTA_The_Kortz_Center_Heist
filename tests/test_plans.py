from __future__ import annotations

import pytest

from app import plans as plans_module
from app.plans import Loot, PlanProblem, calculate_plan, calculate_plan_set


def problem(*loot: Loot, **overrides):
    values = {
        "run_id": 7,
        "actual_players": 2,
        "effective_primary": 101,
        "cutter_mode": "purchased",
        "cutter_cost": 150,
        "loot": tuple(loot),
    }
    values.update(overrides)
    return PlanProblem(**values)


def test_plan_uses_floor_payouts_and_does_not_clamp_negative_host_take():
    plan = calculate_plan(
        problem(Loot("gold", "黃金", 101, 10)),
        2,
    )

    assert plan["secondary_total"] == 101
    assert plan["secondary_per_player"] == 50
    assert plan["team_total"] == 202
    assert plan["overall_per_player"] == 101
    assert plan["cutter_host_cost"] == 150
    assert plan["host_take"] == -49


def test_cutter_modes_use_explicit_flags_not_bag_percentage():
    ordinary_thirty = Loot("ordinary-30", "一般 30%", 30, 30)
    requires_cutter = Loot("cutter", "需切割器", 40, 17, requires_cutter=True)

    free = calculate_plan(problem(ordinary_thirty, requires_cutter, cutter_mode="free_mission"), 1)
    bought = calculate_plan(problem(ordinary_thirty, requires_cutter), 1)
    missing = calculate_plan(problem(ordinary_thirty, requires_cutter, cutter_mode="not_acquired"), 1)
    pending = calculate_plan(problem(ordinary_thirty, requires_cutter, cutter_mode=None), 1)

    assert {row["item"]["uid"] for row in free["selected"]} == {"ordinary-30", "cutter"}
    assert bought["cutter_host_cost"] == 150
    assert free["cutter_host_cost"] == 0
    assert {row["item"]["uid"] for row in missing["selected"]} == {"ordinary-30"}
    assert missing["excluded_items"] == [
        {
            "item": {
                "uid": "cutter", "name": "需切割器", "price": 40, "bag_pct": 17,
                "is_requested": False, "kind": "sighting", "estimated": False,
                "requires_two_players": False, "requires_cutter": True,
            },
            "reasons": ["requires_cutter"],
        }
    ]
    assert pending["cutter_host_cost"] == 0
    assert [warning["code"] for warning in pending["warnings"]].count("cutter_mode_pending") == 1


def test_requested_item_does_not_bypass_all_eligibility_reasons():
    loot = Loot(
        "both", "雙重限制", 50, 20, is_requested=True,
        requires_two_players=True, requires_cutter=True,
    )
    plan = calculate_plan(problem(loot, cutter_mode="not_acquired"), 1)

    assert plan["selected"] == []
    assert plan["excluded_items"][0]["item"]["uid"] == "both"
    assert plan["excluded_items"][0]["reasons"] == ["requires_two_players", "requires_cutter"]
    warning = next(warning for warning in plan["warnings"] if warning["code"] == "requested_item_ineligible")
    assert warning == {
        "code": "requested_item_ineligible", "players": 1,
        "item_uid": "both", "item_name": "雙重限制",
        "reasons": ["requires_two_players", "requires_cutter"], "value": None,
    }


def test_each_requested_ineligible_item_has_exactly_one_named_warning():
    requested_two = Loot(
        "requested-two", "雙人指定品", 50, 10,
        is_requested=True, requires_two_players=True,
    )
    requested_cutter = Loot(
        "requested-cutter", "切割器指定品", 60, 10,
        is_requested=True, requires_cutter=True,
    )

    plan = calculate_plan(
        problem(requested_two, requested_cutter, cutter_mode="not_acquired"), 1
    )
    warnings = [
        warning for warning in plan["warnings"]
        if warning["code"] == "requested_item_ineligible"
    ]

    assert len(warnings) == 2
    assert [(warning["item_uid"], warning["item_name"]) for warning in warnings] == [
        ("requested-two", "雙人指定品"),
        ("requested-cutter", "切割器指定品"),
    ]


def test_two_player_requirement_is_allowed_for_two_to_four_without_helper_capacity_cost():
    requires_two = Loot(
        "requires-two", "需雙人搬運", 100, 100, requires_two_players=True
    )
    ordinary = Loot("ordinary", "一般貨物", 90, 100)

    for players in (2, 3, 4):
        plan = calculate_plan(problem(requires_two, ordinary), players)
        assert {row["item"]["uid"] for row in plan["selected"]} == {
            "requires-two", "ordinary",
        }
        assert sum(plan["capacity_used_per_bag"]) == 200
        assert plan["excluded_items"] == []


def test_requested_capacity_unfit_has_its_own_warning():
    too_large = Loot("huge", "裝不下", 99, 101, is_requested=True)
    plan = calculate_plan(problem(too_large), 1)

    assert [item["uid"] for item in plan["requested_unfit"]] == ["huge"]
    assert any(
        warning["code"] == "requested_item_unfit"
        and warning["reasons"] == ["capacity_unfit"]
        for warning in plan["warnings"]
    )


def test_unconfirmed_selected_postal_is_estimate_but_never_eligibility_gated():
    postal = Loot(
        "postal", "郵局車", 120, 30, kind="postal_van", estimated=True,
        requires_two_players=True, requires_cutter=True,
    )
    plan = calculate_plan(problem(postal, cutter_mode="not_acquired"), 1)

    assert [row["item"]["uid"] for row in plan["selected"]] == ["postal"]
    assert plan["has_estimates"] is True
    assert any(
        warning["code"] == "postal_van_price_unconfirmed"
        and warning["value"] == 120
        for warning in plan["warnings"]
    )


def test_plan_set_recommends_exact_secondary_ratio_and_handles_ties_and_zeroes():
    # 1 player can take one 100%-bag item; 2 players can take both.  Both have
    # a secondary-per-player ratio of 100, so the smaller crew wins the tie.
    tied = calculate_plan_set(
        problem(Loot("a", "A", 100, 100), Loot("b", "B", 100, 100))
    )
    zero = calculate_plan_set(problem(effective_primary=999, loot=()))

    assert [plan["players"] for plan in tied["plans"]] == [1, 2, 3, 4]
    assert tied["recommended_players"] == 1
    assert zero["recommended_players"] is None


def test_recommendation_compares_exact_ratios_instead_of_floored_payouts(monkeypatch):
    totals = [2, 5, 5, 5]

    def fake_calculate_plan(_problem, players, timeout_seconds):
        return {
            "players": players,
            "secondary_total": totals[players - 1],
            "solve_status": "exact",
        }

    monkeypatch.setattr(plans_module, "calculate_plan", fake_calculate_plan)

    result = calculate_plan_set(problem(), timeout_seconds=0.25)

    # floor(2/1) == floor(5/2) would incorrectly choose 1; exact Fractions choose 2.
    assert result["recommended_players"] == 2


def test_selected_postal_can_change_recommendation():
    requires_two = Loot(
        "two-player", "雙人限定", 300, 100, requires_two_players=True
    )
    postal = Loot(
        "postal", "郵局車", 400, 30, kind="postal_van", estimated=False
    )

    without_postal = calculate_plan_set(problem(requires_two))
    with_postal = calculate_plan_set(problem(requires_two, postal))

    assert without_postal["recommended_players"] == 2
    assert with_postal["recommended_players"] == 1


def _fake_solver_result(players, *, approximate=False):
    return {
        "selected": [],
        "skipped": [],
        "total_value": players * 10,
        "capacity_used_per_bag": [0.0] * players,
        "requested_unfit": [],
        "approximate": approximate,
        "note": "approximate" if approximate else "exact",
    }


def test_plan_set_gives_each_solver_the_same_timeout_and_reports_mixed_status(monkeypatch):
    calls = []

    def fake_optimize(_candidates, players, *, timeout_seconds):
        calls.append((players, timeout_seconds))
        return _fake_solver_result(players, approximate=players in {2, 4})

    monkeypatch.setattr(plans_module.optimizer, "optimize", fake_optimize)

    result = calculate_plan_set(problem(), timeout_seconds=0.375)

    assert calls == [(1, 0.375), (2, 0.375), (3, 0.375), (4, 0.375)]
    assert [plan["solve_status"] for plan in result["plans"]] == [
        "exact", "approximate", "exact", "approximate",
    ]
    warning = next(
        warning for warning in result["warnings"]
        if warning["code"] == "recommendation_uses_approximate_plans"
    )
    assert warning["value"] == [2, 4]


def test_plan_set_propagates_third_solver_error_unchanged(monkeypatch):
    calls = []
    failure = RuntimeError("third solve failed")

    def fake_optimize(_candidates, players, *, timeout_seconds):
        calls.append((players, timeout_seconds))
        if players == 3:
            raise failure
        return _fake_solver_result(players)

    monkeypatch.setattr(plans_module.optimizer, "optimize", fake_optimize)

    with pytest.raises(RuntimeError) as caught:
        calculate_plan_set(problem(), timeout_seconds=0.625)

    assert caught.value is failure
    assert calls == [(1, 0.625), (2, 0.625), (3, 0.625)]


def test_plan_set_marks_legacy_actual_players_and_approximate_recommendations():
    result = calculate_plan_set(
        problem(Loot("a", "A", 10, 1), actual_players=5), timeout_seconds=0
    )

    assert result["actual_players"] is None
    assert all(plan["solve_status"] == "approximate" for plan in result["plans"])
    assert result["warnings"] == [
        {
            "code": "unsupported_legacy_actual_players", "players": None,
            "item_uid": None, "item_name": None,
            "reasons": ["unsupported_legacy_actual_players"], "value": 5,
        },
        {
            "code": "recommendation_uses_approximate_plans", "players": None,
            "item_uid": None, "item_name": None,
            "reasons": ["approximate_plan"], "value": [1, 2, 3, 4],
        },
    ]


def test_plan_input_errors_are_explicit():
    source = problem()
    for players in (0, 5, True, 2.0, "2"):
        with pytest.raises((TypeError, ValueError), match="players"):
            calculate_plan(source, players)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="cutter_mode"):
        calculate_plan(problem(cutter_mode="unknown"), 1)
