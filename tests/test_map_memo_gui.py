"""Playlist / Maps 画面の Memo 列の確認（設定・画面の保存値・メモはすべてテスト用。通信もしない）。"""
from __future__ import annotations

import json

import pytest
from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QMessageBox, QPlainTextEdit, QStyleOptionHeader

from mybeatsaberstats import playlist_view as pv
from mybeatsaberstats.playlist import map_memo as mm
from mybeatsaberstats.tooltips import apply_tooltip_language


def h(i: int) -> str:
    return f"{i:040X}"


def entry(i: int, diff: str = "ExpertPlus", song_hash: str | None = None) -> pv.MapEntry:
    return pv.MapEntry(
        song_name=f"Song {i:03}", song_author="Artist", mapper="Mapper",
        song_hash=h(i) if song_hash is None else song_hash,
        difficulty=diff, mode="Standard", stars=5.0, max_pp=0, player_pp=0, cleared=False, nf_clear=False,
        player_acc=0, player_rank=0, leaderboard_id=str(i), source="scoresaber",
    )


@pytest.fixture
def win(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    bs = tmp_path / "bs"
    (bs / "UserData" / "MapMemo").mkdir(parents=True)
    monkeypatch.setattr(pv, "load_beatsaber_dir", lambda: str(bs))
    monkeypatch.setattr(pv, "has_saved_playlist_window_state", lambda: False)
    monkeypatch.setattr(pv, "load_playlist_window_payload", lambda: {})
    monkeypatch.setattr(pv, "save_playlist_window_payload", lambda payload: None)
    monkeypatch.setattr(pv, "load_playlist_batch_configs", lambda: [])
    for name in ("_queue_beatsaver_cache_entries", "_start_preview_load", "_update_preview_from_selection"):
        if hasattr(pv.PlaylistWindow, name):
            monkeypatch.setattr(pv.PlaylistWindow, name, lambda self, *a, **k: None)
    w = pv.PlaylistWindow()
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    w.memo_dir = bs / "UserData" / "MapMemo"
    w.bs = bs
    w.show()
    QTest.qWait(50)
    yield w
    w.close()
    w.deleteLater()
    app.processEvents()


def put(win, i, memo, **extra):
    path = win.memo_dir / f"{h(i)}(x).json"
    path.write_text(json.dumps({"memo": memo, **extra}), encoding="utf-8")
    return path


def fill(win, entries, maps=False):
    win._source_tabs.setCurrentIndex(win._source_tab_maps_idx if maps else 0)
    win._all_entries = list(entries)
    win._filtered = list(entries)
    win._sync_active_table_state()
    win._refresh_table(win._filtered)
    QTest.qWait(100)


def button(table, row):
    container = table.cellWidget(row, pv._COL_MEMO)
    return container.findChild(pv._MemoButton) if container else None


def rows_of(table, song_hash):
    return [r for r in range(table.rowCount())
            if table.item(r, pv._COL_SONG).data(Qt.ItemDataRole.UserRole).song_hash == song_hash]


def test_columns_are_consistent():
    cols = {k: v for k, v in vars(pv).items() if k.startswith("_COL_") and isinstance(v, int) and k != "_COL_COUNT"}
    assert sorted([*cols.values(), *range(pv._STATS_START, pv._COL_COUNT)]) == list(range(pv._COL_COUNT)) and len(pv._COL_LABELS) == pv._COL_COUNT
    assert pv._COL_MEMO == pv._COL_SONG + 1 and pv._COL_LABELS[pv._COL_MEMO] == "Memo"
    assert len(pv.PlaylistWindow._DEFAULT_SNAPSHOT_COLUMN_WIDTHS) == pv._COL_COUNT
    assert len(pv.PlaylistWindow._DEFAULT_MAPS_COLUMN_WIDTHS) == pv._STATS_START  # 保存済みスコアの列は作成時に幅を決める


def test_old_widths_are_kept(win):
    old = list(range(50, 92))
    assert len(old) == 42
    for table in (win._snapshot_table, win._maps_table):
        for col in range(pv._COL_COUNT):
            table.setColumnHidden(col, False)
        win._apply_column_widths(table, old)
        new = win._column_widths(table)
        assert new[:3] == old[:3] and new[3] == pv._BUTTON_COLUMN_WIDTH and new[4:42] == old[3:41]
        win._apply_column_widths(table, [33] * 43)
        assert win._column_widths(table)[:42] == [33] * 42
        win._apply_column_widths(table, [77] * 41)  # 列数の違う保存値は使わない
        assert win._column_widths(table)[:42] == [33] * 42


def test_memo_width_matches_dl(win):
    button_cols = (pv._COL_MEMO, pv._COL_ONECLICK, pv._COL_DELETE)
    for table in (win._snapshot_table, win._maps_table):
        for col in button_cols:
            table.setColumnHidden(col, False)
        assert {table.columnWidth(c) for c in button_cols} == {46}
        table.setColumnWidth(pv._COL_MEMO, 60)
    win._on_default_layout()
    for table in (win._snapshot_table, win._maps_table):
        assert {table.columnWidth(c) for c in button_cols} == {46}
    fresh = win._create_playlist_table()
    assert {fresh.columnWidth(c) for c in button_cols} == {46}
    fresh.deleteLater()


@pytest.mark.parametrize("maps", [False, True])
def test_reweight_badge_preserves_memo_and_width(win, tmp_path, monkeypatch, maps):
    from mybeatsaberstats.ss_reweight_history import HISTORY_FILE_NAME
    monkeypatch.setattr(pv, "_CACHE_DIR", tmp_path)
    put(win, 1, "Practice")
    other = entry(1)
    other.mode = "OneSaber"
    fill(win, [entry(1), entry(2), other, entry(3)], maps=maps)
    table = win._table
    buttons = [button(table, i) for i in range(4)]
    previous = [b.icon().cacheKey() for b in buttons]
    path = tmp_path / HISTORY_FILE_NAME
    changes = {"Standard": {"Hard": [["2026-12-13", 7.2, 8.09]]}}
    path.write_text(json.dumps({"charts": {h(1): changes, h(2): changes,
                                           h(3): {"Standard": {"Hard": [["bad"]]}}}}))
    win._refresh_memo_index()
    assert table.columnWidth(pv._COL_MEMO) == 46
    for b, old in zip(buttons, previous):
        marked = b.entry.mode == "Standard" and b.entry.song_hash in (h(1), h(2))
        assert b.width() == 34
        assert (b.icon().cacheKey() != old) == marked
        assert ("H ⭐7.20(v2.9)→⭐8.09" in b.toolTip()) == marked
        assert b.view[0] == (b.entry.song_hash == h(1))
        assert ("Practice" in b.toolTip()) == b.view[0]
    put(win, 1, pv.reweight_lines({"Hard": ["⭐7.20(v2.9)", "⭐8.09"]}))
    win._refresh_memo_index()
    saved = next(b for b in buttons if b.entry.song_hash == h(1) and b.entry.mode == "Standard")
    assert "8.09" in saved.toolTip() and "[Reweight history]" not in saved.toolTip()
    assert saved.icon().cacheKey() == pv._memo_icon(True, pv.is_dark(), True).cacheKey()
    path.unlink()
    win._refresh_memo_index()
    assert [b.icon().cacheKey() for b in buttons] == previous


def test_reweight_history_without_ppv29_reweight_and_setting(win, tmp_path, monkeypatch):
    from mybeatsaberstats import ss_reweight_history as history
    monkeypatch.setattr(pv, "_CACHE_DIR", tmp_path)
    for folder, stars in ((tmp_path, 9.28), (tmp_path / "scoresaber_r2", 9.21)):
        folder.mkdir(exist_ok=True)
        board = {"songHash": h(1), "stars": stars, "ranked": True,
                 "difficulty": {"difficulty": 9, "gameMode": "SoloStandard"}}
        (folder / "scoresaber_ranked_maps.json").write_text(json.dumps({"leaderboards": {"1": board}}))
    fill(win, [entry(1)])
    win._refresh_memo_index()
    b = button(win._table, 0)
    assert "E+⭐9.28(v2.9)→⭐9.21(v3)" in b.toolTip()
    # 見出しはメモの本文と見分けられるように括弧で囲む
    from mybeatsaberstats.tooltips import apply_tooltip_language
    from mybeatsaberstats import tooltips
    before = tooltips._language
    try:
        for code, heading in (("ja", "【リウェイト履歴】"), ("en", "[Reweight history]")):
            apply_tooltip_language(code)
            assert f"{heading}\n" in b.toolTip()
    finally:
        apply_tooltip_language(before)
    # PPv2.9 のリウェイトが無くても、v3 だけの変化があれば★と矢印（9.28→9.21 は下がり）を付ける
    assert b.icon().cacheKey() == pv._memo_icon(False, pv.is_dark(), True, -1).cacheKey()
    win._preview_entry = entry(1)
    win._update_preview_reweights()
    assert not win._preview_reweights.isHidden()
    history.save_show(False)
    assert "⭐" not in b.toolTip() and win._preview_reweights.isHidden()
    history.save_show(True)
    assert "⭐9.21(v3)" in b.toolTip() and not win._preview_reweights.isHidden()


def test_reweight_history_lists_marked_and_unmarked_difficulties(win, tmp_path, monkeypatch):
    """★マークの対象（PPv2.9 のリウェイト）と v2.9→v3 だけの難易度が混在しても、全難易度を並べる。"""
    from mybeatsaberstats.ss_reweight_history import HISTORY_FILE_NAME
    monkeypatch.setattr(pv, "_CACHE_DIR", tmp_path)
    for folder, stars in ((tmp_path, (3.65, 4.16, 4.13, 5.18)), (tmp_path / "scoresaber_r2", (1.76, 2.79, 2.84, 4.50))):
        folder.mkdir(exist_ok=True)
        boards = {f"{n}-{code}": {"songHash": h(n), "stars": star, "ranked": True,
                                  "difficulty": {"difficulty": code, "gameMode": "SoloStandard"}}
                  for n in (1, 2) for code, star in zip((1, 3, 5, 7), stars)}
        (folder / "scoresaber_ranked_maps.json").write_text(json.dumps({"leaderboards": boards}))
    charts = {h(1): {"Standard": {"Easy": [["2026-12-13", 2.95, 3.65]], "Normal": [["2026-12-13", 3.81, 4.16]],
                                  "Expert": [["2026-12-13", 5.70, 5.18]]}}}
    (tmp_path / HISTORY_FILE_NAME).write_text(json.dumps({"charts": charts}))
    fill(win, [entry(1), entry(2)])
    win._refresh_memo_index()
    expected = {
        h(1): ["Es⭐2.95(v2.9)→⭐3.65→⭐1.76(v3)", "N ⭐3.81(v2.9)→⭐4.16→⭐2.79(v3)",
               "H ⭐4.13(v2.9)→⭐2.84(v3)", "Ex⭐5.70(v2.9)→⭐5.18→⭐4.50(v3)"],
        h(2): ["Es⭐3.65(v2.9)→⭐1.76(v3)", "N ⭐4.16(v2.9)→⭐2.79(v3)",
               "H ⭐4.13(v2.9)→⭐2.84(v3)", "Ex⭐5.18(v2.9)→⭐4.50(v3)"],
    }
    for b in (button(win._table, i) for i in range(2)):
        lines = expected[b.entry.song_hash]
        assert "\n".join(lines) in b.toolTip()
        # PPv2.9 のリウェイトが無い譜面にも★を付ける。entry の難易度は Expert+ で、どちらの履歴にも無いので矢印は無い
        assert b.icon().cacheKey() == pv._memo_icon(False, pv.is_dark(), True).cacheKey()
        win._preview_entry = b.entry
        win._update_preview_reweights()
        texts = [x.text().replace(" →\u00a0", "→") for x in win._preview_reweights._labels]
        assert [a + b for a, b in zip(texts[::2], texts[1::2])] == lines
        # メモへの挿入でも全難易度が入る。以前の空白なしで挿入した行も、ツールチップで重複させない
        history = pv.reweight_history(tmp_path, b.entry.song_hash, "Standard")
        text = pv.reweight_lines(history)
        assert len(text.splitlines()) == 4 and "H </color>⭐4.13" in text
        assert all(pv.in_memo(text, *row) for row in history.items())
        assert all(pv.in_memo(text.replace(" </color>", "</color>"), *row) for row in history.items())


def test_reweight_history_bolds_the_rows_difficulty(win, tmp_path, monkeypatch):
    """太字にするのは、ペンアイコンがある行の譜面の難易度の 1 行だけ。"""
    from mybeatsaberstats.ss_reweight_history import HISTORY_FILE_NAME
    monkeypatch.setattr(pv, "_CACHE_DIR", tmp_path)
    changes = {name: [["2026-12-13", 7.2, 8.09]] for name in ("Easy", "Hard", "Expert+")}
    (tmp_path / HISTORY_FILE_NAME).write_text(json.dumps({"charts": {h(1): {"Standard": changes}}}))
    put(win, 1, "<b>memo</b>")
    fill(win, [entry(1, "Hard"), entry(1, "ExpertPlus"), entry(1, "Expert")])
    win._refresh_memo_index()
    row = "{}⭐7.20(v2.9)→⭐8.09".format
    buttons = {b.entry.difficulty: b for b in (button(win._table, i) for i in range(3))}
    for difficulty, bold in (("Hard", "H "), ("ExpertPlus", "E+"), ("Expert", None)):
        tip = buttons[difficulty].toolTip()
        for name in ("Es", "H ", "E+"):
            assert (f"<b>{row(name)}</b>" in tip) == (name == bold)
            assert row(name) in tip
    # 難易度だけが違っても、描き直しの比較値は別になる
    hard = buttons["Hard"]
    before = hard.view
    hard.entry = entry(1, "Easy")
    win._update_memo_button(hard)
    assert hard.view != before and f"<b>{row('Es')}</b>" in hard.toolTip()
    # 本文に挿入済みの行は履歴から省き、ほかの行は太字にしない
    put(win, 1, pv.reweight_lines({"Easy": ["⭐7.20(v2.9)", "⭐8.09"]}))
    win._refresh_memo_index()
    assert row("Es") not in hard.toolTip().split("[Reweight history]")[1]
    assert "<b>" not in hard.toolTip().split("[Reweight history]")[1]


def test_sort_arrow_avoids_memo_text(win):
    header = win._snapshot_table.horizontalHeader()
    style = pv._SwapSortArrowStyle()
    text = header.fontMetrics().horizontalAdvance("Memo")
    for width, moved in ((text + 12, 7), (text + 26, 0)):
        win._snapshot_table.setColumnWidth(pv._COL_MEMO, width)
        # 通常の描画と、ドラッグ中の像（原点が 0）。実画面で測った矢印の位置は、列の右端から 20px・幅 12
        for left in (header.sectionViewportPosition(pv._COL_MEMO), 0):
            option = QStyleOptionHeader()
            option.section = pv._COL_MEMO
            option.rect = QRect(left + width - 20, 5, 12, 11)
            assert style._arrow_rect(option, header) == option.rect.translated(moved, 0)
            option.section = pv._COL_ONECLICK
            assert style._arrow_rect(option, header) == option.rect


def saved_widths(memo):
    widths = list(range(50, 50 + pv._COL_COUNT))
    widths[pv._COL_COVER] = 34
    widths[pv._COL_MEMO] = memo
    return widths


@pytest.mark.parametrize("snapshot, maps, rev, expected", [
    (60, 60, False, (46, 46)),  # 以前の既定幅のまま
    (72, 60, False, (72, 46)),  # 片方だけユーザーが変えた
    (60, 60, True, (60, 60)),   # 移した後にユーザーが 60 にした
])
def test_saved_memo_width(win, monkeypatch, snapshot, maps, rev, expected):
    payload = {"snapshot_column_widths": saved_widths(snapshot), "maps_column_widths": saved_widths(maps)}
    if rev:
        payload["column_widths_rev"] = pv._COLUMN_WIDTHS_REV
    stored = {}
    monkeypatch.setattr(pv, "load_playlist_window_payload", lambda: json.loads(json.dumps(payload)))
    monkeypatch.setattr(pv, "save_playlist_window_payload", stored.update)
    tables = (win._snapshot_table, win._maps_table)
    for table in tables:
        for col in range(pv._COL_COUNT):
            table.setColumnHidden(col, False)
    win._load_window_state()
    for table, memo in zip(tables, expected):
        # 最後の列は余った幅まで伸びるので比べない
        assert win._column_widths(table)[:-1] == saved_widths(memo)[:-1]
    win._save_window_state()
    assert stored["column_widths_rev"] == pv._COLUMN_WIDTHS_REV
    assert (stored["snapshot_column_widths"][pv._COL_MEMO], stored["maps_column_widths"][pv._COL_MEMO]) == expected


def test_button_states(win):
    put(win, 1, "<b>bold</b> & line1\nline2")
    put(win, 2, "", autoCreateEmptyMemo=True)
    put(win, 4, "a"); (win.memo_dir / f"{h(4).lower()}(y).json").write_text("{}")
    (win.memo_dir / f"{h(5)}(x).json").write_text("{broken")
    fill(win, [entry(1), entry(2), entry(3), entry(4), entry(5), entry(6, song_hash="bad")])
    t = win._snapshot_table
    views = {}
    for r in range(t.rowCount()):
        b = button(t, r)
        views[b.entry.song_name] = (b.view[0], b.isEnabled(), b.toolTip())
    assert not t.isColumnHidden(pv._COL_MEMO)
    has, on, tip = views["Song 001"]
    assert has and on and "<b>bold</b> &amp; line1<br>line2" in tip and "&lt;b&gt;" not in tip
    assert views["Song 002"][:2] == (False, True) and views["Song 003"][:2] == (False, True)
    assert views["Song 004"][:2] == (True, True) and "2 memo files" in views["Song 004"][2]
    assert views["Song 005"][:2] == (True, True) and "not a valid memo" in views["Song 005"][2]
    assert views["Song 006"][:2] == (False, False) and "hash" in views["Song 006"][2]


def test_folder_unset_then_set(win, monkeypatch):
    monkeypatch.setattr(pv, "load_beatsaber_dir", lambda: "")
    fill(win, [entry(1)])
    b = button(win._snapshot_table, 0)
    assert not b.isEnabled() and "folder not set" in b.toolTip()
    put(win, 1, "x")
    monkeypatch.setattr(pv, "load_beatsaber_dir", lambda: str(win.bs))
    win._refresh_memo_index()
    assert b.isEnabled() and b.view[0]


def drive(win, action):
    """モーダルのダイアログが開いたら action(dialog) を呼ぶ。"""
    def run():
        action(QApplication.activeModalWidget())
    QTimer.singleShot(50, run)


def save(dialog):
    dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save).click()


