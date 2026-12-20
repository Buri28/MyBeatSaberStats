import json
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication

from mybeatsaberstats import ss_realm as realm, playlist_view as pv, snapshot_graph as graph
from mybeatsaberstats.collector import scoresaber_v3 as v3
from mybeatsaberstats.playlist import playlist_snapshot as ps
from mybeatsaberstats.snapshot import Snapshot
from test_player_pp import snapshot

pytestmark = pytest.mark.usefixtures("release_qt_dialogs")



def test_v2_response_and_session():
    lb = dict(id=7, map=dict(hash="AB"), realm=dict(realmId=2, stars=4, leaderboardStatus="RANKED"))
    item = dict(leaderboard=lb, score=dict(unmodifiedScore=123, mods=["NF"], pp=10))
    session = Mock()
    session.get.return_value.json.return_value = dict(data=[item], metadata=dict(totalItems=1))
    page = realm.PPv3Session(session).get("https://scoresaber.com/api/player/9/scores", params=dict(sort="recent")).json()
    assert session.get.call_args.kwargs["params"] == dict(sort="recent", realmId="2")
    assert page["metadata"]["total"] == 1
    entry = page["playerScores"][0]
    assert entry["score"]["baseScore"] == 123 and entry["score"]["modifiers"] == "NF"
    assert entry["leaderboard"]["stars"] == 4 and "maxPP" not in entry["leaderboard"]
    lb["realm"]["realmId"] = 1
    with pytest.raises(ValueError):
        realm.player_scores_page_to_v1(dict(data=[item]))


def test_daily_listing_and_old_rank_date(tmp_path, monkeypatch):
    monkeypatch.setattr(v3.ss, "CACHE_DIR", tmp_path)
    session = Mock()
    response = session.get.return_value
    response.status_code = 200
    response.json.return_value = dict(data=[dict(id=1, realm=dict(
        realmId=2, leaderboardStatus="RANKED", rankedAt="1970-01-01T00:01:13Z"))],
        metadata=dict(totalItems=1, itemsPerPage=100))
    assert v3.refresh_ranked_list(session)
    assert not v3.ranked_list_due()
    assert v3._ranked_path().exists() and not (tmp_path / "ranked_full_traversal.json").exists()
    assert not v3._listing_complete(dict(scoresaber_last_ok=True, scoresaber_unresolved_total=2))


def test_ppv3_failure_and_old_snapshot(monkeypatch, tmp_path):
    monkeypatch.setattr(v3.ss, "CACHE_DIR", tmp_path)
    session = Mock()
    session.get.side_effect = OSError("offline")
    result = v3.collect_ppv3("9", "9", session, step=Mock(), fetch_ranked_maps=False)
    assert result.status == "failed" and result.errors and result.pp is None and not result.star_stats
    path = snapshot(scoresaber_pp=88, scoresaber_total_play_count=321).save(tmp_path / "old.json")
    data = json.loads(path.read_text(encoding="utf8"))
    path.write_text(json.dumps({k: v for k, v in data.items() if not k.startswith("scoresaber_v3")}))
    old = Snapshot.load(path)
    assert realm.snapshot_value(old, "pp", realm.PPV3) is None
    assert graph._get_metric_value(old, "scoresaber_pp") == 88
    assert graph._get_metric_value(old, "scoresaber_v3_pp") is None
    assert graph._get_metric_value(old, "scoresaber_total_play_count") == 321


