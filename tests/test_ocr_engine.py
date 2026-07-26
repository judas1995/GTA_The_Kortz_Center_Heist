"""增補（更換 OCR 引擎）：引擎切換 dispatcher（app/ocr/engine.py）與 RapidOCR
座標合成（app/ocr/engine_rapid.py）的純邏輯測試。

不需要真的跑 RapidOCR / winsdk：dispatcher 測試用 monkeypatch 換掉
``engine_rapid`` / ``engine_windows`` 的函式；座標合成測試直接呼叫
``engine_rapid._line_to_ocr_line``（純幾何計算，不牽涉 onnxruntime）。
"""
from __future__ import annotations

import asyncio

import pytest
from PIL import Image

from app.ocr import engine, engine_rapid, engine_windows


# ---------------------------------------------------------------------------
# dispatcher：engine_name 決定要轉發給哪個 backend
# ---------------------------------------------------------------------------

def test_unknown_engine_name_falls_back_to_default():
    """不論分支的預設引擎是哪一個（main 是 rapidocr、win-ocr-only 是
    windows），engine_name 為 None／不合法時都要退回 DEFAULT_ENGINE，
    而合法名稱一律照傳。刻意對照常數而不是寫死字串，讓同一份測試在
    兩條分支上都成立。"""
    assert engine.DEFAULT_ENGINE in engine.VALID_ENGINES
    assert engine._resolve_engine(None) == engine.DEFAULT_ENGINE
    assert engine._resolve_engine("not-a-real-engine") == engine.DEFAULT_ENGINE
    assert engine._resolve_engine("windows") == "windows"
    assert engine._resolve_engine("rapidocr") == "rapidocr"


def test_is_ocr_available_dispatches_to_selected_backend(monkeypatch):
    monkeypatch.setattr(engine_rapid, "is_ocr_available", lambda: (True, "rapid ok"))
    monkeypatch.setattr(engine_windows, "is_ocr_available", lambda: (False, "windows not ok"))

    expected_default = (True, "rapid ok") if engine.DEFAULT_ENGINE == "rapidocr" else (False, "windows not ok")
    assert engine.is_ocr_available() == expected_default
    assert engine.is_ocr_available(engine_name="rapidocr") == (True, "rapid ok")
    assert engine.is_ocr_available(engine_name="windows") == (False, "windows not ok")
    # 不合法的引擎名稱一律退回這條分支的預設引擎。
    assert engine.is_ocr_available(engine_name="garbage") == expected_default


def test_recognize_async_dispatches_to_selected_backend(monkeypatch):
    calls: list[str] = []

    async def fake_rapid(image):
        calls.append("rapid")
        return "rapid-result"

    async def fake_windows(image):
        calls.append("windows")
        return "windows-result"

    monkeypatch.setattr(engine_rapid, "recognize_async", fake_rapid)
    monkeypatch.setattr(engine_windows, "recognize_async", fake_windows)

    img = Image.new("RGB", (10, 10))

    expected_default = (
        "rapid-result" if engine.DEFAULT_ENGINE == "rapidocr" else "windows-result"
    )
    result_default = asyncio.run(engine.recognize_async(img))
    assert result_default == expected_default
    assert calls[-1] == ("rapid" if engine.DEFAULT_ENGINE == "rapidocr" else "windows")

    result_windows = asyncio.run(engine.recognize_async(img, engine_name="windows"))
    assert result_windows == "windows-result"
    assert calls[-1] == "windows"


def test_resolution_warning_dispatches_to_selected_backend(monkeypatch):
    monkeypatch.setattr(engine_rapid, "resolution_warning", lambda image: None)
    monkeypatch.setattr(engine_windows, "resolution_warning", lambda image: "低解析度警告")

    img = Image.new("RGB", (10, 10))
    # 明確指定引擎：這個測試驗的是「分派到哪個 backend」，不該依賴
    # 哪一條分支的預設引擎（main=rapidocr、win-ocr-only=windows）。
    assert engine.resolution_warning(img, engine_name="rapidocr") is None
    assert engine.resolution_warning(img, engine_name="windows") == "低解析度警告"


# ---------------------------------------------------------------------------
# engine_rapid：把行的四點多邊形 + 文字合成逐字 OcrWord（無 winsdk/onnxruntime
# 相依，純幾何計算）
# ---------------------------------------------------------------------------