def test_create_update_delete_refreshes_both_tabs(win):
    shared = [entry(1, "ExpertPlus"), entry(1, "Expert"), entry(2)]
    fill(win, shared, maps=True)
    fill(win, shared)
    tables = (win._snapshot_table, win._maps_table)

    def states():
        return {button(t, r).view[0] for t in tables for r in rows_of(t, h(1))}

    def type_and_save(text):
        def act(dlg):
            dlg.findChild(QPlainTextEdit).setPlainText(text)
            save(dlg)
        drive(win, act)
        button(win._snapshot_table, rows_of(win._snapshot_table, h(1))[0]).click()
        QTest.qWait(30)

    assert states() == {False}
    type_and_save("hello <x>")
    path = win.memo_dir / f"{h(1)}(Song 001 - Mapper).json"
    assert json.loads(path.read_text("utf-8-sig"))["memo"] == "hello ⟨x⟩" and states() == {True}
    type_and_save("second")
    assert json.loads(path.read_text("utf-8-sig"))["memo"] == "second"
    type_and_save(" \n ")
    assert not path.exists() and states() == {False}


def test_conflict_no_keeps_input_then_yes(win):
    path = put(win, 1, "old", extra=1)
    dialog = pv._MemoEditDialog(win.memo_dir, mm.SongInfo(h(1), "s"), mm.load_memo(win.memo_dir, h(1)), win)
    editor = dialog.findChild(QPlainTextEdit)
    editor.setPlainText("mine")
    put(win, 1, "game", extra=2)
    drive(win, lambda box: (box.textFormat() == Qt.TextFormat.PlainText) and
          box.button(QMessageBox.StandardButton.No).click())
    dialog._save()
    assert dialog.result() == 0 and editor.toPlainText() == "mine" and json.loads(path.read_text())["memo"] == "game"
    drive(win, lambda box: box.button(QMessageBox.StandardButton.Yes).click())
    dialog._save()
    assert dialog.result() == 1 and json.loads(path.read_text())["memo"] == "mine"
    assert json.loads(path.read_text())["extra"] == 2


