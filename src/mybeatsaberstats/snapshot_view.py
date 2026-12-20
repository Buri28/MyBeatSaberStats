from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from datetime import datetime, timezone
import json
import re
from PySide6.QtCore import Qt, QTimer, QSize, QEvent, QPoint
from PySide6.QtGui import QColor, QIcon, QPalette
from . import snapshot_choices, ss_realm
from .tooltips import COMPARE_TITLE, SPP_TOOLTIP, add_language_listener, make_label, set_spp_header_tooltips, set_text, set_tooltip, set_window_title, term, ui_text
from .numfmt import fmt, trunc, trunc_int
from .theme import (
    detect_system_dark,
    label_cell_color,
    label_cell_text_color,
    diff_positive_bg,
    diff_negative_bg,
    diff_neutral_bg,
    diff_text_color,
    table_stylesheet,
    toggle_button_stylesheet,
    radio_toggle_stylesheet,
    action_button_stylesheet,
    action_button_red_stylesheet,
    action_button_green_stylesheet,
    is_dark,
    is_crystal,
)
from PySide6.QtWidgets import (
    QSpacerItem,
    QMessageBox,
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QHeaderView,
    QSizePolicy,
    QSplitter,
    QStyledItemDelegate,
)

from .snapshot import Snapshot, SNAPSHOT_DIR, BASE_DIR, RESOURCES_DIR
from . import display_settings
from .fileio import atomic_write_text


def _light_app_button_min_height() -> int:
    # クリスタルはダークと同じく全体の QSS でボタンを描くので、高さを足さない
    if is_dark() or is_crystal():
        return 0
    return 20 if detect_system_dark() else 23


class PercentageBarDelegate(QStyledItemDelegate):
    """パーセンテージ値を持つセルに簡易な横棒グラフを描画するデリゲート。

    テキスト色はダーク/ライト × バー重なりあり/なし の4パターンを個別に指定可能。
    None を指定するとパレットのデフォルト色をそのまま使用する。
    """

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        max_value: float = 100.0,
        gradient_min: float = 0.0,
        dark_text_on_bar: Optional[str] = "#3333FF",
        dark_text_off_bar: Optional[str] = "#3388FF",
        light_text_on_bar: Optional[str] = "#2222FF",
        light_text_off_bar: Optional[str] = "#111199",
    ) -> None:
        super().__init__(parent)
        self._max_value = max_value
        self._min_value = gradient_min
        self._dark_text_on_bar = dark_text_on_bar
        self._dark_text_off_bar = dark_text_off_bar
        self._light_text_on_bar = light_text_on_bar
        self._light_text_off_bar = light_text_off_bar

    def _parse_value(self, value_str) -> "Optional[float]":
        if value_str in (None, ""):
            return None
        s = str(value_str).strip()
        m = re.search(r"([-+]?\d+(?:\.\d+)?)\s*%", s)
        num_str = m.group(1) if m else s
        try:
            return float(num_str)
        except ValueError:
            return None

    def _resolve_value(self, index) -> "Optional[float]":
        """表示テキストまたは UserRole から数値を解決する。"""
        value = self._parse_value(index.data())
        if value is None:
            user_val = index.data(Qt.ItemDataRole.UserRole)
            if isinstance(user_val, (int, float)):
                value = float(user_val)
        return value

    def _compute_bar_rgb(self, value: float) -> "tuple[float, int, int, int]":
        """value からバー比率と RGB を返す。"""
        if value <= self._min_value:
            ratio = 0.0
        else:
            span = self._max_value - self._min_value
            ratio = (value - self._min_value) / span if span > 0 else 0.0
        ratio = max(0.0, min(1.0, ratio))

        if ratio <= 0.5:
            t = ratio / 0.5 if ratio > 0 else 0.0
            r, g, b = 255, int(255 * t), 0
        elif ratio <= 0.8:
            t = (ratio - 0.5) / 0.3
            r, g, b = int(255 * (1.0 - t)), 255, 0
        else:
            t = (ratio - 0.8) / 0.2
            r, g, b = 0, 255, int(255 * t / 2)
        return ratio, r, g, b

    def initStyleOption(self, option, index) -> None:  # type: ignore[override]
        super().initStyleOption(option, index)
        value = self._resolve_value(index)
        if value is None or not (self._max_value > 0):
            return

        ratio, r, g, b = self._compute_bar_rgb(value)

        if value >= self._max_value - 1e-9:
            option.font.setBold(True)

        # バー輝度に応じてテキスト色を決定（super() が setForeground 色で上書いた後に再設定）
        bar_lum = 0.299 * r + 0.587 * g + 0.114 * b
        # バーが薄いときはテキストを濃く、バーが濃いときはテキストを薄くする。閾値は30%のバー重なりで切り替える。
        use_dark_text = ratio >= 0.3 and bar_lum > 140
        dark = is_dark()
        text_color_str = (
            self._dark_text_on_bar if dark else self._light_text_on_bar
        ) if use_dark_text else (
            self._dark_text_off_bar if dark else self._light_text_off_bar
        )
        if text_color_str is not None:
            pal = option.palette
            pal.setColor(QPalette.ColorRole.Text, QColor(text_color_str))
            option.palette = pal

    def paint(self, painter, option, index):  # type: ignore[override]
        value = self._resolve_value(index)

        if value is None or not (self._max_value > 0):
            return super().paint(painter, option, index)

        ratio, r, g, b = self._compute_bar_rgb(value)

        painter.save()
        rect = option.rect.adjusted(1, 1, -1, -1)
        bar_width = int(rect.width() * ratio)
        bar_rect = rect.adjusted(0, 0, bar_width - rect.width(), 0)

        color = QColor(r, g, b if ratio > 0.8 else 0, 180)
        painter.fillRect(bar_rect, color)
        painter.restore()

        super().paint(painter, option, index)


# AccSaber Play Count バーの共通色定義（stats 画面・比較画面で共有）
# Overall=紫, True=緑, Standard=青, Tech=赤
ACC_PLAY_COLORS: dict[str, QColor] = {
    "overall":  QColor(138,  60, 224, 180),
    "true":     QColor( 26, 234, 133, 160),
    "standard": QColor( 41, 128, 255, 180),
    "tech":     QColor(255,  74,  74, 180),
}
# stats 画面の列インデックス → カテゴリ名
ACC_PLAY_COL_CATS: dict[int, str] = {1: "overall", 2: "true", 3: "standard", 4: "tech"}


class AccPlayCountBarDelegate(QStyledItemDelegate):
    """AccSaber の Play Count セルにバーを描画するデリゲート。

    stats 画面: 列インデックスを ACC_PLAY_COL_CATS で解決して色を決定する。
    比較画面: UserRole+1 に QColor が設定されている場合はそちらを優先する。
    どちらも UserRole に割合 (0.0〜1.0) が設定されているセルのみバーを描画。
    """

    @staticmethod
    def _gradient_rgb(ratio: float) -> "tuple[int, int, int]":
        """ratio (0.0–1.0) から赤→黄→緑グラデーションの RGB を返す。"""
        if ratio <= 0.5:
            t = ratio / 0.5 if ratio > 0 else 0.0
            return 255, int(255 * t), 0
        elif ratio <= 0.8:
            t = (ratio - 0.5) / 0.3
            return int(255 * (1.0 - t)), 255, 0
        else:
            t = (ratio - 0.8) / 0.2
            return 0, 255, int(255 * t / 2)

    def _resolve_color(self, ratio: float, color_raw) -> QColor:
        """UserRole+1 の値からバー色を決定する。"""
        if isinstance(color_raw, QColor):
            return color_raw
        elif color_raw is True:
            r, g, b = self._gradient_rgb(ratio)
            return QColor(r, g, b if ratio > 0.8 else 0, 180)
        else:
            cat = ACC_PLAY_COL_CATS.get(-1)  # 列インデックス不明時のフォールバック
            return QColor(128, 128, 128, 160)

    def _resolve_color_for_index(self, ratio: float, index) -> QColor:
        color_raw = index.data(Qt.ItemDataRole.UserRole + 1)
        if isinstance(color_raw, QColor):
            return color_raw
        elif color_raw is True:
            r, g, b = self._gradient_rgb(ratio)
            return QColor(r, g, b if ratio > 0.8 else 0, 180)
        else:
            cat = ACC_PLAY_COL_CATS.get(index.column())
            return ACC_PLAY_COLORS.get(cat, QColor(128, 128, 128, 160)) if cat else QColor(128, 128, 128, 160)

    def initStyleOption(self, option, index) -> None:  # type: ignore[override]
        super().initStyleOption(option, index)
        ratio_raw = index.data(Qt.ItemDataRole.UserRole)
        if ratio_raw is None:
            return
        try:
            ratio = max(0.0, min(1.0, float(ratio_raw)))
        except (TypeError, ValueError):
            return

        color_raw = index.data(Qt.ItemDataRole.UserRole + 1)
        if color_raw is not True:
            return  # 固定色バー（Play Count）はテキスト色を変えない

        # Avg Acc グラデーション: バー輝度に応じてテキスト色を設定
        r, g, b = self._gradient_rgb(ratio)
        bar_lum = 0.299 * r + 0.587 * g + 0.114 * b
        use_dark_text = ratio >= 0.3 and bar_lum > 140
        dark = is_dark()
        text_color_str = (
            "#3333FF" if dark else "#2222FF"
        ) if use_dark_text else (
            "#3388FF" if dark else "#111199"
        )
        pal = option.palette
        pal.setColor(QPalette.ColorRole.Text, QColor(text_color_str))
        option.palette = pal

    def paint(self, painter, option, index):  # type: ignore[override]
        ratio_raw = index.data(Qt.ItemDataRole.UserRole)
        if ratio_raw is None:
            return super().paint(painter, option, index)
        try:
            ratio = max(0.0, min(1.0, float(ratio_raw)))
        except (TypeError, ValueError):
            return super().paint(painter, option, index)

        color = self._resolve_color_for_index(ratio, index)

        painter.save()
        rect = option.rect.adjusted(1, 1, -1, -1)
        bar_width = int(rect.width() * ratio)
        if bar_width > 0:
            bar_rect = rect.adjusted(0, 0, bar_width - rect.width(), 0)
            painter.fillRect(bar_rect, color)
        painter.restore()
        super().paint(painter, option, index)


class ColumnMaxBarDelegate(QStyledItemDelegate):
    """Compare 画面の PP 列用: 列内最大値を MAX として青色の横棒グラフを描画する。"""

    def _parse_value(self, text) -> Optional[float]:
        try:
            if text in (None, ""):
                return None
            return float(str(text).replace(",", ""))
        except (ValueError, TypeError):
            return None

    def _col_max(self, index) -> Optional[float]:
        model = index.model()
        if model is None:
            return None
        col = index.column()
        last_row = model.rowCount() - 1
        max_val: Optional[float] = None
        for row in range(model.rowCount()):
            if row == last_row:  # Total行は除外
                continue
            v = self._parse_value(model.data(model.index(row, col)))
            if v is not None and (max_val is None or v > max_val):
                max_val = v
        return max_val

    def paint(self, painter, option, index):  # type: ignore[override]
        model = index.model()
        if model is not None and index.row() == model.rowCount() - 1:
            return super().paint(painter, option, index)
        value = self._parse_value(index.data())
        col_max = self._col_max(index)
        if value is None or col_max is None or col_max <= 0:
            return super().paint(painter, option, index)
        ratio = max(0.0, min(1.0, value / col_max))
        painter.save()
        rect = option.rect.adjusted(1, 1, -1, -1)
        bar_width = int(rect.width() * ratio)
        bar_rect = rect.adjusted(0, 0, bar_width - rect.width(), 0)
        painter.fillRect(bar_rect, QColor(0, 160, 255, 160))
        painter.restore()
        super().paint(painter, option, index)


