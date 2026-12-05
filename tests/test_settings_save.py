import json

from PySide6.QtCore import QLocale, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QMessageBox

from mybeatsaberstats import player_app, settings_store, theme


def test_settings_save_failure_keeps_dialog_and_allows_retry(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    cache = tmp_path / "cache"
    cache.write_text("blocks mkdir", encoding="utf-8")
    settings_path = cache / "settings.json"
    monkeypatch.setattr(settings_store, "_SETTINGS_PATH", settings_path)
    monkeypatch.setattr(settings_store, "_LEGACY_BEATSABER_DIR_PATH", cache / "beatsaber_dir.json")
    monkeypatch.setattr(settings_store, "_LEGACY_EXPORT_DIR_PATH", cache / "export_dir.json")
    monkeypatch.setattr(theme, "_PREF_PATH", settings_path)
    monkeypatch.setattr(QLocale, "system", lambda: QLocale("en_US"))
    export = tmp_path / "playlists"
    dialog = player_app.SettingsDialog()
    previous_mode = theme.current_theme_mode()
    mode = "light" if previous_mode == "dark" else "dark"
    dialog._theme_mode_combo.setCurrentIndex(dialog._theme_mode_combo.findData(mode))
    dialog._playlist_export_dir_edit.setText(str(export))
    dialog._mtran_url_edit.setText("http://localhost:9210")
    dialog._mtran_token_edit.setText("test-token")
    dialog._cb_mapper_load_new_after_maps.setChecked(False)
    dialog.show()
    ok = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)
    errors = []

    def dismiss_warning():
        box = app.activeModalWidget()
        if isinstance(box, QMessageBox):
            errors.append(box.text())
            box.accept()

    try:
        QTimer.singleShot(0, dismiss_warning)
        ok.click()
        assert len(errors) == 1 and "Could not save settings" in errors[0]
        assert dialog.isVisible() and dialog.result() != QDialog.DialogCode.Accepted
        assert dialog._playlist_export_dir_edit.text() == str(export)
        assert dialog._mtran_token_edit.text() == "test-token"
        assert theme.current_theme_mode() == previous_mode
        assert cache.read_text(encoding="utf-8") == "blocks mkdir"

        cache.unlink()
        cache.mkdir()
        settings_path.write_text('{"unrelated": 7, "dark_mode": true}', encoding="utf-8")
        ok.click()
        assert not dialog.isVisible() and dialog.result() == QDialog.DialogCode.Accepted
        saved = json.loads(settings_path.read_text(encoding="utf-8"))
        assert saved["theme_mode"] == theme.current_theme_mode() == mode
        assert saved["playlist_export_dir"] == str(export)
        assert saved["mtran_url"] == "http://localhost:9210"
        assert saved["mtran_token"] == "test-token"
        assert saved["mapper_load_new_after_maps"] is False
        assert saved["unrelated"] == 7 and "dark_mode" not in saved
    finally:
        dialog.close()
        theme.set_theme_mode(previous_mode, app, persist=False)


def test_legacy_settings_read_and_save_still_work_with_unwritable_store(tmp_path, monkeypatch):
    blocked = tmp_path / "cache"
    blocked.touch()
    legacy = tmp_path / "export_dir.json"
    legacy.write_text('{"export_dir": "old-export"}', encoding="utf-8")
    monkeypatch.setattr(settings_store, "_SETTINGS_PATH", blocked / "settings.json")
    monkeypatch.setattr(settings_store, "_LEGACY_EXPORT_DIR_PATH", legacy)

    assert settings_store.load_playlist_export_dir() == "old-export"
    settings_store.save_playlist_export_dir("new-export")
    assert settings_store.load_playlist_export_dir() == "old-export"