def test_write_failure_keeps_dialog(win, monkeypatch):
    dialog = pv._MemoEditDialog(win.memo_dir, mm.SongInfo(h(1), "s"), mm.MemoState(mm.STATUS_NONE), win)
    editor = dialog.findChild(QPlainTextEdit)
    editor.setPlainText("mine")
    real = mm._publish_file
    monkeypatch.setattr(mm, "_publish_file", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    texts = []
    drive(win, lambda box: (texts.append(box.text()), box.accept()))
    dialog._save()
    assert "disk full" in texts[0] and dialog.result() == 0 and editor.toPlainText() == "mine"
    assert list(win.memo_dir.iterdir()) == []
    monkeypatch.setattr(mm, "_publish_file", real)
    dialog._save()
    assert dialog.result() == 1 and len(list(win.memo_dir.iterdir())) == 1


def test_warning_over_five_lines(win):
    dialog = pv._MemoEditDialog(win.memo_dir, mm.SongInfo(h(1), "s"), mm.MemoState(mm.STATUS_NONE), win)
    editor = dialog.findChild(QPlainTextEdit)
    editor.setPlainText("1\n2\n3\n4\n5")
    assert dialog._warning.isHidden()
    editor.setPlainText("1\n2\n3\n4\n5\n6")
    assert not dialog._warning.isHidden() and "6 lines" in dialog._warning.text()
    dialog._save()
    assert mm.load_memo(win.memo_dir, h(1)).text == "1\n2\n3\n4\n5\n6"


def test_editor_special_characters_round_trip(win):
    text = "a b\r\nc<br>d"
    put(win, 1, text)
    state = mm.load_memo(win.memo_dir, h(1))
    dialog = pv._MemoEditDialog(win.memo_dir, mm.SongInfo(h(1), "s"), state, win)
    editor = dialog.findChild(QPlainTextEdit)
    editor.insertPlainText("<z>")  # カーソルは末尾
    dialog._save()
    assert mm.load_memo(win.memo_dir, h(1)).text == "a b\nc<br>d⟨z⟩"


def test_lazy_read_sort_and_scroll(win, monkeypatch):
    for i in range(400):
        put(win, i, f"m{i}")
    reads = []
    real = mm.load_files
    monkeypatch.setattr(mm, "load_files", lambda fs: reads.append(1) or real(fs))
    scans = []
    real_scan = mm.scan_memo_dir
    monkeypatch.setattr(mm, "scan_memo_dir", lambda p: scans.append(1) or real_scan(p))
    fill(win, [entry(i) for i in range(400)])
    QTest.qWait(200)
    assert len(reads) < 120 and len(scans) < 5
    t = win._snapshot_table

    def visible_ok():
        top, bottom = t.rowAt(0), t.rowAt(t.viewport().height() - 1)
        bottom = t.rowCount() - 1 if bottom < 0 else bottom
        for r in range(top, bottom + 1):
            b = button(t, r)
            assert b is not None and b.entry is t.item(r, pv._COL_SONG).data(Qt.ItemDataRole.UserRole)
            assert b.toolTip().find(f">m{int(b.entry.song_hash, 16)}<") > 0

    visible_ok()
    for order in (Qt.SortOrder.DescendingOrder, Qt.SortOrder.AscendingOrder):
        t.horizontalHeader().setSortIndicator(pv._COL_SONG, order)
        QTest.qWait(50)
        visible_ok()
    t.verticalScrollBar().setValue(t.verticalScrollBar().maximum() // 2)
    QTest.qWait(50)
    visible_ok()
    for act in (win._on_row_height_up, win._on_row_height_dn):
        act()
        QTest.qWait(200)
        visible_ok()


def click_memo(table):
    hdr = table.horizontalHeader()
    pos = pv.QPointF(hdr.sectionViewportPosition(pv._COL_MEMO) + 15, hdr.height() / 2).toPoint()
    QTest.mouseClick(hdr.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    QTest.qWait(30)


def ids(table):
    return [int(table.item(r, pv._COL_SONG).text()[5:]) for r in range(table.rowCount())]


def export_ids(win):
    return [int(e.song_name[5:]) for e in win._displayed_entries()]


def put_sorted_set(win):
    """1〜3 は日時あり（新しい順に 2, 3, 1）、4 重複、5 破損、6 空白、7 メモ無し、8 ハッシュ不正。"""
    put(win, 1, "a", updatedAt="2026-01-01T08:00:00+09:00")
    put(win, 2, "b", updatedAt="2026-01-01T00:00:00.0000002Z")
    put(win, 3, "c", updatedAt="2026-01-01T00:00:00.0000001Z")
    put(win, 4, "d")
    (win.memo_dir / f"{h(4)}(y).json").write_text('{"memo": "dd"}')
    (win.memo_dir / f"{h(5)}(x).json").write_text("{broken")
    put(win, 6, " \n ")
    return [entry(i) for i in (7, 5, 3, 1, 6, 4, 2)] + [entry(8, song_hash="bad")]


DESC = [2, 3, 1, 4, 5, 6, 7, 8]
ASC = [1, 3, 2, 4, 5, 6, 7, 8]


@pytest.mark.parametrize("maps", [False, True])
def test_memo_header_sorts(win, maps):
    fill(win, put_sorted_set(win), maps=maps)
    t = win._maps_table if maps else win._snapshot_table
    hdr = t.horizontalHeader()
    for first in (Qt.SortOrder.DescendingOrder, Qt.SortOrder.AscendingOrder):
        hdr.setSortIndicator(pv._COL_SONG, first)
        for _ in range(2):
            click_memo(t)
            assert ids(t) == export_ids(win) == DESC and win._current_tab_sort_mode() == "memo_desc"
            assert hdr.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder and win._sort_label.text() == "Memo ↓"
            click_memo(t)
            assert ids(t) == export_ids(win) == ASC and win._current_tab_sort_mode() == "memo_asc"
            assert hdr.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder and win._sort_label.text() == "Memo ↑"
    assert pv._sort_dir_from_mode("memo_desc") == "desc" and pv._sort_dir_from_mode("memo_asc") == "asc"


def test_memo_sort_uses_mtime_when_no_date(win):
    for i, sec, extra in ((1, 1767225600, {}), (2, 1767225602, {"updatedAt": "?"})):
        mm.os.utime(put(win, i, "x", **extra), (sec, sec))
    put(win, 3, "x", updatedAt="2026-01-01T00:00:01Z")
    fill(win, [entry(i) for i in (1, 2, 3)])
    click_memo(win._snapshot_table)
    assert ids(win._snapshot_table) == [2, 3, 1]


def test_memo_sort_click_while_rendering(win):
    for i in range(300):
        put(win, i, "x", updatedAt=f"2026-01-01T{i // 60:02}:{i % 60:02}:00Z")
    win._all_entries = [entry(i) for i in range(400)]
    win._filtered = list(win._all_entries)
    win._sync_active_table_state()
    win._refresh_table(win._filtered)
    assert win._table_render_active
    click_memo(win._snapshot_table)
    QTest.qWait(300)
    assert ids(win._snapshot_table) == list(range(299, -1, -1)) + list(range(300, 400))


def test_same_map_difficulties_match_export(win):
    put(win, 1, "x", updatedAt="2026-01-01T00:00:00Z")
    put(win, 2, "x", updatedAt="2026-01-02T00:00:00Z")
    fill(win, [entry(i, diff) for i in (1, 2, 3) for diff in ("Easy", "ExpertPlus", "Hard")])
    t = win._snapshot_table
    for before in (None, pv._COL_DIFF):  # 直前の並びによらず、Export と同じ順
        if before is not None:
            t.horizontalHeader().setSortIndicator(before, Qt.SortOrder.AscendingOrder)
        for _ in range(2):
            click_memo(t)
            shown = [t.item(r, pv._COL_SONG).data(Qt.ItemDataRole.UserRole) for r in range(9)]
            assert all(a is b for a, b in zip(shown, win._displayed_entries()))


def edit(win, table, i, text):
    def act(dlg):
        dlg.findChild(QPlainTextEdit).setPlainText(text)
        save(dlg)
    drive(win, act)
    button(table, rows_of(table, h(i))[0]).click()
    QTest.qWait(30)


def test_rows_stay_after_edit_until_next_sort(win):
    fill(win, put_sorted_set(win))
    t = win._snapshot_table
    click_memo(t)
    edit(win, t, 1, "newest")
    edit(win, t, 3, "")
    win._refresh_memo_index()
    QTest.qWait(50)
    assert ids(t) == export_ids(win) == DESC  # Export も画面の並びのまま
    click_memo(t)
    assert ids(t) == export_ids(win) == [2, 1, 4, 5, 3, 6, 7, 8]
    edit(win, t, 7, "brand new")
    assert ids(t) == export_ids(win) == [2, 1, 4, 5, 3, 6, 7, 8]
    win._apply_filter()
    QTest.qWait(50)
    assert ids(t) == export_ids(win) == [2, 1, 7, 4, 5, 3, 6, 8]


def test_sort_mode_round_trip_per_tab(win, monkeypatch):
    saved = {}
    monkeypatch.setattr(pv, "save_playlist_window_payload", lambda payload: saved.update(payload))
    es = put_sorted_set(win)
    fill(win, es, maps=True)
    click_memo(win._maps_table)
    click_memo(win._maps_table)
    fill(win, es)
    click_memo(win._snapshot_table)
    win._save_window_state()
    assert saved["snapshot_state"]["sort_mode"] == "memo_desc" and saved["maps_state"]["sort_mode"] == "memo_asc"
    assert len(saved["snapshot_column_widths"]) == len(saved["maps_column_widths"]) == pv._COL_COUNT
    state = json.loads(json.dumps(saved))
    monkeypatch.setattr(pv.PlaylistWindow, "_start_snapshot_service_refresh", lambda self: None)
    monkeypatch.setattr(pv, "_refresh_entries_from_cached_player_scores", lambda *a: set())
    monkeypatch.setattr(pv, "_enrich_entries_with_beatsaver_cache", lambda entries: entries)
    monkeypatch.setattr(pv, "_apply_beatsaver_meta", lambda *a: None)
    w = pv.PlaylistWindow()
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    w.show()
    w._restored_snapshot_state = state["snapshot_state"]
    w._restore_saved_snapshot_state()
    QTest.qWait(100)
    assert ids(w._snapshot_table) == DESC and w._sort_label.text() == "Memo ↓"
    assert w._current_sort_mode() == "memo_desc"
    state["maps_state"]["bs_min_rating"] = 0
    for e in state["maps_state"]["entries"]:
        e["player_pp"] = 90.0
    w.select_source_tab("maps")
    w._restored_maps_state = state["maps_state"]
    w._restore_saved_maps_state()
    QTest.qWait(100)
    assert ids(w._maps_table) == ASC and w._sort_label.text() == "Memo ↑" and w._current_sort_mode() == "memo_asc"
    w.select_source_tab("snapshot")
    QTest.qWait(50)
    assert ids(w._snapshot_table) == DESC and w._sort_label.text() == "Memo ↓"
    w.close()
    w.deleteLater()


def type_memo(win, text):
    win._memo_search_edit.setText(text)
    QTest.qWait(50)
    return sorted(ids(win._table))


@pytest.mark.parametrize("maps", [False, True])
def test_memo_search(win, maps):
    put(win, 1, "<color=red>Hard</color> Jump ⟨x⟩")
    put(win, 2, "jump only")
    put(win, 3, "hard")
    (win.memo_dir / f"{h(3)}(y).json").write_text('{"memo": "jump"}')
    put(win, 4, "zzz")
    (win.memo_dir / f"{h(4)}(y).json").write_text('{"memo": "jump hard"}')
    (win.memo_dir / f"{h(5)}(x).json").write_text('{"memo": "hard jump"')
    put(win, 6, "  ")
    fill(win, [entry(i) for i in range(1, 8)] + [entry(8, song_hash="bad")], maps=maps)
    win._rb_bs.setChecked(maps)
    for e in win._all_entries:
        e.player_pp = 90.0  # Maps の Rating の下限を通す
    assert type_memo(win, "JUMP") == [1, 2, 3, 4]
    assert type_memo(win, " hard  Jump ") == [1, 4]
    assert type_memo(win, "color") == [] and type_memo(win, "red") == [] and type_memo(win, "⟨X⟩") == [1]
    assert not win._memo_search_warning.isVisible()
    win._memo_search_edit.setText("jump")
    win._search_edit.setText("song 002")
    QTest.qWait(50)
    assert ids(win._table) == [2] and win._count_label.text() == "1 maps"
    win._search_edit.clear()
    win._cb_sts_unplayed.setChecked(False)
    assert type_memo(win, "jump ") == []
    win._on_reset_filters_clicked()
    QTest.qWait(50)
    assert win._memo_search_edit.text() == "" and sorted(ids(win._table)) == list(range(1, 9))


def test_memo_search_then_highest_diff_only(win):
    put(win, 1, "x")
    fill(win, [entry(1, "Expert"), entry(1, "ExpertPlus"), entry(2)])
    win._cb_top_diff_only.setChecked(True)
    assert type_memo(win, "x") == [1] and win._filtered[0].difficulty == "ExpertPlus"


def test_search_reads_each_file_once(win, monkeypatch):
    for i in range(60):
        put(win, i, f"memo {i}")
    (win.memo_dir / f"{h(1)}(y).json").write_text('{"memo": "memo dup"}')
    (win.memo_dir / f"{h(2)}(x).json").write_text("{broken")
    reads = []
    real = mm.Path.read_bytes

    def read_bytes(path):
        if path.parent == win.memo_dir:
            reads.append(path.name)
        return real(path)
    monkeypatch.setattr(mm.Path, "read_bytes", read_bytes)
    win._all_entries = [entry(i) for i in range(60)]
    type_memo(win, "   ")
    # 空のときに読むのは、見えている行の鉛筆の分だけ
    assert len(reads) < 60 and not win._memo_search_texts
    type_memo(win, "memo")
    assert len(reads) == len(set(reads)) == 61
    for query in ("memo 1", "memo 12", "me", "dup"):
        type_memo(win, query)
    assert len(reads) == 61
    put(win, 7, "changed text longer")
    assert type_memo(win, "changed") == [7] and len(reads) == 62
    win._memo_search_edit.clear()
    QTest.qWait(50)
    click_memo(win._snapshot_table)
    assert len(reads) == 62  # 並べ替えも読んだものを使う


def test_rows_stay_after_edit_while_searching(win):
    for i in (1, 2, 3):
        put(win, i, "jump")
    fill(win, [entry(i) for i in (1, 2, 3)])
    assert type_memo(win, "jump") == [1, 2, 3]
    t = win._snapshot_table
    edit(win, t, 1, "other")
    edit(win, t, 2, "")
    win._refresh_memo_index()
    QTest.qWait(50)
    assert sorted(ids(t)) == [1, 2, 3] and len(win._filtered) == 3
    assert not button(t, rows_of(t, h(2))[0]).view[0]
    win._apply_filter()
    QTest.qWait(50)
    assert ids(t) == [3]
    assert type_memo(win, "other") == [1]


def test_search_notice_when_memos_cannot_be_read(win, monkeypatch):
    put(win, 1, "x")
    fill(win, [entry(1)])
    box, warning = win._memo_search_edit, win._memo_search_warning
    monkeypatch.setattr(pv, "load_beatsaber_dir", lambda: "")
    assert type_memo(win, "x") == [] and warning.isVisible()
    assert "Set the Beat Saber folder" in box.toolTip() == warning.toolTip()
    monkeypatch.setattr(pv, "load_beatsaber_dir", lambda: str(win.bs))
    with monkeypatch.context() as m:
        m.setattr(mm, "scan_memo_dir", lambda p: (_ for _ in ()).throw(PermissionError("denied")))
        assert type_memo(win, "x ") == [] and warning.isVisible() and "denied" in box.toolTip()
    monkeypatch.setattr(pv, "load_beatsaber_dir", lambda: str(win.bs / "none"))
    assert type_memo(win, "x") == [] and warning.isVisible() and "No memos found" in box.toolTip()
    monkeypatch.setattr(pv, "load_beatsaber_dir", lambda: str(win.bs))
    assert type_memo(win, "x ") == [1] and not warning.isVisible() and box.toolTip() == pv._MEMO_SEARCH_TOOLTIP[0]
    monkeypatch.setattr(pv, "load_beatsaber_dir", lambda: "")
    assert type_memo(win, "") == [1] and not warning.isVisible()


def test_tooltip_language_updates_existing_rows(win, monkeypatch):
    put(win, 1, "<b>日本語 & English</b>")
    put(win, 2, "duplicate")
    second_memo = win.memo_dir / f"{h(2)}(second & original).json"
    second_memo.write_text("{}", encoding="utf-8")
    first, second = entry(1), entry(2)
    first.beatsaver_key = "abc"
    first.beatsaver_download_url = "https://example.invalid/abc.zip"
    second.beatsaver_key = "def"
    monkeypatch.setattr(win, "_is_beatsaver_entry_installed", lambda e: e is second)
    monkeypatch.setattr(win, "_can_delete_beatsaver_entry", lambda e: e is second)
    fill(win, [first, second])
    table = win._snapshot_table
    table.setColumnHidden(pv._COL_ONECLICK, False)
    table.setColumnHidden(pv._COL_DELETE, False)
    win._hydrate_visible_row_widgets(table)
    first_row = rows_of(table, h(1))[0]
    second_row = rows_of(table, h(2))[0]
    memo = button(table, first_row)
    duplicate = button(table, second_row)
    download = table.cellWidget(first_row, pv._COL_ONECLICK).findChild(pv.QPushButton)
    delete = table.cellWidget(second_row, pv._COL_DELETE).findChild(pv.QPushButton)
    assert "Memo(m)" in memo.toolTip() and "2 memo files" in duplicate.toolTip()
    assert "OneClickDownload (Enter)" in download.toolTip()
    assert delete.toolTip() == "Delete(Del)"
    try:
        apply_tooltip_language("ja")
        assert "メモ(m)" in memo.toolTip() and "<b>日本語 &amp; English</b>" in memo.toolTip()
        assert "2 件" in duplicate.toolTip() and "(second &amp; original).json" in duplicate.toolTip()
        assert "ダウンロード (Enter)" in download.toolTip()
        assert delete.toolTip() == "削除(Del)"
        assert table.item(first_row, pv._COL_ONECLICK).toolTip() == "未ダウンロード"
        assert table.item(second_row, pv._COL_DELETE).toolTip() == "インストール済み"
    finally:
        apply_tooltip_language("en")
    assert "Memo(m)" in memo.toolTip()


def songs_of(path):
    return [int(s["songName"][5:]) for s in json.loads(path.read_text("utf-8"))["songs"]]


def test_export_order_and_file_name(win, monkeypatch, tmp_path):
    es = put_sorted_set(win)
    for i, e in enumerate(es):
        e.source_date_ts = 1767225600 if i % 2 else 1760000000
        e.acc_category = "true" if i % 2 else "tech"
        e.stars = 5.0 + i % 2
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(pv.QFileDialog, "getExistingDirectory", lambda *a, **k: str(out))
    monkeypatch.setattr(
        pv.QFileDialog, "getSaveFileName", lambda parent, caption, path, *a: (str(out / pv.Path(path).name), ""))
    monkeypatch.setattr(pv.PlaylistWindow, "_save_export_dir", lambda self, folder: None)
    monkeypatch.setattr(pv.PlaylistWindow, "_show_bplist_covers_dialog", lambda self, *a: None)
    fill(win, es)
    for expected, mode in ((DESC, "memo_desc"), (ASC, "memo_asc")):
        click_memo(win._snapshot_table)
        assert win._make_export_tag().endswith(mode)
        win._export_all_by_pp("single")
        (single,) = out.glob("*.bplist")
        assert songs_of(single) == expected
        single.unlink()
        for run in (
            lambda: win._export_per_star_all("t"),
            lambda: win._export_by_category("t"),
            lambda: win._export_per_period_all("t", period="week"),
            lambda: win._export_per_period_all("t", period="month"),
        ):
            run()
            made = list(out.glob("*.bplist"))
            assert len(made) == 2
            for path in made:
                got = songs_of(path)
                assert len(got) == 4 and got == [i for i in expected if i in got]
                path.unlink()
    type_memo(win, 'a/:*?"<>|')
    assert "memo_a_" in win._make_export_tag()
    win._search_edit.setText("so ng")
    type_memo(win, "two words" + "x" * 40)
    tag = win._make_export_tag()
    assert "q_so-ng" in tag and "memo_" + ("two-words" + "x" * 40)[:20] + "_" in tag
    win._search_edit.clear()
    type_memo(win, "b")
    win._export_all_by_pp(win._make_export_tag())
    (single,) = out.glob("*.bplist")
    assert songs_of(single) == [2] and "memo_b_memo_asc" in single.name


@pytest.mark.parametrize("memo_sort", [False, True])
@pytest.mark.parametrize("search", [False, True])
@pytest.mark.parametrize("maps", [False, True])
def test_add_to_batch(win, monkeypatch, maps, search, memo_sort):
    monkeypatch.setattr(pv.PlaylistWindow, "_batch_save_configs", lambda self: None)
    asked = []
    answer = [QMessageBox.StandardButton.No]
    monkeypatch.setattr(pv.QMessageBox, "question", lambda *a: asked.append(a) or answer[0])
    put(win, 1, "x")
    (win._rb_bs if maps else win._rb_ss).setChecked(True)
    fill(win, [entry(1), entry(2)], maps=maps)
    t = win._maps_table if maps else win._snapshot_table
    t.horizontalHeader().setSortIndicator(pv._COL_SONG, Qt.SortOrder.AscendingOrder)
    win._on_header_clicked(pv._COL_SONG)
    if memo_sort:
        click_memo(t)
    win._memo_search_edit.setText("x" if search else "  ")
    win._search_edit.setText("song")
    need = search or memo_sort
    win._add_to_batch()
    assert len(asked) == int(need) and len(win._batch_configs) == (0 if need else 1)
    if need:
        assert asked[0][1] == "Add to Batch" and asked[0][4] == QMessageBox.StandardButton.No
        answer[0] = QMessageBox.StandardButton.Yes
        win._add_to_batch()
    (cfg,) = win._batch_configs
    assert cfg.source == ("bs" if maps else "ss") and cfg.song_filter == "song"
    assert cfg.sort_mode == (("date_desc" if maps else "status_desc") if memo_sort else "song_asc")
    assert win._memo_search_edit.text() == ("x" if search else "  ")  # 画面の条件はそのまま
    assert win._current_sort_mode() == ("memo_desc" if memo_sort else "song_asc")


def test_batch_load_clears_memo_filter(win, monkeypatch):
    monkeypatch.setattr(pv.PlaylistWindow, "_load_data", lambda self, **k: None)
    fill(win, [entry(1)])
    win._batch_configs = [pv._BatchConfig(label="x", filename_base="", source="ss", song_filter="abc", sort_mode="song_desc")]
    win._batch_refresh_queue()
    win._batch_queue_list.item(0).setSelected(True)
    win._memo_search_edit.setText("memo")
    win._batch_restore_selected()
    assert win._memo_search_edit.text() == "" and win._search_edit.text() == "abc"


def test_metadata_refresh_path(win):
    e = entry(1)
    fill(win, [e])
    put(win, 1, "x")
    win._refresh_memo_index()
    win._refresh_rows_for_hashes({h(1)})
    b = button(win._snapshot_table, 0)
    assert b.entry is e and b.view[0]


def test_unsafe_characters_are_not_edited(win):
    path = win.memo_dir / f"{h(1)}(x).json"
    path.write_text('{"memo": "a\\ud800z"}', encoding="utf-8")
    fill(win, [entry(1)])
    shown = []
    drive(win, lambda box: (shown.append(box.text()), box.accept()))
    button(win._snapshot_table, 0).click()
    assert "without losing" in shown[0]
    state = mm.MemoState(mm.STATUS_OK, text="😀\u00a0\r\n日本")
    assert pv._MemoEditDialog(win.memo_dir, mm.SongInfo(h(1)), state, win).can_edit_safely()

def fake_app(monkeypatch, win, focus_getter, popup=None):
    """eventFilter が見るフォーカス先・前面のウィンドウだけを差し替える（ほかの QApplication の機能はそのまま）。"""
    real = QApplication
    popup = popup if popup is not None else {"w": None}

    class FakeApp:
        focusWidget = staticmethod(focus_getter)
        activeWindow = staticmethod(lambda: win)
        activeModalWidget = staticmethod(lambda: None)
        activePopupWidget = staticmethod(lambda: popup["w"])

    class Meta(type):
        def __getattr__(cls, name):
            return getattr(real, name)

    monkeypatch.setattr(pv, "QApplication", Meta("FakeApp", (FakeApp,), {}))


@pytest.mark.parametrize("target", ["meta_text", "translate_button", "toggle", "radio"])
def test_list_shortcuts_work_with_preview_focus(win, monkeypatch, target):
    """右上のプレビュー欄にフォーカスがあっても、一覧の Enter / Delete / M が効く。"""
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent

    fill(win, [entry(1), entry(2)], maps=True)
    win._table.selectRow(0)
    focus = {
        "meta_text": win._preview_meta_text,
        "translate_button": win._preview_translate_button,
        "toggle": win._mtran_toggle,
        "radio": win._rb_replay_bl,
    }[target]
    calls = []

    fake_app(monkeypatch, win, lambda: focus)
    monkeypatch.setattr(win, "isActiveWindow", lambda: True)
    monkeypatch.setattr(win, "_download_selected_entries", lambda **k: calls.append("enter"))
    monkeypatch.setattr(win, "_delete_selected_entries", lambda **k: calls.append("delete"))
    monkeypatch.setattr(win, "_edit_memo", lambda e, **k: calls.append("memo") or True)

    for key in (Qt.Key.Key_Return, Qt.Key.Key_Delete, Qt.Key.Key_M):
        ev = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
        assert win.eventFilter(focus, ev) is True
    assert calls == ["enter", "delete", "memo"]


def test_list_shortcuts_skip_text_input(win, monkeypatch):
    """検索欄など文字を入力する欄では、一覧のショートカットにしない。"""
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QLineEdit

    fill(win, [entry(1)], maps=True)
    win._table.selectRow(0)
    edit = QLineEdit(win)
    editor = QPlainTextEdit(win)
    calls = []
    current = {"w": edit}

    fake_app(monkeypatch, win, lambda: current["w"])
    monkeypatch.setattr(win, "isActiveWindow", lambda: True)
    monkeypatch.setattr(win, "_download_selected_entries", lambda **k: calls.append("enter"))
    monkeypatch.setattr(win, "_delete_selected_entries", lambda **k: calls.append("delete"))
    monkeypatch.setattr(win, "_edit_memo", lambda e, **k: calls.append("memo") or True)

    for w in (edit, editor):
        current["w"] = w
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Delete, Qt.Key.Key_M):
            ev = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
            win.eventFilter(w, ev)
    assert calls == []


def _press_all(win, focus, keys=(Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Delete, Qt.Key.Key_M)):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent

    for key in keys:
        win.eventFilter(focus, QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))


def _record(win, monkeypatch):
    calls = []
    monkeypatch.setattr(win, "isActiveWindow", lambda: True)
    monkeypatch.setattr(win, "_download_selected_entries", lambda **k: calls.append("enter"))
    monkeypatch.setattr(win, "_delete_selected_entries", lambda **k: calls.append("delete"))
    monkeypatch.setattr(win, "_edit_memo", lambda e, **k: calls.append("memo") or True)
    return calls


def test_list_shortcuts_other_cases(win, monkeypatch):
    """プレビュー欄の外のボタン・メニュー表示中・maps 以外の一覧・リンク選択中を確かめる。"""
    from PySide6.QtGui import QTextCursor
    from PySide6.QtWidgets import QMenu

    fill(win, [entry(1)], maps=True)
    win._table.selectRow(0)
    calls = _record(win, monkeypatch)
    popup = {"w": None}
    current = {"w": win._btn_bq_load}
    fake_app(monkeypatch, win, lambda: current["w"], popup)

    # プレビュー欄の外のボタン：Enter / Delete は取らず、M だけメモを開く
    _press_all(win, current["w"])
    assert calls == ["memo"]

    # 読み取り専用の QPlainTextEdit は文字入力ではないので、テンキーの Enter も効く
    calls.clear()
    ro = QPlainTextEdit(win._preview_pane)
    ro.setReadOnly(True)
    current["w"] = ro
    _press_all(win, ro)
    assert calls == ["enter", "enter", "delete", "memo"]

    # 右クリックメニューを開いている間は何もしない
    calls.clear()
    current["w"] = win._preview_meta_text
    popup["w"] = QMenu(win)
    _press_all(win, win._preview_meta_text)
    assert calls == []
    popup["w"] = None

    # 説明文のリンクを選んでいる時の Enter はリンクに渡す（Delete は一覧の削除）
    calls.clear()
    meta = win._preview_meta_text
    meta.setHtml('<a href="https://example.com/">link</a> text')
    cursor = meta.textCursor()
    cursor.setPosition(0)
    cursor.setPosition(4, QTextCursor.MoveMode.KeepAnchor)
    meta.setTextCursor(cursor)
    _press_all(win, meta)
    assert calls == ["delete", "memo"]

    # maps 以外の一覧では Enter / Delete を取らない
    calls.clear()
    meta.setPlainText("text")
    fill(win, [entry(1)], maps=False)
    win._table.selectRow(0)
    _press_all(win, meta, (Qt.Key.Key_Return, Qt.Key.Key_Delete))
    assert calls == []


def test_list_shortcuts_after_row_button(win, monkeypatch):
    """行のボタン（メモ・DL・Del）を押した後でも、Enter / Delete が一覧の操作になる。"""
    fill(win, [entry(1), entry(2)], maps=True)
    win._table.selectRow(0)
    calls = _record(win, monkeypatch)
    current = {"w": None}
    fake_app(monkeypatch, win, lambda: current["w"])
    for col in (pv._COL_MEMO, pv._COL_ONECLICK, pv._COL_DELETE):
        b = win._table.cellWidget(0, col).findChild(pv.QPushButton)
        # 押してもフォーカスを取らない
        assert b.focusPolicy() == Qt.FocusPolicy.NoFocus
        # 何かの理由でフォーカスがあっても、一覧の操作として扱う
        calls.clear()
        current["w"] = b
        _press_all(win, b, (Qt.Key.Key_Return, Qt.Key.Key_Delete))
        assert calls == ["enter", "delete"]
    for b in (win._btn_download_selected, win._btn_mapper_top, win._inline_progress_cancel,
              win._btn_row_height_up, win._btn_row_height_dn, win._btn_scroll_top, win._btn_scroll_bottom):
        assert b.focusPolicy() == Qt.FocusPolicy.NoFocus



def test_arrow_keys_in_text_box_move_focus_to_list(win, monkeypatch):
    """テキストボックスで ↑↓ により一覧を動かしたら、テキストボックスのフォーカスを外す。"""
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QLineEdit

    fill(win, [entry(1), entry(2), entry(3)], maps=True)
    win._table.selectRow(0)
    edit = QLineEdit(win)
    edit.setFocus()
    calls = _record(win, monkeypatch)
    current = {"w": edit}
    popup = {"w": None}
    fake_app(monkeypatch, win, lambda: current["w"], popup)
    cleared = []
    monkeypatch.setattr(edit, "clearFocus", lambda: cleared.append(True))

    def press(key):
        return win.eventFilter(current["w"], QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))

    # 右クリックメニューを開いている間は、↑↓ をメニューに渡す
    from PySide6.QtWidgets import QMenu
    popup["w"] = QMenu(win)
    assert press(Qt.Key.Key_Down) is False and win._table.currentRow() == 0 and cleared == []
    popup["w"] = None

    # 入力欄にカーソルがあるうちは、Enter / Delete / M は入力欄のもの
    for key in (Qt.Key.Key_Return, Qt.Key.Key_Delete, Qt.Key.Key_M):
        assert press(key) is False
    assert calls == [] and cleared == []
    # ↓ で一覧を動かすと、入力欄のフォーカスを外す
    assert press(Qt.Key.Key_Down) is True and win._table.currentRow() == 1
    assert cleared == [True]


