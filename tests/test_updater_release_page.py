from PySide6.QtCore import QUrl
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
    assert button.toolTip() == "最新バージョンです"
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


def test_release_notes_render_markdown(monkeypatch):
    """GitHub の本文の行末 \\ は改行として表示し、\\ 自体やリンクの記法は見せない。"""
    body = "Fixed.\\\r\n[Release v1.0.0](https://example.com/v1.0.0)\r\n\r\n【Update】\\\r\n・v0.5.1+\\\r\nok"
    monkeypatch.setattr(updater, "_fetch_latest_release", lambda: {"tag_name": "v1.0.0", "body": body})
    monkeypatch.setattr(updater, "get_current_version", lambda **kwargs: "0.9.1")
    monkeypatch.setattr(updater, "_list_source_files_at_tag", lambda tag: [])
    app = QApplication.instance() or QApplication([])
    dialog = updater.UpdateDialog(updater.check_for_updates())
    notes = dialog.findChild(QTextEdit)
    assert notes.toPlainText() == "Fixed.\nRelease v1.0.0\n【Update】\n・v0.5.1+\nok"
    assert 'href="https://example.com/v1.0.0"' in notes.toHtml()
    opened = []
    monkeypatch.setattr(updater.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    notes.anchorClicked.emit(QUrl("https://example.com/v1.0.0"))
    notes.anchorClicked.emit(QUrl("docs/x.md"))
    notes.anchorClicked.emit(QUrl("file:///C:/x.txt"))
    # The box never navigates away; relative links resolve against the release page (none here).
    assert opened == ["https://example.com/v1.0.0"] and "Release v1.0.0" in notes.toPlainText()
    dialog.close()
    tip = updater.release_notes_html(body)
    assert "\\" not in tip.split("<body", 1)[1] and "Release v1.0.0" in tip


def test_release_notes_line_breaks_like_github():
    """GitHub のリリースノートは普通の改行も改行で表示する。画像はブラウザで開くリンクにする。"""
    from PySide6.QtWidgets import QTextBrowser

    app = QApplication.instance() or QApplication([])

    def render(text):
        b = QTextBrowser()
        b.setMarkdown(updater._normalize_markdown(text))
        return b.toPlainText()

    assert render("【方法】\r\n　・v0.5.1以上\r\n　　可能です。\r\n\r\n次") == \
        "【方法】\n　・v0.5.1以上\n　　可能です。\n次"
    # Explicit breaks (\ and two spaces) are not doubled.
    assert render("a\\\nb  \nc") == "a\nb\nc"
    # Code blocks keep their text.
    assert render("```\nx\ny\n```") == "x\ny"
    md = updater._normalize_markdown(
        'top\n<img width="40%" alt="image" src="https://example.com/a.png" />\n| A | B |\n|---|---|\n| 1 | 2 |\n'
        '![shot](https://example.com/b.png)')
    assert "[🖼 " in md and "(https://example.com/a.png)" in md and "[🖼 shot](https://example.com/b.png)" in md
    text = render(md)
    assert "￼" not in text and "1" in text and "<img" not in text


def test_release_notes_markdown_edge_cases():
    n = updater._normalize_markdown
    # Linked image opens the outer link.
    assert n("[![badge](https://x/b.png)](https://x/page)") == "\n[🖼 badge](https://x/page)\n"
    # An image inside a list item keeps its indent and stays in the item.
    assert n("- a\n  ![s](u)\n- b") == "- a  \n  [🖼 s](u)  \n- b"
    # Code (fences and inline) is left alone.
    assert n("```\n![a](u)\n```") == "```\n![a](u)\n```"
    assert n("see `![s](u)` here") == "see `![s](u)` here"
    # A ```` fence is closed only by ```` or longer; ``` inside it is content.
    assert n("````md\n```\n````\nx\ny") == "````md\n```\n````\nx  \ny"
    # ```python inside an open fence does not close it.
    assert n("```\n```python\n```\nx\ny") == "```\n```python\n```\nx  \ny"
    # Inline code at line start is not a fence.
    assert n("```x``` a\nb") == "```x``` a  \nb"
    # A full-width space is text in Markdown, not a blank line.
    assert n("a\n\u3000\nb") == "a  \n\u3000  \nb"
    # Fences indented in a list or inside a quote, and indented code blocks, are code.
    assert n("- item\n\n    ```\n    ![a](u)\n    ```") == "- item\n\n    ```\n    ![a](u)\n    ```"
    assert n("> ```\n> ![a](u)\n> ```") == "> ```\n> ![a](u)\n> ```"
    assert n("text\n\n    ![a](u)\n    x\n\ny") == "text\n\n    ![a](u)\n    x\n\ny"
    # Image titles in all three forms, reference images, and <img> without quotes or with alt.
    for title in ('"T"', "'T'", "(T)"):
        assert n(f"a ![s](https://x/a.png {title}) b") == "a [🖼 s](https://x/a.png) b"
    assert n("a ![s][r] b\n\n[r]: https://x/a.png") == "a [🖼 s](https://x/a.png) b\n\n[r]: https://x/a.png"
    label = updater.ui_text("Image", "画像")
    assert n("a <img src=https://x/a.png> b") == f"a [🖼 {label}](https://x/a.png) b"
    assert n('a <img alt="shot" src="https://x/a.png"> b') == "a [🖼 shot](https://x/a.png) b"
    # An escaped backslash at the end is text, so the line still breaks.
    assert n("C:\\\\\nnext") == "C:\\\\  \nnext"
    assert n("a\\\nb") == "a\\\nb"
    # Inline code spanning lines keeps images inside it; images after it are still replaced.
    assert n("`a\n![a](u)`") == "`a  \n![a](u)`"
    assert n("`a\n![a](u)` ![b](v)") == "`a  \n![a](u)` [🖼 b](v)"
    # A lone backtick does not open code, so the image after it is replaced.
    assert n("a ` b\n![a](u) c") == "a ` b  \n[🖼 a](u) c"
    # A blank line ends the paragraph, so a backtick cannot reach into the next one.
    assert n("a `\n\n![a](u) `") == "a `\n\n[🖼 a](u) `"
    # A sentence like "[Note]: text" is not a reference definition, so it keeps its line break.
    assert n("[BREAKING]: config format changed\nPlease migrate") == "[BREAKING]: config format changed  \nPlease migrate"
    assert n("a\n\n[r]: https://x/a.png\nb") == "a\n\n[r]: https://x/a.png\nb"
    # Indented code right after a heading or a closed fence is code.
    assert n("## Usage\n    pip install x\n    ![a](b.png)") == "## Usage\n    pip install x\n    ![a](b.png)"
    assert n("```\nx\n```\n    y1\n    y2") == "```\nx\n```\n    y1\n    y2"
    # A definition right after a heading is still a definition.
    assert n("## H\n[logo]: https://x/a.png\n\n![L][logo] b").endswith("[🖼 L](https://x/a.png) b")
    # Shortcut reference image.
    assert n("a ![logo] b\n\n[logo]: https://x/l.png") == "a [🖼 logo](https://x/l.png) b\n\n[logo]: https://x/l.png"
    assert n("a ![nothing] b") == "a ![nothing] b"
    # "2024." in the middle of a paragraph does not start a list.
    assert n("Released in\n2024. Next line\n\n    code") == "Released in  \n2024. Next line\n\n    code"
    # A fence inside a quote closes when the quote ends.
    assert n("> ```\n> code\n\nNormal\nline") == "> ```\n> code\n\nNormal  \nline"
    # An indented line after an image-only line continues the paragraph.
    assert n("![i](u)\n    continued") == f"\n[🖼 i](u)  \n    continued"
    # data-src is not src.
    assert n('a <img src="real.png" data-src="lazy.png"> b') == "a [🖼 " + updater.ui_text("Image", "画像") + "](real.png) b"
    # Many unclosed brackets do not take long.
    import time
    t = time.perf_counter(); n("[ " + "![" * 20000); assert time.perf_counter() - t < 2
    # An image-only line inside a list stays in the item.
    assert n("- a\n![x](u)\n- b") == "- a  \n[🖼 x](u)  \n- b"
