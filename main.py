"""GTA 柯茲中心搶劫 調查輔助記錄工具 — 主程式進入點。

雙擊執行（或 ``python main.py``）流程：

1. 印出繁中 banner。
2. 檢查目前選用的 OCR 引擎是否可用；不可用時印出安裝指引，但仍繼續啟動
   （此時只能用手動模式，網頁 UI 本身完全可用）。同時做一次 zhconv 簡繁
   正規化的 smoke test（HIGH-2），失敗一樣印出明確警告。
3. 找一個可用的 port（預設 8765，被占用就往上找）。
4. 啟動 uvicorn（``app.api:app``）。
5. 等後端就緒後用預設瀏覽器開啟 UI，並**無條件**啟動背景 OCR 監看
   （``app.ocr.start_watcher``，HIGH-3：即使目前引擎不可用也啟動，這樣
   使用者到設定頁切換引擎才會真的立即生效，見 launch_after_ready 的說明）。
6. Ctrl+C（或關閉視窗）即結束工具。

打包成 exe 後，``app/config.py`` 的 ``get_base_dir()`` 會偵測
``sys.frozen`` 並改用 exe 所在目錄當作 ``data/`` / ``preset.json`` 的
基準目錄；本檔案不需要另外處理路徑。
"""
from __future__ import annotations

import logging
import logging.handlers
import socket
import sys
import threading
import time
import webbrowser

APP_NAME = "GTA 柯茲中心搶劫 — 調查輔助記錄工具"
APP_VERSION = "1.0.0"
DEFAULT_PORT = 8765
HOST = "127.0.0.1"

# M12：單一實例鎖檔案物件——刻意保持行程存活期間都不關閉，讓 OS 等到行程
# 結束（正常關閉或當機都算）才自動釋放底層鎖，不會有「上次沒正常關閉就
# 永遠卡住」的殘留鎖檔問題。
_instance_lock_handle = None


def setup_logging(base_dir=None) -> None:
    """M6：main.py 原本完全沒有設定 logging，watcher.py／db.py 等模組的
    ``logger.exception(...)`` 只會印去 stderr，關掉主控台視窗就什麼都查不到。
    這裡加一個寫進 ``data/app.log`` 的 RotatingFileHandler（避免無限成長），
    同時保留原本的主控台輸出。"""
    from app import config as config_module

    try:
        data_dir = config_module.ensure_data_dir(base_dir)
    except RuntimeError:
        # 資料夾都建不起來了，logging 檔案當然也寫不了；讓呼叫端的
        # ensure_data_dir 錯誤訊息去處理，這裡只是不要讓 setup_logging 本身
        # 又拋一次例外把啟動流程弄複雜。
        return

    log_path = config_module.get_log_path(base_dir)
    root = logging.getLogger()
    root.setLevel(logging.INFO)

    file_handler = logging.handlers.RotatingFileHandler(
        log_path, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )
    root.addHandler(file_handler)


def acquire_single_instance_lock(base_dir=None) -> bool:
    """M12：擋第二個實例同時對同一個 data/ 資料夾啟動（例如使用者手滑
    雙擊了兩次 exe），避免兩個行程同時寫同一個 SQLite 檔案。

    用 Windows 的 ``msvcrt.locking``（OS 層級的檔案鎖，行程結束/handle 關閉
    時由作業系統自動釋放，不會有「上次當機留下鎖檔」的問題）。非 Windows
    環境（例如之後有人在 Linux 上跑原始碼做開發測試）沒有 ``msvcrt``，
    直接視為「拿得到鎖」，不阻擋啟動。
    """
    global _instance_lock_handle
    from app import config as config_module

    try:
        import msvcrt
    except ImportError:
        return True

    lock_path = config_module.get_lock_path(base_dir)
    handle = None
    try:
        handle = open(lock_path, "a+b")
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        if handle is not None:
            try:
                handle.close()
            except Exception:  # noqa: BLE001
                pass
        return False
    _instance_lock_handle = handle
    return True


