"""クリスタル（ライト）・クリスタル（ダーク）の切り替え・保存・各画面の配色のテスト。"""

import json

from PySide6.QtCore import QCoreApplication, QEvent, QLocale
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication

from mybeatsaberstats import player_app, playlist_view, settings_store, theme


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _lightness(color) -> float:
    return color.lightnessF()


def test_crystal_is_light_based_and_has_own_colors(monkeypatch, tmp_path):
    app = _app()
    monkeypatch.setattr(theme, "_PREF_PATH", tmp_path / "settings.json")
    previous = theme.current_theme_mode()
    try:
        theme.set_theme_mode("crystal", app)
        assert theme.current_theme_mode() == "crystal"
        # 明るいテーマ。各画面のライト用の配色（ランクの色・差分・アイコンなど）を使うため、is_dark() は False
        assert not theme.is_dark() and theme.is_crystal()
        palette = app.palette()
        assert palette.color(QPalette.ColorRole.Window).name() == "#eaf5fb"
        # 地・表は白に近い淡い水色、文字は濃い藍
        for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base, QPalette.ColorRole.AlternateBase,
                     QPalette.ColorRole.Button):
            assert _lightness(palette.color(role)) > 0.85, role
        for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
            assert _lightness(palette.color(role)) < 0.3, role
        qss = app.styleSheet()
        assert "qlineargradient" in qss and "#ffffff" in qss
        assert theme.table_stylesheet() == theme._TABLE_STYLE_CRYSTAL
        assert "background-color: #fbfeff" in theme.table_stylesheet()
        assert theme.label_cell_color().name() == "#e4f2fa"
        assert _lightness(theme.label_cell_text_color()) < 0.3
        # 差分の背景はライトの色（明るい地で見分けられる）
        assert theme.diff_positive_bg().name() == "#b4ffb4"
        assert theme.diff_text_color().name() == "#111111"
        assert theme.button_label() == "💎"
        assert json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["theme_mode"] == "crystal"

        # ダーク・ライトに切り替えるとクリスタルの状態は外れる
        theme.set_theme_mode("dark", app, persist=False)
        assert theme.is_dark() and not theme.is_crystal()
        assert theme.table_stylesheet() == theme._TABLE_STYLE_DARK
        theme.set_theme_mode("light", app, persist=False)
        assert not theme.is_dark() and not theme.is_crystal()
    finally:
        theme.set_theme_mode(previous, app, persist=False)


def test_crystal_dark_is_dark_based_and_has_own_colors(monkeypatch, tmp_path):
    """クリスタル（ダーク）は深い藍の地。is_dark() は True で、ダーク用の配色（差分・ランクの色など）を使う。"""
    app = _app()
    monkeypatch.setattr(theme, "_PREF_PATH", tmp_path / "settings.json")
    previous = theme.current_theme_mode()
    try:
        theme.set_theme_mode("crystal_dark", app)
        assert theme.current_theme_mode() == "crystal_dark"
        assert theme.is_dark() and theme.is_crystal() and theme.is_crystal_dark()
        palette = app.palette()
        assert palette.color(QPalette.ColorRole.Window).name() == "#0b1a33"
        for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base, QPalette.ColorRole.AlternateBase,
                     QPalette.ColorRole.Button):
            assert _lightness(palette.color(role)) < 0.3, role
        for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
            assert _lightness(palette.color(role)) > 0.8, role
        qss = app.styleSheet()
        assert qss == theme._CRYSTAL_DARK_GLOBAL_QSS
        # 地は上から下へ藍が濃くなるグラデーション、ボタンは上側を明るくした面、スクロールバーは青緑の光の枠
        assert "stop:0 #132c55, stop:0.55 #0b1a33, stop:1 #070f22" in qss
        assert "stop:0 #2a5a8e, stop:0.5 #1a3f6c, stop:1 #14305a" in qss
        assert "border: 1px solid #6fd6f2" in qss
        # 無効なメニュー項目は有効な項目（#dcf4ff）より暗い色で見分けられる
        assert "QMenu::item:disabled {\n    color: #5a7290;" in qss
        assert theme.table_stylesheet() == theme._TABLE_STYLE_CRYSTAL_DARK
        assert "background-color: #08142a" in theme.table_stylesheet()
        assert theme.toggle_button_stylesheet() == theme._TOGGLE_ON_CRYSTAL_DARK
        assert theme.radio_toggle_stylesheet() == theme._RADIO_TOGGLE_CRYSTAL_DARK
        assert theme.action_button_stylesheet() == theme._ACTION_BUTTON_CRYSTAL_DARK
        assert theme.label_cell_color().name() == "#132a4c"
        assert _lightness(theme.label_cell_text_color()) > 0.8
        # 差分の背景・文字はダークの色（暗い地で見分けられる）
        assert theme.diff_positive_bg().name() == "#3a7a3a"
        assert theme.diff_negative_bg().name() == "#7a3a3a"
        assert theme.diff_text_color().name() == "#e0e0e0"
        assert theme.diff_neutral_bg().name() == "#122848"
        assert theme.button_label() == ""
        assert json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["theme_mode"] == "crystal_dark"

        # クリスタル（ライト）とは別の色になる
        theme.set_theme_mode("crystal", app, persist=False)
        assert not theme.is_dark() and theme.is_crystal() and not theme.is_crystal_dark()
        assert theme.table_stylesheet() == theme._TABLE_STYLE_CRYSTAL
        assert app.styleSheet() == theme._CRYSTAL_GLOBAL_QSS
        assert theme.button_label() == "💎"
        theme.set_theme_mode("dark", app, persist=False)
        assert theme.is_dark() and not theme.is_crystal() and not theme.is_crystal_dark()
    finally:
        theme.set_theme_mode(previous, app, persist=False)


