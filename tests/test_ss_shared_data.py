"""PPv3 だけを取得したときの共通データの更新・PPv2.9 の★別統計の警告・プレイリスト名・グラフの切り替えのテスト。"""
import json
import re
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from PySide6.QtWidgets import QApplication

from mybeatsaberstats import playlist_view as pv, snapshot_graph as graph, ss_realm as realm, ss_reweight_history as history
from mybeatsaberstats.collector import collector as c, scoresaber_v3 as v3
from mybeatsaberstats.playlist import playlist_snapshot as ps
from mybeatsaberstats.scoresaber import ScoreSaberPlayer
from mybeatsaberstats.snapshot import Snapshot
from mybeatsaberstats.snapshot_choices import choices
from mybeatsaberstats.snapshot_progress_text import translate_progress
from test_player_pp import snapshot
from test_ss_ppv3_scores import big_api, weighted

pytestmark = pytest.mark.usefixtures("release_qt_dialogs")


class BothApi:
    """v2 は FakeApi、v1 は同じスコアを v1 の形で返す。fail_v1 の文字列を含む v1 の URL は失敗する。"""

    def __init__(self):
        self.v2, self.v1_calls, self.fail_v1 = big_api(), [], ()

    def get(self, url, params=None, **kwargs):
        if "/api/v2/" in url:
            return self.v2.get(url, params=params, **kwargs)
        page = int((params or {}).get("page", 1))
        kind = next(k for k in ("/leaderboards", "/scores", "/full") if url.endswith(k))
        self.v1_calls.append((kind, (params or {}).get("sort"), page))
        if kind in self.fail_v1:
            raise ValueError("v1 broken")
        resp = Mock(url=url, status_code=200)
        if kind == "/full":
            resp.json.return_value = dict(
                playerInfo=dict(id="9", name="P", country="JP", pp=weighted(self.v2), rank=3, countryRank=2),
                scoreStats=dict(totalPlayCount=777, rankedPlayCount=155, averageRankedAccuracy=90))
        elif kind == "/scores":
            rows = [realm.player_score_to_v1(i) for i in self.v2._scores(dict(sort=params["sort"]))]
            resp.json.return_value = dict(playerScores=rows[(page - 1) * 100:page * 100],
                                          metadata=dict(total=len(rows), page=page, itemsPerPage=100))
        else:
            rows = [realm.leaderboard_to_v1(self.v2._lb(k)) for k in self.v2.ranked]
            resp.json.return_value = dict(leaderboards=rows[(page - 1) * 100:page * 100],
                                          metadata=dict(total=len(rows), page=page, itemsPerPage=100))
        return resp


@pytest.fixture
def env(tmp_path, monkeypatch):
    from mybeatsaberstats.collector import scoresaber as ss

    api = BothApi()
    for mod in (c, ss):
        monkeypatch.setattr(mod, "CACHE_DIR", tmp_path)
    for name, file in (("_RANKED_FULL_TRAVERSAL_STATE", "ranked_full_traversal.json"),
                       ("_STAR_SYNC_CHECKED", "star_sync_checked.json")):
        monkeypatch.setattr(ss, name, tmp_path / file)
    monkeypatch.setattr(c, "_SCORE_RECONCILE_STATE_PATH", tmp_path / "score_reconcile_state.json")
    monkeypatch.setattr(ss, "get_memoized", lambda s, url, **kw: s.get(url, **kw))
    monkeypatch.setattr(ss.time, "sleep", lambda _s: None)
    monkeypatch.setattr(c, "make_session", lambda: api)
    monkeypatch.setattr(c, "read_steam_playtime", Mock(return_value=None))
    monkeypatch.setattr(c, "import_ranked_seed", Mock())
    monkeypatch.setattr(c, "apply_scoresaber_reweights", Mock())
    update = Mock(return_value={"status": "done"})
    monkeypatch.setattr(c, "update_reweight_history", update)
    c._save_player_index({"9": {"scoresaber": ScoreSaberPlayer("9", "P", "JP", 1, 8, 7)}})

    def take(mode=realm.PPV3, **kwargs):
        opts = c.SnapshotOptions(ss_mode=mode, fetch_bl_ranked_maps=False, fetch_beatleader=False,
                                 fetch_bl_star_stats=False, fetch_accsaber_reloaded=False, **kwargs)
        result = c._create_snapshot_for_steam_id(
            "9", options=opts, session=api, snapshot_dir=tmp_path / "snapshots", progress=kwargs.pop("progress", None))
        saved = Snapshot.load(max((tmp_path / "snapshots").glob("*.json")))
        saved.warnings = result.warnings
        return saved

    def v1_scores():
        path = tmp_path / "scoresaber_player_scores_9.json"
        return json.loads(path.read_text(encoding="utf-8"))["scores"] if path.exists() else {}

    return SimpleNamespace(api=api, take=take, history=update, v1_scores=v1_scores, path=tmp_path)


