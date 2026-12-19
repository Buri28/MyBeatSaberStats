"""比較画面: 行の高さを ▲ で広げて ▼ で戻すと、初期の自動フィット高さに戻ること。"""
import sys
from contextlib import ExitStack
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from test_top_compare_pp import isolate_ui, ROOT, sv
from mybeatsaberstats import theme


def _show(d):
    # 画面に出さずに開く。画面に出すと Windows が画面より大きいウィンドウを削り、
    # 拡大率 150% の 1707x960 などでは 1700x1000 が 940 の高さになって、行高の期待値がずれる。
    d.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    d.show()


def _open(tmp_path, stack, size=(1700, 1000)):
    data = tmp_path
    (data / 'snapshots').mkdir(); (data / 'cache').mkdir()
    for name in ('76561198324870685_20261118-121840.json', '76561198324870685_20261118-122702.json'):
        (data / 'snapshots' / name).write_bytes((ROOT / 'snapshots' / name).read_bytes())
    (data / 'compare.json').write_bytes((ROOT / 'cache/snapshot_compare.json').read_bytes())
    app = QApplication.instance() or QApplication([])
    theme.apply_dark(app)
    isolate_ui(stack, data)
    if True:
        d = sv.SnapshotCompareDialog(initial_steam_id='76561198324870685')
        d.resize(*size); _show(d); QTest.qWait(300)
        return d


NAMES = ('table', 'table_acc', 'ss_star_table', 'bl_star_table', 'acc_cmp_table')


def _state(d):
    QTest.qWait(400)
    return ({n: getattr(d, n).rowHeight(0) for n in NAMES},
            {n: getattr(d, n).verticalScrollBar().isVisible() for n in NAMES})


def _click(d, seq):
    for c in seq:
        (d._on_row_height_up if c == 'u' else d._on_row_height_dn)()
        QTest.qWait(80)


def _run(tmp_path, seq, name=None):
    with ExitStack() as stack:
        d = _open(tmp_path, stack)
        h0, sb0 = _state(d)
        print('initial', seq, h0, sb0)
        _click(d, seq)
        h1, sb1 = _state(d)
        print('after  ', seq, h1, sb1, d._manual_row_height)
        if name:
            d.grab().save(str(ROOT / 'verification' / 'row-height-updn' / name))
        d.close()
    assert not sb0['table'] and not sb0['table_acc'], sb0
    assert h1 == h0, (seq, h0, h1)
    assert sb1 == sb0, (seq, sb1)
    assert d._manual_row_height is False


def test_return_at_autofit_18(tmp_path):
    # 1540x887 では収まる行高 19 より 1 段階小さい 18（右は 21）。▲▼の往復で 18 に戻る。
    for i, seq in enumerate(('ud', 'du', 'uuddud')):
        with ExitStack() as stack:
            (tmp_path / str(i)).mkdir()
            d = _open(tmp_path / str(i), stack, (1540, 887))
            h0 = d.table.rowHeight(0)
            _click(d, seq)
            h1 = d.table.rowHeight(0); m = d._manual_row_height
            d.grab().save(str(ROOT / 'verification' / 'row-height-updn' / f'size1540-{seq}.png'))
            d.close()
        assert h0 == 18 and h1 == h0 and m is False, (seq, h0, h1, m)


def test_up_then_down(tmp_path):
    _run(tmp_path, 'ud', 'after-up-down.png')


def test_down_then_up(tmp_path):
    _run(tmp_path, 'du', 'after-down-up.png')


def test_round_trips(tmp_path):
    _run(tmp_path, 'uuuddduuddud', 'after-round-trips.png')


def test_eight_up_eight_down(tmp_path):
    _run(tmp_path, 'u' * 8 + 'd' * 8)


def test_resize_after_return_keeps_autofit(tmp_path):
    results = []
    for clicks in ('', 'ud'):
        with ExitStack() as stack:
            (tmp_path / ('r' + clicks)).mkdir()
            d = _open(tmp_path / ('r' + clicks), stack)
            _click(d, clicks)
            for size in ((1300, 760), (1700, 1000)):
                d.resize(*size); QTest.qWait(300)
                results.append((clicks, size, d._manual_row_height, _state(d)))
            d.close()
    base, test = results[:2], results[2:]
    for (_, size, _, st0), (_, _, manual, st1) in zip(base, test):
        assert manual is False
        assert st1 == st0, (size, st0, st1)


