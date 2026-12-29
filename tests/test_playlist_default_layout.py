"""Playlist / Maps 画面の「デフォルトレイアウト」が作業領域（タスクバーを除く範囲）に収まるかの確認。

設定・画面の保存値はすべてテスト用で、通信もしない。
"""
from __future__ import annotations

import pytest
from PySide6.QtCore import QRect, QSignalBlocker, Qt
from PySide6.QtGui import QScreen
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from mybeatsaberstats import playlist_view as pv
from mybeatsaberstats.tooltips import apply_tooltip_language, ui_text


@pytest.fixture
def win(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(pv, "has_saved_playlist_window_state", lambda: False)
    monkeypatch.setattr(pv, "load_playlist_window_payload", lambda: {})
    monkeypatch.setattr(pv, "save_playlist_window_payload", lambda payload: None)
    monkeypatch.setattr(pv, "load_playlist_batch_configs", lambda: [])
    for name in ("_queue_beatsaver_cache_entries", "_start_preview_load", "_update_preview_from_selection"):
        if hasattr(pv.PlaylistWindow, name):
            monkeypatch.setattr(pv.PlaylistWindow, name, lambda self, *a, **k: None)
    w = pv.PlaylistWindow()
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    w.show()
    QTest.qWait(50)
    yield w
    w.close()
    w.deleteLater()
    app.processEvents()


@pytest.fixture(params=["en", "ja"])
def replay_language(request):
    previous = ui_text("en", "ja")
    apply_tooltip_language(request.param)
    yield request.param
    apply_tooltip_language(previous)


def test_replay_viewers(replay_language, win, monkeypatch):
    saved = {}
    opened = []
    monkeypatch.setattr(pv, "save_playlist_window_payload", saved.update)
    monkeypatch.setattr(pv, "load_playlist_window_payload", lambda: saved.copy())
    monkeypatch.setattr(pv.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    buttons = win._replay_viewer_group.buttons()
    labels = {"en": "BL(OD)", "ja": "BL(旧)"}
    assert [b.text() for b in buttons] == ["BL", labels[replay_language], "Arc"]
    assert buttons[0].isChecked()
    links = [win._btn_preview_replay, win._btn_preview_global1_replay, win._btn_preview_local1_replay]
    for i, link in enumerate(links, 101):
        link.setProperty("url", f"https://replay.beatleader.com/?scoreId={i}")
    for index, mode, prefix in [
        (2, "arc", "https://allpoland.github.io/ArcViewer/?scoreID="),
        (1, "bl_legacy", "https://replay.beatleader.com/?scoreId="),
        (0, "bl", "https://replayer.beatleader.com/?scoreId="),
    ]:
        buttons[index].click()
        apply_tooltip_language("ja" if replay_language == "en" else "en")
        assert buttons[index].isChecked()
        assert buttons[1].text() == labels["ja" if replay_language == "en" else "en"]
        apply_tooltip_language(replay_language)
        assert saved["replay_viewer_mode"] == mode
        with QSignalBlocker(win._replay_viewer_group):
            buttons[(index + 1) % 3].setChecked(True)
        win._replay_viewer_mode = "other"
        win._load_window_state()
        assert buttons[index].isChecked()
        for i, link in enumerate(links, 101):
            win._open_selected_preview_url_impl(link)
            assert opened.pop() == prefix + str(i)


def _frame_extra(w) -> tuple[int, int]:
    extra_w = w.frameGeometry().width() - w.geometry().width()
    extra_h = w.frameGeometry().height() - w.geometry().height()
    return (extra_w, extra_h) if extra_h > 0 else pv.PlaylistWindow._FALLBACK_FRAME_EXTRA


def _bottom_of(widget, w) -> int:
    return widget.mapTo(w, widget.rect().bottomLeft()).y()


@pytest.mark.parametrize("avail", [QRect(0, 0, 1707, 912), QRect(0, 0, 1707, 820), QRect(0, 0, 2560, 1392)])
def test_default_layout_fits_work_area(win, monkeypatch, avail):
    """タスクバーを除いた範囲に、タイトルバーを含むウィンドウとクイック出力が収まる。"""
    monkeypatch.setattr(QScreen, "availableGeometry", lambda self: QRect(avail))
    win.move(0, 0)
    win._on_default_layout()
    QTest.qWait(50)
    extra_w, extra_h = _frame_extra(win)
    fw, fh = win.width() + extra_w, win.height() + extra_h
    assert fh <= avail.height() or win.height() == win.minimumHeight()
    assert win.frameGeometry().top() >= avail.top()
    assert win.frameGeometry().top() + fh <= avail.top() + avail.height()
    assert fw <= avail.width() or win.width() == win.minimumWidth()
    # 大きな画面では既定の大きさのまま
    if avail.height() >= pv.PlaylistWindow._DEFAULT_WINDOW_SIZE[1] + extra_h:
        assert win.height() == pv.PlaylistWindow._DEFAULT_WINDOW_SIZE[1]
    # クイック出力ボタンの下端がウィンドウの中にある
    assert win._btn_quick_export.isVisible()
    assert _bottom_of(win._btn_quick_export, win) < win.height()


def test_default_layout_preview_pane_has_no_extra_space(win):
    """譜面詳細の枠は中身に要る高さだけにし、残りを Batch 出力とプリセットに回す。"""
    win._on_default_layout()
    QTest.qWait(50)
    sizes = win._right_splitter.sizes()
    assert sizes[0] == win._preview_pane.minimumSizeHint().height()
    assert sizes[1] >= win._right_splitter.widget(1).minimumSizeHint().height()
    assert sizes[2] >= win._right_splitter.widget(2).minimumSizeHint().height()


def test_mtran_failure_fits_in_preview_pane(win):
    """MTran の失敗表示（理由と Retry / Settings）を出しても、説明・理由・ボタンが重ならず枠に収まる。"""
    win._on_default_layout()
    QTest.qWait(50)
    win._set_mtran_status(
        "MTran の翻訳に失敗しました: Connection refused (http://127.0.0.1:9/translate) "
        "サーバーが起動しているか設定を確認してください",
        failed=True,
    )
    QTest.qWait(50)
    col = win._preview_text_col
    meta = win._preview_meta_text
    label = win._mtran_status_label
    buttons = win._mtran_status_buttons
    assert buttons.isVisible() and label.isVisible()
    assert meta.height() >= 100
    assert meta.geometry().bottom() < label.geometry().top()
    assert label.geometry().bottom() < buttons.geometry().top()
    assert buttons.geometry().bottom() <= col.height()
    assert label.height() >= label.heightForWidth(label.width())
    assert col.mapTo(win._preview_pane, col.rect().bottomLeft()).y() <= win._preview_pane.height()


def test_tinyhonyakurouter_install_button_fits_in_japanese(win, monkeypatch, tmp_path):
    from mybeatsaberstats import tooltips

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(tooltips, "_language", "ja")
    win._mtran_settings = pv.mtran.MTranSettings(backend=pv.mtran.TINYHONYAKUROUTER_BACKEND)
    win._on_default_layout()
    win._set_mtran_status(pv.tinyhonyakurouter_client.NOT_RUNNING, failed=True)
    QTest.qWait(50)

    install = win._btn_mtran_retry
    settings = win._btn_mtran_settings
    assert install.isVisible() and settings.isVisible()
    assert install.text() == "自動翻訳(THR)を導入"
    assert install.width() >= install.sizeHint().width()
    # 欄が狭いときは縦に積むため、並びは問わず重ならずに収まることを見る
    assert not install.geometry().intersects(settings.geometry())
    for b in (install, settings):
        assert b.geometry().right() < win._mtran_status_buttons.width()


def test_first_open_without_saved_state_has_no_extra_space(win):
    """保存した状態が無い初回の表示でも、譜面詳細は中身に要る高さになる。"""
    QTest.qWait(50)
    assert win._right_splitter.sizes()[0] == win._preview_pane.minimumSizeHint().height()


def test_default_layout_while_maximized_restores_normal(win, monkeypatch):
    """最大化中にデフォルトレイアウトを押すと、最大化を解いて作業領域に収まる大きさにする。"""
    avail = QRect(0, 0, 1707, 912)
    monkeypatch.setattr(QScreen, "availableGeometry", lambda self: QRect(avail))
    win.showMaximized()
    QTest.qWait(50)
    win._on_default_layout()
    QTest.qWait(50)
    assert not win.isMaximized()
    _, extra_h = _frame_extra(win)
    assert win.height() + extra_h <= avail.height()


@pytest.mark.parametrize("state", ["install", "mtran"])
def test_translation_status_fits_in_narrow_preview(win, monkeypatch, tmp_path, state):
    """既定の幅（右側 333。説明の欄は幅 147）で説明の欄が狭くても、翻訳の状態の文とボタンが重ならず、ボタンの文字も切れない。"""
    from mybeatsaberstats import tooltips

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(tooltips, "_language", "ja")
    win._on_default_layout()
    # 実画面（150%）の既定の幅で測った説明の欄の幅。テスト環境はフォントが違い、右側をここまで狭められない
    win._preview_text_col.setMaximumWidth(147)
    QTest.qWait(50)
    # 先に実行したテストがテーマを適用していると、右側がさらに狭くなる（134）。147 以下で確かめる
    assert win._preview_text_col.width() <= 147
    if state == "install":
        win._mtran_settings = pv.mtran.MTranSettings(backend=pv.mtran.TINYHONYAKUROUTER_BACKEND)
        win._set_mtran_status(pv.tinyhonyakurouter_client.NOT_RUNNING, failed=True)
    else:
        win._set_mtran_status(
            "MTran の翻訳に失敗しました: Connection refused (http://127.0.0.1:9/translate) "
            "サーバーが起動しているか設定を確認してください",
            failed=True,
        )
    QTest.qWait(50)
    col = win._preview_text_col
    meta, label, buttons = win._preview_meta_text, win._mtran_status_label, win._mtran_status_buttons
    install, settings = win._btn_mtran_retry, win._btn_mtran_settings
    if state == "install":
        assert install.text() == "自動翻訳(THR)を導入"
        # 横に並べると入らない幅（この確認が狭い幅で行われていること）
        assert col.width() < install.sizeHint().width() + settings.sizeHint().width()
    for b in (install, settings):
        assert b.width() >= b.sizeHint().width()
        assert b.geometry().right() < buttons.width()
    assert not install.geometry().intersects(settings.geometry())
    assert meta.height() >= meta.minimumHeight()
    assert meta.geometry().bottom() < label.geometry().top()
    assert label.geometry().bottom() < buttons.geometry().top()
    assert buttons.geometry().bottom() <= col.height()
    # 状態の文が折り返しに必要な高さを持ち、下の行が欠けていない
    assert label.height() >= label.heightForWidth(label.width())
