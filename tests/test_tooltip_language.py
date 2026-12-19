import json
from contextlib import ExitStack
from dataclasses import replace

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QLocale, QTimer
from PySide6.QtWidgets import QDialogButtonBox, QMessageBox, QPushButton

from mybeatsaberstats import player_app, settings_store, theme
from mybeatsaberstats.tooltips import apply_tooltip_language, localize_button_box, set_text, set_tooltip
from test_player_pp import snapshot
from test_top_compare_pp import app, isolate_ui


@pytest.mark.parametrize("value", [None, "", "fr", "JA", 1, [], {}])
@pytest.mark.parametrize(("locale_name", "expected"), [("ja_JP", "ja"), ("en_US", "en"), ("fr_FR", "en")])
def test_missing_or_invalid_language_uses_system_locale(tmp_path, monkeypatch, value, locale_name, expected):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(settings_store, "_SETTINGS_PATH", path)
    monkeypatch.setattr(QLocale, "system", lambda: QLocale(locale_name))
    path.write_text(json.dumps({} if value is None else {"tooltip_language": value}), encoding="utf-8")
    assert settings_store.load_tooltip_language() == expected


def test_tooltip_language_settings_cancel_failure_and_save(app, tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(settings_store, "_SETTINGS_PATH", path)
    monkeypatch.setattr(theme, "_PREF_PATH", path)
    monkeypatch.setattr(QLocale, "system", lambda: QLocale("en_US"))
    monkeypatch.setattr(player_app, "_load_beatsaber_dir", lambda: "")
    monkeypatch.setattr(player_app, "_load_playlist_export_dir", lambda: "")
    previous_theme = theme.current_theme_mode()
    button = QPushButton("Fixed text")
    set_tooltip(button, "Open settings", "設定を開く")

    def choose(dialog, language):
        combo = dialog._tooltip_language_combo
        combo.setCurrentIndex(combo.findData(language))

    def click(dialog, button_type):
        dialog.findChild(QDialogButtonBox).button(button_type).click()

    try:
        cancel = player_app.SettingsDialog()
        language_combo = cancel._tooltip_language_combo
        assert language_combo.parentWidget().layout().labelForField(language_combo).text() == "Language:"
        assert cancel._tooltip_language_combo.currentText() == "English"
        choose(cancel, "ja")
        click(cancel, QDialogButtonBox.StandardButton.Cancel)
        assert button.toolTip() == "Open settings" and not path.exists()

        dialog = player_app.SettingsDialog()
        dialog.show()
        choose(dialog, "ja")
        warnings = []

        def close_warning():
            warning = app.activeModalWidget()
            if isinstance(warning, QMessageBox):
                warnings.append(warning.text())
                warning.accept()

        with monkeypatch.context() as scoped:
            def fail(*args, **kwargs):
                raise PermissionError("blocked")

            scoped.setattr(settings_store, "atomic_write_text", fail)
            QTimer.singleShot(0, close_warning)
            click(dialog, QDialogButtonBox.StandardButton.Ok)

        assert warnings and "設定を保存できませんでした" in warnings[0]
        assert dialog.isVisible() and dialog._tooltip_language_combo.currentText() == "日本語"
        assert button.toolTip() == "Open settings" and not path.exists()

        click(dialog, QDialogButtonBox.StandardButton.Ok)
        assert settings_store.load_tooltip_language() == "ja"
        assert button.toolTip() == "設定を開く" and button.text() == "Fixed text"
        reopened = player_app.SettingsDialog()
        assert reopened._tooltip_language_combo.currentText() == "日本語"
        choose(reopened, "en")
        click(reopened, QDialogButtonBox.StandardButton.Ok)
        assert settings_store.load_tooltip_language() == "en"
        assert button.toolTip() == "Open settings"
    finally:
        apply_tooltip_language("en")
        theme.set_theme_mode(previous_theme, app, persist=False)
        button.close()


def test_language_updates_accsaber_status_on_save(app, tmp_path, monkeypatch):
    path = tmp_path / "cache" / "settings.json"
    path.parent.mkdir()
    monkeypatch.setattr(settings_store, "_SETTINGS_PATH", path)
    monkeypatch.setattr(theme, "_PREF_PATH", path)
    monkeypatch.setattr(QLocale, "system", lambda: QLocale("ja_JP"))
    monkeypatch.setattr(player_app, "_load_beatsaber_dir", lambda: "")
    monkeypatch.setattr(player_app, "_load_playlist_export_dir", lambda: "")
    previous_theme = theme.current_theme_mode()
    fetched = snapshot(accsaber_fetch_status="ok")
    failed = replace(fetched, taken_at="2026-01-01T00:00:00Z", accsaber_fetch_status="failed")
    fetched.save(tmp_path / "snapshots" / "fetched.json")
    failed.save(tmp_path / "snapshots" / "failed.json")

    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        window = player_app.PlayerWindow()
        try:
            window.snapshot_combo.setCurrentIndex(window.snapshot_combo.findData(fetched.taken_at))
            profile_link = f'href="https://accsaberreloaded.com/players/{fetched.beatleader_id or fetched.steam_id}"'
            assert profile_link in window._acc_rl_title.text()
            assert window._acc_rl_title.text().endswith(" ／ 取得済み")

            dialog = player_app.SettingsDialog(window)
            combo = dialog._tooltip_language_combo
            assert combo.currentData() == "ja"
            combo.setCurrentIndex(combo.findData("en"))
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()
            assert settings_store.load_tooltip_language() == "en"
            assert window.snapshot_combo.currentData() == fetched.taken_at
            assert profile_link in window._acc_rl_title.text()
            assert window._acc_rl_title.text().endswith(" ／ Fetched")
            window.snapshot_combo.setCurrentIndex(window.snapshot_combo.findData(failed.taken_at))
            assert window._acc_rl_title.text().endswith(" ／ Fetch failed")
        finally:
            app.processEvents()
            window.close()
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            apply_tooltip_language("en")
            theme.set_theme_mode(previous_theme, app, persist=False)


def test_settings_dialog_texts_follow_language(app, tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(settings_store, "_SETTINGS_PATH", path)
    monkeypatch.setattr(QLocale, "system", lambda: QLocale("en_US"))
    monkeypatch.setattr(player_app, "_load_beatsaber_dir", lambda: "")
    monkeypatch.setattr(player_app, "_load_playlist_export_dir", lambda: "")
    dialog = player_app.SettingsDialog()
    try:
        buttons = dialog.findChild(QDialogButtonBox)
        cancel = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        assert dialog.windowTitle() == "Settings" and cancel.text() == "Cancel"
        assert dialog._theme_mode_combo.itemText(0) == "Light"
        assert dialog._mtran_target_combo.toolTip().startswith("Default translates")

        target = dialog._mtran_target_combo
        target.setCurrentIndex(0)
        combo = dialog._tooltip_language_combo
        combo.setCurrentIndex(combo.findData("ja"))
        assert target.currentIndex() == 0 and target.currentData() == ""
        assert dialog.windowTitle() == "設定" and cancel.text() == "キャンセル"
        assert dialog._theme_group.title() == "テーマ"
        assert dialog._theme_mode_combo.itemText(0) == "ライト"
        assert dialog._theme_mode_combo.currentData() in ("light", "dark", "crystal", "crystal_dark")
        assert dialog._playlist_export_group.title() == "プレイリストの出力"
        assert dialog._translation_group.title() == "翻訳（TinyHonyakuRouter）"
        assert dialog._mtran_source_combo.itemText(0) == "自動"
        assert dialog._mtran_target_combo.itemText(0).startswith("既定（システム: ")
        assert dialog._mtran_token_edit.placeholderText() == "任意"
        assert dialog._mtran_target_combo.toolTip().startswith("既定では")
        # 保存前なので設定ファイルは作らない
        assert not path.exists()

        combo.setCurrentIndex(combo.findData("en"))
        assert dialog.windowTitle() == "Settings" and dialog._translation_group.title() == "Translation (TinyHonyakuRouter)"
    finally:
        dialog.close()


def test_settings_dialog_opens_in_saved_language(app, tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"tooltip_language": "ja"}), encoding="utf-8")
    monkeypatch.setattr(settings_store, "_SETTINGS_PATH", path)
    monkeypatch.setattr(player_app, "_load_beatsaber_dir", lambda: "")
    monkeypatch.setattr(player_app, "_load_playlist_export_dir", lambda: "")
    dialog = player_app.SettingsDialog()
    try:
        assert dialog.windowTitle() == "設定"
        assert dialog._btn_beatsaber_dir.text() == "変更..."
    finally:
        dialog.close()


