"""main.py 的啟動流程邏輯測試（HIGH-2 的 zhconv smoke test、HIGH-3 的
watcher 無條件啟動）。不牽涉真的 uvicorn/webbrowser——用 monkeypatch 換掉
外部呼叫，只驗證 main.py 自己的決策邏輯。
"""
from __future__ import annotations

import socket

import main


def _find_adjacent_bindable_ports() -> int:
    """Let the OS choose a candidate base port whose successor is also free.

    The test below needs a real listener on ``base`` and expects the next
    candidate to be ``base + 1``.  Never assume the developer machine leaves
    8765/8766 unused, and reject 65535 so the successor cannot overflow the
    TCP port range.
    """
    for _ in range(100):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind((main.HOST, 0))
            base = probe.getsockname()[1]

        if base >= 65535:
            continue

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as successor:
            try:
                successor.bind((main.HOST, base + 1))
            except OSError:
                continue

        return base

    raise AssertionError("could not find adjacent bindable local test ports")


# ---------------------------------------------------------------------------
# HIGH-2：check_zhconv() smoke test
# ---------------------------------------------------------------------------

def test_check_zhconv_returns_true_when_conversion_works():
    assert main.check_zhconv() is True


def test_check_zhconv_returns_false_when_convert_raises(monkeypatch):
    import zhconv

    def _boom(text, target):
        raise RuntimeError("zhcdict.json not found")

    monkeypatch.setattr(zhconv, "convert", _boom)
    assert main.check_zhconv() is False


def test_check_zhconv_returns_false_when_conversion_result_is_unexpected(monkeypatch):
    """轉換沒有丟例外，但結果不是預期的繁體——理論上不會發生，但 smoke test
    要能把「跑起來但結果不對」的異常也攔下來，不是只檢查有沒有丟例外。"""
    import zhconv

    monkeypatch.setattr(zhconv, "convert", lambda text, target: "不是測試")
    assert main.check_zhconv() is False


# ---------------------------------------------------------------------------
# HIGH-3：launch_after_ready 無條件啟動 watcher（即使目前引擎不可用）
# ---------------------------------------------------------------------------

def test_launch_after_ready_starts_watcher_even_when_ocr_unavailable(monkeypatch):
    """背景：main.py 原本只有 ocr_available 為真時才呼叫 start_watcher——
    RapidOCR 起不來時 watcher 執行緒從頭到尾沒被建立，使用者到設定頁切換
    引擎的救援路徑完全無效。修法：無條件呼叫 start_watcher（watcher 本身
    有 per-frame 的節流，失敗不會讓迴圈掛掉），這裡驗證 ocr_available=False
    時 start_watcher 仍然會被呼叫。"""
    import app.ocr as ocr_module

    calls = []
    monkeypatch.setattr(main, "wait_for_server", lambda port, timeout=20.0: True)
    monkeypatch.setattr(main.webbrowser, "open", lambda url: None)
    monkeypatch.setattr(ocr_module, "start_watcher", lambda port: calls.append(port))

    main.launch_after_ready(port=8765, ocr_available=False)

    assert calls == [8765], "ocr_available=False 時 start_watcher 仍然應該被呼叫（HIGH-3）"


def test_launch_after_ready_starts_watcher_when_ocr_available(monkeypatch):
    """反向：ocr_available=True 時行為維持不變，watcher 一樣要啟動。"""
    import app.ocr as ocr_module

    calls = []
    monkeypatch.setattr(main, "wait_for_server", lambda port, timeout=20.0: True)
    monkeypatch.setattr(main.webbrowser, "open", lambda url: None)
    monkeypatch.setattr(ocr_module, "start_watcher", lambda port: calls.append(port))

    main.launch_after_ready(port=8765, ocr_available=True)

    assert calls == [8765]


def test_launch_after_ready_does_not_crash_when_watcher_start_fails(monkeypatch):
    """watcher 啟動本身失敗（例如意外例外）不該讓 launch_after_ready 整個
    掛掉——沿用既有「不讓 UI 掛掉」的原則。"""
    import app.ocr as ocr_module

    def _boom(port):
        raise RuntimeError("boom")

    monkeypatch.setattr(main, "wait_for_server", lambda port, timeout=20.0: True)
    monkeypatch.setattr(main.webbrowser, "open", lambda url: None)
    monkeypatch.setattr(ocr_module, "start_watcher", _boom)

    main.launch_after_ready(port=8765, ocr_available=True)  # 不應該拋出例外


# ---------------------------------------------------------------------------
# B16：預設 port 被占用時要選下一個，不可被 Windows SO_REUSEADDR 誤判。
# ---------------------------------------------------------------------------

def test_find_free_port_skips_a_reuseaddr_listener_then_reuses_it():
    """Windows 上舊 probe 也開 SO_REUSEADDR，會把同樣開啟此選項的既有
    listener 誤判為可用，直到 uvicorn 真正 bind 才以 WinError 10048 結束。

    因此 holder 明確重現那個 Windows socket 條件；若把 production probe
    mutation 回舊的 SO_REUSEADDR，Windows 會錯回傳 base（這個 assertion
    失敗）。動態挑選相鄰可 bind 的 port，避免假設 8765/8766 在任何開發機
    都空閒；finally 確保即使 assertion 失敗也釋放 holder。
    """
    base = _find_adjacent_bindable_ports()
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        holder.bind((main.HOST, base))
        holder.listen(1)
        assert main.find_free_port(base, tries=2) == base + 1
    finally:
        holder.close()

    assert main.find_free_port(base, tries=1) == base
