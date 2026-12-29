"""プレイリストの読み込みの高速化で、表示する内容が変わらないことの確認。

一覧を先に表示して各サービスの列を後から埋める間に操作しても、最後の表示が普通に読み込んだときと同じになること、
保存した内容の使い回しが元のファイルの更新に追従することを確かめる。通信はしない。
"""
from __future__ import annotations

import gc
import json
import os
import threading

import pytest
import requests
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from mybeatsaberstats import accsaber_reloaded as acc
from mybeatsaberstats import beatsaver_cache
from mybeatsaberstats import playlist_view as pv
from mybeatsaberstats import ss_realm
from mybeatsaberstats.playlist import gc_pause, score_files
from test_playlist_link_refresh import SID, _settle, _ss_map, _take_snapshot, _write, env  # noqa: F401


@pytest.fixture(autouse=True)
def _fresh_memory(monkeypatch):
    monkeypatch.setattr(score_files, "_memory", type(score_files._memory)())
    monkeypatch.setattr(beatsaver_cache, "_parsed_cache", None)

    def _blocked(self, request, **_kwargs):
        raise requests.ConnectionError(f"テスト中の通信: {request.url}")

    monkeypatch.setattr(requests.Session, "send", _blocked)


# ── スコアファイルの使い回し ─────────────────────────────────────────


def _bl_scores(path, pp: float) -> None:
    _write(path, {"scores": {"b1": {
        "id": 7, "pp": pp, "accuracy": 0.9, "unused": "x" * 50,
        "leaderboard": {"id": "b1", "song": {"hash": "H1", "name": "S1"},
                        "difficulty": {"difficultyName": "Expert", "modeName": "Standard"}},
    }}})


def test_score_file_is_reused_until_updated(tmp_path):
    path = tmp_path / "bl.json"
    _bl_scores(path, 100.0)
    first = score_files.load_scores(path, "bl_scores")
    assert first["b1"]["pp"] == 100.0
    assert first["b1"]["leaderboard"]["song"]["hash"] == "H1"
    assert score_files.load_scores(path, "bl_scores") is first
    _bl_scores(path, 200.0)
    assert score_files.load_scores(path, "bl_scores")["b1"]["pp"] == 200.0


@pytest.mark.parametrize("broken", [None, "{", '{"version": 1}', "rows"])
def test_index_file_after_restart(tmp_path, broken):
    """再起動後は絞り込んだファイルを使用する。壊れていても元の JSON から同じ値を作り直す。"""
    path = tmp_path / "bl.json"
    _bl_scores(path, 100.0)
    first = dict(score_files.load_scores(path, "bl_scores"))
    index = score_files.index_path(path)
    if broken == "rows":
        data = json.loads(index.read_text(encoding="utf-8"))
        data["rows"] = [["b1"], 3]
        broken = json.dumps(data)
    if broken is not None:
        index.write_text(broken, encoding="utf-8")
    score_files._memory.clear()
    assert dict(score_files.load_scores(path, "bl_scores")) == first
    assert json.loads(index.read_text(encoding="utf-8"))["rows"][0][0] == "b1"


def test_missing_or_broken_score_file(tmp_path):
    assert score_files.load_scores(tmp_path / "none.json", "bl_scores") == {}
    path = tmp_path / "broken.json"
    path.write_text("{", encoding="utf-8")
    assert score_files.load_scores(path, "bl_scores") == {}
    assert not score_files.index_path(path).exists()


def test_beatsaver_meta_cache_copy(tmp_path, monkeypatch):
    """返り値を書き換えても、使い回している内容は変わらない。ファイルの更新は反映する。"""
    path = tmp_path / "beatsaver.json"
    monkeypatch.setattr(beatsaver_cache, "_CACHE_PATH", path)
    assert beatsaver_cache.load_beatsaver_meta_cache() == {}
    _write(path, {"entries": {"AA": {"key": "1"}}})
    first = beatsaver_cache.load_beatsaver_meta_cache()
    expected = json.loads(json.dumps(first))
    assert expected
    for entry in first.values():
        entry["key"] = "changed"
    first.clear()
    assert beatsaver_cache.load_beatsaver_meta_cache() == expected
    _write(path, {"entries": {"AA": {"key": "2"}}})
    assert [e["key"] for e in beatsaver_cache.load_beatsaver_meta_cache().values()] == ["2"]


# ── AccSaber の保存済み情報 ─────────────────────────────────────────


