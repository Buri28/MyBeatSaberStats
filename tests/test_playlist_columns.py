"""表示項目と譜面ごとの保存済みスコアの確認。"""
from dataclasses import replace

import pytest

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication, QCheckBox, QDialogButtonBox

from mybeatsaberstats import playlist_view as pv, tooltips
from mybeatsaberstats.playlist import playlist_snapshot as ps
from test_playlist_link_refresh import SID, _bl_map, _link, _settle, _ss_map, _write, env  # noqa: F401


def test_miss_headers(env):
    _, make, _ = env
    w = make()
    original = pv.ui_text("en", "ja")
    try:
        for key in ("maps", "snapshot"):
            w.select_source_tab(key)
            _settle(w)
            table = w._table
            header = table.horizontalHeader()
            assert header.stretchLastSection()
            assert not header.highlightSections()
            labels = [table.horizontalHeaderItem(c).text() for c in range(table.columnCount())]
            for language, text in (("ja", "ミス数"), ("en", "Miss")):
                tooltips.apply_tooltip_language(language)
                assert [table.horizontalHeaderItem(c).text() for c in range(table.columnCount())] == labels
                for col, (service, *_rest) in enumerate(pv._STATS_COLUMNS, pv._STATS_START):
                    item = table.horizontalHeaderItem(col)
                    assert item.text() == "Miss"
                    assert w._column_choice_label(col) == "Miss"
                    assert item.toolTip() == f"{service} {text}"
                    assert not item.icon().isNull()
                # 表示項目の項目名は、どの列も一覧の見出しと同じ
                for col in w._column_choices(key):
                    assert w._column_choice_label(col) == table.horizontalHeaderItem(col).text()
    finally:
        tooltips.apply_tooltip_language(original)