def test_single_step_changes_actual_height_by_one(tmp_path):
    for c in 'ud':
        with ExitStack() as stack:
            d = _open(tmp_path / c, stack, (1540, 887)) if (tmp_path / c).mkdir() is None else None
            h0 = d.table.rowHeight(0)
            _click(d, c)
            h1 = d.table.rowHeight(0)
            d.close()
        assert h1 == h0 + (1 if c == 'u' else -1), (c, h0, h1)


def test_manual_then_widen_window_down_goes_down(tmp_path):
    with ExitStack() as stack:
        d = _open(tmp_path, stack, (1540, 887))
        _click(d, 'uu')
        h = d.table.rowHeight(0)
        d.resize(1700, 1000); QTest.qWait(400)
        assert d.table.rowHeight(0) == h  # 手動なので変わらない
        _click(d, 'd')
        h1 = d.table.rowHeight(0)
        d.close()
    assert h1 == h - 1, (h, h1)


def test_loaded_manual_height_returns_to_auto(tmp_path):
    # 設定読込直後の手動高さ（左 21・右 22）から▼で自動（左 20・右 21）に戻ること。
    with ExitStack() as stack:
        d = _open(tmp_path, stack)
        d._row_height = 21; d._right_row_height = 22; d._manual_row_height = True; d._row_step_offset = 1
        d._apply_row_height(); QTest.qWait(400)
        assert d.table.rowHeight(0) == 21
        _click(d, 'd')
        h = d.table.rowHeight(0); m = d._manual_row_height
        d.close()
    assert h == 20 and m is False, (h, m)


RIGHT = ('ss_star_table', 'bl_star_table', 'acc_cmp_table')
LEFT = ('table', 'table_acc')


def _lr(d):
    QTest.qWait(300)
    return ([getattr(d, n).rowHeight(0) for n in LEFT], [getattr(d, n).rowHeight(0) for n in RIGHT])


def test_left_right_independent(tmp_path):
    with ExitStack() as stack:
        d = _open(tmp_path, stack, (1540, 887))
        l0, r0 = _lr(d)
        assert l0 == [18, 18] and r0 == [21, 21, 21], (l0, r0)
        for c, dl in (('u', 1), ('u', 1), ('d', -1), ('d', -1), ('d', -1), ('u', 1)):
            before = _lr(d)
            _click(d, c)
            after = _lr(d)
            assert after[0] == [x + dl for x in before[0]], (c, before, after)
            assert after[1] == [x + dl for x in before[1]], (c, before, after)
        # 往復後は左右とも元の高さ（左は自動へ戻り、右は 21 のまま）
        assert _lr(d) == (l0, r0) and d._manual_row_height is False
        d.close()


def test_limit_keeps_difference(tmp_path):
    # 左が下限 8 のときは右も動かさない（左右の差を崩さない）。
    with ExitStack() as stack:
        d = _open(tmp_path, stack, (1540, 887))
        d._row_height = 8; d._manual_row_height = True
        d._apply_row_height(); QTest.qWait(300)
        _click(d, 'd')
        l, r = _lr(d)
        d.close()
    assert l == [8, 8] and r == [21, 21, 21], (l, r)


def test_save_restore_separately_and_legacy(tmp_path):
    with ExitStack() as stack:
        d = _open(tmp_path, stack, (1540, 887))
        _click(d, 'uuu'); _click(d, 'ddddd')
        saved = _lr(d); d._save_last_selection()
        import json
        data = json.loads(d._settings_path().read_text(encoding='utf-8'))
        assert data['ui_right_row_height'] == saved[1][0] and data['ui_row_height'] == saved[0][0], data
        d.close()
        d2 = sv.SnapshotCompareDialog(initial_steam_id='76561198324870685')
        d2.resize(1540, 887); _show(d2); QTest.qWait(500)
        assert _lr(d2) == saved, (saved, _lr(d2))
        d2.close()
        # 旧形式: ui_row_height だけ
        data.pop('ui_right_row_height'); data['ui_row_height'] = 23; data['ui_manual_row_height'] = True
        d2._settings_path().write_text(json.dumps(data), encoding='utf-8')
        d3 = sv.SnapshotCompareDialog(initial_steam_id='76561198324870685')
        d3.resize(1540, 887); _show(d3); QTest.qWait(500)
        l, r = _lr(d3)
        d3.close()
    # 旧形式の左右共通の値は、左を右より 1 段階小さくして開く
    assert l == [22, 22] and r == [23, 23, 23], (l, r)