def test_line_to_ocr_line_splits_evenly_by_char_count():
    # 一個矩形框（左上/右上/右下/左下，PaddleOCR 慣例），寬 300、高 25、
    # 左上角在 (100, 80)，文字 3 個字。
    box = [[100.0, 80.0], [400.0, 80.0], [400.0, 105.0], [100.0, 105.0]]
    line = engine_rapid._line_to_ocr_line(box, "女公爵")
    assert line is not None
    assert line.text == "女公爵"
    assert len(line.words) == 3

    # 每個字寬度相等（等分），且左右邊界剛好覆蓋整個框。
    char_w = 300.0 / 3
    for i, w in enumerate(line.words):
        assert w.text == "女公爵"[i]
        assert abs(w.x - (100.0 + i * char_w)) < 1e-6
        assert abs(w.w - char_w) < 1e-6
        # 上下緣對所有字都一樣，等於整行的上下緣。
        assert abs(w.y - 80.0) < 1e-6
        assert abs(w.h - 25.0) < 1e-6

    # 等分不改變整行的外接框：第一個字左緣＝行左緣，最後一個字右緣＝行右緣。
    assert line.words[0].x == 100.0
    assert abs((line.words[-1].x + line.words[-1].w) - 400.0) < 1e-6


def test_line_to_ocr_line_handles_empty_text():
    box = [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]]
    assert engine_rapid._line_to_ocr_line(box, "") is None


def test_line_to_ocr_line_bbox_matches_line_extent_for_price_line():
    """驗證這個合成方式不會影響既有的 bbox（截圖佐證）計算：不論字數多少，
    min/max 算出來的外框都等於這一行本身的四點框。"""
    box = [[123.0, 143.0], [284.0, 143.0], [284.0, 168.0], [123.0, 168.0]]
    line = engine_rapid._line_to_ocr_line(box, "價值：33000元")
    assert line is not None
    left = min(w.x for w in line.words)
    top = min(w.y for w in line.words)
    right = max(w.x + w.w for w in line.words)
    bottom = max(w.y + w.h for w in line.words)
    assert abs(left - 123.0) < 1e-6
    assert abs(top - 143.0) < 1e-6
    assert abs(right - 284.0) < 1e-6
    assert abs(bottom - 168.0) < 1e-6


def test_line_to_ocr_line_last_char_right_edge_matches_line_right_edge_regression():
    """MEDIUM-4（Opus 5 review 第五輪）：word 等分「不改變行的外接框」是
    parser 三個功能（黃色偵測／截圖佐證 bbox／名稱切出）能安全共用這份合成
    座標的前提，其中「最後一個字的右緣＝行右緣」尤其重要——截圖佐證的 bbox
    與黃色偵測都仰賴外接框確實涵蓋到最後一個字。真正的座標誤差來源不是
    等分本身（見 MEDIUM-4 的分析：等分在數學上永遠精確吻合外接框），而是
    RapidOCR 偵測框涵蓋整行、但 rec 輸出漏字時，字數 n 變少、單字寬度被
    撐開——但那是「輸入的字數變少」的問題，不是這個合成函式本身的 bug。
    這裡對多組可能觸發浮點捨入誤差的寬度／字數組合（質數字數、無法整除
    寬度）做迴歸測試，釘住這個不變量，避免未來有人改動等分演算法（例如
    改成逐字各自四捨五入寬度、累加座標）而不小心打破它。"""
    cases = [
        (300.0, 3),
        (301.0, 7),
        (100.0, 1),
        (333.3, 5),
        (10.0, 13),
        (999.97, 11),
    ]
    for width, n_chars in cases:
        box = [[0.0, 0.0], [width, 0.0], [width, 20.0], [0.0, 20.0]]
        text = "測" * n_chars
        line = engine_rapid._line_to_ocr_line(box, text)
        assert line is not None
        assert len(line.words) == n_chars
        first, last = line.words[0], line.words[-1]
        assert abs(first.x - 0.0) < 1e-6, f"width={width} n_chars={n_chars}：第一字左緣應等於行左緣"
        assert abs((last.x + last.w) - width) < 1e-6, (
            f"width={width} n_chars={n_chars}：最後一字右緣={last.x + last.w} 應等於行右緣={width}"
        )


def test_resolution_warning_rapid_only_warns_on_extreme_tiny_capture():
    assert engine_rapid.resolution_warning(Image.new("RGB", (307, 374))) is None
    assert engine_rapid.resolution_warning(Image.new("RGB", (200, 200))) is None
    warning = engine_rapid.resolution_warning(Image.new("RGB", (10, 10)))
    assert warning is not None
    assert "重新框選" in warning