import pytest


@pytest.mark.parametrize("saved, mode, dark", [
    # 2 種類に分ける前の保存値「crystal」はクリスタル（ライト）として読む
    ('{"theme_mode": "crystal", "other": 1}', "crystal", False),
    ('{"theme_mode": "crystal_dark", "other": 1}', "crystal_dark", True),
])
def test_crystal_saved_values_are_loaded(monkeypatch, tmp_path, saved, mode, dark):
    app = _app()
    pref = tmp_path / "settings.json"
    pref.write_text(saved, encoding="utf-8")
    monkeypatch.setattr(theme, "_PREF_PATH", pref)
    previous = theme.current_theme_mode()
    try:
        assert theme._load_pref() == mode
        theme.set_theme_mode("default", app, persist=False)
        theme.init_theme(app)
        assert theme.current_theme_mode() == mode
        assert theme.is_crystal() and theme.is_dark() is dark and theme.is_crystal_dark() is dark
        # 読み込んだだけでは保存値を書き換えない
        assert pref.read_text(encoding="utf-8") == saved
    finally:
        theme.set_theme_mode(previous, app, persist=False)


# Windows に応じた初期表示から固定順で一周した場合の切替先。
_CYCLE = {
    True: ["light", "dark", "crystal", "crystal_dark"],
    False: ["crystal_dark", "light", "dark", "crystal"],
}
# 各モードで実際に表示されるテーマ（既定は Windows に合わせたクリスタル）
_SHOWN = {
    True: {"default": "crystal_dark", "crystal": "crystal", "crystal_dark": "crystal_dark", "dark": "dark", "light": "light"},
    False: {"default": "crystal", "crystal": "crystal", "crystal_dark": "crystal_dark", "dark": "dark", "light": "light"},
}


def _shown_now() -> str:
    if theme.is_crystal():
        return "crystal_dark" if theme.is_dark() else "crystal"
    return "dark" if theme.is_dark() else "light"