def test_saved_scores(env):
    cache, make, _ = env
    ss = {"baseScore": 950, "rank": 15, "pp": 77, "missedNotes": 1, "badCuts": 2,
          "fullCombo": False, "timeSet": "2026-01-01T00:00:00Z"}
    board = _ss_map(1, 8)
    records = {"1": {"score": ss, "leaderboard": board},
               "2": {"score": dict(ss, baseScore=850, pp=65, timeSet="2026-02-01T00:00:00Z"), "leaderboard": board}}
    for i, (mode, diff) in enumerate([("SoloOneSaber", 9), ("SoloStandard", 7)], 3):
        records[str(i)] = {"score": dict(ss, baseScore=999),
                           "leaderboard": dict(board, difficulty=dict(gameMode=mode, difficulty=diff))}
    _write(cache / f"scoresaber_player_scores_{SID}.json", {"scores": records})
    _write(cache / f"beatleader_player_scores_{SID}.json", {"scores": {"b1": {
        "leaderboard": _bl_map(8), "baseScore": 920, "accuracy": .92, "rank": 21, "pp": 0,
        "missedNotes": 0, "badCuts": 0, "fullCombo": True, "timeset": 12345}}})
    assert not ps._bl_stats({"1": {"leaderboard": {"song": {"hash": "H1"}}}})
    assert not ps._build_bl_score_hash_index({"1": {"leaderboard": {"song": {"hash": "H1"}}}})
    partial = ps._ss_stats({"1": {"score": {"baseScore": 800, "badCuts": 0}, "leaderboard": board}})
    detail = partial["H1", "Standard", "ExpertPlus"]
    assert detail["misses"] is None and "recent" not in detail and "avg" not in detail and detail["fc"] is None
    _write(cache / f"accsaber_reloaded_player_scores_{SID}.json", {"scores": [
        {"mapDifficultyId": "a1", "ap": 123, "rank": 34, "accuracy": .91, "misses": 3, "badCuts": 1},
        {"mapDifficultyId": "a1", "ap": 122, "rank": 35, "accuracy": .90}]})
    w = make()
    _link(w, "ss")
    entry = next(e for e in w._all_entries if e.song_hash == "H1")
    only_bl = replace(entry, source="beatsaver", ss_stats=None, cleared=True, player_mods="NF")
    assert pv._score_status(only_bl, "scoresaber") == (False, False, "")
    assert pv._score_status(only_bl, "beatleader") == (True, False, "")
    unknown = replace(entry, source="beatsaver", memo_chart_known=False)
    ps._refresh_entries_from_cached_player_scores([unknown], SID)
    assert not (unknown.ss_played_at_ts or unknown.bl_played_at_ts or unknown.rl_played_at_ts)
    assert entry.ss_stats["best"] == 950 and entry.bl_stats["best"] == 920
    assert pv._fc_text(replace(entry, ss_stats={"fc": True})) == "FC"
    assert pv._fc_text(replace(entry, ss_stats={"fc": True}, bl_stats=None)) == "SS"
    expected = {}
    for key in ("snapshot", "maps"):
        if key == "maps":
            w.select_source_tab(key)
            entry = replace(entry, source="beatsaver", player_pp=98, player_rank=500)
            ps._refresh_entries_from_cached_player_scores([entry], SID)
            assert entry.ss_stars == entry.bl_stars == 8.5
            assert (entry.player_pp, entry.player_rank) == (98, 500)
        w._refresh_table([entry])
        _settle(w)
        for index, (button, cols, values) in enumerate((
            (w._rb_ss, [11, 14, 49, 43], ["15", "77.0", "", "3"]),
            (w._rb_bl, [16, 19, 50, 44], ["21", "0.0", "FC", "0"]),
            (w._rb_acc_rl, [30, 31, 32, 36, 45], ["91.00%", "123.00", "34", "", "4"]),
        ), 1):
            if key == "maps":
                if index > 1:
                    break
                cols = [11, 14, 16, 19, 30, 31, 32, 49, 50, 43, 44, 45]
                values = ["15", "77.0", "21", "0.0", "91.00%", "123.00", "34", "", "FC", "3", "0", "4"]
            else:
                button.click()
            _settle(w)
            wanted = {2, *cols, 32 + index}
            if key == "maps":
                wanted.add(8)
            actual = []
            def choose():
                dlg = QApplication.activeModalWidget()
                for check in dlg.findChildren(QCheckBox):
                    col = check.property("column")
                    actual.append(col)
                    check.setChecked(col in wanted)
                dlg.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save).click()
            QTimer.singleShot(0, choose)
            w._btn_columns.click()
            _settle(w)
            # 表示項目では Mods だけを基本に置くため、一覧と位置が異なる
            choices = w._column_choices(key)
            assert [c for c in actual if c != 37] == [c for c in choices if c != 37]
            assert (37 in actual) == (37 in choices)
            if key == "maps":
                assert {33, 34, 35, 41, 42, *cols} <= set(actual)
                assert {12, 17} <= set(actual)
                assert not {15, 20, *range(21, 27)} & set(actual)
            else:
                assert {33, 34, 35} <= set(actual)
                assert set(actual) & set(range(10, 33)) <= [set(range(10,15)), set(range(15,21)), set(range(27,33))][index-1]
                assert set(actual) & set(range(43, 46)) == {42 + index}
            assert [w._table.item(0, c).text() for c in cols] == values
            for fc, rank in ((49, 11), (50, 16), (36, 32)):
                if fc in cols:
                    item = w._table.horizontalHeaderItem(fc)
                    assert item.text() == "FC" and not item.icon().isNull()
                    assert item.icon().pixmap(16, 16).toImage() == w._table.horizontalHeaderItem(rank).icon().pixmap(16, 16).toImage()
            for miss, rank in ((43, 11), (44, 16), (45, 32)):
                if miss in cols:
                    header = w._table.horizontalHeaderItem(miss)
                    assert header.text() == "Miss"
                    icon = header.icon().pixmap(16, 16)
                    assert not icon.isNull()
                    assert icon.toImage() == w._table.horizontalHeaderItem(rank).icon().pixmap(16, 16).toImage()
            expected[w._column_key(key)] = wanted
    w.close()
    restored = make()
    _settle(restored)
    assert "maps_service" not in pv.load_playlist_window_payload()
    for key in ("snapshot", "maps"):
        restored.select_source_tab(key)
        for index, button in enumerate((restored._rb_ss, restored._rb_bl, restored._rb_acc_rl), 1):
            if key == "maps":
                if index > 1:
                    break
            else:
                button.click()
            _settle(restored)
            assert {c for c in range(pv._COL_COUNT) if not restored._table.isColumnHidden(c)} == expected[restored._column_key(key)]
    QTimer.singleShot(0, lambda: QApplication.activeModalWidget().done(2))
    restored._btn_columns.click()
    assert set(restored._visible_columns) == set(expected) - {"maps:"}