class SnapshotCompareDialog(QDialog):
    """2つのスナップショットを選んで、主要指標の差分を一覧表示するダイアログ。"""

    def __init__(
        self,
        parent: Optional[QWidget] = None,  # type: ignore[name-defined]
        initial_steam_id: Optional[str] = None,
    ) -> None:
        super().__init__(parent)
        # ScoreSaber の PP の方式（Stats 画面で選択した PPv2.9 / PPv3）
        self._pp_mode = ss_realm.load_mode()
        _mode_label = ss_realm.LABELS[self._pp_mode]
        set_window_title(self, *(f"{title} - ScoreSaber {_mode_label}" for title in COMPARE_TITLE))
        # 最大化・最小化ボタンを有効にする
        self.setWindowFlags(
            self.windowFlags()
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowMinimizeButtonHint
        )
        self._default_window_size = (1540, 887)
        self.resize(*self._default_window_size)

        # steam_id ごとにスナップショットを管理する
        self._snapshots_by_player: dict[str, List[Snapshot]] = {}
        # Stats 画面側から渡された「最初に選択しておきたいプレイヤー」
        self._initial_steam_id: Optional[str] = initial_steam_id
        # Metric 列の幅の非表示から復帰用(ここで左端の Metric 列の幅を固定値で保持しておく)
        self._metric_preferred_width: int = 425
        # 全テーブル共通の行高（▲▼ボタンで変更）
        # 左右で既定の行高を分ける（左は右より 1 段階小さい）。▲▼は左右を合わせず、それぞれ ±1 する。
        self._row_height: int = self._DEFAULT_ROW_HEIGHT              # 左側（Metric / AccSaber 表）の基準行高
        self._right_row_height: int = self._DEFAULT_RIGHT_ROW_HEIGHT  # 右側（SS / BL ★統計・AccSaber 比較表）の基準行高
        self._ui_state_restored: bool = False
        # スプリッター位置の保存用（_rebalance_splitter と共用）
        self._saved_splitter_sizes: list[int] = [440, 1091]      # _splitter (Metric / right)
        self._saved_right_vsplitter_sizes: list[int] = [615, 190]  # _right_vsplitter (star / acc)
        self._saved_star_hsplitter_ss: int = 395                  # _star_hsplitter SS 側幅
        self._saved_metric_vsplitter_sizes: list[int] = [282, 538]  # _metric_vsplitter (SS/BL / AccSaber)

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(2, 2, 2, 2)
        root_layout.setSpacing(0)

        # サービス別アイコン
        resources_dir = RESOURCES_DIR
        self._icon_scoresaber = QIcon(str(resources_dir / "scoresaber_logo.svg"))
        self._icon_beatleader = QIcon(str(resources_dir / "beatleader_logo.webp"))
        self._icon_accsaber = QIcon(str(resources_dir / "asssaber_logo.webp"))

        # 上部: 左右プレイヤー選択 + それぞれのスナップショット日時選択
        top_grid = QGridLayout()
        top_grid.setAlignment(Qt.AlignmentFlag.AlignLeft)
        top_grid.setContentsMargins(0, 2, 0, 2)
        top_grid.setHorizontalSpacing(5)
        top_grid.setVerticalSpacing(3)

        # 1 行目: Player A / Player B
        top_grid.addWidget(make_label(*term("player", suffix=" A:")), 0, 0)
        self.combo_player_a = QComboBox(self)
        top_grid.addWidget(self.combo_player_a, 0, 1)
        top_grid.addWidget(QLabel("　　"), 0, 2)  # スペーサ
        top_grid.addWidget(make_label(*term("player", suffix=" B:")), 0, 3)
        self.combo_player_b = QComboBox(self)
        top_grid.addWidget(self.combo_player_b, 0, 4)

        # 2 行目: Snapshot A / Snapshot B
        top_grid.addWidget(make_label(*term("snapshot", suffix=" A:")), 1, 0)
        self.combo_a = QComboBox(self)
        top_grid.addWidget(self.combo_a, 1, 1)
        top_grid.addWidget(QLabel("　　"), 1, 2)  # スペーサ
        top_grid.addWidget(make_label(*term("snapshot", suffix=" B:")), 1, 3)
        self.combo_b = QComboBox(self)
        top_grid.addWidget(self.combo_b, 1, 4)

        # Snapshot B 用の「最新を選択」ボタン（B 側の直後に配置）
        self.button_latest_b = QPushButton(self)
        set_text(self.button_latest_b, *term("latest"))
        self.button_latest_b.setFixedWidth(80)
        set_tooltip(self.button_latest_b, "Select latest snapshot for B", "B 側で最新のスナップショットを選択します")
        top_grid.addWidget(self.button_latest_b, 1, 5)

        # Metric / SS / BL の表示切り替えトグルボタン（左から Metric, SS, BL の順）
        top_grid.addWidget(QLabel("　"), 0, 6)  # スペーサ
        self.btn_toggle_metric = QPushButton("Metric", self)
        self.btn_toggle_metric.setCheckable(True)
        self.btn_toggle_metric.setChecked(True)
        self.btn_toggle_metric.setFixedWidth(55)
        set_tooltip(self.btn_toggle_metric, "Show or hide the Metric column", "Metric 列の表示・非表示を切り替えます")
        self.btn_toggle_metric.setStyleSheet(toggle_button_stylesheet())

        self.btn_toggle_ss = QPushButton("ScoreSaber", self)
        self.btn_toggle_ss.setCheckable(True)
        self.btn_toggle_ss.setChecked(True)
        self.btn_toggle_ss.setFixedWidth(100)
        set_tooltip(self.btn_toggle_ss, "Show or hide the ScoreSaber columns", "ScoreSaber 列の表示・非表示を切り替えます")
        self.btn_toggle_ss.setIcon(self._icon_scoresaber)
        self.btn_toggle_ss.setIconSize(QSize(14, 14))
        self.btn_toggle_ss.setStyleSheet(toggle_button_stylesheet())

        self.btn_toggle_bl = QPushButton("BeatLeader", self)
        self.btn_toggle_bl.setCheckable(True)
        self.btn_toggle_bl.setChecked(True)
        self.btn_toggle_bl.setFixedWidth(100)
        set_tooltip(self.btn_toggle_bl, "Show or hide the BeatLeader columns", "BeatLeader 列の表示・非表示を切り替えます")
        self.btn_toggle_bl.setIcon(self._icon_beatleader)
        self.btn_toggle_bl.setIconSize(QSize(14, 14))
        self.btn_toggle_bl.setStyleSheet(toggle_button_stylesheet())

        self.btn_toggle_header = QPushButton(self)
        set_text(self.btn_toggle_header, "Header", "見出し")
        self.btn_toggle_header.setCheckable(True)
        self.btn_toggle_header.setChecked(False)  # デフォルト非表示
        self.btn_toggle_header.setMinimumWidth(65)
        set_tooltip(self.btn_toggle_header, "Show or hide the table titles", "各表の見出しの表示・非表示を切り替えます")
        self.btn_toggle_header.setStyleSheet(toggle_button_stylesheet())

        self.btn_bl_below = QPushButton("BL⇨", self)
        self.btn_bl_below.setCheckable(False)
        self.btn_bl_below.setFixedWidth(60)  # 下の段の「全選択」と同じ幅
        set_tooltip(
            self.btn_bl_below,
            "Place BeatLeader below ScoreSaber or return to side-by-side",
            "BeatLeader を ScoreSaber の下に配置します（再度押すと、左右の並びに戻します）",
        )
        self.btn_bl_below.setStyleSheet(action_button_green_stylesheet())

        # AccSaber (旧 Reloaded) は常に RL データを表示する
        self._acc_mode: str = "RL"
        self._acc_position: str = "Left"  # "Left" or "Bottom"
        self._bl_below: bool = True

        # AccSaber 表示位置切り替えボタン (Left ↔ Bottom トグル)
        self.btn_acc_pos = QPushButton("Acc⇩", self)
        self.btn_acc_pos.setCheckable(False)
        self.btn_acc_pos.setFixedWidth(60)
        set_tooltip(
            self.btn_acc_pos,
            "Move AccSaber between the left (⇦) and the bottom (⇩)",
            "AccSaber の表示位置を、左 (⇦) と下 (⇩) で切り替えます",
        )
        self.btn_acc_pos.setStyleSheet(action_button_stylesheet())
        # Metric〜BL⇨ と Acc⇩ を1つの横並びにまとめ、Acc⇩ を BL⇨ のすぐ右に置く
        # （グリッドの列に置くと、下の段のチェック欄の幅で間が空く）
        _toggle_container = QWidget(self)
        _toggle_layout = QHBoxLayout(_toggle_container)
        _toggle_layout.setContentsMargins(0, 0, 0, 0)
        _toggle_layout.setSpacing(5)
        for _btn in (self.btn_toggle_metric, self.btn_toggle_ss, self.btn_toggle_bl):
            _toggle_layout.addWidget(_btn)
        # BL⇨ の左端を下の段の「全選択」に揃える幅（表示後に _align_with_check_row で決める）
        self._bl_gap = QSpacerItem(0, 0, QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)
        _toggle_layout.addSpacerItem(self._bl_gap)
        _toggle_layout.addWidget(self.btn_bl_below)
        # Acc⇩ の左端を下の段の「全解除」に揃える幅（表示後に _align_with_check_row で決める）
        self._acc_gap = QSpacerItem(6, 0, QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)
        _toggle_layout.addSpacerItem(self._acc_gap)
        _toggle_layout.addWidget(self.btn_acc_pos)
        self._toggle_layout = _toggle_layout
        _toggle_layout.addStretch(1)
        top_grid.addWidget(_toggle_container, 0, 7, 1, 8)
        _chk_container = QWidget(self)
        _chk_layout = QHBoxLayout(_chk_container)
        _chk_layout.setContentsMargins(0, 0, 0, 0)
        _chk_layout.setSpacing(3)
        self.chk_col_clear = QCheckBox("Clear", _chk_container)
        self.chk_col_clear.setChecked(True)
        self.chk_col_fc = QCheckBox("FC", _chk_container)
        self.chk_col_fc.setChecked(True)
        self.chk_col_acc = QCheckBox("Acc", _chk_container)
        self.chk_col_acc.setChecked(True)
        self.chk_col_pp = QCheckBox("PP", _chk_container)
        self.chk_col_pp.setChecked(True)
        self.chk_col_starpp = QCheckBox("SPP", _chk_container)
        self.chk_col_starpp.setChecked(True)
        set_tooltip(self.chk_col_starpp, *SPP_TOOLTIP)
        for _chk in (self.chk_col_clear, self.chk_col_fc, self.chk_col_acc, self.chk_col_pp, self.chk_col_starpp):
            _chk_layout.addWidget(_chk)
        # 全選択 / 全解除ボタン
        self.btn_chk_all = QPushButton(_chk_container)
        set_text(self.btn_chk_all, "All", "全選択")
        self.btn_chk_all.setFixedWidth(60)
        set_tooltip(self.btn_chk_all, "Check all", "すべての項目にチェックを付けます")
        self.btn_chk_all.clicked.connect(self._on_chk_all)
        self.btn_chk_none = QPushButton(_chk_container)
        set_text(self.btn_chk_none, "None", "全解除")
        self.btn_chk_none.setFixedWidth(60)
        set_tooltip(self.btn_chk_none, "Uncheck all", "すべての項目のチェックを外します")
        self.btn_chk_none.clicked.connect(self._on_chk_none)
        # 表示設定（Stats 画面の「表示」ボタンと同じウィンドウ）。「見出し」の上の段に置く
        self.btn_display_settings = QPushButton(self)
        set_text(self.btn_display_settings, "🖥️ Display", "🖥️ 表示")
        set_tooltip(
            self.btn_display_settings,
            "Choose which items to show on the Stats and Compare windows",
            "Stats 画面と比較画面に表示する項目を選択します",
        )
        self.btn_display_settings.clicked.connect(self._on_open_display_settings)
        self._all_gap = QSpacerItem(0, 0, QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)
        _chk_layout.addSpacerItem(self._all_gap)
        _chk_layout.addWidget(self.btn_chk_all)
        # Acc⇩ のほうが右にあるときは、こちらを空けて「全解除」を揃える
        self._none_gap = QSpacerItem(0, 0, QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)
        _chk_layout.addSpacerItem(self._none_gap)
        _chk_layout.addWidget(self.btn_chk_none)
        self._chk_layout = _chk_layout
        _chk_layout.addStretch(1)
        top_grid.addWidget(_chk_container, 1, 7, 1, 8)
        top_grid.addWidget(self.btn_display_settings, 0, 16)

        # ストレッチ列でHeaderボタンを右端に寄せる
        top_grid.setColumnStretch(15, 1)
        top_grid.addWidget(self.btn_toggle_header, 1, 16)

        # 行高 ▲▼ ボタン
        self.btn_row_height_up = QPushButton("▲", self)
        self.btn_row_height_up.setFixedWidth(28)
        set_tooltip(self.btn_row_height_up, "Increase row height", "行の高さを大きくします")
        self.btn_row_height_dn = QPushButton("▼", self)
        self.btn_row_height_dn.setFixedWidth(28)
        set_tooltip(self.btn_row_height_dn, "Decrease row height", "行の高さを小さくします")
        # Stats 画面と同じく、▲／▼を縦に並べ、デフォルトレイアウトは2段分の高さにする
        top_grid.addWidget(self.btn_row_height_up, 0, 17)
        top_grid.addWidget(self.btn_row_height_dn, 1, 17)

        self.btn_default_layout = QPushButton(self)
        set_text(self.btn_default_layout, "Default\nLayout", "デフォルト\nレイアウト")
        self.btn_default_layout.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        set_tooltip(self.btn_default_layout, "Reset the layout to its defaults", "レイアウトをデフォルトに戻します")
        top_grid.addWidget(self.btn_default_layout, 0, 18, 2, 1)

        self._plain_header_buttons = [
            self.button_latest_b,
            self.btn_chk_all,
            self.btn_chk_none,
            self.btn_display_settings,
            self.btn_row_height_up,
            self.btn_row_height_dn,
            self.btn_default_layout,
        ]
        self._top_control_buttons = [
            self.button_latest_b,
            self.btn_toggle_metric,
            self.btn_toggle_ss,
            self.btn_toggle_bl,
            self.btn_toggle_header,
            self.btn_bl_below,
            self.btn_acc_pos,
            self.btn_chk_all,
            self.btn_chk_none,
            self.btn_display_settings,
            self.btn_row_height_up,
            self.btn_row_height_dn,
            self.btn_default_layout,
        ]
        self._apply_header_button_density()
        self._apply_plain_header_button_style()

        # top_grid を QWidget でラップして縦スプリッターの上パネルにする
        _top_ctrl_widget = QWidget(self)
        _top_ctrl_inner = QVBoxLayout(_top_ctrl_widget)
        _top_ctrl_inner.setContentsMargins(0, 0, 0, 0)
        _top_ctrl_inner.setSpacing(0)
        _top_ctrl_inner.addLayout(top_grid)
        _top_ctrl_widget.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

        # 縦スプリッター: 上=コントロールエリア（折り畳み可）、下=テーブルエリア
        self._v_splitter = QSplitter(Qt.Orientation.Vertical, self)
        self._v_splitter.addWidget(_top_ctrl_widget)
        # テーブルエリアは後で addWidget する

        root_layout.addWidget(self._v_splitter, 1)

        # 下部: 左右3つの比較テーブル（上段系 / ScoreSaber★別 / BeatLeader★別）
        self._splitter = QSplitter(Qt.Orientation.Horizontal, self)

        # 左: ScoreSaber/BeatLeader + AccSaber 指標（縦スプリッターで上下に分割）
        self._metric_cmp_container = QWidget()
        _metric_cmp_vbox = QVBoxLayout(self._metric_cmp_container)
        _metric_cmp_vbox.setContentsMargins(0, 0, 0, 0)
        _metric_cmp_vbox.setSpacing(0)
        self._splitter.addWidget(self._metric_cmp_container)

        # 縦スプリッター (上: SS/BL テーブル, 下: AccSaber テーブル)
        self._metric_vsplitter = QSplitter(Qt.Orientation.Vertical, self._metric_cmp_container)

        # 上段: SS/BL テーブル
        _ss_bl_widget = QWidget(self._metric_cmp_container)
        _ss_bl_vbox = QVBoxLayout(_ss_bl_widget)
        _ss_bl_vbox.setContentsMargins(0, 0, 0, 0)
        _ss_bl_vbox.setSpacing(2)
        _metric_hdr_row = QHBoxLayout()
        _metric_hdr_row.setContentsMargins(0, 0, 0, 0)
        _metric_hdr_row.setSpacing(4)
        self._metric_title_label = QLabel("", _ss_bl_widget)
        self._metric_title_label.setStyleSheet("font-size: 11px; padding: 1px 2px;")
        self._metric_title_label.setVisible(False)  # デフォルト非表示
        _metric_hdr_row.addWidget(self._metric_title_label, 1)
        _ss_bl_vbox.addLayout(_metric_hdr_row)

        self.table = QTableWidget(0, 5, _ss_bl_widget)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setStyleSheet(table_stylesheet())
        self.table.verticalHeader().setDefaultSectionSize(14)  # 行の高さを少し詰める
        self.table.verticalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.table.verticalHeader().setMinimumSectionSize(0)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        # Metric列で内容が分かるため行番号は非表示にする
        self.table.verticalHeader().setVisible(False)

        self.table.setHorizontalHeaderLabels([
            "Genre",
            "Metric",
            "A",
            "B",
            "Diff(A⇒B)",
        ])

        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(0, 96)
        header.resizeSection(1, 150)
        header.resizeSection(2, 85)
        header.resizeSection(3, 85)
        header.resizeSection(4, 95)
        _ss_bl_vbox.addWidget(self.table)
        self._metric_vsplitter.addWidget(_ss_bl_widget)

        # 下段: AccSaber テーブル（ヘッダラベル＋テーブル）
        self._acc_metric_container = QWidget(self._metric_cmp_container)
        _acc_metric_vbox = QVBoxLayout(self._acc_metric_container)
        _acc_metric_vbox.setContentsMargins(0, 0, 0, 0)
        _acc_metric_vbox.setSpacing(2)
        self._acc_metric_title_label = QLabel("", self._acc_metric_container)
        self._acc_metric_title_label.setStyleSheet("font-size: 11px; padding: 1px 2px;")
        self._acc_metric_title_label.setOpenExternalLinks(True)
        self._acc_metric_title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        _acc_metric_vbox.addWidget(self._acc_metric_title_label)

        self.table_acc = QTableWidget(0, 5, self._acc_metric_container)
        self.table_acc.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table_acc.setStyleSheet(table_stylesheet())
        self.table_acc.verticalHeader().setDefaultSectionSize(14)
        self.table_acc.verticalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.table_acc.verticalHeader().setMinimumSectionSize(0)
        self.table_acc.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.table_acc.verticalHeader().setVisible(False)
        self.table_acc.setHorizontalHeaderLabels(["Genre", "Metric", "A", "B", "Diff(A⇒B)"])
        header_acc = self.table_acc.horizontalHeader()
        header_acc.setStretchLastSection(False)
        header_acc.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header_acc.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header_acc.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header_acc.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        header_acc.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        header_acc.resizeSection(0, 96)
        header_acc.resizeSection(1, 150)
        header_acc.resizeSection(2, 85)
        header_acc.resizeSection(3, 85)
        header_acc.resizeSection(4, 95)
        _acc_metric_vbox.addWidget(self.table_acc)
        self._metric_vsplitter.addWidget(self._acc_metric_container)

        _metric_cmp_vbox.addWidget(self._metric_vsplitter)

        # 右側: 縦スプリッター（上=★別テーブル、下=AccSaberグリッド）
        self._right_vsplitter = QSplitter(Qt.Orientation.Vertical)
        self._splitter.addWidget(self._right_vsplitter)

        # 右上: SS/BL ★別テーブル（横並び）
        self._star_hsplitter = QSplitter(Qt.Orientation.Horizontal)
        self._right_vsplitter.addWidget(self._star_hsplitter)

        # 中央: ScoreSaber ★別（クリア数 + AvgAcc 比較）
        self._ss_cmp_container = QWidget()
        _ss_cmp_vbox = QVBoxLayout(self._ss_cmp_container)
        _ss_cmp_vbox.setContentsMargins(0, 0, 0, 0)
        _ss_cmp_vbox.setSpacing(2)
        self._ss_star_title_label = QLabel("", self._ss_cmp_container)
        self._ss_star_title_label.setStyleSheet("font-size: 11px; padding: 1px 2px;")
        self._ss_star_title_label.setOpenExternalLinks(True)
        _ss_cmp_vbox.addWidget(self._ss_star_title_label)
        self._star_hsplitter.addWidget(self._ss_cmp_container)

        self.ss_star_table = QTableWidget(0, 17, self._ss_cmp_container)
        self.ss_star_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.ss_star_table.setStyleSheet(table_stylesheet())
        self.ss_star_table.verticalHeader().setDefaultSectionSize(18)
        self.ss_star_table.verticalHeader().setMinimumSectionSize(0)
        self.ss_star_table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.ss_star_table.setHorizontalHeaderLabels([
            "★",
            "A Clear",
            "B Clear",
            "ΔClear",
            "A FC",
            "B FC",
            "ΔFC",
            "A AvgAcc",
            "B AvgAcc",
            "ΔAcc",
            "★",
            "A PP",
            "B PP",
            "ΔPP",
            "A SPP",
            "B SPP",
            "ΔSPP",
        ])
        ss_star_header = self.ss_star_table.horizontalHeader()
        ss_star_header.setStretchLastSection(False)
        for _c in range(17):
            ss_star_header.setSectionResizeMode(_c, QHeaderView.ResizeMode.Interactive)
        # Δ列は SS/BL の内容幅の大きい方に合わせる（_sync_star_table_columns）。上下に並べたとき縦線がそろうようにする
        ss_star_header.setSectionResizeMode(3,  QHeaderView.ResizeMode.Fixed)
        ss_star_header.setSectionResizeMode(6,  QHeaderView.ResizeMode.Fixed)
        ss_star_header.setSectionResizeMode(9,  QHeaderView.ResizeMode.Fixed)
        ss_star_header.setSectionResizeMode(13, QHeaderView.ResizeMode.Fixed)
        ss_star_header.setSectionResizeMode(16, QHeaderView.ResizeMode.Fixed)
        ss_star_header.resizeSection(0, 35)
        ss_star_header.resizeSection(1, 90)
        ss_star_header.resizeSection(2, 90)
        ss_star_header.resizeSection(4, 90)
        ss_star_header.resizeSection(5, 90)
        ss_star_header.resizeSection(7, 90)
        ss_star_header.resizeSection(8, 90)
        ss_star_header.resizeSection(10, 35)
        ss_star_header.resizeSection(11, 45)
        ss_star_header.resizeSection(12, 45)
        ss_star_header.resizeSection(14, 50)
        ss_star_header.resizeSection(15, 50)
        # 下段★テーブルは行番号(No)が紛らわしいので非表示にする
        _ss_cmp_vbox.addWidget(self.ss_star_table)
        self.ss_star_table.verticalHeader().setVisible(False)

        # 右: BeatLeader ★別（クリア数 + AvgAcc 比較）
        self._bl_cmp_container = QWidget()
        _bl_cmp_vbox = QVBoxLayout(self._bl_cmp_container)
        _bl_cmp_vbox.setContentsMargins(0, 0, 0, 0)
        _bl_cmp_vbox.setSpacing(2)
        self._bl_star_title_label = QLabel("", self._bl_cmp_container)
        self._bl_star_title_label.setStyleSheet("font-size: 11px; padding: 1px 2px;")
        self._bl_star_title_label.setOpenExternalLinks(True)
        _bl_cmp_vbox.addWidget(self._bl_star_title_label)
        self._star_hsplitter.addWidget(self._bl_cmp_container)

        self._bl_acc_show_lr = False
        self.bl_star_table = QTableWidget(0, 17, self._bl_cmp_container)
        self.bl_star_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.bl_star_table.setStyleSheet(table_stylesheet())
        self.bl_star_table.verticalHeader().setDefaultSectionSize(18)
        self.bl_star_table.verticalHeader().setMinimumSectionSize(0)
        self.bl_star_table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.bl_star_table.setHorizontalHeaderLabels([
            "★",
            "A Clear",
            "B Clear",
            "ΔClear",
            "A FC",
            "B FC",
            "ΔFC",
            "A AvgAcc",
            "B AvgAcc",
            "ΔAcc🔄",
            "★",
            "A PP",
            "B PP",
            "ΔPP",
            "A SPP",
            "B SPP",
            "ΔSPP",
        ])
        bl_star_header = self.bl_star_table.horizontalHeader()
        bl_star_header.setSectionsClickable(True)
        bl_star_header.sectionClicked.connect(self._toggle_bl_acc_details)
        bl_star_header.setStretchLastSection(False)
        for _c in range(17):
            bl_star_header.setSectionResizeMode(_c, QHeaderView.ResizeMode.Interactive)
        # Δ列は SS/BL の内容幅の大きい方に合わせる（_sync_star_table_columns）。上下に並べたとき縦線がそろうようにする
        bl_star_header.setSectionResizeMode(3,  QHeaderView.ResizeMode.Fixed)
        bl_star_header.setSectionResizeMode(6,  QHeaderView.ResizeMode.Fixed)
        bl_star_header.setSectionResizeMode(9,  QHeaderView.ResizeMode.Fixed)
        bl_star_header.setSectionResizeMode(13, QHeaderView.ResizeMode.Fixed)
        bl_star_header.setSectionResizeMode(16, QHeaderView.ResizeMode.Fixed)
        bl_star_header.resizeSection(0, 35)
        bl_star_header.resizeSection(1, 90)
        bl_star_header.resizeSection(2, 90)
        bl_star_header.resizeSection(4, 90)
        bl_star_header.resizeSection(5, 90)
        bl_star_header.resizeSection(7, 90)
        bl_star_header.resizeSection(8, 90)
        bl_star_header.resizeSection(10, 35)
        bl_star_header.resizeSection(11, 45)
        bl_star_header.resizeSection(12, 45)
        bl_star_header.resizeSection(14, 50)
        bl_star_header.resizeSection(15, 50)
        _bl_cmp_vbox.addWidget(self.bl_star_table)
        self.bl_star_table.verticalHeader().setVisible(False)
        # 見出しの文字は表の更新時に書き換えるが、項目は同じものを使い続けるためツールチップは残る
        for table in (self.ss_star_table, self.bl_star_table):
            set_spp_header_tooltips(table, (14, 15, 16))  # A SPP / B SPP / ΔSPP
        self._syncing_star_cols = False
        ss_star_header.sectionResized.connect(
            lambda c, _o, w: self._on_star_section_resized(self.bl_star_table, c, w))
        bl_star_header.sectionResized.connect(
            lambda c, _o, w: self._on_star_section_resized(self.ss_star_table, c, w))

        # 右下: AccSaber 比較グリッド（A/B を列で並べる 1 テーブル形式）
        self._acc_cmp_container = QWidget()
        _acc_cmp_vbox = QVBoxLayout(self._acc_cmp_container)
        _acc_cmp_vbox.setContentsMargins(2, 2, 2, 2)
        _acc_cmp_vbox.setSpacing(2)
        self._right_vsplitter.addWidget(self._acc_cmp_container)

        # タイトルラベル（プレイヤー名と日時）
        self._acc_cmp_title_label = QLabel("", self._acc_cmp_container)
        self._acc_cmp_title_label.setStyleSheet("font-size: 11px; padding: 1px 2px;")
        self._acc_cmp_title_label.setOpenExternalLinks(True)
        _acc_cmp_vbox.addWidget(self._acc_cmp_title_label)

        # 1 テーブル: 4行 × 16列
        # 列: (icon) | A AP | B AP | ΔAP | A Rank | B Rank | ΔRank | A Play Count | B Play Count | ΔPlay Count | A Avg Acc | B Avg Acc | ΔAvg Acc | A Skill | B Skill | ΔSkill
        self.acc_cmp_table = QTableWidget(4, 16, self._acc_cmp_container)
        self.acc_cmp_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.acc_cmp_table.setStyleSheet(table_stylesheet())
        self.acc_cmp_table.verticalHeader().setDefaultSectionSize(18)
        self.acc_cmp_table.verticalHeader().setVisible(False)
        self.acc_cmp_table.setHorizontalHeaderLabels([
            "", "A AP", "B AP", "\u0394AP",
            "A Rank", "B Rank", "\u0394Rank",
            "A Plays", "B Plays", "\u0394Plays",
            "A Avg Acc", "B Avg Acc", "\u0394Avg Acc",
            "A Skill", "B Skill", "\u0394Skill",
        ])
        _acc_h = self.acc_cmp_table.horizontalHeader()
        _acc_h.setStretchLastSection(False)
        _acc_h.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        # Δ列は ResizeToContents、A/B値列は Interactive で余裕幅を確保
        for _c in (3, 6, 9, 12, 15):
            _acc_h.setSectionResizeMode(_c, QHeaderView.ResizeMode.ResizeToContents)
        for _c in (1, 2, 4, 5, 7, 8, 10, 11, 13, 14):
            _acc_h.setSectionResizeMode(_c, QHeaderView.ResizeMode.Interactive)
        _acc_h.resizeSection(0, 68)
        # A/B 値列の初期幅（コンテンツ幅より少し広め）
        for _c in (1, 2):   # A AP / B AP
            _acc_h.resizeSection(_c, 70)
        for _c in (4, 5):   # A Rank / B Rank
            _acc_h.resizeSection(_c, 80)
        for _c in (7, 8):   # A Plays / B Plays
            _acc_h.resizeSection(_c, 85)
        for _c in (10, 11):  # A Avg Acc / B Avg Acc
            _acc_h.resizeSection(_c, 85)
        for _c in (13, 14):  # A Skill / B Skill
            _acc_h.resizeSection(_c, 70)
        _acc_cmp_vbox.addWidget(self.acc_cmp_table)

        # パーセンテージ列に横棒グラフを表示するデリゲートを適用
        # NOTE:
        # delegate の所有関係を明確にするため parent は dialog(self) に統一し、
        # 参照を self 側で保持する。
        self._table_delegates: list[QStyledItemDelegate] = []

        def _bind_delegate(table: QTableWidget, column: int, delegate: QStyledItemDelegate) -> None:
            self._table_delegates.append(delegate)
            table.setItemDelegateForColumn(column, delegate)

        # 新列順: ★|Clear群|FC群|AvgAcc群|★|PP群|SPP群
        # Clear 列 (A Clear / B Clear) のカッコ内の % と、AvgAcc 列にバーを表示する。
        # ScoreSaber 側
        _bind_delegate(self.ss_star_table, 1, PercentageBarDelegate(self, max_value=100.0, gradient_min=0.0))   # A Clear
        _bind_delegate(self.ss_star_table, 2, PercentageBarDelegate(self, max_value=100.0, gradient_min=0.0))   # B Clear
        _bind_delegate(self.ss_star_table, 4, PercentageBarDelegate(self, max_value=100.0, gradient_min=0.0))   # A FC
        _bind_delegate(self.ss_star_table, 5, PercentageBarDelegate(self, max_value=100.0, gradient_min=0.0))   # B FC
        _bind_delegate(self.ss_star_table, 7, PercentageBarDelegate(self, max_value=100.0, gradient_min=75.0))  # A AvgAcc
        _bind_delegate(self.ss_star_table, 8, PercentageBarDelegate(self, max_value=100.0, gradient_min=75.0))  # B AvgAcc
        _bind_delegate(self.ss_star_table, 11, ColumnMaxBarDelegate(self))                                       # A PP
        _bind_delegate(self.ss_star_table, 12, ColumnMaxBarDelegate(self))                                       # B PP

        # BeatLeader 側
        _bind_delegate(self.bl_star_table, 1, PercentageBarDelegate(self, max_value=100.0, gradient_min=0.0))   # A Clear
        _bind_delegate(self.bl_star_table, 2, PercentageBarDelegate(self, max_value=100.0, gradient_min=0.0))   # B Clear
        _bind_delegate(self.bl_star_table, 4, PercentageBarDelegate(self, max_value=100.0, gradient_min=0.0))   # A FC
        _bind_delegate(self.bl_star_table, 5, PercentageBarDelegate(self, max_value=100.0, gradient_min=0.0))   # B FC
        _bind_delegate(self.bl_star_table, 7, PercentageBarDelegate(self, max_value=100.0, gradient_min=75.0))  # A AvgAcc
        _bind_delegate(self.bl_star_table, 8, PercentageBarDelegate(self, max_value=100.0, gradient_min=75.0))  # B AvgAcc
        _bind_delegate(self.bl_star_table, 11, ColumnMaxBarDelegate(self))                                       # A PP
        _bind_delegate(self.bl_star_table, 12, ColumnMaxBarDelegate(self))                                       # B PP

        # AccSaber 比較グリッド: A/B Play Count (col 7,8) と A/B Avg Acc (col 10,11) にデリゲートを設定
        _bind_delegate(self.acc_cmp_table, 7, AccPlayCountBarDelegate(self))   # A Play Count
        _bind_delegate(self.acc_cmp_table, 8, AccPlayCountBarDelegate(self))   # B Play Count
        _bind_delegate(self.acc_cmp_table, 10, PercentageBarDelegate(self, max_value=100.0, gradient_min=70.0))  # A Avg Acc
        _bind_delegate(self.acc_cmp_table, 11, PercentageBarDelegate(self, max_value=100.0, gradient_min=70.0))  # B Avg Acc
        _bind_delegate(self.acc_cmp_table, 13, AccPlayCountBarDelegate(self))  # A Skill Level（MAX 100、カテゴリ色）
        _bind_delegate(self.acc_cmp_table, 14, AccPlayCountBarDelegate(self))  # B Skill Level

        # Metric テーブル: A/B 列 (col 2/3) に AccSaber Play Count / Avg Acc のバーを描画
        _bind_delegate(self.table, 2, AccPlayCountBarDelegate(self))
        _bind_delegate(self.table, 3, AccPlayCountBarDelegate(self))

        # AccSaber テーブル (table_acc): 同様にバーを描画
        _bind_delegate(self.table_acc, 2, AccPlayCountBarDelegate(self))
        _bind_delegate(self.table_acc, 3, AccPlayCountBarDelegate(self))

        self._v_splitter.addWidget(self._splitter)
        self._v_splitter.setCollapsible(0, True)
        self._v_splitter.setCollapsible(1, False)
        # デフォルトの分割比率
        self._star_hsplitter.setOrientation(Qt.Orientation.Vertical)
        self._splitter.setSizes([440, 1045])
        self._v_splitter.setSizes([53, 660])
        self._right_vsplitter.setSizes([615, 190])
        self._star_hsplitter.setSizes([392, 485])
        self._metric_vsplitter.setSizes([367, 436])

        # 表示設定（Stats 画面と共通）をトグル・チェックに写す。初回は以前この画面が保存していた状態を引き継ぐ
        self._display_vis = display_settings.load_visibility(legacy_compare_path=self._settings_path())
        self._sync_controls_from_display_settings()
        self._metric_row_keys: list = []
        self._metric_groups: list = []
        # AccSaber の左の表のグループ（開始行, 行数, ラベル）。表を作り直すたびに記録する
        self._acc_row_groups: list = []

        self._load_snapshots()
        # Stats 画面から steam_id が渡されている場合はそちらを優先し、
        # そのプレイヤーについて「最後に選択していたスナップショット日付」を復元する。
        # steam_id が渡されていない場合のみ、従来通りダイアログ全体の前回状態を復元する。
        if self._initial_steam_id is None:
            self._restore_last_selection()
        else:
            self._restore_last_selection_for_player(self._initial_steam_id)

        # 設定ファイルが存在しない場合のデフォルト可視状態を保証する
        # （_restore_ui_state が呼ばれた場合は QTimer で上書きされる）
        _acc_vis = self._display_vis["svc.accsaber"]
        self._acc_cmp_container.setVisible(_acc_vis and self._acc_position == "Bottom")
        self._acc_metric_container.setVisible(_acc_vis and self._acc_position == "Left")
        self.btn_acc_pos.setText("Acc⇦" if self._acc_position == "Bottom" else "Acc⇩")
        if not self._ui_state_restored:
            # 設定ファイルが無いときも、表示設定の Metric/SS/BL と列を当てる
            self._metric_cmp_container.setVisible(self.btn_toggle_metric.isChecked())
            self._ss_cmp_container.setVisible(self.btn_toggle_ss.isChecked())
            self._bl_cmp_container.setVisible(self.btn_toggle_bl.isChecked())
            self._apply_star_col_visibility_inner()
        self._apply_acc_column_visibility()

        self.combo_player_a.currentIndexChanged.connect(self._on_player_a_changed)
        self.combo_player_b.currentIndexChanged.connect(self._on_player_b_changed)
        self.combo_a.currentIndexChanged.connect(self._on_snapshot_a_changed)
        self.combo_b.currentIndexChanged.connect(self._on_snapshot_b_changed)
        self.button_latest_b.clicked.connect(self._on_select_latest_b)
        self.btn_toggle_ss.toggled.connect(self._on_toggle_ss)
        self.btn_toggle_bl.toggled.connect(self._on_toggle_bl)
        self.btn_bl_below.clicked.connect(self._on_toggle_bl_below)
        self.btn_toggle_metric.toggled.connect(self._on_toggle_metric)
        self.btn_toggle_header.toggled.connect(self._on_toggle_header)
        self.btn_acc_pos.clicked.connect(self._on_acc_position_toggle)
        self.chk_col_clear.toggled.connect(self._apply_star_col_visibility)
        self.chk_col_fc.toggled.connect(self._apply_star_col_visibility)
        self.chk_col_acc.toggled.connect(self._apply_star_col_visibility)
        self.chk_col_pp.toggled.connect(self._apply_star_col_visibility)
        self.chk_col_starpp.toggled.connect(self._apply_star_col_visibility)
        self.btn_row_height_up.clicked.connect(self._on_row_height_up)
        self.btn_row_height_dn.clicked.connect(self._on_row_height_dn)
        self.btn_default_layout.clicked.connect(self._on_default_layout)
        self._splitter.splitterMoved.connect(lambda *_: self._save_last_selection())
        self._right_vsplitter.splitterMoved.connect(lambda *_: self._save_last_selection())
        self._star_hsplitter.splitterMoved.connect(lambda *_: self._save_last_selection())
        self._metric_vsplitter.splitterMoved.connect(lambda *_: self._save_last_selection())

        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.timeout.connect(self._fit_comparison_tables)
        for widget in (self._metric_vsplitter, self.table.viewport(), self.table_acc.viewport(),
                       self.table.parentWidget(), self._acc_metric_container):
            widget.installEventFilter(self)
        self._apply_row_height()
        self._update_view2()
        if not self._ui_state_restored:
            QTimer.singleShot(0, self._apply_default_layout_initial_geometry)
        # 表示設定のウィンドウ・Stats 画面で変えたら、開いているこの画面にもすぐ反映する
        display_settings.add_listener(self._on_display_settings_changed)
        ss_realm.add_listener(self._on_pp_mode_changed)
        add_language_listener(self._on_pp_mode_changed)

    # -------------------- internal helpers --------------------

    def _toggle_bl_acc_details(self, column: int) -> None:
        if column != 9:
            return
        self._bl_acc_show_lr = not self._bl_acc_show_lr
        header = self.bl_star_table.horizontalHeaderItem(9)
        header.setText("ΔAcc(L / R)🔄" if self._bl_acc_show_lr else "ΔAcc🔄")
        if self._bl_acc_show_lr:
            set_tooltip(header, "Click to return to the standard view", "クリックすると、通常の表示に戻します")
        else:
            set_tooltip(header, "Click to show the left/right accuracy difference (L/R)",
                        "クリックすると、左右の精度の差分 (L/R) を表示します")
        for row in range(self.bl_star_table.rowCount()):
            item = self.bl_star_table.item(row, 9)
            pair = item.data(Qt.ItemDataRole.UserRole) if item else None
            if pair is not None:
                item.setText(pair[1 if self._bl_acc_show_lr else 0])
        self._sync_star_table_columns()

    _STAR_DELTA_COLS = (3, 6, 9, 13, 16)

    def _sync_star_table_columns(self) -> None:
        """★表の Δ列を内容幅（見出し含む）に合わせる。SS と BL を上下に並べているときは
        両表の大きい方にそろえる。BL の ΔAcc は見出しに 🔄 が付くため、SS の ΔAcc も同じ幅にして
        列の縦線をそろえる。左右に並べているときや片方を隠しているときは表ごとの幅にする。"""
        tables = (self.ss_star_table, self.bl_star_table)
        stacked = self._star_tables_stacked()
        self._syncing_star_cols = True
        try:
            for col in self._STAR_DELTA_COLS:
                widths = [max(t.sizeHintForColumn(col), t.horizontalHeader().sectionSizeHint(col))
                          for t in tables]
                if stacked:
                    widths = [max(widths)] * len(tables)
                for t, width in zip(tables, widths):
                    if width > 0:
                        t.horizontalHeader().resizeSection(col, width)
        finally:
            self._syncing_star_cols = False

    def _star_tables_stacked(self) -> bool:
        """SS と BL の★表を両方表示し、上下に並べているか。"""
        return (self._bl_below and self.btn_toggle_ss.isChecked()
                and self.btn_toggle_bl.isChecked())

    def _on_star_section_resized(self, other: QTableWidget, col: int, width: int) -> None:
        """上下に並べているとき、片方の★表で列幅をドラッグで変えたら、もう片方も同じ幅にする。"""
        if (self._syncing_star_cols or col in self._STAR_DELTA_COLS or width <= 0
                or not self._star_tables_stacked()):
            return
        if other.horizontalHeader().sectionSize(col) != width:
            self._syncing_star_cols = True
            try:
                other.horizontalHeader().resizeSection(col, width)
            finally:
                self._syncing_star_cols = False

    def _load_snapshots(self) -> None:
        """snapshots ディレクトリから JSON を読み込んでコンボに並べる。"""
        self.combo_player_a.clear()
        self.combo_player_b.clear()
        self.combo_a.clear()
        self.combo_b.clear()
        self._snapshots_by_player.clear()
        self._snapshot_files: dict[int, str] = {}
        
        # print文は日本語で
        print("スナップショットを読み込んでいます:", SNAPSHOT_DIR)
        # 日付の新しい順（降順）で読み込みつつ、プレイヤーごとにグループ化
        paths: List[Path] = sorted(SNAPSHOT_DIR.glob("*.json"), reverse=True)
        for path in paths:
            try:
                snap = Snapshot.load(path)
            except Exception:
                continue

            sid = snap.steam_id
            if not sid:
                continue
            self._snapshot_files[id(snap)] = path.name
            self._snapshots_by_player.setdefault(sid, []).append(snap)

        # 各プレイヤーごとに、時刻の新しい順にソート
        for sid, snaps in self._snapshots_by_player.items():
            snaps.sort(key=lambda s: s.taken_at, reverse=True)

        # プレイヤー選択コンボを構築（最新スナップショットの名前を使う）
        for sid, snaps in sorted(self._snapshots_by_player.items()):
            latest = snaps[0]
            print("最新のスナップショット (プレイヤー):", sid, latest.taken_at)
            name = latest.scoresaber_name or latest.beatleader_name or ""
            print("プレイヤーをコンボに追加:", sid, name)
            if name:
                label = f"{name} ({sid})"
            else:
                label = sid
            self.combo_player_a.addItem(label, userData=sid)
            self.combo_player_b.addItem(label, userData=sid)

        # 既定では Stats 画面から渡されたプレイヤーIDを優先して選択し、無ければ先頭
        if self.combo_player_a.count() > 0:
            default_index = 0
            if self._initial_steam_id:
                for i in range(self.combo_player_a.count()):
                    data = self.combo_player_a.itemData(i)
                    if isinstance(data, str) and data == self._initial_steam_id:
                        default_index = i
                        break

            self.combo_player_a.setCurrentIndex(default_index)
            self.combo_player_b.setCurrentIndex(default_index)
            self._reload_player_snapshots_for(self.combo_player_a, self.combo_a)
            self._reload_player_snapshots_for(self.combo_player_b, self.combo_b)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        QTimer.singleShot(0, self._align_with_check_row)

    def _align_with_check_row(self) -> None:
        """BL⇨・Acc⇩ の左端を、下の段の「全選択」「全解除」に揃える。

        チェック欄の幅は言語・フォント・テーマで変わるため、表示後に実測して間の幅を決める。
        スペーサーの幅を引いた位置を基準にするので、何度呼んでも同じ結果になる。
        """
        if not self.isVisible():
            return

        def x(widget):
            return widget.mapTo(self, QPoint(0, 0)).x()

        def width(gap):
            return gap.sizeHint().width()

        bl = x(self.btn_bl_below) - width(self._bl_gap)
        acc = x(self.btn_acc_pos) - width(self._bl_gap) - width(self._acc_gap)
        all_ = x(self.btn_chk_all) - width(self._all_gap)
        none = x(self.btn_chk_none) - width(self._all_gap) - width(self._none_gap)
        bl_gap, all_gap = max(0, all_ - bl), max(0, bl - all_)
        acc, none = acc + bl_gap, none + all_gap
        policy = (QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)
        for gap, value in ((self._bl_gap, bl_gap), (self._all_gap, all_gap),
                           (self._acc_gap, max(0, none - acc)), (self._none_gap, max(0, acc - none))):
            gap.changeSize(value, 0, *policy)
        self._toggle_layout.invalidate()
        self._chk_layout.invalidate()

    def _apply_plain_header_button_style(self) -> None:
        """比較画面ヘッダーのプレーンボタン余白をテーマ間で揃える。"""
        button_qss = ""
        if not is_dark() and not is_crystal():
            button_qss = (
                "QPushButton {"
                "margin: 0px; padding: 0px 10px;"
                "background-color: #f6f6f6; color: #111111;"
                "border: 1px solid #d9d9d9; border-radius: 6px;"
                "}"
                "QPushButton:hover { background-color: #ececec; border-color: #c8c8c8; }"
                "QPushButton:pressed { background-color: #e2e2e2; }"
            )
        for button in getattr(self, "_plain_header_buttons", []):
            button.setStyleSheet(button_qss)

    def _apply_header_button_density(self) -> None:
        min_height = _light_app_button_min_height()
        for button in getattr(self, "_top_control_buttons", []):
            button.setMinimumHeight(min_height)

    # 設定保存/復元まわり

    def _settings_path(self) -> Path:
        """比較ダイアログ用の設定ファイルパスを返す。"""

        cache_dir = BASE_DIR / "cache"
        return cache_dir / "snapshot_compare.json"

    def _restore_last_selection_for_player(self, steam_id: str) -> None:
        """指定プレイヤーについて、最後に選択していたスナップショット日付を復元する。"""

        path = self._settings_path()
        if not path.exists():
            return

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return

        per_player = data.get("per_player")
        if not isinstance(per_player, dict):
            return

        entry = per_player.get(steam_id)
        if not isinstance(entry, dict):
            return

        self._restore_choice(self.combo_a, entry, "a")
        self._restore_choice(self.combo_b, entry, "b")
        self._restore_ui_state(data)

    def _restore_choice(self, combo: QComboBox, data: dict, side: str) -> None:
        key = f"snapshot_{side}"
        stamp = data.get(key + "_taken_at")
        mode = data.get(key + "_mode")
        filename = data.get(key + "_file")
        player = self.combo_player_a if side == "a" else self.combo_player_b
        snaps = self._snapshots_by_player.get(player.currentData(), [])
        fallback = None
        for i in range(combo.count()):
            if combo.itemData(i) != stamp:
                continue
            row = combo.itemData(i, snapshot_choices.ROW_ROLE)
            if filename and self._snapshot_files.get(id(snaps[row.index])) != filename:
                continue
            # 旧設定は日時のみ。保存方式が対象外なら同じ記録の表示可能な方式を優先する。
            if fallback is None:
                fallback = i
            if row.mode == mode:
                combo.setCurrentIndex(i)
                return
        if fallback is not None:
            combo.setCurrentIndex(fallback)

    def _restore_last_selection(self) -> None:
        """前回のプレイヤー/スナップショット選択状態を可能な範囲で復元する。"""

        path = self._settings_path()
        if not path.exists():
            return

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return

        # 旧フォーマット（player_a / snapshot_a_taken_at ...）を優先して扱う。
        # 新フォーマット(per_player)のみ存在する場合は、ここでは特に何もしない
        # （Stats 画面からの起動時に _restore_last_selection_for_player を使うため）。
        player_a_id = data.get("player_a") or None
        player_b_id = data.get("player_b") or None
        def _select_player_and_snapshot(
            player_combo: QComboBox,
            snap_combo: QComboBox,
            player_id: Optional[str],
            side: str,
        ) -> None:
            if not player_id:
                return

            # プレイヤーコンボから該当 SteamID を探す
            target_index = -1
            for i in range(player_combo.count()):
                value = player_combo.itemData(i)
                if isinstance(value, str) and value == player_id:
                    target_index = i
                    break

            if target_index < 0:
                return

            player_combo.setCurrentIndex(target_index)
            self._reload_player_snapshots_for(player_combo, snap_combo)

            self._restore_choice(snap_combo, data, side)

        _select_player_and_snapshot(self.combo_player_a, self.combo_a, player_a_id, "a")
        _select_player_and_snapshot(self.combo_player_b, self.combo_b, player_b_id, "b")
        self._restore_ui_state(data)

    def _restore_ui_state(self, data: dict) -> None:
        """JSON data からトグル/チェックボックスの状態を復元する。"""
        self._ui_state_restored = True
        acc_position = data.get("ui_acc_position")
        if acc_position in ("Left", "Bottom"):
            self._acc_position = acc_position
            self.btn_acc_pos.setText("Acc⇦" if acc_position == "Bottom" else "Acc⇩")
        if "ui_toggle_bl_below" in data:
            self._bl_below = bool(data["ui_toggle_bl_below"])
        # Metric/SS/BL のトグルと Clear〜SPP のチェックは表示設定（settings.json）が正。
        # ここ（snapshot_compare.json）からは読まない（初回だけ display_settings が引き継ぐ）
        if "ui_toggle_header" in data:
            self.btn_toggle_header.blockSignals(True)
            self.btn_toggle_header.setChecked(bool(data["ui_toggle_header"]))
            self.btn_toggle_header.blockSignals(False)
        # 可視性を一択適用
        self._metric_cmp_container.setVisible(self.btn_toggle_metric.isChecked())
        self._ss_cmp_container.setVisible(self.btn_toggle_ss.isChecked())
        self._bl_cmp_container.setVisible(self.btn_toggle_bl.isChecked())
        self.btn_bl_below.setText("BL⇨" if self._bl_below else "BL⇩")
        self._star_hsplitter.setOrientation(
            Qt.Orientation.Vertical if self._bl_below else Qt.Orientation.Horizontal
        )
        # タイトルヘッダの可視性を適用
        _hdr = self.btn_toggle_header.isChecked()
        self._metric_title_label.setVisible(_hdr)
        self._ss_star_title_label.setVisible(_hdr)
        self._bl_star_title_label.setVisible(_hdr)
        self._acc_cmp_title_label.setVisible(_hdr)
        self._acc_metric_title_label.setVisible(_hdr)
        # 縦スプリッターの上パネルサイズを復元
        if "ui_v_splitter_top" in data:
            _top_h = int(data["ui_v_splitter_top"])
            QTimer.singleShot(0, lambda h=_top_h: self._restore_v_splitter(h))
        # 行高を復元して全テーブルに適用
        if "ui_row_height" in data:
            self._row_height = max(8, min(40, int(data["ui_row_height"])))
        if "ui_right_row_height" in data:
            self._right_row_height = max(8, min(40, int(data["ui_right_row_height"])))
        elif "ui_row_height" in data:
            # 旧形式（左右共通の1値）: 右も同じ値から始める
            self._right_row_height = self._row_height
        # 手動で既定と同じ高さにした場合も手動のまま戻す（保存した印を優先する）。
        # 印の無い古い設定は、当時の左右共通の既定 21 以外なら手動とみなす。
        self._manual_row_height = bool(data.get(
            "ui_manual_row_height", "ui_row_height" in data and self._row_height != 21))
        if not self._manual_row_height:
            # 自動フィット中の保存値（旧既定 21 を含む）は、左の既定に置き直す
            self._row_height = self._DEFAULT_ROW_HEIGHT
            self._row_step_offset = 0
        else:
            # 自動から何段階動かしたか（保存していない古い設定は None）
            off = data.get("ui_row_step_offset")
            self._row_step_offset = int(off) if isinstance(off, int) else None
        if (self._manual_row_height and "ui_right_row_height" not in data
                and self._row_height > self._right_row_height - self._LEFT_STEP):
            # 古い設定（左右共通の 1 値）で左が右以上なら、右より 1 段階小さくする
            self._row_height = max(8, self._right_row_height - self._LEFT_STEP)
        self._apply_row_height()
        # ウィンドウサイズを復元（スプリッターサイズに先立って適用する）
        if "ui_window_width" in data and "ui_window_height" in data:
            self.resize(int(data["ui_window_width"]), int(data["ui_window_height"]))
        # スプリッター位置を復元（描画前なので saved_ 変数に入れておき、_rebalance_splitter で使う）
        if "ui_splitter_sizes" in data:
            v = data["ui_splitter_sizes"]
            if isinstance(v, list) and len(v) == 2:
                self._saved_splitter_sizes = [int(x) for x in v]
        if "ui_right_vsplitter_sizes" in data:
            v = data["ui_right_vsplitter_sizes"]
            if isinstance(v, list) and len(v) == 2:
                self._saved_right_vsplitter_sizes = [int(x) for x in v]
        if "ui_star_hsplitter_ss" in data:
            self._saved_star_hsplitter_ss = int(data["ui_star_hsplitter_ss"])
        if "ui_metric_vsplitter_sizes" in data:
            v = data["ui_metric_vsplitter_sizes"]
            if isinstance(v, list) and len(v) == 2:
                self._saved_metric_vsplitter_sizes = [int(x) for x in v]
        # 描画完了後にスプリッター位置を適用する
        def _restore_splitters():
            self._right_vsplitter.setSizes(self._saved_right_vsplitter_sizes)
            self._metric_vsplitter.setSizes(self._saved_metric_vsplitter_sizes)
            self._rebalance_splitter()
            self._apply_acc_position()
        QTimer.singleShot(0, _restore_splitters)
        self._apply_star_col_visibility_inner()

    def _save_last_selection(self) -> None:
        """現在のプレイヤー/スナップショット選択状態と UI 状態を設定ファイルに保存する。"""

        snap_a = self._current_snapshot(self.combo_a)
        snap_b = self._current_snapshot(self.combo_b)

        path = self._settings_path()
        try:
            if path.exists():
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    data = {}
            else:
                data = {}

            # UI 状態（トグルボタン・チェックボックス）を常に保存
            data["ui_acc_position"]   = self._acc_position
            # Metric/SS/BL のトグルと Clear〜SPP のチェックは表示設定（settings.json）に保存する。
            # 二重に持って食い違わないよう、以前ここに保存していた値は消す
            for _legacy_key in display_settings.LEGACY_COMPARE_KEYS:
                data.pop(_legacy_key, None)
            data["ui_toggle_bl_below"] = self._bl_below
            data["ui_toggle_header"]       = self.btn_toggle_header.isChecked()
            data["ui_row_height"]          = self._row_height
            data["ui_manual_row_height"]   = getattr(self, "_manual_row_height", False)
            data["ui_right_row_height"]    = self._right_row_height
            data["ui_row_step_offset"]     = getattr(self, "_row_step_offset", 0)
            data["ui_v_splitter_top"]      = self._v_splitter.sizes()[0]
            # メインスプリッター・右縦スプリッター・SS/BL横スプリッターの位置を保存
            _sp = self._splitter.sizes()
            if sum(_sp) > 0 and self._metric_cmp_container.isVisible():
                self._saved_splitter_sizes = list(_sp)
            data["ui_splitter_sizes"]          = self._saved_splitter_sizes
            _rvsp = self._right_vsplitter.sizes()
            if sum(_rvsp) > 0 and self._acc_cmp_container.isVisible():
                self._saved_right_vsplitter_sizes = list(_rvsp)
            data["ui_right_vsplitter_sizes"]   = self._saved_right_vsplitter_sizes
            _shs = self._star_hsplitter.sizes()
            if _shs[0] > 0 and self._ss_cmp_container.isVisible():
                self._saved_star_hsplitter_ss = _shs[0]
            data["ui_star_hsplitter_ss"]       = self._saved_star_hsplitter_ss
            _mvsp = self._metric_vsplitter.sizes()
            if sum(_mvsp) > 0 and self._acc_metric_container.isVisible():
                self._saved_metric_vsplitter_sizes = list(_mvsp)
            data["ui_metric_vsplitter_sizes"] = self._saved_metric_vsplitter_sizes
            # ウィンドウサイズを保存
            data["ui_window_width"]  = self.width()
            data["ui_window_height"] = self.height()

            # スナップショット未選択の場合は UI 状態のみ保存して終了
            if snap_a is None and snap_b is None:
                path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                return

            # 従来のトップレベルとプレイヤー別の両方に、同じ選択情報を保存する。
            per_player = data.get("per_player")
            if not isinstance(per_player, dict):
                per_player = {}
                data["per_player"] = per_player
            for side, snap, combo in (("a", snap_a, self.combo_a), ("b", snap_b, self.combo_b)):
                if snap is None:
                    continue
                data[f"player_{side}"] = snap.steam_id
                selection = {
                    f"snapshot_{side}_taken_at": snap.taken_at,
                    f"snapshot_{side}_mode": combo.currentData(snapshot_choices.ROW_ROLE).mode,
                    f"snapshot_{side}_file": self._snapshot_files.get(id(snap)),
                }
                data.update(selection)
                entry = per_player.get(snap.steam_id)
                if not isinstance(entry, dict):
                    entry = {}
                entry.update(selection)
                per_player[snap.steam_id] = entry

            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:  # noqa: BLE001
            # 設定保存失敗はアプリ動作に影響させない
            return

    def _reload_player_snapshots_for(self, player_combo: QComboBox, snap_combo: QComboBox) -> None:
        """指定プレイヤーのスナップショット一覧を指定プルダウンに反映する。"""

        snaps = self._snapshots_by_player.get(player_combo.currentData(), [])
        snapshot_choices.populate(snap_combo, snaps)

    def _on_player_a_changed(self, index: int) -> None:  # noqa: ARG002
        self._reload_player_snapshots_for(self.combo_player_a, self.combo_a)
        self._update_view2()
        self._save_last_selection()

    def _on_player_b_changed(self, index: int) -> None:  # noqa: ARG002
        self._reload_player_snapshots_for(self.combo_player_b, self.combo_b)
        self._update_view2()
        self._save_last_selection()

    def _on_snapshot_a_changed(self, index: int) -> None:  # noqa: ARG002
        self._update_view2()
        self._save_last_selection()

    def _on_snapshot_b_changed(self, index: int) -> None:  # noqa: ARG002
        self._update_view2()
        self._save_last_selection()

    def _on_select_latest_b(self) -> None:
        """Snapshot B を現在のプレイヤーの最新スナップショットに戻す。"""

        if self.combo_b.count() == 0:
            return
        # インデックス 0 には常に最新スナップショットを並べている想定
        if self.combo_b.currentIndex() != 0:
            self.combo_b.setCurrentIndex(0)
        else:
            # 既に最新が選択済みの場合は明示的に更新だけ行う
            self._update_view2()
            self._save_last_selection()

    _DEFAULT_ROW_HEIGHT = 20        # 左の既定（保存用の基準値）。右より 1 段階小さい
    _DEFAULT_RIGHT_ROW_HEIGHT = 21  # 右の既定
    _LEFT_STEP = 1                  # 左を右より小さくする段階（▲▼ 1 回 = 1 px）

    def _apply_row_height(self) -> None:
        """基準行高を適用し、左側の指標表だけ表示領域に合わせる。"""
        for tbl in (self.table, self.table_acc, self.ss_star_table, self.bl_star_table, self.acc_cmp_table):
            h = self._row_height if tbl in (self.table, self.table_acc) else self._right_row_height
            tbl.verticalHeader().setMinimumSectionSize(0)
            tbl.verticalHeader().setDefaultSectionSize(h)
            tbl.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self._fit_comparison_tables()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._schedule_comparison_fit()

    def eventFilter(self, obj, event) -> bool:
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.Hide,
                            QEvent.Type.LayoutRequest):
            self._schedule_comparison_fit()
        return super().eventFilter(obj, event)

    def _schedule_comparison_fit(self) -> None:
        # Coalesce geometry changes and measure after Qt has updated the layouts.
        timer = getattr(self, "_fit_timer", None)
        if timer is not None and not timer.isActive():
            timer.start(0)

    def _fit_comparison_tables(self) -> None:
        # Fit the existing metrics and PP rows together at normal window sizes.
        # At small sizes retain readable text and let each table scroll.
        if not self.table.rowCount() or not self._metric_cmp_container.isVisible():
            return
        tables = [self.table]
        if self._acc_metric_container.isVisible():
            tables.append(self.table_acc)
        space = (self._metric_vsplitter.contentsRect().height() -
                 self._metric_vsplitter.handleWidth() * (len(tables) - 1))

        def overhead(t, with_hscroll=True):
            # Use layout requirements, never the previous parent/table geometry:
            # that difference can still contain surplus height from a larger window.
            layout = t.parentWidget().layout()
            margins = layout.contentsMargins()
            items = [layout.itemAt(i) for i in range(layout.count())
                     if not layout.itemAt(i).isEmpty()]
            chrome = margins.top() + margins.bottom() + max(0, len(items) - 1) * layout.spacing()
            chrome += sum(item.sizeHint().height() for item in items if item.widget() is not t)
            return (chrome + t.horizontalHeader().height() + t.frameWidth() * 2 +
                    (t.horizontalScrollBar().height()
                     if with_hscroll and needs_hscroll(t) else 0))

        manual = getattr(self, "_manual_row_height", False)

        def needs_hscroll(t):
            if manual:
                return t.horizontalScrollBar().isVisible()
            # 自動フィット中は縦スクロールバーが出ない前提で測る。手動で大きくしたときに出た
            # 縦スクロールバーで幅が詰まり、横スクロールバーまで出た状態を引き継ぐと、
            # ▼で戻したときに横スクロールバー分だけ 1 小さくなり、縦スクロールバーも残る。
            vh = t.verticalHeader()
            avail = t.width() - t.frameWidth() * 2 - (vh.width() if vh.isVisible() else 0)
            return t.horizontalHeader().length() > avail

        overheads = [overhead(t) for t in tables]
        # 表示設定で隠した行は数えない（残りの行で表示領域を分け合う）
        rows = sum(self._visible_row_count(t) for t in tables)
        readable = max(18, self.fontMetrics().height() + 2)
        # ▲▼で「元の高さ」に戻る判定に使う自動フィット高。手動中は行が大きくなって
        # 横スクロールバーが出るため、スクロールバー分を除いて毎回測り直す（ぶれない）。
        stable = sum(overhead(t, False) for t in tables)
        # 左は「右の行高と、表示領域に収まる行高の小さい方」より 1 段階（▲▼ の 1 回分）小さくする。
        # 収まる行高だけで決めると、左の行は右と見分けが付かない（1540x887 で左 19・右 21）。
        # 文字が読める高さ（readable）より小さくはしない（その場合は左がスクロールする）。
        self._readable_row_height = readable
        self._fit_row_height = (space - stable) // max(1, rows)
        self._auto_row_height = self._left_auto_height(self._right_row_height)
        h = (self._row_height if manual else
             max(readable, min(self._right_row_height,
                               (space - sum(overheads)) // max(1, rows)) - self._LEFT_STEP))
        # 自動フィットで全行が収まるときは縦スクロールバーを出さない。手動中に出た縦・横の
        # スクロールバーが互いを支え合って残り、収まる高さでもスクロールバーが消えないのを防ぐ。
        fits = not manual and h * rows + sum(overheads) <= space
        policy = (Qt.ScrollBarPolicy.ScrollBarAlwaysOff if fits
                  else Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        for t in (self.table, self.table_acc):
            t.verticalHeader().setDefaultSectionSize(h)
            if t.verticalScrollBarPolicy() != policy:
                t.setVerticalScrollBarPolicy(policy)
        heights = [self._visible_row_count(t) * h + extra for t, extra in zip(tables, overheads)]
        self._metric_vsplitter.setSizes(heights)

    def _left_auto_height(self, right: int) -> Optional[int]:
        """自動フィット中の左の行高: min(右の行高, 収まる行高) より 1 段階小さく、読める高さ以上。"""
        fit = getattr(self, "_fit_row_height", None)
        if fit is None:
            return None
        return max(self._readable_row_height, min(right, fit) - self._LEFT_STEP)

    def _step_row_height(self, delta: int) -> None:
        """左右それぞれの実際の行高を基準に ±1 する（左右とも同じ量だけ動かし、差を保つ）。
        左は自動フィットの高さに戻ったら手動扱いをやめる。右は単独の値（既定 21）。
        どちらかが上限・下限（8〜40）に届いたら、差が崩れないよう左右とも動かさない。"""
        rcur = self.ss_star_table.verticalHeader().defaultSectionSize()
        cur = self.table.verticalHeader().defaultSectionSize()
        manual = getattr(self, "_manual_row_height", False)
        if not manual and not (self.table.rowCount() and self._metric_cmp_container.isVisible()):
            # 左の表が測れない（非表示・読み込み前）ときは、表に残る既定値ではなく自動の高さを基準にする
            cur = self._left_auto_height(rcur) or rcur - self._LEFT_STEP
        if not (8 <= rcur + delta <= 40 and 8 <= cur + delta <= 40):
            return
        # 自動から何段階動かしたか。0 に戻ったら自動へ戻す。高さの値で比べると、横スクロールバーや
        # 収まる高さの変化で戻り先とずれ、▲▼で自動へ戻れなくなる。
        # None は段階数を保存していない古い手動の設定。右が既定（21）に戻ったら自動へ戻す。
        offset = 0 if not manual else getattr(self, "_row_step_offset", None)
        offset = None if offset is None else offset + delta
        self._row_step_offset = offset
        self._right_row_height = rcur + delta
        new = cur + delta
        back = (offset == 0 if offset is not None
                else self._right_row_height == self._DEFAULT_RIGHT_ROW_HEIGHT)
        # 自動フィット中に押したときは必ず手動にする。
        if manual and back:
            self._manual_row_height = False
            self._row_height = self._DEFAULT_ROW_HEIGHT
        else:
            self._manual_row_height = True
            self._row_height = new
        self._apply_row_height()
        self._save_last_selection()

    def _on_row_height_up(self) -> None:
        """行の高さを 1 大きくする。"""
        self._step_row_height(1)

    def _on_row_height_dn(self) -> None:
        """行の高さを 1 小さくする。"""
        self._step_row_height(-1)

    def _on_default_layout(self) -> None:
        """ボタン状態をリセットしてからレイアウトをデフォルト値に戻す。"""
        self._manual_row_height = False
        # Metric/SS/BL のトグルと Clear〜SPP のチェックは表示設定なので、デフォルトレイアウトでは変えない
        self._apply_star_col_visibility_inner()

        self._bl_below = True
        self.btn_bl_below.setText("BL⇨")
        self._star_hsplitter.setOrientation(Qt.Orientation.Vertical)

        self._acc_mode = "RL"

        self._acc_position = "Left"
        self.btn_acc_pos.setText("Acc⇩")

        # コンテナ表示状態を確定させる（表示設定に従う）
        self._metric_cmp_container.setVisible(self.btn_toggle_metric.isChecked())
        self._ss_cmp_container.setVisible(self.btn_toggle_ss.isChecked())
        self._bl_cmp_container.setVisible(self.btn_toggle_bl.isChecked())

        # --- サイズ・行高リセット ---
        self._row_height = self._DEFAULT_ROW_HEIGHT
        self._right_row_height = self._DEFAULT_RIGHT_ROW_HEIGHT
        self._saved_splitter_sizes = [440, 1091]
        self._saved_right_vsplitter_sizes = [615, 190]
        self._saved_star_hsplitter_ss = 395
        self._saved_metric_vsplitter_sizes = [282, 538]
        self.resize(1540, 887)
        self._apply_row_height()
        self._update_view2()

        self._apply_default_layout_initial_geometry(save=False)

        def _save() -> None:
            self._save_last_selection()

        from PySide6.QtCore import QTimer
        QTimer.singleShot(0, _save)

    def _apply_default_layout_initial_geometry(self, save: bool = False) -> None:
        """Default Layout 相当の描画後ジオメトリを適用する。"""

        self._right_vsplitter.setSizes(self._saved_right_vsplitter_sizes)
        self._metric_vsplitter.setSizes(self._saved_metric_vsplitter_sizes)
        self._rebalance_splitter()
        self._apply_acc_position()
        self._restore_v_splitter(53)
        if save:
            self._save_last_selection()

    def _on_toggle_bl_below(self) -> None:
        """BeatLeader を ScoreSaber の下に配置する / 左右並びに戻す。"""
        self._bl_below = not self._bl_below
        self.btn_bl_below.setText("BL⇨" if self._bl_below else "BL⇩")
        self._star_hsplitter.setOrientation(
            Qt.Orientation.Vertical if self._bl_below else Qt.Orientation.Horizontal
        )
        self._sync_star_table_columns()
        self._save_last_selection()

    def _on_toggle_metric(self, checked: bool) -> None:
        """Metric テーブルの表示/非表示を切り替える（表示設定に保存し、Stats 画面にも反映する）。"""
        self._metric_cmp_container.setVisible(checked)
        self._rebalance_splitter()
        self._save_last_selection()
        display_settings.update_visibility({"svc.metric": checked})

    def _on_acc_position_toggle(self) -> None:
        """AccSaberの表示位置を左パネル⇔下パネルでトグルする。"""
        if self._acc_position == "Left":
            self._acc_position = "Bottom"
        else:
            self._acc_position = "Left"
        self.btn_acc_pos.setText("Acc⇦" if self._acc_position == "Bottom" else "Acc⇩")
        self._apply_acc_position()
        self._save_last_selection()

    def _on_toggle_ss(self, checked: bool) -> None:
        """ScoreSaber ★別テーブルの表示/非表示を切り替える（表示設定に保存し、Stats 画面にも反映する）。"""
        self._ss_cmp_container.setVisible(checked)
        self._rebalance_splitter()
        self._sync_star_table_columns()
        self._save_last_selection()
        display_settings.update_visibility({"svc.scoresaber": checked})

    def _on_toggle_bl(self, checked: bool) -> None:
        """BeatLeader ★別テーブルの表示/非表示を切り替える（表示設定に保存し、Stats 画面にも反映する）。"""
        self._bl_cmp_container.setVisible(checked)
        self._rebalance_splitter()
        self._sync_star_table_columns()
        self._save_last_selection()
        display_settings.update_visibility({"svc.beatleader": checked})

    def _on_toggle_header(self, checked: bool) -> None:
        """全テーブルのタイトルヘッダの表示/非表示を切り替える。"""
        self._metric_title_label.setVisible(checked)
        self._ss_star_title_label.setVisible(checked)
        self._bl_star_title_label.setVisible(checked)
        self._acc_cmp_title_label.setVisible(checked)
        self._acc_metric_title_label.setVisible(checked)
        self._save_last_selection()

    def _restore_v_splitter(self, top_h: int) -> None:
        """縦スプリッターの上パネルサイズを復元する（QTimer 経由で呼ぶ前提）。"""
        total = sum(self._v_splitter.sizes())
        if total <= 0:
            return
        self._v_splitter.setSizes([top_h, max(0, total - top_h)])

    def closeEvent(self, event) -> None:  # type: ignore[override]
        """ダイアログを閉じる前に現在の状態を保存する。"""
        self._save_last_selection()
        super().closeEvent(event)

    def _star_group_checks(self) -> dict:
        """比較画面の列チェック → 表示設定の列群（display_settings.COMPARE_STAR_GROUPS）の名前。"""
        return {
            "clear": self.chk_col_clear,
            "fc": self.chk_col_fc,
            "acc": self.chk_col_acc,
            "pp": self.chk_col_pp,
            "spp": self.chk_col_starpp,
        }

    def _apply_star_col_visibility(self, *_) -> None:
        """Clear/FC/Acc/PP/SPP のチェックを表示設定に保存し、SS/BL 両テーブルと Stats 画面に反映する。

        Clear のチェックは Clears と Clear Rate の両方、FC のチェックは FC と FC Rate の両方を同じ値にする。
        """
        self._apply_star_col_visibility_inner()
        # チェックが今の設定と食い違う群だけ書く。触っていない群（Clear Rate だけ隠した、など）はそのまま残す
        vis = display_settings.load_visibility()
        changes = {}
        for group, chk in self._star_group_checks().items():
            keys = display_settings.COMPARE_STAR_GROUPS[group]
            if chk.isChecked() != display_settings.any_visible(vis, keys):
                for key in keys:
                    changes[key] = chk.isChecked()
        if changes:
            display_settings.update_visibility(changes)

    def _set_all_star_checks(self, checked: bool) -> None:
        for chk in self._star_group_checks().values():
            chk.blockSignals(True)
            chk.setChecked(checked)
            chk.blockSignals(False)
        # 5 つのチェックをまとめて 1 回で保存する
        self._apply_star_col_visibility()

    def _on_chk_all(self) -> None:
        """Clear/FC/Acc/PP/SPP すべてをチェックする。"""
        self._set_all_star_checks(True)

    def _on_chk_none(self) -> None:
        """Clear/FC/Acc/PP/SPP すべてのチェックを外す。"""
        self._set_all_star_checks(False)

    # ---------------- 表示設定 ----------------

    def _on_open_display_settings(self) -> None:
        """表示設定のウィンドウを開く（OK で保存し、この画面と Stats 画面に反映する）。"""
        try:
            display_settings.open_display_settings(self)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, ui_text("Display Settings", "表示設定"), ui_text(
                f"Failed to open display settings:\n{exc}", f"表示設定を開けませんでした:\n{exc}"))

    def _sync_controls_from_display_settings(self) -> None:
        """表示設定の値を Metric/SS/BL のトグルと Clear〜SPP のチェックに写す（シグナルは出さない）。"""
        vis = self._display_vis
        for btn, key in (
            (self.btn_toggle_metric, "svc.metric"),
            (self.btn_toggle_ss, "svc.scoresaber"),
            (self.btn_toggle_bl, "svc.beatleader"),
        ):
            btn.blockSignals(True)
            btn.setChecked(vis[key])
            btn.blockSignals(False)
        for group, chk in self._star_group_checks().items():
            chk.blockSignals(True)
            chk.setChecked(display_settings.any_visible(vis, display_settings.COMPARE_STAR_GROUPS[group]))
            chk.blockSignals(False)

    def _on_display_settings_changed(self) -> None:
        """表示設定が保存されたら、この画面のトグル・チェック・列・行・枠に当て直す。"""
        if not self.isVisible():
            # 閉じた比較画面（親の Stats 画面が持ち続ける）は何もしない。次に開くときに読み直す
            return
        old = self._display_vis
        self._display_vis = display_settings.load_visibility()
        self._sync_controls_from_display_settings()
        vis = self._display_vis
        if (old["svc.metric"], old["svc.scoresaber"], old["svc.beatleader"]) != (
                vis["svc.metric"], vis["svc.scoresaber"], vis["svc.beatleader"]):
            self._metric_cmp_container.setVisible(vis["svc.metric"])
            self._ss_cmp_container.setVisible(vis["svc.scoresaber"])
            self._bl_cmp_container.setVisible(vis["svc.beatleader"])
            self._rebalance_splitter()
        if old["svc.accsaber"] != vis["svc.accsaber"]:
            self._apply_acc_position()
        self._apply_star_col_visibility_inner()
        self._apply_acc_column_visibility()
        self._apply_row_visibility()
        self._fit_comparison_tables()

    # AccSaber 比較グリッドの列（A / B / Δ）と、左の AccSaber 表のグループ名 → 表示設定のキー
    _ACC_CMP_COLUMN_KEYS = {
        "acc.ap": (1, 2, 3), "acc.rank": (4, 5, 6), "acc.play_count": (7, 8, 9),
        "acc.avg_acc": (10, 11, 12), "acc.skill_level": (13, 14, 15),
    }
    _ACC_GROUP_KEYS = {
        "AP": "acc.ap", "Rank": "acc.rank", "Play Count": "acc.play_count",
        "Avg Acc": "acc.avg_acc", "Skill Level": "acc.skill_level",
    }
    # Metric 表の行の名前（[SS]/[BL] を除いたもの）→ 表示設定のキー。SS と BL の同じ行は同じキー
    _METRIC_ROW_KEYS = {
        "PP": "metric.pp", "Rank": "metric.rank", "Avg Ranked Acc": "metric.avg_ranked_acc",
        "Total Play Count": "metric.total_play_count", "Ranked Play Count": "metric.ranked_play_count",
        "Prestige": "metric.prestige", "Acc PP": "metric.acc_pp", "Tech PP": "metric.tech_pp",
        "Pass PP": "metric.pass_pp", "Steam playtime": "metric.steam_playtime",
        "Steam プレイ時間": "metric.steam_playtime",
    }

    def _apply_acc_column_visibility(self) -> None:
        """AccSaber の列（AP・Rank・Play Count・Avg Acc・Skill Level）を比較グリッドの列と左の表の行に当てる。"""
        vis = self._display_vis
        for key, cols in self._ACC_CMP_COLUMN_KEYS.items():
            for col in cols:
                self.acc_cmp_table.setColumnHidden(col, not vis[key])
        for start, count, label in self._acc_row_groups:
            if start + count > self.table_acc.rowCount():
                continue
            key = self._ACC_GROUP_KEYS.get(label)
            hidden = key is not None and not vis[key]
            for r in range(start, start + count):
                self.table_acc.setRowHidden(r, hidden)
            if count > 1:
                # 行を全部隠したグループのまとまり（ラベルのセル）が残ると、隣の行に重なって描かれるため外す。
                # 1×1 に 1×1 を指定すると Qt が警告を出すので、変わるときだけ指定する
                want = 1 if hidden else count
                if self.table_acc.rowSpan(start, 0) != want:
                    self.table_acc.setSpan(start, 0, want, 1)

    def _capture_row_layout(self) -> None:
        """Metric 表を作り直した直後に、行ごとのキーとアイコンのグループ（行のまとまり）を覚える。"""
        keys = []
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 1)
            keys.append(self._METRIC_ROW_KEYS.get(item.text()) if item is not None else None)
        self._metric_row_keys = keys
        groups = []
        r = 0
        while r < self.table.rowCount():
            span = self.table.rowSpan(r, 0)
            item = self.table.item(r, 0)
            if span > 1 and item is not None:
                # [開始行, 行数, アイコンのセル, 今アイコンを置いている行]
                # clone() は PySide で後に落ちることがあるため、コピーコンストラクタで写す
                groups.append([r, span, QTableWidgetItem(item), r])
                r += span
            else:
                r += 1
        self._metric_groups = groups

    def _apply_row_visibility(self) -> None:
        """Metric 表の行を表示設定に合わせて隠す。グループの先頭行を隠したら、アイコンを最初の表示行へ移す。"""
        vis = self._display_vis
        for r, key in enumerate(self._metric_row_keys):
            if r < self.table.rowCount():
                self.table.setRowHidden(r, key is not None and not vis[key])
        for group in self._metric_groups:
            start, count, icon_item, anchor = group
            if anchor < self.table.rowCount() and self.table.rowSpan(anchor, 0) > 1:
                self.table.setSpan(anchor, 0, 1, 1)  # 今のまとまりを外す
            shown = [r for r in range(start, start + count) if not self.table.isRowHidden(r)]
            first = shown[0] if shown else start
            if first != anchor:
                blank = QTableWidgetItem("")
                blank.setBackground(label_cell_color())
                self.table.setItem(anchor, 0, blank)
            self.table.setItem(first, 0, QTableWidgetItem(icon_item))
            # 全部隠したグループはまとめない（まとまりが残ると隣の行に重なって描かれる）
            if shown and start + count - first > 1:
                self.table.setSpan(first, 0, start + count - first, 1)
            group[3] = first

    @staticmethod
    def _visible_row_count(table: QTableWidget) -> int:
        return sum(1 for r in range(table.rowCount()) if not table.isRowHidden(r))

    def _apply_star_col_visibility_inner(self) -> None:
        """Clear/FC/Acc/PP/SPP 列グループの表示/非表示を実際に適用する。"""
        clear_vis   = self.chk_col_clear.isChecked()
        fc_vis      = self.chk_col_fc.isChecked()
        acc_vis     = self.chk_col_acc.isChecked()
        pp_vis      = self.chk_col_pp.isChecked()
        starpp_vis  = self.chk_col_starpp.isChecked()

        for table in (self.ss_star_table, self.bl_star_table):
            # col 0 は Clear/FC/Acc グループ用 ★ — それらが全て非表示なら隠す
            table.setColumnHidden(0, not (clear_vis or fc_vis or acc_vis))
            for col in (1, 2, 3):   # A Clear / B Clear / ΔClear
                table.setColumnHidden(col, not clear_vis)
            for col in (4, 5, 6):   # A FC / B FC / ΔFC
                table.setColumnHidden(col, not fc_vis)
            for col in (7, 8, 9):   # A AvgAcc / B AvgAcc / ΔAcc
                table.setColumnHidden(col, not acc_vis)
            # col 10 は ★ 区切り列 — PP または SPP を表示するときのみ表示
            table.setColumnHidden(10, not (pp_vis or starpp_vis))
            for col in (11, 12, 13):  # A PP / B PP / ΔPP
                table.setColumnHidden(col, not pp_vis)
            for col in (14, 15, 16):  # A SPP / B SPP / ΔSPP
                table.setColumnHidden(col, not starpp_vis)
        self._sync_star_table_columns()

    def _rebalance_splitter(self) -> None:
        """SS/BL/Metric テーブルの表示状態に応じてスプリッタサイズを再調整する。"""
        sizes = self._splitter.sizes()
        total = sum(sizes)
        metric_vis = self._metric_cmp_container.isVisible()
        ss_vis = self._ss_cmp_container.isVisible()
        bl_vis = self._bl_cmp_container.isVisible()

        # Metric は保存幅を使う
        metric_w = self._saved_splitter_sizes[0] if metric_vis else 0

        remaining = max(0, total - metric_w)
        self._splitter.setSizes([metric_w, remaining])

        # _star_hsplitter 内の SS/BL テーブルのサイズを調整
        star_sizes = self._star_hsplitter.sizes()
        star_total = sum(star_sizes)
        if star_total <= 0:
            star_total = sum(self._saved_star_hsplitter_ss + 485 for _ in range(1))
        if ss_vis and bl_vis:
            ss_w = self._saved_star_hsplitter_ss
            self._star_hsplitter.setSizes([max(0, ss_w), max(0, star_total - ss_w)])
        elif ss_vis:
            self._star_hsplitter.setSizes([star_total, 0])
        elif bl_vis:
            self._star_hsplitter.setSizes([0, star_total])
        else:
            self._star_hsplitter.setSizes([0, 0])
        self._ss_cmp_container.setVisible(ss_vis)
        self._bl_cmp_container.setVisible(bl_vis)

    def _apply_acc_position(self) -> None:
        """_acc_position に応じて AccSaber 関連コンテナの表示/非表示を切り替え、スプリッターを再調整する。

        - Left モード: 左側リスト (_acc_metric_container) を表示、右下グリッド (_acc_cmp_container) を非表示
        - Bottom モード: 右下グリッド (_acc_cmp_container) を表示、左側リスト (_acc_metric_container) を非表示
        """
        # 表示設定で AccSaber を隠しているときは、左・下のどちらも出さない（残りの表に高さを渡す）
        acc_vis = self._display_vis["svc.accsaber"]
        show_metric = acc_vis and (self._acc_position == "Left")
        show_cmp = acc_vis and (self._acc_position == "Bottom")
        self._acc_metric_container.setVisible(show_metric)
        self._acc_cmp_container.setVisible(show_cmp)

        # _metric_vsplitter の再調整
        mv_sizes = self._metric_vsplitter.sizes()
        mv_total = sum(mv_sizes)
        if mv_total > 0:
            if show_metric:
                ss = self._saved_metric_vsplitter_sizes
                s0, s1 = max(1, ss[0]), max(1, ss[1])
                t = s0 + s1
                new_top = int(mv_total * s0 / t)
                self._metric_vsplitter.setSizes([new_top, mv_total - new_top])
            else:
                self._metric_vsplitter.setSizes([mv_total, 0])

        # _right_vsplitter の再調整
        rv_sizes = self._right_vsplitter.sizes()
        rv_total = sum(rv_sizes)
        if rv_total > 0:
            if show_cmp:
                ss = self._saved_right_vsplitter_sizes
                s0, s1 = max(1, ss[0]), max(1, ss[1])
                t = s0 + s1
                new_top = int(rv_total * s0 / t)
                self._right_vsplitter.setSizes([new_top, rv_total - new_top])
            else:
                self._right_vsplitter.setSizes([rv_total, 0])
        QTimer.singleShot(0, self._fit_comparison_tables)

    def _current_snapshot(self, combo: QComboBox) -> Optional[Snapshot]:
        # A/B それぞれに対応するプレイヤーコンボから現在のプレイヤーを取得
        if combo is self.combo_a:
            player_combo = self.combo_player_a
        elif combo is self.combo_b:
            player_combo = self.combo_player_b
        else:
            return None

        data = player_combo.currentData()
        sid = data if isinstance(data, str) else None
        if not sid:
            return None
        snaps = self._snapshots_by_player.get(sid) or []
        row = combo.currentData(snapshot_choices.ROW_ROLE)
        return snaps[row.index] if row and row.index < len(snaps) else None

    def _set_row(self, table: QTableWidget, row: int, label: str, a, b) -> None:  # type: ignore[name-defined]
        """指定テーブルの1行分の値と差分を設定する。

        a / b には以下のいずれかを渡せる:
        - 数値 (int/float)
        - 文字列
        - (数値, 表示文字列) のタプル

        タプル形式の場合、差分計算には数値を用い、テーブル表示には
        表示文字列を使う。これにより「10 (50.0%)」のような表記でも
        10 同士の差分を計算できる。
        """

        while table.rowCount() <= row:
            table.insertRow(table.rowCount())

        # ラベル先頭の [SS]/[BL]/[AS] をアイコン＋テキストに展開
        original_label = label
        icon = None
        text = label
        if label.startswith("[SS] "):
            icon = self._icon_scoresaber
            text = label[len("[SS] "):]
        elif label.startswith("[BL] "):
            icon = self._icon_beatleader
            text = label[len("[BL] "):]
        elif label.startswith("[AS] "):
            icon = self._icon_accsaber
            text = label[len("[AS] "):]

        item_grp = QTableWidgetItem("")
        item_grp.setBackground(label_cell_color())
        table.setItem(row, 0, item_grp)

        item0 = QTableWidgetItem(text)
        item0.setBackground(label_cell_color())
        item0.setForeground(label_cell_text_color())
        table.setItem(row, 1, item0)

        def _extract(value):
            # (numeric_value, display_text[, extra_numeric, extra_label]) 形式を解釈する
            if isinstance(value, tuple) and len(value) >= 2:
                numeric = value[0]
                display = value[1]
                extra_numeric = value[2] if len(value) >= 3 else None
                extra_label = value[3] if len(value) >= 4 else ""
                text = "" if display is None else str(display)
                return numeric, text, extra_numeric, str(extra_label or "")
            if value is None:
                return None, "", None, ""
            if isinstance(value, int):
                return value, f"{value:,}", None, ""
            if isinstance(value, float):
                value = trunc(value, 2)
                return value, f"{fmt(value, 2, comma=True)}", None, ""
            return value, str(value), None, ""

        a_numeric, text_a, a_extra_numeric, a_extra_label = _extract(a)
        b_numeric, text_b, b_extra_numeric, b_extra_label = _extract(b)

        table.setItem(row, 2, QTableWidgetItem(text_a))
        table.setItem(row, 3, QTableWidgetItem(text_b))

        diff_item = QTableWidgetItem("")
        # diff_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if isinstance(a_numeric, (int, float)) and isinstance(b_numeric, (int, float)):
            # Rank 系の指標は「数値が小さいほど良い」ので符号を反転させる。
            # 例: ランクが 1000 → 900 に改善した場合、+100 として扱う。
            is_rank_metric = ("Rank" in label and "Ranked" not in label)

            diff = b_numeric - a_numeric
            if is_rank_metric:
                diff = -diff
            extra_diff = None
            if isinstance(a_numeric, float) or isinstance(b_numeric, float):
                diff_item.setText(f"{fmt(diff, 2, comma=True, sign=True)}")
            else:
                diff_item.setText(f"{diff:+,d}")

            if isinstance(a_extra_numeric, (int, float)) and isinstance(b_extra_numeric, (int, float)):
                extra_diff = b_extra_numeric - a_extra_numeric
                extra_label = b_extra_label or a_extra_label
                if extra_label:
                    diff_item.setText(f"{diff_item.text()} ({extra_label}{extra_diff:+,d})")
                else:
                    diff_item.setText(f"{diff_item.text()} ({extra_diff:+,d})")

            color_metric = diff
            if color_metric == 0 and isinstance(extra_diff, (int, float)):
                color_metric = extra_diff

            if color_metric > 0:
                color = diff_positive_bg()
            elif color_metric < 0:
                color = diff_negative_bg()
            else:
                color = diff_neutral_bg()
            diff_item.setBackground(color)
            diff_item.setForeground(diff_text_color())

        table.setItem(row, 4, diff_item)

    def _on_pp_mode_changed(self) -> None:
        self._pp_mode = ss_realm.load_mode()
        for player, combo in ((self.combo_player_a, self.combo_a), (self.combo_player_b, self.combo_b)):
            snapshot_choices.populate(combo, self._snapshots_by_player.get(player.currentData(), []), preserve=True)
        self._update_view2()

    def _update_view2(self) -> None:
        """スナップショット比較テーブルを更新する（新実装）。"""

        snap_a = self._current_snapshot(self.combo_a)
        snap_b = self._current_snapshot(self.combo_b)
        self.table.setRowCount(0)
        self.table_acc.setRowCount(0)
        self.ss_star_table.setRowCount(0)
        self.bl_star_table.setRowCount(0)
        self._metric_row_keys = []
        self._metric_groups = []
        self._acc_row_groups = []
        # setRowCount(0) で垂直ヘッダの設定がリセットされるため再適用する
        self._apply_row_height()
        # AccSaber 比較グリッドのデータをクリア
        for _r in range(4):
            for _c in range(16):
                self.acc_cmp_table.setItem(_r, _c, QTableWidgetItem(""))

        if snap_a is None or snap_b is None:
            set_window_title(self, *COMPARE_TITLE)
            self._ss_star_title_label.setText("ScoreSaber")
            self._bl_star_title_label.setText("BeatLeader")
            self._metric_title_label.clear()
            for label in (self._acc_metric_title_label, self._acc_cmp_title_label):
                label.setText("AccSaber")
                set_tooltip(label, "", "")
            for col in (0, 10):
                header = self.ss_star_table.horizontalHeaderItem(col)
                if header:
                    header.setToolTip("ScoreSaber")
            return

        # A / B 列ヘッダにスナップショット日付+時刻を含める（例: A (2026/01/11 13:45)）
        def _date_only(taken_at: str) -> str:
            try:
                t_str = taken_at
                if t_str.endswith("Z"):
                    t_str = t_str[:-1]
                    dt_utc = datetime.fromisoformat(t_str).replace(tzinfo=timezone.utc)
                else:
                    dt_utc = datetime.fromisoformat(t_str).replace(tzinfo=timezone.utc)
                dt_local = dt_utc.astimezone()
                return dt_local.strftime("%Y/%m/%d %H:%M")
            except Exception:
                return taken_at

        date_a = _date_only(snap_a.taken_at)
        date_b = _date_only(snap_b.taken_at)

        # プレイヤー名（SteamIDなし）
        def _player_name(snap) -> str:
            return snap.scoresaber_name or snap.beatleader_name or snap.steam_id or ""

        _name_a = _player_name(snap_a)
        _name_b = _player_name(snap_b)
        _same_player = (snap_a.steam_id == snap_b.steam_id)

        # AccSaber 比較グリッドのタイトルラベルを更新
        if _same_player:
            _acc_title = f"{_name_a}&nbsp;&nbsp;&nbsp;<b>A:</b>&nbsp;{date_a}&nbsp;&nbsp;&nbsp;&nbsp;<b>B:</b>&nbsp;{date_b}"
        else:
            _acc_title = f"<b>A:</b>&nbsp;{_name_a}&nbsp;({date_a})&nbsp;&nbsp;&nbsp;&nbsp;<b>B:</b>&nbsp;{_name_b}&nbsp;({date_b})"

        _link_color = "#5aaaee" if is_dark() else "#0066cc"
        _link_style = f"color:{_link_color}; text-decoration:none; font-weight:bold;"
        _ss_id_a = snap_a.scoresaber_id
        _bl_id_a = snap_a.beatleader_id or snap_a.steam_id

        _acc_mode_text = "AccSaber"
        _acc_service_url = f"https://accsaberreloaded.com/players/{_bl_id_a}" if _bl_id_a else ""
        if _acc_service_url:
            _acc_service_text = f'<a href="{_acc_service_url}" style="{_link_style}">{_acc_mode_text}</a>'
        else:
            _acc_service_text = _acc_mode_text
        self._acc_cmp_title_label.setText(f"{_acc_service_text} ／ {_acc_title}")
        self._acc_metric_title_label.setText(f"{_acc_service_text} ／ {_acc_title}")

        # ScoreSaber / BeatLeader ★別テーブルのタイトルラベルを更新
        if _same_player:
            _star_title = f"{_name_a}&nbsp;&nbsp;&nbsp;<b>A:</b>&nbsp;{date_a}&nbsp;&nbsp;&nbsp;&nbsp;<b>B:</b>&nbsp;{date_b}"
        else:
            _star_title = f"<b>A:</b>&nbsp;{_name_a}&nbsp;({date_a})&nbsp;&nbsp;&nbsp;&nbsp;<b>B:</b>&nbsp;{_name_b}&nbsp;({date_b})"
        _ss_url = f"https://scoresaber.com/u/{_ss_id_a}" if _ss_id_a else ""
        if _ss_url:
            _ss_service_text = f'<a href="{_ss_url}" style="{_link_style}">ScoreSaber</a>'
        else:
            _ss_service_text = "ScoreSaber"
        row_a = self.combo_a.currentData(snapshot_choices.ROW_ROLE)
        row_b = self.combo_b.currentData(snapshot_choices.ROW_ROLE)
        mode_a, mode_b = row_a.mode or self._pp_mode, row_b.mode or self._pp_mode
        a_label, b_label = row_a.label(snap_a), row_b.label(snap_b)
        modes = a_label if a_label == b_label else f"A: {a_label} → B: {b_label}"
        _ss_mode_name = f"ScoreSaber {modes}"
        set_window_title(self, *(f"{title} - {_ss_mode_name}" for title in COMPARE_TITLE))
        _ss_service_text += f" {modes}"
        self._ss_star_title_label.setText(f"{_ss_service_text} ／ {_star_title}")
        _bl_url = f"https://beatleader.com/u/{_bl_id_a}" if _bl_id_a else ""
        if _bl_url:
            _bl_service_text = f'<a href="{_bl_url}" style="{_link_style}">BeatLeader</a>'
        else:
            _bl_service_text = "BeatLeader"
        self._bl_star_title_label.setText(f"{_bl_service_text} ／ {_star_title}")
        self._metric_title_label.setText(f"{_star_title}")

        self.table.setHorizontalHeaderLabels([
            "Genre",
            "Metric",
            "A",
            "B",
            "Diff(A⇒B)",
        ])
        # ★テーブル側のヘッダはコンパクトな固定ラベルを使う（サービス名はアイコンで表現）
        self.ss_star_table.setHorizontalHeaderLabels([
            "★",
            "A Clear",
            "B Clear",
            "ΔClear",
            "A FC",
            "B FC",
            "ΔFC",
            "A AvgAcc",
            "B AvgAcc",
            "ΔAcc",
            "★",
            "A PP",
            "B PP",
            "ΔPP",
            "A SPP",
            "B SPP",
            "ΔSPP",
        ])
        self.bl_star_table.setHorizontalHeaderLabels([
            "★",
            "A Clear",
            "B Clear",
            "ΔClear",
            "A FC",
            "B FC",
            "ΔFC",
            "A AvgAcc",
            "B AvgAcc",
            "ΔAcc(L / R)🔄" if self._bl_acc_show_lr else "ΔAcc🔄",
            "★",
            "A PP",
            "B PP",
            "ΔPP",
            "A SPP",
            "B SPP",
            "ΔSPP",
        ])

        # ★列ヘッダにサービスアイコンを設定
        ss_head_0 = self.ss_star_table.horizontalHeaderItem(0) or QTableWidgetItem("★")
        ss_head_0.setIcon(self._icon_scoresaber)
        ss_head_0.setToolTip(_ss_mode_name)
        self.ss_star_table.setHorizontalHeaderItem(0, ss_head_0)
        ss_head_10 = self.ss_star_table.horizontalHeaderItem(10) or QTableWidgetItem("★")
        ss_head_10.setIcon(self._icon_scoresaber)
        ss_head_10.setToolTip(_ss_mode_name)
        self.ss_star_table.setHorizontalHeaderItem(10, ss_head_10)

        bl_head_0 = self.bl_star_table.horizontalHeaderItem(0) or QTableWidgetItem("★")
        bl_head_0.setIcon(self._icon_beatleader)
        bl_head_0.setToolTip("BeatLeader")
        self.bl_star_table.setHorizontalHeaderItem(0, bl_head_0)
        bl_head_10 = self.bl_star_table.horizontalHeaderItem(10) or QTableWidgetItem("★")
        bl_head_10.setIcon(self._icon_beatleader)
        bl_head_10.setToolTip("BeatLeader")
        self.bl_star_table.setHorizontalHeaderItem(10, bl_head_10)

        # 上段: Player / Acc / AccSaber 系の指標

        def _country_flag(code: Optional[str]) -> Optional[str]:
            if not code:
                return None
            cc = str(code).upper()
            if len(cc) != 2 or not cc.isalpha():
                return cc
            base = ord("🇦")
            return chr(base + (ord(cc[0]) - ord("A"))) + chr(base + (ord(cc[1]) - ord("A")))

        def _format_rank_cell(global_rank: Optional[int], country_code: Optional[str], country_rank: Optional[int]) -> Optional[str]:
            if global_rank is None and (country_code is None or country_rank is None):
                return None
            parts: list[str] = []
            if global_rank is not None:
                parts.append(f"{global_rank:,}")
            if country_rank is not None:
                flag = _country_flag(country_code)
                if flag:
                    parts.append(f"({flag} {country_rank:,})")
                else:
                    if country_code:
                        parts.append(f"({country_code} {country_rank:,})")
                    else:
                        parts.append(f"({country_rank:,})")
            return " ".join(parts) if parts else None

        def _set_combined_rank_row(
            row: int,
            label: str,
            global_a: Optional[int],
            country_code_a: Optional[str],
            country_rank_a: Optional[int],
            global_b: Optional[int],
            country_code_b: Optional[str],
            country_rank_b: Optional[int],
            _tbl=None,
        ) -> int:
            _target = _tbl if _tbl is not None else self.table
            text_a = _format_rank_cell(global_a, country_code_a, country_rank_a)
            text_b = _format_rank_cell(global_b, country_code_b, country_rank_b)

            a_value = global_a if global_a is not None else None
            b_value = global_b if global_b is not None else None

            self._set_row(_target, row, label, (a_value, text_a), (b_value, text_b))

            diff_item = _target.item(row, 4)
            if diff_item is not None and isinstance(global_a, (int, float)) and isinstance(global_b, (int, float)):
                diff_global = global_b - global_a
                # Rank 系は数値が小さいほど良いので符号を反転
                diff_global_signed = -diff_global

                diff_text = f"{diff_global_signed:+,d}"

                # 国コードが同じ場合のみ、国別ランク差分を表示する
                if (
                    isinstance(country_rank_a, (int, float))
                    and isinstance(country_rank_b, (int, float))
                    and country_code_a
                    and country_code_b
                    and str(country_code_a).upper() == str(country_code_b).upper()
                ):
                    diff_jp = country_rank_b - country_rank_a
                    diff_jp_signed = -diff_jp
                    flag = _country_flag(str(country_code_a))
                    if flag:
                        diff_text = f"{diff_text} ({flag}{diff_jp_signed:+,d})"

                diff_item.setText(diff_text)
                # _set_row でつけた色をランク方向で上書き（小さいほど良い指標なので反転）
                if diff_global_signed > 0:
                    diff_item.setBackground(diff_positive_bg())
                elif diff_global_signed < 0:
                    diff_item.setBackground(diff_negative_bg())
                else:
                    diff_item.setBackground(diff_neutral_bg())
                diff_item.setForeground(diff_text_color())

            return row + 1

        row_main = 0

        # ScoreSaber の値は PPv2.9 / PPv3 の選択に従う（総プレイ数は両方式で共通）
        ss_stats_a = ss_realm.snapshot_value(snap_a, "star_stats", mode_a)
        ss_stats_b = ss_realm.snapshot_value(snap_b, "star_stats", mode_b)
        ss_acc_a = ss_realm.snapshot_value(snap_a, "average_ranked_acc", mode_a)
        ss_acc_b = ss_realm.snapshot_value(snap_b, "average_ranked_acc", mode_b)
        ss_plays_a = ss_realm.snapshot_value(snap_a, "ranked_play_count", mode_a)
        ss_plays_b = ss_realm.snapshot_value(snap_b, "ranked_play_count", mode_b)

        def _mark_missing(table, row, cols):
            """PPv3 の値が無いセルを「—」にする（0 や PPv2.9 の値は表示しない）。"""
            if self._pp_mode != ss_realm.PPV3:
                return
            for col in cols:
                item = table.item(row, col)
                if item is None:
                    item = QTableWidgetItem("")
                    table.setItem(row, col, item)
                if item.text() in ("", "-"):
                    item.setText("—")

        # SS / BL Ranked Play Count の母数（star_stats の map_count 合計）
        _ss_ranked_total_a = sum(s.map_count for s in ss_stats_a)
        _ss_ranked_total_b = sum(s.map_count for s in ss_stats_b)
        _bl_ranked_total_a = sum(getattr(s, "map_count", 0) for s in (snap_a.beatleader_star_stats or []))
        _bl_ranked_total_b = sum(getattr(s, "map_count", 0) for s in (snap_b.beatleader_star_stats or []))

        def _ranked_play_val(plays, total):
            if plays is None:
                return None
            return (plays, f"{plays:,}/{total:,}" if total > 0 else f"{plays:,}")

        def _set_ratio_bars(row, values, totals):
            # Reuse the existing per-cell gradient delegate; keep Diff untouched.
            for col, value, total in zip((2, 3), values, totals):
                item = self.table.item(row, col)
                if value is None:
                    item.setText("—")
                elif total > 0:
                    item.setData(Qt.ItemDataRole.UserRole, max(0.0, min(1.0, value / total)))
                    item.setData(Qt.ItemDataRole.UserRole + 1, True)
            if any(value is None for value in values):
                self.table.item(row, 4).setText("—")

        # ScoreSaber
        _ss_grp_start = row_main
        self._set_row(self.table, row_main, "[SS] PP", ss_realm.snapshot_value(snap_a, "pp", mode_a), ss_realm.snapshot_value(snap_b, "pp", mode_b))
        _mark_missing(self.table, row_main, (2, 3, 4))
        row_main += 1

        row_main = _set_combined_rank_row(
            row_main,
            "[SS] Rank",
            ss_realm.snapshot_value(snap_a, "rank_global", mode_a),
            snap_a.scoresaber_country,
            ss_realm.snapshot_value(snap_a, "rank_country", mode_a),
            ss_realm.snapshot_value(snap_b, "rank_global", mode_b),
            snap_b.scoresaber_country,
            ss_realm.snapshot_value(snap_b, "rank_country", mode_b),
        )
        _mark_missing(self.table, row_main - 1, (2, 3, 4))

        self._set_row(
            self.table,
            row_main,
            "[SS] Avg Ranked Acc",
            (trunc(ss_acc_a, 2), f"{fmt(ss_acc_a, 2)}%") if ss_acc_a is not None else None,
            (trunc(ss_acc_b, 2), f"{fmt(ss_acc_b, 2)}%") if ss_acc_b is not None else None,
        )
        _mark_missing(self.table, row_main, (2, 3, 4))
        row_main += 1

        self._set_row(
            self.table,
            row_main,
            "[SS] Total Play Count",
            snap_a.scoresaber_total_play_count,
            snap_b.scoresaber_total_play_count,
        )
        row_main += 1

        self._set_row(
            self.table,
            row_main,
            "[SS] Ranked Play Count",
            _ranked_play_val(ss_plays_a, _ss_ranked_total_a),
            _ranked_play_val(ss_plays_b, _ss_ranked_total_b),
        )
        _mark_missing(self.table, row_main, (2, 3, 4))
        _set_ratio_bars(row_main, (ss_plays_a, ss_plays_b),
                        (_ss_ranked_total_a, _ss_ranked_total_b))
        row_main += 1
        # ScoreSaber グループ: 先頭行に SS アイコンをスパン
        _grp_ss = QTableWidgetItem("")
        _grp_ss.setBackground(label_cell_color())
        _grp_ss.setIcon(self._icon_scoresaber)
        _grp_ss.setToolTip(_ss_mode_name)
        self.table.setItem(_ss_grp_start, 0, _grp_ss)
        self.table.setSpan(_ss_grp_start, 0, row_main - _ss_grp_start, 1)

        # BeatLeader
        _bl_grp_start = row_main

        def _format_bl_prestige_value(prestige: "Optional[int]", level: "Optional[int]") -> "tuple[int, str, Optional[int], str] | None":
            if prestige is None:
                return None
            text = f"{prestige:,}"
            if level is not None:
                text += f" (Lv.{level:,})"
            return (prestige, text, level, "LV")

        self._set_row(
            self.table,
            row_main,
            "[BL] Prestige",
            _format_bl_prestige_value(snap_a.beatleader_prestige, snap_a.beatleader_level),
            _format_bl_prestige_value(snap_b.beatleader_prestige, snap_b.beatleader_level),
        )
        row_main += 1

        self._set_row(self.table, row_main, "[BL] PP", snap_a.beatleader_pp, snap_b.beatleader_pp)
        row_main += 1

        row_main = _set_combined_rank_row(
            row_main,
            "[BL] Rank",
            snap_a.beatleader_rank_global,
            snap_a.beatleader_country,
            snap_a.beatleader_rank_country,
            snap_b.beatleader_rank_global,
            snap_b.beatleader_country,
            snap_b.beatleader_rank_country,
        )

        self._set_row(
            self.table,
            row_main,
            "[BL] Avg Ranked Acc",
            (trunc(snap_a.beatleader_average_ranked_acc, 2), f"{fmt(snap_a.beatleader_average_ranked_acc, 2)}%") if snap_a.beatleader_average_ranked_acc is not None else None,
            (trunc(snap_b.beatleader_average_ranked_acc, 2), f"{fmt(snap_b.beatleader_average_ranked_acc, 2)}%") if snap_b.beatleader_average_ranked_acc is not None else None,
        )
        row_main += 1

        self._set_row(
            self.table,
            row_main,
            "[BL] Total Play Count",
            snap_a.beatleader_total_play_count,
            snap_b.beatleader_total_play_count,
        )
        row_main += 1

        self._set_row(
            self.table,
            row_main,
            "[BL] Ranked Play Count",
            _ranked_play_val(snap_a.beatleader_ranked_play_count, _bl_ranked_total_a),
            _ranked_play_val(snap_b.beatleader_ranked_play_count, _bl_ranked_total_b),
        )
        _set_ratio_bars(row_main, (snap_a.beatleader_ranked_play_count, snap_b.beatleader_ranked_play_count),
                        (_bl_ranked_total_a, _bl_ranked_total_b))
        row_main += 1
        from .player_pp import PP_FIELDS, pp_limits_by_field
        limits = pp_limits_by_field(None)
        for label, field in PP_FIELDS:
            limit = limits[field]
            av, bv = getattr(snap_a, field, None), getattr(snap_b, field, None)
            self._set_row(self.table, row_main, "[BL] " + label,
                          (trunc(av, 2), fmt(av, 2, comma=True)) if av is not None else None,
                          (trunc(bv, 2), fmt(bv, 2, comma=True)) if bv is not None else None)
            _set_ratio_bars(row_main, (av, bv), (limit, limit))
            for col, value in ((2, av), (3, bv), (4, av if bv is not None else None)):
                if value is None:
                    self.table.item(row_main, col).setText("—")
            row_main += 1
        # BeatLeader グループ: 先頭行に BL アイコンをスパン
        _grp_bl = QTableWidgetItem("")
        _grp_bl.setBackground(label_cell_color())
        _grp_bl.setIcon(self._icon_beatleader)
        _grp_bl.setToolTip("BeatLeader")
        self.table.setItem(_bl_grp_start, 0, _grp_bl)
        self.table.setSpan(_bl_grp_start, 0, row_main - _bl_grp_start, 1)

        def _format_playtime(minutes: int | None) -> str:
            if minutes is None:
                return "—"
            hours, remainder = divmod(abs(minutes), 60)
            sign = "−" if minutes < 0 else ""
            return ui_text(f"{sign}{hours:,}h {remainder}m", f"{sign}{hours:,}時間 {remainder}分")

        minutes_a = snap_a.steam_playtime_minutes
        minutes_b = snap_b.steam_playtime_minutes
        self._set_row(
            self.table, row_main, ui_text("Steam playtime", "Steam プレイ時間"),
            (minutes_a, _format_playtime(minutes_a)),
            (minutes_b if _same_player else None, _format_playtime(minutes_b)),
        )
        diff_text = "—"
        if _same_player and minutes_a is not None and minutes_b is not None:
            diff = minutes_b - minutes_a
            diff_text = ("+" if diff >= 0 else "") + _format_playtime(diff)
            diff_width = self.table.fontMetrics().horizontalAdvance(diff_text) + 8
            if self.table.columnWidth(4) < diff_width:
                self.table.setColumnWidth(4, diff_width)
        self.table.item(row_main, 4).setText(diff_text)

        def _rl_totals_from_snapshot(snap: Snapshot) -> dict[str, Optional[int]]:
            overall = snap.accsaber_reloaded_overall_total_maps
            true_total = snap.accsaber_reloaded_true_total_maps
            standard_total = snap.accsaber_reloaded_standard_total_maps
            tech_total = snap.accsaber_reloaded_tech_total_maps
            if overall is None:
                parts = [c for c in (true_total, standard_total, tech_total) if c is not None]
                overall = sum(parts) if parts else None
            return {
                "overall": overall,
                "true": true_total,
                "standard": standard_total,
                "tech": tech_total,
            }

        _rl_totals_a = _rl_totals_from_snapshot(snap_a)
        _rl_totals_b = _rl_totals_from_snapshot(snap_b)

        def _play_fmt(plays: int | None, total: Optional[int]):
            """プレイ数を (数値, 'xxx/yyy') タプルに変換する。total が不明なら数値のみ。"""
            if plays is None:
                return None
            if total is None:
                return plays
            return (plays, f"{plays:,}/{total:,}")

        # Play Count バー用ヘルパー: 設定済みアイテムに ratio と色を付加する
        def _set_play_bar(
            row: int,
            plays_a: int | None,
            plays_b: int | None,
            total_a: Optional[int],
            total_b: Optional[int],
            cat: str,
        ) -> None:
            """Play Count 行の col 1/2 に各セル個別の ratio と色を UserRole で設定する。"""
            color = ACC_PLAY_COLORS.get(cat, QColor(128, 128, 128, 160))
            for col, plays, total in ((2, plays_a, total_a), (3, plays_b, total_b)):
                item = self.table_acc.item(row, col)
                if item is None or plays is None or total is None or total == 0:
                    continue
                item.setData(Qt.ItemDataRole.UserRole, min(1.0, plays / total))
                item.setData(Qt.ItemDataRole.UserRole + 1, color)

        def _set_avg_acc_bar(row: int, acc_a: "float | None", acc_b: "float | None", cat: str) -> None:
            """Avg Acc 行の col 2/3 に ratio を UserRole で設定する（70–100% スケール、赤→緑グラデーション描画）。"""
            for col, acc in ((2, acc_a), (3, acc_b)):
                item = self.table_acc.item(row, col)
                if item is None or acc is None:
                    continue
                ratio = max(0.0, min(1.0, (acc - 70.0) / 30.0))
                item.setData(Qt.ItemDataRole.UserRole, ratio)
                item.setData(Qt.ItemDataRole.UserRole + 1, True)  # グラデーション描画のセンチネル

        def _set_skill_bar(row: int, skill_a: "float | None", skill_b: "float | None", cat: str) -> None:
            """Skill Level 行の col 2/3 に ratio を UserRole で設定する（MAX 100、Play Count と同じカテゴリ色）。"""
            color = ACC_PLAY_COLORS.get(cat, QColor(128, 128, 128, 160))
            for col, skill in ((2, skill_a), (3, skill_b)):
                item = self.table_acc.item(row, col)
                if item is None or skill is None:
                    continue
                item.setData(Qt.ItemDataRole.UserRole, max(0.0, min(1.0, skill / 100.0)))
                item.setData(Qt.ItemDataRole.UserRole + 1, color)

        def _set_group_label(start_row: int, count: int, group_text: str) -> None:
            """col 0 にグループラベルをセットし、count 行スパンする。"""
            _icon = self._icon_accsaber
            _gi = QTableWidgetItem(group_text)
            _gi.setBackground(label_cell_color())
            _gi.setForeground(label_cell_text_color())
            _gi.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            _gi.setIcon(_icon)
            self.table_acc.setItem(start_row, 0, _gi)
            if count > 1:
                self.table_acc.setSpan(start_row, 0, count, 1)
            self._acc_row_groups.append((start_row, count, group_text))

        # AccSaber 行: self.table_acc に出力 (row_acc = 0 から)
        row_acc = 0
        _xp_lv_a = snap_a.accsaber_reloaded_xp_level
        _xp_lv_b = snap_b.accsaber_reloaded_xp_level

        def _xp_val(xp, level):
            # レベル 0 は「不明」としてメイン画面と同じく出さない
            if xp is None:
                # XP が取れずプロフィールで補ったときは、レベルだけ出す（差分は出さない）
                return (None, f"Lv.{level}") if level else None
            v = trunc_int(xp)
            if level:
                return (v, f"{v:,} (Lv.{level})")
            return v

        def _rl_set_xp_row(r: int) -> int:
            self._set_row(
                self.table_acc, r, "[AS] XP",
                _xp_val(snap_a.accsaber_reloaded_xp, _xp_lv_a),
                _xp_val(snap_b.accsaber_reloaded_xp, _xp_lv_b),
            )
            if _xp_lv_a and _xp_lv_b:
                _lv_diff = _xp_lv_b - _xp_lv_a
                _diff_item = self.table_acc.item(r, 4)
                if _diff_item is not None:
                    _base = _diff_item.text()
                    # XP の差が無い（片方の XP が取れていない）ときは、先頭に空白を付けない
                    _diff_item.setText(f"{_base} (Lv{_lv_diff:+d})" if _base else f"(Lv{_lv_diff:+d})")
            return r + 1

        # 全項目表示 (XP×2 + AP×4 + Rank×4 + Play Count×4 + AvgAcc×4 = 18行)
        _grp_start = row_acc
        row_acc = _rl_set_xp_row(row_acc)
        row_acc = _set_combined_rank_row(
            row_acc, "[AS] Rank",
            snap_a.accsaber_reloaded_xp_rank, (snap_a.scoresaber_country or snap_a.beatleader_country), snap_a.accsaber_reloaded_xp_rank_country,
            snap_b.accsaber_reloaded_xp_rank, (snap_b.scoresaber_country or snap_b.beatleader_country), snap_b.accsaber_reloaded_xp_rank_country,
            _tbl=self.table_acc,
        )

        def _ms_val(done, total):
            if done is None:
                return None
            if total:
                return (done, f"{done}/{total}")
            return done

        self._set_row(
            self.table_acc, row_acc, "[AS] Milestones",
            _ms_val(snap_a.accsaber_reloaded_milestones_completed, snap_a.accsaber_reloaded_milestones_total),
            _ms_val(snap_b.accsaber_reloaded_milestones_completed, snap_b.accsaber_reloaded_milestones_total),
        )
        row_acc += 1
        _set_group_label(_grp_start, 3, "XP/MileStone")
        _grp_start = row_acc
        for _lbl, _attr in (
            ("[AS] Overall",  "accsaber_reloaded_overall_ap"),
            ("[AS] True",     "accsaber_reloaded_true_ap"),
            ("[AS] Standard", "accsaber_reloaded_standard_ap"),
            ("[AS] Tech",     "accsaber_reloaded_tech_ap"),
        ):
            _v_a = getattr(snap_a, _attr)
            _v_b = getattr(snap_b, _attr)
            self._set_row(self.table_acc, row_acc, _lbl,
                          trunc(_v_a, 2) if _v_a is not None else None,
                          trunc(_v_b, 2) if _v_b is not None else None)
            row_acc += 1
        _set_group_label(_grp_start, 4, "AP")
        _grp_start = row_acc
        for _lbl, _r_attr, _rc_attr in (
            ("[AS] Overall",  "accsaber_reloaded_overall_rank",  "accsaber_reloaded_overall_rank_country"),
            ("[AS] True",     "accsaber_reloaded_true_rank",     "accsaber_reloaded_true_rank_country"),
            ("[AS] Standard", "accsaber_reloaded_standard_rank", "accsaber_reloaded_standard_rank_country"),
            ("[AS] Tech",     "accsaber_reloaded_tech_rank",     "accsaber_reloaded_tech_rank_country"),
        ):
            row_acc = _set_combined_rank_row(
                row_acc, _lbl,
                getattr(snap_a, _r_attr), snap_a.scoresaber_country, getattr(snap_a, _rc_attr),
                getattr(snap_b, _r_attr), snap_b.scoresaber_country, getattr(snap_b, _rc_attr),
                _tbl=self.table_acc,
            )
        _set_group_label(_grp_start, 4, "Rank")
        _grp_start = row_acc
        for _lbl, _attr, _cat in (
            ("[AS] Overall",  "accsaber_reloaded_overall_ranked_plays",  "overall"),
            ("[AS] True",     "accsaber_reloaded_true_ranked_plays",     "true"),
            ("[AS] Standard", "accsaber_reloaded_standard_ranked_plays", "standard"),
            ("[AS] Tech",     "accsaber_reloaded_tech_ranked_plays",     "tech"),
        ):
            _pc_a = getattr(snap_a, _attr)
            _pc_b = getattr(snap_b, _attr)
            _rl_total_a = _rl_totals_a.get(_cat)
            _rl_total_b = _rl_totals_b.get(_cat)
            self._set_row(self.table_acc, row_acc, _lbl, _play_fmt(_pc_a, _rl_total_a), _play_fmt(_pc_b, _rl_total_b))
            _set_play_bar(row_acc, _pc_a, _pc_b, _rl_total_a, _rl_total_b, _cat)
            row_acc += 1
        _set_group_label(_grp_start, 4, "Play Count")
        _grp_start = row_acc
        for _lbl, _attr, _cat in (
            ("[AS] Overall",  "accsaber_reloaded_overall_avg_acc",  "overall"),
            ("[AS] True",     "accsaber_reloaded_true_avg_acc",     "true"),
            ("[AS] Standard", "accsaber_reloaded_standard_avg_acc", "standard"),
            ("[AS] Tech",     "accsaber_reloaded_tech_avg_acc",     "tech"),
        ):
            _v_a = getattr(snap_a, _attr)
            _v_b = getattr(snap_b, _attr)
            self._set_row(self.table_acc, row_acc, _lbl,
                          (trunc(_v_a, 2), f"{fmt(_v_a, 2)}%") if _v_a is not None else None,
                          (trunc(_v_b, 2), f"{fmt(_v_b, 2)}%") if _v_b is not None else None)
            _set_avg_acc_bar(row_acc, _v_a, _v_b, _cat)
            row_acc += 1
        _set_group_label(_grp_start, 4, "Avg Acc")
        _grp_start = row_acc
        for _lbl, _attr, _cat in (
            ("[AS] Overall",  "accsaber_reloaded_overall_skill_level",  "overall"),
            ("[AS] True",     "accsaber_reloaded_true_skill_level",     "true"),
            ("[AS] Standard", "accsaber_reloaded_standard_skill_level", "standard"),
            ("[AS] Tech",     "accsaber_reloaded_tech_skill_level",     "tech"),
        ):
            _v_a = getattr(snap_a, _attr)
            _v_b = getattr(snap_b, _attr)
            self._set_row(self.table_acc, row_acc, _lbl,
                          (trunc(_v_a, 2), f"{fmt(_v_a, 2)}") if _v_a is not None else None,
                          (trunc(_v_b, 2), f"{fmt(_v_b, 2)}") if _v_b is not None else None)
            _set_skill_bar(row_acc, _v_a, _v_b, _cat)
            row_acc += 1
        _set_group_label(_grp_start, 4, "Skill Level")

        # AccSaber 比較グリッドのヘッダを更新
        self.acc_cmp_table.setHorizontalHeaderLabels([
            "", "A AP", "B AP", "\u0394AP",
            "A Rank", "B Rank", "\u0394Rank",
            "A Plays", "B Plays", "\u0394Plays",
            "A Avg Acc", "B Avg Acc", "\u0394Avg Acc",
            "A Skill", "B Skill", "\u0394Skill",
        ])

        _label_bg = QColor(label_cell_color())
        _label_fg = QColor(label_cell_text_color())

        def _fill_acc_cmp_table(icon: QIcon, rows_a: list, rows_b: list) -> None:
            """AccSaber比較グリッドに A/B データを設定する。

            rows_a/b: list of (cat_name, ap, rank_global, rank_country, country_code,
                                plays, plays_total, avg_acc, skill_level, cat_key)
            """
            h_item = self.acc_cmp_table.horizontalHeaderItem(0)
            if h_item is None:
                h_item = QTableWidgetItem("")
                self.acc_cmp_table.setHorizontalHeaderItem(0, h_item)
            h_item.setText("")
            h_item.setIcon(icon)

            for row, (row_a, row_b) in enumerate(zip(rows_a, rows_b)):
                cat_name = row_a[0]
                ap_a, rank_g_a, rank_c_a, country_a, plays_a, plays_total_a, avg_acc_a, skill_a, cat_key_a = row_a[1:]
                ap_b, rank_g_b, rank_c_b, country_b, plays_b, plays_total_b, avg_acc_b, skill_b, _cat_key_b = row_b[1:]

                # col 0: カテゴリ名（ラベル色）
                item_cat = QTableWidgetItem(cat_name)
                item_cat.setBackground(_label_bg)
                item_cat.setForeground(_label_fg)
                item_cat.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                self.acc_cmp_table.setItem(row, 0, item_cat)

                # col 1/2/3: A AP / B AP / ΔAP
                def _ap_item(ap):
                    it = QTableWidgetItem(f"{fmt(ap, 2, comma=True)}" if ap is not None else "")
                    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    return it
                self.acc_cmp_table.setItem(row, 1, _ap_item(ap_a))
                self.acc_cmp_table.setItem(row, 2, _ap_item(ap_b))
                delta_ap_item = QTableWidgetItem("")
                delta_ap_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if ap_a is not None and ap_b is not None:
                    d = trunc(ap_b, 2) - trunc(ap_a, 2)
                    delta_ap_item.setText(f"{fmt(d, 2, sign=True)}")
                    if d > 0:
                        delta_ap_item.setBackground(diff_positive_bg())
                    elif d < 0:
                        delta_ap_item.setBackground(diff_negative_bg())
                    else:
                        delta_ap_item.setBackground(diff_neutral_bg())
                    delta_ap_item.setForeground(diff_text_color())
                self.acc_cmp_table.setItem(row, 3, delta_ap_item)

                # col 4/5/6: A Rank / B Rank / ΔRank
                def _rank_text(rank_g, rank_c, country):
                    if rank_g is None:
                        return ""
                    t = f"{rank_g:,}"
                    if rank_c is not None:
                        flag = _country_flag(country)
                        if flag:
                            t += f" ({flag} {rank_c:,})"
                        elif country:
                            t += f" ({country} {rank_c:,})"
                        else:
                            t += f" ({rank_c:,})"
                    return t
                item_ra = QTableWidgetItem(_rank_text(rank_g_a, rank_c_a, country_a))
                item_ra.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.acc_cmp_table.setItem(row, 4, item_ra)
                item_rb = QTableWidgetItem(_rank_text(rank_g_b, rank_c_b, country_b))
                item_rb.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.acc_cmp_table.setItem(row, 5, item_rb)
                delta_rank_item = QTableWidgetItem("")
                delta_rank_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if rank_g_a is not None and rank_g_b is not None:
                    dr = rank_g_a - rank_g_b  # rank は小さいほど良いので逆向き
                    diff_text = f"{dr:+,}"
                    # 国コードが同じ場合に国別ランク差分を追加
                    if (
                        isinstance(rank_c_a, (int, float))
                        and isinstance(rank_c_b, (int, float))
                        and country_a
                        and country_b
                        and str(country_a).upper() == str(country_b).upper()
                    ):
                        diff_country = rank_c_a - rank_c_b
                        flag = _country_flag(str(country_a))
                        if flag:
                            diff_text += f" ({flag}{diff_country:+,d})"
                        else:
                            diff_text += f" ({country_a}{diff_country:+,d})"
                    delta_rank_item.setText(diff_text)
                    if dr > 0:
                        delta_rank_item.setBackground(diff_positive_bg())
                    elif dr < 0:
                        delta_rank_item.setBackground(diff_negative_bg())
                    else:
                        delta_rank_item.setBackground(diff_neutral_bg())
                    delta_rank_item.setForeground(diff_text_color())
                self.acc_cmp_table.setItem(row, 6, delta_rank_item)

                # col 7/8/9: A Play Count / B Play Count / ΔPlay Count（バー付き）
                def _play_item(plays, plays_total, cat_key):
                    if plays is None:
                        return QTableWidgetItem("")
                    play_text = f"{plays:,}/{plays_total:,}" if plays_total else f"{plays:,}"
                    it = QTableWidgetItem(play_text)
                    it.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                    if plays_total and plays_total > 0:
                        color = ACC_PLAY_COLORS.get(cat_key, QColor(128, 128, 128, 160))
                        it.setData(Qt.ItemDataRole.UserRole, min(1.0, plays / plays_total))
                        it.setData(Qt.ItemDataRole.UserRole + 1, color)
                    return it
                self.acc_cmp_table.setItem(row, 7, _play_item(plays_a, plays_total_a, cat_key_a))
                self.acc_cmp_table.setItem(row, 8, _play_item(plays_b, plays_total_b, cat_key_a))
                delta_play_item = QTableWidgetItem("")
                delta_play_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if plays_a is not None and plays_b is not None:
                    dp = plays_b - plays_a
                    delta_play_item.setText(f"{dp:+,}")
                    if dp > 0:
                        delta_play_item.setBackground(diff_positive_bg())
                    elif dp < 0:
                        delta_play_item.setBackground(diff_negative_bg())
                    else:
                        delta_play_item.setBackground(diff_neutral_bg())
                    delta_play_item.setForeground(diff_text_color())
                self.acc_cmp_table.setItem(row, 9, delta_play_item)

                # col 10/11/12: A Avg Acc / B Avg Acc / ΔAvg Acc（パーセンテージバー）
                def _acc_item(avg_acc):
                    if avg_acc is not None:
                        it = QTableWidgetItem(f"{fmt(avg_acc, 2)}%")
                        it.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                        it.setData(Qt.ItemDataRole.UserRole, avg_acc)
                        return it
                    return QTableWidgetItem("")
                self.acc_cmp_table.setItem(row, 10, _acc_item(avg_acc_a))
                self.acc_cmp_table.setItem(row, 11, _acc_item(avg_acc_b))
                delta_acc_item = QTableWidgetItem("")
                delta_acc_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if avg_acc_a is not None and avg_acc_b is not None:
                    da = trunc(avg_acc_b, 2) - trunc(avg_acc_a, 2)
                    delta_acc_item.setText(f"{fmt(da, 2, sign=True)}%")
                    if da > 0:
                        delta_acc_item.setBackground(diff_positive_bg())
                    elif da < 0:
                        delta_acc_item.setBackground(diff_negative_bg())
                    else:
                        delta_acc_item.setBackground(diff_neutral_bg())
                    delta_acc_item.setForeground(diff_text_color())
                self.acc_cmp_table.setItem(row, 12, delta_acc_item)

                # col 13/14/15: A Skill / B Skill / ΔSkill（Play Count と同じカテゴリ色バー、MAX 100）
                _skill_color = ACC_PLAY_COLORS.get(cat_key_a, QColor(128, 128, 128, 160))
                def _skill_item(skill):
                    if skill is None:
                        return QTableWidgetItem("")
                    it = QTableWidgetItem(f"{fmt(skill, 2)}")
                    it.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                    it.setData(Qt.ItemDataRole.UserRole, max(0.0, min(1.0, skill / 100.0)))
                    it.setData(Qt.ItemDataRole.UserRole + 1, _skill_color)
                    return it
                self.acc_cmp_table.setItem(row, 13, _skill_item(skill_a))
                self.acc_cmp_table.setItem(row, 14, _skill_item(skill_b))
                delta_skill_item = QTableWidgetItem("")
                delta_skill_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if skill_a is not None and skill_b is not None:
                    ds = trunc(skill_b, 2) - trunc(skill_a, 2)
                    delta_skill_item.setText(f"{fmt(ds, 2, sign=True)}")
                    if ds > 0:
                        delta_skill_item.setBackground(diff_positive_bg())
                    elif ds < 0:
                        delta_skill_item.setBackground(diff_negative_bg())
                    else:
                        delta_skill_item.setBackground(diff_neutral_bg())
                    delta_skill_item.setForeground(diff_text_color())
                self.acc_cmp_table.setItem(row, 15, delta_skill_item)

        # AccSaber: グリッドテーブルにデータを設定
        _rl_rows_a = [
            ("Overall",  snap_a.accsaber_reloaded_overall_ap,   snap_a.accsaber_reloaded_overall_rank,   snap_a.accsaber_reloaded_overall_rank_country,   (snap_a.scoresaber_country or snap_a.beatleader_country), snap_a.accsaber_reloaded_overall_ranked_plays,  _rl_totals_a.get("overall"),  snap_a.accsaber_reloaded_overall_avg_acc,   snap_a.accsaber_reloaded_overall_skill_level,  "overall"),
            ("True",     snap_a.accsaber_reloaded_true_ap,      snap_a.accsaber_reloaded_true_rank,       snap_a.accsaber_reloaded_true_rank_country,      (snap_a.scoresaber_country or snap_a.beatleader_country), snap_a.accsaber_reloaded_true_ranked_plays,     _rl_totals_a.get("true"),     snap_a.accsaber_reloaded_true_avg_acc,      snap_a.accsaber_reloaded_true_skill_level,     "true"),
            ("Standard", snap_a.accsaber_reloaded_standard_ap,  snap_a.accsaber_reloaded_standard_rank,   snap_a.accsaber_reloaded_standard_rank_country,  (snap_a.scoresaber_country or snap_a.beatleader_country), snap_a.accsaber_reloaded_standard_ranked_plays, _rl_totals_a.get("standard"), snap_a.accsaber_reloaded_standard_avg_acc,  snap_a.accsaber_reloaded_standard_skill_level, "standard"),
            ("Tech",     snap_a.accsaber_reloaded_tech_ap,      snap_a.accsaber_reloaded_tech_rank,       snap_a.accsaber_reloaded_tech_rank_country,      (snap_a.scoresaber_country or snap_a.beatleader_country), snap_a.accsaber_reloaded_tech_ranked_plays,     _rl_totals_a.get("tech"),     snap_a.accsaber_reloaded_tech_avg_acc,      snap_a.accsaber_reloaded_tech_skill_level,     "tech"),
        ]
        _rl_rows_b = [
            ("Overall",  snap_b.accsaber_reloaded_overall_ap,   snap_b.accsaber_reloaded_overall_rank,   snap_b.accsaber_reloaded_overall_rank_country,   (snap_b.scoresaber_country or snap_b.beatleader_country), snap_b.accsaber_reloaded_overall_ranked_plays,  _rl_totals_b.get("overall"),  snap_b.accsaber_reloaded_overall_avg_acc,   snap_b.accsaber_reloaded_overall_skill_level,  "overall"),
            ("True",     snap_b.accsaber_reloaded_true_ap,      snap_b.accsaber_reloaded_true_rank,       snap_b.accsaber_reloaded_true_rank_country,      (snap_b.scoresaber_country or snap_b.beatleader_country), snap_b.accsaber_reloaded_true_ranked_plays,     _rl_totals_b.get("true"),     snap_b.accsaber_reloaded_true_avg_acc,      snap_b.accsaber_reloaded_true_skill_level,     "true"),
            ("Standard", snap_b.accsaber_reloaded_standard_ap,  snap_b.accsaber_reloaded_standard_rank,   snap_b.accsaber_reloaded_standard_rank_country,  (snap_b.scoresaber_country or snap_b.beatleader_country), snap_b.accsaber_reloaded_standard_ranked_plays, _rl_totals_b.get("standard"), snap_b.accsaber_reloaded_standard_avg_acc,  snap_b.accsaber_reloaded_standard_skill_level, "standard"),
            ("Tech",     snap_b.accsaber_reloaded_tech_ap,      snap_b.accsaber_reloaded_tech_rank,       snap_b.accsaber_reloaded_tech_rank_country,      (snap_b.scoresaber_country or snap_b.beatleader_country), snap_b.accsaber_reloaded_tech_ranked_plays,     _rl_totals_b.get("tech"),     snap_b.accsaber_reloaded_tech_avg_acc,      snap_b.accsaber_reloaded_tech_skill_level,     "tech"),
        ]
        _fill_acc_cmp_table(self._icon_accsaber, _rl_rows_a, _rl_rows_b)
        from .accsaber_status import status_text, tooltip_errors
        # 見出しの取得状況も表示中の言語に合わせる（メイン画面と同じ）
        _english = ui_text("en", "ja") == "en"
        status = "A: " + status_text(snap_a, english=_english) + " ／ B: " + status_text(snap_b, english=_english)
        self._acc_metric_title_label.setText(self._acc_metric_title_label.text() + " ／ " + status)
        self._acc_cmp_title_label.setText(self._acc_cmp_title_label.text() + " ／ " + status)
        details_en = "\n".join([
            f"A: {status_text(snap_a, english=True)} / B: {status_text(snap_b, english=True)}",
            *tooltip_errors(snap_a, english=True), *tooltip_errors(snap_b, english=True),
        ])
        details_ja = "\n".join([status, *tooltip_errors(snap_a), *tooltip_errors(snap_b)])
        for label in (self._acc_metric_title_label, self._acc_cmp_title_label):
            set_tooltip(label, details_en, details_ja)


        # ----- 右側テーブル: ScoreSaber / BeatLeader の総クリア＋★別 -----
        # スナップショットに保存されている★別統計を利用する
        bl_stats_a = snap_a.beatleader_star_stats or []
        bl_stats_b = snap_b.beatleader_star_stats or []

        def _clear_total_value_and_text(stats):
            """総クリア数を数値＋表示文字列のタプルで返す。"""

            if not stats:
                return None
            total_maps = sum(s.map_count for s in stats)
            total_clears = sum(s.clear_count for s in stats)
            if total_maps <= 0:
                text = f"{total_clears} (0.0%)"
            else:
                rate = total_clears / total_maps * 100.0
                text = f"{total_clears} ({fmt(rate, 1)}%)"
            return total_clears, text

        ss_clear_total_a = _clear_total_value_and_text(ss_stats_a)
        ss_clear_total_b = _clear_total_value_and_text(ss_stats_b)
        bl_clear_total_a = _clear_total_value_and_text(bl_stats_a)
        bl_clear_total_b = _clear_total_value_and_text(bl_stats_b)

        def _clear_star_value_and_text(stats, star: int):
            """指定★帯のクリア数を数値＋表示文字列のタプルで返す。"""

            for s in stats:
                if getattr(s, "star", None) == star:
                    maps = s.map_count
                    clears = s.clear_count
                    if maps <= 0:
                        text = f"{clears:,} (0.0%)"
                    else:
                        rate = clears / maps * 100.0
                        text = f"{clears:,} ({fmt(rate, 1)}%)"
                    return clears, text
            return None

        def _avg_acc_star_value_and_text(stats, star: int):
            """指定★帯の平均精度(%)を数値＋表示文字列のタプルで返す。

            stats が空でなければ（=このスナップはデータ取得済み）、
            ★エントリが存在しない or average_acc が None の場合は (0, "0.00") を返す。
            stats が空の場合のみ None（データ未取得）を返す。
            """

            for s in stats:
                if getattr(s, "star", None) == star:
                    avg = getattr(s, "average_acc", None)
                    return (trunc(avg, 2), f"{fmt(avg, 2)}") if avg is not None else (0, "0.00")
            return (0, "0.00") if stats else None

        def _avg_acc_left_star_value_and_text(stats, star: int):
            """指定★帯の左手平均精度(%)を数値＋表示文字列のタプルで返す（BL専用）。"""

            for s in stats:
                if getattr(s, "star", None) == star:
                    val = getattr(s, "avg_acc_left", None)
                    if val is None:
                        return None
                    return trunc(val, 2), f"{fmt(val, 2)}"
            return None

        def _avg_acc_right_star_value_and_text(stats, star: int):
            """指定★帯の右手平均精度(%)を数値＋表示文字列のタプルで返す（BL専用）。"""

            for s in stats:
                if getattr(s, "star", None) == star:
                    val = getattr(s, "avg_acc_right", None)
                    if val is None:
                        return None
                    return trunc(val, 2), f"{fmt(val, 2)}"
            return None

        def _fc_star_value_and_text(stats, star: int):
            """指定★帯のFC数を数値＋表示文字列のタプルで返す。"""

            for s in stats:
                if getattr(s, "star", None) == star:
                    fc = getattr(s, "fc_count", None)
                    if fc is None:
                        return None  # 未集計
                    # FC 率の分母はメイン画面の FC Rate と同じ「クリア数」
                    clears = s.clear_count
                    if clears <= 0:
                        text = f"{fc:,} (0.0%)"
                    else:
                        rate = fc / clears * 100.0
                        text = f"{fc:,} ({fmt(rate, 1)}%)"
                    return fc, text
            return None

        def _fc_total_value_and_text(stats):
            """全★帯合計FCを数値＋表示文字列のタプルで返す。"""

            if not stats:
                return None
            if all(getattr(s, "fc_count", None) is None for s in stats):
                return None  # 未集計
            # FC 率の分母はメイン画面の FC Rate と同じ「クリア数」
            total_clears = sum(s.clear_count for s in stats)
            total_fc = sum(getattr(s, "fc_count", None) or 0 for s in stats)
            if total_clears <= 0:
                text = f"{total_fc:,} (0.0%)"
            else:
                rate = total_fc / total_clears * 100.0
                text = f"{total_fc:,} ({fmt(rate, 1)}%)"
            return total_fc, text

        def _avg_acc_total_value_and_text(avg_acc: Optional[float]):
            """全体の平均精度(%)を数値＋表示文字列のタプルで返す。"""

            if avg_acc is None:
                return None
            return trunc(avg_acc, 2), f"{fmt(avg_acc, 2)}"

        def _pp_star_value_and_text(stats, star: int):
            """指定★帯の pp_contribution を数値＋表示文字列のタプルで返す。

            fc_count が設定済みのエントリがある（新フォーマット = PP 集計済み）場合に限り、
            ★エントリなし or pp_contribution が None → (0, "0") を返す。
            旧フォーマット（fc_count がすべて None）なら None を返す。
            """

            new_fmt = any(getattr(s, "fc_count", None) is not None for s in stats)
            for s in stats:
                if getattr(s, "star", None) == star:
                    pp = getattr(s, "pp_contribution", None)
                    if pp is None:
                        return (0, "0") if new_fmt else None
                    return trunc(pp, 0), f"{fmt(pp, 0, comma=True)}"
            return (0, "0") if new_fmt else None

        def _pp_total_value_and_text(stats):
            """全★帯合計 pp_contribution を数値＋表示文字列のタプルで返す。"""

            if not stats:
                return None
            vals = [getattr(s, "pp_contribution", None) for s in stats]
            if all(v is None for v in vals):
                return None
            total_pp = sum(v for v in vals if v is not None)
            return trunc(total_pp, 0), f"{fmt(total_pp, 0, comma=True)}"

        def _pp_solo_star_value_and_text(stats, star: int):
            """指定★帯の pp_solo を数値＋表示文字列のタプルで返す。

            fc_count が設定済みのエントリがある（新フォーマット = PP 集計済み）場合に限り、
            ★エントリなし or pp_solo が None → (0, "0") を返す。
            旧フォーマット（fc_count がすべて None）なら None を返す。
            """

            new_fmt = any(getattr(s, "fc_count", None) is not None for s in stats)
            for s in stats:
                if getattr(s, "star", None) == star:
                    pp = getattr(s, "pp_solo", None)
                    if pp is None:
                        return (0, "0") if new_fmt else None
                    return trunc(pp, 0), f"{fmt(pp, 0, comma=True)}"
            return (0, "0") if new_fmt else None

        def _pp_solo_total_value_and_text(stats):
            """全★帯合計 pp_solo を数値＋表示文字列のタプルで返す。"""

            if not stats:
                return None
            vals = [getattr(s, "pp_solo", None) for s in stats]
            if all(v is None for v in vals):
                return None
            total_pp = sum(v for v in vals if v is not None)
            return trunc(total_pp, 0), f"{fmt(total_pp, 0, comma=True)}"

        def _normalize_pair(value_and_text):
            """(value, text) または None を (numeric, text) 形式に正規化する。"""

            if value_and_text is None:
                return None, ""
            numeric, text = value_and_text
            return numeric, "" if text is None else str(text)

        def _set_star_row(  # type: ignore[name-defined]
            table: QTableWidget,
            row: int,
            label: str,
            clear_a, clear_b,
            avg_a, avg_b,
            avg_left_a=None, avg_left_b=None,
            avg_right_a=None, avg_right_b=None,
            fc_a=None, fc_b=None,
            pp_a=None, pp_b=None,
            pp_solo_a=None, pp_solo_b=None,
        ) -> None:
            """★別テーブルの 1 行分 (Clear + AvgAcc [+ FC [+ PP [+ Solo PP]]]) を設定する。

            avg_left_a/b, avg_right_a/b を渡すと ΔAcc セルに L/R 差分を付加する。
            fc_a/b を渡すと列 7-9 に FC 数と差分を設定する。
            pp_a/b を渡すと列 10-12 に PP 値と差分を設定する。
            pp_solo_a/b を渡すと列 13-15 に Solo PP 値と差分を設定する。
            """

            while table.rowCount() <= row:
                table.insertRow(table.rowCount())

            star_item = QTableWidgetItem(label)
            star_item.setBackground(label_cell_color())
            star_item.setForeground(label_cell_text_color())
            # 右寄せ
            star_item.setTextAlignment(Qt.AlignmentFlag.AlignRight)
            table.setItem(row, 0, star_item)

            a_clear_val, a_clear_text = _normalize_pair(clear_a)
            b_clear_val, b_clear_text = _normalize_pair(clear_b)

            # Clear 数
            table.setItem(row, 1, QTableWidgetItem(a_clear_text))
            table.setItem(row, 2, QTableWidgetItem(b_clear_text))

            # Clear 差分
            diff_clear_item = QTableWidgetItem("")
            diff_clear_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if isinstance(a_clear_val, (int, float)) and isinstance(b_clear_val, (int, float)):
                diff = b_clear_val - a_clear_val
                if isinstance(a_clear_val, float) or isinstance(b_clear_val, float):
                    diff_clear_item.setText(f"{fmt(diff, 2, sign=True)}")
                else:
                    diff_clear_item.setText(f"{diff:+d}")

                if diff > 0:
                    color = diff_positive_bg()
                elif diff < 0:
                    color = diff_negative_bg()
                else:
                    color = diff_neutral_bg()
                diff_clear_item.setBackground(color)
                diff_clear_item.setForeground(diff_text_color())
            elif a_clear_val is not None or b_clear_val is not None:
                diff_clear_item.setText("-")

            table.setItem(row, 3, diff_clear_item)

            # FC 列 (新配置: 列4-6)
            if fc_a is not None or fc_b is not None:
                a_fc_val, a_fc_text = _normalize_pair(fc_a) if fc_a is not None else (None, "")
                b_fc_val, b_fc_text = _normalize_pair(fc_b) if fc_b is not None else (None, "")
                table.setItem(row, 4, QTableWidgetItem(a_fc_text))
                table.setItem(row, 5, QTableWidgetItem(b_fc_text))

                diff_fc_item = QTableWidgetItem("")
                diff_fc_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if isinstance(a_fc_val, (int, float)) and isinstance(b_fc_val, (int, float)):
                    fc_diff = int(b_fc_val) - int(a_fc_val)
                    diff_fc_item.setText(f"{fc_diff:+d}")
                    if fc_diff > 0:
                        diff_fc_item.setBackground(diff_positive_bg())
                    elif fc_diff < 0:
                        diff_fc_item.setBackground(diff_negative_bg())
                    else:
                        diff_fc_item.setBackground(diff_neutral_bg())
                    diff_fc_item.setForeground(diff_text_color())
                elif a_fc_val is not None or b_fc_val is not None:
                    diff_fc_item.setText("-")
                table.setItem(row, 6, diff_fc_item)

            # AvgAcc (新配置: 列7-9)
            # AvgAcc: 両方 None なら FC 同様にセルを設定しない（空白）
            if avg_a is not None or avg_b is not None:
                a_avg_val, a_avg_text = _normalize_pair(avg_a) if avg_a is not None else (None, "")
                b_avg_val, b_avg_text = _normalize_pair(avg_b) if avg_b is not None else (None, "")
                a_avg_display = (a_avg_text + "%") if isinstance(a_avg_val, (int, float)) else ""
                b_avg_display = (b_avg_text + "%") if isinstance(b_avg_val, (int, float)) else ""
                table.setItem(row, 7, QTableWidgetItem(a_avg_display))
                table.setItem(row, 8, QTableWidgetItem(b_avg_display))

                # ΔAcc (L/R 差分を付加する場合は括弧内に表示)
                diff_acc_item = QTableWidgetItem("")
                diff_acc_item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                if isinstance(a_avg_val, (int, float)) and isinstance(b_avg_val, (int, float)):
                    diff = b_avg_val - a_avg_val
                    diff_text = f"{fmt(diff, 2, sign=True)}%"

                    # L/R が渡されている場合は括弧内に付加する
                    a_left_val, _ = _normalize_pair(avg_left_a)
                    b_left_val, _ = _normalize_pair(avg_left_b)
                    a_right_val, _ = _normalize_pair(avg_right_a)
                    b_right_val, _ = _normalize_pair(avg_right_b)
                    if (
                        isinstance(a_left_val, (int, float)) and isinstance(b_left_val, (int, float))
                        and isinstance(a_right_val, (int, float)) and isinstance(b_right_val, (int, float))
                    ):
                        # 両方に L/R データがある場合だけ差分を表示（片方が無いのに 0 として引くと、ありえない差になる）
                        ld = b_left_val - a_left_val
                        rd = b_right_val - a_right_val
                        diff_text += f"({fmt(ld, 2, sign=True)}/{fmt(rd, 2, sign=True)})"

                    if table is self.bl_star_table:
                        compact = f"{fmt(diff, 2, sign=True)}%"
                        diff_acc_item.setData(Qt.ItemDataRole.UserRole, (compact, diff_text))
                        diff_acc_item.setToolTip(diff_text)
                        diff_acc_item.setText(diff_text if self._bl_acc_show_lr else compact)
                    else:
                        diff_acc_item.setText(diff_text)
                    if diff > 0:
                        color = diff_positive_bg()
                    elif diff < 0:
                        color = diff_negative_bg()
                    else:
                        color = diff_neutral_bg()
                    diff_acc_item.setBackground(color)
                    diff_acc_item.setForeground(diff_text_color())
                elif a_avg_val is not None or b_avg_val is not None:
                    diff_acc_item.setText("-")

                table.setItem(row, 9, diff_acc_item)

            # ★列(繰り返し) 刔10 - star_item と同じ内容
            star_repeat = QTableWidgetItem(label)
            star_repeat.setBackground(label_cell_color())
            star_repeat.setForeground(label_cell_text_color())
            star_repeat.setTextAlignment(Qt.AlignmentFlag.AlignRight)
            table.setItem(row, 10, star_repeat)

            # PP 列 (新配置: 刔11-13) — 両方 None なら FC 同様に空白
            if pp_a is not None or pp_b is not None:
                a_pp_val, a_pp_text = _normalize_pair(pp_a) if pp_a is not None else (None, "")
                b_pp_val, b_pp_text = _normalize_pair(pp_b) if pp_b is not None else (None, "")
                table.setItem(row, 11, QTableWidgetItem(a_pp_text))
                table.setItem(row, 12, QTableWidgetItem(b_pp_text))

                diff_pp_item = QTableWidgetItem("")
                diff_pp_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if isinstance(a_pp_val, (int, float)) and isinstance(b_pp_val, (int, float)):
                    pp_diff = b_pp_val - a_pp_val
                    diff_pp_item.setText(f"{fmt(pp_diff, 0, sign=True)}")
                    if pp_diff > 0:
                        diff_pp_item.setBackground(diff_positive_bg())
                    elif pp_diff < 0:
                        diff_pp_item.setBackground(diff_negative_bg())
                    else:
                        diff_pp_item.setBackground(diff_neutral_bg())
                    diff_pp_item.setForeground(diff_text_color())
                elif a_pp_val is not None or b_pp_val is not None:
                    diff_pp_item.setText("-")
                table.setItem(row, 13, diff_pp_item)

            # Solo PP 列 (新配置: 刔14-16) — 両方 None なら FC 同様に空白
            if pp_solo_a is not None or pp_solo_b is not None:
                a_sp_val, a_sp_text = _normalize_pair(pp_solo_a) if pp_solo_a is not None else (None, "")
                b_sp_val, b_sp_text = _normalize_pair(pp_solo_b) if pp_solo_b is not None else (None, "")
                _a_sp_item = QTableWidgetItem(a_sp_text)
                _a_sp_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                table.setItem(row, 14, _a_sp_item)
                _b_sp_item = QTableWidgetItem(b_sp_text)
                _b_sp_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                table.setItem(row, 15, _b_sp_item)

                diff_sp_item = QTableWidgetItem("")
                diff_sp_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if isinstance(a_sp_val, (int, float)) and isinstance(b_sp_val, (int, float)):
                    sp_diff = b_sp_val - a_sp_val
                    diff_sp_item.setText(f"{fmt(sp_diff, 0, sign=True)}")
                    if sp_diff > 0:
                        diff_sp_item.setBackground(diff_positive_bg())
                    elif sp_diff < 0:
                        diff_sp_item.setBackground(diff_negative_bg())
                    else:
                        diff_sp_item.setBackground(diff_neutral_bg())
                    diff_sp_item.setForeground(diff_text_color())
                elif a_sp_val is not None or b_sp_val is not None:
                    diff_sp_item.setText("-")
                table.setItem(row, 16, diff_sp_item)

        # ScoreSaber 側テーブル
        stars_ss = sorted({s.star for s in ss_stats_a} | {s.star for s in ss_stats_b})
        # ScoreSaber は現在★15が存在しないので、★0〜14 までに限定
        # （PPv3 は★の付け方が異なるので限定しない）
        if mode_a == mode_b == ss_realm.PPV2:
            stars_ss = [star for star in stars_ss if star <= 14]

        row_ss = 0
        for star in stars_ss:
            ss_a_clear = _clear_star_value_and_text(ss_stats_a, star)
            ss_b_clear = _clear_star_value_and_text(ss_stats_b, star)
            ss_a_avg = _avg_acc_star_value_and_text(ss_stats_a, star)
            ss_b_avg = _avg_acc_star_value_and_text(ss_stats_b, star)
            ss_a_fc = _fc_star_value_and_text(ss_stats_a, star)
            ss_b_fc = _fc_star_value_and_text(ss_stats_b, star)
            ss_a_pp = _pp_star_value_and_text(ss_stats_a, star)
            ss_b_pp = _pp_star_value_and_text(ss_stats_b, star)
            ss_a_sp = _pp_solo_star_value_and_text(ss_stats_a, star)
            ss_b_sp = _pp_solo_star_value_and_text(ss_stats_b, star)
            _set_star_row(self.ss_star_table, row_ss, str(star), ss_a_clear, ss_b_clear, ss_a_avg, ss_b_avg, fc_a=ss_a_fc, fc_b=ss_b_fc, pp_a=ss_a_pp, pp_b=ss_b_pp, pp_solo_a=ss_a_sp, pp_solo_b=ss_b_sp)
            row_ss += 1

        # Total は一番下に表示
        if ss_clear_total_a is not None or ss_clear_total_b is not None:
            ss_avg_total_a = _avg_acc_total_value_and_text(ss_acc_a)
            ss_avg_total_b = _avg_acc_total_value_and_text(ss_acc_b)
            ss_fc_total_a = _fc_total_value_and_text(ss_stats_a)
            ss_fc_total_b = _fc_total_value_and_text(ss_stats_b)
            ss_pp_total_a = _pp_total_value_and_text(ss_stats_a)
            ss_pp_total_b = _pp_total_value_and_text(ss_stats_b)
            ss_sp_total_a = _pp_solo_total_value_and_text(ss_stats_a)
            ss_sp_total_b = _pp_solo_total_value_and_text(ss_stats_b)
            _set_star_row(self.ss_star_table, row_ss, "Total", ss_clear_total_a, ss_clear_total_b, ss_avg_total_a, ss_avg_total_b, fc_a=ss_fc_total_a, fc_b=ss_fc_total_b, pp_a=ss_pp_total_a, pp_b=ss_pp_total_b, pp_solo_a=ss_sp_total_a, pp_solo_b=ss_sp_total_b)
        elif self._pp_mode == ss_realm.PPV3:
            _set_star_row(self.ss_star_table, 0, "Total", None, None, None, None)
        for _row in range(self.ss_star_table.rowCount()):
            _mark_missing(self.ss_star_table, _row, [c for c in range(1, 17) if c != 10])

        # BeatLeader 側テーブル
        stars_bl = sorted({s.star for s in bl_stats_a} | {s.star for s in bl_stats_b})

        row_bl = 0
        for star in stars_bl:
            bl_a_clear = _clear_star_value_and_text(bl_stats_a, star)
            bl_b_clear = _clear_star_value_and_text(bl_stats_b, star)
            bl_a_avg = _avg_acc_star_value_and_text(bl_stats_a, star)
            bl_b_avg = _avg_acc_star_value_and_text(bl_stats_b, star)
            bl_a_left = _avg_acc_left_star_value_and_text(bl_stats_a, star)
            bl_b_left = _avg_acc_left_star_value_and_text(bl_stats_b, star)
            bl_a_right = _avg_acc_right_star_value_and_text(bl_stats_a, star)
            bl_b_right = _avg_acc_right_star_value_and_text(bl_stats_b, star)
            bl_a_fc = _fc_star_value_and_text(bl_stats_a, star)
            bl_b_fc = _fc_star_value_and_text(bl_stats_b, star)
            bl_a_pp = _pp_star_value_and_text(bl_stats_a, star)
            bl_b_pp = _pp_star_value_and_text(bl_stats_b, star)
            bl_a_sp = _pp_solo_star_value_and_text(bl_stats_a, star)
            bl_b_sp = _pp_solo_star_value_and_text(bl_stats_b, star)
            _set_star_row(
                self.bl_star_table, row_bl, str(star),
                bl_a_clear, bl_b_clear, bl_a_avg, bl_b_avg,
                avg_left_a=bl_a_left, avg_left_b=bl_b_left,
                avg_right_a=bl_a_right, avg_right_b=bl_b_right,
                fc_a=bl_a_fc, fc_b=bl_b_fc,
                pp_a=bl_a_pp, pp_b=bl_b_pp,
                pp_solo_a=bl_a_sp, pp_solo_b=bl_b_sp,
            )
            row_bl += 1

        if bl_clear_total_a is not None or bl_clear_total_b is not None:
            bl_avg_total_a = _avg_acc_total_value_and_text(snap_a.beatleader_average_ranked_acc)
            bl_avg_total_b = _avg_acc_total_value_and_text(snap_b.beatleader_average_ranked_acc)
            bl_fc_total_a = _fc_total_value_and_text(bl_stats_a)
            bl_fc_total_b = _fc_total_value_and_text(bl_stats_b)
            bl_pp_total_a = _pp_total_value_and_text(bl_stats_a)
            bl_pp_total_b = _pp_total_value_and_text(bl_stats_b)
            bl_sp_total_a = _pp_solo_total_value_and_text(bl_stats_a)
            bl_sp_total_b = _pp_solo_total_value_and_text(bl_stats_b)
            _set_star_row(
                self.bl_star_table, row_bl, "Total",
                bl_clear_total_a, bl_clear_total_b, bl_avg_total_a, bl_avg_total_b,
                fc_a=bl_fc_total_a, fc_b=bl_fc_total_b,
                pp_a=bl_pp_total_a, pp_b=bl_pp_total_b,
                pp_solo_a=bl_sp_total_a, pp_solo_b=bl_sp_total_b,
            )

        self.table.resizeColumnToContents(0)
        # Preserve wider user-selected columns while ensuring values remain readable.
        for col in (2, 3):
            previous_width = self.table.columnWidth(col)
            self.table.resizeColumnToContents(col)
            self.table.setColumnWidth(col, max(previous_width, self.table.columnWidth(col)))
        # チェックボックスで設定された列の表示/非表示を再適用
        self._apply_star_col_visibility_inner()
        # 表示設定の行・列（Metric 表の行、AccSaber の列）を当てる
        self._capture_row_layout()
        self._apply_row_visibility()
        self._apply_acc_column_visibility()
        self._fit_comparison_tables()