def _safe_print(text: str = "") -> None:
    """在任何主控台編碼下都不要讓列印本身把程式炸掉。"""
    try:
        print(text)
    except UnicodeEncodeError:
        encoding = sys.stdout.encoding or "utf-8"
        print(text.encode(encoding, errors="replace").decode(encoding, errors="replace"))


def print_banner() -> None:
    line = "=" * 60
    _safe_print(line)
    _safe_print(f"  {APP_NAME}  v{APP_VERSION}")
    _safe_print("  關閉此視窗即結束工具")
    _safe_print(line)
    _safe_print()


def check_ocr() -> bool:
    """檢查目前選用的 OCR 引擎是否可用；回傳是否可用。不可用時印出安裝指引但不中斷。

    增補（更換 OCR 主引擎）：預設引擎是 RapidOCR（不需要語言包），只有
    使用者在設定頁把 ``ocr_engine`` 切成 ``"windows"`` 時，才需要檢查繁體
    中文 Windows OCR 語言套件——因此這裡要先讀 settings 才知道該檢查哪一個。
    """
    try:
        from app import config as config_module
        from app.ocr import is_ocr_available
    except Exception as exc:  # noqa: BLE001 - import 失敗也視為 OCR 不可用
        _safe_print(f"[OCR] 載入 OCR 模組失敗，將以手動模式啟動（{exc}）")
        return False

    try:
        settings = config_module.load_settings()
        engine_name = settings.get("ocr_engine", config_module.DEFAULT_SETTINGS["ocr_engine"])
    except Exception:  # noqa: BLE001 - 讀不到 settings 就用預設引擎檢查
        engine_name = config_module.DEFAULT_SETTINGS["ocr_engine"]

    try:
        available, message = is_ocr_available(engine_name=engine_name)
    except Exception as exc:  # noqa: BLE001
        _safe_print(f"[OCR] 檢查 OCR 可用性時發生例外，將以手動模式啟動（{exc}）")
        return False

    if available:
        _safe_print(f"[OCR] {message}")
        return True

    if engine_name == "windows":
        _safe_print("[OCR] 找不到可用的繁體中文 Windows OCR，將以「手動模式」啟動。")
        _safe_print("[OCR] 如需自動辨識偵察提示，請依下列步驟安裝繁中 OCR 語言套件：")
        _safe_print("       1. 開啟「設定」>「時間與語言」>「語言與地區」")
        _safe_print("       2. 新增（或編輯）「中文（繁體，台灣）」語言")
        _safe_print("       3. 勾選安裝該語言的「選用功能」中的 OCR 元件")
        _safe_print("       4. 安裝完成後重新啟動本工具")
        _safe_print("       （或到「設定」頁把 OCR 引擎切回「RapidOCR」，不需要語言包）")
    else:
        _safe_print("[OCR] RapidOCR 引擎初始化失敗，將以「手動模式」啟動。")
        _safe_print("[OCR] 可以到「設定」頁把 OCR 引擎切換為「Windows 內建 OCR」")
        _safe_print("       （需要繁體中文語言包）當作備援，或確認套件安裝是否正常。")
    _safe_print(f"[OCR] 詳細訊息：{message}")
    _safe_print("[OCR] 手動模式下，網頁 UI 的地圖／場次／統計功能完全可用，")
    _safe_print("       只是偵察紀錄需要自己手動新增，不會自動即時記錄。")
    _safe_print()
    return False