def test_beatsaver_columns(env):
    _, make, _ = env
    w = make()
    _link(w, "ss")
    base = next(e for e in w._all_entries if e.song_hash == "H1")
    w._rb_open.click()
    w._visible_columns["snapshot:"] = [pv._COL_SONG, pv._COL_BS_RATE, pv._COL_BS_UPVOTES, pv._COL_BS_DOWNVOTES]
    w._update_table_visual_mode()
    cols = (pv._COL_BS_RATE, pv._COL_BS_UPVOTES, pv._COL_BS_DOWNVOTES)
    known = replace(base, beatsaver_rating=0.9, beatsaver_votes=12, beatsaver_upvotes=10, beatsaver_downvotes=2)
    unknown = replace(base, beatsaver_rating=0.0, beatsaver_votes=0, beatsaver_upvotes=0, beatsaver_downvotes=0)
    partial = replace(unknown, beatsaver_rating=0.9)
    saved = replace(known, beatsaver_votes=10, beatsaver_downvotes=0)
    pv._apply_beatsaver_meta(saved, known.to_dict())
    assert saved.beatsaver_downvotes == 0
    for entry, expected in ((partial, [pv.fmt(90.0, 1), "-", "-"]),
                            (replace(known, beatsaver_rating=None), ["-", "10", "2"]),
                            (known, [pv.fmt(90.0, 1), "10", "2"]), (unknown, ["-", "-", "-"])):
        w._refresh_table([entry])
        _settle(w)
        assert [w._table.item(0, c).text() for c in cols] == expected
    # metadata の取得後に、描いてある行が更新される
    unknown.beatsaver_rating, unknown.beatsaver_votes, unknown.beatsaver_upvotes = 0.5, 4, 4
    w._refresh_rows_for_hashes({"H1"})
    assert [w._table.item(0, c).text() for c in cols] == [pv.fmt(50.0, 1), "4", "0"]
    # 未取得の譜面は、表の並べ替えと同じく実際の 0 票より前に置く
    zero = replace(base, song_name="a", beatsaver_rating=0.5, beatsaver_votes=3, beatsaver_upvotes=3, beatsaver_downvotes=0)
    missing = replace(base, song_name="z", beatsaver_rating=0.0, beatsaver_votes=0, beatsaver_upvotes=0, beatsaver_downvotes=0)
    for mode in ("bs_downvotes_low", "bs_upvotes_low", "bs_rate_low"):
        assert [e.song_name for e in pv._sort_entries([zero, missing], mode)] == ["z", "a"]
    # 列を選択している一覧だけ、metadata の取得を予約する
    queued = []
    w._queue_beatsaver_cache_entries = queued.append
    w._queue_beatsaver_cache_for_shown_columns("snapshot", [missing])
    w._queue_beatsaver_cache_for_shown_columns("maps", [missing])
    assert queued == [[missing]]
    w.close()


def test_old_columns(env):
    _, make, _ = env
    pv.save_playlist_window_payload({"visible_columns": {
        "snapshot": [2, 13, 24, 30, 25, 31, 26, 32, 36, *range(43, 53)],
        "maps": [2, 46, 51, 49, 50, 52]}})
    w = make()
    assert w._visible_columns["snapshot:scoresaber"] == [2, 13, 49, 43]
    assert w._visible_columns["snapshot:beatleader"] == [2, 50, 18, 44]
    assert w._visible_columns["snapshot:accsaber_reloaded"] == [2, 30, 31, 32, 36]
    assert w._visible_columns["maps:"] == [2, 49, 50, 18, 44]
    for size, expected in ((53, [147, 152]), (47, [144, 146])):
        w._apply_column_widths(w._table, list(range(100, 100 + size)))
        for c in range(43, 46):
            w._table.setColumnHidden(c, False)
        assert w._column_widths(w._table)[43:45] == expected
        if size == 53:
            for col in (49, 50):
                w._table.showColumn(col)
            assert w._column_widths(w._table)[49:51] == [146, 151]
    w._save_window_state()
    assert pv.load_playlist_window_payload()["visible_columns_rev"] == 4
    assert make()._visible_columns == w._visible_columns


def test_rev2_scores(env):
    _, make, _ = env
    pv.save_playlist_window_payload({"visible_columns_rev": 2, "visible_columns": {
        "snapshot": [2, 43, 45], "maps": [2, 44, 46]}})
    w = make()
    assert w._visible_columns["snapshot:scoresaber"] == [2]
    assert w._visible_columns["maps:"] == [2, 43, 44]


def test_old_map_tab(env):
    _, make, _ = env
    for service, cols in (("beatleader", [2, 15, 41, 44]), ("scoresaber", [2, 11]), ("accsaber_reloaded", [2, 31])):
        saved = {"maps:" + service: cols, "snapshot:beatleader": [2, 16]}
        pv.save_playlist_window_payload({"maps_service": service, "visible_columns_rev": 3, "visible_columns": saved})
        w = make()
        w.select_source_tab("maps")
        assert w._bs_query_edit.isVisible() and not hasattr(w, "_maps_services")
        assert w._visible_columns == {"maps:": [2, 41, 44] if service == "beatleader" else cols,
                                      "snapshot:beatleader": [2, 16]}
        w.close()