# ── A：PPv3 だけを取得したとき ────────────────────────────────────────

def test_ppv3_only_updates_shared_data(env):
    snap = env.take()
    assert not snap.warnings and snap.scoresaber_v3_fetch_status == "ok" and snap.scoresaber_v3_star_stats
    assert snap.scoresaber_total_play_count == 555  # ランク外を含む
    env.history.assert_called_once()
    assert len(env.v1_scores()) == 555
    # PPv2.9 の値は保存せず、プルダウンは PPv3 の 1 行だけ
    assert not realm.has_snapshot_data(snap, realm.PPV2)
    assert [r.mode for r in choices([snap], realm.PPV3, True)] == [realm.PPV3]
    assert {kind for kind, _, _ in env.api.v1_calls} == {"/scores"}
    assert not (env.path / "scoresaber_ranked_maps.json").exists()

    # 次からは差分だけ。「すべて取得」の指定は PPv3 だけに適用する
    env.api.v1_calls.clear()
    env.api.v2.scores["7000"] = (0.0, 5000)
    snap = env.take(ss_fetch_all=True)
    assert env.api.v1_calls == [("/scores", "recent", 1)] and "7000" in env.v1_scores()
    assert snap.scoresaber_total_play_count == 556
    assert not (env.path / "score_reconcile_state.json").exists()


def test_history_is_matched_with_the_ppv3_list(env, monkeypatch):
    """PPv2.9 の譜面一覧が無くても、最初の PPv3 の取得から履歴を照合できる。"""
    (env.path / history.HISTORY_FILE_NAME).write_text(json.dumps(dict(
        index_checked_at=history.sr._iso(datetime.now(timezone.utc)), index_ok=True, index=[],
        pages={"a": dict(title="a", date="2026-10-11", rows=[["S", "Expert+", "M", 4.5, 5.0]], **{"global": False})},
    )), encoding="utf-8")
    real, first = env.api.v2._lb, next(iter(env.api.v2.ranked))

    def _lb(key):
        lb = real(key)
        if key == first:
            lb["difficulty"] = dict(difficulty=9, gameMode="SoloStandard")
            lb["map"] = dict(songName="S", levelAuthorName="M", hash="AB")
        return lb

    monkeypatch.setattr(env.api.v2, "_lb", _lb)
    monkeypatch.setattr(c, "update_reweight_history", history.update_reweight_history)
    assert not env.take().warnings
    charts = json.loads((env.path / history.HISTORY_FILE_NAME).read_text(encoding="utf-8"))["charts"]
    assert [list(d.values()) for modes in charts.values() for d in modes.values()] == [[[["2026-10-11", 4.5, 5.0]]]]


@pytest.mark.parametrize("result", [{"status": "page_failed"}, {"status": "index_failed"}, OSError("down")])
def test_history_failure_only_warns(env, result):
    env.history.side_effect = [result]
    snap = env.take()
    text = "ScoreSaber reweight history could not be updated to the end."
    assert snap.warnings == [text] and snap.scoresaber_v3_fetch_status == "ok" and snap.scoresaber_v3_star_stats
    assert translate_progress(text, "ja") == "ScoreSaber のリウェイトの履歴を最後まで更新できませんでした。"
    env.history.side_effect = [result]
    assert env.take(realm.PPV2).warnings == []  # PPv2.9 のみの取得は従来どおり


def test_history_follows_the_ranked_map_option(env):
    env.take(fetch_ss_ranked_maps=False)
    env.history.assert_not_called()
    assert env.v1_scores()


def test_scoresaber_off_fetches_nothing(env):
    snap = env.take(fetch_scoresaber=False)
    env.history.assert_not_called()
    assert not env.api.v1_calls and not env.api.v2.calls and snap.scoresaber_total_play_count is None


