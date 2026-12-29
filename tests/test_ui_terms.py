"""日本語・英語の表示で、同じ言葉が画面の間で同じ表記になることの確認。

言語は保存した設定（テスト用の settings.json）で決める。Windows の言語に引きずられないよう、
QLocale.system は確かめたい言語と逆の言語にしておく。
"""
from __future__ import annotations

import json
from contextlib import ExitStack

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QLocale, Qt
from PySide6.QtWidgets import QApplication

from mybeatsaberstats import player_app, playlist_view as pv, settings_store, snapshot_graph, snapshot_view, theme
from mybeatsaberstats.tooltips import TERMS, apply_tooltip_language, term
from test_player_pp import snapshot
from test_top_compare_pp import isolate_ui

# 言語ごとに見込む表記（英語のときは変更前と同じ文言）
EXPECTED = {
    "en": {
        "player_label": "Player:",
        "snapshot_label": "Snapshot:",
        "snapshot_button": "📷 Snapshot",
        "maps_button": "🗺 Maps",
        "campaigns": "🏆Campaigns",
        "milestones": "📊Milestones",
        "compare_player_b": "Player B:",
        "compare_snapshot_b": "Snapshot B:",
        "compare_title": "Snapshot Compare",
        "graph_title": "Snapshot Graph",
        "playlist_title": "Playlist / Maps",
        "tabs": ["Snapshot", "Maps"],
        "ended": "Ended 2026-11-21",
        "week": "Week 2/4",
    },
    "ja": {
        "player_label": "プレイヤー:",
        "snapshot_label": "スナップショット:",
        "snapshot_button": "📷 スナップショット",
        "maps_button": "🗺 マップ",
        "campaigns": "🏆キャンペーン",
        "milestones": "📊マイルストーン",
        "compare_player_b": "プレイヤー B:",
        "compare_snapshot_b": "スナップショット B:",
        "compare_title": "スナップショットの比較",
        "graph_title": "スナップショットのグラフ",
        "playlist_title": "プレイリスト / マップ",
        "tabs": ["スナップショット", "マップ"],
        "ended": "2026-11-21 終了",
        "week": "2/4 週目",
    },
}


@pytest.fixture(autouse=True)
def restore_style_sheet():
    """画面が適用したテーマを後のテストに残さない（残ると部品の幅が変わる）。"""
    qapp = QApplication.instance() or QApplication([])
    sheet = qapp.styleSheet()
    yield
    qapp.setStyleSheet(sheet)


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def _use_saved_language(tmp_path, monkeypatch, language):
    path = tmp_path / "cache" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"tooltip_language": language}), encoding="utf-8")
    monkeypatch.setattr(settings_store, "_SETTINGS_PATH", path)
    monkeypatch.setattr(theme, "_PREF_PATH", path)
    # Windows の言語は逆にしておき、保存した設定のほうが効くことを確かめる
    monkeypatch.setattr(QLocale, "system", lambda: QLocale("en_US" if language == "ja" else "ja_JP"))
    monkeypatch.setattr(player_app, "_load_beatsaber_dir", lambda: "")
    monkeypatch.setattr(player_app, "_load_playlist_export_dir", lambda: "")
    apply_tooltip_language(settings_store.load_tooltip_language())


def _compare_label_texts(dialog):
    from PySide6.QtWidgets import QLabel
    return [label.text() for label in dialog.findChildren(QLabel)]