def test_service_fallbacks(env):
    cache, make, _ = env
    w = make()
    _link(w, "ss")
    entry = next(e for e in w._all_entries if e.song_hash == "H1")
    for source, expected in (("scoresaber", "SS"), ("beatleader", "BL")):
        assert pv._fc_text(replace(entry, source=source, full_combo=True, ss_stats=None, bl_stats=None)) == expected
    (cache / f"accsaber_reloaded_player_scores_{SID}.json").unlink()
    direct = replace(entry, source="accsaber_reloaded", acc_rl_ap=123, rl_player_acc=91,
                     rl_player_rank_value=34, rl_played_at_ts=123456)
    ps._refresh_snapshot_entries_service_columns([direct], SID)
    assert (direct.rl_ap_value, direct.rl_player_acc, direct.rl_player_rank_value, direct.rl_played_at_ts) == (
        123, 91, 34, 123456)


def _visible_in_order(table):
    """一覧に見えている列番号を、左からの並びで返す。"""
    header = table.horizontalHeader()
    order = [header.logicalIndex(i) for i in range(table.columnCount())]
    return [c for c in order if not table.isColumnHidden(c)]


def test_miss_is_right_of_fc_by_default(env):
    cache, make, _ = env
    score = {"baseScore": 950, "pp": 77, "missedNotes": 1, "badCuts": 2, "timeSet": "2026-01-01T00:00:00Z"}
    _write(cache / f"scoresaber_player_scores_{SID}.json", {"scores": {"1": {"score": score, "leaderboard": _ss_map(1, 8)}}})
    w = make()
    _link(w, "ss")
    entry = next(e for e in w._all_entries if e.song_hash == "H1")
    assert not w._visible_columns
    for button, miss, fc in ((w._rb_ss, 43, 49), (w._rb_bl, 44, 50),
                             (w._rb_acc_rl, 45, 36), (w._rb_open, 43, 49)):
        button.click()
        _settle(w)
        cols = _visible_in_order(w._table)
        assert [c for c in cols if 43 <= c <= 45] == [miss]
        assert cols[cols.index(fc) + 1] == miss
    # 表示項目を選んでいなくても、Miss の値が入る
    w._rb_ss.click()
    ps._refresh_entries_from_cached_player_scores([entry], SID)
    w._refresh_table([entry])
    _settle(w)
    assert w._table.item(0, 43).text() == "3"

    # Maps の既定では FC と Miss は非表示。表示時はサービスごとに並ぶ。
    w.select_source_tab("maps")
    _settle(w)
    assert not {49, 50, 43, 44, 45} & set(_visible_in_order(w._table))
    w._visible_columns["maps:"] = [pv._COL_SONG, 45, 43, pv._COL_MAPPER, 44, 49, 50]
    w._update_table_visual_mode()
    assert _visible_in_order(w._table) == [pv._COL_SONG, pv._COL_MAPPER, 49, 43, 50, 44, 45]

    # 自分で動かした並びは画面やサービスを切り替えても残り、「初期表示に戻す」で既定に戻る
    header = w._table.horizontalHeader()
    header.moveSection(header.visualIndex(44), 0)
    w.select_source_tab("snapshot")
    w.select_source_tab("maps")
    _settle(w)
    assert _visible_in_order(w._table)[0] == 44
    QTimer.singleShot(0, lambda: QApplication.activeModalWidget().done(2))
    w._btn_columns.click()
    assert [header.logicalIndex(i) for i in range(pv._COL_COUNT)] == list(pv._DEFAULT_COLUMN_ORDER)
    assert "maps:" not in w._visible_columns
    w.close()


def test_stretched_miss_width_is_not_restored(env):
    """Miss が右端だった頃の、余白まで伸びた幅は引き継がない。新しい保存値と、ほかの列の幅は残す。"""
    _, make, _ = env
    widths = [50] * 43 + [300, 0, 0]
    for rev, expected in ((1, 56), (pv._COLUMN_WIDTHS_REV, 300)):
        pv.save_playlist_window_payload({"column_widths_rev": rev, "snapshot_column_widths": widths})
        w = make()
        w._rb_ss.click()
        _settle(w)
        # Miss が右端の場合は画面上で余白まで伸びるため、保存に使う幅を確かめる
        assert w._saved_column_widths(w._table)[43] == expected
        assert w._table.columnWidth(pv._COL_MAPPER) == 50
        w.close()

