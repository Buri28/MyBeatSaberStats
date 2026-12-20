"""表示設定（Stats 画面と比較画面の項目ごとの表示・非表示）の確認。設定・画面の保存値はすべてテスト用。"""
import json
from contextlib import ExitStack

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialogButtonBox

from mybeatsaberstats import display_settings as ds
from mybeatsaberstats import settings_store
from test_skill_resize import prepare_data
from test_top_compare_pp import app, isolate_ui, pa, sv  # noqa: F401  (app は fixture)

SID = '76561198324870685'


def _all(value=True):
    return {key: value for key in ds.ALL_KEYS}


def _saved():
    return json.loads(settings_store._SETTINGS_PATH.read_text(encoding='utf-8'))[ds.SETTINGS_KEY]


def _wait(ms=200):
    QTest.qWait(ms)


def _dispose(*widgets):
    for w in widgets:
        w.close()
        w.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


# ---------------- 保存・読込・引き継ぎ ----------------

def test_defaults_save_and_load(tmp_path):
    assert ds.load_visibility(legacy_compare_path=tmp_path / 'none.json') == _all()
    # 初回は全部表示を保存する（以後は引き継ぎ元を読まない）
    assert _saved() == _all()
    vis = _all()
    vis.update({'star.maps': False, 'info.rank': False})
    ds.save_visibility(vis)
    assert ds.load_visibility() == vis
    # キーが無い項目は表示、知らないキーは無視する
    settings_store.save_settings({ds.SETTINGS_KEY: {'star.nf': False, 'unknown': False}})
    loaded = ds.load_visibility()
    assert loaded['star.nf'] is False and loaded['star.maps'] is True
    assert 'unknown' not in loaded and set(loaded) == set(ds.ALL_KEYS)


def test_migrates_old_compare_state_once(tmp_path):
    legacy = tmp_path / 'snapshot_compare.json'
    legacy.write_text(json.dumps({
        'ui_toggle_metric': False, 'ui_toggle_ss': True, 'ui_toggle_bl': False,
        'ui_col_clear': False, 'ui_col_fc': True, 'ui_col_acc': True, 'ui_col_pp': False, 'ui_col_starpp': True,
    }), encoding='utf-8')
    vis = ds.load_visibility(legacy_compare_path=legacy)
    hidden = {key for key, value in vis.items() if not value}
    assert hidden == {'svc.metric', 'svc.beatleader', 'star.clears', 'star.clear_rate', 'star.pp'}
    assert _saved() == vis
    # 2 回目以降は表示設定が正（古いファイルを変えても読まない）
    legacy.write_text(json.dumps({'ui_toggle_ss': False}), encoding='utf-8')
    assert ds.load_visibility(legacy_compare_path=legacy) == vis


def test_unreadable_settings_are_not_overwritten(tmp_path):
    # 設定ファイルが壊れている（別のプロセスが書き換え中など）ときは、読むだけで上書きしない
    broken = '{"tooltip_language": "ja", '
    settings_store._SETTINGS_PATH.write_text(broken, encoding='utf-8')
    assert ds.load_visibility(legacy_compare_path=tmp_path / 'none.json') == _all()
    assert settings_store._SETTINGS_PATH.read_text(encoding='utf-8') == broken


def test_listener_error_does_not_stop_others():
    calls = []

    class Bad:
        def on_change(self):
            raise RuntimeError('boom')

    class Good:
        def on_change(self):
            calls.append(1)

    bad, good = Bad(), Good()
    ds.add_listener(bad.on_change)
    ds.add_listener(good.on_change)
    ds.save_visibility(_all())
    assert calls == [1]


def test_listener_is_called_and_dropped_with_owner():
    calls = []

    class Owner:
        def on_change(self):
            calls.append(1)

    owner = Owner()
    ds.add_listener(owner.on_change)
    ds.save_visibility(_all())
    assert calls == [1]
    del owner
    ds.save_visibility(_all())
    assert calls == [1]


# ---------------- 表示設定のウィンドウ ----------------