def test_validate_beatsaber_dir_messages_follow_language(app, tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: shown.append((a[1], a[2])))
    missing = tmp_path / "missing"
    assert not player_app._validate_beatsaber_dir(None, str(missing), "ja")
    assert not player_app._validate_beatsaber_dir(None, str(tmp_path), "ja")
    assert not player_app._validate_beatsaber_dir(None, str(tmp_path))
    assert shown[0][0] == "Beat Saber フォルダ" and shown[0][1].startswith("フォルダがありません")
    assert "が見つかりません" in shown[1][1]
    assert shown[2][0] == "Beat Saber Folder" and "was not found" in shown[2][1]


def test_button_labels_follow_saved_language(app, tmp_path, monkeypatch):
    path = tmp_path / "cache" / "settings.json"
    path.parent.mkdir()
    monkeypatch.setattr(settings_store, "_SETTINGS_PATH", path)
    monkeypatch.setattr(theme, "_PREF_PATH", path)
    monkeypatch.setattr(QLocale, "system", lambda: QLocale("en_US"))
    monkeypatch.setattr(player_app, "_load_beatsaber_dir", lambda: "")
    monkeypatch.setattr(player_app, "_load_playlist_export_dir", lambda: "")
    previous_theme = theme.current_theme_mode()
    snapshot().save(tmp_path / "snapshots" / "one.json")

    def save_language(window, language):
        dialog = player_app.SettingsDialog(window)
        combo = dialog._tooltip_language_combo
        combo.setCurrentIndex(combo.findData(language))
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()

    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        window = player_app.PlayerWindow()
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        localize_button_box(box)
        try:
            assert window.compare_button.text() == "🔍 Compare"
            assert window.btn_default_layout.text() == "Default\nLayout"
            save_language(window, "ja")
            assert window.compare_button.text() == "🔍 比較"
            assert window.settings_button.text() == "⚙ 設定"
            assert window.btn_default_layout.text() == "デフォルト\nレイアウト"
            # ほかの画面と表記を揃えて、ボタンの名前も日本語にする（幅は文字に合わせて広げる）
            assert window.maps_button.text() == "🗺 マップ"
            assert window.snapshot_button.text() == "📷 スナップショット"
            assert window._steam_playtime_label.text().startswith("Steam プレイ時間")
            assert box.button(QDialogButtonBox.StandardButton.Save).text() == "保存"
            assert box.button(QDialogButtonBox.StandardButton.Cancel).text() == "キャンセル"
            # 開き直した画面も保存した言語で作られる
            later = QPushButton()
            set_text(later, "Latest", "最新")
            assert later.text() == "最新"
            save_language(window, "en")
            assert window.compare_button.text() == "🔍 Compare" and later.text() == "Latest"
            assert box.button(QDialogButtonBox.StandardButton.Save).text() == "Save"
        finally:
            app.processEvents()
            box.close()
            window.close()
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            apply_tooltip_language("en")
            theme.set_theme_mode(previous_theme, app, persist=False)