def test_default_layout_resets_both(tmp_path):
    with ExitStack() as stack:
        d = _open(tmp_path, stack, (1540, 887))
        _click(d, 'uuuu')
        d._on_default_layout(); QTest.qWait(500)
        l, r = _lr(d)
        d.close()
    assert d._manual_row_height is False and r == [21, 21, 21] and l == [18, 18], (l, r)


def test_left_default_one_step_smaller_than_right(tmp_path):
    # 広いウィンドウでは左の既定 20・右の既定 21。▲▼で揃えず、左は右より 1 小さいまま動く。
    with ExitStack() as stack:
        d = _open(tmp_path, stack, (1700, 1000))
        l0, r0 = _lr(d)
        assert l0 == [20, 20] and r0 == [21, 21, 21], (l0, r0)
        for c, dl in (('u', 1), ('u', 1), ('d', -1), ('d', -1), ('d', -1), ('u', 1)):
            _click(d, c)
            l, r = _lr(d)
            assert l[0] == r[0] - 1, (c, l, r)
        assert _lr(d) == (l0, r0) and d._manual_row_height is False
        sb = {n: getattr(d, n).verticalScrollBar().isVisible() for n in LEFT}
        d.close()
    assert sb == {'table': False, 'table_acc': False}, sb


def test_legacy_auto_21_loads_as_left_default(tmp_path):
    # 以前の既定 21（自動）で保存した設定を開いても、左は新しい既定 20、右は 21。
    import json
    for i, extra in enumerate(({'ui_manual_row_height': False}, {})):
        with ExitStack() as stack:
            (tmp_path / str(i)).mkdir()
            d = _open(tmp_path / str(i), stack, (1700, 1000))
            path = d._settings_path(); d.close()
            data = json.loads(path.read_text(encoding='utf-8'))
            data.pop('ui_manual_row_height', None); data.pop('ui_right_row_height', None)
            data.update({'ui_row_height': 21, 'ui_window_width': 1700, 'ui_window_height': 1000}, **extra)
            path.write_text(json.dumps(data), encoding='utf-8')
            d2 = sv.SnapshotCompareDialog(initial_steam_id='76561198324870685')
            d2.resize(1700, 1000); _show(d2); QTest.qWait(500)
            l, r = _lr(d2); m = d2._manual_row_height
            d2.close()
        assert l == [20, 20] and r == [21, 21, 21] and m is False, (extra, l, r, m)


def test_settings_without_row_height_stays_auto(tmp_path):
    # 行高を保存する前の設定（ui_row_height も印も無い）は自動フィットのまま開く。
    import json
    with ExitStack() as stack:
        d = _open(tmp_path, stack, (1700, 1000))
        path = d._settings_path(); d.close()
        data = json.loads(path.read_text(encoding='utf-8'))
        for k in ('ui_row_height', 'ui_right_row_height', 'ui_manual_row_height'):
            data.pop(k, None)
        data.update(ui_window_width=1700, ui_window_height=1000)
        path.write_text(json.dumps(data), encoding='utf-8')
        d2 = sv.SnapshotCompareDialog(initial_steam_id='76561198324870685')
        d2.resize(1700, 1000); _show(d2); QTest.qWait(500)
        l, r = _lr(d2); m = d2._manual_row_height
        d2.close()
    assert l == [20, 20] and r == [21, 21, 21] and m is False, (l, r, m)


def test_up_from_auto_below_cap_goes_manual(tmp_path):
    # 自動フィットで上限より小さいとき、▲は必ず 1 大きくなり手動になる。
    with ExitStack() as stack:
        d = _open(tmp_path, stack, (1540, 887))
        d._auto_row_height = d.table.rowHeight(0) + 1  # 横スクロールバー分ずれた状態を再現
        h0 = d.table.rowHeight(0)
        d._on_row_height_up(); QTest.qWait(300)
        h1 = d.table.rowHeight(0); m = d._manual_row_height
        d.close()
    assert h1 == h0 + 1 and m is True, (h0, h1, m)