def test_dialog_ok_saves_and_cancel_keeps(app):
    ds.save_visibility(_all())
    calls = []

    class Owner:
        def on_change(self):
            calls.append(ds.load_visibility()['star.fc'])

    owner = Owner()
    ds.add_listener(owner.on_change)
    dlg = ds.DisplaySettingsDialog()
    try:
        assert set(dlg._checks) == set(ds.ALL_KEYS)
        dlg._checks['star.fc'].setChecked(False)
        dlg._buttons.button(QDialogButtonBox.StandardButton.Cancel).click()
        assert _saved()['star.fc'] is True and calls == []
    finally:
        _dispose(dlg)
    dlg = ds.DisplaySettingsDialog()
    try:
        dlg._checks['star.fc'].setChecked(False)
        dlg._buttons.button(QDialogButtonBox.StandardButton.Ok).click()
        assert _saved()['star.fc'] is False and calls == [False]
        dlg2 = ds.DisplaySettingsDialog()
        assert dlg2._checks['star.fc'].isChecked() is False
        dlg2._btn_all.click()
        assert all(chk.isChecked() for chk in dlg2._checks.values())
        _dispose(dlg2)
    finally:
        _dispose(dlg)


def test_dialog_labels_mark_single_window_items(app):
    from mybeatsaberstats.tooltips import apply_tooltip_language
    from PySide6.QtWidgets import QGroupBox

    apply_tooltip_language('ja')
    dlg = ds.DisplaySettingsDialog()
    try:
        assert dlg._checks['star.maps'].text() == 'Maps（Stats のみ）'
        assert dlg._checks['svc.metric'].text() == 'Metric 表（比較のみ）'
        assert dlg._checks['star.clears'].text() == 'Clears'
        titles = {box.title() for box in dlg.findChildren(QGroupBox)}
        assert {'上の情報表（Stats のみ）', '下段（Stats のみ）', 'Metric 表の行（比較のみ）', 'サービス'} <= titles
        assert dlg.windowTitle() == '表示設定'
        texts = list(titles) + [chk.text() for chk in dlg._checks.values()] + [dlg.windowTitle()]
        assert not any('窓' in t for t in texts)
    finally:
        apply_tooltip_language('en')
        _dispose(dlg)


# ---------------- Stats 画面 ----------------

def _info_cells(tbl):
    rows = [[(tbl.item(r, c).text() if tbl.item(r, c) else '') for c in range(tbl.columnCount())
             if not tbl.isColumnHidden(c)] for r in range(tbl.rowCount())]
    # 最後の行の空きマス（組の無い右側）は除く
    for row in rows:
        while row and row[-1] == '':
            row.pop()
    return rows