def test_metric_positions_and_values(env):
    _, make, _ = env
    w = make()
    _link(w, "ss")
    entry = replace(w._all_entries[0], njs=17.5, nps=3.1254, bpm=153, memo_chart_known=True)
    cols = list(pv._METRIC_COLUMNS.values())
    assert list(w._column_groups()[-1][0][1]) == cols
    for service in ("", "scoresaber", "beatleader", "accsaber_reloaded"):
        assert [c for c in w._column_choices("snapshot", service) if c in cols] == cols
    for screen in ("snapshot", "maps"):
        w.select_source_tab(screen)
        _settle(w)
        profile = w._column_key(screen)
        if screen == "maps":
            assert _visible_in_order(w._table)[-3:] == cols
        for selected in ([], cols, cols[1:2]):
            w._visible_columns[profile] = [pv._COL_SONG, *selected]
            w._update_table_visual_mode()
            assert _visible_in_order(w._table) == [pv._COL_SONG, *selected]
        w._refresh_table([entry])
        _settle(w)
        assert [w._table.item(0, c).text() for c in cols] == ["17.5", "3.1", "153"]


def test_order_and_legacy_selection(env):
    _, make, _ = env
    pv.save_playlist_window_payload({"visible_columns_rev": 3, "visible_columns": {
        "snapshot:scoresaber": [36, 2, 14], "snapshot:beatleader": [2, 19],
        "maps:": [2, 36, 38], "snapshot:": [36, 2, 13, 18]}})
    w = make()
    assert w._visible_columns == {"snapshot:scoresaber": [49, 2, 14], "snapshot:beatleader": [2, 19],
                                  "maps:": [2, 49, 50, 38], "snapshot:": [49, 50, 2, 13, 18]}
    for key in ("snapshot", "maps"):
        maps = key == "maps"
        expected = [0, 1, 2, 3, *([4, 5] if maps else []), 6, 7, 8, 9, 33, 34, 35, 38, 39, 37,
                    12, 10, 11, 13, 14, 49, 43, 17, 41 if maps else 15, 16, 18, 19, 50, 44, 40, 42 if maps else 20,
                    28, 29, 27, 32, 30, 31, 45, 46, 47, 48]
        assert w._column_choices(key, "") == expected
        grouped = [c for stack in w._column_groups() for _, group in stack for c in group if c in expected]
        # 表示項目では Mods を基本の末尾に置く。それ以外は一覧と同じ順。
        general = 10 if maps else 8
        assert grouped[general] == 37
        assert [c for c in grouped if c != 37] == [c for c in expected if c != 37]
    w.select_source_tab("maps")
    _settle(w)
    h = w._table.horizontalHeader()
    h.moveSection(h.visualIndex(50), 0)
    w._visible_columns["maps:"] = [2, 50, 38]
    w.close()
    restored = make()
    restored.select_source_tab("maps")
    _settle(restored)
    assert _visible_in_order(restored._table) == [50, 2, 38]
    restored.close()


def test_service_fc_and_map_stars(env):
    _, make, _ = env
    w = make()
    _link(w, "ss")
    e = next(e for e in w._all_entries if e.song_hash == "H1")
    rows = [replace(e, source="beatsaver", ss_stars=0, bl_stars=0),
            replace(e, source="beatsaver", memo_chart_known=False)]
    ps._refresh_entries_from_cached_player_scores(rows, None)
    assert [(e.ss_stars, e.bl_stars) for e in rows] == [(8.5, 8.5), (0, 0)]
    ss = replace(e, ss_stats={"fc": True}, bl_stats={"fc": False})
    bl = replace(e, bl_stats={"fc": True}, ss_stats={"fc": False})
    for svc, col, key, first in (("scoresaber", 49, "ss_fc_desc", ss), ("beatleader", 50, "bl_fc_desc", bl)):
        assert pv._sort_indicator_from_mode("fc_desc", svc)[0] == col
        assert pv._sort_indicator_from_mode(key)[0] == col
        assert pv._sort_entries([ss, bl], key)[0] is first


def test_fc_sort_follows_shown_service(env):
    _, make, _ = env
    w = make()
    _link(w, "ss")
    w._table.sortItems(49, Qt.SortOrder.DescendingOrder)
    w._on_header_clicked(49)
    w._rb_bl.click()
    _settle(w)
    header = w._table.horizontalHeader()
    assert header.sortIndicatorSection() == 50
    assert not w._table.isColumnHidden(50)
    w._rb_ss.click()
    _settle(w)
    assert header.sortIndicatorSection() == 49