def test_left_one_step_below_right_or_fit(tmp_path):
    # 左は「右の行高と収まる行高の小さい方」より 1 段階小さい。▲▼・リサイズ・再起動・デフォルトレイアウトでも
    # 左右の差は変わらず、上限・下限では左右とも動かない。
    import json
    with ExitStack() as stack:
        d = _open(tmp_path, stack, (1540, 887))
        for size in ((1540, 887), (1700, 1000), (1540, 1100), (1300, 760)):
            d.resize(*size); QTest.qWait(300)
            l, r = _lr(d)
            assert l[0] == max(d._readable_row_height, min(r[0], d._fit_row_height) - 1), (size, l, r)
            assert l[0] < r[0], (size, l, r)
        d.resize(1540, 887); QTest.qWait(300)
        l0, r0 = _lr(d)
        diff = r0[0] - l0[0]
        for c in 'uuuuddddddddduuuuu':
            _click(d, c)
            l, r = _lr(d)
            assert r[0] - l[0] == diff and l[0] == l[1], (c, l, r)
        assert _lr(d) == (l0, r0) and d._manual_row_height is False
        # 上限: 右 40 で ▲ を押しても左右とも動かない
        d._row_height = 40 - diff; d._right_row_height = 40; d._manual_row_height = True
        d._apply_row_height(); _click(d, 'u')
        assert _lr(d) == ([40 - diff] * 2, [40] * 3)
        # 手動で保存 → 再起動しても差を保つ
        d._right_row_height = 24; d._row_height = 24 - diff; d._apply_row_height()
        d._save_last_selection(); saved = _lr(d); d.close()
        d2 = sv.SnapshotCompareDialog(initial_steam_id='76561198324870685')
        d2.resize(1540, 887); _show(d2); QTest.qWait(500)
        assert _lr(d2) == saved, (saved, _lr(d2))
        d2._on_default_layout(); QTest.qWait(500)
        assert _lr(d2) == (l0, r0) and d2._manual_row_height is False
        d2._save_last_selection(); d2.close()
        assert json.loads(d2._settings_path().read_text(encoding='utf-8'))['ui_manual_row_height'] is False
        d3 = sv.SnapshotCompareDialog(initial_steam_id='76561198324870685')
        d3.resize(1540, 887); _show(d3); QTest.qWait(500)
        got = _lr(d3); d3.close()
    assert got == (l0, r0), (l0, r0, got)


def test_return_to_auto_by_step_count(tmp_path):
    # レビュー指摘: 高さの値で比べると戻れない場合があった。段階数で戻ることを確かめる。
    import json
    with ExitStack() as stack:
        d = _open(tmp_path, stack, (1540, 887))
        base = _lr(d)
        # 手動中にウィンドウの大きさを変えて収まる高さが変わっても、▲▼の往復で自動へ戻る
        _click(d, 'u'); d.resize(1540, 820); QTest.qWait(300); _click(d, 'd')
        assert d._manual_row_height is False
        d.resize(1540, 887); QTest.qWait(300)
        assert _lr(d) == base
        # Metric 表を隠したまま ▲ → 表示して ▼ で自動へ戻り、差も元のまま
        d.btn_toggle_metric.click(); QTest.qWait(300)
        _click(d, 'u'); d.btn_toggle_metric.click(); QTest.qWait(300)
        l, r = _lr(d)
        assert r[0] - l[0] == base[1][0] - base[0][0], (l, r, base)
        _click(d, 'd')
        assert d._manual_row_height is False and _lr(d) == base
        # 段階数は保存され、再起動後も ▼ で自動へ戻る
        _click(d, 'uu'); d._save_last_selection(); d.close()
        d2 = sv.SnapshotCompareDialog(initial_steam_id='76561198324870685')
        d2.resize(1540, 887); _show(d2); QTest.qWait(500)
        _click(d2, 'dd')
        assert d2._manual_row_height is False and _lr(d2) == base
        path = d2._settings_path(); d2.close()
        # 古い 1 値の設定（25）は、右が既定 21 に戻ったところで自動へ戻る
        data = json.loads(path.read_text(encoding='utf-8'))
        for k in ('ui_right_row_height', 'ui_row_step_offset'):
            data.pop(k, None)
        data.update(ui_row_height=25, ui_manual_row_height=True)
        path.write_text(json.dumps(data), encoding='utf-8')
        d3 = sv.SnapshotCompareDialog(initial_steam_id='76561198324870685')
        d3.resize(1540, 887); _show(d3); QTest.qWait(500)
        assert _lr(d3) == ([24, 24], [25, 25, 25])
        _click(d3, 'dddd')
        got = (_lr(d3), d3._manual_row_height); d3.close()
    assert got == (base, False), (got, base)
