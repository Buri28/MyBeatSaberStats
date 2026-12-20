"""スナップショット取得の進捗ダイアログの大きさと警告の表示のテスト。"""
import pytest
from PySide6.QtWidgets import QApplication, QProgressBar, QPushButton

from mybeatsaberstats import snapshot_progress_dialog as spd
from mybeatsaberstats.tooltips import apply_tooltip_language

pytestmark = pytest.mark.usefixtures("release_qt_dialogs")

MESSAGE = "Fetching ScoreSaber PPv3 player scores (page 12/57)..."
SHORT = "ScoreSaber PPv3 player scores could not be fetched to the end."
LONG = ("ScoreSaber PPv3 player scores: page 1 could not be fetched (" + "cause of the failure " * 7 + "); "
        "using existing cache for this snapshot; the next snapshot will refetch all pages.")


@pytest.fixture(params=["en", "ja"])
def dialog(request):
    app = QApplication.instance() or QApplication([])
    apply_tooltip_language(request.param)
    dlg = spd.SnapshotProgressDialog("title")
    dlg.show()
    # ほかのテストが残したタイマーを動かさないよう、このダイアログのイベントだけを処理する
    app.sendPostedEvents(dlg)
    yield dlg
    dlg.close()
    dlg.deleteLater()
    apply_tooltip_language("en")


def check_visible(dlg):
    QApplication.sendPostedEvents(dlg)
    label, bar, button = dlg._label, dlg.findChild(QProgressBar), dlg.findChild(QPushButton)
    assert dlg.width() >= spd.MIN_WIDTH
    assert label.height() >= label.heightForWidth(label.width())
    assert label.geometry().bottom() < bar.y() and bar.geometry().bottom() < button.y()


def test_height_follows_the_text(dialog):
    dialog.show_message(MESSAGE)
    check_visible(dialog)
    plain = dialog.height()
    dialog.show_message("A long message that is not translated and needs two lines in the dialog " + "x " * 10)
    check_visible(dialog)
    assert abs(dialog.height() - plain) <= 2  # 1 行と 2 行の文では高さを変えない
    assert dialog.add_warning(LONG) and not dialog.add_warning(LONG) and not dialog.add_warning("")
    dialog.show_message(MESSAGE)
    check_visible(dialog)
    tall = dialog.height()
    assert dialog._line_count(dialog._warning_html()) <= spd.MAX_WARNING_LINES + 1
    assert "…" in dialog._label.text() and len(dialog._label.toolTip()) > 200
    for i in range(6):
        dialog.add_warning(f"{i} {SHORT}")
        check_visible(dialog)
        assert dialog.height() <= tall
    assert f"5 {SHORT}" in dialog._label.text() and "7" in dialog._label.text()
    dialog.resize(900, dialog.height())
    check_visible(dialog)
    dialog.resize(spd.MIN_WIDTH, dialog.height())
    check_visible(dialog)
    dialog.show_cancelling()
    check_visible(dialog)
    assert dialog.height() <= plain + 2
    dialog.show_message(MESSAGE)
    dialog.add_warning("late warning")
    assert "Cancelling" in dialog._label.text() or "キャンセル中" in dialog._label.text()
    assert not dialog.findChild(QPushButton).isEnabled()
