"""bplist の出力が、画面に表示している行（数・順番・難易度）と一致することの確認。"""
import json
import random

import pytest
from PySide6.QtCore import Qt

from mybeatsaberstats import playlist_view as pv, ss_reweight_history as rh
from mybeatsaberstats.playlist import playlist_maps as pm
from test_playlist_link_refresh import SID, _settle, env  # noqa: F401

A, B, C = "A" * 40, "B" * 40, "C" * 40


def _entry(name, song_hash, difficulty="ExpertPlus", **kwargs):
    values = dict(song_name=name, song_author="", mapper="", song_hash=song_hash, difficulty=difficulty,
                  mode="Standard", stars=5.0, max_pp=0, player_pp=0, cleared=False, nf_clear=False, player_acc=0,
                  player_rank=0, leaderboard_id="", source="scoresaber")
    return pv.MapEntry(**{**values, **kwargs})


def _songs(path):
    return json.loads(path.read_text("utf-8"))["songs"]


def _row(song):
    """bplist の 1 項目を (ハッシュ, モード, 難易度) にする。難易度は 1 つだけのはず。"""
    (diff,) = song["difficulties"]
    return song["hash"], diff["characteristic"], diff["name"]


def _shown(w):
    """表のセルを上から読む（出力の処理は使わない）。"""
    table = w._table
    names = {"E+": "ExpertPlus", "Ex": "Expert", "H": "Hard", "N": "Normal", "Es": "Easy"}
    return [(table.item(r, pv._COL_SONG).data(Qt.ItemDataRole.UserRole).song_hash,
             table.item(r, pv._COL_MODE).toolTip(), names[table.item(r, pv._COL_DIFF).text()])
            for r in range(table.rowCount())]


def _show(w, entries, highest=False):
    w._cb_top_diff_only.setChecked(highest)
    w._set_bs_rating_value(0)
    w._set_bs_votes_value(0)
    w._all_entries = list(entries)
    w._apply_filter()
    _settle(w)


@pytest.fixture
def out(tmp_path, monkeypatch):
    folder = tmp_path / "out"
    folder.mkdir()
    monkeypatch.setattr(pv.QFileDialog, "getExistingDirectory", lambda *a, **k: str(folder))
    monkeypatch.setattr(
        pv.QFileDialog, "getSaveFileName", lambda parent, caption, path, *a: (str(folder / pv.Path(path).name), ""))
    monkeypatch.setattr(pv.PlaylistWindow, "_save_export_dir", lambda self, path: None)
    monkeypatch.setattr(pv.PlaylistWindow, "_show_bplist_covers_dialog", lambda self, *a: None)
    # 知らせのダイアログが開いたら、閉じるのを待たずに失敗にする
    for name in ("information", "critical"):
        monkeypatch.setattr(pv.QMessageBox, name, lambda *a: pytest.fail(str(a[1:])))
    return folder


def _export(w, out, mode="single"):
    for path in out.glob("*.bplist"):
        path.unlink()
    original, w._current_export_split_mode = w._current_export_split_mode, lambda: mode
    try:
        w._on_export()
    finally:
        w._current_export_split_mode = original
    return sorted(out.glob("*.bplist"))


def _varied():
    """列ごとに値がばらつき、同じ曲の難易度が離れる譜面。大文字・小文字の曲名と、値の無い譜面を含む。"""
    rng = random.Random(742)
    entries = []
    for i in range(12):
        name = ("alpha", "Beta", "gamma", "Delta", "épsilon", "曲")[i % 6] + str(i)
        for difficulty in ("ExpertPlus", "Expert", "Hard"):
            def v(high):
                return rng.choice([0, rng.randint(1, high)])
            e = _entry(name, f"{i:040X}", difficulty, song_author=rng.choice(["x", "Y", "z"]),
                       mapper=rng.choice(["m", "N", "o"]), mode=rng.choice(["Standard", "OneSaber"]),
                       stars=1 + rng.randint(0, 9), source_date_ts=1_760_000_000 + rng.randint(0, 60) * 86400,
                       duration_seconds=v(300), player_mods=rng.choice(["", "NF", "DA", "fs"]))
            for prefix in ("ss", "bl"):
                for key in ("player_pp", "player_acc", "player_rank", "stars", "played_at_ts"):
                    setattr(e, f"{prefix}_{key}", v(90))
                setattr(e, f"{prefix}_stats", rng.choice([{}, {"misses": v(20), "fc": rng.random() < 0.5}]))
            e.rl_stats = rng.choice([{}, {"misses": v(20)}])
            e.njs, e.nps, e.bpm = (9 + i, 1.125 * i, 95 + i) if i else (None, None, None)
            e.beatleader_replays_watched = v(50)
            e.bl_leaderboard_id = rng.choice(["", "x"])
            e.beatsaver_upvotes, e.beatsaver_downvotes, e.beatsaver_rating = v(50), v(50), v(90)
            entries.append(e)
    return entries