@pytest.mark.parametrize("col, other", [(43, 44), (49, 50)])
def test_miss_and_fc_sort_follow_shown_service(env, col, other):
    _, make, _ = env
    w = make()
    _link(w, "ss")
    w._table.showColumn(col)
    w._table.sortItems(col, Qt.SortOrder.AscendingOrder)
    w._on_header_clicked(col)
    w._rb_bl.click()
    _settle(w)
    header = w._table.horizontalHeader()
    assert header.sortIndicatorSection() == other
    assert header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder


@pytest.mark.parametrize("screen", ["snapshot", "maps"])
@pytest.mark.parametrize("service", ["", "scoresaber", "beatleader", "accsaber_reloaded"])
def test_column_groups_and_order(env, screen, service):
    _, make, _ = env
    w = make()
    groups = {title: list(cols) for stack in w._column_groups() for (title, _), cols in stack}
    assert list(groups) == ["General", "BeatSaver", "ScoreSaber", "BeatLeader", "AccSaber Reloaded", "Metrics"]
    choices = w._column_choices(screen, service)
    buttons = [4, 5] if screen == "maps" else []
    assert [c for c in groups["General"] if c in choices] == [0, 1, 2, 3, *buttons, 6, 7, 8, 9, 37]
    assert choices[:choices.index(3) + 1 + len(buttons)] == [0, 1, 2, 3, *buttons]
    # Mods は BeatSaver の直後で、各サービスの列より前
    mods = choices.index(37)
    assert choices[mods - 1] == 39
    assert set(choices[mods + 1:]) == {c for c in choices if c not in (*groups["General"], *groups["BeatSaver"])}
    if service == "accsaber_reloaded":
        assert choices[choices.index(36) + 1] == 45
    else:
        assert 36 not in choices


def test_old_default_order_is_replaced(env):
    _, make, _ = env
    old = list(pv._OLD_DEFAULT_COLUMN_ORDER)
    assert sorted(old) == list(range(pv._COL_COUNT))
    custom = [37, *(c for c in old if c != 37)]
    pv.save_playlist_window_payload({"column_orders": {"maps:": old, "snapshot:scoresaber": custom}})
    w = make()
    assert w._column_orders == {"snapshot:scoresaber": custom}
    w.select_source_tab("maps")
    _settle(w)
    header = w._table.horizontalHeader()
    assert [header.logicalIndex(i) for i in range(pv._COL_COUNT)] == list(pv._DEFAULT_COLUMN_ORDER)


def test_accsaber_mods(env):
    cache, make, _ = env
    pm, nf = "c156e2d8-6852-4488-8e73-927f44e6ed93", "846fabf6-b331-4c26-9964-e0aa648777bc"
    _write(cache / f"accsaber_reloaded_player_scores_{SID}.json", {"scores": [
        {"mapDifficultyId": "a1", "ap": 123, "modifierIds": [pm, nf]}]})
    assert pv._fetch_rl_ap_index(SID)["a1"][4]["mods"] == "PM,NF"
    assert pv.accsaber_mods(["unknown"]) == "??" and pv.accsaber_mods(None) == ""
    w = make()
    _link(w, "ss")
    entry = replace(w._all_entries[0], source="accsaber_reloaded", player_mods="FS", rl_stats=None)
    assert pv._mods_text(entry, "accsaber_reloaded") == ""
    assert pv._mods_text(replace(entry, rl_stats={"mods": "PM"}), "accsaber_reloaded") == "PM"
    # AccSaber の Mods は選択できるが、初期表示には加えない
    w._rb_acc_rl.click()
    _settle(w)
    assert 37 in w._column_choices("snapshot")
    assert w._table.isColumnHidden(37)


@pytest.mark.parametrize("screen", ["snapshot", "maps"])
def test_author_is_hidden_by_default(env, screen):
    """Author は初期表示と「初期表示に戻す」後は非表示。表示項目で選ぶと表示され、保存される。"""
    _, make, _ = env
    w = make()
    _link(w, "ss")
    w.select_source_tab(screen)
    _settle(w)
    author = pv._COL_AUTHOR
    # Snapshot はサービスと Open、Maps は BeatSaver の一覧を確認する
    buttons = [None] if screen == "maps" else [w._rb_ss, w._rb_bl, w._rb_acc_rl, w._rb_open]

    def choose(show):
        def run():
            dlg = QApplication.activeModalWidget()
            if show is None:
                dlg.done(2)
                return
            next(c for c in dlg.findChildren(QCheckBox) if c.property("column") == author).setChecked(show)
            dlg.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save).click()
        QTimer.singleShot(0, run)
        w._btn_columns.click()
        _settle(w)

    for button in buttons:
        if button is not None:
            button.click()
            _settle(w)
        assert author in w._column_choices(screen)
        assert w._table.isColumnHidden(author)
        assert not w._table.isColumnHidden(pv._COL_MAPPER)
        choose(True)
        assert not w._table.isColumnHidden(author)
        assert author in pv.load_playlist_window_payload()["visible_columns"][w._column_key(screen)]
        choose(None)
        assert w._table.isColumnHidden(author)
        assert w._column_key(screen) not in w._visible_columns