@pytest.fixture
def acc_file(tmp_path, monkeypatch):
    path = tmp_path / "accsaber_reloaded_maps.json"
    monkeypatch.setattr(acc, "_ALL_MAPS_CACHE_FILE", path)
    monkeypatch.setattr(acc, "_recent_batch_checked_at", 0.0)
    calls: list = []
    monkeypatch.setattr(acc, "_iter_recent_batches_since", lambda since, session: calls.append(since) or [])
    return path, calls


def _hours_ago(hours: float) -> str:
    from datetime import datetime, timedelta, timezone

    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_accsaber_is_checked_only_when_stale(acc_file, monkeypatch):
    path, calls = acc_file
    _write(path, {"fetched_at": _hours_ago(1), "maps": []})
    assert acc.update_all_maps_cache_if_stale() is False
    _write(path, {"fetched_at": _hours_ago(500), "batches_merged_at": _hours_ago(2), "maps": []})
    assert acc.update_all_maps_cache_if_stale() is False
    assert calls == []
    _write(path, {"fetched_at": _hours_ago(30), "maps": []})
    assert acc.update_all_maps_cache_if_stale() is False
    assert len(calls) == 1
    # 再起動しても（メモリ上の歯止めが無くても）、24 時間は確認し直さない
    monkeypatch.setattr(acc, "_recent_batch_checked_at", 0.0)
    assert acc.update_all_maps_cache_if_stale() is False
    assert len(calls) == 1


def test_accsaber_failed_check_is_retried(acc_file, monkeypatch):
    path, _calls = acc_file
    _write(path, {"fetched_at": _hours_ago(30), "maps": []})
    monkeypatch.setattr(acc, "log_api_failure", lambda *a, **k: None)

    def _fail(since, session):
        raise requests.ConnectionError("x")

    monkeypatch.setattr(acc, "_iter_recent_batches_since", _fail)
    assert acc.update_all_maps_cache_if_stale() is False
    assert not acc._batch_check_file().exists()


@pytest.mark.parametrize("complete", [True, False])
def test_accsaber_first_fetch_is_stored(acc_file, monkeypatch, complete):
    path, _calls = acc_file
    maps = [{"id": "m1"}]
    monkeypatch.setattr(acc, "fetch_all_maps_full", lambda session, on_progress=None: maps)
    monkeypatch.setattr(acc, "_is_full_fetch_complete", lambda _maps: complete)
    monkeypatch.setattr(acc, "_record_full_fetch_result", lambda _result: None)
    assert acc.fetch_and_store_all_maps(requests.Session()) == maps
    assert path.exists() is complete


# ── 列が埋まる前の操作 ───────────────────────────────────────────────


class _Gate:
    """サービス列を埋める処理を、open() まで待たせる。"""

    def __init__(self, monkeypatch) -> None:
        self.event = threading.Event()
        self.event.set()
        self.waiting = threading.Event()
        original = pv._refresh_snapshot_entries_service_columns

        def _wait(*args, **kwargs):
            original(*args, **kwargs)
            self.waiting.set()
            assert self.event.wait(20)

        monkeypatch.setattr(pv, "_refresh_snapshot_entries_service_columns", _wait)

    def close(self) -> None:
        self.event.clear()
        self.waiting.clear()

    def open(self) -> None:
        self.event.set()


@pytest.fixture
def gate(monkeypatch):
    g = _Gate(monkeypatch)
    yield g
    g.open()


def _texts(w) -> list:
    t = w._table
    return [[t.item(r, c).text() if t.item(r, c) is not None else None for c in range(t.columnCount())]
            for r in range(t.rowCount())]


def _load(w, source: str) -> None:
    {"ss": w._rb_ss, "bl": w._rb_bl, "acc": w._rb_acc_rl}[source].setChecked(True)
    w._btn_load.click()
    _settle(w)


def _load_list_only(w, gate, source: str) -> None:
    """一覧を表示し、各サービスの列がまだ空の状態にする。"""
    gate.close()
    {"ss": w._rb_ss, "bl": w._rb_bl, "acc": w._rb_acc_rl}[source].setChecked(True)
    w._btn_load.click()
    for _ in range(500):
        if gate.waiting.is_set() and w._btn_load.isEnabled() and w._progress_dlg is None and not w._render_jobs:
            return
        QTest.qWait(10)
    raise AssertionError("一覧が表示されない")