def test_make_bplist_one_item_per_row():
    rows = [_entry("a", "a" * 40), _entry("b", B, "Hard"), _entry("a", A, "Expert", mode="OneSaber"),
            _entry("a", A, ""), _entry("k", "", "Expert", beatsaver_key="1f"), _entry("k", "", "", beatsaver_key="1f"),
            _entry("none", "")]
    assert pv._make_bplist("t", rows, "i")["songs"] == [
        {"songName": "a", "hash": A, "difficulties": [{"characteristic": "Standard", "name": "ExpertPlus"}]},
        {"songName": "b", "hash": B, "difficulties": [{"characteristic": "Standard", "name": "Hard"}]},
        {"songName": "a", "hash": A, "difficulties": [{"characteristic": "OneSaber", "name": "Expert"}]},
        {"songName": "a", "hash": A},
        {"songName": "k", "key": "1f", "difficulties": [{"characteristic": "Standard", "name": "Expert"}]},
        {"songName": "k", "key": "1f"},
    ]


@pytest.mark.parametrize("highest", [False, True])
def test_buff_nerf_order(env, out, highest):
    """★の増減の順で同じ曲の 2 つの難易度が離れるとき、離れたまま出る。"""
    cache, make, _ = env
    page = "2026-11-06"
    charts = {A: {"Standard": {"Expert+": [[page, 5.0, 7.0]], "Expert": [[page, 5.0, 4.0]]}},
              B: {"Standard": {"Expert+": [[page, 5.0, 6.0]]}}, C: {"Standard": {"Expert+": [[page, 5.0, 4.5]]}}}
    (cache / rh.HISTORY_FILE_NAME).write_text(json.dumps(
        {"pages": {"a": {"date": page, "global": False}}, "charts": charts}), encoding="utf-8")
    w = make()
    w.select_source_tab("snapshot")
    _settle(w)
    _show(w, [_entry("a", A, "Expert"), _entry("a", A), _entry("b", B), _entry("c", C)], highest)
    w._reweight_combo.setCurrentIndex(w._reweight_combo.findData("2026-11"))
    ep, ex = "ExpertPlus", "Expert"
    buff = [(A, ep), (B, ep), (C, ep)] + ([] if highest else [(A, ex)])
    for order, expected in ((Qt.SortOrder.DescendingOrder, buff), (Qt.SortOrder.AscendingOrder, buff[::-1])):
        w._table.horizontalHeader().setSortIndicator(pv._STAR_DELTA_COL, order)
        _settle(w)
        (path,) = _export(w, out)
        got = [_row(song) for song in _songs(path)]
        assert got == _shown(w) == [(h, "Standard", d) for h, d in expected]


@pytest.mark.parametrize("maps", [False, True])
def test_every_column_matches_screen(env, out, maps):
    """どの列で並べても（続けて並べ替えた後の同順位も含めて）、出力は画面の行と同じ順になる。"""
    _, make, _ = env
    w = make()
    w.select_source_tab("maps" if maps else "snapshot")
    _settle(w)
    _show(w, _varied())
    header = w._table.horizontalHeader()
    for col in range(header.count()):
        for order in (Qt.SortOrder.DescendingOrder, Qt.SortOrder.AscendingOrder):
            header.setSortIndicator(col, order)
            shown = _shown(w)
            (path,) = _export(w, out)
            assert len(shown) == 36 and [_row(song) for song in _songs(path)] == shown, col


@pytest.mark.parametrize("mode", ["star", "category", "week", "month"])
def test_split_files_keep_screen_order(env, out, mode):
    _, make, _ = env
    w = make()
    w.select_source_tab("snapshot")
    _settle(w)
    entries = _varied()
    for i, e in enumerate(entries):
        e.acc_category = ("true", "standard", "tech")[i % 3]
    _show(w, entries)
    w._table.horizontalHeader().setSortIndicator(pv._STATS_START, Qt.SortOrder.DescendingOrder)
    shown = _shown(w)
    paths = _export(w, out, mode)
    files = [[_row(song) for song in _songs(path)] for path in paths]
    assert len(files) > 1 and sorted(sum(files, [])) == sorted(shown)
    for rows in files:
        assert rows == [row for row in shown if row in rows]