def test_mode_cache_fixed_map_search_and_batch(tmp_path, monkeypatch, _isolate_settings):
    app = QApplication.instance() or QApplication([])
    _isolate_settings.write_text("{}")
    assert realm.load_mode() == realm.PPV3
    monkeypatch.setattr(ps, "_CACHE_DIR", tmp_path)
    monkeypatch.setattr(pv, "_CACHE_DIR", tmp_path)
    monkeypatch.setattr(ps, "_enrich_entries_with_beatsaver_cache", lambda entries: entries)
    for mode, stars in [(realm.PPV2, 3), (realm.PPV3, 5)]:
        folder = realm.mode_cache_dir(tmp_path, mode)
        folder.mkdir(exist_ok=True)
        lb = dict(stars=stars, songHash="AB", songName="Map", difficulty=dict(difficulty=9))
        (folder / "scoresaber_ranked_maps.json").write_text(json.dumps(dict(leaderboards={"7": lb})))
        (folder / "scoresaber_player_scores_9.json").write_text(json.dumps(
            dict(scores={"7": dict(score=dict(pp=stars * 10), leaderboard=lb)})))
        realm.save_mode(mode)
        assert json.loads(_isolate_settings.read_text())[realm.SETTINGS_KEY] == mode
        if mode == realm.PPV3:
            assert not ps.load_ss_maps("9")
            (folder / "fetch_state.json").write_text(json.dumps(
                dict(ranked_listed_at="done", scores_complete_at_9="done")))
        entry = ps.load_ss_maps("9")[0]
        assert entry.stars == stars and entry.player_pp == stars * 10
        assert ps._load_cached_player_score_dicts("9")[0]["7"]["score"]["pp"] == 30
        saved, errors = pv.export_playlist_configs("9", [pv._BatchConfig("test", "x", "ss")],
                                                  tmp_path, covers={})
        assert not errors and len(saved) == 1
        title = json.loads((tmp_path / saved[0]).read_text(encoding="utf-8-sig"))["playlistTitle"]
        assert ("PPv3" in title) == ("PPv3" in saved[0]) == (mode == realm.PPV3)
    assert len(list(tmp_path.glob("*.bplist"))) == 2
    assert ps.load_ss_maps("9", mode=realm.PPV2)[0].stars == 3


def test_stats_switch_missing_and_fixed_total(tmp_path, _isolate_settings):
    from contextlib import ExitStack
    from test_top_compare_pp import isolate_ui, pa

    app = QApplication.instance() or QApplication([])
    _isolate_settings.write_text("{}")
    snapshot(scoresaber_pp=123, scoresaber_total_play_count=456).save(tmp_path / "snapshots/old.json")
    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        window = pa.PlayerWindow()
        try:
            window.show()
            app.processEvents()
            assert window.compare_button.x() == window._pp_mode_buttons[realm.PPV2].x()
            for button in window._pp_mode_buttons.values():
                assert button.width() >= button.fontMetrics().horizontalAdvance(button.text()) + 18
            assert window._include_ppv2.isChecked()
            assert window._info_pairs[window.ss_info_table]["info.pp"][1].text() == "123.00"
            window._include_ppv2.click()
            assert realm.load_include_ppv2() is False
            for mode in (realm.PPV3, realm.PPV2, realm.PPV3):
                window._pp_mode_buttons[mode].click()
                assert window._include_ppv2.isEnabled() == (mode == realm.PPV3)
                if mode == realm.PPV3:
                    assert window.snapshot_combo.count() == 0
                    assert not window._info_pairs and window.star_table.rowCount() == 0
                    continue
                pairs = window._info_pairs[window.ss_info_table]
                assert pairs["info.pp"][1].text() == "123.00"
                assert pairs["info.total_play_count"][1].text() == "456"
        finally:
            window.close()
            window.deleteLater()


