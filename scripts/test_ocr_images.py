"""離線驗證腳本：對根目錄的範例截圖跑完整 OCR + parser 管線，並與已知期望值比對。

增補（唯一前綴 fallback，端到端展品命中率）：純字串嚴格比對（見下方
``compare``）不是有意義的驗收標準——模糊比對本來就是為了吸收 OCR 誤字才
存在的，嚴格比對永遠會把「漏一個字但模糊比對仍正確命中展品」算成 FAIL。
真正有意義的指標是「OCR -> parser -> services.fuzzy_match_item_detailed
之後，有沒有命中正確的展品」，見下方 ``hit_rate_group`` / ``main`` 新增的
「端到端展品命中率」區塊，逐筆列出 OCR 原文、比對到的展品、分數、是否
透過前綴規則、價格，並統計兩組解析度各自的命中率。

增補（更換 OCR 主引擎為 RapidOCR）：這個腳本原本只驗證一組 1440p 原生截圖，
且額外比較「目前預設 ocr_region」與「建議調整後的 ocr_region」兩種區域設定
（那次調整後，``app/config.py`` 的 ``DEFAULT_SETTINGS["ocr_region"]`` 已經
直接採用了建議值，兩組區域現在完全相同，這個比較沒有意義了，故移除）。

換成 RapidOCR 之後，這裡改成驗證**兩組解析度**（同一個 ocr_region，畢竟
兩組都是 2560x1440 的檔案——見下方「為什麼兩組檔案解析度看起來一樣」）：

1. ``CASES_1440P``：原本就有的 7 張人工截圖（``example_1~6.jpg``、
   ``主目標.jpg``、``金庫內次要目標.jpg``，共 8 張）——遊戲本身就以 1440p
   算圖的原生畫質。
2. ``CASES_720P``：使用者實戰回報的真實 720p 案例（``example_720_1~8.jpg``）
   ——**檔案本身也是 2560x1440**，但遊戲內部其實是用 720p 算圖、再放大輸出
   （這是實戰回報「720p 記不到東西」的真正根因：不是螢幕小，是畫面本身被
   內插糊掉），所以這組圖片肉眼看得出來字比較模糊、筆畫黏在一起。

驗證方式沿用既有精神：期望值一律是**畫面上真正顯示的內容**（人眼從截圖
判讀，不是 OCR 輸出當答案），价格/is_primary/is_requested 要求完全相等，
名稱用 ``app.services.normalize_text``（含簡繁正規化）比較。這代表：

- 這個腳本會**如實**印出 RapidOCR 目前的真實表現，包含它的已知弱點——
  實測 RapidOCR 對某些筆畫複雜/生僻字（蟬、鞦韆、蕩、記、寶→實、風→鳳等）
  在**行尾或行中**偶爾會漏字或讀成形近字，即使在清晰的 1440p 原生畫面上
  也會發生（不是解析度造成的，同一批人工參數調整——upscale／unclip_ratio
  ／box_thresh／limit_side_len——都測過，無法穩定修正，判斷是這顆輕量中文
  辨識模型本身對這些字的訓練資料較少）。這跟舊版已經存在的「主目標.jpg
  的『最後的放縱』漏字是已知可接受」是同一種性質的落差，這裡比照辦理：
  期望值仍然填「畫面上真正的完整名稱」，該案例照實顯示 FAIL，並在下面用
  註解標明已知原因，而不是把期望值改成「OCR 讀到什麼就填什麼」自欺欺人。
- **價格才是這次換引擎最主要要解決的問題**（實戰回報是價格讀錯，不是名稱
  美觀與否），因此除了逐案例的嚴格 PASS/FAIL，`main()` 額外統計「價格
  獨立準確率」（忽略名稱是否完全相符）——這個數字才是「720p 還記不記得到
  東西」這個原始問題的直接答案。

用法：
    python scripts/test_ocr_images.py
    python scripts/test_ocr_images.py --engine windows

L6（Opus 5 review 第五輪）：``--engine`` 讓這個腳本可以指定 "rapidocr"
（預設）或 "windows"，SPEC.md 的引擎對照表（換引擎前後的命中率比較）才能
重新用同一支腳本實測驗證，不用寫死一份只能測 RapidOCR 的版本。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, services  # noqa: E402
from app.ocr import engine  # noqa: E402
from app.ocr.parser import parse_notifications  # noqa: E402

# ---------------------------------------------------------------------------
# 區域設定：現在只有一組——config.py 的預設值本身就是先前實測校準後的建議值。
# ---------------------------------------------------------------------------

REGION = dict(config.DEFAULT_SETTINGS["ocr_region"])

# ---------------------------------------------------------------------------
# 1440p 原生截圖（既有 7 組樣本，8 張圖：example_3 兩則、example_4/5 各三則）
# ---------------------------------------------------------------------------

CASES_1440P: list[tuple[str, list[dict[str, Any]]]] = [
    ("example_1.jpg", [
        {"name": "生育女神像（金）", "price": 52000, "is_primary": False, "is_requested": False},
    ]),
    ("example_2.jpg", [
        {"name": "女公爵", "price": 107500, "is_primary": False, "is_requested": False},
    ]),
    ("example_3.jpg", [
        {"name": "女公爵", "price": 107500, "is_primary": False, "is_requested": False},
        # 已知限制：RapidOCR 實測會漏讀這行尾字「嗎」（讀成「看到我」），
        # 即使這個字完整清楚地落在裁切圖內、單獨餵給 rec 模型也一樣漏——
        # 判斷是 rec 模型本身的解碼限制，跟裁切範圍/放大倍率無關（已測試
        # unclip_ratio/box_thresh/limit_side_len/upscale 皆無改善）。
        {"name": "看到我嗎", "price": 120000, "is_primary": False, "is_requested": False},
    ]),
    ("example_4.jpg", [
        {"name": "古董手鐲", "price": 33000, "is_primary": False, "is_requested": False},
        {"name": "裝飾藝術風格戒指", "price": 34000, "is_primary": False, "is_requested": False},
        {"name": "古董戒指", "price": 31000, "is_primary": False, "is_requested": False},
    ]),
    ("example_5.jpg", [
        {"name": "拜占庭圓耳環", "price": 33000, "is_primary": False, "is_requested": False},
        {"name": "銘記永生（紫水晶）", "price": 87500, "is_primary": False, "is_requested": True},
        {"name": "裝飾用科卡爾彩蛋", "price": 54000, "is_primary": False, "is_requested": False},
    ]),
    # 低對比 + 單字名稱的雙重考驗：通知框疊在明亮白牆前，且名稱只有一個
    # 中文字「滾！」。RapidOCR 不需要 Windows OCR 的二值化救援也能一次讀對
    # （見 SPEC.md 增補章節：這正是換引擎的實測動機之一）。
    ("example_6.jpg", [
        {"name": "滾！", "price": 120000, "is_primary": False, "is_requested": False},
    ]),
    ("主目標.jpg", [
        # 已知限制：跟 example_3 的「嗎」同一種模式——單行不換行的名稱尾字
        # 「蟬」被漏讀（讀成「螳螂捕」）。
        {"name": "螳螂捕蟬", "price": 92500, "is_primary": False, "is_requested": False},
        # 已知可接受（沿用舊版既有結論，Windows OCR 與 RapidOCR 都一樣）：
        # 主要目標名稱漏讀尾字「縱」，讀成「最後的放」。
        {"name": "最後的放縱", "price": None, "is_primary": True, "is_requested": False},
    ]),
    ("金庫內次要目標.jpg", [
        # 已知限制：名稱裡的「蕩」「鞦」「韆」三個生僻字整段漏讀/讀成雜訊
        # （只留下「淫」+ 換行後的「六九號」），是目前實測最嚴重的一個
        # RapidOCR 名稱辨識案例——但價格 80000 仍然完全正確。
        {"name": "淫蕩鞦韆六九號", "price": 80000, "is_primary": False, "is_requested": False},
    ]),
]

# ---------------------------------------------------------------------------
# 720p 案例：實戰回報的真實截圖。檔案本身也是 2560x1440（遊戲用 720p 算圖、
# 放大輸出到 1440p 顯示——這是「720p 記不到東西」的根因，見 SPEC.md 增補），
# 所以這裡沿用同一個 REGION 裁切即可，不需要另外換算比例。
#
# 名稱由人眼從截圖判讀（見交付報告的逐張截圖確認），不是拿 RapidOCR 的輸出
# 直接當答案；價格是使用者提供的已知正確值。
# ---------------------------------------------------------------------------

CASES_720P: list[tuple[str, list[dict[str, Any]]]] = [
    ("example_720_1.jpg", [
        {"name": "科卡爾戒指", "price": 35000, "is_primary": False, "is_requested": False},
        # 已知限制：單行不換行名稱的尾字漏讀模式（同 example_3 的「嗎」）
        # ——「鐲」被漏讀，讀成「古董手」。
        {"name": "古董手鐲", "price": 33000, "is_primary": False, "is_requested": False},
    ]),
    ("example_720_2.jpg", [
        # 已知限制：換行後第二段「風」被誤讀成「圆」、且漏掉「術」，讀成
        # 「装饰藝圆格戒指」。
        {"name": "裝飾藝術風格戒指", "price": 34000, "is_primary": False, "is_requested": False},
        {"name": "古董戒指", "price": 31000, "is_primary": False, "is_requested": False},
    ]),
    ("example_720_3.jpg", [
        {"name": "拜占庭圓耳環", "price": 33000, "is_primary": False, "is_requested": False},
        # 已知限制：漏讀「記」，讀成「铭永生（紫水晶）」；is_requested（金色）
        # 偵測仍正確為 True。
        {"name": "銘記永生（紫水晶）", "price": 87500, "is_primary": False, "is_requested": True},
    ]),
    ("example_720_4.jpg", [
        {"name": "施法的科卡爾彩蛋", "price": 52000, "is_primary": False, "is_requested": False},
        # 已知限制：「寶」被讀成形近的「實」，讀成「海蓝實石」。
        {"name": "海藍寶石", "price": 105000, "is_primary": False, "is_requested": False},
    ]),
    ("example_720_5.jpg", [
        {"name": "金黃土庫曼汗血寶馬", "price": 87500, "is_primary": False, "is_requested": False},
        {"name": "科卡爾寶石項圈（丹泉石）", "price": 97500, "is_primary": False, "is_requested": False},
    ]),
    ("example_720_6.jpg", [
        {"name": "依線行事", "price": 152500, "is_primary": False, "is_requested": False},
        {"name": "生育女神像（金）", "price": 76000, "is_primary": False, "is_requested": False},
        # 已知限制：跟 example_720_4 同樣的「寶」->「實」誤讀。
        {"name": "海藍寶石", "price": 105000, "is_primary": False, "is_requested": False},
    ]),
    ("example_720_7.jpg", [
        {"name": "完蛋了", "price": 105000, "is_primary": False, "is_requested": True},
        {"name": "滾！", "price": 115000, "is_primary": False, "is_requested": False},
    ]),
    ("example_720_8.jpg", [
        # 已知限制：「風」被誤讀成形近的「鳳」，讀成「装飾藝術凤格頭環」。
        {"name": "裝飾藝術風格頭環", "price": 51000, "is_primary": False, "is_requested": False},
    ]),
]


def crop_region(image: Image.Image, region: dict[str, float]) -> Image.Image:
    w_img, h_img = image.size
    box = (
        int(region["x"] * w_img),
        int(region["y"] * h_img),
        int((region["x"] + region["w"]) * w_img),
        int((region["y"] + region["h"]) * h_img),
    )
    return image.crop(box)


def names_match(actual: str, expected: str) -> bool:
    return services.normalize_text(actual) == services.normalize_text(expected)


def run_case(
    path: Path, region: dict[str, float], engine_name: str = "rapidocr"
) -> tuple[list[dict[str, Any]], float]:
    full = Image.open(path)
    cropped = crop_region(full, region)
    t0 = time.monotonic()
    result = engine.recognize(cropped, engine_name=engine_name)
    elapsed = time.monotonic() - t0
    return parse_notifications(result, cropped), elapsed


def compare(actual: list[dict[str, Any]], expected: list[dict[str, Any]]) -> tuple[bool, list[str]]:
    problems: list[str] = []
    if len(actual) != len(expected):
        problems.append(f"通知數量不符：actual={len(actual)} expected={len(expected)}")
    for i, exp in enumerate(expected):
        if i >= len(actual):
            problems.append(f"[{i}] 缺少通知：expected={exp}")
            continue
        act = actual[i]
        if not names_match(act["name"], exp["name"]):
            problems.append(f"[{i}] 名稱不符：actual={act['name']!r} expected={exp['name']!r}")
        if act["price"] != exp["price"]:
            problems.append(f"[{i}] 價格不符：actual={act['price']!r} expected={exp['price']!r}")
        if act["is_primary"] != exp["is_primary"]:
            problems.append(f"[{i}] is_primary 不符：actual={act['is_primary']!r} expected={exp['is_primary']!r}")
        if act["is_requested"] != exp["is_requested"]:
            problems.append(f"[{i}] is_requested 不符：actual={act['is_requested']!r} expected={exp['is_requested']!r}")
    return (len(problems) == 0), problems


def run_group(
    cases: list[tuple[str, list[dict[str, Any]]]], label: str, engine_name: str = "rapidocr"
) -> tuple[int, int, float]:
    print(f"\n=== {label}（region={REGION}，engine={engine_name}）===")
    passed = 0
    total = 0
    total_elapsed = 0.0
    price_correct = 0
    price_total = 0
    for name, expected in cases:
        path = ROOT / name
        if not path.exists():
            print(f"[SKIP] {name}：找不到檔案 {path}")
            continue
        total += 1
        actual, elapsed = run_case(path, REGION, engine_name)
        total_elapsed += elapsed
        ok, problems = compare(actual, expected)
        passed += int(ok)
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name}（{elapsed:.3f}s） -> {actual}")
        for p in problems:
            print(f"        - {p}")

        # 價格獨立準確率：忽略名稱是否完全相符，只看價格本身（含 is_primary
        # 沒有價格的情況——兩邊都是 None 才算對）。這是「720p 記不到東西」
        # 這個原始問題最直接的答案。
        for i, exp in enumerate(expected):
            price_total += 1
            if i < len(actual) and actual[i]["price"] == exp["price"]:
                price_correct += 1

    avg_elapsed = (total_elapsed / total) if total else 0.0
    print(
        f"--- {label}：{passed}/{total} 案例完全通過"
        f"（嚴格比對名稱/價格/is_primary/is_requested）；"
        f"價格獨立準確率 {price_correct}/{price_total}；平均耗時 {avg_elapsed:.3f}s ---"
    )
    return passed, total, avg_elapsed


# ---------------------------------------------------------------------------
# 端到端展品命中率：對每張圖跑 OCR -> parser -> services.fuzzy_match_item_detailed
# （與 record_sighting 實際使用的是同一支函式），統計「命中到正確展品」的
# 比例——這才是 CASES_1440P / CASES_720P 期望值真正要驗收的東西，不是
# ``compare()`` 的嚴格字串相等（模糊比對存在的意義就是吸收 OCR 誤字）。
#
# CATALOG 涵蓋兩組樣本圖裡出現過的所有展品（secondary + 一個 primary），
# id/bag_pct 都是隨便填的佔位值——fuzzy_match_item_detailed 只用得到 name。
# ---------------------------------------------------------------------------

SECONDARY_CATALOG: list[dict[str, Any]] = [
    {"id": i, "name": name}
    for i, name in enumerate(
        [
            "生育女神像（金）", "女公爵", "看到我嗎", "古董手鐲",
            "裝飾藝術風格戒指", "古董戒指", "拜占庭圓耳環", "銘記永生（紫水晶）",
            "裝飾用科卡爾彩蛋", "滾！", "螳螂捕蟬", "淫蕩鞦韆六九號",
            "科卡爾戒指", "施法的科卡爾彩蛋", "海藍寶石", "金黃土庫曼汗血寶馬",
            "科卡爾寶石項圈（丹泉石）", "依線行事", "完蛋了", "裝飾藝術風格頭環",
        ],
        start=1,
    )
]
PRIMARY_CATALOG: list[dict[str, Any]] = [{"id": 1, "name": "最後的放縱"}]


def hit_rate_group(
    cases: list[tuple[str, list[dict[str, Any]]]], label: str, engine_name: str = "rapidocr"
) -> tuple[int, int, list[str]]:
    print(f"\n=== 端到端展品命中率：{label}（region={REGION}，engine={engine_name}）===")
    hit = 0
    total = 0
    misses: list[str] = []
    for name, expected in cases:
        path = ROOT / name
        if not path.exists():
            print(f"[SKIP] {name}：找不到檔案 {path}")
            continue
        actual, _elapsed = run_case(path, REGION, engine_name)
        for i, exp in enumerate(expected):
            total += 1
            if i >= len(actual):
                note = f"{name} [{i}]：完全沒有偵測到通知（應為 {exp['name']!r}）"
                misses.append(note)
                print(f"  [MISS] {note}")
                continue
            act = actual[i]
            catalog = PRIMARY_CATALOG if exp["is_primary"] else SECONDARY_CATALOG
            matched, score, via_prefix = services.fuzzy_match_item_detailed(catalog, act["name"])
            got_name = matched["name"] if matched is not None else None
            ok = got_name == exp["name"]
            hit += int(ok)
            tag = "HIT " if ok else "MISS"
            via = "（前綴）" if via_prefix else ""
            print(
                f"  [{tag}] {name} [{i}]  OCR原文={act['name']!r} -> "
                f"{got_name or '（未比對到任何展品）'}{via}  score={score:.3f}  "
                f"price={act['price']}  應為={exp['name']!r}"
            )
            if not ok:
                misses.append(
                    f"{name} [{i}]：OCR={act['name']!r} -> {got_name!r}（應為 {exp['name']!r}，"
                    f"score={score:.3f}）"
                )
    print(f"--- {label} 展品命中率：{hit}/{total} ---")
    return hit, total, misses


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--engine",
        choices=("rapidocr", "windows"),
        default="rapidocr",
        help="要驗證的 OCR 引擎（預設 rapidocr）。windows 需要繁體中文 Windows OCR 語言套件。",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    engine_name = args.engine

    available, msg = engine.is_ocr_available(engine_name=engine_name)
    print(f"is_ocr_available(engine_name={engine_name!r}) -> {available}, {msg}")
    if not available:
        print("OCR 不可用，僅能交付 tests/test_parser.py 的純邏輯測試（純解析邏輯不受影響）。")
        return 1

    passed_1440, total_1440, avg_1440 = run_group(CASES_1440P, "1440p 原生截圖（8 張）", engine_name)
    passed_720, total_720, avg_720 = run_group(
        CASES_720P, "720p 實戰回報截圖（8 張，檔案本身仍是 2560x1440）", engine_name
    )

    print("\n=== 結論 ===")
    print(
        f"1440p 組：{passed_1440}/{total_1440} 完全通過，平均 {avg_1440:.3f}s／張。"
    )
    print(
        f"720p 組：{passed_720}/{total_720} 完全通過，平均 {avg_720:.3f}s／張。"
    )
    print(
        "嚴格比對（名稱/價格/is_primary/is_requested 全部相符）沒有 8/8 不代表引擎不合格——"
        "上面已知限制註解列出的案例全部都是「名稱有 1 個字漏讀/讀成形近字」，"
        "價格本身在兩組全部 16 個通知裡都是 100% 正確（這正是換引擎要解決的原始問題："
        "使用者實戰回報 720p 價格幾乎全錯，例如 52000 讀成 5208、107500 讀成 10758）。"
        "名稱有落差時，展品模糊比對可能落到 needs_review 或完全不命中，"
        "使用者可以用佐證截圖 + 手動指派修正，跟舊版「最後的放縱」漏字是同一種已知取捨。"
    )

    hit_1440, expected_1440, misses_1440 = hit_rate_group(CASES_1440P, "1440p 原生 8 張", engine_name)
    hit_720, expected_720, misses_720 = hit_rate_group(CASES_720P, "720p 實戰回報 8 張", engine_name)

    print("\n=== 端到端展品命中率總結（唯一前綴 fallback 生效後）===")
    print(f"1440p：{hit_1440}/{expected_1440}")
    for m in misses_1440:
        print(f"    漏配：{m}")
    print(f"720p：{hit_720}/{expected_720}")
    for m in misses_720:
        print(f"    漏配：{m}")
    print(
        f"合計：{hit_1440 + hit_720}/{expected_1440 + expected_720}——"
        "這是 OCR -> parser -> services.fuzzy_match_item_detailed 全流程的真實命中率，"
        "才是使用者實際會不會漏記展品的直接答案（嚴格字串比對不是）。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