def test_stats_columns_info_and_frames(app, tmp_path):
    prepare_data(tmp_path)
    ds.save_visibility(_all())
    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        w = pa.PlayerWindow()
        try:
            w.resize(1211, 770)
            w.show()
            _wait(300)
            main0 = w._main_splitter.sizes()
            bottom0 = w._bottom_h_splitter.sizes()
            mid0 = w._mid_bottom_splitter.sizes()
            # 全部表示は従来どおり: 列は全部、情報表は 2 行×3 組
            assert not any(w.star_table.isColumnHidden(c) for c in range(12))
            assert not any(w.acc_rl_table.isColumnHidden(c) for c in range(6))
            labels = [[row[i] for i in (0, 2, 4)] for row in _info_cells(w.ss_info_table)]
            assert labels == [['ID', 'Rank', 'Total Play Count'], ['PP', 'Avg ACC', 'Ranked Play Count']]
            assert w.ss_info_table.height() == 2 * 22 + w.ss_info_table.frameWidth() * 2 + 2

            vis = _all()
            vis.update({'star.maps': False, 'star.nf': False, 'star.spp': False, 'acc.rank': False,
                        'info.rank': False, 'info.pp': False})
            ds.save_visibility(vis)
            _wait()
            for t in (w.star_table, w.bl_star_table):
                assert [c for c in range(12) if t.isColumnHidden(c)] == [1, 7, 11]
            assert [c for c in range(6) if w.acc_rl_table.isColumnHidden(c)] == [2]
            # 情報表は表示する組だけを左から詰める（ID, Total / Avg ACC, Ranked）
            cells = _info_cells(w.bl_info_table)
            assert [row[0::2] for row in cells] == [['ID', 'Total Play Count', 'Avg ACC'], ['Ranked Play Count']]
            assert cells[0][1] == w.bl_info_table.item(0, 1).text() != ''
            # 3 組以下なら 1 行にして表を低くする
            vis.update({'info.avg_acc': False, 'info.ranked_play_count': False})
            ds.save_visibility(vis)
            _wait()
            assert [row[0::2] for row in _info_cells(w.ss_info_table)] == [['ID', 'Total Play Count']]
            assert w.ss_info_table.height() == 22 + w.ss_info_table.frameWidth() * 2 + 2
            vis.update({'info.id': False, 'info.total_play_count': False})
            ds.save_visibility(vis)
            _wait()
            assert w.ss_info_table.isHidden() and w.bl_info_table.isHidden()

            # ScoreSaber を隠すと BeatLeader が全幅。下段の AccSaber の幅はそのまま
            vis.update({'svc.scoresaber': False})
            ds.save_visibility(vis)
            _wait(300)
            assert w._ss_column.isHidden()
            assert w._main_splitter.sizes()[0] == 0
            assert w._bl_column.width() >= sum(main0) - 2
            assert w._bottom_h_splitter.sizes() == bottom0
            # BeatLeader 側の分割バーを動かしても下段は動かない（4 つとも表示のときだけ揃える）
            assert not w._splitters_linked()

            # AccSaber を隠すと見出しも消え、右下（ボタン・Skill・イベント）が全幅
            vis.update({'svc.accsaber': False})
            ds.save_visibility(vis)
            _wait(300)
            assert w._left_acc_widget.isHidden() and w._acc_header.isHidden()
            assert w._right_bottom_widget.width() >= sum(bottom0) - 2

            # 下段を全部隠すと下段ごと消え、★表が縦いっぱい
            vis.update({'bottom.buttons': False, 'bottom.bl_skill': False, 'bottom.events': False})
            ds.save_visibility(vis)
            _wait(300)
            assert w._bottom_container.isHidden()
            assert w._main_splitter.height() >= sum(mid0) - 2

            # 全部表示に戻すと、隠す前と同じ位置・同じ表になる
            ds.save_visibility(_all())
            _wait(400)
            assert w._main_splitter.sizes() == main0
            assert w._bottom_h_splitter.sizes() == bottom0
            assert w._mid_bottom_splitter.sizes() == mid0
            assert not w._acc_header.isHidden() and not w.ss_info_table.isHidden()
            labels = [[row[i] for i in (0, 2, 4)] for row in _info_cells(w.ss_info_table)]
            assert labels == [['ID', 'Rank', 'Total Play Count'], ['PP', 'Avg ACC', 'Ranked Play Count']]
            assert not any(w.star_table.isColumnHidden(c) for c in range(12))
        finally:
            _dispose(w)


def test_stats_bottom_partial_and_saved_sizes(app, tmp_path):
    prepare_data(tmp_path)
    ds.save_visibility(_all())
    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        w = pa.PlayerWindow()
        try:
            w.resize(1211, 770)
            w.show()
            _wait(300)
            btn0 = w._btn_rl_unplayed.width()
            # ボタン列だけ隠すと、BeatLeader Skill がボタン列のあった位置（左端）へ寄る。
            # 見出しが入りきらないときだけ、足りない分だけ右へずらす（ずらし幅 = 余白）
            buttons_x = w._bottom_buttons_widget.x()
            ds.save_visibility({**_all(), 'bottom.buttons': False})
            _wait(300)
            shift = w._bottom_actions.contentsMargins().left()
            assert w._pp_container.x() == buttons_x + shift
            assert w._acc_header.width() >= w._acc_header_needed_width()
            # 見出しが長いほどずらす（最後まで読める）
            label = w._acc_rl_xp_label
            label.setText(label.text() + ' / ' + 'Milestones : 145/267 ' * 2)
            w._schedule_acc_header_position()
            _wait(300)
            assert w._bottom_actions.contentsMargins().left() > shift
            assert w._acc_header.width() >= w._acc_header_needed_width()
            header_right = w._acc_header.geometry().right()
            pp_left = w._acc_header_limit.mapTo(w._bottom_container, w._acc_header_limit.rect().topLeft()).x()
            assert header_right < pp_left
            ds.save_visibility(_all())
            _wait(300)
            # ボタン列を戻すと、ずらしは無くなる
            assert w._bottom_actions.contentsMargins().left() == 0
            vis = _all()
            # BeatLeader Skill を隠すと AccSaber の見出しはイベントの見出しの手前まで広がる
            vis.update({'bottom.bl_skill': False})
            ds.save_visibility(vis)
            _wait(300)
            events_x = w._events_header.mapTo(w._bottom_container, w._events_header.rect().topLeft()).x()
            assert w._acc_header.geometry().right() < events_x
            assert w._acc_header.geometry().right() > w._left_acc_widget.geometry().right()
            # Skill とイベントを両方隠してもボタンは横に伸びない
            vis.update({'bottom.events': False})
            ds.save_visibility(vis)
            _wait(300)
            assert w._btn_rl_unplayed.width() == btn0
            # 片側を隠している間に保存しても、隠す前の位置を保存する
            vis.update({'svc.beatleader': False})
            ds.save_visibility(vis)
            _wait(300)
            w._save_ui_state()
            saved = json.loads((tmp_path / 'cache' / 'player_window.json').read_text(encoding='utf-8'))
            assert min(saved['ui_main_splitter_sizes']) > 0
        finally:
            _dispose(w)


