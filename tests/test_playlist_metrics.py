"""プレイリストの譜面情報は曲・モード・難易度を照合する。"""
from dataclasses import replace

from mybeatsaberstats import beatsaver_cache as bs, playlist_view as pv
from mybeatsaberstats.playlist import playlist_snapshot as ps
from test_playlist_link_refresh import SID, _bl_map, _link, _write, env  # noqa: F401


def test_playlist_chart_metrics(env):
    cache, make, _ = env
    boards = []
    for i, (mode, name) in enumerate([("Standard", "ExpertPlus"), ("Standard", "Hard"), ("OneSaber", "Hard")]):
        board = _bl_map(8)
        board["song"]["bpm"] = 153.25
        board["difficulty"].update(modeName=mode, difficultyName=name, njs=9 + i, nps=2.125 + i)
        boards.append(board)
    _write(cache / "beatleader_ranked_maps.json", {"pages": [{"data": {"data": boards}}]})
    w = make()
    _link(w, "ss")
    cols = set(pv._METRIC_COLUMNS.values())
    for service in pv._SCORE_SERVICES:
        assert cols <= set(w._column_choices("snapshot", service))
    assert cols <= set(w._column_choices("maps"))
    assert not any(w._table.isColumnHidden(c) for c in cols)  # ScoreSaber の初期表示に含まれる
    e = next(e for e in w._all_entries if e.song_hash == "H1")
    assert (e.njs, e.nps, e.bpm) == (9, 2.125, 153.25)
    blank = replace(e, njs=None, nps=None, bpm=None, source="open")
    rows = [replace(blank, mode=m, difficulty="Hard") for m in ("Standard", "OneSaber", "Lawless")]
    ps._refresh_snapshot_entries_service_columns(rows, SID)
    assert [(x.njs, x.nps, x.bpm) for x in rows] == [(10, 3.125, 153.25), (11, 4.125, 153.25), (None, None, 153.25)]
    assert pv._sort_entries([rows[1], e], "njs_asc") == [e, rows[1]]
    assert pv._metric_value(replace(e, memo_chart_known=False), "nps") is None
    for bad in ("nan", -1, "inf", True, None, 0):
        assert pv._metric(bad) is None


def test_beatsaver_version_and_mode():
    version = {"hash": "H1", "diffs": [
        {"characteristic": "OneSaber", "difficulty": "Expert", "njs": 21, "nps": 10},
        {"characteristic": "Standard", "difficulty": "Expert", "njs": 17.5, "nps": 7.1}]}
    payload = {"versions": [{"hash": "other"}, version], "metadata": {"bpm": 120}}
    meta = bs._meta_from_map_payload(payload, "h1")
    assert meta["beatsaver_charts"]["Standard:Expert"] == {"njs": 17.5, "nps": 7.1}
    assert "beatsaver_charts" not in bs._meta_from_map_payload(payload, "missing")


def test_partial_chart_update(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "_CACHE_PATH", tmp_path / "meta.json")
    key = "A" * 40
    chart = "Standard:Expert"
    old = {"hash": key, "beatsaver_bpm": 120, "beatsaver_charts": {chart: {"njs": 18, "nps": 7}}}
    partial = {"hash": key, "beatsaver_charts": {chart: {"njs": None, "nps": 7.5}}}
    bs.upsert_beatsaver_meta_cache([old, partial])
    assert bs.load_beatsaver_meta_cache()[key]["beatsaver_charts"][chart] == {"njs": 18, "nps": 7.5}
    monkeypatch.setattr(bs, "_fetch_beatsaver_maps_by_hashes", lambda *_: {key: partial})
    bs.update_beatsaver_meta_cache([key], session=object())
    saved = bs.load_beatsaver_meta_cache()[key]
    assert saved["beatsaver_bpm"] == 120
    assert saved["beatsaver_charts"][chart] == {"njs": 18, "nps": 7.5}


def test_metric_cells_and_missing_points(env):
    _, make, _ = env
    w = make()
    _link(w, "ss")
    e = replace(w._all_entries[0], njs=19.99, nps=9.428, bpm=169.96,
                ss_player_pp=0, ss_stats=None, bl_player_pp=0, bl_stats=None, rl_ap_value=0)
    w._snapshot_pp_mode = pv.ss_realm.PPV3
    for table in (w._snapshot_table, w._maps_table):
        table.setSortingEnabled(False)
        table.setRowCount(2)
        w._row_populator(table, {}, table is w._maps_table)(0, e)
        w._populate_metrics(table, 1, replace(e, nps=9.422))
        cols = list(pv._METRIC_COLUMNS.values())
        assert [table.item(0, c).text() for c in cols] == ["20", "9.4", "170"]
        assert table.item(1, cols[1]).text() == "9.4"
        assert table.item(1, cols[1]) < table.item(0, cols[1])
        for c in (pv._COL_SS_PP, pv._COL_BL_PP, pv._COL_RL_AP, pv._COL_ACC_AP):
            assert table.item(0, c).text() == "-"
        for c in cols:
            table.showColumn(c)
        assert table.horizontalHeader().stretchLastSection()
        widths = w._column_widths(table)
        assert all(0 < widths[c] < 58 for c in cols[:2])
        widths[cols[0]] = 83
        w._apply_column_widths(table, widths)
        assert table.columnWidth(cols[0]) == 83