@pytest.mark.parametrize("language", ["en", "ja"])
def test_main_compare_graph_use_same_terms(app, tmp_path, monkeypatch, language):
    expected = EXPECTED[language]
    previous_theme = theme.current_theme_mode()
    snap = snapshot(scoresaber_v3_pp=123.0, accsaber_reloaded_milestones_completed=145, accsaber_reloaded_milestones_total=267)
    snap.save(tmp_path / "snapshots" / "one.json")
    _use_saved_language(tmp_path, monkeypatch, language)

    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        window = player_app.PlayerWindow()
        compare = graph = None
        try:
            assert window._player_label.text() == expected["player_label"]
            assert window._snapshot_label.text() == expected["snapshot_label"]
            assert window.snapshot_button.text() == expected["snapshot_button"]
            assert window.maps_button.text() == expected["maps_button"]
            assert window._btn_rl_campaigns.text() == expected["campaigns"]
            assert window._btn_rl_ms_progress.text() == expected["milestones"]
            # AccSaber の見出しの Milestones は表の指標名（比較画面の Metric 列と同じ）なので、どちらの言語でも英語
            assert "Milestones：" in window._acc_rl_xp_label.text()

            compare = snapshot_view.SnapshotCompareDialog(window, initial_steam_id=snap.steam_id)
            texts = _compare_label_texts(compare)
            assert expected["compare_player_b"] in texts and expected["compare_snapshot_b"] in texts
            assert compare.windowTitle() == expected["compare_title"] + " - ScoreSaber PPv3"
            # メイン画面と比較画面で「プレイヤー」「スナップショット」の表記が同じ
            assert expected["compare_player_b"].startswith(expected["player_label"][:-1])
            assert expected["compare_snapshot_b"].startswith(expected["snapshot_label"][:-1])
            assert compare.button_latest_b.text() == window.snapshot_latest_button.text()

            graph = snapshot_graph.SnapshotGraphDialog(window, [snap])
            assert graph.windowTitle() == expected["graph_title"]
            assert graph.to_latest_btn.text() == window.snapshot_latest_button.text()
        finally:
            for dialog in (compare, graph):
                if dialog is not None:
                    dialog.close()
                    dialog.deleteLater()
            app.processEvents()
            window.close()
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            apply_tooltip_language("en")
            theme.set_theme_mode(previous_theme, app, persist=False)


def test_main_header_texts_fit_after_language_change(app, tmp_path, monkeypatch):
    """日本語にしても「スナップショット:」やボタンの文字が切れず、上下の行の位置も揃ったまま。"""
    previous_theme = theme.current_theme_mode()
    snapshot().save(tmp_path / "snapshots" / "one.json")
    _use_saved_language(tmp_path, monkeypatch, "en")
    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        window = player_app.PlayerWindow()
        try:
            # 英語のときは変更前の幅（ラベル 55px・ボタン 86px）を下回らず、文字幅より余計に広げない（フォント・DPI に依存しない形で確かめる）
            labels = (window._player_label, window._snapshot_label)
            label_need = max(l.fontMetrics().horizontalAdvance(l.text()) + 2 for l in labels)
            assert labels[0].width() == labels[1].width() == max(55, label_need)
            buttons = (window.snapshot_button, window.snapshot_latest_button, window.snapshot_delete_button)
            upper, latest, delete = buttons
            upper_need = max(86, upper.fontMetrics().horizontalAdvance(upper.text()) + 18)
            half_need = max(b.fontMetrics().horizontalAdvance(b.text()) + 18 for b in (latest, delete))
            assert upper.width() == max(upper_need + upper_need % 2, 2 * half_need + 2)
            assert delete.text() == "Delete"
            for language in ("ja", "en", "ja"):
                apply_tooltip_language(language)
                labels = (window._player_label, window._snapshot_label)
                buttons = (window.snapshot_button, window.snapshot_latest_button, window.snapshot_delete_button)
                assert labels[0].width() == labels[1].width()
                assert latest.width() == delete.width()
                assert upper.width() == latest.width() + 2 + delete.width()
                assert delete.text() == ("削除" if language == "ja" else "Delete")
                for widget in labels + buttons:
                    # ボタンは左右の余白（8px×2）の分も要る
                    padding = 16 if widget in buttons else 0
                    needed = widget.fontMetrics().horizontalAdvance(widget.text()) + padding
                    assert widget.width() >= needed, (language, widget.text(), widget.width(), needed)
            assert window._snapshot_label.text() == "スナップショット:"
            assert window.snapshot_button.text() == "📷 スナップショット"
        finally:
            app.processEvents()
            window.close()
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            apply_tooltip_language("en")
            theme.set_theme_mode(previous_theme, app, persist=False)


