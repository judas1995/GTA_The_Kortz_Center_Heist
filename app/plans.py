"""Crew-plan calculations layered on top of the existing bag solver.

This module deliberately owns eligibility and payout policy, while
``app.optimizer`` remains the sole owner of knapsack solving.  A ``PlanProblem``
is an immutable snapshot so all four what-if plans see exactly the same loot and
run economics.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Literal

from app import optimizer


CUTTER_MODES = frozenset({"free_mission", "purchased", "not_acquired"})
PENDING_CUTTER_MODE = "pending"


@dataclass(frozen=True)
class Loot:
    """One solver candidate captured at the time a plan is requested."""

    uid: str
    name: str
    price: int
    bag_pct: float
    is_requested: bool = False
    kind: Literal["sighting", "postal_van"] = "sighting"
    estimated: bool = False
    # v10: these are resolved from the sighting location, not copied from the
    # item master.  ``None`` only occurs for a mixed candidate pool.
    requires_two_players: bool | None = False
    requires_cutter: bool | None = False
    eligibility_source: str = "location"
    candidate_location_ids: tuple[int, ...] = ()
    location_eligibility_unresolved: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "uid": self.uid,
            "name": self.name,
            "price": self.price,
            "bag_pct": self.bag_pct,
            "is_requested": self.is_requested,
            "kind": self.kind,
            "estimated": self.estimated,
            "requires_two_players": self.requires_two_players,
            "requires_cutter": self.requires_cutter,
        }


@dataclass(frozen=True)
class PlanProblem:
    """A complete, read-only input snapshot for one run's crew plans."""

    run_id: int
    actual_players: Any
    effective_primary: int
    cutter_mode: str | None
    cutter_cost: int
    loot: tuple[Loot, ...]


def _warning(
    code: str,
    *,
    players: int | None = None,
    item: Loot | None = None,
    reasons: list[str] | tuple[str, ...] = (),
    value: Any = None,
) -> dict[str, Any]:
    """Keep every warning machine-readable with one stable wire shape."""

    return {
        "code": code,
        "players": players,
        "item_uid": item.uid if item is not None else None,
        "item_name": item.name if item is not None else None,
        "reasons": list(reasons),
        "value": value,
    }


def _normalized_cutter_mode(cutter_mode: str | None) -> str:
    if cutter_mode is None or cutter_mode == PENDING_CUTTER_MODE:
        return PENDING_CUTTER_MODE
    if cutter_mode not in CUTTER_MODES:
        raise ValueError(f"unsupported cutter_mode: {cutter_mode!r}")
    return cutter_mode


def _validate_players(players: int) -> int:
    if isinstance(players, bool) or not isinstance(players, int):
        raise TypeError("players must be a non-bool integer")
    if not 1 <= players <= 4:
        raise ValueError("players must be an integer from 1 through 4")
    return players


def _actual_players_or_none(actual_players: Any) -> int | None:
    if isinstance(actual_players, bool) or not isinstance(actual_players, int):
        return None
    return actual_players if 1 <= actual_players <= 4 else None


def _ineligibility_reasons(loot: Loot, players: int, cutter_mode: str) -> list[str]:
    # The postal van is synthetic loot and never inherits catalogue eligibility
    # flags.  In particular, it must not be suppressed by the cutter state.
    if loot.kind == "postal_van":
        return []

    reasons: list[str] = []
    # An unknown rule matters only when it can change this plan.  Keep the
    # nullable values as None in the public item payload; do not coerce them to
    # False while constructing an ineligible/requested warning.
    if players == 1:
        if loot.requires_two_players is True:
            reasons.append("requires_two_players")
        elif loot.requires_two_players is None:
            reasons.append("requires_two_players_unresolved")
    if cutter_mode == "not_acquired":
        if loot.requires_cutter is True:
            reasons.append("requires_cutter")
        elif loot.requires_cutter is None:
            reasons.append("requires_cutter_unresolved")
    return reasons


