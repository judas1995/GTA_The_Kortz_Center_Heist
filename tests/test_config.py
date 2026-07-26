"""L1/L2：settings.json 損毀時的復原行為、原子寫入。"""
from __future__ import annotations

from app import config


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