def test_labels_and_group_titles_follow_language(app):
    from PySide6.QtWidgets import QCheckBox, QGroupBox, QLabel
    from mybeatsaberstats.tooltips import make_label

    group = QGroupBox()
    check = QCheckBox()
    label = make_label("Folder:", "フォルダ:")
    cover = QLabel()
    try:
        set_text(group, "Export", "出力")
        set_text(check, "Downloaded", "ダウンロード済み")
        apply_tooltip_language("ja")
        assert (group.title(), check.text(), label.text()) == ("出力", "ダウンロード済み", "フォルダ:")
        # 画像を表示中のラベル（文字は空）は、言語を切り替えても画像が消えない
        from PySide6.QtGui import QPixmap
        pixmap = QPixmap(4, 4)
        cover.setPixmap(pixmap)
        set_text(cover, "", "")
        apply_tooltip_language("en")
        assert (group.title(), check.text(), label.text()) == ("Export", "Downloaded", "Folder:")
        assert cover.pixmap() is not None and not cover.pixmap().isNull()
    finally:
        apply_tooltip_language("en")


def test_take_snapshot_dialog_labels_follow_language(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QGroupBox
    monkeypatch.setattr(player_app, "_load_playlist_export_dir", lambda: "")
    monkeypatch.setattr(player_app.TakeSnapshotDialog, "_load_state", lambda self: {})
    monkeypatch.setattr(player_app.TakeSnapshotDialog, "_restore_state", lambda self: None)
    apply_tooltip_language("ja")
    try:
        dialog = player_app.TakeSnapshotDialog()
        titles = [box.title() for box in dialog.findChildren(QGroupBox)]
        assert titles == ["取得するデータ", "スコアの取得範囲", "プレイリストの出力"]
        assert dialog._cb_ss_fetch_all.text() == "すべて取得（全履歴）"
        assert dialog._id_edit.placeholderText().startswith("SteamID または")
        apply_tooltip_language("en")
        assert dialog._cb_ss_fetch_all.text() == "Fetch ALL (full history)"
        assert dialog._id_edit.placeholderText().startswith("SteamID or")
        dialog.deleteLater()
    finally:
        apply_tooltip_language("en")


def test_language_listener_runs_and_drops_deleted_owner(app):
    from PySide6.QtWidgets import QWidget
    from mybeatsaberstats import tooltips

    class Owner(QWidget):
        calls = 0

        def changed(self):
            Owner.calls += 1

    owner = Owner()
    tooltips.add_language_listener(owner.changed)
    try:
        apply_tooltip_language("ja")
        assert Owner.calls == 1
        owner.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        del owner
        apply_tooltip_language("en")  # 消えた持ち主のメソッドは呼ばれず、例外も出ない
        assert Owner.calls == 1
    finally:
        apply_tooltip_language("en")


def test_events_text_survives_language_change(app, monkeypatch):
    # 取得したイベントの表示が、言語を切り替えても「読み込み中...」に戻らない
    monkeypatch.setattr(player_app.EventsPanel, "_fetch", lambda self: None)
    panel = player_app.EventsPanel(show_title=False)
    try:
        panel._on_fetched({"title": "AccEvent", "startsAt": "2026-12-01", "endsAt": "2026-12-08"}, {"name": "BLEvent"})
        apply_tooltip_language("ja")
        acc_text, bl_text = panel._rows[0][2], panel._rows[1][2]
        assert "AccEvent" in acc_text.text() and "BLEvent" in bl_text.text()
        apply_tooltip_language("en")
        assert "AccEvent" in acc_text.text() and "BLEvent" in bl_text.text()
    finally:
        apply_tooltip_language("en")
        panel.deleteLater()
