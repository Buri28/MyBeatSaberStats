"""プレイリスト名・カバー画像・バッチ設定の一覧で、並び順の矢印（降順 ↓・昇順 ↑）が一致することを確かめる。"""
import pytest

from mybeatsaberstats import playlist_view as pv
from mybeatsaberstats.playlist.batch_config import _display_sort_label

_ARROWS = {"desc": "↓", "asc": "↑"}


def _expected_dir(sort_mode: str) -> str:
    """sort_mode の末尾から本来の向きを求める（高い順 = 降順、低い順 = 昇順）。"""
    if sort_mode.endswith(("_desc", "_high")):
        return "desc"
    assert sort_mode.endswith(("_asc", "_low")), sort_mode
    return "asc"


@pytest.mark.parametrize("sort_mode", sorted(pv._SORT_SYMBOL))
def test_sort_arrows_agree(sort_mode: str) -> None:
    # ⇧Votes・⇩Votes は先頭の記号が指標名の一部なので、末尾の文字だけを向きとして見る
    expected = _expected_dir(sort_mode)
    assert pv._sort_dir_from_mode(sort_mode) == expected
    assert pv._SORT_SYMBOL[sort_mode][-1] == _ARROWS[expected]
    assert _display_sort_label(sort_mode)[-1] == _ARROWS[expected]


@pytest.mark.parametrize(
    "sort_mode",
    ["fc_desc", "fc_asc", "bs_rate_high", "bs_rate_low", "bs_upvotes_high", "bs_upvotes_low",
     "bs_downvotes_high", "bs_downvotes_low"],
)
def test_exported_title_matches_cover_direction(sort_mode: str, tmp_path, monkeypatch) -> None:
    """書き出したファイルの名前の矢印と、使われたカバーの向きが一致する。"""
    import json

    monkeypatch.setattr(pv, "_make_playlist_cover", lambda kind, label="", sort_dir="asc", source="": sort_dir)
    cfg = pv._BatchConfig(label="x", filename_base="", source="bs" if sort_mode.startswith("bs_") else "ss",
                          split_mode="single", sort_mode=sort_mode)
    saved: list = []
    errors: list = []
    pv._write_config_files([], cfg, tmp_path, saved, errors, pv._pregenerate_covers([cfg]))
    assert not errors and len(saved) == 1
    data = json.loads((tmp_path / saved[0]).read_text(encoding="utf-8"))
    assert data["image"] == _expected_dir(sort_mode)
    assert data["playlistTitle"][-1] == _ARROWS[data["image"]]


def test_cover_direction_follows_every_table_column() -> None:
    """画面のどの列で並べても（サービス別の列を含む）、カバーの向きが見出しの並び順と一致する。"""
    from types import SimpleNamespace

    from PySide6.QtCore import Qt

    modes = set()
    for order, expected in ((Qt.SortOrder.DescendingOrder, "desc"), (Qt.SortOrder.AscendingOrder, "asc")):
        for col in range(len(pv._COL_LABELS)):
            header = SimpleNamespace(sortIndicatorSection=lambda c=col: c, sortIndicatorOrder=lambda o=order: o)
            window = SimpleNamespace(_table=SimpleNamespace(horizontalHeader=lambda h=header: h))
            mode = pv.PlaylistWindow._current_sort_mode(window)
            if _expected_dir(mode) != expected:
                # 並べ替えの対象でない列（Cover・DL など）は、向きによらず既定の ss_star_asc になる
                assert mode == "ss_star_asc"
                continue
            assert pv._sort_dir_from_mode(mode) == expected, mode
            modes.add(mode)
    assert {"ss_pp_high", "bl_pp_high", "acc_ap_high", "rl_ap_high", "memo_desc", "bs_upvotes_high"} <= modes