@pytest.fixture
def playlist_window(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(pv, "load_beatsaber_dir", lambda: str(tmp_path / "bs"))
    monkeypatch.setattr(pv, "has_saved_playlist_window_state", lambda: False)
    monkeypatch.setattr(pv, "load_playlist_window_payload", lambda: {})
    monkeypatch.setattr(pv, "save_playlist_window_payload", lambda payload: None)
    monkeypatch.setattr(pv, "load_playlist_batch_configs", lambda: [])
    for name in ("_queue_beatsaver_cache_entries", "_start_preview_load", "_update_preview_from_selection"):
        if hasattr(pv.PlaylistWindow, name):
            monkeypatch.setattr(pv.PlaylistWindow, name, lambda self, *a, **k: None)
    created = []

    def make():
        window = pv.PlaylistWindow()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        created.append(window)
        return window

    yield make
    for window in created:
        window.close()
        window.deleteLater()
    app.processEvents()
    apply_tooltip_language("en")


@pytest.mark.parametrize("language", ["en", "ja"])
def test_playlist_window_uses_same_terms(playlist_window, tmp_path, monkeypatch, language):
    expected = EXPECTED[language]
    _use_saved_language(tmp_path, monkeypatch, language)
    window = playlist_window()
    tabs = window._source_tabs
    assert [tabs.tabText(i) for i in range(tabs.count())] == expected["tabs"]
    assert window.windowTitle() == expected["playlist_title"] + " - ScoreSaber"
    # メイン画面の「マップ」ボタンとタブ名が同じ言葉
    assert expected["maps_button"].endswith(expected["tabs"][1])
    # 開いたあとで言語を切り替えてもタブ名・タイトルが付いてくる
    other = "en" if language == "ja" else "ja"
    apply_tooltip_language(other)
    assert [tabs.tabText(i) for i in range(tabs.count())] == EXPECTED[other]["tabs"]
    assert window.windowTitle() == EXPECTED[other]["playlist_title"] + " - ScoreSaber"


def test_terms_table_has_both_languages():
    for key, (english, japanese) in TERMS.items():
        assert english and japanese, key
    assert term("snapshot", prefix="📷 ") == ("📷 Snapshot", "📷 スナップショット")
    assert term("player", suffix=" B:") == ("Player B:", "プレイヤー B:")


def test_settings_mentions_maps_with_same_word(app, tmp_path, monkeypatch):
    """設定画面でマップの画面を指す言葉が、メイン画面のボタン・タブ名と同じ。"""
    _use_saved_language(tmp_path, monkeypatch, "ja")
    dialog = player_app.SettingsDialog()
    try:
        text = dialog._cb_mapper_load_new_after_maps.text()
        assert text.startswith(TERMS["maps"][1]) and "Maps" not in text
    finally:
        dialog.close()
        apply_tooltip_language("en")


@pytest.mark.parametrize("language", ["en", "ja"])
def test_events_status_follows_language(app, monkeypatch, language):
    from datetime import datetime, timezone
    monkeypatch.setattr(player_app.EventsPanel, "_fetch", lambda self: None)
    apply_tooltip_language(language)
    panel = player_app.EventsPanel(show_title=False)
    try:
        # ローカル時刻の正午（表示もローカル時刻なので地域に左右されない）
        ended = int(datetime(2026, 11, 21, 12).timestamp())
        panel._on_fetched(
            {"title": "AccEvent", "startsAt": "2026-11-01", "endsAt": "2026-11-28", "currentWeek": 2, "totalWeeks": 4},
            {"name": "BLEvent", "endDate": ended},
        )
        acc_text, bl_text = panel._rows[0][2], panel._rows[1][2]
        assert EXPECTED[language]["week"] in acc_text.text()
        assert EXPECTED[language]["ended"] in bl_text.text()
    finally:
        apply_tooltip_language("en")
        panel.deleteLater()
