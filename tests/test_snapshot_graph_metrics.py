"""グラフ画面の指標：Snapshot に保存している数値がグラフで選べ、値が正しく出ることの確認。"""
from __future__ import annotations

import dataclasses
import json

import pytest
from PySide6.QtWidgets import QApplication

from mybeatsaberstats import snapshot_graph
from mybeatsaberstats.snapshot import Snapshot, StarClearStat
from mybeatsaberstats.snapshot_graph import (
    SnapshotGraphDialog,
    _STAR_METRIC_KINDS,
    _STAR_METRIC_KINDS_BL_ONLY,
    _get_metric_value,
)

pytestmark = pytest.mark.usefixtures("release_qt_dialogs")


# グラフに出さない Snapshot の数値項目と理由
_NOT_GRAPHED = {
    # ランク譜面・マイルストーンの総数で、プレイヤーの記録ではない
    "accsaber_reloaded_overall_total_maps",
    "accsaber_reloaded_true_total_maps",
    "accsaber_reloaded_standard_total_maps",
    "accsaber_reloaded_tech_total_maps",
    "accsaber_reloaded_milestones_total",
    # 分で保存し、グラフは steam_playtime_hours（時間）で出す
    "steam_playtime_minutes",
}


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def isolated_graph_settings(tmp_path, monkeypatch):
    path = tmp_path / "snapshot_graph.json"
    monkeypatch.setattr(SnapshotGraphDialog, "_settings_path", staticmethod(lambda: path))
    return path


def _stat(star, **kw):
    base = dict(star=star, map_count=100, clear_count=40, nf_count=2, ss_count=1, na_count=3,
                clear_rate=0.4, average_acc=93.5, fc_count=10, pp_contribution=12.5, pp_solo=8000.0)
    base.update(kw)
    return StarClearStat(**base)


def _snap(taken_at="2026-12-03T13:43:27Z", **kw):
    fields = {f.name: None for f in dataclasses.fields(Snapshot) if f.default is dataclasses.MISSING
              and f.default_factory is dataclasses.MISSING}
    fields.update(taken_at=taken_at, steam_id="76561198000000000")
    fields.update(kw)
    return Snapshot(**fields)


def _numeric_snapshot_fields():
    names = []
    for f in dataclasses.fields(Snapshot):
        t = str(f.type)
        if ("int" in t or "float" in t) and "list" not in t.lower():
            names.append(f.name)
    return names


def test_every_numeric_snapshot_field_is_a_graph_metric(app, isolated_graph_settings):
    dlg = SnapshotGraphDialog(None, [_snap()])
    try:
        keys = {m.key for m in dlg._metric_defs}
        missing = [n for n in _numeric_snapshot_fields() if n.replace("scoresaber_v3_", "scoresaber_") not in keys and n not in _NOT_GRAPHED]
        assert missing == []
        assert "steam_playtime_hours" in keys
    finally:
        dlg.deleteLater()


def test_existing_metric_keys_are_kept(app, isolated_graph_settings):
    """保存済みのグラフ配置（metric_key）が読めなくならないこと。"""
    snap = _snap(star_stats=[_stat(10)], beatleader_star_stats=[_stat(10)])
    dlg = SnapshotGraphDialog(None, [snap])
    try:
        keys = {m.key for m in dlg._metric_defs}
        for k in ("scoresaber_pp", "beatleader_prestige", "accsaber_reloaded_xp",
                  "star_ss_10_clear_count", "star_ss_10_clear_rate", "star_ss_10_avg_acc",
                  "star_bl_10_clear_count", "star_bl_10_clear_rate", "star_bl_10_avg_acc"):
            assert k in keys
        # 新規のグラフは標準の時系列を使う。
        assert dlg._graph_widgets()[0]._current_metric_key() == "scoresaber_pp"
        dlg._rebuild_graphs([{"metric_key": "scoresaber_pp"}])
        assert dlg._graph_widgets()[0]._current_metric_key() == "scoresaber_pp"
    finally:
        dlg.deleteLater()


def test_star_metrics_cover_all_kinds(app, isolated_graph_settings):
    snap = _snap(star_stats=[_stat(5)], beatleader_star_stats=[_stat(5)])
    dlg = SnapshotGraphDialog(None, [snap])
    try:
        keys = [m.key for m in dlg._metric_defs]
        for kind, _label, _ in _STAR_METRIC_KINDS:
            assert f"star_ss_5_{kind}" in keys
            assert f"star_bl_5_{kind}" in keys
        for kind, _label, _ in _STAR_METRIC_KINDS_BL_ONLY:
            assert f"star_bl_5_{kind}" in keys
            assert f"star_ss_5_{kind}" not in keys
    finally:
        dlg.deleteLater()