def test_export_while_rendering(env, out):
    _, make, _ = env
    w = make()
    w.select_source_tab("snapshot")
    _settle(w)
    w._table.horizontalHeader().setSortIndicator(pv._COL_SS_PP, Qt.SortOrder.DescendingOrder)
    w._all_entries = [_entry(f"s{i}", f"{i:040X}", ss_player_pp=float(i * 7 % 500)) for i in range(500)]
    w._apply_filter()
    assert w._table_render_active
    (path,) = _export(w, out)
    got = [_row(song) for song in _songs(path)]
    _settle(w)
    assert len(got) == 500 and got == _shown(w)
    assert [int(h, 16) * 7 % 500 for h, _, _ in got] == list(range(499, -1, -1))


# 並びを Batch に保存できない列と、並べ替えの対象でない列
_NO_BATCH = {pv._COL_COVER, pv._COL_MEMO, pv._COL_ONECLICK, pv._COL_DELETE}


@pytest.mark.parametrize("source", ["ss", "bs"])
def test_batch_sort_matches_columns(env, source):
    """Batch の並びは、同じ見出しで並べた画面と同じ値の順になる（同順位の中の順は比べない）。"""
    _, make, _ = env
    w = make()
    w.select_source_tab("maps" if source == "bs" else "snapshot")
    _settle(w)
    entries = _varied()
    _show(w, entries)
    table, header = w._table, w._table.horizontalHeader()
    counts = pv._build_bl_mapper_played_counts(entries)
    for col in range(pv._COL_COUNT):
        if col in _NO_BATCH or (source == "bs" and col in pv._METRIC_COLUMNS.values()):
            continue
        for order in (Qt.SortOrder.DescendingOrder, Qt.SortOrder.AscendingOrder):
            header.setSortIndicator(col, order)
            cells = {id(table.item(r, pv._COL_SONG).data(Qt.ItemDataRole.UserRole)): table.item(r, col)
                     for r in range(table.rowCount())}

            def value(e):
                item = cells[id(e)]
                return item._v if isinstance(item, pv._NumItem) else item.text()

            screen = [value(e) for e in w._displayed_entries()]
            cfg = pv._BatchConfig(label="x", filename_base="", source=source, highest_diff_only=False,
                                  show_cleared=True, show_nf=True, show_unplayed=True, star_min=0, star_max=20,
                                  sort_mode=w._current_sort_mode())
            batch = [value(e) for e in pv._apply_config_filter(entries, cfg, counts)]
            assert len(screen) == len(entries) and batch == screen, (col, cfg.sort_mode)


@pytest.mark.parametrize("split", ["single", "star", "category", "week", "month"])
def test_batch_files_one_item_per_row(tmp_path, split):
    entries = pv._sort_entries(_varied(), "ss_miss_desc")
    for i, e in enumerate(entries):
        e.acc_category = ("true", "standard", "tech")[i % 3]
    cfg = pv._BatchConfig(label="x", filename_base="", source="ss", split_mode=split, sort_mode="ss_miss_desc")
    saved, errors = [], []
    pv._write_config_files(entries, cfg, tmp_path, saved, errors, {})
    files = [[_row(song) for song in _songs(tmp_path / name)] for name in saved]
    rows = [(e.song_hash, e.mode, e.difficulty) for e in entries]
    assert not errors and sorted(sum(files, [])) == sorted(rows)
    for got in files:
        assert got == [row for row in rows if row in got]
    assert all("SSMissDesc" in name for name in saved)


@pytest.mark.parametrize("col", sorted(pv._EXTRA_SORT_COLUMNS.values()))
def test_sort_kept_after_visiting_maps(env, monkeypatch, col):
    """Miss・Mods・DL・Del で並べてからマップのタブへ移って戻っても、並びが変わらない。"""
    _, make, _ = env
    monkeypatch.setattr(pv.PlaylistWindow, "_is_beatsaver_entry_installed", lambda self, e: e.song_hash[-1] in "135")
    monkeypatch.setattr(pv.PlaylistWindow, "_can_delete_beatsaver_entry", lambda self, e: e.song_hash[-1] in "135")
    w = make()
    w.select_source_tab("snapshot")
    _settle(w)
    _show(w, _varied())
    header = w._table.horizontalHeader()
    for order in (Qt.SortOrder.DescendingOrder, Qt.SortOrder.AscendingOrder):
        header.setSortIndicator(col, order)
        w._on_header_clicked(col)
        before = (header.sortIndicatorSection(), header.sortIndicatorOrder(), _shown(w))
        w.select_source_tab("maps")
        _settle(w)
        w.select_source_tab("snapshot")
        _settle(w)
        assert (header.sortIndicatorSection(), header.sortIndicatorOrder(), _shown(w)) == before


