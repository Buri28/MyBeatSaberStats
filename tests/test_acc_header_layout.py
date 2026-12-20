from contextlib import ExitStack
from PySide6.QtTest import QTest
from PySide6.QtGui import QTextDocument
from test_top_compare_pp import app, isolate_ui, pa
from test_skill_resize import prepare_data
from mybeatsaberstats import theme


def test_crystal_header_masks_splitter(app, tmp_path):
    prepare_data(tmp_path)
    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        stack.callback(theme.set_theme_mode, theme.current_theme_mode(), app, persist=False)
        w = pa.PlayerWindow()
        stack.callback(w.close)
        w.show()
        splitter = w._bottom_h_splitter
        container = w._bottom_container
        for mode in ("crystal", "crystal_dark"):
            theme.set_theme_mode(mode, app, persist=False)
            w._sync_ui_after_theme_change()
            w.resize(1211, 770)
            QTest.qWait(150)
            splitter.moveSplitter(578, 1)
            QTest.qWait(100)
            handle = splitter.handle(1)
            overlap = w._acc_header.geometry().intersected(handle.geometry().translated(splitter.pos()))
            assert not overlap.isEmpty()
            # 境界を数字の下から移動しても、見出しの画素は変化しない。
            area = overlap.translated(container.mapTo(w, container.rect().topLeft())).adjusted(0, 1, 0, -1)
            first = w.grab(area).toImage()
            splitter.moveSplitter(630, 1)
            QTest.qWait(100)
            assert not overlap.intersects(handle.geometry().translated(splitter.pos()))
            assert w.grab(area).toImage() == first


def test_header_fits_saved_data_and_tracks_splitter(app, tmp_path):
    prepare_data(tmp_path)
    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        w = pa.PlayerWindow()
        try:
            w.show()
            for width, height in ((1211, 770), (1300, 850)):
                w.resize(width, height)
                QTest.qWait(150)
                assert '145/267' in w._acc_rl_xp_label.text()
                doc = QTextDocument()
                doc.setDefaultFont(w._acc_rl_xp_label.font())
                doc.setDocumentMargin(0)
                doc.setHtml(w._acc_rl_xp_label.text())
                doc.setTextWidth(-1)
                assert doc.idealWidth() + 4 <= w._acc_rl_xp_label.width()
                header = w._acc_header.geometry()
                skill = w._acc_header_limit.mapTo(w._bottom_container, w._acc_header_limit.rect().topLeft())
                button = w._btn_rl_unplayed.mapTo(w._bottom_container, w._btn_rl_unplayed.rect().topLeft())
                assert header.right() < skill.x()
                assert header.bottom() < button.y()
                assert abs(button.y() - (w.bl_pp_table.mapTo(w._bottom_container, w.bl_pp_table.rect().topLeft()).y() + w.bl_pp_table.frameWidth())) <= 1
            w._bottom_h_splitter.moveSplitter(600, 1)
            QTest.qWait(100)
            assert w._acc_header.geometry().right() < w._acc_header_limit.mapTo(w._bottom_container, w._acc_header_limit.rect().topLeft()).x()
        finally:
            w.close()