def test_metric_values():
    snap = _snap(
        steam_playtime_minutes=344291,
        beatleader_experience=23627,
        accsaber_reloaded_true_avg_acc=96.1,
        star_stats=[_stat(5)],
        beatleader_star_stats=[_stat(5, avg_acc_left=92.9, avg_acc_right=96.6)],
    )
    assert _get_metric_value(snap, "steam_playtime_hours") == pytest.approx(344291 / 60)
    assert _get_metric_value(snap, "beatleader_experience") == 23627
    assert _get_metric_value(snap, "accsaber_reloaded_true_avg_acc") == pytest.approx(96.1)
    assert _get_metric_value(snap, "star_ss_5_clear_rate") == pytest.approx(40.0)
    # FC Rate は Stats 画面と同じく、クリア数に対する FC 数
    assert _get_metric_value(snap, "star_ss_5_fc_rate") == pytest.approx(25.0)
    assert _get_metric_value(snap, "star_ss_5_fc_count") == 10
    assert _get_metric_value(snap, "star_ss_5_nf_count") == 2
    assert _get_metric_value(snap, "star_ss_5_ss_count") == 1
    assert _get_metric_value(snap, "star_ss_5_na_count") == 3
    assert _get_metric_value(snap, "star_ss_5_pp") == pytest.approx(12.5)
    assert _get_metric_value(snap, "star_ss_5_spp") == pytest.approx(8000.0)
    assert _get_metric_value(snap, "star_bl_5_avg_acc_left") == pytest.approx(92.9)
    assert _get_metric_value(snap, "star_bl_5_avg_acc_right") == pytest.approx(96.6)
    # 無い★・未知の種類
    assert _get_metric_value(snap, "star_ss_9_fc_count") is None
    assert _get_metric_value(snap, "star_ss_5_unknown") is None


def test_missing_values_are_not_plotted():
    """未集計（None）は 0 として描かず、点を作らない。"""
    snap = _snap(
        steam_playtime_minutes=None,
        star_stats=[_stat(5, fc_count=None, pp_contribution=None, pp_solo=None)],
        beatleader_star_stats=[_stat(5, clear_count=0, fc_count=0)],
    )
    assert _get_metric_value(snap, "steam_playtime_hours") is None
    assert _get_metric_value(snap, "beatleader_level") is None
    assert _get_metric_value(snap, "star_ss_5_fc_count") is None
    assert _get_metric_value(snap, "star_ss_5_fc_rate") is None
    assert _get_metric_value(snap, "star_ss_5_pp") is None
    assert _get_metric_value(snap, "star_ss_5_spp") is None
    assert _get_metric_value(snap, "star_ss_5_avg_acc_left") is None
    # クリア 0 件では FC Rate を出さない（0 除算しない）
    assert _get_metric_value(snap, "star_bl_5_fc_rate") is None


def test_steam_playtime_graph_points(app, isolated_graph_settings):
    """古いスナップショット（プレイ時間なし）は点にせず、ある日だけを時間で結ぶ。"""
    snaps = [
        _snap("2026-12-01T03:00:00Z"),
        _snap("2026-12-02T03:00:00Z", steam_playtime_minutes=600),
        _snap("2026-12-03T03:00:00Z", steam_playtime_minutes=690),
    ]
    isolated_graph_settings.write_text(json.dumps({
        "from": "2026-12-01", "to": "2026-12-03",
        "graphs": [{"metric_key": "steam_playtime_hours", "inverted": False, "color": "#00ff00"}],
    }), encoding="utf-8")
    dlg = SnapshotGraphDialog(None, snaps)
    try:
        w = dlg._graph_widgets()[0]
        assert w._current_metric_key() == "steam_playtime_hours"
        values = [v for _, v in w.chart._points]
        assert values == [pytest.approx(10.0), pytest.approx(11.5)]
        assert w.chart._label == "Steam Playtime (h)"
    finally:
        dlg.deleteLater()


def test_saved_new_metric_survives_reopen(app, isolated_graph_settings):
    snap = _snap(beatleader_star_stats=[_stat(7, avg_acc_left=90.0)])
    dlg = SnapshotGraphDialog(None, [snap])
    w = dlg._graph_widgets()[0]
    idx = w.metric_combo.findData("star_bl_7_avg_acc_left")
    assert idx >= 0
    w.metric_combo.setCurrentIndex(idx)
    dlg.done(0)
    dlg.deleteLater()
    saved = json.loads(isolated_graph_settings.read_text(encoding="utf-8"))
    assert saved["graphs"][0]["metric_key"] == "star_bl_7_avg_acc_left"
    dlg2 = SnapshotGraphDialog(None, [snap])
    try:
        assert dlg2._graph_widgets()[0]._current_metric_key() == "star_bl_7_avg_acc_left"
    finally:
        dlg.deleteLater()
        dlg2.deleteLater()