def test_saved_author_selection_is_kept(env):
    _, make, _ = env
    pv.save_playlist_window_payload({"visible_columns_rev": 4, "visible_columns": {
        "snapshot:scoresaber": [2, pv._COL_AUTHOR], "maps:": [2, pv._COL_AUTHOR]}})
    w = make()
    _link(w, "ss")
    for screen in ("snapshot", "maps"):
        w.select_source_tab(screen)
        _settle(w)
        assert not w._table.isColumnHidden(pv._COL_AUTHOR)
    w._save_window_state()
    saved = pv.load_playlist_window_payload()["visible_columns"]
    assert saved["snapshot:scoresaber"] == saved["maps:"] == [2, pv._COL_AUTHOR]


@pytest.mark.parametrize("screen", ["snapshot", "maps"])
def test_watched_is_hidden_by_default(env, screen):
    """視聴回数の列は初期表示と「初期表示に戻す」後は非表示。表示項目で選ぶと表示され、保存される。"""
    _, make, _ = env
    w = make()
    _link(w, "ss")
    w.select_source_tab(screen)
    _settle(w)
    watched = pv._COL_BL_MAPS_WATCHED if screen == "maps" else pv._COL_BL_WATCHED
    # Snapshot は BeatLeader と Open（AccSaber などには視聴回数の列が無い）
    buttons = [None] if screen == "maps" else [w._rb_bl, w._rb_open]

    def choose(show):
        def run():
            dlg = QApplication.activeModalWidget()
            if show is None:
                dlg.done(2)
                return
            next(c for c in dlg.findChildren(QCheckBox) if c.property("column") == watched).setChecked(show)
            dlg.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save).click()
        QTimer.singleShot(0, run)
        w._btn_columns.click()
        _settle(w)

    for button in buttons:
        if button is not None:
            button.click()
            _settle(w)
        # Open はサービスに BeatLeader を選んだときに、視聴回数の列が初期表示の対象になる
        if button is not None and button is w._rb_open:
            w._svc_combo.setCurrentIndex(w._svc_combo.findData("beatleader"))
            _settle(w)
            assert w._column_key(screen) == "snapshot:beatleader"
        assert watched in w._column_choices(screen)
        assert w._table.isColumnHidden(watched)
        choose(True)
        assert not w._table.isColumnHidden(watched)
        assert watched in pv.load_playlist_window_payload()["visible_columns"][w._column_key(screen)]
        choose(None)
        assert w._table.isColumnHidden(watched)
        assert w._column_key(screen) not in w._visible_columns


def test_saved_watched_selection_is_kept(env):
    _, make, _ = env
    saved = {"snapshot:beatleader": [2, pv._COL_BL_WATCHED], "maps:": [2, pv._COL_BL_MAPS_WATCHED]}
    pv.save_playlist_window_payload({"visible_columns_rev": 4, "visible_columns": saved})
    w = make()
    _link(w, "ss")
    w._rb_bl.click()
    for screen, col in (("snapshot", pv._COL_BL_WATCHED), ("maps", pv._COL_BL_MAPS_WATCHED)):
        w.select_source_tab(screen)
        _settle(w)
        assert not w._table.isColumnHidden(col)
    w._save_window_state()
    assert pv.load_playlist_window_payload()["visible_columns"] == saved


def _reset_columns(w):
    """表示項目の画面で「初期表示に戻す」を押す。"""
    def run():
        box = QApplication.activeModalWidget().findChild(QDialogButtonBox)
        next(b for b in box.buttons() if box.buttonRole(b) == QDialogButtonBox.ButtonRole.ResetRole).click()
    QTimer.singleShot(0, run)
    w._btn_columns.click()
    _settle(w)


