"""Stats 画面と比較画面で共通に使う「表示設定」（項目ごとの表示・非表示）。

設定は settings.json の ``display_visibility``（キー → bool）に保存する。キーが無い項目は表示。
保存すると、登録した画面（Stats 画面・比較画面）に知らせ、開いている画面へすぐ反映する。
"""

from __future__ import annotations

import json
from typing import Callable, Iterable
from weakref import WeakMethod

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from . import settings_store
from .tooltips import SPP_TOOLTIP, localize_button_box, set_text, set_tooltip, set_window_title, ui_text

SETTINGS_KEY = "display_visibility"

# 項目がどちらの画面にあるか
BOTH = "both"
STATS = "stats"
COMPARE = "compare"

# (グループのキー, (英語, 日本語) の見出し, グループ全体の画面, [(キー, (英語, 日本語) の名前, 画面)])
# ゲーム・サービスの用語（Clears、FC、NF、PP など）は訳さない。
GROUPS: tuple[tuple[str, tuple[str, str], str, tuple[tuple[str, tuple[str, str], str], ...]], ...] = (
    ("services", ("Services", "サービス"), BOTH, (
        ("svc.scoresaber", ("ScoreSaber", "ScoreSaber"), BOTH),
        ("svc.beatleader", ("BeatLeader", "BeatLeader"), BOTH),
        ("svc.accsaber", ("AccSaber", "AccSaber"), BOTH),
        ("svc.metric", ("Metric table", "Metric 表"), COMPARE),
    )),
    ("star", ("★ table columns", "★表の列"), BOTH, (
        ("star.maps", ("Maps", "Maps"), STATS),
        ("star.clears", ("Clears", "Clears"), BOTH),
        ("star.clear_rate", ("Clear Rate", "Clear Rate"), BOTH),
        ("star.fc", ("FC", "FC"), BOTH),
        ("star.fc_rate", ("FC Rate", "FC Rate"), BOTH),
        ("star.avg_acc", ("Avg ACC", "Avg ACC"), BOTH),
        ("star.nf", ("NF", "NF"), STATS),
        ("star.ss", ("SS", "SS"), STATS),
        ("star.na", ("NA", "NA"), STATS),
        ("star.pp", ("PP", "PP"), BOTH),
        ("star.spp", ("SPP", "SPP"), BOTH),
    )),
    ("info", ("Player info table", "上の情報表"), STATS, (
        ("info.id", ("ID", "ID"), STATS),
        ("info.rank", ("Rank", "Rank"), STATS),
        ("info.pp", ("PP", "PP"), STATS),
        ("info.avg_acc", ("Avg ACC", "Avg ACC"), STATS),
        ("info.total_play_count", ("Total Play Count", "Total Play Count"), STATS),
        ("info.ranked_play_count", ("Ranked Play Count", "Ranked Play Count"), STATS),
    )),
    ("bottom", ("Bottom area", "下段"), STATS, (
        ("bottom.buttons", ("Buttons (Unplayed Playlist / Campaigns / Milestones)",
                            "ボタン列（未プレイのプレイリスト／キャンペーン／マイルストーン）"), STATS),
        ("bottom.bl_skill", ("BeatLeader Skill", "BeatLeader Skill"), STATS),
        ("bottom.events", ("Events", "イベント"), STATS),
    )),
    ("acc", ("AccSaber columns", "AccSaber の列"), BOTH, (
        ("acc.ap", ("AP", "AP"), BOTH),
        ("acc.rank", ("Rank", "Rank"), BOTH),
        ("acc.play_count", ("Play Count", "Play Count"), BOTH),
        ("acc.avg_acc", ("Avg Acc", "Avg Acc"), BOTH),
        ("acc.skill_level", ("Skill Level", "Skill Level"), BOTH),
    )),
    ("metric", ("Metric table rows", "Metric 表の行"), COMPARE, (
        ("metric.pp", ("PP", "PP"), COMPARE),
        ("metric.rank", ("Rank", "Rank"), COMPARE),
        ("metric.avg_ranked_acc", ("Avg Ranked Acc", "Avg Ranked Acc"), COMPARE),
        ("metric.total_play_count", ("Total Play Count", "Total Play Count"), COMPARE),
        ("metric.ranked_play_count", ("Ranked Play Count", "Ranked Play Count"), COMPARE),
        ("metric.prestige", ("Prestige", "Prestige"), COMPARE),
        ("metric.acc_pp", ("Acc PP", "Acc PP"), COMPARE),
        ("metric.tech_pp", ("Tech PP", "Tech PP"), COMPARE),
        ("metric.pass_pp", ("Pass PP", "Pass PP"), COMPARE),
    )),
    # Stats 画面上部のラベルと比較画面の Metric 表の行の両方に効く。
    # キー名は以前（Metric 表の行のグループにあった頃）のまま。保存済みの値を引き継ぐため
    ("other", ("Other", "その他"), BOTH, (
        ("metric.steam_playtime", ("Steam playtime", "Steam プレイ時間"), BOTH),
    )),
)