@pytest.mark.parametrize("system_dark", [False, True])
def test_default_follows_windows_with_crystal(monkeypatch, tmp_path, system_dark):
    """既定のときは、Windows がダークならクリスタル（ダーク）、ライトならクリスタル（ライト）で表示する。"""
    app = _app()
    pref = tmp_path / "settings.json"
    pref.write_text('{"theme_mode": "default", "other": 1}', encoding="utf-8")
    monkeypatch.setattr(theme, "_PREF_PATH", pref)
    monkeypatch.setattr(theme, "detect_system_dark", lambda: system_dark)
    previous = theme.current_theme_mode()
    try:
        theme.init_theme(app)
        assert theme.current_theme_mode() == "default"
        assert theme.is_crystal() and theme.is_dark() is system_dark
        assert theme.is_crystal_dark() is system_dark
        assert theme.default_theme_mode() == ("crystal_dark" if system_dark else "crystal")
        expected_qss = theme._CRYSTAL_DARK_GLOBAL_QSS if system_dark else theme._CRYSTAL_GLOBAL_QSS
        assert app.styleSheet() == expected_qss
        expected_table = theme._TABLE_STYLE_CRYSTAL_DARK if system_dark else theme._TABLE_STYLE_CRYSTAL
        assert theme.table_stylesheet() == expected_table
        # クリスタルダークのアイコンは PlayerWindow で設定する。
        assert theme.button_label() == ("" if system_dark else "💎")
        # ネイティブのライト描画の調整は、既定のクリスタルでも使わない
        monkeypatch.setattr(playlist_view, "detect_system_dark", lambda: system_dark)
        from mybeatsaberstats import snapshot_view
        monkeypatch.setattr(snapshot_view, "detect_system_dark", lambda: system_dark)
        assert not playlist_view._is_windows_light_app_light()
        assert snapshot_view._light_app_button_min_height() == 0
        # 読み込んだだけでは保存値を書き換えない
        assert json.loads(pref.read_text(encoding="utf-8")) == {"theme_mode": "default", "other": 1}
    finally:
        theme.set_theme_mode(previous, app, persist=False)


@pytest.mark.parametrize("system_dark", [False, True])
def test_first_launch_without_settings_uses_crystal(monkeypatch, tmp_path, system_dark):
    """設定ファイルが無い初回起動も既定として扱い、ファイルは作らない。"""
    app = _app()
    pref = tmp_path / "cache" / "settings.json"
    monkeypatch.setattr(theme, "_PREF_PATH", pref)
    monkeypatch.setattr(theme, "detect_system_dark", lambda: system_dark)
    previous = theme.current_theme_mode()
    try:
        theme.set_theme_mode("light", app, persist=False)
        theme.init_theme(app)
        assert theme.current_theme_mode() == "default"
        assert _shown_now() == ("crystal_dark" if system_dark else "crystal")
        assert not pref.exists()
    finally:
        theme.set_theme_mode(previous, app, persist=False)


@pytest.mark.parametrize("system_dark", [False, True])
@pytest.mark.parametrize("saved, mode", [
    ('{"theme_mode": "default"}', "default"),
    ('{"theme_mode": "dark"}', "dark"),
    ('{"theme_mode": "light"}', "light"),
    ('{"theme_mode": "crystal"}', "crystal"),
    ('{"theme_mode": "crystal_dark"}', "crystal_dark"),
    # 古い形式（true / false）は明示したダーク・ライトとして読む
    ('{"dark_mode": true}', "dark"),
    ('{"dark_mode": false}', "light"),
    # 知らない値・壊れたファイルは既定として読む
    ('{"theme_mode": "sparkle"}', "default"),
    ('{broken', "default"),
    ('[1, 2]', "default"),
])
def test_saved_values_keep_explicit_choice(monkeypatch, tmp_path, system_dark, saved, mode):
    """明示して選んだ値は Windows の設定に関係なくその値で表示し、保存値も書き換えない。"""
    app = _app()
    pref = tmp_path / "settings.json"
    pref.write_text(saved, encoding="utf-8")
    monkeypatch.setattr(theme, "_PREF_PATH", pref)
    monkeypatch.setattr(theme, "detect_system_dark", lambda: system_dark)
    previous = theme.current_theme_mode()
    try:
        theme.init_theme(app)
        assert theme.current_theme_mode() == mode
        assert _shown_now() == _SHOWN[system_dark][mode]
        assert pref.read_text(encoding="utf-8") == saved
    finally:
        theme.set_theme_mode(previous, app, persist=False)