def test_ppv2_only_is_unchanged(env):
    snap = env.take(realm.PPV2)
    assert not env.api.v2.calls and not snap.warnings
    assert snap.scoresaber_total_play_count == 777 and snap.star_stats
    assert snap.scoresaber_v3_fetch_status == "skipped"
    env.history.assert_called_once()


def test_both_modes_share_one_snapshot(env):
    from contextlib import ExitStack
    from test_top_compare_pp import isolate_ui, pa

    snap = env.take(ss_include_other=True)
    assert snap.scoresaber_total_play_count == 777  # PPv2.9 も取得するときは v1 の値
    assert len(list((env.path / "snapshots").glob("*.json"))) == 1
    snap.beatleader_pp, snap.accsaber_reloaded_overall_ap = 501.0, 1234.5
    snap.steam_id = "76561198324870685"
    snap.save(next((env.path / "snapshots").glob("*.json")))
    app = QApplication.instance() or QApplication([])
    realm.save_mode(realm.PPV3)
    with ExitStack() as stack:
        isolate_ui(stack, env.path)
        w = pa.PlayerWindow()
        stack.callback(w.deleteLater)
        stack.callback(w.close)
        assert [re.search(r"\[(.+)]", w.snapshot_combo.itemText(i))[1] for i in range(w.snapshot_combo.count())] == [
            "PPv3", "PPv2.9"]
        shared = []
        for i in range(2):
            w.snapshot_combo.setCurrentIndex(i)
            app.processEvents()
            shared.append((
                w._info_pairs[w.bl_info_table]["info.pp"][1].text(),
                w._info_pairs[w.ss_info_table]["info.total_play_count"][1].text(),
                [t.item(r, k).text() for t in [w.acc_rl_table] for r in range(t.rowCount())
                 for k in range(t.columnCount()) if t.item(r, k)],
            ))
        assert shared[0] == shared[1] and shared[0][:2] == ("501.00", "777")
        assert any("1,234" in text for text in shared[0][2])


@pytest.mark.parametrize("raises", [False, True])
def test_shared_update_failure_only_warns(env, monkeypatch, raises):
    if raises:
        monkeypatch.setattr(c, "_get_scoresaber_player_scores", Mock(side_effect=OSError("disk\nfull")))
        expected = "ScoreSaber PPv2.9 player scores could not be updated (disk)."
    else:
        env.api.fail_v1 = ("/scores",)
        expected = "ScoreSaber PPv2.9 player scores: page 1 could not be fetched (v1 broken)"
    snap = env.take()
    assert len(snap.warnings) == 1 and snap.warnings[0].startswith(expected)
    assert translate_progress(snap.warnings[0], "ja").startswith("ScoreSaber PPv2.9 のプレイヤースコア")
    assert snap.scoresaber_v3_fetch_status == "ok" and not snap.scoresaber_v3_fetch_errors
    assert snap.scoresaber_v3_star_stats and snap.scoresaber_total_play_count == 555


def test_total_play_count_is_not_substituted(env):
    env.api.v2.fail = {("basic", 1), ("recent", 1), ("top", 1)}
    snap = env.take()
    assert snap.scoresaber_total_play_count is None and snap.scoresaber_v3_fetch_status == "failed"


def test_cancel_stops_the_shared_update(env, monkeypatch):
    def progress(message, _frac):
        if "PPv2.9 player scores (page" in message and "1/?" not in message:
            raise RuntimeError("SNAPSHOT_CANCELLED")

    def slow(_sid, _session, progress, **_kwargs):
        import time
        for page in range(1, 100):
            progress(page, 100)
            time.sleep(0.05)

    from threading import Event
    started = Event()
    monkeypatch.setattr(c, "_get_scoresaber_player_scores", lambda *a, **k: (started.set(), slow(*a, **k)))
    monkeypatch.setattr("time.sleep", lambda s, wait=Event().wait: wait(s) and None)
    opts = c.SnapshotOptions(ss_mode=realm.PPV3, fetch_bl_ranked_maps=False, fetch_beatleader=False,
                             fetch_bl_star_stats=False, fetch_accsaber_reloaded=False)
    with pytest.raises(RuntimeError, match="SNAPSHOT_CANCELLED"):
        c.create_snapshot_for_steam_id("9", options=opts, session=env.api, progress=progress,
                                       snapshot_dir=env.path / "snapshots")
    assert started.is_set() and not env.api.v2.calls and not (env.path / "snapshots").exists()


