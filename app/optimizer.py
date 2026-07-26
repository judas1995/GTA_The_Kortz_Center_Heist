"""背包最佳化：黃色指定貨物強制必拿，其餘以總價最大化選取。

輸入的 ``sightings`` 是「已排除主目標、已排除未比對到展品的 sighting」之後的
list[dict]，每個 dict 至少要有：

- ``uid``：sighting 的唯一識別（原樣回傳，方便前端對應）
- ``name``：顯示名稱
- ``price``：int，該次偵察的價格
- ``bag_pct``：float，占背包容量的百分比（0~100 尺度，一個背包容量為 100.0）
- ``is_requested``：bool，是否為買家指定（黃色）→ 強制必拿

呼叫端（api.py）負責把 run 底下的 sightings 篩成上述格式再傳進來
（主目標不佔背包、不參與最佳化；未比對到展品的 sighting 沒有 bag_pct 也應排除）。

演算法：
1. 強制必拿（is_requested）先用 First-Fit-Decreasing（依 bag_pct 由大到小，
   依序塞進第一個裝得下的背包）塞入。塞不下的強制品放進 ``requested_unfit``，
   不佔用任何背包、不計入總價。
2. 剩餘可自由選擇的物品，以「總價最大化」為目標：
   - 件數 <= 18：全枚舉子集（2^n），每個子集用 FFD 檢查是否能塞進剩餘容量，
     取「可行子集中總價最高」者。
   - 件數 > 18：全枚舉不可行，退化為「價值密度（price ÷ bag_pct）由高到低」
     的貪婪 FFD。
3. 回傳 selected / skipped / total_value / capacity_used_per_bag / requested_unfit。
"""
from __future__ import annotations

import math
from typing import Any

BAG_CAPACITY = 100.0
EXHAUSTIVE_LIMIT = 18


def _ffd_place(
    items: list[dict[str, Any]], bin_remaining: list[float]
) -> tuple[list[tuple[dict[str, Any], int]], list[dict[str, Any]]]:
    """First-Fit-Decreasing：依 bag_pct 由大到小逐一塞進第一個裝得下的背包。

    就地修改 ``bin_remaining``。回傳 (放置結果 [(item, bag_index), ...], 塞不下的 items)。
    """
    placements: list[tuple[dict[str, Any], int]] = []
    unfit: list[dict[str, Any]] = []
    for item in sorted(items, key=lambda it: it["bag_pct"], reverse=True):
        placed = False
        for bag_idx in range(len(bin_remaining)):
            if bin_remaining[bag_idx] >= item["bag_pct"] - 1e-9:
                bin_remaining[bag_idx] -= item["bag_pct"]
                placements.append((item, bag_idx))
                placed = True
                break
        if not placed:
            unfit.append(item)
    return placements, unfit


def _best_feasible_subset(
    items: list[dict[str, Any]], base_remaining: list[float]
) -> tuple[list[tuple[dict[str, Any], int]], list[dict[str, Any]], list[float]]:
    """在 <=18 件物品中窮舉子集，找出可塞進 base_remaining 且總價最高者。

    回傳 (放置結果, 未選入 items, 選中後的剩餘容量)。
    """
    n = len(items)
    best_value = -1.0
    best_mask = 0
    for mask in range(1 << n):
        value = 0
        subset = []
        for i in range(n):
            if mask & (1 << i):
                subset.append(items[i])
                value += items[i]["price"]
        if value <= best_value:
            continue
        remaining_copy = list(base_remaining)
        _placements, unfit = _ffd_place(subset, remaining_copy)
        if unfit:
            continue
        best_value = value
        best_mask = mask

    chosen = [items[i] for i in range(n) if best_mask & (1 << i)]
    skipped = [items[i] for i in range(n) if not (best_mask & (1 << i))]
    remaining_final = list(base_remaining)
    placements, _ = _ffd_place(chosen, remaining_final)
    return placements, skipped, remaining_final


def _greedy_by_density(
    items: list[dict[str, Any]], base_remaining: list[float]
) -> tuple[list[tuple[dict[str, Any], int]], list[dict[str, Any]], list[float]]:
    """件數過多（>18）時的退化策略：依價值密度貪婪 FFD。"""

    def density(it: dict[str, Any]) -> float:
        if it["bag_pct"] <= 0:
            return math.inf
        return it["price"] / it["bag_pct"]

    ordered = sorted(items, key=density, reverse=True)
    remaining = list(base_remaining)
    placements: list[tuple[dict[str, Any], int]] = []
    skipped: list[dict[str, Any]] = []
    for item in ordered:
        placed = False
        for bag_idx in range(len(remaining)):
            if remaining[bag_idx] >= item["bag_pct"] - 1e-9:
                remaining[bag_idx] -= item["bag_pct"]
                placements.append((item, bag_idx))
                placed = True
                break
        if not placed:
            skipped.append(item)
    return placements, skipped, remaining


def optimize(sightings: list[dict[str, Any]], players: int) -> dict[str, Any]:
    num_bags = max(1, players)
    bin_remaining = [BAG_CAPACITY] * num_bags

    forced = [s for s in sightings if s.get("is_requested")]
    optional = [s for s in sightings if not s.get("is_requested")]

    forced_placements, requested_unfit = _ffd_place(forced, bin_remaining)
    base_remaining = list(bin_remaining)

    if len(optional) <= EXHAUSTIVE_LIMIT:
        optional_placements, skipped, final_remaining = _best_feasible_subset(optional, base_remaining)
    else:
        optional_placements, skipped, final_remaining = _greedy_by_density(optional, base_remaining)

    all_placements = forced_placements + optional_placements
    total_value = sum(item["price"] for item, _bag in all_placements)
    capacity_used_per_bag = [round(BAG_CAPACITY - r, 4) for r in final_remaining]

    return {
        "selected": [{"item": item, "bag": bag_idx} for item, bag_idx in all_placements],
        "skipped": skipped,
        "total_value": total_value,
        "capacity_used_per_bag": capacity_used_per_bag,
        "requested_unfit": requested_unfit,
        # L4：即使在 <=18 件的窮舉分支，「子集可行性」本身仍是用 FFD 檢查
        # （多背包裝箱本身是 NP-hard，FFD 只是一個啟發式上界，不保證找到
        # 真正的最優裝法），所以整體結果一律標記為近似解，僅供參考，
        # 不是嚴格數學最優。
        "approximate": True,
        "note": "背包最佳化為近似解（啟發式裝箱），僅供參考，實際帶什麼仍請自行判斷。",
    }