def test_reopen_keeps_rows(env, tmp_path, monkeypatch):
    """同じ hash の項目が複数ある bplist を開き直しても、行が欠けず順番も変わらない。"""
    monkeypatch.setattr(pm, "_enrich_entries_with_beatsaver_cache", lambda entries: entries)
    rows = [_entry("S1", "H1"), _entry("b", B, "Hard"), _entry("S1", "H1", "Expert"), _entry("S2", "H2"),
            _entry("b", B, "Easy"), _entry("S1", "H1", "Hard", mode="OneSaber")]
    path = tmp_path / "x.bplist"
    path.write_text(json.dumps(pv._make_bplist("t", rows)), encoding="utf-8")
    want = [(e.song_hash, e.mode, e.difficulty) for e in rows]
    for service in ("scoresaber", "beatleader", "accsaber_rl", "none"):
        got = pv.load_bplist_maps(path, service, SID)
        assert [(e.song_hash, e.mode, e.difficulty) for e in got] == want, service


@pytest.mark.parametrize("source,period", [("ss", "2026-11"), ("bs", "v3")])
def test_batch_reweight_roundtrip(env, out, monkeypatch, source, period):
    from mybeatsaberstats.playlist import batch_config as bc
    cache, make, _ = env
    path = cache / "batch_configs.json"
    monkeypatch.setattr(pv, "_save_playlist_batch_configs", lambda configs: bc.save_playlist_batch_configs(configs, path))
    monkeypatch.setattr(pv.QMessageBox, "question", lambda *a: pytest.fail("unexpected prompt"))
    day = "2026-11-06"
    charts = {h: {"Standard": {"Expert+": [[day, 5, n]]}} for h, n in [(A, 6), (B, 4), (C, 5)]}
    (cache / rh.HISTORY_FILE_NAME).write_text(json.dumps(
        {"pages": {"p": {"date": day, "global": False}}, "charts": charts}), encoding="utf8")
    stars = tuple({(h, "Standard"): {"Expert+": n} for h, n in zip((A, B, C), values)}
                  for values in [(5, 5, 5), (4, 6, 5)])
    monkeypatch.setattr(pv, "load_stars", lambda d: stars)
    w = make()
    w.select_source_tab("maps" if source == "bs" else "snapshot")
    _settle(w)
    entries = [_entry("a", A), _entry("b", B), _entry("c", C), _entry("d", "D" * 40)]
    _show(w, entries)
    w._rb_exp_single.setChecked(True)
    w._reweight_combo.setCurrentIndex(w._reweight_combo.findData(period))
    for order in (Qt.SortOrder.DescendingOrder, Qt.SortOrder.AscendingOrder):
        w._table.horizontalHeader().setSortIndicator(pv._STAR_DELTA_COL, order)
        _settle(w)
        w._add_to_batch()
        cfg = bc.load_playlist_batch_configs(path)[-1]
        assert cfg.source == source and cfg.reweight_period == period and period in cfg.display_text()
        rows = pv._apply_config_filter(entries, cfg)
        saved, errors = [], []
        pv._write_config_files(rows, cfg, out, saved, errors, {})
        assert not errors and period in saved[0]
        assert [_row(song) for song in _songs(out / saved[0])] == _shown(w)
        assert len(rows) == 4 and rows[-1].song_name == "d"
    assert len(list(out.glob("*.bplist"))) == 2
    w._reweight_combo.setCurrentIndex(0)
    w._cb_top_diff_only.setChecked(True)
    w.select_source_tab("snapshot" if source == "bs" else "maps")
    monkeypatch.setattr(w, "_load_data", lambda **kw: None)
    w._batch_queue_list.setCurrentRow(0)
    w._batch_restore_selected()
    assert w._reweight_period() == period and w._current_sort_mode() == "reweight_desc"
    assert w._is_maps_tab() == (source == "bs")
    assert not w._cb_top_diff_only.isChecked()
    assert not w._table.isColumnHidden(pv._STAR_DELTA_COL)
    cfg.reweight_period = "1999-01"
    with pytest.raises(ValueError):
        pv._apply_config_filter(entries, cfg)