def test_metrics_are_shown_by_default_and_fit(env):
    """Snapshot の初期表示に NJS・NPS・BPM が入り、既定のウィンドウで横スクロールが出ない幅に収まる。"""
    _, make, _ = env
    # 列幅を広げて保存した状態（Miss の幅がサービスで異なる）から始める
    widths = [0] * pv._COL_COUNT
    widths[pv._COL_SONG] = 400
    widths[pv._STATS_START:pv._STATS_END] = [156, 147, 165]
    pv.save_playlist_window_payload({"column_widths_rev": pv._COLUMN_WIDTHS_REV, "snapshot_column_widths": widths})
    w = make()
    _link(w, "ss")
    maps_widths = w._column_widths(w._maps_table)
    njs, nps, bpm = pv._METRIC_COLUMNS.values()
    totals = {}
    for name, button, shown in (("ss", w._rb_ss, [njs, nps, bpm]), ("bl", w._rb_bl, [njs, nps, bpm]),
                                ("rl", w._rb_acc_rl, [njs, nps]), ("open", w._rb_open, [njs, nps])):
        button.click()
        _settle(w)
        key = w._column_key("snapshot")
        for reset in (False, True):
            if reset:
                w._snapshot_table.setColumnWidth(pv._COL_SONG, 400)
                _reset_columns(w)
            assert key not in w._visible_columns
            visible = _visible_in_order(w._table)
            assert visible[-len(shown):] == shown
            assert [c for c in visible if c in (njs, nps, bpm)] == shown
        assert bpm in w._column_choices("snapshot")
        saved = w._saved_column_widths(w._table)
        totals[name] = sum(saved[c] for c in visible)
    # 既定のウィンドウ（1643×880、表示倍率 150%）で一覧に使える幅は 1277
    assert max(totals.values()) <= 1277, totals
    assert totals["ss"] == totals["bl"]
    # Snapshot を初期表示に戻しても、Maps の列幅は変えない
    assert w._column_widths(w._maps_table) == maps_widths


def test_default_layout_restores_snapshot_widths_only(env):
    """「デフォルトレイアウト」はサービスの列幅も既定に戻し、表示項目の選択は変えない。"""
    _, make, _ = env
    w = make()
    _link(w, "ss")
    chosen = [pv._COL_SONG, pv._COL_SS_PP, pv._STATS_START, pv._METRIC_COLUMNS["bpm"], pv._COL_MAPPER]
    w._visible_columns["snapshot:scoresaber"] = list(chosen)
    w._update_table_visual_mode()
    for col in (pv._COL_SS_PP, pv._STATS_START):
        w._table.setColumnWidth(col, 150)
    w._on_default_layout()
    _settle(w)
    assert (w._table.columnWidth(pv._COL_SS_PP), w._table.columnWidth(pv._STATS_START)) == (52, 56)
    assert w._visible_columns["snapshot:scoresaber"] == chosen


def test_hidden_metric_width_is_reset(env):
    """BPM を表示していない AccSaber で初期表示に戻しても、広げた BPM の幅は残らない。"""
    _, make, _ = env
    w = make()
    _link(w, "ss")
    bpm = pv._METRIC_COLUMNS["bpm"]
    w._rb_ss.click()
    _settle(w)
    default = w._saved_column_widths(w._table)[bpm]
    # BPM は右端で余白まで伸びるため、末尾から外してから幅を変える
    w._table.horizontalHeader().setStretchLastSection(False)
    w._table.setColumnWidth(bpm, 150)
    w._table.horizontalHeader().setStretchLastSection(True)
    w._rb_acc_rl.click()
    _settle(w)
    assert w._table.isColumnHidden(bpm) and w._saved_column_widths(w._table)[bpm] == 150
    _reset_columns(w)
    assert pv.load_playlist_window_payload()["snapshot_column_widths"][bpm] == default


@pytest.mark.parametrize("rev", [2, pv._COLUMN_WIDTHS_REV])
def test_old_default_snapshot_widths_are_migrated(env, rev):
    """以前の既定幅のまま保存されていた Song と Miss だけを今の既定幅にする。変更した幅と Maps の幅は残す。"""
    _, make, _ = env
    widths = [50] * pv._COL_COUNT
    widths[pv._COL_SONG] = 215
    widths[pv._STATS_START:pv._STATS_END] = [68, 47, 68]
    pv.save_playlist_window_payload({"column_widths_rev": rev, "snapshot_column_widths": widths,
                                     "maps_column_widths": widths})
    w = make()
    expected = [210, 56, 47, 56] if rev == 2 else [215, 68, 47, 68]
    cols = [pv._COL_SONG, *range(pv._STATS_START, pv._STATS_END)]
    assert [w._snapshot_table._saved_widths[c] for c in cols] == expected
    assert [w._maps_table._saved_widths[c] for c in cols] == [215, 68, 47, 68]
