"""限時、可驗證的多背包最佳化。

``optimize`` 會先以精確的 branch-and-bound 搜尋同時決定「選哪些物品」及
「各自放進哪個背包」。求解時間超過可注入的 deadline 時，才退回可行、可重現
的 FFD／價值密度近似解；其他錯誤一律維持原樣拋出。

輸入的 ``sightings`` 是 API 已篩選好的次要目標，每個 dict 至少有 ``uid``、
``name``、``price``、``bag_pct`` 與 ``is_requested``。``uid`` 在一次呼叫中
應唯一，並同時作為穩定 tie-break 的依據。
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import math
from time import perf_counter
from typing import Any


# 保留既有 public 常數型別，內部所有容量計算都使用 Decimal，避免 0.1 + 0.2
# 這類 binary float 誤差改變可行性判斷。
BAG_CAPACITY = 100.0
_BAG_CAPACITY = Decimal("100")
DEFAULT_SOLVE_TIMEOUT_SECONDS = 1.0


class _ExactSolveTimedOut(Exception):
    """精確搜尋超過 deadline 時的私有控制流程例外。"""


@dataclass(frozen=True)
class _Candidate:
    ordinal: int
    item: dict[str, Any]
    uid: str
    price: int
    weight: Decimal
    is_requested: bool


@dataclass(frozen=True)
class _Solution:
    selected_ordinals: frozenset[int]
    placements: tuple[tuple[_Candidate, int], ...]
    requested_count: int
    total_value: int
    capacity_used: Decimal
    selected_uids: tuple[str, ...]
    canonical_bags: tuple[tuple[str, ...], ...]


def _candidate_key(candidate: _Candidate) -> tuple[str, int]:
    return candidate.uid, candidate.ordinal


def _validate_players(players: int) -> int:
    """精確求解入口只接受目前產品支援的 1–4 人整數。"""
    if isinstance(players, bool) or not isinstance(players, int):
        raise TypeError("players 必須是非 bool 的整數")
    if not 1 <= players <= 4:
        raise ValueError("players 必須介於 1 到 4")
    return players


def _validate_price(price: Any) -> int:
    """接受舊匯入的任意非 bool int，拒絕會破壞 objective 的非整數型別。"""
    if isinstance(price, bool) or not isinstance(price, int):
        raise TypeError("price 必須是非 bool 的整數")
    return price


def _prepare_candidates(sightings: list[dict[str, Any]]) -> list[_Candidate]:
    """複製求解所需資料，並用與輸入順序無關的順序建立搜尋樹。"""
    candidates: list[_Candidate] = []
    normalized_uids: set[str] = set()
    for ordinal, item in enumerate(sightings):
        uid = str(item["uid"])
        if not uid:
            raise ValueError("uid 不得為空")
        if uid in normalized_uids:
            raise ValueError(f"uid 必須唯一：{uid!r}")
        normalized_uids.add(uid)
        try:
            weight = Decimal(str(item["bag_pct"]))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError("bag_pct 必須是有限的十進位數") from exc
        if not weight.is_finite() or weight < 0:
            raise ValueError("bag_pct 必須是非負且有限的十進位數")
        candidates.append(
            _Candidate(
                ordinal=ordinal,
                item=item,
                uid=uid,
                price=_validate_price(item["price"]),
                weight=weight,
                is_requested=bool(item.get("is_requested")),
            )
        )

    # 指定品先走，接著大件優先，較早遇到有競爭力的 incumbent；兩個排序鍵
    # 都是資料本身，不使用 sightings 的輸入位置。
    return sorted(
        candidates,
        key=lambda candidate: (
            not candidate.is_requested,
            -candidate.weight,
            -candidate.price,
            candidate.uid,
        ),
    )


def _validate_timeout(timeout_seconds: float) -> float:
    """在進入 timeout fallback 的 try 區塊前驗證，避免壞設定被靜默吞掉。"""
    if isinstance(timeout_seconds, bool):
        raise TypeError("timeout_seconds 必須是非 bool 的有限數字")
    try:
        timeout = float(timeout_seconds)
    except (TypeError, ValueError) as exc:
        raise TypeError("timeout_seconds 必須是有限的非負數字") from exc
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError("timeout_seconds 必須是有限的非負數字")
    return timeout


def _check_deadline(deadline: float) -> None:
    # >= 使 timeout_seconds=0 保證在精確搜尋開始前立即走 timeout 路徑。
    if perf_counter() >= deadline:
        raise _ExactSolveTimedOut


def _canonical_bag_contents(
    placements: tuple[tuple[_Candidate, int], ...] | list[tuple[_Candidate, int]],
    num_bags: int,
) -> tuple[tuple[_Candidate, ...], ...]:
    """消除背包標籤與內容順序，得到唯一可輸出的 bag 排列。"""
    bags: list[list[_Candidate]] = [[] for _ in range(num_bags)]
    for candidate, bag_idx in placements:
        bags[bag_idx].append(candidate)

    ordered_contents = [tuple(sorted(contents, key=_candidate_key)) for contents in bags]
    # 非空背包先列，讓使用者不會先看到一排空背包；各 bag 的 UID tuple 再作
    # 穩定排序。這也作為同一 selected set 有多種分袋方式時的最終 tie-break。
    return tuple(sorted(ordered_contents, key=lambda contents: (not contents, tuple(c.uid for c in contents))))


def _solution_from(
    selected: list[_Candidate],
    placements: list[tuple[_Candidate, int]],
    num_bags: int,
) -> _Solution:
    canonical_contents = _canonical_bag_contents(placements, num_bags)
    return _Solution(
        selected_ordinals=frozenset(candidate.ordinal for candidate in selected),
        placements=tuple(placements),
        requested_count=sum(candidate.is_requested for candidate in selected),
        total_value=sum(candidate.price for candidate in selected),
        capacity_used=sum((candidate.weight for candidate in selected), Decimal("0")),
        selected_uids=tuple(sorted(candidate.uid for candidate in selected)),
        canonical_bags=tuple(tuple(candidate.uid for candidate in contents) for contents in canonical_contents),
    )


def _is_better(candidate: _Solution, incumbent: _Solution) -> bool:
    """比較題目要求的 lexicographic objective，再以 canonical 分袋定序。"""
    if candidate.requested_count != incumbent.requested_count:
        return candidate.requested_count > incumbent.requested_count
    if candidate.total_value != incumbent.total_value:
        return candidate.total_value > incumbent.total_value
    if candidate.capacity_used != incumbent.capacity_used:
        return candidate.capacity_used < incumbent.capacity_used
    if candidate.selected_uids != incumbent.selected_uids:
        return candidate.selected_uids < incumbent.selected_uids
    return candidate.canonical_bags < incumbent.canonical_bags


def _solve_exact(
    candidates: list[_Candidate], num_bags: int, deadline: float
) -> _Solution:
    """精確 DFS：每個節點同時決定選取與放進哪一個背包。

    ``remaining_requested`` 與 ``remaining_positive_value`` 是保守（因此安全）
    上界：前者忽略容量限制，後者甚至假設所有正價物品都可免費塞進來。
    """
    _check_deadline(deadline)
    count = len(candidates)
    remaining_requested = [0] * (count + 1)
    remaining_positive_value = [0] * (count + 1)
    for index in range(count - 1, -1, -1):
        item = candidates[index]
        remaining_requested[index] = remaining_requested[index + 1] + int(item.is_requested)
        remaining_positive_value[index] = remaining_positive_value[index + 1] + max(0, item.price)

    best = _solution_from([], [], num_bags)
    bag_remaining = [_BAG_CAPACITY] * num_bags
    # 與 bag_remaining 並行維護，讓 symmetry pruning 能比較完整 bag state，
    # 不必每次從 placements 線性掃回目前 contents。
    bag_contents: list[list[_Candidate]] = [[] for _ in range(num_bags)]
    selected: list[_Candidate] = []
    placements: list[tuple[_Candidate, int]] = []

    def visit(index: int, requested_count: int, total_value: int, capacity_used: Decimal) -> None:
        nonlocal best
        _check_deadline(deadline)

        # 安全上界 1：即使把後面所有指定品都拿到，仍無法追上 incumbent。
        requested_upper = requested_count + remaining_requested[index]
        if requested_upper < best.requested_count:
            return

        # 安全上界 2：無視所有容量限制、只加上正價物品，仍無法追上 incumbent。
        value_upper = total_value + remaining_positive_value[index]
        if requested_upper == best.requested_count and value_upper < best.total_value:
            return

        # 容量只能增加；在前兩項完全打平時，已經較差的容量不必展開。
        if (
            requested_upper == best.requested_count
            and value_upper == best.total_value
            and capacity_used > best.capacity_used
        ):
            return

        if index == count:
            solved = _solution_from(selected, placements, num_bags)
            if _is_better(solved, best):
                best = solved
            return

        candidate = candidates[index]

        # 只有「剩餘容量與目前 contents 都相同」的背包才真正可交換。只看
        # remaining 會錯砍零重量物品的不同分袋，進而錯過 canonical 最小解。
        seen_bag_states: set[tuple[Decimal, tuple[str, ...]]] = set()
        for bag_idx, remaining in sorted(enumerate(bag_remaining), key=lambda pair: (pair[1], pair[0])):
            bag_state = (remaining, tuple(item.uid for item in bag_contents[bag_idx]))
            if remaining < candidate.weight or bag_state in seen_bag_states:
                continue
            seen_bag_states.add(bag_state)
            bag_remaining[bag_idx] -= candidate.weight
            bag_contents[bag_idx].append(candidate)
            selected.append(candidate)
            placements.append((candidate, bag_idx))
            visit(
                index + 1,
                requested_count + int(candidate.is_requested),
                total_value + candidate.price,
                capacity_used + candidate.weight,
            )
            placements.pop()
            selected.pop()
            bag_contents[bag_idx].pop()
            bag_remaining[bag_idx] += candidate.weight

        # 不選這件也必須探索：指定品不可全拿時，正是這個分支決定最大可拿數。
        visit(index + 1, requested_count, total_value, capacity_used)

    visit(0, 0, 0, Decimal("0"))
    return best


def _ffd_requested(
    requested: list[_Candidate], num_bags: int
) -> tuple[list[tuple[_Candidate, int]], list[Decimal]]:
    """timeout fallback 的 deterministic First-Fit-Decreasing 指定品階段。"""
    remaining = [_BAG_CAPACITY] * num_bags
    placements: list[tuple[_Candidate, int]] = []
    for candidate in sorted(requested, key=lambda item: (-item.weight, item.uid)):
        for bag_idx, free in enumerate(remaining):
            if free >= candidate.weight:
                remaining[bag_idx] -= candidate.weight
                placements.append((candidate, bag_idx))
                break
    return placements, remaining


def _density_key(candidate: _Candidate) -> tuple[Any, ...]:
    """可重現的 density 順序；零重量不做除法，排在最前面。"""
    if candidate.weight == 0:
        return (0, -candidate.price, candidate.uid)
    return (1, -(Decimal(candidate.price) / candidate.weight), -candidate.price, candidate.weight, candidate.uid)


def _solve_fallback(candidates: list[_Candidate], num_bags: int) -> _Solution:
    """精確求解逾時後的可行近似：FFD 指定品，再 density greedy optional。"""
    requested = [candidate for candidate in candidates if candidate.is_requested]
    optional = [candidate for candidate in candidates if not candidate.is_requested]
    placements, remaining = _ffd_requested(requested, num_bags)
    selected_ordinals = {candidate.ordinal for candidate, _ in placements}

    # fallback 為控制成本，刻意略過不增加總價的 optional；因此它不保證重現
    # 精確搜尋在零價零重量項目上依 UID lexicographic tie-break 得到的選擇。
    for candidate in sorted(
        (candidate for candidate in optional if candidate.price > 0),
        key=_density_key,
    ):
        for bag_idx, free in enumerate(remaining):
            if free >= candidate.weight:
                remaining[bag_idx] -= candidate.weight
                placements.append((candidate, bag_idx))
                selected_ordinals.add(candidate.ordinal)
                break

    selected = [candidate for candidate in candidates if candidate.ordinal in selected_ordinals]
    return _solution_from(selected, placements, num_bags)


def _result_from_solution(
    solution: _Solution,
    candidates: list[_Candidate],
    num_bags: int,
    *,
    approximate: bool,
    note: str,
) -> dict[str, Any]:
    canonical_contents = _canonical_bag_contents(solution.placements, num_bags)
    selected = []
    capacity_used_per_bag = []
    for bag_idx, contents in enumerate(canonical_contents):
        used = sum((candidate.weight for candidate in contents), Decimal("0"))
        capacity_used_per_bag.append(float(used.quantize(Decimal("0.0001"))))
        selected.extend({"item": candidate.item, "bag": bag_idx} for candidate in contents)

    unselected_requested = [
        candidate.item
        for candidate in sorted(candidates, key=_candidate_key)
        if candidate.is_requested and candidate.ordinal not in solution.selected_ordinals
    ]
    skipped = [
        candidate.item
        for candidate in sorted(candidates, key=_candidate_key)
        if not candidate.is_requested and candidate.ordinal not in solution.selected_ordinals
    ]
    return {
        "selected": selected,
        "skipped": skipped,
        "total_value": solution.total_value,
        "capacity_used_per_bag": capacity_used_per_bag,
        "requested_unfit": unselected_requested,
        "approximate": approximate,
        "note": note,
    }


def optimize(
    sightings: list[dict[str, Any]],
    players: int,
    *,
    timeout_seconds: float = DEFAULT_SOLVE_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """回傳最佳背包組合；只有精確搜尋逾時才以近似解回應。

    排序、tie-break 與輸出的背包標籤都由候選資料本身決定，因此同一組
    sightings 即使改變輸入順序，仍會得到完全一致的 selected / bag index。
    """
    timeout = _validate_timeout(timeout_seconds)
    num_bags = _validate_players(players)
    deadline = perf_counter() + timeout
    candidates = _prepare_candidates(sightings)

    try:
        solution = _solve_exact(candidates, num_bags, deadline)
    except _ExactSolveTimedOut:
        fallback = _solve_fallback(candidates, num_bags)
        return _result_from_solution(
            fallback,
            candidates,
            num_bags,
            approximate=True,
            note="精確計算逾時，已改用可行近似解。",
        )

    return _result_from_solution(
        solution,
        candidates,
        num_bags,
        approximate=False,
        note="已證明為精確最優解。",
    )