def test_list_is_shown_before_columns(env, gate):  # noqa: F811
    _cache, make, _loads = env
    w = make()
    _load(w, "ss")
    expected = _texts(w)
    _load_list_only(w, gate, "ss")
    blank = _texts(w)
    assert [row[pv._COL_SONG] for row in blank] == [row[pv._COL_SONG] for row in expected]
    assert {row[pv._COL_SS_PP] for row in blank} == {None}
    assert not w._btn_export.isEnabled()
    assert w._columns_status_label.isVisible()
    gate.open()
    _settle(w)
    assert _texts(w) == expected
    assert w._btn_export.isEnabled()
    assert not w._columns_status_label.isVisible()


def test_sort_filter_search_before_columns(env, gate):  # noqa: F811
    """列が埋まる前に並べ替え・絞り込み・検索をしても、埋まった後に同じ操作をした結果と一致する。"""
    _cache, make, _loads = env
    w = make()
    header = lambda: w._table.horizontalHeader()  # noqa: E731

    def _operate(section, order, search, star_min):
        w._table.sortItems(section, order)
        header().setSortIndicator(section, order)
        w._search_edit.setText(search)
        w._star_min.setValue(star_min)

    for section, order, search, star_min in (
        (pv._COL_SS_PP, Qt.SortOrder.DescendingOrder, "", 0.0),
        (pv._COL_SS_PP, Qt.SortOrder.AscendingOrder, "", 0.0),
        (pv._COL_SS_STARS, Qt.SortOrder.DescendingOrder, "", 0.0),
        (pv._COL_BL_ACC, Qt.SortOrder.AscendingOrder, "", 0.0),
        (pv._COL_SS_STARS, Qt.SortOrder.AscendingOrder, "s2", 0.0),
        (pv._COL_SS_STARS, Qt.SortOrder.AscendingOrder, "", 9.0),
    ):
        _load(w, "ss")
        _operate(section, order, search, star_min)
        QTest.qWait(300)
        _settle(w)
        expected = _texts(w)
        assert expected
        _load_list_only(w, gate, "ss")
        _operate(section, order, search, star_min)
        QTest.qWait(300)
        gate.open()
        _settle(w)
        assert _texts(w) == expected, (section, order, search, star_min)


@pytest.mark.parametrize("second", ["bl", "acc", "ss"])
def test_switch_source_before_columns(env, gate, second):  # noqa: F811
    """列が埋まる前に別の一覧を読み込んでも、前の一覧の値が混ざらない。"""
    cache, make, _loads = env
    w = make()
    _load_list_only(w, gate, "ss")
    # 1 回目の値は 100 のまま待たせておき、2 回目は 200 で読み込む
    _take_snapshot(cache, 200.0)
    first_event, gate.event = gate.event, threading.Event()
    gate.event.set()
    _load(w, second)
    expected, entries = _texts(w), [e.to_dict() for e in w._all_entries]
    assert any(e.ss_player_pp == 200.0 for e in w._all_entries)
    first_event.set()
    QTest.qWait(300)
    _settle(w)
    assert _texts(w) == expected
    assert [e.to_dict() for e in w._all_entries] == entries


def test_switch_tab_before_columns(env, gate):  # noqa: F811
    """列が埋まる前に Maps タブへ移動して戻っても、列は埋まり、Maps の表に行が混ざらない。"""
    _cache, make, _loads = env
    w = make()
    _load(w, "ss")
    expected = _texts(w)
    _load_list_only(w, gate, "ss")
    w.select_source_tab("maps")
    gate.open()
    QTest.qWait(300)
    assert w._table.rowCount() == 0
    w.select_source_tab("snapshot")
    _settle(w)
    assert _texts(w) == expected


def test_pp_mode_change_before_columns(env, gate):  # noqa: F811
    """列が埋まる前に PPv2 / PPv3 を切り替えても、切り替え後の方式で読み込んだ結果になる。"""
    cache, make, _loads = env
    score = {"pp": 333.0, "baseScore": 900, "modifiers": "", "rank": 1, "timeSet": "2026-12-20T00:00:00Z"}
    path = cache / ss_realm.PPV3_CACHE_DIR_NAME / f"scoresaber_player_scores_{SID}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["scores"]["1"]["score"] = score
    _write(path, data)
    w = make()
    _load_list_only(w, gate, "ss")
    ss_realm.save_mode(ss_realm.PPV3)
    w._on_pp_mode_changed()
    gate.open()
    _settle(w)
    switched = _texts(w)
    assert w._snapshot_pp_mode == ss_realm.PPV3
    assert max(e.ss_player_pp for e in w._all_entries) == 333.0
    _load(w, "ss")
    assert _texts(w) == switched