@pytest.mark.parametrize("difficulty, v2_events, v3_star, trend", [
    ("ExpertPlus", [["2026-12-13", 5.0, 6.0]], None, 1),        # 上がり（wiki の旧★ → 新★）
    ("ExpertPlus", [["2026-12-13", 6.0, 5.0]], None, -1),       # 下がり
    ("ExpertPlus", [["2026-12-13", 5.0, 6.0]], 5.5, -1),        # v3 の★があれば、直前の v2.9 の★と比べる
    ("ExpertPlus", [["2025-01-01", 6.0, 5.0], ["2026-12-13", 5.0, 7.0]], None, 1),  # 最後のリウェイトだけを見る
    ("ExpertPlus", [["2026-12-13", 5.0, 6.0]], 6.004, 0),       # 小数 2 桁の表示が同じなら変化なし
    ("ExpertPlus", [["2026-12-13", 5.0, 5.0]], None, 0),
    ("Easy", [["2026-12-13", 5.0, 6.0]], None, 0),              # 選択中の難易度に履歴が無い
    ("ExpertPlus", [["2026-12-20", 3.5, 3.8]], 3.5, 1),         # v3 適用後のリウェイトは、その旧★と新★
    ("ExpertPlus", [["2026-12-20", 3.8, 3.5]], 3.5, -1),
])
@pytest.mark.parametrize("show", [True, False])
def test_memo_icon_shows_the_last_reweight_direction(win, tmp_path, monkeypatch, difficulty, v2_events,
                                                     v3_star, trend, show):
    from mybeatsaberstats import ss_reweight_history as history
    monkeypatch.setattr(pv, "_CACHE_DIR", tmp_path)
    (tmp_path / history.HISTORY_FILE_NAME).write_text(
        json.dumps({"charts": {h(1): {"Standard": {"Expert+": v2_events}}}}))
    if v3_star is not None:
        (tmp_path / "scoresaber_r2").mkdir()
        (tmp_path / "scoresaber_r2" / "scoresaber_ranked_maps.json").write_text(json.dumps({"leaderboards": {
            "1": {"songHash": h(1), "stars": v3_star, "ranked": True,
                  "difficulty": {"difficulty": 9, "gameMode": "SoloStandard"}}}}))
    monkeypatch.setattr(history, "load_show", lambda: show)
    item = entry(1)
    item.difficulty = difficulty
    fill(win, [item])
    win._apply_reweight_setting()
    assert (button(win._table, 0).icon().cacheKey()
            == pv._memo_icon(False, pv.is_dark(), True, trend).cacheKey())