# ---------------- 比較画面 ----------------

def _open_compare(stack, tmp_path):
    isolate_ui(stack, tmp_path)
    d = sv.SnapshotCompareDialog(initial_steam_id=SID)
    d.show()
    _wait(400)
    return d


def _star_hidden(t):
    return [c for c in range(17) if t.isColumnHidden(c)]


def test_compare_checks_sync_both_ways(app, tmp_path):
    prepare_data(tmp_path)
    ds.save_visibility(_all())
    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        w = pa.PlayerWindow()
        d = _open_compare(stack, tmp_path)
        try:
            assert _star_hidden(d.ss_star_table) == []
            # 比較画面の Clear を外す → Clears と Clear Rate を両方隠し、Stats にも反映
            d.chk_col_clear.setChecked(False)
            _wait()
            assert _saved()['star.clears'] is False and _saved()['star.clear_rate'] is False
            assert _star_hidden(d.ss_star_table) == [1, 2, 3] == _star_hidden(d.bl_star_table)
            assert w.star_table.isColumnHidden(2) and w.star_table.isColumnHidden(3)
            d.chk_col_clear.setChecked(True)
            _wait()
            assert _saved()['star.clears'] is True and _saved()['star.clear_rate'] is True
            # 片方だけ表示なら Clear 列群は出す（チェックも付いたまま）
            vis = _all()
            vis['star.clear_rate'] = False
            vis['star.fc'] = False
            ds.save_visibility(vis)
            _wait()
            assert d.chk_col_clear.isChecked() and d.chk_col_fc.isChecked()
            assert _star_hidden(d.ss_star_table) == []
            assert w.star_table.isColumnHidden(3) and w.star_table.isColumnHidden(4)
            vis['star.fc_rate'] = False
            ds.save_visibility(vis)
            _wait()
            assert not d.chk_col_fc.isChecked() and _star_hidden(d.ss_star_table) == [4, 5, 6]
            # 別のチェック（Acc）を切り替えても、触っていない群の片側だけの非表示（Clear Rate）は残る
            d.chk_col_acc.setChecked(False)
            _wait()
            assert _saved()['star.clear_rate'] is False and _saved()['star.clears'] is True
            assert _saved()['star.avg_acc'] is False
            d.chk_col_acc.setChecked(True)
            _wait()
            assert _saved()['star.clear_rate'] is False and _saved()['star.avg_acc'] is True
            # 全解除 → ★ 区切り列も含めて全部隠す。全選択で戻す（1 回で保存）
            d.btn_chk_none.click()
            _wait()
            assert _star_hidden(d.ss_star_table) == list(range(17))
            assert not any(_saved()[k] for keys in ds.COMPARE_STAR_GROUPS.values() for k in keys)
            assert all(_saved()[k] for k in ('star.maps', 'star.nf', 'star.ss', 'star.na'))
            d.btn_chk_all.click()
            _wait()
            assert _star_hidden(d.ss_star_table) == []
            assert all(_saved()[k] for keys in ds.COMPARE_STAR_GROUPS.values() for k in keys)
            # SS / Metric のトグルも表示設定に保存し、Stats に反映
            d.btn_toggle_ss.click()
            _wait()
            assert _saved()['svc.scoresaber'] is False and d._ss_cmp_container.isHidden()
            assert w._ss_column.isHidden()
            d.btn_toggle_metric.click()
            _wait()
            assert _saved()['svc.metric'] is False and d._metric_cmp_container.isHidden()
            # 表示設定から戻すとトグルも戻る
            ds.save_visibility(_all())
            _wait()
            assert d.btn_toggle_ss.isChecked() and d.btn_toggle_metric.isChecked()
            assert not d._ss_cmp_container.isHidden() and not w._ss_column.isHidden()
            # 比較画面の設定ファイルには古いトグル・チェックを書かない
            d._save_last_selection()
            data = json.loads(d._settings_path().read_text(encoding='utf-8'))
            assert not set(ds.LEGACY_COMPARE_KEYS) & set(data)
        finally:
            _dispose(d, w)


