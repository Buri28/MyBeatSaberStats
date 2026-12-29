"""リウェイトの時期を選んだときの★の増減の計算・並び・列の表示。"""
import json

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from mybeatsaberstats import playlist_view as pv, ss_reweight_history as rh
from test_playlist_link_refresh import _settle, env  # noqa: F401

CHARTS = {"H1": {"Standard": {
    "Expert+": [["2026-09-13", 8.0, 8.5], ["2026-11-06", 8.5, 9.0], ["2026-11-30", 9.0, 8.75], ["2027-01-10", 8.75, 1.0]],
    "Expert": [["2026-11-06", 6.0, 5.5]]},
    "OneSaber": {"Expert+": [["2026-11-06", 3.0, 4.0]]}}}
STARS = ({("H1", "Standard"): {"Expert+": 8.75, "Expert": 5.5}, ("H2", "Standard"): {"Expert+": 4.0}},
         {("H1", "Standard"): {"Expert+": 10.0}, ("H3", "Standard"): {"Expert+": 4.0}})


def _delta(period, song_hash="h1", mode="Standard", difficulty="ExpertPlus"):
    return rh.star_delta(CHARTS, STARS, period, song_hash, mode, difficulty)


def test_month_delta():
    # 同じ月の複数の記録は、最初の旧★から最後の新★まで
    assert _delta("2026-11") == 0.25
    assert _delta("2026-09") == 0.5
    assert _delta("2026-11", difficulty="Expert") == -0.5
    assert _delta("2026-11", mode="OneSaber") == 1.0
    assert _delta("2026-10") is None
    assert _delta("2026-11", song_hash="H2") is None
    # v3 の適用より後のページは月の時期に含めない
    assert _delta("2027-01") is None


def test_v3_delta():
    assert _delta("v3") == 1.25
    assert _delta("v3", difficulty="Expert") is None   # PPv3 の★が無い
    assert _delta("v3", song_hash="H2") is None        # PPv3 の★が無い
    assert _delta("v3", song_hash="H3") is None        # PPv2.9 の★が無い
    assert _delta("v3", mode="OneSaber") is None


def test_periods(tmp_path):
    pages = {slug: {"date": day, "global": glob} for slug, day, glob in (
        ("a", "2024-08-02", True), ("b", "2026-11-06", False), ("c", "2026-11-30", False),
        ("d", "2026-12-13", False), ("e", "2027-01-10", False))}
    (tmp_path / rh.HISTORY_FILE_NAME).write_text(json.dumps({"pages": pages, "charts": {}}), encoding="utf-8")
    assert rh.load_periods(tmp_path) == [("v3", False), ("2026-12", False), ("2026-11", False), ("2024-08", True)]
    assert rh.load_periods(tmp_path / "none") == []


def _entry(name, song_hash, difficulty="ExpertPlus", mode="Standard"):
    return pv.MapEntry(song_name=name, song_author="", mapper="", song_hash=song_hash, difficulty=difficulty,
                       mode=mode, stars=1.0, max_pp=0, player_pp=0, cleared=False, nf_clear=False, player_acc=0,
                       player_rank=0, leaderboard_id="", source="scoresaber")