@pytest.mark.parametrize("dark", [True, False])
def test_memo_icon_star_is_upper_left_and_arrow_is_lower_right(win, dark):
    """★は左上、矢印は右下に描く。上がりは赤で上が尖り、下がりは青で下が尖る。"""
    pencil = pv._memo_icon(True, dark).pixmap(96, 96).toImage()
    plain = pv._memo_icon(True, dark, True).pixmap(96, 96).toImage()
    pixels = lambda a, b: [(x, y) for x in range(96) for y in range(96) if a.pixel(x, y) != b.pixel(x, y)]
    star = pixels(plain, pencil)
    assert star and max(x for x, _ in star) < 48 and max(y for _, y in star) < 48
    for trend, channel, tip_y, tail_y in ((1, "red", 58, 88), (-1, "blue", 89, 59)):
        image = pv._memo_icon(True, dark, True, trend).pixmap(96, 96).toImage()
        changed = set(pixels(image, plain))
        assert changed and min(x for x, _ in changed) > 50 and min(y for _, y in changed) > 50
        assert getattr(image.pixelColor(75, 74), channel)() > 200
        # 軸だけの端より、矢じりのある端の近くの方が横に広い
        width = lambda y: max(x for x, yy in changed if yy == y) - min(x for x, yy in changed if yy == y)
        head_y = 73 if trend > 0 else 75
        assert width(head_y) > width(tail_y) and width(tip_y) <= width(head_y)