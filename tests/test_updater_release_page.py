import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton, QTextEdit

from mybeatsaberstats import tooltips, updater


def _check_initial_enter(dialog):
    assert dialog._developer_options.isHidden()
    QTest.keyClick(dialog.focusWidget(), Qt.Key.Key_Return)
    assert dialog._developer_options.isVisible()
    QTest.keyClick(dialog.focusWidget(), Qt.Key.Key_Return)
    assert dialog._developer_options.isHidden()


@pytest.mark.parametrize(
    "current, release_notes, page_url",
    [
        ("0.9.1", "リリース本文", "https://github.com/example/stats/releases/tag/v1.0.0"),
        ("1.0.0", "リリース本文", "https://github.com/example/stats/releases/tag/v1.0.0"),
        ("1.0.0", "Release notes", None),
        ("0.9.1", "", "https://github.com/example/stats/releases/tag/v1.0.0"),
    ],
)
@pytest.mark.parametrize("language", ["en", "ja"])
def test_update_dialog_uses_release_page_url(monkeypatch, current, release_notes, page_url, language):
    monkeypatch.setattr(tooltips, "_language", language)
    japanese = language == "ja"
    release = {"tag_name": "v1.0.0", "body": release_notes}
    if page_url:
        release["html_url"] = page_url
    monkeypatch.setattr(updater, "_fetch_latest_release", lambda: release)
    monkeypatch.setattr(updater, "get_current_version", lambda **kwargs: current)
    monkeypatch.setattr(updater, "_list_source_files_at_tag", lambda tag: [])
    opened = []
    monkeypatch.setattr(updater.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))

    app = QApplication.instance() or QApplication([])
    info = updater.check_for_updates()
    dialog = updater.UpdateDialog(info)
    buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
    labels = [label.text() for label in dialog.findChildren(QLabel)]
    assert ("Tag指定..." if japanese else "Select tag...") in buttons
    assert ("スキップ" if japanese else "Skip") in buttons
    if release_notes:
        assert ("リリースノート:" if japanese else "Release notes:") in labels
    notes = dialog.findChild(QTextEdit)
    assert (notes.toPlainText() if notes else "") == release_notes
    if current == "1.0.0":
        action = "リソースを再取得" if japanese else "Re-download resources"
        assert dialog.windowTitle() == f"{action} (v1.0.0)"
        assert action in buttons
        heading = "現在のバージョンは最新です" if japanese else "You have the latest version"
        assert any(f"<b>{heading} (v1.0.0)</b>" in label for label in labels)
    else:
        title = "アップデート" if japanese else "Update"
        assert dialog.windowTitle() == f"{title} v0.9.1 → v1.0.0"
        assert ("今すぐアップデート" if japanese else "Update now") in buttons
        heading = "新しいバージョンが利用可能です" if japanese else "A new version is available"
        assert any(f"<b>{heading}</b>" in label for label in labels)

    link_button = buttons.get("リリースページを開く" if japanese else "Open release page")
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dialog.show()
    _check_initial_enter(dialog)
    assert opened == []
    if page_url:
        assert link_button is not None
        link_button.setFocus()
        assert dialog.focusWidget() is link_button
        QTest.keyClick(link_button, Qt.Key.Key_Return)
        QTest.mouseClick(link_button, Qt.MouseButton.LeftButton)
        assert opened == [page_url, page_url]
    else:
        assert link_button is None
        assert opened == []
    dialog.close()
    app.processEvents()