def test_count_mismatch_warning_is_saved(env):
    env.api.v2.count = 156
    snap = env.take()
    assert snap.scoresaber_v3_fetch_status == "ok" and snap.scoresaber_v3_star_stats
    assert snap.scoresaber_v3_fetch_errors == snap.warnings and "PP totals match" in snap.warnings[0]
    assert realm.ppv3_status_text(snap) is None


# ── C：PPv2.9 の★別統計を作成できない理由 ─────────────────────────────

LIST_WARNING = "ScoreSaber PPv2.9 ranked maps could not be fetched to the end; star stats could not be created."
SCORE_WARNING = "ScoreSaber PPv2.9 player scores could not be fetched to the end; star stats could not be created."


def test_ranked_list_failure_is_reported_once(env):
    env.api.fail_v1 = ("/leaderboards",)
    snap = env.take(realm.PPV2)
    assert snap.warnings == [LIST_WARNING] and not snap.star_stats and snap.scoresaber_pp
    assert "ランクマップを最後まで取得できなかったため" in translate_progress(LIST_WARNING, "ja")
    assert env.take(realm.PPV3).warnings == []  # PPv2.9 を取得しないときは出さない


def test_ranked_list_failure_after_the_first_fetch(env):
    assert not env.take(realm.PPV2).warnings
    env.api.fail_v1 = ("/leaderboards",)
    snap = env.take(realm.PPV2)
    assert snap.warnings == [LIST_WARNING] and not snap.star_stats


def test_ranked_list_failure_with_list_fetching_off(env):
    env.api.fail_v1 = ("/leaderboards",)
    snap = env.take(realm.PPV2, fetch_ss_ranked_maps=False)
    assert snap.warnings == [LIST_WARNING] and not snap.star_stats
    env.api.fail_v1 = ()
    assert env.take(realm.PPV2).star_stats
    env.api.fail_v1 = ("/leaderboards",)  # 保存済みの一覧で集計できれば警告しない
    snap = env.take(realm.PPV2, fetch_ss_ranked_maps=False)
    assert not snap.warnings and snap.star_stats


def test_score_failure_has_exactly_one_reason(env, monkeypatch):
    env.api.fail_v1 = ("/scores",)
    snap = env.take(realm.PPV2)
    assert not snap.star_stats and len(snap.warnings) == 1 and "page 1 could not be fetched" in snap.warnings[0]
    env.api.fail_v1 = ()

    def incomplete(*_args, status, **_kwargs):
        status["complete"] = False
        return []

    monkeypatch.setattr(c, "_get_scoresaber_player_scores", incomplete)
    snap = env.take(realm.PPV2)
    assert snap.warnings == [SCORE_WARNING] and not snap.star_stats
    assert "プレイヤースコアを最後まで取得できなかったため" in translate_progress(SCORE_WARNING, "ja")


# ── D-1：プレイリスト名 ───────────────────────────────────────────────

@pytest.mark.parametrize("split", ["single", "star", "week", "month"])
def test_only_scoresaber_playlists_have_the_mode_name(tmp_path, monkeypatch, split):
    maps = [ps.MapEntry(song_name="M", song_author="", mapper="", song_hash="AB", difficulty="ExpertPlus",
                        mode="Standard", stars=5.0, max_pp=0.0, player_pp=0.0, cleared=True, nf_clear=False,
                        player_acc=90.0, player_rank=1, leaderboard_id="7", source="scoresaber")]
    for name in ("load_ss_maps", "load_bl_maps", "load_accsaber_reloaded_maps", "load_beatsaver_maps"):
        monkeypatch.setattr(pv, name, lambda *a, **k: maps)
    monkeypatch.setattr(pv, "_CACHE_DIR", tmp_path)
    monkeypatch.setattr(pv, "_apply_config_filter", lambda entries, *_: entries)
    monkeypatch.setattr(pv.ss_realm, "ppv3_cache_missing", lambda *_: False)
    names = {}
    for mode in realm.MODES:
        realm.save_mode(mode)
        for source in ("ss", "bl", "rl", "bs"):
            folder = tmp_path / mode / source
            saved, errors = pv.export_playlist_configs(
                "9", [pv._BatchConfig("test", "x", source, split_mode=split)], folder, covers={})
            assert len(saved) == 1 and not errors
            title = json.loads((folder / saved[0]).read_text(encoding="utf-8"))["playlistTitle"]
            names[mode, source] = (saved[0], title)
            assert ("PPv3" in saved[0]) == ("PPv3" in title) == (source == "ss" and mode == realm.PPV3)
    for source in ("bl", "rl", "bs"):
        assert names[realm.PPV2, source] == names[realm.PPV3, source]
    assert names[realm.PPV3, "ss"][0].startswith("SS_PPv3") and names[realm.PPV3, "ss"][1].startswith("SS PPv3")