ALL_KEYS: tuple[str, ...] = tuple(key for _g, _t, _s, items in GROUPS for key, _l, _s2 in items)

# 比較画面の★表の列群（Clear 群・FC 群・Acc 群・PP 群・SPP 群）が使う設定。
# どれか 1 つでも表示なら、その列群を出す。比較画面のチェックを切り替えると、ここにある全部を同じ値にする。
COMPARE_STAR_GROUPS: dict[str, tuple[str, ...]] = {
    "clear": ("star.clears", "star.clear_rate"),
    "fc": ("star.fc", "star.fc_rate"),
    "acc": ("star.avg_acc",),
    "pp": ("star.pp",),
    "spp": ("star.spp",),
}

# 比較画面が以前 snapshot_compare.json に保存していた状態 → 表示設定のキー（初回だけ引き継ぐ）
_LEGACY_COMPARE_KEYS: dict[str, tuple[str, ...]] = {
    "ui_toggle_metric": ("svc.metric",),
    "ui_toggle_ss": ("svc.scoresaber",),
    "ui_toggle_bl": ("svc.beatleader",),
    "ui_col_clear": COMPARE_STAR_GROUPS["clear"],
    "ui_col_fc": COMPARE_STAR_GROUPS["fc"],
    "ui_col_acc": COMPARE_STAR_GROUPS["acc"],
    "ui_col_pp": COMPARE_STAR_GROUPS["pp"],
    "ui_col_starpp": COMPARE_STAR_GROUPS["spp"],
}
LEGACY_COMPARE_KEYS: tuple[str, ...] = tuple(_LEGACY_COMPARE_KEYS)


def _legacy_compare_path():
    return settings_store._CACHE_DIR / "snapshot_compare.json"


def _normalize(raw) -> dict[str, bool]:
    vis = {key: True for key in ALL_KEYS}
    if isinstance(raw, dict):
        for key in ALL_KEYS:
            if key in raw:
                vis[key] = bool(raw[key])
    return vis


def _migrate_from_compare(path=None) -> dict[str, bool]:
    """比較画面が保存していた列チェック・Metric/SS/BL の状態を表示設定の形にする。"""
    vis: dict[str, bool] = {}
    try:
        path = path or _legacy_compare_path()
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except Exception:  # noqa: BLE001
        data = {}
    if not isinstance(data, dict):
        return vis
    for legacy, keys in _LEGACY_COMPARE_KEYS.items():
        if legacy in data:
            for key in keys:
                vis[key] = bool(data[legacy])
    return vis


def load_visibility(*, legacy_compare_path=None) -> dict[str, bool]:
    """全項目の表示（True）・非表示（False）を返す。

    まだ表示設定を保存していなければ、比較画面の以前の状態（snapshot_compare.json）を引き継いで保存する（初回だけ）。
    legacy_compare_path は比較画面が使う設定ファイル（省略すると cache/snapshot_compare.json）。
    """
    settings = settings_store.load_settings()
    if SETTINGS_KEY in settings:
        return _normalize(settings.get(SETTINGS_KEY))
    migrated = _migrate_from_compare(legacy_compare_path)
    vis = _normalize(migrated)
    # 設定ファイルが読めなかった（壊れている・別のプロセスが書き換え中）ときは保存しない。
    # 読めないまま保存すると、表示設定だけのファイルになり、ほかの設定が消える
    if _settings_file_readable():
        settings_store.save_settings({SETTINGS_KEY: dict(vis)})
    return vis


def _settings_file_readable() -> bool:
    """設定ファイルが無いか、JSON の dict として読めるか。"""
    path = settings_store._SETTINGS_PATH
    try:
        if not path.exists():
            return True
        return isinstance(json.loads(path.read_text(encoding="utf-8")), dict)
    except Exception:  # noqa: BLE001
        return False


def save_visibility(vis: dict[str, bool], *, raise_on_error: bool = False) -> dict[str, bool]:
    """表示設定を保存し、開いている画面に知らせる。保存した値（全キー）を返す。"""
    full = _normalize(vis)
    settings_store.save_settings({SETTINGS_KEY: dict(full)}, raise_on_error=raise_on_error)
    notify_listeners()
    return full


def update_visibility(changes: dict[str, bool]) -> dict[str, bool]:
    """一部の項目だけ変えて保存する（比較画面のトグル・チェック用）。"""
    vis = load_visibility()
    vis.update({key: bool(value) for key, value in changes.items() if key in vis})
    return save_visibility(vis)