def _metric_rows(d):
    return {r: d.table.item(r, 1).text() for r in range(d.table.rowCount()) if not d.table.isRowHidden(r)}


def test_compare_rows_accsaber_and_default_layout(app, tmp_path):
    prepare_data(tmp_path)
    ds.save_visibility(_all())
    with ExitStack() as stack:
        d = _open_compare(stack, tmp_path)
        try:
            rows0 = _metric_rows(d)
            assert len(rows0) == d.table.rowCount()
            ss_start = d._metric_groups[0][0]
            # PP 行を隠すと SS・BL の両方の PP 行が消え、SS のアイコンは次の行（Rank）へ移る
            vis = _all()
            vis.update({'metric.pp': False, 'metric.steam_playtime': False})
            ds.save_visibility(vis)
            _wait()
            shown = _metric_rows(d)
            assert 'PP' not in shown.values() and len(shown) == len(rows0) - 3
            first = min(shown)
            assert d.table.item(first, 0).toolTip() == 'ScoreSaber PPv2.9'
            assert d.table.rowSpan(first, 0) == d._metric_groups[0][1] - (first - ss_start)
            # 隠した行の分だけ、残りの行で表示領域を分け合う（行が高くなるか同じ）
            # AccSaber の列: 比較グリッドの列と左の表のグループ行
            vis.update({'acc.ap': False, 'acc.skill_level': False})
            ds.save_visibility(vis)
            _wait()
            assert [c for c in range(16) if d.acc_cmp_table.isColumnHidden(c)] == [1, 2, 3, 13, 14, 15]
            hidden_groups = {d.table_acc.item(r, 0).text() for r in range(d.table_acc.rowCount())
                             if d.table_acc.isRowHidden(r) and d.table_acc.item(r, 0)
                             and d.table_acc.item(r, 0).text()}
            assert hidden_groups == {'AP', 'Skill Level'}
            # 隠したグループのラベルのまとまりは外す（残すと隣の行に重なって描かれる）。表示中のグループはまとめたまま
            acc_groups = {label: (start, count) for start, count, label in d._acc_row_groups}
            ap_start, ap_count = acc_groups['AP']
            rank_start, rank_count = acc_groups['Rank']
            assert ap_count > 1 and d.table_acc.rowSpan(ap_start, 0) == 1
            assert d.table_acc.rowSpan(rank_start, 0) == rank_count
            # Metric 表で ScoreSaber の行を全部隠すと、アイコンのまとまりも外す
            ss_rows = d._metric_groups[0][1]
            ss_keys = {k for k in d._metric_row_keys[ss_start:ss_start + ss_rows] if k}
            ds.save_visibility({**vis, **{k: False for k in ss_keys}})
            _wait()
            assert all(d.table.isRowHidden(r) for r in range(ss_start, ss_start + ss_rows))
            assert all(d.table.rowSpan(r, 0) == 1 for r in range(ss_start, ss_start + ss_rows))
            ds.save_visibility(vis)
            _wait()
            # AccSaber を隠すと左・下どちらの位置でも出さない
            vis['svc.accsaber'] = False
            ds.save_visibility(vis)
            _wait()
            assert d._acc_metric_container.isHidden() and d._acc_cmp_container.isHidden()
            d._on_acc_position_toggle()
            _wait()
            assert d._acc_metric_container.isHidden() and d._acc_cmp_container.isHidden()
            d._on_acc_position_toggle()
            # デフォルトレイアウトでは表示設定を変えない
            vis['svc.beatleader'] = False
            ds.save_visibility(vis)
            _wait()
            d._on_default_layout()
            _wait(300)
            assert _saved() == vis
            assert d._bl_cmp_container.isHidden() and not d.btn_toggle_bl.isChecked()
            assert d._acc_metric_container.isHidden()
            assert 'PP' not in _metric_rows(d).values()
            # 全部表示に戻すと行・アイコンのまとまりも元どおり
            ds.save_visibility(_all())
            _wait(300)
            assert _metric_rows(d) == rows0
            assert d.table.item(ss_start, 0).toolTip() == 'ScoreSaber PPv2.9'
            assert d.table.rowSpan(ss_start, 0) == d._metric_groups[0][1]
            assert d.table_acc.rowSpan(ap_start, 0) == ap_count
            assert not any(d.table_acc.isRowHidden(r) for r in range(d.table_acc.rowCount()))
            assert not d._acc_metric_container.isHidden()
        finally:
            _dispose(d)