@pytest.mark.parametrize("source,maps_tab,mode,expected", [
    ("ss", False, realm.PPV3, True), ("ss", False, realm.PPV2, False), ("bl", False, realm.PPV3, False),
    ("rl", False, realm.PPV3, False), ("ss", True, realm.PPV3, False),
])
def test_window_export_tag(source, maps_tab, mode, expected):
    window = MagicMock()
    window._is_maps_tab.return_value = maps_tab
    window._snapshot_loaded_source_key, window._snapshot_pp_mode = source, mode
    window._search_edit.text.return_value = window._memo_search_edit.text.return_value = ""
    window._star_min.value.return_value, window._star_max.value.return_value = 0.0, 20.0
    window._current_sort_mode.return_value = "ss_star_asc"
    tag = pv.PlaylistWindow._make_export_tag(window)
    assert tag.startswith("PPv3") == expected and ("PPv3" in tag) == expected


# ── E-1：グラフの切り替え ─────────────────────────────────────────────

def _chart(stack, tmp_path, monkeypatch, snaps):
    monkeypatch.setattr(graph, "BASE_DIR", tmp_path)
    dialog = graph.SnapshotGraphDialog(None, snaps)
    stack.callback(dialog.deleteLater)
    stack.callback(dialog.close)
    dialog._rebuild_graphs([dict(metric_key="scoresaber_pp"), dict(metric_key="legacy_scoresaber_pp")])
    main, legacy = (w.chart for w in dialog._graph_widgets())
    assert legacy._switch is None and set(legacy._sources.values()) <= {"PPv2.9"}
    assert not main.grab().isNull()
    return main


@pytest.mark.parametrize("rows,values,sources,label", [
    # 12 月 23 日に初めて PPv3 を取得（同じ日に旧記録もある）。その後は PPv3 が無くても戻さない
    ([("19T10", 100, None), ("21T10", 110, None), ("23T01", 115, None), ("23T05", 120, 130),
      ("24T10", 125, None), ("25T10", None, 140)],
     [100, 110, 115, 130, 140], ["PPv2.9"] * 3 + ["PPv3"] * 2, "PPv2.9 → PPv3  (2026-12-23 JST)"),
    # 未取得のまま
    ([("19T10", 100, None), ("20T10", 105, None), ("22T10", 110, None)],
     [100, 105, 110], ["PPv2.9"] * 3, None),
    # 12 月 20 日に取得
    ([("19T10", 100, None), ("20T01", 105, None), ("20T05", 106, 130), ("21T10", 110, None), ("22T10", 111, 140)],
     [100, 105, 130, 140], ["PPv2.9"] * 2 + ["PPv3"] * 2, "PPv2.9 → PPv3  (2026-12-20 JST)"),
    # 日本時間の日付で判定する（UTC では 22 日、日本時間では 23 日）
    ([("21T10", 100, None), ("22T16", 101, 130)], [100, 130], ["PPv2.9", "PPv3"], "PPv2.9 → PPv3  (2026-12-23 JST)"),
])
def test_graph_switches_at_the_first_ppv3_snapshot(tmp_path, monkeypatch, rows, values, sources, label):
    from contextlib import ExitStack

    QApplication.instance() or QApplication([])
    snaps = [snapshot(taken_at=f"2026-12-{at}:00:00Z", scoresaber_pp=a, scoresaber_v3_pp=b) for at, a, b in rows]
    with ExitStack() as stack:
        chart = _chart(stack, tmp_path, monkeypatch, snaps)
        assert [v for _, v in chart._points] == values
        assert [chart._sources[dt] for dt, _ in chart._points] == sources
        assert (chart._switch is None) == (label is None)
        assert chart._label == label if label else "→" not in chart._label
        if label:
            assert chart._switch.strftime("%Y-%m-%d") in label
            first = next(dt for dt, _ in chart._points if chart._sources[dt] == "PPv3")
            assert first == chart._switch