@pytest.mark.parametrize("language", ["en", "ja"])
def test_tag_lookup_dialog_keeps_developer_mode_as_initial_enter(monkeypatch, language):
    monkeypatch.setattr(tooltips, "_language", language)
    release_page = "https://github.com/example/stats/releases/tag/v0.9.0"
    info = updater.UpdateInfo(True, "0.9.1", "0.9.0", "v0.9.0", "", [], None, release_page)
    opened = []
    monkeypatch.setattr(updater.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    app = QApplication.instance() or QApplication([])
    verified = []

    def check_dialog(dialog):
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        dialog.show()
        assert dialog._info.latest_tag == "v0.9.0"
        _check_initial_enter(dialog)
        assert opened == []
        link = next(button for button in dialog.findChildren(QPushButton) if button.text() in (
            "Open release page", "リリースページを開く",
        ))
        link.setFocus()
        QTest.keyClick(link, Qt.Key.Key_Enter)
        assert opened == [release_page]
        verified.append(dialog._info.latest_tag)
        dialog.close()

    original = updater.UpdateDialog(info._replace(latest_tag="v1.0.0"))
    monkeypatch.setattr(updater.UpdateDialog, "exec", check_dialog)
    original._on_tag_lookup_finished(info)
    assert verified == ["v0.9.0"]
    app.processEvents()


@pytest.mark.parametrize("language", ["en", "ja"])
def test_tag_picker_enter_still_selects_after_loading_fails(monkeypatch, language):
    monkeypatch.setattr(tooltips, "_language", language)
    fetches = []
    messages = []

    def fail_to_list_tags(*, limit):
        fetches.append(limit)
        raise RuntimeError("offline")

    def record_message(_dialog, icon, english, japanese):
        messages.append((icon, tooltips.ui_text(english, japanese)))

    monkeypatch.setattr(updater, "list_release_tags", fail_to_list_tags)
    monkeypatch.setattr(updater.ReleaseTagPickerDialog, "_show_tag_message", record_message)
    app = QApplication.instance() or QApplication([])
    dialog = updater.ReleaseTagPickerDialog("v1.0.0")
    request = dialog._thread
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dialog.show()
    try:
        assert request.wait(3000)
        app.processEvents()
        assert len(messages) == 1
        assert messages[0][0] == updater.QMessageBox.Icon.Warning

        dialog._filter_edit.setFocus()
        QTest.keyClick(dialog._filter_edit, Qt.Key.Key_Return)
        validation = "tag を選択するか入力してください。" if language == "ja" else "Select or enter a tag."
        assert messages[1:] == [(updater.QMessageBox.Icon.Information, validation)]
        assert dialog.isVisible()
        assert fetches == [30]

        QTest.mouseClick(dialog._refresh_btn, Qt.MouseButton.LeftButton)
        assert dialog._thread.wait(3000)
        app.processEvents()
        assert len(messages) == 3
        assert messages[2][0] == updater.QMessageBox.Icon.Warning
        assert fetches == [30, 30]

        dialog._filter_edit.setFocus()
        QTest.keyClicks(dialog._filter_edit, "v0.9.0")
        QTest.keyClick(dialog._filter_edit, Qt.Key.Key_Enter)
        assert dialog.result() == QDialog.DialogCode.Accepted
        assert dialog.selected_tag() == "v0.9.0"
        assert fetches == [30, 30]
        assert len(messages) == 3
    finally:
        dialog.close()
        app.processEvents()


def test_update_button_keeps_emphasis_when_language_changes(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(tooltips, "_language", "en")
    button = QPushButton()
    original_weight = button.font().weight()
    checker = updater.StartupUpdateChecker(button)
    update = updater.UpdateInfo(True, "0.9.1", "1.0.0", "v1.0.0", "", [], None)

    checker._on_checked(update)
    assert button.font().bold()
    assert "Update available" in button.toolTip()
    tooltips.apply_tooltip_language("ja")
    assert button.font().bold()
    assert "更新があります" in button.toolTip()

    checker._on_checked(update._replace(has_update=False, current_version="1.0.0"))
    assert button.font().weight() == original_weight
    assert button.toolTip() == "最新版です"
    button.close()
    app.processEvents()


@pytest.mark.parametrize("has_notes", [True, False])
def test_update_dialog_enter_does_not_open_release_page_while_busy(monkeypatch, has_notes):
    """ダウンロード中・Tag 確認中にボタンを無効にしても、Enter でリリースページが開かない。"""
    monkeypatch.setattr(tooltips, "_language", "en")
    release_page = "https://github.com/example/stats/releases/tag/v1.0.0"
    notes = "Release notes" if has_notes else ""
    info = updater.UpdateInfo(True, "0.9.1", "1.0.0", "v1.0.0", notes, [], None, release_page)
    opened = []
    monkeypatch.setattr(updater.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    app = QApplication.instance() or QApplication([])
    dialog = updater.UpdateDialog(info)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dialog.show()
    try:
        # 「今すぐアップデート」「Tag指定...」を押したときと同じく、操作ボタンを無効にする
        dialog._set_action_buttons_enabled(False)
        focused = dialog.focusWidget() or dialog
        assert not (isinstance(focused, QPushButton) and focused.text() == "Open release page")
        QTest.keyClick(focused, Qt.Key.Key_Return)
        assert opened == []

        # エラーで戻ったあとも、Enter は開いた直後と同じく開発者モードの開閉になる
        dialog._set_action_buttons_enabled(True)
        _check_initial_enter(dialog)
        assert opened == []
    finally:
        dialog.close()
        app.processEvents()


def _picker_with_releases(monkeypatch, tags):
    releases = [updater.ReleaseTagInfo(tag, tag, "", "") for tag in tags]
    fetches = []

    def list_tags(*, limit):
        fetches.append(limit)
        return releases

    monkeypatch.setattr(updater, "list_release_tags", list_tags)
    app = QApplication.instance() or QApplication([])
    dialog = updater.ReleaseTagPickerDialog("")
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dialog.show()
    assert dialog._thread.wait(3000)
    app.processEvents()
    return app, dialog, fetches


def test_tag_picker_enter_after_refresh_click_selects_instead_of_cancel(monkeypatch):
    """「再読込」をクリックしたあとの Enter が「キャンセル」にならない。"""
    monkeypatch.setattr(tooltips, "_language", "en")
    app, dialog, fetches = _picker_with_releases(monkeypatch, ["v1.0.0", "v0.9.1"])
    try:
        dialog._refresh_btn.setFocus()
        QTest.mouseClick(dialog._refresh_btn, Qt.MouseButton.LeftButton)
        assert dialog.focusWidget() is dialog._filter_edit
        assert dialog._thread.wait(3000)
        app.processEvents()
        assert fetches == [30, 30]
        QTest.keyClick(dialog.focusWidget(), Qt.Key.Key_Return)
        assert dialog.result() == QDialog.DialogCode.Accepted
        assert dialog.selected_tag() == "v1.0.0"
    finally:
        dialog.close()
        app.processEvents()


@pytest.mark.parametrize("typed", ["v0.9.1", "0.9.1", "V0.9.1"])
def test_tag_picker_prefers_exact_tag_over_partial_match(monkeypatch, typed):
    """v0.9.1 と入力したら、先に並ぶ v0.9.10 ではなく v0.9.1 を選ぶ。"""
    monkeypatch.setattr(tooltips, "_language", "en")
    app, dialog, _fetches = _picker_with_releases(monkeypatch, ["v0.9.10", "v0.9.1", "v0.9.0"])
    try:
        dialog._filter_edit.setFocus()
        QTest.keyClicks(dialog._filter_edit, typed)
        QTest.keyClick(dialog._filter_edit, Qt.Key.Key_Return)
        assert dialog.result() == QDialog.DialogCode.Accepted
        assert dialog.selected_tag() == "v0.9.1"
    finally:
        dialog.close()
        app.processEvents()