def test_ppv3_exception_preserves_ppv2_snapshot(tmp_path, monkeypatch):
    from dataclasses import fields
    from mybeatsaberstats.collector import collector as c
    from mybeatsaberstats.scoresaber import ScoreSaberPlayer

    monkeypatch.setattr(c, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(v3.ss, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(c, "import_ranked_seed", Mock())
    monkeypatch.setattr(c, "read_steam_playtime", Mock(return_value=None))
    player = ScoreSaberPlayer("9", "Test", "JP", 123.4, 100, 20)
    c._save_player_index({"9": {"scoresaber": player}})
    monkeypatch.setattr(c, "_fetch_scoresaber_player_basic", Mock(return_value=player))
    monkeypatch.setattr(c, "_get_scoresaber_player_scores", Mock(return_value=[]))
    monkeypatch.setattr(c, "_get_scoresaber_player_stats", Mock(return_value={}))
    failure = Mock(side_effect=OSError("offline"))
    monkeypatch.setattr(c, "_ss_collect_ppv3", failure)
    options = c.SnapshotOptions(**{f.name: f.name == "fetch_scoresaber"
                                   for f in fields(c.SnapshotOptions) if f.name.startswith("fetch_")})
    options.ss_mode = realm.PPV2
    options.ss_include_other = True
    folder = tmp_path / "snapshots"
    c._create_snapshot_for_steam_id("9", options=options, session=Mock(), snapshot_dir=folder)
    failure.assert_called_once()
    loaded = Snapshot.load(next(folder.glob("*.json")))
    assert loaded.scoresaber_pp == 123.4
    assert loaded.scoresaber_v3_pp is None and loaded.scoresaber_v3_fetch_status == "failed"
    assert "offline" in loaded.scoresaber_v3_fetch_errors[0]


def test_write_failure_invalidates_listing(tmp_path, monkeypatch):
    monkeypatch.setattr(v3.ss, "CACHE_DIR", tmp_path)
    v3.cache_dir().mkdir()
    v3._ranked_path().write_text('{"leaderboards":{}}')
    monkeypatch.setattr(v3.ss, "atomic_write_text", Mock(side_effect=OSError("disk full")))
    session = Mock()
    session.get.return_value.status_code = 200
    session.get.return_value.json.return_value = dict(
        data=[dict(id=2, realm=dict(realmId=2, leaderboardStatus="RANKED"))],
        metadata=dict(totalItems=1, itemsPerPage=100))
    with pytest.raises(OSError, match="disk full"):
        v3.refresh_ranked_list(session)
    assert not v3._listing_complete(v3._read_json(v3.cache_dir() / "ranked_full_traversal.json"))
    assert not v3.ranked_list_due()


def test_failed_reconcile_discards_partial_stars(tmp_path, monkeypatch):
    from mybeatsaberstats.collector import collector
    from mybeatsaberstats.snapshot import StarClearStat

    monkeypatch.setattr(v3.ss, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(v3, "refetch_all_scores", Mock(return_value=False))
    result = v3.PPv3Result(pp=100, star_stats=[StarClearStat(1, 2, 1, 0)])
    v3._reconcile(collector, "9", "9", Mock(), result, False, Mock(), result.errors.append, None)
    assert not result.star_stats and result.errors
    assert (v3.cache_dir() / "score_reconcile_state.json").exists()
    assert not (tmp_path / "score_reconcile_state.json").exists()


def test_accsaber_map_search_and_replay_keep_ppv2(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from mybeatsaberstats import accsaber_reloaded as acc

    realm.save_mode(realm.PPV3)
    cache = tmp_path / "cache"
    monkeypatch.setattr(acc, "BASE_DIR", tmp_path)
    monkeypatch.setattr(pv, "_CACHE_DIR", cache)
    monkeypatch.setattr(ps, "_CACHE_DIR", cache)
    monkeypatch.setattr(acc, "load_player_scores_from_cache", lambda _: [])
    diff = dict(id="test", active=True, categoryId=acc.CATEGORY_IDS["standard"], ssLeaderboardId="7")
    monkeypatch.setattr(acc, "load_all_maps_from_cache", lambda: [dict(difficulties=[diff])])
    for mode, key in [(realm.PPV2, "7"), (realm.PPV3, "8")]:
        folder = realm.mode_cache_dir(cache, mode)
        folder.mkdir(parents=True)
        item = dict(leaderboard=dict(songHash="AB", difficulty=dict(difficulty=9)),
                    score=dict(id=key, pp=50, hasReplay=True))
        (folder / "scoresaber_player_scores_9.json").write_text(json.dumps(dict(scores={key: item})))
    assert acc.compute_effective_played_counts_from_cache("9")["overall"] == 1
    assert list(ps._load_cached_player_score_dicts("9")[0]) == ["7"]
    window = SimpleNamespace(_steam_id="9", _ss_preview_score_index=None)
    assert list(pv.PlaylistWindow._load_ss_preview_score_index(window).values()) == [("7", "7")]


def test_mixed_history(tmp_path, monkeypatch):
    from contextlib import ExitStack
    from test_top_compare_pp import isolate_ui, sv

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(graph, "BASE_DIR", tmp_path)
    snaps = [
        snapshot(taken_at=f"2026-12-{day+9}T10:00:00Z", scoresaber_pp=v2,
                 scoresaber_v3_pp=v3_pp, scoresaber_v3_fetch_status=status)
        for day, v2, v3_pp, status in [
            (10, 100.0, None, None), (11, 120, 130, "ok"),
            (12, None, 140.0, "ok"), (13, 105, None, "failed"),
        ]
    ]
    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        for i, snap in enumerate(snaps):
            snap.save(tmp_path / f"snapshots/{i}.json")
        dialog = sv.SnapshotCompareDialog(initial_steam_id=snaps[0].steam_id)
        stack.callback(dialog.deleteLater)
        stack.callback(dialog.close)
        dialog.combo_a.setCurrentIndex(4)
        dialog.combo_b.setCurrentIndex(1)
        assert "A: PPv2.9" in dialog.windowTitle() and "B: PPv3" in dialog.windowTitle()
        assert any([dialog.table.item(r, c).text() for c in (2, 3, 4)] ==
                   ["100.00", "140.00", "+40.00"] for r in range(dialog.table.rowCount())
                   if all(dialog.table.item(r, c) for c in (2, 3, 4)))
        g = graph.SnapshotGraphDialog(None, snaps)
        stack.callback(g.deleteLater)
        stack.callback(g.close)
        g._rebuild_graphs([dict(metric_key="scoresaber_pp"), dict(metric_key="legacy_scoresaber_pp")])
        mixed, strict = g._graph_widgets()
        assert [v for _, v in mixed.chart._points] == [100, 130, 140]
        assert list(mixed.chart._sources.values()) == ["PPv2.9", "PPv3", "PPv3"]
        assert [v for _, v in strict.chart._points] == [100, 120, 105]
        realm.save_include_ppv2(False)
        assert "A: PPv2.9" not in dialog.windowTitle()
        assert [v for _, v in mixed.chart._points] == [100, 130, 140]
        assert snaps[0].scoresaber_v3_pp is None


@pytest.mark.parametrize("mode", realm.MODES)
def test_snapshot_dialog_selection(tmp_path, monkeypatch, mode):
    from mybeatsaberstats import player_app as pa

    app = QApplication.instance() or QApplication([])
    path = tmp_path / "dialog.json"
    monkeypatch.setattr(pa, "_TAKE_SNAPSHOT_DIALOG_PATH", path)
    monkeypatch.setattr(pa, "BASE_DIR", tmp_path)
    realm.save_mode(mode)
    realm.save_include_ppv2(True)
    other = next(m for m in realm.MODES if m != mode)
    dlg = pa.TakeSnapshotDialog()
    assert realm.LABELS[mode] in dlg._cb_scoresaber.text()
    assert realm.LABELS[other] in dlg._cb_ss_other.text()
    assert dlg.snapshot_options().collects_ss(mode)
    assert not dlg.snapshot_options().collects_ss(other)
    dlg._cb_ss_other.setChecked(True)
    assert all(dlg.snapshot_options().collects_ss(m) for m in realm.MODES)
    dlg._save_state()
    assert "ss_include_other" not in json.loads(path.read_text(encoding="utf-8"))
    reopened = pa.TakeSnapshotDialog()
    assert not reopened._cb_ss_other.isChecked()
    dlg._cb_scoresaber.setChecked(False)
    assert not dlg._cb_ss_other.isEnabled() and not dlg._cb_ss_other.isChecked()
    assert not any(dlg.snapshot_options().collects_ss(m) for m in realm.MODES)
    assert realm.load_include_ppv2()
    dlg.deleteLater()
    reopened.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("mode,extra,enabled,bad", [
    (realm.PPV2, False, True, realm.PPV3),
    (realm.PPV3, False, True, realm.PPV2),
    (realm.PPV2, True, True, realm.PPV3),
    (realm.PPV3, True, True, realm.PPV2),
    (realm.PPV2, True, True, None),
    (realm.PPV3, True, False, None),
])
def test_snapshot_realm_isolation(tmp_path, monkeypatch, mode, extra, enabled, bad):
    from mybeatsaberstats.collector import collector as c
    from mybeatsaberstats.scoresaber import ScoreSaberPlayer

    monkeypatch.setattr(c, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(v3.ss, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(c, "read_steam_playtime", Mock(return_value=None))
    seed = Mock()
    monkeypatch.setattr(c, "import_ranked_seed", seed)
    c._save_player_index({"9": {"scoresaber": ScoreSaberPlayer("9", "Test", "JP", 999, 8, 7)}})
    expected2 = enabled and (extra or mode == realm.PPV2)
    expected3 = enabled and (extra or mode == realm.PPV3)
    session = Mock()

    def get(url, **kwargs):
        response = Mock(url=url, status_code=200)
        if "/api/v2/" in url:
            response.json.return_value = {"stats": {
                "realmId": 1 if bad == realm.PPV3 else 2, "totalPP": 222, "rank": 2}}
        elif bad == realm.PPV2:
            raise OSError("v1 offline")
        else:
            response.json.return_value = dict(id="9", name="Test", country="JP", pp=111, rank=1,
                                              countryRank=1, scoreStats={"totalPlayCount": 321})
        return response

    session.get.side_effect = get
    monkeypatch.setattr(v3.ss, "get_memoized", lambda s, url, **kwargs: s.get(url, **kwargs))
    calls = {}
    for mod, names in [
        (c, ["apply_scoresaber_reweights", "update_reweight_history", "_get_scoresaber_leaderboards_ranked",
             "_get_scoresaber_player_scores", "_ss_refresh_newly_ranked_scores", "_ss_sync_changed_ranked_scores",
             "_ss_star_stats_from_cache", "_ss_refresh_ranked_scores"]),
        (v3, ["refresh_ranked_list", "refresh_scores", "sync_changed_scores", "star_stats_from_cache", "_reconcile"]),
    ]:
        for name in names:
            calls[name] = Mock(return_value=[])
            monkeypatch.setattr(mod, name, calls[name])
    calls["refresh_ranked_list"].return_value = True
    calls["update_reweight_history"].return_value = {"status": "done"}
    for name in ("refresh_scores", "sync_changed_scores"):
        calls[name].return_value = dict(full=False, complete=True, readable=True, api_total=555, warnings=[])
    monkeypatch.setattr(v3, "_count_mismatch", Mock(return_value=""))
    opts = c.SnapshotOptions(ss_mode=mode, ss_include_other=extra, fetch_scoresaber=enabled,
                             fetch_bl_ranked_maps=False, fetch_beatleader=False,
                             fetch_bl_star_stats=False, fetch_accsaber_reloaded=False)
    folder = tmp_path / "snapshots"
    result = c._create_snapshot_for_steam_id("9", options=opts, session=session, snapshot_dir=folder)
    snap = Snapshot.load(next(folder.glob("*.json")))
    urls = [call.args[0] for call in session.get.call_args_list]
    assert any("/api/player/9/full" in u for u in urls) == expected2
    assert any("/api/v2/players/9/basic" in u for u in urls) == expected3
    for call in session.get.call_args_list:
        if "/api/v2/" in call.args[0]:
            assert call.kwargs["params"]["realmId"] == "2"
    assert seed.call_args.kwargs["include_scoresaber"] == expected2
    for name, fn in calls.items():
        if name in ("_ss_refresh_ranked_scores", "_reconcile"):
            assert not fn.called
        elif name in ("refresh_ranked_list", "refresh_scores"):
            assert fn.called == expected3
        elif name in ("sync_changed_scores", "star_stats_from_cache"):
            assert fn.called == (expected3 and bad != realm.PPV3)
        elif name in ("update_reweight_history", "_get_scoresaber_player_scores"):
            assert fn.called == enabled, name  # 方式に関係なく使用するデータ
        else:
            assert fn.called == expected2, name
    assert snap.scoresaber_name == "Test"
    assert snap.scoresaber_pp == (111 if expected2 and bad != realm.PPV2 else None)
    assert snap.scoresaber_rank_global == (1 if snap.scoresaber_pp else None)
    total = 321 if snap.scoresaber_pp else 555 if expected3 and not expected2 else None
    assert snap.scoresaber_total_play_count == total
    assert snap.scoresaber_v3_pp == (222 if expected3 and bad != realm.PPV3 else None)
    if not expected3:
        assert snap.scoresaber_v3_fetch_status == "skipped" and not snap.scoresaber_v3_fetch_errors
        assert not v3.cache_dir().exists()
    elif bad == realm.PPV3:
        assert "unexpected realm 1" in snap.scoresaber_v3_fetch_errors[0]
    if not extra or not enabled:
        assert not result.warnings


def test_missing_v2_metrics_are_not_zero(monkeypatch):
    response = Mock(status_code=200)
    monkeypatch.setattr(v3.ss, "get_memoized", Mock(return_value=response))
    response.json.return_value = {"name": "Test"}
    player = v3.ss._fetch_scoresaber_player_basic("9", Mock())
    assert player.pp is player.global_rank is player.country_rank is None
    response.json.return_value = {"pp": 0, "rank": 0, "countryRank": 0}
    player = v3.ss._fetch_scoresaber_player_basic("9", Mock())
    assert player.pp == player.global_rank == player.country_rank == 0


def test_first_ppv3_snapshot_uses_steam_id_and_shared_profile(tmp_path, monkeypatch):
    from mybeatsaberstats.collector import collector as c

    steam_id = "76561198000000000"
    monkeypatch.setattr(c, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(v3.ss, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(c, "read_steam_playtime", Mock(return_value=None))
    monkeypatch.setattr(c, "import_ranked_seed", Mock())
    monkeypatch.setattr(c, "fetch_bl_player", Mock(return_value=None))
    old = Mock(side_effect=AssertionError("PPv2.9"))
    monkeypatch.setattr(c, "_fetch_scoresaber_player_basic", old)
    monkeypatch.setattr(c, "_get_scoresaber_player_scores", Mock(return_value=[]))
    monkeypatch.setattr(v3, "refresh_scores", Mock(return_value=dict(
        full=False, complete=True, readable=True, api_total=12, warnings=[])))
    monkeypatch.setattr(v3, "sync_changed_scores", Mock(return_value=dict(full=False, complete=True)))
    session = Mock()
    session.get.return_value.json.return_value = {
        "name": "Player", "country": "JP", "stats": {"realmId": 2, "totalPP": 10},
    }
    opts = c.SnapshotOptions(ss_mode=realm.PPV3, fetch_ss_ranked_maps=False, fetch_ss_star_stats=False,
                             fetch_bl_ranked_maps=False, fetch_beatleader=False,
                             fetch_bl_star_stats=False, fetch_accsaber_reloaded=False)
    snap = c._create_snapshot_for_steam_id(steam_id, options=opts, session=session, snapshot_dir=tmp_path)
    old.assert_not_called()
    assert snap.scoresaber_id == steam_id
    assert snap.scoresaber_pp is None and snap.scoresaber_v3_pp == 10
    assert snap.scoresaber_total_play_count == 12
    assert snap.scoresaber_name == "Player" and snap.scoresaber_country == "JP"

def test_choices_and_same_snapshot_comparison(tmp_path):
    from contextlib import ExitStack
    from test_top_compare_pp import isolate_ui, pa, sv
    from mybeatsaberstats.snapshot_choices import choices, ROW_ROLE

    app = QApplication.instance() or QApplication([])
    v2, v3 = realm.MODES
    snaps = [snapshot(taken_at=f"2026-12-20T05:0{i}:42Z", scoresaber_pp=a,
                      scoresaber_v3_pp=b, beatleader_pp=500+i, scoresaber_total_play_count=42)
             for i, (a, b) in enumerate([(100, None), (120.0, 130.0), (None, None), (None, 150)])]
    failed = snapshot(scoresaber_v3_fetch_status="failed")
    from mybeatsaberstats.tooltips import ui_text
    assert choices([failed], v3, False)[0].label(failed) == ui_text("SS fetch failed", "SS取得失敗")
    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        for i, snap in enumerate(snaps):
            snap.save(tmp_path / f"snapshots/{i}.json")
        w = pa.PlayerWindow()
        d = sv.SnapshotCompareDialog(initial_steam_id=snaps[0].steam_id)
        for widget in (w, d):
            stack.callback(widget.deleteLater)
            stack.callback(widget.close)
        for mode, include, expected in [
            (v2, True, [(2, None), (1, v2), (0, v2)]),
            (v3, False, [(3, v3), (2, None), (1, v3)]),
            (v3, True, [(3, v3), (2, None), (1, v3), (1, v2), (0, v2)]),
        ]:
            w._pp_mode_buttons[mode].click()
            if include != w._include_ppv2.isChecked():
                w._include_ppv2.click()
            assert realm.load_include_ppv2() == include
            assert w._include_ppv2.isEnabled() == (mode == v3)
            for combo in (w.snapshot_combo, d.combo_a, d.combo_b):
                assert [(combo.itemData(i), combo.itemData(i, ROW_ROLE).mode)
                        for i in range(combo.count())] == [(snaps[j].taken_at, m) for j, m in expected]
                combo.setCurrentIndex(combo.count()-1)
            w.snapshot_latest_button.click()
            d.button_latest_b.click()
            assert w.snapshot_combo.currentIndex() == d.combo_b.currentIndex() == 0
        for i, pp in [(2, "130.00"), (3, "120.00")]:
            w.snapshot_combo.setCurrentIndex(i)
            assert w._info_pairs[w.ss_info_table]["info.pp"][1].text() == pp
            assert w._info_pairs[w.bl_info_table]["info.pp"][1].text() == "501.00"
            assert w._pp_mode_buttons[v3].isChecked()
        d.combo_a.setCurrentIndex(3)
        d.combo_b.setCurrentIndex(2)
        assert d._current_snapshot(d.combo_a) is d._current_snapshot(d.combo_b)
        assert any([d.table.item(r, c).text() for c in (2, 3)] == ["120.00", "130.00"]
                   for r in range(d.table.rowCount()) if d.table.item(r, 2) and d.table.item(r, 3))
        d2 = sv.SnapshotCompareDialog(initial_steam_id=snaps[0].steam_id)
        stack.callback(d2.deleteLater)
        stack.callback(d2.close)
        assert (d2.combo_a.currentIndex(), d2.combo_b.currentIndex()) == (3, 2)
        realm.save_include_ppv2(False)
        assert d2._current_snapshot(d2.combo_a) is d2._current_snapshot(d2.combo_b)
        assert d2.combo_a.currentData(ROW_ROLE).mode == v3
        assert d2.combo_a.currentData() == snaps[1].taken_at

def test_compare_empty_and_restore_filtered_choice(tmp_path):
    from contextlib import ExitStack
    from test_top_compare_pp import isolate_ui, sv
    from mybeatsaberstats.snapshot_choices import ROW_ROLE

    app = QApplication.instance() or QApplication([])
    both = snapshot(scoresaber_pp=120.0, scoresaber_v3_pp=130.0)
    latest = snapshot(taken_at="2026-12-20T12:00:00Z", scoresaber_v3_pp=150.0)
    other = snapshot(steam_id="76561197960265729", scoresaber_pp=200.0)
    for i, snap in enumerate((both, latest, other)):
        snap.save(tmp_path / f"snapshots/{i}.json")
    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        d = sv.SnapshotCompareDialog(initial_steam_id=both.steam_id)
        stack.callback(d.deleteLater)
        d.combo_a.setCurrentIndex(2)
        assert d.combo_a.currentData(ROW_ROLE).mode == realm.PPV2
        d.close()
        realm.save_include_ppv2(False)
        restored = sv.SnapshotCompareDialog(initial_steam_id=both.steam_id)
        stack.callback(restored.deleteLater)
        stack.callback(restored.close)
        assert restored.combo_a.currentData() == both.taken_at
        assert restored.combo_a.currentData(ROW_ROLE).mode == realm.PPV3
        restored.combo_player_b.setCurrentIndex(restored.combo_player_b.findData(other.steam_id))
        assert restored.combo_b.count() == 0
        assert restored.table.rowCount() == restored.ss_star_table.rowCount() == 0
        assert restored._metric_title_label.text() == ""
        assert restored._acc_cmp_title_label.text() == "AccSaber"
        assert not restored._acc_metric_title_label.toolTip()
        assert restored.ss_star_table.horizontalHeaderItem(0).toolTip() == "ScoreSaber"
