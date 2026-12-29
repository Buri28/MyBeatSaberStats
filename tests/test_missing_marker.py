"""値が無いセルは、どの一覧でも半角ハイフン「-」1文字になることの回帰テスト。"""
import ast
from dataclasses import MISSING as NO_DEFAULT, fields
from contextlib import ExitStack
from pathlib import Path

from PySide6.QtWidgets import QTableWidget

from mybeatsaberstats import player_app as pa, playlist_view as pv, snapshot_view as sv, ss_realm
from mybeatsaberstats.numfmt import MISSING, or_missing
from mybeatsaberstats.snapshot import Snapshot
from test_playlist_link_refresh import _settle, env  # noqa: F401
from test_top_compare_pp import app, isolate_ui  # noqa: F401

SRC = Path(__file__).resolve().parents[1] / "src" / "mybeatsaberstats"
# 欠損記号として使ってはいけない文字列（そのものが1つの文字列定数になっているもの）
OTHER_MARKERS = {"—", "–", "―", "‒", "−", "－", "‐", "ー", "--", "N/A", "n/a", "?", "？"}
# 欠損ではない使い方: (ファイル, 文字列)
NOT_A_MARKER = {
    ("playlist_view.py", "–"),   # ★の範囲指定の区切り
    ("snapshot_view.py", "−"),   # 負のプレイ時間の符号
    ("mtran.py", "?"),           # URL の検査
    ("accsaber_reloaded.py", "?"),                     # URL の分割
    ("collector/beatleader.py", "?"), ("collector/scoresaber.py", "?"),      # 進捗・ログの総ページ数
    ("collector/collector.py", "?"), ("collector/scoresaber_v3.py", "?"),    # 同上
    ("playlist_view.py", "?"),   # 開発用ログの列名
}


def test_no_other_missing_marker_in_source():
    found = []
    for path in SRC.rglob("*.py"):
        name = path.relative_to(SRC).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if (isinstance(node, ast.Constant) and node.value in OTHER_MARKERS
                    and (name, node.value) not in NOT_A_MARKER):
                found.append(f"{name}:{node.lineno}: {node.value!r}")
    assert not found, found


def test_or_missing():
    assert [or_missing(v) for v in (None, "", 0, 0.0, "0", -1, "a")] == [MISSING, MISSING, "0", "0.0", "0", "-1", "a"]


def _texts(table: QTableWidget, skip_cols=()):
    """表の全セル（非表示の行・列を含む）の文字列。結合されて隠れたセルは除く。"""
    for r in range(table.rowCount()):
        for c in range(table.columnCount()):
            if c not in skip_cols:
                item = table.item(r, c)
                yield (r, c), None if item is None else item.text()


def _empty_snapshot(taken_at: str) -> Snapshot:
    values = {f.name: None for f in fields(Snapshot)
              if f.default is NO_DEFAULT and f.default_factory is NO_DEFAULT}
    values.update(taken_at=taken_at, steam_id="76561197960265728")
    return Snapshot(**values)


def _assert_no_bad(table, skip_cols=(), allow=()):
    bad = [(pos, text) for pos, text in _texts(table, skip_cols)
           if (text is None or not text or text in OTHER_MARKERS) and pos not in allow]
    assert not bad, bad


def test_stats_and_compare_without_values(app, tmp_path):
    for i, taken in enumerate(("2026-11-18T11:00:00Z", "2026-11-18T12:00:00Z")):
        _empty_snapshot(taken).save(tmp_path / f"snapshots/{i}.json")
    with ExitStack() as stack:
        isolate_ui(stack, tmp_path)
        saved = ss_realm.load_mode()
        stack.callback(ss_realm.save_mode, saved)
        for mode in (ss_realm.PPV2, ss_realm.PPV3):
            ss_realm.save_mode(mode)
            w = pa.PlayerWindow()
            d = sv.SnapshotCompareDialog(initial_steam_id="76561197960265728")
            try:
                for table in (w.ss_info_table, w.bl_info_table):
                    values = [table.item(r, c).text() for r in range(table.rowCount()) for c in (1, 3, 5)]
                    # ID は steam_id が入る。それ以外は値が無い
                    assert set(values) <= {MISSING, "76561197960265728"}, values
                _assert_no_bad(w.acc_rl_table)
                assert {w.acc_rl_table.item(r, c).text() for r in range(4) for c in range(1, 6)} == {MISSING}
                _assert_no_bad(w.star_table)
                _assert_no_bad(w.bl_star_table)
                assert {w.bl_pp_table.item(r, 1).text() for r in range(3)} == {MISSING}
                # 比較画面: 0・1 列は行の見出し（アイコンは結合セル）
                for table in (d.table, d.table_acc):
                    bad = [(pos, t) for pos, t in _texts(table, (0, 1)) if not t or t in OTHER_MARKERS]
                    assert not bad, bad
                bad = [(pos, t) for pos, t in _texts(d.acc_cmp_table, (0,)) if t != MISSING]
                assert not bad, bad
                for table in (d.ss_star_table, d.bl_star_table):
                    _assert_no_bad(table)
            finally:
                d.close()
                w.close()


def test_playlist_lists_without_values(env):
    _, make, _ = env
    entry = pv.MapEntry(song_name="song", song_author="", mapper="", song_hash="A" * 40, difficulty="",
                        mode="", stars=0.0, max_pp=0, player_pp=0, cleared=False, nf_clear=False,
                        player_acc=0, player_rank=0, leaderboard_id="", source="scoresaber",
                        memo_chart_known=False)
    w = make()
    # 値が無いことに意味がある列と、ボタン・画像の列
    blank = {pv._COL_STATUS, pv._COL_COVER, pv._COL_MEMO, pv._COL_ONECLICK, pv._COL_DELETE, pv._COL_MOD,
             *pv._FC_COLUMNS.values()}
    for tab, table in (("snapshot", w._snapshot_table), ("maps", w._maps_table)):
        w.select_source_tab(tab)
        _settle(w)
        w._all_entries = w._filtered = [entry]
        w._refresh_table([entry])
        _settle(w)
        assert table.rowCount() == 1
        skip = blank | {pv._STAR_DELTA_COL}
        cells = dict(_texts(table, skip))
        bad = {c: t for (_, c), t in cells.items()
               if t != MISSING and c != pv._COL_SONG and not (c == pv._COL_BL_MAPPER_PLAYED and t == "0")}
        assert not bad, bad
    w._set_star_delta_item(w._snapshot_table, 0, entry)
    assert w._snapshot_table.item(0, pv._STAR_DELTA_COL).text() == MISSING
