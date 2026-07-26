"""L1/L2：settings.json 損毀時的復原行為、原子寫入。"""
from __future__ import annotations

import sys

from app import config


# ---------------------------------------------------------------------------
# 增補（更換 rec 模型為 PP-OCRv6）：get_bundle_dir()/get_models_dir() 是
# OCR 唯讀模型資產的路徑解析，刻意跟 get_base_dir()（使用者資料）分開，見
# app/config.py 的說明。這裡驗證兩個模式：
# - 開發模式（sys.frozen 不存在或 False）：跟 get_base_dir() 一樣指向專案
#   根目錄。
# - frozen 模式：指向 sys._MEIPASS（PyInstaller onefile 的解壓縮暫存目錄），
#   不是 exe 所在目錄——這是它跟 get_base_dir() 唯一的差異，也是本輪要
#   驗證的重點（放錯會讓模型檔在 exe 裡「看起來收進去了、但程式讀不到」）。
# ---------------------------------------------------------------------------

def test_get_bundle_dir_dev_mode_matches_project_root():
    assert config.get_bundle_dir() == config.get_base_dir()
    assert (config.get_bundle_dir() / "app" / "static").exists()


def test_get_models_dir_dev_mode_points_at_project_root_models_folder():
    models_dir = config.get_models_dir()
    assert models_dir == config.get_base_dir() / "models"


def test_get_bundle_dir_frozen_mode_uses_meipass_not_exe_dir(monkeypatch, tmp_path):
    fake_meipass = tmp_path / "meipass_extract"
    fake_exe_dir = tmp_path / "exe_dir"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(fake_meipass), raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe_dir / "KortzHeistTracker.exe"))

    assert config.get_bundle_dir() == fake_meipass
    assert config.get_models_dir() == fake_meipass / "models"
    # 跟 get_base_dir()（使用者資料，frozen 模式下是 exe 所在目錄）不同：
    # 這正是兩者刻意分開的理由，混用會讓唯讀資產路徑跑到 exe 旁邊去。
    assert config.get_base_dir() == fake_exe_dir
    assert config.get_bundle_dir() != config.get_base_dir()


def test_get_bundle_dir_frozen_mode_without_meipass_falls_back_to_exe_dir(monkeypatch, tmp_path):
    """理論上 PyInstaller onefile 一定會設定 _MEIPASS，這裡測的是防禦性
    fallback（沒有 _MEIPASS 屬性時退回 exe 目錄，不整個掛掉）。"""
    fake_exe_dir = tmp_path / "exe_dir"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe_dir / "KortzHeistTracker.exe"))

    assert config.get_bundle_dir() == fake_exe_dir


def test_corrupt_settings_json_is_backed_up_and_reset_to_defaults(tmp_path):
    settings_path = config.get_settings_path(tmp_path)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text("這不是合法的 JSON {{{", encoding="utf-8")

    loaded = config.load_settings(tmp_path)
    assert loaded["poll_interval"] == config.DEFAULT_SETTINGS["poll_interval"]

    backup_path = settings_path.with_suffix(settings_path.suffix + ".bak")
    assert backup_path.exists()
    assert "這不是合法的 JSON" in backup_path.read_text(encoding="utf-8")

    # 壞檔已經被改名走，新的 settings.json 應該是合法內容，之後重新讀取
    # 不會再觸發一次備份（不會覆蓋掉第一次的 .bak）。
    loaded_again = config.load_settings(tmp_path)
    assert loaded_again["poll_interval"] == config.DEFAULT_SETTINGS["poll_interval"]


def test_settings_json_that_is_valid_json_but_not_an_object_is_treated_as_corrupt(tmp_path):
    settings_path = config.get_settings_path(tmp_path)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text("[1, 2, 3]", encoding="utf-8")

    loaded = config.load_settings(tmp_path)
    assert loaded["sound_enabled"] == config.DEFAULT_SETTINGS["sound_enabled"]


def test_save_settings_writes_atomically_no_leftover_tmp_file(tmp_path):
    config.save_settings({"sound_enabled": False}, tmp_path)
    settings_path = config.get_settings_path(tmp_path)
    tmp_marker = settings_path.with_suffix(settings_path.suffix + ".tmp")
    assert settings_path.exists()
    assert not tmp_marker.exists()

    loaded = config.load_settings(tmp_path)
    assert loaded["sound_enabled"] is False