def any_visible(vis: dict[str, bool], keys: Iterable[str]) -> bool:
    return any(vis.get(key, True) for key in keys)


_listeners: list[WeakMethod] = []


def add_listener(method: Callable[[], None]) -> None:
    """表示設定が変わったときに呼ぶメソッドを登録する（持ち主が消えたら自動で外れる）。"""
    _listeners.append(WeakMethod(method))


def notify_listeners() -> None:
    for ref in list(_listeners):
        method = ref()
        owner = getattr(method, "__self__", None)
        if method is None or (isinstance(owner, QWidget) and not isValid(owner)):
            _listeners.remove(ref)
            continue
        # 1 つの画面で反映に失敗しても、保存は済んでいるので残りの画面には知らせる
        try:
            method()
        except Exception as exc:  # noqa: BLE001
            print(f"[display_settings] failed to apply display settings: {exc!r}")


_SCOPE_NOTES = {
    STATS: ("Stats only", "Stats のみ"),
    COMPARE: ("Compare only", "比較のみ"),
}


def _with_note(texts: tuple[str, str], scope: str) -> tuple[str, str]:
    note = _SCOPE_NOTES.get(scope)
    if note is None:
        return texts
    return f"{texts[0]} ({note[0]})", f"{texts[1]}（{note[1]}）"


class DisplaySettingsDialog(QDialog):
    """項目ごとの表示・非表示をチェックで選ぶウィンドウ。OK で保存し、キャンセルでは何も変えない。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        set_window_title(self, "Display Settings", "表示設定")
        self._checks: dict[str, QCheckBox] = {}
        vis = load_visibility()

        layout = QVBoxLayout(self)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        # 左の列: サービス・★表の列 / 中央: 情報表・下段・AccSaber の列 / 右: Metric 表の行・その他
        positions = {
            "services": (0, 0), "star": (1, 0),
            "info": (0, 1), "bottom": (1, 1), "acc": (2, 1),
            "metric": (0, 2), "other": (2, 2),
        }
        spans = {"star": 2, "metric": 2}
        for group_key, title, group_scope, items in GROUPS:
            box = QGroupBox(self)
            set_text(box, *_with_note(title, group_scope))
            box_layout = QVBoxLayout(box)
            box_layout.setContentsMargins(9, 16, 9, 9)  # 見出しと 1 行目のチェックが接しないよう上を広めに
            box_layout.setSpacing(4)
            for key, label, scope in items:
                chk = QCheckBox(box)
                # グループ全体が片方の画面だけのときは、見出しにだけ注記を付ける
                set_text(chk, *(_with_note(label, scope) if group_scope == BOTH else label))
                if key == "star.spp":
                    set_tooltip(chk, *SPP_TOOLTIP)
                chk.setChecked(vis[key])
                box_layout.addWidget(chk)
                self._checks[key] = chk
            box_layout.addStretch(1)
            row, col = positions[group_key]
            grid.addWidget(box, row, col, spans.get(group_key, 1), 1)
        layout.addLayout(grid)

        bottom = QHBoxLayout()
        self._btn_all = QPushButton(self)
        set_text(self._btn_all, "Show All", "すべて表示")
        set_tooltip(self._btn_all, "Check every item", "すべての項目にチェックを付けます")
        self._btn_all.clicked.connect(lambda: self._set_all(True))
        bottom.addWidget(self._btn_all)
        bottom.addStretch(1)
        self._buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        localize_button_box(self._buttons)
        self._buttons.accepted.connect(self._on_ok)
        self._buttons.rejected.connect(self.reject)
        bottom.addWidget(self._buttons)
        layout.addLayout(bottom)

    def _set_all(self, checked: bool) -> None:
        for chk in self._checks.values():
            chk.setChecked(checked)

    def values(self) -> dict[str, bool]:
        return {key: chk.isChecked() for key, chk in self._checks.items()}

    def _on_ok(self) -> None:
        try:
            save_visibility(self.values(), raise_on_error=True)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, ui_text("Display Settings", "表示設定"), ui_text(
                f"Could not save settings:\n{exc}", f"設定を保存できませんでした:\n{exc}"))
            return
        self.accept()


def open_display_settings(parent: QWidget | None = None) -> bool:
    """表示設定のウィンドウを開く。OK で保存したら True。"""
    dlg = DisplaySettingsDialog(parent)
    try:
        return dlg.exec() == QDialog.DialogCode.Accepted
    finally:
        # 開くたびに作るので、閉じたら消す（チェックが言語切替の登録先に残り続けないように）
        dlg.deleteLater()