def test_column_and_header_sort(env, monkeypatch):
    cache, make, _ = env
    rows = {h * 40: {"Standard": {"Expert+": [["2026-11-06", 5.0, new]]}} for h, new in (("A", 6.0), ("B", 4.0))}
    (cache / rh.HISTORY_FILE_NAME).write_text(json.dumps(
        {"pages": {"a": {"date": "2026-11-06", "global": False}}, "charts": rows}), encoding="utf-8")
    w = make()
    w.select_source_tab("snapshot")
    _settle(w)
    table = w._table
    header = table.horizontalHeader()
    col = pv._STAR_DELTA_COL
    entries = [_entry("nerf", "B" * 40), _entry("none", "C" * 40), _entry("buff", "A" * 40)]
    w._all_entries = w._filtered = entries
    w._refresh_table(entries)
    _settle(w)

    def shown():
        return [table.item(r, pv._COL_SONG).text() for r in range(table.rowCount())]

    def order():
        return [header.logicalIndex(i) for i in range(table.columnCount())]

    before = (shown(), order(), header.sortIndicatorSection(), header.sortIndicatorOrder(), w._snapshot_sort_mode,
              pv.PlaylistWindow._column_widths(table))
    assert table.isColumnHidden(col) and len(before[-1]) == pv._COL_COUNT

    w._reweight_combo.setCurrentIndex(w._reweight_combo.findData("2026-11"))
    _settle(w)
    assert not table.isColumnHidden(col)
    assert header.visualIndex(col) == header.visualIndex(pv._COL_SS_STARS) + 1
    assert shown() == before[0]
    assert {table.item(r, pv._COL_SONG).text(): table.item(r, col).text() for r in range(3)} == {
        "buff": "+1.00", "nerf": "-1.00", "none": "-"}

    def click(expected_order):
        # 見出しを実際にクリックする（列は ScoreSaber の★の右にあり、先頭の表示範囲に入る）
        x = header.sectionViewportPosition(col) + header.sectionSize(col) // 2
        assert 0 <= x < header.viewport().width()
        QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(x, header.height() // 2))
        _settle(w)
        assert header.sortIndicatorSection() == col and header.sortIndicatorOrder() == expected_order

    click(Qt.SortOrder.DescendingOrder)
    assert shown() == ["buff", "nerf", "none"]
    assert [e.song_name for e in w._displayed_entries()] == shown()
    assert w._snapshot_sort_mode == before[4]
    click(Qt.SortOrder.AscendingOrder)
    assert shown() == ["nerf", "buff", "none"]
    assert [e.song_name for e in w._displayed_entries()] == shown()

    # 読み込み直しても列と並びを保つ
    w._refresh_table(entries)
    _settle(w)
    assert shown() == ["nerf", "buff", "none"]

    w._reweight_combo.setCurrentIndex(0)
    _settle(w)
    assert table.isColumnHidden(col) and order() == before[1]
    assert header.sortIndicatorSection() == before[2] and header.sortIndicatorOrder() == before[3]
    assert pv.PlaylistWindow._column_widths(table) == before[5]


def _setup(cache, new_a=6.0):
    rows = {h * 40: {"Standard": {"Expert+": [["2026-11-06", 5.0, new]]}} for h, new in (("A", new_a), ("B", 4.0))}
    (cache / rh.HISTORY_FILE_NAME).write_text(json.dumps(
        {"pages": {"a": {"date": "2026-11-06", "global": False}}, "charts": rows}), encoding="utf-8")


def test_sort_kept_across_tabs_and_reload(env):
    cache, make, _ = env
    _setup(cache)
    w = make()
    w.select_source_tab("snapshot")
    _settle(w)
    table, col = w._table, pv._STAR_DELTA_COL
    entries = [_entry("nerf", "B" * 40), _entry("buff", "A" * 40)]
    w._all_entries = w._filtered = entries
    w._snapshot_all_entries = w._snapshot_filtered = entries
    w._refresh_table(entries)
    _settle(w)
    w._reweight_combo.setCurrentIndex(w._reweight_combo.findData("2026-11"))
    header = table.horizontalHeader()
    header.setSortIndicator(col, Qt.SortOrder.AscendingOrder)
    w._on_header_clicked(col)
    w.select_source_tab("maps")
    _settle(w)
    w.select_source_tab("snapshot")
    _settle(w)
    assert (header.sortIndicatorSection(), header.sortIndicatorOrder()) == (col, Qt.SortOrder.AscendingOrder)
    # 記録を読み直すと、表示中の値も新しくなる
    _setup(cache, new_a=7.25)
    w._refresh_memo_index()
    _settle(w)
    assert sorted(table.item(r, col).text() for r in range(table.rowCount())) == ["+2.25", "-1.00"]


def test_clear_restores_playlist_order_on_hidden_table(env):
    cache, make, _ = env
    _setup(cache)
    w = make()
    w.select_source_tab("snapshot")
    _settle(w)
    table, col = w._table, pv._STAR_DELTA_COL
    header = table.horizontalHeader()
    entries = [_entry("nerf", "B" * 40), _entry("buff", "A" * 40)]
    w._all_entries = w._filtered = entries
    w._snapshot_all_entries = w._snapshot_filtered = entries
    w._snapshot_sort_mode = "playlist_order"  # プレイリストを開いたときの並び
    header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
    w._refresh_table(entries)
    _settle(w)

    def shown():
        return [table.item(r, pv._COL_SONG).text() for r in range(table.rowCount())]

    w._reweight_combo.setCurrentIndex(w._reweight_combo.findData("2026-11"))
    header.setSortIndicator(col, Qt.SortOrder.DescendingOrder)
    w._on_header_clicked(col)
    assert shown() == ["buff", "nerf"]
    w.select_source_tab("maps")
    _settle(w)
    w._reweight_combo.setCurrentIndex(0)
    w.select_source_tab("snapshot")
    _settle(w)
    assert header.sortIndicatorSection() == -1 and [e.song_name for e in w._filtered] == shown()
    assert table.isColumnHidden(col)