def test_canceled_load_does_not_replace_list(env, monkeypatch):  # noqa: F811
    """中止した読み込みの結果が遅れて届いても、次に読み込んだ一覧を置き換えない。"""
    _cache, make, _loads = env
    w = make()
    release, returned, original = threading.Event(), threading.Event(), pv.load_ss_maps

    def _slow(*args, **kwargs):
        entries = original(*args, **kwargs)
        release.wait(20)
        returned.set()
        return entries

    monkeypatch.setattr(pv, "load_ss_maps", _slow)
    w._rb_ss.setChecked(True)
    w._btn_load.click()
    QTest.qWait(50)
    w._progress_dlg.canceled.emit()  # キャンセルボタンと同じ
    QTest.qWait(20)
    _load(w, "bl")
    expected = _texts(w)
    release.set()
    assert returned.wait(20)
    QTest.qWait(200)
    _settle(w)
    assert _texts(w) == expected
    assert all(e.source == "beatleader" for e in w._all_entries)


def test_columns_failure_keeps_list(env, monkeypatch):  # noqa: F811
    _cache, make, _loads = env
    errors: list = []
    monkeypatch.setattr(pv.QMessageBox, "critical", staticmethod(lambda *a: errors.append(a[-1])))

    def _fail(*_args, **_kwargs):
        raise RuntimeError("列の失敗")

    w = make()
    original = pv._refresh_snapshot_entries_service_columns
    monkeypatch.setattr(pv, "_refresh_snapshot_entries_service_columns", _fail)
    _load(w, "ss")
    assert errors == ["列の失敗"]
    assert w._table.rowCount() == 2
    # 値の揃っていない一覧は、出力も使い回しもしない
    assert not w._btn_export.isEnabled()
    assert not w.can_reuse_filter_preset_source("ss")
    monkeypatch.setattr(pv, "_refresh_snapshot_entries_service_columns", original)
    _load(w, "ss")
    assert w._btn_export.isEnabled()
    assert w.can_reuse_filter_preset_source("ss")


def test_accsaber_update_is_shown(env, monkeypatch):  # noqa: F811
    """保存済みの全マップが裏の確認で更新されたら、表示中の一覧にも反映する。"""
    cache, make, _loads = env
    path = cache / "accsaber_reloaded_maps.json"
    checks: list = []

    def _update():
        checks.append(1)
        if len(checks) > 1:
            return False
        data = json.loads(path.read_text(encoding="utf-8"))
        data["maps"][0]["difficulties"][0]["complexity"] = 7.5
        _write(path, data)
        return True

    monkeypatch.setattr(acc, "update_all_maps_cache_if_stale", _update)
    w = make()
    _load(w, "ss")
    for _ in range(200):
        if any(e.rl_complexity_value == 7.5 for e in w._all_entries) and not w._render_jobs:
            break
        QTest.qWait(20)
    row = next(r for r in _texts(w) if r[pv._COL_SONG] == "S1")
    assert row[pv._COL_RL_COMPLEXITY] == "7.5"


def test_ap_is_fetched_again_without_score_file(env, monkeypatch):  # noqa: F811
    """AccSaber のスコアが保存されていないプレイヤーの AP は、読み込むたびに取得し直す。"""
    cache, _make, _loads = env
    (cache / f"accsaber_reloaded_player_scores_{SID}.json").unlink()
    ap = [10.0]
    monkeypatch.setattr(pv, "_fetch_rl_ap_index", lambda steam_id, session=None: {"a1": (ap[0], 1, 0, 90.0)})
    assert pv.load_accsaber_reloaded_maps(SID, check_new_batches=False)[0].acc_rl_ap == 10.0
    ap[0] = 20.0
    assert pv.load_accsaber_reloaded_maps(SID, check_new_batches=False)[0].acc_rl_ap == 20.0