@pytest.mark.parametrize("system_dark", [False, True])
def test_theme_button_cycles_and_saves_each_step(monkeypatch, tmp_path, system_dark):
    """表示中のテーマを起点に固定順で一周し、毎回保存する。"""
    app = _app()
    pref = tmp_path / "settings.json"
    pref.write_text('{"theme_mode": "default", "other": 1}', encoding="utf-8")
    monkeypatch.setattr(theme, "_PREF_PATH", pref)
    monkeypatch.setattr(theme, "detect_system_dark", lambda: system_dark)
    previous = theme.current_theme_mode()
    icons = {
        "default": "" if system_dark else "💎",
        "dark": "⭐" if system_dark else "🌙",
        "light": "🌅" if system_dark else "☀️",
        "crystal": "💎",
        "crystal_dark": "",
    }
    try:
        theme.init_theme(app)
        shown = [_shown_now()]
        for _round in range(2):
            for mode in _CYCLE[system_dark]:
                dark = theme.toggle(app)
                assert theme.current_theme_mode() == mode
                assert _shown_now() == _SHOWN[system_dark][mode]
                assert dark is theme.is_dark()
                assert theme.button_label() == icons[mode]
                assert json.loads(pref.read_text(encoding="utf-8")) == {"theme_mode": mode, "other": 1}
                shown.append(_shown_now())
                # 再起動に当たる読み込みでも同じテーマになる
                theme.set_theme_mode("light", app, persist=False)
                theme.init_theme(app)
                assert theme.current_theme_mode() == mode and _shown_now() == _SHOWN[system_dark][mode]
        # 4 つの見た目を全部通り、同じ見た目が続かず、明るさが毎回変わる
        assert set(shown) == {"crystal", "crystal_dark", "dark", "light"}
        assert all(a != b for a, b in zip(shown, shown[1:]))
        brightness = [s in ("dark", "crystal_dark") for s in shown]
        assert all(a != b for a, b in zip(brightness, brightness[1:]))
    finally:
        theme.set_theme_mode(previous, app, persist=False)


