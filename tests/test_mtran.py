"""MTranServer の翻訳の確認（模擬サーバーと一時フォルダの設定だけを使う）。"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PySide6.QtCore import QLocale, QProcess, QUrl, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from mybeatsaberstats import mtran, player_app, playlist_view as pv, settings_store
from mybeatsaberstats.tooltips import apply_tooltip_language


@pytest.fixture(autouse=True)
def settings(tmp_path, monkeypatch):
    path = tmp_path / "cache" / "settings.json"
    monkeypatch.setattr(settings_store, "_SETTINGS_PATH", path)
    for name in ("_LEGACY_EXPORT_DIR_PATH", "_LEGACY_BEATSABER_DIR_PATH", "_LEGACY_TAKE_SNAPSHOT_DIALOG_PATH"):
        monkeypatch.setattr(settings_store, name, tmp_path / name)
    monkeypatch.setattr(mtran, "display_locale", lambda: "ja-JP")
    # 画面の言語は未保存だと Windows の言語に従うので、テストでは English に固定する
    monkeypatch.setattr(QLocale, "system", lambda: QLocale("en_US"))
    return path


@pytest.mark.parametrize("locale, target", [
    ("ja-JP", "ja"), ("ja", "ja"), ("en-US", "en"), ("zh-CN", "zh-Hans"), ("zh-SG", "zh-Hans"),
    ("zh-TW", "zh-Hant"), ("zh-HK", "zh-Hant"), ("zh-MO", "zh-Hant"), ("zh-Hant-TW", "zh-Hant"),
    ("zh-Hans-HK", "zh-Hans"), ("zh", "zh-Hans"), ("pt-BR", "pt"), ("pt-PT", "pt"), ("es-419", "es"),
    ("no", "nb"), ("nb-NO", "nb"), ("nn-NO", "en"), ("fil-PH", "tl"), ("sr-Latn-RS", "sr"), ("he-IL", "he"),
    ("iw", "he"), ("de_DE", "de"), ("cy-GB", "en"), ("xx", "en"), ("", "en"),
])
def test_os_language(locale, target, monkeypatch):
    assert mtran.target_for_locale(locale) == target
    monkeypatch.setattr(mtran, "display_locale", lambda: locale)
    assert mtran.load_mtran_settings().target == target


def test_display_locale_reads_windows_ui_language():
    # 実機の値。テスト用の差し替えを通さずに読む
    import importlib.util
    spec = importlib.util.spec_from_file_location("mybeatsaberstats._mtran_real", mtran.__file__)
    import sys
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        assert module.display_locale().split("-")[0].isalpha()
    finally:
        del sys.modules[spec.name]


def test_user_target_wins_over_os(monkeypatch):
    mtran.save_mtran_connection("fr", "", "")
    assert mtran.load_mtran_settings().target == "fr"
    monkeypatch.setattr(mtran, "display_locale", lambda: "de-DE")
    assert mtran.load_mtran_settings().target == "fr"
    mtran.save_mtran_connection("", "", "")
    assert mtran.load_mtran_settings().target == "de"
    settings_store.save_settings({"mtran_target": "xx"})
    assert mtran.load_mtran_settings().target == "de"


@pytest.mark.parametrize("url, expected", [
    ("", mtran.DEFAULT_URL), ("  http://localhost:9000/ ", "http://localhost:9000"),
    ("127.0.0.1:8989", "http://127.0.0.1:8989"), ("https://host/base/", "https://host/base"),
    ("ftp://host", ""), ("http://", ""), ("http://host:99999", ""), ("http://user:pass@host", ""),
    ("http://host?token=a", ""), ("http://a b", ""), ("file:///c:/x", ""),
])
def test_normalize_url(url, expected):
    assert mtran.normalize_url(url) == expected


def test_settings_default_and_token_is_not_in_repr(settings):
    assert mtran.load_mtran_settings() == mtran.MTranSettings()
    assert mtran.load_mtran_settings().backend == "TinyHonyakuRouter"
    assert not mtran.MTranSettings().enabled
    mtran.save_mtran_enabled(True)
    mtran.save_mtran_connection("de", "localhost:1", "dummy-token")
    loaded = mtran.load_mtran_settings()
    assert (loaded.enabled, loaded.target, loaded.url, loaded.token) == (True, "de", "http://localhost:1", "dummy-token")
    assert "dummy-token" not in repr(loaded)


@pytest.fixture
def server():
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            srv = self.server
            srv.requests.append((self.path, body, self.headers.get("Authorization")))
            if body["text"] in srv.hold:
                srv.release.wait(10)
            status, data = srv.reply or (200, {"result": f"[{body['to']}] {body['text']}"})
            if srv.token and self.headers.get("Authorization") != f"Bearer {srv.token}":
                status, data = 401, {"error": "Unauthorized", "requestId": "x"}
            raw = data if isinstance(data, bytes) else json.dumps(data).encode()
            try:
                self.send_response(status)
                if status == 307:
                    self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except OSError:
                pass

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    srv.requests, srv.reply, srv.token, srv.hold, srv.release = [], None, "", set(), threading.Event()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    settings_store.save_settings({"translation_backend": "MTranServer", "mtran_url": f"http://127.0.0.1:{srv.server_port}"})
    yield srv
    srv.release.set()
    srv.shutdown()
    srv.server_close()


def entry(i: int, description: str) -> pv.MapEntry:
    e = pv.MapEntry(
        song_name=f"Song {i}", song_author="Artist", mapper="Mapper", song_hash=f"{i:040X}",
        difficulty="ExpertPlus", mode="Standard", stars=5.0, max_pp=0, player_pp=0, cleared=False, nf_clear=False,
        player_acc=0, player_rank=0, leaderboard_id="", source="beatsaver",
    )
    e.beatsaver_description = description
    return e


@pytest.fixture
def make(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(pv, "load_beatsaber_dir", lambda: "", raising=False)
    monkeypatch.setattr(pv, "has_saved_playlist_window_state", lambda: False)
    monkeypatch.setattr(pv, "load_playlist_window_payload", lambda: {})
    monkeypatch.setattr(pv, "save_playlist_window_payload", lambda payload: None)
    monkeypatch.setattr(pv, "load_playlist_batch_configs", lambda: [], raising=False)
    monkeypatch.setattr(pv, "load_beatsaver_meta_cache", lambda: {})
    monkeypatch.setattr(pv, "_fetch_bl_leaderboards_by_hash", lambda *a, **k: {})
    monkeypatch.setattr(pv.PlaylistWindow, "_queue_beatsaver_cache_entries", lambda self, *a, **k: None)
    monkeypatch.setattr(pv.PlaylistWindow, "_load_bl_preview_link_indices", lambda self: ({}, {}))
    monkeypatch.setattr(pv.PlaylistWindow, "_load_ss_preview_score_index", lambda self: {})
    monkeypatch.setattr(pv, "_MTRAN_DELAY_MS", 30)
    made = []

    def build(*descriptions):
        w = pv.PlaylistWindow()
        w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        w.show()
        QTest.qWait(50)
        w._source_tabs.setCurrentIndex(0)
        entries = [entry(i, d) for i, d in enumerate(descriptions, 1)]
        w._all_entries, w._filtered = list(entries), list(entries)
        w._sync_active_table_state()
        w._refresh_table(w._filtered)
        QTest.qWait(100)
        made.append(w)
        return w

    yield build
    for w in made:
        w.close()
        w.deleteLater()
    app.processEvents()


def until(condition, seconds=5):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        QTest.qWait(10)
    assert condition()


def text(w):
    return w._preview_meta_text.toPlainText()


def status(w):
    assert w._mtran_status_label.isHidden() == (not w._mtran_status_label.text())
    return w._mtran_status_label.text()


def test_default_off_sends_nothing_and_toggle_is_saved(server, make):
    w = make("Hello")
    w._table.selectRow(0)
    QTest.qWait(150)
    assert not w._mtran_toggle.isChecked() and text(w) == "Hello" and status(w) == ""
    w._translate_preview_text_with_mtran("Hello")
    QTest.qWait(50)
    assert server.requests == []
    QTest.mouseClick(w._mtran_toggle, Qt.MouseButton.LeftButton)
    until(lambda: text(w) == "[ja] Hello")
    assert server.requests == [("/translate", {"from": "auto", "to": "ja", "text": "Hello", "html": False}, None)]
    assert status(w) == "" and w._preview_description_text == "Hello"
    again = make("Hello")
    assert again._mtran_toggle.isChecked()
    QTest.mouseClick(w._mtran_toggle, Qt.MouseButton.LeftButton)
    assert text(w) == "Hello" and not make("Hello")._mtran_toggle.isChecked()
    # 訳文は覚えているので、もう一度 ON にしても要求しない
    w._mtran_toggle.click()
    assert text(w) == "[ja] Hello" and len(server.requests) == 1


def test_google_button_still_opens_original_text(server, make, monkeypatch):
    urls = []
    monkeypatch.setattr(pv.QDesktopServices, "openUrl", lambda url: urls.append(QUrl(url).toString()))
    settings_store.save_settings({"mtran_enabled": True})
    w = make("Hello")
    w._table.selectRow(0)
    until(lambda: text(w) == "[ja] Hello")
    w._preview_translate_button.click()
    assert urls == ["https://translate.google.com/?sl=auto&tl=ja&text=Hello&op=translate"]


def test_target_and_token_are_sent_and_settings_are_applied(server, make):
    server.token = "dummy-token"
    settings_store.save_settings({"mtran_enabled": True, "mtran_target": "zh-Hant"})
    w = make("Hello")
    w._table.selectRow(0)
    until(lambda: "API token" in status(w) and "HTTP 401" in status(w))
    assert text(w) == "Hello" and "dummy" not in status(w)
    mtran.save_mtran_connection("zh-Hant", w._mtran_settings.url, "dummy-token")
    w.reload_mtran_settings()
    until(lambda: text(w) == "[zh-Hant] Hello")
    assert server.requests[-1][2] == "Bearer dummy-token" and status(w) == ""
    mtran.save_mtran_connection("", w._mtran_settings.url, "dummy-token")
    w.reload_mtran_settings()
    until(lambda: text(w) == "[ja] Hello")
    assert server.requests[-1][1]["from"] == "auto"
    # 翻訳元を選ぶと、その言語で依頼し直す
    settings_store.save_settings({"mtran_source": "de"})
    w.reload_mtran_settings()
    until(lambda: server.requests[-1][1]["from"] == "de")


@pytest.mark.parametrize("reply, message", [
    ((500, {"message": "No model found for en -> zz"}), "does not support this language"),
    ((500, {"message": "Failed to detect source language"}), "could not detect"),
    ((500, {"message": "other"}), "HTTP 500"), ((307, {}), "HTTP 307"), ((403, {}), "API token"),
    ((200, {"result": 42}), "invalid"), ((200, {"result": " "}), "invalid"), ((200, b"x"), "invalid"),
    ((200, []), "invalid"),
])
def test_error_keeps_original_and_can_retry(server, make, reply, message):
    server.reply = reply
    settings_store.save_settings({"mtran_enabled": True})
    w = make("Hello")
    w._table.selectRow(0)
    until(lambda: message in status(w))
    assert text(w) == "Hello" and w._mtran_status_buttons.isVisible()
    # 同じ譜面の表示の更新では要求し直さない
    count = len(server.requests)
    w._update_preview_from_selection()
    QTest.qWait(100)
    assert len(server.requests) == count == 1 and message in status(w)
    server.reply = None
    QTest.keyClick(w._btn_mtran_retry, Qt.Key.Key_Space)
    until(lambda: text(w) == "[ja] Hello")
    assert not w._mtran_status_buttons.isVisible()
    opened = []
    w.settings_requested.connect(lambda: opened.append(True))
    w._btn_mtran_settings.click()
    assert opened == [True]


def test_tooltip_language_save_does_not_retry_translation(server, make, monkeypatch):
    server.token = "required"
    settings_store.save_settings({"mtran_enabled": True})
    w = make("Hello")
    w._table.selectRow(0)
    until(lambda: "HTTP 401" in status(w))
    requests_before = list(server.requests)

    class Owner:
        _playlist_window = w
        _sync_shared_settings_to_open_windows = player_app.PlayerWindow._sync_shared_settings_to_open_windows

        def _apply_accsaber_title_language(self, language):
            pass

    monkeypatch.setattr(player_app, "_set_theme_mode", lambda *args, **kwargs: None)
    dialog = player_app.SettingsDialog()
    dialog._parent_window = Owner()
    combo = dialog._tooltip_language_combo
    combo.setCurrentIndex(combo.findData("ja"))
    try:
        dialog.accept()
        assert settings_store.load_tooltip_language() == "ja"
        assert not w._mtran_preview_timer.isActive()
        assert "HTTP 401" in status(w) and text(w) == "Hello"
        assert server.requests == requests_before
    finally:
        apply_tooltip_language("en")


def test_connection_failure_then_retry_after_settings_change(server, make):
    good = mtran.load_mtran_settings().url
    settings_store.save_settings({"translation_backend": "MTranServer", "mtran_enabled": True, "mtran_url": "http://127.0.0.1:1"})
    w = make("Hello")
    w._table.selectRow(0)
    until(lambda: "Could not connect" in status(w), 10)
    assert text(w) == "Hello"
    mtran.save_mtran_connection("", good, "")
    w.reload_mtran_settings()
    until(lambda: text(w) == "[ja] Hello")


def test_timeout(server, make, monkeypatch):
    monkeypatch.setattr(pv, "_MTRAN_TIMEOUT_MS", 200)
    server.hold.add("Hello")
    settings_store.save_settings({"mtran_enabled": True})
    w = make("Hello")
    w._table.selectRow(0)
    until(lambda: "timed out" in status(w))
    assert text(w) == "Hello"


def test_stale_result_is_dropped(server, make):
    server.hold.add("First")
    settings_store.save_settings({"mtran_enabled": True})
    w = make("First", "Second", "")
    w._table.selectRow(0)
    until(lambda: len(server.requests) == 1)
    assert "Translating" in status(w) and text(w) == "First"
    w._table.selectRow(1)
    until(lambda: text(w) == "[ja] Second")
    server.release.set()
    QTest.qWait(150)
    assert text(w) == "[ja] Second" and status(w) == ""
    w._table.selectRow(2)
    QTest.qWait(100)
    assert text(w) == "" and status(w) == ""


def test_off_while_translating_drops_result(server, make):
    server.hold.add("Hello")
    settings_store.save_settings({"mtran_enabled": True})
    w = make("Hello")
    w._table.selectRow(0)
    until(lambda: len(server.requests) == 1)
    w._mtran_toggle.click()
    assert status(w) == ""
    server.release.set()
    QTest.qWait(150)
    assert text(w) == "Hello" and status(w) == ""


def test_fast_row_moves_send_one_request(server, make, monkeypatch):
    settings_store.save_settings({"mtran_enabled": True})
    w = make("A", "B", "C", "D")
    w._mtran_preview_timer.setInterval(200)
    for row in range(4):
        w._table.selectRow(row)
    until(lambda: text(w) == "[ja] D")
    assert [r[1]["text"] for r in server.requests] == ["D"]


def test_translation_resumes_after_reopening_window(server, make):
    server.hold.add("Hello")
    settings_store.save_settings({"mtran_enabled": True})
    w = make("Hello")
    w._table.selectRow(0)
    until(lambda: len(server.requests) == 1)
    w.close()
    server.release.set()
    w.show()
    until(lambda: text(w) == "[ja] Hello")
    assert status(w) == ""


def test_selected_text_uses_settings(server, make):
    settings_store.save_settings({"mtran_enabled": True, "mtran_target": "de"})
    w = make()
    w._translate_preview_text_with_mtran("Hello")
    until(lambda: w._mtran_dialog is not None)
    assert server.requests[0][1] == {"from": "auto", "to": "de", "text": "Hello", "html": False}


def test_settings_change_drops_selected_text_request(server, make):
    server.hold.add("Hello")
    settings_store.save_settings({"mtran_enabled": True})
    w = make()
    w._translate_preview_text_with_mtran("Hello")
    until(lambda: len(server.requests) == 1)
    w.reload_mtran_settings()
    assert w._mtran_reply is not None  # 翻訳の設定が同じなら続ける
    mtran.save_mtran_connection("de", w._mtran_settings.url, "")
    w.reload_mtran_settings()
    assert w._mtran_reply is None
    server.release.set()
    QTest.qWait(100)
    assert w._mtran_dialog is None
    w._translate_preview_text_with_mtran("Again")
    until(lambda: w._mtran_dialog is not None)
    assert server.requests[-1][1]["to"] == "de"


@pytest.mark.parametrize("token", [chr(0xD800), {"a": 1}, 1, None, "a" + chr(10) + "b", chr(0)])
def test_broken_token_is_ignored(token):
    settings_store.save_settings({"mtran_token": token})
    assert mtran.load_mtran_settings().token == ""


def test_settings_dialog(settings, monkeypatch):
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(player_app, "_find_beatsaber_dir_candidates", lambda: [])
    monkeypatch.setattr(player_app, "_set_theme_mode", lambda *a, **kw: None)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a[2]))
    dlg = player_app.SettingsDialog()
    assert dlg._translation_backend.currentText() == "TinyHonyakuRouter"
    dlg._translation_backend.setCurrentText("MTranServer")
    assert dlg._mtran_source_combo.currentData() == "auto"
    assert dlg._mtran_source_combo.count() == 1 + len(mtran.LANGUAGES)
    assert dlg._mtran_target_combo.currentText() == "Default (System: Japanese)"
    dlg._mtran_target_combo.setCurrentIndex(dlg._mtran_target_combo.findData("ko"))
    dlg._mtran_token_edit.setText("dummy-token")
    dlg._mtran_url_edit.setText("ftp://x")
    dlg.accept()
    assert warnings and not settings.exists()
    dlg._mtran_url_edit.setText("localhost:9000")
    dlg.accept()
    again = player_app.SettingsDialog()
    assert again._mtran_target_combo.currentData() == "ko"
    assert again._mtran_url_edit.text() == "http://localhost:9000" and again._mtran_token_edit.text() == "dummy-token"
    assert again._mtran_token_edit.displayText() != "dummy-token"
    again._mtran_target_combo.setCurrentIndex(0)
    again.reject()
    assert mtran.load_mtran_settings().target == "ko"

    dialog = player_app.SettingsDialog()
    assert dialog._translation_backend.currentText() == "MTranServer"
    dialog._translation_backend.setCurrentText("Ollama")
    dialog._ollama_url.setText("http://ollama.com")
    dialog.accept()
    assert mtran.load_mtran_settings().backend == "MTranServer"
    dialog._ollama_url.setText("http://localhost:11434")
    dialog._ollama_source.setCurrentIndex(dialog._ollama_source.findData("fr"))
    dialog.accept()
    reopened = player_app.SettingsDialog()
    assert reopened._translation_backend.currentText() == "Ollama"
    assert reopened._ollama_url.text() == "http://127.0.0.1:11434"
    assert reopened._ollama_source.currentData() == "fr"
    assert reopened._mtran_url_edit.text() == "http://localhost:9000"
    assert reopened._mtran_token_edit.text() == "dummy-token"

    settings_store.save_settings({"translation_backend": mtran.LEGACY_MANAGED_BACKEND})
    legacy = player_app.SettingsDialog()
    choices = [legacy._translation_backend.itemText(i) for i in range(legacy._translation_backend.count())]
    assert choices == [mtran.TINYHONYAKUROUTER_BACKEND, "MTranServer", "Ollama"]
    assert legacy._translation_backend.currentText() == mtran.TINYHONYAKUROUTER_BACKEND
    assert legacy._mtran_url_edit.isHidden()
    assert settings_store.load_settings()["translation_backend"] == mtran.TINYHONYAKUROUTER_BACKEND
    assert mtran.load_mtran_settings().url == "http://localhost:9000"
    assert mtran.load_mtran_settings().token == "dummy-token"
    assert mtran.load_mtran_settings().ollama_source == "fr"
    legacy._translation_backend.setCurrentText("MTranServer")
    assert not legacy._mtran_url_edit.isHidden()
    assert legacy._mtran_token_edit.text() == "dummy-token"


def test_settings_dialog_source_language(settings, monkeypatch):
    """翻訳元はエンジンが受け付ける言語だけを並べ、OK で保存する。キャンセルでは保存しない。"""
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(player_app, "_find_beatsaber_dir_candidates", lambda: [])
    monkeypatch.setattr(player_app, "_set_theme_mode", lambda *a, **kw: None)
    dlg = player_app.SettingsDialog()
    combo = dlg._mtran_source_combo
    assert dlg._translation_backend.currentText() == mtran.TINYHONYAKUROUTER_BACKEND
    assert [combo.itemData(i) for i in range(combo.count())] == ["auto", "en", "ja", "zh-Hans", "zh-Hant"]
    combo.setCurrentIndex(combo.findData("ja"))
    dlg.reject()
    assert mtran.load_mtran_settings().source == "auto"

    dlg = player_app.SettingsDialog()
    combo = dlg._mtran_source_combo
    combo.setCurrentIndex(combo.findData("en"))
    dlg.accept()
    assert mtran.load_mtran_settings().source == "en"

    # MTranServer で fr を選んでから TinyHonyakuRouter に戻すと「自動」を表示し、fr は残す
    dlg = player_app.SettingsDialog()
    combo = dlg._mtran_source_combo
    assert combo.currentData() == "en"
    dlg._translation_backend.setCurrentText("MTranServer")
    assert combo.currentData() == "en" and combo.count() == 1 + len(mtran.LANGUAGES)
    combo.setCurrentIndex(combo.findData("fr"))
    dlg._translation_backend.setCurrentText(mtran.TINYHONYAKUROUTER_BACKEND)
    assert combo.currentData() == "auto"
    dlg.accept()
    loaded = mtran.load_mtran_settings()
    assert loaded.source == "fr" and loaded.tinyhonyakurouter_source == "auto"
    dlg = player_app.SettingsDialog()
    dlg._translation_backend.setCurrentText("MTranServer")
    assert dlg._mtran_source_combo.currentData() == "fr"
    # 表示の言語を切り替えても選んだ翻訳元は残り、先頭の「自動」だけ訳す
    language = dlg._tooltip_language_combo
    language.setCurrentIndex(language.findData("en" if dlg._language == "ja" else "ja"))
    assert dlg._mtran_source_combo.currentData() == "fr"
    assert dlg._mtran_source_combo.itemText(0) == ("Auto" if dlg._language == "en" else "自動")
    # Ollama では自分の翻訳元の欄を使い、この欄は隠す
    dlg._translation_backend.setCurrentText("Ollama")
    assert dlg._mtran_source_combo.isHidden() and not dlg._ollama_source.isHidden()
    dlg._translation_backend.setCurrentText("MTranServer")
    assert not dlg._mtran_source_combo.isHidden() and dlg._ollama_source.isHidden()
    # 接続確認の応答では作り直さない（開いている一覧を閉じない）
    count = dlg._mtran_source_combo.count()
    dlg._mtran_source_combo.insertItem(1, "marker", "marker")
    dlg._set_tinyhonyakurouter_ready(True)
    assert dlg._mtran_source_combo.count() == count + 1
    dlg.reject()


@pytest.mark.parametrize("stored, target, mtran_source, thr_source", [
    (None, "ja", "auto", "auto"), ("ja", "ja", "ja", "ja"), ("zh-Hant", "ja", "zh-Hant", "zh"),
    ("zh-Hans", "en", "zh-Hans", "auto"),  # TinyHonyakuRouter は中国語を英語に訳せない
    ("fr", "ja", "fr", "auto"), ("xx", "ja", "auto", "auto"),
])
def test_source_setting(settings, stored, target, mtran_source, thr_source):
    settings_store.save_settings({"mtran_target": target})
    if stored is not None:
        settings_store.save_settings({"mtran_source": stored})
    loaded = mtran.load_mtran_settings()
    assert loaded.source == mtran_source and loaded.tinyhonyakurouter_source == thr_source
    assert json.loads(loaded.payload("Hi"))["from"] == mtran_source


def test_settings_ok_keeps_table_unless_theme_or_folder_changes(settings, monkeypatch):
    class Parent:
        calls = []

        def _sync_shared_settings_to_open_windows(self):
            self.calls.append("shared")

        def _sync_ui_after_theme_change(self):
            self.calls.append("ui")

        def _apply_accsaber_title_language(self, language):
            pass

    QApplication.instance() or QApplication([])
    monkeypatch.setattr(player_app, "_find_beatsaber_dir_candidates", lambda: [])
    monkeypatch.setattr(player_app, "_set_theme_mode", lambda *a, **kw: None)
    monkeypatch.setattr(player_app, "_current_theme_mode", lambda: "dark")
    for mode, expected in (("dark", ["shared"]), ("light", ["shared", "ui"])):
        dlg = player_app.SettingsDialog()
        dlg._parent_window = Parent()
        Parent.calls.clear()
        dlg._theme_mode_combo.setCurrentIndex(dlg._theme_mode_combo.findData(mode))
        dlg.accept()
        assert Parent.calls == expected


# --- MTranServer が無いときのトグルの ToolTip（導入の案内） ---

INSTALL_EN = "Install MTranServer to enable automatic translation"
INSTALL_JA = "MTranServer を導入すると自動翻訳が有効になります"
NORMAL_EN = mtran.TOGGLE_TOOLTIP[0]
NORMAL_JA = mtran.TOGGLE_TOOLTIP[1]


@pytest.mark.parametrize("status, timed_out, expected", [
    (None, False, False), (200, False, True), (401, False, True), (501, False, True), (None, True, None),
])
def test_availability_from_reply(status, timed_out, expected):
    assert mtran.availability(status, timed_out=timed_out) is expected


def test_toggle_tooltip_texts():
    assert mtran.toggle_tooltip(False) == (INSTALL_EN, INSTALL_JA)
    assert mtran.toggle_tooltip(True) == mtran.toggle_tooltip(None) == (NORMAL_EN, NORMAL_JA)
    assert "譜面" not in INSTALL_JA + NORMAL_JA


@pytest.fixture
def ja_after():
    yield
    apply_tooltip_language("en")


def test_not_installed_shows_install_hint_in_both_languages(server, make, ja_after):
    good = mtran.load_mtran_settings().url
    settings_store.save_settings({"translation_backend": "MTranServer", "mtran_url": "http://127.0.0.1:1"})  # 何も待ち受けていないポート
    w = make("Hello")
    until(lambda: w._mtran_available is False, 15)
    assert w._mtran_toggle.toolTip() == INSTALL_EN
    # トグルを無効にはしない（今の動きのまま）
    assert w._mtran_toggle.isEnabled() and not w._mtran_toggle.isChecked()
    apply_tooltip_language("ja")
    assert w._mtran_toggle.toolTip() == INSTALL_JA
    # 接続先を直すと、確かめ直して元の説明に戻る
    mtran.save_mtran_connection("", good, "")
    w.reload_mtran_settings()
    until(lambda: w._mtran_available is True)
    assert w._mtran_toggle.toolTip() == NORMAL_JA
    apply_tooltip_language("en")
    assert w._mtran_toggle.toolTip() == NORMAL_EN


def test_installed_keeps_normal_tooltip(server, make, ja_after):
    w = make("Hello")
    until(lambda: w._mtran_available is True)
    assert w._mtran_toggle.toolTip() == NORMAL_EN
    apply_tooltip_language("ja")
    assert w._mtran_toggle.toolTip() == NORMAL_JA
    # 接続確認は翻訳の要求を送らない
    assert server.requests == []


def test_translation_connection_failure_switches_to_hint(server, make):
    settings_store.save_settings({"translation_backend": "MTranServer", "mtran_enabled": True, "mtran_url": "http://127.0.0.1:1"})
    w = make("Hello")
    w._set_mtran_available(True)  # 確認の結果より先に、翻訳の失敗で切り替わることを見る
    w._mtran_probe_reply = None
    w._table.selectRow(0)
    until(lambda: "Could not connect" in status(w), 10)
    assert w._mtran_toggle.toolTip() == INSTALL_EN


def test_probe_timeout_keeps_current_tooltip(make, monkeypatch):
    monkeypatch.setattr(mtran, "PROBE_TIMEOUT_MS", 200)
    import socket
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)  # 接続は受けるが応答しない
    try:
        settings_store.save_settings({"translation_backend": "MTranServer", "mtran_url": f"http://127.0.0.1:{sock.getsockname()[1]}"})
        w = make("Hello")
        QTest.qWait(600)
        assert w._mtran_probe_reply is None and w._mtran_available is None
        assert w._mtran_toggle.toolTip() == NORMAL_EN
    finally:
        sock.close()


def _free_port():
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _start_server(port):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"[]")

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.mark.parametrize("how", ["toggle_on", "reopen"])
def test_started_after_hint_is_rechecked(make, how):
    # 案内を見て MTranServer を起動したら、アプリを再起動しなくても元の説明に戻る
    port = _free_port()
    settings_store.save_settings({"translation_backend": "MTranServer", "mtran_url": f"http://127.0.0.1:{port}"})
    w = make()
    until(lambda: w._mtran_available is False, 15)
    srv = _start_server(port)
    try:
        if how == "toggle_on":
            w._mtran_toggle.click()
        else:
            w.hide()
            w.show()
        until(lambda: w._mtran_available is True)
        assert w._mtran_toggle.toolTip() == NORMAL_EN
    finally:
        srv.shutdown()
        srv.server_close()


def test_translation_result_discards_pending_probe(server, make):
    # 接続確認の応答を待っている間に翻訳が成功したら、その後で届く古い確認の結果は使わない
    settings_store.save_settings({"mtran_enabled": True})
    w = make("Hello")
    until(lambda: w._mtran_available is True)
    w._set_mtran_available(False)
    w._probe_mtran()
    pending = w._mtran_probe_reply
    assert pending is not None
    w._table.selectRow(0)
    until(lambda: text(w) == "[ja] Hello")
    assert w._mtran_available is True and w._mtran_probe_reply is None
    assert w._mtran_toggle.toolTip() == NORMAL_EN
@pytest.fixture
def ollama_server():
    class Handler(BaseHTTPRequestHandler):
        def respond(self, data):
            raw = data if isinstance(data, bytes) else json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            self.server.calls.append((self.path, None))
            models = [{"name": "translategemma:4b"}] if self.server.installed else []
            if self.server.cloud:
                models = [{"name": "translategemma:4b", "remote_host": "https://ollama.com"}]
            self.respond({"models": models})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.server.calls.append((self.path, body))
            if self.path == "/api/pull":
                if self.server.fail:
                    self.respond(b'{"error":"mock pull error"}\n')
                else:
                    self.server.installed = True
                    self.respond(b'{"status":"pulling","total":4,"completed":2}\n{"status":"success"}\n')
            else:
                self.respond({"message": {"content": "Translated"}})

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.calls, server.installed, server.fail = [], False, False
        server.cloud = False
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.shutdown()


@pytest.mark.parametrize("mode", ["installed", "cancel", "download", "failure", "offline", "shared", "cloud"])
def test_ollama_preview(make, ollama_server, mode, monkeypatch):
    from PySide6.QtCore import QTimer

    server = ollama_server
    port = server.server_port
    reservation = None
    if mode == "offline":
        import socket
        reservation = socket.socket()
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    server.installed = mode == "installed"
    server.fail = mode == "failure"
    server.cloud = mode == "cloud"
    settings_store.save_settings({
        "translation_backend": "Ollama",
        "mtran_enabled": True,
        "ollama_url": f"http://127.0.0.1:{port}",
    })
    window = make("Hello")
    decisions = []
    original_exec = QMessageBox.exec

    def answer(box):
        assert text(window) == "Hello"
        assert "3.3 GB" in box.text() and "ollama.com/library/translategemma:4b" in box.text()
        decisions.append([path for path, _ in server.calls])
        if mode == "shared":
            server.installed = True
        role = QMessageBox.ButtonRole.RejectRole if mode == "cancel" else QMessageBox.ButtonRole.AcceptRole
        button = next(b for b in box.buttons() if box.buttonRole(b) == role)
        QTimer.singleShot(0, button.click)
        return original_exec(box)

    monkeypatch.setattr(QMessageBox, "exec", answer)
    try:
        window._table.selectRow(0)
        if mode in {"installed", "download", "shared"}:
            until(lambda: text(window) == "Translated")
            path, chat = server.calls[-1]
            assert path == "/api/chat"
            assert chat["model"] == "translategemma:4b" and chat["stream"] is False
            content = chat["messages"][0]["content"]
            assert "English (en) to Japanese (ja)" in content and content.endswith("\n\n\nHello")
        else:
            until(window._mtran_status_buttons.isVisible)
            assert text(window) == "Hello"
        paths = [path for path, _ in server.calls]
        assert paths == {
            "installed": ["/api/tags", "/api/chat"],
            "cancel": ["/api/tags"],
            "download": ["/api/tags", "/api/tags", "/api/pull", "/api/tags", "/api/chat"],
            "shared": ["/api/tags", "/api/tags", "/api/chat"],
            "failure": ["/api/tags", "/api/tags", "/api/pull"],
            "offline": [],
            "cloud": ["/api/tags"],
        }[mode]
        if mode in {"cancel", "download", "failure", "shared"}:
            assert decisions == [["/api/tags"]]
        if mode == "offline":
            assert "ollama serve" in status(window)
        if mode == "failure":
            assert "mock pull error" in status(window)
            server.fail = False
            window._btn_mtran_retry.click()
            until(lambda: text(window) == "Translated")
            assert [path for path, _ in server.calls].count("/api/pull") == 2
    finally:
        if reservation is not None:
            reservation.close()


@pytest.mark.parametrize("url", [
    "https://ollama.com", "http://localhost.example.com:11434",
    "http://127.0.0.1@ollama.com", "http://127.0.0.1/api",
])
def test_ollama_rejects_non_loopback_or_non_base_url(url):
    from mybeatsaberstats import ollama

    assert not ollama.normalize_url(url)


@pytest.mark.parametrize("fail_before_settings_change", [True, False])
def test_ollama_settings_change_retries_and_ignores_obsolete_job(make, monkeypatch, fail_before_settings_change):
    jobs = []

    class Job:
        def __init__(self, network, url, content, consent, progress, complete):
            self.url, self.content = url, content
            self.progress, self.complete = progress, complete
            self.pulling = False
            self.cancelled = False

        def start(self):
            jobs.append(self)

        def cancel(self):
            self.cancelled = True

    monkeypatch.setattr(pv.ollama, "Translation", Job)
    original_url, new_url = "http://127.0.0.1:11434", "http://127.0.0.1:11435"
    settings_store.save_settings({"translation_backend": "Ollama", "mtran_enabled": True,
                                  "ollama_url": original_url})
    window = make("Hello")
    window._table.selectRow(0)
    until(lambda: len(jobs) == 1)
    assert jobs[0].url == original_url
    if fail_before_settings_change:
        jobs[0].complete("", "Old connection failed")
        assert window._mtran_status_buttons.isVisible()

    settings_store.save_settings({"ollama_url": new_url, "ollama_source": "fr"})
    window.reload_mtran_settings()
    until(lambda: len(jobs) == 2)
    assert jobs[1].url == new_url and "French (fr)" in jobs[1].content
    if not fail_before_settings_change:
        assert jobs[0].cancelled
        jobs[0].progress("Old progress")
        jobs[0].complete("", "Old connection failed")

    assert window._local_engine_job is jobs[1]
    assert "Old" not in status(window) and not window._mtran_status_buttons.isVisible()
    jobs[1].complete("New translation", "")
    assert text(window) == "New translation"


def test_ollama_approved_pull_only_blocks_same_endpoint(make, monkeypatch):
    window = make()
    pulls, errors = [], []
    monkeypatch.setattr(pv.ollama.Translation, "_request",
                        lambda job, path, handle, payload=None: pulls.append((job.url, path)))

    def approved_job(port):
        job = pv.ollama.Translation(window._mtran_network, f"http://127.0.0.1:{port}", "Hello",
                                   lambda: True, lambda _: None, lambda _, message: errors.append(message))
        job.approved = True
        return job

    old, duplicate, new = (approved_job(port) for port in (11434, 11434, 11435))
    try:
        old._listed(b'{"models": []}')
        old.cancel()
        duplicate._listed(b'{"models": []}')
        new._listed(b'{"models": []}')
        old._finish("", "Old download failed")
        assert pulls == [(old.url, "/api/pull"), (new.url, "/api/pull")]
        assert len(errors) == 1 and "already downloading" in errors[0]
        assert new.active_pulls[new.pull_key] is new
    finally:
        old._release_pull()
        new._release_pull()


def test_legacy_managed_setting_moves_to_tinyhonyakurouter_without_launching_anything(server, make, monkeypatch):
    launched = []
    monkeypatch.setattr(QProcess, "startDetached", lambda *a, **k: launched.append(a) or True, raising=False)
    monkeypatch.setattr(QProcess, "start", lambda *a, **k: launched.append(a), raising=False)
    settings_store.save_settings({"mtran_enabled": True, "translation_backend": mtran.LEGACY_MANAGED_BACKEND})
    assert mtran.load_mtran_settings().backend == mtran.TINYHONYAKUROUTER_BACKEND
    assert settings_store.load_settings()["translation_backend"] == mtran.TINYHONYAKUROUTER_BACKEND
    assert launched == []
    assert not server.requests


@pytest.fixture
def tinyhonyakurouter_server():
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.server.calls.append((self.path, body))
            self.server.asks.append(self.headers.get("X-TinyHonyakuRouter-Ask-Download"))
            status, data = self.server.reply
            if self.server.hold_first and len(self.server.calls) == 1:
                self.server.release.wait(10)
            raw = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            try:
                self.wfile.write(raw)
            except OSError:
                pass  # The client can leave this selection before the response arrives.

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.calls = []
        server.asks = []
        server.hold_first, server.release = False, threading.Event()
        server.reply = (200, {"translation": " 訳文 ", "engine": "ollama", "model": "m", "source": "en"})
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.release.set()
        server.shutdown()


@pytest.mark.parametrize("mode", ["ok", "error", "offline"])
def test_tinyhonyakurouter_preview(make, tinyhonyakurouter_server, mode, monkeypatch):
    from mybeatsaberstats import tinyhonyakurouter_client

    port = tinyhonyakurouter_server.server_port
    if mode == "offline":
        import socket
        reservation = socket.socket()
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    if mode == "error":
        tinyhonyakurouter_server.reply = (409, {"error": "No available engine for en to ja"})
    monkeypatch.setattr(tinyhonyakurouter_client, "URL", f"http://127.0.0.1:{port}")
    settings_store.save_settings({"translation_backend": "TinyHonyakuRouter", "mtran_enabled": True})
    window = make("Hello")
    window._table.selectRow(0)
    if mode == "ok":
        until(lambda: text(window) == "訳文")
        # エンジンは指定せず、原文の言語は TinyHonyakuRouter に判定させる
        assert tinyhonyakurouter_server.calls == [("/translate", {"source": "auto", "target": "ja", "text": "Hello"})]
        assert window._mtran_toggle.text() == "THR"
    else:
        until(window._mtran_status_buttons.isVisible)
        assert text(window) == "Hello"
        assert ("No available engine" if mode == "error" else "Start TinyHonyakuRouter") in status(window)
        if mode == "error":
            targets = []

            def prepare(parent, button, resume, target):
                targets.append(target)
                resume()

            monkeypatch.setattr(tinyhonyakurouter_client, "setup", prepare)
            tinyhonyakurouter_server.reply = (200, {"translation": "OK"})
            window._btn_mtran_retry.click()
            until(lambda: text(window) == "OK")
            assert targets == ["ja"]


DECLINED = ("Downloading a translation model was declined in TinyHonyakuRouter. "
            "Download one from Models in TinyHonyakuRouter to translate this text")


def test_translation_sends_ask_download_header_only_when_asked():
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtNetwork import QNetworkRequest
    from mybeatsaberstats import tinyhonyakurouter_client

    class Reply(QObject):
        finished = Signal()

        def abort(self):
            pass

    class Network(QObject):
        """Translation が作る依頼を受け取るだけ（送らない）。"""
        def __init__(self):
            super().__init__()
            self.requests = []

        def post(self, request, body):
            self.requests.append(QNetworkRequest(request))
            return Reply(self)

    network = Network()
    for ask in (False, True):
        job = tinyhonyakurouter_client.Translation(network, "Hello", "ja", lambda m: None, lambda t, m: None, ask_download=ask)
        job.start()
    plain, asked = network.requests
    assert not plain.hasRawHeader("X-TinyHonyakuRouter-Ask-Download")
    assert bytes(asked.rawHeader("X-TinyHonyakuRouter-Ask-Download")) == b"1"
    assert tinyhonyakurouter_client.ASK_DOWNLOAD_HEADER == b"X-TinyHonyakuRouter-Ask-Download"


def test_tinyhonyakurouter_retry_asks_download_again_only_once(make, tinyhonyakurouter_server, monkeypatch):
    """キャンセル後の 409 では、「再試行」の依頼だけが聞き直しの印を付ける。選び直し・設定の変更・右クリックの翻訳には付けない。"""
    monkeypatch.setattr(pv.tinyhonyakurouter_client, "URL", f"http://127.0.0.1:{tinyhonyakurouter_server.server_port}")
    settings_store.save_settings({"translation_backend": "TinyHonyakuRouter", "mtran_enabled": True})
    tinyhonyakurouter_server.reply = (409, {"error": DECLINED})
    window = make("Hello", "Hello")
    window._table.selectRow(0)
    until(window._mtran_status_buttons.isVisible)
    assert DECLINED in status(window) and window._btn_mtran_retry.text() in ("Retry", "再試行")
    assert tinyhonyakurouter_server.asks == [None]

    window._btn_mtran_retry.click()
    until(lambda: len(tinyhonyakurouter_server.calls) == 2)
    until(window._mtran_status_buttons.isVisible)
    assert tinyhonyakurouter_server.asks == [None, "1"]

    # 譜面を選び直しただけ・設定を読み直しただけでは付けない
    window._table.selectRow(1)
    until(lambda: len(tinyhonyakurouter_server.calls) == 3)
    until(window._mtran_status_buttons.isVisible)
    window._table.selectRow(0)
    until(lambda: len(tinyhonyakurouter_server.calls) == 4)
    until(window._mtran_status_buttons.isVisible)
    # 右クリックの翻訳（選択した文）にも付けない
    monkeypatch.setattr(pv.QMessageBox, "warning", lambda *a, **k: None)
    window._translate_preview_text_with_mtran("Hello")
    # 右クリックの翻訳の後、譜面説明は自動でもう一度頼む（これにも付けない）
    until(lambda: len(tinyhonyakurouter_server.calls) == 6)
    until(lambda: window._local_engine_job is None and window._mtran_status_buttons.isVisible())
    QTest.qWait(100)
    assert tinyhonyakurouter_server.asks == [None, "1", None, None, None, None]

    # もう一度「再試行」を押せば、その 1 回だけまた付く。成功の後も残らない
    tinyhonyakurouter_server.reply = (200, {"translation": "OK"})
    window._btn_mtran_retry.click()
    until(lambda: text(window) == "OK")
    window._table.selectRow(1)
    until(lambda: len(tinyhonyakurouter_server.calls) == 8)
    assert tinyhonyakurouter_server.asks == [None, "1", None, None, None, None, "1", None]

    # 「再試行」の直後に翻訳を OFF→ON にした（依頼をやめた）ときは、ON で始まる自動の依頼に付けない
    tinyhonyakurouter_server.reply = (409, {"error": DECLINED})
    window._table.selectRow(0)
    until(lambda: len(tinyhonyakurouter_server.calls) == 9)
    until(window._mtran_status_buttons.isVisible)
    window._btn_mtran_retry.click()
    window._on_mtran_toggled(False)
    window._on_mtran_toggled(True)
    until(lambda: len(tinyhonyakurouter_server.calls) == 10)
    assert tinyhonyakurouter_server.asks[-2:] == [None, None]


def test_tinyhonyakurouter_preview_uses_current_default_for_same_text(make, tinyhonyakurouter_server, monkeypatch):
    monkeypatch.setattr(pv.tinyhonyakurouter_client, "URL", f"http://127.0.0.1:{tinyhonyakurouter_server.server_port}")
    settings_store.save_settings({"translation_backend": "TinyHonyakuRouter", "mtran_enabled": True})
    window = make("Hello", "Hello", "Hello", "Hello")

    window._table.selectRow(0)
    until(lambda: text(window) == "訳文")
    tinyhonyakurouter_server.reply = (200, {"translation": "次の訳文", "engine": "builtin", "model": "bergamot"})
    window._table.selectRow(1)
    assert text(window) == "Hello"
    until(lambda: text(window) == "次の訳文")

    tinyhonyakurouter_server.reply = (409, {"error": "No available engine for en to ja"})
    window._table.selectRow(2)
    until(window._mtran_status_buttons.isVisible)
    assert text(window) == "Hello" and "No available engine" in status(window)

    tinyhonyakurouter_server.reply = (200, [])
    window._table.selectRow(3)
    until(lambda: "HTTP 200" in status(window))
    assert text(window) == "Hello" and window._mtran_status_buttons.isVisible()

    tinyhonyakurouter_server.reply = (200, {"translation": "復旧後の訳文"})
    window._table.selectRow(0)
    until(lambda: text(window) == "復旧後の訳文")
    assert tinyhonyakurouter_server.calls == [("/translate", {"source": "auto", "target": "ja", "text": "Hello"})] * 5


def test_tinyhonyakurouter_reselect_same_text_discards_in_flight_old_default(make, tinyhonyakurouter_server, monkeypatch):
    monkeypatch.setattr(pv.tinyhonyakurouter_client, "URL", f"http://127.0.0.1:{tinyhonyakurouter_server.server_port}")
    settings_store.save_settings({"translation_backend": "TinyHonyakuRouter", "mtran_enabled": True})
    tinyhonyakurouter_server.hold_first = True
    window = make("Hello", "Hello")
    window._table.selectRow(0)
    until(lambda: len(tinyhonyakurouter_server.calls) == 1)
    tinyhonyakurouter_server.reply = (200, {"translation": "新しい既定の訳文"})
    window._table.selectRow(1)
    until(lambda: text(window) == "新しい既定の訳文")
    tinyhonyakurouter_server.release.set()
    QTest.qWait(100)
    assert len(tinyhonyakurouter_server.calls) == 2 and text(window) == "新しい既定の訳文"


def test_tinyhonyakurouter_sends_selected_source(make, tinyhonyakurouter_server, monkeypatch):
    monkeypatch.setattr(pv.tinyhonyakurouter_client, "URL", f"http://127.0.0.1:{tinyhonyakurouter_server.server_port}")
    settings_store.save_settings({"translation_backend": "TinyHonyakuRouter", "mtran_enabled": True, "mtran_source": "en"})
    window = make("Original song by 楽音")
    window._table.selectRow(0)
    until(lambda: text(window) == "訳文")
    assert tinyhonyakurouter_server.calls == [
        ("/translate", {"source": "en", "target": "ja", "text": "Original song by 楽音"})]
    # 翻訳元を変えたら、同じ文でも依頼し直す（簡体・繁体は zh で送る）
    settings_store.save_settings({"mtran_source": "zh-Hans"})
    window.reload_mtran_settings()
    until(lambda: len(tinyhonyakurouter_server.calls) == 2)
    assert tinyhonyakurouter_server.calls[-1][1]["source"] == "zh"


def test_existing_mtranserver_connection_is_kept_without_engine_setting(settings):
    settings_store.save_settings({"mtran_url": "http://localhost:9000"})
    assert mtran.load_mtran_settings().backend == "MTranServer"
    settings_store.save_settings({"translation_backend": mtran.LEGACY_MANAGED_BACKEND})
    assert mtran.load_mtran_settings().backend == mtran.TINYHONYAKUROUTER_BACKEND
    assert mtran.load_mtran_settings().url == "http://localhost:9000"