def check_zhconv() -> bool:
    """HIGH-2（Opus 5 review 第五輪）啟動時的簡繁正規化 smoke test。

    背景：``app/services.normalize_text`` 用 ``zhconv.convert()`` 把 OCR
    原文與展品清單統一轉繁體再比對——這是模糊比對能跨簡繁命中的前提
    （RapidOCR 用簡體模型，即使畫面顯示繁體仍會輸出大量簡體字）。
    ``zhconv`` 的簡繁對照表是套件內的 package data，惰性載入；如果打包
    設定沒有正確收進這份資料（見 CRITICAL-1 / build.spec 的說明），
    ``zhconv.convert()`` 會在第一次呼叫時丟例外，``normalize_text`` 的
    ``except`` 會吞掉它、靜默退回未轉換文字——後果是模糊比對系統性失敗，
    但完全沒有任何使用者可見的訊號，只會看到「OCR 明明讀對了卻都不比對」。

    這裡在啟動時就用一個已知的簡體字串跑一次真正的轉換，失敗就比照 OCR
    不可用的做法，印出明確、吵鬧的中文警告——「吵鬧地壞掉，而不是靜默
    退化」（HIGH-2 的核心原則）。不會中斷啟動：跟 OCR 不可用一樣，網頁 UI
    本身、手動輸入的展品/場次管理完全不受影響，只有 OCR 自動比對這個功能
    會退化。
    """
    try:
        import zhconv

        converted = zhconv.convert("测试", "zh-hant")
    except Exception as exc:  # noqa: BLE001 - 任何例外都視為簡繁正規化不可用
        _safe_print("[簡繁正規化] 初始化檢查失敗，OCR 模糊比對可能會系統性失敗！")
        _safe_print("[簡繁正規化] 這通常代表 zhconv 套件的簡繁對照表資料檔遺失或損壞")
        _safe_print("[簡繁正規化] （若你是從原始碼執行，請確認 pip 有正確安裝 zhconv；")
        _safe_print("[簡繁正規化] 　若這是打包後的 exe，請回報給開發者，這是打包設定的問題）。")
        _safe_print(f"[簡繁正規化] 詳細錯誤：{exc}")
        _safe_print()
        return False
    if converted != "測試":
        # 轉換沒有丟例外，但結果不是預期的繁體——理論上不會發生（zhconv 對
        # 這個測試字串的轉換是穩定的），但既然要做 smoke test，就順便把
        # 這種「跑起來但結果不對」的異常情況也攔下來，而不是只檢查有沒有
        # 丟例外。
        _safe_print(
            f"[簡繁正規化] 初始化檢查結果異常（'测试' 轉換成 {converted!r}，"
            "預期 '測試'），OCR 模糊比對可能不穩定，請回報給開發者。"
        )
        _safe_print()
        return False
    return True