def test_ppv3_star_history_uses_one_source_per_snapshot(app, isolated_graph_settings):
    from mybeatsaberstats import ss_realm

    snaps = [
        _snap("2026-12-19T10:00:00Z", star_stats=[_stat(5, clear_count=15)]),
        _snap("2026-12-19T11:00:00Z", star_stats=[_stat(5, clear_count=20)]),
        _snap("2026-12-20T10:00:00Z", star_stats=[_stat(5, clear_count=30)],
              scoresaber_v3_pp=0, scoresaber_v3_fetch_status="partial"),
        _snap("2026-12-21T10:00:00Z", star_stats=[_stat(5, clear_count=40)],
              scoresaber_v3_star_stats=[_stat(5, clear_count=50)]),
    ]
    dlg = SnapshotGraphDialog(None, snaps)
    try:
        panel = dlg._graph_widgets()[0]
        for kind, _, _ in _STAR_METRIC_KINDS:
            combo = panel.metric_combo
            combo.setCurrentIndex(combo.findData(f"star_ss_5_{kind}"))
            expected = [_get_metric_value(snaps[1], f"star_ss_5_{kind}"),
                        _get_metric_value(snaps[3], f"star_ss3_5_{kind}")]
            assert [v for _, v in panel.chart._points] == expected
            assert list(panel.chart._sources.values()) == ["PPv2.9", "PPv3"]
        ss_realm.save_include_ppv2(False)
        assert list(panel.chart._sources.values()) == ["PPv2.9", "PPv3"]
        ss_realm.save_mode(ss_realm.PPV2)
        ss_realm.save_include_ppv2(True)
        assert list(panel.chart._sources.values()) == ["PPv2.9", "PPv3"]
    finally:
        dlg.deleteLater()


def test_transition_and_saved_layout(app, isolated_graph_settings):
    from mybeatsaberstats import ss_realm

    fields = [pair for name, pair in ss_realm.SNAPSHOT_FIELDS.items() if name != "star_stats"]
    def record(time, old, new=None):
        values = {k: v for a, b in fields for k, v in ((a, old), (b, new))}
        return _snap(time, **values, star_stats=[_stat(4)], scoresaber_v3_star_stats=[_stat(7)] if new else [])

    snaps = [
        record("2026-12-19T14:59:59Z", 1, 90),
        record("2026-12-20T00:00:00+09:00", 2),
        record("2026-12-19T16:00:00Z", 3),
        record("2026-12-19T16:00:00Z", 4, 40),
        record("2026-12-19T17:00:00Z", 5),
        record("2026-12-21T01:00:00Z", 6),
        record("2026-12-22T01:00:00Z", 7, 70),
        record("bad date", 99, 99),
    ]
    isolated_graph_settings.write_text(json.dumps({"graphs": [
        {"metric_key": key, "color": "#112233", "inverted": True}
        for key in [b for a, b in fields] + ["star_ss3_7_fc_count"]]}))
    dlg = SnapshotGraphDialog(None, snaps[::-1])
    keys = [m.key for m in dlg._metric_defs]
    assert len(keys) == len(set(keys))
    assert not any(k.startswith(("star_ss3_", "scoresaber_v3_")) for k in keys)
    assert "legacy_scoresaber_total_play_count" not in keys
    assert "legacy_star_ss_4_fc_count" in keys and "legacy_star_ss_7_fc_count" not in keys
    widgets = dlg._graph_widgets()
    assert widgets[-1]._current_metric_key() == "star_ss_7_fc_count"
    for w, (key, _) in zip(widgets, fields):
        assert w._current_metric_key() == key
        assert [(d.day, v) for d, v in w.chart._points] == [(19, 1), (20, 2), (20, 40), (22, 70)]
        assert list(w.chart._sources.values()) == ["PPv2.9", "PPv2.9", "PPv3", "PPv3"]
        assert w.metric_combo.findData("legacy_" + key) >= 0
    dlg.done(0)
    dlg.deleteLater()
    saved = json.loads(isolated_graph_settings.read_text())["graphs"]
    assert saved[0] == {"metric_key": "scoresaber_pp", "color": "#112233", "inverted": True}


def test_marker_uses_first_acquisition_even_if_metric_missing(app, isolated_graph_settings):
    snaps = [
        _snap("2026-12-19T16:00:00Z", scoresaber_pp=1),
        _snap("2026-12-19T17:00:00Z", scoresaber_v3_rank_global=9, scoresaber_pp=2),
        _snap("2026-12-19T19:00:00Z", scoresaber_v3_pp=3),
        _snap("2026-12-19T21:00:00Z", scoresaber_v3_pp=4),
    ]
    dlg = SnapshotGraphDialog(None, snaps)
    chart = dlg._graph_widgets()[0].chart
    assert [v for dt, v in chart._points] == [1, 4]
    chart.grab()
    assert "01:00 JST  PPv2.9" in chart._hover_points[0][2]
    assert "06:00 JST  PPv3" in chart._hover_points[1][2]
    assert chart._switch.isoformat() == "2026-12-20T02:00:00+09:00"
    dlg.deleteLater()