@pytest.mark.parametrize("system_dark", [False, True])
@pytest.mark.parametrize("mode", ["dark", "light", "crystal", "crystal_dark"])
def test_theme_button_from_settings_choice_joins_cycle(monkeypatch, tmp_path, system_dark, mode):
    """どのテーマから押しても同じ固定順で一周する。"""
    app = _app()
    monkeypatch.setattr(theme, "_PREF_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(theme, "detect_system_dark", lambda: system_dark)
    previous = theme.current_theme_mode()
    try:
        theme.set_theme_mode(mode, app, persist=False)
        order = ["light", "dark", "crystal", "crystal_dark"]
        index = order.index(mode)
        for offset in range(1, 5):
            theme.toggle(app)
            assert _shown_now() == order[(index + offset) % len(order)]
    finally:
        theme.set_theme_mode(previous, app, persist=False)


@pytest.mark.parametrize("start_dark", [False, True])
def test_default_next_follows_shown_look_after_windows_switch(monkeypatch, tmp_path, start_dark):
    """起動後に Windows のダーク／ライトが変わっても、既定から押すと今と違う見た目になる。"""
    app = _app()
    monkeypatch.setattr(theme, "_PREF_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(theme, "detect_system_dark", lambda: start_dark)
    previous = theme.current_theme_mode()
    try:
        theme.set_theme_mode("default", app, persist=False)
        before = _shown_now()
        monkeypatch.setattr(theme, "detect_system_dark", lambda: not start_dark)
        assert theme.next_theme_mode() == _CYCLE[start_dark][0]
        theme.toggle(app)
        assert _shown_now() != before
    finally:
        theme.set_theme_mode(previous, app, persist=False)


@pytest.mark.parametrize("system_dark", [False, True])
def test_settings_dialog_mode_matches_theme_chosen_by_button(monkeypatch, tmp_path, system_dark):
    """ボタンで選んだテーマが、設定画面の「モード」に表示される。"""
    app = _app()
    settings_path = tmp_path / "cache" / "settings.json"
    monkeypatch.setattr(settings_store, "_SETTINGS_PATH", settings_path)
    monkeypatch.setattr(settings_store, "_LEGACY_BEATSABER_DIR_PATH", tmp_path / "cache" / "beatsaber_dir.json")
    monkeypatch.setattr(settings_store, "_LEGACY_EXPORT_DIR_PATH", tmp_path / "cache" / "export_dir.json")
    monkeypatch.setattr(theme, "_PREF_PATH", settings_path)
    monkeypatch.setattr(theme, "detect_system_dark", lambda: system_dark)
    previous = theme.current_theme_mode()
    try:
        theme.set_theme_mode("default", app, persist=False)
        for mode in _CYCLE[system_dark]:
            theme.toggle(app)
            dialog = player_app.SettingsDialog()
            try:
                assert dialog._theme_mode_combo.currentData() == mode
            finally:
                dialog.deleteLater()
    finally:
        theme.set_theme_mode(previous, app, persist=False)


def test_unknown_theme_mode_falls_back_to_default(monkeypatch, tmp_path):
    app = _app()
    pref = tmp_path / "settings.json"
    pref.write_text('{"theme_mode": "sparkle"}', encoding="utf-8")
    monkeypatch.setattr(theme, "_PREF_PATH", pref)
    assert theme._load_pref() is None
    previous = theme.current_theme_mode()
    try:
        theme.set_theme_mode("sparkle", app, persist=False)
        assert theme.current_theme_mode() == "default"
    finally:
        theme.set_theme_mode(previous, app, persist=False)


def test_settings_dialog_offers_crystal_and_saves_it(monkeypatch, tmp_path):
    app = _app()
    settings_path = tmp_path / "cache" / "settings.json"
    monkeypatch.setattr(settings_store, "_SETTINGS_PATH", settings_path)
    monkeypatch.setattr(settings_store, "_LEGACY_BEATSABER_DIR_PATH", tmp_path / "cache" / "beatsaber_dir.json")
    monkeypatch.setattr(settings_store, "_LEGACY_EXPORT_DIR_PATH", tmp_path / "cache" / "export_dir.json")
    monkeypatch.setattr(theme, "_PREF_PATH", settings_path)
    monkeypatch.setattr(QLocale, "system", lambda: QLocale("en_US"))
    monkeypatch.setattr(theme, "detect_system_dark", lambda: False)
    from mybeatsaberstats import tooltips
    previous = theme.current_theme_mode()
    previous_language = tooltips._language
    theme.set_theme_mode("light", app, persist=False)
    dialog = player_app.SettingsDialog()
    try:
        combo = dialog._theme_mode_combo
        assert [combo.itemData(i) for i in range(combo.count())] == [
            "light", "dark", "crystal", "crystal_dark"]
        dialog._language = "ja"
        dialog._retranslate()
        dialog._language = "en"
        dialog._retranslate()

        combo.setCurrentIndex(combo.findData("crystal_dark"))
        dialog._mtran_url_edit.setText("http://localhost:9210")
        dialog.accept()
        saved = json.loads(settings_path.read_text(encoding="utf-8"))
        assert saved["theme_mode"] == "crystal_dark"
        assert theme.is_crystal_dark()
    finally:
        dialog.deleteLater()
        theme.set_theme_mode(previous, app, persist=False)
        tooltips.apply_tooltip_language(previous_language)


_NAMES = {
    "light": ("Light", "ライト"),
    "dark": ("Dark", "ダーク"),
    "crystal": ("Crystal Light", "クリスタルライト"),
    "crystal_dark": ("Crystal Dark", "クリスタルダーク"),
}


@pytest.mark.parametrize("system_dark, default_mode", [
    (None, None), (False, "crystal"), (True, "crystal_dark"),
])
def test_settings_dialog_default_label_and_description(monkeypatch, tmp_path, system_dark, default_mode):
    app = _app()
    settings_path = tmp_path / "settings.json"
    monkeypatch.setattr(settings_store, "_SETTINGS_PATH", settings_path)
    monkeypatch.setattr(theme, "_PREF_PATH", settings_path)
    monkeypatch.setattr(theme, "detect_system_dark", lambda: system_dark)
    monkeypatch.setattr(player_app, "_load_beatsaber_dir", lambda: "")
    monkeypatch.setattr(player_app, "_load_playlist_export_dir", lambda: "")
    previous = theme.current_theme_mode()
    try:
        theme.set_theme_mode("default", app, persist=False)
        dialog = player_app.SettingsDialog()
        try:
            combo = dialog._theme_mode_combo
            assert combo.currentData() == (default_mode or "crystal")
            for column, language in enumerate(("en", "ja")):
                dialog._language = language
                dialog._retranslate()
                assert [combo.itemData(i) for i in range(combo.count())] == list(_NAMES)
                assert [combo.itemText(i) for i in range(combo.count())] == [
                    names[column] + ((" (Default)", "（既定）")[column] if mode == default_mode else "")
                    for mode, names in _NAMES.items()
                ]
            assert bool(combo.toolTip()) == (default_mode is not None)
            combo.setCurrentIndex(combo.findData("dark"))
            assert combo.toolTip() == ""
        finally:
            dialog.deleteLater()
    finally:
        theme.set_theme_mode(previous, app, persist=False)


def test_playlist_styles_use_crystal_colors(monkeypatch, tmp_path):
    app = _app()
    monkeypatch.setattr(theme, "_PREF_PATH", tmp_path / "settings.json")
    previous = theme.current_theme_mode()
    try:
        theme.set_theme_mode("crystal", app, persist=False)
        crystal = playlist_view._secondary_button_stylesheet()
        assert "#7fc4dc" in crystal and "#5a5a5a" not in crystal and "#cfcfcf" not in crystal
        # クリスタルは全体の QSS でボタンを描くので、ネイティブのライト用の調整はしない
        monkeypatch.setattr(playlist_view, "detect_system_dark", lambda: False)
        assert not playlist_view._is_windows_light_app_light()
        from mybeatsaberstats import snapshot_view
        monkeypatch.setattr(snapshot_view, "detect_system_dark", lambda: False)
        assert snapshot_view._light_app_button_min_height() == 0
        theme.set_theme_mode("light", app, persist=False)
        assert playlist_view._is_windows_light_app_light()
        assert snapshot_view._light_app_button_min_height() == 23
        theme.set_theme_mode("dark", app, persist=False)
        assert "#5a5a5a" in playlist_view._secondary_button_stylesheet()
        # クリスタル（ダーク）は藍の面に青緑の枠。ネイティブのライト用の調整もしない
        theme.set_theme_mode("crystal_dark", app, persist=False)
        crystal_dark = playlist_view._secondary_button_stylesheet()
        assert "#4fa8d6" in crystal_dark and "#7fc4dc" not in crystal_dark and "#5a5a5a" not in crystal_dark
        assert not playlist_view._is_windows_light_app_light()
        assert snapshot_view._light_app_button_min_height() == 0
    finally:
        theme.set_theme_mode(previous, app, persist=False)


def test_version_label_color_follows_crystal_kind(monkeypatch, tmp_path):
    app = _app()
    monkeypatch.setattr(theme, "_PREF_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(theme, "detect_system_dark", lambda: False)
    previous = theme.current_theme_mode()
    try:
        expected = {"crystal": "#2a6c9c", "crystal_dark": "#9fe8ff", "dark": "#cccccc", "light": "black"}
        for mode, color in expected.items():
            theme.set_theme_mode(mode, app, persist=False)
            assert player_app._version_label_color() == color, mode
    finally:
        theme.set_theme_mode(previous, app, persist=False)


@pytest.mark.parametrize("language", ["ja", "en"])
@pytest.mark.parametrize("system_dark", [None, False, True])
@pytest.mark.parametrize("saved_mode", ["default", "light", "dark", "crystal", "crystal_dark"])
def test_header_theme_button_click_cycles_and_updates_button(monkeypatch, tmp_path, language, system_dark, saved_mode):
    """ヘッダーのボタンを押すたびに、アイコン・チェック状態・説明文・保存値が切り替え後のテーマに合う。"""
    from contextlib import ExitStack

    from PySide6.QtGui import QIcon

    from mybeatsaberstats.tooltips import apply_tooltip_language
    from test_top_compare_pp import isolate_ui

    app = _app()
    settings_path = tmp_path / "cache" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(json.dumps({"theme_mode": saved_mode}), encoding="utf-8")
    monkeypatch.setattr(settings_store, "_SETTINGS_PATH", settings_path)
    monkeypatch.setattr(theme, "_PREF_PATH", settings_path)
    monkeypatch.setattr(theme, "detect_system_dark", lambda: system_dark)
    monkeypatch.setattr(player_app, "_load_beatsaber_dir", lambda: "")
    monkeypatch.setattr(player_app, "_load_playlist_export_dir", lambda: "")
    previous = theme.current_theme_mode()
    from mybeatsaberstats import tooltips
    previous_language = tooltips._language
    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        apply_tooltip_language(language)
        theme.init_theme(app)
        window = player_app.PlayerWindow()
        try:
            button = window.dark_mode_button
            order = list(_NAMES)
            default_mode = "crystal_dark" if system_dark else "crystal" if system_dark is False else None
            mode = saved_mode
            for step in range(5):
                shown = (default_mode or "crystal") if mode == "default" else mode
                target = order[(order.index(shown) + 1) % len(order)]
                column = 0 if language == "en" else 1
                suffix = (" (Default)", "（既定）")[column]
                name = _NAMES[shown][column] + (suffix if shown == default_mode else "")
                target_name = _NAMES[target][column] + (suffix if target == default_mode else "")
                assert theme.current_theme_mode() == mode
                assert button.accessibleName() == name
                icons = {
                    "light": "🌅" if system_dark else "☀️",
                    "dark": "⭐" if system_dark else "🌙",
                    "crystal": "💎",
                    "crystal_dark": "",
                }
                assert button.text() == icons[shown]
                assert button.isChecked() == (shown in ("dark", "crystal_dark"))
                if shown == "crystal_dark":
                    size = button.iconSize()
                    expected_icon = QIcon(str(player_app.resource_path("crystal_dark.svg")))
                    pixmap = button.icon().pixmap(size, QIcon.Mode.Normal, QIcon.State.On)
                    assert not pixmap.isNull()
                    assert pixmap.toImage() == expected_icon.pixmap(size).toImage()
                else:
                    assert button.icon().isNull()
                assert button.toolTip() == (f"Switch to {target_name}" if language == "en" else f"{target_name}に切り替えます")
                assert json.loads(settings_path.read_text(encoding="utf-8"))["theme_mode"] == mode
                if step < 4:
                    button.click()
                    mode = target
        finally:
            window.close()
            window.deleteLater()
            # 削除を今すぐ実行する。残ったウィンドウはテーマを切り替えるたびに描き直され、テストが段々遅くなる
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            theme.set_theme_mode(previous, app, persist=False)
            apply_tooltip_language(previous_language)


def test_playlist_tabs_and_preview_menu_follow_crystal_kind(monkeypatch, tmp_path):
    """Snapshot / Maps タブとプレビューの右クリックメニューは、クリスタルのライト・ダークで別の色になる。"""
    from PySide6.QtWidgets import QMenu

    app = _app()
    monkeypatch.setattr(theme, "_PREF_PATH", tmp_path / "settings.json")
    previous = theme.current_theme_mode()
    menu = QMenu()
    try:
        theme.set_theme_mode("crystal", app, persist=False)
        tabs_light = playlist_view.PlaylistWindow._source_tabs_stylesheet(None)
        playlist_view.PlaylistWindow._apply_preview_menu_theme(None, menu)
        menu_light = menu.styleSheet()
        assert "#ffffff" in tabs_light and "#fbfeff" in menu_light

        theme.set_theme_mode("crystal_dark", app, persist=False)
        tabs_dark = playlist_view.PlaylistWindow._source_tabs_stylesheet(None)
        playlist_view.PlaylistWindow._apply_preview_menu_theme(None, menu)
        menu_dark = menu.styleSheet()
        assert "#10284a" in tabs_dark and "#e2f1f9" not in tabs_dark
        assert "#0c1f3c" in menu_dark and "#fbfeff" not in menu_dark
        # ダークのタブ・メニュー（灰色）とも違う
        theme.set_theme_mode("dark", app, persist=False)
        assert playlist_view.PlaylistWindow._source_tabs_stylesheet(None) not in (tabs_light, tabs_dark)
    finally:
        menu.deleteLater()
        theme.set_theme_mode(previous, app, persist=False)