def _eligible_candidates(
    problem: PlanProblem, players: int, cutter_mode: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Split snapshot loot into solver input, excluded rows, and warnings."""

    candidates: list[dict[str, Any]] = []
    excluded_items: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    for loot in problem.loot:
        reasons = _ineligibility_reasons(loot, players, cutter_mode)
        if not reasons:
            candidates.append(loot.as_dict())
            continue

        excluded_items.append({"item": loot.as_dict(), "reasons": reasons})
        # Requested loot cannot bypass eligibility.  Only this exceptional,
        # action-required case needs a warning in addition to excluded_items.
        if loot.is_requested:
            warnings.append(
                _warning(
                    "requested_item_ineligible",
                    players=players,
                    item=loot,
                    reasons=reasons,
                )
            )
        unresolved_reasons = [reason for reason in reasons if reason.endswith("_unresolved")]
        if unresolved_reasons:
            warnings.append(
                _warning(
                    "location_eligibility_unresolved",
                    players=players,
                    item=loot,
                    reasons=unresolved_reasons,
                    value={
                        "eligibility_source": loot.eligibility_source,
                        "candidate_location_ids": list(loot.candidate_location_ids),
                        "unresolved_reasons": unresolved_reasons,
                    },
                )
            )
    return candidates, excluded_items, warnings


def calculate_plan(
    problem: PlanProblem,
    players: int,
    timeout_seconds: float = optimizer.DEFAULT_SOLVE_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Calculate one eligible crew plan for exactly one to four players."""

    players = _validate_players(players)
    cutter_mode = _normalized_cutter_mode(problem.cutter_mode)
    candidates, excluded_items, warnings = _eligible_candidates(problem, players, cutter_mode)

    if cutter_mode == PENDING_CUTTER_MODE:
        warnings.insert(
            0,
            _warning(
                "cutter_mode_pending",
                players=players,
                reasons=["cutter_mode_pending"],
                value=PENDING_CUTTER_MODE,
            ),
        )

    solved = optimizer.optimize(candidates, players, timeout_seconds=timeout_seconds)
    selected = solved["selected"]
    requested_unfit = solved["requested_unfit"]

    for unfit in requested_unfit:
        item = unfit
        # Optimizer returns the same candidate dict it received.  Reconstructing
        # the small public Loot shape here keeps warning fields canonical even
        # when a caller adds unrelated solver metadata in the future.
        unfit_loot = Loot(
            uid=str(item["uid"]),
            name=str(item["name"]),
            price=item["price"],
            bag_pct=item["bag_pct"],
            is_requested=bool(item.get("is_requested")),
            kind=item.get("kind", "sighting"),
            estimated=bool(item.get("estimated")),
            requires_two_players=item.get("requires_two_players"),
            requires_cutter=item.get("requires_cutter"),
            eligibility_source=str(item.get("eligibility_source") or "location"),
            candidate_location_ids=tuple(item.get("candidate_location_ids") or ()),
            location_eligibility_unresolved=bool(item.get("location_eligibility_unresolved")),
        )
        warnings.append(
            _warning(
                "requested_item_unfit",
                players=players,
                item=unfit_loot,
                reasons=["capacity_unfit"],
            )
        )

    selected_unconfirmed_postal = [
        row["item"]
        for row in selected
        if row["item"].get("kind") == "postal_van" and row["item"].get("estimated")
    ]
    for item in selected_unconfirmed_postal:
        postal = Loot(
            uid=str(item["uid"]),
            name=str(item["name"]),
            price=item["price"],
            bag_pct=item["bag_pct"],
            is_requested=bool(item.get("is_requested")),
            kind="postal_van",
            estimated=True,
        )
        warnings.append(
            _warning(
                "postal_van_price_unconfirmed",
                players=players,
                item=postal,
                reasons=["postal_van_price_unconfirmed"],
                value=postal.price,
            )
        )

    secondary_total = int(solved["total_value"])
    effective_primary = int(problem.effective_primary)
    team_total = effective_primary + secondary_total
    cutter_host_cost = int(problem.cutter_cost) if cutter_mode == "purchased" else 0
    approximate = bool(solved["approximate"])
    return {
        "players": players,
        "secondary_total": secondary_total,
        "secondary_per_player": secondary_total // players,
        "effective_primary": effective_primary,
        "team_total": team_total,
        "overall_per_player": team_total // players,
        "cutter_host_cost": cutter_host_cost,
        "host_take": (team_total // players) - cutter_host_cost,
        "has_estimates": bool(selected_unconfirmed_postal),
        "solve_status": "approximate" if approximate else "exact",
        "solve_note": solved["note"],
        "selected": selected,
        "skipped": solved["skipped"],
        "requested_unfit": requested_unfit,
        "capacity_used_per_bag": solved["capacity_used_per_bag"],
        "excluded_items": excluded_items,
        "warnings": warnings,
    }


def calculate_plan_set(
    problem: PlanProblem,
    timeout_seconds: float = optimizer.DEFAULT_SOLVE_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Calculate independent 1–4 player plans and choose the best ratio."""

    cutter_mode = _normalized_cutter_mode(problem.cutter_mode)
    plans = [
        calculate_plan(problem, players, timeout_seconds=timeout_seconds)
        for players in range(1, 5)
    ]
    actual_players = _actual_players_or_none(problem.actual_players)
    warnings: list[dict[str, Any]] = []
    if actual_players is None:
        warnings.append(
            _warning(
                "unsupported_legacy_actual_players",
                reasons=["unsupported_legacy_actual_players"],
                value=problem.actual_players,
            )
        )

    # A zero secondary total in every plan means that a recommendation would be
    # arbitrary.  Use Fraction rather than a float so ties are exact and stable.
    if all(plan["secondary_total"] == 0 for plan in plans):
        recommended_players: int | None = None
    else:
        recommended_players = min(
            plans,
            key=lambda plan: (-Fraction(plan["secondary_total"], plan["players"]), plan["players"]),
        )["players"]

    approximate_players = [
        plan["players"] for plan in plans if plan["solve_status"] == "approximate"
    ]
    if approximate_players:
        warnings.append(
            _warning(
                "recommendation_uses_approximate_plans",
                reasons=["approximate_plan"],
                value=approximate_players,
            )
        )

    return {
        "run_id": problem.run_id,
        "actual_players": actual_players,
        "recommended_players": recommended_players,
        "effective_primary": int(problem.effective_primary),
        "cutter_mode": cutter_mode,
        "plans": plans,
        "warnings": warnings,
    }
