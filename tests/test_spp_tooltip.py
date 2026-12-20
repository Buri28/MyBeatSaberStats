"""SPP を表示する箇所のツールチップ（共通の文言・言語の切り替え・既存の内容の保持）の確認。"""
import gc
from contextlib import ExitStack

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QHelpEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QToolTip
from shiboken6 import isValid

from mybeatsaberstats import display_settings as ds
from mybeatsaberstats import player_app as pa
from mybeatsaberstats import snapshot_view as sv
from mybeatsaberstats.tooltips import SPP_TOOLTIP, apply_tooltip_language
from test_player_pp import snapshot
from test_snapshot_graph_metrics import SnapshotGraphDialog, _snap, _stat, isolated_graph_settings  # noqa: F401
from test_top_compare_pp import app, isolate_ui  # noqa: F401

pytestmark = pytest.mark.usefixtures("release_qt_dialogs")

EN, JA = SPP_TOOLTIP


@pytest.fixture(autouse=True)
def _restore_language():
    apply_tooltip_language("en")
    yield
    apply_tooltip_language("en")


def _spp_headers(*tables):
    """見出しに SPP を含む列のツールチップと、それ以外の列に説明が付いていないことの確認。"""
    tips = []
    for table in tables:
        for col in range(table.columnCount()):
            item = table.horizontalHeaderItem(col)
            if "SPP" in item.text():
                tips.append(item.toolTip())
            else:
                assert item.toolTip() not in SPP_TOOLTIP, item.text()
    return tips


def test_texts():
    assert JA == "該当する★の譜面だけで換算した PP"
    assert EN and EN != JA


def test_stats_and_compare(app, tmp_path):
    snap = snapshot(star_stats=[_stat(10)], beatleader_star_stats=[_stat(10)])
    snap.save(tmp_path / "snapshots/one.json")
    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        window = pa.PlayerWindow()
        dialog = sv.SnapshotCompareDialog(initial_steam_id=snap.steam_id)
        try:
            for language, text in (("ja", JA), ("en", EN)):
                gc.collect()
                apply_tooltip_language(language)
                assert _spp_headers(window.star_table, window.bl_star_table) == [text] * 2
                # 表の更新で見出しの文字を書き換えた後も残る
                dialog._update_view2()
                assert _spp_headers(dialog.ss_star_table, dialog.bl_star_table) == [text] * 6
                assert dialog.chk_col_starpp.toolTip() == text
            assert dialog.ss_star_table.horizontalHeaderItem(0).toolTip()  # サービス名の既存のツールチップ
            assert dialog.chk_col_pp.toolTip() == ""
        finally:
            app.processEvents()
            for widget in (dialog, window):
                widget.close()
                widget.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_language_change_after_window_is_deleted(app, tmp_path):
    """画面を破棄した後に言語を切り替えても、消えた見出しの項目に触れない（異常終了しない）。"""
    snap = snapshot(star_stats=[_stat(10)], beatleader_star_stats=[_stat(10)])
    snap.save(tmp_path / "snapshots/one.json")
    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        dialog = sv.SnapshotCompareDialog(initial_steam_id=snap.steam_id)
        table = dialog.ss_star_table  # 表の参照だけが残る場合
        dialog.close()
        dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert not isValid(table)
        apply_tooltip_language("ja")
        apply_tooltip_language("en")


def test_display_settings(app):
    apply_tooltip_language("ja")
    dialog = ds.DisplaySettingsDialog()
    try:
        assert {k for k, chk in dialog._checks.items() if chk.toolTip()} == {"star.spp"}
        assert dialog._checks["star.spp"].toolTip() == JA
    finally:
        dialog.deleteLater()


def test_graph(app, isolated_graph_settings, monkeypatch):  # noqa: F811
    apply_tooltip_language("ja")
    snaps = [
        _snap("2026-12-18T00:00:00Z", star_stats=[_stat(10)], beatleader_star_stats=[_stat(10)]),
        _snap("2026-12-21T00:00:00Z", scoresaber_v3_pp=1.0, scoresaber_v3_star_stats=[_stat(10)],
              beatleader_star_stats=[_stat(10)]),
    ]
    dialog = SnapshotGraphDialog(None, snaps)
    shown = []
    monkeypatch.setattr(QToolTip, "showText", lambda _pos, text, *_a: shown.append(text))

    def hover(chart):
        shown.clear()
        pos = QPointF(60, 60)
        QApplication.sendEvent(chart, QMouseEvent(
            QEvent.Type.MouseMove, pos, pos, Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier))
        return list(shown)

    try:
        widget = dialog._graph_widgets()[0]
        combo, chart = widget.metric_combo, widget.chart
        for i in range(combo.count()):
            expected = JA if combo.itemText(i).endswith(" SPP") else None
            assert combo.itemData(i, Qt.ItemDataRole.ToolTipRole) == expected, combo.itemText(i)
        for key in ("star_ss_10_spp", "legacy_star_ss_10_spp", "star_bl_10_spp"):
            combo.setCurrentIndex(combo.findData(key))
            assert combo.currentData() == key
            assert (combo.toolTip(), chart.toolTip()) == (JA, JA)

        combo.setCurrentIndex(combo.findData("star_ss_10_spp"))
        chart.grab()
        (text,) = hover(chart)
        point, note = text.split("\n")
        assert "PPv" in point and "8,000.00" in point and note == JA
        # 点の情報を表示中は、説明だけのツールチップで置き換えない
        event = QHelpEvent(QEvent.Type.ToolTip, QPoint(60, 60), QPoint(60, 60))
        shown.clear()
        assert chart.event(event) and shown == []

        combo.setCurrentIndex(combo.findData("star_ss_10_pp"))
        assert (combo.toolTip(), chart.toolTip()) == ("", "")
        chart.grab()
        (text,) = hover(chart)
        assert "\n" not in text and "PPv" in text
    finally:
        dialog.deleteLater()
