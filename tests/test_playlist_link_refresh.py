"""Stats 画面の表のリンクで Playlist 画面を開いたとき、スナップショット取得後の最新データが出るかの確認。

キャッシュ・画面の保存値はすべてテスト用で、通信もしない。
"""
from __future__ import annotations

import json
import os
import threading
import time

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from mybeatsaberstats import accsaber_reloaded as acc
from mybeatsaberstats import playlist_view as pv
from mybeatsaberstats import ss_realm
from mybeatsaberstats.playlist import playlist_snapshot as ps

SID = "9"


def _write(path, data) -> None:
    """スナップショットの取得と同じく、一時ファイルからの置き換えで更新する。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    before = path.stat().st_mtime_ns if path.exists() else 0
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    if tmp.stat().st_mtime_ns <= before:
        os.utime(tmp, ns=(before + 1_000_000, before + 1_000_000))
    os.replace(tmp, path)


def _ss_map(lb_id: int, stars: float) -> dict:
    return {
        "id": lb_id, "songHash": f"H{lb_id}", "songName": f"S{lb_id}", "stars": stars, "maxScore": 1000,
        "difficulty": {"difficulty": 9, "gameMode": "SoloStandard", "difficultyRaw": "_ExpertPlus_SoloStandard"},
    }


def _bl_map(stars: float) -> dict:
    return {"id": "b1", "song": {"hash": "H1", "name": "S1"},
            "difficulty": {"stars": stars, "difficultyName": "ExpertPlus", "modeName": "Standard"}}


def _take_snapshot(cache, pp: float) -> None:
    """全サービスのスコアを pp の値にする（スナップショットの取得が書き換えるファイル）。"""
    score = {"pp": pp, "baseScore": 900, "modifiers": "", "rank": 1, "timeSet": "2026-12-20T00:00:00Z"}
    for folder in (cache, cache / ss_realm.PPV3_CACHE_DIR_NAME):
        _write(folder / f"scoresaber_player_scores_{SID}.json",
               {"scores": {"1": {"score": score, "leaderboard": _ss_map(1, 8.5)}}})
    _write(cache / f"beatleader_player_scores_{SID}.json",
           {"scores": {"b1": {"pp": pp, "baseScore": 900, "accuracy": 0.9, "leaderboard": _bl_map(8.5)}}})
    _write(cache / f"accsaber_reloaded_player_scores_{SID}.json",
           {"scores": [{"mapDifficultyId": "a1", "ap": pp, "rank": 1}]})


@pytest.fixture
def env(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    cache = tmp_path / "cache"
    for module in (pv, ps):
        monkeypatch.setattr(module, "_CACHE_DIR", cache)
    monkeypatch.setattr(acc, "BASE_DIR", tmp_path)
    monkeypatch.setattr(acc, "_ALL_MAPS_CACHE_FILE", cache / "accsaber_reloaded_maps.json")
    monkeypatch.setattr(acc, "_merge_all_maps_with_recent_batches", lambda session: None)
    monkeypatch.setattr(ps, "_MAP_ENTRIES_CACHE", {})
    monkeypatch.setattr(pv, "load_beatsaver_meta_cache", lambda: {})
    saved: dict = {}
    monkeypatch.setattr(pv, "has_saved_playlist_window_state", lambda: bool(saved))
    monkeypatch.setattr(pv, "load_playlist_window_payload", lambda: json.loads(json.dumps(saved)))
    monkeypatch.setattr(pv, "save_playlist_window_payload", saved.update)
    monkeypatch.setattr(pv, "load_playlist_batch_configs", lambda: [])
    for name in ("_queue_beatsaver_cache_entries", "_update_preview_from_selection", "_probe_mtran"):
        monkeypatch.setattr(pv.PlaylistWindow, name, lambda self, *a, **k: None)
    loads: list[str] = []
    original = pv.PlaylistWindow._load_data

    def _load(self, *args, **kwargs):
        loads.append(self._current_source_key())
        return original(self, *args, **kwargs)

    monkeypatch.setattr(pv.PlaylistWindow, "_load_data", _load)

    ss_realm.save_mode(ss_realm.PPV2)
    for folder in (cache, cache / ss_realm.PPV3_CACHE_DIR_NAME):
        _write(folder / "scoresaber_ranked_maps.json", {"leaderboards": {"1": _ss_map(1, 8.5), "2": _ss_map(2, 9.5)}})
    _write(cache / ss_realm.PPV3_CACHE_DIR_NAME / "fetch_state.json",
           {"ranked_listed_at": "x", f"scores_complete_at_{SID}": "x"})
    _write(cache / "beatleader_ranked_maps.json", {"pages": [{"data": {"data": [_bl_map(8.5)]}}]})
    _write(cache / "accsaber_reloaded_maps.json", {"fetched_at": "2026-12-20T00:00:00Z", "maps": [{
        "id": "m1", "songHash": "H1", "songName": "S1", "difficulties": [{
            "id": "a1", "difficulty": "EXPERT_PLUS", "characteristic": "Standard", "status": "RANKED",
            "active": True, "complexity": 5, "categoryId": acc.CATEGORY_IDS["true"],
        }],
    }]})
    _take_snapshot(cache, 100.0)
    windows: list = []

    def make():
        w = pv.PlaylistWindow(steam_id=SID)
        w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        w._skip_initial_snapshot_restore = not windows
        windows.append(w)
        w.show()
        QTest.qWait(50)
        return w

    yield cache, make, loads
    for w in windows:
        w.close()
        # monkeypatch を戻した後に、残った処理が本物の cache へ保存しないようにする
        w._snapshot_restore_generation += 1
        w._load_generation += 1
        w._save_state_after_fill = False
        w._render_jobs.clear()
        w.deleteLater()
    app.processEvents()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)


def _settle(w) -> None:
    deadline = time.monotonic() + 20
    QTest.qWait(20)
    # 一覧を表示した後も、各サービスの列を裏で埋めている間は待つ
    while (not w._btn_load.isEnabled() or w._progress_dlg is not None
           or w._snapshot_refresh_mode is not None or w._render_jobs):
        assert time.monotonic() < deadline, "読み込みが終わらない"
        QTest.qWait(20)


def _link(w, source: str, **kwargs) -> None:
    w.apply_filter_preset(source, **kwargs)
    _settle(w)


def _value(w, source: str) -> float:
    entry = next(e for e in w._snapshot_all_entries if e.song_hash == "H1")
    return entry.acc_rl_ap if source == "acc_rl" else entry.player_pp


def _rows(w) -> list:
    return [e.to_dict() for e in w._snapshot_all_entries]


@pytest.mark.parametrize("close_first", [False, True])
@pytest.mark.parametrize("source", ["ss", "bl", "acc_rl"])
def test_link_shows_latest_after_snapshot(env, source, close_first):
    """古い一覧を保持したまま取得しても、リンクだけで「読み込み」を押した後と同じ内容になる。"""
    cache, make, loads = env
    w = make()
    _link(w, source)
    assert _value(w, source) == 100.0

    _take_snapshot(cache, 200.0)
    if close_first:
        w.close()
        w.show()
        QTest.qWait(20)
    _link(w, source, star_min=8.0, star_max=9.0)
    assert _value(w, source) == 200.0
    linked = _rows(w)
    w._btn_load.click()
    _settle(w)
    assert _rows(w) == linked
    assert loads == [source] * 3


def test_link_reuses_list_when_not_updated(env):
    """データが更新されていなければ、別の★のリンクでも読み込み直さず、絞り込みだけ変える。"""
    _cache, make, loads = env
    w = make()
    _link(w, "ss", star_min=8.0, star_max=9.0)
    assert [e.song_hash for e in w._filtered] == ["H1"]
    _link(w, "ss", star_min=9.0, star_max=10.0)
    assert [e.song_hash for e in w._filtered] == ["H2"]
    assert loads == ["ss"]


def test_link_reloads_when_updated_during_load(env, monkeypatch):
    """読み込みの途中で更新されたデータも、次のリンクで反映する。"""
    cache, make, loads = env
    w = make()
    original = pv.load_ss_maps

    def _slow(*args, **kwargs):
        entries = original(*args, **kwargs)
        _take_snapshot(cache, 200.0)
        return entries

    monkeypatch.setattr(pv, "load_ss_maps", _slow)
    _link(w, "ss")
    monkeypatch.setattr(pv, "load_ss_maps", original)
    _link(w, "ss")
    assert loads == ["ss", "ss"]
    assert next(e for e in w._snapshot_all_entries if e.song_hash == "H1").cleared
    assert _value(w, "ss") == 200.0


def test_link_reloads_restored_list_once(env):
    """保存した表示から復元した一覧は、いつのデータか分からないため、最初のリンクで読み込む。"""
    cache, make, loads = env
    w = make()
    _link(w, "ss")
    w.close()
    _take_snapshot(cache, 200.0)

    restored = make()
    assert restored._snapshot_all_entries
    _link(restored, "ss")
    assert _value(restored, "ss") == 200.0
    _link(restored, "ss")
    assert loads == ["ss", "ss"]


@pytest.mark.parametrize("updated", [False, True])
def test_link_during_search_cancels_search(env, monkeypatch, updated):
    """マップの検索中にリンクを押しても、検索の結果が Snapshot の一覧に入らず、タブも切り替えられる。"""
    cache, make, _loads = env
    release, returned = threading.Event(), threading.Event()

    def _search(**_kwargs):
        release.wait(20)
        returned.set()
        return []

    monkeypatch.setattr(pv, "load_beatsaver_maps", _search)
    monkeypatch.setattr(pv, "_load_mapper_load_new_after_maps_setting", lambda: False)
    w = make()
    _link(w, "ss")
    w.select_source_tab("maps")
    w._btn_load.click()
    assert w._inline_progress_active
    if updated:
        _take_snapshot(cache, 200.0)
    _link(w, "ss")
    release.set()
    assert returned.wait(20)
    QTest.qWait(200)
    assert _value(w, "ss") == (200.0 if updated else 100.0)
    assert w._source_tabs.tabBar().isEnabled()
    assert not w._inline_progress_active


def test_link_updates_last_load_text(env):
    """リンクで読み込んだときも、最終読み込みの日時を更新する。"""
    _cache, make, _loads = env
    w = make()
    w._snapshot_last_load_text = "Last Loaded: 2000/01/01 00:00:00"
    _link(w, "ss")
    assert "2000" not in w._snapshot_last_load_text