def test_compare_opens_with_saved_settings(app, tmp_path):
    prepare_data(tmp_path)
    vis = _all()
    vis.update({'svc.metric': False, 'star.pp': False, 'metric.rank': False})
    ds.save_visibility(vis)
    with ExitStack() as stack:
        d = _open_compare(stack, tmp_path)
        try:
            assert not d.btn_toggle_metric.isChecked() and d._metric_cmp_container.isHidden()
            assert not d.chk_col_pp.isChecked() and d.chk_col_starpp.isChecked()
            assert _star_hidden(d.ss_star_table) == [11, 12, 13]
            assert 'Rank' not in _metric_rows(d).values()
        finally:
            _dispose(d)


# ---------------- Steam プレイ時間（Stats 上部のラベルと比較画面の行） ----------------

def test_steam_playtime_is_both_in_other_group(app):
    from mybeatsaberstats.tooltips import apply_tooltip_language
    from PySide6.QtWidgets import QGroupBox

    groups = {g: (title, scope, {k: s for k, _l, s in items}) for g, title, scope, items in ds.GROUPS}
    assert groups['other'][:2] == (('Other', 'その他'), ds.BOTH)
    assert groups['other'][2] == {'metric.steam_playtime': ds.BOTH}
    assert 'metric.steam_playtime' not in groups['metric'][2]
    apply_tooltip_language('ja')
    dlg = ds.DisplaySettingsDialog()
    try:
        dlg.show()
        _wait(100)
        chk = dlg._checks['metric.steam_playtime']
        # 両方の画面向けなので注記は付けない
        assert chk.text() == 'Steam プレイ時間'
        box = chk.parentWidget()
        assert isinstance(box, QGroupBox) and box.title() == 'その他'
        # ほかのグループと重ならず、チェックの文字が見切れない
        boxes = dlg.findChildren(QGroupBox)
        for other in boxes:
            if other is not box:
                assert not other.geometry().intersects(box.geometry()), other.title()
        assert chk.width() >= chk.sizeHint().width()
        assert box.rect().contains(chk.geometry())
    finally:
        apply_tooltip_language('en')
        _dispose(dlg)


def test_stats_steam_playtime_label_follows_setting(app, tmp_path):
    from dataclasses import replace
    from test_top_compare_pp import snapshot

    older = snapshot(taken_at='2026-11-18T11:00:00Z')
    later = replace(older, taken_at='2026-11-18T13:00:00Z', steam_playtime_minutes=7385)
    older.save(tmp_path / 'snapshots/older.json')
    later.save(tmp_path / 'snapshots/later.json')
    vis = _all()
    vis['metric.steam_playtime'] = False
    ds.save_visibility(vis)
    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        w = pa.PlayerWindow()
        try:
            w.show()
            _wait()
            label = w._steam_playtime_label
            latest_x = w.snapshot_latest_button.x()
            # 右端のバージョン表示も動かない
            ver_x = w._ver_label.x()
            # 保存済みのオフで起動すると隠れている
            assert label.isHidden()
            # スナップショットを切り替えても隠れたまま（文字は更新する）
            for snap in (older, later):
                w.snapshot_combo.setCurrentIndex(w.snapshot_combo.findData(snap.taken_at))
                _wait(50)
                assert label.isHidden()
            assert label.text() == 'Steam playtime: 123h 5m'
            # オンで表示、オフでまた隠れる（ほかのボタンの位置は変わらない）
            ds.save_visibility(_all())
            _wait()
            assert label.isVisible()
            assert w.snapshot_latest_button.x() == latest_x and w._ver_label.x() == ver_x
            ds.save_visibility(vis)
            _wait()
            assert label.isHidden()
            assert w.snapshot_latest_button.x() == latest_x and w._ver_label.x() == ver_x
        finally:
            _dispose(w)