def find_free_port(start: int = DEFAULT_PORT, tries: int = 200) -> int:
    for port in range(start, start + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            # Do not enable SO_REUSEADDR for this availability probe.  On
            # Windows it can let this temporary socket bind a port already
            # owned by another listener, while uvicorn's real socket then
            # fails with WinError 10048.  A plain bind matches the launch
            # decision we actually need: occupied means try the next port.
            try:
                s.bind((HOST, port))
            except OSError:
                continue
            return port
    raise RuntimeError(f"從 {start} 起找了 {tries} 個 port 都被占用，請關閉其他程式後再試")


def wait_for_server(port: int, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((HOST, port), timeout=0.3):
                return True
        except OSError:
            time.sleep(0.15)
    return False


def launch_after_ready(port: int, ocr_available: bool) -> None:
    """背景執行緒：等後端就緒後開瀏覽器、啟動 OCR watcher。

    HIGH-3（Opus 5 review 第五輪）：以前這裡只在 ``ocr_available``（啟動時
    算一次）為真時才呼叫 ``start_watcher``——RapidOCR 初始化失敗時，watcher
    執行緒從頭到尾沒被建立，使用者照設定頁的指引「切回 Windows 引擎、下一
    次輪詢即生效」操作完全無效（根本沒有輪詢在跑），而且設定頁沒有任何
    訊號告訴使用者這件事。

    修法（reviewer 建議的較完整做法）：無條件呼叫 ``start_watcher``——
    watcher.py 的迴圈本身就有 per-frame 的 ``ocr_failing`` 節流（同類錯誤
    只在狀態轉換時記一次，不會洗版 log 或讓迴圈掛掉），且每一圈都會重讀
    settings 的 ``ocr_engine``（見 watcher.py:183），所以：
    - 目前引擎不可用：watcher 照樣啟動，每圈呼叫 OCR 失敗、記一次 log、
      安靜跳過這一畫格繼續下一圈——之後使用者到設定頁切換引擎，下一次
      輪詢**真的**會生效，不需要重啟程式。
    - 目前引擎可用：行為與原本完全相同。
    ``/api/ocr/status``（見 app/api.py）讓設定頁能即時顯示目前選用引擎的
    可用性，取代原本只能盯主控台視窗的方式。
    """
    if not wait_for_server(port):
        _safe_print("[啟動] 等待後端伺服器就緒逾時，請手動開啟瀏覽器：")
        _safe_print(f"        http://{HOST}:{port}/")
        return

    url = f"http://{HOST}:{port}/"
    _safe_print(f"[啟動] 後端已就緒，開啟瀏覽器：{url}")
    try:
        webbrowser.open(url)
    except Exception as exc:  # noqa: BLE001 - 開瀏覽器失敗不該讓工具掛掉
        _safe_print(f"[啟動] 自動開啟瀏覽器失敗，請手動開啟上面的網址（{exc}）")

    try:
        from app.ocr import start_watcher

        start_watcher(port)
        if ocr_available:
            _safe_print("[OCR] 背景監看已啟動，遊戲內偵察提示會自動記錄。")
        else:
            _safe_print(
                "[OCR] 背景監看已啟動，但目前選用的引擎尚不可用——"
                "偵察提示暫時不會被記錄，直到你在「設定」頁切換到可用的引擎"
                "（切換後下一次輪詢即生效，不需要重啟本工具）。"
            )
    except Exception as exc:  # noqa: BLE001 - watcher 啟動失敗不該讓 UI 掛掉
        _safe_print(f"[OCR] 啟動背景監看失敗，將以手動模式繼續（{exc}）")
        _safe_print("[OCR] 手動模式：請自行在「場次頁」新增偵察紀錄。")


def main() -> int:
    print_banner()

    # M12：ensure_data_dir 失敗（例如 exe 被放在需要系統管理員權限的資料夾）
    # 時給友善的中文指引，而不是讓一段 OSError traceback 把使用者嚇跑。
    try:
        from app import config as config_module

        config_module.ensure_data_dir()
    except RuntimeError as exc:
        _safe_print(f"[錯誤] {exc}")
        return 1

    setup_logging()

    if not acquire_single_instance_lock():
        _safe_print("[錯誤] 偵測到本工具已經在執行中（同一個 data/ 資料夾只能開一份）。")
        _safe_print("        請先關閉原本開啟的主控台視窗，或改用它已經開啟的瀏覽器分頁。")
        return 1

    ocr_available = check_ocr()
    check_zhconv()

    try:
        port = find_free_port()
    except RuntimeError as exc:
        _safe_print(f"[錯誤] {exc}")
        return 1
    if port != DEFAULT_PORT:
        _safe_print(f"[啟動] 預設 port {DEFAULT_PORT} 被占用，改用 {port}")

    try:
        import uvicorn
    except Exception as exc:  # noqa: BLE001
        _safe_print(f"[錯誤] 載入 uvicorn 失敗：{exc}")
        return 1

    from app.api import app as fastapi_app

    launch_thread = threading.Thread(
        target=launch_after_ready, args=(port, ocr_available), daemon=True
    )
    launch_thread.start()

    _safe_print(f"[啟動] 伺服器啟動中（{HOST}:{port}）…")
    _safe_print()

    config = uvicorn.Config(fastapi_app, host=HOST, port=port, log_level="info")
    server = uvicorn.Server(config)
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            from app.ocr import stop_watcher

            stop_watcher()
        except Exception:  # noqa: BLE001 - 結束流程不該再拋例外
            pass
        _safe_print()
        _safe_print("工具已結束，感謝使用。")

    return 0


if __name__ == "__main__":
    sys.exit(main())