def test_sort_ties_before_columns(env, gate):  # noqa: F811
    """列が空の間に続けて並べ替えても、値が同じ行の順は、埋まった後に同じ操作をしたときと一致する。"""
    cache, make, _loads = env
    boards = {str(i): _ss_map(i, stars) for i, stars in ((1, 5.0), (2, 9.0), (3, 7.0), (4, 9.0), (5, 6.0))}
    for folder in (cache, cache / ss_realm.PPV3_CACHE_DIR_NAME):
        _write(folder / "scoresaber_ranked_maps.json", {"leaderboards": boards})
    w = make()
    header = w._snapshot_table.horizontalHeader()

    def _sort_twice():
        for section, order in ((pv._COL_SS_STARS, Qt.SortOrder.DescendingOrder), (pv._COL_SS_PP, Qt.SortOrder.DescendingOrder)):
            header.setSortIndicator(section, order)

    header.setSortIndicator(pv._COL_SONG, Qt.SortOrder.AscendingOrder)
    _load(w, "ss")
    _sort_twice()
    expected = [row[pv._COL_SONG] for row in _texts(w)]
    assert expected == ["S1", "S2", "S4", "S3", "S5"]
    header.setSortIndicator(pv._COL_SONG, Qt.SortOrder.AscendingOrder)
    _load_list_only(w, gate, "ss")
    _sort_twice()
    gate.open()
    _settle(w)
    assert [row[pv._COL_SONG] for row in _texts(w)] == expected


def test_close_before_columns(env, gate):  # noqa: F811
    """列が埋まる前に閉じて開き直しても、空の値を「-」と表示せず、列が埋まる。"""
    _cache, make, _loads = env
    w = make()
    _load(w, "ss")
    expected = _texts(w)
    _load_list_only(w, gate, "ss")
    w.close()
    w._snapshot_restore_generation += 1  # アプリの終了と同じく、裏の読み込みの結果は届かない
    restored = make()
    for _ in range(500):
        if restored._table.rowCount() and not restored._render_jobs:
            break
        QTest.qWait(10)
    assert {row[pv._COL_SS_PP] for row in _texts(restored)} == {None}
    gate.open()
    _settle(restored)
    assert _texts(restored) == expected


def test_player_change_before_columns(env, gate):  # noqa: F811
    """列が埋まる前にプレイヤーと PP の方式が変わっても、2 人の値が混ざらない。"""
    _cache, make, _loads = env
    w = make()
    _load_list_only(w, gate, "bl")
    w._steam_id = "8"
    ss_realm.save_mode(ss_realm.PPV3)
    w._on_pp_mode_changed()
    gate.open()
    _settle(w)
    entry = next(e for e in w._all_entries if e.song_hash == "H1")
    assert (entry.player_pp, entry.bl_player_pp) == (100.0, 100.0)


def test_star_change_on_maps_tab_is_filtered(env):  # noqa: F811
    """Maps タブの表示中に★が変わったら、Snapshot タブに戻ったときに絞り込み直す。"""
    _cache, make, _loads = env
    w = make()
    _load(w, "ss")
    w._star_min.setValue(9.0)
    _settle(w)
    assert w._table.rowCount() == 1
    w.select_source_tab("maps")
    changed = pv._clone_entries(w._snapshot_all_entries)
    for e in changed:
        e.stars = e.ss_stars = 3.0
    w._apply_refreshed_values(changed, refill_all=True)
    assert w._snapshot_refilter_needed


def test_render_error_does_not_stop_sort_and_gc(env, monkeypatch):  # noqa: F811
    _cache, make, _loads = env
    w = make()
    _load(w, "ss")
    entries = list(w._all_entries)

    def _fail(*_args, **_kwargs):
        raise RuntimeError("描画の失敗")

    monkeypatch.setattr(w, "_populate_table_row", _fail)
    with pytest.raises(RuntimeError):
        w._refresh_table(entries)
    assert not w._render_jobs
    assert w._table.isSortingEnabled()
    for _ in range(100):
        if gc.isenabled():
            break
        QTest.qWait(20)
    assert gc.isenabled()


# ── GC ─────────────────────────────────────────────────────────────


def test_gc_is_paused_during_load_and_resumed(env, gate):  # noqa: F811
    """裏のスレッドで GC が動くとアプリごと終了することがあるため、読み込み中は止め、終わったら戻す。"""
    _cache, make, _loads = env
    w = make()
    _load_list_only(w, gate, "ss")
    assert not gc.isenabled()
    gate.open()
    _settle(w)
    for _ in range(100):
        if gc.isenabled():
            break
        QTest.qWait(20)
    assert gc.isenabled()
    assert gc_pause._active == []
